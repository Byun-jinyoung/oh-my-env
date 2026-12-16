// Local (fs.watch on parent dir, atomic-rename safe) and remote (2s single-flight stat) Live Reload watcher.
import { realpathSync, statSync, watch } from "node:fs";
import { basename, dirname, resolve } from "node:path";

function localSig(file) {
  try {
    const s = statSync(file);
    return s.isFile() ? `${s.mtimeMs}:${s.size}:${s.ino}` : null;
  } catch {
    return null;
  }
}

export function createFileWatcher({
  target,
  extraFiles = [],
  onChange,
  debounceMs = 150,
  remotePollMs = 2000,
  maxBackoffMs = 30000,
  isPaused = () => false,
  statRemoteFn = null,
} = {}) {
  let closed = false;
  if (!target || typeof onChange !== "function") return { close() {} };

  if (target.machine) {
    if (typeof statRemoteFn !== "function") return { close() {} };
    let lastSig = null;
    let polling = false;
    let delay = remotePollMs;
    let timer = null;
    const armNext = () => {
      if (closed) return;
      clearTimeout(timer);
      timer = setTimeout(poll, delay);
      timer.unref?.();
    };
    const poll = async () => {
      if (closed || polling) return;
      if (isPaused()) {
        delay = remotePollMs;
        armNext();
        return;
      }
      polling = true;
      try {
        const res = await statRemoteFn(target, { timeout: 3000 });
        delay = remotePollMs;
        if (!closed && res) {
          const sig = `${res.mtimeNs}:${res.size}`;
          if (lastSig === null) lastSig = sig;
          else if (sig !== lastSig) {
            lastSig = sig;
            onChange();
          }
        }
      } catch {
        delay = Math.min(maxBackoffMs, delay * 2);
      } finally {
        polling = false;
        armNext();
      }
    };
    poll();
    return {
      close() {
        if (closed) return;
        closed = true;
        clearTimeout(timer);
      },
    };
  }

  let watchedFile = resolve(target.file);
  try { watchedFile = realpathSync(watchedFile); } catch {}
  const dir = dirname(watchedFile);
  const files = new Set([watchedFile]);
  for (const rel of extraFiles) {
    if (typeof rel !== "string" || !rel) continue;
    let full = resolve(dir, rel);
    try { full = realpathSync(full); } catch {}
    files.add(full);
  }
  const sigs = new Map([...files].map((f) => [f, localSig(f)]));
  const byDir = new Map();
  for (const f of files) {
    const d = dirname(f);
    let names = byDir.get(d);
    if (!names) byDir.set(d, (names = new Set()));
    names.add(basename(f));
  }
  let timer = null;
  const handles = [];

  const schedule = () => {
    if (closed) return;
    clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      if (closed || isPaused()) return;
      let changed = false;
      for (const [f, prev] of sigs) {
        const sig = localSig(f);
        if (sig && sig !== prev) {
          sigs.set(f, sig);
          changed = true;
        }
      }
      if (changed) onChange();
    }, debounceMs);
    timer.unref?.();
  };

  for (const [d, names] of byDir) {
    try {
      const h = watch(d, { persistent: false }, (_ev, fname) => {
        if (!fname || names.has(fname)) schedule();
      });
      h.on("error", () => {});
      handles.push(h);
    } catch {}
  }
  if (!handles.length) return { close() {} };

  return {
    close() {
      if (closed) return;
      closed = true;
      clearTimeout(timer);
      for (const h of handles) {
        try { h.close(); } catch {}
      }
    },
  };
}
