# Keyframe check at lane intake: calibration (PIPELINE_V2 V5)

Code: `src/film_pipeline/agentic/kf_check.py`, wired into `lane_intake.intake_job` for `kind: stills` jobs.
Re-run: `python tools/kf_check_calibrate.py` (read-only; needs OpenCV and the autoqc YuNet/SFace models).
Date: 2026-11-24. Labels: farmer25 keyframe eye review (`projects/farmer25/LANE_REVIEW.md`, `_lane/*.json`).

## What runs
After the intake commit, every REGISTERED keyframe of a stills job is checked against its shot row
(`KF_<shot_id>` -> manifest `<shot_id>`). The result goes into the intake report as `kf_check`, into
`<film>/takes/jobs/<job_dir>/kf_check.json`, and into a `KF_CHECK` event. A FAIL puts the shot on `kf_check.resend`
and raises a `KF_CHECK_FAIL` alarm, so the job needs attention. Custody does not change: the take stays registered.
A FAIL does not mark the slot ineligible the way a design-gate hold does. Resending is the runner's job (follow-up).

| Check | FAIL when | NOT_RUN when |
|---|---|---|
| Count | the same character is named on two or more faces (`COUNT_DUPLICATE`) | humans are expected but no face is found (`NO_FACES`) |
| Identity | a face is named, with cosine ≥ 0.55, as a character who is neither in `characters_present` nor named in `opening_state` (`IDENTITY_UNEXPECTED`) | no expected character is named |
| Axis | the two planned characters are both named and their left/right order is reversed (`AXIS_REVERSED`), or only one is named and it is on the wrong half of the frame (`AXIS_SIDE`) | there is no strict plan (`AXIS_NO_PLAN`), or neither character is named (`AXIS_UNIDENTIFIED`) |

How the checks work:
- **Which faces count:** a YuNet score of at least 0.7, and a face height of at least max(0.05, 0.4 × the largest face). This is the same rule as autoqc `people_faces`.
- **How a face is named:** by its SFace cosine against the character's anchor and turnaround portraits, taking the maximum over the references. A reference portrait uses its best face, at score 0.5 or more, because 3/4 anchors score low. The face is named only if the top-1 match is ≥ 0.35 **and** at least 0.10 above the runner-up. Otherwise it is unknown.
- **Raw face count:** a face count that differs from `characters_present` is reported in `detail` but never fails the check.
- **Animals:** the dog and other animals are never counted or named.
- **The axis plan:** this is the Muse composer's `pair_placement` rule, applied only to `is_multi_person` shots with two or more characters. Whoever looks screen-right stands on the left. When both gazes point the same way the composer falls back to list order, so V5 treats that as "no plan".
- **Verdict:** FAIL if any check fails, PASS if any check passes, otherwise NOT_RUN. Missing models, OpenCV, manifest, bible, references or an unreadable image give NOT_RUN, never PASS.

## Result on farmer25 (335 labelled keyframes, 23 FAIL / 312 PASS)

| | Detected FAIL | Not detected |
|---|---|---|
| Labelled FAIL | TP 16 | FN 7 |
| Labelled PASS | FP 0 | TN 312 |

**Precision 1.00, recall 0.70.** The FAILs that were caught, by reason: AXIS_SIDE 8, AXIS_REVERSED 4, COUNT_DUPLICATE 2 (S717, the two referees), IDENTITY_UNEXPECTED 2 (S902, Wells).

The labelled set:

| Round | Size | FAIL shots |
|---|---|---|
| v1 best | 243 | 17 (S213 S722 S724 S730 S741 S749 S815 S816 S823 S832 S902 S920 S935 SA20 SA22 S717 S743) |
| resend r2 | 69 | 3 (S415 S427 S505) |
| v4 | 3 | none |
| kz v2 | 17 | 3 (S717 S743 S902) |
| kq v3 | 3 | none |

Missed (FN), and why:

| Keyframe | Why it was missed |
|---|---|
| S730 v1, S743 v2 | no face detected (back or profile to camera) |
| S743 v1 | the defect is a missing character (Bryce), and a missing face cannot be told apart from a turned head |
| S749 v1 | only a weak face (score below 0.7) |
| S920 v1 | the two gazes agree, so there is no strict axis plan |
| S415 v3 | the current manifest has `is_multi_person: false` for the shot, so there is no plan |
| S427 v3 | the defect is a third man who matches no character |

Identity on good single-person, single-face shots (n = 146):

| Quantile | min | 5% | 10% | 25% | 50% | 75% | 90% | max |
|---|---|---|---|---|---|---|---|---|
| Right character | 0.13 | 0.33 | 0.45 | 0.58 | 0.70 | 0.77 | 0.82 | 0.91 |
| Best wrong character | 0.18 | 0.28 | 0.30 | 0.34 | 0.40 | 0.48 | 0.53 | 0.61 |

- An absolute threshold alone does not separate the two rows (the median wrong match is 0.40). That is why naming needs top-1 plus a margin.
- With ID_MIN 0.35 and margin 0.10, 131 of 146 faces are named, and none of those 131 gets the wrong name.
- Background extras matched other characters at 0.40–0.51 (S906, S923). That is why an unplanned character fails only at 0.55 or more.

How the rules were chosen:
- **Strict count:** a FAIL whenever the face count differs from `characters_present` gave 98 false positives out of 312 good keyframes, so a raw count difference never fails.
- **Axis without `is_multi_person`:** gave AXIS_SIDE false positives, so the axis plan needs `is_multi_person`.
- **Lenient axis plan** (list order when the gazes agree): gave a false positive on S920 v2.

Speed: about 0.35 s per keyframe, plus the reference embeddings once per job.

## Caveats
- The labels come from one self-review, and the FAIL set is small (23).
- The parameters were tuned on the same data, with no hold-out, so expect a lower recall on a new film.
- For S415, S717, S743 and S902, the current manifest differs from the one used at render time. The check always reads the manifest as it is at intake.
- A NOT_RUN keyframe still needs the eye check. NOT_RUN counts on this set:

| NOT_RUN reason | Good keyframes | Bad keyframes |
|---|---|---|
| AXIS_NO_PLAN | 256 | 4 |
| NO_FACES | 47 | 2 |
| AXIS_UNIDENTIFIED | 11 | 6 |
