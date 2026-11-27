"""Provenance of shot-id still bindings (S1 group 2, L71).

``assets/keyframes/keyframes_index.json`` maps a shot id (the lane contract) or a ``keyframe_key`` to a still. A
shot-id binding says nothing about which ``keyframe_key`` (which blocking, plate, opening state) the still was drawn
under, so the compiler could only warn ``BLOCKING_STILL_PREDATES`` on every shot-id binding and still use the still.

The sidecar ``assets/keyframes/keyframe_bindings.json`` records, per shot id, the ``keyframe_key`` the still was drawn
under: ``{shot_id: {"keyframe_key": str, "still": str}}``. With a record whose ``still`` equals the indexed still:
same key -> the binding is current (no warning); other key -> the binding is stale, the compiler does not bind it and
the key path draws a new still. No record (or a record for another file) = legacy behaviour, unchanged.

Writers (a lane / the keyframe step) call :func:`stamp` right after drawing a still for a shot id; :func:`stamp_current`
adopts the current compiled key for bindings whose still was verified against it (an explicit decision, never run by
the compiler). Files are never deleted."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

SIDECAR = "keyframe_bindings.json"


def _path(project_dir: Path) -> Path:
    return Path(project_dir) / "assets" / "keyframes" / SIDECAR


def load(project_dir: Path) -> Dict[str, Dict[str, str]]:
    """The sidecar, or {} when absent / unreadable / not a mapping (legacy behaviour)."""
    try:
        data = json.loads(_path(project_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict) and v.get("keyframe_key") and v.get("still")}


def stamp(project_dir: Path, shot_id: str, keyframe_key: str, still: str) -> None:
    """Record that ``still`` (bound to ``shot_id`` in the index) was drawn under ``keyframe_key``."""
    path = _path(project_dir)
    data = load(project_dir)
    data[str(shot_id)] = {"keyframe_key": str(keyframe_key), "still": str(still)}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def status(binding: Optional[Dict[str, Any]], still: Any, keyframe_key: Any) -> str:
    """``current`` | ``stale`` | ``unknown`` for a shot-id binding against the shot's present ``keyframe_key``."""
    if not binding or str(binding.get("still")) != str(still):
        return "unknown"
    return "current" if binding.get("keyframe_key") == keyframe_key else "stale"


def stamp_current(project_dir: Path, shot_ids: Optional[list] = None) -> Dict[str, str]:
    """Adopt the manifest's current ``keyframe_key`` for the shot-id bindings in the index (or only ``shot_ids``).
    Returns {shot_id: keyframe_key}. Use only for stills that were checked against that key."""
    project_dir = Path(project_dir)
    manifest = json.loads((project_dir / "shots_manifest.json").read_text(encoding="utf-8"))
    shots = manifest.get("shots") if isinstance(manifest, dict) else manifest
    index = json.loads((project_dir / "assets" / "keyframes" / "keyframes_index.json").read_text(encoding="utf-8"))
    done: Dict[str, str] = {}
    for shot in shots or []:
        sid, key = shot.get("shot_id"), shot.get("keyframe_key")
        if not sid or not key or sid not in index or (shot_ids is not None and sid not in shot_ids):
            continue
        stamp(project_dir, sid, key, index[sid])
        done[sid] = key
    return done
