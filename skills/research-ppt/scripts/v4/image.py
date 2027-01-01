"""Check a prepared PNG, its placed resolution and its provenance recipe (stdlib only)."""

from __future__ import annotations

import hashlib
import math
import re
import struct
import zlib
from dataclasses import dataclass

from .tokens import IMAGE_MAX_BYTES, IMAGE_MAX_PX

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
CORE_TRANSFORMS = ("crop", "aspect_downscale", "lossless_png")
# Provenance-tracked presentation edits prepared before PNG packaging (never alter underlying measurements).
ADAPTATION_TRANSFORMS = ("annotate", "highlight", "recompose", "relabel", "mask_clutter")
ALLOWED_TRANSFORMS = (*CORE_TRANSFORMS, *ADAPTATION_TRANSFORMS)
SOURCE_KINDS = ("pdf", "png")
SCOPES = ("internal", "external")
# These can carry local paths, user names and device details into a published deck.
FORBIDDEN_CHUNKS = (b"tEXt", b"zTXt", b"iTXt", b"eXIf")
# iCCP stays out: a profile holds free text (often the monitor's name) and viewers apply it differently.
_SAFE_CHUNKS = (b"IHDR", b"PLTE", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"pHYs", b"IDAT", b"IEND")
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_DEPTHS = {0: (1, 2, 4, 8), 2: (8,), 3: (1, 2, 4, 8), 4: (8,), 6: (8,)}
# A chunk with room to spare is room to hide text in.
_LENGTHS = {b"IHDR": 13, b"sRGB": 1, b"gAMA": 4, b"cHRM": 32, b"pHYs": 9, b"IEND": 0}
_TRNS_LENGTHS = {0: 2, 2: 6}
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_LOCAL_PATH_RE = re.compile(r"\s*(?:[/\\~]|[a-z]:[/\\]|file:)", re.IGNORECASE)
_TEXT_FIELDS = ("source_id", "figure_ref", "license", "tool_version")


class ImageValidationError(ValueError):
    """The picture cannot be placed in a deck; the message says why."""


@dataclass(frozen=True)
class PngInfo:
    width: int
    height: int
    bit_depth: int
    color_type: int
    sha256: str
    chunks: tuple[bytes, ...]


def _chunks(raw: bytes) -> list[tuple[bytes, bytes]]:
    if not raw.startswith(PNG_MAGIC):
        raise ImageValidationError("not a PNG file")
    found, at = [], len(PNG_MAGIC)
    while at < len(raw):
        if found and found[-1][0] == b"IEND":
            raise ImageValidationError("the PNG has data after IEND")
        if at + 12 > len(raw):
            raise ImageValidationError("the PNG is cut short")
        length, name = struct.unpack_from(">I4s", raw, at)
        end = at + 12 + length
        if end > len(raw):
            raise ImageValidationError("the PNG is cut short")
        body = raw[at + 8:end - 4]
        if zlib.crc32(name + body) != struct.unpack_from(">I", raw, end - 4)[0]:
            raise ImageValidationError(f"the PNG is damaged: CRC mismatch in {name.decode('latin-1')!r}")
        found.append((name, body))
        at = end
    if not found or found[-1][0] != b"IEND":
        raise ImageValidationError("the PNG has no IEND chunk")
    return found


def _check_layout(chunks: list[tuple[bytes, bytes]]) -> None:
    """Refuse known chunks that are repeated, misplaced or longer than their format allows."""
    names = [name for name, _ in chunks]
    if names[0] != b"IHDR":
        raise ImageValidationError("the PNG must start with IHDR")
    for name, body in chunks:
        if name != b"IDAT" and name in _SAFE_CHUNKS and names.count(name) > 1:
            raise ImageValidationError(f"the PNG repeats its {name.decode()} chunk")
        if len(body) != _LENGTHS.get(name, len(body)):
            raise ImageValidationError(f"the PNG has a {name.decode()} chunk of the wrong length")
    if b"IDAT" not in names:
        raise ImageValidationError("the PNG has no IDAT chunk")
    first, count = names.index(b"IDAT"), names.count(b"IDAT")
    if names[first:first + count] != [b"IDAT"] * count:
        raise ImageValidationError("the PNG has other chunks between its IDAT chunks")
    depth, color = chunks[0][1][8:10]
    for name in (b"PLTE", b"tRNS"):
        if name in names and names.index(name) > first:
            raise ImageValidationError(f"the PNG {name.decode()} chunk must precede IDAT")
    if b"PLTE" in names and b"tRNS" in names and names.index(b"PLTE") > names.index(b"tRNS"):
        raise ImageValidationError("the PNG PLTE chunk must precede tRNS")
    header = dict(chunks[:first])
    palette = header.get(b"PLTE")
    if color == 3 and palette is None:
        raise ImageValidationError("the indexed PNG is missing PLTE")
    if palette is not None:
        max_colors = 2 ** depth if color == 3 else 256
        if color in (0, 4) or len(palette) % 3 or not 3 <= len(palette) <= 3 * max_colors:
            raise ImageValidationError("the PNG has an invalid PLTE chunk for its color type or bit depth")
    clear = header.get(b"tRNS")
    if clear is not None and not (len(clear) <= len(palette) // 3 if color == 3
                                  else len(clear) == _TRNS_LENGTHS.get(color)):
        raise ImageValidationError("the PNG has a tRNS chunk of the wrong length")


def _check_pixels(data: bytes, width: int, height: int, bits: int, interlaced: bool) -> None:
    """Refuse pixels that are not one whole zlib stream of exactly this size with known row filters.

    The stream is read in blocks, so a small file that expands without end costs no memory.
    """
    spans, expected = [], 0  # where each pass's filter bytes sit: start, stop, stride
    for x, y, dx, dy in _ADAM7 if interlaced else ((0, 0, 1, 1),):
        columns, rows = max(0, -((x - width) // dx)), max(0, -((y - height) // dy))
        if columns and rows:
            stride = 1 + (columns * bits + 7) // 8
            spans.append((expected, expected + rows * stride, stride))
            expected += rows * stride
    stream, total = zlib.decompressobj(), 0
    try:
        while total <= expected and not stream.eof:
            block = stream.decompress(data, 1 << 20)
            data = stream.unconsumed_tail
            if not block and not data:
                break
            for start, stop, stride in spans:
                first = start - total if start >= total else (start - total) % stride
                if max(block[first:max(0, stop - total):stride], default=0) > 4:
                    raise ImageValidationError("the PNG pixel data uses an unknown row filter")
            total += len(block)
    except zlib.error:
        raise ImageValidationError("the PNG pixel data is damaged") from None
    if total != expected or not stream.eof or stream.unused_data:
        raise ImageValidationError("the PNG pixel data does not match its declared size")


def inspect_png(raw: bytes, max_side: int | None = None) -> PngInfo:
    """Return the facts of an undamaged PNG whatever metadata it carries, or raise ImageValidationError."""
    chunks = _chunks(raw)
    _check_layout(chunks)
    width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunks[0][1])
    if not width or not height:
        raise ImageValidationError("the PNG has no size")
    if max_side and max(width, height) > max_side:
        raise ImageValidationError(f"the PNG is {width}x{height} px: the limit is {max_side} px a side")
    if depth == 16:
        raise ImageValidationError("the PNG is 16-bit: export it as 8-bit first, so you choose the range")
    if depth not in _DEPTHS.get(color, ()) or compression or filtering or interlace > 1:
        raise ImageValidationError("the PNG header has an invalid bit depth, colour type or method")
    data = b"".join(body for name, body in chunks if name == b"IDAT")
    _check_pixels(data, width, height, depth * _CHANNELS[color], interlace == 1)
    return PngInfo(width, height, depth, color, hashlib.sha256(raw).hexdigest(), tuple(name for name, _ in chunks))


def read_png(raw: bytes) -> PngInfo:
    """Return the facts of one deck-ready PNG: undamaged, within the limits and free of metadata."""
    if len(raw) > IMAGE_MAX_BYTES:
        raise ImageValidationError(f"the PNG is larger than {IMAGE_MAX_BYTES // 1024 ** 2} MB")
    info = inspect_png(raw, IMAGE_MAX_PX)
    for name in info.chunks:
        if name not in _SAFE_CHUNKS:
            kind = "metadata" if name in FORBIDDEN_CHUNKS else "an unsupported chunk"
            raise ImageValidationError(f"the PNG carries {kind} ({name.decode('latin-1')!r}): "
                                       "run prepare_image.py on it")
    return info


def _finite(value: object) -> bool:
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:  # an integer too large for a float
        return False


def _positive(*values: object) -> bool:
    return all(_finite(value) and value > 0 for value in values)


def effective_ppi(px_w: int, px_h: int, pt_w: float, pt_h: float) -> float:
    """Pixels per inch once the picture is fitted whole, undistorted, into a pt_w x pt_h box."""
    if not _positive(px_w, px_h, pt_w, pt_h):
        raise ImageValidationError("the picture and its box need a positive, finite width and height")
    return 72 / min(pt_w / px_w, pt_h / px_h)


def placed_text_pt(est: float | None, crop_w: float, crop_h: float, box_w: float, box_h: float) -> float | None:
    """Size on the slide of text that measures est points in the crop, fitted like effective_ppi.

    None (not measurable) stays None.
    """
    if not _positive(crop_w, crop_h, box_w, box_h) or not (est is None or _positive(est)):
        raise ImageValidationError("the text, the crop and its box need positive, finite sizes")
    return None if est is None else est * min(box_w / crop_w, box_h / crop_h)


def _pdf_problems(recipe: dict) -> list[str]:
    problems = []
    page, box, size = (recipe.get(key) for key in ("page", "bbox_pt", "crop_size_pt"))
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        problems.append("page must be a whole number from 1")
    if not (isinstance(box, list) and len(box) == 4 and all(map(_finite, box))
            and 0 <= box[0] < box[2] and 0 <= box[1] < box[3]):
        problems.append("bbox_pt must be [x0, y0, x1, y1] with x0 < x1 and y0 < y1")
    elif not (isinstance(size, list) and len(size) == 2 and _positive(*size)
              and all(abs(side - (box[i + 2] - box[i])) <= 0.001 for i, side in enumerate(size))):
        problems.append("crop_size_pt must be the width and height of bbox_pt")
    if not _positive(recipe.get("dpi")):
        problems.append("dpi must be a positive number")
    if "est_min_text_pt" not in recipe:
        problems.append("est_min_text_pt is missing (null means not measurable)")
    return problems


def check_recipe(recipe: dict, png_sha256: str) -> list[str]:
    """Return every reason the recipe does not vouch for these PNG bytes; an empty list means it does."""
    if not isinstance(recipe, dict):
        return ["the image recipe must be a JSON object"]
    problems = []
    for key, allowed in (("source_kind", SOURCE_KINDS), ("scope", SCOPES)):
        if recipe.get(key) not in allowed:
            problems.append(f"{key} must be one of {', '.join(allowed)}")
    for key in _TEXT_FIELDS:
        if not isinstance(recipe.get(key), str) or not recipe[key].strip():
            problems.append(f"{key} is missing")
    if isinstance(recipe.get("source_id"), str) and _LOCAL_PATH_RE.match(recipe["source_id"]):
        problems.append("source_id must be a public name such as a DOI, not a local path")
    if recipe.get("source_kind") == "pdf":
        problems += _pdf_problems(recipe)
    if recipe.get("est_min_text_pt") is not None and not _positive(recipe["est_min_text_pt"]):
        problems.append("est_min_text_pt must be null or a positive number")
    for key in ("source_sha256", "png_sha256"):
        if not isinstance(recipe.get(key), str) or not _SHA256_RE.fullmatch(recipe[key]):
            problems.append(f"{key} must be 64 lowercase hex digits")
    if recipe.get("png_sha256") != png_sha256:
        problems.append("png_sha256 does not match the PNG: prepare the image again")
    transforms = recipe.get("transforms")
    if not isinstance(transforms, list):
        problems.append("transforms must be a list")
    else:
        problems += [f"transform {name!r} is not allowed (only {', '.join(ALLOWED_TRANSFORMS)})"
                     for name in transforms if name not in ALLOWED_TRANSFORMS]
        if any(name in ADAPTATION_TRANSFORMS for name in transforms) and recipe.get("source_kind") != "png":
            problems.append("adaptation transforms require source_kind 'png' (prepare the adapted PNG first)")
    if "adaptation_note" in recipe:
        note = recipe["adaptation_note"]
        if not isinstance(note, str) or not note.strip():
            problems.append("adaptation_note must be a non-empty string")
        elif isinstance(transforms, list) and not any(name in ADAPTATION_TRANSFORMS for name in transforms):
            problems.append("adaptation_note requires at least one adaptation transform")
    return problems
