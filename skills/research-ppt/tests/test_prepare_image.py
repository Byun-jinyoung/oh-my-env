"""Tests for the figure preparation CLI, against real Poppler and Pillow."""

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import prepare_image  # noqa: E402
from PIL import Image, ImageCms, PngImagePlugin  # noqa: E402
from v4.image import FORBIDDEN_CHUNKS, PNG_MAGIC, check_recipe, read_png  # noqa: E402

RED, BLUE = (255, 0, 0), (0, 0, 255)
HAS_POPPLER = all(map(shutil.which, ("pdfinfo", "pdftoppm", "pdftotext", "pdfimages")))
# CropBox corner (50, 40), 300x220 pt. In the page as shown upright: a red box at x 10-50, y 30-60,
# "Hello" at 10 pt from (70, 43) and "small" at 6 pt from (150, 156).
DRAWING = (b"1 0 0 rg 60 200 40 30 re f 0 g BT /F1 10 Tf 120 210 Td (Hello) Tj ET "
           b"BT /F1 6 Tf 200 100 Td (small) Tj ET")
RED_BOX = {0: "10,30,50,60", 90: "160,10,190,50", 180: "250,160,290,190", 270: "30,250,60,290"}


def pdf(rotate: int = 0, content: bytes = DRAWING) -> bytes:
    """One page with a CropBox inside its MediaBox, a Helvetica font and a 10x10 blue raster /I1."""
    def stream(head: bytes, body: bytes) -> bytes:
        return b"<<%s/Length %d>>\nstream\n%s\nendstream" % (head, len(body), body)

    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 300]/CropBox[50 40 350 260]/Rotate %d/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>/XObject<</I1 6 0 R>>>>>>" % rotate,
        stream(b"", content), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        stream(b"/Type/XObject/Subtype/Image/Width 10/Height 10/ColorSpace/DeviceRGB/BitsPerComponent 8",
               bytes(BLUE) * 100)]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + (b"xref\n0 7\n0000000000 65535 f \n" + table
                  + b"trailer<</Size 7/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % len(out))


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.out, self.recipe, self.sheet = (self.dir / name for name in ("o.png", "o.json", "sheet.png"))

    def run_cli(self, *args, **changes) -> tuple[int, str]:
        options = {"--source-id": "doi:10.0/x", "--figure-ref": "Fig. 2", "--license": "CC BY 4.0",
                   "--scope": "internal", "--out-png": self.out, "--out-recipe": self.recipe,
                   "--out-compare": self.sheet, **{"--" + k.replace("_", "-"): v for k, v in changes.items()}}
        flat = [str(part) for pair in options.items() if pair[1] is not None for part in pair]
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = prepare_image.main([*map(str, args), *flat])
            except SystemExit as stop:  # argparse
                code = stop.code
        return code, errors.getvalue()

    def refuse(self, words: str, *args, **changes) -> None:
        before = {path: path.read_bytes() for path in self.dir.iterdir() if path.is_file()}
        code, errors = self.run_cli(*args, **changes)
        self.assertEqual(code, 2, errors)
        self.assertRegex(errors, words)
        self.assertEqual({path: path.read_bytes() for path in self.dir.iterdir()}, before, "a refusal wrote files")

    def result(self) -> tuple[Image.Image, dict]:
        raw = self.out.read_bytes()
        found = json.loads(self.recipe.read_text("utf-8"))
        self.assertEqual(check_recipe(found, hashlib.sha256(raw).hexdigest()), [])
        self.assertFalse(set(FORBIDDEN_CHUNKS) & set(read_png(raw).chunks))
        self.assertEqual((found["width_px"], found["height_px"]), (read_png(raw).width, read_png(raw).height))
        read_png(self.sheet.read_bytes())
        with Image.open(io.BytesIO(raw)) as picture:
            picture.load()
            return picture, found


@unittest.skipUnless(HAS_POPPLER, "Poppler is not installed")
class PdfTests(Case):
    def source(self, *args) -> Path:
        path = self.dir / "paper.pdf"
        path.write_bytes(pdf(*args))
        return path

    def test_the_box_is_read_on_the_page_as_shown(self):
        for rotate, box in RED_BOX.items():
            with self.subTest(rotate=rotate):
                source = self.source(rotate)
                code, errors = self.run_cli("--pdf", source, "--page", 1, "--bbox", box, "--dpi", 144)
                self.assertEqual(code, 0, errors)
                picture, found = self.result()
                self.assertEqual(picture.size, (80, 60) if rotate in (0, 180) else (60, 80))
                self.assertEqual(picture.convert("RGB").getcolors(), [(80 * 60, RED)])
                self.assertEqual(found["rotation"], rotate)
                self.assertEqual(found["crop_size_pt"], [40, 30] if rotate in (0, 180) else [30, 40])
                self.assertEqual(found["source_sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
                self.assertEqual(found["transforms"], ["crop", "lossless_png"])

    def test_the_crop_size_is_the_box_and_never_the_page(self):
        self.run_cli("--pdf", self.source(), "--page", 1, "--bbox", "10.5,20,110.75,80")
        self.assertEqual(self.result()[1]["crop_size_pt"], [100.25, 60])

    def test_a_short_sideways_label_is_measured_across_its_letters(self):
        source = self.source(0, b"BT 0 1 -1 0 300 100 Tm /F1 10 Tf (12.5) Tj ET BT /F1 10 Tf 200 100 Td (ill) Tj ET")
        self.run_cli("--pdf", source, "--page", 1, "--bbox", "0,0,300,220")
        self.assertAlmostEqual(self.result()[1]["est_min_text_pt"], 10, delta=1)
        source = self.source(0, b"BT 0 1 -1 0 300 100 Tm /F1 10 Tf (125) Tj ET")
        self.run_cli("--pdf", source, "--page", 1, "--bbox", "0,0,300,220")
        self.assertAlmostEqual(self.result()[1]["est_min_text_pt"], 10, delta=1)

    def test_the_smallest_text_inside_the_box_is_estimated_in_any_orientation(self):
        for rotate, whole in ((0, "0,0,300,220"), (90, "0,0,220,300")):
            with self.subTest(rotate=rotate):
                self.run_cli("--pdf", self.source(rotate), "--page", 1, "--bbox", whole)
                self.assertAlmostEqual(self.result()[1]["est_min_text_pt"], 6, delta=0.6)
        self.run_cli("--pdf", self.source(), "--page", 1, "--bbox", "60,30,110,60")
        self.assertAlmostEqual(self.result()[1]["est_min_text_pt"], 10, delta=1)

    def test_one_sideways_character_is_not_measured_across_its_narrow_side(self):
        for glyph in (rb"\(", b"<"):  # pdftotext escapes the second as an entity
            with self.subTest(glyph=glyph):
                source = self.source(0, b"BT 0 1 -1 0 300 100 Tm /F1 10 Tf (" + glyph + b") Tj ET")
                self.run_cli("--pdf", source, "--page", 1, "--bbox", "0,0,300,220")
                self.assertAlmostEqual(self.result()[1]["est_min_text_pt"], 10, delta=1)

    def test_text_that_cannot_be_measured_is_null_not_zero(self):
        self.run_cli("--pdf", self.source(), "--page", 1, "--bbox", RED_BOX[0])
        self.assertIsNone(self.result()[1]["est_min_text_pt"])

    def test_the_resolution_of_an_embedded_raster_is_not_hidden_by_the_render(self):
        source = self.source(0, b"q 36 0 0 36 60 200 cm /I1 Do Q")
        self.run_cli("--pdf", source, "--page", 1, "--bbox", "10,20,46,56", "--dpi", 600)
        found = self.result()[1]
        self.assertEqual(found["dpi"], 600)
        self.assertEqual(found["page_raster_ppi_min"], 20)
        self.run_cli("--pdf", self.source(), "--page", 1, "--bbox", RED_BOX[0])
        self.assertIsNone(self.result()[1]["page_raster_ppi_min"])

    def test_the_same_inputs_give_the_same_bytes(self):
        args = ("--pdf", self.source(), "--page", 1, "--bbox", "0,0,300,220")
        seen = []
        for _ in range(2):
            self.run_cli(*args)
            seen.append([path.read_bytes() for path in (self.out, self.recipe, self.sheet)])
        self.assertEqual(*seen)

    def test_the_compare_sheet_marks_the_crop_on_the_page(self):
        self.run_cli("--pdf", self.source(0, b"0 0 1 rg 60 200 40 30 re f"), "--page", 1, "--bbox", RED_BOX[0])
        with Image.open(self.sheet) as sheet:
            pixels = sheet.convert("RGB")
        colours = {colour for _, colour in pixels.getcolors(1 << 24)}
        self.assertIn(RED, colours)
        self.assertEqual(pixels.getpixel((pixels.width - 200, pixels.height // 2)), BLUE)

    def test_bad_requests_are_refused(self):
        source = self.source()
        for words, page, box in (("page", 0, RED_BOX[0]), ("page", 2, RED_BOX[0]), ("outside", 1, "0,0,301,10"),
                                 ("outside", 1, "-1,0,30,10"), ("x0,y0,x1,y1", 1, "50,30,10,60"),
                                 ("x0,y0,x1,y1", 1, "1,2,3"), ("x0,y0,x1,y1", 1, "0,0,nan,10"),
                                 ("outside", 1, "300.001,0,300.005,10"), ("outside", 1, "0,220.001,10,220.005"),
                                 ("no pixels", 1, "12,30,12.0000001,60"), ("no pixels", 1, "10,30,50,30.0000001")):
            with self.subTest(page=page, box=box):
                self.refuse(words, "--pdf", source, "--page", page, f"--bbox={box}")
        self.refuse("lower --dpi", "--pdf", source, "--page", 1, "--bbox", "0,0,300,220", "--dpi", 1200)
        self.refuse("lower --dpi", "--pdf", source, "--page", 1, "--bbox", "0,0,300,220", max_px=1000)
        self.refuse("--dpi", "--pdf", source, "--page", 1, "--bbox", RED_BOX[0], "--dpi", 0)
        self.refuse("--page and --bbox", "--pdf", source)
        source.write_bytes(b"not a pdf")
        self.refuse("pdfinfo", "--pdf", source, "--page", 1, "--bbox", RED_BOX[0])

    def test_a_missing_tool_is_named(self):
        source = self.source()
        with mock.patch.dict(os.environ, {"PATH": str(self.dir)}):
            self.refuse("pdfinfo", "--pdf", source, "--page", 1, "--bbox", RED_BOX[0])

    def test_a_tool_that_hangs_is_an_error_even_for_its_version(self):
        source, real = self.source(), subprocess.run

        def run(command, **options):
            self.assertEqual(options["env"]["LC_ALL"], "C")
            if "-v" in command:
                raise subprocess.TimeoutExpired(command, options["timeout"])
            return real(command, **options)

        with mock.patch.object(prepare_image.subprocess, "run", run):
            self.refuse("did not finish", "--pdf", source, "--page", 1, "--bbox", RED_BOX[0])

    def test_pdf_refuses_adaptation_transforms_and_notes(self):
        source = self.source()
        self.refuse("annotate", "--pdf", source, "--page", 1, "--bbox", RED_BOX[0],
                    transforms="crop,annotate,lossless_png")
        self.refuse("adaptation-note", "--pdf", source, "--page", 1, "--bbox", RED_BOX[0],
                    adaptation_note="Added highlight")


class PngTests(Case):
    def source(self, picture=None, **save) -> Path:
        path = self.dir / "mine.png"
        (picture or Image.new("RGB", (40, 30), BLUE)).save(path, **save)
        return path

    def test_metadata_goes_and_the_pixels_stay(self):
        text = PngImagePlugin.PngInfo()
        text.add_text("Software", "secret-host")
        text.add_itxt("Path", "secret-path")
        exif = Image.Exif()
        exif[0x010F] = "secret-maker"
        original = Image.effect_noise((40, 30), 60).convert("RGB")
        source = self.source(original, pnginfo=text, exif=exif, dpi=(300, 300))
        code, errors = self.run_cli("--png", source)
        self.assertEqual(code, 0, errors)
        picture, found = self.result()
        self.assertEqual(picture.tobytes(), original.tobytes())
        self.assertNotIn(b"secret", self.out.read_bytes() + self.sheet.read_bytes())
        self.assertNotIn(str(self.dir), self.recipe.read_text("utf-8"))
        self.assertEqual((found["source_kind"], found["transforms"]), ("png", ["lossless_png"]))
        self.assertIsNone(found["est_min_text_pt"])

    def test_transparency_survives(self):
        clear = Image.new("RGBA", (8, 8), (10, 20, 30, 40))
        indexed = Image.new("P", (8, 8), 1)
        indexed.putpalette([0, 0, 0, 200, 100, 50])
        for picture, save in ((clear, {}), (indexed, {"transparency": 1}),
                              (Image.new("RGB", (8, 8), RED), {"transparency": RED})):
            with self.subTest(mode=picture.mode):
                source = self.source(picture, **save)
                self.assertEqual(self.run_cli("--png", source)[0], 0)
                with Image.open(source) as before:
                    self.assertEqual(self.result()[0].convert("RGBA").tobytes(), before.convert("RGBA").tobytes())

    def test_a_large_picture_is_only_reduced_when_that_is_declared(self):
        source = self.source(Image.new("RGB", (400, 100), BLUE))
        self.refuse("aspect_downscale", "--png", source, max_px=200)
        code, errors = self.run_cli("--png", source, max_px=200, transforms="aspect_downscale,lossless_png")
        self.assertEqual(code, 0, errors)
        picture, found = self.result()
        self.assertEqual(picture.size, (200, 50))
        self.assertEqual(found["transforms"], ["aspect_downscale", "lossless_png"])

    def test_a_reduction_that_did_not_happen_is_not_recorded(self):
        self.run_cli("--png", self.source(), transforms="aspect_downscale,lossless_png")
        self.assertEqual(self.result()[1]["transforms"], ["lossless_png"])

    def test_transforms_that_change_the_data_or_were_not_done_are_refused(self):
        source = self.source()
        for name in ("ai_generate", "upscale", "sharpen", "color_adjust", "inpaint"):
            with self.subTest(name=name):
                self.refuse(name, "--png", source, transforms=f"lossless_png,{name}")
        self.refuse("crop", "--png", source, transforms="crop,lossless_png")
        self.refuse("lossless_png", "--png", source, transforms="aspect_downscale")

    def test_png_accepts_declared_presentation_adaptations_with_note(self):
        source = self.source()
        note = "Combined panels a and c with teal focus box"
        code, errors = self.run_cli("--png", source, transforms="recompose,highlight,lossless_png",
                                    adaptation_note=note)
        self.assertEqual(code, 0, errors)
        _, found = self.result()
        self.assertEqual(found["transforms"], ["recompose", "highlight", "lossless_png"])
        self.assertEqual(found["adaptation_note"], note)

        code, errors = self.run_cli("--png", source, transforms="annotate,annotate,lossless_png")
        self.assertEqual(code, 0, errors)
        _, deduped = self.result()
        self.assertEqual(deduped["transforms"], ["annotate", "lossless_png"])
        self.assertNotIn("adaptation_note", deduped)

        self.refuse("adaptation-note", "--png", source, adaptation_note="No transform declared")
        self.refuse("non-empty", "--png", source, transforms="annotate,lossless_png", adaptation_note="   ")

    def test_a_source_whose_look_would_change_is_refused(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes()
        self.refuse("sRGB", "--png", self.source(icc_profile=profile))
        p3 = (31270, 32900, 68000, 32000, 26500, 69000, 15000, 6000)
        for name, values in ((b"gAMA", (100000,)), (b"cHRM", p3)):
            with self.subTest(chunk=name):
                extra = PngImagePlugin.PngInfo()
                extra.add(name, struct.pack(f">{len(values)}I", *values))
                self.refuse("sRGB", "--png", self.source(pnginfo=extra))
        hdr = PngImagePlugin.PngInfo()
        hdr.add(b"cICP", bytes((12, 13, 0, 1)))  # Display P3
        self.refuse("sRGB", "--png", self.source(pnginfo=hdr))
        srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        # The same profile, still named sRGB, with its curves made linear: the name proves nothing.
        curve = b"para" + bytes(8) + struct.pack(">i", 1 << 16)
        linear = re.sub(rb"(?s)para\x00{5}\x03\x00\x00.{4}", curve, srgb)
        self.assertNotEqual(linear, srgb)
        self.refuse("sRGB", "--png", self.source(icc_profile=linear))
        self.refuse("sRGB", "--png", self.source(icc_profile=b"not a profile"))
        self.assertEqual(self.run_cli("--png", self.source(icc_profile=srgb))[0], 0)
        self.result()

    def test_sources_that_would_lose_information_are_refused(self):
        self.refuse("16-bit", "--png", self.source(Image.new("I;16", (4, 4), 9)))
        exif = Image.Exif()
        exif[0x0112] = 6
        self.refuse("orientation", "--png", self.source(exif=exif))
        still = Image.new("RGB", (4, 4), RED)
        self.refuse("animated", "--png", self.source(still, save_all=True, append_images=[Image.new("RGB", (4, 4))]))

    def test_damaged_or_foreign_files_are_refused(self):
        source = self.source(Image.effect_noise((40, 30), 60))
        source.write_bytes(source.read_bytes()[:-200])
        self.refuse("PNG", "--png", source)
        Image.new("RGB", (4, 4)).save(source, format="JPEG")
        self.refuse("PNG", "--png", source)
        source.unlink()
        self.refuse("mine.png", "--png", source)

    def test_damage_that_pillow_would_repair_is_refused(self):
        def chunk(name: bytes, body: bytes) -> bytes:
            return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

        head = PNG_MAGIC + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0)) + chunk(b"tEXt", b"k\0v")
        pixels = zlib.compress(b"\0" + bytes(6))
        source = self.source()
        source.write_bytes(head + chunk(b"IDAT", pixels) + chunk(b"IEND", b""))
        self.assertEqual(self.run_cli("--png", source)[0], 0)
        for body, end in ((pixels + b"more", b""), (pixels, b"more")):
            with self.subTest(end=end):
                source.write_bytes(head + chunk(b"IDAT", body) + chunk(b"IEND", end))
                self.refuse("PNG", "--png", source)

    def test_an_oversized_picture_is_refused_before_it_is_decoded(self):
        source = self.source(Image.new("RGB", (400, 100), BLUE))
        with mock.patch.object(PngImagePlugin.PngImageFile, "load", side_effect=AssertionError("decoded")):
            self.refuse("aspect_downscale", "--png", source, max_px=200)

    def test_an_output_never_replaces_the_source_or_another_output(self):
        source = self.source()
        link = self.dir / "link.png"
        link.symlink_to(source)
        hard = self.dir / "hard.png"
        os.link(source, hard)
        for name in (source, link, hard):
            with self.subTest(name=name.name):
                self.refuse("overwrite", "--png", source, out_png=name)
        self.refuse("overwrite", "--png", source, out_compare=source)
        self.refuse("overwrite", "--png", source, out_recipe=self.out)

    def test_provenance_and_mode_are_required(self):
        source = self.source()
        for option in ("source_id", "figure_ref", "license", "scope", "out_png", "out_recipe"):
            with self.subTest(option=option):
                self.refuse(option.replace("_", "-"), "--png", source, **{option: None})
        self.refuse("license", "--png", source, license=" ")
        self.refuse("source_id", "--png", source, source_id=source)
        self.refuse("--pdf", "--png", source, page=1)
        self.refuse("--pdf")
        self.assertEqual(self.run_cli("--png", source, out_compare=None)[0], 0)
        self.assertFalse(self.sheet.exists())


if __name__ == "__main__":
    unittest.main()
