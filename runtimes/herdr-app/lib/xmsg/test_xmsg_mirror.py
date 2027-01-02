"""Run with python3 -B -m unittest -v test_xmsg_mirror in this directory."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import unicodedata
import unittest
from unittest.mock import patch

import test_xmsg
import xmsg_mirror as mirror
from xmsg_store import merge_limits, open_lock


class MirrorTest(unittest.TestCase):
    # The fake hc, the two clones and the project setup are the sync-apply tests' own.
    setUp = test_xmsg.ProjectTest.setUp
    cli = test_xmsg.ProjectTest.cli
    _space_env = test_xmsg.ProjectTest._space_env
    _clones = test_xmsg.ProjectTest._clones
    _apply_env = test_xmsg.ProjectTest._apply_env
    _edit_state_of = test_xmsg.ProjectTest._edit_state_of

    def _env(self):
        c = self._clones()
        self._apply_env(c)
        c.state = self.root / "watch-state"
        c.folder = c.state / "mirrors/alpha/gpu" / c.row["space"]
        c.files = c.folder / "files"
        return c

    def run_mirror(self, c, *args, code=0):
        res = subprocess.run([test_xmsg.CLI, "--root", self.root, "--project", self.project, *args],
                             env=c.env, capture_output=True, text=True, timeout=90)
        self.assertEqual(res.returncode, code, res.stdout + res.stderr)
        return json.loads(res.stdout) if res.stdout.strip() else res.stderr

    def pull(self, c, *flags, code=0):
        return self.run_mirror(c, "mirror-pull", *flags, code=code)["spaces"][0]

    def status(self, c):
        return self.run_mirror(c, "mirror-status")["spaces"][0]

    def mirrored(self, c):
        return sorted(str(p.relative_to(c.files)) for p in c.files.rglob("*") if p.is_file() or p.is_symlink())

    def direct(self, c, between=None, project="alpha", **more):
        """pull_space in this process; `between(command)` runs before each call, to change things mid-pass."""
        def invoke(command, *, data=None, limit=None, env=None):
            if between:
                between(command)
            return subprocess.run(command, input=data, capture_output=True, check=True, timeout=limit,
                                  env=env or c.env).stdout

        previous = os.environ["PATH"]
        os.environ["PATH"] = c.env["PATH"]
        try:
            c.state.mkdir(mode=0o700, exist_ok=True)
            return mirror.pull_space(c.state, project, c.row, apply=True, invoke_fn=invoke, **more)
        finally:
            os.environ["PATH"] = previous

    @staticmethod
    def write(root, path, data=b"x"):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def test_filters_keep_source_files_and_refuse_secrets_data_and_unsafe_names(self):
        for path in ("tokenizer.py", "work/keys_util.py", "a/outputs/notes.md", "src/Makefile", "README", "x.env.py"):
            self.assertIsNone(mirror.rejected(path), path)
        cases = {
            "secret": (".env", "a/.env.local", "id_rsa.txt", "conf/secrets.yaml", "auth.json", "k/server.pem", ".netrc"),
            "excluded_dir": ("node_modules/a.js", "a/__pycache__/b.py", ".git/config", ".oms/x.json", "outputs/a.txt",
                             "slurm-1.out"),
            "data_or_binary": ("model.pt", "a/b.PDB", "x.tar", "y.csv.gz"),
            "type_not_allowed": ("a.png", "noext", "x.exe"),
            "bad_path": ("../a.py", "/etc/a.py", "a/./b.py", "a\x00.py", "a\n.py", "a//b.py"),
        }
        for reason, paths in cases.items():
            for path in paths:
                self.assertEqual(mirror.rejected(path), reason, repr(path))

    def test_names_that_one_disk_entry_would_hold_are_all_left_out(self):
        composed, split = "한.py", unicodedata.normalize("NFD", "한.py")
        self.assertEqual(mirror.collisions([composed, split, "ok.py"]), {composed, split})
        self.assertEqual(mirror.collisions(["a.py", "A.py", "b.py"]), {"a.py", "A.py"})
        self.assertEqual(mirror.collisions(["Dir/x.py", "dir/y.py", "z.py"]), {"Dir/x.py", "dir/y.py"})
        self.assertEqual(mirror.collisions(["Lib", "lib/a.py"]), {"Lib", "lib/a.py"})
        self.assertEqual(mirror.collisions(["dir/x.py", "dir/y.py"]), set())

    def test_chunks_keep_each_encoded_answer_under_the_wire_limit(self):
        files = [{"path": f"f{i}.txt", "size": mirror.FILE_LIMIT} for i in range(7)]
        groups = list(mirror.chunks(files))
        self.assertEqual([p for g in groups for p in g], [f["path"] for f in files])
        self.assertTrue(all(len(g) * mirror.FILE_LIMIT * 4 / 3 < mirror.WIRE_LIMIT for g in groups))
        self.assertGreater(len(groups), 2)

    def test_policy_is_off_by_default_fail_closed_and_rows_leave_out_unusable_hosts(self):
        self.assertEqual(mirror.mirror_policy(None), (False, 30))
        for raw in ("on", {"auto_mirror": "on"}, {"auto_mirror": 1}, {"mirror_interval_sec": 14},
                    {"mirror_interval_sec": 86401}, {"mirror_interval_sec": "30"}, {"mirror_interval_sec": True}):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                mirror.mirror_policy(raw)
        rows = [{"host": h, "space": "sp" + "a" * 32, "repo": "~/r"} for h in ("local", "ro", "no", "new", "gpu")]
        rows.append({"host": "gpu", "space": "sp" + "b" * 32, "repo": None})
        hosts = {"ro": {"allow_write": False}, "gpu": {}}
        limits = merge_limits({"denied_hosts": ["no"], "hosts": hosts})
        self.assertEqual([r["host"] for r in mirror.mirror_rows(rows, limits)], ["ro", "new", "gpu"])
        limits = merge_limits({"strict_hosts": True, "hosts": hosts})
        self.assertEqual([r["host"] for r in mirror.mirror_rows(rows, limits)], ["ro", "gpu"])

        self.cli("init-project", "--expect", "w1")
        self.cli("config", "--auto-mirror", "on", "--mirror-interval", "15")
        policy = self.cli("config", "--auto-sync", "on")["policy"]
        self.assertEqual((policy["auto_mirror"], policy["mirror_interval_sec"]), (True, 15))
        self.assertNotIn("auto_mirror", self.cli("board")["policy"])
        self.cli("config", "--mirror-interval", "5", error="mirror_interval_sec")

    def test_pull_copies_only_uncommitted_source_and_a_dry_run_writes_nothing(self):
        c = self._env()
        for path in ("kept.py", "mod.py", "gone.py", "old.py", "staged.py"):
            c.commit(c.server, path, b"v1 " + path.encode())
        self.write(c.server, "mod.py", b"v2")
        self.write(c.server, "staged.py", b"v2 staged")
        c.git(c.server, "add", "staged.py")
        (c.server / "gone.py").unlink()
        c.git(c.server, "mv", "old.py", "new.py")
        for path in ("pkg/deep/tokenizer.py", ".env", "weights.pt", "plot.png"):
            self.write(c.server, path)
        self.write(c.server, "big.txt", b"x" * (mirror.FILE_LIMIT + 1))
        outside = self.root / "outside.txt"
        outside.write_text("not mirrored")
        (c.server / "link.py").symlink_to(outside)
        os.link(outside, c.server / "hard.txt")
        before = test_xmsg.ProjectTest._everything(c.server)

        out = self.pull(c)
        want = ["mod.py", "new.py", "pkg/deep/tokenizer.py", "staged.py"]
        self.assertEqual((out["status"], sorted(out["add"]), out["delete"]), ("planned", want, []))
        self.assertFalse((c.state / "mirrors").exists())
        self.assertEqual(self.status(c)["status"], "never")
        error = self.run_mirror(c, "mirror-pull", "--apply", "--state-dir", str(c.mac / "state"), code=1)
        self.assertIn("inside a git", error)
        self.assertFalse((c.mac / "state").exists())

        out = self.pull(c, "--apply")
        self.assertEqual((out["status"], out["written"], out["deleted"], out["conflicts"]), ("synced", 4, 0, []))
        self.assertEqual(self.mirrored(c), want)
        self.assertEqual((c.files / "mod.py").read_bytes(), b"v2")
        self.assertEqual(dict(out["excluded"]), {
            ".env": "secret", "weights.pt": "data_or_binary", "plot.png": "type_not_allowed", "big.txt": "too_big",
            "link.py": "not_regular", "hard.txt": "hardlink"})
        for path in (c.folder, c.files, c.files / "pkg/deep"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)
        for path in (c.files / "mod.py", c.folder / ".mirror-manifest.json"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path)
        shown = self.status(c)
        self.assertEqual((shown["status"], shown["path"], shown["managed_count"], shown["deleted_tombstones"]),
                         ("synced", str(c.files), 4, ["gone.py", "old.py"]))
        self.assertEqual(shown["base_head"], c.git(c.server, "rev-parse", "HEAD"))
        self.assertEqual(test_xmsg.ProjectTest._everything(c.server), before)
        again = self.pull(c, "--apply")
        self.assertEqual((again["status"], again["written"], again["deleted"]), ("synced", 0, 0))

        # Reverted and removed on the server at the same HEAD: the copies go, and their empty folders too.
        c.git(c.server, "checkout", "-q", "mod.py")
        (c.server / "pkg/deep/tokenizer.py").unlink()
        out = self.pull(c, "--apply")
        self.assertEqual((out["status"], out["deleted"]), ("synced", 2))
        self.assertEqual(self.mirrored(c), ["new.py", "staged.py"])
        self.assertFalse((c.files / "pkg").exists())

    def test_a_commit_keeps_the_copies_until_the_mac_holds_it(self):
        c = self._env()
        self.write(c.server, "a.py", b"work")
        self.pull(c, "--apply")
        c.git(c.server, "add", "a.py")
        c.git(c.server, "commit", "-qm", "a")
        out = self.pull(c, "--apply")
        self.assertEqual((out["status"], out["stale"], out["deleted"]), ("stale", ["a.py"], 0))
        self.assertEqual((c.files / "a.py").read_bytes(), b"work")
        self.assertEqual(self.status(c)["stale_files"], ["a.py"])
        c.git(c.mac, "fetch", "-q", str(c.server), "main")
        c.git(c.mac, "update-ref", "refs/xmsg/held", "FETCH_HEAD")
        out = self.pull(c, "--apply")
        self.assertEqual((out["status"], out["stale"], out["deleted"]), ("synced", [], 1))
        self.assertEqual(self.mirrored(c), [])

    def test_local_edits_in_the_mirror_are_never_overwritten_or_removed(self):
        c = self._env()
        self.write(c.server, "a.py", b"one")
        self.write(c.server, "b.py", b"one")
        self.write(c.server, "sub/c.py", b"one")
        self.pull(c, "--apply")
        (c.files / "a.py").write_bytes(b"mine")
        (c.files / "b.py").write_bytes(b"mine")
        self.write(c.server, "a.py", b"two")
        (c.server / "b.py").unlink()
        out = self.pull(c, "--apply")
        self.assertEqual((out["status"], out["conflicts"]), ("stale", ["a.py", "b.py"]))
        self.assertEqual(((c.files / "a.py").read_bytes(), (c.files / "b.py").read_bytes()), (b"mine", b"mine"))

        # A folder of the mirror swapped for a link: nothing goes through it, and the pass changes nothing else.
        outside = self.root / "outside"
        outside.mkdir()
        (c.files / "sub/c.py").unlink()
        (c.files / "sub").rmdir()
        (c.files / "sub").symlink_to(outside)
        self.write(c.server, "sub/c.py", b"two")
        self.write(c.server, "d.py", b"new")
        out = self.pull(c, "--apply", code=1)
        self.assertEqual((out["status"], out["error"]), ("error", "size_unknown"))
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((c.files / "d.py").exists())

    def test_failures_and_a_partial_or_different_listing_delete_nothing(self):
        c = self._env()
        self.write(c.server, "a.py", b"one")
        self.pull(c, "--apply")
        (c.server / "a.py").unlink()

        (c.bin / "down-gpu").write_text("")
        out = self.pull(c, "--apply", code=1)
        self.assertEqual((out["status"], out["error"]), ("error", "unreachable"))
        shown = self.status(c)
        self.assertEqual((shown["status"], shown["error"], shown["managed_count"]), ("error", "unreachable", 1))
        (c.bin / "down-gpu").unlink()

        c.git(c.server, "checkout", "-qb", "topic")
        out = self.pull(c, "--apply")
        self.assertEqual((out["stale"], out["deleted"]), (["a.py"], 0))
        c.git(c.server, "checkout", "-q", "main")
        c.git(c.server, "config", "remote.origin.url", "git@example.org:o/other")
        self.assertEqual(self.pull(c, "--apply")["stale"], ["a.py"])
        c.git(c.server, "config", "remote.origin.url", "git@example.org:o/r")

        for i in range(mirror.COUNT_LIMIT + 1):
            (c.server / f"n{i:04}.txt").write_bytes(b"n")
        out = self.pull(c, "--apply")
        left_out = [f"n{i:04}.txt" for i in (mirror.COUNT_LIMIT - 1, mirror.COUNT_LIMIT)]  # a.py takes one place
        self.assertEqual((out["status"], out["truncated"], out["overflow"], out["deleted"]), ("stale", True, left_out, 0))
        self.assertTrue((c.files / "a.py").is_file())
        self.assertEqual(self.status(c)["managed_count"], mirror.COUNT_LIMIT)

    def test_a_head_or_file_that_changes_during_the_transfer_is_not_written(self):
        c = self._env()
        self.write(c.server, "a.py", b"one")
        self.write(c.server, "b.py", b"one")

        def edit(command):
            if "fetch" in command:
                self.write(c.server, "a.py", b"changed")

        out = self.direct(c, edit)
        self.assertEqual((out["status"], out["changed_during_transfer"], out["written"]), ("stale", ["a.py"], 1))
        self.assertEqual(self.mirrored(c), ["b.py"])

        def commit(command):
            if "fetch" in command:
                c.commit(c.server, "other.py")

        before = (c.files / "b.py").read_bytes()
        self.write(c.server, "b.py", b"two")
        out = self.direct(c, commit)
        self.assertEqual((out["status"], out["error"]), ("error", "head_changed"))
        self.assertEqual((c.files / "b.py").read_bytes(), before)

    def test_several_large_files_arrive_in_chunks(self):
        c = self._env()
        data = {f"big{i}.txt": bytes([65 + i]) * (mirror.FILE_LIMIT - 1) for i in range(4)}
        for path, body in data.items():
            self.write(c.server, path, body)
        calls = []
        out = self.direct(c, lambda command: calls.append("fetch" in command))
        self.assertEqual((out["status"], out["written"]), ("synced", 4))
        self.assertGreater(sum(calls), 1)
        self.assertTrue(all((c.files / path).read_bytes() == body for path, body in data.items()))

    def test_one_space_is_pulled_by_one_process_at_a_time(self):
        c = self._env()
        self.write(c.server, "a.py")
        self.pull(c, "--apply")
        fd = open_lock(c.folder / ".mirror.lock", 10 ** 12)
        try:
            self.write(c.server, "b.py")
            self.assertEqual(self.pull(c, "--apply", code=1)["status"], "busy")
            self.assertEqual(self.mirrored(c), ["a.py"])
        finally:
            os.close(fd)
        self.assertEqual(self.pull(c, "--apply")["written"], 1)

    def test_a_file_that_is_not_the_manifests_is_never_taken_over_or_removed(self):
        c = self._env()
        self.write(c.server, "a.py", b"one")
        self.pull(c, "--apply")
        self.write(c.files, "mine.py", b"same")
        self.write(c.server, "mine.py", b"same")
        out = self.pull(c, "--apply")
        self.assertEqual((out["status"], out["conflicts"], out["written"]), ("stale", ["mine.py"], 0))
        self.assertEqual(self.status(c)["managed_count"], 1)
        (c.server / "mine.py").unlink()
        self.assertEqual(self.pull(c, "--apply")["deleted"], 0)
        self.assertEqual((c.files / "mine.py").read_bytes(), b"same")

    def test_a_copy_edited_while_files_are_fetched_is_not_removed(self):
        c = self._env()
        self.write(c.server, "gone.py", b"one")
        self.pull(c, "--apply")
        (c.server / "gone.py").unlink()
        self.write(c.server, "new.py", b"new")

        def edit(command):
            if "fetch" in command:
                (c.files / "gone.py").write_bytes(b"mine")

        out = self.direct(c, edit)
        self.assertEqual((out["conflicts"], out["deleted"], out["written"]), (["gone.py"], 0, 1))
        self.assertEqual((c.files / "gone.py").read_bytes(), b"mine")

    def test_an_incomplete_transfer_removes_nothing(self):
        c = self._env()
        self.write(c.server, "old.py", b"body")
        self.pull(c, "--apply")
        (c.server / "old.py").rename(c.server / "new.py")

        def edit(command):
            if "fetch" in command:
                self.write(c.server, "new.py", b"changed")

        out = self.direct(c, edit)
        self.assertEqual((out["changed_during_transfer"], out["deleted"], out["stale"]), (["new.py"], 0, ["old.py"]))
        self.assertEqual(self.mirrored(c), ["old.py"])
        self.assertEqual(self.direct(c)["deleted"], 1)
        self.assertEqual(self.mirrored(c), ["new.py"])

    def test_a_temporary_name_is_always_a_new_file(self):
        c = self._env()
        self.write(c.server, "first.py")
        self.pull(c, "--apply")
        outside = self.root / "outside.txt"
        outside.write_bytes(b"keep")
        os.link(outside, c.files / f".mirror-tmp-{os.getpid()}")
        os.link(outside, c.files / ".mirror-tmp-taken")
        self.write(c.server, "a.py", b"a")
        self.assertEqual(self.direct(c)["written"], 1)
        self.write(c.server, "b.py", b"b")
        with patch.object(mirror.secrets, "token_hex", return_value="taken"):
            self.assertEqual(self.direct(c)["conflicts"], ["b.py"])
        self.assertEqual(outside.read_bytes(), b"keep")
        self.assertTrue((c.files / ".mirror-tmp-taken").exists())

    def test_unsafe_places_and_names_are_refused_before_anything_is_created(self):
        c = self._env()
        row = dict(c.row, mac_repo=None)

        def pull(state, project="alpha", **more):
            with self.assertRaises(ValueError):
                mirror.pull_space(state, project, row, apply=True, invoke_fn=self.fail, **more)

        for marker in mirror.MARKERS:
            top = self.root / f"in{marker}"
            (top / marker).mkdir(parents=True)
            pull(top / "deep/state")
            self.assertFalse((top / "deep").exists())
        plain = self.root / "plain"
        pull(plain / "state", clones=[str(plain)])  # a bound folder without any marker
        for project in ("..", "a/b", "", "a\0", "A"):
            pull(self.root / "other", project=project)
        for bad in (dict(row, host=".."), dict(row, host="a/b"), dict(row, space="..")):
            with self.assertRaises(ValueError):
                mirror.pull_space(self.root / "other", "alpha", bad, apply=True, invoke_fn=self.fail)
        self.assertFalse(plain.exists() or (self.root / "other").exists())

    def test_the_limits_count_the_copies_that_stay(self):
        c = self._env()
        for name in ("a.py", "b.py", "c.py"):
            self.write(c.server, name, b"12")
        with patch.object(mirror, "COUNT_LIMIT", 3):
            self.assertEqual(self.direct(c)["written"], 3)
            # a.py is kept for its local edit, so the three listed files do not fit: nothing is removed either.
            (c.files / "a.py").write_bytes(b"mine")
            (c.server / "a.py").unlink()
            (c.server / "c.py").unlink()
            self.write(c.server, "d.py", b"d")
            self.write(c.server, "e.py", b"e")
            out = self.direct(c)
            self.assertEqual((out["status"], out["truncated"], out["overflow"], out["deleted"], out["written"]),
                             ("stale", True, ["d.py", "e.py"], 0, 0))
            self.assertEqual(self.mirrored(c), ["a.py", "b.py", "c.py"])
        c.commit(c.server, "done.py")  # every copy is now stale until the Mac holds the commit
        self.write(c.server, "f.py", b"1234")
        with patch.object(mirror, "TOTAL_LIMIT", 9):
            out = self.direct(c)
        self.assertEqual((out["overflow"], out["deleted"], out["written"]), (["f.py"], 0, 0))

    def test_watch_and_pull_check_the_state_folder_before_creating_it(self):
        c = self._env()
        plain = self.root / "plain"  # bound as a Mac clone, with no marker of its own
        plain.mkdir()
        self._edit_state_of("alpha", lambda st: st.update(spaces=[dict(c.row, mac_repo=str(plain))]))
        for state, message in ((c.mac / "state", "inside a git"), (plain / "state", "inside a bound clone")):
            for command in (("watch", "--once"), ("mirror-pull", "--apply")):
                error = self.run_mirror(c, *command, "--state-dir", str(state), code=1)
                self.assertIn(message, error)
                self.assertFalse(state.exists(), command)
        home = self.root / "dotfiles-home"
        (home / ".git").mkdir(parents=True)
        env = dict(c.env, HOME=str(home))
        del env["HERDR_XMSG_STATE_DIR"]
        res = subprocess.run([test_xmsg.CLI, "--root", self.root, "--project", "alpha", "watch", "--once"], env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertFalse((home / ".local").exists())
        self._edit_state_of("alpha", lambda st: st.update(spaces=[dict(c.row, space="..")]))
        self.assertIn("invalid host or space", self.run_mirror(c, "mirror-pull", "--apply", code=1))
        self.assertFalse(c.state.exists())

    def test_a_planned_removal_frees_no_room_and_a_full_mirror_still_cleans_up(self):
        c = self._env()
        for name in ("a.py", "b.py", "c.py"):
            self.write(c.server, name, b"12")
        with patch.object(mirror, "COUNT_LIMIT", 3):
            self.direct(c)
            (c.server / "a.py").unlink()
            (c.server / "b.py").unlink()
            self.write(c.server, "d.py", b"d")
            self.write(c.server, "e.py", b"e")
            out = self.direct(c)
            self.assertEqual((out["overflow"], out["truncated"], out["deleted"], out["written"]),
                             (["d.py", "e.py"], True, 0, 0))
            self.assertEqual(self.mirrored(c), ["a.py", "b.py", "c.py"])
            (c.server / "d.py").unlink()
            (c.server / "e.py").unlink()
            out = self.direct(c)  # only removals: nothing to make room for
        self.assertEqual((out["truncated"], out["deleted"]), (False, 2))
        self.assertEqual(self.mirrored(c), ["c.py"])

    def test_the_limits_use_the_size_on_disk_and_a_limit_met_while_writing_removes_nothing(self):
        c = self._env()
        self.write(c.server, "a.py", b"1")
        self.write(c.server, "b.py", b"1")
        self.pull(c, "--apply")
        with patch.object(mirror, "TOTAL_LIMIT", 10):
            (c.files / "b.py").write_bytes(b"123456789")  # grown here: the manifest still says 1 byte
            self.write(c.server, "c.py", b"123")
            out = self.direct(c)
            self.assertEqual((out["overflow"], out["truncated"], out["written"]), (["c.py"], True, 0))
            (c.files / "b.py").write_bytes(b"1")
            (c.server / "a.py").unlink()
            calls = []

            def grow():  # after the plan was made, before the first write
                calls.append(None)
                if len(calls) == 2:
                    (c.files / "b.py").write_bytes(b"123456789")

            out = self.direct(c, check=grow)
        self.assertEqual((out["overflow"], out["truncated"], out["written"], out["deleted"], out["stale"]),
                         (["c.py"], True, 0, 0, ["a.py"]))
        self.assertEqual(self.mirrored(c), ["a.py", "b.py"])

    def test_a_rename_that_only_changes_case_arrives_in_one_pass(self):
        c = self._env()
        self.write(c.server, "Name.py", b"body")
        self.pull(c, "--apply")
        (c.server / "Name.py").rename(c.server / "name.py")
        out = self.pull(c, "--apply")
        self.assertEqual((out["status"], out["written"], out["deleted"]), ("synced", 1, 1))
        self.assertEqual(self.mirrored(c), ["name.py"])

    def test_a_size_that_cannot_be_read_stops_the_pass(self):
        c = self._env()
        self.write(c.server, "sub/a.py", b"a")
        self.pull(c, "--apply")
        self.write(c.server, "new.py", b"n")
        (c.server / "sub/a.py").unlink()  # only new.py is listed, and sub/a.py cannot be counted
        (c.files / "sub").chmod(0)
        try:
            with patch.object(mirror, "COUNT_LIMIT", 1):
                out = self.direct(c)
        finally:
            (c.files / "sub").chmod(0o700)
        self.assertEqual((out["status"], out["error"]), ("error", "size_unknown"))
        self.assertEqual(self.mirrored(c), ["sub/a.py"])

    def test_a_case_rename_keeps_the_old_name_until_the_new_one_is_in_place(self):
        c = self._env()
        self.write(c.server, "Name.py", b"old")
        self.write(c.server, "other.py", b"1")
        self.pull(c, "--apply")
        (c.server / "Name.py").rename(c.server / "name.py")
        (c.server / "name.py").write_bytes(b"newnew")
        calls = []

        def grow():  # another copy grows after the plan was made: the new name no longer fits
            calls.append(None)
            if len(calls) == 2:
                (c.files / "other.py").write_bytes(b"12345678")

        with patch.object(mirror, "TOTAL_LIMIT", 10):
            out = self.direct(c, check=grow)
        self.assertEqual((out["overflow"], out["truncated"], out["written"], out["deleted"]), (["name.py"], True, 0, 0))
        self.assertEqual((self.mirrored(c), (c.files / "Name.py").read_bytes()), (["Name.py", "other.py"], b"old"))

        (c.files / "other.py").write_bytes(b"1")
        taken = c.files / ".mirror-tmp-taken"
        taken.write_bytes(b"")
        with patch.object(mirror.secrets, "token_hex", return_value="taken"):  # the new content cannot be written
            out = self.direct(c)
        taken.unlink()
        self.assertEqual((out["conflicts"], out["deleted"]), (["name.py"], 0))
        self.assertEqual((c.files / "Name.py").read_bytes(), b"old")
        out = self.direct(c)
        self.assertEqual((out["status"], out["written"], out["deleted"]), ("synced", 1, 1))
        self.assertEqual((self.mirrored(c), (c.files / "name.py").read_bytes()), (["name.py", "other.py"], b"newnew"))

    def test_a_copy_that_grows_while_a_file_is_synced_keeps_the_original_and_removes_nothing(self):
        c = self._env()
        for name, body in (("Name.py", b"old"), ("other.py", b"1"), ("gone.py", b"1")):
            self.write(c.server, name, body)
        self.pull(c, "--apply")
        (c.server / "Name.py").rename(c.server / "name.py")
        (c.server / "name.py").write_bytes(b"newnew")
        sync = os.fsync

        def grow_while_syncing(fd):
            sync(fd)
            if any(c.files.glob(".mirror-tmp-*")):
                (c.files / "other.py").write_bytes(b"123456")

        with patch.object(mirror, "TOTAL_LIMIT", 11), patch.object(mirror.os, "fsync", grow_while_syncing):
            out = self.direct(c)  # planned with 3 + 1 + 1 on disk plus 6; during the sync it becomes 3 + 6 + 1 plus 3
        self.assertEqual((out["overflow"], out["truncated"], out["written"], out["deleted"], out["conflicts"]),
                         (["name.py"], True, 0, 0, []))
        self.assertEqual((self.mirrored(c), (c.files / "Name.py").read_bytes()),
                         (["Name.py", "gone.py", "other.py"], b"old"))

        (c.files / "other.py").write_bytes(b"1")
        (c.server / "name.py").rename(c.server / "Name.py")
        (c.server / "gone.py").unlink()
        self.write(c.server, "add.py", b"123")
        with patch.object(mirror, "TOTAL_LIMIT", 12), patch.object(mirror.os, "fsync", grow_while_syncing):
            out = self.direct(c)  # a plain write: noticed after it, and the removal waits
        self.assertEqual((out["status"], out["truncated"], out["deleted"], out["stale"]),
                         ("stale", True, 0, ["gone.py"]))
        self.assertTrue((c.files / "gone.py").exists())

    def test_past_a_limit_even_a_change_of_the_same_size_renames_and_removes_nothing(self):
        c = self._env()
        for name, body in (("Name.py", b"old"), ("other.py", b"1"), ("gone.py", b"1")):
            self.write(c.server, name, body)
        self.pull(c, "--apply")
        (c.server / "Name.py").rename(c.server / "name.py")
        (c.server / "name.py").write_bytes(b"new")
        sync = os.fsync

        def grow_while_syncing(fd):
            sync(fd)
            if any(c.files.glob(".mirror-tmp-*")):
                (c.files / "other.py").write_bytes(b"123456")

        with patch.object(mirror, "TOTAL_LIMIT", 9), patch.object(mirror.os, "fsync", grow_while_syncing):
            out = self.direct(c)  # 3 + 6 + 1 on disk: past the limit, though the rename adds nothing
        self.assertEqual((out["overflow"], out["truncated"], out["written"], out["deleted"]),
                         (["name.py"], True, 0, 0))
        self.assertEqual((c.files / "Name.py").read_bytes(), b"old")

        (c.files / "other.py").write_bytes(b"1")
        (c.server / "name.py").rename(c.server / "Name.py")  # now an update of the same size
        (c.server / "gone.py").unlink()
        with patch.object(mirror, "TOTAL_LIMIT", 9), patch.object(mirror.os, "fsync", grow_while_syncing):
            out = self.direct(c)
        self.assertEqual((out["truncated"], out["written"], out["deleted"], out["stale"]), (True, 1, 0, ["gone.py"]))
        self.assertTrue((c.files / "gone.py").exists())

    def test_a_pass_stopped_between_two_writes_keeps_what_it_recorded(self):
        c = self._env()
        self.write(c.server, "sub/old.py", b"1")
        self.pull(c, "--apply")
        self.write(c.server, "a.py", b"a")
        self.write(c.server, "b.py", b"b")
        (c.server / "sub/old.py").unlink()
        sync = os.fsync

        def lock_while_syncing(fd):
            sync(fd)
            if (c.files / "a.py").exists() and any(c.files.glob(".mirror-tmp-*")):
                (c.files / "sub").chmod(0)

        try:
            with patch.object(mirror.os, "fsync", lock_while_syncing):
                out = self.direct(c)
        finally:
            (c.files / "sub").chmod(0o700)
        self.assertEqual((out["status"], out["error"]), ("error", "size_unknown"))
        out = self.direct(c)
        self.assertEqual((out["status"], out["conflicts"], out["deleted"]), ("synced", [], 1))
        self.assertEqual(self.mirrored(c), ["a.py", "b.py"])

    def test_paused_projects_are_protected_and_bad_ids_get_no_child(self):
        c = self._env()
        plain = self.root / "plain"
        plain.mkdir()
        for status in ("paused", "archived"):
            self._apply_env(c, status)
            self._edit_state_of(status, lambda st: st.update(status=status, spaces=[dict(c.row, mac_repo=str(plain))]))
            self.project = "alpha"
            error = self.run_mirror(c, "watch", "--once", "--state-dir", str(plain / "state"), code=1)
            self.assertIn("inside a bound clone", error)
            self.assertFalse((plain / "state").exists())
            self._edit_state_of(status, lambda st: st.update(spaces=[]))
        self.cli("config", "--auto-mirror", "on")
        self._edit_state_of("alpha", lambda st: st.update(spaces=[dict(c.row, space="..")]))
        out = self.run_mirror(c, "watch", "--once")
        self.assertEqual(out["mirror"]["alpha"]["gpu/.."]["error"], "invalid host or space id")
        out = self.run_mirror(c, "mirror-row", "--host", "gpu", "--space", "..", "--state-dir", str(c.state / "new"),
                              "--watch-gen", "g", "--watch-pid", str(os.getpid()))
        self.assertEqual((out["status"], out["error"]), ("error", "invalid host or space id"))
        self.assertFalse((c.state / "mirrors").exists() or (c.state / "new").exists())

    def test_a_smaller_version_that_does_not_arrive_frees_no_room(self):
        c = self._env()
        self.write(c.server, "b.py", b"12345678")
        with patch.object(mirror, "TOTAL_LIMIT", 10):
            self.direct(c)
            self.write(c.server, "b.py", b"12")
            self.write(c.server, "c.py", b"123")

            def edit(command):
                if "fetch" in command:
                    self.write(c.server, "b.py", b"34")

            out = self.direct(c, edit)
        self.assertEqual((out["overflow"], out["truncated"], out["written"]), (["c.py"], True, 0))
        self.assertEqual(self.mirrored(c), ["b.py"])

    def test_the_copy_is_looked_at_again_after_the_temporary_file_is_synced(self):
        c = self._env()
        self.write(c.server, "a.py", b"one")
        self.pull(c, "--apply")
        self.write(c.server, "a.py", b"two")
        sync = os.fsync
        writing = lambda: any(c.files.glob(".mirror-tmp-*"))

        def stop():
            if writing():
                raise ValueError("stopped")

        with self.assertRaisesRegex(ValueError, "stopped"):
            self.direct(c, check=stop)
        self.assertEqual(((c.files / "a.py").read_bytes(), self.mirrored(c)), (b"one", ["a.py"]))

        def edit_while_syncing(fd):
            sync(fd)
            if writing():
                (c.files / "a.py").write_bytes(b"mine")

        with patch.object(mirror.os, "fsync", edit_while_syncing):
            out = self.direct(c)
        self.assertEqual((out["conflicts"], out["written"]), (["a.py"], 0))
        self.assertEqual(((c.files / "a.py").read_bytes(), self.mirrored(c)), (b"mine", ["a.py"]))

    def test_every_change_is_checked_and_a_stopped_pass_resumes(self):
        c = self._env()
        self.write(c.server, "a.py", b"a")
        self.write(c.server, "b.py", b"b")

        def gone():
            if (c.files / "a.py").exists():
                raise ValueError("stopped")

        with self.assertRaisesRegex(ValueError, "stopped"):
            self.direct(c, check=gone)
        self.assertEqual(self.mirrored(c), ["a.py"])
        self.assertEqual(self.status(c)["error"], "interrupted")
        out = self.direct(c)
        self.assertEqual((out["status"], out["written"], out["conflicts"]), ("synced", 1, []))

    def test_a_mirror_child_waits_for_the_one_child_lock(self):
        c = self._env()
        self.write(c.server, "a.py")
        self.cli("config", "--auto-mirror", "on")
        c.state.mkdir(mode=0o700)
        fd = open_lock(c.state / "code_sync.lock", 10 ** 12)
        try:
            out = self.run_mirror(c, "mirror-row", "--host", "gpu", "--space", c.row["space"], "--state-dir",
                                  str(c.state), "--watch-gen", "g", "--watch-pid", str(os.getpid()))
        finally:
            os.close(fd)
        self.assertEqual(out["status"], "busy")
        self.assertFalse((c.state / "mirrors").exists())

    def test_watch_mirrors_when_on_and_a_child_without_its_watch_writes_nothing(self):
        c = self._env()
        self.write(c.server, "a.py", b"one")
        watch = lambda: self.run_mirror(c, "watch", "--once")
        self.assertNotIn("mirror", watch())
        self.assertFalse((c.state / "mirrors").exists())
        self.cli("config", "--auto-mirror", "on")
        key = f"gpu/{c.row['space']}"
        self.assertEqual(watch()["mirror"]["alpha"][key], {"status": "synced", "error": None})
        self.assertEqual(self.mirrored(c), ["a.py"])

        self.write(c.server, "b.py")
        out = self.run_mirror(c, "mirror-row", "--host", "gpu", "--space", c.row["space"], "--state-dir",
                              str(c.state), "--watch-gen", "old", "--watch-pid", str(os.getpid()))
        self.assertEqual(out["status"], "error")
        self.assertIn("watch", out["error"])
        self.assertEqual(self.mirrored(c), ["a.py"])

        # Both kinds of child run in one cycle: the commit's ref reaches the Mac first, so the copy of it goes.
        self.cli("config", "--auto-code-sync", "server-to-mac")
        c.commit(c.server, "done.py")  # commits a.py and b.py too
        out = watch()
        self.assertEqual(out["code_sync"]["alpha"][key]["status"], "applied")
        self.assertEqual(out["mirror"]["alpha"][key]["status"], "synced")
        self.assertEqual(self.mirrored(c), [])


class SupervisorTest(unittest.TestCase):
    SPACE = "sp" + "a" * 32

    def _sync(self, answer, clock):
        targets = lambda: [{"project": "p", "interval": 30, "rows": [{"host": "h", "space": self.SPACE}]}]
        command = lambda target, row: [sys.executable, "-c", f"print({json.dumps(answer)!r})"]
        return mirror.MirrorSync(targets, command, now=lambda: clock[0], mono=lambda: clock[0])

    def _run(self, sync):
        sync.tick()
        if sync.child:
            sync.child["process"].wait(10)
            sync.tick(start=False)

    def test_a_failing_space_backs_off_and_a_good_one_keeps_its_interval(self):
        for answer, waits in (({"status": "error"}, (60, 120, 240)), ({"status": "synced"}, (30, 30, 30))):
            clock = [1000.0]
            sync = self._sync(answer, clock)
            for wait in waits:
                self._run(sync)
                self.assertEqual(sync.due["p", f"h/{self.SPACE}"][0] - clock[0], wait, answer)
                clock[0] += wait

    def test_the_two_supervisors_take_turns_in_one_slot(self):
        clock = [1000.0]
        first, second = (self._sync({"status": "synced"}, clock) for _ in range(2))
        children = mirror.Children(first, second)
        order = []
        for _ in range(2):
            children.tick(once=True)
            self.assertEqual(sum(bool(m.child) for m in (first, second)), 1)
            member = first if first.child else second
            order.append(member)
            member.child["process"].wait(10)
        children.tick(once=True)
        self.assertEqual(order, [first, second])
        self.assertFalse(children.running)


if __name__ == "__main__":
    unittest.main()
