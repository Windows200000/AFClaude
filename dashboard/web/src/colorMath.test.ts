import assert from "node:assert/strict";
import { test } from "node:test";
import {
  BACKGROUNDS, contrast, hexToLch, hexToRgb, inGamut, judge, lchToRgb, maxChroma, rgbToHex, simulate, suggest,
  adjustedL, adjustExponent, shown, LINE_CONTRAST, SURFACES, STATUS_COLORS, CHECKS, DEFAULT_CHECKS,
  type FixedColor, type NamedColor,
} from "./colorMath.ts";

const why = (color: string, others: NamedColor[], checks: Parameters<typeof judge>[1],
    status: FixedColor[] = []): readonly string[] => judge(others, checks, status).reasons(hexToRgb(color));

test("hex, OKLCH and back", () => {
  for (const hex of ["#000000", "#ffffff", "#ff0000", "#0000ff", "#7654ff", "#22c55e", "#123456"]) {
    assert.equal(rgbToHex(lchToRgb(hexToLch(hex))), hex);
    assert.ok(inGamut(lchToRgb(hexToLch(hex))), hex);
  }
  const red = hexToLch("#ff0000");
  assert.ok(Math.abs(red.l - 0.628) < 0.001 && Math.abs(red.c - 0.2577) < 0.001 && Math.abs(red.h - 29.23) < 0.1);
  assert.throws(() => hexToRgb("red"));
});

test("colours no screen shows are told, and maxChroma finds the edge", () => {
  assert.ok(!inGamut(lchToRgb({ l: 0.6, c: 0.3, h: 195 })));
  const edge = maxChroma(0.6, 195);
  assert.ok(inGamut(lchToRgb({ l: 0.6, c: edge, h: 195 })));
  assert.ok(!inGamut(lchToRgb({ l: 0.6, c: edge + 0.005, h: 195 })));
});

test("WCAG contrast", () => {
  assert.ok(Math.abs(contrast(hexToRgb("#000000"), hexToRgb("#ffffff")) - 21) < 0.001);
  assert.ok(Math.abs(contrast(hexToRgb("#777777"), hexToRgb("#ffffff")) - 4.48) < 0.01);
});

test("the simulations keep greys and merge red with green", () => {
  for (const vision of ["protan", "deutan", "tritan", "mono"] as const) {
    assert.equal(rgbToHex(simulate(hexToRgb("#808080"), vision)), "#808080", vision);
  }
  const [r, g, b] = simulate(hexToRgb("#ff0000"), "mono");
  assert.ok(r === g && g === b);
});

test("red and green clash for deutan, blue and orange don't", () => {
  const green = [{ name: "Garden planner", color: "#388e3c" }];
  assert.deepEqual(why("#d32f2f", green, ["others"]), []);
  assert.deepEqual(why("#d32f2f", green, ["deutan"]),
    ["looks like Garden planner with red-green colour blindness, weak green"]);
  assert.deepEqual(why("#1e6fd9", [{ name: "B", color: "#e8890c" }], ["deutan", "protan"]), []);
});

test("blue-yellow and no colour vision have their own pairs", () => {
  const green = [{ name: "B", color: "#0090a0" }];
  assert.deepEqual(why("#2a80c8", green, ["others", "deutan"]), []);
  assert.deepEqual(why("#0a8fd0", [{ name: "B", color: "#009e9a" }], ["tritan"]),
    ["looks like B with blue-yellow colour blindness"]);
  assert.deepEqual(why("#2a80c8", [{ name: "B", color: "#b36a2a" }], ["mono"]),
    ["looks like B without colour vision"]);
});

test("colours alike in the same way are named in one reason", () => {
  const grey = ["A", "B", "C"].map((name) => ({ name, color: "#707070" }));
  assert.deepEqual(why("#707070", grey, ["mono"]), ["looks like A, B and C without colour vision"]);
});

test("too close to a project and to a status colour, each only with its check", () => {
  const others = [{ name: "Garden planner", color: "#1e90a0" }];
  assert.deepEqual(why("#2a8fa8", others, ["others"]), ["too close to Garden planner"]);
  assert.deepEqual(why("#2a8fa8", others, ["status"]), []);
  assert.deepEqual(why("#e84a3c", [], ["status"], [...STATUS_COLORS]), ["looks like the red for errors"]);
  assert.deepEqual(why("#e84a3c", [], ["others"], [...STATUS_COLORS]), []);
});

test("contrast is checked on both looks, after the shift the app may apply", () => {
  assert.deepEqual(why("#7654ff", [], ["contrast"]), []);
  assert.deepEqual(why("#10105a", [], ["contrast"]), ["hard to see on dark"]);
  assert.deepEqual(why("#f5e9a0", [], ["contrast"]), ["hard to see on light"]);
  assert.deepEqual(why("#f5e9a0", [], []), []);
  // passes 4.5:1 with the shift, not 7:1
  assert.ok(why("#9a7bff", [], ["high"]).every((text) => text.startsWith("not high contrast")));
  assert.ok(why("#9a7bff", [], ["high"]).length > 0);
});

test("a colour is drawn darker on the dark background and lighter on the light one, to look the same", () => {
  assert.ok(adjustExponent("dark") > 1 && adjustExponent("light") < 1);
  assert.ok(adjustedL(0.6, "dark") < 0.6 && adjustedL(0.6, "light") > 0.6);
  assert.ok(Math.abs(adjustedL(0.6, "dark") - 0.6) < 0.06 && Math.abs(adjustedL(0.6, "light") - 0.6) < 0.06);
  for (const color of ["#19838f", "#9c585f", "#8885e1"]) {
    const own = hexToLch(color).l;
    assert.ok(hexToLch(shown(color, "dark").fill).l < own, color);
    assert.ok(hexToLch(shown(color, "light").fill).l > own, color);
  }
});

test("legibility wins for lines: 3:1 on the page and the surface, whatever was picked", () => {
  for (const color of ["#19838f", "#9c585f", "#8885e1", "#7654ff", "#8c8b25", "#f5e9a0", "#10105a"]) {
    for (const mode of ["dark", "light"] as const) {
      const { line, fill } = shown(color, mode);
      for (const back of [BACKGROUNDS[mode], SURFACES[mode]]) {
        assert.ok(contrast(hexToRgb(line), hexToRgb(back)) >= LINE_CONTRAST, `${color} ${mode} ${back}`);
      }
      // black or white reads on any fill
      const on = Math.max(contrast(hexToRgb(fill), [0, 0, 0]), contrast(hexToRgb(fill), [1, 1, 1]));
      assert.ok(on >= 4.5, `${color} ${mode}`);
    }
  }
});

test("the drawn line keeps 3:1 after rounding to the screen's 8 bits", () => {
  for (let hue = 0; hue < 360; hue += 5) {
    for (const l of [0.3, 0.45, 0.6, 0.75, 0.9]) {
      for (const mode of ["dark", "light"] as const) {
        const color = rgbToHex(lchToRgb({ l, c: maxChroma(l, hue) * 0.9, h: hue }));
        const { line } = shown(color, mode);
        for (const back of [BACKGROUNDS[mode], SURFACES[mode]]) {
          assert.ok(contrast(hexToRgb(line), hexToRgb(back)) >= LINE_CONTRAST, `${color} ${mode} ${back} ${line}`);
        }
      }
    }
  }
});

test("a clash in one look only says which", () => {
  assert.deepEqual(why("#711e40", [{ name: "B", color: "#742400" }], ["others"]), ["too close to B in dark mode"]);
});

test("every check is on by default", () => {
  assert.deepEqual(DEFAULT_CHECKS, CHECKS.map((check) => check.id));
});

test("the strongest reason comes first, and more clashes score more", () => {
  const others = [{ name: "B", color: "#1e90a0" }];
  const { assess } = judge(others, DEFAULT_CHECKS, []);
  const same = assess(hexToRgb("#1e90a0"));
  const near = assess(hexToRgb("#2a9aaa"));
  assert.equal(same.reasons[0], "too close to B");
  assert.ok(near.score > 0);
  const plain = judge(others, ["others"], []);
  assert.ok(plain.assess(hexToRgb("#1e90a0")).score > plain.assess(hexToRgb("#2a9aaa")).score);
  assert.equal(judge(others, []).assess(hexToRgb("#1e90a0")).score, 0);
});

test("suggest always finds a colour, however many projects there are", () => {
  const others: NamedColor[] = [];
  for (let count = 0; count <= 20; count += 1) {
    const color = suggest(others);
    assert.match(color, /^#[0-9a-f]{6}$/);
    if (count === 0) assert.deepEqual(judge(others, DEFAULT_CHECKS).reasons(hexToRgb(color)), []);
    others.push({ name: `P${count}`, color });
  }
});

test("suggest keeps clear of the others under the checks that are on", () => {
  const others = [{ name: "A", color: "#1e90a0" }, { name: "B", color: "#d0409a" }, { name: "C", color: "#3f6fe0" }];
  for (const checks of [["others", "status", "contrast"] as const, ["others", "status", "deutan"] as const, []]) {
    const color = suggest(others, checks);
    assert.deepEqual(judge(others, checks).reasons(hexToRgb(color)), [], `${color} ${checks.join()}`);
  }
});
