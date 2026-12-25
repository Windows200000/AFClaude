// A colour per project (D-457): what the picker's checks judge is what the screen shows, text in a project's
// colour can be read whatever colour was picked, and every colour has a word.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { BACKGROUNDS, DEFAULT_CHECKS, hexToRgb, judge, shown } from "./colorMath.ts";
import { sample } from "./preview/samples.ts";
import { SMALL_CLASH } from "./colorPicker.ts";
import { BEHIND, colorName, contrast, mix, projectVars, SOFT_SHARE } from "./projectColor.ts";
import { cssRules } from "./testing/css.ts";

const styles = await readFile(new URL("./styles.css", import.meta.url), "utf8");
const vars = (selector: string): Map<string, string> =>
  new Map(cssRules(styles).find((rule) => rule.selector === selector && rule.media === "")?.declarations);
const MODES = ["dark", "light"] as const;

test("each look shows the picker's shade, and text in any colour is 4.5:1 on it and beside it", () => {
  const colors = ["#000000", "#ffffff", "#777777"];
  for (let r = 0; r < 256; r += 51) {
    for (let g = 0; g < 256; g += 51) {
      for (let b = 0; b < 256; b += 51) {
        colors.push(`#${[r, g, b].map((part) => part.toString(16).padStart(2, "0")).join("")}`);
      }
    }
  }
  for (const color of colors) {
    const set = projectVars(color);
    for (const mode of MODES) {
      const shade = set[`--p-${mode}`] ?? "";
      const fill = set[`--p-fill-${mode}`] ?? "";
      assert.deepEqual({ fill, line: shade }, shown(color, mode));
      assert.ok(contrast(set[`--p-on-${mode}`] ?? "", fill) >= 4.5, `on ${color}, ${mode}`);
      for (const behind of [BEHIND[mode], mix(shade, BEHIND[mode], SOFT_SHARE), BACKGROUNDS[mode]]) {
        assert.ok(contrast(set[`--p-ink-${mode}`] ?? "", behind) >= 4.5, `${color} text, ${mode}`);
      }
    }
  }
});

test("the contrast is judged against what the style sheet draws", () => {
  assert.equal(vars(":root").get("--surface-2"), BEHIND.dark);
  assert.equal(vars(':root[data-theme="light"]').get("--surface-2"), BEHIND.light);
  assert.ok(vars(".themed").get("--p-soft")?.includes(`${SOFT_SHARE * 100}%`));
});

test("the made-up projects have only small clashes, so the preview starts calm with every check on", () => {
  const { projects } = sample("typical");
  for (const project of projects) {
    const others = projects.filter((other) => other !== project);
    const { score, reasons } = judge(others, DEFAULT_CHECKS).assess(hexToRgb(project.color));
    assert.ok(score < SMALL_CLASH, `${project.name} ${score} ${reasons.join("; ")}`);
    assert.ok(reasons.every((reason) => /without colour vision|high contrast/.test(reason)), reasons.join("; "));
  }
});

test("any colour has a word", () => {
  assert.deepEqual(["#009e8e", "#d63f8c", "#2f7cf6", "#7f8c2e", "#888888", "#ef4444"].map(colorName),
    ["teal", "pink", "blue", "olive", "grey", "red"]);
});

test("what is only a line or an edge wears the shade that can be seen, not the one for fills (D-457)", () => {
  // `--accent` is the fill inside a project: a dark one is close to the dark page
  for (const selector of [".option", ".spin"]) {
    const rule = styles.slice(styles.indexOf(`\n${selector} {`)).split("}")[0] ?? "";
    assert.match(rule, /border[^;]*var\(--edge\)/, selector);
    assert.doesNotMatch(rule, /var\(--accent\)/, selector);
  }
});
