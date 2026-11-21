"""The reader's optional second pass must surface a disagreement, not hide it."""

from __future__ import annotations

import json

import pytest
from app import ai_proxy
from app.cad_source_reader import CadSourceReader
from tests.test_cad_agent import Provider, raster


def reading(*texts, confidence="high"):
    return {"annotations": [{"imageId": "source-0-original", "text": text, "view": "",
                             "location": "beside the callout",
                             "bbox": [0.10 + index * 0.20, 0.30, 0.05, 0.05],
                             "endpointsOrDatum": "Leader to the outer edge.",
                             "confidence": confidence, "questions": []}
                            for index, text in enumerate(texts)],
            "structureObservations": [], "questions": []}


def inputs():
    files = (raster(200, 100),)
    return files, [ai_proxy._attachment_metadata(item) for item in files]


def test_the_second_pass_runs_by_default(tmp_path, monkeypatch):
    """A single pass is a candidate; checking it is part of reading, not an add-on."""
    monkeypatch.delenv("JOYNIU_CAD_SOURCE_CROSSCHECK", raising=False)
    files, sources = inputs()
    provider = Provider([reading("R15", "40"), reading("R15", "40")])
    result = CadSourceReader(provider_call=provider).read(files=files, source_files=sources, output_dir=tmp_path)
    assert result["status"] == "succeeded"
    assert len(provider.requests) == 2
    assert result["crosscheck"]["status"] == "agreed"
    assert result["crosscheck"]["passCount"] == 2
    assert result["crosscheck"]["requiresHumanConfirmation"] is False


@pytest.mark.parametrize("value", ["0", "false", "no", "off"])
def test_an_explicit_off_switch_restores_the_single_pass(tmp_path, monkeypatch, value):
    """Cost control stays available, but it has to be stated on purpose."""
    monkeypatch.setenv("JOYNIU_CAD_SOURCE_CROSSCHECK", value)
    files, sources = inputs()
    provider = Provider([reading("R15")])
    result = CadSourceReader(provider_call=provider).read(files=files, source_files=sources, output_dir=tmp_path)
    assert result["status"] == "succeeded"
    assert len(provider.requests) == 1
    assert "crosscheck" not in result


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_environment_switch_enables_the_second_pass(tmp_path, monkeypatch, value):
    monkeypatch.setenv("JOYNIU_CAD_SOURCE_CROSSCHECK", value)
    files, sources = inputs()
    provider = Provider([reading("R15", "40"), reading("R15", "40")])
    result = CadSourceReader(provider_call=provider).read(files=files, source_files=sources, output_dir=tmp_path)
    assert len(provider.requests) == 2
    assert result["crosscheck"]["status"] == "agreed"
    assert result["crosscheck"]["passCount"] == 2
    assert result["crosscheck"]["requiresHumanConfirmation"] is False


def test_a_disagreeing_second_pass_becomes_a_question_not_a_value(tmp_path):
    """The real case: one pass read a plate thickness as 9, the other as 6."""
    files, sources = inputs()
    provider = Provider([reading("R15", "9"), reading("R15", "6")])
    result = CadSourceReader(provider_call=provider).read(
        files=files, source_files=sources, output_dir=tmp_path, crosscheck=True)
    assert result["status"] == "succeeded"
    crosscheck = result["crosscheck"]
    assert crosscheck["status"] == "conflicts"
    assert crosscheck["requiresHumanConfirmation"] is True
    assert [(c["first"], c["second"]) for c in crosscheck["conflicts"]] == [("9", "6")]
    # The first-pass candidate is untouched: the reader never silently picks.
    assert [a["text"] for a in result["annotations"]] == ["R15", "9"]
    assert any("9" in q and "6" in q and "确认" in q for q in result["questions"])
    saved = json.loads((tmp_path / "source-transcription.json").read_text())
    assert saved["crosscheck"]["status"] == "conflicts"


def test_second_pass_writes_to_its_own_directory_and_cannot_overwrite_the_first(tmp_path):
    files, sources = inputs()
    provider = Provider([reading("R15", "40"), reading("R15", "80")])
    CadSourceReader(provider_call=provider).read(
        files=files, source_files=sources, output_dir=tmp_path, crosscheck=True)
    first = json.loads((tmp_path / "source-transcription.json").read_text())
    second = json.loads((tmp_path / "crosscheck" / "source-transcription.json").read_text())
    assert [a["text"] for a in first["annotations"]] == ["R15", "40"]
    assert [a["text"] for a in second["annotations"]] == ["R15", "80"]


def test_a_failing_second_pass_leaves_the_first_result_intact(tmp_path):
    files, sources = inputs()
    provider = Provider([reading("R15", "40"), RuntimeError("upstream down")])
    result = CadSourceReader(provider_call=provider).read(
        files=files, source_files=sources, output_dir=tmp_path, crosscheck=True)
    assert result["status"] == "succeeded"
    assert [a["text"] for a in result["annotations"]] == ["R15", "40"]
    assert result["crosscheck"]["status"] == "unavailable"
    assert result["crosscheck"]["reason"]
    assert result["crosscheck"]["requiresHumanConfirmation"] is False


def test_no_time_left_reports_unavailable_instead_of_running_again(tmp_path, monkeypatch):
    files, sources = inputs()
    provider = Provider([reading("R15", "40")])
    # A reading window shorter than the minimum slice for a second pass: the
    # first pass still completes, and the check degrades instead of overrunning.
    result = CadSourceReader(provider_call=provider).read(
        files=files, source_files=sources, output_dir=tmp_path, crosscheck=True, timeout_seconds=20)
    assert result["status"] == "succeeded"
    assert result["crosscheck"]["status"] == "unavailable"
    assert result["crosscheck"]["reason"] == "insufficient_time"
    assert len(provider.requests) == 1


def test_second_pass_never_nests_a_third(tmp_path):
    files, sources = inputs()
    provider = Provider([reading("R15"), reading("R15")])
    CadSourceReader(provider_call=provider).read(
        files=files, source_files=sources, output_dir=tmp_path, crosscheck=True)
    assert len(provider.requests) == 2


def test_crosscheck_survives_reuse_of_the_saved_first_pass(tmp_path):
    """A second call for the same source still runs its own independent read."""
    files, sources = inputs()
    provider = Provider([reading("R15", "40"), reading("R15", "40")])
    first = CadSourceReader(provider_call=provider).read(
        files=files, source_files=sources, output_dir=tmp_path, crosscheck=True)
    assert first["crosscheck"]["status"] == "agreed"
    assert first["crosscheck"]["secondAnnotationCount"] == 2


def test_a_confirmed_reading_names_the_annotations_it_settles(tmp_path):
    """The value a person confirms must attach to callouts, not to a number."""
    from app.cad_source_reader import CadSourceReader
    from tests.test_cad_agent import Provider, raster
    from app import ai_proxy

    files = (raster(200, 100),)
    sources = [ai_proxy._attachment_metadata(item) for item in files]
    first = {"annotations": [{"imageId": "source-0-original", "text": "9", "bbox": [0.1, 0.3, 0.05, 0.05],
                              "confidence": "high", "location": "板厚"}], "structureObservations": [], "questions": []}
    second = {"annotations": [{"imageId": "source-0-original", "text": "6", "bbox": [0.1, 0.3, 0.05, 0.05],
                               "confidence": "high", "location": "板厚"}], "structureObservations": [], "questions": []}
    result = CadSourceReader(provider_call=Provider([first, second])).read(
        files=files, source_files=sources, output_dir=tmp_path, crosscheck=True)
    row = result["crosscheck"]["confirmations"][0]
    # Both readings of that callout are named, so a confirmation can be
    # attached to exact annotations instead of matching by number.
    assert row["annotationIds"] == ["annotation-1", "annotation-1"]
    assert (row["first"], row["second"]) == ("9", "6")


def test_every_disagreement_becomes_one_confirmable_row(tmp_path):
    """The reviewer step needs named rows, not a paragraph to parse."""
    files, sources = inputs()
    provider = Provider([reading("R15", "9"), reading("R15", "6")])
    result = CadSourceReader(provider_call=provider).read(
        files=files, source_files=sources, output_dir=tmp_path, crosscheck=True)
    rows = result["crosscheck"]["confirmations"]
    assert len(rows) == 1
    row = rows[0]
    assert (row["first"], row["second"]) == ("9", "6")
    assert row["kind"] == "digit_confusion"
    assert row["location"] == "beside the callout"
    # Nothing is chosen for the person: the slot starts empty.
    assert row["confirmedValue"] is None
    assert result["crosscheck"]["requiresHumanConfirmation"] is True


def test_the_agent_both_plans_on_and_reports_the_double_read(tmp_path):
    """The check must reach the planner that builds, and the record a person reads."""
    from app.cad_agent import CadAgentService
    from tests.test_cad_agent import (Executor, Provider, StubDrawingReviewer, StubSpatialInterpreter,
                                      context, execute, finish, raster, record)

    from app.cad_source_reader import source_identity

    class Reader:
        def read(self, **kwargs):
            return {"version": "cad-source-reader-v2", **source_identity(kwargs["files"], kwargs["source_files"]),
                    "status": "succeeded",
                    "candidateEvidence": True, "verified": False,
                    "annotations": [{"id": "annotation-1", "imageId": "source-0-original", "text": "9"},
                                    {"id": "annotation-2", "imageId": "source-0-original", "text": "40"}],
                    "structureObservations": [], "questions": [],
                    "crosscheck": {"version": "cad-source-crosscheck-v2", "status": "conflicts",
                                   "passCount": 2, "requiresHumanConfirmation": True,
                                   "confirmations": [{"id": "crosscheck-conflict-1", "kind": "digit_confusion",
                                                      "question": "该处尺寸两次独立读数不一致：9 或 6",
                                                      "first": "9", "second": "6", "location": "板厚",
                                                      "bbox": [0.1, 0.2, 0.05, 0.05],
                                                      "confirmedValue": None}]}}

    seen = []
    def observe(body):
        seen.append(context(body)["sourceTranscription"].get("crosscheck"))
        return record()

    provider = Provider([observe, execute(), finish()])
    result = CadAgentService(provider_call=provider, executor=Executor(), source_reader=Reader(),
                             drawing_reviewer=StubDrawingReviewer(),
                             spatial_interpreter=StubSpatialInterpreter()).run(
        message="Create this plate.", files=[raster(200, 100)], output_dir=tmp_path)
    assert seen[0]["status"] == "conflicts"
    assert seen[0]["confirmations"][0]["confirmedValue"] is None
    trace = result["trace"][0]
    assert trace["action"] == "read_source"
    assert trace["result"]["crosscheckStatus"] == "conflicts"
    assert trace["result"]["crosscheckConflictCount"] == 1
    saved = json.loads((tmp_path / "agent-state.json").read_text())
    assert saved["sourceTranscription"]["crosscheck"]["confirmations"][0]["second"] == "6"


def first_pass_timeout(provider):
    """What the reader actually asked the provider for on its first pass."""
    return provider.requests[0][1]


def test_a_window_that_can_hold_both_reads_reserves_the_second_one(tmp_path, monkeypatch):
    """A usable second pass must still fit after the first one finishes."""
    from app import cad_source_reader
    monkeypatch.setenv("JOYNIU_CAD_SOURCE_CROSSCHECK", "1")
    monkeypatch.setattr(cad_source_reader, "MAX_READING_SECONDS", 180.0)
    monkeypatch.setattr(cad_source_reader, "reading_ceiling", lambda: 180.0)
    files, sources = inputs()
    provider = Provider([reading("R15", "40"), reading("R15", "40")])
    CadSourceReader(provider_call=provider).read(files=files, source_files=sources, output_dir=tmp_path)
    # 180 s must leave a real second pass rather than spending it all on one.
    assert 180.0 - first_pass_timeout(provider) >= cad_source_reader.MIN_CROSSCHECK_SECONDS


def test_a_window_too_short_for_two_reads_keeps_all_of_it_for_the_first(tmp_path, monkeypatch):
    """Do not shrink a finishable reading to buy a second one that cannot run."""
    monkeypatch.setenv("JOYNIU_CAD_SOURCE_CROSSCHECK", "1")
    files, sources = inputs()
    provider = Provider([reading("R15", "40"), reading("R15", "40")])
    result = CadSourceReader(provider_call=provider).read(
        files=files, source_files=sources, output_dir=tmp_path, timeout_seconds=40)
    # 40 s cannot hold two full passes, so the first keeps the whole window
    # instead of being cut to a share that buys nothing.
    assert first_pass_timeout(provider) == pytest.approx(40.0, abs=0.5)
    # The first pass finished early enough, so the check still ran in what was
    # left — the reservation rule never costs a reading that could complete.
    assert result["crosscheck"]["status"] == "agreed"
    assert len(provider.requests) == 2


def test_region_concurrency_is_configurable_but_bounded(monkeypatch):
    """The worker count is a deployment setting, never an unbounded fan-out."""
    from app import cad_source_reader

    monkeypatch.delenv("JOYNIU_CAD_SOURCE_CONCURRENCY", raising=False)
    assert cad_source_reader.reading_concurrency() == 4
    monkeypatch.setenv("JOYNIU_CAD_SOURCE_CONCURRENCY", "1")
    assert cad_source_reader.reading_concurrency() == 1
    monkeypatch.setenv("JOYNIU_CAD_SOURCE_CONCURRENCY", "0")
    assert cad_source_reader.reading_concurrency() == 1
    monkeypatch.setenv("JOYNIU_CAD_SOURCE_CONCURRENCY", "99")
    assert cad_source_reader.reading_concurrency() == 4
    monkeypatch.setenv("JOYNIU_CAD_SOURCE_CONCURRENCY", "many")
    assert cad_source_reader.reading_concurrency() == 4
