"""WP-S2b: identity-gate gaps from the farmer_gpt1min report (findings 4-7) and the 64-char lane design id.

Pure rules on tmp dirs and fake files: no model, no provider, no real film."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from film_pipeline.agentic import kf_check as KC
from muse_studio.core import ref_pack
from muse_studio.core.keyframe_composer import KeyframeComposer
from studio_face import characters as SC
from studio_face import face_identity as FI
from studio_face.design_exempt import UNVERIFIED_BY_DESIGN, unverified_by_design
from test_kf_check import CHARS, ONE, face

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,63}$")   # same shape as lane_plan's design-id check


def _chars() -> list[dict]:
    return CHARS + [{"id": "CHAR_JAYLEN", "name": "Jaylen Cole", "axis_gaze": "looking screen-right"},
                    {"id": "CHAR_TAMARA", "name": "Tamara", "axis_gaze": "looking screen-left"}]


def _face(cx, who=None, *, top=0.7, hr=0.3):
    f = face(cx, who, top=top, hr=hr)
    f["cos"].update({"CHAR_JAYLEN": 0.2, "CHAR_TAMARA": 0.2})
    if who:
        f["cos"][who] = top
    return f


# ---- finding 4: opening_state puts the face out of reach --------------------------------------------------------------
def test_exempt_back_to_camera_and_edge_crop_name_the_phrase():
    sa25 = {"characters_present": ["CHAR_ANDRE"], "opening_state": "Andre, seen from behind, head lifted toward the hills."}
    out = unverified_by_design(sa25, CHARS)
    assert list(out) == ["CHAR_ANDRE"] and "seen from behind" in out["CHAR_ANDRE"]
    sa24 = {"characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"],
            "opening_state": "Bryce stands in the doorway, facing Andre. Andre soft at the frame edge."}
    assert list(unverified_by_design(sa24, CHARS)) == ["CHAR_ANDRE"]      # only the one the clause names


@pytest.mark.parametrize("text", [
    "Andre does not look away from Bryce.",
    "Andre never once looks away.",
    "Andre looks down the road toward the barn.",
    "Andre lit from behind by the low sun, facing the camera.",
    "",
])
def test_not_exempt_when_the_text_does_not_put_the_face_away(text):
    assert unverified_by_design({"characters_present": ["CHAR_ANDRE"], "opening_state": text}, CHARS) == {}


def test_exempt_ignores_animals_and_unlisted_characters():
    shot = {"characters_present": ["CHAR_DOG"], "opening_state": "The dog seen from behind."}
    assert unverified_by_design(shot, CHARS) == {}
    shot = {"characters_present": ["CHAR_BRYCE"], "opening_state": "Andre seen from behind."}
    assert unverified_by_design(shot, CHARS) == {}


def test_kf_check_back_view_is_unverified_never_pass_or_fail():
    shot = {"shot_id": "SA25", "characters_present": ["CHAR_ANDRE"], "opening_state": "Andre seen from behind, head lifted."}
    r = KC.judge_kf(shot, CHARS, [_face(0.5)], lead="CHAR_ANDRE")      # a face the anchor does not know
    assert r["verdict"] == UNVERIFIED_BY_DESIGN and r["reasons"] == []
    assert r["items"]["lead"]["status"] == UNVERIFIED_BY_DESIGN and r["items"]["lead"]["reason"]
    assert "UNVERIFIED_BY_DESIGN:CHAR_ANDRE" in r["notes"]
    assert KC.judge_kf(shot, CHARS, [], lead="CHAR_ANDRE")["verdict"] == UNVERIFIED_BY_DESIGN   # no face at all


def test_kf_check_a_failing_item_still_wins_over_the_exemption():
    shot = {"shot_id": "SA24", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"],
            "opening_state": "Bryce faces Andre. Andre soft at the frame edge."}
    r = KC.judge_kf(shot, CHARS, [_face(0.5, "CHAR_BRYCE"), _face(0.6, "CHAR_BRYCE")], lead="CHAR_ANDRE")
    assert r["verdict"] == "FAIL" and "COUNT_DUPLICATE:CHAR_BRYCE" in r["reasons"]


def test_kf_check_a_normal_shot_is_unchanged_by_the_exemption():
    r = KC.judge_kf(ONE, CHARS, [_face(0.5, "CHAR_ANDRE", top=0.8)], lead="CHAR_ANDRE")
    assert r["verdict"] == "PASS" and r["items"]["lead"]["status"] == "PASS"
    assert KC.PARAMS["kf_check_version"] and KC.KF_CHECK_VERSION == KC.PARAMS["kf_check_version"]


def _track(sim: float, n: int = 8) -> list:
    return [(0.25 + i * 0.5, sim, None) for i in range(n)]


def test_take_gate_unverified_track_is_never_pass_or_reject():
    drifting = {"CHAR_ANDRE": _track(0.1)}
    plain = FI.judge_take(drifting, needed_s=4.0, lead="CHAR_ANDRE")
    assert plain["status"] == "REJECT"
    r = FI.judge_take(drifting, needed_s=4.0, lead="CHAR_ANDRE", unverified={"CHAR_ANDRE": "back to camera"})
    assert r["status"] == UNVERIFIED_BY_DESIGN and r["reason"].endswith("back to camera")
    assert r["characters"]["CHAR_ANDRE"]["judged_status"] == "REJECT"


def test_take_gate_other_character_is_still_judged_beside_an_exempt_one():
    r = FI.judge_take({"CHAR_ANDRE": _track(0.1), "CHAR_BRYCE": _track(0.7)}, needed_s=4.0, lead="CHAR_ANDRE",
                      unverified={"CHAR_ANDRE": "edge crop"})
    assert r["status"] == UNVERIFIED_BY_DESIGN                       # the exempt face is never covered by a PASS
    assert r["characters"]["CHAR_BRYCE"]["status"] == "PASS"         # but the other one was judged
    bad =FI.judge_take({"CHAR_ANDRE": _track(0.1), "CHAR_BRYCE": _track(0.05)}, needed_s=4.0, lead="CHAR_ANDRE",
                        unverified={"CHAR_ANDRE": "edge crop"})
    assert bad["status"] == "REJECT"


def test_gate_version_is_bumped_and_in_the_cache_key():
    assert FI.GATE_VERSION >= "2026-11-25.4"
    assert FI.build_context({"characters_present": []}, [], None, lead="CHAR_ANDRE")["gate"] == FI.GATE_VERSION


def _anchor_world(tmp_path: Path, chars: list[dict]) -> Path:
    d = tmp_path / "anchors"
    d.mkdir()
    for c in chars:
        (d / f"{c['id']}.png").write_bytes(b"fake-" + c["id"].encode())
        c["anchor_image"] = f"{c['id']}.png"
    return d


def test_build_context_records_the_exemption_and_the_shot_lead(tmp_path):
    chars = [dict(c) for c in _chars() if c["id"] in ("CHAR_ANDRE", "CHAR_JAYLEN")]
    anchors = _anchor_world(tmp_path, chars)
    shot = {"characters_present": ["CHAR_ANDRE", "CHAR_JAYLEN"], "primary_character_id": "CHAR_JAYLEN",
            "opening_state": "Jaylen seen from behind. Andre watches."}
    ctx = FI.build_context(shot, chars, anchors, lead="CHAR_ANDRE")
    assert ctx["lead"] == "CHAR_ANDRE" and list(ctx["unverified_by_design"]) == ["CHAR_JAYLEN"]
    only_jaylen = {"characters_present": ["CHAR_JAYLEN"], "opening_state": "Jaylen studies the gate."}
    ctx = FI.build_context(only_jaylen, chars, anchors, lead="CHAR_ANDRE")
    assert ctx["lead"] == "CHAR_JAYLEN" and "unverified_by_design" not in ctx
    assert "unverified_by_design" not in FI.build_context(ONE, chars, anchors, lead="CHAR_ANDRE")


# ---- finding 5: duplicates among extras --------------------------------------------------------------------------------
def test_duplicate_extra_is_a_note_not_a_failure_and_a_listed_duplicate_still_fails():
    sa16 = {"shot_id": "SA16", "characters_present": ["CHAR_ANDRE"], "opening_state": "Andre at the stall."}
    faces = [_face(0.3, "CHAR_ANDRE", top=0.8), _face(0.6, "CHAR_TAMARA"), _face(0.8, "CHAR_TAMARA")]
    r = KC.judge_kf(sa16, _chars(), faces, lead="CHAR_ANDRE")
    assert r["items"]["count"]["status"] != "FAIL" and not any(x.startswith("COUNT_DUPLICATE") for x in r["reasons"])
    assert any(n.startswith("COUNT_DUPLICATE_EXTRA:") and "CHAR_TAMARA" in n for n in r["notes"])
    listed = KC.judge_kf(sa16, _chars(), [_face(0.3, "CHAR_ANDRE", top=0.8), _face(0.7, "CHAR_ANDRE", top=0.8)],
                         lead="CHAR_ANDRE")
    assert listed["verdict"] == "FAIL" and "COUNT_DUPLICATE:CHAR_ANDRE" in listed["reasons"]


# ---- finding 6: shots led by a second character ------------------------------------------------------------------------
def test_shot_lead_is_the_film_lead_only_when_the_shot_lists_it():
    chars = _chars()
    shots = [{"characters_present": ["CHAR_ANDRE"]}, {"characters_present": ["CHAR_ANDRE", "CHAR_JAYLEN"]},
             {"characters_present": ["CHAR_JAYLEN"]}, {"characters_present": ["CHAR_JAYLEN"]}]
    counts = SC.human_counts(shots, chars)
    assert counts == {"CHAR_ANDRE": 2, "CHAR_JAYLEN": 3}
    assert SC.shot_lead(shots[1], chars, "CHAR_ANDRE", counts) == "CHAR_ANDRE"      # the film lead is listed: unchanged
    assert SC.shot_lead(shots[2], chars, "CHAR_ANDRE", counts) == "CHAR_JAYLEN"     # Jaylen-led shot
    assert SC.shot_lead({**shots[1], "primary_character_id": "CHAR_JAYLEN"}, chars, "CHAR_ANDRE", counts) == "CHAR_ANDRE"
    assert SC.shot_lead({"characters_present": ["CHAR_DOG"]}, chars, "CHAR_ANDRE", counts) is None
    assert SC.shot_lead({"characters_present": []}, chars, None, counts) is None


def test_kf_check_judges_a_jaylen_led_shot_on_jaylen():
    sa18 = {"shot_id": "SA18", "characters_present": ["CHAR_JAYLEN"], "opening_state": "Jaylen at the fence."}
    good = KC.judge_kf(sa18, _chars(), [_face(0.5, "CHAR_JAYLEN", top=0.8)], lead="CHAR_ANDRE")
    assert good["items"]["lead"]["lead"] == "CHAR_JAYLEN" and good["items"]["lead"]["status"] == "PASS"
    wrong = KC.judge_kf(sa18, _chars(), [_face(0.5, "CHAR_JAYLEN", top=0.1)], lead="CHAR_ANDRE")
    assert wrong["items"]["lead"]["status"] == "FAIL" and "LEAD_IDENTITY_LOW:CHAR_JAYLEN" in wrong["reasons"]


# ---- the lane design id (S2 Codex Medium) ------------------------------------------------------------------------------
def test_view_stem_keeps_short_and_legacy_stems_and_caps_long_ones():
    assert SC.view_stem("CHAR_ANDRE", "front_neutral") == "CHAR_ANDRE"
    long = "CHAR_ANDRE_QUINN_the_weathered_farmer_portrait_v2_final_0"          # 56 chars
    assert SC.view_stem(long, "three_quarter") == long and SC.view_stem(long, "full_body") == long   # legacy: raw stem
    for key in ref_pack.VIEW_KEYS:
        design_id = f"{SC.view_stem(long, key)}__{key}"
        assert len(design_id) <= SC.LANE_ID_MAX and NAME_RE.match(design_id), (key, design_id)
    assert SC.view_stem(long, "front_neutral") == SC.view_stem(long, "three_quarter_right")   # one stem for the wd_ glob
    assert SC.view_stem(long, "front_neutral") != SC.view_stem(long + "x", "front_neutral")   # distinct stems stay distinct


def test_long_stem_pack_files_are_found_by_the_gate_and_the_sync_keys(tmp_path):
    long = "CHAR_ANDRE_QUINN_the_weathered_farmer_portrait_v2_final_0"
    anchors = tmp_path / "anchors"
    anchors.mkdir()
    (anchors / f"{long}.png").write_bytes(b"anchor")
    char = {"id": "CHAR_ANDRE", "name": "Andre Quinn", "anchor_image": f"{long}.png"}
    stem = SC.view_stem(long, "front_neutral")
    (anchors / f"{stem}__front_neutral.png").write_bytes(b"front")
    (anchors / f"{stem}__wd_barn_coat.png").write_bytes(b"coat")
    names = {Path(p).name for p in SC.ref_pack_gate_files(char, anchors)}
    assert f"{stem}__front_neutral.png" in names and f"{stem}__wd_barn_coat.png" in names
    keys = ref_pack.character_sync_keys(char, anchors)
    assert "front_neutral" in keys and any(k.startswith("wd_") for k in keys)


# ---- finding 7: _resolve_character_ref view names -----------------------------------------------------------------------
def _ref_world(tmp_path: Path):
    anchors = tmp_path / "anchors"
    (anchors / "views").mkdir(parents=True)
    (anchors / "CHAR_ANDRE.png").write_bytes(b"anchor")
    return anchors, {"id": "CHAR_ANDRE", "anchor_image": "CHAR_ANDRE.png"}


def test_resolve_ref_falls_back_to_the_anchor_without_views(tmp_path):
    anchors, char = _ref_world(tmp_path)
    for framing in ("", "profile close", "wide", "over-the-shoulder", "three-quarter"):
        assert KeyframeComposer._resolve_character_ref(char, framing, anchors) == anchors / "CHAR_ANDRE.png"


def test_resolve_ref_legacy_configured_view_still_wins(tmp_path):
    anchors, char = _ref_world(tmp_path)
    (anchors / "CHAR_ANDRE__three_quarter.png").write_bytes(b"legacy")
    (anchors / "CHAR_ANDRE__three_quarter_left.png").write_bytes(b"v2")
    char["turnaround_images"] = {"three_quarter": "CHAR_ANDRE__three_quarter.png"}
    assert KeyframeComposer._resolve_character_ref(char, "over-the-shoulder", anchors).name == "CHAR_ANDRE__three_quarter.png"


def test_resolve_ref_uses_ref_pack_v2_and_profile_names(tmp_path):
    anchors, char = _ref_world(tmp_path)
    (anchors / "CHAR_ANDRE__three_quarter_right.png").write_bytes(b"v2")
    (anchors / "CHAR_ANDRE__full_body_standing.png").write_bytes(b"fb")
    (anchors / "CHAR_ANDRE__profile.png").write_bytes(b"profile")
    r = KeyframeComposer._resolve_character_ref
    assert r(char, "over-the-shoulder", anchors).name == "CHAR_ANDRE__three_quarter_right.png"
    assert r(char, "wide", anchors).name == "CHAR_ANDRE__full_body_standing.png"
    assert r(char, "profile", anchors).name == "CHAR_ANDRE__profile.png"          # the key nothing used to generate
    assert r(char, "medium", anchors).name == "CHAR_ANDRE.png"


def test_resolve_ref_uses_the_codex_stills_view_folder(tmp_path):
    anchors, char = _ref_world(tmp_path)
    (anchors / "views" / "CHAR_ANDRE__three_quarter_left.png").write_bytes(b"codex")
    (anchors / "views" / "CHAR_ANDRE__profile.png").write_bytes(b"codex-profile")
    r = KeyframeComposer._resolve_character_ref
    assert r(char, "three quarter", anchors) == anchors / "views" / "CHAR_ANDRE__three_quarter_left.png"
    assert r(char, "profile", anchors) == anchors / "views" / "CHAR_ANDRE__profile.png"
    assert r(None, "profile", anchors) is None


# ---- Codex review of S2b ------------------------------------------------------------------------------------------------
def test_exemption_goes_to_the_character_the_phrase_is_about():
    shot = {"characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"], "opening_state": "Andre watches Bryce, who is seen from behind."}
    assert list(unverified_by_design(shot, CHARS)) == ["CHAR_BRYCE"]
    shot = {"characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"], "opening_state": "Seen from behind, Andre watches Bryce."}
    assert list(unverified_by_design(shot, CHARS)) == ["CHAR_ANDRE"]


@pytest.mark.parametrize("text", [
    "Andre is not at the frame edge.",
    "Andre stands at the frame edge, his face fully visible to the camera.",
    "Andre stands at the frame edge, facing the camera.",
])
def test_edge_position_with_a_visible_face_or_a_negation_is_not_exempt(text):
    assert unverified_by_design({"characters_present": ["CHAR_ANDRE"], "opening_state": text}, CHARS) == {}


def test_keyframe_with_an_exempt_non_lead_face_is_not_a_plain_pass():
    shot = {"shot_id": "S9", "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"],
            "opening_state": "Andre watches Bryce, who is seen from behind."}
    r = KC.judge_kf(shot, CHARS, [_face(0.3, "CHAR_ANDRE", top=0.8)], lead="CHAR_ANDRE")
    assert r["verdict"] == UNVERIFIED_BY_DESIGN and "CHAR_BRYCE" in r["items"]["design_exempt"]["characters"]
    assert r["items"]["lead"]["status"] == "PASS"                      # the lead itself was verified


def test_duplicate_of_a_character_only_named_in_the_opening_text_is_a_note():
    shot = {"shot_id": "S10", "characters_present": ["CHAR_ANDRE"], "opening_state": "Andre remembers Bryce."}
    r = KC.judge_kf(shot, CHARS, [_face(0.2, "CHAR_ANDRE", top=0.8), _face(0.5, "CHAR_BRYCE"), _face(0.8, "CHAR_BRYCE")],
                    lead="CHAR_ANDRE")
    assert not any(x.startswith("COUNT_DUPLICATE") for x in r["reasons"])
    assert any(n.startswith("COUNT_DUPLICATE_EXTRA:") and "CHAR_BRYCE" in n for n in r["notes"])


def test_take_gate_lead_uses_the_same_counts_as_the_keyframe_gates(tmp_path):
    chars = [dict(c) for c in _chars() if c["id"] in ("CHAR_BRYCE", "CHAR_JAYLEN")]
    anchors = _anchor_world(tmp_path, chars)
    shot = {"characters_present": ["CHAR_BRYCE", "CHAR_JAYLEN"]}
    counts = {"CHAR_BRYCE": 1, "CHAR_JAYLEN": 5}
    assert FI.build_context(shot, chars, anchors, lead="CHAR_ANDRE", lead_counts=counts)["lead"] == "CHAR_JAYLEN"


def test_qc_review_codes_flag_the_unverified_take():
    from muse_studio import cli
    src = Path(cli.__file__).read_text(encoding="utf-8")
    assert '"FACE_UNVERIFIED_BY_DESIGN"' in src.split("_review_codes = (", 1)[1].split(")", 1)[0]


def _ubd(opening: str) -> dict:
    return unverified_by_design({"characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"], "opening_state": opening}, CHARS)


def test_unlike_aside_does_not_exempt_the_compared_character():
    assert set(_ubd("Andre, unlike Bryce, is seen from behind.")) == {"CHAR_ANDRE"}


def test_two_phrases_in_one_sentence_exempt_both_owners():
    assert set(_ubd("Andre is seen from behind while Bryce looks down.")) == {"CHAR_ANDRE", "CHAR_BRYCE"}


def test_visibility_is_per_segment_not_per_clause():
    out = _ubd("Andre is cropped by the frame edge while Bryce is fully visible.")
    assert set(out) == {"CHAR_ANDRE"}


def test_joined_names_share_the_phrase():
    assert set(_ubd("Andre and Bryce are seen from behind.")) == {"CHAR_ANDRE", "CHAR_BRYCE"}


def test_preflight_report_carries_unverified_by_design():
    from muse_studio import cli
    src = Path(cli.__file__).read_text(encoding="utf-8")
    assert '(("unverified_by_design",) if face_summary.get("unverified_by_design") else ())' in src
