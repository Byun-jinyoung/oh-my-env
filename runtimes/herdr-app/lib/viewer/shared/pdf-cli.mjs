import { fetchFile } from "./fetch.mjs";
import { jsonCommand } from "./cli.mjs";
import { pixels } from "./cache.mjs";
import { renderPage } from "./pdf.mjs";

export const main = (argv) => jsonCommand(argv, ["page"], "viewer-pdf [--on <machine>] [--cwd <dir>] [--page N] <path | machine:path>", async (target, f) => {
  const page = f.page === undefined ? 1 : /^\d+$/.test(f.page) ? Number(f.page) : NaN;
  const source = target.machine ? (await fetchFile(target)).file : target.file; // renderPage resolves a symlink, then refuses anything that is not a regular PDF
  const r = await renderPage(source, page);
  return { ok: r.ok, rel: r.rel, page, pages: r.pages, source, ...pixels(r.file), bytes: r.bytes, sha256: r.sha256, cached: r.cached };
});
