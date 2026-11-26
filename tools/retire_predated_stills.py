"""Blocking v2: retire stills that predate their shot's blocking (``BLOCKING_STILL_PREDATES``).

With ``world_rules.blocking_v1`` on, a still bound by shot id in ``assets/keyframes/keyframes_index.json`` wins over the
blocking-aware ``keyframe_key`` (lane contract), and the compiler reports ``BLOCKING_STILL_PREDATES`` when that still
was not drawn under the current key. This tool lists those shots and, with ``--apply``, marks them for re-key: it
removes the shot-id binding from the index (so the next compile binds ``keyframe_key`` or plans a fresh still) and
records what it removed in ``assets/keyframes/retired_predated_stills.json``.

Read-only by default (dry run). Never deletes or moves an image: the old still stays on disk and in the record.

Usage:
    python tools/retire_predated_stills.py <project_dir> [--manifest shots_manifest.json] [--apply]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

CODE = "BLOCKING_STILL_PREDATES"
RECORD = "retired_predated_stills.json"


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json_atomic(path: Path, doc: Any) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _flag_on(project: Path) -> bool:
    bible = _read_json(project / "story_bible.json", {})
    return isinstance(bible, dict) and (bible.get("world_rules") or {}).get("blocking_v1") is True


def find_predated(project: Path, manifest_name: str = "shots_manifest.json") -> Dict[str, Any]:
    """Shots whose manifest blocking reports ``BLOCKING_STILL_PREDATES`` and whose shot-id binding still differs from
    the ``keyframe_key`` binding in the current index. ``stale``: reported in the manifest but already resolved."""
    project = Path(project)
    manifest = _read_json(project / manifest_name, {})
    shots = manifest.get("shots") if isinstance(manifest, dict) else manifest
    index = _read_json(project / "assets" / "keyframes" / "keyframes_index.json", {})
    index = index if isinstance(index, dict) else {}
    rows: List[Dict[str, Any]] = []
    stale: List[str] = []
    for shot in shots or []:
        blk = shot.get("blocking") if isinstance(shot.get("blocking"), dict) else None
        if not blk or CODE not in (blk.get("warnings") or []):
            continue
        sid, key = shot.get("shot_id"), shot.get("keyframe_key")
        if not sid or sid not in index or index.get(key) == index[sid]:
            stale.append(str(sid))
            continue
        rows.append({"shot_id": sid, "beat_id": shot.get("beat_id"), "keyframe_key": key, "still": index[sid],
                     "key_still": index.get(key)})
    return {"project": str(project), "flag_on": _flag_on(project), "predated": rows, "stale": stale}


def retire(project: Path, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Remove each row's shot-id binding from the index and append it to the retirement record. Files untouched."""
    kf_dir = Path(project) / "assets" / "keyframes"
    index_path = kf_dir / "keyframes_index.json"
    index = _read_json(index_path, {})
    record_path = kf_dir / RECORD
    record = _read_json(record_path, {"retired": []})
    if not isinstance(record, dict) or not isinstance(record.get("retired"), list):
        record = {"retired": []}
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    done = []
    for r in rows:
        sid = r["shot_id"]
        if index.get(sid) != r["still"]:   # changed since the scan: leave it alone
            continue
        del index[sid]
        record["retired"].append({**r, "code": CODE, "retired_at": at, "action": "unbound_shot_id"})
        done.append(sid)
    if done:
        _write_json_atomic(record_path, record)   # record first: an interrupted run never loses the old binding
        _write_json_atomic(index_path, index)
    return {"retired": done, "record": str(record_path) if done else None}


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("project")
    ap.add_argument("--manifest", default="shots_manifest.json")
    ap.add_argument("--apply", action="store_true", help="unbind the predated stills (default: dry run)")
    a = ap.parse_args(argv)
    project = Path(a.project)
    rep = find_predated(project, a.manifest)
    if a.apply and not rep["flag_on"]:
        rep["applied"] = False
        rep["skipped_reason"] = "blocking_v1 is off in story_bible.json"
    else:
        rep["applied"] = bool(a.apply)
        if a.apply and rep["predated"]:
            rep.update(retire(project, rep["predated"]))
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
