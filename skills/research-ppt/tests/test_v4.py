"""Tests for the v4 HTML/SVG deck pipeline (stdlib only)."""

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import build_v4  # noqa: E402
import contextlib  # noqa: E402
import copy  # noqa: E402
import io  # noqa: E402
import itertools  # noqa: E402
from v4 import verify  # noqa: E402
from v4.layouts import HORIZONTAL_LAYOUTS  # noqa: E402
from v4.manifest import KEY_CSS, LAYOUT_SLOTS, ManifestError, load_manifest  # noqa: E402
from v4.mathml import ALLOWED_ATTRS, ALLOWED_TAGS, ATTR_VALUES, TexError, to_mathml  # noqa: E402
from v4.render import ASSETS, render_deck  # noqa: E402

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
            "title": "Replica damping widens the sampled band.",
            "layout": layout,
            "section": {"number": "1", "name": "Method"},
            "canvas": canvas,
            "bullets": ["This slide shows why the band widens.", "The mean error rises with damping."],
            "notes_ko": "감쇠 정도에 따라 띠의 폭이 달라지는 이유를 설명한다.",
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
                html = self.deck_html().replace("The mean error rises", f"The mean error ({leak}) rises")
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
        full = json.loads((out / "receipt.json").read_text())
        self.assertEqual(full["approval_sha256"], sha(approval))
        self.assertEqual(full["assets"], {"fig.svg": sha(self.deck_dir / "fig.svg")})
        self.assertNotIn("assets", receipt)  # a2 approves one slide, so it pins no deck-wide figure list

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

    def test_a_full_build_never_overwrites_its_own_approval(self):
        manifest, receipt = self.a2()
        approval = self.approve(receipt).rename(self.out / "receipt.json")
        before = sha(approval)
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "full",
                                  "--approval", str(approval)), 2)
        self.assertEqual(sha(approval), before)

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



class ContactSheetTests(V4Case):
    """--contact-sheet: one PNG of every built slide, published with the deck or not at all."""

    def build(self, manifest: Path, sheet: Path, *extra: str) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2",
                            "--contact-sheet", str(sheet), *extra)
        return code, err.getvalue()

    def test_without_the_flag_neither_playwright_nor_pillow_is_imported(self):
        manifest = self.fixture().write()
        code = ("import sys, build_v4; code = build_v4.main(sys.argv[1:]); "
                "assert not {'PIL', 'playwright', 'lxml'} & sys.modules.keys(); sys.exit(code)")
        result = subprocess.run([sys.executable, "-c", code, "--manifest", str(manifest), "--out-dir",
                                 str(self.out), "--stage", "a2"], cwd=SCRIPTS, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["deck.html", "receipt.json"])
        self.assertNotIn("contact_sheet_sha256", json.loads((self.out / "receipt.json").read_text()))

    def test_a_sheet_that_aliases_an_input_or_another_output_is_refused(self):
        manifest = self.fixture().write()
        link = self.root / "sheet.png"
        link.symlink_to(self.deck_dir / "fig.svg")
        protected = [manifest, self.deck_dir / "data/metrics.json", self.deck_dir / "fig.svg"]
        before = [sha(p) for p in protected]
        with mock.patch.object(build_v4, "_capture_slides") as capture:
            for sheet in (*protected, link, self.out / "deck.html", self.out / "receipt.json", self.out):
                with self.subTest(sheet=sheet.name):
                    code, err = self.build(manifest, sheet)
                    self.assertEqual(code, 2)
                    self.assertIn("choose another output path", err)
        capture.assert_not_called()
        self.assertEqual([sha(p) for p in protected], before)
        self.assertFalse(self.out.exists())

    def test_a_missing_package_exits_2_and_keeps_the_previous_outputs(self):
        manifest = self.fixture().write()
        self.out.mkdir()
        sheet = self.out / "sheet.png"
        for path in (self.out / "deck.html", self.out / "receipt.json", sheet):
            path.write_text("previous")
        for package, hidden in (("playwright", ("playwright", "playwright.sync_api")), ("pillow", ("PIL",))):
            with self.subTest(package), mock.patch.dict(sys.modules, dict.fromkeys(hidden)), \
                    mock.patch.object(build_v4, "_capture_slides", **(
                        {"wraps": build_v4._capture_slides} if package == "playwright" else {})):
                code, err = self.build(manifest, sheet)
                self.assertEqual(code, 2)
                self.assertIn(f"--contact-sheet needs the {package} Python package", err)
                self.assertEqual({p.name: p.read_text() for p in self.out.iterdir()},
                                 dict.fromkeys(("deck.html", "receipt.json", "sheet.png"), "previous"))

    @unittest.skipUnless(importlib.util.find_spec("playwright") and importlib.util.find_spec("PIL"),
                         "playwright or pillow not installed")
    def test_real_browser_draws_every_slide_in_one_launch(self):
        from PIL import Image, ImageChops

        fx = self.fixture(("wide", "split", "stack", "dense_table"))
        fx.manifest["schema"] = "research-ppt-v4/2"
        author_for_panels(fx, self.deck_dir)
        manifest = fx.write()
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2"), 0)
        approval = self.root / "approval.json"
        approval.write_text(json.dumps({**json.loads((self.out / "receipt.json").read_text()), "approved": True}))
        sheets = []
        for extra in ((), ("--browser-check",)):
            out = self.root / f"full{len(extra)}"
            sheet = out / "review" / "sheet.png"
            with self.subTest(extra=extra), mock.patch.object(build_v4, "_launch", wraps=build_v4._launch) as launch:
                self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(out), "--stage", "full",
                                          "--approval", str(approval), "--contact-sheet", str(sheet), *extra), 0)
                launch.assert_called_once()
            receipt = json.loads((out / "receipt.json").read_text())
            self.assertEqual(receipt["contact_sheet_sha256"], sha(sheet))
            self.assertEqual(receipt["checks"].get("browser"), "PASS" if extra else None)
            self.assertEqual(list(out.glob(".stage-*")), [])
            with Image.open(sheet) as image:
                sheets.append(image.convert("RGB"))
        for image in sheets:
            self.assertEqual(image.size, (3 * 1292 + 12, 2 * 732 + 12))
            for index in range(4):
                row, col = divmod(index, 3)
                x, y = 12 + col * 1292, 12 + row * 732
                # The slide's own paper corner, then its title band: no control bar over it, no shift.
                self.assertEqual(image.getpixel((x + 2, y + 2)), (255, 255, 255))
                self.assertEqual(image.getpixel((x + 12, y + 54)), (0x23, 0x45, 0x7A))
                self.assertEqual(image.getpixel((x + 1267, y + 100)), (0x23, 0x45, 0x7A))
        # Clicking through the controls first must not change what the sheet shows.
        self.assertIsNone(ImageChops.difference(*sheets).getbbox())


class KeyBoldTests(V4Case):
    """research-ppt-v4/2: bounded **key phrase** bold in bullets; /1 stays bold-free."""

    TWO_SPANS = "The **mean error** rises as **damping grows** across all six replicas."

    def v2(self, bullets) -> Fixture:
        fx = self.fixture(bullets=bullets)
        fx.manifest["schema"] = "research-ppt-v4/2"
        fx.write()
        return fx

    def v2_html(self, bullets=None):
        deck = load_manifest(self.v2(bullets or [self.TWO_SPANS, "A **wider band** follows from it here."]).write())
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
        self.assertIn('<strong class="key">mean error</strong>', html)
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
        load_manifest(self.v2([self.TWO_SPANS, "Then (**the wider band of sampled states**) persists for every seed we ran today.",
                               "A **second** check and a third check agree on this point."]).write())

    def test_v2_escapes_span_text(self):
        _, html = self.v2_html(["The **<i>tag</i>** text stays inert in this bullet."])
        self.assertIn('<strong class="key">&lt;i&gt;tag&lt;/i&gt;</strong>', html)

    def test_v2_manifest_rejects_malformed_or_excess_bold(self):
        for bad in (
            ["The **mean error rises with damping."],                       # unpaired
            ["The **mean **RMSD** rises** with damping today."],           # nested
            ["The **** mean error rises with damping."],                     # empty
            ["The ** mean** RMSD rises with damping."],                     # padded
            ["The mean**RMSD** rises with damping here."],                  # in a word
            ["Across many seeds and every condition we ran this month, the **one two three four five six seven** "
             "words stayed stable."],                                         # 7 words
            ["**Mean error** rises here."],                                    # half the words
            ["**The whole sentence is bold.**"],                              # whole sentence
            ["A **b** c **d** e **f** g h i j k l m n."],                     # 3 spans in a bullet
            [self.TWO_SPANS, self.TWO_SPANS, "A **wider band** follows from it here."],  # 5 per slide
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
            "b": html.replace(key + "mean error", "<b>mean error", 1),
            "extra class": html.replace(key + "mean error", '<strong class="key x">mean error', 1),
            "bare strong": html.replace(key + "mean error", "<strong>mean error", 1),
            "inline weight": html.replace("<li>A ", '<li><span style="font-weight:600">A</span> ', 1),
            "nested": html.replace(key + "mean error", key + "<strong>mean</strong> RMSD", 1),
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
        li = '<li>A ' + key + "wider band</strong> follows from it here.</li>"
        self.assertIn(li, html)
        cases = {
            "tag inside a key span": html.replace(li, "<li>" + key + "The <span>entire bullet sentence is visually bold "
                                                  "inside this span today.</span></strong></li>"),
            "void tag inside a key span": html.replace(li, '<li>A ' + key + "wider<br>band</strong> follows from it here.</li>"),
            "glued key spans": html.replace(li, '<li>A ' + key + "wider</strong>" + key + "band</strong> follows from it.</li>"),
            "space-glued key spans": html.replace(li, '<li>A ' + key + "wider</strong> " + key + "band</strong> follows on.</li>"),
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
                    ["The **wider** **band** follows from the damping here."]):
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
    V1_GOLDEN = "df496e9fa3c1c515ee59178726c765e2d6a956a0c3e3855c97a122b5233e4181"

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
        self.assertIn((ASSETS / "shell.css").read_text(encoding="utf-8") + "</style>",
                      render_deck(deck, deck.slides))
        fx = self.fixture()
        fx.manifest["schema"] = "research-ppt-v4/2"
        v2 = load_manifest(fx.write())
        html = render_deck(v2, v2.slides)
        self.assertIn("<style>" + (ASSETS / "shell_v2.css").read_text(encoding="utf-8") + "</style>", html)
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
        fx.manifest["slides"][0]["bullets"] = ["The **mean error** rises as damping grows across replicas."]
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
        for layout in HORIZONTAL_LAYOUTS:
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


# One label per R-contrast case. The first two are a real slide's bar, 1.64:1 once the shell repainted it.
CONTRAST_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1216 420">
<defs><linearGradient id="g"><stop stop-color="#1f3a5f"/></linearGradient>
<g id="stamp"><rect width="120" height="24" fill="#1f3a5f"/><text x="5" y="18" font-size="17" fill="#ffffff">stamped</text></g>
</defs><symbol id="badge"><text x="5" y="18" font-size="17" fill="#ffffff">badged</text></symbol>
<rect width="1216" height="420" fill="#ffffff"/><line x1="0" y1="419" x2="1216" y2="0" class="grid"/>
<rect x="20" y="20" width="300" height="24" fill="#1f3a5f"/>
<text x="30" y="38" font-size="17" fill="#ffffff">light on navy</text>
<rect x="20" y="62" width="300" height="12" fill="#1f3a5f"/>
<text x="30" y="74" font-size="17" fill="#111111">dark on navy</text>
<text x="30" y="110" font-size="17" fill="#7a8699">grey on paper</text>
<rect x="20" y="130" width="60" height="24" fill="#1f3a5f"/>
<text x="30" y="148" font-size="17" fill="#1f2937">this label runs off its bar</text>
<rect x="20" y="170" width="300" height="24" fill="#000000" fill-opacity="0.5"/>
<text x="30" y="188" font-size="17" fill="#000000">black on half black</text>
<rect x="20" y="210" width="300" height="24" fill="url(#g)"/>
<text x="30" y="228" font-size="17" fill="#ffffff">white on a gradient</text>
<rect x="20" y="263" width="300" height="2" fill="#000000"/>
<text x="30" y="270" font-size="17" fill="#1f2937">crossed by a rule</text>
<text x="30" y="310" font-size="10"><tspan font-size="20">large span</tspan><tspan font-size="14">small span</tspan></text>
<g opacity="0.55"><rect x="400" y="20" width="300" height="24" fill="#646464"/>
<text x="410" y="38" font-size="17" fill="#000000">black in a faded group</text></g>
<g opacity="0.55"><rect x="400" y="60" width="300" height="24" fill="#000000"/>
<text x="410" y="78" font-size="17" fill="#ffffff">white in a faded group</text></g>
<text x="410" y="118" font-size="20">shown<tspan font-size="5" display="none">no box</tspan><tspan
 font-size="5" visibility="hidden">hidden</tspan><tspan font-size="5" opacity="0">clear</tspan><tspan
 font-size="5" fill="none" stroke="transparent">ghost</tspan><tspan font-size="5" fill="url(#g)"
 fill-opacity="0">ghost fill</tspan></text>
<text x="410" y="158" font-size="20" fill="none" stroke="#1f3a5f">outlined</text>
<use href="#stamp" x="400" y="180"/><use href="#badge" x="400" y="220"/>
<rect x="800" y="20" width="34" height="300" fill="#1f3a5f"/>
<text transform="translate(823 160) rotate(-90)" font-size="17" fill="#ffffff">light upright</text>
<text transform="translate(823 300) rotate(-90)" font-size="17" fill="#111111">dark upright</text>
<rect x="900" y="20" width="200" height="60" fill="#1f3a5f"/>
<svg x="900" y="20" width="200" height="60" viewBox="0 0 200 60"><text x="10" y="30" font-size="17"
 fill="#ffffff">nested figure</text></svg>
</svg>"""


class ContrastTests(V4Case):
    """R-contrast and the labels R7-b reads, on the colours and sizes the figure itself declares."""

    def slide(self, *labels) -> dict:
        return {"id": "s01", "svgs": [{"labels": [{"text": t, "fg": fg, "bg": bg} for t, fg, bg in labels]}]}

    def test_the_ratio_is_the_wcag_one(self):
        self.assertAlmostEqual(verify.contrast_ratio([0, 0, 0], [255, 255, 255]), 21.0)
        self.assertAlmostEqual(verify.contrast_ratio([17, 17, 17], [31, 58, 95]), 1.64, places=2)
        self.assertAlmostEqual(verify.contrast_ratio([255, 255, 255], [122, 134, 153]), 3.69, places=2)

    def test_only_a_label_below_the_floor_is_a_problem(self):
        white, navy, grey = [255, 255, 255], [31, 58, 95], [122, 134, 153]
        bad = self.slide(("a", [17, 17, 17], navy), ("b", navy, navy), ("c", grey, white))
        self.assertEqual(verify.contrast_problems([bad]),
                         ["R-contrast s01 figure 0: 2 label(s), worst 'b' at 1.00:1 (#1f3a5f on #1f3a5f), "
                          "min 3.0 - darken or lighten the label's fill"])
        fair = self.slide(("c", grey, white), ("d", None, None), ("e", navy, white))
        self.assertEqual(verify.contrast_problems([fair]), [])
        notes = verify.layout_notes([fair])
        self.assertEqual(len(notes), 2)
        self.assertIn("1 label(s), worst 'c' at 3.69:1 (#7a8699 on #ffffff), below 4.5", notes[0])
        self.assertIn("contrast not measured for 1 label(s)", notes[1])

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "playwright not installed")
    def test_real_browser_check_reads_what_the_figure_declares(self):
        fx = self.fixture()
        fx.manifest["schema"] = "research-ppt-v4/2"
        (self.deck_dir / "fig.svg").write_text(CONTRAST_SVG)
        deck = load_manifest(fx.write())
        path = self.root / "deck.html"
        path.write_text(render_deck(deck, deck.slides), encoding="utf-8")
        measured, stderr = [], io.StringIO()
        with mock.patch.object(build_v4, "r7_problems", side_effect=lambda m: measured.extend(m) or []), \
                contextlib.redirect_stderr(stderr), self.assertRaises(build_v4.Rejected) as caught:
            build_v4._browser_check(path, 1, geometry=True)
        figure = measured[0]["svgs"][0]
        ratios = {}
        for label in figure["labels"]:
            ratios.setdefault(label["text"], []).append(
                label["fg"] and round(verify.contrast_ratio(label["fg"], label["bg"]), 2))
        self.assertEqual({text: r[0] if len(set(r)) == 1 else r for text, r in ratios.items()}, {
            "light on navy": 11.48, "dark on navy": 1.64, "grey on paper": 3.69,
            "this label runs off its bar": [1.28, 14.68, 14.68], "black on half black": 5.28,
            "white on a gradient": None, "crossed by a rule": 14.68, "large span": 21.0, "small span": 21.0,
            # a group fades as one picture, so its label and its backdrop share one opacity
            "black in a faded group": 2.04, "white in a faded group": 4.76, "shown": 21.0,
            "outlined": None,  # drawn by its stroke alone: kept, but its colour is not judged
            "light upright": 11.48, "dark upright": 1.64, "nested figure": 11.48})
        self.assertEqual(len(measured[0]["svgs"]), 1)
        self.assertAlmostEqual(figure["minLabelPx"], 14.0, places=1)  # the <tspan>, not the empty <text>
        self.assertIn("R-contrast s01 figure 0: 4 label(s), worst 'this label runs off its bar'",
                      str(caught.exception))
        self.assertIn("worst 'grey on paper' at 3.69:1", stderr.getvalue())
        self.assertIn("contrast not measured for 2 label(s)", stderr.getvalue())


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

    # Every construct the supported TeX subset must cover.
    CORPUS = (
        r"\lambda_J", r"x_0", r"x_i^2", r"B = 32", r"10^{-6}", r"\tau = 0.5", r"O^*",
        r"\sum_{i=1}^K c_i", r"\frac{\alpha_{\mathrm{ref}} E_{T,j}}{(J-1)w}",
        r"A_j \le B_j \le \alpha_{\mathrm{ref}}", r"y_i = -(W_i - \bar{W}) / \mathrm{SD}(W)",
        r"\mathrm{GAP} \ge 2.5", r"\lambda^*", r"\hat{x}_0", r"\tilde{s}", r"\vec{u}",
        r"5.0\,\text{\AA}", r"\sqrt{x}", r"\left( a + b \right)", r"C/(2m-C)", r"\|v\|",
        r"\Delta G \approx 1.5", r"\sigma \times \mu \pm \infty", r"P \to Q \leftarrow R",
    )
    MATH_ITEM = {"kind": "math", "tex": r"s_j = \frac{\alpha_{\mathrm{ref}} E_{T,j}}{(J-1)w}",
                 "caption": r"Weight for group $j$."}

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
            bullets=[r"The penalty $\lambda_J$ sets the **dashed outline** across replicas.",
                     r"Each draw takes $B = 32$ rows per group today."]).write())
        html = render_deck(deck, deck.slides)
        checks, problems = verify.check_all(html, deck, deck.slides)
        self.assertEqual(problems, [])
        self.assertEqual(checks["R-math"], "PASS")
        self.assertTrue(all(v == "PASS" for v in checks.values()), checks)
        self.assertEqual(html.count('<math display="inline">'), 3)  # two bullets and the caption
        self.assertEqual(html.count('<math display="block">'), 1)
        self.assertIn('<math display="inline"><mrow><msub><mi>λ</mi><mi>J</mi></msub></mrow></math>', html)
        self.assertIn('<div class="math-block">', html)
        # Bold and math coexist in one bullet, each in its own fixed wrapper.
        self.assertIn('<strong class="key">dashed outline</strong>', html)
        self.assertEqual([tex for _, tex in deck.slides[0].equations],
                         [self.MATH_ITEM["tex"], "j", r"\lambda_J", "B = 32"])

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
            "math in the title": {"title": r"The penalty $\lambda$ widens the band."},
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
            ("angstrom sign", {"bullets": ["The cutoff is 7.5 Å across every replica."]}),
            ("plain-text subscript", {"bullets": ["The penalty lambda_J sets the spread here."]}),
            ("plain-text superscript", {"bullets": ["The tolerance is 10^-6 across all replicas."]}),
            ("plain-text accent", {"bullets": ["The estimate x0-hat stays fixed across replicas."]}),
            ("ASCII arrow", {"bullets": ["The pipeline runs from A -> B across replicas."]}),
            ("plain-text equation", {"bullets": ["Each group draws B=32 rows per replica today."]}),
            ("plain-text star", {"bullets": ["The anchor level O* stays fixed across replicas."]}),
            # A table header and an SVG axis label are visible slide text too.
            ("Greek letter", {"layout": "dense_table",
                              "canvas": [{"kind": "table", "columns": ["Run", "λ"],
                                          "rows": [["Baseline", {"value": "rmsd_mean"}]]}]}),
            ("plain-text subscript", {"svg": SVG.replace(">RMSD<", ">RMSD lambda_J<")}),
        )
        for expected, over in cases:
            with self.subTest(expected=expected, over=sorted(over)):
                checks, problems = self.gates(**over)
                self.assertEqual(checks["R-math"], "FAIL")
                self.assertTrue(any(expected in p for p in problems), problems)

    def test_r_math_passes_units_identifiers_and_ordinary_prose(self):
        for bullets in (
            ["The 3D map used QX17 with Zeta-2 over 16-NN and 4-NN today."],
            ["FooQ, BarZ and BazK each cover 1,200 rows at 12.5% in Xsec here."],
            ["The 4-NN and 16-NN groups both used lookup recall over 2,048 rows."],
            ["The run reached score 0.8123 at 3.0 Å and 25 °C — a clean pass."],
            [r"The penalty $\lambda_J$ and the draw $B = 32$ stay fixed here."],
        ):
            with self.subTest(bullets=bullets):
                checks, problems = self.gates(bullets=bullets)
                self.assertEqual(problems, [])
                self.assertEqual(checks["R-math"], "PASS")

    def test_r_face_ignores_rendered_math_but_r_math_catches_the_prose_form(self):
        tex = self.gates(bullets=[r"The penalty $\lambda_J$ and $x_0$ stay fixed here."])[0]
        self.assertEqual((tex["R-face"], tex["R-math"]), ("PASS", "PASS"))
        prose = self.gates(bullets=["The penalty lambda_J and x_0 stay fixed here."])[0]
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
        deck = load_manifest(self.v2(bullets=["The **wider band** follows from it here."]).write())
        html = render_deck(deck, deck.slides)
        li = '<li>The <strong class="key">wider band</strong> follows from it here.</li>'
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
        li = "<li>This slide shows why the band widens.</li>"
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
        manifest = self.v2(bullets=[r"The penalty $\lambda_J$ sets the spread here."]).write()
        self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2"), 0)
        equations = json.loads((self.out / "receipt.json").read_text())["equations"]
        self.assertEqual(equations, [{"id": "s01-eq1", "slide": "s01",
                                      "tex_sha256": hashlib.sha256(rb"\lambda_J").hexdigest()}])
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
                                        bullets=[r"The penalty $\lambda_J$ sets the **dashed outline** here.",
                                                 r"Each draw takes $B = 32$ rows per group today."])
        author_for_panels(fx, self.deck_dir)
        deck = load_manifest(fx.write())
        path = self.root / "deck.html"
        path.write_text(render_deck(deck, deck.slides), encoding="utf-8")
        build_v4._browser_check(path, len(deck.slides), geometry=True)  # raises Rejected on any gap


CHART = {"kind": "chart", "chart_type": "bar", "title": "Mean error by run", "y_label": "RMSD", "unit": "Å",
         "series": [{"name": "Damped", "points": [{"label": "First run", "key": "rmsd_mean"},
                                                    {"label": "Second run", "key": "rmsd_next"}]}]}
IMAGE = {"kind": "image", "path": "plot.png", "recipe": "plot.json", "alt": "Sampled band"}
LINKED = [{"text": "Damping lowers the error", "ref": "panel-1"}]


class VisualCase(V4Case):
    """A /2 deck that opts in to figures beside their explanation."""

    def visual(self, *canvas, layout="focus", bullets=LINKED, contract=1, **slide) -> Fixture:
        fx = self.fixture()
        fx.manifest["schema"] = "research-ppt-v4/2"
        if contract is not None:
            fx.manifest["visual_contract"] = contract
        fx.manifest["values"]["rmsd_next"] = dict(fx.manifest["values"]["rmsd_mean"], pointer="/runs/1/rmsd")
        fx.manifest["slides"][0].update(layout=layout, canvas=list(canvas), bullets=bullets, **slide)
        fx.write()
        return fx

    def png(self, width: int, height: int, name: str = "plot", shade: int = 127, **changes) -> None:
        from test_v4_image import png, recipe

        raw = png(width, height, data=(b"\0" + bytes([shade]) * (3 * width)) * height)
        (self.deck_dir / f"{name}.png").write_bytes(raw)
        meta = recipe(png_sha256=hashlib.sha256(raw).hexdigest(), width_px=width, height_px=height, **changes)
        (self.deck_dir / f"{name}.json").write_text(json.dumps(meta))

    def rendered(self, fx: Fixture):
        deck = load_manifest(fx.write())
        return deck, render_deck(deck, deck.slides)

    def assert_gate(self, deck, html: str, gate: str, words: str = "") -> None:
        checks, problems = verify.check_all(html, deck, deck.slides)
        self.assertEqual(checks[gate], "FAIL", problems)
        self.assertIn(words, " | ".join(problems))


class VisualRenderTests(VisualCase):
    def test_the_extra_css_is_added_only_for_a_slide_that_needs_it(self):
        base, extra = ((ASSETS / name).read_text("utf-8") for name in ("shell_v2.css", "shell_v2_ext.css"))
        self.png(8, 6)
        svg, sentence = {"kind": "svg", "path": "fig.svg"}, ["The error falls with damping."]
        plain = self.rendered(self.visual(svg, layout="wide", bullets=sentence))[1]
        self.assertIn(base + "</style>", plain)
        self.assertNotIn("aside-ref", plain)
        for fx in (lambda: self.visual(svg, bullets=sentence),
                   lambda: self.visual(CHART, layout="wide", bullets=sentence),
                   lambda: self.visual(IMAGE, layout="wide", bullets=sentence),
                   lambda: self.visual(svg, layout="wide", contract=None,
                                       bullets=[{"text": "The error falls.", "ref": "panel-1"}])):
            deck, html = self.rendered(fx())
            self.assertEqual(html.count(extra), 1)
            self.assertIn(base + extra + "</style>", html)
            self.assertEqual(verify.check_all(html, deck, deck.slides)[1], [])

    def test_a_reference_is_kept_out_of_the_visible_text(self):
        for schema in ("research-ppt-v4/2", "research-ppt-v4/3"):
            fx = self.visual({"kind": "svg", "path": "fig.svg"}, bullets=[
                {"text": "Damping **lowers** the mean error", "ref": "a&<b"}, {"text": "See the band", "ref": "panel-1"},
                "No link here"])
            fx.manifest["schema"] = schema
            (self.deck_dir / "fig.svg").write_text(SVG.replace("<line", '<line id="a&amp;&lt;b"'))
            deck, html = self.rendered(fx)
            with self.subTest(schema=schema):
                self.assertIn('<li data-ref="a&amp;&lt;b">Damping <strong', html)
                self.assertIn('<li data-ref="panel-1">See the band</li>', html)
                self.assertIn("<li>No link here</li>", html)
                scanned = verify.scan(html, True).slides[0]
                self.assertNotIn("panel-1", "".join(scanned.text))
                self.assertEqual("".join(scanned.bullets[0]).split(), ["Damping", "lowers", "the", "mean", "error"])
                self.assertEqual(verify.check_all(html, deck, deck.slides)[1], [])

    def test_generated_figures_are_wrapped_once(self):
        self.png(8, 6)
        html = self.rendered(self.visual(CHART, IMAGE, layout="split", bullets=["The two views agree."]))[1]
        self.assertEqual((html.count('class="chart-wrap"'), html.count('class="visual-image"')), (1, 1))
        self.assertEqual(html.count('<div class="visual-panel">'), 2)


class VisualGateTests(VisualCase):
    def test_only_a_focus_slide_under_the_contract_may_use_phrases(self):
        deck, html = self.rendered(self.visual(CHART))
        self.assertEqual(verify.check_all(html, deck, deck.slides)[1], [])
        self.assertIn("R-header", {v.rule for v in verify.lint(html, key_bold=True)})
        for bad in ("</li>", "한글 구절</li>"):
            broken = html.replace("Damping lowers the error</li>", bad)
            self.assert_gate(deck, broken, "R-header")
        wide, html = self.rendered(self.visual(CHART, layout="wide", bullets=["The error falls with damping."]))
        self.assert_gate(wide, html.replace("with damping.", "with damping"), "R-header", "not a sentence")

    def test_only_the_exact_approved_pictures_are_inert(self):
        import base64

        from test_v4_image import png

        self.png(8, 6)
        deck, html = self.rendered(self.visual(IMAGE))
        self.assertEqual(verify.check_all(html, deck, deck.slides)[1], [])
        good = base64.b64encode((self.deck_dir / "plot.png").read_bytes()).decode()
        other = base64.b64encode(png(8, 5)).decode()
        for swap in ((good, other), ("image/png", "image/svg+xml"), ("image/png", "image/jpeg"),
                     ('" alt=', '" srcset="data:image/png;base64,x" alt=')):
            with self.subTest(swap=swap[0][:12]):
                self.assert_gate(deck, html.replace(*swap), "inert")

    def test_an_approved_picture_on_the_wrong_slide_is_caught(self):
        self.png(8, 6)
        self.png(8, 6, "other", shade=20)
        fx = self.visual(IMAGE)
        fx.manifest["slides"].append(dict(fx.manifest["slides"][0], id="s02", canvas=[
            dict(IMAGE, path="other.png", recipe="other.json")]))
        deck, html = self.rendered(fx)
        self.assertEqual(verify.check_all(html, deck, deck.slides)[1], [])
        first, second = (re.findall(r"base64,([^\"]+)", html))
        swapped = html.replace(first, "@").replace(second, first).replace("@", second)
        checks, _ = verify.check_all(swapped, deck, deck.slides)
        self.assertEqual((checks["inert"], checks["parity"]), ("PASS", "FAIL"))

    def test_approved_figures_must_match_their_own_panel_exactly_once(self):
        self.png(8, 6)
        self.png(8, 6, "other", shade=20)
        for left, right in ((IMAGE, dict(IMAGE, path="other.png", recipe="other.json")),
                            (CHART, dict(CHART, title="Other run"))):
            with self.subTest(kind=left["kind"]):
                deck, html = self.rendered(self.visual(left, right, layout="split", bullets=["Compare runs."]))
                self.assertEqual(verify.parity(html, deck, deck.slides), [])
                first, second = deck.slides[0].canvas
                swapped = html.replace(first, "@@first@@").replace(second, first).replace("@@first@@", second)
                self.assert_gate(deck, swapped, "parity", "panel-1")
                self.assert_gate(deck, html.replace(first, first * 2), "parity")
                self.assert_gate(deck, html.replace(second, ""), "parity")
        deck, html = self.rendered(self.visual(IMAGE))
        for extra in (deck.slides[0].canvas[0], '<div class="chart-wrap"></div>', '<div class="visual-panel"></div>'):
            self.assert_gate(deck, html.replace("</ul>", "</ul>" + extra), "parity")

    def test_a_chart_must_be_what_its_values_draw(self):
        from dataclasses import replace

        deck, html = self.rendered(self.visual(CHART))
        self.assertEqual(verify.check_all(html, deck, deck.slides)[1], [])
        self.assertEqual(html.count(">1.23 Å<"), 1)
        self.assert_gate(deck, html.replace(">1.23 Å<", ">9.99 Å<"), "parity", "panel-1")
        slide, = deck.slides
        item, = slide.items
        forged = item.svg_bytes.replace(b">1.23 ", b">9.99 ")
        fake = replace(item, svg_bytes=forged, html=item.html.replace(">1.23 ", ">9.99 "))
        bent = replace(deck, slides=(replace(slide, items=(fake,), canvas=(fake.html,)),))
        self.assert_gate(bent, render_deck(bent, bent.slides), "parity", "panel-1")
        extra = html.replace('<div class="chart-wrap">', '<div class="chart-wrap"></div><div class="chart-wrap">')
        self.assert_gate(deck, extra, "parity")
        island = html.replace('"rmsd_next":{', '"rmsd_gone":{')
        self.assert_gate(deck, island, "parity", "rmsd_next: missing")


class FocusGeometryTests(V4Case):
    """The horizontal counterparts of the vertical canvas-over-prose rules."""

    def slide(self, **over) -> dict:
        panel = {"box": {"t": 128.0, "b": 672.0, "l": 32.0, "r": 801.6}, "generated": True, "images": [],
                 "svgs": [{"t": 183.5, "b": 616.5, "l": 32.0, "r": 801.6}],
                 "ink": {"l": 44.0, "r": 789.0, "t": 190.0, "b": 610.0}, "inner": {"t": 128.0, "b": 672.0}}
        m = GeometryTests.measurement(self, layout="focus", panels=[panel],
                                      canvas={"t": 128.0, "b": 672.0, "l": 32.0, "r": 801.6},
                                      prose={"t": 340.0, "b": 460.0, "l": 833.6, "r": 1248.0},
                                      ul={"t": 340.0, "b": 454.0, "l": 857.6, "r": 1248.0})
        m.update({"proseScroll": 414, "proseClient": 414, "svgs": [], **over})
        return m

    def problems(self, **over) -> list:
        m = [self.slide(**over)]
        return build_v4._geometry_problems(m) + verify.r7_problems(m) + verify.r8_problems(m)

    def test_a_well_formed_focus_slide_passes(self):
        self.assertEqual(self.problems(), [])

    def test_every_horizontal_defect_is_caught(self):
        panel = self.slide()["panels"][0]
        cases = {
            "canvas to prose 12.0px": {"prose": {"t": 340.0, "b": 460.0, "l": 813.6, "r": 1248.0}},
            "of the width (want 0.65)": {"canvas": {"t": 128.0, "b": 672.0, "l": 32.0, "r": 700.0}},
            "outer margins": {"prose": {"t": 340.0, "b": 460.0, "l": 833.6, "r": 1270.0}},
            "prose starts 6.0px": {"ul": {"t": 110.0, "b": 660.0, "l": 857.6, "r": 1248.0}},
            "prose to page number": {"ul": {"t": 140.0, "b": 680.0, "l": 857.6, "r": 1248.0}},
            "prose centre": {"prose": {"t": 128.0, "b": 248.0, "l": 833.6, "r": 1248.0}},
            "prose is 500px wide": {"proseScroll": 500},
            "clips its figure": {"panels": [dict(panel, svgs=[{"t": 128.0, "b": 700.0, "l": 32.0, "r": 801.6}])]},
            "R7-d": {"panels": [dict(panel, ink={"l": 32.0, "r": 801.6, "t": 330.0, "b": 470.0})]},
            "R8-a": {"panels": [dict(panel, ink={"l": 32.0, "r": 640.0, "t": 190.0, "b": 610.0})]},
        }
        for expected, over in cases.items():
            with self.subTest(expected=expected):
                found = self.problems(**over)
                self.assertTrue(any(expected in p for p in found), found)

    def test_a_generated_figure_may_not_leave_the_canvas_in_any_layout(self):
        m = GeometryTests.measurement(self, layout="wide")
        image = {"complete": True, "naturalWidth": 900, "naturalHeight": 600,
                 "box": {"t": 128.0, "b": 938.0, "l": 32.0, "r": 1248.0}}
        m["panels"] = [{"box": dict(image["box"]), "svgs": [], "images": [image], "generated": True,
                        "ink": dict(image["box"]), "inner": dict(image["box"])}]
        self.assertTrue(any("clips its figure" in p for p in build_v4._geometry_problems([m])))

    def test_the_saved_pptx_is_held_to_the_same_columns(self):
        from xml.etree import ElementTree as ET

        from v4.layouts import focus_boxes
        from v4.tokens import ASIDE_SHAPE_NAME, BODY_BOTTOM, BODY_TOP, EMU_PT

        def slide(*shapes):
            body = "".join(
                f'<p:sp><p:nvSpPr><p:cNvPr id="{i}" name="{name}"/></p:nvSpPr><p:spPr><a:xfrm>'
                f'<a:off x="{round(x * EMU_PT)}" y="{round(y * EMU_PT)}"/>'
                f'<a:ext cx="{round(w * EMU_PT)}" cy="{round(h * EMU_PT)}"/></a:xfrm></p:spPr></p:sp>'
                for i, (name, (x, y, w, h)) in enumerate(shapes))
            return verify._fit_problems(ET.fromstring(
                '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                f'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">{body}</p:sld>'))

        figure, aside = focus_boxes(BODY_TOP, BODY_BOTTOM - BODY_TOP)
        self.assertEqual(slide(("Figure", figure), (ASIDE_SHAPE_NAME, aside)), [])
        x, y, w, h = aside
        for words, shapes in {
                "outside the body": (("Figure", figure), (ASIDE_SHAPE_NAME, (x, y, w, h + 9))),
                "beside the aside": (("Figure", (figure[0], y, figure[2] + 9, h)), (ASIDE_SHAPE_NAME, aside)),
                "outside the body 93-502": (("Figure", (figure[0], y, figure[2], h + 9)), (ASIDE_SHAPE_NAME, aside)),
                "aside spans": (("Figure", figure), (ASIDE_SHAPE_NAME, (x + 9, y, w, h)))}.items():
            with self.subTest(words=words):
                self.assertIn(words, " | ".join(slide(*shapes)))
        # Under every other layout the prose still belongs below the figure.
        self.assertIn("above prose", " ".join(slide(("Figure", figure), ("v4-prose", (24, 400, 912, 102)))))


class ImageResolutionTests(VisualCase):
    def report(self, box: tuple, size: tuple = (1200, 600), **changes):
        self.png(*size, **changes)
        deck = load_manifest(self.visual(IMAGE).write())
        image = {"complete": True, "naturalWidth": size[0], "naturalHeight": size[1],
                 "box": {"l": 0.0, "t": 0.0, "r": box[0], "b": box[1]}}
        image.update(changes.pop("image", {}))
        return build_v4._image_report([{"id": "s01", "panels": [{"images": [image]}]}], deck.slides)

    def test_measurements_must_cover_all_slides_and_panels(self):
        self.png(12, 6)
        deck = load_manifest(self.visual(IMAGE, IMAGE, layout="split", bullets=["Compare runs."]).write())
        for measured in ([], [{"id": "s01", "panels": []}], [{"id": "s01", "panels": [{}]}],
                         [{"id": "s02", "panels": [{}, {}]}], [{"id": "s01", "panels": [{}, {}]}]):
            with self.subTest(measured=measured), self.assertRaises(build_v4.Rejected):
                build_v4._image_report(measured, deck.slides)

    def test_degenerate_placement_and_bad_png_crop_raise_rejected(self):
        for box, changes in (((0, 544), {}), ((800, 0), {}), ((800, 544), {"crop_size_pt": [3]}),
                             ((800, 544), {"crop_size_pt": [0, 1]})):
            with self.subTest(box=box, changes=changes), self.assertRaises(build_v4.Rejected):
                self.report(box, source_kind="png", **changes)
        _, (record,) = self.report((800, 544), source_kind="png", est_min_text_pt=8)
        self.assertIsNone(record["placed_text_pt"])
        _, (record,) = self.report((800, 544), est_min_text_pt=4, bbox_pt=[0, 0, 100, 100], crop_size_pt=[100, 100])
        self.assertEqual(record["placed_text_pt"], 12)

    def test_ppi_boundary_does_not_round_a_failure_to_the_floor(self):
        for target, level in ((120, "WARN"), (150, "PASS"), (119.997, "FAIL")):
            problems, (record,) = self.report((962 * 96 / target, 544), size=(962, 600))
            self.assertEqual(record["level"], level)
            self.assertAlmostEqual(record["effective_ppi"], target, places=5)
            if problems:
                self.assertIn("119.997 PPI", problems[0])
            self.assertEqual(bool(problems), level == "FAIL")

    def test_resolution_is_judged_on_the_fitted_picture(self):
        # 96 stage pixels are one inch: 1200 px over 960 px is 120 PPI, whatever the height of the box.
        for width, level in ((960.0, "WARN"), (961.0, "FAIL"), (768.0, "PASS"), (769.0, "WARN")):
            for height in (width / 2, 5000.0):
                with self.subTest(width=width, height=height):
                    problems, (record,) = self.report((width, height))
                    self.assertEqual(record["level"], level)
                    self.assertAlmostEqual(record["effective_ppi"], 1200 * 96 / width, places=1)
                    self.assertEqual(bool(problems), level == "FAIL")
        problems, (record,) = self.report((5000.0, 400.0))
        self.assertEqual((problems, record["effective_ppi"], record["placed_pt"]), ([], 144.0, [600.0, 300.0]))

    def test_text_in_the_picture_is_scaled_with_it_or_reported_unmeasured(self):
        crop = {"bbox_pt": [0, 0, 200, 100], "crop_size_pt": [200, 100]}
        self.assertEqual(self.report((800.0, 400.0), est_min_text_pt=4, **crop)[1][0]["placed_text_pt"], 12)
        self.assertIsNone(self.report((800.0, 400.0), **crop)[1][0]["placed_text_pt"])

    def test_a_picture_the_browser_did_not_decode_is_refused(self):
        self.png(12, 6)
        deck = load_manifest(self.visual(IMAGE).write())
        box = {"l": 0.0, "t": 0.0, "r": 8.0, "b": 4.0}
        for image in ([], [{"complete": False, "naturalWidth": 12, "naturalHeight": 6, "box": box}],
                      [{"complete": True, "naturalWidth": 0, "naturalHeight": 0, "box": box}],
                      [{"complete": True, "naturalWidth": 6, "naturalHeight": 12, "box": box}]):
            with self.subTest(image=image):
                problems, records = build_v4._image_report([{"id": "s01", "panels": [{"images": image}]}], deck.slides)
                self.assertIn("did not decode", problems[0])
                self.assertEqual(records, [])


class AuditReceiptTests(VisualCase):
    def build(self, fx: Fixture, *extra: str) -> tuple[int, str, dict | None]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = self.cli("--manifest", str(fx.write()), "--out-dir", str(self.out), "--stage", "a2", *extra)
        receipt = self.out / "receipt.json"
        return code, err.getvalue(), json.loads(receipt.read_text()) if receipt.exists() else None

    def test_the_audit_is_recorded_beside_the_checks(self):
        code, err, receipt = self.build(self.visual(CHART, role="result"))
        self.assertEqual(code, 0, err)
        self.assertIn("visual_contract applied", err)
        self.assertEqual(receipt["audit"]["visual_contract"], 1)
        self.assertEqual(receipt["audit"]["metrics"]["slides"]["s01"]["ref_coverage"], 1)
        self.assertNotIn("audit", receipt["checks"])
        self.assertTrue(all(value == "PASS" for value in receipt["checks"].values()))

    def test_an_ordinary_v2_deck_keeps_its_receipt_and_only_hears_the_advice(self):
        fx = self.visual({"kind": "svg", "path": "fig.svg"}, layout="wide", contract=None,
                         bullets=["This sentence about the band is " + "very " * 60 + "long."])
        fx.manifest["visual_contrct"] = 1  # a typo must not look like the contract
        code, err, receipt = self.build(fx)
        self.assertEqual(code, 0, err)
        self.assertIn("visual_contract not applied", err)
        self.assertRegex(err, "s01: .*WARN prose_words")
        self.assertEqual(set(receipt), {"schema", "stage", "deck_id", "prototype_slide", "manifest_sha256", "sources",
                                        "slides", "output_sha256", "checks", "equations"})
        fx.manifest["schema"] = "research-ppt-v4/1"
        self.assertEqual(self.build(fx)[1], "")

    def test_each_opt_in_field_alone_puts_the_audit_in_the_receipt(self):
        svg = {"kind": "svg", "path": "fig.svg"}
        for item, changes in ((svg, {"role": "result"}), (svg, {"table_reason": "Lookup"}),
                              (svg, {"exempt": [{"rule": "diagram", "reason": "Proof"}]}),
                              (dict(svg, value_refs=["rmsd_mean"]), {})):
            fx = self.visual(item, layout="wide", contract=None, bullets=["The error falls with damping."], **changes)
            with self.subTest(changes=changes):
                self.assertIn("audit", self.build(fx)[2])

    def test_a_failed_audit_writes_nothing_and_a_reason_is_shown(self):
        prose = ["word " * 30 + "end"]
        code, err, receipt = self.build(self.visual(CHART, bullets=prose))
        self.assertEqual((code, receipt), (2, None))
        self.assertIn("max_bullet_words", err)
        self.assertFalse(self.out.exists())
        fx = self.visual(CHART, bullets=prose, exempt=[{"rule": "max_bullet_words", "reason": "Formal definition"}])
        code, err, receipt = self.build(fx)
        self.assertEqual(code, 0, err)
        self.assertIn("Formal definition", err)
        self.assertIn("Formal definition", [f["exempt_reason"] for f in receipt["audit"]["findings"]])

    def test_an_unmeasured_picture_is_announced(self):
        self.png(1300, 930)
        code, err, receipt = self.build(self.visual(IMAGE))
        self.assertEqual(code, 0, err)
        self.assertIn("image resolution not measured", err)
        self.assertNotIn("images", receipt["audit"])

    def test_a_failure_on_a_later_slide_is_reported_before_anyone_approves(self):
        fx = self.visual(CHART)
        fx.manifest["slides"].append(dict(fx.manifest["slides"][0], id="s02", bullets=["word " * 30 + "end"]))
        code, err, _ = self.build(fx)
        self.assertEqual(code, 2)
        self.assertIn("s02", err)


FRAMES = [
    {"id": "intro", "title": "Damping and the sampled band", "layout": "cover", "subtitle": "What a replica gains",
     "meta": "Group meeting", "notes_ko": "표지를 소개한다."},
    {"id": "part-two", "title": "How damping acts", "layout": "section", "section": {"number": "2", "name": "Method"},
     "lead": "From the update rule to the band", "notes_ko": "방법 절을 연다."},
    {"id": "wrap-up", "title": "Damping widens the band", "layout": "conclusion",
     "section": {"number": "4", "name": "Conclusion"}, "supported": ["The mean error falls.", "The band widens."],
     "limits": ["One system was tested."], "next_decision": "Repeat the runs on a second system.",
     "notes_ko": "결론을 정리한다."}]
LONG_TITLE = "Stochastic sampling corrects accumulated discretization error only when the noise level stays bounded"


class V3Case(VisualCase):
    """A /3 deck: the editorial theme, standalone frames and the generalised invariants."""

    def v3(self, *canvas, frames=(), layout="wide", bullets=("The error falls with damping.",), **slide) -> Fixture:
        fx = self.visual(*(canvas or ({"kind": "svg", "path": "fig.svg"},)), layout=layout, bullets=list(bullets),
                         contract=None, **slide)
        fx.manifest["schema"] = "research-ppt-v4/3"
        fx.manifest["slides"] += copy.deepcopy(list(frames))
        fx.write()
        return fx

    def problems(self, fx: Fixture) -> list[str]:
        deck, html = self.rendered(fx)
        return verify.check_all(html, deck, deck.slides)[1]


class V3RenderTests(V3Case):
    def test_an_editorial_deck_passes_every_gate_with_the_generated_stylesheet_alone(self):
        deck, html = self.rendered(self.v3(frames=FRAMES))
        checks, problems = verify.check_all(html, deck, deck.slides)
        self.assertEqual(problems, [])
        self.assertEqual(set(checks.values()), {"PASS"})
        self.assertIn("<style>" + (ASSETS / "shell_v3.css").read_text("utf-8") + "</style>", html)
        self.assertNotIn("title-band", html)
        self.assertIn('<header class="slide-header"><div class="slide-kicker"><div class="section-number">1</div>'
                      '<div class="section-separator"></div><div class="section-name">Method</div></div>'
                      '<h1 class="slide-title">', html)
        for name in ("cover", "section", "conclusion"):
            self.assertEqual(html.count(f'" data-archetype="{name}">'), 1)
        for text in ("What a replica gains", "Group meeting", "From the update rule to the band", "The band widens.",
                     "One system was tested.", "Repeat the runs on a second system."):
            self.assertEqual(html.count(text), 1, text)
        self.assertIn('<p class="frame-number">2</p>', html)

    def test_a_frame_shows_its_bullets_and_escapes_its_text(self):
        cover = dict(FRAMES[0], subtitle="A <b>& c", bullets=["This line stays on the cover."])
        deck, html = self.rendered(self.v3(frames=[cover]))
        self.assertIn("A &lt;b&gt;&amp; c", html)
        self.assertIn("<li>This line stays on the cover.</li>", html)
        self.assertEqual(verify.check_all(html, deck, deck.slides)[1], [])

    def test_the_stylesheet_and_the_header_are_closed(self):
        deck, html = self.rendered(self.v3(frames=FRAMES))
        for words, doc in {
                "stylesheet": html.replace("--font-size-title: 37.33px", "--font-size-title: 30px"),
                "extra": html.replace("</style>", ".slide-title{color:#ff0000}</style>"),
                "header": html.replace('<div class="accent-rule"></div></header>', "</header>", 1),
                "band": html.replace('<header class="slide-header">', '<header class="slide-header title-band">', 1)}.items():
            with self.subTest(words=words):
                self.assertNotEqual(doc, html)
                self.assertTrue({"R-token", "R-header"} & {
                    rule for rule, state in verify.check_all(doc, deck, deck.slides)[0].items() if state == "FAIL"})


class InvarianceTests(V3Case):
    """I1: an internal identifier may be renamed at will without changing one visible character."""

    def full(self) -> Fixture:
        self.png(8, 6)
        fx = self.v3(CHART, TABLE, layout="split", frames=FRAMES,
                     bullets=[{"text": "The error falls with damping.", "ref": "panel-1"}])
        fx.manifest["slides"].append(dict(fx.manifest["slides"][0], id="s09", layout="wide", canvas=[IMAGE]))
        return fx

    def test_renaming_every_identifier_changes_nothing_the_reader_sees(self):
        deck = load_manifest(self.full().write())
        self.assertEqual(verify.check_id_invariance(deck, deck.slides, render_deck), [])

    def test_any_identifier_that_reaches_the_reader_is_caught(self):
        deck = load_manifest(self.full().write())
        asset = next(iter(deck.assets))
        leaks = {"slide id": lambda d, s: s[0].id, "deck id": lambda d, s: d.deck_id,
                 "value key": lambda d, s: s[0].value_keys[0], "source": lambda d, s: next(iter(d.sources)),
                 "reference": lambda d, s: s[0].bullet_refs[0], "asset": lambda d, s: next(iter(d.assets)),
                 "table key": lambda d, s: s[0].items[1].rows[0][1]["value"],
                 "chart key": lambda d, s: s[0].items[0].series[0]["points"][0]["key"],
                 "picture": lambda d, s: s[-1].items[0].path}
        self.assertTrue(asset)
        for name, pick in leaks.items():
            for spot in ("</li>", '" id="deck-root">'):
                def leaky(d, s, pick=pick, spot=spot):
                    html = render_deck(d, s)
                    if spot == "</li>":
                        return html.replace("</li>", f" {pick(d, s)}</li>", 1)
                    return html.replace('<div id="deck-root">', f'<div id="deck-root" title="{pick(d, s)}">')
                with self.subTest(name=name, spot=spot):
                    self.assertTrue(verify.check_id_invariance(deck, deck.slides, leaky))

    def test_a_key_the_chart_generator_draws_is_caught(self):
        from v4 import manifest as manifest_module

        real = verify.render_chart

        def leaky(spec, displays, **kwargs):
            svg, keys = real(spec, displays, **kwargs)
            return svg.replace(b"Mean error by run", spec["series"][0]["points"][0]["key"].encode()), keys

        fx = self.v3(layout="focus")
        fx.manifest["values"]["spread"] = dict(fx.manifest["values"]["rmsd_mean"])  # a key spelled like any word
        points = [dict(CHART["series"][0]["points"][0], key="spread"), CHART["series"][0]["points"][1]]
        fx.manifest["slides"][0]["canvas"] = [dict(CHART, series=[dict(CHART["series"][0], points=points)])]
        deck, html = self.rendered(fx)
        self.assertEqual(verify.check_id_invariance(deck, deck.slides, render_deck), [])
        with mock.patch.object(manifest_module, "render_chart", leaky), mock.patch.object(verify, "render_chart", leaky):
            deck, html = self.rendered(fx)
            self.assertIn(">spread<", html)
            self.assertEqual(verify.check_all(html, deck, deck.slides)[1], [])  # no static gate can tell it from prose
            self.assertIn("'spread' became", verify.check_id_invariance(deck, deck.slides, render_deck)[0])

    def test_the_renamed_deck_is_held_to_its_own_values(self):
        deck = load_manifest(self.full().write())

        def stale(d, s):  # draws the first deck's chart whatever deck it is given
            return render_deck(d, s).replace(s[0].canvas[0], deck.slides[0].canvas[0].replace(">1.23 Å<", ">9.99 Å<"))
        self.assertTrue(any("panel-1" in p for p in verify.check_id_invariance(deck, deck.slides, stale)))

    def test_a_build_with_a_leak_exits_2(self):
        manifest = self.v3().write()
        real = build_v4.render_deck
        with mock.patch.object(build_v4, "render_deck",
                               side_effect=lambda d, s: real(d, s).replace("</li>", f" {s[0].id}x</li>", 1)), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2"), 2)
        self.assertIn("identifier", err.getvalue())
        self.assertFalse(self.out.exists())

    def test_a_clean_build_records_the_check_and_the_contract(self):
        manifest = self.v3().write()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.cli("--manifest", str(manifest), "--out-dir", str(self.out), "--stage", "a2"), 0)
        receipt = json.loads((self.out / "receipt.json").read_text())
        self.assertEqual((receipt["checks"]["id_invariance"], receipt["audit"]["visual_contract"]), ("PASS", 1))


class DisplayTextTests(V3Case):
    """I3 and the word policy: what may not be written on a slide, and what only looks like it."""

    TEXT = '<text x="10" y="40" font-size="15">{}</text></svg>'

    def table(self, *cells) -> dict:
        return {"kind": "table", "columns": ["Run", "Score"], "rows": [list(cells)]}

    def test_names_ratios_and_math_are_not_internal_identifiers(self):
        for text in ("CIFAR-10 reaches an FID of 2.48/3.11 here.", "ImageNet-64 and ResNet-50 agree on 3/5 seeds.",
                     "The PI-1 and Top-1 scores are 1.88/1.86 here.", "CIFAR-100 and CASP-16 and SHA-256 are names.",
                     "The gain and/or loss stays small.", r"The term $S_{churn}$ sets the added noise.",
                     r"The value $S_\mathrm{churn}$ stays fixed.", r"The value $S_\text{churn}$ stays fixed."):
            with self.subTest(text=text):
                self.assertEqual(self.problems(self.v3(bullets=[text])), [])
        (self.deck_dir / "fig.svg").write_text(SVG)
        fx = self.v3({"kind": "math", "tex": r"S_{churn} = 40", "caption": "Noise added per step"},
                     self.table("CIFAR-10", "2.48/3.11"), layout="split")
        self.assertEqual(self.problems(fx), [])
        for schema, text in (("research-ppt-v4/1", "CIFAR-10 reaches 2.48/3.11 here."),
                             ("research-ppt-v4/2", "CIFAR-10 reaches 2.48/3.11 here.")):
            fx = self.fixture(bullets=[text])
            fx.manifest["schema"] = schema
            self.assertEqual(self.problems(fx), [], schema)

    def test_paths_and_tickets_are_still_refused(self):
        for text in ("See runs/fid.json for it.", "See /data/runs for it.", "See ~/runs for it.", "See ./runs for it.",
                     "See ../runs/a for it.", "See a/b/c.py for it.", "See CR-1545 for it.", "See PR-154 for it.",
                     "See ticket AB-12 for it.", "See seq 12 for it."):
            with self.subTest(text=text):
                self.assertTrue(any("R-face" in p for p in self.problems(self.v3(bullets=[text]))))

    def test_an_internal_key_typed_into_any_visible_place_is_refused(self):
        for over in ({"title": "Error for s01 falls"}, {"bullets": ["The key rmsd_mean falls here."]},
                     {"section": {"number": "1", "name": "From S1"}}, {"bullets": ["Look at panel-1 first."]}):
            with self.subTest(over=over):
                self.assertTrue(any("R-id" in p for p in self.problems(self.v3(**over))), over)
        self.assertTrue(any("R-id" in p for p in self.problems(
            self.v3(self.table("rmsd_mean", "1"), layout="dense_table"))))
        (self.deck_dir / "fig.svg").write_text(SVG)
        (self.deck_dir / "note.svg").write_text(SVG.replace("</svg>", self.TEXT.format("slide s01")))
        self.assertTrue(any("R-id" in p for p in self.problems(self.v3({"kind": "svg", "path": "note.svg"}))))
        # An id that is an ordinary word says nothing about where it came from; only renaming it can tell.
        self.assertEqual(self.problems(self.v3(id="damping", bullets=["More damping lowers the error."])), [])

    def test_banned_words_and_placeholders_are_refused_wherever_they_are_written(self):
        svg = {"kind": "svg", "path": "note.svg"}
        places = {
            "title": lambda w: self.v3(title=f"Why {w} helps"), "bullet": lambda w: self.v3(bullets=[f"The {w} helps."]),
            "section": lambda w: self.v3(section={"number": "1", "name": w}),
            "table": lambda w: self.v3(self.table(w, "1"), layout="dense_table"),
            "header": lambda w: self.v3({"kind": "table", "columns": [w], "rows": [["1"]]}, layout="dense_table"),
            "caption": lambda w: self.v3({"kind": "math", "tex": "x", "caption": f"The {w} term"}),
            "chart": lambda w: self.v3(dict(CHART, title=f"Effect of {w}")),
            "cover": lambda w: self.v3(frames=[dict(FRAMES[0], subtitle=f"On {w}")]),
            "limits": lambda w: self.v3(frames=[dict(FRAMES[2], limits=[f"The {w} is fixed."])]),
            "svg": lambda w: self.v3(svg)}
        for word in ("churn", "Churn", "churning", "[FILL]", "TODO", "TBD"):
            for place, make in places.items():
                (self.deck_dir / "note.svg").write_text(SVG.replace("</svg>", self.TEXT.format(f"The {word} level")))
                with self.subTest(word=word, place=place):
                    self.assertTrue(any("R-policy" in p for p in self.problems(make(word))))
        fx = self.v3()
        fx.manifest["title"] = "All about churn"
        self.assertTrue(any("R-policy" in p for p in self.problems(fx)))

    def test_the_math_exemption_covers_symbols_only(self):
        for tex, bad in ((r"S_{churn}", False), (r"S_\text{churn}", False), (r"x_\text{more churn}", True),
                         (r"\text{TODO}", True), (r"\mathrm{TBD}", True), ("TODO", True), (r"x + [FILL]", True)):
            for place, fx in (("bullet", self.v3(bullets=[f"The term ${tex}$ is set here."])),
                              ("panel", self.v3({"kind": "math", "tex": tex, "caption": "One term"}))):
                with self.subTest(tex=tex, place=place):
                    self.assertEqual(any("R-policy" in p for p in self.problems(fx)), bad)

    def test_a_figure_label_is_read_as_it_is_drawn(self):
        for label, bad in (('The chu<tspan fill="#000000">rn</tspan> level', True),
                           ('<tspan x="10">noise</tspan><tspan x="10" dy="18">churn</tspan>', True),
                           ('S<tspan dy="4">churn</tspan>', False)):
            (self.deck_dir / "note.svg").write_text(SVG.replace("</svg>", self.TEXT.format(label)))
            with self.subTest(label=label):
                found = self.problems(self.v3({"kind": "svg", "path": "note.svg"}))
                self.assertEqual(any("R-policy" in p for p in found), bad, found)

    def test_markup_in_frame_text_is_refused_instead_of_shown(self):
        for text in ("The $x$ term", "The **key** term"):
            with self.subTest(text=text):
                self.assertTrue(self.problems(self.v3(frames=[dict(FRAMES[1], lead=text)])))

    def test_the_policy_binds_only_v3(self):
        for schema in ("research-ppt-v4/1", "research-ppt-v4/2"):
            fx = self.fixture(bullets=["The churn stays as it was published."])
            fx.manifest["schema"] = schema
            self.assertEqual(self.problems(fx), [], schema)


class V3GeometryTests(V3Case):
    """The measured half of /3: the title's line count, the frames and the picture text floor."""

    def measurement(self, **over) -> dict:
        m = GeometryTests.measurement(self, sep=None, band={"t": 26.7, "b": 112.6, "l": 48.0, "r": 1232.0},
                                      num=None, name=None, titleLines=1, overflow=0, parts=[], cut=[],
                                      canvas={"t": 134.0, "b": 547.8, "l": 48.0, "r": 1232.0},
                                      prose={"t": 579.8, "b": 660.0, "l": 48.0, "r": 1232.0},
                                      ul={"t": 579.8, "b": 660.0, "l": 76.0, "r": 1232.0},
                                      page={"t": 686.7, "b": 701.3, "l": 1220.0, "r": 1232.0})
        for panel, (left, right) in zip(m["panels"], ((48.0, 624.0), (656.0, 1232.0))):
            for box in (panel["box"], panel["ink"], *panel["svgs"]):
                box.update(t=134.0, b=547.8, l=left, r=right)
        m.update(over)
        return m

    def frame(self, **over) -> dict:
        return {"id": "intro", "layout": "cover", "width": 1280.0, "svgs": [], "panels": [], "sep": None, "band": None,
                "num": None, "name": None, "canvas": None, "prose": None, "ul": None, "titleLines": 1, "overflow": 0,
                "page": {"t": 686.7, "b": 701.3, "l": 1220.0, "r": 1232.0}, "proseScroll": 0, "proseClient": 0,
                "titleScroll": 600, "titleClient": 1184, "cut": [],
                "parts": [{"t": 200.0, "b": 500.0, "l": 48.0, "r": 1232.0}], **over}

    def test_well_formed_slides_and_frames_pass(self):
        both = [self.measurement(), self.measurement(titleLines=2), self.frame(), self.frame(titleLines=2)]
        self.assertEqual(build_v4._geometry_problems(both, v3=True), [])
        self.assertEqual(verify.r7_problems(both) + verify.r8_problems(both), [])
        verify.layout_notes(both)

    def test_each_defect_is_named(self):
        for words, slide in {
                "title takes 3 lines (max 2)": self.measurement(titleLines=3),
                "header to canvas": self.measurement(canvas={"t": 120.0, "b": 547.8, "l": 48.0, "r": 1232.0}),
                "canvas to prose": self.measurement(prose={"t": 560.0, "b": 660.0, "l": 48.0, "r": 1232.0}),
                "'Long' is cut 31.0px on the right": self.measurement(cut=[{"text": "Long", "side": "right", "by": 31.0}]),
                "runs past the slide": self.measurement(overflow=30)}.items():
            with self.subTest(words=words):
                self.assertTrue(any(words in p for p in build_v4._geometry_problems([slide], v3=True)))
        for words, over in {"title takes 4 lines": {"titleLines": 4}, "runs past the slide": {"overflow": 9},
                            "reaches": {"parts": [{"t": -4.0, "b": 690.0, "l": 48.0, "r": 1232.0}]}}.items():
            with self.subTest(frame=words):
                self.assertTrue(any(words in p for p in build_v4._geometry_problems([self.frame(**over)], v3=True)))

    def test_small_picture_text_fails_v3_and_only_warns_v2(self):
        crop = {"bbox_pt": [0, 0, 200, 100], "crop_size_pt": [200, 100]}
        for est, small in ((4 / 3, True), (9.37 / 3, True), (9.375 / 3, False)):  # 4.0, 9.37 and 9.375 pt as placed
            self.png(1200, 600, est_min_text_pt=est, **crop)
            image = {"complete": True, "naturalWidth": 1200, "naturalHeight": 600,
                     "box": {"l": 0.0, "t": 0.0, "r": 800.0, "b": 400.0}}
            measured = [{"id": "s01", "panels": [{"images": [image]}]}]
            slides = load_manifest(self.v3(IMAGE).write()).slides
            with self.subTest(est=est):
                self.assertEqual(build_v4._image_report(measured, slides)[0], [])
                problems, (record,) = build_v4._image_report(measured, slides, v3=True)
                self.assertEqual((bool(problems), record["level"] == "FAIL"), (small, small))
                if small:
                    self.assertIn("min 9.375", problems[0])

    def test_a_stated_reason_lets_small_picture_text_stand(self):
        from dataclasses import replace

        from v4.model import Exemption

        self.png(1200, 600, est_min_text_pt=1, bbox_pt=[0, 0, 200, 100], crop_size_pt=[200, 100])
        slide, = load_manifest(self.v3(IMAGE).write()).slides
        image = {"complete": True, "naturalWidth": 1200, "naturalHeight": 600,
                 "box": {"l": 0.0, "t": 0.0, "r": 800.0, "b": 400.0}}
        for rule, reason, passes in (("placed_text_pt", "Original labels", True), ("placed_text_pt", " ", False),
                                     ("diagram", "Other rule", False)):
            waived = replace(slide, exempt=(Exemption(rule, reason),))
            with self.subTest(rule=rule, reason=reason):
                problems, _ = build_v4._image_report([{"id": "s01", "panels": [{"images": [image]}]}], (waived,), v3=True)
                self.assertEqual(not problems, passes)


class PptxRoleTests(unittest.TestCase):
    """R-bold by role: headings are bold by design, and prose may still not be."""

    PROSE = "The pooled estimate holds when each seed is analysed on its own"

    def found(self, *shapes) -> list[str]:
        from test_pptx_gate import deck

        path = deck(*shapes)
        self.addCleanup(lambda: (path.unlink(), path.parent.rmdir()))
        return [v.rule for v in verify.lint_pptx(path).violations]

    def test_only_heading_roles_may_be_bold_throughout(self):
        from test_pptx_gate import run, shape

        for name in ("editorial-title", "editorial-kicker", "editorial-number", "editorial-heading", "cover-title",
                     "section-title", "section-index", "section-claim-title"):
            self.assertEqual(self.found(shape(name, run(self.PROSE, sz=2800, bold=True))), [], name)
        for name in ("v4-prose", "editorial-body", "supported", "subtitle-prose", "conclusion-uncertainty-decision"):
            self.assertEqual(self.found(shape(name, run(self.PROSE, bold=True))), ["R-bold"], name)

    def test_a_larger_first_line_heads_the_text_below_it(self):
        from test_pptx_gate import run, shape

        def block(head, size, *rest):
            lines = [run(head, sz=size, bold=True), *rest]
            return shape("conclusion-supported-claims", "@").replace("<a:p>@</a:p>", "".join(f"<a:p>{x}</a:p>" for x in lines))
        head, body = "Supported claims that link to slide two", run(self.PROSE)
        self.assertEqual(self.found(block(head, 2200, body)), [])
        for bad in (block(head, 2000, body), block(head, 2200), block(head + ".", 2200, body),
                    block(head, 2200, run(self.PROSE, bold=True)), block(self.PROSE, 2200, body)):
            self.assertIn("R-bold", self.found(bad))

    def test_small_editorial_labels_keep_their_own_floor(self):
        from test_pptx_gate import run, shape

        for name, text in itertools.product(("cover-meta", "v3-math-caption"), (self.PROSE, "Group meeting", "Loss")):
            with self.subTest(name=name, text=text):  # however short, they are judged: nothing else would
                self.assertEqual(self.found(shape(name, run(text, sz=1300))), [])
                self.assertEqual(self.found(shape(name, run(text, sz=1200))), ["R-size"])
                self.assertEqual(self.found(shape(name, run(text, sz=1300, bold=True))), ["R-bold"])
        for name in ("cover-subtitle", "v4-math-caption", "v4-prose"):
            self.assertEqual(self.found(shape(name, run(self.PROSE, sz=1300))), ["R-size"], name)

    def test_an_editorial_slide_is_fitted_to_the_v3_columns(self):
        from test_pptx_gate import placed, run

        def at(name, x, y, w, h):
            return placed(name, y, y + h, run("x")).replace('<a:off x="0"', f'<a:off x="{round(x * 12700)}"').replace(
                'cx="100"', f'cx="{round(w * 12700)}"')
        head = (at("editorial-title", 36, 42, 888, 64.4), at("editorial-rule-lead", 36, 114.4, 66, 2.25))
        canvas, aside = at("Figure", 36, 132.65, 561.6, 300), at("v4-aside", 621.6, 132.65, 302.4, 369.35)
        self.assertEqual(self.found(*head, canvas, aside), [])
        heading = at("editorial-heading", 36, 440, 400, 30)  # a heading inside the body is no part of the header
        self.assertEqual(self.found(*head, canvas, heading, aside), [])
        self.assertEqual(self.found(*head, canvas, at("v4-aside", 625.2, 132.65, 310.8, 369.35)), ["R-fit"])
        self.assertEqual(self.found(canvas, aside), ["R-fit"])  # without the editorial title, the /2 columns hold


@unittest.skipUnless(importlib.util.find_spec("playwright"), "playwright not installed")
class V3BrowserTests(V3Case):
    """The editorial deck in a real Chromium."""

    def check(self, fx: Fixture) -> None:
        deck, html = self.rendered(fx)
        path = self.root / "deck.html"
        path.write_text(html, encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            build_v4._browser_check(path, len(deck.slides), True, slides=deck.slides, v3=deck.is_v3)

    def test_every_layout_and_frame_passes_with_one_and_two_title_lines(self):
        self.png(1300, 930)
        sizes = {"wide": (1184, 360), "split": (576, 360), "split_60_40": (691, 360), "algo_grid": (576, 330),
                 "stack": (1184, 180), "focus": (749, 440)}
        fx = self.v3(frames=FRAMES)
        base = fx.manifest["slides"][0]
        slides = []
        for layout, size in sizes.items():
            (self.deck_dir / f"{layout}.svg").write_text(panel_svg(*size))
            slots = 1 if layout in ("wide", "focus") else 2
            for title in ("Damping widens the band", LONG_TITLE[:86]):
                slides.append(dict(base, id=f"x{len(slides)}", layout=layout, title=title,
                                   canvas=[{"kind": "svg", "path": f"{layout}.svg"}] * slots))
                if layout == "split_60_40":
                    slides[-1]["canvas"][1] = TABLE
        slides.append(dict(base, id="x90", layout="dense_table", canvas=[TABLE]))
        slides.append(dict(base, id="x91", layout="focus", canvas=[IMAGE]))
        fx.manifest["slides"] = slides + fx.manifest["slides"][1:]
        self.check(fx)

    def test_a_third_title_line_is_refused(self):
        (self.deck_dir / "wide.svg").write_text(panel_svg(1184, 330))
        with self.assertRaises(build_v4.Rejected) as caught:
            self.check(self.v3({"kind": "svg", "path": "wide.svg"}, title=LONG_TITLE + " across every tested condition"))
        self.assertIn("title takes 3 lines (max 2)", str(caught.exception))

    def test_text_cut_by_its_slide_or_panel_is_refused_in_one_launch(self):
        (self.deck_dir / "wide.svg").write_text(panel_svg(1184, 330))
        svg, word = {"kind": "svg", "path": "wide.svg"}, "Unbreakable" * 9
        rows = [[f"Run {i}", "1.0"] for i in range(40)]
        tall = {"kind": "table", "columns": ["Run", "Score"], "rows": rows}
        broad = {"kind": "table", "columns": ["Run", "Score"], "rows": [[word, "1.0"]]}
        equation = {"kind": "math", "tex": " + ".join(["x_{max}"] * 24), "caption": "Too many terms"}
        fx = self.v3(svg, frames=FRAMES)
        base = fx.manifest["slides"][0]
        cases = {"k1": dict(base, bullets=[f"The {word} falls."]), "k2": dict(base, layout="dense_table", canvas=[tall]),
                 "k3": dict(base, layout="split", canvas=[broad, TABLE]), "k4": dict(base, canvas=[equation]),
                 "k5": dict(FRAMES[0], subtitle=word), "k6": dict(FRAMES[2], supported=[word])}
        fine = {"ok1": dict(base, layout="dense_table", canvas=[dict(tall, rows=rows[:6])]),
                "ok2": dict(base, canvas=[dict(equation, tex=r"\frac{x_{max}}{\sum x}")])}
        fx.manifest["slides"] = [dict(slide, id=sid) for sid, slide in {**cases, **fine}.items()]
        with self.assertRaises(build_v4.Rejected) as caught:
            self.check(fx)
        lines = str(caught.exception).splitlines()[1:]
        for sid in cases:
            with self.subTest(slide=sid):
                self.assertTrue(any(line.strip().startswith(f"{sid}: ") and " is cut " in line for line in lines), lines)
        self.assertFalse([line for line in lines if line.strip().startswith("ok")])

    def test_a_tiny_crop_is_refused(self):
        self.png(1300, 930, est_min_text_pt=4, bbox_pt=[0, 0, 650, 465], crop_size_pt=[650, 465])
        with self.assertRaises(build_v4.Rejected) as caught:
            self.check(self.v3(IMAGE, layout="focus"))
        self.assertIn("pt as placed (min 9.375)", str(caught.exception))


@unittest.skipUnless(importlib.util.find_spec("playwright"), "playwright not installed")
class VisualBrowserTests(VisualCase):
    """The same opt-in slides through a real Chromium."""

    def picture(self, name: str) -> dict:
        return dict(IMAGE, path=f"{name}.png", recipe=f"{name}.json")

    def test_a_focus_picture_is_measured_and_recorded(self):
        self.png(1000, 715, est_min_text_pt=2, bbox_pt=[0, 0, 500, 357.5], crop_size_pt=[500, 357.5])
        code, err, receipt = AuditReceiptTests.build(self, self.visual(IMAGE), "--browser-check")
        self.assertEqual(code, 0, err)
        self.assertEqual(receipt["checks"]["browser"], "PASS")
        record, = receipt["audit"]["images"]
        self.assertEqual((record["slide"], record["panel"], record["path"], record["level"]),
                         ("s01", "panel-1", "plot.png", "WARN"))
        self.assertAlmostEqual(record["effective_ppi"], 1000 * 96 / (544 * 1000 / 715), delta=0.5)
        self.assertAlmostEqual(record["placed_text_pt"], 2 * 408 / 357.5, delta=0.05)
        self.assertIn("s01 panel-1: 126 PPI as placed, below 150", err)
        self.assertIn("smallest text about 2.3 pt", err)

    def test_every_opt_in_slide_passes_or_names_its_defect(self):
        for name, size in (("good", (1300, 930)), ("wide", (2400, 800)), ("pano", (2400, 600)), ("tall", (900, 1200)),
                           ("low", (640, 460))):
            self.png(*size, name)
        good, sentence = self.picture("good"), ["The error falls with damping."]
        long = [dict(LINKED[0], text="Damping lowers the mean error across every sampled replica we ran")] * 4
        slides = {
            "s01": ("focus", [CHART], LINKED, ""), "s02": ("focus", [CHART], long, ""),
            "s03": ("focus", [good], LINKED, ""),
            "s04": ("split", [CHART, good], sentence, ""), "s05": ("wide", [self.picture("wide")], sentence, ""),
            "s06": ("focus", [TABLE], LINKED, ""),
            "s07": ("focus", [self.picture("pano")], LINKED, "R7-d s07 panel 0"),
            "s08": ("focus", [self.picture("tall")], LINKED, "R8-a s08"),
            "s09": ("focus", [self.picture("low")], LINKED, "s09 panel-1: 81 PPI as placed (min 120)"),
            "s10": ("focus", [CHART], [dict(LINKED[0], text="Unbreakable" * 6)], "s10: prose is")}
        fx = self.visual(CHART)
        base = fx.manifest["slides"][0]
        fx.manifest["slides"] = [dict(base, id=sid, layout=layout, canvas=canvas, bullets=bullets)
                                 for sid, (layout, canvas, bullets, _) in slides.items()]
        deck, html = self.rendered(fx)
        path = self.root / "deck.html"
        path.write_text(html, encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(build_v4.Rejected) as caught:
            build_v4._browser_check(path, len(deck.slides), True, slides=deck.slides)
        lines = str(caught.exception).splitlines()[1:]
        for sid, (*_, defect) in slides.items():
            mine = [line for line in lines if sid in line]
            with self.subTest(slide=sid):
                self.assertEqual(bool(mine), bool(defect), mine)
                self.assertTrue(any(defect in line for line in mine) or not defect, mine)


if __name__ == "__main__":
    unittest.main()
