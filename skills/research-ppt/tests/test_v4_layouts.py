"""Tests for v4/layouts.py: layout specs and Stage-2 slot boxes (stdlib only)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from v4.layouts import LAYOUTS, compute_boxes  # noqa: E402


class LayoutSpecTests(unittest.TestCase):
    def test_layout_specs(self):
        from v4.layouts import LAYOUT_SLOTS

        frames = {"cover", "section", "conclusion"}
        self.assertEqual({s.name for s in LAYOUTS.values() if s.standalone}, frames)
        self.assertEqual(set(LAYOUT_SLOTS), set(LAYOUTS) - frames - {"focus"})
        self.assertEqual([s.name for s in LAYOUTS.values() if s.aside_prose], ["focus"])
        self.assertEqual(
            {name: (s.slots, s.horizontal, s.stack, s.table_only) for name, s in LAYOUTS.items()},
            {"wide": (1, False, False, False), "split": (2, True, False, False),
             "split_60_40": (2, True, False, False), "stack": (2, False, True, False),
             "dense_table": (1, False, False, True), "algo_grid": (2, True, False, False),
             "focus": (1, False, False, False), **dict.fromkeys(frames, (0, False, False, False))})

    def test_visual_tokens(self):
        from v4 import tokens

        self.assertEqual((tokens.FOCUS_CANVAS_RATIO, tokens.FOCUS_PROSE_RATIO), (0.65, 0.35))
        self.assertEqual(tokens.ASIDE_SHAPE_NAME, "v4-aside")
        self.assertEqual((tokens.PPI_FAIL, tokens.PPI_WARN), (120, 150))
        self.assertEqual((tokens.IMAGE_MAX_PX, tokens.IMAGE_MAX_BYTES), (4096, 12 * 1024 * 1024))

    def test_the_extension_css_passes_the_shared_css_rules_of_a_key_bold_deck(self):
        from v4.render import ASSETS
        from v4.verify import _css_rules

        css = "\n".join((ASSETS / name).read_text("utf-8") for name in ("shell_v2.css", "shell_v2_ext.css"))
        self.assertEqual(_css_rules(css, key_bold=True), [])


class ComputeBoxesTests(unittest.TestCase):
    """A 912 pt wide body from x = 24, with a 24 pt panel gap, an 18 pt row gap and a 92 pt math row."""

    def check(self, layout, expected, kinds=("svg", "svg"), height=400.0, aspects=None):
        boxes = compute_boxes(layout, list(kinds), 100.0, height, aspects)
        self.assertEqual(len(boxes), len(expected))
        for box, want in zip(boxes, expected):
            for got, value in zip(box, want):
                self.assertAlmostEqual(got, value)

    def test_standalone_slides_have_no_canvas(self):
        for layout in ("cover", "section", "conclusion"):
            self.check(layout, [], kinds=[])

    def test_one_slot_fills_the_body(self):
        for layout in ("wide", "dense_table"):
            self.check(layout, [(24, 100, 912, 400)], kinds=["table"])

    def test_focus_reserves_the_aside_outside_its_only_canvas_slot(self):
        from v4.layouts import focus_boxes

        self.check("focus", [(24, 100, 577.2, 400)], kinds=["image"])
        canvas, aside = focus_boxes(93, 409)
        self.assertEqual(compute_boxes("focus", ["chart"], 93, 409), [canvas])
        self.assertAlmostEqual(aside[0] - (canvas[0] + canvas[2]), 24)
        self.assertAlmostEqual(aside[2], 310.8)
        self.assertAlmostEqual(aside[0] + aside[2], 936)
        self.assertEqual((aside[1], aside[3]), (93, 409))

    def test_two_columns_share_the_body(self):
        for layout in ("split", "algo_grid"):
            self.check(layout, [(24, 100, 444, 400), (492, 100, 444, 400)])
        self.check("split_60_40", [(24, 100, 532.8, 400), (580.8, 100, 355.2, 400)])

    def test_stack_rows(self):
        cases = {
            "a figure without an aspect takes what the math row leaves":
                (("math", "svg"), 400.0, None, [(24, 100, 912, 92), (24, 210, 912, 290)]),
            "two rows without an aspect are equal":
                (("table", "svg"), 400.0, [None, None], [(24, 100, 912, 191), (24, 309, 912, 191)]),
            "rows shorter than the band are centred in it":
                (("math", "svg"), 400.0, [None, 4.0], [(24, 131, 912, 92), (24, 241, 912, 228)]),
            "rows that need more than the band fall back to equal ones":
                (("svg", "svg"), 400.0, [4.0, 4.0], [(24, 100, 912, 191), (24, 309, 912, 191)]),
            "no height left for the flexible row is the same fallback":
                (("math", "svg"), 110.0, None, [(24, 100, 912, 46), (24, 164, 912, 46)]),
            "a row never collapses below one point":
                (("svg", "svg"), 10.0, None, [(24, 100, 912, 1), (24, 119, 912, 1)]),
        }
        for label, (kinds, height, aspects, expected) in cases.items():
            with self.subTest(label):
                self.check("stack", expected, kinds, height, aspects)

    def test_an_unknown_layout_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown v4 layout: 'cards'"):
            compute_boxes("cards", ["svg"], 100.0, 400.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
