// Cmd-click handler for image paths (local and remote terminals) -> opens/reuses right viewer-image pane.
import { panes, run, setShared, shared } from "herdr";
import { deliverImage, resolveLinkClick } from "./state.js";

export async function handleLink(click) {
  const target = resolveLinkClick(click);
  if (!target) return "pass";

  const payload = { ...target, cacheSubdir: "image", nonce: Date.now() };
  deliverImage({ panes, shared, setShared, run }, payload,
    { tab: click.source?.tab ?? null, pane: click.source?.pane ?? null, focus: true });
  return "handled";
}
