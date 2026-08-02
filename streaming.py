"""Local-agreement commitment for live (word-by-word) dictation.

The problem: to type while someone is still speaking, you must transcribe an
unfinished utterance, and Whisper happily rewrites its own guess as more
audio arrives ("I want to" -> "I wanted to see"). Typing every hypothesis
would need backspacing, which is destructive in a terminal and looks awful.

LocalAgreement-2 (from Whisper-Streaming, Machacek et al. 2023): only commit
a word once TWO consecutive hypotheses agree on it, in position. Agreement is
strong evidence the word is settled, so committed text is never taken back
and nothing needs erasing. Words the model is still unsure about simply wait.

The cost is latency of exactly one polling interval, and the benefit is that
output is append-only, which is the property that makes this safe to point at
an arbitrary application.

Pure logic, no audio and no model: see test_streaming.py.
"""

import re

_NORM = re.compile(r"[^\w']+")


def _key(word: str) -> str:
    """Comparison key: case and punctuation must not block agreement, since
    Whisper re-punctuates constantly as context grows."""
    return _NORM.sub("", word).lower()


def _common_prefix(a: list, b: list) -> int:
    n = 0
    for x, y in zip(a, b):
        if _key(x) != _key(y):
            break
        n += 1
    return n


class LocalAgreement:
    """Tracks one phrase. feed() consumes hypotheses, finalize() closes it."""

    def __init__(self):
        self.committed = []          # words already typed
        self._prev = []              # previous hypothesis, uncommitted tail

    def feed(self, hypothesis: list) -> list:
        """Take the newest full-phrase hypothesis; return words to type now."""
        if not hypothesis:
            return []
        n = _common_prefix(self.committed, hypothesis)
        if n < len(self.committed):
            # The model contradicted something already typed. It cannot be
            # unsaid, so keep it and resynchronise on what follows rather
            # than duplicating the disputed words.
            tail = hypothesis[len(self.committed):] \
                if len(hypothesis) > len(self.committed) else []
            self._prev = tail
            return []
        new_tail = hypothesis[len(self.committed):]
        agreed = _common_prefix(self._prev, new_tail)
        # Never commit the hypothesis's LAST word even when it agrees: it sits
        # at the audio boundary, so it is the one most likely to be revised
        # ("see" -> "seen") once the next chunk arrives. One interval of extra
        # latency buys immunity from the only mistake we cannot undo.
        agreed = min(agreed, max(0, len(new_tail) - 1))
        self._prev = new_tail
        if agreed == 0:
            return []
        words = new_tail[:agreed]
        self.committed.extend(words)
        self._prev = new_tail[agreed:]
        return words

    def finalize(self, final: list) -> list:
        """Phrase is over: return whatever the final transcript adds."""
        n = _common_prefix(self.committed, final)
        rest = final[n:] if n == len(self.committed) else final[len(self.committed):]
        self.committed = list(final)
        self._prev = []
        return [w for w in rest if w]

    def reset(self) -> None:
        self.committed = []
        self._prev = []
