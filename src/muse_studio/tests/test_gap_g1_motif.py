"""gap_g1_v1 F04: motif plant/payoff reaches preprod review, the director fixes it, treatment.md follows."""

import json

from muse_studio.core import gap_g1 as g1
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_director as pd
from muse_studio.core import preprod_review as rv
from muse_studio.tests.test_preprod_fast import _bible
from muse_studio.tests.test_preprod_review import _beat_mini, _bible_mini
from muse_studio.tests.test_wp_mf_preprod_director import _fake_model, _finished, _load, _prepared, _state

MOTIFS = [{"motif": "towel", "plant": "the towel on the rope", "payoff": "the towel in the dirt"},
          {"motif": "ring", "plant": "the empty ring"},
          {"motif": "boos", "payoff": "silence"},
          "a red hat"]
MOTIF_CODES = {g1.MOTIF_NO_PAYOFF, g1.MOTIF_NO_PLANT, g1.MOTIF_UNMAPPED, g1.MOTIF_ORDER}


def _mini(motifs, on=True):
    bible = _bible_mini()
    bible["world_rules"] = {"gap_g1_v1": on}
    bible["motifs"] = motifs
    return bible


def _motif_rows(bible, beats):
    return {f["fact_ref"]: f for f in rv.code_checks(beats, bible) + rv._g1_rows(bible, beats)
            if f["class"] in MOTIF_CODES}


def test_review_reports_unpaid_unplanted_and_unmapped_motifs():
    bible = _mini(g1.motif_rows({"treatment": {"motifs": MOTIFS}}))
    found = _motif_rows(bible, [_beat_mini("B01"), _beat_mini("B02")])
    assert {k: v["class"] for k, v in found.items()} == {
        "motif0": g1.MOTIF_UNMAPPED, "motif1": g1.MOTIF_NO_PAYOFF, "motif2": g1.MOTIF_NO_PLANT,
        "motif3": g1.MOTIF_NO_PAYOFF}
    assert {f["severity"] for f in found.values()} == {"WARN"}


def test_payoff_before_plant_and_unknown_beat_are_order_findings():
    base = dict(MOTIFS[0])
    bible = _mini([{**base, "plant_beat": "B02", "payoff_beat": "B01"},
                   {**base, "plant_beat": "B01", "payoff_beat": "B99"},
                   {**base, "plant_beat": "B01", "payoff_beat": "B02"}])
    found = _motif_rows(bible, [_beat_mini("B01"), _beat_mini("B02")])
    assert {k: v["class"] for k, v in found.items()} == {"motif0": g1.MOTIF_ORDER, "motif1": g1.MOTIF_ORDER}


def test_motif_op_maps_the_rows_and_clears_the_findings(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bible["world_rules"]["gap_g1_v1"] = True
    bible["motifs"] = g1.motif_rows({"treatment": {"motifs": MOTIFS[:2]}})
    first, last = beats[0]["beat_id"], beats[-1]["beat_id"]
    assert len(_motif_rows(bible, beats)) == 2
    nb, nbeats, rec, errs = pd.apply_ops(bible, beats, [
        {"op": "motif", "index": 0, "plant_beat": first, "payoff_beat": last},
        {"op": "motif", "index": 1, "payoff": "the full ring", "plant_beat": first, "payoff_beat": last}],
        segs, open_keys={})
    assert errs == [] and rec["applied"] == 2
    assert _motif_rows(nb, nbeats) == {}
    assert nb["motifs"][1]["payoff"] == "the full ring"
    assert "plant_beat" not in bible["motifs"][0]   # inputs untouched


def test_motif_op_rejects_bad_input(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    beats, bible, segs = _state(P)
    bible["world_rules"]["gap_g1_v1"] = True
    bible["motifs"] = [dict(MOTIFS[0])]
    first, last = beats[0]["beat_id"], beats[-1]["beat_id"]
    for op in ({"op": "motif", "index": 3, "plant_beat": first},
               {"op": "motif", "index": 0},
               {"op": "motif", "index": 0, "plant_beat": "B_NOPE"},
               {"op": "motif", "index": 0, "plant_beat": last, "payoff_beat": first},
               {"op": "motif", "index": 0, "payoff": "  "}):
        _, _, _, errs = pd.apply_ops(bible, beats, [op], segs, open_keys={})
        assert errs, op


def test_build_story_bible_carries_motifs_only_with_the_flag():
    ans = _bible()
    ans["treatment"]["motifs"] = MOTIFS[:1]
    assert "motifs" not in pp.build_story_bible(ans, "s.srt")
    ans["world_rules"]["gap_g1_v1"] = True
    assert pp.build_story_bible(ans, "s.srt")["motifs"] == MOTIFS[:1]


def test_finish_writes_the_patched_motifs_into_treatment_md(tmp_path):
    seed = tmp_path / "proj"
    seed.mkdir()
    (seed / "story_bible.json").write_text(json.dumps({"world_rules": {"gap_g1_v1": True}}), encoding="utf-8")
    P, segs, man = _prepared(tmp_path)
    base = _fake_model(P, segs, man)

    def call(prompt):
        out = base(prompt)
        if "story bible for" in prompt:
            ans = json.loads(out)
            ans["treatment"]["motifs"] = [{"motif": "towel", "plant": "the towel on the rope"}]
            return json.dumps(ans)
        return out

    assert not pp.run_with_callable(P, call, max_workers=2)["errors"]
    code, rep = pp.finish(P, flag_overrides={pd.FLAG: True})
    assert code == 0, rep.get("error") or rep.get("validation")
    assert _load(P, "story_bible.json")["motifs"] == [{"motif": "towel", "plant": "the towel on the rope"}]
    beats = _load(P, "beats.json")
    adir = pd.answers_dir(P)
    adir.mkdir(parents=True, exist_ok=True)
    (adir / "director_patch_r01.json").write_text(json.dumps({"round": 1, "ops": [
        {"op": "motif", "index": 0, "payoff": "the towel in the dirt", "plant_beat": beats[0]["beat_id"],
         "payoff_beat": beats[-1]["beat_id"]}]}), encoding="utf-8")
    code, rep = pp.finish(P, flag_overrides={pd.FLAG: True})
    assert code == 0, rep.get("error") or rep.get("validation")
    assert "payoff the towel in the dirt" in (P / "treatment.md").read_text(encoding="utf-8")


def test_director_task_lists_the_motifs_and_ops_only_with_the_flag(tmp_path):
    P, _, _ = _finished(tmp_path, flag=False)
    off = pd.write_director_task(P, 1, []).read_text(encoding="utf-8")
    assert "gap_g1_v1" not in off
    bible = _load(P, "story_bible.json")
    bible["world_rules"]["gap_g1_v1"] = True
    bible["motifs"] = [dict(MOTIFS[0])]
    (P / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    on = pd.write_director_task(P, 1, []).read_text(encoding="utf-8")
    assert "motifs[0]:" in on and '"op": "motif"' in on
