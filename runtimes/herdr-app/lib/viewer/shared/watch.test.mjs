import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { createFileWatcher } from "./watch.mjs";

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

test("createFileWatcher detects local direct and atomic-rename saves with debounce and stops on close", async () => {
  const dir = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-watch-local-"));
  const file = join(dir, "slides.html");
  writeFileSync(file, "<h1>v1</h1>");
  let hits = 0;
  const watcher = createFileWatcher({ target: { file }, onChange: () => { hits += 1; }, debounceMs: 60 });
  try {
    await wait(50);
    // Atomic rename (like oma slide or editors writing temp -> rename).
    const tmp = join(dir, ".slides.tmp");
    writeFileSync(tmp, "<h1>v2 atomic</h1>");
    renameSync(tmp, file);
    for (let i = 0; i < 30 && hits === 0; i++) await wait(25);
    assert.equal(hits, 1);

    // Rapid burst debounces into one callback.
    writeFileSync(file, "<h1>v3a</h1>");
    writeFileSync(file, "<h1>v3b longer</h1>");
    for (let i = 0; i < 30 && hits < 2; i++) await wait(25);
    await wait(120);
    assert.equal(hits, 2);

    watcher.close();
    writeFileSync(file, "<h1>v4 after close</h1>");
    await wait(150);
    assert.equal(hits, 2);
  } finally {
    watcher.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test("createFileWatcher polls remote stat single-flight, honors isPaused, and triggers only on change", async () => {
  let seq = 0, calls = 0, hits = 0, paused = false;
  const states = [
    { path: "/r/a.html", size: 100, mtimeNs: "1000" },
    { path: "/r/a.html", size: 100, mtimeNs: "1000" },
    { path: "/r/a.html", size: 120, mtimeNs: "2000" },
    { path: "/r/a.html", size: 120, mtimeNs: "2000" },
  ];
  const watcher = createFileWatcher({
    target: { machine: "lcdd-local", path: "/r/a.html" },
    onChange: () => { hits += 1; },
    remotePollMs: 40,
    isPaused: () => paused,
    statRemoteFn: async () => {
      calls += 1;
      return states[Math.min(seq++, states.length - 1)];
    },
  });
  try {
    for (let i = 0; i < 30 && hits === 0; i++) await wait(25);
    assert.equal(hits, 1);
    paused = true;
    const beforePauseCalls = calls;
    await wait(120);
    assert.equal(calls, beforePauseCalls);
  } finally {
    watcher.close();
  }
});

test("createFileWatcher watches linked extraFiles including subdirectories", async () => {
  const dir = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-watch-assets-"));
  const file = join(dir, "index.html");
  const cssDir = join(dir, "css");
  mkdirSync(cssDir);
  const css = join(cssDir, "theme.css");
  writeFileSync(file, '<link rel="stylesheet" href="css/theme.css">');
  writeFileSync(css, "body { color: #111; }");
  let hits = 0;
  const watcher = createFileWatcher({
    target: { file },
    extraFiles: ["css/theme.css"],
    onChange: () => { hits += 1; },
    debounceMs: 50,
  });
  try {
    await wait(50);
    writeFileSync(css, "body { color: #222; background: #000; }");
    for (let i = 0; i < 30 && hits === 0; i++) await wait(25);
    assert.equal(hits, 1);
  } finally {
    watcher.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test("createFileWatcher backs off remote stat errors exponentially up to maxBackoffMs and resets on recovery", async () => {
  const stamps = [];
  let failMode = true;
  let hits = 0;
  let rev = 1;
  const watcher = createFileWatcher({
    target: { machine: "lcdd-local", path: "/r/backoff.html" },
    onChange: () => { hits += 1; },
    remotePollMs: 30,
    maxBackoffMs: 240,
    statRemoteFn: async () => {
      stamps.push(Date.now());
      if (failMode) throw new Error("ssh transient timeout");
      return { path: "/r/backoff.html", size: 100 + rev, mtimeNs: String(1000 + rev++) };
    },
  });
  try {
    // Allow 3 failing probes: intervals should grow (30 -> 60 -> 120ms), far fewer calls than fixed 30ms (~9 calls in 260ms).
    await wait(250);
    assert.ok(stamps.length >= 3 && stamps.length <= 5, `expected backoff call count 3..5, got ${stamps.length}`);
    const firstGap = stamps[1] - stamps[0];
    const laterGap = stamps[stamps.length - 1] - stamps[stamps.length - 2];
    assert.ok(laterGap > firstGap + 30, `expected laterGap (${laterGap}ms) > firstGap (${firstGap}ms) + 30`);

    // Recover: next probe succeeds and resets interval back to 30ms so change fires quickly.
    failMode = false;
    for (let i = 0; i < 30 && hits === 0; i++) await wait(25);
    assert.ok(hits >= 1);
  } finally {
    watcher.close();
  }
});
