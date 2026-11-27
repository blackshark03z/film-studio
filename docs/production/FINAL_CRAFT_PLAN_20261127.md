# Final craft plan — 2026-11-27

Source: agy craft study (52 film steps, 13 1st-AD categories, 8 AI-studio techniques, 12 gaps; Owner-run, copy at
`D:/film-work/_astra/agy_report.md`) checked against `GAP_REMEASURE_20261127.md` and the code, then two review rounds
with gpt-6.2-astra (read-only; `D:/film-work/_astra/out_r1.md`, `out_r2.md`). Closed after round 2 as the Owner asked.

## Decisions on the study's 3 strategy questions

| Question | Decision | Why |
|---|---|---|
| Genre focus | Dialogue drama first. Action tools (V2V/pose, 3D white-box, first+last frame) wait until the drama sample ships and the benchmark is green. | Owner's active line is drama; farmer25_s3 is the benchmark bed. |
| Post | Fully automatic MP4 stays the default. OTIO export of the final EDL comes later as a side output; no Resolve round-trip in the run. | Mass-production target 5-10 wall min per film minute. |
| Voice | Native audio stays default. ADR / post lip-sync is a later pilot behind a flag, only for takes whose picture passed and whose words are wrong. | `film_pipeline/production/voice_engine.py` already makes per-shot stems; any new lip-sync provider account or a voice clone is an Owner decision. |

## Study claims corrected by the review
- Stale: S1 mouth negation (#1), treatment scope lock (#11), cast cap (#9), red-eyes lint (#13), insert path (#3),
  blank sign (#10), view gate (#12) are merged on main (flagged; the sample runs them ON).
- Wrong: Muse does more than cut SRT (`preprod.py:530` adaptation brief); Muse QC already measures flicker and checks
  speech with Faster-Whisper (`film_qc_engine.py:2182,2262`) — only AFP `take_judge.py` uses 6 stills; `ref_pack_v2`
  already makes profile/back views on grey (`ref_pack.py:31`); Muse loudness is already per-film configurable.
- Still true: inert gates without preprod data (WP-MF), three scene boundaries, Muse last-frame UNVERIFIED
  (`take_chaining.py:55`), evenly spaced foley, whole-frame grade, J/L capped at 0.26 s, no ADR route.

## NOW — before s3 video (owner session in brackets)
1. Staging final before any still is stamped: handle bindings of beats edited after lock
   (`director_wiring.py:250`), rebuild after items 2-5, then check stills against the final manifest and call
   `keyframe_bindings.stamp_current`. Regenerate the lane spec from the final manifest (63 shots; today's spec pins
   runtime -30 and lists 59). Bible sets `insert_still_v1`, `blank_sign_v1`, `view_gate_v1`. [farmer-sample]
2. WP-MF end-to-end: `finish` carries must_show `plant_beat/payoff_beat/carrier_shot`, exits, prop holder, listener
   anchor into shots; tested from preprod answer to compiled shot. Story facts in narration of a silent shot must be
   readable on screen (s3 S002: $24,800, 30 days, auction); master runs `story_fact_audit --fail-on-missing-high`.
   [model-first-preprod]
3. Crowds as `kind: extra`; lead / identity selection excludes extras (`studio_face/characters.py:17,73`); test on
   B520. [gap-remeasure]
4. Ambience vocal-word lint at compile (`screenplay_compiler.py:1403`); `PHONE` / offscreen tag drives sound
   perspective. [gap-remeasure]
5. Long lines split before send, reusing `dialogue_budget.py` (keeps words, falls back to comma / word boundary),
   then a listener shot carries the L/J part. [presence-edge]
6. `producer_timeout_s` ON for s3 only after the error path waits for PID exit before `lane intake`
   (speed-t branch `lane_runner.py:1915` vs `:989`). [speed-t]
7. Take with lost tracking goes to FLAGGED review with a verdict on the kept span before master (S1 #15 branch).
   [kf-drift-gate]
8. One delivery loudness preset passed to mix and to the sample gate; measure the encoded MP4 (AFP -14 at
   `master_qc.py:53` vs AP1 -16.6). [compiler-mediums]

## NEXT — after the s3 sample ships
9. One `scene_id` boundary for director_pass, blocking, take_chaining and scene_row_review; test a return to a
   location after a time jump.
10. Take review: timecoded performance evidence + verdict file that `assemble` enforces (reuse Muse QC; no Gemini).
11. Benchmark: fixed shot set for regression + one 3-5 min dialogue chapter for speed (metric:
    `THROUGHPUT_PLAN.md:155`, wall minutes per accepted film minute, first pass and total).
12. A1+ preprod fields: `story_day`, scene `value_shift`, `knows/reveals`.
13. J/L from real speech timestamps in `master_assembler`; per-scene colour from `color_mood` with skin protection.

## LATER — after drama is stable
OTIO export; first+last frame only where the provider registry says supported; V2V / pose; 3D white-box previz;
video-to-foley; VFX inpainting / sign replacement; SDH and multilingual subtitles; C2PA CA signer; ADR pilot.

## Dropped
New profile/back view generator (`ref_pack_v2` has it); a separate Vosk pass (Faster-Whisper already runs).

## Owner-reserved points in this plan
ADR pilot provider account and any voice clone; sample acceptance. Everything else is delegated (OWNER_POLICY).
