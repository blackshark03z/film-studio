"""WP G7a: base reproductions and opt-in regression checks. Offline; no provider calls."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from muse_studio.core import preprod as PP, preprod_review as PR, ref_pack, causal_state
from muse_studio.core import take_verdict as TV
from muse_studio.core.film_qc_engine import FilmQCEngine as QC
from muse_studio.core.keyframe_composer import KeyframeComposer as KC
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


RULES = {"gap_g7_v1": True}
FAMILY = '"My dad says your whole family\'s nothing but dirt."'
FAMILY_ASR = "My dad says your whole family is nothing but dirt."


def _bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")


def _bible(flag=True):
    return {"world_rules": {"gap_g7_v1": flag},
            "characters": [{"id": "A", "name": "Andre"}],
            "locations": [{"id": "L", "name": "Barn"}]}


def _beat(dialogue):
    return {"beat_id": "B051", "chapter_id": "CH01", "scene_id": "SC01", "location": "L",
            "speaker": "Andre", "characters_present": ["A"], "dialogue": dialogue,
            "framing": "Medium Shot", "opening_state": "A seated man.", "action_summary": "He waits."}


def _segment_project(project, srt, stale=None):
    source = project / "source.srt"
    source.write_text(srt, encoding="utf-8")
    fresh, _ = PP.segment_srt(source)
    PP._write_json(project / "preprod/manifest.json", {"source_path": str(source)})
    PP._write_json(project / "preprod/segments.json", fresh if stale is None else stale)
    return fresh


def test_mf2_repeated_phrase_one_cue_already_fixed(tmp_path):
    fresh = _segment_project(tmp_path, '1\n00:00:00,000 --> 00:00:06,000\nI agree. Yes, I agree.\n')
    assert [s["text"] for s in fresh] == ["I agree.", "Yes, I agree."]
    assert PP.speaker_turn_merges(fresh, fresh) == []
    assert PR._segment_rows(tmp_path, {"world_rules": {"mf_pipeline_v2": True, **RULES}}, []) == []


def test_mf2_same_time_distinct_cues_merge_already_fixed(tmp_path):
    stale = [{"id": "L0001", "kind": "text", "text": "Please wait I'll take it.",
              "start_s": 0.0, "end_s": 3.0, "cues": [1, 2]}]
    fresh = _segment_project(tmp_path, "1\n00:00:00,000 --> 00:00:03,000\nPlease wait\n\n"
                                     "2\n00:00:00,000 --> 00:00:03,000\nI'll take it.\n", stale)
    assert [m["turn_text"] for m in PP.speaker_turn_merges(stale, fresh)] == ["I'll take it."]
    findings = PR._segment_rows(tmp_path, {"world_rules": {"mf_pipeline_v2": True, **RULES}}, [])
    assert [(f["class"], f["severity"]) for f in findings] == [("SEGMENT_SPEAKER_MERGE", "HARD")]


@pytest.mark.parametrize("carried,end_state,wanted", [
    ("on the table", None, True), ("on the table", "gone", True), ("gone", "on the table", False),
])
def test_bridge_prop_sheet_inherited_state_already_fixed(tmp_path, carried, end_state, wanted):
    tracking = {"B005": carried}
    if end_state is not None:
        tracking["B005__mf_bridge1"] = end_state
    prop = {"id": "PROP_MUG", "name": "mug", "keywords": ["mug"], "state_tracking": tracking}
    bible = {"world_rules": {"mf_pipeline_v2": True, "causal_state_v1": True, "ref_pack_v2": True, **RULES},
             "props_ledger": [prop]}
    beats = [{"beat_id": "B005", "chapter_id": "CH01"},
             {"beat_id": "B005__mf_bridge1", "chapter_id": "CH01", "action_summary": "The mug stays."}]
    state = causal_state.resolve(bible, beats, ScreenplayCompiler._match_window_key)[1]
    assert state["state_in"] == {"PROP_MUG": carried}
    sheet = tmp_path / "PROP_MUG__sheet.png"
    sheet.write_bytes(b"offline prop fixture")
    _, match = KC._pack_callables(bible)
    refs = ref_pack.select_refs(bible, {**beats[1], **state}, tmp_path, tmp_path, match=match)
    assert [r.path for r in refs] == ([sheet] if wanted else [])


def _take_world(project, flags=False):
    clip = project / "S1.mp4"
    clip.write_bytes(b"offline take")
    PP._write_json(project / "story_bible.json", {"world_rules": {TV.FLAG: True, **RULES}})
    manifest = {"shots": [{"shot_id": "S1", "audio_mode": "HYBRID_VO", "voiceover_text": "A long voice over."}]}
    qc = {"verdict": "PASS", "defects_count": 0, "metrics": {
        "trim_window": {"trim_in_s": 1.0, "trim_out_s": 4.0},
        "take_drift": {"status": "PASS", "window": [1.0, 4.0], "spans": []}}}
    if flags:
        qc["metrics"]["take_drift"]["unchecked"] = "reference lost"
        qc["metrics"]["dialogue_qc"] = {"passed": True, "has_long_pause": True,
                                          "speech_start_s": 1.1, "speech_end_s": 3.5}
    return manifest, {"S1": clip}, {"S1": qc}


@pytest.mark.parametrize("old_cap,expected", [(None, 4.0), (6.0, 4.0), (3.5, 3.5)])
def test_next10_pass_hybrid_vo_cap_already_fixed(tmp_path, monkeypatch, old_cap, expected):
    from muse_studio.core.master_assembler import MasterAssembler as MA

    manifest, clips, reports = _take_world(tmp_path)
    if old_cap is not None:
        reports["S1"]["metrics"]["trim_window"]["drift_cap_s"] = old_cap
    TV.record(tmp_path, manifest, clips, reports, "S1", "PASS", "agent:offline")
    assert TV.check(tmp_path, manifest, clips, reports)["S1"]["status"] == "PASS"
    before = _bytes(reports)
    capped = TV.capped_reports(reports, {})
    assert capped["S1"]["metrics"]["trim_window"]["drift_cap_s"] == expected
    assert _bytes(reports) == before
    monkeypatch.setattr(MA, "_probe_duration", staticmethod(lambda p: 6.0 if p.suffix == ".mp3" else 8.0))
    monkeypatch.setattr(MA, "_generate_edge_tts", staticmethod(lambda *a: True))
    monkeypatch.setattr(MA, "_measure_clip_color_stats", staticmethod(lambda p: (100.0,) * 4))
    durations = []

    class DurationSelected(Exception):
        pass

    def stop_before_encode(*args, **kwargs):
        durations.append(kwargs["clip_dur"])
        raise DurationSelected

    monkeypatch.setattr(MA, "_build_di_grade_vf", staticmethod(stop_before_encode))
    with pytest.raises(DurationSelected):
        MA.assemble_project(manifest, clips, tmp_path / "master.mp4", qc_reports=capped,
                            story_bible={"film_title": "Offline"}, music_policy="none")
    # A cap prevents extension; it does not shorten the already judged 1..4 s cut.
    assert durations == [3.0]


@pytest.mark.parametrize("own", [
    ["0-8|unrelated|ok elsewhere|ok"],
    ["1-4|take_drift|framing checked|ok"],
    ["1-4|take_drift|framing checked|ok", "2-3|dialogue_stt_vs_script|partly checked|ok"],
])
def test_next10_unrelated_ok_cannot_clear_flags_already_fixed(tmp_path, own):
    manifest, clips, reports = _take_world(tmp_path, flags=True)
    evidence = [TV.parse_evidence(x) for x in own]
    with pytest.raises(ValueError, match="flagged"):
        TV.record(tmp_path, manifest, clips, reports, "S1", "PASS", "agent:offline", reviewer_evidence=evidence)
    TV.record(tmp_path, manifest, clips, reports, "S1", "FLAGGED", "agent:offline", kept_span=(1.0, 4.0))
    path = TV.verdict_path(tmp_path, "S1")
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "verdict": "PASS", "evidence": data["evidence"] + evidence}), encoding="utf-8")
    assert TV.check(tmp_path, manifest, clips, reports)["S1"]["status"] == "INVALID"


@pytest.fixture
def media_stub(monkeypatch):
    """Only measurement is stubbed; real QC decisions, trims, ASR comparison and scoring run."""
    monkeypatch.setattr(QC, "probe_clip", staticmethod(lambda *a: (
        {"duration": 10.0, "size_bytes": 500000, "width": 1920, "height": 1080}, None)))
    monkeypatch.setattr(QC, "verify_full_decode", staticmethod(lambda *a: (True, "")))
    for method in ("analyze_temporal_motion_and_freeze", "analyze_optical_flow",
                   "analyze_actor_visual_consistency", "analyze_spatial_continuity"):
        monkeypatch.setattr(QC, method, staticmethod(lambda *a, **k: {}))
    monkeypatch.setattr(QC, "analyze_audio_signal_and_lipsync", staticmethod(lambda *a, **k: {"rms_dbfs": -20.0}))
    monkeypatch.setattr(QC, "detect_hard_cuts", staticmethod(lambda *a, **k: {"cuts": []}))
    monkeypatch.setattr(QC, "detect_stray_speech", staticmethod(lambda *a, **k: {
        "checked": True, "confident_words": 0, "words": []}))


def _asr_model(monkeypatch, transcript):
    words = [SimpleNamespace(word=w, start=i * 0.2, end=(i + 1) * 0.2, probability=0.99)
             for i, w in enumerate(transcript.split())]
    model = SimpleNamespace(transcribe=lambda *a, **k: ([SimpleNamespace(text=transcript, words=words)], None))
    monkeypatch.setattr(QC, "get_whisper_model", classmethod(lambda cls: model))
    monkeypatch.setattr(QC, "whisper_device", classmethod(lambda cls: "offline"))


@pytest.mark.parametrize("script,heard", [
    (FAMILY, FAMILY_ASR),
    ("We aren't strangers.", "We are not strangers."),
    ("They're not ready.", "They are not ready."),
    ("No, they're family.", "No, they are family."),
    ("No, I'm family.", "No, I am family."),
    ("No, we've won.", "No, we have won."),
    ("No, I'd leave.", "No, I would leave."),
    ("I can't leave.", "I can not leave."),
    ("I won't leave.", "I will not leave."),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_l84_contractions_normalized_both_sides(media_stub, monkeypatch, script, heard, reverse):
    if reverse:
        script, heard = heard, script
    _asr_model(monkeypatch, heard)
    result = QC.evaluate_generated_clip(Path("offline.mp4"), {"shot_id": "S013", "dialogue": script,
                                                               "world_rules": RULES})
    assert result["metrics"]["dialogue_qc"]["meaning_guard"] == {"passed": True, "reasons": []}
    if script == FAMILY:
        assert result["verdict"] == "PASS"


@pytest.mark.parametrize("script,heard", [("He is not ready.", "He is ready."),
                                         ("He isn't ready.", "He is ready."),
                                         ("I did not sell, I bought.", "I sold, I did not buy.")])
def test_l84_real_negation_mismatch_still_rejects(media_stub, monkeypatch, script, heard):
    _asr_model(monkeypatch, heard)
    result = QC.evaluate_generated_clip(Path("offline.mp4"), {"dialogue": script, "world_rules": RULES})
    assert result["verdict"] == "REJECT"
    assert any("NEGATION_MISMATCH" in x for x in result["metrics"]["dialogue_qc"]["meaning_guard"]["reasons"])


@pytest.mark.parametrize("line", [
    'Then, quietly, "So, you\'ve decided."',
    'He exhaled slow and whispered to himself, "Lord have mercy on that boy, Holden."',
    '"Stay here," he whispered.',
    'Then, quietly, “So, you’ve decided.”',
    "He whispered, ‘Don't leave.’",
    'He whispered "Stay here".',
    '"Stay here" he whispered.',
])
def test_l85_narration_outside_quotes_is_hard(line):
    found = PR.code_checks([_beat(line)], _bible())
    assert [(f["class"], f["severity"], f["beat_id"]) for f in found] == [
        ("DIALOGUE_NARRATION_LEAK", "HARD", "B051")]


@pytest.mark.parametrize("line", ["Plain unquoted dialogue stays valid.", '"So, you\'ve decided."',
                                  "We're ready.", "'Stay here.'", '“Stay here.”',
                                  'I heard the word "stay" clearly.'])
def test_l85_plain_dialogue_and_spoken_quotation_stay_valid(line):
    assert PR.code_checks([_beat(line)], _bible()) == []


def test_l85_blocks_preprod_review_gate(tmp_path):
    PP._write_json(tmp_path / "story_bible.json", _bible())
    PP._write_json(tmp_path / "beats.json", [_beat('Then, quietly, "So, you\'ve decided."')])
    PP._write_json(tmp_path / "shots_manifest.json", {"shots": [{"shot_id": "S051", "beat_id": "B051"}]})
    code, report = PR.review_gate(tmp_path, code_only=True)
    assert code == PR.EXIT_REVIEW_OPEN
    assert report["keyframes_blocked"] is True
    assert any(f["class"] == "DIALOGUE_NARRATION_LEAK" and f["severity"] == "HARD"
               for f in report["findings"])
    assert "gap-g7/1" in report["checks_version"]


def _stray(monkeypatch, spans):
    monkeypatch.setattr(QC, "detect_stray_speech", staticmethod(lambda *a, **k: {
        "checked": True, "transcript": "get out of here", "confident_words": 4,
        "lexical_words": ["get", "out", "here"], "confident_share": 1.0,
        "words": [{"word": "speech", "start": lo, "end": hi, "probability": 0.99} for lo, hi in spans]}))


@pytest.mark.parametrize("spans,expected", [
    ([(4.14, 7.06)], (0.0, 3.5)),
    ([(0.0, 2.0), (2.0, 5.0)], (5.0, 8.5)),
    ([(7.0, 9.0), (0.0, 2.0), (1.0, 3.0)], (3.0, 6.5)),
    ([(0.0, 3.0), (6.5, 10.0)], (3.0, 6.5)),
])
def test_l89_silent_stray_speech_trim_candidate_requires_review(media_stub, monkeypatch, spans, expected):
    _stray(monkeypatch, spans)
    shot = {"shot_id": "S014__dp_listener1", "audio_mode": "SILENT", "duration_s": 3.5,
            "target_trim_duration_s": 3.5, "world_rules": RULES}
    result = QC.evaluate_generated_clip(Path("offline.mp4"), shot)
    assert result["verdict"] == "REJECT"
    assert any(d.startswith("DEFECT_STRAY_SPEECH") for d in result["defects"])
    candidate = result["metrics"]["stray_speech_trim_candidate"]
    assert (candidate["trim_in_s"], candidate["trim_out_s"]) == expected
    assert candidate["requires_review"] is True
    assert candidate["trimmed_duration_s"] == 3.5


@pytest.mark.parametrize("spans", [[(0.0, 10.0)], [(3.49, 7.0)], [(0.0, 1.0), (4.49, 10.0)],
                                  [(float("nan"), 3.0)], [(4.0, 2.0)], []])
def test_l89_no_candidate_without_proven_full_clean_window(media_stub, monkeypatch, spans):
    _stray(monkeypatch, spans)
    result = QC.evaluate_generated_clip(Path("offline.mp4"), {"audio_mode": "SILENT", "duration_s": 3.5,
                                                               "world_rules": RULES})
    assert result["verdict"] == "REJECT"
    assert "stray_speech_trim_candidate" not in result["metrics"]


def test_flag_off_golden(media_stub, monkeypatch):
    """Frozen on 91ddb94a before source edits; non-boolean truthy flags remain OFF."""
    _asr_model(monkeypatch, FAMILY_ASR)
    _stray(monkeypatch, [(4.14, 7.06)])
    for flag in (None, False, 0, 1, "true"):
        bible = _bible(flag)
        rules = bible["world_rules"]
        output = {"review": PR.code_checks([_beat('Then, quietly, "So, you\'ve decided."')], bible),
                  "dialogue": QC.evaluate_generated_clip(Path("offline.mp4"),
                      {"shot_id": "S013", "dialogue": FAMILY, "world_rules": rules}),
                  "silent": QC.evaluate_generated_clip(Path("offline.mp4"),
                      {"shot_id": "S014", "audio_mode": "SILENT", "duration_s": 3.5, "world_rules": rules})}
        assert hashlib.sha256(_bytes(output)).hexdigest() == "72024e477afd45c4f851a3a4bead20a72ca356ce2947df14039317559bce9346"


def test_qc_audit_wiring_flag_rides_on_shot_record_only_when_on(tmp_path):
    from muse_studio import cli
    shot = {"shot_id": "S1", "world_rules": {"other_rule": True}}

    def record(bible):
        return cli._qc_eval_shot(shot, tmp_path, bible, [], None, None, None, False)

    assert cli._gap_g7_on({"world_rules": {"gap_g7_v1": True}}) is True
    active = record({"world_rules": {"gap_g7_v1": True}})
    assert active["world_rules"] == {"other_rule": True, "gap_g7_v1": True}
    assert active["gap_g7"] == QC.GAP_G7_VERSION
    assert shot == {"shot_id": "S1", "world_rules": {"other_rule": True}}
    for bible in ({"world_rules": {"gap_g7_v1": "true"}}, {"world_rules": {}}, {}, None):
        assert cli._gap_g7_on(bible) is False
        inactive = record(bible)
        assert inactive["world_rules"] == {"other_rule": True}
        assert "gap_g7" not in inactive


# --- Codex review r1 (63f89e79) reproductions ---

def test_r1_high_possessive_dropped_by_asr_still_rejects():
    guard = QC.meaning_guard("That's not John's.", "That's not John.", world_rules=RULES)
    assert guard["passed"] is False
    assert QC.meaning_guard("That's not John's.", "That's not John.")["passed"] is False


def test_r1_contraction_expanded_only_against_spoken_full_form():
    assert QC.meaning_guard(FAMILY, FAMILY_ASR, world_rules=RULES)["passed"] is True
    assert QC.meaning_guard("He isn't here.", "He is here.", world_rules=RULES)["passed"] is False


@pytest.mark.parametrize("line", ['I said "stay" for a reason.', 'Why did you say "Go away!" to me?',
                                  "‘The dogs’ owner shouted.’"])
def test_r1_spoken_dialogue_with_inner_quote_is_not_hard(line):
    assert PR.code_checks([_beat(line)], _bible()) == []


@pytest.mark.parametrize("line", ['He smiled. "Stay here"', 'He nodded. "Go"', '"Go." He turns away.'])
def test_r1_narration_sentence_around_quote_is_hard(line):
    found = PR.code_checks([_beat(line)], _bible())
    assert [(f["class"], f["severity"]) for f in found] == [("DIALOGUE_NARRATION_LEAK", "HARD")]


def test_r1_low_float_window_kept(media_stub, monkeypatch):
    _stray(monkeypatch, [(0.0, 0.6), (4.1, 10.0)])
    cand = QC._speech_free_trim_candidate(
        [{"start": 0.0, "end": 0.6}, {"start": 4.1, "end": 10.0}], 10.0, 3.5)
    assert cand is not None and cand["trim_in_s"] == 0.6 and cand["requires_review"] is True


# --- Codex review r2 (b4990832) reproduction: expansion must be positional ---
@pytest.mark.parametrize("script,asr", [("That is not John's. John is here.", "That is not John. John is here."),
                                        ("It's not Ann's, Ann is out.", "It's not Ann, Ann is out.")])
def test_r2_high_expansion_in_another_sentence_does_not_launder_possessive(script, asr):
    assert QC.meaning_guard(script, asr, world_rules=RULES)["passed"] is False
    assert QC.meaning_guard(script, asr)["passed"] is False


def test_r2_positional_expansion_keeps_the_real_contraction():
    assert QC.meaning_guard("He's not here. She's not home.", "He is not here. She is not home.",
                            world_rules=RULES)["passed"] is True
    assert QC.meaning_guard("He isn't here.", "He is not here.", world_rules=RULES)["passed"] is True
