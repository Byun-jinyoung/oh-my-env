"""The v4/3 theme: one token source, one policy source, and the stylesheet generated from them."""

import copy
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from v4 import theme  # noqa: E402
from v4.layouts import LAYOUTS  # noqa: E402
from v4.tokens import LABEL_FLOOR_RATIO, TABLE_FLOOR_RATIO  # noqa: E402
from v4.verify import _css_rules  # noqa: E402

CSS = SKILL / "scripts/v4/shell_v3.css"


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.tokens, self.policy = theme.load_tokens(), theme.load_policy()

    def broken(self, edit, needle):
        tokens = copy.deepcopy(self.tokens)
        edit(tokens)
        errors = theme.validate_tokens(tokens)
        self.assertTrue(any(needle in e for e in errors), (needle, errors))
        with self.assertRaises(ValueError):
            theme.generate_shell_v3_css(tokens)

    def test_shipped_tokens_hold_the_contract(self):
        t = self.tokens
        self.assertEqual(theme.validate_tokens(t), [])
        self.assertEqual(t["chromatic_roles"], ["blue", "teal", "warm"])
        self.assertGreaterEqual(t["type"]["title_pt"] / t["type"]["body_pt"], 1.35)
        self.assertEqual((t["canvas"]["body_x_pt"], t["canvas"]["body_w_pt"]), (36, 888))
        self.assertEqual((t["header"]["title"]["max_lines"], t["header"]["title"]["shrink"]), (2, False))
        self.assertEqual(t["type"]["display_math_pt"], 28)

    def test_every_declared_text_pair_is_readable(self):
        colors = theme.colors(self.tokens)
        pairs = theme.text_pairs(self.tokens)
        self.assertEqual(len(pairs), 6 * 5 + 2)
        for fg, bg in pairs:
            with self.subTest(fg=fg, bg=bg):
                self.assertGreaterEqual(theme.contrast_ratio(colors[fg], colors[bg]), 4.5)

    def test_contrast_ratio_matches_wcag_reference_values(self):
        self.assertAlmostEqual(theme.contrast_ratio("#000000", "#FFFFFF"), 21.0)
        self.assertAlmostEqual(theme.contrast_ratio("#FFFFFF", "#ffffff"), 1.0)
        self.assertAlmostEqual(theme.contrast_ratio("#777777", "#FFFFFF"), 4.478, places=3)
        for bad in ("#FFF", "white", "#FFFFFF;}", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                theme.contrast_ratio(bad, "#FFFFFF")

    def test_a_broken_token_is_reported_and_never_rendered(self):
        for edit, needle in (
            (lambda t: t["palette"].update(blue="#8FB4E8"), "contrast"),
            (lambda t: t["palette"].update(blue="red;} body{"), "#RRGGBB"),
            (lambda t: t["type"].update(title_pt=26), "title/body"),
            (lambda t: t["chromatic_roles"].append("purple"), "chromatic"),
            (lambda t: t["palette"].update(purple="#653686"), "purple"),
            (lambda t: t["canvas"].update(body_w_pt=912), "body_w_pt"),
            (lambda t: t["type"].update(font_main="Arial"), "font_main"),
            (lambda t: t["header"]["title"].update(shrink=True), "shrink"),
            (lambda t: t["header"]["title"].update(color="teal_fill"), "teal_fill"),
            (lambda t: t["header"]["accent_rule"]["lead"].update(color="nope"), "nope"),
            (lambda t: t["text_pairs"][0]["text"].append("nope"), "nope"),
            (lambda t: t.pop("type"), "type"),
            (lambda t: t["type"].pop("caption_pt"), "caption_pt"),
            (lambda t: t["type"].update(body_pt="20"), "body_pt"),
        ):
            with self.subTest(needle=needle):
                self.broken(edit, needle)

    def test_shared_numbers_agree_with_the_v4_modules(self):
        sizes = self.tokens["type"]
        self.assertEqual((sizes["label_floor_ratio"], sizes["table_floor_ratio"]),
                         (LABEL_FLOOR_RATIO, TABLE_FLOOR_RATIO))
        layouts = self.tokens["layouts"]
        frames = {n for n, s in layouts.items() if s["kind"] == "frame"}
        self.assertEqual(frames, {"cover", "section", "conclusion"})
        self.assertEqual({n: s["slots"] for n, s in layouts.items()}, {n: s.slots for n, s in LAYOUTS.items()})
        self.assertEqual({n for n, s in LAYOUTS.items() if s.standalone}, frames)


class PolicyTests(unittest.TestCase):
    def test_shipped_policy_and_the_churn_pattern(self):
        policy = theme.load_policy()
        self.assertEqual(theme.validate_policy(policy), [])
        self.assertEqual(policy["internal_placeholders"], ["[FILL]", "TODO", "TBD"])
        (rule,) = policy["banned_terms"]
        self.assertTrue(rule["exempt_math_symbols"] and rule["exempt_source_images"])
        for text, hit in (("churn", True), ("more churning here", True), ("S_churn", False), ("S_{churn}", True)):
            with self.subTest(text=text):  # the braced TeX form is why the math exemption exists
                self.assertEqual(bool(re.search(rule["pattern"], text)), hit)

    def test_a_broken_policy_is_reported(self):
        for edit, needle in (
            (lambda p: p["banned_terms"][0].update(pattern="("), "pattern"),
            (lambda p: p["banned_terms"][0].update(pattern="\\\\bchurn"), "does not match"),
            (lambda p: p["banned_terms"][0].update(replacement="less churn"), "replacement"),
            (lambda p: p["banned_terms"][0].pop("exempt_math_symbols"), "exempt_math_symbols"),
            (lambda p: p.update(min_text_contrast=3), "min_text_contrast"),
            (lambda p: p.update(min_title_body_ratio=1.0), "min_title_body_ratio"),
            (lambda p: p.update(max_chromatic_roles_per_slide=4), "max_chromatic_roles_per_slide"),
            (lambda p: p.update(internal_placeholders=[""]), "internal_placeholders"),
            (lambda p: p.pop("font_family"), "font_family"),
        ):
            policy = copy.deepcopy(theme.load_policy())
            edit(policy)
            with self.subTest(needle=needle):
                errors = theme.validate_policy(policy)
                self.assertTrue(any(needle in e for e in errors), errors)


class StylesheetTests(unittest.TestCase):
    def setUp(self):
        self.css = CSS.read_text(encoding="utf-8")

    def test_the_file_is_exactly_what_the_tokens_generate(self):
        self.assertEqual(CSS.read_bytes(), theme.generate_shell_v3_css().encode("utf-8"))

    def test_a_token_edit_reaches_the_stylesheet(self):
        tokens = theme.load_tokens()
        tokens["palette"]["navy"] = "#102040"
        self.assertIn("--c-navy: #102040;", theme.generate_shell_v3_css(tokens))

    def test_colors_come_only_from_tokens_and_text_only_from_readable_ones(self):
        root, _, rules = self.css.partition("\n}\n")
        declared = dict(re.findall(r"--c-([\w-]+): (#[0-9A-F]{6});", root))
        self.assertEqual(declared, {k.replace("_", "-"): v for k, v in theme.colors(theme.load_tokens()).items()})
        self.assertEqual(re.findall(r"#[0-9A-Fa-f]{3,8}\b(?=[^{}]*;)", rules), [])
        readable = {fg.replace("_", "-") for fg, _ in theme.text_pairs(theme.load_tokens())}
        used = set(re.findall(r"(?<![-\w])color: var\(--c-([\w-]+)\)", rules))
        self.assertTrue(used)
        self.assertLessEqual(used, readable)

    def test_header_has_no_band_and_the_title_is_never_cut(self):
        self.assertNotIn("title-band", self.css)
        title = re.search(r"\n\.slide-title \{(.*?)\}", self.css, re.S).group(1)
        self.assertNotRegex(title, r"nowrap|ellipsis|hidden|line-clamp")
        self.assertIn("font-size: var(--font-size-title)", title)
        self.assertIn("--font-size-title: 37.33px;", self.css)

    def test_block_math_keeps_the_browser_math_layout(self):
        self.assertNotRegex(re.search(r'\nmath\[display="block"\] \{(.*?)\}', self.css).group(1), r"\bdisplay\s*:")

    def test_the_v4_css_gate_objects_only_to_bold(self):
        # R-bold becomes role-aware in a later unit; fonts, floors and boxes must already pass.
        self.assertLessEqual({v.rule for v in _css_rules(self.css, key_bold=True)}, {"R-bold"})


class ImportTests(unittest.TestCase):
    def test_imports_alone_on_the_bare_stdlib(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from v4 import theme; "
                "assert not theme.validate_tokens(theme.load_tokens()); theme.generate_shell_v3_css(); "
                "print(sorted(m for m in sys.modules if m.startswith('v4')))")
        done = subprocess.run([sys.executable, "-B", "-E", "-S", "-c", code, str(SKILL / "scripts")],
                              capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(json.loads(done.stdout.replace("'", '"')), ["v4", "v4.theme"])


if __name__ == "__main__":
    unittest.main()
