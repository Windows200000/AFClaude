# UI guidelines: colour first

The standing rules for every piece of UI work (D-462). Read this before designing or building a view, then the page's
own part in `16_pages.md`: what it is for, what is seen first, which shapes it uses (D-512). `D-NNN` ids
are the owner's decisions; where code and a decision differ, the decision wins. Paths are under `dashboard/web/src`.

## The idea

Colour identifies, paint flows, and everything around them stays clean and calm. Each project has its own colour
and wears it everywhere, as an area, not as a trim. A change of state moves like liquid paint. Words are few, boxes fewer,
and anything on screen can say what it is for.

Home and the colour picker are the reference. A page that is a heading, a row of filters and text blocks with a coloured
line on the left follows every rule below and is still wrong: it is an admin list. Start from what a person opens the
page for, never from the fields the server has.

## Rules

### Colour

- C1. Colour is the first way to tell things apart and to show state; text comes after (D-457, D-426).
- C2. A project's colour is the main way to recognise it and the accent of everything of that project (D-457).
- C3. Status colours mean status and nothing else; colours that carry information keep carrying it (D-457, D-074).
- C4. Purple is the app itself (D-074). One meaning per colour: a project's colour must not read as a status or as
  another project (D-460).
- C4a. Colour carries the meaning by its area (D-512): the thing itself is painted. On the first screen at 390 px a tenth
  or more is strong colour, except where Home-like questions carry it. A state on something in a project's colour is a
  solid chip with its word, not a tint of the whole.
- C5. Never colour alone: a word, shape, icon or fill says the same.
- C6. Text contrast at least 4.5:1, lines and control borders 3:1, dark and light; each colour is adjusted per
  background. Dark is the default, with a toggle (D-443).
- C7. A sample of a colour shows the real colour, with hard edges. Soft blends are only for paint in motion (D-492,
  D-497).
- C8. The colour picker shows clashes as an overlay on the area picked from; each check can be switched, also all at
  once (D-460). Nothing moves about while the hue slides, and the colour's code can be typed, the area following.
- C9. A colour check's button shows what it checks (D-497, D-510): status and other project colours as they are,
  hard-edged; the colour blindness ones as a fade between the colours that get mixed up; "contrast", "high contrast" and
  "no colour vision" by the contrast between the button and its own text: Contrast in purple and black, High contrast in
  the usual yellow and black (D-531). The text stands on the colours, never on a patch
  that covers them. Switched off, the colours stay (the owner: "probably"); on and off differ by more than colour (C5).
- C10. Every colour can be changed, today's being the default. "Personal colours" (D-610) gives a reader their own colours: a
  button that fills (not a slider), with a warning that this needs more upkeep (D-472, D-495).
- C11. A new project's colour is first chosen for everyone, with everyone's checks, and says so; a reader with own
  colours then chooses again with their own checks (D-496), starting from everyone's colour, or the one furthest from their others if that clashes.
- C12. Shared colours are edited only by roles with that permission; others see them as name and code (D-473).
- C13. AFClaude's mark is the Claude symbol in AFClaude's purple with a yellow away badge, on no background (at most
  an outline of the logo) (D-470, D-489).

### Shape

- S0. Avoid cards (D-577, D-442): no frame, fill or shadow around things only to say that they belong together. Order comes
  from headings, space, colour and alignment, at most a line. A box or its colour stays where it is itself the content: a
  bubble, a field, a button, a tile, a project's or chat's block, a pop-up, a hint, a warning; and the sign-in and set-up
  form over its moving paint (D-669).
- S1. No box in a box (D-442). First ask what kind of thing it is and give it that kind's shape: block, bubble, tile, chip,
  field (`16_pages.md`, "The shapes"). Space separates them. The line on the left is only for a question or notice to
  read and answer (D-445). It is not a way to show a list, and not a way to give something its project's colour.
- S1b. A setting that is simply on or off is its heading (in a list, its name's row): the whole heading is the button,
  filled while on, with the word On or Off in it (`components/switchHeading.ts`, D-688). Not two buttons On and Off.
- S2. A choice is a button: filled = on, only the border = off. No checkbox or radio dot. A yes or no beside a button that
  goes on has a tick and its own shape, so that the two are never mistaken (`Check` in `views/forms.ts`).
- S3. The fill is the colour of what it stands for: the project, the state, the colour check.
- S4. Little on screen: a name and at most one number per thing, important first and larger, minor closed, no filler, no
  charts (D-230, D-297). A grey line of details under a name is a sign that they belong in the tooltip or an opening.
- S5. Every page starts at the same left edge, right beside the menu, and is at most `--page` wide; one column of
  text or rows is at most `--column` wide. No page is centred (sign-in and set-up, which have no menu, are).
- S6. Times: "today 23", "tomorrow 04", then the weekday; minutes only when they aren't :00, small and raised (23³⁰).
  Durations: `3w`, `3d`, `2h`, `<1h`, with `~` when estimated (D-230).
- S7. Rows of filters are not a first screen. A search, or opening the project, finds the rest. A page has one line of tabs
  at most; on a phone Settings opens as a board of tiles.
- S8. "New" stands beside the heading, on every page that has one (D-507).
- S9. A highlighted project is leaky and a little splatted wherever it shows (D-503): runs along the lower edge, a splat at
  a corner, drawn in its colour as one shape with it. It stands still; only going in and out of it moves.

### Movement

- M1. Playful, paint-like, in the thing's colour; now and then a splat or smear; never overwhelming (D-459, D-462).
- M2. Three levels, on a slider: **vivid** (liquid flows, drops, splats, smears), **minimal** (the ordinary short
  fades and slides of any app, things keeping their own colours; no paint code runs, D-628: nothing fills, flashes,
  frames or sweeps an area), **off** (nothing moves) (D-471). Until chosen, reduced motion means off. A new animated
  place goes into `minimal.test.ts`; M4 to M7 describe Vivid.
- M3. The slider arrives in the manner of its target: vivid flows and at most splashes a little (D-493), minimal
  slides, off jumps. The arrival also differs by where the knob started.
- M4. A button turning on or off fills and drains from a corner, in one continuous movement: the paint creeps and oozes
  forward and out, uneven and slowing, not one wave sweeping through (D-467, D-492, D-498). No press first and fill later,
  no two steps. Never a circle, ring or ripple.
- M4a. In a row of choices the colour leaves the old button on the side facing the new one and enters the new one from the
  side facing the old one (D-500). The same between blocks: opening one drains the other.
- M4b. Where the paint comes from may differ from button to button, but one button always fills from and drains to the
  same spot (D-517); choices in a row keep M4a.
  The spot hangs on the button's class and own name (`flow.ts`): one whose words change with its state takes a fixed
  `data-spot`. On / Paused is painted green: it fills from the left and drains back there (`data-side`, D-641).
- M4c. The same paint runs when a button becomes usable or unusable, such as Answer once something is typed (D-518).
- M4d. A button that opens something stays filled while that is open and drains when it closes, however; a one-off
  press does not fill but splats a small uneven blot where it was pressed, which soaks in at once (`splat.ts`).
- M4e. Where a press puts a whole part away (a notice, a question, a card, a row), paint oozes from the pressed button
  over the whole part and drains away, while what is below comes up with the draining: one movement (D-551). Minimal:
  the part fades and what is below slides up; off: gone at once.
- M5. Draining is its own movement; a second press turns it round where it is. Text stays readable all the way.
- M5a. Fill and drain are quick, still one creeping movement (D-566): every such time goes through `paintMs` (ooze.ts),
  in the style sheet `calc(… * var(--paint-pace))`. Not the hint (M6a).
- M6. A movement starts where its cause is: a menu out of its button, a tooltip out of its element, a message out of
  its box. It goes back the same way. A tooltip takes its time and flows; quick looks jittery (D-501).
- M6a. A tooltip comes out thick and unhurried (D-501): a drop shows at once, creeps over and oozes out into the
  bubble in 450 to 700 ms by size, slow at the end, the words readable by half the way; it goes back in 300 to 400 ms;
  a broken-off movement goes on from where the paint is. Only clip-path and opacity move, one outline computed
  ahead (`components/liquid.ts`). While the finger or pointer moves, the hint never gets smaller, to a neighbour
  too: it keeps its size and wobbles like a drop (D-542); shaking bursts it (T7).
- M7. Movement never delays anything: the state counts at once, the page is changed first and then shown changing.
  A new menu can be pressed from its first frame.
- M8. Nothing moves the layout under the reader: lines that fill in later have their room already. Nothing loops.

### Touch

- T1. A plain hold belongs to the phone, on everything, and all text can be selected, buttons' words too. A plain
  hold never opens a tooltip (D-463).
- T2. Tap, then hold opens a tooltip and never selects (D-463). The second hold is short.
- T3. The gesture works everywhere on the page; truly empty space says "nothing here..." (D-468).
- T4. A press answers at once in the element's own colour; the browser's tap box is switched off.
- T5. Finger or mouse is decided by the input really used, never by a `hover` media query.
- T6. Anything to press is at least 44px high for a finger.
- T7. Shaking a tooltip away works for small and large shakes: a bigger movement never counts for less.

### Tooltips and explanations

How their words are written: [18_hint_writing.md](18_hint_writing.md).

- E1. Everything one can press, and every number, state, sign and special word, has one, on mouse hover or
  tap-then-hold (D-458). Plain headings, sentences and areas don't need one; where there is none, the background's
  "nothing here..." answers (D-514). Never one that says nothing: not one that names the kind of thing ("A heading"),
  says where it is ("This page") or repeats its own label. When in doubt, none. `npm test` checks this.
- E2. One text per thing, always the long one; no short version and no switch for length (D-464).
- E3. Purpose first, then how it works, then how it stands now (D-466). A control says what it does and what happens
  next. Plain words (D-263), no colour names (people change colours): name the thing or its state.
- E4. A word that needs explaining is marked with `kw`, not found by searching. Its entry has a purpose and a "how",
  and may mark further words, never one that leads back (D-465).
- E5. At most 5 marked words show at once, the text's own and those their explanations use. Every chain ends and
  nothing is cut off; a text that is too long with its explanations, or so high that the magnifier would have no
  room on a phone 390 px wide (D-572), is written again. `npm test` checks all of this.
- E6. The explanations of the marked words are always there, under the text in the same bubble, each word on a blob
  of its own colour, the same at its explanation (D-585); nothing opens by tapping. A hint closes the moment the finger lifts, with no exception, popping with its splatter as on a shake; a mouse's when the
  pointer leaves; either on a shake (D-552).
- E7. The bubble wears the colour of what it explains and comes out of it as a drop; under a finger a magnifier
  shows what is beneath.
- E8. The "?" starts a short guide the reader does themselves; each step waits long enough for a fast reader. It shows what to
  do with a drop of paint, never a finger or hand (D-515), and its text is always visible, on top of everything (D-516).

### Messages, files, refusals, settings

- F1. The message box is at the top of its block, the latest message comes first (D-461).
- F2. Own and AFClaude's bubbles differ only subtly: own on the right with a soft project tint, AFClaude's on the
  left, barely tinted, with no coloured edge (D-474).
- F3. The same file menu in every browser, no browser detection. The paperclip sits inside the box, on the right
  (D-451). Every browser can add any file; where possible also a photo, a video, a sound recorded in the page (else
  by the phone's recorder) and the native pickers. No entry may open nothing.
- F4. Every refusal (camera, microphone, ...) leaves a notice with a next step, and it stays until dismissed or
  something else is tried (D-476). Do not claim who refused: the phone may have, not the reader.
- F5. A setting with a not recommended value says so and why, at the field (D-479).

### Sign-in and set-up

- P1. They may show off the fluid design: the most playful screens (D-475). The other rules still hold.
- P2. Set-up ends with "What's next?" and offers to go on (first project, settings, colours). Before anything can be
  pressed, the guide runs: "Tooltips can help you when you're lost", then "Let's get back to the app". Let go before
  it is finished, it starts over.

## Use this, don't build your own

| Need | Use |
|---|---|
| Project colour on a block | `themed()` (`views/parts.ts`), or class `themed` with `projectVars()` (`projectColor.ts`) |
| A project's name tag, a heading, a time | `ProjectTag`, `Heading`, `Age` in `views/parts.ts` |
| A status colour | `statusClass()` (`theme.ts`), CSS `--status-*` |
| Changeable colours per reader | `rolesSeen()`, `projectsSeen()`, `useRoleColors()`, `mayEditShared()` (`palette.ts`) |
| What a role may do for everyone | `mayDo()` and `ROLE_PERMISSIONS` (`views/types.ts`) |
| Pick or suggest a colour | `ColorPicker` (`colorPicker.ts`), `suggest()` (`colorMath.ts`), `NewProjectColor` |
| A button that stays filled | class `flow` plus `aria-pressed` or `data-on`, fill in `--flow-fill`; `flow.ts` watches |
| Two colours as fill and border | class `flow flow--edged` with `--flow-fill` and `--flow-edge` (hard edges, C7) |
| Press paint on any button | nothing: `flow.ts` (`installFlow`) washes every `button` and `summary` |
| Show a setting only when it has an effect (D-538) | `visible()`, `unmet()` over `CONDITIONS` (`views/visibility.ts`) |
| On / Paused | `StateButton` (`components/stateButton.ts`) |
| A group of which one is chosen | `data-one` on it (or `role="radiogroup"`), so the paint flows across at once |
| Sliding dark mode switch | `SlideTrack` (`components/slideSwitch.ts`) inside the button that switches |
| How much may move | `motionLevel()` (`motion.ts`), CSS `:root[data-motion=...]`; test it before animating |
| Light and dark turning into each other (paint over the page, D-543) | `turnTheme()` (`themeTurn.ts`) |
| The theme switch: a light bulb, full of purple in dark, empty and white in light (D-580) | `ThemeBulb` (`components/themeBulb.ts`) |
| A part that a press puts away | `data-part` on it (`leave.ts`); give it a `key` where a sibling has the same tag, so that it is really removed. One press makes one movement: a popup answered leaves alone, what goes behind it is just gone, and a popup that follows one only fades in (D-671) |
| Splat, smear, colour change | `splat()`, `smear()`, `recolor()` in `motion.ts` |
| A message leaving, a part closing | `sending()`, `leaving()` in `motion.ts`; redraws animate by themselves |
| A tooltip on a control | `Tooltip` with `control: true` and `text` (`components/tooltip.ts`) |
| A tooltip that stands for a whole project | class `tip-project` on it: it wears the project's colour, not a state's |
| A tooltip on something read | `note()` or `around()` (`views/explain.ts`) |
| Marked words | `say` and `kw()`, entries in `GLOSSARY` (`glossary.ts`) |
| Explanation of a whole area | a row in `AREAS` (`components/areas.ts`) |
| A thing's colour for an overlay | `paintOf()`, `inkFor()` (`components/tipColor.ts`) |
| A message box with files | `Field` (`views/parts.ts`), which uses `useAttach()` and `Chosen` (`components/attach.ts`); a message's files, sent or chosen, are `Files` (`components/files.ts`) |
| Dropped files | `fileDrop()` per box, `guardDrops()` once per page (`components/attach.ts`) |
| A menu out of a button | `flowOpen()`, `flowShut()` (`components/menuFlow.ts`) |
| Newest first | `newestFirst()` (`views/types.ts`) |
| A modal window | `Dialog` (`components/dialog.ts`) |
| Forms and their refusals | `Form`, `Input`, `Submit`, `ErrorText`, `failureText()` (`views/forms.ts`) |
| Microphone refused | `micNotice()` (`components/microphone.ts`) |
| Icons and the mark | `Icon` (`components/icons.ts`), `AppIcon` (`components/appIcon.ts`) |
| Styles | `styles.css`; no inline `style` in markup (the CSP refuses it) |

## Audit checklist

**First, before any single rule: does it look like Home and the picker, or like an admin list?** Put the page's picture at
390 px beside theirs and answer in words. It is an admin list if one of these is true; then redo the page, don't polish it:

- Blurred until no word can be read, it no longer tells what is going on or where to press.
- Most things on it are text with a coloured line, a tag or a coloured word.
- Before the first real thing there is more than a heading with its button and one search or box.
- What one comes for takes a link to another page, or two openings.
- It shows a field because the server has it. Name who needs it on the first screen, or move it into an opening.

Then fill a table of page x rule. Each cell: yes, no (say where), or not on this page. Check every page at 390 and 1280
px, dark and light, and at vivid, minimal and off. Then fix every "no".

Pages: Home, Projects, a project, Priority, Chats, Decisions, Settings (the board), Hours, Colours, Server, People,
Account, Prompts, History, Config, Sign in, Set up, every dialog and menu, the top bar and tab bar.

1. Does each project's thing wear its project's colour (C2), and are status colours only status (C3, C4)?
2. Is everything told by colour also told without it, and readable in dark and light (C5, C6)?
3. Do colour samples show real colours with hard edges, the colour blindness checks excepted, and is their text uncovered
   (C7, C9)?
4. Is there no box inside a box, and no coloured line on the left except at questions and notices (S1)?
5. Is every choice filled = on, border = off, in its own colour, with no checkbox left (S2, S3)?
6. Does every button fill and drain from a corner in one oozing movement, in a row of choices from the neighbour's side, with
   no circle, ring or ripple, always from its own same spot, and also when it becomes usable or not (M4 to M5)?
7. Do menus, tooltips and messages start where their cause is, without delaying the action (M6, M7)?
8. Does nothing shift the layout (M8)? Is minimal plain, and off completely still (M2)?
9. Is all text selectable by a plain hold, and does tap-then-hold open a tooltip without selecting (T1, T2)?
10. Does every element, and empty space, answer (E1, T3), with one long text that starts with the purpose and
    says something (E2, E3)?
11. Are press feedback in own colour, 44px targets and input detection right (T4, T5, T6)?
12. Are marked words reachable, ending and uncut (E4, E5, E6)?
13. Box on top, latest first, subtle bubbles (F1, F2)? Paperclip inside every box, on the right (F3)?
14. Does every refusal leave a notice with a next step (F4), and every unadvised value say why (F5)?
15. Does nothing stick out or get cut off at 390 px, bubbles and menus included? Does the page start beside the menu at
    1280 px and wider (S5)?

## Tried and rejected: do not do again

- Cards inside cards (D-442). A ripple behind the colour picker. Buttons that fill as a circle (D-467).
- A button that looks pressed first and fills after (D-492). A big colourful splash for choosing vivid (D-493).
- A coloured edge on AFClaude's replies (D-474). An indicator dot beside On/Paused (D-469), and a slider or knob for it:
  the colours alone do it (D-499).
- Lists of text blocks with a coloured line on the left, filter pills above them, grey detail lines, small text links as
  the actions, two lines of tabs: the pages before 25.12. (D-512).
- A page laid out from a list of the server's fields (D-512). A form for editing a decision (D-513).
- A tooltip that only names the page or a part of it (D-514). A finger or hand in the guide (D-515).
- One wave of paint, or filling in two steps (D-498). A tooltip that pops open fast (D-501).
- Short tooltips, or a switch between short and long (D-464).
- A plain hold that opens a tooltip, or blocking selection to stop it (D-463).
- A picker whose other colours and cut-out wander while the hue slides.
- A slider for "Personal colours" (D-495). On check buttons: soft edges between status or project colours, a contrast shown as a
  scale (D-497), hard edges for the colour blindness ones, a patch behind the text (D-510).
- A background behind the logo (D-489).
- More than three animation levels (D-471). Holding long after the tap. A shake that large movements cannot do.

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
