// The few line icons of the navigation and the top bar, drawn inline (no icon font or package;
// img-src and font-src stay 'self'). Presentation attributes only, no `style`.
import { h } from "preact";

const PATHS = {
  home: "M3 11.5 12 4l9 7.5M5.5 10v10h13V10M10 20v-5h4v5",
  stuck: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18M10 9v6M14 9v6",
  queue: "M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01",
  schedule: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  status: "M3 12h4l3-7 4 14 3-7h4",
  sessions: "M3 5h18v14H3zM7 9l3 3-3 3M13 15h4",
  rules: "M4 4h16v16H4zM8 12l3 3 5-6",
  prompts: "M4 5h16v11H11l-5 4v-4H4zM8 9h8M8 12h5",
  docs: "M6 3h9l4 4v14H6zM14 3v5h5M9 13h7M9 17h7",
  settings: "M4 7h10M18 7h2M4 17h2M10 17h10M14 5v4h4V5zM6 15v4h4v-4z",
  account: "M12 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8M4 21c0-4 3.6-6 8-6s8 2 8 6",
  history: "M4 12a8 8 0 1 0 2.5-5.8M4 4v4h4M12 8v4l3 2",
  server: "M4 4h16v7H4zM4 13h16v7H4zM8 7.5h.01M8 16.5h.01",
  more: "M5 12h.01M12 12h.01M19 12h.01",
  inbox: "M4 5h16v14H4zM4 13h4l1.5 3h5L16 13h4",
  pause: "M9 6v12M15 6v12",
  play: "M8 5l11 7-11 7z",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon(props: { readonly name: IconName }) {
  return h(
    "svg",
    {
      className: "icon", viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor",
      "stroke-width": props.name === "more" ? "3" : "1.7", "stroke-linecap": "round", "stroke-linejoin": "round",
      "aria-hidden": "true",
    },
    h("path", { d: PATHS[props.name] }),
  );
}
