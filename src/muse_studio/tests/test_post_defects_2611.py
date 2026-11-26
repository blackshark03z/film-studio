"""Post / sound / delivery defects from the 2026-11-26 pipeline review (findings 8-11, M5).

Unit tests per item plus one offline assemble of synthetic clips that checks the OUTPUT: music policy, fades,
cross-dissolve, stems null-sum, title, supers, subtitles, master lock and promo conform.
"""
import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from muse_studio.cli import cmd_deliver
from muse_studio.core.cinema_audio_engine import CinemaAudioEngine
from muse_studio.core.delivery_packager import DeliveryPackager, PromoGateError
from muse_studio.core.master_assembler import MasterAssembler

FILM_TITLE = "The Farmer's Oath"


# ----------------------------------------------------------------------------- helpers
def _solid_clip(path: Path, rgb, duration_s: float = 3.4, tone_hz: float = 165.0, tone_vol: float = 0.25) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    hexcol = "0x%02x%02x%02x" % tuple(rgb)
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", f"color=c={hexcol}:s=1280x720:r=24:d={duration_s}",
            "-f", "lavfi", "-i", f"sine=frequency={tone_hz}:sample_rate=48000:duration={duration_s}",
            "-af", f"volume={tone_vol}",
            "-vf", "noise=c0s=3:c0f=t,format=yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-shortest", str(path),
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
    )
    return path


def _frame_rgb(media: Path, t: float):
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(media), "-frames:v", "1",
         "-vf", "scale=32:18", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True,
    ).stdout
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.float64)
    return arr.mean(axis=0)  # (R, G, B)


def _luma(rgb) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _read_f32_stereo(media: Path) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(media), "-vn", "-ac", "2", "-ar", "48000", "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2)


# ----------------------------------------------------------------------------- unit: foley / ambience
def test_foley_fires_on_action_events_not_on_static_state():
    kinds = CinemaAudioEngine.foley_kinds_for_text
    assert kinds("Farmer stands in the yard holding a tag, chair beside him.") == []
    assert kinds("The judge is seated at the court bench; a badge on his coat.") == []
    assert "door_latch" in kinds("He opens the gate door.")
    assert "paper_rustle" in kinds("She flips the clipboard paper on the console.")
    assert "chair_shift" in kinds("He sits down on the chair.")
    assert "footsteps" in kinds("Farmer walks across the yard.")
    assert "keyboard_type" in kinds("Types on the console keyboard.")


def test_unknown_location_gets_neutral_room_tone_never_a_named_bed():
    arch = CinemaAudioEngine._classify_location_archetype
    assert arch("LOC_ACADEMY_HALL") == "room_tone"
    assert arch("LOC_NEXT_TEXT") == "room_tone"
    assert arch("") == "room_tone"
    assert arch("LOC_FARM_YARD") == "exterior"
    assert arch("LOC_COURTROOM") == "courtroom"
    assert arch("LOC_COCKPIT") == "cockpit"
    # whole tokens only: "cabinet" / "stationery" are not cabin / station
    assert arch("LOC_CABINET_ROOM") == "room_tone"


# ----------------------------------------------------------------------------- unit: music policy
def test_music_policy_explicit_field_then_string_then_default(tmp_path: Path):
    r = MasterAssembler.resolve_music_policy
    assert r({"music_policy": "none"})["policy"] == "none"
    assert r({"world_rules": {"music_policy": "score"}})["policy"] == "score"
    # explicit field beats the audio_policy string
    assert r({"music_policy": "score", "world_rules": {"audio_policy": "no music"}})["policy"] == "score"
    got = r({"world_rules": {"audio_policy": "native clip audio only; no music; ambience and foley carry the room"}})
    assert got == {"policy": "none", "source": "world_rules.audio_policy"}
    # "native audio only" alone is NOT a no-music statement
    assert r({"world_rules": {"audio_policy": "native clip audio; ambience and foley carry the room"}})["policy"] == "score"
    assert r({})["policy"] == "score"
    bgm = tmp_path / "bgm.wav"
    bgm.write_bytes(b"x")
    assert r({}, bgm_path=bgm)["policy"] == "bgm_file"
    assert r({"music_policy": "bgm_file"}, bgm_path=None)["policy"] == "none"  # missing file: no music, warned
    assert r({"world_rules": {"audio_policy": "no music"}}, explicit="score")["policy"] == "score"


# ----------------------------------------------------------------------------- unit: transitions
def test_transition_kind_maps_fade_and_dissolve_explicitly():
    k = MasterAssembler.transition_kind
    for w in ("fade", "fade_in", "FADE", "fade-to-black", "dip_to_black"):
        assert k(w) == "fade"
    for w in ("dissolve", "cross_dissolve", "crossfade"):
        assert k(w) == "dissolve"
    for w in ("cut", "", None, "match_cut", "whip"):
        assert k(w) == "cut"
    wants = MasterAssembler._wants_fade_in
    prev = {"shot_id": "A"}
    assert wants({"transition_in": "fade"}, prev) is True
    assert wants({"transition_in": "fade_in"}, prev) is True
    assert wants({"transition_in": "cut"}, prev) is False
    # a dissolve between two shots is a blend, not a fade from black; on the first shot it fades in
    assert wants({"transition_in": "dissolve"}, prev) is False
    assert wants({"transition_in": "dissolve"}, None) is True
    assert wants({"transition_in": "cut"}, {"transition_out": "dissolve"}) is False


# ----------------------------------------------------------------------------- unit: titles / SRT
def test_title_resolution_and_id_like_refusal(tmp_path: Path):
    assert DeliveryPackager.is_id_like_title("farmer25_ap1")
    assert DeliveryPackager.is_id_like_title("FARMER_AGY_3MIN")
    assert not DeliveryPackager.is_id_like_title("The Farmer")
    assert not DeliveryPackager.is_id_like_title("Nosferatu")
    bible = {"project_title": "farmer25_ap1", "film_title": FILM_TITLE}
    assert DeliveryPackager.resolve_film_title(bible, {"project_title": "x"}) == FILM_TITLE
    assert DeliveryPackager.resolve_film_title({"project_title": "farmer25_ap1"}) == "farmer25_ap1"
    with pytest.raises(ValueError, match="looks like a project id"):
        DeliveryPackager.render_slate_clip(tmp_path / "o.mp4", kind="opening", title="farmer25_ap1", duration_s=1.0)


def test_assemble_refuses_id_like_title_before_any_encode(tmp_path: Path):
    manifest = {"project_title": "farmer25_ap1", "shots": [{"shot_id": "S1"}]}
    with pytest.raises(ValueError, match="looks like a project id"):
        MasterAssembler.assemble_project(
            manifest, {}, tmp_path / "m" / "o.mp4", story_bible={"project_title": "farmer25_ap1"}, with_titles=True
        )


def test_srt_is_dialogue_only_unless_narration_requested():
    specs = [
        {"shot_id": "S1", "speaker": None, "text": "Dawn over the farm.", "timeline_start_s": 0.0,
         "seg_dur_s": 3.0, "trim_in_s": 0.0, "words": []},
        {"shot_id": "S2", "speaker": "Farmer", "text": "Morning.", "timeline_start_s": 3.0,
         "seg_dur_s": 3.0, "trim_in_s": 0.0, "words": []},
    ]
    srt, _ = DeliveryPackager.build_srt_entries(specs)
    assert "Morning." in "\n".join(srt)
    srt_n, _ = DeliveryPackager.build_srt_entries(specs, include_narration=True)
    assert "Dawn over the farm." in "\n".join(srt_n)


# ----------------------------------------------------------------------------- unit: master lock
def test_deliver_master_resolution_lock_and_ambiguity(tmp_path: Path):
    d = tmp_path / "MASTER_OUTPUT"
    d.mkdir()
    plain = d / "final_master_1080p.mp4"
    mixed = d / "final_master_1080p_mixed.mp4"
    plain.write_bytes(b"a" * 100)
    # one candidate, no lock: that one
    assert MasterAssembler.resolve_locked_master(d)["master"] == plain
    mixed.write_bytes(b"b" * 120)
    # two candidates, no lock: refuse (the AP1 case) unless told explicitly
    with pytest.raises(ValueError, match="ambiguous master"):
        MasterAssembler.resolve_locked_master(d)
    assert MasterAssembler.resolve_locked_master(d, explicit=mixed)["source"] == "explicit"
    # lock on the _mixed master wins over a name guess
    MasterAssembler.write_master_lock(mixed, [{"shot_id": "S1", "start_s": 0.0, "duration_s": 3.0}], 3.0, tmp_path / "b")
    got = MasterAssembler.resolve_locked_master(d)
    assert got["master"] == mixed and got["source"] == "lock" and got["lock"]["shot_timeline"][0]["shot_id"] == "S1"
    # master changed after the lock: refuse, never silently use it
    mixed.write_bytes(b"c" * 130)
    with pytest.raises(ValueError, match="changed after it was locked"):
        MasterAssembler.resolve_locked_master(d)


# ----------------------------------------------------------------------------- promo conform (M5)
def test_promos_are_cut_from_the_locked_master_and_carry_its_audio(tmp_path: Path):
    """A 1 kHz tone is the ONLY thing in the master's audio; the clips carry a 165 Hz voice.
    Every promo segment must carry the tone (the final mix), and the promo must hit the loudness target."""
    clips, shots = [], []
    cols = [(180, 80, 80), (80, 160, 90), (80, 100, 190)]
    for i, rgb in enumerate(cols):
        clips.append(_solid_clip(tmp_path / f"c{i}.mp4", rgb, duration_s=3.4))
        shots.append({"shot_id": f"S{i + 1}", "is_climax_closeup": False})
    master = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    master.parent.mkdir()
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=0x606060:s=1280x720:r=24:d=10.2",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=10.2",
            "-af", "volume=0.03",  # quiet on purpose: the promo must be loudness-normalised
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-shortest", str(master),
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
    )
    timeline = {f"S{i + 1}": {"start_s": 3.4 * i, "duration_s": 3.4} for i in range(3)}
    kit = DeliveryPackager.build_delivery_kit(
        output_mp4=master, normalized_clips=clips, shots=shots, project_title=FILM_TITLE, master_timeline=timeline
    )
    assert kit["audio_source"] == "locked_master"
    assert kit["conformed_shots"] == ["S1", "S2", "S3"] and kit["clip_fallback_shots"] == []

    for key in ("trailer_mp4", "shorts_mp4"):
        pcm = _read_f32_stereo(Path(kit[key])).mean(axis=1)
        win = 12000  # 0.25 s
        ok = loud = 0
        for w0 in range(int(2.1 * 48000) if key == "trailer_mp4" else 0, len(pcm) - win, win):
            seg = pcm[w0:w0 + win]
            if np.sqrt(np.mean(seg ** 2)) < 0.005:
                continue
            loud += 1
            spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
            freqs = np.fft.rfftfreq(len(seg), 1 / 48000)
            band = spec[(freqs > 900) & (freqs < 1100)].sum()
            if band / max(spec.sum(), 1e-12) > 0.9:
                ok += 1
        assert loud >= 6, key
        assert ok >= 0.85 * loud, (key, ok, loud)  # tone (final mix) is in the promo, not the 165 Hz clip voice
        lufs = MasterAssembler.measure_ebur128(Path(kit[key]))
        assert -17.5 <= lufs["integrated_lufs"] <= -14.5, (key, lufs)
        assert lufs["true_peak_dbfs"] <= -1.0, (key, lufs)

    # without a timeline the promo falls back to the clips and says so
    kit2 = DeliveryPackager.build_delivery_kit(
        output_mp4=master, normalized_clips=clips, shots=shots, project_title=FILM_TITLE
    )
    assert kit2["audio_source"] == "normalized_clips" and kit2["conformed_shots"] == []


# ----------------------------------------------------------------------------- shared loudness curve
def test_peaky_mix_reaches_target_with_one_curve_for_mix_and_stems(tmp_path: Path):
    sr = 48000
    t = np.arange(sr * 12) / sr
    bed = (0.03 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
    hits = np.zeros_like(bed)
    for k in range(1, 12):  # one short loud transient per second: little peak headroom, low integrated loudness
        hits[k * sr:k * sr + 480] = 0.5 * np.sin(2 * np.pi * 1000 * t[:480])
    dlg = np.stack([bed, bed], axis=1)
    me = np.stack([hits, hits], axis=1)
    mix_wav = DeliveryPackager.write_pcm_stereo(tmp_path / "mix.wav", dlg + me)
    plain = DeliveryPackager.measure_constant_gain(mix_wav)
    assert plain["peak_limited"] and plain["shortfall_lu"] > 3.0  # constant gain alone would miss the target

    res = DeliveryPackager.loudness_gain_curve(mix_wav, tmp_path / "probe.wav")
    assert res["mode"] == "gain+limiter" and not (tmp_path / "probe.wav").exists()
    assert abs(res["output_i"] + 16.0) <= 1.0 and res["output_tp"] <= -1.5, res["output_i"]
    c = res["curve"][:, None]
    assert np.allclose((dlg + me) * c, dlg * c + me * c, atol=1e-6)
    assert np.max(np.abs((dlg + me) * c)) <= 10 ** (-1.5 / 20)


# ----------------------------------------------------------------------------- offline assemble (output level)
@pytest.fixture(scope="module")
def assembled(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("post2611")
    cols = {
        "S1": (190, 70, 70), "S2": (70, 170, 80), "S3": (70, 90, 200), "S4": (200, 190, 60),
    }
    clips = {sid: _solid_clip(tmp / f"{sid}.mp4", rgb, duration_s=3.4) for sid, rgb in cols.items()}
    bible = {
        "project_title": "farmer25_ap1",
        "film_title": FILM_TITLE,
        "world_rules": {"audio_policy": "native clip audio only; no music; ambience and foley carry the room"},
        "characters": [{"id": "CHAR_FARMER", "name": "Old Farmer", "role": "Farmer", "axis_gaze": "looking screen-right"}],
        "locations": [{"id": "LOC_FARM_YARD", "name": "Farm Yard"}, {"id": "LOC_ACADEMY_HALL", "name": "Academy Hall"}],
    }
    manifest = {
        "project_title": "farmer25_ap1",
        "shots": [
            {"shot_id": "S1", "chapter_id": "CH01", "location": "LOC_FARM_YARD", "primary_character_id": "CHAR_FARMER",
             "gaze": "looking screen-right", "narration": "Dawn over the farm.",
             "action_summary": "Farmer stands in the yard holding a tag, chair beside him.",
             "subject_visible_until_s": 2.0, "audio_mode": "NATIVE_DIALOGUE"},
            {"shot_id": "S2", "chapter_id": "CH01", "location": "LOC_FARM_YARD", "speaker": "Farmer",
             "dialogue": "Morning.", "action_summary": "He opens the gate door.",
             "transition_in": "fade", "audio_mode": "NATIVE_DIALOGUE"},
            {"shot_id": "S3", "chapter_id": "CH02", "location": "LOC_ACADEMY_HALL", "speaker": "Cadet",
             "dialogue": "Hello there.", "action_summary": "Cadet waits.",
             "transition_in": "dissolve", "audio_mode": "NATIVE_DIALOGUE"},
            {"shot_id": "S4", "chapter_id": "CH02", "location": "LOC_ACADEMY_HALL",
             "action_summary": "Cadet walks to the console and types on the keyboard.",
             "transition_in": "cut", "audio_mode": "NATIVE_DIALOGUE"},
        ],
    }
    out = tmp / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    cmds = []
    real_run = subprocess.run

    def spy(cmd, *a, **k):
        if isinstance(cmd, (list, tuple)) and cmd and "ffmpeg" in str(cmd[0]).lower():
            cmds.append([str(x) for x in cmd])
        return real_run(cmd, *a, **k)

    with patch("subprocess.run", side_effect=spy):
        rep = MasterAssembler.assemble_project(
            manifest, clips, out, story_bible=bible, with_titles=True, export_stems=True,
            build_promo_kit=True, enable_film_grain=False,
        )
    return {"rep": rep, "out": out, "cmds": cmds, "tmp": tmp, "work": out.parent / "_build_final_master_1080p"}


def test_assembled_no_music_policy_has_no_score_track(assembled):
    rep, work = assembled["rep"], assembled["work"]
    assert rep["music_policy"]["policy"] == "none" and rep["music_policy"]["track"] is None
    assert not (work / "audio" / "dynamic_score.wav").exists()
    assert not any("sidechaincompress" in " ".join(c) for c in assembled["cmds"])


def test_assembled_foley_log_and_ambience_are_per_shot_actions(assembled):
    log = assembled["rep"]["foley_log"]
    assert log["S1"] == []  # "stands ... holding a tag, chair beside him" is a state, not an action
    assert "door_latch" in log["S2"]
    assert log["S3"] == []
    assert "footsteps" in log["S4"] and "keyboard_type" in log["S4"]


def test_assembled_fade_shot_fades_in_and_dissolve_blends_both_clips(assembled):
    rep, out = assembled["rep"], assembled["out"]
    tl = {t["shot_id"]: t for t in rep["shot_timeline"]}
    # S2 has transition_in: fade -> first frames near black, rising to the clip's own brightness
    s2 = tl["S2"]["start_s"]
    first, later = _luma(_frame_rgb(out, s2 + 0.02)), _luma(_frame_rgb(out, s2 + 1.2))
    assert first < 25 and later > 80 and later > first + 50, (first, later)
    # S3 dissolves from S2: mid-overlap frame holds BOTH clips (green-ish S2 + blue-ish S3)
    b = rep["dissolve_boundaries"]
    assert [x["to"] for x in b] == ["S3"] and b[0]["from"] == "S2" and 0.1 <= b[0]["overlap_s"] <= 0.55
    mid_t = tl["S3"]["start_s"] + b[0]["overlap_s"] / 2
    a_end = _frame_rgb(out, tl["S3"]["start_s"] - 0.15)  # still S2
    b_in = _frame_rgb(out, tl["S3"]["start_s"] + b[0]["overlap_s"] + 0.2)  # fully S3
    mid = _frame_rgb(out, mid_t)
    assert a_end[1] > a_end[2] + 40 and b_in[2] > b_in[1] + 40  # S2 green dominant, S3 blue dominant
    lo_b, hi_b = sorted((a_end[2], b_in[2]))
    lo_g, hi_g = sorted((a_end[1], b_in[1]))
    assert lo_b + 10 < mid[2] < hi_b - 10, (a_end, mid, b_in)  # blue is strictly between: a blend, not a cut
    assert lo_g + 10 < mid[1] < hi_g - 10, (a_end, mid, b_in)
    # runtime accounts for the overlap: master = opening + shots - overlap + credits
    total = 2.5 + sum(t["duration_s"] for t in rep["shot_timeline"]) - b[0]["overlap_s"] + 3.0
    assert abs(rep["duration_s"] - total) < 0.4, (rep["duration_s"], total)
    # SRT / chapters follow the shifted start
    assert tl["S3"]["start_s"] == pytest.approx(tl["S2"]["start_s"] + tl["S2"]["duration_s"] - b[0]["overlap_s"], abs=0.01)


def test_assembled_stems_null_sum_to_the_mix(assembled):
    rep, work = assembled["rep"], assembled["work"]
    assert rep["stem_null_residual_db"] <= -30.0, rep["stem_null_residual_db"]
    assert rep["stem_wav_vs_mix_db"] <= -30.0, rep["stem_wav_vs_mix_db"]
    assert rep["stem_ok"] is True
    # independent check with numpy: delivered lossless stems vs the lossless final mix the master was encoded from
    mix = _read_f32_stereo(work / "audio" / "buses" / "mix_final.wav")
    dlg = _read_f32_stereo(Path(rep["dialogue_stem_wav"]))
    me = _read_f32_stereo(Path(rep["me_stem_wav"]))
    n = min(len(mix), len(dlg), len(me))
    res = mix[:n] - dlg[:n] - me[:n]
    db = 20 * np.log10(max(np.sqrt(np.mean(res ** 2)), 1e-12) / np.sqrt(np.mean(mix[:n] ** 2)))
    assert db <= -30.0, db
    assert Path(rep["me_stem"]).exists() and Path(rep["dialogue_stem"]).exists()
    # the stems also account for the delivered AAC master (negative control: one stem alone does not)
    assert rep["stem_wav_vs_master_db"] <= -30.0, rep["stem_wav_vs_master_db"]
    only_dlg = MasterAssembler._null_residual_db(assembled["out"], [Path(rep["dialogue_stem_wav"])])
    assert only_dlg > -12.0, only_dlg


def test_assembled_title_supers_and_subtitles(assembled):
    rep, out = assembled["rep"], assembled["out"]
    assert rep["film_title"] == FILM_TITLE
    assert not any(w.startswith("title_looks_like_id") for w in rep["qc_warnings"])
    # supers never outlast their shot: every overlay window ends before its clip does, and S1's subject
    # leaves at 2.0 s so its super ends there
    wins = []
    for c in assembled["cmds"]:
        txt = " ".join(c)
        wins += [(float(a), float(b)) for a, b in re.findall(r"overlay=\d+:\d+:enable='between\(t,([\d.]+),([\d.]+)\)'", txt)]
    assert wins, "no super overlay found"
    assert all(b <= 3.4 - 0.15 + 1e-6 for _, b in wins), wins
    assert any(abs(b - 2.0) < 1e-6 for _, b in wins), wins
    log = rep["super_log"]
    assert log and all(x["t1_s"] <= x["clip_dur_s"] - 0.15 + 0.01 for x in log), log
    assert [x["t1_s"] for x in log if x["shot_id"] == "S1" and x["kind"] == "tag"] == [2.0]
    # subtitles: dialogue only; the narration-only shot S1 has no cue
    srt = Path(rep["sidecar_srt"]).read_text(encoding="utf-8")
    assert "Morning." in srt and "Hello there." in srt
    assert "Dawn over the farm" not in srt


def test_assembled_master_lock_drives_deliver_and_promos_use_the_master(assembled):
    rep, out = assembled["rep"], assembled["out"]
    lock = json.loads(Path(rep["master_lock"]).read_text(encoding="utf-8"))
    assert lock["master_mp4"] == out.name and lock["title"] == FILM_TITLE
    assert [t["shot_id"] for t in lock["shot_timeline"]] == ["S1", "S2", "S3", "S4"]
    assert MasterAssembler.resolve_locked_master(out.parent)["source"] == "lock"
    assert lock["loudness_ok"] is True and rep["loudness_ok"] is True, rep["ebur128"]
    kit = rep["promo_kit"]
    assert kit["audio_source"] == "locked_master"
    assert Path(kit["trailer_mp4"]).exists() and Path(kit["shorts_mp4"]).exists()
    assert -17.5 <= MasterAssembler.measure_ebur128(Path(kit["trailer_mp4"]))["integrated_lufs"] <= -14.5


# ----------------------------------------------------------------------------- review follow-ups
def test_foley_ignores_negated_actions_and_described_states():
    kinds = CinemaAudioEngine.foley_kinds_for_text
    for quiet in (
        "He holds the door open.", "He keeps the door closed.", "She leaves the garden gate open.",
        "The door is propped open.", "He stands with the barn door open.",
        "The door is closed.", "The gate remains open.", "The barn door stands half-open.",
        "He does not open the door.", "She never closes the gate.", "He can't open the hatch.",
        "He refuses to open the door.", "He waits without opening the door.", "The open door lets light in.",
    ):
        assert "door_latch" not in kinds(quiet), quiet
    assert "door_latch" in kinds("He opens the door.")
    assert "door_latch" in kinds("He pushes the door open.")
    assert "footsteps" in kinds("He holds the door open and walks through.")
    assert "door_latch" in kinds("The door closes behind him.")
    assert "door_latch" in kinds("He does not speak, but opens the door.")
    assert "footsteps" in kinds("Without a word, Farmer walks across the yard.")
    # scenery and seated poses are not events
    assert kinds("Andre sits on the porch steps at dusk with his elbows on his knees, staring out.") == []
    assert kinds("Straight rows of low green soybeans run to the horizon under a flat late sky.") == []
    assert "footsteps" in kinds("One student takes a single step back.")
    assert "footsteps" in kinds("He takes a step forward.")
    assert "footsteps" in kinds("Jaylen runs to the porch.")
    assert "chair_shift" in kinds("He sits in the chair.")


def test_id_like_titles_cover_uppercase_and_slugs_but_not_real_titles():
    for bad in ("FARM01", "FILM123", "FARMER-AGY-3MIN", "farmer25-ap1", "the-farmer-cut", "farm01"):
        assert DeliveryPackager.is_id_like_title(bad), bad
    for good in ("Se7en", "M3GAN", "Catch-22", "Spider-Man", "X-Men", "Jack-in-the-Box", "1917", "9-1-1", "WALL-E"):
        assert not DeliveryPackager.is_id_like_title(good), good


def test_loudness_verdict_of_the_encoded_master():
    v = MasterAssembler.loudness_verdict
    assert v({"integrated_lufs": -16.3, "true_peak_dbfs": -1.5}) is True
    assert v({"integrated_lufs": -16.0, "true_peak_dbfs": -1.4}) is False
    assert v({"integrated_lufs": -16.0, "true_peak_dbfs": -1.1}) is False
    assert v({"integrated_lufs": -25.5, "true_peak_dbfs": -1.5}) is False
    assert v({"integrated_lufs": -16.0, "true_peak_dbfs": 0.2}) is False
    assert v({}) is None


def test_lock_rejects_same_size_change_and_unreadable_file(tmp_path: Path):
    d = tmp_path / "MASTER_OUTPUT"
    d.mkdir()
    m = d / "final_master_1080p.mp4"
    m.write_bytes(b"a" * 100)
    MasterAssembler.write_master_lock(m, [{"shot_id": "S1", "start_s": 0.0, "duration_s": 3.0}], 3.0, tmp_path / "b")
    m.write_bytes(b"z" * 100)  # same name, same size, other content
    with pytest.raises(ValueError, match="changed after it was locked"):
        MasterAssembler.resolve_locked_master(d)
    assert MasterAssembler.resolve_locked_master(d, explicit=m)["lock"] is None
    for broken in ("{ not json", "[]", "{}"):
        (d / MasterAssembler.LOCK_NAME).write_text(broken, encoding="utf-8")
        with pytest.raises(ValueError, match="unreadable"):
            MasterAssembler.resolve_locked_master(d)
        assert MasterAssembler.resolve_locked_master(d, explicit=m)["source"] == "explicit"


def test_deliver_needs_a_matching_lock_that_passed_its_gates(tmp_path: Path, capsys):
    (tmp_path / "shots_manifest.json").write_text(
        json.dumps({"shots": [{"shot_id": "S1"}, {"shot_id": "S2"}]}), encoding="utf-8"
    )
    (tmp_path / "story_bible.json").write_text(json.dumps({"film_title": FILM_TITLE}), encoding="utf-8")
    out = tmp_path / "MASTER_OUTPUT"
    master = _solid_clip(out / "final_master_1080p.mp4", (90, 90, 90), duration_s=3.0)
    build = out / "_build_final_master_1080p"
    (build / "normalized_clips").mkdir(parents=True)
    for sid in ("S1", "S2"):  # S2 has a clip on disk but is not in the locked master
        (build / "normalized_clips" / f"norm_{sid}.mp4").write_bytes(b"x")
    timeline = [{"shot_id": "S1", "start_s": 0.0, "duration_s": 3.0}]
    calls = []

    def fake_kit(**kw):
        calls.append(kw)
        return {}

    def run(master_arg=None):
        return cmd_deliver(argparse.Namespace(project_dir=str(tmp_path), master=master_arg))

    def lock(duration_s, loudness_ok=True, stem_ok=True):
        MasterAssembler.write_master_lock(
            master, timeline, duration_s, build, loudness_ok=loudness_ok, stem_ok=stem_ok
        )

    with patch.object(DeliveryPackager, "build_delivery_kit", side_effect=fake_kit):
        for kw, gate in (
            ({"loudness_ok": False}, "loudness gate"), ({"stem_ok": False}, "stem null-sum gate"),
            ({"loudness_ok": None}, "loudness gate"), ({"stem_ok": None}, "stem null-sum gate"),
            ({"loudness_ok": None, "stem_ok": None}, "loudness and stem null-sum gate"),
        ):
            lock(3.0, **kw)
            assert run() == 2 and run(str(master)) == 2 and calls == []
            assert gate in capsys.readouterr().out
        lock(4.0)  # the lock's duration no longer matches the file
        assert run() == 2 and run(str(master)) == 2 and calls == []
        assert "stale" in capsys.readouterr().out
        lock(3.0)
        assert run() == 0 and run(str(master)) == 0
        assert list(calls[-1]["master_timeline"]) == ["S1"]
        assert [s["shot_id"] for s in calls[-1]["shots"]] == ["S1"]
        other = out / "final_master_1080p_v2.mp4"  # a master the lock does not describe
        shutil.copy2(master, other)
        n = len(calls)
        assert run(str(other)) == 2 and len(calls) == n
        assert "no master lock matches" in capsys.readouterr().out
        other.unlink()
        (out / MasterAssembler.LOCK_NAME).unlink()
        assert run() == 2 and len(calls) == n
        assert "no master lock matches" in capsys.readouterr().out


def test_every_wording_that_forbids_music_turns_the_score_off():
    policy = lambda text: MasterAssembler.resolve_music_policy({"audio_policy": text})["policy"]  # noqa: E731
    for text in (
        "Do not add music.", "No non-diegetic music.", "Music is forbidden.", "Don't use any background music.",
        "Never include a score.", "Avoid adding music.", "Music not allowed; room tone only.",
        "No added or synthesized music.", "The soundtrack is strictly prohibited.",
    ):
        assert policy(text) == "none", text
    for text in ("native clip audio only", "music under the titles only", "do not cut the music early"):
        assert policy(text) == "score", text


def test_stem_verdict_needs_every_residual_including_the_delivered_stems():
    good = {k: -40.0 for k in MasterAssembler.STEM_CHECKS}
    assert MasterAssembler.stem_verdict(good) is True
    for key in MasterAssembler.STEM_CHECKS:
        assert MasterAssembler.stem_verdict({**good, key: -29.0}) is False, key
        assert MasterAssembler.stem_verdict({**good, key: None}) is False, key


def test_long_dissolve_chain_is_split_below_the_windows_command_line_limit(tmp_path: Path):
    folder = tmp_path / ("a_rather_long_project_folder_name_" * 3) / "normalized_clips"
    run = [{"path": folder / f"norm_S{i:03d}.mp4", "dur": 10.5, "ov_in": 0.0 if i == 0 else 0.5} for i in range(120)]
    lengths, outputs = [], {}

    def fake_run(cmd, **kw):
        lengths.append(len(subprocess.list2cmdline(cmd)))
        n_in = cmd.count("-i")
        assert n_in <= MasterAssembler.MAX_DISSOLVE_INPUTS
        return subprocess.CompletedProcess(cmd, 0)

    def fake_probe(path):
        return outputs[Path(path).name]

    real = MasterAssembler._render_dissolve_run.__func__

    def tracking(cls, part, out_path):
        outputs[out_path.name] = sum(p["dur"] for p in part) - sum(p["ov_in"] for p in part[1:])
        return real(cls, part, out_path)

    with patch("muse_studio.core.master_assembler.subprocess.run", side_effect=fake_run), \
            patch.object(MasterAssembler, "_probe_duration", side_effect=fake_probe), \
            patch.object(MasterAssembler, "_render_dissolve_run", classmethod(tracking)):
        MasterAssembler._render_dissolve_run(run, tmp_path / "dissolve_000.mp4")
    assert len(lengths) == 6 and max(lengths) < 32767, lengths
    assert abs(outputs["dissolve_000.mp4"] - (120 * 10.5 - 119 * 0.5)) < 1e-6


def test_grouped_dissolve_render_keeps_the_runtime(tmp_path: Path):
    clips = []
    for i in range(5):
        c = tmp_path / f"c{i}.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24:duration=1",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-shortest", str(c)],
            check=True,
        )
        clips.append({"path": c, "dur": 1.0, "ov_in": 0.0 if i == 0 else 0.25})
    with patch.object(MasterAssembler, "MAX_DISSOLVE_INPUTS", 2):
        out = MasterAssembler._render_dissolve_run(clips, tmp_path / "dissolve_000.mp4")
    assert abs(MasterAssembler._probe_duration(out) - 4.0) <= 0.2


def test_only_two_explicit_passes_open_the_delivery_gates():
    gates = MasterAssembler.delivery_gate_failures
    assert gates(True, True) == []
    for bad in (False, None):
        assert gates(bad, True) == ["loudness"]
        assert gates(True, bad) == ["stem null-sum"]
        assert gates(bad, bad) == ["loudness", "stem null-sum"]


def test_assemble_builds_no_promo_when_a_gate_did_not_pass(tmp_path: Path):
    clip = _solid_clip(tmp_path / "S1.mp4", (90, 90, 90), duration_s=3.0)
    manifest = {"shots": [{"shot_id": "S1"}]}
    for loud, export_stems in ((False, True), (True, False)):
        out = tmp_path / f"out_{int(loud)}_{int(export_stems)}" / "final_master_1080p.mp4"
        with patch.object(MasterAssembler, "loudness_verdict", return_value=loud), \
                patch.object(DeliveryPackager, "build_delivery_kit") as kit:
            rep = MasterAssembler.assemble_project(
                manifest, {"S1": clip}, out, story_bible={"film_title": FILM_TITLE},
                build_promo_kit=True, export_stems=export_stems,
            )
        assert kit.call_count == 0 and rep["promo_kit"] is None, (loud, export_stems)
        assert any(w.startswith("promo_kit_skipped:") for w in rep["qc_warnings"]), rep["qc_warnings"]


def test_a_promo_that_misses_the_loudness_gate_is_not_delivered(tmp_path: Path):
    """The master may be on target while the chosen highlights are silent: nothing silent may enter the kit."""
    clip = _solid_clip(tmp_path / "c0.mp4", (180, 80, 80), duration_s=3.4)
    master = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    master.parent.mkdir()
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=0x606060:s=1280x720:r=24:d=3.4",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-t", "3.4", str(master),
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
    )
    with pytest.raises(PromoGateError, match="promo loudness gate failed"):
        DeliveryPackager.build_delivery_kit(
            output_mp4=master, normalized_clips=[clip], shots=[{"shot_id": "S1"}], project_title=FILM_TITLE,
            master_timeline={"S1": {"start_s": 0.0, "duration_s": 3.4}},
        )
    kit_dir = master.parent / "DELIVERY_KIT"
    assert not (kit_dir / "trailer_1080p.mp4").exists() and not (kit_dir / "shorts_vertical_9x16.mp4").exists()


@pytest.mark.parametrize(
    "measured, passes",
    [
        ({"input_i": -16.0, "input_tp": -1.5}, True),
        ({"input_i": -17.5, "input_tp": -3.0}, True),
        ({"input_i": -17.6, "input_tp": -3.0}, False),
        ({"input_i": -16.0, "input_tp": -1.4}, False),
        ({"input_i": -70.0, "input_tp": -70.0}, False),
        (None, False),
    ],
)
def test_promo_loudness_gate_limits(tmp_path: Path, measured, passes):
    with patch.object(DeliveryPackager, "measure_constant_gain", return_value=measured):
        assert DeliveryPackager.check_promo_loudness(tmp_path / "x.mp4")[0] is passes


def test_assemble_keeps_the_master_and_lock_when_the_promo_is_refused(tmp_path: Path):
    clip = _solid_clip(tmp_path / "S1.mp4", (90, 90, 90), duration_s=3.0)
    out = tmp_path / "out" / "final_master_1080p.mp4"
    with patch.object(MasterAssembler, "delivery_gate_failures", return_value=[]), \
            patch.object(DeliveryPackager, "build_delivery_kit", side_effect=PromoGateError("promo loudness gate failed: x")):
        rep = MasterAssembler.assemble_project(
            {"shots": [{"shot_id": "S1"}]}, {"S1": clip}, out, story_bible={"film_title": FILM_TITLE},
            build_promo_kit=True,
        )
    assert rep["promo_kit"] is None and out.exists() and Path(rep["master_lock"]).exists()
    assert any(w.startswith("promo_kit_failed:") for w in rep["qc_warnings"]), rep["qc_warnings"]


@pytest.mark.parametrize("include", [False, True])
def test_hybrid_voice_over_is_narration_and_follows_the_srt_flag(tmp_path: Path, include):
    line = "At dawn the airport was tense."
    clip = _solid_clip(tmp_path / "S1.mp4", (90, 90, 90), duration_s=3.0)
    out = tmp_path / "out" / "final_master_1080p.mp4"
    manifest = {"shots": [{"shot_id": "S1", "audio_mode": "HYBRID_VO", "voiceover_text": line, "narration": line}]}
    with patch.object(MasterAssembler, "_generate_edge_tts", return_value=False):
        MasterAssembler.assemble_project(
            manifest, {"S1": clip}, out, story_bible={"film_title": FILM_TITLE}, include_narration_in_srt=include,
        )
    srt = out.with_suffix(".srt")
    text = " ".join(srt.read_text(encoding="utf-8").split()) if srt.exists() else ""
    assert ("airport was tense" in text) is include, text


def test_short_shot_fade_out_renders_real_fade(tmp_path: Path):
    clip = _solid_clip(tmp_path / "S1.mp4", (200, 180, 120), duration_s=0.75)
    out = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    manifest = {"shots": [{"shot_id": "S1", "transition_out": "fade", "audio_mode": "NATIVE_DIALOGUE"}]}
    rep = MasterAssembler.assemble_project(
        manifest, {"S1": clip}, out, story_bible={"film_title": FILM_TITLE, "music_policy": "none"},
        with_titles=False, export_stems=False, enable_film_grain=False,
    )
    dur = rep["duration_s"]
    mid = _luma(_frame_rgb(out, 0.18))
    tail = _luma(_frame_rgb(out, 0.69))
    assert mid > 80 and tail < 35 and mid - tail > 50, (mid, tail, dur)


def test_promo_conform_caps_to_clean_window_between_dissolves(tmp_path: Path):
    c1 = _solid_clip(tmp_path / "S1.mp4", (40, 210, 40), duration_s=2.4, tone_hz=220.0)
    c2 = _solid_clip(tmp_path / "S2.mp4", (220, 40, 40), duration_s=1.4, tone_hz=440.0)
    c3 = _solid_clip(tmp_path / "S3.mp4", (40, 40, 220), duration_s=2.4, tone_hz=660.0)
    out = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    manifest = {
        "shots": [
            {"shot_id": "S1", "transition_out": "dissolve", "audio_mode": "NATIVE_DIALOGUE"},
            {"shot_id": "S2", "is_climax_closeup": True, "transition_in": "dissolve", "transition_out": "dissolve",
             "audio_mode": "NATIVE_DIALOGUE"},
            {"shot_id": "S3", "transition_in": "dissolve", "audio_mode": "NATIVE_DIALOGUE"},
        ]
    }
    rep = MasterAssembler.assemble_project(
        manifest, {"S1": c1, "S2": c2, "S3": c3}, out,
        story_bible={"film_title": FILM_TITLE, "music_policy": "none"},
        with_titles=False, export_stems=True, build_promo_kit=False, enable_film_grain=False, dissolve_s=0.4,
    )
    tl_map = {
        t["shot_id"]: {
            "start_s": t["start_s"],
            "duration_s": t["duration_s"],
            "ov_in_s": t["ov_in_s"],
            "ov_out_s": t["ov_out_s"],
        }
        for t in rep["shot_timeline"]
    }
    # S2 is 1.4s with 0.4s ov_in and 0.4s ov_out -> 0.6s clean (< 0.8s old floor!)
    assert tl_map["S2"]["ov_in_s"] > 0.2 and tl_map["S2"]["ov_out_s"] > 0.2
    kit = DeliveryPackager.build_delivery_kit(
        output_mp4=out, normalized_clips=[c2], shots=[{"shot_id": "S2", "is_climax_closeup": True}],
        project_title=FILM_TITLE, master_timeline=tl_map,
    )
    sh_dur = MasterAssembler._probe_duration(Path(kit["shorts_mp4"]))
    assert 0.45 <= sh_dur <= 0.70, sh_dur
    # Mid-frame of vertical short must be pure red (S2), not green (S1) or blue (S3)
    rgb = _frame_rgb(Path(kit["shorts_mp4"]), sh_dur * 0.5)
    assert rgb[0] > rgb[1] + 60 and rgb[0] > rgb[2] + 60, rgb


def test_loudness_target_override_end_to_end_with_deliver(tmp_path: Path):
    c1 = _solid_clip(tmp_path / "S1.mp4", (150, 90, 70), duration_s=3.2, tone_hz=300.0, tone_vol=0.2)
    bible = {
        "film_title": FILM_TITLE,
        "world_rules": {
            "audio_policy": "no music",
            "audio_plan": {"loudness": {"integrated_lufs": -14.0, "true_peak_dbtp": -1.5}},
        },
    }
    manifest = {"shots": [{"shot_id": "S1", "audio_mode": "NATIVE_DIALOGUE"}]}
    (tmp_path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (tmp_path / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    out = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    rep = MasterAssembler.assemble_project(
        manifest, {"S1": c1}, out, story_bible=bible, with_titles=False, export_stems=True, build_promo_kit=False,
        enable_film_grain=False,
    )
    assert rep["loudness_ok"] is True, rep["ebur128"]
    assert abs(rep["ebur128"]["integrated_lufs"] + 14.0) <= 1.5, rep["ebur128"]
    assert rep["ebur128"]["true_peak_dbfs"] <= -1.5, rep["ebur128"]
    assert rep["stem_ok"] is True, {k: rep.get(k) for k in MasterAssembler.STEM_CHECKS}
    rc = cmd_deliver(argparse.Namespace(project_dir=str(tmp_path), master=None))
    assert rc == 0
    tr_lufs = MasterAssembler.measure_ebur128(out.parent / "DELIVERY_KIT" / "trailer_1080p.mp4")
    assert abs(tr_lufs["integrated_lufs"] + 14.0) <= 1.5 and tr_lufs["true_peak_dbfs"] <= -1.0, tr_lufs


def test_compiled_beat_transition_out_fade_renders_on_short_shot(tmp_path: Path):
    from muse_studio.core import story_fact_audit
    from muse_studio.core.screenplay_compiler import ScreenplayCompiler

    bible = {
        "project_title": "short_fade_compile",
        "film_title": FILM_TITLE,
        "world_rules": {"audio_policy": "no music"},
        "characters": [{
            "id": "CHAR_A", "name": "Andre", "role": "Lead", "axis_gaze": "looking screen-left",
            "anchor_image": "CHAR_A.png",
            "look_verbatim": "A 42-year-old farmer in a faded flannel shirt and jeans.",
        }],
        "locations": [{
            "id": "LOC_YARD", "name": "Farm Yard",
            "look_verbatim": "Gravel farmyard before a weathered porch at dusk.",
        }],
    }
    beats = [
        {
            "beat_id": "B01",
            "chapter_id": "CH01",
            "location": "LOC_YARD",
            "characters_present": ["CHAR_A"],
            "action_summary": "Andre stands still in the yard.",
            "opening_state": "Medium shot of Andre standing still in the yard.",
            "framing": "Medium shot",
            "narration": "30 days, pay $24,800 or public auction after 9 years.",
            "scene_card_overlay": "FINAL NOTICE — $24,800 DUE IN 30 DAYS OR PUBLIC AUCTION",
            "story_fact_waivers": {"9 years": "incidental backstory age"},
            "transition_in": "fade",
            "transition_out": "fade",
        }
    ]
    (tmp_path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (tmp_path / "beats.json").write_text(json.dumps(beats), encoding="utf-8")
    _, _, manifest = ScreenplayCompiler.compile_project_dir(tmp_path)
    shot = manifest["shots"][0]
    assert shot.get("transition_out") == "fade"
    assert shot.get("scene_card_overlay") == "FINAL NOTICE — $24,800 DUE IN 30 DAYS OR PUBLIC AUCTION"
    assert shot.get("story_fact_waivers") == {"9 years": "incidental backstory age"}
    audit_rep = story_fact_audit.audit(manifest["shots"], bible["characters"])
    assert audit_rep["missing_high"] == 0, audit_rep

    clip = _solid_clip(tmp_path / f"{shot['shot_id']}.mp4", (200, 200, 200), duration_s=0.75)
    out = tmp_path / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    rep = MasterAssembler.assemble_project(
        manifest, {shot["shot_id"]: clip}, out, story_bible=bible,
        with_titles=False, export_stems=False, build_promo_kit=False, enable_film_grain=False,
    )
    assert rep["shot_timeline"][0]["shot_id"] == shot["shot_id"]
    mid = _luma(_frame_rgb(out, 0.37))
    tail = _luma(_frame_rgb(out, 0.69))
    assert mid > 80 and tail < 35 and mid - tail > 50, (mid, tail)


