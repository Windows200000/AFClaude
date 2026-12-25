"""Which parts of an owner's message no decision quotes yet (D-588): the message is cut into sentences, every
entry's quote is laid over it, and what stays bare is listed, so nothing the owner said gets lost in storing.
Pure text work: actions.py supplies the messages, the quotes and the marks."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

MIN_WORDS = 2       # a bare stretch of one word ("ok", "yes") is not a part
# a quote below this is not laid over a message: it would cover by accident (owner_words' minimum for a proof)
MIN_QUOTE_WORDS, MIN_QUOTE_CHARS = 3, 12
CUT_RE = re.compile(r'"\s*(?:\.\.\.|…)\s*"|\.\.\.|…')         # between the quotes of one entry, or inside one
SENTENCE_RE = re.compile(r"(?<=[.!?;])\s+|\n+")


def _norm(text: str) -> str:
    return " ".join(text.split())


def segments(words: str) -> list[str]:
    """The stretches of an entry's `words` that must occur in a message as they are."""
    out = [_norm(s).strip('" ').casefold() for s in CUT_RE.split(words or "")]
    return [s for s in out if len(s.split()) >= MIN_QUOTE_WORDS or len(s) >= MIN_QUOTE_CHARS]


def part_id(part: str) -> str:
    return hashlib.sha256(part.encode()).hexdigest()[:6]


def uncovered(message: str, quotes: Iterable[str]) -> list[str]:
    """The parts of `message` no quote (`words` of an entry) covers, in order."""
    sentences = [s for s in (_norm(x) for x in SENTENCE_RE.split(message)) if s]
    text = " ".join(sentences)
    low = text.lower()                  # not casefold: the positions must stay the text's
    bare = [True] * len(text)
    for words in quotes:
        for seg in segments(words):
            i = low.find(seg)
            while i >= 0:
                bare[i:i + len(seg)] = [False] * len(seg)
                i = low.find(seg, i + 1)
    out: list[str] = []
    pos = 0
    for s in sentences:
        run = ""
        for i in range(pos, pos + len(s) + 1):
            if i < pos + len(s) and bare[i]:
                run += text[i]
                continue
            run = run.strip(" ,.;:!?-\"'()")
            if len(re.findall(r"\w+", run)) >= MIN_WORDS:
                out.append(run)
            run = ""
        pos += len(s) + 1
    return out
