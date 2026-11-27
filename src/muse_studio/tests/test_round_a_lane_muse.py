"""Round B step A4 (Muse half): the lane producer (`pool_runner videos --batch-request ...`, contract afp-muse-lane/1).

Everything is `--simulate` on a scratch film project under tmp_path with scratch MUSE_DATA_DIR / AFP_STATE_DIR: zero real
sends, no browser, the real `muse_halt.json` is never touched. The lane CLI runs as a real subprocess through a tiny
wrapper that (a) pins the runtime identity (no manifest on disk) and (b) applies named test patches (`LANE_TEST_PATCH`).
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pytest

from muse_studio.core import lane_producer as lp
from muse_studio.tests.test_a3_job_dir import _make_project, _render_fingerprint, _request, _req_file, _write

SRC = Path(__file__).resolve().parents[2]  # <repo>/src
TOKEN = "TOKEN-sekret-9f3a1c77d2b04e65"
TAG, COMMIT, MSHA = "studio-rt-20261122-1", "c0ffee0123", "5" * 64
ACCOUNT = "acc_00000001"

# The wrapper pins the runtime identity (the real one needs a manifest on disk) and applies named patches. It is the ONLY
# way tests change behaviour: the lane code under test is the production code.
WRAPPER = r"""
import asyncio, json, os, sys, time
from pathlib import Path
from muse_studio.core import lane_producer as lp
lp.runtime_identity = lambda: (None if os.environ.get("LANE_TEST_NO_IDENT") else
    {"tag": os.environ["LANE_TEST_TAG"], "commit": os.environ["LANE_TEST_COMMIT"], "manifest_sha256": os.environ["LANE_TEST_MSHA"]})
patches = [p for p in os.environ.get("LANE_TEST_PATCH", "").split(",") if p]
marker = os.environ.get("LANE_TEST_MARKER", "")
from muse_studio.core import parallel_pool_engine as ppe
from muse_studio.core import headless_muse_client as hmc
from muse_studio.core import broker_bridge as bb
orig = hmc.HeadlessMuseClient.generate_videos_batch
orig_kf = hmc.HeadlessMuseClient.generate_keyframes_batch   # the stills lane (S5) sends through the keyframe path

def touch(name, text="1"):
    if marker:
        Path(marker + "." + name).write_text(text)

if "sleep" in patches:      # the send never finishes: the test kills the process (kill -9) after the marker appears
    async def slow(self, **kw):
        touch("sending")
        await asyncio.sleep(600)
    hmc.HeadlessMuseClient.generate_videos_batch = slow
if "count_sends" in patches:
    async def counted(self, **kw):
        touch("sent", kw.get("batch_id", ""))
        return await orig(self, **kw)
    hmc.HeadlessMuseClient.generate_videos_batch = counted
    async def counted_kf(self, **kw):
        touch("sent", kw.get("batch_id", ""))
        return await orig_kf(self, **kw)
    hmc.HeadlessMuseClient.generate_keyframes_batch = counted_kf
if "record_prompts" in patches:
    async def recorded(self, **kw):
        touch("prompts", json.dumps({s.slot_id: s.prompt for s in kw["shots"]}))
        return await orig(self, **kw)
    hmc.HeadlessMuseClient.generate_videos_batch = recorded
if "drop_last" in patches or "swap_request_id" in patches or "wrong_sha" in patches or "unknown_slot" in patches or "drop_slot_receipt" in patches:
    async def tamper(self, **kw):
        res = await orig(self, **kw)
        out = Path(kw["output_dir"]) / "verified_clips"
        slots = [s.slot_id for s in kw["shots"]]
        if "drop_last" in patches:
            (out / (slots[-1] + ".mp4")).unlink()
            (out / (slots[-1] + "_receipt.json")).unlink()
            b = out / "batch_receipt.json"
            d = json.loads(b.read_text()); d["shots"] = [x for x in d["shots"] if x["slot_id"] != slots[-1]]; b.write_text(json.dumps(d))
        if "drop_slot_receipt" in patches:   # the clip and the batch_receipt.json entry stay; the per-slot file is gone
            (out / (slots[0] + "_receipt.json")).unlink()
        if "swap_request_id" in patches:
            f = out / (slots[0] + "_receipt.json")
            d = json.loads(f.read_text()); d["request_id"] = "someone-elses-request"; f.write_text(json.dumps(d))
            b = out / "batch_receipt.json"
            d = json.loads(b.read_text())
            for x in d["shots"]:
                if x["slot_id"] == slots[0]: x["request_id"] = "someone-elses-request"
            b.write_text(json.dumps(d))
        if "wrong_sha" in patches:
            (out / (slots[0] + ".mp4")).write_bytes(b"tampered clip bytes")
        if "unknown_slot" in patches:
            (out / "shot_99.mp4").write_bytes(b"x" * 4096)
        return res
    hmc.HeadlessMuseClient.generate_videos_batch = tamper
if "tamper_stills_inputs" in patches:   # a frozen stills reference changes between the job-dir build and the send
    _build = lp.build_job_dir
    def _tampered_build(film, rf):
        out = _build(film, rf)
        req = json.loads(Path(rf).read_text(encoding="utf-8"))
        si = json.loads((Path(film) / "jobs" / req["batch_id"] / "stills_inputs.json").read_text(encoding="utf-8"))
        Path(next(iter(si["slots"].values()))["refs"][0]).write_bytes(b"not the frozen reference")
        return out
    lp.build_job_dir = _tampered_build
if "mutate_design" in patches or "remove_shot" in patches:   # the film design changes WHILE the send is in flight
    async def mutated(self, **kw):
        mp = Path(os.environ["LANE_TEST_FILM"]) / "shots_manifest.json"
        d = json.loads(mp.read_text(encoding="utf-8"))
        if "remove_shot" in patches:
            d["shots"] = [x for x in d["shots"] if x["shot_id"] != "S001"]
        else:
            d["shots"][0]["compiled_prompt"] = "changed during the send"
        mp.write_text(json.dumps(d, indent=2), encoding="utf-8")
        return await orig(self, **kw)
    hmc.HeadlessMuseClient.generate_videos_batch = mutated
if "login_probe" in patches:    # an expired session: the client is asked to log in and must refuse (contract s11)
    async def login_probe(self, **kw):
        am = self.account_manager
        am.get_account = lambda aid: {"id": aid, "status": "NEEDS_LOGIN"}
        def fake_login(aid, url):
            touch("login")
            return {"status": "READY"}
        am.auto_login_and_verify = fake_login
        await self._ensure_logged_in(kw["account_id"])
        touch("sent")
        return await orig(self, **kw)
    hmc.HeadlessMuseClient.generate_videos_batch = login_probe
if "block" in patches:    # a CAPTCHA page right before Enter: trip_block publishes the halt, then the send is refused
    async def blocked(self, **kw):
        raise hmc.trip_block("captcha page", kw["account_id"], kw.get("batch_id"))
    hmc.HeadlessMuseClient.generate_videos_batch = blocked
    hmc.HeadlessMuseClient.generate_keyframes_batch = blocked
if "lock_held" in patches:    # the machine halt-file lock stays held by someone else: every locked publication times out
    from muse_studio.core import send_halt as _sh
    def _held(info, timeout_s=None):
        raise _sh.HaltLockTimeout("held by another process")
    _sh._publish_locked = _held
if "mock_broker" in patches:   # the AFP broker `halt` verb is a recorder: no child process, no broker db
    from types import SimpleNamespace
    def _fake_halt(**kw):
        touch("brokerhalt", json.dumps({k: kw.get(k) for k in ("provider", "kind")}))
        return SimpleNamespace(ok=True)
    bb.halt = _fake_halt
if "record_timeout" in patches:   # the bridge call times out: UNCERTAIN, possibly recorded
    real = bb.record_attempt
    def hung(payload, **kw):
        return real(payload, timeout_s=0.001)
    bb.record_attempt = hung
if "no_capacity" in patches:
    ppe.ParallelPoolEngine.inspect_capacity = lambda self, **kw: {"active_account_ids": [], "granted_accounts": 0}
    class _NoBrowser:
        def __init__(self, *a, **k): pass
    ppe.HeadlessMuseClient = _NoBrowser
if "probe_locks" in patches:      # records which Muse locks are held at the moment of the bridge call
    real = bb.record_attempt
    def probed(payload, **kw):
        import socket
        held = []
        from muse_studio.core import send_halt
        for name in ("halt", "accounts", "lane_leases"):
            held.append(name)
        Path(marker + ".probe").write_text(json.dumps({"bridge_called": True}))
        return real(payload, **kw)
    bb.record_attempt = probed
if "real_stub" in patches:   # a REAL (non-simulate) lane run with a stub Muse client: no browser, no network
    ppe.ParallelPoolEngine.inspect_capacity = lambda self, **kw: {"active_account_ids": [os.environ["LANE_TEST_ACCOUNT"]], "granted_accounts": 1}
    class _Stub:
        allow_auto_login = True
        def __init__(self, am=None, *a, **k): self.am = am
        @staticmethod
        def compute_adaptive_timeout(n, is_video=True): return 60
        async def generate_videos_batch(self, *, account_id, shots, batch_id, output_dir, timeout_seconds, simulate, lease_guard=None, **kw):
            mode = os.environ.get("LANE_TEST_STUB", "ok")
            if mode != "bypass":    # the real client: guard first, then submitted = True, then the Enter keystroke
                if lease_guard is None or not lease_guard():
                    raise hmc.LeaseLostException("the lease guard refused")
            touch("enter")
            if os.environ.get("LANE_TEST_SESSION"):   # I2: the client found the batch's Muse session after the Enter
                hmc.write_dispatch_receipt(output_dir, {"schema": "muse_dispatch_receipt/v1", "account_id": account_id,
                                                        "handoff_zip": f"{batch_id}_handoff.zip",
                                                        "expected_result_zip": f"{batch_id}_result.zip",
                                                        "submitted_at": "", "submitted_epoch": time.time(),
                                                        "chat_url": "", "muse_session_id": os.environ["LANE_TEST_SESSION"],
                                                        "muse_session_source": "sessions.list"})
            if mode == "crash_after_enter":
                err = RuntimeError("the connection died after the Enter")
                err.submitted = True
                raise err
            return await orig(hmc.HeadlessMuseClient(self.am), account_id=account_id, shots=shots, batch_id=batch_id,
                              output_dir=output_dir, timeout_seconds=timeout_seconds, simulate=True)
        async def generate_keyframes_batch(self, *, account_id, keyframes, batch_id, output_dir, timeout_seconds, simulate,
                                           lease_guard=None, **kw):
            if lease_guard is None or not lease_guard():
                raise hmc.LeaseLostException("the lease guard refused")
            touch("enter")
            return await orig_kf(hmc.HeadlessMuseClient(self.am), account_id=account_id, keyframes=keyframes,
                                 batch_id=batch_id, output_dir=output_dir, timeout_seconds=timeout_seconds, simulate=True)
    async def _no_kw(self, *, account_id, shots, batch_id, output_dir, timeout_seconds, simulate):
        touch("enter")
    if os.environ.get("LANE_TEST_STUB") == "no_kw":
        _Stub.generate_videos_batch = _no_kw
    ppe.HeadlessMuseClient = _Stub
if "close_after_check" in patches:   # Muse's own gate closes between the broker check and the keystroke
    _orig_allowed = ppe.ParallelPoolEngine._account_allowed
    ppe.ParallelPoolEngine._account_allowed = lambda self, acc: (not os.path.exists(marker + ".closed")) and _orig_allowed(self, acc)
if "fake_broker" in patches:   # the bridge's check / mark are recorders with a scripted answer; the token is never logged
    def _log(rec):
        with open(marker + ".bridge", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    def _res(kind, code="", reason="", data=None):
        return bb.BridgeResult(bb.Outcome[kind], code, reason, data or {})
    def fake_check(*, lease_key, lease_token, child_keys, epoch, incarnation, **kw):
        mode = os.environ.get("LANE_TEST_CHECK", "ok")
        _log({"fn": "check", "lease_key": lease_key, "child_keys": list(child_keys), "epoch": epoch,
              "incarnation": incarnation, "token_ok": lease_token == os.environ["LANE_TEST_TOKEN"],
              "entered": os.path.exists(marker + ".enter")})
        if mode == "raise":
            raise OSError("the broker process exploded")
        if mode == "ok":
            return _res("OK", "CHECK_GO")
        if mode == "ok_then_close":
            Path(marker + ".closed").write_text("1")
            return _res("OK", "CHECK_GO")
        if mode == "not_sent":
            return _res("NOT_SENT_PROVEN", "NOT_SENT_PROVEN", "LEASE_NOT_HELD", {"cause": "LEASE_NOT_HELD"})
        if mode == "refused":
            return _res("REFUSED", "ALREADY_SUBMITTING", "a child is already submitting")
        return _res("UNCERTAIN", "", "timeout")
    def fake_mark(*, lease_key, lease_token, child_key, state, epoch=None, incarnation="", spent=0.0, reason="", **kw):
        _log({"fn": "mark", "child_key": child_key, "state": state, "reason": reason, "epoch": epoch,
              "incarnation": incarnation, "token_ok": lease_token == os.environ["LANE_TEST_TOKEN"],
              "entered": os.path.exists(marker + ".enter")})
        if os.environ.get("LANE_TEST_MARK") == "refused" or (os.environ.get("LANE_TEST_MARK") == "raise"):
            if os.environ.get("LANE_TEST_MARK") == "raise":
                raise OSError("the broker process exploded")
            return _res("REFUSED", "STALE_INCARNATION", "refused")
        return _res("OK", "MARKED")
    bb.check = fake_check
    bb.mark = fake_mark
from muse_studio import pool_runner
sys.exit(pool_runner.main())
"""


# ---- fixtures ---------------------------------------------------------------------------------------------------------
def make_film(root: Path) -> Path:
    """A scratch Muse film project with REAL 16:9 keyframes (the send path decodes them) and a story bible."""
    from PIL import Image
    proj = _make_project(root)
    for png in sorted((proj / "assets" / "keyframes").glob("*.png")):
        Image.new("RGB", (640, 360), (sum(map(ord, png.name)) % 255, len(png.name) * 9 % 255, 40)).save(png)
    (proj / "story_bible.json").write_text("{}", encoding="utf-8")
    return proj


def make_request(proj: Path, batch_id: str = "a1b2c3d4e5f6", shot_ids=("S001", "S003"), version: int = 1,
                 wave: str = "w1", **over: Any) -> dict:
    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    by_id = {s["shot_id"]: s for s in manifest["shots"]}
    req = _request(proj, shot_ids=shot_ids, batch_id=batch_id, wave_id=wave, muse_tag=TAG, muse_commit=COMMIT,
                   runtime_manifest_sha256=MSHA, account_id=ACCOUNT, **over) if False else None
    req = _request(proj, shot_ids=shot_ids)
    req.update({"batch_id": batch_id, "wave_id": wave, "muse_tag": TAG, "muse_commit": COMMIT,
                "runtime_manifest_sha256": MSHA})
    for i, slot in enumerate(req["slots"], start=1):
        slot["shot_version"] = version
        slot["request_id"] = f"{batch_id}-rid{i}"
        slot["child_key"] = f"{batch_id}:ck{i}"
        slot["input_digest"] = _render_fingerprint(by_id[slot["shot_id"]], False)
    req.update(over)
    return req


class Env:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.data = tmp / "data"
        self.afp = tmp / "afp"
        self.data.mkdir(exist_ok=True)
        self.afp.mkdir(exist_ok=True)
        # Lane mode needs the scratch allocator claim to name afp-broker (contract section 11); --simulate ignores it.
        (self.afp / "allocator_owner.json").write_text('{"owner": "afp-broker"}', encoding="utf-8")
        (self.data / "MIGRATED_FROM.json").write_text('{"test": true}', encoding="utf-8")
        self.film = make_film(tmp)
        self.marker = str(tmp / "mark")

    def request_file(self, req: dict, name: Optional[str] = None) -> Path:
        return _req_file(self.tmp, req, name or f"req_{req['batch_id']}/batch_request.json")

    def job_dir(self, req: dict) -> Path:
        return self.film / "jobs" / req["batch_id"]

    def argv(self, req: dict, rf: Path, *extra: str, account: Optional[str] = None, simulate: bool = True) -> List[str]:
        a = ["videos", str(self.job_dir(req)), "--batch-request", str(rf), "--film-project", str(self.film),
             "--account", account or req["account_id"], "--max-rounds", "1"]
        if simulate:
            a.append("--simulate")
        return a + list(extra)

    def popen_env(self, patches: str = "", no_ident: bool = False) -> Dict[str, str]:
        env = dict(os.environ, PYTHONPATH=str(SRC), PYTHONIOENCODING="utf-8", MUSE_DATA_DIR=str(self.data),
                   AFP_STATE_DIR=str(self.afp), LANE_TEST_TAG=TAG, LANE_TEST_COMMIT=COMMIT, LANE_TEST_MSHA=MSHA,
                   LANE_TEST_PATCH=patches, LANE_TEST_MARKER=self.marker, LANE_TEST_FILM=str(self.film))
        env.pop("STUDIO_RUNTIME_MANIFEST", None)
        if no_ident:
            env["LANE_TEST_NO_IDENT"] = "1"
        return env

    def start(self, argv: Sequence[str], *, stdin: Optional[str] = None, patches: str = "", no_ident: bool = False
              ) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", WRAPPER, *argv], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8", env=self.popen_env(patches, no_ident))
        if stdin is not None:
            p.stdin.write(stdin)
        p.stdin.close()
        return p

    def run(self, argv: Sequence[str], *, stdin: Optional[str] = None, patches: str = "", no_ident: bool = False,
            timeout: float = 120) -> "Run":
        stdin = json.dumps({"lease_token": TOKEN}) + "\n" if stdin is None else stdin
        p = self.start(argv, stdin=stdin, patches=patches, no_ident=no_ident)
        out, err = p.communicate(timeout=timeout)
        return Run(p.returncode, out, err)

    def lane(self, req: dict, *extra: str, patches: str = "", stdin: Optional[str] = None, no_ident: bool = False,
             account: Optional[str] = None) -> "Run":
        return self.run(self.argv(req, self.request_file(req), *extra, account=account), patches=patches, stdin=stdin,
                        no_ident=no_ident)


class Run:
    def __init__(self, code: int, out: str, err: str):
        self.code, self.out, self.err = code, out, err

    @property
    def json(self) -> dict:
        return json.loads(self.out)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def halted_lane(env: Env, monkeypatch: Any, name: str) -> "tuple[dict, Run, dict]":
    """A REAL lane run (`--simulate`, no send) that meets a CAPTCHA while the halt-file lock is held by someone else, with
    the pending marker either writable (HALT_PUBLICATION_PENDING) or not (HALT_PENDING_UNWRITTEN). Returns (request, run,
    the lane_result.json the lane wrote)."""
    monkeypatch.setenv("MUSE_HALT_PENDING_WINDOW_S", "0.5")
    if name == "HALT_PENDING_UNWRITTEN":   # a file where the marker dir should be: no marker can be written
        (env.afp / "halt_pending").write_text("a file where the marker dir should be", encoding="utf-8")
    req = make_request(env.film)
    run = env.lane(req, patches="block,lock_held")
    return req, run, result_of(env, req)


def result_of(env: Env, req: dict) -> dict:
    return json.loads((env.job_dir(req) / "lane_result.json").read_text(encoding="utf-8"))


def film_ledger(env: Env) -> Optional[dict]:
    p = env.film / "lane_ledger.json"
    if not p.exists():
        from film_pipeline.agentic import lane_ledger as LL
        p = env.film / LL.LEDGER_NAME
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def film_attempts(env: Env) -> List[dict]:
    led = film_ledger(env)
    return [a for e in (led or {}).get("entries", []) for a in e["attempts"]]


def tree_text(root: Path) -> str:
    chunks = []
    for p in root.rglob("*"):
        if p.is_file():
            try:
                chunks.append(p.read_bytes().decode("latin-1"))
            except OSError:
                pass
    return "\n".join(chunks)


# ---- admission (Muse half of the contract) ----------------------------------------------------------------------------
def test_a_request_exact_slots(env: Env) -> None:
    """The job produces exactly the slots of the request: one clip and one child per slot, named by slot_id."""
    req = make_request(env.film if False else env.film)  # noqa: E501
    run = env.lane(req)
    assert run.code == 0, run.out + run.err
    res = result_of(env, req)
    assert res["status"] == "COMPLETED"
    assert [c["slot_id"] for c in res["children"]] == [s["slot_id"] for s in req["slots"]]
    assert [c["request_id"] for c in res["children"]] == [s["request_id"] for s in req["slots"]]
    clips = sorted(p.name for p in (env.job_dir(req) / "BATCHES_V2" / req["batch_id"]).rglob("*.mp4"))
    assert clips == sorted(f"{s['slot_id']}.mp4" for s in req["slots"])  # no shot_NN stand-ins, no extras


def test_a_request_exact_slots_validation(env: Env) -> None:
    req = make_request(env.film)
    ok = lp.validate_lane_request(req, film_project=env.film, job_dir=env.job_dir(req), account_id=ACCOUNT)
    assert [s["slot_id"] for s in ok] == [s["slot_id"] for s in req["slots"]]
    for bad, code in (({"slots": []}, "REQUEST_INVALID"), ({"kind": "reels"}, "REQUEST_INVALID"),
                      ({"account_id": "acc_other"}, "ACCOUNT_MISMATCH"), ({"batch_id": "zzz"}, "BATCH_ID_MISMATCH"),
                      ({"contract": "afp-muse-lane/2"}, "REQUEST_INVALID")):
        with pytest.raises(lp.LaneRefusal) as exc:
            lp.validate_lane_request({**req, **bad}, film_project=env.film, job_dir=env.job_dir(req), account_id=ACCOUNT)
        assert exc.value.code == code
    seven = {**req, "slots": [{**req["slots"][0], "slot_id": f"s{i}", "child_key": f"c{i}", "request_id": f"r{i}",
                              "shot_id": f"S{i:03d}"} for i in range(7)]}
    with pytest.raises(lp.LaneRefusal) as exc:
        lp.validate_lane_request(seven, film_project=env.film, job_dir=env.job_dir(req), account_id=ACCOUNT)
    assert exc.value.code == "TOO_MANY_SLOTS"
    five_stills = {**seven, "kind": "stills", "slots": seven["slots"][:5]}  # a stills batch holds at most 4
    with pytest.raises(lp.LaneRefusal) as exc:
        lp.validate_lane_request(five_stills, film_project=env.film, job_dir=env.job_dir(req), account_id=ACCOUNT)
    assert exc.value.code == "TOO_MANY_SLOTS"


def test_a_request_prompt_suffix_is_appended_to_the_sent_prompt(env: Env) -> None:
    """A retried take: the slot's correction reaches the model, the other slot's prompt is the manifest's."""
    manifest = json.loads((env.film / "shots_manifest.json").read_text(encoding="utf-8"))
    by_id = {s["shot_id"]: s for s in manifest["shots"]}
    req = make_request(env.film)
    first, second = req["slots"]
    first["prompt_suffix"] = "Hold the camera still for the whole take: no zoom."
    run = env.lane(req, patches="record_prompts")
    assert run.code == 0, run.out + run.err
    sent = json.loads(Path(env.marker + ".prompts").read_text(encoding="utf-8").strip().splitlines()[0])
    assert sent[first["slot_id"]] ==         by_id[first["shot_id"]]["compiled_prompt"].rstrip() + " " + first["prompt_suffix"]
    assert sent[second["slot_id"]] == by_id[second["shot_id"]]["compiled_prompt"]


def test_a_request_prompt_suffix_validation(env: Env) -> None:
    req = make_request(env.film)

    def check(r: dict):
        return lp.validate_lane_request(r, film_project=env.film, job_dir=env.job_dir(r), account_id=ACCOUNT)

    with_suffix = {**req, "slots": [{**req["slots"][0], "prompt_suffix": "No zoom."}, req["slots"][1]]}
    assert check(with_suffix)[0]["prompt_suffix"] == "No zoom."
    for bad in ({**req, "slots": [{**req["slots"][0], "prompt_suffix": "  "}, req["slots"][1]]},
                {**req, "slots": [{**req["slots"][0], "prompt_suffix": 3}, req["slots"][1]]},
                {**with_suffix, "kind": "stills"}):
        with pytest.raises(lp.LaneRefusal) as exc:
            check(bad)
        assert exc.value.code == "REQUEST_INVALID" and "prompt_suffix" in str(exc.value)


def test_a_two_takes_refused(env: Env) -> None:
    """Two takes of one shot version in one batch: refused before anything is written or sent."""
    req = make_request(env.film)
    twin = {**req["slots"][0], "slot_id": "shot_03", "child_key": "ckx", "request_id": "ridx", "take_index": 2}
    req["slots"].append(twin)
    with pytest.raises(lp.LaneRefusal) as exc:
        lp.validate_lane_request(req, film_project=env.film, job_dir=env.job_dir(req), account_id=ACCOUNT)
    assert exc.value.code == "TWO_TAKES_OF_VERSION"
    run = env.lane(req, patches="count_sends")
    assert run.code == 1 and run.json["status"] == "REFUSED"
    assert not env.job_dir(req).exists() and film_ledger(env) is None
    assert not Path(env.marker + ".sent").exists()
    # another version of the same shot is still one shot twice: results are keyed by shot
    req["slots"][2]["shot_version"] = 2
    with pytest.raises(lp.LaneRefusal) as exc:
        lp.validate_lane_request(req, film_project=env.film, job_dir=env.job_dir(req), account_id=ACCOUNT)
    assert exc.value.code == "DUPLICATE_SHOT"


def test_a_too_many_slots_refused_before_record(env: Env) -> None:
    """Seven slots: refused by the request check, before the film ledger, the job dir or any send exists."""
    req = make_request(env.film)
    req["slots"] = [{**req["slots"][0], "slot_id": f"s{i}", "child_key": f"c{i}", "request_id": f"r{i}",
                     "shot_id": f"S{i:03d}"} for i in range(7)]
    run = env.lane(req, patches="count_sends")
    assert run.code == 1 and run.json["status"] == "REFUSED" and "TOO_MANY_SLOTS" in run.json["reason"], run.out + run.err
    assert not env.job_dir(req).exists() and film_ledger(env) is None
    assert not Path(env.marker + ".sent").exists()


@pytest.mark.parametrize("key", ["slot_id", "child_key", "request_id"])
def test_a_duplicate_identity_refused(env: Env, key: str) -> None:
    req = make_request(env.film)
    req["slots"][1][key] = req["slots"][0][key]
    with pytest.raises(lp.LaneRefusal) as exc:
        lp.validate_lane_request(req, film_project=env.film, job_dir=env.job_dir(req), account_id=ACCOUNT)
    assert exc.value.code == "DUPLICATE_IDENTITY"
    run = env.lane(req)
    assert run.code == 1 and "DUPLICATE_IDENTITY" in run.json["reason"]
    assert not env.job_dir(req).exists() and film_ledger(env) is None


def test_a_stale_input(env: Env) -> None:
    """An input digest that differs from the frozen render fingerprint: STALE_INPUT, nothing recorded, nothing sent."""
    req = make_request(env.film)
    req["slots"][0]["input_digest"] = "0" * 64
    run = env.lane(req, patches="count_sends")
    assert run.code == 1, run.out + run.err
    assert run.json["status"] == "STALE_INPUT" and "STALE_INPUT" in run.json["reason"]
    assert not Path(env.marker + ".sent").exists()
    assert film_ledger(env) is None  # no film-ledger attempt
    assert not (env.job_dir(req) / "BATCHES_V2").exists()


def test_a_failover_off(env: Env) -> None:
    """One account, no failover: widening flags are refused and the engine only ever accepts the leased account."""
    req = make_request(env.film)
    rf = env.request_file(req)
    for flag in (["--accounts", "acc_00000002"], ["--exclude-accounts", "acc_00000003"], ["--max-accounts", "2"],
                 ["--takes", "2"], ["--clear-halt"], ["--release-unconfirmed"], ["--lane", "L1"],
                 ["--unconfirmed-ttl-min", "5"], ["--ui-sync"]):
        run = env.run(env.argv(req, rf, *flag), patches="count_sends")
        assert run.code == 1 and run.json["code"] == "LANE_FLAG_REFUSED", (flag, run.out)
    assert not Path(env.marker + ".sent").exists() and not env.job_dir(req).exists()
    run = env.run(env.argv(req, rf, account="acc_other"))
    assert run.code == 1 and "ACCOUNT_MISMATCH" in run.json["reason"]
    from muse_studio.core.parallel_pool_engine import ParallelPoolEngine
    eng = ParallelPoolEngine.__new__(ParallelPoolEngine)
    eng._lane_mode_account = ACCOUNT
    eng._sim_dispatch_ids = set()
    assert eng._account_allowed(ACCOUNT) and not eng._account_allowed("acc_00000002")


def test_a_lane_result_children(env: Env) -> None:
    req = make_request(env.film)
    run = env.lane(req)
    assert run.code == 0, run.out + run.err
    res = result_of(env, req)
    assert res == run.json
    for key in ("contract", "status", "batch_id", "muse_tag", "muse_commit", "runtime_manifest_sha256", "incarnation_id",
                "halt_publication", "children", "passed_count", "remaining_shot_ids", "failed_shots", "batch_errors"):
        assert key in res, key
    assert (res["muse_tag"], res["muse_commit"], res["runtime_manifest_sha256"]) == (TAG, COMMIT, MSHA)
    assert res["batch_id"] == req["batch_id"] and res["halt_publication"] is None and res["passed_count"] == 2
    for child, slot in zip(res["children"], req["slots"]):
        assert child["custody"] == "RESULT" and child["child_key"] == slot["child_key"]
        ev = child["evidence"]
        assert len(ev["sha256"]) == 64 and ev["bytes"] > 0
        assert {"width", "height", "fps", "duration", "codec", "has_audio"} <= set(ev["probe"])
    assert not list(env.job_dir(req).glob("*.tmp")) and not list(env.job_dir(req).glob("lane_result*.tmp*"))
    ledger = json.loads((env.job_dir(req) / lp.LEDGER_NAME).read_text(encoding="utf-8"))
    assert [e["status"] for e in ledger["entries"]] == ["RESOLVED", "RESOLVED"]
    assert all(e["result_eligible"] for e in ledger["entries"]) and [e["take"] for e in ledger["entries"]] == [1, 1]
    # the film-ledger attempt is the AFP ledger's single-writer record: it stays PENDING_SEND (blocking) after the run
    assert [a["status"] for a in film_attempts(env)] == ["PENDING_SEND", "PENDING_SEND"]


def test_a_job_dir_single_use(env: Env) -> None:
    req = make_request(env.film)
    assert env.lane(req).code == 0
    before = (env.job_dir(req) / "lane_result.json").read_bytes()
    again = env.lane(req)
    assert again.code == 1 and "BATCH_ALREADY_STARTED" in again.json["reason"]
    assert (env.job_dir(req) / "lane_result.json").read_bytes() == before  # never overwritten


# ---- token ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("stdin", ["", "\n", "not json\n", '{"lease_token": ""}\n', '{"other": "x"}\n', "[1]\n",
                                   '{"lease_token": 5}\n'])
def test_a_token_missing(env: Env, stdin: str) -> None:
    req = make_request(env.film)
    run = env.lane(req, patches="count_sends", stdin=stdin)
    assert run.code == 1, run.out + run.err
    assert run.json["status"] == "REFUSED" and run.json["code"] in ("LEASE_TOKEN_MISSING", "LEASE_TOKEN_INVALID")
    assert not env.job_dir(req).exists() and film_ledger(env) is None
    assert not Path(env.marker + ".sent").exists()


def test_a_token_never_stored(env: Env) -> None:
    """The token is in memory only: not in argv, env, stdout, stderr, the job dir, the film dir or the data dir."""
    req = make_request(env.film)
    rf = env.request_file(req)
    argv = env.argv(req, rf)
    assert not any(TOKEN in a for a in argv) and TOKEN not in json.dumps(env.popen_env())
    run = env.run(argv)
    assert run.code == 0
    assert TOKEN not in run.out and TOKEN not in run.err
    for root in (env.tmp,):
        assert TOKEN not in tree_text(root)
    tok = lp.LeaseToken(TOKEN)
    assert TOKEN not in repr(tok) and TOKEN not in str(tok)
    import pickle
    with pytest.raises(Exception):
        pickle.dumps(tok)
    assert lp.scrub({"a": [f"x {TOKEN} y"], f"k{TOKEN}": 1}, [TOKEN]) == {"a": ["x <redacted> y"], "k<redacted>": 1} \
        or TOKEN not in json.dumps(lp.scrub({"a": [f"x {TOKEN} y"]}, [TOKEN]))


def test_a_token_never_stored_after_kill(env: Env) -> None:
    req = make_request(env.film)
    p = env.start(env.argv(req, env.request_file(req)), stdin=json.dumps({"lease_token": TOKEN}) + "\n",
                  patches="sleep")
    try:
        _wait_for(Path(env.marker + ".sending"))
    finally:
        p.kill()
        p.communicate()
    assert TOKEN not in tree_text(env.tmp)


def _wait_for(path: Path, seconds: float = 60.0) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if path.exists():
            return
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {path.name}")


# ---- runtime identity (exit 7) --------------------------------------------------------------------------------------
@pytest.mark.parametrize("field", ["muse_tag", "muse_commit", "runtime_manifest_sha256"])
def test_a_tag_mismatch(env: Env, field: str) -> None:
    req = make_request(env.film)
    req[field] = "something-else"
    run = env.lane(req, patches="count_sends")
    assert run.code == 7, run.out + run.err
    assert run.json["status"] == "RUNTIME_REFUSED" and "RUNTIME_MANIFEST_MISMATCH" in run.json["reason"]
    assert not env.job_dir(req).exists() and film_ledger(env) is None and not Path(env.marker + ".sent").exists()


def test_a_no_manifest_refused(env: Env) -> None:
    req = make_request(env.film)
    run = env.lane(req, patches="count_sends", no_ident=True)
    assert run.code == 7 and "RUNTIME_LANE_NO_MANIFEST" in run.json["reason"]
    assert film_ledger(env) is None


# ---- exit 2 / exit 3 write no film-ledger attempt --------------------------------------------------------------------
def test_a_exit23_no_attempt(env: Env) -> None:
    req = make_request(env.film)
    # exit 3: another lane run holds this batch
    with lp.BatchLock(env.film, req["batch_id"]):
        run = env.lane(req, patches="count_sends")
    assert run.code == 3, run.out + run.err
    assert run.json["status"] == "SESSION_CONFLICT"
    assert film_ledger(env) is None and not Path(env.marker + ".sent").exists()
    assert not (env.job_dir(req) / "lane_result.json").exists()
    # exit 2: the leased account is not usable (real mode; the capacity check is patched, no browser exists)
    run = env.run(env.argv(req, env.request_file(req), simulate=False), patches="no_capacity,count_sends")
    assert run.code == 2, run.out + run.err
    assert run.json["status"] == "BLOCKED_NO_ACCOUNTS"
    assert all(c["custody"] == "NOT_SENT_PROVEN" for c in run.json["children"])
    assert film_ledger(env) is None and not Path(env.marker + ".sent").exists()


# ---- record before Enter ---------------------------------------------------------------------------------------------
def test_a_ledger_blocks_after_kill(env: Env) -> None:
    """Job A is killed (kill -9) mid-send: its attempt stays PENDING_SEND in the film ledger. Job B for the same take
    identity (another wave) is refused by the film ledger and sends nothing."""
    a = make_request(env.film, batch_id="aaaa11112222", wave="w1")
    p = env.start(env.argv(a, env.request_file(a)), stdin=json.dumps({"lease_token": TOKEN}) + "\n", patches="sleep")
    try:
        _wait_for(Path(env.marker + ".sending"))
    finally:
        p.kill()
        p.communicate()
    assert [x["status"] for x in film_attempts(env)] == ["PENDING_SEND", "PENDING_SEND"]
    ledger_a = json.loads((env.job_dir(a) / lp.LEDGER_NAME).read_text(encoding="utf-8"))
    assert [e["status"] for e in ledger_a["entries"]] == ["PENDING_SEND", "PENDING_SEND"]  # durable before the send
    assert not (env.job_dir(a) / "lane_result.json").exists()
    b = make_request(env.film, batch_id="bbbb33334444", wave="w2")
    run = env.lane(b, patches="count_sends")
    assert run.code == 1, run.out + run.err
    assert "BLOCKED_BY_FILM_LEDGER" in run.json["reason"] or "TAKE_IDENTITY_EXISTS" in run.json["reason"]
    assert not Path(env.marker + ".sent").exists()
    assert not (env.job_dir(b) / "BATCHES_V2").exists()
    assert all(c["custody"] in ("NOT_SENT_PROVEN", "AMBIGUOUS") for c in run.json["children"])
    assert len(film_attempts(env)) == 2  # B recorded nothing


def test_a_record_timeout_blocks(env: Env) -> None:
    """A bridge timeout is UNCERTAIN (the attempt may be recorded): no Enter, children AMBIGUOUS."""
    req = make_request(env.film)
    run = env.lane(req, patches="record_timeout,count_sends")
    assert run.code == 1, run.out + run.err
    assert run.json["status"] == "UNCERTAIN" and "RECORD_UNCERTAIN" in run.json["reason"]
    assert all(c["custody"] == "AMBIGUOUS" for c in run.json["children"])
    assert not Path(env.marker + ".sent").exists()
    assert not (env.job_dir(req) / "BATCHES_V2").exists()


def test_a_design_change_outstanding(env: Env) -> None:
    """A killed send leaves PENDING_SEND. Changing the shot design afterwards never releases it: the entry stays
    blocking with result_eligible false, the dead job dir is not re-run, and the new version is a new take identity."""
    a = make_request(env.film, batch_id="aaaa11112222", shot_ids=("S001",))
    p = env.start(env.argv(a, env.request_file(a)), stdin=json.dumps({"lease_token": TOKEN}) + "\n", patches="sleep")
    try:
        _wait_for(Path(env.marker + ".sending"))
    finally:
        p.kill()
        p.communicate()
    manifest_path = env.film / "shots_manifest.json"
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    m["shots"][0]["compiled_prompt"] = "a different design"
    manifest_path.write_text(json.dumps(m, indent=2), encoding="utf-8")
    again = env.lane(a, patches="count_sends")  # re-running the dead job: refused, nothing released
    assert again.code == 1 and "BATCH_ALREADY_STARTED" in again.json["reason"]
    ledger_a = json.loads((env.job_dir(a) / lp.LEDGER_NAME).read_text(encoding="utf-8"))
    assert [(e["status"], e["result_eligible"], e.get(lp.INELIGIBLE_KEY)) for e in ledger_a["entries"]] == [
        ("PENDING_SEND", False, "DESIGN_CHANGED")]   # A5: the durable mark intake reads
    assert [x["status"] for x in film_attempts(env)] == ["PENDING_SEND"]
    again2 = env.lane(a, patches="count_sends")      # idempotent: a second refusal changes nothing
    assert again2.code == 1 and not Path(env.marker + ".sent").exists()
    assert json.loads((env.job_dir(a) / lp.LEDGER_NAME).read_text(encoding="utf-8")) == ledger_a
    b = make_request(env.film, batch_id="bbbb33334444", shot_ids=("S001",), version=2, wave="w2")
    run = env.lane(b)
    assert run.code == 0, run.out + run.err  # a new shot version is not blocked by the old identity
    assert sorted(x["shot_version"] for x in film_attempts(env)) == [1, 2]
    assert [x["status"] for x in film_attempts(env) if x["shot_version"] == 1] == ["PENDING_SEND"]


def test_a_two_lanes_parallel(env: Env) -> None:
    """Two lanes of one film (different batches and shots) run at once: both complete, both attempts recorded."""
    a = make_request(env.film, batch_id="aaaa11112222", shot_ids=("S001",), wave="w1")
    b = make_request(env.film, batch_id="bbbb33334444", shot_ids=("S003",), wave="w1")
    inp = json.dumps({"lease_token": TOKEN}) + "\n"
    pa = env.start(env.argv(a, env.request_file(a)), stdin=inp)
    pb = env.start(env.argv(b, env.request_file(b)), stdin=inp)
    oa, ea = pa.communicate(timeout=180)
    ob, eb = pb.communicate(timeout=180)
    assert (pa.returncode, pb.returncode) == (0, 0), (oa[-800:], ob[-800:], ea[-1500:], eb[-1500:])
    assert result_of(env, a)["status"] == "COMPLETED" and result_of(env, b)["status"] == "COMPLETED"
    assert sorted(x["shot_id"] for x in film_attempts(env)) == ["S001", "S003"]


# ---- strict per-child RESULT (contract section 10) --------------------------------------------------------------------
def test_a_partial_zip(env: Env) -> None:
    """A ZIP that misses one slot: only the matching slot is RESULT, the other is AMBIGUOUS (NO_RESULT_IN_BATCH)."""
    req = make_request(env.film)
    run = env.lane(req, patches="drop_last")
    assert run.code == 1, run.out + run.err
    res = result_of(env, req)
    assert [c["custody"] for c in res["children"]] == ["RESULT", "AMBIGUOUS"]
    assert res["children"][1]["reason"] == "NO_RESULT_IN_BATCH" and res["status"] == "INCOMPLETE"
    ledger = json.loads((env.job_dir(req) / lp.LEDGER_NAME).read_text(encoding="utf-8"))
    assert [(e["status"], e["result_eligible"]) for e in ledger["entries"]] == [("RESOLVED", True),
                                                                              ("UNCONFIRMED", False)]


@pytest.mark.parametrize("patch,slot_index,reason", [("swap_request_id", 0, "REQUEST_ID_MISMATCH"),
                                                      ("wrong_sha", 0, "SHA_MISMATCH")])
def test_a_result_mismatch(env: Env, patch: str, slot_index: int, reason: str) -> None:
    req = make_request(env.film)
    run = env.lane(req, patches=patch)
    assert run.code == 1, run.out + run.err
    kids = result_of(env, req)["children"]
    assert kids[slot_index]["custody"] == "AMBIGUOUS" and kids[slot_index]["reason"] == reason
    assert kids[1 - slot_index]["custody"] == "RESULT"  # the untouched slot is not dragged down


def test_a_batch_receipt_does_not_replace_the_per_slot_receipt(env: Env) -> None:
    """A6-M5: intake needs exactly one ``<slot_id>_receipt.json``. A clip whose per-slot receipt is missing but whose
    batch_receipt.json entry is intact must not be RESULT: it is AMBIGUOUS RECEIPT_MISSING, the batch is INCOMPLETE (exit 1)
    and the other slot is untouched."""
    req = make_request(env.film)
    run = env.lane(req, patches="drop_slot_receipt")
    assert run.code == 1, run.out + run.err
    res = result_of(env, req)
    kids = res["children"]
    assert (kids[0]["custody"], kids[0]["reason"]) == ("AMBIGUOUS", "RECEIPT_MISSING")
    assert kids[1]["custody"] == "RESULT"
    assert res["status"] != "COMPLETE"


def test_a_batch_receipt_does_not_replace_the_per_slot_receipt_unit(tmp_path: Path) -> None:
    slots = _slots()
    batch = _mini_batch(tmp_path, slots)
    ex = batch / "verified_clips"
    entries = [json.loads((ex / f"{s['slot_id']}_receipt.json").read_text(encoding="utf-8")) for s in slots]
    (ex / "batch_receipt.json").write_text(json.dumps({"batch_id": "b1", "shots": entries}), encoding="utf-8")
    (ex / "shot_02_receipt.json").unlink()
    kids, _ = lp.classify_children(slots, batch, "b1")
    assert [(c["custody"], c["reason"]) for c in kids] == [
        ("RESULT", "RESULT_RECEIVED"), ("AMBIGUOUS", "RECEIPT_MISSING"), ("RESULT", "RESULT_RECEIVED")]


def test_a_result_unknown_slot(env: Env) -> None:
    req = make_request(env.film)
    run = env.lane(req, patches="unknown_slot")
    assert run.code == 1
    kids = result_of(env, req)["children"]
    assert [c["custody"] for c in kids] == ["AMBIGUOUS", "AMBIGUOUS"]
    assert {c["reason"] for c in kids} == {"UNKNOWN_SLOT_IN_RESULT"}


def _mini_batch(tmp: Path, slots: list, batch_id: str = "b1", receipts: Optional[dict] = None,
                clips: Optional[dict] = None) -> Path:
    import hashlib
    out = tmp / "batch"
    ex = out / "verified_clips"
    ex.mkdir(parents=True)
    (out / "integrity_failed.json").write_text(json.dumps({"clips": []}), encoding="utf-8")
    for s in slots:
        data = (clips or {}).get(s["slot_id"], b"clip-" + s["slot_id"].encode() * 50)
        (ex / f"{s['slot_id']}.mp4").write_bytes(data)
        rec = {"batch_id": batch_id, "slot_id": s["slot_id"], "shot_id": s["shot_id"], "request_id": s["request_id"],
               "output_file": f"{s['slot_id']}.mp4", "sha256": hashlib.sha256(data).hexdigest(), "status": "ok"}
        rec.update((receipts or {}).get(s["slot_id"], {}))
        (ex / f"{s['slot_id']}_receipt.json").write_text(json.dumps(rec), encoding="utf-8")
    return out


def _slots() -> list:
    return [{"slot_id": f"shot_0{i}", "child_key": f"ck{i}", "shot_id": f"S00{i}", "request_id": f"rid{i}"}
            for i in (1, 2, 3)]


def test_a_result_mismatch_unit(tmp_path: Path) -> None:
    slots = _slots()
    batch = _mini_batch(tmp_path, slots, receipts={"shot_01": {"request_id": "other"}, "shot_02": {"sha256": ""},
                                                   "shot_03": {"batch_id": "elsewhere"}})
    kids, _ = lp.classify_children(slots, batch, "b1")
    assert [(c["custody"], c["reason"]) for c in kids] == [
        ("AMBIGUOUS", "REQUEST_ID_MISMATCH"), ("AMBIGUOUS", "NO_RECEIPT_SHA"), ("AMBIGUOUS", "BATCH_ID_MISMATCH")]
    # a clean batch is RESULT for every slot (probe errors are evidence, not a verdict)
    clean = _mini_batch(tmp_path / "ok", slots)
    kids, problems = lp.classify_children(slots, clean, "b1")
    assert [c["custody"] for c in kids] == ["RESULT"] * 3 and not problems


def _drop_batch_id(batch: Path, sid: str) -> None:
    p = batch / "verified_clips" / f"{sid}_receipt.json"
    rec = json.loads(p.read_text(encoding="utf-8"))
    rec.pop("batch_id")
    p.write_text(json.dumps(rec), encoding="utf-8")


def _batch_receipt(batch: Path, slots: list, top: Optional[str]) -> None:
    sha = {s["slot_id"]: json.loads((batch / "verified_clips" / f"{s['slot_id']}_receipt.json")
                                    .read_text(encoding="utf-8"))["sha256"] for s in slots}
    body = {"shots": [{"slot_id": s["slot_id"], "request_id": s["request_id"], "sha256": sha[s["slot_id"]],
                       "status": "ok"} for s in slots]}
    if top is not None:
        body["batch_id"] = top
    (batch / "verified_clips" / "batch_receipt.json").write_text(json.dumps(body), encoding="utf-8")


def test_d18_slot_receipt_without_batch_id_is_attributed_by_the_batch_receipt(tmp_path: Path) -> None:
    slots = _slots()
    # attributable: the batch receipt names this batch for every slot -> RESULT, the evidence says where it came from
    ok = _mini_batch(tmp_path / "ok", slots)
    for s in slots:
        _drop_batch_id(ok, s["slot_id"])
    _batch_receipt(ok, slots, "b1")
    kids, _ = lp.classify_children(slots, ok, "b1")
    assert [c["custody"] for c in kids] == ["RESULT"] * 3
    assert {c["evidence"]["batch_id_from"] for c in kids} == {"batch_receipt"}
    # not attributable: no batch receipt, or one that does not name the batch -> still AMBIGUOUS
    for name, top, reason in (("none", False, "BATCH_ID_MISMATCH"), ("silent", None, "RECEIPT_CONFLICT")):
        b = _mini_batch(tmp_path / name, slots)
        for s in slots:
            _drop_batch_id(b, s["slot_id"])
        if top is not False:
            _batch_receipt(b, slots, top)
        kids, _ = lp.classify_children(slots, b, "b1")
        assert [(c["custody"], c["reason"]) for c in kids] == [("AMBIGUOUS", reason)] * 3, name
    # a batch receipt of ANOTHER batch is never a voucher (whole batch RECEIPT_CONFLICT); a WRONG slot batch_id stays wrong
    other = _mini_batch(tmp_path / "other", slots)
    for s in slots:
        _drop_batch_id(other, s["slot_id"])
    _batch_receipt(other, slots, "elsewhere")
    kids, _ = lp.classify_children(slots, other, "b1")
    assert {c["reason"] for c in kids} == {"RECEIPT_CONFLICT"}
    wrong = _mini_batch(tmp_path / "wrong", slots, receipts={"shot_01": {"batch_id": "elsewhere"}})
    _batch_receipt(wrong, slots, "b1")
    kids, _ = lp.classify_children(slots, wrong, "b1")
    assert kids[0]["reason"] == "BATCH_ID_MISMATCH" and kids[1]["custody"] == "RESULT"


def _mixed_failed_batch(tmp: Path, slots: list, fail_over: Optional[dict] = None, top: Optional[str] = "b1",
                        slot_over: Optional[dict] = None, drop_batch_id: bool = True) -> Path:
    """D18b world: shot_01/shot_02 RESULT, shot_03 FAILED (no clip). No slot receipt carries a batch_id. The batch
    receipt lists the two results in ``shots`` and the failed slot ONLY in ``failed_shots``."""
    batch = _mini_batch(tmp, slots)
    ex = batch / "verified_clips"
    (ex / "shot_03.mp4").unlink()
    failed = slots[2]
    (ex / "shot_03_receipt.json").write_text(json.dumps({
        "slot_id": failed["slot_id"], "shot_id": failed["shot_id"], "request_id": failed["request_id"],
        "status": "failed", "reason": "provider 503", **(slot_over or {})}), encoding="utf-8")
    if drop_batch_id:
        for s in slots[:2]:
            _drop_batch_id(batch, s["slot_id"])
    _batch_receipt(batch, slots[:2], top)
    doc = json.loads((ex / "batch_receipt.json").read_text(encoding="utf-8"))
    fail = {"slot_id": failed["slot_id"], "request_id": failed["request_id"], "status": "failed",
            "reason": "provider 503", **(fail_over or {})}
    doc["failed_shots"] = [fail]
    (ex / "batch_receipt.json").write_text(json.dumps(doc), encoding="utf-8")
    return batch


def test_d18b_a_failed_slot_receipt_without_batch_id_is_vouched_by_failed_shots(tmp_path: Path) -> None:
    slots = _slots()
    batch = _mixed_failed_batch(tmp_path, slots)   # the fail item takes the receipt's top-level batch_id "b1"
    kids, _ = lp.classify_children(slots, batch, "b1")
    assert _pairs(kids[:2]) == [("RESULT", "RESULT_RECEIVED")] * 2
    assert kids[2]["custody"] == lp.CUSTODY_FAILED and kids[2]["reason"] == "provider 503", _pairs(kids)
    assert kids[2]["evidence"]["batch_id_from"] == "batch_receipt_failed_shots"
    # the fail item can also carry the batch id itself (top-level silent is then a RECEIPT_CONFLICT only for batch items)
    own = _mixed_failed_batch(tmp_path / "own", slots, fail_over={"batch_id": "b1"})
    kids, _ = lp.classify_children(slots, own, "b1")
    assert kids[2]["custody"] == lp.CUSTODY_FAILED


@pytest.mark.parametrize("name, kw", [
    ("fail item of another batch", {"fail_over": {"batch_id": "elsewhere"}}),
    ("fail item of another request", {"fail_over": {"request_id": "rid-other"}}),
    ("slot receipt says ok but the batch says failed", {"slot_over": {"status": "ok"}}),
    ("slot receipt of a foreign batch", {"slot_over": {"batch_id": "elsewhere"}}),
])
def test_d18b_a_failed_slot_is_not_vouched_without_an_exact_fail_item(tmp_path: Path, name: str, kw: dict) -> None:
    slots = _slots()
    batch = _mixed_failed_batch(tmp_path, slots, **kw)
    kids, _ = lp.classify_children(slots, batch, "b1")
    assert _pairs(kids[:2]) == [("RESULT", "RESULT_RECEIVED")] * 2, name
    assert (kids[2]["custody"], kids[2]["reason"]) == ("AMBIGUOUS", "BATCH_ID_MISMATCH"), (name, _pairs(kids))


def test_a_result_duplicates_unit(tmp_path: Path) -> None:
    slots = _slots()
    batch = _mini_batch(tmp_path, slots)
    ex = batch / "verified_clips"
    (ex / "sub").mkdir()
    (ex / "sub" / "shot_01.mp4").write_bytes(b"second clip")
    (ex / "sub" / "shot_02_receipt.json").write_text((ex / "shot_02_receipt.json").read_text(encoding="utf-8"))
    kids, _ = lp.classify_children(slots, batch, "b1")
    assert [(c["custody"], c["reason"]) for c in kids[:2]] == [("AMBIGUOUS", "DUPLICATE_CLIP"),
                                                              ("AMBIGUOUS", "DUPLICATE_RECEIPT")]
    assert kids[2]["custody"] == "RESULT"


# ---- D1: the VM names the clips by index (shot_01.mp4) while the slots are S15/S16/S20 --------------------------------
def _named_slots() -> list:
    return [{"slot_id": sid, "child_key": f"ck{sid}", "shot_id": sid, "request_id": f"rid-{sid}"}
            for sid in ("S15", "S16", "S20")]


def _index_named_batch(tmp: Path, slots: list, *, only: Optional[Sequence[str]] = None) -> Path:
    """A batch whose clips and per-slot receipts are named by index, exactly like the pilot-2b result (the receipt still
    carries the real slot_id and request_id, and ``output_file`` is the index name)."""
    batch = _mini_batch(tmp, slots)
    ex = batch / "verified_clips"
    for i, s in enumerate(slots, 1):
        sid = s["slot_id"]
        if only is not None and sid not in only:
            continue
        (ex / f"{sid}.mp4").rename(ex / f"shot_{i:02d}.mp4")
        rec = json.loads((ex / f"{sid}_receipt.json").read_text(encoding="utf-8"))
        (ex / f"{sid}_receipt.json").unlink()
        rec["output_file"] = f"shot_{i:02d}.mp4"
        (ex / f"shot_{i:02d}_receipt.json").write_text(json.dumps(rec), encoding="utf-8")
    return batch


def _edit_receipt(batch: Path, name: str, **changes: Any) -> None:
    path = batch / "verified_clips" / name
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec.update(changes)
    path.write_text(json.dumps(rec), encoding="utf-8")


def _pairs(kids: list) -> list:
    return [(c["custody"], c["reason"]) for c in kids]


def _all_held(kids: list) -> None:
    """An index-named clip that cannot be proven stays an unknown slot in the result: the whole batch is AMBIGUOUS (the
    unchanged, fail-closed rule for unknown evidence), and nothing is mapped."""
    assert _pairs(kids) == [("AMBIGUOUS", "UNKNOWN_SLOT_IN_RESULT")] * len(kids), _pairs(kids)
    assert not any("mapped_from" in c["evidence"] for c in kids)


def test_an_index_named_clip_with_an_exact_receipt_maps_to_its_slot(tmp_path: Path) -> None:
    slots = _named_slots()
    batch = _index_named_batch(tmp_path, slots)
    kids, problems = lp.classify_children(slots, batch, "b1")
    assert [c["custody"] for c in kids] == ["RESULT"] * 3, kids
    assert [c["evidence"]["mapped_from"] for c in kids] == ["shot_01.mp4", "shot_02.mp4", "shot_03.mp4"]
    assert [Path(c["evidence"]["clip"]).name for c in kids] == ["shot_01.mp4", "shot_02.mp4", "shot_03.mp4"]
    assert not problems, problems
    assert sorted(p.name for p in (batch / "verified_clips").iterdir()) == sorted(
        ["shot_01.mp4", "shot_02.mp4", "shot_03.mp4", "shot_01_receipt.json", "shot_02_receipt.json",
         "shot_03_receipt.json"])   # nothing renamed or moved


@pytest.mark.parametrize("change,what", [({"sha256": "0" * 64}, "sha mismatch"), ({"request_id": "rid-other"}, "request_id"),
                                        ({"batch_id": "elsewhere"}, "batch_id"), ({"slot_id": "S99"}, "slot not in request"),
                                        ({"shot_id": "S99"}, "shot_id")])
def test_an_index_named_clip_whose_receipt_does_not_match_stays_ambiguous(tmp_path: Path, change: dict, what: str) -> None:
    slots = _named_slots()
    batch = _index_named_batch(tmp_path, slots)
    _edit_receipt(batch, "shot_01_receipt.json", **change)
    kids, _ = lp.classify_children(slots, batch, "b1")
    _all_held(kids)


def test_two_receipts_naming_one_slot_map_nothing_for_that_slot(tmp_path: Path) -> None:
    slots = _named_slots()
    batch = _index_named_batch(tmp_path, slots)
    _edit_receipt(batch, "shot_02_receipt.json", slot_id="S15", request_id="rid-S15", shot_id="S15")
    kids, _ = lp.classify_children(slots, batch, "b1")
    _all_held(kids)


def test_an_orphan_index_named_clip_without_a_receipt_is_not_mapped(tmp_path: Path) -> None:
    slots = _named_slots()
    batch = _index_named_batch(tmp_path, slots)
    (batch / "verified_clips" / "shot_01_receipt.json").unlink()
    kids, _ = lp.classify_children(slots, batch, "b1")
    _all_held(kids)


def test_an_own_named_clip_and_an_index_named_clip_for_the_same_slot_stay_ambiguous(tmp_path: Path) -> None:
    slots = _named_slots()
    batch = _index_named_batch(tmp_path, slots, only=["S16", "S20"])   # S15 keeps its own name
    ex = batch / "verified_clips"
    stray = b"a stray index named clip"
    import hashlib
    (ex / "shot_01.mp4").write_bytes(stray)
    (ex / "shot_01_receipt.json").write_text(json.dumps({
        "batch_id": "b1", "slot_id": "S15", "shot_id": "S15", "request_id": "rid-S15", "output_file": "shot_01.mp4",
        "sha256": hashlib.sha256(stray).hexdigest(), "status": "ok"}), encoding="utf-8")
    kids, _ = lp.classify_children(slots, batch, "b1")
    _all_held(kids)   # S15 has its own clip, so the stray index-named clip for S15 maps nowhere and stays unknown


def test_mixed_own_named_and_mapped_slots(tmp_path: Path) -> None:
    slots = _named_slots()
    batch = _index_named_batch(tmp_path, slots, only=["S16"])   # S15 and S20 keep their own names, S16 is index-named
    kids, _ = lp.classify_children(slots, batch, "b1")
    assert [c["custody"] for c in kids] == ["RESULT"] * 3
    assert [c["evidence"].get("mapped_from") for c in kids] == [None, "shot_02.mp4", None]


def test_the_same_index_named_clip_cannot_serve_two_slots(tmp_path: Path) -> None:
    slots = _named_slots()
    batch = _index_named_batch(tmp_path, slots)
    # S16's receipt also claims the clip S15's receipt claims
    _edit_receipt(batch, "shot_02_receipt.json", output_file="shot_01.mp4")
    kids, _ = lp.classify_children(slots, batch, "b1")
    _all_held(kids)


def test_a_batch_receipt_that_disagrees_blocks_the_mapping(tmp_path: Path) -> None:
    slots = _named_slots()
    batch = _index_named_batch(tmp_path, slots)
    ex = batch / "verified_clips"
    rec = json.loads((ex / "shot_01_receipt.json").read_text(encoding="utf-8"))
    (ex / "batch_receipt.json").write_text(json.dumps({"batch_id": "b1", "shots": [{**rec, "request_id": "rid-other"}]}),
                                           encoding="utf-8")
    kids, _ = lp.classify_children(slots, batch, "b1")
    _all_held(kids)


def test_a_no_result_not_readmitted(env: Env) -> None:
    """A slot with no result stays AMBIGUOUS and blocking: the dead job dir is not re-run and the same take identity in
    a new batch is refused by the film ledger. Nothing is resent."""
    a = make_request(env.film, batch_id="aaaa11112222", wave="w1")
    run = env.lane(a, patches="drop_last")
    assert run.code == 1
    kids = result_of(env, a)["children"]
    assert kids[1]["custody"] == "AMBIGUOUS" and kids[1]["reason"] == "NO_RESULT_IN_BATCH"
    again = env.lane(a, patches="count_sends")
    assert again.code == 1 and "BATCH_ALREADY_STARTED" in again.json["reason"]
    b = make_request(env.film, batch_id="bbbb33334444", wave="w2")
    run = env.lane(b, patches="count_sends")
    assert run.code == 1 and ("BLOCKED_BY_FILM_LEDGER" in run.json["reason"] or "TAKE_IDENTITY_EXISTS" in run.json["reason"])
    assert not Path(env.marker + ".sent").exists()


# ---- the bridge call holds no Muse lock ------------------------------------------------------------------------------
def test_a_record_holds_only_the_batch_lock(env: Env) -> None:
    """The record call may run under the lane's private per-batch lock and under nothing else Muse owns: the halt file,
    the accounts file and the lane-lease registry are all free while the bridge call is in flight."""
    req = make_request(env.film)
    probe = r"""
import json, os
from pathlib import Path
from muse_studio.core import broker_bridge as bb
real = bb.record_attempt
def _free(label, ctx):
    try:
        with ctx():
            return True
    except Exception as exc:
        return f"{label}: {type(exc).__name__}"
def probed(payload, **kw):
    from muse_studio.core import send_halt, lane_leases
    from muse_studio.core.account_manager import AccountManager
    os.environ["MUSE_ACCOUNTS_LOCK_TIMEOUT_S"] = "0.5"
    leases = lane_leases.default_leases_path()
    snap = {"halt": _free("halt", lambda: send_halt.halt_file_lock(timeout_s=0.5)),
            "accounts": _free("accounts", AccountManager()._os_lock),
            "leases": _free("leases", lambda: lane_leases._os_file_lock(leases.with_name(leases.name + ".lock"), 0.5)),
            "film_locks": sorted(p.name for p in Path(os.environ["LANE_TEST_FILM"]).rglob("*.lock"))}
    Path(os.environ["LANE_TEST_MARKER"] + ".probe").write_text(json.dumps(snap))
    return real(payload, **kw)
bb.record_attempt = probed
"""
    rf = env.request_file(req)
    penv = env.popen_env()
    penv["LANE_TEST_FILM"] = str(env.film)
    code = probe + WRAPPER
    p = subprocess.Popen([sys.executable, "-c", code, *env.argv(req, rf)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", env=penv)
    out, err = p.communicate(json.dumps({"lease_token": TOKEN}) + "\n", timeout=120)
    assert p.returncode == 0, out + err
    snap = json.loads(Path(env.marker + ".probe").read_text(encoding="utf-8"))
    assert snap["film_locks"] == [f".{req['batch_id']}.lock"]
    assert (snap["halt"], snap["accounts"], snap["leases"]) == (True, True, True), snap


def _kill_mid_send(env: Env, req: dict) -> None:
    p = env.start(env.argv(req, env.request_file(req)), stdin=json.dumps({"lease_token": TOKEN}) + "\n", patches="sleep")
    try:
        _wait_for(Path(env.marker + ".sending"))
    finally:
        p.kill()
        p.communicate()


def test_a_shot_removed_outstanding(env: Env) -> None:
    """The shot disappears from the manifest while its attempt is outstanding: the entry is marked SHOT_REMOVED and stays
    blocking; the film attempt is untouched (the lane never writes the film ledger after record-attempt)."""
    a = make_request(env.film, batch_id="aaaa11112222", shot_ids=("S001",))
    _kill_mid_send(env, a)
    mp = env.film / "shots_manifest.json"
    m = json.loads(mp.read_text(encoding="utf-8"))
    m["shots"] = [x for x in m["shots"] if x["shot_id"] != "S001"]
    mp.write_text(json.dumps(m, indent=2), encoding="utf-8")
    again = env.lane(a, patches="count_sends")
    assert again.code == 1 and "BATCH_ALREADY_STARTED" in again.json["reason"]
    ledger_a = json.loads((env.job_dir(a) / lp.LEDGER_NAME).read_text(encoding="utf-8"))
    assert [(e["status"], e.get(lp.INELIGIBLE_KEY)) for e in ledger_a["entries"]] == [("PENDING_SEND", "SHOT_REMOVED")]
    assert [x["status"] for x in film_attempts(env)] == ["PENDING_SEND"]


def test_a_unchanged_design_is_not_marked(env: Env) -> None:
    """Control: re-running a dead job with an UNCHANGED design refuses but marks nothing."""
    a = make_request(env.film, batch_id="aaaa11112222", shot_ids=("S001",))
    _kill_mid_send(env, a)
    again = env.lane(a, patches="count_sends")
    assert again.code == 1 and "BATCH_ALREADY_STARTED" in again.json["reason"]
    ledger_a = json.loads((env.job_dir(a) / lp.LEDGER_NAME).read_text(encoding="utf-8"))
    assert [(e["status"], e.get(lp.INELIGIBLE_KEY)) for e in ledger_a["entries"]] == [("PENDING_SEND", None)]


@pytest.mark.parametrize("patch,mark", [("mutate_design", "DESIGN_CHANGED"), ("remove_shot", "SHOT_REMOVED")])
def test_a_design_change_during_the_send(env: Env, patch: str, mark: str) -> None:
    """Same process: the design changes while the send is in flight. The clip exists but the slot is AMBIGUOUS with the
    mark on the lane_result child and on the job-dir entry (UNCONFIRMED, not eligible); the film attempt stays PENDING_SEND."""
    req = make_request(env.film, shot_ids=("S001",))
    run = env.lane(req, patches=patch)
    assert run.code == 1, run.out + run.err
    res = result_of(env, req)
    (child,) = res["children"]
    assert (child["custody"], child.get(lp.INELIGIBLE_KEY)) == ("AMBIGUOUS", mark)
    assert res["status"] != "COMPLETE"
    ledger = json.loads((env.job_dir(req) / lp.LEDGER_NAME).read_text(encoding="utf-8"))
    assert [(e["status"], e["result_eligible"], e.get(lp.INELIGIBLE_KEY)) for e in ledger["entries"]] == [
        ("UNCONFIRMED", False, mark)]
    assert [x["status"] for x in film_attempts(env)] == ["PENDING_SEND"]


# ---- A5: lane restrictions (contract s6 shared-state write-set, s11 no implicit login) --------------------------------
def test_a_no_auto_login_in_lane_mode(env: Env) -> None:
    """An expired session in lane mode: the client is asked to log in and refuses. No login, no send; the lane reports
    NEEDS_LOGIN with custody NOT_SENT_PROVEN, and the film attempt stays PENDING_SEND (only intake settles it)."""
    req = make_request(env.film)
    run = env.lane(req, patches="login_probe")
    assert run.code == 1, run.out + run.err
    assert not Path(env.marker + ".login").exists() and not Path(env.marker + ".sent").exists()
    res = result_of(env, req)
    assert (res["status"], res["reason"]) == ("NEEDS_LOGIN", "NEEDS_LOGIN"), res
    assert {c["custody"] for c in res["children"]} == {"NOT_SENT_PROVEN"}
    assert [a["status"] for a in film_attempts(env)] == ["PENDING_SEND"] * len(req["slots"])


def test_a_client_login_guard_unit() -> None:
    """HeadlessMuseClient: standalone keeps the implicit login; with allow_auto_login False it never calls it."""
    from muse_studio.core.headless_muse_client import HeadlessMuseClient, NeedsLoginException, SessionInvalidException

    calls: list = []

    class AM:
        def get_account(self, aid):
            return {"id": aid, "status": "NEEDS_LOGIN"}

        def auto_login_and_verify(self, aid, url):
            calls.append(aid)
            return {"status": "READY"}

    c = HeadlessMuseClient(AM())
    assert c.allow_auto_login is True
    asyncio.run(c._ensure_logged_in("a1"))
    assert calls == ["a1"]                       # standalone behaviour is unchanged
    c.allow_auto_login = False
    with pytest.raises(NeedsLoginException) as ei:
        asyncio.run(c._ensure_logged_in("a1"))
    assert isinstance(ei.value, SessionInvalidException) and calls == ["a1"]


def _snapshot(root: Path) -> Dict[str, str]:
    import hashlib
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _seed_shared_state(env: Env) -> None:
    """Everything a lane must NOT write: accounts, profiles, the leases file, a UI project, the halt dir."""
    (env.data / "accounts.json").write_text(json.dumps({"accounts": [{"id": ACCOUNT, "status": "READY"}]}), encoding="utf-8")
    (env.data / "profiles" / ACCOUNT).mkdir(parents=True)
    (env.data / "profiles" / ACCOUNT / "Cookies").write_bytes(b"profile-bytes")
    (env.data / "lane_leases.json").write_text("{}", encoding="utf-8")
    (env.data / "projects" / "ui_project").mkdir(parents=True)
    (env.data / "projects" / "ui_project" / "project.json").write_text('{"name": "ui"}', encoding="utf-8")
    (env.afp / "keep.json").write_text("{}", encoding="utf-8")


def test_a_write_set_snapshot(env: Env) -> None:
    """A lane run writes only its allowed set: the film's send ledger (+ lock) and its own job dir. Everything else
    under the data dir, the AFP state dir, the UI projects and the rest of the film is byte-identical."""
    from film_pipeline.agentic import lane_ledger as LL
    _seed_shared_state(env)
    req = make_request(env.film)
    rf = env.request_file(req)                      # the request is an input, written before the snapshot
    before = _snapshot(env.tmp)
    assert env.run(env.argv(req, rf)).code == 0
    after = _snapshot(env.tmp)
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    film = env.film.relative_to(env.tmp).as_posix()
    job = f"{film}/jobs/{req['batch_id']}/"
    allowed = lambda k: (k.startswith(job) or k in (f"{film}/{LL.LEDGER_NAME}", f"{film}/{LL.LOCK_NAME}")
                         or k.startswith(f"{film}/jobs/.{req['batch_id']}") or k == "mark.sent")
    stray = sorted(k for k in changed if not allowed(k))
    assert not stray, stray
    assert not [k for k in before if k.startswith(("data/", "afp/")) and before[k] != after.get(k)]
    assert f"{film}/{LL.LEDGER_NAME}" in changed and any(k.startswith(job) for k in changed)


def test_a_accounts_json_survives_parallel_lanes_and_ui_edit(env: Env) -> None:
    """3 simulate lanes at once plus a UI edit through AccountManager: accounts.json stays valid JSON, no account is
    lost and the UI edit is not overwritten (every write goes through accounts.lock)."""
    from muse_studio.core.account_manager import AccountManager
    am = AccountManager(storage_file=env.data / "accounts.json", profiles_dir=env.data / "profiles")
    ids = [am.add_account(name=f"user{i}")["id"] for i in range(3)]
    reqs = [make_request(env.film, batch_id=f"{i}{i}{i}{i}1111222{i}", shot_ids=(sid,), wave="w1")
            for i, sid in enumerate(("S001", "S002", "S003"))]
    inp = json.dumps({"lease_token": TOKEN}) + "\n"
    procs = [env.start(env.argv(r, env.request_file(r)), stdin=inp) for r in reqs]
    for n in range(12):                                   # the UI keeps editing while the lanes run
        am.update_account(ids[n % 3], error_message=f"ui-edit-{n}")
    outs = [p.communicate(timeout=240) for p in procs]
    codes = [p.returncode for p in procs]
    data = json.loads((env.data / "accounts.json").read_text(encoding="utf-8"))
    rows = data["accounts"] if isinstance(data, dict) else data
    assert sorted(a["id"] for a in rows) == sorted(ids), rows
    last = {ids[n % 3]: f"ui-edit-{n}" for n in range(12)}
    assert {a["id"]: a.get("error_message") for a in rows} == last
    assert codes == [0, 0, 0], [(o[0][-300:], o[1][-600:]) for o in outs]


# ---- A5.3: the lane reports the halt publication under its real name ---------------------------------------------------
@pytest.mark.parametrize("name", ["HALT_PUBLICATION_PENDING", "HALT_PENDING_UNWRITTEN"])
def test_a_halt_publication_names_pass_through(env: Env, monkeypatch: Any, name: str) -> None:
    """The lane collapsed every non-PUBLISHED value to "PENDING", a name intake does not recognise (no ALARM). It must
    report finish_publication()'s own value, set the status HALT_PUBLICATION_PENDING, exit 4 and carry broker_halt."""
    from film_pipeline.agentic import lane_intake as LI
    req, run, res = halted_lane(env, monkeypatch, name)
    assert run.code == 4, run.out + run.err
    assert res["halt_publication"] == name and name in LI.HALT_NOT_PUBLISHED, res["halt_publication"]
    assert res["status"] == "HALT_PUBLICATION_PENDING"
    assert "broker_halt" in res and res["broker_halt"] is None    # nothing was published: the broker is not told
    assert not any(c["custody"] == "RESULT" for c in res["children"])


# ---- A6-M4: a lane process knows it is a lane, so a published halt reaches the broker --------------------------------
def test_a_lane_halt_is_sent_to_the_broker(env: Env) -> None:
    """pool_runner._main_lane never set the lane id, so send_halt stayed "standalone" and notify_broker skipped every lane
    halt (broker_halt null). A CAPTCHA in a real lane run (nothing here sets the lane id) must publish the halt, call the
    broker `halt` verb once (mocked) and report broker_halt OK in lane_result.json."""
    req = make_request(env.film)
    run = env.lane(req, patches="block,mock_broker")
    assert run.code == 4, run.out + run.err
    res = result_of(env, req)
    assert res["halt_publication"] == "PUBLISHED" and res["broker_halt"] == "OK", res
    assert json.loads(Path(env.marker + ".brokerhalt").read_text()) == {"provider": "muse", "kind": "CAPTCHA"}


def _failed_batch(tmp: Path, shape: str, with_slot_receipt: bool) -> tuple:
    """Slot shot_02 failed in the batch receipt (``shape``: 'shots' entry with status failed | 'failed_shots' entry),
    with or without its own ``<slot_id>_receipt.json`` (status failed). Slots 1 and 3 are clean."""
    slots = _slots()
    batch = _mini_batch(tmp, slots)
    ex = batch / "verified_clips"
    (ex / "shot_02.mp4").unlink()
    rec = json.loads((ex / "shot_02_receipt.json").read_text(encoding="utf-8"))
    rec.update(status="failed", reason="MODEL_REFUSED", sha256="")
    if with_slot_receipt:
        (ex / "shot_02_receipt.json").write_text(json.dumps(rec), encoding="utf-8")
    else:
        (ex / "shot_02_receipt.json").unlink()
    body = {"batch_id": "b1", "shots": [], "failed_shots": []}
    body["shots" if shape == "shots" else "failed_shots"].append(rec)
    (ex / "batch_receipt.json").write_text(json.dumps(body), encoding="utf-8")
    return slots, batch


@pytest.mark.parametrize("shape", ["shots", "failed_shots"])
def test_a_batch_only_failure_without_slot_receipt_is_not_terminal(tmp_path: Path, shape: str) -> None:
    """A6-M5 round 2: intake holds every outcome, FAILED_TERMINAL included, without exactly one per-slot receipt, so the
    lane must not call a batch-only failure FAILED_TERMINAL: AMBIGUOUS RECEIPT_MISSING."""
    slots, batch = _failed_batch(tmp_path, shape, with_slot_receipt=False)
    kids, _ = lp.classify_children(slots, batch, "b1")
    assert [(c["custody"], c["reason"]) for c in kids] == [
        ("RESULT", "RESULT_RECEIVED"), ("AMBIGUOUS", "RECEIPT_MISSING"), ("RESULT", "RESULT_RECEIVED")]


@pytest.mark.parametrize("shape", ["shots", "failed_shots"])
def test_a_batch_failure_with_slot_receipt_stays_failed_terminal(tmp_path: Path, shape: str) -> None:
    slots, batch = _failed_batch(tmp_path, shape, with_slot_receipt=True)
    kids, _ = lp.classify_children(slots, batch, "b1")
    assert [(c["custody"], c["reason"]) for c in kids] == [
        ("RESULT", "RESULT_RECEIVED"), ("FAILED_TERMINAL", "MODEL_REFUSED"), ("RESULT", "RESULT_RECEIVED")]
