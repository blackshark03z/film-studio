"""Crowds as ``kind: extra`` in the Muse framing gate: a crowd behind the lead does not turn a lead single into a
group shot, and the lead warnings never pick the crowd."""
from __future__ import annotations

from muse_studio.core import framing_gate, kf_staging

ANDRE = {"id": "CHAR_ANDRE", "name": "Andre Quinn"}
CROWD = {"id": "CHAR_NEIGHBORS", "name": "Neighbors", "kind": "extra"}
UNTAGGED = {"id": "CHAR_NEIGHBORS", "name": "Neighbors"}
SPEAKS = {"characters_present": ["CHAR_ANDRE", "CHAR_NEIGHBORS"], "speaker": "CHAR_ANDRE", "dialogue": "Not today.",
          "framing": "Medium Shot"}


def test_lead_with_a_crowd_is_a_lead_single():
    assert framing_gate.face_needed(SPEAKS, "CHAR_ANDRE", [ANDRE, UNTAGGED]) is None
    assert framing_gate.face_needed(SPEAKS, "CHAR_ANDRE", [ANDRE, CROWD]) == "dialogue single: the lead speaks alone in frame"


def test_lead_warnings_never_pick_the_crowd():
    items = [{"beat_id": "B1", "characters_present": ["CHAR_NEIGHBORS"], "framing": "Wide Shot"},
             {"beat_id": "B2", "characters_present": ["CHAR_NEIGHBORS"], "framing": "Wide Shot"},
             {"beat_id": "B3", "characters_present": ["CHAR_ANDRE"], "framing": "Wide Shot"}]
    findings = kf_staging.lead_face_findings(items, {"characters": [ANDRE, CROWD]})
    assert [f.get("beat_id") for f in findings] == ["B3"], findings
