"""The typed manifest must preserve the HTML surface and the exact source bytes."""

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from test_v4 import Fixture  # noqa: E402
from v4 import manifest, mathml  # noqa: E402
from v4.layouts import LAYOUT_SLOTS  # noqa: E402


class ModelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_model_imports_without_parser_or_site_packages(self):
        result = subprocess.run(
            [sys.executable, "-B", "-E", "-S", "-c",
             "import sys, v4.model; assert not {'v4.manifest', 'v4.mathml', 'lxml'} & sys.modules.keys()"],
            cwd=SCRIPTS, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        from v4 import model

        self.assertIs(manifest.LAYOUT_SLOTS, LAYOUT_SLOTS)
        for cls in (model.Deck, model.Slide, model.Value):
            self.assertIs(getattr(manifest, cls.__name__), cls)
        slide = model.Slide("s1", "Title", "wide", "1", "Intro", ("<p>x</p>",), (), "본문", ())
        self.assertEqual(slide.items, ())
        self.assertEqual((slide.role, slide.table_reason, slide.exempt, slide.bullet_refs), (None, None, (), ()))
        deck = model.Deck("demo", "Deck", "sha", {}, {}, (slide,), "s1")
        self.assertFalse(deck.key_bold)
        self.assertEqual(deck.assets, {})
        self.assertEqual((deck.visual_contract, deck.images), (None, ()))

    def test_internal_keys_exclude_display_text(self):
        from v4 import model

        fixture = Fixture(self.root, bullets=["One result.", {"text": "Another result.", "ref": "panel-1"}])
        fixture.manifest["schema"] = manifest.SCHEMA_KEY_BOLD
        (self.root / "fig.svg").rename(self.root / "data" / "fig.svg")
        fixture.manifest["slides"][0]["canvas"][0]["path"] = "data/fig.svg"
        deck = manifest.load_manifest(fixture.write())
        self.assertFalse(deck.is_v3)
        slide, = deck.slides
        self.assertEqual((slide.subtitle, slide.meta, slide.lead, slide.supported, slide.limits,
                          slide.next_decision), (None, None, None, (), (), None))
        self.assertIsNot(model.DisplayText, model.InternalKey)
        keys = model.deck_internal_keys(deck)
        self.assertIsInstance(keys, frozenset)
        self.assertTrue({"demo", "s01", "panel-1", "rmsd_mean", "S1", "fig.svg"} <= keys)
        self.assertTrue(keys.isdisjoint({None, "", deck.title, slide.title, *slide.bullets,
                                        deck.values["rmsd_mean"].display}))

    def test_visual_items_keep_slide_hashable_and_asset_digests_together(self):
        from v4 import model

        image = model.ImageItem("a.png", b"png", "sha1", 640, 480, {"source_kind": "png"},
                                "Lab", "CC0", "internal", ("crop",), "Trace")
        chart = model.ChartItem("dot", "Error", ({"label": "A"},), ("err",), b"<svg/>", "<svg/>")
        svg = model.SvgItem("b.svg", b"<svg/>", "sha2", "<svg/>")
        self.assertEqual((image.value_refs, svg.value_refs), ((), ()))
        self.assertEqual((chart.x_label, chart.y_label, chart.unit, chart.note), ("", "", "", ""))
        for item in (image, chart, svg):
            self.assertIsInstance(item, model.CanvasItem)
        slide = model.Slide("s1", "Title", "focus", "1", "Results", ("<img>",), ("Trace.",), "본문", (),
                            items=(image,), role="result", bullet_refs=("a",),
                            exempt=(model.Exemption("dense_table", "Full comparison"),))
        self.assertIn(slide, {slide})
        assets = {item.path: item.sha256 for item in (image, svg)}
        deck = model.Deck("demo", "Deck", "sha", {}, {}, (slide,), "s1", model.SCHEMA_KEY_BOLD,
                          assets, visual_contract=1, images=(image,))
        self.assertTrue(deck.key_bold)
        self.assertEqual(deck.assets[deck.images[0].path], image.sha256)

    def test_reused_svg_is_read_once_and_pinned_before_html_normalization(self):
        fixture = Fixture(self.root, ("wide", "split"))
        path = self.root / "fig.svg"
        fixture.manifest["slides"][0]["canvas"][0]["path"] = "./fig.svg"
        raw = b'<?xml version="1.0"?>\r\n<svg>\r\n<text>A</text></svg>'
        path.write_bytes(raw)
        read_bytes = Path.read_bytes
        reads = []

        def read(file):
            if file == path.resolve():
                reads.append(file)
            return read_bytes(file)

        with patch.object(Path, "read_bytes", read):
            deck = manifest.load_manifest(fixture.write())
        self.assertEqual(reads, [path.resolve()])
        digest = hashlib.sha256(raw).hexdigest()
        self.assertEqual(deck.assets, {"./fig.svg": digest, "fig.svg": digest})
        for slide, rel in zip(deck.slides, ("./fig.svg", "fig.svg")):
            self.assertEqual(slide.canvas, tuple(item.html for item in slide.items))
            for item in slide.items:
                self.assertIsInstance(item, manifest.SvgItem)
                self.assertEqual((item.path, item.svg_bytes, item.sha256), (rel, raw, digest))
                self.assertEqual(item.html, "<svg>\n<text>A</text></svg>")

    def test_svg_hooks_are_rejected_but_html_hooks_still_work(self):
        fixture = Fixture(self.root)
        for hook in ('<span data-value="rmsd_mean"></span>', "<text DATA-VALUE = 'rmsd_mean'/>"):
            (self.root / "fig.svg").write_text(f"<svg>{hook}</svg>")
            with self.subTest(hook=hook), self.assertRaisesRegex(manifest.ManifestError, "data-value.*table"):
                manifest.load_manifest(fixture.write())
        fixture.manifest["slides"][0]["canvas"] = [
            {"kind": "html", "html": '<span data-value="rmsd_mean"></span>'}]
        slide = manifest.load_manifest(fixture.write()).slides[0]
        self.assertIsInstance(slide.items[0], manifest.HtmlItem)
        self.assertEqual(slide.value_keys, ("rmsd_mean",))

    def test_table_significance_and_escaped_dollars_are_literal(self):
        text = r"0.01** for \$5 and $x_1$"
        self.assertEqual(manifest.table_cell_parts(text, True), [("text", "0.01** for $5 and "), ("math", "x_1")])
        self.assertEqual(manifest.table_cell_parts(text, False), [("text", text)])
        with self.assertRaises(ValueError):
            manifest.bullet_parts("0.01**", True)
        table = {"kind": "table", "columns": [r"**P** \$5", "$x_1$"],
                 "rows": [["0.01**", r"\$5"], ["$y$", {"value": "rmsd_mean"}]]}
        math = {"kind": "math", "tex": "z", "caption": "Given $w$"}
        fixture = Fixture(self.root, ("split",), canvas=[table, math])
        fixture.manifest["schema"] = manifest.SCHEMA_KEY_BOLD
        slide = manifest.load_manifest(fixture.write()).slides[0]
        first, second = slide.items
        self.assertIsInstance(first, manifest.TableItem)
        self.assertIsInstance(second, manifest.MathItem)
        self.assertEqual((first.columns[0], first.rows[0][1]), (r"**P** \$5", r"\$5"))
        self.assertIn(slide, {slide})
        self.assertEqual((second.tex, second.caption), ("z", "Given $w$"))
        self.assertEqual(slide.canvas, (first.html, second.html))
        self.assertIn("<th>**P** $5</th>", first.html)
        self.assertIn("<td>0.01**</td><td>$5</td>", first.html)
        self.assertEqual([tex for _, tex in slide.equations], ["x_1", "y", "z", "w"])

    def test_tex_error_points_to_supported_syntax(self):
        with self.assertRaises(mathml.TexError) as caught:
            mathml.to_mathml(r"\unknown{x}")
        message = str(caught.exception)
        for macros in (mathml.GREEK, mathml.OPS, mathml.ACCENTS):
            self.assertIn(" ".join(sorted(macros)), message)
        self.assertIn(r"\frac", message)
        self.assertIn(r"\sqrt", message)
        with self.assertRaises(mathml.TexError) as caught:
            mathml.to_mathml("x_")
        self.assertEqual(str(caught.exception), "the TeX ends while an argument is still open")
