// Tapping a project: its colour is carried from the row into the head of its page (D-457, D-459). A sheet of
// paint without any text moves, so nothing is stretched; the page is already there and can be used.
import { motionLevel } from "../motion.ts";
import { projectVars } from "../projectColor.ts";

export interface CarryFrom {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

export const CARRY_MS = 420;
const EASE = "cubic-bezier(0.2, 0.8, 0.25, 1)";

export function rectOf(element: Element): CarryFrom | null {
  if (typeof element.getBoundingClientRect !== "function") return null;
  const box = element.getBoundingClientRect();
  return { left: box.left, top: box.top, width: box.width, height: box.height };
}

/** The sheet's outline at each moment: a box whose lower edge hangs behind in a wave, never a circle. */
function outline(from: CarryFrom, to: CarryFrom, share: number, hang: number): string {
  const at = (a: number, b: number): number => Math.round(a + (b - a) * share);
  const left = at(from.left, to.left);
  const top = at(from.top, to.top);
  const right = left + at(from.width, to.width);
  const bottom = top + at(from.height, to.height);
  const third = (right - left) / 3;
  return `path("M${left} ${top}H${right}V${bottom}C${Math.round(right - third)} ${bottom + hang} `
    + `${Math.round(left + third)} ${bottom - hang} ${left} ${bottom}Z")`;
}

/** `head` is looked for once the new page is drawn. */
export function carryColor(from: CarryFrom, color: string, head: () => Element | null): void {
  if (motionLevel() === "off" || typeof requestAnimationFrame !== "function") return;
  requestAnimationFrame(() => {
    const target = head();
    if (target === null) return;
    window.scrollTo(0, 0);
    const to = rectOf(target);
    if (to === null) return;
    if (motionLevel() === "minimal") {
      target.animate([{ opacity: 0, translate: "0 8px" }, { opacity: 1, translate: "0 0" }],
        { duration: 160, easing: EASE });
      return;
    }
    const sheet = document.createElement("div");
    sheet.className = "pj-carry";
    sheet.setAttribute("aria-hidden", "true");
    sheet.inert = true;
    for (const [name, value] of Object.entries(projectVars(color))) sheet.style.setProperty(name, value);
    document.body.append(sheet);
    // it ends as the line under the name
    const line = { left: to.left, top: to.top + to.height - 4, width: to.width, height: 4 };
    const flight = sheet.animate([
      { clipPath: outline(from, line, 0, 0), opacity: 0.55 },
      { clipPath: outline(from, line, 0.55, 46), opacity: 0.4, offset: 0.45 },
      { clipPath: outline(from, line, 0.92, -14), opacity: 0.6, offset: 0.8 },
      { clipPath: outline(from, line, 1, 0), opacity: 0.9 },
    ], { duration: CARRY_MS, easing: EASE });
    const gone = (): void => sheet.remove();
    flight.finished.then(gone, gone);
  });
}
