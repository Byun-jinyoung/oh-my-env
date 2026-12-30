"""Wake rules shared by `herdr-xmsg` and `relay_bridge`: what `hc get` must show before a pointer is typed,
and what a `hc send` result means. Standard library only: the hub is deployed without relay_bridge."""
import json
import os
import subprocess

PROBE_GAP_S = 2.0
RETRY_LADDER_S = (0, 300, 900)  # wait before the 1st, 2nd and 3rd try that typed nothing
SEND_TIMEOUT_S = 70  # `hc send` waits up to 60 s for a person's unfinished draft
NOTHING_TYPED = {3: "gone", 7: "gone", 9: "blocked", 10: "busy", 11: "gone"}  # exit codes of `hc --skill`
ALLOWED_PROVIDERS = frozenset(("claude", "codex", "agy"))


def read_probe(raw):
    """(status, turn) of a live terminal from `hc get --json`, else None. status is a dict there, a string in `hc ls`."""
    if not isinstance(raw, dict) or raw.get("state") != "live":
        return None
    status, turn = raw.get("status"), raw.get("turn")
    if isinstance(status, dict):
        status = status.get("state")
    if not isinstance(status, str) or type(turn) is not int or turn < 0:
        return None
    return status, turn


def foreground_allowed(raw):
    """True only if the program in front, per `hc get --json`, is an agent or `herdr-usage launch ... -- <agent>`.

    Behind anything else (a multiplexer, a board, a remote shell) typed text reaches a pane nobody checked."""
    front = raw.get("foreground") if isinstance(raw, dict) else None
    if not isinstance(front, dict):
        return False
    name, argv = front.get("name"), front.get("argv")
    if not isinstance(name, str) or not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        return False
    if name in ALLOWED_PROVIDERS:
        return True
    if name != "node" or len(argv) < 4 or os.path.basename(argv[1]) != "herdr-usage" or argv[2] != "launch" \
            or "--" not in argv[3:]:
        return False
    command = argv[argv.index("--", 3) + 1:]
    return bool(command) and os.path.basename(command[0]) in ALLOWED_PROVIDERS


def evaluate_probe(first, second):
    """("ok", "idle"|"done", turn), ("defer", "working", turn) or ("blocked", "blocked_or_gone"|"mux_target", None)."""
    before, after = read_probe(first), read_probe(second)
    if before is None or after is None or not {before[0], after[0]} <= {"idle", "done", "working"}:
        return "blocked", "blocked_or_gone", None
    if not (foreground_allowed(first) and foreground_allowed(second)):
        return "blocked", "mux_target", None
    if before != after or after[0] == "working":  # anything that moved between the two looks counts as busy
        return "defer", "working", after[1]
    return "ok", after[0], after[1]


def _started(output):
    try:
        got = json.loads(output)
    except (TypeError, ValueError, RecursionError):  # deeply nested output: still no proof of a started turn
        return False
    return isinstance(got, dict) and got.get("started") is True and type(got.get("turn")) is int and got["turn"] >= 0


def send_pointer(address, text, status, run):
    """Type the pointer at a resting terminal: ("sent"|"not_sent"|"unknown"|"misrouted", reason).

    run(argv) returns the command's output and raises on failure. `misrouted` means hc succeeded but reported no
    started turn: the text may sit in the wrong place, so the caller never tries again.

    Never --force. A `done` terminal takes no `--if`, so it gets a plain send, which still refuses a blocked one."""
    condition = ["--if", "idle"] if status == "idle" else []
    try:
        output = run(["hc", "send", "--json", *condition, address, text])
    except subprocess.CalledProcessError as error:
        reason = NOTHING_TYPED.get(error.returncode)
        return ("not_sent", reason) if reason else ("unknown", "send_failed")
    except (FileNotFoundError, PermissionError):  # hc never started
        return "not_sent", "gone"
    except (TimeoutError, OSError, subprocess.SubprocessError):
        return "unknown", "timeout"
    return ("sent", "") if _started(output) else ("misrouted", "misrouted")
