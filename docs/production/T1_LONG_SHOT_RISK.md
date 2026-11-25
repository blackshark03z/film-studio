# T1 long shots — face-gate risk (read-only estimate)

Question: if a silent/action shot is generated at 10 s and kept for 7-9 s instead of 3.5 s, how many lead shots still
hold the face gate (`studio_face.face_identity`, `face_id_min` 0.45, `drift_run_s` 1.0, step 0.5 s, `min_face_frames` 2)?

## Method
- Source: `projects/farmer25/qc_audit_report.json` (`per_shot_qc[*].metrics.face_identity`) + `shots_manifest.json`
  (read only; nothing under `projects/` was modified).
- Population: the 10 s `NATIVE_DIALOGUE` takes (dialogue / narration; the only farmer25 takes longer than 5 s). Samples
  cover the whole clip (0.0-9.75 s). Only takes with a tracked **lead** track count (31 of 91 dialogue shots in the
  report; 31 more have no `face_identity` block, 29 do not feature the lead and passed on other characters).
- Each take was re-judged with the real `judge_face_track(samples, needed_s=W)` for W = 3.5, 7.0, 9.0 s: the same
  function and parameters the gate uses with `trim_out = W`. A drift that starts at or after W is a PASS (the trim
  hides it), a drift before W is a REJECT.
- Script: scratchpad only (`risk2.py`/`risk3.py`), deterministic from the stored samples.

## Result (31 lead tracks on 10 s takes)

| Window kept | PASS | REJECT | NOT_RUN | PASS of all 31 | PASS of the 23 judged |
|---|---|---|---|---|---|
| 0-3.5 s | 9 | 14 | 8 | 29 % | 39 % |
| 0-7.0 s | 8 | 15 | 8 | 26 % | 35 % |
| 0-9.0 s | 7 | 16 | 8 | 23 % | 30 % |

NOT_RUN = 6 `NO_FACE` + 2 `TOO_FEW_FACE_FRAMES` (no basis for a verdict, same in every window).

**What the window itself costs.** Of the 9 takes that hold at 3.5 s, 8 (89 %) still hold at 7 s and 7 (78 %) at 9 s.
The two that fall away: S326 drifts at 5.25 s (lost between 3.5 s and 7 s) and S104 drifts at 7.25 s (lost between
7 s and 9 s). So going from 3.5 s to 8 s keeps about 8 of 9 gate-passing takes, and 9.5 s keeps about 7 of 9.

**Where drifts start** (open-window judgement of the 31 leads): 7 takes drift at 0.75, 1.75, 1.75, 2.25, 5.25, 7.25,
9.25 s. Four of the seven start inside the first 2.3 s: a short window does not save them either. This matches the
CH05-06 redo (leads drifted 0.8-2.8 s). Another 10 takes fail by `median_below_min` (median similarity 0.14-0.49, so
the take never looked like the anchor): that is an identity / keyframe / shot-size problem, not a duration problem.

## Reading
- Window length is a **second-order** risk: 3.5 -> 7 s loses 1 in 9 passing takes, 7 -> 9 s loses another. The first-
  order risk is that most dialogue takes fail the gate in every window (23 % at 9 s in farmer25): the median similarity of
  the lead track is below 0.45 from the start (cause not analysed here: small face, pose or keyframe identity).
- `suggested_trim_out_s` (existing gate feature) already rescues takes that drift late: it returned 7.25 for S104/S214
  and 8.25-9.25 for S721/S509. With long shots on, a drift after 7 s costs only the tail (7 s kept) instead of a REJECT;
  recommend keeping the 7-9 s window **soft**: trim to the suggested trim-out when it is >= 7 s (`min_duration_for_shot`
  already allows a kept window of 60 % of the target, capped at 5 s).
- Use 8.0 s (the default) rather than 9.5 s: 9.5 s adds one more loss (S104) for 1.5 s of screen time.

## Limits of this estimate
- n = 31 (23 judged): ±10-15 points; treat the numbers as an order of magnitude.
- The data are **dialogue** takes (a talking face, usually a medium/CU). Silent action takes at 10 s have **not** been
  measured: farmer25 silent clips are 5 s (samples end at 4.75 s). Their 3.5 s window result for reference: 31 of 98
  lead tracks PASS (32 %), 20 + 25 REJECT (`run_below_min` / `median_below_min`), 22 NOT_RUN, i.e. the same low base
  rate, mostly identity-from-frame-0 failures.
- Walking / wide silent shots have smaller faces than dialogue CUs, so the true silent 10 s pass rate is probably lower
  or more often `INCONCLUSIVE_SMALL_FACE`/`NOT_RUN`. First real 10 s silent takes should be judged before the flag is
  set on a full film.
- Counts come from the stored samples re-judged with the current gate code, not from the stored verdicts.

## Recommendation
Keep `world_rules.long_shots` off by default. Turn it on for a pilot sample (3-5 min), generate its silent shots at 10 s,
run the gate with `needed_s = 8` and compare the per-shot REJECT rate to the 5 s baseline before widening.

## Dry compile of a copy of BLACK_PILOT_P0 (inputs: story_bible.json + beats.json, 243 beats)
| | shots | silent | avg silent trim | silent screen time | clips |
|---|---|---|---|---|---|
| `long_shots` off | 243 | 106 | 4.18 s | 443 s | 106 x 5 s + 137 x 10 s |
| `long_shots` on | 243 | 106 | 7.46 s | 791 s | 14 x 5 s + 229 x 10 s |

Under `long_shots`, silent beats that are inserts, reactions, cutaways or close-ups (`shot_role`, "Insert"/close-up
framing, `kf_staging.is_insert_item`) stay 5 s: 14 of the 106 in P0.

**The shot count does not fall (243, not ~160).** The compiler maps beats to shots 1:1. Reaching ~160 shots (one clip
per subtitle cue, as in the published film) needs beat merging at ingest / in the preprod chunker: P0 has 137 dialogue
beats against 94 dialogue cues, and 106 silent beats with a median source span of 19.5 s. That is a separate follow-up,
not part of this branch.

Note: every P0 silent beat carries a legacy `target_trim_duration_s` of 2-5 s, so under `long_shots` a bare trim below
6.5 s is read as that default and replaced by 8.0 s; use `duration_s: 5` on a beat to keep it short.
