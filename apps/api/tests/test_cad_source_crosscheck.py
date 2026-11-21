"""The double read must name disagreements, never silently pick a value."""

import json

import pytest

from app import cad_source_crosscheck as xcheck


def box(cx, cy, w=.012, h=.016):
    return [cx - w / 2, cy - h / 2, w, h]


def reading(*items):
    """items: (text, cx, cy) or (text, cx, cy, confidence)."""
    out = []
    for item in items:
        text, cx, cy = item[:3]
        confidence = item[3] if len(item) > 3 else "high"
        out.append({"imageId": "source-0-region-1", "text": text, "bbox": box(cx, cy),
                    "confidence": confidence, "location": f"{cx:.2f},{cy:.2f}"})
    return out


def test_identical_readings_agree_and_still_require_no_confirmation():
    first = reading(("R15", .1, .1), ("Ø13", .2, .2), ("40", .3, .3))
    report = xcheck.compare(first, json.loads(json.dumps(first)))
    assert report["status"] == "agreed"
    assert report["agreedValues"] == ["40", "R15", "Ø13"]
    assert report["conflicts"] == []
    assert report["requiresHumanConfirmation"] is False


def test_one_confusable_digit_is_reported_as_a_paired_conflict():
    """The real 10.jpg case: one pass read the plate thickness as 6, the other 9."""
    report = xcheck.compare(reading(("R15", .1, .1), ("6", .45, .42)),
                            reading(("R15", .1, .1), ("9", .45, .42)))
    assert report["status"] == "conflicts"
    assert report["requiresHumanConfirmation"] is True
    assert len(report["conflicts"]) == 1
    conflict = report["conflicts"][0]
    assert conflict["kind"] == "digit_confusion"
    assert (conflict["first"], conflict["second"]) == ("6", "9")
    # Both candidates survive; nothing is chosen for the customer.
    assert report["onlyInFirst"] == [] and report["onlyInSecond"] == []


def test_distant_values_are_reported_as_missing_not_as_one_callout():
    report = xcheck.compare(reading(("80", .10, .10)), reading(("60", .90, .90)))
    assert report["conflicts"] == []
    assert report["onlyInFirst"] == ["80"]
    assert report["onlyInSecond"] == ["60"]
    assert report["requiresHumanConfirmation"] is True


def test_non_digit_difference_at_one_place_is_a_plain_value_mismatch():
    report = xcheck.compare(reading(("R28", .5, .5)), reading(("R20", .5, .5)))
    conflict = report["conflicts"][0]
    assert conflict["kind"] == "digit_confusion"  # 2 and 8 differ in one digit
    report = xcheck.compare(reading(("Ø13", .5, .5)), reading(("Ø16", .5, .5)))
    assert report["conflicts"][0]["kind"] == "digit_confusion"
    report = xcheck.compare(reading(("1:10", .5, .5)), reading(("1:20", .5, .5)))
    assert report["conflicts"][0]["kind"] == "digit_confusion"
    report = xcheck.compare(reading(("R15", .5, .5)), reading(("Ø15", .5, .5)))
    assert report["conflicts"][0]["kind"] == "value_mismatch"


def test_duplicate_callouts_are_counted_not_collapsed():
    first = reading(("Ø13", .10, .10), ("Ø13", .60, .60))
    second = reading(("Ø13", .10, .10))
    report = xcheck.compare(first, second)
    assert report["onlyInSecond"] == []
    assert report["onlyInFirst"] == ["Ø13"]
    assert report["requiresHumanConfirmation"] is True


def test_fullwidth_and_spacing_variants_are_the_same_reading():
    report = xcheck.compare(reading(("Ø13", .2, .2), ("R 15", .4, .4)),
                            reading(("φ13", .2, .2), ("R15", .4, .4)))
    assert report["status"] == "agreed"
    assert report["requiresHumanConfirmation"] is False


def test_agreed_but_low_confidence_still_asks_for_confirmation():
    report = xcheck.compare(reading(("28", .3, .3, "low")), reading(("28", .3, .3, "uncertain")))
    assert report["status"] == "agreed"
    assert report["uncertainAgreed"] == ["28"]
    assert report["requiresHumanConfirmation"] is True


def test_questions_never_state_a_resolved_value():
    report = xcheck.compare(reading(("6", .5, .5)), reading(("9", .5, .5)))
    messages = xcheck.questions(report)
    assert messages
    joined = "".join(messages)
    assert "6" in joined and "9" in joined
    assert "请对照原图确认" in joined
    assert "不一致" in joined


def test_missing_bboxes_fall_back_to_value_comparison():
    first = [{"imageId": "a", "text": "40", "bbox": None, "confidence": "high"}]
    second = [{"imageId": "a", "text": "40", "bbox": None, "confidence": "high"}]
    report = xcheck.compare(first, second)
    assert report["status"] == "agreed"
    first[0]["text"] = "80"
    report = xcheck.compare(first, second)
    assert report["onlyInFirst"] == ["80"] and report["onlyInSecond"] == ["40"]


@pytest.mark.parametrize("value", [None, "", "   ", 17, {}, []])
def test_unusable_annotation_text_is_ignored(value):
    report = xcheck.compare([{"imageId": "a", "text": value, "bbox": None}], [])
    assert report["status"] == "agreed"
    assert report["onlyInFirst"] == []
