"""Put oh-my-env's managed global rules where agy and Codex read global rules.

usage: cua_rule.py RULE_MD GEMINI_MD CODEX_TOML [MORE_RULE_MD ...]

Claude gets each RULE_MD through ~/.claude/rules and OMO through its AGENTS.md;
the other two have no rules dir. ~/.gemini/AGENTS.md and ~/.codex/AGENTS.md are
OMS symlinks, and ~/.codex/AGENTS.override.md would shadow OMS's rules, so:
- agy: one marked block per rule in GEMINI.md. `rtk init --gemini` rewrites that
  file whole, so sync applies the blocks again after RTK.
- Codex: the top-level `developer_instructions` key, which OMS leaves to the
  user, holding our blocks back to back. Ours only while its value is nothing
  but `oh-my-env:` blocks; any other value is the user's and is reported, never
  replaced.
Each rule's markers carry its file name, so adding or dropping a rule leaves the
other rules' bytes untouched. The first three arguments keep their original
order, so a caller that syncs one rule needs no change.
A file is touched only when its CLI dir exists, never through a symlink, and
only when the content changes. Exit 1 on any fail; that file is left as is.
Without tomllib/tomli the Codex file is not edited and only a warn is printed.
"""
import os
import re
import sys

from cua_driver_mcp import _toml, write_atomic

KEY = "developer_instructions"
OURS = re.compile(r"\Adeveloper_instructions = '''\n(.*?)'''\n", re.S)
# Any block this script has ever written, so retiring a rule stays our edit to make.
BLOCK = re.compile(r"<!-- oh-my-env:([a-z0-9._-]+) begin -->\n.*?<!-- oh-my-env:([a-z0-9._-]+) end -->\n",
                   re.S)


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


def read_rule(path):
    """One (begin, end, body) block, its markers named after the rule file."""
    slug = os.path.basename(path)
    slug = slug[:-3] if slug.endswith(".md") else slug
    if not re.fullmatch(r"[a-z0-9._-]+", slug):
        raise SystemExit("rule file name is not a usable marker slug: %s" % slug)
    with open(path, encoding="utf-8") as fh:
        body = fh.read()
    if not body.endswith("\n"):
        body += "\n"
    if "'''" in body:
        raise SystemExit("rule text must not contain ''' (TOML literal string)")
    return ("<!-- oh-my-env:%s begin -->" % slug, "<!-- oh-my-env:%s end -->" % slug, body)


def _text(block):
    begin, end, body = block
    return begin + "\n" + body + end + "\n"


def _apply(old, block):
    """Replace this rule's own block in a markdown file, or append it. None if malformed."""
    begin, end, _ = block
    found = (old.count(begin), old.count(end))
    if found == (0, 0):
        sep = "" if not old else ("\n" if old.endswith("\n") else "\n\n")
        return old + sep + _text(block)
    i, e = old.find(begin), old.find(end)
    j = e + len(end)
    if found != (1, 1) or e < i + len(begin) or not (_own_line(old, i, i + len(begin)) and _own_line(old, e, j)):
        return None
    if old[j:j + 1] == "\n":
        j += 1
    return old[:i] + _text(block) + old[j:]


def gemini(blocks, path):
    if not os.path.isdir(os.path.dirname(path)):
        return "skip", "agy: no config dir"
    if os.path.islink(path):
        return "skip", "agy: GEMINI.md is a symlink, left as is"
    old = new = _read(path)
    for block in blocks:
        applied = _apply(new, block)
        if applied is None:
            return "fail", "agy: malformed rule markers in GEMINI.md, left as is"
        new = applied
    return _commit("agy", path, old, new)


def _own_line(text, a, b):
    return (a == 0 or text[a - 1] == "\n") and text[b:b + 1] in ("\n", "")


def _managed(value):
    """True when the value holds nothing but blocks this script writes."""
    if not isinstance(value, str) or not value:
        return False
    rest = value
    while rest:
        m = BLOCK.match(rest)
        if not m or m.group(1) != m.group(2):
            return False
        rest = rest[m.end():]
    return True


def codex(blocks, path):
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
    cur, val = doc.get(KEY), "".join(_text(block) for block in blocks)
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
    blocks = [read_rule(path) for path in [rule_md] + list(argv[4:])]
    slugs = [block[0] for block in blocks]
    if len(set(slugs)) != len(slugs):
        raise SystemExit("two rule files share one marker slug")
    results = [gemini(blocks, gemini_md), codex(blocks, codex_toml)]
    for state, msg in results:
        print("%s %s" % (state, msg))
    return 1 if any(s == "fail" for s, _ in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
