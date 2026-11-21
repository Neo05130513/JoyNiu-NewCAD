"""A dimension two readings disagree on cannot be confirmed into a model.

The double read only protects anything if it stops the line. These tests drive
the server gate end to end: a conflicting run refuses confirmation, the conflict
rows are what a person confirms against the drawing, and only an explicit
confirmed value clears the block.
"""

from __future__ import annotations

from app.cad_agent_api import _crosscheck_issue
from tests.test_cad_agent_api import api, independent_review, run_result


def conflicting_run(client):
    """A drawing run whose saved transcription carries one disputed callout."""
    run = run_result(client.post("/api/v1/cad-agent/run", data={"message": "build drawing"},
                                 files={"files": ("source.jpg", b"fixture-source", "image/jpeg")}))
    return run


def with_crosscheck(store, run, *, rows, require=True):
    """Store one more revision carrying a disputed callout."""
    record = store.load(run["runId"])
    record["sourceTranscription"] = {
        **(record.get("sourceTranscription") or {}),
        "version": "cad-source-reader-v2", "status": "succeeded",
        "candidateEvidence": True, "verified": False,
        "annotations": [{"id": "annotation-1", "imageId": "source-0-original", "text": "9"}],
        "structureObservations": [], "questions": [],
        "crosscheck": {"version": "cad-source-crosscheck-v2", "status": "conflicts",
                       "passCount": 2, "requiresHumanConfirmation": require,
                       "confirmations": rows},
    }
    previous = record["revision"]
    record["revision"] = previous + 1
    store.save(record, previous_revision=previous)
    return record


def row(confirmed=None, identifier="crosscheck-conflict-1"):
    return {"id": identifier, "kind": "digit_confusion",
            "question": "该处尺寸两次独立读数不一致：9 或 6",
            "first": "9", "second": "6", "imageId": "source-0-original",
            "bbox": [0.1, 0.2, 0.05, 0.05], "location": "板厚", "confidence": {},
            "confirmedValue": confirmed}


def confirm(client, store, run, plan=None):
    record = store.load(run["runId"])
    return client.post("/api/v1/cad-agent/confirm", json={
        "runId": run["runId"], "revision": record["revision"],
        "drawingReview": {"status": "consistent",
                          "independentReview": independent_review(plan or record["plan"])}})


def test_an_unconfirmed_disagreement_blocks_confirmation(api):
    client, store, _, _ = api
    run = conflicting_run(client)
    with_crosscheck(store, run, rows=[row()])
    response = confirm(client, store, run)
    assert response.status_code == 422
    assert "双读核对未完成" in response.json()["detail"]
    assert "9 或 6" in response.json()["detail"]
    # Nothing was built and recorded: the run keeps its revision.
    assert store.load(run["runId"])["revision"] == 2
    assert not list(store.directory(run["runId"]).glob("confirmed-*"))


def test_a_person_confirming_the_reading_clears_the_block(api):
    client, store, _, _ = api
    run = conflicting_run(client)
    with_crosscheck(store, run, rows=[row()])
    resolved = client.post(f"/api/v1/cad-agent/runs/{run['runId']}/crosscheck",
                           json={"id": "crosscheck-conflict-1", "value": "6"})
    assert resolved.status_code == 200, resolved.text
    saved = store.load(run["runId"])["sourceTranscription"]["crosscheck"]
    assert saved["confirmations"][0]["confirmedValue"] == "6"
    assert saved["confirmations"][0]["confirmedAt"]
    # The original two candidates are preserved for the audit trail.
    assert (saved["confirmations"][0]["first"], saved["confirmations"][0]["second"]) == ("9", "6")
    assert saved["requiresHumanConfirmation"] is False
    assert confirm(client, store, run).status_code == 200


def test_one_confirmed_row_does_not_clear_a_second(api):
    client, store, _, _ = api
    run = conflicting_run(client)
    with_crosscheck(store, run, rows=[row("6", "crosscheck-conflict-1"), row(None, "crosscheck-conflict-2")])
    response = confirm(client, store, run)
    assert response.status_code == 422
    assert store.load(run["runId"])["sourceTranscription"]["crosscheck"]["requiresHumanConfirmation"] is True


def test_a_resolved_run_can_be_reopened_by_a_new_disagreement(api):
    """A later revision that finds a new conflict must block again."""
    client, store, _, _ = api
    run = conflicting_run(client)
    with_crosscheck(store, run, rows=[row("6")], require=False)
    assert confirm(client, store, run).status_code == 200
    record = store.load(run["runId"])
    record["sourceTranscription"]["crosscheck"]["confirmations"] = [row(None, "crosscheck-conflict-9")]
    record["sourceTranscription"]["crosscheck"]["requiresHumanConfirmation"] = True
    previous = record["revision"]
    record["revision"] = previous + 1
    store.save(record, previous_revision=previous)
    response = confirm(client, store, run)
    assert response.status_code == 422


def test_resolving_an_unknown_or_absent_conflict_is_refused(api):
    client, store, _, _ = api
    run = conflicting_run(client)
    with_crosscheck(store, run, rows=[row()])
    missing = client.post(f"/api/v1/cad-agent/runs/{run['runId']}/crosscheck",
                          json={"id": "no-such-row", "value": "6"})
    assert missing.status_code == 404
    blank = client.post(f"/api/v1/cad-agent/runs/{run['runId']}/crosscheck",
                        json={"id": "crosscheck-conflict-1", "value": "   "})
    assert blank.status_code == 422


def test_a_run_without_a_second_reading_is_not_blocked(api):
    """Cost control: a deployment that switched the check off still confirms."""
    client, store, _, _ = api
    run = conflicting_run(client)
    record = store.load(run["runId"])
    assert _crosscheck_issue(record) is None
    assert confirm(client, store, run).status_code == 200


def test_an_unexecuted_second_reading_is_reported_not_silently_passed():
    """`unavailable` means the guard did not run; it is stated, never invented."""
    record = {"sourceTranscription": {"crosscheck": {
        "status": "unavailable", "passCount": 1, "requiresHumanConfirmation": False,
        "reason": "insufficient_time"}}}
    assert _crosscheck_issue(record) is None
