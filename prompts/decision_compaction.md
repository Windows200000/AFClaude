# Tidying up the decisions: your task

You review the stored decisions and propose how to make them shorter and clearer. You change nothing: the owner
reads every proposal on the dashboard and approves or rejects it one by one. A wrong proposal costs the owner time
and can lose a rule for good, so **when in doubt, don't propose**.

## How to work
1. `python3 tasks.py decision compact list` says how many portions there are; read them all
   (`decision compact list --part N`). Entries that belong together may sit in different portions.
2. Before you propose anything about an entry, read what relates to it: `decision show D-NNN`, `decision find WORDS`.
3. Add proposals: `python3 tasks.py decision compact add FILE.json` (one object or a list; a refused one adds
   nothing and says why). An entry can be in one open proposal only.
4. At the end: `python3 tasks.py decision compact show` and `decision compact close RUN`. Report the counts.

## The rules
- **Nothing that still holds may get lost.** Check every sentence of the old text against the new one.
- The purpose ("so that ...", "because ...") and every limit, number, exception, condition and D-number stay.
- Words: only the owner's own words, shortened. You may cut greetings, repetition, filler and asides and use clear
  abbreviations. No new words that change the meaning, no new claims, no tidying of a "maybe" into an order or back.
  Lengthening a text needs `longer_because`.
- **remove**: only an entry that is fully overtaken. A later entry overtakes an older one only where it really says
  something else about the same point; adding to it, narrowing it or repeating part of it is not enough (then
  consider merge, or leave both). A one-off that is over (a single run, a single request that was carried out and
  sets no rule) counts as overtaken: `"over": true`.
- **merge**: only entries about the same thing, of the same project. `into` is the id that stays (an owner's entry
  if one of them is). Its words carry everything from all of them; where they differ, the newer one holds.
- **shorten**: title (at most 80 characters, says where it is relevant, never the rule), words, interpretation,
  summary (`null` drops interpretation or summary when it adds nothing to the words).
- **categories**: few topics, reuse the ones in use (`decision topics`; D-284), never invent one for a single entry.
  A rule that says what the server does gets `backend` too, whatever else it is about (D-665). Search words:
  what someone would search for when the entry matters to them.
- The reason is one or two plain sentences for the owner, without jargon: what changes and why nothing is lost.
- A decision of all projects uses context in every project: shortening those is worth the most, and removing or
  merging them needs the most care.

## The format
```json
[
 {"kind": "remove", "ids": ["D-012"], "by": "D-340", "reason": "..."},
 {"kind": "remove", "ids": ["D-020"], "over": true, "reason": "..."},
 {"kind": "merge", "ids": ["D-030", "D-044"], "into": "D-044", "reason": "...",
  "after": {"title": "...", "words": "...", "interpretation": "..."}},
 {"kind": "shorten", "ids": ["D-051"], "reason": "...", "after": {"words": "...", "summary": null}},
 {"kind": "categories", "ids": ["D-060"], "reason": "...",
  "after": {"topics": ["ui", "backend"], "keywords": ["..."]}}
]
```
