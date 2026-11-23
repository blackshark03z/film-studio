"""Resumable agent batching (core/preprod.py plan_waves / run_with_callable wave_size): bible, one probe, waves of N,
checkpoint on a usage-limit error. Offline: tmp_path only, no provider, no browser."""

import json
import re

from muse_studio import cli
from muse_studio.core import preprod as pp
from muse_studio.tests.test_preprod_fast import _bible, _good_beats, _long_srt, _write


def _prepared(tmp_path, chunk_segments=8):
    P = tmp_path / "proj"
    pp.prepare(P, _write(tmp_path, _long_srt()), chunk_segments=chunk_segments)
    man = json.loads((P / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    segs = json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
    return P, man, {c["chunk_id"]: c for c in man["chunks"]}, _good_beats(segs)


def _llm(chunks, build, calls, limit_on=None):
    def fake(prompt):
        if "story bible for" in prompt:
            calls.append("bible")
            return json.dumps(_bible())
        cid = re.search(r"beats for (chunk_\d+)", prompt).group(1)
        calls.append(cid)
        if limit_on and cid in limit_on:
            raise RuntimeError("You've hit your 5-hour limit (rate_limit, HTTP 429)")
        return json.dumps({"chunk_id": cid, "beats": build(chunks[cid])})
    return fake


def test_usage_limit_detector():
    assert pp.is_usage_limit_error("You've hit your 5-hour limit · resets 1:20am")
    assert pp.is_usage_limit_error(RuntimeError("HTTP 429 rate_limit"))
    assert not pp.is_usage_limit_error("JSON parse error at line 3")


def test_plan_probe_then_waves(tmp_path):
    P, man, _, _ = _prepared(tmp_path)
    n = len(man["chunks"])
    assert n >= 4
    cp = pp.plan_waves(P, "chunks", wave_size=2)
    names = [w["wave"] for w in cp["waves"]]
    assert names[:2] == ["bible", "probe"]
    assert len(cp["waves"][1]["units"]) == 1                    # one probe unit
    assert all(len(w["units"]) <= 2 for w in cp["waves"][2:])   # configurable wave size
    assert sum(len(w["units"]) for w in cp["waves"][1:]) == n   # every chunk planned exactly once
    assert (P / "preprod" / "checkpoint.json").is_file() and cp["done"] == []


def test_limit_stops_after_wave_and_resumes(tmp_path):
    P, man, chunks, build = _prepared(tmp_path)
    ids = [c["chunk_id"] for c in man["chunks"]]
    calls = []
    # wave size 2; the chunk in the second wave hits the usage limit
    stop_at = ids[2]
    run = pp.run_with_callable(P, _llm(chunks, build, calls, limit_on={stop_at}), max_workers=2, wave_size=2)
    assert run["stopped"] == "usage_limit"
    assert stop_at in run["errors"]
    assert not any(c in calls for c in ids[4:])                 # later waves never started
    cp = json.loads((P / "preprod" / "checkpoint.json").read_text(encoding="utf-8"))
    assert cp["usage_limit"] and "429" in cp["usage_limit"]["message"]
    assert ids[0] in cp["done"] and stop_at in cp["pending"]
    assert cp["next_wave"]["units"][0] == stop_at
    # resume after the reset: only unanswered chunks are asked again
    calls2 = []
    run2 = pp.run_with_callable(P, _llm(chunks, build, calls2), max_workers=2, wave_size=2)
    assert "stopped" not in run2 and not run2["errors"]
    assert "bible" not in calls2                                # a valid bible answer is never re-asked
    assert not any(c in calls2 for c in cp["done"] if c != "bible")
    assert run2["checkpoint"]["pending"] == []


def test_waves_cli_resume_and_exit_codes(tmp_path, capsys):
    P, man, chunks, build = _prepared(tmp_path)
    assert cli.main(["preprod", "waves", str(P), "--wave-size", "3"]) == 1
    out = capsys.readouterr().out
    assert "next wave bible" in out
    # answer the bible and the probe by hand, as subagents would
    pdir = P / "preprod"
    (pdir / "answers" / "bible.json").write_text(json.dumps(_bible()), encoding="utf-8")
    first = man["chunks"][0]
    (pdir / "answers" / f"{first['chunk_id']}.json").write_text(
        json.dumps({"chunk_id": first["chunk_id"], "beats": build(first)}), encoding="utf-8")
    assert cli.main(["preprod", "waves", str(P), "--wave-size", "3", "--limit-hit", "5-hour limit, resets 1:20am"]) == 1
    out = capsys.readouterr().out
    assert "usage limit hit" in out and "next wave W1" in out
    cp = json.loads((pdir / "checkpoint.json").read_text(encoding="utf-8"))
    assert cp["done"] == [first["chunk_id"]] and len(cp["waves"][0]["units"]) <= 3
    # answer everything left: nothing pending, exit 0, stale limit note cleared
    for c in man["chunks"][1:]:
        (pdir / "answers" / f"{c['chunk_id']}.json").write_text(
            json.dumps({"chunk_id": c["chunk_id"], "beats": build(c)}), encoding="utf-8")
    assert cli.main(["preprod", "waves", str(P)]) == 0
    cp = json.loads((pdir / "checkpoint.json").read_text(encoding="utf-8"))
    assert cp["pending"] == [] and cp["usage_limit"] is None


def test_rejected_answer_is_pending_again(tmp_path):
    P, man, chunks, build = _prepared(tmp_path)
    calls = []
    pp.run_with_callable(P, _llm(chunks, build, calls), max_workers=2)
    bad = man["chunks"][1]["chunk_id"]
    (P / "preprod" / "answers" / f"{bad}.json").write_text(json.dumps({"chunk_id": bad, "beats": []}), encoding="utf-8")
    assert pp.finish(P)[0] == 3 and bad in pp.validate_answers(P)["rejected"]
    cp = pp.plan_waves(P, "chunks", wave_size=4)
    assert cp["pending"] == [bad] and cp["next_wave"]["units"] == [bad]
