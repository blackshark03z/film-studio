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
* Repair loop (`lane_autopilot._route_take_drift`): a drift with a correct keyframe is first RE-SENT with the correction
  (`take_drift.correction_text` -> wave `--corrections take_corrections_<wave>.json` -> spec `prompt_suffix` -> video slot ->
  `video_prompt(compiled, suffix)`); the second drift (or no attempt left) is FLAGGED `split_into_shorter_beat`, never kept;
  `restage_start_still` only when the keyframe itself failed (`KF_OFF_NOTE`, origin PIPELINE). A re-sent take is never unchanged.
* AUTO_SETTLE_TRIM never keeps a drifted span: the span onset is walked back (`ONSET_STEPS`), the window is fitted before it
  (`fit_window_before_drift`) when the pre-drift part is >= the minimum length (the keep is recorded `TAKE_DRIFT_TRIMMED
  origin=MODEL`), otherwise the take is REJECTED (S510: no usable pre-drift part). `judge` FAILs a window that reaches a span.* QC cache: the per-shot spec key `take_drift_gate` carries `take_drift.ANALYSIS_VERSION`, so switching the flag or changing
  the judging re-evaluates cached takes; with the flag OFF the shot record (and `QC_ENGINE_VERSION`) is untouched.
* Kept window = `[trim_in, trim_out)`; no sample inside it = not judged (the dropped part is never judged instead).
* Not judged (recorded, never a trip): unreadable clip; reference lost (one pair with < 15 inliers makes every later sample
  unusable; the tracked kept samples (3 or more) can still trip, but a PASS needs every kept sample tracked, otherwise
  `size_not_judged` + QC warning); planned camera move
  (`allow_camera_motion` / non-static `camera_motion`: size only, light is still judged); unknown framing; ambiguous time
  of day; no keyframe (light).
* Group 15 - a take the gate could not judge must not pass silently: unreadable clip, gate error (`NOT_RUN`) and a PASS
  whose size was not judged ("reference lost" or "too few kept samples") are recorded as `metrics.take_drift.unchecked` (+ warning `TAKE_DRIFT_UNCHECKED`);
  the autopilot turns such a PASS into FLAGGED `TAKE_DRIFT_UNCHECKED` (review forced, never kept silently).
  Planned camera move / unknown framing / ambiguous time of day are legitimate skips, not unchecked.
  The final audit applies the same rules: an unjudged PASS is FLAGGED `TAKE_DRIFT_UNCHECKED`, and a drift found only there
  is re-sent through `_route_take_drift` (correction carried), never an unchanged prompt.
* The trim record carries `metrics.trim_window.drift_cap_s` (first drift onset minus one step) when the gate found a span;
  `master_assembler` caps the voice-over extension of the kept window at it, so the master never stretches into the drift
  (not covered by a test: the change sits inside `assemble_project`).

## Take review before the master (flag ON)

`assemble` holds the master (`TAKE_DRIFT_REVIEW_PENDING`, exit 1, nothing assembled, `--allow-missing` does not bypass)
while a kept take has no real judgement of its kept span and no recorded PASS. A take is held when: it is `unchecked`;
it has no take-drift record (run `qc-audit` with the flag on); its record comes from another analysis version or has no
PASS/FAIL status; or its kept span (the trim the master cuts, pins included) is not inside the judged window. An odd
record (non-numeric window, non-object metrics) holds the take instead of crashing. A take the gate judged and failed is not
listed: the QC rejects it.

```
python -m muse_studio.cli take-review <P> check
python -m muse_studio.cli take-review <P> record --shot S1 --verdict PASS --evidence "<clip + timecode>" --reviewer agent:<name> [--self-review]
```

* Verdicts live in `<P>/TAKE_DRIFT_REVIEW.json`: PASS settles the shot, RETAKE holds it. A verdict is bound to the clip's
  sha256 and the kept span (STALE when either changes). A corrupt file (unparsable, or a row that is not an object) holds
  the shots and is never overwritten. A truncated or non-object `qc_audit_report.json` makes `take-review` exit 2
  (`TAKE_REVIEW_INVALID`).
* No kept take is stretched (voice-over) past the span that was judged or reviewed: with the flag on `assemble` caps
  `drift_cap_s` of every kept take at its `trim_out_s` (an earlier, tighter cap stays). A voice-over longer than that
  span is cut at the cap, never filled with unjudged picture.
* The web UI merge (`app.py merge_videos`) reads no QC record, so with the flag on it answers 409 (with or without a
  manifest; the check runs before the merge path is chosen) and points to `cli assemble`. The `autoprod` master step is not reachable for real runs (`REFUSED_USE_POOL_RUNNER`) and `--simulate`
  runs no QC, so no gate was added there.

## Known limits

* Take review: a FAIL take promoted by hand (`--allow-qc-reject`) is not held (the reviewer already accepted it). A take
  judged PASS whose reference is lost only after the trim end can still be stretched there by the voice-over.
* `take-review check` lists the takes of CUT scenes too; `assemble` ignores those.

* A hard cut or jump inside the take breaks the chain: size is not judged there (other checks must catch it).
* The router's second action for the camera family (`restage_start_still`) redraws a keyframe that may be correct.
* Paths that bypass the router can still keep a drifted take: manual `approve` -> `promote-take --allow-qc-reject`, and
  non-lane inline QC (`parallel_pool_engine` ~L1600, `autoprod_orchestrator` ~L784) carries no `take_drift_gate` key.
* The correction reaches the sent prompt only through the lane (`prompt_suffix`); non-lane send paths do not carry it, and the
  identity-drift resend (`resend_take`) still resends an unchanged prompt (outside this WP).
* The frozen Muse runtime (`studio-rt-20261126-27`) fails closed on `--corrections` for videos: build a new runtime tag after merge.
* KF size rule: a front-blocked face in a planned wide shot trips at 2.5 rungs (not 2), see L-S601 below.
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
- repair loop: the drifted take is re-sent with the correction, then shortened/split; trim fits before the drift or rejects
  (S510 has no usable pre-drift part -> REJECT).
- verified by: calibration on the 47 real farmer25_s2 takes (analysis `2026-11-27.3`): S510 -3.40 rungs, zoom x0.25 (trips,
  trim recorded as PIPELINE); 45 other PASS takes size-judged, |steps| <= 0.45, none trips; S520 not size-judged (reference
  lost); light judged on 23 takes, none trips (S510 light shift -10.4: the proof for S510 is size).

### L-S601 / S610 / S519 / S527 KF size rule on a front-blocked wide   status: CHECK_ADDED
- film / shot: farmer25_s2 / S601, S610, S519, S527 (4-artefact evidence: prompt -> keyframe -> raw take -> master cut)
- calibration (kf_drift, the still IN USE per shot, not the latest job folder): 89 used stills judged, 65 superseded stills
  judged. The old 2.0-rung rule changed exactly these verdicts when a front-blocked face in a planned WS was allowed 2.5 rungs:
  - S601: used keyframe face-height ratio 0.17 = 2.33 rungs, master passed review -> false positive, now PASS.
  - S610: the earlier trip came from a SUPERSEDED still (the used still measures 1.47 rungs -> PASS). An earlier note of mine
    attributed it to the used still; that was a calibration-script error (it took the latest `kf_check` by job-folder name).
  - S519: used keyframe 3.17 rungs, the delivered shot is a medium instead of the planned wide -> true positive, still trips.
  - S527 take 1 (superseded still): true positive, still trips.
- why the rule changed (evidence only): the false positive needs a front-blocked face (`blocking depth=front`) in a planned wide;
  every true positive is beyond 3 rungs. `KF_FRONT_WIDE_DRIFT_STEPS = 2.5`, `kf_drift` VERSION `take_drift_gate/2`. Every other
  case keeps the 2-rung trip.
- origin: MODEL (the generator drew a medium for a planned wide); the stage that passed it was the keyframe QC (no size check).

## Group 14 - scene-row review before the master (`world_rules.scene_row_review_v1`, default OFF)

Checklist C10 / C11 of `muse-director`: a take can pass alone and still jump across a cut (speaker changes screen side, the
background changes, someone present is gone from a wide). Code: `muse_studio/core/scene_row_review.py`, CLI
`python -m muse_studio.cli scene-review <P> build|check|record`, gate in `cli._assemble`.

* `build`: per scene row (consecutive shots of one `blocking.scene`; a scene that returns is its own row `<scene>#2`) ONE
  contact sheet `<P>/SCENE_REVIEW/<scene>.jpg` (<= 1280 px wide, middle frame of each KEPT take, shot id, framing, who is on
  which side; more than 6 shots wrap into more rows) and `<P>/SCENE_REVIEW.json`: shots, sha256 of every kept clip, missing
  clips and the machine pre-check of each adjacent pair (background / eyeline side / cast changes: a hint, never a verdict).
* `record --scene K --verdict PASS|RESTAGE|CUT --evidence "<sheet + cell or clip + timecode>" --reviewer agent:<name>|human:<id>
  [--self-review]`: the recorded verdict, bound to the clips that exist now. RESTAGE is fixed at stage 3 (marks, a wide or
  two-shot for the move), not by assembling.
* `check`: PASS / CUT settle a scene; RESTAGE, PENDING (no verdict), STALE (a kept clip or the row changed after the review)
  and INVALID (unknown word, no evidence, no reviewer) hold it. Exit 1 while any scene is held.
* Flag ON: `assemble` refuses with `SCENE_REVIEW_PENDING` (and writes the sheets + facts) until every scene is settled. Flag
  OFF: `assemble` never touches this module (byte-identical).
* CUT means the scene's shots are left out of the master (stderr note, `scene_review_cut_shots` in the result); every scene
  CUT refuses with `SCENE_REVIEW_ALL_CUT`. A kept clip that cannot be read (locked / vanished) makes the scene INVALID, not a crash.
* Limits: the sheet shows one frame per take, so a jump inside a take or a motion/lip defect needs the clip itself; the pair
  facts only know what the compiler recorded (`blocking` marks/plate), a shot without `blocking` gives `unknown`. The verdict
  is written by the reviewer: the tool never decides PASS.
