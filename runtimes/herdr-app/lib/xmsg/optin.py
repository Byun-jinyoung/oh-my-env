"""Opt-in lease of one remote mailbox: $HOME/.local/state/herdr-xmsg/optin/<project>.<box>.json.

Kept outside the mailbox so synced data cannot write it. It is not a barrier against a
process running as the same user.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid

from mailbox_io import identifier, lock_exclusive

MAX_LEASE_BYTES = 4096
MAX_TTL_DAYS = 30
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
KEYS = frozenset(("v", "project", "box", "room", "member", "repo", "allowed_kinds",
                  "push_allowed", "issued_at", "expires_at", "revoked"))


def _name(project, box_id):
    if not re.fullmatch("xmsg-[a-f0-9]{32}", box_id):
        raise ValueError("invalid mailbox")
    return f"{identifier(project)}.{box_id}.json"


def _repo(value):
    if (not isinstance(value, str) or len(value) > 128 or ".." in value
            or not re.fullmatch("[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", value)):
        raise ValueError("invalid repo")
    return value.lower()  # relay repo names are lowercase


def _kinds(values):
    if (not isinstance(values, list) or not 1 <= len(values) <= 16
            or len({identifier(value) for value in values}) != len(values)):
        raise ValueError("invalid kinds")
    return values


def _member(project, binding):
    """(room, member) of a mailbox binding that belongs to this project."""
    if isinstance(binding, dict) and binding.get("project") == project:
        room, member = binding.get("room"), binding.get("sender")
        if isinstance(room, str) and room and isinstance(member, str) and member:
            return room, member
    raise ValueError("mailbox is not bound to this project")


def _stamp(moment):
    return (moment or datetime.now(timezone.utc)).strftime(TIME_FORMAT)


def _moment(value):
    moment = datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc)
    if _stamp(moment) != value:
        raise ValueError("invalid time")
    return moment


def _unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate key")
    return record


@contextmanager
def _optin_dir(write):
    """Pin every component. .local/state are shared: checked, never chmodded. Writers create and lock."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    home = Path.home().parts[1:]
    fd = os.open("/", flags)
    try:
        for index, part in enumerate((*home, ".local", "state", "herdr-xmsg", "optin")):
            depth = index - len(home)
            if write and depth >= 0:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if depth >= 0:
                info = os.fstat(fd)
                loose = info.st_mode & 0o022 if depth < 2 else stat.S_IMODE(info.st_mode) != 0o700
                if info.st_uid != os.getuid() or loose:
                    raise ValueError("unsafe state directory")
        if write:
            lock_exclusive(fd, time.monotonic() + 3)
        yield fd
    finally:
        os.close(fd)


def _write(dfd, name, record):
    payload = json.dumps(record).encode()
    if len(payload) > MAX_LEASE_BYTES:
        raise ValueError("lease too large")
    tmp = ".optin-" + uuid.uuid4().hex
    handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
    try:
        with os.fdopen(handle, "wb") as target:
            os.fchmod(target.fileno(), 0o600)
            target.write(payload)
            target.flush()
            os.fsync(target.fileno())
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        os.fsync(dfd)
    finally:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except FileNotFoundError:
            pass


def _read(dfd, name):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    with os.fdopen(handle, "rb") as source:
        info = os.fstat(handle)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("unsafe lease file")
        data = source.read(MAX_LEASE_BYTES + 1)
    if len(data) > MAX_LEASE_BYTES:
        raise ValueError("lease too large")
    return data


def grant(project, box_id, binding, repo, kinds, ttl_days=14, now=None):
    """Write a fresh lease, replacing any earlier or revoked one. `now` is aware UTC."""
    name = _name(project, box_id)
    room, member = _member(project, binding)
    if type(ttl_days) is not int or not 1 <= ttl_days <= MAX_TTL_DAYS:
        raise ValueError("invalid ttl")
    issued = now or datetime.now(timezone.utc)
    record = {"v": 1, "project": project, "box": box_id, "room": room, "member": member,
              "repo": _repo(repo), "allowed_kinds": _kinds(kinds), "push_allowed": False,
              "issued_at": _stamp(issued), "expires_at": _stamp(issued + timedelta(days=ttl_days)),
              "revoked": False}
    with _optin_dir(write=True) as dfd:
        _write(dfd, name, record)
    return 0, {"ok": True, **record}


def status(project, box_id, binding, repo, kind, now=None):
    """(0, lease) only if it covers this repo and kind for the current binding; else (1, reason)."""
    def deny(reason):
        return 1, {"ok": False, "reason": reason}

    try:
        name = _name(project, box_id)
        repo = _repo(repo)
        identifier(kind)
    except ValueError:
        return deny("invalid_request")
    try:
        with _optin_dir(write=False) as dfd:
            data = _read(dfd, name)
    except FileNotFoundError:
        return deny("missing")
    except (OSError, ValueError):
        return deny("unsafe")
    try:
        record = json.loads(data, object_pairs_hook=_unique)
        if record.get("revoked") is True:
            return deny("revoked")
        if (set(record) != KEYS or type(record["v"]) is not int or record["v"] != 1
                or record["revoked"] is not False or record["push_allowed"] is not False):
            raise ValueError("invalid lease")
        issued, expires = _moment(record["issued_at"]), _moment(record["expires_at"])
        if not timedelta(0) < expires - issued <= timedelta(days=MAX_TTL_DAYS):
            raise ValueError("invalid lifetime")
        kinds = _kinds(record["allowed_kinds"])
    except (ValueError, TypeError, AttributeError, RecursionError):
        return deny("invalid_lease")
    try:
        room, member = _member(project, binding)
    except ValueError:
        return deny("binding_mismatch")
    if [record[key] for key in ("project", "box", "room", "member")] != [project, box_id, room, member]:
        return deny("binding_mismatch")
    now = now or datetime.now(timezone.utc)
    if now < issued:
        return deny("not_yet_valid")
    if now >= expires:
        return deny("expired")
    if record["repo"] != repo:
        return deny("repo_mismatch")
    if kind not in kinds:
        return deny("kind_not_allowed")
    return 0, {"ok": True, **record}


def revoke(project, box_id=None, now=None):
    """Mark one box, or every box of the project, revoked. Old files are never read."""
    identifier(project)
    if box_id is not None:
        _name(project, box_id)
    with _optin_dir(write=True) as dfd:
        if box_id is None:
            pattern = re.escape(project) + r"\.(xmsg-[a-f0-9]{32})\.json"
            found = (re.fullmatch(pattern, name) for name in os.listdir(dfd))
            boxes = sorted(match[1] for match in found if match)
        else:
            boxes = [box_id]
        for box in boxes:
            _write(dfd, _name(project, box), {"v": 1, "project": project, "box": box,
                                              "revoked": True, "revoked_at": _stamp(now)})
    return 0, {"ok": True, "project": project, "revoked": boxes}
