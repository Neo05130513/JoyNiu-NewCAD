"""Cross-check labelled dimensions against the original drawing pixels."""

from __future__ import annotations

import csv
import io
import math
import os
import re
import time
from dataclasses import dataclass, field, replace
from itertools import groupby
from operator import itemgetter

_FIELD_LABELS: dict[str, list[str]] = {
    "base_length": [
        r"\b(?:base|overall)[ \t]*length\b", r"(?:底座|基座|总)长度?",
        r"\b(?:base|overall)\b", r"(?<![\u3400-\u9fff])长度\b",
    ],
    "base_width": [
        r"\b(?:base|overall)[ \t]*width\b", r"(?:底座|基座|总)宽度?",
        r"(?<![\u3400-\u9fff])宽度?\b",
    ],
    "base_thickness": [r"(?:thickness|厚度)\b"],
    "upper_length": [r"\bupper[ \t]*length\b", r"(?:上部|上)长度?", r"(?:upper|span|上部)\b"],
    # Do not map a generic ``depth`` token to upper_width: the acceptance
    # drawing's 30-mm right-view value is a pocket length along Y, while the
    # upper body itself is 50 mm wide.
    "upper_width": [
        r"(?:upper\s*width|transverse|横向)\b",
        r"(?:上部宽度|上宽)",
    ],
    "upper_height": [r"upper\s*height\b", r"(?:上部|上体|上)高度?", r"(?<![\u3400-\u9fff])高度?\b"],
    "total_height": [r"(?:overall\s*height|total\s*height|总高|总高度)\b"],
    # ``slot`` by itself is ambiguous with the 30-mm rectangular pocket
    # length, so only explicit opening/notch labels are accepted here.
    "notch_opening": [
        r"(?:opening|notch)\b",
        r"(?:缺口|开口|槽宽)",
    ],
    "notch_radius": [r"(?:radius)\b", r"半径"],
    # Explicit C-semantics labels let the compatibility recognizer consume a
    # reviewer/OCR result that calls out the shallow pockets separately from
    # the historical notchOpening field.
    "slot_length": [
        r"(?:slot\s*(?:length|len)|pocket\s*length)\b",
        r"(?:槽长|槽长度)",
    ],
    "slot_width": [r"slot\s*width\b", r"槽宽度"],
    "pocket_depth": [
        r"(?:pocket\s*depth|slot\s*depth|pocket\s*deep)\b",
        r"(?:槽深|口深)",
    ],
    "saddle_depth": [r"(?:saddle\s*depth|saddle\s*width)\b", r"贯穿宽度"],
    "hole_depth": [r"(?:hole\s*depth|through\s*depth)\b", r"(?:孔深|贯穿深度)"],
    "boss_diameter": [r"(?:diameter|dia|直径|凸台)\b"],
    "boss_center_distance": [r"(?:center\s*distance|centres?|中心距)\b"],
}


_NUMBER = r"[0-9]+(?:[.,][0-9]+)?"
_LABEL_PATTERNS = {
    name: re.compile(
        rf"(?:{'|'.join(labels)})[ \t]*(?:[:：=][ \t]*)?(?:Ø|φ|Φ|R)?[ \t]*"
        rf"(?P<number>{_NUMBER})(?=$|\s|mm\b|毫米|[;；])"
        r"(?!\s*(?:[.,]\s*[0-9]|(?:cm|in|inch|inches)\b|英寸))",
        re.IGNORECASE,
    )
    for name, labels in _FIELD_LABELS.items()
}
_CJK_SPACE = re.compile(r"(?<=[\u3400-\u9fff])[ \t]+(?=[\u3400-\u9fff])")
_CJK_PAIR = re.compile(r"[\u3400-\u9fff]{2}")
Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class Observation:
    value: float
    box: Box
    with_unit: Box
    confidence: float

    @property
    def bbox(self) -> dict[str, int]:
        x, y, right, bottom = self.box
        return {"x": x, "y": y, "width": right - x, "height": bottom - y}


@dataclass
class LabelledOCR:
    raw_text: str = ""
    measurements: dict[str, Observation] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    unresolved: set[str] = field(default_factory=set)


def _box(row: dict[str, str]) -> Box:
    x, y = int(row["left"]), int(row["top"])
    return x, y, x + int(row["width"]), y + int(row["height"])


def page_observations(tsv: str) -> dict[str, list[Observation]]:
    words = (row for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
             if row["level"] == "5" and row["text"].strip())
    result: dict[str, list[Observation]] = {}
    for _, rows in groupby(words, itemgetter("page_num", "block_num", "par_num", "line_num")):
        line = ""
        spans = []
        for row in rows:
            word = _CJK_SPACE.sub("", row["text"].strip())
            if line and not _CJK_PAIR.fullmatch(line[-1] + word[0]):
                line += " "
            start = len(line)
            line += word
            spans.append((start, len(line), row))
        for name, pattern in _LABEL_PATTERNS.items():
            for match in pattern.finditer(line):
                start, end = match.span("number")
                for i, (left, right, row) in enumerate(spans):
                    if left <= start and end <= right:
                        box = _box(row)
                        with_unit = box
                        if i + 1 < len(spans) and spans[i + 1][2]["text"].strip().lower() in {"mm", "毫米"}:
                            x, y, r, b = _box(spans[i + 1][2])
                            with_unit = min(box[0], x), min(box[1], y), max(box[2], r), max(box[3], b)
                        value = float(match["number"].replace(",", "."))
                        if math.isfinite(value):
                            result.setdefault(name, []).append(Observation(
                                value, box, with_unit, min(1.0, max(0.0, float(row["conf"]) / 100)),
                            ))
                        break
    return result


def _crop_region(image, box: Box, *, enlarge: bool = False):
    from PIL import Image

    x, y, right, bottom = box
    width, height = right - x, bottom - y
    if width <= 0 or height <= 0 or width > 2048 or height > 512:
        return None
    clipped = max(0, x - 2), max(0, y - 2), min(image.width, right + 2), min(image.height, bottom + 2)
    if clipped[2] <= clipped[0] or clipped[3] <= clipped[1]:
        return None
    region = image.crop(clipped).convert("L")
    if region.height < 24 or enlarge:
        scale = min(3, max(1, 48 / region.height))
        region = region.resize((round(region.width * scale), round(region.height * scale)), Image.Resampling.LANCZOS)
    return region


def _parse_crop_words(words: list[tuple[str, float]]) -> tuple[float, float] | None:
    match = re.fullmatch(rf"(?:[RrØøΦφ]\s*)?({_NUMBER})(?:\s*(?:mm|毫米))?",
                         " ".join(s for s, _ in words), re.IGNORECASE)
    if match:
        value = float(match[1].replace(",", "."))
        if math.isfinite(value):
            return value, min(conf for _, conf in words)
    return None


def _read_crop(image, box: Box, lang: str, deadline: float, psm: int) -> tuple[float, float] | None:
    from PIL import ImageOps
    import pytesseract

    region = _crop_region(image, box, enlarge=psm == 8)
    if region is None:
        return None
    data = pytesseract.image_to_data(
        ImageOps.expand(region, border=12, fill=255), lang=lang, config=f"--psm {psm}",
        output_type=pytesseract.Output.DICT, timeout=_remaining(deadline),
    )
    return _parse_crop_words([(s.strip(), float(c) / 100) for s, c in zip(data["text"], data["conf"]) if s.strip()])


def _overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _batch_agreements(image, first, sparse, lang, deadline) -> dict[str, Observation]:
    """Verify agreeing page reads against individually positioned original-pixel crops."""
    from PIL import Image
    import pytesseract

    anchors = {}
    for name, page in first.items():
        alternate = sparse.get(name, [])
        if len(page) != 1 or len(alternate) != 1:
            continue
        a, b = page[0], alternate[0]
        if a.value == b.value and _overlap(a.box, b.box) and max(a.confidence, b.confidence) >= 0.60:
            anchors[name] = min((b, a), key=lambda obs: obs.box[3] - obs.box[1])
    if len(anchors) < 6:
        return {}
    regions = {}
    for name, anchor in anchors.items():
        region = _crop_region(image, anchor.with_unit)
        if region is not None:
            regions[name] = region
    if len(regions) < 6:
        return {}

    border = 12
    sheet = Image.new("L", (max(r.width for r in regions.values()) + 2 * border,
                           sum(r.height + 2 * border for r in regions.values())), 255)
    boxes = {}
    top = border
    for name, region in regions.items():
        sheet.paste(region, (border, top))
        boxes[name] = (border, top, border + region.width, top + region.height)
        top += region.height + 2 * border
    data = pytesseract.image_to_data(sheet, lang=lang, config="--psm 6", output_type=pytesseract.Output.DICT,
                                    timeout=_remaining(deadline))
    words = {name: [] for name in boxes}
    invalid = set()
    for i, word in enumerate(data["text"]):
        if not word.strip():
            continue
        x, y = int(data["left"][i]), int(data["top"][i])
        right, bottom = x + int(data["width"][i]), y + int(data["height"][i])
        for name, box in boxes.items():
            if box[0] <= x < right <= box[2] and box[1] <= y < bottom <= box[3]:
                words[name].append((x, word.strip(), float(data["conf"][i]) / 100))
            elif _overlap(box, (x, y, right, bottom)):
                invalid.add(name)
    verified = {}
    for name, parts in words.items():
        if name not in invalid:
            reading = _parse_crop_words([(word, conf) for _, word, conf in sorted(parts)])
            if reading and reading[0] == anchors[name].value and reading[1] >= 0.60:
                verified[name] = anchors[name]
    return verified


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("drawing OCR time limit reached")
    return remaining


def _same_word_box(a: Box, b: Box) -> bool:
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection
    return union > 0 and intersection >= 0.8 * union


def _check_numeric_language(image, pending, result: LabelledOCR, deadline: float) -> None:
    """Resolve mixed-language digit ambiguity only at the same printed location."""
    import pytesseract

    tsv = pytesseract.image_to_data(image, lang="eng", config="--psm 11", timeout=_remaining(deadline))
    numeric_words = []
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row["level"] == "5":
            word = _parse_crop_words([(row["text"].strip(), float(row["conf"]) / 100)])
            if word is not None and word[1] >= 0.60:
                numeric_words.append((_box(row), word))
    for name, (anchor, unit_read) in pending.items():
        aligned = [reading for box, reading in numeric_words
                   if _same_word_box(box, anchor.box) or _same_word_box(box, anchor.with_unit)]
        if len(aligned) != 1 or aligned[0][0] != unit_read[0]:
            continue
        digits = _read_crop(image, anchor.box, "eng", deadline, 8)
        if digits is None or digits[0] != unit_read[0] or digits[1] < 0.60:
            continue
        result.measurements[name] = replace(anchor, value=digits[0], confidence=min(aligned[0][1], digits[1], unit_read[1]))
        result.unresolved.discard(name)
        result.warnings.append(f"{name} 的中英文混合识别有歧义，原图同位置的单语言整页、数字和带单位局部均读为 {digits[0]:g} mm。")


def _cross_check(result: LabelledOCR, first: dict[str, list[Observation]],
                 sparse: dict[str, list[Observation]], crop_read) -> dict[str, tuple[Observation, tuple[float, float]]]:
    pending = {}
    for name in dict.fromkeys((*first, *sparse)):
        if name in result.measurements:  # already verified against its position on the crop sheet
            continue
        page = first.get(name, [])
        alternate = sparse.get(name, [])
        observations = page + alternate
        values = {item.value for item in observations}
        # Two separate callouts for the same field are a drawing-level conflict.
        # Do not let either the first match or a re-read of only one callout win.
        result.unresolved.add(name)
        if any(len({o.value for o in group}) > 1 for group in (page, alternate)):
            continue
        # A layout pass can include part of the next line in a word box.
        # The tighter-height box avoids that neighbouring ink on the crop.
        anchor = min(alternate + page, key=lambda item: item.box[3] - item.box[1])
        if len(values) > 1 and any(not _overlap(anchor.box, item.box) for item in observations):
            continue
        local = crop_read(anchor.with_unit, 7)
        if (local is not None and local[1] >= 0.85 and local[0] not in values and
                len(page) == len(alternate) == 1 and _overlap(page[0].box, alternate[0].box)):
            pending[name] = anchor, local
        if local is None or local[1] < 0.60:
            local = crop_read(anchor.box, 8)
        elif page and alternate and len(values) == 1 and local[0] not in values and local[1] < 0.85:
            # The unit can distort the last digit. A strong read of the isolated
            # numeral may corroborate both page layouts in this case.
            isolated = crop_read(anchor.box, 8)
            if isolated is not None and isolated[1] >= 0.85:
                local = isolated
        if local is None or local[1] < 0.60 or local[0] not in values:
            continue
        chosen = next(item for item in observations if item.value == local[0])
        result.measurements[name] = chosen
        result.unresolved.remove(name)
        if len(values) > 1:
            result.warnings.append(
                f"{name} 整页识别出现不同读数（{' / '.join(f'{v:g}' for v in sorted(values))} mm），"
                f"已根据原图标注局部自动取值 {chosen.value:g} mm。"
            )
    return pending


def read_labelled_drawing(
    data: bytes,
    *,
    sparse: dict[str, list[Observation]] | None = None,
    lang: str | None = None,
    deadline: float | None = None,
) -> LabelledOCR:
    result = LabelledOCR()
    if os.getenv("JOYNIU_ENABLE_TESSERACT", "1").lower() in {"0", "false", "no"}:
        result.warnings.append("Tesseract OCR disabled by JOYNIU_ENABLE_TESSERACT")
        return result
    try:
        from PIL import Image
        import pytesseract

        if data.startswith(b"%PDF-"):
            from .pdf_preprocessor import PDFPreprocessConfig, preprocess_pdf
            data = preprocess_pdf(data, "drawing.pdf", config=PDFPreprocessConfig(render_page_strategy="first")).png_bytes
        lang = lang or os.getenv("JOYNIU_TESSERACT_LANG") or "eng"
        crop_lang = "eng" if "eng" in lang.split("+") else lang
        if deadline is None:
            # One shared deadline covers both full-page layouts and the digit crops.
            deadline = time.monotonic() + float(os.getenv("JOYNIU_OCR_TIMEOUT", "16"))
        with Image.open(io.BytesIO(data)) as image:
            result.raw_text, full_tsv = pytesseract.run_and_get_multiple_output(
                image, extensions=["txt", "tsv"], lang=lang, timeout=_remaining(deadline),
            )
            first = page_observations(full_tsv)
            result.unresolved.update(first)
            if sparse is None:
                sparse = page_observations(pytesseract.image_to_data(
                    image, lang=lang, config="--psm 11", timeout=_remaining(deadline),
                ))
            result.unresolved.update(sparse)
            try:
                result.measurements.update(_batch_agreements(image, first, sparse, crop_lang, deadline))
                result.unresolved.difference_update(result.measurements)
            except (OSError, RuntimeError, ValueError, KeyError):
                # An unavailable batch read can still be recovered with individual crops.
                pass
            pending = _cross_check(result, first, sparse, lambda box, psm: _read_crop(image, box, crop_lang, deadline, psm))
            if pending and crop_lang == "eng" and lang != "eng":
                _check_numeric_language(image, pending, result, deadline)
    except ModuleNotFoundError as exc:
        result.warnings.append(f"optional OCR dependency unavailable ({exc.name})")
    except Exception as exc:
        result.warnings.append(f"OCR attempt failed: {type(exc).__name__}: {exc}")
    if result.unresolved:
        result.warnings.append("以下标注的读数未能交叉验证：" + "、".join(sorted(result.unresolved)))
    return result
