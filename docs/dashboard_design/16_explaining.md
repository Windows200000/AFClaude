# Explaining: how tooltips are written

To be folded into "Tooltips" of `15_ui_guidelines.md`, which it replaces where they differ (one text, no longer switch). `D-NNN` ids are the owner's decisions.

## One text, purpose first

- One text per thing, always the full one (D-464).
- What it is good for comes first, then how it works, then how it stands now (D-466).
- A control says what it does and what happens next.
- Plain words (D-263). No colour names: colours can be changed by each person; name the thing or its state.

## Words with their own explanation

- A word that needs explaining is marked in the text (`kw` in `src/glossary.ts`), never found by searching (D-465).
- Its glossary entry has a purpose and a "how". An entry may mark further words, never one that leads back.
- At most 5 marked words are shown at once: the text's own and those of the explanations opened from it.
- Nothing is ever cut off: a text that is too long is written again.
- `npm test` checks all of this: chains that end, the count, lengths, technical words left unmarked, unused entries.

## Reaching a marked word

- It opens in the same bubble, on the far side from the finger or pointer, so nothing already read moves.
- A finger or pointer resting on a word opens it; one passing over does not.
- A bubble with marked words stays when let go of, to be tapped; a tap elsewhere or a shake closes it.
- With the keyboard: down opens the next marked word, up takes the last one back.
