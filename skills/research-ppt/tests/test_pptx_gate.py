"""Tests for the finished-PPTX gate (v4.verify.lint_pptx): one clean slide, one mutation per rule."""

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parents[0] / "scripts"
for entry in (str(TESTS), str(SCRIPTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from v4 import verify  # noqa: E402

NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
PROSE = "The pooled estimate holds when each seed is analysed on its own"  # 12 words
FACE = "Helvetica Neue Light"


def run(text, sz=2000, face=FACE, bold=False):
    b = ' b="1"' if bold else ""
    return (f'<a:r><a:rPr lang="en-US" sz="{sz}"{b}><a:latin typeface="{face}"/></a:rPr>'
            f'<a:t>{text}</a:t></a:r>')


def shape(name, *runs):
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="{name}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr/><p:txBody><a:bodyPr/><a:p>{"".join(runs)}</a:p></p:txBody></p:sp>')


def placed(name, top, bottom, *runs):
    """A shape with a real xfrm, top and bottom in points."""
    emu = lambda pt: round(pt * 12700)  # noqa: E731
    return shape(name, *runs).replace(
        "<p:spPr/>", f'<p:spPr><a:xfrm><a:off x="0" y="{emu(top)}"/><a:ext cx="100" cy="{emu(bottom - top)}"/></a:xfrm></p:spPr>')


def cell(*runs):
    return f'<a:tc><a:txBody><a:bodyPr/><a:p>{"".join(runs)}</a:p></a:txBody></a:tc>'


def table(*cells):
    return f'<a:tbl><a:tr>{"".join(cells)}</a:tr></a:tbl>'


def deck(*shapes):
    xml = (f'<p:sld {NS}><p:cSld><p:spTree>{"".join(shapes)}</p:spTree></p:cSld></p:sld>')
    path = Path(tempfile.mkdtemp()) / "deck.pptx"
    with ZipFile(path, "w") as z:
        z.writestr("ppt/slides/slide1.xml", xml)
    return path


class PptxGateTests(unittest.TestCase):
    def rules(self, *shapes):
        path = deck(*shapes)
        self.addCleanup(lambda: (path.unlink(), path.parent.rmdir()))
        report = verify.lint_pptx(path)
        return sorted({v.rule for v in report.violations}), report

    def test_clean_slide_passes(self):
        rules, report = self.rules(
            shape("title-band", run("A short title", sz=2400)),
            shape("v1-prose", run(PROSE + " ", bold=False), run("key phrase here", bold=True)),
            shape("v1-math-caption", run("Equation one caption text goes on for many words", sz=1400)))
        self.assertEqual(rules, [])
        self.assertEqual((report.warnings, report.undetermined), ([], 0))

    def test_small_prose_is_r_size(self):
        self.assertEqual(self.rules(shape("v1-prose", run(PROSE, sz=1800)))[0], ["R-size"])

    def test_citation_is_exempt_from_size_only(self):
        cite = "Smith et al. report that the pooled estimate holds in each seed"
        self.assertEqual(self.rules(shape("v1-prose", run(cite, sz=1400)))[0], [])

    def test_prose_bold_is_r_bold(self):
        rules, _ = self.rules(shape("v1-prose", run(PROSE, bold=True)))
        self.assertEqual(rules, ["R-bold"])

    def test_bold_title_is_allowed(self):  # the templates set 28 pt bold titles; v4 titles stay regular elsewhere
        self.assertEqual(self.rules(shape("title-band", run("A short title", sz=2400, bold=True)))[0], [])

    def test_editorial_title_does_not_exempt_other_text_or_foreign_fonts(self):
        title = shape("editorial-title", run(PROSE, sz=2800, bold=True))
        self.assertEqual(self.rules(title)[0], [])
        self.assertEqual(self.rules(title, shape("next-decision", run(PROSE, bold=True)))[0], ["R-bold"])
        self.assertEqual(self.rules(shape("editorial-title", run(PROSE, sz=2800, face="Arial", bold=True)))[0],
                         ["R-font"])

    def test_unnamed_body_gets_the_prose_floor(self):
        self.assertEqual(self.rules(shape("Content Placeholder 2", run(PROSE, sz=1800)))[0], ["R-size"])

    def test_caption_name_gets_the_caption_floor(self):
        self.assertEqual(self.rules(shape("v1-math-caption", run(PROSE, sz=1400)))[0], [])

    def test_words_split_across_blank_runs_still_make_prose(self):
        spaced = [x for w in "one two three four five six seven".split() for x in (run(w, sz=1800), run(" ", sz=1800))]
        self.assertEqual(self.rules(shape("v1-prose", *spaced))[0], ["R-size"])

    def test_doi_matches_a_word_only(self):
        self.assertEqual(self.rules(shape("v1-prose", run("We are doing this work now for all seeds", sz=1400)))[0],
                         ["R-size"])
        self.assertEqual(self.rules(shape("v1-prose", run("See doi 10.1000/x for all the seeds here", sz=1400)))[0], [])

    def test_theme_face_is_undetermined_not_r_font(self):
        rules, report = self.rules(shape("v1-prose", run(PROSE, face="+mn-lt")))
        self.assertEqual((rules, report.undetermined, report.warnings), ([], 1, []))

    def test_too_many_slide_spans_is_r_bold(self):
        runs = lambda: [run("one two three four five six seven eight "), run("key", bold=True)]  # noqa: E731
        shapes = [shape(f"v{i}-prose", *runs(), run(" and then some more plain words")) for i in range(5)]
        self.assertEqual(self.rules(*shapes)[0], ["R-bold"])

    def test_geometry_in_bounds_passes(self):  # canvas ends exactly one bridge gap above prose: the measured deck minimum
        rules, _ = self.rules(placed("Figure::s1-fig1", 93, 360), placed("v4-prose", 384, 502, run(PROSE)))
        self.assertEqual(rules, [])

    def test_canvas_into_prose_gap_and_prose_past_body_are_r_fit(self):
        rules, report = self.rules(placed("Figure::s1-fig1", 93, 370), placed("v4-prose", 384, 502, run(PROSE)))
        self.assertEqual((rules, len(report.violations)), (["R-fit"], 1))
        rules, report = self.rules(placed("Figure::s1-fig1", 93, 300), placed("v4-prose", 384, 520, run(PROSE)))
        self.assertEqual((rules, len(report.violations)), (["R-fit"], 1))

    def test_foreign_face_is_r_font(self):
        self.assertEqual(self.rules(shape("v1-prose", run(PROSE, face="Times New Roman")))[0], ["R-font"])

    def test_short_table_cell_below_twelve_points_is_r_size(self):
        rules, report = self.rules(table(cell(run("3.81", sz=1100))))
        self.assertEqual(rules, ["R-size"])
        self.assertIn("11 pt below 12", report.violations[0].detail)

    def test_short_table_cell_at_twelve_points_passes(self):
        self.assertEqual(self.rules(table(cell(run("3.81", sz=1200)), cell(run("Count", sz=1200, bold=True))))[0], [])

    def test_table_cell_citation_and_untyped_size_stay_exempt(self):
        bare = '<a:r><a:rPr lang="en-US"/><a:t>3.81</a:t></a:r>'
        self.assertEqual(self.rules(table(cell(run("Smith et al. (2024)", sz=1100)), cell(bare)))[0], [])

    def test_prose_table_cell_keeps_the_caption_floor(self):
        self.assertEqual(self.rules(table(cell(run(PROSE, sz=1200))))[0], ["R-size"])

    def test_plain_path_is_r_face(self):
        text = PROSE + " in src/v4/verify.py now"
        self.assertEqual(self.rules(shape("v1-prose", run(text)))[0], ["R-face"])

    def test_untyped_run_is_undetermined_not_failed(self):
        bare = f'<a:r><a:rPr lang="en-US"/><a:t>{PROSE}</a:t></a:r>'
        rules, report = self.rules(shape("v1-prose", bare))
        self.assertEqual((rules, report.undetermined), ([], 1))

    def test_main_exit_codes(self):
        good, bad = deck(shape("v1-prose", run(PROSE))), deck(shape("v1-prose", run(PROSE, sz=1800)))
        self.addCleanup(lambda: [(p.unlink(), p.parent.rmdir()) for p in (good, bad)])
        self.assertEqual(verify.main([str(good)]), 0)
        self.assertEqual(verify.main([str(bad)]), 1)
        self.assertEqual(verify.main(["deck.html"]), 2)
        notzip = good.parent / "notzip.pptx"
        notzip.write_text("not a zip")
        self.addCleanup(notzip.unlink)
        self.assertEqual(verify.main([str(good.parent / "missing.pptx")]), 2)
        self.assertEqual(verify.main([str(notzip)]), 2)
        empty = good.parent / "empty.pptx"
        with ZipFile(empty, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
        self.addCleanup(empty.unlink)
        self.assertEqual(verify.main([str(empty)]), 2)  # zero slides is not a PASS
        broken = good.parent / "broken.pptx"
        with ZipFile(broken, "w") as z:
            z.writestr("ppt/slides/slide1.xml", "<p:sld")
        self.addCleanup(broken.unlink)
        self.assertEqual(verify.main([str(broken)]), 2)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(verify.main([str(bad), str(notzip), str(good)]), 2)  # 2 wins over 1
        self.assertIn(f"{good}: PASS", out.getvalue())  # a deck after the unreadable one is still judged

    def test_cli_without_site_packages(self):
        path = deck(placed("v4-prose", 384, 502, run(PROSE)))
        self.addCleanup(lambda: (path.unlink(), path.parent.rmdir()))
        result = subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "v4.verify", str(path)],
                                cwd=SCRIPTS, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"{path}: PASS", result.stdout)


if __name__ == "__main__":
    unittest.main()
