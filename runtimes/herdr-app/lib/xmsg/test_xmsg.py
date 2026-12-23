"""Run with python3 -B -m unittest -v test_xmsg in this directory."""
import contextlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import fcntl
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from mailbox_io import discover_box, exchange, format_handoff_text, mailbox

CLI = Path(__file__).with_name("herdr-xmsg")
PEER_CLI = Path(__file__).with_name("peer_cli.py")


class ProjectTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.project = "alpha"

    def cli(self, *args, error=None, env=None):
        result = subprocess.run([CLI, "--root", self.root, "--project", self.project, *args],
                                text=True, capture_output=True, timeout=25, env=env)
        if error is not None:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def run_cli(self, *args, home=None, error=None, cwd=None):
        env = dict(os.environ)
        if home is not None:
            env["HOME"] = str(home)
        result = subprocess.run([CLI, *args], text=True, capture_output=True,
                                timeout=25, env=env, cwd=cwd)
        if error is not None:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_oms_children_do_not_inherit_oms_environment(self):
        home = self.root.resolve()
        fake_oms = home / "oms"
        fake_oms.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
with Path(sys.argv[0]).with_name("oms-calls.jsonl").open("a") as log:
    print(json.dumps({
        "args": sys.argv[1:],
        "oms_keys": sorted(k for k in os.environ if k.startswith("OMS_")),
        "home": os.environ["HOME"],
        "path": os.environ["PATH"],
        "git_ceiling": os.environ["GIT_CEILING_DIRECTORIES"],
    }), file=log)
print("{}")
""")
        fake_oms.chmod(0o700)
        folder = home / ".local/state/herdr-xmsg" / self.project
        path = str(home) + os.pathsep + os.environ["PATH"]
        with patch.dict(os.environ, {
            "PATH": path, "GIT_CEILING_DIRECTORIES": str(home),
            "OMS_ROOM": "room-parent", "OMS_REPO": str(home), "OMS_PARTICIPANT": "parent",
            "OMS_AGENT": "parent", "OMS_PANEL_ID": "parent-panel", "OMS_OWNER": "parent",
            "OMS_XMSG_TEST_UNKNOWN": "future-key",
        }):
            room = self.run_cli("--project", self.project, "init-project", "--expect", "peer", home=home)
        new, join = (json.loads(line) for line in (home / "oms-calls.jsonl").read_text().splitlines())
        for call, action in ((new, "new"), (join, "join")):
            self.assertEqual(call["oms_keys"], [])
            self.assertEqual((call["home"], call["path"]), (str(home), path))
            self.assertEqual(call["git_ceiling"], str(folder.parent))
            self.assertEqual(call["args"][:7], ["room", action, "--repo", str(folder), "--id", room, "--json"])

    def test_installed_commands_and_default_root(self):
        home = self.root.resolve()
        root = home / ".local/state/herdr-xmsg"
        env = dict(os.environ, HOME=str(home))
        hub, peer = home / "hub", home / "peer"
        hub.symlink_to(CLI.resolve())
        peer.symlink_to(PEER_CLI.resolve())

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
        self.assertEqual(run(hub, "list-projects"),
                         [{"project": "alpha", "repo": None, "status": "active"}])
        for folder in (root.parent.parent, root.parent, root, root / "alpha"):
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        for name in ("project.json", "lock"):
            self.assertEqual((root / "alpha" / name).stat().st_mode & 0o777, 0o600)
        key = "xmsg-" + "a" * 32
        with patch.object(Path, "home", return_value=home), mailbox("alpha", key) as directory:
            exchange(directory, {"binding": {"project": "alpha", "room": "room-1", "sender": "peer"}})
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
        self.assertEqual(set(board),
                         {"project", "room", "status", "repo", "policy",
                          "members", "waiting", "pending", "messages", "limits", "slots"})
        self.assertEqual(board["status"], "active")
        self.assertIsNone(board["repo"])
        self.assertEqual(board["policy"], {
            "auto_sync": False, "sync_interval_s": 15,
            "wake_enabled": False, "wake_cooldown_s": 60,
        })
        self.assertEqual(set(board["members"][0]), {"name", "host", "terminal", "last_error", "pending_out", "role", "account"})
        self.assertEqual(set(board["messages"][0]),
                         {"seq", "id", "sender", "recipient", "kind", "ts", "text", "pending_for"})
        self.assertEqual([m["pending_for"] for m in board["messages"]], [["peer"], []])
        self.cli(*send, "late", "--wake", error="registered terminal")

    def test_board_write_contract_and_structured_handoff(self):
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
        # Structured handoff fields render canonical headers + optional body.
        structured = self.cli(
            "handoff", "--to", "peer", "--message-id", "h-struct",
            "--task", "Run benchmark", "--ref", "commit abc123",
            "--next", "Collect metrics", "--needs", "GPU slot",
            "--text", "Extra context",
        )
        board = self.cli("board")
        expected_wire = "task: Run benchmark\nref: commit abc123\nnext: Collect metrics\nneeds: GPU slot\n---\nExtra context"
        self.assertEqual([(m["id"], m["kind"], m["text"]) for m in board["messages"]],
                         [(first["id"], "handoff", body), (structured["id"], "handoff", expected_wire)])
        self.cli("handoff", "--to", "peer", "--message-id", "h-empty", error="invalid body")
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
            self.assertIn("locked", [p["project"] for p in self.cli("list-projects")])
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

    def test_m2_repo_guards_registry_and_lifecycle(self):
        home = (self.root / "home").resolve()
        home.mkdir()
        repo = (self.root / "myrepo").resolve()
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)

        # Syncthing guard blocks if .stfolder exists without .xmsg in .stignore.
        st_parent = (self.root / "synced").resolve()
        st_repo = st_parent / "proj"
        st_repo.mkdir(parents=True)
        (st_parent / ".stfolder").mkdir()
        self.run_cli("--repo", str(st_repo), "--project", "stproj", "init", "--expect", "w1",
                     home=home, error="syncthing")
        (st_parent / ".stignore").write_text(".git\n")
        self.run_cli("--repo", str(st_repo), "--project", "stproj", "init", "--expect", "w1",
                     home=home, error="syncthing")
        (st_parent / ".stignore").write_text(".git\n.xmsg/\n")
        self.run_cli("--repo", str(st_repo), "--project", "stproj", "init", "--expect", "w1", home=home)

        # Git tracked .xmsg guard refuses init.
        tracked_repo = (self.root / "tracked").resolve()
        tracked_repo.mkdir()
        subprocess.run(["git", "-C", str(tracked_repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(tracked_repo), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(tracked_repo), "config", "user.name", "t"], check=True)
        (tracked_repo / ".xmsg").mkdir()
        (tracked_repo / ".xmsg" / "leak.txt").write_text("oops")
        subprocess.run(["git", "-C", str(tracked_repo), "add", ".xmsg/leak.txt"], check=True)
        self.run_cli("--repo", str(tracked_repo), "--project", "bad", "init", "--expect", "w1",
                     home=home, error="tracked")

        # Clean M2 init in git repo: creates <repo>/.xmsg/ (0700/0600), dedicated .oms/, info/exclude.
        room = self.run_cli("--repo", str(repo), "--project", "proj-m2", "init", "--expect", "w1", home=home)
        self.assertTrue(room.startswith("room-"))
        self.assertEqual((repo / ".xmsg").stat().st_mode & 0o777, 0o700)
        self.assertEqual((repo / ".xmsg/project.json").stat().st_mode & 0o777, 0o600)
        self.assertTrue((repo / ".xmsg/.oms").is_dir())
        self.assertFalse((repo / ".oms").exists())
        exclude_text = (repo / ".git/info/exclude").read_text()
        self.assertIn("/.xmsg/", exclude_text.splitlines())

        # Registry created with 0600 and canonical realpath.
        reg_path = home / ".local/state/herdr-xmsg/registry.json"
        self.assertEqual(reg_path.stat().st_mode & 0o777, 0o600)
        reg = json.loads(reg_path.read_text())
        self.assertEqual(reg["v"], 1)
        self.assertEqual(reg["projects"]["proj-m2"], str(repo))

        # Reject duplicate slug or duplicate repo.
        other_repo = (self.root / "otherrepo").resolve()
        other_repo.mkdir()
        self.run_cli("--repo", str(other_repo), "--project", "proj-m2", "init", "--expect", "w1",
                     home=home, error="already registered")
        self.run_cli("--repo", str(repo), "--project", "proj-dup", "init", "--expect", "w1",
                     home=home, error="already registered")

        # --repo pin mode works WITHOUT --project or --root; registry mode works WITHOUT --repo or --root.
        self.run_cli("--repo", str(repo), "register", "w1", "--host", "local", home=home)
        b_repo = self.run_cli("--repo", str(repo), "board", home=home)
        b_reg = self.run_cli("--project", "proj-m2", "board", home=home)
        self.assertEqual(b_repo["project"], "proj-m2")
        self.assertEqual(b_repo["repo"], str(repo))
        self.assertEqual(b_repo["status"], "active")
        self.assertEqual(b_repo, b_reg)
        self.run_cli("--repo", str(repo), "--project", "wrong", "board", home=home, error="mismatch")

        # Config + pause + resume + archive lifecycle.
        cfg = self.run_cli("--project", "proj-m2", "config", "--auto-sync", "on",
                           "--interval", "20", "--wake", "on", "--cooldown", "90", home=home)
        self.assertEqual(cfg["policy"], {
            "auto_sync": True, "sync_interval_s": 20,
            "wake_enabled": True, "wake_cooldown_s": 90,
        })
        self.assertEqual(self.run_cli("--project", "proj-m2", "pause", home=home)["status"], "paused")
        self.assertEqual(self.run_cli("--project", "proj-m2", "resume", home=home)["status"], "active")
        self.assertEqual(self.run_cli("--project", "proj-m2", "archive", home=home)["status"], "archived")
        self.run_cli("--project", "proj-m2", "send", "--to", "w1", "--message-id", "m1",
                     "--text", "blocked", home=home, error="archived")
        self.run_cli("--project", "proj-m2", "sync", home=home, error="archived")

        # list-projects hides archived unless --include-archived.
        active_list = self.run_cli("list-projects", home=home)
        self.assertEqual([p["project"] for p in active_list], ["stproj"])
        all_list = self.run_cli("list-projects", "--include-archived", home=home)
        self.assertEqual({p["project"]: p["status"] for p in all_list},
                         {"proj-m2": "archived", "stproj": "active"})

        # Repo move -> missing status -> reattach -> prune (index only, keeps .xmsg).
        moved = (self.root / "stproj-moved").resolve()
        shutil.move(str(st_repo), str(moved))
        missing_row = [p for p in self.run_cli("list-projects", home=home) if p["project"] == "stproj"][0]
        self.assertEqual(missing_row["status"], "missing")
        self.assertTrue(missing_row["missing"])
        reattached = self.run_cli("reattach", "--repo", str(moved), home=home)
        self.assertEqual(reattached, {"project": "stproj", "repo": str(moved), "status": "active"})
        # Remove moved repo's dir from filesystem? Move to another path and prune stale entry without touching real .xmsg.
        moved2 = (self.root / "stproj-elsewhere").resolve()
        shutil.move(str(moved), str(moved2))
        pruned = self.run_cli("prune", home=home)
        self.assertEqual(pruned["pruned"], ["stproj"])
        self.assertIn("proj-m2", pruned["kept"])
        self.assertTrue((moved2 / ".xmsg/project.json").is_file())

    def test_a1_remote_to_remote_and_bootstrap(self):
        self.cli("init-project", "--expect", "peer-a", "peer-b")
        ra = self.cli("register", "peer-a", "--host", "local")
        rb = self.cli("register", "peer-b", "--host", "local")
        # Initial sync provisions binding + meta.roster on both local boxes.
        self.cli("sync")
        box_a = self.root / "alpha" / ra["box"]
        box_b = self.root / "alpha" / rb["box"]
        state_a = exchange(box_a, {})
        self.assertEqual(state_a["meta"]["roster"], ["peer-a", "peer-b"])

        # Peer-a sends 1:1 to peer-b AND broadcast to all; single Hub sync commits + fans out!
        binding_a = state_a["binding"]
        exchange(box_a, {"outbox": {
            "dm1": dict(binding_a, kind="note", to="peer-b", text="direct from a"),
            "all1": dict(binding_a, kind="handoff", to="all", text="task: sync\n---\nfrom a to all"),
        }})
        res = self.cli("sync")
        self.assertEqual(res["peer-a"]["pulled"], 2)
        self.assertEqual(res["peer-b"]["delivered"], 2)
        # Peer-a outbox cleared after OMS commit; peer-b inbox has both messages immediately!
        self.assertEqual(exchange(box_a, {})["outbox"], {})
        inbox_b = list(exchange(box_b, {})["inbox"].values())
        self.assertEqual({m["text"] for m in inbox_b}, {"direct from a", "task: sync\n---\nfrom a to all"})
        self.assertTrue(all(m["sender"] == "peer-a" for m in inbox_b))
        # Hub updates includes the broadcast from peer-a, not the 1:1 DM to peer-b.
        hub_updates = self.cli("updates")
        self.assertEqual([m["text"] for m in hub_updates], ["task: sync\n---\nfrom a to all"])

    def test_a2_watch_auto_sync_and_wake_cooldown(self):
        home = (self.root / "whome").resolve()
        home.mkdir()
        r_active = (self.root / "w-active").resolve()
        r_paused = (self.root / "w-paused").resolve()
        r_off = (self.root / "w-off").resolve()
        for d in (r_active, r_paused, r_off):
            d.mkdir()

        self.run_cli("--repo", str(r_active), "--project", "p-act", "init", "--expect", "w1", home=home)
        self.run_cli("--project", "p-act", "register", "w1", "--host", "local", home=home)
        self.run_cli("--project", "p-act", "config", "--auto-sync", "on", "--interval", "5", home=home)
        self.run_cli("--project", "p-act", "send", "--to", "w1", "--message-id", "m1", "--text", "hi", home=home)

        self.run_cli("--repo", str(r_paused), "--project", "p-pau", "init", "--expect", "w1", home=home)
        self.run_cli("--project", "p-pau", "config", "--auto-sync", "on", home=home)
        self.run_cli("--project", "p-pau", "pause", home=home)

        self.run_cli("--repo", str(r_off), "--project", "p-off", "init", "--expect", "w1", home=home)

        out = self.run_cli("watch", "--once", home=home)
        self.assertEqual(list(out["results"]), ["p-act"])
        self.assertEqual(out["results"]["p-act"]["w1"]["delivered"], 1)

        # Unit test opt-in idle-only wake cooldown, multi-peer broadcast wake, legacy bare mid, and woken bound.
        ns = runpy.run_path(str(CLI))
        project = ns["Project"](r_active / ".xmsg", repo=r_active)
        project.state["routes"]["remote1"] = {"host": "lcdd-server", "box": "xmsg-" + "b" * 32, "terminal": "t9"}
        project.state["routes"]["remote2"] = {"host": "lcdd-local", "box": "xmsg-" + "c" * 32, "terminal": "t4"}
        project.state["policy"] = {"auto_sync": True, "sync_interval_s": 5, "wake_enabled": True, "wake_cooldown_s": 60}
        mock_invoke = unittest.mock.Mock()
        with patch.dict(project._maybe_wake.__globals__, {"invoke": mock_invoke}):
            # P1 regression: broadcast msg-1 to 2 peers wakes BOTH without peer-1 starving peer-2.
            project._maybe_wake({"remote1": ["msg-1"], "remote2": ["msg-1"]}, project.policy())
            self.assertEqual(mock_invoke.call_count, 2)
            self.assertEqual([c.args[0] for c in mock_invoke.call_args_list], [
                ["hc", "send", "--if", "idle", "lcdd-server/t9", "xmsg p-act msg-1"],
                ["hc", "send", "--if", "idle", "lcdd-local/t4", "xmsg p-act msg-1"],
            ])
            saved = json.loads((r_active / ".xmsg/project.json").read_text())
            self.assertIn("remote1:msg-1", saved["woken"])
            self.assertIn("remote2:msg-1", saved["woken"])
            self.assertIn("last_wake_ts", saved["routes"]["remote1"])
            self.assertIn("last_wake_ts", saved["routes"]["remote2"])
            # Repeating same msg-1 suppresses both; new msg-2 within cooldown is suppressed.
            project._maybe_wake({"remote1": ["msg-1", "msg-2"], "remote2": ["msg-1"]}, project.policy())
            self.assertEqual(mock_invoke.call_count, 2)
            # After cooldown expires on remote1 only, remote1 wakes for msg-2 while remote2 stays quiet.
            project.routes["remote1"]["last_wake_ts"] -= 61
            project._maybe_wake({"remote1": ["msg-2"], "remote2": ["msg-2"]}, project.policy())
            self.assertEqual(mock_invoke.call_count, 3)
            self.assertEqual(mock_invoke.call_args.args[0],
                             ["hc", "send", "--if", "idle", "lcdd-server/t9", "xmsg p-act msg-2"])
            # Legacy bare mid compatibility: existing bare mid in woken is still respected.
            project.state["woken"].append("legacy-mid")
            project.routes["remote1"]["last_wake_ts"] -= 61
            project._maybe_wake({"remote1": ["legacy-mid"]}, project.policy())
            self.assertEqual(mock_invoke.call_count, 3)
            # Bounded woken list: stays <= MAX_WOKEN (512).
            project.state["woken"] = [f"remote1:old-{i}" for i in range(600)]
            project.routes["remote1"]["last_wake_ts"] -= 61
            project._maybe_wake({"remote1": ["msg-bound"]}, project.policy())
            self.assertEqual(len(project.state["woken"]), ns["MAX_WOKEN"])
            self.assertEqual(project.state["woken"][-1], "remote1:msg-bound")

        # Defensive history(): leave for absent participant and null audience do not crash.
        fake_turns = [
            {"seq": 1, "ts": "2026-12-15T00:00:00Z", "text": "", "room_event": {"kind": "leave", "participant": "ghost"}},
            {"seq": 2, "ts": "2026-12-15T00:00:01Z", "text": "ok",
             "room_event": {"kind": "message", "id": "m-null-aud", "sender": "hub", "recipient": "w1",
                            "message_kind": "note", "audience": None}},
        ]
        project.state["view"] = {"joined": ["hub", "w1"], "messages": {}, "offset": 0}
        with patch.object(project, "_read_room_turns", return_value=fake_turns):
            hist = project.history()
            self.assertEqual(hist["messages"][0]["targets"], ["w1"])

    def test_peer_storage_cli_and_bootstrap(self):
        from peer_cli import main

        key = "xmsg-" + "a" * 32
        binding = {"project": "alpha", "room": "room-a", "sender": "member"}

        def peer(*args):
            argv = ["peer_cli.py", *args]
            with patch("sys.argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
                main()
            return json.loads(out.getvalue())

        with patch.object(Path, "home", return_value=self.root.resolve()):
            # Fail closed on 0 mailboxes.
            with self.assertRaisesRegex(ValueError, "no mailbox"):
                discover_box("alpha")

            with mailbox("alpha", key) as directory:
                exchange(directory, {
                    "binding": binding,
                    "meta": {"roster": ["member", "peer2"], "status": "active"},
                    "inbox": {"abc": {"seq": 1, "id": "abc", "text": "hello"}},
                })
                fcntl.flock(directory, fcntl.LOCK_EX)
                with self.assertRaisesRegex(TimeoutError, "lock deadline"):
                    peer("--project", "alpha", "--box", key, "inbox")

            # One-shot bootstrap auto-resolves sole box and supports flags after subcommand.
            boot = peer("bootstrap", "--project", "alpha")
            self.assertEqual(boot, {
                "project": "alpha",
                "box": key,
                "room": "room-a",
                "self": "member",
                "roster": ["member", "peer2"],
                "inbox": [{"seq": 1, "id": "abc", "text": "hello"}],
                "outbox_pending": 0,
            })

            # Updating mutable meta does not break immutable binding.
            with mailbox("alpha", key, False) as directory:
                exchange(directory, {"binding": binding, "meta": {"roster": ["member", "peer2", "peer3"], "status": "active"}})
            self.assertEqual(peer("bootstrap", "--project", "alpha")["roster"], ["member", "peer2", "peer3"])

            self.assertEqual(peer("--project", "alpha", "--box", key, "inbox"),
                             [{"seq": 1, "id": "abc", "text": "hello"}])
            with self.assertRaises(ValueError):
                peer("--project", "alpha", "--box", key, "ack", "other")
            peer("--project", "alpha", "--box", key, "ack", "abc")

            mid = "12345678-abcd-4000-8000-123456789abc"
            for value in (mid.upper(), mid):
                peer("--project", "alpha", "--box", key, "reply", "--message-id", value, "--text", "done")
            with self.assertRaises(ValueError):
                peer("--project", "alpha", "--box", key, "reply", "--message-id", mid[:-1], "--text", "done")
            peer("--project", "alpha", "--box", key, "send", "--to", "peer2", "--message-id", "s1", "--text", "dm")
            peer("--project", "alpha", "--box", key, "handoff", "--to", "all", "--message-id", "r2",
                 "--task", "step1", "--next", "step2")
            with self.assertRaises(ValueError):
                peer("--project", "alpha", "--box", key, "send", "--to", "member", "--message-id", "self1", "--text", "no")

            with mailbox("alpha", key, False) as directory:
                queued = exchange(directory, {})["outbox"]
                self.assertEqual(set(queued), {"ack.abc", mid, "s1", "r2"})
                self.assertEqual(queued[mid]["to"], "hub")
                self.assertEqual(queued["s1"]["to"], "peer2")
                self.assertEqual(queued["r2"]["to"], "all")
                self.assertEqual(queued["r2"]["text"], "task: step1\nnext: step2")
                self.assertTrue(all(event["sender"] == "member" for event in queued.values()))

            # Multiple boxes fail closed on auto-discover without --box.
            key2 = "xmsg-" + "b" * 32
            with mailbox("alpha", key2):
                pass
            with self.assertRaisesRegex(ValueError, "multiple mailboxes"):
                discover_box("alpha")

            projects = Path.home() / ".cache/herdr-xmsg/projects"
            self.assertEqual((projects / "alpha" / key).stat().st_mode & 0o777, 0o700)
            (projects / "beta").symlink_to(projects / "alpha")
            with self.assertRaises(OSError), mailbox("beta", key):
                self.fail("symlink accepted")

    def test_peer_optin_lease(self):
        from peer_cli import main
        import optin

        home = self.root.resolve()
        for part in (".local", ".local/state"):
            (home / part).mkdir()
            (home / part).chmod(0o755)
        state = home / ".local/state/herdr-xmsg/optin"
        key, key2 = "xmsg-" + "a" * 32, "xmsg-" + "b" * 32
        binding = {"project": "alpha", "room": "room-a", "sender": "member"}
        lease = state / f"alpha.{key}.json"
        flags = ("--repo", "owner/name", "--kind", "fix")
        grant_flags = ("--repo", "owner/name", "--kinds", "docs,fix")

        def peer(*args, box=key):
            argv = ["peer_cli.py", "--project", "alpha", *(("--box", box) if box is not None else ()), "opt-in", *args]
            with patch("sys.argv", argv), contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                main()
            text = out.getvalue()
            return stop.exception.code, json.loads(text) if text else None

        def check(reason=None, now=None, repo="owner/name", kind="fix", bound=binding):
            code, result = optin.status("alpha", key, bound, repo, kind, now=now)
            self.assertEqual((code, result.get("reason")), (0 if reason is None else 1, reason), result)

        with patch.object(Path, "home", return_value=home):
            self.assertEqual(peer("--status", *flags), (1, {"ok": False, "reason": "mailbox_unavailable"}))
            self.assertEqual(peer("--status", *flags, box=None), (1, {"ok": False, "reason": "mailbox_unavailable"}))
            mail = home / ".cache/herdr-xmsg/projects/alpha" / key / "mail.json"
            with mailbox("alpha", key):
                pass
            for body in (None, "[]", "[" * 100000):  # no binding, then damaged mailboxes
                if body:
                    mail.write_text(body)
                    mail.chmod(0o600)
                self.assertEqual(peer("--status", *flags), (1, {"ok": False, "reason": "mailbox_unavailable"}))
            mail.unlink()
            with self.assertRaisesRegex(ValueError, "not bound"):
                peer(*grant_flags)
            with mailbox("alpha", key, False) as directory:
                exchange(directory, {"binding": binding})
            check("missing")

            # A bad box id is refused before it can reach a file name.
            for bad in (grant_flags, ("--revoke",)):
                for box in ("../escape", ""):
                    with self.assertRaisesRegex(ValueError, "invalid mailbox"):
                        peer(*bad, box=box)
            self.assertEqual(peer("--status", *flags, box=""), (1, {"ok": False, "reason": "mailbox_unavailable"}))
            with self.assertRaisesRegex(ValueError, "invalid mailbox"):
                optin.grant("alpha", "../escape", binding, "owner/name", ["fix"])
            self.assertEqual(optin.status("alpha", "../escape", binding, "owner/name", "fix")[1]["reason"],
                             "invalid_request")
            self.assertFalse(state.exists())  # neither refusals nor status create state

            code, granted = peer("--repo", "Owner/Name", "--kinds", "docs,fix", box=None)
            self.assertEqual(granted["repo"], "owner/name")
            check(repo="OWNER/name")
            self.assertEqual(code, 0)
            self.assertEqual(
                {k: granted[k] for k in ("box", "room", "member", "allowed_kinds", "push_allowed", "revoked")},
                {"box": key, "room": "room-a", "member": "member", "allowed_kinds": ["docs", "fix"],
                 "push_allowed": False, "revoked": False})
            self.assertEqual(peer("--status", *flags)[0], 0)
            self.assertEqual(lease.stat().st_mode & 0o777, 0o600)
            for folder in (state, state.parent):
                self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            self.assertEqual((home / ".local/state").stat().st_mode & 0o777, 0o755)

            later = datetime.now(timezone.utc) + timedelta(days=15)
            check("expired", now=later)
            check("not_yet_valid", now=later - timedelta(days=30))
            check("repo_mismatch", repo="owner/other")
            check("kind_not_allowed", kind="feat")
            check("invalid_request", repo="owner/..")
            check("binding_mismatch", bound=dict(binding, room="room-b"))
            check("binding_mismatch", bound=dict(binding, sender="other"))
            check("binding_mismatch", bound=None)

            good = json.loads(lease.read_text())
            forged = [
                dict(good, push_allowed=True), dict(good, v=2), dict(good, extra=1),
                dict(good, allowed_kinds="docsfix"),
                dict(good, expires_at=(later + timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%SZ")),
            ]
            for body in [json.dumps(item) for item in forged] + [
                    json.dumps(good)[:-1] + ', "revoked": false}', json.dumps(good) + " " * 4096, "[" * 4000, "{"]:
                lease.write_text(body)
                check("unsafe" if len(body) > 4096 else "invalid_lease")
            lease.write_text(json.dumps(good))
            check()

            lease.chmod(0o644)
            check("unsafe")
            lease.chmod(0o600)
            os.link(lease, state / "second-link")
            check("unsafe")
            (state / "second-link").unlink()
            lease.rename(state / "real")
            lease.symlink_to(state / "real")
            check("unsafe")
            lease.unlink()
            (state / "real").rename(lease)

            (home / ".local/state").chmod(0o775)
            check("unsafe")
            with self.assertRaisesRegex(ValueError, "unsafe state directory"):
                peer(*grant_flags)
            (home / ".local/state").chmod(0o755)
            state.chmod(0o755)
            check("unsafe")
            state.chmod(0o700)

            for bad in (("--repo", "owner", "--kinds", "docs"), ("--repo", "owner/name", "--kinds", "docs,docs"),
                        ("--repo", "owner/name", "--kinds", "docs,"), (*grant_flags, "--ttl-days", "31"),
                        (*grant_flags, "--ttl-days", "0")):
                with self.assertRaises(ValueError):
                    peer(*bad)
            for bad in ((), ("--repo", "owner/name"), ("--status", "--repo", "owner/name"),
                        ("--status", "--revoke"), ("--status", *flags, "--ttl-days", "1"),
                        ("--revoke", "--repo", "owner/name"), (*grant_flags, "--kind", "fix")):
                self.assertEqual(peer(*bad), (2, None), bad)

            # A second box and a project literally named "project" keep separate files.
            optin.grant("alpha", key2, binding, "owner/name", ["docs"])
            optin.grant("project", key, dict(binding, project="project"), "owner/name", ["docs"])
            self.assertEqual({p.name for p in state.iterdir()},
                             {f"alpha.{key}.json", f"alpha.{key2}.json", f"project.{key}.json"})

            # Revoke needs no mailbox and never reads the old file; only a new grant restores it.
            shutil.rmtree(home / ".cache")
            lease.write_text("{")
            self.assertEqual(peer("--revoke"), (0, {"ok": True, "project": "alpha", "revoked": [key]}))
            check("revoked")
            self.assertEqual(peer("--revoke", box=None)[1]["revoked"], [key, key2])
            self.assertTrue(json.loads((state / f"alpha.{key2}.json").read_text())["revoked"])
            self.assertNotIn("revoked_at", json.loads((state / f"project.{key}.json").read_text()))
            optin.grant("alpha", key, binding, "owner/name", ["fix"])
            check()

        # Deployed shape: a bin symlink to peer_cli.py still finds the lazily imported module.
        (home / "bin-link").symlink_to(PEER_CLI.resolve())
        result = subprocess.run(
            [home / "bin-link", "--project", "alpha", "--box", key, "opt-in", "--status", *flags],
            text=True, capture_output=True, timeout=25, env=dict(os.environ, HOME=str(home)))
        self.assertEqual((result.returncode, json.loads(result.stdout)["reason"]), (1, "mailbox_unavailable"),
                         result.stderr)

    def test_doctor_readonly_local_and_remote(self):
        home = (self.root / "doc-home").resolve()
        home.mkdir()

        def run_doc(*args, env_extra=None):
            env = dict(os.environ, HOME=str(home))
            if env_extra:
                env.update(env_extra)
            res = subprocess.run([CLI, *args], text=True, capture_output=True, timeout=25, env=env)
            return res.returncode, json.loads(res.stdout), res.stderr

        # 1. Empty HOME: doctor --local-only succeeds and creates zero state under ~/.local.
        code, rep, err = run_doc("doctor", "--local-only")
        self.assertEqual(code, 0, err)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["mode"], "local-only")
        self.assertEqual(set(rep["checks"]), {"tools", "registry", "skills"})
        self.assertFalse(rep["checks"]["registry"]["exists"])
        self.assertTrue(rep["checks"]["skills"]["gemini_skipped"])
        self.assertEqual(rep["projects"], [])
        self.assertFalse((home / ".local").exists())

        # 2. Gemini duplicate skill detection + 4-root skill checks.
        gem_skill = home / ".gemini/skills/herdr-xmsg"
        gem_skill.mkdir(parents=True)
        code, rep, _ = run_doc("doctor", "--local-only")
        self.assertEqual(code, 1)
        self.assertFalse(rep["ok"])
        self.assertFalse(rep["checks"]["skills"]["gemini_skipped"])
        shutil.rmtree(home / ".gemini")

        for rel in (".gjc/agent/skills/herdr-xmsg", ".claude/skills/herdr-xmsg",
                    ".codex/skills/herdr-xmsg", ".agents/skills/herdr-xmsg"):
            p = home / rel
            p.mkdir(parents=True)
            (p / "SKILL.md").write_text("# skill\n")
        code, rep, _ = run_doc("doctor", "--local-only")
        self.assertEqual(code, 0)
        self.assertEqual(rep["checks"]["skills"]["roots"],
                         {"gjc": True, "claude": True, "codex": True, "agents": True})
        (home / ".codex/skills/herdr-xmsg/SKILL.md").unlink()
        code, rep, _ = run_doc("doctor", "--local-only")
        self.assertEqual(code, 1)
        self.assertFalse(rep["checks"]["skills"]["roots"]["codex"])
        (home / ".codex/skills/herdr-xmsg/SKILL.md").write_text("# skill\n")

        # 3. Clean M2 git repo + local & remote member: passes --local-only across --repo/--project/global.
        repo = (self.root / "doc-repo").resolve()
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
        self.run_cli("--repo", str(repo), "--project", "docproj", "init", "--expect", "loc", "rem", home=home)
        self.run_cli("--repo", str(repo), "register", "loc", "--host", "local", home=home)
        self.run_cli("--repo", str(repo), "register", "rem", "--host", "lcdd-test", "--terminal", "t1", home=home)

        for doc_args in (
            ("doctor", "--local-only"),
            ("doctor", "--repo", str(repo), "--local-only"),
            ("doctor", "--project", "docproj", "--local-only"),
        ):
            code, rep, err = run_doc(*doc_args)
            self.assertEqual(code, 0, f"{doc_args}: {rep} {err}")
            self.assertTrue(rep["ok"])
            self.assertEqual(len(rep["projects"]), 1)
            proj = rep["projects"][0]
            self.assertEqual(proj["project"], "docproj")
            self.assertEqual(proj["checks"], {
                "perms_ok": True, "git_excluded": True, "syncthing_ok": True,
                "oms_isolated": True, "room_log_ok": True,
            })
            by_name = {m["name"]: m for m in proj["members"]}
            self.assertTrue(by_name["loc"]["reachable"])
            self.assertIsNone(by_name["rem"]["reachable"])

        # 4. Removing /.xmsg/ from info/exclude fails doctor WITHOUT mutating info/exclude.
        exclude = repo / ".git/info/exclude"
        exclude.write_text("# empty\n")
        code, rep, _ = run_doc("doctor", "--repo", str(repo), "--local-only")
        self.assertEqual(code, 1)
        self.assertFalse(rep["ok"])
        self.assertFalse(rep["projects"][0]["checks"]["git_excluded"])
        self.assertEqual(exclude.read_text(), "# empty\n")
        exclude.write_text("/.xmsg/\n")

        # 5. Remote probe in full mode (fake hc): healthy vs missing peer_cli.
        fake_bin = self.root / "doc-bin"
        fake_bin.mkdir()
        fake_hc = fake_bin / "hc"
        fake_hc.write_text("#!/bin/sh\nprintf '%s\\n' \"$FAKE_HC_OUT\"\nexit \"${FAKE_HC_RC:-0}\"\n")
        fake_hc.chmod(0o700)
        path_env = str(fake_bin) + os.pathsep + os.environ["PATH"]

        code, rep, _ = run_doc("doctor", "--project", "docproj",
                               env_extra={"PATH": path_env, "FAKE_HC_OUT": "1 1", "FAKE_HC_RC": "0"})
        self.assertEqual(code, 0, rep)
        self.assertEqual(rep["mode"], "full")
        rem = [m for m in rep["projects"][0]["members"] if m["name"] == "rem"][0]
        self.assertTrue(rem["reachable"] and rem["peer_cli"] and rem["box_ok"])

        code, rep, _ = run_doc("doctor", "--project", "docproj",
                               env_extra={"PATH": path_env, "FAKE_HC_OUT": "0 0", "FAKE_HC_RC": "0"})
        self.assertEqual(code, 1)
        self.assertFalse(rep["ok"])
        rem = [m for m in rep["projects"][0]["members"] if m["name"] == "rem"][0]
        self.assertTrue(rem["reachable"])
        self.assertFalse(rem["peer_cli"])

        # 6. Legacy --root mode works cleanly and detects missing project.
        self.project = "legacy-doc"
        self.cli("init-project", "--expect", "w1")
        code, rep, _ = run_doc("doctor", "--root", str(self.root), "--project", "legacy-doc", "--local-only")
        self.assertEqual(code, 0, rep)
        self.assertEqual(rep["projects"][0]["project"], "legacy-doc")
        code, rep, _ = run_doc("doctor", "--root", str(self.root), "--project", "no-such", "--local-only")
        self.assertEqual(code, 1)
        self.assertFalse(rep["projects"][0]["ok"])

    def test_doctor_symlink_skill_and_minimal_path_probe(self):
        from xmsg_doctor import REMOTE_PROBE_SH

        home = (self.root / "doc-p2-home").resolve()
        home.mkdir()
        real_skill = self.root / "real-skill.md"
        real_skill.write_text("# skill\n")

        # 1. Symlinked SKILL.md under .gjc must be rejected by doctor (GJC real-file policy).
        for rel in (".claude/skills/herdr-xmsg", ".codex/skills/herdr-xmsg", ".agents/skills/herdr-xmsg"):
            p = home / rel
            p.mkdir(parents=True)
            (p / "SKILL.md").write_text("# skill\n")
        gjc_dir = home / ".gjc/agent/skills/herdr-xmsg"
        gjc_dir.mkdir(parents=True)
        (gjc_dir / "SKILL.md").symlink_to(real_skill)

        res = subprocess.run(
            [CLI, "doctor", "--local-only"],
            text=True, capture_output=True, timeout=25,
            env=dict(os.environ, HOME=str(home)),
        )
        rep = json.loads(res.stdout)
        self.assertEqual(res.returncode, 1, rep)
        self.assertFalse(rep["ok"])
        self.assertFalse(rep["checks"]["skills"]["roots"]["gjc"])

        # Replacing symlink with a regular file passes.
        (gjc_dir / "SKILL.md").unlink()
        (gjc_dir / "SKILL.md").write_text("# skill\n")
        res = subprocess.run(
            [CLI, "doctor", "--local-only"],
            text=True, capture_output=True, timeout=25,
            env=dict(os.environ, HOME=str(home)),
        )
        rep = json.loads(res.stdout)
        self.assertEqual(res.returncode, 0, rep)
        self.assertTrue(rep["checks"]["skills"]["roots"]["gjc"])

        # 2. Minimal-PATH remote probe finds executable $HOME/.local/bin/herdr-xmsg-peer.
        peer_bin = home / ".local/bin/herdr-xmsg-peer"
        peer_bin.parent.mkdir(parents=True)
        peer_bin.write_text("#!/bin/sh\nexit 0\n")
        peer_bin.chmod(0o700)
        box_dir = home / ".cache/herdr-xmsg/projects/demo/xmsg-box1"
        box_dir.mkdir(parents=True)
        probe = subprocess.run(
            ["sh", "-c", REMOTE_PROBE_SH, "_", "demo", "xmsg-box1"],
            text=True, capture_output=True, timeout=10,
            env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(probe.stdout.strip(), "1 1")

    def test_doctor_corrupt_route_returns_json(self):
        home = (self.root / "doc-corrupt-home").resolve()
        home.mkdir()
        repo = (self.root / "doc-corrupt-repo").resolve()
        repo.mkdir()
        self.run_cli("--repo", str(repo), "--project", "badroute", "init", "--expect", "w1", home=home)
        pjson = repo / ".xmsg/project.json"
        st = json.loads(pjson.read_text())
        st["routes"]["missing-box"] = {"host": "lcdd-test"}
        st["routes"]["bad-shape"] = "not-a-dict"
        pjson.write_text(json.dumps(st))
        pjson.chmod(0o600)

        res = subprocess.run(
            [CLI, "doctor", "--repo", str(repo)],
            text=True, capture_output=True, timeout=25,
            env=dict(os.environ, HOME=str(home)),
        )
        self.assertEqual(res.returncode, 1)
        self.assertNotIn("Traceback", res.stderr)
        rep = json.loads(res.stdout)
        self.assertFalse(rep["ok"])
        by_name = {m["name"]: m for m in rep["projects"][0]["members"]}
        self.assertEqual(set(by_name), {"missing-box", "bad-shape"})
        self.assertFalse(by_name["missing-box"]["reachable"])
        self.assertIn("invalid route", by_name["missing-box"]["error"])
        self.assertFalse(by_name["bad-shape"]["reachable"])

    def test_s24_view_retention_and_compact(self):
        from xmsg_store import MAX_VIEW_MESSAGES, prune_view_messages
        self.assertEqual(MAX_VIEW_MESSAGES, 500)

        # Pure helper check: unacked messages are always retained alongside newest max_messages settled.
        view = {
            "messages": {
                f"m{i}": {"id": f"m{i}", "seq": i, "pending_for": (["peer"] if i in (1, 2) else [])}
                for i in range(1, 9)
            },
            "pruned_count": 0,
        }
        dropped = prune_view_messages(view, max_messages=3)
        self.assertEqual(dropped, 3)
        self.assertEqual(view["pruned_count"], 3)
        self.assertEqual(view["min_seq"], 1)
        self.assertEqual(sorted(m["seq"] for m in view["messages"].values()), [1, 2, 6, 7, 8])

        # CLI compact integration: 6 settled + 2 pending -> compact --max-messages 3 keeps 2 pending + 3 newest settled.
        home = (self.root / "compact-home").resolve()
        home.mkdir()
        repo = (self.root / "compact-repo").resolve()
        repo.mkdir()
        self.run_cli("--repo", str(repo), "--project", "cproj", "init", "--expect", "peer", home=home)
        route = self.run_cli("--repo", str(repo), "register", "peer", "--host", "local", home=home)
        mids = []
        for i in range(1, 9):
            mid = self.run_cli("--repo", str(repo), "send", "--to", "peer",
                               "--message-id", f"msg-{i}", "--text", f"payload-{i}-" + ("x" * 120),
                               home=home)["id"]
            mids.append(mid)
        self.run_cli("--repo", str(repo), "sync", home=home)
        folder = repo / ".xmsg" / route["box"]
        binding = exchange(folder, {})["binding"]
        # Ack first 6 messages, leaving the last 2 pending.
        receipts = {f"r{i}": dict(binding, kind="ack", id=mids[i]) for i in range(6)}
        exchange(folder, {"outbox": receipts})
        self.run_cli("--repo", str(repo), "sync", home=home)

        res = self.run_cli("--repo", str(repo), "compact", "--max-messages", "3", home=home)
        self.assertEqual(res["project"], "cproj")
        self.assertEqual(res["pruned_now"], 3)
        self.assertEqual(res["pruned_total"], 3)
        self.assertEqual(res["kept_messages"], 5)
        self.assertEqual(res["pending_kept"], 2)
        self.assertLess(res["after_bytes"], res["before_bytes"])

        # Remaining 2 pending messages can still be acked cleanly after compaction.
        receipts2 = {f"r{i}": dict(binding, kind="ack", id=mids[i]) for i in range(6, 8)}
        exchange(folder, {"outbox": receipts2})
        self.run_cli("--repo", str(repo), "sync", home=home)
        board = self.run_cli("--repo", str(repo), "board", home=home)
        self.assertEqual(board["pending"], 0)

    def test_s24_mailbox_max_bytes_fail_closed(self):
        from mailbox_io import MAX_MAILBOX_BYTES
        self.assertEqual(MAX_MAILBOX_BYTES, 512 * 1024)
        box_dir = self.root / "box-limit"
        box_dir.mkdir(mode=0o700)
        exchange(box_dir, {"inbox": {"k0": {"text": "ok"}}})
        before = (box_dir / "mail.json").read_bytes()
        huge = {f"k{i}": {"text": "A" * 4096} for i in range(1, 151)}  # > 600 KiB
        with self.assertRaisesRegex(ValueError, "limit|bytes"):
            exchange(box_dir, {"inbox": huge})
        self.assertEqual((box_dir / "mail.json").read_bytes(), before)
        self.assertEqual([p.name for p in box_dir.iterdir()], ["mail.json"])

    def test_s23_doctor_mem_local_and_remote_skips_denied(self):
        from types import SimpleNamespace
        from xmsg_doctor import run_doctor

        home = (self.root / "mem-home").resolve()
        home.mkdir()
        repo = (self.root / "mem-repo").resolve()
        repo.mkdir()
        app_home = home / ".config/herdr-app"
        cache_dir = app_home / "viewer-cache/image"
        cache_dir.mkdir(parents=True)
        (cache_dir / "sample.png").write_bytes(b"x" * 2048)

        tmp_root = (self.root / "mem-tmp").resolve()
        tmp_root.mkdir()
        orphan = tmp_root / "herdr-viewer-b-dead1"
        orphan.mkdir()
        (orphan / ".engine.pid").write_text("999999\n")
        (orphan / "blob").write_bytes(b"y" * 1024)

        self.run_cli("--repo", str(repo), "--project", "memproj", "init", "--expect", "w1", home=home)
        res = subprocess.run(
            [CLI, "doctor", "--mem", "--json", "--local-only", "--repo", str(repo)],
            text=True, capture_output=True, timeout=25,
            env=dict(os.environ, HOME=str(home), HERDR_APP_HOME=str(app_home), TMPDIR=str(tmp_root)),
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        rep = json.loads(res.stdout)
        self.assertIn("mem", rep)
        local = rep["mem"]["local"]
        self.assertGreaterEqual(local["viewer_cache_bytes"], 2048)
        self.assertEqual(local["orphan_profiles"]["count"], 1)
        self.assertGreaterEqual(local["orphan_profiles"]["bytes"], 1024)
        self.assertGreater(local["xmsg_bytes"], 0)
        self.assertIsInstance(local["viewer_procs"], list)
        self.assertEqual(rep["mem"]["remotes"], [])
        self.assertIn("lcdd-master", rep["mem"]["skipped_hosts"])

        # Remote mem probe via mock invoke_fn: probes 3 Linux hosts in parallel and NEVER touches lcdd-master.
        probed = []
        def fake_invoke(cmd, limit=None):
            if cmd[:2] == ["hc", "exec"]:
                host = cmd[cmd.index("--on") + 1]
                probed.append(host)
                return b"65536000 32768000 0.42 v24.1.0 16\n"
            return b""

        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            args = SimpleNamespace(repo=repo, project=None, root=None, local_only=False, mem=True)
            rep2, _code = run_doctor(args, invoke_fn=fake_invoke, deadline=time.monotonic() + 10)
        finally:
            if old_home is not None:
                os.environ["HOME"] = old_home
        self.assertNotIn("lcdd-master", probed)
        self.assertEqual(sorted(probed), ["lcdd-ai-master", "lcdd-local", "lcdd-server"])
        by_host = {r["host"]: r for r in rep2["mem"]["remotes"]}
        self.assertTrue(all(by_host[h]["reachable"] for h in ("lcdd-local", "lcdd-ai-master", "lcdd-server")))
        self.assertEqual(by_host["lcdd-local"]["mem_total_kib"], 65536000)
        self.assertEqual(by_host["lcdd-local"]["node_version"], "v24.1.0")
        self.assertEqual(by_host["lcdd-local"]["xmsg_cache_kib"], 16)


    def _stage3_env(self):
        """PATH-shadow `hc` so any transport/wake attempt is recorded and fails without leaving the test."""
        bin_dir = (self.root / "fake-bin").resolve()
        bin_dir.mkdir(exist_ok=True)
        log = bin_dir / "hc.log"
        fake = bin_dir / "hc"
        fake.write_text(f"#!/bin/sh\necho \"$@\" >> '{log}'\nexit 1\n")
        fake.chmod(0o700)
        return dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}"), log

    def _edit_state(self, fn):
        path = self.root / self.project / "project.json"
        state = json.loads(path.read_text())
        fn(state)
        path.write_text(json.dumps(state))
        path.chmod(0o600)

    def test_s31_limits_defaults_validation_and_route_metadata(self):
        from xmsg_store import DEFAULT_LIMITS, merge_limits

        self.assertEqual(merge_limits(None), {
            "max_total_members": 8, "default_host_cap": 2, "strict_hosts": False,
            "denied_hosts": ["lcdd-master"],
            "hosts": {"local": {"max_members": 4, "allow_write": True, "enabled": True}},
        })
        merged = merge_limits({"default_host_cap": 3, "hosts": {"gpu": {"allow_write": False}}})
        self.assertEqual(merged["hosts"]["gpu"], {"max_members": 3, "allow_write": False, "enabled": True})
        self.assertEqual(merged["hosts"]["local"]["max_members"], 4)
        merged["denied_hosts"].append("x")
        self.assertEqual(DEFAULT_LIMITS["denied_hosts"], ["lcdd-master"])
        for bad in ([], {"denied_host": []}, {"max_total_members": 0}, {"max_total_members": True},
                    {"strict_hosts": "off"}, {"denied_hosts": "lcdd-master"},
                    {"hosts": {"gpu": {"max_members": -1}}}, {"hosts": {"gpu": {"enabled": 0}}},
                    {"hosts": {"gpu": {"writable": False}}}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "invalid limits"):
                merge_limits(bad)

        self.cli("init-project", "--expect", "w1")
        route = self.cli("register", "w1", "--host", "local", "--role", "reviewer", "--account", "claude:alt")
        self.assertEqual((route["role"], route["account"]), ("reviewer", "claude:alt"))
        # Omitted flags keep the binding; an explicit different value must not be silently ignored.
        self.assertEqual(self.cli("register", "w1", "--host", "local"), route)
        self.cli("register", "w1", "--host", "local", "--role", "readonly", error="binding conflict")
        self.cli("register", "w1", "--host", "local", "--account", "codex:alt", error="binding conflict")
        self.cli("register", "w2", "--host", "local", "--account", "nocolon", error="invalid account")
        self.cli("register", "w2", "--host", "local", "--role", "admin", error="invalid choice")
        # Routes written before roles existed read as writable workers.
        self.cli("register", "old", "--host", "local")
        self._edit_state(lambda st: [st["routes"]["old"].pop(k, None) for k in ("role", "account")])

        board = self.cli("board")
        self.assertEqual(board["limits"], merge_limits(None))
        self.assertEqual({m["name"]: (m["role"], m["account"]) for m in board["members"]},
                         {"old": ("worker", None), "w1": ("reviewer", "claude:alt")})
        slots = {row["host"]: row for row in board["slots"]}
        self.assertEqual(slots["local"], {"host": "local", "used": 2, "max": 4, "allow_write": True,
                                          "enabled": True, "denied": False, "over_cap": False})
        self.assertEqual((slots["lcdd-master"]["used"], slots["lcdd-master"]["denied"]), (0, True))

    def test_s32_register_fail_closed_config_and_unregister(self):
        env, _log = self._stage3_env()

        def reg(name, host, *extra, **kw):
            return self.cli("register", name, "--host", host, *extra, env=env, **kw)

        self.cli("init-project", "--expect", "a", "b")
        reg("x", "lcdd-master", error="denied")
        reg("a", "gpu", "--terminal", "t1")
        reg("b", "gpu", "--terminal", "t2")
        reg("c", "gpu", "--terminal", "t3", error="host gpu is full")

        cfg = self.cli("config", "--host-cap", "gpu:3:ro", "--host-cap", "big:5")
        self.assertEqual(cfg["limits"]["hosts"]["gpu"], {"max_members": 3, "allow_write": False, "enabled": True})
        self.assertEqual(cfg["limits"]["hosts"]["big"]["max_members"], 5)
        reg("c", "gpu", "--terminal", "t3", error="read-only")
        reg("c", "gpu", "--terminal", "t3", "--role", "readonly")
        # A cap without :rw|:ro keeps the current write permission.
        self.assertFalse(self.cli("config", "--host-cap", "gpu:3")["limits"]["hosts"]["gpu"]["allow_write"])

        self.cli("config", "--max-members", "3")
        reg("d", "local", error="max_total_members")
        self.cli("config", "--max-members", "8", "--strict-hosts", "on")
        reg("d", "mystery", error="unknown host")
        self.cli("config", "--allow-host", "mystery")
        reg("d", "mystery")
        self.cli("config", "--deny-host", "mystery")
        reg("d", "mystery", error="denied")
        reg("e", "mystery", error="denied")
        self.assertNotIn("mystery", self.cli("config", "--allow-host", "mystery")["limits"]["denied_hosts"])

        self.cli("config", "--deny-host", "h", "--allow-host", "h", error="both")
        for bad in ("gpu", "gpu:-1", "gpu:2:wx", "Bad Host:1"):
            with self.subTest(bad=bad):
                self.cli("config", "--host-cap", bad, error="invalid")
        self.cli("config", "--max-members", "0", error="invalid limits")

        self._edit_state(lambda st: st["limits"]["hosts"]["big"].update(enabled=False))
        reg("e", "big", error="disabled")
        self._edit_state(lambda st: st["limits"].update(oops=1))
        reg("e", "local", error="invalid limits")
        self._edit_state(lambda st: st["limits"].pop("oops"))

        # unregister frees the slot, drops undeliverable receipts and lifts the join barrier for that name.
        self.cli("send", "--to", "a", "--message-id", "m1", "--text", "hi")
        self.assertEqual(self.cli("status")["pending"], 1)
        self.cli("unregister", "--name", "a")
        status = self.cli("status")
        self.assertEqual((status["pending"], status["waiting"]), (0, []))
        self.assertNotIn("a", status["members"])
        self.cli("send", "--to", "all", "--message-id", "m2", "--text", "hi")
        self.cli("unregister", "--name", "a", error="unknown member")
        reg("a", "local")

    def _seed_rebind_project(self):
        folder = self.root / self.project
        folder.mkdir(mode=0o700)
        threads = folder / ".oms" / "threads"
        threads.mkdir(parents=True)
        (threads / "room-rebind.jsonl").touch()
        path = folder / "project.json"
        path.write_text(json.dumps({
            "v": 2, "project": self.project, "room": "room-rebind", "status": "active",
            "expected": ["peer", "near", "waiting"],
            "routes": {
                "peer": {"host": "example", "terminal": "t1", "box": "xmsg-" + "1" * 32,
                         "role": "reviewer", "account": "claude:alt", "last_error": "previous sync failed"},
                "near": {"host": "local", "terminal": None, "box": "xmsg-" + "2" * 32},
            },
            "cursor": {"peer": 7}, "woken": ["peer:m1"],
        }))
        path.chmod(0o600)
        return path

    def test_rebind_preserves_remote_route_and_project_state(self):
        path = self._seed_rebind_project()
        expected = json.loads(path.read_text())
        route = expected["routes"]["peer"]
        route["terminal"] = "t2"

        self.assertEqual(self.cli("rebind", "peer", "--terminal", "t2", "--host", "example"), route)
        self.assertEqual(self.cli("rebind", "peer", "--terminal", "t2"), route)
        self.assertEqual(json.loads(path.read_text()), expected)

        board = self.cli("board")
        peer = next(member for member in board["members"] if member["name"] == "peer")
        self.assertEqual(peer, {"name": "peer", "host": "example", "terminal": "t2",
                                "role": "reviewer", "account": "claude:alt",
                                "last_error": "previous sync failed", "pending_out": 0})
        self.assertEqual(board["waiting"], ["waiting"])
        status = self.cli("status")
        self.assertEqual(status["members"], ["peer", "near"])
        self.assertEqual(status["cursor"], {"peer": 7})
        self.assertEqual(status["waiting"], ["waiting"])
        self.assertEqual(status["room"], expected["room"])

    def test_rebind_rejects_invalid_requests_without_writing(self):
        path = self._seed_rebind_project()

        def refuse(*args, error):
            before = path.read_bytes()
            self.cli("rebind", *args, error=error)
            self.assertEqual(path.read_bytes(), before)

        refuse("missing", "--terminal", "t2", error="unknown member")
        refuse("near", "--terminal", "t2", error="expected a remote terminal id")
        for terminal in ("", "bad", "t", "T1", "t1\n"):
            with self.subTest(terminal=terminal):
                refuse("peer", "--terminal", terminal, error="expected a remote terminal id")
        refuse("peer", "--terminal", "t2", "--host", "other",
               error="host change requires unregister and register")

        valid = path.read_bytes()
        state = json.loads(valid)
        with self.subTest(route="invalid role"):
            state["routes"]["peer"]["role"] = "invalid"
            path.write_text(json.dumps(state))
            refuse("peer", "--terminal", "t2", error="member peer: invalid stored role")
        path.write_bytes(valid)

        state = json.loads(valid)
        for limits, error in (
            ({"hosts": {"example": {"enabled": False}}}, "host example is disabled"),
            ({"strict_hosts": True}, "unknown host example (strict_hosts is on)"),
        ):
            with self.subTest(limits=limits):
                state["limits"] = limits
                path.write_text(json.dumps(state))
                refuse("peer", "--terminal", "t2", error=error)
        path.write_bytes(valid)

        self.cli("pause")
        refuse("peer", "--terminal", "t2", error="project is paused")
        self.cli("resume")
        self.cli("config", "--deny-host", "example")
        refuse("peer", "--terminal", "t2", error="host example is denied")
        self.cli("config", "--allow-host", "example")
        self.cli("archive")
        refuse("peer", "--terminal", "t2", error="project is archived")

    def test_s32_sync_rejects_readonly_writes_and_never_contacts_denied_hosts(self):
        env, log = self._stage3_env()
        self.cli("init-project", "--expect", "ro")
        ro = self.cli("register", "ro", "--host", "local", "--role", "readonly")
        box = self.root / "alpha" / ro["box"]
        mid = self.cli("send", "--to", "ro", "--message-id", "m1", "--text", "read me")["id"]
        self.cli("sync")
        binding = exchange(box, {})["binding"]
        exchange(box, {"outbox": {
            "w1": dict(binding, kind="note", to="hub", text="forbidden write"),
            "r1": dict(binding, kind="ack", id=mid),
        }})
        self.cli("sync", error="readonly route")
        # The receipt is honoured, the write is neither committed nor silently discarded.
        status = self.cli("status")
        self.assertEqual((status["messages"], status["pending"]), (1, 0))
        self.assertEqual(list(exchange(box, {})["outbox"]), ["w1"])

        remote = self.cli("register", "far", "--host", "gpu", "--terminal", "t9")
        self.assertEqual(remote["host"], "gpu")
        self.cli("config", "--deny-host", "gpu")
        exchange(box, {"received": exchange(box, {})["outbox"]})
        self.cli("sync", error="host gpu is denied", env=env)
        self.cli("send", "--to", "far", "--message-id", "m2", "--text", "x", "--wake",
                 error="host gpu is denied", env=env)
        self.assertEqual(self.cli("status")["messages"], 1)
        self.assertFalse(log.exists(), "denied host was contacted")

    def test_s34_doctor_flags_limit_violations_without_probing_denied(self):
        env, log = self._stage3_env()
        env["HOME"] = str((self.root / "s34-home").resolve())
        Path(env["HOME"]).mkdir()
        repo = (self.root / "s34-repo").resolve()
        repo.mkdir()
        self.run_cli("--repo", str(repo), "--project", "audit", "init", "--expect", "w1", home=env["HOME"])

        def doctor():
            res = subprocess.run([CLI, "doctor", "--repo", str(repo)], env=env,
                                 text=True, capture_output=True, timeout=25)
            self.assertNotIn("Traceback", res.stderr)
            return json.loads(res.stdout)["projects"][0]["issues"]

        pjson = repo / ".xmsg/project.json"

        def write(**changes):
            state = json.loads(pjson.read_text())
            state.update(changes)
            pjson.write_text(json.dumps(state))
            pjson.chmod(0o600)

        def route(host, role="worker"):
            return {"host": host, "box": "xmsg-" + "c" * 32, "terminal": "t1", "role": role}

        write(routes={"a": route("lcdd-master"), "b": route("ro-host"), "c": route("local"),
                      "d": route("local"), "e": route("ro-host", "readonly")},
              limits={"max_total_members": 4,
                      "hosts": {"local": {"max_members": 1}, "ro-host": {"allow_write": False}}})
        issues = "\n".join(doctor())
        for expected in ("member a: host lcdd-master is denied",
                         "member b: role worker is not allowed on read-only host ro-host",
                         "host local is over capacity (2/1)",
                         "project is over capacity (5/4)"):
            self.assertIn(expected, issues)
        self.assertNotIn("member e: role", issues)
        probes = log.read_text()
        self.assertIn("ro-host", probes)
        self.assertNotIn("lcdd-master", probes)

        log.unlink()
        write(limits={"oops": 1})
        self.assertIn("invalid limits", "\n".join(doctor()))
        self.assertFalse(log.exists(), "probed remotes with unreadable limits")

    def test_s34_limits_are_isolated_per_project(self):
        home = (self.root / "iso-home").resolve()
        home.mkdir()
        repos = {}
        for slug in ("one", "two"):
            repo = repos[slug] = (self.root / f"iso-{slug}").resolve()
            repo.mkdir()
            self.run_cli("--repo", str(repo), "--project", slug, "init", "--expect", "w1", home=home)
        self.run_cli("--repo", str(repos["one"]), "config", "--host-cap", "local:1", "--deny-host", "gpu", home=home)
        for slug, repo in repos.items():
            self.run_cli("--repo", str(repo), "register", "w1", "--host", "local", home=home)
        self.run_cli("--repo", str(repos["one"]), "register", "w2", "--host", "local", home=home, error="full")
        self.run_cli("--repo", str(repos["two"]), "register", "w2", "--host", "local", home=home)
        self.run_cli("--repo", str(repos["two"]), "register", "g", "--host", "gpu", home=home)
        boards = {slug: self.run_cli("--repo", str(repo), "board", home=home) for slug, repo in repos.items()}
        self.assertEqual(boards["one"]["limits"]["hosts"]["local"]["max_members"], 1)
        self.assertEqual(boards["two"]["limits"]["hosts"]["local"]["max_members"], 4)
        self.assertEqual(boards["two"]["limits"]["denied_hosts"], ["lcdd-master"])
        self.assertNotIn("limits", json.loads((repos["two"] / ".xmsg/project.json").read_text()))

    def test_s32_host_flipped_to_readonly_blocks_existing_worker_writes(self):
        self.cli("init-project", "--expect", "w1")
        route = self.cli("register", "w1", "--host", "local")
        box = self.root / "alpha" / route["box"]
        self.cli("sync")
        self.cli("config", "--host-cap", "local:4:ro")
        exchange(box, {"outbox": {"n1": dict(exchange(box, {})["binding"], kind="note", to="hub", text="late write")}})
        self.cli("sync", error="1 outbox write(s) rejected")
        self.assertEqual(self.cli("status")["messages"], 0)
        self.assertEqual(list(exchange(box, {})["outbox"]), ["n1"])
        # Restoring write access delivers the held event.
        self.cli("config", "--host-cap", "local:4:rw")
        self.cli("sync")
        self.assertEqual(self.cli("status")["messages"], 1)

    def test_s34_doctor_mem_skips_disabled_hosts(self):
        from types import SimpleNamespace
        from xmsg_doctor import run_doctor

        self.cli("init-project", "--expect", "w1")
        self._edit_state(lambda st: st.update(limits={"hosts": {"lcdd-server": {"enabled": False}}}))
        probed = []

        def fake_invoke(cmd, limit=None):
            if cmd[:2] == ["hc", "exec"]:
                probed.append(cmd[cmd.index("--on") + 1])
                return b"1 1 0.1 v24.1.0 1\n"
            return b""

        args = SimpleNamespace(repo=None, project="alpha", root=self.root, local_only=False, mem=True)
        with patch.dict(os.environ, {"HOME": str(self.root.resolve()), "HERDR_XMSG_MEM_HOSTS": ""}):
            report, _code = run_doctor(args, invoke_fn=fake_invoke, deadline=time.monotonic() + 10)
        self.assertEqual(sorted(probed), ["lcdd-ai-master", "lcdd-local"])
        self.assertIn("lcdd-server", report["mem"]["skipped_hosts"])

    def test_s32_invalid_persisted_role_or_account_fails_closed(self):
        env, log = self._stage3_env()
        self.cli("init-project", "--expect", "w1")
        route = self.cli("register", "w1", "--host", "local")
        box = self.root / "alpha" / route["box"]
        self.cli("sync")
        exchange(box, {"outbox": {"n1": dict(exchange(box, {})["binding"], kind="note", to="hub", text="typo write")}})
        for field, value in (("role", "readOnly"), ("role", ""), ("role", 123), ("role", None),
                             ("account", "nocolon"), ("account", 7), ("account", "")):
            with self.subTest(field=field, value=value):
                self._edit_state(lambda st: st["routes"]["w1"].update({"role": "worker", "account": None, field: value}))
                self.cli("sync", error=f"invalid stored {field}")
                self.assertEqual(self.cli("status")["messages"], 0)
                self.assertEqual(list(exchange(box, {})["outbox"]), ["n1"])
                self.cli("register", "w1", "--host", "local", error=f"invalid stored {field}")

        # Wake is transport to that member; a remote route with a bad role is never contacted.
        self.cli("register", "far", "--host", "gpu", "--terminal", "t9")
        self._edit_state(lambda st: st["routes"]["far"].update(role="admin"))
        self.cli("send", "--to", "far", "--message-id", "m1", "--text", "x", "--wake",
                 error="invalid stored role", env=env)
        self.cli("sync", error="invalid stored role", env=env)
        self.assertFalse(log.exists(), "member with an invalid route was contacted")
        self.assertEqual(self.cli("status")["messages"], 0)

        res = subprocess.run([CLI, "--root", self.root, "--project", "alpha", "doctor"], env=env,
                             text=True, capture_output=True, timeout=25)
        issues = "\n".join(json.loads(res.stdout)["projects"][0]["issues"])
        self.assertIn("member w1: invalid stored account", issues)
        self.assertIn("member far: invalid stored role", issues)
        self.assertNotIn("herdr-xmsg-peer", log.read_text() if log.exists() else "")

        # Missing keys are the legacy writable worker, and unregister clears a bad route.
        self.cli("unregister", "--name", "far")
        self._edit_state(lambda st: [st["routes"]["w1"].pop(k, None) for k in ("role", "account")])
        self.cli("sync")
        self.assertEqual(self.cli("status")["messages"], 1)

    def test_s34_doctor_mem_applies_admission_rules_and_aborts_on_invalid_limits(self):
        from types import SimpleNamespace
        from xmsg_doctor import run_doctor

        self.cli("init-project", "--expect", "w1")
        probed = []

        def fake_invoke(cmd, limit=None):
            if cmd[:2] == ["hc", "exec"]:
                probed.append(cmd[cmd.index("--on") + 1])
                return b"1 1 0.1 v24.1.0 1\n"
            return b""

        def mem(limits):
            probed.clear()
            self._edit_state(lambda st: st.update(limits=limits))
            args = SimpleNamespace(repo=None, project="alpha", root=self.root, local_only=False, mem=True)
            with patch.dict(os.environ, {"HOME": str(self.root.resolve()), "HERDR_XMSG_MEM_HOSTS": ""}):
                report, _code = run_doctor(args, invoke_fn=fake_invoke, deadline=time.monotonic() + 10)
            return report["mem"]

        strict = mem({"strict_hosts": True, "hosts": {"lcdd-local": {}}})
        self.assertEqual(probed, ["lcdd-local"])
        self.assertLessEqual({"lcdd-ai-master", "lcdd-server", "lcdd-master"}, set(strict["skipped_hosts"]))

        for bad in ({"strict_hosts": "yes"}, {"oops": 1}, {"denied_hosts": "lcdd-server"}):
            with self.subTest(bad=bad):
                report = mem(bad)
                self.assertEqual((probed, report["remotes"]), ([], []))
                self.assertIn("invalid limits", report["error"])

        (self.root / "alpha/project.json").write_text("{not json")
        probed.clear()
        args = SimpleNamespace(repo=None, project="alpha", root=self.root, local_only=False, mem=True)
        with patch.dict(os.environ, {"HOME": str(self.root.resolve())}):
            report, _code = run_doctor(args, invoke_fn=fake_invoke, deadline=time.monotonic() + 10)
        self.assertEqual(probed, [])
        self.assertIn("alpha", report["mem"]["error"])

if __name__ == "__main__":
    unittest.main()
