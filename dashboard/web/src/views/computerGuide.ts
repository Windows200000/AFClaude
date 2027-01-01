// The short guide for connecting another computer (D-574), a page of its own under Server: one button, one line
// to copy that holds the one-time code (D-730, D-680), and what you see when it worked. The line runs the file
// this dashboard serves (connect_script.py). The one-time code is made here.
import { h } from "preact";
import { CopyBox } from "../components/copyBox.ts";
import { Tooltip } from "../components/tooltip.ts";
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

/** The one line for the other computer's terminal. */
export const connectLine = (address: string, code: string): string =>
  `curl -fsSL ${address}/connect.py | python3 - ${address} ${code}`;

export function ComputerGuide(props: GuideProps) {
  return h("div", { className: "server" }, [
    h(PageHead, { key: "head", title: "Set up a computer",
      tip: "So Claude Code on another computer of yours can use this AFClaude.",
      // not a bare heading: it stays on a wide screen too, where the list above only says "Server"
      children: [] }),
    note("p", "Nothing to download first: that computer only needs Python 3 and Claude Code.", { key: "intro" },
      "Get a line here, then paste it in a terminal on that computer."),
    h("div", { key: "get", className: "sv-buttons" }, h(Tooltip, { control: true,
      text: "Makes a line for one computer. It asks that it is you first.",
      children: h("button", { type: "button", className: "button", onClick: props.onCode }, "Get a code") })),
    props.code === null ? null : h(CopyBox, { key: "line", code: connectLine(props.address, props.code) }),
    props.code === null ? null : note("p", "After that, press the button again for a new line.",
      { key: "holds", className: "sv-muted" }, `Works once, for ${CODE_MINUTES} minutes.`),
    props.said === null ? null : h("p", { key: "said", className: "unbuilt", role: "status" }, props.said),
    note("p", "A new computer can do nothing until an owner says what it may.", { key: "sees" },
      "It worked when the terminal says “Connected”. "
      + (props.manages ? "Then give it rights on the Server page, under Computers."
        : "Giving rights on this page isn't built yet.")),
    h("div", { key: "back", className: "sv-buttons" }, h(Tooltip, { control: true, text: "To the Server page.",
      children: h("a", { className: "button button--quiet", href: props.back.href, onClick: props.back.onClick },
        "Back to Server") })),
  ]);
}
