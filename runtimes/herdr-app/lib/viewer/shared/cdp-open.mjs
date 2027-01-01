// Shared CLI launcher factory for CDP-backed viewer mods (viewer-3d, viewer-html).
import { execFileSync, spawn } from "node:child_process";
import { cpSync, existsSync, lstatSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import { extname, join } from "node:path";
import {
  assertCompleteInstalledMod,
  assertNoSymlinkChildren,
  assertSafeChain,
  canonicalPath,
  guardAppHome,
  resolveAppHome,
  resolveTerminalPane,
  resolveTerminalPlace,
  splitPaneWithRetry,
} from "../../shared/launcher.mjs";
import { KINDS } from "./kinds.mjs";
import { fromLink, parseTarget } from "./remote.mjs";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const isFile = (p) => { try { return lstatSync(p).isFile(); } catch { return false; } };

export function createCdpLauncher({
  modName,
  cacheSubdir,
  enginePath,
  openPath,
  modSource = null,
  modFiles = ["mod.json", "main.js", "link.js", "layout.js"],
  extraFlags = [],
  allowKinds = null,
  rejectHint = null,
  defaultAssets = false,
  defaultWatch = false,
  usage,
}) {
  const { appHome: HOME, liveHome: LIVE } = resolveAppHome();
  const SOURCE = modSource && existsSync(join(modSource, "main.js")) ? modSource : null;
  const MOD = join(HOME, "mods", modName);
  const INFO = join(HOME, "viewer-cache", cacheSubdir, "engine.json");
  const SAFE_CHAINS = [
    ...["link.js", "main.js", "mod.json", "launcher.json"].map((f) => ["mods", modName, f]),
    ["viewer-cache", cacheSubdir, "engine.json"],
  ];
  const herdr = (...args) => execFileSync("herdr-app", args, { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
  const installed = (home = HOME) => isFile(join(home, "mods", modName, "mod.json"));
  const complete = () => { try { assertCompleteInstalledMod(HOME, modName, modFiles); return true; } catch { return false; } };

  function refusal(allowLive, touchesMod = !!SOURCE && !installed(), home = HOME, live = LIVE) {
    try {
      for (const segs of SAFE_CHAINS) assertSafeChain(home, segs, { expectFile: true });
      assertNoSymlinkChildren(join(home, "mods", modName), `mods/${modName}`);
    } catch (e) {
      const m = /^Refusing symlinked descendant inside HERDR_APP_HOME: (.+)$/.exec(e?.message ?? "");
      if (m) return `${modName} refused: ${m[1]} in HERDR_APP_HOME is a link, so it could write outside it; add --allow-live to accept`;
      return `${modName} refused: ${e?.message ?? e}`;
    }
    if (touchesMod) {
      try {
        guardAppHome(
          { isLive: canonicalPath(home) === canonicalPath(live) },
          allowLive,
          `${modName} would change the mod in the Herdr you use; run setup.sh sync or ./isolated-herdr.sh run ..., or add --allow-live`,
        );
      } catch (e) {
        return e.message;
      }
    }
    return null;
  }

  async function split(wait = 2500, pane = null, splitProps = null) {
    try {
      return splitPaneWithRetry(
        (args) => herdr(...args),
        ["do", "pane.split", JSON.stringify({ direction: "right", mod: modName, ...(pane ? { pane } : {}), ...(splitProps ? { props: splitProps } : {}) })],
        { modName, maxWaitMs: wait },
      );
    } catch (e) {
      const said = `${e.stdout ?? ""}${e.stderr ?? ""}`.trim() || e.message;
      throw new Error(`herdr-app could not open the pane: ${said}`);
    }
  }

  function ask(message) {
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
    spawn(process.execPath, [enginePath], { detached: true, stdio: "ignore" }).unref();
    for (let i = 0; i < 100; i++) {
      await sleep(50);
      try { return await ask({ t: "views" }); } catch {}
    }
    throw new Error("the viewer engine did not start");
  }

  function install(links) {
    if (!SOURCE) {
      if (complete()) return;
      throw new Error(`the ${modName} mod in this Herdr is missing or incomplete; run setup.sh sync`);
    }
    if (existsSync(join(MOD, "link.js")) || (installed() && !links)) return;
    cpSync(SOURCE, MOD, { recursive: true, filter: (from) => links || !/\/(link\.js|mod\.json)$/.test(from) });
    if (links) writeFileSync(join(MOD, "launcher.json"), JSON.stringify({ node: process.execPath, open: openPath }));
    else writeFileSync(join(MOD, "mod.json"), '{"place": "none", "focusable": true}\n');
  }

  async function main(argv) {
    const allFlags = [...new Set(["stats", "quit", "uninstall", "install-links", "assets", "allow-live", "dry-run", ...extraFlags])];
    const { target, flags } = parseTarget(argv[0] === "--link" ? [] : argv, allFlags);
    const action = ["stats", "quit", "uninstall", "install-links"].find((f) => flags[f]);
    if (flags["dry-run"] && action) throw new Error(`--dry-run goes only with a file to open, not with --${action}`);
    if (!SOURCE && (flags.uninstall || flags["install-links"])) throw new Error(`setup.sh sync manages this ${modName}'s mod; --${action} is for a vault checkout`);
    if (flags.stats || flags.quit) return console.log(JSON.stringify(await ask({ t: flags.stats ? "stats" : "quit" })));
    const refused = refusal(!!flags["allow-live"], !!SOURCE && (flags.uninstall || flags["install-links"] || !installed()));
    if (refused) throw new Error(refused);
    if (flags.uninstall) {
      await ask({ t: "quit" }).catch(() => {});
      const links = existsSync(join(MOD, "link.js"));
      rmSync(MOD, { recursive: true, force: true });
      return console.log(`removed the ${modName} mod; close its pane if one is still open${links ? `, and take "${modName}" out of link_handlers in your layout (setup.sh sync puts both back)` : ""}`);
    }
    if (flags["install-links"]) { install(true); return console.log(`Cmd-click paths for ${modName} now open in the viewer pane`); }
    const rawLink = argv[0] === "--link" ? JSON.parse(argv[1]) : null;
    const clicked = rawLink ? fromLink(rawLink) : null;
    const what = clicked ?? target;
    if (!what) throw new Error(`usage: ${usage}`);
    const asked = what.machine ? what.path : what.file;
    const kind = KINDS[extname(asked).toLowerCase()];
    if (allowKinds && kind && !allowKinds.includes(kind)) {
      throw new Error(rejectHint ? rejectHint(asked, kind) : `${modName} does not open ${asked}`);
    }
    const isLocal = !what.machine;
    const assets = flags["no-assets"] ? false : flags.assets ? true : (isLocal && defaultAssets);
    const watch = flags["no-watch"] ? false : flags.watch ? true : (isLocal && defaultWatch);
    const allowNet = Boolean(flags["allow-net"]);
    if (flags["dry-run"]) {
      if (!SOURCE && !complete()) throw new Error(`the ${modName} mod in this Herdr is missing or incomplete; run setup.sh sync`);
      return console.log(JSON.stringify({ ok: true, dryRun: true, open: what, assets, watch, allowNet, mod: installed() ? "installed, used as it is" : "would be copied in" }));
    }
    install(false);
    // Each tab has its own page in the engine: a click names the tab, a command finds the one it runs in.
    const place = rawLink ? (rawLink.source ?? {}) : (resolveTerminalPlace((args) => herdr(...args)) ?? {});
    const scope = place.tab || "default";
    await engine();
    const views = async () => (await ask({ t: "views", scope })).views;
    if (!(await views()) || rawLink?.source?.needSplit) {
      const pane = place.pane || resolveTerminalPane((args) => herdr(...args));
      const before = JSON.parse(herdr("status")).focused_pane;
      await split(2500, pane, {
        splitDir: "right",
        autoLayout: true,
        ...(pane ? { sourcePane: pane } : {}),
        ...(place.tab ? { sourceTab: place.tab } : {}),
      });
      if (before) herdr("do", "pane.focus", JSON.stringify({ pane: before }));
      // Give the new pane time to connect, so a second open right behind this one does not split again.
      for (let i = 0; i < 60 && !(await views()); i++) await sleep(50);
    }
    const result = await ask({ t: "open", scope, ...what, assets, watch, allowNet, wait: !clicked });
    console.log(JSON.stringify(result));
    if (!result.ok) process.exitCode = 1;
  }

  return { installed, refusal, split, ask, main };
}
