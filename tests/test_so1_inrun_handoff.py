"""WP SO1 (inrun_handoff_v1): the lane autopilot side of the in-run hand-off, with the G-HANDOFF guard tests.

Fakes only (no Muse, no model, no account): the World round runner of test_s1_autopilot, the Muse hand-off CLI run in
process (``shot_design.main``) with a fake opening describer, and the spec-time ``--handoff-pin`` check run by the fake
runner exactly as ``lane-design spec`` runs it."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from film_pipeline.agentic import lane_autopilot as AP  # noqa: E402
from muse_studio.core import shot_design as sd  # noqa: E402
from muse_studio.core import take_chaining as tc  # noqa: E402
from so1_scenario import GOLDEN, GOLDEN_MODES, SO1World, capture, golden_world, handoff_argv  # noqa: E402

ON = {"inrun_handoff_v1": True}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
    monkeypatch.setenv("AFP_MIN_FREE_GB", "1")


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class Kill(BaseException):
    """A process kill: not an Exception, so no handler in the autopilot turns it into a result."""


class HWorld(SO1World):
    """SO1World with the hand-off CLI routed in process and the spec pin check in the fake runner."""

    def __init__(self, tmp: Path, monkeypatch, **kw: Any) -> None:
        super().__init__(tmp, **kw)
        self.described: List[str] = []
        self.describe_hook: Optional[Callable[[str], None]] = None
        self.apply_hook: Optional[Callable[[str, str], None]] = None   # (sid, "before"|"after")
        self.spec_hook: Optional[Callable[[Dict[str, Any]], None]] = None
        self.describe_fail: Dict[str, int] = {}
        self.pin_refused: List[str] = []
        self.video_sends: List[Dict[str, Any]] = []
        self._io = threading.Lock()
        self._log = threading.Lock()
        monkeypatch.setattr(tc, "codex_opening_describer", self._describer)

    def _rr(self, plan_path, feed=None, pull=None):
        """The fake round runner, feeding each wave with its own state (the real runner feeds ``w.state``)."""
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        queue = list(plan["waves"])
        self.rounds.append([x["wave_id"] for x in queue])
        rows: Dict[str, Any] = {}
        stop = self.stop_reason
        while not stop:
            if not queue and pull is not None:
                new, pstop = pull(["A"])
                queue.extend({"wave_id": x.wave_id, "kind": x.kind, "ids": x.ids, "spec_args": x.spec_args} for x in new)
                stop = stop or pstop
                if not new:
                    break
                continue
            if not queue:
                break
            wd = queue.pop(0)
            row = self.exec_wave(wd)
            rows[wd["wave_id"]] = row
            if feed is not None:
                new, fstop = feed(SimpleNamespace(wave_id=wd["wave_id"], account="A"), row["state"],
                                  {k: v for k, v in row.items() if k != "state"})
                queue.extend({"wave_id": x.wave_id, "kind": x.kind, "ids": x.ids, "spec_args": x.spec_args} for x in new)
                stop = stop or fstop
        for wd in queue:
            rows[wd["wave_id"]] = {"state": "NOT_RUN", "reason": "stopped"}
        return {"stop_reason": stop, "waves": rows,
                "accounts": {"A": {"retired": "", "retired_kind": "", "quota_out": False}}}, (4 if stop else 0)

    def run_round(self, plan_path, feed=None):
        return self._rr(plan_path, feed)

    def run_round_pull(self, plan_path, feed=None, pull=None):
        return self._rr(plan_path, feed, pull)

    def _describer(self, frame, shot, names, prompt=None):
        sid = str(shot.get("shot_id"))
        with self._log:
            self.described.append(sid)
        if self.describe_hook:
            self.describe_hook(sid)
        if self.describe_fail.get(sid):
            self.describe_fail[sid] -= 1
            raise RuntimeError("model down")
        return f"the farmer stands at the gate holding a pail ({Path(frame).read_bytes().decode()})"

    def muse_cmd(self, argv):
        if not handoff_argv(argv):
            return super().muse_cmd(argv)
        self.muse_calls.append(list(argv))
        self.handoff_calls.append(list(argv))
        sid = argv[argv.index("--shot-id") + 1]
        if argv[3] == "handoff-apply" and self.apply_hook:
            self.apply_hook(sid, "before")
        with self._io:   # redirect_stdout swaps sys.stdout process-wide: one CLI at a time in this fake
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sd.main(argv[3:])
        if argv[3] == "handoff-apply" and self.apply_hook:
            self.apply_hook(sid, "after")
        return rc, buf.getvalue()

    def exec_wave(self, wd: Dict[str, Any], prefix: str = "j-") -> Dict[str, Any]:
        if wd["kind"] == "video":
            sargs = wd["spec_args"]
            if self.spec_hook:
                self.spec_hook(wd)
            if "--handoff-pin" in sargs:   # what `lane-design spec --handoff-pin` checks before any lease or send
                pin = json.loads(Path(sargs[sargs.index("--handoff-pin") + 1]).read_text(encoding="utf-8"))
                stale = sd.handoff_pin_check(self.muse, wd["ids"], pin)
                if stale:
                    self.pin_refused.extend(wd["ids"])
                    return {"state": "FAILED", "account": "A",
                            "reason": f"SPEC_FAILED {sd.PIN_STALE}: {'; '.join(stale)[:200]}"}
            self.video_sends.append({"wave": wd, "bound": {sid: self._binding(sid) for sid in wd["ids"]}})
        return super().exec_wave(wd, prefix)

    def manifest(self) -> Dict[str, Dict[str, Any]]:
        doc = json.loads((self.muse / "shots_manifest.json").read_text(encoding="utf-8"))
        return {s["shot_id"]: s for s in doc["shots"]}

    def openings(self) -> Dict[str, Any]:
        p = self.muse / "shot_design_openings.json"
        return json.loads(p.read_text(encoding="utf-8"))["shots"] if p.exists() else {}

    def _binding(self, sid: str) -> Dict[str, Any]:
        shot = self.manifest()[sid]
        ff = self.muse / shot["first_frame_path"]
        rec = shot.get("shot_design") or {}
        return {"frame_sha": _sha(ff) if ff.is_file() else None, "rec_sha": rec.get("frame_sha256"),
                "source": rec.get("opening_source"), "prompt": shot.get("compiled_prompt")}

    def journal(self) -> List[Dict[str, Any]]:
        p = self.film / "_autopilot" / "r1" / "handoff.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def _assert_every_send_bound(w: HWorld) -> None:
    """No send without a bound first frame: every video wave left with each shot's opening bound to its image 1."""
    for send in w.video_sends:
        for sid, b in send["bound"].items():
            assert b["frame_sha"] and b["rec_sha"] == b["frame_sha"] and b["source"] == "model", (sid, b)
            assert "--handoff-pin" in send["wave"]["spec_args"]


def _promoted(w: HWorld) -> Dict[str, str]:
    st = w.state()
    return {s: _sha(Path(it["promoted"])) for s, it in st["stills"].items() if it.get("promoted")}


# -- flag OFF: byte-identical ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", GOLDEN_MODES)
@pytest.mark.parametrize("flags", [None, {"inrun_handoff_v1": False}])
def test_flag_off_is_byte_identical_to_the_golden(tmp_path, mode, flags):
    w = golden_world(tmp_path, mode, flags)
    got = capture(w, w.go())
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))[mode]
    assert got == want
    assert not [c for c in w.muse_calls if handoff_argv(c)]
    assert not (w.film / "_autopilot" / "r1" / "handoff.jsonl").exists()
    assert all("--handoff-pin" not in x["wave"].get("spec_args", []) for x in w.sent)


# -- G-HANDOFF 1: slice still-order replay -----------------------------------------------------------------------------
# Promote orders of the 4-still slice: the still scripts decide which still passes in which wave.
REPLAYS = {
    "S2_last": {"S2": ["FAIL", "PASS"]},
    "S1_S3_late": {"S1": ["FAIL", "PASS"], "S3": ["FAIL", "FAIL", "PASS"]},
    "all_at_once": {},
}


@pytest.mark.parametrize("mode", GOLDEN_MODES)
@pytest.mark.parametrize("replay", sorted(REPLAYS))
def test_slice_replay_each_shot_bound_once_to_its_promoted_still(tmp_path, monkeypatch, mode, replay):
    off = golden_world(tmp_path / "off", mode)
    off.still_script = {k: list(v) for k, v in REPLAYS[replay].items()}
    off.go()
    w = HWorld(tmp_path / "on", monkeypatch, stills=("S1", "S2", "S3", "S4"), video=("V1", "V2", "V3", "V4"),
               streaming=True, pull=(mode == "pull"), flags=ON)
    w.still_script = {k: list(v) for k, v in REPLAYS[replay].items()}
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
    assert set(out["items"]["video"].values()) == {"PASS"}
    prom, man, rows = _promoted(w), w.manifest(), w.openings()
    for v, s in zip(("V1", "V2", "V3", "V4"), ("S1", "S2", "S3", "S4")):
        assert man[v]["shot_design"]["frame_sha256"] == prom[s] == rows[v]["frame_sha256"]
        assert man[v]["shot_design"]["opening_source"] == "model"
        assert "the farmer stands at the gate" in man[v]["compiled_prompt"]
        assert "planned" not in man[v]["compiled_prompt"]   # the planned opening is replaced, not doubled
    bound = [r for r in w.journal() if r["step"] == "apply" and r["code"] == "BOUND"]
    assert sorted(r["shot"] for r in bound) == ["V1", "V2", "V3", "V4"]   # eligible + bound exactly once each
    assert sorted(w.described) == ["V1", "V2", "V3", "V4"]   # one model call per shot
    _assert_every_send_bound(w)
    # chain / send order kept: the video waves leave in the same shot order as with the flag OFF
    order = [i for x in w.sent if x["wave"]["kind"] == "video" for i in x["wave"]["ids"]]
    order_off = [i for x in off.sent if x["wave"]["kind"] == "video" for i in x["wave"]["ids"]]
    assert order == order_off


# -- G-HANDOFF 2: two promotes at once ---------------------------------------------------------------------------------
def test_two_promotes_in_one_wave_lose_no_opening(tmp_path, monkeypatch):
    w = HWorld(tmp_path, monkeypatch, stills=("S1", "S2"), video=("V1", "V2"), streaming=True, flags=ON)
    gate_sizes: List[int] = []
    real = AP.Ctx._handoff_run

    def spy(self, queue):
        gate_sizes.append(len(queue))
        return real(self, queue)
    monkeypatch.setattr(AP.Ctx, "_handoff_run", spy)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
    assert gate_sizes[0] == 2   # both promoted stills handed off in one pass (parallel describes, serial applies)
    rows, prom = w.openings(), _promoted(w)
    assert {k: r["frame_sha256"] for k, r in rows.items()} == {"V1": prom["S1"], "V2": prom["S2"]}
    _assert_every_send_bound(w)


# -- G-HANDOFF 3: still replaced after describe ------------------------------------------------------------------------
def _replace_still(w: HWorld, still: str, data: bytes) -> None:
    """The promoted still is replaced in place (same path, new bytes) - the design target and the promoted take (its
    path from the approval row: the state file may lag the in-memory state inside a pick)."""
    rows = (w.film / "_autopilot" / "r1" / "approvals.jsonl").read_text(encoding="utf-8").splitlines()
    take = [json.loads(r) for r in rows if json.loads(r)["id"] == still][-1]["take"]
    (w.muse / "assets" / "setups" / f"{still}.png").write_bytes(data)
    Path(take).write_bytes(data)


def test_still_replaced_after_describe_is_described_again_and_never_sent_on_the_old_sha(tmp_path, monkeypatch):
    w = HWorld(tmp_path, monkeypatch, streaming=True, flags=ON)
    old: Dict[str, str] = {}

    def hook(sid):
        if not old:
            old["sha"] = _sha(w.muse / "assets" / "setups" / "S1.png")
            _replace_still(w, "S1", b"S1-replaced")
    w.describe_hook = hook
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and out["items"]["video"]["V1"] == "PASS"
    new = _sha(w.muse / "assets" / "setups" / "S1.png")
    assert new != old["sha"]
    assert w.described == ["V1", "V1"]   # the old sha's text is never applied: described again on the new bytes
    j = w.journal()
    assert [r["code"] for r in j if r["step"] == "apply"] == ["SHA_MISMATCH", "BOUND"]
    assert [r["sha"] for r in j if r["code"] == "BOUND"] == [new]
    assert w.manifest()["V1"]["shot_design"]["frame_sha256"] == new == w.openings()["V1"]["frame_sha256"]
    assert [s["bound"]["V1"]["frame_sha"] for s in w.video_sends] == [new]
    _assert_every_send_bound(w)


def test_still_replaced_between_eligibility_and_dispatch_is_dropped_then_bound_again(tmp_path, monkeypatch):
    w = HWorld(tmp_path, monkeypatch, streaming=True, flags=ON)
    real = AP.Ctx._handoff_gate
    done = {"n": 0}

    def gate(self, cand):
        ready = real(self, cand)
        if ready and not done["n"]:
            done["n"] = 1
            _replace_still(w, "S1", b"S1-replaced-late")
        return ready
    monkeypatch.setattr(AP.Ctx, "_handoff_gate", gate)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and out["items"]["video"]["V1"] == "PASS"
    new = _sha(w.muse / "assets" / "setups" / "S1.png")
    assert [s["bound"]["V1"]["frame_sha"] for s in w.video_sends] == [new]   # the one send carries the new bytes
    assert [r for r in w.journal() if r["step"] == "stale"][0]["code"] == "HANDOFF_NOT_BOUND_AT_DISPATCH"
    assert w.state()["video"]["V1"]["attempts"] == 1
    _assert_every_send_bound(w)


# -- G-HANDOFF 4: parent take / chain frame replaced between eligibility and dispatch ---------------------------------
def test_design_moved_after_dispatch_is_refused_by_the_pin_and_never_sent(tmp_path, monkeypatch):
    w = HWorld(tmp_path, monkeypatch, streaming=True, flags=ON)
    seen = {"n": 0}

    def spec_hook(wd):
        # the chain frame (image 1) is rewritten after the autopilot pinned the wave: a replaced predecessor take
        if not seen["n"]:
            seen["n"] = 1
            _replace_still(w, "S1", b"S1-new-chain-frame")
    w.spec_hook = spec_hook
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and out["items"]["video"]["V1"] == "PASS"
    assert w.pin_refused == ["V1"]
    new = _sha(w.muse / "assets" / "setups" / "S1.png")
    assert [s["bound"]["V1"]["frame_sha"] for s in w.video_sends] == [new]   # only the re-bound design left
    it = w.state()["video"]["V1"]
    assert it["attempts"] == 1 and it["handoff_stale"] == 1   # the refused wave was refunded
    _assert_every_send_bound(w)


def test_a_design_that_keeps_moving_is_flagged_not_looped(tmp_path, monkeypatch):
    w = HWorld(tmp_path, monkeypatch, streaming=True, flags=ON)
    n = {"k": 0}

    def spec_hook(wd):
        n["k"] += 1
        _replace_still(w, "S1", f"S1-moving-{n['k']}".encode())
    w.spec_hook = spec_hook
    out, code = w.go()
    it = w.state()["video"]["V1"]
    assert it["status"] == "FLAGGED" and it["reason"] == "HANDOFF_PIN_STALE"
    assert it["attempts"] == 0 and not w.video_sends
    assert len(w.pin_refused) == AP.HANDOFF_PIN_STALE_MAX + 1


def test_pin_check_refuses_a_replaced_predecessor_take(tmp_path, monkeypatch):
    """The chain half of the pin: the predecessor take the chain frame came from is compared by bytes."""
    w = HWorld(tmp_path, monkeypatch, flags=ON)
    clip = tmp_path / "prev.mp4"
    clip.write_bytes(b"take-1")
    man = json.loads((w.muse / "shots_manifest.json").read_text(encoding="utf-8"))
    man["shots"][0]["chain"] = {"prev_shot_id": "V0"}
    (w.muse / "shots_manifest.json").write_text(json.dumps(man), encoding="utf-8")
    monkeypatch.setattr(tc, "_accepted", lambda project, shots: {"V0": str(clip)})
    shot = json.loads((w.muse / "shots_manifest.json").read_text(encoding="utf-8"))["shots"][0]
    pin = {"V1": {"render_fingerprint": AP._render_fingerprint(w.muse, shot, False), "chain_clip_sha256": _sha(clip)}}
    assert sd.handoff_pin_check(w.muse, ["V1"], pin) == []
    clip.write_bytes(b"take-2")
    assert "predecessor take" in sd.handoff_pin_check(w.muse, ["V1"], pin)[0]


# -- G-HANDOFF 5: kill / resume mid-hand-off ---------------------------------------------------------------------------
def _kill_once(cut: str, w: HWorld, monkeypatch) -> None:
    fired = {"n": 0}

    def fire() -> None:
        if not fired["n"]:
            fired["n"] = 1
            raise Kill(cut)
    if cut == "text_written":   # the text file is on disk, the apply never ran
        w.apply_hook = lambda sid, when: fire() if when == "before" else None
    elif cut == "openings_written":   # the openings row is written, the manifest is not patched
        real = sd._atomic_write

        def aw(path, text):
            if Path(path).name == "shots_manifest.json":
                fire()
            return real(path, text)
        monkeypatch.setattr(sd, "_atomic_write", aw)
    elif cut == "applied":   # the manifest is patched, the state does not record BOUND yet
        w.apply_hook = lambda sid, when: fire() if when == "after" else None
    else:
        raise AssertionError(cut)


@pytest.mark.parametrize("cut", ["text_written", "openings_written", "applied"])
def test_kill_mid_handoff_resumes_without_a_second_describe_or_send(tmp_path, monkeypatch, cut):
    # round mode: the hand-off runs at a round start, after the stills round is saved (a kill inside a streaming feed
    # makes this fake runner send that stills wave again: new still bytes, so a new describe there is correct)
    w = HWorld(tmp_path, monkeypatch, stills=("S1", "S2"), video=("V1", "V2"), flags=ON)
    _kill_once(cut, w, monkeypatch)
    with pytest.raises(Kill):
        w.go()
    assert not w.video_sends   # killed inside the hand-off: nothing went out
    if cut == "openings_written":
        assert "V1" in w.openings() and w.manifest()["V1"]["shot_design"].get("frame_sha256") is None
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE")
    assert set(out["items"]["video"].values()) == {"PASS"}
    assert sorted(w.described) == ["V1", "V2"]   # the text file / cache row is reused: no second model call
    prom, man = _promoted(w), w.manifest()
    assert man["V1"]["shot_design"]["frame_sha256"] == prom["S1"] and man["V2"]["shot_design"]["frame_sha256"] == prom["S2"]
    assert man["V1"]["compiled_prompt"].count("the farmer stands at the gate") == 1
    assert sorted(i for s in w.video_sends for i in s["wave"]["ids"]) == ["V1", "V2"]   # each sent once
    _assert_every_send_bound(w)


# -- no shot left stuck ------------------------------------------------------------------------------------------------
def test_a_describer_that_keeps_failing_flags_the_shot_and_the_run_ends(tmp_path, monkeypatch):
    w = HWorld(tmp_path, monkeypatch, stills=("S1", "S2"), video=("V1", "V2"), streaming=True, flags=ON)
    w.describe_fail["V1"] = 99
    out, code = w.go()
    assert out["items"]["video"]["V1"] == "FLAGGED" and out["items"]["video"]["V2"] == "PASS"
    it = w.state()["video"]["V1"]
    assert it["reason"] == "HANDOFF_DESCRIBE_FAILED" and it["attempts"] == 0
    assert w.described.count("V1") == AP.HANDOFF_TRIES
    assert [i for s in w.video_sends for i in s["wave"]["ids"]] == ["V2"]


def test_one_describe_failure_is_retried_in_the_same_pick(tmp_path, monkeypatch):
    w = HWorld(tmp_path, monkeypatch, streaming=True, flags=ON)
    w.describe_fail["V1"] = 1
    out, code = w.go()
    assert out["items"]["video"]["V1"] == "PASS" and w.described == ["V1", "V1"]
    _assert_every_send_bound(w)


def test_combined_run_starts_before_the_design_targets_exist(tmp_path, monkeypatch):
    w = HWorld(tmp_path, monkeypatch, stills=("S1", "S2"), video=("V1", "V2"), streaming=True, flags=ON)
    for s in ("S1", "S2"):
        (w.muse / "assets" / "setups" / f"{s}.png").unlink()
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and set(out["items"]["video"].values()) == {"PASS"}
    assert sorted(w.described) == ["V1", "V2"]
    _assert_every_send_bound(w)


def test_round_mode_hands_off_only_when_videos_go_out(tmp_path, monkeypatch):
    w = HWorld(tmp_path, monkeypatch, stills=("S1", "S2"), video=("V1", "V2"), flags=ON)
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE") and set(out["items"]["video"].values()) == {"PASS"}
    assert sorted(w.described) == ["V1", "V2"]
    _assert_every_send_bound(w)


# -- G-HANDOFF 1b: the real farmer25 slice promote order (16 stills, 4 promote groups) ---------------------------------
SLICE = json.loads((Path(__file__).resolve().parent / "fixtures" / "so1_slice_still_order.json").read_text("utf-8"))


@pytest.mark.parametrize("mode", GOLDEN_MODES)
def test_real_slice_promote_order_binds_each_shot_once(tmp_path, monkeypatch, mode):
    groups = SLICE["passes"]
    stills = [s for g in groups for s in g]
    video = [s[3:] for s in stills]
    script = {s: ["FAIL"] * k + ["PASS"] for k, g in enumerate(groups) for s in g if k}
    w = HWorld(tmp_path, monkeypatch, stills=tuple(stills), video=tuple(video), streaming=True,
               pull=(mode == "pull"), flags=ON, max_sends=200, max_attempts_per_shot=4)
    w.still_script = {k: list(v) for k, v in script.items()}
    out, code = w.go()
    assert (code, out["code"]) == (0, "DONE"), json.dumps({k: (x.get("status"), x.get("reason") or x.get("last_defect")) for g in ("stills", "video") for k, x in w.state()[g].items() if x.get("status") != "PASS"})
    assert set(out["items"]["video"].values()) == {"PASS"}
    prom, man, rows = _promoted(w), w.manifest(), w.openings()
    for v, s in zip(video, stills):
        assert man[v]["shot_design"]["frame_sha256"] == prom[s] == rows[v]["frame_sha256"]
    bound = [r["shot"] for r in w.journal() if r["step"] == "apply" and r["code"] == "BOUND"]
    assert sorted(bound) == sorted(video)   # each shot bound exactly once
    assert sorted(w.described) == sorted(video)
    _assert_every_send_bound(w)
    # a shot is never sent before its still's promote group: the first video send of a later group comes after
    # the first video send of an earlier group
    order = [i for x in w.sent if x["wave"]["kind"] == "video" for i in x["wave"]["ids"]]
    first = {i: order.index(i) for i in video}
    for k in range(1, len(groups)):
        assert min(first[s[3:]] for s in groups[k]) > min(first[s[3:]] for s in groups[k - 1])
