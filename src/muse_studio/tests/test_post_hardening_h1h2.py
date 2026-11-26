"""Post-stage hardening: h1 `assemble` must not silently lose shots, h2 adapted SRT never lands in the script folder."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import muse_studio.cli as cli
from muse_studio.core.srt_export import export_adapted_srt, export_adapted_srt_with_count

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")

ORIGINAL_SRT = "1\n00:00:01,000 --> 00:00:02,000\nXin chao\n"


# ------------------------------------------------------------------ helpers


def _make_clip(path: Path, *, big: bool) -> None:
    """Tiny real mp4: noisy 1 s clip (> 100 KB) or a flat colour card (a few KB)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    src = "color=c=red:s=160x90:r=12:d=1" if not big else "testsrc2=s=640x360:r=24:d=1"
    vf = [] if not big else ["-vf", "noise=alls=100:allf=t+u"]
    cmd = [FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", src, *vf]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast"]
    if big:
        cmd += ["-b:v", "6M", "-minrate", "6M", "-maxrate", "6M", "-bufsize", "6M"]
    cmd += ["-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True)


def _project(tmp_path: Path, shot_ids) -> Path:
    proj = tmp_path / "proj"
    proj.mkdir()
    shots = [{"shot_id": sid, "duration_s": 1.0} for sid in shot_ids]
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    return proj


def _run_assemble(proj: Path, *extra):
    args = cli.build_parser().parse_args(["assemble", str(proj), *extra])
    return cli.cmd_assemble(args)


@pytest.fixture
def fake_assembler(monkeypatch):
    seen = {}

    def fake(**kw):
        seen["clip_ids"] = sorted(kw["clip_paths_by_shot"])
        return {"success": True, "shots_assembled": len(kw["clip_paths_by_shot"])}

    monkeypatch.setattr(cli.MasterAssembler, "assemble_project", staticmethod(fake))
    monkeypatch.setattr(cli, "sync_project_to_web_ui", lambda *a, **k: None)
    return seen


# ------------------------------------------------------------------ h1


@needs_ffmpeg
def test_small_clip_is_logged_and_not_a_candidate(tmp_path, capsys):
    proj = _project(tmp_path, ["S01", "S02"])
    _make_clip(proj / "verified_clips" / "S01.mp4", big=True)
    _make_clip(proj / "verified_clips" / "S02.mp4", big=False)
    assert (proj / "verified_clips" / "S01.mp4").stat().st_size >= cli.MIN_CLIP_BYTES
    small = proj / "verified_clips" / "S02.mp4"
    assert small.stat().st_size < cli.MIN_CLIP_BYTES

    manifest = json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))
    cand = cli._discover_all_clip_candidates(proj, manifest)
    err = capsys.readouterr().err
    assert sorted(cand) == ["S01"]
    assert "clip skipped for shot S02" in err and str(small) in err
    assert f"{small.stat().st_size} bytes" in err and "likely truncated" in err


@needs_ffmpeg
def test_assemble_fails_listing_missing_shots(tmp_path, capsys, fake_assembler):
    proj = _project(tmp_path, ["S01", "S02", "S03"])
    _make_clip(proj / "verified_clips" / "S01.mp4", big=True)
    _make_clip(proj / "verified_clips" / "S02.mp4", big=False)  # too small -> dropped
    # S03 has no file at all
    assert _run_assemble(proj) == 1
    cap = capsys.readouterr()
    out = json.loads(cap.out)
    assert out["success"] is False and out["error"] == "MISSING_SHOTS"
    assert out["missing_shots"] == ["S02", "S03"]
    assert out["total_shots"] == 3 and out["shots_found"] == 1
    assert "clip skipped for shot S02" in cap.err
    assert "clip_ids" not in fake_assembler  # assembler never ran


@needs_ffmpeg
def test_assemble_allow_missing_warns_and_reports(tmp_path, capsys, fake_assembler):
    proj = _project(tmp_path, ["S01", "S02", "S03"])
    _make_clip(proj / "verified_clips" / "S01.mp4", big=True)
    _make_clip(proj / "verified_clips" / "S02.mp4", big=False)
    assert _run_assemble(proj, "--allow-missing") == 0
    cap = capsys.readouterr()
    out = json.loads(cap.out)
    assert fake_assembler["clip_ids"] == ["S01"]
    assert out["shots_assembled"] == 1 and out["total_shots"] == 3 and out["missing_shots"] == ["S02", "S03"]
    assert "--allow-missing" in cap.err and "S02, S03" in cap.err


@needs_ffmpeg
def test_assemble_all_present_reports_no_missing(tmp_path, capsys, fake_assembler):
    proj = _project(tmp_path, ["S01", "S02"])
    for sid in ("S01", "S02"):
        _make_clip(proj / "verified_clips" / f"{sid}.mp4", big=True)
    assert _run_assemble(proj) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["shots_assembled"] == 2 and out["total_shots"] == 2 and out["missing_shots"] == []


def test_assemble_flag_default_off():
    p = cli.build_parser()
    assert p.parse_args(["assemble", "x"]).allow_missing is False
    assert p.parse_args(["assemble", "x", "--allow-missing"]).allow_missing is True


# ------------------------------------------------------------------ h2


def _srt_project(tmp_path: Path):
    inp = tmp_path / "input" / "farmer"
    inp.mkdir(parents=True)
    src = inp / "farmer.srt"
    src.write_text(ORIGINAL_SRT, encoding="utf-8")
    proj = tmp_path / "proj_farmer"
    proj.mkdir()
    shot = {"shot_id": "S1", "source_start_s": 1.0, "source_end_s": 2.5, "speaker": "Lan", "dialogue": "Xin chao"}
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": [shot]}), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps({"source_srt_path": str(src)}), encoding="utf-8")
    return proj, src


def test_default_output_is_project_final_not_script_folder(tmp_path):
    proj, src = _srt_project(tmp_path)
    before = sorted(p.name for p in src.parent.iterdir())
    out = export_adapted_srt(proj)
    assert out == proj / "final" / "proj_farmer_preview_adapted.srt"
    assert out.is_file()
    assert sorted(p.name for p in src.parent.iterdir()) == before  # script folder untouched
    assert src.read_text(encoding="utf-8") == ORIGINAL_SRT


def test_out_dir_override_and_relative(tmp_path):
    proj, src = _srt_project(tmp_path)
    custom = tmp_path / "elsewhere"
    out, n = export_adapted_srt_with_count(proj, out_dir=custom)
    assert out == custom / "proj_farmer_preview_adapted.srt" and n == 1
    rel = export_adapted_srt(proj, out_dir=Path("exports"), name="rel")
    assert rel == proj / "exports" / "rel_preview_adapted.srt"
    assert not (src.parent / "final").exists()


@pytest.mark.parametrize(
    "name, expected",
    [
        ("film", "film_preview_adapted.srt"),
        ("film.srt", "film_preview_adapted.srt"),
        ("film_adapted.srt", "film_preview_adapted.srt"),
        ("film_adapted", "film_preview_adapted.srt"),
        ("film_preview_adapted.srt", "film_preview_adapted.srt"),
        ("film_preview_adapted", "film_preview_adapted.srt"),
        ("FILM_ADAPTED.SRT", "FILM_preview_adapted.srt"),
    ],
)
def test_name_suffix_never_doubled(tmp_path, name, expected):
    proj, _ = _srt_project(tmp_path)
    assert export_adapted_srt(proj, name=name).name == expected


def test_source_inside_out_dir_is_never_overwritten(tmp_path):
    proj, _ = _srt_project(tmp_path)
    clash = proj / "final" / "proj_farmer_preview_adapted.srt"
    clash.parent.mkdir()
    clash.write_text(ORIGINAL_SRT, encoding="utf-8")
    with pytest.raises(ValueError, match="overwrite the source"):
        export_adapted_srt(proj, source_srt=clash)
    assert clash.read_text(encoding="utf-8") == ORIGINAL_SRT


def test_cli_out_dir_and_name(tmp_path, capsys):
    proj, src = _srt_project(tmp_path)
    out_dir = tmp_path / "cli_out"
    rc = cli.main(["export-srt", str(proj), "--out-dir", str(out_dir), "--name", "x_adapted.srt"])
    assert rc == 0
    assert (out_dir / "x_preview_adapted.srt").is_file()
    assert capsys.readouterr().out.startswith("[+] Adapted SRT -> ")
    assert not (src.parent / "final").exists()
