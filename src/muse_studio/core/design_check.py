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
import os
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


_FILE_SHA256_CACHE: Dict[tuple, str] = {}
_FILE_SHA256_CACHE_MAX = 2048


def _fast_head_tail_sig(p: Path, size: int) -> str:
    b = hashlib.blake2b(digest_size=8)
    with open(p, "rb") as fh:
        b.update(fh.read(4096))
        if size > 4096:
            fh.seek(max(0, size - 4096))
            b.update(fh.read(4096))
    return b.hexdigest()


def _sha256(data: bytes | Path) -> str:
    if isinstance(data, Path):
        ck = None
        try:
            st = data.stat()
            ck = (
                os.path.normcase(os.path.abspath(data)),
                int(st.st_size),
                int(st.st_mtime_ns),
                _fast_head_tail_sig(data, int(st.st_size)),
            )
            if ck in _FILE_SHA256_CACHE:
                return _FILE_SHA256_CACHE[ck]
        except OSError:
            ck = None
        h = hashlib.sha256()
        with open(data, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        digest = h.hexdigest()
        if ck is not None:
            if len(_FILE_SHA256_CACHE) >= _FILE_SHA256_CACHE_MAX:
                _FILE_SHA256_CACHE.clear()
            _FILE_SHA256_CACHE[ck] = digest
        return digest
    h = hashlib.sha256()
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


def _in_film_existing(root: Path, candidate: Path) -> Optional[str]:
    """Return lexical abspath of ``candidate`` iff it is an existing file inside ``root`` (checked both lexically
    and after resolving symlinks/junctions so a junction inside ``root`` cannot escape to an external file)."""
    c = Path(os.path.abspath(candidate))
    if not (c.is_relative_to(root) and c.is_file()):
        return None
    try:
        if not c.resolve().is_relative_to(root.resolve()):
            return None
    except OSError:
        return None
    return str(c)


def resolve_in_film_path(film: Path, raw: Any) -> Any:
    """Resolve one image path ``raw`` strictly inside ``film`` (CWD-independent for both film-relative paths and
    legacy prefix-relative paths such as ``proj/assets/KF.png`` or ``projects/proj/assets/KF.png``).

    Never resolves a relative path to an existing file outside ``film`` (neither ``../outside.png`` nor a same-named
    file in caller cwd): an escaping relative path maps to ``None`` so ``render_fingerprint`` never hashes it.
    """
    if not (isinstance(raw, str) and raw):
        return raw
    p = Path(raw)
    if p.is_absolute():
        return raw
    root = Path(os.path.abspath(film))
    direct = _in_film_existing(root, root / p)
    if direct is not None:
        return direct
    parts = p.parts
    root_parts = root.parts
    norm = (lambda t: tuple(s.lower() for s in t)) if os.name == "nt" else (lambda t: t)
    for k in range(min(len(parts) - 1, len(root_parts)), 0, -1):
        if norm(parts[:k]) == norm(root_parts[-k:]):
            hit = _in_film_existing(root, root / Path(*parts[k:]))
            if hit is not None:
                return hit
    candidate = Path(os.path.abspath(root / p))
    if not candidate.is_relative_to(root):
        return None
    try:
        if not candidate.resolve().is_relative_to(root.resolve()):
            return None
    except OSError:
        return None
    return str(candidate)


def resolve_paths(film: Path, shot: Mapping[str, Any]) -> Dict[str, Any]:
    """Shallow copy of a manifest/design shot whose non-empty relative image paths are resolved strictly inside
    ``film`` (independently per path, CWD-independent for legacy prefix-relative paths, blocking outside escapes)."""
    film = Path(film)
    out = dict(shot)
    if "first_frame_path" in out:
        out["first_frame_path"] = resolve_in_film_path(film, out["first_frame_path"])
    if isinstance(out.get("extra_refs"), list):
        out["extra_refs"] = [resolve_in_film_path(film, r) for r in out["extra_refs"]]
    return out


def load_shots(film: Path) -> Dict[str, Any]:
    """``{shot_id: shot}`` of the live film manifest. Raises ``OSError``/``ValueError``/``KeyError``/``TypeError`` when
    the manifest cannot be read: the caller decides what an unreadable design means.

    Relative image paths resolve strictly inside ``film`` via ``resolve_paths`` so lane batches, job-dir freezing,
    QC, promotion, and assemble share one canonical view regardless of caller cwd."""
    film = Path(film)
    live = json.loads((film / MANIFEST_NAME).read_text(encoding="utf-8"))
    shots: Dict[str, Any] = {}
    for s in live["shots"]:
        shots[s["shot_id"]] = resolve_paths(film, s)
    # design stills (anchors / turnarounds / plates sent through the stills lane) are shots of the design too
    design = load_design_items(film)
    for item in design.values():
        item["extra_refs"] = [resolve_in_film_path(film, r) for r in item["extra_refs"]]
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
# The film ledger (AFP's single-writer file) is where intake settles an attempt; a job-dir entry that stayed
# UNCONFIRMED is settled once its film-ledger attempt left the blocking set. Pinned to AFP's lane_ledger by a test.
FILM_LEDGER_NAME = "film_send_ledger.json"
BLOCKING_STATUSES = OUTSTANDING_STATUSES + ("AMBIGUOUS",)
WAVE_IN_FLIGHT = "WAVE_IN_FLIGHT"


class WaveInFlightError(Exception):
    """A design write would change what an outstanding (sent, unresolved) wave slot was sent under."""

    def __init__(self, conflicts: List[Dict[str, Any]]):
        self.conflicts = conflicts
        names = ", ".join(f"{c['shot_id']} (job {c['job']}, {c['status']}{', removed' if c.get('removed') else ''})"
                          for c in conflicts[:6])
        more = f" +{len(conflicts) - 6} more" if len(conflicts) > 6 else ""
        super().__init__(f"{WAVE_IN_FLIGHT}: this change would re-fingerprint or remove {len(conflicts)} slot(s) of a "
                         f"wave still in flight: {names}{more}. Wait for the wave to settle (reconcile/settle it), or "
                         f"pass the explicit override.")


def _film_attempt_status(film: Path) -> Dict[tuple, str]:
    """``{(batch_id, slot_id, request_id): status}`` of the film ledger's attempts. Read-only; an absent or unreadable
    ledger gives ``{}`` (the job-dir ledger then decides alone, the conservative side)."""
    try:
        doc = json.loads((film / FILM_LEDGER_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: Dict[tuple, str] = {}
    for entry in (doc.get("entries") if isinstance(doc, dict) else None) or []:
        for a in (entry.get("attempts") if isinstance(entry, dict) else None) or []:
            if isinstance(a, dict):
                out[(a.get("batch_id"), a.get("slot_id"), a.get("request_id"))] = str(a.get("status") or "")
    return out


def outstanding_wave_conflicts(film: Path, new_shots: Mapping[str, Mapping[str, Any]],
                               *, complete: bool = False) -> List[Dict[str, Any]]:
    """Outstanding job-dir slots (``film/jobs/*/unconfirmed_submissions.json``) that still match the LIVE design but
    would stop matching ``new_shots`` (``{shot_id: shot}``, image paths resolved).

    ``complete=True``: ``new_shots`` is the whole new manifest, so a live MANIFEST shot absent from it is being removed
    and counts as a conflict too (design items such as anchors are not manifest shots and are never "removed" here).
    Otherwise ids absent from ``new_shots`` are untouched.

    A slot is outstanding only while BOTH ledgers say so: the job-dir entry is in an outstanding status and the film
    ledger (where reconcile/intake settle it) does not show its attempt settled. Read-only. A slot already marked
    ineligible, or one whose fingerprint no longer matches the live design anyway, is not this change's doing."""
    film = Path(film)
    jobs = film / "jobs"
    if not jobs.is_dir():
        return []
    try:
        live = load_shots(film)
    except (OSError, ValueError, KeyError, TypeError):
        live = {}
    try:
        manifest_ids = {s.get("shot_id") for s in json.loads((film / MANIFEST_NAME).read_text(encoding="utf-8"))["shots"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        manifest_ids = set()
    film_status = _film_attempt_status(film)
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
            if not fp:
                continue
            settled = film_status.get((e.get("batch_id") or ledger.parent.name, e.get("slot_id"), e.get("request_id")))
            if settled and settled not in BLOCKING_STATUSES:
                continue  # reconcile/intake already settled it in the film ledger
            new = new_shots.get(sid)
            if new is None:
                if complete and sid in manifest_ids and sid in live and not design_mark(live, sid, fp):
                    out.append({"job": ledger.parent.name, "shot_id": sid, "slot_id": e.get("slot_id"),
                                "status": e.get("status"), "removed": True})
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
