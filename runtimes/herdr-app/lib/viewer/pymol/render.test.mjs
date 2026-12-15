// node --test pymol/render.test.mjs     Headless PyMOL presets. Needs `pymol` (brew install pymol).
import assert from "node:assert/strict";
import { execFile, execFileSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";

const home = realpathSync(mkdtempSync(join(process.env.TMPDIR ?? "/tmp", "herdr-viewer-test-")));
after(() => rmSync(home, { recursive: true, force: true }));
process.env.HERDR_APP_HOME = home;
const { render } = await import("./render.mjs");
const sample = (n) => ({ file: fileURLToPath(new URL(`../shared/samples/${n}`, import.meta.url)) });
// Standard deviation of the grey levels: a blank render is close to 0.
const spread = (png) => Number(execFileSync("python3", ["-c", "import sys; from PIL import Image, ImageStat; print(ImageStat.Stat(Image.open(sys.argv[1]).convert('L')).stddev[0])", png], { encoding: "utf8" }));

test("five presets give hashed, non-blank PNGs in under 10 s each", async () => {
  const shas = [];
  for (const [preset, file, angle] of [["cartoon", "1tii.cif"], ["surface", "1tii.cif"], ["plddt", "1tii.cif"], ["pocket", "1hpv.pdb"], ["orbit90", "1tii.cif", 90], ["orbit90", "1tii.cif", -90]]) {
    const t = performance.now();
    const out = await render(sample(file), { preset, angle });
    const ms = performance.now() - t;
    assert.equal(out.ok, true, `${preset}: ${out.error}`);
    assert.match(out.rel, /^viewer-cache\/pymol\/[0-9a-f]{64}\.png$/);
    assert.deepEqual([out.kind, out.format, out.width, out.height, out.cached], ["image", "png", 1600, 1200, false]);
    assert.ok(ms < 10000, `${preset} took ${Math.round(ms)} ms`);
    assert.ok(spread(out.file) > 10, `${preset} looks blank`);
    shas.push(out.sha256);
  }
  assert.equal(new Set(shas).size, shas.length);
  assert.equal((await render(sample("1tii.cif"), { preset: "cartoon" })).cached, true);
});

test(".pml and .pse are never run, and data cannot become commands", async () => {
  const mark = join(home, "PWNED");
  for (const name of ["evil.pml", "evil.pse"]) {
    writeFileSync(join(home, name), `system touch ${mark}\n`);
    assert.match((await render({ file: join(home, name) })).error, /never run/);
  }
  writeFileSync(join(home, "evil.pdb"), `system touch ${mark}\n`); // loaded as PDB data, it has no atoms
  assert.match((await render({ file: join(home, "evil.pdb") })).error, /no atoms/);
  assert.ok(!existsSync(mark));
});

test("bad requests, a missing PyMOL and a hung PyMOL end with a message", async () => {
  assert.match((await render(sample("1tii.cif"), { preset: "pocket" })).error, /no ligand/);
  assert.match((await render(sample("1tii.cif"), { preset: "wire" })).error, /preset/);
  assert.match((await render(sample("1tii.cif"), { size: "9000x10" })).error, /size/);
  assert.match((await render(sample("1tii.cif"), { size: "640x480", pymol: "/nonexistent/pymol" })).error, /PyMOL is not installed/);
  const hang = join(home, "hang");
  const marker = `sleep 31.${process.pid}`; // unique, so no other command line matches it
  writeFileSync(hang, `#!/bin/sh\nexec ${marker}\n`);
  chmodSync(hang, 0o700);
  assert.match((await render(sample("1hpv.pdb"), { pymol: hang, timeout: 500 })).error, /longer than/);
  assert.throws(() => execFileSync("pgrep", ["-f", marker]), { status: 1 }); // exit 1: no such process
});

test("a picture counts only after a clean exit at the asked size", async () => {
  const fake = (name, body) => { const p = join(home, name); writeFileSync(p, `#!/bin/sh\neval out=\\\${$#}\n${body}\n`); chmodSync(p, 0o700); return p; };
  const small = join(home, "small.png");
  execFileSync("/usr/bin/sips", ["-s", "format", "png", "-z", "10", "10", "/System/Library/Desktop Pictures/iMac Blue.heic", "--out", small], { stdio: "ignore" });
  for (const [why, pymol] of [["cut off, then failed", fake("cut", `head -c 50 "${small}" > "$out"; exit 1`)],
    ["cut off, exit 0", fake("cut0", `head -c 50 "${small}" > "$out"`)], ["whole but wrong size", fake("wrong", `cp "${small}" "$out"`)]]) {
    const r = await render(sample("1tii.cif"), { size: "320x240", pymol });
    assert.match(r.error ?? "", /did not finish the picture/, why);
  }
  assert.deepEqual(readdirSync(join(home, "viewer-cache/pymol")).filter((n) => n.endsWith(".png") && !n.startsWith(".")).length, 6);
});

test("the render command prints one JSON line and exits 0 or 1", async () => {
  const cli = (...a) => new Promise((ok) => execFile(fileURLToPath(new URL("render", import.meta.url)), a, { env: process.env },
    (e, stdout) => ok([e?.code ?? 0, stdout.trim().split("\n").length, JSON.parse(stdout).ok])));
  assert.deepEqual(await cli("--preset", "cartoon", sample("1tii.cif").file), [0, 1, true]);
  assert.deepEqual(await cli(join(home, "evil.pml")), [1, 1, false]);
});

test("--open hands the picture to the chosen viewer and keeps stdout one JSON line", async () => {
  // A stand-in opener that writes down what it was given; it never opens a window.
  const stub = join(home, "opener.mjs"), said = join(home, "opener.json");
  writeFileSync(stub, `import { writeFileSync } from "node:fs";
writeFileSync(${JSON.stringify(said)}, JSON.stringify(process.argv.slice(2)));
console.log("opener says hi"); process.exit(Number(process.env.STUB_EXIT ?? 0));\n`);
  const cli = (env, ...a) => new Promise((ok) => execFile(fileURLToPath(new URL("render", import.meta.url)), a,
    { env: { ...process.env, VIEWER_OPENER: stub, ...env } }, (e, stdout, stderr) => ok({ code: e?.code ?? 0, lines: stdout.trim().split("\n"), stderr })));
  const plain = await cli({}, "--size", "320x240", sample("1tii.cif").file);

  const r = await cli({}, "--size", "320x240", "--open", "--allow-live", sample("1tii.cif").file);
  const out = JSON.parse(r.lines[0]);
  assert.deepEqual([r.code, r.lines.length, out.file, out.cached], [0, 1, JSON.parse(plain.lines[0]).file, true]);
  assert.deepEqual(JSON.parse(readFileSync(said, "utf8")), ["--allow-live", out.file]); // argv only; the opener's own output went to stderr
  assert.match(r.stderr, /opener says hi/);

  rmSync(said);
  await cli({}, "--size", "320x240", "--open-via", "3d", "--allow-live", sample("1tii.cif").file);
  assert.deepEqual(JSON.parse(readFileSync(said, "utf8")), ["--allow-live", out.file]);

  const failed = await cli({ STUB_EXIT: "3" }, "--size", "320x240", "--open", sample("1tii.cif").file);
  assert.deepEqual([failed.code, JSON.parse(failed.lines[0]).ok], [2, true]);
  assert.match(failed.stderr, /drawn, but not opened: the image opener failed \(exit 3\)/);

  // viewer-3d's guard runs before drawing: a link where it writes is refused, and the link's target gets nothing
  // (the live-home cases are in 3d/engine.test.mjs, against a stand-in for the real home)
  rmSync(said);
  const sentinel = join(home, "elsewhere");
  mkdirSync(sentinel);
  for (const rel of ["mods", "mods/viewer-3d", "mods/viewer-3d/main.js", "viewer-cache/3d"]) {
    const other = realpathSync(mkdtempSync(join(process.env.TMPDIR ?? "/tmp", "herdr-viewer-test-")));
    mkdirSync(join(other, rel, ".."), { recursive: true });
    symlinkSync(join(sentinel, rel.replaceAll("/", "_")), join(other, rel));
    const refused = await cli({ HERDR_APP_HOME: other }, "--open-via", "3d", sample("1tii.cif").file);
    const drawn = existsSync(join(other, "viewer-cache/pymol"));
    rmSync(other, { recursive: true, force: true });
    assert.deepEqual([refused.code, existsSync(said), drawn], [1, false, false], rel);
    assert.equal(JSON.parse(refused.lines[0]).error, `viewer-3d refused: ${rel} in HERDR_APP_HOME is a link, so it could write outside it; add --allow-live to accept`);
  }
  assert.deepEqual(readdirSync(sentinel), []);
  await cli({}, "--size", "320x240", "--open-via", "3d", sample("1tii.cif").file); // a throwaway home needs nothing
  assert.deepEqual(JSON.parse(readFileSync(said, "utf8")), [out.file]);

  rmSync(said);
  const bad = await cli({}, "--open-via", "x", sample("1tii.cif").file);
  assert.deepEqual([bad.code, bad.lines.length, JSON.parse(bad.lines[0]).error], [1, 1, "--open-via must be image or 3d"]);
  // a viewer that is not installed is refused before drawing: a size never asked for leaves no picture
  const before = readdirSync(join(home, "viewer-cache/pymol")).length;
  const missing = await cli({ VIEWER_OPENER: join(home, "none.mjs") }, "--size", "333x222", "--open-via", "3d", sample("1tii.cif").file);
  assert.deepEqual([missing.code, missing.lines.length, readdirSync(join(home, "viewer-cache/pymol")).length], [1, 1, before]);
  assert.match(JSON.parse(missing.lines[0]).error, /the 3d viewer is not installed here/);
  const notDrawn = await cli({}, "--open", join(home, "evil.pml"));
  assert.deepEqual([notDrawn.code, existsSync(said)], [1, false]); // nothing drawn, nothing opened
});

test("an opener must finish: a hung one is stopped and counts as failed", async () => {
  const { openWith } = await import("./render.mjs");
  const stub = join(home, "stays.mjs");
  writeFileSync(stub, "setTimeout(() => {}, 30000);\n");
  for (const via of ["image", "3d"]) {
    const t = Date.now(), hung = await openWith(join(home, "x.png"), via, { opener: stub, wait: 300 });
    assert.deepEqual(hung, { ok: false, error: `the ${via} opener did not finish within 0.3 s and was stopped` });
    assert.ok(Date.now() - t < 3000);
  }
  assert.throws(() => execFileSync("pgrep", ["-f", stub]), { status: 1 }); // nothing left running
  assert.deepEqual(await openWith(join(home, "x.png"), "3d", { opener: join(home, "none.mjs") }), { ok: false, error: "the 3d viewer is not installed here: viewer/3d/open.mjs is missing" });
});
