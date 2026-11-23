"""L48: the screen axis comes from the story bible. `preprod axis` copies it into every chunk brief and the review gate
fails any beat that contradicts it. Offline: tmp_path only, fake agents, no provider, no browser."""

import json
import re

from muse_studio import cli
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_axis as ax
from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_preprod_fast import _bible, _good_beats, _long_srt, _write
from muse_studio.tests.test_preprod_review import _finished, _load

# _bible(): Andre looks screen-right so stands screen-left facing a partner; Bryce looks screen-left, stands screen-right.


def _prepared(tmp_path):
    P = tmp_path / "proj"
    pp.prepare(P, _write(tmp_path, _long_srt()), chunk_segments=8)
    man = json.loads((P / "preprod" / "manifest.json").read_text(encoding="utf-8"))
    segs = json.loads((P / "preprod" / "segments.json").read_text(encoding="utf-8"))
    return P, man, segs


def _answer_bible(man, bible=None):
    from pathlib import Path
    Path(man["bible"]["answer"]).write_text(json.dumps(bible or _bible()), encoding="utf-8")


def _task(c):
    from pathlib import Path
    return Path(c["task"])


def _beat(**kw):
    b = {"beat_id": "B01", "chapter_id": "CH01", "scene_id": "S1", "location": "LOC_RING",
         "characters_present": ["CHAR_ANDRE", "CHAR_BRYCE"], "framing": "Medium Two-Shot",
         "action_summary": "Andre and Bryce face each other.",
         "opening_state": "Andre screen-left, Bryce screen-right, hands empty.", "dialogue": [], "narration": []}
    b.update(kw)
    return b


def _axis(beats):
    return [f for f in rv.code_checks(beats, _bible()) if f["class"] == "AXIS_MISMATCH"]


# ------------------------------------------------------------------------------------------------ briefs
def test_prepare_writes_placeholder_and_inject_copies_the_bible_axis(tmp_path, capsys):
    P, man, _ = _prepared(tmp_path)
    for c in man["chunks"]:
        assert ax.PLACEHOLDER in _task(c).read_text(encoding="utf-8")          # bible does not exist yet
    assert ax.inject_axis(P)["status"] == "no_bible"
    assert not ax.verify_briefs(P)["ok"]
    assert cli.main(["preprod", "axis", str(P), "--check"]) == 5

    _answer_bible(man)
    inj = ax.inject_axis(P)
    assert inj["status"] == "injected" and inj["changed"] == len(man["chunks"])
    for c in man["chunks"]:
        text = _task(c).read_text(encoding="utf-8")
        assert "CHAR_ANDRE (Andre Quinn): eyes point screen-right" in text and "stands screen-left" in text
        assert "CHAR_BRYCE (Bryce Holden): eyes point screen-left" in text and "stands screen-right" in text
        assert "Andre screen-left, Bryce screen-right" in text                  # location blocking copied verbatim
        assert "AXIS_MISMATCH" in text and text.count(ax.BEGIN) == 1
        assert text.index(ax.BEGIN) < text.index("Rules (read all before writing)")
    assert ax.verify_briefs(P) == {"ok": True, "problems": []}
    assert ax.inject_axis(P)["status"] == "unchanged"                           # idempotent
    assert cli.main(["preprod", "axis", str(P), "--check"]) == 0
    assert "carries the bible screen axis" in capsys.readouterr().out


def test_brief_with_reversed_axis_fails_and_a_correct_one_passes(tmp_path):
    P, man, _ = _prepared(tmp_path)
    _answer_bible(man)
    ax.inject_axis(P)
    assert cli.main(["preprod", "axis", str(P), "--check"]) == 0                # correct brief passes

    bad = _task(man["chunks"][1])                                               # agent-style reversal
    text = bad.read_text(encoding="utf-8")
    flipped = (text.replace("eyes point screen-right", "@@").replace("eyes point screen-left", "eyes point screen-right")
               .replace("@@", "eyes point screen-left"))
    assert flipped != text
    bad.write_text(flipped, encoding="utf-8")
    rep = ax.verify_briefs(P)
    assert not rep["ok"] and [p["task"] for p in rep["problems"]] == [man["chunks"][1]["chunk_id"]]
    assert "reversed or stale" in rep["problems"][0]["problem"]
    assert cli.main(["preprod", "axis", str(P), "--check"]) == 5                # fails, nothing rewritten
    assert bad.read_text(encoding="utf-8") == flipped

    assert cli.main(["preprod", "axis", str(P)]) == 0                           # code copies the bible axis back
    assert bad.read_text(encoding="utf-8") == text

    bad.write_text(re.sub(r"<!-- AXIS:BEGIN -->.*?<!-- AXIS:END -->", "", text, flags=re.S), encoding="utf-8")
    assert "no AXIS block" in ax.verify_briefs(P)["problems"][0]["problem"]


def test_plan_waves_and_agent_prompts_carry_the_bible_axis(tmp_path):
    P, man, segs = _prepared(tmp_path)
    prompts = []
    build = _good_beats(segs)
    chunks = {c["chunk_id"]: c for c in man["chunks"]}

    def fake(prompt):
        if "story bible for" in prompt:
            return json.dumps(_bible())
        cid = re.search(r"beats for (chunk_\d+)", prompt).group(1)
        prompts.append(prompt)
        return json.dumps({"chunk_id": cid, "beats": build(chunks[cid])})

    run = pp.run_with_callable(P, fake, max_workers=2, wave_size=2)
    assert not run["errors"] and prompts
    assert all("eyes point screen-right" in p and "AXIS:BEGIN" in p and "pending" not in p.split("AXIS:END")[0]
               for p in prompts)                                                # the agent reads the real axis
    assert ax.verify_briefs(P)["ok"]

    # plan_waves also repairs a stale brief before it hands the wave out
    t = _task(man["chunks"][0])
    t.write_text(t.read_text(encoding="utf-8").replace("eyes point screen-left", "eyes point screen-up"),
                 encoding="utf-8")
    assert not ax.verify_briefs(P)["ok"]
    pp.plan_waves(P, "chunks", wave_size=2)
    assert ax.verify_briefs(P)["ok"]


# ------------------------------------------------------------------------------------------------ review gate
def test_correct_axis_beats_pass():
    beats = [
        _beat(),
        _beat(beat_id="B02", action_summary="Andre looks screen-right at Bryce while Bryce looks screen-left."),
        _beat(beat_id="B03", dialogue=["Hi."], speaker="Bryce Holden", gaze="eyes screen-left, steady",
              listener_anchor="OTS_FOREGROUND", listener_side="screen-left", addressee="CHAR_ANDRE"),
        _beat(beat_id="B04", dialogue=["No."], speaker="Andre Quinn", gaze="looks screen-right",
              listener_anchor="OFF_FRAME", listener_side="screen-right", addressee="CHAR_BRYCE"),
    ]
    assert _axis(beats) == []


def test_reversed_axis_beats_are_hard_axis_mismatch():
    cases = {
        "opening_state": _beat(opening_state="Andre screen-right, Bryce screen-left, hands empty."),
        "action_gaze": _beat(action_summary="Andre looks screen-left at Bryce."),
        "gaze": _beat(dialogue=["Hi."], speaker="Bryce Holden", gaze="looks screen-right"),
        "listener_side": _beat(dialogue=["Hi."], speaker="Andre Quinn", listener_anchor="OTS_FOREGROUND",
                               listener_side="screen-left", addressee="CHAR_BRYCE"),
    }
    for name, beat in cases.items():
        found = _axis([beat])
        assert found and all(f["severity"] == "HARD" for f in found), name   # an error, not a warning
    assert {f["beat_id"] for f in _axis(list(cases.values()))} == {"B01"}


def test_axis_check_ignores_wording_that_is_not_a_position_claim():
    beats = [
        _beat(action_summary="Andre's shadow falls screen-left while he stands.", opening_state="Both stand, hands empty."),
        _beat(opening_state="Bryce in the screen-right foreground edge, hands empty."),
        _beat(characters_present=["CHAR_ANDRE"], action_summary="Andre stands alone.",
              opening_state="Andre screen-right, hands empty."),            # one person: no face-to-face claim
    ]
    assert _axis(beats) == []
    assert ax.beat_axis_findings(_beat(), {"characters": [{"id": "CHAR_X", "name": "Xan", "axis_gaze": "looking down"}]}) == []


def test_review_gate_blocks_keyframes_on_reversed_axis_and_passes_when_correct(tmp_path):
    P = _finished(tmp_path)                                                     # fixture beats follow the bible
    code, rep = rv.review_gate(P, code_only=True)
    assert rep["summary"]["hard_by_class"].get("AXIS_MISMATCH", 0) == 0 and code == 0

    beats = _load(P, "beats.json")
    beats[1]["opening_state"] = "Andre screen-right, Bryce screen-left, hands empty, mouths closed."
    (P / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    code, rep = rv.review_gate(P, code_only=True)
    assert code == rv.EXIT_REVIEW_OPEN and rep["keyframes_blocked"]
    assert rep["summary"]["hard_by_class"].get("AXIS_MISMATCH") == 2        # one finding per reversed character
    assert "AXIS_MISMATCH" in (P / "PREPROD_REVIEW.md").read_text(encoding="utf-8")
    assert cli.main(["preprod", "review", str(P), "--code-only"]) == rv.EXIT_REVIEW_OPEN
