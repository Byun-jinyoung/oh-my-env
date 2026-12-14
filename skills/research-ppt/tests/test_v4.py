"""Tests for the v4 HTML/SVG deck pipeline (stdlib only)."""

import hashlib
import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import build_v4  # noqa: E402
import copy  # noqa: E402
from v4 import verify  # noqa: E402
from v4.manifest import KEY_CSS, LAYOUT_SLOTS, ManifestError, load_manifest  # noqa: E402
from v4.mathml import ALLOWED_ATTRS, ALLOWED_TAGS, ATTR_VALUES, TexError, to_mathml  # noqa: E402
from v4.render import GEOMETRY_V2, render_deck  # noqa: E402

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200" class="condition-chart">'
       '<line x1="0" y1="190" x2="400" y2="190" class="grid"/>'
       '<text x="10" y="20" font-size="15">RMSD</text></svg>')
TABLE = {"kind": "table", "columns": ["Run", "RMSD"], "rows": [["Baseline", {"value": "rmsd_mean"}]]}
# Each layout's panel, measured at 1280 px in print-all. A figure authored for a different box is the
# R7 defect itself, so a slide that must PASS carries a figure drawn at the size of its own slot.
PANEL_VIEWBOX = {"split": (592, 420), "split_60_40": (710, 420), "algo_grid": (592, 296),
                 "stack": (1216, 190), "wide": (1216, 420)}


def panel_svg(width: int, height: int) -> str:
    """A figure whose ink reaches every edge of its viewBox, with a label above the 12.5 px floor."""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" class="condition-chart">'
            f'<line x1="0" y1="{height}" x2="{width}" y2="0" class="grid"/>'
            '<text x="10" y="24" font-size="15">RMSD</text></svg>')


def author_for_panels(fixture, deck_dir: Path) -> None:
    """Point every figure of every slide at one drawn for the panel that slide puts it in."""
    for slide in fixture.manifest["slides"]:
        figures = [item for item in slide["canvas"] if item.get("kind") == "svg"]
        if not figures:
            continue
        name = f"fig-{slide['layout']}.svg"
        (deck_dir / name).write_text(panel_svg(*PANEL_VIEWBOX[slide["layout"]]))
        for item in figures:
            item["path"] = name


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Fixture:
    """A deck directory with one JSON source, one SVG figure and a manifest."""

    def __init__(self, root: Path, layouts=("wide",), **slide_overrides):
        self.root = root
        (root / "data").mkdir(exist_ok=True)
        (root / "data/metrics.json").write_text(json.dumps({"runs": [{"rmsd": 1.23456}, {"rmsd": 2.5}]}))
        (root / "fig.svg").write_text(SVG)
        self.manifest = {
            "schema": "research-ppt-v4/1",
            "deck_id": "demo",
            "title": "Demo deck",
            "sources": {"S1": {"path": "data/metrics.json", "sha256": sha(root / "data/metrics.json")}},
            "values": {"rmsd_mean": {"source": "S1", "pointer": "/runs/0/rmsd", "format": ".2f", "unit": "Å"}},
            "slides": [self.slide(i, layout) for i, layout in enumerate(layouts)],
        }
        for key, value in slide_overrides.items():
            self.manifest["slides"][0][key] = value
        self.write()

    @staticmethod
    def slide(index: int, layout: str) -> dict:
        n = LAYOUT_SLOTS[layout]
        canvas = [TABLE] if layout == "dense_table" else [{"kind": "svg", "path": "fig.svg"}] * n
        return {
            "id": f"s{index + 1:02d}",
            "title": "Replica repulsion widens the sampled ensemble.",
            "layout": layout,
            "section": {"number": "1", "name": "Method"},
            "canvas": canvas,
            "bullets": ["This slide shows why the ensemble widens.", "The mean RMSD rises with repulsion."],
            "notes_ko": "반발 세기에 따라 앙상블 폭이 넓어진다는 점을 설명한다.",
        }

    def write(self) -> Path:
        path = self.root / "manifest.json"
        path.write_text(json.dumps(self.manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return path


class V4Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.deck_dir = self.root / "deck"
        self.deck_dir.mkdir()
        self.out = self.root / "out"

    def tearDown(self):
        self._tmp.cleanup()

    def fixture(self, layouts=("wide",), **overrides) -> Fixture:
        return Fixture(self.deck_dir, layouts, **overrides)

    def cli(self, *args: str) -> int:
        return build_v4.main([*args])


class LayoutTests(V4Case):
    def test_all_six_layouts_render_and_pass_every_rule(self):
        layouts = ("wide", "split", "split_60_40", "stack", "dense_table", "algo_grid")
        self.assertEqual(set(LAYOUT_SLOTS), set(layouts))
        fx = self.fixture(layouts)
        deck = load_manifest(fx.write())
        html = render_deck(deck, deck.slides)
        for layout in layouts:
            self.assertIn(f'data-layout="{layout}"', html)
        self.assertEqual(verify.lint(html), [])
        self.assertEqual(html.count('<section class="slide'), 6)

    def test_slot_count_mismatch_is_rejected(self):
        fx = self.fixture(("split",))
        fx.manifest["slides"][0]["canvas"] = fx.manifest["slides"][0]["canvas"][:1]
        with self.assertRaises(ManifestError):
            load_manifest(fx.write())

    def test_unknown_layout_is_rejected(self):
        fx = self.fixture()
        fx.manifest["slides"][0]["layout"] = "cards"
        with self.assertRaises(ManifestError):
            load_manifest(fx.write())


class ManifestBoundaryTests(V4Case):
    def test_bullets_must_be_english_sentences_and_notes_korean(self):
        for bad in ({"bullets": ["no period here"]}, {"bullets": ["한국어 문장입니다."]},
                    {"bullets": ["One.", "Two.", "Three.", "Four.", "Five."]},
                    {"notes_ko": "English only notes."}):
            with self.subTest(bad=bad), self.assertRaises(ManifestError):
                load_manifest(self.fixture_reset(**bad).write())

    def test_source_path_must_stay_inside_the_manifest_folder(self):
        fx = self.fixture()
        fx.manifest["sources"]["S1"]["path"] = "../outside.json"
        with self.assertRaises(ManifestError):
            load_manifest(fx.write())

    def test_snippets_with_script_style_or_network_urls_are_rejected(self):
        for snippet in ('<script>alert(1)</script>', '<p style="color:red">x</p>',
                        '<img src="https://example.org/a.png">', '<p onclick="x()">x</p>',
                        '<svg/onload=alert(1)></svg>', '<a href="&#106;avascript:x()">y</a>',
                        '<svg><a xlink:href=" JaVa&#9;ScRiPt:1">y</a></svg>',
                        '<svg><image href="data:image/png;base64,AA"/></svg>',
                        '<svg><use href="&#104;ttps://example.org/a.svg#i"/></svg>',
                        '<svg><rect fill="url(https://example.org/a)"/></svg>'):
            with self.subTest(snippet=snippet), self.assertRaises(ManifestError):
                load_manifest(self.fixture_reset(canvas=[{"kind": "html", "html": snippet}]).write())

    def test_local_svg_references_are_allowed(self):
        snippet = ('<svg xmlns="http://www.w3.org/2000/svg"><defs><linearGradient id="g"/></defs>'
                   '<rect fill="url(#g)" width="4" height="4"/><use href="#g"/></svg>')
        load_manifest(self.fixture(canvas=[{"kind": "html", "html": snippet}]).write())

    def test_malformed_shapes_exit_2_without_traceback(self):
        def bad_sources(m): m["sources"] = [1]
        def bad_values(m): m["values"] = [1]
        def bad_canvas(m): m["slides"][0].update(layout="dense_table", canvas=["x"])
        def bad_section(m): m["slides"][0]["section"] = "Method"
        for mutate in (bad_sources, bad_values, bad_canvas, bad_section):
            with self.subTest(mutate.__name__):
                fx = self.fixture_reset()
                mutate(fx.manifest)
                self.assertEqual(build_v4.main(["--manifest", str(fx.write()), "--out-dir",
                                                str(self.root / "o"), "--stage", "a2"]), 2)

    def test_every_wrong_json_type_is_a_manifest_error(self):
        base = copy.deepcopy(self.fixture(("wide", "dense_table")).manifest)

        def paths(node, prefix=()):
            children = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
            for key, child in children:
                yield prefix + (key,)
                yield from paths(child, prefix + (key,))

        manifest_path = self.deck_dir / "manifest.json"
        for path in paths(base):
            for bad in ([], {}, [1], 1, None, "x", True):
                data = copy.deepcopy(base)
                node = data
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = bad
                manifest_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                try:
                    load_manifest(manifest_path)
                except ManifestError:
                    pass
                except Exception as e:  # noqa: BLE001 - any other exception is the bug under test
                    self.fail(f"{path} = {bad!r}: {e.__class__.__name__}: {e}")

    def fixture_reset(self, **overrides) -> Fixture:
        for child in sorted(self.deck_dir.rglob("*"), reverse=True):
            child.rmdir() if child.is_dir() else child.unlink()
        return self.fixture(**overrides)


class LintRuleTests(V4Case):
    def deck_html(self, **overrides) -> str:
        deck = load_manifest(self.fixture(**overrides).write())
        return render_deck(deck, deck.slides)

    def rules(self, html: str) -> set[str]:
        return {v.rule for v in verify.lint(html)}

    def test_clean_deck_passes_all_six_rules(self):
        self.assertEqual(verify.lint(self.deck_html()), [])

    def test_r_font_rejects_other_font_families(self):
        html = self.deck_html().replace('font-size="15"', 'font-size="15" font-family="Arial"')
        self.assertIn("R-font", self.rules(html))

    def test_r_header_rejects_missing_title_and_too_many_bullets(self):
        html = self.deck_html()
        self.assertIn("R-header", self.rules(re.sub(r'(<h1 class="slide-title">)[^<]*', r"\1", html, count=1)))
        extra = "<li>One more sentence.</li>" * 3
        self.assertIn("R-header", self.rules(html.replace("</ul></section>", extra + "</ul></section>", 1)))

    def test_r_size_rejects_small_text(self):
        self.assertIn("R-size", self.rules(self.deck_html().replace('font-size="15"', 'font-size="10"')))
        self.assertIn("R-size", self.rules(self.deck_html().replace("--font-size-body: 17.33px", "--font-size-body: 16px")))

    def test_r_bold_rejects_bold_prose(self):
        html = self.deck_html().replace("This slide shows", "<strong>This</strong> slide shows")
        self.assertIn("R-bold", self.rules(html))

    def test_r_box_rejects_cards_and_tinted_boxes(self):
        html = self.deck_html().replace('<div class="visual-panel"', '<div class="visual-panel callout"', 1)
        self.assertIn("R-box", self.rules(html))
        html = self.deck_html().replace('class="grid"/>', 'class="grid"/><rect x="0" y="0" width="300" height="150" '
                                        'fill="#dbeafe" stroke="#2563eb"/>')
        self.assertIn("R-box", self.rules(html))

    def test_r_face_rejects_paths_hashes_and_ids_in_visible_text(self):
        for leak in ("see data/metrics.json", "commit 4c0748ba68", "ticket CR-1545", "var fk_lambda"):
            with self.subTest(leak=leak):
                html = self.deck_html().replace("The mean RMSD rises", f"The mean RMSD ({leak}) rises")
                self.assertIn("R-face", self.rules(html))

    def test_r_face_ignores_speaker_notes_and_provenance(self):
        html = self.deck_html()
        self.assertIn("data/metrics.json", html)  # provenance island
        self.assertNotIn("R-face", self.rules(html))

    def test_csp_allows_only_the_runtime_script(self):
        html = self.deck_html()
        csp = re.search(r'Content-Security-Policy" content="([^"]+)"', html).group(1)
        runtime = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
        digest = __import__("base64").b64encode(hashlib.sha256(runtime.encode()).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}'", csp)
        self.assertNotIn("script-src 'unsafe-inline'", csp)

    def test_inert_gate_rejects_active_content_in_output(self):
        deck = load_manifest(self.fixture().write())
        clean = render_deck(deck, deck.slides)
        self.assertEqual(verify.check_all(clean, deck, deck.slides)[0]["inert"], "PASS")
        for payload in ('<p onclick="x()">x</p>', '<a href="&#106;avascript:x()">y</a>'):
            with self.subTest(payload=payload):
                html = clean.replace('<div class="visual-panel">', f'<div class="visual-panel">{payload}', 1)
                self.assertEqual(verify.check_all(html, deck, deck.slides)[0]["inert"], "FAIL")

    def test_rendered_deck_has_no_network_urls(self):
        html = self.deck_html()
        self.assertEqual(verify.network_urls(html), [])
        self.assertTrue(verify.network_urls(html.replace("</body>", '<img src="https://x.org/a.png"></body>')))


class ParityTests(V4Case):
    def test_value_is_recomputed_and_matches_the_dom_hook(self):
        fx = self.fixture(canvas=[{"kind": "html", "html": '<p>Mean <span data-value="rmsd_mean"></span></p>'}])
        deck = load_manifest(fx.write())
        html = render_deck(deck, deck.slides)
        self.assertIn('data-value="rmsd_mean">1.23 Å</span>', html)
        self.assertEqual(verify.parity(html, deck, deck.slides), [])

    def test_tampered_dom_value_is_rejected(self):
        fx = self.fixture(canvas=[TABLE], layout="dense_table")
        deck = load_manifest(fx.write())
        html = render_deck(deck, deck.slides).replace("1.23 Å", "0.99 Å")
        self.assertTrue(verify.parity(html, deck, deck.slides))

    def test_value_dropped_from_both_island_and_dom_is_rejected(self):
        fx = self.fixture(canvas=[{"kind": "html", "html": '<p>Mean <span data-value="rmsd_mean"></span></p>'}])
        deck = load_manifest(fx.write())
        html = render_deck(deck, deck.slides).replace('<span data-value="rmsd_mean">1.23 Å</span>', "")
        html = re.sub(r'(id="deck-computed-values">)[^<]*', r"\1{}", html)
        self.assertTrue(verify.parity(html, deck, deck.slides))

    def test_omitted_slide_is_rejected(self):
        fx = self.fixture(("wide", "dense_table"))
        deck = load_manifest(fx.write())
        html = render_deck(deck, deck.slides[:1])  # the table slide that owns the value is missing
        self.assertTrue(verify.parity(html, deck, deck.slides))
        self.assertEqual(verify.parity(html, deck, deck.slides[:1]), [])

    def test_tampered_source_bytes_are_rejected_at_load(self):
        fx = self.fixture()
        (self.deck_dir / "data/metrics.json").write_text(json.dumps({"runs": [{"rmsd": 9.0}]}))
        with self.assertRaises(ManifestError):
            load_manifest(fx.write())

    def test_unknown_value_hook_is_rejected(self):
        fx = self.fixture(canvas=[{"kind": "html", "html": '<p><span data-value="missing"></span></p>'}])
        with self.assertRaises(ManifestError):
            load_manifest(fx.write())


class StageTests(V4Case):
    def a2(self) -> tuple[Path, dict]:
        manifest = self.fixture(("wide", "split")).write()
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2"), 0)
        return manifest, json.loads((self.out / "receipt.json").read_text())

    def approve(self, receipt: dict, **changes) -> Path:
        approval = {**receipt, "approved": True, **changes}
        path = self.root / "approval.json"
        path.write_text(json.dumps(approval))
        return path

    def test_a2_renders_only_the_prototype_slide_with_a_receipt(self):
        _, receipt = self.a2()
        html = (self.out / "deck.html").read_text()
        self.assertEqual(html.count('<section class="slide'), 1)
        self.assertEqual(receipt["stage"], "a2")
        self.assertEqual(receipt["prototype_slide"], "s01")
        self.assertEqual(receipt["output_sha256"], sha(self.out / "deck.html"))
        self.assertTrue(all(v == "PASS" for v in receipt["checks"].values()))

    def test_full_requires_an_approval(self):
        manifest, _ = self.a2()
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "full"), 2)

    def test_full_with_matching_approval_renders_every_slide(self):
        manifest, receipt = self.a2()
        approval = self.approve(receipt)
        out = self.root / "full"
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(out), "--stage", "full",
                                  "--approval", str(approval)), 0)
        self.assertEqual((out / "deck.html").read_text().count('<section class="slide'), 2)
        self.assertEqual(json.loads((out / "receipt.json").read_text())["approval_sha256"], sha(approval))

    def test_stale_or_tampered_approval_is_rejected(self):
        manifest, receipt = self.a2()
        cases = {"not approved": self.approve(receipt, approved=False),
                 "prototype changed": self.approve(receipt, output_sha256="0" * 64),
                 "wrong stage": self.approve(receipt, stage="full")}
        for label, approval in cases.items():
            with self.subTest(label):
                self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.root / "f"),
                                          "--stage", "full", "--approval", str(approval)), 2)
        approval = self.approve(receipt)
        data = json.loads(manifest.read_text())
        data["slides"][1]["bullets"][0] = "This edited sentence makes the approval stale."
        manifest.write_text(json.dumps(data, ensure_ascii=False))
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.root / "f"),
                                  "--stage", "full", "--approval", str(approval)), 2)

    def test_a2_rejects_an_approval_argument(self):
        manifest, receipt = self.a2()
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.root / "x"), "--stage", "a2",
                                  "--approval", str(self.approve(receipt))), 2)

    def test_rejected_rebuild_preserves_the_previous_outputs(self):
        manifest, _ = self.a2()
        before = {n: sha(self.out / n) for n in ("deck.html", "receipt.json")}
        data = json.loads(manifest.read_text())
        data["slides"][0]["bullets"][0] = "This rebuild changes the prototype bytes."
        manifest.write_text(json.dumps(data, ensure_ascii=False))
        with mock.patch.object(build_v4, "_browser_check", side_effect=build_v4.Rejected("simulated")) as check:
            self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2",
                                      "--browser-check"), 2)
        self.assertEqual(check.call_args.args[0].suffix, ".html")  # browsers render file:// pages by suffix
        self.assertEqual({n: sha(self.out / n) for n in before}, before)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["deck.html", "receipt.json"])

    def publish_failing(self, manifest: Path, fail_restore: bool) -> int:
        real_replace = build_v4.os.replace

        def flaky(src, dst):
            src, dst = Path(src), Path(dst)
            if dst == self.out / "receipt.json" and src.parent.name.startswith(".stage-"):
                raise OSError("simulated publish failure")
            if fail_restore and src.parent.name == "previous":
                raise OSError("simulated restore failure")
            return real_replace(src, dst)

        data = json.loads(manifest.read_text())
        data["slides"][0]["bullets"][0] = "This rebuild changes the prototype bytes."
        manifest.write_text(json.dumps(data, ensure_ascii=False))
        with mock.patch.object(build_v4.os, "replace", side_effect=flaky):
            return self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2")

    def test_publish_failure_restores_the_previous_pair(self):
        manifest, _ = self.a2()
        before = {n: sha(self.out / n) for n in build_v4.OUTPUTS}
        self.assertEqual(self.publish_failing(manifest, fail_restore=False), 2)
        self.assertEqual({n: sha(self.out / n) for n in before}, before)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["deck.html", "receipt.json"])

    def test_failure_at_any_publish_step_keeps_the_previous_pair(self):
        manifest, _ = self.a2()
        before = {n: sha(self.out / n) for n in build_v4.OUTPUTS}
        data = json.loads(manifest.read_text())
        real_replace = build_v4.os.replace
        for step in range(1, 5):  # backup deck, backup receipt, install deck, install receipt
            with self.subTest(step=step):
                data["slides"][0]["bullets"][0] = f"This rebuild changes the prototype bytes at step {step}."
                manifest.write_text(json.dumps(data, ensure_ascii=False))
                calls = []

                def flaky(src, dst):
                    calls.append(dst)
                    if len(calls) == step:
                        raise OSError("simulated")
                    return real_replace(src, dst)

                with mock.patch.object(build_v4.os, "replace", side_effect=flaky):
                    rc = self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2")
                self.assertEqual(rc, 2)
                self.assertEqual({n: sha(self.out / n) for n in before}, before)
                self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["deck.html", "receipt.json"])

    def test_failed_restore_keeps_the_previous_pair_on_disk(self):
        manifest, _ = self.a2()
        before = {sha(self.out / n) for n in build_v4.OUTPUTS}
        self.assertEqual(self.publish_failing(manifest, fail_restore=True), 2)
        kept = {sha(p) for p in self.out.glob(".stage-*/previous/*")}
        self.assertEqual(kept, before)

    def test_lint_failure_exits_2_without_output(self):
        manifest = self.fixture(bullets=["This mentions data/metrics.json in prose."]).write()
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2"), 2)
        self.assertFalse((self.out / "deck.html").exists())

    def test_two_runs_are_byte_identical(self):
        manifest = self.fixture(("wide", "dense_table")).write()
        hashes = []
        for name in ("r1", "r2"):
            out = self.root / name
            self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(out), "--stage", "a2"), 0)
            hashes.append((sha(out / "deck.html"), sha(out / "receipt.json")))
        self.assertEqual(hashes[0], hashes[1])



class KeyBoldTests(V4Case):
    """research-ppt-v4/2: bounded **key phrase** bold in bullets; /1 stays bold-free."""

    TWO_SPANS = "The **mean RMSD** rises as **repulsion grows** across all six replicas."

    def v2(self, bullets) -> Fixture:
        fx = self.fixture(bullets=bullets)
        fx.manifest["schema"] = "research-ppt-v4/2"
        fx.write()
        return fx

    def v2_html(self, bullets=None):
        deck = load_manifest(self.v2(bullets or [self.TWO_SPANS, "A **wider ensemble** follows from it here."]).write())
        return deck, render_deck(deck, deck.slides)

    def test_v1_keeps_markers_literal_and_strict(self):
        deck = load_manifest(self.fixture(bullets=["The **key** term stays literal here."]).write())
        html = render_deck(deck, deck.slides)
        self.assertIn("<li>The **key** term stays literal here.</li>", html)
        self.assertNotIn("<strong", html)
        self.assertNotIn(KEY_CSS, html)
        self.assertEqual(verify.lint(html), [])
        self.assertEqual(deck.schema, "research-ppt-v4/1")

    def test_v2_bounded_spans_pass_every_gate(self):
        deck, html = self.v2_html()
        self.assertEqual(html.count('<strong class="key">'), 3)
        self.assertEqual(html.count(KEY_CSS), 1)
        self.assertIn('<strong class="key">mean RMSD</strong>', html)
        checks, problems = verify.check_all(html, deck, deck.slides)
        self.assertEqual(problems, [])
        self.assertTrue(all(v == "PASS" for v in checks.values()), checks)
        # The strict /1 contract refuses both halves: the key span itself and its bold CSS rule.
        no_css = html.replace(KEY_CSS, "")
        no_span = html.replace('<strong class="key">', "<span>").replace("</strong>", "</span>")
        for doc in (no_css, no_span):
            self.assertEqual([v.rule for v in verify.lint(doc)], ["R-bold"] * (3 if doc is no_css else 1))
            self.assertEqual(verify.lint(doc, key_bold=True), [])
        # 4 spans on a slide, a 6-word span, and markers next to punctuation are inside the caps
        load_manifest(self.v2([self.TWO_SPANS, "Then (**the wider ensemble of sampled states**) persists for every seed we ran today.",
                               "A **second** check and a third check agree on this point."]).write())

    def test_v2_escapes_span_text(self):
        _, html = self.v2_html(["The **<i>tag</i>** text stays inert in this bullet."])
        self.assertIn('<strong class="key">&lt;i&gt;tag&lt;/i&gt;</strong>', html)

    def test_v2_manifest_rejects_malformed_or_excess_bold(self):
        for bad in (
            ["The **mean RMSD rises with repulsion."],                       # unpaired
            ["The **mean **RMSD** rises** with repulsion today."],           # nested
            ["The **** mean RMSD rises with repulsion."],                     # empty
            ["The ** mean** RMSD rises with repulsion."],                     # padded
            ["The mean**RMSD** rises with repulsion here."],                  # in a word
            ["Across many seeds and every condition we ran this month, the **one two three four five six seven** "
             "words stayed stable."],                                         # 7 words
            ["**Mean RMSD** rises here."],                                    # half the words
            ["**The whole sentence is bold.**"],                              # whole sentence
            ["A **b** c **d** e **f** g h i j k l m n."],                     # 3 spans in a bullet
            [self.TWO_SPANS, self.TWO_SPANS, "A **wider ensemble** follows from it here."],  # 5 per slide
            ["**lower** case start after stripping markers."],               # not a sentence
        ):
            with self.subTest(bad=bad), self.assertRaises(ManifestError):
                load_manifest(self.v2(bad).write())

    def test_v2_verify_rejects_bold_outside_bounded_bullet_spans(self):
        deck, html = self.v2_html()
        key = '<strong class="key">'
        tampered = {
            "title": re.sub(r'(<h1 class="slide-title">)', r"\1" + key + "Bold</strong> ", html, count=1),
            "canvas": html.replace('<div class="visual-panel">', '<div class="visual-panel">' + key + "x</strong>", 1),
            "notes": html.replace('<aside class="speaker-notes">', '<aside class="speaker-notes">' + key + "x</strong>", 1),
            "b": html.replace(key + "mean RMSD", "<b>mean RMSD", 1),
            "extra class": html.replace(key + "mean RMSD", '<strong class="key x">mean RMSD', 1),
            "bare strong": html.replace(key + "mean RMSD", "<strong>mean RMSD", 1),
            "inline weight": html.replace("<li>A ", '<li><span style="font-weight:600">A</span> ', 1),
            "nested": html.replace(key + "mean RMSD", key + "<strong>mean</strong> RMSD", 1),
            "extra css": html.replace(KEY_CSS, KEY_CSS + ".slide-title{font-weight:700}", 1),
            "second css copy": html.replace(KEY_CSS, KEY_CSS + KEY_CSS, 1),
            "7-word span": html.replace("</ul></section>", "<li>Across many independent seeds and every condition we ran "
                                        "this month, the " + key + "one two three four five six seven</strong> words "
                                        "stayed stable.</li></ul></section>", 1),
            "half bold": html.replace("follows from it here.", "</li>", 1).replace("</li></li>", "</li>", 1),
            "5 per slide": html.replace("</ul></section>", "<li>A " + key + "b</strong> c " + key + "d</strong> e f g h.</li>"
                                        "</ul></section>", 1),
        }
        for name, doc in tampered.items():
            with self.subTest(name=name):
                self.assertNotEqual(doc, html)
                self.assertIn("R-bold", {v.rule for v in verify.lint(doc, key_bold=True)})
        detail = [v.detail for v in verify.lint(tampered["7-word span"], key_bold=True) if v.rule == "R-bold"]
        self.assertEqual(detail, ["key span of 7 words (need 1-6): 'Across many independent seeds and every '"])

    def test_v2_review_bypasses_stay_closed(self):
        """Regressions for the three bypasses found in review (nested tag, split token, CSS piggyback)."""
        deck, html = self.v2_html()
        key = '<strong class="key">'
        li = '<li>A ' + key + "wider ensemble</strong> follows from it here.</li>"
        self.assertIn(li, html)
        cases = {
            "tag inside a key span": html.replace(li, "<li>" + key + "The <span>entire bullet sentence is visually bold "
                                                  "inside this span today.</span></strong></li>"),
            "void tag inside a key span": html.replace(li, '<li>A ' + key + "wider<br>ensemble</strong> follows from it here.</li>"),
            "glued key spans": html.replace(li, '<li>A ' + key + "wider</strong>" + key + "ensemble</strong> follows from it.</li>"),
            "space-glued key spans": html.replace(li, '<li>A ' + key + "wider</strong> " + key + "ensemble</strong> follows on.</li>"),
            "selector piggyback": html.replace(KEY_CSS, ".slide-title," + KEY_CSS, 1),
            "selector piggyback across a newline": html.replace(KEY_CSS, ".slide-title,\n" + KEY_CSS, 1),
        }
        for name, doc in cases.items():
            with self.subTest(name=name):
                self.assertNotEqual(doc, html)
                self.assertIn("R-bold", {v.rule for v in verify.lint(doc, key_bold=True)})
        # Text under the nested tag still counts toward the caps (fail-closed both ways).
        self.assertIn("11 of 11 words bold", " ".join(v.detail for v in verify.lint(cases["tag inside a key span"], True)))
        for name, doc in {"ticket": html.replace(li, "<li>Ticket CR-" + key + "1584</strong> tracks this change here.</li>"),
                          "code token": html.replace(li, "<li>The foo_" + key + "bar</strong> flag tracks this here.</li>")}.items():
            with self.subTest(name=name):
                self.assertIn("R-face", {v.rule for v in verify.lint(doc, key_bold=True)})
        # The manifest refuses the same constructs before rendering.
        for bad in (["The foo_**bar** flag tracks this change here."], ["The **bar**_x flag tracks this change here."],
                    ["The **a****b** signal tracks this change here today."],
                    ["The **wider** **ensemble** follows from the repulsion here."]):
            with self.subTest(bad=bad), self.assertRaises(ManifestError):
                load_manifest(self.v2(bad).write())
        # A hyphen next to a marker is ordinary prose; the token gate still sees the rendered ticket.
        deck = load_manifest(self.v2(["Ticket CR-**1584** tracks this change in the queue."]).write())
        checks, _ = verify.check_all(render_deck(deck, deck.slides), deck, deck.slides)
        self.assertEqual(checks["R-face"], "FAIL")

    def test_v2_receipt_records_schema(self):
        manifest = self.v2([self.TWO_SPANS]).write()
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2"), 0)
        self.assertEqual(json.loads((self.out / "receipt.json").read_text())["schema"], "research-ppt-v4/2")


class GeometryTests(V4Case):
    """research-ppt-v4/2 R1-R5: the adaptive spatial-harmony CSS and the rendered-box gate."""

    # A /1 deck must render to these exact bytes forever; shell.css is shared, so an edit meant for
    # /2 that lands there changes every published /1 receipt. Update only with that consequence in hand.
    V1_GOLDEN = "b56b0ee4bd45bb62700d0d8de54cb23a3cb247bafca4970529639fd5d3caeadb"

    def measurement(self, **over) -> dict:
        """One slide laid out exactly as Chrome reports a passing 3-bullet split slide."""
        panel = {"box": {"t": 128.0, "b": 547.8, "l": 32.0, "r": 616.0},
                 "svgs": [{"t": 128.0, "b": 547.8, "l": 32.0, "r": 616.0}],
                 "ink": {"l": 32.0, "r": 616.0}, "inner": {"t": 128.0, "b": 547.8}}
        right = copy.deepcopy(panel)
        right["box"]["l"], right["box"]["r"] = 664.0, 1248.0
        right["ink"] = {"l": 664.0, "r": 1248.0}
        right["svgs"] = []
        m = {"id": "s01", "layout": "split", "width": 1280.0,
             "sep": {"t": 9.0, "b": 54.0, "l": 54.0, "r": 56.4}, "band": {"t": 50.0, "b": 104.0, "l": 8.0, "r": 1272.0},
             "num": {"t": 9.0, "b": 50.0, "l": 8.0, "r": 54.0}, "name": {"t": 9.0, "b": 50.0, "l": 70.0, "r": 240.0},
             "canvas": {"t": 128.0, "b": 547.8, "l": 32.0, "r": 1248.0},
             "prose": {"t": 585.8, "b": 674.0, "l": 32.0, "r": 1248.0},
             "ul": {"t": 585.8, "b": 668.0, "l": 56.0, "r": 1248.0},
             "page": {"t": 684.0, "b": 704.2, "l": 1249.7, "r": 1258.0},
             "titleScroll": 600, "titleClient": 1228, "panels": [panel, right]}
        m.update(over)
        return m

    def test_v1_renders_to_the_stored_golden_bytes(self):
        deck = load_manifest(self.fixture().write())
        html = render_deck(deck, deck.slides)
        self.assertEqual(hashlib.sha256(html.encode("utf-8")).hexdigest(), self.V1_GOLDEN,
                         "v4/1 output changed: shell.css or the /1 render path was edited")

    def test_geometry_css_is_v2_only(self):
        deck = load_manifest(self.fixture().write())
        self.assertNotIn("GEOMETRY", render_deck(deck, deck.slides))
        self.assertNotIn(".canvas-zone[data-layout=\"dense_table\"]{flex", render_deck(deck, deck.slides))
        fx = self.fixture()
        fx.manifest["schema"] = "research-ppt-v4/2"
        v2 = load_manifest(fx.write())
        html = render_deck(v2, v2.slides)
        self.assertIn(GEOMETRY_V2, html)
        self.assertEqual(html.count(GEOMETRY_V2), 1)
        # R1 overlap, R3 print parity and R4 panel-level centring are the three load-bearing rules.
        self.assertIn(".section-separator{width:2.4px;height:45px}", html)
        self.assertIn("#deck-root.print-all .slide{display:flex}", html)
        self.assertIn("@media print{.slide{display:flex}}", html)
        self.assertIn(".visual-panel{display:flex;flex-direction:column;justify-content:center}", html)
        self.assertIn(".section-number{left:8px;top:9px;width:46px;height:41px;", html)
        self.assertEqual(verify.lint(html, key_bold=True), [])

    def test_gate_passes_a_well_formed_slide(self):
        self.assertEqual(build_v4._geometry_problems([self.measurement()]), [])

    def test_gate_catches_every_spatial_defect(self):
        short = {"t": 9.0, "b": 43.0, "l": 54.0, "r": 57.0}          # the 7px white seam
        tight = {"t": 112.0, "b": 547.8, "l": 32.0, "r": 1248.0}      # 8px below the band
        clipped = {"box": {"t": 128.0, "b": 500.0, "l": 32.0, "r": 616.0},
                   "svgs": [{"t": 115.0, "b": 532.0, "l": 32.0, "r": 616.0}],
                   "ink": {"l": 32.0, "r": 616.0}, "inner": {"t": 115.0, "b": 532.0}}
        cases = {
            "header seam": {"sep": short},
            "band to canvas": {"canvas": tight},
            "canvas to prose": {"prose": {"t": 575.8, "b": 674.0, "l": 32.0, "r": 1248.0}},
            "outer margins": {"canvas": {"t": 128.0, "b": 547.8, "l": 26.0, "r": 1248.0}},
            "title clipped": {"titleScroll": 1400},
            "panel gap": {"panels": [self.measurement()["panels"][0]] * 2},
            "panels unbalanced": {"panels": [self.measurement()["panels"][0],
                                             dict(self.measurement()["panels"][1],
                                                  inner={"t": 400.0, "b": 500.0})]},
            "clips its figure": {"panels": [clipped, self.measurement()["panels"][1]]},
            "prose to page number": {"ul": {"t": 585.8, "b": 676.0, "l": 56.0, "r": 1248.0}},
            "header number and name centres": {"name": {"t": 11.0, "b": 41.0, "l": 70.0, "r": 240.0}},
            "off the centre of its slot": {"num": {"t": 9.0, "b": 50.0, "l": 14.0, "r": 54.0}},
            "from the left edge": {"panels": [dict(self.measurement()["panels"][0], ink={"l": 45.8, "r": 534.4}),
                                              self.measurement()["panels"][1]]},
        }
        for expected, over in cases.items():
            with self.subTest(expected=expected):
                problems = build_v4._geometry_problems([self.measurement(**over)])
                self.assertTrue(any(expected in p for p in problems), problems)

    def test_gate_checks_stacked_panels_and_sparse_balance(self):
        stacked = self.measurement(layout="stack", panels=[
            {"box": {"t": 128.0, "b": 340.0, "l": 32.0, "r": 1248.0}, "svgs": [],
             "ink": {"l": 32.0, "r": 1248.0}, "inner": {"t": 128.0, "b": 340.0}},
            {"box": {"t": 350.0, "b": 547.8, "l": 32.0, "r": 1248.0}, "svgs": [],
             "ink": {"l": 32.0, "r": 1248.0}, "inner": {"t": 350.0, "b": 547.8}}])
        self.assertTrue(any("stacked panel gap" in p for p in build_v4._geometry_problems([stacked])))
        # A sparse slide may float, but not toward one edge: 150px above against 22px below.
        lopsided = self.measurement(canvas={"t": 250.0, "b": 547.8, "l": 32.0, "r": 1248.0})
        self.assertTrue(any("lopsided" in p for p in build_v4._geometry_problems([lopsided])))
        # Centred slack of the same size is fine.
        centred = self.measurement(canvas={"t": 186.0, "b": 547.8, "l": 32.0, "r": 1248.0},
                                   ul={"t": 585.8, "b": 616.0, "l": 56.0, "r": 1248.0})
        self.assertEqual(build_v4._geometry_problems([centred]), [])

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "playwright not installed")
    def test_real_browser_check_passes_every_layout_and_bullet_count(self):
        """Render split, stack, dense_table and wide with 1-4 bullets and gate the real boxes."""
        fx = self.fixture(("split", "stack", "dense_table", "wide"))
        fx.manifest["schema"] = "research-ppt-v4/2"
        author_for_panels(fx, self.deck_dir)
        counts = (["Only one bullet carries this slide today."],
                  ["First point lands here.", "Second point lands here.", "Third point lands here."],
                  ["One point here now.", "Two points here now.", "Three here now.", "Four here now."],
                  ["Two points only here.", "And the second one here."])
        for slide, bullets in zip(fx.manifest["slides"], counts):
            slide["bullets"] = bullets
        fx.manifest["slides"][0]["bullets"] = ["The **mean RMSD** rises as repulsion grows across replicas."]
        deck = load_manifest(fx.write())
        path = self.root / "deck.html"
        path.write_text(render_deck(deck, deck.slides), encoding="utf-8")
        build_v4._browser_check(path, len(deck.slides), geometry=True)  # raises Rejected on any gap


# A wide pipeline figure with a hollow stage box: crushed into a split panel it fails R7-a and R7-b.
WIDE_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1228 420">'
            '<line x1="0" y1="414" x2="1228" y2="414" class="grid"/>'
            '<rect x="10" y="10" width="300" height="200" fill="none" stroke="#1f3a5f"/>'
            '<text x="20" y="40" font-size="15">Denoise</text></svg>')


class R7Tests(V4Case):
    """research-ppt-v4/2 R7: whitespace discipline and layout-aspect fit, on measured figures."""

    def figure(self, layout: str = "split", **over) -> dict:
        """One slide whose figure is a crisp 602x420 chart: every R7 gate passes."""
        svg = {"vbW": 602.0, "vbH": 420.0, "inkW": 580.0, "inkH": 400.0, "minLabelPx": 14.4,
               "containers": [{"w": 560.0, "h": 300.0, "dead": 0.12}]}
        svg.update(over)
        return {"id": "s01", "layout": layout, "svgs": [svg]}

    def test_gate_passes_a_crisp_chart(self):
        self.assertEqual(verify.r7_problems([self.figure()]), [])

    def test_gate_catches_every_whitespace_and_aspect_defect(self):
        cases = {
            "R7-a": self.figure(vbW=1228.0, vbH=420.0, inkW=1200.0),    # 2.92 in a split panel
            "R7-b": self.figure(minLabelPx=8.5),                        # the crushed pipeline labels
            "ink fills": self.figure(inkW=430.0),                       # 0.71 of the viewBox width
            "hollow container": self.figure(containers=[{"w": 200.0, "h": 120.0, "dead": 0.73}]),
        }
        for expected, slide in cases.items():
            with self.subTest(expected=expected):
                problems = verify.r7_problems([slide])
                self.assertTrue(any(expected in p for p in problems), problems)

    def test_a_wide_figure_is_only_wrong_in_a_horizontal_layout(self):
        wide = {"vbW": 1228.0, "vbH": 420.0, "inkW": 1200.0, "inkH": 400.0}
        self.assertEqual(verify.r7_problems([self.figure("wide", **wide)]), [])
        self.assertEqual(verify.r7_problems([self.figure("stack", **wide)]), [])
        for layout in verify.R7_HORIZONTAL:
            self.assertTrue(any("R7-a" in p for p in verify.r7_problems([self.figure(layout, **wide)])))

    def test_one_hollow_row_is_reported_once_with_its_worst_box(self):
        row = [{"w": 200.0, "h": 120.0, "dead": 0.73}] * 4 + [{"w": 560.0, "h": 300.0, "dead": 0.12}]
        problems = verify.r7_problems([self.figure(containers=row)])
        self.assertEqual(len(problems), 1)
        self.assertIn("4 hollow container(s), worst 200x120 at 73%", problems[0])

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "playwright not installed")
    def test_real_browser_check_rejects_a_wide_figure_crushed_into_a_split_panel(self):
        fx = self.fixture(("split_60_40",))
        fx.manifest["schema"] = "research-ppt-v4/2"
        (self.deck_dir / "fig.svg").write_text(WIDE_SVG)
        deck = load_manifest(fx.write())
        path = self.root / "deck.html"
        path.write_text(render_deck(deck, deck.slides), encoding="utf-8")
        with self.assertRaises(build_v4.Rejected) as caught:
            build_v4._browser_check(path, len(deck.slides), geometry=True)
        self.assertIn("R7-a", str(caught.exception))
        self.assertIn("R7-b", str(caught.exception))


class ScreenSpaceTests(V4Case):
    """R7-d and R8-a: the same ink judged against the panel and the gaps the reader sees."""

    def slide(self, layout: str = "wide", panels: list | None = None, **over) -> dict:
        """A wide figure that reaches its panel and sits close to the band and the prose."""
        panel = {"box": {"l": 40.0, "r": 1240.0, "t": 150.0, "b": 560.0},
                 "ink": {"l": 60.0, "r": 1220.0, "t": 160.0, "b": 550.0}, "svgs": [{}]}
        slide = {"id": "s01", "layout": layout, "panels": panels if panels is not None else [panel],
                 "band": {"b": 140.0}, "prose": {"t": 600.0}, "svgs": []}
        slide.update(over)
        return slide

    def test_a_figure_that_reaches_its_panel_passes(self):
        self.assertEqual(verify.r7_problems([self.slide()]), [])
        self.assertEqual(verify.r8_problems([self.slide()]), [])

    def test_a_letterboxed_panel_is_caught_even_when_the_viewbox_is_full(self):
        # mrr s01: ink fills its own viewBox, then fills a third of the panel on screen.
        slide = self.slide()
        slide["panels"][0]["ink"] = {"l": 60.0, "r": 1220.0, "t": 290.0, "b": 425.0}
        problems = verify.r7_problems([slide])
        self.assertEqual(len(problems), 1)
        self.assertIn("R7-d s01 panel 0: ink fills 0.97 of the panel width and 0.33", problems[0])

    def test_a_table_or_equation_panel_is_not_measured_as_a_drawing(self):
        panel = {"box": {"l": 40.0, "r": 1240.0, "t": 150.0, "b": 560.0},
                 "ink": {"l": 60.0, "r": 1220.0, "t": 290.0, "b": 425.0}, "svgs": []}
        self.assertEqual(verify.r7_problems([self.slide(panels=[panel])]), [])

    def test_the_gaps_between_the_drawings_are_bounded(self):
        top = {"box": {"l": 40.0, "r": 1240.0, "t": 150.0, "b": 330.0},
               "ink": {"l": 60.0, "r": 1220.0, "t": 155.0, "b": 325.0}, "svgs": [{}]}
        low = {"box": {"l": 40.0, "r": 1240.0, "t": 350.0, "b": 560.0},
               "ink": {"l": 60.0, "r": 1220.0, "t": 500.0, "b": 555.0}, "svgs": [{}]}
        problems = verify.r8_problems([self.slide("stack", [top, low])])
        self.assertEqual(len(problems), 1)
        self.assertIn("175px between the stacked drawings", problems[0])

    def test_the_drop_from_the_last_drawing_to_the_prose_is_bounded(self):
        slide = self.slide()
        slide["prose"]["t"] = 700.0
        self.assertIn("150px from the last drawing to the prose", verify.r8_problems([slide])[0])

    def test_the_band_drop_is_reported_but_does_not_fail_the_build(self):
        slide = self.slide()
        slide["panels"][0]["ink"]["t"] = 320.0  # a 180px band-to-ink drop, as mrr s01 has
        slide["svgs"] = [{"containers": [{"w": 200.0, "h": 120.0, "dead": 0.73}]}]
        self.assertEqual(verify.r8_problems([slide]), [])
        self.assertEqual(verify.layout_notes([slide]),
                         ["s01 wide: band to first ink 180px, worst container 73% dead"])


class MathTests(V4Case):
    """research-ppt-v4/2 R-math: offline TeX to MathML, and no math left as plain text."""

    # Every construct the three W2 decks need, so the subset is proven on real content.
    CORPUS = (
        r"\lambda_I", r"x_0", r"x_i^2", r"B = 32", r"10^{-6}", r"\tau = 0.5", r"O^*",
        r"\sum_{i=1}^K c_i", r"\frac{\tau_{\mathrm{rel}} D_{S,k}}{(K-1)u}",
        r"R_k \le Q_k \le \tau_{\mathrm{rel}}", r"z_i = -(V_i - \bar{V}) / \mathrm{RMS}(V)",
        r"\mathrm{ESS} \ge 2.5", r"\lambda^*", r"\hat{x}_0", r"\tilde{s}", r"\vec{u}",
        r"5.0\,\text{\AA}", r"\sqrt{x}", r"\left( a + b \right)", r"B/(2n-B)", r"\|v\|",
        r"\Delta G \approx 1.5", r"\sigma \times \mu \pm \infty", r"P \to Q \leftarrow R",
    )
    MATH_ITEM = {"kind": "math", "tex": r"c_k = \frac{\tau_{\mathrm{rel}} D_{S,k}}{(K-1)u}",
                 "caption": r"Weight for cohort $k$."}

    def v2(self, svg=None, **overrides) -> Fixture:
        fx = self.fixture()  # rebuilds fig.svg, so a replacement figure is written after it
        fx.manifest["schema"] = "research-ppt-v4/2"
        fx.manifest["slides"][0].update(overrides)
        fx.write()
        if svg is not None:
            (self.deck_dir / "fig.svg").write_text(svg)
        return fx

    def gates(self, **overrides) -> tuple[dict, list]:
        deck = load_manifest(self.v2(**overrides).write())
        return verify.check_all(render_deck(deck, deck.slides), deck, deck.slides)

    def test_subset_converts_and_emits_only_allowlisted_markup(self):
        for tex in self.CORPUS:
            with self.subTest(tex=tex):
                html = to_mathml(tex)
                self.assertTrue(html.startswith('<math display="inline">'), html)
                for tag, attrs in re.findall(r"<(\w+)((?:\s+[\w-]+=\"[^\"]*\")*)", html):
                    self.assertIn(tag, ALLOWED_TAGS)
                    for name, value in re.findall(r'([\w-]+)="([^"]*)"', attrs):
                        self.assertIn(name, ALLOWED_ATTRS.get(tag, set()), f"<{tag} {name}>")
                        self.assertIn(value, ATTR_VALUES[name])
        self.assertTrue(to_mathml("a", display=True).startswith('<math display="block">'))

    def test_converter_refuses_everything_outside_the_subset(self):
        for tex in (r"\mathbf{x}", r"\boldsymbol{\mu}", r"\unknown", r"\quad", r"\Alpha",
                    "x_", "{a", "a}", "x__2", "", "   ", r"a**b**", r"\text{a\b}",
                    r"\text{<script>}", r"\left\{a\right\}", "x_1_2"):
            with self.subTest(tex=tex), self.assertRaises(TexError):
                to_mathml(tex)

    def test_inline_and_display_math_pass_every_gate(self):
        deck = load_manifest(self.v2(
            layout="split",
            canvas=[{"kind": "svg", "path": "fig.svg"}, self.MATH_ITEM],
            bullets=[r"The penalty $\lambda_I$ sets the **sampled spread** across replicas.",
                     r"Each draw takes $B = 32$ rows per cohort today."]).write())
        html = render_deck(deck, deck.slides)
        checks, problems = verify.check_all(html, deck, deck.slides)
        self.assertEqual(problems, [])
        self.assertEqual(checks["R-math"], "PASS")
        self.assertTrue(all(v == "PASS" for v in checks.values()), checks)
        self.assertEqual(html.count('<math display="inline">'), 3)  # two bullets and the caption
        self.assertEqual(html.count('<math display="block">'), 1)
        self.assertIn('<math display="inline"><mrow><msub><mi>λ</mi><mi>I</mi></msub></mrow></math>', html)
        self.assertIn('<div class="math-block">', html)
        # Bold and math coexist in one bullet, each in its own fixed wrapper.
        self.assertIn('<strong class="key">sampled spread</strong>', html)
        self.assertEqual([tex for _, tex in deck.slides[0].equations],
                         [self.MATH_ITEM["tex"], "k", r"\lambda_I", "B = 32"])

    def test_math_is_v2_only(self):
        fx = self.fixture()
        fx.manifest["slides"][0]["canvas"] = [dict(self.MATH_ITEM)]
        with self.assertRaises(ManifestError):
            load_manifest(fx.write())
        # A /1 deck keeps the delimiters literal, exactly as it keeps ** literal.
        deck = load_manifest(self.fixture(bullets=[r"The penalty $\lambda$ sets the spread here."]).write())
        html = render_deck(deck, deck.slides)
        self.assertIn(r"<li>The penalty $\lambda$ sets the spread here.</li>", html)
        self.assertNotIn("<math", html)
        self.assertEqual(set(verify.check_all(html, deck, deck.slides)[0]) & {"R-math"}, set())

    def test_bold_math_and_delimiters_fail_closed_in_the_manifest(self):
        for name, over in {
            "bold wrapping math": {"bullets": [r"The **penalty $\lambda$** sets the spread here."]},
            "bold inside math": {"bullets": [r"The $a**b**c$ term sets the spread here."]},
            "unpaired delimiter": {"bullets": [r"The penalty $\lambda sets the spread here."]},
            "display math in a bullet": {"bullets": [r"The penalty $$\lambda$$ sets the spread here."]},
            "empty span": {"bullets": [r"The penalty $ $ sets the spread here."]},
            "bad macro": {"bullets": [r"The penalty $\mathbf{x}$ sets the spread here."]},
            "math in the title": {"title": r"The penalty $\lambda$ widens the ensemble."},
            "math in the section name": {"section": {"number": "1", "name": "Method $k$"}},
            "math in a table cell": {"layout": "dense_table",
                                     "canvas": [{"kind": "table", "columns": ["Run", "RMSD"],
                                                 "rows": [[r"Baseline $\mathbf{x}$", {"value": "rmsd_mean"}]]}]},
            "math item without tex": {"canvas": [{"kind": "math", "tex": "  "}]},
        }.items():
            with self.subTest(name=name), self.assertRaises(ManifestError):
                load_manifest(self.v2(**over).write())
        # A literal dollar sign is still available, and stays out of the equation list.
        deck = load_manifest(self.v2(bullets=[r"The budget rose by \$5 per replica here."]).write())
        self.assertIn("<li>The budget rose by $5 per replica here.</li>", render_deck(deck, deck.slides))
        self.assertEqual(deck.slides[0].equations, ())

    def test_r_math_rejects_unicode_and_plain_text_math_everywhere(self):
        cases = (
            ("Greek letter", {"bullets": ["The spread grows with λ across replicas."]}),
            ("Unicode sub/superscript", {"bullets": ["The value N₀ stays fixed across replicas."]}),
            ("math operator", {"bullets": ["The score stays ≤ 0.5 across replicas today."]}),
            ("angstrom sign", {"bullets": ["The cutoff is 5.0 Å across every replica."]}),
            ("plain-text subscript", {"bullets": ["The penalty lambda_I sets the spread here."]}),
            ("plain-text superscript", {"bullets": ["The tolerance is 10^-6 across all replicas."]}),
            ("plain-text accent", {"bullets": ["The estimate x0-hat stays fixed across replicas."]}),
            ("ASCII arrow", {"bullets": ["The pipeline runs from A -> B across replicas."]}),
            ("plain-text equation", {"bullets": ["Each cohort draws B=32 rows per replica today."]}),
            ("plain-text star", {"bullets": ["The reference scale O* stays fixed across replicas."]}),
            # A table header and an SVG axis label are visible slide text too.
            ("Greek letter", {"layout": "dense_table",
                              "canvas": [{"kind": "table", "columns": ["Run", "λ"],
                                          "rows": [["Baseline", {"value": "rmsd_mean"}]]}]}),
            ("plain-text subscript", {"svg": SVG.replace(">RMSD<", ">RMSD lambda_I<")}),
        )
        for expected, over in cases:
            with self.subTest(expected=expected, over=sorted(over)):
                checks, problems = self.gates(**over)
                self.assertEqual(checks["R-math"], "FAIL")
                self.assertTrue(any(expected in p for p in problems), problems)

    def test_r_math_passes_units_identifiers_and_ordinary_prose(self):
        for bullets in (
            ["The 3D map used BLOSUM62 with Boltz-2 over 32-NN and 5-NN today."],
            ["KaiB, RfaH and GlnBP each cover 1,560 rows at 22.8% in Asec here."],
            ["The 5-NN and 32-NN cohorts both used kNN recall over 1,539 rows."],
            ["The run reached ARI 0.9106 at 5.0 Å and 20 °C — a clean pass."],
            [r"The penalty $\lambda_I$ and the draw $B = 32$ stay fixed here."],
        ):
            with self.subTest(bullets=bullets):
                checks, problems = self.gates(bullets=bullets)
                self.assertEqual(problems, [])
                self.assertEqual(checks["R-math"], "PASS")

    def test_r_face_ignores_rendered_math_but_r_math_catches_the_prose_form(self):
        tex = self.gates(bullets=[r"The penalty $\lambda_I$ and $x_0$ stay fixed here."])[0]
        self.assertEqual((tex["R-face"], tex["R-math"]), ("PASS", "PASS"))
        prose = self.gates(bullets=["The penalty lambda_I and x_0 stay fixed here."])[0]
        self.assertEqual((prose["R-face"], prose["R-math"]), ("FAIL", "FAIL"))

    def test_hand_written_mathml_is_refused_in_snippets_and_figures(self):
        with self.assertRaises(ManifestError):
            load_manifest(self.v2(canvas=[{"kind": "html", "html": "<div><math><mi>x</mi></math></div>"}]).write())
        with self.assertRaises(ManifestError):
            load_manifest(self.v2(svg=SVG.replace("</svg>", "<math><mi>x</mi></math></svg>")).write())

    def test_r_math_rejects_tampered_mathml_in_the_output(self):
        deck = load_manifest(self.v2(bullets=[r"The penalty $\lambda$ sets the spread here."]).write())
        html = render_deck(deck, deck.slides)
        mi = "<mi>λ</mi>"
        self.assertIn(mi, html)
        for name, swap in {"disallowed tag": '<mglyph src="x"/>' + mi,
                           "style attribute": '<mi style="font-weight:700">λ</mi>',
                           "bold mathvariant": '<mi mathvariant="bold">λ</mi>',
                           "url attribute": '<mi href="javascript:x">λ</mi>'}.items():
            with self.subTest(name=name):
                self.assertIn("R-math", {v.rule for v in verify.lint(html.replace(mi, swap), key_bold=True)})

    def test_math_cannot_smuggle_bold_or_code_faces_past_the_prose_rules(self):
        """A <math> subtree is exempt from the prose rules, so it must not be able to carry them."""
        deck = load_manifest(self.v2(bullets=["The **wider ensemble** follows from it here."]).write())
        html = render_deck(deck, deck.slides)
        li = '<li>The <strong class="key">wider ensemble</strong> follows from it here.</li>'
        self.assertIn(li, html)
        # A key span wrapping math hides its words from the caps, so the span itself is a violation.
        hidden = html.replace(li, '<li><strong class="key">The <math display="inline">'
                                  "<mtext>seven bold words hidden inside math here</mtext>"
                                  "</math></strong> stays stable today.</li>")
        self.assertIn("R-bold", {v.rule for v in verify.lint(hidden, key_bold=True)})
        # <mtext> is literal prose, so R-face reads it like any other visible text.
        for tex in (r"\text{CR-1584}", r"\text{src/app.py}"):
            with self.subTest(tex=tex):
                checks = self.gates(bullets=[f"The ${tex}$ metric stays stable across every run today."])[0]
                self.assertEqual(checks["R-face"], "FAIL")

    def test_a_v1_deck_judges_mathml_as_ordinary_markup(self):
        """/1 has no math path, so a hand-added <math> must not become a hole in the other gates."""
        deck = load_manifest(self.fixture().write())
        html = render_deck(deck, deck.slides)
        li = "<li>This slide shows why the ensemble widens.</li>"
        self.assertIn(li, html)
        tampered = html.replace(li, '<li><math><b style="font-weight:900">CR-1584 foo_bar</b></math> '
                                    "The mean value holds.</li>")
        self.assertEqual({v.rule for v in verify.lint(tampered, key_bold=False)}, {"R-bold", "R-face"})

    def test_an_equation_counts_as_one_word_in_the_bold_caps(self):
        """verify must place the same placeholder as bullet_prose(), or valid bullets get rejected."""
        for name, bullet in {
            "math keeps the bullet long enough for one key span": "**Key scale** equals $a$ here.",
            "math separates two key spans": "**Mean** $x$ **rises** across every single test run today.",
        }.items():
            with self.subTest(name=name):
                checks, problems = self.gates(bullets=[bullet])
                self.assertEqual(problems, [])
                self.assertEqual(checks["R-bold"], "PASS")

    def test_receipt_records_one_digest_per_equation(self):
        manifest = self.v2(bullets=[r"The penalty $\lambda_I$ sets the spread here."]).write()
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2"), 0)
        equations = json.loads((self.out / "receipt.json").read_text())["equations"]
        self.assertEqual(equations, [{"id": "s01-eq1", "slide": "s01",
                                      "tex_sha256": hashlib.sha256(rb"\lambda_I").hexdigest()}])
        # A /1 receipt gains neither the summary nor the seventh rule.
        self.assertEqual(self.cli("--manifest", str(self.fixture().write()), "--out-dir", str(self.out),
                                  "--stage", "a2"), 0)
        receipt = json.loads((self.out / "receipt.json").read_text())
        self.assertNotIn("equations", receipt)
        self.assertNotIn("R-math", receipt["checks"])

    @unittest.skipUnless(importlib.util.find_spec("latex2mathml"), "latex2mathml not installed")
    def test_stage_2_converter_accepts_the_same_subset(self):
        """The Stage 2 PPTX route reads the same TeX, so both converters must take all of it."""
        from latex2mathml.converter import convert
        for tex in self.CORPUS:
            with self.subTest(tex=tex):
                for tag in re.findall(r"<(\w+)", convert(tex)):
                    self.assertIn(tag, ALLOWED_TAGS, f"latex2mathml emits <{tag}> for {tex}")

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "playwright not installed")
    def test_real_browser_check_passes_with_inline_and_display_math(self):
        fx = self.fixture(("split", "wide"))
        fx.manifest["schema"] = "research-ppt-v4/2"
        fx.manifest["slides"][0].update(canvas=[{"kind": "svg", "path": "fig.svg"}, dict(self.MATH_ITEM)],
                                        bullets=[r"The penalty $\lambda_I$ sets the **sampled spread** here.",
                                                 r"Each draw takes $B = 32$ rows per cohort today."])
        author_for_panels(fx, self.deck_dir)
        deck = load_manifest(fx.write())
        path = self.root / "deck.html"
        path.write_text(render_deck(deck, deck.slides), encoding="utf-8")
        build_v4._browser_check(path, len(deck.slides), geometry=True)  # raises Rejected on any gap


if __name__ == "__main__":
    unittest.main()
