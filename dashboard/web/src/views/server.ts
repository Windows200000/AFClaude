// The Server page (under Settings): the server AFClaude runs on, its safety copies, going back to an earlier
// moment, and taking AFClaude to another server (design §11, F10). What the dashboard may not do itself is
// shown as the exact step to run on the server. The checks are on the Health page and only linked here.
import { Fragment, h } from "preact";
import { useState } from "preact/hooks";
import { Dialog } from "../components/dialog.ts";
import { Tooltip } from "../components/tooltip.ts";
import { formatAge, formatFull } from "../format.ts";
import { kw, say, type Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { Button, Check, Form, Input, MAX_PASSWORD_INPUT, MIN_PASSWORD, Submit } from "./forms.ts";
import { sizeWords } from "./healthModel.ts";
import type { Clock } from "./parts.ts";
import { fromWallClock, inHistory, MOVE_STEPS, newestCopies, passwordProblem, rollbackCommand, TIER_WORDS,
  UNLOCK_COMMAND, wallClock, type Copy, type MoveChoices, type ServerState, type Tier } from "./serverModel.ts";

export type ServerData =
  | { readonly load: "loading" }
  | { readonly load: "failed" }
  | ({ readonly load: "ok" } & ServerState);

/** Every write asks for a fresh check that it is you first (step-up, design §09); the app shows that dialog. */
export interface ServerActions {
  copyNow(): void;
  /** What going back to `at` would undo, in plain lines. Changes nothing. */
  look(at: string): Promise<readonly string[]>;
  /** true: confirmed as you; the step for the server may be shown. */
  rollback(at: string): Promise<boolean>;
  makeMove(choices: MoveChoices): void;
  download(): void;
  reload(): void;
}

export interface ServerLink {
  readonly href: string;
  readonly onClick?: (event: MouseEvent) => void;
}

export interface ServerLinks {
  readonly health: ServerLink;
  readonly general: ServerLink;
}

const TIER_TIPS: Readonly<Record<Tier, string>> = {
  daily: "Made by AFClaude on its own, once a day. Older ones are removed after a while.",
  weekly: "One daily copy a week is marked like this and kept longer; the two latest stay in any case.",
  manual: "Made because someone pressed the button.",
};

const link = (text: string, tip: Text, to: ServerLink) =>
  h(Tooltip, { text: tip, control: true, children: h("a", { className: "sv-link", ...to }, text) });

const head = (text: string, tip: Text) => h("h2", null, note("span", tip, {}, text));

const command = (line: string, tip: Text) => note("pre", tip, { className: "sv-command" }, h("code", null, line));

function Facts(props: { readonly data: ServerState; readonly links: ServerLinks }) {
  const { server } = props.data;
  const rows: readonly (readonly [string, string, string])[] = [
    ["Name", server.name, "What this server calls itself, so you know which one you are looking at."],
    ["AFClaude", server.version, "The version running here. Another server needs the same or a newer one."],
    ["Projects", server.projectsFolder, "The folder on the server that your projects are in."],
    ["Data", server.dataFolder, "The folder with everything AFClaude knows. Safety copies are kept inside it."],
    ["Free", `${sizeWords(server.freeBytes)}, copies take ${sizeWords(server.copiesBytes)}`,
      "Room left where the data is, and how much of it the safety copies use."],
  ];
  return h("section", { className: "sv-part" }, [
    head("This server", "Where AFClaude runs and where it keeps things. Nothing here can be changed."),
    h("dl", { className: "sv-facts" }, rows.map(([name, value, tip]) => h(Fragment, { key: name }, [
      h("dt", null, note("span", tip, {}, name)), h("dd", null, note("span", tip, {}, value))]))),
    server.problems.length === 0 ? null : h("div", { className: "sv-bad", role: "alert" }, [
      note("p", "Something on this server needs you. The Health page says what to do about it.", {},
        server.problems.join(" ")),
      link("Open Health", say`Shows each of the ${kw("hostChecks", "server checks")} and what to do about a failing one.`,
        props.links.health),
    ]),
  ]);
}

function CopyRow(props: { readonly copy: Copy; readonly clock: Clock }) {
  const { copy, clock } = props;
  const tip = `${TIER_TIPS[copy.tier]} Made ${formatFull(copy.at, clock.timeZone)}, in your time zone.`;
  return h("li", null, note("span", tip, { className: "sv-copy" }, [
    h("span", null, formatFull(copy.at, clock.timeZone)),
    h("span", { className: "sv-muted" }, `${TIER_WORDS[copy.tier]}, ${sizeWords(copy.bytes)}`),
  ]));
}

function Copies(props: { readonly data: ServerState; readonly actions: ServerActions; readonly links: ServerLinks;
  readonly clock: Clock }) {
  const { data, actions, clock } = props;
  const { shown, rest } = newestCopies(data.copies);
  const last = shown[0];
  const moving = data.move.phase !== "none" || data.movedAt !== null;
  const list = (copies: readonly Copy[]) => h("ul", { className: "sv-list" },
    copies.map((copy) => h(CopyRow, { key: copy.id, copy, clock })));
  const state = data.copying ? ["info", "Making a copy…", "AFClaude goes on working meanwhile. Only one copy is made at a time."]
    : data.failed !== null ? ["error", `The last copy failed, ${formatAge(data.failed.at, clock.now)} ago`,
      data.failed.full ? "The disk had no room. Free some space on the server, then make a copy."
        : "Make a copy to try again. If it fails again, open Health."]
    : last === undefined ? ["warn", "No safety copy yet", "Until there is one, a mistake can't be undone. Make one now."]
    : ["ok", `Last good copy ${formatAge(last.at, clock.now)} ago`, "It was checked after it was made and it can be restored."];
  return h("section", { className: "sv-part" }, [
    head("Safety copies", say`Each ${kw("backup", "safety copy")} holds everything AFClaude knows, to get it back.`),
    h("div", { className: `sv-state sv-state--${state[0]}`, role: state[0] === "error" ? "alert" : "status" }, [
      note("p", state[2]!, { className: "sv-strong" }, state[1]!),
      data.failed === null && last !== undefined && !data.copying ? null : note("p", state[2]!, {}, state[2]!),
      data.failed !== null && last !== undefined
        ? note("p", "Older copies stay as they are when a new one fails.", { className: "sv-muted" },
          `Last good copy ${formatAge(last.at, clock.now)} ago`) : null,
    ]),
    data.movedAt !== null ? null : h(Button, { text: data.copying ? "Copying…" : data.failed !== null ? "Try again" : "Make a copy now",
      quiet: false, busy: data.copying || moving,
      tip: moving ? "Waits while AFClaude is being moved: one such job runs at a time."
        : say`Makes a ${kw("backup", "safety copy")} right away, besides the daily one. It asks that it is you first.`,
      onClick: actions.copyNow }),
    last === undefined ? null : list(shown),
    rest.length === 0 ? null : h("details", { className: "sv-fold" }, [
      h("summary", null, h(Tooltip, { text: "The older copies. Press to open or close.",
        children: h("span", null, `Older copies (${rest.length})`) })),
      list(rest),
    ]),
    h("p", null, link("How long they are kept", "Opens General settings, where you choose how many copies stay and how far back you can go.",
      props.links.general)),
  ]);
}

function Back(props: { readonly data: ServerState; readonly actions: ServerActions; readonly clock: Clock }) {
  const { data, actions, clock } = props;
  const [value, setValue] = useState("");
  const [looked, setLooked] = useState<{ readonly at: string; readonly lines: readonly string[] } | null>(null);
  const [asking, setAsking] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const from = data.historyFrom;
  const at = fromWallClock(value, clock.timeZone);
  const good = inHistory(at, from, clock.now);
  if (from === null) {
    return h("section", { className: "sv-part" }, [
      head("Go back to an earlier moment", "Undoes what happened in AFClaude since a moment you choose."),
      note("p", "It becomes possible once the undo history has begun.", { className: "sv-muted" }, "No history yet"),
    ]);
  }
  return h("section", { className: "sv-part" }, [
    head("Go back to an earlier moment", "Undoes what happened in AFClaude since a moment you choose."),
    h("details", { className: "sv-fold" }, [
      h("summary", null, h(Tooltip, { text: "For after a mistake or a bad change. Press to open or close.",
        children: h("span", null, "Choose a moment") })),
      note("div", `Any moment from ${formatFull(from, clock.timeZone)} until now, in your time zone.`,
        { className: "entry" }, [
          h("label", { for: "sv-moment" }, "Go back to"),
          h("input", { id: "sv-moment", type: "datetime-local", value, min: wallClock(from, clock.timeZone),
            max: wallClock(clock.now, clock.timeZone), onInput: (event: Event) => {
              setValue((event.target as HTMLInputElement).value);
              setLooked(null);
              setConfirmed(false);
            } }),
        ]),
      value !== "" && !good ? note("p", "Only moments in the kept history can be chosen.",
        { className: "form-error", role: "alert" }, "That moment is outside what is kept.") : null,
      h(Button, { text: "See what would be lost", busy: !good,
        tip: "Lists what would be undone. It changes nothing. Choose a moment first.",
        onClick: () => {
          if (at !== null) void actions.look(at).then((lines) => setLooked({ at, lines }));
        } }),
      looked === null ? null : h("div", { className: "sv-lost" }, [
        note("p", "What AFClaude would forget by going back.", { className: "sv-strong" },
          `Lost since ${formatFull(looked.at, clock.timeZone)}:`),
        h("ul", null, looked.lines.map((line) => h("li", { key: line }, note("span", "Written after that moment.", {}, line)))),
        note("p", "Going back only rewinds AFClaude's own records.", { className: "sv-muted" },
          "Chats that ran and code already sent stay as they are. AFClaude starts paused."),
        confirmed ? null : h(Button, { text: "Go back to this moment", quiet: false,
          tip: "Asks once more and checks it is you, then shows the step to run on the server.",
          onClick: () => setAsking(true) }),
      ]),
      looked !== null && confirmed ? h("div", { className: "sv-steps" }, [
        note("p", "The dashboard can't replace the data it is running on, so this part is done on the server.",
          { className: "sv-strong" }, "Now run this on the server"),
        note("p", "So nothing writes while the data is replaced.", {}, "Stop AFClaude's services, then check first:"),
        command(rollbackCommand(looked.at, true), "Shows what the real step would do, without doing it."),
        note("p", "The data of now is kept beside the old one, so this can be undone.", {}, "Then go back:"),
        command(rollbackCommand(looked.at, false), "Goes back to the moment. It is refused shortly before your run hours start."),
        note("p", "Look around before you switch it on again.", {}, "Start the services. AFClaude is paused."),
      ]) : null,
    ]),
    asking && looked !== null ? h(Dialog, { title: "Go back to then?", onClose: () => setAsking(false), children: [
      note("p", "What was written since is no longer there afterwards.", {},
        `Everything since ${formatFull(looked.at, clock.timeZone)} will be gone from AFClaude.`),
      h("p", { className: "sv-buttons" }, [
        h(Button, { text: "Yes, go back", quiet: false, tip: "Checks it is you, then shows the step for the server.",
          onClick: () => {
            setAsking(false);
            void actions.rollback(looked.at).then(setConfirmed);
          } }),
        h(Button, { text: "Keep things as they are", tip: "Closes this; nothing changes.", onClick: () => setAsking(false) }),
      ]),
    ] }) : null,
  ]);
}

const HISTORY_CHOICES = [
  { history: true, text: "Take it along", tip: "The new server can also go back to moments before the move. The file is much bigger." },
  { history: false, text: "Leave it here", tip: "The file is small. The new server can only go back to moments after the move." },
] as const;

function MoveForm(props: { readonly actions: ServerActions; readonly copying: boolean }) {
  const [login, setLogin] = useState(true);
  const [history, setHistory] = useState(true);
  const [problem, setProblem] = useState<string | null>(null);
  const [choices, setChoices] = useState<MoveChoices | null>(null);
  return h(Fragment, null, [
    h(Form, {
      label: "Make the move file",
      onSend: (read) => {
        const password = read("password");
        const wrong = passwordProblem(password, read("again"), MIN_PASSWORD);
        setProblem(wrong);
        if (wrong === null) setChoices({ login, history, password });
      },
      children: [
        h("div", { key: "login", className: "sv-login" }, h(Check, { name: "login", label: "Include the Claude sign-in",
          initial: true, onChange: setLogin,
          tip: say`Puts your ${kw("claudeAccount", "Claude account")} sign-in in the file, so the new server can work at once.` })),
        login ? note("p", "Keep the file and its password to yourself.", { key: "warn", className: "sv-red" },
          "Whoever has the file and the password can use your Claude account. Using it on both servers signs one out.")
          : note("p", "Without it, sign Claude in on the new server.", { key: "warn", className: "sv-muted" },
            "You will sign in to Claude again on the new server."),
        note("p", "The history of changes that lets you go back to an earlier moment.", { key: "h" }, "Undo history"),
        h("div", { key: "history", className: "sv-buttons", role: "group", "aria-label": "Undo history" },
          HISTORY_CHOICES.map((choice) => h(Tooltip, { key: choice.text, text: choice.tip, control: true,
            children: h("button", { type: "button", className: "option flow", "aria-pressed": history === choice.history ? "true" : "false",
              onClick: () => setHistory(choice.history) }, choice.text) }))),
        h(Input, { key: "p", label: "Password for the file", name: "password", type: "password", autocomplete: "new-password",
          minlength: MIN_PASSWORD, maxlength: MAX_PASSWORD_INPUT, hint: `At least ${MIN_PASSWORD} characters`,
          tip: "Locks the file. You type it again on the new server; it can't be recovered if you forget it." }),
        h(Input, { key: "again", label: "The same password again", name: "again", type: "password",
          autocomplete: "new-password", maxlength: MAX_PASSWORD_INPUT, tip: "Catches a typing mistake before it locks you out." }),
        problem === null ? null : note("p", "Nothing was started.", { key: "no", className: "form-error", role: "alert" }, problem),
        h(Submit, { key: "go", text: "Make the move file", busy: props.copying,
          tip: "Asks once more, checks it is you, then pauses AFClaude and locks this server." }),
      ],
    }),
    choices === null ? null : h(Dialog, { title: "Move AFClaude away?", onClose: () => setChoices(null), children: [
      note("p", say`So two servers never work on the same projects with one ${kw("claudeAccount", "Claude account")}.`, {},
        "This server stops working for good once the file is made. Only an owner can unlock it, on the server."),
      h("p", { className: "sv-buttons" }, [
        h(Button, { text: "Yes, move", quiet: false, tip: "Checks it is you, then starts making the file.", onClick: () => {
          setChoices(null);
          props.actions.makeMove(choices);
        } }),
        h(Button, { text: "Not now", tip: "Closes this; nothing changes.", onClick: () => setChoices(null) }),
      ]),
    ] }),
  ]);
}

function Guide(props: { readonly data: ServerState; readonly login: boolean }) {
  const { data } = props;
  const steps: readonly (readonly [string, Text])[] = [
    [`Install Docker, tmux, Claude Code ${data.claudeVersion} or newer, SSH and AFClaude's bridge.`,
      "What AFClaude needs to run there."],
    [`Start AFClaude ${data.server.version} or newer at the same web address, with a new, empty data folder.`,
      say`${kw("passkey", "Passkeys")} belong to the address: at another one you set them up again.`],
    ["Run setup, choose to restore from a file, give it this file and its password.", "The setup asks for both."],
    ["Choose the folder for projects.", "It may be another one than here."],
    ...(props.login ? [] : [["Sign Claude in.", "The sign-in was left out of the file."] as const]),
    [`Fetch your projects again: ${data.repositories.join(", ")}.`, "Their code is not in the file."],
    ["Check what setup reports, then switch AFClaude on.", "It starts paused, so you can look first."],
  ];
  return h("details", { className: "sv-fold", open: true }, [
    h("summary", null, h(Tooltip, { text: "What to do on the new server, in order. Press to open or close.",
      children: h("span", null, "On the new server") })),
    h("ol", null, steps.map(([text, tip]) => h("li", { key: text }, note("span", tip, {}, text)))),
  ]);
}

function MovePart(props: { readonly data: ServerState; readonly actions: ServerActions; readonly clock: Clock }) {
  const { data, actions, clock } = props;
  const { move, movedAt } = data;
  return h("section", { className: "sv-part" }, [
    head("Move to another server", "Takes AFClaude, with everything it knows, to another server."),
    move.phase === "making" ? h("div", { className: "sv-state sv-state--info", role: "status" }, [
      note("p", "It takes a few minutes. You can leave this page.", { className: "sv-strong" }, "Making the move file…"),
      h("ol", { className: "sv-progress" }, MOVE_STEPS.map((name, index) => {
        const [word, state] = index < move.step ? ["done", "done"] : index === move.step ? ["now", "now"] : ["to come", "later"];
        return h("li", { key: name, className: `sv-step--${state}` },
          note("span", `This step is ${word === "now" ? "running" : word}.`, {}, `${name} (${word})`));
      })),
    ]) : null,
    move.phase === "ready" ? h(Fragment, null, [
      note("p", "The file holds everything; this server is now locked.", { className: "sv-strong" },
        `The move file is ready: ${sizeWords(move.bytes)}, ${move.login ? "with" : "without"} the Claude sign-in, ${
          move.history ? "with" : "without"} the undo history.`),
      h(Button, { text: "Download the file", quiet: false, tip: "Saves it to your device. It asks that it is you first.",
        onClick: actions.download }),
      h(Guide, { data, login: move.login }),
    ]) : null,
    movedAt === null ? null : h("div", { className: "sv-state sv-state--warn", role: "status" }, [
      note("p", say`It can't work twice: two servers would act on the same projects with one ${kw("claudeAccount", "Claude account")}.`,
        { className: "sv-strong" }, `Locked: AFClaude moved away ${formatAge(movedAt, clock.now)} ago`),
      note("p", "Unlocking is only for when the new server never started.", {},
        "Only an owner, in person, can unlock it. Do so only if the new server is not running:"),
      command(UNLOCK_COMMAND, "Run it on this server. AFClaude cannot do this itself, and it stays paused afterwards."),
    ]),
    movedAt !== null && move.phase === "none" ? h(Guide, { data, login: true }) : null,
    movedAt === null && move.phase === "none" ? h("details", { className: "sv-fold sv-move" }, [
      h("summary", null, h(Tooltip, { text: "Makes one file for the new server. Nothing happens until you confirm. Press to open or close.",
        children: h("span", null, "Make a move file") })),
      h(MoveForm, { actions, copying: data.copying }),
    ]) : null,
  ]);
}

export function ServerPage(props: { readonly data: ServerData; readonly actions: ServerActions;
  readonly links: ServerLinks; readonly clock: Clock }) {
  const { data, actions, clock, links } = props;
  if (data.load === "loading") {
    return h("div", { className: "server" },
      note("p", "What the server says about itself is on its way.", { className: "sv-muted", role: "status" }, "Loading…"));
  }
  if (data.load === "failed") {
    return h("div", { className: "server" }, h("div", { className: "sv-bad", role: "alert" }, [
      note("p", "So that no old state passes for how things are now, nothing is shown.", {},
        "This page could not be loaded. Is the server up?"),
      h(Button, { text: "Try again", tip: "Asks the server once more.", onClick: actions.reload }),
    ]));
  }
  return h("div", { className: "server" }, [
    h(Facts, { data, links }),
    h(Copies, { data, actions, links, clock }),
    data.movedAt === null && data.move.phase === "none" ? h(Back, { data, actions, clock }) : null,
    h(MovePart, { data, actions, clock }),
  ]);
}
