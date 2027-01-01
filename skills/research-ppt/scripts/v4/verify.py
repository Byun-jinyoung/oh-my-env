"""Static gates for a rendered v4 deck: six visual rules, offline check, and value parity."""

from __future__ import annotations

import base64
import html as htmllib
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from .chart import ChartError, render_chart
from .layouts import HORIZONTAL_LAYOUTS, LAYOUTS, focus_boxes
from .manifest import (HANGUL_RE, KEY_CSS, MATH_WORD, MAX_BULLETS, MAX_KEY_SPANS_SLIDE, PNG_PREFIX, VALUE_HOOK_RE,
                       Deck, active_content, key_bold_problems, sha256_bytes)
from .mathml import ALLOWED_ATTRS, ALLOWED_TAGS, ATTR_VALUES
from .model import CanvasItem, ChartItem, ImageItem, SvgItem, TableItem, deck_internal_keys
from .theme import generate_shell_v3_css, load_policy, load_tokens, validate_policy
from .tokens import (ASIDE_SHAPE_NAME, BODY_BOTTOM, BODY_PT, BODY_TOP, CANVAS_PROSE_GAP, CAPTION_SZ, EMU_PT,
                     LABEL_FLOOR_RATIO, PANEL_GAP, PROSE_SZ, TABLE_FLOOR_SZ, editorial_columns)

RULES = ("R-font", "R-header", "R-size", "R-bold", "R-box", "R-face")
# /2 only, so a /1 receipt keeps its exact six rules and verdict.
RULES_KEY_BOLD = RULES + ("R-math",)
# /3 only: the stylesheet is the generated one, no internal key is shown, and the word policy holds.
RULES_V3 = RULES_KEY_BOLD + ("R-token", "R-id", "R-policy")
STAGE_RE = re.compile(r'<div id="stage-scaler">(.*)</div></main>', re.S)
FLOORS = {"--font-size-body": 17.33, "--font-size-chart-label": 14.67, "--font-size-dense": 15.0}
MIN_TEXT_PX = 14.67
FONT_STACK_HEAD = '"Helvetica Neue"'
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BOX_CLASSES = {"card", "callout", "box", "tile", "badge", "alert", "panel-box"}
LIGHT_FILLS = {"none", "transparent", "#fff", "#ffffff", "white"}
# A path names a file or starts at a root, so a ratio such as 2.48/3.11 is not one. A tracker id has a tracker's
# prefix or a long serial number, so a dataset or model name such as CIFAR-10 is not one either.
FACE_PATTERNS = (
    ("path", re.compile(r"(?:[\w.-]+/)+[\w.-]+\.[A-Za-z]\w{0,4}\b|(?<![\w./~-])(?:(?:~|\.{1,2})/[\w.-]*[A-Za-z]"
                        r"|/[\w.-]*[A-Za-z][\w.-]*/[\w.-]*)")),
    ("hash", re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")),
    ("ticket id", re.compile(r"\b(?:(?i:ticket|issue|bug|jira)[\s:#]+[A-Z]{1,9}-\d+|(?:CR|PR|MR|BUG|JIRA)-\d{3,}"
                             r"|[A-Z]{1,4}-\d{4,}|seq\s+\d+)\b")),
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
    symbols: list = field(default_factory=list)  # the text parts of each whole equation, as its glyphs spell it
    blocks: list = field(default_factory=list)  # text parts per drawn line: inline tags and <tspan>s do not split one


_INLINE = {"a", "b", "em", "i", "span", "strong", "sub", "sup", "textpath", "tspan", "math"}


class _Scanner(HTMLParser):
    """Collect per-slide visible text, title, bullets and tag attributes."""

    def __init__(self, key_bold: bool = False):
        super().__init__(convert_charrefs=True)
        # Only a /2 deck may carry MathML, so only there is <math> routed away from the prose rules.
        self.key_bold = key_bold
        self.slides: list[SlideScan] = []
        self.stack: list[tuple[str, set]] = []
        self.styles: list[str] = []
        self.new_block = True

    def _edge(self, tag: str, attrs: dict) -> None:
        """Start a new text block at any block tag, and at a <tspan> that is placed anew."""
        self.new_block |= tag not in _INLINE and not self._in_math() or tag == "tspan" and "x" in attrs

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
        self._edge(tag, a)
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
        if outer_math and self.slides:
            self.slides[-1].symbols.append([])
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
        self._edge(tag, a)
        if self.slides and self._in("slide"):
            if self.key_bold and (tag == "math" or self._in_math()):
                self.slides[-1].math.append((tag, a))
                if tag == "math" and self._in_key():
                    self.slides[-1].tags.append(("key-child", a))
            else:
                self.slides[-1].tags.append(("key-child" if self._in_key() else tag, a))

    def handle_endtag(self, tag):
        self._edge(tag, {})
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
            self.slides[-1].symbols[-1].append(data.strip())
            if "mtext" in tags:
                self.slides[-1].math_text.append(data)
            return
        slide = self.slides[-1]
        slide.text.append(data)
        if self.new_block or not slide.blocks:
            slide.blocks.append([])
            self.new_block = False
        slide.blocks[-1].append(data)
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


def _slide_rules(s: SlideScan, key_bold: bool = False, phrases: bool = False, frame: bool = False) -> list[Violation]:
    found = []
    title = "".join(s.title).strip()
    if not title:
        found.append(Violation("R-header", s.id, "missing slide title"))
    bullets = ["".join(b).strip() for b in s.bullets]
    least = 0 if frame else 1
    if not least <= len(bullets) <= MAX_BULLETS:
        found.append(Violation("R-header", s.id, f"{len(bullets)} bullets (need {least}-{MAX_BULLETS})"))
    for b in bullets:
        if phrases:
            if not b or HANGUL_RE.search(b):
                found.append(Violation("R-header", s.id, f"bullet is not an English phrase: {b[:40]!r}"))
        elif not re.search(r"[.!?]$", b):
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


def _code_keys(deck: Deck, slides: tuple) -> list[str]:
    """Internal keys that could only be keys. One spelled like a word or a name is left to check_id_invariance."""
    keys = set(deck_internal_keys(deck))
    keys.update(PurePosixPath(source["path"]).name for source in deck.sources.values())
    keys.update(f"panel-{i}" for slide in slides for i in range(1, len(slide.items) + 1))
    return sorted(k for k in keys if "_" in k or "." in k and not k.replace(".", "").isdigit()
                  or re.search("[a-z]", k) and re.search(r"\d", k) and k == k.lower() or re.fullmatch(r"[A-Z]\d+", k))


def _policy_problems(policy: dict, blocks: list[str], phrases: list[str], equations: list[str]) -> list[str]:
    """Banned words and leftover placeholders in the prose `blocks`, the TeX text `phrases` and the whole `equations`.

    A banned word may name a symbol, as in S_churn, but a phrase inside TeX text is prose like any other. A
    placeholder is never a symbol, however its letters are set.
    """
    found = []
    for rule in policy["banned_terms"]:
        pattern, label = re.compile(rule["pattern"], re.I), f"{rule['term']!r} (write {rule['replacement']!r})"
        prose = blocks + [t for t in phrases if len(t.split()) > 1 or not rule["exempt_math_symbols"]]
        found += [f"{label} in {hit[:40]!r}" for hit in filter(pattern.search, prose)][:1]
    for word in policy["internal_placeholders"]:
        pattern = re.compile(rf"\b{word}\b" if word.isalnum() else re.escape(word))
        hits = [*filter(pattern.search, blocks), *(t for t in phrases + equations if word in t)]
        found += [f"placeholder {word!r} in {hit[:40]!r}" for hit in hits][:1]
    return found


def _v3_rules(scanner: _Scanner, deck: Deck, slides: tuple) -> list[Violation]:
    """What a /3 deck adds: the generated stylesheet, the editorial header, and only display text on show."""
    found = []
    try:
        if "".join(scanner.styles) != generate_shell_v3_css():
            found.append(Violation("R-token", "css", "the stylesheet is not the one the design tokens generate "
                                                     "(after a token edit run: python3 -B v4/theme.py)"))
    except ValueError as e:
        found.append(Violation("R-token", "css", str(e)))
    policy = load_policy()
    found += [Violation("R-policy", "policy", problem) for problem in validate_policy(policy)]
    usable = not any(v.rule == "R-policy" for v in found)
    keys = _code_keys(deck, slides)
    key_re = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, sorted(keys, key=len, reverse=True)))})(?!\w)") if keys else None

    def judge(where: str, blocks: list[str], phrases: list[str], equations: list[str]) -> None:
        for block in blocks + phrases:
            if key_re and (m := key_re.search(block)):
                found.append(Violation("R-id", where, f"internal identifier {m.group(0)!r} is shown: {block[:40]!r}; "
                                                      "reword the text or rename the identifier"))
                break
        if usable:
            found.extend(Violation("R-policy", where, problem)
                         for problem in _policy_problems(policy, blocks, phrases, equations))

    judge("deck", [deck.title], [], [])
    for s, slide in zip(scanner.slides, slides):
        judge(s.id, [" ".join("".join(block).split()) for block in s.blocks], s.math_text, list(map("".join, s.symbols)))
        classes = [name for _, a in s.tags for name in a.get("class", "").split()]
        editorial = slide.layout not in ("cover", "section")
        want = {"slide-header": editorial, "slide-kicker": editorial, "frame-zone": not editorial,
                "slide-title": True, "accent-rule": True, "title-band": False}
        for name, count in want.items():
            if classes.count(name) != count:
                found.append(Violation("R-header", s.id, f"{classes.count(name)} .{name} (need {int(count)})"))
        # Frame text is plain on both stages: TeX or ** in it would reach the reader as typed.
        for text in (slide.subtitle, slide.meta, slide.lead, slide.next_decision, *slide.supported, *slide.limits):
            if text and ("$" in text or "**" in text):
                found.append(Violation("R-math", s.id, f"frame text must stay plain prose: {text[:40]!r}"))
    return found


def lint(document: str, key_bold: bool = False, phrase_slides: frozenset[str] = frozenset(), *,
         frame_slides: frozenset[str] = frozenset(), tokens_checked: bool = False) -> list[Violation]:
    """Return every R-* violation; an empty list means all six rules pass.

    `key_bold` (a /2 deck) admits bounded <strong class="key"> spans in bullets; the default is the
    strict /1 contract with no bold at all. `phrase_slides` names the slides whose bullets may be
    phrases instead of sentences, and `frame_slides` those that may have none. `tokens_checked` says R-token
    already holds the stylesheet to the generated bytes, whose bold headings are a role and not prose.
    """
    scanner = scan(document, key_bold)
    found = [v for v in _css_rules("\n".join(scanner.styles), key_bold) if not (tokens_checked and v.rule == "R-bold")]
    if not scanner.slides:
        found.append(Violation("R-header", "deck", "no slides"))
    for s in scanner.slides:
        found.extend(_slide_rules(s, key_bold, s.id in phrase_slides, s.id in frame_slides))
    return found


# R7 whitespace discipline and layout-aspect fit, judged on measured figures (v4/2 --browser-check
# only, so a /1 deck is untouched). The thresholds are calibrated on the W2 decks: a 602x420 chart in
# a split panel renders its 15 px labels at ~15 px and fills its viewBox, while a 1228x420 pipeline
# squeezed into the same panel drops them to ~8 px.
R7_WIDE_ASPECT = 2.2        # natural W/H a split-family panel cannot show without crushing it
R7_MIN_LABEL_PX = BODY_PT * LABEL_FLOOR_RATIO / 0.75  # rendered <text> floor in screen pixels, after the SVG's own scale
R7_INK_FILL_W = 0.78        # drawn width / viewBox width: anything less is a padded viewBox
R7_INK_FILL_H = 0.72
R7_DEAD_VERTICAL = 0.45     # share of a hollow container's height with nothing drawn in it
# R7-d measures the same ink against the panel the reader actually sees, in screen pixels. R7-c alone
# passed figures that fill their own viewBox and still sit in a letterboxed panel: a viewBox is the
# author's frame, so only the panel can say how much of the slide the drawing reaches.
R7_PANEL_FILL_W = 0.78
R7_PANEL_FILL_H = 0.70
# R8-a bounds the gaps the eye reads as empty: between a stacked pair's drawings, and from the last
# drawing down to the prose. Both are measured ink-to-ink, so a tall empty element cannot hide in them.
R8_STACK_INK_GAP = 48
R8_INK_TO_PROSE = 64
# Beside a focus figure the gap also holds the side air R7-d allows: 32 + (1 - 0.78) / 2 * 770 px.
R8_INK_TO_ASIDE = 118
# R-contrast, WCAG 2 ratios on the colours actually drawn: below the first a label is refused, below
# the second it is only noted, because the published /2 decks already carry a few such labels.
CONTRAST_MIN = 3.0
CONTRAST_GOOD = 4.5


def r7_problems(slides: list) -> list[str]:
    """R7-a/b/c on the measured SVG geometry: one line per flagged figure."""
    found = []
    for m in slides:
        for i, svg in enumerate(m.get("svgs") or []):
            where = f"{m['id']} figure {i}"
            vb_w, vb_h = svg.get("vbW") or 0.0, svg.get("vbH") or 0.0
            aspect = vb_w / vb_h if vb_w and vb_h else 0.0
            if aspect >= R7_WIDE_ASPECT and m.get("layout") in HORIZONTAL_LAYOUTS:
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
        if not ink or not (panel.get("svgs") or panel.get("images")):  # a table or an equation panel is not a drawing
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
        if m.get("layout") == "focus":
            aside = m["prose"]["l"] - max(k["r"] for k in inked)
            if aside > R8_INK_TO_ASIDE:
                found.append(f"R8-a {m['id']}: {aside:.0f}px from the drawing to the prose beside it "
                             f"(max {R8_INK_TO_ASIDE})")
            continue
        tail = m["prose"]["t"] - max(k["b"] for k in inked)
        if tail > R8_INK_TO_PROSE:
            found.append(f"R8-a {m['id']}: {tail:.0f}px from the last drawing to the prose "
                         f"(max {R8_INK_TO_PROSE})")
    return found


def contrast_ratio(a: list, b: list) -> float:
    """WCAG 2 contrast of two 0-255 sRGB colours: 1 is invisible, 21 is black on white."""
    def luminance(rgb: list) -> float:
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255 for v in rgb)]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def _contrast_lines(m: dict, low: float, high: float) -> list[str]:
    """One line per figure whose labels have a contrast in [low, high), naming the worst of them."""
    found = []
    for i, svg in enumerate(m.get("svgs") or []):
        hits = [(contrast_ratio(k["fg"], k["bg"]), k) for k in svg.get("labels") or [] if k["fg"]]
        hits = [h for h in hits if low <= h[0] < high]
        if hits:
            ratio, k = min(hits, key=lambda h: h[0])
            fg, bg = ("#" + "".join(f"{round(c):02x}" for c in k[side]) for side in ("fg", "bg"))
            found.append(f"{m['id']} figure {i}: {len({h[1]['text'] for h in hits})} label(s), worst "
                         f"{k['text']!r} at {ratio:.2f}:1 ({fg} on {bg})")
    return found


def contrast_problems(slides: list, minimum: float = CONTRAST_MIN) -> list[str]:
    """R-contrast: figure labels too close in colour to what is drawn under them."""
    return [f"R-contrast {line}, min {minimum} - darken or lighten the label's fill"
            for m in slides for line in _contrast_lines(m, 0.0, minimum)]


def layout_notes(slides: list) -> list[str]:
    """Report-only telemetry: the endpoints no gate owns yet, printed so a HOLD can be named.

    The band-to-ink drop cannot be a gate in this pass. Shrinking a canvas zone only re-centres the
    column, so a figure whose own aspect cannot fill a 16:9 slide keeps its drop whatever the CSS
    does; closing it needs the figure redrawn, which is a content change.
    """
    notes = []
    for m in slides:
        notes += [f"{line}, below {CONTRAST_GOOD}" for line in _contrast_lines(m, CONTRAST_MIN, CONTRAST_GOOD)]
        for i, svg in enumerate(m.get("svgs") or []):
            unread = {k["text"] for k in svg.get("labels") or [] if not k["fg"]}
            if unread:
                notes.append(f"{m['id']} figure {i}: contrast not measured for {len(unread)} label(s) on or "
                             f"in a gradient, pattern, image or reused shape, such as {min(unread)!r}")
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


def active_in_slides(document: str, picture_hashes: frozenset[str] = frozenset()) -> list[str]:
    """Handlers, executable URLs or blocked tags inside the slide stage (the shell's own runtime is outside it).

    The one data: URL allowed is an <img> of a PNG whose digest is in `picture_hashes`.
    """
    m = STAGE_RE.search(document)
    return active_content(m.group(1), picture_hashes) if m else ["slide stage not found"]


def _island(document: str, island_id: str) -> object:
    m = re.search(rf'<script type="application/json" id="{island_id}">(.*?)</script>', document, re.S)
    if not m:
        raise ValueError(f"missing #{island_id}")
    return json.loads(m.group(1).replace("<\\/", "</"))


def _chart_spec(item: ChartItem) -> dict:
    return {"chart_type": item.chart_type, "title": item.title, "series": item.series,
            "x_label": item.x_label, "y_label": item.y_label, "unit": item.unit, "note": item.note}


def _generated_problems(document: str, deck: Deck, slides: tuple, scans: list[SlideScan] | None = None) -> list[str]:
    """Redraw charts and re-encode originals in the exact panel each reference names."""
    if not any(isinstance(item, (ChartItem, ImageItem)) for slide in slides for item in slide.items):
        return []
    if scans is None:
        scans = scan(document).slides
    stage = STAGE_RE.search(document)
    sections = re.split(r'(?=<section class="slide(?: active)?" data-slide-id=)', stage.group(1))[1:] if stage else []
    if len(sections) != len(slides) or len(scans) != len(slides):
        return ["generated figures cannot be matched to their slides"]
    displays = {key: value.display for key, value in deck.values.items()}
    found = []
    for slide, section, scanned in zip(slides, sections, scans, strict=True):
        if LAYOUTS[slide.layout].standalone and "visual-panel" not in section:
            continue
        _, start, body = section.partition(f'<div class="canvas-zone" data-layout="{slide.layout}">')
        canvas, end, _ = body.partition('</div><section class="prose-zone">')
        prefix, *panels = canvas.split('<div class="visual-panel">')
        classes = [attrs.get("class", "").split() for _, attrs in scanned.tags]
        if (not start or not end or prefix or len(panels) != len(slide.items)
                or sum("visual-panel" in names for names in classes) != len(slide.items)):
            found.append(f"{slide.id}: panel count or layout differs from the manifest")
            continue
        charts = images = 0
        for index, (item, panel) in enumerate(zip(slide.items, panels, strict=True), 1):
            where = f"{slide.id} panel-{index}"
            if isinstance(item, ChartItem):
                charts += 1
                try:
                    svg, keys = render_chart(_chart_spec(item), displays)
                except ChartError as e:
                    found.append(f"{where}: chart cannot be redrawn: {e}")
                    continue
                want = f'<div class="chart-wrap">{svg.decode("utf-8")}</div></div>'
                if svg != item.svg_bytes or keys != item.value_keys or panel != want:
                    found.append(f"{where}: chart differs from what its values draw")
            elif isinstance(item, ImageItem):
                images += 1
                data = base64.b64encode(item.png_bytes).decode("ascii")
                want = (f'<div class="visual-image"><img src="{PNG_PREFIX}{data}" '
                        f'alt="{htmllib.escape(item.alt)}"></div></div>')
                if sha256_bytes(item.png_bytes) != item.sha256 or panel != want:
                    found.append(f"{where}: picture differs from the approved PNG")
        drawn = sum("chart-wrap" in names for names in classes)
        if drawn != charts:
            found.append(f"{slide.id}: {drawn} charts drawn, the manifest has {charts}")
        if sum(tag == "img" for tag, _ in scanned.tags) != images:
            found.append(f"{slide.id}: picture count differs from the manifest")
    return found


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
    scans = scan(document).slides
    rendered = [s.id for s in scans]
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
    required = set(expected).union(*(slide.value_keys for slide in slides))  # a chart shows values without hooks
    errors += [f"{key}: missing from the computed-values island" for key in sorted(required - set(island))]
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
    return errors + _generated_problems(document, deck, slides, scans)


_SHOWN_ATTRS = ("alt", "aria-label", "content", "placeholder", "title")


class _Shown(HTMLParser):
    """Everything a reader can meet, notes, tooltips and menus included, but no script, style or plain attribute."""

    def __init__(self, document: str):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._raw = False
        self.feed(document)
        self.close()

    def handle_starttag(self, tag, attrs):
        self._raw = tag in ("script", "style")
        self.parts += [value for name, value in attrs if name in _SHOWN_ATTRS and value and tag != "meta"]

    def handle_endtag(self, tag):
        self._raw = False

    def handle_data(self, data):
        if not self._raw and data.strip():
            self.parts.append(data)


def _renamed(deck: Deck, slides: tuple) -> tuple[Deck, tuple]:
    """The same deck with every internal identifier replaced by a meaningless one."""
    def new(name: str) -> str:
        return f"zq{sha256_bytes(name.encode('utf-8'))[:10]}"

    displays = {new(key): value.display for key, value in deck.values.items()}

    def path(name: str) -> str:
        pure = PurePosixPath(name)
        return str(pure.with_name(new(pure.name) + pure.suffix)) if name else name

    def item(old: CanvasItem) -> CanvasItem:
        if isinstance(old, TableItem):
            rows = tuple(tuple({"value": new(c["value"])} if isinstance(c, dict) else c for c in row) for row in old.rows)
            return replace(old, rows=rows, html=hooks(old.html))
        if isinstance(old, ChartItem):
            series = tuple({**group, "points": [{**p, "key": new(p["key"])} if "key" in p else p for p in group["points"]]}
                           for group in old.series)
            svg, keys = render_chart(_chart_spec(replace(old, series=series)), displays)
            return replace(old, series=series, value_keys=keys, svg_bytes=svg,
                           html=f'<div class="chart-wrap">{svg.decode("utf-8")}</div>')
        if isinstance(old, SvgItem):
            return replace(old, path=path(old.path), value_refs=tuple(map(new, old.value_refs)))
        if isinstance(old, ImageItem):
            return replace(old, path=path(old.path), recipe_path=path(old.recipe_path),
                           value_refs=tuple(map(new, old.value_refs)))
        return replace(old, html=hooks(old.html))

    def hooks(fragment: str) -> str:
        return VALUE_HOOK_RE.sub(lambda m: f'<span data-value="{new(htmllib.unescape(m.group(1)))}"></span>', fragment)

    def slide(old):
        items = tuple(map(item, old.items))
        # A chart is drawn before the deck is rendered, so its panel is drawn again from the new names.
        canvas = tuple(new_item.html if isinstance(new_item, ChartItem) else hooks(fragment)
                       for fragment, new_item in zip(old.canvas, items, strict=True))
        return replace(old, id=new(old.id), canvas=canvas, items=items,
                       value_keys=tuple(map(new, old.value_keys)),
                       equations=tuple((new(key), tex) for key, tex in old.equations),
                       bullet_refs=tuple(ref and new(ref) for ref in old.bullet_refs))

    values = {new(key): replace(v, key=new(v.key), source=new(v.source)) for key, v in deck.values.items()}
    sources = {new(key): {**source, "path": path(source["path"])} for key, source in deck.sources.items()}
    return (replace(deck, deck_id=new(deck.deck_id), prototype=new(deck.prototype), values=values, sources=sources,
                    slides=tuple(map(slide, deck.slides)), images=tuple(map(item, deck.images)),
                    assets={path(name): digest for name, digest in deck.assets.items()}),
            tuple(map(slide, slides)))


def check_id_invariance(deck: Deck, slides: tuple, render_fn: Callable[[Deck, tuple], str]) -> list[str]:
    """I1: rename every slide, value, source, reference and asset identifier; nothing a reader sees may change.

    This needs no list of forbidden spellings: whatever differs came from an identifier. Ids written inside an
    author's SVG are attributes and stay as they are. The renamed deck must also pass its own parity check, so a
    figure or value that ignored the new names cannot make the two renderings agree.
    """
    try:
        renamed, renamed_slides = _renamed(deck, slides)
    except ChartError as e:
        return [f"a chart depends on its value keys: {e}"]
    document = render_fn(renamed, renamed_slides)
    before, after = _Shown(render_fn(deck, slides)).parts, _Shown(document).parts
    if before == after:
        return [f"renamed deck: {problem}" for problem in parity(document, renamed, renamed_slides)]
    pairs = [(a, b) for a, b in zip(before, after) if a != b] or [(f"{len(before)} texts", f"{len(after)} texts")]
    return [f"internal identifier is shown: {a.strip()[:60]!r} became {b.strip()[:60]!r} when identifiers were renamed"
            for a, b in pairs[:5]]


def check_all(document: str, deck: Deck, slides: tuple) -> tuple[dict, list[str]]:
    """Return per-gate PASS/FAIL and the readable problems behind any FAIL."""
    phrases = frozenset(s.id for s in slides if deck.visual_contract == 1 and s.layout == "focus")
    frames = frozenset(s.id for s in slides if LAYOUTS[s.layout].standalone)
    violations = lint(document, deck.key_bold, phrases, frame_slides=frames, tokens_checked=deck.is_v3)
    if deck.is_v3:
        violations += _v3_rules(scan(document, True), deck, slides)
    nets = network_urls(document)
    par = parity(document, deck, slides)
    rules = RULES_V3 if deck.is_v3 else RULES_KEY_BOLD if deck.key_bold else RULES
    checks = {rule: "FAIL" if any(v.rule == rule for v in violations) else "PASS" for rule in rules}
    active = active_in_slides(document, frozenset(image.sha256 for image in deck.images))
    checks["offline"] = "FAIL" if nets else "PASS"
    checks["inert"] = "FAIL" if active else "PASS"
    checks["parity"] = "FAIL" if par else "PASS"
    problems = [f"{v.rule} [{v.slide}] {v.detail}" for v in violations] + \
               [f"offline: {u}" for u in nets] + [f"inert: {a}" for a in active] + [f"parity: {p}" for p in par]
    return checks, problems


# Finished-PPTX gate: R-size/R-font/R-bold/R-face on the saved slide XML, so a deck is judged by what
# PowerPoint opens and not only by the HTML it came from. Prose is decided per paragraph (a run split
# must not hide it); titles and equations are not prose.
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_PPTX_SKIP_SHAPES = ("title-band", "section-name", "section-number")
_PPTX_TITLE_PH = {"title", "ctrTitle", "subTitle"}
# What a shape is for is the last word of its name: editorial-title, section-index, cover-title. A heading may be
# bold throughout; a kicker or a number is also set small by design. Every other shape holds prose.
_HEADING_ROLES, _LABEL_ROLES = {"title", "heading"}, {"kicker", "number", "index"}
_LEAD_LINE_WORDS = 10
_SMALL_SHAPES = ("cover-meta", "v3-math-caption")  # /3 sets these at the theme's caption size, as on the HTML stage
_PPTX_FONT_HEAD, _PPTX_LIGHT = "Helvetica Neue", "Helvetica Neue Light"
_PROSE_WORDS, _PROSE_CJK = 6, 15
_CJK = re.compile("[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7a3]")
_CITATION = re.compile(r"\bdoi\b|arxiv|et al\.|\((?:19|20)\d\d\)", re.I)


@dataclass
class PptxReport:
    violations: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    undetermined: int = 0  # prose runs with no explicit sz or latin typeface: judged by inheritance, not here


def _is_prose(text: str) -> bool:
    return len(text.split()) >= _PROSE_WORDS or len(_CJK.findall(text)) >= _PROSE_CJK


def is_gated_prose(text: str) -> bool:
    """True when the PPTX gate holds this paragraph to its size floor (the bridge sizes tables by it)."""
    return _is_prose(text) and not _CITATION.search(text)


def _leads_its_shape(paragraphs: list[ET.Element]) -> bool:
    """Whether the first paragraph is a short bold line set larger than the regular text that follows it."""
    rows = []
    for p in paragraphs:
        runs = [r for r in p.findall(_A + "r") if (r.findtext(_A + "t") or "").strip()]
        props = [rp for rp in (r.find(_A + "rPr") for r in runs) if rp is not None]
        if runs:
            rows.append(("".join(r.findtext(_A + "t") for r in runs).strip(), [int(rp.get("sz") or 0) for rp in props],
                         len(props) == len(runs) and all(rp.get("b") == "1" for rp in props)))
    if len(rows) < 2 or not rows[0][2] or all(bold for _, _, bold in rows[1:]):
        return False
    text, sizes, _ = rows[0]
    rest = [size for _, others, _ in rows[1:] for size in others]
    return (len(text.split()) <= _LEAD_LINE_WORDS and text[-1] not in ".!?" and bool(rest) and min(rest) > 0
            and min(sizes) > max(rest))


def _paragraphs(root: ET.Element):
    """(shape name, skip_prose, is_heading, in_table, <a:p>) for every text paragraph the slide shows."""
    for sp in root.iter(_P + "sp"):
        c_nv = sp.find(f"{_P}nvSpPr/{_P}cNvPr")
        name = c_nv.get("name", "") if c_nv is not None else ""
        if name.startswith("Native Equation"):
            continue  # the maths and its text fallback are not prose
        ph = sp.find(f".//{_P}ph")
        role = name.rsplit("-", 1)[-1]
        skip = name in _PPTX_SKIP_SHAPES or role in _LABEL_ROLES or ph is not None and ph.get("type") in _PPTX_TITLE_PH
        paragraphs = list(sp.iter(_A + "p"))
        first = next((p for p in paragraphs if "".join(t.text or "" for t in p.iter(_A + "t")).strip()), None)
        leads = _leads_its_shape(paragraphs)
        for p in paragraphs:
            yield name, skip, role in _HEADING_ROLES or leads and p is first, False, p
    for tc in root.iter(_A + "tc"):
        for p in tc.iter(_A + "p"):
            yield "table", False, False, True, p


def _fit_problems(root: ET.Element) -> list[str]:
    """Boxes from shape coordinates only: a prose box must end inside the body, and the canvas above it must keep the bridge's gap.

    On a focus slide the prose is the aside: it keeps its column, and the canvas ends beside it instead.
    An editorial (/3) slide is known by its title shape: its body starts below the header, wherever that ends.

    shortcut: heights are what the bridge wrote, not PowerPoint's wrapped text, so text that overflows its own box is not seen; shapes without an xfrm are skipped.
    """
    tol, shapes = 0.5, []  # tol: EMU rounding of a 24 pt gap
    for tag in ("sp", "pic", "graphicFrame"):
        for el in root.iter(_P + tag):
            xf = el.find(f"{_P}spPr/{_A}xfrm")
            xf = xf if xf is not None else el.find(f"{_P}xfrm")
            off, ext = (xf.find(_A + "off"), xf.find(_A + "ext")) if xf is not None else (None, None)
            c_nv = el.find(f".//{_P}cNvPr")
            if off is None or ext is None or c_nv is None:
                continue
            left, top = int(off.get("x")) / EMU_PT, int(off.get("y")) / EMU_PT
            shapes.append((c_nv.get("name", ""), top, top + int(ext.get("cy")) / EMU_PT,
                           left, left + int(ext.get("cx")) / EMU_PT))
    header = [shape for shape in shapes if re.fullmatch(r"editorial-(?:title|kicker|number|separator|rule-\w+)", shape[0])]
    if any(name == "editorial-title" for name, *_ in header):
        body_top = max(bottom for _, _, bottom, _, _ in header)
        want, width = editorial_columns(load_tokens(), "focus")[1]
        shapes = [shape for shape in shapes if shape not in header]
    else:
        body_top, (want, _, width, _) = BODY_TOP, focus_boxes(BODY_TOP, 1)[1]
    asides = [shape for shape in shapes if shape[0] == ASIDE_SHAPE_NAME]
    prose = [shape[:3] for shape in shapes if shape[0].endswith("-prose")]
    canvas = [shape for shape in shapes if shape[0] != ASIDE_SHAPE_NAME and not shape[0].endswith("-prose")
              and body_top - tol <= shape[1] < BODY_BOTTOM - tol]
    found = []
    for name, top, bottom in prose + [shape[:3] for shape in asides + (canvas if asides else [])]:
        if top < body_top - tol or bottom > BODY_BOTTOM + tol:
            found.append(f"{name} spans {top:.1f}-{bottom:.1f} pt outside the body {body_top:g}-{BODY_BOTTOM:g}")
    if prose:
        prose_top = min(t for _, t, _ in prose)
        found += [f"{name} ends {bottom:.1f} pt, {prose_top - bottom:.1f} pt above prose (need {CANVAS_PROSE_GAP:g})"
                  for name, _, bottom, _, _ in canvas if bottom + CANVAS_PROSE_GAP > prose_top + tol]
    for _, _, _, left, right in asides:
        if abs(left - want) > tol or abs(right - want - width) > tol:
            found.append(f"aside spans {left:.1f}-{right:.1f} pt across (want {want:.1f}-{want + width:.1f})")
        found += [f"{name} ends {left - end:.1f} pt beside the aside (need {PANEL_GAP:g})"
                  for name, _, _, _, end in canvas if end + PANEL_GAP > left + tol]
    return found


def lint_pptx(path: Path | str) -> PptxReport:
    """Judge a saved deck: prose runs under their floor, off-contract faces, unbounded bold, code faces."""
    report, small = PptxReport(), round(load_tokens()["type"]["caption_pt"] * 100)
    with ZipFile(path) as z:
        parts = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                       key=lambda n: int(re.findall(r"\d+", n)[0]))
        if not parts:  # an empty package would otherwise report a vacuous PASS
            raise BadZipFile("no slides in the package")
        for part in parts:
            sid = Path(part).stem
            root = ET.fromstring(z.read(part))
            slide_spans, visible = 0, []
            for name, skip, heading, in_table, p in _paragraphs(root):
                all_runs = p.findall(_A + "r")
                text = "".join(r.findtext(_A + "t") or "" for r in all_runs)  # words span whitespace-only runs
                visible.append(text)
                runs = [r for r in all_runs if (r.findtext(_A + "t") or "").strip()]
                if not runs:
                    continue
                props = [r.find(_A + "rPr") for r in runs]
                for rp in props:  # R-font: any visible run, prose or not
                    for tag in ("latin", "ea", "cs"):
                        face = rp.find(_A + tag) if rp is not None else None
                        face_name = face.get("typeface") or "" if face is not None else ""
                        if face_name.startswith("+"):
                            continue  # theme reference (+mn-lt): resolved by the master, counted as undetermined
                        if face is not None and not face_name.startswith(_PPTX_FONT_HEAD):
                            report.violations.append(Violation("R-font", sid, f"{name} {tag} {face.get('typeface')}"))
                bold = [rp is not None and rp.get("b") == "1" for rp in props]
                if in_table and not skip and not _is_prose(text):  # numbers and labels: a lower floor, not none
                    low = [rp.get("sz") for rp in props if rp is not None and rp.get("sz")
                           and int(rp.get("sz")) < TABLE_FLOOR_SZ]
                    if low and not _CITATION.search(text):
                        report.violations.append(Violation(
                            "R-size", sid, f"{name} {min(int(z_) for z_ in low) / 100:g} pt below "
                                           f"{TABLE_FLOOR_SZ / 100:g}: {text[:40]!r}"))
                    continue
                if skip or not (_is_prose(text) or name in _SMALL_SHAPES):
                    continue
                floor = CAPTION_SZ if in_table or name.endswith("caption") else PROSE_SZ
                if name in _SMALL_SHAPES:
                    floor = small
                sizes = [int(rp.get("sz")) if rp is not None and rp.get("sz") else None for rp in props]
                report.undetermined += sum(
                    1 for rp, z_ in zip(props, sizes)
                    if z_ is None or rp.find(_A + "latin") is None or rp.find(_A + "latin").get("typeface", "").startswith("+"))
                low = [z_ for z_ in sizes if z_ is not None and z_ < floor]
                if low and not _CITATION.search(text):
                    report.violations.append(Violation("R-size", sid, f"{name} {min(low) / 100:g} pt below "
                                                                     f"{floor / 100:g}: {text[:40]!r}"))
                lights = [rp.find(_A + "latin") for rp, b in zip(props, bold) if not b and rp is not None]
                if any(f is not None and f.get("typeface") != _PPTX_LIGHT and not f.get("typeface", "").startswith("+")
                       for f in lights):
                    report.warnings.append(f"{sid} {name}: non-bold prose run not {_PPTX_LIGHT}: {text[:40]!r}")
                if in_table or heading:
                    continue  # header rows and headings are bold by design
                if all(bold):
                    report.violations.append(Violation("R-bold", sid, f"whole paragraph bold: {text[:40]!r}"))
                    continue
                spans, cur = [], 0
                for r in all_runs:
                    t = r.findtext(_A + "t") or ""
                    rp = r.find(_A + "rPr")
                    b, n = rp is not None and rp.get("b") == "1", len(t.split())
                    if not t.strip():
                        continue  # a space between two bold runs neither joins nor splits the phrase
                    if b:
                        cur += n
                    elif cur:
                        spans.append(cur)
                        cur = 0
                if cur:
                    spans.append(cur)
                slide_spans += len(spans)
                report.violations += [Violation("R-bold", sid, f"{name}: {m}")
                                      for m in key_bold_problems(len(text.split()), spans)]
            report.violations += [Violation("R-fit", sid, d) for d in _fit_problems(root)]
            if slide_spans > MAX_KEY_SPANS_SLIDE:
                report.violations.append(Violation("R-bold", sid, f"{slide_spans} key spans (max {MAX_KEY_SPANS_SLIDE})"))
            joined = " ".join(" ".join(visible).split())
            for label, pattern in FACE_PATTERNS:
                m = pattern.search(joined)
                if m:
                    report.violations.append(Violation("R-face", sid, f"visible {label}: {m.group(0).strip()!r}"))
    return report


def main(argv: list[str]) -> int:
    """`python3 -m v4.verify deck.pptx ...` from scripts/: exit 1 on a violation, 0 otherwise; 2 on bad input, which wins over 1."""
    if not argv or not all(a.endswith(".pptx") for a in argv):
        print("usage: python3 -m v4.verify DECK.pptx [DECK.pptx ...]", file=sys.stderr)
        return 2
    failed = unreadable = False
    for deck in argv:
        try:
            rep = lint_pptx(deck)
        except (OSError, BadZipFile, ET.ParseError) as exc:  # bad input (2), not a deck violation (1)
            print(f"cannot read {deck}: {exc}", file=sys.stderr)
            unreadable = True
            continue
        failed |= bool(rep.violations)
        for v in rep.violations:
            print(f"{v.rule} [{v.slide}] {v.detail}")
        for w in rep.warnings:
            print(f"warn {w}")
        print(f"{deck}: {'FAIL' if rep.violations else 'PASS'} - {len(rep.violations)} violation(s), "
              f"{len(rep.warnings)} warning(s), {rep.undetermined} undetermined run(s)")
    return 2 if unreadable else int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
