"""Regression suite for Dev Package #28:
1. Modality-scoped `quota_out_scope` ('video' vs 'all') in `Broker`, `broker_api`, and `lane_intake`:
   - Post-Enter VM 24h video quota-out parks ONLY `video` leases while keeping `stills` eligible.
   - Unpinned `stills` admissions prefer video-parked accounts first to preserve fresh video-capable accounts.
   - Successful `stills` sends do NOT clear a `video`-scoped quota-out park or strike count; `video` sends after expiry do.
   - Pre-Enter session banners (`pre_enter_session_limit`) upgrade a `video` park to `all`.
2. `kf_staging`: explicit `ots_shoulder_cid` recognition in `ots_owner` and non-lip dialogue coverage exemption in `wide_dialogue_findings`.
3. `drama.axis` & `drama.generability`: Dirty OTS `ots_foreground` axis validation and `ARRIVAL`/`DEPARTURE` `TWO_PEOPLE_ACTION` rating.
4. `AnimaticBuilder`, `scene_row_review`, `editorial.probe_media`, and `film_package_export.media`: font LRU cache, HUD OTS/OFF-LIP tags, and stat+head/tail memoized SHA/ffprobe helpers.
"""
from __future__ import annotations

import json
import sqlite3
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from film_pipeline.agentic import broker as B
from film_pipeline.agentic import broker_api
from film_pipeline.drama.axis import AxisBook, ShotAxisRecord, axis_record, check_axis
from film_pipeline.drama.choreography import GenerationChoreography, Phase
from film_pipeline.drama.generability import RULES_MODEL, rate_shot
from film_pipeline.editorial import probe_media
from film_pipeline.film_package_export import media as export_media
from muse_studio.core import kf_staging, scene_row_review
from muse_studio.core.animatic_builder import AnimaticBuilder


def _make_broker(tmp_path: Path, now: float) -> B.Broker:
    db = tmp_path / "lease_pool.sqlite3"
    brk = B.Broker(db, cooldown_s=0.0, honor_halt=False, machine_caps={}, provider_caps={})
    for aid in ("acc_vcap", "acc_fresh"):
        brk.register_account(
            aid,
            provider="muse",
            quota_mode="probed",
            quota_unit="muse_requests",
            probe_max_age_s=10**9,
            slots={"video": 6, "stills": 6},
        )
        brk.record_probe(aid, 80.0, bonus_remaining_pct=70.0, probed_at=now)
    return brk


def test_video_scoped_quota_out_allows_stills_prefers_video_parked_and_preserves_video_strikes(tmp_path: Path) -> None:
    import time
    now = time.time()
    brk = _make_broker(tmp_path, now)

    out = broker_api.quota_out(
        "acc_vcap",
        "Muse lane 727642667450 ended with quota-out",
        scope="video",
        db=brk.db_path,
    )
    assert out["ok"] is True
    assert out["scope"] == "video"
    until = float(out["parked_until"])
    assert until == pytest.approx(now + 7200.0, abs=5.0)

    # Pinned video request on acc_vcap is refused while parked:
    v_refused = brk.admit(
        B.AdmitRequest(
            lease_key="v_try_1",
            children=[B.Child("v0", 1.0, take_id="v0", shot_key="v0:v1")],
            unit="muse_requests",
            provider="muse",
            job_kind="video",
            film_id="f_test",
            holder="h_test",
            account_id="acc_vcap",
            now=now + 10.0,
        )
    )
    assert not v_refused["ok"] and "out of quota until" in v_refused["reason"]

    # Unpinned stills request prefers acc_vcap (video-parked) so acc_fresh stays available for video!
    s_admit = brk.admit(
        B.AdmitRequest(
            lease_key="s_try_1",
            children=[B.Child("s0", 1.0, take_id="s0", shot_key="s0:v1")],
            unit="muse_requests",
            provider="muse",
            job_kind="stills",
            film_id="f_test",
            holder="h_test",
            now=now + 15.0,
        )
    )
    assert s_admit["ok"] is True
    assert s_admit["lease"]["account_id"] == "acc_vcap"

    # Settling that stills send even AFTER `until` must NOT clear acc_vcap's video strikes!
    brk.finish_child(
        "s_try_1",
        lease_token=s_admit["lease"]["lease_token"],
        child_key="s0",
        outcome="PASSED",
        spent=1.0,
        now=until + 5.0,
    )
    with sqlite3.connect(brk.db_path) as conn:
        row = conn.execute(
            "SELECT quota_out_until, quota_out_strikes, quota_out_scope FROM accounts WHERE account_id = 'acc_vcap'"
        ).fetchone()
    assert row == (until, 1.0, "video")

    # Once `until` has passed, a successful VIDEO re-probe clears the park and strikes:
    brk.record_probe("acc_vcap", 80.0, bonus_remaining_pct=68.0, probed_at=until + 10.0)
    v_reprobe = brk.admit(
        B.AdmitRequest(
            lease_key="v_reprobe",
            children=[B.Child("vr0", 1.0, take_id="vr0", shot_key="vr0:v1")],
            unit="muse_requests",
            provider="muse",
            job_kind="video",
            film_id="f_test",
            holder="h_test",
            account_id="acc_vcap",
            now=until + 10.0,
        )
    )
    assert v_reprobe["ok"] is True
    brk.finish_child(
        "v_reprobe",
        lease_token=v_reprobe["lease"]["lease_token"],
        child_key="vr0",
        outcome="PASSED",
        spent=1.0,
        now=until + 20.0,
    )
    with sqlite3.connect(brk.db_path) as conn:
        cleared = conn.execute(
            "SELECT quota_out_until, quota_out_strikes, quota_out_scope FROM accounts WHERE account_id = 'acc_vcap'"
        ).fetchone()
    assert cleared == (None, None, None)


def test_pre_enter_session_limit_upgrades_video_park_to_all_modalities(tmp_path: Path) -> None:
    now = 1_796_560_000.0
    brk = _make_broker(tmp_path, now)
    brk.mark_quota_out("acc_vcap", reason="24h video limit", scope="video", now=now)

    # A pre-Enter Claude 5h session banner hits during stills -> upgrades park to 'all':
    up = brk.mark_quota_out(
        "acc_vcap",
        reason="Muse lane b2 ended with quota-out (pre_enter_session_limit)",
        scope="all",
        now=now + 60.0,
    )
    assert up["scope"] == "all"
    s_refused = brk.admit(
        B.AdmitRequest(
            lease_key="s_blocked",
            children=[B.Child("sb0", 1.0, take_id="sb0", shot_key="sb0:v1")],
            unit="muse_requests",
            provider="muse",
            job_kind="stills",
            film_id="f_test",
            holder="h_test",
            account_id="acc_vcap",
            now=now + 65.0,
        )
    )
    assert not s_refused["ok"] and "out of quota until" in s_refused["reason"]


def test_kf_staging_honors_explicit_ots_shoulder_and_non_lip_wide_dialogue() -> None:
    bible = {"characters": [{"id": "CHAR_MARCUS", "name": "Marcus"}, {"id": "CHAR_ELENA", "name": "Elena"}]}
    ots_shot = {
        "shot_id": "S010",
        "framing": "Medium Close-Up",
        "ots_shoulder_cid": "CHAR_MARCUS",
        "action_summary": "Elena listens quietly.",
    }
    assert kf_staging.ots_owner(ots_shot, bible) == "CHAR_MARCUS"

    long_line = " ".join(["word"] * 16)
    wide_on_lip = {"shot_id": "S011", "framing": "Wide Establishing Shot", "dialogue": long_line}
    wide_off_lip = {
        "shot_id": "S012",
        "framing": "Wide High-Angle Master",
        "dialogue": long_line,
        "dialogue_lip_mode": "elevated_spatial_geography",
        "lip_visibility": "distant_wide",
    }
    findings = kf_staging.wide_dialogue_findings([wide_on_lip, wide_off_lip])
    assert [f["shot_id"] for f in findings] == ["S011"]


def test_drama_axis_ots_foreground_and_generability_arrival_two_people() -> None:
    book = AxisBook.for_pair("SC01", "MARCUS", "ELENA", a_side="LEFT")
    good_ots = axis_record(book, "SC01_s02", ["ELENA"], ots_foreground="MARCUS")
    assert check_axis(book, [good_ots]) == []

    bad_ots = ShotAxisRecord(
        shot_id="SC01_s03",
        visible={"MARCUS": "LEFT"},
        eyelines={"MARCUS": "screen-right", "ELENA": "camera"},
        ots_foreground="ELENA",
    )
    errs = check_axis(book, [bad_ots])
    assert any("ots_foreground ELENA cannot look into the lens" in e for e in errs)

    same_side_ots = ShotAxisRecord(
        shot_id="SC01_s04",
        visible={"ELENA": "LEFT"},
        eyelines={"ELENA": "screen-right"},
        ots_foreground="MARCUS",
    )
    errs2 = check_axis(book, [same_side_ots])
    assert any("collides on LEFT" in e for e in errs2)

    choreo = GenerationChoreography(
        generation_id="SC01_g1",
        phases=[
            Phase(kind="ARRIVAL", start_s=0.0, end_s=2.0, motion="walk_across_room", description="Marcus steps into the doorway"),
            Phase(kind="ACTION", start_s=2.0, end_s=6.0, description="Elena looks toward him and speaks"),
        ],
    )
    decl = SimpleNamespace(
        generation_id="SC01_g1",
        version=1,
        visible=["MARCUS", "ELENA"],
        tracked=None,
        choreography=choreo,
        generability_waiver="",
    )
    rating = rate_shot(decl, *RULES_MODEL)
    assert rating.level == "AMBER"
    assert any(f.rule == "TWO_PEOPLE_ACTION" and f.phase == "0-2 s" for f in rating.findings)


def test_animatic_hud_and_media_probe_sha_caches(tmp_path: Path) -> None:
    shot = {
        "shot_id": "SHOT_005",
        "chapter_id": "CH01",
        "framing": "Dirty OTS MCU",
        "speaker": "ELENA",
        "ots_shoulder_cid": "CHAR_MARCUS",
        "dialogue_lip_mode": "ots_listener_reaction",
    }
    hud_img, real = AnimaticBuilder._render_frame_with_hud(shot, tmp_path, 4.0, {})
    hud_img_2, real_2 = AnimaticBuilder._render_frame_with_hud(shot, tmp_path, 4.0, {})
    assert not real and not real_2
    assert hud_img.size == hud_img_2.size == (1280, 720)
    assert AnimaticBuilder._load_font.cache_info().hits >= 4

    clip = tmp_path / "dummy.mp4"
    clip.write_bytes(b"0123456789abcdef" * 1024)

    # SHA memoization in scene_row_review & film_package_export.media:
    d1 = scene_row_review._sha(clip)
    d2 = scene_row_review._sha(clip)
    assert d1 == d2 == export_media.sha256_file(clip) == export_media.sha256_file(clip)

    fake_ffprobe_json = json.dumps(
        {
            "format": {"duration": "4.000"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, "avg_frame_rate": "24/1", "r_frame_rate": "24/1", "nb_frames": "96", "duration": "4.000"},
                {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "duration": "4.000"},
            ],
        }
    )
    calls = {"editorial": 0, "export": 0}

    def _fake_ed_run(*args, **kwargs):
        calls["editorial"] += 1
        return SimpleNamespace(returncode=0, stdout=fake_ffprobe_json, stderr="")

    def _fake_ex_run(*args, **kwargs):
        calls["export"] += 1
        return SimpleNamespace(returncode=0, stdout=fake_ffprobe_json, stderr="")

    with patch("film_pipeline.editorial.subprocess.run", side_effect=_fake_ed_run):
        m1 = probe_media(clip)
        m2 = probe_media(clip)
    assert m1 == m2 and m1.fps == 24.0 and calls["editorial"] == 1

    with patch("film_pipeline.film_package_export.media.shutil.which", return_value="ffprobe"), patch(
        "film_pipeline.film_package_export.media.subprocess.run", side_effect=_fake_ex_run
    ):
        p1 = export_media.probe(clip)
        p2 = export_media.probe(clip)
    assert p1 == p2 and p1["video"]["fps"] == Fraction(24, 1) and calls["export"] == 1
