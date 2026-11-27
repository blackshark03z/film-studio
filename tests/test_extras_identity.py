"""Crowds as ``kind: extra`` (AP1 B520): a crowd listed in ``characters_present`` never becomes a lead and is never
compared against one face (pure rules; no models, no real state)."""
from __future__ import annotations

import pytest

from film_pipeline.agentic import kf_check as KC
from studio_face import characters as C
from studio_face.design_exempt import unverified_by_design
from studio_face.face_identity import build_context
from studio_face.speaker_lip import shot_speaker

ANDRE = {"id": "CHAR_ANDRE", "name": "Andre Quinn", "anchor_image": "andre.png", "axis_gaze": "looking screen-right"}
BRYCE = {"id": "CHAR_BRYCE", "name": "Bryce Holden", "anchor_image": "bryce.png", "axis_gaze": "looking screen-left"}
CROWD = {"id": "CHAR_NEIGHBORS", "name": "Neighbors", "anchor_image": "neighbors.png", "kind": "extra"}
CHARS = [ANDRE, BRYCE, CROWD]
UNTAGGED = [ANDRE, BRYCE, {k: v for k, v in CROWD.items() if k != "kind"}]
# the B520 shape: an anonymous crowd listed in the cast, in more shots than the lead
SHOTS = [
    {"shot_id": "S1", "characters_present": ["CHAR_NEIGHBORS"]},
    {"shot_id": "S2", "characters_present": ["CHAR_NEIGHBORS", "CHAR_ANDRE"], "primary_character_id": "CHAR_NEIGHBORS"},
    {"shot_id": "S3", "characters_present": ["CHAR_NEIGHBORS", "CHAR_BRYCE"]},
    {"shot_id": "S4", "characters_present": ["CHAR_ANDRE"]},
]
B520 = SHOTS[1]


def face(cx: float, who: str | None = None) -> dict:
    cos = {"CHAR_ANDRE": 0.2, "CHAR_BRYCE": 0.2}
    if who:
        cos[who] = 0.7
    return {"cx": cx, "hr": 0.3, "score": 0.9, "cos": cos}


@pytest.mark.parametrize("kind", ["extra", " Extra ", "crowd", "CROWD"])
def test_extra_and_crowd_kinds_are_not_cast(kind):
    char = {"id": "CHAR_X", "name": "X", "kind": kind}
    assert C.character_kind(char) == "extra" and C.is_extra(char) and not C.is_cast(char)


def test_only_the_bible_kind_makes_an_extra():
    assert C.is_cast({"id": "CHAR_CROWD", "name": "Crowd"}) and not C.is_extra({"id": "CHAR_CROWD", "name": "Crowd"})
    assert not C.is_cast({"id": "CHAR_DOG", "name": "the farm dog"})
    assert C.is_cast(ANDRE)


def test_the_crowd_is_never_the_film_lead():
    assert C.lead_character(SHOTS, UNTAGGED) == "CHAR_NEIGHBORS"          # what an untagged crowd does
    assert C.lead_character(SHOTS, CHARS) == "CHAR_ANDRE"
    assert C.lead_character(SHOTS, CHARS, manifest={"lead": "CHAR_NEIGHBORS"}) == "CHAR_ANDRE"
    assert C.lead_character(SHOTS, [CROWD]) is None


def test_the_crowd_is_never_a_shot_lead_or_counted():
    counts = C.human_counts(SHOTS, CHARS)
    assert counts == {"CHAR_ANDRE": 2, "CHAR_BRYCE": 1}
    assert C.shot_lead(B520, CHARS, "CHAR_BRYCE", counts) == "CHAR_ANDRE"   # primary names the crowd
    assert C.shot_lead(SHOTS[0], CHARS, "CHAR_ANDRE", counts) is None


def test_the_take_gate_gets_no_crowd_anchor(tmp_path):
    for name in ("andre.png", "bryce.png", "neighbors.png"):
        (tmp_path / name).write_bytes(name.encode())
    ctx = build_context(B520, CHARS, tmp_path, lead="CHAR_ANDRE")
    assert list(ctx["anchors"]) == ["CHAR_ANDRE"] and ctx["lead"] == "CHAR_ANDRE"
    assert build_context(SHOTS[0], CHARS, tmp_path, lead="CHAR_ANDRE")["anchors"] == {}
    assert list(build_context(B520, UNTAGGED, tmp_path)["anchors"]) == ["CHAR_NEIGHBORS", "CHAR_ANDRE"]


def test_keyframe_references_never_read_the_crowd_anchor(tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    read: list[str] = []
    monkeypatch.setattr(cv2, "imread", lambda path, *a: read.append(str(path)) and None)
    KC.reference_embeddings(tmp_path, CHARS)
    assert [p.replace("\\", "/").rsplit("/", 1)[1] for p in read] == ["andre.png", "bryce.png"]


def test_b520_keyframe_is_judged_on_the_named_character_only():
    faces = [face(0.3, "CHAR_ANDRE"), face(0.6), face(0.8)]                # two anonymous faces behind Andre
    old = KC.judge_kf(B520, UNTAGGED, faces)
    assert old["items"]["identity"]["missing"] == ["CHAR_NEIGHBORS"]       # a crowd compared against one face
    new = KC.judge_kf(B520, CHARS, faces)
    assert new["verdict"] == "PASS", new
    assert new["items"]["identity"] == {"status": "PASS", "reasons": [], "confirmed": ["CHAR_ANDRE"]}


def test_a_crowd_only_keyframe_expects_nobody():
    r = KC.judge_kf(SHOTS[0], CHARS, [face(0.3), face(0.7)], lead="CHAR_ANDRE")
    assert r["items"]["identity"]["reasons"] == ["NO_HUMANS_EXPECTED"] and "lead" not in r["items"]
    assert r["verdict"] != "FAIL"


@pytest.mark.parametrize("who", [{"speaker": "Neighbors"}, {"speaker_id": "CHAR_NEIGHBORS"},
                                 {"audio_mode": "NATIVE_DIALOGUE", "primary_character_id": "CHAR_NEIGHBORS"}])
def test_a_crowd_voice_is_not_lip_checked(who):
    shot = {**B520, "dialogue": "Shame on you.", **who}
    assert shot_speaker(shot, CHARS) == (None, "SPEAKER_EXTRA")
    speaker = KC.judge_kf(shot, CHARS, [face(0.3, "CHAR_ANDRE")])["items"]["speaker"]
    assert speaker == {"status": "NOT_RUN", "reasons": ["SPEAKER_EXTRA"]}   # not blocking
    assert shot_speaker({**shot, "speaker": "Andre", "speaker_id": "CHAR_ANDRE"}, CHARS)[0] == "CHAR_ANDRE"


@pytest.mark.parametrize("label,expected", [
    ("Andre", ("CHAR_ANDRE", "speaker_name_partial")),
    ("Andre Quinn", ("CHAR_ANDRE", "speaker_name")),
    ("Andre's supporters", (None, "SPEAKER_EXTRA")),
    ("supporters", (None, "SPEAKER_EXTRA")),
])
def test_an_extra_never_competes_with_a_person_for_a_short_label(label, expected):
    crowd = {**CROWD, "name": "Andre's supporters"}
    shot = {**B520, "dialogue": "Shame on you.", "speaker": label}
    assert shot_speaker(shot, [ANDRE, BRYCE, crowd]) == expected


def test_a_person_wins_an_exact_name_shared_with_an_extra():
    twin = {**CROWD, "name": "Andre Quinn"}
    assert shot_speaker({**B520, "speaker": "Andre Quinn"}, [twin, ANDRE])[0] == "CHAR_ANDRE"


def test_ordering_helpers():
    by_id = {c["id"]: c for c in CHARS}
    ids = ["CHAR_NEIGHBORS", "CHAR_BRYCE", "CHAR_ANDRE"]
    assert C.extras_last(ids, by_id) == ["CHAR_BRYCE", "CHAR_ANDRE", "CHAR_NEIGHBORS"]
    assert C.identity_cast(ids, by_id) == ["CHAR_BRYCE", "CHAR_ANDRE"]
    assert C.identity_cast(["CHAR_NEIGHBORS"], by_id) == ["CHAR_NEIGHBORS"]
    assert C.extras_last(None, by_id) == [] and C.identity_cast([], by_id) == []


def test_design_exempt_beside_extras():
    back = "stands with his back to camera"
    assert unverified_by_design({**B520, "opening_state": f"Andre {back}."}, CHARS).keys() == {"CHAR_ANDRE"}
    assert unverified_by_design({**B520, "opening_state": "The neighbors wait with their backs to camera."}, CHARS) == {}
    # a phrase naming nobody may be about the crowd: it exempts nobody (as when the crowd counted as a second person)
    assert unverified_by_design({**B520, "opening_state": "Seen from behind."}, CHARS) == {}
    solo = {**SHOTS[3], "opening_state": "Seen from behind."}
    assert unverified_by_design(solo, CHARS).keys() == {"CHAR_ANDRE"}
