// Pure state, contract validation, per-project isolation, and action helpers for xmsg-board.
// Imported by both GPUI main.js and Node fixture tests (no host-only dependencies).

export const PROJECT_ID_RE = /^[a-z][a-z0-9_-]{0,47}$/;
export const MAX_BODY_BYTES = 3400;
export const COMPOSE_KINDS = ["note", "handoff"];
export const TABS = [
  { id: "board", label: "Board", key: "1" },
  { id: "members", label: "Members", key: "2" },
  { id: "overview", label: "Overview", key: "3" },
];
export const FILTERS = [
  { id: "all", label: "All" },
  { id: "handoff", label: "Handoff" },
  { id: "question", label: "Question" },
  { id: "pending", label: "Pending" },
];

export function isValidProjectId(id) {
  return typeof id === "string" && PROJECT_ID_RE.test(id);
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

/** Resolve xmsg CLI binary, state root, and initial project without personal hardcoded paths. */
export function resolveConfig(modProps, sharedCfg, homeDir) {
  const p = modProps && typeof modProps === "object" ? modProps : {};
  const s = sharedCfg && typeof sharedCfg === "object" ? sharedCfg : {};
  const cleanHome = nonEmptyString(homeDir)?.replace(/\/+$/, "") ?? null;
  const defaultBin = cleanHome ? `${cleanHome}/.local/bin/herdr-xmsg` : "herdr-xmsg";
  const bin = nonEmptyString(p.bin) ?? nonEmptyString(s.bin) ?? defaultBin;
  const root = nonEmptyString(p.root) ?? nonEmptyString(s.root) ?? `${cleanHome ?? "~"}/.local/state/herdr-xmsg`;
  const rawProject = nonEmptyString(p.project) ?? nonEmptyString(s.project) ?? null;
  const project = rawProject && isValidProjectId(rawProject) ? rawProject : null;
  return { bin, root, project };
}

function nonEmptyString(v) {
  return typeof v === "string" && v.trim().length > 0 ? v.trim() : null;
}

/** Build frozen CLI argv arrays. Never passes --wake (Q4: auto-wake OFF by default). */
export function buildListProjectsArgs(root) {
  return ["--root", String(root), "list-projects"];
}

export function buildBoardArgs(root, project) {
  if (!isValidProjectId(project)) throw new Error(`Invalid project id: ${String(project)}`);
  return ["--root", String(root), "--project", project, "board"];
}

export function buildSyncArgs(root, project) {
  if (!isValidProjectId(project)) throw new Error(`Invalid project id: ${String(project)}`);
  return ["--root", String(root), "--project", project, "sync"];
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

/** Validate compose fields before invoking `herdr-xmsg send|handoff`. */
export function validateCompose({ project, to, kind, text, members = [] }) {
  if (!isValidProjectId(project)) return "Select a valid project first";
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
export function buildSendArgs(root, project, { kind = "note", to, messageId, text }) {
  if (!isValidProjectId(project)) throw new Error(`Invalid project id: ${String(project)}`);
  if (!COMPOSE_KINDS.includes(kind)) throw new Error(`Invalid kind: ${String(kind)}`);
  if (!isValidProjectId(to)) throw new Error(`Invalid recipient: ${String(to)}`);
  if (!isValidProjectId(messageId)) throw new Error(`Invalid message-id: ${String(messageId)}`);
  const body = typeof text === "string" ? text.trim() : "";
  if (!body || utf8ByteLength(body) > MAX_BODY_BYTES) {
    throw new Error(`Invalid body length (1..${MAX_BODY_BYTES} UTF-8 bytes required)`);
  }
  const verb = kind === "handoff" ? "handoff" : "send";
  return [
    "--root",
    String(root),
    "--project",
    project,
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

/** Parse and validate frozen `list-projects` JSON array. */
export function parseProjectList(rawJson) {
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
    if (!isValidProjectId(item)) continue;
    if (!seen.has(item)) {
      seen.add(item);
      out.push(item);
    }
  }
  return out;
}

/**
 * Parse and strictly validate frozen `board` JSON object.
 * Enforces per-project isolation: rejects payloads whose `project` does not match `expectedProject`.
 */
export function parseBoardSnapshot(rawJson, expectedProject) {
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
  const members = Array.isArray(parsed.members)
    ? parsed.members
        .filter((m) => m && typeof m === "object" && typeof m.name === "string")
        .map((m) => ({
          name: m.name,
          host: typeof m.host === "string" && m.host ? m.host : "local",
          terminal: typeof m.terminal === "string" && m.terminal ? m.terminal : null,
          last_error: typeof m.last_error === "string" && m.last_error ? m.last_error : null,
          pending_out: Number.isFinite(Number(m.pending_out)) ? Math.max(0, Number(m.pending_out)) : 0,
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

  return { project, room, members, waiting, pending, messages };
}

/** Pick active project cleanly when project list updates, preserving current selection if valid. */
export function selectActiveProject(projects, currentProject, preferredProject) {
  if (!Array.isArray(projects) || projects.length === 0) return null;
  if (currentProject && projects.includes(currentProject)) return currentProject;
  if (preferredProject && projects.includes(preferredProject)) return preferredProject;
  return projects[0];
}

/** Filter messages for the active project board feed (newest-first optional). */
export function filterMessages(messages, filterId, newestFirst = true) {
  if (!Array.isArray(messages)) return [];
  const filtered = messages.filter((m) => {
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

/** Compact relative/clock timestamp for compact feed rows. */
export function formatTimestamp(ts) {
  if (!ts || typeof ts !== "string") return "";
  const m = ts.match(/T(\d{2}:\d{2}:\d{2})/);
  return m ? m[1] : ts.slice(0, 19);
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
