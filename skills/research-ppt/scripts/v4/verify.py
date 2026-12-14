"""Static gates for a rendered v4 deck: six visual rules, offline check, and value parity."""

from __future__ import annotations

import html as htmllib
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from .manifest import (KEY_CSS, MATH_WORD, MAX_BULLETS, MAX_KEY_SPANS_SLIDE, VALUE_HOOK_RE, Deck,
                       active_content, key_bold_problems)
from .mathml import ALLOWED_ATTRS, ALLOWED_TAGS, ATTR_VALUES

RULES = ("R-font", "R-header", "R-size", "R-bold", "R-box", "R-face")
# /2 only, so a /1 receipt keeps its exact six rules and verdict.
RULES_KEY_BOLD = RULES + ("R-math",)
STAGE_RE = re.compile(r'<div id="stage-scaler">(.*)</div></main>', re.S)
FLOORS = {"--font-size-body": 17.33, "--font-size-chart-label": 14.67, "--font-size-dense": 15.0}
MIN_TEXT_PX = 14.67
FONT_STACK_HEAD = '"Helvetica Neue"'
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BOX_CLASSES = {"card", "callout", "box", "tile", "badge", "alert", "panel-box"}
LIGHT_FILLS = {"none", "transparent", "#fff", "#ffffff", "white"}
FACE_PATTERNS = (
    ("path", re.compile(r"(?:[\w.-]+/)+[\w.-]+\.\w{1,5}\b|(?:^|\s)\.{0,2}/[\w.-]+/")),
    ("hash", re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")),
    ("ticket id", re.compile(r"\b[A-Z]{1,5}-\d{2,}\b|\bseq\s+\d+\b")),
    ("code token", re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b|\b\w+\.(?:py|json|md|csv|ya?ml|ipynb|sh|js)\b")),
)
# R-math: what may not appear in visible slide text once every equation is authored as TeX.
# The ranges deliberately exclude the dashes (U+2013/U+2014), the degree sign and U+00C5, which
# are punctuation and unit symbols rather than mathematics; U+212B is banned because it is a
# second spelling of U+00C5 that NFC folds away.
MATH_PATTERNS = (
    ("Greek letter", re.compile(r"[Ͱ-Ͽἀ-῿]")),
    ("Unicode sub/superscript", re.compile(r"[²³¹⁰-₟]")),
    ("math operator", re.compile(r"[←-⇿∀-⋿′-‴×÷±−]")),
    ("angstrom sign", re.compile("Å")),
    ("plain-text subscript", re.compile(r"[A-Za-z]_[A-Za-z0-9]")),
    ("plain-text superscript", re.compile(r"\^")),
    ("plain-text accent", re.compile(r"[A-Za-z0-9]-(?:hat|bar|tilde|star|prime)\b")),
    ("ASCII arrow", re.compile(r"->")),
    ("plain-text equation", re.compile(r"\b[A-Za-z]\s*=\s*-?\d")),
    ("plain-text star", re.compile(r"\b[A-Za-z]\*")),
)
# Output-side URL gate; manifest.UNSAFE_SNIPPET_RE screens inputs, active_content() covers both.
NETWORK_RE = re.compile(r"""(?:\b(?:src|href|xlink:href|action|poster)\s*=\s*["']?\s*(?:https?:)?//)"""
                        r"""|url\(\s*["']?\s*(?:https?:)?//|@import\b""", re.I)


@dataclass(frozen=True)
class Violation:
    rule: str
    slide: str
    detail: str


@dataclass
class SlideScan:
    id: str
    text: list = field(default_factory=list)
    title: list = field(default_factory=list)
    bullets: list = field(default_factory=list)
    tags: list = field(default_factory=list)  # (tag, attrs dict); a /2 key span is tagged "strong.key"
    keys: list = field(default_factory=list)  # [bullet index, text parts, start, end] per key span
    math: list = field(default_factory=list)  # (tag, attrs dict) for every element inside a <math>
    math_text: list = field(default_factory=list)  # <mtext> runs: literal prose, so R-face/R-math judge it


class _Scanner(HTMLParser):
    """Collect per-slide visible text, title, bullets and tag attributes."""

    def __init__(self, key_bold: bool = False):
        super().__init__(convert_charrefs=True)
        # Only a /2 deck may carry MathML, so only there is <math> routed away from the prose rules.
        self.key_bold = key_bold
        self.slides: list[SlideScan] = []
        self.stack: list[tuple[str, set]] = []
        self.styles: list[str] = []

    def _in(self, cls: str) -> bool:
        return any(cls in c for _, c in self.stack)

    def _in_key(self) -> bool:
        return any(t == "strong" and c == {"key"} for t, c in self.stack)

    def _in_math(self) -> bool:
        return any(t == "math" for t, _ in self.stack)

    def _bullet_len(self) -> int:
        return len("".join(self.slides[-1].bullets[-1])) if self.slides and self.slides[-1].bullets else 0

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        classes = set(a.get("class", "").split())
        new_slide = tag == "section" and "slide" in classes and not self._in("slide")
        if new_slide:
            self.slides.append(SlideScan(a.get("data-slide-id", f"#{len(self.slides) + 1}")))
        key = (tag == "strong" and a == {"class": "key"} and self.stack and self.stack[-1][0] == "li"
               and self._in("prose-zone") and bool(self.slides) and bool(self.slides[-1].bullets))
        # Any tag inside a key span would hide its text from the caps, so it is a violation itself.
        name = "key-child" if self._in_key() else "strong.key" if key else tag
        if key:
            self.slides[-1].keys.append([len(self.slides[-1].bullets) - 1, [], self._bullet_len(), None])
        outer_math = tag == "math" and not self._in_math()
        if self.slides and (new_slide or self._in("slide")):
            # MathML goes to its own list: R-math judges it, and the prose rules never see it.
            if self.key_bold and (tag == "math" or self._in_math()):
                self.slides[-1].math.append((tag, a))
                if outer_math and self._in_key():
                    self.slides[-1].tags.append(("key-child", a))
            else:
                self.slides[-1].tags.append((name, a))
        # bullet_prose() counts an equation as one word, so the scan must see the same placeholder.
        if outer_math and self.key_bold and self._in("prose-zone") and self.slides and self.slides[-1].bullets:
            self.slides[-1].bullets[-1].append(MATH_WORD)
        if tag not in VOID:
            self.stack.append((tag, classes))
        if tag == "li" and self._in("prose-zone") and self.slides:
            self.slides[-1].bullets.append([])

    def handle_startendtag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if self.slides and self._in("slide"):
            if self.key_bold and (tag == "math" or self._in_math()):
                self.slides[-1].math.append((tag, a))
                if tag == "math" and self._in_key():
                    self.slides[-1].tags.append(("key-child", a))
            else:
                self.slides[-1].tags.append(("key-child" if self._in_key() else tag, a))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                if self.stack[i] == ("strong", {"key"}) and self.slides and self.slides[-1].keys \
                        and self.slides[-1].keys[-1][3] is None:
                    self.slides[-1].keys[-1][3] = self._bullet_len()
                del self.stack[i:]
                break

    def handle_data(self, data):
        tags = [t for t, _ in self.stack]
        if "style" in tags:
            self.styles.append(data)
            return
        if not self.slides or not self._in("slide") or "script" in tags or self._in("speaker-notes"):
            return
        # Rendered math is authored TeX, so it is neither prose to lint nor a code token to flag --
        # except <mtext>, which is literal prose and would otherwise smuggle code faces past R-face.
        if self.key_bold and self._in_math():
            if "mtext" in tags:
                self.slides[-1].math_text.append(data)
            return
        slide = self.slides[-1]
        slide.text.append(data)
        if self._in("slide-title"):
            slide.title.append(data)
        if tags and "li" in tags and self._in("prose-zone") and slide.bullets:
            slide.bullets[-1].append(data)
            if self._in_key() and slide.keys:
                slide.keys[-1][1].append(data)


def scan(document: str, key_bold: bool = False) -> _Scanner:
    scanner = _Scanner(key_bold)
    scanner.feed(document)
    scanner.close()
    return scanner


def _px(value: str) -> float | None:
    m = re.match(r"\s*([\d.]+)\s*(px)?\s*$", value)
    return float(m.group(1)) if m else None


def _style_props(style: str) -> dict:
    out = {}
    for part in style.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip().lower()
    return out


def _strip_key_css(css: str) -> str:
    """Remove the one bold rule a /2 deck may carry, only where it starts a rule of its own.

    Preceded by anything but the start or a closing brace, it would be the tail of another
    selector list (".slide-title," + KEY_CSS) and must stay to be judged.
    """
    i = css.find(KEY_CSS)
    while i != -1:
        if css[:i].rstrip()[-1:] in ("", "}"):
            return css[:i] + css[i + len(KEY_CSS):]
        i = css.find(KEY_CSS, i + 1)
    return css


def _css_rules(css: str, key_bold: bool = False) -> list[Violation]:
    found = []
    if key_bold:
        css = _strip_key_css(css)
    stack = re.search(r"--font-sans\s*:\s*([^;]+);", css)
    if not stack or not stack.group(1).strip().startswith(FONT_STACK_HEAD):
        found.append(Violation("R-font", "css", "--font-sans must start with Helvetica Neue"))
    for fam in re.findall(r"(?<![-\w])font-family\s*:\s*([^;}]+)", css):
        if "var(--font-sans)" not in fam and FONT_STACK_HEAD not in fam:
            found.append(Violation("R-font", "css", f"font-family {fam.strip()}"))
    for token, floor in FLOORS.items():
        m = re.search(re.escape(token) + r"\s*:\s*([\d.]+)px", css)
        if not m or float(m.group(1)) < floor:
            found.append(Violation("R-size", "css", f"{token} below {floor}px"))
    for size in re.findall(r"(?<![-\w])font-size\s*:\s*([\d.]+)px", css):
        if float(size) < MIN_TEXT_PX:
            found.append(Violation("R-size", "css", f"font-size {size}px"))
    if re.search(r"font-weight\s*:\s*(?:bold|bolder|[6-9]00)", css):
        found.append(Violation("R-bold", "css", "bold font-weight in shared CSS"))
    if re.search(r"box-shadow\s*:\s*(?!none)", css):
        found.append(Violation("R-box", "css", "box-shadow in shared CSS"))
    return found


def _key_rules(s: SlideScan, bullets: list[str]) -> list[Violation]:
    found = []
    if len(s.keys) > MAX_KEY_SPANS_SLIDE:
        found.append(Violation("R-bold", s.id, f"{len(s.keys)} key spans (max {MAX_KEY_SPANS_SLIDE})"))
    for i, b in enumerate(bullets):
        spans = [len("".join(parts).split()) for j, parts, _, _ in s.keys if j == i]
        found += [Violation("R-bold", s.id, f"{p}: {b[:40]!r}") for p in key_bold_problems(len(b.split()), spans)] \
            if spans else []
    raw = ["".join(b) for b in s.bullets]
    for (j, _, _, end), (k, _, start, _) in zip(s.keys, s.keys[1:]):
        if j == k and end is not None and not raw[j][end:start].strip():
            found.append(Violation("R-bold", s.id, f"adjacent key spans read as one: {raw[j][:40]!r}"))
    return found


def _math_rules(s: SlideScan) -> list[Violation]:
    """R-math: every <math> subtree is allowlisted markup, and no math survives as plain text."""
    found = []
    for tag, a in s.math:
        if tag not in ALLOWED_TAGS:
            found.append(Violation("R-math", s.id, f"MathML tag <{tag}>"))
        extra = sorted(set(a) - ALLOWED_ATTRS.get(tag, set()))
        if extra:
            found.append(Violation("R-math", s.id, f"<{tag}> attribute(s) {extra}"))
        for name, value in sorted(a.items()):
            if name in ATTR_VALUES and value not in ATTR_VALUES[name]:
                found.append(Violation("R-math", s.id, f"<{tag} {name}={value!r}>"))
    visible = " ".join(" ".join(s.text).split())
    texts = [visible, "".join(s.title), "".join(s.math_text)] + ["".join(b) for b in s.bullets]
    for label, pattern in MATH_PATTERNS:
        m = next((m for m in map(pattern.search, texts) if m), None)
        if m:
            found.append(Violation("R-math", s.id, f"{label} outside TeX: {m.group(0)!r}"))
    return found


def _slide_rules(s: SlideScan, key_bold: bool = False) -> list[Violation]:
    found = []
    title = "".join(s.title).strip()
    if not title:
        found.append(Violation("R-header", s.id, "missing slide title"))
    bullets = ["".join(b).strip() for b in s.bullets]
    if not 1 <= len(bullets) <= MAX_BULLETS:
        found.append(Violation("R-header", s.id, f"{len(bullets)} bullets (need 1-{MAX_BULLETS})"))
    for b in bullets:
        if not re.search(r"[.!?]$", b):
            found.append(Violation("R-header", s.id, f"bullet is not a sentence: {b[:40]!r}"))
    for tag, a in s.tags:
        style = _style_props(a.get("style", ""))
        family = a.get("font-family") or style.get("font-family", "")
        if tag == "font" or (family and "helvetica neue" not in family.lower() and "var(--font-sans)" not in family):
            found.append(Violation("R-font", s.id, f"<{tag}> font-family {family or 'via <font>'}"))
        size = a.get("font-size") or style.get("font-size", "")
        if size and (_px(size) is None or _px(size) < MIN_TEXT_PX):
            found.append(Violation("R-size", s.id, f"<{tag}> font-size {size}"))
        weight = (a.get("font-weight") or style.get("font-weight", "")).lower()
        if tag in ("b", "strong", "key-child") or tag == "strong.key" and not key_bold or \
                weight in ("bold", "bolder") or weight[:1] in "6789" and weight:
            found.append(Violation("R-bold", s.id, f"bold <{tag}>"))
        classes = set(a.get("class", "").split())
        if classes & BOX_CLASSES:
            found.append(Violation("R-box", s.id, f"box class {sorted(classes & BOX_CLASSES)}"))
        if any(p in style for p in ("border", "box-shadow", "background", "background-color", "outline")):
            found.append(Violation("R-box", s.id, f"<{tag}> inline box styling"))
        if tag == "rect" and a.get("stroke", "none").lower() != "none" and \
                a.get("fill", "#000").lower() not in LIGHT_FILLS:
            found.append(Violation("R-box", s.id, "filled and outlined <rect> card"))
    if key_bold:
        found += _key_rules(s, bullets) + _math_rules(s)
    visible = " ".join(" ".join(s.text).split())
    # Inline tags split text nodes; a bullet or title read unsplit catches "CR-<strong>1584</strong>".
    texts = [visible, "".join(s.title), "".join(s.math_text)] + ["".join(b) for b in s.bullets]
    for label, pattern in FACE_PATTERNS:
        m = next((m for m in map(pattern.search, texts) if m), None)
        if m:
            found.append(Violation("R-face", s.id, f"visible {label}: {m.group(0).strip()!r}"))
    return found


def lint(document: str, key_bold: bool = False) -> list[Violation]:
    """Return every R-* violation; an empty list means all six rules pass.

    `key_bold` (a /2 deck) admits bounded <strong class="key"> spans in bullets; the default is the
    strict /1 contract with no bold at all.
    """
    scanner = scan(document, key_bold)
    found = _css_rules("\n".join(scanner.styles), key_bold)
    if not scanner.slides:
        found.append(Violation("R-header", "deck", "no slides"))
    for s in scanner.slides:
        found.extend(_slide_rules(s, key_bold))
    return found


# R7 whitespace discipline and layout-aspect fit, judged on measured figures (v4/2 --browser-check
# only, so a /1 deck is untouched). The thresholds are calibrated on the W2 decks: a 602x420 chart in
# a split panel renders its 15 px labels at ~15 px and fills its viewBox, while a 1228x420 pipeline
# squeezed into the same panel drops them to ~8 px.
R7_WIDE_ASPECT = 2.2        # natural W/H a split-family panel cannot show without crushing it
R7_MIN_LABEL_PX = 12.5      # rendered <text> floor in screen pixels, after the SVG's own scale
R7_INK_FILL_W = 0.78        # drawn width / viewBox width: anything less is a padded viewBox
R7_INK_FILL_H = 0.72
R7_DEAD_VERTICAL = 0.45     # share of a hollow container's height with nothing drawn in it
R7_HORIZONTAL = ("split", "split_60_40", "algo_grid")
# R7-d measures the same ink against the panel the reader actually sees, in screen pixels. R7-c alone
# passed figures that fill their own viewBox and still sit in a letterboxed panel: a viewBox is the
# author's frame, so only the panel can say how much of the slide the drawing reaches.
R7_PANEL_FILL_W = 0.78
R7_PANEL_FILL_H = 0.70
# R8-a bounds the gaps the eye reads as empty: between a stacked pair's drawings, and from the last
# drawing down to the prose. Both are measured ink-to-ink, so a tall empty element cannot hide in them.
R8_STACK_INK_GAP = 48
R8_INK_TO_PROSE = 64


def r7_problems(slides: list) -> list[str]:
    """R7-a/b/c on the measured SVG geometry: one line per flagged figure."""
    found = []
    for m in slides:
        for i, svg in enumerate(m.get("svgs") or []):
            where = f"{m['id']} figure {i}"
            vb_w, vb_h = svg.get("vbW") or 0.0, svg.get("vbH") or 0.0
            aspect = vb_w / vb_h if vb_w and vb_h else 0.0
            if aspect >= R7_WIDE_ASPECT and m.get("layout") in R7_HORIZONTAL:
                found.append(f"R7-a {where}: natural {vb_w:.0f}x{vb_h:.0f} (W/H {aspect:.2f}) in "
                             f"{m['layout']}, max {R7_WIDE_ASPECT} - author it as wide or stack")
            label = svg.get("minLabelPx")
            if label is not None and label < R7_MIN_LABEL_PX:
                found.append(f"R7-b {where}: smallest rendered label {label:.1f}px (min {R7_MIN_LABEL_PX})")
            if vb_w and vb_h and svg.get("inkW") is not None:
                fill_w, fill_h = svg["inkW"] / vb_w, svg["inkH"] / vb_h
                if fill_w < R7_INK_FILL_W or fill_h < R7_INK_FILL_H:
                    found.append(f"R7-c {where}: ink fills {fill_w:.2f} of the viewBox width and {fill_h:.2f} "
                                 f"of its height (min {R7_INK_FILL_W}/{R7_INK_FILL_H})")
            hollow = [b for b in svg.get("containers") or [] if b["dead"] > R7_DEAD_VERTICAL]
            if hollow:  # one line per figure: the same empty box is usually repeated across a row
                worst = max(hollow, key=lambda b: b["dead"])
                found.append(f"R7-c {where}: {len(hollow)} hollow container(s), worst {worst['w']:.0f}x"
                             f"{worst['h']:.0f} at {worst['dead'] * 100:.0f}% dead vertical air "
                             f"(max {R7_DEAD_VERTICAL * 100:.0f}%)")
        found.extend(_panel_fill(m))
    return found


def _panel_fill(m: dict) -> list[str]:
    """R7-d: how much of each figure panel, on screen, the drawing reaches."""
    found = []
    for i, panel in enumerate(m.get("panels") or []):
        ink, box = panel.get("ink"), panel["box"]
        if not ink or not panel.get("svgs"):  # a table or an equation panel is not a drawing
            continue
        box_w, box_h = box["r"] - box["l"], box["b"] - box["t"]
        if box_w <= 0 or box_h <= 0:
            continue
        fill_w, fill_h = (ink["r"] - ink["l"]) / box_w, (ink["b"] - ink["t"]) / box_h
        if fill_w < R7_PANEL_FILL_W or fill_h < R7_PANEL_FILL_H:
            found.append(f"R7-d {m['id']} panel {i}: ink fills {fill_w:.2f} of the panel width and "
                         f"{fill_h:.2f} of its height on screen "
                         f"(min {R7_PANEL_FILL_W}/{R7_PANEL_FILL_H})")
    return found


def r8_problems(slides: list) -> list[str]:
    """R8-a: the empty bands between the drawings themselves, measured ink to ink."""
    found = []
    for m in slides:
        inked = [p["ink"] for p in m.get("panels") or [] if p.get("ink")]
        if not inked:
            continue
        if m.get("layout") == "stack" and len(inked) == 2:
            gap = inked[1]["t"] - inked[0]["b"]
            if gap > R8_STACK_INK_GAP:
                found.append(f"R8-a {m['id']}: {gap:.0f}px between the stacked drawings "
                             f"(max {R8_STACK_INK_GAP})")
        tail = m["prose"]["t"] - max(k["b"] for k in inked)
        if tail > R8_INK_TO_PROSE:
            found.append(f"R8-a {m['id']}: {tail:.0f}px from the last drawing to the prose "
                         f"(max {R8_INK_TO_PROSE})")
    return found


def layout_notes(slides: list) -> list[str]:
    """Report-only telemetry: the endpoints no gate owns yet, printed so a HOLD can be named.

    The band-to-ink drop cannot be a gate in this pass. Shrinking a canvas zone only re-centres the
    column, so a figure whose own aspect cannot fill a 16:9 slide keeps its drop whatever the CSS
    does; closing it needs the figure redrawn, which is a content change.
    """
    notes = []
    for m in slides:
        inked = [p["ink"] for p in m.get("panels") or [] if p.get("ink")]
        if not inked:
            continue
        drop = min(k["t"] for k in inked) - m["band"]["b"]
        # Prefer the boxes measured against each figure's own scale: an absolute floor in author
        # units is escaped by drawing the same container smaller (S3).
        containers = [b for svg in m.get("svgs") or []
                      for b in (svg.get("relative") or svg.get("containers") or [])]
        worst = max((b["dead"] for b in containers), default=None)
        relative = f", worst container {worst * 100:.0f}% dead" if worst is not None else ""
        notes.append(f"{m['id']} {m.get('layout')}: band to first ink {drop:.0f}px{relative}")
    return notes


def network_urls(document: str) -> list[str]:
    return [m.group(0) for m in NETWORK_RE.finditer(document)]


def active_in_slides(document: str) -> list[str]:
    """Handlers, executable URLs or blocked tags inside the slide stage (the shell's own runtime is outside it)."""
    m = STAGE_RE.search(document)
    return active_content(m.group(1)) if m else ["slide stage not found"]


def _island(document: str, island_id: str) -> object:
    m = re.search(rf'<script type="application/json" id="{island_id}">(.*?)</script>', document, re.S)
    if not m:
        raise ValueError(f"missing #{island_id}")
    return json.loads(m.group(1).replace("<\\/", "</"))


def parity(document: str, deck: Deck, slides: tuple) -> list[str]:
    """Recompute every value from its (SHA-verified) source and match the island and the DOM hooks.

    `slides` are the slides this stage was asked to render; the output must contain exactly those, in
    order, and the expected keys and hook counts come from them, so a value dropped from both the
    island and the DOM, or a whole slide left out, is still reported.
    """
    try:
        island = _island(document, "deck-computed-values")
    except (ValueError, json.JSONDecodeError) as e:
        return [f"computed-values island unreadable: {e}"]
    errors = []
    rendered = [s.id for s in scan(document).slides]
    wanted = [s.id for s in slides]
    if rendered != wanted:
        errors.append(f"rendered slides {rendered} != stage slides {wanted}")
    expected: dict = {}
    for slide in slides:
        for fragment in slide.canvas:
            for key in VALUE_HOOK_RE.findall(fragment):
                expected[key] = expected.get(key, 0) + 1
    shown_counts: dict = {}
    for key in re.findall(r'<span data-value="([^"]+)">', document):
        shown_counts[key] = shown_counts.get(key, 0) + 1
    for key in sorted(set(expected) | set(shown_counts)):
        if expected.get(key, 0) != shown_counts.get(key, 0):
            errors.append(f"{key}: {shown_counts.get(key, 0)} DOM hook(s), manifest expects {expected.get(key, 0)}")
    errors += [f"{key}: missing from the computed-values island" for key in sorted(set(expected) - set(island))]
    for key, got in sorted(island.items()):
        v = deck.values.get(key)
        if v is None:
            errors.append(f"{key}: not declared in the manifest")
            continue
        want = {"display": v.display, "value": v.raw, "source": v.source, "pointer": v.pointer,
                "sha256": deck.sources[v.source]["sha256"]}
        if got != want:
            errors.append(f"{key}: island {got!r} != recomputed {want!r}")
    for key, shown in re.findall(r'<span data-value="([^"]+)">([^<]*)</span>', document):
        v = deck.values.get(key)
        if key not in island or v is None:
            errors.append(f"{key}: DOM hook has no computed value")
        elif htmllib.unescape(shown) != v.display:
            errors.append(f"{key}: DOM shows {htmllib.unescape(shown)!r}, recomputed {v.display!r}")
    return errors


def check_all(document: str, deck: Deck, slides: tuple) -> tuple[dict, list[str]]:
    """Return per-gate PASS/FAIL and the readable problems behind any FAIL."""
    violations = lint(document, deck.key_bold)
    nets = network_urls(document)
    par = parity(document, deck, slides)
    rules = RULES_KEY_BOLD if deck.key_bold else RULES
    checks = {rule: "FAIL" if any(v.rule == rule for v in violations) else "PASS" for rule in rules}
    active = active_in_slides(document)
    checks["offline"] = "FAIL" if nets else "PASS"
    checks["inert"] = "FAIL" if active else "PASS"
    checks["parity"] = "FAIL" if par else "PASS"
    problems = [f"{v.rule} [{v.slide}] {v.detail}" for v in violations] + \
               [f"offline: {u}" for u in nets] + [f"inert: {a}" for a in active] + [f"parity: {p}" for p in par]
    return checks, problems
