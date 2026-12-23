// Source checks (docs/phase6a_plan.md §3.8): no explicit `any`, and no raw-HTML or
// code-from-string sink anywhere in src/. Plain text scans, deliberately independent of the
// TypeScript compiler (a type-checker bug or a future relaxed tsconfig should not silently
// reopen either hole) and of any lint package (keeps the pinned toolchain small, D-292).
import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const SRC = path.dirname(fileURLToPath(import.meta.url));

async function tsFiles(dir: string): Promise<string[]> {
  const entries = await readdir(dir, { withFileTypes: true });
  const files: string[] = [];
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...await tsFiles(full));
    } else if (entry.name.endsWith(".ts") && !entry.name.endsWith(".test.ts") && !entry.name.endsWith(".gen.ts")) {
      // .gen.ts (types.gen.ts) is codegen.py's output, not hand-written here: its doc comments
      // use "any" in English prose ("any 4xx/5xx"), and it is covered by its own staleness test
      files.push(full);
    }
  }
  return files;
}

// "any" as a type: after a colon, a bracket, a union or `as`, or as an array; not the word in prose
const ANY_RE = /(?:[:<|&,(=]|\bas|=>)\s*any\b(?!\s+[a-z])|\bany\[\]/;
const FORBIDDEN = [/\binnerHTML\b/, /\bdangerouslySetInnerHTML\b/, /\bouterHTML\b/, /\binsertAdjacentHTML\b/,
  /\bdocument\.write/, /\bsrcdoc\b/i, /javascript:/i, /\beval\s*\(/, /\bnew\s+Function\s*\(/];

test("the `any` check finds the type, not the word", () => {
  for (const code of ["let a: any;", "x as any", "Map<string, any>", "any[]", "(v: any) => v", "string | any"]) {
    assert.ok(ANY_RE.test(code), code);
  }
  for (const code of ["// before any page data", "their highest on any project", "many: number"]) {
    assert.ok(!ANY_RE.test(code), code);
  }
});

test("no explicit `any` in src/", async () => {
  const files = await tsFiles(SRC);
  assert.ok(files.length > 0, "expected at least one file under src/");
  const offenders: string[] = [];
  for (const file of files) {
    const text = await readFile(file, "utf8");
    for (const [i, line] of text.split("\n").entries()) {
      if (ANY_RE.test(line)) {
        offenders.push(`${path.relative(SRC, file)}:${i + 1}: ${line.trim()}`);
      }
    }
  }
  assert.deepEqual(offenders, []);
});

test("no innerHTML/dangerouslySetInnerHTML/eval/new Function anywhere in src/", async () => {
  const files = await tsFiles(SRC);
  const offenders: string[] = [];
  for (const file of files) {
    const text = await readFile(file, "utf8");
    for (const [i, line] of text.split("\n").entries()) {
      if (FORBIDDEN.some((re) => re.test(line))) {
        offenders.push(`${path.relative(SRC, file)}:${i + 1}: ${line.trim()}`);
      }
    }
  }
  assert.deepEqual(offenders, []);
});

/** `entry` and every file of ours it imports, directly or not. */
async function importGraph(entry: string): Promise<Set<string>> {
  const found = new Set<string>();
  const open = [path.join(SRC, entry)];
  for (let file = open.pop(); file !== undefined; file = open.pop()) {
    if (found.has(file)) continue;
    found.add(file);
    const text = await readFile(file, "utf8");
    for (const [, target] of text.matchAll(/(?:from|import\()\s*["'](\.[^"']+\.ts)["']/g)) {
      open.push(path.resolve(path.dirname(file), target ?? ""));
    }
  }
  return found;
}

test("the real build imports nothing from src/preview/", async () => {
  const preview = path.join(SRC, "preview") + path.sep;
  const real = await importGraph("main.ts");
  assert.ok(real.size > 1, "the walk found the app's own imports");
  assert.deepEqual([...real].filter((file) => file.startsWith(preview)), []);
});
