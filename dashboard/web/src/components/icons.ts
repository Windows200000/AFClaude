// The few line icons of the navigation, the top bar and warnings, drawn inline (no icon font or package;
// img-src and font-src stay 'self'). Presentation attributes only, no `style`.
import { h } from "preact";

const PATHS = {
  home: "M3 11.5 12 4l9 7.5M5.5 10v10h13V10M10 20v-5h4v5",
  stuck: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18M10 9v6M14 9v6",
  queue: "M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01",
  rules: "M4 4h16v16H4zM8 12l3 3 5-6",
  docs: "M6 3h9l4 4v14H6zM14 3v5h5M9 13h7M9 17h7",
  settings: "M4 7h10M18 7h2M4 17h2M10 17h10M14 5v4h4V5zM6 15v4h4v-4z",
  inbox: "M4 5h16v14H4zM4 13h4l1.5 3h5L16 13h4",
  pause: "M9 6v12M15 6v12",
  play: "M8 5l11 7-11 7z",
  clip: "M20 11l-8.5 8.5a5 5 0 0 1-7-7L13 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L14 7",
  grip: "M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01",
  chevron: "M9 6l6 6-6 6",
  order: "M7 4v16M3.5 7.5 7 4l3.5 3.5M13 7h8M13 12h6M13 17h4",
  chat: "M4 5h16v11H10l-5 4v-4H4z",
  drop: "M12 3c4 5 6 8 6 11a6 6 0 0 1-12 0c0-3 2-6 6-11z",
  warn: "M12 4 2.5 20h19zM12 10v4.5M12 17.5v.01",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon(props: { readonly name: IconName }) {
  return h(
    "svg",
    {
      className: "icon", viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor",
      "stroke-width": "1.7", "stroke-linecap": "round", "stroke-linejoin": "round",
      "aria-hidden": "true",
    },
    h("path", { d: PATHS[props.name] }),
  );
}
