"""Run with python3 -B -m unittest -v test_xmsg in this directory."""
import contextlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import xmsg_spaces
from xmsg_store import merge_limits
from mailbox_io import discover_box, exchange, format_handoff_text, mailbox

CLI = Path(__file__).with_name("herdr-xmsg")
PEER_CLI = Path(__file__).with_name("peer_cli.py")


class ProjectTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.project = "alpha"
        # A test watcher must never take, or wait on, the real account's single-watcher lock.
        state_dir = patch.dict(os.environ, {"HERDR_XMSG_STATE_DIR": str(self.root / "watch-state")})
        state_dir.start()
        self.addCleanup(state_dir.stop)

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

    def _wake_project(self, names=("peer",)):
        project = runpy.run_path(str(CLI))["Project"](self.root)
        pol = {"wake_enabled": True, "wake_cooldown_s": 0}
        project.state = {"room": "demo", "woken": [], "policy": pol}
        project.routes = project.state["routes"] = {name: {"host": "example", "terminal": f"t-{name}"} for name in names}
        project.history = lambda: None  # no room log behind this fake project
        sent, probed = [], []

        def wake(*probes, mids=("m1",), failure=None, during=None, clock_fn=time.time,
                 output=b'{"started": true, "turn": 2}'):
            replies = list(probes)

            def fake_invoke(command, **kwargs):
                saved = json.loads(project.path.read_text())
                sent.append((command, {key: entry["state"] for key, entry in saved["wake_state"].items()}))
                if during:
                    during(saved)
                    project.path.write_text(json.dumps(saved))
                if failure:
                    raise failure
                return output

            def look(address):
                probed.append(address)
                return replies.pop(0) if replies else self._probe()

            with patch.dict(project._maybe_wake.__globals__, {"invoke": fake_invoke}):
                due = project._maybe_wake({name: list(mids) for name in names}, pol)
                project.deliver_wakes(due, probe_fn=look, sleep_fn=lambda seconds: None, clock_fn=clock_fn)

        def entry(mid="m1", name="peer"):
            got = project.state["wake_state"].get(f"{name}:{mid}")
            return got and (got["state"], got["attempts"], got["reason"])

        wake.probed = probed
        return project, wake, entry, sent

    @staticmethod
    def _probe(status="idle", turn=1, state="live", front="claude"):
        return {"state": state, "status": {"state": status}, "turn": turn,
                "foreground": {"pid": 1, "name": front, "argv": [front], "cwd": "/w"}}

    def test_a_target_behind_another_program_is_not_typed_at(self):
        project, wake, entry, sent = self._wake_project()
        behind = self._probe(front="oms")
        wake(behind, behind)
        self.assertEqual((sent, entry()), ([], ("not_sent", 1, "mux_target")))

    def test_a_pointer_that_started_no_turn_is_never_retried(self):
        project, wake, entry, sent = self._wake_project()
        wake(output=b'{"started": false, "turn": 1}')
        self.assertEqual((len(sent), entry()), (1, ("misrouted", 1, "misrouted")))
        self.assertNotIn("peer:m1", project.state["woken"])
        project.state["wake_state"]["peer:m1"]["last_ts"] -= 100000
        wake()
        self.assertEqual((len(sent), entry()), (1, ("misrouted", 1, "misrouted")))

    def test_what_a_misrouted_pointer_covered_is_not_typed_either(self):
        project, wake, entry, sent = self._wake_project()
        wake(mids=("m1", "m2"), output=b"")
        wake(mids=())
        self.assertEqual((len(sent), entry("m1")[0], entry("m2")[0]), (1, "misrouted", "misrouted"))

    def test_k8_resting_session_gets_one_pointer_claimed_before_the_send(self):
        for status, head in (("idle", ["hc", "send", "--json", "--if", "idle"]), ("done", ["hc", "send", "--json"])):
            with self.subTest(status=status):
                project, wake, entry, sent = self._wake_project()
                wake(self._probe(status), self._probe(status))
                self.assertEqual(sent, [(head + ["example/t-peer", f"xmsg {self.root.name} m1"], {"peer:m1": "inflight"})])
                self.assertEqual(entry(), ("sent", 1, ""))
                self.assertEqual(project.state["woken"], ["peer:m1"])

    def test_k8_busy_or_blocked_keeps_the_message_for_a_later_try(self):
        project, wake, entry, sent = self._wake_project()
        wake(self._probe("done"), self._probe("working"))
        self.assertEqual((entry(), sent, project.state["woken"]), (("not_sent", 1, "busy"), [], []))
        wake(mids=())  # still inside the 5 minute step: no probe
        project.state["wake_state"]["peer:m1"]["last_ts"] -= 301
        wake(self._probe("blocked"), self._probe("blocked"), mids=())
        self.assertEqual(entry(), ("not_sent", 2, "blocked_or_gone"))
        project.state["wake_state"]["peer:m1"]["last_ts"] -= 901
        wake(self._probe(), self._probe(), mids=())
        self.assertEqual((entry(), len(sent), project.state["woken"]), (("sent", 3, ""), 1, ["peer:m1"]))

    def test_k8_three_non_sends_end_the_retries(self):
        project, wake, entry, sent = self._wake_project()
        for _ in range(3):
            wake(self._probe("working"), self._probe("working"))
            project.state["wake_state"]["peer:m1"]["last_ts"] -= 901
        wake(mids=())
        self.assertEqual((entry(), sent), (("not_sent", 3, "busy"), []))

    def test_k8_a_timeout_is_unknown_and_never_resent(self):
        project, wake, entry, sent = self._wake_project()
        wake(self._probe(), self._probe(), failure=TimeoutError("hc timed out"))
        self.assertEqual((entry(), project.state["woken"]), (("unknown", 1, "timeout"), []))
        project.state["wake_state"]["peer:m1"]["last_ts"] -= 3600
        wake()
        self.assertEqual(len(sent), 1)

    def test_k8_a_status_mismatch_exit_is_not_sent(self):
        project, wake, entry, _sent = self._wake_project()
        wake(self._probe(), self._probe(), failure=subprocess.CalledProcessError(10, "hc"))
        self.assertEqual((entry(), project.state["woken"]), (("not_sent", 1, "busy"), []))

    def test_k8_a_received_message_and_a_denied_host_are_left_alone(self):
        project, wake, entry, sent = self._wake_project()
        project.state["view"] = {"messages": {"m1": {"pending_for": []}}}
        wake()
        self.assertEqual((entry(), sent), (None, []))
        project.routes["peer"]["host"] = "lcdd-master"
        project.state["limits"] = {"denied_hosts": ["lcdd-master"]}
        wake(mids=("m2",))
        self.assertEqual((entry("m2"), sent), (("pending", 0, ""), []))

    def test_k8_relay_tasks_are_left_to_the_bridge(self):
        project, wake, entry, sent = self._wake_project()
        project.state["view"] = {"messages": {"m1": {"pending_for": ["peer"], "text": "Relay task t0af\nrepo: a/b"}}}
        wake()
        self.assertEqual((entry(), sent), (None, []))

    def test_k8_a_later_target_is_judged_when_its_turn_comes(self):
        def received(state):
            state["view"] = {"messages": {"m1": {"pending_for": ["peer"]}}}

        def disabled(state):
            state["policy"]["wake_enabled"] = False

        def removed(state):
            del state["routes"]["zed"]

        for change in (received, disabled, removed):
            with self.subTest(change=change.__name__):
                project, wake, _entry, sent = self._wake_project(("peer", "zed"))
                wake(during=change)
                self.assertEqual((len(sent), set(wake.probed)), (1, {"example/t-peer"}))

    def test_k8_the_outcome_keeps_later_arrivals_and_survives_a_removed_route(self):
        def arrives(state):
            state["wake_state"]["peer:m9"] = dict(state["wake_state"]["peer:m1"], state="pending", attempts=0)

        def removed(state):
            del state["routes"]["peer"]

        project, wake, entry, _sent = self._wake_project()
        wake(mids=("m0", "m1"), during=arrives)
        self.assertEqual((entry("m0"), entry("m1")[0], entry("m9")[0]), (None, "sent", "pending"))
        project, wake, entry, _sent = self._wake_project()
        wake(during=removed)
        self.assertEqual(json.loads(project.path.read_text())["wake_state"]["peer:m1"]["state"], "sent")

    def test_k8_the_outcome_is_stamped_when_the_send_returns(self):
        project, wake, _entry, _sent = self._wake_project()
        start = time.time()
        elapsed = [0]
        wake(during=lambda state: elapsed.__setitem__(0, 70), clock_fn=lambda: start + elapsed[0])
        self.assertEqual((project.state["wake_state"]["peer:m1"]["last_ts"], project.routes["peer"]["last_wake_ts"]),
                         (start + 70, start + 70))

    def test_k8_watch_looks_and_types_only_after_the_project_lock_is_released(self):
        self.cli("init-project", "--expect", "w1")
        ns = runpy.run_path(str(CLI))
        folder = self.root / "alpha"
        path = ns["Project"](folder).path
        state = json.loads(path.read_text())
        state.update(routes={"w1": {"host": "example", "terminal": "t5"}}, policy={"wake_enabled": True},
                     wake_state={"w1:m1": {"state": "pending", "attempts": 0, "last_ts": 0, "base_turn": None, "reason": ""}})
        path.write_text(json.dumps(state))
        free = []

        def fake_sync(project, *, allow_wake):
            project.wake_jobs = ["w1"]
            return {}

        def fake_invoke(command, **kwargs):
            if command[0] != "hc":
                return real_invoke(command, **kwargs)
            fd = os.open(folder / "lock", os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises while the watcher still holds it
                free.append(command[1])
            finally:
                os.close(fd)
            return json.dumps(self._probe())

        real_invoke = ns["run_watch"].__globals__["invoke"]
        args = SimpleNamespace(repo=None, project="alpha", root=self.root, once=True)
        with patch.object(ns["Project"], "sync_all", fake_sync), \
                patch.dict(ns["run_watch"].__globals__, {"invoke": fake_invoke}):
            ns["run_watch"](args)
        self.assertEqual(free, ["get", "get", "send"])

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
        mock_invoke = unittest.mock.Mock(return_value=b'{"started": true, "turn": 2}')
        look = self._probe()

        def wake(delivered, pol):
            project.state["policy"] = pol
            project.deliver_wakes(project._maybe_wake(delivered, pol), probe_fn=lambda address: look,
                                  sleep_fn=lambda seconds: None)
        with patch.dict(project._maybe_wake.__globals__, {"invoke": mock_invoke}), \
                patch.object(project, "history"):  # the wake recheck only; history() is tested for real below
            # P1 regression: broadcast msg-1 to 2 peers wakes BOTH without peer-1 starving peer-2.
            wake({"remote1": ["msg-1"], "remote2": ["msg-1"]}, project.policy())
            self.assertEqual(mock_invoke.call_count, 2)
            self.assertEqual([c.args[0] for c in mock_invoke.call_args_list], [
                ["hc", "send", "--json", "--if", "idle", "lcdd-server/t9", "xmsg p-act msg-1"],
                ["hc", "send", "--json", "--if", "idle", "lcdd-local/t4", "xmsg p-act msg-1"],
            ])
            saved = json.loads((r_active / ".xmsg/project.json").read_text())
            self.assertIn("remote1:msg-1", saved["woken"])
            self.assertIn("remote2:msg-1", saved["woken"])
            self.assertIn("last_wake_ts", saved["routes"]["remote1"])
            self.assertIn("last_wake_ts", saved["routes"]["remote2"])
            # Repeating same msg-1 suppresses both; new msg-2 within cooldown is suppressed.
            wake({"remote1": ["msg-1", "msg-2"], "remote2": ["msg-1"]}, project.policy())
            self.assertEqual(mock_invoke.call_count, 2)
            # After cooldown expires on remote1 only, remote1 wakes for msg-2 while remote2 stays quiet.
            project.routes["remote1"]["last_wake_ts"] -= 61
            wake({"remote1": ["msg-2"], "remote2": ["msg-2"]}, project.policy())
            self.assertEqual(mock_invoke.call_count, 3)
            self.assertEqual(mock_invoke.call_args.args[0],
                             ["hc", "send", "--json", "--if", "idle", "lcdd-server/t9", "xmsg p-act msg-2"])
            # Legacy bare mid compatibility: existing bare mid in woken is still respected.
            project.state["woken"].append("legacy-mid")
            project.routes["remote1"]["last_wake_ts"] -= 61
            wake({"remote1": ["legacy-mid"]}, project.policy())
            self.assertEqual(mock_invoke.call_count, 3)
            # Bounded woken list: stays <= MAX_WOKEN (512).
            project.state["woken"] = [f"remote1:old-{i}" for i in range(600)]
            project.routes["remote1"]["last_wake_ts"] -= 61
            wake({"remote1": ["msg-bound"]}, project.policy())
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
        self.assertEqual(rep["mem"]["skipped_hosts"], [])

        # Remote mem probe via mock invoke_fn: probes the 4 Linux hosts; a host the project denies is never touched.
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
        self.assertEqual(sorted(probed), ["lcdd-ai-master", "lcdd-local", "lcdd-master", "lcdd-server"])
        self.run_cli("--repo", str(repo), "config", "--deny-host", "lcdd-master", home=home)
        probed.clear()
        os.environ["HOME"] = str(home)
        try:
            run_doctor(args, invoke_fn=fake_invoke, deadline=time.monotonic() + 10)
        finally:
            if old_home is not None:
                os.environ["HOME"] = old_home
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
            "denied_hosts": [],
            "hosts": {"local": {"max_members": 4, "allow_write": True, "enabled": True}},
        })
        merged = merge_limits({"default_host_cap": 3, "hosts": {"gpu": {"allow_write": False}}})
        self.assertEqual(merged["hosts"]["gpu"], {"max_members": 3, "allow_write": False, "enabled": True})
        self.assertEqual(merged["hosts"]["local"]["max_members"], 4)
        merged["denied_hosts"].append("x")
        self.assertEqual(DEFAULT_LIMITS["denied_hosts"], [])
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
        self.assertNotIn("lcdd-master", slots)

    def test_s32_register_fail_closed_config_and_unregister(self):
        env, _log = self._stage3_env()

        def reg(name, host, *extra, **kw):
            return self.cli("register", name, "--host", host, *extra, env=env, **kw)

        self.cli("init-project", "--expect", "a", "b")
        self.cli("config", "--deny-host", "lcdd-master")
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
              limits={"max_total_members": 4, "denied_hosts": ["lcdd-master"],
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
        self.assertEqual(boards["two"]["limits"]["denied_hosts"], [])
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
        self.assertEqual(sorted(probed), ["lcdd-ai-master", "lcdd-local", "lcdd-master"])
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

    def _space_env(self, terminals):
        """A fake `hc` over a JSON world: ls (no labels), get (labels), exec (run here with HOME per host)."""
        bin_dir = (self.root / "space-bin").resolve()
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "world.json").write_text(json.dumps(terminals))
        fake = bin_dir / "hc"
        fake.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
here = Path(sys.argv[0]).parent
world = json.loads((here / "world.json").read_text())
a = sys.argv[1:]
with (here / "hc.log").open("a") as log:
    log.write(json.dumps(a[:4]) + "\\n")
if a[0] == "get" and (here / ("noget-" + a[1].replace("/", "-"))).exists():
    sys.exit(1)
if a[:2] == ["ls", "--json"]:
    print(json.dumps([{k: v for k, v in t.items() if k != "labels"} for t in world]))
elif a[0] == "get":
    t = next(t for t in world if t["address"] == a[1])
    if t.get("labels") is None:
        sys.exit(1)
    print(json.dumps(t))
elif a[0] == "exec":
    host = a[a.index("--on") + 1]
    if (here / "during-pack").exists() and "pack" in a:
        import subprocess
        subprocess.run(json.loads((here / "during-pack").read_text()), check=True, capture_output=True)
    if (here / ("down-" + host)).exists():
        sys.exit(1)
    if (here / "lose-take").exists() and "take" in a:  # the receiver writes, the answer never arrives
        import subprocess
        cmd = a[a.index("--") + 1:]
        subprocess.run([sys.executable, *cmd[1:]], input=sys.stdin.buffer.read(), capture_output=True, check=True,
                       env=dict(os.environ, HOME=str(here.parent / ("home-" + host))))
        sys.exit(0)
    if (here / "hang").exists():
        import time
        (here / "hang.pid").write_text(str(os.getpid()))
        time.sleep(60)
    cmd = a[a.index("--") + 1:]
    os.execvpe(sys.executable, [sys.executable, *cmd[1:]], dict(os.environ, HOME=str(here.parent / ("home-" + host))))
else:
    sys.exit(9)
""")
        fake.chmod(0o700)
        return dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}"), bin_dir

    def test_space_discovery_uses_the_own_label_then_live_parents(self):
        sp1, sp2 = "sp" + "1" * 32, "sp" + "2" * 32

        def term(address, space=None, parent=None, where="Proj / 1", **extra):
            labels = {"herdr.space": space, "where": where} if space else {}
            return {"address": address, "state": "live", "parent": parent, "where": where, "cwd": "/home/u/PROject/x",
                    "labels": labels, **extra}

        env, _ = self._space_env([
            term("gpu/t1", sp1), term("gpu/t2", parent="t1"), term("gpu/t3", sp2, "t1"),
            term("gpu/t4", parent="t3"), term("gpu/t5", parent="t99"), term("gpu/t6", parent="t7"),
            term("gpu/t7", parent="t6"), term("gpu/t8", labels=None), term("gpu/t9"),
            term("t1", sp1, where="Proj / 2"), {"address": "gpu/t10", "state": "finished"},
        ])
        out = self.cli("space-discover", env=env)
        rows = {(r["host"], r["space"]): r for r in out["spaces"]}
        self.assertEqual(sorted(rows), [("gpu", sp1), ("gpu", sp2), ("local", sp1)])  # same name, never merged
        self.assertEqual((rows["gpu", sp1]["terminals"], rows["gpu", sp1]["inherited"]), (2, 1))
        self.assertEqual((rows["gpu", sp2]["terminals"], rows["gpu", sp2]["inherited"]), (2, 1))  # own label wins
        self.assertEqual(rows["gpu", sp1]["roots"], [{"address": "gpu/t1", "agent": None, "repo_hint": "~/PROject/x"}])
        self.assertEqual({u["address"]: u["reason"] for u in out["unresolved"]}, {
            "gpu/t5": "parent_not_live", "gpu/t6": "cycle", "gpu/t7": "cycle", "gpu/t8": "get_failed", "gpu/t9": "no_label"})
        self.assertEqual([r["host"] for r in self.cli("space-discover", "--host", "local", env=env)["spaces"]], ["local"])
        self.assertEqual(self.cli("space-discover", "--name", "nothing", env=env)["spaces"], [])

    def test_space_bind_is_explicit_exclusive_and_leaves_the_board_alone(self):
        space, other = "sp" + "a" * 32, "sp" + "b" * 32
        env, _ = self._space_env([{"address": "gpu/t1", "state": "live", "parent": None, "where": "Proj / 1",
                                   "labels": {"herdr.space": space}},
                                  {"address": "gpu/t2", "state": "live", "parent": None, "where": "Q / 1",
                                   "labels": {"herdr.space": other}}])
        self.cli("init-project", "--expect", "w1")
        self.cli("register", "w1", "--host", "gpu", "--terminal", "t1", env=env)
        before = self.cli("board")
        bind = ("space-bind", "--host", "gpu", "--space", space, "--repo", "~/repo", "--mac-repo", "~/clone")
        row = self.cli(*bind, env=env)
        self.assertEqual(row, {"host": "gpu", "space": space, "label": "Proj", "repo": "~/repo", "mac_repo": "~/clone"})
        self.assertEqual(self.cli(*bind, env=env), row)
        self.assertEqual(self.cli("space-bind", "--host", "gpu", "--space", space, env=env), row)
        self.assertEqual(self.cli("board"), before)
        self.assertEqual(json.loads((self.root / "alpha/project.json").read_text())["v"], 2)
        self.cli("space-bind", "--host", "gpu", "--space", space, "--repo", "~/elsewhere", env=env, error="binding conflict")
        for bad, message in ((("--space", "Proj"), "invalid space id"), (("--space", "sp" + "c" * 32), "no live terminal"),
                             (("--space", other, "--repo", "~/a/../b"), "contain no '..'"),
                             (("--space", other, "--repo", "relative"), "must start with")):
            self.cli("space-bind", "--host", "gpu", *bad, env=env, error=message)
        row = next(r for r in self.cli("space-discover", env=env)["spaces"] if r["space"] == space)
        self.assertEqual((row["project"], row["registered"]), ("alpha", ["w1"]))

        self.project = "beta"
        self.cli("init-project", "--expect", "w1")
        self.cli("space-bind", "--host", "gpu", "--space", space, env=env, error="already bound to project alpha")
        self.cli("config", "--deny-host", "gpu")
        self.cli("space-bind", "--host", "gpu", "--space", other, env=env, error="denied")
        self.cli("config", "--allow-host", "gpu")
        (self.root / "alpha/project.json").write_text("{not json")
        self.cli("space-bind", "--host", "gpu", "--space", other, env=env, error="unreadable project(s)")
        self.assertEqual(self.cli("space-discover", env=env)["unreadable_projects"], ["(project list)"])
        self.cli("space-unbind", "--host", "gpu", "--space", other, error="unknown binding")

    def test_space_unbind_keeps_members_and_archived_projects_are_frozen(self):
        space = "sp" + "a" * 32
        env, _ = self._space_env([{"address": "gpu/t1", "state": "live", "parent": None, "where": "Proj / 1",
                                   "labels": {"herdr.space": space}}])
        self.cli("init-project", "--expect", "w1")
        self.cli("register", "w1", "--host", "gpu", "--terminal", "t1", env=env)
        self.cli("space-bind", "--host", "gpu", "--space", space, env=env)
        self.cli("space-unbind", "--host", "gpu", "--space", space)
        self.assertEqual(self.cli("status")["members"], ["w1"])
        self.cli("archive")
        self.cli("space-bind", "--host", "gpu", "--space", space, env=env, error="archived")


    def test_sync_plan_compares_committed_work_and_changes_nothing(self):
        base = self.root.resolve()
        env, bin_dir = self._space_env([])
        git_env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@e", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")

        def git(repo, *args):
            return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True,
                                  env=git_env).stdout.strip()

        def commit(repo, name, data, message="c"):
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", message)

        def pair(name, url="https://user:token-secret@example.org/o/r.git"):
            server = base / "home-gpu" / name
            server.mkdir(parents=True)
            git(server, "init", "-qb", "main")
            commit(server, "a.txt", b"a")
            mac = base / f"mac-{name}"
            subprocess.run(["git", "clone", "-q", server, mac], check=True, env=git_env)
            git(server, "remote", "add", "origin", url)
            git(mac, "remote", "set-url", "origin", "git@example.org:o/r")
            return server, mac

        names = ("same", "server", "mac", "diverged", "unknown", "dirty", "detached", "origin", "samples")
        repos = {name: pair(name, *(["https://example.org/other/r"] if name == "origin" else [])) for name in names}
        commit(repos["server"][0], "tests/fixtures/toy.txt", b"toy")
        commit(repos["mac"][1], "b.txt", b"b")
        commit(repos["diverged"][0], "s.txt", b"s")
        commit(repos["diverged"][1], "m.txt", b"m")
        git(repos["diverged"][1], "fetch", "-q", repos["diverged"][0])
        commit(repos["unknown"][0], "s.txt", b"s")
        commit(repos["unknown"][1], "m.txt", b"m")
        commit(repos["dirty"][0], "b.txt", b"b")
        (repos["dirty"][1] / "a.txt").write_text("edited")
        git(repos["detached"][1], "checkout", "-q", "--detach")
        commit(repos["origin"][0], "b.txt", b"b")
        big = repos["samples"][0]
        (big / "samples").mkdir()
        (big / "samples/link").symlink_to("../a.txt")
        (big / "samples/big.bin").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
        commit(big, "samples/pointer", b"version https://git-lfs.github.com/spec/v1\n")

        self.cli("init-project", "--expect", "w1")
        rows = [{"host": "gpu", "space": "sp" + f"{i:032x}", "label": name, "repo": f"~/{name}",
                 "mac_repo": str(repos[name][1])} for i, name in enumerate(names)]
        rows.append(dict(rows[0], space="sp" + "f" * 32, label="unbound", mac_repo=None))
        self._edit_state(lambda st: st.update(spaces=rows))

        def snapshot():
            return [(git(r, "rev-parse", "HEAD"), git(r, "status", "--porcelain"), (r / ".git/index").read_bytes(),
                     (r / ".git/FETCH_HEAD").exists()) for two in repos.values() for r in two]

        before = snapshot()
        out = self.cli("sync-plan", "--manifest", env=env)
        self.assertNotIn("token-secret", json.dumps(out))
        self.assertNotIn("example.org", json.dumps(out))
        got = {e["label"]: e for e in out["spaces"]}
        self.assertEqual({k: v["state"] for k, v in got.items()}, {
            "same": "same", "server": "server_ahead", "mac": "mac_ahead", "diverged": "diverged", "unknown": "unknown",
            "dirty": "server_ahead", "detached": "same", "origin": "server_ahead", "samples": "server_ahead",
            "unbound": "unbound_repo"})
        self.assertEqual([k for k, v in got.items() if v["eligible"]], ["server", "mac"])
        self.assertEqual(got["dirty"]["reasons"], ["mac_dirty"])
        self.assertEqual(got["dirty"]["untracked"], {"server": 0, "mac": 0})  # the older key stays
        self.assertIn("branch_mismatch", got["detached"]["reasons"])
        self.assertEqual(got["origin"]["reasons"], ["other_origin"])
        self.assertEqual(got["samples"]["reasons"], ["sample_file_too_big", "sample_lfs_pointer", "sample_symlink"])
        self.assertEqual(got["server"]["samples"]["manifest"], [
            {"path": "tests/fixtures/toy.txt", "bytes": 3, "sha256": hashlib.sha256(b"toy").hexdigest()}])
        self.assertEqual(snapshot(), before)

        for i in range(5):
            commit(repos["samples"][0], f"samples/part{i}", bytes([i]) * (2 * 1024 * 1024))
        entry = next(e for e in self.cli("sync-plan", env=env)["spaces"] if e["label"] == "samples")
        self.assertIn("sample_total_too_big", entry["reasons"])
        self.assertNotIn("manifest", entry["samples"])

        # An unreachable host fails the run but keeps the other answers; a denied host is never contacted.
        self._edit_state(lambda st: st["spaces"][1].update(host="down"))
        (bin_dir / "down-down").touch()
        res = subprocess.run([CLI, "--root", self.root, "--project", self.project, "sync-plan"], env=env,
                             capture_output=True, text=True, timeout=25)
        self.assertEqual(res.returncode, 1, res.stderr)
        got = {e["label"]: e for e in json.loads(res.stdout)["spaces"]}
        self.assertEqual((got["server"]["reasons"], got["mac"]["state"]), (["server:unreachable"], "mac_ahead"))
        self.cli("config", "--deny-host", "down")
        (bin_dir / "hc.log").write_text("")
        out = self.cli("sync-plan", "--host", "down", env=env)
        self.assertEqual((out["spaces"][0]["state"], (bin_dir / "hc.log").read_text()), ("blocked", ""))

    def test_sync_status_keeps_messages_and_code_apart_and_local_only_contacts_no_remote(self):
        space = "sp" + "a" * 32
        env, bin_dir = self._space_env([{"address": "gpu/t1", "state": "live", "parent": None, "where": "Proj / 1",
                                         "labels": {"herdr.space": space}}])
        self.cli("init-project", "--expect", "w1")
        self.cli("register", "w1", "--host", "gpu", "--terminal", "t1", env=env)
        self.cli("space-bind", "--host", "gpu", "--space", space, env=env)
        self.cli("send", "--to", "w1", "--message-id", "m1", "--text", "hi")
        out = self.cli("sync-status", env=env)
        self.assertEqual((out["messages"]["pending"], out["messages"]["members"][0]["pending_out"]), (1, 1))
        row = out["spaces"][0]
        self.assertEqual((row["live"], row["main_registered"], row["code"]["state"]), (True, True, "unbound_repo"))
        self.assertNotIn("synced", json.dumps(out))
        (bin_dir / "hc.log").write_text("")
        row = self.cli("sync-status", "--local-only", env=env)["spaces"][0]
        self.assertEqual((row["live"], row["code"]["state"]), (None, "skipped"))
        self.assertEqual((bin_dir / "hc.log").read_text(), "")


    def test_sync_status_never_contacts_a_blocked_host_and_marks_only_the_failed_one_unknown(self):
        space, other = "sp" + "a" * 32, "sp" + "b" * 32

        def term(address, sp):
            return {"address": address, "state": "live", "parent": None, "where": "P / 1", "labels": {"herdr.space": sp}}

        env, bin_dir = self._space_env([term("gpu/t1", space), term("cpu/t1", other)])
        self.cli("init-project", "--expect", "w1")
        for host, sp in (("gpu", space), ("cpu", other)):
            self.cli("space-bind", "--host", host, "--space", sp, env=env)

        def status(code=0):
            (bin_dir / "hc.log").write_text("")
            res = subprocess.run([CLI, "--root", self.root, "--project", self.project, "sync-status"], env=env,
                                 capture_output=True, text=True, timeout=25)
            self.assertEqual(res.returncode, code, res.stderr)
            rows = {r["host"]: r for r in json.loads(res.stdout)["spaces"]}
            return rows, (bin_dir / "hc.log").read_text()

        (bin_dir / "noget-gpu-t1").touch()
        rows, _ = status(1)
        self.assertEqual((rows["gpu"]["live"], rows["gpu"]["main_registered"]), (None, None))
        self.assertEqual((rows["cpu"]["live"], rows["cpu"]["main_registered"]), (True, False))
        (bin_dir / "noget-gpu-t1").unlink()

        for limits in ({"denied_hosts": ["gpu"]}, {"hosts": {"gpu": {"enabled": False}}},
                       {"strict_hosts": True, "hosts": {"cpu": {}}}):
            self._edit_state(lambda st: st.update(limits=limits))
            rows, log = status()
            self.assertEqual((rows["gpu"]["live"], rows["gpu"]["main_registered"], rows["gpu"]["code"]["state"]),
                             (None, None, "blocked"), limits)
            self.assertNotIn("gpu", log, limits)
            self.assertTrue(rows["cpu"]["live"], limits)

    def test_sync_plan_does_not_trust_moved_heads_or_odd_answers(self):
        limits = merge_limits(None)
        row = {"host": "gpu", "space": "sp" + "a" * 32, "label": "p", "repo": "~/r", "mac_repo": "~/r"}
        good = {"head": "a" * 40, "branch": "main", "origin": "o", "dirty": 0, "blocking_untracked": 0,
                "ignored_untracked": 0}

        def plan(*answers):
            queue = list(answers)
            return xmsg_spaces.sync_plan([row], limits, invoke_fn=lambda *a, **k: json.dumps(queue.pop(0)))

        server = dict(good, head="b" * 40, ahead=True, behind=False, has_other=True,
                      samples={"files": 0, "bytes": 0, "reasons": [], "manifest": []})
        entries, failed = plan(good, server, dict(good, head="c" * 40))
        self.assertEqual((entries[0]["state"], entries[0]["eligible"], entries[0]["reasons"], failed),
                         ("unknown", False, ["mac_head_changed"], False))
        entries, failed = plan(good, server, good)
        self.assertEqual((entries[0]["state"], entries[0]["eligible"], failed), ("server_ahead", True, False))
        for error in ("ls_tree_failed", "cat_file_failed"):
            entries, failed = plan(good, dict(server, samples={"error": error}), good)
            self.assertEqual((entries[0]["eligible"], entries[0]["reasons"], failed), (False, [f"server:{error}"], True))
        for bad in ({}, [], {"head": 1}, dict(good, samples={"files": 0})):
            entries, failed = plan(good, server, bad)
            self.assertEqual((entries[0]["reasons"], failed), (["mac:bad_answer"], True), bad)
        entries, _ = plan(good, server, dict(good, blocking_untracked=1))
        self.assertEqual((entries[0]["eligible"], entries[0]["reasons"]), (False, ["mac_untracked"]))

    def test_sync_helper_needs_the_repository_root_and_keeps_ports(self):
        repo = self.root.resolve() / "r"
        (repo / "sub").mkdir(parents=True)
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@e", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")

        def git(*args):
            subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, env=env)

        def helper(path):
            res = subprocess.run([sys.executable, "-B", "-c", xmsg_spaces.SYNC_HELPER, str(path)], check=True,
                                 capture_output=True, text=True, env=env)
            return json.loads(res.stdout)

        git("init", "-qb", "main")
        git("commit", "-qm", "c", "--allow-empty")
        self.assertEqual(helper(repo / "sub"), {"error": "not_repo_root"})
        (repo / "new.txt").write_text("x")
        self.assertEqual((helper(repo)["dirty"], helper(repo)["blocking_untracked"]), (0, 1))

        def origin(url):
            git("config", "remote.origin.url", url)
            return helper(repo)["origin"]

        same = {origin(u) for u in ("git@h.example:o/r.git", "git@h.example:/o/r.git", "ssh://git@h.example:22/o/r",
                                    "https://u:secret@H.example:443/o/r.git")}
        self.assertEqual(len(same), 1)
        ports = {origin(f"ssh://git@h.example:{port}/o/r") for port in (2222, 3333)}
        self.assertEqual(len(ports | same), 3)


    def test_sync_plan_rejects_each_malformed_answer_for_its_row_only(self):
        limits = merge_limits(None)
        rows = [{"host": "gpu", "space": "sp" + c * 32, "label": c, "repo": f"~/{c}", "mac_repo": f"~/{c}"} for c in "ab"]
        good = {"head": "a" * 40, "branch": "main", "origin": "o", "dirty": 0, "blocking_untracked": 0,
                "ignored_untracked": 0}
        entry = {"path": "samples/x", "bytes": 1, "sha256": "c" * 64}
        samples = {"files": 1, "bytes": 1, "reasons": [], "manifest": [entry]}
        ahead = dict(good, head="b" * 40, has_other=True, ahead=True, behind=False, samples=samples)

        def plan(server_a):
            def invoke(command, **_):
                broken = command[0] == "hc" and command[-2] == "~/a"
                return json.dumps(server_a if broken else good)

            entries, failed = xmsg_spaces.sync_plan(rows, limits, invoke_fn=invoke)
            self.assertEqual((entries[1]["state"], failed), ("same", entries[0]["reasons"] == ["server:bad_answer"]))
            return entries[0]

        self.assertTrue(plan(ahead)["eligible"])
        refused = dict(samples, files=2, bytes=9, reasons=["sample_file_too_big"])
        self.assertEqual(plan(dict(ahead, samples=refused))["reasons"], ["sample_file_too_big"])
        for bad in (dict(ahead, ahead="false"), dict(ahead, behind=0), dict(ahead, has_other=1), dict(ahead, head="b"),
                    dict(ahead, dirty=False), dict(ahead, blocking_untracked=-1),
                    {k: v for k, v in ahead.items() if k != "samples"}, dict(ahead, samples=None),
                    *(dict(ahead, samples=dict(samples, **change)) for change in (
                        {"manifest": [None]}, {"files": -1, "bytes": -1}, {"files": True}, {"files": 2}, {"bytes": 2},
                        {"reasons": [1]}, {"manifest": [dict(entry, sha256="c")]}, {"manifest": [dict(entry, bytes=-1)]}))):
            row = plan(bad)
            self.assertEqual((row["eligible"], row["reasons"]), (False, ["server:bad_answer"]), bad)

    def _clones(self, name="r"):
        """A server clone and a Mac clone of one history, plus the helpers sync-apply tests share."""
        base = self.root.resolve()
        env, bin_dir = self._space_env([])
        git_env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@e", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")

        def git(repo, *args):
            return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True,
                                  env=git_env).stdout.strip()

        def commit(repo, path, data=b"x"):
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_bytes(data)
            git(repo, "add", "-A", "-f")
            git(repo, "commit", "-qm", path)
            return git(repo, "rev-parse", "HEAD")

        server = base / "home-gpu" / name
        server.mkdir(parents=True)
        git(server, "init", "-qb", "main")
        commit(server, ".gitignore", b"out/\n*.log\n")
        mac = base / f"mac-{name}"
        subprocess.run(["git", "clone", "-q", server, mac], check=True, env=git_env)
        for repo in (server, mac):
            git(repo, "config", "remote.origin.url", "git@example.org:o/r")
        row = {"host": "gpu", "space": "sp" + "a" * 32, "label": "p", "repo": f"~/{name}", "mac_repo": str(mac)}
        return SimpleNamespace(env=env, bin=bin_dir, git=git, commit=commit, server=server, mac=mac, row=row)

    def _apply_env(self, c, project="alpha"):
        self.project = project
        self.cli("init-project", "--expect", "w1")
        self._edit_state_of(project, lambda st: st.update(spaces=[c.row]))

    def _edit_state_of(self, project, fn):
        path = self.root / project / "project.json"
        state = json.loads(path.read_text())
        fn(state)
        path.write_text(json.dumps(state))

    def apply(self, c, *flags, direction="server-to-mac", code=0):
        res = subprocess.run([CLI, "--root", self.root, "--project", self.project, "sync-apply",
                              "--direction", direction, *flags], env=c.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, code, res.stdout + res.stderr)
        return json.loads(res.stdout) if res.stdout.strip() else res.stderr

    @staticmethod
    def _everything(*repos):
        """Every file of the clones, .git included: a dry run or a refusal must leave all of it alone."""
        return [sorted((str(p), p.read_bytes()) for p in repo.rglob("*") if p.is_file()) for repo in repos]

    def test_sync_apply_dry_run_writes_nothing_then_imports_a_ref_and_fast_forwards(self):
        c = self._clones()
        self._apply_env(c)
        old = c.git(c.mac, "rev-parse", "HEAD")
        new = c.commit(c.server, "a.txt")
        (c.server / "out").mkdir()
        for path in (".DS_Store", "sub/.DS_Store", ".claude/notes/x", ".omo/y"):
            (c.server / path).parent.mkdir(parents=True, exist_ok=True)
            (c.server / path).write_text("local")
        hook = c.mac / ".git/hooks/post-merge"
        hook.write_text("#!/bin/sh\ntouch ran-hook\n")
        hook.chmod(0o700)
        before = self._everything(c.server, c.mac)
        out = self.apply(c, "--ff")
        ref = f"refs/xmsg/alpha/gpu/{c.row['space']}"
        self.assertEqual((out["status"], out["ref"], out["bases"], out["ff_reasons"]), ("planned", ref, [old], []))
        self.assertEqual(out["ignored_untracked"], {"server": 4, "mac": 0})
        self.assertGreater(out["bundle"]["bytes"], 0)
        self.assertEqual(self._everything(c.server, c.mac), before)

        out = self.apply(c, "--apply")
        self.assertEqual((out["status"], out["ref_updated"], out["ff_applied"]), ("applied", True, False))
        self.assertEqual((c.git(c.mac, "rev-parse", ref), c.git(c.mac, "rev-parse", "HEAD")), (new, old))
        out = self.apply(c, "--apply", "--ff")  # repeating with the ref in place goes on to the fast-forward
        self.assertEqual((out["status"], out["ref_updated"], out["ff_applied"]), ("applied", False, True))
        self.assertEqual(c.git(c.mac, "rev-parse", "HEAD"), new)
        self.assertFalse((c.mac / "ran-hook").exists())
        self.assertEqual(self.apply(c, "--apply", "--ff")["status"], "same")

        sent = c.commit(c.mac, "b.txt")
        out = self.apply(c, "--apply", direction="mac-to-server")
        self.assertEqual((out["status"], out["ref_updated"]), ("applied", True))
        self.assertEqual((c.git(c.server, "rev-parse", ref), c.git(c.server, "rev-parse", "HEAD")), (sent, new))
        self.assertIn("--ff only", self.apply(c, "--apply", "--ff", direction="mac-to-server", code=2))

    def test_sync_apply_blocks_tracked_changes_and_untracked_outside_the_fixed_list(self):
        c = self._clones()
        self._apply_env(c)
        c.commit(c.server, "a.txt")
        for path in (".claudex/f", "docs/codemap/f", "sub/.claude/f", ".mcp.json", ".claude"):
            target = c.mac / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("local")
            out = self.apply(c, "--apply", code=1)
            self.assertEqual((out["status"], out["reasons"]), ("refused", ["mac_untracked"]), path)
            shutil.rmtree(c.mac / path.split("/")[0]) if "/" in path else target.unlink()
        (c.mac / ".gitignore").write_text("changed")
        self.assertEqual(self.apply(c, "--apply", code=1)["reasons"], ["mac_dirty"])
        c.git(c.mac, "checkout", "-q", ".gitignore")
        (c.server / "loose").write_text("x")
        self.assertEqual(self.apply(c, "--apply", code=1)["reasons"], ["server_untracked"])
        (c.server / "loose").unlink()
        c.git(c.mac, "config", "remote.origin.url", "git@example.org:o/other")
        self.assertEqual(self.apply(c, "--apply", code=1)["reasons"], ["other_origin"])

    def test_sync_apply_refuses_new_history_that_breaks_the_limits(self):
        def symlink_from_a_merge(c):
            c.git(c.server, "checkout", "-qb", "side")
            c.commit(c.server, "s.txt")
            c.git(c.server, "checkout", "-q", "main")
            c.commit(c.server, "m.txt")
            c.git(c.server, "merge", "-q", "--no-ff", "--no-commit", "side")
            (c.server / "link").symlink_to(".gitignore")  # in the merge commit itself, in no other commit
            c.git(c.server, "add", "-A")
            c.git(c.server, "commit", "-qm", "merge")
            c.git(c.server, "rm", "-q", "link")
            c.git(c.server, "commit", "-qm", "drop")

        def big_then_deleted(c):
            c.commit(c.server, "big.bin", b"x" * (2 * 1024 * 1024 + 1))
            c.git(c.server, "rm", "-q", "big.bin")
            c.git(c.server, "commit", "-qm", "drop")

        def pointer_then_deleted(c):
            c.commit(c.server, "p.bin", b"version https://git-lfs.github.com/spec/v1\noid sha256:0\n")
            c.git(c.server, "rm", "-q", "p.bin")
            c.git(c.server, "commit", "-qm", "drop")

        def unrelated(c):
            c.git(c.server, "checkout", "-q", "--orphan", "new")
            c.git(c.server, "commit", "-qm", "root")

        cases = {"symlink": symlink_from_a_merge, "file_too_big": big_then_deleted, "lfs_pointer": pointer_then_deleted,
                 "server:no_common_base": unrelated}
        for index, (reason, make) in enumerate(cases.items()):
            with self.subTest(reason=reason):
                c = self._clones(f"r{index}")
                self._apply_env(c, f"p{index}")
                make(c)
                before = self._everything(c.mac)
                out = self.apply(c, "--apply", code=1)
                self.assertEqual((out["status"], out["reasons"]), ("refused", [reason]))
                self.assertEqual(self._everything(c.mac), before)

    def test_sync_apply_keeps_one_ref_per_project_and_a_diverged_or_other_branch_stays_ref_only(self):
        c = self._clones()
        self._apply_env(c, "alpha")
        self._apply_env(c, "beta")
        first = c.commit(c.server, "a.txt")
        self.assertTrue(self.apply(c, "--apply")["ref_updated"])
        self.project = "alpha"
        second = c.commit(c.server, "a2.txt")
        mine = c.commit(c.mac, "mine.txt")
        out = self.apply(c, "--apply", "--ff", code=1)
        self.assertEqual((out["status"], out["ff_applied"], out["ff_reasons"]), ("applied", False, ["diverged"]))
        space = c.row["space"]
        self.assertEqual([c.git(c.mac, "rev-parse", r) for r in (f"refs/xmsg/alpha/gpu/{space}",
                                                                f"refs/xmsg/beta/gpu/{space}", "HEAD")],
                         [second, first, mine])
        c.git(c.mac, "reset", "-q", "--hard", "HEAD~1")
        c.git(c.mac, "checkout", "-qb", "feature")
        out = self.apply(c, "--apply", "--ff", code=1)
        self.assertEqual((out["ff_applied"], out["ff_reasons"]), (False, ["branch_mismatch"]))

    def test_sync_apply_fast_forward_never_replaces_untracked_or_ignored_files(self):
        c = self._clones()
        self._apply_env(c)
        old = c.git(c.mac, "rev-parse", "HEAD")
        (c.mac / "out").mkdir()
        (c.mac / "out/keep").write_text("mine")
        (c.mac / "Trace.log").write_text("mine")
        c.commit(c.server, "trace.LOG")
        out = self.apply(c, "--apply", "--ff", code=1)
        self.assertEqual((out["status"], out["ref_updated"], out["ff_reasons"]),
                         ("applied", True, ["mac:untracked_collision"]))
        self.assertEqual((c.git(c.mac, "rev-parse", "HEAD"), (c.mac / "Trace.log").read_text()), (old, "mine"))
        (c.mac / "Trace.log").unlink()
        self.assertTrue(self.apply(c, "--apply", "--ff")["ff_applied"])
        self.assertEqual((c.mac / "out/keep").read_text(), "mine")
        (c.mac / ".claude").mkdir()
        (c.mac / ".claude/s.json").write_text("mine")
        c.commit(c.server, ".claude/s.json", b"theirs")
        self.assertEqual(self.apply(c, "--apply", "--ff", code=1)["ff_reasons"], ["mac:untracked_collision"])
        self.assertEqual((c.mac / ".claude/s.json").read_text(), "mine")

    def test_sync_apply_receiver_checks_the_bundle_itself_and_keeps_refused_objects_out(self):
        c = self._clones()
        old = c.git(c.mac, "rev-parse", "HEAD")
        big = c.commit(c.server, "big.bin", b"x" * (2 * 1024 * 1024 + 1))
        c.git(c.server, "reset", "-q", "--hard", old)
        small = c.commit(c.server, "small.txt")
        stray = subprocess.run(["git", "-C", c.server, "hash-object", "-w", "--stdin"], input=b"stray", check=True,
                               capture_output=True).stdout.decode().strip()

        def git_bytes(*args, data=None):
            return subprocess.run(["git", "-C", c.server, *args], input=data, check=True, capture_output=True).stdout

        def bundle(new, base, extra=()):
            listed = git_bytes("rev-list", "--objects", new, "^" + base).decode().split("\n")
            names = [line.split()[0] for line in listed if line] + list(extra)
            packed = git_bytes("pack-objects", "-q", "--stdout", data=("\n".join(names) + "\n").encode())
            return f"# v2 git bundle\n-{base}\n{new} HEAD\n\n".encode() + packed

        def take(data, new, branch="main", env=c.env, sent=None):
            argv = ["take", str(c.mac), "refs/xmsg/alpha/gpu/x", old, branch,
                    hashlib.sha256(b"example.org/o/r").hexdigest(), new, "", str(len(data)),
                    hashlib.sha256(sent or data).hexdigest(), hashlib.sha256(json.dumps([]).encode()).hexdigest()]
            res = subprocess.run([sys.executable, "-B", "-c", xmsg_spaces.APPLY_HELPER, *argv], input=data,
                                 check=True, capture_output=True, env=env)
            return json.loads(res.stdout)

        before = self._everything(c.mac)
        for data, new, error in ((bundle(big, old), big, "content_refused:file_too_big"),
                                 (bundle(small, old, [stray]), small, "unexpected_objects"),
                                 (bundle(small, big), small, "base_not_held"),
                                 (bundle(small, old), big, "head_mismatch"),
                                 (b"# v2 git bundle\n" + bytes(7 * 1024 * 1024), small, "bundle_too_big")):
            with self.subTest(error=error):
                self.assertEqual(take(data, new), {"error": error})
                self.assertEqual(self._everything(c.mac), before)
        self.assertEqual(take(bundle(small, old), small, branch="other"), {"error": "branch_changed"})
        tmp = self.root / "tmp"
        parent = tmp / f"herdr-xmsg-apply-{os.getuid()}"
        parent.mkdir(parents=True, mode=0o700)
        for folder in (tmp / "xmsg-apply-personal", parent / "dead", parent / "live", parent / "unmarked"):
            folder.mkdir()
            if folder.name != "unmarked":
                (folder / ".herdr-xmsg-tmp").write_text("")
            if folder.name != "live":
                os.utime(folder, (0, 0))
        env = dict(c.env, TMPDIR=str(tmp))
        self.assertEqual(take(bundle(small, old), small, env=env, sent=b"other"), {"error": "bundle_mismatch"})
        self.assertTrue((parent / "dead").exists(), "a refused transfer sweeps nothing")
        # A ref the receiver gains meanwhile does not take its commits out of the check.
        c.git(c.mac, "fetch", "-q", str(c.server), f"{big}:refs/remotes/origin/late")
        self.assertEqual(take(bundle(big, old), big, env=env), {"error": "content_refused:file_too_big"})
        self.assertEqual(take(bundle(small, old), small, env=env), {"ok": True})
        self.assertEqual(sorted(p.name for p in parent.iterdir()), ["live", "unmarked"])
        self.assertTrue((tmp / "xmsg-apply-personal").exists())
        self.assertEqual(c.git(c.mac, "rev-parse", "refs/xmsg/alpha/gpu/x"), small)
        shutil.rmtree(parent)
        parent.symlink_to(tmp / "xmsg-apply-personal")
        self.assertEqual(take(bundle(small, old), small, env=env), {"error": "unsafe_tmp"})

    def test_sync_apply_ff_looks_again_right_before_and_after_the_merge(self):
        c = self._clones()
        old = c.git(c.mac, "rev-parse", "HEAD")
        new = c.commit(c.server, "a.txt")
        ref = "refs/xmsg/alpha/gpu/x"
        c.git(c.mac, "fetch", "-q", str(c.server), f"main:{ref}")
        real = shutil.which("git")
        shims = self.root / "shims"
        shims.mkdir()
        shim = shims / "git"

        merges = self.root / "merges"
        switch = f"subprocess.run([{real!r}, '-C', {str(c.mac)!r}, 'checkout', '-q', '-B', 'other'], check=True)"

        def ff(at, does=switch):  # something else changes the Mac clone as the helper reaches `at`
            shim.write_text(f"#!{sys.executable}\nimport os, pathlib, subprocess, sys\n"
                            f"if 'merge' in sys.argv:\n"
                            f"    pathlib.Path({str(merges)!r}).write_text('x')\n"
                            f"if {at!r} in sys.argv:\n"
                            f"    {does}\n"
                            f"os.execv({real!r}, ['git', *sys.argv[1:]])\n")
            shim.chmod(0o755)
            argv = ["ff", str(c.mac), ref, old, "main", hashlib.sha256(b"example.org/o/r").hexdigest(), new]
            res = subprocess.run([sys.executable, "-B", "-c", xmsg_spaces.APPLY_HELPER, *argv], check=True,
                                 capture_output=True, env=dict(c.env, PATH=f"{shims}{os.pathsep}{c.env['PATH']}"))
            return json.loads(res.stdout)

        self.assertEqual(ff("diff"), {"error": "branch_changed"})  # during the inspection
        self.assertEqual(c.git(c.mac, "rev-parse", "other"), old)
        c.git(c.mac, "checkout", "-q", "main")
        tracked, loose = c.mac / ".gitignore", c.mac / "loose"  # neither is a path the merge would touch
        was = tracked.read_bytes()
        last = "--ignored"  # only the final status read asks for ignored files
        for does, error in ((f"pathlib.Path({str(tracked)!r}).write_text('edited')", "not_clean"),
                            (f"pathlib.Path({str(loose)!r}).write_text('new')", "not_clean"),
                            (switch, "branch_changed")):
            with self.subTest(at_the_last_status=error):
                self.assertEqual(ff(last, does), {"error": error})
                self.assertFalse(merges.exists())
                self.assertEqual(c.git(c.mac, "rev-parse", "main"), old)
                tracked.write_bytes(was)
                loose.unlink(missing_ok=True)
                c.git(c.mac, "checkout", "-q", "main")
        self.assertEqual(ff("merge"), {"error": "changed_during_ff"})  # after the last look: seen, not prevented
        self.assertEqual(c.git(c.mac, "rev-parse", "main"), old)
        c.git(c.mac, "checkout", "-q", "main")
        allowed = c.mac / ".claude" / "notes"
        self.assertEqual(ff(last, f"os.makedirs({str(allowed.parent)!r}); pathlib.Path({str(allowed)!r}).write_text('x')"),
                         {"ok": True})
        self.assertEqual(c.git(c.mac, "rev-parse", "main"), new)

    def test_sync_apply_leaves_out_what_any_receiver_ref_holds_and_checks_all_of_it_before_ff(self):
        c = self._clones()
        self._apply_env(c)
        old = c.git(c.mac, "rev-parse", "HEAD")
        for i in range(6):  # over 10 MiB of history in all: shown, no longer a reason to refuse
            seen = c.commit(c.server, "rolling.bin", bytes([i]) * (2 * 1024 * 1024))
        out = self.apply(c)
        self.assertEqual((out["status"], out["total_blob_bytes"]), ("planned", 12 * 1024 * 1024))

        c.git(c.mac, "fetch", "-q", str(c.server), "main:refs/remotes/origin/main")
        out = self.apply(c)  # the receiver holds the commit under another ref: nothing travels
        self.assertEqual((out["status"], out["held"], "bundle" in out), ("planned", True, False))
        new = c.commit(c.server, "next.txt")
        out = self.apply(c, "--apply")
        self.assertEqual((out["status"], out["held"], out["bases"]), ("applied", False, [seen]))
        self.assertLess(out["total_blob_bytes"], 100)

        # A symlink that came in through another ref is not transferred, but the fast-forward must still see it.
        (c.server / "link").symlink_to(".gitignore")
        c.git(c.server, "add", "-A")
        c.git(c.server, "commit", "-qm", "link")
        c.git(c.mac, "fetch", "-q", str(c.server), "main:refs/remotes/origin/main")
        c.commit(c.server, "after.txt")
        out = self.apply(c, "--apply", "--ff", code=1)
        self.assertEqual((out["status"], out["ff_applied"], out["ff_reasons"]),
                         ("applied", False, ["mac:content_refused:symlink"]))
        self.assertEqual(c.git(c.mac, "rev-parse", "HEAD"), old)

        c.git(c.mac, "fetch", "-q", str(c.server), "main:refs/remotes/origin/main")
        ref = f"refs/xmsg/alpha/gpu/{c.row['space']}"
        c.git(c.mac, "update-ref", "-d", ref)
        out = self.apply(c, "--apply", code=1)  # a held commit still has to pass before it gets an xmsg ref
        self.assertEqual((out["status"], out["reasons"]), ("refused", ["mac:content_refused:symlink"]))

    def test_sync_apply_refuses_a_bundle_over_7_mib_a_read_only_host_and_a_failed_merge(self):
        c = self._clones()
        self._apply_env(c)
        old = c.git(c.mac, "rev-parse", "HEAD")
        for i in range(5):
            c.commit(c.server, f"noise{i}", os.urandom(2 * 1024 * 1024))
        before = self._everything(c.mac)
        out = self.apply(c, "--apply", code=1)
        self.assertEqual((out["status"], out["reasons"]), ("refused", ["bundle_too_big"]))
        self.assertEqual(self._everything(c.mac), before)

        c.git(c.server, "reset", "-q", "--hard", old)
        c.commit(c.server, "a.txt")
        (c.mac / ".git/index.lock").touch()
        out = self.apply(c, "--apply", "--ff", code=1)
        self.assertEqual((out["status"], out["ff_applied"], out["ff_reasons"]), ("applied", False, ["mac:ff_failed"]))
        self.assertEqual(c.git(c.mac, "rev-parse", "HEAD"), old)

        self.cli("config", "--host-cap", "gpu:4:ro")
        self.assertIn("read-only", self.apply(c, direction="mac-to-server", code=1))
        self.assertEqual(self.apply(c)["status"], "same")  # the ref is already in place: still allowed from :ro

    def test_sync_apply_publishes_nothing_after_a_change_during_the_transfer(self):
        c = self._clones()
        c.commit(c.server, "a.txt")
        row = dict(c.row, host="local", repo=str(c.server))
        ref = f"refs/xmsg/alpha/local/{row['space']}"

        def run(meddle, mode="pack"):
            def invoke(command, *, data=None, limit=None):
                which = command[4]
                if which == mode == "take":
                    data = meddle(data) or data
                out = subprocess.run(command, input=data, capture_output=True, check=True, timeout=limit,
                                     env=c.env).stdout
                if which == mode == "pack":
                    out = meddle(out) or out
                return out

            return xmsg_spaces.sync_apply("alpha", row, direction="server-to-mac", apply=True, ff=False,
                                          invoke_fn=invoke, publishing=contextlib.nullcontext)

        def has_ref():
            return subprocess.run(["git", "-C", c.mac, "rev-parse", "-q", "--verify", ref],
                                  capture_output=True).returncode == 0

        out = run(lambda out: out[:-9])
        self.assertEqual((out["status"], out["reasons"]), ("failed", ["bundle_truncated"]))
        out = run(lambda data: data[:-9], "take")
        self.assertEqual((out["status"], out["reasons"]), ("refused", ["mac:bundle_mismatch"]))
        out = run(lambda _: c.commit(c.server, "late.txt") and None)
        self.assertEqual((out["status"], out["reasons"]), ("refused", ["server_head_changed"]))
        self.assertFalse(has_ref())

        def take_ref(_):
            c.git(c.mac, "update-ref", ref, "HEAD")

        out = run(take_ref, "take")
        self.assertEqual((out["status"], out["reasons"]), ("refused", ["mac:ref_changed"]))
        self.assertEqual(c.git(c.mac, "rev-parse", ref), c.git(c.mac, "rev-parse", "HEAD"))

        def lost(_):
            raise TimeoutError("lost")

        out = run(lost, "take")
        self.assertEqual((out["status"], out["reasons"], out["ref_updated"]), ("unknown", ["mac:unreachable"], False))

    def test_sync_apply_counts_only_an_explicit_ok_and_notices_a_branch_switch(self):
        c = self._clones()
        c.commit(c.server, "a.txt")
        row = dict(c.row, host="local", repo=str(c.server))

        def run(fake=None, switch=False):
            seen = []

            def invoke(command, *, data=None, limit=None):
                which = command[4]
                seen.append(which)
                if fake and which == fake[0]:
                    return fake[1]
                out = subprocess.run(command, input=data, capture_output=True, check=True, timeout=limit,
                                     env=c.env).stdout
                if switch and which == "pack":  # the same commit on another branch
                    c.git(c.server, "checkout", "-qb", "other")
                return out

            return xmsg_spaces.sync_apply("alpha", row, direction="server-to-mac", apply=True, ff=True,
                                          invoke_fn=invoke, publishing=contextlib.nullcontext), seen

        out, seen = run(switch=True)
        self.assertEqual((out["status"], out["reasons"], "take" in seen), ("refused", ["server_branch_changed"], False))
        c.git(c.server, "checkout", "-q", "main")
        for answer in (b"{}\n", b'{"ok": "yes"}\n', b""):
            with self.subTest(answer=answer):
                out, seen = run(("take", answer))
                self.assertEqual((out["status"], out["ref_updated"], out["ff_applied"], "ff" in seen),
                                 ("unknown", False, False, False))
        out, _ = run(("ff", b"{}\n"))
        self.assertEqual((out["status"], out["ref_updated"], out["ff_applied"]), ("unknown", True, False))

        c.commit(c.server, "b.txt")
        for tamper in ("unnamed", "bundle"):  # a base the receiver never named, or a bundle that says otherwise
            def invoke(command, *, data=None, limit=None):
                out = subprocess.run(command, input=data, capture_output=True, check=True, timeout=limit,
                                     env=c.env).stdout
                if command[4] != "pack":
                    return out
                line, _, body = out.partition(b"\n")
                header = json.loads(line)
                body = body.replace(b"-" + header["bases"][0].encode(), b"-" + b"1" * 40, 1)
                header.update(sha256=hashlib.sha256(body).hexdigest(), bytes=len(body))
                if tamper == "unnamed":  # header and bundle agree
                    header["bases"] = ["1" * 40]
                return json.dumps(header).encode() + b"\n" + body

            out = xmsg_spaces.sync_apply("alpha", row, direction="server-to-mac", apply=True, ff=False,
                                         invoke_fn=invoke, publishing=contextlib.nullcontext)
            with self.subTest(tamper=tamper):
                self.assertEqual((out["status"], out["reasons"], out["ref_updated"]),
                                 ("failed", ["server:bad_base"], False))

    def test_sync_apply_rechecks_the_binding_and_needs_one_named_space(self):
        c = self._clones()
        self._apply_env(c)
        c.commit(c.server, "a.txt")
        unbind = [str(CLI), "--root", str(self.root), "--project", "alpha", "space-unbind",
                  "--host", "gpu", "--space", c.row["space"]]
        (c.bin / "during-pack").write_text(json.dumps(unbind))
        before = self._everything(c.mac)
        self.assertIn("0 bound spaces match", self.apply(c, "--apply", code=1))
        self.assertEqual(self._everything(c.mac), before)
        self._edit_state_of("alpha", lambda st: st.update(spaces=[c.row]))
        moved = json.dumps([dict(c.row, mac_repo="/elsewhere")])
        edit = ("import json,sys; p=sys.argv[1]; s=json.load(open(p)); s['spaces']=json.loads(sys.argv[2]); "
                "open(p,'w').write(json.dumps(s))")
        (c.bin / "during-pack").write_text(json.dumps([sys.executable, "-c", edit,
                                                       str(self.root / "alpha/project.json"), moved]))
        self.assertIn("binding changed", self.apply(c, "--apply", code=1))
        self.assertEqual(self._everything(c.mac), before)
        (c.bin / "during-pack").unlink()
        self._edit_state_of("alpha", lambda st: st.update(spaces=[c.row, dict(c.row, space="sp" + "b" * 32)]))
        self.assertIn("2 bound spaces match", self.apply(c, code=1))
        self.assertEqual(self.apply(c, "--space", c.row["space"])["status"], "planned")
        self.cli("config", "--deny-host", "gpu")
        (c.bin / "hc.log").write_text("")
        self.assertIn("denied", self.apply(c, "--space", c.row["space"], code=1))
        self.assertEqual((c.bin / "hc.log").read_text(), "")

    # --- unattended ref-only code sync (`watch`) ---

    def _code_env(self, mode="server-to-mac"):
        c = self._clones()
        self._apply_env(c)
        self.cli("config", "--auto-code-sync", mode)
        c.ref = f"refs/xmsg/alpha/gpu/{c.row['space']}"
        c.key = f"gpu/{c.row['space']}"
        c.has_ref = lambda repo: subprocess.run(["git", "-C", repo, "rev-parse", "-q", "--verify", c.ref],
                                                capture_output=True).returncode == 0
        return c

    def _watch_once(self, c):
        res = subprocess.run([CLI, "--root", self.root, "--project", self.project, "watch", "--once"], env=c.env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout).get("code_sync", {}).get(self.project, {})

    def _records(self):
        return json.loads((self.root / self.project / "auto_code_sync.json").read_text())["rows"]

    def _make_due(self, key="retry_at"):
        path = self.root / self.project / "auto_code_sync.json"
        data = json.loads(path.read_text())
        for record in data["rows"].values():
            record[key] = 0
        path.write_text(json.dumps(data))

    def test_sync_apply_ends_at_a_ref_already_in_place_but_ff_still_moves_the_branch(self):
        c = self._clones()
        self._apply_env(c)
        old = c.git(c.mac, "rev-parse", "HEAD")
        new = c.commit(c.server, "a.txt")
        self.assertEqual(self.apply(c, "--apply")["status"], "applied")
        for flags in ((), ("--apply",)):
            out = self.apply(c, *flags)
            self.assertEqual((out["status"], out["ref_updated"], "bundle" in out), ("same", False, False))
        self.assertEqual(c.git(c.mac, "rev-parse", "HEAD"), old)
        (c.mac / ".gitignore").write_text("changed")  # a ref in place does not lift the clean-tree rule
        self.assertEqual(self.apply(c, "--apply", code=1)["reasons"], ["mac_dirty"])
        c.git(c.mac, "checkout", "-q", ".gitignore")
        out = self.apply(c, "--apply", "--ff")
        self.assertEqual((out["status"], out["ff_applied"]), ("applied", True))
        self.assertEqual(c.git(c.mac, "rev-parse", "HEAD"), new)

    def test_unattended_apply_requires_the_same_branch_and_a_receiver_that_is_behind(self):
        c = self._clones()
        c.commit(c.server, "a.txt")
        row = dict(c.row, host="local", repo=str(c.server))

        def run():
            def invoke(command, *, data=None, limit=None):
                return subprocess.run(command, input=data, capture_output=True, check=True, timeout=limit,
                                      env=c.env).stdout

            out = xmsg_spaces.sync_apply("alpha", row, direction="server-to-mac", apply=True, ff=False,
                                         invoke_fn=invoke, publishing=contextlib.nullcontext, require_forward=True)
            return out["status"], out["reasons"], out["ref_updated"]

        c.git(c.mac, "checkout", "-qb", "topic")
        self.assertEqual(run(), ("refused", ["branch_mismatch"], False))
        c.git(c.mac, "checkout", "-q", "main")
        c.commit(c.mac, "own.txt")
        self.assertEqual(run(), ("refused", ["diverged"], False))

    def test_code_policy_is_fail_closed_and_config_keeps_it(self):
        self.assertEqual(xmsg_spaces.code_policy(None), ("off", 120))
        for raw in ("on", {"auto_code_sync": True}, {"auto_code_sync": "mac-to-server"},
                    {"code_sync_interval_sec": 29}, {"code_sync_interval_sec": 86401},
                    {"code_sync_interval_sec": True}, {"code_sync_interval_sec": "120"}):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                xmsg_spaces.code_policy(raw)
        self.cli("init-project", "--expect", "w1")
        self.cli("config", "--auto-code-sync", "both", "--code-sync-interval", "30")
        policy = self.cli("config", "--auto-sync", "on")["policy"]
        self.assertEqual((policy["auto_code_sync"], policy["code_sync_interval_sec"]), ("both", 30))
        self.assertNotIn("auto_code_sync", self.cli("board")["policy"])  # the frozen board contract
        path = self.root / "alpha/project.json"
        before = path.read_bytes()
        self.cli("config", "--code-sync-interval", "29", error="code_sync_interval_sec")
        self.assertEqual(path.read_bytes(), before)
        self._edit_state_of("alpha", lambda st: st["policy"].update(auto_code_sync="yes"))
        self.cli("config", "--auto-sync", "off", error="auto_code_sync")
        self.assertIn("auto_code_sync", self.cli("sync-status", "--json")["auto_code_sync"]["error"])
        res = subprocess.run([CLI, "--root", self.root, "watch", "--once"], capture_output=True, text=True, timeout=30)
        self.assertIn("auto_code_sync", json.loads(res.stdout)["code_sync"]["alpha"]["error"])
        self.cli("config", "--auto-code-sync", "off")
        self.assertEqual(self.cli("sync-status")["auto_code_sync"], {"mode": "off", "interval_sec": 30, "rows": []})

    def test_code_rows_leave_out_local_read_only_denied_and_unbound_spaces(self):
        row = {"host": "gpu", "space": "s", "repo": "~/r", "mac_repo": "/m"}
        rows = [row, dict(row, host="local"), dict(row, host="ro"), dict(row, host="no"), dict(row, repo=None)]
        limits = merge_limits({"denied_hosts": ["no"],
                               "hosts": {"ro": {"max_members": 2, "allow_write": False, "enabled": True}}})
        self.assertEqual(xmsg_spaces.code_rows(rows, limits), [row])

    def test_code_backoff_resets_on_success_or_a_new_head(self):
        step, due = xmsg_spaces.next_record, xmsg_spaces.run_kind
        refused = step(None, {"status": "refused", "heads": "a:b"}, 1000, 120)
        self.assertEqual(refused["retry_at"], 1300)
        self.assertIsNone(due(refused, 1119, 120))
        self.assertEqual(due(refused, 1120, 120), (False, "a:b"))  # only the heads are compared
        self.assertEqual(step(refused, {"status": "held"}, 1120, 120)["retry_at"], 1300)
        self.assertEqual(due(refused, 1300, 120), (False, None))
        record, delays = None, []
        for _ in range(7):
            record = step(record, {"status": "failed", "heads": "a:b"}, 0, 120)
            delays.append(record["retry_at"])
        self.assertEqual(delays, [60, 120, 240, 480, 960, 1800, 1800])
        self.assertEqual(step(record, {"status": "failed", "heads": "c:b"}, 0, 120)["retry_at"], 60)
        for status in ("applied", "same"):
            self.assertEqual(step(record, {"status": status, "heads": "c:b"}, 0, 120)["failures"], 0)

        unknown = step(None, {"status": "unknown"}, 0, 120)
        self.assertIsNone(due(unknown, 59, 120))
        self.assertEqual(due(unknown, 60, 120), (True, None))  # looks, never resends
        still = step(unknown, {"status": "failed"}, 60, 120)
        self.assertEqual((still["state"], still["retry_at"]), ("unknown", 180))
        self.assertEqual(step(still, {"status": "reconciled"}, 180, 120)["state"], "reconciled")
        for status in ("same", "refused", "skipped"):  # none of these says the ref of that write was read
            self.assertEqual(step(still, {"status": status}, 180, 120)["state"], "unknown")
        busy = step(dict(still, state="running"), {"status": "busy"}, 200, 120)
        self.assertEqual((busy["state"], busy["retry_at"], due(busy, 201, 120)), ("unknown", 230, None))
        self.assertEqual(due(dict(still, state="running"), 0, 120), (True, None))
        paused = step(None, {"status": "clock_gap"}, 0, 120)
        self.assertEqual((paused["state"], due(paused, 119, 120), due(paused, 120, 120)),
                         ("clock_gap_paused", None, (True, None)))

    def test_watch_copies_committed_work_into_the_xmsg_ref_only(self):
        c = self._code_env()
        old = c.git(c.mac, "rev-parse", "HEAD")
        new = c.commit(c.server, "a.txt")
        self.assertEqual(self._watch_once(c)[c.key]["status"], "applied")
        self.assertEqual((c.git(c.mac, "rev-parse", c.ref), c.git(c.mac, "rev-parse", "HEAD")), (new, old))
        self.assertFalse((c.mac / "a.txt").exists())
        self.assertEqual((self.root / "alpha/auto_code_sync.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self._watch_once(c), {})  # not due again yet
        self._make_due()
        self.assertEqual(self._watch_once(c)[c.key]["status"], "same")
        shown = self.cli("sync-status", env=c.env)["auto_code_sync"]
        self.assertEqual((shown["mode"], shown["rows"][0]["state"], shown["rows"][0]["host"]),
                         ("server-to-mac", "same", "gpu"))

        (c.server / "loose").write_text("x")
        c.commit(c.mac, "mine.txt")  # ahead on the Mac only: nothing to do in this mode
        c.git(c.mac, "reset", "-q", "--hard", old)
        self._make_due()
        self.assertEqual(self._watch_once(c)[c.key], {"status": "refused", "reasons": ["server_untracked"]})
        self.assertEqual(self._watch_once(c), {})
        self._make_due("checked_at")
        self.assertEqual(self._watch_once(c)[c.key]["status"], "held")  # same heads: still backing off
        newer = c.commit(c.server, "loose")
        self._make_due("checked_at")
        self.assertEqual(self._watch_once(c)[c.key]["status"], "applied")
        self.assertEqual(c.git(c.mac, "rev-parse", c.ref), newer)

    def test_watch_sends_mac_commits_to_the_server_only_with_both(self):
        c = self._code_env()
        old = c.git(c.server, "rev-parse", "HEAD")
        new = c.commit(c.mac, "mine.txt")
        self.assertEqual(self._watch_once(c)[c.key], {"status": "skipped", "reasons": ["mac_ahead"]})
        self.assertFalse(c.has_ref(c.server))
        self.cli("config", "--auto-code-sync", "both")
        self._make_due()
        self.assertEqual(self._watch_once(c)[c.key]["status"], "applied")
        self.assertEqual((c.git(c.server, "rev-parse", c.ref), c.git(c.server, "rev-parse", "HEAD")), (new, old))
        c.commit(c.server, "theirs.txt")
        self._make_due()
        out = self._watch_once(c)[c.key]
        self.assertEqual(out["status"], "refused")
        self.assertIn(out["reasons"][0], ("diverged", "unknown"))

    def test_watch_never_touches_a_read_only_or_denied_host(self):
        c = self._code_env("both")
        c.commit(c.mac, "mine.txt")
        for flags in (("--host-cap", "gpu:2:ro"), ("--deny-host", "gpu")):
            self.cli("config", *flags)
            (c.bin / "hc.log").write_text("")
            self.assertEqual(self._watch_once(c), {})
            self.assertEqual((c.bin / "hc.log").read_text(), "")
        self.assertFalse(c.has_ref(c.server))

    def test_watch_child_writes_nothing_after_a_policy_change_or_a_clock_gap(self):
        c = self._code_env()
        c.commit(c.server, "a.txt")
        off = [str(CLI), "--root", str(self.root), "--project", "alpha", "config", "--auto-code-sync", "off"]
        (c.bin / "during-pack").write_text(json.dumps(off))
        out = self._watch_once(c)[c.key]
        self.assertEqual(out["status"], "failed")
        self.assertIn("no longer a target", out["reasons"][0])
        self.assertFalse(c.has_ref(c.mac))
        (c.bin / "during-pack").unlink()
        self.cli("config", "--auto-code-sync", "server-to-mac")


    def _run_row(self, c, during=None, **changes):
        """The watch child run inside this process, as a child of `watch_pid`; `during(command)` sees every call."""
        state_dir = self.root.resolve() / "watch-state"
        state_dir.mkdir(mode=0o700, exist_ok=True)
        (state_dir / "watch_gen.json").write_text(json.dumps({"gen": "g1", "pid": os.getppid()}))
        (state_dir / "watch_gen.json").chmod(0o600)
        args = SimpleNamespace(**dict({"project": "alpha", "host": "gpu", "space": c.row["space"], "probe": False,
                                       "held": None, "state_dir": state_dir, "watch_gen": "g1",
                                       "watch_pid": os.getppid()}, **changes))
        ns = runpy.run_path(str(CLI))
        real, calls = ns["invoke"], []

        def invoke(command, **kwargs):
            out = real(command, **kwargs)
            calls.extend(word for word in ("state", "pack", "take") if word in command)
            if during:
                during(calls)
            return out

        handlers = [signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGINT)]
        try:
            with patch.dict(os.environ, c.env), patch.dict(ns["run_code_row"].__globals__, {"invoke": invoke}), \
                    contextlib.redirect_stdout(io.StringIO()) as printed:
                ns["run_code_row"](args, self.root / "alpha", None)
        finally:
            for number, handler in zip((signal.SIGTERM, signal.SIGINT), handlers):
                signal.signal(number, handler)
        return json.loads(printed.getvalue()), calls

    def test_watch_child_stops_when_the_clock_jumps_while_the_sender_is_read_again(self):
        c = self._code_env()
        c.commit(c.server, "a.txt")
        slept, real_time = [0], time.time

        def sleep_during_the_second_look(calls):
            if calls[-1:] == ["state"] and "pack" in calls:  # unchanged(): the last query before the write
                slept[0] = 60

        with patch("time.time", lambda: real_time() + slept[0]):
            out, calls = self._run_row(c, sleep_during_the_second_look)
        self.assertEqual((out["status"], "pack" in calls, "take" in calls), ("clock_gap", True, False))
        self.assertFalse(c.has_ref(c.mac))

    def test_watch_child_of_a_dead_or_replaced_watch_publishes_nothing_and_never_runs_twice(self):
        c = self._code_env()
        c.commit(c.server, "a.txt")
        for changes in ({"watch_gen": "older"}, {"watch_pid": 1}):
            with self.subTest(changes=changes):
                out, calls = self._run_row(c, **changes)
                self.assertEqual((out["status"], "take" in calls), ("failed", False))
                self.assertIn("watch that started this copy is gone", out["reasons"][0])
        self.assertFalse(c.has_ref(c.mac))

        state_dir = self.root.resolve() / "watch-state"
        other = os.open(state_dir / "code_sync.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            os.fchmod(other, 0o600)
            fcntl.flock(other, fcntl.LOCK_EX)  # an orphaned child still running
            (c.bin / "hc.log").write_text("")
            out, calls = self._run_row(c)
            self.assertEqual((out["status"], calls, (c.bin / "hc.log").read_text()), ("busy", [], ""))
            self.assertEqual(self._watch_once(c)[c.key]["status"], "busy")
        finally:
            os.close(other)
        self.assertFalse(c.has_ref(c.mac))
        self.assertEqual(self._run_row(c)[0]["status"], "applied")

    def test_watch_releases_an_unknown_write_only_after_reading_its_ref_where_it_was_sent(self):
        c = self._code_env("both")
        old = c.git(c.server, "rev-parse", "HEAD")
        new = c.commit(c.mac, "mine.txt")
        (c.bin / "lose-take").write_text("")
        self.assertEqual(self._watch_once(c)[c.key]["status"], "unknown")
        (c.bin / "lose-take").unlink()
        intent = self._records()[c.key]["intent"]
        self.assertEqual((intent["direction"], intent["receiver"], intent["ref"], intent["new"]),
                         ("mac-to-server", ["gpu", c.row["repo"]], c.ref, new))
        self.assertEqual(c.git(c.server, "rev-parse", c.ref), new)  # it did arrive

        c.git(c.mac, "reset", "-q", "--hard", old)  # both HEADs equal now: comparing them would say "same"
        (c.bin / "down-gpu").write_text("")
        self._make_due()
        self.assertEqual(self._watch_once(c)[c.key], {"status": "failed", "reasons": ["receiver:unreachable"]})
        record = self._records()[c.key]
        self.assertEqual((record["state"], record["intent"]["new"]), ("unknown", new))
        (c.bin / "down-gpu").unlink()
        c.commit(c.server, "theirs.txt")  # the direction has turned round: the old receiver is still the one read
        (c.bin / "hc.log").write_text("")
        self._make_due()
        self.assertEqual(self._watch_once(c)[c.key]["status"], "applied")
        self.assertEqual(len((c.bin / "hc.log").read_text().splitlines()), 1)
        record = self._records()[c.key]
        self.assertEqual((record["state"], "intent" in record), ("applied", False))

    def test_watch_keeps_a_write_unsettled_while_its_ref_cannot_be_read(self):
        c = self._code_env("both")
        old = c.git(c.server, "rev-parse", "HEAD")
        new = c.commit(c.mac, "mine.txt")
        (c.bin / "lose-take").write_text("")
        self.assertEqual(self._watch_once(c)[c.key]["status"], "unknown")
        (c.bin / "lose-take").unlink()
        c.git(c.mac, "reset", "-q", "--hard", old)

        # A git that fails fatally on the ref lookup, then a ref file git silently reports as absent.
        fake, marker = c.bin / "git", c.bin / "fail-ref"
        fake.write_text(f"""#!/bin/sh
if [ -e "{marker}" ]; then case "$*" in *"--verify {c.ref}"*) exit 128;; esac; fi
exec "{shutil.which('git')}" "$@"
""")
        fake.chmod(0o700)
        loose = c.server / ".git" / c.ref
        for broken, mend in ((lambda: marker.write_text(""), marker.unlink),
                             (lambda: loose.chmod(0), lambda: loose.chmod(0o644))):
            broken()
            self._make_due()
            self.assertEqual(self._watch_once(c)[c.key],
                             {"status": "failed", "reasons": ["receiver:ref_unreadable"]})
            record = self._records()[c.key]
            self.assertEqual((record["state"], record["intent"]["new"]), ("unknown", new))
            mend()
        self._make_due()
        self.assertEqual(self._watch_once(c)[c.key]["status"], "applied")
        self.assertNotIn("intent", self._records()[c.key])

    def test_sync_apply_takes_only_a_truly_missing_ref_as_absent(self):
        c = self._clones()
        self._apply_env(c)
        new = c.commit(c.server, "a.txt")
        loose = c.mac / ".git/refs/xmsg/alpha/gpu" / c.row["space"]
        loose.parent.mkdir(parents=True)
        loose.write_text("garbage\n")
        self.assertEqual(self.apply(c, "--apply", code=1)["reasons"], ["mac:ref_unreadable"])
        loose.unlink()
        loose.mkdir()  # an empty folder left at the name is no ref
        self.assertEqual(self.apply(c, "--apply")["status"], "applied")
        self.assertEqual(loose.read_text().strip(), new)

    def test_code_sync_keeps_one_child_and_stops_it_on_a_clock_gap_or_timeout(self):
        folder = self.root.resolve() / "state"
        folder.mkdir(mode=0o700)
        clocks, asked = [0.0, 1000.0], []
        answer = ["import time; time.sleep(60)"]
        rows = [{"host": "gpu", "space": "a"}, {"host": "gpu", "space": "b"}]

        def command(target, row, probe, held):
            asked.append((row["space"], probe))
            return [sys.executable, "-c", answer[0]]

        code = xmsg_spaces.CodeSync(
            lambda: [{"project": "alpha", "folder": folder, "repo": None, "interval": 120, "rows": rows}],
            command, now=lambda: clocks[1], mono=lambda: clocks[0])
        self.addCleanup(code.close)

        def state(space):
            return xmsg_spaces.load_code_state(folder)["rows"][f"gpu/{space}"]["state"]

        def advance(mono, wall):
            clocks[0] += mono
            clocks[1] += wall
            code.tick()

        code.tick()
        first = code.child["process"]
        code.tick()
        self.assertEqual((asked, code.busy("alpha"), code.busy("beta")), ([("a", False)], True, False))
        advance(1, 100)  # asleep: the wall clock ran, the monotonic clock did not
        self.assertIsNotNone(first.poll())
        self.assertEqual((state("a"), code.child), ("clock_gap_paused", None))  # nothing new in that tick
        advance(1, 1)
        self.assertEqual(asked[-1], ("b", False))
        second = code.child["process"]
        answer[0] = "import json; print(json.dumps(dict(status='reconciled', reasons=[])))"
        advance(131, 131)
        self.assertIsNotNone(second.poll())
        self.assertEqual(state("b"), "unknown")
        self.assertEqual(asked[-1], ("a", True))  # the paused row is due again: reconciled by looking, not resending
        code.child["process"].wait(20)
        code.tick()
        self.assertEqual((state("a"), code.child), ("reconciled", None))
        answer[0] = "pass"  # dies without an answer
        clocks[0] += 200
        clocks[1] += 200
        code.tick()
        code.child["process"].wait(20)
        space = code.child["key"].rpartition("/")[2]
        code.close()
        self.assertEqual(state(space), "unknown")

    def test_watch_is_single_and_a_busy_project_never_delays_the_loop(self):
        self.cli("init-project", "--expect", "w1")
        ns = runpy.run_path(str(CLI))
        state_dir = self.root / "watch-state"
        state_dir.mkdir(mode=0o700)
        held = os.open(state_dir / "watch.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            os.fchmod(held, 0o600)
            fcntl.flock(held, fcntl.LOCK_EX)
            self.cli("watch", "--once", error="already running")
        finally:
            os.close(held)
        self.cli("watch", "--once")
        args = SimpleNamespace(repo=None, project="alpha", root=self.root, once=True)
        project = os.open(self.root / "alpha/lock", os.O_RDWR)
        try:
            fcntl.flock(project, fcntl.LOCK_EX)
            began = time.monotonic()
            with patch.object(xmsg_spaces.CodeSync, "busy", return_value=True):
                out = ns["run_watch"](args)
        finally:
            os.close(project)
        self.assertEqual(out["results"], {"alpha": {"skipped": "code_sync_busy"}})
        self.assertLess(time.monotonic() - began, 10)

    def test_stopping_watch_ends_the_child_and_its_calls(self):
        c = self._code_env()
        c.commit(c.server, "a.txt")
        (c.bin / "hang").write_text("")
        watch = subprocess.Popen([CLI, "--root", self.root, "--project", "alpha", "watch"], env=c.env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(watch.kill)
        deadline = time.monotonic() + 20
        while not (c.bin / "hang.pid").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self._records()[c.key]["state"], "running")
        called = int((c.bin / "hang.pid").read_text())
        watch.send_signal(signal.SIGTERM)
        out, err = watch.communicate(timeout=20)
        self.assertEqual((watch.returncode, json.loads(out)), (0, {"stopped": True}), err)
        self.assertEqual(self._records()[c.key]["state"], "unknown")
        for _ in range(100):
            try:
                os.kill(called, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail("the child's hc call outlived the watch")
        self.assertFalse(c.has_ref(c.mac))


if __name__ == "__main__":
    unittest.main()
