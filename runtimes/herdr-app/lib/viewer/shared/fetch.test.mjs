// node --test shared/fetch.test.mjs     viewer-fetch, the frozen contract the image mod calls through exec().
import assert from "node:assert/strict";
import { execFile, execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, symlinkSync, utimesSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";
import { fakeHc } from "./test-helpers.mjs";

const home = realpathSync(mkdtempSync(join(process.env.TMPDIR ?? "/tmp", "herdr-viewer-test-")));
after(() => rmSync(home, { recursive: true, force: true }));
const env = { ...process.env, HERDR_APP_HOME: home, VIEWER_HC: fakeHc(home) };
const run = (...args) => new Promise((ok) => execFile(fileURLToPath(new URL("viewer-fetch", import.meta.url)), args, { env },
  (e, stdout) => ok({ code: e?.code ?? 0, lines: stdout.trim().split("\n").length, out: JSON.parse(stdout) })));
const sha = (file) => createHash("sha256").update(readFileSync(file)).digest("hex");

const HEIC = "/System/Library/Desktop Pictures/iMac Blue.heic"; // ships with macOS: 6016 x 6016
const files = join(home, "files");
mkdirSync(files);
const sips = (...a) => execFileSync("/usr/bin/sips", a, { stdio: "ignore" });
sips("-s", "format", "png", "-Z", "300", HEIC, "--out", join(files, "x.png"));
sips("-s", "format", "bmp", join(files, "x.png"), "--out", join(files, "x.bmp"));
sips("-s", "format", "tiff", join(files, "x.png"), "--out", join(files, "x.tiff"));
writeFileSync(join(files, "a.svg"), '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"/>');
writeFileSync(join(files, "notes.txt"), "text");
const KEYS = ["ok", "file", "rel", "name", "kind", "format", "width", "height", "bytes", "sha256", "cached"];

test("contract: one JSON line, a hashed path under the chosen subdir, sizes, and cached on repeat", async () => {
  const first = await run("--cache-subdir", "image", join(files, "x.png"));
  assert.equal(first.code, 0);
  assert.equal(first.lines, 1);
  assert.deepEqual(Object.keys(first.out), KEYS);
  const { out } = first;
  assert.match(out.rel, /^viewer-cache\/image\/[0-9a-f]{64}\.png$/);
  assert.equal(out.file, join(home, out.rel));
  assert.equal(out.sha256, sha(out.file));
  assert.equal(out.rel, `viewer-cache/image/${out.sha256}.png`);
  assert.deepEqual([out.name, out.kind, out.format, out.width, out.height, out.cached], ["x.png", "image", "png", 300, 300, false]);
  assert.deepEqual((await run("--cache-subdir", "image", join(files, "x.png"))).out, { ...out, cached: true });
});

test("HEIC, TIFF and BMP become PNG, and big images are scaled down to --max-px", async () => {
  const big = (await run("--cache-subdir", "image", HEIC)).out;
  assert.deepEqual([big.format, big.width, big.height], ["png", 4096, 4096]);
  assert.deepEqual([(await run("--max-px", "512", HEIC)).out.width], [512]);
  for (const f of ["x.bmp", "x.tiff"]) {
    const { out } = await run(join(files, f));
    assert.deepEqual([out.format, out.kind, out.width], ["png", "image", 300], f);
    assert.match(out.rel, /^viewer-cache\/remote\/[0-9a-f]{64}\.png$/); // the default subdir
  }
  assert.deepEqual(((o) => [o.format, o.width, o.height])((await run(join(files, "a.svg"))).out), ["svg", 40, 20]);
});

test("structures pass through byte for byte, without sizes", async () => {
  const cif = fileURLToPath(new URL("samples/1tii.cif", import.meta.url));
  const { out } = await run(cif);
  assert.deepEqual([out.kind, out.format, out.width, out.height, out.bytes, out.sha256], ["mmcif", "cif", null, null, readFileSync(cif).length, sha(cif)]);
});

test("machine:path is copied over hc first", async () => {
  const { code, out } = await run("--cache-subdir", "image", `lab:${join(files, "x.bmp")}`);
  assert.equal(code, 0);
  assert.deepEqual([out.name, out.format, out.width], ["lab:x.bmp", "png", 300]);
  assert.equal((await run("--on", "lab", "--cwd", files, "x.png")).out.name, "lab:x.png");
});

test("every failure is one JSON line and exit 1", async () => {
  for (const args of [[join(files, "none.png")], [join(files, "notes.txt")], ["--cache-subdir", "../x", join(files, "x.png")],
    ["--max-px", "0", join(files, "x.png")], ["--max-px", "a", join(files, "x.png")], [], ["--nope", "x.png"]]) {
    const r = await run(...args);
    assert.deepEqual([r.code, r.lines, r.out.ok, typeof r.out.error], [1, 1, false, "string"], args.join(" "));
  }
  assert.ok(!existsSync(join(home, "x")));
});

// In this process only: a `sips` that hangs, to prove the deadline holds. The CLI runs above use the real one.
const marker = `sleep 30.${process.pid}`;
writeFileSync(join(home, "slow-sips"), `#!/bin/sh\nexec ${marker}\n`);
chmodSync(join(home, "slow-sips"), 0o700);
Object.assign(process.env, { HERDR_APP_HOME: home, VIEWER_SIPS: join(home, "slow-sips") });
const { fetchFile } = await import("./fetch.mjs");
const { prune } = await import("./cache.mjs");

test("one deadline covers the whole run, image conversion included", async () => {
  const t = Date.now();
  await assert.rejects(fetchFile({ file: join(files, "x.png") }, { deadline: Date.now() + 800 }), /too long|time allowed/);
  assert.ok(Date.now() - t < 3000);
  assert.throws(() => execFileSync("pgrep", ["-f", marker]), { status: 1 });
});

test("the cache never writes, trusts or deletes through a link", async () => {
  const outside = join(home, "outside");
  mkdirSync(outside);
  writeFileSync(join(outside, "sentinel"), "keep me");
  // a cache folder that is a link
  rmSync(join(home, "viewer-cache/pymol"), { recursive: true, force: true });
  symlinkSync(outside, join(home, "viewer-cache/pymol"));
  const r = await run("--cache-subdir", "pymol", join(files, "x.png"));
  assert.deepEqual([r.code, r.out.ok], [1, false]);
  assert.match(r.out.error, /unsafe cache folder/);
  // an entry named like the next result but pointing outside: replaced, the target untouched
  const first = (await run("--cache-subdir", "image", join(files, "a.svg"))).out;
  rmSync(first.file);
  symlinkSync(join(outside, "sentinel"), first.file);
  const again = (await run("--cache-subdir", "image", join(files, "a.svg"))).out;
  assert.deepEqual([again.cached, lstatSync(again.file).isFile()], [false, true]);
  // pruning skips names that are not ours and entries that are links
  const dir = join(home, "viewer-cache/image");
  writeFileSync(join(dir, "notes.txt"), "not ours");
  symlinkSync(join(outside, "sentinel"), join(dir, `${"0".repeat(64)}.png`));
  const old = new Date(Date.now() - 60000);
  utimesSync(join(dir, "notes.txt"), old, old);
  prune(dir, `${again.sha256}.svg`, 1);
  assert.deepEqual(readdirSync(dir).sort(), [`${"0".repeat(64)}.png`, `${again.sha256}.svg`, "notes.txt"].sort());
  assert.equal(readFileSync(join(outside, "sentinel"), "utf8"), "keep me");
});
