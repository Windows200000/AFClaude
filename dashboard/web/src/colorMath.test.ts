import assert from "node:assert/strict";
import { test } from "node:test";
import {
  BACKGROUNDS, contrast, hexToLch, hexToRgb, inGamut, judge, lchToRgb, maxChroma, rgbToHex, simulate, suggest,
  tint, TINT_MAX_SHIFT, TEXT_CONTRAST, STATUS_COLORS, CHECKS, DEFAULT_CHECKS, type NamedColor,
} from "./colorMath.ts";

const why = (color: string, others: NamedColor[], checks: Parameters<typeof judge>[1],
    status: NamedColor[] = []): string[] => judge(others, checks, status).reasons(hexToRgb(color));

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
    ["looks like Garden planner with red-green colour blindness (deutan)"]);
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

test("contrast is checked on both looks, after the tint the app may apply", () => {
  assert.deepEqual(why("#7654ff", [], ["contrast"]), []);
  assert.deepEqual(why("#10105a", [], ["contrast"]), ["hard to see on dark"]);
  assert.deepEqual(why("#f5e9a0", [], ["contrast"]), ["hard to see on light"]);
  assert.deepEqual(why("#f5e9a0", [], []), []);
  // passes 4.5:1 with the tint, not 7:1
  assert.ok(why("#9a7bff", [], ["high"]).every((text) => text.startsWith("not high contrast")));
  assert.ok(why("#9a7bff", [], ["high"]).length > 0);
});

test("a tint reaches its contrast without leaving the colour", () => {
  for (const mode of ["dark", "light"] as const) {
    const shown = tint("#7654ff", mode);
    assert.ok(contrast(hexToRgb(shown), hexToRgb(BACKGROUNDS[mode])) >= TEXT_CONTRAST - 0.05, mode);
    assert.ok(Math.abs(hexToLch(shown).l - hexToLch("#7654ff").l) <= TINT_MAX_SHIFT + 0.01);
  }
});

test("suggest finds a colour that is free under the active checks", () => {
  const others = [{ name: "A", color: "#1e90a0" }, { name: "B", color: "#d0409a" }, { name: "C", color: "#3f6fe0" }];
  for (const checks of [DEFAULT_CHECKS, ["others", "status", "deutan"] as const, []]) {
    const color = suggest(others, checks);
    assert.deepEqual(judge(others, checks).reasons(hexToRgb(color)), [], `${color} ${checks.join()}`);
  }
  // with every check on and many projects there may be nothing free: a colour still comes
  assert.match(suggest(others, CHECKS.map((check) => check.id)), /^#[0-9a-f]{6}$/);
  assert.match(suggest([], [], []), /^#[0-9a-f]{6}$/);
});
