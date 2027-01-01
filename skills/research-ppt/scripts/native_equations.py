# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "latex2mathml>=3.78",
#   "lxml>=5",
#   "pydantic>=2",
#   "typer>=0.12",
# ]
# ///
# ─── How to run ───
# uv run native_equations.py TARGET.pptx MANIFEST.json OUTPUT.pptx

from __future__ import annotations

import copy
import os
import posixpath
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

import powerpoint_math
import typer
from latex2mathml.converter import convert
from lxml import etree
from pydantic import BaseModel, ConfigDict, Field

P, A, M = powerpoint_math.PRESENTATION_NS, powerpoint_math.DRAWING_NS, powerpoint_math.MATH_NS
A14 = "http://schemas.microsoft.com/office/drawing/2010/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = {"p": P, "a": A, "m": M, "a14": A14, "r": R}
DEFAULT_XSLT = Path(
    "/Applications/Microsoft Word.app/Contents/Resources/mathml2omml.xsl"
)


def resolve_xslt(explicit: Path | str | None = None, manifest_xslt: Path | str | None = None) -> Path:
    return Path(explicit or manifest_xslt or os.environ.get("MATHML2OMML_XSLT") or DEFAULT_XSLT)


class EquationSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    slide: int = Field(ge=1)
    slot: str = Field(min_length=1)
    latex: str = Field(min_length=1)


class EquationManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1, le=1)
    xslt_path: Path | None = None
    equations: tuple[EquationSpec, ...] = Field(min_length=1)


class SlotNotFoundError(KeyError):
    def __init__(self, *, slide: int, slot: str) -> None:
        self.slide = slide
        self.slot = slot
        super().__init__(f"slide {slide}: equation slot {slot!r} not found")


class NotesNotFoundError(KeyError):
    def __init__(self, *, slide: int) -> None:
        self.slide = slide
        super().__init__(f"slide {slide}: notes slide not found")


class MathTransformError(RuntimeError):
    pass


RelationshipNotFoundError = powerpoint_math.RelationshipNotFoundError
LogicalSlideNotFoundError = powerpoint_math.LogicalSlideNotFoundError
slide_part_path = powerpoint_math.resolve_slide_part_path


def _load_manifest(path: Path) -> EquationManifest:
    return EquationManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _latex_to_omml(latex: str, xslt_path: Path) -> etree._Element:
    mathml = etree.fromstring(convert(latex).encode("utf-8"))
    transform = etree.XSLT(etree.parse(xslt_path))
    result = transform(mathml)
    root = result.getroot()
    if root is None:
        raise MathTransformError("MathML-to-OMML transform returned no root")
    if root.tag == f"{{{M}}}oMath":
        return powerpoint_math.adapt_omml_for_powerpoint(copy.deepcopy(root))
    matches = root.xpath(".//m:oMath", namespaces=NS)
    if not matches:
        raise MathTransformError("MathML-to-OMML transform returned no Office Math")
    return powerpoint_math.adapt_omml_for_powerpoint(copy.deepcopy(matches[0]))


def notes_part_path(files: dict[str, bytes], slide_path: str) -> str:
    slide_dir = posixpath.dirname(slide_path)
    rels_path = powerpoint_math.relationship_part_path(slide_path)
    target = powerpoint_math.relationship_target(files, rels_path, rel_type="/notesSlide")
    return powerpoint_math.resolve_part_target(slide_dir, target)


def _find_slot(root: etree._Element, spec: EquationSpec) -> etree._Element:
    matches = root.xpath(
        ".//p:sp[p:nvSpPr/p:cNvPr[@name=$slot]]",
        namespaces=NS,
        slot=spec.slot,
    )
    if not matches:
        matches = root.xpath(
            ".//p:sp[p:nvSpPr/p:cNvPr[@name=$slot]]",
            namespaces=NS,
            slot=f"Native Equation::{spec.id}",
        )
    if not matches:
        raise SlotNotFoundError(slide=spec.slide, slot=spec.slot)
    if len(matches) > 1:
        raise ValueError(f"slide {spec.slide}: expected one equation slot {spec.slot!r}, found {len(matches)}")
    return matches[0]


def _math_text_body(omath: etree._Element) -> etree._Element:
    tx_body = etree.Element(f"{{{P}}}txBody")
    body_pr = etree.SubElement(
        tx_body,
        f"{{{A}}}bodyPr",
        wrap="none",
        lIns="0",
        tIns="0",
        rIns="0",
        bIns="0",
        rtlCol="0",
    )
    etree.SubElement(body_pr, f"{{{A}}}spAutoFit")
    etree.SubElement(tx_body, f"{{{A}}}lstStyle")
    paragraph = etree.SubElement(tx_body, f"{{{A}}}p")
    etree.SubElement(paragraph, f"{{{A}}}pPr")
    math_wrapper = etree.SubElement(
        paragraph,
        f"{{{A14}}}m",
        nsmap={"a14": A14, "m": M},
    )
    math_para = etree.SubElement(math_wrapper, f"{{{M}}}oMathPara")
    math_para_pr = etree.SubElement(math_para, f"{{{M}}}oMathParaPr")
    etree.SubElement(math_para_pr, f"{{{M}}}jc", {f"{{{M}}}val": "centerGroup"})
    math_para.append(omath)
    etree.SubElement(
        paragraph,
        f"{{{A}}}endParaRPr",
        kumimoji="1",
        lang="en-US",
        dirty="0",
    )
    return tx_body


def _replace_slot(root: etree._Element, spec: EquationSpec, omath: etree._Element) -> None:
    slot = _find_slot(root, spec)
    parent = slot.getparent()
    if parent is None:
        raise SlotNotFoundError(slide=spec.slide, slot=spec.slot)
    alternate = parent.getparent()
    wrapped = parent.tag == f"{{{powerpoint_math.MARKUP_COMPATIBILITY_NS}}}Choice" and alternate is not None and alternate.tag == f"{{{powerpoint_math.MARKUP_COMPATIBILITY_NS}}}AlternateContent"
    fallback_shape = None if wrapped else copy.deepcopy(slot)
    current_body = slot.find(f"{{{P}}}txBody")
    if current_body is None:
        raise SlotNotFoundError(slide=spec.slide, slot=spec.slot)
    slot.replace(current_body, _math_text_body(omath))
    identity = powerpoint_math.adapt_shape_for_powerpoint_math(slot, P).find(
        f"{{{P}}}nvSpPr/{{{P}}}cNvPr"
    )
    if identity is None:
        raise SlotNotFoundError(slide=spec.slide, slot=spec.slot)
    identity.set("name", f"Native Equation::{spec.id}")

    if fallback_shape is None:
        return

    fallback_identity = fallback_shape.find(f"{{{P}}}nvSpPr/{{{P}}}cNvPr")
    if fallback_identity is None:
        raise SlotNotFoundError(slide=spec.slide, slot=spec.slot)
    fallback_identity.set("name", f"Native Equation Fallback::{spec.id}")

    alternate = etree.Element(f"{{{powerpoint_math.MARKUP_COMPATIBILITY_NS}}}AlternateContent", nsmap={"mc": powerpoint_math.MARKUP_COMPATIBILITY_NS})
    choice = etree.SubElement(alternate, f"{{{powerpoint_math.MARKUP_COMPATIBILITY_NS}}}Choice", Requires="a14", nsmap={"a14": A14})
    parent.replace(slot, alternate)
    choice.append(slot)
    fallback = etree.SubElement(alternate, f"{{{powerpoint_math.MARKUP_COMPATIBILITY_NS}}}Fallback")
    fallback.append(fallback_shape)


def _append_note_source(
    files: dict[str, bytes], slide_path: str, spec: EquationSpec, parser: etree.XMLParser
) -> None:
    try:
        note_path = notes_part_path(files, slide_path)
    except KeyError as error:
        raise NotesNotFoundError(slide=spec.slide) from error
    if note_path not in files:
        raise NotesNotFoundError(slide=spec.slide)
    root = etree.fromstring(files[note_path], parser)
    bodies = root.xpath(
        ".//p:sp[p:nvSpPr/p:nvPr/p:ph[@type='body']]/p:txBody",
        namespaces=NS,
    )
    if not bodies:
        raise NotesNotFoundError(slide=spec.slide)
    marker = f"Native PowerPoint equation source (LaTeX): {spec.id} = {spec.latex}"
    existing = "".join(root.xpath(".//a:t/text()", namespaces=NS))
    if marker in existing:
        return
    paragraph = etree.SubElement(bodies[0], f"{{{A}}}p")
    run = etree.SubElement(paragraph, f"{{{A}}}r")
    etree.SubElement(run, f"{{{A}}}rPr", lang="en-US", dirty="0")
    etree.SubElement(run, f"{{{A}}}t").text = marker
    etree.SubElement(paragraph, f"{{{A}}}endParaRPr", lang="en-US", dirty="0")
    files[note_path] = etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def apply_manifest(
    target_path: Path,
    manifest_path: Path,
    output_path: Path,
    xslt_path: Path | None = None,
    notes_only: bool = False,
) -> int:
    manifest = _load_manifest(manifest_path)
    transform_path = resolve_xslt(xslt_path, manifest.xslt_path)
    parser = etree.XMLParser(remove_blank_text=False)
    with ZipFile(target_path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}

    roots: dict[str, etree._Element] = {}
    for spec in manifest.equations:
        slide_path = slide_part_path(files, spec.slide)
        if notes_only:
            _append_note_source(files, slide_path, spec, parser)
            continue
        root = roots.get(slide_path)
        if root is None:
            root = etree.fromstring(files[slide_path], parser)
            roots[slide_path] = root
        _replace_slot(root, spec, _latex_to_omml(spec.latex, transform_path))
        _append_note_source(files, slide_path, spec, parser)

    for slide_path, root in roots.items():
        files[slide_path] = etree.tostring(
            root, xml_declaration=True, encoding="UTF-8"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output_path.parent, suffix=".pptx", delete=False) as handle:
        temporary_path = Path(handle.name)
    with ZipFile(temporary_path, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    temporary_path.replace(output_path)
    return len(manifest.equations)


def main(
    target: Path,
    manifest: Path,
    output: Path,
    notes_only: bool = typer.Option(False, "--notes-only"),
) -> None:
    count = apply_manifest(target, manifest, output, notes_only=notes_only)
    noun = "equation provenance records" if notes_only else "native equations"
    typer.echo(f"wrote {output} with {count} {noun}")


if __name__ == "__main__":
    typer.run(main)
