"""S6 positive, negative, exemption and read-only legacy deck checks."""

import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from v4.audit import audit_deck  # noqa: E402
from v4.model import Deck, Exemption, Slide, SvgItem, TableItem  # noqa: E402

FIG = {"kind": "svg", "path": "a.svg"}
TABLE = {"kind": "table", "columns": ["X", "Y"], "rows": [[{"value": "x"}, {"value": "y"}]]}
BOXES = '<svg><defs><marker id="m"><path/></marker></defs><rect/><line/><text>A result</text></svg>'

# Each secret is drawn nowhere; the siblings around them, one after a self-closing tag, are.
HIDDEN = """<svg><circle id="shown"/><g display="none"><rect id="secret1"/></g>
<g visibility="hidden"><rect id="secret2"/></g><g style="fill: red; display: none"><g><rect id="secret3"/></g></g>
<rect id="secret4" style="visibility: hidden !important"/><circle id="secret5" display="none"/>
<circle id="after"/></svg>"""


def report(*items, strict=True, bullets=("Read this.",), svg=BOXES, **fields):
    slide = {"id": "s1", "canvas": items, "bullets": bullets, **fields}
    return audit_deck({"deck_id": "test", "visual_contract": 1 if strict else None, "slides": [slide]},
                      svg_texts={"a.svg": svg})


def levels(result):
    return {f.metric: f.level for f in result.findings}


class AuditTests(unittest.TestCase):
    def test_word_boundaries(self):
        for sizes, expected in (((14, 14, 8), {}), ((14, 14, 9), {"prose_words": "WARN"}),
                                ((15,), {"max_bullet_words": "WARN"}), ((22,), {"max_bullet_words": "WARN"}),
                                ((23,), {"max_bullet_words": "FAIL"}), ((14,) * 4, {"prose_words": "FAIL"}),
                                ((14, 14, 14, 13), {"prose_words": "WARN"})):
            with self.subTest(sizes=sizes):
                result = report(FIG, bullets=["word " * n for n in sizes])
                self.assertEqual(levels(result), expected)
                metrics = result.metrics["slides"]["s1"]
                self.assertEqual(metrics["figure_words"], 2)
                self.assertEqual(metrics["total_words"], sum(sizes) + 2)
        for n in (108, 109):
            result = report(FIG, svg="<svg><text>" + "fig " * n + "</text></svg>")
            self.assertEqual(levels(result), {} if n == 108 else {"total_words": "WARN"})
        self.assertEqual(levels(report(FIG, strict=False, bullets=["x " * 56])),
                         {"prose_words": "WARN", "max_bullet_words": "WARN"})

    def test_refs_and_non_exempt_integrity(self):
        good = {"text": "See plot.", "ref": "plot"}
        plot = BOXES.replace("<rect/>", '<rect id="plot"/>')
        self.assertFalse(report(FIG, svg=plot, bullets=[good], role="result").findings)
        partial = report(FIG, svg=plot, bullets=[good, "Unlinked."], role="result")
        self.assertEqual(levels(partial), {"ref_coverage": "WARN"})
        self.assertEqual(partial.metrics["slides"]["s1"]["ref_coverage"], 0.5)
        for strict in (True, False):
            broken = report(FIG, bullets=[good], strict=strict, exempt=[{"rule": "broken_ref", "reason": "skip"}])
            self.assertEqual(levels(broken), {"broken_ref": "FAIL"})

    def test_anchors_are_the_same_for_a_manifest_and_a_loaded_deck(self):
        svg = '<svg><defs><path id="hidden"/></defs><rect id="plot"/><text>A</text></svg>'
        typed_items = (SvgItem("a.svg", svg.encode(), "sha", svg), TableItem(("X",), (("1",),), '<td id="cell">1</td>'))
        raw_items = (dict(FIG, id="item"), {"kind": "table", "id": "cell", "columns": ["X"], "rows": [["1"]]})
        for ref, found in (("panel-1", True), ("panel-2", True), ("plot", True), ("panel-0", False),
                           ("panel-3", False), ("hidden", False), ("item", False), ("cell", False)):
            slide = Slide("s1", "Title", "split", "1", "Results", (), ("Shown.",), "본문", (), items=typed_items,
                          bullet_refs=(ref,))
            typed = audit_deck(Deck("test", "Test", "sha", {}, {}, (slide,), "s1", visual_contract=1))
            raw = report(*raw_items, svg=svg, bullets=[{"text": "Shown.", "ref": ref}])
            with self.subTest(ref=ref):
                for result in (typed, raw):
                    self.assertEqual("broken_ref" in levels(result), not found)
                    self.assertEqual(result.metrics["slides"]["s1"]["ref_coverage"], float(found))

    def test_a_hidden_element_is_no_anchor(self):
        for ref, found in (("shown", True), ("after", True), *((f"secret{n}", False) for n in range(1, 6))):
            result = report(FIG, svg=HIDDEN, bullets=[{"text": "Shown.", "ref": ref}])
            with self.subTest(ref=ref):
                self.assertEqual(levels(result).get("broken_ref"), None if found else "FAIL")
                self.assertEqual(result.metrics["slides"]["s1"]["ref_coverage"], float(found))

    def test_hidden_marks_and_text_do_not_count(self):
        for style in ('display="none"', 'display=" NONE "', 'visibility="collapse"', 'style="DISPLAY:none!important"'):
            svg = BOXES.replace("</svg>", f"<circle {style}/><text {style}>three hidden words</text></svg>")
            with self.subTest(style=style):
                result = report(FIG, svg=svg, role="method")
                self.assertEqual(levels(result), {"boxes_only": "WARN"})
                self.assertEqual(result.metrics["slides"]["s1"]["figure_words"], 2)

    def test_stray_and_void_tags_do_not_shift_what_is_hidden(self):
        for before, found in (("</g></defs>", True), ("<g display='none'><rect></g>", True),
                              ("<br><img display='none'>", True), ("<g display='none'></circle>", False),
                              ("<g display='none'><g></g>", False), ("<g display><g style='display'>", True)):
            result = report(FIG, svg=f'<svg>{before}<circle id="dot"/></svg>', bullets=[{"text": "A.", "ref": "dot"}])
            with self.subTest(before=before):
                self.assertEqual("broken_ref" not in levels(result), found)

    def test_coverage_counts_bullets_not_spare_refs(self):
        result = report(FIG, bullets=["One.", "Two."], bullet_refs=["panel-1"] * 5, role="result")
        self.assertEqual(result.metrics["slides"]["s1"]["ref_coverage"], 1)
        result = report(FIG, bullets=["One.", "Two."], bullet_refs=[None, None, "panel-1"], role="result")
        self.assertEqual(result.metrics["slides"]["s1"]["ref_coverage"], 0)

    def test_figures_without_value_refs_leave_duplication_unmeasured(self):
        for strict in (True, False):
            for item in (FIG, {"kind": "image"}):
                result = report(TABLE, item, strict=strict)
                self.assertEqual(levels(result)["duplicate_unmeasured"], "WARN")
                self.assertIsNone(result.metrics["slides"]["s1"]["duplicate_ratio"])
        measured = {"kind": "chart", "series": [{"points": [{"key": "z", "label": "Z"}]}]}
        self.assertEqual(levels(report(TABLE, measured, FIG))["duplicate_unmeasured"], "WARN")
        plain = {"kind": "table", "columns": ["X"], "rows": [["1"]]}
        for items in ((TABLE,), (FIG,), (plain, FIG), (TABLE, measured), (TABLE, dict(FIG, value_refs=["z"]))):
            self.assertNotIn("duplicate_unmeasured", levels(report(*items)))
        for waiver in ({"table_reason": "Lookup"}, {"exempt": [{"rule": "duplicate_unmeasured", "reason": "Sketch"}]}):
            self.assertEqual(levels(report(TABLE, FIG, **waiver))["duplicate_unmeasured"], "exempt")

    def test_a_blank_reason_never_replaces_or_becomes_a_valid_one(self):
        long = ["x " * 40]
        for reasons, level in ((("Definition", " "), "exempt"), ((" ", "Definition"), "exempt"), ((" ", ""), "WARN")):
            result = report(FIG, bullets=long, strict=False,
                            exempt=[{"rule": "prose_words", "reason": reason} for reason in reasons])
            with self.subTest(reasons=reasons):
                self.assertEqual(levels(result)["prose_words"], level)

    def test_a_series_without_points_does_not_stop_the_audit(self):
        result = report({"kind": "chart", "title": "Two words", "series": [{"name": "S"}]})
        self.assertEqual(result.metrics["slides"]["s1"]["figure_words"], 3)

    def test_duplicate_key_union_and_exemptions(self):
        chart = {"kind": "chart", "series": [{"points": [{"key": "y", "label": "B"}]}]}
        for item in (chart, dict(FIG, value_refs=["x", "x"]), {"kind": "image", "value_refs": ["x"]}):
            self.assertEqual(levels(report(TABLE, item))["duplicate_ratio"], "FAIL")
            self.assertEqual(levels(report(TABLE, item, strict=False))["duplicate_ratio"], "WARN")
            result = report(TABLE, item, table_reason="Exact lookup")
            finding = next(f for f in result.findings if f.metric == "duplicate_ratio")
            self.assertEqual((finding.level, finding.value, finding.exempt_reason), ("exempt", 0.5, "Exact lookup"))
        self.assertNotIn("duplicate_ratio", levels(report(TABLE, dict(FIG, value_refs=["z"]))))
        combined = report(TABLE, chart, dict(FIG, value_refs=["x"]))
        self.assertEqual(combined.metrics["slides"]["s1"]["duplicate_ratio"], 1)
        self.assertEqual(levels(report(TABLE, chart, table_reason=" "))["duplicate_ratio"], "FAIL")
        result = report(TABLE, role="result", exempt=[{"rule": "result_visual", "reason": "Limits"}])
        self.assertEqual(levels(result), {"table_ratio": "WARN", "visual_count": "exempt", "ref_coverage": "WARN"})
        self.assertEqual(json.loads(json.dumps(result.to_dict()))["deck_id"], "test")

    def test_per_rule_exemption_does_not_waive_other_failures(self):
        result = report(FIG, bullets=["x " * 56], exempt=[{"rule": "prose_words", "reason": "Definition"}])
        self.assertEqual(levels(result), {"prose_words": "exempt", "max_bullet_words": "FAIL"})

    def test_roles_and_marker_paths(self):
        for role in ("method", "concept", "overview"):
            self.assertEqual(levels(report(FIG, role=role)), {"boxes_only": "WARN"})
            self.assertFalse(report(FIG, role=role, svg=BOXES.replace("<rect/>", "<circle/>")).findings)
            if role != "overview":
                self.assertEqual(levels(report({"kind": "math"}, role=role)), {"visual_count": "WARN"})
        self.assertEqual(levels(report(TABLE, role="result"))["visual_count"], "FAIL")
        self.assertEqual(levels(report(TABLE, role="result", strict=False))["visual_count"], "WARN")

    def test_typed_model(self):
        items = (SvgItem("a.svg", BOXES.encode(), "sha", BOXES, ("x",)),
                 TableItem(("X",), (({"value": "x"},),), "<table/>"))
        slide = Slide("s1", "Title", "split", "1", "Results", tuple(i.html for i in items),
                      ("Shown.",), "본문", ("x",), items=items, role="result", bullet_refs=("panel-1",),
                      exempt=(Exemption("duplicate_ratio", "Lookup"),))
        deck = Deck("test", "Test", "sha", {}, {}, (slide,), "s1", visual_contract=1)
        result = audit_deck(deck)
        self.assertEqual(levels(result), {"duplicate_ratio": "exempt", "table_ratio": "WARN"})
        self.assertEqual(result.metrics["slides"]["s1"]["figure_words"], 4)

    def test_table_ratio_counts_slides(self):
        for n in (7, 8):
            slides = [{"id": str(i), "canvas": [TABLE, TABLE] if i < n else [FIG]} for i in range(20)]
            result = audit_deck({"deck_id": "test", "slides": slides})
            self.assertEqual(result.metrics["table_ratio"], n / 20)
            self.assertEqual(levels(result), {} if n == 7 else {"table_ratio": "WARN"})

    def test_visual_ratio_excludes_frames_and_warns_below_sixty_percent(self):
        small = [{"id": "s1", "canvas": []}, {"id": "s2", "canvas": []}]
        res_small = audit_deck({"deck_id": "test", "slides": small})
        self.assertEqual(res_small.metrics["visual_ratio"], 0.0)
        self.assertNotIn("visual_ratio", levels(res_small))

        frames = [{"id": "c", "layout": "cover", "canvas": []},
                  {"id": "sec", "layout": "section", "canvas": []},
                  {"id": "end", "layout": "conclusion", "canvas": []}]
        for vis_count in (3, 2):
            content = [{"id": f"s{i}", "layout": "split", "canvas": [FIG] if i < vis_count else []}
                       for i in range(5)]
            result = audit_deck({"deck_id": "test", "slides": [*frames, *content]})
            self.assertAlmostEqual(result.metrics["visual_ratio"], vis_count / 5)
            vr_findings = [f for f in result.findings if f.rule == "visual_ratio"]
            if vis_count == 3:
                self.assertEqual(vr_findings, [])
            else:
                self.assertEqual(len(vr_findings), 1)
                self.assertEqual((vr_findings[0].slide, vr_findings[0].level), ("deck", "WARN"))

    def test_section_topic_flags_split_or_mixed_groups_and_allows_subtopic_prefixes(self):
        good_dicts = [
            {"id": "s1", "section": {"number": "1", "name": "Overview"}, "canvas": [FIG]},
            {"id": "s2", "section": {"number": "1", "name": "Overview: Claim Map"}, "canvas": [FIG]},
            {"id": "s3", "section": {"number": "2", "name": "Method: Input"}, "canvas": [FIG]},
            {"id": "s4", "section": {"number": "2", "name": "Method: Update"}, "canvas": [FIG]},
        ]
        self.assertNotIn("section_topic", levels(audit_deck({"deck_id": "test", "slides": good_dicts})))

        good_typed = tuple(
            Slide(s["id"], "Title", "split", s["section"]["number"], s["section"]["name"],
                  (), ("Shown.",), "본문", (), items=(SvgItem("a.svg", BOXES.encode(), "sha", BOXES),))
            for s in good_dicts
        )
        typed_res = audit_deck(Deck("test", "Test", "sha", {}, {}, good_typed, "s1", visual_contract=1))
        self.assertNotIn("section_topic", levels(typed_res))

        split_sec = [
            {"id": "s1", "section": {"number": "1", "name": "Overview"}, "canvas": [FIG]},
            {"id": "s2", "section": {"number": "2", "name": "Method"}, "canvas": [FIG]},
            {"id": "s3", "section": {"number": "1", "name": "Overview"}, "canvas": [FIG]},
        ]
        split_res = audit_deck({"deck_id": "test", "slides": split_sec})
        self.assertEqual(levels(split_res).get("section_topic"), "WARN")
        split_finding = next(f for f in split_res.findings if f.rule == "section_topic")
        self.assertIn("split across non-contiguous slides", split_finding.value[0])

        mixed_sec = [
            {"id": "s1", "section": {"number": "2", "name": "Method"}, "canvas": [FIG]},
            {"id": "s2", "section": {"number": "2", "name": "Results"}, "canvas": [FIG]},
        ]
        mixed_res = audit_deck({"deck_id": "test", "slides": mixed_sec})
        self.assertEqual(levels(mixed_res).get("section_topic"), "WARN")
        mixed_finding = next(f for f in mixed_res.findings if f.rule == "section_topic")
        self.assertIn("mixes topics", mixed_finding.value[0])

    def test_real_legacy_manifest(self):
        root = Path(os.environ.get("VAULT_ROOT", Path(__file__).resolve().parents[3]))
        path = root / "Paper/DynaHelix/deck/manifest.json"
        if not path.is_file():
            self.skipTest("DynaHelix source deck unavailable")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        svgs = {}
        for slide in manifest["slides"]:
            for item in slide["canvas"]:
                if item["kind"] == "svg":
                    source = (path.parent / item["path"]).resolve()
                    self.assertTrue(source.is_relative_to(path.parent.resolve()) and source.suffix == ".svg")
                    svgs[item["path"]] = source.read_text(encoding="utf-8")
        result = audit_deck(manifest, svg_texts=svgs)
        self.assertEqual(result.metrics["table_ratio"], 7 / 12)
        self.assertEqual(levels(result)["table_ratio"], "WARN")
        self.assertEqual(sum(f.metric == "prose_words" for f in result.findings), 12)
        self.assertGreater(result.metrics["slides"]["s01"]["figure_words"], 0)
        self.assertEqual(result.metrics["slides"]["s06"]["visual_count"], 0)
        self.assertIsNone(result.metrics["slides"]["s08"]["duplicate_ratio"])
        self.assertTrue(all(f.level == "WARN" for f in result.findings))
        unmeasured = {f.slide for f in result.findings if f.metric == "duplicate_unmeasured"}
        self.assertTrue({"s07", "s08", "s09", "s10"} <= unmeasured, unmeasured)
