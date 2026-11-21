"""Regressions for automatically reading printed dimensions on uploaded drawings."""
from contextlib import nullcontext
from pathlib import Path
import shutil
import sys
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import labelled_drawing_ocr
from app.main import app


ORIGINAL = Path(__file__).with_name("fixtures") / "labelled-bracket-50.png"


def _page_tsv(text):
    rows = ["level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext"]
    for row, line in enumerate(text.splitlines()):
        for column, word in enumerate(line.split()):
            rows.append(f"5\t1\t1\t1\t{row+1}\t{column*80}\t{row*40}\t70\t24\t92\t{word}")
    return "\n".join(rows)


def stub_page_readings(monkeypatch, full_text, sparse_text, crop_rows):
    """Stub the OCR engine, leaving the actual label/box/verification path running."""
    monkeypatch.setenv("JOYNIU_ENABLE_TESSERACT", "1")
    monkeypatch.setenv("JOYNIU_OCR_TIMEOUT", "8")
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        # The deterministic OCR tests also run in a minimal API installation.
        image = SimpleNamespace(open=lambda _: nullcontext(None))
        monkeypatch.setitem(sys.modules, "PIL", SimpleNamespace(Image=image))
    engine = SimpleNamespace(
        run_and_get_multiple_output=lambda *args, **kwargs: (full_text, _page_tsv(full_text)),
        image_to_data=lambda *args, **kwargs: _page_tsv(sparse_text),
    )
    monkeypatch.setitem(sys.modules, "pytesseract", engine)

    def read_crop(image, box, lang, deadline, psm):
        reading = crop_rows[box[1] // 40]
        if isinstance(reading, Exception):
            raise reading
        return reading

    monkeypatch.setattr(labelled_drawing_ocr, "_read_crop", read_crop)


def _upload():
    response = TestClient(app).post(
        "/api/drawings/recognize", files={"file": (ORIGINAL.name, ORIGINAL.read_bytes(), "image/png")}
    )
    assert response.status_code == 200, response.text
    drawing = response.json()
    assert drawing["status"] == "needs_review"
    fields = {item["field"]: item["value"] for item in drawing["dimensions"] if item["sourceText"] == "ocr-labelled"}
    assert fields == {item["field"]: item["value"] for item in drawing["evidence"] if item["source"] == "ocr-labelled"}
    return drawing, fields


def test_original_chinese_raster_reads_50_from_source_pixels(monkeypatch):
    pytest.importorskip("PIL.Image")
    pytesseract = pytest.importorskip("pytesseract", minversion="0.3.13")
    if not shutil.which("tesseract") or not {"eng", "chi_sim"}.issubset(pytesseract.get_languages()):
        pytest.skip("Chinese and English Tesseract language packs are required")
    monkeypatch.setenv("JOYNIU_ENABLE_TESSERACT", "1")
    monkeypatch.setenv("JOYNIU_TESSERACT_LANG", "eng+chi_sim")
    monkeypatch.setenv("JOYNIU_OCR_TIMEOUT", "45")
    drawing, fields = _upload()
    assert fields == {"base_length": 100, "base_width": 50, "base_thickness": 10, "notch_radius": 15}
    width = next(item for item in drawing["evidence"] if item["field"] == "base_width")
    box = width["bbox"]
    # The original sheet prints its width near (215, 173). Different
    # traineddata revisions may include the unit in the OCR word box.
    assert box["x"] <= 215 < box["x"] + box["width"]
    assert box["y"] <= 173 < box["y"] + box["height"]
    assert "base_width" not in drawing["unresolved"]


@pytest.mark.parametrize("crop,expected_width", [
    ((50, 0.95), 50), ((20, 0.95), 20), ((30, 0.95), None),
    ((50, 0.25), None), (None, None),
])
def test_conflicting_page_reads_require_pixel_support_and_preserve_other_fields(monkeypatch, crop, expected_width):
    full = "Base Length: 118 mm\nBase Width: 20 mm"
    sparse = "Base Length: 118 mm\nBase Width: 50 mm"
    stub_page_readings(monkeypatch, full, sparse, [(118, 0.97), crop])
    drawing, fields = _upload()
    assert drawing["ocrText"] == full
    assert fields.get("base_width") == expected_width
    assert fields["base_length"] == 118
    assert ("base_width" in drawing["unresolved"]) == (expected_width is None)
    if expected_width is None:
        assert "baseWidth" not in drawing["candidateParameters"]


def test_two_distinct_width_callouts_do_not_choose_the_first(monkeypatch):
    text = "Base Width: 20 mm\nBase Width: 50 mm\nBase Length: 118 mm"
    stub_page_readings(monkeypatch, text, text, [(20, 0.99), (50, 0.99), (118, 0.99)])
    drawing, fields = _upload()
    assert fields == {"base_length": 118}
    assert "base_width" in drawing["unresolved"]
    # The compatibility response includes a bracket scaffold with width 50.
    # Even supplying every other field must leave this specific width missing.
    monkeypatch.setenv("JOYNIU_ENV", "local")
    overrides = {key: value for key, value in drawing["parameters"].items() if key not in {"baseLength", "baseWidth"}}
    response = TestClient(app).post(f"/api/drawings/{drawing['id']}/accept", json={"parameterOverrides": overrides})
    assert response.status_code == 422
    assert response.json()["detail"]["missingFields"] == ["baseWidth"]


def test_crop_timeout_keeps_completed_fields_and_marks_all_remaining_readings_unresolved(monkeypatch):
    text = "Base Length: 118 mm\nBase Width: 52 mm\nUpper Length: 64 mm"
    stub_page_readings(monkeypatch, text, text, [(118, 0.98), TimeoutError("local crop deadline"), (64, 0.98)])
    drawing, fields = _upload()
    assert fields == {"base_length": 118}
    assert {"base_width", "upper_length"}.issubset(drawing["unresolved"])
    assert "base_length" not in drawing["unresolved"]


def test_unlabelled_numbers_do_not_become_confirmable_dimensions(monkeypatch):
    text = "118 mm\n52 mm\n64 mm"
    stub_page_readings(monkeypatch, text, text, [])
    drawing, fields = _upload()
    assert not fields and not drawing["candidateParameters"]
    assert all(item["sourceText"] == "canonical-bracket-fallback" for item in drawing["dimensions"])


def test_batch_assigns_words_by_crop_coordinates_when_words_are_missing_or_reordered(monkeypatch):
    image = pytest.importorskip("PIL.Image").new("L", (120, 320), 255)
    source = {}
    # Row 1 and row 2 both say 20 in the page transcript. The first crop is
    # blank, so a matching 20 in the second crop cannot verify both fields.
    values = [10, 20, 20, 40, 50, 60, 70, 80]
    for i, value in enumerate(values):
        box = (30, 3 + 40 * i, 65, 33 + 40 * i)
        source[str(i)] = [labelled_drawing_ocr.Observation(value, box, box, 0.95)]
        if i != 1:
            image.putpixel((45, 18 + 40 * i), i + 1)

    def batch_ocr(sheet, *, lang, config, output_type, timeout):
        assert lang == "eng" and config == "--psm 6" and 0 < timeout <= 8
        # Locate the copied source marks without assuming sheet spacing or
        # original ordering. Reverse the output words and omit the blank crop.
        positions = {
            sheet.getpixel((x, y)) - 1: (x, y)
            for y in range(sheet.height) for x in range(sheet.width)
            if sheet.getpixel((x, y)) != 255
        }
        words = []
        for i, (x, y) in reversed(positions.items()):
            words.append((str(999 if i == 3 else values[i]), 25 if i == 4 else 95, x, y, 1, 1))
        # Spurious ink bridging rows 5/6 invalidates both, even if each has a correct token.
        x, top = positions[5]
        words.append(("?", 88, x, top, 1, positions[6][1] - top + 1))
        return dict(zip(("text", "conf", "left", "top", "width", "height"), zip(*words)))

    engine = SimpleNamespace(image_to_data=batch_ocr, Output=SimpleNamespace(DICT="dict"))
    monkeypatch.setitem(sys.modules, "pytesseract", engine)
    readings = labelled_drawing_ocr._batch_agreements(image, source, source, "eng", time.monotonic() + 8)
    assert {name: obs.value for name, obs in readings.items()} == {"0": 10, "2": 20, "7": 80}


def test_failed_batch_still_verifies_each_field_with_individual_crops(monkeypatch):
    labels = ["Base Length", "Base Width", "Upper Length", "Upper Width", "Upper Height", "Total Height"]
    values = [118, 52, 70, 50, 30, 40]
    text = "\n".join(f"{name}: {value} mm" for name, value in zip(labels, values))
    stub_page_readings(monkeypatch, text, text, [(v, 0.98) for v in values])

    def unavailable(*args):
        raise RuntimeError("batch OCR unavailable")

    monkeypatch.setattr(labelled_drawing_ocr, "_batch_agreements", unavailable)
    _, fields = _upload()
    assert fields == {name.lower().replace(" ", "_"): v for name, v in zip(labels, values)}


@pytest.mark.parametrize(("unit_confidence", "expected_length"), [(0.71, 116), (0.95, None)])
def test_both_pages_need_strong_numeral_support_after_a_weak_unit_read(monkeypatch, unit_confidence, expected_length):
    text = "Base Length: 116 mm"
    stub_page_readings(monkeypatch, text, text, [])
    monkeypatch.setattr(labelled_drawing_ocr, "_read_crop",
                        lambda image, box, lang, deadline, psm: (114, unit_confidence) if psm == 7 else (116, 0.96))
    _, fields = _upload()
    assert fields.get("base_length") == expected_length


@pytest.mark.parametrize(("word_x", "digit_read", "expected"), [(101, 37, 37), (150, 37, None), (101, 31, None)])
def test_numeric_language_recheck_requires_same_position_and_separate_digit_crop(monkeypatch, word_x, digit_read, expected):
    tsv = "level\tleft\ttop\twidth\theight\tconf\ttext\n" + f"5\t{word_x}\t20\t39\t20\t94\t37"
    monkeypatch.setitem(sys.modules, "pytesseract", SimpleNamespace(image_to_data=lambda *args, **kwargs: tsv))
    monkeypatch.setattr(labelled_drawing_ocr, "_read_crop", lambda *args: (digit_read, 0.92))
    anchor = labelled_drawing_ocr.Observation(27, (100, 20, 140, 40), (100, 20, 190, 40), 0.86)
    result = labelled_drawing_ocr.LabelledOCR(unresolved={"base_width"})
    import time
    labelled_drawing_ocr._check_numeric_language(None, {"base_width": (anchor, (37, 0.95))}, result, time.monotonic() + 2)
    actual = result.measurements.get("base_width")
    assert (actual.value if actual else None) == expected
    assert ("base_width" in result.unresolved) == (expected is None)
