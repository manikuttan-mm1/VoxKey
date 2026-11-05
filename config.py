"""Configuration for voxkey: YAML file, env-var overrides, defaults.

Precedence is env > file > default. Env keeps working because every knob
grew up as one, and an env override is the fastest way to test a value
without editing anything (systemd drop-ins, one-off runs, the test harness).

The file is written with comments on first run so it is self-documenting;
a malformed file is reported and ignored rather than crashing the daemon,
because a typo in YAML must never cost someone their dictation.
"""

import os

PATH = os.path.expanduser(
    os.environ.get("VOXKEY_CONFIG", "~/.config/voxkey/config.yaml"))

# Key names accepted in the config, mapped to Linux input event codes
# (/usr/include/linux/input-event-codes.h). Only non-printing keys are
# offered: a printing key as a hold-trigger is the v1 "zzzz..." disaster.
KEYS = {
    "RIGHT_CTRL": 97,  "LEFT_CTRL": 29,
    "RIGHT_ALT": 100,  "LEFT_ALT": 56,
    "RIGHT_META": 126, "LEFT_META": 125,
    "RIGHT_SHIFT": 54, "LEFT_SHIFT": 42,
    "CAPS_LOCK": 58,   "MENU": 127,       "SCROLL_LOCK": 70,
    "INSERT": 110,     "PAUSE": 119,
    "F13": 183, "F14": 184, "F15": 185, "F16": 186,
}

DEFAULTS = {
    "hotkey": "RIGHT_CTRL",
    "cleanup_hotkey": "RIGHT_ALT",
    "model": "small.en",
    "inference.threads": 0,
    "inference.idle_unload_s": 900,
    "sounds": True,
    "volume": 0.35,
    "typing.key_delay_ms": 2,
    "vad.silence_ms": 450,
    "vad.threshold": 200,
    "vad.max_phrase_s": 8,
    "streaming.enabled": True,
    "streaming.after_s": 1.2,
    "streaming.interval_s": 0.6,
    "streaming.model": "base.en",
    "streaming.threads": 4,
    "streaming.idle_unload_s": 900,
    "cleanup.command": "claude -p --model {model}",
    "cleanup.model": "haiku",
    "cleanup.timeout_s": 25,
    "log.transcripts": False,
    "window_guard.dbus_timeout_ms": 300,
}

# Config key -> the environment variable that overrides it.
ENV = {
    "hotkey": "VOXKEY_KEY",
    "cleanup_hotkey": "VOXKEY_CLEANUP_KEY",
    "model": "VOXKEY_MODEL",
    "inference.threads": "VOXKEY_MODEL_THREADS",
    "inference.idle_unload_s": "VOXKEY_MODEL_IDLE_UNLOAD",
    "sounds": "VOXKEY_BEEP",
    "volume": "VOXKEY_VOLUME",
    "vad.silence_ms": "VOXKEY_SILENCE_MS",
    "vad.threshold": "VOXKEY_DIFF_THRESH",
    "vad.max_phrase_s": "VOXKEY_MAX_CHUNK_S",
    "streaming.enabled": "VOXKEY_STREAM",
    "streaming.after_s": "VOXKEY_STREAM_AFTER",
    "streaming.interval_s": "VOXKEY_STREAM_INTERVAL",
    "streaming.model": "VOXKEY_STREAM_MODEL",
    "streaming.threads": "VOXKEY_STREAM_THREADS",
    "streaming.idle_unload_s": "VOXKEY_STREAM_IDLE_UNLOAD",
    "cleanup.command": "VOXKEY_CLEANUP_COMMAND",
    "cleanup.model": "VOXKEY_CLEANUP_MODEL",
    "cleanup.timeout_s": "VOXKEY_CLEANUP_TIMEOUT",
    "log.transcripts": "VOXKEY_LOG_TRANSCRIPTS",
    "window_guard.dbus_timeout_ms": "VOXKEY_WINDOW_GUARD_TIMEOUT_MS",
}

TEMPLATE = """\
# voxkey configuration. Delete any line to fall back to its default.
# Restart after editing:  systemctl --user restart voxkey
#
# Keys are held, not tapped, and must be non-printing:
#   RIGHT_CTRL LEFT_CTRL RIGHT_ALT LEFT_ALT RIGHT_META LEFT_META
#   CAPS_LOCK MENU SCROLL_LOCK INSERT PAUSE F13-F16

hotkey: RIGHT_CTRL           # hold to dictate (hold Shift too = also copy)
cleanup_hotkey: RIGHT_ALT    # hold to dictate, then polish with Claude

model: small.en              # small.en accurate ~1.5s | base.en fast ~0.6s

inference:                   # how the model above is run
  threads: 0                 # 0 = auto: the CPU's fast-core count (4 here), or
                             # min(4, cores). More is not faster - the old
                             # cpu_count-2 default was both slower and 19% more
                             # CPU, because one thread on a slow core paces the
                             # whole pass. 3 costs 13% latency, saves 11% CPU.
  idle_unload_s: 900         # release the model after this long unused: 540MB
                             # -> 120MB idle. Reloads in ~1s, started when you
                             # press the key so it overlaps you speaking, not
                             # the transcript you are waiting for. 0 = never

sounds: true                 # audio cues; the only feedback by design
volume: 0.35

typing:
  key_delay_ms: 2            # ydotool inter-key delay

vad:
  silence_ms: 450            # pause that ends a phrase
  threshold: 200             # speech/silence energy cutoff; raise if a noisy
                             # room keeps triggering, lower if speech is missed
  max_phrase_s: 8            # force a phrase break after this long

streaming:                   # type words while you are still speaking
  enabled: true
  after_s: 1.2               # only for phrases longer than this
  interval_s: 0.6
  model: base.en             # interim guesses; final text uses `model` above
  threads: 4                 # safe to raise: only one inference runs at a
                             # time, so this cannot starve the final pass
  idle_unload_s: 900         # unload the interim model after this long unused

cleanup:                     # OPTIONAL. Without it, voxkey is fully offline.
  command: claude -p --model {model}
                             # any CLI that reads a prompt as its last argument
                             # and prints the result. {model} is substituted.
                             # OpenAI Codex CLI:  codex exec
                             # If the binary is missing the raw transcript is
                             # typed unchanged - nothing breaks.
  model: haiku
  timeout_s: 25              # on timeout the raw transcript is typed instead

log:
  transcripts: false         # true logs what you dictate to journald

window_guard:                 # never type into a window you didn't dictate
                               # into; requires the GNOME extension
  dbus_timeout_ms: 300         # max wait for the extension to confirm the
                               # focused window before an insertion is
                               # blocked and the transcript goes to the
                               # clipboard instead
"""


def _flatten(d, prefix=""):
    out = {}
    for k, v in (d or {}).items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out


def _coerce(default, value):
    if isinstance(default, bool):
        return str(value).strip().lower() not in ("0", "false", "no", "off", "")
    if isinstance(default, int) and not isinstance(default, bool):
        return int(float(value))
    if isinstance(default, float):
        return float(value)
    return str(value)


class Config:
    def __init__(self, values: dict, source: str):
        self._v = values
        self.source = source

    def __getitem__(self, key):
        return self._v[key]

    def get(self, key, default=None):
        return self._v.get(key, default)

    def key_code(self, name_key: str) -> int:
        """Resolve a hotkey setting to an event code; accepts a raw number so
        an unusual keyboard can still be configured."""
        raw = str(self._v.get(name_key, "")).strip()
        if raw.isdigit():
            return int(raw)
        code = KEYS.get(raw.upper().replace("-", "_"))
        if code is None:
            fallback = KEYS[DEFAULTS[name_key]]
            print(f"config: unknown key {raw!r} for {name_key}; "
                  f"using {DEFAULTS[name_key]}", flush=True)
            return fallback
        return code


def load(path: str = None) -> Config:
    path = path or PATH
    values = dict(DEFAULTS)
    source = "defaults"
    try:
        import yaml
        with open(path) as f:
            loaded = _flatten(yaml.safe_load(f) or {})
        for k, v in loaded.items():
            if k in values and v is not None:
                # Per-key, so one unparseable value costs only that key. It
                # used to escape to the handler below, which stopped the loop
                # partway and reported "using defaults" while in fact keeping
                # every key it had already applied and silently defaulting the
                # rest - the outcome depending on dict order.
                try:
                    values[k] = _coerce(DEFAULTS[k], v)
                except (TypeError, ValueError):
                    print(f"config: {k}={v!r} is not a "
                          f"{type(DEFAULTS[k]).__name__}; using "
                          f"{DEFAULTS[k]!r}", flush=True)
            elif k not in values:
                print(f"config: ignoring unknown setting {k!r}", flush=True)
        source = path
    except FileNotFoundError:
        pass
    except Exception as exc:                                  # noqa: BLE001
        print(f"config: {path} unreadable ({type(exc).__name__}: {exc}); "
              "using defaults", flush=True)

    for key, env in ENV.items():
        raw = os.environ.get(env)
        if raw is not None and raw != "":
            values[key] = _coerce(DEFAULTS[key], raw)
    return Config(values, source)


def write_template(path: str = None) -> str:
    """Create the commented config file if absent; return its path."""
    path = path or PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(TEMPLATE)
    return path
