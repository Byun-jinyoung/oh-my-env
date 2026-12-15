// node --test shared/server.test.mjs
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";
import { headless, settled } from "./cdp.mjs";
import { serve } from "./server.mjs";

const sample = (name) => fileURLToPath(new URL(`samples/${name}`, import.meta.url));
const tmp = mkdtempSync(join(process.env.TMPDIR || tmpdir(), "herdr-viewer-test-"));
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

test("HTML serve supports hash on htmlUrl, CORS + new MIME types, wasm-unsafe-eval, iframe focus, non-blocking refused toast, and --allow-net https: CSP", async () => {
  const htmlPath = join(tmp, "deck.html");
  writeFileSync(htmlPath, "<!doctype html><h1>Deck</h1>");
  const assets = new Map([
    ["data.csv", Buffer.from("a,b\n1,2\n")],
    ["fonts/f.woff2", Buffer.from("w2")],
    ["pkg/m.wasm", Buffer.from([0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00])],
  ]);
  const s1 = await serve(htmlPath, {
    assets,
    refused: [{ ref: "../outside.css", why: "leaves the folder" }],
    allowNet: false,
    hash: "#slide-4",
  });
  try {
    const info = await (await fetch(`${s1.url}info.json`)).json();
    assert.ok(info.htmlUrl.endsWith("/doc#slide-4"), info.htmlUrl);
    const docRes = await fetch(info.htmlUrl.split("#")[0]);
    const csp = docRes.headers.get("content-security-policy") ?? "";
    const htmlOrigin = new URL(info.htmlUrl).origin;
    assert.match(csp, /sandbox allow-scripts/);
    assert.ok(csp.includes(`font-src data: ${htmlOrigin}`), csp);
    assert.ok(csp.includes(`connect-src ${htmlOrigin}`), csp);
    assert.ok(csp.includes("'wasm-unsafe-eval'"), csp);
    assert.equal(csp.includes("https:"), false, csp);

    const csvRes = await fetch(info.htmlUrl.replace(/doc#slide-4$/, "data.csv"));
    assert.equal(csvRes.status, 200);
    assert.equal(csvRes.headers.get("access-control-allow-origin"), "*");
    assert.match(csvRes.headers.get("content-type") ?? "", /text\/csv/);

    const woffRes = await fetch(info.htmlUrl.replace(/doc#slide-4$/, "fonts/f.woff2"));
    assert.equal(woffRes.headers.get("content-type"), "font/woff2");
    const wasmRes = await fetch(info.htmlUrl.replace(/doc#slide-4$/, "pkg/m.wasm"));
    assert.equal(wasmRes.headers.get("content-type"), "application/wasm");

    // Viewer page focuses iframe on load and keeps #error hidden despite refused assets
    const page = await headless(s1.url);
    try {
      const state = await settled(page, s1.url);
      assert.equal(state.status, "ready");
      const ui = await page.evaluate(`({
        activeTag: document.activeElement?.tagName,
        errorHidden: document.getElementById("error").hidden,
        frameHash: document.querySelector("iframe")?.getAttribute("src")?.endsWith("#slide-4"),
      })`);
      assert.deepEqual(ui, { activeTag: "IFRAME", errorHidden: true, frameHash: true });
    } finally {
      await page.close();
    }
  } finally {
    s1.close();
  }

  // Invalid hash is dropped and --allow-net enables https: only while preserving opaque sandbox
  const s2 = await serve(sample("sandbox-probe.html"), { allowNet: true, hash: "javascript:bad" });
  try {
    const info2 = await (await fetch(`${s2.url}info.json`)).json();
    assert.ok(info2.htmlUrl.endsWith("/doc"), info2.htmlUrl);
    const csp2 = (await fetch(info2.htmlUrl)).headers.get("content-security-policy") ?? "";
    assert.match(csp2, /sandbox allow-scripts/);
    assert.match(csp2, /script-src 'unsafe-inline' https:/);
    assert.match(csp2, /connect-src https:/);
    assert.match(csp2, /worker-src blob:/);
    assert.equal(/\bhttp:(?!\/\/)/.test(csp2), false, "plain http: scheme must never be opened");
  } finally {
    s2.close();
  }
});
