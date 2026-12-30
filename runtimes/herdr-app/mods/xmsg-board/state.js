// Pure state, contract validation, 4-state Attention Triage, structured handoff,
// per-project isolation, and action helpers for xmsg-board v2.
// Imported by both GPUI main.js and Node fixture tests (no host-only dependencies).

export const PROJECT_ID_RE = /^[a-z][a-z0-9_-]{0,47}$/;
export const MAX_BODY_BYTES = 3400;
export const COMPOSE_KINDS = ["note", "handoff"];
export const HANDOFF_FIELDS = ["task", "ref", "next", "needs"];
export const PROJECT_STATUSES = ["active", "paused", "archived", "missing"];

export const TRIAGE_BUCKETS = [
  { id: "needs_you", label: "Needs You", rank: 0 },
  { id: "unread", label: "Unread", rank: 1 },
  { id: "working", label: "Working", rank: 2 },
  { id: "seen", label: "Seen", rank: 3 },
];

export const TABS = [
  { id: "board", label: "Board", key: "1" },
  { id: "members", label: "Triage", key: "2" },
  { id: "overview", label: "Overview", key: "3" },
];

export const FILTERS = [
  { id: "all", label: "All" },
  { id: "needs_you", label: "Needs You" },
  { id: "unread", label: "Unread" },
  { id: "handoff", label: "Handoff" },
  { id: "question", label: "Question" },
  { id: "pending", label: "Pending" },
];

export function isValidProjectId(id) {
  return typeof id === "string" && PROJECT_ID_RE.test(id);
}

function nonEmptyString(v) {
  return typeof v === "string" && v.trim().length > 0 ? v.trim() : null;
}

function normalizeProjectStatus(status) {
  const s = nonEmptyString(status)?.toLowerCase();
  return PROJECT_STATUSES.includes(s) ? s : "active";
}

function normalizePositiveInt(value, fallback) {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : fallback;
}

/**
 * Separate per-action lifecycle (`load`, `sync`, `send`) from view staleness (`viewSeq`).
 * Interleaving refresh/project-switch/reload suppresses stale board mutations without ever stranding
 * an in-flight action's busy flag at `true`.
 */
export function createRequestTracker() {
  let viewSeq = 0;
  const actionSeq = { load: 0, sync: 0, send: 0 };
  const active = { load: false, sync: false, send: false };
  return {
    invalidateView() {
      return ++viewSeq;
    },
    begin(kind) {
      const aSeq = ++actionSeq[kind];
      const vSeq = ++viewSeq;
      active[kind] = true;
      return { kind, aSeq, vSeq };
    },
    isCurrentView(token) {
      return Boolean(token) && token.vSeq === viewSeq;
    },
    finish(token) {
      if (!token) return false;
      if (token.aSeq === actionSeq[token.kind]) {
        active[token.kind] = false;
        return true;
      }
      return false;
    },
    isBusy(kind) {
      return Boolean(active[kind]);
    },
    anyBusy() {
      return active.load || active.sync || active.send;
    },
  };
}

/** Ops badge target: both values or neither, never in demo. Read from mod props or a reload only. */
function opsTarget(source) {
  const opsBin = nonEmptyString(source.opsBin);
  const opsQueueDir = nonEmptyString(source.opsQueueDir);
  return !source.demo && opsBin && opsQueueDir ? { opsBin, opsQueueDir } : {};
}

/**
 * Resolve xmsg CLI binary, mode (`repo` | `root` | `registry`), and initial project without
 * personal hardcoded paths.
 * - `repo` pin (from props) pins a single `<repo>/.xmsg/` project (strict; no `[0]` fallback).
 * - `root` (from props or shared) uses legacy/demo `--root <dir>` mode.
 * - Otherwise uses v2 registry mode (no `--root`; `herdr-xmsg` reads `~/.local/state/herdr-xmsg/registry.json`).
 */
export function resolveConfig(modProps, sharedCfg, homeDir) {
  const p = modProps && typeof modProps === "object" ? modProps : {};
  const s = sharedCfg && typeof sharedCfg === "object" ? sharedCfg : {};
  const cleanHome = nonEmptyString(homeDir)?.replace(/\/+$/, "") ?? null;
  const defaultBin = cleanHome ? `${cleanHome}/.local/bin/herdr-xmsg` : "herdr-xmsg";
  const bin = nonEmptyString(p.bin) ?? nonEmptyString(s.bin) ?? defaultBin;

  const repo = nonEmptyString(p.repo);
  const rawPropProject = nonEmptyString(p.project);
  const propProject = rawPropProject && isValidProjectId(rawPropProject) ? rawPropProject : null;
  const rawSharedProject = nonEmptyString(s.project);
  const sharedProject = rawSharedProject && isValidProjectId(rawSharedProject) ? rawSharedProject : null;

  if (repo) {
    return {
      bin,
      mode: "repo",
      repo,
      root: null,
      project: propProject,
      pinned: true,
      ...opsTarget(p),
    };
  }

  const root = nonEmptyString(p.root) ?? nonEmptyString(s.root) ?? null;
  const project = propProject ?? sharedProject ?? null;
  const pinned = Boolean(p.pinned) || Boolean(rawPropProject);
  return {
    bin,
    mode: root ? "root" : "registry",
    repo: null,
    root,
    project,
    pinned,
    ...opsTarget(p),
  };
}

/**
 * Resolve effective board config when `overrideCfg` (from target.json reload) is present.
 * Replaces initial `modProps` completely so stale `props().repo` / `props().root` never leaks
 * across launcher reloads (e.g., `--repo` pane reloaded into registry or `--demo` mode).
 */
export function resolveEffectiveConfig(modProps, overrideCfg, sharedCfg, homeDir) {
  if (overrideCfg && typeof overrideCfg === "object") {
    const s = sharedCfg && typeof sharedCfg === "object" ? sharedCfg : {};
    return resolveConfig(overrideCfg, { bin: s.bin }, homeDir);
  }
  return resolveConfig(modProps, sharedCfg, homeDir);
}

/** Parse launcher target.json into `{ isDemo, nextCfg, sharedUpdates }` (or null if invalid). */
export function parseTargetReload(raw) {
  if (!raw) return null;
  let data;
  try {
    data = typeof raw === "string" ? JSON.parse(raw) : raw;
  } catch {
    return null;
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) return null;
  const isDemo = Boolean(data.demo);
  const nextCfg = {};
  const sharedUpdates = {};
  const bin = nonEmptyString(data.bin);
  if (bin) {
    nextCfg.bin = bin;
    sharedUpdates["xmsg.bin"] = bin;
  }
  const repo = nonEmptyString(data.repo);
  const root = nonEmptyString(data.root);
  if (repo) {
    nextCfg.repo = repo;
    nextCfg.pinned = true;
  } else if (root) {
    nextCfg.root = root;
    if (!isDemo) sharedUpdates["xmsg.root"] = root;
  }
  const project = nonEmptyString(data.project);
  if (project) {
    nextCfg.project = project;
    nextCfg.pinned = true;
    if (!isDemo && !nextCfg.repo) sharedUpdates["xmsg.project"] = project;
  }
  Object.assign(nextCfg, opsTarget(data));
  return { isDemo, nextCfg, sharedUpdates };
}

/** Human-readable error message when a strict pinned project cannot be selected. */
export function describeStrictPinError(projects, project) {
  const match = Array.isArray(projects) ? projects.find((e) => e.project === project) : null;
  if (match?.missing) return `Pinned project '${project}' repo is missing (reattach or prune).`;
  if (match?.status === "archived") {
    return `Pinned project '${project}' is archived (enable Archived toggle to inspect read-only).`;
  }
  return `Pinned project '${project}' not found (no fallback).`;
}

/** Normalize CLI target argument: accepts legacy root string or resolved config object. */
function normalizeTarget(target) {
  if (typeof target === "string") {
    const r = nonEmptyString(target);
    return r ? { mode: "root", root: r, repo: null } : { mode: "registry", root: null, repo: null };
  }
  if (target && typeof target === "object") {
    const repo = nonEmptyString(target.repo);
    if (repo) return { mode: "repo", repo, root: null };
    const root = nonEmptyString(target.root);
    if (root) return { mode: "root", root, repo: null };
  }
  return { mode: "registry", root: null, repo: null };
}

function targetPrefixArgs(target, project) {
  const norm = normalizeTarget(target);
  if (norm.mode === "repo") {
    return ["--repo", norm.repo];
  }
  if (!isValidProjectId(project)) {
    throw new Error(`Invalid project id: ${String(project)}`);
  }
  if (norm.mode === "root") {
    return ["--root", norm.root, "--project", project];
  }
  return ["--project", project];
}

/** Build frozen CLI argv arrays. Never passes --wake (wake is CLI/watch-only). */
export function buildListProjectsArgs(target, { includeArchived = false } = {}) {
  const norm = normalizeTarget(target);
  const args = [];
  if (norm.mode === "root") args.push("--root", norm.root);
  args.push("list-projects");
  if (includeArchived) args.push("--include-archived");
  return args;
}

export function buildBoardArgs(target, project = null) {
  return [...targetPrefixArgs(target, project), "board"];
}

export function buildSyncArgs(target, project = null) {
  return [...targetPrefixArgs(target, project), "sync"];
}

/** Same reasons as `relay_bridge/ops_status.py` ALLOWED_REASONS. */
export const ALLOWED_OPS_REASONS = new Set([
  "unsafe_path", "reboot", "epoch", "sequence", "expired",
  "unreadable", "missing", "invalid", "not_up", "latched",
  "mirror_index_locked", "checkout_failed", "handler_error", "bad_route",
  "bad_queue_dir", "boot_id_unavailable", "relay_unavailable",
  "output_too_large", "relay_error", "invalid_json", "invalid_state",
  "unknown",
]);
const OPS_STATE_BY_CODE = new Map([[0, "UP"], [1, "DOWN"], [2, "UNKNOWN"]]);

export function buildOpsStatusArgs(cfg) {
  const dir = nonEmptyString(cfg?.opsQueueDir);
  if (!dir) throw new Error("opsQueueDir is required");
  return ["ops-status", "--queue-dir", dir];
}

function opsUnknown(reason) {
  return { state: "UNKNOWN", label: `OPS UNKNOWN:${reason}`, reason };
}

/** Exit code and `state` must agree; only allowlisted reasons ever reach the label. */
export function parseOpsStatus(code, stdout) {
  const raw = String(stdout ?? "");
  if (utf8ByteLength(raw) > 65536) return opsUnknown("output_too_large");
  const state = OPS_STATE_BY_CODE.get(code);
  if (!state) return opsUnknown("invalid_state");
  let data;
  try {
    data = JSON.parse(raw);
  } catch {
    return opsUnknown("invalid_json");
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) return opsUnknown("invalid_json");
  if (data.state !== state) return opsUnknown("invalid_state");
  if (state === "UP") return { state, label: "OPS UP", reason: "" };
  const reason = ALLOWED_OPS_REASONS.has(data.reason) ? data.reason : "unknown";
  return { state, label: `OPS ${state}:${reason}`, reason };
}

/** One bounded `ops-status` read; `exec` is injected so this runs under node. */
export async function readOpsStatus(exec, cfg) {
  try {
    const res = await exec(cfg.opsBin, buildOpsStatusArgs(cfg), { timeout: 15000 });
    return parseOpsStatus(res.code, res.stdout);
  } catch {
    return opsUnknown("relay_unavailable");
  }
}

/**
 * Update `view.opsStatus`; resolves true when it changed. One read in flight per view generation,
 * so a read slower than the poll tick still lands; bumping `view.opsSeq` drops it instead.
 */
export async function updateOpsStatus(view, exec, cfg) {
  if (view.isDemo || !cfg.opsBin || !cfg.opsQueueDir) {
    const shown = view.opsStatus !== null;
    view.opsStatus = null;
    return shown;
  }
  const seq = view.opsSeq;
  if (view.opsLoading === seq) return false;
  view.opsLoading = seq;
  try {
    const status = await readOpsStatus(exec, cfg);
    if (seq !== view.opsSeq) return false;
    view.opsStatus = status;
    return true;
  } finally {
    if (view.opsLoading === seq) view.opsLoading = null;
  }
}

/** Pure UTF-8 byte length counter (works in both gpui-shell and Node without extra globals). */
export function utf8ByteLength(str) {
  const s = String(str ?? "");
  let bytes = 0;
  for (let i = 0; i < s.length; i++) {
    const code = s.charCodeAt(i);
    if (code <= 0x7f) bytes += 1;
    else if (code <= 0x7ff) bytes += 2;
    else if (code >= 0xd800 && code <= 0xdbff) {
      bytes += 4;
      i += 1;
    } else bytes += 3;
  }
  return bytes;
}

/** Generate a deterministic-format lowercase message-id matching herdr-xmsg identifier regex. */
export function generateMessageId() {
  const ts = Date.now().toString(36);
  const rand = Math.floor(Math.random() * 0xffffffff).toString(16).padStart(8, "0");
  const rand2 = Math.floor(Math.random() * 0xffffffff).toString(16).padStart(8, "0");
  return `b-${ts}-${rand}${rand2}`.slice(0, 48);
}

/**
 * Parse locked structured handoff wire format:
 *   task: ...
 *   ref: ...
 *   next: ...
 *   needs: ...
 *   ---
 *   <optional body>
 * Falls back cleanly to plain text when no header keys are present.
 */
export function parseStructuredHandoff(rawText) {
  const text = String(rawText ?? "");
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const fields = { task: "", ref: "", next: "", needs: "" };
  let idx = 0;
  let found = 0;

  while (idx < lines.length) {
    const line = lines[idx];
    if (line.trim() === "---") {
      if (found > 0) idx += 1;
      break;
    }
    const m = line.match(/^(task|ref|next|needs)\s*:\s*(.*)$/i);
    if (!m) break;
    const key = m[1].toLowerCase();
    const val = m[2].trim();
    fields[key] = fields[key] ? `${fields[key]} ${val}`.trim() : val;
    found += 1;
    idx += 1;
  }

  if (found === 0) {
    return { structured: false, fields, body: text };
  }
  const body = lines.slice(idx).join("\n").trim();
  return { structured: true, fields, body };
}

/**
 * Serialize optional structured handoff fields (`task`/`ref`/`next`/`needs`) + optional body
 * into the plain-text compatible wire format (always <= MAX_BODY_BYTES checked by caller).
 */
export function formatStructuredHandoff({ task = "", ref = "", next = "", needs = "", body = "" } = {}) {
  const cleanLine = (v) => String(v ?? "").replace(/[\r\n]+/g, " ").trim();
  const input = {
    task: cleanLine(task),
    ref: cleanLine(ref),
    next: cleanLine(next),
    needs: cleanLine(needs),
  };
  const headerLines = [];
  for (const key of HANDOFF_FIELDS) {
    if (input[key]) headerLines.push(`${key}: ${input[key]}`);
  }
  const cleanBody = String(body ?? "").trim();
  if (headerLines.length === 0) return cleanBody;
  if (!cleanBody) return headerLines.join("\n");
  return `${headerLines.join("\n")}\n---\n${cleanBody}`;
}

/** Check whether a board/project entry is read-only (archived or missing). */
export function isBoardReadOnly(board, projectEntry = null) {
  if (!board) return true;
  if (board.status === "archived" || board.status === "missing") return true;
  if (projectEntry && (projectEntry.status === "archived" || projectEntry.status === "missing" || projectEntry.missing)) {
    return true;
  }
  return false;
}

/** Validate compose fields before invoking `herdr-xmsg send|handoff`. */
export function validateCompose({ project, to, kind, text, members = [], status = "active" }) {
  if (!isValidProjectId(project)) return "Select a valid project first";
  if (status === "archived" || status === "missing") {
    return `Project ${project} is ${status} (read-only)`;
  }
  if (!COMPOSE_KINDS.includes(kind)) return `Invalid message kind: ${String(kind)}`;
  const recipient = nonEmptyString(to);
  if (!recipient) return "Recipient is required";
  const allowed = new Set(["all", ...members.map((m) => m.name)]);
  if (members.length > 0 && !allowed.has(recipient)) {
    return `Unknown recipient in project ${project}: ${recipient}`;
  }
  if (!isValidProjectId(recipient)) return `Invalid recipient id: ${recipient}`;
  const body = typeof text === "string" ? text.trim() : "";
  if (!body) return "Message body cannot be empty";
  const byteLen = utf8ByteLength(body);
  if (byteLen > MAX_BODY_BYTES) return `Message exceeds ${MAX_BODY_BYTES} UTF-8 bytes (${byteLen} B)`;
  return null;
}

/** Reuse the exact same `--message-id` when retrying an identical draft; otherwise mint a fresh one. */
export function resolveRetryMessageId(previousDraft, nextDraft, idFactory = generateMessageId) {
  if (
    previousDraft &&
    previousDraft.messageId &&
    previousDraft.project === nextDraft.project &&
    previousDraft.kind === nextDraft.kind &&
    previousDraft.to === nextDraft.to &&
    previousDraft.text === nextDraft.text
  ) {
    return previousDraft.messageId;
  }
  return idFactory();
}

/**
 * Build frozen `herdr-xmsg` direct send/handoff argv.
 * Uses `--text=...` so leading dashes in body text are never parsed as flags, and NEVER passes `--wake`.
 */
export function buildSendArgs(target, project, { kind = "note", to, messageId, text }) {
  const prefix = targetPrefixArgs(target, project);
  if (!COMPOSE_KINDS.includes(kind)) throw new Error(`Invalid kind: ${String(kind)}`);
  if (!isValidProjectId(to)) throw new Error(`Invalid recipient: ${String(to)}`);
  if (!isValidProjectId(messageId)) throw new Error(`Invalid message-id: ${String(messageId)}`);
  const body = typeof text === "string" ? text.trim() : "";
  if (!body || utf8ByteLength(body) > MAX_BODY_BYTES) {
    throw new Error(`Invalid body length (1..${MAX_BODY_BYTES} UTF-8 bytes required)`);
  }
  const verb = kind === "handoff" ? "handoff" : "send";
  return [
    ...prefix,
    verb,
    "--to",
    to,
    "--message-id",
    messageId,
    `--text=${body}`,
  ];
}

/** Parse `herdr-xmsg send|handoff` JSON stdout (supports `{id,...}` object or legacy string id). */
export function parseSendResult(rawJson) {
  let parsed;
  try {
    parsed = typeof rawJson === "string" ? JSON.parse(rawJson.trim()) : rawJson;
  } catch (err) {
    throw new Error(`Malformed send JSON: ${String(err.message ?? err)}`);
  }
  if (typeof parsed === "string" && parsed.trim()) {
    return { ok: true, id: parsed.trim(), seq: null };
  }
  if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
    if (parsed.ok === false) throw new Error(nonEmptyString(parsed.error) ?? "send failed");
    const id = nonEmptyString(parsed.id);
    if (!id) throw new Error("send response missing message id");
    const seq = Number.isFinite(Number(parsed.seq)) ? Number(parsed.seq) : null;
    return { ok: true, id, seq };
  }
  throw new Error("Unexpected send response shape");
}

/**
 * Parse and validate `list-projects [--include-archived]` JSON array.
 * Accepts both v1 `string[]` and v2 `[{project, repo, status, missing?}]`.
 */
export function parseProjectEntries(rawJson) {
  let parsed;
  try {
    parsed = typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson;
  } catch (err) {
    throw new Error(`Malformed list-projects JSON: ${String(err.message ?? err)}`);
  }
  if (!Array.isArray(parsed)) {
    throw new Error("list-projects must return a JSON array");
  }
  const seen = new Set();
  const out = [];
  for (const item of parsed) {
    if (typeof item === "string") {
      if (!isValidProjectId(item) || seen.has(item)) continue;
      seen.add(item);
      out.push({ project: item, repo: null, status: "active", missing: false });
      continue;
    }
    if (item && typeof item === "object" && !Array.isArray(item)) {
      const id = nonEmptyString(item.project);
      if (!id || !isValidProjectId(id) || seen.has(id)) continue;
      seen.add(id);
      const status = normalizeProjectStatus(item.status);
      const missing = Boolean(item.missing) || status === "missing";
      out.push({
        project: id,
        repo: nonEmptyString(item.repo),
        status: missing ? "missing" : status,
        missing,
      });
    }
  }
  return out;
}

/** Legacy helper returning deduplicated project ID strings from either v1 or v2 `list-projects`. */
export function parseProjectList(rawJson) {
  return parseProjectEntries(rawJson).map((e) => e.project);
}

/**
 * Parse and strictly validate `board` JSON object (v1 + v2 `status`, `repo`, `policy`).
 * Enforces per-project isolation when `expectedProject` is provided.
 */
export function parseBoardSnapshot(rawJson, expectedProject = null) {
  let parsed;
  try {
    parsed = typeof rawJson === "string" ? JSON.parse(rawJson) : rawJson;
  } catch (err) {
    throw new Error(`Malformed board JSON: ${String(err.message ?? err)}`);
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("board must return a JSON object");
  }
  const project = nonEmptyString(parsed.project);
  if (!project || !isValidProjectId(project)) {
    throw new Error("board snapshot missing valid project id");
  }
  if (expectedProject && project !== expectedProject) {
    throw new Error(`Project isolation mismatch: expected ${expectedProject}, got ${project}`);
  }
  const room = typeof parsed.room === "string" ? parsed.room : "";
  const status = normalizeProjectStatus(parsed.status);
  const repo = nonEmptyString(parsed.repo);
  const rawPol = parsed.policy && typeof parsed.policy === "object" && !Array.isArray(parsed.policy)
    ? parsed.policy
    : {};
  const policy = {
    auto_sync: Boolean(rawPol.auto_sync),
    sync_interval_s: normalizePositiveInt(rawPol.sync_interval_s, 15),
    wake_enabled: Boolean(rawPol.wake_enabled),
    wake_cooldown_s: normalizePositiveInt(rawPol.wake_cooldown_s, 60),
  };

  const members = Array.isArray(parsed.members)
    ? parsed.members
        .filter((m) => m && typeof m === "object" && typeof m.name === "string")
        .map((m) => ({
          name: m.name,
          host: typeof m.host === "string" && m.host ? m.host : "local",
          terminal: typeof m.terminal === "string" && m.terminal ? m.terminal : null,
          last_error: typeof m.last_error === "string" && m.last_error ? m.last_error : null,
          pending_out: Number.isFinite(Number(m.pending_out)) ? Math.max(0, Number(m.pending_out)) : 0,
          role: nonEmptyString(m.role) ?? "worker",
          account: nonEmptyString(m.account),
        }))
    : [];
  const waiting = Array.isArray(parsed.waiting)
    ? parsed.waiting.filter((w) => typeof w === "string" && w.length > 0)
    : [];
  const messages = Array.isArray(parsed.messages)
    ? parsed.messages
        .filter((m) => m && typeof m === "object" && typeof m.id === "string")
        .map((m) => ({
          seq: Number.isFinite(Number(m.seq)) ? Number(m.seq) : 0,
          id: m.id,
          sender: typeof m.sender === "string" ? m.sender : "unknown",
          recipient: typeof m.recipient === "string" ? m.recipient : "all",
          kind: typeof m.kind === "string" ? m.kind : "note",
          ts: typeof m.ts === "string" ? m.ts : "",
          text: typeof m.text === "string" ? m.text : "",
          pending_for: Array.isArray(m.pending_for)
            ? m.pending_for.filter((p) => typeof p === "string" && p.length > 0)
            : [],
        }))
        .sort((a, b) => a.seq - b.seq)
    : [];
  const pending = Number.isFinite(Number(parsed.pending))
    ? Math.max(0, Number(parsed.pending))
    : messages.reduce((acc, m) => acc + (m.pending_for.length > 0 ? 1 : 0), 0);

  const limits = parsed.limits && typeof parsed.limits === "object" && !Array.isArray(parsed.limits)
    ? {
        max_total_members: normalizePositiveInt(parsed.limits.max_total_members, 8),
        strict_hosts: Boolean(parsed.limits.strict_hosts),
      }
    : null;
  const slots = Array.isArray(parsed.slots)
    ? parsed.slots
        .filter((s) => s && typeof s === "object" && nonEmptyString(s.host))
        .map((s) => ({
          host: s.host,
          used: Number(s.used) || 0,
          max: Number(s.max) || 0,
          allow_write: Boolean(s.allow_write),
          enabled: Boolean(s.enabled),
          denied: Boolean(s.denied),
          over_cap: Boolean(s.over_cap),
        }))
    : [];

  return { project, room, status, repo, policy, members, waiting, pending, messages, limits, slots };
}

/**
 * Pick active project cleanly when project list updates.
 * Supports both `string[]` and normalized entry objects (`{project, status, missing}`).
 * When `strict` is true and `preferredProject` is set, NEVER falls back to `projects[0]` if missing.
 */
export function selectActiveProject(
  projects,
  currentProject,
  preferredProject,
  { strict = false, includeArchived = false } = {},
) {
  if (!Array.isArray(projects) || projects.length === 0) return null;
  const entries = projects
    .map((p) =>
      typeof p === "string"
        ? { project: p, status: "active", missing: false }
        : p && typeof p === "object" && typeof p.project === "string"
          ? {
              project: p.project,
              status: normalizeProjectStatus(p.status),
              missing: Boolean(p.missing) || p.status === "missing",
            }
          : null,
    )
    .filter(Boolean);

  if (strict && preferredProject) {
    const match = entries.find((e) => e.project === preferredProject);
    if (!match || match.missing) return null;
    if (!includeArchived && match.status === "archived") return null;
    return match.project;
  }

  const visible = entries.filter((e) => !e.missing && (includeArchived || e.status !== "archived"));
  if (visible.length === 0) return null;
  if (currentProject && visible.some((e) => e.project === currentProject)) return currentProject;
  if (preferredProject && visible.some((e) => e.project === preferredProject)) return preferredProject;
  return visible[0].project;
}

/** Safe JSON persistence helpers for per-project/member `seen` cursors. */
export function parseSeenMap(raw) {
  if (!raw) return {};
  try {
    const parsed = typeof raw === "string" ? JSON.parse(raw) : raw;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const out = {};
    for (const [proj, members] of Object.entries(parsed)) {
      if (!isValidProjectId(proj) || !members || typeof members !== "object" || Array.isArray(members)) continue;
      out[proj] = {};
      for (const [m, seq] of Object.entries(members)) {
        const n = Number(seq);
        if (typeof m === "string" && m.length > 0 && Number.isFinite(n) && n >= 0) {
          out[proj][m] = Math.floor(n);
        }
      }
    }
    return out;
  } catch {
    return {};
  }
}

export function serializeSeenMap(seenMap) {
  return JSON.stringify(parseSeenMap(seenMap));
}

export function advanceSeenCursor(seenMap, project, member, seq) {
  if (!isValidProjectId(project) || typeof member !== "string" || !member) return seenMap;
  const n = Number(seq);
  if (!Number.isFinite(n) || n <= 0) return seenMap;
  const prevProj = seenMap?.[project] ?? {};
  const prev = prevProj[member] ?? 0;
  if (n <= prev) return seenMap;
  return {
    ...(seenMap ?? {}),
    [project]: {
      ...prevProj,
      [member]: Math.floor(n),
    },
  };
}

function compactSnippet(text, maxLen = 88, parsed = null) {
  const handoff = parsed ?? parseStructuredHandoff(text);
  let candidate = "";
  if (handoff.structured) {
    if (handoff.fields.needs) candidate = `needs: ${handoff.fields.needs}`;
    else if (handoff.fields.task) candidate = `task: ${handoff.fields.task}`;
    else if (handoff.fields.next) candidate = `next: ${handoff.fields.next}`;
    else if (handoff.fields.ref) candidate = `ref: ${handoff.fields.ref}`;
    else candidate = handoff.body;
  } else {
    candidate = String(text ?? "");
  }
  const single = candidate.replace(/\s+/g, " ").trim();
  if (single.length <= maxLen) return single;
  return `${single.slice(0, maxLen - 1)}…`;
}

/** Evaluate whether a single message requires Hub/user attention (single handoff parse). */
function evaluateMessageNeedsYou(message, seenSeq = 0) {
  if (!message) return null;
  if ((message.pending_for ?? []).some((p) => p === "hub" || p === "user")) {
    return { kind: "pending_hub", reason: `pending hub (#${message.seq})`, parsed: null };
  }
  if (message.sender === "hub") return null;
  if (message.seq <= seenSeq) return null;
  if (message.kind === "question") {
    return { kind: "question", reason: `question (#${message.seq})`, parsed: null };
  }
  if (message.kind === "handoff") {
    const parsed = parseStructuredHandoff(message.text);
    if (parsed.structured && parsed.fields.needs) {
      return { kind: "handoff_needs", reason: `needs: ${parsed.fields.needs}`, parsed };
    }
  }
  return null;
}

/** Check if a message requires Hub/user attention (`needs_you`). */
export function isMessageNeedsYou(message, seenByMember = {}) {
  if (!message) return false;
  const seenSeq = seenByMember?.[message.sender] ?? 0;
  return evaluateMessageNeedsYou(message, seenSeq) !== null;
}

/** Check if a message is unread relative to the local per-member seen cursor. */
export function isMessageUnread(message, seenByMember = {}) {
  if (!message || message.sender === "hub") return false;
  const seenSeq = seenByMember?.[message.sender] ?? 0;
  return message.seq > seenSeq;
}

/** Filter messages for the active project board feed (supports 4-state triage filters). */
export function filterMessages(messages, filterId, newestFirst = true, seenByMember = {}) {
  if (!Array.isArray(messages)) return [];
  const filtered = messages.filter((m) => {
    if (filterId === "needs_you") return isMessageNeedsYou(m, seenByMember);
    if (filterId === "unread") return isMessageUnread(m, seenByMember);
    if (filterId === "handoff") return m.kind === "handoff";
    if (filterId === "question") return m.kind === "question";
    if (filterId === "pending") return (m.pending_for?.length ?? 0) > 0;
    return true;
  });
  return newestFirst ? [...filtered].reverse() : [...filtered];
}

/** Resolve full hc terminal address for a member (`machine/t7` for remote, `t7` for local). */
export function memberAddress(member) {
  if (!member?.terminal) return null;
  if (member.terminal.includes("/")) return member.terminal;
  if (!member.host || member.host === "local") return member.terminal;
  return `${member.host}/${member.terminal}`;
}

/**
 * Cross-reference a board member with live Herdr `terminals()` and `panes()`.
 * Returns live OSC 7501 status and safe click action (`pane.focus` or `terminal.peek`).
 */
export function resolveMemberLiveState(member, liveTerminals, livePanes) {
  const address = memberAddress(member);
  const terms = Array.isArray(liveTerminals) ? liveTerminals : [];
  const panes = Array.isArray(livePanes) ? livePanes : [];
  const term = address ? terms.find((t) => t && t.address === address) ?? null : null;
  const pane = address ? panes.find((p) => p && p.terminal === address) ?? null : null;

  let liveStatus = "unbound";
  if (address) {
    if (!term) liveStatus = "offline";
    else if (term.state && term.state !== "live") liveStatus = "finished";
    else liveStatus = term.status === "error" ? "blocked" : term.status || "live";
  }

  let action = null;
  if (pane?.pane) {
    action = { label: "Go to", command: "pane.focus", args: { pane: pane.pane } };
  } else if (address && term && term.state === "live") {
    action = { label: "Peek", command: "terminal.peek", args: { terminal: address } };
  }

  return { address, liveStatus, hasPane: Boolean(pane?.pane), action };
}

/**
 * Hide-style 4-state Attention Triage classifier (`Needs You > Unread > Working > Seen`).
 * Combines board state (`pending_for`, `last_error`, `pending_out`, handoff `needs`),
 * live OSC 7501 terminal state (`blocked`/`working`/`done`/`idle`), and local `seen` cursor.
 */
export function classifyMemberTriage(member, liveState, messages = [], seenSeq = 0) {
  const inbound = messages
    .filter((m) => m.sender === member.name)
    .sort((a, b) => a.seq - b.seq);
  const latestMsg = inbound.length > 0 ? inbound[inbound.length - 1] : null;
  const latestSeq = latestMsg?.seq ?? 0;
  const unreadMsgs = inbound.filter((m) => m.seq > seenSeq);
  const oldestUnread = unreadMsgs.length > 0 ? unreadMsgs[0] : null;

  let pendingHub = null;
  let unreadQuestion = null;
  let unreadNeedsHandoff = null;
  for (const m of inbound) {
    const hit = evaluateMessageNeedsYou(m, seenSeq);
    if (!hit) continue;
    if (hit.kind === "pending_hub" && !pendingHub) pendingHub = { msg: m, ...hit };
    else if (hit.kind === "question" && !unreadQuestion) unreadQuestion = { msg: m, ...hit };
    else if (hit.kind === "handoff_needs" && !unreadNeedsHandoff) unreadNeedsHandoff = { msg: m, ...hit };
  }

  let bucket = "seen";
  let reason = liveState.liveStatus;

  if (liveState.liveStatus === "blocked") {
    bucket = "needs_you";
    reason = "OSC blocked";
  } else if (member.last_error) {
    bucket = "needs_you";
    reason = `error: ${member.last_error}`;
  } else if (pendingHub) {
    bucket = "needs_you";
    reason = pendingHub.reason;
  } else if (unreadQuestion) {
    bucket = "needs_you";
    reason = unreadQuestion.reason;
  } else if (unreadNeedsHandoff) {
    bucket = "needs_you";
    reason = unreadNeedsHandoff.reason;
  } else if (unreadMsgs.length > 0 || (member.pending_out ?? 0) > 0) {
    bucket = "unread";
    reason = unreadMsgs.length > 0 ? `${unreadMsgs.length} unread` : `out:${member.pending_out}`;
  } else if (liveState.liveStatus === "working") {
    bucket = "working";
    reason = "working";
  } else {
    bucket = "seen";
    reason = liveState.liveStatus;
  }

  const snippetSource = unreadNeedsHandoff?.msg ?? unreadQuestion?.msg ?? pendingHub?.msg ?? latestMsg;
  const snippetParsed = snippetSource === unreadNeedsHandoff?.msg ? unreadNeedsHandoff.parsed : null;
  const snippet = snippetSource ? compactSnippet(snippetSource.text, 88, snippetParsed) : "";
  const rank = TRIAGE_BUCKETS.find((b) => b.id === bucket)?.rank ?? 3;

  return {
    member,
    live: liveState,
    bucket,
    rank,
    reason,
    snippet,
    latestSeq,
    unreadCount: unreadMsgs.length,
    oldestUnreadSeq: oldestUnread?.seq ?? null,
    oldestUnreadId: oldestUnread?.id ?? null,
  };
}

/** Build priority-sorted 4-state triage queue and counts for all members in a board. */
export function buildTriageQueue(board, liveTerminals = [], livePanes = [], seenByMember = {}) {
  const counts = { needs_you: 0, unread: 0, working: 0, seen: 0 };
  const buckets = { needs_you: [], unread: [], working: [], seen: [] };
  if (!board || !Array.isArray(board.members)) {
    return { items: [], counts, buckets };
  }

  const items = board.members.map((member) => {
    const live = resolveMemberLiveState(member, liveTerminals, livePanes);
    const seenSeq = seenByMember?.[member.name] ?? 0;
    return classifyMemberTriage(member, live, board.messages ?? [], seenSeq);
  });

  items.sort((a, b) => {
    if (a.rank !== b.rank) return a.rank - b.rank;
    const aSeq = a.oldestUnreadSeq ?? Number.MAX_SAFE_INTEGER;
    const bSeq = b.oldestUnreadSeq ?? Number.MAX_SAFE_INTEGER;
    if (aSeq !== bSeq) return aSeq - bSeq;
    return a.member.name.localeCompare(b.member.name);
  });

  for (const item of items) {
    counts[item.bucket] += 1;
    buckets[item.bucket].push(item);
  }
  return { items, counts, buckets };
}

/** Find oldest unread non-hub message (or fallback to oldest pending message) for `u` jump. */
export function findOldestUnread(board, seenByMember = {}) {
  if (!board || !Array.isArray(board.messages) || board.messages.length === 0) return null;
  const sorted = [...board.messages].sort((a, b) => a.seq - b.seq);
  const unread = sorted.find((m) => isMessageUnread(m, seenByMember));
  if (unread) return unread;
  return sorted.find((m) => (m.pending_for?.length ?? 0) > 0) ?? null;
}

/** Compact relative/clock timestamp for compact feed rows. */
export function formatTimestamp(ts) {
  if (!ts || typeof ts !== "string") return "";
  const m = ts.match(/T(\d{2}:\d{2}:\d{2})/);
  return m ? m[1] : ts.slice(0, 19);
}

/** Label and warning flags for one Host Slots row. */
export function describeSlot(slot) {
  return {
    text: `${slot.host} ${slot.used}/${slot.max} ${slot.allow_write ? "rw" : "ro"}`,
    flags: [slot.denied && "DENIED", !slot.enabled && "OFF", slot.over_cap && "OVER"].filter(Boolean),
  };
}

/** Summarize per-project board counts for Overview tab and header badges. */
export function summarizeBoard(board) {
  if (!board) {
    return {
      totalMessages: 0,
      handoffs: 0,
      questions: 0,
      pendingMessages: 0,
      memberCount: 0,
      errorMembers: 0,
      pendingOutTotal: 0,
      waitingCount: 0,
    };
  }
  return {
    totalMessages: board.messages.length,
    handoffs: board.messages.filter((m) => m.kind === "handoff").length,
    questions: board.messages.filter((m) => m.kind === "question").length,
    pendingMessages: board.messages.filter((m) => m.pending_for.length > 0).length,
    memberCount: board.members.length,
    errorMembers: board.members.filter((m) => Boolean(m.last_error)).length,
    pendingOutTotal: board.members.reduce((sum, m) => sum + (m.pending_out || 0), 0),
    waitingCount: board.waiting.length,
  };
}
