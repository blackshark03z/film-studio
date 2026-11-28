"""Take verdict file (``world_rules.take_verdict_v1``; final craft plan NEXT item 10).

Every kept take reaches the master with a recorded, evidence-backed verdict. One JSON file per take,
``take_verdicts/<shot>.json`` in the project::

    {"version": 1, "shot_id", "take_id" (clip file name), "media_sha256", "cut_span": {"start_s", "end_s"},
     "verdict": "PASS" | "FLAGGED" | "FAIL",
     "evidence": [{"start_s", "end_s", "check", "value", "source", "result": "ok" | "flag" | "fail"}, ...],
     "kept_span": {"start_s", "end_s"} (FLAGGED only), "reviewer", "reviewed_at", "self_review"}

The evidence is measured by the local QC that already ran (``film_qc_engine``: flicker, Faster-Whisper words vs the script
line, take drift) and read from the per-shot QC record; the reviewer may add items of source ``reviewer``. Nothing here
calls a model or the network.

``assemble`` refuses (flag ON) a take with no verdict (MISSING), with a verdict for another clip or another cut span
(STALE), with a malformed file or evidence (INVALID), with FAIL, or FLAGGED without a kept span that covers the span the
master cuts (FLAGGED_NO_SPAN). Every judged cut is capped so the master never stretches it past its reviewed span.

Flag OFF (default): nothing here runs and the assemble path is unchanged.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from . import take_review as _tr

FLAG = "take_verdict_v1"
VERDICT_DIR = "take_verdicts"
VERSION = 1
VERDICTS = ("PASS", "FLAGGED", "FAIL")
RESULTS = ("ok", "flag", "fail")
SPAN_TOL_S = _tr.SPAN_TOL_S
OK_STATUSES = ("PASS", "FLAGGED_KEPT")
FLICKER_LIMIT = 60.0   # the engine's Gate 2/3 rule: max_luma_jump > 60 is a flicker / jump cut
SOURCES = ("film_qc_engine", "film_qc_engine.motion", "faster_whisper", "take_drift", "reviewer")   # local only
_RANK = {"ok": 0, "flag": 1, "fail": 2, "PASS": 0, "FLAGGED": 1, "FAIL": 2}
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def enabled(bible: Any) -> bool:
    """True only for the JSON boolean ``true`` at ``world_rules.take_verdict_v1``."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:   # a JSON integer too large for a float
        return None


def verdict_path(project: Path, shot: str) -> Path:
    return Path(project) / VERDICT_DIR / f"{_SAFE.sub('_', str(shot)) or '_'}.json"


def _path_collisions(project: Path, manifest: Mapping[str, Any]) -> set[str]:
    # Windows also aliases case variants; never replace another shot's verdict.
    names: Dict[str, set[str]] = {}
    for shot in manifest.get("shots", []):
        sid = str(shot.get("shot_id"))
        names.setdefault(verdict_path(project, sid).name.casefold(), set()).add(sid)
    return {sid for group in names.values() if len(group) > 1 for sid in group}


def cut_span(record: Optional[Mapping[str, Any]]) -> Tuple[float, Optional[float]]:
    """``(start, end)`` the master cuts from the clip (the record's trim window); ``end`` None = not recorded."""
    window = _map(_map(_map(record).get("metrics")).get("trim_window"))
    start, end = _num(window.get("trim_in_s")), _num(window.get("trim_out_s"))
    start = 0.0 if start is None else start
    if end is not None and end <= start + _tr.MIN_WINDOW_S:
        return 0.0, None
    return start, end


def _cut_problem(record: Optional[Mapping[str, Any]]) -> str:
    if record is not None and not isinstance(record, Mapping):
        return "the QC record must be an object"
    metrics = _map(record).get("metrics", {})
    window = _map(metrics).get("trim_window", {})
    if not isinstance(metrics, Mapping) or not isinstance(window, Mapping):
        return "the QC metrics and trim window must be objects"
    for key in ("trim_in_s", "trim_out_s"):
        if key in window:
            value = _num(window[key])
            if value is None or value < 0:
                return f"the QC {key} must be a finite nonnegative number"
    return ""


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---- evidence measured by the QC that already ran ------------------------------------------------------------------
def evidence_from_qc(record: Optional[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Timecoded evidence items of one take, read from its QC record (no model is run). Whole-clip measures carry the
    span the master cuts; speech carries the recognised first-to-last word; a drift span carries its own onset to end.
    Empty without a record."""
    rec = _map(record)
    metrics = _map(rec.get("metrics"))
    if not metrics and not rec:
        return []
    start, end = cut_span(rec)
    lo, hi = start, (end if end is not None else start)
    items: List[Dict[str, Any]] = []

    def add(s: float, e: float, check: str, value: Any, source: str, result: str) -> None:
        items.append({"start_s": round(s, 3), "end_s": round(max(s, e), 3), "check": check, "value": value,
                      "source": source, "result": result})

    if isinstance(rec.get("verdict"), str):
        add(lo, hi, "qc_verdict", {"verdict": rec["verdict"], "defects": rec.get("defects_count")},
            "film_qc_engine", "ok" if rec["verdict"] == "PASS" else "fail")
    motion = _map(metrics.get("motion"))
    if motion:
        jump = _num(motion.get("max_luma_jump"))
        flick = bool(motion.get("has_flicker"))
        # the engine records no time for a luminance jump (hand_spike_time_s is a different event): the cut span
        add(lo, hi, "flicker", {"max_luma_jump": jump, "limit": FLICKER_LIMIT, "has_flicker": flick},
            "film_qc_engine.motion", "fail" if flick else "ok")
    dialogue = _map(metrics.get("dialogue_qc"))
    if dialogue:
        ss, se = _num(dialogue.get("speech_start_s")), _num(dialogue.get("speech_end_s"))
        s, e = (ss, se) if ss is not None and se is not None and se >= ss else (lo, hi)
        passed = dialogue.get("passed") is True
        value = {"stt_words": str(dialogue.get("transcript") or "")[:300],
                 "script_line": str(dialogue.get("expected") or "")[:300], "wer": _num(dialogue.get("wer")),
                 "long_pause": bool(dialogue.get("has_long_pause"))}
        add(s, e, "dialogue_stt_vs_script", value, "faster_whisper",
            "fail" if not passed else ("flag" if value["long_pause"] else "ok"))
    drift = metrics.get("take_drift")
    if isinstance(drift, Mapping):
        status = str(drift.get("status") or "")
        why = str(drift.get("unchecked") or "")
        raw_spans = drift.get("spans")
        spans = [x for x in raw_spans if isinstance(x, Mapping)] if isinstance(raw_spans, list) else []
        for sp in spans:
            f, t = _num(sp.get("from_s")), _num(sp.get("to_s"))
            if f is None or t is None:
                continue
            inside = t > start + SPAN_TOL_S and (end is None or f < end - SPAN_TOL_S)
            add(f, t, str(sp.get("code") or "take_drift"),
                {k: sp.get(k) for k in ("planned", "steps", "direction", "drawn", "p50", "kf_p50") if k in sp},
                "take_drift", "fail" if inside else "ok")
        if why or status not in ("PASS", "FAIL"):
            add(lo, hi, "take_drift", {"status": status or "NOT_RUN", "unchecked": why}, "take_drift", "flag")
        elif not spans:
            add(lo, hi, "take_drift", {"status": status}, "take_drift", "ok" if status == "PASS" else "fail")
    return items


def measured_result(items: Iterable[Mapping[str, Any]]) -> str:
    """The worst ``result`` among the measured (non-reviewer) items: ok | flag | fail."""
    worst = "ok"
    for it in items:
        if it.get("source") != "reviewer" and _RANK.get(str(it.get("result")), 0) > _RANK[worst]:
            worst = str(it["result"])
    return worst


def floor_problem(verdict: str, items: Iterable[Mapping[str, Any]], own: Iterable[Mapping[str, Any]]) -> str:
    """Why ``verdict`` is milder than what the QC measured ("" when it is not): a failing check can only be FAIL; a
    flagged one needs FLAGGED or a reviewer item (result ok) matching its check and covering its timecode."""
    items = list(items)
    measured = measured_result(items)
    own = list(own)
    if (measured == "fail" or any(x.get("result") == "fail" for x in own)) and verdict != "FAIL":
        return "the QC measured a failing check: the verdict can only be FAIL (retake the shot)"
    if verdict == "PASS" and any(x.get("result") == "flag" for x in own):
        return "the reviewer flagged this take: record FLAGGED with a kept span"
    if verdict == "PASS" and any(
        flag.get("source") != "reviewer" and flag.get("result") == "flag" and not any(
            x.get("result") == "ok" and x.get("check") == flag["check"]
            and x["start_s"] <= flag["start_s"] + SPAN_TOL_S
            and x["end_s"] >= flag["end_s"] - SPAN_TOL_S
            for x in own)
        for flag in items
    ):
        return ("the QC flagged this take: record FLAGGED with a kept span, or PASS with a reviewer evidence item "
                "(result ok) that clears each flag")
    return ""


def _item_problem(item: Any) -> str:
    if not isinstance(item, Mapping):
        return "an evidence item is not an object"
    s, e = _num(item.get("start_s")), _num(item.get("end_s"))
    if s is None or e is None or s < 0 or e < s:
        return "an evidence item needs a timecode: 0 <= start_s <= end_s"
    check, source = item.get("check"), item.get("source")
    if not isinstance(check, str) or not check.strip():
        return "an evidence item needs a check name"
    if source not in SOURCES:
        return f"an evidence item source must be local QC or the reviewer: {', '.join(SOURCES)}"
    value = item.get("value")
    if value in (None, "", [], {}):
        return "an evidence item needs a measured value"
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        return "an evidence item value must be finite JSON"
    if item.get("result") not in RESULTS:
        return f"an evidence item result must be one of {'/'.join(RESULTS)}"
    return ""


def _span(value: Any) -> Optional[Tuple[float, float]]:
    s, e = _num(_map(value).get("start_s")), _num(_map(value).get("end_s"))
    return (s, e) if s is not None and e is not None and 0 <= s < e else None


def facts_of(clips: Mapping[str, Path], reports: Optional[Mapping[str, Any]], sid: str) -> Dict[str, Any]:
    """What a verdict binds to NOW: clip name + sha256 (None = unreadable) + the span the master cuts."""
    start, end = cut_span((reports or {}).get(sid))
    try:
        sha: Optional[str] = _sha(Path(clips[sid]))
    except OSError:
        sha = None
    return {"shot_id": sid, "take_id": Path(clips[sid]).name, "media_sha256": sha,
            "cut_span": {"start_s": start, "end_s": end}}


# ---- reading and checking ------------------------------------------------------------------------------------------
def _read(path: Path) -> Optional[Dict[str, Any]]:
    """The verdict object; {} without a file; None when the file exists and cannot be used (never overwritten)."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _judge(rec: Mapping[str, Any], facts: Mapping[str, Any], qc: Optional[Mapping[str, Any]]) -> Tuple[str, str]:
    """(status, why) of one stored verdict against the clip and cut span that exist now."""
    problem = _cut_problem(qc)
    if problem:
        return "INVALID", problem
    if facts["media_sha256"] is None:
        return "INVALID", "the kept clip cannot be read"
    if type(rec.get("version")) is not int or rec["version"] != VERSION:
        return "INVALID", "unsupported verdict version"
    if rec.get("shot_id") != facts["shot_id"] or rec.get("take_id") != facts["take_id"]:
        return "STALE", "the verdict is for another shot or take"
    verdict = rec.get("verdict")
    if verdict not in VERDICTS:
        return "INVALID", f"verdict {verdict!r} is not one of {'/'.join(VERDICTS)}"
    if not str(rec.get("reviewer") or "").strip() or len(str(rec.get("reviewer")).split()) != 1:
        return "INVALID", "a verdict needs a reviewer (one token: agent:<name> or human:<id>)"
    evidence = rec.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        return "INVALID", "a verdict needs timecoded evidence"
    for item in evidence:
        problem = _item_problem(item)
        if problem:
            return "INVALID", problem
    if rec.get("media_sha256") != facts["media_sha256"]:
        return "STALE", "the verdict is for another clip (media hash differs): review the current take"
    if _map(rec.get("cut_span")) != facts["cut_span"]:
        return "STALE", "the span the master cuts changed after the review"
    if verdict == "FAIL":
        return "FAIL", "recorded FAIL: retake the shot"
    # a hand-edited file cannot soften what the current QC record measured
    own = [x for x in evidence if x.get("source") == "reviewer"]
    for items in (evidence, evidence_from_qc(qc)):
        problem = floor_problem(verdict, items, own)
        if problem:
            return "INVALID", problem
    if verdict == "PASS":
        return "PASS", ""
    kept = _span(rec.get("kept_span"))
    cut = facts["cut_span"]
    picked = _span(rec.get("trim_window"))
    if picked is not None:   # trim_by_quality_v1: the master cuts the picked window (re-validated at assemble)
        cut = {"start_s": picked[0], "end_s": picked[1]}
    if kept is None:
        return "FLAGGED_NO_SPAN", "a FLAGGED take needs a recorded kept span (start_s < end_s)"
    if cut["end_s"] is None:
        return "FLAGGED_NO_SPAN", "the QC record has no trim window, so a kept span cannot be bound to the cut"
    if kept[0] - SPAN_TOL_S > cut["start_s"] or cut["end_s"] > kept[1] + SPAN_TOL_S:
        return "FLAGGED_NO_SPAN", "the master cuts outside the recorded kept span"
    return "FLAGGED_KEPT", f"kept {kept[0]:.2f}-{kept[1]:.2f}s"


def check(project: Path, manifest: Mapping[str, Any], clips: Mapping[str, Path],
          reports: Optional[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """{shot: {take_id, status, why, ...}} for every kept take, in manifest order (nothing is written)."""
    out: Dict[str, Dict[str, Any]] = {}
    collisions = _path_collisions(project, manifest)
    for shot in manifest.get("shots", []):
        sid = str(shot.get("shot_id"))
        if sid not in clips:
            continue
        facts = facts_of(clips, reports, sid)
        path = verdict_path(project, sid)
        rec = _read(path)
        if sid in collisions:
            status, why = "INVALID", "shot IDs resolve to the same verdict file: use distinct shot IDs"
        elif rec is None:
            status, why = "INVALID", f"{path.name} cannot be read: fix or delete it"
        elif not rec:
            status, why = "MISSING", "no verdict recorded"
        else:
            status, why = _judge(rec, facts, (reports or {}).get(sid))
        out[sid] = {"take_id": facts["take_id"], "verdict_file": str(path), "status": status, "why": why}
        if status == "FLAGGED_KEPT":   # carried in the status so the master cap never rereads the file
            span = _span(rec.get("kept_span"))
            out[sid]["kept_span"] = list(span) if span else None
    return out


def blocking(statuses: Mapping[str, Mapping[str, Any]]) -> List[str]:
    return [sid for sid, row in statuses.items() if row.get("status") not in OK_STATUSES]


def kept_flagged(statuses: Mapping[str, Mapping[str, Any]]) -> Dict[str, Tuple[float, float]]:
    """Shot -> recorded kept span of every FLAGGED_KEPT take, from the statuses that were just checked."""
    out: Dict[str, Tuple[float, float]] = {}
    for sid, row in statuses.items():
        span = row.get("kept_span")
        if row.get("status") == "FLAGGED_KEPT" and isinstance(span, list) and len(span) == 2:
            out[sid] = (float(span[0]), float(span[1]))
    return out


def capped_reports(reports: Optional[Mapping[str, Any]], kept: Mapping[str, Tuple[float, float]]) -> Dict[str, Any]:
    """After the verdict gate, cap every judged cut, including PASS, and any FLAGGED kept span.
    An earlier, tighter cap stays. The input is not changed."""
    out: Dict[str, Any] = dict(reports or {})
    for sid in out.keys() | kept.keys():
        rec = out.get(sid)
        _, end = cut_span(rec)
        hi = kept[sid][1] if sid in kept else end
        if hi is None:
            continue
        if end is not None:
            hi = min(hi, end)
        metrics = dict(_map(_map(rec).get("metrics")))
        window = dict(_map(metrics.get("trim_window")))
        old = _num(window.get("drift_cap_s"))
        window["drift_cap_s"] = hi if old is None else min(old, hi)
        out[sid] = {**_map(rec), "metrics": {**metrics, "trim_window": window}}
    return out


# ---- recording -----------------------------------------------------------------------------------------------------
def _write(path: Path, data: Mapping[str, Any], expected: Optional[bytes]) -> None:
    """Preserve the previous bytes, then publish without overwriting a concurrent file.

    Moving the old file to history before validation closes the preflight/replace race.
    Exclusive hard-link publication also protects a new file arriving during the update.
    """
    backup = None
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        if expected is not None:
            history = path.parent / "history" / path.stem
            history.mkdir(parents=True, exist_ok=True)
            previous = history / f"{uuid.uuid4().hex}.json"
            path.rename(previous)
            backup = previous
            if backup.read_bytes() != expected:
                raise ValueError(f"{path} changed while recording; verdict preserved, review again")
        # link() fails if another writer has created path; replace() would destroy it.
        os.link(tmp, path)
    except (OSError, ValueError) as exc:
        if backup is not None:
            try:
                os.link(backup, path)
            except FileExistsError:
                pass  # Both the concurrent verdict and the previous bytes survive.
            except OSError as restore_exc:
                raise ValueError(f"cannot restore {path}; previous bytes are at {backup}: {restore_exc}") from exc
            else:
                backup.unlink()  # Do not leave history hard-linked to the active, editable file.
        raise ValueError(f"cannot record {path}: {exc}") from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def parse_evidence(text: str) -> Dict[str, Any]:
    """``START-END|check|value|result`` (reviewer evidence, e.g. ``1.2-3.4|lip_sync|mouth matches the line|ok``)."""
    parts = [p.strip() for p in str(text).split("|")]
    if len(parts) != 4:
        raise ValueError(f"evidence {text!r} is not START-END|check|value|result")
    try:
        a, b = parts[0].split("-", 1)
        start, end = float(a), float(b)
    except ValueError as exc:
        raise ValueError(f"evidence {text!r}: START-END must be two numbers (seconds)") from exc
    return {"start_s": start, "end_s": end, "check": parts[1], "value": parts[2], "source": "reviewer",
            "result": parts[3]}


def record(project: Path, manifest: Mapping[str, Any], clips: Mapping[str, Path],
           reports: Optional[Mapping[str, Any]], shot: str, verdict: str, reviewer: str,
           reviewer_evidence: Iterable[Mapping[str, Any]] = (), kept_span: Optional[Tuple[float, float]] = None,
           self_review: bool = False, trim_window: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Write one take's verdict file, bound to the clip and cut span that exist NOW, with the QC evidence measured from
    its record plus the reviewer's own items. ValueError (nothing written) for an unknown shot / verdict, a reviewer that
    is not one token, a verdict milder than the measured evidence (``fail`` can never be recorded milder than FAIL; ``flag``
    needs a reviewer evidence item that resolves it), FLAGGED without a usable kept span, no evidence, an unreadable
    clip, or an existing verdict file that cannot be read. ``trim_window`` (trim_by_quality_v1) is the reviewer's picked
    window, already validated by the caller; it is stored as given."""
    verdict = str(verdict or "").upper()
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {'/'.join(VERDICTS)}, got {verdict!r}")
    reviewer = str(reviewer or "").strip()
    if not reviewer or len(reviewer.split()) != 1:
        raise ValueError("reviewer is one token: agent:<name> or human:<id>")
    if shot not in clips or shot not in {str(s.get("shot_id")) for s in manifest.get("shots", [])}:
        raise ValueError(f"{shot!r} is not a kept take of this film")
    if shot in _path_collisions(project, manifest):
        raise ValueError("shot IDs resolve to the same verdict file: use distinct shot IDs")
    problem = _cut_problem((reports or {}).get(shot))
    if problem:
        raise ValueError(problem)
    facts = facts_of(clips, reports, shot)
    if facts["media_sha256"] is None:
        raise ValueError(f"the kept clip of {shot} cannot be read")
    path = verdict_path(project, shot)
    try:
        expected = path.read_bytes()
    except FileNotFoundError:
        expected = None
    except OSError as exc:
        raise ValueError(f"{path} cannot be read: fix or delete it") from exc
    try:
        old = json.loads(expected) if expected is not None else {}
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"{path} cannot be read: fix or delete it") from exc
    if not isinstance(old, dict):
        raise ValueError(f"{path} cannot be read: fix or delete it")
    own = [dict(x) for x in reviewer_evidence]
    evidence = evidence_from_qc((reports or {}).get(shot)) + own
    if not evidence:
        raise ValueError("no evidence: the shot has no QC record; add reviewer evidence START-END|check|value|result")
    for item in evidence:
        problem = _item_problem(item)
        if problem:
            raise ValueError(problem)
    problem = floor_problem(verdict, evidence, own)
    if problem:
        raise ValueError(problem)
    span: Optional[Dict[str, float]] = None
    if verdict == "FLAGGED":
        if kept_span is None or _span({"start_s": kept_span[0], "end_s": kept_span[1]}) is None:
            raise ValueError("FLAGGED needs a kept span: start_s < end_s")
        span = {"start_s": float(kept_span[0]), "end_s": float(kept_span[1])}
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rec: Dict[str, Any] = {"version": VERSION, "shot_id": shot, **facts, "verdict": verdict, "evidence": evidence,
                           "reviewer": reviewer, "reviewed_at": stamp, "self_review": bool(self_review)}
    if span:
        rec["kept_span"] = span
    if trim_window is not None:
        rec["trim_window"] = dict(trim_window)
    _write(path, rec, expected)
    return rec
