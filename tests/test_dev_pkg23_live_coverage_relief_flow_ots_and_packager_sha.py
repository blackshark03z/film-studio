"""Dev Package #23:
1. `coverage_variety`: `setup_of` distinguishes `blocking.in_frame` + `ots_shoulder_cid` (preventing false
   `COVERAGE_SAME_RUN` when alternating solo singles or OTS setups inside a multi-character scene), and `_secs`
   falls back to `duration_s` / `target_duration_s` on StoryIR/Flow beats without `source_start_s`/`source_end_s`.
2. `live_action_grammar`: populates scene-entry arrival/task motivation (`scene_entry_motivate` & `opening_state`),
   automatically breaks `>= 4` consecutive `on_camera` dialogue runs in multi-person scenes by alternating
   Dirty OTS Listener Reaction (`ots_listener_reaction`) and Elevated 35mm High-Angle Spatial Geography
   (`elevated_spatial_geography`), and adds `LIVE_SCENE_UNMOTIVATED_COLD_TALKING_HEAD` + `LIVE_ALL_ON_LIP_DIALOGUE_RUN`
   advisory audits.
3. `flow_film_bridge`: resolves the Dirty OTS prompt contradiction (`ots_shoulder_cid == speaker_id` + `offscreen_speaker`
   now describes the speaker's blurred foreground shoulder instead of saying `"completely off screen"`) and wires
   `scene_entry_motivate` into Flow prompts.
4. `batch_packager`: stat + 8KB head/tail `blake2b` memoization on `compute_sha256(Path)` with same-size overwrite
   invalidation, plus faster `compress_level=6` PNG normalization.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from unittest.mock import patch

from muse_studio.core import batch_packager as bp
from muse_studio.core import coverage_variety as cv
from muse_studio.core import live_action_grammar as lag
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_coverage_variety_uses_blocking_in_frame_and_storyir_duration_fallback() -> None:
    bible = {"world_rules": {"coverage_variety_v1": True}}
    # Alternating Arthur single -> Beatrice reverse single -> Arthur Dirty OTS in a 2-person scene: NOT a SAME_RUN!
    beats = [
        {
            "beat_id": "B1",
            "scene_id": "SC1",
            "location": "LOC_DINER",
            "framing": "Medium Close-up",
            "characters_present": ["CHAR_ARTHUR", "CHAR_BEATRICE"],
            "blocking": {"in_frame": ["CHAR_ARTHUR"]},
            "duration_s": 6.0,
        },
        {
            "beat_id": "B2",
            "scene_id": "SC1",
            "location": "LOC_DINER",
            "framing": "Medium Close-up",
            "characters_present": ["CHAR_ARTHUR", "CHAR_BEATRICE"],
            "blocking": {"in_frame": ["CHAR_BEATRICE"]},
            "duration_s": 6.0,
        },
        {
            "beat_id": "B3",
            "scene_id": "SC1",
            "location": "LOC_DINER",
            "framing": "Medium Close-up",
            "characters_present": ["CHAR_ARTHUR", "CHAR_BEATRICE"],
            "ots_shoulder_cid": "CHAR_BEATRICE",
            "blocking": {"in_frame": ["CHAR_ARTHUR"]},
            "duration_s": 6.0,
        },
    ]
    rows = cv.review_rows(beats, bible)
    assert not any(r["class"] == cv.SAME_RUN for r in rows)

    # StoryIR beats without source_start_s/source_end_s still trigger COVERAGE_NO_NEW_SETUP via duration_s!
    rep_beats = [
        {
            "beat_id": f"R{i+1}",
            "scene_id": "SC2",
            "location": "LOC_HALL",
            "framing": "Wide Shot" if i % 2 == 0 else "Medium Shot",
            "characters_present": ["CHAR_A"],
            "duration_s": 6.0,  # R3..R6 = 24s >= 20s!
        }
        for i in range(6)
    ]
    rep_rows = cv.review_rows(rep_beats, bible)
    assert any(r["class"] == cv.NO_NEW_SETUP and r["beat_id"] == "R3" for r in rep_rows)


def test_live_action_grammar_motivates_scene_entry_and_breaks_monotonous_on_lip_runs() -> None:
    bible = {"world_rules": {"live_action_grammar_v1": True}}
    # Raw 8-beat two-character dialogue scene with all Close-up on_camera talking heads and no opening_state
    raw_beats = [
        {
            "beat_id": f"D{i+1:02d}",
            "scene_id": "SC_BENCH",
            "location": "LOC_SHOP",
            "framing": "Medium Close-up",
            "characters_present": ["CHAR_RAY", "CHAR_CRAIG"],
            "speaker_id": "CHAR_RAY" if i % 2 == 0 else "CHAR_CRAIG",
            "addressee": "CHAR_CRAIG" if i % 2 == 0 else "CHAR_RAY",
            "dialogue": f"Dialogue line number {i+1} across the counter.",
            "action_summary": "Ray steps into the shop doorway." if i == 0 else "Speaks across the counter.",
            "lip_visibility": "on_camera",
        }
        for i in range(8)
    ]
    # Before pass: audit flags both cold unmotivated close-up opening and >=5 on-lip run!
    pre_audit = lag.audit_live_action_grammar(
        [{**b, "action_summary": "Speaks across the counter."} for b in raw_beats],
        bible,
    )
    pre_classes = {w["class"] for w in pre_audit}
    assert "LIVE_SCENE_UNMOTIVATED_COLD_TALKING_HEAD" in pre_classes
    assert "LIVE_ALL_ON_LIP_DIALOGUE_RUN" in pre_classes

    # Apply pass: injects scene_entry_motivate on D01, Dirty OTS on D04, and Elevated High-Angle Geography on D08!
    lag.apply_live_action_cinematography_pass(
        raw_beats, bible, char_names={"CHAR_RAY": "Raymundo", "CHAR_CRAIG": "Craig"}
    )
    assert "crossing the room threshold" in raw_beats[0]["scene_entry_motivate"]
    assert raw_beats[0]["opening_state"] == raw_beats[0]["scene_entry_motivate"]

    assert raw_beats[3]["shot_craft"] == "ots_listener_reaction"
    assert raw_beats[3]["lip_visibility"] == "offscreen_speaker"
    assert raw_beats[3]["ots_shoulder_cid"] == "CHAR_CRAIG"
    assert raw_beats[3]["on_camera_listener"] == "CHAR_RAY"

    assert raw_beats[7]["shot_craft"] == "elevated_spatial_geography"
    assert raw_beats[7]["lip_visibility"] == "distant_wide"
    assert "elevated high-angle" in raw_beats[7]["camera_angle"].lower()

    # Post-pass audit has 0 cold-open and 0 all-on-lip warnings!
    post_audit = lag.audit_live_action_grammar(raw_beats, bible)
    post_classes = {w["class"] for w in post_audit}
    assert "LIVE_SCENE_UNMOTIVATED_COLD_TALKING_HEAD" not in post_classes
    assert "LIVE_ALL_ON_LIP_DIALOGUE_RUN" not in post_classes


def test_flow_film_bridge_dirty_ots_foreground_shoulder_and_arrival_motivation() -> None:
    bible = {
        "characters": [
            {"id": "CHAR_RAY", "name": "Raymundo", "age": 54, "gender": "male", "look_verbatim": "wearing a navy apron"},
            {"id": "CHAR_CRAIG", "name": "Craig", "age": 41, "gender": "male", "look_verbatim": "wearing a tan coat"},
        ],
        "locations": [{"id": "LOC_DINER", "name": "Highway Diner", "ambient_sound": "low fridge hum"}],
    }
    ots_shot = {
        "shot_id": "S_OTS",
        "location": "LOC_DINER",
        "framing": "Over-the-Shoulder",
        "camera_angle": "50mm dirty over-the-shoulder past Craig's blurred shoulder onto Raymundo",
        "audio_mode": "NATIVE_DIALOGUE",
        "speaker_id": "CHAR_CRAIG",
        "ots_shoulder_cid": "CHAR_CRAIG",
        "on_camera_listener": "CHAR_RAY",
        "lip_visibility": "offscreen_speaker",
        "dialogue": "Show me the lease notice.",
        "scene_entry_motivate": "Raymundo is already wiping the steel counter as Craig steps up.",
        "action_summary": "Raymundo listens without blinking.",
        "blocking": {"in_frame": ["CHAR_RAY"]},
        "duration_s": 8,
    }
    prompt = build_flow_cinema_prompt(ots_shot, story_bible=bible)
    assert "foreground back shoulder" in prompt.lower()
    assert "completely off screen" not in prompt.lower()
    assert "opening state:" in prompt.lower()
    assert "Raymundo" not in prompt and "Craig" not in prompt  # celebrity-name sanitizer preserved


def test_batch_packager_compute_sha256_memoizes_path_and_invalidates_on_same_size_overwrite(tmp_path: Path) -> None:
    bp.clear_packager_caches()
    blob_p = tmp_path / "sample.bin"
    payload_a = b"A" * 120_000
    payload_b = b"B" * 120_000
    blob_p.write_bytes(payload_a)
    expected_a = hashlib.sha256(payload_a).hexdigest()
    expected_b = hashlib.sha256(payload_b).hexdigest()

    assert bp.compute_sha256(blob_p) == expected_a

    # Second call hits _PATH_SHA256_CACHE without calling hashlib.sha256()
    real_sha256 = hashlib.sha256
    sha_calls = {"n": 0}

    def _spy_sha(*a, **k):
        sha_calls["n"] += 1
        return real_sha256(*a, **k)

    with patch("muse_studio.core.batch_packager.hashlib.sha256", side_effect=_spy_sha):
        assert bp.compute_sha256(blob_p) == expected_a
        assert sha_calls["n"] == 0

    # Overwrite with identical size & mtime -> head/tail blake2b signature invalidates cache immediately!
    st0 = blob_p.stat()
    blob_p.write_bytes(payload_b)
    os.utime(blob_p, ns=(st0.st_atime_ns, st0.st_mtime_ns))
    assert bp.compute_sha256(blob_p) == expected_b
