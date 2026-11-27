"""Approval + identity gate for drawn character views (``world_rules.view_gate_v1``, JSON ``true`` only, default OFF).

``tools/codex_stills.py`` draws character views into ``assets/anchors/views/<char id>__<view>.png`` and records each in
``views_provenance.json`` with ``approval: "pending agent creative review"`` and the draw-time ``check`` (face identity
for face views). The keyframe composer used to take any file in that folder as a reference for a shot, so a view nobody
had looked at, or a file replaced after it was checked, steered the keyframe (S1 group 12).

With the flag ON a view from that folder is a reference only when ``is_ref_ok`` says so:

* it has a provenance entry whose ``sha256`` is the file's current hash (a replaced or edited file is not the checked one);
* the entry carries an explicit approval (``approval`` starting with ``approved``; ``pending ...`` or absent is not);
* its identity check did not fail: ``check.verdict`` is ``PASS`` (a face view; the recorded face ``cos`` must also be at
  least ``FACE_ID_MIN``), or ``PASS_NO_FACE_CHECK`` / ``INCONCLUSIVE`` (views with no face to match: back, profile; the
  explicit approval is then the only identity evidence). ``FAIL`` or a missing check is rejected.

A view that is not a reference falls back to the character anchor (the composer's existing fallback). Nothing is ever
deleted. ``approve`` records the approval for a view the reviewer has looked at; it refuses a view whose file changed
since its check, or whose check failed.

Neutral module (no ``film_pipeline`` / ``muse_studio`` imports).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

FLAG = "view_gate_v1"
PROVENANCE = "views_provenance.json"
FACE_ID_MIN = 0.45          # same floor as studio_face.face_identity.FACE_ID_MIN (kept literal: no import chain)
APPROVED_PREFIX = "approved"
OK_VERDICTS = ("PASS", "PASS_NO_FACE_CHECK", "INCONCLUSIVE")


def enabled(bible: Any) -> bool:
    """``world_rules.view_gate_v1`` is JSON ``true`` (anything else, including a truthy string, is OFF)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def params() -> Dict[str, Any]:
    return {"view_gate_v1": True, "view_face_id_min": FACE_ID_MIN}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load(views_dir: Path) -> Dict[str, Dict[str, Any]]:
    """views_provenance.json of a views folder, or {} when absent / unreadable / not a mapping."""
    try:
        data = json.loads((Path(views_dir) / PROVENANCE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def is_approved(entry: Optional[Mapping[str, Any]]) -> bool:
    return isinstance(entry, Mapping) and str(entry.get("approval") or "").strip().lower().startswith(APPROVED_PREFIX)


def identity_ok(entry: Optional[Mapping[str, Any]]) -> Tuple[bool, str]:
    """(ok, reason) of the recorded draw-time identity check."""
    check = entry.get("check") if isinstance(entry, Mapping) else None
    if not isinstance(check, Mapping):
        return False, "NO_CHECK"
    verdict = check.get("verdict")
    if verdict not in OK_VERDICTS:
        return False, f"CHECK_{verdict or 'MISSING'}"
    if verdict == "PASS":
        face = check.get("face")
        cos = face.get("cos") if isinstance(face, Mapping) else None
        if not isinstance(cos, (int, float)) or cos < FACE_ID_MIN:
            return False, "FACE_BELOW_MIN"
    return True, "OK"


def check_view(view_file: Path) -> Tuple[bool, str]:
    """(is a reference, reason) for one view file against its sibling views_provenance.json."""
    view_file = Path(view_file)
    entry = load(view_file.parent).get(view_file.stem)
    if entry is None:
        return False, "NO_PROVENANCE"
    try:
        if entry.get("sha256") != sha256(view_file):
            return False, "SHA_MISMATCH"
    except OSError:
        return False, "UNREADABLE"
    if not is_approved(entry):
        return False, "NOT_APPROVED"
    return identity_ok(entry)


def is_ref_ok(view_file: Path) -> bool:
    return check_view(view_file)[0]


def approve(views_dir: Path, view_id: str, reviewer: str, note: str = "") -> Tuple[bool, str]:
    """Record an explicit approval of ``<views_dir>/<view_id>.png`` (the reviewer has looked at it). Refused for a file that
    changed since it was checked, or whose identity check failed. Returns (written, reason)."""
    views_dir = Path(views_dir)
    path = views_dir / f"{view_id}.png"
    prov = load(views_dir)
    entry = prov.get(view_id)
    if entry is None or not path.is_file():
        return False, "NO_PROVENANCE"
    if entry.get("sha256") != sha256(path):
        return False, "SHA_MISMATCH"
    ok, why = identity_ok(entry)
    if not ok:
        return False, why
    entry["approval"] = " ".join(x for x in (f"{APPROVED_PREFIX} by {reviewer}", note.strip()) if x)
    prov[view_id] = entry
    target = views_dir / PROVENANCE
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(prov, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)
    return True, "OK"
