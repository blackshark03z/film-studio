# WP take_drift_gate_v1 - size / light drift of the kept take (S510)

Flag: `world_rules.take_drift_gate_v1` (JSON `true` only, default OFF, flag-off byte-identical). Branch `claude/wp-kf-drift-gate-9b6324`.

## What it does

| Stage | Code | Where | Measure | Trip |
|---|---|---|---|---|
| Keyframe (lesser part) | `KF_SIZE_DRIFT`, `KF_LIGHT_DRIFT` | `studio_face/kf_drift.py` -> `kf_check.py` -> autopilot `_retry_or_cap("stills")` | largest clear face vs planned ladder rung; luma vs planned time of day | >= 2 rungs; clearly daylit night plan / dark day plan |
| Take (main part) | `TAKE_SIZE_DRIFT`, `TAKE_LIGHT_DRIFT` | `studio_face/take_drift.py` -> `film_qc_engine` Gate 3F -> `DEFECT_*` -> autopilot `_route` | chained ORB zoom since the first frame of the clip, median over the KEPT window, in ladder rungs off the plan; kept-frame luma vs plan AND vs keyframe | >= 2 rungs; clear light flip with >= 25 luma shift from the keyframe |

* Origin (every code): `MODEL` = the generator broke the instruction (the drift itself, a keyframe off the plan).
  `PIPELINE` = our prompt / gate / trim caused or passed it: when the trim dropped a head >= 0.5 s and the kept tail drifts,
  `AUTO_SETTLE_TRIM_KEPT_DRIFT origin=PIPELINE` is added (warning); the verdict is REJECT, never a trim.
* Autopilot: `TAKE_*_DRIFT` map to `CAMERA_INSTABILITY` (prompt family): same router, same attempt cap, no new spend path.
* QC cache: the per-shot spec key `take_drift_gate` carries `take_drift.ANALYSIS_VERSION`, so switching the flag or changing
  the judging re-evaluates cached takes; with the flag OFF the shot record (and `QC_ENGINE_VERSION`) is untouched.
* Kept window = `[trim_in, trim_out)`; no sample inside it = not judged (the dropped part is never judged instead).
* Not judged (recorded, never a trip): unreadable clip; reference lost (one pair with < 15 inliers makes every later sample
  unusable; the tracked kept samples (3 or more) can still trip, but a PASS needs every kept sample tracked, otherwise
  `size_not_judged` + QC warning); planned camera move
  (`allow_camera_motion` / non-static `camera_motion`: size only, light is still judged); unknown framing; ambiguous time
  of day; no keyframe (light).

## Known limits

* A hard cut or jump inside the take breaks the chain: size is not judged there (other checks must catch it).
* The router's second action for the camera family (`restage_start_still`) redraws a keyframe that may be correct.
* `take_drift.correction_text` is not injected into the re-sent prompt yet.
* Cost about 4-4.5 s per clip (47 takes in 179-209 s).

## Ledger

### L-S510 Take zooms from ECU of hands to a medium; trim keeps the drifted tail; QC passes   status: CHECK_ADDED
- film / shot / take: farmer25_s2 / S510 / raw take (verified_clips/S510.mp4, trim [4.50, 9.50])
- defect: planned night extreme close-up of hands; the kept part shows a wide medium that reads as daytime.
- evidence: `qc_audit_report.json` S510 `AUTO_SETTLE_TRIM [0..4.50s]`, `camera_drift_px` 0.0; chained scale 0.25 by 4.5 s (3.4 rungs wider).
- defect class: framing drift in take (shot size) - first occurrence of the class in this entry
- stage that should have caught it: take QC - why it did not: every QC motion metric looks only inside the kept window and
  the trim chose the window AFTER the zoom had settled, so the drifted tail looked stable; nothing compared the kept frames to the keyframe/plan.
- new check: validator + test - `take_drift.py` (Gate 3F, flag `take_drift_gate_v1`) - chained zoom since frame 0 vs planned rung.
- film fix: not applied here (the re-roll path re-sends the take under the new check once the flag is on).
- verified by: calibration on the 47 real farmer25_s2 takes (analysis `2026-11-27.3`): S510 -3.40 rungs, zoom x0.25 (trips,
  trim recorded as PIPELINE); 45 other PASS takes size-judged, |steps| <= 0.45, none trips; S520 not size-judged (reference
  lost); light judged on 23 takes, none trips (S510 light shift -10.4: the proof for S510 is size).
