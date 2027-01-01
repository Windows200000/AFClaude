# Tidying up the decisions: your task

You review the stored decisions and propose how to make them shorter and clearer. You change nothing: the owner
reads the proposals on the dashboard and approves or rejects them one by one (a shortening, merge or category
change that drops none of their words is approved by the code at once, so check it all the more carefully). A wrong proposal costs the owner time
and can lose a rule for good, so **when in doubt, don't propose**.

## How to work
1. `python3 tasks.py decision compact list` says how many portions there are; read them all
   (`decision compact list --part N`). Entries that belong together may sit in different portions.
2. Before you propose anything about an entry, read what relates to it: `decision show D-NNN`, `decision find WORDS`.
3. Add proposals: `python3 tasks.py decision compact add FILE.json` (one object or a list; a refused one adds
   nothing and says why). If one of a list is refused, none of the list is added: correct that one and send the whole
   list again. An entry can be in one open proposal only.
4. At the end: `python3 tasks.py decision compact show` and `decision compact close RUN`. Report the counts,
   and separately what you left alone because two entries really contradict each other: that is never a proposal, the
   owner has to settle it (D-588). A later message that only narrows or replaces an earlier one is no contradiction.

## The rules
- **Exact duplicates are not your work** (every word stands in another entry, nothing of its own, and the code can
  tell without a second reading): the code removes them first, without asking. Don't propose them.
- **Entirely contained in another** (every rule of it is said in another current entry that holds for at least the
  same projects): a `remove` with a proof, `contained`: one {{"text", "quote"}} pair for **every sentence** of the
  going entry's words, summary, interpretation and scope. `text` is that sentence, `quote` the exact words of `by`
  that cover it (the owner's words only by `by`'s words). A rule, condition, number, exception or "not/never/only"
  that would be lost, an entry the other contradicts or overtakes, a one-off, a merge or a shortening is **not**
  this: propose it without a proof, and when in doubt the owner is asked. The proof removes nothing by itself: the
  project's task-manager reads both entries and confirms or declines it (`decision compact contained`). An open
  remove or merge suggestion about the same two entries may already exist: add the proof all the same.
- **Nothing that still holds may get lost.** Check every sentence of the old text against the new one.
- The purpose ("so that ...", "because ...") and every limit, number, exception, condition and D-number stay
  (a text that loses a D-number the old one named is refused).
- Words: only the owner's own words, shortened. You may cut greetings, repetition, filler and asides and use clear
  abbreviations, and do so wherever it saves something (D-710). No new words that change the meaning, no new claims,
  no tidying of a "maybe" into an order or back.
  Lengthening a text needs `longer_because`.
- **remove**: only an entry that is fully overtaken. A later entry overtakes an older one only where it really says
  something else about the same point; adding to it, narrowing it or repeating part of it is not enough (then
  consider merge, or leave both). A one-off that is over (a single run, a single request that was carried out and
  sets no rule) counts as overtaken: `"over": true`. The same words from different messages stored twice: remove the one
  that says less or covers fewer projects, `by` the other.
- **merge**: only entries about the same thing, of the same project. `into` is the id that stays (an owner's entry
  if one of them is). Its words carry everything from all of them; where they differ, the newer one holds.
  Several messages in one text: a line break between them. Topics, search words and links of all are kept by themselves.
- **shorten**: title (at most 80 characters, says where it is relevant, never the rule: "Hints: number of
  keyword explanations", not "Hints: at most 5 explanations"), words, interpretation, summary (`null` drops
  interpretation or summary when it adds nothing to the words). Fields left out of `after` stay as they are.
  Where words go because something newer or other replaces or answers them, name the current entries that do in
  `by` (a list): the owner sees them beside what is cut. An aside or an order that is over has none: leave `by` out,
  never guess.
- **categories**: few topics, reuse the ones in use (`decision topics`; D-284), never invent one for a single entry.
  A rule that says what the server does gets `backend` too, whatever else it is about (D-665). Search words:
  what someone would search for when the entry matters to them.
- The reason is **the one sentence the owner reads** about that item: what this clean-up does and why, in plain
  words, understandable without knowing any number or the other entry. At most 160 characters (aim for 120), no
  decision numbers. Examples: "Two messages about the colour of the On button become one." / "Claude's summary
  goes: it only repeats what you wrote." / "An order for one evening that is over goes away." / "Only its search
  words change, no text goes." Say "repeats your words" or "repeats what you wrote" only when a summary (or, naming
  it, the reading) that goes really says nothing else: the page then shows that line instead of the text.
- A decision of all projects uses context in every project: shortening those is worth the most, and removing or
  merging them needs the most care.

## The format
```json
[
 {{"kind": "remove", "ids": ["D-012"], "by": "D-340", "reason": "..."}},
 {{"kind": "remove", "ids": ["D-020"], "over": true, "reason": "..."}},
 {{"kind": "remove", "ids": ["D-021"], "by": "D-022", "reason": "...",
  "contained": [{{"text": "...", "quote": "..."}}]}},
 {{"kind": "merge", "ids": ["D-030", "D-044"], "into": "D-044", "reason": "...",
  "after": {{"title": "...", "words": "...", "interpretation": "..."}}}},
 {{"kind": "shorten", "ids": ["D-051"], "reason": "...", "by": ["D-070"],
  "after": {{"words": "...", "summary": null}}}},
 {{"kind": "categories", "ids": ["D-060"], "reason": "...",
  "after": {{"topics": ["ui", "backend"], "keywords": ["..."]}}}}
]
```
