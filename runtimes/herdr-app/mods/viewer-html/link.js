// Cmd-click on an .html/.htm path in a local or remote terminal: show it in the viewer-html pane.
import { appHome, exec, home, notify, readTextFile } from "herdr";

export async function handleLink(click) {
  if (click.link.kind !== "file") return "pass";
  let launcher = [`${home()}/.local/bin/viewer-html`];
  try {
    const { node, open } = JSON.parse(await readTextFile(`${appHome()}/mods/viewer-html/launcher.json`));
    launcher = [node, open];
  } catch {}
  const { code, stderr } = await exec(
    "/usr/bin/env",
    [`HERDR_APP_HOME=${appHome()}`, ...launcher, "--link", JSON.stringify(click)],
    { timeout: 25000 },
  );
  if (code) notify({ title: "Cannot open in HTML viewer", body: stderr.trim().slice(-300), level: "error" });
  return "handled";
}
