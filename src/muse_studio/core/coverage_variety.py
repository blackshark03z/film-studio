"""Coverage variety per scene (``world_rules.coverage_variety_v1``; default OFF, only JSON ``true``).

Ship run 1 creative review (RHYTHM 0 / COMPOSITION 1): one two-shot/OTS pair for ~40 s, the same porch framing five
times, near-identical centred mediums, 83 s with no new setup. Nothing in pre-production measured setup repetition.

Owner rule 2026-11-27 (model judges, code measures): this module only MEASURES, from the planned beats in order, per
scene. Its WARN rows go into the review report, so the existing director round gets them as findings to answer (vary
size or angle, cut to an insert / reaction / cutaway) or to waive with a reason. It adds no round and edits no beat;
findings still open after the last round stay in the report as WARN (the verdict is WARN, never BLOCKED).

A *setup* is (shot size, camera angle, the set of subjects, location). The camera angle is the beat's
``camera_angle`` (empty when the director set none); over-the-shoulder is part of the size.

- COVERAGE_SAME_RUN: >= ``RUN_MIN`` consecutive shots of one setup.
- COVERAGE_SETUP_OVERUSE: one setup used more than ``SETUP_MAX`` times in a scene.
- COVERAGE_TWO_SETUP_EXCHANGE: >= ``EXCHANGE_MIN`` consecutive shots that use only two setups (both at least twice)
  and carry at least two spoken shots (a shot / reverse-shot ping-pong).
- COVERAGE_NO_NEW_SETUP: >= ``NO_NEW_S`` seconds of planned screen time in a row with no setup that is new to the scene.
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Mapping, Sequence, Tuple

FLAG = "coverage_variety_v1"
SAME_RUN = "COVERAGE_SAME_RUN"
SETUP_OVERUSE = "COVERAGE_SETUP_OVERUSE"
TWO_SETUP_EXCHANGE = "COVERAGE_TWO_SETUP_EXCHANGE"
NO_NEW_SETUP = "COVERAGE_NO_NEW_SETUP"
CODES = (SAME_RUN, SETUP_OVERUSE, TWO_SETUP_EXCHANGE, NO_NEW_SETUP)
RUN_MIN = 3
SETUP_MAX = 3
EXCHANGE_MIN = 4
NO_NEW_S = 20.0

_SIZE = {
    "wide establishing shot": "wide", "wide shot": "wide", "medium wide shot": "wide",
    "medium shot": "medium", "medium two-shot": "two-shot",
    "medium close-up": "medium close-up", "close-up": "close-up", "extreme close-up": "extreme close-up",
    "medium close-up over-the-shoulder": "over-the-shoulder", "over-the-shoulder": "over-the-shoulder",
    "insert": "insert",
}

Setup = Tuple[str, str, Tuple[str, ...], str]


def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _size(beat: Mapping[str, Any]) -> str:
    raw = str(beat.get("framing") or "").strip().lower()
    return _SIZE.get(raw, raw or "unknown")


def setup_of(beat: Mapping[str, Any]) -> Setup:
    blk = beat.get("blocking")
    if isinstance(blk, Mapping) and "in_frame" in blk and isinstance(blk.get("in_frame"), (list, tuple)):
        subjects = blk.get("in_frame")
    else:
        subjects = beat.get("characters_present")
    subj_set = {str(s) for s in subjects} if isinstance(subjects, (list, tuple)) else set()
    ots_cid = str(beat.get("ots_shoulder_cid") or "").strip()
    if ots_cid:
        subj_set.add(f"ots:{ots_cid}")
    subj = tuple(sorted(subj_set))
    return (_size(beat), str(beat.get("camera_angle") or "").strip().lower(), subj, str(beat.get("location") or ""))


def label(s: Setup) -> str:
    who = "+".join(x.replace("CHAR_", "").title() for x in s[2]) or "no one"
    ang = f", {s[1]}" if s[1] else ""
    return f"{s[0]}{ang} on {who} at {s[3] or 'unknown location'}"


def _secs(beat: Mapping[str, Any]) -> float:
    """Planned screen time of the beat: source span when present, else beat duration_s / target_duration_s."""
    try:
        if beat.get("source_end_s") is not None and beat.get("source_start_s") is not None:
            d = float(beat.get("source_end_s")) - float(beat.get("source_start_s"))
            if d > 0:
                return d
    except (TypeError, ValueError):
        pass
    for k in ("duration_s", "target_duration_s"):
        raw = beat.get(k)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and float(raw) > 0:
            return float(raw)
    return 0.0


def _speaks(beat: Mapping[str, Any]) -> bool:
    return bool(str(beat.get("dialogue") or "").strip() or str(beat.get("speaker") or "").strip())


def _scene_key(beat: Mapping[str, Any]) -> str:
    return str(beat.get("scene_id") or f"{beat.get('chapter_id')}|{beat.get('location')}")


def _scenes(beats: Sequence[Mapping[str, Any]]) -> List[Tuple[str, List[Mapping[str, Any]]]]:
    """Beats grouped by scene, in order (a scene that comes back later is one group per stretch)."""
    out: List[Tuple[str, List[Mapping[str, Any]]]] = []
    for b in beats:
        k = _scene_key(b)
        if out and out[-1][0] == k:
            out[-1][1].append(b)
        else:
            out.append((k, [b]))
    return out


def _row(code: str, scene: str, anchor: Any, text: str, ref: str) -> Dict[str, Any]:
    tag = hashlib.sha1(f"{scene}|{ref}".encode("utf-8")).hexdigest()[:8]
    return {"class": code, "severity": "WARN", "beat_id": anchor, "text": text, "ref": f"{code}:{tag}"}


def _ids(run: Sequence[Mapping[str, Any]]) -> str:
    ids = [str(b.get("beat_id")) for b in run]
    return f"{ids[0]}..{ids[-1]}" if len(ids) > 4 else ", ".join(ids)


def _secs_of(run: Sequence[Mapping[str, Any]]) -> float:
    return sum(_secs(b) for b in run)


def _same_runs(scene: str, shots: Sequence[Mapping[str, Any]], su: Sequence[Setup]) -> List[Dict[str, Any]]:
    rows, i = [], 0
    while i < len(shots):
        j = i
        while j + 1 < len(shots) and su[j + 1] == su[i]:
            j += 1
        if j - i + 1 >= RUN_MIN:
            run = shots[i:j + 1]
            rows.append(_row(SAME_RUN, scene, run[0].get("beat_id"),
                             f"{len(run)} consecutive shots ({_ids(run)}, {_secs_of(run):.0f} s) repeat one "
                             f"setup: {label(su[i])}", f"{i}"))
        i = j + 1
    return rows


def _overuse(scene: str, shots: Sequence[Mapping[str, Any]], su: Sequence[Setup]) -> List[Dict[str, Any]]:
    rows, seen = [], []
    for s in su:
        if s not in seen:
            seen.append(s)
    for s in seen:
        idx = [i for i, x in enumerate(su) if x == s]
        if len(idx) > SETUP_MAX:
            run = [shots[i] for i in idx]
            rows.append(_row(SETUP_OVERUSE, scene, run[SETUP_MAX].get("beat_id"),
                             f"one setup is used {len(idx)} times in the scene (more than {SETUP_MAX}; beats "
                             f"{', '.join(str(b.get('beat_id')) for b in run)}): {label(s)}", f"{s}"))
    return rows


def _exchanges(scene: str, shots: Sequence[Mapping[str, Any]], su: Sequence[Setup]) -> List[Dict[str, Any]]:
    """Windows of consecutive shots that use exactly two setups (each at least twice) with >= 2 spoken shots."""
    rows, i, n = [], 0, len(shots)
    while i < n:
        pair = {su[i]}
        j = i
        while j + 1 < n and len(pair | {su[j + 1]}) <= 2:
            pair.add(su[j + 1])
            j += 1
        w = su[i:j + 1]
        if len(pair) == 2 and j - i + 1 >= EXCHANGE_MIN and all(w.count(p) >= 2 for p in pair) \
                and sum(1 for b in shots[i:j + 1] if _speaks(b)) >= 2:
            run = shots[i:j + 1]
            a, b = sorted(pair)
            rows.append(_row(TWO_SETUP_EXCHANGE, scene, run[0].get("beat_id"),
                             f"{len(run)} consecutive shots ({_ids(run)}, {_secs_of(run):.0f} s) alternate "
                             f"only two setups: {label(a)} / {label(b)}", f"{i}"))
            i = j + 1
        else:
            i += 1
    return rows


def _no_new(scene: str, shots: Sequence[Mapping[str, Any]], su: Sequence[Setup]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    seen: set = set()
    run: List[Mapping[str, Any]] = []

    def flush() -> None:
        t = _secs_of(run)
        if t >= NO_NEW_S:
            rows.append(_row(NO_NEW_SETUP, scene, run[0].get("beat_id"),
                             f"{t:.0f} s of planned screen time ({_ids(run)}, {len(run)} shots) with no setup new to "
                             "the scene", f"{run[0].get('beat_id')}"))

    for b, s in zip(shots, su):
        if s in seen:
            run.append(b)
            continue
        flush()
        run.clear()
        seen.add(s)
    flush()
    return rows


def review_rows(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """All coverage_variety_v1 rows (empty with the flag off): ``{class, severity, beat_id, text, ref}``, WARN."""
    if not enabled(bible):
        return []
    rows: List[Dict[str, Any]] = []
    for scene, shots in _scenes([b for b in beats if isinstance(b, Mapping)]):
        su = [setup_of(b) for b in shots]
        rows += _same_runs(scene, shots, su) + _overuse(scene, shots, su) + _exchanges(scene, shots, su) \
            + _no_new(scene, shots, su)
    return rows


DIRECTOR_RULES = f"""\
Coverage variety (the creative review of the last run scored RHYTHM 0 / COMPOSITION 1 for repeated setups). The
COVERAGE_* findings are numbers only; the fix is yours, and it must read as a different picture, not a re-labelled one:
- COVERAGE_SAME_RUN / COVERAGE_SETUP_OVERUSE: `set` another `framing` (size) or `camera_angle` on some of the beats,
  or an angle on a different subject; keep what the shot must show.
- COVERAGE_TWO_SETUP_EXCHANGE: break the shot / reverse-shot pair: a reaction or listener shot, an insert of a hand
  or prop the scene already has, a wider two-shot or a different angle at the turn of the exchange.
- COVERAGE_NO_NEW_SETUP: give the stretch one new setup (an insert, a cutaway to the place, a reaction) at the beat
  where the story turns.
- Never change the words. If the repetition is the point of the scene (a held vigil, a locked-off stare), `waive`
  the finding with that reason; a finding left open after the last round is reported as WARN, nothing blocks.
Thresholds: a run of {RUN_MIN}+ shots of one setup; a setup used more than {SETUP_MAX} times in a scene; {EXCHANGE_MIN}+
shots alternating two setups; {NO_NEW_S:g} s with no new setup."""


def task_lines(bible: Mapping[str, Any]) -> List[str]:
    return ["## coverage_variety_v1: setup repetition per scene", "", DIRECTOR_RULES]
