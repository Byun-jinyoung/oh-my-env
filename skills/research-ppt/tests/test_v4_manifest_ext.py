"""Opt-in v4 features and the boundary between input snippets and generated PNGs."""

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from test_v4 import Fixture  # noqa: E402
from v4.chart import render_chart  # noqa: E402
from v4.manifest import ManifestError, active_content, load_manifest, sha256_bytes  # noqa: E402
from v4.model import SCHEMA, SCHEMA_KEY_BOLD, ChartItem, Exemption, ImageItem  # noqa: E402
from v4.theme import colors, load_tokens  # noqa: E402

KEY = "rmsd_mean"
IMAGE = {"kind": "image", "path": "plot.png", "recipe": "plot.json", "alt": 'A "plot" <&>'}
CHART = {"kind": "chart", "chart_type": "bar", "title": "Mean", "unit": "Å",
         "series": [{"name": "Run", "points": [{"label": "A", "key": KEY}]}]}
REF = {"text": "Read the plot.", "ref": "panel-1"}


class ManifestExtTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fx = Fixture(self.root)
        self.data = self.fx.manifest
        self.data["schema"] = SCHEMA_KEY_BOLD
        self.slide = self.data["slides"][0]

    def prepare_png(self):
        from test_v4_image import png, recipe

        self.raw = png()
        self.sha = sha256_bytes(self.raw)
        self.meta = recipe(png_sha256=self.sha, width_px=4, height_px=3)
        (self.root / "plot.png").write_bytes(self.raw)
        (self.root / "plot.json").write_text(json.dumps(self.meta))

    def load(self):
        return load_manifest(self.fx.write())

    def test_v3_contract_is_mandatory_and_strict(self):
        self.data["schema"] = "research-ppt-v4/3"
        self.slide.update(layout="focus", bullets=[dict(REF, text="Read **this** plot")])
        deck = self.load()
        self.assertTrue(deck.is_v3 and deck.key_bold)
        self.assertEqual(deck.visual_contract, 1)
        for bad in (True, False, 0, 2, 1.0, "1", None):
            self.data["visual_contract"] = bad
            with self.subTest(value=bad), self.assertRaisesRegex(ManifestError, "visual_contract"):
                self.load()
        self.data["visual_contract"] = 1
        self.assertEqual(self.load().visual_contract, 1)
        for obj in (self.slide, self.slide["canvas"][0]):
            obj["typo"] = True
            with self.assertRaisesRegex(ManifestError, "unknown"):
                self.load()
            del obj["typo"]

    def test_v3_standalone_fields_are_layout_specific(self):
        self.data["schema"] = "research-ppt-v4/3"
        del self.slide["canvas"], self.slide["bullets"]
        self.slide.update(layout="cover", subtitle=" Study ", meta="Lab")
        self.data["slides"] += [
            dict(id="part", title="Method", layout="section", canvas=[], bullets=[], lead="Why", notes_ko="절"),
            dict(id="end", title="Conclusion", layout="conclusion", supported=[" A ", "B"], limits=["C"],
                 next_decision="Repeat", notes_ko="결론")]
        cover, section, end = self.load().slides
        self.assertEqual((cover.subtitle, cover.meta, section.lead), ("Study", "Lab", "Why"))
        self.assertEqual((end.supported, end.limits, end.next_decision), (("A", "B"), ("C",), "Repeat"))
        for slide in (cover, section, end):
            self.assertEqual((slide.canvas, slide.items, slide.bullets), ((), (), ()))
        for changes in ({"subtitle": 3}, {"meta": " "}, {"lead": "Wrong"}, {"canvas": [CHART]},
                        {"canvas": None}, {"layout": "conclusion", "supported": "A"},
                        {"layout": "conclusion", "limits": [""]}, {"layout": "conclusion", "next_decision": []}):
            self.data["slides"][0] = dict(id="first", title="Title", layout="cover", notes_ko="표지") | changes
            with self.subTest(changes=changes), self.assertRaises(ManifestError):
                self.load()

    def test_legacy_layouts_do_not_accept_standalone_fields(self):
        for schema, contract in ((SCHEMA, None), (SCHEMA_KEY_BOLD, None), (SCHEMA_KEY_BOLD, 1),
                                 ("research-ppt-v4/3", 1)):
            self.data["schema"] = schema
            if contract:
                self.data["visual_contract"] = contract
            for field in ("subtitle", "meta", "lead", "supported", "limits", "next_decision"):
                self.data["slides"][0] = {**self.slide, field: ["A"] if field in ("supported", "limits") else "A"}
                with self.subTest(schema=schema, field=field), self.assertRaises(ManifestError):
                    self.load()
            if schema != "research-ppt-v4/3":
                for layout in ("cover", "section", "conclusion"):
                    self.data["slides"][0] = dict(self.slide, layout=layout, canvas=[])
                    with self.subTest(schema=schema, layout=layout), self.assertRaisesRegex(ManifestError, "layout"):
                        self.load()

    def test_legacy_schema_refuses_each_new_feature(self):
        self.data["schema"] = SCHEMA
        original = self.slide.copy()
        for changes in ({"role": "result"}, {"table_reason": "Lookup"}, {"exempt": []}, {"layout": "focus"},
                        {"canvas": [IMAGE]}, {"canvas": [CHART]}, {"bullets": [REF]},
                        {"canvas": [{"kind": "svg", "path": "fig.svg", "value_refs": [KEY]}]}):
            self.data["slides"][0] = {**original, **changes}
            with self.subTest(changes=changes), self.assertRaises(ManifestError):
                self.load()
        self.data["slides"][0] = original
        self.data["visual_contract"] = 1
        with self.assertRaises(ManifestError):
            self.load()

    def test_contract_is_opt_in_and_only_focus_relaxes_sentences(self):
        self.assertIsNone(self.load().visual_contract)
        for bad in (True, False, 0, 2, 1.0, "1", None):
            self.data["visual_contract"] = bad
            with self.subTest(value=bad), self.assertRaises(ManifestError):
                self.load()
        del self.data["visual_contract"]
        self.slide["layout"] = "focus"
        with self.assertRaises(ManifestError):
            self.load()
        self.data["visual_contract"] = 1
        self.slide.update(role="result", table_reason="Lookup", exempt=[{"rule": "diagram", "reason": "Proof"}],
                          bullets=["short phrase", dict(REF, text="Compare $x$")])
        deck = self.load()
        slide = deck.slides[0]
        self.assertEqual((deck.visual_contract, slide.role, slide.table_reason), (1, "result", "Lookup"))
        self.assertEqual(slide.exempt, (Exemption("diagram", "Proof"),))
        self.assertEqual(slide.bullets, ("short phrase", "Compare $x$"))
        self.assertEqual(slide.bullet_refs, (None, "panel-1"))
        self.assertEqual(slide.equations, (("s01-eq1", "x"),))
        self.slide["layout"] = "wide"
        with self.assertRaises(ManifestError):
            self.load()
        self.slide["layout"] = "focus"
        for bad in ("", "한글", "**bad", 3):
            self.slide["bullets"] = [bad]
            with self.subTest(bad=bad), self.assertRaises(ManifestError):
                self.load()

    def test_bad_refs_and_metadata(self):
        original = self.slide.copy()
        for changes in ({"role": "unknown"}, {"role": []}, {"table_reason": " "}, {"exempt": {}},
                        {"exempt": [{"rule": "diagram", "reason": ""}]}, {"exempt": [False]},
                        {"exempt": [{"rule": "diagram", "reason": "Proof"}] * 2},
                        {"bullets": [{"text": "Text."}]}, {"bullets": [{"ref": "panel-1"}]},
                        *({"bullets": [dict(REF, ref=r)]} for r in ("", None, 1, "panel-2", "missing"))):
            self.data["slides"][0] = {**original, **changes}
            with self.subTest(changes=changes), self.assertRaises(ManifestError):
                self.load()

    def test_exemption_must_name_a_rule_the_audit_can_waive(self):
        for rule in ("max_bullet_word", "Diagram", "visual_count", "broken_ref", "table_ratio",
                     "visual_ratio", "section_topic"):
            self.slide["exempt"] = [{"rule": rule, "reason": "Proof"}]
            with self.subTest(rule=rule), self.assertRaisesRegex(ManifestError, "boxes_only, diagram, .*total_words"):
                self.load()

    def test_every_rule_the_audit_can_waive_is_accepted(self):
        from v4 import audit

        table = {"kind": "table", "columns": ["A"], "rows": [[{"value": KEY}]]}
        figure = {"kind": "svg", "path": "fig.svg"}
        boxes = {"fig.svg": "<svg><rect/><text>A</text></svg>"}
        words = ["x " * 60, "x " * 60]
        slides = [{"role": "result", "canvas": [table], "bullets": words},
                  {"role": "method", "canvas": [table], "bullets": words},
                  {"role": "method", "canvas": [figure, table], "bullets": words},
                  {"canvas": [{**figure, "value_refs": [KEY]}, table], "bullets": words}]
        waived = set()
        for number, slide in enumerate(slides):
            for strict in (None, 1):
                self.slide["exempt"] = [{"rule": rule, "reason": "Proof"} for rule in audit.WAIVABLE_RULES]
                self.load()
                deck = {"deck_id": "d", "visual_contract": strict,
                        "slides": [{**slide, "id": f"s{number}", "exempt": self.slide["exempt"]}]}
                found = [f for f in audit.audit_deck(deck, svg_texts=boxes).findings if f.slide != "deck"]
                self.assertEqual({f.level for f in found}, {"exempt"})
                waived |= {f.rule for f in found}
        self.assertEqual(waived | set(audit.PLACED_RULES), set(audit.WAIVABLE_RULES))
        self.assertFalse(waived & set(audit.PLACED_RULES))  # measured by the builders, never by the audit

    def test_svg_cache_keeps_refs_local_and_does_not_leak_across_aliases(self):
        self.slide.update(layout="split", bullets=[REF], canvas=[
            {"kind": "svg", "path": "fig.svg", "value_refs": [KEY]}, {"kind": "svg", "path": "./fig.svg"}])
        slide = self.load().slides[0]
        self.assertEqual([s.value_refs for s in slide.items], [(KEY,), ()])
        self.assertEqual(slide.value_keys, (KEY,))
        for bad in (None, "str", ["missing"], [1]):
            self.slide["canvas"][0]["value_refs"] = bad
            with self.subTest(bad=bad), self.assertRaises(ManifestError):
                self.load()

    def test_svg_anchor_must_be_visible_and_local(self):
        (self.root / "fig.svg").write_text('<svg><defs><marker id="head"/></defs><circle id="dot"/></svg>')
        self.slide["bullets"] = [dict(REF, ref="dot")]
        self.assertEqual(self.load().slides[0].bullet_refs, ("dot",))
        self.slide["bullets"] = [dict(REF, ref="head")]
        with self.assertRaises(ManifestError):
            self.load()

    def test_a_hidden_svg_element_is_no_anchor(self):
        from test_v4_audit import HIDDEN

        self.slide["bullets"] = [dict(REF, ref="shown")]
        (self.root / "fig.svg").write_text(HIDDEN)
        with self.assertRaisesRegex(ManifestError, "active content"):  # a style attribute never gets this far
            self.load()
        plain = HIDDEN.replace('style="fill: red; display: none"', 'display="none"')
        plain = plain.replace('style="visibility: hidden !important"', 'visibility="hidden"')
        (self.root / "fig.svg").write_text(plain)
        for ref in ("shown", "after"):
            self.slide["bullets"] = [dict(REF, ref=ref)]
            with self.subTest(ref=ref):
                self.assertEqual(self.load().slides[0].bullet_refs, (ref,))
        for ref in (f"secret{n}" for n in range(1, 6)):
            self.slide["bullets"] = [dict(REF, ref=ref)]
            with self.subTest(ref=ref), self.assertRaisesRegex(ManifestError, "broken bullet ref"):
                self.load()

    def test_image_has_pinned_bytes_and_escaped_alt(self):
        self.prepare_png()
        self.slide["canvas"] = [dict(IMAGE, value_refs=[KEY])]
        deck = self.load()
        slide = deck.slides[0]
        image, = deck.images
        self.assertIsInstance(image, ImageItem)
        self.assertEqual((image.png_bytes, image.width, image.height, image.sha256), (self.raw, 4, 3, self.sha))
        self.assertEqual((image.license, image.scope), (self.meta["license"], self.meta["scope"]))
        self.assertEqual((image.value_refs, slide.value_keys), ((KEY,), (KEY,)))
        recipe_sha = sha256_bytes((self.root / "plot.json").read_bytes())
        self.assertEqual((image.recipe_path, image.recipe_sha256), ("plot.json", recipe_sha))
        self.assertEqual(deck.assets, {"plot.png": self.sha, "plot.json": recipe_sha})
        fragment, = slide.canvas
        self.assertIn('class="visual-image"', fragment)
        self.assertIn("A &quot;plot&quot; &lt;&amp;&gt;", fragment)
        self.assertIn(base64.b64encode(self.raw).decode(), fragment)
        self.assertFalse(active_content(fragment, allowed_data_hashes=frozenset(i.sha256 for i in deck.images)))
        self.assertTrue(active_content(fragment))
        self.slide["canvas"] = [{"kind": "html", "html": fragment}]
        with self.assertRaises(ManifestError):
            self.load()

    def test_changing_only_the_license_invalidates_the_recipe_pin(self):
        self.prepare_png()
        self.slide["canvas"] = [IMAGE]
        path = self.root / "plot.json"
        original = (json.dumps(self.meta) + "\r\n").encode()
        path.write_bytes(original)
        before = self.load()
        changed = original.replace(self.meta["license"].encode(), b"CC0")
        path.write_bytes(changed)
        after = self.load()
        self.assertEqual(before.manifest_sha256, after.manifest_sha256)
        self.assertEqual(before.assets["plot.png"], after.assets["plot.png"])
        self.assertNotEqual(before.assets["plot.json"], after.assets["plot.json"])
        self.assertEqual(after.assets["plot.json"], sha256_bytes(changed))

    def test_deep_recipe_fails_as_manifest_error(self):
        self.prepare_png()
        self.slide["canvas"] = [IMAGE]
        (self.root / "plot.json").write_text("[" * 5000 + "]" * 5000)
        with self.assertRaisesRegex(ManifestError, "recipe"):
            self.load()

    def test_unknown_slide_and_canvas_keys_are_strict_only(self):
        original = self.slide.copy()
        for typo in ({"rol": "method"}, {"table_reson": "Lookup"},
                     {"canvas": [{"kind": "svg", "path": "fig.svg", "value_ref": [KEY]}]},
                     {"canvas": [{"kind": "html", "html": "<p>Text</p>", "caption": "Other kind"}]}):
            with self.subTest(typo=typo):
                self.data["slides"][0] = {**original, **typo}
                self.data.pop("visual_contract", None)
                self.load()
                self.data["visual_contract"] = 1
                with self.assertRaisesRegex(ManifestError, "unknown"):
                    self.load()

    def test_image_inputs_fail_closed(self):
        self.prepare_png()
        (self.root / "alias").symlink_to(self.root.parent, target_is_directory=True)
        for changes in ({"alt": " "}, {"alt": 3}, {"path": "../plot.png"}, {"recipe": "../plot.json"},
                        {"path": "alias/plot.png"}, {"path": "plot\x00.png"},
                        {"path": "fig.svg"}, {"recipe": "fig.svg"}, {"value_refs": ["missing"]}):
            self.slide["canvas"] = [dict(IMAGE, **changes)]
            with self.subTest(changes=changes), self.assertRaises(ManifestError):
                self.load()
        self.slide["canvas"] = [IMAGE]
        path = self.root / "plot.json"
        for changes in ({"png_sha256": "0" * 64}, {"license": ""}, {"transforms": ["upscale"]}, {"width_px": 5}):
            path.write_text(json.dumps({**self.meta, **changes}))
            with self.subTest(changes=changes), self.assertRaises(ManifestError):
                self.load()
        path.write_text("{")
        with self.assertRaises(ManifestError):
            self.load()
        path.write_text(json.dumps(self.meta))
        (self.root / "plot.png").write_bytes(self.raw[:-1])
        with self.assertRaises(ManifestError):
            self.load()

    def test_only_v3_limits_chart_series_to_theme_colors(self):
        series = dict(CHART["series"][0])
        self.slide.update(canvas=[dict(CHART, series=[series])], layout="focus", bullets=[REF])
        self.data["visual_contract"] = 1
        for custom in ("#800080", "#005000"):
            series["color"] = custom
            self.data["schema"] = SCHEMA_KEY_BOLD
            self.assertIn(custom, self.load().slides[0].items[0].html)
            self.data["schema"] = "research-ppt-v4/3"
            with self.subTest(color=custom), self.assertRaisesRegex(ManifestError, "theme"):
                self.load()
        palette = colors(load_tokens())
        for key in ("blue", "teal_text", "warm_text", "navy", "sub"):
            series["color"] = palette[key]
            self.assertIn(palette[key], self.load().slides[0].items[0].html)

    def test_chart_matches_recomputation_and_missing_keys_fail(self):
        self.slide["canvas"] = [CHART]
        deck = self.load()
        slide = deck.slides[0]
        item, = slide.items
        self.assertIsInstance(item, ChartItem)
        self.assertEqual((item.svg_bytes, item.value_keys), render_chart(CHART, {KEY: deck.values[KEY].display}))
        self.assertEqual(slide.value_keys, (KEY,))
        self.assertIn(item.svg_bytes.decode(), item.html)
        self.assertIn('class="chart-wrap"', item.html)
        self.assertEqual(slide.canvas, (item.html,))
        for bad in (dict(CHART, chart_type="pie"),
                    dict(CHART, series=[{"name": "X", "points": [{"label": "X", "value": 3}]}]),
                    dict(CHART, series=[{"name": "X", "points": [{"label": "X", "key": "missing"}]}])):
            self.slide["canvas"] = [bad]
            with self.subTest(bad=bad), self.assertRaises(ManifestError):
                self.load()

    def test_only_exact_output_png_src_can_use_pin(self):
        self.prepare_png()
        encoded = base64.b64encode(self.raw).decode()
        url = "data:image/png;base64," + encoded
        allowed = frozenset({self.sha})
        valid = f'<img src="{url}">'
        self.assertFalse(active_content(valid, allowed_data_hashes=allowed))
        self.assertTrue(active_content(valid, allowed_data_hashes=frozenset({"0" * 64})))
        for bad in (valid.replace("png", "svg+xml"), valid.replace("png", "jpeg"),
                    valid.replace("src=", "srcset="), valid.replace("<img", "<image"),
                    valid.replace("src=", "href="), valid.replace("<img", '<img onload="x"'),
                    valid.replace("<img", '<img srcset="#bad"'), valid.replace(encoded, encoded + "!"),
                    valid.replace(encoded, encoded + "="), valid.replace(encoded, " " + encoded),
                    valid.replace(encoded, encoded[:-3]), valid.replace(encoded, "한글")):
            with self.subTest(bad=bad):
                self.assertTrue(active_content(bad, allowed_data_hashes=allowed))
        fake = b"<svg/>"
        disguised = valid.replace(encoded, base64.b64encode(fake).decode())
        self.assertTrue(active_content(disguised, allowed_data_hashes=frozenset({sha256_bytes(fake)})))
