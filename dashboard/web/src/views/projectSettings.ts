// Settings of the projects themselves: for now each one's colour (D-457), picked in the colour picker.
import { h } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { colorName } from "../projectColor.ts";
import { ColorPicker } from "./paletteList.ts";
import { Heading, PROJECT_MORE, themed } from "./parts.ts";
import type { Project } from "./types.ts";

export function ProjectSettings(props: { readonly projects: readonly Project[];
  readonly onColor: (projectId: string, color: string) => void }) {
  const [open, setOpen] = useState<string | null>(null);
  return h("section", { className: "project-settings" }, [
    h(Heading, {
      text: "Projects",
      tip: "What can be set for each project.",
      verbose: "Each project has its own colour, so you recognise it everywhere on the dashboard.",
    }),
    props.projects.length === 0 ? h("p", { className: "empty" }, "No projects yet.") : null,
    ...props.projects.map((project) => h("article", { key: project.id, ...themed("project-setting", project) }, [
      h("h3", null, project.name),
      h("div", { className: "colour-row" }, [
        h(Tooltip, {
          short: `The colour of ${project.name}: ${colorName(project.color)}.`,
          verbose: `${colorName(project.color)}, ${project.color}. ${PROJECT_MORE}`,
          children: [
            h("span", { className: "colour-label" }, "Colour"),
            h("span", { className: "swatch", "aria-hidden": "true" }),
            h("span", null, colorName(project.color)),
          ],
        }),
        h("span", { className: "spacer" }),
        h(Tooltip, {
          short: open === project.id ? "Close the colours." : "Pick another colour.",
          verbose: "A new project gets a colour by itself. Here you can give it another one.",
          control: true,
          children: h("button", {
            type: "button",
            className: "link-button",
            "aria-expanded": open === project.id ? "true" : "false",
            "aria-label": `${open === project.id ? "Close" : "Change"} the colour of ${project.name}`,
            onClick: () => setOpen(open === project.id ? null : project.id),
          }, open === project.id ? "Close" : "Change"),
        }),
      ]),
      open === project.id
        ? h(ColorPicker, {
          value: project.color,
          others: props.projects.filter((other) => other !== project)
            .map((other) => ({ name: other.name, color: other.color })),
          onChange: (color) => props.onColor(project.id, color),
        })
        : null,
    ])),
  ]);
}
