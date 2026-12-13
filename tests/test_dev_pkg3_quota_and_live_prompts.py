"""Regression suite for Dev Package #3:
1. Rolling-24h window & pre-Enter 5h session-banner quota backoff caps in `Broker.mark_quota_out`.
2. Default non-blocking `max_park_s=300` in `lane_autopilot` (prevents 24h round-trapping stalls).
3. Solo-character scene-transition geography establishment (`establishing_wide_master` on multi-beat Scene 2+ Beat 0).
4. End-to-end prompt wiring of `lighting_directive`, `look_room_grammar='short_sided_tension'`, `lock_static_camera`,
   and `enter_side`/`exit_side` screen-direction travel across `ScreenplayCompiler`, `KeyframeComposer`, and `flow_film_bridge`.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from film_pipeline.agentic.broker import AdmitRequest, Broker, Child, QUOTA_SESSION_BACKOFF_MAX_S
from film_pipeline.agentic import lane_autopilot as LA
from muse_studio.core.cinematic_camera_v2 import plan_cinematic_coverage
from muse_studio.core.flow_film_bridge import build_flow_cinema_prompt, build_flow_keyframe_prompt
from muse_studio.core.keyframe_composer import KeyframeComposer
from muse_studio.core.live_action_grammar import apply_live_action_cinematography_pass
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


NO_CAPS = {"machine_caps": {}, "provider_caps": {}}


def _admit_and_pass_video(broker: Broker, key: str, aid: str, ts: float) -> None:
    req = AdmitRequest(
        lease_key=key,
        children=[Child(f"{key}#0", 1.0, take_id=f"{key}#0", shot_key=f"{key}#0:v1")],
        unit="muse_requests",
        provider="muse",
        job_kind="video",
        film_id="f_test",
        holder="h_test",
        account_id=aid,
        now=ts,
    )
    out = broker.admit(req)
    assert out["ok"], out
    broker.finish_child(
        key,
        lease_token=out["lease"]["lease_token"],
        child_key=f"{key}#0",
        outcome="PASSED",
        spent=1.0,
        now=ts + 5.0,
    )


def test_broker_rolling_24h_window_caps_park_to_oldest_expiry(tmp_path: Path) -> None:
    t0 = 1_700_000_000.0
    broker = Broker(tmp_path / "pool.sqlite3", cooldown_s=0.0, **NO_CAPS)
    broker.register_account("m1", provider="muse", quota_mode="probed", probe_max_age_s=10**9)
    broker.record_probe("m1", 80.0, probed_at=t0)

    # Settle 10 video clips starting at t0 + 7200 (so at t_now = t0 + 86400, oldest expires in 7200 + 60 = 7260s = ~2.02h)
    for i in range(10):
        _admit_and_pass_video(broker, f"vid_{i}", "m1", t0 + 7200.0 + i * 60.0)

    t_now = t0 + 80000.0  # oldest settled clip at t0+7200 expires at t0+93660 -> 13660s (~3.79h) from t_now
    # Strike 1: raw backoff 7200s < 13660s -> stays 7200s
    r1 = broker.mark_quota_out("m1", reason="Muse 429 limit", now=t_now)
    assert r1["strikes"] == 1
    assert r1["backoff_s"] == pytest.approx(7200.0)

    # Strike 2 at t_now + 7201 (oldest now expires in 13660 - 7201 = 6459s < raw 14400s!)
    t_s2 = t_now + 7201.0
    r2 = broker.mark_quota_out("m1", reason="Muse 429 limit", now=t_s2)
    assert r2["strikes"] == 2
    assert r2["backoff_s"] == pytest.approx(6459.0, abs=1.0)
    assert r2["backoff_s"] < 14400.0


def test_broker_pre_enter_session_limit_caps_at_3h(tmp_path: Path) -> None:
    now = 1_700_000_000.0
    broker = Broker(tmp_path / "pool_sess.sqlite3", cooldown_s=0.0, **NO_CAPS)
    broker.register_account("m_sess", provider="muse", quota_mode="probed", probe_max_age_s=10**9)
    broker.record_probe("m_sess", 80.0, probed_at=now)

    s1 = broker.mark_quota_out("m_sess", reason="Muse lane b1 ended with quota-out (pre_enter_session_limit)", now=now)
    assert s1["strikes"] == 1 and s1["backoff_s"] == 7200.0

    t2 = s1["quota_out_until"] + 1.0
    s2 = broker.mark_quota_out("m_sess", reason="Muse lane b2 ended with quota-out (pre_enter_session_limit)", now=t2)
    assert s2["strikes"] == 2 and s2["backoff_s"] == QUOTA_SESSION_BACKOFF_MAX_S  # 3h, not 4h

    t3 = s2["quota_out_until"] + 1.0
    s3 = broker.mark_quota_out("m_sess", reason="Muse lane b3 ended with quota-out (pre_enter_session_limit)", now=t3)
    assert s3["strikes"] == 3 and s3["backoff_s"] == QUOTA_SESSION_BACKOFF_MAX_S  # 3h, never 8h/16h


def test_autopilot_default_max_park_s_prevents_round_stall(tmp_path: Path) -> None:
    muse_dir = tmp_path / "muse_proj"
    film_dir = tmp_path / "film_proj"
    muse_dir.mkdir()
    film_dir.mkdir()
    (muse_dir / "story_bible.json").write_text('{"world_rules": {}}', encoding="utf-8")

    cfg, err = LA._parse_spec({"stills": ["KF_1"], "video": ["S_1"], "max_sends": 10})
    assert not err
    base_default = {"film_root": str(film_dir), "muse_film": str(muse_dir), "python": "python"}
    st = {"run_id": "r_test"}
    ap1 = LA.Ctx(
        cfg,
        base_default,
        film_dir / "_ap",
        st,
        run_round=lambda *a, **k: ({}, 0),
        muse_cmd=lambda *a: (0, ""),
        lane_cmd=lambda *a: (0, ""),
        sleep=lambda s: None,
        clock=lambda: 0.0,
        free_bytes=lambda p: 50 * 1024**3,
        custody_check=None,
        probe_age=None,
        reprobe=None,
        job_children=None,
    )
    assert ap1.base["max_park_s"] == 300

    ap2 = LA.Ctx(
        cfg,
        {**base_default, "max_park_s": 900},
        film_dir / "_ap2",
        st,
        run_round=lambda *a, **k: ({}, 0),
        muse_cmd=lambda *a: (0, ""),
        lane_cmd=lambda *a: (0, ""),
        sleep=lambda s: None,
        clock=lambda: 0.0,
        free_bytes=lambda p: 50 * 1024**3,
        custody_check=None,
        probe_age=None,
        reprobe=None,
        job_children=None,
    )
    assert ap2.base["max_park_s"] == 900


def test_solo_scene_transition_establishes_geography_on_beat_zero() -> None:
    bible: Dict[str, Any] = {
        "world_rules": {"cinematic_camera_v2": True, "editorial_continuity_v5": True},
        "characters": [{"id": "CHAR_MARCUS", "name": "Marcus", "look_verbatim": "a 52-year-old machinist"}],
        "locations": [
            {"id": "LOC_HALL", "name": "Corridor"},
            {"id": "LOC_SHOP", "name": "Machine Shop"},
        ],
    }
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_HALL",
            "characters_present": ["CHAR_MARCUS"],
            "action_summary": "Marcus checks the corridor lock.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
            "duration_s": 6,
        },
        {
            "beat_id": "B02",
            "scene_id": "S02",
            "chapter_id": "CH02",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS"],
            "speaker_id": "CHAR_MARCUS",
            "action_summary": "Marcus sets the brass gauge onto the bench.",
            "dialogue": "Let us measure the tolerance right here.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
        },
        {
            "beat_id": "B03",
            "scene_id": "S02",
            "chapter_id": "CH02",
            "location": "LOC_SHOP",
            "characters_present": ["CHAR_MARCUS"],
            "speaker_id": "CHAR_MARCUS",
            "action_summary": "Marcus reads the dial indicator.",
            "dialogue": "Zero drift across the spindle.",
            "audio_mode": "NATIVE_DIALOGUE",
            "duration_s": 6,
        },
    ]
    plan_cinematic_coverage(beats, bible=bible)
    b02 = beats[1]
    assert b02["shot_craft"] == "establishing_wide_master"
    assert b02["continuity_role"] == "scene_establish"
    assert b02["framing"] == "Wide Shot"
    assert b02.get("opening_state")


def test_live_action_lighting_short_sided_and_lock_static_wired_to_all_three_prompt_builders(tmp_path: Path) -> None:
    proj = tmp_path / "live_proj"
    proj.mkdir()
    dirs = KeyframeComposer.ensure_asset_dirs(proj)
    # Minimal valid anchor & plate placeholders so KeyframeComposer builds prompts cleanly
    from PIL import Image

    Image.new("RGB", (640, 360), (40, 45, 52)).save(dirs["anchors"] / "marcus.png")
    Image.new("RGB", (640, 360), (30, 35, 42)).save(dirs["setups"] / "LOC_OFFICE.png")

    bible: Dict[str, Any] = {
        "title": "Test Live Action Prompt Wiring",
        "world_rules": {
            "cinematic_camera_v2": True,
            "editorial_continuity_v5": True,
            "live_action_grammar_v1": True,
            "visual_style": "cinematic photorealistic 35mm film",
        },
        "characters": [
            {
                "id": "CHAR_MARCUS",
                "name": "Marcus",
                "anchor_image": "marcus.png",
                "look_verbatim": "a 48-year-old man with short salt-and-pepper hair and a charcoal wool coat",
                "wardrobe_by_chapter": {"CH01": "a charcoal wool coat over a dark slate shirt"},
            },
            {
                "id": "CHAR_ELENA",
                "name": "Elena",
                "anchor_image": "marcus.png",
                "look_verbatim": "a 42-year-old woman with dark hair pulled back and a navy blazer",
                "wardrobe_by_chapter": {"CH01": "a tailored navy blazer"},
            },
        ],
        "locations": [
            {
                "id": "LOC_OFFICE",
                "name": "Executive Office",
                "plate_image": "LOC_OFFICE.png",
                "look_verbatim": "paneled executive office with tall rain-streaked glass windows and mahogany desk",
                "ambient_sound": "low HVAC hum and distant rain",
            }
        ],
    }
    beats = [
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
            "action_summary": "Cornered behind the desk, Marcus clenches his jaw and silently absorbs the blackmail.",
            "dialogue": "",
            "audio_mode": "SILENT_ACTION",
            "dramatic_intensity": 4.2,
            "duration_s": 6,
            "target_trim_duration_s": 3.5,
            "blocking": {"in_frame": ["CHAR_MARCUS"], "enter_side": {"CHAR_MARCUS": "left"}},
        }
    ]
    apply_live_action_cinematography_pass(beats, bible, char_names={"CHAR_MARCUS": "Marcus", "CHAR_ELENA": "Elena"})
    assert beats[0]["look_room_grammar"] == "short_sided_tension"
    assert beats[0]["lock_static_camera"] is True
    assert "chiaroscuro" in beats[0]["lighting_directive"].lower() or "contrast" in beats[0]["lighting_directive"].lower()

    manifest = ScreenplayCompiler.compile_shots(bible, beats, strict_bible=False)
    shot = manifest["shots"][0]
    assert shot["lighting_directive"] == beats[0]["lighting_directive"]
    assert shot["look_room_grammar"] == "short_sided_tension"
    assert shot["lock_static_camera"] is True
    assert shot["camera_motion"] == "static"
    assert "short-sided framing" in shot["compiled_prompt"].lower()
    assert beats[0]["lighting_directive"][:24].lower() in shot["compiled_prompt"].lower()
    assert "lr_short" in shot["keyframe_key"]

    # 2) KeyframeComposer prompt check (including L68d readable exposure on low-key chiaroscuro)
    kf_items = KeyframeComposer.plan_missing_scene_keyframes(bible, manifest, proj)
    assert len(kf_items) == 1
    kf_prompt = kf_items[0].prompt.lower()
    assert "short-sided tension composition" in kf_prompt
    assert beats[0]["lighting_directive"][:24].lower() in kf_prompt
    assert "readable exposure on faces" in kf_prompt

    # 3) Flow video & keyframe prompt builders (+ screen-direction enter_side travel)
    flow_vid = build_flow_cinema_prompt(shot, beat=beats[0], story_bible=bible, duration_s=6).lower()
    assert "short-sided framing" in flow_vid
    assert "lighting:" in flow_vid
    # Marcus is visible at T0. A new entrance here would duplicate him (pkg50).
    assert "steps forward from near screen-left" in flow_vid
    assert "enters frame from screen-left" not in flow_vid

    flow_kf = build_flow_keyframe_prompt(shot, story_bible=bible, has_plate=True, kept_char_ids=["CHAR_MARCUS"]).lower()
    assert "short-sided tension composition" in flow_kf
    assert "lighting:" in flow_kf
