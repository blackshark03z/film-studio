"""Dev Package #15 tests:
1. `sdh_subtitles.resolve_speaker_label`: off-lip dialogue coverage (`back_of_speaker`, `offscreen_speaker`,
   `distant_wide`, `ots_shoulder_cid`, `on_camera_listener`) emits `[SPEAKER]` even when `speaker_in_frame=True`.
2. `flow_film_bridge.build_flow_video_prompt`: preserves `[0-Xs] Before speaking:` pre-speech lead across all
   `NATIVE_DIALOGUE` `lip_visibility` modes (`on_camera`, `offscreen_speaker`, `back_of_speaker`, `distant_wide`).
3. `exposure.mean_luma_limited(..., known_dur=..., fast=True)`: skips `ffprobe`, passes `-threads 2` and `-an`,
   caches by stat + head/tail signature, and invalidates on in-place file overwrite.
4. `cs_handoff_importer.import_cs_handoff`: enables `sdh_v1: True` by default in `world_rules`.
"""
from __future__ import annotations

from pathlib import Path
import subprocess

from PIL import Image
import pytest

from muse_studio.core import exposure, sdh_subtitles
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt


def test_sdh_offlip_ots_listener_and_elevated_emit_speaker_label():
    char_map = {
        "CHAR_ANNA": {"id": "CHAR_ANNA", "name": "Anna Mercer"},
        "CHAR_BO": {"id": "CHAR_BO", "name": "Bo Harlan"},
    }
    # 1. `ots_listener_reaction`: speaker's blurred shoulder is in `in_frame` (`speaker_in_frame=True`),
    #    listener's face is framed -> MUST emit `[ANNA MERCER]`.
    ots_shot = {
        "shot_id": "SH_OTS",
        "speaker": "Anna Mercer",
        "speaker_id": "CHAR_ANNA",
        "primary_character_id": "CHAR_BO",
        "on_camera_listener": "CHAR_BO",
        "ots_shoulder_cid": "CHAR_ANNA",
        "lip_visibility": "offscreen_speaker",
        "speaker_in_frame": True,
        "blocking": {"in_frame": ["CHAR_BO", "CHAR_ANNA"]},
        "dialogue": "Check the weld seam again before signing.",
    }
    assert sdh_subtitles.resolve_speaker_label(ots_shot, char_map=char_map) == "[ANNA MERCER]"

    # 2. `elevated_dialogue_geography` (`distant_wide`): lips unreadable in 28mm wide two-shot -> `[ANNA MERCER]`.
    elevated_shot = {
        "shot_id": "SH_ELEV",
        "speaker": "Anna Mercer",
        "speaker_id": "CHAR_ANNA",
        "primary_character_id": "CHAR_ANNA",
        "lip_visibility": "distant_wide",
        "speaker_in_frame": True,
        "blocking": {"in_frame": ["CHAR_ANNA", "CHAR_BO"]},
        "dialogue": "Step away from the press.",
    }
    assert sdh_subtitles.resolve_speaker_label(elevated_shot, char_map=char_map) == "[ANNA MERCER]"

    # 3. `offscreen_speaker_reaction` -> `[ANNA MERCER]`.
    os_shot = {
        "shot_id": "SH_OS",
        "speaker": "Anna Mercer",
        "speaker_id": "CHAR_ANNA",
        "primary_character_id": "CHAR_BO",
        "on_camera_listener": "CHAR_BO",
        "lip_visibility": "offscreen_speaker",
        "speaker_in_frame": False,
        "blocking": {"in_frame": ["CHAR_BO"]},
        "dialogue": "You left the ledger unlocked.",
    }
    assert sdh_subtitles.resolve_speaker_label(os_shot, char_map=char_map) == "[ANNA MERCER]"

    # 4. Normal `on_camera` single speaker -> `""` (no label).
    on_cam_shot = {
        "shot_id": "SH_ON",
        "speaker": "Anna Mercer",
        "speaker_id": "CHAR_ANNA",
        "primary_character_id": "CHAR_ANNA",
        "lip_visibility": "on_camera",
        "speaker_in_frame": True,
        "blocking": {"in_frame": ["CHAR_ANNA"]},
        "dialogue": "I built that chest myself.",
    }
    assert sdh_subtitles.resolve_speaker_label(on_cam_shot, char_map=char_map) == ""


@pytest.mark.parametrize(
    "lip_vis",
    ["on_camera", "offscreen_speaker", "back_of_speaker", "distant_wide"],
)
def test_flow_video_prompt_preserves_pre_speech_lead_across_all_lip_modes(lip_vis: str):
    bible = {
        "characters": [
            {"id": "CHAR_A", "name": "Marcus", "look_verbatim": "50-year-old Black man in a navy wool coat"},
            {"id": "CHAR_B", "name": "Elena", "look_verbatim": "42-year-old woman in a grey cardigan"},
        ],
        "locations": [{"id": "LOC_SHOP", "name": "Workshop", "visual_desc": "warm cedar workshop"}],
    }
    shot = {
        "shot_id": "SHOT_010",
        "beat_id": "B010",
        "location": "LOC_SHOP",
        "framing": "Medium Shot",
        "camera_angle": "eye-level 50mm",
        "camera_movement": "static",
        "audio_mode": "NATIVE_DIALOGUE",
        "speaker_id": "CHAR_A",
        "speaker": "Marcus",
        "addressee": "CHAR_B",
        "primary_character_id": "CHAR_B" if lip_vis in ("offscreen_speaker", "back_of_speaker") else "CHAR_A",
        "on_camera_listener": "CHAR_B" if lip_vis in ("offscreen_speaker", "back_of_speaker") else "",
        "lip_visibility": lip_vis,
        "dialogue": "Measure the mortise depth one more time.",
        "pre_action": "Elena steadies her breathing at the bench",
        "pre_action_s": 1.2,
        "blocking": {"in_frame": ["CHAR_B", "CHAR_A"] if lip_vis != "offscreen_speaker" else ["CHAR_B"]},
    }
    prompt = build_flow_cinema_prompt(shot, beat=shot, story_bible=bible)
    assert "[0-1.2s] Before speaking:" in prompt
    assert 'Measure the mortise depth one more time.' in prompt


def test_exposure_fast_skips_ffprobe_uses_an_threads2_and_caches(tmp_path: Path, monkeypatch):
    exposure._MEAN_LUMA_CACHE.clear()
    fake_mp4 = tmp_path / "norm_001.mp4"
    fake_mp4.write_bytes(b"FAKE_MP4_V1_" * 600)

    probe_calls = 0
    ffmpeg_cmds: list[list[str]] = []

    def _boom_probe(_p: Path) -> float:
        nonlocal probe_calls
        probe_calls += 1
        return 4.0

    def _fake_run(cmd, **_kw):
        ffmpeg_cmds.append(list(cmd))

        class _R:
            stdout = "lavfi.signalstats.YAVG=88.4\nlavfi.signalstats.YAVG=90.0\n"

        return _R()

    monkeypatch.setattr(exposure, "_probe_duration", _boom_probe)
    monkeypatch.setattr(subprocess, "run", _fake_run)

    y1 = exposure.mean_luma_limited(fake_mp4, 0.5, 4.0, True)
    assert y1 == 89.2
    assert probe_calls == 0
    assert len(ffmpeg_cmds) == 1
    assert "-threads" in ffmpeg_cmds[0] and "2" in ffmpeg_cmds[0]
    assert "-an" in ffmpeg_cmds[0]

    # Second call hits stat + head/tail cache -> 0 extra ffmpeg calls!
    y2 = exposure.mean_luma_limited(fake_mp4, 0.5, 4.0, True)
    assert y2 == 89.2
    assert len(ffmpeg_cmds) == 1

    # Overwriting same-size file with different bytes invalidates head/tail signature -> re-measures!
    fake_mp4.write_bytes(b"FAKE_MP4_V2_" * 600)
    y3 = exposure.mean_luma_limited(fake_mp4, 0.5, 4.0, True)
    assert y3 == 89.2
    assert len(ffmpeg_cmds) == 2

    # Image caching check
    img_p = tmp_path / "still.png"
    Image.new("RGB", (32, 32), (100, 100, 100)).save(img_p)
    yi_1 = exposure.mean_luma_limited(img_p)
    yi_2 = exposure.mean_luma_limited(img_p)
    assert yi_1 == yi_2 and yi_1 is not None


def test_cs_handoff_default_world_rules_enables_sdh_v1(tmp_path: Path):
    import json
    from muse_studio.core.cs_handoff_importer import import_fs_handoff_project
    from muse_studio.tests.test_cs_handoff_importer_v1 import _sample_handoff

    ho = _sample_handoff()
    res = import_fs_handoff_project(ho, tmp_path / "proj")
    sb = json.loads(Path(res["story_bible"]).read_text(encoding="utf-8"))
    assert sb["world_rules"]["sdh_v1"] is True
