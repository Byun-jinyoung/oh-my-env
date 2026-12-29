// node --test shared/pdf.test.mjs     PDF -> one PNG page with poppler. A PDF is parsed by a C++ library: it gets checked, bounded, and timed.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, test } from "node:test";

const home = realpathSync(mkdtempSync(join(process.env.TMPDIR ?? "/tmp", "herdr-pdf-test-")));
after(() => rmSync(home, { recursive: true, force: true }));
process.env.HERDR_APP_HOME = home;
const { MAX_PDF, MAX_PX, fitDpi, isPdf, keepList, pageArgs, pdfPages, renderPage } = await import("./pdf.mjs");

// Two blank pages, written by hand so the test needs no PDF library.
const pdf = (wide = 160) => {
  const objs = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R 4 0 R]/Count 2>>",
    "<</Type/Page/Parent 2 0 R/MediaBox[0 0 120 80]>>", `<</Type/Page/Parent 2 0 R/MediaBox[0 0 ${wide} 80]>>`];
  let out = "%PDF-1.4\n"; const at = [];
  objs.forEach((o, i) => { at.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  const xref = out.length;
  out += `xref\n0 5\n0000000000 65535 f \n${at.map((a) => String(a).padStart(10, "0") + " 00000 n \n").join("")}trailer\n<</Size 5/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out);
};
const file = join(home, "two.pdf"); writeFileSync(file, pdf());

test("a PDF is told by its first bytes, not its name", () => {
  assert.equal(isPdf(Buffer.from("%PDF-1.7\n")), true);
  for (const bad of ["", "PDF-1.4", " %PDF-1.4", "<html>%PDF-"]) assert.equal(isPdf(Buffer.from(bad)), false, bad);
  assert.equal(MAX_PDF, 50 * 1024 * 1024);
});

test("poppler gets plain arguments: one page, a bounded resolution, no shell", () => {
  assert.deepEqual(pageArgs("/a b/$(x).pdf", 3, "/o/out"), ["-png", "-singlefile", "-r", "100", "-f", "3", "-l", "3", "/a b/$(x).pdf", "/o/out"]);
  for (const page of [0, -1, 1.5, "2", NaN, 100001]) assert.throws(() => pageArgs("/a.pdf", page, "/o"), /page/);
  assert.throws(() => pageArgs("/a.pdf", 1, "/o", 0), /resolution/);
  assert.throws(() => pageArgs("/a.pdf", 1, "/o", 900), /resolution/);
});

test("pages are counted, a page renders to a cached PNG, and a page past the end is refused", async () => {
  assert.equal(await pdfPages(file), 2);
  const first = await renderPage(file, 2);
  assert.match(first.rel, /^viewer-cache\/image\/[0-9a-f]{64}\.png$/);
  assert.deepEqual([first.page, first.pages, first.cached], [2, 2, false]);
  assert.equal(readFileSync(first.file).subarray(1, 4).toString(), "PNG");
  assert.deepEqual([(await renderPage(file, 2)).cached, (await renderPage(file, 2)).file], [true, first.file]);
  assert.notEqual((await renderPage(file, 1)).file, first.file, "each page is its own cache entry");
  await assert.rejects(renderPage(file, 3), /2 pages/);
  for (const page of [0, -1, 1.5, NaN]) await assert.rejects(renderPage(file, page), /page must be a whole number/, `page ${page} is refused before pdfinfo runs`);
});

test("a file that is not a PDF is refused before poppler sees it", async () => {
  const fake = join(home, "fake.pdf"); writeFileSync(fake, "<html>not a pdf</html>");
  await assert.rejects(renderPage(fake, 1), /not a PDF/);
  await assert.rejects(renderPage(join(home, "missing.pdf"), 1), /open the file again/);
});

test("a huge page is drawn smaller so its longest side stays within MAX_PX pixels", async () => {
  assert.equal(MAX_PX, 4096);
  assert.equal(fitDpi(612, 792, 100), 100, "a letter page keeps the asked resolution");
  assert.equal(fitDpi(14400, 7200, 100), 20);
  assert.equal(fitDpi(1e7, 10, 100), 1, "never below 1 dpi");
  const wide = join(home, "wide.pdf"); writeFileSync(wide, pdf(14400));
  const r = await renderPage(wide, 2), width = readFileSync(r.file).readUInt32BE(16);
  assert.ok(width <= MAX_PX && width > MAX_PX / 2, `width ${width}`);
});

test("the cache keeps the PDF it is paging through, so a remote copy is not evicted by the page PNGs", () => {
  const remote = join(home, "viewer-cache", "remote"); mkdirSync(remote, { recursive: true });
  const copy = join(remote, "a".repeat(64) + ".pdf"); writeFileSync(copy, pdf());
  assert.deepEqual(keepList(copy, "b.png"), ["image/b.png", `remote/${"a".repeat(64)}.pdf`]);
  assert.deepEqual(keepList(file, "b.png"), ["image/b.png"], "a PDF outside the cache is not the cache's to keep");
});
