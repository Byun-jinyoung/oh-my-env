"""SVG fallback capture, R9 checks and contact sheets for v4 decks."""

from __future__ import annotations

import hashlib
import io
import posixpath
from pathlib import Path


class V4PptxError(ValueError):
    """The deck, the Stage-1 receipt, or the environment refuses a faithful PPTX."""


def raster_name(svg_path: Path) -> str:
    """Keep equal basenames from different asset directories distinct in one staging directory."""
    digest = hashlib.sha256(bytes(svg_path)).hexdigest()[:12]
    return f"{svg_path.stem}-{digest}.png"


def _on_white(image):
    # Transparent pixels can have the same RGB as black ink. Compare what the slide shows.
    if image.mode in ("RGBA", "LA") or "transparency" in image.info:
        from PIL import Image

        return Image.alpha_composite(Image.new("RGBA", image.size, "white"), image.convert("RGBA"))
    return image


# R9: a raster that repeats itself is a capture defect, not a drawing. Measured over the three W2
# decks: the one known-bad fallback scores 0.00 on both axes and the 28 good ones score 5.43 or more,
# so this floor separates them by more than fivefold and needs no reference render.
R9_PERIODIC_FLOOR = 1.0


def raster_periodicity(png: bytes) -> tuple[float | None, float | None]:
    """Mean |difference| between the two halves of a PNG across and down.

    An axis of one pixel cannot be halved, so it is reported as None rather than as a match: the
    stand-in PNGs the offline tests rasterise with are 1x1, and a real capture never is.
    """
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError:  # fail closed: an unchecked fallback must never reach a published deck
        raise V4PptxError("the R9 figure-fallback check needs the pillow package") from None

    with Image.open(io.BytesIO(png)) as source:
        image = _on_white(source).convert("L")
    width, height = image.size

    def halves(box_a: tuple, box_b: tuple) -> float:
        diff = ImageChops.difference(image.crop(box_a), image.crop(box_b))
        return ImageStat.Stat(diff).mean[0]

    across = halves((0, 0, width // 2, height), (width // 2, 0, width // 2 * 2, height)) if width > 1 else None
    down = halves((0, 0, width, height // 2), (0, height // 2, width, height // 2 * 2)) if height > 1 else None
    return across, down


def check_raster(name: str, png: bytes) -> None:
    """R9: reject a figure fallback whose halves match, the signature of a tiled capture."""
    measured = raster_periodicity(png)
    if not any(v is not None for v in measured) or any(
            v is not None and v >= R9_PERIODIC_FLOOR for v in measured):
        return
    shown = " and ".join(f"{v:.2f} {axis}" for v, axis in zip(measured, ("across", "down"))
                         if v is not None)
    raise V4PptxError(f"R9 {name}: the raster repeats itself (half differences {shown}, min "
                      f"{R9_PERIODIC_FLOOR}) - the capture tiled instead of drawing")


def rasterise_svgs(paths: list[Path], out_dir: Path, scale: int = 2) -> dict[Path, Path]:
    """Crisp PNG fallbacks for the SVG blips, from the same Chromium that gated Stage 1.

    Each figure gets its own page sized at creation: resizing one shared page between captures let a
    stale layout reach the screenshot, which tiled the viewport instead of drawing the figure.
    """
    if not paths:
        return {}
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        raise V4PptxError("rendering figure fallbacks needs the playwright Python package") from None
    from lxml import etree

    produced: dict[Path, Path] = {}
    with sync_playwright() as runtime:
        try:  # --disable-gpu: GPU raster flipped edge pixels between runs, so the PNG bytes did too
            browser = runtime.chromium.launch(args=["--disable-gpu"])
        except PlaywrightError:
            browser = runtime.chromium.launch(channel="chrome", args=["--disable-gpu"])
        try:
            for path in paths:
                box = (etree.fromstring(path.read_bytes()).get("viewBox") or "").split()
                if len(box) != 4:
                    raise V4PptxError(f"figure {path.name} has no four-value viewBox")
                page = browser.new_page(device_scale_factor=scale,
                                        viewport={"width": int(round(float(box[2]))),
                                                  "height": int(round(float(box[3])))})
                png = out_dir / raster_name(path)
                try:
                    page.goto(path.absolute().as_uri())
                    page.screenshot(path=str(png), omit_background=True)
                finally:
                    page.close()
                check_raster(path.name, png.read_bytes())
                produced[path] = png
        finally:
            browser.close()
    return produced


IMAGE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"


def scan_package_rasters(files: dict[str, bytes], *,
                         image_png_shas: dict[tuple[str, str], str] | None = None,
                         chart_svg_shas: dict[tuple[str, str], str] | None = None) -> None:
    """Bind approved bytes to (slide part, picture name), never just a digest or filename."""
    from lxml import etree
    from powerpoint_math import resolve_part_target
    from replace_svg_equations import A, P, R, SVG

    originals, charts = dict(image_png_shas or {}), dict(chart_svg_shas or {})
    pinned_slides = {slide for slide, _ in originals.keys() | charts.keys()}
    embed = f"{{{R}}}embed"

    for part, payload in sorted(files.items()):
        if not (part.startswith("ppt/slides/_rels/") and part.endswith(".xml.rels")):
            continue
        slide = part.replace("/_rels/", "/").removesuffix(".rels")
        slide_dir = posixpath.dirname(slide)
        rels = etree.fromstring(payload)
        approved = set()
        if slide in pinned_slides:
            if slide not in files:
                raise V4PptxError(f"missing slide {slide}")
            root = etree.fromstring(files[slide])
            links = {rel.get("Id"): rel for rel in rels}
            if len(links) != len(rels):
                raise V4PptxError(f"{slide}: duplicate relationship id")
            for pic in root.iter(f"{{{P}}}pic"):
                identity = pic.find(f"{{{P}}}nvPicPr/{{{P}}}cNvPr")
                key = (slide, identity.get("name") if identity is not None else None)
                if key not in originals and key not in charts:
                    continue
                original = key in originals
                digest = (originals if original else charts).pop(key)
                blip = pic.find(f"{{{P}}}blipFill/{{{A}}}blip")
                svg = blip.find(f".//{{{SVG}}}svgBlip") if blip is not None else None
                if blip is None or (svg is None) != original:
                    raise V4PptxError(f"{key}: missing or unexpected picture layer")
                for node, suffix in ((blip, ".png"), (svg, ".svg")):
                    if node is None:
                        continue
                    rid = node.get(embed)
                    rel = links.get(rid)
                    if (not rid or rel is None or rel.get("Type") != IMAGE_REL_TYPE
                            or rel.get("TargetMode", "Internal") != "Internal"):
                        raise V4PptxError(f"{key}: invalid picture relationship")
                    target = resolve_part_target(slide_dir, rel.get("Target", ""))
                    if not target.endswith(suffix) or target not in files:
                        raise V4PptxError(f"{key}: missing picture media {target}")
                    if original or node is svg:
                        if hashlib.sha256(files[target]).hexdigest() != digest:
                            raise V4PptxError(f"{key}: {target} SHA-256 mismatch")
                    if original:
                        if sum(b.get(embed) == rid for b in root.iter(f"{{{A}}}blip")) != 1:
                            raise V4PptxError(f"{key}: shared original PNG relationship")
                        approved.add(rid)
        for relationship in rels:
            if relationship.get("Type") != IMAGE_REL_TYPE:
                continue
            if relationship.get("Id") in approved:
                continue
            target = relationship.get("Target") or ""
            if not target.lower().endswith(".png"):
                continue
            media = resolve_part_target(slide_dir, target)
            if media not in files:
                raise V4PptxError(f"{part}: missing PNG {media}")
            check_raster(f"{posixpath.basename(part)} -> {posixpath.basename(media)}", files[media])
    if originals or charts:
        raise V4PptxError(f"missing pinned pictures: {sorted(originals.keys() | charts.keys())}")


def stitch_contact_sheet(images: list[Path], out_path: Path, *, cols: int = 3, gap: int = 12) -> Path:
    """Place pages in reading order at native size with a white gutter around each cell."""
    if not images or cols < 1 or gap < 0:
        raise V4PptxError("contact sheet needs images, positive columns and a non-negative gap")
    try:
        from PIL import Image
    except ImportError:
        raise V4PptxError("--contact-sheet needs the pillow Python package") from None

    cell_w = cell_h = 0
    for path in images:
        with Image.open(path) as page:
            cell_w, cell_h = max(cell_w, page.width), max(cell_h, page.height)
    rows = -(-len(images) // cols)
    sheet = Image.new("RGB", (cols * (cell_w + gap) + gap, rows * (cell_h + gap) + gap), "white")
    for index, path in enumerate(images):
        row, col = divmod(index, cols)
        with Image.open(path) as page:
            sheet.paste(_on_white(page), (gap + col * (cell_w + gap), gap + row * (cell_h + gap)))
    sheet.save(out_path)
    return out_path
