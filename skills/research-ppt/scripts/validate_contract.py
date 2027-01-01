# /// script
# requires-python = ">=3.13"
# ///

# ─── How to run ───
# uv run skills/research-ppt/scripts/validate_contract.py [--vault-root PATH | --standalone] [--preflight]

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from vault_root import resolve_vault

SKILL_DIR = Path(__file__).resolve().parents[1]
VAULT: Path | None = None  # set by main(); None in --standalone mode


def display(path: Path) -> str:
    for base in (VAULT, SKILL_DIR):
        if base is not None and path.is_relative_to(base):
            return str(path.relative_to(base))
    return path.name


def read_doc(path: Path, errors: list[str]) -> str | None:
    """Text of a required document, or None with an error recorded (partial syncs drop files)."""
    if not path.is_file():
        errors.append(f"missing required file: {display(path)}")
        return None
    return path.read_text(encoding="utf-8")


def require(text: str | None, terms: list[str], label: str, errors: list[str]) -> None:
    if text is None:
        return  # already reported by read_doc
    missing = [term for term in terms if term not in text]
    if missing:
        errors.append(f"{label}: missing {missing}")


def preflight_checks(errors: list[str]) -> None:
    for module in ("lxml", "latex2mathml", "pydantic", "typer"):
        if importlib.util.find_spec(module) is None:
            errors.append(f"preflight: missing Python dependency {module}")
    for executable in ("soffice", "pdftoppm", "latex", "dvisvgm", "magick", "officecli"):
        if shutil.which(executable) is None:
            errors.append(f"preflight: missing command {executable}")
    xslt = Path(os.environ.get("MATHML2OMML_XSLT", "/Applications/Microsoft Word.app/Contents/Resources/mathml2omml.xsl"))
    if not xslt.is_file():
        errors.append("preflight: mathml2omml.xsl absent (set MATHML2OMML_XSLT for a non-default installation)")

    documents = [SKILL_DIR / "SKILL.md", SKILL_DIR / "validation-record.md",
                 *sorted((SKILL_DIR / "references").glob("*.md")),
                 *sorted((SKILL_DIR / "agents").glob("*.yaml"))]
    if VAULT is not None:
        documents += [VAULT / "SecondBrain/ppt/PROJECT.md", VAULT / "SecondBrain/ppt/design-profile.md"]
    home_path = re.compile(r"/(?:Users|home)/[^/\s`]+")
    for path in documents:
        if path.is_file() and home_path.search(path.read_text(encoding="utf-8")):
            errors.append(f"preflight: home absolute path in {display(path)}")
    if VAULT is not None:
        profile = VAULT / "SecondBrain/ppt/design-profile.md"
        if not profile.is_file() or "20 pt" not in profile.read_text(encoding="utf-8"):
            errors.append("preflight: design-profile.md must specify the UD2 20 pt prose floor")

    wrapper = SKILL_DIR / "scripts/officecli_safe.sh"
    if not wrapper.is_file() or not os.access(wrapper, os.X_OK):
        errors.append("preflight: officecli_safe.sh missing or not executable")
        return
    with tempfile.TemporaryDirectory(prefix="research-ppt-preflight-") as directory:
        stub = Path(directory) / "officecli"
        stub.write_text('#!/bin/sh\nprintf "%s %s %s\\n" "$OFFICECLI_NO_AUTO_INSTALL" "$OFFICECLI_SKIP_UPDATE" "$OFFICECLI_NO_AUTO_RESIDENT"\n', encoding="utf-8")
        stub.chmod(0o700)
        environment = dict(os.environ, PATH=directory, OFFICECLI_NO_AUTO_INSTALL="0", OFFICECLI_SKIP_UPDATE="0", OFFICECLI_NO_AUTO_RESIDENT="0")
        result = subprocess.run([str(wrapper), "--version"], env=environment, capture_output=True, text=True, timeout=10, check=False)
        if result.returncode != 0 or result.stdout.strip() != "1 1 1":
            errors.append("preflight: OfficeCLI wrapper did not enforce all three guards")
        for command in ("install", "skills", "mcp", "watch", "update", "__update-check__", "batch", "create"):
            result = subprocess.run([str(wrapper), command], env=environment, capture_output=True, text=True, timeout=10, check=False)
            if result.returncode != 64 or result.stdout:
                errors.append(f"preflight: OfficeCLI wrapper did not block {command}")
    if shutil.which("officecli"):
        try:
            result = subprocess.run([str(wrapper), "--version"], capture_output=True, text=True, timeout=30, check=False)
            if result.returncode != 0:
                errors.append("preflight: guarded OfficeCLI --version failed")
        except (OSError, subprocess.TimeoutExpired):
            errors.append("preflight: guarded OfficeCLI probe unavailable or timed out")


def main(*, preflight: bool = False, vault: Path | None = None) -> int:
    """Validate skill-local contracts; with a vault, also its SecondBrain/ppt contract and templates."""
    global VAULT
    VAULT = vault
    errors: list[str] = []
    skill = read_doc(SKILL_DIR / "SKILL.md", errors)
    purposes = read_doc(SKILL_DIR / "references/purpose-profiles.md", errors)
    depth_profiles = read_doc(SKILL_DIR / "references/technical-depth-profiles.md", errors)
    evidence = read_doc(SKILL_DIR / "references/evidence-treatments.md", errors)
    ledger = read_doc(SKILL_DIR / "references/task-ledger.md", errors)
    outline = read_doc(SKILL_DIR / "references/outline-contract.md", errors)
    routing = read_doc(SKILL_DIR / "references/tool-routing.md", errors)

    require(
        skill,
        [
            "Known:",
            "Unknown:",
            "Needs verification:",
            "Excluded:",
            "current-call exception",
            "purpose profile",
            "technical-depth profile",
            "experimental-results path when",
            "persistent user design profile",
            "source or result change → evidence analysis",
            "slide annotation → affected slide build",
            "20 pt",
            "one sentence = one slide",
            "Claim DAG",
            "diagram, graph/chart, or table",
            "scripts/init_deck.py",
            "Microsoft PowerPoint",
            "LaTeX",
            "Office Math (OMML)",
            "SVG fallback",
            "contact sheet",
            "scripts/native_equations.py",
            "Anthropic",
            "pptx-from-layouts",
            "feedback promotion",
            "research-ppt-v4/3",
            "### Zero-Guidance Defaults",
        ],
        "core skill",
        errors,
    )
    require(
        routing,
        [
            "OpenAI `Presentations`",
            "pptx-from-layouts",
            "Anthropic",
            "ppt-master",
            "codex-ppt",
            "mathml2omml.xsl",
            "Native equation bridge",
        ],
        "tool routing",
        errors,
    )
    require(
        purposes,
        [
            "## Research update",
            "## Method explanation",
            "## Result review",
            "## General explanation",
            "## Decision proposal",
        ],
        "purpose profiles",
        errors,
    )
    require(
        depth_profiles,
        [
            "## Overview",
            "## Research update depth",
            "## Theory-heavy",
            "Definition and notation",
            "Governing equation or objective",
            "Derivation bridge",
            "Training algorithm",
            "Sampling or inference algorithm",
            "Assumptions and failure boundary",
        ],
        "technical-depth profiles",
        errors,
    )
    require(
        evidence,
        [
            "method or mechanism",
            "compound source figure",
            "numeric comparison",
            "experiment result",
            "equation",
            "definition or notation",
            "objective or training loss",
            "derivation step",
            "update rule",
            "algorithm or pseudocode",
            "uncertainty or limitation",
        ],
        "evidence treatments",
        errors,
    )
    require(
        ledger,
        [
            "### Known",
            "### Unknown",
            "### Needs verification",
            "### Excluded",
            "Input fingerprint",
            "Invalidated by",
            "PowerPoint-native QA",
            "Feedback classification",
            "Technical-depth profile",
            "Content obligation matrix",
            "Promotion decision",
        ],
        "task ledger",
        errors,
    )
    require(
        outline,
        [
            "Claim DAG (Slide 2",
            "Primary exhibit:",
            "Purpose profile:",
            "Technical-depth profile:",
            "Evidence type:",
            "Equation role:",
            "Derivation obligation:",
            "Algorithm obligation:",
            "Claim limit:",
            "Method obligation:",
        ],
        "outline contract",
        errors,
    )
    require(
        skill,
        [
            "## Classification and workflow state",
            "references/purpose-profiles.md",
            "references/evidence-treatments.md",
            "references/task-ledger.md",
            "ppt-task-ledger.txt",
            "references/technical-depth-profiles.md",
        ],
        "integrated research skill",
        errors,
    )
    if VAULT is not None:
        require(
            read_doc(VAULT / "SecondBrain/ppt/design-profile.md", errors),
            ["20 pt", "One sentence = one slide", "Front-loaded Claim DAG", "result figures dominate", "method papers", "PowerPoint"],
            "user profile",
            errors,
        )
        require(
            read_doc(VAULT / "SecondBrain/ppt/PROJECT.md", errors),
            [
                "## Simplified problem model",
                "## Repeat prevention",
                "## Verification",
                "technical-depth profile",
                "theory-heavy",
                "feedback promotion",
                "### Empirical validation record",
            ],
            "project specification",
            errors,
        )

    referenced = [
        SKILL_DIR / "references/purpose-profiles.md",
        SKILL_DIR / "references/technical-depth-profiles.md",
        SKILL_DIR / "references/evidence-treatments.md",
        SKILL_DIR / "references/outline-contract.md",
        SKILL_DIR / "references/task-ledger.md",
        SKILL_DIR / "references/tool-routing.md",
        SKILL_DIR / "scripts/native_equations.py",
        SKILL_DIR / "scripts/deck_ooxml.py",
        SKILL_DIR / "scripts/deck_layouts.py",
        SKILL_DIR / "scripts/init_deck.py",
        SKILL_DIR / "scripts/vault_root.py",
        SKILL_DIR / "scripts/build_v4.py",
        SKILL_DIR / "scripts/v4_to_pptx.py",
        SKILL_DIR / "scripts/prepare_image.py",
        *(SKILL_DIR / "scripts/v4" / name for name in (
            "tokens.py", "layouts.py", "model.py", "manifest.py", "mathml.py", "render.py", "verify.py",
            "publish.py", "pptx_raster.py", "pptx_layout.py", "image.py", "chart.py", "audit.py", "theme.py",
            "shell.css", "shell_v2.css", "shell_v2_ext.css", "shell_v3.css", "runtime.js")),
        SKILL_DIR / "theme/design_tokens.json",
        SKILL_DIR / "theme/policy.json",
        SKILL_DIR / "references/v4-html-pipeline.md",
    ]
    if VAULT is not None:
        referenced += [
            VAULT / "SecondBrain/ppt/design-profile.md",
            VAULT / "SecondBrain/ppt/reference-template.md",
            VAULT / "SecondBrain/ppt/research-ppt-header-template.pptx",
            VAULT / "SecondBrain/ppt/research-ppt-template-pack.pptx",
        ]
    missing_paths = [str(path) for path in referenced if not path.exists()]
    if missing_paths:
        errors.append(f"missing paths: {missing_paths}")

    if preflight:
        preflight_checks(errors)

    if errors:
        print("Contract validation failed")
        for error in errors:
            print(f"- {error}")
        return 1

    print("Contract validation passed" + ("" if VAULT is not None else " (standalone: SecondBrain/ppt/* not checked)"))
    print("- user preference precedence: present")
    print("- purpose profiles: 5")
    print("- technical-depth profiles: 3")
    print("- evidence treatments: present")
    print("- repeat-prevention ledger and invalidation: present")
    print("- integrated research-ppt skill: present")
    print("- referenced files: present")
    if preflight:
        print("- preflight: dependencies, XSLT, render tools, OfficeCLI guards, profile and home-path scan passed")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Validate the Research PPT contract and optional local tool readiness.")
    parser.add_argument("--preflight", action="store_true", help="also check local runtime dependencies and guarded OfficeCLI")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--vault-root", metavar="PATH", help="vault holding SecondBrain/ppt/PROJECT.md (default: VAULT_ROOT, skill parent, cwd, git toplevel, ~/PROject/vault)")
    mode.add_argument("--standalone", action="store_true", help="validate skill-local files only, without SecondBrain/ppt/*")
    args = parser.parse_args()
    vault = None
    if not args.standalone:
        vault = resolve_vault(args.vault_root)
        if vault is None:
            print("research-ppt: no vault with SecondBrain/ppt/PROJECT.md found; pass --vault-root PATH "
                  "(or set VAULT_ROOT), or --standalone to check skill-local files only", file=sys.stderr)
            raise SystemExit(2)
    raise SystemExit(main(preflight=args.preflight, vault=vault))
