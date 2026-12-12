"""Wire, retract or check the shared cua-driver stdio MCP entry.

usage: cua_driver_mcp.py wire|retract|check LAUNCHER GEMINI_JSON CLAUDE_JSON CODEX_TOML CLAUDE_DIR

One entry named `cua-driver` in the three CLI configs (agy, Claude Code, Codex).
The entry is ours only while its command's basename is `cua-driver`; anything
else under that name is foreign and is reported, never rewritten or removed.
A file is touched only when its CLI's directory exists, and ~/.claude.json is
never created (Claude owns that file). Writes are atomic, happen only when the
content changes (a second run is byte-identical) and never go through a
symlink. Codex TOML needs tomllib (3.11+) or tomli; without one it is not
edited. Exit 1 when a file was malformed, linked, unparseable here, or held
a foreign or unsupported entry; nothing is written to that file.
"""
import copy
import json
import os
import re
import sys
import tempfile

NAME = "cua-driver"
ARGS = ["mcp"]
TABLE = ["mcp_servers", NAME]


def ours(cmd):
    return isinstance(cmd, str) and os.path.basename(cmd) == NAME


def write_atomic(path, text):
    mode = (os.stat(path).st_mode & 0o777) if os.path.exists(path) else 0o644
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="." + os.path.basename(path) + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def commit(label, path, text, msg):
    # Replacing a link would orphan its target; the user owns that layout.
    if os.path.islink(path):
        return "fail", "%s: config is a symlink, left as is" % label
    write_atomic(path, text)
    return "changed", msg


def do_json(mode, launcher, label, path, cli_dir, create):
    if not os.path.isdir(cli_dir):
        return "skip", "%s: no config dir" % label
    data = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            return "fail", "%s: unparseable, left as is (%s)" % (label, e)
        if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
            return "fail", "%s: unexpected shape, left as is" % label
    elif not create:
        if mode == "check" and launcher:
            return "miss", "%s: config file absent" % label
        return "skip", "%s: file absent (owned by the CLI)" % label
    servers = data.get("mcpServers") or {}
    entry = servers.get(NAME)
    if entry is not None and not (isinstance(entry, dict) and ours(entry.get("command"))):
        return "fail", "%s: foreign %s entry, left as is" % (label, NAME)
    if mode == "check":
        if launcher:
            ok = isinstance(entry, dict) and entry.get("command") == launcher and entry.get("args") == ARGS
            return ("ok", "%s wired" % label) if ok else ("miss", "%s not wired to %s" % (label, launcher))
        return ("stale", "%s still has %s" % (label, NAME)) if entry else ("ok", "%s clean" % label)
    data = dict(data)
    servers = dict(servers)
    if mode == "wire":
        new = dict(entry or {})
        new["command"], new["args"] = launcher, ARGS
        if new == entry:
            return "ok", "%s unchanged" % label
        servers[NAME] = new
        data["mcpServers"] = servers
        msg = "%s wired" % label
    else:
        if entry is None:
            return "ok", "%s clean" % label
        del servers[NAME]
        if servers:
            data["mcpServers"] = servers
        else:
            data.pop("mcpServers", None)
        msg = "%s retracted" % label
    return commit(label, path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", msg)


# --- TOML -------------------------------------------------------------------
# Parsing and validation are tomllib's (3.11+) or tomli's; without either the
# Codex file is refused, never edited blind. The line locator below only finds
# where to splice so unrelated bytes (CRLF, comments, vendor tables) survive;
# every edit is then re-parsed and must equal the intended document exactly,
# so a mislocated splice fails closed instead of being written.

def _toml():
    try:
        import tomllib as lib
    except ImportError:
        try:
            import tomli as lib
        except ImportError:
            return None
    return lib


HEADER = re.compile(r"^[ \t]*\[(?!\[)(.*)\][ \t]*(#.*)?$")
KEYLINE = re.compile(r"^[ \t]*(command|args|enabled)[ \t]*=")


def _lines(text):
    return text.splitlines(True)


def _header_path(lib, inner):
    """Decoded key path of a `[inner]` header (any quoting/escapes), or None."""
    try:
        node = lib.loads(inner + " = 0")
    except ValueError:
        return None
    path = []
    while isinstance(node, dict) and len(node) == 1:
        (k, node), = node.items()
        path.append(k)
    return path if node == 0 else None


def _statement_end(lib, lines, k):
    """Index after the (possibly multi-line) key/value statement starting at lines[k]."""
    for n in range(k + 1, len(lines) + 1):
        try:
            lib.loads("".join(lines[k:n]))
            return n
        except ValueError:
            continue
    return None


def _norm(doc):
    doc = dict(doc)
    if doc.get("mcp_servers") == {}:
        del doc["mcp_servers"]
    return doc


def do_toml(mode, launcher, label, path):
    if not os.path.isdir(os.path.dirname(path)):
        return "skip", "%s: no config dir" % label
    text = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8", newline="") as fh:
            text = fh.read()
    lib = _toml()
    if lib is None:
        # Without \u/\U escapes, a cua-driver key must appear literally; its absence proves "clean".
        if mode == "retract" and NAME not in text and "\\u" not in text and "\\U" not in text:
            return "ok", "%s clean (no TOML parser; no candidate text)" % label
        return "fail", "%s: tomllib/tomli unavailable; left as is" % label
    try:
        doc = lib.loads(text)
    except ValueError as e:
        return "fail", "%s: unparseable TOML, left as is (%s)" % (label, e)
    servers = doc.get("mcp_servers")
    if servers is not None and not isinstance(servers, dict):
        return "fail", "%s: unexpected mcp_servers shape, left as is" % label
    entry = servers.get(NAME) if servers else None
    if entry is not None and not (isinstance(entry, dict) and ours(entry.get("command"))):
        return "fail", "%s: foreign %s entry, left as is" % (label, NAME)
    lines = _lines(text)
    heads = []
    for k, line in enumerate(lines):
        m = HEADER.match(line.rstrip("\r\n"))
        if m:
            heads.append((k, _header_path(lib, m.group(1))))
    mine = [k for k, p in heads if p == TABLE]
    if entry is not None and len(mine) != 1:
        return "fail", "%s: %s defined in a form sync does not edit, left as is" % (label, NAME)
    if mode == "check":
        if launcher:
            if entry is None or entry.get("command") != launcher or entry.get("args") != ARGS:
                return "miss", "%s not wired to %s" % (label, launcher)
            if entry.get("enabled", True) is not True:
                return "miss", "%s entry is disabled (enabled = false)" % label
            return "ok", "%s wired" % label
        return ("stale", "%s still has %s" % (label, NAME)) if entry is not None else ("ok", "%s clean" % label)
    nl = "\r\n" if "\r\n" in text else "\n"
    want = copy.deepcopy(doc)
    if mode == "wire":
        want.setdefault("mcp_servers", {}).setdefault(NAME, {}).update(command=launcher, args=ARGS)
        if entry is None:
            out = text
            if out and not out.endswith("\n"):
                out += nl
            if out.strip():
                out += nl
            out += "[mcp_servers.%s]%scommand = %s%sargs = [\"mcp\"]%s" % (NAME, nl, json.dumps(launcher), nl, nl)
        else:
            h = mine[0]
            stop = next((k for k, _ in heads if k > h), len(lines))  # top-table keys end at the next header
            new, k = list(lines), h + 1
            while k < stop:
                m = KEYLINE.match(lines[k])
                end = _statement_end(lib, lines, k) if m else None
                if m and end and m.group(1) in ("command", "args"):
                    eol = lines[end - 1][len(lines[end - 1].rstrip("\r\n")):] or nl
                    rep = "command = %s" % json.dumps(launcher) if m.group(1) == "command" else 'args = ["mcp"]'
                    if m.group(1) == "command" and "args" not in entry:
                        rep += eol + 'args = ["mcp"]'
                    new[k:end] = [rep + eol] + [""] * (end - k - 1)
                    k = end
                else:
                    k += 1
            out = "".join(new)
        msg = "%s wired" % label
    else:
        if entry is None:
            return "ok", "%s clean" % label
        del want["mcp_servers"][NAME]
        a = mine[0]
        b = next((k for k, p in heads if k > a and (p or [])[:2] != TABLE), len(lines))
        if b == len(lines) and a > 0 and not lines[a - 1].strip():
            a -= 1  # at EOF also drop the blank line wire put in front of the table
        out = "".join(lines[:a] + lines[b:])
        msg = "%s retracted" % label
    # Checked even when nothing was spliced: a key the locator cannot see must not pass as "unchanged".
    try:
        got = lib.loads(out)
    except ValueError as e:
        return "fail", "%s: edit would not parse, left as is (%s)" % (label, e)
    if _norm(got) != _norm(want):
        return "fail", "%s: edit would not reach exactly the intended %s entry, left as is" % (label, NAME)
    if out == text:
        return "ok", "%s unchanged" % label
    return commit(label, path, out, msg)


def main(argv):
    mode, launcher, gemini, claude, codex, claude_dir = argv[1:7]
    if mode not in ("wire", "retract", "check"):
        raise SystemExit("unknown mode: " + mode)
    if mode == "wire" and not os.path.isabs(launcher):
        raise SystemExit("wire needs an absolute launcher path")
    if mode == "retract":
        launcher = ""
    results = [
        do_json(mode, launcher, "antigravity", gemini, os.path.dirname(gemini), create=True),
        do_json(mode, launcher, "claude", claude, claude_dir, create=False),
        do_toml(mode, launcher, "codex", codex),
    ]
    for state, msg in results:
        print("%s %s" % (state, msg))
    bad = {"fail"} | ({"miss", "stale"} if mode == "check" else set())
    return 1 if any(s in bad for s, _ in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
