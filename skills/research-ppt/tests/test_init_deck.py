from __future__ import annotations

import json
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

BASELINE = Path(__file__).resolve().parents[3] / "SecondBrain/ppt/research-ppt-header-template.pptx"
NS = {"p": init_deck.P_NS, "a": init_deck.A_NS, "r": init_deck.R_NS}


def test_build_template_pack_all_eight_layouts(tmp_path: Path) -> None:
    out = tmp_path / "pack.pptx"
    rc = init_deck.main(["--baseline", str(BASELINE), "--build-template-pack", "--out", str(out)])
    assert rc == 0
    assert out.is_file()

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


def test_layout_registry_complete_and_rejects_unknown_kind() -> None:
    assert set(deck_layouts.LAYOUT_RENDERERS) == set(init_deck.AVAILABLE_LAYOUTS)
    with ZipFile(BASELINE, "r") as z:
        base_slide = z.read("ppt/slides/slide1.xml")
    with pytest.raises(init_deck.InitDeckError, match="Unknown slide layout"):
        init_deck._build_slide(base_slide, "nonexistent-layout", 1)
