"""D33: a beat locked by a still keeps the staging it was directed to; once its source is edited that must be a HARD
finding (`world_rules.stale_lock_v1`) and `cli unlock-stale` is the only sanctioned way out. Offline: tmp_path only.

Fixture: the finished preprod project (7 beats), director pass on, every compiled shot bound to a still.
"""

import json
from pathlib import Path

import pytest

from muse_studio import cli
from muse_studio.core import director_wiring as dw
from muse_studio.core import preprod_review as rv
from muse_studio.core import stale_lock as sl
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.tests.test_preprod_review import _finished, _load
from muse_studio.tests.test_review_s1_v1 import _rules

EDIT = "Andre and Bryce circle each other slowly in the ring, gloves up."


def _compile(P, **kw):
    return ScreenplayCompiler.compile_project_dir(
        P, beats_path=P / "beats.json", audio_mode="native_drama", strict_bible=True, **kw)[2]


def _save_beats(P, beats):
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")


def _bind(P, manifest=None):
    """Bind every compiled shot to its own still file (`assets/keyframes/<shot id>.png`) by shot id."""
    manifest = manifest or _load(P, "shots_manifest.json")
    kf = P / "assets" / "keyframes"
    kf.mkdir(parents=True, exist_ok=True)
    index = {}
    for s in manifest["shots"]:
        path = kf / f"{s['shot_id']}.png"
        path.write_bytes(b"png-" + s["shot_id"].encode())
        index[s["shot_id"]] = str(path)
    (kf / "keyframes_index.json").write_text(json.dumps(index), encoding="utf-8")
    return index


def _project(tmp_path, flag=True):
    P = _finished(tmp_path)
    rules = {"director_pass": True}
    if flag is not None:
        rules["stale_lock_v1"] = flag
    _rules(P, **rules)
    _bind(P, _compile(P))
    return P


def _edit_beat(P, bid, text=EDIT):
    beats = _load(P, "beats.json")
    next(b for b in beats if b["beat_id"] == bid)["action_summary"] = text
    _save_beats(P, beats)


def _directed(P, bid):
    return next(b for b in dw.previous_directed(P) if b["beat_id"] == bid)


def _rows(P):
    """Locked stale beats (what compile / review report)."""
    return sl.compile_rows(P)


def _all_stale(P):
    """Every source beat the directed copy no longer matches, locked or not."""
    return sl.check(P, _load(P, "beats.json"))


# ------------------------------------------------------------------------------------------------ detection
def test_a_fresh_compile_of_a_bound_film_flags_nothing(tmp_path):
    P = _project(tmp_path)
    assert dw.frozen_beat_ids(P, _load(P, "beats.json"))           # the fixture really is locked
    assert _rows(P) == []
    _compile(P)                                                     # a resumed compile changes nothing either
    assert _rows(P) == []


def test_an_edit_after_the_still_binding_is_found_and_the_old_staging_stays(tmp_path):
    P = _project(tmp_path)
    before = _directed(P, "B003")["action_summary"]
    _edit_beat(P, "B003")
    _compile(P)                                                     # compile "succeeds" and keeps the old staging
    assert _directed(P, "B003")["action_summary"] == before != EDIT
    (row,) = _rows(P)
    assert row["beat_id"] == "B003" and row["fields"] == ["action_summary"] and "still bound" in row["why"]


def test_the_directors_own_changes_and_a_red_restage_are_not_an_edit(tmp_path):
    P = _project(tmp_path)
    directed = _directed(P, "B003")
    src = next(b for b in _load(P, "beats.json") if b["beat_id"] == "B003")
    dressed = {**directed, "order": 99, "generability": {"level": "GREEN"},
               "director_pass": {"adjusted": [{"field": "framing", "before": src.get("framing"), "after": "Close-up"}]},
               "framing": "Close-up", "lens_mm": 85}
    assert sl.changed_fields(dressed, src) == []
    restaged = {**directed, "action_summary": "restaged", "restage_note": "n",
                "restage_from": [{"action_summary": src["action_summary"], "opening_state": src.get("opening_state"),
                                  "framing": src.get("framing"), "staging": src.get("staging")}]}
    assert sl.changed_fields(restaged, src) == []
    assert sl.changed_fields({**directed, "action_summary": "other"}, src) == ["action_summary"]


def test_an_unlocked_edited_beat_is_rebuilt_not_resumed(tmp_path):
    P = _project(tmp_path)
    (P / "assets" / "keyframes" / "keyframes_index.json").unlink()   # nothing is bound any more
    (P / "assets" / "keyframes" / "S001.png").unlink()
    for f in (P / "assets" / "keyframes").glob("*.png"):
        f.unlink()
    _edit_beat(P, "B003")
    _compile(P)                                                     # source changed: rebuilt (always was)
    assert _directed(P, "B003")["action_summary"] == EDIT


def test_a_fresh_directed_file_that_keeps_an_unlocked_beat_is_rebuilt(tmp_path):
    P = _project(tmp_path)
    doc = _load(P, dw.DIRECTED_NAME)
    next(b for b in doc["beats"] if b["beat_id"] == "B003")["action_summary"] = "old staging"
    (P / dw.DIRECTED_NAME).write_text(json.dumps(doc), encoding="utf-8")   # fresh by hash, but B003 is out of date
    shutil_index = P / "assets" / "keyframes" / "keyframes_index.json"
    shutil_index.write_text("{}", encoding="utf-8")                  # B003 is not locked
    for f in (P / "assets" / "keyframes").glob("*.png"):
        f.unlink()
    assert sl.outdated(P, _load(P, "story_bible.json"), _load(P, "beats.json")) == ["B003"]
    _compile(P)
    assert _directed(P, "B003")["action_summary"] == next(
        b for b in _load(P, "beats.json") if b["beat_id"] == "B003")["action_summary"]


# ------------------------------------------------------------------------------------------------ the gates
def test_preflight_compile_and_review_all_report_it_hard(tmp_path, capsys):
    P = _project(tmp_path)
    _edit_beat(P, "B003")
    assert cli.main(["compile", str(P), "--beats", str(P / "beats.json")]) == 6
    err = capsys.readouterr().err
    assert "HARD STALE_LOCKED_BEAT" in err and "B003" in err and "unlock-stale" in err
    errors, _ = dw.preflight_items(P, _load(P, "story_bible.json"))
    assert [e["shot_id"] for e in errors] == ["STALE_LOCKED_BEAT"] and "B003" in errors[0]["error"]
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN and rep["keyframes_blocked"]
    hard = [f for f in rep["findings"] if f["class"] == "STALE_LOCKED_BEAT"]
    assert [(f["beat_id"], f["severity"], f["status"]) for f in hard] == [("B003", "HARD", "open")]
    assert "unlock-stale" in hard[0]["finding"] if "finding" in hard[0] else "unlock-stale" in hard[0]["text"]


def test_a_review_that_patches_a_locked_beat_reports_the_lock(tmp_path):
    P = _project(tmp_path)
    beats = _load(P, "beats.json")
    next(b for b in beats if b["beat_id"] == "B003")["action_summary"] = EDIT   # what a fix round would write
    _save_beats(P, beats)
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN
    assert any(f["class"] == "STALE_LOCKED_BEAT" and f["beat_id"] == "B003" for f in rep["findings"])


def test_a_clean_locked_film_passes_every_gate(tmp_path, capsys):
    P = _project(tmp_path)
    assert cli.main(["compile", str(P), "--beats", str(P / "beats.json")]) == 0
    errors, _ = dw.preflight_items(P, _load(P, "story_bible.json"))
    assert not [e for e in errors if e["shot_id"] == "STALE_LOCKED_BEAT"]
    _, rep = rv.review_gate(P, code_only=True)
    assert not [f for f in rep.get("findings", []) if f["class"] == "STALE_LOCKED_BEAT"]


@pytest.mark.parametrize("flag", [None, False])
def test_flag_off_nothing_changes(tmp_path, capsys, flag):
    P = _project(tmp_path, flag=flag)
    _edit_beat(P, "B003")
    assert cli.main(["compile", str(P), "--beats", str(P / "beats.json")]) == 0   # silent, as before
    assert "STALE_LOCKED_BEAT" not in capsys.readouterr().err
    errors, _ = dw.preflight_items(P, _load(P, "story_bible.json"))
    assert not [e for e in errors if "STALE" in e["shot_id"]]
    _, rep = rv.review_gate(P, code_only=True)
    assert not [f for f in rep.get("findings", []) if f["class"] == "STALE_LOCKED_BEAT"]
    assert rep["checks_version"] == rv.CHECKS_VERSION
    with pytest.raises(ValueError, match="stale_lock_v1"):
        sl.unlock(P)


# ------------------------------------------------------------------------------------------------ unlock
def _kf(P):
    return P / "assets" / "keyframes"


def _index(P):
    return json.loads((_kf(P) / "keyframes_index.json").read_text(encoding="utf-8"))


def _shot_of(P, bid):
    return next(s for s in _load(P, "shots_manifest.json")["shots"] if s["beat_id"] == bid)


def test_unlock_is_a_dry_run_until_applied(tmp_path, capsys):
    P = _project(tmp_path)
    _edit_beat(P, "B003")
    _compile(P)
    index = _index(P)
    assert cli.main(["unlock-stale", str(P)]) == 1                   # stale beats exist, nothing written
    assert "would unlock B003" in capsys.readouterr().out
    assert _index(P) == index and not (P / "assets" / sl.ARCHIVE_DIR).exists()


def test_unlock_apply_frees_exactly_the_stale_beats_and_nothing_is_deleted(tmp_path, capsys):
    P = _project(tmp_path)
    _edit_beat(P, "B003")
    _edit_beat(P, "B005", "Bryce lowers his gloves and steps back from the ropes.")
    _compile(P)
    sid3, sid5 = _shot_of(P, "B003")["shot_id"], _shot_of(P, "B005")["shot_id"]
    other = {k: v for k, v in _index(P).items() if k not in (sid3, sid5)}
    still3 = Path(_index(P)[sid3])
    assert cli.main(["unlock-stale", str(P), "--apply", "--beats", "B003"]) == 0
    assert "unlocked B003" in capsys.readouterr().out
    index = _index(P)
    assert sid3 not in index and sid5 in index                       # only B003 was named
    assert {k: v for k, v in index.items() if k not in (sid5,)} == other
    assert not still3.exists()                                       # moved out of assets/keyframes ...
    moved = list((P / "assets" / sl.ARCHIVE_DIR).rglob(still3.name))
    assert len(moved) == 1 and moved[0].read_bytes() == b"png-" + sid3.encode()   # ... never deleted
    log = _load(P / "assets" / sl.ARCHIVE_DIR, sl.LOG_NAME)
    assert log[-1]["dropped_bindings"] == [sid3]
    assert (list((P / "assets" / sl.ARCHIVE_DIR).glob("*/keyframes_index.json")))   # the old index is kept too
    assert [(r["beat_id"], bool(r["why"])) for r in _all_stale(P)] == [("B003", False), ("B005", True)]
    assert [r["beat_id"] for r in _rows(P)] == ["B005"]              # B003 is unlocked (no still, no lock); B005 was not named


def test_after_unlock_a_compile_lands_the_edit_and_no_still_is_adopted_silently(tmp_path):
    P = _project(tmp_path)
    _edit_beat(P, "B003")
    _compile(P)
    sid = _shot_of(P, "B003")["shot_id"]
    assert not sl.unlock(P, apply=True)["blocked"]
    assert [(r["beat_id"], bool(r["why"])) for r in _all_stale(P)] == [("B003", False)]   # unlocked, directed copy out of date
    assert _rows(P) == []
    _compile(P)
    assert _directed(P, "B003")["action_summary"] == EDIT            # the edit landed
    assert _rows(P) == []
    assert sid not in _index(P)
    assert not list(_kf(P).glob(f"{sid}*")) and not list(_kf(P).glob("*B003*"))   # nothing the keyframe step could adopt
    shot = _shot_of(P, "B003")
    assert not (_kf(P) / f"{shot['keyframe_key']}.png").exists()
    assert dw.frozen_beat_ids(P, _load(P, "beats.json")).get("B003") is None      # the beat is free until redrawn


def test_a_beat_with_a_recorded_take_is_never_unlocked(tmp_path):
    P = _project(tmp_path)
    _edit_beat(P, "B003")
    _compile(P)
    sid = _shot_of(P, "B003")["shot_id"]
    (P / "qc_audit_report.json").write_text(json.dumps({"passed_clips": {sid: "x.mp4"}}), encoding="utf-8")
    index = _index(P)
    rep = sl.unlock(P, apply=True)
    assert rep["unlock"] == [] and "B003" in rep["blocked"] and "take" in rep["blocked"]["B003"]
    assert _index(P) == index and not (P / "assets" / sl.ARCHIVE_DIR).exists()


def test_an_unmappable_take_blocks_every_unlock(tmp_path):
    P = _project(tmp_path)
    _edit_beat(P, "B003")
    _compile(P)
    (P / "qc_audit_report.json").write_text(json.dumps({"passed_clips": {"UNKNOWN_SHOT": "x.mp4"}}), encoding="utf-8")
    rep = sl.unlock(P, apply=True)
    assert rep["unlock"] == [] and "B003" in rep["blocked"]


def test_a_shot_that_shared_the_dropped_key_keeps_its_own_binding(tmp_path):
    P = _project(tmp_path)
    man = _load(P, "shots_manifest.json")
    by_beat = {s["beat_id"]: s for s in man["shots"]}
    key = by_beat["B003"]["keyframe_key"]
    assert by_beat["B004"]["keyframe_key"] == key                   # the fixture shares one still by key (B001-B004, B006, B007)
    sharing = [s["shot_id"] for s in man["shots"] if s["keyframe_key"] == key and s["beat_id"] != "B003"]
    shared = _kf(P) / f"{key}.png"
    for f in _kf(P).glob("*.png"):
        f.unlink()
    shared.write_bytes(b"shared")
    (_kf(P) / "keyframes_index.json").write_text(json.dumps({key: str(shared)}), encoding="utf-8")
    _edit_beat(P, "B003")
    _compile(P)
    rep = sl.unlock(P, apply=True, beat_ids=["B003"])
    assert [r["beat_id"] for r in rep["unlock"]] == ["B003"]
    index = _index(P)
    assert key not in index
    for sid in sharing:                                              # every other sharer is bound by its own shot id now
        kept = Path(index[sid])
        assert kept.is_file() and kept.read_bytes() == b"shared" and kept != shared
    assert not shared.exists()                                       # nothing left under the name the planner adopts
    frozen = dw.frozen_beat_ids(P, _load(P, "beats.json"))
    assert "B004" in frozen and "B003" not in frozen                 # B004 stays locked, B003 is free


def test_unlock_refuses_without_the_flag_or_the_director_pass(tmp_path):
    P = _project(tmp_path, flag=False)
    with pytest.raises(ValueError, match="stale_lock_v1"):
        sl.unlock(P)
    _rules(P, stale_lock_v1=True, director_pass=False)
    with pytest.raises(ValueError, match="director_pass"):
        sl.unlock(P)


def test_unlock_of_a_clean_film_does_nothing(tmp_path):
    P = _project(tmp_path)
    index = _index(P)
    rep = sl.unlock(P, apply=True)
    assert rep["unlock"] == [] and rep["blocked"] == {} and not rep["applied"]
    assert _index(P) == index
    assert sl.unlock(P, beat_ids=["B001"])["not_stale"] == ["B001"]


# ------------------------------------------------------------------------------------------------ preprod finish
# the fixture's bible was rewritten by `_rules` (so finish needs force); the flag is passed like `--stale-lock-v1` would
_ON = {"force": True, "flag_overrides": {"stale_lock_v1": True}}


def _edit_answer(P):
    """Edit the first beat of the first chunk answer, as a re-run of a preprod agent would."""
    man = _load(P / "preprod", "manifest.json")
    ans = Path(man["chunks"][0]["answer"])
    doc = json.loads(ans.read_text(encoding="utf-8"))
    doc["beats"][0]["action_summary"] = EDIT
    ans.write_text(json.dumps(doc), encoding="utf-8")


def test_preprod_finish_exits_6_for_a_locked_stale_beat(tmp_path):
    from muse_studio.core import preprod as pp
    P = _project(tmp_path)
    _edit_answer(P)
    code, rep = pp.finish(P, **_ON)
    assert code == 6, rep
    (row,) = rep["stale_locked_beats"]
    assert row["beat_id"] == "B001" and row["fields"] == ["action_summary"] and "still bound" in row["why"]
    assert _directed(P, "B001")["action_summary"] != EDIT            # the old staging was kept, loudly


def test_preprod_finish_flag_off_is_unchanged(tmp_path):
    from muse_studio.core import preprod as pp
    P = _project(tmp_path, flag=None)
    _edit_answer(P)
    code, rep = pp.finish(P, force=True, flag_overrides={"stale_lock_v1": False})
    assert code == 0 and "stale_locked_beats" not in rep


def test_preprod_finish_after_unlock_lands_the_edit(tmp_path):
    from muse_studio.core import preprod as pp
    P = _project(tmp_path)
    _edit_answer(P)
    assert pp.finish(P, **_ON)[0] == 6
    assert not sl.unlock(P, apply=True)["blocked"]
    code, rep = pp.finish(P, **_ON)
    assert code == 0, rep
    assert _directed(P, "B001")["action_summary"] == EDIT


# ------------------------------------------------------------------------------------------------ Codex review fixes
def test_presence_widen_adding_a_partner_is_not_a_source_edit(tmp_path):
    P = _project(tmp_path)
    directed = _directed(P, "B003")
    src = next(b for b in _load(P, "beats.json") if b["beat_id"] == "B003")
    before = list(src.get("characters_present") or [])
    widened = {**directed, "characters_present": before + ["extra_partner"], "framing": "Medium Two-Shot",
               "director_pass": {"adjusted": [
                   {"field": "framing", "before": src.get("framing"), "after": "Medium Two-Shot"},
                   {"field": "characters_present", "before": before, "after": before + ["extra_partner"],
                    "reason": "presence_widen_v1: the partner joins the two-shot"}]}}
    assert sl.changed_fields(widened, src) == []
    only_cast = {**directed, "characters_present": before + ["extra_partner"],
                 "director_pass": {"adjusted": [{"field": "characters_present", "before": before,
                                                 "after": before + ["extra_partner"], "reason": "presence_widen_v1"}]}}
    assert sl.changed_fields(only_cast, src) == []
    edited = {**src, "characters_present": before + ["someone_else"]}   # a real cast edit still counts
    assert sl.changed_fields(only_cast, edited) == ["characters_present"]


def test_a_lens_only_source_edit_on_an_untouched_beat_is_found(tmp_path):
    P = _project(tmp_path)
    src = next(b for b in _load(P, "beats.json") if b["beat_id"] == "B003")
    directed = _directed(P, "B003")
    assert (directed.get("director_pass") or {}).get("adjusted") in (None, [])   # the pass did not touch this beat
    assert sl.changed_fields(directed, {**src, "lens_mm": 135}) == ["lens_mm"]


def test_a_failed_move_leaves_the_binding_and_the_stills_untouched(tmp_path, monkeypatch):
    from datetime import datetime

    class SameTick(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 14, 10, 14, 23, 288178)

    P = _project(tmp_path)
    _edit_beat(P, "B003")
    _compile(P)
    index, sid = _index(P), _shot_of(P, "B003")["shot_id"]
    still = Path(index[sid])
    sidecar = (_kf(P) / "keyframe_bindings.json").read_bytes() if (_kf(P) / "keyframe_bindings.json").is_file() else None

    real = sl.os.replace

    def boom(src, dst):   # only the still move fails (a viewer holds the file open); JSON writes go through
        if str(src).endswith(".png"):
            raise PermissionError("file in use")
        return real(src, dst)
    monkeypatch.setattr(sl, "datetime", SameTick)
    with monkeypatch.context() as ctx:
        ctx.setattr(sl.os, "replace", boom)
        with pytest.raises(PermissionError):
            sl.unlock(P, apply=True)
    root = P / "assets" / sl.ARCHIVE_DIR
    first, = [p for p in root.iterdir() if p.is_dir()]
    originals = {p: p.read_bytes() for p in first.rglob("*") if p.is_file()}
    assert originals
    assert _index(P) == index and still.is_file()                    # still bound, still there: retry is possible
    if sidecar is not None:
        assert (_kf(P) / "keyframe_bindings.json").read_bytes() == sidecar
    assert [r["beat_id"] for r in _rows(P)] == ["B003"]              # the beat is still reported as locked
    result = sl.unlock(P, apply=True)
    assert not result["blocked"] and result["applied"]
    assert {p: p.read_bytes() for p in first.rglob("*") if p.is_file()} == originals
    archived = Path(result["moved"][str(still.resolve())])
    assert archived.is_file() and archived.is_relative_to(root) and not archived.is_relative_to(first)
    assert _load(root, sl.LOG_NAME)[-1]["moved"] == result["moved"]
    assert sid not in _index(P) and not still.exists()


def test_unlock_dry_run_takes_no_lock_and_writes_nothing(tmp_path):
    from muse_studio.core.film_ledger_lock import LOCK_NAME
    P = _project(tmp_path)
    _edit_beat(P, "B003")
    _compile(P)
    lock = P / LOCK_NAME
    if lock.exists():
        lock.unlink()
    assert sl.unlock(P)["unlock"]
    assert not lock.exists()


def test_preprod_finish_keeps_the_flag_of_the_current_bible(tmp_path):
    from muse_studio.core import preprod as pp
    P = _project(tmp_path)
    _edit_answer(P)
    code, rep = pp.finish(P, force=True)                             # no flag override: the bible already says true
    assert code == 6, rep
    assert _load(P, "story_bible.json")["world_rules"]["stale_lock_v1"] is True


def test_preprod_finish_never_turns_the_flag_on(tmp_path):
    from muse_studio.core import preprod as pp
    P = _project(tmp_path, flag=None)
    _edit_answer(P)
    code, _ = pp.finish(P, force=True)
    assert code == 0 and "stale_lock_v1" not in _load(P, "story_bible.json")["world_rules"]
