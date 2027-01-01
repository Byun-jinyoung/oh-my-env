"""Put the shared Claude rules where agy and Codex read global rules.

usage: cua_rule.py RULE_MD GEMINI_MD CODEX_TOML [RULE_MD ...]

Every RULE_MD goes into one block. Its markers keep the computer-use name so a
block written by an earlier sync is replaced, not duplicated.

Claude gets RULE_MD through ~/.claude/rules and OMO through its AGENTS.md; the
other two have no rules dir. ~/.gemini/AGENTS.md and ~/.codex/AGENTS.md are OMS
symlinks, and ~/.codex/AGENTS.override.md would shadow OMS's rules, so:
- agy: a marked block in GEMINI.md. `rtk init --gemini` rewrites that file
  whole, so sync applies the block again after RTK.
- Codex: the top-level `developer_instructions` key, which OMS leaves to the
  user. Ours only while its value is exactly one BEGIN/END-wrapped block;
  any other value is the user's and is reported, never replaced.
A file is touched only when its CLI dir exists, never through a symlink, and
only when the content changes. Exit 1 on any fail; that file is left as is.
Without tomllib/tomli the Codex file is not edited and only a warn is printed.
"""
import os
import re
import sys

from cua_driver_mcp import _toml, write_atomic

BEGIN = "<!-- oh-my-env:cua-computer-use begin -->"
END = "<!-- oh-my-env:cua-computer-use end -->"
KEY = "developer_instructions"
OURS = re.compile(r"\Adeveloper_instructions = '''\n(.*?)'''\n", re.S)


def _read(path):
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def _commit(label, path, old, new):
    if new == old:
        return "ok", "%s: up to date" % label
    write_atomic(path, new)
    return "changed", "%s: rule written" % label


def gemini(rule, path):
    if not os.path.isdir(os.path.dirname(path)):
        return "skip", "agy: no config dir"
    if os.path.islink(path):
        return "skip", "agy: GEMINI.md is a symlink, left as is"
    old = _read(path)
    block = BEGIN + "\n" + rule + END + "\n"
    found = (old.count(BEGIN), old.count(END))
    if found == (0, 0):
        sep = "" if not old else ("\n" if old.endswith("\n") else "\n\n")
        return _commit("agy", path, old, old + sep + block)
    i, e = old.find(BEGIN), old.find(END)
    j = e + len(END)
    if found != (1, 1) or e < i + len(BEGIN) or not (_own_line(old, i, i + len(BEGIN)) and _own_line(old, e, j)):
        return "fail", "agy: malformed rule markers in GEMINI.md, left as is"
    if old[j:j + 1] == "\n":
        j += 1
    return _commit("agy", path, old, old[:i] + block + old[j:])


def _own_line(text, a, b):
    return (a == 0 or text[a - 1] == "\n") and text[b:b + 1] in ("\n", "")


def _managed(value):
    return (isinstance(value, str) and value.startswith(BEGIN + "\n") and value.endswith(END + "\n")
            and value.count(BEGIN) == 1 and value.count(END) == 1)


def codex(rule, path):
    if not os.path.isdir(os.path.dirname(path)):
        return "skip", "codex: no config dir"
    if os.path.islink(path):
        return "fail", "codex: config is a symlink, left as is"
    lib = _toml()
    if lib is None:  # guidance only: a missing parser is a warning, never a blind edit
        return "warn", "codex: tomllib/tomli unavailable; rule not added"
    old = _read(path)
    try:
        doc = lib.loads(old)
    except lib.TOMLDecodeError as e:
        return "fail", "codex: unparseable, left as is (%s)" % e
    cur, val = doc.get(KEY), BEGIN + "\n" + rule + END + "\n"
    if cur == val:
        return "ok", "codex: up to date"
    stmt = "%s = '''\n%s'''\n" % (KEY, val)
    if cur is None:
        new = stmt + old  # a key before every table header is top-level
    else:
        m = OURS.match(old)
        if not (m and m.group(1) == cur and _managed(cur)):
            return "fail", "codex: %s is user-owned, left as is" % KEY
        new = stmt + old[m.end():]
    want = dict(doc)
    want[KEY] = val
    try:
        ok = lib.loads(new) == want
    except lib.TOMLDecodeError:
        ok = False
    if not ok:
        return "fail", "codex: edit did not verify, left as is"
    return _commit("codex", path, old, new)


def main(argv):
    rule_md, gemini_md, codex_toml = argv[1:4]
    texts = []
    for path in [rule_md] + argv[4:]:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        texts.append(text if text.endswith("\n") else text + "\n")
    rule = "\n".join(texts)
    if "'''" in rule:
        raise SystemExit("rule text must not contain ''' (TOML literal string)")
    results = [gemini(rule, gemini_md), codex(rule, codex_toml)]
    for state, msg in results:
        print("%s %s" % (state, msg))
    return 1 if any(s == "fail" for s, _ in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
