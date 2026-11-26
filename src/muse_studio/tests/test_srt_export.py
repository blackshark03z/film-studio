"""Adapted SRT export: `core.srt_export`, the `export-srt` CLI command and the post-compile hook."""
import json
from pathlib import Path

import pytest

import muse_studio.cli as cli
from muse_studio.core import srt_export
from muse_studio.core.srt_export import export_adapted_srt, format_srt_time

ORIGINAL_SRT = "1\n00:00:01,000 --> 00:00:02,000\nXin chao\n\n2\n00:00:03,000 --> 00:00:04,000\nTam biet\n"


def _shot(sid, start, end, **kw):
    d = {"shot_id": sid, "source_start_s": start, "source_end_s": end}
    d.update(kw)
    return d


def _make_project(tmp_path: Path, shots, *, bible=True, master=None):
    """<tmp>/input/farmer/<original>.srt + <tmp>/proj with a manifest and an optional story bible."""
    inp = tmp_path / "input" / "farmer"
    inp.mkdir(parents=True)
    src = inp / "farmer.srt"
    src.write_bytes(ORIGINAL_SRT.encode("utf-8"))
    proj = tmp_path / "proj_farmer"
    proj.mkdir()
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")
    if bible:
        (proj / "story_bible.json").write_text(json.dumps({"source_srt_path": str(src)}), encoding="utf-8")
    if master is not None:
        (proj / "MASTER_OUTPUT").mkdir()
        (proj / "MASTER_OUTPUT" / "final_master_1080p.srt").write_text(master, encoding="utf-8")
    return proj, src


SHOTS = [
    _shot("S1", 1.0, 2.5, speaker="Lan", dialogue="Xin chao"),
    _shot("S2", 1.0, 2.5, speaker="Lan", dialogue="Xin chao"),  # merged into S1
    _shot("S3", 3.0, 3661.0415, narration="Dem xuong"),
    _shot("S4", 5.0, 6.0),  # no text -> not a cue
    _shot("S5", None, None, dialogue="Thieu gio"),  # no times -> skipped + counted
    _shot("S6", 7.0, 8.0, speaker="Ba", voiceover_text="Loi dan"),  # speaker only prefixes dialogue
]


def test_format_srt_time():
    assert format_srt_time(0) == "00:00:00,000"
    assert format_srt_time(3661.0415) == "01:01:01,042"
    assert format_srt_time(59.9996) == "00:01:00,000"


def test_manifest_happy_case(tmp_path):
    proj, src = _make_project(tmp_path, SHOTS)
    out = export_adapted_srt(proj)
    assert out == proj / "final" / "proj_farmer_preview_adapted.srt"       # source times: a preview
    raw = out.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf") and b"\r" not in raw
    assert raw.decode("utf-8") == (
        "1\n00:00:01,000 --> 00:00:02,500\nLan: Xin chao\n\n"
        "2\n00:00:03,000 --> 01:01:01,042\nDem xuong\n\n"
        "3\n00:00:07,000 --> 00:00:08,000\nLoi dan\n"
    )
    assert not list(out.parent.glob("*.tmp"))


def test_skipped_shots_are_counted(tmp_path):
    proj, _ = _make_project(tmp_path, SHOTS)
    cues, skipped = srt_export._manifest_cues(proj / "shots_manifest.json")
    assert len(cues) == 3
    assert skipped == 1


def test_same_line_with_different_times_is_not_merged(tmp_path):
    shots = [
        _shot("A", 1.0, 2.0, speaker="X", dialogue="Hi"),
        _shot("B", 3.0, 4.0, speaker="X", dialogue="Hi"),
    ]
    proj, _ = _make_project(tmp_path, shots)
    text = export_adapted_srt(proj).read_text(encoding="utf-8")
    assert text.count("-->") == 2


def test_master_preferred_when_present(tmp_path):
    master = "1\n00:00:00,500 --> 00:00:01,500\nCut line\n"
    proj, _ = _make_project(tmp_path, SHOTS, master=master)
    out = export_adapted_srt(proj)
    assert out.name == "proj_farmer_adapted.srt"
    assert out.read_text(encoding="utf-8") == master
    forced = export_adapted_srt(proj, prefer="manifest", name="manifest_only")
    assert forced.name == "manifest_only_preview_adapted.srt"
    assert "Lan: Xin chao" in forced.read_text(encoding="utf-8")
    export_adapted_srt(proj, prefer="manifest")                        # a preview never replaces the delivered file
    assert out.read_text(encoding="utf-8") == master


def test_prefer_master_missing_raises(tmp_path):
    proj, _ = _make_project(tmp_path, SHOTS)
    with pytest.raises(ValueError, match="master"):
        export_adapted_srt(proj, prefer="master")
    with pytest.raises(ValueError, match="prefer"):
        export_adapted_srt(proj, prefer="bogus")


def test_output_in_final_and_original_unchanged(tmp_path):
    proj, src = _make_project(tmp_path, SHOTS)
    before = src.read_bytes()
    out = export_adapted_srt(proj, name="custom")
    assert out.parent == proj / "final"
    assert out.name == "custom_preview_adapted.srt"
    assert src.read_bytes() == before
    assert [p.name for p in src.parent.iterdir() if p.is_file()] == ["farmer.srt"]
    assert [p.name for p in out.parent.iterdir()] == ["custom_preview_adapted.srt"]


def test_explicit_source_srt_and_relative_bible_path(tmp_path):
    proj, src = _make_project(tmp_path, SHOTS, bible=False)
    other = tmp_path / "elsewhere" / "orig.srt"
    other.parent.mkdir()
    other.write_text(ORIGINAL_SRT, encoding="utf-8")
    assert export_adapted_srt(proj, source_srt=other).parent == proj / "final"
    (proj / "story_bible.json").write_text(json.dumps({"source_srt_path": "../elsewhere/orig.srt"}), encoding="utf-8")
    assert export_adapted_srt(proj).parent == proj / "final"
    assert not (other.parent / "final").exists()


def test_refuse_when_no_source(tmp_path):
    proj, _ = _make_project(tmp_path, SHOTS, bible=False)
    with pytest.raises(ValueError, match="no source SRT"):
        export_adapted_srt(proj)
    (proj / "story_bible.json").write_text(json.dumps({"source_srt_path": "missing.srt"}), encoding="utf-8")
    with pytest.raises(ValueError, match="not found"):
        export_adapted_srt(proj)


def test_refuse_manifest_without_cues(tmp_path):
    shots = [_shot("S1", 1.0, 2.0), _shot("S2", None, None, dialogue="no times")]
    proj, src = _make_project(tmp_path, shots)
    with pytest.raises(ValueError, match="no dialogue/narration cues"):
        export_adapted_srt(proj)
    assert not (src.parent / "final").exists()


def test_refuse_output_outside_final(tmp_path):
    proj, src = _make_project(tmp_path, SHOTS)
    before = src.read_bytes()
    with pytest.raises(ValueError, match="directly inside"):
        export_adapted_srt(proj, name="../escape")
    with pytest.raises(ValueError, match="directly inside"):
        export_adapted_srt(proj, name="sub/dir")
    assert src.read_bytes() == before
    assert not (tmp_path / "input" / "escape_adapted.srt").exists()


def test_source_inside_final_is_never_overwritten(tmp_path):
    proj, src = _make_project(tmp_path, SHOTS)
    final = proj / "final"
    final.mkdir()
    clash = final / "proj_farmer_preview_adapted.srt"
    clash.write_text(ORIGINAL_SRT, encoding="utf-8")
    with pytest.raises(ValueError, match="overwrite the source"):
        export_adapted_srt(proj, source_srt=clash)
    assert clash.read_text(encoding="utf-8") == ORIGINAL_SRT


# ---------------------------------------------------------------- CLI


def test_cli_export_srt_ok(tmp_path, capsys):
    proj, src = _make_project(tmp_path, SHOTS)
    assert cli.main(["export-srt", str(proj)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("[+] Adapted SRT -> ")
    assert out.strip().endswith("(3 cues)")
    assert (proj / "final" / "proj_farmer_preview_adapted.srt").is_file()
    assert not (src.parent / "final").exists()


def test_cli_export_srt_options(tmp_path, capsys):
    proj, src = _make_project(tmp_path, SHOTS, bible=False)
    rc = cli.main(["export-srt", str(proj), "--source-srt", str(src), "--name", "n1", "--prefer", "manifest"])
    assert rc == 0
    assert (proj / "final" / "n1_preview_adapted.srt").is_file()


def test_cli_export_srt_errors_return_2(tmp_path, capsys):
    proj, _ = _make_project(tmp_path, SHOTS, bible=False)
    assert cli.main(["export-srt", str(proj)]) == 2
    assert capsys.readouterr().err.startswith("[!] export-srt: ")


# ---------------------------------------------------------------- compile hook


def _fake_compile(monkeypatch):
    def fake(**kwargs):
        manifest = {"total_shots": 6, "bible_warnings": [], "coverage_warnings": []}
        return Path("shots_manifest.json"), Path("shots.csv"), manifest

    monkeypatch.setattr(cli.ScreenplayCompiler, "compile_project_dir", staticmethod(fake))


def test_compile_parser_flag():
    assert cli.build_parser().parse_args(["compile", "p"]).no_export_srt is False
    assert cli.build_parser().parse_args(["compile", "p", "--no-export-srt"]).no_export_srt is True


def test_compile_exports_by_default_and_flag_disables(tmp_path, monkeypatch, capsys):
    # compile_project_dir is stubbed (a real compile is heavy); the manifest is already on disk.
    _fake_compile(monkeypatch)
    proj, src = _make_project(tmp_path, SHOTS)
    final_srt = proj / "final" / "proj_farmer_preview_adapted.srt"

    assert cli.main(["compile", str(proj), "--no-export-srt"]) == 0
    assert not final_srt.exists()

    assert cli.main(["compile", str(proj)]) == 0
    assert final_srt.is_file()
    assert "[+] Adapted SRT -> " in capsys.readouterr().out


def test_compile_hook_failure_does_not_fail_compile(tmp_path, monkeypatch, capsys):
    _fake_compile(monkeypatch)
    proj, src = _make_project(tmp_path, [_shot("S1", 1.0, 2.0)])  # no cues -> export raises ValueError
    assert cli.main(["compile", str(proj)]) == 0
    assert "[!] export-srt skipped" in capsys.readouterr().err
    assert not (proj / "final").exists()


def test_compile_hook_silent_without_source_srt_path(tmp_path, monkeypatch, capsys):
    _fake_compile(monkeypatch)
    proj, src = _make_project(tmp_path, SHOTS, bible=False)
    assert cli.main(["compile", str(proj)]) == 0
    captured = capsys.readouterr()
    assert "Adapted SRT" not in captured.out and "[!]" not in captured.err
    assert not (proj / "final").exists()
