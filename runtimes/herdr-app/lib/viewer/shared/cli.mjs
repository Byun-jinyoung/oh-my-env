import { HOME } from "./cache.mjs";
import { parseTarget } from "./remote.mjs";
// The shared shape of viewer-fetch and pymol/render: options -> work(target, flags) -> exactly one JSON line, exit 0 or 1.
// `limit` ms is a last guard: past it, the command still answers with one JSON line and exits.
export async function jsonCommand(argv, strings, usage, work, limit = 115000) {
  const guard = setTimeout(() => { process.stdout.write(JSON.stringify({ ok: false, error: `stopped after ${limit / 1000} s` }) + "\n"); process.exit(1); }, limit);
  let result;
  try {
    const { target, flags } = parseTarget(argv, [], strings);
    if (!target) throw new Error(`usage: ${usage}`);
    result = await work(target, flags);
  } catch (e) { result = { ok: false, error: e.code === "ENOENT" ? `no such file: ${e.path ?? ""}` : e.message }; }
  if (!result.ok) result.error = result.error.replace(HOME, "<appHome>");
  process.stdout.write(JSON.stringify(result) + "\n");
  process.exitCode = result.ok ? 0 : 1;
  clearTimeout(guard);
}
