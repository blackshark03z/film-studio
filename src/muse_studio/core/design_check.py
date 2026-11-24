"""The design predicate shared by the lane producer and AFP intake (A6-H1).

A take is only valid for the design it was sent under. ``render_fingerprint`` is the engine's input digest of a shot;
``design_mark`` says whether a fingerprint still matches the LIVE manifest. The lane producer uses it on outstanding
job-dir entries (``lane_producer.design_marks``); AFP intake uses it, through the CLI below (a child process: AFP never
imports this package in-process), on every RESULT child just before it registers the take.

Deliberately light: standard library only, so the child process starts in well under a second.

    python -m muse_studio.core.design_check <muse_film>      (stdin: JSON list of {slot_id, shot_id, digest})

prints one JSON line: ``{"marks": {slot_id: DESIGN_CHANGED | SHOT_REMOVED}}`` or ``{"error": text}`` (exit 2).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

try:
    from .design_stills import load_design_items, merge_into
except ImportError:  # dual-import fallback (muse_studio dir on sys.path)
    from core.design_stills import load_design_items, merge_into

DESIGN_CHANGED = "DESIGN_CHANGED"
SHOT_REMOVED = "SHOT_REMOVED"
MANIFEST_NAME = "shots_manifest.json"


def _sha256(data: bytes | Path) -> str:
    h = hashlib.sha256()
    if isinstance(data, Path):
        with open(data, "rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
    else:
        h.update(data)
    return h.hexdigest()


def render_fingerprint(shot: Mapping[str, Any], simulate: bool) -> str:
    """Digest of everything that decides what a render of ``shot`` looks like (the engine's own definition)."""
    def file_hash(raw: Any) -> Optional[str]:
        return _sha256(Path(raw)) if raw and Path(raw).is_file() else None

    payload = {name: shot.get(name) for name in ("compiled_prompt", "duration_s", "audio_mode", "dialogue", "speaker")}
    payload.update(
        first_frame=file_hash(shot.get("first_frame_path")),
        extra_refs=[digest for raw in shot.get("extra_refs") or [] if (digest := file_hash(raw))],
        simulate=simulate,
    )
    if shot.get("design_kind"):  # design stills (design_stills.json): the aspect ratio decides the render too
        payload["aspect_ratio"] = shot.get("aspect_ratio")
    return _sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def resolve_paths(film: Path, shot: Mapping[str, Any]) -> Dict[str, Any]:
    """Shallow copy of a manifest/design shot whose non-empty relative image paths are resolved against ``film``."""
    film = Path(film)

    def resolve(raw: Any) -> Any:
        return str(film / raw) if isinstance(raw, str) and raw and not Path(raw).is_absolute() else raw

    out = dict(shot)
    if "first_frame_path" in out:
        out["first_frame_path"] = resolve(out["first_frame_path"])
    if isinstance(out.get("extra_refs"), list):
        out["extra_refs"] = [resolve(r) for r in out["extra_refs"]]
    return out


def load_shots(film: Path) -> Dict[str, Any]:
    """``{shot_id: shot}`` of the live film manifest. Raises ``OSError``/``ValueError``/``KeyError``/``TypeError`` when
    the manifest cannot be read: the caller decides what an unreadable design means.

    The film manifest stores ``first_frame_path`` / ``extra_refs`` relative to the film dir; ``render_fingerprint`` hashes
    a file only if the path resolves, and a bare relative path would resolve against the process cwd. So each shot is a
    shallow copy whose non-empty relative image paths are resolved against ``film``. Absolute and empty/None values are
    left as they are."""
    film = Path(film)

    def resolve(raw: Any) -> Any:
        return str(film / raw) if isinstance(raw, str) and raw and not Path(raw).is_absolute() else raw

    live = json.loads((film / MANIFEST_NAME).read_text(encoding="utf-8"))
    shots: Dict[str, Any] = {}
    for s in live["shots"]:
        shot = dict(s)
        if "first_frame_path" in shot:
            shot["first_frame_path"] = resolve(shot["first_frame_path"])
        if isinstance(shot.get("extra_refs"), list):
            shot["extra_refs"] = [resolve(r) for r in shot["extra_refs"]]
        shots[s["shot_id"]] = shot
    # design stills (anchors / turnarounds / plates sent through the stills lane) are shots of the design too
    design = load_design_items(film)
    for item in design.values():
        item["extra_refs"] = [resolve(r) for r in item["extra_refs"]]
    merge_into(shots, design, str(film))
    return shots


def design_mark(shots: Mapping[str, Any], shot_id: Any, fingerprint: Any) -> Optional[str]:
    """``SHOT_REMOVED`` when the shot is gone from ``shots``, ``DESIGN_CHANGED`` when ``fingerprint`` matches neither
    simulate value of its current render fingerprint, else None (also None when there is no fingerprint to compare)."""
    shot = shots.get(shot_id)
    if shot is None:
        return SHOT_REMOVED
    if fingerprint and fingerprint not in (render_fingerprint(shot, False), render_fingerprint(shot, True)):
        return DESIGN_CHANGED
    return None


# ---------------------------------------------------------------------------------------------------- design lock (D6)
# Same set as lane_producer._OUTSTANDING (a test pins them together); copied so this module stays stdlib-only.
OUTSTANDING_STATUSES = ("PENDING_SEND", "UNCONFIRMED", "EXPIRED_NEEDS_RECONCILE", "RESULT_CORRUPT")
LEDGER_NAME = "unconfirmed_submissions.json"
INELIGIBLE_KEY = "ineligible_reason"
WAVE_IN_FLIGHT = "WAVE_IN_FLIGHT"


class WaveInFlightError(Exception):
    """A design write would change what an outstanding (sent, unresolved) wave slot was sent under."""

    def __init__(self, conflicts: List[Dict[str, Any]]):
        self.conflicts = conflicts
        names = ", ".join(f"{c['shot_id']} (job {c['job']}, {c['status']})" for c in conflicts[:6])
        more = f" +{len(conflicts) - 6} more" if len(conflicts) > 6 else ""
        super().__init__(f"{WAVE_IN_FLIGHT}: this change would re-fingerprint {len(conflicts)} slot(s) of a wave still "
                         f"in flight: {names}{more}. Wait for the wave to settle (reconcile/settle it), or pass the "
                         f"explicit override.")


def outstanding_wave_conflicts(film: Path, new_shots: Mapping[str, Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Outstanding job-dir slots (``film/jobs/*/unconfirmed_submissions.json``) that still match the LIVE design but
    would stop matching ``new_shots`` (``{shot_id: shot}``, image paths resolved; ids absent from it are untouched).

    Read-only. A slot already marked ineligible, or one whose fingerprint no longer matches the live design anyway,
    is not this change's doing and is not reported."""
    film = Path(film)
    jobs = film / "jobs"
    if not jobs.is_dir():
        return []
    try:
        live = load_shots(film)
    except (OSError, ValueError, KeyError, TypeError):
        live = {}
    out: List[Dict[str, Any]] = []
    for ledger in sorted(jobs.glob(f"*/{LEDGER_NAME}")):
        try:
            doc = json.loads(ledger.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for e in (doc.get("entries") if isinstance(doc, dict) else None) or []:
            if not isinstance(e, dict) or e.get("status") not in OUTSTANDING_STATUSES or e.get(INELIGIBLE_KEY):
                continue
            sid, fp = e.get("shot_id"), e.get("fingerprint")
            new = new_shots.get(sid)
            if new is None or not fp:
                continue
            if sid in live and design_mark(live, sid, fp):
                continue  # the live design already differs from what was sent: not caused by this write
            if design_mark({sid: new}, sid, fp):
                out.append({"job": ledger.parent.name, "shot_id": sid, "slot_id": e.get("slot_id"),
                            "status": e.get("status")})
    return out


def check_slots(film: Path, slots: Iterable[Mapping[str, Any]]) -> Dict[str, str]:
    """``{slot_id: mark}`` for every slot (``slot_id``, ``shot_id``, ``digest``) whose design moved. Raises like
    ``load_shots``."""
    shots = load_shots(film)
    marks: Dict[str, str] = {}
    for s in slots:
        mark = design_mark(shots, s.get("shot_id"), s.get("digest"))
        if mark:
            marks[str(s["slot_id"])] = mark
    return marks


def main(argv: Optional[list] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if len(args) != 1:
            raise ValueError("usage: design_check <muse_film>  (slots as JSON on stdin)")
        slots = json.loads(sys.stdin.read())
        if not isinstance(slots, list) or not all(isinstance(s, dict) and "slot_id" in s for s in slots):
            raise ValueError("stdin must be a JSON list of slot objects")
        print(json.dumps({"marks": check_slots(Path(args[0]), slots)}))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"[:200]}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
