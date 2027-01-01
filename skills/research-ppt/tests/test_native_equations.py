from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

import pytest
from lxml import etree

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import native_equations
from native_equations import (
    DEFAULT_XSLT,
    EquationSpec,
    _find_slot,
    _latex_to_omml,
    apply_manifest,
    notes_part_path,
    slide_part_path,
)

MATH_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
MARKUP_COMPATIBILITY_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
DRAWING_2010_NS = "http://schemas.microsoft.com/office/drawing/2010/main"
requires_word_xslt = pytest.mark.skipif(
    not DEFAULT_XSLT.exists(), reason="Microsoft Word MathML-to-OMML XSLT absent"
)


def test_resolve_xslt_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MATHML2OMML_XSLT", raising=False)
    assert native_equations.resolve_xslt() == DEFAULT_XSLT
    monkeypatch.setenv("MATHML2OMML_XSLT", "environment.xsl")
    assert native_equations.resolve_xslt() == Path("environment.xsl")
    assert native_equations.resolve_xslt(None, "manifest.xsl") == Path("manifest.xsl")
    assert native_equations.resolve_xslt(Path("explicit.xsl"), "manifest.xsl") == Path("explicit.xsl")


@pytest.mark.parametrize("slot_name", ["Equation Slot::energy", "Native Equation::energy"])
def test_duplicate_equation_slots_are_rejected(slot_name: str) -> None:
    root = etree.fromstring(
        f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        f'<p:sp><p:nvSpPr><p:cNvPr id="1" name="{slot_name}"/></p:nvSpPr></p:sp>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="{slot_name}"/></p:nvSpPr></p:sp>'
        '</p:sld>'
    )
    spec = EquationSpec(id="energy", slide=1, slot="Equation Slot::energy", latex="x")
    with pytest.raises(ValueError, match="found 2"):
        _find_slot(root, spec)


@requires_word_xslt
def test_apply_manifest_creates_native_math_and_records_latex(tmp_path: Path) -> None:
    # Given: the approved header template and one named text-box slot.
    template = Path(__file__).resolve().parents[3] / "SecondBrain/ppt/research-ppt-header-template.pptx"
    manifest = tmp_path / "equations.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "equations": [
                    {
                        "id": "energy",
                        "slide": 1,
                        "slot": "section-name",
                        "latex": "E = mc^2",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "native-equation.pptx"

    # When: the manifest-driven bridge replaces the slot.
    apply_manifest(template, manifest, output)

    # Then: the saved deck contains editable Office Math and LaTeX provenance.
    with ZipFile(output) as archive:
        slide_xml = archive.read("ppt/slides/slide1.xml")
        notes_xml = archive.read("ppt/notesSlides/notesSlide1.xml")
    slide_root = ET.fromstring(slide_xml)
    assert slide_root.find(f".//{{{MATH_NS}}}oMath") is not None
    assert b"<a14:m" in slide_xml
    assert b"<m:oMath" in slide_xml
    assert b"Native Equation::energy" in slide_xml
    assert b"Native PowerPoint equation source (LaTeX): energy = E = mc^2" in notes_xml


@requires_word_xslt
def test_apply_manifest_wraps_native_math_in_powerpoint_compatible_alternate_content(
    tmp_path: Path,
) -> None:
    # Given: one editable equation is inserted into a normal PowerPoint text shape.
    template = Path(__file__).resolve().parents[3] / "SecondBrain/ppt/research-ppt-header-template.pptx"
    manifest = tmp_path / "equations.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "equations": [
                    {
                        "id": "energy",
                        "slide": 1,
                        "slot": "section-name",
                        "latex": "E = mc^2",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "native-equation.pptx"

    # When: the manifest bridge writes the equation.
    apply_manifest(template, manifest, output)

    # Then: the shape uses the AlternateContent form that PowerPoint can round-trip.
    with ZipFile(output) as archive:
        slide_root = ET.fromstring(archive.read("ppt/slides/slide1.xml"))
    alternate = slide_root.find(f".//{{{MARKUP_COMPATIBILITY_NS}}}AlternateContent")
    assert alternate is not None
    choice = alternate.find(f"{{{MARKUP_COMPATIBILITY_NS}}}Choice")
    fallback = alternate.find(f"{{{MARKUP_COMPATIBILITY_NS}}}Fallback")
    assert choice is not None
    assert choice.get("Requires") == "a14"
    assert choice.find(f".//{{{DRAWING_2010_NS}}}m") is not None
    choice_nonvisual = choice.find(
        ".//{http://schemas.openxmlformats.org/presentationml/2006/main}cNvSpPr"
    )
    assert choice_nonvisual is not None
    assert choice_nonvisual.get("txBox") == "1"
    assert len(choice_nonvisual) == 0
    assert fallback is not None
    assert fallback.find(f".//{{{DRAWING_2010_NS}}}m") is None


@requires_word_xslt
def test_apply_manifest_rejects_missing_slot(tmp_path: Path) -> None:
    # Given: a manifest whose slot is absent from the target deck.
    template = Path(__file__).resolve().parents[3] / "SecondBrain/ppt/research-ppt-header-template.pptx"
    manifest = tmp_path / "equations.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "equations": [
                    {"id": "missing", "slide": 1, "slot": "absent-slot", "latex": "x"}
                ],
            }
        ),
        encoding="utf-8",
    )

    # When / Then: the boundary reports the exact missing slot.
    with pytest.raises(KeyError, match="absent-slot"):
        apply_manifest(template, manifest, tmp_path / "unused.pptx")


@pytest.mark.parametrize(
    "latex",
    [
        r"\frac{d x_t}{d t} = v_\theta(x_t,t)",
        r"x_t = \sqrt{\bar{\alpha}_t}x_0 + \sqrt{1-\bar{\alpha}_t}\epsilon",
        r"\mathcal{L} = \lVert \epsilon - \epsilon_\theta \rVert_2^2",
    ],
)
@requires_word_xslt
def test_latex_to_omml_supports_shipped_constructs(latex: str) -> None:
    # Given / When: a shipped LaTeX construct is transformed with the Word XSLT.
    omath = _latex_to_omml(latex, DEFAULT_XSLT)

    # Then: the transform produces a native Office Math root.
    assert omath.tag == f"{{{MATH_NS}}}oMath"


@requires_word_xslt
def test_latex_to_omml_adds_powerpoint_math_run_and_control_properties() -> None:
    # Given: a formula containing both fraction and radical controls.
    latex = r"\frac{x}{\sqrt{1-t}}"

    # When: the Word transform is adapted for PowerPoint.
    omath = _latex_to_omml(latex, DEFAULT_XSLT)

    # Then: every math run and control has DrawingML text properties.
    math_runs = omath.findall(f".//{{{MATH_NS}}}r")
    assert math_runs
    assert all(run.find(f"{{{DRAWING_NS}}}rPr") is not None for run in math_runs)
    controls = [
        element
        for element in omath.iter()
        if element.tag in {f"{{{MATH_NS}}}fPr", f"{{{MATH_NS}}}radPr"}
    ]
    assert controls
    assert all(
        control.find(f"{{{MATH_NS}}}ctrlPr/{{{DRAWING_NS}}}rPr") is not None
        for control in controls
    )


@pytest.mark.parametrize("target", ["slides/slide9.xml", "/ppt/slides/slide9.xml"])
def test_part_paths_follow_presentation_relationships(target: str) -> None:
    # Given: logical slide 1 points to slide9 and its notes relationship points to notesSlide7.
    files = {
        "ppt/presentation.xml": b'<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:sldIdLst><p:sldId id="256" r:id="rId5"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="/ppt/slides/slide9.xml"/></Relationships>',
        "ppt/slides/_rels/slide9.xml.rels": b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide7.xml"/></Relationships>',
    }

    files["ppt/_rels/presentation.xml.rels"] = files["ppt/_rels/presentation.xml.rels"].replace(
        b"/ppt/slides/slide9.xml", target.encode()
    )
    # When: the bridge resolves logical slide and notes parts.
    slide_path = slide_part_path(files, 1)
    notes_path = notes_part_path(files, slide_path)

    # Then: relationship targets, not numeric filename assumptions, determine both parts.
    assert slide_path == "ppt/slides/slide9.xml"
    assert notes_path == "ppt/notesSlides/notesSlide7.xml"


@pytest.mark.parametrize("target", ["../../outside.xml", "https://example.test/slide.xml", r"slides\slide9.xml"])
def test_slide_resolver_rejects_invalid_package_targets(target: str) -> None:
    files = {
        "ppt/presentation.xml": b'<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:sldIdLst><p:sldId id="256" r:id="rId5"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
            f'Target="{target}"/></Relationships>'
        ).encode(),
    }
    with pytest.raises(ValueError, match="invalid package target"):
        slide_part_path(files, 1)


def test_slide_resolver_rejects_external_relationships() -> None:
    files = {
        "ppt/presentation.xml": b'<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:sldIdLst><p:sldId id="256" r:id="rId5"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="/ppt/slides/slide9.xml" TargetMode="External"/></Relationships>',
    }
    with pytest.raises(ValueError, match="external relationship"):
        slide_part_path(files, 1)


def test_notes_only_records_each_manifest_entry_without_a_slot(tmp_path: Path) -> None:
    # Given: a legacy deck already contains native equations but no reusable slot names.
    template = Path(__file__).resolve().parents[3] / "SecondBrain/ppt/research-ppt-header-template.pptx"
    manifest = tmp_path / "equations.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "equations": [
                    {"id": "force", "slide": 1, "slot": "unused", "latex": "F=-\\nabla V"},
                    {"id": "step", "slide": 1, "slot": "unused", "latex": "x'=x+F"},
                ],
            }
        ),
        encoding="utf-8",
    )

    # When: provenance-only migration is applied.
    output = tmp_path / "notes-only.pptx"
    apply_manifest(template, manifest, output, notes_only=True)

    # Then: both exact LaTeX records are appended without touching a slide slot.
    with ZipFile(output) as archive:
        notes_xml = archive.read("ppt/notesSlides/notesSlide1.xml")
    assert b"force = F=-\\nabla V" in notes_xml
    assert b"step = x'=x+F" in notes_xml


@requires_word_xslt
def test_apply_manifest_is_idempotent(tmp_path: Path) -> None:
    # Given: one manifest has already been applied to the template.
    template = Path(__file__).resolve().parents[3] / "SecondBrain/ppt/research-ppt-header-template.pptx"
    manifest = tmp_path / "equations.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "equations": [
                    {"id": "energy", "slide": 1, "slot": "section-name", "latex": "E = mc^2"}
                ],
            }
        ),
        encoding="utf-8",
    )
    first = tmp_path / "first.pptx"
    second = tmp_path / "second.pptx"
    apply_manifest(template, manifest, first)

    # When: the same manifest is applied again.
    apply_manifest(first, manifest, second)

    # Then: the native equation and provenance record are not duplicated.
    with ZipFile(second) as archive:
        slide_xml = archive.read("ppt/slides/slide1.xml")
        notes_xml = archive.read("ppt/notesSlides/notesSlide1.xml")
    assert slide_xml.count(b"Native Equation::energy") == 1
    assert notes_xml.count(b"Native PowerPoint equation source (LaTeX): energy = E = mc^2") == 1

