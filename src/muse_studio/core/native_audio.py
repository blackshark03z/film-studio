"""Shared interpretation of native speech across compiled-shot readers."""
from __future__ import annotations

from typing import Any, Mapping, Sequence


def is_native_offscreen_vo(shot: Mapping[str, Any]) -> bool:
    mode = str(shot.get("audio_mode") or "").strip().upper()
    return mode in ("NATIVE_OFFSCREEN_VO", "VOICEOVER") or bool(shot.get("offscreen_narrator"))


def clip_speech(shot: Mapping[str, Any]) -> tuple[str, str]:
    """The manifest field and text expected in the generated clip's audio."""
    dialogue_fields = ("dialogue", "dialogue_text")
    fields = (
        ("voiceover_text", *dialogue_fields, "narration") if is_native_offscreen_vo(shot) else dialogue_fields
    )
    for field in fields:
        text = str(shot.get(field) or "").strip()
        if text:
            return field, text
    return "", ""


def model_first_dialogue_coverage(
    speaker_id: str, in_frame: Sequence[str], primary_id: str | None, *, off_lip_reaction: bool,
) -> tuple[str, str | None]:
    """The speaker's lip visibility and, for a reaction shot, the visible listener."""
    if not speaker_id:
        return "none", None
    if speaker_id in in_frame and not off_lip_reaction:
        return "on_camera", None
    listeners = [cid for cid in in_frame if cid != speaker_id]
    if not listeners:
        return "none", None
    listener = primary_id if primary_id in listeners else listeners[0]
    return ("back_of_speaker" if speaker_id in in_frame else "offscreen_speaker"), listener
