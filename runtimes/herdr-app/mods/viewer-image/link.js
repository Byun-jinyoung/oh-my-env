// Cmd-click handler for image paths (local and remote terminals) -> opens/reuses right viewer-image pane.
import { panes, run, setShared } from "herdr";
import { resolveLinkClick } from "./state.js";

export async function handleLink(click) {
  const target = resolveLinkClick(click);
  if (!target) return "pass";

  const payload = { ...target, cacheSubdir: "image", nonce: Date.now() };
  setShared("viewer.image.target", payload);

  const existing = panes().find((p) => p.mod === "viewer-image" && (!click.source?.tab || p.tab === click.source.tab));
  if (existing?.pane) {
    run("pane.focus", { pane: existing.pane });
  } else {
    run("pane.split", {
      direction: "right",
      mod: "viewer-image",
      ...(click.source?.pane ? { pane: click.source.pane } : {}),
      props: {
        ...payload,
        splitDir: "right",
        autoLayout: true,
        ...(click.source?.pane ? { sourcePane: click.source.pane } : {}),
        ...(click.source?.tab ? { sourceTab: click.source.tab } : {}),
      },
    });
  }
  return "handled";
}
