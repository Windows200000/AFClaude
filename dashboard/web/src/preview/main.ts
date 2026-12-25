// The owner preview build's entry point (docs/phase6a_plan.md §3.9, D-211). Mounts `PreviewApp`
// over made-up data (samples.ts), with the route in the URL's fragment (hashEnv.ts). Never
// imported by a test (previewApp.test.ts renders PreviewApp directly with
// preact-render-to-string) and never bundled into the production build -- `npm run
// build:preview` (build.mjs --preview) is the only thing that uses this file as its entry point,
// and it never imports ../main.ts or the real `browserFetch` in ../api/client.ts.
import { h, render } from "preact";
import { installFlow } from "../flow.ts";
import { installMotion } from "../motion.ts";
import { hashEnv } from "./hashEnv.ts";
import { PreviewApp } from "./previewApp.ts";

const root = document.getElementById("app");
if (root === null) {
  throw new Error("index.html is missing #app");
}
installMotion();
installFlow();
render(h(PreviewApp, { env: hashEnv(window) }), root);
