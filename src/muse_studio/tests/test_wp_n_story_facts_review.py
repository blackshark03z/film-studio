"""WP-N: the story-fact carrier audit in the preprod review (MISSING_CARRIER as WARN). Offline: tmp_path only."""

import json

from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_preprod_review import _finished

FACT = "30 days, pay $24,800 or the farm goes to public auction"


def _set_narration(P, text, waivers=None):
    path = P / "shots_manifest.json"
    man = json.loads(path.read_text(encoding="utf-8"))
    man["shots"][0]["narration"] = text
    if waivers:
        man["shots"][0]["story_fact_waivers"] = waivers
    path.write_text(json.dumps(man), encoding="utf-8")


def _missing(rep):
    return [f for f in rep["findings"] if f["class"] == "MISSING_CARRIER"]


# ------------------------------------------------------------------------------------------------ WP-N
def test_missing_carrier_is_a_warn_in_the_report_and_never_blocks(tmp_path):
    P = _finished(tmp_path)
    _set_narration(P, FACT)
    code, rep = rv.review_gate(P, code_only=True)
    rows = _missing(rep)
    assert rows and all(f["severity"] == "WARN" and f["status"] == "noted" for f in rows)
    assert any("24800" in f["finding"].replace(",", "") or "$24,800" in f["finding"] for f in rows)
    assert code == 0 and not rep["keyframes_blocked"] and rep["summary"]["hard_open"] == 0
    assert rep["summary"]["warn"] >= len(rows)
    on_disk = json.loads((P / rv.REPORT_FILE).read_text(encoding="utf-8"))
    assert _missing(on_disk) and "MISSING_CARRIER" in (P / "PREPROD_REVIEW.md").read_text(encoding="utf-8")


def test_a_waived_fact_is_not_reported(tmp_path):
    P = _finished(tmp_path)
    _set_narration(P, FACT, waivers={"$24,800": "card in the edit", "30 days": "card in the edit", "auction": "card in the edit",
                                      "public auction": "card in the edit"})
    code, rep = rv.review_gate(P, code_only=True)
    assert code == 0 and not [f for f in _missing(rep) if f["shot_id"] == json.loads(
        (P / "shots_manifest.json").read_text(encoding="utf-8"))["shots"][0]["shot_id"]]


def test_an_audit_crash_is_one_warn_not_a_failed_review(tmp_path, monkeypatch):
    from muse_studio.core import story_fact_audit as sfa

    def boom(*a, **k):
        raise RuntimeError("audit exploded")

    monkeypatch.setattr(sfa, "audit_project", boom)
    P = _finished(tmp_path)
    code, rep = rv.review_gate(P, code_only=True)
    rows = [f for f in rep["findings"] if f["class"] == "STORY_FACT_AUDIT_UNAVAILABLE"]
    assert code == 0 and len(rows) == 1 and rows[0]["severity"] == "WARN" and "RuntimeError" in rows[0]["finding"]


def test_a_missing_input_is_one_warn(tmp_path):
    rows = rv.story_fact_findings(tmp_path / "no_such_project")
    assert [f["class"] for f in rows] == ["STORY_FACT_AUDIT_UNAVAILABLE"] and rows[0]["severity"] == "WARN"


def test_an_unreadable_input_is_named_once_so_an_empty_list_is_not_read_as_all_carried(tmp_path, monkeypatch):
    from muse_studio.core import story_fact_audit as sfa
    monkeypatch.setattr(sfa, "audit_project", lambda p, **kw: {
        "facts": [{"kind": "MONEY", "text": "$5", "status": "MISSING_CARRIER", "severity": "HIGH", "shot_id": "S1"}],
        "srt_error": "FileNotFoundError: nope", "lock_error": "ValueError: bad lock"})
    rows = rv.story_fact_findings(tmp_path)
    assert sorted(f["class"] for f in rows) == ["MISSING_CARRIER", "STORY_FACT_AUDIT_PARTIAL"]
    assert all(f["severity"] == "WARN" for f in rows)
    assert "unverified" in next(f for f in rows if f["class"] == "MISSING_CARRIER")["finding"]
    monkeypatch.setattr(sfa, "audit_project", lambda p, **kw: {"facts": [], "srt_error": "FileNotFoundError: nope"})
    assert [f["class"] for f in rv.story_fact_findings(tmp_path)] == ["STORY_FACT_AUDIT_PARTIAL"]
