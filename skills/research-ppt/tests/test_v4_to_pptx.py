"""Tests for the Stage-2 bridge: a verified v4/2 deck rendered as one native PPTX.

Runs offline: the SVG rasteriser is replaced by a fixed 1x1 PNG, so these tests check the OOXML
the bridge writes, not Chromium. They need the vault header template, and skip without it.
"""

import base64
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from zipfile import ZIP_DEFLATED, ZipFile

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parents[0] / "scripts"
for entry in (str(TESTS), str(SCRIPTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import native_equations  # noqa: E402
import v4_to_pptx  # noqa: E402
from init_deck import DEFAULT_BASELINE_PPTX  # noqa: E402
from lxml import etree  # noqa: E402
from test_v4 import TABLE, Fixture  # noqa: E402  - one deck fixture, shared with Stage 1
from v4 import layouts, pptx_layout, pptx_raster, tokens, verify  # noqa: E402
from v4.manifest import LAYOUT_SLOTS, load_manifest, sha256_bytes  # noqa: E402
from v4.publish import PublishError  # noqa: E402
from v4.render import render_deck  # noqa: E402
from v4.verify import LABEL_FLOOR_RATIO, R7_MIN_LABEL_PX  # noqa: E402

P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
A14 = "{http://schemas.microsoft.com/office/drawing/2010/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
SVG_NS = "{http://schemas.microsoft.com/office/drawing/2016/SVG/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS = {"p": P[1:-1], "a": A[1:-1], "mc": MC[1:-1]}

LAYOUTS = ("wide", "split", "split_60_40", "stack", "dense_table", "algo_grid")
MATH = {"kind": "math", "tex": r"s_j = \frac{\lambda\,E_j}{(J + 1)\,w}", "caption": "with $w$ the width"}
BULLETS = ["The **damping term** widens the band at $\\lambda = 0.5$.",
           "The mean error rises with damping."]
ONE_PX_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
# A header with inline maths beside a very short column: the narrow column must not break a word,
# and the header runs must stay white on navy even though they carry their own run options.
MATH_TABLE = {"kind": "table",
              "columns": ["Experimental condition", "Unique $k = 5$", "N"],
              "rows": [["Plain baseline setting", "42.10 %", "8"],
                       ["Weighted setting with a profile", {"value": "rmsd_mean"}, "12"]]}
# Each layout's canvas, so one deck exercises every slot count and all three canvas kinds.
CANVASES = {
    "wide": [{"kind": "svg", "path": "fig.svg"}],
    "split": [{"kind": "svg", "path": "fig.svg"}, MATH_TABLE],
    "split_60_40": [{"kind": "svg", "path": "fig.svg"}, TABLE],
    "stack": [MATH, {"kind": "svg", "path": "fig.svg"}],
    "dense_table": [TABLE],
    "algo_grid": [{"kind": "svg", "path": "fig.svg"}, {"kind": "svg", "path": "fig.svg"}],
}

# The six-layout /2 deck, recorded before the module split: a commit that only moves code keeps both.
# Re-record one only in a commit that means to change that output.
V2_HTML_GOLDEN = "97cc3659c4c45f4c9bb00238ff0dd1d192d98e2194f63f0d700baeabd6eb2095"
PACKAGE_GOLDEN = "34055b1fb36589f153fc7ce462e0b18c6fad4b20901e667d13c03da7cd14cbbd"
# Vault and Office files the package is built from. Another version of either is another baseline.
PACKAGE_INPUTS = {
    "header template": "9c879934b3a3609bd4f36920227a49d256377470bc393dbab42cd3bde215362d",
    "MathML-to-OMML stylesheet": "5558e69d8bd6534927c4176bd5d5032d0d4bdc17bdaab7de580ca41e996a609b",
}


def _shapes(root: etree._Element) -> dict[str, tuple[float, ...]]:
    """Every placed shape as (x, y, w, h) in points. A graphicFrame carries its own p:xfrm."""
    boxes = {}
    for shape in list(root.iter(f"{P}sp")) + list(root.iter(f"{P}pic")) + list(root.iter(f"{P}graphicFrame")):
        identity = shape.find(f".//{P}cNvPr")
        xfrm = shape.find(f"{P}spPr/{A}xfrm")
        if xfrm is None:
            xfrm = shape.find(f"{P}xfrm")
        if identity is None or xfrm is None:
            continue
        off, ext = xfrm.find(f"{A}off"), xfrm.find(f"{A}ext")
        if off is None or ext is None:
            continue
        boxes[identity.get("name", "")] = tuple(
            int(v) / tokens.EMU_PT
            for v in (off.get("x"), off.get("y"), ext.get("cx"), ext.get("cy"))
        )
    return boxes


@unittest.skipIf(DEFAULT_BASELINE_PPTX is None or not DEFAULT_BASELINE_PPTX.is_file(),
                 "vault header template not available")
class BridgeCase(unittest.TestCase):
    """One deck built once; every test reads the same package."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.deck_dir = cls.root / "deck"
        cls.deck_dir.mkdir()
        cls.manifest_path = cls.build_fixture(cls.deck_dir)
        cls.deck = load_manifest(cls.manifest_path)
        cls.receipt_path = cls.write_receipt(cls.root / "receipt.json", cls.deck)
        cls.template_sha = sha256_bytes(DEFAULT_BASELINE_PPTX.read_bytes())
        cls.out = cls.root / "out" / "deck.pptx"
        cls.record = cls.run_build(cls.out)
        with ZipFile(cls.out) as archive:
            cls.files = {name: archive.read(name) for name in archive.namelist()}
        cls.slides = [etree.fromstring(cls.files[f"ppt/slides/slide{n}.xml"])
                      for n in range(1, len(cls.deck.slides) + 1)]

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    @staticmethod
    def build_fixture(deck_dir: Path) -> Path:
        fixture = Fixture(deck_dir, LAYOUTS)
        fixture.manifest["schema"] = "research-ppt-v4/2"
        for slide in fixture.manifest["slides"]:
            slide["canvas"] = CANVASES[slide["layout"]]
            slide["bullets"] = list(BULLETS)
        return fixture.write()

    @staticmethod
    def write_receipt(path: Path, deck, **overrides) -> Path:
        checks = {"browser": "PASS", "R1": "PASS"}
        if deck.is_v3:
            checks = dict.fromkeys((*verify.RULES_V3, "offline", "inert", "parity", "id_invariance", "browser"), "PASS")
        receipt = {
            "schema": deck.schema, "stage": "full", "deck_id": deck.deck_id,
            "manifest_sha256": deck.manifest_sha256,
            "checks": checks, "assets": deck.assets,
            "slides": [s.id for s in deck.slides],
            "equations": [{"id": eid, "slide": s.id, "tex_sha256": sha256_bytes(tex.encode("utf-8"))}
                          for s in deck.slides for eid, tex in s.equations],
        }
        receipt.update(overrides)
        path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        return path

    @classmethod
    def run_build(cls, out: Path, manifest: Path | None = None, receipt: Path | None = None,
                  contact_sheet: Path | None = None):
        with mock.patch.object(
            v4_to_pptx, "_rasterise",
            lambda paths, out_dir, scale=2: {p: cls._png(out_dir, p) for p in paths},
        ):
            return v4_to_pptx.build(manifest or cls.manifest_path, receipt or cls.receipt_path,
                                    out, baseline=DEFAULT_BASELINE_PPTX,
                                    contact_sheet=contact_sheet)

    @staticmethod
    def _png(out_dir: Path, path: Path) -> Path:
        png = Path(out_dir) / pptx_raster.raster_name(path)
        png.write_bytes(ONE_PX_PNG)
        return png

    def test_focus_png_preserves_original_bytes_without_browser_or_svg(self):
        from test_v4_image import png, recipe
        from test_v4_manifest_ext import IMAGE, REF

        folder = self.root / "png-only"
        folder.mkdir()
        raw = png(1280, 640)
        (folder / "plot.png").write_bytes(raw)
        meta = recipe(png_sha256=sha256_bytes(raw), bbox_pt=[0, 0, 400, 200],
                      crop_size_pt=[400, 200], est_min_text_pt=8)
        (folder / "plot.json").write_text(json.dumps(meta))
        fx = Fixture(folder, canvas=[IMAGE], layout="focus", bullets=[REF])
        fx.manifest.update(schema="research-ppt-v4/2", visual_contract=1)
        manifest = fx.write()
        receipt = self.write_receipt(folder / "receipt.json", load_manifest(manifest))
        out = folder / "out/deck.pptx"
        with mock.patch.object(v4_to_pptx, "_rasterise") as capture:
            record = v4_to_pptx.build(manifest, receipt, out)
            capture.assert_not_called()
        with ZipFile(out) as package:
            root = etree.fromstring(package.read("ppt/slides/slide1.xml"))
            self.assertIsNone(root.find(f".//{SVG_NS}svgBlip"))
            self.assertNotIn(b".svg", package.read("ppt/slides/_rels/slide1.xml.rels"))
            self.assertNotIn(b"image/svg+xml", package.read("[Content_Types].xml"))
            self.assertEqual(package.read("ppt/media/research-ppt-figure-s01-fig1.png"), raw)
        boxes = _shapes(root)
        self.assertEqual(boxes["v4-aside"], (625.2, 93, 310.8, 409))
        self.assertEqual(boxes["Figure::s01-fig1"], (24, 153.2, 577.2, 288.6))
        aside = root.xpath('.//p:sp[p:nvSpPr/p:cNvPr[@name="v4-aside"]]', namespaces=NS)[0]
        self.assertEqual("".join(aside.itertext()), "Read the plot.")
        self.assertTrue(all(r.get("sz") == "2000" and r.get("b") == "0" for r in aside.iter(f"{A}rPr")))
        self.assertEqual(record["lint"]["violations"], 0)
        image, = record["images"]
        self.assertEqual(image["sha256"], sha256_bytes(raw))
        self.assertEqual(image["placed_pt"], [577.2, 288.6])
        self.assertAlmostEqual(image["effective_ppi"], 1280 * 72 / 577.2, places=2)
        self.assertAlmostEqual(image["placed_text_pt"], 8 * 577.2 / 400, places=3)
        self.assertNotIn("images", self.record)

    def test_editorial_package_has_native_frames_and_dynamic_header(self):
        folder = self.root / "editorial"
        folder.mkdir()
        formula = dict(MATH, tex=r"\sum_{i=1}^n \frac{a_i}{b_i}", caption="The sum includes all of the measured terms.")
        fx = Fixture(folder, canvas=[formula], bullets=["Read the **result** for each group."])
        fx.manifest["schema"] = "research-ppt-v4/3"
        slide, = fx.manifest["slides"]
        slide["title"] = "The wider band\nretains the signal"
        fx.manifest["slides"] = [
            dict(id="intro", title="A study", layout="cover", subtitle="The question",
                 meta="Group meeting at the lab this week", notes_ko="시작"),
            dict(id="part", title="Method", layout="section", section={"number": "02"}, lead="Why", notes_ko="절"),
            slide, dict(slide, id="focus", layout="focus", title="Focus", canvas=[TABLE],
                        bullets=[{"text": "Read the table.", "ref": "panel-1"}]),
            dict(id="end", title="Takeaway", layout="conclusion", supported=["Strong signal"],
                 limits=["Small sample"], next_decision="Test again", notes_ko="결론")]
        manifest = fx.write()
        receipt = self.write_receipt(folder / "full.json", load_manifest(manifest))
        out = folder / "out/deck.pptx"
        record = self.run_build(out, manifest, receipt)
        self.assertEqual(record["lint"], {"violations": 0, "warnings": 0, "undetermined": 0})
        with ZipFile(out) as z:
            roots = [etree.fromstring(z.read(f"ppt/slides/slide{n}.xml")) for n in range(1, 6)]
        cover, section, body, focus, end = map(_shapes, roots)
        for root in roots:
            self.assertNotIn("title-band", _shapes(root))
            self.assertNotIn("[panel-1]", "".join(root.itertext()))
        self.assertTrue({"cover-title", "cover-subtitle", "cover-meta",
                         "editorial-rule-lead", "editorial-rule-mid", "editorial-rule-rest"} <= cover.keys())
        self.assertTrue({"section-title", "section-index", "section-lead",
                         "editorial-rule-lead", "editorial-rule-mid", "editorial-rule-rest"} <= section.keys())
        self.assertNotIn("cover-accent-0", cover)
        self.assertEqual(cover["cover-title"][0], 36)
        self.assertFalse({"editorial-title", "editorial-kicker"} & (cover.keys() | section.keys()))
        self.assertEqual({run.get("sz") for run in roots[2].xpath(
            ".//p:sp[starts-with(p:nvSpPr/p:cNvPr/@name,'Native Equation::')]//a:rPr", namespaces=NS)}, {"2800"})
        self.assertEqual(body["editorial-title"], (36, 42, 888, 64.4))
        self.assertEqual(body["editorial-rule-lead"], (36, 114.4, 66, 2.25))
        self.assertEqual(body["editorial-rule-mid"], (102, 114.4, 24, 2.25))
        self.assertEqual(body["editorial-rule-rest"][2:], (798, 0.75))
        self.assertEqual(body["math-accent"][2], 3)
        self.assertGreater(body["math-strip"][3], 100)
        equation = next(box for name, box in body.items() if name.startswith("Native Equation::"))
        self.assertGreaterEqual(equation[3], 65 + 10.8)
        self.assertAlmostEqual(equation[1] + equation[3], body["v3-math-caption"][1], places=3)
        self.assertEqual(focus["v4-aside"], (621.6, 100.45, 302.4, 401.55))
        self.assertTrue({"editorial-title", "supported", "limits", "next-decision"} <= end.keys())
        self.assertLess(end["supported"][0], end["limits"][0])
        self.assertIn("conclusion-divider", end)
        self.assertEqual(roots[1].find(f"{P}cSld/{P}bg/{P}bgPr/{A}solidFill/{A}srgbClr").get("val"), "F4F6F9")
        for root in roots:
            self.assertEqual(root.xpath(".//a:fld/a:rPr/a:solidFill/a:srgbClr/@val", namespaces=NS), ["5B6472"])
        for root, name in ((roots[0], "cover-meta"), (roots[2], "v3-math-caption")):
            props, = root.xpath('.//p:sp[p:nvSpPr/p:cNvPr[@name=$n]]//a:rPr', namespaces=NS, n=name)
            self.assertEqual(props.get("sz"), "1300")
            self.assertEqual(props.find(f"{A}solidFill/{A}srgbClr").get("val"), "5B6472")
        for prefix in ("Native Equation::", "Native Equation Fallback::"):
            colors = roots[2].xpath('.//p:sp[starts-with(p:nvSpPr/p:cNvPr/@name,$n)]//a:rPr/a:solidFill/a:srgbClr/@val',
                                    namespaces=NS, n=prefix)
            self.assertEqual(set(colors), {"1A1F2B"})
        rows = roots[3].findall(f".//{A}tr")
        self.assertEqual(len(rows), 2)
        for row, color in zip(rows, ("14294B", "1A1F2B")):
            self.assertEqual(set(row.xpath(".//a:rPr/a:solidFill/a:srgbClr/@val", namespaces=NS)), {color})
            for cell in row.iter(f"{A}tcPr"):
                self.assertIsNotNone(cell.find(f"{A}noFill"))
                for edge in ("lnL", "lnR"):
                    self.assertIsNotNone(cell.find(f"{A}{edge}/{A}noFill"))
                self.assertEqual(cell.find(f"{A}lnB/{A}solidFill/{A}srgbClr").get("val"), "D4DCE6")
        for root, name, color in ((roots[2], "math-strip", "F4F6F9"), (roots[2], "math-accent", "00917F"),
                                  (roots[4], "decision-strip", "EFF5FC")):
            shape, = root.xpath('.//p:sp[p:nvSpPr/p:cNvPr[@name=$n]]/p:spPr', namespaces=NS, n=name)
            self.assertEqual(shape.find(f"{A}solidFill/{A}srgbClr").get("val"), color)
            self.assertIsNotNone(shape.find(f"{A}ln/{A}noFill"))
        for name, size, color in (("editorial-title", "2800", "14294B"),
                                  ("editorial-number", "1300", "1F5FBF"), ("editorial-kicker", "1300", "5B6472")):
            props = roots[2].xpath('.//p:sp[p:nvSpPr/p:cNvPr[@name=$n]]//a:rPr', namespaces=NS, n=name)
            self.assertTrue(props)
            for prop in props:
                self.assertEqual((prop.get("sz"), prop.get("b")), (size, "1"))
                self.assertEqual(prop.find(f"{A}solidFill/{A}srgbClr").get("val"), color)

    def test_external_png_target_exits_two_without_publication(self):
        out = self.root / "external" / "deck.pptx"
        insert = v4_to_pptx.replace_svg_equations.insert_pictures

        def tamper(files, items):
            insert(files, items)
            part = "ppt/slides/_rels/slide1.xml.rels"
            rels = etree.fromstring(files[part])
            png = next(r for r in rels if r.get("Target").endswith(".png"))
            png.set("Target", "https://example.invalid/image.png")
            files[part] = etree.tostring(rels)

        with mock.patch.object(v4_to_pptx.replace_svg_equations, "insert_pictures", side_effect=tamper), \
                mock.patch.object(v4_to_pptx, "_rasterise", lambda paths, d: {p: self._png(d, p) for p in paths}):
            code, error = self.cli("--manifest", self.manifest_path, "--receipt", self.receipt_path, "--out", out)
        self.assertEqual(code, 2)
        self.assertIn("invalid picture package", error)
        self.assertNotIn("Traceback", error)
        self.assertFalse(out.parent.exists())

    def test_chart_preserves_svg_and_fallback_and_rejects_substitution(self):
        from test_v4_manifest_ext import CHART

        folder = self.root / "chart"
        folder.mkdir()
        fx = Fixture(folder, canvas=[CHART], layout="focus")
        fx.manifest.update(schema="research-ppt-v4/2", visual_contract=1)
        manifest = fx.write()
        deck = load_manifest(manifest)
        receipt = self.write_receipt(folder / "receipt.json", deck)
        out = folder / "out/deck.pptx"
        self.run_build(out, manifest, receipt)
        stem = "ppt/media/research-ppt-figure-s01-fig1"
        with ZipFile(out) as package:
            self.assertEqual(package.read(stem + ".svg"), deck.slides[0].items[0].svg_bytes)
            self.assertEqual(package.read(stem + ".png"), ONE_PX_PNG)
            self.assertIn(b"svgBlip", package.read("ppt/slides/slide1.xml"))
        insert = v4_to_pptx.replace_svg_equations.insert_pictures

        def tamper(files, items):
            insert(files, items)
            files[stem + ".svg"] += b" "

        with mock.patch.object(v4_to_pptx.replace_svg_equations, "insert_pictures", side_effect=tamper):
            with self.assertRaisesRegex(v4_to_pptx.V4PptxError, "SHA"):
                self.run_build(out, manifest, receipt)

    # ─── header geometry ───

    def test_header_matches_the_stage_one_geometry_on_every_slide(self):
        for number, root in enumerate(self.slides, start=1):
            boxes = _shapes(root)
            for name, expected in tokens.HEADER_BOXES.items():
                self.assertAlmostEqual(boxes[name][0], expected[0], places=2, msg=f"{name} s{number}")
                self.assertAlmostEqual(boxes[name][1], expected[1], places=2, msg=f"{name} s{number}")
                self.assertAlmostEqual(boxes[name][2], expected[2], places=2, msg=f"{name} s{number}")
                self.assertAlmostEqual(boxes[name][3], expected[3], places=2, msg=f"{name} s{number}")

    def test_separator_overlaps_the_title_band_so_no_seam_shows(self):
        sx, sy, _, sh = tokens.HEADER_BOXES["section-separator"]
        _, ty, tw, _ = tokens.HEADER_BOXES["title-band"]
        self.assertGreater(sy + sh, ty)
        self.assertLess(sx, tw)

    def test_section_name_box_is_widened_from_the_baseline_default(self):
        ext = self.slides[0].xpath(
            ".//p:sp[p:nvSpPr/p:cNvPr[@name='section-name']]/p:spPr/a:xfrm/a:ext", namespaces=NS)
        self.assertEqual(ext[0].get("cx"), str(pptx_layout.emu(480.0)))
        self.assertNotEqual(ext[0].get("cx"), "5600000")

    # ─── body layout ───

    def test_every_body_shape_stays_inside_the_safe_area(self):
        for number, root in enumerate(self.slides, start=1):
            for name, (x, y, w, h) in _shapes(root).items():
                if name in tokens.HEADER_BOXES:
                    continue
                self.assertGreaterEqual(round(x, 2), tokens.BODY_X, f"{name} s{number}")
                self.assertGreaterEqual(round(y, 2), tokens.BODY_TOP, f"{name} s{number}")
                self.assertLessEqual(round(x + w, 2), tokens.BODY_X + tokens.BODY_W,
                                     f"{name} s{number}")
                self.assertLessEqual(round(y + h, 2), tokens.BODY_BOTTOM, f"{name} s{number}")

    def test_canvas_and_prose_keep_their_gap_on_every_layout(self):
        for number, root in enumerate(self.slides, start=1):
            boxes = _shapes(root)
            prose = boxes["v4-prose"]
            tops = [box for name, box in boxes.items()
                    if name not in tokens.HEADER_BOXES and name != "v4-prose"]
            self.assertTrue(tops, f"slide {number} has no canvas shape")
            lowest = max(box[1] + box[3] for box in tops)
            self.assertGreaterEqual(round(prose[1] - lowest, 2), 0.0, f"slide {number} overlaps prose")

    def test_each_layout_gets_one_shape_per_declared_slot(self):
        for root, slide in zip(self.slides, self.deck.slides):
            names = set(_shapes(root))
            figures = len([n for n in names if n.startswith("Figure::")])
            tables = len(root.findall(f".//{A}tbl"))
            maths = len([n for n in names if n.startswith("Native Equation::")])
            self.assertEqual(figures + tables + maths, LAYOUT_SLOTS[slide.layout],
                             f"{slide.id} {slide.layout}: {sorted(names)}")

    # ─── maths ───

    def test_inline_maths_is_a_run_inside_the_paragraph_it_belongs_to(self):
        root = self.slides[0]
        paragraph = root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='v4-prose']]//a:p", namespaces=NS)[0]
        kinds = [etree.QName(child).localname for child in paragraph]
        self.assertEqual(kinds, ["pPr", "r", "r", "r", "AlternateContent", "r", "endParaRPr"],
                         "prose, the bold key, prose, the equation, then the rest, in order")
        choice = paragraph.find(f"{MC}AlternateContent/{MC}Choice")
        self.assertEqual(choice.get("Requires"), "a14")
        self.assertIsNotNone(choice.find(f".//{A14}m/{M}oMath"))
        self.assertIsNone(choice.find(f".//{M}oMathPara"), "an inline run must not open a maths line")
        self.assertIsNotNone(paragraph.find(f"{MC}AlternateContent/{MC}Fallback/{A}r"))

    def test_display_maths_is_a_centred_maths_paragraph_with_a_text_fallback(self):
        stack = self.slides[LAYOUTS.index("stack")]
        native = stack.xpath(
            ".//p:sp[p:nvSpPr/p:cNvPr[starts-with(@name,'Native Equation::')]]", namespaces=NS)
        self.assertEqual(len(native), 1)
        self.assertIsNotNone(native[0].find(f".//{A14}m/{M}oMathPara/{M}oMath"))
        fallback = stack.xpath(
            ".//mc:Fallback/p:sp[p:nvSpPr/p:cNvPr[starts-with(@name,'Native Equation Fallback::')]]",
            namespaces=NS)
        self.assertEqual(len(fallback), 1)
        self.assertIn("s", "".join(fallback[0].itertext()))

    def test_table_cells_carry_inline_maths_and_pinned_values(self):
        split = self.slides[LAYOUTS.index("split")]
        table = split.find(f".//{A}tbl")
        self.assertIsNotNone(table)
        self.assertIn("1.23", "".join(table.itertext()), "the pinned value must be rendered")
        self.assertTrue(list(table.iter(f"{A14}m")), "a header's $...$ must stay editable maths")

    def test_table_header_runs_stay_white_and_bold_on_the_navy_row(self):
        table = self.slides[LAYOUTS.index("split")].find(f".//{A}tbl")
        header = table.find(f"{A}tr")
        for cell in header.findall(f"{A}tc"):
            properties = list(cell.iter(f"{A}rPr"))
            self.assertTrue(properties)
            for run in properties:
                # Every run, Office Math included, states white; only the text runs carry weight,
                # because Cambria Math keeps its own.
                self.assertEqual({c.get("val") for c in run.iter(f"{A}srgbClr")}, {"FFFFFF"},
                                 etree.tostring(cell)[:160])
            for run in cell.xpath(".//a:r/a:rPr", namespaces=NS):
                self.assertEqual(run.get("b"), "1")

    def test_no_table_column_is_narrower_than_its_longest_word(self):
        for root, slide in zip(self.slides, self.deck.slides):
            for table in root.iter(f"{A}tbl"):
                widths = [int(col.get("w")) / tokens.EMU_PT
                          for col in table.find(f"{A}tblGrid")]
                size = int(next(iter(table.iter(f"{A}rPr"))).get("sz")) / 100
                rows = table.findall(f"{A}tr")
                for index, width in enumerate(widths):
                    def longest(cells, i=index):
                        return max((len(word) for row in cells
                                    for word in "".join(row.findall(f"{A}tc")[i].itertext()).split()),
                                   default=1)
                    # The header is bold, so its words are measured wider than the body's.
                    needed = max(longest(rows[:1]) * tokens.HEADER_CHAR_FACTOR,
                                 longest(rows[1:] or rows) * tokens.CHAR_FACTOR) * size
                    self.assertGreaterEqual(round(width, 1),
                                            round(needed + tokens.CELL_PAD_X, 1) - 0.1,
                                            f"{slide.id} column {index} breaks a word")

    def test_a_crowded_table_tightens_its_cell_padding_instead_of_spilling(self):
        """Six rows in a short panel: the padding gives way before the prose does."""
        root = etree.fromstring(self.files["ppt/slides/slide1.xml"])
        ctx = v4_to_pptx.BuildContext(deck=self.deck, xslt=native_equations.resolve_xslt())
        panel = (tokens.BODY_X, tokens.BODY_TOP, tokens.BODY_W, 150.0)
        item = {"kind": "table", "columns": ["Weight rule", "Reversals", "At floor"],
                "rows": [[f"Scaling rule {n}", f"{n}0", f"{n}"] for n in range(6)]}
        pptx_layout.table_panel(root, item, panel, ctx, False)
        frame = root.find(f".//{P}graphicFrame")
        height = int(frame.find(f"{P}xfrm/{A}ext").get("cy")) / tokens.EMU_PT
        top = int(frame.find(f"{P}xfrm/{A}off").get("y")) / tokens.EMU_PT
        self.assertLessEqual(round(top + height, 1), panel[1] + panel[3])
        for cell in frame.iter(f"{A}tcPr"):  # the 12 pt floor leaves padding as the only thing to trade
            self.assertIn(cell.get("marT"), {str(tokens.TIGHT_PAD_TB), str(tokens.TIGHTEST_PAD_TB)})
            self.assertEqual(cell.get("marB"), cell.get("marT"))

    def _table_frame(self, item, height):
        root = etree.fromstring(self.files["ppt/slides/slide1.xml"])
        ctx = v4_to_pptx.BuildContext(deck=self.deck, xslt=native_equations.resolve_xslt())
        panel = (tokens.BODY_X, tokens.BODY_TOP, tokens.BODY_W, height)
        pptx_layout.table_panel(root, item, panel, ctx, False)
        return root.find(f".//{P}graphicFrame")

    def test_a_table_that_needs_the_tightest_padding_keeps_the_gate_floor(self):
        """Five one-line rows in a 123 pt panel (the shape of a real slide) stay at 14 pt."""
        item = {"kind": "table", "columns": ["Open question", "Current state"],
                "rows": [["Item alpha", "No sample in this batch reached more than one settled state."],
                         ["Item beta", "Counted and listed, but its origin stays unclear for now."],
                         ["Item gamma", "Size and sign differ, and the cause is not yet separated."],
                         ["Item delta", "Kept apart from the pooled totals and shown on its own."]]}
        frame = self._table_frame(item, 123.1)
        self.assertEqual({r.get("sz") for r in frame.iter(f"{A}rPr")}, {str(tokens.CAPTION_SZ)})
        for cell in frame.iter(f"{A}tcPr"):
            self.assertEqual(cell.get("marT"), str(tokens.TIGHTEST_PAD_TB))

    def test_the_tightest_padding_is_kept_for_the_last_font_step(self):
        """A larger font that only fits at 2 pt padding loses to the 14 pt step at its normal padding."""
        item = {"kind": "table", "columns": ["Open question", "Current state"],
                "rows": [[f"Question {n}", "Counted and listed, origin not yet established."] for n in range(5)]}
        frame = self._table_frame(item, 160.0)
        self.assertEqual({r.get("sz") for r in frame.iter(f"{A}rPr")}, {str(tokens.CAPTION_SZ)})

    def test_a_table_of_citations_is_not_held_to_the_prose_floor(self):
        """The gate exempts a citation paragraph, so a table of them may drop to the table floor."""
        item = {"kind": "table", "columns": ["Case", "Source"],
                "rows": [[f"Case {n}", "Reported in Smith et al. (2024) across the first full group"]
                         for n in range(6)]}
        frame = self._table_frame(item, 160.0)
        self.assertEqual({r.get("sz") for r in frame.iter(f"{A}rPr")}, {str(tokens.TABLE_FLOOR_SZ)})

    def test_a_table_that_cannot_fit_at_the_gate_floor_is_refused_not_shrunk(self):
        item = {"kind": "table", "columns": ["Open question", "Current state"],
                "rows": [[f"Question {n}", "Tallied and listed, origin not established clearly."]
                         for n in range(6)]}
        with self.assertRaisesRegex(v4_to_pptx.V4PptxError, r"14 pt floor.*split the table across slides"):
            self._table_frame(item, 100.0)

    def test_a_table_of_short_cells_steps_down_to_the_table_floor_and_no_lower(self):
        """The gate holds a numeric table to 0.6 of the body (12 pt): no step goes below that share."""
        item = {"kind": "table", "columns": ["Rule", "Reversals", "At floor"],
                "rows": [[f"Rule {n}", f"{n}0", f"{n}"] for n in range(6)]}
        frame = self._table_frame(item, 160.0)
        self.assertEqual({r.get("sz") for r in frame.iter(f"{A}rPr")}, {str(tokens.TABLE_FLOOR_SZ)})
        self.assertEqual(min(tokens.TABLE_SZ_STEPS), tokens.TABLE_FLOOR_SZ)
        self.assertAlmostEqual(tokens.TABLE_FLOOR_SZ / tokens.PROSE_SZ, tokens.TABLE_FLOOR_RATIO)

    def test_a_numeric_table_that_cannot_fit_at_the_table_floor_is_refused(self):
        item = {"kind": "table", "columns": ["Rule", "Reversals", "At floor"],
                "rows": [[f"Rule {n}", f"{n}0", f"{n}"] for n in range(9)]}
        with self.assertRaisesRegex(v4_to_pptx.V4PptxError, r"12 pt floor.*split the table across slides"):
            self._table_frame(item, 100.0)

    def test_a_number_and_its_unit_never_break_across_lines(self):
        item = {"kind": "table", "columns": ["Metric", "Share", "Gap"],
                "rows": [["Rows", "10.96 %", "3.81 Å"], ["Runs", "5.30 x", "12 seeds"]]}
        frame = self._table_frame(item, 200.0)
        texts = [t.text for t in frame.iter(f"{A}t")]
        for glued in ("10.96\u00a0%", "3.81\u00a0Å", "5.30\u00a0x"):
            self.assertIn(glued, texts)
        self.assertIn("12 seeds", texts)  # a word that is no unit keeps its ordinary space

    def test_a_glued_unit_counts_as_one_word_for_the_column_width(self):
        ctx = v4_to_pptx.BuildContext(deck=self.deck, xslt=native_equations.resolve_xslt())
        # 80 pt holds the two-word cell's longest word but not the glued "10.96 %" in one piece.
        self.assertIsNone(pptx_layout.table_metrics(["A", "B"], [["x", "10.96 %"]], ctx, 1200, 80.0))
        self.assertIsNotNone(pptx_layout.table_metrics(["A", "B"], [["x", "10.96 and"]], ctx, 1200, 80.0))

    def test_a_pinned_value_keeps_its_unit_on_its_number(self):
        ctx = v4_to_pptx.BuildContext(deck=self.deck, xslt=native_equations.resolve_xslt())
        self.assertEqual(pptx_layout.cell_text({"value": "rmsd_mean"}, ctx), "1.23\u00a0Å")

    def test_every_office_math_run_carries_an_explicit_size(self):
        for number, root in enumerate(self.slides, start=1):
            for equation in root.iter(f"{A14}m"):
                properties = list(equation.iter(f"{A}rPr"))
                self.assertTrue(properties, f"slide {number}: an equation with no run properties")
                for run in properties:
                    self.assertIsNotNone(run.get("sz"), f"slide {number}: a math run without @sz")

    def test_display_maths_is_sized_for_its_own_slot(self):
        stack = self.slides[LAYOUTS.index("stack")]
        native = stack.xpath(
            ".//p:sp[p:nvSpPr/p:cNvPr[starts-with(@name,'Native Equation::')]]", namespaces=NS)[0]
        sizes = {run.get("sz") for run in native.iter(f"{A}rPr")}
        self.assertEqual(sizes, {str(tokens.DISPLAY_MATH_SZ)})

    def test_the_title_drops_a_step_rather_than_wrapping_the_band(self):
        for root, slide in zip(self.slides, self.deck.slides):
            size = root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='title-band']]//a:rPr",
                              namespaces=NS)[0]
            expected = (tokens.TITLE_SZ_LONG
                        if len(slide.title) > tokens.TITLE_LONG_CHARS else tokens.TITLE_SZ)
            self.assertEqual(size.get("sz"), str(expected))
            self.assertEqual(size.get("b"), "0", "the Stage-1 title is regular, not bold")

    def test_every_manifest_equation_appears_once_as_office_maths(self):
        expected = sum(len(s.equations) for s in self.deck.slides)
        found = sum(len(list(root.iter(f"{A14}m"))) for root in self.slides)
        self.assertEqual(found, expected)
        self.assertEqual(self.record["equations_parity"], {"count": expected, "status": "PASS"})

    def test_bold_key_terms_survive_as_bold_runs(self):
        prose = self.slides[0].xpath(
            ".//p:sp[p:nvSpPr/p:cNvPr[@name='v4-prose']]//a:rPr[@b='1']", namespaces=NS)
        self.assertTrue(prose, "a **key** span must stay bold in the PPTX")

    # ─── figures ───

    def test_each_figure_is_one_picture_with_both_an_svg_and_a_png(self):
        for number, (root, slide) in enumerate(zip(self.slides, self.deck.slides), start=1):
            expected = len([c for c in CANVASES[slide.layout] if c["kind"] == "svg"])
            pictures = list(root.iter(f"{P}pic"))
            self.assertEqual(len(pictures), expected, f"slide {number}")
            rels = etree.fromstring(self.files[f"ppt/slides/_rels/slide{number}.xml.rels"])
            targets = {rel.get("Id"): rel.get("Target") for rel in rels}
            for picture in pictures:
                blip = picture.find(f".//{A}blip")
                svg_blip = picture.find(f".//{SVG_NS}svgBlip")
                self.assertTrue(targets[blip.get(f"{REL}embed")].endswith(".png"))
                self.assertTrue(targets[svg_blip.get(f"{REL}embed")].endswith(".svg"))
                self.assertIn(f"ppt/media/{Path(targets[blip.get(f'{REL}embed')]).name}", self.files)

    def test_the_package_declares_png_and_svg_content_types(self):
        types = self.files["[Content_Types].xml"].decode("utf-8")
        self.assertIn('Extension="png"', types)
        self.assertIn('Extension="svg"', types)

    # ─── notes ───

    def test_notes_carry_the_korean_script_and_one_latex_line_per_equation(self):
        for number, slide in enumerate(self.deck.slides, start=1):
            notes = self.files[f"ppt/notesSlides/notesSlide{number}.xml"].decode("utf-8")
            self.assertIn(slide.notes_ko[:12], notes)
            self.assertEqual(notes.count("Native PowerPoint equation source"), len(slide.equations))

    def test_rebuilding_does_not_duplicate_the_latex_lines(self):
        again = self.root / "again" / "deck.pptx"
        self.run_build(again)
        with ZipFile(again) as archive:
            notes = archive.read("ppt/notesSlides/notesSlide1.xml").decode("utf-8")
        first = self.files["ppt/notesSlides/notesSlide1.xml"].decode("utf-8")
        self.assertEqual(notes.count("Native PowerPoint equation source"),
                         first.count("Native PowerPoint equation source"))

    # ─── Stage-1 parity, the gate ───

    def cli(self, *args):
        with contextlib.redirect_stderr(io.StringIO()) as stderr, contextlib.redirect_stdout(io.StringIO()):
            code = v4_to_pptx.main(list(map(str, args)))
        return code, stderr.getvalue()

    def test_v3_requires_each_stage_one_check_to_pass(self):
        folder = self.root / "stage-one-checks"
        folder.mkdir()
        fx = Fixture(folder, canvas=[TABLE], bullets=["Read the **results**."])
        fx.manifest["schema"] = "research-ppt-v4/3"
        deck = load_manifest(fx.write())
        path = self.write_receipt(folder / "full.json", deck)
        checks = json.loads(path.read_bytes())["checks"]
        self.assertEqual(len(checks), 15)
        v4_to_pptx._parity(deck, path)
        for key in checks:
            missing = checks.copy()
            del missing[key]
            for changed in (missing, {**checks, key: "FAIL"}):
                with self.subTest(key=key, value=changed.get(key)):
                    self.write_receipt(path, deck, checks=changed)
                    with self.assertRaisesRegex(v4_to_pptx.V4PptxError, "Stage-1 checks"):
                        v4_to_pptx._parity(deck, path)

    def test_bad_checks_assets_and_duplicate_equations_stop_before_rendering(self):
        data = json.loads(self.receipt_path.read_bytes())
        out = self.root / "blocked" / "deck.pptx"
        for field, value, reason in (
            ("checks", None, "--browser-check"),
            ("checks", {}, "--browser-check"),
            ("checks", {"R1": "PASS"}, "--browser-check"),
            ("checks", {"browser": "FAIL"}, "--browser-check"),
            ("checks", {"browser": "PASS", "R1": "FAIL"}, "--browser-check"),
            ("assets", None, "assets"),
            ("assets", {"fig.svg": "0" * 64}, "assets"),
            ("equations", data["equations"] + data["equations"][:1], "duplicate equation"),
        ):
            with self.subTest(field=field, value=value), mock.patch.object(v4_to_pptx, "_build_package") as render:
                bad = {**data, field: value}
                if value is None:
                    del bad[field]
                receipt = self.root / "bad-stage1.json"
                receipt.write_text(json.dumps(bad))
                code, error = self.cli("--manifest", self.manifest_path, "--receipt", receipt, "--out", out)
                self.assertEqual(code, 2)
                self.assertIn(reason, error)
                render.assert_not_called()
                self.assertFalse(out.parent.exists())

    def test_render_and_fallback_use_only_the_validated_snapshot(self):
        original = self.deck.slides[0].items[0].svg_bytes
        out = self.root / "snapshot" / "deck.pptx"

        def capture(paths, scratch):
            self.assertEqual([p.name for p in paths], ["s01-fig1.svg"])
            self.assertEqual([p.read_bytes() for p in paths], [original])
            return {p: self._png(scratch, p) for p in paths}

        with mock.patch.object(v4_to_pptx, "load_manifest", return_value=self.deck), \
                mock.patch.object(v4_to_pptx, "_rasterise", side_effect=capture):
            v4_to_pptx.build(self.root / "absent.json", self.receipt_path, out)
        with ZipFile(out) as z:
            self.assertEqual({z.read(n) for n in z.namelist() if n.endswith(".svg")}, {original})

    def test_check_only_collects_failures_and_warns_without_rendering(self):
        folder = self.root / "preflight"
        folder.mkdir()
        manifest = self.build_fixture(folder)
        figure = folder / "fig.svg"
        svg = figure.read_text()
        with mock.patch.object(v4_to_pptx, "_build_package") as render, \
                mock.patch.object(v4_to_pptx, "_rasterise") as capture:
            for attrs, reason in (('font-size="1em"', "1em"),
                                  ('font-size="15" transform="scale(2)"', "scaling transform")):
                figure.write_text(svg.replace('font-size="15"', attrs))
                code, error = self.cli("--check-only", "--manifest", manifest)
                self.assertEqual(code, 0)
                self.assertIn("label size not measured", error)
                self.assertIn(reason, error)
            figure.write_text(svg.replace('font-size="15"', '').replace('0 0 400 200', '0,0,400,200'))
            code, error = self.cli("--check-only", "--manifest", manifest, "--out", folder / "out/deck.pptx")
            self.assertEqual(code, 2)
            self.assertIn("s01 canvas[0] [F8]", error)
            self.assertIn("s06 canvas[1] [SVG]", error)
            self.assertIn("four space-separated numbers", error)
            self.assertFalse((folder / "out").exists())
            render.assert_not_called()
            capture.assert_not_called()

    def test_check_only_measures_wrapped_svg_text_and_tails(self):
        folder = self.root / "wrapped-labels"
        folder.mkdir()
        fixture = Fixture(folder)
        fixture.manifest["schema"] = self.deck.schema
        manifest = fixture.write()
        for tag in ("textPath", "a"):
            wrapped = f'<{tag} href="#p">label</{tag}>'
            cases = (
                (f"<text>{wrapped}</text>", 2, "[F8]"),
                (f'<text font-size="16">{wrapped}</text>', 2, "min_label_pt=6"),
                (f'<text font-size="32">plain<{tag} font-size="8">tiny</{tag}></text>', 2, "min_label_pt=3"),
                (f'<text font-size="16"><{tag}><tspan font-size="32">big</tspan>tail</{tag}></text>',
                 2, "min_label_pt=6"),
                (f'<text font-size="32">{wrapped}</text>', 0, ""),
                (f'<text font-size="1em">{wrapped}</text>', 0, "label size not measured"),
            )
            for body, expected, message in cases:
                with self.subTest(body=body):
                    (folder / "fig.svg").write_text(
                        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2432 840">'
                        f'<path id="p" d="M20 80 H1000"/>{body}</svg>')
                    code, error = self.cli("--check-only", "--manifest", manifest)
                    self.assertEqual(code, expected, error)
                    if message:
                        self.assertIn(message, error)
                    else:
                        self.assertEqual(error, "")

    def test_lint_rejects_a_visible_filename_before_publication(self):
        folder = self.root / "failed-lint"
        folder.mkdir()
        fixture = Fixture(folder, ("dense_table",), bullets=["We read the results from metrics.csv."])
        fixture.manifest["schema"] = self.deck.schema
        manifest = fixture.write()
        receipt = self.write_receipt(folder / "full.json", load_manifest(manifest))
        out = folder / "out" / "deck.pptx"
        code, error = self.cli("--manifest", manifest, "--receipt", receipt, "--out", out)
        self.assertEqual(code, 2)
        self.assertIn("R-face [slide1]", error)
        self.assertFalse(out.parent.exists())

    def test_bad_templates_and_failed_sheet_tools_exit_two(self):
        out = self.root / "tool-error" / "deck.pptx"
        args = ("--manifest", self.manifest_path, "--receipt", self.receipt_path, "--out", out)
        for baseline in (self.root / "missing.pptx", self.manifest_path):
            code, error = self.cli(*args, "--baseline", baseline)
            self.assertEqual(code, 2)
            self.assertIn(str(baseline), error)

        bad_template = self.root / "broken.pptx"
        for missing in (True, False):
            with ZipFile(DEFAULT_BASELINE_PPTX) as source, ZipFile(bad_template, "w") as target:
                for name in source.namelist():
                    if name == "ppt/presentation.xml":
                        if not missing:
                            target.writestr(name, b"<broken>")
                    else:
                        target.writestr(name, source.read(name))
            code, error = self.cli(*args, "--baseline", bad_template)
            self.assertEqual(code, 2)
            self.assertIn(str(bad_template), error)

        stylesheet = self.root / "broken.xsl"
        for xml in ("<broken>", "<wrong/>"):
            stylesheet.write_text(xml)
            code, error = self.cli(*args, "--xslt", stylesheet)
            self.assertEqual(code, 2)
            self.assertIn(str(stylesheet), error)

        def run(command, **kwargs):
            if command[0] == failing:
                raise subprocess.CalledProcessError(3, command, stderr=b"x" * 800 + b"final message")
            Path(command[-1]).with_suffix(".pdf").touch()

        for failing in ("soffice", "pdftoppm"):
            with mock.patch("shutil.which", return_value="tool"), mock.patch("subprocess.run", side_effect=run), \
                    mock.patch.object(v4_to_pptx, "_rasterise", lambda paths, d: {p: self._png(d, p) for p in paths}):
                code, error = self.cli(*args, "--contact-sheet", out.with_suffix(".png"))
            self.assertEqual(code, 2)
            self.assertIn(failing, error)
            self.assertIn("final message", error)
            self.assertNotIn("x" * 501, error)
        self.assertFalse(out.parent.exists())

    def test_a_tampered_equation_refuses_the_build(self):
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        manifest["slides"][LAYOUTS.index("stack")]["canvas"][0]["tex"] = r"s_j = 0"
        tampered = self.deck_dir / "tampered.json"
        tampered.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(v4_to_pptx.V4PptxError) as caught:
            self.run_build(self.root / "no" / "deck.pptx", manifest=tampered)
        self.assertIn("manifest", str(caught.exception))

    def test_only_a_stage_one_full_receipt_is_accepted(self):
        a2 = self.write_receipt(self.root / "a2.json", self.deck, stage="a2")
        with self.assertRaises(v4_to_pptx.V4PptxError):
            self.run_build(self.root / "no" / "deck.pptx", receipt=a2)

    def test_an_equation_missing_from_the_receipt_refuses_the_build(self):
        receipt = json.loads(self.receipt_path.read_text(encoding="utf-8"))
        receipt["equations"] = receipt["equations"][:-1]
        short = self.root / "short.json"
        short.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(v4_to_pptx.V4PptxError) as caught:
            self.run_build(self.root / "no" / "deck.pptx", receipt=short)
        self.assertIn("parity", str(caught.exception))

    def test_an_unmappable_canvas_kind_is_named_rather_than_dropped(self):
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        manifest["slides"][0]["canvas"] = [{"kind": "html", "html": "<p>x</p>"}]
        broken = self.deck_dir / "broken.json"
        broken.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        # The parity gate would fire first, so give this manifest its own matching receipt.
        receipt = self.write_receipt(self.root / "broken-receipt.json", load_manifest(broken))
        with self.assertRaises(Exception) as caught:
            self.run_build(self.root / "no" / "deck.pptx", manifest=broken, receipt=receipt)
        self.assertIn("kind", str(caught.exception))

    # ─── receipt and template safety ───

    def test_the_receipt_records_both_hashes_and_the_unverified_route(self):
        record = json.loads((self.out.parent / "receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(record["manifest_sha256"], self.deck.manifest_sha256)
        self.assertEqual(record["stage1_receipt_sha256"],
                         sha256_bytes(self.receipt_path.read_bytes()))
        self.assertEqual(record["pptx_sha256"], sha256_bytes(self.out.read_bytes()))
        self.assertEqual(record["lint"], {"violations": 0, "warnings": 0, "undetermined": 0})
        self.assertEqual(record["route"], v4_to_pptx.ROUTE)
        self.assertEqual(record["native_equations"], v4_to_pptx.NATIVE_EQUATION_STATUS)

    def test_the_receipt_records_the_smallest_label_of_every_figure(self):
        labels = self.record["figure_labels"]
        self.assertEqual(labels["floor_pt"], tokens.LABEL_FLOOR_PT)
        # one share of the body, on the slide and on the 1280 px stage alike
        self.assertEqual(labels["floor_pt"], tokens.PROSE_SZ / 100 * LABEL_FLOOR_RATIO)
        self.assertEqual(labels["floor_pt"], R7_MIN_LABEL_PX * 0.75)
        self.assertEqual(len(labels["figures"]), self.record["figures"])
        placed = {name: box for root in self.slides for name, box in _shapes(root).items()}
        for entry in labels["figures"]:
            # the fixture label is 15 units tall in a 400-unit-wide viewBox
            self.assertAlmostEqual(entry["min_label_pt"],
                                   15 * placed[f"Figure::{entry['id']}"][2] / 400, delta=0.01)
            self.assertNotIn("reason", entry)
        self.assertEqual(labels["below_floor"], [])

    def test_a_new_label_below_the_floor_fails_and_a_carried_one_is_only_recorded(self):
        deck_dir = self.root / "small-labels"
        deck_dir.mkdir()
        manifest = self.build_fixture(deck_dir)
        figure = deck_dir / "fig.svg"
        figure.write_text(figure.read_text().replace('font-size="15"', 'font-size="4"'))
        receipt = self.write_receipt(self.root / "small-labels.json", load_manifest(manifest))
        out = deck_dir / "out" / "deck.pptx"
        previous = out.parent / "receipt.json"
        ids = [entry["id"] for entry in self.record["figure_labels"]["figures"]]

        def run(previous_deck_id=None):
            if previous_deck_id is not None:
                previous.parent.mkdir(parents=True, exist_ok=True)
                previous.write_text(json.dumps(
                    {"deck_id": previous_deck_id, "figure_labels": {"below_floor": ids}}))
            stderr = io.StringIO()
            with mock.patch.object(
                v4_to_pptx, "_rasterise",
                lambda paths, out_dir, scale=2: {p: self._png(out_dir, p) for p in paths},
            ), contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
                code = v4_to_pptx.main(["--manifest", str(manifest), "--receipt", str(receipt),
                                        "--out", str(out), "--baseline", str(DEFAULT_BASELINE_PPTX)])
            return code, stderr

        for other in (None, "another-deck"):  # a new deck, then a receipt that is not this deck's
            code, stderr = run(other)
            self.assertEqual(code, 2)
            self.assertIn("set font-size to at least", stderr.getvalue())
            self.assertEqual(stderr.getvalue().count("[below_floor]"), len(ids))
            self.assertFalse(out.exists())
        for malformed in (dict.fromkeys(ids, False), [*ids, None]):
            previous.write_text(json.dumps(
                {"deck_id": self.deck.deck_id, "figure_labels": {"below_floor": malformed}}))
            code, error = self.cli("--manifest", manifest, "--check-only", "--out", out)
            self.assertEqual(code, 2)
            self.assertEqual(error.count("[below_floor]"), len(ids))
        code, stderr = run(load_manifest(manifest).deck_id)  # this deck's receipt already lists them
        self.assertEqual(code, 0)
        labels = json.loads((out.parent / "receipt.json").read_text(encoding="utf-8"))["figure_labels"]
        self.assertEqual(len(labels["figures"]), self.record["figures"])
        self.assertEqual(labels["below_floor"], [entry["id"] for entry in labels["figures"]])
        warnings = [line for line in stderr.getvalue().splitlines() if "below the" in line]
        self.assertEqual(len(warnings), len(labels["figures"]))
        before = previous.read_bytes()
        code, error = self.cli("--manifest", manifest, "--check-only", "--out", out)
        self.assertEqual(code, 0)
        self.assertEqual(error.count("carried from the previous receipt"), len(ids))
        self.assertEqual(previous.read_bytes(), before)

    def test_every_zip_entry_carries_the_fixed_time_mode_and_compression(self):
        with ZipFile(self.out) as archive:
            entries = archive.infolist()
        self.assertEqual({e.date_time for e in entries}, {v4_to_pptx.ZIP_ENTRY_TIME})
        self.assertEqual({e.external_attr for e in entries}, {0o600 << 16})
        self.assertEqual({e.compress_type for e in entries}, {ZIP_DEFLATED})

    def test_the_same_inputs_give_the_same_package_bytes_a_day_later(self):
        again = self.root / "later" / "deck.pptx"
        # zip times have a 2 s grain, so a plain rebuild could pass by landing in the same tick
        with mock.patch("time.time", return_value=time.time() + 86400):
            record = self.run_build(again)
        self.assertEqual(again.read_bytes(), self.out.read_bytes())
        self.assertEqual(record["pptx_sha256"], self.record["pptx_sha256"])

    def test_the_package_parts_match_the_stored_golden(self):
        inputs = {"header template": self.template_sha, "MathML-to-OMML stylesheet":
                  sha256_bytes(native_equations.resolve_xslt().read_bytes())}
        changed = [name for name, digest in inputs.items() if digest != PACKAGE_INPUTS[name]]
        if changed:
            self.skipTest(f"golden recorded with another {' and '.join(changed)}")
        # part names, order and bytes, not the zip itself: its deflate stream varies with zlib
        self.assertEqual(len(self.files), 53)
        listing = "".join(f"{name} {sha256_bytes(data)}\n" for name, data in self.files.items())
        self.assertEqual(sha256_bytes(listing.encode("utf-8")), PACKAGE_GOLDEN, listing)

    def test_a_broken_manifest_exits_two_rather_than_raising(self):
        broken = self.deck_dir / "not-a-deck.json"
        broken.write_text('{"schema": "research-ppt-v4/2"}', encoding="utf-8")
        code = v4_to_pptx.main(["--manifest", str(broken), "--receipt", str(self.receipt_path),
                                "--out", str(self.root / "no" / "deck.pptx")])
        self.assertEqual(code, 2)
        self.assertFalse((self.root / "no").exists())

    def test_a_failed_contact_sheet_publishes_nothing(self):
        out = self.root / "sheetless" / "deck.pptx"
        with mock.patch.object(v4_to_pptx, "_contact_sheet",
                               side_effect=v4_to_pptx.V4PptxError("no renderer")):
            with self.assertRaises(v4_to_pptx.V4PptxError):
                self.run_build(out, contact_sheet=self.root / "sheetless" / "sheet.png")
        self.assertFalse(out.exists(), "a half-published deck must never survive")
        self.assertFalse((out.parent / "receipt.json").exists())

    def test_the_vault_baseline_template_is_never_written_to(self):
        self.assertEqual(sha256_bytes(DEFAULT_BASELINE_PPTX.read_bytes()), self.template_sha)

    def test_aliases_are_rejected_before_rendering(self):
        out = self.root / "aliases" / "deck.pptx"
        out.parent.mkdir()
        hard = out.parent / "hard"
        hard.hardlink_to(self.deck_dir / "data/metrics.json")
        link = out.parent / "link"
        link.symlink_to(self.manifest_path)
        with mock.patch.object(v4_to_pptx, "_build_package", side_effect=AssertionError("rendered")):
            for target in (link, hard, self.deck_dir / "fig.svg", DEFAULT_BASELINE_PPTX,
                           native_equations.resolve_xslt(), out, out.parent / "receipt.json", out / "sheet.png"):
                with self.subTest(target=target), self.assertRaises(PublishError):
                    self.run_build(out, contact_sheet=target)
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = v4_to_pptx.main(["--manifest", str(self.manifest_path), "--receipt", str(self.receipt_path),
                                        "--out", str(self.receipt_path.with_name("deck.pptx"))])
            self.assertEqual(code, 2)
            self.assertIn("receipt.json", stderr.getvalue())
        self.assertFalse(out.exists())

    def test_failed_sheet_install_restores_deck_receipt_and_sheet(self):
        folder = self.root / "rollback"
        folder.mkdir()
        out, receipt, sheet = (folder / name for name in ("deck.pptx", "receipt.json", "sheet.png"))
        for path in (out, receipt, sheet):
            path.write_bytes(path.name.encode())
        replace = os.replace

        def fail_sheet(source, target):
            if target == sheet and source.parent.name != "previous":
                raise OSError("failed sheet install")
            replace(source, target)

        with mock.patch("os.replace", side_effect=fail_sheet), \
                mock.patch.object(v4_to_pptx, "_contact_sheet", return_value=self.deck_dir / "fig.svg"), \
                self.assertRaises(PublishError):
            self.run_build(out, contact_sheet=sheet)
        for path in (out, receipt, sheet):
            self.assertEqual(path.read_bytes(), path.name.encode())

    def test_replacing_output_symlink_preserves_its_target(self):
        original = self.root / "original"
        original.write_bytes(b"original")
        out = self.root / "symlink" / "deck.pptx"
        out.parent.mkdir()
        out.symlink_to(original)
        record = self.run_build(out)
        self.assertFalse(out.is_symlink())
        self.assertEqual(original.read_bytes(), b"original")
        self.assertEqual(sha256_bytes(out.read_bytes()), record["pptx_sha256"])

    def test_bad_receipt_exits_two_without_publishing(self):
        receipt = self.root / "invalid.json"
        out = self.root / "invalid" / "deck.pptx"
        malformed = json.loads(self.receipt_path.read_bytes())
        malformed["equations"] = [{}]
        for data in (None, b"{", b"\xff", b"[]", json.dumps(malformed).encode()):
            if data is not None:
                receipt.write_bytes(data)
            with self.subTest(data=data), contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(v4_to_pptx.main(["--manifest", str(self.manifest_path),
                                                 "--receipt", str(receipt), "--out", str(out)]), 2)
                self.assertIn("v4_to_pptx:", stderr.getvalue())
                self.assertFalse(out.parent.exists())


class HtmlGoldenTests(unittest.TestCase):
    """Stage 1 on the same deck: no template needed, so this one never skips."""

    def test_v2_renders_to_the_stored_golden_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            deck = load_manifest(BridgeCase.build_fixture(Path(tmp)))
            html = render_deck(deck, deck.slides)
        self.assertEqual(sha256_bytes(html.encode("utf-8")), V2_HTML_GOLDEN)


class GeometryTests(unittest.TestCase):
    """The canvas allocator alone: no template and no renderer needed."""

    def stack(self, aspects=None, height: float = 400.0) -> list:
        return layouts.compute_boxes("stack", ["math", "svg"], 100.0, height, aspects)

    def test_a_stacked_figure_takes_only_the_height_its_aspect_needs(self):
        rows = self.stack([None, 4.0])
        self.assertAlmostEqual(rows[0][3], tokens.MATH_ROW_H)
        self.assertAlmostEqual(rows[1][3], tokens.BODY_W / 4.0)
        used = sum(box[3] for box in rows) + tokens.STACK_GAP
        self.assertAlmostEqual(rows[0][1], 100.0 + (400.0 - used) / 2, places=6)

    def test_a_figure_with_no_aspect_still_absorbs_the_slack(self):
        rows = self.stack()
        self.assertAlmostEqual(rows[0][3], tokens.MATH_ROW_H)
        self.assertAlmostEqual(rows[1][3], 400.0 - tokens.MATH_ROW_H - tokens.STACK_GAP)
        self.assertAlmostEqual(rows[0][1], 100.0)

    def test_a_stack_that_cannot_fit_falls_back_to_equal_rows(self):
        rows = self.stack([None, 8.0], height=120.0)
        self.assertAlmostEqual(rows[0][3], rows[1][3])
        self.assertAlmostEqual(rows[0][1], 100.0)

    def test_the_aspect_comes_from_the_figures_viewbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            manifest = BridgeCase.build_fixture(folder)
            (folder / "fig.svg").write_bytes(b'<svg viewBox="0 0 2400 300"/>')
            deck = load_manifest(manifest)
            slide = deck.slides[LAYOUTS.index("stack")]
            _, boxes, _ = pptx_layout._geometry(slide, deck)
            self.assertAlmostEqual(boxes[1][3], tokens.BODY_W / 8)

    def test_the_smallest_label_scales_with_the_fitted_picture(self):
        def measure(body: str, w: float = 300.0, h: float = 300.0, box: str = "0 0 600 400"):
            data = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}">{body}</svg>'.encode()
            return pptx_layout.min_label_pt(data, w, h, require_font_size=False)

        # width-limited fit, 300 / 600: the 12-unit tspan is the smallest label drawn
        self.assertEqual(measure('<g font-size="20"><text>a<tspan font-size="12">b</tspan></text></g>'
                                 '<text style="font-size: 16px" transform="translate(4 4)">c</text>'
                                 '<text font-size="2"> </text>'), (6.0, None))
        # height-limited fit, 100 / 400
        self.assertEqual(measure('<text font-size="20">a</text>', w=900.0, h=100.0), (5.0, None))
        for body, reason in (
            ("<rect/>", "no text"),
            ('<g transform="scale(2)"><text font-size="20">a</text></g>', "scaling transform"),
            ("<text>a</text>", "label without font-size"),
            ('<text font-size="1em">a</text>', "font-size '1em'"),
            ("<style>text{font-size:9px}</style><text>a</text>", "stylesheet font rule"),
        ):
            self.assertEqual(measure(body), (None, reason))
        self.assertEqual(measure('<text font-size="20">a</text>', box="0 0 600"),
                         (None, "no four-value viewBox"))


class ContactSheetTests(unittest.TestCase):
    def test_isolated_profile_and_bounded_converters(self):
        for tool in ("soffice", "pdftoppm"):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory(prefix="sheet test ") as tmp:
                scratch = Path(tmp)
                profile = scratch / "lo_profile"
                if tool == "pdftoppm":
                    profile.mkdir()  # A previous conversion may already have initialized it.

                def run(args, **kwargs):
                    self.assertEqual(kwargs.get("timeout"), 120)
                    if args[0] == "soffice":
                        self.assertTrue(profile.is_dir())
                        self.assertIn(f"-env:UserInstallation={profile.resolve().as_uri()}", args)
                    if args[0] == tool:
                        raise subprocess.TimeoutExpired(args, kwargs["timeout"])
                    (scratch / "out.pdf").touch()

                with mock.patch("shutil.which", return_value="tool"), mock.patch("subprocess.run", side_effect=run):
                    with self.assertRaisesRegex(v4_to_pptx.V4PptxError, f"^{tool} timed out after 120s$"):
                        v4_to_pptx._contact_sheet(scratch / "out.pptx", scratch)


@unittest.skipUnless(importlib.util.find_spec("PIL"), "pillow not installed")
class RasterTests(unittest.TestCase):
    """R9: a figure capture that repeats itself is a tiled fallback, not a drawing."""

    @staticmethod
    def png(draw) -> bytes:
        import io

        from PIL import Image
        image = Image.new("L", (200, 200), 255)
        draw(image)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    @staticmethod
    def tiled(image) -> None:
        """A tiled-image defect: one 100x100 motif pasted into all four quadrants."""
        from PIL import Image, ImageDraw
        motif = Image.new("L", (100, 100), 255)
        pen = ImageDraw.Draw(motif)
        pen.rectangle((8, 8, 92, 92), outline=0)
        pen.line((8, 92, 92, 8), fill=0, width=3)
        pen.text((14, 14), "AB", fill=0)
        for corner in ((0, 0), (100, 0), (0, 100), (100, 100)):
            image.paste(motif, corner)

    @staticmethod
    def grid(image) -> None:
        """The control: a real repeated grid, eight identical cells holding different bars."""
        from PIL import ImageDraw
        pen = ImageDraw.Draw(image)
        for index in range(8):
            left, top = (index % 4) * 50, (index // 4) * 100
            pen.rectangle((left + 2, top + 2, left + 48, top + 98), outline=0)
            pen.rectangle((left + 10, top + 90 - 10 * (index + 1), left + 40, top + 90), fill=0)

    def test_a_tiled_capture_is_rejected(self):
        with self.assertRaises(v4_to_pptx.V4PptxError) as caught:
            pptx_raster.check_raster("fig", self.png(self.tiled))
        self.assertIn("the raster repeats itself", str(caught.exception))

    def test_a_repeated_grid_of_distinct_cells_passes(self):
        # mrr s06 and msa s02 draw grids of look-alike cells; only their content tells them apart,
        # which is exactly what a half-to-half comparison must not mistake for a tiled capture.
        across, down = pptx_raster.raster_periodicity(self.png(self.grid))
        pptx_raster.check_raster("fig", self.png(self.grid))
        self.assertGreater(min(across, down), pptx_raster.R9_PERIODIC_FLOOR)

    def test_a_drawn_figure_passes(self):
        def drawing(image):
            for x in range(10, 90):
                for y in range(10, 90):
                    image.putpixel((x, y), 0)
        pptx_raster.check_raster("fig", self.png(drawing))

    def test_an_image_too_small_to_halve_is_not_called_a_tile(self):
        pptx_raster.check_raster("fig", ONE_PX_PNG)

    def test_contact_sheet_excludes_slide_named_figure(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            figure = scratch / pptx_raster.raster_name(scratch / "slide-1.svg")
            Image.new("RGB", (100, 100), "red").save(figure)

            def render(args, **kwargs):
                if args[0] == "soffice":
                    (scratch / "out.pdf").touch()
                else:
                    Image.new("RGBA", (10, 8)).save(args[-1] + "-1.png")

            with mock.patch("shutil.which", return_value="tool"), mock.patch("subprocess.run", side_effect=render):
                sheet = v4_to_pptx._contact_sheet(scratch / "out.pptx", scratch, gap=2)
            with Image.open(sheet) as image:
                self.assertEqual(image.size, (26, 12))
                self.assertEqual(image.getpixel((2, 2)), (255, 255, 255))

    def test_both_browser_launches_turn_the_gpu_off(self):
        # GPU rasterisation made the same SVG come out as two or three different PNGs between
        # runs, so the bundled Chromium and the installed-Chrome fallback both launch without it.
        import types

        from PIL import Image

        launches: list[dict] = []

        class Refused(Exception):
            pass

        class Page:
            def goto(self, uri): pass
            def close(self): pass
            def screenshot(self, path, omit_background):
                image = Image.new("RGBA", (20, 20))
                image.paste("black", (2, 2, 3, 10))
                image.save(path)

        class Chromium:
            def launch(self, **kwargs):
                launches.append(kwargs)
                if "channel" not in kwargs:
                    raise Refused("no bundled browser")
                return types.SimpleNamespace(new_page=lambda **_: Page(), close=lambda: None)

        class Runtime:
            def __enter__(self): return types.SimpleNamespace(chromium=Chromium())
            def __exit__(self, *exc): return False

        fake = types.ModuleType("playwright.sync_api")
        fake.Error, fake.sync_playwright = Refused, Runtime
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                sys.modules, {"playwright": types.ModuleType("playwright"),
                              "playwright.sync_api": fake}):
            paths = [Path(tmp) / folder / "fig.svg" for folder in ("a", "b")]
            for svg in paths:
                svg.parent.mkdir()
                svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"/>',
                               encoding="utf-8")
            images = v4_to_pptx._rasterise(paths, Path(tmp))
            self.assertNotEqual(images[paths[0]], images[paths[1]])
            self.assertIs(v4_to_pptx.V4PptxError, pptx_raster.V4PptxError)
        self.assertEqual([sorted(k) for k in launches], [["args"], ["args", "channel"]])
        for kwargs in launches:
            self.assertIn("--disable-gpu", kwargs["args"])

    def rels(self) -> dict:
        return {"ppt/slides/_rels/slide1.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId2" Type="{pptx_raster.IMAGE_REL_TYPE}" Target="../media/image1.png"/>'
            '</Relationships>').encode("utf-8")}

    def test_a_tiled_png_in_the_package_fails_the_relationship_scan(self):
        files = dict(self.rels(), **{"ppt/media/image1.png": self.png(self.tiled)})
        with self.assertRaises(v4_to_pptx.V4PptxError) as caught:
            v4_to_pptx.scan_package_rasters(files)
        self.assertIn("slide1.xml.rels -> image1.png", str(caught.exception))

    def test_the_relationship_scan_passes_a_drawn_package(self):
        v4_to_pptx.scan_package_rasters(dict(self.rels(), **{"ppt/media/image1.png": self.png(self.grid)}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
