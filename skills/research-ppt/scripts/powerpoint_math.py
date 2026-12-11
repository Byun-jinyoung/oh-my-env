from __future__ import annotations

import posixpath
from collections.abc import Mapping
from typing import Final

from lxml import etree

DRAWING_NS: Final = "http://schemas.openxmlformats.org/drawingml/2006/main"
PRESENTATION_NS: Final = "http://schemas.openxmlformats.org/presentationml/2006/main"
MARKUP_COMPATIBILITY_NS: Final = "http://schemas.openxmlformats.org/markup-compatibility/2006"
MATH_NS: Final = "http://schemas.openxmlformats.org/officeDocument/2006/math"
OFFICE_REL_NS: Final = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL_NS: Final = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTROL_PROPERTIES: Final = (
    "accPr",
    "barPr",
    "dPr",
    "eqArrPr",
    "fPr",
    "funcPr",
    "groupChrPr",
    "limLowPr",
    "limUppPr",
    "mPr",
    "naryPr",
    "radPr",
    "sSubPr",
    "sSubSupPr",
    "sSupPr",
)


class RelationshipNotFoundError(KeyError):
    pass


class LogicalSlideNotFoundError(KeyError):
    pass


def relationship_part_path(part_path: str) -> str:
    return posixpath.join(
        posixpath.dirname(part_path), "_rels", f"{posixpath.basename(part_path)}.rels"
    )


def relationship_target(
    files: Mapping[str, bytes], rels_path: str, *,
    rel_id: str | None = None, rel_type: str | None = None,
) -> str:
    if rels_path not in files:
        raise RelationshipNotFoundError(f"relationship part not found: {rels_path}")
    root = etree.fromstring(files[rels_path])
    matches = [
        rel for rel in root.findall(f"{{{PACKAGE_REL_NS}}}Relationship")
        if (rel_id is None or rel.get("Id") == rel_id)
        and (rel_type is None or rel.get("Type", "").endswith(rel_type))
    ]
    if len(matches) != 1 or not matches[0].get("Target"):
        raise RelationshipNotFoundError(f"expected one relationship in {rels_path}")
    if matches[0].get("TargetMode", "Internal") != "Internal":
        raise ValueError(f"external relationship is not a package part: {rels_path}")
    return matches[0].get("Target")


def resolve_part_target(base: str, target: str) -> str:
    path = posixpath.normpath(
        target.lstrip("/") if target.startswith("/") else posixpath.join(base, target)
    )
    if path in {".", ".."} or path.startswith("../") or ":" in path or "\\" in path:
        raise ValueError(f"invalid package target: {target!r}")
    return path


def resolve_slide_part_path(files: Mapping[str, bytes], logical_slide: int) -> str:
    """Resolve the one-based presentation order, independent of part numbering."""
    root = etree.fromstring(files["ppt/presentation.xml"])
    slide_ids = root.findall(f"{{{PRESENTATION_NS}}}sldIdLst/{{{PRESENTATION_NS}}}sldId")
    if logical_slide < 1 or logical_slide > len(slide_ids):
        raise LogicalSlideNotFoundError(f"logical slide {logical_slide} not found")
    rel_id = slide_ids[logical_slide - 1].get(f"{{{OFFICE_REL_NS}}}id")
    if rel_id is None:
        raise LogicalSlideNotFoundError(f"logical slide {logical_slide} has no relationship")
    target = relationship_target(
        files, "ppt/_rels/presentation.xml.rels", rel_id=rel_id, rel_type="/slide"
    )
    return resolve_part_target("ppt", target)


def _drawing_run_properties() -> etree._Element:
    run_properties = etree.Element(
        f"{{{DRAWING_NS}}}rPr",
        kumimoji="1",
        lang="en-US",
        altLang="ko-KR",
        b="0",
        i="1",
        smtClean="0",
    )
    etree.SubElement(
        run_properties,
        f"{{{DRAWING_NS}}}latin",
        typeface="Cambria Math",
        panose="02040503050406030204",
        pitchFamily="18",
        charset="0",
    )
    return run_properties


def adapt_omml_for_powerpoint(omath: etree._Element) -> etree._Element:
    for run in omath.findall(f".//{{{MATH_NS}}}r"):
        if run.find(f"{{{DRAWING_NS}}}rPr") is None:
            math_run_properties = run.find(f"{{{MATH_NS}}}rPr")
            position = 1 if math_run_properties is not None else 0
            run.insert(position, _drawing_run_properties())

    for property_name in CONTROL_PROPERTIES:
        for control_property in omath.findall(f".//{{{MATH_NS}}}{property_name}"):
            if control_property.find(f"{{{MATH_NS}}}ctrlPr") is None:
                control = etree.SubElement(control_property, f"{{{MATH_NS}}}ctrlPr")
                control.append(_drawing_run_properties())
    return omath


def adapt_shape_for_powerpoint_math(
    shape: etree._Element, presentation_ns: str
) -> etree._Element:
    nonvisual = shape.find(
        f"{{{presentation_ns}}}nvSpPr/{{{presentation_ns}}}cNvSpPr"
    )
    if nonvisual is not None:
        nonvisual.set("txBox", "1")
        for child in list(nonvisual):
            nonvisual.remove(child)
    return shape
