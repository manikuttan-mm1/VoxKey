"""Tests for the window-match safety guard. Run: python3 test_window_guard.py

The invariant that matters: nothing is ever typed unless the window
currently focused is provably the same one focused when dictation started.
Any doubt - extension absent, a bad reply, a timeout - must block typing,
never allow it. A second invariant, just as important: once a mismatch
trips, the clipboard fallback must hold only what never got typed - never
the whole transcript, or words typed before the trip get duplicated.
"""

import subprocess
import threading
import time
from contextlib import contextmanager

import ptt_server as ps


@contextmanager
def fake_gdbus(fn):
    """Replace the subprocess.run call get_focused_window_id() makes.
    fn(*args, **kwargs) -> a subprocess.CompletedProcess-like object,
    or raises to simulate subprocess.run itself failing."""
    original = ps.subprocess.run
    ps.subprocess.run = fn
    try:
        yield
    finally:
        ps.subprocess.run = original


class Result:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout
        self.returncode = returncode


def test_parses_a_real_shaped_reply():
    # Confirmed live on a real GNOME Wayland session against a uint32
    # method (GetConnectionUnixProcessID): gdbus prints an integer out-arg
    # as "(uint32 4063,)"; get_id() is guint64, so our interface declares
    # "t" and this checks the analogous uint64 tag.
    with fake_gdbus(lambda *a, **kw: Result("(uint64 1234, 'gnome-terminal-server',)\n")):
        assert ps.get_focused_window_id() == 1234


def test_none_on_nonzero_returncode():
    # Extension not installed/enabled, or the method doesn't exist.
    with fake_gdbus(lambda *a, **kw: Result("", returncode=1)):
        assert ps.get_focused_window_id() is None


def test_none_on_malformed_output():
    with fake_gdbus(lambda *a, **kw: Result("not a gvariant tuple\n")):
        assert ps.get_focused_window_id() is None


def test_none_on_timeout():
    def raise_timeout(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="gdbus", timeout=0.3)
    with fake_gdbus(raise_timeout):
        assert ps.get_focused_window_id() is None


def test_none_on_missing_gdbus_binary():
    def raise_oserror(*a, **kw):
        raise OSError("no such file")
    with fake_gdbus(raise_oserror):
        assert ps.get_focused_window_id() is None


def test_guard_allows_insertion_when_window_still_matches():
    with fake_gdbus(lambda *a, **kw: Result("(uint64 1234, '',)\n")):
        guard = ps.WindowGuard(1234)
        assert guard._verify() is True
        assert guard.had_mismatch is False


def test_guard_blocks_when_window_changed():
    with fake_gdbus(lambda *a, **kw: Result("(uint64 9999, '',)\n")):
        guard = ps.WindowGuard(1234)
        assert guard._verify() is False
        assert guard.had_mismatch is True


def test_guard_stays_blocked_even_if_focus_returns():
    calls = {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        # First check: different window. Every later check: back to the
        # origin. A non-sticky guard would let insertion resume here.
        return Result("(uint64 9999, '',)\n") if calls["n"] == 1 \
            else Result("(uint64 1234, '',)\n")

    with fake_gdbus(flaky):
        guard = ps.WindowGuard(1234)
        assert guard._verify() is False
        guard._last_check = 0.0          # bypass the recheck-interval cache
        assert guard._verify() is False, "must stay blocked after a mismatch"


def test_guard_blocks_from_construction_when_origin_unknown():
    # get_focused_window_id() returned None at hotkey-press time (no
    # extension, non-GNOME session, ...) - nothing must ever be typed.
    with fake_gdbus(lambda *a, **kw: Result("(uint64 1234, '',)\n")):
        guard = ps.WindowGuard(None)
        assert guard.had_mismatch is True
        assert guard._verify() is False


def test_guard_matches_when_origin_and_current_are_both_zero():
    # id 0 means "nothing focused" on the extension side. If the hotkey was
    # pressed with nothing focused and still nothing is focused, that's a
    # legitimate (if unusual) match - not itself a wildcard for anything.
    with fake_gdbus(lambda *a, **kw: Result("(uint64 0, '',)\n")):
        guard = ps.WindowGuard(0)
        assert guard._verify() is True


def test_guard_zero_is_not_a_wildcard_for_a_real_origin():
    # A real origin window followed by "nothing focused" must still block -
    # 0 must never be treated as "matches anything".
    with fake_gdbus(lambda *a, **kw: Result("(uint64 0, '',)\n")):
        guard = ps.WindowGuard(1234)
        assert guard._verify() is False


def test_guard_recheck_is_throttled():
    calls = {"n": 0}

    def counting(*a, **kw):
        calls["n"] += 1
        return Result("(uint64 1234, '',)\n")

    with fake_gdbus(counting):
        guard = ps.WindowGuard(1234)
        guard._verify()
        guard._verify()
        guard._verify()
        assert calls["n"] == 1, "calls inside RECHECK_MIN_INTERVAL_S must be cached"


def test_blocked_type_out_preserves_text_instead_of_typing():
    with fake_gdbus(lambda *a, **kw: Result("(uint64 9999, '',)\n")):
        guard = ps.WindowGuard(1234)
        guard.type_out("hello world ")
        assert guard.blocked_text == "hello world "


def test_clipboard_fallback_must_not_include_text_typed_before_the_trip():
    """The scenario the independent review flagged: phrases typed
    successfully before a mid-session mismatch must not reappear in
    blocked_text, or pasting it later duplicates them."""
    calls = {"n": 0}

    def matches_then_diverges(*a, **kw):
        calls["n"] += 1
        return Result("(uint64 1234, '',)\n") if calls["n"] == 1 \
            else Result("(uint64 9999, '',)\n")

    with fake_gdbus(matches_then_diverges):
        guard = ps.WindowGuard(1234)
        guard.type_out("phrase one ")     # matches -> typed for real
        guard._last_check = 0.0           # force a fresh check, as if time
                                           # had passed between phrases
        guard.type_out("phrase two ")     # window changed -> blocked
        assert guard.blocked_text == "phrase two ", guard.blocked_text
        assert "phrase one" not in guard.blocked_text


def test_verify_is_thread_safe_under_concurrent_callers():
    """_consume and _stream_worker call the same WindowGuard instance from
    two threads at once. A slow, artificially-delayed fake D-Bus call
    forces both threads to race into _verify() together; the lock added
    after the independent review must serialize them so the sticky
    guarantee survives regardless of interleaving."""
    calls = {"n": 0}
    lock = threading.Lock()

    def slow_mismatch(*a, **kw):
        with lock:
            calls["n"] += 1
        time.sleep(0.05)
        return Result("(uint64 9999, '',)\n")

    with fake_gdbus(slow_mismatch):
        guard = ps.WindowGuard(1234)
        results = []

        def worker():
            results.append(guard._verify())

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert all(r is False for r in results), results
        assert guard.had_mismatch is True
        # The lock should collapse concurrent callers landing in the same
        # window into far fewer than 8 real D-Bus calls.
        assert calls["n"] < 8, calls["n"]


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
