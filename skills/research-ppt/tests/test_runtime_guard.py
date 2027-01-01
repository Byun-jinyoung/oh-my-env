from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import validate_contract

WRAPPER = SCRIPT_DIR / "officecli_safe.sh"


def test_wrapper_forces_guards_and_preserves_arguments(tmp_path: Path) -> None:
    stub = tmp_path / "officecli"
    stub.write_text(
        '#!/bin/sh\nprintf "%s|%s|%s\\n" "$OFFICECLI_NO_AUTO_INSTALL" '
        '"$OFFICECLI_SKIP_UPDATE" "$OFFICECLI_NO_AUTO_RESIDENT"\n'
        'printf "<%s>\\n" "$@"\n'
    )
    stub.chmod(0o700)
    environment = dict(os.environ, PATH=str(tmp_path), OFFICECLI_NO_AUTO_INSTALL="0",
                       OFFICECLI_SKIP_UPDATE="0", OFFICECLI_NO_AUTO_RESIDENT="0")
    result = subprocess.run(
        [str(WRAPPER), "get", "deck with spaces.pptx", "/slide[1]"],
        env=environment, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        "1|1|1", "<get>", "<deck with spaces.pptx>", "</slide[1]>"
    ]


@pytest.mark.parametrize("command", ["install", "skills", "mcp", "watch", "update",
                                    "__update-check__", "batch", "plugins", "create",
                                    "open", "raw-set", "unknown"])
def test_wrapper_blocks_operations_before_invoking_binary(command: str, tmp_path: Path) -> None:
    result = subprocess.run([str(WRAPPER), command], env={"PATH": str(tmp_path)},
                            capture_output=True, text=True, check=False)
    assert result.returncode == 64
    assert "blocked" in result.stderr
    assert not result.stdout


def test_wrapper_reports_missing_binary(tmp_path: Path) -> None:
    result = subprocess.run([str(WRAPPER), "--version"], env={"PATH": str(tmp_path)},
                            capture_output=True, text=True, check=False)
    assert result.returncode == 127
    assert "unavailable" in result.stderr


def test_default_contract_does_not_run_runtime_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_preflight(errors: list[str]) -> None:
        pytest.fail("default contract validation must not probe authoring dependencies")
    monkeypatch.setattr(validate_contract, "preflight_checks", unexpected_preflight)
    assert validate_contract.main() == 0


def test_preflight_reports_unavailable_tools_and_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(validate_contract.shutil, "which", lambda executable: None)
    monkeypatch.setattr(validate_contract.importlib.util, "find_spec", lambda module: None)
    monkeypatch.setenv("MATHML2OMML_XSLT", "missing-xslt-for-preflight-test")
    errors: list[str] = []
    validate_contract.preflight_checks(errors)
    assert "preflight: missing Python dependency latex2mathml" in errors
    assert "preflight: missing command officecli" in errors
    assert "preflight: missing command soffice" in errors
    assert any("mathml2omml.xsl absent" in error for error in errors)
