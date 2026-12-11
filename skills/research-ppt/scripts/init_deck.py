#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "lxml>=5",
# ]
# ///
# ─── How to run ───
# PYTHONDONTWRITEBYTECODE=1 uv run --python 3.13 --with lxml python3 -B skills/research-ppt/scripts/init_deck.py --build-template-pack

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import uuid
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from deck_layouts import (
    AVAILABLE_LAYOUTS,
    _build_slide,
    _default_dag_nodes,
    _validate_and_order_dag,
)
from vault_root import resolve_vault
from deck_ooxml import (
    A_NS,
    CT_NS,
    DEFAULT_STARTER_LAYOUTS,
    LAYOUT_REL_TYPE,
    NOTES_CT,
    NOTES_MASTER_REL_TYPE,
    NOTES_REL_TYPE,
    NS,
    P_NS,
    R_NS,
    REL_NS,
    SLIDE_CT,
    SLIDE_REL_TYPE,
    InitDeckError,
    _sub,
    _xml_bytes,
)

__all__ = [
    "AVAILABLE_LAYOUTS",
    "A_NS",
    "CT_NS",
    "DEFAULT_BASELINE_PPTX",
    "DEFAULT_STARTER_LAYOUTS",
    "DEFAULT_TEMPLATE_PACK_PPTX",
    "NS",
    "P_NS",
    "REL_NS",
    "R_NS",
    "TASK_LEDGER_TEMPLATE",
    "VAULT_ROOT",
    "InitDeckError",
    "_build_slide",
    "_default_dag_nodes",
    "_validate_and_order_dag",
    "main",
    "write_task_ledger",
]

VAULT_ROOT = resolve_vault()  # None without a vault: --baseline (and --out for the pack) must then be given
DEFAULT_BASELINE_PPTX = VAULT_ROOT / "SecondBrain/ppt/research-ppt-header-template.pptx" if VAULT_ROOT else None
DEFAULT_TEMPLATE_PACK_PPTX = VAULT_ROOT / "SecondBrain/ppt/research-ppt-template-pack.pptx" if VAULT_ROOT else None
TASK_LEDGER_TEMPLATE = Path(__file__).resolve().parents[1] / "references/task-ledger.md"


def _build_package(
    baseline_pptx: Path,
    out_pptx: Path,
    slide_specs: list[tuple[str, dict[str, object]]],
    *,
    deck_title: str,
    dag_nodes: list[dict[str, object]] | None = None,
) -> None:
    if not baseline_pptx.is_file():
        raise InitDeckError(f"Baseline template not found: {baseline_pptx}")
    if not slide_specs:
        raise InitDeckError("At least one slide archetype is required")

    with ZipFile(baseline_pptx, "r") as zin:
        files = {name: zin.read(name) for name in zin.namelist()}

    base_slide_xml = files["ppt/slides/slide1.xml"]
    base_slide_rels = files["ppt/slides/_rels/slide1.xml.rels"]
    base_notes_xml = files["ppt/notesSlides/notesSlide1.xml"]
    base_notes_rels = files["ppt/notesSlides/_rels/notesSlide1.xml.rels"]

    # Remove old slides, slide rels, notesSlides, notesSlide rels before regenerating 1..N
    for key in list(files.keys()):
        if key.startswith(("ppt/slides/", "ppt/notesSlides/")):
            del files[key]

    pres_root = etree.fromstring(files["ppt/presentation.xml"])
    pres_rels_root = etree.fromstring(files["ppt/_rels/presentation.xml.rels"])
    ct_root = etree.fromstring(files["[Content_Types].xml"])

    # Clean existing slide rels and rebuild sldIdLst
    for rel in list(pres_rels_root):
        if rel.get("Type") == SLIDE_REL_TYPE:
            pres_rels_root.remove(rel)
    used_rids = {
        int(rel.get("Id", "rId0")[3:])
        for rel in pres_rels_root
        if rel.get("Id", "").startswith("rId") and rel.get("Id", "")[3:].isdigit()
    }
    next_rid = max(used_rids, default=1) + 1

    sld_id_lst = pres_root.find(f"{{{P_NS}}}sldIdLst")
    if sld_id_lst is None:
        sld_id_lst = _sub(pres_root, P_NS, "sldIdLst")
    for child in list(sld_id_lst):
        sld_id_lst.remove(child)

    for ov in list(ct_root.findall(f"{{{CT_NS}}}Override")):
        part = ov.get("PartName", "")
        if part.startswith(("/ppt/slides/", "/ppt/notesSlides/")):
            ct_root.remove(ov)

    section_counter = 0
    for idx, (kind, spec) in enumerate(slide_specs, start=1):
        if kind == "section":
            section_counter += 1
        elif kind == "conclusion":
            section_counter = max(section_counter, 1)
        sec_str = f"{max(section_counter, 1):02d}"
        slide_bytes, notes_text = _build_slide(
            base_slide_xml,
            kind,
            idx,
            deck_title=deck_title,
            section_num=str(spec.get("section_num") or sec_str),
            section_name=str(spec.get("section_name") or spec.get("role") or kind.replace("-", " ").title()),
            headline=str(spec["headline"]) if spec.get("headline") else None,
            dag_nodes=dag_nodes,
            slide_spec=spec,
        )
        slide_part = f"ppt/slides/slide{idx}.xml"
        notes_part = f"ppt/notesSlides/notesSlide{idx}.xml"
        files[slide_part] = slide_bytes

        # Update slide rels -> notesSlide{idx}.xml
        s_rels = etree.fromstring(base_slide_rels)
        for rel in s_rels:
            if rel.get("Type") == NOTES_REL_TYPE:
                rel.set("Target", f"../notesSlides/notesSlide{idx}.xml")
            elif rel.get("Type") == LAYOUT_REL_TYPE:
                rel.set("Target", "../slideLayouts/slideLayout1.xml")
        files[f"ppt/slides/_rels/slide{idx}.xml.rels"] = _xml_bytes(s_rels)

        # Update notesSlide XML & rels
        n_root = etree.fromstring(base_notes_xml)
        body_tx = n_root.xpath(".//p:sp[p:nvSpPr/p:nvPr/p:ph[@type='body']]/p:txBody", namespaces=NS)
        if body_tx:
            tx = body_tx[0]
            for p_old in list(tx.findall(f"{{{A_NS}}}p")):
                tx.remove(p_old)
            for line in notes_text.splitlines():
                p = _sub(tx, A_NS, "p")
                r = _sub(p, A_NS, "r")
                t = _sub(r, A_NS, "t")
                t.text = line
        files[notes_part] = _xml_bytes(n_root)

        n_rels = etree.fromstring(base_notes_rels)
        for rel in n_rels:
            if rel.get("Type") == SLIDE_REL_TYPE:
                rel.set("Target", f"../slides/slide{idx}.xml")
            elif rel.get("Type") == NOTES_MASTER_REL_TYPE:
                rel.set("Target", "../notesMasters/notesMaster1.xml")
        files[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = _xml_bytes(n_rels)

        rid = f"rId{next_rid}"
        next_rid += 1
        _sub(pres_rels_root, REL_NS, "Relationship", Id=rid, Type=SLIDE_REL_TYPE, Target=f"slides/slide{idx}.xml")
        sld_id_el = _sub(sld_id_lst, P_NS, "sldId", id=str(255 + idx))
        sld_id_el.set(f"{{{R_NS}}}id", rid)

        _sub(ct_root, CT_NS, "Override", PartName=f"/{slide_part}", ContentType=SLIDE_CT)
        _sub(ct_root, CT_NS, "Override", PartName=f"/{notes_part}", ContentType=NOTES_CT)

    files["ppt/presentation.xml"] = _xml_bytes(pres_root)
    files["ppt/_rels/presentation.xml.rels"] = _xml_bytes(pres_rels_root)
    files["[Content_Types].xml"] = _xml_bytes(ct_root)

    if "docProps/app.xml" in files:
        app_root = etree.fromstring(files["docProps/app.xml"])
        for tag_name in ("Slides", "Notes"):
            for el in app_root.iter():
                if etree.QName(el).localname == tag_name:
                    el.text = str(len(slide_specs))
        files["docProps/app.xml"] = _xml_bytes(app_root)

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=str(out_pptx.parent), suffix=".pptx", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with ZipFile(tmp_path, "w", compression=ZIP_DEFLATED) as zout:
            for part_name, payload in files.items():
                zout.writestr(part_name, payload)
        os.replace(tmp_path, out_pptx)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def write_task_ledger(ledger_dir: Path, title: str, dag_nodes: list[dict[str, object]]) -> Path:
    ledger_dir.mkdir(parents=True, exist_ok=True)
    out = ledger_dir / "ppt-task-ledger.txt"
    run_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    dag_lines = "\n".join(
        f"- {n['id']} [{n.get('slide_ref', '')}] ({n.get('exhibit', 'visual')}, deps={n.get('depends_on', [])}): {n['claim']}"
        for n in dag_nodes
    )
    content = (
        f"# Task Ledger (run_id: {run_id})\n\n"
        f"- Deck title: {title}\n"
        f"- Purpose profile: research update\n"
        f"- Technical-depth profile: research update depth\n"
        f"- Argument rules: one sentence = one slide; visual exhibit required; Slide 2 Claim DAG\n\n"
        f"### Claim DAG (Slide 2)\n{dag_lines}\n\n"
        f"### Known\n- Header template geometry + 20 pt prose floor verified.\n\n"
        f"### Unknown\n- User experimental figures / exact claim sentences pending fill.\n\n"
        f"### Needs verification\n- PowerPoint 1D<->2D OMML round-trip, rendered slide PNG visual check.\n\n"
        f"### Excluded\n- Image-only slides, sub-20 pt body prose, external web fabrication.\n"
    )
    out.write_text(content, encoding="utf-8")
    return out


def _specs_from_dag_json(dag_path: Path, slides_override: list[str] | None) -> tuple[str, list[dict[str, object]], list[tuple[str, dict[str, object]]]]:
    raw = json.loads(dag_path.read_text(encoding="utf-8"))
    title = str(raw.get("title") or "Research Deck")
    nodes = list(raw.get("nodes") or [])
    ordered, _ = _validate_and_order_dag(nodes)

    if slides_override is not None:
        return title, ordered, [(s, {}) for s in slides_override]

    specs: list[tuple[str, dict[str, object]]] = [
        ("cover", {"subtitle": raw.get("core_message", ""), "meta": raw.get("meta", "")}),
        ("claim-dag", {"headline": raw.get("dag_headline") or f"Argument Map: {len(ordered)} Claims Support the Core Thesis"}),
    ]
    for idx, node in enumerate(ordered, start=3):
        node.setdefault("slide_ref", f"S{idx}")
        exh = str(node.get("layout") or f"claim-{node.get('exhibit', 'diagram')}")
        if exh not in AVAILABLE_LAYOUTS:
            exh = "claim-diagram"
        specs.append((exh, {"headline": str(node["claim"]), "section_name": str(node.get("role", "Evidence")), **node}))
    specs.append(("conclusion", {"headline": raw.get("conclusion_headline") or "Conclusions: Supported Claims and Next Validation Decision"}))
    return title, ordered, specs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap multi-layout Claim-DAG research PPTX decks cleanly via Direct OOXML.")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE_PPTX, help="1-slide canonical header template PPTX")
    parser.add_argument("--build-template-pack", action="store_true", help="Rebuild SecondBrain/ppt/research-ppt-template-pack.pptx (all 8 archetypes)")
    parser.add_argument("--out", type=Path, help="Destination PPTX path")
    parser.add_argument("--title", default="Single-Sentence Core Thesis of Research Update", help="Deck cover title")
    parser.add_argument("--slides", help=f"Comma-separated layouts from {','.join(AVAILABLE_LAYOUTS)}")
    parser.add_argument("--dag-spec", type=Path, help="Optional JSON defining Claim DAG nodes + slides")
    parser.add_argument("--ledger-dir", type=Path, help="Optional workspace directory for ppt-task-ledger.txt")
    args = parser.parse_args(argv)
    if args.baseline is None:
        parser.error("no vault with SecondBrain/ppt/PROJECT.md found: pass --baseline PATH or set VAULT_ROOT")

    if args.build_template_pack:
        out_path = args.out or DEFAULT_TEMPLATE_PACK_PPTX
        if out_path is None:
            parser.error("no vault found for the default template pack: pass --out PATH")
        nodes = _default_dag_nodes()
        specs = [(k, {}) for k in AVAILABLE_LAYOUTS]
        _build_package(args.baseline, out_path, specs, deck_title="Research PPT Starter Pack — One Sentence = One Slide + Claim DAG", dag_nodes=nodes)
        print(f"Built multi-layout template pack ({len(specs)} slides): {out_path}")
        return 0

    if not args.out:
        parser.error("Provide --out PATH or --build-template-pack")

    slides_override = None
    if args.slides:
        slides_override = [s.strip() for s in args.slides.split(",") if s.strip()]
        invalid = [s for s in slides_override if s not in AVAILABLE_LAYOUTS]
        if invalid:
            raise InitDeckError(f"Unknown layouts: {invalid}. Valid: {AVAILABLE_LAYOUTS}")

    if args.dag_spec:
        title, nodes, specs = _specs_from_dag_json(args.dag_spec, slides_override)
    else:
        title = args.title
        nodes = _default_dag_nodes()
        chosen = slides_override or list(DEFAULT_STARTER_LAYOUTS)
        specs = [(s, {}) for s in chosen]

    _build_package(args.baseline, args.out, specs, deck_title=title, dag_nodes=nodes)
    print(f"Initialized starter deck ({len(specs)} slides): {args.out}")
    if args.ledger_dir:
        ledger_path = write_task_ledger(args.ledger_dir, title, nodes)
        print(f"Created task ledger: {ledger_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
