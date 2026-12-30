"""Which terminals make up each Herdr space, and which project a (machine, space id) belongs to."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from mailbox_io import private, read, save
from xmsg_store import check_state_parents, default_root, host_block, list_projects, open_lock

SPACE_RE = re.compile(r"sp[0-9a-f]{32}")
HEAD_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")  # SHA-1 or SHA-256 repository
SHA256_RE = re.compile(r"[0-9a-f]{64}")
QUERY_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, TimeoutError, subprocess.SubprocessError)


def host_of(address):
    return address.rpartition("/")[0] or "local"


def qualify(address, parent):
    """`parent` as an address on the machine of `address` ('t54' seen from 'gpu/t9' is 'gpu/t54')."""
    host = address.rpartition("/")[0]
    return parent if "/" in parent or not host else f"{host}/{parent}"


def route_address(route):
    terminal = route.get("terminal")
    if not terminal:
        return None
    return terminal if route.get("host") == "local" else f"{route.get('host')}/{terminal}"


def live_terminals(invoke_fn):
    listed = json.loads(invoke_fn(["hc", "ls", "--json"], limit=6))
    rows = listed if isinstance(listed, list) else listed["terminals"]
    return {row["address"]: row for row in rows if row.get("state") == "live"}


def terminal_labels(addresses, invoke_fn):
    """{address: labels}; None where `hc get` failed. `hc ls` itself carries no labels."""
    def one(address):
        try:
            return address, json.loads(invoke_fn(["hc", "get", address, "--json"], limit=6)).get("labels") or {}
        except QUERY_ERRORS:
            return address, None

    with ThreadPoolExecutor(12) as pool:
        return dict(pool.map(one, addresses))


def resolve_space(address, live, labels):
    """(space id, None) from the terminal's own label, else from its nearest live parent; (None, reason) otherwise."""
    seen, current = set(), address
    while current not in seen:
        seen.add(current)
        own = labels.get(current)
        if own is None:
            return None, "get_failed"
        if own.get("herdr.space"):
            return own["herdr.space"], None
        parent = live[current].get("parent")
        if not parent:
            return None, "no_label"
        current = qualify(current, parent)
        if current not in live:
            return None, "parent_not_live"
    return None, "cycle"


def load_projects(root):
    """({slug: project.json}, [slugs that could not be read]) for every project that is not archived."""
    states, unreadable = {}, []
    base = root if root is not None else default_root()
    try:
        rows = list_projects(root, include_archived=False)
    except (OSError, ValueError):  # one corrupt project.json fails the whole listing
        return {}, ["(project list)"]
    for row in rows:
        folder = Path(row["repo"]) / ".xmsg" if row["repo"] else base / row["project"]
        try:
            if row.get("missing"):
                raise ValueError("missing")
            private(folder, create=False)
            state = read(folder / "project.json", None)
            if not isinstance(state, dict):
                raise ValueError("invalid project.json")
            states[row["project"]] = state
        except (OSError, ValueError):
            unreadable.append(row["project"])
    return states, unreadable


def discover(invoke_fn, *, root=None, name=None, host=None, projects=None):
    """Read only: one row per (machine, space id) with its Mains and the project bound to it."""
    live = live_terminals(invoke_fn)
    if host:
        live = {a: t for a, t in live.items() if host_of(a) == host}
    labels = terminal_labels(list(live), invoke_fn)
    states, unreadable = load_projects(root) if projects is None else (projects, [])
    bound = {(s["host"], s["space"]): (slug, st) for slug, st in states.items() for s in st.get("spaces", [])}
    spaces, unresolved = {}, []
    for address, terminal in sorted(live.items()):
        space, reason = resolve_space(address, live, labels)
        if space is None:
            unresolved.append({"address": address, "reason": reason})
            continue
        key = (host_of(address), space)
        row = spaces.setdefault(key, {"host": key[0], "space": space, "label": None, "terminals": 0,
                                      "inherited": 0, "roots": [], "addresses": []})
        row["terminals"] += 1
        row["addresses"].append(address)
        if (labels[address] or {}).get("herdr.space"):
            where = terminal.get("where") or labels[address].get("where")
            row["label"] = row["label"] or (where.partition(" / ")[0] if where else None)
        else:
            row["inherited"] += 1
        if not terminal.get("parent"):
            # A hint only: a Main's folder need not be its repository.
            hint = re.sub(r"^/(?:home|Users)/[^/]+", "~", terminal.get("cwd") or "") or None
            row["roots"].append({"address": address, "agent": terminal.get("agent"), "repo_hint": hint})
    rows = []
    for key, row in sorted(spaces.items()):
        if name and name.lower() not in (row["label"] or "").lower():
            continue
        slug, state = bound.get(key, (None, {}))
        addresses = set(row.pop("addresses"))
        row["project"] = slug
        row["registered"] = sorted(member for member, route in state.get("routes", {}).items()
                                   if route_address(route) in addresses)
        rows.append(row)
    return {"spaces": rows, "unresolved": unresolved, "unreadable_projects": unreadable}


def _repo_path(value):
    if value is None:
        return None
    if not value.startswith(("~/", "/")) or ".." in value.split("/") or any(ord(c) < 32 for c in value):
        raise ValueError("a repository path must start with ~/ or / and contain no '..'")
    return value


def bind(project, host, space, repo, mac_repo, *, root, invoke_fn):
    """Record that (host, space) belongs to this project. Registers no member and sends nothing."""
    project._require_writable()
    project._require_host(host)
    if not SPACE_RE.fullmatch(space):
        raise ValueError("invalid space id (sp + 32 hex digits, see space-discover)")
    repo, mac_repo = _repo_path(repo), _repo_path(mac_repo)
    rows = project.state.get("spaces", [])
    for row in rows:
        if (row["host"], row["space"]) == (host, space):
            if repo not in (None, row["repo"]) or mac_repo not in (None, row["mac_repo"]):
                raise ValueError("binding conflict: space-unbind first to change the repository")
            return row
    base = root if root is not None else default_root()
    if root is None:
        check_state_parents(True)
        private(base, create=True)
    # One lock for all projects, so two of them cannot claim the same space at once.
    lock = open_lock(base / "spaces.lock", project.deadline())
    try:
        states, unreadable = load_projects(root)
        if unreadable:
            raise ValueError(f"cannot check other bindings, unreadable project(s): {', '.join(unreadable)}")
        for slug, state in states.items():
            if slug != project.project_id and any((s["host"], s["space"]) == (host, space)
                                                  for s in state.get("spaces", [])):
                raise ValueError(f"space is already bound to project {slug}")
        found = discover(invoke_fn, host=host, projects=states)["spaces"]
        match = [row for row in found if row["space"] == space]
        if not match:
            raise ValueError(f"no live terminal of that space on {host}")
        row = {"host": host, "space": space, "label": match[0]["label"], "repo": repo, "mac_repo": mac_repo}
        project.state["spaces"] = [*rows, row]
        save(project.path, project.state)
        return row
    finally:
        os.close(lock)


def unbind(project, host, space):
    """Remove the mapping only: routes, mailboxes and messages stay."""
    project._require_writable()
    rows = project.state.get("spaces", [])
    kept = [row for row in rows if (row["host"], row["space"]) != (host, space)]
    if len(kept) == len(rows):
        raise ValueError("unknown binding")
    project.state["spaces"] = kept
    save(project.path, project.state)
    return {"project": project.project_id, "unbound": {"host": host, "space": space}}


# Runs on whichever machine holds a clone: argv = repo [other_head]. It only reads committed objects and the
# index (no fetch, merge or copy) and never prints a remote URL, only its hash.
SYNC_HELPER = r"""
import hashlib, json, os, re, subprocess, sys

FILE_MAX, TOTAL_MAX = 2 * 1024 * 1024, 10 * 1024 * 1024
repo = os.path.expanduser(sys.argv[1])
other = sys.argv[2] if len(sys.argv) > 2 else ""
env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")


def git(*args, data=None):
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", repo, *args], input=data,
                          capture_output=True, env=env)


def text(*args):
    r = git(*args)
    return r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else None


def stop(reason):
    print(json.dumps({"error": reason}))
    sys.exit(0)


def origin_hash(url):
    if not url:
        return None
    scheme = url.partition("://")[0].lower() if "://" in url else ""
    url = re.sub(r"^[A-Za-z0-9+.-]+://", "", url)
    url = re.sub(r"^[^/]*@", "", url)
    head, slash, tail = url.partition("/")
    if scheme:
        port = re.search(r":([0-9]*)$", head)
        if port:
            head = head[:port.start()]
            if port.group(1) not in ("", {"ssh": "22", "https": "443", "http": "80", "git": "9418"}.get(scheme)):
                head += ":" + port.group(1)
        url = head.lower() + slash + tail
    elif ":" in head:
        host, _, first = head.partition(":")
        url = host.lower() + "/" + (first + slash + tail).lstrip("/")
    url = re.sub(r"([.]git)?/*$", "", url)
    return hashlib.sha256(url.encode()).hexdigest()


def samples(commit):
    listed = git("ls-tree", "-r", "-l", "-z", commit, "--", "tests/fixtures", "samples")
    if listed.returncode:
        return {"error": "ls_tree_failed"}
    files, reasons, total = [], set(), 0
    for record in listed.stdout.split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        mode, kind, blob, size = meta.split()
        if kind == b"blob" and not size.isdigit():
            return {"error": "ls_tree_failed"}
        if mode == b"120000":
            reasons.add("sample_symlink")
        elif kind != b"blob":
            reasons.add("sample_submodule")
        else:
            total += int(size)
            if int(size) > FILE_MAX:
                reasons.add("sample_file_too_big")
            files.append((path.decode("utf-8", "replace"), blob, int(size)))
    if total > TOTAL_MAX:
        reasons.add("sample_total_too_big")
    manifest = []
    wanted = [f for f in files if f[2] <= FILE_MAX] if total <= TOTAL_MAX else []
    if wanted:
        batch = git("cat-file", "--batch", data=b"".join(blob + b"\n" for _, blob, _ in wanted))
        if batch.returncode:
            return {"error": "cat_file_failed"}
        out, at = batch.stdout, 0
        for path, blob, size in wanted:
            end = out.find(b"\n", at)
            if end < 0 or out[at:end].split() != [blob, b"blob", b"%d" % size]:
                return {"error": "cat_file_failed"}
            content = out[end + 1:end + 1 + size]
            at = end + size + 2
            if len(content) != size:
                return {"error": "cat_file_failed"}
            if content.startswith(b"version https://git-lfs.github.com/spec/"):
                reasons.add("sample_lfs_pointer")
            manifest.append({"path": path, "bytes": size, "sha256": hashlib.sha256(content).hexdigest()})
    return {"files": len(files), "bytes": total, "reasons": sorted(reasons), "manifest": manifest}


top = text("rev-parse", "--show-toplevel") if os.path.isdir(repo) else None
if not top:
    stop("no_repo")
if not os.path.samefile(top, repo):  # sample paths are relative to the root
    stop("not_repo_root")
head = text("rev-parse", "--verify", "HEAD")
if not head:
    stop("no_commit")
status = git("status", "--porcelain", "--untracked-files=normal")
if status.returncode:
    stop("status_failed")
lines = status.stdout.splitlines()
untracked = sum(line.startswith(b"??") for line in lines)
report = {"head": head, "branch": text("symbolic-ref", "-q", "--short", "HEAD"),
          "origin": origin_hash(text("config", "--get", "remote.origin.url")),
          "dirty": len(lines) - untracked, "untracked": untracked}
if re.fullmatch(r"[0-9a-f]{40,64}", other) and other != head:
    if git("cat-file", "-e", other + "^{commit}").returncode == 0:
        report["has_other"] = True
        report["ahead"] = git("merge-base", "--is-ancestor", other, head).returncode == 0
        report["behind"] = git("merge-base", "--is-ancestor", head, other).returncode == 0
        if report["ahead"]:
            report["samples"] = samples(head)
print(json.dumps(report))
"""


def _inspect(host, repo, other, invoke_fn):
    if host == "local":
        command = [sys.executable, "-B", "-c", SYNC_HELPER, repo, other]
    else:
        command = ["hc", "exec", "--on", host, "--timeout", "18", "--", "python3", "-B", "-c", SYNC_HELPER, repo, other]
    report = json.loads(invoke_fn(command, limit=20))
    if not _well_formed(report):
        raise ValueError("unexpected answer")
    return report


def _count(value):
    return type(value) is int and value >= 0  # a bool is not a count


def _well_formed(report):
    """True only for what SYNC_HELPER prints: a truthy string or a missing sample list must not read as eligible."""
    if not isinstance(report, dict):
        return False
    if "error" in report:
        return isinstance(report["error"], str)
    head = report.get("head")
    if not (isinstance(head, str) and HEAD_RE.fullmatch(head) and all(_count(report.get(k)) for k in ("dirty", "untracked"))
            and all(k in report and isinstance(report[k], (str, type(None))) for k in ("branch", "origin"))
            and all(isinstance(report[k], bool) for k in ("has_other", "ahead", "behind") if k in report)):
        return False
    if "samples" not in report:
        return report.get("ahead") is not True
    return _well_formed_samples(report["samples"])


def _well_formed_samples(sample):
    if not isinstance(sample, dict):
        return False
    if "error" in sample:
        return isinstance(sample["error"], str)
    manifest, reasons = sample.get("manifest"), sample.get("reasons")
    if not (_count(sample.get("files")) and _count(sample.get("bytes")) and isinstance(manifest, list)
            and isinstance(reasons, list) and all(isinstance(r, str) for r in reasons)):
        return False
    if not all(isinstance(f, dict) and isinstance(f.get("path"), str) and _count(f.get("bytes"))
               and isinstance(f.get("sha256"), str) and SHA256_RE.fullmatch(f["sha256"]) for f in manifest):
        return False
    files, total = len(manifest), sum(f["bytes"] for f in manifest)
    if reasons:  # a refused sample set may be listed only in part
        return files <= sample["files"] and total <= sample["bytes"]
    return (files, total) == (sample["files"], sample["bytes"])


def _compare(row, limits, invoke_fn, manifest):
    """(entry, failed) for one bound space: the clone on its host against the Mac clone."""
    entry = {"host": row["host"], "space": row["space"], "label": row["label"], "state": "unknown",
             "eligible": False, "reasons": []}
    blocked = host_block(limits, row["host"])
    if blocked:  # a denied, disabled or unlisted (strict) host is never contacted
        return dict(entry, state="blocked", reasons=[blocked]), False
    if not row["repo"] or not row["mac_repo"]:
        return dict(entry, state="unbound_repo", reasons=["unbound_repo"]), False
    side, server = "mac", {}
    try:
        mac = _inspect("local", row["mac_repo"], "", invoke_fn)
        if "error" not in mac:
            side = "server"
            server = _inspect(row["host"], row["repo"], mac["head"], invoke_fn)
            if "error" not in server:
                side, pinned = "mac", mac["head"]
                mac = _inspect("local", row["mac_repo"], server["head"], invoke_fn)
                # The server was compared with the first HEAD; an answer about another one proves nothing.
                if "error" not in mac and mac["head"] != pinned:
                    return dict(entry, reasons=["mac_head_changed"]), False
    except ValueError:
        return dict(entry, reasons=[f"{side}:bad_answer"]), True
    except QUERY_ERRORS:
        return dict(entry, reasons=[f"{side}:unreachable"]), True
    errors = [f"{name}:{report['error']}" for name, report in (("server", server), ("mac", mac)) if "error" in report]
    if errors:
        return dict(entry, reasons=errors), True

    if server["head"] == mac["head"]:
        state = "same"
    elif server.get("ahead") or mac.get("behind"):
        state = "server_ahead"
    elif mac.get("ahead") or server.get("behind"):
        state = "mac_ahead"
    elif server.get("has_other") or mac.get("has_other"):
        state = "diverged"
    else:
        state = "unknown"  # neither clone has the other's commit
    ahead_side = {"server_ahead": "server", "mac_ahead": "mac"}.get(state)
    ahead = {"server": server, "mac": mac}.get(ahead_side, {})
    sample = ahead.get("samples")
    checks = {
        "same_origin": bool(server["origin"]) and server["origin"] == mac["origin"],
        "branch_match": bool(server["branch"]) and server["branch"] == mac["branch"],
    }
    reasons = [name.replace("same_", "other_").replace("_match", "_mismatch") for name, ok in checks.items() if not ok]
    reasons += [f"{name}_{kind}" for kind in ("dirty", "untracked")
                for name, report in (("server", server), ("mac", mac)) if report[kind]]
    broken = bool(sample) and "error" in sample
    if not ahead_side:
        reasons.append(state)
    elif broken:
        reasons.append(f"{ahead_side}:{sample['error']}")
    elif not sample:
        reasons.append("sample_unchecked")
    else:
        reasons += sample["reasons"]
    entry.update(checks, state=state, eligible=not reasons, reasons=reasons,
                 head={"server": server["head"], "mac": mac["head"]},
                 branch={"server": server["branch"], "mac": mac["branch"]},
                 dirty={"server": server["dirty"], "mac": mac["dirty"]},
                 untracked={"server": server["untracked"], "mac": mac["untracked"]})
    if sample and not broken:
        entry["samples"] = {"files": sample["files"], "bytes": sample["bytes"]}
        if manifest:
            entry["samples"]["manifest"] = sample["manifest"]
    return entry, broken


def sync_plan(rows, limits, *, invoke_fn, host=None, manifest=False):
    """(entries, failed). Shows differences only: nothing is fetched, merged or copied."""
    rows = [row for row in rows if not host or row["host"] == host]
    with ThreadPoolExecutor(max(1, min(4, len(rows)))) as pool:
        done = list(pool.map(lambda row: _compare(row, limits, invoke_fn, manifest), rows))
    return [entry for entry, _ in done], any(failed for _, failed in done)


def sync_status(board, rows, routes, limits, *, invoke_fn, local_only=False):
    """(report, failed): pending messages and code differences side by side, never merged into one verdict."""
    wanted = [row for row in rows if not local_only or row["host"] == "local"]
    askable = [row for row in wanted if not host_block(limits, row["host"])]
    found, failed_hosts = {}, set()
    for host in sorted({row["host"] for row in askable}):
        try:
            report = discover(invoke_fn, host=host, projects={})
        except QUERY_ERRORS:
            failed_hosts.add(host)
            continue
        if any(u["reason"] == "get_failed" for u in report["unresolved"]):
            failed_hosts.add(host)  # a terminal we could not read may belong to any space there
        for space in report["spaces"]:
            found[host, space["space"]] = space
    plan, plan_failed = sync_plan(wanted, limits, invoke_fn=invoke_fn)
    codes = {(e["host"], e["space"]): e for e in plan}
    spaces = []
    for row in rows:
        key = (row["host"], row["space"])
        known = row in askable and row["host"] not in failed_hosts
        roots = {root["address"] for root in found.get(key, {}).get("roots", [])}
        code = codes.get(key, {"state": "skipped", "eligible": False, "reasons": ["local_only"]})
        spaces.append({
            "host": row["host"], "space": row["space"], "label": row["label"],
            "live": key in found if known else None,
            "main_registered": any(route_address(r) in roots for r in routes.values()) if known else None,
            "code": {name: code[name] for name in ("state", "eligible", "reasons")},
        })
    messages = {"pending": board["pending"],
                "members": [{name: m[name] for name in ("name", "host", "pending_out", "last_error")}
                            for m in board["members"]]}
    return {"project": board["project"], "messages": messages, "spaces": spaces}, bool(failed_hosts) or plan_failed
