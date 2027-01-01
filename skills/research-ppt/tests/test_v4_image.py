"""Tests for the v4 PNG, PPI and recipe checks (stdlib only)."""

import hashlib
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from v4 import image  # noqa: E402
from v4.image import (  # noqa: E402
    ImageValidationError,
    check_recipe,
    effective_ppi,
    inspect_png,
    placed_text_pt,
    read_png,
)
from v4.tokens import IMAGE_MAX_BYTES, IMAGE_MAX_PX  # noqa: E402


def chunk(name: bytes, body: bytes = b"") -> bytes:
    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


def png(width=4, height=3, *, depth=8, color=2, interlace=0, before=b"", after=b"", data=None, end=None) -> bytes:
    if data is None:
        data = (b"\0" + b"\x7f" * (width * 3)) * height
    return (image.PNG_MAGIC + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace))
            + before + chunk(b"IDAT", zlib.compress(data)) + after + (chunk(b"IEND") if end is None else end))


def recipe(**changes) -> dict:
    base = {"source_kind": "pdf", "source_id": "doi:10.0/x", "source_sha256": "a" * 64, "png_sha256": "b" * 64,
            "figure_ref": "Fig. 2", "license": "CC BY 4.0", "scope": "internal",
            "transforms": ["crop", "lossless_png"], "tool_version": "prepare_image/1", "page": 4,
            "bbox_pt": [10.0, 20.5, 110.0, 80.5], "crop_size_pt": [100.0, 60.0], "dpi": 300, "est_min_text_pt": None}
    return {**base, **changes}


class ReadPngTests(unittest.TestCase):
    def refuse(self, raw: bytes, words: str) -> None:
        with self.assertRaisesRegex(ImageValidationError, words):
            read_png(raw)

    def test_reports_the_header_the_digest_and_the_chunks(self):
        raw = png(before=chunk(b"pHYs", bytes(9)))
        info = read_png(raw)
        self.assertEqual((info.width, info.height, info.bit_depth, info.color_type), (4, 3, 8, 2))
        self.assertEqual(info.sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(info.chunks, (b"IHDR", b"pHYs", b"IDAT", b"IEND"))

    def test_text_and_exif_chunks_are_refused_on_either_side_of_the_pixels(self):
        for name in image.FORBIDDEN_CHUNKS:
            with self.subTest(chunk=name):
                self.refuse(png(before=chunk(name, b"k\0v")), name.decode())
                self.refuse(png(after=chunk(name, b"k\0v")), name.decode())

    def test_chunks_outside_the_safe_list_are_refused(self):
        for name in (b"iCCP", b"cICP", b"tIME", b"acTL", b"prVt"):
            with self.subTest(chunk=name):
                self.refuse(png(before=chunk(name)), name.decode())

    def test_damage_is_refused(self):
        good = png()
        flipped = bytearray(good)
        flipped[45] ^= 1
        cases = {"not a PNG": b"\xff\xd8\xff" + good, "cut short": good[:-6], "CRC": bytes(flipped),
                 "IEND": png(end=b""), "after IEND": good + b"tail"}
        for words, raw in cases.items():
            with self.subTest(words=words):
                self.refuse(raw, words)
        for cut in range(len(good)):
            with self.subTest(cut=cut), self.assertRaises(ImageValidationError):
                read_png(good[:cut])

    def test_pixel_data_must_fill_the_declared_size_exactly(self):
        row = b"\0" + b"\x7f" * 12
        self.refuse(png(data=row * 2), "pixel data")
        self.refuse(png(data=row * 4), "pixel data")
        raw = image.PNG_MAGIC + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 2, 0, 0, 0))
        self.refuse(raw + chunk(b"IDAT", b"garbage") + chunk(b"IEND"), "pixel data")

    def test_damage_with_a_valid_crc_is_refused(self):
        row = b"\0" + b"\x7f" * 12
        packed = zlib.compress(row * 3)
        head = image.PNG_MAGIC + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 2, 0, 0, 0))
        end, half = chunk(b"IEND"), len(packed) // 2
        split = chunk(b"IDAT", packed[:half]), chunk(b"IDAT", packed[half:])
        self.assertEqual(read_png(head + b"".join(split) + end).chunks.count(b"IDAT"), 2)
        cases = {
            "unknown row filter": (png(data=row * 2 + b"\5" + row[1:]), "filter"),
            "bytes inside IEND": (png(end=chunk(b"IEND", b"s")), "IEND"),
            "bytes after the zlib stream": (head + chunk(b"IDAT", packed + b"secret") + end, "pixel data"),
            "a second whole stream": (head + chunk(b"IDAT", packed) * 2 + end, "pixel data"),
            "IDAT chunks set apart": (head + split[0] + chunk(b"pHYs", bytes(9)) + split[1] + end, "IDAT"),
            "no IDAT": (head + end, "IDAT"),
            "an unfinished stream": (head + chunk(b"IDAT", packed[:-1]) + end, "pixel data")}
        for name, (raw, words) in cases.items():
            with self.subTest(name):
                self.refuse(raw, words)

    def test_safe_chunks_cannot_carry_extra_bytes(self):
        for name, size in ((b"pHYs", 9), (b"sRGB", 1), (b"gAMA", 4), (b"cHRM", 32), (b"tRNS", 6)):
            with self.subTest(chunk=name):
                read_png(png(before=chunk(name, bytes(size))))
                self.refuse(png(before=chunk(name, bytes(size + 1))), name.decode())
                self.refuse(png(before=chunk(name, bytes(size)) * 2), name.decode())
        rows = (b"\0" + bytes(4)) * 3
        for body in (b"", bytes(7), bytes(771)):
            self.refuse(png(color=3, before=chunk(b"PLTE", body), data=rows), "PLTE")
        self.refuse(png(color=3, before=chunk(b"PLTE", bytes(6)) + chunk(b"tRNS", bytes(3)), data=rows), "tRNS")

    def test_palette_and_transparency_order_and_color_constraints(self):
        palette = chunk(b"PLTE", bytes(6))
        alpha = chunk(b"tRNS", bytes(2))
        rgb_alpha = chunk(b"tRNS", bytes(6))
        indexed = dict(color=3, depth=1, data=bytes(6))
        self.assertEqual(read_png(png(**indexed, before=palette + alpha)).bit_depth, 1)
        self.assertEqual(read_png(png(before=palette + rgb_alpha)).color_type, 2)
        for size in (1, 6, 900):
            with self.subTest(late_palette=size):
                self.refuse(png(after=chunk(b"PLTE", bytes(size))), "PLTE")
        self.refuse(png(after=rgb_alpha), "tRNS")
        self.refuse(png(**indexed, before=alpha + palette), "PLTE|tRNS")
        self.refuse(png(**indexed, before=chunk(b"PLTE", bytes(9))), "PLTE")
        for color, channels in ((0, 1), (4, 2)):
            rows = bytes(3 * (1 + 4 * channels))
            self.assertEqual(read_png(png(color=color, data=rows)).color_type, color)
            self.refuse(png(color=color, data=rows, before=palette), "PLTE")

    def test_a_filter_is_checked_in_every_row_of_every_block_and_pass(self):
        rows = [b"\4" + bytes(3000)] * 1500  # 4.5 MB: several decompression blocks
        self.assertEqual(read_png(png(1000, 1500, data=b"".join(rows))).height, 1500)
        for bad in (0, 700, 1499):
            with self.subTest(row=bad):
                data = b"".join([*rows[:bad], b"\5" + bytes(3000), *rows[bad + 1:]])
                self.refuse(png(1000, 1500, data=data), "filter")
        passes = [b"\0" + bytes(3 * width) for width in (1, 1, 2, 2, 2, 4)]
        for bad in range(6):
            with self.subTest(interlaced_row=bad):
                data = b"".join([*passes[:bad], b"\5" + passes[bad][1:], *passes[bad + 1:]])
                self.refuse(png(interlace=1, data=data), "filter")

    def test_a_source_may_carry_metadata_but_not_damage(self):
        text = chunk(b"tEXt", b"k\0v")
        self.assertEqual(inspect_png(png(before=text * 2 + chunk(b"iCCP", b"x"))).width, 4)
        with self.assertRaisesRegex(ImageValidationError, "filter"):
            inspect_png(png(before=text, data=(b"\5" + bytes(12)) * 3))

    def test_interlaced_pixels_are_counted_pass_by_pass(self):
        # 4x3 RGB in Adam7: passes hold 1x1, 1x1, 2x1, 2x2 and 4x1 pixels (passes 2 and 3 are empty here).
        sizes = [(1, 1), (1, 1), (2, 1), (2, 2), (4, 1)]
        data = b"".join((b"\0" + bytes(3 * w)) * h for w, h in sizes)
        self.assertEqual(read_png(png(interlace=1, data=data)).width, 4)
        self.refuse(png(interlace=1, data=data[:-1]), "pixel data")

    def test_header_rules(self):
        self.refuse(png(width=0, data=b""), "size")
        self.refuse(png(depth=4), "bit depth")
        self.refuse(png(depth=16, data=(b"\0" + bytes(24)) * 3), "16-bit")
        self.refuse(png(color=3, data=(b"\0" + bytes(4)) * 3), "PLTE")
        palette = png(color=3, before=chunk(b"PLTE", bytes(6)), data=(b"\0" + bytes(4)) * 3)
        self.assertEqual(read_png(palette).color_type, 3)
        self.refuse(png(before=chunk(b"IHDR", bytes(13))), "IHDR")

    def test_size_limits(self):
        wide = IMAGE_MAX_PX
        self.assertEqual(read_png(png(width=wide, height=1)).width, wide)
        self.refuse(png(width=wide + 1, height=1), "4096")
        self.refuse(png(width=1, height=wide + 1), "4096")
        self.refuse(bytes(IMAGE_MAX_BYTES + 1), "12 MB")


class PpiTests(unittest.TestCase):
    def test_a_figure_that_fills_its_box(self):
        self.assertAlmostEqual(effective_ppi(1200, 600, 720, 360), 120)

    def test_contain_placement_is_measured_not_the_stretched_axis(self):
        # The box is far taller than the picture; stretching would claim 600/720*72 = 60 PPI down.
        self.assertAlmostEqual(effective_ppi(1200, 600, 720, 720), 120)
        self.assertAlmostEqual(effective_ppi(600, 1200, 720, 720), 120)

    def test_impossible_boxes_are_refused(self):
        for args in ((0, 1, 1, 1), (1, 1, 0, 1), (1, 1, 1, -1), (1, 1, float("nan"), 1), (1, 1, float("inf"), 1),
                     (True, 1, 1, 1), (1, 1, 1, True), (10 ** 400, 1, 1, 1)):
            with self.subTest(args=args), self.assertRaises(ImageValidationError):
                effective_ppi(*args)

    def test_text_scales_with_the_fitted_picture_not_with_its_slot(self):
        self.assertAlmostEqual(placed_text_pt(8, 200, 100, 400, 200), 16)
        # A tall crop in a wide slot is limited by the height: the slot's width would claim 32 pt.
        self.assertAlmostEqual(placed_text_pt(8, 100, 200, 400, 200), 8)
        self.assertIsNone(placed_text_pt(None, 100, 200, 400, 200))
        for args in ((0, 1, 1, 1, 1), (8, 0, 1, 1, 1), (8, 1, 1, 1, float("nan")), (True, 1, 1, 1, 1)):
            with self.subTest(args=args), self.assertRaises(ImageValidationError):
                placed_text_pt(*args)


class RecipeTests(unittest.TestCase):
    def assert_problem(self, words: str, value, sha: str = "b" * 64) -> None:
        self.assertRegex(" | ".join(check_recipe(value, sha)), words)

    def test_a_complete_recipe_has_no_problems(self):
        self.assertEqual(check_recipe(recipe(), "b" * 64), [])
        mine = recipe(source_kind="png", scope="external", transforms=["lossless_png"])
        for key in ("page", "bbox_pt", "crop_size_pt", "dpi", "est_min_text_pt"):
            del mine[key]
        self.assertEqual(check_recipe(mine, "b" * 64), [])

    def test_every_required_field_is_required(self):
        for key in recipe():
            with self.subTest(key=key):
                value = recipe()
                del value[key]
                self.assert_problem(key, value)
                if key == "est_min_text_pt":  # null is its honest "not measurable"
                    continue
                self.assert_problem(key, recipe(**{key: None}))
                self.assert_problem(key, recipe(**{key: "  "}))

    def test_a_pdf_recipe_must_say_where_the_crop_came_from(self):
        nan, inf = float("nan"), float("inf")
        for key, values in {
                "page": (0, -1, True, 1.5, "1"),
                "bbox_pt": ([1, 2, 3], [1, 2, 3, 4, 5], [110, 20, 10, 80], [10, 80, 110, 20], [10, 20, nan, 80],
                            [10, 20, 110, inf], [-1, 20, 110, 80], [True, 20, 110, 80], [10, 20, 10 ** 400, 80],
                            "1,2,3,4"),
                "crop_size_pt": ([0, 0], [612, 792], [100.0], [60.0, 100.0], [nan, 60.0], [True, 60.0]),
                "dpi": (0, -300, True, nan, "300"),
                "est_min_text_pt": (0, -1, nan, inf, True, "8")}.items():
            for value in values:
                with self.subTest(key=key, value=str(value)[:40]):
                    self.assert_problem(key, recipe(**{key: value}))
        self.assertEqual(check_recipe(recipe(est_min_text_pt=7.22), "b" * 64), [])

    def test_a_local_path_is_not_a_source_id(self):
        for value in ("/Users/me/paper.pdf", "~/paper.pdf", " /data/x", "C:\\x.pdf", "d:/x.pdf", "\\\\host\\x",
                      "file:///x.pdf", "FILE:/x"):
            with self.subTest(value=value):
                self.assert_problem("source_id", recipe(source_id=value))
        for value in ("doi:10.1101/2024.01", "https://arxiv.org/abs/2503.00307", "arXiv:2503.00307", "my run/fig 3"):
            with self.subTest(value=value):
                self.assertEqual(check_recipe(recipe(source_id=value), "b" * 64), [])

    def test_changed_bytes_are_refused(self):
        self.assert_problem("does not match", recipe(), "c" * 64)

    def test_transforms_that_change_the_data_are_refused(self):
        for name in ("ai_generate", "upscale", "sharpen", "color_adjust", "inpaint", "made_up", 3, ["crop"]):
            with self.subTest(name=name):
                self.assert_problem("not allowed", recipe(transforms=["crop", name]))
        self.assert_problem("transforms", recipe(transforms="crop"))

    def test_adaptation_transforms_and_note_on_png_recipes(self):
        def png_recipe(**changes):
            base = recipe(source_kind="png", transforms=["lossless_png"])
            for key in ("page", "bbox_pt", "crop_size_pt", "dpi", "est_min_text_pt"):
                del base[key]
            return {**base, **changes}

        for name in image.ADAPTATION_TRANSFORMS:
            with self.subTest(name=name):
                self.assertEqual(check_recipe(png_recipe(transforms=[name, "lossless_png"]), "b" * 64), [])
                self.assertEqual(
                    check_recipe(png_recipe(transforms=[name, "lossless_png"], adaptation_note="Added callout."),
                                 "b" * 64),
                    [])
                self.assert_problem("source_kind 'png'", recipe(transforms=["crop", name, "lossless_png"]))
        for bad_note in ("", "   ", 123, None):
            with self.subTest(bad_note=bad_note):
                self.assert_problem("adaptation_note",
                                    png_recipe(transforms=["annotate", "lossless_png"], adaptation_note=bad_note))
        self.assert_problem("requires at least one adaptation transform",
                            png_recipe(transforms=["lossless_png"], adaptation_note="Unexpected note"))

    def test_closed_choices_and_digests(self):
        self.assert_problem("source_kind", recipe(source_kind="svg"))
        self.assert_problem("source_kind", recipe(source_kind=["pdf"]))
        self.assert_problem("scope", recipe(scope="public"))
        self.assert_problem("source_sha256", recipe(source_sha256="A" * 64))
        self.assert_problem("object", ["not", "a", "recipe"])


class ImportTests(unittest.TestCase):
    def test_the_module_needs_only_the_standard_library(self):
        code = f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import v4.image; assert 'PIL' not in sys.modules"
        subprocess.run([sys.executable, "-B", "-E", "-S", "-c", code], check=True)


if __name__ == "__main__":
    unittest.main()
