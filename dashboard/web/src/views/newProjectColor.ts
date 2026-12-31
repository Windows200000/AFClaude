// A new project's colour (D-496, D-554, D-557), with the Personalisation tab's own picker and list: first the one for everyone, by the shared colours and the checks set for
// everyone, then, for a reader with own colours, the same project again against theirs and their own checks.
// Whoever may not set the shared ones, or did not make the project, gets only the second step, whoever has no
// own colours only the first. The second starts with the colour furthest from all of one's own.
// Closing halfway leaves nothing open: the shared colour chosen so far stays, and without one of their own the
// reader sees that.
import { h } from "preact";
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";
import { hexToRgb, judge, suggest, type CheckId } from "../colorMath.ts";
import { ColorPicker, shortReasons, useMode } from "../colorPicker.ts";
import { Dialog } from "../components/dialog.ts";
import { Tooltip } from "../components/tooltip.ts";
import { checksSeen, mayEditShared, projectsSeen, rolesSeen, statusColors, type Colors } from "../palette.ts";
import { colorName, projectVars } from "../projectColor.ts";
import { ColourList, comparedWith, meaningEntries, projectEntry } from "./colourList.ts";
import { note } from "./explain.ts";
import type { Project, Role } from "./types.ts";

/** A reader with own colours chooses one for every project that is new to them, whoever made it (D-557):
 * the first they have not been asked about. `known`: those asked about, or there before. */
export const unasked = <P extends { readonly id: string }>(colors: Colors, projects: readonly P[],
    known: ReadonlySet<string>): P | undefined =>
  colors.onlyMe ? projects.find((project) => !known.has(project.id)) : undefined;

/** A popup that nobody asked for must not land on what is being typed, nor on another popup. */
export function busy(doc: Document | undefined): boolean {
  if (doc === undefined) return false;
  const at = doc.activeElement as (HTMLElement & { readonly type?: string }) | null | undefined;
  const typing = at !== null && at !== undefined && (at.localName === "textarea"
    || (at.localName === "input" && !["button", "checkbox", "radio", "range", "submit"].includes(at.type ?? ""))
    || at.isContentEditable === true);
  return typing || (doc.querySelector?.("dialog[open]") ?? null) !== null;
}

/** How long nothing must be in the way before such a popup opens. */
export const CALM_MS = 900;

/** `waiting`, once a calm moment has come for it; until then null. */
export function useCalmMoment(waiting: string | null): string | null {
  const [calm, setCalm] = useState<string | null>(null);
  useEffect(() => {
    if (waiting === null) return undefined;
    const timer = setInterval(() => {
      if (busy(globalThis.document)) return;
      clearInterval(timer);
      setCalm(waiting);
    }, CALM_MS);
    return () => clearInterval(timer);
  }, [waiting]);
  return calm === waiting ? calm : null;
}

export function NewProjectColor(props: {
  /** The new project, with the shared colour it has so far: the furthest from the others. */
  readonly project: Project;
  /** All projects with their shared colours. */
  readonly projects: readonly Project[];
  readonly colors: Colors;
  readonly role: Role;
  /** Somebody else made the project and chose its colour for everyone: only one's own is asked. */
  readonly mineOnly?: boolean;
  /** The colour for everyone. */
  readonly onShared: (color: string) => void;
  /** The checks of one set: the reader's `own`, or everyone's. */
  readonly onChecks: (checks: CheckId[], own: boolean) => void;
  /** Over: the reader's own colour, or undefined where theirs is the one for everyone. */
  readonly onDone: (own: string | undefined) => void;
}) {
  const { project, colors, onDone } = props;
  const shared = project.color;
  const forAll = mayEditShared(props.role) && props.mineOnly !== true;
  const forMe = colors.onlyMe;
  const two = forAll && forMe;
  const others = props.projects.filter((other) => other.id !== project.id);
  const named = (list: readonly Project[]) => list.map((other) => ({ name: other.name, color: other.color }));
  const mine = { others: named(projectsSeen({ ...colors, onlyMe: true }, others)),
    status: statusColors(rolesSeen({ ...colors, onlyMe: true })), checks: checksSeen({ ...colors, onlyMe: true }) };

  /** What the second step starts with: the colour furthest from all of the reader's, by their checks (D-557). */
  const preselect = () => {
    const suggested = suggest(mine.others, mine.checks, mine.status);
    const clashes = judge(mine.others, mine.checks, mine.status).assess(hexToRgb(suggested)).reasons;
    return { clashes, color: suggested };
  };

  const [step, setStep] = useState<"everyone" | "me">(forAll ? "everyone" : "me");
  const [draft, setDraft] = useState(shared);
  const [chosen, setChosen] = useState(!forAll);
  // once: the furthest from the others is a search through the colours
  const [own, setOwn] = useState(() => (forAll ? null : preselect()));
  const [hidden, setHidden] = useState<readonly string[]>([]);
  const mode = useMode();
  const body = useRef<HTMLDivElement>(null);
  const here = useRef(step);
  useLayoutEffect(() => {
    if (here.current === step) return;
    here.current = step;
    const dialog = (body.current as { closest?: (all: string) => { scrollTop: number } | null } | null)
      ?.closest?.("dialog");
    if (dialog) dialog.scrollTop = 0;
  }, [step]);

  const next = (): void => {
    props.onShared(draft);
    setChosen(true);
    if (own === null) setOwn(preselect());
    setStep("me");
  };
  const everyone = step === "everyone";
  const color = everyone ? draft : own!.color;
  const settled = chosen && draft === shared;
  const listed = (everyone ? others : projectsSeen({ ...colors, onlyMe: true }, others)).map(projectEntry);
  /** A drag colours the popup and its swatch at once; the rest follows when the finger lifts. */
  const preview = (picked: string): void => {
    const box = body.current;
    for (const element of [box, box?.querySelector?.(`[data-swatch="${step}"]`)]) {
      const style = (element as unknown as ElementCSSInlineStyle | null | undefined)?.style;
      for (const [name, value] of Object.entries(projectVars(picked))) style?.setProperty(name, value);
    }
  };

  const swatch = (who: "everyone" | "me", value: string | null, filled: boolean, state: string, tip: string) =>
    h(Tooltip, { text: tip, children: h("span", {
      className: `themed flow cp-swatch${value === null ? " cp-swatch--empty" : ""}`,
      "data-swatch": who, "data-spot": who, "data-on": filled ? "true" : "false",
      // not aria-current: the flow reads that as filled
      "data-current": step === who ? "true" : undefined,
      ...(value === null ? {} : { style: projectVars(value), "data-color": value }),
    }, [who === "everyone" ? "Everyone" : "Only you", h("small", null, state)]) });
  const everyoneSwatch = swatch("everyone", everyone ? draft : shared, everyone ? settled : true,
    everyone && !settled ? "choosing" : colorName(shared), "The colour all others see for it.");
  const mySwatch = !forMe ? null : swatch("me", everyone ? null : own!.color, false,
    everyone ? "next" : "choosing", "Your own colour for it, seen by you alone.");

  const button = (text: string, tip: string, press: () => void, quiet = false, className = "") =>
    h(Tooltip, { key: text, control: true, text: tip, className, children: h("button", { type: "button",
      className: quiet ? "button button--quiet" : "button", onClick: press }, text) });

  const title = everyone ? "For everyone" : "Only for you";
  const says = everyone ? "Everyone will see this colour. It is checked with the checks for everyone."
    : forAll ? "The same project, now among your own colours, with your own checks. Only you see this one."
      : "The colour for everyone was chosen already. Now yours, with your own checks: only you see it.";
  const start = everyone || own === null ? null
    : own.clashes.length === 0 ? "Preselected: the colour furthest from all of yours. Change it to one you will know it by."
      : `Preselected: the colour furthest from yours. It still clashes: ${shortReasons(own.clashes)}.`;
  const closing = everyone
    ? `Closing now keeps the ${colorName(shared)} for everyone${forMe ? ", and you see it too" : ""}.`
    : `Closing now keeps the colour for everyone, ${colorName(shared)}, for you too.`;

  return h(Dialog, { wide: true, title: `New project: ${project.name}`, onClose: () => onDone(undefined),
    children: h("div", { ref: body, className: "themed cp-new", style: projectVars(color) }, [
      note("div", "So you know for whom you are choosing.", { className: "cp-step", "aria-live": "polite" }, [
        h("h3", null, two ? h("span", { className: "cp-step-count" }, `${everyone ? 1 : 2} of 2`) : null, title),
        h("p", null, says)]),
      h("div", { className: "cp-swatches" }, everyoneSwatch, mySwatch),
      start === null ? null : note("p", "So you can tell whether to look closer.", { className: "cp-new-start" }, start),
      h(ColorPicker, { key: step, value: color,
        ...comparedWith(listed, everyone ? statusColors(colors.shared) : mine.status, hidden, null),
        checks: everyone ? colors.checks : mine.checks,
        onChecksChange: (checks) => props.onChecks(checks, !everyone),
        checksTitle: everyone ? "Checks for everyone" : "Your own checks",
        checksTip: everyone ? "Switching one changes it for everyone." : "Switching one changes nothing for others.",
        onPreview: preview,
        onChange: (picked) => (everyone ? setDraft(picked) : setOwn({ ...own!, color: picked })) }),
      h(ColourList, { projects: listed, own: !everyone, use: "compare", hidden, onHidden: setHidden,
        mode, meaningsIn: (look) => meaningEntries(everyone ? colors.shared
          : rolesSeen({ ...colors, onlyMe: true }), look) }),
      h("div", { className: "cp-new-buttons" },
        note("p", "So nothing is left open if you stop here.", { className: "cp-new-closing" }, closing),
        button("Close", "Stops here. The colours can be changed in the settings any time.", () => onDone(undefined),
          true, "cp-new-close"),
        two && !everyone ? button("Back", "Returns to the colour for everyone.", () => setStep("everyone"), true)
          : null,
        everyone && two ? button("Next: yours", "Sets the colour for everyone, then asks for your own.", next)
          : everyone ? button("Use for everyone", "Sets this colour for all who see it.", () => {
            props.onShared(draft);
            onDone(undefined);
          }) : button("Use for me", "Sets what you see; others keep theirs.",
            () => onDone(color === shared ? undefined : color))),
    ]) });
}
