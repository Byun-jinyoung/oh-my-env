import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { acquireChromeSlot, readChromeSlots, releaseChromeSlot, touchChromeSlot } from "./cdp-registry.mjs";

test("cdp-registry enforces VIEWER_MAX_CHROME LRU eviction, prunes dead PIDs, and guards symlinks", async (t) => {
  const appHome = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-cdp-reg-"));
  t.after(() => rmSync(appHome, { recursive: true, force: true }));

  const slept = [];
  const sendSleep = async (slot) => {
    slept.push(slot.subdir);
    return { ok: true };
  };

  // maxChrome = 1: acquiring "html" while "3d" is active evicts "3d".
  await acquireChromeSlot({ appHome, subdir: "3d", port: 41001, pid: process.pid, maxChrome: 1, now: 1000, sendSleep });
  const r1 = await acquireChromeSlot({ appHome, subdir: "html", port: 41002, pid: process.pid, maxChrome: 1, now: 2000, sendSleep });
  assert.deepEqual(r1.evicted, ["3d"]);
  assert.deepEqual(slept, ["3d"]);

  const slotsFile = join(appHome, "viewer-cache/chrome-slots.json");
  assert.equal(statSync(slotsFile).mode & 0o777, 0o600);
  assert.deepEqual(Object.keys(readChromeSlots(appHome)), ["html"]);

  // maxChrome = 2: touch "3d" so "html" becomes LRU victim when "extra" arrives.
  slept.length = 0;
  await acquireChromeSlot({ appHome, subdir: "3d", port: 41001, pid: process.pid, maxChrome: 2, now: 2500, sendSleep });
  touchChromeSlot({ appHome, subdir: "3d", port: 41001, pid: process.pid, now: 3500 });
  const r2 = await acquireChromeSlot({ appHome, subdir: "extra", port: 41003, pid: process.pid, maxChrome: 2, now: 4000, sendSleep });
  assert.deepEqual(r2.evicted, ["html"]);
  assert.deepEqual(slept, ["html"]);

  // Dead PID slot is pruned without invoking sendSleep.
  slept.length = 0;
  releaseChromeSlot({ appHome, subdir: "3d" });
  releaseChromeSlot({ appHome, subdir: "extra" });
  await acquireChromeSlot({ appHome, subdir: "dead", port: 41999, pid: 999999, maxChrome: 1, now: 5000, sendSleep });
  const r3 = await acquireChromeSlot({ appHome, subdir: "html", port: 41002, pid: process.pid, maxChrome: 1, now: 6000, sendSleep });
  assert.deepEqual(r3.evicted, []);
  assert.deepEqual(slept, []);

  // Symlinked chrome-slots.json is refused.
  rmSync(slotsFile, { force: true });
  mkdirSync(join(appHome, "outside"), { recursive: true });
  symlinkSync(join(appHome, "outside"), slotsFile);
  await assert.rejects(
    () => acquireChromeSlot({ appHome, subdir: "3d", port: 41001, pid: process.pid, maxChrome: 2, sendSleep }),
    /symlink|regular/i,
  );
});

test("an unconfirmed sleep keeps the victim tracked and refuses the new slot", async (t) => {
  const appHome = mkdtempSync(join(process.env.TMPDIR ?? tmpdir(), "herdr-cdp-cap-"));
  t.after(() => rmSync(appHome, { recursive: true, force: true }));
  const claim = (subdir, now, sendSleep) =>
    acquireChromeSlot({ appHome, subdir, port: 41000, pid: process.pid, maxChrome: 1, now, sendSleep });
  await claim("3d", 1000, async () => ({ ok: true }));

  for (const sendSleep of [async () => ({ ok: false }), async () => { throw new Error("socket timeout"); }, async () => undefined]) {
    const refused = await claim("html", 2000, sendSleep);
    assert.deepEqual([refused.ok, refused.reason, refused.evicted], [false, "chrome-cap-exhausted", []]);
    assert.deepEqual(Object.keys(readChromeSlots(appHome)), ["3d"]);
  }

  // The victim woke again while we were waiting: its "ok" no longer describes the slot we saw.
  const woke = await claim("html", 3000, async () => {
    touchChromeSlot({ appHome, subdir: "3d", port: 41000, pid: process.pid, now: 3500 });
    return { ok: true };
  });
  assert.equal(woke.ok, false);
  assert.deepEqual(Object.keys(readChromeSlots(appHome)), ["3d"]);

  const taken = await claim("html", 4000, async () => ({ ok: true }));
  assert.deepEqual([taken.ok, taken.evicted], [true, ["3d"]]);
  assert.deepEqual(Object.keys(readChromeSlots(appHome)), ["html"]);
});
