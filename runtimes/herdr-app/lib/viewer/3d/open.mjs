#!/usr/bin/env node
// viewer-3d: show a structure, picture or HTML page in a pane of the Herdr window, on the right. A second call reuses the pane.
//   viewer-3d <file>      (or <machine>:<path>, or --on <machine> [--cwd <dir>] <path>) [--assets] [--allow-live] [--dry-run]
//   viewer-3d --stats | --quit | --uninstall
//   viewer-3d --install-links     (vault checkout) Cmd-click on a path opens it here.
import { execFileSync, spawn } from "node:child_process";
import { cpSync, existsSync, lstatSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { canonicalPath, resolveAppHome, splitPaneWithRetry } from "../../shared/launcher.mjs";
import { fromLink, parseTarget } from "../shared/remote.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const { appHome: HOME, liveHome: LIVE } = resolveAppHome();
// Only a vault checkout has the mod beside this file. Without it, this is the oh-my-env copy.
const SOURCE = existsSync(join(HERE, "mod/main.js")) ? join(HERE, "mod") : null;
const MOD = join(HOME, "mods/viewer-3d"), INFO = join(HOME, "viewer-cache/3d/engine.json");
const herdr = (...args) => execFileSync("herdr-app", args, { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Everything this launcher and the engine write below the app home.
const WRITES = ["mods", "mods/viewer-3d", ...["link.js", "main.js", "mod.json", "launcher.json"].map((f) => `mods/viewer-3d/${f}`),
  "viewer-cache", "viewer-cache/3d", "viewer-cache/3d/engine.json"];
const isFile = (p) => { try { return lstatSync(p).isFile(); } catch { return false; } };
export const installed = (home = HOME) => isFile(join(home, "mods/viewer-3d/mod.json"));
const complete = () => ["mod.json", "main.js", "link.js"].every((f) => isFile(join(MOD, f)));

export function refusal(allowLive, touchesMod = !!SOURCE && !installed(), home = HOME, live = LIVE) {
  if (allowLive) return null;
  const linked = WRITES.find((rel) => { try { return lstatSync(join(home, rel)).isSymbolicLink(); } catch { return false; } });
  if (linked) return `viewer-3d refused: ${linked} in HERDR_APP_HOME is a link, so it could write outside it; add --allow-live to accept`;
  if (touchesMod && canonicalPath(home) === canonicalPath(live))
    return "viewer-3d would change the mod in the Herdr you use; run setup.sh sync or ./isolated-herdr.sh run ..., or add --allow-live";
  return null;
}

export async function split(wait = 2500) {
  try {
    return splitPaneWithRetry(
      (args) => herdr(...args),
      ["do", "pane.split", JSON.stringify({ direction: "right", mod: "viewer-3d" })],
      { modName: "viewer-3d", maxWaitMs: wait },
    );
  } catch (e) {
    const said = `${e.stdout ?? ""}${e.stderr ?? ""}`.trim() || e.message;
    throw new Error(`herdr-app could not open the pane: ${said}`);
  }
}

export function ask(message) {
  return new Promise((ok, fail) => {
    const { port, token } = JSON.parse(readFileSync(INFO, "utf8"));
    let text = "";
    const s = net.connect(port, "127.0.0.1", () => s.write(`${JSON.stringify({ t: "hello", role: "launcher", token })}\n${JSON.stringify(message)}\n`));
    s.setEncoding("utf8").on("data", (d) => text += d).on("error", fail)
      .on("end", () => { s.end(); try { ok(JSON.parse(text)); } catch { fail(new Error("the viewer engine closed the connection")); } });
  });
}

async function engine() {
  try { return await ask({ t: "views" }); } catch {}
  spawn(process.execPath, [join(HERE, "engine.mjs")], { detached: true, stdio: "ignore" }).unref();
  for (let i = 0; i < 100; i++) {
    await sleep(50);
    try { return await ask({ t: "views" }); } catch {}
  }
  throw new Error("the viewer engine did not start");
}

function install(links) {
  if (!SOURCE) {
    if (complete()) return;
    throw new Error("the viewer-3d mod in this Herdr is missing or incomplete; run setup.sh sync");
  }
  if (existsSync(join(MOD, "link.js")) || (installed() && !links)) return;
  cpSync(SOURCE, MOD, { recursive: true, filter: (from) => links || !/\/(link\.js|mod\.json)$/.test(from) });
  if (links) writeFileSync(join(MOD, "launcher.json"), JSON.stringify({ node: process.execPath, open: fileURLToPath(import.meta.url) }));
  else writeFileSync(join(MOD, "mod.json"), '{"place": "none"}\n');
}

async function main(argv) {
  const { target, flags } = parseTarget(argv[0] === "--link" ? [] : argv, ["stats", "quit", "uninstall", "install-links", "assets", "allow-live", "dry-run"]);
  const action = ["stats", "quit", "uninstall", "install-links"].find((f) => flags[f]);
  if (flags["dry-run"] && action) throw new Error(`--dry-run goes only with a file to open, not with --${action}`);
  if (!SOURCE && (flags.uninstall || flags["install-links"])) throw new Error(`setup.sh sync manages this viewer-3d's mod; --${action} is for a vault checkout`);
  if (flags.stats || flags.quit) return console.log(JSON.stringify(await ask({ t: flags.stats ? "stats" : "quit" })));
  const refused = refusal(!!flags["allow-live"], !!SOURCE && (flags.uninstall || flags["install-links"] || !installed()));
  if (refused) throw new Error(refused);
  if (flags.uninstall) {
    await ask({ t: "quit" }).catch(() => {});
    const links = existsSync(join(MOD, "link.js"));
    rmSync(MOD, { recursive: true, force: true });
    return console.log(`removed the viewer-3d mod; close its pane if one is still open${links ? ', and take "viewer-3d" out of link_handlers in your layout (setup.sh sync puts both back)' : ""}`);
  }
  if (flags["install-links"]) { install(true); return console.log("Cmd-click on a structure, image or HTML path now opens it in the viewer pane"); }
  const clicked = argv[0] === "--link" ? fromLink(JSON.parse(argv[1])) : null;
  const what = clicked ?? target;
  if (!what) throw new Error("usage: viewer-3d <file> | <machine>:<path> | --on <machine> [--cwd <dir>] <path> [--assets] [--allow-live] [--dry-run] | --install-links | --stats | --quit | --uninstall");
  if (flags["dry-run"]) {
    if (!SOURCE && !complete()) throw new Error("the viewer-3d mod in this Herdr is missing or incomplete; run setup.sh sync");
    return console.log(JSON.stringify({ ok: true, dryRun: true, open: what, mod: installed() ? "installed, used as it is" : "would be copied in" }));
  }
  install(false);
  const { views } = await engine();
  if (!views) {
    const before = JSON.parse(herdr("status")).focused_pane;
    await split();
    if (before) herdr("do", "pane.focus", JSON.stringify({ pane: before }));
  }
  const result = await ask({ t: "open", ...what, assets: !!flags.assets, wait: !clicked });
  console.log(JSON.stringify(result));
  if (!result.ok) process.exitCode = 1;
}

if (process.argv[1] && canonicalPath(process.argv[1]) === canonicalPath(fileURLToPath(import.meta.url))) {
  main(process.argv.slice(2)).catch((e) => { console.error(e.message); process.exit(1); });
}
