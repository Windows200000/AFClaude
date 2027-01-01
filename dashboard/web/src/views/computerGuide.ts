// The short guide for connecting another computer (D-574), a page of its own under Server: one thing per step,
// the commands ready to copy (D-680) and what you see when a step worked. The facts are mcp_register.md's
// "Another machine" and what `machine register` prints (machine_remote.py). The one-time code is made here.
import { h, type ComponentChildren } from "preact";
import { CopyBox } from "../components/copyBox.ts";
import { Tooltip } from "../components/tooltip.ts";
import type { Text } from "../glossary.ts";
import { note } from "./explain.ts";
import type { LinkProps } from "./projects.ts";
import { PageHead } from "./shapes.ts";

export const GUIDE_PATH = "/host/computer";
export const CODE_MINUTES = 15;

export interface GuideProps {
  /** The dashboard's public address, which the other computer registers at. */
  readonly address: string;
  /** The one-time code once it is made. */
  readonly code: string | null;
  /** What pressing "Get a code" answered, when it made none. */
  readonly said: string | null;
  /** Whether rights can be given on the Server page already. */
  readonly manages: boolean;
  readonly onCode: () => void;
  readonly back: LinkProps;
}

export function ComputerGuide(props: GuideProps) {
  const step = (key: string, does: string, tip: Text, more: readonly ComponentChildren[], sees: string | null) =>
    h("li", { key }, [
      note("strong", tip, {}, does),
      ...more,
      sees === null ? null : h("p", { key: "sees", className: "sv-muted" }, sees),
    ]);
  return h("div", { className: "server" }, [
    h(PageHead, { key: "head", title: "Set up a computer",
      tip: "So Claude Code on another computer of yours can use this AFClaude.",
      // not a bare heading: it stays on a wide screen too, where the list above only says "Server"
      children: [] }),
    h("ol", { key: "steps", className: "sv-todo sv-guide" }, [
      step("code", "Put AFClaude's code on that computer.",
        "Only the code is needed there, with Python 3 and Claude Code: no database and no service.", [],
        "You see a folder with afclaude.py in it."),
      step("once", "Here, get a one-time code.", "So only a computer you chose gets in.", [
        h("div", { key: "get", className: "sv-buttons" }, h(Tooltip, { control: true,
          text: "Makes a code for one computer. It asks that it is you first.",
          children: h("button", { type: "button", className: "button", onClick: props.onCode }, "Get a code") })),
        props.code === null ? null : h(CopyBox, { key: "the-code", code: props.code }),
        props.said === null ? null : h("p", { key: "said", className: "unbuilt", role: "status" }, props.said),
      ], `You see a code. It works once, for ${CODE_MINUTES} minutes.`),
      step("register", "On that computer, in that folder, run this.",
        "Registers the computer here and keeps its key in a file only you can read.",
        [h(CopyBox, { key: "run", code: `python3 afclaude.py machine register ${props.address}` })],
        "It asks for the code: paste it. Then it says the computer is registered."),
      step("add", "Run the line it printed, starting “claude mcp add-json”.",
        "Tells Claude Code there where AFClaude is. It changes that computer's Claude settings, so you run it yourself.",
        [h("p", { key: "tunnel" }, "Reaching this server only through your own tunnel? First change the address in "
          + "that line to the forwarded MCP port.")], null),
      step("check", "Check it there.", "Shows whether Claude Code reaches AFClaude.",
        [h(CopyBox, { key: "list", code: "claude mcp list" })], "afclaude is listed as Connected."),
      step("rights", "Give it rights.", "A new computer can do nothing until an owner says what it may.",
        [h("p", { key: "where" }, props.manages ? "On the Server page, under Computers, press its name or a project."
          : "Giving rights on this page isn't built yet.")],
        props.manages ? "Its rights show beside its name." : null),
    ]),
    h("div", { key: "back", className: "sv-buttons" }, h(Tooltip, { control: true, text: "To the Server page.",
      children: h("a", { className: "button button--quiet", href: props.back.href, onClick: props.back.onClick },
        "Back to Server") })),
  ]);
}
