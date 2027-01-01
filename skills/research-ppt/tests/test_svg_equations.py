from __future__ import annotations

import base64
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from replace_svg_equations import replace_equations

DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
PRESENTATION_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"


def test_replace_svg_equations_uses_manifest_slot_and_preserves_aspect(tmp_path: Path) -> None:
    # Given: a manifest points at an existing named template shape and rendered fallbacks.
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
    svg_dir = tmp_path / "svg"
    svg_dir.mkdir()
    (svg_dir / "energy.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="20" '
        'viewBox="0 0 100 20"><text x="0" y="15">E = mc²</text></svg>',
        encoding="utf-8",
    )
    (svg_dir / "energy.png").write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M/wHwAF/gL+XjJ3AAAAAElFTkSuQmCC"
        )
    )
    output = tmp_path / "svg-equation.pptx"

    with ZipFile(template) as archive:
        before_root = ET.fromstring(archive.read("ppt/slides/slide1.xml"))
    before_shape = next(
        shape.find(f"{{{PRESENTATION_NS}}}spPr/{{{DRAWING_NS}}}xfrm")
        for shape in before_root.iter(f"{{{PRESENTATION_NS}}}sp")
        if (
            shape.find(f"{{{PRESENTATION_NS}}}nvSpPr/{{{PRESENTATION_NS}}}cNvPr")
            is not None
            and shape.find(
                f"{{{PRESENTATION_NS}}}nvSpPr/{{{PRESENTATION_NS}}}cNvPr"
            ).get("name")
            == "section-name"
        )
    )
    assert before_shape is not None
    before_offset = before_shape.find(f"{{{DRAWING_NS}}}off")
    before_extent = before_shape.find(f"{{{DRAWING_NS}}}ext")
    assert before_offset is not None
    assert before_extent is not None

    # When: the headless fallback replaces the selected slot.
    assert replace_equations(template, manifest, svg_dir, output) == 1

    # Then: both formats are embedded and the picture is centered without distortion.
    with ZipFile(output) as archive:
        slide_xml = archive.read("ppt/slides/slide1.xml")
        slide_root = ET.fromstring(slide_xml)
        assert archive.read("ppt/media/research-ppt-equation-energy.svg").startswith(b"<svg")
        assert archive.read("ppt/media/research-ppt-equation-energy.png").startswith(b"\x89PNG")
    assert b"section-name" not in slide_xml
    assert b"LaTeX SVG Equation::energy" in slide_xml
    assert b"svgBlip" in slide_xml
    picture_transform = slide_root.find(
        f".//{{{PRESENTATION_NS}}}pic/{{{PRESENTATION_NS}}}spPr/{{{DRAWING_NS}}}xfrm"
    )
    assert picture_transform is not None
    picture_offset = picture_transform.find(f"{{{DRAWING_NS}}}off")
    picture_extent = picture_transform.find(f"{{{DRAWING_NS}}}ext")
    assert picture_offset is not None
    assert picture_extent is not None
    before_center = (
        int(before_offset.get("x")) + int(before_extent.get("cx")) / 2,
        int(before_offset.get("y")) + int(before_extent.get("cy")) / 2,
    )
    picture_center = (
        int(picture_offset.get("x")) + int(picture_extent.get("cx")) / 2,
        int(picture_offset.get("y")) + int(picture_extent.get("cy")) / 2,
    )
    assert picture_center == pytest.approx(before_center, abs=1)
    assert int(picture_extent.get("cx")) <= int(before_extent.get("cx"))
    assert int(picture_extent.get("cy")) <= int(before_extent.get("cy"))
    assert int(picture_extent.get("cx")) / int(picture_extent.get("cy")) == pytest.approx(5)


@pytest.mark.parametrize("target", ["slides/slide9.xml", "/ppt/slides/slide9.xml"])
def test_svg_replacement_follows_logical_slide_for_read_write_and_relationships(
    tmp_path: Path, target: str
) -> None:
    template = Path(__file__).resolve().parents[3] / "SecondBrain/ppt/research-ppt-header-template.pptx"
    with ZipFile(template) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    presentation = ET.fromstring(files["ppt/presentation.xml"])
    rel_id = presentation.find(f"{{{PRESENTATION_NS}}}sldIdLst")[0].get(
        "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    )
    rels = ET.fromstring(files["ppt/_rels/presentation.xml.rels"])
    next(rel for rel in rels if rel.get("Id") == rel_id).set("Target", target)
    files["ppt/_rels/presentation.xml.rels"] = ET.tostring(rels)
    files["ppt/slides/slide9.xml"] = files.pop("ppt/slides/slide1.xml")
    files["ppt/slides/_rels/slide9.xml.rels"] = files.pop("ppt/slides/_rels/slide1.xml.rels")
    original_slide = files["ppt/slides/slide9.xml"]
    untouched = dict(files)
    source = tmp_path / "reordered.pptx"
    with ZipFile(source, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    manifest = tmp_path / "equations.json"
    manifest.write_text(json.dumps({"version": 1, "equations": [
        {"id": "energy", "slide": 1, "slot": "section-name", "latex": "E=mc^2"},
        {"id": "force", "slide": 1, "slot": "section-number", "latex": "F=ma"},
    ]}))
    for equation_id in ("energy", "force"):
        (tmp_path / f"{equation_id}.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 20"/>'
        )
        (tmp_path / f"{equation_id}.png").write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M/wHwAF/gL+XjJ3AAAAAElFTkSuQmCC"
        ))
    output = tmp_path / "output.pptx"
    assert replace_equations(source, manifest, tmp_path, output) == 2
    with ZipFile(output) as archive:
        assert "ppt/slides/slide1.xml" not in archive.namelist()
        assert "ppt/slides/_rels/slide1.xml.rels" not in archive.namelist()
        slide_xml = archive.read("ppt/slides/slide9.xml")
        assert slide_xml != original_slide
        assert b"LaTeX SVG Equation::energy" in slide_xml
        assert b"LaTeX SVG Equation::force" in slide_xml
        relationships = ET.fromstring(archive.read("ppt/slides/_rels/slide9.xml.rels"))
        ids = [rel.get("Id") for rel in relationships]
        assert len(ids) == len(set(ids))
        for equation_id in ("energy", "force"):
            for extension in ("svg", "png"):
                assert any(rel.get("Target") == f"../media/research-ppt-equation-{equation_id}.{extension}" for rel in relationships)
        for name, data in untouched.items():
            if name not in {"ppt/slides/slide9.xml", "ppt/slides/_rels/slide9.xml.rels", "[Content_Types].xml"}:
                assert archive.read(name) == data
