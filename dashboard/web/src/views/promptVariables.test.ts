// Every placeholder of every prompt has its text (D-615).
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { parts } from "./promptsModel.ts";
import { VARIABLES } from "./promptVariables.ts";

const PROMPTS = new URL("../../../../prompts/", import.meta.url);

test("D-615: every {placeholder} of every prompt says what it stands for and gives an example", () => {
  // decision_compaction.md is a brief an agent reads as it is, no template (not in prompts.py's registry):
  // its braces are JSON examples
  const files = readdirSync(PROMPTS).filter((file) => file.endsWith(".md") && file !== "README.md"
    && file !== "decision_compaction.md");
  assert.ok(files.length > 50, `${files.length} prompts read`);
  const seen = new Set<string>();
  for (const file of files) {
    const found = parts(readFileSync(new URL(file, PROMPTS), "utf8"));
    assert.ok(found !== null, `${file}: a brace stands alone`);
    for (const part of found) {
      if (!("name" in part)) continue;
      seen.add(part.name);
      const variable = VARIABLES[part.name]?.in?.[file.slice(0, -3)] ?? VARIABLES[part.name];
      assert.ok(variable !== undefined && variable.what !== "" && (variable.example ?? variable.sample) !== "",
        `{${part.name}} in ${file} has no text in promptVariables.ts`);
    }
  }
  assert.deepEqual(Object.keys(VARIABLES).filter((name) => !seen.has(name)), [], "a text for no placeholder");
  for (const [name, variable] of Object.entries(VARIABLES)) {
    for (const key of Object.keys(variable.in ?? {})) {
      assert.ok(readFileSync(new URL(`${key}.md`, PROMPTS), "utf8").includes(`{${name}}`), `${key} has no {${name}}`);
    }
  }
});
