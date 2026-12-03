"""world_rules.quoted_speech_dialogue_v1 (ship2 S2-D2): quoted source speech may not land only in narration."""
from __future__ import annotations

import json
from pathlib import Path

from muse_studio.core import preprod as P

SEGS = [
    {"id": "L1", "kind": "text", "text": "Andre sat on the porch."},
    {"id": "L2", "kind": "text", "text": 'He asked, "Are we'},
    {"id": "L3", "kind": "text", "text": 'nothing?"'},
    {"id": "L4", "kind": "text", "text": "The wind rose."},
    {"id": "L5", "kind": "text", "text": "“So, you’ve decided.”"},
    {"id": "S1", "kind": "sound", "text": '"[thunder]"'},
]
BIBLE = {"characters": [{"id": "CHAR_ANDRE"}], "locations": [{"id": "LOC_PORCH"}], "props": [], "world_rules": {}}
CHUNK = {"chunk_id": "chunk_01", "segment_ids": ["L1", "L2", "L3", "L4", "L5", "S1"]}


def _beat(**kw):
    b = {"action_summary": "a", "opening_state": "o", "scene_id": "SC1", "location": "LOC_PORCH",
         "characters_present": ["CHAR_ANDRE"], "framing": P.FRAMINGS[0]}
    b.update(kw)
    return b


def _answer(narr_l2: bool, waiver=None):
    b2 = _beat(narration=["L2", "L3"]) if narr_l2 else _beat(dialogue=["L2", "L3"], speaker="CHAR_ANDRE")
    if waiver:
        b2["quoted_speech_waiver"] = waiver
    return {"chunk_id": "chunk_01", "beats": [_beat(narration=["L1"]), b2, _beat(narration=["L4"]),
                                              _beat(dialogue=["L5"], speaker="CHAR_ANDRE"), _beat(sound=["S1"])]}


def _quoted(errs):
    return [e for e in errs if "QUOTED_SPEECH_IN_NARRATION" in e]


def test_quoted_ids_follow_open_quotes_across_segments_and_skip_sound():
    assert P.quoted_speech_ids(SEGS) == {"L2", "L3", "L5"}


def test_flag_off_no_check():
    seg_by_id = {s["id"]: s for s in SEGS}
    errs, _ = P.validate_chunk(_answer(narr_l2=True), CHUNK, seg_by_id, BIBLE)
    assert not _quoted(errs)


def test_quoted_line_in_narration_is_rejected_with_its_ids():
    seg_by_id = {s["id"]: s for s in SEGS}
    errs, _ = P.validate_chunk(_answer(narr_l2=True), CHUNK, seg_by_id, BIBLE, quoted=P.quoted_speech_ids(SEGS))
    assert [e.split(":")[1].strip() for e in _quoted(errs)] == ["QUOTED_SPEECH_IN_NARRATION L2",
                                                                 "QUOTED_SPEECH_IN_NARRATION L3"]


def test_quoted_line_in_dialogue_passes():
    seg_by_id = {s["id"]: s for s in SEGS}
    errs, _ = P.validate_chunk(_answer(narr_l2=False), CHUNK, seg_by_id, BIBLE, quoted=P.quoted_speech_ids(SEGS))
    assert not _quoted(errs)


def test_waiver_with_reason_downgrades_to_warning_only_for_named_ids():
    seg_by_id = {s["id"]: s for s in SEGS}
    errs, warns = P.validate_chunk(_answer(narr_l2=True, waiver={"L2": "reported words of an unseen kid"}), CHUNK,
                                   seg_by_id, BIBLE, quoted=P.quoted_speech_ids(SEGS))
    assert [e for e in _quoted(errs)] and all("L3" in e for e in _quoted(errs))
    assert any("QUOTED_SPEECH_WAIVED L2" in w for w in warns)


def test_project_flag_read_from_story_bible(tmp_path: Path):
    assert P._project_flags(tmp_path)["quoted_speech"] is False
    (tmp_path / "story_bible.json").write_text(json.dumps({"world_rules": {P.QUOTED_SPEECH_FLAG: True}}),
                                               encoding="utf-8")
    assert P._project_flags(tmp_path)["quoted_speech"] is True


def test_speech_only_open_quote_after_lead_in_keeps_only_the_line():
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler as C
    assert C.speech_only('Then, "Your daddy kept this land with his back.') == "Your daddy kept this land with his back."
    assert C.speech_only('You can keep it with what God gave you."') == "You can keep it with what God gave you."


def test_patch_set_accepts_token_addressee_with_visible_listener():
    """ship2 S2-D3: a CROWD addressee with listener_anchor VISIBLE is valid at chunk time; a set op must not fail on it."""
    import pytest
    from muse_studio.core import preprod_director as D
    b = {"beat_id": "B035", "characters_present": ["CHAR_BRYCE"], "addressee": "CROWD", "listener_anchor": "VISIBLE"}
    D._set_fields(b, {}, {"characters": [{"id": "CHAR_BRYCE", "name": "Bryce"}]})
    b2 = {"beat_id": "B036", "characters_present": ["CHAR_BRYCE"], "addressee": "CHAR_ANDRE", "listener_anchor": "VISIBLE"}
    with pytest.raises(D.PatchError):
        D._set_fields(b2, {}, {"characters": [{"id": "CHAR_BRYCE", "name": "Bryce"}]})
