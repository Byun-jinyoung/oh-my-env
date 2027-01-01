"""Claim-DAG validation and the eight modular slide-layout renderers for init_deck."""

from __future__ import annotations

from collections.abc import Callable

from deck_ooxml import (
    A_NS, FONT_LIGHT, FONT_MAIN, INK as LEGACY_INK, NS, P_NS, InitDeckError, _add_arrow_connector, _add_rect,
    _add_table, _add_textbox, _clear_body_shapes, _set_shape_text, _strip_safe_area_guide,
    _update_page_number, _xml_bytes,
)
from lxml import etree
from v4.chart import ChartError, _width, _wrap
from v4.theme import colors, load_tokens
from v4.tokens import EMU_PT, editorial_columns

_THEME = load_tokens()
_TYPE, _CANVAS, _HEADER = (_THEME[k] for k in ("type", "canvas", "header"))
_BODY = str(round(_TYPE["body_pt"] * 100))
_COLORS = {k: v.removeprefix("#") for k, v in colors(_THEME).items()}
NAVY, INK, MUTED = (_COLORS[k] for k in ("navy", "ink", "sub"))
SAFE_X = round(_CANVAS["body_x_pt"] * EMU_PT)
SAFE_W = round(_CANVAS["body_w_pt"] * EMU_PT)
_BOTTOM = round(_CANVAS["body_bottom_pt"] * EMU_PT)


def _pt(value):
    return round(value * EMU_PT)


def _label(root, name, x, y, w, h, text, size, color, bold=False):
    opts = {"sz": str(round(size * 100)), "color": _COLORS[color],
            "b": "1" if bold else "0", "font": FONT_MAIN if bold else FONT_LIGHT}
    _add_textbox(root, name, x, y, w, h, [([(line, opts)], {"space_after": 0}) for line in text.splitlines()],
                 pad_lr=0, pad_tb=0, anchor="ctr")


def _title(root, name, x, y, width, text, size):
    spec = _HEADER["title"]
    measure = size * 1.07
    if _width(" ".join(text.split()), measure) > spec["max_lines"] * (width / EMU_PT + measure):
        raise InitDeckError("Shorten the slide title to two lines")
    try:
        lines = [line for part in text.splitlines() for line in _wrap(part, width / EMU_PT, measure)]
    except ChartError as exc:
        raise InitDeckError("Shorten the slide title to two lines") from exc
    if not lines or len(lines) > spec["max_lines"]:
        raise InitDeckError("Shorten the slide title to two lines")
    height = _pt(size * spec["line_height"] * len(lines))
    _label(root, name, x, y, width, height, "\n".join(lines), size, spec["color"], True)
    return y + height


def _accent_rule(root, x, y, width):
    rule = _HEADER["accent_rule"]
    left = x
    for part in ("lead", "mid", "rest"):
        seg = rule[part]
        length = _pt(seg["length_pt"]) if "length_pt" in seg else x + width - left
        _add_rect(root, f"editorial-rule-{part}", left, y, length, _pt(seg["thickness_pt"]), fill=_COLORS[seg["color"]])
        left += length
    return _pt(rule["lead"]["thickness_pt"])


def _header(root, number, section, title):
    kicker, rule = _HEADER["kicker"], _HEADER["accent_rule"]
    top, h = _pt(_HEADER["top_pt"]), _pt(kicker["height_pt"])
    size = _TYPE["section_kicker_pt"]
    w = _pt(_width(number, size) + 2)
    _label(root, "editorial-number", SAFE_X, top, w, h, number, size, kicker["number_color"], True)
    x = SAFE_X + w + _pt(kicker["gap_pt"])
    sw, sh = _pt(kicker["separator_w_pt"]), _pt(kicker["separator_h_pt"])
    _add_rect(root, "editorial-separator", x, top + (h - sh) // 2, sw, sh, fill=_COLORS[kicker["separator_color"]])
    x += sw + _pt(kicker["gap_pt"])
    if len(section.splitlines()) > 1 or x + _pt(_width(section, size)) > SAFE_X + SAFE_W:
        raise InitDeckError("Section kicker exceeds one line")
    _label(root, "editorial-kicker", x, top, SAFE_X + SAFE_W - x, h, section, size, kicker["name_color"], True)
    y = _title(root, "editorial-title", SAFE_X, top + h + _pt(_HEADER["title"]["gap_above_pt"]),
               SAFE_W, title, _TYPE["title_pt"]) + _pt(rule["gap_above_pt"])
    return y + _accent_rule(root, SAFE_X, y, SAFE_W) + _pt(_HEADER["body_gap_pt"])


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
            "claim": "The update stabilizes the state",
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


def _render_cover(root, *, deck_title, spec, **_):
    rule = _HEADER["accent_rule"]
    _label(root, "editorial-kicker", SAFE_X, _pt(128), SAFE_W, _pt(18), "RESEARCH UPDATE",
           _TYPE["section_kicker_pt"], "blue", True)
    y = _title(root, "cover-title", SAFE_X, _pt(168), SAFE_W, deck_title, _TYPE["cover_title_pt"])
    y += _pt(rule["gap_above_pt"])
    y += _accent_rule(root, SAFE_X, y, SAFE_W)
    _label(root, "cover-subtitle", SAFE_X, y + _pt(16), SAFE_W, _pt(60),
           str(spec.get("subtitle") or "State the central claim and the evidence that would disprove it."),
           _TYPE["body_pt"], "ink")
    _label(root, "cover-meta", SAFE_X, y + _pt(96), SAFE_W, _pt(26),
           str(spec.get("meta") or "Author  ·  Research group  ·  Project  ·  Date"), _TYPE["caption_pt"], "sub")
    return "[Sources]\n- Research deck cover."


def _render_section(root, *, section_num, headline, spec, dag_nodes=None, **_):
    bg = root.find(f"{{{P_NS}}}cSld/{{{P_NS}}}bg/{{{P_NS}}}bgPr/{{{A_NS}}}solidFill/{{{A_NS}}}srgbClr")
    if bg is not None:
        bg.set("val", _COLORS[_THEME["layouts"]["section"]["background"]])
    _label(root, "section-index", SAFE_X, _pt(118), SAFE_W, _pt(90), section_num,
           _TYPE["section_number_pt"], "blue", True)
    y = _title(root, "section-title", SAFE_X, _pt(224), SAFE_W,
               headline or "How the update changes the measured error", _TYPE["section_title_pt"])
    y += _pt(_HEADER["accent_rule"]["gap_above_pt"])
    y += _accent_rule(root, SAFE_X, y, SAFE_W)
    scope = spec.get("scope") or ("[FILL]" if dag_nodes is not None else
                                  "We examine the mechanism, derive its limits and compare matched controls.")
    _label(root, "section-lead", SAFE_X, y + _pt(18), SAFE_W, _pt(72), str(scope), _TYPE["body_pt"], "ink")
    return "[Sources]\n- Section divider."


def _render_claim_dag(
    root: etree._Element,
    *,
    headline: str | None,
    dag_nodes: list[dict[str, object]] | None,
    **_: object,
) -> str:
    body_top = _header(root, "00", "Argument map", headline or ("Argument map" if dag_nodes is not None else
                       "Five claims connect the mechanism to the decision"))
    nodes = _default_dag_nodes() if dag_nodes is None else dag_nodes
    ordered, depth_map = _validate_and_order_dag(nodes or [{"id": "[FILL]", "claim": "[FILL]"}])
    levels: dict[int, list[dict[str, object]]] = {}
    for n in ordered:
        d = depth_map[str(n["id"])]
        levels.setdefault(d, []).append(n)
    num_cols = max(levels.keys()) + 1
    col_gap = 220000
    col_w = (SAFE_W - col_gap * max(num_cols - 1, 0)) // max(num_cols, 1)
    dag_top = body_top + 90000
    dag_h_avail = _BOTTOM - dag_top - _pt(78)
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
            box_fill = _COLORS["teal_tint" if is_final else "surface"]
            box_border = _COLORS["teal_fill" if is_final else "rule"]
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
                    ([(claim_txt, {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})], {"space_after": 6}),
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

    footer_y = _BOTTOM - _pt(62)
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
                    ("Reading order  ", {"sz": _BODY, "b": "1", "color": NAVY, "font": FONT_MAIN}),
                    ("Each arrow points from a premise to the claim it supports.", {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT}),
                ],
                {"space_after": 0},
            )
        ],
        anchor="ctr",
    )
    if dag_nodes is not None:
        return "[Sources]\n- Argument map from the supplied claim DAG."
    return "[Sources]\n- Argument DAG (Slide 2) linking primary claim sentences C1..Cn to proof slides."


def _render_claim_diagram(
    root: etree._Element,
    *,
    headline: str | None,
    section_num: str,
    section_name: str,
    spec: dict[str, object],
    dag_nodes: list[dict[str, object]] | None = None,
    **_: object,
) -> str:
    body_top = _header(root, section_num, section_name, headline or "The update acts directly on the current state")
    steps = spec.get("steps") or ([("[FILL]", "[FILL]")] if dag_nodes is not None else [
        ("1. Input State", "The current state enters the layer."),
        ("2. Intervention", "The operator adjusts the step size."),
        ("3. Output", "The trajectory drifts less."),
    ])
    nsteps = len(steps)
    gap = 360000
    bw = (SAFE_W - gap * (nsteps - 1)) // nsteps
    bh = _pt(144)
    by = body_top + _pt(48)
    box_ids: list[tuple[int, int, int, int, int]] = []
    for idx, (st_title, st_body) in enumerate(steps):
        bx = SAFE_X + idx * (bw + gap)
        sid = _add_textbox(
            root,
            f"diagram-step-{idx + 1}",
            bx,
            by,
            bw,
            bh,
            [
                ([(str(st_title), {"sz": "2200", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 12}),
                ([(str(st_body), {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})], {"space_after": 0}),
            ],
            anchor="ctr",
            pad_lr=137160,
            pad_tb=137160,
        )
        box_ids.append((sid, bx, by, bw, bh))
    for idx in range(len(box_ids) - 1):
        s_id, sx, sy, sw, sh = box_ids[idx]
        d_id, dx, dy, _dw, dh = box_ids[idx + 1]
        _add_arrow_connector(root, f"diagram-arrow-{idx + 1}", sx + sw, sy + sh // 2, dx, dy + dh // 2, src_id=s_id, src_idx=3, dst_id=d_id, dst_idx=1,
                             color=_COLORS["blue"])

    takeaway = spec.get("bullets") or [
        "Identify which state changes, when the update occurs and how to measure its effect.",
        "Replace these steps with the model blocks and tensor shapes.",
    ]
    _add_textbox(
        root,
        "diagram-takeaway",
        SAFE_X,
        _BOTTOM - _pt(108),
        SAFE_W,
        _pt(108),
        [([(str(b), {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 8}) for b in takeaway],
        anchor="t",
    )
    return "[Sources]\n- Diagram evidence slide matching single declarative claim."


def _render_claim_graph(
    root: etree._Element,
    *,
    headline: str | None,
    section_num: str,
    section_name: str,
    spec: dict[str, object],
    dag_nodes: list[dict[str, object]] | None = None,
    **_: object,
) -> str:
    body_top = _header(root, section_num, section_name, headline or "Enlarged Panel Shows Gain Over Matched Control")
    (_, left), (right, prose) = editorial_columns(_THEME, "focus")
    fig_w = _pt(left)
    fig_h = _BOTTOM - body_top - 140000
    _add_textbox(
        root,
        "graph-exhibit-frame",
        SAFE_X,
        body_top + 140000,
        fig_w,
        fig_h,
        [
            ([("Figure or chart", {"sz": _BODY, "b": "1", "color": NAVY, "font": FONT_MAIN})], {"align": "ctr", "space_after": 10}),
            ([("Insert the cropped figure at its original aspect ratio.", {"sz": _BODY, "b": "0", "color": MUTED, "font": FONT_LIGHT})], {"align": "ctr", "space_after": 0}),
        ],
        fill=_COLORS["surface"],
        border=_COLORS["rule"],
        dash="dash",
        anchor="ctr",
    )
    col_x, col_w = _pt(right), _pt(prose)
    bullets = spec.get("bullets") or (["[FILL]"] if dag_nodes is not None else [
        "The baseline fails in regime X.",
        "The update reduces error by Y%.",
        "The comparison covers regimes A and B only.",
    ])
    _add_textbox(
        root,
        "graph-interpretation",
        col_x,
        body_top + 140000,
        col_w,
        fig_h,
        [
            ([("Interpretation & Scope", {"sz": "2200", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 14}),
            *[([(str(b), {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 12}) for b in bullets],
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
    section_num: str,
    section_name: str,
    spec: dict[str, object],
    dag_nodes: list[dict[str, object]] | None = None,
    **_: object,
) -> str:
    body_top = _header(root, section_num, section_name, headline or "Matched Benchmarks Quantify Error and Step Limits")
    headers, rows = spec.get("headers"), spec.get("rows")
    if dag_nodes is not None:
        headers = headers or ["[FILL]"] * (len(rows[0]) if rows and rows[0] else 1)
        rows = rows or [["[FILL]"] * len(headers)]
    headers = headers or ["Method / Condition", "Primary Metric", "Control / Variance", "Failure Boundary"]
    rows = rows or [
        ["Baseline A", "0.00 +/- 0.00", "Reference control", "Fails in regime X"],
        ["Ablation B", "0.00 +/- 0.00", "Matched budget", "Sensitive to step size"],
        ["Proposed Method", "0.00 +/- 0.00", "Lowest variance", "Assumes bounded norm"],
    ]
    _add_table(
        root,
        "claim-evidence-table",
        SAFE_X,
        body_top + 160000,
        SAFE_W,
        _pt(236),
        [str(h) for h in headers],
        [[str(c) for c in r] for r in rows],
        sz=str(round(_TYPE["table_pt"] * 100)), editorial_colors=_COLORS,
    )
    conclusion_line = str(spec.get("conclusion") or "Identify the comparison that supports the claim and explain its limits.")
    _add_textbox(
        root,
        "table-conclusion-strip",
        SAFE_X,
        _BOTTOM - _pt(78),
        SAFE_W,
        960000,
        [([(conclusion_line, {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})], {"space_after": 0})],
        anchor="ctr",
    )
    return "[Sources]\n- Native PowerPoint table evidence slide matching single declarative claim."


def _render_claim_equation(
    root: etree._Element,
    *,
    headline: str | None,
    section_num: str,
    section_name: str,
    spec: dict[str, object],
    dag_nodes: list[dict[str, object]] | None = None,
    **_: object,
) -> str:
    custom = dag_nodes is not None or bool(spec)
    if custom:
        headline = headline or str(spec.get("claim") or "[FILL]")
        latex_src = str(spec.get("latex") or "[FILL]")
        definitions = [str(spec.get(key) or "[FILL]") for key in ("symbols", "assumptions", "interpretation")]
        steps = spec.get("steps") or ["[FILL]"]
        if isinstance(steps, str):
            steps = [steps]
    else:
        latex_src = r"\Delta F = -k_B T \ln \langle \exp(-\beta W) \rangle"
        definitions = ["Define every symbol and domain at first use.",
                       "State explicit boundary and equilibrium limits.", "Explain what rises or decays in practice."]
        steps = ["1. Choose an initial state and protocol.", "2. Update the state and sum the work.",
                 "3. Check the estimate and its variance."]
    body_top = _header(root, section_num, section_name, headline or "Governing Equation Links Protocol Work to Free Energy")
    y, height = body_top + _pt(10), _pt(92)
    _add_rect(root, "math-strip", SAFE_X, y, SAFE_W, height, fill=_COLORS["surface"])
    _add_rect(root, "math-accent", SAFE_X, y, _pt(3), height, fill=_COLORS["teal_fill"])
    display = f"LaTeX: {latex_src}" if custom else "Insert the governing equation here"
    _add_textbox(root, "equation-primary", SAFE_X + _pt(3), y, SAFE_W - _pt(3), height,
                 [([(display, {"sz": str(round(_TYPE["display_math_pt"] * 100)), "color": INK, "font": FONT_LIGHT})],
                   {"align": "ctr", "space_after": 0})], anchor="ctr")
    col_gap = _pt(_CANVAS["panel_gap_pt"])
    col_w = (SAFE_W - col_gap) // 2
    _add_textbox(
        root,
        "equation-symbols-assumptions",
        SAFE_X,
        body_top + 1580000,
        col_w,
        _BOTTOM - body_top - 1580000,
        [
            ([("Symbols, Units & Assumptions", {"sz": "2200", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 12}),
            *[([(line, {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})],
               {"bullet": True, "space_after": 10 if i + 1 < len(definitions) else 0})
              for i, line in enumerate(definitions)],
        ],
        anchor="t",
        pad_lr=137160,
        pad_tb=120000,
    )
    _add_textbox(
        root,
        "equation-algorithm-steps",
        SAFE_X + col_w + col_gap,
        body_top + 1580000,
        col_w,
        _BOTTOM - body_top - 1580000,
        [
            ([("Algorithm / Derivation Bridge", {"sz": "2200", "b": "1", "color": NAVY, "font": FONT_MAIN})], {"space_after": 12}),
            *[([(str(step), {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})],
               {"space_after": 10 if i + 1 < len(steps) else 0}) for i, step in enumerate(steps)],
        ],
        anchor="t",
        pad_lr=137160,
        pad_tb=120000,
    )
    return f"[Sources]\n- Equation slot 'equation-primary' ready for native OMML / SVG replacement.\n- LaTeX: {latex_src}"


def _render_conclusion(
    root: etree._Element,
    *,
    headline: str | None,
    section_num: str,
    section_name: str,
    dag_nodes: list[dict[str, object]] | None = None,
    spec: dict[str, object] | None = None,
    **_: object,
) -> str:
    if dag_nodes is not None or spec:
        spec = spec or {}
        headline = headline or str(spec.get("conclusion") or spec.get("claim") or "[FILL]")
        heading = "Claims in the Argument Map"
        claims = []
        for node in dag_nodes or []:
            ref = f"[{node['slide_ref']}]" if node.get("slide_ref") else "[FILL]"
            claims.append(f"{node['id']} {ref}: {node.get('claim') or '[FILL]'}")
        if not claims:
            claims = [str(spec.get("claim") or "[FILL]")]
        uncertainty = str(spec.get("uncertainty") or "[FILL]")
        decision = str(spec.get("next_decision") or "[FILL]")
    else:
        heading = "Supported claims"
        claims = ["C1–C2 [S4]  The update stabilizes the state.", "C3 [S7]  The bound requires stated assumptions.",
                  "C4 [S5–S6]  Matched controls confirm the gain."]
        uncertainty = "transfer across unseen regimes."
        decision = "run targeted test before wide use."
    body_top = _header(root, section_num, section_name, headline or "Conclusions Support Deployment Under Stated Bounds")
    col_gap = _pt(_CANVAS["panel_gap_pt"])
    left_w = (SAFE_W - col_gap) // 2
    right_w = SAFE_W - left_w - col_gap
    _add_rect(root, "conclusion-divider", SAFE_X + SAFE_W // 2, body_top + _pt(14), _pt(0.75),
              _BOTTOM - body_top - _pt(28), fill=_COLORS["rule"])
    _add_textbox(
        root,
        "conclusion-supported-claims",
        SAFE_X,
        body_top + 180000,
        left_w,
        _BOTTOM - body_top - 180000,
        [
            ([(heading, {"sz": "2200", "b": "1", "color": _COLORS["teal_text"], "font": FONT_MAIN})], {"space_after": 12}),
            *[([(claim, {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})],
               {"bullet": True, "space_after": 10 if i + 1 < len(claims) else 0}) for i, claim in enumerate(claims)],
        ],
        anchor="t",
        pad_lr=140000,
        pad_tb=140000,
    )
    _add_textbox(
        root,
        "conclusion-uncertainty-decision",
        SAFE_X + left_w + col_gap,
        body_top + 180000,
        right_w,
        _BOTTOM - body_top - 180000,
        [
            ([("Uncertainty & Next Decision", {"sz": "2200", "b": "1", "color": _COLORS["warm_text"], "font": FONT_MAIN})], {"space_after": 12}),
            ([(f"Remaining uncertainty: {uncertainty}", {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 12}),
            ([(f"Next decision: {decision}", {"sz": _BODY, "b": "0", "color": INK, "font": FONT_LIGHT})], {"bullet": True, "space_after": 0}),
        ],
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
    extra_renderers: dict[str, Callable[..., str]] | None = None,
) -> tuple[bytes, str]:
    renderer = (extra_renderers or {}).get(kind, LAYOUT_RENDERERS.get(kind))
    if renderer is None:
        raise InitDeckError(f"Unknown slide layout archetype: {kind!r}")

    root = etree.fromstring(base_slide_xml)
    _strip_safe_area_guide(root)
    _update_page_number(root, slide_num)
    spec = slide_spec or {}

    if renderer is LAYOUT_RENDERERS.get(kind):
        _clear_body_shapes(root, keep_header=False)
        for color in root.xpath('.//p:sp[p:nvSpPr/p:cNvPr[@name="page-number"]]//a:srgbClr', namespaces=NS):
            color.set("val", _COLORS[_THEME["footer"]["page_number_color"]])
    elif kind not in _HEADERLESS_KINDS:
        # Content slides preserve the header system from research-ppt-header-template.pptx
        _clear_body_shapes(root, keep_header=True)
        _set_shape_text(root, "section-number", section_num, sz=2100, bold=False, color=LEGACY_INK, font=FONT_MAIN)
        _set_shape_text(root, "section-name", section_name, sz=2100, bold=True, color=LEGACY_INK, font=FONT_MAIN)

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
