"""Read-only diagnostics for herdr-xmsg (`herdr-xmsg doctor`)."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time

from mailbox_io import private, read
from xmsg_store import (
    DEFAULT_LIMITS,
    check_repo_guards,
    check_state_parents,
    default_root,
    host_block,
    inspect_xmsg_repo,
    limit_violations,
    list_projects,
    merge_limits,
    read_room_log,
    route_error,
    registry_read,
)

SKILL_ROOTS = (
    ("gjc", ".gjc/agent", ".gjc/agent/skills/herdr-xmsg/SKILL.md"),
    ("claude", ".claude", ".claude/skills/herdr-xmsg/SKILL.md"),
    ("codex", ".codex", ".codex/skills/herdr-xmsg/SKILL.md"),
    ("agents", ".agents", ".agents/skills/herdr-xmsg/SKILL.md"),
)
REMOTE_PROBE_SH = (
    'p=0; { command -v herdr-xmsg-peer >/dev/null 2>&1 || [ -x "$HOME/.local/bin/herdr-xmsg-peer" ]; } && p=1; '
    'b=0; d="$HOME/.cache/herdr-xmsg/projects/$1/$2"; '
    '[ -d "$d" ] && [ ! -L "$d" ] && b=1; '
    'printf "%s %s\\n" "$p" "$b"'
)
DEFAULT_MEM_HOSTS = ("lcdd-local", "lcdd-ai-master", "lcdd-server")
DEFAULT_DENIED_HOSTS = frozenset(DEFAULT_LIMITS["denied_hosts"])
REMOTE_MEM_PROBE_SH = (
    'mt=0; ma=0; l1=0; nv=none; ck=0; '
    '[ -r /proc/meminfo ] && { '
    'mt=$(awk "/^MemTotal:/{print \\$2; exit}" /proc/meminfo); '
    'ma=$(awk "/^MemAvailable:/{print \\$2; exit}" /proc/meminfo); }; '
    '[ -r /proc/loadavg ] && l1=$(awk "{print \\$1; exit}" /proc/loadavg); '
    'nv=$(node -v 2>/dev/null || echo none); '
    '[ -d "$HOME/.cache/herdr-xmsg" ] && [ ! -L "$HOME/.cache/herdr-xmsg" ] && '
    'ck=$(du -sk "$HOME/.cache/herdr-xmsg" 2>/dev/null | awk "{print \\$1; exit}"); '
    'printf "%s %s %s %s %s\\n" "${mt:-0}" "${ma:-0}" "${l1:-0}" "${nv:-none}" "${ck:-0}"'
)


def _check_tools(local_only):
    tools = {name: bool(shutil.which(name)) for name in ("oms", "hc", "git")}
    issues = []
    for name in ("oms", "git"):
        if not tools[name]:
            issues.append(f"missing tool: {name}")
    if not local_only and not tools["hc"]:
        issues.append("missing tool: hc")
    return tools, issues


def _check_registry(strict):
    base = default_root()
    reg_path = base / "registry.json"
    info = {"exists": False, "mode": None, "entries": 0, "missing": []}
    issues = []
    if not base.exists():
        return info, issues
    try:
        check_state_parents(create=False)
        if base.is_symlink():
            raise ValueError("linked state root")
        private(base, create=False)
    except (OSError, ValueError) as exc:
        if strict:
            issues.append(f"registry root error: {exc}")
        return info, issues

    if not reg_path.exists() and not reg_path.is_symlink():
        return info, issues
    info["exists"] = True
    try:
        st = os.lstat(reg_path)
        info["mode"] = f"{stat.S_IMODE(st.st_mode):04o}"
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ValueError("registry.json is not a regular file")
        if stat.S_IMODE(st.st_mode) != 0o600:
            raise ValueError(f"registry.json mode {info['mode']} != 0600")
        reg = registry_read(base)
    except (OSError, ValueError) as exc:
        if strict:
            issues.append(f"registry error: {exc}")
        return info, issues

    projects = reg.get("projects", {})
    info["entries"] = len(projects)
    for slug, repo_str in sorted(projects.items()):
        try:
            inspect_xmsg_repo(repo_str, expected_slug=slug)
        except (OSError, ValueError):
            info["missing"].append(slug)
    if strict and info["missing"]:
        issues.append(f"registry missing repos: {', '.join(info['missing'])}")
    return info, issues


def _check_skills():
    home = Path.home()
    roots = {}
    missing_for_present_hosts = []
    for key, parent_rel, skill_rel in SKILL_ROOTS:
        skill_path = home / skill_rel
        present = (not skill_path.parent.is_symlink()) and (not skill_path.is_symlink()) and skill_path.is_file()
        roots[key] = present
        if not present and (home / parent_rel).is_dir():
            missing_for_present_hosts.append(key)
    gemini_skipped = not (home / ".gemini/skills/herdr-xmsg").exists()
    issues = []
    if not gemini_skipped:
        issues.append("herdr-xmsg present under .gemini/skills (duplicate Antigravity load)")
    if missing_for_present_hosts:
        issues.append(f"missing herdr-xmsg skill in: {', '.join(missing_for_present_hosts)}")
    return {"roots": roots, "gemini_skipped": gemini_skipped}, issues


def _check_room_log(folder, room_id, view):
    min_size = int(view.get("offset", 0)) if isinstance(view, dict) else 0
    try:
        read_room_log(folder, room_id, offset=0, min_size=min_size, strict=True)
    except OSError as exc:
        return False, f"missing or unsafe room log: {exc.strerror or exc}"
    except ValueError as exc:
        return False, str(exc)
    return True, None


def _probe_remote_member(slug, name, route, invoke_fn, deadline):
    host = route.get("host") if isinstance(route, dict) else None
    box = route.get("box") if isinstance(route, dict) else None
    if not isinstance(host, str) or not host or not isinstance(box, str) or not box:
        return {
            "name": name, "host": host if isinstance(host, str) else "", "reachable": False,
            "peer_cli": False, "box_ok": False, "latency_ms": 0,
            "error": "invalid route (missing host or box)",
        }
    t0 = time.monotonic()
    remaining = deadline - t0
    if remaining <= 0:
        return {
            "name": name, "host": host, "reachable": False,
            "peer_cli": False, "box_ok": False, "latency_ms": 0,
            "error": "command deadline exceeded",
        }
    cmd = ["hc", "exec", "--on", host, "--timeout", "4", "--",
           "sh", "-c", REMOTE_PROBE_SH, "_", slug, box]
    try:
        raw = invoke_fn(cmd, limit=min(6, remaining)).decode("utf-8", errors="replace").strip()
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        parts = lines[-1].split() if lines else []
        if len(parts) < 2 or parts[-2] not in ("0", "1") or parts[-1] not in ("0", "1"):
            raise ValueError(f"unexpected probe output: {raw[:80]}")
        peer_cli = parts[-2] == "1"
        box_ok = parts[-1] == "1"
        return {
            "name": name, "host": host, "reachable": True,
            "peer_cli": peer_cli, "box_ok": box_ok,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "error": None,
        }
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "detail", "") or str(exc)
        return {
            "name": name, "host": host, "reachable": False,
            "peer_cli": False, "box_ok": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "error": detail[:160],
        }


def _check_project(slug, folder, repo, *, expected_slug=None, local_only, invoke_fn, deadline):
    issues = []
    checks = {
        "perms_ok": False,
        "git_excluded": True,
        "syncthing_ok": True,
        "oms_isolated": False,
        "room_log_ok": False,
    }
    status = "missing"
    state = None
    if folder is None or not folder.exists() or folder.is_symlink() or not folder.is_dir():
        issues.append("missing xmsg folder")
    else:
        try:
            private(folder, create=False)
            pjson = folder / "project.json"
            if pjson.is_symlink() or not pjson.is_file():
                raise ValueError("missing project.json")
            state = read(pjson, None)
            if not isinstance(state, dict) or not state.get("project") or not state.get("room"):
                raise ValueError("invalid project.json")
            lock_path = folder / "lock"
            if lock_path.exists() or lock_path.is_symlink():
                lst = os.lstat(lock_path)
                if not stat.S_ISREG(lst.st_mode) or lst.st_nlink != 1 or stat.S_IMODE(lst.st_mode) != 0o600:
                    raise ValueError("unsafe project lock")
            checks["perms_ok"] = True
            actual_slug = state.get("project") or slug
            if expected_slug is not None and actual_slug != expected_slug:
                issues.append(f"project mismatch: expected {expected_slug}, found {actual_slug}")
            slug = actual_slug
            status = state.get("status", "active")
        except (OSError, ValueError) as exc:
            issues.append(str(exc))

    if repo is not None:
        if not repo.is_dir():
            issues.append("repo directory not found")
            checks["git_excluded"] = False
            checks["syncthing_ok"] = False
        else:
            guard = check_repo_guards(repo, invoke_fn, fix=False)
            checks["syncthing_ok"] = guard["syncthing_ok"]
            checks["git_excluded"] = guard["git_excluded"] if guard["git_repo"] else True
            issues.extend(guard["issues"])

    if folder is not None and state is not None:
        room_id = state.get("room", "")
        oms_dir = folder / ".oms"
        leaked = bool(repo is not None and room_id and (repo / ".oms/threads" / f"{room_id}.jsonl").exists())
        checks["oms_isolated"] = oms_dir.is_dir() and not oms_dir.is_symlink() and not leaked
        if not checks["oms_isolated"]:
            issues.append("oms room leaked to repo .oms" if leaked else "missing isolated .xmsg/.oms")
        log_ok, log_err = _check_room_log(folder, room_id, state.get("view"))
        checks["room_log_ok"] = log_ok
        if log_err:
            issues.append(log_err)

    members = []
    routes = state.get("routes", {}) if isinstance(state, dict) else {}
    if not isinstance(routes, dict):
        issues.append("invalid routes in project.json")
        routes = {}
    cursors = state.get("cursor", {}) if isinstance(state, dict) else {}
    limits = None
    try:
        limits = merge_limits(state.get("limits") if isinstance(state, dict) else None)
        issues.extend(limit_violations(limits, routes))
    except ValueError as exc:
        issues.append(str(exc))
    remote_targets = []
    for name, route in sorted(routes.items()):
        if not isinstance(route, dict):
            err = "invalid route (expected object)"
            issues.append(f"member {name}: {err}")
            members.append({
                "name": name, "host": "", "reachable": False,
                "peer_cli": False, "box_ok": False, "latency_ms": 0, "error": err,
            })
            continue
        host = route.get("host")
        box_name = route.get("box")
        if host == "local":
            box_dir = (folder / box_name) if (folder is not None and isinstance(box_name, str) and box_name) else None
            box_ok = False
            err = None
            if box_dir is not None and (box_dir.exists() or box_dir.is_symlink()):
                try:
                    private(box_dir, create=False)
                    box_ok = True
                except (OSError, ValueError) as exc:
                    err = str(exc)
                    issues.append(f"member {name} (local): {err}")
            members.append({
                "name": name, "host": "local", "reachable": True,
                "peer_cli": True, "box_ok": box_ok, "latency_ms": 0, "error": err,
            })
        elif not isinstance(host, str) or not host or not isinstance(box_name, str) or not box_name:
            err = "invalid route (missing host or box)"
            issues.append(f"member {name}: {err}")
            members.append({
                "name": name, "host": host if isinstance(host, str) else "", "reachable": False,
                "peer_cli": False, "box_ok": False, "latency_ms": 0, "error": err,
            })
        elif (local_only or status == "archived" or limits is None
                or route_error(route) or host_block(limits, host)):
            # Never contact a blocked host or untrusted route, or any host when the limits cannot be read.
            reason = ("skipped (--local-only)" if local_only else "skipped (archived)" if status == "archived"
                      else "skipped (invalid limits)" if limits is None
                      else f"skipped ({route_error(route) or host_block(limits, host)})")
            members.append({
                "name": name, "host": host, "reachable": None,
                "peer_cli": None, "box_ok": None, "latency_ms": None, "error": reason,
            })
        else:
            remote_targets.append((name, route))

    if remote_targets:
        with ThreadPoolExecutor(max_workers=min(4, len(remote_targets))) as pool:
            jobs = [(name, pool.submit(_probe_remote_member, slug, name, route, invoke_fn, deadline))
                    for name, route in remote_targets]
            for name, job in jobs:
                res = job.result()
                members.append(res)
                if not res["reachable"]:
                    issues.append(f"member {name} ({res['host']}): unreachable ({res['error']})")
                elif not res["peer_cli"]:
                    issues.append(f"member {name} ({res['host']}): missing herdr-xmsg-peer")
                elif not res["box_ok"] and cursors.get(name, 0) > 0:
                    issues.append(f"member {name} ({res['host']}): missing synced mailbox")

    members.sort(key=lambda m: m["name"])
    proj_ok = all(checks.values()) and not issues
    return {
        "project": slug,
        "repo": str(repo) if repo is not None else None,
        "status": status,
        "ok": proj_ok,
        "checks": checks,
        "members": members,
        "issues": issues,
    }


def _collect_targets(args):
    if args.repo is not None:
        repo = Path(os.path.realpath(args.repo))
        folder = repo / ".xmsg"
        slug = args.project
        if slug is None and folder.is_dir() and not folder.is_symlink():
            try:
                st = read(folder / "project.json", {}) if (folder / "project.json").is_file() else {}
            except (OSError, ValueError):
                st = {}
            slug = st.get("project") if isinstance(st, dict) else None
        return [(slug or repo.name, folder, repo, args.project)]

    if args.project is not None:
        if args.root is not None:
            return [(args.project, args.root / args.project, None, args.project)]
        base = default_root()
        reg = registry_read(base) if base.exists() and not base.is_symlink() else {"projects": {}}
        if args.project in reg.get("projects", {}):
            repo = Path(reg["projects"][args.project])
            return [(args.project, repo / ".xmsg", repo, args.project)]
        return [(args.project, base / args.project, None, args.project)]

    base = args.root if args.root is not None else default_root()
    targets = []
    for row in list_projects(args.root, include_archived=True):
        repo = Path(row["repo"]) if row.get("repo") else None
        folder = (repo / ".xmsg") if repo is not None else (base / row["project"])
        targets.append((row["project"], folder, repo, row["project"]))
    return targets


def _safe_tree_bytes(root):
    """Sum regular file sizes under root without following symlinks."""
    root = Path(root)
    if not root.exists() or root.is_symlink() or not root.is_dir():
        return 0
    total = 0
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _measure_viewer_procs():
    """Return active local viewer Chrome/engine PIDs and RSS KiB."""
    procs = []
    try:
        out = subprocess.check_output(
            ["ps", "-axo", "pid=,rss=,command="],
            text=True, stderr=subprocess.DEVNULL, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return {"procs": [], "total_rss_kib": 0}
    me = os.getpid()
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid, rss = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        cmd = parts[2]
        if pid == me:
            continue
        kind = None
        if "herdr-viewer-b-" in cmd:
            kind = "chrome"
        elif any(tok in cmd for tok in ("viewer/3d/engine.mjs", "viewer/html/engine.mjs", "cdp-engine.mjs")):
            kind = "engine"
        if kind:
            procs.append({"pid": pid, "rss_kib": rss, "kind": kind, "cmd": cmd[:120]})
    return {"procs": procs, "total_rss_kib": sum(p["rss_kib"] for p in procs)}


def _count_orphan_profiles():
    """Read-only count & bytes of abandoned herdr-viewer-b-* Chrome profiles."""
    base = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    count, total_bytes, total_profiles = 0, 0, 0
    if not base.is_dir():
        return {"count": 0, "bytes": 0, "total_profiles": 0}
    try:
        entries = list(os.scandir(base))
    except OSError:
        return {"count": 0, "bytes": 0, "total_profiles": 0}
    uid = os.getuid()
    for entry in entries:
        if not entry.name.startswith("herdr-viewer-b-"):
            continue
        try:
            st = entry.stat(follow_symlinks=False)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
                continue
        except OSError:
            continue
        total_profiles += 1
        pid_file = Path(entry.path) / ".engine.pid"
        alive = False
        try:
            pst = os.lstat(pid_file)
            if stat.S_ISREG(pst.st_mode) and not stat.S_ISLNK(pst.st_mode):
                owner_pid = int(pid_file.read_text(encoding="utf-8").strip())
                alive = _pid_alive(owner_pid)
        except (OSError, ValueError):
            alive = False
        if not alive:
            count += 1
            total_bytes += _safe_tree_bytes(entry.path)
    return {"count": count, "bytes": total_bytes, "total_profiles": total_profiles}


def _measure_local_mem(targets):
    app_home = Path(os.environ.get("HERDR_APP_HOME", "").strip() or (Path.home() / ".config/herdr-app"))
    cache_root = app_home / "viewer-cache"
    cache_subdirs = {}
    if cache_root.is_dir() and not cache_root.is_symlink():
        try:
            for entry in sorted(os.scandir(cache_root), key=lambda e: e.name):
                if not entry.is_symlink() and entry.is_dir(follow_symlinks=False):
                    cache_subdirs[entry.name] = _safe_tree_bytes(entry.path)
        except OSError:
            pass
    viewer_cache_bytes = _safe_tree_bytes(cache_root)

    xmsg_projects = []
    xmsg_total = 0
    for slug, folder, _repo, _expected in targets:
        sz = _safe_tree_bytes(folder) if folder is not None else 0
        view_msgs, pruned = 0, 0
        if folder is not None and (folder / "project.json").is_file() and not (folder / "project.json").is_symlink():
            try:
                st = read(folder / "project.json", {})
                v = st.get("view") if isinstance(st, dict) else None
                if isinstance(v, dict):
                    view_msgs = len(v.get("messages", {})) if isinstance(v.get("messages"), dict) else 0
                    pruned = int(v.get("pruned_count", 0))
            except (OSError, ValueError):
                pass
        xmsg_total += sz
        xmsg_projects.append({
            "project": slug,
            "bytes": sz,
            "view_messages": view_msgs,
            "pruned_count": pruned,
        })

    proc_info = _measure_viewer_procs()
    return {
        "viewer_procs": proc_info["procs"],
        "viewer_rss_kib": proc_info["total_rss_kib"],
        "orphan_profiles": _count_orphan_profiles(),
        "viewer_cache_bytes": viewer_cache_bytes,
        "viewer_cache_subdirs": cache_subdirs,
        "xmsg_bytes": xmsg_total,
        "xmsg_projects": xmsg_projects,
    }


def _probe_remote_mem(host, invoke_fn, deadline):
    t0 = time.monotonic()
    remaining = deadline - t0
    if remaining <= 0:
        return {
            "host": host, "reachable": False,
            "mem_total_kib": 0, "mem_avail_kib": 0, "load1": None,
            "node_version": None, "xmsg_cache_kib": 0,
            "latency_ms": 0, "error": "command deadline exceeded",
        }
    cmd = ["hc", "exec", "--on", host, "--timeout", "4", "--", "sh", "-c", REMOTE_MEM_PROBE_SH]
    try:
        raw = invoke_fn(cmd, limit=min(6, remaining)).decode("utf-8", errors="replace").strip()
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        parts = lines[-1].split() if lines else []
        if len(parts) < 5:
            raise ValueError(f"unexpected mem probe output: {raw[:80]}")
        mem_total, mem_avail, load1, node_ver, cache_kib = parts[-5:]
        return {
            "host": host, "reachable": True,
            "mem_total_kib": int(mem_total),
            "mem_avail_kib": int(mem_avail),
            "load1": float(load1),
            "node_version": None if node_ver == "none" else node_ver,
            "xmsg_cache_kib": int(cache_kib),
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "error": None,
        }
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "detail", "") or str(exc)
        return {
            "host": host, "reachable": False,
            "mem_total_kib": 0, "mem_avail_kib": 0, "load1": None,
            "node_version": None, "xmsg_cache_kib": 0,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "error": detail[:160],
        }


def _target_limits(targets):
    """(limits per readable project, errors); an unverifiable project.json is an error, a missing one is not."""
    found, errors = [], []
    for slug, folder, _repo, _expected in targets:
        path = None if folder is None else folder / "project.json"
        if path is None or not (path.exists() or path.is_symlink()):
            continue
        try:
            if path.is_symlink():
                raise ValueError("project.json is a symlink")
            state = read(path, None)
            if not isinstance(state, dict):
                raise ValueError("invalid project.json")
            found.append(merge_limits(state.get("limits")))
        except (OSError, ValueError) as exc:
            errors.append(f"{slug}: {exc}")
    return found, errors


def _collect_mem_report(targets, projects, *, local_only, invoke_fn, deadline, target_error=None):
    limits, errors = _target_limits(targets)
    if target_error:
        errors.append(target_error)
    env_hosts = os.environ.get("HERDR_XMSG_MEM_HOSTS", "").strip()
    seed = [h.strip() for h in env_hosts.split(",") if h.strip()] if env_hosts else list(DEFAULT_MEM_HOSTS)
    seed += [m.get("host") for proj in projects for m in proj.get("members", [])]
    candidates = dict.fromkeys(h for h in seed if isinstance(h, str) and h and h != "local")
    # Same admission rule as members: a host any inspected project would refuse is not probed.
    skipped = set(DEFAULT_DENIED_HOSTS).union(*(lim["denied_hosts"] for lim in limits))
    skipped.update(h for h in candidates if any(host_block(lim, h) for lim in limits))
    hosts = [] if errors else [h for h in candidates if h not in skipped]

    remotes = []
    if not local_only and hosts:
        with ThreadPoolExecutor(max_workers=min(4, len(hosts))) as pool:
            jobs = [pool.submit(_probe_remote_mem, h, invoke_fn, deadline) for h in hosts]
            remotes = [job.result() for job in jobs]
    report = {
        "local": _measure_local_mem(targets),
        "remotes": remotes,
        "skipped_hosts": sorted(skipped),
    }
    if errors:
        report["error"] = "remote probing aborted: " + "; ".join(errors)
    return report


def run_doctor(args, *, invoke_fn, deadline):
    """Run read-only local (and optional remote) diagnostics; returns (report_dict, exit_code)."""
    local_only = bool(getattr(args, "local_only", False))
    include_mem = bool(getattr(args, "mem", False))
    strict_registry = args.root is None and args.repo is None
    tools, tool_issues = _check_tools(local_only)
    registry, reg_issues = _check_registry(strict=strict_registry)
    skills, skill_issues = _check_skills()
    top_issues = [*tool_issues, *reg_issues, *skill_issues]

    projects = []
    target_error = None
    try:
        targets = _collect_targets(args)
    except (OSError, ValueError) as exc:
        target_error = str(exc)
        top_issues.append(target_error)
        targets = []

    for slug, folder, repo, expected_slug in targets:
        projects.append(_check_project(
            slug, folder, repo, expected_slug=expected_slug,
            local_only=local_only, invoke_fn=invoke_fn, deadline=deadline))

    ok = (not top_issues) and all(p["ok"] for p in projects)
    report = {
        "ok": ok,
        "mode": "local-only" if local_only else "full",
        "checks": {
            "tools": tools,
            "registry": registry,
            "skills": skills,
        },
        "projects": projects,
        "issues": top_issues,
    }
    if include_mem:
        report["mem"] = _collect_mem_report(
            targets, projects, local_only=local_only, invoke_fn=invoke_fn, deadline=deadline,
            target_error=target_error)
    return report, (0 if ok else 1)
