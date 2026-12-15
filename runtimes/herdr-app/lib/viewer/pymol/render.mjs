// Opt-in headless PyMOL pictures of a local or remote structure, as PNGs under <appHome>/viewer-cache/pymol/.
// Only presets.py runs. PyMOL scripts (.pml) and sessions (.pse, which unpickle into code) are refused: open them in
// PyMOL yourself. The result has the viewer-fetch shape, so the image mod shows it without knowing it came from here.
import { spawn } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { existsSync, readFileSync, realpathSync, renameSync, rmSync, statSync, utimesSync } from "node:fs";
import { basename, extname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { cacheDir, hashFile, isOwnFile, pixels, pruneAll } from "../shared/cache.mjs";
import { jsonCommand } from "../shared/cli.mjs";
import { locate } from "../shared/remote.mjs";

export const PRESETS = ["cartoon", "surface", "plddt", "pocket", "orbit90"];
const SCRIPT = fileURLToPath(new URL("presets.py", import.meta.url));
const STRUCTURES = [".pdb", ".cif", ".mmcif"];

function run(pymol, args, timeout) {
  return new Promise((ok, fail) => {
    const child = spawn(pymol, args, { detached: true, stdio: ["ignore", "pipe", "pipe"] }); // its own group, so a kill takes everything
    let text = "", late = false;
    const timer = setTimeout(() => { late = true; try { process.kill(-child.pid, "SIGKILL"); } catch {} }, timeout);
    for (const s of [child.stdout, child.stderr]) s.setEncoding("utf8").on("data", (d) => text = (text + d).slice(-8000));
    child.on("error", (e) => { clearTimeout(timer); fail(new Error(e.code === "ENOENT" ? "PyMOL is not installed (brew install pymol)" : e.message)); });
    child.on("close", (code, signal) => { // after the kill too, so nothing is left running when this answers
      clearTimeout(timer);
      if (late) fail(new Error(`PyMOL took longer than ${timeout / 1000} s and was stopped`)); else ok({ text, clean: code === 0 && !signal });
    });
  });
}

export async function render(target, { preset = "cartoon", angle = 90, size = "1600x1200", timeout = 60000, pymol = process.env.VIEWER_PYMOL ?? "pymol" } = {}) {
  try {
    const asked = target.machine ? target.path : target.file;
    if ([".pml", ".pse"].includes(extname(asked).toLowerCase())) throw new Error("PyMOL scripts and sessions are never run here; open them in PyMOL yourself");
    if (!PRESETS.includes(preset)) throw new Error(`preset must be one of ${PRESETS.join(", ")}`);
    const [w, h] = /^(\d{2,4})x(\d{2,4})$/.exec(size)?.slice(1).map(Number) ?? [];
    if (!(w <= 4096 && h <= 4096 && w >= 64 && h >= 64)) throw new Error("size must be WIDTHxHEIGHT, 64 to 4096 each");
    if (!(Math.abs(angle) <= 180)) throw new Error("angle must be from -180 to 180");

    const { file, name } = target.machine ? await locate(target, { extensions: STRUCTURES }) : { file: realpathSync(target.file), name: basename(target.file) };
    if (!STRUCTURES.includes(extname(file).toLowerCase())) throw new Error(`not a structure file: ${basename(file)}`);
    // Same input, preset and script -> same name, so a repeat is not drawn again.
    const key = createHash("sha256").update(JSON.stringify([hashFile(file), preset, preset === "orbit90" ? angle : 0, w, h, readFileSync(SCRIPT, "utf8")])).digest("hex");
    const dir = cacheDir("pymol"), entry = `${key}.png`, out = join(dir, entry);
    const whole = (png) => ((p) => p.width === w && p.height === h)(pixels(png)); // a cut-off PNG has no readable size
    const cached = isOwnFile(out) && whole(out);
    if (cached) { const now = new Date(); utimesSync(out, now, now); }
    else {
      const tmp = join(dir, `.${randomBytes(8).toString("hex")}.png`);
      try {
        const { text, clean } = await run(pymol, ["-ckq", SCRIPT, "--", file, preset, String(angle), String(w), String(h), tmp], timeout);
        if (existsSync(`${tmp}.err`)) throw new Error(readFileSync(`${tmp}.err`, "utf8"));
        if (!clean || !isOwnFile(tmp) || !whole(tmp)) throw new Error(`PyMOL did not finish the picture: ${text.trim().split("\n").at(-1) ?? ""}`);
        renameSync(tmp, out); // replaces a link or a broken file left under that name
      } finally { rmSync(tmp, { force: true }); rmSync(`${tmp}.err`, { force: true }); }
      pruneAll({ keepRel: `pymol/${entry}` });
    }
    return { ok: true, file: out, rel: `viewer-cache/pymol/${entry}`, name: `${name} (${preset})`, kind: "image", format: "png",
      ...pixels(out), bytes: statSync(out).size, sha256: hashFile(out), cached, preset };
  } catch (e) {
    return { ok: false, error: e.code === "ENOENT" ? `no such file: ${e.path ?? ""}` : e.message };
  }
}

// --open shows the picture with one of the viewers. VIEWER_OPENER swaps the opener script, for tests.
const OPENERS = { image: "../image/open.mjs", "3d": "../3d/open.mjs" };

function missingOpener(via, opener = process.env.VIEWER_OPENER) {
  const script = opener ?? fileURLToPath(new URL(OPENERS[via], import.meta.url));
  return existsSync(script) ? null : `the ${via} viewer is not installed here: viewer/${OPENERS[via].slice(3)} is missing`;
}

// Asked before drawing. viewer-3d's own guard (live home, links where it writes) decides; it checks again when it runs.
async function openRefusal(via, allowLive) {
  if (missingOpener(via)) return missingOpener(via);
  return via === "3d" ? (await import(OPENERS["3d"])).refusal(allowLive) : null;
}

// Runs the opener on `file` (argv only, no shell). Both viewers return once the pane shows the file, so one still
// running after `wait` ms has failed: it is stopped, with any helper it started in its group.
export function openWith(file, via, { allowLive = false, wait = 60000, opener = process.env.VIEWER_OPENER } = {}) {
  const missing = missingOpener(via, opener);
  if (missing) return Promise.resolve({ ok: false, error: missing });
  const args = [opener ?? fileURLToPath(new URL(OPENERS[via], import.meta.url)), ...(allowLive ? ["--allow-live"] : []), file];
  return new Promise((done) => {
    const child = spawn(process.execPath, args, { detached: true, stdio: ["ignore", 2, 2] }); // its output goes to stderr: stdout stays one JSON line
    const timer = setTimeout(() => {
      try { process.kill(-child.pid, "SIGKILL"); } catch {}
      child.removeAllListeners("exit").on("exit", () => done({ ok: false, error: `the ${via} opener did not finish within ${wait / 1000} s and was stopped` }));
    }, wait);
    child.on("error", (e) => { clearTimeout(timer); done({ ok: false, error: e.message }); });
    child.on("exit", (code, signal) => {
      clearTimeout(timer);
      done(code === 0 ? { ok: true } : { ok: false, error: `the ${via} opener failed (${signal ?? `exit ${code}`})` });
    });
  });
}

export async function main(argv) {
  const rest = [], how = { open: false, via: "image", allowLive: false };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--open") how.open = true;
    else if (argv[i] === "--allow-live") how.allowLive = true;
    else if (argv[i] === "--open-via") { how.open = true; how.via = argv[++i]; }
    else rest.push(argv[i]);
  }
  let picture;
  await jsonCommand(rest, ["preset", "angle", "size"],
    "render [--on <machine>] [--cwd <dir>] [--preset cartoon|surface|plddt|pocket|orbit90] [--angle 90] [--size 1600x1200] [--open] [--open-via image|3d] [--allow-live] <path | machine:path>",
    async (target, f) => {
      if (how.open && !Object.hasOwn(OPENERS, how.via)) throw new Error("--open-via must be image or 3d");
      const refused = how.open && await openRefusal(how.via, how.allowLive);
      if (refused) throw new Error(refused); // before drawing
      return picture = await render(target, { preset: f.preset, angle: f.angle === undefined ? undefined : Number(f.angle), size: f.size });
    });
  if (!how.open || !picture?.ok) return;
  const opened = await openWith(picture.file, how.via, { allowLive: how.allowLive });
  if (!opened.ok) { console.error(`render: drawn, but not opened: ${opened.error}`); process.exitCode = 2; }
}
