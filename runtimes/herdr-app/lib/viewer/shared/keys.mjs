// Map GPUI KeyEvent payloads to Chromium CDP Input.dispatchKeyEvent parameters.

const SPECIAL = {
  left: ["ArrowLeft", "ArrowLeft", 37],
  arrowleft: ["ArrowLeft", "ArrowLeft", 37],
  right: ["ArrowRight", "ArrowRight", 39],
  arrowright: ["ArrowRight", "ArrowRight", 39],
  up: ["ArrowUp", "ArrowUp", 38],
  arrowup: ["ArrowUp", "ArrowUp", 38],
  down: ["ArrowDown", "ArrowDown", 40],
  arrowdown: ["ArrowDown", "ArrowDown", 40],
  space: [" ", "Space", 32, " "],
  " ": [" ", "Space", 32, " "],
  enter: ["Enter", "Enter", 13, "\r"],
  return: ["Enter", "Enter", 13, "\r"],
  escape: ["Escape", "Escape", 27],
  esc: ["Escape", "Escape", 27],
  backspace: ["Backspace", "Backspace", 8],
  tab: ["Tab", "Tab", 9],
  home: ["Home", "Home", 36],
  end: ["End", "End", 35],
  pageup: ["PageUp", "PageUp", 33],
  pagedown: ["PageDown", "PageDown", 34],
  delete: ["Delete", "Delete", 46],
};

for (let i = 1; i <= 12; i++) SPECIAL[`f${i}`] = [`F${i}`, `F${i}`, 111 + i];

export const cdpModifiers = (m = {}) =>
  (m.alt ? 1 : 0) | (m.control ? 2 : 0) | (m.platform ? 4 : 0) | (m.shift ? 8 : 0);

function codeForChar(ch) {
  if (/^[a-z]$/i.test(ch)) return `Key${ch.toUpperCase()}`;
  if (/^[0-9]$/.test(ch)) return `Digit${ch}`;
  return "";
}

export function mapGpuiKeyToCdp({ type = "keyDown", key = "", keyChar = "", mods = {}, isHeld = false } = {}) {
  const eventType = type === "keyUp" ? "keyUp" : "keyDown";
  const rawKey = String(key ?? "");
  const rawChar = typeof keyChar === "string" ? keyChar : "";
  const lower = rawKey.toLowerCase();
  const modifiers = cdpModifiers(mods);
  const spec = SPECIAL[lower];

  if (spec) {
    const [k, code, vk, txt] = spec;
    const ev = { type: eventType, key: k, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers };
    if (eventType === "keyDown") {
      if (isHeld) ev.autoRepeat = true;
      if (txt && !(modifiers & (2 | 4))) { ev.text = txt; ev.unmodifiedText = txt; }
    }
    return [ev];
  }

  const ch = rawChar || (rawKey.length === 1 ? rawKey : "");
  if (!ch) return [];
  const vk = ch.toUpperCase().charCodeAt(0);
  const code = codeForChar(rawKey.length === 1 ? rawKey : ch);
  const ev = { type: eventType, key: ch, ...(code ? { code } : {}), windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers };
  if (eventType === "keyDown") {
    if (isHeld) ev.autoRepeat = true;
    if (!(modifiers & (2 | 4))) { ev.text = ch; ev.unmodifiedText = ch; }
  }
  return [ev];
}

export function navKeyEvents(dir) {
  const key = dir === "prev" ? "left" : dir === "next" ? "right" : null;
  if (!key) return [];
  return [...mapGpuiKeyToCdp({ type: "keyDown", key }), ...mapGpuiKeyToCdp({ type: "keyUp", key })];
}
