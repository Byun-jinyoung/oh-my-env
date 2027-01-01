#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "latex2mathml>=3.78",
#   "lxml>=5",
#   "pillow>=10",
#   "pydantic>=2",
#   "typer>=0.12",
# ]
# ///
# ─── How to run ───
# uv run --with lxml --with latex2mathml --with pydantic --with typer --with playwright \
#   --with pillow python3 -B \
#   skills/research-ppt/scripts/v4_to_pptx.py \
#   --manifest <deck>/manifest.json --receipt <deck>/full/receipt.json --out <out.pptx> \
#   [--baseline <header-template.pptx>] [--contact-sheet <out.png>]
"""Stage 2: turn a verified research-ppt-v4/2 or /3 deck into one native, editable PPTX.

The Stage-1 HTML deck is the proof; this bridge is the delivery. It refuses to write unless the
manifest, SVG assets and equations match a browser-checked `full/receipt.json`, so a PPTX can never
carry a claim Stage 1 did not gate. Every piece of OOXML comes from the helpers that already
build native decks (`init_deck`, `deck_ooxml`, `native_equations`, `replace_svg_equations`); this
module assembles, checks and publishes the package.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import native_equations
import replace_svg_equations
from init_deck import DEFAULT_BASELINE_PPTX, InitDeckError, _build_package
from lxml import etree
from powerpoint_math import resolve_slide_part_path
from v4 import verify
from v4.manifest import ManifestError, load_manifest, sha256_bytes
from v4.model import Deck
from v4.pptx_layout import BuildContext, omml, preflight_pptx, render_v4
from v4.pptx_raster import (
    V4PptxError,
    rasterise_svgs as _rasterise,
    scan_package_rasters,
    stitch_contact_sheet,
)
from v4.publish import assert_distinct_paths, atomic_publish
from v4.tokens import LABEL_FLOOR_PT

# One fixed entry time: the build clock would otherwise change pptx_sha256 on every run.
ZIP_ENTRY_TIME = (1980, 1, 1, 0, 0, 0)

ROUTE = "[artifact-tool unavailable - direct OOXML edit route]"
NATIVE_EQUATION_STATUS = "[native equation unverified]"


# ─── Stage-1 parity, the guard that lets this bridge write at all ────────────────────────────


def _parity(deck: Deck, receipt_path: Path) -> tuple[str, int]:
    raw = receipt_path.read_bytes()
    receipt = json.loads(raw.decode("utf-8"))
    if not isinstance(receipt, dict) or receipt.get("stage") != "full":
        raise V4PptxError("--receipt must be the Stage-1 full receipt")
    if receipt.get("manifest_sha256") != deck.manifest_sha256:
        raise V4PptxError("receipt is for a different manifest: re-run Stage 1")
    checks = receipt.get("checks")
    required = {"browser"}
    if deck.is_v3:
        required.update(verify.RULES_V3, ("offline", "inert", "parity", "id_invariance"))
    if (not isinstance(checks, dict) or not required.issubset(checks)
            or any(result != "PASS" for result in checks.values())):
        raise V4PptxError("all Stage-1 checks must pass: rebuild full with --browser-check")
    if receipt.get("assets") != deck.assets:
        raise V4PptxError("figure assets missing or changed: rebuild full with --browser-check")
    equations = receipt.get("equations", [])
    if not isinstance(equations, list) or any(
            not isinstance(e, dict) or not all(isinstance(e.get(k), str) for k in ("slide", "id", "tex_sha256"))
            for e in equations):
        raise V4PptxError("invalid equations in the Stage-1 receipt")
    recorded = {(e["slide"], e["id"]): e["tex_sha256"] for e in equations}
    if len(recorded) != len(equations):
        raise V4PptxError("duplicate equation (slide, id) in the Stage-1 receipt")
    current = {
        (s.id, eid): sha256_bytes(tex.encode("utf-8"))
        for s in deck.slides for eid, tex in s.equations
    }
    if recorded != current:
        unmatched = sorted(set(recorded) ^ set(current))
        changed = sorted(k for k in set(recorded) & set(current) if recorded[k] != current[k])
        raise V4PptxError(f"equation parity failed: unmatched={unmatched} changed={changed}")
    return sha256_bytes(raw), len(current)


# ─── package post-pass: figures, display equations, LaTeX provenance ─────────────────────────


def _apply(files: dict[str, bytes], ctx: BuildContext, scratch: Path) -> None:
    # Chromium needs file URLs. Capture the exact bytes checked against the Stage-1 hashes.
    snapshots, images, charts = {}, {}, {}
    for item in ctx.figures:
        data = item["svg_bytes"]
        if data is None or "chart_sha256" in item:
            key = (resolve_slide_part_path(files, item["slide"]), item["name"])
            if data is None:
                images[key] = item["image"]["sha256"]
                continue
            charts[key] = item["chart_sha256"]
        if data not in snapshots:
            path = scratch / f"{item['id']}.svg"
            path.write_bytes(data)
            snapshots[data] = path
    pngs = _rasterise(list(snapshots.values()), scratch) if snapshots else {}
    replace_svg_equations.insert_pictures(files, [
        item if item["svg_bytes"] is None else {**item, "png_bytes": pngs[snapshots[item["svg_bytes"]]].read_bytes()}
        for item in ctx.figures
    ])
    scan_package_rasters(files, image_png_shas=images, chart_svg_shas=charts)

    parser = etree.XMLParser(remove_blank_text=False)
    roots: dict[str, etree._Element] = {}
    for slide_num, eq_id, slot, tex in ctx.equations:
        slide_path = resolve_slide_part_path(files, slide_num)
        root = roots.setdefault(slide_path, etree.fromstring(files[slide_path], parser))
        native_equations._replace_slot(
            root,
            native_equations.EquationSpec(id=eq_id, slide=slide_num, slot=slot, latex=tex),
            omml(tex, ctx.xslt, *ctx.display_math_style),
        )
    for slide_path, root in roots.items():
        files[slide_path] = etree.tostring(root, xml_declaration=True, encoding="UTF-8")

    # The exact LaTeX of every equation, inline ones included, stays in the speaker notes.
    for number, slide in enumerate(ctx.deck.slides, start=1):
        slide_path = resolve_slide_part_path(files, number)
        for eq_id, tex in slide.equations:
            native_equations._append_note_source(
                files, slide_path,
                native_equations.EquationSpec(id=eq_id, slide=number, slot=eq_id, latex=tex),
                parser,
            )


# ─── contact sheet ───────────────────────────────────────────────────────────────────────────


def _contact_sheet(pptx: Path, scratch: Path, *, gap: int = 12) -> Path:
    """LibreOffice draws the mc:Fallback, not Office Math: this proves layout, not equations.

    Stitched with Pillow rather than `magick montage`, which fails on a stock macOS install
    ("unable to read font") and would otherwise leave a published deck with no receipt.
    """
    for tool in ("soffice", "pdftoppm"):
        if shutil.which(tool) is None:
            raise V4PptxError(f"--contact-sheet needs {tool} on PATH")

    def run(args: list[str], timeout: int = 120) -> None:
        try:
            subprocess.run(args, check=True, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise V4PptxError(f"{args[0]} timed out after {timeout}s") from exc
        except subprocess.CalledProcessError as exc:
            tail = (exc.stderr or "")[-500:]
            if isinstance(tail, bytes):
                tail = tail.decode("utf-8", errors="replace")
            raise V4PptxError(f"{args[0]} exited {exc.returncode}: {tail.strip()}") from exc

    # A shared profile can forward this conversion to an already running LibreOffice.
    lo_profile = scratch / "lo_profile"
    lo_profile.mkdir(exist_ok=True)
    run(["soffice", f"-env:UserInstallation={lo_profile.resolve().as_uri()}", "--headless",
         "--convert-to", "pdf", "--outdir", str(scratch), str(pptx)])
    pdf = scratch / f"{pptx.stem}.pdf"
    if not pdf.is_file():
        raise V4PptxError("LibreOffice produced no PDF")
    pages_dir = scratch / "pages"
    pages_dir.mkdir()
    run(["pdftoppm", "-png", "-r", "110", str(pdf), str(pages_dir / "slide")])
    pages = sorted(pages_dir.glob("slide-*.png"))
    if not pages:
        raise V4PptxError("pdftoppm produced no pages")
    return stitch_contact_sheet(pages, scratch / "contact-sheet.png", cols=2, gap=gap)


# ─── build ───────────────────────────────────────────────────────────────────────────────────


def build(manifest_path: Path, receipt_path: Path | None, out_path: Path | None, *,
          baseline: Path | None = None, contact_sheet: Path | None = None,
          xslt: Path | None = None, check_only: bool = False) -> dict:
    deck = load_manifest(manifest_path)
    if not deck.key_bold:
        raise V4PptxError("Stage 2 needs a research-ppt-v4/2 or /3 deck")
    out_receipt = out_path.parent / "receipt.json" if out_path else None
    carried = _carried_below_floor(out_receipt, deck.deck_id) if out_receipt else set()
    warnings = []
    issues = preflight_pptx(deck, carried_below_floor=carried, warnings=warnings)
    for warning in warnings:
        print(f"v4_to_pptx: warning: {warning}", file=sys.stderr)
    if issues:
        raise V4PptxError("PPTX preflight failed:\n" + "\n".join(
            f"{i.slide} {i.item} [{i.rule}] {i.detail}. {i.fix}" for i in issues))
    if check_only:
        if receipt_path is not None:
            _parity(deck, receipt_path)
        return {"stage": "preflight", "slides": [s.id for s in deck.slides], "warnings": warnings}
    if receipt_path is None or out_path is None:
        raise V4PptxError("--receipt and --out are required to build a PPTX")
    receipt_sha, equation_count = _parity(deck, receipt_path)
    template = Path(baseline) if baseline else DEFAULT_BASELINE_PPTX
    if template is None:
        raise V4PptxError("no vault header template found: pass --baseline PATH")
    transform = native_equations.resolve_xslt(explicit=xslt)
    if not transform.is_file():
        raise V4PptxError(f"MathML-to-OMML stylesheet not found: {transform}")

    base = Path(manifest_path).resolve().parent
    inputs = [manifest_path, receipt_path, template, transform,
              *(base / source["path"] for source in deck.sources.values()),
              *(base / path for path in deck.assets)]
    outputs = [out_path, out_receipt]
    if contact_sheet is not None:
        outputs.append(contact_sheet)
    assert_distinct_paths(inputs, outputs)
    ctx = BuildContext(deck=deck, xslt=transform)
    specs: list[tuple[str, dict[str, object]]] = [
        ("v4", {"ctx": ctx, "slide": slide, "slide_num": number,
                "base": base, "headline": slide.title,
                "section_num": slide.section_number, "section_name": slide.section_name})
        for number, slide in enumerate(deck.slides, start=1)
    ]

    # Everything is produced in scratch and published together at the end, so a failed contact
    # sheet cannot leave a deck on disk without the receipt that vouches for it.
    scratch = Path(tempfile.mkdtemp(prefix="v4-pptx-"))
    try:
        staged = scratch / "staged.pptx"
        try:
            _build_package(template, staged, specs, deck_title=deck.title, extra_renderers={"v4": render_v4})
            with ZipFile(staged) as archive:
                files = {name: archive.read(name) for name in archive.namelist()}
        except (InitDeckError, BadZipFile, KeyError, etree.XMLSyntaxError) as exc:
            raise V4PptxError(f"cannot build from {template}: {exc}") from exc
        try:
            _apply(files, ctx, scratch)
        except V4PptxError:
            raise
        except (ValueError, etree.XMLSyntaxError) as exc:
            raise V4PptxError(f"invalid picture package: {exc}") from exc
        built = scratch / "out.pptx"
        with ZipFile(built, "w", compression=ZIP_DEFLATED) as archive:
            for name, data in files.items():
                entry = ZipInfo(name, date_time=ZIP_ENTRY_TIME)
                # the two fields writestr(name, ...) would have set itself
                entry.compress_type, entry.external_attr = ZIP_DEFLATED, 0o600 << 16
                archive.writestr(entry, data)
        labels = [{"id": item["id"], "min_label_pt": item["min_label_pt"],
                   **({"reason": item["label_reason"]} if item["label_reason"] else {})}
                  for item in ctx.figures if item["svg_bytes"] is not None]
        below = [entry for entry in labels
                 if entry["min_label_pt"] is not None and entry["min_label_pt"] < LABEL_FLOOR_PT]
        try:
            lint = verify.lint_pptx(built)
        except BadZipFile as exc:
            raise V4PptxError(f"cannot check PPTX: {exc}") from exc
        if lint.violations:
            raise V4PptxError("PPTX lint failed:\n" + "\n".join(
                f"{v.rule} [{v.slide}] {v.detail}" for v in lint.violations))
        sheet = _contact_sheet(built, scratch) if contact_sheet is not None else None

        record = {
            "stage": "pptx",
            "lint": {"violations": len(lint.violations), "warnings": len(lint.warnings),
                     "undetermined": lint.undetermined},
            "deck_id": deck.deck_id,
            "manifest_sha256": deck.manifest_sha256,
            "stage1_receipt_sha256": receipt_sha,
            "pptx_sha256": sha256_bytes(built.read_bytes()),
            "slides": [s.id for s in deck.slides],
            "equations_parity": {"count": equation_count, "status": "PASS"},
            "figures": len(ctx.figures),
            # below_floor is always carried from the previous receipt: a new one failed the build above
            "figure_labels": {
                "floor_pt": LABEL_FLOOR_PT,
                "figures": labels,
                "below_floor": [entry["id"] for entry in below],
            },
            "route": ROUTE,
            "native_equations": NATIVE_EQUATION_STATUS,
        }
        if deck.images:
            record["images"] = [item["image"] for item in ctx.figures if "image" in item]
        if sheet is not None:
            record["contact_sheet_sha256"] = sha256_bytes(sheet.read_bytes())

        staged_receipt = scratch / "receipt.json"
        staged_receipt.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        publication = {built: out_path, staged_receipt: out_receipt}
        if sheet is not None and contact_sheet is not None:
            publication[sheet] = contact_sheet
        # Atomic replacement replaces an output symlink itself, leaving its referent intact.
        atomic_publish(publication)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return record


def _carried_below_floor(receipt: Path, deck_id: str) -> set[str]:
    """Figure ids the previous PPTX receipt of this same deck already listed below the label floor."""
    try:
        old = json.loads(receipt.read_text(encoding="utf-8"))
        ids = old["figure_labels"]["below_floor"]
        if old["deck_id"] == deck_id and isinstance(ids, list) and all(isinstance(i, str) for i in ids):
            return set(ids)
        return set()
    except (OSError, ValueError, KeyError, TypeError):  # no usable record carries nothing
        return set()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render a verified v4/2 or v4/3 deck as a native PPTX.")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--check-only", action="store_true",
                        help="Check panels without rendering. Optionally verify --receipt and use --out "
                             "to find previously recorded label warnings.")
    parser.add_argument("--receipt", type=Path, help="Stage-1 full/receipt.json")
    parser.add_argument("--out", type=Path,
                        help="Output symlinks are replaced. Their targets are left intact.")
    parser.add_argument("--baseline", type=Path, default=None)
    parser.add_argument("--contact-sheet", type=Path, default=None)
    parser.add_argument("--xslt", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        record = build(args.manifest, args.receipt, args.out, baseline=args.baseline,
                       contact_sheet=args.contact_sheet, xslt=args.xslt, check_only=args.check_only)
    except (V4PptxError, ManifestError, json.JSONDecodeError, UnicodeDecodeError, OSError) as error:
        print(f"v4_to_pptx: {error}", file=sys.stderr)
        return 2
    if args.check_only:
        print(f"v4_to_pptx: preflight passed for {len(record['slides'])} slides")
        return 0
    print(f"v4_to_pptx: {len(record['slides'])} slides, {record['equations_parity']['count']} "
          f"equations, {record['figures']} figures -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
