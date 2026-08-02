"""Config precedence and key-resolution tests. Run: python3 test_config.py"""

import os
import tempfile

import config


def _write(text):
    fd, path = tempfile.mkstemp(suffix=".yaml")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    return path


def test_defaults_when_no_file():
    c = config.load("/nonexistent/voxkey.yaml")
    assert c["model"] == "small.en"
    assert c["vad.silence_ms"] == 450
    assert c.source == "defaults"


def test_file_overrides_default_and_nests():
    p = _write("model: base.en\nvad:\n  silence_ms: 300\n")
    try:
        c = config.load(p)
        assert c["model"] == "base.en"
        assert c["vad.silence_ms"] == 300
        assert c["vad.threshold"] == 200          # untouched default
    finally:
        os.unlink(p)


def test_env_beats_file():
    p = _write("model: base.en\n")
    os.environ["VOXKEY_MODEL"] = "small.en"
    try:
        assert config.load(p)["model"] == "small.en"
    finally:
        del os.environ["VOXKEY_MODEL"]
        os.unlink(p)


def test_types_are_coerced_not_strings():
    p = _write("sounds: false\nvolume: 0.5\nvad:\n  silence_ms: 600\n")
    try:
        c = config.load(p)
        assert c["sounds"] is False
        assert isinstance(c["volume"], float) and c["volume"] == 0.5
        assert isinstance(c["vad.silence_ms"], int)
    finally:
        os.unlink(p)


def test_broken_yaml_falls_back_instead_of_crashing():
    p = _write("model: [unclosed\n")
    try:
        c = config.load(p)
        assert c["model"] == "small.en"           # survived
    finally:
        os.unlink(p)


def test_key_names_resolve_to_codes():
    c = config.load("/nonexistent")
    assert c.key_code("hotkey") == 97             # RIGHT_CTRL
    assert c.key_code("cleanup_hotkey") == 100    # RIGHT_ALT


def test_unknown_key_name_falls_back_to_default():
    p = _write("hotkey: NOT_A_KEY\n")
    try:
        assert config.load(p).key_code("hotkey") == 97
    finally:
        os.unlink(p)


def test_numeric_keycode_is_accepted():
    p = _write("hotkey: 58\n")
    try:
        assert config.load(p).key_code("hotkey") == 58
    finally:
        os.unlink(p)


def test_cleanup_command_is_configurable():
    """The polish pass must not be hardwired to one vendor's CLI."""
    c = config.load("/nonexistent")
    assert c["cleanup.command"] == "claude -p --model {model}"

    p = _write("cleanup:\n  command: codex exec\n")
    try:
        assert config.load(p)["cleanup.command"] == "codex exec"
    finally:
        os.unlink(p)

    os.environ["VOXKEY_CLEANUP_COMMAND"] = "llm -m gpt"
    try:
        assert config.load("/nonexistent")["cleanup.command"] == "llm -m gpt"
    finally:
        del os.environ["VOXKEY_CLEANUP_COMMAND"]


def test_no_phantom_settings():
    """Every advertised setting must be one the code actually reads. A knob
    that does nothing is worse than a missing one: typing.backend claimed to
    choose a typing backend and was silently ignored."""
    assert "typing.backend" not in config.DEFAULTS
    for key in config.ENV:
        assert key in config.DEFAULTS, f"{key} has an env var but no default"


if __name__ == "__main__":
    import sys
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print(f"PASS {name}")
            except AssertionError as e:
                fails += 1; print(f"FAIL {name}: {e}")
    sys.exit(1 if fails else 0)
