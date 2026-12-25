// The end of set-up (D-475): "What's next?" with the things to do, and the tooltip guide in front of them
// (components/guide.ts): nothing can be pressed until a tooltip has been opened and shaken away.
import { h } from "preact";
import { useEffect, useRef } from "preact/hooks";
import { endGuide, startSetupGuide } from "../components/guide.ts";
import { Tooltip } from "../components/tooltip.ts";
import { ROLE_COLORS } from "../palette.ts";
import { lastByKey } from "../welcome/pool.ts";
import { AuthCard } from "./auth.ts";
import { note, tip, type Tip } from "./explain.ts";

export interface WhatsNextProps {
  readonly onProject: () => void;
  readonly onSettings: () => void;
  readonly onColors: () => void;
  readonly onSkip: () => void;
}

interface Choice {
  readonly name: "project" | "settings" | "colors";
  readonly title: string;
  readonly line: string;
  readonly tip: Tip;
}

const CHOICES: readonly Choice[] = [
  { name: "project", title: "Create your first project", line: "It gets its own colour.",
    tip: tip("Start something for Claude to work on.", "A project has its own colour and messages.") },
  { name: "settings", title: "Look into the settings", line: "How much it moves, and more.",
    tip: tip("How the dashboard behaves.", "Everything here can be changed later.") },
  { name: "colors", title: "Choose your colours", line: "Every colour can be yours.",
    tip: tip("Change what the colours look like.", "The meaning colours and your projects.") },
];

export function WhatsNext(props: WhatsNextProps) {
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    // after the page has been drawn: the guide looks for what it can explain
    const timer = setTimeout(() => {
      const heading = ref.current?.querySelector<HTMLElement>("h1");
      // only where something is drawn: a browser
      if (typeof heading?.animate === "function") startSetupGuide(heading, () => {}, lastByKey());
    }, 700);
    return () => {
      clearTimeout(timer);
      endGuide();
    };
  }, []);
  const press = { project: props.onProject, settings: props.onSettings, colors: props.onColors };
  return h("div", { ref, className: "next" }, h(AuthCard, { title: "What's next?", children: [
    h("div", { className: "next-choices" }, CHOICES.map((choice) => h(Tooltip, { key: choice.name, ...choice.tip,
      control: true, className: "tip-button", children: h("button", { type: "button",
        className: `next-choice next-choice--${choice.name}`, onClick: press[choice.name] }, [
        h("span", { className: "next-drop", "aria-hidden": "true" }),
        h("span", { className: "next-text" }, [h("strong", null, choice.title), h("span", null, choice.line)]),
      ]) }))),
    note("p", tip("What the colours say.", "Hold one to hear what it means."), { className: "next-legend" },
      "Colours here mean something:"),
    h("div", { className: "next-colors" }, ROLE_COLORS.map((role) => h(Tooltip,
      // not a note: the guide picks its two things among these
      { key: role.id, ...tip(`${role.label}.`, role.about), as: "span", className: `next-color next-color--${role.id}`,
        children: [
        h("span", { className: "next-blot", "aria-hidden": "true" }),
        h("span", { className: "next-word" }, role.id === "app" ? "AFClaude" : role.label),
      ] }))),
    h("p", { className: "auth-links" }, h(Tooltip, { ...tip("Straight to the dashboard.", "Nothing is lost by it."),
      control: true, children: h("button", { type: "button", className: "link-button", onClick: props.onSkip },
        "Go to the dashboard") })),
  ] }));
}
