// Where a project's chats run (D-455, D-449): on the server AFClaude runs on, or in a space of the project's
// own. Set up per server (which of the two are offered and which new projects get), chosen per project.
// Whoever may write to a chat on the server can reach the server through it, so letting such a person in is
// said first.
import { h } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import { visible } from "./visibility.ts";

export type Place = "server" | "own";
export type Offered = Place | "both";

export interface Places {
  readonly offered: Offered;
  /** What a new project gets; only asked for with both offered. */
  readonly usual: Place;
}

export const PLACES: readonly Place[] = ["server", "own"];
export const PLACE_LABEL: Readonly<Record<Place, string>> = { server: "On this server", own: "In a space of its own" };
export const PLACE_SHORT: Readonly<Record<Place, string>> = {
  server: "Can reach the whole server", own: "Reaches only this project" };
export const PLACE_MEANS: Readonly<Record<Place, string>> = {
  server: "The project's chats run on the server itself. Whoever may write to them can reach everything on the server, other projects too.",
  own: "The project's chats run in a space of their own. They reach this project's files, not the server or the other projects.",
};

/** Whether there is anything to choose (D-538). */
export const hasChoice = (places: Places): boolean => visible("chat_place_default", { chat_places: places.offered });

/** Where a project's chats run: its own choice where there is one, else the only one set up. */
export const placeOf = (places: Places, own: Place | undefined): Place =>
  places.offered === "both" ? own ?? places.usual : places.offered;

/** The two places as two large buttons, the chosen one filled. */
export function PlaceChoice(props: { readonly value: Place; readonly onChoose: (place: Place) => void;
  readonly label?: string }) {
  return h("div", { className: "pj-kinds pj-places", role: "group", "data-one": true,
    "aria-label": props.label ?? "Where its chats run" }, PLACES.map((place) =>
    h(Tooltip, { key: place, text: PLACE_MEANS[place], control: true, className: "pj-kind-wrap",
      children: h("button", { type: "button", className: "pj-kind flow",
        "aria-pressed": props.value === place ? "true" : "false",
        onClick: () => { if (props.value !== place) props.onChoose(place); } }, [
        h("strong", null, PLACE_LABEL[place]), h("span", null, PLACE_SHORT[place]),
      ]) })));
}

/** "Kim", "Kim and Noa", "Kim, Noa and Ren". */
export const listed = (names: readonly string[]): string =>
  names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)!}`;

/** The warning's sentence: who gets a way into the server, and why. */
export const intoServer = (names: readonly string[], why: string): string =>
  `${listed(names)} ${names.length === 1 ? "gets" : "get"} a way into this server. ${why}`;
