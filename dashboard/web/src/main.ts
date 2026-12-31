// The browser entry point (esbuild's entry, build.mjs): mounts the app to #app. Never imported
// by a test (those render the App and the Shell with their own env and client); this is the one file
// that touches the real DOM and the real network.
import { h, render } from "preact";
import { browserFetch, createClient } from "./api/client.ts";
import { App } from "./app.ts";
import { setPdfTransport } from "./components/pdfDraw.ts";
import { installFlow } from "./flow.ts";
import { installMotion } from "./motion.ts";
import { browserEnv } from "./router.ts";

const root = document.getElementById("app");
if (root === null) {
  throw new Error("index.html is missing #app");
}
installMotion();
installFlow();
setPdfTransport(browserFetch);
render(h(App, { env: browserEnv(), client: createClient() }), root);
