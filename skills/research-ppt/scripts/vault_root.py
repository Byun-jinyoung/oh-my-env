"""Locate the vault that holds SecondBrain/ppt/*, independent of where this skill is installed.

Order (each candidate must contain SecondBrain/ppt/PROJECT.md):
  1. explicit path argument, else the VAULT_ROOT environment variable; when either is
     given it is the only candidate, so a wrong explicit path never falls through to
     a different vault;
  2. the parent of this skill's skills/ directory (a copy kept inside the vault);
  3. the current working directory, then its git toplevel;
  4. $HOME/PROject/vault.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

MARKER = Path("SecondBrain/ppt/PROJECT.md")
SKILL_DIR = Path(__file__).resolve().parents[1]


def _is_vault(path: Path) -> bool:
    return (path / MARKER).is_file()


def _git_toplevel(cwd: Path) -> Path | None:
    try:
        result = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                                capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(result.stdout.strip()) if result.returncode == 0 and result.stdout.strip() else None


def resolve_vault(explicit: str | os.PathLike[str] | None = None) -> Path | None:
    # Absent (None / unset) differs from empty: Path("") is the cwd, which would fall through.
    given = explicit if explicit is not None else os.environ.get("VAULT_ROOT")
    if given is not None:
        if not str(given).strip():
            return None
        path = Path(given).expanduser().resolve()
        return path if _is_vault(path) else None
    cwd = Path.cwd()
    for candidate in (SKILL_DIR.parents[1], cwd, _git_toplevel(cwd), Path.home() / "PROject/vault"):
        if candidate is not None and _is_vault(candidate):
            return candidate.resolve()
    return None
