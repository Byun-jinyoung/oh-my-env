"""Which terminals make up each Herdr space, and which project a (machine, space id) belongs to."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

from mailbox_io import private, read, save
from xmsg_store import check_state_parents, default_root, host_block, host_rule, list_projects, open_lock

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


# Runs on whichever machine holds a clone. SYNC_COMMON + SYNC_HELPER reads for sync-plan; SYNC_COMMON +
# APPLY_HELPER is sync-apply. No helper fetches from a remote or pushes, and none prints a remote URL, only its hash.
SYNC_COMMON = r"""
import hashlib, json, os, re, subprocess, sys

FILE_MAX, TOTAL_MAX = 2 * 1024 * 1024, 10 * 1024 * 1024
LFS_SPECS = (b"version https://git-lfs.github.com/spec/", b"version https://hawser.github.com/spec/",
             b"version http://git-media.io/v/")
ALLOWED_DIRS = (b".claude/", b".codegraph/", b".serena/", b".omo/")  # untracked here, or any .DS_Store, is ignored
env = {k: v for k, v in os.environ.items() if k not in (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR", "GIT_NAMESPACE")}
env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
repo = None


def git(*args, data=None, extra=None):
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-C", repo, *args],
                          input=data, capture_output=True, env=dict(env, **(extra or {})))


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


def status_entries(*more):
    listed = git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none", *more)
    if listed.returncode:
        stop("status_failed")
    fields, entries = iter(listed.stdout.split(b"\0")), []
    for field in fields:
        if field:
            code = field[:2]
            if b"R" in code or b"C" in code:
                next(fields, None)  # the second path of a rename or copy
            entries.append((code, field[3:]))
    return entries


def allowed_untracked(path):
    return path.startswith(ALLOWED_DIRS) or path.rsplit(b"/", 1)[-1] == b".DS_Store"


def open_repo(path):
    global repo
    repo = os.path.expanduser(path)
    top = text("rev-parse", "--show-toplevel") if os.path.isdir(repo) else None
    if not top:
        stop("no_repo")
    if not os.path.samefile(top, repo):  # sample paths are relative to the root
        stop("not_repo_root")
    head = text("rev-parse", "--verify", "HEAD")
    if not head:
        stop("no_commit")
    entries = status_entries()
    untracked = [p for code, p in entries if code == b"??"]
    skipped = sum(map(allowed_untracked, untracked))
    return head, {"head": head, "branch": text("symbolic-ref", "-q", "--short", "HEAD"),
                  "origin": origin_hash(text("config", "--get", "remote.origin.url")),
                  "dirty": len(entries) - len(untracked), "blocking_untracked": len(untracked) - skipped,
                  "ignored_untracked": skipped}


def samples(commit, extra=None):
    listed = git("ls-tree", "-r", "-l", "-z", commit, "--", "tests/fixtures", "samples", extra=extra)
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
        batch = git("cat-file", "--batch", data=b"".join(blob + b"\n" for _, blob, _ in wanted), extra=extra)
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
            if content.startswith(LFS_SPECS):
                reasons.add("sample_lfs_pointer")
            manifest.append({"path": path, "bytes": size, "sha256": hashlib.sha256(content).hexdigest()})
    return {"files": len(files), "bytes": total, "reasons": sorted(reasons), "manifest": manifest}
"""

SYNC_HELPER = SYNC_COMMON + r"""
other = sys.argv[2] if len(sys.argv) > 2 else ""
head, report = open_repo(sys.argv[1])
if re.fullmatch(r"[0-9a-f]{40,64}", other) and other != head:
    if git("cat-file", "-e", other + "^{commit}").returncode == 0:
        report["has_other"] = True
        report["ahead"] = git("merge-base", "--is-ancestor", other, head).returncode == 0
        report["behind"] = git("merge-base", "--is-ancestor", head, other).returncode == 0
        if report["ahead"]:
            report["samples"] = samples(head)
print(json.dumps(report))
"""

# argv = mode repo ...  state: ref sender_head | pack: head branch origin receiver_head send, the receiver's commits
# on stdin | take: ref head branch origin new old_ref bytes sha256 samples_digest, bundle on stdin (bytes 0: the
# receiver holds new already) | ff: ref head branch origin new. Only take and ff write: objects, the one
# refs/xmsg ref, then a fast-forward.
APPLY_HELPER = SYNC_COMMON + r"""
import shutil, stat, tempfile, time, unicodedata

BUNDLE_MAX = 7 * 1024 * 1024  # hc exec cuts output at 8 MB and still exits 0
HAVE_MAX = 100000  # commits named to the sender; more would not fit through hc exec, so refuse, never truncate
MARKER = ".herdr-xmsg-tmp"


def digest(sample):
    return hashlib.sha256(json.dumps(sample.get("manifest"), sort_keys=True).encode()).hexdigest()


def content(commit, extra=None):
    sample = samples(commit, extra)
    if "error" in sample:
        stop(sample["error"])
    return sample


def ancestor(old, new, extra=None):
    return git("merge-base", "--is-ancestor", old, new, extra=extra).returncode == 0


def held_by_a_ref(commit):
    # Reachable from a ref, so its history is complete; an object that merely exists may not be.
    listed = git("for-each-ref", "--contains", commit, "--format=%(refname)")
    return listed.returncode == 0 and bool(listed.stdout.strip())


def inspect_range(span, revs=None, extra=None):
    # Every commit of the range counts, merges and since-deleted files included: all of them travel.
    raw = git("log", "--raw", "-m", "--root", "--no-renames", "--no-abbrev", "--ignore-submodules=none",
              "--format=", *span, data=revs, extra=extra)
    listed = git("rev-list", "--objects", *span, data=revs, extra=extra)
    if raw.returncode or listed.returncode:
        stop("range_failed")
    modes = {line.split()[1] for line in raw.stdout.splitlines() if line.startswith(b":")}
    reasons = {name for mode, name in ((b"120000", "symlink"), (b"160000", "submodule")) if mode in modes}
    checked = git("cat-file", "--batch-check", extra=extra,
                  data=b"".join(line.split()[0] + b"\n" for line in listed.stdout.splitlines() if line))
    rows = [line.split() for line in checked.stdout.splitlines()]
    if checked.returncode or any(len(row) != 3 for row in rows):
        stop("range_failed")
    blobs = {oid: int(size) for oid, kind, size in rows if kind == b"blob"}
    if any(size > FILE_MAX for size in blobs.values()):
        reasons.add("file_too_big")
    small = [oid for oid, size in blobs.items() if size < 1024]  # an LFS pointer is below 1 KiB
    if small:
        batch = git("cat-file", "--batch", data=b"".join(oid + b"\n" for oid in small), extra=extra)
        if batch.returncode:
            stop("range_failed")
        if any(part.partition(b"\n")[2].startswith(LFS_SPECS)
               for part in re.split(rb"(?m)^(?=[0-9a-f]{40,64} blob [0-9]+$)", batch.stdout)):
            reasons.add("lfs_pointer")
    return reasons, sum(blobs.values())


def must_be(head, report, expected, branch, origin):
    if head != expected:
        stop("head_changed")
    if (report["branch"] or "") != branch:
        stop("branch_changed")
    if (report["origin"] or "") != origin:
        stop("origin_changed")
    if report["dirty"] or report["blocking_untracked"]:
        stop("not_clean")


def ref_value(ref):
    # "" only for a ref known to be absent. git also says "no such ref" (rc 1) for a loose ref it cannot open or
    # parse, so the file has to be missing too.
    found = git("rev-parse", "-q", "--verify", ref)
    if found.returncode == 0:
        return found.stdout.decode("ascii", "replace").strip()
    where = git("rev-parse", "--git-path", ref)
    if found.returncode == 1 and not where.returncode:
        try:
            info = os.lstat(os.path.join(repo, where.stdout.decode("utf-8", "surrogateescape").rstrip("\n")))
        except FileNotFoundError:
            return ""
        except OSError:
            info = None
        if info and stat.S_ISDIR(info.st_mode):  # a folder is not a ref; git clears an empty one on update
            return ""
    stop("ref_unreadable")


def state(ref, sender_head):
    head, report = open_repo(sys.argv[2])
    if ref:
        if git("check-ref-format", ref).returncode:
            stop("bad_ref")
        report["ref"] = ref_value(ref)
        report["contains"] = ancestor(sender_head, head)
        report["behind"] = ancestor(head, sender_head)
        report["held"] = held_by_a_ref(sender_head)
        report["have"] = []
        if not (report["contains"] or report["held"]):
            report["have"] = (text("rev-list", "--max-count=%d" % (HAVE_MAX + 1), "--all") or "").split()
            if len(report["have"]) > HAVE_MAX:
                stop("history_too_large")
    print(json.dumps(report))


def pack_objects(revs, limit):
    # The pack of exactly these revisions, or None as soon as it passes the limit.
    with subprocess.Popen(["git", "-c", "core.hooksPath=/dev/null", "-C", repo, "pack-objects", "-q", "--stdout",
                           "--revs", "--thin", "--delta-base-offset"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env) as process:
        process.stdin.write(revs)
        process.stdin.close()
        out = process.stdout.read(limit + 1)
        if len(out) > limit:
            process.kill()
            return None
    if process.returncode:
        stop("bundle_failed")
    return out


def pack(expected, branch, origin, receiver_head, send):
    have = json.load(sys.stdin)
    head, report = open_repo(sys.argv[2])
    must_be(head, report, expected, branch, origin)
    mine = set((text("rev-list", head) or "").split())
    common = [commit for commit in have if commit in mine]
    if not common:
        stop("no_common_base")
    revs = "".join([head + "\n", *("^" + commit + "\n" for commit in common)]).encode()
    reasons, total = inspect_range(["--stdin"], revs)
    sample = content(head)
    reasons |= set(sample["reasons"])
    listed = git("rev-list", "--boundary", "--stdin", data=revs)
    if listed.returncode:
        stop("range_failed")
    bases = [line[1:].decode() for line in listed.stdout.splitlines() if line.startswith(b"-")]
    out = {"head": head, "bases": bases, "fast_forward": receiver_head in mine, "total_blob_bytes": total,
           "samples": {"files": sample["files"], "bytes": sample["bytes"], "digest": digest(sample)}}
    bundle = b""
    if not reasons:
        # git refuses to bundle a bare commit id, and a ref name could move under us: write the header here.
        magic = "# v3 git bundle\n@object-format=sha256\n" if len(head) == 64 else "# v2 git bundle\n"
        header = (magic + "".join("-%s\n" % base for base in bases) + head + " HEAD\n\n").encode()
        packed = pack_objects(revs, BUNDLE_MAX - len(header))  # to a pipe: nothing is written here
        if packed is None:
            reasons.add("bundle_too_big")
        else:
            bundle = header + packed
            out.update(bytes=len(bundle), sha256=hashlib.sha256(bundle).hexdigest())
    head, report = open_repo(sys.argv[2])
    must_be(head, report, expected, branch, origin)
    out["reasons"] = sorted(reasons)
    sys.stdout.buffer.write(json.dumps(out).encode() + b"\n" + (bundle if send == "1" else b""))


def sweep(parent):
    # A killed transfer cannot remove its own folder; an old marked folder belongs to no live run.
    for entry in os.scandir(parent):
        try:
            info = entry.stat(follow_symlinks=False)
            if (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and time.time() - info.st_mtime > 3600
                    and stat.S_ISREG(os.lstat(os.path.join(entry.path, MARKER)).st_mode)):
                shutil.rmtree(entry.path, ignore_errors=True)
        except OSError:
            pass


def work_folder():
    # Everything made and removed here lives in one private folder; the rest of TMPDIR is never touched.
    parent = os.path.join(tempfile.gettempdir(), "herdr-xmsg-apply-%d" % os.getuid())
    try:
        os.mkdir(parent, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(parent)  # a link or a folder others can write is not ours to clean
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        stop("unsafe_tmp")
    sweep(parent)
    folder = tempfile.mkdtemp(dir=parent)
    os.close(os.open(os.path.join(folder, MARKER), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    return folder


def take(ref, expected, branch, origin, new, old, size, sha256, samples_digest):
    data = sys.stdin.buffer.read(BUNDLE_MAX + 1)
    if len(data) > BUNDLE_MAX:
        stop("bundle_too_big")
    head, report = open_repo(sys.argv[2])
    must_be(head, report, expected, branch, origin)

    def identity():
        return os.path.realpath(os.path.join(repo, text("rev-parse", "--git-common-dir") or ""))

    at_start = identity()

    def publish():
        now, report = open_repo(sys.argv[2])
        must_be(now, report, expected, branch, origin)
        if identity() != at_start:
            stop("repo_changed")
        # One transaction: the ref moves only if HEAD and the old ref value are still the ones checked.
        moves = "verify HEAD %s\noption no-deref\nupdate %s %s %s\n" % (head, ref, new, old or "0" * len(new))
        if git("update-ref", "--stdin", data=moves.encode()).returncode:
            stop("ref_changed")
        print(json.dumps({"ok": True}))

    if size == "0":
        if not held_by_a_ref(new):
            stop("not_held")
        reasons = inspect_range([new, "^" + head])[0] | set(content(new)["reasons"])
        if reasons:
            stop("content_refused:" + ",".join(sorted(reasons)))
        publish()
        return
    if len(data) != int(size) or hashlib.sha256(data).hexdigest() != sha256:
        stop("bundle_mismatch")
    lines = data.partition(b"\n\n")[0].split(b"\n")
    if [line for line in lines if line[:1] not in (b"#", b"@", b"-")] != [(new + " HEAD").encode()]:
        stop("head_mismatch")
    bases = [line[1:].decode("ascii", "replace") for line in lines if line.startswith(b"-")]
    known = set((text("rev-list", "--all") or "").split())
    if not bases or not all(base in known for base in bases):
        stop("base_not_held")
    # The range is fixed by the bundle's own bases: a ref that appears meanwhile cannot shrink what is checked.
    span = "".join([new + "\n", *("^" + base + "\n" for base in bases)]).encode()
    folder = work_folder()
    try:
        path = os.path.join(folder, "bundle")
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(data)
        objects = os.path.join(folder, "objects")
        os.makedirs(os.path.join(objects, "pack"))
        real = os.path.join(repo, text("rev-parse", "--git-path", "objects"))
        # Unpack apart from the repository first; its objects are only borrowed, so a refusal leaves it as it was.
        apart = {"GIT_OBJECT_DIRECTORY": objects, "GIT_ALTERNATE_OBJECT_DIRECTORIES": real}
        if git("bundle", "unbundle", path, extra=apart).returncode:
            stop("bundle_invalid")
        if not all(ancestor(base, new, apart) for base in bases):
            stop("base_not_ancestor")
        reasons = inspect_range(["--stdin"], span, apart)[0]
        sample = content(new, apart)
        if digest(sample) != samples_digest:
            stop("samples_mismatch")
        reasons |= set(sample["reasons"])
        if reasons:
            stop("content_refused:" + ",".join(sorted(reasons)))
        # Nothing may ride along: whatever the pack holds outside the new range must already be here.
        got = git("cat-file", "--batch-all-objects", "--batch-check=%(objectname)",
                  extra={"GIT_OBJECT_DIRECTORY": objects})
        wanted = git("rev-list", "--objects", "--stdin", data=span, extra=apart)
        if got.returncode or wanted.returncode:
            stop("range_failed")
        others = set(got.stdout.split()) - {line.split()[0] for line in wanted.stdout.splitlines() if line}
        if others:
            here = git("cat-file", "--batch-check", data=b"".join(oid + b"\n" for oid in others))
            if here.returncode or any(line.endswith(b" missing") for line in here.stdout.splitlines()):
                stop("unexpected_objects")
        if git("bundle", "unbundle", path).returncode:
            stop("unbundle_failed")
        publish()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def fold(path):
    return unicodedata.normalize("NFC", path.decode("utf-8", "surrogateescape")).casefold().rstrip("/")


def collides(incoming, local):
    # A local untracked or ignored path that an incoming file would replace, on a case-insensitive disk too.
    def parents(path):
        parts = path.split("/")
        return {"/".join(parts[:i]) for i in range(1, len(parts))}

    files = {fold(p) for p in incoming}
    folders = {parent for f in files for parent in parents(f)}
    return any(p in files or p in folders or parents(p) & files for p in map(fold, local))


def ff(ref, expected, branch, origin, new):
    head, report = open_repo(sys.argv[2])
    must_be(head, report, expected, branch, origin)
    if text("rev-parse", "-q", "--verify", ref) != new:
        stop("ref_changed")
    git_dir = text("rev-parse", "--absolute-git-dir")
    if not ancestor(head, new):
        stop("diverged")
    # Everything this HEAD is about to gain, including what other refs already brought in.
    reasons = inspect_range([new, "^" + head])[0] | set(content(new)["reasons"])
    if reasons:
        stop("content_refused:" + ",".join(sorted(reasons)))
    changed = git("diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=none", head, new)
    if changed.returncode:
        stop("diff_failed")
    # Inspecting takes long enough for another git command to move the clone. One last status read decides both
    # cleanliness and collisions; where the clone points is read after it, right before the merge.
    entries = status_entries("--ignored")
    local = [p for code, p in entries if code in (b"??", b"!!")]
    if len(local) != len(entries) or any(code == b"??" and not allowed_untracked(p) for code, p in entries):
        stop("not_clean")
    if collides([p for p in changed.stdout.split(b"\0") if p], local):
        stop("untracked_collision")
    if text("rev-parse", "--absolute-git-dir") != git_dir:
        stop("repo_changed")
    if (origin_hash(text("config", "--get", "remote.origin.url")) or "") != origin:
        stop("origin_changed")
    if text("rev-parse", "-q", "--verify", ref) != new:
        stop("ref_changed")
    if text("rev-parse", "--verify", "HEAD") != head:
        stop("head_changed")
    if (text("symbolic-ref", "-q", "--short", "HEAD") or "") != branch:
        stop("branch_changed")
    merged = git("-c", "merge.autoStash=false", "-c", "submodule.recurse=false",
                 "merge", "--ff-only", "--no-overwrite-ignore", "--no-stat", new)
    if merged.returncode:
        stop("ff_failed")
    # git merge takes no expected branch, so a switch in between shows only here.
    if text("rev-parse", "HEAD") != new or (text("symbolic-ref", "-q", "--short", "HEAD") or "") != branch:
        stop("changed_during_ff")
    print(json.dumps({"ok": True}))


{"state": state, "pack": pack, "take": take, "ff": ff}[sys.argv[1]](*sys.argv[3:])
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
    counts = ("dirty", "blocking_untracked", "ignored_untracked")
    if not (isinstance(head, str) and HEAD_RE.fullmatch(head) and all(_count(report.get(k)) for k in counts)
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
    reasons += [f"{name}_{kind}" for key, kind in (("dirty", "dirty"), ("blocking_untracked", "untracked"))
                for name, report in (("server", server), ("mac", mac)) if report[key]]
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
                 **{key: {"server": server[key], "mac": mac[key]}
                    for key in ("dirty", "blocking_untracked", "ignored_untracked")},
                 untracked={name: report["blocking_untracked"] + report["ignored_untracked"]  # the key older readers use
                            for name, report in (("server", server), ("mac", mac))})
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


BUNDLE_MAX = 7 * 1024 * 1024


def select_row(project, host, space, to_server):
    """The one bound space sync-apply may act on; raises when the project, host or binding does not allow it."""
    project._require_writable()
    rows = [row for row in project.state.get("spaces", [])
            if (not host or row["host"] == host) and (not space or row["space"] == space)]
    if len(rows) != 1:
        raise ValueError(f"{len(rows)} bound spaces match; name one with --host and --space")
    project._require_host(rows[0]["host"])
    if to_server and not host_rule(project.limits(), rows[0]["host"])["allow_write"]:
        raise ValueError(f"host {rows[0]['host']} is read-only")
    if not rows[0]["repo"] or not rows[0]["mac_repo"]:
        raise ValueError("the binding has no repository; space-unbind, then space-bind with --repo and --mac-repo")
    return rows[0]


def _apply_call(target, mode, args, invoke_fn, data=None):
    """(answer, bytes after it) from APPLY_HELPER on one side; ValueError for anything else than its JSON line."""
    host, repo = target
    command = [mode, repo, *args]
    if host == "local":
        command = [sys.executable, "-B", "-c", APPLY_HELPER, *command]
    else:
        command = ["hc", "exec", "--on", host, "--timeout", "28", *(["-i"] if data is not None else []), "--",
                   "python3", "-B", "-c", APPLY_HELPER, *command]
    line, _, body = invoke_fn(command, data=data, limit=30).partition(b"\n")
    answer = json.loads(line)
    if not isinstance(answer, dict) or ("error" in answer and not isinstance(answer["error"], str)):
        raise ValueError("unexpected answer")
    return answer, body


def _is_head(value):
    return isinstance(value, str) and bool(HEAD_RE.fullmatch(value))


def _is_sha256(value):
    return isinstance(value, str) and bool(SHA256_RE.fullmatch(value))


def _well_formed_state(report, receiver):
    ok = (_is_head(report.get("head")) and all(_count(report.get(k)) for k in ("dirty", "blocking_untracked"))
          and all(k in report and isinstance(report[k], (str, type(None))) for k in ("branch", "origin")))
    if ok and receiver:
        ok = (all(isinstance(report.get(k), bool) for k in ("contains", "behind", "held"))
              and isinstance(report.get("have"), list) and all(map(_is_head, report["have"]))
              and (report.get("ref") == "" or _is_head(report.get("ref"))))
    return ok


def _well_formed_pack(header):
    sample, bases = header.get("samples"), header.get("bases")
    return (_is_head(header.get("head")) and isinstance(bases, list) and all(map(_is_head, bases))
            and isinstance(header.get("fast_forward"), bool) and _count(header.get("total_blob_bytes"))
            and isinstance(header.get("reasons"), list) and all(isinstance(r, str) for r in header["reasons"])
            and isinstance(sample, dict) and _is_sha256(sample.get("digest"))
            and (bool(header["reasons"]) or (_count(header.get("bytes")) and _is_sha256(header.get("sha256")))))


def _done(answer):
    return answer.get("ok") is True  # anything less than this is not a success


class _Refused(Exception):
    def __init__(self, status, *reasons):
        super().__init__(status)
        self.status, self.reasons = status, list(reasons)


def sync_apply(project_id, row, *, direction, apply, ff, invoke_fn, publishing, require_forward=False):
    """Copy the sender's new commits into refs/xmsg/<project>/<host>/<space> of the receiver; with ff, then
    fast-forward the Mac clone. Without apply nothing is written anywhere. `publishing()` is a context that
    re-reads the project and holds its lock while the receiver is changed. `require_forward` (unattended sync)
    also refuses another branch and a receiver HEAD that is not behind the sender's. What `publishing()` yields,
    if anything, is called with the write about to happen, after every other check; it raises to stop it."""
    server, mac = (row["host"], row["repo"]), ("local", row["mac_repo"])
    to_mac = direction == "server-to-mac"
    sender, receiver = (server, mac) if to_mac else (mac, server)
    sides = ("server", "mac") if to_mac else ("mac", "server")
    ref = f"refs/xmsg/{project_id}/{row['host']}/{row['space']}"
    result = {"project": project_id, "host": row["host"], "space": row["space"], "direction": direction,
              "dry_run": not apply, "ref": ref, "status": None, "reasons": [], "ref_updated": False,
              "ff_applied": False}
    writing = False

    def call(side, target, mode, args, data=None, check=None):
        try:
            answer, body = _apply_call(target, mode, args, invoke_fn, data)
            if "error" not in answer and check and not check(answer):
                raise ValueError("unexpected answer")
        except ValueError:
            raise _Refused("unknown" if writing else "failed", f"{side}:bad_answer") from None
        except QUERY_ERRORS:
            raise _Refused("unknown" if writing else "failed", f"{side}:unreachable") from None
        if "error" in answer:
            raise _Refused("refused", f"{side}:{answer['error']}")
        return answer, body

    def state(side, target, *args):
        return call(side, target, "state", list(args), check=lambda r: _well_formed_state(r, bool(args[0])))[0]

    def unclean(pairs):
        return [f"{side}_{name}" for side, report in pairs for key, name in
                (("dirty", "dirty"), ("blocking_untracked", "untracked")) if report[key]]

    def pinned(report):
        return [report["head"], report["branch"] or "", report["origin"] or ""]

    try:
        source = state(sides[0], sender, "", "")
        target = state(sides[1], receiver, ref, source["head"])
        reasons = [] if source["origin"] and source["origin"] == target["origin"] else ["other_origin"]
        reasons += unclean(zip(sides, (source, target)))
        if require_forward and not (source["branch"] and source["branch"] == target["branch"]):
            reasons.append("branch_mismatch")
        if reasons:
            raise _Refused("refused", *reasons)
        result["head"] = {sides[0]: source["head"], sides[1]: target["head"]}
        result["ignored_untracked"] = {sides[0]: source.get("ignored_untracked"), sides[1]: target.get("ignored_untracked")}
        # Without ff the ref is all there is to write, so a ref already at the sender's HEAD ends here.
        if target["contains"] or (not ff and target["ref"] == source["head"]):
            result["status"] = "same"
            return result

        def unchanged():
            again = state(sides[0], sender, "", "")
            changed = [f"{sides[0]}_{name}_changed" for name in ("head", "branch", "origin")
                       if again[name] != source[name]] + unclean([(sides[0], again)])
            if changed:
                raise _Refused("refused", *changed)

        result["held"] = target["held"]
        if target["held"]:  # a ref of the receiver already reaches it: nothing to send, only the xmsg ref to set
            header, bundle = {"sha256": "", "samples": {"digest": ""}, "fast_forward": target["behind"]}, b""
        else:
            header, bundle = call(sides[0], sender, "pack", [*pinned(source), target["head"], "1" if apply else "0"],
                                  data=json.dumps(target["have"]).encode(), check=_well_formed_pack)
            result.update(bases=header["bases"], total_blob_bytes=header["total_blob_bytes"], samples=header["samples"])
            if "bytes" in header:
                result["bundle"] = {"bytes": header["bytes"], "sha256": header["sha256"]}
            if header["head"] != source["head"]:
                raise _Refused("refused", f"{sides[0]}:head_changed")
            if not set(header["bases"]) <= set(target["have"]):  # only what the receiver named may be left out
                raise _Refused("failed", f"{sides[0]}:bad_base")
            if header["reasons"]:
                raise _Refused("refused", *header["reasons"])
        if require_forward and not header["fast_forward"]:
            raise _Refused("refused", "diverged")
        if ff:
            branch_ok = bool(source["branch"]) and source["branch"] == target["branch"]
            result["ff_reasons"] = [*([] if branch_ok else ["branch_mismatch"]),
                                    *([] if header["fast_forward"] else ["diverged"])]
        if not apply:
            result["status"] = "planned"
            return result
        if not target["held"]:
            if len(bundle) > BUNDLE_MAX:
                raise _Refused("refused", "bundle_too_big")
            if len(bundle) != header["bytes"] or hashlib.sha256(bundle).hexdigest() != header["sha256"]:
                raise _Refused("failed", "bundle_truncated")
            named = [line[1:].decode("ascii", "replace") for line in bundle.partition(b"\n\n")[0].split(b"\n")
                     if line.startswith(b"-")]
            if named != header["bases"]:
                raise _Refused("failed", f"{sides[0]}:bad_base")
        with publishing() as before_write:
            unchanged()
            if before_write:  # last, because reading the sender again can take long enough for the machine to sleep
                before_write({"direction": direction, "receiver": list(receiver), "ref": ref, "old": target["ref"],
                              "new": source["head"], "binding": row})
            writing = True
            call(sides[1], receiver, "take", [ref, *pinned(target), source["head"], target["ref"], str(len(bundle)),
                                              header["sha256"], header["samples"]["digest"]], data=bundle, check=_done)
            writing = False
            result.update(status="applied", ref_updated=target["ref"] != source["head"])
            if ff and not result["ff_reasons"]:
                try:
                    unchanged()
                    writing = True
                    call("mac", receiver, "ff", [ref, *pinned(target), source["head"]], check=_done)
                    result["ff_applied"] = True
                    del result["ff_reasons"]
                except _Refused as refused:  # the ref stays; only the fast-forward is reported
                    result["ff_reasons"] = refused.reasons
                    if refused.status == "unknown":
                        result["status"] = "unknown"
    except _Refused as refused:
        result.update(status=refused.status, reasons=refused.reasons)
    return result


# Unattended ref-only copies, run by `herdr-xmsg watch`: one `code-sync-row` child at a time, never --ff or a push.
CODE_MODES = ("off", "server-to-mac", "both")
CODE_KEYS = ("auto_code_sync", "code_sync_interval_sec")
CODE_INTERVAL_S, CODE_INTERVAL_MIN_S, CODE_INTERVAL_MAX_S = 120, 30, 86400
CODE_STATE = "auto_code_sync.json"
CLOCK_GAP_S = 30
CHILD_TIMEOUT_S = 130
REFUSED_RETRY_S = 300
FAILED_RETRY_S, FAILED_RETRY_MAX_S = 60, 1800
UNSETTLED = ("running", "unknown", "clock_gap_paused")  # a write may or may not have happened: look before sending
BUSY_RETRY_S = 30
CHILD_STATUSES = ("applied", "same", "reconciled", "skipped", "held", "busy", "refused", "failed", "unknown",
                  "clock_gap")


class ClockGap(Exception):
    """The machine slept or its clock jumped while a transfer was running."""


def code_policy(raw):
    """(mode, interval) of a stored project policy; anything but the known values raises (fail closed)."""
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise ValueError("invalid policy")
    mode = raw.get("auto_code_sync", "off")
    interval = raw.get("code_sync_interval_sec", CODE_INTERVAL_S)
    if mode not in CODE_MODES:
        raise ValueError("invalid policy.auto_code_sync (off, server-to-mac or both)")
    if type(interval) is not int or not CODE_INTERVAL_MIN_S <= interval <= CODE_INTERVAL_MAX_S:
        raise ValueError(f"invalid policy.code_sync_interval_sec ({CODE_INTERVAL_MIN_S}..{CODE_INTERVAL_MAX_S})")
    return mode, interval


def code_rows(rows, limits):
    """The bound spaces unattended sync may touch: a remote host that is allowed and writable, with both clones."""
    return [row for row in rows if row["host"] != "local" and row.get("repo") and row.get("mac_repo")
            and not host_block(limits, row["host"]) and host_rule(limits, row["host"])["allow_write"]]


def clock_gap(before, after):
    """True when wall and monotonic time drifted apart between two (monotonic, wall) readings."""
    return abs((after[1] - before[1]) - (after[0] - before[0])) > CLOCK_GAP_S


def sync_row(project_id, row, mode, limits, *, held, invoke_fn, publishing):
    """One pass over one bound space: compare the clones, then copy from the one that is ahead. A head pair equal
    to `held` (the last refusal or failure) is left alone. `publishing(direction)` is the context sync_apply
    publishes under."""
    entries, failed = sync_plan([row], limits, invoke_fn=invoke_fn)
    entry = entries[0]
    heads = entry.get("head")
    summary = {"heads": f"{heads['server']}:{heads['mac']}" if heads else None, "direction": None, "reasons": []}
    if held and summary["heads"] == held:
        return dict(summary, status="held")
    if failed:
        return dict(summary, status="failed", reasons=entry["reasons"])
    if entry["state"] == "same":
        return dict(summary, status="same")
    direction = {"server_ahead": "server-to-mac", "mac_ahead": "mac-to-server"}.get(entry["state"])
    if direction == "mac-to-server" and mode != "both":
        return dict(summary, status="skipped", reasons=["mac_ahead"])
    if not entry["eligible"]:
        return dict(summary, status="refused", reasons=entry["reasons"])
    result = sync_apply(project_id, row, direction=direction, apply=True, ff=False, invoke_fn=invoke_fn,
                        publishing=lambda: publishing(direction), require_forward=True)
    return dict(summary, direction=direction, status=result["status"], reasons=result["reasons"])


def reconcile(intent, limits, *, invoke_fn):
    """Settle a write whose outcome is not known by reading its ref where it was sent, whatever the clones or the
    binding look like now. `intent` is None when no write was ever about to happen."""
    summary = {"heads": None, "direction": None, "reasons": []}
    if not intent:  # it is recorded before every write, so nothing was sent
        return dict(summary, status="reconciled", reasons=["nothing_sent"])
    host, repo = intent["receiver"]
    summary["direction"] = intent["direction"]
    blocked = host != "local" and host_block(limits, host)
    if blocked:
        return dict(summary, status="failed", reasons=[blocked])
    try:
        answer = _apply_call((host, repo), "state", [intent["ref"], intent["new"]], invoke_fn)[0]
        if "error" in answer:
            return dict(summary, status="failed", reasons=[f"receiver:{answer['error']}"])
        if not _well_formed_state(answer, True):
            raise ValueError("unexpected answer")
    except ValueError:
        return dict(summary, status="failed", reasons=["receiver:bad_answer"])
    except QUERY_ERRORS:
        return dict(summary, status="failed", reasons=["receiver:unreachable"])
    arrived = answer["ref"] == intent["new"] or answer["contains"]
    return dict(summary, status="applied" if arrived else "reconciled")


def load_code_state(folder):
    data = read(folder / CODE_STATE, {"v": 1, "rows": {}})
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, dict) or not all(
            isinstance(r, dict) and isinstance(r.get("intent", {}), dict)
            and all(isinstance(r.get(k, 0), (int, float)) for k in ("at", "checked_at", "retry_at", "failures"))
            for r in rows.values()):
        raise ValueError(f"invalid {CODE_STATE}")
    return data


def update_code_row(folder, key, change):
    """Replace one row of the state file by change(row or None). The watch and its child both write it."""
    lock = open_lock(folder / "auto_code_sync.lock", time.monotonic() + 5)
    try:
        data = load_code_state(folder)
        data["rows"][key] = change(data["rows"].get(key))
        save(folder / CODE_STATE, data)
    finally:
        os.close(lock)


def run_kind(record, now, interval):
    """None when nothing is due, else (probe, held head pair) for the next child."""
    if not record:
        return False, None
    state = record.get("state")
    if state == "running":  # no child is running when this is asked: the watch stopped before it saw the result
        return True, None
    if now >= record.get("retry_at", 0):
        return state in UNSETTLED, None
    # While backing off, a new commit on either side ends the wait: look at the heads once per interval.
    if state in ("refused", "failed") and record.get("heads") and now >= record.get("checked_at", 0) + interval:
        return False, record["heads"]
    return None


def next_record(old, summary, now, interval):
    """The stored outcome of one child and when the next one is due (wall clock)."""
    old, status = old or {}, summary["status"]
    if status == "held":
        return dict(old, checked_at=now)
    if status == "busy":  # an earlier child is still running: this one did nothing
        state = "unknown" if old.get("state") == "running" else old.get("state", "waiting")
        return dict(old, state=state, checked_at=now, retry_at=now + BUSY_RETRY_S)
    heads = summary.get("heads")
    unsettled = old.get("state") in UNSETTLED
    if status == "clock_gap":
        state = "clock_gap_paused"
    elif unsettled and status not in ("applied", "reconciled"):  # its ref was not read, so it is still not known
        state = "clock_gap_paused" if old["state"] == "clock_gap_paused" else "unknown"
    else:
        state = status
    failures = 0
    if status in ("failed", "unknown"):
        failures = 1 if heads and heads != old.get("heads") else old.get("failures", 0) + 1
    if failures:
        delay = min(FAILED_RETRY_S * 2 ** min(failures - 1, 10), FAILED_RETRY_MAX_S)
    else:
        delay = REFUSED_RETRY_S if status == "refused" else interval
    return {"state": state, "direction": summary.get("direction"), "reasons": list(summary.get("reasons") or [])[:8],
            "heads": heads or old.get("heads"), "failures": failures, "at": now, "checked_at": now,
            "retry_at": now + delay}


def _signal_group(process, signum):
    try:
        os.killpg(process.pid, signum)
    except (ProcessLookupError, PermissionError):
        pass


class CodeSync:
    """At most one child at a time, started and polled from the watch loop; never a thread.

    `targets()` gives {project, folder, repo, interval, rows} or {project, error} for each project that has
    unattended code sync on; `command(target, row, probe, held)` is the child's argv."""

    def __init__(self, targets, command, *, now=time.time, mono=time.monotonic):
        self.targets, self.command, self.now, self.mono = targets, command, now, mono
        self.child, self.ran, self.results = None, set(), {}
        self.seen = (mono(), now())

    def busy(self, project):
        return self.child is not None and self.child["project"] == project

    def tick(self, *, once=False, start=True):
        """Collect or stop the child, then start the next one that is due. `once` runs each row at most once;
        `start=False` only looks after the running child."""
        reading = (self.mono(), self.now())
        gap, self.seen = clock_gap(self.seen, reading), reading
        if self.child:
            if self.child["process"].poll() is not None:
                self._finish()
            elif gap:
                self._abort("clock_gap", "clock_gap")
            elif reading[0] - self.child["started"] > CHILD_TIMEOUT_S:
                self._abort("unknown", "child_timeout")
        if start and not gap and not self.child:
            self._start(once)

    def interrupt(self):
        """Safe in a signal handler: ask the child to stop its own calls and exit."""
        if self.child:
            _signal_group(self.child["process"], signal.SIGTERM)

    def close(self):
        if self.child:
            if self.child["process"].poll() is not None:
                self._finish()
            else:
                self._abort("unknown", "watch_stopped")

    def _start(self, once):
        due = []
        try:
            targets = self.targets()
        except (OSError, ValueError) as exc:
            self.results["(projects)"] = {"error": str(exc)}
            return
        for target in targets:
            name = target["project"]
            try:
                if "error" in target:
                    raise ValueError(target["error"])
                records = load_code_state(target["folder"])["rows"]
            except (OSError, ValueError) as exc:
                self.results[name] = {"error": str(exc)}
                continue
            for row in target["rows"]:
                key = f"{row['host']}/{row['space']}"
                if once and (name, key) in self.ran:
                    continue
                record = records.get(key)
                kind = run_kind(record, self.now(), target["interval"])
                if kind:
                    due.append(((record or {}).get("at", 0), name, key, target, row, record, kind))
        if not due:
            return
        _, name, key, target, row, record, (probe, held) = min(due, key=lambda item: item[:3])
        self.ran.add((name, key))
        output = tempfile.TemporaryFile()
        try:
            # Recorded before the child exists: a watch that dies now finds "running" and looks before sending.
            update_code_row(target["folder"], key, lambda stored: dict(stored or {}, state="running"))
            process = subprocess.Popen(self.command(target, row, probe, held), stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.DEVNULL, start_new_session=True)
        except (OSError, ValueError) as exc:
            output.close()
            self.results[name] = {"error": str(exc)}
            return
        self.child = {"process": process, "output": output, "project": name, "key": key, "record": record,
                      "folder": target["folder"], "interval": target["interval"], "started": self.mono()}

    def _finish(self):
        self.child["output"].seek(0)
        try:
            summary = json.loads(self.child["output"].read())
            if not isinstance(summary, dict) or summary.get("status") not in CHILD_STATUSES:
                raise ValueError("unexpected answer")
        except ValueError:  # it died without saying whether it wrote
            summary = {"status": "unknown", "reasons": ["child_no_answer"]}
        self._settle(summary)

    def _abort(self, status, reason):
        process = self.child["process"]
        _signal_group(process, signal.SIGTERM)  # its hc and git calls have groups of their own; it ends them
        try:
            process.wait(3)
        except subprocess.TimeoutExpired:
            _signal_group(process, signal.SIGKILL)
            process.wait()
        self._settle({"status": status, "reasons": [reason]})

    def _settle(self, summary):
        child, self.child = self.child, None
        child["output"].close()
        outcome = {"status": summary["status"], "reasons": summary.get("reasons") or []}

        def settled(stored):
            record = next_record(child["record"], summary, self.now(), child["interval"])
            intent = (stored or {}).get("intent")  # the child wrote it; it stays until the outcome is known
            record.pop("intent", None)
            if intent and (record.get("state") in UNSETTLED or summary["status"] == "busy"):
                record["intent"] = intent
            return record

        try:
            update_code_row(child["folder"], child["key"], settled)
        except (OSError, ValueError) as exc:  # the record stays "running", so the next look writes nothing
            outcome = {"status": "unknown", "reasons": [str(exc)]}
        self.results.setdefault(child["project"], {})[child["key"]] = outcome
