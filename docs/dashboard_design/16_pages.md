# Pages: what each one is for and how it looks

Home and the colour picker are the reference (D-512). This doc says what makes them work and lays out every page
built after them. How things look and move in general: `15_ui_guidelines.md`. What may be done, and by whom:
`03_main_flows.md`. Sign-in and set-up stay as they are.

## What makes Home and the picker work

- W1. **You act where you look.** Home's questions are answered in place; the picker is one area you put a finger on.
  Neither sends you elsewhere for it.
- W2. **Colour has area.** Boxes, tiles and fields wear it, not a thin line beside grey text. At 390 px, strongly
  coloured pixels cover 17 to 24% of the picker's screens and 0.4 to 5% of the later pages. Aim for 10% or more on the
  first screen; Home's questions are the exception, W1 carries them.
- W3. **The thing shows its own state.** A step is green because it is done; a check's button wears what it checks.
  No separate state word in a grey line.
- W4. **A name, and at most one number.** The rest is in the tooltip or one opening away.
- W5. **Each kind has one shape**, so it is known before it is read (next section).
- W6. **Size follows need.** What needs the reader is on top and large; what is fine is small.
- W7. **It answers live.** Under the picker's area stands one sentence that changes with the finger.

The other pages had filter rows and text blocks with a coloured edge: every record looked the same, and colour was only
a label. Test: blur the picture until no word can be read. Can you still tell what is going
on and where to press?

## The shapes

| Shape | For | How |
|---|---|---|
| **Block** | a project, wherever projects are listed | full width, solid `--p-fill`, text `--p-on`, 10 px corners, 10 px apart, at least 52 px high; name bold 18 px, one number on the right |
| **Drained block** | paused, or not the chosen one | 2 px edge in the colour, no fill (not chosen: 12% of it) |
| **Leaky block** | highlighted (D-503) | uneven runs in groups along its lower edge, a splat at the top right corner; still; room below for the longest run |
| **Step marks** | a plan, inside a block | one bar per step in `--p-on`: full = done, painted as far as its subtasks are done (at least a blot) = being worked on (D-638), edge = open; `x/y` beside the name |
| **Chip** | the one state that matters now | solid status colour with its word: "1 for you", "Failed"; never the whole block |
| **Bubble** | something somebody said | as on Home: own on the right, AFClaude's on the left |
| **Tile** | one value, or a door to a page | as on Home |
| **Field** | a range one drags on | like the picker: the area, one live sentence, then the controls |
| **Edge line** | only a question or notice to read and answer | as on Home (D-445); nowhere else |

A block with buttons in it is no button itself: its name is a link stretched over it, the buttons lie above.
A block's colour is always the project's. Status is only ever a chip on it, so the two cannot be mistaken (C4).
Opening one block drains the others beside it.

## Menu

Home, Projects, Priority, Chats, Decisions, Settings, and the dark switch. **Notes is gone, Stopped became Chats.**
`/stalled` and `/driven` lead to `/chats`, `/status` to `/host`, `/docs` to Home.

## Home (two additions)

- After the usage tiles, "Last run": one small block per project it worked on, holding the number of things done.
  Pressed, it opens those things as short lines. Nothing ran: no row.
- "Up next" is already there; Notes' second copy of it goes. Notices put away stay under "Past", at the bottom, the
  title opening what they said and what was replied.

## Where chats run (D-455)

A project's chats run on the server itself or in a space of their own (no other words for it on screen). Set-up asks
which of the two this server offers and what a new project gets; Config holds both. The choice stands in a
project's settings and on "New project", for owners only, and only with both offered; AFClaude's own project has none.
Whoever writes to a chat on the server can reach the server: letting such a person in (People, invites) or moving a
project there with such people in it is said first, by name, with the way out (cancel, or the project keeps or gets its
own space).

## Projects

**For:** seeing how all projects stand, and going into one.

```
Projects [New]
█ Garden planner          2/7 █   the one being worked on: larger, with what and how long
█ Working on Reminders, ~1d   █
█ ▮▮ ▮▯ ▯▯ ▯▯ ▯▯ ▯▯ ▯▯        █
█ Recipe box  (1 for you) 2/5 █   the others, in the order of Priority
┌ Trip planner    Paused  2/3 ┐   drained
REPEATING
█ Photo check █ █ Link sweep  █   two abreast: name, next time or "Failed", [Run]
█ Mon 23 [Run]█ █ Failed [Run]█
```

- **Colour:** the page is the paint box. Highlighted projects are leaky and on top.
- **Actions:** open a project; New (beside the heading, D-507); Run on a repeating one.
- **Opens:** a block carries its colour over into the project page. At 1280 px the working block spans the page with its
  steps named, the others stand two abreast, repeating ones three.
- **Moves:** pausing drains a block, going on fills it; highlighting lets it leak.
- **Dropped:** descriptions (project page), position numbers (Priority shows the order), next step's date (tooltip).
- **Empty:** one drained block, "Your first project", that opens New. **Trouble:** a red chip on the block concerned.

## Project page

**For:** telling one project something, and seeing how far it is.

```
‹ Projects
█ Garden planner          [On] █   the block, large; the reader's own switch and Run now in it
█ Working on Reminders  [Run]  █
[ Message...              + ]      box, then the conversations, as on Home
[1 Plant list ✓][2 Bed ✓][3 …]     Home's step tiles; a press shows the subtasks (D-453)
[Lately 4][Goals 3/5][Reports 4][Decisions 23]
```

- **Colour:** everything on it is the project's; only step tiles and chips carry status.
- **Actions:** write a message; pause or run now.
- **Opens:** the four tiles open below their row, one at a time. *Lately*: what was done, newest first, five and then
  more. *Goals*: done ones filled. *Reports*: titles that open in
  place, all the project's documents included (D-084).
  *Decisions* goes to the Decisions page with this project open (D-555). *Suggestions* is a fifth tile while its agents' proposals wait. A last line,
  "Name, purpose, colour, people", opens the settings; a repeating project's also holds when it runs (regularly on
  chosen nights, or only on a press; D-487) and its steps, the same two controls as when it is made.
- **Repeating project:** the flow's steps as tiles, the next time as a large number, the last result in one line, Run.
- **Moves:** the block arrives from the list; a tile's content flows out of the tile.
- **Dropped:** the description on top, Rename, Edit and colour code as links (all in the last line).
- **Empty:** the box alone, and "Say what it should do first". **Trouble:** what stopped it, as a question on top.

## Priority (being built: D-502 to D-505)

**For:** deciding what comes first. One list of blocks to drag, no repeating projects in it; highlighted things,
repeating ones too, stand above it, leaky. An arrow opens a project's steps, another a step's tasks, as thinner blocks in
the same colour; what belongs together moves together and visibly joins again. Also movable without dragging.

## Chats (Stopped and Sessions together)

**For:** deciding which stopped chats go on, and opening the ones Claude is in now.

```
Chats [Continue all]
▓ Sort the holiday photos  17¹⁵ ▓   app colour, outline in the waiting colour: it needs an answer
▓ [Continue] [Leave]            ▓
RUNNING
█ Garden planner      Open ›    █   the project's colour; a press opens the chat in Claude
▸ Finished 5
```

- **Colour (D-547):** every block is filled in its project's colour, calmer than on Projects (none: the app's). Its state
  is only the outline and a word; when the state changes, the new colour pours over the block once and runs out into the outline, all round: a hole opens in the middle and grows (D-565; `pourOut` in flow.ts).
- **Actions:** Continue or Leave; open a chat.
- **Opens:** a stopped chat: folder, Always for this chat or folder, Run now. A running one: its notes, when it began, its
  technical name. "Rules" at the end, when there are any.
- **Moves:** answered blocks sink below the open ones.
- **Dropped:** the intro, project filters, folder and time lines, "All its notes" links. AFClaude's own stopped chats
  are simply under Running.
- **Rights:** the stopped part is the owner's alone; others see their projects' running chats.
- **Empty:** "Nothing stopped, nothing running." **Trouble:** no link to a chat: "Find it in Claude by this name".

## Decisions (D-508, D-509, D-513, D-545, D-569)

**For:** reading what was decided with everything that belongs to it, and changing it by saying so.

```
Decisions [New] [Fix typos]
[ Search all decisions            ]
█ For all projects              8 █
█ Garden planner 23   [Fix typos] █   open: filled, the others drained
  Dates as day and month      D-24     titles only, in the project's colour
█ Centimetres everywhere      D-22 █   open: the title filled
   “ Your words
     Use centimetres everywhere, also for the old beds ...
   What touches it
   Sharpened by  Miles for distances D-17
   What holds, in full · How AFClaude reads it · Applies to
   (units) (beds)   keywords, topics
   Decided by you 2d ago · Said in a chat · D-22
   [ What should be different?    ] [Send]
  Plants by their common names D-07
```

- **Colour:** the names are blocks; titles wear the project's colour and the open one is filled with it. What it
  carries stands on the page under it: no card, bubble or edge line. The author's words come first, large, behind a
  quotation mark in the project's colour.
- **Order:** words (the first and every later quote, never rewritten), what touches it, replaced, the rule in full,
  AFClaude's reading (not binding), applies to, keywords and topics, how it read before, who, when, where, state,
  number, the box. What a decision doesn't have isn't shown (D-538).
- **What touches it:** replaces, partly replaced (with the part), sharpens, needs, clashes, and decisions its text
  names by number, from both ends, each by its title. Pressing one opens it, with "Back to ..." to return.
- **Keywords and topics:** pressing one shows the others that have it; it stays filled while they are shown.
- **Actions:** open a project; open a title (one at a time); "New" opens the box for a new one. The box under an open
  one is its chat (only there are bubbles): the rule then shows the changed piece filled, with Undo, until it is closed.
  AFClaude's proposals and changes that wait say "To confirm" on the title and are answered inside. Viewers only read.
- **Search:** all of the above; a hit not in the title shows the piece of the field it is in, under the title.
- **Fix typos:** entries with a correction show it under their title, the wrong word crossed out with the right one
  above, and "Take it" and "Keep mine"; the others step aside. While it runs, each block counts up. At the end "Take
  all that are left".
- **Address:** holds the open project (`/decisions/<id>`), so reload and Back keep it (D-555).
- **Wide:** at 1280 px names left, entries right.
- **Moves:** paint runs from the block closed to the one opened, and fills the title that opens.

## Settings (the board)

**For:** getting to one of eight pages, and seeing whether one needs you. Tiles instead of two tab lines, two abreast
(four at 1280 px), each showing its own content instead of an icon:

```
[Hours: the week in small bars   ][Colours: the project colours, slanted]
[Server: solid, "All fine"       ][People: initials with their patches  ]
[Account: a patch per protection ][History: today's changes as patches  ]
[Prompts: lines, changed filled  ][Config: squares, changed filled      ]
```

A tile opens into its page with "‹ Settings" beside the heading. At 1280 px an opened page has all eight names in one line
above it. A page the reader may not open has no tile; with one or two tiles left they still stand here.

## Hours

**For:** saying when AFClaude may work, and how much of the week it leaves you.

- **First:** the week as one Field, all seven days on one screen: a 44 px row per day with solid app-colour pieces, one per
  session window, their times written in them; your usual hours hatched over it as in the picker; tonight at full strength.
  Below it the live sentence: "Tonight from 22³⁰, two sessions, done before you usually start."
- **Scale** (D-583): each row runs from 08:00 to 16:00 of the next day, midnight in its middle ("that day" and "next day"
  written over it). A day's hours may begin after midnight and stay that day's. The other rows' sessions that fall into a
  row's time show there as pale, outlined shadows (D-582); pressed, they lead to their row. Sunday and Monday wrap around.
- **Actions:** drag a piece (it stops where another day's hours begin); for the chosen day: earlier and later, 0 to 4
  sessions, its start typed, and "This day / Same days / All week".
- **Then:** "Kept for you" and "Last hours before the week resets", each Automatic or a number. The figures behind them
  open from there. A past night, pressed, says what it did or why it did not start.
- **Moves:** linked days follow the finger together. **Dropped:** the "Holding until" paragraph, the line of times per day.
- **Empty:** all days off: "AFClaude only works when you press Run." **Trouble:** overlapping your usual hours, or a value
  not recommended, is said in the sentence.

## Colours (being built: D-510, D-511)

**For:** giving every project and meaning its colour. The picker as it is, on its own page: things to colour, area, hue,
sentence, checks. The animation slider from General (now Config) comes last here: it is about looks too.

## Server (Health and Server together)

**For:** knowing at a glance that AFClaude is all right, and getting work back when something went wrong.

```
‹ Settings  Server
█ All fine        checked 25m ago █   solid; trouble: red, what, what to do, [Check again]
GO BACK IN TIME
Tuesday 16, 14³⁰
▮  ▮  ▮  ▬▬▬▬▬▬▬▬▬▬▬◯▨▨▨  now        single copies, then every moment
[Make a copy now]
[Free 14 GB][Last copy 7h][Version]
[Move to another server]
```

- **Colour:** the verdict is the page's largest area. A gap where copies failed is red.
- **Actions:** drag to a moment; make a copy. The knob rests on "now"; only once moved does "Go back to here" appear, and
  what would be lost since is hatched. It opens the steps to do on the server.
- **Opens:** the verdict: the checks with nothing wrong (a problem is said once, in its own area, with its fix). The version tile: name and folders. Move: its own
  steps, one after another.
- **Moves:** a finished copy runs into the bar as new paint.
- **Dropped:** the table of server facts, lists of copies (the bar holds them), four "fine" lines, "How long they are kept"
  (tooltip).
- **Empty:** no copy yet: an empty bar and the button. **Trouble:** as above; several problems, one red area each.

## People

**For:** seeing who is in which project, and changing it.

- **First:** "People [Invite]", then per person: picture, name, and a patch per project they are in: edge = viewer,
  lower diagonal half of paint, its edge a flowing front (D-614) = editor, full = manager, each with its letter. An owner has one app-coloured patch, "Everything".
- **Actions:** press a patch, or "+" for a project they lack: No access, Viewer, Editor, Manager open under it as buttons.
  Editor and Manager say in one sentence that this steers Claude with its safety prompts off, and wait for a confirm.
- **Opens:** the name: reset sign-in, make owner, remove. **Computers** follow, the same way.
- **Moves:** the patch fills to its new share. **Dropped:** all projects listed under everybody, role descriptions (tooltip).
- **Empty:** you alone, and Invite. **Trouble:** somebody without any access has the chip "No access yet".

## Account

**For:** checking that your sign-in is safe, and mending it.

- **First:** a tile each for password, passkeys, second step, recovery codes and devices: solid "ok" colour when good,
  amber with its reason when not ("3 codes left"). Your name and Sign out stand beside the heading.
- **Actions:** a tile opens its form in place, one at a time. **Last:** the time zone.
- **Moves:** a mended tile turns from amber. **Dropped:** forms open from the start, explanations under each heading.
- **Trouble:** no second step makes that tile the first and widest.

## Prompts

**For:** changing what Claude is told.

- **First:** the moments of a run as blocks in the app's colour, in their order, some with "2 changed".
- **Actions:** open a moment, then a text, and edit it. **Colour:** AFClaude's placeholders are app-coloured patches in the
  text, a project's wear its colour; choosing a project fills in its values. Differences look like a changed decision.
- **Opens:** who gets it, the default, reset. **Moves:** values flow into their places.
- **Dropped:** the search until there are more than can be seen, grey descriptions (tooltip).
- **Trouble:** a missing placeholder is a red patch where it was; Save waits. A newer default is an amber chip.

## History

**For:** taking back something that was changed.

- **First:** a search, then the days. A change is a solid square in its project's colour with who did it (initial, chat or
  AFClaude's mark), one sentence, and Undo. Values are two patches: the old drained, the new filled.
- **Actions:** Undo; the search also takes names and projects, and offers them as you type.
- **Opens:** time, details and why it cannot be undone. Several changes by one person or chat within an hour are one row
  with their number.
- **Moves:** undoing, paint runs back from the new patch into the old. **Dropped:** both filter rows, name and time lines.
- **Empty:** "Nothing changed yet." **Trouble:** changed again since: it says what undoing would lose, first.

## Config

**For:** finding one of the many settings, the ones likely to be changed first (D-616). Called "General" before;
its old address `/settings/general` leads to `/settings/config`.

- **First:** a search, then "Changed by you" with each such setting and its control, "All back to default" beside its
  heading; then the categories as names over a line, two abreast (three on a desktop), with a filled square per changed
  setting. No cards (D-577). Order: Your usage, When it works, Using up your week, Your chats, Long and idle chats,
  Signing in, Safety copies, Disk and records, Sign-in service, Claude and server, Job time limits.
- **Actions:** change a value; "Back to Automatic" (or to the default) beside a changed one. **Opens:** a category in
  place, its reset at the end. Nothing follows the categories (D-540). Which setting is where:
  `views/generalModel.ts` (`CATEGORIES`).
- **Search:** finds every setting, also one set on Hours or one that has no effect now: it says why and leads there.
- **Dropped:** "Most used" (now on Hours), "Smallest budget worth starting" (D-541), default lines (tooltip), Animations
  (Colours), "AFClaude: On" (top bar).
- **Only what applies** (D-538, holds for the whole app): a setting that has no effect with what is chosen is not on the
  page; choosing something else flows its settings in and the others out. Its value is kept. One table says which:
  `views/visibility.ts`.
- **Empty:** nothing changed: the groups come first. **Trouble:** a value not recommended is amber and says why (D-479).

## Notes: dissolved

It was the backend's documents under one roof, and nobody comes for "documents". Last run went to Home, progress, goals and
reports to their project, reports about the whole install to AFClaude's own project, put-away notices to Home's "Past".
