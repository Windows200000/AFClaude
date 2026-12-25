# UI guidelines: colour first

The standing rules for every piece of UI work (D-462). Read this before designing or building a view. `D-NNN` ids
are the owner's decisions; where code and a decision differ, the decision wins. Paths are under `dashboard/web/src`.

## The idea

Colour identifies, paint flows, and everything around them stays clean and calm. Each project has its own colour
and wears it everywhere. A change of state moves like liquid paint. Words are few, boxes fewer, and anything on
screen can say what it is for.

## Rules

### Colour

- C1. Colour is the first way to tell things apart and to show state; text comes after (D-457, D-426).
- C2. A project's colour is the main way to recognise it and the accent of everything of that project (D-457).
- C3. Status colours mean status and nothing else; colours that carry information keep carrying it (D-457, D-074).
- C4. Purple is the app itself (D-074). One meaning per colour: a project's colour must not read as a status or as
  another project (D-460).
- C5. Never colour alone: a word, shape, icon or fill says the same.
- C6. Text contrast at least 4.5:1, lines and control borders 3:1, dark and light; each colour is adjusted per
  background. Dark is the default, with a toggle (D-443).
- C7. A sample of a colour shows the real colour, with hard edges. Soft blends are only for paint in motion (D-492,
  D-497).
- C8. The colour picker shows clashes as an overlay on the area picked from; each check can be switched, also all at
  once (D-460). Nothing moves about while the hue slides, and the colour's code can be typed, the area following.
- C9. A colour check's button shows what it checks: status and other project colours as they are, hard-edged; "no
  colour vision" in white, black and grey; the contrast checks show the contrast itself, not a scale (D-497).
- C10. Every colour can be changed, today's being the default. "Only for me" gives a reader their own colours: a
  button that fills (not a slider), with a warning that this needs more upkeep (D-472, D-495).
- C11. A new project's colour is first chosen for everyone, with everyone's checks, and says so; a reader with own
  colours then chooses again with their own checks (D-496), starting from everyone's colour, or the one furthest from their others if that clashes.
- C12. Shared colours are edited only by roles with that permission; others see them as name and code (D-473).
- C13. AFClaude's mark is the Claude symbol in AFClaude's purple with a yellow away badge, on no background (at most
  an outline of the logo) (D-470, D-489).

### Shape

- S1. No box in a box (D-442). Separate with space and a line, such as one line on the left (D-445).
- S2. A choice is a button: filled = on, only the border = off. No checkbox or radio dot. A yes or no beside a button that
  goes on has a tick and its own shape, so that the two are never mistaken (`Check` in `views/forms.ts`).
- S3. The fill is the colour of what it stands for: the project, the state, the colour check.
- S4. Little on screen: simple numbers, short durations, important first, minor collapsed, no filler (D-230, D-297).
- S5. Every page starts at the same left edge, right beside the menu, and is at most `--page` wide; one column of
  text or rows is at most `--column` wide. No page is centred (sign-in and set-up, which have no menu, are).

### Movement

- M1. Playful, paint-like, in the thing's colour; now and then a splat or smear; never overwhelming (D-459, D-462).
- M2. Three levels, on a slider: **vivid** (liquid flows, drops, splats, smears), **minimal** (basic short slides and
  fades, still in the thing's colour), **off** (nothing moves) (D-471). Until chosen, reduced motion means off.
- M3. The slider arrives in the manner of its target: vivid flows and at most splashes a little (D-493), minimal
  slides, off jumps. The arrival also differs by where the knob started.
- M4. Paint creeps and oozes in one movement from the touch, in rounded tongues, always forward: in at the corner
  nearest the finger, out at the far side (D-467, D-492, D-498). No rest or second push at the click, no single
  wave, circle, ring or ripple. Where a choice moves between buttons it flows across: out of the old on the side
  facing the new, into the new from the side facing the old, the leaving first. On / Paused is one button filled
  in its state's colour, which the other colour oozes over: no slider, knob or dot (owner: "doesnt need the
  actual aluder, just the colours").
- M5. An interrupted or cancelled movement goes on from where the paint is. Text stays readable all the way.
- M6. A movement starts where its cause is: a menu out of its button, a tooltip out of its element, a message out of
  its box. It goes back the same way.
- M6a. A tooltip comes out thick and unhurried (D-501): a drop shows at once, creeps over and oozes out into the
  bubble in 450 to 700 ms by size, slow at the end, the words readable by half the way; it goes back in 300 to 400 ms;
  to a neighbour it flows over; a broken-off movement goes on from where the paint is. Only clip-path and opacity
  move, one outline computed ahead (`components/liquid.ts`). A held finger's unrest does not move it; shaking
  bursts it (T7).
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

- E1. Everything one can press, and every number, state, sign and special word, has one, on mouse hover or
  tap-then-hold (D-458). Plain headings, sentences and areas don't need one; where there is none, the background's
  "nothing here..." answers (D-514). Never one that says nothing: not one that names the kind of thing ("A heading"),
  says where it is ("This page") or repeats its own label. When in doubt, none. `npm test` checks this.
- E2. One text per thing, always the long one; no short version and no switch for length (D-464).
- E3. Purpose first, then how it works, then how it stands now (D-466). A control says what it does and what happens
  next. Plain words (D-263), no colour names (people change colours): name the thing or its state.
- E4. A word that needs explaining is marked with `kw`, not found by searching. Its entry has a purpose and a "how",
  and may mark further words, never one that leads back (D-465).
- E5. At most 5 marked words show at once, the text's own and those opened from it. Every chain ends and nothing is
  cut off; a text that is too long is written again. `npm test` checks all of this (D-465).
- E6. A marked word opens in the same bubble, on the far side from the finger or pointer, so nothing already read
  moves. Resting on it opens it, passing over does not. Such a bubble stays when let go of; a tap elsewhere or a
  shake closes it. With the keyboard, down opens the next word and up takes the last one back.
- E7. The bubble wears the colour of what it explains and comes out of it as a drop; under a finger a magnifier
  shows what is beneath.
- E8. The "?" starts a short guide the reader does themselves; each step waits long enough for a fast reader.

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
| On / Paused | `StateButton` (`components/stateButton.ts`) |
| A group of which one is chosen | `data-one` on it (or `role="radiogroup"`), so the paint flows across at once |
| Sliding dark mode switch | `SlideTrack` (`components/slideSwitch.ts`) inside the button that switches |
| How much may move | `motionLevel()` (`motion.ts`), CSS `:root[data-motion=...]`; test it before animating |
| Splat, smear, colour change | `splat()`, `smear()`, `recolor()` in `motion.ts` |
| A message leaving, a part closing | `sending()`, `leaving()` in `motion.ts`; redraws animate by themselves |
| A tooltip on a control | `Tooltip` with `control: true` and `text` (`components/tooltip.ts`) |
| A tooltip that stands for a whole project | class `tip-project` on it: it wears the project's colour, not a state's |
| A tooltip on something read | `note()` or `around()` (`views/explain.ts`) |
| Marked words | `say` and `kw()`, entries in `GLOSSARY` (`glossary.ts`) |
| Explanation of a whole area | a row in `AREAS` (`components/areas.ts`) |
| A thing's colour for an overlay | `paintOf()`, `inkFor()` (`components/tipColor.ts`) |
| A message box with files | `Field` (`views/parts.ts`), which uses `useAttach()` and `Chosen` (`components/attach.ts`) |
| Dropped files | `fileDrop()` per box, `guardDrops()` once per page (`components/attach.ts`) |
| A menu out of a button | `flowOpen()`, `flowShut()` (`components/menuFlow.ts`) |
| Newest first | `newestFirst()` (`views/types.ts`) |
| A modal window | `Dialog` (`components/dialog.ts`) |
| Forms and their refusals | `Form`, `Input`, `Submit`, `ErrorText`, `failureText()` (`views/forms.ts`) |
| Microphone refused | `micNotice()` (`components/microphone.ts`) |
| Icons and the mark | `Icon` (`components/icons.ts`), `AppIcon` (`components/appIcon.ts`) |
| Styles | `styles.css`; no inline `style` in markup (the CSP refuses it) |

## Audit checklist

Fill a table of page x rule. Each cell: yes, no (say where), or not on this page. Check every page at 390 and 1280
px, dark and light, and at vivid, minimal and off. Then fix every "no".

Pages: Home, Projects (with project colours), Stopped, Decisions, Notes, Settings, Hours, Health, Account, Prompts,
Sessions, Server, History, Sign in, Set up, every dialog and menu, the top bar and tab bar.

1. Does each project's thing wear its project's colour (C2), and are status colours only status (C3, C4)?
2. Is everything told by colour also told without it, and readable in dark and light (C5, C6)?
3. Do colour samples show real colours with hard edges (C7, C9)?
4. Is there no box inside a box (S1)?
5. Is every choice filled = on, border = off, in its own colour, with no checkbox left (S2, S3)?
6. Does every button fill and drain in one creeping movement, forward, a choice across to the next (M4, M5)?
7. Do menus, tooltips and messages start where their cause is, without delaying the action (M6, M7)?
8. Does nothing shift the layout (M8)? Is minimal plain, and off completely still (M2)?
9. Is all text selectable by a plain hold, and does tap-then-hold open a tooltip without selecting (T1, T2)?
10. Does every element, and empty space, answer (E1, T3), with one long text that starts with the purpose (E2, E3)?
11. Are press feedback in own colour, 44px targets and input detection right (T4, T5, T6)?
12. Are marked words reachable, ending and uncut (E4, E5, E6)?
13. Box on top, latest first, subtle bubbles (F1, F2)? Paperclip inside every box, on the right (F3)?
14. Does every refusal leave a notice with a next step (F4), and every unadvised value say why (F5)?
15. Does nothing stick out or get cut off at 390 px, bubbles and menus included? Does the page start beside the menu at
    1280 px and wider (S5)?

## Tried and rejected: do not do again

- Cards inside cards (D-442). A ripple behind the colour picker. Buttons that fill as a circle (D-467).
- A button that looks pressed first and fills after (D-492). A big colourful splash for choosing vivid (D-493).
- A coloured edge on AFClaude's replies (D-474). A slider, knob or dot for On / Paused (D-469, replaced).
- A fill in two steps, or a single wave as its front (D-498).
- Short tooltips, or a switch between short and long (D-464).
- A plain hold that opens a tooltip, or blocking selection to stop it (D-463).
- A picker whose other colours and cut-out wander while the hue slides.
- A slider for "Only for me" (D-495). Soft-edged or stand-in colours on check buttons, a contrast shown as a scale
  (D-497).
- A background behind the logo (D-489).
- More than three animation levels (D-471). Holding long after the tap. A shake that large movements cannot do.

## Reviewing UI with the owner

- Bigger reviews: a clickable preview with mock data and a link; small, specific points: a screenshot (D-437).
- Questions are in plain words (D-263).
