"""OpenTimelineIO JSON sidecar exporter (``world_rules.otio_export_v1``, default OFF).

Pure-stdlib emitter targeting the OpenTimelineIO JSON schema (``Timeline.1``,
``Stack.1``, ``Track.1``, ``Clip.2``, ``ExternalReference.1``, ``Transition.1``,
``Marker.2``, ``RationalTime.1``, ``TimeRange.1``) so editors can open the final
master cut in DaVinci Resolve or Premiere without adding an ``opentimelineio``
package dependency.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

FLAG = "otio_export_v1"
DEFAULT_FPS = 24.0


def enabled(bible: Any) -> bool:
    """``world_rules.otio_export_v1`` is JSON ``true`` (anything else, including truthy strings, is OFF)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def probe_fps(media_path: Path, default: float = DEFAULT_FPS) -> float:
    """Read the video frame rate from ``media_path`` via ffprobe, falling back to ``default``."""
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=r_frame_rate",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return float(default)
    if not out:
        return float(default)
    line = out.splitlines()[0].strip()
    if "/" in line:
        num_s, den_s = line.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            if den > 0 and num > 0:
                return round(num / den, 6)
        except ValueError:
            return float(default)
    try:
        val = float(line)
        return round(val, 6) if val > 0 else float(default)
    except ValueError:
        return float(default)


def rational_time(frames: float, rate: float) -> Dict[str, Any]:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": float(rate), "value": float(frames)}


def time_range(start_frames: float, duration_frames: float, rate: float) -> Dict[str, Any]:
    return {
        "OTIO_SCHEMA": "TimeRange.1",
        "start_time": rational_time(start_frames, rate),
        "duration": rational_time(duration_frames, rate),
    }


def _external_reference(path: Path, avail_frames: int, rate: float) -> Dict[str, Any]:
    resolved = Path(path).resolve()
    return {
        "OTIO_SCHEMA": "ExternalReference.1",
        "metadata": {"path": str(resolved)},
        "name": resolved.name,
        "available_range": time_range(0, max(1, int(avail_frames)), rate),
        "target_url": resolved.as_uri(),
    }


def _clip_node(
    name: str,
    media_path: Path,
    start_frames: int,
    duration_frames: int,
    avail_frames: int,
    rate: float,
    *,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "OTIO_SCHEMA": "Clip.2",
        "metadata": dict(metadata or {}),
        "name": str(name),
        "source_range": time_range(start_frames, max(1, int(duration_frames)), rate),
        "effects": [],
        "markers": [],
        "enabled": True,
        "media_references": {
            "DEFAULT_MEDIA": _external_reference(media_path, avail_frames, rate),
        },
        "active_media_reference_key": "DEFAULT_MEDIA",
    }


def _split_transition_frames(overlap_s: float, rate: float) -> tuple[int, int]:
    if overlap_s <= 0.0:
        return 0, 0
    total_frames = max(1, int(round(float(overlap_s) * rate)))
    in_frames = total_frames // 2
    out_frames = total_frames - in_frames
    return in_frames, out_frames


def _transition_node(overlap_s: float, in_frames: int, out_frames: int, rate: float) -> Dict[str, Any]:
    return {
        "OTIO_SCHEMA": "Transition.1",
        "metadata": {"overlap_s": round(float(overlap_s), 4)},
        "name": "Dissolve",
        "transition_type": "SMPTE_Dissolve",
        "in_offset": rational_time(in_frames, rate),
        "out_offset": rational_time(out_frames, rate),
    }


def _marker_node(chapter: Mapping[str, Any], rate: float) -> Dict[str, Any]:
    start_s = max(0.0, float(chapter.get("start_s", 0.0)))
    end_s = max(start_s, float(chapter.get("end_s", start_s)))
    start_f = int(round(start_s * rate))
    dur_f = max(0, int(round((end_s - start_s) * rate)))
    title = str(chapter.get("title") or chapter.get("chapter_id") or "Chapter")
    return {
        "OTIO_SCHEMA": "Marker.2",
        "metadata": {"chapter_id": str(chapter.get("chapter_id") or "")},
        "name": title,
        "color": "GREEN",
        "comment": "",
        "marked_range": time_range(start_f, dur_f, rate),
    }


def build_otio_timeline(
    *,
    output_mp4: Path,
    timeline_items: Sequence[Mapping[str, Any]],
    master_dur_s: float,
    fps: float = DEFAULT_FPS,
    project_title: str = "",
    chapter_spans: Sequence[Mapping[str, Any]] = (),
    shot_timeline: Sequence[Mapping[str, Any]] = (),
    dialogue_stem_path: Optional[Path] = None,
    me_stem_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build an OpenTimelineIO ``Timeline.1`` dictionary from ``MasterAssembler`` timeline data."""
    rate = float(fps) if fps and float(fps) > 0 else DEFAULT_FPS
    output_mp4 = Path(output_mp4)
    shot_by_norm: Dict[str, Mapping[str, Any]] = {
        str(Path(st["norm_clip"]).resolve()): st
        for st in shot_timeline
        if st.get("norm_clip")
    }

    v1_children: List[Dict[str, Any]] = []
    n_items = len(timeline_items)
    cum_s = 0.0
    cum_frames = 0

    for idx, item in enumerate(timeline_items):
        clip_path = Path(item["path"])
        raw_dur_s = max(0.0, float(item.get("dur") or 0.0))
        ov_in_s = max(0.0, float(item.get("ov_in") or 0.0)) if idx > 0 else 0.0
        ov_out_s = (
            max(0.0, float(timeline_items[idx + 1].get("ov_in") or 0.0))
            if idx + 1 < n_items
            else 0.0
        )
        avail_frames = max(1, int(round(raw_dur_s * rate)))
        in_prev, _ = _split_transition_frames(ov_in_s, rate)
        in_next, out_next = _split_transition_frames(ov_out_s, rate)
        # Clamp handles if a synthetic clip is shorter than its transition offsets so source_range stays >= 1 frame.
        if in_prev + out_next >= avail_frames:
            in_prev = min(in_prev, max(0, avail_frames - 1))
            out_next = min(out_next, max(0, avail_frames - 1 - in_prev))

        start_frames = in_prev
        max_trimmed_frames = max(1, avail_frames - start_frames - out_next)
        cut_s = max(0.0, raw_dur_s - (start_frames + out_next) / rate)
        cum_s += cut_s
        if idx == n_items - 1 and master_dur_s > 0 and out_next == 0 and abs(master_dur_s - cum_s) <= 0.15:
            target_cum_frames = max(cum_frames + 1, int(round(master_dur_s * rate)))
            clip_frames = max(1, target_cum_frames - cum_frames)
            avail_frames = max(avail_frames, start_frames + clip_frames)
        else:
            target_cum_frames = max(cum_frames + 1, int(round(cum_s * rate)))
            clip_frames = min(max_trimmed_frames, max(1, target_cum_frames - cum_frames))
        cum_frames += clip_frames

        shot_info = shot_by_norm.get(str(clip_path.resolve()))
        clip_name = str((shot_info or {}).get("shot_id") or clip_path.stem)
        meta: Dict[str, Any] = {"ov_in_s": ov_in_s, "ov_out_s": ov_out_s}
        if shot_info and shot_info.get("shot_id"):
            meta["shot_id"] = str(shot_info["shot_id"])

        v1_children.append(
            _clip_node(
                clip_name,
                clip_path,
                start_frames,
                clip_frames,
                avail_frames,
                rate,
                metadata=meta,
            )
        )
        if ov_out_s > 0.0:
            v1_children.append(_transition_node(ov_out_s, in_next, out_next, rate))

    v1_markers = [_marker_node(ch, rate) for ch in chapter_spans]
    v1_track: Dict[str, Any] = {
        "OTIO_SCHEMA": "Track.1",
        "metadata": {},
        "name": "V1",
        "kind": "Video",
        "source_range": None,
        "effects": [],
        "markers": v1_markers,
        "enabled": True,
        "children": v1_children,
    }

    master_frames = max(1, int(round(max(float(master_dur_s), cum_s) * rate)))
    tracks: List[Dict[str, Any]] = [v1_track]

    def _audio_track(track_name: str, clip_label: str, audio_path: Path, enabled: bool = True) -> Dict[str, Any]:
        return {
            "OTIO_SCHEMA": "Track.1",
            "metadata": {},
            "name": track_name,
            "kind": "Audio",
            "source_range": None,
            "effects": [],
            "markers": [],
            "enabled": enabled,
            "children": [
                _clip_node(clip_label, audio_path, 0, master_frames, master_frames, rate)
            ],
        }

    tracks.append(_audio_track("A1", f"{output_mp4.stem} (Master Mix)", output_mp4))
    if dialogue_stem_path and Path(dialogue_stem_path).exists():
        tracks.append(_audio_track("A2", "Dialogue Stem", Path(dialogue_stem_path), enabled=False))
    if me_stem_path and Path(me_stem_path).exists():
        tracks.append(_audio_track("A3", "M&E Stem", Path(me_stem_path), enabled=False))

    return {
        "OTIO_SCHEMA": "Timeline.1",
        "metadata": {"exporter": "muse_studio.core.otio_export", "fps": rate},
        "name": str(project_title or output_mp4.stem),
        "global_start_time": rational_time(0, rate),
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "metadata": {},
            "name": "tracks",
            "source_range": None,
            "effects": [],
            "markers": [],
            "enabled": True,
            "children": tracks,
        },
    }


def export_otio_timeline(
    *,
    output_mp4: Path,
    timeline_items: Sequence[Mapping[str, Any]],
    master_dur_s: float,
    fps: Optional[float] = None,
    project_title: str = "",
    chapter_spans: Sequence[Mapping[str, Any]] = (),
    shot_timeline: Sequence[Mapping[str, Any]] = (),
    dialogue_stem_path: Optional[Path] = None,
    me_stem_path: Optional[Path] = None,
) -> Path:
    """Serialize the final timeline to ``<output_mp4>.otio`` and return its path."""
    output_mp4 = Path(output_mp4)
    resolved_fps = float(fps) if fps and float(fps) > 0 else probe_fps(output_mp4)
    doc = build_otio_timeline(
        output_mp4=output_mp4,
        timeline_items=timeline_items,
        master_dur_s=master_dur_s,
        fps=resolved_fps,
        project_title=project_title,
        chapter_spans=chapter_spans,
        shot_timeline=shot_timeline,
        dialogue_stem_path=dialogue_stem_path,
        me_stem_path=me_stem_path,
    )
    otio_path = output_mp4.with_suffix(".otio")
    otio_path.parent.mkdir(parents=True, exist_ok=True)
    otio_path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return otio_path
