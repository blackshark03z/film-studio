"""view_gate_v1 (default OFF): a codex_stills view is a reference only when approved, identity-checked and unchanged."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from muse_studio.core.keyframe_composer import KeyframeComposer as KC
from studio_face import view_gate as vg

CID = "CHAR_ANDRE"


def _world(tmp_path: Path):
    anchors = tmp_path / "anchors"
    (anchors / "views").mkdir(parents=True)
    (anchors / f"{CID}.png").write_bytes(b"anchor")
    return anchors, {"id": CID, "anchor_image": f"{CID}.png"}


def _view(anchors: Path, name: str, *, approval="approved by agent:tech-lead", check=None, sha=True, data=b"codex"):
    path = anchors / "views" / f"{CID}__{name}.png"
    path.write_bytes(data)
    prov_path = anchors / "views" / vg.PROVENANCE
    prov = json.loads(prov_path.read_text(encoding="utf-8")) if prov_path.is_file() else {}
    prov[path.stem] = {"source": "codex", "sha256": vg.sha256(path) if sha else "0" * 64, "approval": approval,
                       "check": check if check is not None else {"verdict": "PASS", "face": {"cos": 0.62}}}
    prov_path.write_text(json.dumps(prov), encoding="utf-8")
    return path


def test_flag_off_any_codex_view_is_a_ref(tmp_path):
    anchors, char = _world(tmp_path)
    (anchors / "views" / f"{CID}__profile.png").write_bytes(b"never checked")   # no provenance at all
    assert KC._resolve_character_ref(char, "profile", anchors).name == f"{CID}__profile.png"
    assert KC._resolve_character_ref(char, "profile", anchors, False).name == f"{CID}__profile.png"


@pytest.mark.parametrize("value", ["true", 1, "yes", None])
def test_only_json_true_turns_the_flag_on(value):
    assert not vg.enabled({"world_rules": {"view_gate_v1": value}})
    assert vg.enabled({"world_rules": {"view_gate_v1": True}})
    assert not vg.enabled({}) and not vg.enabled(None)


def test_a_pending_view_falls_back_to_the_anchor(tmp_path):
    anchors, char = _world(tmp_path)
    _view(anchors, "profile", approval="pending agent creative review")
    assert KC._resolve_character_ref(char, "profile", anchors, True) == anchors / f"{CID}.png"
    assert vg.check_view(anchors / "views" / f"{CID}__profile.png") == (False, "NOT_APPROVED")


def test_an_approved_checked_view_is_a_ref(tmp_path):
    anchors, char = _world(tmp_path)
    view = _view(anchors, "three_quarter_left")
    assert KC._resolve_character_ref(char, "three quarter", anchors, True) == view
    assert vg.check_view(view) == (True, "OK")


def test_a_file_changed_after_its_check_is_rejected(tmp_path):
    anchors, char = _world(tmp_path)
    view = _view(anchors, "profile")
    view.write_bytes(b"replaced after the check")
    assert vg.check_view(view) == (False, "SHA_MISMATCH")
    assert KC._resolve_character_ref(char, "profile", anchors, True) == anchors / f"{CID}.png"
    assert KC._resolve_character_ref(char, "profile", anchors, False) == view     # flag off: unchanged behaviour


@pytest.mark.parametrize("check,why", [
    ({"verdict": "FAIL"}, "CHECK_FAIL"),
    ({"verdict": "PASS", "face": {"cos": 0.30}}, "FACE_BELOW_MIN"),
    ({"verdict": "PASS"}, "FACE_BELOW_MIN"),
    ({}, "CHECK_MISSING"),
])
def test_a_failed_or_weak_identity_check_is_rejected(tmp_path, check, why):
    anchors, _ = _world(tmp_path)
    view = _view(anchors, "profile", check=check)
    assert vg.check_view(view) == (False, why)


def test_views_without_a_face_to_match_need_the_approval_only(tmp_path):
    anchors, _ = _world(tmp_path)
    assert vg.check_view(_view(anchors, "back", check={"verdict": "PASS_NO_FACE_CHECK"}))[0]
    assert vg.check_view(_view(anchors, "profile", check={"verdict": "INCONCLUSIVE"}))[0]
    assert not vg.check_view(_view(anchors, "full_body", approval="pending agent creative review",
                                   check={"verdict": "PASS_NO_FACE_CHECK"}))[0]


def test_no_provenance_entry_is_rejected(tmp_path):
    anchors, _ = _world(tmp_path)
    lone = anchors / "views" / f"{CID}__profile.png"
    lone.write_bytes(b"x")
    assert vg.check_view(lone) == (False, "NO_PROVENANCE")


def test_the_gate_leaves_bible_and_ref_pack_views_alone(tmp_path):
    anchors, char = _world(tmp_path)
    (anchors / f"{CID}__three_quarter.png").write_bytes(b"legacy")        # no provenance: the bible names it
    char["turnaround_images"] = {"three_quarter": f"{CID}__three_quarter.png"}
    assert KC._resolve_character_ref(char, "over-the-shoulder", anchors, True).name == f"{CID}__three_quarter.png"
    (anchors / f"{CID}__profile.png").write_bytes(b"v2")                  # ref_pack naming: not the codex folder
    assert KC._resolve_character_ref(char, "profile", anchors, True).name == f"{CID}__profile.png"


def test_approve_writes_the_approval_and_makes_the_view_a_ref(tmp_path):
    anchors, char = _world(tmp_path)
    view = _view(anchors, "profile", approval="pending agent creative review")
    assert not vg.is_ref_ok(view)
    assert vg.approve(anchors / "views", view.stem, "agent:tech-lead", "looked at the sheet") == (True, "OK")
    assert vg.is_ref_ok(view)
    entry = vg.load(anchors / "views")[view.stem]
    assert entry["approval"] == "approved by agent:tech-lead looked at the sheet" and entry["source"] == "codex"
    assert KC._resolve_character_ref(char, "profile", anchors, True) == view


def test_approve_refuses_a_changed_file_a_failed_check_or_an_unknown_view(tmp_path):
    anchors, _ = _world(tmp_path)
    changed = _view(anchors, "profile", approval="pending agent creative review")
    changed.write_bytes(b"changed")
    assert vg.approve(anchors / "views", changed.stem, "r") == (False, "SHA_MISMATCH")
    failed = _view(anchors, "three_quarter_left", approval="pending agent creative review", check={"verdict": "FAIL"})
    assert vg.approve(anchors / "views", failed.stem, "r") == (False, "CHECK_FAIL")
    assert vg.approve(anchors / "views", "CHAR_ANDRE__nope", "r") == (False, "NO_PROVENANCE")
    assert not vg.is_ref_ok(failed)


def test_the_planner_honours_the_flag(tmp_path):
    """End to end: the same project, a pending codex profile view -> flag OFF uses it, flag ON uses the anchor."""
    import copy

    import ref_pack_fixture as rf

    def refs(flag):
        proj = rf.make_project(tmp_path / ("on" if flag else "off"), rules={"view_gate_v1": True} if flag else {})
        bible = json.loads((proj / "story_bible.json").read_text(encoding="utf-8"))
        anchors = proj / "assets" / "anchors"
        (anchors / "views").mkdir(parents=True, exist_ok=True)
        for ch in bible["characters"]:
            v = anchors / "views" / f"{ch['id']}__profile.png"
            v.write_bytes(b"\x89PNG" + b"v" * 4000)
            (anchors / "views" / vg.PROVENANCE).write_text(json.dumps({v.stem: {
                "sha256": vg.sha256(v), "approval": "pending agent creative review",
                "check": {"verdict": "PASS", "face": {"cos": 0.7}}}}), encoding="utf-8")
        m = copy.deepcopy(rf.manifest())
        for shot in m["shots"]:
            shot["framing"] = "Profile Close-up"
        used = set()
        for it in KC.plan_missing_scene_keyframes(bible, m, proj):
            used |= {Path(r).name for r in it.reference_images}
        return used

    off, on = refs(False), refs(True)
    assert any("__profile.png" in n for n in off)                  # flag OFF: the unapproved view is still a ref
    assert not any("__profile.png" in n for n in on)


def test_a_codex_view_named_by_the_bible_is_gated_too(tmp_path):
    """Codex review: turnaround_images pointing into anchors/views must not bypass the gate."""
    anchors, char = _world(tmp_path)
    view = _view(anchors, "profile", approval="pending agent creative review")
    char["turnaround_images"] = {"profile": str(view)}                        # absolute path into the codex folder
    assert KC._resolve_character_ref(char, "profile", anchors, True) == anchors / f"{CID}.png"
    assert KC._resolve_character_ref(char, "profile", anchors, False) == view   # flag off: unchanged
    char["turnaround_images"] = {"profile": f"views/{CID}__profile.png"}        # relative spelling
    assert KC._resolve_character_ref(char, "profile", anchors, True) == anchors / f"{CID}.png"
    assert vg.approve(anchors / "views", view.stem, "agent:tech-lead")[0]
    assert KC._resolve_character_ref(char, "profile", anchors, True) == view
