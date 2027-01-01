"""OOXML constants, palette tokens, and XML shape primitives for init_deck."""

from __future__ import annotations

import copy

from lxml import etree
from v4.theme import colors, load_tokens
from powerpoint_math import MARKUP_COMPATIBILITY_NS as MC_NS
from powerpoint_math import MATH_NS as M_NS

A14_NS = "http://schemas.microsoft.com/office/drawing/2010/main"

P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

SLIDE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
LAYOUT_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
NOTES_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"
NOTES_MASTER_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster"
)
SLIDE_CT = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
NOTES_CT = "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"

NS = {"p": P_NS, "a": A_NS, "r": R_NS, "rel": REL_NS, "ct": CT_NS}

_THEME = load_tokens()
FONT_MAIN = _THEME["type"]["font_main"]
FONT_LIGHT = _THEME["type"]["font_light"]
WHITE = colors(_THEME)["canvas"].lstrip("#")

# Legacy /2 runs and tables keep their published defaults. Editorial callers pass the theme.
NAVY, INK = "23457A", "111111"  # PACKAGE_GOLDEN
FILL_CARD, BORDER_SUBTLE = "F4F7FB", "B8C4D4"  # PACKAGE_GOLDEN

DEFAULT_STARTER_LAYOUTS = (
    "cover",
    "claim-dag",
    "claim-diagram",
    "claim-graph",
    "claim-table",
    "claim-equation",
    "conclusion",
)


class InitDeckError(ValueError):
    """Raised on invalid template layout names, DAG cycles, or missing baseline."""


def _xml_bytes(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _sub(parent: etree._Element, ns: str, tag: str, **attrib: str) -> etree._Element:
    return etree.SubElement(parent, f"{{{ns}}}{tag}", attrib)


def _strip_safe_area_guide(slide_root: etree._Element) -> None:
    """Remove the non-rendered '직사각형 8' safe-area guide shape per reference-template.md."""
    for sp in slide_root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='직사각형 8']]", namespaces=NS):
        parent = sp.getparent()
        if parent is not None:
            parent.remove(sp)


def _next_shape_id(slide_root: etree._Element) -> int:
    ids = [
        int(str(val))
        for val in slide_root.xpath(".//p:cNvPr/@id", namespaces=NS)
        if str(val).isdigit()
    ]
    return (max(ids) if ids else 1) + 1


def _clear_body_shapes(slide_root: etree._Element, *, keep_header: bool) -> None:
    sp_tree = slide_root.find(f"{{{P_NS}}}cSld/{{{P_NS}}}spTree")
    if sp_tree is None:
        raise InitDeckError("Baseline slide has no spTree")
    keep_names = (
        {"section-number", "section-separator", "section-name", "title-band", "page-number"}
        if keep_header
        else {"page-number"}
    )
    for child in list(sp_tree):
        tag = etree.QName(child).localname
        if tag in ("nvGrpSpPr", "grpSpPr"):
            continue
        nv = child.find(f"{{{P_NS}}}nvSpPr/{{{P_NS}}}cNvPr")
        name = nv.get("name", "") if nv is not None else ""
        if name not in keep_names:
            sp_tree.remove(child)


def _set_shape_text(
    slide_root: etree._Element,
    name: str,
    text: str,
    *,
    sz: int | None = None,
    bold: bool | None = None,
    color: str | None = None,
    font: str | None = None,
    width: int | None = None,
) -> None:
    matches = slide_root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name=$name]]", namespaces=NS, name=name)
    if not matches:
        return
    sp = matches[0]
    if name == "section-name":
        ext = sp.find(f"{{{P_NS}}}spPr/{{{A_NS}}}xfrm/{{{A_NS}}}ext")
        if ext is not None:
            ext.set("cx", str(width) if width is not None else "5600000")
    tx = sp.find(f"{{{P_NS}}}txBody")
    if tx is None:
        return
    rpr_ref = tx.find(f".//{{{A_NS}}}rPr")
    font_name = font or FONT_MAIN
    eff_sz = str(sz) if sz is not None else (rpr_ref.get("sz", "2000") if rpr_ref is not None else "2000")
    eff_b = ("1" if bold else "0") if bold is not None else (rpr_ref.get("b", "0") if rpr_ref is not None else "0")
    ppr = tx.find(f"{{{A_NS}}}p/{{{A_NS}}}pPr")
    for p in list(tx.findall(f"{{{A_NS}}}p")):
        tx.remove(p)
    p = _sub(tx, A_NS, "p")
    if ppr is not None:
        p.append(copy.deepcopy(ppr))
    r = _sub(p, A_NS, "r")
    rpr = _sub(r, A_NS, "rPr", lang="en-US", altLang="ko-KR", sz=eff_sz, b=eff_b, dirty="0")
    if color is not None:
        fill = _sub(rpr, A_NS, "solidFill")
        _sub(fill, A_NS, "srgbClr", val=color)
    elif rpr_ref is not None:
        old_fill = rpr_ref.find(f"{{{A_NS}}}solidFill")
        if old_fill is not None:
            rpr.append(copy.deepcopy(old_fill))
    _sub(rpr, A_NS, "latin", typeface=font_name)
    _sub(rpr, A_NS, "ea", typeface=font_name)
    _sub(rpr, A_NS, "cs", typeface=font_name)
    t = _sub(r, A_NS, "t")
    t.text = text
    _sub(p, A_NS, "endParaRPr", lang="ko-KR", sz=eff_sz, b=eff_b, dirty="0")


def _update_page_number(slide_root: etree._Element, slide_num: int) -> None:
    for fld in slide_root.xpath(".//p:sp[p:nvSpPr/p:cNvPr[@name='page-number']]//a:fld/a:t", namespaces=NS):
        fld.text = str(slide_num)


def _add_rect(
    slide_root: etree._Element,
    name: str,
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    fill: str | None = None,
    border: str | None = None,
    border_w: int = 12700,
    dash: str | None = None,
    rounded: bool = False,
) -> int:
    sp_tree = slide_root.find(f"{{{P_NS}}}cSld/{{{P_NS}}}spTree")
    assert sp_tree is not None
    sid = _next_shape_id(slide_root)
    sp = _sub(sp_tree, P_NS, "sp")
    nv = _sub(sp, P_NS, "nvSpPr")
    _sub(nv, P_NS, "cNvPr", id=str(sid), name=name)
    _sub(nv, P_NS, "cNvSpPr")
    _sub(nv, P_NS, "nvPr")

    sp_pr = _sub(sp, P_NS, "spPr")
    xfrm = _sub(sp_pr, A_NS, "xfrm")
    _sub(xfrm, A_NS, "off", x=str(x), y=str(y))
    _sub(xfrm, A_NS, "ext", cx=str(w), cy=str(h))
    geom = _sub(sp_pr, A_NS, "prstGeom", prst="roundRect" if rounded else "rect")
    av = _sub(geom, A_NS, "avLst")
    if rounded:
        _sub(av, A_NS, "gd", name="adj", fmla="val 6000")

    if fill:
        sf = _sub(sp_pr, A_NS, "solidFill")
        _sub(sf, A_NS, "srgbClr", val=fill)
    else:
        _sub(sp_pr, A_NS, "noFill")

    ln = _sub(sp_pr, A_NS, "ln", w=str(border_w if border else 0))
    if border:
        lsf = _sub(ln, A_NS, "solidFill")
        _sub(lsf, A_NS, "srgbClr", val=border)
        if dash:
            _sub(ln, A_NS, "prstDash", val=dash)
    else:
        _sub(ln, A_NS, "noFill")
    return sid


def _inline_math_run(text: str, opts: dict[str, object]) -> etree._Element:
    """One `$...$` span as editable Office Math, with the readable text as the mc:Fallback.

    `a14:m` wraps `m:oMath` with no `m:oMathPara`: an Office Math *paragraph* would break the
    sentence onto its own line, which is what the display-equation slot path is for.
    Renderers that do not understand the a14 extension (LibreOffice, the PDF contact sheet)
    draw the fallback run instead, so the slide still reads.
    """
    alternate = etree.Element(f"{{{MC_NS}}}AlternateContent", nsmap={"mc": MC_NS})
    choice = etree.SubElement(
        alternate, f"{{{MC_NS}}}Choice", {"Requires": "a14"}, nsmap={"a14": A14_NS}
    )
    wrapper = etree.SubElement(choice, f"{{{A14_NS}}}m", nsmap={"a14": A14_NS, "m": M_NS})
    wrapper.append(copy.deepcopy(opts["omml"]))
    fallback = _sub(alternate, MC_NS, "Fallback")
    plain = dict(opts)
    plain.pop("omml", None)
    fallback.append(_text_run(text, plain))
    return alternate


def _text_run(text: str, opts: dict[str, object]) -> etree._Element:
    sz = str(opts.get("sz", "2000"))
    bold = str(opts.get("b", "0"))
    color = str(opts.get("color", INK))
    font = str(opts.get("font", FONT_LIGHT if bold == "0" and int(sz) >= 2000 else FONT_MAIN))
    r = etree.Element(f"{{{A_NS}}}r")
    rpr = _sub(r, A_NS, "rPr", lang="en-US", altLang="ko-KR", sz=sz, b=bold, dirty="0")
    sf = _sub(rpr, A_NS, "solidFill")
    _sub(sf, A_NS, "srgbClr", val=color)
    _sub(rpr, A_NS, "latin", typeface=font)
    _sub(rpr, A_NS, "ea", typeface=font)
    _sub(rpr, A_NS, "cs", typeface=font)
    t = _sub(r, A_NS, "t")
    t.text = text
    return r


def _append_paragraph(
    tx_body: etree._Element,
    runs: list[tuple[str, dict[str, object]]],
    *,
    align: str = "l",
    space_after_pt: int = 4,
    bullet: bool = False,
) -> None:
    p = _sub(tx_body, A_NS, "p")
    ppr = _sub(p, A_NS, "pPr", algn=align)
    if space_after_pt > 0:
        sa = _sub(ppr, A_NS, "spcAft")
        _sub(sa, A_NS, "spcPts", val=str(space_after_pt * 100))
    if bullet:
        ppr.set("marL", "228600")
        ppr.set("indent", "-228600")
        _sub(ppr, A_NS, "buFont", typeface=FONT_MAIN)
        _sub(ppr, A_NS, "buChar", char="•")
    last_sz = "2000"
    for text, opts in runs:
        last_sz = str(opts.get("sz", "2000"))
        p.append(_inline_math_run(text, opts) if opts.get("omml") is not None else _text_run(text, opts))
    _sub(p, A_NS, "endParaRPr", lang="ko-KR", sz=last_sz, dirty="0")


def _add_textbox(
    slide_root: etree._Element,
    name: str,
    x: int,
    y: int,
    w: int,
    h: int,
    paragraphs: list[tuple[list[tuple[str, dict[str, str]]], dict[str, object]]],
    *,
    fill: str | None = None,
    border: str | None = None,
    border_w: int = 12700,
    dash: str | None = None,
    rounded: bool = False,
    anchor: str = "t",
    pad_lr: int = 91440,
    pad_tb: int = 68580,
) -> int:
    sp_tree = slide_root.find(f"{{{P_NS}}}cSld/{{{P_NS}}}spTree")
    assert sp_tree is not None
    sid = _next_shape_id(slide_root)
    sp = _sub(sp_tree, P_NS, "sp")
    nv = _sub(sp, P_NS, "nvSpPr")
    _sub(nv, P_NS, "cNvPr", id=str(sid), name=name)
    _sub(nv, P_NS, "cNvSpPr", txBox="1" if not (fill or border) else "0")
    _sub(nv, P_NS, "nvPr")

    sp_pr = _sub(sp, P_NS, "spPr")
    xfrm = _sub(sp_pr, A_NS, "xfrm")
    _sub(xfrm, A_NS, "off", x=str(x), y=str(y))
    _sub(xfrm, A_NS, "ext", cx=str(w), cy=str(h))
    geom = _sub(sp_pr, A_NS, "prstGeom", prst="roundRect" if rounded else "rect")
    av = _sub(geom, A_NS, "avLst")
    if rounded:
        _sub(av, A_NS, "gd", name="adj", fmla="val 6000")

    if fill:
        sf = _sub(sp_pr, A_NS, "solidFill")
        _sub(sf, A_NS, "srgbClr", val=fill)
    else:
        _sub(sp_pr, A_NS, "noFill")

    ln = _sub(sp_pr, A_NS, "ln", w=str(border_w if border else 0))
    if border:
        lsf = _sub(ln, A_NS, "solidFill")
        _sub(lsf, A_NS, "srgbClr", val=border)
        if dash:
            _sub(ln, A_NS, "prstDash", val=dash)
    else:
        _sub(ln, A_NS, "noFill")

    tx = _sub(sp, P_NS, "txBody")
    _sub(
        tx,
        A_NS,
        "bodyPr",
        wrap="square",
        anchor=anchor,
        lIns=str(pad_lr),
        rIns=str(pad_lr),
        tIns=str(pad_tb),
        bIns=str(pad_tb),
    )
    _sub(tx, A_NS, "lstStyle")
    for runs, p_opts in paragraphs:
        _append_paragraph(
            tx,
            runs,
            align=str(p_opts.get("align", "l")),
            space_after_pt=int(p_opts.get("space_after", 4)),
            bullet=bool(p_opts.get("bullet", False)),
        )
    return sid


def _add_arrow_connector(
    slide_root: etree._Element,
    name: str,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    *,
    src_id: int | None = None,
    src_idx: int = 3,
    dst_id: int | None = None,
    dst_idx: int = 1,
    color: str = NAVY,
    width: int = 22860,
) -> int:
    sp_tree = slide_root.find(f"{{{P_NS}}}cSld/{{{P_NS}}}spTree")
    assert sp_tree is not None
    sid = _next_shape_id(slide_root)
    cxn = _sub(sp_tree, P_NS, "cxnSp")
    nv = _sub(cxn, P_NS, "nvCxnSpPr")
    _sub(nv, P_NS, "cNvPr", id=str(sid), name=name)
    cnv_cxn = _sub(nv, P_NS, "cNvCxnSpPr")
    if src_id is not None:
        _sub(cnv_cxn, A_NS, "stCxn", id=str(src_id), idx=str(src_idx))
    if dst_id is not None:
        _sub(cnv_cxn, A_NS, "endCxn", id=str(dst_id), idx=str(dst_idx))
    _sub(nv, P_NS, "nvPr")

    sp_pr = _sub(cxn, P_NS, "spPr")
    off_x, off_y = min(x1, x2), min(y1, y2)
    ext_x, ext_y = abs(x2 - x1), abs(y2 - y1)
    xfrm_attrs: dict[str, str] = {}
    if x2 < x1:
        xfrm_attrs["flipH"] = "1"
    if y2 < y1:
        xfrm_attrs["flipV"] = "1"
    xfrm = _sub(sp_pr, A_NS, "xfrm", **xfrm_attrs)
    _sub(xfrm, A_NS, "off", x=str(off_x), y=str(off_y))
    _sub(xfrm, A_NS, "ext", cx=str(ext_x), cy=str(ext_y))
    geom = _sub(sp_pr, A_NS, "prstGeom", prst="straightConnector1")
    _sub(geom, A_NS, "avLst")

    ln = _sub(sp_pr, A_NS, "ln", w=str(width))
    sf = _sub(ln, A_NS, "solidFill")
    _sub(sf, A_NS, "srgbClr", val=color)
    _sub(ln, A_NS, "tailEnd", type="triangle", w="med", len="med")
    return sid


def _add_table(
    slide_root: etree._Element,
    name: str,
    x: int,
    y: int,
    w: int,
    h: int,
    headers: list[object],
    rows: list[list[object]],
    col_widths: list[int] | None = None,
    *,
    sz: str = "2000",
    row_heights: list[int] | None = None,
    pad_tb: int = 68580,
    editorial_colors: dict[str, str] | None = None,
) -> int:
    """Build a native table. A cell is a string, or a run list so a cell can carry inline maths.

    PowerPoint treats a row height as a minimum and grows a row its text overflows, so a caller
    that must keep the frame inside a panel passes `row_heights` measured from the wrapped text.
    """
    sp_tree = slide_root.find(f"{{{P_NS}}}cSld/{{{P_NS}}}spTree")
    assert sp_tree is not None
    sid = _next_shape_id(slide_root)
    ncols = len(headers)
    if col_widths is None:
        each = w // ncols
        col_widths = [each] * (ncols - 1) + [w - each * (ncols - 1)]
    all_rows = [headers, *rows]
    if row_heights is not None and len(row_heights) != len(all_rows):
        raise InitDeckError(f"row_heights has {len(row_heights)} entries for {len(all_rows)} rows")
    row_h = h // len(all_rows)

    gf = _sub(sp_tree, P_NS, "graphicFrame")
    nv = _sub(gf, P_NS, "nvGraphicFramePr")
    _sub(nv, P_NS, "cNvPr", id=str(sid), name=name)
    cngf = _sub(nv, P_NS, "cNvGraphicFramePr")
    _sub(cngf, A_NS, "graphicFrameLocks", noGrp="1")
    _sub(nv, P_NS, "nvPr")

    xfrm = _sub(gf, P_NS, "xfrm")
    _sub(xfrm, A_NS, "off", x=str(x), y=str(y))
    _sub(xfrm, A_NS, "ext", cx=str(w), cy=str(h))

    graphic = _sub(gf, A_NS, "graphic")
    gdata = _sub(graphic, A_NS, "graphicData", uri="http://schemas.openxmlformats.org/drawingml/2006/table")
    tbl = _sub(gdata, A_NS, "tbl")
    _sub(tbl, A_NS, "tblPr", firstRow="1", bandRow="0" if editorial_colors else "1")
    grid = _sub(tbl, A_NS, "tblGrid")
    for cw in col_widths:
        _sub(grid, A_NS, "gridCol", w=str(cw))

    for r_idx, row_vals in enumerate(all_rows):
        tr = _sub(tbl, A_NS, "tr", h=str(row_heights[r_idx] if row_heights else row_h))
        is_hdr = r_idx == 0
        bg = NAVY if is_hdr else (FILL_CARD if r_idx % 2 == 1 else WHITE)
        fg = WHITE if is_hdr else INK
        if editorial_colors:
            fg = editorial_colors["navy" if is_hdr else "ink"]
        for cell_txt in row_vals:
            tc = _sub(tr, A_NS, "tc")
            tx = _sub(tc, A_NS, "txBody")
            _sub(tx, A_NS, "bodyPr")
            _sub(tx, A_NS, "lstStyle")
            base = {"sz": sz, "b": "1" if is_hdr else "0", "color": fg,
                    "font": FONT_MAIN if is_hdr else FONT_LIGHT}
            cell_runs = (
                [(text, {**base, **opts}) for text, opts in cell_txt]
                if isinstance(cell_txt, list)
                else [(cell_txt, base)]
            )
            _append_paragraph(tx, cell_runs, align="l", space_after_pt=0)
            tc_pr = _sub(tc, A_NS, "tcPr", marL="109728", marR="109728",
                         marT=str(pad_tb), marB=str(pad_tb), anchor="ctr")
            for edge in ("lnL", "lnR", "lnT", "lnB"):
                ln = _sub(tc_pr, A_NS, edge, w="9525", cap="flat", cmpd="sng", algn="ctr")
                if editorial_colors and edge in ("lnL", "lnR"):
                    _sub(ln, A_NS, "noFill")
                    continue
                lsf = _sub(ln, A_NS, "solidFill")
                _sub(lsf, A_NS, "srgbClr", val=editorial_colors["rule"] if editorial_colors else BORDER_SUBTLE)
            if editorial_colors:
                _sub(tc_pr, A_NS, "noFill")
            else:
                sf = _sub(tc_pr, A_NS, "solidFill")
                _sub(sf, A_NS, "srgbClr", val=bg)
    return sid
