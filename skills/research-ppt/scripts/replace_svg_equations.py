from __future__ import annotations

import argparse
import copy
import json
import posixpath
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree
from powerpoint_math import relationship_part_path, resolve_slide_part_path

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
IMAGE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
SVG = "http://schemas.microsoft.com/office/drawing/2016/SVG/main"
SVG_EXTENSION_URI = "{96DAC541-7B7A-43D3-8B79-37D633B846F1}"
NS = {"p": P, "a": A, "r": R}
ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


class SvgEquationError(ValueError):
    pass


def _xml(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _next_relationship_id(root: etree._Element) -> str:
    used = {
        int(value[3:])
        for value in (relationship.get("Id", "") for relationship in root)
        if value.startswith("rId") and value[3:].isdigit()
    }
    candidate = 1
    while candidate in used:
        candidate += 1
    return f"rId{candidate}"


def _slot(root: etree._Element, name: str) -> etree._Element:
    matches = root.xpath(
        ".//p:sp[p:nvSpPr/p:cNvPr[@name=$name]]",
        namespaces=NS,
        name=name,
    )
    if len(matches) != 1:
        raise SvgEquationError(f"expected one equation slot {name!r}, found {len(matches)}")
    return matches[0]


def _alignment(svg_root: etree._Element) -> tuple[float, float]:
    """Where the fitted picture sits in its slot, from the SVG's own preserveAspectRatio.

    Stage-1 figures that rely on `xMinYMid` are laid out against their left edge; centring them
    (the default) would move the ink and lose the Stage-1 symmetry those figures were checked for.
    """
    align = (svg_root.get("preserveAspectRatio") or "xMidYMid").split()[0]
    if align.lower() == "none":
        return 0.5, 0.5
    shares = {"Min": 0.0, "Mid": 0.5, "Max": 1.0}
    return shares.get(align[1:4], 0.5), shares.get(align[5:8], 0.5)


def _fitted_transform(transform: etree._Element, svg_bytes: bytes | None, png_bytes: bytes = b"") -> etree._Element:
    fitted = copy.deepcopy(transform)
    offset = fitted.find(f"{{{A}}}off")
    extent = fitted.find(f"{{{A}}}ext")
    if offset is None or extent is None:
        raise SvgEquationError("equation slot transform has no offset or extent")
    if svg_bytes is None:
        from v4.image import read_png

        info = read_png(png_bytes)
        width, height = info.width, info.height
        share_x = share_y = 0.5
    else:
        svg_root = etree.fromstring(svg_bytes)
        share_x, share_y = _alignment(svg_root)
        view_box = svg_root.get("viewBox", "").split()
        if len(view_box) != 4:
            raise SvgEquationError("equation SVG has no four-value viewBox")
        width, height = float(view_box[2]), float(view_box[3])
        if width <= 0 or height <= 0:
            raise SvgEquationError("equation SVG has a non-positive viewBox")

    box_width = int(extent.get("cx", "0"))
    box_height = int(extent.get("cy", "0"))
    if box_width <= 0 or box_height <= 0:
        raise SvgEquationError("equation slot has a non-positive extent")
    scale = min(box_width / width, box_height / height)
    fitted_width = round(width * scale)
    fitted_height = round(height * scale)
    offset.set("x", str(int(offset.get("x", "0")) + int((box_width - fitted_width) * share_x)))
    offset.set("y", str(int(offset.get("y", "0")) + int((box_height - fitted_height) * share_y)))
    extent.set("cx", str(fitted_width))
    extent.set("cy", str(fitted_height))
    return fitted


def _picture(
    slot: etree._Element,
    fallback_relationship_id: str,
    svg_relationship_id: str | None,
    equation_id: str,
    svg_bytes: bytes | None,
    *,
    png_bytes: bytes = b"",
    name: str | None = None,
    descr: str | None = None,
) -> etree._Element:
    identity = slot.find(f"{{{P}}}nvSpPr/{{{P}}}cNvPr")
    transform = slot.find(f"{{{P}}}spPr/{{{A}}}xfrm")
    if identity is None or transform is None:
        raise SvgEquationError(f"equation slot {equation_id!r} has no identity or geometry")

    picture = etree.Element(f"{{{P}}}pic", nsmap=NS if svg_bytes is None else {**NS, "asvg": SVG})
    nonvisual = etree.SubElement(picture, f"{{{P}}}nvPicPr")
    etree.SubElement(
        nonvisual,
        f"{{{P}}}cNvPr",
        id=identity.get("id", "1"),
        name=name or f"LaTeX SVG Equation::{equation_id}",
        descr=descr or f"Equation {equation_id}; exact LaTeX source is recorded in speaker notes",
    )
    picture_properties = etree.SubElement(nonvisual, f"{{{P}}}cNvPicPr")
    etree.SubElement(picture_properties, f"{{{A}}}picLocks", noChangeAspect="1")
    etree.SubElement(nonvisual, f"{{{P}}}nvPr")

    fill = etree.SubElement(picture, f"{{{P}}}blipFill")
    blip = etree.SubElement(
        fill, f"{{{A}}}blip", {f"{{{R}}}embed": fallback_relationship_id}
    )
    if svg_relationship_id is not None:
        extensions = etree.SubElement(blip, f"{{{A}}}extLst")
        extension = etree.SubElement(extensions, f"{{{A}}}ext", uri=SVG_EXTENSION_URI)
        etree.SubElement(extension, f"{{{SVG}}}svgBlip", {f"{{{R}}}embed": svg_relationship_id})
    stretch = etree.SubElement(fill, f"{{{A}}}stretch")
    etree.SubElement(stretch, f"{{{A}}}fillRect")

    shape_properties = etree.SubElement(picture, f"{{{P}}}spPr")
    shape_properties.append(_fitted_transform(transform, svg_bytes, png_bytes))
    geometry = etree.SubElement(shape_properties, f"{{{A}}}prstGeom", prst="rect")
    etree.SubElement(geometry, f"{{{A}}}avLst")
    return picture


def _ensure_content_type(files: dict[str, bytes], extension: str, content_type: str) -> None:
    root = etree.fromstring(files["[Content_Types].xml"])
    exists = any(
        element.tag == f"{{{CT}}}Default"
        and element.get("Extension", "").lower() == extension
        for element in root
    )
    if not exists:
        etree.SubElement(
            root,
            f"{{{CT}}}Default",
            Extension=extension,
            ContentType=content_type,
        )
        files["[Content_Types].xml"] = _xml(root)


def insert_pictures(files: dict[str, bytes], items: list[dict[str, object]]) -> None:
    """Replace each named slot with an SVG+PNG pair or an original PNG (svg_bytes=None).

    An item is {id, slide, slot, svg_bytes, png_bytes, media_stem} plus optional {name, descr}.
    This is the only place that writes picture XML, relationships and media parts; both the
    equation CLI and the v4 Stage-2 bridge go through it.
    """
    slide_roots: dict[str, etree._Element] = {}
    relationship_roots: dict[str, etree._Element] = {}
    for item in items:
        item_id = item["id"]
        if not isinstance(item_id, str) or not ID_PATTERN.fullmatch(item_id):
            raise SvgEquationError(f"invalid picture id: {item_id!r}")
        slot_name = item["slot"]
        if not isinstance(slot_name, str) or not slot_name:
            raise SvgEquationError(f"picture {item_id!r} has an invalid slot name")
        svg_bytes = item["svg_bytes"]
        media_stem = str(item["media_stem"])

        slide_part = resolve_slide_part_path(files, int(item["slide"]))
        relationship_part = relationship_part_path(slide_part)
        if slide_part not in slide_roots:
            slide_roots[slide_part] = etree.fromstring(files[slide_part])
            relationship_roots[slide_part] = (
                etree.fromstring(files[relationship_part]) if relationship_part in files
                else etree.Element(f"{{{REL}}}Relationships", nsmap={None: REL})
            )
        slide_root = slide_roots[slide_part]
        relationship_root = relationship_roots[slide_part]
        slot = _slot(slide_root, slot_name)
        parent = slot.getparent()
        if parent is None:
            raise SvgEquationError(f"picture slot {item_id!r} has no parent")

        fallback_relationship_id = _next_relationship_id(relationship_root)
        fallback_media_name = f"{media_stem}.png"
        etree.SubElement(
            relationship_root,
            f"{{{REL}}}Relationship",
            Id=fallback_relationship_id,
            Type=IMAGE_REL,
            Target=posixpath.relpath(f"ppt/media/{fallback_media_name}", posixpath.dirname(slide_part)),
        )
        svg_relationship_id = None
        if svg_bytes is not None:
            svg_relationship_id = _next_relationship_id(relationship_root)
            svg_media_name = f"{media_stem}.svg"
            etree.SubElement(
                relationship_root,
                f"{{{REL}}}Relationship",
                Id=svg_relationship_id,
                Type=IMAGE_REL,
                Target=posixpath.relpath(f"ppt/media/{svg_media_name}", posixpath.dirname(slide_part)),
            )
        parent.replace(
            slot,
            _picture(
                slot,
                fallback_relationship_id,
                svg_relationship_id,
                item_id,
                svg_bytes,
                png_bytes=item["png_bytes"],
                name=item.get("name"),
                descr=item.get("descr"),
            ),
        )
        files[f"ppt/media/{fallback_media_name}"] = item["png_bytes"]
        if svg_bytes is not None:
            files[f"ppt/media/{svg_media_name}"] = svg_bytes

    for slide_part, root in slide_roots.items():
        files[slide_part] = _xml(root)
        files[relationship_part_path(slide_part)] = _xml(relationship_roots[slide_part])
    if not items or any(item["svg_bytes"] is not None for item in items):
        _ensure_content_type(files, "svg", "image/svg+xml")
    _ensure_content_type(files, "png", "image/png")


def replace_equations(
    input_path: Path, manifest_path: Path, svg_dir: Path, output_path: Path
) -> int:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    equations = manifest.get("equations")
    if not isinstance(equations, list) or not equations:
        raise SvgEquationError("manifest must contain a non-empty equations list")

    with ZipFile(input_path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}

    items: list[dict[str, object]] = []
    for equation in equations:
        equation_id = equation["id"]
        if not isinstance(equation_id, str) or not ID_PATTERN.fullmatch(equation_id):
            raise SvgEquationError(f"invalid equation id: {equation_id!r}")
        svg_path = svg_dir / f"{equation_id}.svg"
        png_path = svg_dir / f"{equation_id}.png"
        if not svg_path.is_file():
            raise FileNotFoundError(svg_path)
        if not png_path.is_file():
            raise FileNotFoundError(png_path)
        items.append(
            {
                "id": equation_id,
                "slide": int(equation["slide"]),
                "slot": equation.get("slot", f"Equation Slot::{equation_id}"),
                "svg_bytes": svg_path.read_bytes(),
                "png_bytes": png_path.read_bytes(),
                "media_stem": f"research-ppt-equation-{equation_id}",
            }
        )
    insert_pictures(files, items)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output_path.parent, suffix=".pptx", delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        with ZipFile(temporary_path, "w", compression=ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        temporary_path.replace(output_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return len(equations)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Replace named equation slots with LaTeX-rendered SVG images."
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("svg_dir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    count = replace_equations(
        args.input.resolve(),
        args.manifest.resolve(),
        args.svg_dir.resolve(),
        args.output.resolve(),
    )
    print(f"replaced {count} equation slots with LaTeX SVG images")


if __name__ == "__main__":
    main()
