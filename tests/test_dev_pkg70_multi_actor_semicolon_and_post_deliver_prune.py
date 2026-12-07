from __future__ import annotations

from pathlib import Path

from muse_studio.core.cinematic_camera_v2 import sanitize_semicolon_secondary_clause
from muse_studio.core.master_assembler import MasterAssembler


def test_semicolon_multi_actor_body_surge_stripped_when_both_in_frame() -> None:
    raw = (
        "Preston steps quietly into the timber backstage wing carrying the walnut wooden cello case; "
        "Curtis immediately rises, bracing his stiff knee protectively in front of Lila."
    )
    out = sanitize_semicolon_secondary_clause(raw, off_frame_ids=[], char_map={}, has_exit=False)
    assert out == "Preston steps quietly into the timber backstage wing carrying the walnut wooden cello case."
    assert "Curtis immediately rises" not in out


def test_prune_assemble_scratch_remove_norm_clips_cleans_shot_mp4s_and_audio_wavs(tmp_path: Path) -> None:
    mo = tmp_path / "MASTER_OUTPUT"
    wdir = mo / "_build_final_master_1080p"
    (wdir / "normalized_clips").mkdir(parents=True)
    (wdir / "audio" / "amb").mkdir(parents=True)
    master = mo / "final_master_1080p.mp4"
    master.write_bytes(b"M" * 1024)
    shot_clip = wdir / "normalized_clips" / "SHOT_001_CH01.mp4"
    shot_clip.write_bytes(b"V" * 4096)
    amb_wav = wdir / "audio" / "amb" / "room_tone.wav"
    amb_wav.write_bytes(b"A" * 2048)

    # Default keep normalized_clips & ambient wavs
    res_keep = MasterAssembler.prune_assemble_scratch(master, remove_norm_clips=False)
    assert shot_clip.exists()
    assert amb_wav.exists()
    assert res_keep["removed_files"] == 0

    # Post-delivery remove_norm_clips=True reclaims both SHOT_*.mp4 and remaining audio/*.wav
    res_full = MasterAssembler.prune_assemble_scratch(master, remove_norm_clips=True)
    assert not shot_clip.exists()
    assert not amb_wav.exists()
    assert master.exists()
    assert res_full["removed_files"] == 2
    assert res_full["freed_bytes"] == 4096 + 2048
