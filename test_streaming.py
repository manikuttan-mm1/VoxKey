"""Tests for local-agreement commitment. Run: python3 test_streaming.py

The invariant that matters: concatenating everything the daemon types must
equal the final transcript, with no word typed twice and none dropped.
"""

from streaming import LocalAgreement


def run(hypotheses, final):
    """Simulate a phrase; return (typed_words, committed)."""
    la = LocalAgreement()
    typed = []
    for h in hypotheses:
        typed += la.feed(h.split())
    typed += la.finalize(final.split())
    return typed, la.committed


def test_nothing_committed_from_a_single_hypothesis():
    la = LocalAgreement()
    assert la.feed("hello world".split()) == []      # needs a second look


def test_agreement_commits_the_stable_prefix():
    la = LocalAgreement()
    la.feed("I want".split())
    assert la.feed("I want to".split()) == ["I", "want"]


def test_model_revision_is_not_typed_twice():
    typed, _ = run(["I want", "I wanted to", "I wanted to see"],
                   "I wanted to see it")
    assert typed.count("wanted") <= 1, typed
    assert " ".join(typed) == "I wanted to see it", typed


def test_full_utterance_reconstructs_exactly():
    hyps = ["the pipeline", "the pipeline runs",
            "the pipeline runs every", "the pipeline runs every night"]
    typed, committed = run(hyps, "the pipeline runs every night")
    assert " ".join(typed) == "the pipeline runs every night"
    assert committed == "the pipeline runs every night".split()


def test_punctuation_and_case_do_not_block_agreement():
    la = LocalAgreement()
    la.feed("load the data".split())
    # Agreement is case/punctuation blind, and the NEWER spelling is typed
    # (later hypotheses have more context). "data" is held back as the
    # boundary word.
    out = la.feed("Load the data,".split())
    assert out == ["Load", "the"], out


def test_finalize_alone_types_everything():
    la = LocalAgreement()
    assert la.finalize("short phrase".split()) == ["short", "phrase"]


def test_empty_and_silence_are_safe():
    la = LocalAgreement()
    assert la.feed([]) == []
    assert la.finalize([]) == []


def test_no_duplication_when_final_shrinks():
    la = LocalAgreement()
    la.feed("one two three".split())
    la.feed("one two three".split())             # commits one two three
    out = la.finalize("one two".split())         # model dropped a word
    assert out == [], out                        # never retype, never erase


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
