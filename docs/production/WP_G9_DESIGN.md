# WP G9 "temporal object consistency" — design

Defect (lessons L88, origin MODEL): farmer25_s3 kept clips passed FilmQC while objects appeared or morphed inside the
used window — letter lifts by itself (S002), ladder pops in (S043), loose arm and foot (S045), dog changes breed and
colour (S046). FilmQC judges identity and speech only. Today the guard is a human watching every kept window.

Flag: `world_rules.gap_g9_v1 is True` (JSON `true` only, default OFF). OFF = nothing runs, nothing is written.

## Choice

* Module `src/studio_face/temporal_objects.py` (neutral: no film_pipeline / muse_studio imports; cv2 + numpy lazily).
  No new dependency: the venv has cv2, numpy, onnxruntime and no torch, so no object detector / CLIP. Cheap
  deterministic signals at 12 fps, 256x144, on the whole clip once, judged on the used window (`metrics.trim_window`):
  * `TEMPORAL_POP`: one frame pair whose Farneback flow-warp residual (|frame - warped previous| > 30 after 5x5 blur)
    covers >= 0.4 % of the frame and >= 4x the louder neighbouring pair. Something appears / jumps between two frames.
  * `TEMPORAL_BURST`: residual share averaged over 3 pairs >= 3 % (WARN) / 4.5 % (REVIEW): limbs or props from
    nowhere, a shot turning into another shot.
  * `TEMPORAL_MORPH` (static camera only, median flow <= 1.5 px/pair): foreground blobs vs the temporal-median
    background, tracked by centroid; head-vs-tail (1/3 s each) chroma drift >= 15 (WARN) / 25 (REVIEW) over >= 1 s.
* Status: `NO_SIGNAL` | `WARN` | `REVIEW_REQUIRED` | `UNKNOWN` (unreadable clip, or moving camera with no event, so
  morph was not judged). Never PASS; WARN, REVIEW and UNKNOWN all need a reviewer (`blocking`).
* Evidence: event codes + frame times + a dense 4x4 window sheet (1280x720), event tiles framed red.
* Trim first: `trim_candidate` = the same-length window with no event (static camera) closest to the used one.
* Second opinion: injectable `Runner(prompt, [sheet]) -> text` (same shape as `take_judge`). It can only escalate
  WARN -> REVIEW_REQUIRED; a "no defect" or a failed / unparseable answer never clears a signal. Tests run offline.

## Calibration (farmer25_s3, 2026-11-28, all 65 kept clips + the 4 pre-review windows)

| set | REVIEW_REQUIRED | WARN | NO_SIGNAL |
|---|---|---|---|
| L88 defective windows (S002/S043/S045 0-3.5 s, S046 0-3.5 s) | 3 | 1 (S046) | 0 |
| kept used windows after human review (65) | 0 | 8 | 57 |

Clean WARNs seen on sheets: 1 real (S002 kept 5.4 s: the letter is still settling), 1 unclear (S023 background
figures appear at 1.9-2.4 s), 6 false alarms (walk-through, phone screen, light shafts, fast punch, swinging bag, S014
listener subtle). Trim candidates match the human fixes: S043 0.83-4.33 (human 0.8-4.3), S045 1.42-4.92 (0.9-4.4),
S002 5.67-9.17 (5.4-8.9). S046 is caught on a thin margin (15.8 vs 15): a slow morph is the weakest case.

UNKNOWN by design: a morph while the camera moves; a slow morph under ~15 chroma (e.g. same-colour breed change);
pops smaller than 0.4 % of the frame (small props, hands); anything outside the used window.

## Wire points (coordinator, after merge)

* Provided: `temporal_objects.check_take(clip, window, sheet_path=, runner=)`, `check_project(pdir, clips, reports)`,
  `blocking(result)` and CLI `python -m muse_studio.cli temporal-check <project> [--shot S]` (exit 1 = needs review;
  writes `TEMPORAL_REVIEW.json` + `TEMPORAL_REVIEW/<sid>_window.jpg`).
* Assembly preflight (`cli._assemble`, next to the `_take_review.enabled(bible)` hold): when `gap_g9_v1`, run
  `check_project` on `clip_map` / `qc_reports`; a shot in `blocking()` holds the master until a take-verdict record
  (`take_verdict_v1`) cites its sheet, or its trim is re-pinned (`promote-take`) and re-checked to NO_SIGNAL.
* Lane review (`film_pipeline` lane / `take_judge`): call `check_take` on the kept window before the take verdict and
  attach the sheet; pass `take_judge.codex_runner` as `runner` only where a VLM is allowed.
* Not edited here (other WPs): `film_qc_engine.py`, `preprod*.py`, `keyframe_composer.py`, `director_pass.py`,
  `blocking.py`, `scene_row_review.py`, `production/stills.py`, `face_identity.py`.
