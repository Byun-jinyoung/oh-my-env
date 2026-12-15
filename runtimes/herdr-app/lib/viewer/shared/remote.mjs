// Files on another Herdr machine: read once over `hc exec`, checked with SHA-256, kept in a bounded cache on this Mac.
// Nothing runs through a shell, here or there: every value is its own argument.
import { execFile } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { closeSync, existsSync, openSync, readdirSync, renameSync, rmSync, utimesSync, writeSync } from "node:fs";
import { basename, isAbsolute, join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { inflateSync } from "node:zlib";
import { cacheDir, left, pruneAll, trusted } from "./cache.mjs";
import { KINDS } from "./kinds.mjs";

export const MAX_FILE = 100 * 1024 * 1024;
const PIECE = 7 * 1024 * 1024; // `hc exec` cuts output at 8 MiB and still exits 0
const MACHINE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const EXTENSIONS = Object.keys(KINDS);

// Runs on the remote machine. A symlink is followed, but the file it ends at must itself be a regular file of a type
// the viewer shows, so a link named x.pdb cannot bring over a key. With `exact`, no link is followed at all.
// Prints one JSON line, then one zlib-packed piece.
const READER = `
import hashlib, json, os, stat, sys, zlib
path, cwd, limit, known, kinds, start, piece, exact = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5].split(","), int(sys.argv[6]), int(sys.argv[7]), sys.argv[8] == "1"
def say(body=b"", **v):
    sys.stdout.buffer.write(json.dumps(dict(v, bytes=len(body))).encode() + b"\\n" + body); sys.exit(0)
if path.startswith("~/"): path = os.path.expanduser(path)
asked = os.path.normpath(os.path.join(cwd or os.path.expanduser("~"), path))
real = os.path.realpath(asked)
if exact and real != asked: say(error="linked files are not copied: " + path)
if os.path.splitext(real)[1].lower() not in kinds: say(error="not a file type the viewer shows: " + os.path.basename(real))
try: f = os.fdopen(os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
except OSError as e: say(error=e.strerror + ": " + path)
info = os.fstat(f.fileno())
try: same = os.path.realpath(asked) == real and (lambda s: (s.st_dev, s.st_ino) == (info.st_dev, info.st_ino))(os.stat(real))
except OSError: same = False
if not same: say(error="the file or a folder above it changed while it was opened: " + path)  # a folder swapped for a link in between
if not stat.S_ISREG(info.st_mode): say(error="not a regular file: " + path)
if info.st_size > limit: say(error="%d MB is over the %d MB limit" % (info.st_size >> 20, limit >> 20))
v = dict(path=real, size=info.st_size)
if start == 0:
    h = hashlib.sha256()
    for block in iter(lambda: f.read(1 << 20), b""): h.update(block)
    v["sha256"] = h.hexdigest()
    if v["sha256"] == known: say(same=True, **v)
f.seek(start)
say(zlib.compress(f.read(piece), 1), **v)
`;

const STAT_READER = `
import json, os, stat, sys
path, cwd = sys.argv[1], sys.argv[2]
def say(**v):
    sys.stdout.write(json.dumps(v) + "\\n"); sys.exit(0)
if path.startswith("~/"): path = os.path.expanduser(path)
real = os.path.realpath(os.path.normpath(os.path.join(cwd or os.path.expanduser("~"), path)))
try: info = os.stat(real)
except OSError as e: say(error=(e.strerror or str(e)) + ": " + path)
if not stat.S_ISREG(info.st_mode): say(error="not a regular file: " + path)
say(path=real, size=info.st_size, mtimeNs=str(info.st_mtime_ns))
`;

function hcEnv() {
  const env = { ...process.env };
  if (env.VIEWER_HC_DEFAULT) // set by isolated-herdr.sh, which has its own core without machines; remote files come through the usual one
    for (const k of ["HC_SESSION", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"]) delete env[k];
  return env;
}

function hcError(machine, e, stderr) {
  let why = String(stderr).trim().split("\n").at(-1) || e.message;
  try { const { message, hint } = JSON.parse(stderr).error; why = [message, hint].filter(Boolean).join(". "); } catch {}
  return new Error(e.code === "ENOENT" ? "hc is not installed" : `${machine}: ${e.killed ? "stopped answering; open the file again" : why}`);
}

// The time limit is ours as well as hc's: an `hc exec` was once seen hanging far past its own.
function read({ machine, path, cwd }, known, start, { timeout, deadline, extensions, exact, maxBytes }) {
  timeout = left(deadline, timeout, `copying from ${machine}`);
  const env = hcEnv();
  const args = ["exec", "--on", machine, "--", "python3", "-I", "-c", READER, path, cwd ?? "", String(maxBytes), known, extensions.join(","), String(start), String(PIECE), exact ? "1" : "0"];
  return new Promise((ok, fail) => execFile(env.VIEWER_HC ?? "hc", args, { env, timeout, encoding: "buffer", maxBuffer: 9 * 1024 * 1024 }, (e, stdout, stderr) => {
    if (e) return fail(hcError(machine, e, stderr));
    try {
      const end = stdout.indexOf(10), head = JSON.parse(stdout.subarray(0, end)), body = stdout.subarray(end + 1);
      if (head.error) return fail(new Error(`${machine}: ${head.error}`));
      if (body.length !== head.bytes) throw 0;
      ok({ ...head, body: body.length ? inflateSync(body, { maxOutputLength: PIECE }) : body });
    } catch { fail(new Error(`${machine} sent something unexpected`)); }
  }));
}

const clean = (text, what) => {
  if (typeof text !== "string" || !text || text.length > 4096 || /[\0-\x1f\x7f]/.test(text)) throw new Error(`${what} is empty, too long or has control characters`);
  return text;
};
export function remote(machine, path, cwd = null) {
  if (!MACHINE.test(machine)) throw new Error(`not a machine name: ${JSON.stringify(machine)}`);
  clean(path, "the path");
  if (cwd !== null && !isAbsolute(clean(cwd, "the folder"))) throw new Error("the folder must be absolute");
  return { machine, path, cwd };
}

// `<file>`, `<machine>:<path>`, or `--on <machine> [--cwd <dir>] <path>`. `flags` and `strings` are the caller's own options.
export function parseTarget(argv, flags = [], strings = []) {
  const { values, positionals } = parseArgs({ args: argv, allowPositionals: true, options: { on: { type: "string" }, cwd: { type: "string" },
    ...Object.fromEntries(flags.map((f) => [f, { type: "boolean" }])), ...Object.fromEntries(strings.map((f) => [f, { type: "string" }])) } });
  const [path, ...extra] = positionals;
  if (extra.length) throw new Error("one file at a time");
  let target = null;
  if (path !== undefined) {
    const colon = /^([^/:]+):(.+)$/s.exec(path);
    if (values.on !== undefined) target = remote(values.on, path, values.cwd ?? null);
    else if (colon && !existsSync(path)) target = remote(colon[1], colon[2]);
    else target = { file: resolve(path) };
  }
  return { target, flags: values };
}

// What link.js hands over for a Cmd-click: Herdr's own `link` and the clicked terminal's `source`.
export function fromLink({ link, source }) {
  if (link.path) return { file: link.path };
  if (!source.machine) throw new Error("Herdr could not find that file");
  let path = link.raw;
  if (/^file:/i.test(path)) path = decodeURIComponent(new URL(path).pathname);
  else path = new RegExp(`^(.*\\.(?:${EXTENSIONS.map((e) => e.slice(1)).join("|")}))(?::\\d.*|#L\\d.*)$`, "is").exec(path)?.[1] ?? path; // model.pdb:12:3, page.html#L5
  if (!isAbsolute(path) && !path.startsWith("~/") && !source.cwd) throw new Error("that terminal's folder is unknown; use a full path");
  return remote(source.machine, path, source.cwd ?? null);
}

// -> { file, name, source } for serve(). Local files pass straight through. `source` is the real path over there.
// `timeout` is per hc call and `deadline` (ms since epoch) for the whole copy; `extensions`, `exact` and `maxBytes`
// narrow what the remote side agrees to send.
export async function locate(target, { timeout = 60000, deadline = Infinity, extensions = EXTENSIONS, exact = false, maxBytes = MAX_FILE, keepRels = null } = {}) {
  if (!target.machine) return { file: target.file };
  const { machine, path, cwd } = target;
  const CACHE = cacheDir("copies"), how = { timeout, deadline, extensions, exact, maxBytes };
  // <what was asked for>-<content hash>.<ext>: the first half finds the last copy, the second proves it is current.
  const key = createHash("sha256").update(JSON.stringify([machine, cwd, path])).digest("hex").slice(0, 16);
  let previous = readdirSync(CACHE).find((n) => n.startsWith(`${key}-`));
  if (previous && !trusted(join(CACHE, previous), previous.slice(17, 81))) previous = undefined;
  const first = await read(target, previous?.slice(17, 81) ?? "", 0, how);
  const name = `${machine}:${basename(first.path)}`;
  if (first.same) {
    const now = new Date();
    utimesSync(join(CACHE, previous), now, now);
    return { file: join(CACHE, previous), name, cached: true, source: first.path };
  }
  const changed = () => new Error(`${machine}: the file changed while it was being copied; open it again`);
  const hash = createHash("sha256"), tmp = join(CACHE, `.${randomBytes(8).toString("hex")}.tmp`);
  let fd = openSync(tmp, "wx", 0o600); // a new file, never an existing one or a link
  try {
    for (let piece = first, size = 0; ; piece = await read({ machine, path: first.path, cwd: null }, "", size, how)) {
      hash.update(piece.body);
      writeSync(fd, piece.body);
      size += piece.body.length;
      if (size === first.size) break;
      if (!piece.body.length || size > first.size) throw changed();
    }
    closeSync(fd);
    fd = null;
    const sha = hash.digest("hex");
    if (sha !== first.sha256) throw changed();
    const entry = `${key}-${sha}${first.path.slice(first.path.lastIndexOf(".")).toLowerCase()}`;
    renameSync(tmp, join(CACHE, entry));
    if (previous && previous !== entry) rmSync(join(CACHE, previous), { force: true });
    pruneAll({ keepRel: `copies/${entry}`, keepRels });
    return { file: join(CACHE, entry), name, cached: false, source: first.path };
  } finally {
    if (fd !== null) closeSync(fd);
    rmSync(tmp, { force: true });
  }
}

// Lightweight remote mtime/size probe for `--watch` (no file bytes transferred).
export function statRemote(target, { timeout = 4000 } = {}) {
  const { machine, path, cwd } = remote(target?.machine, target?.path, target?.cwd ?? null);
  const env = hcEnv();
  const args = ["exec", "--on", machine, "--", "python3", "-I", "-c", STAT_READER, path, cwd ?? ""];
  return new Promise((ok, fail) => execFile(env.VIEWER_HC ?? "hc", args, { env, timeout, encoding: "utf8", maxBuffer: 64 * 1024 }, (e, stdout, stderr) => {
    if (e) return fail(hcError(machine, e, stderr));
    try {
      const head = JSON.parse(stdout.trim().split("\n").at(-1) ?? "");
      if (head.error) return fail(new Error(`${machine}: ${head.error}`));
      if (typeof head.path !== "string" || typeof head.size !== "number" || typeof head.mtimeNs !== "string") throw 0;
      ok({ path: head.path, size: head.size, mtimeNs: head.mtimeNs });
    } catch { fail(new Error(`${machine} sent something unexpected`)); }
  }));
}

