r"""Dev Package #55: Web UI projection cross-drive copy dedup + low-disk guard (`C:` protection).

Fixes two critical disk/IO bugs discovered during live 3-episode production (`C:\` at 1.32 GiB):
1. `_mirror_media()` checked `dst.stat().st_ino == src.stat().st_ino`, which is ALWAYS False when
   `src` is on `D:\` and `PROJECTS_DIR` is on `C:\`. Every `ui-projection` deleted and re-copied
   all 130+ `.mp4` files (~1.5 GiB per wave!) across drives. Now `copy2` preserves mtime and
   unchanged `(size, mtime_ns)` cross-drive copies are reused with zero IO.
2. When `os.link()` fails across drives (`OSError`) and destination free space is below the safety
   floor (`4 GiB`, configurable via `STUDIO_UI_SYNC_MIN_FREE_GB`), `_mirror_media` skips copying
   heavy media onto the constrained system drive and returns `src` directly so `project.json`
   stays valid without risking `C:\` disk exhaustion.
"""
from __future__ import annotations

from collections import namedtuple
import json
import os
from pathlib import Path

from muse_studio import cli as MCLI

_Usage = namedtuple("usage", ["total", "used", "free"])


def test_ui_sync_skips_cross_drive_copy_when_dest_drive_low_on_space(tmp_path: Path, monkeypatch) -> None:
    ui_root = tmp_path / "ui_projects"
    proj = tmp_path / "film_on_d"
    (proj / "verified_clips").mkdir(parents=True)
    (proj / "assets" / "setups").mkdir(parents=True)

    clip = proj / "verified_clips" / "SHOT_001_CH01.mp4"
    clip.write_bytes(b"video-bytes-" * 1000)
    kf = proj / "assets" / "setups" / "KF_SHOT_001_CH01.png"
    kf.write_bytes(b"png-bytes-" * 200)

    (proj / "shots_manifest.json").write_text(
        json.dumps(
            {
                "project_title": "Low Disk Guard Film",
                "shots": [
                    {
                        "shot_id": "SHOT_001_CH01",
                        "order": 1,
                        "compiled_prompt": "Wide shot.",
                        "first_frame_path": str(kf),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (proj / "qc_audit_report.json").write_text(
        json.dumps(
            {
                "passed_clips": {"SHOT_001_CH01": str(clip)},
                "per_shot_qc": {"SHOT_001_CH01": {"verdict": "PASS"}},
            }
        ),
        encoding="utf-8",
    )

    orig_lazy = MCLI._lazy
    monkeypatch.setattr(MCLI, "_lazy", lambda name: ui_root if name == "PROJECTS_DIR" else orig_lazy(name))
    # Simulate cross-drive os.link failure (WinError 17 / EXDEV) and 1.2 GiB free on C:\
    monkeypatch.setattr(os, "link", lambda s, d: (_ for _ in ()).throw(OSError(17, "Cross-device link")))
    monkeypatch.setattr(os, "symlink", lambda s, d: (_ for _ in ()).throw(OSError(1314, "Privilege not held")))
    monkeypatch.setattr("shutil.disk_usage", lambda _p: _Usage(100 * 1024**3, 98 * 1024**3, int(1.2 * 1024**3)))

    out_proj = MCLI._sync_project_to_web_ui_locked(proj, "proj_lowdisk", atomic=False)
    assert out_proj is not None and out_proj.is_file()
    doc = json.loads(out_proj.read_text(encoding="utf-8"))
    # Must NOT write duplicate clip onto constrained destination drive; references source clip directly!
    assert not (ui_root / "proj_lowdisk" / "clips" / "SHOT_001_CH01.mp4").exists()
    assert doc["shots"][0]["output_clip"] == str(clip)


def test_ui_sync_reuses_existing_cross_drive_copy_without_rewriting(tmp_path: Path, monkeypatch) -> None:
    ui_root = tmp_path / "ui_projects"
    proj = tmp_path / "film_on_d"
    (proj / "verified_clips").mkdir(parents=True)
    clip = proj / "verified_clips" / "SHOT_001_CH01.mp4"
    clip.write_bytes(b"video-bytes-" * 500)

    (proj / "shots_manifest.json").write_text(
        json.dumps({"shots": [{"shot_id": "SHOT_001_CH01", "order": 1, "compiled_prompt": "Wide."}]}),
        encoding="utf-8",
    )
    (proj / "qc_audit_report.json").write_text(
        json.dumps({"passed_clips": {"SHOT_001_CH01": str(clip)}, "per_shot_qc": {"SHOT_001_CH01": {"verdict": "PASS"}}}),
        encoding="utf-8",
    )

    copies = {"n": 0}
    orig_copy2 = __import__("shutil").copy2

    def tracked_copy(s, d, *a, **kw):
        copies["n"] += 1
        return orig_copy2(s, d, *a, **kw)

    orig_lazy = MCLI._lazy
    monkeypatch.setattr(MCLI, "_lazy", lambda name: ui_root if name == "PROJECTS_DIR" else orig_lazy(name))
    monkeypatch.setattr(os, "link", lambda s, d: (_ for _ in ()).throw(OSError(17, "Cross-device link")))
    monkeypatch.setattr(os, "symlink", lambda s, d: (_ for _ in ()).throw(OSError(1314, "Privilege not held")))
    monkeypatch.setattr("shutil.disk_usage", lambda _p: _Usage(100 * 1024**3, 50 * 1024**3, 50 * 1024**3))
    monkeypatch.setattr("shutil.copy2", tracked_copy)
    monkeypatch.setattr("shutil.copyfile", tracked_copy)

    MCLI._sync_project_to_web_ui_locked(proj, "proj_plenty", atomic=False)
    assert copies["n"] == 1
    # Second sync with unchanged source clip must NOT unlink and re-copy!
    MCLI._sync_project_to_web_ui_locked(proj, "proj_plenty", atomic=False)
    assert copies["n"] == 1
