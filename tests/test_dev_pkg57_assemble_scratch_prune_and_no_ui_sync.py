from __future__ import annotations

from pathlib import Path

from muse_studio import cli as mcli
from muse_studio.core.master_assembler import MasterAssembler


def test_prune_assemble_scratch_removes_transient_intermediates_but_keeps_norm_clips_and_beds(tmp_path: Path) -> None:
    out_mp4 = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    out_mp4.write_bytes(b"master" * 100)

    wdir = out_mp4.parent / "_build_final_master_1080p"
    norm_dir = wdir / "normalized_clips"
    diss_dir = norm_dir / "_dissolve"
    cam_dir = norm_dir / "_cam_v2"
    bus_dir = wdir / "audio" / "buses"
    for d in (diss_dir, cam_dir, bus_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Files that SHOULD be pruned
    concat_mp4 = wdir / "concat_video.mp4"
    concat_mp4.write_bytes(b"x" * 4096)
    mix_bus = bus_dir / "mix_bus.wav"
    mix_bus.write_bytes(b"y" * 2048)
    dlg_shot = wdir / "audio" / "dlg_SHOT_001.wav"
    dlg_shot.write_bytes(b"z" * 1024)
    diss_clip = diss_dir / "dissolve_001.mp4"
    diss_clip.write_bytes(b"d" * 1024)
    cam_clip = cam_dir / "stab_SHOT_001.mp4"
    cam_clip.write_bytes(b"c" * 1024)

    # Files that MUST stay intact (fastcache norm clips + CapCut ambient/foley beds + master_mp4)
    norm_clip = norm_dir / "norm_SHOT_001.mp4"
    norm_clip.write_bytes(b"n" * 2048)
    fast_meta = norm_dir / "norm_SHOT_001.mp4.fastcache.json"
    fast_meta.write_text("{}", encoding="utf-8")
    room_wav = wdir / "audio" / "scene_ambience.wav"
    room_wav.write_bytes(b"r" * 1024)
    foley_wav = wdir / "audio" / "foley_sfx.wav"
    foley_wav.write_bytes(b"f" * 1024)

    stats = MasterAssembler.prune_assemble_scratch(out_mp4)
    assert stats["removed_files"] == 5
    assert stats["freed_bytes"] == 4096 + 2048 + 1024 + 1024 + 1024
    assert not concat_mp4.exists()
    assert not mix_bus.exists()
    assert not dlg_shot.exists()
    assert not diss_clip.exists()
    assert not cam_clip.exists()

    assert out_mp4.is_file()
    assert norm_clip.is_file()
    assert fast_meta.is_file()
    assert room_wav.is_file()
    assert foley_wav.is_file()


def test_cli_assemble_parser_accepts_no_ui_sync_and_prune_scratch() -> None:
    parser = mcli.build_parser()
    ns = parser.parse_args(["assemble", "proj_dir", "--no-ui-sync", "--prune-scratch"])
    assert ns.no_ui_sync is True
    assert ns.prune_scratch is True
