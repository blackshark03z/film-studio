"""ship2 WP-A (D70 render ceiling, D61 settled-AMBIGUOUS custody): fakes and tmp dirs only, no Muse, no network, never
the real ledger / jobs / broker DBs."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from film_pipeline.agentic import lane_ledger  # noqa: E402
from film_pipeline.agentic.lane_jobs import JobStore  # noqa: E402
# lane_intake binds read_ledger by name at import: import it before any test patches lane_ledger.read_ledger, or the
# patched lambda leaks into later test files (test_lane_stability_ship1 S5 failed only after this file).
from film_pipeline.agentic import lane_intake  # noqa: E402,F401
from test_s1_autopilot import World  # noqa: E402
import so5_scenario as S  # noqa: E402


# ---------------------------------------------------------------- D70: the paid-render ceiling
def _paid(shot, n, *, status="RESOLVED", why="RESULT_RECEIVED", batch="b"):
    return [{"shot_id": shot, "take_index": t, "batch_id": f"{batch}{t}", "status": status, "reason": why}
            for t in range(1, n + 1)]


def _ledger(monkeypatch, attempts):
    led = {"entries": [{"take_identity": {"shot_id": a["shot_id"], "shot_version": 1}, "attempts": [a]}
                       for a in attempts]}
    monkeypatch.setattr(lane_ledger, "read_ledger", lambda muse: led)


def _flag_on(w, **more):
    S.rules(w, {"lane_stability_v1": True, **more})
    if any(s.startswith("KF_") for s in w.stills):
        w.seed_reviewed_input()


def _sent(w, i):
    return [s["wave"] for s in w.sent if i in s["wave"]["ids"]]


def test_d70_a_still_stops_at_two_paid_renders_whatever_max_attempts_says(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1", "S2"), video=(), needs={}, max_attempts_per_shot=6)
    _flag_on(w)
    _ledger(monkeypatch, _paid("S1", 2) + _paid("S2", 1))
    w.go()
    st = w.state()["stills"]
    assert st["S1"]["status"] == "CAPPED" and st["S1"]["reason"].startswith("RENDER_CAP_REACHED: 2 paid renders, cap 2")
    assert not _sent(w, "S1") and _sent(w, "S2")


def test_s2_three_paid_rejections_cap_the_next_pick(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("KF_S1",), video=(), needs={}, run_id="r1",
              max_render_rounds=2, max_attempts_per_shot=6)
    _flag_on(w)
    cfg, error = AP._parse_spec(w.spec)
    assert not error
    state = AP._new_state("r1", cfg)
    state["stills"]["KF_S1"].update(aspect_redos=1, attempts=2, take_index=4)
    AP._write_json(w.film / "_autopilot" / "r1" / "autopilot_state.json", state)
    attempts = _paid("KF_S1", 3, why="RESULT_REJECTED")
    attempts += _paid("KF_S1", 1, why="FAILED_TERMINAL", batch="free")
    _ledger(monkeypatch, attempts)

    assert AP._paid_renders([{**a, "_shot": a["shot_id"]} for a in attempts], "KF_S1") == 3
    w.go()
    still = w.state()["stills"]["KF_S1"]
    assert (still["status"], still["reason"]) == ("CAPPED", "RENDER_CAP_REACHED: 3 paid renders, cap 3")
    assert not _sent(w, "KF_S1")


def test_d70_raising_max_attempts_never_raises_the_paid_ceiling_only_max_render_rounds_does(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1", "S2"), video=(), needs={}, max_attempts_per_shot=99, max_render_rounds=3)
    _flag_on(w)
    _ledger(monkeypatch, _paid("S1", 2) + _paid("S2", 3))
    w.go()
    assert _sent(w, "S1")                                    # 3 rounds: a third paid render is allowed
    assert w.state()["stills"]["S2"]["status"] == "CAPPED"   # 3 paid = 3 rounds, however many attempts are left


def test_d70_max_render_rounds_is_validated():
    base = {"film_root": "x", "muse_film": "x", "muse_tag": "t", "python": "p", "accounts": ["A"], "stills": ["S1"],
            "video": [], "needs": {}, "max_sends": 5}
    cfg, why = AP._parse_spec({**base})
    assert not why and cfg["max_render_rounds"] == 2
    assert AP._parse_spec({**base, "max_render_rounds": 0})[1]


def test_d70_each_video_item_has_its_own_ceiling_from_its_takes(tmp_path, monkeypatch):
    # takes policy: GREEN = 1 take per round (ceiling 2), UNKNOWN = 3 (ceiling 6): same paid count, different verdict
    w = World(tmp_path, stills=(), video=("V1", "V3"), needs={}, wave_size=3)
    S.rate(w, {"V1": ("GREEN", 1, ""), "V3": ("UNKNOWN", 3, "")})
    S.rules(w, {"takes_policy_v1": True, "lane_stability_v1": True})
    _ledger(monkeypatch, _paid("V1", 2) + _paid("V3", 2))
    w.go()
    st = w.state()["video"]
    assert st["V1"]["status"] == "CAPPED" and st["V1"]["reason"].startswith("RENDER_CAP_REACHED: 2 paid renders, cap 2")
    assert not _sent(w, "V1") and _sent(w, "V3")


def test_d70_a_video_without_takes_policy_is_capped_at_rounds_times_its_slots(tmp_path, monkeypatch):
    w = World(tmp_path, stills=(), video=("V1", "V2"), needs={}, max_attempts_per_shot=6, variants=True)
    _flag_on(w)
    _ledger(monkeypatch, _paid("V1", 3) + _paid("V2", 2))   # 2 parallel slots x 2 rounds = 4; a round needs 2 free
    w.go()
    st = w.state()["video"]
    assert st["V1"]["status"] == "CAPPED" and not _sent(w, "V1")
    assert _sent(w, "V2")


def test_d70_a_requeue_and_a_new_run_id_cannot_send_past_the_ceiling(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=(), needs={}, max_attempts_per_shot=6, run_id="r1")
    _flag_on(w)
    _ledger(monkeypatch, _paid("S1", 2))
    w.go()
    assert w.state()["stills"]["S1"]["status"] == "CAPPED"
    w.spec_path.write_text(json.dumps(w.spec), encoding="utf-8")
    out, rc = AP.requeue(w.spec_path, ["S1"], "design fixed")
    assert rc == 0, out
    w.go()
    assert not _sent(w, "S1") and w.state()["stills"]["S1"]["status"] == "CAPPED"
    w.spec["run_id"] = "r2"
    w.go(run_id="r2")
    assert not _sent(w, "S1")


def test_d70_unpaid_failures_and_outage_refunds_never_count_toward_the_ceiling(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=(), needs={}, max_attempts_per_shot=6)
    _flag_on(w)
    unpaid = (_paid("S1", 1) + _paid("S1", 3, status="RESOLVED", why="NOT_SENT", batch="n")
              + _paid("S1", 3, status="FAILED_TERMINAL", why="RECEIPT_EXPLICIT_FAILURE", batch="f"))
    _ledger(monkeypatch, unpaid)
    assert AP._paid_renders([{**a, "_shot": a["shot_id"]} for a in unpaid], "S1") == 1
    w.go()
    assert _sent(w, "S1")   # 1 paid of 2: one more round is allowed


def test_d70_an_unreadable_ledger_stops_and_sends_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=("V1",), needs={"V1": ["S1"]})
    _flag_on(w)

    def boom(muse):
        raise lane_ledger.LedgerError("corrupt")
    monkeypatch.setattr(lane_ledger, "read_ledger", boom)
    out, _ = w.go()
    assert out["code"] == "STOP_HELD" and not w.sent


def test_d70_the_ceiling_is_rounds_times_the_items_own_takes(tmp_path):
    ctx = SimpleNamespace(cfg={"max_render_rounds": 2, "variants": False, "retry_variants": False}, takes_on=False,
                          spec_on=True, st={"video": {"V": {}}, "stills": {"S": {"aspect_redos": 3}}},
                          video={"V": {"rejected": []}})
    ctx._item_takes = lambda kind, i: AP.Ctx._item_takes(ctx, kind, i)
    assert AP.Ctx._render_ceiling(ctx, "video", "V") == 4      # SPEC_TAKES makes every shot two takes a round
    assert AP.Ctx._render_ceiling(ctx, "stills", "S") == 2 + 1  # one technical aspect redo is outside the cap, no more


# ---------------------------------------------------------------- D61: settled AMBIGUOUS custody
def test_s2_d4_cli_reject_requeues_or_caps_and_records_signed_evidence(tmp_path, monkeypatch, capsys):
    from film_pipeline.cli import main

    w = World(tmp_path, stills=("CHAR_A", "CHAR_B"), video=("V1",), needs={}, run_id="r1",
              max_render_rounds=2, variants=False)
    _flag_on(w)
    cfg, error = AP._parse_spec(w.spec)
    assert not error
    state = AP._new_state("r1", cfg)
    state["stills"]["CHAR_A"].update(status="FLAGGED", take_index=2, aspect_redos=1, attempts=1)
    state["stills"]["CHAR_B"].update(status="FLAGGED", take_index=2, attempts=2)
    state["video"]["V1"].update(status="FLAGGED", take_corrections={"earlier": "Keep prior context"})
    run = w.film / "_autopilot" / "r1"
    AP._write_json(run / "autopilot_state.json", state)
    AP._write_json(w.spec_path, w.spec)
    take = w.film / "takes" / "CHAR_A_v1_t4.png"
    take.parent.mkdir()
    take.touch()
    _ledger(monkeypatch, _paid("CHAR_A", 2) + _paid("CHAR_B", 2))
    why = "Keep the wardrobe consistent"
    assert main(["lane", "autopilot", "--spec", str(w.spec_path), "--reject", "CHAR_A,CHAR_B",
                 "--reject", "V1", "--why", why]) == 0
    assert json.loads(capsys.readouterr().out)["code"] == "REJECTED"
    state = w.state()
    a, b = state["stills"]["CHAR_A"], state["stills"]["CHAR_B"]
    assert (a["status"], a["redo"], a["take_index"], a["attempts"]) == ("PENDING", True, 5, 1)
    assert a["correction"] == f"Review reject fix: {why}" and not a["pending"]
    assert b["status"] == "CAPPED" and b["reason"] == f"RENDER_CAP_AFTER_REJECT:{why}" and not b["pending"]
    video = state["video"]["V1"]
    assert video["status"] == "PENDING" and video["rejected"]
    assert video["take_corrections"] == {"earlier": "Keep prior context", "agent_review": f"Review reject fix: {why}"}
    approvals = run / "approvals.jsonl"
    rows = [json.loads(line) for line in approvals.read_text(encoding="utf-8").splitlines()]
    assert [(r["id"], r["kind"]) for r in rows] == [("CHAR_A", "still"), ("CHAR_B", "still"), ("V1", "take")]
    assert all(r["verdict"] == "REJECT" and r["why"] == why and r["signed"] == AP.AGENT_SIGNED and r["at"] for r in rows)
    assert AP.Ctx._approval_rows(SimpleNamespace(_approvals=lambda: approvals)) == []


def test_s2_d4_reject_allows_a_correction_at_the_attempt_limit_with_paid_room(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("CHAR_A", "KF_S1"), video=(), needs={}, run_id="r1", max_attempts_per_shot=1)
    _flag_on(w)
    w.still_script["CHAR_A"] = ["NOT_RUN", "PASS"]
    assert w.go()[0]["code"] == "STOP_DESIGN_REVIEW"
    _ledger(monkeypatch, _paid("CHAR_A", 1))
    out, rc = AP.reject(w.spec_path, ["CHAR_A"], "Correct wardrobe")
    assert (out["code"], rc) == ("REJECTED", 0)
    out, rc = w.go()
    assert (out["code"], rc) == ("DONE", 0)
    assert [row["wave"]["ids"] for row in w.sent] == [["CHAR_A"], ["CHAR_A"], ["KF_S1"]]
    assert w.state()["stills"]["CHAR_A"]["take_index"] == 2


@pytest.mark.parametrize("other,why,ledger_error,expected", [
    ("PASS", "review", False, ("NOT_FLAGGED", 2)),
    ("PENDING", "review", False, ("NOT_FLAGGED", 2)),
    ("CAPPED", "review", False, ("NOT_FLAGGED", 2)),
    ("FLAGGED", "  ", False, ("USAGE", 2)),
    ("FLAGGED", "review", True, ("LEDGER_UNREADABLE", 1)),
])
def test_s2_d4_reject_refusals_leave_all_items_unchanged(tmp_path, monkeypatch, other, why, ledger_error, expected):
    w = World(tmp_path, stills=("S1", "S2"), video=(), needs={}, run_id="r1")
    cfg, error = AP._parse_spec(w.spec)
    assert not error
    state = AP._new_state("r1", cfg)
    state["stills"]["S1"]["status"] = "FLAGGED"
    state["stills"]["S2"]["status"] = other
    run = w.film / "_autopilot" / "r1"
    AP._write_json(run / "autopilot_state.json", state)
    AP._write_json(w.spec_path, w.spec)
    if ledger_error:
        def bad_ledger(_):
            raise lane_ledger.LedgerError("corrupt")
        monkeypatch.setattr(lane_ledger, "read_ledger", bad_ledger)
    out, rc = AP.reject(w.spec_path, ["S1", "S2"], why)
    assert (out["code"], rc) == expected
    assert w.state() == state and not (run / "approvals.jsonl").exists()


@pytest.fixture
def design_world(tmp_path):
    w = World(tmp_path, stills=("ANCHOR_A", "ANCHOR_A__turn", "KF_S1"), video=(), needs={}, run_id="r1")
    _flag_on(w)
    path = w.muse / "design_stills.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    for item in doc["items"]:
        if item["shot_id"] == "ANCHOR_A":
            item["design_kind"] = "anchor"
        elif item["shot_id"] == "ANCHOR_A__turn":
            item["design_kind"] = "turnaround"
    AP._write_json(path, doc)
    return w


def test_s2_d4_turnaround_blocked_by_capped_anchor_allows_keyframes(design_world):
    w = design_world
    cfg, error = AP._parse_spec(w.spec)
    assert not error
    state = AP._new_state("r1", cfg)
    state["stills"]["ANCHOR_A"].update(status="CAPPED", reason="KF_CHECK_UNRESOLVED")
    AP._write_json(w.film / "_autopilot" / "r1" / "autopilot_state.json", state)

    out, _ = w.go()

    turn = w.state()["stills"]["ANCHOR_A__turn"]
    assert (turn["status"], turn["reason"]) == ("FLAGGED", "STILL_DEP_CAPPED:ANCHOR_A")
    assert out["code"] != "STOP_DESIGN_REVIEW"
    assert "DESIGN_INCOMPLETE ANCHOR_A,ANCHOR_A__turn" in w.attention()
    assert _sent(w, "KF_S1") and not _sent(w, "ANCHOR_A__turn")


def test_s2_d4_approving_flagged_anchor_requeues_its_waiting_turnaround(design_world):
    w = design_world
    w.still_script["ANCHOR_A"] = ["NOT_RUN"]
    assert w.go()[0]["code"] == "STOP_DESIGN_REVIEW"
    turn = w.state()["stills"]["ANCHOR_A__turn"]
    assert (turn["status"], turn["reason"]) == ("FLAGGED", "STILL_DEP_FLAGGED:ANCHOR_A")
    take, = (w.film / "stills").glob("ANCHOR_A_*.png")

    out, rc = AP.approve(w.spec_path, [f"ANCHOR_A={take}"], "Anchor matches approved design", muse_cmd=w.muse_cmd)

    assert (out["code"], rc) == ("APPROVED", 0)
    stills = w.state()["stills"]
    assert stills["ANCHOR_A"]["status"] == "PASS"
    turn = stills["ANCHOR_A__turn"]
    assert (turn["status"], turn["reason"], turn["pending"]) == ("PENDING", "REQUEUE:design dep approved", [])
    assert w.go()[0]["code"] == "DONE"
    assert [row["wave"]["ids"] for row in w.sent] == [["ANCHOR_A"], ["ANCHOR_A__turn"], ["KF_S1"]]


@pytest.mark.parametrize("legacy_flag", [False, True])
def test_s2_rejected_anchor_and_auto_promotion_release_turnaround(design_world, monkeypatch, legacy_flag):
    w = design_world
    w.still_script["ANCHOR_A"] = ["NOT_RUN", "PASS"]
    assert w.go()[0]["code"] == "STOP_DESIGN_REVIEW"
    turn = w.state()["stills"]["ANCHOR_A__turn"]
    assert (turn["status"], turn["reason"]) == ("FLAGGED", "STILL_DEP_FLAGGED:ANCHOR_A")
    _ledger(monkeypatch, _paid("ANCHOR_A", 1))

    out, rc = AP.reject(w.spec_path, ["ANCHOR_A"], "Correct wardrobe")

    assert (out["code"], rc) == ("REJECTED", 0)
    state = w.state()
    turn = state["stills"]["ANCHOR_A__turn"]
    assert (turn["status"], turn["reason"], turn["pending"]) == ("PENDING", "REQUEUE:design dep rejected", [])
    if legacy_flag:
        # A run stopped by the previous version can resume with the dependency flag still present.
        turn.update(status="FLAGGED", reason="STILL_DEP_FLAGGED:ANCHOR_A")
        AP._write_json(w.film / "_autopilot" / "r1" / "autopilot_state.json", state)

    assert w.go()[0]["code"] == "DONE"
    assert [row["wave"]["ids"] for row in w.sent] == [["ANCHOR_A"], ["ANCHOR_A"], ["ANCHOR_A__turn"], ["KF_S1"]]
    assert all(it["status"] == "PASS" for it in w.state()["stills"].values())


def test_s2_reject_at_cap_updates_the_turnaround_blocker(design_world, monkeypatch):
    w = design_world
    w.still_script["ANCHOR_A"] = ["NOT_RUN"]
    assert w.go()[0]["code"] == "STOP_DESIGN_REVIEW"
    _ledger(monkeypatch, _paid("ANCHOR_A", 2))

    out, rc = AP.reject(w.spec_path, ["ANCHOR_A"], "Correct wardrobe")

    assert (out["code"], rc) == ("REJECTED", 0)
    stills = w.state()["stills"]
    assert stills["ANCHOR_A"]["status"] == "CAPPED"
    turn = stills["ANCHOR_A__turn"]
    assert (turn["status"], turn["reason"]) == ("FLAGGED", "STILL_DEP_CAPPED:ANCHOR_A")
    assert w.go()[0]["code"] != "STOP_DESIGN_REVIEW"
    assert _sent(w, "KF_S1") and not _sent(w, "ANCHOR_A__turn")


def _fixture_sha(filename: str) -> str:
    return hashlib.sha256(filename.encode()).hexdigest()


def _world(tmp: Path, *, state="AMBIGUOUS", settled=1, children=(("AMBIGUOUS", ""),), reserved=False,
           attempts=(), zips=(), clips=()):
    jobs, brk, jdir = tmp / "jobs.sqlite3", tmp / "broker.sqlite3", tmp / "jobdir"
    jdir.mkdir()
    with JobStore(jobs).transaction() as con:
        con.execute("INSERT INTO jobs (job_key, job_dir, film_id, film_root, muse_film, wave_id, kind, account_id,"
                    " lease_key, epoch, muse_tag, quality, state, frozen_digest, job_dir_path, created_at, updated_at,"
                    " broker_settled) VALUES ('K', 'jd1', 'film', ?, ?, 'w', 'stills', 'a', 'L1', 1, 'tag', '', ?, '', ?,"
                    " '', '', ?)", (str(tmp / "film"), str(tmp / "muse"), state, str(jdir), settled))
        for n, (cs, sha) in enumerate(children):
            con.execute("INSERT INTO children (job_key, slot_id, child_key, shot_id, shot_version, take_index,"
                        " input_digest, request_id, state, clip_sha256, updated_at)"
                        " VALUES ('K', ?, ?, ?, 1, 1, '', '', ?, ?, '')", (f"slot-{n}", f"child-{n}", f"S{n}", cs, sha))
    con = sqlite3.connect(brk)
    con.execute("CREATE TABLE reservations (lease_key TEXT, state TEXT)")
    if reserved:
        con.execute("INSERT INTO reservations VALUES ('L1', 'RESERVED')")
    con.commit()
    con.close()
    for name, members in zips:
        with zipfile.ZipFile(jdir / name, "w") as z:
            for m in members:
                z.writestr(m, Path(m).name.encode())
    for rel in clips:
        f = jdir / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(f.name.encode())
    (tmp / "D").mkdir()
    return SimpleNamespace(_ledger_attempts=lambda: (list(attempts), ""),
                           cfg={"jobs_db": str(jobs), "broker_db": str(brk)}, D=tmp / "D", ws_on=False,
                           _job_children=None)


def _clear(ctx):
    return AP.Ctx._custody_default(ctx, "jd1", {"wave": "w", "slots": ["S0"]})


@pytest.mark.parametrize("state", ["AMBIGUOUS", "INCOMPLETE"])
def test_mixed_custody_allows_proven_rejected_bytes_only_in_the_archive(tmp_path, state):
    name = "PROP_PHONE__sheet.png"
    archive = "jd1_kf_result.zip"
    ctx = _world(tmp_path, state=state, children=(("REGISTERED", _fixture_sha("S0.png")), ("AMBIGUOUS", "")),
                 zips=[(archive, ["keyframes/S0.png", f"keyframes/{name}"])])
    assert _clear(ctx) == (False, "AMBIGUOUS_RESULT_UNREGISTERED")
    with JobStore(ctx.cfg["jobs_db"]).transaction() as con:
        con.execute("UPDATE children SET state = 'FAILED_TERMINAL', evidence = ? WHERE slot_id = 'slot-1'",
                    (json.dumps({"rejected_clip_sha256": _fixture_sha(name)}),))
    assert _clear(ctx) == (True, "")

    with zipfile.ZipFile(tmp_path / "jobdir" / archive, "a") as result:
        result.writestr(f"extra/{name}", name.encode())
    assert _clear(ctx) == (False, "AMBIGUOUS_RESULT_UNREGISTERED")

    with zipfile.ZipFile(tmp_path / "jobdir" / archive, "w") as result:
        result.writestr(f"keyframes/{name}", name.encode())
    verified = tmp_path / "jobdir" / "verified_clips"
    verified.mkdir()
    (verified / name).write_bytes(name.encode())
    assert _clear(ctx) == (False, "AMBIGUOUS_RESULT_UNREGISTERED")


@pytest.mark.parametrize("state,child", [("INCOMPLETE", "FAILED"), ("INCOMPLETE", "FAILED_TERMINAL"),
                                         ("INCOMPLETE", "AMBIGUOUS"), ("AMBIGUOUS", "AMBIGUOUS")])
def test_s2_d5_settled_mixed_job_allows_its_registered_media(tmp_path, state, child):
    ctx = _world(tmp_path, state=state,
                 children=((child, ""), ("REGISTERED", _fixture_sha("S0.png")),
                           ("REGISTERED", f" {_fixture_sha('S1.png').upper()} ")),
                 zips=[("jd1_kf_result.zip", ["S0.png", "output/S1.png", "S2_receipt.json"])],
                 clips=["BATCHES/verified_clips/S0.png"])
    assert _clear(ctx) == (True, "")


@pytest.mark.parametrize("state", ["AMBIGUOUS", "INCOMPLETE"])
@pytest.mark.parametrize("child,sha,zips,clips,expected", [
    ("FAILED", "", ["S2.png"], [], "AMBIGUOUS_RESULT_UNREGISTERED"),
    ("AMBIGUOUS", "sha", [], [], "AMBIGUOUS_RESULT_UNREGISTERED"),
    ("FAILED_TERMINAL", "sha", [], [], "AMBIGUOUS_RESULT_UNREGISTERED"),
    ("AMBIGUOUS", "", ["keyframes/S2/other.PNG"], [], "AMBIGUOUS_RESULT_UNREGISTERED"),
    ("FAILED", "", [], ["batch/verified_clips/nested/S2.mp4"], "AMBIGUOUS_RESULT_UNREGISTERED"),
    ("ADMITTED", "", [], [], "JOB_NOT_SETTLED"),
])
def test_s2_d5_mixed_job_holds_unregistered_media_or_unsettled_children(tmp_path, state, child, sha, zips, clips, expected):
    ctx = _world(tmp_path, state=state,
                 children=(("REGISTERED", _fixture_sha("S0.png")), ("REGISTERED", _fixture_sha("S1.png")), (child, sha)),
                 zips=[("jd1_result.zip", ["S0.png", "S1.png", *zips])], clips=clips)
    assert _clear(ctx) == (False, expected)


def test_s2_d5_incomplete_job_with_no_children_fails_closed(tmp_path):
    assert _clear(_world(tmp_path, state="INCOMPLETE", children=())) == (False, "CUSTODY_UNREADABLE:NoChildren")


@pytest.mark.parametrize("state", ["AMBIGUOUS", "INCOMPLETE"])
@pytest.mark.parametrize("other_bytes", [b"foreign clip", b"registered clip", b""])
def test_s2_d5_mixed_job_holds_extra_archive_media_under_a_foreign_name(tmp_path, state, other_bytes):
    sha = hashlib.sha256(b"registered clip").hexdigest()
    ctx = _world(tmp_path, state=state, children=(("REGISTERED", sha), ("AMBIGUOUS", "")))
    with zipfile.ZipFile(tmp_path / "jobdir" / "jd1_result.zip", "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("S0.mp4", b"registered clip")
        z.writestr("shot_02.mp4", other_bytes)

    assert _clear(ctx) == (False, "AMBIGUOUS_RESULT_UNREGISTERED")


def test_s2_d5_mixed_job_holds_duplicate_verified_clips(tmp_path):
    sha = _fixture_sha("S0.mp4")
    ctx = _world(tmp_path, children=(("REGISTERED", sha), ("AMBIGUOUS", "")),
                 clips=["verified_clips/S0.mp4", "batch/verified_clips/nested/S0.mp4"])

    assert _clear(ctx) == (False, "AMBIGUOUS_RESULT_UNREGISTERED")


def test_s2_d4_children_reasons_queries_logical_shot_id_in_jobs_db(tmp_path):
    ctx = _world(tmp_path, children=(("FAILED_TERMINAL", ""), ("FAILED_TERMINAL", "")))
    with JobStore(ctx.cfg["jobs_db"]).transaction() as con:
        con.execute("UPDATE children SET reason = ? WHERE shot_id = 'S0'", ("bad_aspect_ratio",))
        con.execute("UPDATE children SET reason = ? WHERE shot_id = 'S1'", ("other child",))

    assert AP.Ctx._children_reasons(ctx, "jd1", "S0") == ["bad_aspect_ratio"]
    assert AP.Ctx._children_reasons(ctx, "jd1", "slot-0") == []
    assert AP.Ctx._children_reasons(ctx, "other-job", "S0") == []


@pytest.mark.parametrize("stored_as_incomplete", [True, False])
def test_s2_d5_reconcile_consumes_a_settled_mixed_batch_without_waiting(tmp_path, monkeypatch, stored_as_incomplete):
    children = (("REGISTERED", _fixture_sha("S0.png")), ("REGISTERED", _fixture_sha("S1.png")), ("AMBIGUOUS", ""))
    state = "INCOMPLETE" if stored_as_incomplete else lane_intake._aggregate([s for s, _ in children])
    _world(tmp_path, state=state, children=children,
           zips=[("jd1_result.zip", ["S0.png", "S1.png"])])
    w = World(tmp_path, stills=("S0", "S1", "S2"), video=(), needs={}, wave_size=3)
    _flag_on(w)
    run = w.exec_wave

    def wave(wd):
        if w.sent:
            return run(wd)
        row = run(wd)
        job = w.film / "takes" / "jobs" / row["job_dir"]
        job.rename(job.with_name("jd1"))
        check = job.with_name("jd1") / "kf_check.json"
        kf = json.loads(check.read_text(encoding="utf-8"))
        kf["results"] = [r for r in kf["results"] if r["shot_id"] != "S2"]
        AP._write_json(check, kf)
        row.update(job_dir="jd1", custody_jobs=[{"job_dir": "jd1", "ids": wd["ids"], "settled": True}])
        return row

    w.exec_wave = wave
    real_clear = AP.Ctx._custody_default
    # The retry completes on the fake runner. Only the recovered job has real custody fixtures.
    def clear(self, jd, info):
        return real_clear(self, jd, info) if jd == "jd1" else (True, "")

    monkeypatch.setattr(AP.Ctx, "_custody_default", clear)
    out, rc = w.go(custody_check=None)
    assert (out["code"], rc) == ("DONE", 0)
    assert [row["wave"]["ids"] for row in w.sent] == [["S0", "S1", "S2"], ["S2"]]
    assert not w.clock.sleeps and not out["held"] and not w.lane_calls


def test_d61_a_settled_ambiguous_job_with_every_ledger_attempt_resolved_is_clear(tmp_path):
    ctx = _world(tmp_path, attempts=[{"batch_id": "jd1", "_shot": "S0", "status": "RESOLVED", "reason": "NOT_SENT"}],
                 zips=[("jd1_result.zip", ["receipt.json"])], clips=["verified_clips/S0_receipt.json"])
    assert _clear(ctx) == (True, "")


@pytest.mark.parametrize("kw", [
    {"children": (("AMBIGUOUS", "abc123"),)},                       # a child with a clip hash that is not REGISTERED
    {"clips": ["BATCHES/verified_clips/S0.mp4"]},                    # a verified clip on disk
    {"zips": [("jd1_result.zip", ["S0.mp4"])]},                      # a result zip that holds the clip
    {"zips": [("jd1_kf_result.zip", ["KF_S0.png"])]},                # a stills result zip
])
def test_d61_an_unregistered_delivered_result_is_not_clear(tmp_path, kw):
    assert _clear(_world(tmp_path, **kw)) == (False, "AMBIGUOUS_RESULT_UNREGISTERED")


def test_d61_a_corrupt_result_zip_is_not_clear(tmp_path):
    ctx = _world(tmp_path)
    (tmp_path / "jobdir" / "x_result.zip").write_bytes(b"not a zip")
    assert _clear(ctx) == (False, "AMBIGUOUS_RESULT_UNREGISTERED")


def test_d61_registered_child_with_a_clip_hash_does_not_block_a_registered_job(tmp_path):
    ctx = _world(tmp_path, state="REGISTERED", children=(("REGISTERED", "abc"),), clips=["verified_clips/S0.mp4"])
    assert _clear(ctx) == (True, "")   # only AMBIGUOUS jobs get the delivered-result check


@pytest.mark.parametrize("kw,expect", [
    ({"attempts": [{"batch_id": "jd1", "_shot": "S0", "status": "PENDING_SEND"}]}, "LEDGER_BLOCKING"),   # 5a9ea04152ca type
    ({"reserved": True}, "RESERVATION_OPEN"),                                                              # 64fc7573c672 type
    ({"settled": 0}, "UNSETTLED"),
    ({"state": "QUEUED"}, "JOB_NOT_SETTLED"),
])
def test_d61_the_other_holds_stay(tmp_path, kw, expect):
    assert _clear(_world(tmp_path, **kw)) == (False, expect)


def test_d61_a_custody_journal_hold_stays(tmp_path, monkeypatch):
    monkeypatch.setattr(AP, "_journal_holds", lambda *a, **k: True)
    assert _clear(_world(tmp_path)) == (False, "CUSTODY_JOURNAL")


def test_d61_pause_and_final_audit_share_one_predicate(tmp_path):
    seen = []

    def clear(jd, info):
        seen.append(jd)
        return (jd != "j2", "AMBIGUOUS_RESULT_UNREGISTERED")
    ctx = SimpleNamespace(st={"jobs": {"j1": {}, "j2": {}}, "current": None, "held": [], "stop": ""}, D=tmp_path,
                          custody_clear=clear, _inflight=lambda: False, stop=lambda *a, **k: seen.append("STOP"))
    ctx.custody_open = lambda: AP.Ctx.custody_open(ctx)
    (tmp_path / "autopilot_pause.json").write_text(json.dumps({"time": 1, "why": "t"}), encoding="utf-8")
    assert AP.Ctx.pause_if_safe(ctx) is False and "STOP" not in seen   # j2 holds the pause
    assert ctx.custody_open() == {"j2": "AMBIGUOUS_RESULT_UNREGISTERED"}
    clear2 = lambda jd, info: (True, "")   # noqa: E731
    ctx.custody_clear = clear2
    assert AP.Ctx.pause_if_safe(ctx) is True and "STOP" in seen


def test_d61_the_final_audit_reports_the_new_code_as_custody_open(tmp_path):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    w.custody = lambda jd, info: (False, "AMBIGUOUS_RESULT_UNREGISTERED")
    out, rc = w.go()
    assert out["code"] == "CUSTODY_OPEN" and rc == 1
    assert set(out["custody_why"].values()) == {"AMBIGUOUS_RESULT_UNREGISTERED"}


# ---------------------------------------------------------------- Codex round 1 fixes
def test_d70_build_stops_on_an_unreadable_ledger_even_for_a_stills_only_wave(tmp_path):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    _flag_on(w)
    ctx = AP.Ctx.__new__(AP.Ctx)
    # drive build() through a real run: the first (pick) read works, the second (build) read fails
    calls = {"n": 0}
    real = AP.Ctx._ledger_attempts

    def flaky(self):
        calls["n"] += 1
        return ([], "corrupt") if calls["n"] >= 2 else real(self)
    AP.Ctx._ledger_attempts = flaky
    try:
        out, _ = w.go()
    finally:
        AP.Ctx._ledger_attempts = real
    assert out["code"] == "STOP_HELD" and not w.sent


def test_d70_build_applies_the_ceiling_again_to_what_pick_let_through(tmp_path, monkeypatch):
    w = World(tmp_path, stills=("S1",), video=(), needs={})
    _flag_on(w)
    _ledger(monkeypatch, _paid("S1", 2))
    orig = AP.Ctx._render_cap
    seen = {"n": 0}

    def pick_blind(self, s, v):   # the first call (pick) lets everything through, as for an item added after the pick
        seen["n"] += 1
        return (s, v) if seen["n"] == 1 else orig(self, s, v)
    monkeypatch.setattr(AP.Ctx, "_render_cap", pick_blind)
    w.go()
    assert not _sent(w, "S1") and w.state()["stills"]["S1"]["status"] == "CAPPED"


def test_d70_a_takes_policy_shot_with_room_left_is_trimmed_not_capped(tmp_path, monkeypatch):
    w = World(tmp_path, stills=(), video=("V3",), needs={}, wave_size=3)
    S.rate(w, {"V3": ("UNKNOWN", 3, "")})
    S.rules(w, {"takes_policy_v1": True, "lane_stability_v1": True})
    S.logical_verdicts(w)
    _ledger(monkeypatch, _paid("V3", 4))   # ceiling 6: two renders left
    w.go()
    assert sum(len(x["takes"]) and sum(1 for _ in [0]) for x in S.video_sends(w) if "V3" in x["ids"]) == 2


def test_d70_spec_spare_does_not_raise_the_ceiling_of_an_amber_shot():
    ctx = SimpleNamespace(cfg={"max_render_rounds": 2, "variants": False, "retry_variants": True}, takes_on=True,
                          spec_on=True, st={"video": {"V": {"rejected": []}}, "stills": {}}, video={"V": {"rejected": []}},
                          rating=lambda i: ("AMBER", 1, ""), _beat_file=lambda f: {})
    ctx._item_takes = lambda kind, i: AP.Ctx._item_takes(ctx, kind, i)
    assert AP.Ctx._render_ceiling(ctx, "video", "V") == 2   # one take a round: no spare for AMBER


def test_d61_an_unreadable_job_dir_or_nested_verified_clip_is_not_clear(tmp_path, monkeypatch):
    assert _clear(_world(tmp_path, clips=["verified_clips/sub/S0.mp4"])) == (False, "AMBIGUOUS_RESULT_UNREGISTERED")
    t2 = tmp_path / "b"
    t2.mkdir()
    ctx = _world(t2)

    def deny(*a, **k):
        raise PermissionError("denied")
    monkeypatch.setattr(AP.os, "scandir", deny)
    ok, why = _clear(ctx)
    assert not ok and why.startswith("CUSTODY_UNREADABLE")
