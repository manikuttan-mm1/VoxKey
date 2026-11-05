# VoxKey

**Push-to-talk dictation for Linux — including GNOME Wayland, where
compositor-keybinding tools cannot work.** Hold a key, speak, and your words
are typed into whatever window has focus — word by word, while you are still
talking. Speech recognition runs entirely on your machine.

```
hold Right Ctrl ──► speak ──► text appears in the focused window
```

No cloud, no API key, no subscription, no account. After a one-time model
download, VoxKey works with the network unplugged.

---

## Why this exists when other tools do this

Most Linux push-to-talk dictation binds the hotkey through the **compositor's**
keybinding system, which needs key-*release* events — available on Hyprland,
Sway and River, but **not on GNOME Wayland**. If you are on stock Ubuntu or
Fedora GNOME, those tools cannot do hold-to-talk.

VoxKey takes a different route: it acts as a transparent input proxy at the
evdev layer, so the hold-to-talk key works regardless of what the compositor
exposes. That is the whole reason this project exists, and it is also the
reason it asks for more trust than a normal app — see the next section.

If you are on Hyprland/Sway/River, [voxtype](https://github.com/peteonrails/voxtype)
is a mature, well-packaged tool doing the compositor-keybinding version of this
idea, and it also supports macOS. Use it. VoxKey is for the GNOME Wayland case,
and adds live word-by-word typing while you speak.

## ⚠️ How it works, and what it can see

Read this before installing. It is not buried, because it should not be.

VoxKey takes **exclusive control of every keyboard on the machine** — it calls
`EVIOCGRAB` on each `/dev/input/event*` device, so the compositor receives
nothing directly from your hardware. Every keystroke you make is then read by
the daemon and re-emitted through one virtual `uinput` device. That indirection
is what lets a trigger key be swallowed cleanly instead of leaking characters
into your window.

What that means, stated plainly:

- **The daemon sees every key you press, including passwords.** It does not log
  them. `log.transcripts` defaults to `false`, and even when enabled it logs
  only dictated phrases, never proxied keystrokes. Verify it yourself:
  `_handle()` and `_consume()` in [`ptt_server.py`](ptt_server.py) are the only
  places keystrokes and transcripts are touched.
- **Installation adds you to the `input` group.** That grants read access to
  all input devices to *any* program you run, not only VoxKey. The installer
  explains this and asks before doing it.
- **Audio never leaves the machine.** Whisper runs locally. The single
  exception is the optional Right Alt polish pass, which sends the transcript
  text (never audio) to whatever CLI you configure. It is off unless that CLI
  is installed.
- **If it crashes you do not lose your keyboard.** Grabs are held by file
  descriptors, so the kernel releases every one the instant the process dies —
  even on `SIGKILL`. A watchdog additionally force-exits if the forward loop
  stalls for 8 seconds, because a hung proxy would be indistinguishable from a
  dead keyboard.

If that trade is not acceptable to you, that is a reasonable conclusion, and a
compositor-keybinding tool is the safer architecture.

## Requirements

**Required** — no desktop environment or compositor is among them. The input
proxy is pure evdev/uinput, so VoxKey does not care what draws your windows:

| | |
|---|---|
| OS | **Linux** — needs `uinput` and `evdev` (`EVIOCGRAB`) |
| Init | systemd (user units) |
| Audio | PipeWire (`pw-record`) |
| Typing | `ydotool` + `ydotoold` |
| Python | 3.9+ with `venv` |
| Disk | ~460 MB for the default model, ~1.5 GB for `distil-medium.en` |
| RAM | ~540 MB with the model warm, ~120 MB once idle (it is released after 15 min unused and reloads in ~1 s while you speak); peaks ~720 MB mid-phrase |
| CPU | ~4 cores for ~1.2 s per phrase; only one inference ever runs at a time |

**Optional** — each is guarded at runtime, so a missing one costs a feature,
never a crash:

| Missing | You lose |
|---|---|
| Wayland + `wl-clipboard` | Shift-to-copy (X11 has no `wl-copy`) |
| GNOME Shell 45–50 | the top-bar recording indicator |
| `sound-theme-freedesktop` | the audio cues — which are the only feedback by design |
| `libnotify` | desktop notifications |
| an LLM CLI | the Right Alt polish pass (see below) |

```bash
# Debian / Ubuntu
sudo apt install ydotool pipewire-bin python3-venv \
                 wl-clipboard sound-theme-freedesktop libnotify-bin
# Fedora
sudo dnf install ydotool pipewire-utils python3 \
                 wl-clipboard sound-theme-freedesktop libnotify
# Arch
sudo pacman -S   ydotool pipewire python \
                 wl-clipboard sound-theme-freedesktop libnotify
# openSUSE
sudo zypper install ydotool pipewire-tools python3 \
                 wl-clipboard sound-theme-freedesktop libnotify-tools
```

`install.sh` detects your package manager and prints the right line for you,
so you do not need to pick from the above by hand. Package names were checked
against each distro's live repositories; if one has drifted, that is a bug
worth reporting.

## Install

```bash
git clone https://github.com/manikuttan-mm1/VoxKey.git
cd VoxKey
./install.sh --check     # verify prerequisites, change nothing
./install.sh             # install
```

`--check` reports your distro, session, package manager and permission state
and exits without touching anything — run it first, especially if you are
reporting a problem.

The installer is idempotent — re-run it after a `git pull`. It detects your
package manager (apt / dnf / pacman / zypper), explains and confirms the
`input` group change, creates a venv, installs the systemd units, and enables
the GNOME indicator if you are on GNOME.

**Log out and back in** afterwards if it added you to the `input` group.

First start downloads the Whisper model; nothing transcribes until it finishes:

```bash
voxkey --logs        # or: journalctl --user -u voxkey -f
```

Removal is `./uninstall.sh`, which stops the daemon, ungrabs your keyboards and
tells you exactly what it deliberately left behind.

## Usage

| Hold | Result |
|---|---|
| **Right Ctrl** | Dictate. Each phrase is typed as soon as you pause. Long phrases stream word-by-word while you speak. Clipboard untouched. |
| **Right Ctrl + Shift** | Same, and the full transcript also goes to the clipboard. Shift may be tapped at any point during the hold. |
| **Right Alt** | Dictate, then polish the whole transcript through the optional cleanup CLI and type it once. ~5 s slower, reads like written text. |

Keys are **held, not tapped**, and must be non-printing. See
[Why single keys](#why-single-non-printing-keys-only) if that seems arbitrary.

### Spoken commands

A command fires only when a **whole** pause-delimited phrase matches it
exactly — so "start a new line of business" dictates that sentence rather than
pressing Enter.

```
"new line"  "new paragraph"  "tab"       "scratch that"   "delete word"
"undo"      "redo"           "select all" "home"  "end"   "escape"
"paste"     "send it"        "period"    "comma"  "question mark"  ...
```

Full list: `voxkey --commands`. There is deliberately no "copy" command —
it would be Ctrl+C, which kills the foreground process in a terminal, and that
is too destructive for something that can fire on a misheard phrase.

### Jargon

Put domain terms in `~/.config/voxkey/vocabulary.txt`, one per line. They are
fed to Whisper as hotwords and to the cleanup pass as preferred spellings, so
"Kubernetes" stops coming out as "coober netties".

### CLI

```
voxkey --commands    list spoken commands       voxkey --logs      follow the log
voxkey --status      health check               voxkey --restart   restart daemon
voxkey --config      show resolved config       voxkey --stop      stop daemon
voxkey --edit        edit config, then restart
voxkey-model         show / switch Whisper model
```

## Optional: AI cleanup

**VoxKey needs no LLM.** Every phrase already gets local cleanup —
[`commands.py:tidy()`](commands.py) strips filler words (`um`, `you know`,
`sort of`) and collapses Whisper's degenerate repetition loops, using plain
regex, no latency, no network.

The Right Alt key adds a second pass through an external CLI for grammar,
capitalisation and inferred punctuation. Configure any command that takes a
prompt as its final argument and prints the result:

```yaml
cleanup:
  command: claude -p --model {model}   # default
  # command: codex exec               # OpenAI Codex CLI
  model: haiku
  timeout_s: 25
```

If the binary is not installed, `ai_cleanup()` returns the transcript
unchanged and Right Alt degrades to "buffer, tidy, type once". Nothing breaks,
nothing is lost, no error. The prompt is vendor-neutral, and a length-ratio
sanity check discards the result if the model does anything other than clean
up.

## Configuration

`~/.config/voxkey/config.yaml` is created, fully commented, on first run.
Every setting also has a `VOXKEY_*` environment override, and env wins over
the file — handy for testing a value via a systemd drop-in without editing
anything. A malformed config is reported and ignored rather than fatal,
because a YAML typo must never cost you your dictation.

Highlights: `hotkey`, `cleanup_hotkey`, `model`, `vad.silence_ms` (pause that
ends a phrase), `vad.threshold` (raise it in a noisy room), `streaming.*`,
`inference.*`, `cleanup.*`, `log.transcripts`. Run `voxkey --config` to see
what is in effect.

### CPU and memory

Only one transcription runs at a time. Interim passes (the words typed while
you speak) and the final pass share a single lock, and an interim pass that
finds the lock held **skips its turn** rather than queueing — it costs one
commit interval of live typing, whereas a delayed final pass costs the text
you actually keep. Before this, both ran at once and asked for 2× the cores
the machine has.

`inference.threads: 0` uses the **P-core count** on a hybrid CPU, else
`min(4, cpu_count)`. CTranslate2 splits each layer evenly and barriers on its
slowest thread, so one thread landing on an efficiency core paces the whole
pass while the fast cores idle at the barrier. On the machine this was tuned on
— a Core Ultra 7 258V, 4 P-cores plus 4 LP-E — `cpu_count` reports 8 and using
8, or even 6, means waiting on an E-core.

Measured with `small.en` int8, real speech, 6 s phrase, one model per process,
randomised order, 10 s idle before each timed pass:

| threads | latency | CPU per phrase | |
|---|---|---|---|
| 2 | 1.76 s | 3.88 s | |
| 3 | 1.39 s | 4.29 s | cheapest sensible |
| **4** | **1.23 s** | **4.86 s** | auto (= P-cores) |
| 5 | 1.49 s | 4.94 s | |
| 6 | 1.46 s | 5.97 s | old default |
| 8 | 1.50 s | 6.82 s | |

Four beats the old `cpu_count - 2` on **both** axes: 16% less latency and 19%
less CPU. Three is 11% cheaper again but 13% slower — set
`inference.threads: 3` if you would rather have the core back.

Two traps if you repeat this, both of which gave a wrong answer here first.
**Cool the chip between passes**: back-to-back runs heat the package until
P-cores drop 4.7 → 4.2 GHz, which inflates latency ~45% and makes 3 threads
look like the winner. A push-to-talk phrase is a 1.3 s burst after a long gap,
so the cool regime is the honest one. And **use one model per process**: every
CTranslate2 model keeps its own thread pool whose idle OpenMP workers spin, so
several models in one interpreter cross-charge CPU between them.

`inference.idle_unload_s` releases the model after 15 minutes unused, taking
the daemon from ~540 MB to ~120 MB. The ~1 s reload starts when you press the
hotkey, so it overlaps you speaking rather than delaying the transcript. Set
it to `0` to keep the model resident permanently.

## Why single non-printing keys only

v1 used a Super+Z chord and twice flooded a window with `zzzz...`. Two
independent causes: `Z` reached the compositor *before* the grab took effect,
and on release the modifier lifted first, leaving `Z` physically held and
autorepeating. A single non-printing key has neither failure mode, so the
config accepts only those: Ctrl, Alt, Meta, Shift, Caps Lock, Menu, Scroll
Lock, Insert, Pause, F13–F16.

## Troubleshooting

| Symptom | Check |
|---|---|
| Nothing happens on hold | `voxkey --status`; then `voxkey --logs` for `PTT disabled: cannot create uinput device` → you are not in the `input` group, or you have not logged out since being added |
| Transcribes but types nothing | `systemctl --user status ydotoold` — the typing backend is separate from the daemon |
| `MICROPHONE PRODUCED NO AUDIO` | `wpctl status`, confirm the default source and that VoxKey may record |
| Long silence on first use | The model is still downloading. `voxkey --logs` |
| Phrases cut off mid-sentence | Raise `vad.silence_ms`; lower `vad.threshold` if quiet speech is missed |
| Random triggering in a noisy room | Raise `vad.threshold` |
| No indicator in the top bar | Wayland requires a full log out/in before a new extension loads |

## Contributing

The interesting logic is unit tested without a microphone, a keyboard or the
Whisper model:

```bash
python3 -m venv venv && ./venv/bin/pip install -r requirements-dev.txt
./venv/bin/python -m pytest -q          # 65 tests
```

`commands.py` (command matching, tidy rules), `config.py` (precedence,
coercion, malformed input), `streaming.py` (LocalAgreement — no duplication,
correct reconstruction) and `ptt_server.py` (the inference guard, thread
resolution, model load/unload lifecycle, window guard) are all covered. Please
keep them green.

`test_transcriber.py` substitutes a stub for `load_whisper`, so the suite never
loads a real model — keep it that way, or the tests start costing 460 MB and
several seconds each.

## Non-goals

- **macOS and Windows.** The design is built on Linux evdev/uinput ioctls.
  This is not portable; it is a rewrite. Use another tool.
- **Sandboxed packaging (Flatpak, Snap).** Both exist to forbid exactly what
  VoxKey needs: raw `/dev/uinput` access, exclusive grabs on
  `/dev/input/event*`, and systemd user units. No permissions flag gets there.
- **A cloud service.** Local inference is the point.
- **Developer-specific features.** VoxKey types into whatever window has
  focus. Nothing in it is code-aware.

## Status

Early. It has run daily on one machine (Ubuntu 26.04, GNOME 49, Wayland,
x86_64) and has **not** yet been installed from scratch on a second one, so
treat `install.sh` and the package lists as unverified beyond that
configuration. Bug reports from other distros are the most useful thing you
can contribute.

## License

MIT — see [LICENSE](LICENSE).

Built on [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and
[CTranslate2](https://github.com/OpenNMT/CTranslate2), with
[ydotool](https://github.com/ReimuNotMoe/ydotool) for typing. The input-proxy
approach follows the path worn by [keyd](https://github.com/rvaiya/keyd) and
[kmonad](https://github.com/kmonad/kmonad).
