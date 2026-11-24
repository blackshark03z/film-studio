"""S5 (MERGE_INVENTORY A3): the stills lane, `pool_runner keyframes --batch-request ...` (contract afp-muse-lane/1).

A stills batch (kind=stills, at most 4 slots) is produced through Muse's existing keyframe path
(`HeadlessMuseClient.generate_keyframes_batch`): the same order of gates as a video batch (manifest, halt, broker check,
capacity, lease guard, film-ledger PENDING_SEND, one send, classify, design marks), the same receipts and custody values,
with `keyframes/<slot>.png` + `<slot>_receipt.json` + `kf_receipt.json` in place of the clip files.

Everything is `--simulate` or a stub client on a scratch film project (the Round A harness): zero real sends, no browser,
no provider, the real halt file / accounts are never touched.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, List

import pytest

from muse_studio.core import job_dir as jd
from muse_studio.core import lane_producer as lp
from muse_studio.tests.test_round_a_lane_muse import (ACCOUNT, TOKEN, Env, _mini_batch, _slots, film_ledger,
                                                     make_request, result_of)

BATCH = "5a5b5c5d5e5f"


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def ref_png(env: Env, name: str = "ref_face.png") -> dict:
    """A reference image outside the film (AFP's frozen copy stands in), named by absolute path + sha256."""
    from PIL import Image
    p = env.tmp / "afp_frozen" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (len(name) * 7 % 255, 90, 30)).save(p)
    return {"role": "ref", "path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}


def stills_request(env: Env, shot_ids=("S001", "S003"), batch_id: str = BATCH, **over: Any) -> dict:
    req = make_request(env.film, batch_id=batch_id, shot_ids=shot_ids, kind="stills")
    for i, slot in enumerate(req["slots"]):
        slot["still"] = {"prompt": f"a still for {slot['shot_id']}", "aspect_ratio": "16:9",
                         "refs": [ref_png(env, f"ref_{i}.png")]}
    req.update(over)
    return req


def lane(env: Env, req: dict, *extra: str, sub: str = "keyframes", patches: str = "", simulate: bool = True):
    argv = env.argv(req, env.request_file(req), *extra, simulate=simulate)
    argv[0] = sub
    if sub == "keyframes":   # the keyframes subcommand has no --max-rounds (one send per lane run anyway)
        i = argv.index("--max-rounds")
        del argv[i:i + 2]
    return env.run(argv, patches=patches)


def batch_dir(env: Env, req: dict) -> Path:
    return env.job_dir(req) / "BATCHES_V2" / req["batch_id"]


def sent(env: Env) -> bool:
    return Path(env.marker + ".sent").exists()


# ---- prepare -> lane run -> receipts -> reclassify ---------------------------------------------------------------------
def test_stills_lane_end_to_end(env: Env) -> None:
    req = stills_request(env)
    run = lane(env, req, patches="count_sends")
    assert run.code == 0, run.out + run.err
    assert Path(env.marker + ".sent").read_text() == req["batch_id"]        # exactly one send, through the keyframe path
    res = result_of(env, req)
    assert res["status"] == "COMPLETED", res
    assert [(c["slot_id"], c["request_id"], c["custody"]) for c in res["children"]] == \
        [(s["slot_id"], s["request_id"], "RESULT") for s in req["slots"]]
    jdir = env.job_dir(req)
    # the job dir froze the stills inputs (prompt, aspect, job-dir copies of the refs) before the send
    si = json.loads((jdir / jd.STILLS_INPUTS_NAME).read_text(encoding="utf-8"))
    assert si["batch_id"] == req["batch_id"] and sorted(si["slots"]) == [s["slot_id"] for s in req["slots"]]
    for slot in req["slots"]:
        e = si["slots"][slot["slot_id"]]
        assert e["prompt"] == slot["still"]["prompt"] and e["aspect_ratio"] == "16:9"
        assert e["ref_sha256"] == [r["sha256"] for r in slot["still"]["refs"]]
        assert all(Path(r).is_relative_to(jdir) for r in e["refs"])
    # one image + one receipt per slot, a batch receipt, no clip, no stand-in names
    out = batch_dir(env, req) / lp.OUTPUT_FOLDER["stills"]
    assert sorted(p.name for p in out.glob("*.png")) == sorted(f"{s['slot_id']}.png" for s in req["slots"])
    assert not list(batch_dir(env, req).rglob("*.mp4"))
    kf = json.loads((out / "kf_receipt.json").read_text(encoding="utf-8"))
    assert kf["batch_id"] == req["batch_id"]
    for slot in req["slots"]:
        rec = json.loads((out / f"{slot['slot_id']}_receipt.json").read_text(encoding="utf-8"))
        assert (rec["slot_id"], rec["request_id"], rec["shot_id"], rec["batch_id"]) == \
            (slot["slot_id"], slot["request_id"], slot["shot_id"], req["batch_id"])
        assert rec["sha256"] == hashlib.sha256((out / f"{slot['slot_id']}.png").read_bytes()).hexdigest()
    # the film ledger recorded one PENDING_SEND attempt per slot before the send, like a video batch
    attempts = [a for e in film_ledger(env)["entries"] for a in e["attempts"]]
    assert sorted(a["slot_id"] for a in attempts) == sorted(s["slot_id"] for s in req["slots"])
    # recovery: reclassifying the job dir from disk gives the same custody
    again = lp.reclassify_job(jdir, film_project=env.film)
    assert {k: v[0] for k, v in again["after"].items()} == {s["slot_id"]: "RESULT" for s in req["slots"]}, again
    assert TOKEN not in run.out + run.err


def test_stills_tampered_image_is_not_a_result(env: Env) -> None:
    """A stills image whose bytes no longer match its receipt is never RESULT (same integrity rule as a clip)."""
    req = stills_request(env)
    assert lane(env, req).code == 0
    png = batch_dir(env, req) / "keyframes" / f"{req['slots'][0]['slot_id']}.png"
    png.write_bytes(b"tampered still bytes" * 100)
    again = lp.reclassify_job(env.job_dir(req), film_project=env.film)
    custody = {k: v[0] for k, v in again["after"].items()}
    assert custody[req["slots"][0]["slot_id"]] != "RESULT" and custody[req["slots"][1]["slot_id"]] == "RESULT"


def test_stills_real_mode_goes_through_broker_check_and_lease_guard(env: Env, monkeypatch: Any) -> None:
    """Non-simulate run with a stub client (no browser): one broker check before the Enter, the lease guard is passed to
    the keyframe sender and honoured, marks after the Enter; same custody as a video batch."""
    monkeypatch.setenv("LANE_TEST_ACCOUNT", ACCOUNT)
    monkeypatch.setenv("LANE_TEST_TOKEN", TOKEN)
    req = stills_request(env)
    run = lane(env, req, patches="real_stub,fake_broker", simulate=False)
    assert run.code == 0, run.out + run.err
    log = [json.loads(x) for x in Path(env.marker + ".bridge").read_text(encoding="utf-8").splitlines()]
    assert [r["fn"] for r in log] == ["check", "mark", "mark"]
    assert log[0]["entered"] is False and log[0]["child_keys"] == [s["child_key"] for s in req["slots"]]
    assert all(r["entered"] and r["state"] == "AMBIGUOUS" for r in log[1:])
    res = result_of(env, req)
    assert res["status"] == "COMPLETED" and [c["custody"] for c in res["children"]] == ["RESULT", "RESULT"]
    assert [a["status"] for e in film_ledger(env)["entries"] for a in e["attempts"]] == ["PENDING_SEND"] * 2
    assert TOKEN not in run.out + run.err


# ---- refusals: nothing is sent --------------------------------------------------------------------------------------
def test_kind_and_subcommand_must_match(env: Env) -> None:
    stills = stills_request(env)
    run = lane(env, stills, sub="videos", patches="count_sends")
    assert run.code == 1 and run.json["status"] == "REFUSED" and "LANE_KIND_MISMATCH" in run.json["reason"], run.out
    video = make_request(env.film, batch_id="0a0b0c0d0e0f")
    run = lane(env, video, sub="keyframes", patches="count_sends")
    assert run.code == 1 and "LANE_KIND_MISMATCH" in run.json["reason"], run.out
    assert not sent(env) and not env.job_dir(stills).exists() and not env.job_dir(video).exists()


@pytest.mark.parametrize("mutate,code", [
    (lambda r: r["slots"][0]["still"].update(aspect_ratio="4:3"), "REQUEST_INVALID"),
    (lambda r: r["slots"][0]["still"].update(prompt="  "), "REQUEST_INVALID"),
    (lambda r: r["slots"][0]["still"].update(refs=r["slots"][0]["still"]["refs"] * 5), "REQUEST_INVALID"),
    (lambda r: r["slots"][0]["still"]["refs"][0].update(path="relative/ref.png"), "REQUEST_INVALID"),
    (lambda r: r["slots"][0].pop("still"), "REQUEST_INVALID"),
    (lambda r: r["slots"][0]["still"]["refs"][0].update(role="first_frame"), "REQUEST_INVALID"),
    (lambda r: r["slots"][0].update(slot_id="kf"), "REQUEST_INVALID"),   # kf_receipt.json is the batch receipt
    (lambda r: r["slots"][0].update(slot_id="KF"), "REQUEST_INVALID"),   # same file on Windows
    (lambda r: r["slots"][0]["still"]["refs"][0].update(sha256="0" * 64), "STALE_INPUT"),
    (lambda r: r["slots"][0]["still"]["refs"][0].update(path=r["slots"][0]["still"]["refs"][0]["path"] + ".gone"),
     "INPUT_MISSING"),
])
def test_bad_still_spec_is_refused_before_any_send(env: Env, mutate: Any, code: str) -> None:
    req = stills_request(env)
    mutate(req)
    run = lane(env, req, patches="count_sends")
    assert run.code == 1, run.out + run.err
    assert run.json["reason"].startswith(code + ":"), run.out
    assert not sent(env) and not (env.job_dir(req) / "BATCHES_V2").exists()
    assert all(c["custody"] == "NOT_SENT_PROVEN" for c in result_of(env, req)["children"])


def test_still_on_a_video_slot_is_refused(env: Env, tmp_path: Path) -> None:
    req = make_request(env.film, batch_id="0a0b0c0d0e0f")
    req["slots"][0]["still"] = {"prompt": "x", "aspect_ratio": "16:9", "refs": []}
    with pytest.raises(jd.JobDirError) as exc:
        jd.build_job_dir(env.film, env.request_file(req))
    assert exc.value.code == "REQUEST_INVALID"


def test_tampered_stills_inputs_refuse_not_sent(env: Env) -> None:
    """A frozen reference that changes after the job-dir build: STILLS_INPUTS_UNREADABLE, NOT_SENT, no ledger attempt."""
    req = stills_request(env)
    run = lane(env, req, patches="count_sends,tamper_stills_inputs")
    assert run.code != 0, run.out + run.err
    res = result_of(env, req)
    assert res["status"] == "REFUSED" and res["reason"].startswith("STILLS_INPUTS_UNREADABLE"), res
    assert all(c["custody"] == "NOT_SENT_PROVEN" for c in res["children"])
    assert not sent(env)
    assert not [a for e in (film_ledger(env) or {}).get("entries", []) for a in e["attempts"]]


def test_load_stills_inputs_refuses_what_it_cannot_prove(env: Env) -> None:
    req = stills_request(env)
    jd.build_job_dir(env.film, env.request_file(req))
    jdir = env.job_dir(req)
    slots = req["slots"]
    ok = lp.load_stills_inputs(jdir, slots, req["batch_id"])
    assert ok is not None and sorted(ok) == [s["slot_id"] for s in slots]
    assert lp.load_stills_inputs(jdir, slots, "ffffffffffff") is None                 # another batch
    assert lp.load_stills_inputs(jdir, [*slots, {**slots[0], "slot_id": "shot_09"}], req["batch_id"]) is None
    (jdir / jd.STILLS_INPUTS_NAME).write_text("{not json", encoding="utf-8")
    assert lp.load_stills_inputs(jdir, slots, req["batch_id"]) is None


def test_stills_cap_is_four_slots(env: Env) -> None:
    """A stills batch holds at most 4 slots (a video batch 6): a 5-slot stills request is refused, nothing written."""
    req = stills_request(env)
    req["slots"] = [{**req["slots"][0], "slot_id": f"shot_{i:02d}", "child_key": f"{BATCH}:k{i}",
                     "request_id": f"{BATCH}-r{i}", "shot_id": f"S{i:03d}"} for i in range(1, 6)]
    run = lane(env, req, patches="count_sends")
    assert run.code == 1 and "TOO_MANY_SLOTS" in run.json["reason"], run.out
    assert not sent(env) and not env.job_dir(req).exists()
    four = {**req, "slots": req["slots"][:4]}
    assert len(lp.validate_lane_request(four, film_project=env.film, job_dir=env.job_dir(req), account_id=ACCOUNT)) == 4


@pytest.mark.parametrize("flag", ["--include-setups", "--include-turnarounds"])
def test_keyframe_only_flags_are_refused_in_lane_mode(env: Env, flag: str) -> None:
    req = stills_request(env)
    run = lane(env, req, flag, patches="count_sends")
    assert run.code == 1 and run.json["status"] == "REFUSED" and run.json["code"] == "LANE_FLAG_REFUSED", run.out + run.err
    assert not sent(env) and not env.job_dir(req).exists()


# ---- halt / CAPTCHA ---------------------------------------------------------------------------------------------------
def test_stills_captcha_halts_the_lane(env: Env) -> None:
    """A CAPTCHA on the keyframe send publishes the halt (scratch halt file), tells the (mocked) broker, exits 4; no
    child is RESULT and no image is left."""
    req = stills_request(env)
    run = lane(env, req, patches="block,mock_broker")
    assert run.code == 4, run.out + run.err
    res = result_of(env, req)
    assert res["status"] == "HALTED" and res["halt_publication"] == "PUBLISHED" and res["broker_halt"] == "OK", res
    assert not any(c["custody"] == "RESULT" for c in res["children"])
    assert not list(batch_dir(env, req).rglob("*.png"))


def test_halt_publication_pending_on_stills(env: Env, monkeypatch: Any) -> None:
    monkeypatch.setenv("MUSE_HALT_PENDING_WINDOW_S", "0.5")
    req = stills_request(env)
    run = lane(env, req, patches="block,lock_held")
    assert run.code == 4, run.out + run.err
    res = result_of(env, req)
    assert res["status"] == "HALT_PUBLICATION_PENDING" and res["halt_publication"] == "HALT_PUBLICATION_PENDING"
    assert not any(c["custody"] == "RESULT" for c in res["children"])


# ---- video unchanged --------------------------------------------------------------------------------------------------
def test_video_batch_unchanged(env: Env) -> None:
    req = make_request(env.film)
    run = lane(env, req, sub="videos", patches="count_sends")
    assert run.code == 0, run.out + run.err
    res = result_of(env, req)
    assert res["status"] == "COMPLETED" and [c["custody"] for c in res["children"]] == ["RESULT", "RESULT"]
    out = batch_dir(env, req) / "verified_clips"
    assert sorted(p.name for p in out.glob("*.mp4")) == sorted(f"{s['slot_id']}.mp4" for s in req["slots"])
    assert not (env.job_dir(req) / jd.STILLS_INPUTS_NAME).exists() and not list(batch_dir(env, req).rglob("*.png"))
    assert "still" not in json.loads(env.request_file(req).read_text(encoding="utf-8"))["slots"][0]


# ---- receipt names / batch identity (Codex S5 r1) --------------------------------------------------------------------
def test_video_slot_named_kf_keeps_its_own_receipt(tmp_path: Path) -> None:
    """In a video batch kf_receipt.json is the per-slot receipt of a slot named "kf", never a batch receipt."""
    slots = [{"slot_id": "kf", "child_key": "ck", "shot_id": "S001", "request_id": "rid"}]
    kids, problems = lp.classify_children(slots, _mini_batch(tmp_path, slots), "b1")
    assert [(c["custody"], c["reason"]) for c in kids] == [("RESULT", "RESULT_RECEIVED")] and not problems


def _mini_stills(tmp: Path, slots: list, kf_batch_id: str = "b1", item_batch_id: Any = None,
                 empty_kf: bool = False) -> Path:
    out = tmp / "batch"
    ex = out / lp.OUTPUT_FOLDER["stills"]
    ex.mkdir(parents=True)
    (out / "integrity_failed.json").write_text(json.dumps({"clips": []}), encoding="utf-8")
    items = []
    for s in slots:
        data = b"PNG-still-" + s["slot_id"].encode() * 50
        (ex / f"{s['slot_id']}.png").write_bytes(data)
        rec = {"batch_id": "b1", "slot_id": s["slot_id"], "shot_id": s["shot_id"], "request_id": s["request_id"],
               "output_file": f"{s['slot_id']}.png", "sha256": hashlib.sha256(data).hexdigest(), "status": "ok"}
        (ex / f"{s['slot_id']}_receipt.json").write_text(json.dumps(rec), encoding="utf-8")
        items.append({k: rec[k] for k in ("slot_id", "request_id", "output_file", "sha256")})
        if item_batch_id is not None:
            items[-1]["batch_id"] = item_batch_id
    kf = {"batch_id": kf_batch_id, "keyframes": [] if empty_kf else items, "failed_keyframes": []}
    (ex / "kf_receipt.json").write_text(json.dumps(kf), encoding="utf-8")
    return out


def test_stills_kf_receipt_of_another_batch_is_a_conflict(tmp_path: Path) -> None:
    slots = _slots()[:2]
    kids, _ = lp.classify_children(slots, _mini_stills(tmp_path / "ok", slots), "b1", kind="stills")
    assert [c["custody"] for c in kids] == ["RESULT", "RESULT"]
    for name, extra in (("bad", {}), ("items_claim_b1", {"item_batch_id": "b1"}), ("empty", {"empty_kf": True})):
        kids, problems = lp.classify_children(slots, _mini_stills(tmp_path / name, slots, "elsewhere", **extra), "b1",
                                              kind="stills")
        assert [(c["custody"], c["reason"]) for c in kids] == [("AMBIGUOUS", "RECEIPT_CONFLICT")] * 2, name
        assert any("another batch" in p for p in problems), name


# ---- V6: received stills are downscaled to 1280x720 -----------------------------------------------------------------
def _real_stills(tmp: Path, slots: list, sizes: dict) -> Path:
    """Like _mini_stills but with real PNGs of the given (w, h) per slot id and matching receipts."""
    from PIL import Image
    out = tmp / "batch"
    ex = out / lp.OUTPUT_FOLDER["stills"]
    ex.mkdir(parents=True)
    (out / "integrity_failed.json").write_text(json.dumps({"clips": []}), encoding="utf-8")
    items = []
    for s in slots:
        img = ex / f"{s['slot_id']}.png"
        Image.new("RGB", sizes[s["slot_id"]], (40, 90, 160)).save(img, format="PNG")
        rec = {"batch_id": "b1", "slot_id": s["slot_id"], "shot_id": s["shot_id"], "request_id": s["request_id"],
               "output_file": img.name, "sha256": hashlib.sha256(img.read_bytes()).hexdigest(), "status": "ok"}
        (ex / f"{s['slot_id']}_receipt.json").write_text(json.dumps(rec), encoding="utf-8")
        items.append({k: rec[k] for k in ("slot_id", "request_id", "output_file", "sha256")})
    (ex / "kf_receipt.json").write_text(json.dumps({"batch_id": "b1", "keyframes": items, "failed_keyframes": []}),
                                        encoding="utf-8")
    return out


def _size(path: Path):
    from PIL import Image
    with Image.open(path) as im:
        return im.size


def test_downscale_keyframes_resizes_and_keeps_the_receipt_chain(tmp_path: Path) -> None:
    slots = _slots()[:3]
    sizes = {slots[0]["slot_id"]: (2048, 1152), slots[1]["slot_id"]: (1280, 720), slots[2]["slot_id"]: (2000, 1500)}
    batch = _real_stills(tmp_path, slots, sizes)
    ex = batch / lp.OUTPUT_FOLDER["stills"]
    before = {s["slot_id"]: (ex / f"{s['slot_id']}.png").read_bytes() for s in slots}
    res = lp.downscale_keyframes(batch)
    assert res == {"resized": [f"{slots[0]['slot_id']}.png"], "errors": []}
    assert _size(ex / f"{slots[0]['slot_id']}.png") == (1280, 720)
    assert (ex / f"{slots[1]['slot_id']}.png").read_bytes() == before[slots[1]["slot_id"]]   # already small
    assert (ex / f"{slots[2]['slot_id']}.png").read_bytes() == before[slots[2]["slot_id"]]   # not 16:9
    assert not list(ex.glob(".*.tmp.*"))
    new_sha = hashlib.sha256((ex / f"{slots[0]['slot_id']}.png").read_bytes()).hexdigest()
    rec = json.loads((ex / f"{slots[0]['slot_id']}_receipt.json").read_text(encoding="utf-8"))
    assert rec["sha256"] == new_sha and rec["original_sha256"] == hashlib.sha256(before[slots[0]["slot_id"]]).hexdigest()
    assert rec["downscaled_from"] == "2048x1152"
    kf = json.loads((ex / "kf_receipt.json").read_text(encoding="utf-8"))
    assert {i["slot_id"]: i["sha256"] for i in kf["keyframes"]}[slots[0]["slot_id"]] == new_sha
    kids, problems = lp.classify_children(slots, batch, "b1", kind="stills")
    assert [c["custody"] for c in kids] == ["RESULT"] * 3 and not problems


def test_downscale_keyframes_leaves_an_unproven_image_alone(tmp_path: Path) -> None:
    slots = _slots()[:1]
    sid = slots[0]["slot_id"]
    batch = _real_stills(tmp_path, slots, {sid: (2048, 1152)})
    ex = batch / lp.OUTPUT_FOLDER["stills"]
    rec_path = ex / f"{sid}_receipt.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    rec["sha256"] = "0" * 64                      # image no longer matches what Muse's receipt says
    rec_path.write_text(json.dumps(rec), encoding="utf-8")
    before = (ex / f"{sid}.png").read_bytes()
    assert lp.downscale_keyframes(batch) == {"resized": [], "errors": []}
    assert (ex / f"{sid}.png").read_bytes() == before


def test_downscale_keyframes_can_be_switched_off(tmp_path: Path, monkeypatch) -> None:
    slots = _slots()[:1]
    sid = slots[0]["slot_id"]
    batch = _real_stills(tmp_path, slots, {sid: (2048, 1152)})
    monkeypatch.setattr(lp, "KEYFRAME_DOWNSCALE_ENABLED", False)
    assert lp.downscale_keyframes(batch) == {"resized": [], "errors": []}
    assert _size(batch / lp.OUTPUT_FOLDER["stills"] / f"{sid}.png") == (2048, 1152)
    kids, _ = lp.classify_children(slots, batch, "b1", kind="stills")
    assert [c["custody"] for c in kids] == ["RESULT"]


def test_downscale_keyframes_never_raises_on_a_missing_batch(tmp_path: Path) -> None:
    assert lp.downscale_keyframes(tmp_path / "nothing") == {"resized": [], "errors": []}
