// Settings as a board (16_pages.md, "Settings (the board)"): one tile per page, each showing its own content
// instead of an icon, so that one sees whether a page needs one. A function of its props; a tile without
// data is its name alone.
import { h, type ComponentChildren } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import type { Text } from "../glossary.ts";
import { projectVars } from "../projectColor.ts";
import { openOut, PageHead, type LinkTo } from "./shapes.ts";

/** "general" is the page shown as Config. */
export type TileName = "window" | "colors" | "host" | "people" | "account" | "signin" | "audit" | "prompts" | "general";

export interface BoardData {
  /** A row per day, its session windows as shares of the row. */
  readonly window?: { readonly days: readonly (readonly { readonly from: number; readonly to: number }[])[];
    readonly state: string };
  /** The projects' colours. */
  readonly colors?: readonly string[];
  readonly host?: { readonly ok: boolean; readonly state: string };
  /** A person's patches: a project's colour (null = everything), filled unless they only look. */
  readonly people?: readonly { readonly name: string;
    readonly patches: readonly { readonly color: string | null; readonly looks: boolean }[] }[];
  /** A patch per protection of the sign-in, good or not. */
  readonly account?: { readonly good: readonly boolean[]; readonly state: string };
  /** A patch per way of signing in: open or closed (D-622). */
  readonly signin?: { readonly open: readonly boolean[]; readonly state: string };
  /** Today's changes, each in its project's colour (null = the app's). */
  readonly audit?: { readonly colors: readonly (string | null)[]; readonly state: string };
  /** A line per text, changed ones filled. */
  readonly prompts?: { readonly changed: readonly boolean[]; readonly state: string };
  /** A square per setting worth showing, changed ones filled. */
  readonly general?: { readonly changed: readonly boolean[]; readonly state: string };
}

export interface BoardPage {
  readonly name: TileName;
  readonly label: string;
  readonly tip: Text;
  readonly link: LinkTo;
}

const painted = (color: string | null, className: string) => h("i", color === null ? { className }
  : { className: `${className} themed`, style: projectVars(color) });

const share = (part: number): string => `${Math.round(part * 1000) / 10}%`;

function content(name: TileName, data: BoardData): ComponentChildren {
  switch (name) {
    case "window":
      return data.window === undefined ? null : h("span", { className: "door-week" }, data.window.days.map((day, at) =>
        h("span", { key: at }, day.map((piece, index) => h("i", { key: index,
          style: { left: share(piece.from), width: share(piece.to - piece.from) } })))));
    case "colors":
      return data.colors === undefined ? null : h("span", { className: "door-colours" },
        data.colors.slice(0, 8).map((color, at) => h("span", { key: at, className: "themed",
          style: projectVars(color) })));
    case "people":
      return data.people === undefined ? null : h("span", { className: "door-people" },
        data.people.slice(0, 3).map((person) => h("span", { key: person.name }, [
          h("b", null, person.name.slice(0, 1).toUpperCase()),
          ...person.patches.slice(0, 5).map((patch, at) => h("i", { key: at,
            className: `${patch.looks ? "looks" : "steers"}${patch.color === null ? "" : " themed"}`,
            ...(patch.color === null ? {} : { style: projectVars(patch.color) }) })),
        ])));
    case "account":
      return data.account === undefined ? null : h("span", { className: "door-keys" },
        data.account.good.map((good, at) => h("i", { key: at, className: good ? "good" : "amber" })));
    case "signin":
      return data.signin === undefined ? null : h("span", { className: "door-keys" },
        data.signin.open.map((open, at) => h("i", { key: at, className: open ? "good" : "closed" })));
    case "audit":
      return data.audit === undefined ? null : h("span", { className: "door-log" },
        data.audit.colors.slice(0, 14).map((color, at) => h("span", { key: at }, painted(color, "patch"))));
    case "prompts":
      return data.prompts === undefined ? null : h("span", { className: "door-lines" },
        data.prompts.changed.slice(0, 5).map((changed, at) => h("i", { key: at, className: changed ? "changed" : "" })));
    case "general":
      return data.general === undefined ? null : h("span", { className: "door-squares" },
        data.general.changed.slice(0, 12).map((changed, at) => h("i", { key: at, className: changed ? "changed" : "" })));
    default:
      return null;
  }
}

function stateOf(name: TileName, data: BoardData): string | null {
  const held = name === "colors" || name === "people" ? undefined : data[name];
  return held === undefined ? null : held.state;
}

export function SettingsBoard(props: { readonly pages: readonly BoardPage[]; readonly data: BoardData }) {
  return h("div", { className: "settings-board" }, [
    h(PageHead, { title: "Settings" }),
    h("div", { className: "board" }, props.pages.map((page) => {
      const state = stateOf(page.name, props.data);
      const tone = page.name === "host" && props.data.host !== undefined
        ? ` door--${props.data.host.ok ? "ok" : "bad"}` : "";
      const now = `Now: ${state}.`;
      const text: Text = state === null ? page.tip
        : typeof page.tip === "string" ? `${page.tip} ${now}` : [...page.tip, ` ${now}`];
      return h(Tooltip, { key: page.name, text,
        control: true, className: "door-wrap", children: h("a", {
          className: `door door--${page.name}${tone}`,
          href: page.link.href,
          onClick: (event: MouseEvent) => {
            const tile = event.currentTarget as Element;
            page.link.onClick(event);
            if (event.defaultPrevented) openOut(tile);
          },
        }, [
          h("strong", { className: "door-name" }, page.label),
          content(page.name, props.data),
          h("span", { className: "door-state" }, state),
        ]) });
    })),
  ]);
}
