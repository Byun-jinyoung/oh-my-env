// node --test shared/assets.test.mjs     Opt-in copying of the files an HTML page links to.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, realpathSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { headless } from "./cdp.mjs";
import { fakeHc } from "./test-helpers.mjs";

const home = realpathSync(mkdtempSync(join(process.env.TMPDIR || tmpdir(), "herdr-viewer-test-")));
after(() => rmSync(home, { recursive: true, force: true }));
Object.assign(process.env, { HERDR_APP_HOME: home, VIEWER_HC: fakeHc(home) });
const { checkRef, cssRefsIn, refsIn, prepare, MAX_ASSETS } = await import("./assets.mjs");
const { serve } = await import("./server.mjs");

test("only plain relative paths below the page, of known types, are accepted", () => {
  assert.equal(checkRef("img/a.png"), "img/a.png");
  assert.equal(checkRef("./css/s.css?v=2#x"), "css/s.css");
  assert.equal(checkRef("a%20b.png"), "a b.png");
  for (const ok of ["mod.mjs", "data/t.csv", "data/t.tsv", "f/a.woff2", "f/a.woff", "f/a.ttf", "f/a.otf", "pkg/c.wasm", "favicon.ico"])
    assert.equal(checkRef(ok), ok);
  for (const bad of ["../x.png", "img/../../x.png", "%2e%2e/x.png", "img/%2E%2E/%2e%2e/x.png", "/abs.png", "http://x.org/a.png",
    "//host/a.png", "data:image/png;base64,AA", "file:///etc/a.png", "a\\b.png", "img//a.png", "x.html", "x.exe", "", "%zz.png"])
    assert.throws(() => checkRef(bad), undefined, bad);
});

test("refs are read from img, link, script, source and inline <style> url(...)", () => {
  const { refs, refused } = refsIn(`<img src="a.png"><link rel=stylesheet href='s.css'><script src=app.js></script>
    <style>@font-face{src:url("fonts/inter.woff2?v=1")} .x{background:url('data:image/png;base64,AA')} .y{clip-path:url(#c)}</style>
    <source src="v.webp"><img data-src="lazy.png"><a href="b.png">x</a><img src="../up.png"><img src="a.png">`);
  assert.deepEqual(refs, ["a.png", "s.css", "app.js", "v.webp", "fonts/inter.woff2"]);
  assert.deepEqual(refused.map((r) => r.ref), ["../up.png"]);
});

test("allowNet skips https:// refs in HTML, <style>, and linked .css while refusing http:// and escapes", async () => {
  const html = `<script src="https://cdn.example/plot.js"></script><script src="http://bad.example/x.js"></script>
    <style>@font-face{src:url("https://fonts.example/a.woff2")} .b{background:url("http://bad.example/b.png")}</style>
    <link rel="stylesheet" href="c.css"><img src="../up.png">`;
  assert.deepEqual(refsIn(html, { allowNet: false }).refused.map((r) => r.ref), [
    "https://cdn.example/plot.js", "http://bad.example/x.js", "../up.png",
    "https://fonts.example/a.woff2", "http://bad.example/b.png",
  ]);
  const allowed = refsIn(html, { allowNet: true });
  assert.deepEqual(allowed.refs, ["c.css"]);
  assert.deepEqual(allowed.refused.map((r) => r.ref), ["http://bad.example/x.js", "../up.png", "http://bad.example/b.png"]);
  assert.deepEqual(cssRefsIn('a{background:url("https://ok.example/a.png")} b{background:url("http://no.example/b.png")}', { allowNet: true }).refused.map((r) => r.ref), ["http://no.example/b.png"]);

  const cdnDir = join(home, "cdn-page");
  mkdirSync(cdnDir, { recursive: true });
  writeFileSync(join(cdnDir, "c.css"), '@font-face{src:url("https://fonts.example/f.woff2")} body{color:#111}');
  writeFileSync(join(cdnDir, "ok.html"), '<script src="https://cdn.example/plot.js"></script><link rel="stylesheet" href="c.css">');
  const pOff = await prepare({ file: join(cdnDir, "ok.html") }, { assets: true, allowNet: false });
  assert.equal(pOff.refused.length, 2);
  const pOn = await prepare({ file: join(cdnDir, "ok.html") }, { assets: true, allowNet: true });
  assert.equal(pOn.assets.has("c.css"), true);
  assert.deepEqual(pOn.refused, []);

  writeFileSync(join(cdnDir, "mixed.html"), '<script src="https://cdn.example/plot.js"></script><script src="http://plain.example/x.js"></script>');
  const pMixed = await prepare({ file: join(cdnDir, "mixed.html") }, { assets: true, allowNet: true });
  assert.deepEqual(pMixed.refused.map((r) => r.ref), ["http://plain.example/x.js"]);
});

const page = join(home, "site");
mkdirSync(join(page, "img"), { recursive: true });
mkdirSync(join(page, "css"), { recursive: true });
mkdirSync(join(page, "fonts"), { recursive: true });
writeFileSync(join(page, "img/dot.svg"), '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8"/></svg>');
writeFileSync(join(page, "fonts/f.woff2"), "w2");
writeFileSync(join(page, "data.json"), '{"v":42}');
writeFileSync(join(page, "css/s.css"), '@font-face{font-family:F;src:url("../fonts/f.woff2")} body { background: rgb(1, 2, 3); }');
writeFileSync(join(page, "app.js"), `document.body.dataset.ran = "yes";
Promise.all([
  fetch("data.json").then((r) => r.json()).then((j) => j.v === 42 ? "local-ok" : "bad", () => "local-blocked"),
  fetch("https://example.com/").then(() => "open", () => "blocked"),
]).then(([loc, ext]) => { document.body.dataset.local = loc; document.body.dataset.net = ext; });`);
writeFileSync(join(home, "secret.css"), "body { background: red; }");
symlinkSync(join(home, "secret.css"), join(page, "linked.css"));
writeFileSync(join(page, "index.html"), `<!doctype html><link rel=stylesheet href="css/s.css"><link rel=stylesheet href="linked.css">
<img id=i src="img/dot.svg"><img src="../secret.css"><script src="app.js"></script><script type="application/json" src="data.json"></script>`);

async function look(target, assets) {
  const prepared = await prepare(target, { assets });
  const server = await serve(prepared.file, prepared);
  const info = await (await fetch(new URL("info.json", server.url))).json();
  const tab = await headless(info.htmlUrl);
  try {
    let seen;
    for (let i = 0; i < 100 && !(seen = await tab.evaluate(`document.readyState === "complete" && document.body.dataset.net !== undefined
      ? [document.getElementById("i").naturalWidth, getComputedStyle(document.body).backgroundColor, document.body.dataset.ran, document.body.dataset.local, document.body.dataset.net] : null`)); i++)
      await new Promise((r) => setTimeout(r, 100));
    return { seen, refused: info.refused.map((r) => r.ref), hasFont: Boolean(prepared.assets?.has("fonts/f.woff2")) };
  } finally { await tab.close(); server.close(); }
}

test("linked files (incl. CSS url() fonts & local JSON fetch) load when asked; external net stays shut", async () => {
  const on = await look({ file: join(page, "index.html") }, true);
  assert.deepEqual(on.seen, [8, "rgb(1, 2, 3)", "yes", "local-ok", "blocked"]);
  assert.equal(on.hasFont, true);
  assert.deepEqual(on.refused.sort(), ["../secret.css", "linked.css"]);
  const off = await look({ file: join(page, "index.html") }, false);
  assert.equal(off.seen, null); // no script, so nothing reports back
});

test("the same page from another machine", async () => {
  const far = await look({ machine: "lab", path: join(page, "index.html"), cwd: null }, true);
  assert.deepEqual(far.seen, [8, "rgb(1, 2, 3)", "yes", "local-ok", "blocked"]);
  assert.equal(far.hasFont, true);
  assert.deepEqual(far.refused.sort(), ["../secret.css", "linked.css"]);
});

test("at most 50 files and 16 MiB", async () => {
  const many = join(home, "many");
  mkdirSync(many);
  const names = Array.from({ length: MAX_ASSETS + 1 }, (_, i) => `f${i}.css`);
  for (const n of names) writeFileSync(join(many, n), "");
  writeFileSync(join(many, "big1.js"), Buffer.alloc(9 << 20));
  writeFileSync(join(many, "big2.js"), Buffer.alloc(9 << 20));
  writeFileSync(join(many, "a.html"), `<script src="big1.js"></script><script src="big2.js"></script>${names.map((n) => `<link href="${n}">`).join("")}`);
  for (const target of [{ file: join(many, "a.html") }, { machine: "lab", path: join(many, "a.html"), cwd: null }]) {
    const { assets, refused } = await prepare(target, { assets: true });
    assert.equal(assets.size, 50);
    assert.ok(!assets.has("big2.js") && !assets.has("f50.css"));
    assert.match(refused.find((r) => r.ref === "big2.js").why, /16 MiB/);
    assert.match(refused.find((r) => r.ref === "f50.css").why, /50 files/);
  }
  writeFileSync(join(many, "huge.html"), Buffer.alloc(17 << 20, 32));
  const huge = await prepare({ file: join(many, "huge.html") }, { assets: true });
  assert.deepEqual([huge.assets.size, huge.refused[0]?.why], [0, "over 16 MiB, so its linked files were not read"]);
});

test("what is served is what was checked: later swaps on disk change nothing", async () => {
  const dir = join(home, "swap");
  mkdirSync(join(dir, "img"), { recursive: true });
  writeFileSync(join(dir, "s.css"), "a{}");
  writeFileSync(join(dir, "img/p.png"), "png");
  writeFileSync(join(dir, "i.html"), '<link href="s.css"><img src="img/p.png">');
  const prepared = await prepare({ file: join(dir, "i.html") }, { assets: true });
  rmSync(join(dir, "s.css"));
  symlinkSync(join(home, "secret.css"), join(dir, "s.css")); // file swapped for a link
  renameSync(join(dir, "img"), join(dir, "img-old"));
  writeFileSync(join(home, "p.png"), "outside");
  symlinkSync(home, join(dir, "img")); // folder swapped for a link to a folder that has a p.png
  const server = await serve(prepared.file, prepared);
  try {
    const { htmlUrl } = await (await fetch(new URL("info.json", server.url))).json();
    const text = async (rel) => (await fetch(htmlUrl.replace(/doc$/, rel))).text();
    assert.deepEqual([await text("s.css"), await text("img/p.png")], ["a{}", "png"]);
  } finally { server.close(); }
  // and a page prepared after the swap refuses both
  const after = await prepare({ file: join(dir, "i.html") }, { assets: true });
  assert.deepEqual([after.assets.size, after.refused.map((r) => r.why)], [0, ["linked files are not copied", "linked files are not copied"]]);
});

test("remote HTML --assets under a tight cache cap never evicts its own HTML before serve()", () => {
  const tightHome = realpathSync(mkdtempSync(join(process.env.TMPDIR || tmpdir(), "herdr-viewer-tight-")));
  try {
    const script = `
      const { prepare } = await import("./viewer/shared/assets.mjs");
      const { serve } = await import("./viewer/shared/server.mjs");
      const target = { machine: "lab", path: ${JSON.stringify(join(page, "index.html"))}, cwd: null };
      const prepared = await prepare(target, { assets: true });
      const server = await serve(prepared.file, prepared);
      try {
        const info = await (await fetch(new URL("info.json", server.url))).json();
        const doc = await (await fetch(info.htmlUrl)).text();
        const js = await (await fetch(info.htmlUrl.replace(/doc$/, "app.js"))).text();
        console.log(JSON.stringify({ ok: doc.includes("img/dot.svg") && js.includes("dataset.ran"), assets: prepared.assets.size }));
      } finally {
        server.close();
      }
    `;
    const out = execFileSync(process.execPath, ["--input-type=module", "-e", script], {
      cwd: join(import.meta.dirname, "../.."),
      env: { ...process.env, HERDR_APP_HOME: tightHome, VIEWER_HC: fakeHc(tightHome), VIEWER_CACHE_MAX_MB: "0.0004" },
      encoding: "utf8",
    });
    assert.deepEqual(JSON.parse(out.trim()), { ok: true, assets: 5 });
  } finally {
    rmSync(tightHome, { recursive: true, force: true });
  }
});
