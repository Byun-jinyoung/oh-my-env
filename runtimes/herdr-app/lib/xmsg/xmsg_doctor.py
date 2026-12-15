"""Read-only diagnostics for herdr-xmsg (`herdr-xmsg doctor`)."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time

from mailbox_io import private, read
from xmsg_store import (
    check_repo_guards,
    check_state_parents,
    default_root,
    inspect_xmsg_repo,
    list_projects,
    read_room_log,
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
        elif local_only or status == "archived":
            reason = "skipped (--local-only)" if local_only else "skipped (archived)"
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


def run_doctor(args, *, invoke_fn, deadline):
    """Run read-only local (and optional remote) diagnostics; returns (report_dict, exit_code)."""
    local_only = bool(getattr(args, "local_only", False))
    strict_registry = args.root is None and args.repo is None
    tools, tool_issues = _check_tools(local_only)
    registry, reg_issues = _check_registry(strict=strict_registry)
    skills, skill_issues = _check_skills()
    top_issues = [*tool_issues, *reg_issues, *skill_issues]

    projects = []
    try:
        targets = _collect_targets(args)
    except (OSError, ValueError) as exc:
        top_issues.append(str(exc))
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
    return report, (0 if ok else 1)
