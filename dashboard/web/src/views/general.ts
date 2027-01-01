// Settings, Config (16_pages.md "Config"): a search, what you changed, then the groups' names, each opening
// in place (D-540). No cards: headings, space, colour and lines order the page (D-577). Only settings that have an effect with what is chosen are on the page (D-538,
// visibility.ts). Each explains itself and goes back to its default (D-075), says why a value is not
// recommended (D-479), and a saved change or reset can be taken back.
import { h, type ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { SwitchHeading } from "../components/switchHeading.ts";
import { join, plain, type Text } from "../glossary.ts";
import { note } from "./explain.ts";
import type { LinkProps } from "./projects.ts";
import { LOG_NAMES, SETTING_TEXTS, type Meta } from "./generalTexts.ts";
import { AUTO, changedByYou, differs, ELSEWHERE, fixed, GONE, grouped, groupOf, onPage, resettable, toReset,
  unadvised, valuesOf, type Group, type Held, type Place, type Setting, type Value } from "./generalModel.ts";
import { unmet } from "./visibility.ts";

export interface GeneralData extends Held {
  /** Whether the reader may change anything (only the owner). */
  readonly mayEdit: boolean;
}

export interface GeneralActions {
  set(key: string, value: Value): void;
  reset(keys: readonly string[], at: Place): void;
  undo(): void;
  dismiss(): void;
}

export interface GeneralProps {
  readonly data: GeneralData;
  readonly actions: GeneralActions;
  /** The Hours page. */
  readonly hours: LinkProps;
}

export function textsOf(key: string): Meta {
  const meta = SETTING_TEXTS[key];
  if (meta === undefined) throw new Error(`no plain name for the setting ${key}`);
  return meta;
}

/** The page's words for a setting. One the registry got after this page was written shows with the server's line,
 * until it has a text (test_dashboard_page_settings.py fails until then). */
export const metaOf = (setting: Setting): Meta => SETTING_TEXTS[setting.key]
  ?? { name: setting.key.replaceAll("_", " "), about: setting.doc ?? "No explanation for this setting yet." };

const DAY_WORDS: Readonly<Record<string, string>> = {
  mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun",
};

function hoursText(value: Value): string {
  const days = Object.entries((value ?? {}) as Record<string, { start: string; n: number } | null>);
  const one = (window: { start: string; n: number } | null): string => window === null ? "off"
    : `${window.start} for ${window.n * 5} h`;
  const words = new Set(days.map(([, window]) => one(window)));
  if (words.size === 1) return words.has("off") ? "Every day off" : `Every day from ${[...words][0]}`;
  const off = days.filter(([, window]) => window === null).map(([day]) => DAY_WORDS[day] ?? day);
  return off.length === 0 ? "Different by day" : `Different by day, off on ${off.join(", ")}`;
}

/** A value in words, as the page shows it. */
export function shown(setting: Setting, value: Value = setting.value): string {
  const meta = metaOf(setting);
  const unit = meta.unit === undefined ? "" : meta.unit === "%" || meta.unit === "×" ? meta.unit : ` ${meta.unit}`;
  if (setting.key === "automation_paused") return value === true ? "Paused" : "On";
  if (value === null || value === "") return "none";
  switch (setting.type) {
    case "bool": case "boolean": return value === true ? "On" : "Off";
    case "secret": return value === true ? "Set" : "Not set";
    case "enum": return meta.labels?.[String(value)] ?? String(value);
    case "window_days": return hoursText(value);
    case "auto|number": return value === AUTO ? "Automatic" : `${String(value)}${unit}`;
    case "number": return `${String(value)}${unit}`;
    case "address_ranges": return (value as string[]).join(", ") || "none";
    case "group_map": return (value as { group: string; grant: string }[])
      .map((item) => `${item.group}: ${item.grant}`).join(", ") || "none";
    case "component_days": return Object.entries(value as Record<string, number>)
      .map(([log, days]) => `${LOG_NAMES[log] ?? log} ${days} days`).join(", ") || "none";
    case "login_rate": {
      const rate = value as Record<string, number>;
      return `${rate["account_failures"]} per account, ${rate["ip_failures"]} per address, in ${rate["window_min"]} min`;
    }
    case "periods": return (value as { reason: string }[]).map((period) => period.reason).join(", ") || "none";
    default: return typeof value === "object" ? JSON.stringify(value) : String(value);
  }
}

function Press(props: { readonly label: ComponentChildren; readonly tip: Text; readonly on?: boolean;
  readonly name?: string; readonly className?: string; readonly disabled?: boolean; readonly onClick: () => void }) {
  const button = h("button", {
    type: "button",
    className: props.className ?? "chip flow",
    disabled: props.disabled === true,
    ...(props.on === undefined ? {} : { "aria-pressed": props.on ? "true" : "false" }),
    ...(props.name === undefined ? {} : { "aria-label": props.name }),
    onClick: props.onClick,
  }, props.label);
  return props.tip === "" ? button : h(Tooltip, { text: props.tip, control: true, children: button });
}

/** Keeps a number to the decimals its step has, so that 1.1 + 0.1 is 1.2. */
const tidy = (value: number): number => Math.round(value * 100) / 100;

function Stepper(props: { readonly name: string; readonly value: number; readonly min: number; readonly max: number;
  readonly step: number; readonly unit: string | undefined; readonly onSet: (value: number) => void }) {
  const { value, min, max, step } = props;
  const to = (next: number): number => tidy(Math.min(max, Math.max(min, next)));
  return h("span", { className: "gs-step" }, [
    h(Press, { label: "−", className: "button button--quiet gs-by", name: `Less: ${props.name}`,
      disabled: value <= min, tip: `Lowers it by ${step}, down to ${min} at the least.`,
      onClick: () => props.onSet(to(value - step)) }),
    h(Tooltip, { text: `Type a number from ${min} to ${max}. It is saved when you leave the field.`, control: true,
      children: h("input", { type: "text", inputMode: "decimal", className: "gs-number", "aria-label": props.name,
        value: String(value), size: Math.max(3, String(value).length),
        onChange: (event: Event) => {
          const input = event.target as HTMLInputElement;
          const typed = input.value.trim().replace(",", ".");
          input.value = String(value);
          props.onSet(typed === "" ? Number.NaN : Number(typed));
        } }) }),
    props.unit === undefined ? null : h("span", { className: "gs-unit" }, props.unit),
    h(Press, { label: "+", className: "button button--quiet gs-by", name: `More: ${props.name}`,
      disabled: value >= max, tip: `Raises it by ${step}, up to ${max} at the most.`,
      onClick: () => props.onSet(to(value + step)) }),
  ]);
}

function TextBox(props: { readonly name: string; readonly value: string; readonly type?: string;
  readonly tip: string; readonly onSet: (value: string) => void }) {
  return h(Tooltip, { text: props.tip, control: true, children: h("input", { type: props.type ?? "text",
    className: "gs-text", "aria-label": props.name, value: props.value, placeholder: "none",
    onChange: (event: Event) => props.onSet((event.target as HTMLInputElement).value.trim()) }) });
}

const RATE_PARTS = [["account_failures", "per account"], ["ip_failures", "per address"], ["window_min", "minutes"]] as const;

/** The control for one value, by its type; on or off has none, its row's heading is the button. */
function Control(props: { readonly setting: Setting; readonly actions: GeneralActions }) {
  const { setting, actions } = props;
  const meta = metaOf(setting);
  const set = (value: Value): void => actions.set(setting.key, value);
  const min = setting.min ?? 0;
  const max = setting.max ?? 1_000_000;
  const step = meta.step ?? 1;
  const choices = (values: readonly string[]) => h("div", { className: "chips", role: "group", "data-one": true,
    "aria-label": meta.name }, values.map((choice) => {
    const label = meta.labels?.[choice] ?? choice;
    return h(Press, { key: choice, label, on: setting.value === choice, tip: "",
      onClick: () => set(choice) });
  }));
  switch (setting.type) {
    case "enum": return choices(setting.choices ?? []);
    case "number":
      return h(Stepper, { name: meta.name, value: Number(setting.value), min, max, step, unit: meta.unit,
        onSet: set });
    case "auto|number": {
      const own = setting.value !== AUTO;
      return h("div", { className: "gs-auto" }, [
        h("div", { className: "chips", role: "group", "data-one": true, "aria-label": meta.name }, [
          h(Press, { label: "Automatic", on: !own, tip: "AFClaude works the number out itself, from what it measures.",
            onClick: () => set(AUTO) }),
          h(Press, { label: "My number", on: own, tip: "You give the number, and it stays as you set it.",
            onClick: () => { if (!own) set(setting.key === "reserve_threshold" ? 85 : Math.max(min, 10)); } }),
        ]),
        own ? h(Stepper, { name: meta.name, value: Number(setting.value), min, max, step, unit: meta.unit,
          onSet: set }) : null,
      ]);
    }
    case "login_rate": {
      const rate = setting.value as Record<string, number>;
      return h("div", { className: "gs-rows" }, RATE_PARTS.map(([part, words]) => h("div", { key: part,
        className: "gs-line" }, h(Stepper, { name: `${meta.name} ${words}`, value: rate[part] ?? 0, min: 1,
        max: 1000, step: 1, unit: words, onSet: (value) => set({ ...rate, [part]: value }) }))));
    }
    case "component_days": {
      const logs = setting.value as Record<string, number>;
      const free = Object.keys(LOG_NAMES).filter((log) => !(log in logs));
      return h("div", { className: "gs-rows" }, [
        ...Object.entries(logs).map(([log, days]) => h("div", { key: log, className: "gs-line" }, [
          h("span", { className: "gs-log" }, LOG_NAMES[log] ?? log),
          h(Stepper, { name: LOG_NAMES[log] ?? log, value: days, min: 1, max: 3650, step: 1, unit: "days",
            onSet: (value) => set({ ...logs, [log]: value }) }),
          h(Press, { label: "Remove", className: "link-button", name: `Remove ${LOG_NAMES[log] ?? log}`,
            tip: "This log is then kept as long as the others.", onClick: () => {
              const { [log]: _, ...rest } = logs;
              set(rest);
            } }),
        ])),
        free.length === 0 ? null : h(Tooltip, { text: "Gives one more log a time of its own.", control: true,
          children: h("select", { className: "gs-text", "aria-label": "Add a log", value: "",
            onChange: (event: Event) => {
              const log = (event.target as HTMLSelectElement).value;
              if (log !== "") set({ ...logs, [log]: 14 });
            } }, [h("option", { key: "", value: "" }, "Add a log…"),
            ...free.map((log) => h("option", { key: log, value: log }, LOG_NAMES[log]))]) }),
      ]);
    }
    case "address_ranges":
      return h(TextBox, { name: meta.name, value: (setting.value as string[]).join(", "),
        tip: "Addresses or ranges, separated by commas. Empty: no server in front is trusted.",
        onSet: (text) => set(text.split(",").map((part) => part.trim()).filter((part) => part !== "")) });
    case "text":
      return h(TextBox, { name: meta.name, value: String(setting.value),
        ...(setting.key === "backup_time" ? { type: "time" } : {}),
        tip: "Saved when you leave the field.",
        onSet: set });
    default: throw new Error(`no control for the setting ${setting.key} of type ${setting.type}`);
  }
}

interface Shared {
  readonly data: GeneralData;
  readonly actions: GeneralActions;
  readonly hours: LinkProps;
}

/** What became of the last change made at `at`; its line has its room already. */
function Status(props: { readonly at: Place; readonly data: GeneralData; readonly actions: GeneralActions }) {
  const { at, data, actions } = props;
  if (data.problem?.at === at) {
    return h("span", { className: "gs-problem", role: "alert", "data-part": "" }, [
      h("span", {}, data.problem.text),
      h(Press, { label: "Dismiss", className: "link-button", tip: "Puts this notice away.", onClick: actions.dismiss }),
    ]);
  }
  if (data.done?.at !== at) return null;
  return h("span", { className: "gs-done", role: "status", "data-part": "" }, [
    note("span", "Your change is in force now.", {}, data.done.what),
    h(Press, { label: "Undo", className: "link-button", tip: "Takes it back: everything is as before.",
      onClick: actions.undo }),
  ]);
}

function Current(props: Shared & { readonly setting: Setting }) {
  const { setting, data, actions } = props;
  if (!data.mayEdit || fixed(setting)) {
    return h("div", { className: "gs-fixed" }, note("span",
      fixed(setting) ? "It is not changed here." : "Only the owner can change it.",
      {}, shown(setting)));
  }
  return h(Control, { setting, actions });
}

const hasDefault = (setting: Setting): boolean => setting.default !== null && setting.default !== "unset";

function Row(props: Shared & { readonly setting: Setting }) {
  const { setting, data, actions } = props;
  const meta = metaOf(setting);
  const changed = differs(setting) && !fixed(setting);
  const why = fixed(setting) ? [] : unadvised(setting.key, data.settings);
  const standard = hasDefault(setting) ? ` Default: ${shown(setting, setting.default)}.` : "";
  const onoff = data.mayEdit && !fixed(setting) && setting.type === "bool";
  return h("li", { className: ["gs-row", changed ? "gs-row--changed" : "", why.length > 0 ? "gs-row--bad" : ""]
    .filter((name) => name !== "").join(" "), "data-setting": setting.key }, [
    ...(onoff ? [h(SwitchHeading, { as: "h3", className: "gs-name", name: meta.name, on: setting.value === true,
      tip: join([meta.about, standard.trim()]), onSet: (on) => actions.set(setting.key, on) })] : [
      note("h3", join([meta.about, `Now: ${shown(setting)}.${standard}`]), { className: "gs-name" }, meta.name),
      h(Current, { ...props }),
    ]),
    ...why.map((reason) => note("p", "Why this value is not recommended. It is saved all the same.",
      { key: reason, className: "gs-warn", role: "status" }, `Not advised: ${reason}`)),
    // its room is there before a change: nothing moves when "Saved" and "Undo" arrive
    fixed(setting) ? null : h("div", { className: "gs-foot" }, [
      // a refusal takes the way back's place in the line, so that nothing below moves
      data.problem?.at !== setting.key && data.mayEdit && resettable(setting) && changed
        ? h(Press, { key: "back", label: `Back to ${shown(setting, setting.default)}`, className: "link-button",
          name: `Back to default: ${meta.name}`, tip: "Sets it back to the default. You can undo that.",
          onClick: () => actions.reset([setting.key], setting.key) }) : null,
      h(Status, { at: setting.key, data, actions }),
    ]),
  ]);
}

/** Back to the defaults for several (D-075): first what would change, then it is done, and can be undone. */
function Reset(props: { readonly at: Place; readonly label: string; readonly settings: readonly Setting[];
  readonly data: GeneralData; readonly actions: GeneralActions }) {
  const [asked, setAsked] = useState(false);
  const changed = toReset(props.settings);
  if (!props.data.mayEdit) return null;
  return h("div", { className: "gs-reset" }, [
    asked && changed.length > 0 ? h("div", { key: "confirm", className: "gs-confirm", "data-part": "", role: "group",
      "aria-label": "Confirm the reset" }, [
      note("p", "What the reset changes. It can be undone.", { className: "gs-warn" },
        `This sets ${changed.length} setting${changed.length === 1 ? "" : "s"} back to the default:`),
      h("ul", { className: "gs-changes" }, changed.map((setting) => h("li", { key: setting.key }, note("span",
        metaOf(setting).about, {}, `${metaOf(setting).name}: now ${shown(setting)}, default ${
          shown(setting, setting.default)}`)))),
      h("div", { className: "actions" }, [
        h(Press, { label: "Reset", className: "button", tip: "Sets all of these back. You can undo it.",
          onClick: () => {
            setAsked(false);
            props.actions.reset(changed.map((setting) => setting.key), props.at);
          } }),
        h(Press, { label: "Cancel", className: "button button--quiet", tip: "Changes nothing.",
          onClick: () => setAsked(false) }),
      ]),
    ]) : h("div", { className: "gs-foot" }, [
      changed.length === 0 ? null : h(Press, { label: props.label, className: "link-button",
        tip: "Shows what would change, before anything does.", onClick: () => setAsked(true) }),
      h(Status, { at: props.at, data: props.data, actions: props.actions }),
    ]),
  ]);
}

const rows = (props: Shared, settings: readonly Setting[], label: string) =>
  h("ul", { className: "gs-list", "aria-label": label },
    settings.map((setting) => h(Row, { key: setting.key, ...props, setting })));

/** What differs from the default, of these. */
const changedOf = (settings: readonly Setting[]): readonly Setting[] =>
  settings.filter((setting) => !fixed(setting) && differs(setting));

/** A group: its name, filled while it is open (D-544), a filled square per changed setting, and what is not
 * advised. The name is the only thing pressed; nothing is boxed (D-577). */
function Door(props: { readonly group: Group; readonly all: readonly Setting[]; readonly open: boolean;
  readonly onPress: () => void }) {
  const { group, open } = props;
  const changed = changedOf(group.settings).length;
  const bad = group.settings.filter((setting) => !fixed(setting)
    && unadvised(setting.key, props.all).length > 0).length;
  const state = changed === 0 ? "Everything as AFClaude comes with it." : `${changed} changed.`;
  const tip = join([group.about, state]);
  return note("div", tip, { className: "gs-group" }, [
    h(Tooltip, { key: "name", text: tip, control: true, children: h("button", { type: "button",
      className: "gs-door flow", "aria-label": group.name, "aria-expanded": open ? "true" : "false",
      onClick: props.onPress }, group.name) }),
    h("span", { key: "marks", className: "gs-marks" }, [
      h("span", { key: "squares", className: "gs-squares", role: "img", "aria-label": `${changed} changed` },
        Array.from({ length: changed }, (_, at) => h("i", { key: at }))),
      bad === 0 ? null : h("span", { key: "bad", className: "gs-bad" }, `${bad} not advised`),
    ]),
  ]);
}

/** Where a setting that is not here is set, or why it has no effect now, and the way there. */
function Away(props: Shared & { readonly setting: Setting; readonly onShow: (key: string) => void }) {
  const { setting, data } = props;
  const meta = metaOf(setting);
  const need = unmet(setting.key, valuesOf(data.settings));
  const to = need === null ? setting.key : need.to;
  const place = ELSEWHERE[to];
  const onHours = place === "hours" ? h(Tooltip, { text: "Opens the page it is set on.", control: true,
    children: h("a", { className: "gs-link", ...props.hours }, "Open Hours") }) : null;
  return h("li", { className: "gs-row gs-row--away", "data-setting": setting.key }, [
    note("h3", meta.about, { className: "gs-name" }, meta.name),
    need !== null ? h("p", { className: "gs-why" }, need.why)
      : h("p", { className: "gs-why" }, place === "hours" ? `Set on Hours. Now: ${shown(setting)}.`
        : `Switched at the top of the screen. Now: ${shown(setting)}.`),
    onHours ?? (need === null || place === "pause" ? null
      : h(Press, { label: `Go to ${metaOf(data.settings.find((one) => one.key === to)!).name}`, className: "chip flow", tip: "Shows it, to choose there.",
        onClick: () => props.onShow(to) })),
  ]);
}

/** The settings whose name, explanation or group holds every word typed. */
export function found(settings: readonly Setting[], query: string): readonly Setting[] {
  const words = query.toLowerCase().split(/\s+/).filter((word) => word !== "");
  if (words.length === 0) return [];
  return settings.filter((setting) => {
    if (GONE.has(setting.key)) return false;
    const meta = metaOf(setting);
    const group = grouped([setting])[0]!.name;
    const text = `${meta.name} ${plain(meta.about)} ${group}`.toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

export function GeneralSettings(props: GeneralProps) {
  const { data, actions } = props;
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [goTo, setGoTo] = useState<string | null>(null);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (goTo === null) return;
    const row = root.current?.querySelector?.(`.gs-panel [data-setting="${goTo}"]`);
    row?.scrollIntoView?.({ block: "center" });
    setGoTo(null);
  }, [goTo]);
  const here = onPage(data.settings);
  const hits = found(data.settings, query);
  const show = (key: string): void => {
    const setting = data.settings.find((one) => one.key === key)!;
    setQuery("");
    setOpen(groupOf(setting));
    setGoTo(key);
  };
  // one just set back stays until the next change, so that its "Undo" has its place
  const changed = here.filter((setting) => !fixed(setting) && (changedByYou(setting) || data.done?.at === setting.key));
  return h("div", { className: "general", ref: root }, [
    data.mayEdit ? null : note("p", "These settings steer AFClaude for everyone, so only the owner changes them.",
      { key: "read", className: "gs-warn", role: "status" }, "You can read these. Only the owner can change them."),
    h(Tooltip, { key: "search", control: true, className: "gs-search",
      text: "Finds any setting by a word of its name or of what it is for, also one that is not shown now.",
      children: h("input", { type: "search", "aria-label": "Search the settings", placeholder: "Search settings",
        value: query, autocomplete: "off",
        onInput: (event: Event) => setQuery((event.target as HTMLInputElement).value) }) }),
    query.trim() !== "" ? h("section", { key: "found", "aria-label": "Found" }, hits.length === 0
      ? h("p", { className: "empty" }, "No setting has these words.")
      : h("ul", { className: "gs-list" }, hits.map((setting) => here.includes(setting)
        ? h(Row, { key: setting.key, ...props, setting })
        : h(Away, { key: setting.key, ...props, setting, onShow: show }))))
      : [
        changed.length === 0 && data.done?.at !== "all" ? null : h("section", { key: "changed" }, [
          h("div", { key: "head", className: "gs-head" }, [
            h("h2", null, "Changed by you"),
            h(Reset, { at: "all", label: "All back to default", settings: here, data, actions }),
          ]),
          rows(props, changed, "Changed by you"),
        ]),
        h("div", { key: "groups", className: "gs-groups", role: "group", "data-one": true, "aria-label": "Groups" },
          grouped(here).flatMap((group) => [
            h(Door, { key: group.id, group, all: data.settings, open: open === group.id,
              onPress: () => setOpen(open === group.id ? null : group.id) }),
            open !== group.id ? null : h("section", { key: `${group.id} panel`, className: "gs-panel",
              "data-group": group.id, "aria-label": group.name }, [
              rows(props, group.settings, group.name),
              group.settings.some(resettable) ? h(Reset, { at: `group:${group.id}`, label: "Reset this group",
                settings: group.settings, data, actions }) : null,
            ]),
          ])),
      ],
  ]);
}
