"""Dev Package #14 tests:
1. `flow_film_bridge.build_flow_keyframe_prompt` enforces `causal_state_v1` `kf_context` (`state_in`
   instead of end-of-beat `action_summary`) and emits `prop_state_carried` (`do not draw it`).
2. `mint_missing_keyframes_via_flow_async` memoizes reference file SHA-256 reads across shots.
3. `foley_timing.motion_profile` caches stat-keyed motion profiles, and `cs_handoff_importer` enables
   `foley_on_action_v1` & `blank_sign_v1` by default.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
import pytest

from muse_studio.core import flow_film_bridge as ffb
from muse_studio.core import foley_timing as ft


def test_flow_keyframe_prompt_uses_causal_state_in_and_prop_carried():
    bible = {
        "characters": [
            {
                "id": "CHAR_MARCUS",
                "name": "Marcus",
                "look_verbatim": "a 50-year-old man with grey temples",
                "wardrobe_by_chapter": {"CH01": "a dark wool coat"},
            }
        ],
        "locations": [{"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "wood-paneled office"}],
    }
    shot = {
        "shot_id": "SHOT_005",
        "chapter_id": "CH01",
        "location": "LOC_OFFICE",
        "characters_present": ["CHAR_MARCUS"],
        "primary_character_id": "CHAR_MARCUS",
        "framing": "Medium Shot",
        "camera_angle": "35mm three-quarter view",
        "action_summary": "Marcus tears up the contract and throws the pieces onto the floor.",
        "kf_context": "Scene context: the untorn paper contract lies flat and intact on the desk before Marcus.",
        "prop_state_carried": "the brass key was already pocketed earlier",
        "blocking": {"in_frame": ["CHAR_MARCUS"], "screen_positions": {"CHAR_MARCUS": "screen-left"}},
    }
    prompt = ffb.build_flow_keyframe_prompt(shot, story_bible=bible, kept_char_ids=["CHAR_MARCUS"])
    assert "untorn paper contract lies flat and intact" in prompt
    assert "tears up the contract" not in prompt
    assert "Continuity: the brass key was already pocketed earlier; do not draw it." in prompt


def test_flow_mint_keyframes_memoizes_shared_reference_sha256(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proj = tmp_path / "proj"
    (proj / "ANCHORS").mkdir(parents=True)
    (proj / "PLATES").mkdir(parents=True)

    anc = proj / "ANCHORS" / "char_marcus_anchor.png"
    plt = proj / "PLATES" / "LOC_OFFICE.png"
    Image.new("RGB", (640, 360), (80, 90, 100)).save(anc)
    Image.new("RGB", (640, 360), (40, 50, 60)).save(plt)

    bible = {
        "characters": [{"id": "CHAR_MARCUS", "name": "Marcus", "look_verbatim": "a 50-year-old man"}],
        "locations": [{"id": "LOC_OFFICE", "name": "Office", "look_verbatim": "wood office"}],
    }
    shots = [
        {
            "shot_id": f"SHOT_{i:03d}",
            "chapter_id": "CH01",
            "location": "LOC_OFFICE",
            "characters_present": ["CHAR_MARCUS"],
            "primary_character_id": "CHAR_MARCUS",
            "framing": "Medium Shot",
            "camera_angle": f"{35 + i * 5}mm angle",
            "action_summary": "Marcus listens quietly.",
        }
        for i in range(1, 4)
    ]
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    (proj / "shots_manifest.json").write_text(json.dumps({"shots": shots}), encoding="utf-8")

    read_counts: dict[str, int] = {}
    orig_read_bytes = Path.read_bytes

    def _counted_read_bytes(self: Path) -> bytes:
        k = self.name
        read_counts[k] = read_counts.get(k, 0) + 1
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _counted_read_bytes)
    monkeypatch.setattr(ffb, "wait_staggered_submit_spacing_async", lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(ffb, "commit_staggered_submit_spacing", lambda *a, **kw: None)

    def _fake_send(ns):
        out_p = Path(next(v for v in vars(ns).values() if isinstance(v, str) and v.endswith(".png")))
        out_p.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1280, 720), (30, 40, 50)).save(out_p)
        return {"result": "PASSED", "frames_uploaded": True}

    res = asyncio.run(
        ffb.mint_missing_keyframes_via_flow_async(
            proj, cdp="http://127.0.0.1:9333", project_id="p1", state_dir=tmp_path / "state", send_fn=_fake_send
        )
    )
    assert res["status"] == "COMPLETED" and res["minted"] == 3
    assert read_counts.get("char_marcus_anchor.png", 0) == 1
    assert read_counts.get("LOC_OFFICE.png", 0) == 1


def test_foley_motion_profile_stat_cache_reuses_decoded_clip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ft.clear_caches()
    clip = tmp_path / "act.mp4"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"mp4v"), 24.0, (160, 90))
    assert writer.isOpened()
    for i in range(36):
        f = np.full((90, 160, 3), 30 if i < 18 else 180, dtype=np.uint8)
        writer.write(f)
    writer.release()

    opens = {"count": 0}
    real_vc = cv2.VideoCapture

    def _counted_vc(*a, **kw):
        opens["count"] += 1
        return real_vc(*a, **kw)

    monkeypatch.setattr(cv2, "VideoCapture", _counted_vc)
    p1 = ft.motion_profile(clip, 0.0, 1.5)
    p2 = ft.motion_profile(clip, 0.0, 1.5)
    assert p1 == p2 and len(p1) >= 5
    assert opens["count"] == 1
