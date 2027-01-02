"""A read-only Mac copy of the uncommitted code and documents of a bound server clone (server to Mac only).

The server is asked for a listing and then for the changed files, both through `hc exec`; nothing is installed or
written there. The copy lives in <state>/mirrors/<project>/<host>/<space>/files, outside every clone.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import time
import unicodedata

from mailbox_io import identifier, private, read, save
from xmsg_spaces import HEAD_RE, QUERY_ERRORS, SHA256_RE, SPACE_RE, SYNC_COMMON, CodeSync, clock_gap
from xmsg_store import host_block, open_lock

# The same rules run on both ends: the Mac does not trust what a listing claims to have filtered.
FILTERS = r"""
import fnmatch

FILE_LIMIT, TOTAL_LIMIT, COUNT_LIMIT = 2 * 1024 * 1024, 50 * 1024 * 1024, 1000
LIST_LIMIT = 2000  # names of excluded, overflowing or deleted files reported in one listing
WIRE_LIMIT = 7 * 1024 * 1024  # hc exec cuts output at 8 MB and still exits 0
ALLOWED_SUFFIXES = frozenset((
    ".py .pyi .sh .bash .zsh .js .mjs .cjs .ts .tsx .jsx .json .yaml .yml .toml .md .txt .rst .cfg .ini .conf .sql "
    ".rs .go .c .h .cc .cpp .hpp .cu .cuh .r .jl .css .html .htm .xml .csv .tsv .tex .bib .mk .cmake .proto .tf .hcl"
).split())
ALLOWED_NAMES = frozenset(("Makefile", "Dockerfile", "README", "LICENSE"))
SKIPPED_DIRS = frozenset(".git .xmsg .oms .venv venv __pycache__ node_modules .pytest_cache .mypy_cache".split())
SECRET_NAMES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "id_rsa*", "id_ed25519*",
                "credentials.json", "auth.json", ".netrc", "*.secret", "secrets.*")
DATA_SUFFIXES = frozenset((
    ".pdb .cif .mmcif .pt .pth .ckpt .safetensors .npz .npy .pkl .pickle .bin .h5 .hdf5 .parquet .tar .gz .zip "
    ".so .dylib").split())


def rejected(path):
    "Why this repository-relative path is never mirrored, or None."
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts) or any(ord(c) < 32 or ord(c) == 127 for c in path):
        return "bad_path"
    try:
        path.encode("utf-8")
    except UnicodeError:
        return "bad_path"
    lower = [part.lower() for part in parts]
    if any(part in SKIPPED_DIRS for part in lower) or lower[0] == "outputs" or lower[0].startswith("slurm"):
        return "excluded_dir"
    if any(fnmatch.fnmatchcase(part, pattern) for part in lower for pattern in SECRET_NAMES):
        return "secret"
    suffix = os.path.splitext(lower[-1])[1]
    if suffix in DATA_SUFFIXES:
        return "data_or_binary"
    if suffix not in ALLOWED_SUFFIXES and parts[-1] not in ALLOWED_NAMES:
        return "type_not_allowed"
    return None
"""
exec(FILTERS)  # defines the limits and rejected() here too

# argv = list repo | fetch repo head, the wanted paths as JSON on stdin.
REMOTE = SYNC_COMMON + r"""
import base64, errno, stat
""" + FILTERS + r"""

def head_now():
    head = text("rev-parse", "--verify", "HEAD")
    if not head:
        stop("no_commit")
    return head


def read_file(path):
    # (bytes, mtime_ns) of a plain file reached without following any link, else the reason it is not one.
    parts = path.split("/")
    fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            try:
                below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                return "missing"
            except OSError:
                return "symlink_parent"
            os.close(fd)
            fd = below
        try:
            handle = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            return "missing"
        except OSError as error:
            return "not_regular" if error.errno == errno.ELOOP else "unreadable"
        info = os.fstat(handle)
        reason = ("missing" if stat.S_ISDIR(info.st_mode)  # the listed file gave way to a folder
                  else "not_regular" if not stat.S_ISREG(info.st_mode) else "hardlink" if info.st_nlink != 1 else None)
        if reason:
            os.close(handle)
            return reason
        with os.fdopen(handle, "rb") as stream:
            data = stream.read(FILE_LIMIT + 1)
        return "too_big" if len(data) > FILE_LIMIT else (data, info.st_mtime_ns)
    finally:
        os.close(fd)


def printable(path):
    return path.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def listing():
    head = head_now()
    listed = git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none")
    if listed.returncode:
        stop("status_failed")
    fields, dirty, deleted = iter(listed.stdout.split(b"\0")), set(), set()
    for field in fields:
        if not field:
            continue
        code, path = field[:2], field[3:].decode("utf-8", "surrogateescape")
        if b"R" in code or b"C" in code:
            source = next(fields, b"").decode("utf-8", "surrogateescape")
            if b"R" in code and not os.path.lexists(os.path.join(repo, source)):
                deleted.add(source)
        dirty.add(path)
    files, excluded, overflow, total, full = [], [], [], 0, False
    for path in sorted(dirty):
        reason = "nested_repo" if path.endswith("/") else rejected(path)
        if not reason:
            if full or len(files) >= COUNT_LIMIT:
                overflow.append(path)
                continue
            found = read_file(path)
            if found == "missing":
                deleted.add(path)
                continue
            if isinstance(found, str):
                reason = found
        if reason:
            excluded.append([printable(path), reason])
            continue
        data, mtime = found
        if total + len(data) > TOTAL_LIMIT:
            full = True
            overflow.append(path)
            continue
        total += len(data)
        files.append({"path": path, "size": len(data), "mtime_ns": mtime, "sha256": hashlib.sha256(data).hexdigest()})
    branch = text("symbolic-ref", "-q", "--short", "HEAD")
    origin = origin_hash(text("config", "--get", "remote.origin.url"))
    if head_now() != head:
        stop("head_changed")
    gone = sorted(printable(path) for path in deleted)
    print(json.dumps({
        "head": head, "branch": branch, "origin": origin, "files": files, "deleted": gone[:LIST_LIMIT],
        "excluded": excluded[:LIST_LIMIT], "excluded_total": len(excluded),
        "overflow": [printable(path) for path in overflow[:LIST_LIMIT]],
        "truncated": bool(overflow) or len(excluded) > LIST_LIMIT or len(gone) > LIST_LIMIT}))


def fetch(head):
    wanted = json.load(sys.stdin)
    if head_now() != head:
        stop("head_changed")
    files, skipped = [], []
    for path in wanted:
        found = rejected(path) or read_file(path)
        if isinstance(found, str):
            skipped.append([path, found])
            continue
        files.append({"path": path, "sha256": hashlib.sha256(found[0]).hexdigest(),
                      "data": base64.b64encode(found[0]).decode("ascii")})
    if head_now() != head:
        stop("head_changed")
    answer = json.dumps({"head": head, "files": files, "skipped": skipped})
    if len(answer) >= WIRE_LIMIT:
        stop("chunk_too_big")
    print(answer)


repo = os.path.expanduser(sys.argv[2])
top = text("rev-parse", "--show-toplevel") if os.path.isdir(repo) else None
if not top:
    stop("no_repo")
if not os.path.samefile(top, repo):
    stop("not_repo_root")
if sys.argv[1] == "list":
    listing()
else:
    fetch(sys.argv[3])
"""

HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
MANIFEST = ".mirror-manifest.json"
MIRROR_KEYS = ("auto_mirror", "mirror_interval_sec")
MIRROR_INTERVAL_S, MIRROR_INTERVAL_MIN_S, MIRROR_INTERVAL_MAX_S = 30, 15, 86400
MIRROR_RETRY_S, MIRROR_RETRY_MAX_S = 60, 1800
MIRROR_STATUSES = ("synced", "stale", "error", "busy", "clock_gap")


class MirrorError(Exception):
    """This pass cannot continue; no file of the mirror was changed."""


def mirror_policy(raw):
    """(on, interval) of a stored project policy; anything but a boolean and a whole number in range raises."""
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise ValueError("invalid policy")
    on = raw.get("auto_mirror", False)
    interval = raw.get("mirror_interval_sec", MIRROR_INTERVAL_S)
    if type(on) is not bool:
        raise ValueError("invalid policy.auto_mirror")
    if type(interval) is not int or not MIRROR_INTERVAL_MIN_S <= interval <= MIRROR_INTERVAL_MAX_S:
        raise ValueError(f"invalid policy.mirror_interval_sec ({MIRROR_INTERVAL_MIN_S}..{MIRROR_INTERVAL_MAX_S})")
    return on, interval


def mirror_rows(rows, limits):
    """The bound spaces that may be mirrored: a remote host that is allowed (read-only will do) with a clone."""
    return [row for row in rows
            if row["host"] != "local" and row.get("repo") and not host_block(limits, row["host"])]


MARKERS = (".git", ".stfolder", ".obsidian")  # a repository, a synced folder, a vault


def check_segments(project, row):
    """Each of the three names one folder of the mirror's path."""
    identifier(project)
    if not (HOST_RE.fullmatch(row["host"]) and SPACE_RE.fullmatch(row["space"])):
        raise ValueError("invalid host or space id")


def space_dir(state_dir, project, row):
    check_segments(project, row)
    return Path(state_dir) / "mirrors" / project / row["host"] / row["space"]


def check_location(path, clones=()):
    """Refuse a place where mirrored files would be committed or synced. Call before creating anything."""
    real = Path(os.path.realpath(path))
    for folder in (real, *real.parents):
        if any(os.path.lexists(folder / marker) for marker in MARKERS):
            raise ValueError(f"the mirror may not be inside a git, synced or vault folder ({folder}); "
                             "choose another --state-dir")
    for clone in clones:
        if clone:
            bound = os.path.realpath(os.path.expanduser(clone))
            if os.path.commonpath([bound, str(real)]) == bound:
                raise ValueError("the mirror may not be inside a bound clone; choose another --state-dir")


def _make_private(state_dir, folder):
    """Create state_dir and every folder down to the mirror's files/, each owned and 0700, never through a link."""
    current = Path(state_dir)
    for part in (None, *folder.relative_to(current).parts, "files"):
        current = current if part is None else current / part
        private(current, create=True)


def load_manifest(folder):
    """The stored manifest, None when there is none; an unreadable or odd one raises and nothing is touched."""
    data = read(folder / MANIFEST, None)
    if data is None:
        return None
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict) or not all(
            not rejected(path) and isinstance(entry, dict) and isinstance(entry.get("sha256"), str)
            for path, entry in files.items()):
        raise ValueError("invalid mirror manifest")
    return data


def fold(path):
    return unicodedata.normalize("NFC", path).casefold()


def collisions(paths):
    """The paths that a case or normalization insensitive disk could not keep apart."""
    whole, folders = {}, {}
    for path in paths:
        parts = path.split("/")
        whole.setdefault(fold(path), []).append(path)
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            folders.setdefault(fold(prefix), {}).setdefault(prefix, []).append(path)
    bad = {path for same in whole.values() if len(same) > 1 for path in same}
    for key, spellings in folders.items():  # two spellings of one folder, or a file where a folder has to be
        if len(spellings) > 1 or key in whole:
            bad.update(path for inside in spellings.values() for path in inside)
            bad.update(whole.get(key, ()))
    return bad


def _count(value):
    return type(value) is int and value >= 0


def _strings(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _well_formed_listing(report):
    files = report.get("files")
    if not (isinstance(report.get("head"), str) and HEAD_RE.fullmatch(report["head"])
            and all(k in report and isinstance(report[k], (str, type(None))) for k in ("branch", "origin"))
            and isinstance(files, list) and len(files) <= COUNT_LIMIT and _strings(report.get("deleted"))
            and _strings(report.get("overflow")) and isinstance(report.get("truncated"), bool)
            and _count(report.get("excluded_total")) and isinstance(report.get("excluded"), list)
            and all(_strings(item) and len(item) == 2 for item in report["excluded"])):
        return False
    if not all(isinstance(f, dict) and isinstance(f.get("path"), str) and not rejected(f["path"])
               and _count(f.get("size")) and f["size"] <= FILE_LIMIT
               and isinstance(f.get("sha256"), str) and SHA256_RE.fullmatch(f["sha256"]) for f in files):
        return False
    return len({f["path"] for f in files}) == len(files) and sum(f["size"] for f in files) <= TOTAL_LIMIT


def _ask(host, args, invoke_fn, data=None):
    command = ["hc", "exec", "--on", host, "--timeout", "28", *(["-i"] if data is not None else []), "--",
               "python3", "-B", "-c", REMOTE, *args]
    try:
        out = invoke_fn(command, data=data, limit=30)
    except QUERY_ERRORS:
        raise MirrorError("unreachable") from None
    if len(out) > WIRE_LIMIT:
        raise MirrorError("answer_too_big")
    try:
        answer = json.loads(out)
        if not isinstance(answer, dict):
            raise ValueError("not an object")
    except ValueError:
        raise MirrorError("bad_answer") from None
    if "error" in answer:
        raise MirrorError(str(answer["error"])[:80])
    return answer


def list_server(row, invoke_fn):
    report = _ask(row["host"], ["list", row["repo"]], invoke_fn)
    if not _well_formed_listing(report):
        raise MirrorError("bad_answer")
    bad = collisions([f["path"] for f in report["files"]])
    if bad:
        report["files"] = [f for f in report["files"] if f["path"] not in bad]
        report["excluded"] += [[path, "name_collision"] for path in sorted(bad)]
        report["excluded_total"] += len(bad)
    return report


def chunks(files):
    """Groups of paths whose encoded answer stays under WIRE_LIMIT."""
    group, size = [], 0
    for item in files:
        cost = (item["size"] + 2) // 3 * 4 + 2 * len(json.dumps(item["path"])) + 200
        if group and size + cost > WIRE_LIMIT - 64 * 1024:
            yield group
            group, size = [], 0
        group.append(item["path"])
        size += cost
    if group:
        yield group


def fetch_files(row, head, files, invoke_fn, check):
    """{path: bytes} of the listed files that still have the listed content."""
    listed, found = {f["path"]: f for f in files}, {}
    for group in chunks(files):
        check()
        answer = _ask(row["host"], ["fetch", row["repo"], head], invoke_fn, json.dumps(group).encode())
        sent = answer.get("files")
        if answer.get("head") != head or not isinstance(sent, list):
            raise MirrorError("bad_answer")
        for item in sent:
            try:
                path = item["path"]
                data = base64.b64decode(item["data"], validate=True)
                expected = listed[path] if path in group else None
            except (KeyError, TypeError, ValueError):
                raise MirrorError("bad_answer") from None
            if expected is None:
                raise MirrorError("bad_answer")
            digest = hashlib.sha256(data).hexdigest()
            if len(data) == expected["size"] and digest == expected["sha256"] == item.get("sha256"):
                found[path] = data
    return found


def mac_holds(mac_repo, head, invoke_fn):
    """True when a ref or HEAD of the Mac clone reaches `head`, so what was committed there is on this machine."""
    if not mac_repo or not head:
        return False
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    git = ["git", "-C", os.path.expanduser(mac_repo)]
    try:
        if invoke_fn([*git, "for-each-ref", "--contains", head, "--format=%(refname)"], limit=10, env=env).strip():
            return True
        invoke_fn([*git, "merge-base", "--is-ancestor", head, "HEAD"], limit=10, env=env)
        return True
    except QUERY_ERRORS:
        return False


def _parent(root, path, *, create):
    """(fd of the folder that holds `path` under the fd `root`, its name), following no link."""
    parts = path.split("/")
    fd = os.dup(root)
    try:
        for part in parts[:-1]:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = below
    except OSError:
        os.close(fd)
        raise
    return fd, parts[-1]


def disk_sha(root, path):
    """SHA-256 of the mirrored file, None when nothing is there, "" when what is there is not a plain file."""
    if root is None:
        return None
    try:
        fd, name = _parent(root, path, create=False)
    except FileNotFoundError:
        return None
    except OSError:
        return ""
    try:
        try:
            handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            return None
        except OSError:
            return ""
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > FILE_LIMIT:
            os.close(handle)
            return ""
        with os.fdopen(handle, "rb") as stream:
            return hashlib.sha256(stream.read()).hexdigest()
    finally:
        os.close(fd)


def disk_sizes(root, paths):
    """{path: lstat size} of those of `paths` that something other than a folder stands at. Only a missing entry is
    absent: a size that cannot be read stops the pass, so that no limit is passed on a guess."""
    sizes = {}
    for path in paths:
        if root is None:
            break
        try:
            fd, name = _parent(root, path, create=False)
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            finally:
                os.close(fd)
        except FileNotFoundError:
            continue
        except OSError:
            raise MirrorError("size_unknown") from None
        if not stat.S_ISDIR(info.st_mode):
            sizes[path] = info.st_size
    return sizes


def _write(root, path, data, ready):
    """Put `data` at `path` through a new temporary file; False, with nothing replaced, when ready() says no."""
    fd, name = _parent(root, path, create=True)
    try:
        temporary = f".mirror-tmp-{secrets.token_hex(8)}"  # only ever a new file: an existing one is never opened
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if not ready():  # asked last: writing and syncing take long enough for things to change
                return False
            os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
            return True
        finally:
            try:
                os.unlink(temporary, dir_fd=fd)
            except FileNotFoundError:
                pass
    finally:
        os.close(fd)


def _remove(root, path):
    fd, name = _parent(root, path, create=False)
    try:
        os.unlink(name, dir_fd=fd)
    finally:
        os.close(fd)
    parts = path.split("/")[:-1]
    while parts:  # drop the folders this leaves empty
        fd, name = _parent(root, "/".join(parts), create=False)
        try:
            os.rmdir(name, dir_fd=fd)
        except OSError:
            return
        finally:
            os.close(fd)
        parts.pop()


def decide(managed, listing, repo, root, held, hold=False):
    """What a pass would do to the mirror: {add, update, delete, forget, same, stale, conflicts, overflow}.

    `managed` is the manifest's files; only these are ever replaced or removed. A file that is no longer listed is
    removed only after a complete listing of the same clone, branch and origin as when it was last seen, at the same
    HEAD or once the Mac holds the new one (`held()`): otherwise a commit on the server would make it vanish from both
    places. The limits are counted from what is on disk now, so a removal or a smaller version that is only planned
    makes no room; past them, as with `hold`, nothing is removed."""
    plan = {name: [] for name in ("add", "update", "delete", "forget", "same", "stale", "conflicts", "overflow")}
    listed = {f["path"]: f for f in listing["files"]}
    kept_out = {path for path, _ in listing["excluded"]} | set(listing["overflow"])
    for path, entry in sorted(managed.items()):
        if path in listed:
            continue
        settled = (not listing["truncated"] and path not in kept_out and entry.get("repo") == repo
                   and entry.get("origin") == listing["origin"] and entry.get("branch") == listing["branch"]
                   and (entry.get("head") == listing["head"] or held()))
        if not settled:
            plan["stale"].append(path)
            continue
        found = disk_sha(root, path)
        if found is None:
            plan["forget"].append(path)
        elif found in (entry["sha256"], entry.get("next")):
            plan["delete"].append(path)
        else:
            plan["conflicts"].append(path)
    leaving = {fold(path) for path in plan["delete"]}  # a rename that only changes case or normalization
    sizes = disk_sizes(root, managed)
    count, total = len(sizes), sum(sizes.values())
    for path, item in sorted(listed.items()):
        entry = managed.get(path)
        found = None if entry is None and fold(path) in leaving else disk_sha(root, path)
        if found is None:
            kind = "add"
        elif entry is None:  # not ours, even with the same content: taking it over would let a later pass remove it
            kind = "conflicts"
        elif found == item["sha256"]:
            kind = "same"
        elif found and found in (entry.get("sha256"), entry.get("next")):
            kind = "update"
        else:
            kind = "conflicts"
        if kind in ("add", "update"):
            more, grows = int(path not in sizes), max(0, item["size"] - sizes.get(path, 0))
            if (more and count + more > COUNT_LIMIT) or (grows and total + grows > TOTAL_LIMIT):
                plan["overflow"].append(path)
                continue
            count, total = count + more, total + grows
        plan[kind].append(path)
    if hold or plan["overflow"]:
        plan["stale"] += plan["delete"] + plan["forget"]
        plan["delete"], plan["forget"] = [], []
    return {name: sorted(paths) for name, paths in plan.items()}


def _report(row, folder, **more):
    return dict({"host": row["host"], "space": row["space"], "path": str(folder / "files")}, **more)


def pull_space(state_dir, project, row, *, apply, invoke_fn, guard=None, check=lambda: None, clones=()):
    """One pass over one bound space. Without `apply` nothing is created or written. `guard()` is called after
    everything was fetched, `check()` before every chunk and every change; both raise to stop. `clones` are further
    local repositories the mirror may not be inside."""
    folder = space_dir(state_dir, project, row)
    lock = root = None
    try:
        if apply:
            check_location(folder, [row.get("mac_repo"), *clones])
            _make_private(state_dir, folder)
            try:
                lock = open_lock(folder / ".mirror.lock", time.monotonic() + 0.05)
            except TimeoutError:
                return _report(row, folder, status="busy", error="another pull of this space is running")
        manifest = load_manifest(folder) or {"v": 1, "files": {}}
        try:
            if (folder / "files").is_dir():
                root = os.open(folder / "files", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            return _pass(folder, project, row, manifest, root, apply, invoke_fn, guard, check)
        except MirrorError as error:
            if apply:  # the files stay; only what happened is recorded
                check()
                stored = load_manifest(folder) or manifest  # what a pass recorded before writing stays recorded
                save(folder / MANIFEST, dict(stored, status="error", error=str(error), at=time.time()))
            return _report(row, folder, status="error", error=str(error))
    finally:
        for fd in (root, lock):
            if fd is not None:
                os.close(fd)


def _pass(folder, project, row, manifest, root, apply, invoke_fn, guard, check):
    listing = list_server(row, invoke_fn)
    known = []

    def held():
        if not known:
            known.append(mac_holds(row.get("mac_repo"), listing["head"], invoke_fn))
        return known[0]

    managed = manifest["files"]
    plan = decide(managed, listing, row["repo"], root, held)

    def limits_hit(plan):
        over = {name: listing[name] for name in ("excluded", "excluded_total", "overflow", "truncated")}
        if plan["overflow"]:
            over.update(overflow=sorted({*over["overflow"], *plan["overflow"]}), truncated=True)
        return over

    seen = limits_hit(plan)
    if not apply:
        return _report(row, folder, status="planned", head=listing["head"], **seen,
                       **{name: plan[name] for name in ("add", "update", "delete", "stale", "conflicts")})
    listed = {f["path"]: f for f in listing["files"]}
    wanted = [listed[path] for path in plan["add"] + plan["update"]]
    fetched = fetch_files(row, listing["head"], wanted, invoke_fn, check)
    if guard:
        guard()
    changed = sorted(f["path"] for f in wanted if f["path"] not in fetched)  # they changed on the server meanwhile
    # Decided again from the disk as it is now; an incomplete transfer removes nothing.
    plan = decide(managed, listing, row["repo"], root, held, hold=bool(changed))
    seen = limits_hit(plan)
    now = time.time()
    meta = {"repo": row["repo"], "head": listing["head"], "branch": listing["branch"], "origin": listing["origin"]}
    entries = dict(managed)
    writing = sorted(path for path in plan["add"] + plan["update"] if path in fetched)
    # A rename of case or normalization only: both names may be one disk entry. {new name: old name}
    new_names = {fold(path): path for path in writing if path not in managed}
    renames = {new_names[fold(path)]: path for path in plan["delete"] if fold(path) in new_names}
    for path in writing:  # recorded first: a pass cut short must not look like a local edit later
        key = renames.get(path, path)  # a rename is recorded on the old name until it has happened
        before = managed.get(key)
        entry = dict(before or dict(meta, sha256=listed[path]["sha256"], size=len(fetched[path])),
                     next=listed[path]["sha256"])
        if before and before.get("next") and disk_sha(root, key) == before["next"]:
            entry["sha256"] = before["next"]  # an earlier pass got this far
        entries[key] = entry
    check()
    save(folder / MANIFEST, dict(manifest, files=entries, status="error", error="interrupted", at=now))
    conflicts, written, deleted = list(plan["conflicts"]), 0, 0
    for path in plan["forget"]:
        del entries[path]
    sizes = disk_sizes(root, (path for path in managed if path in entries))  # as it is now, local edits included
    done, over = set(), []

    def past(held, count, growth=0):  # would the mirror hold more than it may?
        return count > COUNT_LIMIT or sum(held.values()) + growth > TOTAL_LIMIT

    def measure():  # as the disk is this moment; `sizes` also names what this pass has added
        return disk_sizes(root, {*sizes, *(path for path in managed if path in entries)})

    def remove(path):
        """Remove a copy unless it was edited here, looked at again now. True when nothing of it is left."""
        nonlocal deleted
        found = disk_sha(root, path)
        if found is not None:
            if found not in (managed[path]["sha256"], entries[path].get("next"), managed[path].get("next")):
                return False
            _remove(root, path)
            deleted += 1
        del entries[path]
        return True

    def put(path):
        nonlocal written
        check()
        old, entry, size = renames.get(path), managed.get(path, {}), len(fetched[path])

        def still_ours():
            check()
            if old is None:
                return disk_sha(root, path) in (None, entry.get("sha256"), entry.get("next"))
            ours = (None, managed[old]["sha256"], managed[old].get("next"))
            # Writing and syncing took a while and other copies may have grown: asked again before the old name goes.
            now = measure()
            if past(now, len(now) + (old not in now), max(0, size - now.get(old, 0))):
                over.append(path)
                return False
            check()
            # The old name goes only now, with the new content already on disk.
            return disk_sha(root, path) in ours and remove(old)

        try:
            if not _write(root, path, fetched[path], still_ours):
                if path not in over:
                    conflicts.append(path)
                return
        except OSError:
            conflicts.append(path)
            return
        entries[path] = dict(meta, sha256=listed[path]["sha256"], size=size)
        sizes.pop(old, None)
        sizes[path] = size
        done.add(path)
        written += 1

    # Writes come before removals, and renames last among them: once a limit is met on the way, nothing is removed.
    for path in writing:
        if path in renames:
            continue
        growth = len(fetched[path]) - sizes.get(path, 0)  # what shrinks or stays may be written even past a limit
        if len(sizes) + (path not in sizes) > COUNT_LIMIT or (growth > 0 and past(sizes, len(sizes), growth)):
            over.append(path)
        else:
            put(path)
    if renames and (over or past(sizes, len(sizes) + sum(old not in sizes for old in renames.values()),
                                 sum(max(0, len(fetched[new]) - sizes.get(old, 0)) for new, old in renames.items()))):
        over += renames
    else:
        for path in renames:
            if over:
                over.append(path)
            else:
                put(path)
    # One more look before anything is removed: a copy edited while this pass wrote can have put it past a limit.
    late = False
    if done:
        now = measure()
        late = past(now, len(now))
    for path in plan["delete"]:
        if over or late:
            plan["stale"] = sorted([*plan["stale"], path])
        elif path not in renames.values():
            check()
            try:
                if not remove(path):
                    conflicts.append(path)
            except OSError:
                conflicts.append(path)
    for path in writing:
        if path in done:
            continue
        key = renames.get(path, path)
        if key in managed:
            entries[key] = managed[key]
        else:
            entries.pop(key, None)
    for path in plan["same"]:
        entries[path] = dict(meta, sha256=listed[path]["sha256"], size=listed[path]["size"])
    if over or late:
        seen = dict(seen, overflow=sorted({*seen["overflow"], *over}), truncated=True)
    for path in conflicts:  # still dirty there, so it counts as seen at this HEAD
        if path in listed and path in entries:
            entries[path] = dict(entries[path], **meta)
    status = "stale" if plan["stale"] or conflicts or changed or seen["truncated"] else "synced"
    check()
    save(folder / MANIFEST, {
        "v": 1, "project": project, "host": row["host"], "space": row["space"], "base_head": listing["head"],
        "branch": listing["branch"], "origin": listing["origin"], "files": entries, "deleted": listing["deleted"],
        "conflicts": sorted(conflicts), "stale_files": plan["stale"], "changed_during_transfer": changed, **seen,
        "status": status, "error": None, "at": now, "synced_at": now})
    return _report(row, folder, status=status, head=listing["head"], written=written,
                   deleted=deleted, stale=plan["stale"], conflicts=sorted(conflicts),
                   changed_during_transfer=changed, **seen)


def space_status(state_dir, project, row):
    """What the last pass left for one bound space; reads only this machine."""
    folder = space_dir(state_dir, project, row)
    try:
        manifest = load_manifest(folder) if folder.is_dir() else None
    except (OSError, ValueError) as error:
        return _report(row, folder, status="error", error=str(error))
    if manifest is None:
        return _report(row, folder, status="never", base_head=None, managed_count=0)
    names = ("deleted", "excluded", "excluded_total", "overflow", "conflicts", "stale_files", "error", "synced_at")
    found = {name: manifest.get(name) for name in names}
    found["deleted_tombstones"] = found.pop("deleted") or []
    return _report(row, folder, status=manifest.get("status"), base_head=manifest.get("base_head"),
                   managed_count=len(manifest["files"]), **found)


class MirrorSync(CodeSync):
    """The same one-child supervisor as CodeSync. A pass only reads the server, so when it is due next is kept in
    memory: a restarted watch just looks again."""

    def __init__(self, targets, command, **clocks):
        super().__init__(targets, command, **clocks)
        self.due = {}  # (project, row key): (wall time, failures)

    def _start(self, once):
        try:
            targets = self.targets()
        except (OSError, ValueError) as exc:
            self.results["(projects)"] = {"error": str(exc)}
            return
        due = []
        for target in targets:
            name = target["project"]
            if "error" in target:
                self.results[name] = {"error": target["error"]}
                continue
            for row in target["rows"]:
                key = f"{row['host']}/{row['space']}"
                try:
                    check_segments(name, row)
                except (ValueError, TypeError) as exc:  # refused here: no child, no path
                    self.results.setdefault(name, {})[key] = {"status": "error", "error": str(exc)}
                    continue
                when = self.due.get((name, key), (0, 0))[0]
                if when <= self.now() and not (once and (name, key) in self.ran):
                    due.append((when, name, key, target, row))
        if not due:
            return
        _, name, key, target, row = min(due, key=lambda item: item[:3])
        self.ran.add((name, key))
        output = tempfile.TemporaryFile()
        try:
            process = subprocess.Popen(self.command(target, row), stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
        except (OSError, ValueError) as exc:
            output.close()
            self.results[name] = {"error": str(exc)}
            return
        self.child = {"process": process, "output": output, "project": name, "key": key,
                      "interval": target["interval"], "started": self.mono()}

    def _finish(self):
        self.child["output"].seek(0)
        try:
            summary = json.loads(self.child["output"].read())
            if not isinstance(summary, dict) or summary.get("status") not in MIRROR_STATUSES:
                raise ValueError("unexpected answer")
        except ValueError:
            summary = {"status": "error", "error": "child_no_answer"}
        self._settle(summary)

    def _settle(self, summary):
        child, self.child = self.child, None
        child["output"].close()
        status, name, key = summary["status"], child["project"], child["key"]
        failures, delay = 0, child["interval"]
        if status not in MIRROR_STATUSES:  # stopped by the watch itself
            status = "error"
        if status == "error":
            failures = self.due.get((name, key), (0, 0))[1] + 1
            delay = max(delay, min(MIRROR_RETRY_S * 2 ** min(failures - 1, 10), MIRROR_RETRY_MAX_S))
        self.due[name, key] = (self.now() + delay, failures)
        self.results.setdefault(name, {})[key] = {
            "status": status, "error": summary.get("error") or next(iter(summary.get("reasons") or []), None)}


class Children:
    """The watch's one child slot, which its supervisors take in turn."""

    def __init__(self, *members):
        self.members = list(members)
        self.seen = (time.monotonic(), time.time())

    @property
    def running(self):
        return any(member.child for member in self.members)

    def tick(self, *, once=False, start=True):
        reading = (time.monotonic(), time.time())
        gap, self.seen = clock_gap(self.seen, reading), reading
        for member in self.members:
            member.tick(once=once, start=False)
        if not start or gap or self.running:
            return
        for member in list(self.members):
            member.tick(once=once)
            if member.child:  # the other one goes first next time
                self.members.remove(member)
                self.members.append(member)
                return

    def interrupt(self):
        for member in self.members:
            member.interrupt()

    def close(self):
        for member in self.members:
            member.close()
