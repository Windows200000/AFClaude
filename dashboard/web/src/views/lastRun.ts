// What the last run did, on Home after the usage tiles (16_pages.md, "Home"): one small block per project it
// worked on, holding the number of things done; pressed, it opens those things as short lines. Nothing ran:
// no row.
import { h } from "preact";
import { useId, useState } from "preact/hooks";
import { formatFull } from "../format.ts";
import { kw, say } from "../glossary.ts";
import { note } from "./explain.ts";
import { Heading, themed } from "./parts.ts";
import { Block, Blocks, Chip } from "./shapes.ts";
import { projectOf, type HomeData } from "./types.ts";

export function LastRun(props: { readonly data: HomeData }) {
  const { data } = props;
  const [open, setOpen] = useState<string | null>(null);
  const panel = useId();
  const run = data.lastRun;
  if (run === null || run.projects.length === 0) return null;
  const shown = run.projects.find((item) => item.project === open);
  const project = shown === undefined ? null : projectOf(data, shown.project);
  return h("section", { className: "last-run" }, [
    h(Heading, { text: "Last run",
      tip: `What AFClaude did from ${formatFull(run.from, data.timeZone)} to ${
        formatFull(run.to, data.timeZone)}. Press a project to read it.` }),
    h(Blocks, { kind: "pairs", choice: true }, run.projects.map((item) => {
      const own = projectOf(data, item.project);
      const name = own?.name ?? item.project;
      const done = item.done.length === 1 ? "1 thing done" : `${item.done.length} things done`;
      return h(Block, { key: item.project, project: own, name, num: String(item.done.length),
        tip: say`${name}: ${done} in the last ${kw("run", "run")}${item.stuck === null ? "" : ", and something stopped it"}. Press to ${
          open === item.project ? "close" : "read"} it.`,
        open: open === item.project, look: open === null || open === item.project ? "full" : "unchosen",
        ...(item.stuck === null ? {} : { status: h(Chip, { tone: "warn", children: "Stopped" }) }),
        onOpen: () => setOpen(open === item.project ? null : item.project) });
    })),
    shown === undefined ? null : h("div", { key: shown.project, id: panel, ...themed("lr-done", project),
      role: "region", "aria-label": `Done for ${project?.name ?? shown.project}` }, [
      h("ul", null, shown.done.map((what) => h("li", { key: what }, what))),
      shown.stuck === null ? null : note("p", say`Why the ${kw("run", "run")} could not finish all of it.`, { className: "lr-stuck" },
        [h("b", null, "Stopped: "), shown.stuck]),
    ]),
  ]);
}
