// node --test shared/viewer-pdf.test.mjs     viewer-pdf: one PDF page -> one JSON line, the contract the image mod calls through exec().
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdtempSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";

const home = realpathSync(mkdtempSync(join(process.env.TMPDIR ?? "/tmp", "herdr-vpdf-test-")));
after(() => rmSync(home, { recursive: true, force: true }));
const run = (...args) => new Promise((ok) => execFile(fileURLToPath(new URL("viewer-pdf", import.meta.url)), args, { env: { ...process.env, HERDR_APP_HOME: home } },
  (e, stdout) => ok({ code: e?.code ?? 0, out: JSON.parse(stdout) })));

const objs = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R 4 0 R]/Count 2>>", "<</Type/Page/Parent 2 0 R/MediaBox[0 0 120 80]>>", "<</Type/Page/Parent 2 0 R/MediaBox[0 0 160 80]>>"];
let body = "%PDF-1.4\n"; const at = [];
objs.forEach((o, i) => { at.push(body.length); body += `${i + 1} 0 obj\n${o}\nendobj\n`; });
const xref = body.length;
body += `xref\n0 5\n0000000000 65535 f \n${at.map((a) => String(a).padStart(10, "0") + " 00000 n \n").join("")}trailer\n<</Size 5/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF\n`;
const pdf = join(home, "two.pdf"); writeFileSync(pdf, body);

test("the page number defaults to 1, and the answer names the PNG, the page count and the PDF to page through", async () => {
  const { code, out } = await run(pdf);
  assert.equal(code, 0);
  assert.deepEqual([out.ok, out.page, out.pages, out.source], [true, 1, 2, pdf]);
  assert.ok(out.width > 0 && out.height > 0, "the PNG size is reported");
  assert.match(out.rel, /^viewer-cache\/image\/[0-9a-f]{64}\.png$/);
  assert.equal((await run("--page", "2", pdf)).out.page, 2);
});

test("a bad page, a page past the end, and a file that is no PDF each answer ok:false with a reason and exit 1", async () => {
  const fake = join(home, "fake.pdf"); writeFileSync(fake, "<html>no</html>");
  for (const [args, re] of [[["--page", "0", pdf], /page/], [["--page", "x", pdf], /page/], [["--page", "3", pdf], /2 pages/], [[fake], /not a PDF/], [[], /usage/]]) {
    const { code, out } = await run(...args);
    assert.deepEqual([code, out.ok], [1, false], args.join(" "));
    assert.match(out.error, re);
  }
});
