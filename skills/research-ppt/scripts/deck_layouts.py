"""Claim-DAG validation and the eight modular slide-layout renderers for init_deck."""

from __future__ import annotations

from collections.abc import Callable

from deck_ooxml import (
    BORDER_SUBTLE,
    BORDER_WARN,
    FILL_CARD,
    FILL_SOFT,
    FILL_WARN,
    FONT_LIGHT,
    FONT_MAIN,
    INK,
    INK_WARN,
    MUTED,
    NAVY,
    NAVY_BAR,
    SAFE_W,
    SAFE_X,
    SAFE_Y,
    SLATE,
    WHITE,
    InitDeckError,
    _add_arrow_connector,
    _add_rect,
    _add_table,
    _add_textbox,
    _clear_body_shapes,
    _set_shape_text,
    _strip_safe_area_guide,
    _update_page_number,
    _xml_bytes,
)
from lxml import etree


def _validate_and_order_dag(nodes: list[dict[str, object]]) -> tuple[list[dict[str, object]], dict[str, int]]:
    """Topologically validate DAG nodes (refuse unknown deps or cycles) and compute depth level."""
    by_id: dict[str, dict[str, object]] = {}
    for n in nodes:
        nid = str(n.get("id", "")).strip()
        if not nid or nid in by_id:
            raise InitDeckError(f"Duplicate or empty DAG node id: {nid!r}")
        by_id[nid] = n

    indeg: dict[str, int] = {nid: 0 for nid in by_id}
    children: dict[str, list[str]] = {nid: [] for nid in by_id}
    for nid, n in by_id.items():
        deps = [str(d) for d in (n.get("depends_on") or [])]
        for dep in deps:
            if dep not in by_id:
                raise InitDeckError(f"DAG node {nid!r} depends on unknown node {dep!r}")
            indeg[nid] += 1
            children[dep].append(nid)

    queue = [nid for nid, deg in indeg.items() if deg == 0]
    order: list[dict[str, object]] = []
    depth: dict[str, int] = {nid: 0 for nid in queue}
    while queue:
        cur = queue.pop(0)
        order.append(by_id[cur])
        for nxt in children[cur]:
            depth[nxt] = max(depth.get(nxt, 0), depth[cur] + 1)
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)

    if len(order) != len(by_id):
        raise InitDeckError("Claim DAG specification contains a cycle; claims must form an acyclic DAG")
    return order, depth


def _default_dag_nodes() -> list[dict[str, object]]:
    return [
        {
            "id": "C1",
            "slide_ref": "S4",
            "role": "Premise",
            "claim": "Baseline misses rare regime",
            "depends_on": [],
            "exhibit": "diagram",
        },
        {
            "id": "C2",
            "slide_ref": "S4",
            "role": "Mechanism",
            "claim": "Update stabilizes state x_t",
            "depends_on": ["C1"],
            "exhibit": "diagram",
        },
        {
            "id": "C3",
            "slide_ref": "S7",
            "role": "Theory",
            "claim": "Bound limits step error",
            "depends_on": ["C1"],
            "exhibit": "equation",
        },
        {
            "id": "C4",
            "slide_ref": "S5–S6",
            "role": "Evidence",
            "claim": "Curves beat matched control",
            "depends_on": ["C2", "C3"],
            "exhibit": "graph",
        },
        {
            "id": "C5",
            "slide_ref": "S8",
            "role": "Decision",
            "claim": "Deploy on validated regimes",
            "depends_on": ["C4"],
            "exhibit": "table",
        },
    ]


def _render_cover(
    root: etree._Element,
    *,
    deck_title: str,
    spec: dict[str, object],
    **_: object,
) -> str:
    _clear_body_shapes(root, keep_header=False)
    _add_rect(root, "cover-accent-bar", 685800, 1524000, 91440, 3657600, fill=NAVY)
    _add_textbox(
        root,
        "cover-label",
        960000,
        1524000,
        9600000,
        420000,
        [([("RESEARCH DECK  ·  TEMPLATE PACK", {"sz": "2000", "b": "1", "color": NAVY, "font": FONT_MAIN})], {})],
        anchor="ctr",
    )
    _add_textbox(
        root,
        "cover-title",
        960000,
        2040000,
        10200000,
        1450000,
        [([(deck_title, {"sz": "3600", "b": "1", "color": INK, "font": FONT_MAIN})], {"space_after": 10})],
        anchor="t",
    )
    core_msg = str(spec.get("subtitle") or "State the entire deck thesis here as one crisp, falsifiable claim sentence.")
    _add_textbox(
        root,
        "cover-core-claim",
        960000,
        3560000,
        10000000,
        900000,
        [([(core_msg, {"sz": "2200", "b": "0", "color": MUTED, "font": FONT_LIGHT})], {})],
        anchor="t",
    )
    meta = str(spec.get("meta") or "Author / Research Group  ·  Project Path  ·  Date")
    _add_textbox(
        root,
        "cover-meta",
        960000,
        4760000,
        10000000,
        460000,
        [([(meta, {"sz": "2000", "b": "0", "color": SLATE, "font": FONT_LIGHT})], {})],
        anchor="t",
    )
    return "[Sources]\n- Template archetype: cover (research-ppt-header-template geometry + 20 pt floor)."


def _render_section(
    root: etree._Element,
    *,
    section_num: str,
    headline: str | None,
    spec: dict[str, object],
    **_: object,
) -> str:
    _clear_body_shapes(root, keep_header=False)
    _add_rect(root, "section-divider-band", 0, 0, 12192000, 420000, fill=NAVY)
    _add_textbox(
        root,
        "section-big-num",
        960000,
        1750000,
        1650000,
        1500000,
        [([(section_num, {"sz": "6000", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"align": "ctr"})],
        anchor="ctr",
    )
    _add_rect(root, "section-vert-rule", 2720000, 1850000, 45720, 1450000, fill=NAVY_BAR)
    sec_claim = headline or "Part 1: Mechanism Intervention Drives Metric Gain"
    _add_textbox(
        root,
        "section-claim-title",
        2980000,
        1820000,
        8200000,
        1200000,
        [([(sec_claim, {"sz": "2800", "b": "1", "color": INK, "font": FONT_MAIN})], {})],
        anchor="ctr",
    )
    sec_scope = str(spec.get("scope") or "Following slides test mechanism, equation bounds, and matched controls.")
    _add_textbox(
        root,
        "section-scope-note",
        2980000,
        3060000,
        8200000,
        600000,
        [([(sec_scope, {"sz": "2000", "b": "0", "color": MUTED, "font": FONT_LIGHT})], {})],
        anchor="t",
    )
    return "[Sources]\n- Template archetype: section (one-sentence claim section divider)."


def _render_claim_dag(
    root: etree._Element,
    *,
    headline: str | None,
    dag_nodes: list[dict[str, object]] | None,
    **_: object,
) -> str:
    _set_shape_text(root, "section-number", "00", sz=2100, bold=False, color=INK, font=FONT_MAIN)
    _set_shape_text(root, "section-name", "Argument Map (DAG)", sz=2100, bold=True, color=INK, font=FONT_MAIN)
    dag_title = headline or "Argument Map: Five Claims Establish the Core Result"
    _set_shape_text(root, "title-band", dag_title, sz=2800, bold=True, color=WHITE, font=FONT_MAIN)

    ordered, depth_map = _validate_and_order_dag(dag_nodes or _default_dag_nodes())
    levels: dict[int, list[dict[str, object]]] = {}
    for n in ordered:
        d = depth_map[str(n["id"])]
        levels.setdefault(d, []).append(n)
    num_cols = max(levels.keys()) + 1
    col_gap = 220000
    col_w = (SAFE_W - col_gap * max(num_cols - 1, 0)) // max(num_cols, 1)
    dag_top = SAFE_Y + 90000
    dag_h_avail = 4080000
    row_gap = 200000

    node_geom: dict[str, tuple[int, int, int, int, int]] = {}
    for col_idx in range(num_cols):
        col_nodes = levels.get(col_idx, [])
        nrows = len(col_nodes)
        box_h = min(1760000, (dag_h_avail - row_gap * max(nrows - 1, 0)) // max(nrows, 1))
        total_col_h = nrows * box_h + max(nrows - 1, 0) * row_gap
        y_start = dag_top + (dag_h_avail - total_col_h) // 2
        x = SAFE_X + col_idx * (col_w + col_gap)
        for row_idx, n in enumerate(col_nodes):
            y = y_start + row_idx * (box_h + row_gap)
            nid = str(n["id"])
            sref = str(n.get("slide_ref", ""))
            role = str(n.get("role", "Claim"))
            exh = str(n.get("exhibit", "visual"))
            claim_txt = str(n.get("claim", ""))
            is_final = col_idx == num_cols - 1
            box_fill = FILL_SOFT if is_final else FILL_CARD
            box_border = NAVY if is_final else BORDER_SUBTLE
            header_line = f"{nid} [{sref}] · {role}" if sref else f"{nid} · {role}"
            sid = _add_textbox(
                root,
                f"dag-node-{nid}",
                x,
                y,
                col_w,
                box_h,
                [
                    ([(header_line, {"sz": "1600", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 6}),
                    ([(claim_txt, {"sz": "2000", "b": "1" if is_final else "0", "color": INK, "font": FONT_MAIN if is_final else FONT_LIGHT})], {"space_after": 6}),
                    ([(f"Evidence: {exh}", {"sz": "1400", "b": "0", "color": MUTED, "font": FONT_MAIN})], {"space_after": 0}),
                ],
                fill=box_fill,
                border=box_border,
                border_w=19050 if is_final else 12700,
                rounded=True,
                anchor="ctr",
                pad_lr=100000,
                pad_tb=80000,
            )
            node_geom[nid] = (sid, x, y, col_w, box_h)

    edge_idx = 1
    for n in ordered:
        dst_id_str = str(n["id"])
        dst_sid, dx, dy, _dw, dh = node_geom[dst_id_str]
        for dep in (n.get("depends_on") or []):
            src_id_str = str(dep)
            src_sid, sx, sy, sw, sh = node_geom[src_id_str]
            _add_arrow_connector(
                root,
                f"dag-edge-{edge_idx}",
                sx + sw,
                sy + sh // 2,
                dx,
                dy + dh // 2,
                src_id=src_sid,
                src_idx=3,
                dst_id=dst_sid,
                dst_idx=1,
                color=NAVY,
            )
            edge_idx += 1

    footer_y = SAFE_Y + 4280000
    _add_textbox(
        root,
        "dag-reading-guide",
        SAFE_X,
        footer_y,
        SAFE_W,
        680000,
        [
            (
                [
                    ("Rule: ", {"sz": "2000", "b": "1", "color": NAVY, "font": FONT_MAIN}),
                    ("One sentence = one slide; arrows denote logical dependence proved by diagram, graph, or table.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT}),
                ],
                {"space_after": 0},
            )
        ],
        fill=FILL_SOFT,
        border=BORDER_SUBTLE,
        anchor="ctr",
    )
    return "[Sources]\n- Argument DAG (Slide 2) linking primary claim sentences C1..Cn to proof slides."


def _render_claim_diagram(
    root: etree._Element,
    *,
    headline: str | None,
    spec: dict[str, object],
    **_: object,
) -> str:
    _set_shape_text(
        root,
        "title-band",
        headline or "Proposed Update Intervenes Directly on State x_t",
        sz=2800,
        bold=True,
        color=WHITE,
        font=FONT_MAIN,
    )
    steps = spec.get("steps") or [
        ("1. Input State", "State x_t entering the layer."),
        ("2. Intervention", "Operator adjusts update step."),
        ("3. New Output", "Trajectory drift drops cleanly."),
    ]
    nsteps = len(steps)
    gap = 360000
    bw = (SAFE_W - gap * (nsteps - 1)) // nsteps
    bh = 2780000
    by = SAFE_Y + 220000
    box_ids: list[tuple[int, int, int, int, int]] = []
    for idx, (st_title, st_body) in enumerate(steps):
        bx = SAFE_X + idx * (bw + gap)
        hl = idx == 1
        sid = _add_textbox(
            root,
            f"diagram-step-{idx + 1}",
            bx,
            by,
            bw,
            bh,
            [
                ([(str(st_title), {"sz": "2200", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 12}),
                ([(str(st_body), {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"space_after": 0}),
            ],
            fill=FILL_SOFT if hl else FILL_CARD,
            border=NAVY if hl else BORDER_SUBTLE,
            border_w=19050 if hl else 12700,
            rounded=True,
            anchor="t",
            pad_lr=137160,
            pad_tb=137160,
        )
        box_ids.append((sid, bx, by, bw, bh))
    for idx in range(len(box_ids) - 1):
        s_id, sx, sy, sw, sh = box_ids[idx]
        d_id, dx, dy, _dw, dh = box_ids[idx + 1]
        _add_arrow_connector(root, f"diagram-arrow-{idx + 1}", sx + sw, sy + sh // 2, dx, dy + dh // 2, src_id=s_id, src_idx=3, dst_id=d_id, dst_idx=1)

    takeaway = spec.get("bullets") or [
        "Mechanism-first rule: specify state affected, insertion timing, and measurable change.",
        "Replace placeholder nodes with actual model blocks and tensor shapes.",
    ]
    _add_textbox(
        root,
        "diagram-takeaway",
        SAFE_X,
        SAFE_Y + 3280000,
        SAFE_W,
        1620000,
        [([(str(b), {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 8}) for b in takeaway],
        anchor="t",
    )
    return "[Sources]\n- Diagram evidence slide matching single declarative claim."


def _render_claim_graph(
    root: etree._Element,
    *,
    headline: str | None,
    spec: dict[str, object],
    **_: object,
) -> str:
    _set_shape_text(
        root,
        "title-band",
        headline or "Enlarged Panel Shows Gain Over Matched Control",
        sz=2800,
        bold=True,
        color=WHITE,
        font=FONT_MAIN,
    )
    fig_w = 7200000
    fig_h = 4680000
    _add_textbox(
        root,
        "graph-exhibit-frame",
        SAFE_X,
        SAFE_Y + 140000,
        fig_w,
        fig_h,
        [
            ([("PRIMARY EXHIBIT: GRAPH / CROPPED FIGURE PANEL", {"sz": "2000", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"align": "ctr", "space_after": 10}),
            ([("Insert cropped figure or editable chart (~62% width; keep aspect ratio).", {"sz": "2000", "b": "0", "color": MUTED, "font": FONT_LIGHT})], {"align": "ctr", "space_after": 0}),
        ],
        fill=FILL_CARD,
        border=BORDER_SUBTLE,
        dash="dash",
        anchor="ctr",
    )
    col_x = SAFE_X + fig_w + 300000
    col_w = SAFE_W - fig_w - 300000
    bullets = spec.get("bullets") or [
        "Motivation: baseline fails in regime X.",
        "Observation: curve lowers metric by Y%.",
        "Control / Limit: tested on A/B; not C.",
    ]
    _add_textbox(
        root,
        "graph-interpretation",
        col_x,
        SAFE_Y + 140000,
        col_w,
        fig_h,
        [
            ([("Interpretation & Scope", {"sz": "2200", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 14}),
            *[([(str(b), {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 12}) for b in bullets],
        ],
        anchor="t",
        pad_lr=60000,
        pad_tb=40000,
    )
    return "[Sources]\n- Graph/figure evidence slide matching single declarative claim."


def _render_claim_table(
    root: etree._Element,
    *,
    headline: str | None,
    spec: dict[str, object],
    **_: object,
) -> str:
    _set_shape_text(
        root,
        "title-band",
        headline or "Matched Benchmarks Quantify Error and Step Limits",
        sz=2800,
        bold=True,
        color=WHITE,
        font=FONT_MAIN,
    )
    headers = spec.get("headers") or ["Method / Condition", "Primary Metric", "Control / Variance", "Failure Boundary"]
    rows = spec.get("rows") or [
        ["Baseline A", "0.00 +/- 0.00", "Reference control", "Fails in regime X"],
        ["Ablation B", "0.00 +/- 0.00", "Matched budget", "Sensitive to step size"],
        ["Proposed Method", "0.00 +/- 0.00", "Lowest variance", "Assumes bounded norm"],
    ]
    _add_table(
        root,
        "claim-evidence-table",
        SAFE_X,
        SAFE_Y + 160000,
        SAFE_W,
        3450000,
        [str(h) for h in headers],
        [[str(c) for c in r] for r in rows],
    )
    conclusion_line = str(spec.get("conclusion") or "Key takeaway: summarize in one 20 pt sentence what row/column difference supports the slide claim.")
    _add_textbox(
        root,
        "table-conclusion-strip",
        SAFE_X,
        SAFE_Y + 3880000,
        SAFE_W,
        960000,
        [([(conclusion_line, {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"space_after": 0})],
        fill=FILL_SOFT,
        border=BORDER_SUBTLE,
        anchor="ctr",
    )
    return "[Sources]\n- Native PowerPoint table evidence slide matching single declarative claim."


def _render_claim_equation(
    root: etree._Element,
    *,
    headline: str | None,
    spec: dict[str, object],
    **_: object,
) -> str:
    _set_shape_text(
        root,
        "title-band",
        headline or "Governing Equation Links Protocol Work to Free Energy",
        sz=2800,
        bold=True,
        color=WHITE,
        font=FONT_MAIN,
    )
    latex_src = str(spec.get("latex") or r"\Delta F = -k_B T \ln \langle \exp(-\beta W) \rangle")
    _add_textbox(
        root,
        "equation-primary",
        SAFE_X,
        SAFE_Y + 140000,
        SAFE_W,
        1220000,
        [
            ([("EQUATION SLOT (equation-primary — replace via native_equations.py or replace_svg_equations.py)", {"sz": "1600", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"align": "ctr", "space_after": 8}),
            ([(f"LaTeX: {latex_src}", {"sz": "2800", "b": "0", "color": INK, "font": FONT_MAIN})], {"align": "ctr", "space_after": 0}),
        ],
        fill=FILL_CARD,
        border=NAVY,
        rounded=True,
        anchor="ctr",
    )
    col_gap = 320000
    col_w = (SAFE_W - col_gap) // 2
    _add_textbox(
        root,
        "equation-symbols-assumptions",
        SAFE_X,
        SAFE_Y + 1580000,
        col_w,
        3280000,
        [
            ([("Symbols, Units & Assumptions", {"sz": "2200", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 12}),
            ([("Define every symbol and domain at first use.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 10}),
            ([("State explicit boundary and equilibrium limits.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 10}),
            ([("Explain what rises or decays in practice.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 0}),
        ],
        fill=FILL_CARD,
        border=BORDER_SUBTLE,
        rounded=True,
        anchor="t",
        pad_lr=137160,
        pad_tb=120000,
    )
    _add_textbox(
        root,
        "equation-algorithm-steps",
        SAFE_X + col_w + col_gap,
        SAFE_Y + 1580000,
        col_w,
        3280000,
        [
            ([("Algorithm / Derivation Bridge", {"sz": "2200", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 12}),
            ([("1. Input: state x_0, protocol, N runs.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"space_after": 10}),
            ([("2. Loop t = 1..T: update and sum work.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"space_after": 10}),
            ([("3. Output: estimate and variance check.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"space_after": 0}),
        ],
        fill=FILL_CARD,
        border=BORDER_SUBTLE,
        rounded=True,
        anchor="t",
        pad_lr=137160,
        pad_tb=120000,
    )
    return f"[Sources]\n- Equation slot 'equation-primary' ready for native OMML / SVG replacement.\n- LaTeX: {latex_src}"


def _render_conclusion(
    root: etree._Element,
    *,
    headline: str | None,
    **_: object,
) -> str:
    _set_shape_text(root, "section-name", "Conclusions", sz=2100, bold=True, color=INK, font=FONT_MAIN)
    _set_shape_text(
        root,
        "title-band",
        headline or "Conclusions Support Deployment Under Stated Bounds",
        sz=2800,
        bold=True,
        color=WHITE,
        font=FONT_MAIN,
    )
    col_gap = 340000
    left_w = 6400000
    right_w = SAFE_W - left_w - col_gap
    _add_textbox(
        root,
        "conclusion-supported-claims",
        SAFE_X,
        SAFE_Y + 180000,
        left_w,
        4680000,
        [
            ([("Supported Claims (Linked to Slide 2 DAG)", {"sz": "2200", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 12}),
            ([("C1–C2 [S4]: Mechanism stabilizes state step.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 10}),
            ([("C3 [S7]: Theory bound holds under given limits.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 10}),
            ([("C4–C5 [S5–S6]: Matched controls confirm gain.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 0}),
        ],
        fill=FILL_CARD,
        border=NAVY,
        rounded=True,
        anchor="t",
        pad_lr=140000,
        pad_tb=140000,
    )
    _add_textbox(
        root,
        "conclusion-uncertainty-decision",
        SAFE_X + left_w + col_gap,
        SAFE_Y + 180000,
        right_w,
        4680000,
        [
            ([("Uncertainty & Next Decision", {"sz": "2200", "b": "1", "color": INK_WARN, "font": FONT_MAIN})], {"space_after": 12}),
            ([("Remaining uncertainty: transfer across unseen regimes.", {"sz": "2000", "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 12}),
            ([("Next decision: run targeted test before wide use.", {"sz": "2000", "b": "1", "color": INK, "font": FONT_MAIN})], {"bullet": True, "space_after": 0}),
        ],
        fill=FILL_WARN,
        border=BORDER_WARN,
        rounded=True,
        anchor="t",
        pad_lr=140000,
        pad_tb=140000,
    )
    return "[Sources]\n- Conclusions & Next Decision slide (never replace with a bare Thank You slide)."


LAYOUT_RENDERERS: dict[str, Callable[..., str]] = {
    "cover": _render_cover,
    "claim-dag": _render_claim_dag,
    "section": _render_section,
    "claim-diagram": _render_claim_diagram,
    "claim-graph": _render_claim_graph,
    "claim-table": _render_claim_table,
    "claim-equation": _render_claim_equation,
    "conclusion": _render_conclusion,
}
AVAILABLE_LAYOUTS = tuple(LAYOUT_RENDERERS)
_HEADERLESS_KINDS = frozenset({"cover", "section"})


def _build_slide(
    base_slide_xml: bytes,
    kind: str,
    slide_num: int,
    *,
    deck_title: str = "Single-Sentence Core Thesis of the Research Deck",
    section_num: str = "01",
    section_name: str = "Section",
    headline: str | None = None,
    dag_nodes: list[dict[str, object]] | None = None,
    slide_spec: dict[str, object] | None = None,
) -> tuple[bytes, str]:
    renderer = LAYOUT_RENDERERS.get(kind)
    if renderer is None:
        raise InitDeckError(f"Unknown slide layout archetype: {kind!r}")

    root = etree.fromstring(base_slide_xml)
    _strip_safe_area_guide(root)
    _update_page_number(root, slide_num)
    spec = slide_spec or {}

    if kind not in _HEADERLESS_KINDS:
        # Content slides preserve the header system from research-ppt-header-template.pptx
        _clear_body_shapes(root, keep_header=True)
        _set_shape_text(root, "section-number", section_num, sz=2100, bold=False, color=INK, font=FONT_MAIN)
        _set_shape_text(root, "section-name", section_name, sz=2100, bold=True, color=INK, font=FONT_MAIN)

    notes = renderer(
        root,
        deck_title=deck_title,
        section_num=section_num,
        section_name=section_name,
        headline=headline,
        dag_nodes=dag_nodes,
        spec=spec,
    )
    return _xml_bytes(root), notes
