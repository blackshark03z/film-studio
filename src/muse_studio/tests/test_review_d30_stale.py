"""D30: the review gate never replays lens answers (or a HARD verdict) asked about beats or a bible that have changed.

Found on farmer25_s3: after the beats were edited, `preprod review` kept reporting a HARD that was already fixed,
because the cached chapter views and lens answers were not keyed to the beats they came from. Offline: tmp_path only.
"""

import json

from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_preprod_review import _finished, _load, _write_lens_answers
from muse_studio.tests.test_review_s1_v1 import _answer, _lens_rows, _project, _row, _rules


def _save_beats(P, beats):
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")


def _edit_beat(P, idx=0, **kw):
    beats = _load(P, "beats.json")
    beats[idx].update(kw)
    _save_beats(P, beats)
    return beats[idx]


def _state(P):
    return json.loads((rv.review_dir(P) / "review_state.json").read_text(encoding="utf-8"))


def _answers(P):
    return sorted(p.name for p in (P / "preprod" / "answers").glob("review_*.json"))


def _two_chapters(tmp_path):
    P = _finished(tmp_path)
    beats = _load(P, "beats.json")
    for b in beats[4:]:
        b["chapter_id"] = "CH02"
    _save_beats(P, beats)
    _rules(P, review_s1_v1=True)
    rv.review_prepare(P)
    return P


# ------------------------------------------------------------------------------------------------ the s3 case
def test_a_hard_that_was_fixed_upstream_is_not_replayed_from_cached_answers(tmp_path):
    P = _project(tmp_path)
    _answer(P, _row(P))                                   # S1-class finding, no patch: blocks
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_OPEN and rep["summary"]["hard_open"] == 1
    _edit_beat(P, 0, opening_state="Andre stands by the ropes in noon light, hands at his sides.")   # fixed upstream
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING, rep["summary"]   # re-ask; never the cached verdict
    assert not [f for f in rep.get("findings", []) if f["source"] in rv.LENSES]   # no cached lens verdict
    assert rep.get("summary", {}).get("hard_open", 0) == 0
    assert rep["stale_lens"]["chapters"] == ["CH01"] and rep["stale_lens"]["set_aside"]
    assert rv.keyframes_block(P)                          # waiting for answers still blocks keyframes


def test_stale_answers_are_moved_aside_and_tasks_rewritten(tmp_path):
    P = _project(tmp_path)
    _answer(P, _row(P))
    ch = _load(P, "beats.json")[0]["chapter_id"]
    before = _state(P)["chapter_hashes"][ch]
    _edit_beat(P, 1, action_summary="Bryce circles the ring slowly.")
    rv.review_gate(P)
    assert not _answers(P)
    moved = sorted(p.name for p in (P / "preprod" / "answers" / rv.STALE_DIR).glob("*.json"))
    assert len(moved) == 3 and all(n.startswith("review_") for n in moved)
    assert _state(P)["chapter_hashes"][ch] != before
    view = (rv.review_dir(P) / f"{ch}_view.md").read_text(encoding="utf-8")
    assert "Bryce circles the ring slowly." in view      # the view is rebuilt from the edited beats


def test_after_re_asking_the_new_answers_are_used(tmp_path):
    P = _project(tmp_path)
    _answer(P, _row(P))
    _edit_beat(P, 0, opening_state="Andre stands by the ropes in noon light.")
    assert rv.review_gate(P)[0] == rv.EXIT_REVIEW_WAITING
    _write_lens_answers(P)                                 # fresh, empty answers for the new beats
    code, rep = rv.review_gate(P)
    assert code == 0 and "stale_lens" not in rep, rep["summary"]
    assert rv.review_gate(P)[0] == 0


# ------------------------------------------------------------------------------------------------ scope
def test_only_the_edited_chapter_is_re_asked(tmp_path):
    P = _two_chapters(tmp_path)
    assert sorted(_state(P)["chapter_hashes"]) == ["CH01", "CH02"]
    _write_lens_answers(P)
    _edit_beat(P, 5, action_summary="Bryce turns away from the ring.")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING
    assert rep["stale_lens"]["chapters"] == ["CH02"]
    assert _answers(P) == sorted(f"review_{lens}_CH01.json" for lens in rv.LENSES)


def test_a_bible_change_makes_every_chapter_stale(tmp_path):
    P = _two_chapters(tmp_path)
    _write_lens_answers(P)
    bible = _load(P, "story_bible.json")
    bible["characters"][0]["look_verbatim"] = "a tan man in a red hoodie"
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING and sorted(rep["stale_lens"]["chapters"]) == ["CH01", "CH02"]
    assert not _answers(P)


def test_a_bible_field_no_view_shows_does_not_invalidate(tmp_path):
    P = _two_chapters(tmp_path)
    _write_lens_answers(P)
    bible = _load(P, "story_bible.json")
    bible["characters"][0]["turnaround_images"] = ["C:/x/turn.png"]
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    code, rep = rv.review_gate(P)
    assert code == 0 and "stale_lens" not in rep, rep["summary"]


# ------------------------------------------------------------------------------------------------ the gate's own writes
def test_the_gates_own_patch_does_not_make_its_answers_stale(tmp_path):
    P = _project(tmp_path)
    state = "Andre stands by the ropes in noon light, hands at his sides."
    _answer(P, _row(P, patch={"opening_state": state}))
    code, rep = rv.review_gate(P)
    assert code == 0 and "stale_lens" not in rep and _lens_rows(rep)[0]["status"] == "fixed"
    for code_only in (False, True, False):
        code, rep = rv.review_gate(P, code_only=code_only)
        assert code == 0 and "stale_lens" not in rep, rep["summary"]
    assert _answers(P)                                     # still in place


def test_a_code_only_run_never_clears_a_pending_lens_review(tmp_path):
    P = _project(tmp_path)
    _answer(P, _row(P))
    _edit_beat(P, 0, opening_state="Andre stands by the ropes in noon light.")
    for code_only in (True, True, False, True):
        code, rep = rv.review_gate(P, code_only=code_only)
        assert code == rv.EXIT_REVIEW_WAITING and rep["lens_pending"] and rep["keyframes_blocked"], (code_only, code)
        assert "lens review pending" in rv.keyframes_block(P)
    _write_lens_answers(P)
    code, rep = rv.review_gate(P)                          # the full run with fresh answers clears it
    assert code == 0 and "lens_pending" not in rep and not rv.keyframes_block(P)
    assert rv.review_gate(P, code_only=True)[0] == 0


# ------------------------------------------------------------------------------------------------ compatibility
def test_a_state_without_hashes_is_left_alone(tmp_path):
    P = _project(tmp_path)
    _answer(P, _row(P))
    path = rv.review_dir(P) / "review_state.json"
    legacy = _state(P)
    legacy.pop("chapter_hashes")
    legacy.pop("bible_hash")
    path.write_text(json.dumps(legacy), encoding="utf-8")
    _edit_beat(P, 0, opening_state="Andre stands by the ropes in noon light.")
    code, rep = rv.review_gate(P)
    assert "stale_lens" not in rep and _answers(P)         # no proof it is stale: behaviour as before D30
    assert code == rv.EXIT_REVIEW_OPEN                    # the cached HARD is still reported (flag on, legacy state)


def test_flag_off_still_re_asks_stale_answers(tmp_path):
    P = _project(tmp_path, flag=None)
    _answer(P, _row(P))
    _edit_beat(P, 0, opening_state="Andre stands by the ropes in noon light.")
    code, rep = rv.review_gate(P)
    assert code == rv.EXIT_REVIEW_WAITING and rep["stale_lens"]["chapters"]
