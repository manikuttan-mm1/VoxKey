#!/usr/bin/env python3
"""
voxkey: local push-to-talk dictation with live typing, for GNOME Wayland.

KEYS (hold, single keys - never chords; see the v1 postmortem below)
  Right Ctrl            dictate; each phrase is typed into the focused
                        window as soon as you pause. Clipboard untouched.
  Right Ctrl + Shift    same, and the full transcript is copied to the
                        clipboard as well (Shift may be tapped any time
                        during the hold).
  Right Alt             dictate, then on release send the whole transcript
                        through the OPTIONAL cleanup CLI (cleanup.command,
                        default Claude Haiku) for punctuation/grammar/jargon
                        polish and type the result once. Slower (~5 s after
                        release) but reads like written text. With no cleanup
                        CLI installed this degrades to "buffer, tidy, type".

SPOKEN COMMANDS (commands.py) fire only when a whole pause-delimited phrase
matches exactly: "new line", "scratch that", "send it", "period", ...

VOCABULARY BOOST: ~/.config/voxkey/vocabulary.txt is fed to Whisper as
hotwords and to the cleanup pass as preferred spellings, so project jargon
("Kubernetes", not "coober netties") survives transcription.

ARCHITECTURE: a transparent input proxy, as keyd/kmonad do it. Every
physical keyboard is EVIOCGRAB-bed permanently and re-emitted through one
uinput clone, so the compositor sees exactly what this daemon forwards.
Trigger keys are swallowed entirely and are non-printing, which is the whole
point: v1 used a Super+Z chord and flooded the user's window with "zzzz..."
twice, because the letter reached the compositor before the grab and again
when the modifier was released first, leaving the letter physically held and
autorepeating. A single non-printing key has neither failure mode.

FAILSAFE: the kernel drops grabs and destroys the uinput device when this
process's fds close, so a crash instantly restores normal keyboards; a
watchdog force-exits if the forward loop ever stalls.

CONFIG: ~/.config/voxkey/config.yaml, written with comments on first run.
Every setting also has a VOXKEY_* env override (see config.ENV); env wins.
VOXKEY_ONLY_NAME restricts which keyboards are grabbed, for testing.
"""

import array
import fcntl
import gc
import glob
import os
import queue
import re
import select
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import threading
import time

import commands as cmds
import config
from streaming import LocalAgreement

CFG = config.load()
config.write_template()

MODEL_NAME = CFG["model"]
def performance_cores() -> int:
    """How many fast cores this CPU has, or 0 if it is not a hybrid part.

    Intel hybrid chips list their P-cores here; homogeneous CPUs have no such
    file. Format is a cpulist, e.g. "0-3" or "0-3,8-11".
    """
    try:
        with open("/sys/devices/cpu_core/cpus") as f:
            spec = f.read().strip()
    except OSError:
        return 0
    n = 0
    for part in spec.split(","):
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-")[:2]
            n += int(hi) - int(lo) + 1
        else:
            n += 1
    return n


def auto_threads(configured: int, cpus: int = None,
                 fast_cores: int = None) -> int:
    """Resolve inference.threads: an explicit value wins, 0 means auto.

    Auto is the P-core count on a hybrid CPU, else min(4, cpu_count).

    CTranslate2 splits a layer evenly across its threads and barriers on the
    slowest one, so a single thread landing on a slow core sets the pace for
    the whole pass while the fast cores burn CPU waiting at the barrier. This
    box is a Core Ultra 7 258V: 4 P-cores (capacity 1024) and 4 LP-E cores
    (capacity 676, no L3). os.cpu_count() says 8, and using 8 - or even 6 - is
    how you end up waiting on an E-core.

    Measured on that box, small.en int8, real speech, one model per process,
    randomised order, and - importantly - 10s idle before each timed pass, so
    the chip is cool. That is the regime push-to-talk actually runs in: a ~1.3s
    burst after a long gap.

        threads   latency   cpu per phrase
           2       1.76s       3.88s
           3       1.39s       4.29s
           4       1.23s       4.86s     <- auto (= P-core count)
           5       1.49s       4.94s
           6       1.46s       5.97s     <- old default (cpu_count-2)
           8       1.50s       6.82s

    Four beats the old six on both axes: 16% less latency and 19% less CPU. It
    is not a latency-for-CPU trade. Three is cheaper still (-11% CPU) but 13%
    slower, outside the 10% band this default is chosen by; set
    inference.threads: 3 by hand if you would rather have the core back.

    Two measurement traps, both of which produced wrong answers here first:
    back-to-back passes heat the package until P-cores drop 4.7 -> 4.2 GHz,
    which inflates latency ~45% and makes 3 threads look best; and building
    several models in one interpreter cross-charges CPU, because every model
    keeps its own thread pool whose idle OpenMP workers spin.
    """
    if configured > 0:
        return configured
    total = cpus or os.cpu_count() or 4
    fast = performance_cores() if fast_cores is None else fast_cores
    if fast:
        return max(1, min(fast, total))
    # A negative or nonsense value reaches CTranslate2 as cpu_threads and is
    # not its problem to validate, so clamp here rather than trusting the file.
    return min(4, max(1, total))


MODEL_THREADS = auto_threads(CFG["inference.threads"])
MODEL_IDLE_UNLOAD_S = CFG["inference.idle_unload_s"]
RUN_DIR = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
SOCKET_PATH = os.path.join(RUN_DIR, "voxkey.sock")
VOCAB_FILE = os.path.expanduser("~/.config/voxkey/vocabulary.txt")

KEY_LIVE = CFG.key_code("hotkey")
KEY_CLEAN = CFG.key_code("cleanup_hotkey")
SHIFT_CODES = (42, 54)
CLEANUP_CMD = CFG["cleanup.command"]
CLEANUP_MODEL = CFG["cleanup.model"]
CLEANUP_TIMEOUT = CFG["cleanup.timeout_s"]
LOG_TRANSCRIPTS = CFG["log.transcripts"]

RATE = 16000
FRAME_SAMPLES = 480                       # 30 ms
DIFF_THRESH = CFG["vad.threshold"]
SILENCE_MS = CFG["vad.silence_ms"]
MIN_SPEECH_MS = 250
PRE_ROLL_FRAMES = 10                      # 300 ms before speech onset
MAX_CHUNK_S = CFG["vad.max_phrase_s"]
MAX_HOLD_S = 180
BEEP = CFG["sounds"]
VOLUME = CFG["volume"]
KEY_DELAY = str(CFG["typing.key_delay_ms"])
DBUS_TIMEOUT_S = CFG["window_guard.dbus_timeout_ms"] / 1000.0

STREAM = CFG["streaming.enabled"]
STREAM_AFTER_S = CFG["streaming.after_s"]
STREAM_INTERVAL_S = CFG["streaming.interval_s"]
STREAM_MODEL_NAME = CFG["streaming.model"]
STREAM_THREADS = CFG["streaming.threads"]
STREAM_IDLE_UNLOAD_S = CFG["streaming.idle_unload_s"]

EV_SYN, EV_KEY, EV_MSC = 0, 1, 4
EVIOCGRAB = 0x40044590
EVIOCGBIT_EV_KEY = 0x80604521
EVIOCGNAME = 0x81004506
UI_SET_EVBIT, UI_SET_KEYBIT = 0x40045564, 0x40045565
UI_DEV_SETUP, UI_DEV_CREATE = 0x405C5503, 0x5501
INPUT_EVENT = struct.Struct("llHHi")
CLONE_NAME = "voxkey virtual keyboard"
SOUNDS = "/usr/share/sounds/freedesktop/stereo"

log = lambda *a: print(*a, flush=True)

STATE_FILE = os.path.join(RUN_DIR, "voxkey.state")


def set_state(state: str) -> None:
    """Publish what the daemon is doing for the GNOME extension to display.

    Written atomically (write + rename) so the watcher can never read a
    half-written value, and best-effort: a failure here must never disturb
    dictation, which is the actual job.
    """
    try:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            f.write(state)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def load_vocabulary() -> list:
    try:
        with open(VOCAB_FILE) as f:
            return [ln.strip() for ln in f
                    if ln.strip() and not ln.startswith("#")]
    except OSError:
        return []


def beep(name: str) -> None:
    if not BEEP:
        return
    # Only the edges of a dictation make a sound: pressing the key, releasing
    # it, and anything going wrong. The cues that used to fire mid-flight (one
    # per transcribed phrase, and one each side of the polish pass) were noise
    # on top of a top-bar indicator that already shows the same thing.
    # NOTE dialog-error.oga is a ZERO-BYTE file in this theme, which would
    # have made every error silent - hence the size check, not just exists().
    path = os.path.join(SOUNDS, {
        "start": "audio-volume-change.oga",
        "stop": "message.oga",
        "error": "dialog-warning.oga",
    }.get(name, "bell.oga"))
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        path = os.path.join(SOUNDS, "bell.oga")
    if os.path.exists(path) and shutil.which("pw-play"):
        subprocess.Popen(["pw-play", "--volume", str(VOLUME), path],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# --------------------------------------------------------------------------
# Transcription
# --------------------------------------------------------------------------

def load_whisper(name: str, threads: int):
    """Build one CTranslate2 Whisper model. Split out from Transcriber so the
    import stays lazy and so tests can substitute a stub instead of pulling
    460 MB off disk."""
    from faster_whisper import WhisperModel
    return WhisperModel(name, device="cpu", compute_type="int8",
                        cpu_threads=threads)


class Transcriber:
    def __init__(self, loader=None, start_janitor: bool = True):
        self._load = loader or load_whisper
        self.vocab = load_vocabulary()
        # Vocabulary and hotwords have nothing to do with model residency, so
        # they are built once and survive every unload: _dictate reads
        # ts.vocab for the cleanup pass whether or not a model is loaded.
        self.hotwords = ", ".join(self.vocab) if self.vocab else None
        # One inference at a time, whichever model. Each WhisperModel sizes its
        # own CTranslate2 thread pool, so two running at once ask for more
        # cores than exist: measured 2x oversubscription (16 runnable threads
        # on 8 cores) for 14 of 26 seconds, and it slowed the final pass that
        # the user is actually waiting on. This guard is why streaming.threads
        # no longer has to be kept artificially low. It also guards the model
        # reference itself, so the janitor cannot drop a model mid-inference.
        self.infer_lock = threading.Lock()
        self.stream_lock = threading.Lock()
        self.model = None
        self._model_last_used = None
        self._stream_model = None
        self._stream_last_used = None
        log(f"loading model {MODEL_NAME} "
            f"({len(self.vocab)} vocabulary terms, "
            f"{MODEL_THREADS} threads) ...")
        # Eager on purpose. The installer, the README and voxkey-model all
        # promise that a first run downloads the model before dictation is
        # possible, and voxkey-model switches models by restarting the unit -
        # so startup still blocks here even though the model is now droppable.
        self.ensure_model()
        if start_janitor:
            threading.Thread(target=self._janitor, daemon=True).start()

    def _ensure_locked(self):
        """Return the main model, loading it if the janitor has dropped it.

        Caller must hold infer_lock - which _run does anyway, so the load is
        serialised against inference for free and no reentrant lock is needed.
        """
        if self.model is None:
            t0 = time.time()
            self.model = self._load(MODEL_NAME, MODEL_THREADS)
            log(f"model {MODEL_NAME} ready in {time.time()-t0:.0f}s")
        self._model_last_used = time.monotonic()
        return self.model

    def ensure_model(self):
        """Load the main model now if it is not resident. Called at startup and
        again at hold-start, so a reload overlaps the user speaking instead of
        landing on the transcription they are waiting for."""
        with self.infer_lock:
            return self._ensure_locked()

    def stream_model(self):
        """Small fast model for interim hypotheses; loaded on first long
        phrase so short-dictation sessions never pay for it."""
        with self.stream_lock:
            if self._stream_model is None:
                t0 = time.time()
                # This used to be pinned at 2 threads so interim passes could
                # not starve the final transcription. infer_lock now makes that
                # impossible - only one inference runs at a time - so the
                # interim pass may use the box while it holds the lock, and
                # here shorter is strictly better: an interim pass blocks the
                # final pass for exactly its own duration, and a faster pass is
                # one that gets skipped less often. Measured on real speech
                # (base.en int8, beam 1, 6s of audio, one model per process,
                # 3 rounds x 8 reps, medians): 2t 0.49s | 3t 0.42s |
                # 4t 0.36s | 6t 0.47s. Four is the optimum on this box.
                self._stream_model = self._load(
                    STREAM_MODEL_NAME, STREAM_THREADS)
                log(f"stream model {STREAM_MODEL_NAME} ready "
                    f"in {time.time()-t0:.0f}s")
            self._stream_last_used = time.monotonic()
            return self._stream_model

    def _janitor(self) -> None:
        """Release models after a long idle stretch: they are dead weight in
        RAM between dictation sessions, and reload transparently next time one
        happens. Checks run a minute apart, so idle_unload_s is a floor, not a
        deadline."""
        while True:
            time.sleep(60)
            # Never let one bad tick end the loop: a dead janitor unloads
            # nothing ever again, and would do it silently.
            try:
                self._maybe_unload_stream()
                self._maybe_unload_main()
            except Exception as exc:                          # noqa: BLE001
                log(f"janitor tick failed: {type(exc).__name__}: {exc}")

    def _maybe_unload_main(self) -> bool:
        """Drop the main model if it has gone unused. Measured on this daemon:
        541 MB resident with it loaded, 117 MB after dropping it and letting
        jemalloc purge. The reload costs ~1.1 s, which ensure_model() hides
        behind the hold. Set inference.idle_unload_s to 0 to keep it always."""
        if MODEL_IDLE_UNLOAD_S <= 0:
            return False
        with self.infer_lock:
            if (self.model is not None
                    and self._model_last_used is not None
                    and time.monotonic() - self._model_last_used
                    > MODEL_IDLE_UNLOAD_S):
                self.model = None
                gc.collect()
                log(f"model unloaded after {MODEL_IDLE_UNLOAD_S}s idle")
                return True
        return False

    def _maybe_unload_stream(self) -> bool:
        """Drop the interim model if it has gone unused. Split out from the
        loop so tests can drive one decision without waiting a minute.

        Takes infer_lock as well as stream_lock: interim() holds a local
        reference to the model while transcribing, so clearing the attribute
        mid-pass would free nothing and quietly defeat the point. If an
        inference is in flight we simply wait for the next tick.
        """
        if not self.infer_lock.acquire(blocking=False):
            return False
        try:
            with self.stream_lock:
                if (self._stream_model is not None
                        and self._stream_last_used is not None
                        and time.monotonic() - self._stream_last_used
                        > STREAM_IDLE_UNLOAD_S):
                    self._stream_model = None
                    gc.collect()
                    log(f"stream model unloaded after "
                        f"{STREAM_IDLE_UNLOAD_S}s idle")
                    return True
            return False
        finally:
            self.infer_lock.release()

    def interim(self, pcm: array.array) -> str:
        """One streaming hypothesis: fast model, greedy, no VAD trimming.

        Skipped outright while a final pass is running. Interim output is
        best-effort - a skipped hypothesis costs one commit interval of live
        typing, and LocalAgreement simply compares the next one against an
        older tail - whereas the final pass produces the text that gets kept,
        so it must never queue behind us. Returning "" is what a pass that
        heard nothing returns too, which is already a no-op upstream.
        """
        import numpy as np
        model = self.stream_model()
        if not self.infer_lock.acquire(blocking=False):
            log("stream pass skipped: final pass in flight")
            return ""
        try:
            audio = np.asarray(pcm, dtype=np.float32) / 32768.0
            segments, _ = model.transcribe(
                audio, beam_size=1, vad_filter=False,
                condition_on_previous_text=False)
            return " ".join(s.text.strip() for s in segments).strip()
        finally:
            self.infer_lock.release()

    def _run(self, audio) -> str:
        # vad_filter=False: the app-level VAD above already decided this
        # chunk is speech before it got here. Whisper's own Silero VAD was
        # stricter and would sometimes overrule that and discard the chunk
        # entirely - a soft or short phrase transcribed as silence. Risk
        # traded the other way: with no VAD at all, a chunk that really is
        # just noise can make Whisper hallucinate filler text instead of
        # returning empty.
        with self.infer_lock:
            segments, _ = self._ensure_locked().transcribe(
                audio, beam_size=2, vad_filter=False,
                condition_on_previous_text=False,
                hotwords=self.hotwords)
            return " ".join(s.text.strip() for s in segments).strip()

    def from_wav(self, path: str) -> str:
        return self._run(path)

    def from_pcm(self, pcm: array.array) -> str:
        import numpy as np
        return self._run(np.asarray(pcm, dtype=np.float32) / 32768.0)


def cleanup_argv() -> list:
    """Split cleanup.command and substitute {model}. Any CLI that takes a
    prompt as its last argument and prints the result works here; the prompt
    itself is deliberately vendor-neutral."""
    try:
        return [a.format(model=CLEANUP_MODEL) for a in shlex.split(CLEANUP_CMD)]
    except (ValueError, KeyError, IndexError) as exc:
        log(f"cleanup.command unparseable ({type(exc).__name__}); "
            "cleanup disabled")
        return []


def ai_cleanup(text: str, vocab: list) -> str:
    """Polish a transcript with an external LLM CLI. Returns the input on any
    failure - losing the user's words to a flaky subprocess is never
    acceptable - so a missing binary just means no polish."""
    argv = cleanup_argv()
    if not text or not argv or not shutil.which(argv[0]):
        return text
    terms = ", ".join(vocab[:60])
    prompt = (
        "Clean up this dictated text. Fix punctuation, capitalisation and "
        "obvious speech-to-text errors. Remove filler words. Do NOT reword, "
        "summarise, answer, or add anything. Output ONLY the corrected text.\n"
        f"Preferred spellings for domain terms: {terms}\n\n"
        f"Text: {text}"
    )
    try:
        r = subprocess.run(
            argv + [prompt],
            capture_output=True, text=True, timeout=CLEANUP_TIMEOUT)
        out = r.stdout.strip()
        # Guard against a chatty model: a wild length change means it did
        # something other than clean up, so keep the original.
        if r.returncode == 0 and out and 0.4 <= len(out) / len(text) <= 2.5:
            return out
        log(f"cleanup rejected (rc={r.returncode}, "
            f"{len(text)} -> {len(out)} chars)")
    except subprocess.TimeoutExpired:
        log("cleanup timed out")
    except Exception as exc:                                  # noqa: BLE001
        log(f"cleanup failed: {type(exc).__name__}")
    return text


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def ydotool(*args: str) -> bool:
    r = subprocess.run(["ydotool", *args], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return r.returncode == 0


def _read_state() -> str:
    try:
        with open(STATE_FILE) as f:
            return f.read().strip()
    except OSError:
        return "idle"


def type_out(text: str) -> None:
    """Type text, and if the backend fails, make sure the words survive.

    ydotool is a daemon over a socket: it can fail transiently (restart,
    permissions) and silently. One retry catches the transient case; the
    clipboard catches the rest, because losing what someone dictated is the
    one outcome this tool must never produce.
    """
    if not text:
        return
    if ydotool("type", "--key-delay", KEY_DELAY, "--", text):
        return
    time.sleep(0.15)
    if ydotool("type", "--key-delay", KEY_DELAY, "--", text):
        log("typing succeeded on retry")
        return
    beep("error")
    if shutil.which("wl-copy"):
        subprocess.run(["wl-copy", "--", text], check=False)
        log("TYPING FAILED - text placed on clipboard instead "
            "(paste with Ctrl+Shift+V)")
    else:
        log(f"TYPING FAILED and no clipboard tool: lost {len(text)} chars")


def press(specs: list) -> None:
    if specs:
        ydotool("key", *specs)


def backspace(n: int) -> None:
    while n > 0:
        batch = min(n, 60)
        press(["14:1", "14:0"] * batch)
        n -= batch


_WIN_ID_RE = re.compile(r"^\(\s*uint64\s+(\d+)")


def get_focused_window_id() -> "int | None":
    """Ask the GNOME extension which window is currently focused.

    Returns None on ANY failure: extension not installed, not enabled, the
    shell itself not running (non-GNOME session), a malformed reply, or a
    call that didn't finish inside DBUS_TIMEOUT_S. None must never be
    treated as a match by the caller - see WindowGuard.
    """
    try:
        r = subprocess.run(
            ["gdbus", "call", "--session",
             "--dest", "org.gnome.Shell",
             "--object-path", "/org/gnome/Shell/Extensions/VoxKey",
             "--method", "org.gnome.Shell.Extensions.VoxKey.GetFocusedWindow"],
            capture_output=True, text=True, timeout=DBUS_TIMEOUT_S, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    m = _WIN_ID_RE.match(r.stdout.strip())
    return int(m.group(1)) if m else None


def focus_window(window_id: int) -> bool:
    """Ask the GNOME extension to hand keyboard focus to the origin window
    (Meta.Window.focus, not .activate - no un-minimize, no raise, no
    workspace switch), so a transcript blocked by a mismatch can still be
    delivered where dictation started without visibly yanking the screen
    to it.

    Returns False on ANY failure - extension unavailable, window closed
    since, timeout - the caller must treat that as "can't recover" and fall
    back to preserving the text, never assume the window was reached.
    """
    try:
        r = subprocess.run(
            ["gdbus", "call", "--session",
             "--dest", "org.gnome.Shell",
             "--object-path", "/org/gnome/Shell/Extensions/VoxKey",
             "--method", "org.gnome.Shell.Extensions.VoxKey.FocusWindow",
             str(window_id)],
            capture_output=True, text=True, timeout=DBUS_TIMEOUT_S, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return r.returncode == 0 and r.stdout.strip() == "(true,)"


def _refocus_origin(origin_id: int) -> bool:
    """Hand focus back to the origin window and confirm it actually took
    focus before the caller trusts it enough to type into it. A focus
    request is not a guarantee (e.g. a window on another workspace may not
    be focusable without a workspace switch we deliberately don't make), so
    the follow-up GetFocusedWindow check - not the FocusWindow reply - is
    what the caller must rely on.
    """
    if not focus_window(origin_id):
        log(f"REDIRECT FAILED: FocusWindow({origin_id}) call did not "
            "succeed (extension unavailable, timeout, or window gone)")
        return False
    time.sleep(0.15)
    now = get_focused_window_id()
    if now != origin_id:
        log(f"REDIRECT FAILED: FocusWindow({origin_id}) reported success "
            f"but focus is now {now}, not the origin")
        return False
    return True


class WindowGuard:
    """Gates every insertion for one dictation session behind a live
    re-check against the window that was focused when the hotkey was
    pressed. This is what stops a transcript from being typed into the
    wrong window if focus changes while Whisper (or cleanup) is still
    processing, or mid-utterance during streaming.

    Sticky: once a mismatch trips, every later insertion in the same
    session is blocked too, even if focus later returns to the origin
    window - otherwise a transcript could end up split between the
    clipboard and the original window with no way to tell which words
    went where. Text that a blocked type_out() would have typed is kept
    (blocked_text) so the session can preserve only what never made it to
    the screen - the caller must not fall back to the whole transcript, or
    a mismatch partway through a session would duplicate the words that
    already typed successfully.

    _consume and _stream_worker call the same instance from two different
    threads at once, so _verify() is lock-protected: without it, a check
    already in flight on one thread could hand a second thread a stale
    _last_ok from before the in-flight result lands, silently widening the
    staleness window below.
    """

    # Collapses same-phrase call bursts (e.g. the backspace-then-retype at
    # punctuation) into one D-Bus round trip. This is also a deliberate,
    # bounded safety trade-off, not just a perf optimization: a focus
    # change inside this window after the last real check will type
    # through once before the next check catches it.
    RECHECK_MIN_INTERVAL_S = 0.2

    def __init__(self, origin_id: "int | None"):
        self.origin_id = origin_id
        self.had_mismatch = origin_id is None
        self.blocked_text = ""
        self._last_check = 0.0
        self._last_ok = False
        self._lock = threading.Lock()

    def _verify(self) -> bool:
        with self._lock:
            if self.had_mismatch:
                return False
            now = time.monotonic()
            if now - self._last_check < self.RECHECK_MIN_INTERVAL_S:
                return self._last_ok
            current = get_focused_window_id()
            self._last_check = time.monotonic()
            ok = current is not None and current == self.origin_id
            self._last_ok = ok
            if not ok:
                self.had_mismatch = True
                log(f"WINDOW CHANGED: blocking rest of session "
                    f"(origin={self.origin_id}, now={current})")
            return ok

    def type_out(self, text: str) -> None:
        if self._verify():
            type_out(text)
        else:
            self.blocked_text += text

    def press(self, specs: list) -> None:
        if self._verify():
            press(specs)

    def backspace(self, n: int) -> None:
        if self._verify():
            backspace(n)


# --------------------------------------------------------------------------
# Virtual keyboard
# --------------------------------------------------------------------------

class Clone:
    def __init__(self):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_MSC)
        for code in range(1, 256):
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, struct.pack(
            "<HHHH80sI", 0x06, 0x1d6b, 0x0001, 1, CLONE_NAME.encode(), 0))
        fcntl.ioctl(self.fd, UI_DEV_CREATE)
        time.sleep(0.5)
        log("uinput clone created")

    def emit(self, events, syn=True) -> None:
        buf = b"".join(INPUT_EVENT.pack(0, 0, t, c, v) for t, c, v in events)
        if syn:
            buf += INPUT_EVENT.pack(0, 0, EV_SYN, 0, 0)
        try:
            os.write(self.fd, buf)
        except OSError as exc:
            log(f"clone write failed: {exc}")


def device_name(fd: int) -> str:
    buf = bytearray(256)
    try:
        fcntl.ioctl(fd, EVIOCGNAME, buf)
    except OSError:
        return ""
    return buf.split(b"\x00", 1)[0].decode(errors="replace")


def is_keyboard(fd: int) -> bool:
    bits = bytearray(96)
    try:
        fcntl.ioctl(fd, EVIOCGBIT_EV_KEY, bits)
    except OSError:
        return False
    return all(bits[k >> 3] & (1 << (k & 7)) for k in (KEY_LIVE, 30))


def find_keyboards(already: set) -> dict:
    found = {}
    only = os.environ.get("VOXKEY_ONLY_NAME")
    for path in sorted(glob.glob("/dev/input/event*")):
        if path in already:
            continue
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        name = device_name(fd)
        if ("ydotool" in name.lower() or CLONE_NAME in name
                or (only and only not in name) or not is_keyboard(fd)):
            os.close(fd)
            continue
        found[fd] = (path, name)
    return found


# --------------------------------------------------------------------------
# Push-to-talk
# --------------------------------------------------------------------------

class PTT(threading.Thread):
    daemon = True

    def __init__(self, transcriber: Transcriber):
        super().__init__(name="ptt")
        self.ts = transcriber
        self.pressed = set()
        self.kbds = {}
        self.trigger = None               # which key is currently held
        self.active = False
        self.want_clip = False
        self.beat = time.monotonic()

    def _watchdog(self) -> None:
        while True:
            time.sleep(2)
            if time.monotonic() - self.beat > 8:
                log("WATCHDOG: forward loop stalled; exiting to free "
                    "keyboards")
                os._exit(1)

    # -- one dictation session ---------------------------------------------

    def _dictate(self, cleanup_mode: bool) -> None:
        # Captured before anything else so the origin window is the one
        # focused at hold-start, not wherever focus has drifted to by the
        # time transcription finishes. Done here rather than in _handle:
        # _handle runs in the shared keyboard-forwarding loop, and blocking
        # it on a D-Bus round trip would stall every keystroke on the
        # system, not just this one.
        guard = WindowGuard(get_focused_window_id())
        beep("start")
        set_state("listening")
        if MODEL_IDLE_UNLOAD_S > 0:
            # Start the reload now, while the user is still speaking, rather
            # than letting it land on the transcription afterwards. It takes
            # infer_lock, which _consume needs anyway, so the two serialise
            # with no extra coordination and a normal 1-3s phrase hides most
            # of the ~2s load. Nothing joins this thread: if the hold ends
            # first, the load simply finishes into the waiting final pass.
            threading.Thread(target=self._warm_model, daemon=True).start()
        try:
            rec = subprocess.Popen(
                ["pw-record", "--rate", str(RATE), "--channels", "1",
                 "--format", "s16", "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            beep("error")
            set_state("error")
            log(f"MICROPHONE UNAVAILABLE: cannot start pw-record ({exc})")
            return
        frames_read = 0
        q = queue.Queue()
        typed = []                        # chars typed per phrase, for undo
        texts = []
        # Shared with the streaming thread: the phrase being spoken right
        # now, plus the agreement state for it. gen invalidates a hypothesis
        # that lands after its phrase already ended.
        live = {"buf": None, "gen": 0, "agree": LocalAgreement(),
                "lock": threading.Lock()}
        worker = threading.Thread(
            target=self._consume,
            args=(q, texts, typed, cleanup_mode, live, guard), daemon=True)
        worker.start()
        streaming = STREAM and not cleanup_mode
        if streaming:
            threading.Thread(target=self._stream_worker,
                             args=(live, guard), daemon=True).start()

        pre, chunk = [], array.array("h")
        speech_ms = silence_ms = 0
        started = time.monotonic()
        checked = False
        try:
            while self.active:
                data = rec.stdout.read(FRAME_SAMPLES * 2)
                if not data or len(data) < FRAME_SAMPLES * 2:
                    # Short read while the key is still held means the
                    # recorder died (mic unplugged, PipeWire restart), not a
                    # normal end of hold. Silence here is the failure mode
                    # that looks exactly like "nothing I say works".
                    if self.active:
                        beep("error")
                        set_state("error")
                        log("MICROPHONE LOST mid-phrase: pw-record ended "
                            f"after {frames_read * 30}ms of audio")
                    break
                frames_read += 1
                if not checked:
                    checked = True
                    if data[:4] == b"RIFF":
                        data = data[44:] + rec.stdout.read(44)
                frame = array.array("h", data)
                diff_rms = (sum((frame[i] - frame[i - 1]) ** 2
                                for i in range(1, len(frame)))
                            / len(frame)) ** 0.5
                voiced = diff_rms > DIFF_THRESH

                if not chunk and not voiced:
                    pre.append(frame)
                    if len(pre) > PRE_ROLL_FRAMES:
                        pre.pop(0)
                    continue
                if not chunk:
                    for f in pre:
                        chunk.extend(f)
                    pre = []
                chunk.extend(frame)
                if voiced:
                    speech_ms += 30
                    silence_ms = 0
                else:
                    silence_ms += 30
                if streaming:
                    with live["lock"]:
                        live["buf"] = chunk
                if ((silence_ms >= SILENCE_MS and speech_ms >= MIN_SPEECH_MS)
                        or len(chunk) >= RATE * MAX_CHUNK_S):
                    q.put(chunk)
                    chunk = array.array("h")
                    speech_ms = silence_ms = 0
                    if streaming:
                        with live["lock"]:
                            live["buf"] = None
                if time.monotonic() - started > MAX_HOLD_S:
                    log("max hold reached")
                    break
        finally:
            try:
                rec.send_signal(signal.SIGINT)
                rec.wait(timeout=2)
            except Exception:
                rec.kill()
        if streaming:
            with live["lock"]:
                live["buf"] = None
                live["gen"] += 1000       # retire the streaming thread
        if speech_ms >= MIN_SPEECH_MS:
            q.put(chunk)
        q.put(None)
        beep("stop")
        if frames_read == 0:
            beep("error")
            set_state("error")
            log("MICROPHONE PRODUCED NO AUDIO: check the input device "
                "(wpctl status) and that voxkey may record")
        worker.join(timeout=90)

        whole = " ".join(t for t in texts if t).strip()
        if cleanup_mode and whole:
            # No cue on entering cleanup: the top-bar indicator already turns
            # blue for exactly this span, and a sound on top of it only fires
            # when you are about to wait anyway. "done" below still marks the
            # end, which is the part you cannot see coming.
            set_state("thinking")
            t0 = time.time()
            polished = ai_cleanup(whole, self.ts.vocab)
            log(f"cleanup {len(whole)} -> {len(polished)} chars "
                f"in {time.time()-t0:.1f}s")
            guard.type_out(polished + " ")
            whole = polished
        if guard.had_mismatch:
            # Only the words that never made it to the screen: whole/texts
            # cover the full session, but a mismatch partway through would
            # duplicate whatever already typed successfully if copied here.
            preserved = guard.blocked_text.strip()
            if not preserved:
                log("DICTATION CANCELLED: window changed before anything "
                    "was typed")
                set_state("cancelled")
            elif (guard.origin_id is not None
                    and _refocus_origin(guard.origin_id)):
                type_out(guard.blocked_text)
                log(f"DICTATION REDIRECTED: window had changed; "
                    f"{len(preserved)} chars typed into the original "
                    "window instead of the one that had focus")
                set_state("restored")
            elif shutil.which("wl-copy"):
                subprocess.run(["wl-copy", "--", preserved], check=False)
                log(f"DICTATION CANCELLED: original window unreachable; "
                    f"{len(preserved)} chars copied to clipboard instead "
                    "of typed")
                set_state("cancelled")
            else:
                log("DICTATION CANCELLED: original window unreachable and "
                    "no clipboard tool found")
                set_state("cancelled")
        else:
            if whole and self.want_clip and shutil.which("wl-copy"):
                subprocess.run(["wl-copy", "--", whole], check=False)
                log("copied to clipboard (Shift was held)")
            # Leave an error state visible; otherwise go quiet.
            if _read_state() != "error":
                set_state("idle")

    def _stream_worker(self, live: dict, guard: WindowGuard) -> None:
        """While one phrase runs long, transcribe it repeatedly and type the
        words two consecutive hypotheses agree on (streaming.LocalAgreement).

        Only long phrases: a short one is already typed ~1.2 s after the
        pause, and a streaming pass costs more than that. The audio handed to
        each pass is bounded by MAX_CHUNK_S, which is what keeps this below
        realtime on CPU."""
        while True:
            time.sleep(STREAM_INTERVAL_S)
            with live["lock"]:
                buf, gen = live["buf"], live["gen"]
                agree = live["agree"]
            if gen >= 1000:
                return                       # hold finished
            if buf is None or len(buf) < RATE * STREAM_AFTER_S:
                continue
            snapshot = array.array("h", buf)  # copy: the writer keeps growing
            t0 = time.time()
            try:
                hyp = self.ts.interim(snapshot)
            except Exception as exc:          # noqa: BLE001
                log(f"stream pass failed: {type(exc).__name__}")
                continue
            with live["lock"]:
                if live["gen"] != gen or live["buf"] is None:
                    continue                  # phrase ended mid-pass
                words = agree.feed(cmds.tidy(hyp).split())
            if words:
                out = " ".join(words) + " "
                guard.type_out(out)
                live["typed_chars"] = live.get("typed_chars", 0) + len(out)
                log(f"stream +{len(words)}w ({time.time()-t0:.1f}s)"
                    + (f": {' '.join(words)}" if LOG_TRANSCRIPTS else ""))

    def _warm_model(self) -> None:
        """Preload for the hold that just started. Failures are logged and
        dropped: _consume retries the load and is the one that reports to the
        user, so a bare traceback from this thread would only be noise."""
        try:
            self.ts.ensure_model()
        except Exception as exc:                              # noqa: BLE001
            log(f"model warm-up failed, will retry on transcribe: "
                f"{type(exc).__name__}: {exc}")

    def _consume(self, q: queue.Queue, texts: list, typed: list,
                 cleanup_mode: bool, live: dict, guard: WindowGuard) -> None:
        """Transcribe each phrase; in live mode also act on it immediately."""
        while True:
            chunk = q.get()
            if chunk is None:
                return
            t0 = time.time()
            try:
                raw = self.ts.from_pcm(chunk)
            except Exception as exc:                          # noqa: BLE001
                # The model is loaded lazily now, so a load failure (pruned
                # HF cache, full disk, OOM) surfaces here rather than at
                # startup. Letting it kill this thread would strand the
                # dictation silently: join() below returns at once, texts is
                # empty, and the user hears the ordinary end-of-hold beep with
                # nothing typed - exactly the "nothing I say works" failure
                # the rest of this file is loud about. Beep, mark the state,
                # and keep the loop alive for the next phrase.
                beep("error")
                set_state("error")
                log(f"TRANSCRIPTION FAILED: {type(exc).__name__}: {exc}")
                continue
            text = cmds.tidy(raw)
            # What the user dictated is private by default: log only shape
            # and timing unless log.transcripts is explicitly turned on.
            detail = repr(text) if LOG_TRANSCRIPTS else f"{len(text)} chars"
            log(f"phrase {len(chunk)/RATE:.1f}s -> {detail} "
                f"({time.time()-t0:.2f}s)")
            if not text:
                continue
            if cleanup_mode:
                texts.append(text)
                continue

            # Words the streamer already typed for this phrase must not be
            # repeated: finalize() returns only the remainder. A phrase that
            # never streamed has an empty agreement, so this is a no-op.
            # The command check happens on the FULL phrase first, regardless
            # of streaming: otherwise a command word ("delete", "scratch")
            # that got typed live as it was recognized would never be seen
            # as a command once the phrase closes, since by then it already
            # looks like ordinary streamed text.
            streamed = 0
            text_to_type = text
            if live is not None:
                with live["lock"]:
                    agree = live["agree"]
                    if agree.committed:
                        streamed = live.get("typed_chars", 0)
                        remainder = agree.finalize(text.split())
                        text_to_type = " ".join(remainder)
                    live["agree"] = LocalAgreement()
                    live["typed_chars"] = 0
                    live["gen"] += 1

            action = cmds.match_command(text)
            if action is None:
                texts.append(text)
                if streamed:
                    if text_to_type:
                        out = text_to_type + " "
                        guard.type_out(out)
                        typed.append(streamed + len(out))
                    else:
                        typed.append(streamed)
                else:
                    out = text + " "
                    guard.type_out(out)
                    typed.append(len(out))
                continue
            if streamed:
                # Undo whatever the streamer already typed for this phrase
                # before recognizing it as a command instead of dictation.
                guard.backspace(streamed)
            kind, payload = action
            if kind == "key":
                guard.press(payload)
                typed.append(0)
            elif kind == "text":
                # Punctuation attaches to the previous word: drop the space
                # the last phrase left behind, then re-add one.
                if typed and typed[-1]:
                    guard.backspace(1)
                    typed[-1] -= 1
                guard.type_out(payload + " ")
                typed.append(len(payload) + 1)
                if texts:
                    texts[-1] += payload
            elif kind == "scratch":
                for _ in range(payload):
                    while typed and typed[-1] == 0:
                        typed.pop()
                    if typed:
                        guard.backspace(typed.pop())
                    if texts:
                        texts.pop()
            log(f"command: {text!r} -> {kind}")

    # -- proxy --------------------------------------------------------------

    def _grab(self, fd: int) -> bool:
        try:
            fcntl.ioctl(fd, EVIOCGRAB, 1)
            return True
        except OSError as exc:
            log(f"grab failed: {exc}")
            return False

    def run(self) -> None:
        try:
            self.clone = Clone()
        except OSError as exc:
            log(f"PTT disabled: cannot create uinput device ({exc})")
            return
        threading.Thread(target=self._watchdog, daemon=True).start()
        log(f"keys: live={KEY_LIVE} cleanup={KEY_CLEAN} "
            f"(+Shift = also copy to clipboard)")

        last_scan = 0.0
        while True:
            now = time.monotonic()
            self.beat = now
            if now - last_scan > 10:
                last_scan = now
                for fd, (path, name) in find_keyboards(
                        {p for p, _ in self.kbds.values()}).items():
                    if self._grab(fd):
                        self.kbds[fd] = (path, name)
                        log(f"proxying keyboard: {name} ({path})")
                    else:
                        os.close(fd)
            if not self.kbds:
                time.sleep(1)
                continue
            r, _, _ = select.select(list(self.kbds), [], [], 1.0)
            for fd in r:
                try:
                    buf = os.read(fd, INPUT_EVENT.size * 64)
                except OSError:
                    path, name = self.kbds.pop(fd, ("?", "?"))
                    os.close(fd)
                    log(f"keyboard gone: {name} ({path})")
                    continue
                for off in range(0, len(buf) - INPUT_EVENT.size + 1,
                                 INPUT_EVENT.size):
                    _s, _u, etype, code, value = INPUT_EVENT.unpack_from(
                        buf, off)
                    self._handle(etype, code, value)

    def _handle(self, etype: int, code: int, value: int) -> None:
        if etype == EV_KEY:
            if value == 1:
                self.pressed.add(code)
            elif value == 0:
                self.pressed.discard(code)

            if code in (KEY_LIVE, KEY_CLEAN):
                # Trigger keys never reach the compositor, pressed or
                # released, so there is nothing to leak or leave stuck.
                if value == 1 and self.trigger is None:
                    self.trigger = code
                    self.active = True
                    self.want_clip = any(s in self.pressed
                                         for s in SHIFT_CODES)
                    mode = "cleanup" if code == KEY_CLEAN else "live"
                    log(f"hold start ({mode})")
                    threading.Thread(
                        target=self._dictate,
                        args=(code == KEY_CLEAN,), daemon=True).start()
                elif value == 0 and self.trigger == code:
                    self.trigger = None
                    self.active = False
                    log("hold end")
                return

            if self.trigger is not None:
                # Shift during a hold asks for the clipboard copy; every
                # other key is swallowed (you are speaking, not typing).
                if code in SHIFT_CODES and value == 1:
                    self.want_clip = True
                return

        if self.trigger is not None:
            return
        if etype == EV_KEY and value == 2:
            return                        # compositor handles autorepeat
        self.clone.emit([(etype, code, value)], syn=False)


# --------------------------------------------------------------------------

def serve_socket(ts: Transcriber) -> None:
    if os.path.exists(SOCKET_PATH):
        os.unlink(SOCKET_PATH)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCKET_PATH)
    os.chmod(SOCKET_PATH, 0o600)
    srv.listen(1)
    log(f"listening on {SOCKET_PATH}")
    while True:
        conn, _ = srv.accept()
        try:
            wav = conn.makefile().readline().strip()
            conn.sendall(ts.from_wav(wav).encode()
                         if wav and os.path.isfile(wav) else b"")
        except Exception as exc:                              # noqa: BLE001
            log(f"socket error: {type(exc).__name__}: {exc}")
        finally:
            conn.close()


def main() -> None:
    set_state("idle")            # clear a state left by a killed daemon
    ts = Transcriber()
    PTT(ts).start()
    serve_socket(ts)


if __name__ == "__main__":
    main()
