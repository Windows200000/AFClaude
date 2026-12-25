# Writing hints and keywords

For every hint in the app. Taken over from how Slay the Spire writes its card and relic texts: only the way of
describing and the choice of keywords, never the look (D-632). Where a rule of the owner and the game differ, the
owner's rule wins. Limits and behaviour of the bubble: [15_ui_guidelines.md](15_ui_guidelines.md), T and E.

## What the game does

Measured on the game's texts as its wiki lists them: [relics](https://slaythespire.wiki.gg/wiki/Relics_List) (193),
[keywords](https://slaythespire.wiki.gg/wiki/Module:Keywords/data) (23 rules words),
[cards](https://slaythespire.wiki.gg/wiki/Cards_List), [buffs](https://slaythespire.wiki.gg/wiki/Buffs).

- A relic text is short: 10 words in the middle one, 21 in the longest. A keyword's is 11 in the middle one.
- When first, then what: "At the end of combat, heal 6 HP." The same moment is always written with the same words.
- Verb and number, nothing else: "Deal 8 damage. Apply 2 Vulnerable." Numbers as digits. No "may", no "usually".
- A keyword is a rule the word alone can't tell you (Exhaust: "Removed until end of combat."). Plain words
  (damage, draw, discard, heal, shop) get none. Of 193 relic texts, 103 use no keyword, 78 one, 12 more.
- One word for one thing, the same everywhere; a keyword's text may build on one other (Ethereal on Exhaust).
- Flavour stands apart from the rule and never carries it.

Not taken: texts without a reason (ours say what a thing is for, D-466, D-586), short ones (always the long one,
D-464), a word to look up elsewhere (every explanation is already open, D-553), one highlight colour (each keyword
has its own, D-585).

## Rules

1. **A clear name first.** "Weekly usage reset" needs no keyword, "reset" did (D-592). Only a word whose rule the
   name can't carry becomes a keyword ("highlight").
2. **What it is for, then what happens** (D-466, D-586). For a control: what you get, then what pressing does. Say
   the intent, not a side effect.
3. **When, then what**, in this order, with the same words every time: "At each session start, ...".
4. **Exact.** Numbers as digits, with their unit. Name what changes and what stays. No "if there is room",
   "when needed" or "etc." where the rule can be said.
5. **Short sentences**, one thought each. "You" is the reader; "Claude" does the work.
6. **A keyword's text stands alone**: what it is for, then its rule, in the same order everywhere. It may use another
   keyword, never one that leads back (D-465). At most 5 show at once; the magnifier stays free (D-556, D-572).
7. **Too long is rewritten**, never cut (D-584): at most 300 characters for a text, 480 with its explanations.
8. **Nothing that only names** the thing or the place (D-514). No hint beats an empty one.

## Before and after, from our app

| Where | Before | After |
|---|---|---|
| Keyword "decision" | So you are not asked twice. Yours change only with your yes. | Keeps choices stable, so none is forgotten or drifts. Yours change only with your yes. Two that clash must be resolved. |
| "question" | A keyword: "Your say, without stopping all. Only that work waits." | No keyword, the hint says it: "A question for you, asked 2 hours ago. Claude asks, and only that work waits." |
| Priority, Highlight | Highlights Garden app: it then runs in full before anything else, as long as it is highlighted. Its place in the list stays as it is. | To get Garden app done first. Press to **highlight** it. Its place in your list stays. |
| Keyword "highlight" | (none) | For what you want done first. Highlighted repeating projects start first, all at once. Then other highlighted ones, in list order. Then the other repeating ones, one by one. Then the rest. |
| Word "reset" | 5 hours of Claude; once full, you wait for the **reset**. | 5 hours of Claude. Once full, work waits for the session end reset. |
