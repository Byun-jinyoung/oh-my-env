import assert from "node:assert/strict";
import test from "node:test";
import { cdpModifiers, mapGpuiKeyToCdp, navKeyEvents } from "./keys.mjs";

test("cdpModifiers packs alt/control/platform/shift bitmask", () => {
  assert.equal(cdpModifiers({}), 0);
  assert.equal(cdpModifiers({ alt: true, shift: true }), 1 | 8);
  assert.equal(cdpModifiers({ control: true, platform: true }), 2 | 4);
});

test("mapGpuiKeyToCdp maps navigation, space, enter, and printable text for keyDown/keyUp", () => {
  const right = mapGpuiKeyToCdp({ type: "keyDown", key: "right" });
  assert.equal(right.length, 1);
  assert.equal(right[0].type, "keyDown");
  assert.equal(right[0].key, "ArrowRight");
  assert.equal(right[0].code, "ArrowRight");
  assert.equal(right[0].windowsVirtualKeyCode, 39);

  const space = mapGpuiKeyToCdp({ type: "keyDown", key: "space", keyChar: " " });
  assert.equal(space[0].key, " ");
  assert.equal(space[0].code, "Space");
  assert.equal(space[0].text, " ");
  assert.equal(space[0].windowsVirtualKeyCode, 32);

  const home = mapGpuiKeyToCdp({ type: "keyDown", key: "home" });
  assert.equal(home[0].key, "Home");
  assert.equal(home[0].windowsVirtualKeyCode, 36);

  const end = mapGpuiKeyToCdp({ type: "keyDown", key: "end" });
  assert.equal(end[0].key, "End");
  assert.equal(end[0].windowsVirtualKeyCode, 35);

  const typed = mapGpuiKeyToCdp({ type: "keyDown", key: "a", keyChar: "A", mods: { shift: true } });
  assert.equal(typed[0].key, "A");
  assert.equal(typed[0].code, "KeyA");
  assert.equal(typed[0].text, "A");
  assert.equal(typed[0].modifiers, 8);

  const up = mapGpuiKeyToCdp({ type: "keyUp", key: "a", keyChar: "a" });
  assert.equal(up[0].type, "keyUp");
  assert.equal(up[0].text, undefined);

  assert.deepEqual(mapGpuiKeyToCdp({ type: "keyDown", key: "", keyChar: "" }), []);
});

test("navKeyEvents produces ArrowLeft/ArrowRight keyDown+keyUp pairs", () => {
  const prev = navKeyEvents("prev");
  assert.deepEqual(prev.map((e) => [e.type, e.key]), [["keyDown", "ArrowLeft"], ["keyUp", "ArrowLeft"]]);
  const next = navKeyEvents("next");
  assert.deepEqual(next.map((e) => [e.type, e.key]), [["keyDown", "ArrowRight"], ["keyUp", "ArrowRight"]]);
  assert.deepEqual(navKeyEvents("other"), []);
});
