"""Tests for the Stage-2 bridge: a verified v4/2 deck rendered as one native PPTX.

Runs offline: the SVG rasteriser is replaced by a fixed 1x1 PNG, so these tests check the OOXML
the bridge writes, not Chromium. They need the vault header template, and skip without it.
"""

import base64
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zipfile import ZipFile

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
from v4.manifest import LAYOUT_SLOTS, load_manifest, sha256_bytes  # noqa: E402

P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
A14 = "{http://schemas.microsoft.com/office/drawing/2010/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
SVG_NS = "{http://schemas.microsoft.com/office/drawing/2016/SVG/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS = {"p": P[1:-1], "a": A[1:-1], "mc": MC[1:-1]}

LAYOUTS = ("wide", "split", "split_60_40", "stack", "dense_table", "algo_grid")
MATH = {"kind": "math", "tex": r"c_k = \frac{\eta\,D_k}{(K - 1)\,u}", "caption": "with $u$ the envelope"}
BULLETS = ["The **repulsive bias** widens the ensemble at $\\eta = 0.5$.",
           "The mean RMSD rises with repulsion."]
ONE_PX_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
# A header with inline maths beside a very short column: the narrow column must not break a word,
# and the header runs must stay white on navy even though they carry their own run options.
MATH_TABLE = {"kind": "table",
              "columns": ["Experimental condition", "Unique $k = 5$", "N"],
              "rows": [["Uniform mismatch scoring", "42.10 %", "8"],
                       ["BLOSUM62 with profile weighting", {"value": "rmsd_mean"}, "12"]]}
# Each layout's canvas, so one deck exercises every slot count and all three canvas kinds.
CANVASES = {
    "wide": [{"kind": "svg", "path": "fig.svg"}],
    "split": [{"kind": "svg", "path": "fig.svg"}, MATH_TABLE],
    "split_60_40": [{"kind": "svg", "path": "fig.svg"}, TABLE],
    "stack": [MATH, {"kind": "svg", "path": "fig.svg"}],
    "dense_table": [TABLE],
    "algo_grid": [{"kind": "svg", "path": "fig.svg"}, {"kind": "svg", "path": "fig.svg"}],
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
            int(v) / v4_to_pptx.EMU_PT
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
        receipt = {
            "schema": deck.schema, "stage": "full", "deck_id": deck.deck_id,
            "manifest_sha256": deck.manifest_sha256,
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
        png = Path(out_dir) / f"{path.stem}.png"
        png.write_bytes(ONE_PX_PNG)
        return png

    # ─── header geometry ───

    def test_header_matches_the_stage_one_geometry_on_every_slide(self):
        for number, root in enumerate(self.slides, start=1):
            boxes = _shapes(root)
            for name, expected in v4_to_pptx.HEADER_BOXES.items():
                self.assertAlmostEqual(boxes[name][0], expected[0], places=2, msg=f"{name} s{number}")
                self.assertAlmostEqual(boxes[name][1], expected[1], places=2, msg=f"{name} s{number}")
                self.assertAlmostEqual(boxes[name][2], expected[2], places=2, msg=f"{name} s{number}")
                self.assertAlmostEqual(boxes[name][3], expected[3], places=2, msg=f"{name} s{number}")

    def test_separator_overlaps_the_title_band_so_no_seam_shows(self):
        sx, sy, _, sh = v4_to_pptx.HEADER_BOXES["section-separator"]
        _, ty, tw, _ = v4_to_pptx.HEADER_BOXES["title-band"]
        self.assertGreater(sy + sh, ty)
        self.assertLess(sx, tw)

    def test_section_name_box_is_widened_from_the_baseline_default(self):
        ext = self.slides[0].xpath(
            ".//p:sp[p:nvSpPr/p:cNvPr[@name='section-name']]/p:spPr/a:xfrm/a:ext", namespaces=NS)
        self.assertEqual(ext[0].get("cx"), str(v4_to_pptx._emu(480.0)))
        self.assertNotEqual(ext[0].get("cx"), "5600000")

    # ─── body layout ───

    def test_every_body_shape_stays_inside_the_safe_area(self):
        for number, root in enumerate(self.slides, start=1):
            for name, (x, y, w, h) in _shapes(root).items():
                if name in v4_to_pptx.HEADER_BOXES:
                    continue
                self.assertGreaterEqual(round(x, 2), v4_to_pptx.BODY_X, f"{name} s{number}")
                self.assertGreaterEqual(round(y, 2), v4_to_pptx.BODY_TOP, f"{name} s{number}")
                self.assertLessEqual(round(x + w, 2), v4_to_pptx.BODY_X + v4_to_pptx.BODY_W,
                                     f"{name} s{number}")
                self.assertLessEqual(round(y + h, 2), v4_to_pptx.BODY_BOTTOM, f"{name} s{number}")

    def test_canvas_and_prose_keep_their_gap_on_every_layout(self):
        for number, root in enumerate(self.slides, start=1):
            boxes = _shapes(root)
            prose = boxes["v4-prose"]
            tops = [box for name, box in boxes.items()
                    if name not in v4_to_pptx.HEADER_BOXES and name != "v4-prose"]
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
        self.assertIn("c", "".join(fallback[0].itertext()))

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
                widths = [int(col.get("w")) / v4_to_pptx.EMU_PT
                          for col in table.find(f"{A}tblGrid")]
                size = int(next(iter(table.iter(f"{A}rPr"))).get("sz")) / 100
                rows = table.findall(f"{A}tr")
                for index, width in enumerate(widths):
                    def longest(cells, i=index):
                        return max((len(word) for row in cells
                                    for word in "".join(row.findall(f"{A}tc")[i].itertext()).split()),
                                   default=1)
                    # The header is bold, so its words are measured wider than the body's.
                    needed = max(longest(rows[:1]) * v4_to_pptx.HEADER_CHAR_FACTOR,
                                 longest(rows[1:] or rows) * v4_to_pptx.CHAR_FACTOR) * size
                    self.assertGreaterEqual(round(width, 1),
                                            round(needed + v4_to_pptx.CELL_PAD_X, 1) - 0.1,
                                            f"{slide.id} column {index} breaks a word")

    def test_a_crowded_table_tightens_its_cell_padding_instead_of_spilling(self):
        """Six rows in a short panel: the padding gives way before the prose does."""
        root = etree.fromstring(self.files["ppt/slides/slide1.xml"])
        ctx = v4_to_pptx.BuildContext(deck=self.deck, xslt=Path(native_equations.DEFAULT_XSLT))
        panel = (v4_to_pptx.BODY_X, v4_to_pptx.BODY_TOP, v4_to_pptx.BODY_W, 150.0)
        item = {"kind": "table", "columns": ["Weight rule", "Reversals", "At floor"],
                "rows": [[f"Scaling rule {n}", f"{n}0", f"{n}"] for n in range(6)]}
        v4_to_pptx._table_panel(root, item, panel, ctx, False)
        frame = root.find(f".//{P}graphicFrame")
        height = int(frame.find(f"{P}xfrm/{A}ext").get("cy")) / v4_to_pptx.EMU_PT
        top = int(frame.find(f"{P}xfrm/{A}off").get("y")) / v4_to_pptx.EMU_PT
        self.assertLessEqual(round(top + height, 1), panel[1] + panel[3])
        for cell in frame.iter(f"{A}tcPr"):
            self.assertEqual(cell.get("marT"), str(v4_to_pptx.TIGHT_PAD_TB))
            self.assertEqual(cell.get("marB"), str(v4_to_pptx.TIGHT_PAD_TB))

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
        self.assertEqual(sizes, {str(v4_to_pptx.DISPLAY_MATH_SZ)})

    def test_the_title_drops_a_step_rather_than_wrapping_the_band(self):
        for root, slide in zip(self.slides, self.deck.slides):
            size = root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='title-band']]//a:rPr",
                              namespaces=NS)[0]
            expected = (v4_to_pptx.TITLE_SZ_LONG
                        if len(slide.title) > v4_to_pptx.TITLE_LONG_CHARS else v4_to_pptx.TITLE_SZ)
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

    def test_a_tampered_equation_refuses_the_build(self):
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        manifest["slides"][LAYOUTS.index("stack")]["canvas"][0]["tex"] = r"c_k = 0"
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
        self.assertEqual(record["route"], v4_to_pptx.ROUTE)
        self.assertEqual(record["native_equations"], v4_to_pptx.NATIVE_EQUATION_STATUS)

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


class GeometryTests(unittest.TestCase):
    """The canvas allocator alone: no template and no renderer needed."""

    def stack(self, aspects=None, height: float = 400.0) -> list:
        return v4_to_pptx._panels("stack", ["math", "svg"], 100.0, height, aspects)

    def test_a_stacked_figure_takes_only_the_height_its_aspect_needs(self):
        rows = self.stack([None, 4.0])
        self.assertAlmostEqual(rows[0][3], v4_to_pptx.MATH_ROW_H)
        self.assertAlmostEqual(rows[1][3], v4_to_pptx.BODY_W / 4.0)
        used = sum(box[3] for box in rows) + v4_to_pptx.STACK_GAP
        self.assertAlmostEqual(rows[0][1], 100.0 + (400.0 - used) / 2, places=6)

    def test_a_figure_with_no_aspect_still_absorbs_the_slack(self):
        rows = self.stack()
        self.assertAlmostEqual(rows[0][3], v4_to_pptx.MATH_ROW_H)
        self.assertAlmostEqual(rows[1][3], 400.0 - v4_to_pptx.MATH_ROW_H - v4_to_pptx.STACK_GAP)
        self.assertAlmostEqual(rows[0][1], 100.0)

    def test_a_stack_that_cannot_fit_falls_back_to_equal_rows(self):
        rows = self.stack([None, 8.0], height=120.0)
        self.assertAlmostEqual(rows[0][3], rows[1][3])
        self.assertAlmostEqual(rows[0][1], 100.0)

    def test_the_aspect_comes_from_the_figures_viewbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "fig.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" '
                                           b'viewBox="0 0 602 420"></svg>')
            item = {"kind": "svg", "path": "fig.svg"}
            self.assertAlmostEqual(v4_to_pptx._svg_aspect(item, base), 602 / 420)
            self.assertIsNone(v4_to_pptx._svg_aspect({"kind": "table"}, base))
            self.assertIsNone(v4_to_pptx._svg_aspect({"kind": "svg", "path": "gone.svg"}, base))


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
        """msa s01's own defect: one 100x100 motif pasted into all four quadrants."""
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
            v4_to_pptx.check_raster("fig", self.png(self.tiled))
        self.assertIn("the raster repeats itself", str(caught.exception))

    def test_a_repeated_grid_of_distinct_cells_passes(self):
        # mrr s06 and msa s02 draw grids of look-alike cells; only their content tells them apart,
        # which is exactly what a half-to-half comparison must not mistake for a tiled capture.
        across, down = v4_to_pptx._raster_periodicity(self.png(self.grid))
        v4_to_pptx.check_raster("fig", self.png(self.grid))
        self.assertGreater(min(across, down), v4_to_pptx.R9_PERIODIC_FLOOR)

    def test_a_drawn_figure_passes(self):
        def drawing(image):
            for x in range(10, 90):
                for y in range(10, 90):
                    image.putpixel((x, y), 0)
        v4_to_pptx.check_raster("fig", self.png(drawing))

    def test_an_image_too_small_to_halve_is_not_called_a_tile(self):
        v4_to_pptx.check_raster("fig", ONE_PX_PNG)

    def rels(self) -> dict:
        return {"ppt/slides/_rels/slide1.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId2" Type="{v4_to_pptx.IMAGE_REL_TYPE}" Target="../media/image1.png"/>'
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
