"""WP SO5 (world_rules.takes_policy_v1 + wave_mix_v1): takes policy, wave mixing and the G-TAKES guard tests.

Fakes only (no Muse, no model, no account, no send). The flag-OFF golden (tests/fixtures/so5_flag_off_golden.json) was
captured at the commit before the change; see tests/so5_scenario.py."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import so5_scenario as S  # noqa: E402


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


@pytest.mark.parametrize("flags", S.OFF_FLAGS, ids=lambda f: json.dumps(f, sort_keys=True))
@pytest.mark.parametrize("name", sorted(S.SCENARIOS))
def test_flag_off_matches_the_golden(tmp_path, name, flags):
    golden = json.loads(S.GOLDEN.read_text(encoding="utf-8"))[name]
    assert S.run(name, tmp_path, flags) == golden


# == flag ON: the takes policy (pure module) =======================================================================
from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from film_pipeline.agentic import takes_policy as TP  # noqa: E402
from test_s1_autopilot import World  # noqa: E402
from test_wp1_scheduler import PullWorld  # noqa: E402


def test_flags_are_on_only_for_the_json_literal_true():
    for bad in (None, False, "true", 1, "yes", {}):
        assert not TP.enabled({"world_rules": {TP.FLAG: bad}})
    assert TP.enabled({"world_rules": {TP.FLAG: True}})
    assert not TP.mix_enabled({"world_rules": {TP.MIX_FLAG: True}})            # the sub-flag alone is OFF
    assert not TP.mix_enabled({"world_rules": {TP.FLAG: True, TP.MIX_FLAG: 1}})
    assert TP.mix_enabled({"world_rules": {TP.FLAG: True, TP.MIX_FLAG: True}})
    assert not TP.enabled([]) and not TP.enabled({"world_rules": []})


@pytest.mark.parametrize("level,dialogue,redo,n", [
    ("RED", True, True, 0), ("red", False, False, 0),
    ("GREEN", False, False, 1), ("GREEN", True, False, 2), ("GREEN", False, True, 2),
    ("AMBER", False, False, 1), ("AMBER", False, True, 1), ("AMBER", True, False, 2), ("AMBER", True, True, 2),
    ("UNKNOWN", False, False, 3), ("UNKNOWN", True, True, 3), ("", False, False, 1), ("", False, True, 2)])
def test_wanted_takes_table(level, dialogue, redo, n):
    assert TP.wanted(level, dialogue, redo) == n


def test_allocate_keeps_dialogue_then_unknown_then_redo_then_third_takes():
    want = [("G", 1, "GREEN", False), ("U", 3, "UNKNOWN", False), ("R", 2, "GREEN", False), ("D", 2, "AMBER", True)]
    assert TP.allocate(want, 99)[0] == {"G": 1, "U": 3, "R": 2, "D": 2}
    takes, dropped = TP.allocate(want, 2)
    assert takes == {"G": 1, "U": 2, "R": 1, "D": 2}
    assert dropped == [{"shot": "R", "take": 2, "rank": TP.RANK_REDO}, {"shot": "U", "take": 3, "rank": TP.RANK_THIRD}]
    assert TP.allocate(want, 0)[0] == {"G": 1, "U": 1, "R": 1, "D": 1}
    assert TP.allocate(want, -5)[0] == {"G": 1, "U": 1, "R": 1, "D": 1}


def test_pack_mixed_never_puts_two_takes_of_one_shot_in_a_wave():
    import random
    rnd = random.Random(5)
    for _ in range(400):
        size = rnd.randint(1, 6)
        order = [f"S{i}" for i in range(rnd.randint(1, 14))]
        takes = {s: rnd.choice((1, 1, 1, 2, 3)) for s in order}
        free = rnd.choice((None, 1, 2, 5, 9))
        w = TP.mixed_wave_count(takes, size, free)
        assert w >= max(takes.values()) and w * size >= sum(takes.values())
        waves = TP.pack_mixed(order, takes, w, size)
        assert len(waves) == w and all(len(x) <= size for x in waves)
        loads = [len(x) for x in waves]
        assert max(loads) - min(loads) <= 1
        for s in order:
            seen = [x[s] for x in waves if s in x]
            assert seen == list(range(1, takes[s] + 1)), (s, takes, waves)   # logical takes 1..n in wave order
        for x in waves:
            assert list(x) == [s for s in order if s in x]                     # pick order inside a wave
    with pytest.raises(ValueError):
        TP.pack_mixed(["A"], {"A": 3}, 2, 6)
    with pytest.raises(ValueError):
        TP.pack_mixed(["A", "B", "C"], {"A": 1, "B": 1, "C": 1}, 1, 2)
    assert TP.pack_mixed([], {}, 0, 6) == [] and TP.mixed_wave_count({}, 6) == 0


def test_chunk_multi_sends_one_wave_per_take_with_the_shots_that_have_it():
    assert TP.chunk_multi(["D", "U"], {"D": 2, "U": 3}, 6) == [[("U", "D"), ("U", "D"), ("U",)]]
    assert TP.chunk_multi(["A", "B", "C"], {"A": 2, "B": 2, "C": 2}, 2) == [[("A", "B"), ("A", "B")], [("C",), ("C",)]]


# == flag ON through the autopilot (fakes; G-TAKES) =================================================================
def _on_world(tmp, ratings, flags, pull=False, accounts=None, **kw):
    w = (PullWorld if pull else World)(tmp, stills=(), video=tuple(ratings), needs={}, **{"wave_size": 3, **kw})
    if accounts:
        w.spec.update(accounts=list(accounts))
    S.rate(w, ratings)
    S.rules(w, flags)
    return S.logical_verdicts(w)


def _by_round(sends):
    out = {}
    for x in sends:
        out.setdefault(x["round"], []).append(x)
    return out


def _attempts(sends, sid):
    """shot version -> waves that carried ``sid`` (one shot version = one attempt with all its takes)."""
    out = {}
    for x in sends:
        if sid in x["ids"]:
            out.setdefault(x["ver"], []).append(x)
    return out


def _check_takes(sends):
    """A wave holds an id once; per attempt (shot + shot version) the logical takes are 1..n, each in its own wave."""
    per = {}
    for x in sends:
        assert len(x["ids"]) == len(set(x["ids"])), x
        assert sorted(x["takes"]) == sorted(x["ids"]), x
        for i in x["ids"]:
            per.setdefault((i, x["ver"]), []).append((x["takes"][i], x["wave_id"]))
    for key, rows in per.items():
        assert sorted(t for t, _w in rows) == list(range(1, len(rows) + 1)), (key, rows)
        assert len({w for _t, w in rows}) == len(rows), (key, rows)
    return True


def _round0(sends):
    return [x for x in sends if x["round"] == sends[0]["round"]]


def _count(waves, sid):
    return sum(1 for x in waves if sid in x["ids"])


@pytest.mark.parametrize("pull", [False, True], ids=["feed", "pull_A3"])
@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
def test_g_takes_slice1_round0_is_18_renders_for_16_shots(tmp_path, flags, pull):
    doc = json.loads(S.SLICE.read_text(encoding="utf-8"))
    w = S.slice_world(tmp_path, flags, pull)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    sends = S.video_sends(w)
    r0 = _round0(sends)
    assert _check_takes(sends)
    assert sum(len(x["ids"]) for x in r0) == doc["spec_target"]["renders_round0"] == 18
    for s in doc["shots"]:
        n = _count(r0, s["id"])
        assert n == (2 if s["dialogue"] else 1), (s, n)
        if s["dialogue"]:   # S051 and S053: two takes, each in its own batch, both --parallel-take
            assert all(x["parallel"] for x in r0 if s["id"] in x["ids"])
    assert all(1 <= len(x["ids"]) <= 6 for x in r0)
    k = TP.mean_k([len(x["ids"]) for x in r0])
    assert TP.mean_k(doc["historical"]["batch_k"]) == 3.88
    if flags is S.MIX:
        assert k == 6.0 and len(r0) == 3 and "takes" in w.state()["wmeta"][r0[0]["wave_id"]]
    else:
        assert k == 3.6 and len(r0) == 5 and all("takes" not in m for m in w.state()["wmeta"].values())


def test_g_takes_dialogue_near_its_cap_keeps_two_takes_and_never_passes_the_cap(tmp_path):
    w = _on_world(tmp_path, {"V4": ("GREEN", 1, "Ra day.")}, S.ON, max_attempts_per_shot=2)
    w.video_script["V4"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), ("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    out, code = w.go()
    st = w.state()
    sends = S.video_sends(w)
    assert _check_takes(sends)
    att = _attempts(sends, "V4")
    assert len(att) == 2 and all(len(v) == 2 for v in att.values())        # 2 takes at attempt 1 and at the cap
    assert st["video"]["V4"]["attempts"] == 2 and st["video"]["V4"]["status"] != "PASS"
    assert out["code"] != "DONE"


def test_g_takes_a_short_send_budget_keeps_the_dialogue_twin_first_and_logs_the_drops(tmp_path):
    ratings = {"V1": ("GREEN", 1, ""), "V3": ("UNKNOWN", 3, ""), "V4": ("GREEN", 1, "Ra day.")}
    w = _on_world(tmp_path, ratings, S.ON, max_sends=4)
    w.go()
    r0 = _round0(S.video_sends(w))
    assert {i: _count(r0, i) for i in ratings} == {"V1": 1, "V3": 1, "V4": 2}
    rows = [json.loads(x) for x in (w.film / "_autopilot" / "r1" / "takes_dropped.jsonl").read_text(
        encoding="utf-8").splitlines()]
    assert [(r["shot"], r["take"]) for r in rows if r["round"] == 0] == [("V3", 2), ("V3", 3)]
    assert w.state()["sends"] <= 4


def test_g_takes_variant_daily_cap_zero_sends_every_shot_once(tmp_path):
    ratings = {"V3": ("UNKNOWN", 3, ""), "V4": ("GREEN", 1, "Ra day.")}
    w = _on_world(tmp_path, ratings, S.MIX, variant_daily_cap=0)
    w.go()
    r0 = _round0(S.video_sends(w))
    assert {i: _count(r0, i) for i in ratings} == {"V3": 1, "V4": 1}


@pytest.mark.parametrize("case", ["feed_on", "feed_mix", "pull_on", "pull_mix", "pull_one_account_on",
                                  "pull_one_account_mix"])
def test_g_takes_unknown_needs_three_waves_and_gets_them(tmp_path, case):
    pull = case.startswith("pull")
    w = _on_world(tmp_path, {"V1": ("GREEN", 1, ""), "V3": ("UNKNOWN", 3, ""), "V5": ("GREEN", 1, "")},
                  S.MIX if case.endswith("mix") else S.ON, pull=pull, accounts=["A"] if "one_account" in case else None)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    sends = S.video_sends(w)
    assert _check_takes(sends)
    v3 = [x for x in _round0(sends) if "V3" in x["ids"]]
    assert len(v3) == 3 and sorted(x["takes"]["V3"] for x in v3) == [1, 2, 3]
    assert len({x["take"] for x in v3}) == 3 and all(x["parallel"] for x in v3)
    assert w.state()["video"]["V3"]["attempts"] == 1                       # the twins are not attempts


@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
@pytest.mark.parametrize("name", ["feed_variants", "pull_retry", "ws_spec", "pull_variants"])
def test_g_takes_amber_gets_one_take_per_attempt_and_no_spare(tmp_path, monkeypatch, name, flags):
    w = S.logical_verdicts(S.make(name, tmp_path, monkeypatch, flags))
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    sends = S.video_sends(w)
    assert _check_takes(sends)
    st = w.state()
    for sid in ("V2", "V6"):   # AMBER; V6 is also rejected once (a redo stays 1 take)
        att = _attempts(sends, sid)
        assert {len(v) for v in att.values()} == {1}, (sid, att)
        assert len(att) == st["video"][sid]["attempts"] == (2 if sid == "V6" else 1)
    assert [len(v) for v in _attempts(sends, "V4").values()] == [2]
    assert [len(v) for v in _attempts(sends, "V3").values()] == [3]
    assert [len(v) for v in _attempts(sends, "V5").values()] == [1, 2]    # GREEN 1, then its redo 2


@pytest.mark.parametrize("name", sorted(S.SCENARIOS))
def test_g_takes_mixed_waves_never_hold_two_takes_of_one_shot(tmp_path, monkeypatch, name):
    w = S.logical_verdicts(S.make(name, tmp_path, monkeypatch, S.MIX))
    out, code = w.go()
    sends = S.video_sends(w)
    assert out["code"] in ("DONE", "STOP_BUDGET"), out
    assert _check_takes(sends)
    st = w.state()
    for x in sends:
        meta = st["wmeta"][x["wave_id"]]
        if "takes" not in meta:   # only a spec spare (take 2 of a single-take shot) is not a mixed wave
            assert meta["take"] == 2 and x["parallel"] and x["take"] == 2, meta
            continue
        if any(len(_attempts(sends, i)[x["ver"]]) > 1 for i in x["ids"]):   # a shot version sent twice: D25 opt-in
            assert x["parallel"], x


def test_g_takes_red_is_never_sent(tmp_path):
    w = _on_world(tmp_path, {"V1": ("GREEN", 1, ""), "V2": ("RED", 0, "")}, S.MIX)
    w.go()
    assert all("V2" not in x["ids"] for x in S.video_sends(w))


# -- twin-win metric (the variant_pass fix) -------------------------------------------------------------------------
def _clips(w, canon_take):
    """Each video wave leaves its clip in its job dir (bytes = shot + logical take); the canonical clip is the one of
    logical take ``canon_take``."""
    inner = w.exec_wave

    def ex(wd, prefix="j-"):
        row = inner(wd, prefix)
        if wd["kind"] == "video":
            meta = w.state()["wmeta"][wd["wave_id"]]
            for i in wd["ids"]:
                t = AP._item_take(meta, i)
                d = w.muse / "jobs" / row["job_dir"] / "BATCHES_V2" / "b1" / "verified_clips"
                d.mkdir(parents=True, exist_ok=True)
                (d / f"{i}.mp4").write_bytes(f"{i}-t{t}".encode())
                if t == canon_take:
                    (w.muse / "verified_clips").mkdir(parents=True, exist_ok=True)
                    (w.muse / "verified_clips" / f"{i}.mp4").write_bytes(f"{i}-t{t}".encode())
        return row
    w.exec_wave = ex
    return w


@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
@pytest.mark.parametrize("canon,want", [(2, ["V4"]), (1, [])])
def test_twin_win_metric_counts_a_pass_on_take_two(tmp_path, flags, canon, want):
    w = _clips(_on_world(tmp_path, {"V1": ("GREEN", 1, ""), "V4": ("GREEN", 1, "Ra day.")}, flags), canon)
    out, code = w.go()
    assert out["code"] == "DONE"
    summ = json.loads((w.film / "_autopilot" / "r1" / "round_0" / "summary.json").read_text(encoding="utf-8"))
    assert summ["variant_slots"] == 1 and summ["variant_pass"] == want


def test_twin_win_reads_the_canonical_clip_from_passed_clips_first(tmp_path):
    """The QC report's ``passed_clips`` path wins over ``<muse>/verified_clips`` (the real slice1 layout has both)."""
    from types import SimpleNamespace
    muse = tmp_path / "muse"
    for jd, take in (("j1", 1), ("j2", 2)):
        d = muse / "jobs" / jd / "BATCHES_V2" / jd / "verified_clips"
        d.mkdir(parents=True)
        (d / "V4.mp4").write_bytes(f"V4-t{take}".encode())
    (muse / "verified_clips").mkdir()
    (muse / "verified_clips" / "V4.mp4").write_bytes(b"V4-t1")          # stale copy of take 1
    elsewhere = tmp_path / "qc" / "V4.mp4"
    elsewhere.parent.mkdir()
    elsewhere.write_bytes(b"V4-t2")                                      # the clip QC actually passed
    st = {"jobs": {"j1": {"wave": "w1"}, "j2": {"wave": "w2"}},
          "wmeta": {"w1": {"kind": "video", "ids": ["V4"], "take": 1},
                    "w2": {"kind": "video", "ids": ["V4"], "take": 2}}}
    ctx = SimpleNamespace(st=st, muse=muse, video={"V4": {"status": "PASS"}})
    assert AP.Ctx._twin_wins(ctx, ["w1", "w2"], ["V4"]) == []
    assert AP.Ctx._twin_wins(ctx, ["w1", "w2"], ["V4"], {"V4": str(elsewhere)}) == ["V4"]
    assert AP.Ctx._twin_wins(ctx, ["w1", "w2"], ["V4"], {"V4": str(tmp_path / "missing.mp4")}) == []


# -- resume across a flag flip (old and new wave shapes) ------------------------------------------------------------
OFF = {"takes_policy_v1": False, "wave_mix_v1": False}


@pytest.mark.parametrize("first,second", [(S.MIX, OFF), (OFF, S.MIX), (S.ON, S.MIX), (S.MIX, S.ON)],
                         ids=["mix->off", "off->mix", "on->mix", "mix->on"])
@pytest.mark.parametrize("name,at", [("feed_variants", "plan"), ("pull_variants", "plan"), ("pull_variants", "fed")],
                         ids=["feed-plan", "pull-plan", "pull-fed"])
def test_resume_across_a_flag_flip_replays_the_stored_waves_once(tmp_path, monkeypatch, name, at, first, second):
    """Crash once the round's waves are stored ("plan": before any send) or, in pull mode, once fed waves are saved
    ("fed": mid-round); the resume runs under the flipped flag."""
    w = S.logical_verdicts(S.make(name, tmp_path, monkeypatch, first))
    real_save = AP.Ctx.save
    hit = {"n": 0}

    def save(self):
        real_save(self)
        cur = self.st.get("current")
        if cur and not hit["n"] and any(m.get("kind") == "video" for m in self.st["wmeta"].values()) \
                and (self.st["fed_waves"] or at == "plan"):
            hit["n"] = 1
            raise RuntimeError("crash")
    monkeypatch.setattr(AP.Ctx, "save", save)
    with pytest.raises(RuntimeError):
        w.go()
    monkeypatch.setattr(AP.Ctx, "save", real_save)
    st0 = w.state()
    planned = {k: dict(v) for k, v in st0["wmeta"].items() if v.get("kind") == "video"}
    before = [x["wave"]["wave_id"] for x in w.sent if x["wave"]["kind"] == "video"]
    fed = [x["wave_id"] for x in st0["fed_waves"]]
    assert planned and ((fed and before) if at == "fed" else not (before or fed))
    S.rules(w, second)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    sends = S.video_sends(w)
    ids = [x["wave_id"] for x in sends]
    # no second send: a wave not sent before the crash goes out once (the fed ones included); the fake round runner
    # replays its plan file from the top, so a plan wave sent before the crash shows again (the real runner resumes
    # it without a second send: test_wp1_scheduler.py::test_pull_mode_crash_after_fed_waves_are_saved_resumes_...)
    assert all(ids.count(i) == 1 for i in ids if i not in before) and all(ids.count(i) == 2 for i in before)
    assert all(ids.count(i) == 1 for i in fed)
    sends = list({x["wave_id"]: x for x in sends}.values())
    st = w.state()
    for wid, meta in planned.items():   # the stored shape is replayed as stored, under the flipped flag
        assert st["wmeta"][wid] == meta and wid in ids
    assert _check_takes(sends)
    for sid, it in st["video"].items():
        first_takes = sum(1 for x in sends if sid in x["ids"] and x["takes"][sid] == 1)
        assert it["status"] == "PASS" and 1 <= it["attempts"] <= first_takes


# -- SO1 hand-off pins per item in mixed waves ----------------------------------------------------------------------
@pytest.mark.parametrize("name", ["handoff_variants", "handoff_pull"])
def test_so1_pin_is_per_item_in_mixed_waves(tmp_path, monkeypatch, name):
    from test_so1_inrun_handoff import _assert_every_send_bound
    w = S.logical_verdicts(S.make(name, tmp_path, monkeypatch, S.MIX))
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), out
    assert w.pin_refused == []
    _assert_every_send_bound(w)
    sends = S.video_sends(w)
    assert _check_takes(sends) and any(len(set(x["takes"].values())) > 1 for x in sends)
    pins = {}
    for x in w.sent:
        wd = x["wave"]
        if wd["kind"] != "video":
            continue
        sargs = wd["spec_args"]
        pin = json.loads(Path(sargs[sargs.index("--handoff-pin") + 1]).read_text(encoding="utf-8"))
        assert sorted(pin) == sorted(wd["ids"])                            # one entry per item, no other shot
        for sid, entry in pin.items():
            assert entry["base_sha256"], (sid, entry)
            pins.setdefault(sid, []).append(entry)
    for sid, entries in pins.items():                                      # every take of a shot is pinned alike
        assert all(e == entries[0] for e in entries), (sid, entries)


# -- Codex review round 1 -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
def test_a_custody_unsent_twin_does_not_refund_the_shot_attempt(tmp_path, flags):
    """r1 #1: a twin (logical take >= 2) holds no attempt, so its custody-unsent wave gives nothing back; only the
    take-1 wave of an attempt carries the attempt."""
    w = _on_world(tmp_path, {"V1": ("GREEN", 1, ""), "V3": ("UNKNOWN", 3, "")}, flags)
    w.video_script["V3"] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    inner = w.exec_wave

    def ex(wd, prefix="j-"):
        row = inner(wd, prefix)
        meta = w.state()["wmeta"].get(wd["wave_id"]) or {}
        if wd["kind"] == "video" and "V3" in wd["ids"] and AP._item_take(meta, "V3") >= 2:
            row = {**row, "custody_unsent": ["V3"]}
        return row
    w.exec_wave = ex
    out, code = w.go()
    st = w.state()
    firsts = {x["ver"] for x in S.video_sends(w) if "V3" in x["ids"] and x["takes"]["V3"] == 1}
    assert len(firsts) == 2 and st["video"]["V3"]["attempts"] == 2 and st["video"]["V3"]["status"] == "PASS"


@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
def test_a_probe_build_sends_one_take(tmp_path, monkeypatch, flags):
    """r1 #4 through the real breaker path: dead waves open the breaker; every canary build (the main loop's
    ``probe``) is one shot and ONE take, never the shot's twins before the canary is back."""
    w = _on_world(tmp_path, {"V3": ("UNKNOWN", 3, ""), "V4": ("UNKNOWN", 3, "")}, flags, wave_size=1, breaker_n=2,
                  max_probes=5, max_attempts_per_shot=5)
    inner = w.exec_wave
    n = {"c": 0}

    def flaky(wd, prefix="j-"):
        r = inner(wd, prefix)
        n["c"] += 1
        if n["c"] <= 6:   # all of round 0 (2 shots x 3 takes)
            r["children"] = [(i, "NOT_SENT") for i in wd["ids"]]
        return r
    w.exec_wave = flaky
    real, probes = AP.Ctx.build, []

    def build(self, *a, **k):
        out = real(self, *a, **k)
        if k.get("probe"):
            probes.append([(x["ids"], AP._item_take(self.st["wmeta"][x["wave_id"]], x["ids"][0]))
                           for x in out[0] if x["kind"] == "video"])
        return out
    monkeypatch.setattr(AP.Ctx, "build", build)
    w.go()
    assert probes and all(len(p) == 1 and len(p[0][0]) == 1 and p[0][1] == 1 for p in probes)
    assert w.state()["breaker"]["open"] is False


def test_a_shot_rated_red_after_its_take1_gets_no_spare(tmp_path, monkeypatch):
    """r1 #3: the SPEC_TAKES spare re-reads the rating under the takes policy; a shot that became RED in flight is
    never sent again (nor an AMBER one)."""
    from test_spec_takes_v1 import _on as spec_on
    from test_wp1_scheduler import PullWorld
    seven = tuple(f"V{i}" for i in range(1, 8))
    w = spec_on(PullWorld(tmp_path, stills=(), video=seven, needs={}))
    w.spec["accounts"] = ["A", "B"]
    S.rate(w, {v: ("GREEN", 1, "") for v in seven})
    S.rules(w, S.ON)
    real = AP.Ctx.build
    flipped = {}

    def build(self, *a, **k):   # re-rate right after the take-1 plan, before any spare can be planned
        out = real(self, *a, **k)
        first = next((x for x in out[0] if x["kind"] == "video"), None)
        if first and not flipped:
            later = [v for v in seven if v not in first["ids"]]
            flipped.update({v: ("RED" if i % 2 else "AMBER", 1, "") for i, v in enumerate(later)})
            man = w.muse / "shots_manifest.json"
            before = man.stat().st_mtime_ns
            S.rate(w, flipped)
            if man.stat().st_mtime_ns == before:   # same clock tick on Windows: the rating cache keys on mtime_ns
                os.utime(man, ns=(before, before + 1_000_000))
            assert all(self.rating(v)[0] == lv for v, (lv, _, _) in flipped.items())   # the premise: the new rating is read
        return out
    monkeypatch.setattr(AP.Ctx, "build", build)
    w.go()
    spares = [x for x in S.video_sends(w) if x["take"] == 2]
    assert flipped and not any(set(x["ids"]) & set(flipped) for x in spares)


# == Codex r2 (regressions of the r1 fixes) =========================================================================
def _video_takes(w, sid):
    """(wave dict, logical take of ``sid``) for every video wave that carried ``sid``, in send order."""
    out = []
    for x in w.sent:
        wd = x["wave"]
        if wd["kind"] == "video" and sid in wd["ids"]:
            out.append((wd, AP._item_take(w.state()["wmeta"].get(wd["wave_id"]) or {}, sid)))
    return out


@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
def test_r2_a_spec_refusal_of_every_take_flags_the_shot_once(tmp_path, flags):
    """r2 #1: three takes all refused by the spec step (naming the shot): the take 1 row saved for the twins must
    survive the first gone twin, so the last one decides FLAGGED / SPEC_FAILED (not a refunded requeue)."""
    w = _on_world(tmp_path, {"V3": ("UNKNOWN", 3, "")}, flags)
    inner = w.exec_wave

    def ex(wd, prefix="j-"):
        if wd["kind"] == "video" and "V3" in wd["ids"]:
            w.sent.append({"wave": wd})
            return {"state": "FAILED", "reason": "SPEC_FAILED: KF_LEAD_FACE_WEAK: V3: weak face"}
        return inner(wd, prefix)
    w.exec_wave = ex
    w.go()
    v3 = w.state()["video"]["V3"]
    assert v3["status"] == "FLAGGED" and "SPEC_FAILED" in v3["reason"] and v3["attempts"] == 0
    assert len(_video_takes(w, "V3")) == 3   # one attempt, never sent again


@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
def test_r2_a_take1_row_of_an_earlier_attempt_never_decides_a_later_one(tmp_path, flags):
    """r2 #2: attempt 1 ends MISSING after both takes ran; attempt 2's take 1 is custody-unsent and its twin never
    leaves: the shot is requeued once (not FLAGGED from attempt 1's DONE row) and passes on attempt 3."""
    w = _on_world(tmp_path, {"V2": ("GREEN", 1, "Line.")}, flags, max_attempts_per_shot=3)
    w.video_script["V2"] = ["MISSING", "PASS"]
    inner = w.exec_wave
    seen = {"t1": 0}

    def ex(wd, prefix="j-"):
        meta = w.state()["wmeta"].get(wd["wave_id"]) or {}
        if wd["kind"] == "video" and "V2" in wd["ids"]:
            take = AP._item_take(meta, "V2")
            seen["t1"] += take == 1
            if seen["t1"] == 2:   # attempt 2
                w.sent.append({"wave": wd})
                if take == 1:
                    return {"state": "NOT_RUN", "reason": "custody held", "custody_unsent": ["V2"]}
                return {"state": "NOT_RUN", "reason": "stopped"}
        return inner(wd, prefix)
    w.exec_wave = ex
    w.go()
    v2 = w.state()["video"]["V2"]
    assert v2["status"] == "PASS" and v2["attempts"] == 2   # attempt 2 refunded once, attempt 3 passed
    assert sum(1 for _, t in _video_takes(w, "V2") if t == 1) == 3


@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
def test_r2_a_lane_refused_take1_is_refunded_when_its_twin_never_leaves(tmp_path, flags):
    """r2 #3: take 1 refused by the lane before any send (ACCOUNT_NOT_ACTIVE, children NOT_SENT), its twin NOT_RUN:
    the saved take 1 row keeps the refusal, so the attempt is given back instead of capping the shot."""
    w = _on_world(tmp_path, {"V2": ("GREEN", 1, "Line.")}, flags, max_attempts_per_shot=1)
    inner = w.exec_wave
    seen = {"n": 0}

    def ex(wd, prefix="j-"):
        meta = w.state()["wmeta"].get(wd["wave_id"]) or {}
        if wd["kind"] == "video" and "V2" in wd["ids"] and seen["n"] < 2:
            seen["n"] += 1
            w.sent.append({"wave": wd})
            if AP._item_take(meta, "V2") == 1:
                return {"state": "FAILED", "account": "A", "job_dir": f"{prefix}{wd['wave_id']}",
                        "reason": AP.LANE_REFUSED, "lane_refused": AP.LANE_REFUSED,
                        "children": [(i, "NOT_SENT") for i in wd["ids"]]}
            return {"state": "NOT_RUN", "reason": "stopped"}
        return inner(wd, prefix)
    w.exec_wave = ex
    w.go()
    v2 = w.state()["video"]["V2"]
    assert v2["status"] == "PASS" and v2["attempts"] == 1


@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
def test_r2_a_quota_probe_round_sends_one_take_then_full_takes(tmp_path, flags):
    """r1 #4 through the real quota path: after every account ran out, the canary build is one shot, one take."""
    w = _on_world(tmp_path, {"V3": ("UNKNOWN", 3, "")}, flags)
    orig = w.run_round
    n = {"c": 0}

    def q(p, feed=None):
        n["c"] += 1
        s, rc = orig(p, feed)
        if n["c"] == 1:
            s["stop_reason"] = "every account is out of quota"
            s["waves"] = {k: {"state": "NOT_RUN", "reason": "quota"} for k in s["waves"]}
        return s, rc
    w.go(run_round=q)
    assert w.state()["quota"]["waits"] == 1
    probe = [wid for wid in w.rounds[1]]
    assert len(probe) == 1 and AP._item_take(w.state()["wmeta"][probe[0]], "V3") == 1


@pytest.mark.parametrize("flags", [S.ON, S.MIX], ids=["on", "mix"])
def test_r2_a_follow_up_build_during_a_quota_probe_keeps_its_takes(tmp_path, monkeypatch, flags):
    """r2 #4: the quota probe flag is shared state; a follow-up build on a free account (not the canary) while it is
    up still sends the shot's takes, so one take does not burn the shot's single attempt."""
    w = _on_world(tmp_path, {"V3": ("UNKNOWN", 3, "")}, flags, max_attempts_per_shot=1)
    real = AP.Ctx.build

    def build(self, *a, **k):
        old, self.st["quota"]["probe"] = self.st["quota"]["probe"], True
        try:
            return real(self, *a, **k)
        finally:
            self.st["quota"]["probe"] = old
    monkeypatch.setattr(AP.Ctx, "build", build)
    w.go()
    assert sorted(t for _, t in _video_takes(w, "V3")) == [1, 2, 3]


@pytest.mark.parametrize("first", [S.ON, S.MIX], ids=["on->off", "mix->off"])
@pytest.mark.parametrize("pull", [False, True], ids=["feed", "pull"])
def test_a_twin_unsent_after_a_rollback_to_flag_off_never_refunds_the_attempt(tmp_path, monkeypatch, first, pull):
    """Resume across a flag flip on the gone / unsent path: waves stored under ON, crash before any send, resume with
    the flag OFF; every twin comes back custody-unsent. The stored shape decides, so the twins give nothing back and
    the shot is decided from its take 1 (one attempt, PASS), never requeued with a refunded attempt."""
    w = _on_world(tmp_path, {"V3": ("UNKNOWN", 3, "")}, first, pull=pull, max_attempts_per_shot=1)
    real_save = AP.Ctx.save
    hit = {"n": 0}

    def save(self):
        real_save(self)
        if self.st.get("current") and not hit["n"] and any(m.get("kind") == "video" for m in self.st["wmeta"].values()):
            hit["n"] = 1
            raise RuntimeError("crash")
    monkeypatch.setattr(AP.Ctx, "save", save)
    with pytest.raises(RuntimeError):
        w.go()
    monkeypatch.setattr(AP.Ctx, "save", real_save)
    S.rules(w, OFF)
    inner = w.exec_wave

    def ex(wd, prefix="j-"):
        row = inner(wd, prefix)
        meta = w.state()["wmeta"].get(wd["wave_id"]) or {}
        if wd["kind"] == "video" and "V3" in wd["ids"] and AP._item_take(meta, "V3") >= 2:
            row = {**row, "custody_unsent": ["V3"]}
        return row
    w.exec_wave = ex
    w.go()
    v3 = w.state()["video"]["V3"]
    firsts = {x["wave"]["wave_id"] for x in w.sent if x["wave"]["kind"] == "video" and "V3" in x["wave"]["ids"]
              and AP._item_take(w.state()["wmeta"][x["wave"]["wave_id"]], "V3") == 1}
    assert v3["status"] == "PASS" and v3["attempts"] == 1 and len(firsts) == 1


def test_a_rating_rewritten_under_an_equal_mtime_and_size_is_read(tmp_path):
    """The rating cache keys on the content hash, not mtime: a GREEN -> RED rewrite with the same size and the same
    mtime_ns (one clock tick on Windows) is read at once, so the RED shot is blocked (never sent from a stale cache)."""
    (tmp_path / AP.MANIFEST_FILE).write_text(json.dumps({"shots": [{"shot_id": "S1", "beat_id": "B1"}]}),
                                             encoding="utf-8")
    beats = tmp_path / "beats.directed.json"
    green = '{"beats": [{"beat_id": "B1", "generability": {"level": "GREEN"}}]}'
    red = '{"beats": [{"beat_id": "B1", "generability": {"level": "RED"}}]}  '
    assert len(green) == len(red)
    beats.write_text(green, encoding="utf-8")
    ctx = AP.Ctx.__new__(AP.Ctx)
    ctx.muse, ctx._beats, ctx.cfg = tmp_path, {}, {}
    assert ctx.rating("S1")[0] == "GREEN" and ctx._rating_block("S1") == ""
    st = beats.stat()
    beats.write_text(red, encoding="utf-8")
    os.utime(beats, ns=(st.st_atime_ns, st.st_mtime_ns))
    st2 = beats.stat()
    assert (st2.st_size, st2.st_mtime_ns) == (st.st_size, st.st_mtime_ns)
    assert ctx.rating("S1")[0] == "RED" and ctx._rating_block("S1").startswith("RESTAGE_REQUIRED")
