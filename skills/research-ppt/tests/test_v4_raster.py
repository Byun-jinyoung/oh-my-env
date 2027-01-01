"""Offline tests for SVG fallback capture, the R9 gate and shared contact sheets."""

import hashlib
import io
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from v4 import pptx_raster as raster  # noqa: E402


def png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class RasterTests(unittest.TestCase):
    def test_same_stem_captures_keep_both_images(self):
        api = MagicMock()
        launch = api.sync_playwright.return_value.__enter__.return_value.chromium.launch
        browser = launch.return_value
        pages = [MagicMock(), MagicMock()]
        browser.new_page.side_effect = pages
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {"playwright.sync_api": api}):
            root = Path(tmp)
            paths = [root / folder / "fig.svg" for folder in ("a", "b")]
            captures = [png(Image.new("L", (1, 1), level)) for level in (0, 255)]
            for path, page, data in zip(paths, pages, captures):
                path.parent.mkdir()
                path.write_text('<svg viewBox="0 0 32 16"/>', encoding="utf-8")
                page.screenshot.side_effect = lambda path, omit_background, data=data: Path(path).write_bytes(data)
            with patch.object(raster, "check_raster", wraps=raster.check_raster) as check:
                outputs = raster.rasterise_svgs(paths, root)
            self.assertEqual(check.call_count, 2)
            self.assertIn("--disable-gpu", launch.call_args.kwargs["args"])
            self.assertNotEqual(outputs[paths[0]], outputs[paths[1]])
            for path, page, data in zip(paths, pages, captures):
                self.assertEqual(outputs[path], root / raster.raster_name(path))
                self.assertRegex(outputs[path].name, r"^fig-[0-9a-f]{12}\.png$")
                self.assertEqual(outputs[path].read_bytes(), data)
                page.goto.assert_called_once_with(path.as_uri())
                page.close.assert_called_once()

    def test_black_line_on_transparency_is_visible_on_white(self):
        for mode in ("RGBA", "LA", "P"):
            with self.subTest(mode=mode), warnings.catch_warnings():
                warnings.simplefilter("error", DeprecationWarning)
                image = Image.new(mode, (20, 20))
                if mode == "P":
                    image.putpalette([0, 0, 0, 0, 0, 0])
                    image.info["transparency"] = 0
                image.paste(1 if mode == "P" else "black", (2, 2, 3, 10))
                data = png(image)
                self.assertEqual(raster.raster_periodicity(data), (10.2, 10.2))
                raster.check_raster("line", data)

    def test_tiled_transparent_image_fails_in_package(self):
        image = Image.new("RGBA", (20, 20))
        for x in (2, 12):
            for y in (2, 12):
                image.paste("black", (x, y, x + 1, y + 5))
        data = png(image)
        with self.assertRaisesRegex(ValueError, "R9 tile"):
            raster.check_raster("tile", data)
        files = {
            "ppt/slides/_rels/slide1.xml.rels": (
                f'<Relationships><Relationship Type="{raster.IMAGE_REL_TYPE}" '
                'Target="../media/tile.png"/></Relationships>').encode(),
            "ppt/media/tile.png": data,
        }
        with self.assertRaisesRegex(ValueError, "R9 slide1.xml.rels -> tile.png"):
            raster.scan_package_rasters(files)

    def test_only_the_pinned_picture_bypasses_periodicity(self):
        data = png(Image.new("RGB", (20, 20), "red"))
        pins = {("ppt/slides/slide1.xml", "Figure::one"): hashlib.sha256(data).hexdigest()}
        part = "ppt/slides/_rels/slide1.xml.rels"
        slide = (b'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                 b'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                 b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                 b'<p:pic><p:nvPicPr><p:cNvPr name="Figure::one"/></p:nvPicPr>'
                 b'<p:blipFill><a:blip r:embed="rId1"/></p:blipFill></p:pic></p:sld>')
        rel = (f'<Relationship Id="rId1" Type="{raster.IMAGE_REL_TYPE}" Target="../media/one.png"/>').encode()
        files = {"ppt/slides/slide1.xml": slide, "ppt/media/one.png": data,
                 part: b"<Relationships>" + rel + b"</Relationships>"}
        raster.scan_package_rasters(files, image_png_shas=pins)
        for change in ({"ppt/media/one.png": data + b"x"}, {part: b"<Relationships/>"},
                       {"ppt/slides/slide1.xml": slide.replace(b"rId1", b"rId2")},
                       {part: files[part].replace(b"one.png", b"other.png"), "ppt/media/other.png": b"changed"}):
            with self.subTest(changed=list(change)), self.assertRaises(raster.V4PptxError):
                raster.scan_package_rasters({**files, **change}, image_png_shas=pins)
        files[part] = files[part].replace(rel, rel + rel.replace(b"rId1", b"rId2"))
        with self.assertRaisesRegex(raster.V4PptxError, "R9"):
            raster.scan_package_rasters(files, image_png_shas=pins)

    def test_one_pixel_stand_in_passes(self):
        data = png(Image.new("RGBA", (1, 1)))
        self.assertEqual(raster.raster_periodicity(data), (None, None))
        raster.check_raster("tiny", data)

    def test_contact_sheet_grid_and_margins(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f"{i}.png" for i in range(4)]
            for i, path in enumerate(paths):
                Image.new("RGB", (10, 6), (i, 0, 0)).save(path)
            out = Path(tmp) / "sheet.png"
            self.assertEqual(raster.stitch_contact_sheet(paths, out), out)
            with Image.open(out) as sheet:
                self.assertEqual(sheet.size, (3 * 10 + 4 * 12, 2 * 6 + 3 * 12))
                self.assertEqual(sheet.getpixel((0, 0)), (255, 255, 255))
                self.assertEqual(sheet.getpixel((12, 30)), (3, 0, 0))

    def test_invalid_grid_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sheet.png"
            with self.assertRaises(ValueError):
                raster.stitch_contact_sheet([], out)
            self.assertFalse(out.exists())
