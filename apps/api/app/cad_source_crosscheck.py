"""Independent double reading of one drawing, compared item by item.

A single vision pass is a candidate, never a verified dimension. Re-reading the
same pixels with the same protocol gives a cheap, targeted check: whatever both
passes report identically is at least *stable*, and every disagreement is named
precisely enough for a human to confirm one number against the drawing.

This module never decides a value. It pairs two candidates for one physical
callout and reports them side by side. Agreement is not proof of correctness
either: a shared misreading stays shared, so the manufacturing check is still a
person's job.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

CROSSCHECK_VERSION = "cad-source-crosscheck-v2"
CROSSCHECK_POLICY = ("两次独立转录一致的数值只是稳定，不是验证通过；冲突项须由人对照原图确认，不得自动取值。")
# What the check found, in product terms. "agreed" means every value came back
# the same twice; "conflicts" means a person has to look at specific numbers;
# "unavailable" means the second read did not happen and the guard is missing.
STATUS_AGREED = "agreed"
STATUS_CONFLICTS = "conflicts"
STATUS_UNAVAILABLE = "unavailable"
# Digit pairs a vision model confuses on small or low-contrast scans. Used only
# to describe a conflict more usefully, never to pick a winner. Every pair here
# was either observed while validating this reader (6/9 on a plate thickness,
# 6/8 on 46→48, 0/2 on Ø30→Ø32, 3/6 on R6→R8) or is the standard closed-form
# confusion set for these fonts.
CONFUSABLE = (("0", "8"), ("0", "2"), ("0", "9"), ("1", "7"), ("1", "4"),
              ("1", "2"), ("2", "3"), ("3", "5"), ("3", "6"), ("3", "8"),
              ("5", "6"), ("6", "8"), ("6", "9"), ("7", "1"))
# Two bboxes whose centers are this close (normalized to the full image) are
# treated as the same callout read twice, not two different dimensions.
SAME_CALLOUT_DISTANCE = 0.06
_FULLWIDTH = str.maketrans({"Φ": "Ø", "φ": "Ø", "∅": "Ø", "（": "(", "）": ")",
                            "：": ":", "－": "-", "—": "-", "−": "-", "．": "."})


def normalize(text: Any) -> str:
    """Canonical form for comparison only; the raw text is always kept."""
    if not isinstance(text, str):
        return ""
    value = text.translate(_FULLWIDTH).upper()
    value = re.sub(r"[\s ]+", "", value)
    return value


def _numeric_core(value: str) -> str:
    return re.sub(r"^[ØR]|MM$|°$", "", value)


def _is_digit_confusion(first: str, second: str) -> bool:
    a, b = _numeric_core(first), _numeric_core(second)
    if not a or not b or len(a) != len(b):
        return False
    differing = [(x, y) for x, y in zip(a, b) if x != y]
    if not differing or len(differing) > 2:
        return False
    if not all(ch.isdigit() for pair in differing for ch in pair):
        return False
    return all((x, y) in CONFUSABLE or (y, x) in CONFUSABLE for x, y in differing)


def _center(annotation: Mapping[str, Any]) -> tuple[float, float] | None:
    box = annotation.get("bbox")
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        left, top, width, height = (float(item) for item in box)
    except (TypeError, ValueError):
        return None
    return left + width / 2, top + height / 2


def _distance(first: Mapping[str, Any], second: Mapping[str, Any]) -> float | None:
    a, b = _center(first), _center(second)
    if a is None or b is None:
        return None
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def _location(annotation: Mapping[str, Any]) -> str:
    for key in ("location", "endpointsOrDatum"):
        value = annotation.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:300]
    return ""


def _confidence(annotation: Mapping[str, Any]) -> str:
    value = annotation.get("confidence")
    return value if isinstance(value, str) and value.strip() else "unknown"


def _index(annotations: Iterable[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """Group usable candidates by normalized value, preserving reading order."""
    indexed: dict[str, list[Mapping[str, Any]]] = {}
    for annotation in annotations:
        if not isinstance(annotation, Mapping):
            continue
        value = normalize(annotation.get("text"))
        if value:
            indexed.setdefault(value, []).append(annotation)
    return indexed


def _pair(first: list[Mapping[str, Any]], second: list[Mapping[str, Any]]) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """Greedy nearest-bbox pairing so two reads of one callout meet."""
    remaining = list(second)
    pairs = []
    for item in first:
        best = None
        for candidate in remaining:
            distance = _distance(item, candidate)
            if distance is None:
                continue
            if best is None or distance < best[0]:
                best = (distance, candidate)
        if best is not None and best[0] <= SAME_CALLOUT_DISTANCE:
            pairs.append((item, best[1]))
            remaining.remove(best[1])
    return pairs


def compare(first: Iterable[Mapping[str, Any]], second: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Compare two independent readings of the same source images."""
    left, right = _index(first), _index(second)
    agreed = sorted(value for value in left.keys() & right.keys())
    surplus_left = {value: list(items) for value, items in left.items() if value not in right}
    surplus_right = {value: list(items) for value, items in right.items() if value not in left}
    # A value seen twice in one pass but once in the other is still a conflict
    # about how many such callouts exist; report the extra ones.
    for value in agreed:
        extra = len(left[value]) - len(right[value])
        if extra > 0:
            surplus_left.setdefault(value, []).extend(left[value][len(right[value]):])
        elif extra < 0:
            surplus_right.setdefault(value, []).extend(right[value][len(left[value]):])

    conflicts: list[dict[str, Any]] = []
    unpaired_left = [item for items in surplus_left.values() for item in items]
    unpaired_right = [item for items in surplus_right.values() for item in items]
    for item, candidate in _pair(unpaired_left, unpaired_right):
        first_value, second_value = normalize(item.get("text")), normalize(candidate.get("text"))
        conflicts.append({
            "kind": "digit_confusion" if _is_digit_confusion(first_value, second_value) else "value_mismatch",
            "imageId": item.get("imageId") or candidate.get("imageId"),
            "bbox": item.get("bbox") or candidate.get("bbox"),
            "first": item.get("text"),
            "second": candidate.get("text"),
            # Which reading each candidate came from. A confirmed value can
            # then be attached to the exact callouts it settles instead of
            # being matched to a parameter by its number.
            "firstId": item.get("id"),
            "secondId": candidate.get("id"),
            "confidence": {"first": _confidence(item), "second": _confidence(candidate)},
            "location": _location(item) or _location(candidate),
            "distance": round(_distance(item, candidate) or 0.0, 4),
        })
        unpaired_left.remove(item)
        unpaired_right.remove(candidate)

    uncertain = sorted(
        value for value in agreed
        if all(_confidence(item) in {"low", "uncertain"} for item in (*left[value], *right[value]))
    )
    only_first = sorted({normalize(item.get("text")) for item in unpaired_left} - {""})
    only_second = sorted({normalize(item.get("text")) for item in unpaired_right} - {""})
    report = {
        "version": CROSSCHECK_VERSION,
        "status": STATUS_CONFLICTS if (conflicts or only_first or only_second) else STATUS_AGREED,
        "agreedValues": agreed,
        "conflicts": conflicts,
        "onlyInFirst": only_first,
        "onlyInSecond": only_second,
        "uncertainAgreed": uncertain,
        "requiresHumanConfirmation": bool(conflicts or only_first or only_second or uncertain),
        "policy": CROSSCHECK_POLICY,
    }
    report["confirmations"] = confirmations(report)
    return report


def confirmations(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One reviewer-facing row per disagreement, for the confirmation step.

    Each row names the two candidates and where on the drawing to look, and
    carries an explicit empty ``confirmedValue``. Nothing here chooses a value;
    the field exists so a person can record the one they read off the source.
    """
    if not isinstance(report, Mapping) or report.get("status") == STATUS_UNAVAILABLE:
        return []
    rows: list[dict[str, Any]] = []
    for index, conflict in enumerate(report.get("conflicts") or []):
        rows.append({
            "id": f"crosscheck-conflict-{index + 1}",
            "kind": conflict.get("kind") or "value_mismatch",
            "question": f"该处尺寸两次独立读数不一致：{conflict.get('first')} 或 {conflict.get('second')}",
            "first": conflict.get("first"),
            "second": conflict.get("second"),
            "annotationIds": [value for value in (conflict.get("firstId"), conflict.get("secondId")) if isinstance(value, str) and value],
            "imageId": conflict.get("imageId"),
            "bbox": conflict.get("bbox"),
            "location": conflict.get("location") or "",
            "confidence": conflict.get("confidence") or {},
            "confirmedValue": None,
        })
    for kind, field, label in (("only_second", "onlyInFirst", "第二次独立读数缺少"),
                               ("only_first", "onlyInSecond", "第一次独立读数缺少")):
        for value in report.get(field) or []:
            rows.append({
                "id": f"crosscheck-{kind}-{len(rows) + 1}",
                "kind": kind,
                "question": f"{label}「{value}」，请确认图上是否确有该尺寸",
                "first": value if field == "onlyInFirst" else None,
                "second": value if field == "onlyInSecond" else None,
                "imageId": None, "bbox": None, "location": "",
                "confidence": {}, "confirmedValue": None,
            })
    for value in report.get("uncertainAgreed") or []:
        rows.append({
            "id": f"crosscheck-uncertain-{len(rows) + 1}",
            "kind": "uncertain_agreed",
            "question": f"「{value}」两次读数一致但均为低置信度，请对照原图复核",
            "first": value, "second": value,
            "imageId": None, "bbox": None, "location": "",
            "confidence": {}, "confirmedValue": None,
        })
    return rows


def questions(report: Mapping[str, Any], *, limit: int = 12) -> list[str]:
    """Turn conflicts into concrete confirmations for the customer."""
    if not isinstance(report, Mapping):
        return []
    values: list[str] = []
    for conflict in (report.get("conflicts") or [])[:limit]:
        where = conflict.get("location") or "原图对应位置"
        values.append(f"该处尺寸两次独立读数不一致：{conflict.get('first')} 或 {conflict.get('second')}"
                      f"（{where}）。请对照原图确认实际数值；系统不会自行选择其一。")
    for value in (report.get("onlyInFirst") or [])[:limit]:
        values.append(f"第二次独立读数缺少「{value}」，请确认图上是否确有该尺寸。")
    for value in (report.get("onlyInSecond") or [])[:limit]:
        values.append(f"第一次独立读数缺少「{value}」，请确认图上是否确有该尺寸。")
    for value in (report.get("uncertainAgreed") or [])[:limit]:
        values.append(f"「{value}」两次读数一致但均为低置信度，请对照原图复核。")
    seen = set()
    return [item for item in values if not (item in seen or seen.add(item))]


__all__ = ["CROSSCHECK_POLICY", "CROSSCHECK_VERSION", "STATUS_AGREED", "STATUS_CONFLICTS",
           "STATUS_UNAVAILABLE", "compare", "confirmations", "normalize", "questions"]
