// viewer-3d engine: thin wrapper over shared CDP screencast engine (3D structures, PyMOL PNGs, animated GIFs).
import { startCdpEngine } from "../shared/cdp-engine.mjs";

await startCdpEngine({
  modName: "viewer-3d",
  cacheSubdir: "3d",
  allowKinds: ["pdb", "mmcif", "image"],
  rejectHint: (asked, kind) =>
    kind === "html" ? `HTML files open in viewer-html: run viewer-html ${asked}` : `viewer-3d does not open ${kind} files`,
});
