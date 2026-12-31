# UI guidelines: colour first

The standing rules for every piece of UI work, now and later (owner, 25.12.2026). Read this before designing or building a view. `D-NNN` ids are the owner's decisions.

## Colour is the first language

- Colour is the first way to tell things apart and to show state; text comes after (D-457, D-426).
- A thing that has its own colour (a project) wears it as the accent in everything that belongs to it, so it is recognised anywhere (D-457).
- Status colours mean status and nothing else; colours that carry information keep carrying it (D-457, D-074).
- Purple is the app itself (D-074).
- One meaning per colour, never two. A thing's own colour must not read as a status colour or as another thing's colour (D-457, D-460).

## Never colour alone

- A name, shape, icon or fill says the same thing, for colour blindness and bad screens.
- Contrast is at least 4.5:1 for text and 3:1 for lines and control borders, in light and in dark. Dark is the default, with a toggle (D-443).
- Adjust each colour per background so it looks the same on light and dark.
- A colour picker shows which colours could clash, as an overlay on the area to pick from, with each check (colour blindness types, high contrast, ...) switchable, also all at once (D-460).

## Choices are filled buttons

- A selected choice is a filled button; an unselected one has only the border.
- The colour is that of what it stands for: the item's colour, or the colour impairment an option improves for.
- No checkbox where a filled button works.

## Little on screen

- Few boxes: no cards inside cards (D-442). Separate with space and a line, for example only a line on the left (D-445).
- Few words: simple numbers, compact durations, the two usage lines and no charts (D-230, D-297). Show important items, collapse minor ones.
- No filler text that only echoes the prompt (D-230).

## Tooltips

- As good as everything on screen has one, on hover or long press (D-458, D-230). They appear instantly.
- One "?" toggle switches them to a longer, still short explanation (D-249).

## Motion

- Clean, playful animations that play with the thing's colour; now and then a splat or a smear; never overwhelming (D-459).
- Soft and short. All of it is off under reduced motion.

## A text to copy (D-676, D-680)

In a question, notice, reply, login card or pause banner, a part between two lines of three backticks is a box with
the text and a "Copy" button that puts exactly that text on the clipboard and says "Copied" for a moment (or says
that copying failed). The opening line is three backticks, up to three spaces before them, optionally followed by a
language word; the closing line is three backticks alone. An opening line without a closing one is ordinary text.
The text is shown as written, never as markup, and breaks inside the box: the page never scrolls sideways. A phone
push shows the text without the backtick lines (`owner_text.BLOCK` and `plain`).

## Reviewing UI with the owner

- Bigger reviews: a clickable preview with mock data and a link; small, specific points: a screenshot (D-437).
- Questions are in plain words (D-263).
