"""Keyframe drift gate (``world_rules.take_drift_gate_v1``, JSON ``true`` only, default OFF).

farmer25_s2 S510: a planned night extreme close-up of hands was drawn as a daytime medium and the self-review
approved it. The keyframe check (``film_pipeline.agentic.kf_check``) now also judges two cheap, model-free facts of
the drawn still against the shot's plan; either one FAILs the keyframe with a reason that the lane's existing redraw
path (``resend`` / autopilot ``_retry_or_cap``, same attempt cap) already handles:

* ``KF_SIZE_DRIFT``  - the largest clear face is ``KF_SIZE_DRIFT_STEPS`` (2) or more rungs of the EWS..ECU ladder away
  from the planned framing. Same ladder, centres and log interpolation as ``muse_studio.core.blocking.size_drift``
  (copied here because this neutral package may not import ``muse_studio``; ``test_take_drift_gate_v1`` pins the parity).
  A shot planned as an insert / hands-only frame has no face to size: a clear face (>= ``INSERT_FACE_MIN_HR`` of the
  frame height) in it is the drift (a person framed at medium instead of the detail).
  One narrow exception, from evidence: face height measures how near a PERSON is, not how wide the FRAME is. In a planned
  wide (``WS``) the face of a character the blocking puts at depth ``front`` may read up to a medium: it trips from
  ``KF_FRONT_WIDE_DRIFT_STEPS`` (2.5) rungs tighter. farmer25_s2, the stills really used: S601 (whole shed in frame, Andre
  in the doorway foreground, 2.33) was a false trip; S519 (planned wide of a pickup on the road, drawn inside the cab,
  3.17, same ``front`` mark) is a real drift and still trips. The rejected first draw of S610__dp_arrival1 (2.07) is in
  the same class. No other framing, no unidentified face and no wider-than-planned case changes; EWS has no sample.
* ``KF_LIGHT_DRIFT`` - the shot plans night (or day) and the frame is clearly daylit (or clearly dark). Features are the
  median luma ``p50`` and the dark-pixel share of a 160 px thumbnail: no network, no model.

Calibration (projects farmer25 / ap1 / s2 / sample / demo, 66 night and 117 day frames, p50 0-255): night frames
0.0-80.2 (95th pct 58.5), day frames 30.9-119.6 (median 74); an overcast morning sits at p50 ~75, far from a night frame,
a sunny frame at 110+. The blue / warm ratio was measured too and does NOT separate them (night 0.55-1.03, day
0.75-0.98: warm practical bulbs and cool daylight both occur in each), so it is reported but never judged. Ambiguous
plans (dusk, evening, dawn, unknown) are not judged. Thresholds below are deliberately conservative: a miss costs
one video send, a false trip costs one still redraw.

Pure and read-only; PIL / numpy are imported lazily and an unreadable image is simply not judged.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

FLAG = "take_drift_gate_v1"   # one flag for the keyframe check (this module) and the take check (take_drift)
VERSION = "take_drift_gate/2"
SIZE_CODE = "KF_SIZE_DRIFT"
LIGHT_CODE = "KF_LIGHT_DRIFT"
CODES = (SIZE_CODE, LIGHT_CODE)
ORIGIN_MODEL = "MODEL"         # the generator broke the instruction
ORIGIN_PIPELINE = "PIPELINE"   # our prompt / gate / trim caused or passed it
ORIGINS = {SIZE_CODE: ORIGIN_MODEL, LIGHT_CODE: ORIGIN_MODEL}   # a keyframe off the plan is the still model's miss

# ---- size -------------------------------------------------------------------------------------------------------------
SIZE_LADDER = ("EWS", "WS", "MWS", "MS", "MCU", "CU", "ECU")
SIZE_HR_CENTRES = (0.03, 0.06, 0.095, 0.15, 0.22, 0.33, 0.50)   # = muse_studio.core.blocking.SIZE_HR_CENTRES
KF_SIZE_DRIFT_STEPS = 2.0                                          # warn-only blocking uses 1.0; the gate needs 2 rungs
INSERT_FACE_MIN_HR = 0.08                                          # a face this tall in a hands / detail frame is a person
KF_FRONT_WIDE_DRIFT_STEPS = 2.5    # planned WS, a front-blocked character's face: a medium (rounds to MS) is the plan
_BARE_STEP = {"TWO": 3.0, "OTS": 3.5}

# ---- light ------------------------------------------------------------------------------------------------------------
THUMB = 160
NIGHT_PLAN_DAYLIT_P50 = 90.0     # night planned: p50 at or above this ... (night frames max 80.2 of 66)
NIGHT_PLAN_DAYLIT_DARK_MAX = 0.15  # ... and at most this share of pixels below DARK_LUMA (night frames have deep shadows)
DAY_PLAN_DARK_P50 = 26.0         # day planned: p50 at or below this ... (day frames min 30.9 of 117)
DAY_PLAN_DARK_MIN = 0.60         # ... and at least this share of pixels below DARK_LUMA
DARK_LUMA = 40.0

_NIGHT_TOD = {"night", "midnight", "late night", "late_night"}
_DAY_TOD = {"day", "daytime", "morning", "noon", "midday", "afternoon", "late morning", "early afternoon"}
_AMBIG_TOD = {"dusk", "evening", "dawn", "sunrise", "sunset", "twilight", "golden hour", "golden_hour", "unknown", ""}
_NIGHT_RE = re.compile(r"\bnight\b|\bmidnight\b|\bmoonlit\b|\bmoonlight\b", re.I)
_DAY_RE = re.compile(r"\bdaylight\b|\bdaytime\b|\bmidday\b|\bnoon\b|\bafternoon\b|\bmorning\b|\bsunny\b|\bsunlit\b|"
                     r"\bin the day\b|\bbroad daylight\b", re.I)
_SCENE_RE = re.compile(r"_(NIGHT|MIDNIGHT|MORNING|DAY|NOON|AFTERNOON)(?:_|$)")


def enabled(bible: Any) -> bool:
    """True only for the JSON boolean ``true`` at ``world_rules.take_drift_gate_v1``."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def params() -> Dict[str, Any]:
    """What a verdict depends on (``params`` of ``kf_check.json`` when the flag is ON)."""
    return {"kf_drift_gate": VERSION, "size_steps": KF_SIZE_DRIFT_STEPS, "insert_face_min_hr": INSERT_FACE_MIN_HR,
            "front_wide_steps": KF_FRONT_WIDE_DRIFT_STEPS,
            "night_plan_daylit_p50": NIGHT_PLAN_DAYLIT_P50, "night_plan_daylit_dark_max": NIGHT_PLAN_DAYLIT_DARK_MAX,
            "day_plan_dark_p50": DAY_PLAN_DARK_P50, "day_plan_dark_min": DAY_PLAN_DARK_MIN}


# ---- size ladder (parity with muse_studio.core.blocking / director_pass.size_class) -------------------------------------
def size_class(framing: Any) -> str:
    f = str(framing or "").lower()
    if not f.strip():
        return "UNKNOWN"
    if "insert" in f or "macro" in f:
        return "INSERT"
    if "over-the-shoulder" in f or "over the shoulder" in f or re.search(r"\bots\b", f):
        return "OTS"
    if "extreme close" in f or re.search(r"\becu\b", f):
        return "ECU"
    if "extreme wide" in f or "extreme long" in f:
        return "EWS"
    if "medium wide" in f or "medium long" in f or "full shot" in f:
        return "MWS"
    if "wide" in f or "establishing" in f or "long shot" in f:
        return "WS"
    if "two-shot" in f or "two shot" in f or "group" in f:
        return "TWO"
    if "medium close" in f or re.search(r"\bmcu\b", f):
        return "MCU"
    if "close" in f:
        return "CU"
    if "medium" in f or "cowboy" in f:
        return "MS"
    return "UNKNOWN"


def planned_step(framing: Any) -> Optional[float]:
    sc = size_class(framing)
    if sc in SIZE_LADDER:
        return float(SIZE_LADDER.index(sc))
    if sc not in _BARE_STEP:
        return None
    q = re.sub(r"over[\s-]the[\s-]shoulder|\bots\b|two[\s-]shot|\bgroup\b", " ", str(framing or "").lower())
    qs = size_class(q)
    if qs == "CU" and not re.search(r"close[\s-]?up|\bcu\b", q):
        qs = "MCU"
    return float(SIZE_LADDER.index(qs)) if qs in SIZE_LADDER and qs != "MS" else _BARE_STEP[sc]


def measured_step(hr: float) -> float:
    lc = [math.log(c) for c in SIZE_HR_CENTRES]
    x = math.log(max(float(hr), 1e-3))
    if x <= lc[1]:
        return (x - lc[0]) / (lc[1] - lc[0])
    for i in range(1, len(lc) - 1):
        if x <= lc[i + 1]:
            return i + (x - lc[i]) / (lc[i + 1] - lc[i])
    n = len(lc) - 1
    return n + (x - lc[n]) / (lc[n] - lc[n - 1])


def is_detail_shot(shot: Mapping[str, Any]) -> bool:
    """A hands / prop / body-part frame: no face is planned in it (insert framing or role, ``blocking.tier`` insert, a
    framing-gate ``INSERT_OR_BODY_PART`` class, a prop insert / state insert)."""
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    gate = shot.get("framing_gate") if isinstance(shot.get("framing_gate"), Mapping) else {}
    stg = shot.get("staging") if isinstance(shot.get("staging"), Mapping) else {}
    return (str(shot.get("shot_role") or "").lower() == "insert" or "insert" in str(shot.get("framing") or "").lower()
            or shot.get("cutaway_type") == "prop_insert" or stg.get("kind") == "state_insert"
            or "macro" in str(shot.get("framing") or "").lower() or blk.get("tier") == "insert"
            or "INSERT_OR_BODY_PART" in (c if isinstance(c := gate.get("classes"), (list, tuple, set)) else ()))


def is_front_blocked(shot: Mapping[str, Any], character_id: Any) -> bool:
    """True when ``blocking.marks[character_id].depth`` is ``front`` (an unidentified face never is)."""
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    marks = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
    mark = marks.get(character_id) if isinstance(character_id, str) else None
    return isinstance(mark, Mapping) and mark.get("depth") == "front"


def size_item(shot: Mapping[str, Any], people: Sequence[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """The ``size_drift`` item for one keyframe, or None when it is not judged (no clear face in a framed shot, unknown
    framing). ``people``: the clear faces (``kf_check._people``), each with the identified character ``id`` when known."""
    faces = [f for f in people if isinstance(f, Mapping) and f.get("hr")]
    framing = shot.get("framing")
    detail = is_detail_shot(shot)
    p = planned_step(framing)
    if detail:
        sc = size_class(framing)
        p = p if p is not None else (float(SIZE_LADDER.index("ECU")) if sc == "INSERT" else None)
        faces = [f for f in faces if float(f["hr"]) >= INSERT_FACE_MIN_HR]
    if p is None or not faces:
        return None
    big = max(faces, key=lambda f: float(f["hr"]))
    hr = float(big["hr"])
    d = measured_step(hr) - p
    rung = SIZE_LADDER[min(len(SIZE_LADDER) - 1, max(0, int(round(measured_step(hr)))))]
    row = {"planned": str(framing or ""), "planned_class": size_class(framing), "measured_class": rung,
           "face_hr": round(hr, 3), "steps": round(d, 2), "direction": "tighter" if d > 0 else "wider"}
    if detail:
        failed = d <= -KF_SIZE_DRIFT_STEPS
    else:
        wide = p == float(SIZE_LADDER.index("WS"))
        front = [wide and is_front_blocked(shot, f.get("id")) for f in faces]
        if d > 0 and wide and is_front_blocked(shot, big.get("id")):
            row["front_wide_steps"] = KF_FRONT_WIDE_DRIFT_STEPS
        # tighter than planned: each face against its own limit, so a near front face never hides another one
        failed = d <= -KF_SIZE_DRIFT_STEPS or any(
            measured_step(float(f["hr"])) - p >= (KF_FRONT_WIDE_DRIFT_STEPS if fr else KF_SIZE_DRIFT_STEPS)
            for f, fr in zip(faces, front))
    if failed:
        return {"status": "FAIL", "reasons": [SIZE_CODE], "origin": ORIGINS[SIZE_CODE], **row}
    return {"status": "PASS", "reasons": [], **row}


# ---- light -------------------------------------------------------------------------------------------------------------
def planned_tod(shot: Mapping[str, Any]) -> Optional[str]:
    """``"night"`` / ``"day"`` the shot plans, else None (dusk, evening, dawn, unknown or contradictory = not judged).
    Order: ``continuity.time_of_day`` (the take-chaining scene fact), ``lighting_mood`` words, the blocking scene id."""
    cont = shot.get("continuity") if isinstance(shot.get("continuity"), Mapping) else {}
    tod = str(cont.get("time_of_day") or shot.get("time_of_day") or "").strip().lower()
    if tod in _NIGHT_TOD:
        return "night"
    if tod in _DAY_TOD:
        return "day"
    if tod in _AMBIG_TOD and tod:
        return None
    mood = str(shot.get("lighting_mood") or "")
    n, d = bool(_NIGHT_RE.search(mood)), bool(_DAY_RE.search(mood))
    if n != d:
        return "night" if n else "day"
    if n and d:
        return None
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    m = _SCENE_RE.search(str(blk.get("scene") or ""))
    if m:
        return "night" if m.group(1) in ("NIGHT", "MIDNIGHT") else "day"
    return None


def frame_stats(image: Path) -> Optional[Dict[str, float]]:
    """``p50`` / ``mean`` luma (0-255), ``dark`` share (< ``DARK_LUMA``) and ``blue_over_red`` of a thumbnail; None when
    the image cannot be read."""
    try:
        import numpy as np
        from PIL import Image
        with Image.open(image) as im:
            im = im.convert("RGB")
            im.thumbnail((THUMB, THUMB))
            a = np.asarray(im, dtype=np.float32)
    except Exception:  # noqa: BLE001 - unreadable / PIL missing: not judged, never a crash
        return None
    y = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    r = float(a[..., 0].mean())
    return {"p50": round(float(np.percentile(y, 50)), 1), "mean": round(float(y.mean()), 1),
            "dark": round(float((y < DARK_LUMA).mean()), 3), "blue_over_red": round(float(a[..., 2].mean()) / r, 2) if r else 0.0}


def light_verdict(planned: Optional[str], st: Mapping[str, float]) -> Optional[str]:
    """``"daylit"`` (night planned, frame clearly lit), ``"dark"`` (day planned, frame clearly night), ``"ok"`` or None."""
    if planned == "night":
        return "daylit" if (st["p50"] >= NIGHT_PLAN_DAYLIT_P50 and st["dark"] <= NIGHT_PLAN_DAYLIT_DARK_MAX) else "ok"
    if planned == "day":
        return "dark" if (st["p50"] <= DAY_PLAN_DARK_P50 and st["dark"] >= DAY_PLAN_DARK_MIN) else "ok"
    return None


def light_item(shot: Mapping[str, Any], image: Path) -> Optional[Dict[str, Any]]:
    planned = planned_tod(shot)
    if planned is None:
        return None
    st = frame_stats(Path(image))
    if st is None:
        return None
    v = light_verdict(planned, st)
    row = {"planned": planned, **st}
    if v in ("daylit", "dark"):
        return {"status": "FAIL", "reasons": [LIGHT_CODE], "origin": ORIGINS[LIGHT_CODE], "drawn": "day" if v == "daylit" else "night", **row}
    return {"status": "PASS", "reasons": [], **row}


# ---- result ------------------------------------------------------------------------------------------------------------
def apply(shot: Mapping[str, Any], image: Path, people: Sequence[Mapping[str, Any]], result: Dict[str, Any]
          ) -> Dict[str, Any]:
    """``result`` of ``judge_kf`` plus the two drift items. A FAILing item turns the verdict into FAIL and adds its reason;
    a passing or unjudged item never changes the verdict (it cannot lift a NOT_RUN to PASS)."""
    items = dict(result.get("items") or {})
    reasons = list(result.get("reasons") or [])
    failed = False
    named = result.get("faces") or []   # the identity of each clear face, in the order of ``people`` (``judge_kf``)
    if len(named) == len(people):
        people = [{**f, "id": n.get("id")} for f, n in zip(people, named)]
    for key, item in (("size_drift", size_item(shot, people)), ("light", light_item(shot, image))):
        if item is None:
            continue
        items[key] = item
        if item["status"] == "FAIL":
            failed = True
            reasons += [r for r in item["reasons"] if r not in reasons]
    out = {**result, "items": items, "reasons": reasons}
    if failed:
        out["verdict"] = "FAIL"
    return out


def correction_text(result: Mapping[str, Any]) -> List[str]:
    """English sentences that fix the drift reasons of ``result`` when appended to the still prompt."""
    items = result.get("items") or {}
    parts: List[str] = []
    size = items.get("size_drift") or {}
    if SIZE_CODE in (size.get("reasons") or []):
        planned = size.get("planned") or "the planned framing"
        parts.append(f"Frame exactly as planned: {planned}. The subject must fill the frame the way a {planned} does, "
                     f"not a {size.get('direction') or 'different'} shot.")
    light = items.get("light") or {}
    if LIGHT_CODE in (light.get("reasons") or []):
        if light.get("planned") == "night":
            parts.append("It is night: dark ambient light, deep shadows, only the practical light sources lit, no "
                         "daylight, no bright sky.")
        else:
            parts.append("It is daytime: natural daylight, bright ambient light, visible sky or window light, no night "
                         "darkness.")
    return parts


def summary(results: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """The ``drift_gate`` block of ``kf_check.json``: which shots tripped which code."""
    size = sorted({str(r.get("shot_id")) for r in results if SIZE_CODE in (r.get("reasons") or [])})
    light = sorted({str(r.get("shot_id")) for r in results if LIGHT_CODE in (r.get("reasons") or [])})
    return {"flag": FLAG, "version": VERSION, "size_drift": size, "light_drift": light, "origins": dict(ORIGINS)}
