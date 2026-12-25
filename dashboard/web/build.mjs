#!/usr/bin/env node
// Builds dashboard/web for production (docs/phase6a_plan.md §3.8): one hashed JS bundle, the small
// theme script that runs ahead of it (src/themeBoot.ts, D-443) and one hashed CSS file under
// dist/assets/ (immutable, security.py's cache rule), and dist/index.html from the template with no
// inline script or style (the CSP forbids both). Needs the pinned Node (tools/node.py); run through
// `npm run build` or test_dashboard_web.py.
//
// `--preview` (npm run build:preview, docs/phase6a_plan.md §3.9, D-211) builds the owner preview
// instead: entry point src/preview/main.ts (wired to a mock transport, never the real
// `browserFetch`) and src/preview/index.template.html (connect-src 'none'), output to
// dist-preview/ so it can never be confused with (or accidentally served as) the real build.
// Deploying dist-preview/ to /private is the task-manager's (§3.9); this script only builds it.
import { build } from "esbuild";
import { mkdir, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const isPreview = process.argv.includes("--preview");
const outdir = path.join(here, isPreview ? "dist-preview" : "dist");
const entry = path.join(here, isPreview ? "src/preview/main.ts" : "src/main.ts");
const templatePath = path.join(here, isPreview ? "src/preview/index.template.html" : "src/index.template.html");

async function main() {
  await rm(outdir, { recursive: true, force: true });
  const result = await build({
    entryPoints: [entry, path.join(here, "src/styles.css")],
    bundle: true,
    format: "esm",
    target: "es2022",
    minify: true,
    sourcemap: false,
    outdir,
    entryNames: "assets/app-[hash]",
    metafile: true,
    logLevel: "silent",
  });
  // a plain script, not a module: it must run before the first paint (src/themeBoot.ts)
  const boot = await build({
    entryPoints: [path.join(here, "src/themeBoot.ts")],
    bundle: true,
    format: "iife",
    target: "es2022",
    minify: true,
    sourcemap: false,
    outdir,
    entryNames: "assets/theme-[hash]",
    metafile: true,
    logLevel: "silent",
  });
  const themeJs = Object.keys(boot.metafile.outputs).find((file) => file.endsWith(".js"));
  if (themeJs === undefined) {
    throw new Error("esbuild did not produce the theme script");
  }
  const outputs = Object.keys(result.metafile.outputs);
  const js = outputs.find((file) => file.endsWith(".js"));
  const css = outputs.find((file) => file.endsWith(".css"));
  if (js === undefined || css === undefined) {
    throw new Error(`esbuild did not produce both a JS and a CSS asset: ${outputs.join(", ") || "(none)"}`);
  }
  // the app is served at the root of its own host; the preview from a sub-folder behind a proxy,
  // so it must ask for its files relative to its own page (docs/phase6a_plan.md §3.1)
  const asUrl = (outputPath) => `${isPreview ? "./" : "/"}${path.relative(outdir, outputPath)}`;
  const template = await readFile(templatePath, "utf8");
  // one drawing for both builds, inside the page: the server hands out only assets/ and the app shell
  const icon = `data:image/svg+xml,${encodeURIComponent((await readFile(path.join(here, "src/favicon.svg"), "utf8"))
    .replace(/<!--.*?-->\n?/s, ""))}`;
  const html = template.replace("__ICON__", () => icon).replace("__THEME_JS__", asUrl(themeJs)).replace("__APP_CSS__", asUrl(css))
    .replace("__APP_JS__", asUrl(js));
  if (/__[A-Z_]+__/.test(html)) {
    throw new Error(`${templatePath} has an unfilled placeholder`);
  }
  await mkdir(outdir, { recursive: true });
  await writeFile(path.join(outdir, "index.html"), html, "utf8");
  console.log(`built ${asUrl(js)} and ${asUrl(css)}${isPreview ? " (preview)" : ""}`);
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
