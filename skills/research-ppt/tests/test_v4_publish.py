"""Tests for v4/publish.py: outputs swapped in as one unit, never over an input (stdlib only)."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for entry in (str(TESTS), str(TESTS.parent / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from test_v4 import V4Case, sha  # noqa: E402
from v4.publish import PublishError, assert_distinct_paths, atomic_publish  # noqa: E402

REPLACE = os.replace


class PublishCase(unittest.TestCase):
    """Two outputs in two folders, staged in a third one."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.deck, self.sheet = self.root / "out/deck.pptx", self.root / "sheets/sheet.png"
        self.staged = {self.scratch / "a": self.deck, self.scratch / "b": self.sheet}
        for source in self.staged:
            source.write_text(f"new {source.name}")

    def write_previous(self) -> None:
        for target in self.staged.values():
            target.parent.mkdir()
            target.write_text(f"old {target.name}")

    def contents(self) -> dict[str, str]:
        """Every file outside the scratch folder, leftovers included."""
        return {str(p.relative_to(self.root)): p.read_text() for p in self.root.rglob("*")
                if p.is_file() and self.scratch not in p.parents}

    def publish_failing(self, fails) -> str:
        def flaky(src, dst):
            if fails(Path(src), Path(dst)):
                raise OSError("simulated")
            return REPLACE(src, dst)

        with mock.patch("os.replace", side_effect=flaky), self.assertRaises(PublishError) as caught:
            atomic_publish(self.staged)
        return str(caught.exception)


class AtomicPublishTests(PublishCase):
    NEW = {"out/deck.pptx": "new a", "sheets/sheet.png": "new b"}
    OLD = {"out/deck.pptx": "old deck.pptx", "sheets/sheet.png": "old sheet.png"}

    def test_new_and_replaced_outputs_leave_nothing_else_behind(self):
        atomic_publish(self.staged)  # the output folders do not exist yet
        self.assertEqual(self.contents(), self.NEW)
        for target in self.staged.values():
            target.write_text("old")
        atomic_publish(self.staged)
        self.assertEqual(self.contents(), self.NEW)

    def test_a_failure_at_any_swap_restores_every_folder(self):
        self.write_previous()
        for step in range(1, 5):  # back up both outputs, then install both
            with self.subTest(step=step):
                calls = []
                message = self.publish_failing(lambda src, dst: calls.append(dst) or len(calls) == step)
                self.assertEqual(self.contents(), self.OLD)
                self.assertIn("previous outputs unchanged", message)

    def test_a_failed_first_publish_removes_what_it_installed(self):
        self.publish_failing(lambda src, dst: dst == self.sheet)
        self.assertEqual(self.contents(), {})

    def test_an_unreadable_staged_file_touches_no_output(self):
        self.write_previous()
        (self.scratch / "b").unlink()
        with self.assertRaises(PublishError):
            atomic_publish(self.staged)
        self.assertEqual(self.contents(), self.OLD)

    def test_a_backup_that_cannot_be_restored_is_kept_and_named(self):
        self.write_previous()
        message = self.publish_failing(
            lambda src, dst: dst == self.sheet or (src.parent.name == "previous" and dst == self.deck))
        kept = {p.read_text(): p for p in self.root.glob("*/.stage-*/previous/*")}
        self.assertEqual(set(kept), set(self.OLD.values()))
        for backup in kept.values():
            self.assertIn(str(backup), message)

    def test_a_new_output_that_cannot_be_removed_is_named_and_the_rest_is_restored(self):
        self.sheet.parent.mkdir()
        self.sheet.write_text("old sheet.png")
        with mock.patch.object(Path, "unlink", side_effect=OSError("simulated")):
            message = self.publish_failing(lambda src, dst: dst == self.sheet and src.parent.name != "previous")
        self.assertEqual(self.contents(), {"out/deck.pptx": "new a", "sheets/sheet.png": "old sheet.png"})
        self.assertIn(f"new output left at {self.deck}", message)
        self.assertNotIn("unchanged", message)

    def test_an_output_inside_another_output_is_refused_before_any_folder_is_made(self):
        for nested in (self.deck / "sheet.png", self.deck / "deeper/sheet.png"):
            for targets in ((self.deck, nested), (nested, self.deck)):
                with self.subTest(targets=targets), self.assertRaises(PublishError):
                    atomic_publish(dict(zip(self.staged, targets)))
                self.assertFalse(self.deck.parent.exists())

    def test_a_folder_that_appears_during_preparation_is_refused_before_the_swap(self):
        self.write_previous()
        copy = shutil.copyfile

        def racing(src, dst):
            if Path(src).name == "b":  # the last copy: the first destination turns into a folder
                self.deck.unlink()
                self.deck.mkdir()
            return copy(src, dst)

        with mock.patch("shutil.copyfile", side_effect=racing), self.assertRaisesRegex(PublishError, "is a folder"):
            atomic_publish(self.staged)
        self.assertTrue(self.deck.is_dir())
        self.assertEqual(self.contents(), {"sheets/sheet.png": "old sheet.png"})

    def test_every_swap_stays_inside_the_output_folder(self):
        """os.replace cannot cross devices, and the scratch folder is often on another one."""
        self.write_previous()
        with mock.patch("os.replace", side_effect=REPLACE) as swap:
            atomic_publish(self.staged)
        self.assertEqual(swap.call_count, 4)
        for src, dst in (call.args for call in swap.call_args_list):
            folder = self.deck.parent if self.deck.parent in Path(src).parents else self.sheet.parent
            self.assertIn(folder, Path(src).parents)
            self.assertIn(folder, Path(dst).parents)

    def test_a_folder_in_the_place_of_an_output_is_refused_untouched(self):
        self.deck.mkdir(parents=True)
        (self.deck / "keep.txt").write_text("keep")
        with self.assertRaisesRegex(PublishError, "is a folder"):
            atomic_publish(self.staged)
        self.assertEqual(self.contents(), {"out/deck.pptx/keep.txt": "keep"})


class DistinctPathTests(PublishCase):
    def setUp(self):
        super().setUp()
        self.source = self.scratch / "a"

    def test_unrelated_paths_pass_whether_or_not_they_exist(self):
        assert_distinct_paths([self.source, self.root / "gone.json"], [self.scratch / "b", self.deck])

    def test_every_alias_of_an_input_is_refused(self):
        (self.root / "folder-link").symlink_to(self.scratch)
        (self.root / "file-link").symlink_to(self.source)
        os.link(self.source, self.root / "hard-link")
        (self.root / "ahead").symlink_to(self.deck)  # nothing exists there yet
        aliases = {self.source: [self.source, self.scratch / "../scratch/a", self.root / "folder-link/a",
                                 self.root / "file-link", self.root / "hard-link"],
                   self.deck: [self.root / "ahead"]}
        for source, outputs in aliases.items():
            for output in outputs:
                with self.subTest(output=output), self.assertRaisesRegex(PublishError, "overwrite"):
                    assert_distinct_paths([source], [output])

    def test_two_outputs_may_not_be_the_same_file(self):
        with self.assertRaises(PublishError):
            assert_distinct_paths([], [self.deck, self.deck.parent / "../out/deck.pptx"])

    def test_a_symlink_loop_is_no_crash(self):
        loop = self.root / "loop"
        loop.symlink_to(loop)
        assert_distinct_paths([self.source], [loop])


class BuildAliasTests(V4Case):
    """build_v4 never writes deck.html or receipt.json over the deck's own inputs."""

    def refuse(self, manifest: Path, protected: Path) -> None:
        before = sha(protected)
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.deck_dir),
                                  "--stage", "a2"), 2)
        self.assertEqual(sha(protected), before)
        self.assertEqual(list(self.deck_dir.glob(".stage-*")), [])

    def test_a_manifest_named_like_an_output_is_refused(self):
        manifest = self.fixture().write().rename(self.deck_dir / "receipt.json")
        self.refuse(manifest, manifest)

    def test_a_source_named_like_an_output_is_refused(self):
        fixture = self.fixture()
        source = (self.deck_dir / "data/metrics.json").rename(self.deck_dir / "receipt.json")
        fixture.manifest["sources"]["S1"]["path"] = source.name
        self.refuse(fixture.write(), source)

    def test_an_output_hard_linked_to_a_source_is_refused(self):
        manifest = self.fixture().write()
        self.out.mkdir()
        os.link(self.deck_dir / "data/metrics.json", self.out / "receipt.json")
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2"), 2)
        self.assertEqual(json.loads((self.out / "receipt.json").read_text())["runs"][1], {"rmsd": 2.5})


if __name__ == "__main__":
    unittest.main(verbosity=2)
