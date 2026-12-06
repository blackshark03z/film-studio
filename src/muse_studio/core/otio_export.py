"""OpenTimelineIO JSON sidecar exporter (``world_rules.otio_export_v1``, default OFF).

Pure-stdlib emitter targeting the OpenTimelineIO JSON schema (``Timeline.1``,
``Stack.1``, ``Track.1``, ``Clip.2``, ``Gap.1``, ``ExternalReference.1``,
``Transition.1``, ``Marker.2``, ``RationalTime.1``, ``TimeRange.1``) so editors
can open the final master cut in DaVinci Resolve or Premiere without adding an
``opentimelineio`` package dependency.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

FLAG = "otio_export_v1"
DEFAULT_FPS = 24.0


def enabled(bible: Any) -> bool:
    """``world_rules.otio_export_v1`` is JSON ``true`` (anything else, including truthy strings, is OFF)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


_FPS_PROBE_CACHE: Dict[Tuple[str, int, int], float] = {}
_FPS_PROBE_CACHE_MAX = 1024


def probe_fps(media_path: Path, default: float = DEFAULT_FPS) -> float:
    """Read the video frame rate from ``media_path`` via ffprobe, falling back to ``default``."""
    p = Path(media_path)
    ck: Optional[Tuple[str, int, int]] = None
    try:
        st = p.stat()
        ck = (str(p.resolve()), int(st.st_size), int(st.st_mtime_ns))
        if ck in _FPS_PROBE_CACHE:
            return _FPS_PROBE_CACHE[ck]
    except OSError:
        ck = None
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
    val_fps: Optional[float] = None
    if "/" in line:
        num_s, den_s = line.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            if den > 0 and num > 0:
                val_fps = round(num / den, 6)
        except ValueError:
            return float(default)
    else:
        try:
            val = float(line)
            if val > 0:
                val_fps = round(val, 6)
        except ValueError:
            return float(default)
    if val_fps is None:
        return float(default)
    if ck is not None:
        if len(_FPS_PROBE_CACHE) >= _FPS_PROBE_CACHE_MAX:
            _FPS_PROBE_CACHE.clear()
        _FPS_PROBE_CACHE[ck] = val_fps
    return val_fps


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


def _gap_node(duration_frames: int, rate: float, *, name: str = "") -> Dict[str, Any]:
    return {
        "OTIO_SCHEMA": "Gap.1",
        "metadata": {},
        "name": str(name),
        "source_range": time_range(0, max(1, int(duration_frames)), rate),
        "effects": [],
        "markers": [],
        "enabled": True,
    }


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

    n_items = len(timeline_items)
    raw_durs: List[float] = [max(0.0, float(it.get("dur") or 0.0)) for it in timeline_items]
    avail_frames_list: List[int] = [max(1, int(round(d * rate))) for d in raw_durs]

    # 1. Accumulate continuous timeline positions in seconds (no per-dissolve frame rounding drift).
    ov_in_s_list: List[float] = [0.0] * n_items
    t_in_s: List[float] = [0.0] * n_items
    t_out_s: List[float] = [0.0] * n_items
    if n_items > 0:
        t_in_s[0] = 0.0
        t_out_s[0] = raw_durs[0]
        for i in range(1, n_items):
            req_ov = max(0.0, float(timeline_items[i].get("ov_in") or 0.0))
            ov = min(req_ov, raw_durs[i - 1], raw_durs[i], max(0.0, t_out_s[i - 1] - t_in_s[i - 1]))
            ov_in_s_list[i] = ov
            t_in_s[i] = t_out_s[i - 1] - ov
            t_out_s[i] = t_in_s[i] + raw_durs[i]

    cut_s: List[float] = [0.0] * (n_items + 1)
    if n_items > 0:
        for b in range(1, n_items):
            cut_s[b] = 0.5 * (t_in_s[b] + t_out_s[b - 1])
        cut_s[n_items] = t_out_s[n_items - 1]

    expected_end_s = cut_s[n_items] if n_items > 0 else 0.0
    master_s = float(master_dur_s) if master_dur_s and float(master_dur_s) > 0 else expected_end_s
    a1_avail_frames = max(1, int(round(max(1.0 / rate, master_s) * rate)))

    # 2. Round each timeline boundary once to frames while strictly respecting every clip's `avail_frames`.
    start_f_list: List[int] = [0] * n_items
    dur_f_list: List[int] = [1] * n_items
    # Transition at boundary `b` (after clip `b - 1`): `(ov_s, in_frames, raw_out_frames)`
    transitions: Dict[int, Tuple[float, int, int]] = {}

    cur_cut_f = 0
    m_in_f = 0
    prev_out_needed = 0

    for i in range(n_items):
        avail_f = avail_frames_list[i]
        start_f = cur_cut_f - m_in_f
        m_end_f = m_in_f + avail_f

        if i < n_items - 1:
            b = i + 1
            ov_out_s = ov_in_s_list[b]
            next_avail_f = avail_frames_list[b]
            min_cut_f = cur_cut_f + max(1, prev_out_needed)
            ideal_cut_f = int(round(cut_s[b] * rate))

            if ov_out_s <= 0.0:
                next_cut_f = max(min_cut_f, min(m_end_f, ideal_cut_f))
                if next_cut_f > m_end_f:
                    next_cut_f = m_end_f
                next_m_in_f = next_cut_f
                prev_out_needed = 0
            else:
                ideal_next_m_in = int(round(t_in_s[b] * rate))
                next_m_in_f = max(cur_cut_f, min(m_end_f, ideal_next_m_in))
                lo_cut = max(min_cut_f, next_m_in_f)
                hi_cut = min(m_end_f, next_m_in_f + next_avail_f - 1)
                if lo_cut <= hi_cut:
                    next_cut_f = max(lo_cut, min(hi_cut, ideal_cut_f))
                    in_f = next_cut_f - next_m_in_f
                    out_f = min(m_end_f - next_cut_f, (next_m_in_f + next_avail_f) - next_cut_f)
                    if in_f + out_f > 0:
                        transitions[i] = (ov_out_s, in_f, out_f)
                        prev_out_needed = out_f
                    else:
                        prev_out_needed = 0
                else:
                    next_cut_f = min(m_end_f, max(cur_cut_f + 1, ideal_cut_f))
                    next_m_in_f = next_cut_f
                    prev_out_needed = 0

            start_f_list[i] = start_f
            dur_f_list[i] = max(1, min(avail_f - start_f, next_cut_f - cur_cut_f))
            cur_cut_f = m_in_f + start_f + dur_f_list[i]
            if i in transitions:
                # Re-sync `in_f` if `dur_f_list[i]` was clamped by `avail_f`.
                ov_out_s, _old_in, old_out = transitions[i]
                next_m_in_f = max(cur_cut_f - dur_f_list[i], min(cur_cut_f, next_m_in_f))
                in_f = cur_cut_f - next_m_in_f
                out_f = min(old_out, max(0, m_end_f - cur_cut_f))
                if in_f + out_f > 0:
                    transitions[i] = (ov_out_s, in_f, out_f)
                    prev_out_needed = out_f
                else:
                    transitions.pop(i, None)
                    next_m_in_f = cur_cut_f
                    prev_out_needed = 0
            else:
                next_m_in_f = cur_cut_f
            m_in_f = next_m_in_f
        else:
            # Final clip: never extend past `avail_f` (any positive shortfall vs `a1_avail_frames` becomes a `Gap.1`).
            ideal_end_f = (
                a1_avail_frames
                if (master_dur_s and float(master_dur_s) > 0 and abs(float(master_dur_s) - expected_end_s) <= 0.25)
                else int(round(expected_end_s * rate))
            )
            min_end_f = cur_cut_f + max(1, prev_out_needed)
            next_cut_f = max(min_end_f, min(m_end_f, ideal_end_f))
            if next_cut_f > m_end_f:
                next_cut_f = m_end_f
            start_f_list[i] = start_f
            dur_f_list[i] = max(1, min(avail_f - start_f, next_cut_f - cur_cut_f))
            cur_cut_f = m_in_f + start_f + dur_f_list[i]

    v1_children: List[Dict[str, Any]] = []
    for idx, item in enumerate(timeline_items):
        clip_path = Path(item["path"])
        ov_in_s = ov_in_s_list[idx]
        ov_out_s = ov_in_s_list[idx + 1] if idx + 1 < n_items else 0.0
        shot_info = shot_by_norm.get(str(clip_path.resolve()))
        clip_name = str((shot_info or {}).get("shot_id") or clip_path.stem)
        meta: Dict[str, Any] = {"ov_in_s": ov_in_s, "ov_out_s": ov_out_s}
        if shot_info and shot_info.get("shot_id"):
            meta["shot_id"] = str(shot_info["shot_id"])

        v1_children.append(
            _clip_node(
                clip_name,
                clip_path,
                start_f_list[idx],
                dur_f_list[idx],
                avail_frames_list[idx],
                rate,
                metadata=meta,
            )
        )
        if idx in transitions:
            tr_ov_s, in_f, raw_out_f = transitions[idx]
            out_f = min(raw_out_f, dur_f_list[idx + 1])
            if in_f + out_f > 0:
                v1_children.append(_transition_node(tr_ov_s, in_f, out_f, rate))

    v1_clip_frames = sum(dur_f_list)
    timeline_frames = max(v1_clip_frames, a1_avail_frames)
    if v1_clip_frames < timeline_frames:
        v1_children.append(_gap_node(timeline_frames - v1_clip_frames, rate))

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

    tracks: List[Dict[str, Any]] = [v1_track]

    def _audio_track(track_name: str, clip_label: str, audio_path: Path, enabled: bool = True) -> Dict[str, Any]:
        children: List[Dict[str, Any]] = [
            _clip_node(clip_label, audio_path, 0, a1_avail_frames, a1_avail_frames, rate)
        ]
        if a1_avail_frames < timeline_frames:
            children.append(_gap_node(timeline_frames - a1_avail_frames, rate))
        return {
            "OTIO_SCHEMA": "Track.1",
            "metadata": {},
            "name": track_name,
            "kind": "Audio",
            "source_range": None,
            "effects": [],
            "markers": [],
            "enabled": enabled,
            "children": children,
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
