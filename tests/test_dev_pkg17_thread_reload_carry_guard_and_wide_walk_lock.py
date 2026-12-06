"""Dev Package #17 tests (film-lessons fixes from live E8 `SHOT_001_CH01` & `acc_e8bc725b` `65d9211c7a24` evidence):
1. `HeadlessMuseClient._wait_for_thread_loaded`: performs one mid-wait `page.reload(...)` when stuck on an empty/loading
   SPA shell (`body_chars <= 80`) past `min(35s, cap_s * 0.40)` (`cap_s >= 20s`), recovering before `ThreadNotLoadedException`.
2. `ScreenplayCompiler.compile_shots`: under `editorial_continuity_v5` / `live_action_grammar_v1`, hugging/clutching/carrying
   actions emit `CARRY_PROP_GUARD` instead of `"Hands stay naturally out of frame or relaxed at sides."` (which caused
   mid-shot arm drops and vanishing shoulder garments/props).
3. `cinematic_camera_v2.plan_cinematic_coverage`: `establishing_wide_master` locks `native_3d=False` (`motion_kind='static'`)
   when a subject is walking/stumbling across frame so forward 3D camera drift never magnifies distant 24mm faces (`IDENTITY_DRIFT`),
   while stationary wide masters preserve `native_3d=True`.
"""
from __future__ import annotations

import asyncio

from muse_studio.core import headless_muse_client as H
from muse_studio.core.cinematic_camera_v2 import plan_cinematic_coverage
from muse_studio.core.screenplay_compiler import ScreenplayCompiler


def test_wait_for_thread_loaded_reloads_once_on_stuck_spa_shell(monkeypatch):
    monkeypatch.setenv(H.THREAD_LOAD_MAX_S_ENV, "25")
    monkeypatch.setattr(H, "THREAD_LOAD_POLL_S", 0.0)

    fake_clock = [0.0]

    def _fake_monotonic() -> float:
        fake_clock[0] += 6.0
        return fake_clock[0]

    monkeypatch.setattr(H.time, "monotonic", _fake_monotonic)

    class _Locator:
        def __init__(self, page: "_Page"):
            self._page = page

        async def inner_text(self, timeout: int = 3000) -> str:
            return self._page.body_text

    class _Page:
        def __init__(self):
            self.body_text = "Loading..."  # 10 chars <= 80 (stuck SPA shell)
            self.reloads = 0

        def locator(self, _sel: str) -> _Locator:
            return _Locator(self)

        async def reload(self, **_kw) -> None:
            self.reloads += 1
            # Hydrates thread history immediately after reload
            self.body_text = "AFP MUSE BATCH REQUEST 0a1b2c3d4e5f\n" + ("Ready thread history content. " * 20)

    class _Client:
        async def _check_page_errors(self, _page, _account_id):
            return None

    pg = _Page()
    receipt: dict = {}
    asyncio.run(H.HeadlessMuseClient._wait_for_thread_loaded(_Client(), pg, "acc_test", receipt))
    assert pg.reloads == 1
    assert receipt.get("thread_reload_attempted") is True
    assert "thread_wait_timeout" not in receipt


def test_carry_clutch_guard_replaces_relaxed_arms_contradiction():
    bible_v5 = {
        "film_title": "At Twenty Below",
        "world_rules": {"editorial_continuity_v5": True, "blocking_v1": True},
        "characters": [
            {
                "id": "CHAR_CHLOE",
                "name": "Chloe",
                "look_verbatim": "15-year-old girl in hi-vis orange winter parka and plaid wool blanket over shoulders.",
            }
        ],
        "locations": [{"id": "LOC_LOT", "name": "Gravel Lot", "look_verbatim": "Snowy gravel diner lot at night."}],
        "props_ledger": [],
    }
    beats = [
        {
            "beat_id": "B001",
            "chapter_id": "CH01",
            "scene_id": "S01",
            "location": "LOC_LOT",
            "characters_present": ["CHAR_CHLOE"],
            "framing": "Wide Shot",
            "duration_s": 9.0,
            "action_summary": "Chloe stumbles across the gravel lot hugging a blue insulated lunchbox.",
        }
    ]
    manifest = ScreenplayCompiler.compile_shots(bible_v5, beats, strict_bible=False)
    prompt = manifest["shots"][0]["compiled_prompt"]
    assert ScreenplayCompiler.CARRY_PROP_GUARD in prompt
    assert "Hands stay naturally out of frame or relaxed at sides." not in prompt


def test_establishing_wide_master_locks_tripod_on_walking_subject_only():
    bible = {
        "world_rules": {"cinematic_camera_v2": True, "live_action_grammar_v1": True},
        "characters": [
            {"id": "CHAR_A", "name": "Chloe", "look_verbatim": "Teenage girl in orange parka."},
            {"id": "CHAR_B", "name": "Craig", "look_verbatim": "Line cook in canvas apron."},
        ],
        "locations": [
            {"id": "LOC_LOT", "name": "Parking Lot"},
            {"id": "LOC_DINER", "name": "Diner"},
        ],
    }
    beats = [
        # S01: solo subject stumbling across lot under VO -> establishing_wide_master + locked tripod (`native_3d=False`)
        {
            "beat_id": "B01",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_LOT",
            "characters_present": ["CHAR_A"],
            "audio_mode": "HYBRID_VO",
            "voiceover_text": "At ten-fifteen on Highway Twenty-Eight, the wind hit twenty below.",
            "action_summary": "Chloe stumbles across the snow-drifted gravel lot hugging a cooler.",
            "framing": "Wide Shot",
        },
        {
            "beat_id": "B02",
            "scene_id": "S01",
            "chapter_id": "CH01",
            "location": "LOC_LOT",
            "characters_present": ["CHAR_A"],
            "action_summary": "Chloe pauses beside the vestibule door.",
            "framing": "Medium Shot",
        },
        # S02 (`sc_num == 2`, even): stationary pair standing silently in workshop -> keeps 3D master drift (`native_3d=True`)
        {
            "beat_id": "B02B",
            "scene_id": "S01B",
            "chapter_id": "CH01",
            "location": "LOC_DINER",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "action_summary": "Craig stands behind the counter facing Chloe.",
            "framing": "Wide Shot",
        },
        {
            "beat_id": "B03",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "location": "LOC_LOT",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "action_summary": "Craig and Chloe stand motionless facing each other across the bay.",
            "framing": "Wide Shot",
        },
        {
            "beat_id": "B04",
            "scene_id": "S02",
            "chapter_id": "CH01",
            "location": "LOC_DINER",
            "characters_present": ["CHAR_A", "CHAR_B"],
            "speaker_id": "CHAR_A",
            "speaker": "Chloe",
            "dialogue": "Thank you.",
            "action_summary": "Chloe nods quietly.",
            "framing": "Medium Shot",
        },
    ]
    plan_cinematic_coverage(beats, bible=bible)
    assert beats[0]["shot_craft"] == "establishing_wide_master"
    assert beats[0]["intentional_camera_motion"]["native_3d"] is False
    assert beats[0]["intentional_camera_motion"]["kind"] == "static"

    assert beats[3]["shot_craft"] == "establishing_wide_master"
    assert beats[3]["intentional_camera_motion"]["native_3d"] is True
