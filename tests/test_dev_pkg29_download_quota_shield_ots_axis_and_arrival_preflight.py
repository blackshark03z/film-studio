"""Regression suite for Dev Package #29:
1. `HeadlessMuseClient`:
   - Post-Enter streaming (`anchor_found=True`) does NOT abort on `post_anchor` assistant prose ("limit reached")
     unless `allow_post_anchor_quota=True` (when assistant turn finished idle without attaching `result.zip`).
   - Read-only recovery can collect an existing ZIP despite old quota text. Live quota checks and
     challenge detection remain active.
2. `preprod_axis.beat_axis_findings`:
   - Dirty OTS listener-reaction beats (`ots_shoulder_cid == speaker`, `primary_character_id == listener`) check `gaze`
     against the facing midground listener (`primary_character_id`), not the foreground-shoulder speaker, and validate
     `ots_shoulder_side` against the foreground character's standing side.
3. `drama.preflight.preflight_scene`:
   - Emits `WARN` `UNMOTIVATED_ARRIVAL` when `SceneOccupancy` has an `ENTER` event at `generation_index` for an
     in-frame character without an `ARRIVAL` choreography phase, locomotion verb, or `start_state.entry_motion`.
"""
from __future__ import annotations

import asyncio
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from film_pipeline.drama import (
    AxisBook,
    CharacterBrief,
    CharacterLook,
    ContinuityState,
    CoveragePlanner,
    GenerationChoreography,
    OccupancyEvent,
    Phase,
    SceneOccupancy,
    StoryboardGate,
    compile_scene_prompt,
    parse_fountain,
    preflight_scene,
    render_schematic_frame,
)
from muse_studio.core import headless_muse_client as H
from muse_studio.core import preprod_axis as AX


class _StreamingSurfacePage:
    def __init__(self, *, chrome: str = "", post_anchor: str = "", challenge: Any = None) -> None:
        self.chrome = chrome
        self.post_anchor = post_anchor
        self.challenge = challenge

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if "CHALLENGE" in script or "turnstile" in script.lower() or "recaptcha" in script.lower():
            return self.challenge
        if arg is not None:
            return {
                "has_composer": True,
                "anchor_found": True,
                "chrome": self.chrome,
                "body": f"old turn\n647b65d9fcfb_handoff.zip\n{self.post_anchor}",
                "post_anchor": self.post_anchor,
            }
        return None


def test_post_enter_streaming_prose_does_not_abort_before_result_zip_unless_idle_without_card() -> None:
    # Exact reproduction of job 647b65d9fcfb: Claude writes "daily video limit reached" in post_anchor while zipping result.zip!
    page = _StreamingSurfacePage(
        chrome="",
        post_anchor="The video could not be generated — daily video limit reached. Packaging 647b65d9fcfb_result.zip now...",
    )
    scope = {
        "submitted": True,
        "anchor": "647b65d9fcfb",
        "handoff_name": "647b65d9fcfb_handoff.zip",
        "defer_post_anchor_quota": True,
    }
    tok = H._SEND_QUOTA_SCOPE.set(scope)
    try:
        # Streaming (defer_post_anchor_quota=True): does NOT raise QuotaExceededException!
        asyncio.run(H.HeadlessMuseClient._check_page_errors(page, "acc_c051e10e"))

        # Idle without result.zip (defer_post_anchor_quota=False): raises QuotaExceededException!
        scope["defer_post_anchor_quota"] = False
        with pytest.raises(H.QuotaExceededException):
            asyncio.run(H.HeadlessMuseClient._check_page_errors(page, "acc_c051e10e"))
    finally:
        H._SEND_QUOTA_SCOPE.reset(tok)


def test_download_from_card_ignores_chat_quota_text_but_still_blocks_on_challenge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = H.HeadlessMuseClient.__new__(H.HeadlessMuseClient)
    out_zip = tmp_path / "647b65d9fcfb_result.zip"

    class _Card:
        async def scroll_into_view_if_needed(self) -> None:
            return None

    class _QuotaChatPage:
        challenge = False

        async def evaluate(self, script: str, arg: Any = None) -> Any:
            if script == H.CHALLENGE_PROBE_JS:
                return {"widget": self.challenge, "text": ""}
            return None

        def locator(self, _sel: str) -> Any:
            class _Loc:
                async def inner_text(self, timeout: int = 2000) -> str:
                    # Without _READONLY_IGNORE_QUOTA, this body text would raise QuotaExceededException!
                    return "Daily video limit for the last 24 hours reached; limit reached."

            return _Loc()

    async def _fake_rpc_dl(page: Any, dest: Path, name: str, account_id: Any, halt_gate: Any) -> bool:
        # Trigger _check_page_errors during download to prove quota text does NOT abort saving result.zip!
        await H.HeadlessMuseClient._check_page_errors(page, account_id)
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("shot_01_receipt.json", '{"status": "FAILED"}')
        return True

    monkeypatch.setenv("MUSE_RPC_DOWNLOAD_FIRST", "1")
    monkeypatch.setattr(client, "_rpc_fallback_download", _fake_rpc_dl)

    # Exercise the real scope owner. Only the account store and browser are fakes.
    page = _QuotaChatPage()
    client.account_manager = SimpleNamespace(
        get_account=lambda _: {"status": "READY"}, get_profile_dir=lambda _: tmp_path,
        parse_proxy=lambda _: None,
    )
    browser = SimpleNamespace(pages=[page], close=AsyncMock())
    monkeypatch.setattr(client, "_evict_warm_session", AsyncMock())
    monkeypatch.setattr(client, "_launch_profile_context", AsyncMock(return_value=browser))
    monkeypatch.setattr(H, "async_playwright", lambda: SimpleNamespace(
        start=AsyncMock(return_value=SimpleNamespace(stop=AsyncMock()))))
    monkeypatch.setattr(H, "trip_block", lambda reason, *_: H.BlockedException(reason))

    async def check_scopes():
        async def collect(active_page):
            return await client._download_from_card(
                active_page, _Card(), out_zip, out_zip.name, account_id="test-only", honour_halt=True)

        with pytest.raises(H.QuotaExceededException):
            await collect(page)
        assert not out_zip.exists()
        async with client._readonly_session("test-only") as active_page:
            got = await collect(active_page)
            page.challenge = True
            with pytest.raises(H.BlockedException):
                await collect(active_page)
        assert H._READONLY_IGNORE_QUOTA.get() is False
        return got

    got = asyncio.run(check_scopes())
    browser.close.assert_awaited_once()
    assert got == out_zip and zipfile.is_zipfile(out_zip)
    assert H._READONLY_IGNORE_QUOTA.get() is False  # properly reset after return!


def test_preprod_axis_dirty_ots_listener_reaction_checks_listener_gaze_and_foreground_shoulder() -> None:
    bible = {
        "characters": [
            {"id": "CHAR_MARCUS", "name": "Marcus", "axis_gaze": "looking screen-right"},  # stands screen-left
            {"id": "CHAR_ELENA", "name": "Elena", "axis_gaze": "looking screen-left"},     # stands screen-right
        ]
    }
    # Valid Dirty OTS listener reaction: Marcus speaks from OTS foreground (screen-left), Elena faces camera looking screen-left!
    valid_ots = {
        "beat_id": "B05",
        "characters_present": ["CHAR_MARCUS", "CHAR_ELENA"],
        "speaker": "CHAR_MARCUS",
        "primary_character_id": "CHAR_ELENA",
        "ots_shoulder_cid": "CHAR_MARCUS",
        "ots_shoulder_side": "screen-left",
        "dialogue_lip_mode": "ots_listener_reaction",
        "gaze": "looking screen-left",
        "listener_anchor": "OTS_FOREGROUND",
        "listener_side": "screen-left",
    }
    assert AX.beat_axis_findings(valid_ots, bible) == []

    # Invalid OTS shoulder side (Marcus stands screen-left, so foreground shoulder on screen-right is wrong):
    bad_shd = dict(valid_ots, ots_shoulder_side="screen-right")
    errs = AX.beat_axis_findings(bad_shd, bible)
    assert any("ots_shoulder_side" in e for e in errs)


def test_drama_preflight_warns_on_unmotivated_character_arrival_and_clears_with_arrival_or_entry_motion(tmp_path: Path) -> None:
    fountain = (
        "INT. KITCHEN - NIGHT\n\n"
        "MAI stands by the stove.\n\n"
        "MAI\n"
        "Why are you here?\n\n"
        "HUNG\n"
        "I brought the key.\n"
    )
    script = parse_fountain(fountain)
    scene = script.scenes[0]
    book = AxisBook.for_pair(scene.scene_id, "MAI", "HUNG")
    unit = CoveragePlanner().plan(scene, book)
    mai = CharacterLook(look_id="mai_k", character="MAI", text="woman in 50s, grey hair", invariants=["grey hair"], approved=True)
    hung = CharacterLook(look_id="hung_j", character="HUNG", text="man in 20s, green jacket", invariants=["green jacket"], approved=True)
    briefs = [CharacterBrief(name="MAI", look=mai), CharacterBrief(name="HUNG", look=hung)]

    d = unit.duration_s
    unmotivated_chor = GenerationChoreography(
        generation_id="G1",
        phases=[
            Phase(kind="SETUP", start_s=0.0, end_s=2.0, description="MAI and HUNG stand still"),
            Phase(kind="ACTION", start_s=2.0, end_s=d, description="MAI speaks across the counter"),
        ],
    )
    plan = compile_scene_prompt(unit, characters=briefs, setting="Kitchen", choreography=unmotivated_chor)
    gate = StoryboardGate(tmp_path)
    for idx, sh in enumerate(unit.shots):
        sb_name = f"sb_{idx}.png"
        render_schematic_frame(unit, sh, tmp_path / sb_name)
        gate.register(unit.scene_id, sh.shot_id, sb_name)
        gate.review(sh.shot_id, status="APPROVED", reviewer="Owner")

    occ = SceneOccupancy(
        scene_id=scene.scene_id,
        initial=["MAI"],
        events=[OccupancyEvent(generation_index=1, character="HUNG", kind="ENTER")],
    )

    rep_warn = preflight_scene(
        scene=scene,
        unit=unit,
        prompt=plan,
        reference_sets=[],
        reference_root=tmp_path,
        storyboard=gate,
        known_characters=script.characters,
        reference_mode="TEXT_ONLY",
        looks=[mai, hung],
        generation_index=1,
        occupancy=occ,
        choreography=unmotivated_chor,
    )
    warns = [i for i in rep_warn.issues if i.check == "UNMOTIVATED_ARRIVAL"]
    assert len(warns) == 1 and warns[0].severity == "WARN" and "HUNG" in warns[0].detail

    # Cleared when ARRIVAL phase is provided:
    motivated_chor = GenerationChoreography(
        generation_id="G1",
        phases=[
            Phase(kind="ARRIVAL", start_s=0.0, end_s=2.0, motion="walk_across_room", description="HUNG steps through the doorway"),
            Phase(kind="ACTION", start_s=2.0, end_s=d, description="MAI speaks across the counter"),
        ],
    )
    rep_ok = preflight_scene(
        scene=scene,
        unit=unit,
        prompt=compile_scene_prompt(unit, characters=briefs, setting="Kitchen", choreography=motivated_chor),
        reference_sets=[],
        reference_root=tmp_path,
        storyboard=gate,
        known_characters=script.characters,
        reference_mode="TEXT_ONLY",
        looks=[mai, hung],
        generation_index=1,
        occupancy=occ,
        choreography=motivated_chor,
    )
    assert not [i for i in rep_ok.issues if i.check == "UNMOTIVATED_ARRIVAL"]

    # Also cleared when ContinuityState.entry_motion is provided:
    state = ContinuityState(
        positions={"MAI": "LEFT", "HUNG": "RIGHT"},
        looks={"MAI": "mai_k", "HUNG": "hung_j"},
        entry_motion={"HUNG": "steps into the kitchen from the hallway"},
    )
    plan_with_state = compile_scene_prompt(unit, characters=briefs, setting="Kitchen", start_state=state, choreography=unmotivated_chor)
    rep_state_ok = preflight_scene(
        scene=scene,
        unit=unit,
        prompt=plan_with_state,
        reference_sets=[],
        reference_root=tmp_path,
        storyboard=gate,
        known_characters=script.characters,
        reference_mode="TEXT_ONLY",
        looks=[mai, hung],
        start_state=state,
        generation_index=1,
        occupancy=occ,
        choreography=unmotivated_chor,
    )
    assert not [i for i in rep_state_ok.issues if i.check == "UNMOTIVATED_ARRIVAL"]
