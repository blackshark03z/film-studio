"""ship2 WP-B: source-script word stutter collapse (dialogue_speech_only_v1) and Netflix-style SRT cue timing
(max 7 s, min 5/6 s when the gap allows, 2-frame gap, no overlap across shots, CPS warning). Offline only."""
import copy

import blocking_fixture as fx
import pytest
from muse_studio.core.delivery_packager import DeliveryPackager as P
from muse_studio.core.screenplay_compiler import ScreenplayCompiler as C

GAP = 2 / 24


# ---- compiler: repeated word ------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, out, changes", [
    ("And if if this farm boy somehow beats me, I'll shut down my gym.",
     "And if this farm boy somehow beats me, I'll shut down my gym.", ["if if"]),      # ship1 cue 11 / source SRT:199
    ("If IF it rains", "If it rains", ["if if"]),
    ("No, no, don't go.", "No, no, don't go.", []),                  # punctuation between: kept
    ("It it's fine.", "It it's fine.", []),                          # not the same word
    ("Wait. Wait.", "Wait. Wait.", []),
])
def test_collapse_repeated_words(text, out, changes):
    assert C.collapse_repeated_words(text) == (out, changes)


def _shot(flag, dialogue):
    beat = {"beat_id": "B1", "chapter_id": "CH01", "location": "LOC_YARD", "scene_id": "S1",
            "characters_present": ["CHAR_ANDRE"], "framing": "Medium Shot",
            "action_summary": "Andre faces his mother.", "dialogue": dialogue}
    bible = fx.bible(extra_rules={"dialogue_speech_only_v1": True}) if flag else fx.bible()
    return C.compile_shots(copy.deepcopy(bible), copy.deepcopy([beat]), strict_bible=False)


LINE = "And if if this farm boy somehow beats me, I'll shut down my gym."


def test_flag_on_prompt_and_report_carry_the_clean_line():
    res = _shot(True, LINE)
    shot = res["shots"][0]
    assert shot["dialogue"] == LINE.replace("if if", "if")
    assert "if if" not in shot["compiled_prompt"]
    assert any(w.startswith("SPEECH_REPEAT_COLLAPSED (B1)") and "'if if'" in w for w in res["coverage_warnings"])


def test_flag_off_the_stutter_is_untouched():
    res = _shot(False, LINE)
    assert res["shots"][0]["dialogue"] == LINE
    assert not any("SPEECH_REPEAT_COLLAPSED" in w for w in res["coverage_warnings"])


# ---- SRT timing --------------------------------------------------------------------------------------------------
def _words(spans):
    return [{"word": f"w{i}", "start": a, "end": b} for i, (a, b) in enumerate(spans)]


def _cues(shots):
    _, cues = P.build_srt_entries(shots)
    return cues


def _assert_clean(cues):
    for a, b in zip(cues, cues[1:]):
        assert b["start_s"] - a["end_s"] >= GAP - 0.002, (a, b)       # 2-frame gap, never overlapping
    for c in cues:
        assert c["end_s"] - c["start_s"] <= 7.0 + 1e-6


def test_cue_17_four_words_over_nine_seconds_is_capped_at_seven():
    # ship1 cue 17: 4 words held 9.3 s (the last Whisper word ends 9.28 s after the cue start)
    shot = {"shot_id": "S017", "text": "Then quietly so decided.", "speaker": "Pastor Elton Moore",
            "timeline_start_s": 221.708, "seg_dur_s": 12.0, "trim_in_s": 0.0,
            "words": _words([(0.0, 0.4), (0.5, 0.9), (1.0, 1.4), (8.2, 9.28)])}
    (c,) = _cues([shot])
    assert c["end_s"] - c["start_s"] == pytest.approx(7.0, abs=1e-6)


def test_cues_18_19_across_shots_never_overlap_and_short_cue_is_extended():
    a = {"shot_id": "S018", "text": "He exhaled slow and whispered to himself, \"Lord have mercy on", "speaker": "Pastor",
         "timeline_start_s": 234.065, "seg_dur_s": 4.0, "trim_in_s": 0.0, "words": _words([(0.0, 0.2), (0.3, 1.68)])}
    b = {"shot_id": "S019", "text": "that boy, Holden.", "speaker": "Pastor",
         "timeline_start_s": 235.485, "seg_dur_s": 3.0, "trim_in_s": 0.0, "words": _words([(0.0, 0.2), (0.3, 0.56)])}
    c1, c2 = _cues([a, b])
    _assert_clean([c1, c2])
    assert c1["end_s"] == pytest.approx(235.485 - GAP, abs=1e-3)       # clamped to the next cue, not 235.745
    assert c2["end_s"] - c2["start_s"] >= 5 / 6 - 1e-6                 # 0.56 s cue extended (gap allows)
    assert "timing_warnings" in c1 and c1["timing_warnings"][0].startswith("CPS_OVER_")   # cannot be fixed by timing


def test_shots_given_out_of_order_still_do_not_overlap():
    a = {"shot_id": "A", "text": "first line here", "timeline_start_s": 10.0, "seg_dur_s": 3.0,
         "words": _words([(0.0, 2.0)])}
    b = {"shot_id": "B", "text": "second line here", "timeline_start_s": 11.0, "seg_dur_s": 3.0,
         "words": _words([(0.0, 2.0)])}
    _assert_clean(_cues([a, b]))


def test_normal_cue_keeps_word_end_plus_half_second_hold_and_cps_ok():
    shot = {"shot_id": "S1", "text": "Hello there my friend", "timeline_start_s": 5.0, "seg_dur_s": 6.0,
            "words": _words([(0.0, 0.5), (0.5, 1.0), (1.0, 1.5), (1.5, 2.0)])}
    (c,) = _cues([shot])
    assert c["end_s"] == pytest.approx(5.0 + 2.0 + 0.5, abs=1e-6)
    assert "timing_warnings" not in c


def test_slow_cue_is_extended_to_reading_speed_when_gap_allows():
    text = "x" * 40
    shot = {"shot_id": "S1", "text": text, "timeline_start_s": 5.0, "seg_dur_s": 6.0, "words": _words([(0.0, 0.3)])}
    (c,) = _cues([shot])
    assert c["end_s"] - c["start_s"] == pytest.approx(2.0, abs=1e-6)   # 40 chars / 20 cps
    assert "timing_warnings" not in c
