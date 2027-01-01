from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest
from lxml import etree

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import deck_layouts
import init_deck
from v4 import theme, verify

BASELINE = Path(__file__).resolve().parents[3] / "SecondBrain/ppt/research-ppt-header-template.pptx"
NS = {"p": init_deck.P_NS, "a": init_deck.A_NS, "r": init_deck.R_NS}


def test_build_template_pack_all_eight_layouts(tmp_path: Path) -> None:
    out = tmp_path / "pack.pptx"
    rc = init_deck.main(["--baseline", str(BASELINE), "--build-template-pack", "--out", str(out)])
    assert rc == 0
    assert out.is_file()
    report = verify.lint_pptx(out)
    assert (report.violations, report.warnings, report.undetermined) == ([], [], 0)

    with ZipFile(out, "r") as z:
        names = set(z.namelist())
        slides = sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
        notes = sorted(n for n in names if n.startswith("ppt/notesSlides/notesSlide") and n.endswith(".xml"))
        assert len(slides) == 8
        assert len(notes) == 8

        for s in slides:
            root = etree.fromstring(z.read(s))
            assert not root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='직사각형 8']]", namespaces=NS)
            assert root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='page-number']]//a:fld[@type='slidenum']", namespaces=NS)
            names = set(root.xpath(".//p:cNvPr/@name", namespaces=NS))
            assert "title-band" not in names
            if s in ("ppt/slides/slide1.xml", "ppt/slides/slide3.xml"):
                assert {"editorial-rule-lead", "editorial-rule-mid", "editorial-rule-rest"} <= names
                assert "cover-accent-0" not in names
            else:
                assert {"editorial-title", "editorial-kicker", "editorial-rule-lead",
                        "editorial-rule-mid", "editorial-rule-rest"} <= names
                for role, size in (("editorial-title", "2800"), ("editorial-kicker", "1300")):
                    props = root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name=$n]]//a:rPr", namespaces=NS, n=role)
                    assert props and all(p.get("b") == "1" and p.get("sz") == size for p in props)
            if s in ("ppt/slides/slide4.xml", "ppt/slides/slide6.xml", "ppt/slides/slide7.xml", "ppt/slides/slide8.xml"):
                assert not root.xpath(".//p:sp/p:spPr/a:ln/a:solidFill | .//p:sp[p:txBody]/p:spPr/a:solidFill",
                                      namespaces=NS)

        # Slide 2 must contain DAG edges and node boxes >= 20 pt claim text
        s2 = etree.fromstring(z.read("ppt/slides/slide2.xml"))
        assert len(s2.xpath(".//p:cxnSp", namespaces=NS)) == 5
        assert len(s2.xpath(".//p:sp[starts-with(p:nvSpPr/p:cNvPr/@name, 'dag-node-')]", namespaces=NS)) == 5

        # Slide 6 must contain native table
        s6 = etree.fromstring(z.read("ppt/slides/slide6.xml"))
        assert len(s6.xpath(".//a:tbl", namespaces=NS)) == 1

        # Slide 7 must contain equation-primary slot
        s7 = etree.fromstring(z.read("ppt/slides/slide7.xml"))
        assert len(s7.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='equation-primary']]", namespaces=NS)) == 1
        eq_props = s7.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='equation-primary']]//a:rPr", namespaces=NS)
        assert eq_props and all(p.get("sz") == "2800" for p in eq_props)
        colors = theme.colors(theme.load_tokens())
        for name, key in (("math-strip", "surface"), ("math-accent", "teal_fill")):
            props, = s7.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name=$n]]/p:spPr", namespaces=NS, n=name)
            assert props.find("a:solidFill/a:srgbClr", NS).get("val") == colors[key].lstrip("#")
            if key == "teal_fill":
                assert int(props.find("a:xfrm/a:ext", NS).get("cx")) == 3 * deck_layouts.EMU_PT
        assert b"\\Delta F" in z.read("ppt/notesSlides/notesSlide7.xml")


def test_editorial_title_wrap_limit_and_protected_baseline(tmp_path):
    with ZipFile(BASELINE) as z:
        base = z.read("ppt/slides/slide1.xml")
    slide, _ = init_deck._build_slide(base, "claim-graph", 1, headline="First line\nSecond line")
    assert etree.fromstring(slide).xpath(
        ".//p:sp[p:nvSpPr/p:cNvPr[@name='editorial-title']]//a:t/text()", namespaces=NS
    ) == ["First line", "Second line"]
    with pytest.raises(init_deck.InitDeckError, match="two lines"):
        init_deck._build_slide(base, "claim-graph", 1, headline="One\nTwo\nThree")
    copy = tmp_path / "baseline.pptx"
    copy.write_bytes(BASELINE.read_bytes())
    with pytest.raises(init_deck.InitDeckError, match="overwrite"):
        init_deck.main(["--baseline", str(copy), "--out", str(copy)])
    assert copy.read_bytes() == BASELINE.read_bytes()


def test_theme_cli_checks_artifact_and_only_proposes_imports(tmp_path, capsys):
    pack = tmp_path / "pack.pptx"
    before = theme.TOKENS_PATH.read_bytes()
    assert init_deck.main(["--build-template-pack", "--out", str(pack)]) == 0
    assert init_deck.main(["--check-theme", "--out", str(pack)]) == 0
    capsys.readouterr()
    assert init_deck.main(["--import-theme", str(pack)]) == 0
    proposed = json.loads(capsys.readouterr().out)
    tokens = theme.load_tokens()
    assert tokens["palette"]["blue"] in proposed["palette"]
    assert tokens["type"]["font_main"] in proposed["fonts"]
    assert theme.TOKENS_PATH.read_bytes() == before
    with ZipFile(pack) as z:
        parts = {name: z.read(name) for name in z.namelist()}
    name = "ppt/slides/slide2.xml"
    parts[name] = parts[name].replace(b'editorial-title', b'wrong-title')
    with ZipFile(pack, "w") as z:
        for name, data in parts.items():
            z.writestr(name, data)
    assert init_deck.main(["--check-theme", "--out", str(pack)]) != 0
    assert init_deck.main(["--import-theme", str(tmp_path / "missing.pptx")]) != 0


def test_check_theme_reports_missing_keys_before_renderer_imports():
    # A fresh interpreter exercises the CLI before the renderers cache their tokens.
    for group, key in (("palette", "navy"), ("type", "font_light")):
        probe = f"""
import runpy
from v4 import theme
tokens = theme.load_tokens()
del tokens[{group!r}][{key!r}]
theme.load_tokens = lambda: tokens
runpy.run_path("init_deck.py", run_name="__main__")
"""
        result = subprocess.run([sys.executable, "-B", "-c", probe, "--check-theme"],
                                cwd=SCRIPTS_DIR, capture_output=True, text=True)
        assert result.returncode == 1
        assert "Theme error" in result.stderr and key in result.stderr
        assert "Traceback" not in result.stderr


def test_editorial_scripts_use_theme_colors_only():
    for name in ("deck_layouts.py", "deck_ooxml.py", "init_deck.py"):
        source = (SCRIPTS_DIR / name).read_text(encoding="utf-8")
        assert "v4.theme" in source
        for line in source.splitlines():
            if "PACKAGE_GOLDEN" not in line:
                # OOXML paragraph and cell margins are decimal lengths in EMUs.
                line = re.sub(r'mar[LR](?:=|", )"\d+"', "", line)
                assert not re.search(r'["\x27]#?[A-Fa-f0-9]{6}["\x27]', line), line


def test_subset_slides_and_task_ledger(tmp_path: Path) -> None:
    out = tmp_path / "subset.pptx"
    rc = init_deck.main([
        "--baseline", str(BASELINE),
        "--out", str(out),
        "--slides", "cover,claim-dag,conclusion",
        "--title", "Compact Proof Title",
        "--ledger-dir", str(tmp_path),
    ])
    assert rc == 0
    with ZipFile(out, "r") as z:
        slides = [n for n in z.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
        assert len(slides) == 3
    ledger = tmp_path / "ppt-task-ledger.txt"
    assert ledger.is_file()
    txt = ledger.read_text(encoding="utf-8")
    assert "Compact Proof Title" in txt
    assert "one sentence = one slide" in txt


def test_dag_spec_populates_slides_and_rejects_cycles(tmp_path: Path) -> None:
    spec_path = tmp_path / "dag.json"
    spec = {
        "title": "Test Claim DAG Deck",
        "core_message": "One core claim proves everything cleanly.",
        "nodes": [
            {"id": "C1", "role": "Premise", "claim": "First claim sentence holds.", "depends_on": [], "exhibit": "diagram"},
            {"id": "C2", "role": "Evidence", "claim": "Second claim sentence follows.", "depends_on": ["C1"], "exhibit": "graph"},
            {"id": "C3", "role": "Summary", "claim": "Third claim compares controls.", "depends_on": ["C2"], "exhibit": "table"},
        ],
    }
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    out = tmp_path / "from_dag.pptx"
    rc = init_deck.main(["--baseline", str(BASELINE), "--out", str(out), "--dag-spec", str(spec_path)])
    assert rc == 0

    with ZipFile(out, "r") as z:
        slides = sorted(n for n in z.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
        # cover + claim-dag + 3 claim slides + conclusion = 6 slides
        assert len(slides) == 6
        s3_txt = "".join(etree.fromstring(z.read("ppt/slides/slide3.xml")).xpath(".//a:t/text()", namespaces=NS))
        assert "First claim sentence holds." in s3_txt
        text = "\n".join("".join(etree.fromstring(z.read(s)).xpath(".//a:t/text()", namespaces=NS))
                         for s in slides)
        for example in ("trajectory drifts less", "baseline fails in regime X", "Proposed Method",
                        "update stabilizes", "Matched controls confirm", "transfer across unseen regimes"):
            assert example not in text
        assert "C3 [S5]" in text.splitlines()[-1]
        assert "[FILL]" in text.splitlines()[-1]

    bad_path = tmp_path / "cycle.json"
    bad_path.write_text(
        json.dumps({
            "nodes": [
                {"id": "A", "claim": "A", "depends_on": ["B"]},
                {"id": "B", "claim": "B", "depends_on": ["A"]},
            ]
        }),
        encoding="utf-8",
    )
    with pytest.raises(init_deck.InitDeckError, match="cycle"):
        init_deck.main(["--baseline", str(BASELINE), "--out", str(tmp_path / "bad.pptx"), "--dag-spec", str(bad_path)])


@pytest.mark.parametrize("fields, expected", [
    ({"claim": "Actual"}, "Actual"),
    ({"claim": "Actual", "headline": None}, "Actual"),
    ({"claim": "Actual", "headline": ""}, "Actual"),
    ({"claim": "Actual", "headline": "  "}, "Actual"),
    ({"claim": "Actual", "headline": []}, "Actual"),
    ({"claim": "Actual", "headline": 42}, "Actual"),
    ({"claim": "Actual", "headline": "Explicit title"}, "Explicit title"),
    ({"headline": None}, "[FILL]"),
])
def test_dag_claim_titles_use_only_supplied_text(tmp_path: Path, fields: dict, expected: str) -> None:
    dag = tmp_path / "titles.json"
    nodes = [{"id": kind, "exhibit": kind, **fields} for kind in ("diagram", "graph", "table")]
    dag.write_text(json.dumps({"nodes": nodes}), encoding="utf-8")
    out = tmp_path / "titles.pptx"
    assert init_deck.main(["--baseline", str(BASELINE), "--out", str(out), "--dag-spec", str(dag)]) == 0
    with ZipFile(out) as z:
        for i, node in enumerate(nodes, start=3):
            root = etree.fromstring(z.read(f"ppt/slides/slide{i}.xml"))
            title = root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='editorial-title']]//a:t/text()", namespaces=NS)
            assert "".join(title) == expected, node["exhibit"]


def test_layout_registry_complete_and_rejects_unknown_kind() -> None:
    assert set(deck_layouts.LAYOUT_RENDERERS) == set(init_deck.AVAILABLE_LAYOUTS)
    with ZipFile(BASELINE, "r") as z:
        base_slide = z.read("ppt/slides/slide1.xml")
    with pytest.raises(init_deck.InitDeckError, match="Unknown slide layout"):
        init_deck._build_slide(base_slide, "nonexistent-layout", 1)


def test_extra_renderers_are_local_and_override_builtins(tmp_path: Path) -> None:
    original = deck_layouts.LAYOUT_RENDERERS.copy()
    seen = []

    def custom(root, *, headline, **kwargs):
        assert deck_layouts.LAYOUT_RENDERERS == original
        seen.append(headline)
        return "Local renderer"

    layouts = [("local", {"headline": "First"}), ("conclusion", {"headline": "Second"})]
    init_deck._build_package(BASELINE, tmp_path / "local.pptx", layouts, deck_title="Demo",
                             extra_renderers={"local": custom, "conclusion": custom})
    assert seen == ["First", "Second"]
    assert deck_layouts.LAYOUT_RENDERERS == original
    with ZipFile(BASELINE) as z, pytest.raises(init_deck.InitDeckError, match="Unknown slide layout"):
        init_deck._build_slide(z.read("ppt/slides/slide1.xml"), "local", 1)


def test_dag_equation_and_conclusion_contain_only_supplied_claims(tmp_path: Path) -> None:
    dag = tmp_path / "claims.json"
    dag.write_text(json.dumps({
        "nodes": [{"id": "E", "claim": "Energy is proportional to mass.", "exhibit": "equation",
                   "latex": "E=mc^2", "steps": ["Measure the mass."]},
                  {"id": "F", "claim": "A second relation remains open.", "exhibit": "equation"}],
        "uncertainty": "No measurements yet.", "next_decision": "Collect observations.",
    }))
    out = tmp_path / "claims.pptx"
    assert init_deck.main(["--baseline", str(BASELINE), "--out", str(out), "--dag-spec", str(dag)]) == 0
    with ZipFile(out) as z:
        def text(part):
            return " ".join(etree.fromstring(z.read(f"ppt/{part}.xml")).xpath(".//a:t/text()", namespaces=NS))

        first, second, end = (text(f"slides/slide{i}") for i in (3, 4, 5))
        assert "E=mc^2" in first and "Measure the mass." in first
        assert "LaTeX: [FILL]" in second
        assert "E [S3]" in end and "Energy is proportional to mass." in end
        assert "No measurements yet." in end and "Collect observations." in end
        for example in (r"\Delta F", "state x_0", "sum work", "variance check", "C1–C2", "S5–S6"):
            assert example not in first + second + end + text("notesSlides/notesSlide4")

    _, nodes, specs = init_deck._specs_from_dag_json(dag, ["claim-equation", "conclusion"])
    assert specs[0][1]["latex"] == "E=mc^2"
    assert nodes[0]["slide_ref"] == "S1"
    assert "slide_ref" not in nodes[1]


def test_empty_custom_dag_never_falls_back_to_template_claims(tmp_path: Path) -> None:
    dag = tmp_path / "empty.json"
    dag.write_text('{"nodes":[]}')
    out = tmp_path / "empty.pptx"
    assert init_deck.main(["--baseline", str(BASELINE), "--out", str(out), "--dag-spec", str(dag)]) == 0
    with ZipFile(out) as z:
        for i in (2, 3):
            data = z.read(f"ppt/slides/slide{i}.xml")
            assert b"[FILL]" in data
            assert b"Baseline misses" not in data and b"update stabilizes" not in data
