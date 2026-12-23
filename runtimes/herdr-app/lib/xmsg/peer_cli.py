#!/usr/bin/env python3
"""Local peer commands on a remote machine with a provisioned mailbox."""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
if "__file__" in globals():  # gate.py also embeds this script in python -c.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from mailbox_io import discover_box, exchange, format_handoff_text, identifier, mailbox, message_key


def queue(box, args):
    binding = box["binding"]
    if binding["project"] != args.project:
        raise ValueError("project mismatch")
    if args.command in ("inbox", "bootstrap"):
        return {}
    if args.command == "ack":
        if args.message not in box["inbox"]:
            raise ValueError("unknown message")
        event = dict(binding, kind="ack", id=args.message)
        key = "ack." + args.message
    else:
        dest = identifier(args.to)
        if dest == binding["sender"]:
            raise ValueError("invalid destination")
        if args.command == "handoff":
            text = format_handoff_text(
                args.text,
                task=args.task,
                ref=args.ref,
                next_step=args.next,
                needs=args.needs,
            )
            kind = "handoff"
        else:
            if not isinstance(args.text, str) or not args.text.strip() or len(args.text.encode("utf-8")) > 3400:
                raise ValueError("invalid text")
            text = args.text
            kind = "note"
        key = message_key(args.message_id)
        event = dict(binding, kind=kind, to=dest, text=text)
    return {"outbox": {key: event}}


def _add_target_flags(subparser):
    subparser.add_argument("--project", default=argparse.SUPPRESS)
    subparser.add_argument("--box", default=argparse.SUPPRESS)


def opt_in(args):
    import optin  # lazy: gate.py embeds this file where optin.py is absent

    if args.revoke:
        return optin.revoke(args.project, args.box)
    try:
        box_id = args.box if args.box is not None else discover_box(args.project)  # "" is refused
        with mailbox(args.project, box_id, create=False) as folder:
            binding = exchange(folder, {}).get("binding")
        if not isinstance(binding, dict):
            raise ValueError("mailbox is not bound")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        if not args.status:
            raise
        return 1, {"ok": False, "reason": "mailbox_unavailable"}
    if args.status:
        return optin.status(args.project, box_id, binding, args.repo, args.kind)
    ttl = {} if args.ttl_days is None else {"ttl_days": args.ttl_days}
    return optin.grant(args.project, box_id, binding, args.repo, args.kinds.split(","), **ttl)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=None)
    parser.add_argument("--box", default=None)
    commands = parser.add_subparsers(dest="command", required=True)

    for verb in ("bootstrap", "inbox"):
        sub = commands.add_parser(verb)
        _add_target_flags(sub)

    ack_cmd = commands.add_parser("ack")
    _add_target_flags(ack_cmd)
    ack_cmd.add_argument("message")

    for action in ("send", "reply"):
        post = commands.add_parser(action)
        _add_target_flags(post)
        post.add_argument("--to", default="hub")
        post.add_argument("--message-id", required=True)
        post.add_argument("--text", required=True)

    handoff = commands.add_parser("handoff")
    _add_target_flags(handoff)
    handoff.add_argument("--to", default="hub")
    handoff.add_argument("--message-id", required=True)
    handoff.add_argument("--text", default=None)
    handoff.add_argument("--task", default=None)
    handoff.add_argument("--ref", default=None)
    handoff.add_argument("--next", default=None)
    handoff.add_argument("--needs", default=None)

    optin_cmd = commands.add_parser("opt-in")
    _add_target_flags(optin_cmd)
    mode = optin_cmd.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true")
    mode.add_argument("--revoke", action="store_true")
    optin_cmd.add_argument("--repo")
    optin_cmd.add_argument("--kinds")
    optin_cmd.add_argument("--kind")
    optin_cmd.add_argument("--ttl-days", type=int)

    args = parser.parse_args()
    if not args.project:
        parser.error("--project is required")
    args.project = identifier(args.project)
    if args.command == "opt-in":
        given = {name for name in ("repo", "kinds", "kind", "ttl_days") if getattr(args, name) is not None}
        if args.revoke:
            valid = not given
        elif args.status:
            valid = given == {"repo", "kind"}
        else:
            valid = {"repo", "kinds"} <= given <= {"repo", "kinds", "ttl_days"}
        if not valid:
            parser.error("opt-in takes --repo --kinds [--ttl-days], --status --repo --kind, or --revoke")
        code, result = opt_in(args)
        print(json.dumps(result))
        sys.exit(code)
    box_id = args.box if args.box else discover_box(args.project)

    with mailbox(args.project, box_id, create=False) as folder:
        box = exchange(folder, lambda current: queue(current, args), peer=True)

    inbox = sorted(box["inbox"].values(), key=lambda m: m["seq"])
    if args.command == "bootstrap":
        binding = box["binding"]
        meta = box.get("meta") if isinstance(box.get("meta"), dict) else {}
        roster = meta.get("roster") if isinstance(meta.get("roster"), list) else [binding["sender"]]
        print(json.dumps({
            "project": binding["project"],
            "box": box_id,
            "room": binding["room"],
            "self": binding["sender"],
            "roster": roster,
            "inbox": inbox,
            "outbox_pending": len(box["outbox"]),
        }))
    elif args.command == "inbox":
        print(json.dumps(inbox))
    else:
        print(json.dumps({"queued": args.command}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError) as error:
        sys.exit(str(error))
