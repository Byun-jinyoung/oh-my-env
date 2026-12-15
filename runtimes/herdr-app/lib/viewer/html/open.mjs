#!/usr/bin/env node
// viewer-html: show local or remote interactive HTML reports/slides in a dedicated Herdr pane with Live Reload.
//   viewer-html <file.html> | <machine>:<path> [--assets|--no-assets] [--watch|--no-watch] [--allow-net] [--allow-live] [--dry-run]
//   viewer-html --stats | --quit | --uninstall | --install-links
import { basename, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { canonicalPath } from "../../shared/launcher.mjs";
import { createCdpLauncher } from "../shared/cdp-open.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const launcher = createCdpLauncher({
  modName: "viewer-html",
  cacheSubdir: "html",
  enginePath: join(HERE, "engine.mjs"),
  openPath: fileURLToPath(import.meta.url),
  modSource: join(HERE, "mod"),
  extraFlags: ["no-assets", "allow-net", "watch", "no-watch"],
  allowKinds: ["html"],
  rejectHint: (asked) => `viewer-html opens only .html/.htm files (got ${basename(asked)})`,
  defaultAssets: true,
  defaultWatch: true,
  usage: "viewer-html <file.html> | <machine>:<path> [--assets|--no-assets] [--watch|--no-watch] [--allow-net] [--allow-live] [--dry-run] | --install-links | --stats | --quit | --uninstall",
});

export const { installed, refusal, split, ask, main } = launcher;

if (process.argv[1] && canonicalPath(process.argv[1]) === canonicalPath(fileURLToPath(import.meta.url))) {
  main(process.argv.slice(2)).catch((e) => { console.error(e.message); process.exit(1); });
}
