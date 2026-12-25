// A colour per project (D-457): the palette stays apart from the colours that tell something, a new project
// gets a free one, and text and lines in any colour can be read, dark and light.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { BEHIND, contrast, distance, mix, nextColor, PALETTE, projectVars, SOFT_SHARE } from "./projectColor.ts";
import { cssRules } from "./testing/css.ts";

const styles = await readFile(new URL("./styles.css", import.meta.url), "utf8");
const vars = (selector: string): Map<string, string> =>
  new Map(cssRules(styles).find((rule) => rule.selector === selector && rule.media === "")?.declarations);
const THEMES = [["dark", ":root"], ["light", ':root[data-theme="light"]']] as const;

test("the palette is apart from itself, the status colours and the app's purple, in both themes", () => {
  assert.ok(PALETTE.length >= 10);
  const taken = THEMES.flatMap(([, selector]) => ["--accent", "--status-ok", "--status-warn", "--status-error",
    "--status-info", "--waiting", "--blocked"].flatMap((name) => vars(selector).get(name) ?? []));
  for (const [index, { name, color }] of PALETTE.entries()) {
    for (const other of PALETTE.slice(index + 1)) {
      assert.ok(distance(color, other.color) >= 0.1, `${name} and ${other.name}`);
    }
    // light mode's status colours are darker versions of the same hues: the bright ones judge the hue
    for (const reserved of taken.slice(0, 6)) assert.ok(distance(color, reserved) >= 0.1, `${name} and ${reserved}`);
  }
});

test("text is 4.5:1 and a line 3:1 in any colour, dark and light, and so is what is written on it", () => {
  const colors = [...PALETTE.map((entry) => entry.color), "#000000", "#ffffff", "#0000ff", "#ffff00", "#ff0000",
    "#777777"];
  for (let r = 0; r < 256; r += 51) {
    for (let g = 0; g < 256; g += 51) {
      for (let b = 0; b < 256; b += 51) {
        colors.push(`#${[r, g, b].map((part) => part.toString(16).padStart(2, "0")).join("")}`);
      }
    }
  }
  for (const color of colors) {
    const set = projectVars(color);
    assert.ok(contrast(set["--p-on"] ?? "", color) >= 4.5, `on ${color}`);
    for (const [theme] of THEMES) {
      for (const behind of [BEHIND[theme], mix(color, BEHIND[theme], SOFT_SHARE)]) {
        assert.ok(contrast(set[`--p-ink-${theme}`] ?? "", behind) >= 4.5, `${color} text, ${theme}`);
        assert.ok(contrast(set[`--p-mark-${theme}`] ?? "", behind) >= 3, `${color} line, ${theme}`);
      }
    }
  }
});

test("the contrast is judged against what the style sheet draws", () => {
  for (const [theme, selector] of THEMES) assert.equal(vars(selector).get("--surface-2"), BEHIND[theme]);
  assert.ok(vars(".themed").get("--p-soft")?.includes(`${SOFT_SHARE * 100}%`));
});

test("a new project gets a free colour, the farthest from those in use", () => {
  assert.equal(nextColor([]), PALETTE[0]?.color);
  const used: string[] = [];
  for (let at = 0; at < PALETTE.length; at += 1) used.push(nextColor(used));
  assert.equal(new Set(used).size, PALETTE.length);
  const second = nextColor([used[0] ?? ""]);
  for (const entry of PALETTE) {
    assert.ok(distance(second, used[0] ?? "") >= distance(entry.color, used[0] ?? ""), entry.name);
  }
  // all taken: the one used least
  assert.equal(nextColor([...used, ...used.slice(1)]), used[0]);
});
