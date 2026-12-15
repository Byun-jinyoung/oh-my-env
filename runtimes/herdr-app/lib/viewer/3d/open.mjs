#!/usr/bin/env node
// viewer-3d: show a 3D structure (PDB/mmCIF) or animated GIF in a right Herdr pane.
//   viewer-3d <file> | <machine>:<path> | --on <machine> [--cwd <dir>] <path> [--allow-live] [--dry-run]
//   viewer-3d --stats | --quit | --uninstall | --install-links
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { canonicalPath } from "../../shared/launcher.mjs";
import { createCdpLauncher } from "../shared/cdp-open.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const launcher = createCdpLauncher({
  modName: "viewer-3d",
  cacheSubdir: "3d",
  enginePath: join(HERE, "engine.mjs"),
  openPath: fileURLToPath(import.meta.url),
  modSource: join(HERE, "mod"),
  allowKinds: ["pdb", "mmcif", "image"],
  rejectHint: (asked, kind) =>
    kind === "html" ? `HTML files open in viewer-html: run viewer-html ${asked}` : `viewer-3d does not open ${kind} files`,
  usage: "viewer-3d <file> | <machine>:<path> | --on <machine> [--cwd <dir>] <path> [--allow-live] [--dry-run] | --install-links | --stats | --quit | --uninstall",
});

export const { installed, refusal, split, ask, main } = launcher;

if (process.argv[1] && canonicalPath(process.argv[1]) === canonicalPath(fileURLToPath(import.meta.url))) {
  main(process.argv.slice(2)).catch((e) => { console.error(e.message); process.exit(1); });
}
