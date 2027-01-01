#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow>=10"]
# ///
# ─── How to run ─── (Poppler must be on PATH for --pdf)
# uv run --with pillow python3 -B skills/research-ppt/scripts/prepare_image.py \
#   --pdf paper.pdf --page 4 --bbox 54,72,300,260 --source-id doi:10.xxxx/yyyy --figure-ref "Fig. 2" \
#   --license "CC BY 4.0" --scope internal --out-png assets/fig2.png --out-recipe assets/fig2.json \
#   [--out-compare fig2-compare.png]
"""Turn one PDF region or one PNG into a deck-ready PNG with a provenance recipe.

--bbox is in points from the top-left corner of the page as a viewer shows it, after its CropBox and
rotation. Raw --pdf extraction performs only cropping and lossless saving; --png also accepts declared
presentation-clarity adaptations (annotate, highlight, recompose, relabel, mask_clutter) with
--adaptation-note, without generating, enlarging, sharpening, denoising, or recolouring underlying data.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import io
import itertools
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from PIL import Image, ImageCms, ImageDraw
from PIL import __version__ as PILLOW_VERSION
from v4.image import (ADAPTATION_TRANSFORMS, ALLOWED_TRANSFORMS, SCOPES, ImageValidationError, check_recipe,
                      inspect_png, read_png)
from v4.publish import PublishError, assert_distinct_paths, atomic_publish
from v4.tokens import IMAGE_MAX_PX

TOOL = "prepare_image/1"
DEFAULT_DPI = 300
DPI_RANGE = (72, 1200)
SHEET_HEIGHT = 1000
_SRGB_PRIMARIES = (0.3127, 0.329, 0.64, 0.33, 0.3, 0.6, 0.15, 0.06)
_WORD_RE = re.compile(r'<word xMin="([-\d.]+)" yMin="([-\d.]+)" xMax="([-\d.]+)" yMax="([-\d.]+)">(.*?)</word>')


class PrepareError(ValueError):
    """The image was not prepared and nothing was written."""


def _poppler(tool: str, *args: object, stream: str = "stdout") -> str:
    try:
        done = subprocess.run([tool, *map(str, args)], capture_output=True, timeout=120,
                              env={**os.environ, "LC_ALL": "C"})
    except FileNotFoundError:
        raise PrepareError(f"{tool} is not installed: --pdf needs Poppler") from None
    except subprocess.TimeoutExpired:
        raise PrepareError(f"{tool} did not finish within 120 s") from None
    if done.returncode:
        lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise PrepareError(f"{tool} failed: {lines[-1] if lines else 'no message'}")
    return getattr(done, stream).decode("utf-8", "replace")


def _page_facts(pdf: Path, page: int) -> tuple[float, float, int]:
    """Width and height in points of the page as shown, and its rotation."""
    pages = re.search(r"^Pages:\s+(\d+)", _poppler("pdfinfo", pdf), re.M)
    if not pages or not 1 <= page <= int(pages[1]):
        raise PrepareError(f"page {page} does not exist: the PDF has {pages[1] if pages else 'no'} page(s)")
    text = _poppler("pdfinfo", "-f", page, "-l", page, "-box", pdf)
    box = re.search(r"CropBox:" + r"\s+(-?[\d.]+)" * 4, text)
    turn = re.search(r"^Page\s+\d+ rot:\s+(\d+)", text, re.M)
    if not box or not turn:
        raise PrepareError("pdfinfo did not report the page box and rotation")
    left, bottom, right, top = map(float, box.groups())
    size, rotation = (abs(right - left), abs(top - bottom)), int(turn[1])
    return (*(size[::-1] if rotation % 180 else size), rotation)


def _bbox(text: str, width: float, height: float) -> tuple[float, ...]:
    try:
        box = tuple(float(part) for part in text.split(","))
        x0, y0, x1, y1 = box
        if not all(map(math.isfinite, box)) or x0 >= x1 or y0 >= y1:
            raise ValueError
    except ValueError:
        raise PrepareError("--bbox needs four numbers x0,y0,x1,y1 with x0 < x1 and y0 < y1") from None
    slack = 0.01  # pdfinfo prints two decimals
    if x0 < 0 or y0 < 0 or x0 >= width or y0 >= height or x1 > width + slack or y1 > height + slack:
        raise PrepareError(f"--bbox reaches outside the page, which is {width:g} x {height:g} pt as shown")
    return box


def _smallest_text(pdf: Path, page: int, box: tuple[float, ...]) -> float | None:
    """Smallest word-box height in the region: close to the font size, but an estimate.

    None means there is no measurable text there: outlined or rasterised labels are not text.
    """
    found = _poppler("pdftotext", "-cropbox", "-bbox-layout", "-f", page, "-l", page, pdf, "-")
    sizes = []
    for *corners, word in _WORD_RE.findall(found):
        x0, y0, x1, y1 = map(float, corners)
        width, height = x1 - x0, y1 - y0
        if box[0] <= (x0 + x1) / 2 <= box[2] and box[1] <= (y0 + y1) / 2 <= box[3] and min(width, height) > 0:
            # Poppler does not say which way a word runs, so its shape decides: three or more characters
            # taller than wide, or one wider than tall, run vertically. Two stay as they are: an upright
            # "ll" is as tall and thin as a sideways "nm", and guessing would report text that is too small.
            letters = len(html.unescape(word))
            vertical = height > 1.5 * width if letters >= 3 else letters == 1 and width > height
            sizes.append(width if vertical else height)
    return round(min(sizes), 2) if sizes else None


def _page_raster_ppi(pdf: Path, page: int) -> int | None:
    """Lowest native resolution of the rasters on the page (Poppler does not say where they sit)."""
    rows = [line.split() for line in _poppler("pdfimages", "-list", "-f", page, "-l", page, pdf).splitlines()]
    found = [int(value) for row in rows if len(row) >= 14 and row[2] == "image"
             for value in row[12:14] if value.isdigit()]
    return min(found, default=None)


def _from_pdf(raw: bytes, args: argparse.Namespace, work: Path) -> tuple[Image.Image, Image.Image, list[str], dict]:
    pdf = work / "source.pdf"  # the hashed bytes are the rendered bytes, even if the file changes now
    pdf.write_bytes(raw)
    width, height, rotation = _page_facts(pdf, args.page)
    box = _bbox(args.bbox, width, height)
    scale = args.dpi / 72
    left, top = math.floor(box[0] * scale + 1e-6), math.floor(box[1] * scale + 1e-6)
    right, bottom = (math.ceil(min(side, limit) * scale - 1e-6)
                     for side, limit in ((box[2], width), (box[3], height)))
    if right <= left or bottom <= top:
        raise PrepareError("--bbox covers no pixels: make it larger")
    if max(right - left, bottom - top) > args.max_px:
        raise PrepareError(f"the crop would be {right - left}x{bottom - top} px, over {args.max_px}: lower --dpi")

    def render(name: str, *options: object) -> Image.Image:
        _poppler("pdftoppm", "-png", "-cropbox", "-singlefile", "-f", args.page, "-l", args.page, *options,
                 pdf, work / name)
        with Image.open(work / f"{name}.png") as picture:
            return picture.convert("RGB")

    # Rendering only the region keeps a poster-sized page from needing gigabytes at a high DPI.
    crop = render("crop", "-r", args.dpi, "-x", left, "-y", top, "-W", right - left, "-H", bottom - top)
    page = render("page", "-scale-to", SHEET_HEIGHT)
    across, down = page.width / width, page.height / height
    _outline(page, (box[0] * across, box[1] * down, box[2] * across, box[3] * down))
    return crop, page, ["crop", "lossless_png"], {
        "page": args.page, "bbox_pt": list(box), "rotation": rotation, "dpi": args.dpi,
        "crop_size_pt": [round(box[2] - box[0], 3), round(box[3] - box[1], 3)],
        "est_min_text_pt": _smallest_text(pdf, args.page, box),
        "page_raster_ppi_min": _page_raster_ppi(pdf, args.page)}


def _looks_like_srgb(profile: bytes) -> bool:
    """Whether the profile shows colours as sRGB does; its name is free text and proves nothing.

    True sRGB profiles moved a 216-colour sample by at most one level, and every other one by 16 or more.
    """
    sample = bytes(level for colour in itertools.product(range(0, 256, 51), repeat=3) for level in colour)
    try:
        shown = ImageCms.profileToProfile(
            Image.frombytes("RGB", (len(sample) // 3, 1), sample), ImageCms.getOpenProfile(io.BytesIO(profile)),
            ImageCms.createProfile("sRGB"), renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC)
    except (ImageCms.PyCMSError, OSError):
        return False
    return max(abs(a - b) for a, b in zip(sample, shown.tobytes(), strict=True)) <= 2


def _refuse_changed_look(picture: Image.Image, chunks: tuple[bytes, ...]) -> None:
    """Refuse a source whose appearance would change once its metadata is removed."""
    info = picture.info
    other = "srgb" not in info and (
        abs(info.get("gamma", 0.45455) - 0.45455) > 0.001
        or any(abs(a - b) > 0.005 for a, b in zip(info.get("chromaticity", ()), _SRGB_PRIMARIES)))
    if other or b"cICP" in chunks or (b"iCCP" in chunks and not _looks_like_srgb(info.get("icc_profile") or b"")):
        raise PrepareError("the PNG uses a colour profile other than sRGB: export it as sRGB first")
    if picture.getexif().get(0x0112, 1) != 1:
        raise PrepareError("the PNG relies on an EXIF orientation: save it upright first")


def _from_png(raw: bytes, args: argparse.Namespace) -> tuple[Image.Image, Image.Image, list[str], dict]:
    try:
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as source:  # refuses a decompression bomb by its header
            reduce = max(source.size) > args.max_px
            if reduce and "aspect_downscale" not in args.transforms:
                raise PrepareError(f"the PNG is {source.width}x{source.height} px, over {args.max_px}: add "
                                   "aspect_downscale to --transforms to allow a reduction")
            chunks = inspect_png(raw).chunks
            if b"acTL" in chunks:
                raise PrepareError("the PNG is animated: export one frame")
            source.load()
            _refuse_changed_look(source, chunks)
            picture = source.copy()
    except (PrepareError, ImageValidationError):
        raise
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError) as error:
        raise PrepareError(f"cannot read the PNG: {error}") from None
    before = _on_white(picture)
    before.thumbnail((4 * SHEET_HEIGHT, SHEET_HEIGHT))
    _outline(before, (0, 0, before.width - 1, before.height - 1))
    if reduce:
        see_through = "A" in picture.getbands() or "transparency" in picture.info
        picture = picture.convert("RGBA" if see_through else "RGB")
        picture.thumbnail((args.max_px, args.max_px), Image.Resampling.LANCZOS)
    adaptations = [name for name in dict.fromkeys(args.transforms) if name in ADAPTATION_TRANSFORMS]
    done = [*adaptations, *(["aspect_downscale"] if reduce else []), "lossless_png"]
    return picture, before, done, {"est_min_text_pt": None}


def _on_white(picture: Image.Image) -> Image.Image:
    layer = picture.convert("RGBA")
    return Image.alpha_composite(Image.new("RGBA", layer.size, "white"), layer).convert("RGB")


def _outline(picture: Image.Image, box: tuple[float, ...]) -> None:
    ImageDraw.Draw(picture).rectangle(box, outline=(255, 0, 0), width=3)


def _encode(picture: Image.Image) -> bytes:
    """PNG bytes with no metadata, checked to hold exactly the same pixels."""
    kept = {key: picture.info[key] for key in ("transparency",) if key in picture.info}
    clean = picture.copy()
    clean.info = {}
    buffer = io.BytesIO()
    clean.save(buffer, "PNG", optimize=False, **kept)
    with Image.open(io.BytesIO(buffer.getvalue())) as again:
        if again.convert("RGBA").tobytes() != picture.convert("RGBA").tobytes():
            raise PrepareError("the PNG could not be saved without changing its pixels")
    return buffer.getvalue()


def _compare_sheet(source: Image.Image, png: bytes) -> bytes:
    """The source with the used region outlined in red, beside the delivered picture."""
    with Image.open(io.BytesIO(png)) as delivered:
        result = _on_white(delivered)
    scale = min(SHEET_HEIGHT / result.height, 1.5 * SHEET_HEIGHT / result.width)
    result = result.resize((max(1, round(result.width * scale)), max(1, round(result.height * scale))))
    gap = 16
    sheet = Image.new("RGB", (source.width + result.width + 3 * gap, max(source.height, result.height) + 2 * gap),
                      (208, 208, 208))
    for picture, left in ((source, gap), (result, source.width + 2 * gap)):
        sheet.paste(picture, (left, (sheet.height - picture.height) // 2))
    return _encode(sheet)


def _transforms(args: argparse.Namespace) -> list[str]:
    done = ["crop", "lossless_png"] if args.pdf else ["lossless_png"]
    if args.transforms is None:
        return done
    declared = [name.strip() for name in args.transforms.split(",")]
    for name in declared:
        if name not in ALLOWED_TRANSFORMS:
            raise PrepareError(f"transform {name!r} is not allowed (only {', '.join(ALLOWED_TRANSFORMS)})")
    allowed = done if args.pdf else [*done, "aspect_downscale", *ADAPTATION_TRANSFORMS]
    if missing := [name for name in done if name not in declared]:
        raise PrepareError(f"--transforms must also list {', '.join(missing)}, which this command does")
    if extra := [name for name in declared if name not in allowed]:
        raise PrepareError(f"--transforms lists {', '.join(extra)}, which this command does not do for this source")
    return declared


def prepare_image(args: argparse.Namespace) -> dict:
    """Write the PNG, its recipe and the optional compare sheet together, or nothing."""
    if args.pdf and (args.page is None or args.bbox is None):
        raise PrepareError("--pdf needs --page and --bbox")
    if args.png and not (args.page is None and args.bbox is None and args.dpi is None):
        raise PrepareError("--page, --bbox and --dpi only apply to --pdf")
    args.dpi = DEFAULT_DPI if args.dpi is None else args.dpi
    if not DPI_RANGE[0] <= args.dpi <= DPI_RANGE[1]:
        raise PrepareError(f"--dpi must be between {DPI_RANGE[0]} and {DPI_RANGE[1]}")
    if not 1 <= args.max_px <= IMAGE_MAX_PX:
        raise PrepareError(f"--max-px must be between 1 and {IMAGE_MAX_PX}")
    args.transforms = _transforms(args)
    note = getattr(args, "adaptation_note", None)
    if note is not None:
        if not isinstance(note, str) or not note.strip():
            raise PrepareError("--adaptation-note must be non-empty")
        if args.pdf or not any(name in ADAPTATION_TRANSFORMS for name in args.transforms):
            raise PrepareError("--adaptation-note requires --png and at least one adaptation transform")
    source = args.pdf or args.png
    targets = [path for path in (args.out_png, args.out_recipe, args.out_compare) if path]
    assert_distinct_paths([source], targets)
    raw = source.read_bytes()
    version = f"{TOOL}; pillow {PILLOW_VERSION}"
    with tempfile.TemporaryDirectory(prefix="prepare-image-") as folder, warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        work = Path(folder)
        if args.pdf:
            picture, before, transforms, facts = _from_pdf(raw, args, work)
            poppler = re.search(r"version ([\d.]+)", _poppler("pdftoppm", "-v", stream="stderr"))
            version += f"; poppler {poppler[1] if poppler else 'unknown'}"
        else:
            picture, before, transforms, facts = _from_png(raw, args)
        png = _encode(picture)
        info = read_png(png)
        recipe = {"source_kind": "pdf" if args.pdf else "png", "source_id": args.source_id,
                  "source_sha256": hashlib.sha256(raw).hexdigest(), "png_sha256": info.sha256,
                  "figure_ref": args.figure_ref, "license": args.license, "scope": args.scope,
                  "transforms": transforms, "tool_version": version,
                  "width_px": info.width, "height_px": info.height, **facts}
        if note is not None:
            recipe["adaptation_note"] = note.strip()
        if problems := check_recipe(recipe, info.sha256):
            raise PrepareError("; ".join(problems))
        contents = [png, (json.dumps(recipe, ensure_ascii=False, indent=2) + "\n").encode("utf-8")]
        if args.out_compare:
            contents.append(_compare_sheet(before, png))
        staged = {}
        for number, (target, content) in enumerate(zip(targets, contents, strict=True)):
            (work / f"out-{number}").write_bytes(content)
            staged[work / f"out-{number}"] = target
        atomic_publish(staged)
    return recipe


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--pdf", type=Path)
    source.add_argument("--png", type=Path)
    parser.add_argument("--page", type=int, help="1-based page number")
    parser.add_argument("--bbox", help="x0,y0,x1,y1 in points from the top-left of the page as shown")
    parser.add_argument("--dpi", type=int, help=f"render resolution (default {DEFAULT_DPI})")
    parser.add_argument("--source-id", required=True, help="DOI, arXiv ID or dataset name; not a local path")
    parser.add_argument("--figure-ref", required=True)
    parser.add_argument("--license", required=True)
    parser.add_argument("--scope", required=True, choices=SCOPES)
    parser.add_argument(
        "--transforms",
        help=("comma-separated; on --png, aspect_downscale permits reducing a large PNG and "
              "annotate, highlight, recompose, relabel, mask_clutter record presentation adaptations"))
    parser.add_argument(
        "--adaptation-note",
        help="brief description of declared presentation adaptations on --png")
    parser.add_argument("--max-px", type=int, default=IMAGE_MAX_PX)
    parser.add_argument("--out-png", required=True, type=Path)
    parser.add_argument("--out-recipe", required=True, type=Path)
    parser.add_argument("--out-compare", type=Path)
    args = parser.parse_args(argv)
    try:
        recipe = prepare_image(args)
    except (PrepareError, ImageValidationError, PublishError, OSError) as error:
        print(f"prepare_image: {error}", file=sys.stderr)
        return 2
    print(f"{args.out_png}: {recipe['width_px']}x{recipe['height_px']} px, sha256 {recipe['png_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
