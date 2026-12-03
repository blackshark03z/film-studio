# Pre-ship-2 fixes (STATUS plan step 4), 2026-12-03

Coordinator plan. Four work packages (WPs), each in its own worktree and branch from main 63ef69ae. Workers report to
the coordinator; the coordinator reviews every diff, merges to main and pushes. Evidence for each defect:
`D:/film-work/ship1/defects.md` (D61, D66-D71), `projects/farmer25_ship1/_review/COORDINATOR_CREATIVE_REVIEW_ship1e.md`,
`docs/production/SHIP_RUN_20261201.md`.

Common rules for every WP:
- Never touch films/, projects/ (read-only evidence only), accounts, leases, cookies, .env, uv.lock, the real
  `~/.afp/*.sqlite3` (copy to a temp dir to replay). No real Muse send. No Gemini API. Never print account ids,
  emails, proxies, tokens.
- Focused tests only (`python -m pytest -q -p no:cacheprovider <files>`, `PYTHONPATH=src`). Known hang:
  `test_gate_sync::test_deliver_syncs_film_json_gates_and_reuses_archive`, do not run it.
- Commit on your own branch (explicit paths, English message). Do not merge to main, do not push, do not edit
  `docs/drama/STATUS.md`.
- Report (to the coordinator, and in `docs/production/PRE_SHIP2_FIXES.md` is NOT yours: put your handoff in the
  report message): branch + HEAD, files changed, decisions + why, test commands + short output, open items.
- Risky WPs (A, C) run ONE Codex review round before reporting: `bash ~/.claude/bin/codex-review.sh <worktree>
  <prompt.md> <out.md>` (default astra high). Prompt must say: "Skip style. Only real bugs/risks, each with
  file:line and evidence." Read out.md only on exit 0; fix confirmed findings; list rejected ones with the reason.
  Codex quota out: say so in the report.

## Measured facts the briefs rely on (coordinator, read-only, 2026-12-03)
- D70: `_paid_renders` on the ship1 ledger returns S013 8, KF_S041 6, KF_S007 6, S025 6, KF_S013 6. The counter is
  right; the ceiling is wrong: `_render_cap` uses `max_attempts_per_shot (6) x vslots (2) = 12` for video and
  `6 + aspect_redos` for stills (`lane_autopilot.py:1835-1856`).
- D61: 14 ship1 jobs are AMBIGUOUS with broker_settled=1. 12 have every ledger attempt RESOLVED and every broker
  reservation RELEASED, yet `_custody_default` (`lane_autopilot.py:3215-3260`) returns JOB_NOT_SETTLED because the job
  state is not REGISTERED/FAILED/NOT_SENT. 64fc7573c672: ledger RESOLVED but 1 reservation still RESERVED.
  5a9ea04152ca: ledger PENDING_SEND x4 (must stay not clear).
- "if if" comes from the source SRT (`input/farmer_ch05_06.srt:199`) and is copied verbatim into the shot prompt
  ("the character says verbatim: ...") and the master SRT. Cue text = script tokens, cue times = Whisper words
  mapped proportionally (`delivery_packager.py:250-345`); no overlap clamp, no max duration.

## WP-A `ship2-custody-cap` (lane_autopilot.py; risky: Codex round)
D70 decision (coordinator): SHIP_STOP_LINE "2 attempts per still/take" = at most 2 paid send rounds per item.
- New spec key `max_render_rounds` (default 2, min 1). Ceiling for an item = `max_render_rounds x k`, k = the takes
  one attempt of THAT item carries (stills 1; video: the item's own takes per attempt from takes_policy, not the
  global vslots). Stills `aspect_redos`: at most 1 technical aspect redo outside the cap, recorded; the rest count.
- `max_attempts_per_shot` stays the budget for unpaid failures (NOT_SENT, FAILED_TERMINAL, outage refunds). Raising
  it never raises the paid ceiling.
- Same ceiling on every path that can send: pick, requeue (`--requeue`), in-run replan / new shot version, repair
  re-key. Counted from the film ledger across runs and shot versions (as `_paid_renders` does now).
D61 decision: `_custody_default` treats job state AMBIGUOUS as settled only when ALL hold: broker_settled=1; no
blocking ledger attempt of the job or its shots (existing check, keep it first); no child with delivered evidence
that is not REGISTERED (clip_sha256 set, or a result zip / verified clip on disk) -> new code
`AMBIGUOUS_RESULT_UNREGISTERED`; no RESERVED reservation; no custody journal hold. Find why 64fc7573c672 keeps a
RESERVED reservation after its ledger resolved; if an official close path leaves spent-0 reservations RESERVED, fix
that path (it is the stage that missed it).
Invariants (tests for each):
1. No item ever gets a paid render beyond its ceiling, on any path, across resume, requeue, new run_id, new version.
2. An unreadable ledger still stops (STOP_HELD), never sends.
3. 5a9ea04152ca-type jobs (ledger PENDING_SEND) stay not clear; a job with an unregistered delivered result stays not
   clear; RESERVED reservation stays not clear.
4. `pause_if_safe` and the final audit CUSTODY_OPEN use the same predicate.
5. Outage refunds still never count toward either budget.
Acceptance: replay on copies of the real ship1 ledger / jobs DB / broker DB: S013, S025, KF_S007, KF_S013, KF_S041
would have been CAPPED at their ceiling; the 12 settled AMBIGUOUS jobs are clear; 5a9ea04152ca is not.

## WP-B `ship2-srt-timing` (delivery_packager.py, screenplay_compiler.py; low risk)
- Compiler, inside `dialogue_speech_only_v1`: collapse an exact immediately repeated word in a spoken line ("if if"
  -> "if"; tokens equal ignoring case, no punctuation between, so "no, no" stays). Record each change in the compile
  report. The prompt and the SRT then carry the clean line.
- SRT cues (Netflix English Timed Text Style Guide: max 7 s per event, min 5/6 s, 2-frame gap between events,
  reading speed max 20 chars/s adult): end = min(last word end + 0.5 s hold, next cue start - 2 frames, start + 7 s);
  extend a too-short cue to 5/6 s only if the gap allows; never overlap, across shots too (sort, clamp). If a cue
  would exceed 20 CPS after clamping, split it at a word boundary or log a warning.
- Fixtures from the ship1 master SRT: cue 11 ("And if if"), cue 17 (9.3 s for 4 words), cues 18/19 (overlap
  3:55.485 < 3:55.745). Add tests; existing SRT tests must still pass (`test_srt_export.py`,
  `test_wp_q_delivered_srt.py`, `test_sdh_v1.py`, `test_post_defects_2611.py`, `test_post_hardening_h1h2.py`,
  `test_v4_post_and_delivery.py`, `test_d63_dialogue_speech_only.py`).

## WP-C `ship2-still-continuity` (still stage gate; risky: Codex round; Opus)
Defect class (D66-D68 + prop custody): keyframes that contradict the shot design or the scene pass still QC, and the
video follows them. Stage that missed it: still QC / still review (no check of a keyframe against opening_state,
action, time of day, wardrobe, props, location). Scene-row review (`scene_row_review_v1`, `scene_row_review.py`) caught
3 of them only after video.
Build behind flag `still_continuity_v1` (story_bible world_rules; OFF on main, ON for ship run 2):
1. Prevention: check that `time_of_day_lock`, wardrobe (`character_state.wardrobe` / `wardrobe_override`) and prop
   holder (`props_ledger` / `prop_states`) reach the still prompt of every shot in the scene; add them where missing.
2. Detection, model-first: before any video of a scene is sent, a model judge (reuse the scene-row review /
   inrun_judge machinery; no Gemini) reviews the scene's keyframe row against each shot's opening_state (who, where,
   screen side), action, time of day, wardrobe, prop holder and location, plus continuity with the previous shot.
   Code builds the contact sheet and the field list; the model gives PASS / RESTAGE per keyframe with the reason.
3. RESTAGE -> the still is redrawn through the existing still redo route with the reason added to its prompt, inside
   the WP-A render cap. Still RESTAGE at the cap -> FLAGGED with the reason, reported; never passed silently, never
   sent to video.
Invariants: flag OFF = byte-identical behaviour; no video send of a shot whose keyframe is RESTAGE or unjudged while
the flag is ON; a judge error/timeout = not PASS (fail closed, reported), not a stop of the whole run; no new hand
step (runs inside the autopilot). If you must touch `lane_autopilot.py`, keep the change small and name the
functions in your report (WP-A edits the same file in another worktree; the coordinator merges).
Acceptance: replay on the ship1 keyframes (read-only) S026__dp_travel1 (D66), S059 (D67), S023 (D68), S038/S042
footlocker, the S015 keyframe (cup), the night barn run with daylight / costume drift -> RESTAGE with the right reason;
3 clean ship1 scenes -> PASS. One real judge call per fixture at most.

## WP-D `ship2-coverage-variety` (preprod shot design; Sonnet)
Defect: repeated two-shot/OTS pair for ~40 s, the same porch framing reused 5 times, near-identical centred mediums,
83 s with no new setup (creative review RHYTHM 0, COMPOSITION 1). Stage that missed it: shot design / director round
(no measure of setup repetition). Build behind flag `coverage_variety_v1` (OFF on main, ON for ship run 2):
- Code measures per scene from the planned shots: runs of >= 3 consecutive shots with the same shot size and framing
  and subjects; a setup (size + angle + subjects + location) used > 3 times in a scene; a dialogue exchange of >= 4
  shots alternating only two setups; >= 20 s of planned screen time with no new setup.
- The findings go into the existing director round as findings the director must answer (vary size or angle, add an
  insert / reaction / cutaway). The model decides the fix; code only measures. It never adds a director round (cap 2,
  no-progress stop unchanged); findings still open after the last round go in the preprod report as WARN.
Invariants: flag OFF = byte-identical; never blocks preprod; works with `preprod_patch_per_beat_v1` ON.
Acceptance: run the measure on the ship1 preprod output (read-only) and show it flags the two-shot/OTS run and the
porch framings named in the creative review; unit tests for each rule.

## Ship run 2 (step 5) notes
- Flags ON: `lane_stability_v1`, `preprod_patch_per_beat_v1`, `dialogue_speech_only_v1`, plus `still_continuity_v1`
  and `coverage_variety_v1` if WP-C / WP-D merge. Spec: `max_render_rounds` 2, no `max_attempts_per_shot` above 3.
- Any master-path shot left FLAGGED or CAPPED: stop and report; `--allow-missing` is a hand edit under criterion 1.
