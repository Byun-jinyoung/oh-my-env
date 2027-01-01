// node --test viewer/shared/pane-layout.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  findOwnAndSiblingPane,
  oppositeResizeDir,
  planViewerLayout,
} from "./pane-layout.mjs";

test("portrait narrow window with 16:9 content recommends flipping from right to down", () => {
  const plan = planViewerLayout({
    paneW: 579,
    paneH: 1572,
    splitDir: "right",
    contentAspect: 16 / 9,
    toolbarH: 30,
    allowFlip: true,
  });
  assert.equal(plan.shouldFlip, true);
  assert.equal(plan.flipTo, "down");
  assert.equal(plan.resizeDir, null);
  assert.equal(plan.resizePx, 0);
  assert.ok(plan.downArea > plan.rightArea * 1.15);
});

test("after flipping to down, resizes height cleanly to minimize empty space", () => {
  const plan = planViewerLayout({
    paneW: 1158,
    paneH: 786,
    splitDir: "down",
    contentAspect: 16 / 9,
    toolbarH: 30,
    allowFlip: false,
  });
  assert.equal(plan.shouldFlip, false);
  assert.equal(plan.flipTo, "down");
  // 1158 / (16/9) + 30 = 651.375 + 30 = 681
  assert.equal(plan.targetPx, 681);
  assert.equal(plan.resizeDir, "down");
  assert.equal(plan.resizePx, 105);
});

test("wide desktop window stays right and widens viewer toward 65% cap", () => {
  const plan = planViewerLayout({
    paneW: 1100,
    paneH: 1000,
    splitDir: "right",
    contentAspect: 16 / 9,
    toolbarH: 30,
    allowFlip: true,
  });
  assert.equal(plan.shouldFlip, false);
  assert.equal(plan.flipTo, "right");
  // estTabW = 2200, desired = (1000-30)*16/9 = 1724, capped at 2200*0.65 = 1430
  assert.equal(plan.targetPx, 1430);
  assert.equal(plan.resizeDir, "left");
  assert.equal(plan.resizePx, 330);
});

test("portrait A4 PDF on portrait window stays right and widens within cap", () => {
  const plan = planViewerLayout({
    paneW: 579,
    paneH: 1572,
    splitDir: "right",
    contentAspect: 0.707,
    toolbarH: 42,
    allowFlip: true,
  });
  assert.equal(plan.shouldFlip, false);
  assert.equal(plan.flipTo, "right");
  // estTabW = 1158, capped at 1158*0.65 = 753
  assert.equal(plan.targetPx, 753);
  assert.equal(plan.resizeDir, "left");
  assert.equal(plan.resizePx, 174);
});

test("invertSign flips resizeDir and deltas below threshold skip resize", () => {
  const inverted = planViewerLayout({
    paneW: 1158,
    paneH: 786,
    splitDir: "down",
    contentAspect: 16 / 9,
    toolbarH: 30,
    allowFlip: false,
    invertSign: true,
  });
  assert.equal(inverted.resizeDir, "up");
  assert.equal(inverted.resizePx, 105);
  assert.equal(oppositeResizeDir("left"), "right");
  assert.equal(oppositeResizeDir("up"), "down");

  const small = planViewerLayout({
    paneW: 1158,
    paneH: 695,
    splitDir: "down",
    contentAspect: 16 / 9,
    toolbarH: 30,
    allowFlip: false,
  });
  assert.equal(small.resizeDir, null);
  assert.equal(small.resizePx, 0);
});

test("findOwnAndSiblingPane stays strictly within the tab", () => {
  const allPanes = [
    { pane: "p-term-a", terminal: "m1/t1", tab: "tb-a", focused: false },
    { pane: "p-html-a", terminal: null, mod: "viewer-html", tab: "tb-a", focused: false },
    { pane: "p-term-b", terminal: "m2/t2", tab: "tb-b", focused: true },
    { pane: "p-html-b", terminal: null, mod: "viewer-html", tab: "tb-b", focused: false },
  ];
  assert.deepEqual(
    findOwnAndSiblingPane(allPanes, "viewer-html", { sourceTab: "tb-b", sourcePane: "p-term-b" }),
    { ownPane: "p-html-b", siblingPane: "p-term-b", tab: "tb-b" },
  );
  assert.deepEqual(
    findOwnAndSiblingPane(allPanes, "viewer-html", { sourceTab: "tb-a", sourcePane: "p-term-b" }),
    { ownPane: "p-html-a", siblingPane: "p-term-a", tab: "tb-a" },
  );
});

test("layout.js copies are byte-identical to pane-layout.mjs and free of Node/timer/personal paths", () => {
  const canonical = readFileSync(new URL("./pane-layout.mjs", import.meta.url), "utf8");
  assert.equal(/from\s+["']node:/.test(canonical), false);
  assert.equal(/\bsetTimeout\b/.test(canonical), false);
  assert.equal(/\/Users\//.test(canonical), false);
  for (const rel of ["../html/mod/layout.js", "../image/mod/layout.js", "../3d/mod/layout.js"]) {
    const copy = readFileSync(new URL(rel, import.meta.url), "utf8");
    assert.equal(copy, canonical, `${rel} drifted from viewer/shared/pane-layout.mjs`);
  }
});

test("a viewer that knows its tab is never found in another one", () => {
  const panes = [{ pane: "vb", mod: "viewer-html", tab: "tb-b", focused: true }, { pane: "term-b", tab: "tb-b", terminal: "t2" },
    { pane: "term-a", tab: "tb-a", terminal: "t1" }];
  const found = findOwnAndSiblingPane(panes, "viewer-html", { sourceTab: "tb-a", sourcePane: "term-a" });
  assert.equal(found.ownPane, null);
  assert.equal(findOwnAndSiblingPane(panes, "viewer-html", {}).ownPane, "vb", "one without a tab is still found");
});
