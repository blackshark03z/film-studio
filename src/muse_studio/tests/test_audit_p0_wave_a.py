"""Wave A P0 Regression & Negative-Control Suite (GPT 6.3 Astra Stable-195 Audit on DEV).

Covers:
- G10: Preprod review gate fail-closed across missing/code-only/pending/rejected/stale states in both
  `preprod_review.keyframes_block()` and `lane_autopilot.keyframes_block()`.
- G03: SRT coverage union span, mid-story gap detection, per-cue accountability, and short-film (<10m) runtime floor.
- G06 & L0046: `must_show` role-reversal & negation detection, `No.` sentence boundary vs `No. 12`, long `[stage action]`
  tags (>40 chars), speaker-prefix stripping (`MARA:` / `ELIAS:`), and dialogue stage-direction leak guard.
- G09 & G11/G16: `prop_insert` at-rest prompt parity without `blocking_v1` (never mixing `"no hands"` with `"The visible hand"`),
  `restage_red` dropped-evidence detection, and truthful `SILENT_ACTION` labeling (never fake `VO:` in view/animatic).
"""
from __future__ import annotations

import json
from pathlib import Path

from film_pipeline.agentic import lane_autopilot as la
from muse_studio.core import preprod as pp
from muse_studio.core import preprod_review as rv
from muse_studio.core.animatic_builder import AnimaticBuilder
from muse_studio.core.screenplay_compiler import ScreenplayCompiler
from muse_studio.core.srt_normalizer import SRTNormalizer


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- G10: Keyframes Gate
def test_g10_keyframes_block_fail_closed_across_pending_code_only_unreviewed_and_stale(tmp_path: Path) -> None:
    # 1. Truly empty non-preprod dir remains backward-compatible ("")
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert rv.keyframes_block(empty_dir) == ""
    assert la.keyframes_block(empty_dir) == ""

    # 2. Unreviewed preprod film (preprod/manifest.json + shots_manifest.json, NO PREPROD_REVIEW.json) MUST block!
    unrev = tmp_path / "unreviewed_preprod"
    _write_json(unrev / "preprod" / "manifest.json", {"schema_version": "preprod/1"})
    _write_json(unrev / "shots_manifest.json", {"shots": [{"shot_id": "S001"}]})
    blk_unrev_m = rv.keyframes_block(unrev)
    blk_unrev_a = la.keyframes_block(unrev)
    assert blk_unrev_m and blk_unrev_m == blk_unrev_a

    # 3. Exact `before_lenses/film` bug: stale code_only=True, keyframes_blocked=False + 3 pending lens tasks in review_state.json
    pending = tmp_path / "before_lenses"
    _write_json(pending / "preprod" / "manifest.json", {"schema_version": "preprod/1"})
    _write_json(pending / "PREPROD_REVIEW.json", {
        "code_only": True,
        "keyframes_blocked": False,
        "summary": {"hard_open": 0, "warn": 5},
    })
    _write_json(pending / "preprod" / "review" / "review_state.json", {
        "prepared_epoch": 2000000000.0,
        "chapters": ["CH01"],
        "lens_tasks": [
            {"lens": "continuity", "chapter_id": "CH01", "answer": str(pending / "preprod" / "answers" / "review_continuity_CH01.json"), "exists": False},
            {"lens": "story_flow", "chapter_id": "CH01", "answer": str(pending / "preprod" / "answers" / "review_story_flow_CH01.json"), "exists": False},
            {"lens": "generability", "chapter_id": "CH01", "answer": str(pending / "preprod" / "answers" / "review_generability_CH01.json"), "exists": False},
        ],
        "chapter_hashes": {"CH01": "abc123"},
        "bible_hash": "def456",
    })
    blk_pend_m = rv.keyframes_block(pending)
    blk_pend_a = la.keyframes_block(pending)
    assert blk_pend_m and "pending" in blk_pend_m.lower()
    assert blk_pend_m == blk_pend_a

    # 4. review_prepare() MUST immediately update PREPROD_REVIEW.json to keyframes_blocked=True, lens_pending=True
    prep_dir = tmp_path / "prep_writes_block"
    bible = {
        "story_id": "g10_prep",
        "world_rules": {},
        "characters": [{"id": "CHAR_A", "name": "Mara", "look_verbatim": "Woman in coat.", "anchor_image": "CHAR_A.png"}],
        "locations": [{"id": "LOC_1", "name": "Annex", "look_verbatim": "Records room."}],
    }
    beats = [{
        "beat_id": "B001", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_1",
        "characters_present": ["CHAR_A"], "framing": "Medium Shot", "action_summary": "Mara waits calmly.",
        "opening_state": "Mara standing still.", "gaze": "screen-right",
    }]
    manifest = {"shots": [{"shot_id": "S001", "beat_id": "B001", "generability": {"level": "GREEN"}}]}
    _write_json(prep_dir / "story_bible.json", bible)
    _write_json(prep_dir / "beats.json", beats)
    _write_json(prep_dir / "shots_manifest.json", manifest)
    _write_json(prep_dir / "PREPROD_REVIEW.json", {"code_only": True, "keyframes_blocked": False, "summary": {"hard_open": 0}})
    rv.review_prepare(prep_dir)
    rep_after_prep = json.loads((prep_dir / "PREPROD_REVIEW.json").read_text(encoding="utf-8"))
    assert rep_after_prep.get("keyframes_blocked") is True
    assert rep_after_prep.get("lens_pending") is True
    assert rv.keyframes_block(prep_dir)
    assert la.keyframes_block(prep_dir) == rv.keyframes_block(prep_dir)

    # 5. review_gate() with review_s1_v1 OFF and missing lens answers MUST still set keyframes_blocked=True
    code_wait, rep_wait = rv.review_gate(prep_dir, code_only=False)
    assert code_wait == rv.EXIT_REVIEW_WAITING
    assert rep_wait.get("keyframes_blocked") is True
    assert rv.keyframes_block(prep_dir)

    # 6. Full clean review passes, then editing beats.json makes keyframes_block() fail-closed (stale!)
    state = json.loads((prep_dir / "preprod" / "review" / "review_state.json").read_text(encoding="utf-8"))
    for t in state["lens_tasks"]:
        _write_json(Path(t["answer"]), {"lens": t["lens"], "chapter_id": t["chapter_id"], "findings": []})
    code_ok, rep_ok = rv.review_gate(prep_dir, code_only=False)
    assert code_ok == 0 and rep_ok.get("keyframes_blocked") is False
    assert rv.keyframes_block(prep_dir) == ""
    assert la.keyframes_block(prep_dir) == ""

    # Mutate beats.json after approval -> stale hash detected by BOTH keyframes_block() implementations!
    beats[0]["action_summary"] = "Mara suddenly walks out to a different city."
    _write_json(prep_dir / "beats.json", beats)
    blk_stale_m = rv.keyframes_block(prep_dir)
    blk_stale_a = la.keyframes_block(prep_dir)
    assert blk_stale_m and "stale" in blk_stale_m.lower()
    assert blk_stale_m == blk_stale_a


# --------------------------------------------------------------------------- G03: SRT Coverage
def test_g03_srt_coverage_blocks_two_spans_middle_drop_and_reports_union_coverage(tmp_path: Path) -> None:
    srt_p = tmp_path / "five_min.srt"
    blocks = []
    for idx in range(1, 31):
        t0 = (idx - 1) * 10
        t1 = idx * 10
        blocks.append(f"{idx}\n00:{t0 // 60:02d}:{t0 % 60:02d},000 --> 00:{t1 // 60:02d}:{t1 % 60:02d},000\nCue {idx} line of story content.\n")
    srt_p.write_text("\n".join(blocks), encoding="utf-8")

    # Negative control: only 0-5s and 295-300s (10s out of 300s = 3.3% real union coverage!)
    bad = SRTNormalizer.audit_srt_coverage(
        srt_p,
        [
            {"beat_id": "B001", "source_start_s": 0.0, "source_end_s": 5.0, "duration_s": 5.0, "target_trim_duration_s": 3.5},
            {"beat_id": "B002", "source_start_s": 295.0, "source_end_s": 300.0, "duration_s": 5.0, "target_trim_duration_s": 3.5},
        ],
    )
    assert bad["passed"] is False
    assert bad["union_coverage_pct"] < 10.0
    assert any("UNCOVERED_SRT_GAP" in e or "LOW_UNION_COVERAGE" in e or "ADAPTATION_TOO_SHORT" in e for e in bad["errors"])
    assert bad["uncovered_cues_count"] >= 25

    # Positive control: continuous coverage across all 30 cues with realistic adapted duration
    good_beats = [
        {
            "beat_id": f"B{idx:03d}",
            "source_start_s": float((idx - 1) * 10),
            "source_end_s": float(idx * 10),
            "duration_s": 10.0,
            "target_trim_duration_s": 6.0,
        }
        for idx in range(1, 31)
    ]
    good = SRTNormalizer.audit_srt_coverage(srt_p, good_beats)
    assert good["passed"] is True, f"Expected full coverage to pass, got: {good['errors']}"
    assert good["union_coverage_pct"] == 100.0
    assert good["uncovered_cues_count"] == 0


# --------------------------------------------------------------------------- G06 & L0046: Must-Show + Segmenter + Dialogue Hygiene
def test_g06_must_show_blocks_role_reversal_and_negation() -> None:
    bible = {"characters": [], "locations": [], "must_show": ["Nora gives the red envelope to Evan."]}

    def _classes(action: str) -> list[str]:
        beats = [{"beat_id": "B001", "scene_id": "SC01", "action_summary": action, "opening_state": action}]
        return [f["class"] for f in rv.code_checks(beats, bible, None) if "MUST_SHOW" in str(f.get("class"))]

    assert _classes("Nora gives the red envelope to Evan.") == []
    rev = _classes("Evan gives the red envelope to Nora.")
    assert rev and any("MUST_SHOW" in c for c in rev)
    neg = _classes("Nora never gives the red envelope to Evan.")
    assert neg and any("MUST_SHOW" in c for c in neg)
    neg2 = _classes("Nora refuses to give the red envelope to Evan.")
    assert neg2 and any("MUST_SHOW" in c for c in neg2)


def test_l0046_segmenter_splits_no_and_long_stage_direction_and_strips_speaker_prefix(tmp_path: Path) -> None:
    srt_p = tmp_path / "l0046.srt"
    srt_p.write_text(
        "22\n00:03:40,000 --> 00:03:47,000\n>> MARA: No.\n\n"
        "23\n00:03:47,000 --> 00:04:04,000\n[Elias offers Mara his mother's brass key. She does not take it. He closes her hand around it, then releases her.]\n\n"
        "24\n00:04:04,000 --> 00:04:12,000\n>> ELIAS: Check Lot No. 12 before midnight.\n",
        encoding="utf-8",
    )
    segs, _ = pp.segment_srt(srt_p)
    # Cue 22 ("No.") must NOT glue onto cue 23's bracketed stage direction!
    c22 = [s for s in segs if 22 in s["cues"]]
    c23 = [s for s in segs if 23 in s["cues"]]
    c24 = [s for s in segs if 24 in s["cues"]]
    assert len(c22) == 1 and c22[0]["kind"] == "text"
    assert "[Elias" not in c22[0]["text"]
    assert not c22[0]["text"].startswith("MARA:")
    assert c22[0]["text"] == "No."
    assert c22[0].get("speaker_hint") == "MARA"
    # Long bracketed action (>40 chars) in cue 23 must stay separate from cue 22 dialogue
    assert c23 and all(22 not in s["cues"] for s in c23)
    # Real abbreviation "No. 12" in cue 24 must NOT split mid-sentence!
    assert len(c24) == 1 and "Lot No. 12 before midnight." in c24[0]["text"]
    assert not c24[0]["text"].startswith("ELIAS:")

    # Also code_checks must flag HARD if speaker prefix or bracket stage direction ever leaks into beat.dialogue!
    dirty_beats = [
        {"beat_id": "B022", "scene_id": "SC02", "dialogue": "MARA: No. [Elias offers Mara his mother's brass key.", "speaker": "CHAR_MARA"},
        {"beat_id": "B002", "scene_id": "SC01", "dialogue": "ELIAS: I found it inside the wall.", "speaker": "CHAR_ELIAS"},
    ]
    dirty_bible = {
        "characters": [
            {"id": "CHAR_MARA", "name": "Mara Venn"},
            {"id": "CHAR_ELIAS", "name": "Elias Rowe"},
        ],
        "locations": [],
    }
    found = rv.code_checks(dirty_beats, dirty_bible, None)
    assert any(f["beat_id"] == "B022" and f["severity"] == "HARD" and "DIALOGUE" in f["class"] for f in found)
    assert any(f["beat_id"] == "B002" and f["severity"] == "HARD" and "DIALOGUE" in f["class"] for f in found)


# --------------------------------------------------------------------------- G09 & G11/G16: Prop Insert + Restage + Honest VO
def test_g09_prop_insert_no_hands_contradiction_and_restage_evidence_loss() -> None:
    bible = {
        "story_id": "g09_insert_test",
        "world_rules": {"director_pass": True},  # NOTE: blocking_v1 intentionally OFF (exact preprod SRT default!)
        "characters": [
            {"id": "CHAR_MARA", "name": "Mara Venn", "look_verbatim": "Woman in grey wool coat.", "anchor_image": "CHAR_MARA.png"},
        ],
        "locations": [
            {"id": "LOC_ANNEX", "name": "County Records Annex", "look_verbatim": "Fluorescent-lit wood counter."},
        ],
        "props_ledger": [
            {"id": "PROP_ENV", "name": "evidence envelope", "keywords": ["envelope"], "description": "8-inch manila envelope", "state_tracking": {"B001": "sealed manila envelope resting on wooden counter"}},
        ],
    }
    beats = [{
        "beat_id": "B001__dp_prop_insert1",
        "chapter_id": "CH01",
        "scene_id": "SC01",
        "location": "LOC_ANNEX",
        "characters_present": [],
        "framing": "Insert Shot",
        "cutaway_type": "prop_insert",
        "action_summary": "Insert: sealed manila envelope resting on wooden counter. Framed tight on the object; no hands, no face in frame.",
        "opening_state": "Sealed manila envelope resting untouched on the wooden counter.",
    }]
    man = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    p = man["shots"][0]["compiled_prompt"]
    assert "no hands" in p.lower()
    assert "the visible hand" not in p.lower()
    assert "hovering with a visible air gap" not in p.lower()

    # Restage evidence loss: if restage_red wipes a beat that was the ONLY carrier of a must_show item, flag HARD!
    bible_ms = {
        **bible,
        "must_show": ["Elias closes Mara's hand around his mother's brass key."],
        "characters": [
            {"id": "CHAR_MARA", "name": "Mara Venn", "look_verbatim": "Woman in coat.", "axis_gaze": "screen-right"},
            {"id": "CHAR_ELIAS", "name": "Elias Rowe", "look_verbatim": "Man in jacket.", "axis_gaze": "screen-left"},
        ],
    }
    b_red = [{
        "beat_id": "B022",
        "chapter_id": "CH01",
        "scene_id": "SC02",
        "location": "LOC_ANNEX",
        "characters_present": ["CHAR_MARA", "CHAR_ELIAS"],
        "speaker": "CHAR_MARA",
        "dialogue": "No.",
        "framing": "Medium Two-Shot",
        "action_summary": "Elias closes Mara's hand around his mother's brass key, then releases her.",
        "opening_state": "Elias holding brass key near Mara's palm.",
    }]
    man_red = {"shots": [{"shot_id": "S022", "beat_id": "B022"}]}
    ratings = {"S022": {"level": "RED", "reasons": [{"level": "RED", "family": "hand-small-object"}]}}
    pp.restage_red(b_red, man_red, ratings, bible_ms, cinematic_cutaways=False)
    assert b_red[0].get("restage_dropped_must_show"), "restage_red must record dropped must_show items!"
    cc_after = rv.code_checks(b_red, bible_ms, None)
    assert any(f["class"] == "RESTAGE_DROPPED_EVIDENCE" and f["severity"] == "HARD" for f in cc_after)


def test_g11_g16_silent_action_never_labeled_vo_in_review_view_or_animatic(tmp_path: Path) -> None:
    bible = {
        "characters": [{"id": "CHAR_MARA", "name": "Mara Venn"}],
        "locations": [{"id": "LOC_1", "name": "Annex"}],
        "props_ledger": [],
    }
    beats = [{
        "beat_id": "B014", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_1",
        "characters_present": ["CHAR_MARA"], "framing": "Medium Shot",
        "action_summary": "Mara listens to the handset under the stopped wall clock.",
        "opening_state": "Mara holding handset.",
        "narration": "The supervisor orders Mara to log the envelope as unclaimed and leave before midnight.",
    }]
    manifest = {
        "shots": [{
            "shot_id": "S014", "beat_id": "B014", "chapter_id": "CH01", "location": "LOC_1",
            "framing": "Medium Shot", "audio_mode": "SILENT_ACTION", "voiceover_text": None,
            "narration": "The supervisor orders Mara to log the envelope as unclaimed and leave before midnight.",
            "action_summary": "Mara listens to the handset under the stopped wall clock.",
            "target_trim_duration_s": 3.5, "generability": {"level": "GREEN"},
        }]
    }
    view_md = rv._chapter_view("CH01", beats, bible, manifest, [])
    assert "\n    VO:" not in view_md
    assert "SILENT_ACTION" in view_md

    # Conversely, a genuine HYBRID_VO beat with voiceover_text (and empty narration) MUST display VO (HYBRID_VO) in view!
    beats_vo = [{
        "beat_id": "B016", "chapter_id": "CH01", "scene_id": "SC01", "location": "LOC_1",
        "characters_present": [], "framing": "Insert Shot",
        "action_summary": "Radio transmit light blinks.", "opening_state": "Radio on shelf.",
        "voiceover_text": "Dispatch: demolition crew is on site at Lot 12.",
        "readable_insert": {"text": "CASE 4187 / LOT 12", "hold_s": 3.0, "at_s": 0.4},
    }]
    man_vo = {"shots": [{"shot_id": "S016", "beat_id": "B016", "audio_mode": "HYBRID_VO",
                         "voiceover_text": "Dispatch: demolition crew is on site at Lot 12.",
                         "generability": {"level": "GREEN"}}]}
    view_vo = rv._chapter_view("CH01", beats_vo, bible, man_vo, [])
    assert "VO (HYBRID_VO): Dispatch: demolition crew is on site at Lot 12." in view_vo
    assert "readable_insert: 'CASE 4187 / LOT 12'" in view_vo

    # Animatic SRT & scratch audio must NOT emit [VO] or speak narration on a SILENT_ACTION shot with voiceover_text=None!
    (tmp_path / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    out_mp4 = tmp_path / "anim.mp4"
    res = AnimaticBuilder.build_animatic(tmp_path, output_mp4=out_mp4, scratch_audio=True)
    srt_txt = Path(res["animatic_srt"]).read_text(encoding="utf-8")
    assert "[VO]" not in srt_txt
    rep_doc = json.loads(Path(res["animatic_report"]).read_text(encoding="utf-8"))
    assert rep_doc["tts_engine"] == "none"
