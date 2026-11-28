"""Take review at master time (``world_rules.take_drift_gate_v1``; final craft plan NOW item 7).

A take whose drift was not really judged (reference lost under a PASS, too few kept samples, an unreadable clip, a gate
that did not run), that carries no take-drift record, whose record comes from an older analysis version, or whose kept
span is not the span that was judged must not reach the master on a warning. The master is held until a reviewer watches
the KEPT span and records a verdict in ``TAKE_DRIFT_REVIEW.json``:

* PASS settles the shot; RETAKE holds it (send the shot again, with the correction, and audit the new take).
* A verdict is bound to the clip's sha256 and the kept span (with ``gap_g4_v1`` ON also to the G4 judging version):
  when any of them changes it is STALE.
* PENDING (no verdict), STALE, INVALID (unknown word, no evidence or reviewer, unreadable clip or file) and RETAKE all
  hold the master. A take the gate judged and failed is not listed here: the QC already rejects it.

Flag OFF (default): nothing here runs and the assemble path is unchanged.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

FLAG = "take_drift_gate_v1"
VERDICT_FILE = "TAKE_DRIFT_REVIEW.json"
VERDICTS = ("PASS", "RETAKE")
SPAN_TOL_S = 0.011      # the record's trim window is rounded to 2 decimals, the judged window is not
MIN_WINDOW_S = 0.5      # same rule as the master assembler: a window this short falls back to the whole clip
VERSION = 1
_VERDICT_KEYS = ("verdict", "evidence", "reviewer", "reviewed_at", "self_review")
_BOUND_KEYS = ("clip_sha256", "trim_in_s", "trim_out_s")


def _bound_keys(facts: Mapping[str, Any]) -> Tuple[str, ...]:
    return (_BOUND_KEYS + (("review_scope",) if facts.get("review_scope") else ())
            + (("gap_g4_review",) if facts.get("gap_g4_review") else ()))


def enabled(bible: Any) -> bool:
    """True only for the JSON boolean ``true`` at ``world_rules.take_drift_gate_v1``."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    from studio_face.design_exempt import gap_g4_enabled
    return (isinstance(rules, Mapping) and rules.get(FLAG) is True) or gap_g4_enabled(bible)


def _map(value: Any) -> Mapping[str, Any]:
    """``value`` when it is a mapping, else an empty one (an odd record never crashes the gate; it just holds)."""
    return value if isinstance(value, Mapping) else {}


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def kept_span(record: Optional[Mapping[str, Any]]) -> Tuple[float, Optional[float]]:
    """``(start, end)`` of the span the master cuts from the clip, from the record's trim window. ``end`` None = no end
    is recorded (the master then runs to the planned duration or the end of the clip)."""
    window = _map(_map(_map(record).get("metrics")).get("trim_window"))
    start, end = _num(window.get("trim_in_s")), _num(window.get("trim_out_s"))
    start = 0.0 if start is None else start
    if end is None:
        return start, None
    if end <= start + MIN_WINDOW_S:
        return 0.0, None
    return start, end


def hold_reason(record: Optional[Mapping[str, Any]], g4: bool = False) -> str:
    """Why this kept take needs a recorded verdict; "" when the take-drift gate really judged its kept span.
    ``g4`` (project ``gap_g4_v1`` ON): a record judged before G4 (no absolute-size / profile evidence) is not current."""
    from studio_face import take_drift
    face = _map(_map(_map(record).get("metrics")).get("face_identity"))
    if g4 and face.get("characters") and face.get("gap_g4_v1") is not True:
        return "face identity was judged before gap_g4_v1 (no profile/size evidence): run qc-audit again"
    if g4 and face.get("characters"):
        from studio_face.face_identity import G4_JUDGE_VERSION
        if face.get("gap_g4_version") != G4_JUDGE_VERSION:
            return (f"face identity was judged by G4 version {face.get('gap_g4_version')!r}, current is "
                    f"{G4_JUDGE_VERSION}: run qc-audit again")
    if face.get("gap_g4_v1") is True and face.get("review_required") is True:
        return "; ".join(face.get("warnings") or ["UNVERIFIED_PROFILE: human identity review required"])
    drift = _map(_map(record).get("metrics")).get("take_drift")
    if not isinstance(drift, Mapping):
        return "no take-drift record: run qc-audit with the flag on"
    why = str(drift.get("unchecked") or take_drift.unchecked_reason(drift))
    if why:
        return why
    if drift.get("status") not in ("PASS", "FAIL"):
        return f"take-drift status {drift.get('status')!r} is not a verdict: run qc-audit again"
    if g4 and drift.get("version") not in (take_drift.G4_VERSION, take_drift.G4_CRAFT_VERSION):
        return (f"judged by take-drift version {drift.get('version')!r} before gap_g4_v1 (no absolute size check): "
                "run qc-audit again")
    if drift.get("version") not in (take_drift.ANALYSIS_VERSION, take_drift.CRAFT_VERSION,
                                    take_drift.G4_VERSION, take_drift.G4_CRAFT_VERSION):
        return (f"judged by take-drift version {drift.get('version')!r}, current is {take_drift.ANALYSIS_VERSION}: "
                "run qc-audit again")
    start, end = kept_span(record)
    judged = drift.get("window")
    lo, hi = ((_num(judged[0]), _num(judged[1])) if isinstance(judged, (list, tuple)) and len(judged) == 2
              else (None, None))
    if end is None or lo is None or hi is None or lo - SPAN_TOL_S > start or end > hi + SPAN_TOL_S:
        return "the kept span is not the span that was judged"
    return ""


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _g4(project: Path) -> bool:
    from studio_face.face_identity import gap_g4_for_project
    return gap_g4_for_project(Path(project))


def held_takes(manifest: Mapping[str, Any], clips: Mapping[str, Path],
               reports: Optional[Mapping[str, Any]], g4: bool = False) -> Dict[str, Dict[str, Any]]:
    """Shot id -> facts of every kept take that needs a verdict, in manifest order. ``clip_sha256`` None = unreadable."""
    out: Dict[str, Dict[str, Any]] = {}
    for shot in manifest.get("shots", []):
        sid = str(shot.get("shot_id"))
        if sid not in clips:
            continue
        record = (reports or {}).get(sid)
        reason = hold_reason(record, g4=g4)
        if not reason:
            continue
        start, end = kept_span(record)
        try:
            sha: Optional[str] = _sha(Path(clips[sid]))
        except OSError:
            sha = None
        out[sid] = {"reason": reason, "clip": str(clips[sid]), "clip_sha256": sha, "trim_in_s": start,
                    "trim_out_s": end}
        face = _map(_map(_map(record).get("metrics")).get("face_identity"))
        if face.get("gap_g4_v1") is True and face.get("review_required") is True:
            out[sid]["review_scope"] = "profile_identity"
        if g4:   # a verdict recorded before (or under an older) G4 requirement does not settle the take
            from studio_face.face_identity import G4_JUDGE_VERSION
            out[sid]["gap_g4_review"] = G4_JUDGE_VERSION
    return out


def _read(path: Path) -> Optional[Dict[str, Any]]:
    """The recorded shots; {} without a file, None when the file exists and cannot be used (never overwritten)."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    shots = data.get("shots") if isinstance(data, dict) else None
    if not isinstance(shots, dict) or any(not isinstance(row, dict) for row in shots.values()):
        return None   # a row that is not an object is corrupt: build must not overwrite it
    return shots


def check(project: Path, manifest: Mapping[str, Any], clips: Mapping[str, Path],
          reports: Optional[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """{shot: facts + "status" + "why"} for every kept take that needs a verdict (nothing is written)."""
    recorded = _read(Path(project) / VERDICT_FILE)
    out: Dict[str, Dict[str, Any]] = {}
    for sid, facts in held_takes(manifest, clips, reports, g4=_g4(project)).items():
        rec = (recorded or {}).get(sid)
        rec = rec if isinstance(rec, dict) else {}
        verdict = str(rec.get("verdict") or "").upper()
        if recorded is None:
            status, why = "INVALID", f"{VERDICT_FILE} cannot be read: fix or delete it"
        elif facts["clip_sha256"] is None:
            status, why = "INVALID", "the kept clip cannot be read"
        elif not verdict:
            status, why = (("STALE", "stale verdict (the clip or the kept span changed)") if rec.get("stale_verdict")
                           else ("PENDING", "no verdict recorded"))
        elif verdict not in VERDICTS:
            status, why = "INVALID", f"verdict {rec.get('verdict')!r} is not one of {'/'.join(VERDICTS)}"
        elif not str(rec.get("evidence") or "").strip() or not str(rec.get("reviewer") or "").strip():
            status, why = "INVALID", "a verdict needs evidence (clip + timecode) and a reviewer"
        elif facts.get("gap_g4_review") and rec.get("gap_g4_review") != facts["gap_g4_review"]:
            status, why = "STALE", f"reviewed before the {facts['gap_g4_review']} requirement: review again"
        elif any(rec.get(k) != facts[k] for k in _bound_keys(facts)):
            status, why = "STALE", "the clip or the kept span changed after the review"
        elif facts.get("review_scope") and (not str(rec.get("reviewer")).startswith("human:") or rec.get("self_review")):
            status, why = "INVALID", "profile identity requires a human reviewer"
        else:
            status, why = verdict, str(rec.get("evidence"))[:120]
        out[sid] = {**facts, "status": status, "why": why}
    return out


def blocking(statuses: Mapping[str, Mapping[str, Any]]) -> List[str]:
    return [sid for sid, row in statuses.items() if row.get("status") != "PASS"]


def capped_reports(reports: Optional[Mapping[str, Any]], kept: Iterable[str]) -> Dict[str, Any]:
    """The QC records handed to the master: a kept take is never stretched (voice-over) past the span that was judged
    or reviewed (its kept span: the gate holds every take whose kept span is not covered), whatever the record's trim
    window came from (engine or promote-take pin). The input is not changed."""
    out: Dict[str, Any] = dict(reports or {})
    for sid in kept:
        rec = out.get(sid)
        if rec is None:
            continue
        # a reviewed take with an odd record reaches the master: hand it a well-formed one (the assembler reads
        # metrics.trim_window as mappings)
        metrics = dict(_map(_map(rec).get("metrics")))
        window = dict(_map(metrics.get("trim_window")))
        end = kept_span(rec)[1]   # no end recorded: the reviewed span runs to the clip's end
        if end is not None:
            old = _num(window.get("drift_cap_s"))
            window["drift_cap_s"] = end if old is None else min(old, end)
        out[sid] = {**_map(rec), "metrics": {**metrics, "trim_window": window}}
    return out


def build(project: Path, manifest: Mapping[str, Any], clips: Mapping[str, Path],
          reports: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """(Re)write the facts of the held takes. A verdict survives while the clip and the kept span are the ones it
    reviewed, else it moves to ``stale_verdict``. Entries of other shots are left alone. ValueError (nothing written)
    when the existing file cannot be read."""
    project = Path(project)
    path = project / VERDICT_FILE
    old = _read(path)
    if old is None:
        raise ValueError(f"{path} cannot be read: fix or delete it")
    shots: Dict[str, Any] = dict(old)
    for sid, facts in held_takes(manifest, clips, reports, g4=_g4(project)).items():
        prev = old.get(sid) if isinstance(old.get(sid), dict) else {}
        rec: Dict[str, Any] = {**facts, "verdict": "", "evidence": "", "reviewer": ""}
        if prev.get("verdict"):
            keep = {k: prev.get(k) for k in _VERDICT_KEYS}
            if all(prev.get(k) == facts[k] for k in _bound_keys(facts)):
                rec.update(keep)
            else:
                rec["stale_verdict"] = keep
        elif prev.get("stale_verdict"):
            rec["stale_verdict"] = prev["stale_verdict"]
        shots[sid] = rec
    data = {"version": VERSION, "shots": shots}
    _write(path, data)
    return data


def _write(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def record(project: Path, manifest: Mapping[str, Any], clips: Mapping[str, Path],
           reports: Optional[Mapping[str, Any]], shot: str, verdict: str, evidence: str, reviewer: str,
           self_review: bool = False) -> Dict[str, Any]:
    """Write one shot's verdict, bound to the clip and kept span that exist NOW. ValueError for an unknown verdict, empty
    evidence, a reviewer that is not one token, a shot that is not held, or an unreadable clip or file."""
    verdict = str(verdict or "").upper()
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {'/'.join(VERDICTS)}, got {verdict!r}")
    if not str(evidence or "").strip():
        raise ValueError("evidence is required (clip + timecode of what is seen in the kept span)")
    if not str(reviewer or "").strip() or len(str(reviewer).split()) != 1:
        raise ValueError("reviewer is one token: agent:<name> or human:<id>")
    held = held_takes(manifest, clips, reports, g4=_g4(project))
    if shot not in held:
        raise ValueError(f"{shot!r} is not held for review; held: {', '.join(held) or 'none'}")
    if held[shot]["clip_sha256"] is None:
        raise ValueError(f"the kept clip of {shot} cannot be read")
    if held[shot].get("review_scope") and (not str(reviewer).startswith("human:") or self_review):
        raise ValueError("profile identity requires a human reviewer")
    data = build(project, manifest, clips, reports)
    rec = data["shots"][shot]
    rec.pop("stale_verdict", None)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rec.update(verdict=verdict, evidence=str(evidence).strip(), reviewer=str(reviewer).strip(), reviewed_at=stamp,
               self_review=bool(self_review))
    _write(Path(project) / VERDICT_FILE, data)
    return rec
