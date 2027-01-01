"""PPTX sizing, native cell runs and deck-wide diagnostics without browser capture."""

import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from test_v4 import Fixture  # noqa: E402
from v4 import manifest, pptx_layout as layout  # noqa: E402
from v4.model import (SCHEMA_KEY_BOLD, SCHEMA_V3, Deck, Exemption, HtmlItem, ImageItem,  # noqa: E402
                      Slide, SvgItem, TableItem)
from v4.pptx_raster import V4PptxError  # noqa: E402


def figure(body):
    data = f'<svg viewBox="0 0 600 400">{body}</svg>'.encode()
    return SvgItem("fig.svg", data, manifest.sha256_bytes(data), data.decode())


def slide(sid, *items):
    return Slide(sid, "Title", "wide" if len(items) == 1 else "split", "1", "Method",
                 tuple(item.html for item in items), ("A complete sentence.",), "본문", (), items=items)


def deck(*slides):
    return Deck("demo", "Deck", "sha", {}, {}, slides, "s1", schema=SCHEMA_KEY_BOLD)


class PptxLayoutTests(unittest.TestCase):
    def test_focus_estimate_ignores_ref_and_rejects_overflow_or_broken_refs(self):
        item = figure('<circle id="s01_cover"/>')
        base = replace(slide("s1", item), layout="focus", bullets=("The mean rises here.",))
        linked = replace(base, bullet_refs=("panel-1",))
        self.assertEqual(layout._prose_height(linked, deck(linked), 310.8),
                         layout._prose_height(base, deck(base), 310.8))
        self.assertEqual(layout.preflight_pptx(deck(linked)), [])
        self.assertEqual(layout.preflight_pptx(deck(replace(linked, bullet_refs=("s01_cover",)))), [])
        bad = replace(linked, bullet_refs=("panel-2",))
        self.assertIn("broken_ref", [i.rule for i in layout.preflight_pptx(deck(bad))])
        long = replace(linked, bullets=("explanation " * 60,))
        self.assertIn("R-fit", [i.rule for i in layout.preflight_pptx(deck(long))])

    def test_editorial_title_moves_the_body_without_shrinking(self):
        base = slide("s1", figure("<rect/>"))
        editorial = replace(deck(base), schema=SCHEMA_V3)
        for title, top in (("A short claim", 100.45), ("First line\nSecond line", 132.65),
                           ("This result holds across all tested conditions and all independent samples", 132.65)):
            _, boxes, _ = layout._geometry(replace(base, title=title), editorial)
            x, y, w, _ = boxes[0]
            self.assertEqual((x, w), (36, 888))
            self.assertAlmostEqual(y, top)
        for title in ("One\nTwo\nThree", "Unbounded " * 30):
            issues = layout.preflight_pptx(replace(editorial, slides=(replace(base, title=title),)))
            self.assertEqual([(i.item, i.rule) for i in issues], [("title", "R-fit")])

    def test_bold_title_that_exceeds_the_measured_width_wraps_before_layout(self):
        title = "Equivariant decoder reproduces backbone geometry across unseen"
        self.assertEqual(len(layout._title_lines(title, 888, 28)), 2)
        for overflow in (title + "\n" + title, title + "\nA\nB"):
            with self.assertRaisesRegex(V4PptxError, "title exceeds"):
                layout._title_lines(overflow, 888, 28)

    def test_editorial_stack_allocates_math_height_before_fitting_the_figure(self):
        simple = manifest.MathItem("x", "", "")
        tall = manifest.MathItem(r"\sum_{i=1}^n \frac{a_i}{b_i}", "A caption for the sum.", "")
        other = figure("<rect/>")
        base = replace(slide("s1", simple, other), layout="stack")
        data = replace(deck(base), schema=SCHEMA_V3)
        _, (first, _), _ = layout._geometry(base, data)
        self.assertEqual(first[3], 92)
        wide = replace(other, svg_bytes=b'<svg viewBox="0 0 800 100"/>')
        _, (_, short), _ = layout._geometry(replace(base, items=(simple, wide)), data)
        self.assertEqual(short[3], 111)
        for pair in ((tall, other), (other, tall), (tall, tall)):
            _, (a, b), _ = layout._geometry(replace(base, items=pair), data)
            self.assertAlmostEqual(b[1] - a[1] - a[3], 18)
            self.assertLessEqual(b[1] + b[3], 445.01)
            for item, box in zip(pair, (a, b)):
                if item is tall:
                    self.assertGreater(box[3], 100)
        huge = replace(tall, caption="Many more lines of explanation. " * 100)
        issues = layout.preflight_pptx(replace(data, slides=(replace(base, items=(huge, other)),)))
        self.assertIn("R-fit", [i.rule for i in issues])

    def test_editorial_columns_and_stack_respect_the_narrower_canvas(self):
        item = figure("<rect/>")
        base = slide("s1", item, item)
        data = replace(deck(base), schema=SCHEMA_V3)
        for name, widths in (("split", (432, 432)), ("algo_grid", (432, 432)), ("split_60_40", (518.4, 345.6))):
            _, (a, b), _ = layout._geometry(replace(base, layout=name), data)
            self.assertAlmostEqual(a[2], widths[0])
            self.assertAlmostEqual(b[2], widths[1])
            self.assertAlmostEqual(b[0] - a[0] - a[2], 24)
            self.assertAlmostEqual(b[0] + b[2], 924)
        wide = replace(item, svg_bytes=b'<svg viewBox="0 0 800 100"/>')
        _, boxes, _ = layout._geometry(replace(base, layout="stack", items=(wide, wide)), data)
        self.assertEqual([box[2:] for box in boxes], [(888, 111)] * 2)

    def test_v3_image_text_floor_requires_its_own_explicit_exemption(self):
        base = slide("s1", figure("<rect/>"))
        for size, exempt, fail in ((9.375, (), False), (9.374, (), True),
                                   (8, (Exemption("diagram", "Other rule"),), True),
                                   (8, (Exemption("placed_text_pt", " "),), True),
                                   (8, (Exemption("placed_text_pt", "Original labels"),), False)):
            image = ImageItem("a.png", b"", "sha", 2664, 666, {"source_kind": "pdf",
                              "crop_size_pt": [888, 222], "est_min_text_pt": size},
                              "Lab", "CC0", "internal", (), "Data")
            data = replace(deck(replace(base, items=(image,), exempt=exempt)), schema=SCHEMA_V3)
            warnings = []
            issues = layout.preflight_pptx(data, warnings=warnings)
            self.assertEqual([i.rule for i in issues], ["placed_text_pt"] if fail else [])
            if exempt and not fail:
                self.assertIn("Original labels", " ".join(warnings))

    def test_preflight_uses_contained_png_size_and_crop_scale(self):
        base = replace(slide("s1", figure("<rect/>")), layout="focus")
        for width, fail, warn in ((961, True, False), (962, False, True), (1202, False, True), (1203, False, False)):
            image = ImageItem("a.png", b"", "sha", width, 300, {"source_kind": "pdf", "crop_size_pt": [577.2, 180],
                              "est_min_text_pt": 8}, "Lab", "CC0", "internal", (), "Data")
            warnings = []
            issues = layout.preflight_pptx(deck(replace(base, items=(image,))), warnings=warnings)
            self.assertEqual([i.rule for i in issues], ["PPI"] if fail else [])
            self.assertEqual(any("PPI" in w for w in warnings), warn)
            self.assertTrue(any("9.375" in w for w in warnings))
        warnings = []
        layout.preflight_pptx(deck(replace(base, items=(replace(image, recipe={}),))), warnings=warnings)
        self.assertTrue(any("not measured" in w for w in warnings))

    def test_table_width_and_rendering_use_the_same_literals_and_inline_math(self):
        ctx = layout.BuildContext(deck(), Path("unused"))
        for text, expected in (("0.01**", "0.01**"), (r"\$5", "$5"), ("**P**", "**P**")):
            self.assertEqual(layout.cell_text(text, ctx), expected)
            self.assertEqual(layout.cell_runs(text, ctx, 1400), expected)
            header = layout.cell_runs(text, ctx, 1400, header=True)
            self.assertEqual(header[0][0], expected)
            self.assertEqual(header[0][1]["b"], "1")
        with patch.object(layout, "omml", return_value=etree.Element("math")) as convert:
            runs = layout.cell_runs(r"0.01** \$5 $x_1$", ctx, 1400)
        self.assertEqual("".join(t for t, _ in runs), layout.cell_text(r"0.01** \$5 $x_1$", ctx))
        self.assertEqual(runs[0][1]["b"], "0")
        self.assertIn("omml", runs[-1][1])
        self.assertEqual(convert.call_args.args[0], "x_1")

    def test_label_inheritance_and_required_size(self):
        data = figure('<g font-size="24px"><text>a<tspan>b</tspan></text></g>').svg_bytes
        self.assertEqual(layout.min_label_pt(data, 300, 100), (6.0, None))
        self.assertEqual(layout.min_required_font_px(600, 400, 300, 100), 37.5)
        self.assertEqual(layout.min_label_pt(figure("<rect/>").svg_bytes, 300, 100), (None, "no text"))
        missing = figure('<text><tspan>value</tspan></text>').svg_bytes
        self.assertEqual(layout.min_label_pt(missing, 300, 100), (None, "missing_font_size"))
        self.assertEqual(layout.min_label_pt(missing, 300, 100, require_font_size=False),
                         (None, "label without font-size"))
        self.assertTrue(layout.min_label_pt(b"<svg>", 300, 100)[1].startswith("invalid SVG XML"))

    def test_preflight_collects_every_panel_in_order(self):
        long = "A long cell needs more than six words"
        cited = "Smith et al. (2024) proved the result"
        tall = TableItem(("A",), ((cited,),) + ((long,),) * 20, "")
        wide = TableItem(("A",), (("X" * 200,),), "")
        issues = layout.preflight_pptx(deck(
            slide("s1", tall, HtmlItem("<p>note</p>")),
            slide("s2", figure("<text>x</text>"), figure("<g>")),
            slide("s3", wide, figure('<text font-size="2">tiny</text>')),
            slide("s4", figure('<text data-value="key" font-size="30">value</text>'))))
        self.assertEqual([(issue.slide, issue.item) for issue in issues],
                         [(f"s{n}", f"canvas[{i}]") for n in (1, 2, 3) for i in (0, 1)] + [("s4", "canvas[0]")])
        self.assertTrue(all(issue.rule and issue.fix for issue in issues))
        self.assertIn("20 prose", issues[0].detail)
        self.assertIn("shorten", issues[0].fix)
        self.assertIn("html", issues[1].detail)
        self.assertIn("missing_font_size", issues[2].detail)
        self.assertIn("invalid SVG XML", issues[3].detail)
        self.assertIn("column", issues[4].detail)
        self.assertIn("444", issues[5].detail)
        self.assertIn("min_label_pt", issues[5].detail)
        self.assertIn("min_font_size", issues[5].fix)
        self.assertIn("data-value", issues[6].detail)

    def test_table_failure_identifies_slide_and_prose(self):
        item = TableItem(("Result",), (("These six words make prose here",),), "")
        ctx = layout.BuildContext(deck(), Path("unused"))
        with self.assertRaisesRegex(V4PptxError, r"results.*canvas\[2\].*1 prose.*shorten"):
            layout.table_panel(etree.Element("slide"), item, (0, 0, 400, 10), ctx, False,
                               slide_id="results", canvas_idx=2)

    def test_missing_size_does_not_mask_another_small_label(self):
        svg = figure('<text>missing</text><text font-size="4">tiny</text>')
        issues = layout.preflight_pptx(deck(slide("s1", svg)))
        self.assertEqual([issue.rule for issue in issues], ["F8", "below_floor"])

    def test_svg_fix_points_to_a_pinned_table_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Fixture(Path(tmp))
            (Path(tmp) / "fig.svg").write_text('<svg><text data-value="rmsd_mean"/></svg>')
            with self.assertRaises(manifest.ManifestError) as caught:
                manifest.load_manifest(fixture.write())
            message = str(caught.exception)
            self.assertIn('{"value": key}', message)
            self.assertIn("unverified", message)
            self.assertNotIn("PPTX", message)
            self.assertNotIn("bullet", message)
