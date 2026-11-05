"""Transcriber: the inference guard, thread resolution, model lifecycle.

Run: python3 test_transcriber.py   (or via pytest with the rest of the suite)

No Whisper model is ever loaded here. Transcriber takes a `loader` so a stub
stands in for the real 460 MB build, which is also what keeps importing
ptt_server cheap.
"""
import array
import os
import threading
import time

import ptt_server as ps


class FakeSegment:
    def __init__(self, text):
        self.text = text


class Tracker:
    """Counts transcribe() bodies active across ALL models at once.

    Shared between both stubs on purpose: a per-model counter cannot see the
    thing the guard exists to prevent, which is the main model and the stream
    model running at the same time. Each would report a peak of 1.
    """

    def __init__(self):
        self.live = 0
        self.peak = 0
        self._m = threading.Lock()

    def enter(self):
        with self._m:
            self.live += 1
            self.peak = max(self.peak, self.live)

    def exit(self):
        with self._m:
            self.live -= 1


class StubModel:
    """Counts transcribe() calls; optionally blocks or raises.

    `hold` is a real sleep rather than an Event, because the concurrency tests
    below must be capable of failing: a stub that returns instantly is
    serialised by the GIL alone, so a peak-concurrency assertion over it holds
    whether or not the guard exists.
    """

    def __init__(self, text="hello world", raises=None, hold=0.0,
                 tracker=None):
        self.text = text
        self.calls = 0
        self.raises = raises
        self.hold = hold
        self.threads_seen = None
        self.tracker = tracker or Tracker()

    def transcribe(self, audio, **kw):
        self.calls += 1
        self.tracker.enter()
        try:
            if self.raises:
                raise self.raises
            if self.hold:
                time.sleep(self.hold)
            return iter([FakeSegment(self.text)]), None
        finally:
            self.tracker.exit()


def make(text="hello world", raises=None, threads_box=None, hold=0.0,
         main_hold=None, stream_hold=None):
    """A Transcriber whose loader hands back stubs, janitor not started.

    main_hold / stream_hold override `hold` per model, so a test can make one
    pass slow without also slowing the other - the flaw that made an earlier
    version of these tests pass with the guard removed.
    """
    built = {}
    tracker = Tracker()

    def loader(name, threads):
        h = hold
        if name == ps.MODEL_NAME and main_hold is not None:
            h = main_hold
        elif name == ps.STREAM_MODEL_NAME and stream_hold is not None:
            h = stream_hold
        m = StubModel(text=text, raises=raises, hold=h, tracker=tracker)
        m.threads_seen = threads
        built[name] = m
        if threads_box is not None:
            threads_box.append((name, threads))
        return m

    ts = ps.Transcriber(loader=loader, start_janitor=False)
    ts._test_tracker = tracker
    return ts, built


PCM = array.array("h", [0] * 16000)


# --- the guard -------------------------------------------------------------

def test_interim_skips_while_final_in_flight():
    ts, built = make()
    ts.interim(PCM)                                   # load the stream model
    stream = built[ps.STREAM_MODEL_NAME]
    before = stream.calls
    ts.infer_lock.acquire()                           # stand in for a final pass
    try:
        assert ts.interim(PCM) == "", "interim must skip, not queue"
    finally:
        ts.infer_lock.release()
    assert stream.calls == before, \
        f"skipped interim still ran inference ({stream.calls} vs {before})"


def test_interim_runs_when_lock_is_free():
    ts, built = make(text="live words")
    out = ts.interim(PCM)
    assert out == "live words", out
    assert built[ps.STREAM_MODEL_NAME].calls == 1


def test_skipped_interim_types_nothing():
    """The contract that makes skipping safe: an empty hypothesis reaches
    LocalAgreement as [] and commits no words, exactly like a pass that heard
    silence. This is why _stream_worker needs no skip-handling of its own."""
    from streaming import LocalAgreement
    agree = LocalAgreement()
    import commands as cmds
    assert agree.feed(cmds.tidy("").split()) == []
    assert agree.committed == []


def test_final_pass_waits_instead_of_being_skipped():
    """Only interim yields. A final pass that finds the guard held must block
    and then run, never return empty -- it produces the text that is kept.

    The stream stub sleeps and the main stub does not, so the ONLY thing that
    can delay the final pass is infer_lock. Remove the guard from interim() and
    this fails: the final pass completes immediately instead of waiting.
    """
    ts, built = make(stream_hold=0.6, main_hold=0.0)
    ts.interim(PCM)                                   # build the stream model

    started = threading.Event()

    def hold_interim():
        started.set()
        ts.interim(PCM)

    threading.Thread(target=hold_interim, daemon=True).start()
    started.wait(2)
    time.sleep(0.15)                                  # interim now holds it

    done = []
    t = threading.Thread(target=lambda: done.append(ts.from_pcm(PCM)),
                         daemon=True)
    t0 = time.monotonic()
    t.start()
    t.join(5)
    waited = time.monotonic() - t0

    assert done == ["hello world"], done
    assert waited > 0.25, \
        f"final pass did not wait for the in-flight interim ({waited:.3f}s)"
    assert ts._test_tracker.peak == 1, \
        f"{ts._test_tracker.peak} inferences overlapped"


def test_interim_releases_lock_on_exception():
    ts, built = make()
    ts.interim(PCM)
    built[ps.STREAM_MODEL_NAME].raises = RuntimeError("boom")
    try:
        ts.interim(PCM)
    except RuntimeError:
        pass
    assert ts.infer_lock.acquire(blocking=False), \
        "infer_lock leaked after a failed interim pass"
    ts.infer_lock.release()


def test_only_one_inference_at_a_time():
    """Hammer both paths concurrently and assert nothing ever overlaps.

    Both stubs sleep, so without the guard the GIL releases during sleep and
    genuine overlap is observable -- which is what makes this test able to
    fail. A zero-duration stub would keep peak at 1 on its own and assert
    nothing.
    """
    ts, _ = make(hold=0.05)
    ts.interim(PCM)
    ts._test_tracker.peak = 0                         # ignore the warm-up

    threads = [threading.Thread(target=ts.from_pcm, args=(PCM,))
               for _ in range(4)]
    threads += [threading.Thread(target=ts.interim, args=(PCM,))
                for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert ts._test_tracker.peak == 1, \
        f"{ts._test_tracker.peak} inferences ran at once; the guard failed"
    assert ts._test_tracker.live == 0, "an inference never finished"


def test_final_passes_are_still_serialised_with_each_other():
    """The rename from self.lock must not have lost the original guarantee."""
    ts, _ = make(main_hold=0.05)
    ts._test_tracker.peak = 0
    threads = [threading.Thread(target=ts.from_pcm, args=(PCM,))
               for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert ts._test_tracker.peak == 1, ts._test_tracker.peak


def test_unload_cannot_drop_a_model_mid_inference():
    """Why infer_lock guards the model reference and not just the inference:
    the janitor must not be able to swap self.model out from under _run."""
    ts, _ = make(main_hold=0.5)
    results = []
    t = threading.Thread(target=lambda: results.append(ts.from_pcm(PCM)),
                         daemon=True)
    t.start()
    time.sleep(0.15)                                  # inference in flight
    ts._model_last_used = time.monotonic() - (ps.MODEL_IDLE_UNLOAD_S + 60)
    t0 = time.monotonic()
    unloaded = ts._maybe_unload_main()
    blocked = time.monotonic() - t0
    t.join(5)
    assert results == ["hello world"], results
    assert unloaded is True
    assert blocked > 0.2, \
        f"unload did not wait for the in-flight inference ({blocked:.3f}s)"


def test_stream_unload_waits_for_an_inference_in_flight():
    """Clearing _stream_model mid-pass frees nothing (interim holds a local
    reference), so the janitor must skip that tick rather than pretend."""
    ts, _ = make(stream_hold=0.5)
    ts.interim(PCM)
    ts._stream_last_used = time.monotonic() - (ps.STREAM_IDLE_UNLOAD_S + 60)
    t = threading.Thread(target=ts.interim, args=(PCM,), daemon=True)
    t.start()
    time.sleep(0.15)                                  # interim in flight
    assert ts._maybe_unload_stream() is False, \
        "unloaded mid-pass, which frees nothing"
    assert ts._stream_model is not None
    t.join(5)
    # That pass re-stamped _stream_last_used, so age it again before the
    # second check - otherwise this asserts nothing about the lock.
    ts._stream_last_used = time.monotonic() - (ps.STREAM_IDLE_UNLOAD_S + 60)
    assert ts._maybe_unload_stream() is True          # fine once idle again
    assert ts._stream_model is None


def test_consume_survives_a_transcription_failure():
    """A lazy load can fail at dictation time, where it used to fail only at
    startup. _consume must report it, not die and leave the hold silent."""
    import queue
    ts, built = make()
    built[ps.MODEL_NAME].raises = RuntimeError("model gone")
    ptt = ps.PTT.__new__(ps.PTT)                       # no uinput, no grabs
    ptt.ts = ts
    states, beeps = [], []
    orig_state, orig_beep = ps.set_state, ps.beep
    ps.set_state, ps.beep = states.append, beeps.append
    try:
        q = queue.Queue()
        q.put(array.array("h", [0] * 8000))
        q.put(None)
        texts = []
        ptt._consume(q, texts, [], False, None, None)  # must return, not raise
    finally:
        ps.set_state, ps.beep = orig_state, orig_beep
    assert texts == [], texts
    assert "error" in states, f"user was not told: states={states}"
    assert "error" in beeps, f"no audible cue: beeps={beeps}"


# --- thread resolution -----------------------------------------------------

def test_auto_threads_uses_the_fast_core_count_on_hybrid():
    """CTranslate2 barriers on its slowest thread, so on a 4P+4E chip the
    right answer is 4, not the 8 that os.cpu_count() reports."""
    assert ps.auto_threads(0, cpus=8, fast_cores=4) == 4
    assert ps.auto_threads(0, cpus=24, fast_cores=8) == 8
    assert ps.auto_threads(0, cpus=6, fast_cores=2) == 2


def test_auto_threads_caps_at_four_without_hybrid_info():
    assert ps.auto_threads(0, cpus=8, fast_cores=0) == 4
    assert ps.auto_threads(0, cpus=16, fast_cores=0) == 4
    assert ps.auto_threads(0, cpus=4, fast_cores=0) == 4


def test_auto_threads_respects_small_boxes():
    assert ps.auto_threads(0, cpus=2, fast_cores=0) == 2
    assert ps.auto_threads(0, cpus=1, fast_cores=0) == 1
    # A hybrid claim wider than the machine must not win.
    assert ps.auto_threads(0, cpus=2, fast_cores=8) == 2


def test_performance_cores_parses_a_cpulist_or_reports_none():
    n = ps.performance_cores()
    assert isinstance(n, int) and n >= 0
    if os.path.exists("/sys/devices/cpu_core/cpus"):
        assert n > 0, "hybrid CPU present but no P-cores counted"
    else:
        assert n == 0


def test_explicit_threads_win():
    assert ps.auto_threads(6, cpus=8) == 6
    assert ps.auto_threads(1, cpus=8) == 1
    assert ps.auto_threads(12, cpus=8) == 12


def test_nonsense_thread_counts_do_not_reach_ctranslate2():
    """_coerce will happily produce a negative from the config file, and
    cpu_threads=-1 is not CTranslate2's problem to validate."""
    assert ps.auto_threads(-1, cpus=8, fast_cores=0) == 4
    assert ps.auto_threads(-99, cpus=2, fast_cores=0) == 2
    assert ps.auto_threads(0, cpus=None) >= 1


def test_loader_receives_configured_threads():
    box = []
    ts, _ = make(threads_box=box)
    ts.interim(PCM)
    names = dict(box)
    assert names[ps.MODEL_NAME] == ps.MODEL_THREADS, names
    assert names[ps.STREAM_MODEL_NAME] == ps.STREAM_THREADS, names


# --- lifecycle -------------------------------------------------------------

def test_main_model_loaded_eagerly():
    """Startup must still block on the model: the installer and README both
    promise the first-run download happens before dictation is possible."""
    box = []
    ps.Transcriber(loader=lambda n, t: box.append(n) or StubModel(),
                   start_janitor=False)
    assert box == [ps.MODEL_NAME], box


def test_main_model_reused_across_calls():
    box = []
    ts, _ = make(threads_box=box)
    ts.from_pcm(PCM)
    ts.from_pcm(PCM)
    assert [n for n, _ in box] == [ps.MODEL_NAME], box


def test_main_model_unloads_when_idle_then_reloads():
    box = []
    ts, _ = make(threads_box=box)
    ts._model_last_used = time.monotonic() - (ps.MODEL_IDLE_UNLOAD_S + 60)
    assert ts._maybe_unload_main() is True
    assert ts.model is None
    ts.from_pcm(PCM)                                  # must transparently reload
    assert ts.model is not None
    assert [n for n, _ in box] == [ps.MODEL_NAME, ps.MODEL_NAME], box


def test_main_model_kept_while_recently_used():
    ts, _ = make()
    ts.from_pcm(PCM)
    assert ts._maybe_unload_main() is False
    assert ts.model is not None


def test_idle_unload_disabled_never_unloads(monkeypatch=None):
    ts, _ = make()
    original = ps.MODEL_IDLE_UNLOAD_S
    ps.MODEL_IDLE_UNLOAD_S = 0
    try:
        ts._model_last_used = time.monotonic() - 10_000
        assert ts._maybe_unload_main() is False
        assert ts.model is not None
    finally:
        ps.MODEL_IDLE_UNLOAD_S = original


def test_stream_model_unloads_when_idle():
    ts, _ = make()
    ts.interim(PCM)
    assert ts._stream_model is not None
    ts._stream_last_used = time.monotonic() - (ps.STREAM_IDLE_UNLOAD_S + 60)
    assert ts._maybe_unload_stream() is True
    assert ts._stream_model is None


def test_unload_does_not_disturb_vocabulary():
    """_dictate reads ts.vocab for the cleanup pass, so it must survive an
    unload - it has nothing to do with model residency."""
    ts, _ = make()
    vocab, hotwords = ts.vocab, ts.hotwords
    ts._model_last_used = time.monotonic() - (ps.MODEL_IDLE_UNLOAD_S + 60)
    ts._maybe_unload_main()
    assert ts.vocab == vocab
    assert ts.hotwords == hotwords


if __name__ == "__main__":
    import sys
    fails = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        try:
            fn()
            print(f"PASS {name}")
        except Exception as exc:                              # noqa: BLE001
            fails += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"\n{fails} failure(s)")
    sys.exit(1 if fails else 0)
