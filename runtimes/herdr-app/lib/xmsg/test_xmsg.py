"""Run with python3 -B -m unittest -v test_xmsg in this directory."""
import json
import fcntl
from concurrent.futures import ThreadPoolExecutor
import shutil
import time
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import runpy

from mailbox_io import exchange, mailbox

CLI = Path(__file__).with_name("herdr-xmsg")


class ProjectTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"])
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.project = "alpha"

    def cli(self, *args, error=None):
        result = subprocess.run([CLI, "--root", self.root, "--project", self.project, *args],
                                text=True, capture_output=True, timeout=25)
        if error is not None:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_installed_commands_and_default_root(self):
        home = self.root.resolve()
        root = home / ".local/state/herdr-xmsg"
        env = dict(os.environ, HOME=str(home))
        hub, peer = home / "hub", home / "peer"
        hub.symlink_to(CLI.resolve())
        peer.symlink_to(CLI.resolve().with_name("peer_cli.py"))

        def run(*args, fail=False):
            result = subprocess.run(args, cwd="/", env=env, capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode != 0, fail, result.stderr)
            return result.stderr if fail else json.loads(result.stdout)

        self.assertEqual(run(hub, "list-projects"), [])
        run(hub, "--project", "alpha", "board", fail=True)
        self.assertFalse((home / ".local").exists())
        init = (hub, "--project", "alpha", "init-project", "--expect", "peer")
        outside = home / "outside"
        outside.mkdir()
        (home / ".local").symlink_to(outside)
        run(*init, fail=True)
        self.assertFalse(list(outside.iterdir()))
        (home / ".local").unlink()
        run(*init)
        self.assertEqual(run(hub, "list-projects"), ["alpha"])
        for folder in (root.parent.parent, root.parent, root, root / "alpha"):
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        for name in ("project.json", "lock"):
            self.assertEqual((root / "alpha" / name).stat().st_mode & 0o777, 0o600)
        key = "xmsg-" + "a" * 32
        with patch.object(Path, "home", return_value=home), mailbox("alpha", key) as directory:
            exchange(directory, {"binding": {"project": "alpha"}})
        self.assertEqual(run(peer, "--project", "alpha", "--box", key, "inbox"), [])

    def test_isolation_and_replay(self):
        boxes = {}
        for name in ("alpha", "beta"):
            self.project = name
            room = self.cli("init-project", "--expect", "peer")
            route = self.cli("register", "peer", "--host", "local")
            box = self.root / name / route["box"]
            boxes[name] = box
            send = ("send", "--to", "all", "--message-id", "test", "--text")
            mid = self.cli(*send, name)["id"]
            self.assertEqual(mid, self.cli(*send, name)["id"])
            self.cli(*send, "changed", error="conflict")
            self.cli("sync")
            self.assertEqual(self.cli("sync")["peer"]["delivered"], 0)
            self.assertEqual(self.cli("status")["messages"], 1)
            self.assertEqual(exchange(box, {})["inbox"][mid]["text"], name)
            state = json.loads((box.parent / "project.json").read_text())
            self.assertEqual(state["woken"], [])
            self.assertEqual(state["room"], room)
        self.assertTrue(exchange(boxes["alpha"], {})["inbox"].keys().isdisjoint(
            exchange(boxes["beta"], {})["inbox"]))
        attack = {"room": room, "project": "alpha", "sender": "peer", "kind": "note", "to": "hub", "text": "bad"}
        exchange(boxes["alpha"], {"outbox": {"forged": attack}})
        self.project = "alpha"
        self.cli("sync", error="pending")
        self.assertEqual(self.cli("status")["messages"], 1)

    def test_join_barrier_and_late_resend(self):
        self.cli("init-project", "--expect", "peer")
        send = ("handoff", "--message-id", "task", "--text", "check", "--to")
        self.cli(*send, "all", error="join barrier")
        self.cli("register", "peer", "--host", "local")
        original = self.cli(*send, "all")["id"]
        late = self.cli("register", "late", "--host", "local")
        self.assertEqual(self.cli("sync")["late"]["delivered"], 0)
        resent = self.cli(*send, "late")["id"]
        self.assertNotEqual(original, resent)
        self.cli("sync")
        inbox = exchange(self.root / "alpha" / late["box"], {})["inbox"]
        self.assertEqual(list(inbox), [resent])
        self.cli("ack", resent, error="another participant")
        (self.root / "alpha" / late["box"] / "mail.json").unlink()
        self.assertEqual(self.cli("sync")["late"]["delivered"], 1)
        folder = self.root / "alpha" / late["box"]
        binding = exchange(folder, {})["binding"]
        receipt = dict(binding, kind="ack", id=resent)
        exchange(folder, {"outbox": {"receipt": receipt}})
        self.cli("sync")
        self.assertFalse(exchange(folder, {})["inbox"])
        board = self.cli("board")
        self.assertEqual(set(board), {"project", "room", "members", "waiting", "pending", "messages"})
        self.assertEqual(set(board["members"][0]), {"name", "host", "terminal", "last_error", "pending_out"})
        self.assertEqual(set(board["messages"][0]),
                         {"seq", "id", "sender", "recipient", "kind", "ts", "text", "pending_for"})
        self.assertEqual([m["pending_for"] for m in board["messages"]], [["peer"], []])
        self.cli(*send, "late", "--wake", error="registered terminal")

    def test_board_write_contract(self):
        self.cli("init-project", "--expect", "peer")
        self.cli("register", "peer", "--host", "local")
        key = "01234567-1234-4123-8123-abcdef012345"
        args = ("--to", "peer", "--message-id", key, "--text")
        body = "한" * 1133 + "!"
        first = self.cli("handoff", *args, body)
        self.assertEqual(first, self.cli("handoff", *args, body))
        self.cli("send", *args, body, error="conflict")
        self.cli("handoff", *args, body + "!", error="invalid body")
        self.cli("handoff", *args, "changed", error="conflict")
        board = self.cli("board")
        self.assertEqual([(m["id"], m["kind"], m["text"]) for m in board["messages"]],
                         [(first["id"], "handoff", body)])
        self.project = "unknown"
        self.cli("send", *args, "wrong", error="initialize project first")

    def test_command_deadlines_and_uncertain_send(self):
        # Run independent stalls concurrently so one wall-clock budget tests all paths.
        for project in ("locked", "transport", "wake", "uncertain"):
            self.project = project
            self.cli("init-project", "--expect", "peer")
            self.cli("register", "peer", "--host", "example", "--terminal", "t5")
        fake = self.root / "bin"
        fake.mkdir()
        env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ["PATH"],
                   REAL_OMS=shutil.which("oms"))
        for program in ("hc", "oms"):
            executable = fake / program
            executable.write_text("""#!/usr/bin/env python3
import os, subprocess, sys, time
from pathlib import Path
if Path(sys.argv[0]).name == "oms":
    cmd = [os.environ["REAL_OMS"], *sys.argv[1:]]
    if os.environ["CASE"] != "uncertain" or sys.argv[2] != "send":
        os.execv(cmd[0], cmd)
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
elif sys.argv[1] == "exec" and os.environ["CASE"] == "wake":
    print('{"inbox": [], "outbox": {}}')
    sys.exit(0)
Path(sys.argv[0]).with_name(os.environ["CASE"] + ".started").touch()
time.sleep(60)
""")
            executable.chmod(0o700)

        send = ("send", "--to", "peer", "--message-id", "stable", "--text", "retry")
        def stall(project, args):
            start = time.monotonic()
            result = subprocess.run([CLI, "--root", self.root, "--project", project, *args],
                                    env=dict(env, CASE=project), capture_output=True, timeout=25)
            duration = time.monotonic() - start
            self.assertLess(duration, 25)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            self.assertNotIn(b"Traceback", result.stderr)
            self.assertRegex(result.stderr.lower(), b"timed out|timeout|deadline")
            if project != "locked":
                self.assertTrue((fake / (project + ".started")).exists())
            return duration

        commands = [("init-project", "--expect", "peer"), ("register", "new", "--host", "local"),
                    send, ("handoff", *send[1:]), ("sync",), ("board",), ("status",),
                    ("updates",), ("ack", "example")]
        with (self.root / "locked" / "lock").open() as lock, ThreadPoolExecutor(12) as pool:
            fcntl.flock(lock, fcntl.LOCK_EX)
            jobs = [pool.submit(stall, "locked", args) for args in commands]
            jobs.extend([pool.submit(stall, "transport", ("sync",)),
                         pool.submit(stall, "wake", (*send, "--wake")),
                         pool.submit(stall, "uncertain", send)])
            self.assertIn("locked", self.cli("list-projects"))
            times = [job.result() for job in jobs]
            print(f"lock max={max(times[:9]):.3f}s, hc exec={times[9]:.3f}s, "
                  f"hc send={times[10]:.3f}s, uncertain OMS={times[11]:.3f}s")
        self.assertEqual(len(self.cli("board")["messages"]), 1)
        receipt = self.cli(*send)
        self.assertEqual([m["id"] for m in self.cli("board")["messages"]], [receipt["id"]])

    def test_wrong_sender(self):
        room = self.cli("init-project", "--expect", "peer")
        route = self.cli("register", "peer", "--host", "local")
        box = self.root / "alpha" / route["box"]
        bad = {"room": room, "project": "alpha", "sender": "other", "kind": "note", "to": "hub", "text": "bad"}
        exchange(box, {"outbox": {"spoof": bad}})
        self.cli("sync", error="pending")
        self.assertEqual(self.cli("updates"), [])
        exchange(box, {"received": {"spoof": bad},
                       "outbox": {"wrong": dict(bad, sender="peer", project="beta")}})
        self.cli("sync", error="pending")
        self.assertEqual(self.cli("updates"), [])

    def test_wake_opt_in(self):
        project_type = runpy.run_path(str(CLI))["Project"]
        project = project_type(self.root)
        project.state = {"room": "demo", "woken": []}
        project.routes["peer"] = {"host": "example", "terminal": "t5"}
        with patch.object(project, "oms", return_value={"messages": []}), \
                patch.object(project, "sync_one"), patch.dict(project.post.__globals__, {"invoke": unittest.mock.Mock()}):
            send = project.post.__globals__["invoke"]
            args = ("hub", "peer", "sample", "body", "note")
            mid = project.post(*args)
            send.assert_not_called()
            project.post(*args, wake=True)
            project.post(*args, wake=True)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0],
                             ["hc", "send", "--if", "idle", "example/t5", f"xmsg {self.root.name} {mid}"])

    def test_reject_links_and_public_mailbox(self):
        folder = self.root / "queue"
        folder.mkdir(mode=0o755)
        folder.chmod(0o755)
        with self.assertRaises(ValueError):
            exchange(folder, {})
        folder.chmod(0o700)
        link = self.root / "link"
        link.symlink_to(folder)
        with self.assertRaises(ValueError):
            exchange(link, {})
        target = self.root / "other"
        (folder / "mail.json").symlink_to(target)
        with self.assertRaises(OSError):
            exchange(folder, {"inbox": {}})
        self.assertFalse(target.exists())

    def test_peer_storage_and_cli(self):
        from peer_cli import main
        import contextlib
        import io

        key = "xmsg-" + "a" * 32
        binding = {"project": "alpha", "room": "room-a", "sender": "member"}

        def peer(*args):
            argv = ["peer_cli.py", "--project", "alpha", "--box", key, *args]
            with patch("sys.argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
                main()
            return json.loads(out.getvalue())

        with patch.object(Path, "home", return_value=self.root.resolve()):
            with mailbox("alpha", key) as directory:
                exchange(directory, {"binding": binding, "inbox": {"abc": {"seq": 1}}})
                fcntl.flock(directory, fcntl.LOCK_EX)
                with self.assertRaisesRegex(TimeoutError, "lock deadline"):
                    peer("inbox")
            self.assertEqual(peer("inbox"), [{"seq": 1}])
            with self.assertRaises(ValueError):
                peer("ack", "other")
            peer("ack", "abc")
            mid = "12345678-abcd-4000-8000-123456789abc"
            for value in (mid.upper(), mid):
                peer("reply", "--message-id", value, "--text", "done")
            with self.assertRaises(ValueError):
                peer("reply", "--message-id", mid[:-1], "--text", "done")
            peer("handoff", "--message-id", "r2", "--text", "handoff")
            with mailbox("alpha", key, False) as directory:
                queued = exchange(directory, {})["outbox"]
                self.assertEqual(set(queued), {"ack.abc", mid, "r2"})
                self.assertTrue(all(event["sender"] == "member" for event in queued.values()))
            projects = Path.home() / ".cache/herdr-xmsg/projects"
            self.assertEqual((projects / "alpha" / key).stat().st_mode & 0o777, 0o700)
            (projects / "beta").symlink_to(projects / "alpha")
            with self.assertRaises(OSError), mailbox("beta", key):
                self.fail("symlink accepted")
