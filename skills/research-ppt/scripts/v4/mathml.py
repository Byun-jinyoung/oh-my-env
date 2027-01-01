"""Offline TeX to MathML for research-ppt-v4/2: a small subset, stdlib only, no network.

Anything outside the subset raises TexError, so a deck can only ever ship markup this module
built: the MathML allowlist is a property of this output, not of a sanitiser downstream.

The subset is chosen to sit inside what `latex2mathml` accepts, because the Stage 2 PPTX route
converts the *same* TeX string with latex2mathml and Word's mathml2omml.xsl. A construct only
one of the two understands would let the HTML deck and the PPTX disagree about one claim.
"""

from __future__ import annotations

import re
from html import escape

ALLOWED_TAGS = ("math", "mrow", "mi", "mn", "mo", "msub", "msup", "msubsup",
                "mover", "munder", "mfrac", "msqrt", "mtext", "mspace")
# Per tag, the only attributes this module emits; verify.py rejects anything else inside <math>.
ALLOWED_ATTRS = {"math": {"display"}, "mover": {"accent"}, "munder": {"accent"},
                 "mi": {"mathvariant"}, "mspace": {"width"}}
ATTR_VALUES = {"display": {"inline", "block"}, "accent": {"true"}, "mathvariant": {"normal"},
               "width": {"0.167em", "0.25em", "0.278em"}}

# Only the capitals that are real LaTeX macros: `\Alpha` is not, and latex2mathml rejects it.
GREEK = {
    "alpha": "\u03b1", "beta": "\u03b2", "gamma": "\u03b3", "delta": "\u03b4",
    "epsilon": "\u03b5", "varepsilon": "\u03b5", "zeta": "\u03b6", "eta": "\u03b7",
    "theta": "\u03b8", "vartheta": "\u03d1", "iota": "\u03b9", "kappa": "\u03ba",
    "lambda": "\u03bb", "mu": "\u03bc", "nu": "\u03bd", "xi": "\u03be", "pi": "\u03c0",
    "rho": "\u03c1", "sigma": "\u03c3", "tau": "\u03c4", "upsilon": "\u03c5",
    "phi": "\u03c6", "varphi": "\u03d5", "chi": "\u03c7", "psi": "\u03c8", "omega": "\u03c9",
    "Gamma": "\u0393", "Delta": "\u0394", "Theta": "\u0398", "Lambda": "\u039b",
    "Xi": "\u039e", "Pi": "\u03a0", "Sigma": "\u03a3", "Upsilon": "\u03a5",
    "Phi": "\u03a6", "Psi": "\u03a8", "Omega": "\u03a9",
}
OPS = {
    "le": "\u2264", "leq": "\u2264", "ge": "\u2265", "geq": "\u2265", "ne": "\u2260",
    "neq": "\u2260", "approx": "\u2248", "times": "\u00d7", "div": "\u00f7", "pm": "\u00b1",
    "to": "\u2192", "rightarrow": "\u2192", "leftarrow": "\u2190", "cdot": "\u22c5",
    "propto": "\u221d", "sim": "\u223c", "infty": "\u221e", "sum": "\u2211", "prod": "\u220f",
    "int": "\u222b", "partial": "\u2202", "nabla": "\u2207", "ast": "\u2217",
    "langle": "\u27e8", "rangle": "\u27e9",
}
ACCENTS = {"hat": "\u005e", "bar": "\u00af", "tilde": "\u007e", "vec": "\u2192"}
SPACES = {",": "0.167em", ";": "0.278em", " ": "0.25em"}
# A lone ASCII hyphen is a binary minus in mathematics, which is what latex2mathml emits too.
OP_CHARS = {"-": "\u2212"}
OP_ASCII = "-+=<>/()[]|,.:;!*"
DELIMITERS = "()[]|"

_TOKEN_RE = re.compile(r"""
      (?P<textmacro>\\(?:text|mathrm)\{[^{}$]*\})
    | (?P<macro>\\[A-Za-z]+|\\[,;|%]|\\\ )
    | (?P<number>\d+(?:\.\d+)?)
    | (?P<letter>[A-Za-z])
    | (?P<op>[-+=<>/()\[\]|,.:;!*])
    | (?P<brace>[{}])
    | (?P<sub>_)
    | (?P<sup>\^)
    | (?P<space>\s+)
""", re.VERBOSE)
_TEXT_RE = re.compile(r"\\(text|mathrm)\{([^{}$]*)\}")
_TEXT_BODY_RE = re.compile(r"^[A-Za-z0-9 .,:;%()/+\-\u00c5]*$")
# An unescaped `$` opens or closes inline math; `\$` is the literal dollar sign.
_DOLLAR_RE = re.compile(r"(?<!\\)\$")


class TexError(ValueError):
    """The TeX string used something outside the v4/2 subset."""


def _tokens(tex: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    while pos < len(tex):
        m = _TOKEN_RE.match(tex, pos)
        if not m:
            raise TexError(f"unsupported character {tex[pos]!r} in {tex!r}")
        if m.lastgroup != "space":
            out.append((m.lastgroup, m.group()))
        pos = m.end()
    return out


class _Parser:
    """Recursive descent over the token list; every method returns one MathML element."""

    def __init__(self, tokens: list[tuple[str, str]]):
        self.tokens, self.i = tokens, 0

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def _take(self) -> tuple[str, str]:
        token = self._peek()
        if token is None:
            raise TexError("the TeX ends while an argument is still open")
        self.i += 1
        return token

    def row(self, closing: bool = False) -> str:
        """Atoms until the end, or until the '}' that `closing` promises."""
        parts = []
        while True:
            token = self._peek()
            if token is None:
                if closing:
                    raise TexError("unclosed '{'")
                return "".join(parts)
            if token == ("brace", "}"):
                if not closing:
                    raise TexError("unmatched '}'")
                self.i += 1
                return "".join(parts)
            parts.append(self.atom())

    def atom(self) -> str:
        base, sub, sup = self.base(), None, None
        while self._peek() in (("sub", "_"), ("sup", "^")):
            kind, _ = self._take()
            if kind == "sub" and sub is None:
                sub = self.arg()
            elif kind == "sup" and sup is None:
                sup = self.arg()
            else:
                raise TexError(f"double {kind}script")
        if sub is not None and sup is not None:
            return f"<msubsup>{base}{sub}{sup}</msubsup>"
        if sub is not None:
            return f"<msub>{base}{sub}</msub>"
        if sup is not None:
            return f"<msup>{base}{sup}</msup>"
        return base

    def arg(self) -> str:
        """One braced group or one single token: either way exactly one MathML element."""
        if self._peek() == ("brace", "{"):
            self.i += 1
            return f"<mrow>{self.row(True)}</mrow>"
        return self.base()

    def base(self) -> str:
        kind, text = self._take()
        if kind == "brace":
            if text != "{":
                raise TexError("unmatched '}'")
            return f"<mrow>{self.row(True)}</mrow>"
        if kind == "number":
            return f"<mn>{text}</mn>"
        if kind == "letter":
            return f"<mi>{text}</mi>"
        if kind == "op":
            return f"<mo>{escape(OP_CHARS.get(text, text))}</mo>"
        if kind == "textmacro":
            return self._text(text)
        if kind in ("sub", "sup"):
            raise TexError(f"{text!r} has nothing to attach to")
        return self._macro(text)

    @staticmethod
    def _text(token: str) -> str:
        name, body = _TEXT_RE.fullmatch(token).groups()
        body = body.replace("\\AA", "\u00c5").replace("\\%", "%")
        if not _TEXT_BODY_RE.match(body):
            raise TexError(rf"\{name}{{...}} may hold only plain words, digits and simple punctuation")
        if name == "mathrm" and body.isalnum():
            return f'<mi mathvariant="normal">{escape(body)}</mi>'
        return f"<mtext>{escape(body)}</mtext>"

    def _macro(self, token: str) -> str:
        name = token[1:]
        if name in SPACES:
            return f'<mspace width="{SPACES[name]}"/>'
        if name in GREEK:
            return f"<mi>{GREEK[name]}</mi>"
        if name in OPS:
            return f"<mo>{OPS[name]}</mo>"
        if name in ACCENTS:
            return f'<mover accent="true">{self.arg()}<mo>{escape(ACCENTS[name])}</mo></mover>'
        if name == "frac":
            return f"<mfrac>{self.arg()}{self.arg()}</mfrac>"
        if name == "sqrt":
            return f"<msqrt>{self.arg()}</msqrt>"
        if name == "AA":
            return '<mi mathvariant="normal">\u00c5</mi>'
        if name == "%":
            return "<mo>%</mo>"
        if name == "|":
            return "<mo>\u2016</mo>"
        if name in ("left", "right"):
            kind, delim = self._take()
            if (kind, delim) == ("macro", "\\|"):
                return "<mo>\u2016</mo>"
            if kind != "op" or delim not in DELIMITERS:
                raise TexError(rf"\{name} needs one of {DELIMITERS!r}, not {delim!r}")
            return f"<mo>{escape(delim)}</mo>"
        raise TexError(f"unsupported macro {token!r}. Supported macros include "
                       r"\frac \sqrt \text \mathrm \left \right \AA and these names after a backslash "
                       f"(Greek: {' '.join(sorted(GREEK))}, operators: {' '.join(sorted(OPS))}, "
                       f"accents: {' '.join(sorted(ACCENTS))})")


def to_mathml(tex: str, display: bool = False) -> str:
    """Convert one TeX string to a single <math> element, or raise TexError."""
    if "**" in tex:
        raise TexError("bold markers are not allowed inside math")
    body = _Parser(_tokens(tex)).row()
    if not body:
        raise TexError("empty math")
    return f'<math display="{"block" if display else "inline"}"><mrow>{body}</mrow></math>'


def math_segments(text: str) -> list[tuple[str, bool]]:
    """Split text on unescaped `$`: [(segment, is_math)], prose already un-escaped.

    `$$...$$` therefore opens an empty span and is refused: display math is a canvas item.
    """
    marks = [m.start() for m in _DOLLAR_RE.finditer(text)]
    if len(marks) % 2:
        raise TexError(f"unpaired $ delimiter in {text!r}")
    segments, pos = [], 0
    for opening, closing in zip(marks[::2], marks[1::2]):
        if opening > pos:
            segments.append((text[pos:opening].replace("\\$", "$"), False))
        tex = text[opening + 1:closing]
        if not tex.strip():
            raise TexError(f"empty $...$ span in {text!r}")
        segments.append((tex, True))
        pos = closing + 1
    if pos < len(text):
        segments.append((text[pos:].replace("\\$", "$"), False))
    return segments


def tex_spans(text: str) -> list[str]:
    return [seg for seg, is_math in math_segments(text) if is_math]


def inline_html(text: str, enabled: bool) -> str:
    """Escape prose and convert `$...$` to MathML; byte-identical to escape() when off or $-free."""
    if not enabled or "$" not in text:
        return escape(text)
    return "".join(to_mathml(seg) if is_math else escape(seg) for seg, is_math in math_segments(text))
