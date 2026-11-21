"""Platform OCR must distinguish a page transcription from a checked drawing measurement."""
import subprocess
import time
from pathlib import Path

import pytest

from app import ocr
from app.labelled_drawing_ocr import LabelledOCR, Observation


DRAWING = Path(__file__).with_name("fixtures") / "labelled-bracket-50.png"
HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext"


def sparse_output(monkeypatch, lines):
    rows = [HEADER]
    for line, words in enumerate(lines, 1):
        for index, word in enumerate(words):
            rows.append(f"5\t1\t1\t1\t{line}\t{index*80}\t{line*30}\t60\t25\t92\t{word}")
    tsv = "\n".join(rows)
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(command, 0, tsv, ""))
    return ocr.OCRService(provider=ocr.TesseractOCRProvider(executable="tesseract", language="eng"), enable_live_ocr=True)


def test_platform_replaces_sparse_label_and_keeps_unlabelled_evidence(monkeypatch):
    service = sparse_output(monkeypatch, [["Base", "Width", "22", "mm"], ["22", "mm"]])
    monkeypatch.setenv("JOYNIU_OCR_TIMEOUT", "3")
    before = time.monotonic()

    def verify(data, *, sparse, deadline, lang):
        assert data == DRAWING.read_bytes() and lang == "eng"
        assert before < deadline <= time.monotonic() + 3
        reading = sparse["base_width"][0]
        assert reading.value == 22
        return LabelledOCR(measurements={"base_width": Observation(52, reading.box, reading.with_unit, 0.9)})

    monkeypatch.setattr(ocr, "read_labelled_drawing", verify)
    result = service.analyze(DRAWING.read_bytes())
    checked = next(dim for dim in result.dimensions if dim.field == "base_width")
    raw = next(dim for dim in result.dimensions if dim.field == "unclassified")
    assert len(result.dimensions) == 2
    assert (checked.value, checked.source_text, checked.bbox.y) == (52, "22 mm", 30)
    assert (raw.value, raw.source_text, raw.bbox.y) == (22, "22 mm", 60)
    assert not checked.verified and not raw.verified
    assert result.ocr_text == "Base Width 22 mm\n22 mm"
    assert result.status == "needs_review" and result.candidate_parameters == {}
    assert result.model_recipe["parameters"] == {} and {"part_type", "feature_topology"} <= set(result.unresolved)
    with pytest.raises(ocr.ValidationError, match="parameterOverrides"):
        service.confirm(result, reviewer_id="designer")


@pytest.mark.parametrize("unresolved", [set(), {"base_width"}], ids=["unavailable-verifier", "conflicting-same-field"])
def test_unresolved_or_unavailable_verifier_keeps_the_raw_values_out_of_checked_fields(monkeypatch, unresolved):
    service = sparse_output(monkeypatch, [["Base", "Width", "62"], ["Base", "Width", "84"], ["R15"]])
    monkeypatch.setattr(ocr, "read_labelled_drawing", lambda *args, **kwargs: LabelledOCR(unresolved=unresolved))
    result = service.analyze(DRAWING.read_bytes())
    assert [(row.field, row.value) for row in result.dimensions] == [("notch_radius", 15)]
    assert "62" in result.ocr_text and "84" in result.ocr_text
    assert "base_width" in result.unresolved and result.model_recipe["parameters"] == {}


def test_unlabelled_only_sheet_keeps_its_single_ocr_pass(monkeypatch):
    service = sparse_output(monkeypatch, [["R15"], ["22", "mm"]])
    monkeypatch.setattr(ocr, "read_labelled_drawing", lambda *args, **kwargs: pytest.fail("unexpected additional OCR pass"))
    result = service.analyze(DRAWING.read_bytes())
    assert [(row.field, row.value) for row in result.dimensions] == [("notch_radius", 15), ("unclassified", 22)]
