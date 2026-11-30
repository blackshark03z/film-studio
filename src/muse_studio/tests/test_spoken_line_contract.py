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


if __name__ == "__main__" and "--write-snapshot" in sys.argv:
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(json.dumps(_canon(snapshot_now(Path(d))), indent=1, ensure_ascii=False, sort_keys=True) + "\n",
                            encoding="utf-8")
    print("wrote", SNAPSHOT)
