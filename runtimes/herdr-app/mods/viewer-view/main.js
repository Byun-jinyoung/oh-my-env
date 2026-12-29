// Block mod: a terminal on any machine runs `herdr-view <file>`, which sets the herdr.view label; this opens the file in the viewer on the right.
// The label is untrusted input: planViews (view.js) checks and rate-limits it. Nothing here reads the file or runs anything from the label.
import { View, div } from "gpui-kit";
import { appHome, checking, exec, home, notify, panes, readTextFile, run, setShared, terminals } from "herdr";
import { createGate, planViews, resolvePaneTarget } from "./view.js";

const POLL_MS = 1000;
const OPEN_TIMEOUT_MS = 25000;

async function openWithLauncher(name, click) {
  // launcher.json is written only by a vault checkout's --install-links; setup.sh sync installs ~/.local/bin/<name> instead.
  let launcher = [`${home()}/.local/bin/${name}`];
  try { const { node, open } = JSON.parse(await readTextFile(`${appHome()}/mods/${name}/launcher.json`)); launcher = [node, open]; } catch {}
  const { code, stderr } = await exec("/usr/bin/env", [`HERDR_APP_HOME=${appHome()}`, ...launcher, "--link", JSON.stringify(click)], { timeout: OPEN_TIMEOUT_MS });
  if (code) notify({ title: "Cannot open in the viewer", body: stderr.trim().slice(-300), level: "error" });
}

function openInImagePane(req) {
  const payload = { path: req.path, machine: req.machine, cwd: null, cacheSubdir: "image", nonce: Date.now(), ...(req.kind === "pdf" ? { pdf: true } : {}) };
  const target = resolvePaneTarget(panes(), req.address, "viewer-image");
  setShared("viewer.image.target", payload);
  if (target.existingPane) {
    if (!target.sourcePane) run("pane.focus", { pane: target.existingPane });
  } else {
    run("pane.split", {
      direction: "right",
      mod: "viewer-image",
      ...(target.sourcePane ? { pane: target.sourcePane } : {}),
      props: {
        ...payload,
        splitDir: "right",
        autoLayout: true,
        ...(target.sourcePane ? { sourcePane: target.sourcePane } : {}),
        ...(target.sourceTab ? { sourceTab: target.sourceTab } : {}),
      },
    });
  }
}

function openRequest(req) {
  if (req.kind === "image" || req.kind === "pdf") return openInImagePane(req);
  const modName = req.kind === "html" ? "viewer-html" : "viewer-3d";
  const target = resolvePaneTarget(panes(), req.address, modName);
  // Same shape a cmd-click gives: a remote terminal has no local path, only the raw text and the machine.
  const click = {
    link: { kind: "file", path: req.machine ? null : req.path, raw: req.path },
    source: {
      machine: req.machine,
      cwd: null,
      ...(target.sourcePane ? { pane: target.sourcePane } : {}),
      ...(target.sourceTab ? { tab: target.sourceTab } : {}),
      needSplit: target.needSplit,
    },
  };
  return openWithLauncher(modName, click);
}

export default class ViewWatch extends View {
  init(_props, cx) {
    if (checking()) return;
    this.closed = false;
    this.busy = false;
    this.gate = createGate();
    this.told = new Set();
    cx.timer.every(POLL_MS, () => this.poll());
  }

  close() {
    this.closed = true;
  }

  // The same refusal comes back on every poll while the label stays: tell once.
  tell(title, body, level) {
    const key = `${title}|${body}`;
    if (this.told.has(key)) return;
    if (this.told.size > 64) this.told.clear();
    this.told.add(key);
    notify({ title, body, level });
  }

  async poll() {
    if (this.closed || this.busy) return;
    this.busy = true;
    try {
      const { opens, rejects } = planViews(terminals(), this.gate);
      for (const r of rejects) this.tell("herdr-view refused", `${r.address}: ${r.reason}`, "info");
      for (const req of opens) await openRequest(req);
    } catch (e) {
      this.tell("herdr-view failed", String(e?.message ?? e).slice(0, 300), "error");
    } finally {
      this.busy = false;
    }
  }

  render() {
    return div();
  }
}
