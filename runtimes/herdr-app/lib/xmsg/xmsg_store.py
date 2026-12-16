"""Storage, M2 repo guards, policy normalization, room log reader, and registry helpers for herdr-xmsg."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from mailbox_io import lock_exclusive, private, read, save

MAX_WOKEN = 512
MAX_VIEW_MESSAGES = 500
DEFAULT_POLICY = {
    "auto_sync": False,
    "sync_interval_s": 15,
    "wake_enabled": False,
    "wake_cooldown_s": 60,
}


def default_root():
    return Path.home() / ".local/state/herdr-xmsg"


def merge_policy(raw):
    """Return a normalized policy dict merged over DEFAULT_POLICY."""
    merged = dict(DEFAULT_POLICY)
    if isinstance(raw, dict):
        for key in DEFAULT_POLICY:
            if key in raw:
                merged[key] = raw[key]
    return merged


def prune_view_messages(view, max_messages=MAX_VIEW_MESSAGES):
    """Retain all unacked messages plus newest max_messages settled messages; update pruned_count/min_seq."""
    if not isinstance(max_messages, int) or max_messages < 1:
        raise ValueError("max_messages must be >= 1")
    rows = view.get("messages")
    if not isinstance(rows, dict):
        view["pruned_count"] = int(view.get("pruned_count", 0))
        view.setdefault("min_seq", None)
        return 0
    pending, settled = [], []
    for mid, msg in rows.items():
        if isinstance(msg, dict) and msg.get("pending_for"):
            pending.append((int(msg.get("seq", 0)), mid, msg))
        else:
            seq = int(msg.get("seq", 0)) if isinstance(msg, dict) else 0
            settled.append((seq, mid, msg))
    settled.sort(key=lambda item: (item[0], item[1]))
    dropped = max(0, len(settled) - max_messages)
    kept_settled = settled[-max_messages:] if dropped else settled
    if dropped:
        kept = sorted(pending + kept_settled, key=lambda item: (item[0], item[1]))
        view["messages"] = {mid: msg for _seq, mid, msg in kept}
    view["pruned_count"] = int(view.get("pruned_count", 0)) + dropped
    seqs = [int(m.get("seq", 0)) for m in view["messages"].values() if isinstance(m, dict)]
    view["min_seq"] = min(seqs) if seqs else view.get("min_seq")
    return dropped


def _stignore_excludes(stignore_path, rel_xmsg):
    """Return True iff Syncthing .stignore contains a non-negated rule covering rel_xmsg."""
    if stignore_path.is_symlink() or not stignore_path.is_file():
        return False
    accepted = {
        ".xmsg", ".xmsg/", "**/.xmsg", "**/.xmsg/",
        rel_xmsg, rel_xmsg + "/", "/" + rel_xmsg, "/" + rel_xmsg + "/",
    }
    try:
        lines = stignore_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("//") or line.startswith("!"):
            continue
        if re.sub(r"^(?:\(\?[di]\))+", "", line).strip() in accepted:
            return True
    return False


def check_repo_guards(repo, run_cmd, *, fix=False):
    """Inspect M2 repo guards (Syncthing .stignore + git untracked/info/exclude); writes only when fix=True."""
    repo = Path(repo)
    issues = []
    syncthing_ok = True
    for anc in (repo, *repo.parents):
        if (anc / ".stfolder").exists() or (anc / ".stignore").exists():
            rel_xmsg = (repo / ".xmsg").relative_to(anc).as_posix()
            if not _stignore_excludes(anc / ".stignore", rel_xmsg):
                syncthing_ok = False
                issues.append("syncthing detected without .xmsg in .stignore")
                break

    git_repo = False
    tracked_xmsg = False
    git_excluded = None
    try:
        inside = run_cmd(["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"], limit=4)
        git_repo = inside.decode("utf-8", errors="replace").strip() == "true"
    except (subprocess.CalledProcessError, FileNotFoundError, OSError, TimeoutError):
        git_repo = False

    if git_repo:
        tracked = run_cmd(["git", "-C", str(repo), "ls-files", "--", ".xmsg"], limit=4).decode("utf-8", errors="replace").strip()
        if tracked:
            tracked_xmsg = True
            issues.append(".xmsg is tracked by git")

        prefix = run_cmd(["git", "-C", str(repo), "rev-parse", "--show-prefix"], limit=4).decode("utf-8", errors="replace").strip()
        pattern = "/" + prefix + ".xmsg/"
        exclude_raw = run_cmd(["git", "-C", str(repo), "rev-parse", "--git-path", "info/exclude"], limit=4).decode("utf-8", errors="replace").strip()
        exclude_path = Path(exclude_raw) if os.path.isabs(exclude_raw) else (repo / exclude_raw)
        if exclude_path.is_symlink():
            git_excluded = False
            issues.append("symlinked git info/exclude")
        else:
            existing = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else ""
            present = pattern in [ln.strip() for ln in existing.splitlines()]
            if not present and fix and not issues:
                exclude_path.parent.mkdir(parents=True, exist_ok=True)
                sep = "" if (not existing or existing.endswith("\n")) else "\n"
                exclude_path.write_text(existing + sep + pattern + "\n", encoding="utf-8")
                present = True
            git_excluded = present
            if not present:
                issues.append(f"missing {pattern} in git info/exclude")

    return {
        "git_repo": git_repo,
        "tracked_xmsg": tracked_xmsg,
        "git_excluded": git_excluded,
        "syncthing_ok": syncthing_ok,
        "issues": issues,
    }


def guard_repo_xmsg(repo, run_cmd):
    """Enforce M2 safety: ancestor Syncthing .stignore guard + git untracked/info/exclude guard."""
    report = check_repo_guards(repo, run_cmd, fix=True)
    if report["issues"]:
        raise ValueError(report["issues"][0])


def check_state_parents(create):
    # .local and state may be shared with other applications. Never chmod them.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(Path.home(), flags)
    try:
        for part in (".local", "state"):
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if create:
                    raise
                return
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("unsafe state parent")
    finally:
        os.close(fd)


def open_lock(path, deadline):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("unsafe project lock")
        lock_exclusive(fd, deadline)
        return fd
    except Exception:
        os.close(fd)
        raise


def inspect_xmsg_repo(repo, expected_slug=None):
    """Validate <repo>/.xmsg/ (0700, non-symlink) and read project.json (0600); returns (folder, state)."""
    repo = Path(repo)
    xmsg = repo / ".xmsg"
    pjson = xmsg / "project.json"
    if not repo.is_dir() or xmsg.is_symlink() or not xmsg.is_dir() or pjson.is_symlink() or not pjson.is_file():
        raise ValueError("missing xmsg repo state")
    private(xmsg, create=False)
    state = read(pjson, None)
    if not isinstance(state, dict) or not state.get("project"):
        raise ValueError("invalid project.json")
    if expected_slug is not None and state.get("project") != expected_slug:
        raise ValueError("project mismatch")
    return xmsg, state


def registry_read(base=None):
    base = default_root() if base is None else base
    if not base.exists():
        return {"v": 1, "projects": {}}
    if base.absolute() == default_root():
        check_state_parents(create=False)
    if base.is_symlink():
        raise ValueError("linked state root")
    private(base, create=False)
    data = read(base / "registry.json", None)
    if data is None:
        return {"v": 1, "projects": {}}
    if not isinstance(data, dict) or not isinstance(data.get("projects"), dict):
        raise ValueError("invalid registry.json")
    return {"v": 1, "projects": dict(data["projects"])}


def registry_modify(fn, deadline, *, base=None, create=True):
    base = default_root() if base is None else base
    if not create and not base.exists():
        res, _ = fn({"v": 1, "projects": {}})
        return res
    if base.absolute() == default_root():
        check_state_parents(create=create)
    if base.is_symlink():
        raise ValueError("linked state root")
    private(base, create=create)
    fd = open_lock(base / "registry.lock", deadline)
    try:
        raw = read(base / "registry.json", None)
        if raw is None:
            reg = {"v": 1, "projects": {}}
        elif isinstance(raw, dict) and isinstance(raw.get("projects"), dict):
            reg = {"v": 1, "projects": dict(raw["projects"])}
        else:
            raise ValueError("invalid registry.json")
        res, changed = fn(reg)
        if changed:
            save(base / "registry.json", reg)
        return res
    finally:
        os.close(fd)


def registry_upsert(slug, repo_str, deadline, *, replace=False, base=None):
    def _update(reg):
        projects = reg["projects"]
        existing = projects.get(slug)
        if existing is not None and existing != repo_str and not replace:
            raise ValueError("project already registered to another repo")
        for other_slug, other_repo in projects.items():
            if other_slug != slug and other_repo == repo_str:
                raise ValueError("repo already registered under another project")
        if existing == repo_str:
            return reg, False
        projects[slug] = repo_str
        return reg, True

    return registry_modify(_update, deadline, base=base, create=True)


def registry_prune(deadline, base=None):
    base = default_root() if base is None else base
    if not (base / "registry.json").exists():
        return {"pruned": [], "kept": []}

    def _prune(reg):
        pruned, kept = [], {}
        for slug, repo_str in sorted(reg["projects"].items()):
            try:
                inspect_xmsg_repo(repo_str, expected_slug=slug)
                kept[slug] = repo_str
            except (OSError, ValueError):
                pruned.append(slug)
        if pruned:
            reg["projects"] = kept
        return {"pruned": pruned, "kept": sorted(kept)}, bool(pruned)

    return registry_modify(_prune, deadline, base=base, create=False)


def _scan_flat_projects(root_dir):
    out = {}
    if not root_dir.exists():
        return out
    if root_dir.absolute() == default_root():
        check_state_parents(create=False)
    if root_dir.is_symlink():
        raise ValueError("linked state root")
    private(root_dir, create=False)
    for p in sorted(root_dir.iterdir()):
        if (re.fullmatch("[a-z][a-z0-9_-]{0,47}", p.name)
                and not p.is_symlink() and p.is_dir()
                and not (p / "project.json").is_symlink()
                and (p / "project.json").is_file()):
            st = read(p / "project.json", {})
            out[p.name] = {
                "project": st.get("project") or p.name,
                "repo": None,
                "status": st.get("status", "active"),
            }
    return out


def list_projects(root_arg, include_archived):
    entries = {}
    if root_arg is not None:
        entries = _scan_flat_projects(root_arg)
    else:
        base = default_root()
        if not base.exists():
            return []
        for slug, repo_str in sorted(registry_read(base)["projects"].items()):
            try:
                _folder, st = inspect_xmsg_repo(repo_str, expected_slug=slug)
                entries[slug] = {"project": slug, "repo": repo_str, "status": st.get("status", "active")}
            except (OSError, ValueError):
                entries[slug] = {"project": slug, "repo": repo_str, "status": "missing", "missing": True}
        for slug, item in _scan_flat_projects(base).items():
            entries.setdefault(slug, item)

    rows = [entries[k] for k in sorted(entries)]
    return rows if include_archived else [r for r in rows if r["status"] != "archived"]


def resolve_project_folder(args, *, create=False):
    """Return (folder, repo_or_None) for the 3 modes: --repo, --root, or registry/legacy."""
    if args.repo is not None:
        repo = Path(os.path.realpath(args.repo))
        if not repo.is_dir():
            raise ValueError("repo directory not found")
        folder = repo / ".xmsg"
        if not create and not (folder.is_dir() and not folder.is_symlink()):
            raise ValueError("initialize project first")
        return folder, repo

    if args.root is not None:
        if args.project is None:
            raise ValueError("a project is required")
        if args.root.absolute() == default_root():
            check_state_parents(create)
        if args.root.is_symlink():
            raise ValueError("linked state root")
        if not create and not (args.root / args.project).is_dir():
            raise ValueError("initialize project first")
        private(args.root, create=create)
        return args.root / args.project, None

    if args.project is None:
        raise ValueError("a project is required")
    base = default_root()
    if create:
        check_state_parents(True)
        if base.is_symlink():
            raise ValueError("linked state root")
        private(base, create=True)
        return base / args.project, None

    reg = registry_read(base)
    if args.project in reg["projects"]:
        repo = Path(reg["projects"][args.project])
        try:
            folder, _st = inspect_xmsg_repo(repo, expected_slug=args.project)
        except (OSError, ValueError):
            raise ValueError("registered project repo missing") from None
        return folder, repo

    if base.exists() and not base.is_symlink():
        flat = base / args.project
        if not flat.is_symlink() and flat.is_dir() and (flat / "project.json").is_file():
            private(base, create=False)
            return flat, None

    raise ValueError("initialize project first")


def read_room_log(folder, room_id, *, offset=0, min_size=0, strict=False):
    """Read JSONL turns from <folder>/.oms/threads/<room_id>.jsonl via O_NOFOLLOW; returns (turns, new_offset)."""
    if not isinstance(room_id, str) or not re.fullmatch(r"room-[a-z0-9_-]+", room_id):
        raise ValueError("invalid room id")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(folder, flags)
    try:
        for part in (".oms", "threads"):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if os.fstat(fd).st_uid != os.getuid():
                raise ValueError("unsafe room directory")
        file_fd = os.open(f"{room_id}.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(file_fd, "rb") as stream:
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError("unsafe room log")
        if max(offset, min_size) > info.st_size:
            raise ValueError("room log truncated")
        stream.seek(offset)
        chunk = stream.read()
    if strict:
        turns = [json.loads(line) for line in chunk.decode("utf-8", errors="strict").splitlines() if line.strip()]
        return turns, offset + len(chunk)
    last_nl = chunk.rfind(b"\n")
    if last_nl < 0:
        return [], offset
    complete = chunk[: last_nl + 1]
    turns = [json.loads(line) for line in complete.decode("utf-8").splitlines() if line.strip()]
    return turns, offset + len(complete)
