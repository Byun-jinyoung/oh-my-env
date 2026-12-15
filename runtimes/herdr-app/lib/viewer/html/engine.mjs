// viewer-html engine: thin wrapper over shared CDP screencast engine (HTML reports/slides + Live Reload + keyboard).
import { basename } from "node:path";
import { startCdpEngine } from "../shared/cdp-engine.mjs";

await startCdpEngine({
  modName: "viewer-html",
  cacheSubdir: "html",
  allowKinds: ["html"],
  rejectHint: (asked) => `viewer-html opens only .html/.htm files (got ${basename(asked)})`,
  defaultAssets: true,
  defaultWatch: true,
  enableKeys: true,
});
