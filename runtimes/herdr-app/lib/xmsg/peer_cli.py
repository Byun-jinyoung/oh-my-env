#!/usr/bin/env python3
"""Local peer commands on a remote machine with a provisioned mailbox."""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
if "__file__" in globals():  # gate.py also embeds this script in python -c.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from mailbox_io import exchange, mailbox, message_key


def queue(box, args):
    binding = box["binding"]
    if binding["project"] != args.project:
        raise ValueError("project mismatch")
    if args.command == "inbox":
        return {}
    if args.command == "ack":
        if args.message not in box["inbox"]:
            raise ValueError("unknown message")
        event = dict(binding, kind="ack", id=args.message)
        key = "ack." + args.message
    else:
        if not args.text.strip() or len(args.text.encode()) > 3400:
            raise ValueError("invalid text")
        kind = "handoff" if args.command == "handoff" else "note"
        key = message_key(args.message_id)
        event = dict(binding, kind=kind, to="hub", text=args.text)
    return {"outbox": {key: event}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--box", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inbox")
    commands.add_parser("ack").add_argument("message")
    for action in ("reply", "handoff"):
        post = commands.add_parser(action)
        post.add_argument("--message-id", required=True)
        post.add_argument("--text", required=True)
    args = parser.parse_args()
    with mailbox(args.project, args.box, create=False) as folder:
        box = exchange(folder, lambda current: queue(current, args), peer=True)
    if args.command == "inbox":
        print(json.dumps(sorted(box["inbox"].values(), key=lambda m: m["seq"])))
    else:
        print(json.dumps({"queued": args.command}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError) as error:
        sys.exit(str(error))
