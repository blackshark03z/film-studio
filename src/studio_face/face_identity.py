"""Take identity gate: does the face in a generated take still look like the character's anchor portrait?

The keyframe check (``kf_check``) only sees the first frame. Video models drift afterwards (farmer25: lead face
similarity to the anchor fell to 0.28-0.35 mid-take while every histogram check passed), so the QC engine calls this
module for every take of a shot that lists a character with an anchor portrait.

* Sample the clip every ``STEP_S`` seconds, detect faces (YuNet), embed them (SFace, 128-d, same models as
  ``autoqc``, loaded by ``studio_face.backend``), name each face by its best match among the shot's expected characters, keep the largest face per
  character (the best-matching face among those of comparable size) and record its cosine to the anchor references
  and to the shot keyframe.
* ``judge_face_track`` is pure (numbers in, verdict out): DEFECT when the similarity stays under ``FACE_ID_MIN`` for
  ``DRIFT_RUN_S`` after the face matched once, or when the median over the face frames is under ``FACE_ID_MIN``. A drift
  that only starts at or after the needed duration (``needed_s``, the trim-out) is not a defect: it is reported as a
  ``suggested_trim_out_s``.
* No face / no models / no anchors is ``NOT_RUN`` with a reason, never a silent PASS.

Everything that reads files or runs a model takes injectable ``frames_fn`` / ``faces_fn`` so tests need no models.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
from functools import lru_cache
from pathlib import Path
from statistics import median
from typing import Any, Callable

from studio_face.characters import (
    REF_MIN_SCORE, REF_PACK_GATE_SUFFIX, is_cast, lead_character, ref_pack_enabled, ref_pack_gate_files, shot_lead, view_stem,
)
from studio_face.design_exempt import UNVERIFIED_BY_DESIGN, UNVERIFIED_PROFILE, gap_g4_enabled, unverified_by_design

FACE_ID_MIN = 0.45        # similarity under this = not the character (same person ~0.70, different people ~0.40)
DRIFT_RUN_S = 1.0         # ... for at least this long after the face matched once
STEP_S = 0.5              # sampling step
OTHER_ID_MIN = 0.30       # supporting (non-lead) characters: looser, they are small/profile/looking down in most takes
FACE_MIN_SCORE = 0.7      # YuNet score of a take face
FACE_MIN_HEIGHT = 0.05    # take faces smaller than this share of the frame height are background (wall portraits)
MIN_FACE_FRAMES = 2       # fewer face frames than this is NOT_RUN (no basis for a verdict)
SIZE_TIE = 0.5            # faces at least this share of the character's largest face compete for that character
CONT_DIST = 1.5           # a face continues a track when its centre moved less than this x the larger face height ...
CONT_H_RATIO = 0.5        # ... and its height is at least this share of the larger one
MAX_MISS = 1              # consecutive samples a track may lose its face before it is re-associated by similarity
SIM_DECIMALS = 4          # similarities are rounded to this many decimals BEFORE judging, so a stored result re-judges the same

SMALL_FACE_HR = 0.12      # a drift judged on faces this small (median height / frame height) is not reliable evidence ...
SMALL_FACE_KF_COS = 0.70  # ... when the shot keyframe itself matches the anchor at least this well (frame 0 is the character)
# WP1 item 1 (keyframe preflight only, not the take gate): a keyframe lead face under SMALL_FACE_HR whose identity cosine
# is at least this is not WEAK for size alone. agy farmer 3-min run: 9 medium / two-shot keyframes at cos 0.51-0.76 and
# face height 6.6-11.6% were refused for size (+17 min). Same person ~0.70, different people ~0.40: 0.55 keeps a 0.10
# margin over FACE_ID_MIN. The OFF_IDENTITY check (FACE_ID_MIN) is unchanged.
KF_SMALL_FACE_WAIVE_COS = 0.55

PASS, REJECT, NOT_RUN, NOT_APPLICABLE = "PASS", "REJECT", "NOT_RUN", "NOT_APPLICABLE"
ADVISORY = "ADVISORY"                 # T2: a lead_face_required-false lead track whose miss is recorded, not judged
LEAD_NOT_REQUIRED = "NOT_REQUIRED"    # T2: the record's lead_gate when the lead is marked lead_face_required: false
INCONCLUSIVE = "INCONCLUSIVE_SMALL_FACE"   # not a PASS and not a REJECT: the agent checks identity visually
DEFECT_CODE = "FACE_IDENTITY_DRIFT"
# part of the shot's ``face_gate`` block, hence of the QC cache key: bump on any judging change
# .4: characters the shot's opening_state puts back-to-camera / face down / edge-cropped are UNVERIFIED_BY_DESIGN (never
#     PASS, never REJECT); a shot led by a second character is judged on that character as its lead
GATE_VERSION = "2026-11-25.4"
PROFILE_YAW = 0.5  # yaw_ratio's existing landmark definition of a profile
# G4 judging version: part of the face_gate block (QC cache key) and stamped into every G4 result, so a record judged
# by older G4 logic is re-audited. .2: frontal samples keep their own verdict (profile scores cannot outvote them)
G4_JUDGE_VERSION = "gap_g4_v1.2"
G4_SUFFIX = "+" + G4_JUDGE_VERSION
PROFILE_VIEWS = ("profile", "profile_left", "profile_right", "three_quarter", "three_quarter_left", "three_quarter_right")

# SO3 identity verdict (world_rules.identity_verdict_v1 JSON true, routed by the caller; default OFF). Conservative by
# construction (v1.2, after the G-ID replay of v1.1 accepted two drift positives): faces are named and scored against the
# PORTRAIT refs only, exactly as the old gate, so the old verdict is reproduced; the old rules (median floor, DRIFT_RUN_S
# run) then run again on the QUALITY samples only (a face the models can measure). A take may PASS only when the quality
# evidence is clean; an old REJECT becomes PASS only when its rejecting evidence came from low-quality samples alone.
# Too few quality samples is IDENTITY_INCONCLUSIVE: held, never a PASS, released only by a signed judge verdict. Signed,
# out-of-lineage stills are measured as confidence only (``still_median``): they never change a verdict. No similarity
# floor changes (FACE_ID_MIN / OTHER_ID_MIN stay).
IDV1_VERSION = "identity_v1.4"   # v1.4: lift floor added; stored results of any other version are re-held
IDV1_SUFFIX = "+" + IDV1_VERSION
CHAIN_EDGES_KEY = "_chain_edges"   # still_candidates key of every chain link of the manifest (not a character id)
IDENTITY_INCONCLUSIVE = "IDENTITY_INCONCLUSIVE"
QUALITY_MIN_SCORE = 0.80        # YuNet score of a quality sample (detector floor FACE_MIN_SCORE is 0.70)
QUALITY_MIN_HR = SMALL_FACE_HR  # face height / frame height: smaller faces are not reliable identity evidence
QUALITY_MIN_SHARPNESS = 15.0    # variance of the Laplacian of the face crop scaled to 112 px high (heavy blur under it)
QUALITY_MIN_SAMPLES = 3         # fewer quality samples in the kept window = IDENTITY_INCONCLUSIVE
QUALITY_RUN_SAMPLES = 3         # consecutive quality samples under the floor = drift
LIFT_MIN_QUALITY_SAMPLES = 5    # an old REJECT lifts to PASS only on this many quality samples (S035: 3 lifted a drift)
STILL_MIN_COS = 0.50            # = agentic.kf_check.LEAD_ID_MIN: a still is measured only above the still bar
SHARPNESS_ROWS = 112            # face crop height the sharpness is measured at

PARAMS = {"face_id_min": FACE_ID_MIN, "other_id_min": OTHER_ID_MIN, "drift_run_s": DRIFT_RUN_S, "step_s": STEP_S, "face_min_score": FACE_MIN_SCORE,
          "face_min_height": FACE_MIN_HEIGHT, "min_face_frames": MIN_FACE_FRAMES, "size_tie": SIZE_TIE,
          "cont_dist": CONT_DIST, "cont_h_ratio": CONT_H_RATIO, "max_miss": MAX_MISS,
          "small_face_hr": SMALL_FACE_HR, "small_face_kf_cos": SMALL_FACE_KF_COS}

Sample = tuple[float, "float | None", "float | None"]   # (time s, cosine to anchor, cosine to keyframe or None)


# ------------------------------------------------------------------------------------------------ pure judgement
def _stats(values: list[float]) -> dict[str, Any]:
    return {"min": round(min(values), 3), "median": round(float(median(values)), 3)} if values else {"min": None, "median": None}


def _rounded(samples: list[Sample]) -> list[Sample]:
    """The samples exactly as they are stored: judging these (initially and on every rejudge) gives one verdict."""
    r = lambda v: None if v is None else round(float(v), SIM_DECIMALS)   # noqa: E731
    return [(round(float(t), 3), r(a), r(k)) for t, a, k in samples]


def drift_start(samples: list[Sample], *, min_sim: float = FACE_ID_MIN, run_s: float = DRIFT_RUN_S,
                step_s: float = STEP_S, matched0: bool = False) -> float | None:
    """Start time of the first run of CONSECUTIVE face frames under ``min_sim`` covering ``run_s`` that follows a
    matched frame (one at or above ``min_sim``). A frame without a face (or a time gap above one step) breaks the run:
    the run is made of low samples only, never of the time between them. ``matched0``: a matched frame already
    happened before ``samples`` (e.g. before the kept window), so a low run at the very start of ``samples`` counts."""
    matched = matched0
    start: float | None = None
    prev_t: float | None = None
    for t, sim, _ in samples:
        if sim is None:
            start = None
            continue
        if sim >= min_sim:
            matched, start = True, None
            prev_t = t
            continue
        if not matched:
            prev_t = t
            continue
        if start is None or prev_t is None or t - prev_t > step_s + 1e-9:
            start = t
        prev_t = t
        if t - start + step_s >= run_s - 1e-9:
            return start
    return None


def _small_face(heights: list[list[Any]] | None, kf_anchor_cos: float | None, win: list[Sample],
                needed_s: float | None, min_sim: float = FACE_ID_MIN) -> float | None:
    """Median face height ratio of the DRIFTING samples (similarity below ``min_sim``) of the judged window when it is
    small (< SMALL_FACE_HR) and the keyframe matches the anchor (>= SMALL_FACE_KF_COS); else None. Only the drifting
    samples count: a close-up of a different face after a long wide shot must stay a REJECT. Results stored without
    heights keep REJECT."""
    if not heights or kf_anchor_cos is None or float(kf_anchor_cos) < SMALL_FACE_KF_COS:
        return None
    seen = {s[0] for s in win if s[1] is not None and s[1] < min_sim and (needed_s is None or s[0] < needed_s - 1e-9)}
    hs = [float(h) for t, h in heights if h is not None and round(float(t), 3) in seen]
    if len(hs) < MIN_FACE_FRAMES:
        return None
    med = float(median(hs))
    return round(med, 3) if med < SMALL_FACE_HR else None


def judge_face_track(samples: list[Sample], *, needed_s: float | None = None, from_s: float | None = None,
                     min_sim: float = FACE_ID_MIN, run_s: float = DRIFT_RUN_S, step_s: float = STEP_S,
                     heights: list[list[Any]] | None = None, kf_anchor_cos: float | None = None) -> dict[str, Any]:
    """Verdict of one character's track over the used window ``[from_s, needed_s)`` of the take (the engine's
    trim-in / trim-out; None = open end). A drift that starts at or after ``needed_s`` is a ``suggested_trim_out_s``;
    one that starts before it is a REJECT. Samples are judged as rounded to ``SIM_DECIMALS``."""
    samples = _rounded(samples)
    out: dict[str, Any] = {"min_sim": min_sim, "samples": [[t, a, k] for t, a, k in samples]}
    if heights:
        out["heights"] = [[round(float(t), 3), None if h is None else round(float(h), 4)] for t, h in heights]
    win = [s for s in samples if (from_s is None or s[0] >= from_s - 1e-9)]
    face = [s for s in win if s[1] is not None]
    out.update(frames=len(win), face_frames=len(face), window_from_s=None if from_s is None else round(float(from_s), 2))
    if len(face) < MIN_FACE_FRAMES:
        return {**out, "status": NOT_RUN, "reason": "NO_FACE" if not face else "TOO_FEW_FACE_FRAMES", **_stats([]),
                "first_below_s": None, "kf_min": None, "kf_median": None}
    sims = [float(s[1]) for s in face]
    kfs = [float(s[2]) for s in face if s[2] is not None]
    below = next((s[0] for s in face if s[1] < min_sim), None)
    out.update(_stats(sims), first_below_s=None if below is None else round(below, 2),
               kf_min=round(min(kfs), 3) if kfs else None, kf_median=round(float(median(kfs)), 3) if kfs else None)

    # a match before the kept window (trim_in) still counts as "matched": the low run inside the window is the drift
    seeded = from_s is not None and any(s[1] is not None and s[1] >= min_sim and s[0] < from_s - 1e-9 for s in samples)

    def drift(sub: list[Sample]) -> tuple[float | None, bool]:
        fs = [float(s[1]) for s in sub if s[1] is not None]
        low_median = len(fs) >= MIN_FACE_FRAMES and float(median(fs)) < min_sim
        return drift_start(sub, min_sim=min_sim, run_s=run_s, step_s=step_s, matched0=seeded), low_median

    start_all, med_all = drift(win)
    if start_all is None and not med_all:
        return {**out, "status": PASS, "reason": ""}
    if needed_s is not None and start_all is not None and start_all >= needed_s - 1e-9:
        used = [s for s in win if s[0] < needed_s - 1e-9]
        start_used, med_used = drift(used)
        if start_used is None and not med_used:
            return {**out, "status": PASS, "reason": "DRIFT_AFTER_NEEDED", "drift_start_s": round(start_all, 2),
                    "suggested_trim_out_s": round(start_all, 2)}
    why = ("median_below_min" if med_all and start_all is None else "run_below_min")
    small = _small_face(heights, kf_anchor_cos, win, needed_s, min_sim)
    if small is not None:
        return {**out, "status": INCONCLUSIVE, "reason": f"small_face_{why}", "median_face_hr": small,
                "drift_start_s": None if start_all is None else round(start_all, 2)}
    return {**out, "status": REJECT, "reason": why, "drift_start_s": None if start_all is None else round(start_all, 2)}


def quality_ok(q: list[Any] | tuple[Any, ...] | None, yaw_free: bool) -> bool:
    """Is quality row ``[t, score, hr, sharpness, yaw, ...]`` a face the models can measure? Yaw is ignored when the
    character has profile / three-quarter references (``yaw_free``); an unknown value is never quality."""
    if not q or len(q) < 5:
        return False
    _t, score, hr, sharp, yaw = q[:5]
    return (score is not None and float(score) >= QUALITY_MIN_SCORE and hr is not None and float(hr) >= QUALITY_MIN_HR
            and sharp is not None and float(sharp) >= QUALITY_MIN_SHARPNESS
            and (yaw_free or (yaw is not None and abs(float(yaw)) < PROFILE_YAW)))


def _quality_run(good: list[Sample], min_sim: float) -> float | None:
    """Start of the first run of ``QUALITY_RUN_SAMPLES`` consecutive quality samples under ``min_sim``."""
    n, start = 0, None
    for t, a, _k in good:
        if a is not None and float(a) < min_sim:
            start = t if n == 0 else start
            n += 1
            if n >= QUALITY_RUN_SAMPLES:
                return start
        else:
            n = 0
    return None


def judge_identity_track(samples: list[Sample], quality: list[list[Any]] | None, *, needed_s: float | None = None,
                         from_s: float | None = None, min_sim: float = FACE_ID_MIN, yaw_free: bool = False,
                         heights: list[list[Any]] | None = None, kf_anchor_cos: float | None = None) -> dict[str, Any]:
    """identity_v1 verdict of one track over the kept window ``[from_s, needed_s)``. ``samples`` are the portrait
    scores (as the old gate). Conservative by construction:

    1. the old verdict (``judge_face_track`` on all samples) is kept in ``old_status`` / ``old_reason``; NOT_RUN stays;
    2. under ``QUALITY_MIN_SAMPLES`` quality samples in the kept window -> IDENTITY_INCONCLUSIVE;
    3. the old rules run again on the quality samples only (median floor, ``DRIFT_RUN_S`` run, trim hint), plus a run of
       ``QUALITY_RUN_SAMPLES`` consecutive low quality samples: any hit -> REJECT, as today;
    4. an old small-face INCONCLUSIVE stays held (IDENTITY_INCONCLUSIVE); an old REJECT with fewer than
       ``LIFT_MIN_QUALITY_SAMPLES`` quality samples stays held too; else PASS. An old REJECT reaching PASS here had its
       rejecting evidence in low-quality samples only.
    PASS set within {old PASS} + {old REJECT with >= LIFT_MIN_QUALITY_SAMPLES quality samples clean under the old
    rules}."""
    old = judge_face_track(samples, needed_s=needed_s, from_s=from_s, min_sim=min_sim, heights=heights,
                           kf_anchor_cos=kf_anchor_cos)
    samples = _rounded(samples)
    qrows = [list(q) for q in quality or [] if q]
    qby = {round(float(q[0]), 3): q for q in qrows}
    drop = ("status", "reason", "drift_start_s", "suggested_trim_out_s", "median_face_hr")
    out: dict[str, Any] = {**{k: v for k, v in old.items() if k not in drop}, "identity_v1": True,
                           "yaw_free": bool(yaw_free), "quality": qrows, "old_status": old["status"],
                           "old_reason": old.get("reason", "")}
    if old["status"] == NOT_RUN:
        return {**out, "status": NOT_RUN, "reason": old.get("reason", ""), "quality_samples": 0}
    q_all = [s for s in samples if s[1] is not None and quality_ok(qby.get(s[0]), yaw_free)]
    win_q = [s for s in q_all if from_s is None or s[0] >= from_s - 1e-9]
    used_q = [s for s in win_q if needed_s is None or s[0] < needed_s - 1e-9]
    qs = _stats([float(s[1]) for s in used_q])
    still = [float(qby[s[0]][6]) for s in used_q if len(qby[s[0]]) > 6 and qby[s[0]][6] is not None]
    out.update(quality_samples=len(used_q), quality_median=qs["median"], quality_min=qs["min"],
               still_median=round(float(median(still)), 3) if still else None)
    if len(used_q) < QUALITY_MIN_SAMPLES:
        return {**out, "status": IDENTITY_INCONCLUSIVE, "reason": "too_few_quality_samples"}
    # the old rules run twice, no small-face downgrade, and either REJECT is a REJECT:
    # (a) on the quality samples alone (a matched low-quality sample never lifts the median);
    # (b) on the full sequence where only a LOW non-quality sample is masked (it breaks a run, as a frame without a face
    #     does) and a matched sample of any quality still seeds "matched" as today.
    masked = [s if s[1] is None or float(s[1]) >= min_sim or quality_ok(qby.get(s[0]), yaw_free) else (s[0], None, s[2])
              for s in samples]
    qjs = [judge_face_track(q_all, needed_s=needed_s, from_s=from_s, min_sim=min_sim),
           judge_face_track(masked, needed_s=needed_s, from_s=from_s, min_sim=min_sim)]
    qrun = _quality_run(win_q, min_sim)
    for qj in qjs:
        if qj["status"] == REJECT:
            return {**out, "status": REJECT, "reason": f"quality_{qj['reason']}", "drift_start_s": qj.get("drift_start_s")}
    if float(median([float(s[1]) for s in used_q])) < min_sim:   # unrounded: 0.4498 is under 0.45
        return {**out, "status": REJECT, "reason": "quality_median_below_min", "drift_start_s": None}
    if qrun is not None and (needed_s is None or qrun < needed_s - 1e-9):
        return {**out, "status": REJECT, "reason": "quality_run_below_min", "drift_start_s": round(qrun, 2)}
    if old["status"] not in (PASS, REJECT):   # old small-face hold: never promoted to PASS here, the judge decides
        return {**out, "status": IDENTITY_INCONCLUSIVE, "reason": f"old_{old['status'].lower()}"}
    if old["status"] == REJECT and len(used_q) < LIFT_MIN_QUALITY_SAMPLES:   # too thin to overrule an old REJECT
        return {**out, "status": IDENTITY_INCONCLUSIVE, "reason": "lift_too_few_quality_samples"}
    trims = [t for t in (old.get("suggested_trim_out_s") if old["status"] == PASS else None,
                         *(qj.get("suggested_trim_out_s") for qj in qjs), None if qrun is None else round(qrun, 2))
             if t is not None]
    res = {**out, "status": PASS,
           "reason": ("" if old["status"] == PASS else "OLD_EVIDENCE_LOW_QUALITY_ONLY") if not trims else "DRIFT_AFTER_NEEDED"}
    if trims:
        res["suggested_trim_out_s"] = res["drift_start_s"] = min(trims)
    return res


def inconclusive_message(result: dict[str, Any]) -> str:
    """The ``DEFECT_IDENTITY_INCONCLUSIVE`` line of an identity_v1 IDENTITY_INCONCLUSIVE result."""
    chars = result.get("characters") or {}
    who = ", ".join(f"{c} ({(chars.get(c) or {}).get('quality_samples', 0)} quality samples)"
                    for c in result.get("identity_inconclusive_characters") or []) or "unknown"
    return (f"DEFECT_IDENTITY_INCONCLUSIVE: identity not measurable for {who}; at least {QUALITY_MIN_SAMPLES} quality "
            f"face samples are needed in the kept window. Held: only a signed judge verdict on the kept window releases it.")


def _drift_face_hr(r: dict[str, Any], from_s: float | None, needed_s: float | None) -> float | None:
    """Median face height ratio of the samples of track result ``r`` below its threshold inside the judged window;
    None when the track kept no heights."""
    hs = {round(float(t), 3): h for t, h in r.get("heights") or []}
    vals = [float(hs[round(float(t), 3)]) for t, a, _k in r.get("samples") or []
            if a is not None and float(a) < float(r["min_sim"]) and hs.get(round(float(t), 3)) is not None
            and (from_s is None or float(t) >= from_s - 1e-9) and (needed_s is None or float(t) < needed_s - 1e-9)]
    return round(float(median(vals)), 4) if vals else None


def _large_off_identity_run(r: dict[str, Any], from_s: float | None, needed_s: float | None, *,
                            run_s: float = DRIFT_RUN_S, step_s: float = STEP_S) -> tuple[float, float] | None:
    """``(start_s, median_hr)`` of the first run of CONSECUTIVE samples of track result ``r`` inside the judged window
    whose face is below the track's threshold AND large enough to judge (>= ``SMALL_FACE_HR``), covering ``run_s``
    with at least ``MIN_FACE_FRAMES`` samples; None when there is none. A sample with no face, an unknown height, a
    matching face, a small face or a time gap above one step breaks the run. This window is judged on its own: a long
    stretch of small faces elsewhere in the take does not dilute it (Codex T2b H1)."""
    hs = {round(float(t), 3): h for t, h in r.get("heights") or []}
    min_sim = float(r["min_sim"])
    start: float | None = None
    prev: float | None = None
    run_h: list[float] = []
    for t, a, _k in r.get("samples") or []:
        t = float(t)
        if from_s is not None and t < from_s - 1e-9:
            continue
        if needed_s is not None and t >= needed_s - 1e-9:
            break
        h = hs.get(round(t, 3))
        if a is None or float(a) >= min_sim or h is None or float(h) < SMALL_FACE_HR:
            start, prev, run_h = None, t, []
            continue
        if start is None or prev is None or t - prev > step_s + 1e-9:
            start, run_h = t, []
        run_h.append(float(h))
        prev = t
        if len(run_h) >= MIN_FACE_FRAMES and t - start + step_s >= run_s - 1e-9:
            return round(start, 2), round(float(median(run_h)), 4)
    return None


def judge_take(tracks: dict[str, list[Sample]], *, needed_s: float | None = None, from_s: float | None = None,
               lead: str | None = None, kf_cos: dict[str, float | None] | None = None,
               heights: dict[str, list[list[Any]]] | None = None,
               advisory: list[str] | tuple[str, ...] | None = None,
               unverified: dict[str, str] | None = None, gap_g4_v1: bool = False,
               profiles: dict[str, list[list[Any]]] | None = None, identity_v1: bool = False,
               quality: dict[str, list[list[Any]]] | None = None,
               yaw_free: dict[str, bool] | None = None) -> dict[str, Any]:
    """Verdict over every gated character. REJECT when any track REJECTs; PASS when at least one is judged and none
    REJECTs; NOT_RUN when no track could be judged. ``kf_cos``: similarity of the shot keyframe to the anchor
    (informational: a keyframe that is already off identity means the shot needs a new keyframe, not another take).

    ``advisory`` (T2: lead marked ``lead_face_required: false``): such a track only REJECTs on a judgeable wrong face:
    any sustained run (``DRIFT_RUN_S``) of off-identity faces >= ``SMALL_FACE_HR`` inside the window, judged on its own
    before any downgrade; or a REJECT whose drifting faces have a median height >= ``SMALL_FACE_HR`` or unknown size.
    Any other non-PASS outcome becomes ``ADVISORY`` (kept in the record with ``advisory_status``, not counted).
    Nothing else judged -> NOT_APPLICABLE.

    ``unverified`` (``{character id: reason}``, from the shot's ``opening_state``, see ``design_exempt``): such a
    character's track is ``UNVERIFIED_BY_DESIGN`` whatever its samples say (its face is back-to-camera, down or cut by
    the frame edge): never PASS and never REJECT, the measured status is kept as ``judged_status``. Nothing else judged
    -> the take is ``UNVERIFIED_BY_DESIGN`` with the reasons.

    ``identity_v1`` (SO3, the caller routes it): every track is judged by ``judge_identity_track`` on its ``quality``
    rows; it replaces the G4 profile routing when both are on (profile / three-quarter refs are already in the anchor
    set and make the track ``yaw_free``). A track with too few quality samples makes the take IDENTITY_INCONCLUSIVE."""
    per = {cid: judge_face_track(s, needed_s=needed_s, from_s=from_s,
                                 min_sim=FACE_ID_MIN if lead is None or cid == lead else OTHER_ID_MIN,
                                 heights=(heights or {}).get(cid), kf_anchor_cos=(kf_cos or {}).get(cid))
           for cid, s in tracks.items()}
    old_per = per   # identity_v1: the old gate's per-track verdicts (G4's when both are on), for the advisory floor
    if identity_v1 is True:
        per = {cid: judge_identity_track(s, (quality or {}).get(cid), needed_s=needed_s, from_s=from_s,
                                         min_sim=FACE_ID_MIN if lead is None or cid == lead else OTHER_ID_MIN,
                                         yaw_free=bool((yaw_free or {}).get(cid)), heights=(heights or {}).get(cid),
                                         kf_anchor_cos=(kf_cos or {}).get(cid))
               for cid, s in tracks.items()}
        if gap_g4_v1 is True:   # both ON: the G4 verdict is the old verdict; identity_v1 never lifts it to PASS
            old_per = dict(old_per)
            for cid, s in tracks.items():
                g4 = judge_profile_track(s, needed_s=needed_s, from_s=from_s,
                                         min_sim=FACE_ID_MIN if lead is None or cid == lead else OTHER_ID_MIN,
                                         heights=(heights or {}).get(cid), kf_anchor_cos=(kf_cos or {}).get(cid),
                                         profiles=(profiles or {}).get(cid, []))
                old_per[cid] = g4
                r = per[cid]
                r["g4_status"] = g4["status"]
                if r["status"] != REJECT and g4["status"] == REJECT:   # a G4 REJECT is never held nor lifted
                    if r["status"] != PASS:
                        r["judged_status"] = r["status"]
                    r["status"], r["reason"] = REJECT, f"g4_{g4.get('reason') or 'reject'}"
                    r["drift_start_s"] = g4.get("drift_start_s")
                    r.pop("suggested_trim_out_s", None)
                elif r["status"] == PASS and g4["status"] not in (PASS, NOT_RUN):
                    r["status"], r["reason"] = IDENTITY_INCONCLUSIVE, f"old_g4_{str(g4['status']).lower()}"
                    r.pop("suggested_trim_out_s", None)
    elif gap_g4_v1 is True:
        per = {cid: judge_profile_track(s, needed_s=needed_s, from_s=from_s,
                                       min_sim=FACE_ID_MIN if lead is None or cid == lead else OTHER_ID_MIN,
                                       heights=(heights or {}).get(cid), kf_anchor_cos=(kf_cos or {}).get(cid),
                                       profiles=(profiles or {}).get(cid, [])) for cid, s in tracks.items()}
    ubd = {str(c): str(why) for c, why in (unverified or {}).items() if str(c) in per}
    if gap_g4_v1 is True:
        ubd = {c: why for c, why in ubd.items() if per[c]["status"] != REJECT and not per[c].get("unverified_profile")}
    for cid, why in ubd.items():
        per[cid]["judged_status"], per[cid]["status"] = per[cid]["status"], UNVERIFIED_BY_DESIGN
        per[cid]["unverified_reason"] = why
    adv = sorted({str(c) for c in advisory or [] if str(c) not in ubd})
    for cid in adv:
        r = per.get(cid)
        if r is None or r["status"] in (PASS, UNVERIFIED_PROFILE):
            continue
        run = _large_off_identity_run(r, from_s, needed_s)
        hr = _drift_face_hr(r, from_s, needed_s) if r["status"] == REJECT else None
        hit = run is not None or (r["status"] == REJECT and (hr is None or hr >= SMALL_FACE_HR))
        o = old_per.get(cid) if identity_v1 is True else None
        if not hit and o is not None and o["status"] not in (PASS, UNVERIFIED_PROFILE):
            # identity_v1 never lifts the old advisory REJECT (a judgeable wrong face) to ADVISORY: a new REJECT stays
            # REJECT on the old evidence, any other new outcome is held (IDENTITY_INCONCLUSIVE), never counted as passed
            orun = _large_off_identity_run(o, from_s, needed_s)
            ohr = _drift_face_hr(o, from_s, needed_s) if o["status"] == REJECT else None
            if orun is not None or (o["status"] == REJECT and (ohr is None or ohr >= SMALL_FACE_HR)):
                r["old_advisory_reject"] = "LARGE_FACE_OFF_IDENTITY"
                if r["status"] != REJECT:
                    r["judged_status"], r["status"] = r["status"], IDENTITY_INCONCLUSIVE
                    r["reason"] = "old_advisory_large_face_off_identity"
                    r.pop("suggested_trim_out_s", None)
                    continue
                hit, run, hr = True, orun, ohr
        if hit:
            r["advisory_reject"] = "LARGE_FACE_OFF_IDENTITY"   # a judgeable wrong face: still a REJECT
            if run is not None:
                r["large_face_run_s"], r["large_face_run_hr"] = run
            if r["status"] != REJECT:
                r["judged_status"], r["status"] = r["status"], REJECT
            continue
        r["advisory_status"], r["status"] = r["status"], ADVISORY
        if hr is not None:
            r["median_face_hr"] = hr
    bad = [c for c, r in per.items() if r["status"] == REJECT]
    inc = [c for c, r in per.items() if r["status"] == INCONCLUSIVE]
    idinc = [c for c, r in per.items() if r["status"] == IDENTITY_INCONCLUSIVE]
    ok = [c for c, r in per.items() if r["status"] == PASS]
    advised = [c for c, r in per.items() if r["status"] == ADVISORY]
    profile_unverified = [c for c, r in per.items() if r.get("unverified_profile")]
    status = (REJECT if bad else UNVERIFIED_PROFILE if profile_unverified else IDENTITY_INCONCLUSIVE if idinc
              else INCONCLUSIVE if inc else UNVERIFIED_BY_DESIGN if ubd else PASS if ok
              else NOT_APPLICABLE if advised else NOT_RUN)
    res: dict[str, Any] = {"status": status, "params": PARAMS, "lead": lead, "characters": per,
                           "reject_characters": bad}
    if identity_v1 is True:
        res["identity_v1"] = True
        res["identity_version"] = IDV1_VERSION
        if idinc:
            res["identity_inconclusive_characters"] = idinc
    if gap_g4_v1 is True:
        res["gap_g4_v1"] = True
        res["gap_g4_version"] = G4_JUDGE_VERSION
        if profile_unverified:
            res["warnings"] = [f"UNVERIFIED_PROFILE: {c}: profile/small face has no matching view reference" for c in profile_unverified]
            res["review_required"] = True
    if ubd:
        res["unverified_by_design"] = ubd
        if status == UNVERIFIED_BY_DESIGN:   # the other characters' tracks stay in ``characters``
            res["reason"] = "; ".join(f"{c}: {w}" for c, w in sorted(ubd.items()))
    if adv:
        res["advisory_characters"] = adv
        if lead in adv:
            res["lead_face_required"] = False
            res["lead_gate"] = LEAD_NOT_REQUIRED
    if advised:
        res["advised_characters"] = advised
        if status == NOT_APPLICABLE:
            res["reason"] = "LEAD_FACE_NOT_REQUIRED"
    if inc:
        res["inconclusive_characters"] = inc
    if kf_cos:
        res["keyframe_anchor_cos"] = {k: (None if v is None else round(float(v), SIM_DECIMALS)) for k, v in kf_cos.items()}
    if status == NOT_RUN:
        res["reason"] = next((r["reason"] for r in per.values()), "NO_TRACKS")
    trims = [r["suggested_trim_out_s"] for r in per.values() if r.get("suggested_trim_out_s") is not None]
    if trims and status != REJECT:
        res["suggested_trim_out_s"] = min(trims)
    return res


def rejudge(result: dict[str, Any], *, needed_s: float | None, from_s: float | None = None) -> dict[str, Any]:
    """Judge again from the samples kept in ``result`` over the take's used window (``trim_in`` .. ``trim_out``)."""
    chars = result.get("characters") or {}
    tracks = {cid: [(float(t), a, k) for t, a, k in r.get("samples") or []] for cid, r in chars.items()}
    heights = {cid: r["heights"] for cid, r in chars.items() if r.get("heights")}
    out = judge_take(tracks, needed_s=needed_s, from_s=from_s, lead=result.get("lead"),
                     kf_cos=result.get("keyframe_anchor_cos"), heights=heights,
                     advisory=result.get("advisory_characters"), unverified=result.get("unverified_by_design"),
                     gap_g4_v1=result.get("gap_g4_v1") is True,
                     profiles={cid: r.get("profile_samples", []) for cid, r in chars.items()},
                     identity_v1=result.get("identity_v1") is True,
                     quality={cid: r.get("quality") or [] for cid, r in chars.items()},
                     yaw_free={cid: r.get("yaw_free") is True for cid, r in chars.items()})
    stale = result.get("stale_identity_version") or (
        result.get("identity_version") if result.get("identity_version") != IDV1_VERSION else None)
    if result.get("identity_v1") is True and stale and out["status"] != REJECT:
        # its samples may hold scores of another reference set (v1.1 scored against stills): held, never a PASS; the
        # mark is sticky, so re-judging a held result again never releases it
        held = sorted(out.get("characters") or {})
        for cid in held:
            r = out["characters"][cid]
            if r.get("status") != REJECT:
                r["judged_status"], r["status"], r["reason"] = r.get("status"), IDENTITY_INCONCLUSIVE, "stale_identity_version"
        out.update(status=IDENTITY_INCONCLUSIVE, reason="STALE_IDENTITY_VERSION", identity_inconclusive_characters=held,
                   stale_identity_version=stale)
        out.pop("suggested_trim_out_s", None)
    out["from_s"] = None if from_s is None else round(float(from_s), 2)
    out["needed_s"] = None if needed_s is None else round(float(needed_s), 2)
    return out


def judge_profile_track(samples: list[Sample], *, needed_s: float | None, from_s: float | None,
                        min_sim: float, heights: list[list[Any]] | None, kf_anchor_cos: float | None,
                        profiles: list[list[Any]]) -> dict[str, Any]:
    """Route measured profile/small windows to view references without changing any similarity floor.

    Keep the original observations so trimming/rejudge never converts an unverified profile into a frontal pass.
    """
    samples = _rounded(samples)
    poses = {round(float(t), 3): (yaw, cos) for t, yaw, cos in profiles}
    hs = {round(float(t), 3): h for t, h in heights or []}
    win = [s for s in samples if (from_s is None or s[0] >= from_s - 1e-9)]
    small = _small_face(heights, kf_anchor_cos, win, needed_s, min_sim) is not None
    routed, unknown, frontal = [], [], []
    for t, a, k in samples:
        yaw, cos = poses.get(t, (None, None))
        profile = yaw is not None and abs(float(yaw)) >= PROFILE_YAW
        tiny = small and hs.get(t) is not None and float(hs[t]) < SMALL_FACE_HR
        if a is not None and not (profile or tiny):
            frontal.append((t, a, k))
        if a is not None and (profile or tiny):
            if cos is None and (from_s is None or t >= from_s - 1e-9) and (needed_s is None or t < needed_s - 1e-9):
                unknown.append(t)
            a = None if cos is None else round(float(cos), SIM_DECIMALS)
        routed.append((t, a, k))
    # Judge only the kept span; discarded profile evidence must never settle the retained window.
    used = [s for s in routed if needed_s is None or s[0] < needed_s - 1e-9]
    r = judge_face_track(used, from_s=from_s, min_sim=min_sim)
    # A sustained wrong frontal/view-matched face at the start also fails, even if later good frames dilute its median.
    check = {"samples": routed, "heights": [[t, 1.0] for t, a, _ in routed if a is not None], "min_sim": min_sim}
    run = _large_off_identity_run(check, from_s, needed_s)
    if run is not None:
        r.update(status=REJECT, reason="run_below_min", drift_start_s=run[0])
    # Profile scores must never outvote the frontal evidence: the frontal samples alone keep their own verdict.
    front = [s for s in frontal if needed_s is None or s[0] < needed_s - 1e-9]
    if front and r["status"] != REJECT:
        fr = judge_face_track(front, from_s=from_s, min_sim=min_sim)
        if fr["status"] == REJECT:
            r.update(status=REJECT, reason="frontal_" + str(fr.get("reason") or "below_min"),
                     drift_start_s=fr.get("drift_start_s"))
    r.update(samples=[[t, a, k] for t, a, k in samples], judged_samples=r["samples"], profile_samples=profiles)
    if heights:
        r["heights"] = heights
    if unknown:
        r["unverified_profile"] = unknown
        if r["status"] != REJECT:
            r.update(status=UNVERIFIED_PROFILE, reason="NO_PROFILE_REFERENCE")
    return r


def defect_message(result: dict[str, Any]) -> str:
    """The ``DEFECT_FACE_IDENTITY_DRIFT`` line for a REJECT result (names the worst character and the numbers)."""
    chars = result.get("characters") or {}
    bad = result.get("reject_characters") or []
    worst = min(bad, key=lambda c: chars[c].get("median") if chars[c].get("median") is not None else 9.0)
    r = chars[worst]
    kf_anchor = (result.get("keyframe_anchor_cos") or {}).get(worst)
    note = ""
    if kf_anchor is not None and kf_anchor < FACE_ID_MIN:
        note = f" The keyframe itself is off identity (cos {kf_anchor:.2f}): re-key the shot, do not only resend the take."
    when = "" if r.get("drift_start_s") is None else f" from {r['drift_start_s']:.1f}s"
    return (f"DEFECT_{DEFECT_CODE}: {worst} no longer looks like its anchor{when} "
            f"(min {r['min']:.2f}, median {r['median']:.2f}, threshold {r['min_sim']:.2f}).{note}")


# ------------------------------------------------------------------------------------------------ model-backed IO
def cosine(a: list[float], b: list[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def _iter_real_frames(clip: Path, step_s: float = STEP_S):
    """Stream ``(t, BGR frame)`` every ``step_s`` seconds of ``clip`` without buffering all frames in RAM."""
    import cv2
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        raise OSError(f"cannot open {clip}")
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        total = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        dur = total / fps
        plan, k = [], 0
        while True:
            t = round(k * step_s + step_s / 2, 3)
            if t >= dur:
                break
            plan.append((t, int(t * fps)))
            k += 1
        done = 0
        from studio_face import seq_frames
        if seq_frames.enabled() and plan:
            indices = [i for _, i in plan]
            if all(a <= b for a, b in zip(indices, indices[1:])):
                stream = seq_frames.iter_at(cap, indices, fps)
                for n, (t, _i) in enumerate(plan):
                    got = next(stream, None)
                    if got is None:
                        break
                    yield (t, got[1])
                    done = n + 1
                if done == len(plan):
                    return
                cap.release()
                cap = cv2.VideoCapture(str(clip))
        for t, idx in plan[done:]:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if ok:
                yield (t, frame)
    finally:
        cap.release()


def real_frames(clip: Path, step_s: float = STEP_S) -> list[tuple[float, Any]]:
    """``(t, BGR frame)`` every ``step_s`` seconds (frame centres) of ``clip``."""
    return list(_iter_real_frames(clip, step_s))


_DEFAULT_REAL_FRAMES = real_frames


def real_faces(frame: Any) -> list[dict[str, Any]]:
    """Faces of a BGR frame: ``{"hr": height ratio, "score": detector score, "emb": SFace embedding,
    "box": (centre x px, centre y px, height px)}``. The shared YuNet/SFace instances are serialised inside ``studio_face.backend``."""
    from studio_face.backend import detect_faces, face_embedding
    return [{"hr": b.height_ratio, "score": b.score, "emb": face_embedding(frame, b),
             "box": (b.x + b.w / 2, b.y + b.h / 2, b.h), "yaw": yaw_ratio(b.landmarks),
             "sharpness": face_sharpness(frame, b.x, b.y, b.w, b.h)}
            for b in detect_faces(frame, min_score=FACE_MIN_SCORE)]


def face_sharpness(frame: Any, x: float, y: float, w: float, h: float) -> float | None:
    """Variance of the Laplacian of the grey face crop scaled to ``SHARPNESS_ROWS`` px high (None: no usable crop)."""
    import cv2
    rows, cols = frame.shape[:2]
    x0, y0, x1, y1 = max(0, int(x)), max(0, int(y)), min(cols, int(x + w)), min(rows, int(y + h))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    grey = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    width = max(8, int(round(SHARPNESS_ROWS * (x1 - x0) / (y1 - y0))))
    interp = cv2.INTER_AREA if (y1 - y0) > SHARPNESS_ROWS else cv2.INTER_LINEAR
    grey = cv2.resize(grey, (width, SHARPNESS_ROWS), interpolation=interp)
    return round(float(cv2.Laplacian(grey, cv2.CV_64F).var()), 2)


def yaw_ratio(landmarks: list[float]) -> float | None:
    """Head-turn proxy from the 5 YuNet landmarks (right eye, left eye, nose, ...): nose offset from the eye midpoint
    over the eye distance. ~0 frontal, about +-0.5 or more a profile; None without landmarks. Informational only."""
    if len(landmarks) < 6:
        return None
    (rx, _ry), (lx, _ly), (nx, _ny) = landmarks[0:2], landmarks[2:4], landmarks[4:6]
    eye = abs(lx - rx)
    return None if eye <= 1e-6 else round((nx - (rx + lx) / 2) / eye, 3)


_FACE_CACHE_LOCK = threading.RLock()
_MAX_FACE_CACHE_ENTRIES = 1024
_REF_EMB_CACHE: dict[tuple[str, int, int, int, int], list[float] | None] = {}
_KF_FACES_CACHE: dict[tuple[str, int, int, int, int], tuple[dict[str, Any], ...] | None] = {}
_FACE_CACHE_STATS: dict[str, int] = {
    "ref_hits": 0,
    "ref_misses": 0,
    "kf_hits": 0,
    "kf_misses": 0,
}


def _file_stat_key(path: Path) -> tuple[str, int, int] | None:
    try:
        resolved = os.path.normcase(str(path.resolve()))
        st = path.stat()
        return resolved, int(st.st_mtime_ns), int(st.st_size)
    except OSError:
        return None


def clear_caches() -> None:
    """Clear in-memory reference & keyframe face embedding caches (and flag LRU caches)."""
    with _FACE_CACHE_LOCK:
        _REF_EMB_CACHE.clear()
        _KF_FACES_CACHE.clear()
        for k in _FACE_CACHE_STATS:
            _FACE_CACHE_STATS[k] = 0
    _image_faces.cache_clear()
    _ref_pack_flag.cache_clear()
    _gap_g4_flag.cache_clear()


def cache_stats() -> dict[str, int]:
    """Snapshot of reference & keyframe face embedding cache counters."""
    with _FACE_CACHE_LOCK:
        return {
            **_FACE_CACHE_STATS,
            "ref_cached": len(_REF_EMB_CACHE),
            "kf_cached": len(_KF_FACES_CACHE),
        }


def _cache_put(cache: dict, key: Any, val: Any) -> None:
    if key not in cache and len(cache) >= _MAX_FACE_CACHE_ENTRIES:
        try:
            del cache[next(iter(cache))]
        except StopIteration:
            pass
    cache[key] = val


def cached_image_faces(path: Path | str, *, allow_none: bool = False) -> list[dict[str, Any]] | None:
    """Detect & embed faces of an image file once per ``(resolved_path, mtime_ns, size)``.

    Returns fresh copies of face dicts so callers cannot mutate cached embeddings.
    When ``allow_none=True`` and ``cv2.imread`` returns ``None``, returns ``None`` instead of ``[]``.
    """
    import cv2
    from studio_face import backend as _backend

    p = Path(path)
    stat_k = _file_stat_key(p)
    fn_k = (id(_backend.detect_faces), id(_backend.face_embedding))
    ck = (*stat_k, *fn_k) if stat_k is not None else None
    if ck is not None:
        with _FACE_CACHE_LOCK:
            if ck in _KF_FACES_CACHE:
                _FACE_CACHE_STATS["kf_hits"] += 1
                cached = _KF_FACES_CACHE[ck]
                if cached is None:
                    return None if allow_none else []
                return [{**f, "emb": list(f["emb"])} for f in cached]
    img = cv2.imread(str(p))
    if img is None:
        if ck is not None:
            with _FACE_CACHE_LOCK:
                _FACE_CACHE_STATS["kf_misses"] += 1
                _cache_put(_KF_FACES_CACHE, ck, None)
        return None if allow_none else []
    faces = real_faces(img)
    frozen = tuple({**f, "emb": list(f["emb"])} for f in faces)
    if ck is not None:
        with _FACE_CACHE_LOCK:
            _FACE_CACHE_STATS["kf_misses"] += 1
            _cache_put(_KF_FACES_CACHE, ck, frozen)
    return [{**f, "emb": list(f["emb"])} for f in frozen]


def reference_embeddings_from_paths(paths: dict[str, list[str]]) -> dict[str, list[list[float]]]:
    """Per character, the embedding of the best face of each reference image (anchor + turnarounds).

    Cached in-memory by ``(resolved_path, mtime_ns, size)`` so shared anchors across takes/shots never
    re-decode or re-embed the same PNG twice.
    """
    import cv2
    from studio_face import backend as _backend

    detect_faces = _backend.detect_faces
    face_embedding = _backend.face_embedding
    fn_k = (id(detect_faces), id(face_embedding))
    out: dict[str, list[list[float]]] = {}
    for cid, names in paths.items():
        for p in names:
            pp = Path(str(p))
            stat_k = _file_stat_key(pp)
            ck = (*stat_k, *fn_k) if stat_k is not None else None
            if ck is not None:
                with _FACE_CACHE_LOCK:
                    if ck in _REF_EMB_CACHE:
                        _FACE_CACHE_STATS["ref_hits"] += 1
                        hit = _REF_EMB_CACHE[ck]
                        if hit is not None:
                            out.setdefault(cid, []).append(list(hit))
                        continue
            img = cv2.imread(str(p))
            found = detect_faces(img, min_score=REF_MIN_SCORE) if img is not None else []
            emb = face_embedding(img, max(found, key=lambda b: b.score)) if found else None
            emb_copy = list(emb) if emb is not None else None
            if ck is not None:
                with _FACE_CACHE_LOCK:
                    _FACE_CACHE_STATS["ref_misses"] += 1
                    _cache_put(_REF_EMB_CACHE, ck, emb_copy)
            if emb_copy is not None:
                out.setdefault(cid, []).append(list(emb_copy))
    return out


def _candidates(faces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [f for f in faces if float(f.get("score", 1.0)) >= FACE_MIN_SCORE and float(f.get("hr", 1.0)) >= FACE_MIN_HEIGHT]


def _continues(prev: tuple[float, float, float] | None, face: dict[str, Any]) -> float | None:
    """Distance of ``face`` from a track's previous box when it plausibly is the same face (spatial continuity), else None."""
    box = face.get("box")
    if prev is None or box is None:
        return None
    big, small = max(prev[2], box[2]), min(prev[2], box[2])
    dist = math.hypot(box[0] - prev[0], box[1] - prev[1])
    return dist if big > 0 and small >= CONT_H_RATIO * big and dist <= CONT_DIST * big else None


def _assign(faces: list[dict[str, Any]], refs: dict[str, list[list[float]]],
            profile_refs: dict[str, list[list[float]]] | None = None) -> dict[str, dict[str, Any]]:
    """Name each (non-tiny) face by its best-matching character. Per character keep the best-matching face among the
    faces at least ``SIZE_TIE`` x as large as its largest one (a bystander of similar size must not be scored as the
    character when the character is also in frame)."""
    cands = _candidates(faces)
    named: dict[str, list[dict[str, Any]]] = {}
    for f in cands:
        cos = {cid: max(cosine(f["emb"], r) for r in rs) for cid, rs in refs.items() if rs}
        rank = cos
        yaw = f.get("yaw")
        if profile_refs is not None and ((yaw is not None and abs(float(yaw)) >= PROFILE_YAW)
                                         or float(f["hr"]) < SMALL_FACE_HR):
            rank = {cid: max(cosine(f["emb"], r) for r in (profile_refs.get(cid) or refs[cid])) for cid in cos}
        if cos:
            cid = max(rank, key=lambda k: rank[k])
            named.setdefault(cid, []).append({**f, "cos": cos[cid], "_rank": rank[cid]})
    got: dict[str, dict[str, Any]] = {}
    for cid, fs in named.items():
        biggest = max(float(f["hr"]) for f in fs)
        got[cid] = max((f for f in fs if float(f["hr"]) >= SIZE_TIE * biggest), key=lambda f: f["_rank"])
        got[cid].pop("_rank")
    return got


def judge_keyframe_face(kf_faces: list[dict[str, Any]], refs: dict[str, list[list[float]]], lead: str, *,
                        min_hr: float = SMALL_FACE_HR, min_cos: float = FACE_ID_MIN,
                        waive_cos: float | None = KF_SMALL_FACE_WAIVE_COS) -> dict[str, Any]:
    """Would the lead's face in this keyframe (``real_faces`` output) fail the take gate? The take gate samples faces
    with the same candidate rule (score, ``FACE_MIN_HEIGHT``), names them with ``_assign`` and judges the cosine to the
    anchor against ``FACE_ID_MIN``; a face under ``SMALL_FACE_HR`` of the frame height is the size where the gate's
    verdict stops being reliable. WEAK reasons: NO_FACE (no candidate face is the lead), SMALL_FACE, OFF_IDENTITY.

    ``waive_cos`` (WP1 item 1): a small lead face whose cosine to the anchor is at least this is a measured identity
    pass, so SMALL_FACE is not raised (the result carries ``small_face_waived: true``). ``None`` keeps the bare floor.
    OFF_IDENTITY is never waived and ``waive_cos`` below ``min_cos`` is clamped up to it."""
    base: dict[str, Any] = {"lead": lead, "params": {"min_hr": min_hr, "min_cos": min_cos, "face_min_height": FACE_MIN_HEIGHT,
                                                     "face_min_score": FACE_MIN_SCORE, "waive_cos": waive_cos}}
    if not refs.get(lead):
        return {**base, "status": NOT_RUN, "reason": "NO_ANCHOR_FACE", "reasons": []}
    got = _assign(kf_faces, {c: r for c, r in refs.items() if r}).get(lead)
    if got is None:
        return {**base, "status": "WEAK", "reasons": ["NO_FACE"], "hr": None, "cos": None, "yaw": None, "score": None,
                "faces": len(_candidates(kf_faces))}
    hr, cos = float(got["hr"]), float(got["cos"])
    waived = (hr < min_hr and waive_cos is not None and cos >= max(float(waive_cos), min_cos))
    reasons = (["SMALL_FACE"] if hr < min_hr and not waived else []) + (["OFF_IDENTITY"] if cos < min_cos else [])
    return {**base, "status": "WEAK" if reasons else "OK", "reasons": reasons, "hr": round(hr, 4),
            "cos": round(cos, SIM_DECIMALS), "yaw": got.get("yaw"), "score": round(float(got.get("score", 1.0)), 3),
            **({"small_face_waived": True} if waived else {})}


def analyse_clip(clip: Path, refs: dict[str, list[list[float]]], kf_faces: list[dict[str, Any]] | None = None, *,
                 step_s: float = STEP_S, frames_fn: Callable[..., list] | None = None,
                 faces_fn: Callable[[Any], list[dict[str, Any]]] | None = None,
                 heights_out: dict[str, list[list[Any]]] | None = None,
                 profile_refs: dict[str, list[list[float]]] | None = None,
                 profiles_out: dict[str, list[list[Any]]] | None = None,
                 quality_out: dict[str, list[list[Any]]] | None = None,
                 still_refs: dict[str, list[list[float]]] | None = None
                 ) -> tuple[dict[str, list[Sample]], dict[str, float | None]]:
    """Per character ``(t, cos to anchor, cos to keyframe)`` samples of ``clip`` and the keyframe-vs-anchor cosine.

    ``kf_faces``: ``faces_fn`` output of the shot keyframe (None when there is none). ``heights_out``, when given, is
    filled with ``[t, face height / frame height or None]`` per character (the small-face rule needs it).
    ``quality_out`` (identity_v1), when given, gets ``[t, score, hr, sharpness, yaw, index of the winning reference]``
    per character for every sample with a face, plus (``still_refs``) the best cosine to the character's signed stills
    (confidence only: stills never name a face nor score the track)."""
    frames = (
        _iter_real_frames(clip, step_s)
        if (frames_fn is None and real_frames is _DEFAULT_REAL_FRAMES)
        else (frames_fn or real_frames)(clip, step_s)
    )
    detect = faces_fn or real_faces
    kf_by = _assign(kf_faces, refs, profile_refs) if kf_faces else {}
    tracks: dict[str, list[Sample]] = {cid: [] for cid in refs}
    state: dict[str, dict[str, Any]] = {cid: {"box": None, "miss": 0} for cid in refs}
    for t, frame in frames:
        cands = _candidates(detect(frame))
        got: dict[str, dict[str, Any]] = {}
        claimed: set[int] = set()
        # 1. a track that already owns a face keeps the face next to its previous position, whatever it looks like now:
        #    a lead whose face drifts to another person stays the lead's track (it must not jump into a supporting
        #    character's track and hide the drift)
        pairs = sorted((d, cid, i) for cid, st in state.items() if st["box"] is not None
                       for i, f in enumerate(cands) if (d := _continues(st["box"], f)) is not None)
        for _d, cid, i in pairs:
            if cid in got or i in claimed:
                continue
            got[cid] = {**cands[i], "cos": max(cosine(cands[i]["emb"], r) for r in refs[cid])}
            claimed.add(i)
        for cid, st in state.items():
            if cid in got:
                st["box"], st["miss"] = got[cid].get("box"), 0
            elif st["box"] is not None:
                st["miss"] += 1    # the track keeps its last box: a face coming back there is still this character
        # 2. similarity only names the faces of tracks that have none (start of the take) or lost theirs for > MAX_MISS
        free = {cid: refs[cid] for cid in refs if cid not in got and refs[cid]
                and (state[cid]["box"] is None or state[cid]["miss"] > MAX_MISS)}
        rest = [f for i, f in enumerate(cands) if i not in claimed]
        if free and rest:
            for cid, g in _assign(rest, free, profile_refs).items():
                got[cid] = g
                state[cid]["box"], state[cid]["miss"] = g.get("box"), 0
        for cid in tracks:
            g = got.get(cid)
            kf = kf_by.get(cid)
            tracks[cid].append((float(t), None if g is None else float(g["cos"]),
                                None if (g is None or kf is None) else cosine(g["emb"], kf["emb"])))
            if heights_out is not None:
                heights_out.setdefault(cid, []).append([float(t), None if g is None else float(g.get("hr", 1.0))])
            if quality_out is not None and g is not None:
                coss = [cosine(g["emb"], r) for r in refs[cid]]
                quality_out.setdefault(cid, []).append([
                    float(t), None if g.get("score") is None else round(float(g["score"]), 3),
                    None if g.get("hr") is None else round(float(g["hr"]), 4), g.get("sharpness"), g.get("yaw"),
                    max(range(len(coss)), key=coss.__getitem__) if coss else None,
                    *([round(max(cosine(g["emb"], r) for r in still_refs[cid]), 4) if (still_refs or {}).get(cid)
                       else None] if still_refs is not None else [])])
            if profiles_out is not None:
                rs = (profile_refs or {}).get(cid) or []
                cos = max((cosine(g["emb"], r) for r in rs), default=None) if g is not None else None
                profiles_out.setdefault(cid, []).append([float(t), None if g is None else g.get("yaw"),
                                                        None if cos is None else round(cos, SIM_DECIMALS)])
    return tracks, {cid: (kf_by[cid]["cos"] if cid in kf_by else None) for cid in refs}


# ------------------------------------------------------------------------------------------------ shot context
def _sha(p: Path) -> str:
    try:
        return hashlib.sha1(p.read_bytes()).hexdigest()[:12]
    except OSError:
        return ""


def anchors_dir_for(shot: dict[str, Any], project_dir: Path | None = None) -> Path | None:
    """The project's ``assets/anchors`` folder: under ``project_dir`` or found above ``first_frame_path`` / refs."""
    if project_dir is not None and (Path(project_dir) / "assets" / "anchors").is_dir():
        return Path(project_dir) / "assets" / "anchors"
    for raw in [shot.get("first_frame_path"), *(shot.get("extra_refs") or [])]:
        if not isinstance(raw, str) or not raw:
            continue
        for parent in Path(raw).parents:
            if (parent / "assets" / "anchors").is_dir():
                return parent / "assets" / "anchors"
    return None


def build_context(shot: dict[str, Any], chars: list[dict[str, Any]], anchors_dir: Path | None, *,
                  lead: str | None = None, ref_pack_v2: bool = False,
                  lead_counts: dict[str, int] | None = None, gap_g4_v1: bool = False,
                  identity_v1: bool = False, still_candidates: dict[str, list[list[Any]]] | None = None,
                  signed_stills: set[str] | frozenset[str] | None = None) -> dict[str, Any]:
    """The JSON ``face_gate`` block put into a shot record: the expected human characters that have anchor images
    (path + sha, so the QC cache key follows the anchors), the lead and the shot keyframe. Empty ``anchors`` when the
    shot has no gated character. ``ref_pack_v2`` (world_rules flag, default OFF) swaps in the v2 reference set and appends
    ``REF_PACK_GATE_SUFFIX`` to the gate version. ``lead`` is the FILM lead; the block's ``lead`` is the shot's own
    (``shot_lead``: the film lead when the shot lists it, else its primary / most frequent listed human, ``lead_counts``
    = shots per human) so a Jaylen-led shot is judged on Jaylen. ``unverified_by_design`` lists the gated characters
    whose face ``opening_state`` puts out of reach (see ``design_exempt``).

    ``identity_v1`` (SO3; the caller decides the route): adds ``identity_verdict_v1``, the ``identity_stills`` per gated
    character (path + sha), ``yaw_free`` per character and ``IDV1_SUFFIX`` + a reference-set hash to the gate version.
    A still candidate (``[path, shot id, chain parent]``, ``still_candidates_from_shots``) is kept only when its file's
    sha256 is in ``signed_stills`` (signed approval records) and it is outside this shot's lineage (same base shot id,
    e.g. S510 / S510b, or a chain parent / child) and not a chained frame. OFF: the block is unchanged."""
    by_id = {str(c.get("id")): c for c in chars if isinstance(c, dict) and c.get("id")}
    blk_shot = shot.get("blocking")
    if isinstance(blk_shot, dict) and isinstance(blk_shot.get("in_frame"), list):
        visible_cids = [str(x) for x in blk_shot["in_frame"] if str(x)]
        lead_shot = {**shot, "characters_present": visible_cids}
    else:
        visible_cids = list(shot.get("characters_present") or [])
        lead_shot = shot
    anchors: dict[str, list[list[str]]] = {}
    if anchors_dir is not None:
        for cid in visible_cids:
            c = by_id.get(cid)
            if not c or not is_cast(c) or cid in anchors:
                continue
            if ref_pack_v2:
                files = ref_pack_gate_files(c, Path(anchors_dir))
            else:
                turns = c.get("turnaround_images")
                names = [c.get("anchor_image")] + (list(turns.values()) if isinstance(turns, dict) else [])
                files = [Path(anchors_dir) / n for n in names if isinstance(n, str) and n]
                files = [f for f in files if f.is_file()]
            if files:
                anchors[str(cid)] = [[str(f), _sha(f)] for f in files]
    ff = shot.get("first_frame_path")
    ffp = Path(ff) if isinstance(ff, str) and ff else None
    kf = [str(ffp), _sha(ffp)] if ffp is not None and ffp.is_file() else None
    raw_exempt = unverified_by_design(shot, chars)
    if raw_exempt and visible_cids:
        verifiable_cids = [c for c in visible_cids if c not in raw_exempt]
        if verifiable_cids:
            lead_shot = {**shot, "characters_present": verifiable_cids}
    lead = shot_lead(lead_shot, chars, lead, lead_counts) if (lead and visible_cids) else None
    ctx: dict[str, Any] = {"anchors": anchors, "keyframe": kf, "lead": lead,
           "gate": GATE_VERSION + (REF_PACK_GATE_SUFFIX if ref_pack_v2 else "")}
    if gap_g4_v1 is True:
        ctx["gap_g4_v1"] = True
        ctx["gate"] += G4_SUFFIX
        ctx["profile_anchors"] = {}
        if anchors_dir is not None:
            for cid in anchors:
                c = by_id[cid]
                turns = c.get("turnaround_images") or {}
                anchor = Path(c.get("anchor_image") or "anchor.png")
                files = []
                for key in PROFILE_VIEWS:
                    name = turns.get(key) if isinstance(turns, dict) else None
                    path = Path(anchors_dir) / (name or f"{view_stem(anchor.stem, key)}__{key}.png")
                    if path.is_file() and path not in files:
                        files.append(path)
                ctx["profile_anchors"][cid] = [[str(f), _sha(f)] for f in files]
    _faceless_crafts = (
        "architectural_establishing",
        "pillow_atmospheric_cutaway",
        "overhead_90_tabletop",
        "macro_prop_insert",
    )
    craft_tag = str(shot.get("shot_craft") or "").strip().lower()
    is_faceless_craft = craft_tag in _faceless_crafts and shot.get("lead_face_required") is False
    exempt = {c: why for c, why in raw_exempt.items() if c in anchors}
    if is_faceless_craft:
        for cid in list(anchors) + [str(x) for x in visible_cids if str(x) in by_id]:
            exempt.setdefault(cid, f"faceless_craft:{craft_tag}")
        ctx["faceless_unverified_reason"] = f"faceless_craft:{craft_tag}"
    if exempt:
        ctx["unverified_by_design"] = exempt
    if shot.get("lead_face_required") is False and lead:
        # T2 framing gate: the lead is off-face by design (wide, back, insert, OTS): identity is carried by costume and
        # continuity. The gate still runs, advisory for the lead: a small, missing or weak lead face is recorded, never
        # a REJECT; a lead face large enough to judge (>= SMALL_FACE_HR) that does not match the anchor still REJECTs
        # (a wrong person in a "not required" shot is still a wrong person).
        ctx["lead_face_required"] = False
        ctx["advisory"] = [str(lead)]
    if identity_v1 is True and anchors:
        stills: dict[str, list[list[str]]] = {}
        lineage = _lineage(shot, still_candidates)
        signed = frozenset(signed_stills or ())
        own_kf = (_file_sha256(ffp), ffp.resolve()) if ffp is not None and ffp.is_file() else ("", None)
        for cid in anchors:
            seen: list[Path] = []
            cands = sorted({(str(c[0]), c[1], c[2]) for c in (still_candidates or {}).get(cid) or []
                            if isinstance(c, (list, tuple)) and len(c) >= 3 and isinstance(c[0], str) and c[0]},
                           key=lambda c: (c[0], str(c[1]), str(c[2])))
            for raw, sid, parent in cands:
                sp = Path(raw)
                if "chain" in {part.lower() for part in sp.parts[:-1]} or not sp.is_file() or sp in seen:
                    continue   # a chained first frame is cut from a take: never an identity reference
                if not sid or shot_base(sid) in lineage or (parent is not None and shot_base(parent) in lineage):
                    continue   # the take's own keyframe / its lineage can never vouch for the take
                sha = _file_sha256(sp)
                if sha not in signed or sha == own_kf[0] or sp.resolve() == own_kf[1]:
                    continue   # unsigned first_frame_path, or the take's own keyframe under another path
                seen.append(sp)
            stills[cid] = [[str(f), _sha(f)] for f in seen]
        ctx["identity_verdict_v1"] = True
        ctx["identity_stills"] = stills
        ctx["yaw_free"] = {cid: any(v in Path(p).stem.lower() for p, _ in lst for v in ("profile", "three_quarter"))
                           for cid, lst in anchors.items()}
        ref_hash = hashlib.sha1(json.dumps({"anchors": anchors, "stills": stills}, sort_keys=True).encode("utf-8"))
        ctx["gate"] += IDV1_SUFFIX + "+refs:" + ref_hash.hexdigest()[:10]
    return ctx


def shot_base(sid: Any) -> str:
    """Base shot id of a lineage: S510b / S510 / S014__dp_listener1 -> S510 / S510 / S014."""
    m = re.match(r"[A-Za-z]*\d+", str(sid))
    return m.group(0) if m else str(sid)


def _chain_parent(shot: dict[str, Any]) -> str | None:
    ch = shot.get("chain")
    if not isinstance(ch, dict) or str(ch.get("decision") or "NONE").upper() == "NONE" or not ch.get("prev_shot_id"):
        return None
    return str(ch["prev_shot_id"])


def _lineage(shot: dict[str, Any], cands: dict[str, list[list[Any]]] | None) -> set[str]:
    """Base ids of the shot's lineage: its own and every shot chained to it, directly or through other shots (the
    connected chain component: ancestors, descendants and their branches)."""
    edges: set[tuple[str, str]] = set()
    own = shot_base(shot.get("shot_id") or "")
    parent = _chain_parent(shot)
    if parent:
        edges.add((own, shot_base(parent)))
    for lst in (cands or {}).values():
        for c in lst or []:
            if isinstance(c, (list, tuple)) and len(c) >= 3 and c[1] and c[2] is not None:
                edges.add((shot_base(c[1]), shot_base(c[2])))
    out, grew = {own}, True
    while grew:
        grew = False
        for a, b in edges:
            if (a in out) != (b in out):
                out |= {a, b}
                grew = True
    return out


def still_candidates_from_shots(shots: list[dict[str, Any]]) -> dict[str, list[list[Any]]]:
    """identity_v1 candidate stills per character: ``[first_frame_path, shot id, chain parent or None]`` of every
    manifest shot that lists the character. ``build_context`` keeps only signed, out-of-lineage, existing files.
    ``CHAIN_EDGES_KEY`` (not a character id) carries ``["", shot id, chain parent]`` of EVERY chained shot, with or
    without characters or a still, so ``_lineage`` never loses a link through an empty intermediate shot."""
    out: dict[str, dict[tuple[str, str], Any]] = {}
    edges: dict[tuple[str, str], Any] = {}
    for s in shots or []:
        if not isinstance(s, dict):
            continue
        sid, parent = str(s.get("shot_id") or ""), _chain_parent(s)
        if sid and parent is not None:
            edges[("", sid)] = parent
        ff = s.get("first_frame_path")
        if not isinstance(ff, str) or not ff:
            continue
        for cid in s.get("characters_present") or []:
            out.setdefault(str(cid), {})[(ff, sid)] = parent
    res = {cid: [[ff, sid, par] for (ff, sid), par in sorted(v.items())] for cid, v in sorted(out.items())}
    if edges:
        res[CHAIN_EDGES_KEY] = [[ff, sid, par] for (ff, sid), par in sorted(edges.items())]
    return res


@lru_cache(maxsize=16)
def _still_candidates(manifest_path: str, mtime_ns: int) -> dict[str, list[str]]:
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    shots = manifest.get("shots") if isinstance(manifest, dict) else manifest
    base = Path(manifest_path).parent
    fixed = [dict(s, first_frame_path=str(base / s["first_frame_path"]))
             if isinstance(s, dict) and isinstance(s.get("first_frame_path"), str) and s["first_frame_path"]
             and not Path(s["first_frame_path"]).is_absolute() else s
             for s in shots or [] if isinstance(s, dict)]
    return still_candidates_from_shots(fixed)


def still_candidates_for_project(muse_film: Path) -> dict[str, list[list[Any]]]:
    """``still_candidates_from_shots`` of the project's shots_manifest.json (relative paths resolved against the project
    folder; {} when absent or unreadable); cached by mtime. A copy: callers may not mutate the cache."""
    path = Path(muse_film) / "shots_manifest.json"
    try:
        got = _still_candidates(str(path), path.stat().st_mtime_ns)
    except OSError:
        return {}
    return {cid: [list(c) for c in v] for cid, v in got.items()}


@lru_cache(maxsize=4096)
def _sha256(path: str, mtime_ns: int, size: int) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _file_sha256(path: Path) -> str:
    try:
        st = Path(path).stat()
    except OSError:
        return ""
    return _sha256(str(Path(path).resolve()), st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=16)
def _signed_shas(files: tuple[tuple[str, int, int], ...]) -> frozenset[str]:
    out: set[str] = set()
    for path, _mtime, _size in files:
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("kind") == "still" and str(row.get("signed") or "").strip() \
                    and isinstance(row.get("sha256"), str) and row["sha256"]:
                out.add(row["sha256"])
    return frozenset(out)


def signed_still_shas(films_root: Path | None) -> frozenset[str]:
    """sha256 of every still with a signed approval record (``approvals.jsonl`` rows ``kind: still`` with a non-empty
    ``signed``) under ``films_root/*/_autopilot/*/``; cached by file mtimes. Empty when there is none."""
    if films_root is None or not Path(films_root).is_dir():
        return frozenset()
    files = []
    for f in sorted(Path(films_root).glob("*/_autopilot/*/approvals.jsonl")):
        try:
            st = f.stat()
            files.append((str(f), st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    return _signed_shas(tuple(files))


def signed_stills_for_project(muse_film: Path) -> frozenset[str]:
    """``signed_still_shas`` of the ``films`` folder next to the nearest ancestor of the project that has one."""
    for anc in Path(muse_film).resolve().parents:
        if (anc / "films").is_dir():
            return signed_still_shas(anc / "films")
    return frozenset()


@lru_cache(maxsize=512)
def _image_faces(path: str, sha: str) -> tuple[dict[str, Any], ...]:
    """``real_faces`` of an image file (cached by path + content sha); () when it cannot be read."""
    import cv2
    img = cv2.imread(path)
    return tuple(real_faces(img)) if img is not None else ()


def still_reference_embeddings(stills: dict[str, list[list[str]]], refs: dict[str, list[list[float]]],
                               faces_fn: Callable[[str, str], Any] | None = None
                               ) -> tuple[dict[str, list[list[float]]], dict[str, Any]]:
    """identity_v1: the embeddings of the candidate stills that join a character's reference set, and the record of
    every decision. A still is accepted for ``cid`` when the face ``_assign`` names ``cid`` (among the shot's gated
    characters' portrait refs) has cosine >= ``STILL_MIN_COS`` to the portrait refs, height >= ``SMALL_FACE_HR`` and
    score >= ``REF_MIN_SCORE``."""
    get = faces_fn or _image_faces
    extra: dict[str, list[list[float]]] = {}
    log: dict[str, Any] = {}
    for cid, lst in (stills or {}).items():
        if not refs.get(cid):
            continue
        acc, rej = [], []
        for path, sha in lst:
            got = _assign(list(get(path, sha)), {c: r for c, r in refs.items() if r}).get(cid)
            why = ("NO_FACE" if got is None else "LOW_COS" if float(got["cos"]) < STILL_MIN_COS
                   else "SMALL_FACE" if float(got.get("hr", 1.0)) < SMALL_FACE_HR
                   else "LOW_SCORE" if float(got.get("score", 1.0)) < REF_MIN_SCORE else "")
            name = Path(path).name
            if why:
                rej.append([name, why, None if got is None else round(float(got["cos"]), 3)])
                continue
            extra.setdefault(cid, []).append(list(got["emb"]))
            acc.append([name, round(float(got["cos"]), 3)])
        log[cid] = {"portrait_refs": len(refs[cid]), "stills_accepted": acc, "stills_rejected": rej}
    return extra, log


@lru_cache(maxsize=16)
def _ref_pack_flag(bible_path: str, mtime_ns: int) -> bool:
    try:
        return ref_pack_enabled(json.loads(Path(bible_path).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return False


def ref_pack_v2_for_project(muse_film: Path) -> bool:
    """``world_rules.ref_pack_v2`` of the project's story bible (False when absent or unreadable); cached by mtime."""
    path = Path(muse_film) / "story_bible.json"
    try:
        return _ref_pack_flag(str(path), path.stat().st_mtime_ns)
    except OSError:
        return False


@lru_cache(maxsize=16)
def _gap_g4_flag(bible_path: str, mtime_ns: int) -> bool:
    try:
        return gap_g4_enabled(json.loads(Path(bible_path).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return False


def gap_g4_for_project(muse_film: Path) -> bool:
    """``world_rules.gap_g4_v1`` of the project's story bible (False when absent or unreadable); cached by mtime."""
    path = Path(muse_film) / "story_bible.json"
    try:
        return _gap_g4_flag(str(path), path.stat().st_mtime_ns)
    except OSError:
        return False


def lead_for_project(muse_film: Path) -> tuple[str | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """``(lead id, characters, shots)`` of a Muse project folder (story_bible.json + shots_manifest.json)."""
    def read(name: str) -> Any:
        try:
            return json.loads((Path(muse_film) / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    bible, manifest = read("story_bible.json"), read("shots_manifest.json")
    chars = [c for c in (bible.get("characters") if isinstance(bible, dict) else None) or [] if isinstance(c, dict)]
    shots = manifest.get("shots") if isinstance(manifest, dict) else manifest
    shots = [s for s in shots or [] if isinstance(s, dict)]
    return lead_character(shots, chars, manifest=manifest, bible=bible), chars, shots


def run_gate(clip: Path, ctx: dict[str, Any] | None, *, needed_s: float | None = None,
             frames_fn: Callable[..., list] | None = None, faces_fn: Callable[[Any], list[dict[str, Any]]] | None = None,
             refs: dict[str, list[list[float]]] | None = None,
             profile_refs: dict[str, list[list[float]]] | None = None,
             still_faces_fn: Callable[[str, str], Any] | None = None) -> dict[str, Any]:
    """``_run_gate``; a shot whose lead is marked ``lead_face_required: false`` (T2) always carries that in its record
    (``lead_face_required: false``, ``lead_gate: NOT_REQUIRED``), whatever the outcome."""
    res = _run_gate(clip, ctx, needed_s=needed_s, frames_fn=frames_fn, faces_fn=faces_fn, refs=refs, profile_refs=profile_refs,
                    still_faces_fn=still_faces_fn)
    if isinstance(ctx, dict) and ctx.get("lead_face_required") is False:
        res.setdefault("lead_face_required", False)
        res.setdefault("lead_gate", LEAD_NOT_REQUIRED)
    return res


def _run_gate(clip: Path, ctx: dict[str, Any] | None, *, needed_s: float | None = None,
              frames_fn: Callable[..., list] | None = None, faces_fn: Callable[[Any], list[dict[str, Any]]] | None = None,
              refs: dict[str, list[list[float]]] | None = None,
              profile_refs: dict[str, list[list[float]]] | None = None,
              still_faces_fn: Callable[[str, str], Any] | None = None) -> dict[str, Any]:
    """The whole gate for one take. ``ctx``: ``build_context`` output (None = not configured -> NOT_RUN).
    ``refs`` (character -> anchor embeddings) skips loading the anchor images (tests, validation script)."""
    if not isinstance(ctx, dict):
        return {"status": NOT_RUN, "reason": "NO_CONTEXT", "params": PARAMS}
    if ctx.get("not_run"):   # (cli.py builds this block) the audit could not prepare this shot's context: recorded, never skipped
        return {"status": NOT_RUN, "reason": str(ctx["not_run"])[:200], "params": PARAMS}
    anchors = ctx.get("anchors") or {}
    if not anchors and refs is None:
        if ctx.get("faceless_unverified_reason"):
            return {"status": UNVERIFIED_BY_DESIGN, "reason": str(ctx["faceless_unverified_reason"]), "params": PARAMS}
        return {"status": NOT_APPLICABLE, "reason": "NO_ANCHORED_CHARACTER", "params": PARAMS}
    if frames_fn is None and faces_fn is None:
        try:
            from studio_face.backend import models_available
            import cv2  # noqa: F401
            if not models_available():
                return {"status": NOT_RUN, "reason": "MODELS_MISSING", "params": PARAMS}
        except ImportError as exc:
            return {"status": NOT_RUN, "reason": f"OPENCV_MISSING: {exc}"[:200], "params": PARAMS}
    try:
        if refs is None:
            refs = reference_embeddings_from_paths({cid: [p for p, _ in lst] for cid, lst in anchors.items()})
        if not refs:
            return {"status": NOT_RUN, "reason": "NO_ANCHOR_FACE", "params": PARAMS}
        kf_faces = None
        kf = ctx.get("keyframe")
        if kf and faces_fn is None:
            kf_faces = cached_image_faces(str(kf[0]), allow_none=True)
        heights: dict[str, list[list[Any]]] = {}
        profiles: dict[str, list[list[Any]]] = {}
        g4 = ctx.get("gap_g4_v1") is True
        if g4 and profile_refs is None:
            profile_refs = reference_embeddings_from_paths({cid: [p for p, _ in lst]
                                                           for cid, lst in (ctx.get("profile_anchors") or {}).items()})
        idv1 = ctx.get("identity_verdict_v1") is True
        quality: dict[str, list[list[Any]]] = {}
        ref_log: dict[str, Any] = {}
        if idv1:   # SO3 v1.2: named + scored on portrait refs only; signed stills measured as confidence only
            extra, ref_log = still_reference_embeddings(ctx.get("identity_stills") or {}, refs, still_faces_fn)
            kwargs: dict[str, Any] = {"quality_out": quality, "still_refs": extra}
        else:
            kwargs = {}
        if g4:   # both ON: the G4 floor in judge_take needs the same profile measurements as the G4 gate alone
            kwargs.update(profile_refs=profile_refs, profiles_out=profiles)
        tracks, kf_cos = analyse_clip(clip, refs, kf_faces, frames_fn=frames_fn, faces_fn=faces_fn, heights_out=heights, **kwargs)
    except Exception as exc:   # noqa: BLE001 - a broken gate is recorded, never a silent PASS
        return {"status": NOT_RUN, "reason": f"GATE_ERROR: {type(exc).__name__}: {exc}"[:200], "params": PARAMS}
    res = judge_take(tracks, needed_s=needed_s, lead=ctx.get("lead"), kf_cos=kf_cos, heights=heights,
                     advisory=ctx.get("advisory"),   # T2: lead_face_required false (see build_context)
                     unverified=ctx.get("unverified_by_design"), gap_g4_v1=g4, profiles=profiles,
                     identity_v1=idv1, quality=quality, yaw_free=ctx.get("yaw_free") if idv1 else None)
    if ctx.get("faceless_unverified_reason") and res.get("status") not in (REJECT, UNVERIFIED_BY_DESIGN):
        res["status"] = UNVERIFIED_BY_DESIGN
        res["reason"] = str(ctx["faceless_unverified_reason"])
    if idv1:
        res["identity_refs"] = ref_log
    return res
