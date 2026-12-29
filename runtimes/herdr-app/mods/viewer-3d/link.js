// Cmd-click on a file path in a terminal, on this Mac or on another machine: show it in the viewer pane.
// Only passes the click on. open.mjs checks it, and the engine copies the file and reports problems in the pane.
import { appHome, exec, home, notify, panes, readTextFile } from "herdr";

export async function handleLink(click) {
  if (click.link.kind !== "file") return "pass";
  // Claimed so that Herdr's usual opener never hands a script or session to PyMOL, where it would run.
  if (/\.(pml|pse)$/i.test(click.link.path ?? click.link.raw.replace(/(:\d+)+$/, ""))) {
    notify({ title: "Not opened", body: "PyMOL scripts and sessions are never opened by a click. Open the file in PyMOL yourself.", level: "info" });
    return "handled";
  }
  // launcher.json is written only by a vault checkout's --install-links; setup.sh sync installs ~/.local/bin/viewer-3d instead.
  let launcher = [`${home()}/.local/bin/viewer-3d`];
  try { const { node, open } = JSON.parse(await readTextFile(`${appHome()}/mods/viewer-3d/launcher.json`)); launcher = [node, open]; } catch {}
  const needSplit = !panes().some((p) => p.mod === "viewer-3d" && (!click.source?.tab || p.tab === click.source.tab));
  const payload = { ...click, source: { ...click.source, needSplit } };
  const { code, stderr } = await exec("/usr/bin/env", [`HERDR_APP_HOME=${appHome()}`, ...launcher, "--link", JSON.stringify(payload)], { timeout: 25000 });
  if (code) notify({ title: "Cannot open in the viewer", body: stderr.trim().slice(-300), level: "error" });
  return "handled";
}
