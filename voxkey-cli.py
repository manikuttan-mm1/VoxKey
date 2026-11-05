#!/usr/bin/env python3
"""voxkey control CLI: reference, status, config, service control.

Dictation itself is the daemon's job (hold a key and speak); this exists so
the parts you cannot see - which commands exist, what config is in force,
whether the thing is even running - are one command away.
"""

import os
import subprocess
import sys

HOME = os.path.expanduser("~")
PKG = os.path.join(HOME, ".local/share/voxkey")
sys.path.insert(0, PKG)

USAGE = """voxkey - local push-to-talk dictation

  voxkey --commands     spoken command reference
  voxkey --status       daemon state, keys, models, config in force
  voxkey --config       print the config file path and contents
  voxkey --edit         open the config in $EDITOR, then restart
  voxkey --logs         follow the daemon log
  voxkey --restart      restart the daemon
  voxkey --stop         stop dictation (keyboards return to normal)

Hold a key and speak:
  Right Ctrl            dictate; words are typed as you pause
  Right Ctrl + Shift    same, and copy the whole transcript
  Right Alt             dictate, then polish with Claude before typing
"""


def sh(*args):
    return subprocess.run(args, check=False)


def active():
    r = subprocess.run(["systemctl", "--user", "is-active", "voxkey"],
                       capture_output=True, text=True)
    return r.stdout.strip()


def status():
    import config
    cfg = config.load()
    state = active()
    print(f"daemon:  {state}")
    print(f"config:  {cfg.source}")
    print(f"keys:    dictate={cfg['hotkey']}  "
          f"cleanup={cfg['cleanup_hotkey']}  (+Shift = copy too)")
    print(f"model:   {cfg['model']}   "
          f"streaming={'on' if cfg['streaming.enabled'] else 'off'}"
          f" ({cfg['streaming.model']} after {cfg['streaming.after_s']}s)")
    # Config, not what the daemon currently holds - it runs in another process.
    threads = cfg.get("inference.threads", 0)
    unload = cfg.get("inference.idle_unload_s", 0)
    print(f"cpu:     {threads if threads else 'auto'} threads for "
          f"{cfg['model']}, {cfg['streaming.threads']} for "
          f"{cfg['streaming.model']}; one inference at a time")
    memory = f"model released after {unload}s idle" if unload \
        else "model always resident"
    print(f"memory:  {memory}")
    print(f"pause:   {cfg['vad.silence_ms']}ms ends a phrase; "
          f"phrases capped at {cfg['vad.max_phrase_s']}s")
    print(f"sounds:  {'on' if cfg['sounds'] else 'off'} "
          f"at {int(float(cfg['volume'])*100)}%")
    print(f"privacy: transcripts are "
          f"{'LOGGED' if cfg['log.transcripts'] else 'not logged'}")
    vocab = os.path.join(HOME, ".config/voxkey/vocabulary.txt")
    if os.path.exists(vocab):
        n = sum(1 for ln in open(vocab)
                if ln.strip() and not ln.startswith("#"))
        print(f"vocab:   {n} terms ({vocab})")
    if state != "active":
        print("\nnot running:  systemctl --user start voxkey")


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "--help"

    if arg in ("--commands", "-c", "commands"):
        import commands
        print(commands.listing())
    elif arg in ("--status", "-s", "status"):
        status()
    elif arg in ("--config", "config"):
        import config
        path = config.write_template()
        print(f"# {path}\n")
        print(open(path).read())
    elif arg in ("--edit", "edit"):
        import config
        path = config.write_template()
        sh(os.environ.get("EDITOR", "nano"), path)
        sh("systemctl", "--user", "restart", "voxkey")
        print("restarted")
    elif arg in ("--logs", "-f", "logs"):
        sh("journalctl", "--user", "-u", "voxkey", "-f", "-o", "cat")
    elif arg in ("--restart", "restart"):
        sh("systemctl", "--user", "restart", "voxkey")
        print("restarted")
    elif arg in ("--stop", "stop"):
        sh("systemctl", "--user", "stop", "voxkey")
        print("stopped; keyboards are back to normal")
    else:
        print(USAGE)


if __name__ == "__main__":
    main()
