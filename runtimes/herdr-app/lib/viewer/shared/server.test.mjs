// node --test shared/server.test.mjs
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import http from "node:http";
import { join } from "node:path";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";
import { headless, settled } from "./cdp.mjs";
import { serve } from "./server.mjs";

const sample = (name) => fileURLToPath(new URL(`samples/${name}`, import.meta.url));
const tmp = mkdtempSync(join(process.env.TMPDIR ?? "/tmp", "herdr-viewer-test-"));
after(() => rmSync(tmp, { recursive: true, force: true }));

const status = (url, headers = {}, method = "GET") => new Promise((ok, fail) =>
  http.request(url, { headers, method }, (r) => { r.resume(); ok(r.statusCode); }).on("error", fail).end());

async function show(file, check) {
  const server = await serve(file);
  const page = await headless(server.url);
  try { await check(await settled(page, server.url), page); } finally { await page.close(); server.close(); }
}

test("requests without the token, with another Host or method are refused", async () => {
  const s = await serve(sample("1hpv.pdb"));
  const { origin } = new URL(s.url);
  try {
    assert.equal(await status(`${s.url}info.json`), 200);
    assert.equal(await status(`${origin}/info.json`), 403);
    assert.equal(await status(`${s.url}info.json`, { host: "evil.example" }), 403);
    assert.equal(await status(`${s.url}info.json`, {}, "POST"), 403);
    assert.equal(await status(`${s.url}..%2f..%2fserver.mjs`), 404);
  } finally { s.close(); }
});

for (const name of ["1hpv.pdb", "1tii.cif"])
  test(`${name} is drawn offline without a CSP violation`, () => show(sample(name), (state) => {
    assert.equal(state.status, "ready", state.error);
    assert.ok(state.atoms > 1000, `atoms: ${state.atoms}`);
    assert.deepEqual(state.cspViolations, []);
  }));

test("previewed HTML runs script but cannot reach network, storage or the page", () => show(sample("sandbox-probe.html"), async (state, page) => {
  assert.equal(state.status, "ready", state.error);
  const result = await page.evaluate(`new Promise((ok) => {
    let last; addEventListener("message", (e) => { last = e.data; if (Object.keys(last).length === 6) ok(last); });
    document.querySelector("iframe").src += "?again"; setTimeout(() => ok(last ?? {}), 5000); })`);
  assert.equal(Object.keys(result).length, 6, JSON.stringify(result));
  for (const [what, ok] of Object.entries(result)) assert.ok(ok, what);
}));

test("a corrupt structure and a corrupt image show an error, not a blank page", async () => {
  for (const [name, text, why] of [["bad.cif", "not a structure", /no structure found/], ["bad.png", "not an image", /cannot be decoded/]]) {
    writeFileSync(join(tmp, name), text);
    await show(join(tmp, name), async (state, page) => {
      assert.equal(state.status, "error", name);
      assert.match(state.error, why);
      assert.match(await page.evaluate("document.getElementById('error').innerText"), /Cannot show this file/);
    });
  }
});
