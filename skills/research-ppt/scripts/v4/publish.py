"""Publish finished files as one unit, and refuse outputs that would overwrite an input (stdlib only)."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterable
from pathlib import Path


class PublishError(OSError):
    """The outputs were not published; the message names every file a failed rollback left behind."""


def _clash(a: Path, b: Path) -> bool:
    """True when both names reach one file, or one would have to be a folder holding the other."""
    real_a, real_b = Path(os.path.realpath(a)), Path(os.path.realpath(b))  # works before either exists
    if real_a == real_b or real_a in real_b.parents or real_b in real_a.parents:
        return True
    try:
        return os.path.samefile(a, b)  # a hard link, or another spelling on this file system
    except OSError:
        return False


def assert_distinct_paths(inputs: Iterable[Path], outputs: Iterable[Path]) -> None:
    """Refuse an output that is, holds or sits inside an input or another output, under any name."""
    taken = list(inputs)
    for output in outputs:
        for other in taken:
            if _clash(output, other):
                raise PublishError(f"output {output} would overwrite or contain {other}, or the reverse: "
                                   "choose another output path")
        taken.append(output)


def _swap(plan: list[tuple[Path, Path, Path]]) -> None:
    """Back every target up, then install every staged file; on a failure undo only what was done.

    One undo step that fails never stops the others.
    """
    moved, placed = [], []
    try:
        for _, target, backup in plan:
            if os.path.lexists(target):
                os.replace(target, backup)
                moved.append(target)
        for ready, target, _ in plan:
            os.replace(ready, target)
            placed.append(target)
    except OSError as error:
        left = []
        for _, target, backup in plan:
            try:
                if target in moved:
                    os.replace(backup, target)
                elif target in placed:
                    target.unlink(missing_ok=True)
            except OSError:
                if target in moved:
                    left.append(f"previous output left in {backup}")
                if target in placed:
                    left.append(f"new output left at {target}")
        raise PublishError(f"cannot write outputs ({error.__class__.__name__}); "
                           + ("; ".join(left) or "previous outputs unchanged")) from error


def atomic_publish(staged: dict[Path, Path]) -> None:
    """Install each staged file (key) at its destination (value), or leave every destination as it was.

    The staged files are copied beside their destinations first, so no swap crosses a device; the
    caller still owns the originals. A backup that cannot be put back stays in `.stage-*/previous`.
    """
    assert_distinct_paths([], staged.values())
    stages: dict[Path, Path] = {}
    plan: list[tuple[Path, Path, Path]] = []
    published = False
    try:
        for source, target in staged.items():
            if target.parent not in stages:
                target.parent.mkdir(parents=True, exist_ok=True)
                stages[target.parent] = Path(tempfile.mkdtemp(prefix=".stage-", dir=target.parent))
                (stages[target.parent] / "previous").mkdir()
            stage = stages[target.parent]
            shutil.copyfile(source, stage / target.name)
            plan.append((stage / target.name, target, stage / "previous" / target.name))
        for target in staged.values():  # after every mkdir, so a folder made just now counts too
            if target.is_dir():
                raise PublishError(f"cannot write outputs: {target} is a folder; previous outputs unchanged")
        _swap(plan)
        published = True
    except PublishError:
        raise
    except OSError as error:
        raise PublishError(f"cannot write outputs ({error.__class__.__name__}); "
                           "previous outputs unchanged") from error
    finally:
        for stage in stages.values():
            if published or not any((stage / "previous").glob("*")):
                shutil.rmtree(stage, ignore_errors=True)
