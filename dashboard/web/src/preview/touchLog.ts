// What the phone really sends, for a fault no desktop browser shows: the last events of a touch, each with its
// time and whether an explanation was up. Switched on in the preview's bar, copied by hand.
const NAMES = ["touchstart", "touchmove", "touchend", "touchcancel", "pointerdown", "pointerup", "pointercancel",
  "contextmenu", "selectstart", "selectionchange", "mousedown", "click", "focusin"];
const KEPT = 12;

let stop: (() => void) | null = null;

export function toggleTouchLog(): void {
  if (stop !== null) {
    stop();
    return;
  }
  const lines: { name: string; times: number; ms: number; up: boolean; stopped: boolean; letters?: number }[] = [];
  let first = 0;
  const panel = document.createElement("div");
  panel.className = "touch-log";
  const text = document.createElement("pre");
  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "button";
  copy.textContent = "Copy";
  panel.append(text, copy);
  document.body.append(panel);
  const draw = (): void => {
    text.textContent = lines.map((line) => `${line.name}${line.times > 1 ? ` x${line.times}` : ""}  ${line.ms}ms  `
      + `tooltip ${line.up ? "open" : "closed"}${line.stopped ? "  stopped" : ""}`
      + (line.letters === undefined ? "" : `  ${line.letters} selected`)).join("\n") || "Touch something.";
  };
  copy.addEventListener("click", () => {
    navigator.clipboard.writeText(`${navigator.userAgent}\n${text.textContent ?? ""}`)
      .then(() => { copy.textContent = "Copied"; }, (error: unknown) => { copy.textContent = `Not copied: ${String(error)}`; });
  });
  const seen = (event: Event): void => {
    if (event.target instanceof Node && panel.contains(event.target)) return;
    const now = Math.round(performance.now());
    // a new touch after a pause starts the count again
    if (lines.length === 0 || now - first - lines[lines.length - 1]!.ms > 2000) first = now;
    const last = lines[lines.length - 1];
    if (last?.name === event.type) last.times += 1;
    else lines.push({ name: event.type, times: 1, ms: now - first, up: false, stopped: false });
    if (lines.length > KEPT) lines.shift();
    // after the page has answered it
    setTimeout(() => {
      const line = lines[lines.length - 1];
      if (line !== undefined) {
        line.up = document.querySelector("[data-tooltip-open]") !== null;
        // whether the page kept the browser from acting on it
        line.stopped ||= event.defaultPrevented;
        if (line.name === "selectionchange") line.letters = String(getSelection()).length;
      }
      copy.textContent = "Copy";
      draw();
    });
  };
  // "selectionchange" comes to the document alone
  for (const name of NAMES) document.addEventListener(name, seen, { capture: true, passive: true });
  draw();
  stop = () => {
    for (const name of NAMES) document.removeEventListener(name, seen, { capture: true });
    panel.remove();
    stop = null;
  };
}
