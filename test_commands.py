"""Unit tests for the spoken-command and tidy rules (no mic, no keyboard).

    python3 -m pytest ~/.local/share/voxkey/test_commands.py -q
"""

import commands as c


def test_exact_phrase_only():
    assert c.match_command("new line")[0] == "key"
    assert c.match_command("New line.")[0] == "key"        # case+punctuation
    assert c.match_command("start a new line of business") is None
    assert c.match_command("the period was long") is None


def test_command_kinds():
    assert c.match_command("scratch that") == ("scratch", 1)
    assert c.match_command("period") == ("text", ".")
    assert c.match_command("send it")[0] == "key"
    assert c.match_command("") is None


def test_tidy_removes_fillers():
    assert c.tidy("um so the pipeline uh runs nightly") == \
        "so the pipeline runs nightly"
    assert c.tidy("you know, it works") == "it works"


def test_tidy_kills_degenerate_repeats():
    assert c.tidy("halle halle halle halle halle") == "halle"
    assert c.tidy("very very good") == "very very good"    # 2x is natural


def test_tidy_preserves_normal_text():
    s = "Deploy the Kubernetes config, then restart job 2."
    assert c.tidy(s) == s


def test_tidy_fixes_spacing():
    assert c.tidy("hello , world .") == "hello, world."


if __name__ == "__main__":
    import sys
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                fails += 1
                print(f"FAIL {name}: {e}")
    sys.exit(1 if fails else 0)
