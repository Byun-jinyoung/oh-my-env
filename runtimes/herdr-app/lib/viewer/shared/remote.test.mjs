// node --test shared/remote.test.mjs
// A stand-in `hc` runs the reader on this Mac. With VIEWER_TEST_MACHINES=a,b the same checks also run on real machines,
// in a new folder under ~/.cache there, deleted afterwards.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";
import { fakeHc } from "./test-helpers.mjs";

const home = realpathSync(mkdtempSync(join(process.env.TMPDIR || tmpdir(), "herdr-viewer-test-")));
after(() => rmSync(home, { recursive: true, force: true }));
process.env.HERDR_APP_HOME = home;
const { MAX_FILE, fromLink, locate, parseTarget, remote, statRemote } = await import("./remote.mjs");
const { MAX_CACHE } = await import("./cache.mjs");
const CACHE = join(home, "viewer-cache/copies");
const sample = readFileSync(fileURLToPath(new URL("samples/1hpv.pdb", import.meta.url)));
const helper = readFileSync(fileURLToPath(new URL("../remote/herdr-view", import.meta.url)));

const fake = fakeHc(home);
const real = process.env.VIEWER_HC; // unset: the real one

test("a target is a local file, machine:path, or --on machine path", () => {
  const parse = (...argv) => parseTarget(argv, ["background"]).target;
  assert.deepEqual(parse("lab:/data/a b.pdb"), { machine: "lab", path: "/data/a b.pdb", cwd: null });
  assert.deepEqual(parse("--on", "lab", "--cwd", "/data", "x:1.pdb", "--background"), { machine: "lab", path: "x:1.pdb", cwd: "/data" });
  assert.deepEqual(parse("/no/such:file.pdb"), { file: "/no/such:file.pdb" });
  for (const bad of [["--on=-x", "/a.pdb"], ["la b:/a.pdb"], ["lab:/a\n.pdb"], ["--on", "lab", "--cwd", "rel", "a.pdb"], ["a.pdb", "b.pdb"], ["--nope", "a.pdb"]])
    assert.throws(() => parse(...bad), undefined, bad.join(" "));
});

test("a click is resolved against its terminal's machine and folder", () => {
  const click = (raw, source = {}) => fromLink({ link: { kind: "file", raw, path: null }, source: { machine: "lab", cwd: "/work", ...source } });
  assert.deepEqual(click("out/m.pdb:12:3"), { machine: "lab", path: "out/m.pdb", cwd: "/work" });
  assert.deepEqual(click("/w/page.html#L5-L12"), { machine: "lab", path: "/w/page.html", cwd: "/work" });
  assert.deepEqual(click("file:///w/a%20%EA%B5%AC%EC%A1%B0.cif"), { machine: "lab", path: "/w/a 구조.cif", cwd: "/work" });
  assert.deepEqual(fromLink({ link: { path: "/here.pdb", raw: "here.pdb" }, source: { machine: null } }), { file: "/here.pdb" });
  assert.throws(() => click("out/m.pdb", { cwd: null }), /folder is unknown/);
  assert.throws(() => click("/gone.pdb", { machine: null }), /could not find/);
  assert.throws(() => click("file:///a%0Ab.pdb"), /control characters/);
});

async function checks(t, machine, dir, run) {
  const put = (name, bytes) => run(["python3", "-c", "import sys; open(sys.argv[1],'wb').write(sys.stdin.buffer.read())", `${dir}/${name}`], bytes);
  const odd = "a b;$(touch pwned)'\"구조.pdb";
  put(odd, sample);
  const first = await locate(remote(machine, odd, dir));
  assert.ok(readFileSync(first.file).equals(sample));
  assert.equal(first.name, `${machine}:${odd}`);
  assert.equal(first.cached, false);
  assert.equal(statSync(first.file).mode & 0o777, 0o600);
  assert.equal(statSync(CACHE).mode & 0o777, 0o700);
  assert.deepEqual({ ...await locate(remote(machine, odd, dir)) }, { ...first, cached: true });

  put(odd, Buffer.concat([sample, Buffer.from("END\n")])); // changed there: a new copy replaces the old one
  const second = await locate(remote(machine, odd, dir));
  assert.equal(second.cached, false);
  assert.equal(readFileSync(second.file).length, sample.length + 4);
  assert.ok(!existsSync(first.file));

  // Random bytes do not pack, so this one needs three pieces.
  const sum = run(["python3", "-c", "import hashlib,os,sys; b=os.urandom(17<<20); open(sys.argv[1],'wb').write(b); print(hashlib.sha256(b).hexdigest())", `${dir}/big.png`]).trim();
  assert.equal(createHash("sha256").update(readFileSync((await locate(remote(machine, "big.png", dir))).file)).digest("hex"), sum);

  put("secret.txt", "key");
  run(["ln", "-s", "secret.txt", `${dir}/link.pdb`]);
  run(["ln", "-s", odd, `${dir}/good.pdb`]);
  run(["mkdir", `${dir}/dir.pdb`]);
  run(["mkfifo", `${dir}/pipe.pdb`]);
  run(["truncate", "-s", String(MAX_FILE + 1), `${dir}/huge.pdb`]);
  const refused = (name, why) => assert.rejects(locate(remote(machine, name, dir)), why, name);
  await refused("link.pdb", /not a file type the viewer shows: secret\.txt/);
  await refused("secret.txt", /not a file type/);
  await refused("dir.pdb", /Is a directory/);
  await refused("pipe.pdb", /not a regular file/);
  await refused("huge.pdb", /over the 100 MB limit/);
  await refused("none.pdb", /No such file/);
  assert.equal(statSync((await locate(remote(machine, "good.pdb", dir))).file).size, sample.length + 4);
  await assert.rejects(locate(remote(machine, "good.pdb", dir), { exact: true }), /linked files are not copied/);
  await assert.rejects(locate(remote(machine, odd, dir), { maxBytes: 10 }), /over the/);
  await assert.rejects(locate(remote(machine, odd, dir), { extensions: [".png"] }), /not a file type/);

  put("herdr-view", helper);
  const printed = run(["python3", `${dir}/herdr-view`, `${dir}/${odd}`]);
  const uri = /^\x1b\]8;;(file:\/\/\/[!-~]+)\x1b\\/.exec(printed)?.[1];
  assert.ok(uri, JSON.stringify(printed));
  assert.equal((await locate(fromLink({ link: { path: null, raw: uri }, source: { machine, cwd: null } }))).name, first.name);
  assert.equal(run(["sh", "-c", 'for d in "$1" "$HOME" .; do [ ! -e "$d/pwned" ] || echo "$d"; done', "sh", dir]), ""); // the name was never run
  assert.deepEqual(readdirSync(CACHE).filter((n) => n.endsWith(".tmp")), []);
}

test("stand-in hc: copy, cache, refresh, refusals, helper link", async (t) => {
  process.env.VIEWER_HC = fake;
  const dir = join(home, "far");
  mkdirSync(dir);
  await checks(t, "lab", dir, (argv, input) => execFileSync(argv[0] === "truncate" ? "mkfile" : argv[0], argv[0] === "truncate" ? ["-n", argv[2], argv[3]] : argv.slice(1), { input, encoding: "utf8" }));
});

test("a copy that is cut short or stalls is refused and leaves nothing behind", async () => {
  Object.assign(process.env, { VIEWER_HC: fake, FAKE_HC: "cut" });
  const before = readdirSync(CACHE);
  await assert.rejects(locate(remote("lab", "/a.pdb")), /sent something unexpected/);
  assert.deepEqual(readdirSync(CACHE), before);
  process.env.FAKE_HC = "hang";
  await assert.rejects(locate(remote("lab", "/a.pdb"), { timeout: 300 }), /stopped answering/);
  await assert.rejects(locate(remote("lab", "/a.pdb"), { deadline: Date.now() + 300 }), /stopped answering|time allowed/);
  delete process.env.FAKE_HC;
});

test("the deadline covers every piece of a slow copy, not each one", async () => {
  Object.assign(process.env, { VIEWER_HC: fake, FAKE_HC: "slow" }); // 0.4 s per hc call; 17 MiB takes 3 calls
  execFileSync("mkfile", ["-n", String(17 << 20), join(home, "slow.png")]);
  await assert.rejects(locate(remote("lab", join(home, "slow.png")), { deadline: Date.now() + 1000 }), /time allowed|stopped answering/);
  assert.equal((await locate(remote("lab", join(home, "slow.png")), { deadline: Date.now() + 20000 })).cached, false);
  delete process.env.FAKE_HC;
});

test("the cache stays under its limit, oldest copies first", async () => {
  process.env.VIEWER_HC = fake;
  for (const f of readdirSync(CACHE)) rmSync(join(CACHE, f));
  for (const n of [1, 2, 3]) execFileSync("mkfile", ["-n", String(MAX_FILE - 1), join(home, `big${n}.pdb`)]);
  const copies = [];
  for (const n of [1, 2, 3]) copies.push((await locate(remote("lab", join(home, `big${n}.pdb`)))).file);
  assert.deepEqual(copies.map(existsSync), [false, true, true]);
  assert.ok(readdirSync(CACHE).reduce((sum, f) => sum + statSync(join(CACHE, f)).size, 0) <= MAX_CACHE);
});

test("statRemote probes { path, size, mtimeNs } as string without copying into cache and detects edits", async () => {
  process.env.VIEWER_HC = fake;
  const f = join(home, "watch-slide.html");
  writeFileSync(f, "<h1>Slide 1</h1>");
  const s1 = await statRemote(remote("lab", f));
  assert.equal(s1.path, realpathSync(f));
  assert.equal(s1.size, 16);
  assert.equal(typeof s1.mtimeNs, "string");
  assert.match(s1.mtimeNs, /^\d+$/);

  await new Promise((r) => setTimeout(r, 20));
  writeFileSync(f, "<h1>Slide 1 updated</h1>");
  const s2 = await statRemote(remote("lab", f));
  assert.equal(s2.size, 24);
  assert.notEqual(`${s2.mtimeNs}:${s2.size}`, `${s1.mtimeNs}:${s1.size}`);
  await assert.rejects(statRemote(remote("lab", join(home, "no-such-slide.html"))), /No such file/);
});

for (const machine of (process.env.VIEWER_TEST_MACHINES ?? "").split(",").filter(Boolean))
  test(`${machine}: the same checks on the real machine`, async (t) => {
    if (real) process.env.VIEWER_HC = real; else delete process.env.VIEWER_HC;
    const run = (argv, input) => execFileSync("hc", ["exec", "--on", machine, ...(input === undefined ? [] : ["-i"]), "--", ...argv], { input, encoding: "utf8", stdio: ["pipe", "pipe", "pipe"], timeout: 30000 });
    const dir = run(["sh", "-c", 'mkdir -p "$HOME/.cache" && mktemp -d "$HOME/.cache/herdr-viewer-test.XXXXXX"']).trim();
    assert.match(dir, /^\/.+\/\.cache\/herdr-viewer-test\.\w+$/);
    try { await checks(t, machine, dir, run); } finally { run(["rm", "-rf", dir]); }
    assert.equal(run(["sh", "-c", `[ -e "$1" ] || echo gone`, "sh", dir]).trim(), "gone");
  });
