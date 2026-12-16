"""One project/participant mailbox. Also runs standalone on the remote via hc."""
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
from contextlib import contextmanager
import uuid

HANDOFF_FIELDS = ("task", "ref", "next", "needs")
MAX_MAILBOX_BYTES = 512 * 1024


def identifier(value):
    if not re.fullmatch("[a-z][a-z0-9_-]{0,47}", value):
        raise ValueError("invalid identifier")
    return value


def message_key(value):
    if re.fullmatch("[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", value):
        return value.lower()
    return identifier(value)


def format_handoff_text(text=None, *, task=None, ref=None, next_step=None, needs=None):
    """Render structured handoff headers + optional body, or preserve plain text (<=3400 B)."""
    headers = []
    for key, val in (("task", task), ("ref", ref), ("next", next_step), ("needs", needs)):
        if val is not None:
            cleaned = str(val).replace("\r", " ").replace("\n", " ").strip()
            if cleaned:
                headers.append(f"{key}: {cleaned}")
    if not headers:
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > 3400:
            raise ValueError("invalid body")
        return text
    body = text.strip() if isinstance(text, str) else ""
    result = "\n".join(headers) + (f"\n---\n{body}" if body else "")
    if len(result.encode("utf-8")) > 3400:
        raise ValueError("invalid body")
    return result


def private(path, *, create=True):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("expected a private, owned directory")


def read(path, default):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return default
    with os.fdopen(fd) as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("unsafe mailbox file")
        return json.load(stream)


def save(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        try:
            os.fchmod(tmp.fileno(), 0o600)
            json.dump(value, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
            directory = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _open_project_cache(project, *, create=True):
    """Pin each path component down to $HOME/.cache/herdr-xmsg/projects/<project>."""
    if not re.fullmatch("[a-z][a-z0-9_-]{0,47}", project):
        raise ValueError("invalid mailbox")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        home = Path.home()
        for part in home.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        for part in (".cache", "herdr-xmsg", "projects", project):
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or (part != ".cache" and stat.S_IMODE(info.st_mode) != 0o700):
                raise ValueError("unsafe directory")
        return fd
    except Exception:
        os.close(fd)
        raise


def discover_box(project):
    """Auto-resolve the sole mailbox under $HOME/.cache/herdr-xmsg/projects/<project>; fail closed on 0 or >1."""
    try:
        pfd = _open_project_cache(project, create=False)
    except FileNotFoundError:
        raise ValueError("no mailbox found for project") from None
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        boxes = []
        for name in sorted(os.listdir(pfd)):
            if not re.fullmatch("xmsg-[a-f0-9]{32}", name):
                continue
            try:
                cfd = os.open(name, flags, dir_fd=pfd)
            except OSError:
                continue
            try:
                info = os.fstat(cfd)
                if info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700:
                    boxes.append(name)
            finally:
                os.close(cfd)
        if not boxes:
            raise ValueError("no mailbox found for project")
        if len(boxes) > 1:
            raise ValueError("multiple mailboxes found; specify --box")
        return boxes[0]
    finally:
        os.close(pfd)


@contextmanager
def mailbox(project, key, create=True):
    """Pin each path component and keep the final fd open through the transaction."""
    if not re.fullmatch("xmsg-[a-f0-9]{32}", key):
        raise ValueError("invalid mailbox")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = _open_project_cache(project, create=create)
    try:
        if create:
            try:
                os.mkdir(key, 0o700, dir_fd=fd)
                os.fsync(fd)
            except FileExistsError:
                pass
        child = os.open(key, flags, dir_fd=fd)
        os.close(fd)
        fd = child
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("unsafe directory")
        yield fd
    finally:
        os.close(fd)


def lock_exclusive(fd, deadline):
    while time.monotonic() < deadline:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            time.sleep(0.05)
    raise TimeoutError("lock deadline exceeded")


def exchange(folder, request, *, peer=False, deadline=None):
    if deadline is None:
        # Leave time to report contention before hc exec's four-second timeout.
        deadline = time.monotonic() + 3
    if isinstance(folder, int):
        fd = os.dup(folder)
    else:
        private(folder)
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        lock_exclusive(fd, deadline)
        try:
            stream = os.open("mail.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            box = {"inbox": {}, "outbox": {}}
        else:
            with os.fdopen(stream) as source:
                info = os.fstat(stream)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.getuid() or info.st_mode & 0o077):
                    raise ValueError("unsafe mailbox")
                box = json.load(source)
        if peer:
            request = request(box)
        binding = request.get("binding")
        if binding and box.setdefault("binding", binding) != binding:
            raise ValueError("mailbox binding changed")
        if "meta" in request:
            meta = request["meta"]
            if not isinstance(meta, dict):
                raise ValueError("invalid meta")
            box["meta"] = meta
        if "keep" in request:
            keep = set(request["keep"])
            box["inbox"] = {k: v for k, v in box["inbox"].items() if k in keep}
        for key, consumed in request.get("received", {}).items():
            if box["outbox"].get(key) != consumed:
                raise ValueError("outbox changed before receipt")
            del box["outbox"][key]
        for field in ("inbox", "outbox"):
            for key, value in request.get(field, {}).items():
                if box[field].setdefault(key, value) != value:
                    raise ValueError("conflicting envelope")
        if request:
            payload = json.dumps(box)
            size = len(payload.encode("utf-8"))
            if size > MAX_MAILBOX_BYTES:
                raise ValueError(f"mailbox exceeds {MAX_MAILBOX_BYTES} byte limit ({size} B)")
            tmp = ".mail-" + uuid.uuid4().hex
            handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                with os.fdopen(handle, "w") as target:
                    target.write(payload)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(tmp, "mail.json", src_dir_fd=fd, dst_dir_fd=fd)
                os.fsync(fd)
            finally:
                try:
                    os.unlink(tmp, dir_fd=fd)
                except FileNotFoundError:
                    pass
        if request.get("summary"):
            return {"inbox": list(box["inbox"]), "outbox": dict(list(box["outbox"].items())[:64])}
        return box
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


if __name__ == "__main__":
    with mailbox(sys.argv[1], sys.argv[2]) as directory:
        print(json.dumps(exchange(directory, json.load(sys.stdin))))
