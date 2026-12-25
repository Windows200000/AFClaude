"""The checks a new decision passes before it is saved (D-588, D-593): which current entries are closest to it
(so each is judged fits | refines | replaces | conflicts) and whether the owner's words read as a "maybe". Deterministic, no model call: a weighted word overlap over title, words, summary,
keywords and scope, rare words counting more, raised by shared (rare) topics."""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

SHOWN = 12          # the closest entries shown: 11 held the older one of all 21 pairs known to contradict
TERM_CAP = 16       # one term counts at most this often (field weights included) per entry
LENGTH = 0.65       # how much a long entry is discounted (0 none, 1 full cosine)
TOPIC = 0.3         # weight of a shared topic, the rarer the topic the more
FIELDS = (("title", 3.0), ("words", 2.0), ("summary", 1.0), ("keywords", 2.0), ("scope", 0.5))
STOP = frozenset("""a an the and or of to in on for is are be it its this that these those with as at by from not no
so if then than also when what how which who whom will would can could should shall may might must do does did done
have has had been being was were i you we they he she my your our their his her me us them up out off over under
again more most some any all each every just only very too own same other such here there now but because while into
about after before between through during until both few new use used uses using one two like get gets got make
makes made see dont doesnt isnt wont cant im ill ive thats theres whats lets owner owners decision task manager
afclaude claude session sessions""".split())
MAYBE_RE = re.compile(r"\b(may ?be|might|probably|perhaps|possibly|i think|i guess|i suppose|idk|not sure|"
                      r"no idea|dunno|kind ?of|afaik)\b", re.IGNORECASE)
ID_RE = re.compile(r"\b[DM]-\d{3,}\b")


def _stem(w: str) -> str:
    for s in ("ations", "ation", "ings", "ing", "edly", "ed", "es", "s", "ly"):
        if len(w) - len(s) >= 3 and w.endswith(s):
            w = w[:-len(s)]
            break
    return w[:-1] if len(w) > 3 and w.endswith("e") else w


def terms(text: str) -> list[str]:
    """The words of `text` as compared: lower case, stemmed, filler and entry ids dropped, a percentage
    also counted as one ("95%" and "99%" are about the same thing)."""
    low = ID_RE.sub(" ", text or "").lower()
    out = ["pct%"] * len(re.findall(r"\d\s*%", low))
    return out + [_stem(w) for w in re.findall(r"[a-z0-9]+", low) if w not in STOP and len(w) > 1]


def _bag(e: Mapping[str, Any]) -> Counter[str]:
    bag: Counter[str] = Counter()
    for name, weight in FIELDS:
        value = e.get("effective_keywords" if name == "keywords" and "effective_keywords" in e else name)
        text = " ".join(str(v) for v in value) if isinstance(value, list) else str(value or "")
        for t in terms(text):
            bag[t] += weight  # type: ignore[assignment]
    return bag


def nearest(new: Mapping[str, Any], entries: Sequence[dict[str, Any]], limit: int = SHOWN) -> list[dict[str, Any]]:
    """Of `entries` (current ones the caller may see), those closest to `new` (title, words, summary,
    keywords, scope, topics), best first; every one `new` names by id is among them whatever its rank."""
    named = set(ID_RE.findall(" ".join(str(new.get(k) or "") for k, _ in FIELDS)))
    bags = {e["id"]: _bag(e) for e in entries}
    mine = _bag(new)
    n = len(bags) + 1
    df = Counter(t for b in list(bags.values()) + [mine] for t in b)
    idf = {t: math.log(1 + (n - c + .5) / (c + .5)) for t, c in df.items()}
    topic_count = Counter(t for e in entries for t in e.get("topics") or [])
    a = {t: min(v, TERM_CAP) * idf[t] for t, v in mine.items()}
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for i, e in enumerate(entries):
        b = {t: min(v, TERM_CAP) * idf[t] for t, v in bags[e["id"]].items()}
        dot = sum(a[t] * b[t] for t in a.keys() & b.keys())
        shared = set(new.get("topics") or []) & set(e.get("topics") or [])
        boost = 1 + TOPIC * sum(math.log(1 + n / topic_count[t]) for t in shared)
        score = dot / (sum(x * x for x in b.values()) ** (LENGTH / 2) + 1e-9) * boost
        scored.append((-score, -i, e))
    scored.sort(key=lambda s: s[:2])
    top = [e for s, _, e in scored[:limit] if s < 0]
    return top + [e for _, _, e in scored if e["id"] in named and e not in top]


def reads_as_maybe(words: str) -> str | None:
    """The first hedging word of the owner's quote, or None."""
    m = MAYBE_RE.search(words or "")
    return m.group(0) if m else None
