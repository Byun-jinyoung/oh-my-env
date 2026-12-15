import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import * as cacheMod from "./cache.mjs";
const { CACHE_SUBDIRS, STALE_TMP_MS, cacheDir, prune, pruneAll } = cacheMod;

const hex = (ch, len = 64) => ch.repeat(len);

function writeAged(file, bytes, mtimeMs) {
  fs.writeFileSync(file, Buffer.alloc(bytes, 0x41));
  const t = new Date(mtimeMs);
  fs.utimesSync(file, t, t);
}

test("prune enforces per-dir byte cap, file cap, and stale dot-temp sweep without touching non-cache files or symlinks", () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "viewer-cache-test-"));
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), "viewer-cache-out-"));
  try {
    const dir = cacheDir("image", home);
    const now = Date.now();
    const fOld = `${hex("1")}.png`;
    const fMid = `${hex("2")}.png`;
    const fNew = `${hex("3")}.png`;
    writeAged(path.join(dir, fOld), 100, now - 60_000);
    writeAged(path.join(dir, fMid), 100, now - 30_000);
    writeAged(path.join(dir, fNew), 100, now - 5_000);

    // Protected files: target.json, fresh dot-temp, stale dot-temp, symlink matching OURS
    fs.writeFileSync(path.join(dir, "target.json"), '{"path":"x.png"}\n');
    const freshTmp = `.${hex("a", 16)}.png`;
    const staleTmp = `.${hex("b", 16)}.png`;
    writeAged(path.join(dir, freshTmp), 50, now - 60_000);
    writeAged(path.join(dir, staleTmp), 50, now - STALE_TMP_MS - 60_000);
    const sentinel = path.join(outside, "keep.png");
    fs.writeFileSync(sentinel, "keep");
    const symName = `${hex("9")}.png`;
    fs.symlinkSync(sentinel, path.join(dir, symName));

    const res = prune(dir, fOld, { maxBytes: 200, maxFiles: 2, now });
    assert.equal(res.evicted, 2); // staleTmp + fMid (fOld pinned as keep, fNew kept)
    assert.equal(fs.existsSync(path.join(dir, fOld)), true);
    assert.equal(fs.existsSync(path.join(dir, fNew)), true);
    assert.equal(fs.existsSync(path.join(dir, fMid)), false);
    assert.equal(fs.existsSync(path.join(dir, staleTmp)), false);
    assert.equal(fs.existsSync(path.join(dir, freshTmp)), true);
    assert.equal(fs.existsSync(path.join(dir, "target.json")), true);
    assert.equal(fs.lstatSync(path.join(dir, symName)).isSymbolicLink(), true);
    assert.equal(fs.readFileSync(sentinel, "utf8"), "keep");
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
    fs.rmSync(outside, { recursive: true, force: true });
  }
});

test("pruneAll enforces cross-subdir global LRU cap and strictly never touches viewer-cache/3d/", () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "viewer-cache-all-"));
  try {
    const remoteDir = cacheDir("remote", home);
    const pymolDir = cacheDir("pymol", home);
    const imageDir = cacheDir("image", home);
    const d3 = cacheDir("3d", home);
    const htmlDir = cacheDir("html", home);
    const now = Date.now();

    assert.equal(CACHE_SUBDIRS.includes("3d"), false);
    assert.equal(CACHE_SUBDIRS.includes("html"), false);

    const r1 = `${hex("a")}.png`;
    const p1 = `${hex("b")}.png`;
    const i1 = `${hex("c")}.png`;
    writeAged(path.join(remoteDir, r1), 100, now - 30_000); // oldest overall -> evicted
    writeAged(path.join(pymolDir, p1), 100, now - 20_000);  // kept
    writeAged(path.join(imageDir, i1), 100, now - 10_000);  // newest -> kept
    fs.writeFileSync(path.join(imageDir, "target.json"), "{}\n");
    fs.writeFileSync(path.join(d3, "engine.json"), '{"pid":1}\n');
    fs.writeFileSync(path.join(d3, "f1.jpg"), Buffer.alloc(500, 0xff));
    fs.writeFileSync(path.join(htmlDir, "engine.json"), '{"pid":2}\n');
    fs.writeFileSync(path.join(htmlDir, "f1.jpg"), Buffer.alloc(500, 0xff));

    assert.equal("cacheStats" in cacheMod, false, "unused cacheStats export must be removed");

    const res = pruneAll({ home, keepRel: `image/${i1}`, maxTotalBytes: 200, maxSubdirBytes: 500, now });
    assert.equal(res.evicted, 1);
    assert.equal(res.remainingBytes, 200);
    assert.equal(res.remainingFiles, 2);
    assert.equal(fs.existsSync(path.join(remoteDir, r1)), false);
    assert.equal(fs.existsSync(path.join(pymolDir, p1)), true);
    assert.equal(fs.existsSync(path.join(imageDir, i1)), true);
    // Hard invariants: 3d/ and target.json completely untouched
    assert.equal(fs.existsSync(path.join(imageDir, "target.json")), true);
    assert.equal(fs.existsSync(path.join(d3, "engine.json")), true);
    assert.equal(fs.existsSync(path.join(d3, "f1.jpg")), true);
    assert.equal(fs.existsSync(path.join(htmlDir, "engine.json")), true);
    assert.equal(fs.existsSync(path.join(htmlDir, "f1.jpg")), true);

    // keepRels protects an older parent entry alongside a newly added entry under a tight cap
    const copiesDir = cacheDir("copies", home);
    const parentHtml = `${hex("0", 16)}-${hex("d")}.html`;
    const newerAsset = `${hex("1", 16)}-${hex("e")}.js`;
    writeAged(path.join(copiesDir, parentHtml), 100, now - 50_000); // oldest of all!
    writeAged(path.join(copiesDir, newerAsset), 100, now - 1_000);
    const res2 = pruneAll({
      home,
      keepRel: `copies/${newerAsset}`,
      keepRels: [`copies/${parentHtml}`],
      maxTotalBytes: 200,
      maxSubdirBytes: 200,
      now,
    });
    assert.equal(res2.remainingBytes, 200);
    assert.equal(fs.existsSync(path.join(copiesDir, parentHtml)), true);
    assert.equal(fs.existsSync(path.join(copiesDir, newerAsset)), true);
    assert.equal(fs.existsSync(path.join(pymolDir, p1)), false);
    assert.equal(fs.existsSync(path.join(imageDir, i1)), false);
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
  }
});
