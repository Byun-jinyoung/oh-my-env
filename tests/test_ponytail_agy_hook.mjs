import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const HOOK = path.resolve(HERE, "../runtimes/antigravity/plugins/ponytail/hooks/agy-hook.js");

function runHook(event, stdin, env) {
  const stdout = execFileSync(process.execPath, [HOOK, event], {
    input: typeof stdin === "string" ? stdin : JSON.stringify(stdin),
    env: { ...process.env, PONYTAIL_MAP: "0", ...env },
    encoding: "utf8",
  });
  return JSON.parse(stdout);
}

test("SessionStart injects PONYTAIL MODE ACTIVE and persists session mode", () => {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "ponytail-agy-hook-"));
  try {
    const env = { HOME: scratch, XDG_CONFIG_HOME: path.join(scratch, "xdg"), PLUGIN_DATA: path.join(scratch, "data") };
    const out = runHook("SessionStart", { cwd: scratch }, env);
    const msg = out?.injectSteps?.[0]?.systemMessage?.systemMessage ?? "";
    assert.match(msg, /PONYTAIL MODE ACTIVE/i);
    assert.equal(fs.readFileSync(path.join(env.PLUGIN_DATA, "mode"), "utf8").trim(), "full");
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
});

test("PreInvocation switches /ponytail ultra, bare /ponytail, /ponytail off, and ignores non-zero turns", () => {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "ponytail-agy-hook-"));
  try {
    const env = { HOME: scratch, XDG_CONFIG_HOME: path.join(scratch, "xdg"), PLUGIN_DATA: path.join(scratch, "data") };

    const ultra = runHook("PreInvocation", { invocationNum: 0, lastUserInput: "/ponytail ultra" }, env);
    assert.match(ultra.injectSteps[0].systemMessage.systemMessage, /ultra/i);
    assert.equal(fs.readFileSync(path.join(env.PLUGIN_DATA, "mode"), "utf8").trim(), "ultra");

    const bare = runHook("PreInvocation", { invocationNum: 0, lastUserInput: "/ponytail" }, env);
    assert.equal(bare.injectSteps[0].systemMessage.systemMessage, "PONYTAIL MODE ACTIVE — current level: ultra.");

    const off = runHook("PreInvocation", { invocationNum: 0, lastUserInput: "/ponytail off" }, env);
    assert.match(off.injectSteps[0].systemMessage.systemMessage, /PONYTAIL MODE OFF/);
    assert.equal(fs.readFileSync(path.join(env.PLUGIN_DATA, "mode"), "utf8").trim(), "off");

    const laterTurn = runHook("PreInvocation", { invocationNum: 1, lastUserInput: "/ponytail ultra" }, env);
    assert.deepEqual(laterTurn, {});
    assert.equal(fs.readFileSync(path.join(env.PLUGIN_DATA, "mode"), "utf8").trim(), "off");
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
});

test("PreInvocation does not interfere with /ponytail-review and fails open on malformed JSON", () => {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "ponytail-agy-hook-"));
  try {
    const env = { HOME: scratch, XDG_CONFIG_HOME: path.join(scratch, "xdg"), PLUGIN_DATA: path.join(scratch, "data") };
    runHook("SessionStart", { cwd: scratch }, env);

    const rev = runHook("PreInvocation", { invocationNum: 0, lastUserInput: "/ponytail-review HEAD" }, env);
    assert.deepEqual(rev, {});
    assert.equal(fs.readFileSync(path.join(env.PLUGIN_DATA, "mode"), "utf8").trim(), "full");

    const bad = runHook("PreInvocation", "{not valid json", env);
    assert.deepEqual(bad, {});
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
});
