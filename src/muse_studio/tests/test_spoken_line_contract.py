"""R2 (docs/production/WP_R0_R2_GUARDS_EXPECTED_TEXT.md): the dialogue expected-text contract.

Preprod writes ``spoken_line`` (the words the actor says) when ``dialogue`` also carries a stage direction; QC scores
the ASR transcript against ``spoken_line`` when it is present and still matches ``dialogue``. With no ``spoken_line``
QC behaves exactly as before: ``OLD_SHAPE_CASES`` run through ``evaluate_generated_clip`` and their dialogue verdicts
are compared with ``golden/spoken_line_old_shape_qc.json``, which was written on the base code (87202d0c) BEFORE any
src/ edit of R2. Regenerate it only on code that is known to be the old behaviour:
``python src/muse_studio/tests/test_spoken_line_contract.py --write-snapshot``.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

from muse_studio.core.film_qc_engine import FilmQCEngine

SNAPSHOT = Path(__file__).resolve().parent / "golden" / "spoken_line_old_shape_qc.json"

# The S053 line (docs/production/SLICE_20261130.md): narration + a quoted line in one SRT segment; the actor says only
# the quoted words, so scoring the whole text gave WER 57 % on a correct take.
S053_TEXT = ('(Soft, almost to himself) "We are not done yet, not by a long way."')
S053_HEARD = "we are not done yet not by a long way"

# (case id, shot spec as an OLD manifest holds it - no spoken_line, what the fake ASR heard)
OLD_SHAPE_CASES: List[Dict[str, Any]] = [
    {"id": "plain_exact", "shot": {"id": "S1", "dialogue": "We have to leave before the water comes up."},
     "heard": "we have to leave before the water comes up"},
    {"id": "plain_misheard_long", "shot": {"id": "S2", "dialogue": "We have to leave before the water comes up."},
     "heard": "we have to stay here and wait for the rain to stop"},
    {"id": "short_ok", "shot": {"id": "S3", "dialogue": "The bet?"}, "heard": "The bed."},
    {"id": "short_wrong", "shot": {"id": "S4", "dialogue": "Yes."}, "heard": "No."},
    {"id": "dialogue_text_key", "shot": {"id": "S5", "dialogue_text": "Close the gate behind you, please."},
     "heard": "close the gate behind you please"},
    {"id": "silent", "shot": {"id": "S6", "dialogue": ""}, "heard": ""},
    {"id": "repeated_short", "shot": {"id": "S7", "dialogue": "The bet?"}, "heard": "The bet. The bet."},
    {"id": "s053_direction_in_dialogue", "shot": {"id": "S8", "dialogue": S053_TEXT}, "heard": S053_HEARD},
    {"id": "bracket_direction", "shot": {"id": "S9", "dialogue": "[pause] I never asked you to come here tonight."},
     "heard": "i never asked you to come here tonight"},
]

_DIALOGUE_KEYS = ("passed", "wer", "mode", "expected", "transcript", "speech_start_s", "speech_end_s", "repeat",
                  "similarity", "word_wer", "warnings")
_DIALOGUE_MARKERS = ("DIALOGUE", "REPEATED", "STAGE_DIRECTION")


def _fake_model(text: str) -> Any:
    words = [SimpleNamespace(word=w, start=0.5 + i * 0.4, end=0.8 + i * 0.4, probability=0.9)
             for i, w in enumerate(text.split())]
    seg = SimpleNamespace(text=text, words=words)
    return SimpleNamespace(transcribe=lambda *a, **k: (iter([seg]), None))


def run_qc(tmp_path: Path, shot: Dict[str, Any], heard: str) -> Dict[str, Any]:
    """Dialogue-relevant part of ``evaluate_generated_clip`` for one shot (the rest of the verdict depends on ffmpeg)."""
    from muse_studio.core.video_processor import VideoProcessor
    pytest.importorskip("jiwer")
    clip = tmp_path / f"{shot['id']}.mp4"
    VideoProcessor.create_synthetic_test_clip(clip, duration_s=3.0, text="QC")
    with patch.object(FilmQCEngine, "get_whisper_model", return_value=_fake_model(heard)):
        res = FilmQCEngine.evaluate_generated_clip(clip, dict(shot), min_duration_s=2.0)
    dq = res.get("metrics", {}).get("dialogue_qc")
    return {
        "dialogue_qc": None if dq is None else {k: dq.get(k) for k in _DIALOGUE_KEYS if k in dq},
        "defects": [d for d in res.get("defects", []) if any(m in d for m in _DIALOGUE_MARKERS)],
        "warnings": [w for w in res.get("warnings", []) if any(m in w for m in _DIALOGUE_MARKERS)],
    }


def snapshot_now(tmp_path: Path) -> Dict[str, Any]:
    return {c["id"]: run_qc(tmp_path, c["shot"], c["heard"]) for c in OLD_SHAPE_CASES}


def _canon(obj: Any) -> Any:
    return json.loads(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str))


def test_old_manifests_give_identical_dialogue_qc(tmp_path: Path) -> None:
    """Invariant: a shot with no ``spoken_line`` is scored exactly as on base commit 87202d0c."""
    assert _canon(snapshot_now(tmp_path)) == json.loads(SNAPSHOT.read_text(encoding="utf-8"))


# ------------------------------------------------------------------------------------------ R2 behaviour
from muse_studio.core.spoken_line import clean_spoken_line, expected_spoken_text, source_key  # noqa: E402


@pytest.mark.parametrize("text,want", [
    (S053_TEXT, "We are not done yet, not by a long way."),
    ("[pause] I never asked you to come here tonight.", "I never asked you to come here tonight."),
    ("I never asked you to come here tonight. [beat]", "I never asked you to come here tonight."),
    ("(Quiet) now.", "now."),
    ('He turns away. "Stay here," he says.', ""),            # narration around quotes: left to preprod review, old scoring
    ("I paid (with my own money) for that ticket.", ""),     # a group inside the sentence is spoken
    ("We have to leave before the water comes up.", ""),     # nothing to clean: no spoken_line is written
    ("(He walks out.)", ""),                                  # all direction: nothing spoken to score
    ("", ""),
    (None, ""),
])
def test_clean_spoken_line(text, want) -> None:
    assert clean_spoken_line(text) == want


def test_expected_spoken_text_uses_the_clean_line_only_while_its_key_matches() -> None:
    key = source_key(S053_TEXT)
    ok = {"dialogue": S053_TEXT, "spoken_line": "We are not done yet.", "spoken_line_src": key}
    assert expected_spoken_text(ok) == "We are not done yet."
    assert expected_spoken_text({**ok, "dialogue": S053_TEXT + " Now."}) == S053_TEXT + " Now."   # stale: rewritten after preprod
    assert expected_spoken_text({"dialogue": S053_TEXT}) == S053_TEXT                             # old manifest
    quiet = {"dialogue": "Quiet now.", "spoken_line": "now.", "spoken_line_src": source_key("(Quiet) now.")}
    assert expected_spoken_text(quiet) == "Quiet now."                                            # direction became speech
    assert expected_spoken_text({"dialogue": S053_TEXT, "spoken_line": "x y", "spoken_line_src": None}) == S053_TEXT
    assert expected_spoken_text({"dialogue_text": "Close the gate."}) == "Close the gate."


def test_qc_scores_the_clean_line_and_keeps_the_threshold(tmp_path: Path) -> None:
    shot = {"id": "S8", "dialogue": S053_TEXT, "spoken_line": "We are not done yet, not by a long way.",
            "spoken_line_src": source_key(S053_TEXT)}
    new = run_qc(tmp_path, shot, S053_HEARD)["dialogue_qc"]
    old = run_qc(tmp_path, {"id": "S8", "dialogue": S053_TEXT}, S053_HEARD)["dialogue_qc"]
    assert new["passed"] is True and new["wer"] == 0.0 and new["expected"] != old["expected"]
    assert old["wer"] > 0.2 and old["passed"] is False            # the S053 defect on the old shape
    # a take that really is wrong still fails against the clean line: the threshold did not move
    wrong = run_qc(tmp_path, shot, "we are leaving now and we will not come back")["dialogue_qc"]
    assert wrong["passed"] is False


def test_compiler_copies_the_clean_line_only_when_present() -> None:
    import copy
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    from muse_studio.tests import blocking_fixture as fx
    beats = copy.deepcopy(fx.beats())
    spoken = next(b for b in beats if b.get("dialogue"))
    spoken["spoken_line"], spoken["spoken_line_src"] = "You call this a farm", source_key(spoken["dialogue"])
    shots = ScreenplayCompiler.compile_shots(fx.bible(), beats, strict_bible=False)["shots"]
    with_line = [s for s in shots if s.get("spoken_line")]
    assert len(with_line) == 1 and with_line[0]["spoken_line_src"] == source_key(with_line[0]["dialogue"])
    assert all("spoken_line" not in s and "spoken_line_src" not in s for s in shots if s not in with_line)
    plain = ScreenplayCompiler.compile_shots(fx.bible(), copy.deepcopy(fx.beats()), strict_bible=False)["shots"]
    assert not any("spoken_line" in s for s in plain)
    # the prompt and the dialogue text are what they were: only the extra fields differ
    base = {s["shot_id"]: s for s in plain}
    for s in shots:
        t = {k: v for k, v in s.items() if k not in ("spoken_line", "spoken_line_src")}
        assert t == base[s["shot_id"]]


def test_preprod_writes_the_clean_line_for_a_direction_and_not_otherwise(tmp_path: Path) -> None:
    from muse_studio.core import preprod as pp
    from muse_studio.tests.test_preprod_fast import _fake_answers, _good_beats, _prepared
    P, man, segs = _prepared(tmp_path)
    _fake_answers(P, segs, man, _good_beats(segs))
    dlg = [s for s in segs if s["kind"] != "sound" and s["text"].startswith(("Look", "Mr."))]
    assert len(dlg) >= 2
    dlg[0]["text"] = '(Soft, almost to himself) "' + dlg[0]["text"].rstrip('."') + '."'
    _, beats, _ = pp.merge_answers(P, man, segs)
    marked = [b for b in beats if b.get("spoken_line")]
    assert len(marked) == 1
    assert marked[0]["dialogue"].startswith("(Soft") and not marked[0]["spoken_line"].startswith("(")
    assert marked[0]["spoken_line_src"] == source_key(marked[0]["dialogue"])
    assert all("spoken_line_src" not in b for b in beats if b is not marked[0])


if __name__ == "__main__" and "--write-snapshot" in sys.argv:
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(json.dumps(_canon(snapshot_now(Path(d))), indent=1, ensure_ascii=False, sort_keys=True) + "\n",
                            encoding="utf-8")
    print("wrote", SNAPSHOT)
