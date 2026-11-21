import subprocess

import pytest

from app.ocr import BoundingBox, OCRService, TesseractOCRProvider, parse_dimension_text
from app.platform import ValidationError


def test_live_ocr_uses_configured_languages_and_boxes_of_numeric_tokens(monkeypatch):
    monkeypatch.setenv("JOYNIU_TESSERACT_LANG", "eng+chi_sim")
    tsv = (
        "page_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "1\t1\t1\t1\t34\t159\t60\t29\t97\t宽度\n"
        "1\t1\t1\t1\t195\t159\t40\t29\t75.6\t50\n"
        "1\t1\t1\t1\t249\t167\t45\t20\t95\tmm\n"
        "2\t1\t1\t1\t52\t45\t61\t20\t81\tR50\n"
    )

    def run_tesseract(command, **kwargs):
        assert command[command.index("-l") + 1] == "eng+chi_sim"
        assert command[command.index("--psm") + 1] == "11"
        return subprocess.CompletedProcess(command, 0, tsv, "")

    monkeypatch.setattr(subprocess, "run", run_tesseract)
    provider = TesseractOCRProvider(executable="tesseract")
    service = OCRService(provider=provider, enable_live_ocr=True)
    result = service.analyze(b"untagged customer drawing")
    assert result.ocr_text == "宽度 50 mm\nR50"
    width, radius = result.dimensions
    assert (width.value, width.field, width.confidence) == (50, "unclassified", pytest.approx(0.756))
    assert width.bbox == BoundingBox(195, 159, 40, 29)
    assert (radius.value, radius.field, radius.confidence) == (50, "notch_radius", 0.81)
    assert radius.bbox == BoundingBox(52, 45, 61, 20, page=2)
    assert result.status == "needs_review" and result.candidate_parameters == {}
    with pytest.raises(ValidationError, match="reviewer_id is required"):
        service.confirm(result, reviewer_id="")
    assert TesseractOCRProvider(executable="tesseract", language="eng").language == "eng"


def test_unaligned_tokens_and_unrelated_labels_do_not_lend_dimensions_their_evidence():
    tokens = ({"text": "60", "confidence": 0.99, "bbox": {"x": 80}},)
    values = parse_dimension_text("upper 20 mm\nR\n60", tokens=tokens)
    assert [(item.value, item.kind, item.confidence, item.bbox) for item in values] == [
        (20, "linear", 0.45, None), (60, "linear", 0.45, None),
    ]


def test_failed_tesseract_diagnostics_are_never_parsed_as_dimensions(monkeypatch):
    def failed(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "Tesseract 5.4 failed on page 1")

    monkeypatch.setattr(subprocess, "run", failed)
    service = OCRService(provider=TesseractOCRProvider(executable="tesseract"), enable_live_ocr=True)
    result = service.analyze(b"unreadable drawing")
    assert result.dimensions == () and result.ocr_text == ""
    assert result.status == "needs_review" and result.warnings
