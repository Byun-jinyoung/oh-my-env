"""Comprehension findings for a validated Deck or a read-only manifest mapping.

No files are opened here. For raw manifests, supply SVG markup by relative path.
Absent value references cannot establish numerical duplication from visual similarity.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from html.parser import HTMLParser

from .model import ChartItem, HtmlItem, ImageItem, MathItem, SvgItem, TableItem

# Judged on the placed picture by the /3 builders, not by this audit.
PLACED_RULES = ("placed_text_pt",)
# What a slide's "exempt" may name. broken_ref is an error, and deck-level rules cannot be waived on one slide.
WAIVABLE_RULES = ("boxes_only", "diagram", "duplicate_ratio", "duplicate_unmeasured", "max_bullet_words",
                  "prose_words", "ref_coverage", "result_visual", "total_words", *PLACED_RULES)


@dataclass(frozen=True)
class AuditFinding:
    slide: str
    rule: str
    metric: str
    value: object
    limit: object
    level: str
    fix: str
    exempt_reason: str | None = None


@dataclass(frozen=True)
class AuditReport:
    deck_id: str
    visual_contract: int | None
    metrics: dict
    findings: tuple[AuditFinding, ...]

    def to_dict(self) -> dict:
        data = asdict(self)
        data["findings"] = list(data["findings"])
        return data


def _get(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _words(text):
    return len(re.sub(r"(?<!\\)\$[^$]+\$", "X", str(text)).split())


_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


def _is_hidden(props):
    """Whether an element's own attributes keep it and its children off the slide."""
    declared = [("display", props.get("display")), ("visibility", props.get("visibility"))]
    declared += [part.split(":", 1) for part in (props.get("style") or "").split(";") if ":" in part]
    for name, value in declared:
        value = re.sub(r"\s*!\s*important$", "", (value or "").strip().lower())
        if (name.strip().lower(), value) in {("display", "none"), ("visibility", "hidden"), ("visibility", "collapse")}:
            return True
    return False


class _Markup(HTMLParser):
    """Count visible text and inspect visible primitives outside SVG definitions and arrowheads."""

    def __init__(self, text):
        super().__init__()
        self.shapes, self.ids, self.parts = set(), set(), []
        self._stack: list[tuple[str, bool]] = []  # open elements, and whether each one hides its content
        self.feed(text)
        self.close()

    _skip = {"defs", "marker", "title", "desc", "metadata", "style", "script", "clippath"}

    def _hidden(self):
        return any(hidden for _, hidden in self._stack)

    def handle_starttag(self, tag, attrs):
        props = dict(attrs)
        hides = tag in self._skip or _is_hidden(props)
        hidden = hides or self._hidden()
        if tag not in _VOID:
            self._stack.append((tag, hides))
        if hidden:
            return
        if props.get("id"):
            self.ids.add(props["id"])
        if tag in {"rect", "line", "ellipse", "circle", "path", "polygon", "polyline", "use", "image"}:
            self.shapes.add(tag)

    def handle_endtag(self, tag):
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                return

    def handle_data(self, data):
        if not self._hidden() and data.strip():
            self.parts.append(data)


_KINDS = {ChartItem: "chart", HtmlItem: "html", ImageItem: "image", MathItem: "math",
          SvgItem: "svg", TableItem: "table"}
_FRAME_LAYOUTS = frozenset({"cover", "section", "conclusion"})


def _canvas(items, svg_texts):
    words = visuals = tables = unlisted = 0
    table_keys, visual_keys, anchors = set(), set(), set()
    boxes_only = False
    for index, item in enumerate(items, 1):
        kind = _get(item, "kind", _KINDS.get(type(item)))
        anchors.add(f"panel-{index}")
        if kind in ("image", "svg", "chart"):
            visuals += 1
            refs = _get(item, "value_refs", ())
            visual_keys.update(refs)
            unlisted += kind != "chart" and not refs
        if kind == "table":
            tables += 1
            words += sum(map(_words, _get(item, "columns", ())))
            for row in _get(item, "rows", ()):
                for cell in row:
                    if isinstance(cell, dict) and "value" in cell:
                        table_keys.add(cell["value"])
                        words += 1
                    else:
                        words += _words(cell)
        elif kind == "math":
            words += 1 + _words(_get(item, "caption", ""))
        elif kind in ("svg", "chart", "html"):
            text = _get(item, "html", "")
            if kind == "svg":
                text = svg_texts.get(_get(item, "path"), text)
            if kind == "chart":
                visual_keys.update(_get(item, "value_keys", ()))
                for group in _get(item, "series", ()):
                    visual_keys.update(p["key"] for p in group.get("points", ()) if "key" in p)
                if not text:
                    words += sum(_words(_get(item, k, "")) for k in ("title", "x_label", "y_label", "unit", "note"))
                    groups = _get(item, "series", ())
                    words += sum(_words(g.get("name", "")) for g in groups)
                    points = [p for g in groups for p in g.get("points", ())]
                    words += sum(map(_words, {p.get("label", "") for p in points}))
            markup = _Markup(text)
            if kind == "svg":
                anchors.update(markup.ids)
            words += _words(" ".join(markup.parts))
            if kind == "svg" and markup.parts and "rect" in markup.shapes and markup.shapes <= {"rect", "line"}:
                boxes_only = True
    duplicate = len(table_keys & visual_keys) / len(table_keys) if table_keys and visual_keys else None
    return words, visuals, tables, duplicate, unlisted if table_keys else 0, boxes_only, anchors


def _reason(text):
    return (text.strip() or None) if isinstance(text, str) else None


def _section(slide) -> tuple[str, str]:
    if isinstance(slide, dict):
        sec = slide.get("section")
        if not isinstance(sec, dict):
            return ("", "")
        raw_num, raw_name = sec.get("number", ""), sec.get("name", "")
    else:
        raw_num = getattr(slide, "section_number", "")
        raw_name = getattr(slide, "section_name", "")
    num = raw_num.strip() if isinstance(raw_num, str) else ""
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    return (num, name)


def _section_issues(slides) -> list[str]:
    seen: set[str] = set()
    prev: str | None = None
    topics: dict[str, set[str]] = {}
    problems: list[str] = []
    for slide in slides:
        num, name = _section(slide)
        if not num:
            continue
        if num != prev:
            if num in seen:
                problems.append(f"section {num!r} is split across non-contiguous slides")
            seen.add(num)
            prev = num
        topic = name.split(":", 1)[0].strip().lower() if name else ""
        if topic:
            topics.setdefault(num, set()).add(topic)
    for num, names in topics.items():
        if len(names) > 1:
            problems.append(f"section {num!r} mixes topics ({', '.join(sorted(names))})")
    return problems


def audit_deck(deck, *, svg_texts: dict[str, str] | None = None) -> AuditReport:
    """Measure per-slide word counts, reference coverage, evidence and table usage.

    References resolve within a slide to panel-N (one-based) or the id of a visible
    SVG element, exactly as load_manifest resolves them. A table ratio counts slides, not individual tables.
    """
    contract = _get(deck, "visual_contract")
    strict = type(contract) is int and contract == 1
    slides = _get(deck, "slides")
    findings, metrics = [], {}
    table_slides = 0
    content_slides = 0
    visual_slides = 0
    for slide in slides:
        sid, role = _get(slide, "id"), _get(slide, "role")
        items = _get(slide, "items") if not isinstance(slide, dict) else slide.get("canvas", ())
        figure, visuals, tables, duplicate, unmeasured, boxes, anchors = _canvas(items, svg_texts or {})
        table_slides += bool(tables)
        if _get(slide, "layout") not in _FRAME_LAYOUTS:
            content_slides += 1
            visual_slides += bool(visuals)
        bullets = _get(slide, "bullets", ())
        lengths = [_words(_get(b, "text", b)) for b in bullets]
        prose, longest = sum(lengths), max(lengths, default=0)
        refs = _get(slide, "bullet_refs") or [_get(b, "ref") for b in bullets]
        broken = [ref for ref in refs if ref is not None and (not isinstance(ref, str) or ref not in anchors)]
        linked = sum(isinstance(ref, str) and ref in anchors for ref in refs[:len(bullets)])
        coverage = linked / len(bullets) if bullets else 0.
        metrics[sid] = dict(prose_words=prose, max_bullet_words=longest, figure_words=figure,
                            total_words=prose + figure, ref_coverage=coverage, visual_count=visuals,
                            duplicate_ratio=duplicate, duplicate_unmeasured=unmeasured, boxes_only=boxes,
                            table_count=tables)
        exemptions = {}
        for entry in _get(slide, "exempt", ()):
            if reason := _reason(_get(entry, "reason")):
                exemptions.setdefault(_get(entry, "rule"), reason)

        def flag(metric, limit, fix, *, fail=False, rule=None, reason=None):
            rule = rule or metric
            reason = reason or exemptions.get(rule)
            level = "exempt" if reason else "FAIL" if fail else "WARN"
            findings.append(AuditFinding(sid, rule, metric, metrics[sid][metric], limit, level, fix, reason))

        for metric, warn, fail_at in (("prose_words", 36, 55), ("max_bullet_words", 14, 22)):
            count = metrics[sid][metric]
            if count > warn:
                fail = strict and count > fail_at
                flag(metric, fail_at if fail else warn, "Shorten the explanation or split the slide.", fail=fail)
        if prose + figure > 110:
            flag("total_words", 110, "Reduce prose or figure text.")
        if broken:
            findings.append(AuditFinding(sid, "broken_ref", "broken_ref", broken, [], "FAIL",
                                         "Reference an existing panel or anchor on this slide."))
        if role == "result" and coverage < 1:
            flag("ref_coverage", 1, "Link each result bullet to its evidence.")
        if duplicate is not None and duplicate >= .5:
            flag("duplicate_ratio", .5, "Remove duplicate values or explain the lookup table.",
                 fail=strict, reason=_reason(_get(slide, "table_reason")))
        elif unmeasured:
            flag("duplicate_unmeasured", 0, "List the figure's value_refs so repeated table values can be found.",
                 reason=_reason(_get(slide, "table_reason")))
        if not visuals and role == "result":
            flag("visual_count", 1, "Show the comparison as a chart or figure.", rule="result_visual", fail=strict)
        if not visuals and role in ("method", "concept"):
            flag("visual_count", 1, "Illustrate the mechanism.", rule="diagram")
        if boxes and role in ("overview", "method", "concept"):
            flag("boxes_only", False, "Show the mechanism beyond connected text boxes.")

    ratio = table_slides / len(slides) if slides else 0.
    if ratio > .35:
        findings.append(AuditFinding("deck", "table_ratio", "table_ratio", ratio, .35, "WARN",
                                     "Replace comparison tables with charts where appropriate."))
    visual_ratio = visual_slides / content_slides if content_slides else 1.0
    if content_slides >= 3 and visual_ratio < 0.60:
        findings.append(AuditFinding(
            "deck", "visual_ratio", "visual_ratio", visual_ratio, 0.60, "WARN",
            "Add figures, charts, or diagrams so at least 60% of content slides carry visual evidence."))
    section_issues = _section_issues(slides)
    if section_issues:
        findings.append(AuditFinding(
            "deck", "section_topic", "section_topic", section_issues, [], "WARN",
            "Keep each numbered section contiguous and dedicated to a single topic."))
    return AuditReport(
        _get(deck, "deck_id"), contract,
        {"slides": metrics, "table_ratio": ratio, "visual_ratio": visual_ratio},
        tuple(findings))
