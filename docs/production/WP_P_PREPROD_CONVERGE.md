# WP P - preprod converges (handoff, 2026-11-30)

Plan: `SHIP_STABLE_PLAN_20261129.md` step 1 section 3. Causes: `RETRO_20261129.md` sections 3, 5 and 7.
Branch `claude/wp-p-preprod-100c24`. Not merged, not pushed.

## Verdict (round 4b, arm b5, runtime -47 = a69478d5)

**BLOCKED, 0 director rounds applied. S1 open 19 (code 12 / lens 7), S2 36.** The director answer r01 was rejected
3 times. The last 2 rejects are the same RED vs must_show conflict on B002 that b4 hit (open defect 1, round-4 defect 3,
now seen in 2 arms). Attempt 1 left B002 RED (hand on the county notice) and added PRESENCE_CUT_HIDDEN on B033 plus a prop with no
size. Retry 1 fixed all 3, but taking the hand off B002 also took the notice out, so it failed film-wide
MUST_SHOW_UNSHOWN. Retry 2 put the notice back under the hand, and B002 was RED again. With `MAX_REJECTS` reached, no
director patch was applied. There was no review r01, and so nothing for the verify pass to check. The 19 S1 are the r00
findings as they stood.

The run is unmodified: fresh copy (`stage_b5.py`, the b4 recipe), no hand edits, no counter resets. Per the
coordinator, retry 2 was the last attempt; no retry 3 and no new arm.

| Wall (4.2 film min) | s | min | min per film min |
|---|---|---|---|
| Preprod only, **raw** (t0 -> BLOCKED, operator gaps in, both director retries in) | 1096 | 18.3 | **4.35** |
| Preprod only, estimated (critical-path agent time 956 s + 8 `auto` runs at about 10.6 s each, the b4 average) | ~1041 | 17.4 | ~4.1 |

| Wave | Critical-path agent | Result |
|---|---|---|
| r00 CH01 lenses (3) | 44 s | 4 answers rejected |
| r00 CH02 lenses (3) | 22 s | |
| r00 retry 1 (4 answers) | 34 s | story_flow CH02 rejected again |
| r00 retry 2 (1 answer) | 26 s | accepted |
| director attempt 1 (Opus, 102 ops) | 590 s | rejected, 3 errors: ops[77] prop size; B002 still RED; B033 new PRESENCE_CUT_HIDDEN |
| director retry 1 | 122 s | rejected, 1 error: film-wide MUST_SHOW_UNSHOWN (county notice) |
| director retry 2 | 119 s | rejected, 1 error: B002 still RED -> BLOCKED at `MAX_REJECTS` |

The director takes 831 s of the 1096 s (76 %). The lens waves still run per chapter (open defect 6).

Open S1 (19, r00):
- code (12): LOOK_TOKEN_DRIFT B002, B046; PRESENCE_CUT_HIDDEN B007, B009, B015, B032; STORY_DAY_ORDER B028;
  MISSING_CARRIER B001, B002, B019, B042, B060.
- story_flow (4): PROP_CUSTODY B005; TIME_OF_DAY B011; UNEXPLAINED_EXIT B027; UNESTABLISHED_PROP_KEY B043.
- generability (3): PROP_STATE_PADLOCK B043; PROP_STATE_GLOVES B046; CROWD_MULTI_STEP_MOTION B028.

Command: `source wp_p_rt47.env && $RTPY -m muse_studio.cli preprod auto D:/film-work/wp_p_arms/b5 --audio-mode
native_drama --cinematic-cutaways --wave-size 6 --max-rounds 1` (8 runs, logs `b5_run1..8.log`, `b5_t0.txt`,
`b5_tend.txt`).

### Round 4b changes (coordinator decision on b4)

1. **Lens-only verify pass after the last director round** (`preprod_review.verify_*`, hook in `auto_step` at the
   round cap). It covers the beats the last review wrote after the lenses saw them: its `lens_patch_rNN` ops plus its
   restage. There is one task per lens, in one wave. A lens may only close a listed open row (by key, with a reason)
   or report new findings on those beats. An S1-class WARN becomes HARD, as in the review. It never patches and
   never tasks the director. An answer rejected twice is skipped, and that lens's rows stay as they were. Applying is
   idempotent: when `review_gate` rebuilds the report, the answers on disk close the same rows again, with no new
   agent call. The answer file name carries the view digest, so a late answer for an earlier view is never read. A
   closure from an earlier view reopens when the current answer keeps the row.
   **Behind `world_rules.preprod_verify_v1`, default OFF** (coordinator, before merge: it never ran live). Off,
   `auto_step` at the round cap gives the pre-4b verdict ("N director rounds done") and writes no verify file.
2. **Why B010 and B044 got no patch.** The director was never tasked: both were new r01 rows, and the round cap had
   been reached. The pipeline's fault was the classifier. A bare `PROPS?` in `_S1_WORD` made HAND_ON_SMALL_PROP and
   TEXT_NUMBER_ON_PROP S1, so `_s1_judge` promoted the lens's WARN advisories to HARD. Both beats are must_show
   content, so the lens was right to give no patch. Fix: PROP is S1 only together with STATE; CUSTODY stays S1 on
   its own word. Blast radius over every review report in `wp_p_arms` (165 classes, 467 lens rows): 20 classes / 30
   rows flip from S1 to non-S1, all of them hands-on-small-prop or text-on-prop generability classes (plus
   UNFRAMEABLE_PROP x1 and GARBLED_ACTION_PROP_PLACEMENT x1). A row the lens itself wrote as HARD stays HARD. Every
   PROP+STATE and CUSTODY class stays S1.
3. **b4 copy check (`b4v`, gate run directly, 0 director calls).** 16 verify beats, 3 Sonnet answers in one wave,
   20 s, 0 rejects. Closed 4: 3 of the 5 (story_flow PROP_CUSTODY B005 and B028, UNEXPLAINED_APPEARANCE B035) plus
   generability TEXT_ON_SCREEN B019. PROP_STATE_PADLOCK_JUMP B043 and HANDS_SMALL_PROP_STATE_CHANGE B046 stayed open.
   New: 5 findings, 4 of them S1 that the r01 patches introduced. Continuity and story_flow both flagged PROP_CUSTODY
   on B019 (the restaged beat puts the phone on a tripod, while its action_summary keeps it below the frame).
   Generability flagged OPENING_STATE_VS_ACTION on B027 and B035 (the patches wrote a mid-motion or contradicting
   opening_state). The fifth was FAST_MULTI_STEP_MOTION B051 (WARN). S1 went 7 -> 8, still BLOCKED. **So the "5
   closures" hypothesis holds for only 3 of 5, and the pass exposes defects the patches themselves add.** This check
   ran on d9618bff, before the Codex r4b fixes, which do not change what a lens answer closes.
4. **B012 lens flip-flop** (RED / AXIS_MISMATCH / RED in b4): logged as an open defect only (defect 3), not chased.

## Round 4 (arm b4, runtime -46 = 66a72c74), superseded by round 4b

**BLOCKED after `--max-rounds 1`. S1 open 7, code 0 / lens 7.** No accepted patch added a code S1. Round 3 had 4 new
PRESENCE_CUT_HIDDEN; this time the accept gate rejected them inside the round (B014, B034, B038, B059 in director
attempt 1). All 7 open S1 are lens-model judgments on the r01 pass, and with `--max-rounds 1` no director round
follows to answer them.

The run is unmodified: fresh copy of the pre-round-1 inputs (`stage_b4.py`, same recipe as b3), no hand edits of any
answer, no counter resets, nothing carried over from b3r.

| Wall (4.2 film min) | s | min | min per film min |
|---|---|---|---|
| Preprod only, **raw** (t0 -> BLOCKED, operator overhead in) | 1009 | 16.8 | **4.0** |
| Preprod only, estimated (critical-path agent time + `auto` runs; 106 s operator gaps out) | 903 | 15.0 | 3.6 |

The estimate is the raw time minus the gaps between an agent finishing and my next `auto` call. It adds up the slowest
agent of each parallel wave (786 s) and the 11 `auto` runs (117 s).

| Director answer | Wall (agent) | Tool calls | Result |
|---|---|---|---|
| attempt 1 | 397 s | 3 | rejected, 5 errors, all printed: B002 still RED (hand on the notice); new PRESENCE_CUT_HIDDEN on B014, B034, B038, B059 |
| retry 1 | 109 s | 4 | rejected, 1 error: film-wide MUST_SHOW_UNSHOWN (the county notice left no beat after the B002 fix) |
| retry 2 | 88 s | 4 | accepted |

- The director answer is about 2x faster than round 3 (593 s total vs 1180 s). The task now carries the enum spec and
  asks for a patch-only answer. Attempt 1 had 0 schema/enum errors (round 3: 7 of 8 errors were schema).
- Every error went back at once: the WAIT line and the task listed all 5, and the retry fixed all 5 in one go.
- Lenses: r00 and r01 each ran as two serial waves of 3 (CH01, then CH02), even with `--wave-size 6` (open defect 7).
  r00 19-45 s, r01 19-32 s per answer. 5 retries in 3 waves, 9-18 s each. generability CH01 was rejected 3 times on
  B012, flipping between RED and AXIS_MISMATCH (open defect 2). 3-4 tool calls per answer.
- **The tool limit was enforced by the prompt only, again.** This session cannot spawn `preprod-answerer`: the agent
  type list is fixed when a session starts, and the definition (78f8bfa1) is newer than this session. All answers came
  from general-purpose agents told "Read and Write only". Every answer made 3-4 tool calls, and none ran the pipeline.
  A new session gets the type.

r00 -> r01: 57 keys (S1 21 / S2 36) -> 16 (S1 7 / S2 9); 52 cleared, 5 repeat, 11 new. 3 S2 waived by the director.

Open S1 (7, all lens). **Every lens wrote these as WARN except B046 (HARD).** `_s1_judge` promotes an S1 class to HARD
whatever severity the lens gives. **Correction (round 4b):** the 5 S1 rows on B005, B028, B035, B043, B046 each carried
a patch, but their own patch was **refused as a clash** (`_CLASH_NOTE`): the r01 gate applied another lens's patch to
the same beat field instead (continuity on all 5, plus generability on B028; `lens_patch_r01.json`). The beats were
changed after the lenses saw them, and nothing reviewed them again. B010 and B044 have no patch (cause in round 4b).

| Key | vs r00 |
|---|---|
| story_flow PROP_CUSTODY B005 (the mug appears with no handover) | repeat; own patch refused as a clash, another lens patch applied |
| story_flow PROP_CUSTODY B028 (Bryce's belt is missing in B028 and present from B030 on) | new; own patch refused as a clash, another lens patch applied |
| story_flow UNEXPLAINED_APPEARANCE B035 (Bryce sits in B034, stands in B035) | new; own patch refused as a clash, another lens patch applied |
| story_flow PROP_STATE_PADLOCK_JUMP B043 (padlock already open, the unlocking is never shown) | new; replaces r00's B043 KEY_UNPLANTED + PROP_STATE_CHANGE_MID_SHOT; own patch refused as a clash, another lens patch applied |
| generability HAND_ON_SMALL_PROP B010 (hand tightening on the mug, must_show beat) | new; no patch |
| generability HANDS_SMALL_PROP_STATE_CHANGE B046 (bare hand into a glove) | new key; same defect as r00's PROP_STATE_CHANGE_MID_SHOT B046; own patch refused as a clash, another lens patch applied |
| generability TEXT_NUMBER_ON_PROP B044 (patch number, dog tags) | new; no patch |

The continuity lens flagged B005 and B028 in r01 too, and B035 under another class. It also wrote WARN with a patch for each.

M9 (re-task design) was not done. Convergence is blocked by lens judgments, not by the re-task format.

Command: `source wp_p_rt46.env && $RTPY -m muse_studio.cli preprod auto D:/film-work/wp_p_arms/b4 --audio-mode
native_drama --cinematic-cutaways --wave-size 6 --max-rounds 1` (11 runs, logs `b4_run1..11.log`, times
`b4_times.txt`).

## Round 3 (arm b3/b3r, runtime -45 = 78f8bfa1), superseded by round 4

**Done-criteria NOT met. Verdict BLOCKED after `--max-rounds 1`. S1 open 7 (code 4 / lens 3): a regression from
round 2 (b2 ended with 3; round 1 arm b with 12).** The cause: the accepted director patch created 4 new
PRESENCE_CUT_HIDDEN, and no gate checks for new ones (open defect 1).

The only unmodified run of the round-3 protocol is b3, and it ended BLOCKED at the director reject cap (operator error,
see below). The b3r result comes from a hand-edited copy of b3.

Speed is better than b2 and still far from the 2.0 target. The clean path is an **estimate** stitched from b3 and b3r,
not one measured run:

| Wall | min | min per film min (4.2 film min) |
|---|---|---|
| Preprod only, clean path, estimated (operator overhead out) | 23.6 | **5.6** |
| Same, including the bible/chunk agents (406 s) | 30.3 | 7.2 |
| Preprod only, raw (operator overhead in) | 29.7 | 7.1 |
| Raw, including bible/chunk | 36.5 | 8.7 |

The director is the wall. It takes 1180 s of the 1413 s clean path (84 %).

| Director answer | Wall (agent) | `auto_state` wall_s | Tool calls | Result |
|---|---|---|---|---|
| attempt 1 | 908 s | 684 s | 3 | rejected: 7 schema/enum errors + 1 HARD (B029 AXIS_MISMATCH) |
| retry 1 | 134 s | 138 s | 7 | rejected: B010 must_show beat left unchanged (must_show gate) |
| retry 2 | 138 s | 144 s | 6 | accepted |

- b2's director took 1440 s and 99 tool calls (dry runs). The no-pipeline rule worked: 3-7 tool calls per answer, all
  of them Read/Write.
- **The limit was enforced by the prompt only, not by tools.** The answer agents were general-purpose subagents. Their
  prompt says to use only Read on the task and Write on the answer path, and forbids shell, `preprod finish/review`
  and dry runs. The tool-limited agent definition `.claude/agents/preprod-answerer.md` (Read/Write only) exists but was
  not used: this session's agent-type list did not include it. The next run should spawn `preprod-answerer`.
- The 908 s is now pure output. The answer is about 110 ops / 30 KB. The answer file was written at 684 s, and the agent
  spent about 224 s more before it returned (final message).
- Lens answers: r00 6 in parallel, 58-72 s; r01 6 in parallel, 31-39 s; retries 11-37 s, 3-4 tool calls each.
  `--wave-size 6` ran all 6 lenses of both chapters in one wave.

Clean path = t0 -> director task (140 s) + director 908 + 134 + 138 + 2 code runs + r01 lenses (51 s) + r01 retries
(25 s) + last run (7 s).

Operator overhead is excluded from the clean path and included in raw:
- In b3 I fixed the director's errors one per retry. I read only the WAIT line, which shows `errs[0]`, not the task's
  full rejection list. Two of those fixes I applied by hand (mode drive -> vehicle, prop size). This burned the 3-reject
  cap: b3 BLOCKED, director rejected 3 times.
- I copied b3 to b3r, reset the director reject count to 1, and removed the two operator-caused answer rows.
- Director attempt 1 answered b3's task. The retries answered b3r's task, whose findings differ: the r00 rerun added
  the B010 must_show finding.
- The accepted director answer still carries my two hand edits: ops[69] location_graph mode `vehicle`, and ops[88]
  prop size "(30 cm)". So the accepted patch is not 100 % agent-written.
- The copy changed the MF2 fingerprint (it hashes paths), so finish and review r00 ran again in b3r (+6 lens answers).
- The usage-limit stop (15:28-19:02) is also excluded.

What closed:
- **B032 PRESENCE_CUT_HIDDEN closed.** All 5 r00 PRESENCE_CUT_HIDDEN closed (B007, B009, B015, B032, B059).
- **must_show -> director path works mechanically.** r00 lens S1 generability HANDS_ON_SMALL_PROP B010 (must_show, no
  lens patch) went into the director task. The must_show gate rejected the retry that left B010 unchanged. The next
  retry rewrote B010 and that finding cleared. **B010 is still not closed:** a story_flow S1 opened on the same beat
  after the rewrite.
- B046 was not a must_show lens S1 in this run's r00, so that half of the brief's item 2 was not exercised.
- r00 -> r01: 48 of 53 keys cleared, 5 repeat, 12 new.

What is open (S1, 7):

| Key | Origin |
|---|---|
| code PRESENCE_CUT_HIDDEN B014, B033, B034, B038 | **new**: introduced by the accepted director patch (open defect 1) |
| story_flow PROP_CUSTODY B005 | repeat from r00 (the mug) |
| story_flow ACTION_BEFORE_OPENING_STATE B010 | new: follows the director's must_show rewrite of B010 |
| story_flow PROP_STATE_GLOVE_ALREADY_ON B046 | new (the glove) |

| | arm b3r (round 3) | arm b2 (round 2) | arm b (round 1) |
|---|---|---|---|
| verdict | BLOCKED | BLOCKED (exit 8) | BLOCKED (exit 8) |
| S1 open at end, code / lens | 7 (4 / 3) | 3 (1 / 2) | 12 (6 / 6) |
| r00 keys (S1/S2) | 53 (17/36) | 54 (19/35) | 62 (23/39) |
| r01 keys (S1/S2); new / repeat / cleared | 17 (7/10); 12 / 5 / 48 | 9 (3/6); 6 / 3 / 51 | 25 (12/13); 13 / 12 / 50 |
| director: answers, wall, tool calls | 3 (2 rejected); 908 + 134 + 138 s; 3 / 7 / 6 | 1; 1440 s; 99 | 2 (1 rejected); ~15 min first |
| wall preprod only, min per film min | 5.6 clean / 7.1 raw | 7.5 | 4.98 |

Setup: fresh copy of the same pre-round-1 inputs (`D:/film-work/wp_p_arms/b3`, then `b3r`). Sonnet lenses, Opus
director, 0 Muse sends. Command:
`source wp_p_rt45.env && $RTPY -m muse_studio.cli preprod auto D:/film-work/wp_p_arms/b3r --audio-mode native_drama
--cinematic-cutaways --wave-size 6 --max-rounds 1`.

Round 2 (b2) detail - the per-gate catch table and the director-task trim measurement - is in the git history of this
file (cf7a7a2a).

## Commits

| SHA | What |
|---|---|
| `96bfefb2` | Main fix plus Codex r1 and r2 fixes. Model-patched beats are never templated (B012). P1-4: a still-row rebuild demotes PASS to STALE before drawing and stops on an unreadable verdict file. `--max-rounds` (default 1, persisted in auto_state, 0 honoured). P1-1 project delete path traversal. P1-2 bench_report `--json` through an alias. |
| `8cbcb90a` | A beat is protected only if a patch wrote one of `preprod.RESTAGE_FIELDS` (action_summary, opening_state, framing, staging). Scene-wide metadata ops (scene_blocking, character_state, story_day) had marked every beat as patched and switched restage off entirely (66/66 in the recompile on runtime -42). **Not Codex-reviewed** (it came after the 2-round cap). |
| `bc497bc5` | Round 2. Every director patch and lens patch is rated at accept time (`red_gate`, `_patch_red`). Director patches get the new-HARD gate (`hard_gate`, including `__mf_` merge beats). The carrier gate covers dropped story-fact captions and S1 MISSING_CARRIER. The source, whitelist and caption guards run even when op errors exist (one-pass rejection). Per-answer rows are kept in `auto_state.answers`. The possessive is stripped in story-fact names. |
| `4379e8bc` | The S1-only director task (`TASK_S2_DETAIL`, opt-in; default on = unchanged). The carrier gate judges a merged or split beat on the narration it had. Runtime -44. |
| `55134a5c` | Metrics only. Lens wall is taken before the gate rewrites the task (it was negative), accepted lens answers are logged, and a re-judged answer is logged once. The gate feedback is no longer written twice into the task. `test_craft_s2_v1` flag-off byte test fixed: it had failed since 96bfefb2 because it was outside the suite selection. |
| `1dfa435f` | The lens reject cap is counted per review round. It had been counted per film: after 1 round, b2 had 2 rejects on each CH01 lens, so a second round could hit `MAX_REJECTS` on a single reject. |
| `78f8bfa1` | Round 3. Answer agents must not run the pipeline: the task, the WAIT line and `.claude/agents/preprod-answerer.md` (Read/Write only) say so, and the printed subagent prompt allows only reading the task and writing the answer. `presence_gate`: S1 PRESENCE_CUT_HIDDEN stays open (the answer is rejected) while a single still hides the partner. `must_show_gate`: a lens S1 on a must_show beat with no lens patch is listed in the director task, and the director must change that beat's action_summary. Runtime -45. |
| `dad49022` | Codex r3 H1-H4, M5, M7, M8. Gates follow split/merge beats (`_origins`, `_children`). `hard_gate` sees a neighbour-beat and a film-wide HARD, and one merge no longer masks another. `carrier_gate` keeps a caption-only story fact. A failed `set` leaves no half-applied fields. A re-judged answer updates its logged verdict. A no-op lens patch of this review protects nothing. |
| `f21cbebd` | Codex r3 M6. A rejected lens copy never overwrites an earlier round's copy (`_rejected_path`). |
| `45c3519f` | Round 4. The accept gate rejects a director or lens patch that adds any new shot-level HARD (compiled shots + `_presence_hidden_findings`, `shot_code_findings`), not only the pre-existing ones. Every error goes back: the task's Gate feedback and the WAIT line list all of them, plus the previous answer's path. The director task carries the field enums (`enum_lines`) and asks for a patch-only answer. |
| `66a72c74` | Codex r4 H1-H4, M5-M8. The lens gate judges the whole film (not a ±1 window) and a compile failure. `__st_` staging ids map to their source beat. Presence is keyed by beat, class and person. A rejected lens answer's patches are rolled back before the next answer. Code-only review passes the compile options. Errors are no longer cut off. The size example now passes the validator, and `nobody` is listed. Runtime -46. |
| `d9618bff` | Round 4b. Lens-only verify pass after the last director round (`verify_beats`, `verify_prepare`, `verify_gate`, hook in `auto_step` at the round cap): it may only close listed rows or report new findings on the patched beats, never re-tasks the director. A bare prop class is no longer S1 (`_S1_WORD`; PROP counts only with STATE, CUSTODY on its own). |
| `051dfbb7` | Codex r4b H1-H4, M5, M6, Low. Verify answers are bound to the view digest (file name) and the round; a closure from an earlier view reopens; one closure closes one row of a shared key (`_listed`, `#n`); a HARD report of a key is kept over a WARN; the digest covers the whole rendered view; a lost view is rewritten; a replay keeps the `new` count. Runtime -47 is tagged on a69478d5 (docs only after this). |

Runtime tags (local, not pushed):
- `studio-rt-20261129-42` -> 96bfefb2 (superseded, can be pruned).
- `studio-rt-20261129-43` -> 8cbcb90a. The round-1 arms and the recompile ran on it.
- `studio-rt-20261129-44` -> 4379e8bc. Arm b2 (round 2) ran on it.
- `studio-rt-20261129-45` -> 78f8bfa1. Arm b3/b3r (round 3) ran on it.
- `studio-rt-20261129-46` -> 66a72c74 (includes the Codex r3 fixes). Arm b4 (round 4) ran on it. -44 was removed.
- `studio-rt-20261129-47` -> a69478d5 (= 051dfbb7 code + docs). Arm b5 (round 4b) ran on it.

## Decisions and why (round 1)

1. **Patched beats are skipped by restage_red, not templated.** The model already decided their content; a code template overwrote it (B012 got a frame-out sentence instead of the cafeteria phone scene). A patched beat that stays RED is raised as `RED_SHOT_OPEN` (S1) for the next model round. With MF2 on, the finding says which RED family and evidence to remove.
2. **Protection = restage fields only (8cbcb90a).** This keeps restage alive for beats the model never touched.
3. **review_gate protection set** = patched ids from the report, plus beats the current lens changed (restage fields only), plus beats that still carry an earlier harvested lens patch with restage fields. This closes Codex r2 H1 (a lens rerun that overwrites an accepted lens patch).
4. **Resume rules.**
   - A resumed `beats.directed.json` is refused when a patched, non-frozen beat in it carries a `restage_note`. An old template could otherwise reach the compiler (Codex r2 H2).
   - A merged resume unions in the previous report's patched ids (Codex r2 H2).
5. **`--max-rounds` default 1, persisted.** A rerun reads the cap from auto_state, and 0 is honoured (Codex r2 M9).
6. **Bridge decision.** A director-added `__mf_` beat is not protected by its parent's patch. Under MF2 it is restaged as itself. A bridge is a new beat the model wrote, but its restage fields count as patched only if a later patch op writes them, so restage may still template it. In arm a, `B028__mf_merge` was restaged this way. Kept, because skipping it would leave the bridge RED with no round left.
7. **Baseline flags = the s3 flag set + `muse_request_10s: true`.** That is arm b (table below). The prepare-time flags are held at s4 values in both arms, because the arms start from s4's prepared answers.

## Recompile trace (round 1, s4 copy, 0 sends)

Command (on a path-rewritten copy of s4, runtime -43): `preprod finish --audio-mode native_drama --cinematic-cutaways --force`. `--force` was needed because the copy no longer matched the manifest's written hash.

- Replayed patches: lens_patch_r00 .. r03 and director_patch_r01 .. r03.
- 66 beats -> 66 shots: GREEN 48, AMBER 16, RED 2. Patched ids 62/66.
- restaged []. restage_skipped_patched [B005, B010], both RED 'hands on small object' and model-written. In s4 these two were GREEN via the frame-out template; they now surface as RED_SHOT_OPEN.
- B012 has no restage_note. The S012 compiled prompt contains the model text ("…classmate holds up…") and not the template.

## Arms (round 1, preprod-only, 0 Muse sends)

Setup:
- Each arm is a copy of the same pre-round-1 s4 inputs (prepared bible/chunk answers, no auto_state), in `D:/film-work/wp_p_arms/{a,b}`.
- Command: `$RTPY -m muse_studio.cli preprod auto <P> --audio-mode native_drama --cinematic-cutaways --wave-size 4 --max-rounds 1` with `wp_p_rt.env` (runtime -43).
- Agents: lens tasks on Sonnet subagents (6 per round in parallel, about 20-55 s each); director on Opus, as the task asks.

| | arm a (s4 flags) | arm b (s3 flags + muse_request_10s) | s4 reference |
|---|---|---|---|
| verdict | BLOCKED (exit 8) | BLOCKED (exit 8) | BLOCKED |
| director rounds | 1 (cap) | 1 (cap) | 3 |
| active wall min | 23.8 | 20.9 | 52.2 |
| wall min / film min | 5.67 | 4.98 | 12.4 |
| r00 keys (S1/S2) | 65 (19/46) | 62 (23/39) | 73 |
| r01 keys (S1/S2) | 19 (10/9) | 25 (12/13) | - |
| r01 new / repeat / cleared vs r00 | 13 / 6 / 59 | 13 / 12 / 50 | - |
| S1 open at end (repeat of r00) | 10 (1) | 12 (5) | 13 |
| S1 open from code / lens | 6 / 4 | 6 / 6 | - |
| RED shots at end | 3 of 59 | 2 of 78 | - |
| rejected answers | director r01 x2, lens x1 | director r01 x1, lens x1 | - |

Notes on the numbers:
- **Arm a's director needed 3 answers.** The coordinator capped retries at 2, but the pipeline's own `MAX_REJECTS = 3` allows 3 answers before BLOCKED. Two answers were rejected and the third was accepted. To pass the caption guard, that answer dropped two captions: "Bryce" (B001) and "notice" (B002).
- Wall time excludes a usage-limit stop from 07:56:55 to 09:02:25 that hit both arms. Each arm's time = time before the stop + time after the resume.
- The arms start from prepared bible and chunk answers. A full preprod adds those agents: in s4 the estimate was 406 s (`agents_total_est`).
- Time sink: director r01 (Opus, ~90 KB task, 113-116 ops). The first answer took ~12 min in arm a, and arm b's ran ~15 min before the stop. Each rejected answer costs another 1.5-3 min. Lens rounds take ~1 min wall, and finish/compile under 10 s.

Open S1 at the end:
- **arm a:**
  - RED_SHOT_OPEN x3: B010, B046, B061 (model text holds the RED family: "grip on the mug", hands on a pinned prop)
  - OPENING_STATE_UNLISTED_CHAR on `B032__mf_merge` (created by the director's own merge op)
  - PRESENCE_CUT_HIDDEN B058
  - MISSING_CARRIER B002
  - lens: OPENING_STATE_VS_ACTION B017, PROP_CUSTODY B025, MISSING_STEP_OPENING_STATE B046, HANDS_SMALL_PROP B046
- **arm b:**
  - RED_SHOT_OPEN B005, B016 (both written by the r01 generability lens patch: "holding a steaming coffee mug", "dropped")
  - PRESENCE_CUT_HIDDEN x3: B015, B032, B057
  - MISSING_CARRIER B002
  - lens: PROP_CUSTODY B035, B010, B046; PROP_STATE_CHANGE_MID_SHOT B005; PROP_STATE_CONTINUITY B043; PROP_STATE_HANDS_SMALL_PROP B046

**Flag readback.** I diffed world_rules after the first finish against `arm_flags.json`:
- arm a: only `muse_request_10s` and `director_pass` differ (absent in the s4 seed = expected).
- arm b: no diff.

**Lens churn and option (c).** Churn is lower: 13 new keys in r01 per arm, and 50-59 of the r00 keys cleared. Option (c) (the gate counts only code S1 codes; lens findings advisory) was **not run as a separate arm**. Counterfactual from the same open lists: 6 code S1 remain in each arm, so (c) would still be BLOCKED at 1 round. (c) alone does not reach convergence. The code S1 causes below come first.

## Flags per arm (round 1)

Both arms have these on (34):
a1_fields_v1, addressee_v1, blank_sign_v1, blocking_v1, causal_state_v1, chain_fill_v1, character_state_v1, craft_s2_v1, cut_review_v1, gap_g1_v1, insert_still_v1, location_graph_v1, mf_pipeline_v2, model_first_preprod_v1, payoff_v1, persona_v1, presence_edge_v1, prop_holder_v1, ref_pack_v2, review_s1_v1, scene_axis_v1, scene_row_review_v1, scene_turn_v1, set_facts_guard_v1, shot_grammar_v1, silent_mouth_v1, stale_lock_v1, still_scope_v1, take_chaining_v1, take_drift_gate_v1, treatment_scope_v1, treatment_v1, view_gate_v1, wording_lint_v1.

On in arm a only (22):
ambience_lint_v1, beat_merge_v2, foley_on_action_v1, gap_g2_v1, gap_g3_v1, gap_g4_v1, gap_g5_v1, gap_g6_v1, jl_speech_v1, line_split_v1, muse_io_v1, otio_export_v1, pair_side_v1, presence_widen_v1, scene_boundary_v1, scene_grade_v1, sdh_v1, setup_fill_v1, speed_t_v1, take_verdict_v1, trim_by_quality_v1, wave_scheduler_v1.

On in arm b only (2): director_pass, muse_request_10s.

Totals: arm a = 56 on (the s4 seed); arm b = 36 on.

Non-bool s3 rules were not carried into arm b: max_cast_in_frame 3, music none, visual_style / audio_policy.

**Held prepare flags.** These are kept at their s4 values in both arms, because the arms reuse s4's prepared answers: mf_pipeline_v2, persona_v1, addressee_v1, set_facts_guard_v1, a1_fields_v1, craft_s2_v1, gap_g1_v1.

## Open defects (after round 4b; the first is the top blocker)

1. **RED and must_show pull against each other on the same beat. Repeat: 2 arms (b4, b5); this was defect 3 in the
   round 4 numbering.** B002 must show the county final notice. The director fixes one rule and breaks the other:
   hands off -> the notice leaves the frame -> film-wide MUST_SHOW_UNSHOWN; notice back -> a hand lies on it -> RED.
   b4 passed on retry 2 by chance. In b5, retry 2 went back to RED and the round hit `MAX_REJECTS`, so no director
   patch landed (19 S1 open). Retrying again does not fix this, because no stage before the director tells it both
   rules at once.
   **Where it slips through (b5 evidence).** B002 went into the director round with a hand flat on the notice and
   rated only AMBER, so there was no RED_SHOT_OPEN, the rule restage never touched it, and the director task did not
   mention it. The r00 story_flow lens patch wrote "Andre's scarred hand settles flat onto it" into action_summary;
   the opening_state already had "hand rests flat and still on it". `preprod.rate_shot`'s "hand rests on pinned prop"
   family only fires when the prop noun follows the verb. On the same b5 beat: as written = AMBER; opening_state with
   "on the county final notice" instead of "on it" = RED. The director names the notice in full (attempts 1 and 3),
   so `red_gate` (`red_reasons` -> `rate_shot`) rejects its patch for a hand the beat already had.
   **Proposed design change (not built), in the stages before the director patch:**
   - (a) Rating: the pinned-prop family should resolve a pronoun object ("on it", "onto it") to the beat's own
     prop / must_show item, so the r00 rating and the lens-patch gate (`_patch_red`) see B002 as RED. The story_flow
     lens patch is then rejected in the r00 lens wave, which is cheap, and the lens is told why.
   - (b) RED fix for a must_show carrier: `preprod.restage_red` (preprod.py:2188) frames "the hands and the prop out
     of view". When the RED beat is the best or only carrier of a must_show item (`preprod_review._must_show_cover`,
     preprod_review.py:1168, the MUST_SHOW_UNSHOWN rule), restage it as a static insert of the object instead: the
     object in view, at rest, nobody's hand on it, any text on it unreadable. The same rule goes into `_RED_HINT`
     (preprod_director.py:312) and the director task's RED_SHOT_OPEN lines for such a beat: "keep <item> in view,
     untouched; move the hands off it". Today the hint says "the hands and the prop out of view", which tells the
     model to break must_show.
   - Not needed: a change to the order of the gates. Since 45c3519f every error goes back in one reject (attempt 1
     listed 3), and the film-wide must_show check runs on every attempt. The rejects were right; the hint was wrong.
   - Test first: a fixture beat with "hand rests flat on it" next to a must_show prop rates RED; restage of a RED
     must_show carrier keeps the item and takes the hands out; the RED hint for that beat names the item.
2. **Patches add new lens S1 that only a re-review sees.** The verify pass (round 4b change 1) is built and tested,
   but in b5 it never ran live, because no director patch was accepted. On the b4 copy it closed 3 of the 5 target
   rows and found 4 new S1 that the r01 patches wrote: PROP_CUSTODY B019 (the restage puts the phone on a tripod in
   `props`, while `action_summary` keeps it below the frame) and OPENING_STATE_VS_ACTION B027 and B035 (a mid-motion
   or contradicting opening_state). These are director or lens patch quality issues. The verify pass exposes them
   but cannot fix them (by design it never re-tasks).
3. **The RED feedback wording can make a lens go back and forth** (logged only, per the coordinator; not chased).
   The RED gate rates the whole patched beat. Action text the patch left alone can keep the beat RED, but the
   feedback says "rewrite that field". b4 generability CH01 B012 was rejected 3 times: RED ("holds his phone"),
   AXIS_MISMATCH, RED again. A fix would name the field the RED comes from.
4. **`preprod-answerer` is only usable in a new session** (the agent-type list is fixed at session start). b4 and b5
   used the prompt limit.
5. **Codex r3 M9:** one lens schema error still hides that answer's patch rejections.
6. **`--wave-size 6` still runs the lens waves per chapter.** b5 r00: CH01 WAIT, then CH02 WAIT, each with its own
   retry. 4 of the 6 first r00 answers were rejected, and story_flow CH02 twice.
7. **Residual M5:** a no-op lens patch key still goes into `applied`.
8. **Copying a project breaks the MF2 fingerprint** (it hashes paths).
9. **Lens patch write path skips finish** (from round 1, unchanged).
10. Leftover on disk: `D:/film-work/_rt/_retired` (2 small manifest files).

Round 4b: the re-review gap (round 4 defect 1) now has the verify pass, built and tested on the b4 copy but not
exercised live (2 of the 5 stayed open there; see defect 2). Closed: the bare PROPS? S1 promotion (the B010/B044
cause). Round 4 defect 3 (RED vs must_show) is now defect 1, a repeat.

## Test commands (short output)

```
python -m pytest -q -p no:cacheprovider src/muse_studio/tests/test_wp_p_preprod_converge.py src/muse_studio/tests/test_review_s1_v1.py      (repo root)
141 passed
python -m pytest -q src/muse_studio/tests/ -k "preprod or review or director or story_fact or craft_s2" -p no:cacheprovider
796 passed, 3347 deselected (83.4 s)
arm b5: source wp_p_rt47.env && $RTPY -m muse_studio.cli preprod auto D:/film-work/wp_p_arms/b5   --audio-mode native_drama --cinematic-cutaways --wave-size 6 --max-rounds 1        -> BLOCKED, S1 19 (code 12, lens 7), director rejected 3 times
```

## Codex review

- r1 and r2 (round 1, on the first WP P diff and 147aab6d): 9 High, 6 Medium, all fixed in 96bfefb2 (see git history
  of this file for the list).
- r3 (combined post-cap review, gpt-6.2-astra high, one round): scope `git diff 96bfefb2 78f8bfa1 -- src` (8cbcb90a,
  bc497bc5, 4379e8bc, 55134a5c, 1dfa435f, 78f8bfa1) plus `.claude/agents/preprod-answerer.md`. 4 High, 5 Medium.
  - Fixed (dad49022, f21cbebd), each with a test in `test_wp_p_preprod_converge.py`:
    - H1 presence/must_show gates lost split/merge beats.
    - H2 `hard_gate` missed a neighbour-beat or film-wide HARD.
    - H3 one merge masked another merge's new HARD.
    - H4 `carrier_gate` let a caption-only fact be dropped.
    - M5 a no-op lens patch protected a RED beat.
    - M6 a rejected copy overwrote an earlier one.
    - M7 a stale `accepted` verdict in `auto_state.answers`.
    - M8 a failed `set` left half-applied fields.
    - M6 resume counter: over the cap, the count stops at `MAX_REJECTS + 1` (`_bump_reject`).
  - Not fixed: M9, a re-task design change (now open defect 5). No further Codex round (one-round rule).
- r4 (gpt-6.2-astra high, one round, 4 min 9 s, exit 0): scope = the round-4 diff (45c3519f) only, with a stop rule.
  4 High, 4 Medium, all fixed in 66a72c74. Each fix has a test (test_c1-c8 in `test_wp_p_preprod_converge.py`), and
  all 8 tests fail on 45c3519f.
  - H1 the lens gate ignored a compile failure.
  - H2 `__st_` ids gave false rejects.
  - H3 the lens checked only ±1 beats.
  - H4 a (beat, class) baseline hid a new person.
  - M5 a rejected answer's patches leaked into the next answer.
  - M6 errors were skipped or cut at 200 chars.
  - M7 code-only lacked the compile options.
  - M8 the A4-sheet example failed the validator, and "nobody" was missing.
  - No second round (stop rule).

- r4b (gpt-6.2-astra, one round, exit 0): scope = the round-4b diff (d9618bff) only, with a stop rule. 4 High,
  2 Medium, 1 Low, all fixed in 051dfbb7, each with a test in `test_wp_p_preprod_converge.py`.
  - H1 a late answer for an earlier view, or with the wrong round, was applied.
  - H2 a closure from an earlier view stayed after the new answers kept the row.
  - H3 a WARN and then a HARD of one key in one answer dropped the HARD.
  - H4 one closure closed two rows that share a key.
  - M5 the view digest missed bible, shot and must_show changes.
  - M6 a lost view file was not rewritten.
  - Low: a replay reset the `new` count.
  - Codex confirmed: no code row can be closed, no director task is triggered, and every S1 class it was asked
    about is still S1. No second round (stop rule).

## Next step

Round 4b is done. For the coordinator:
- b5 is BLOCKED at 19 S1 with 0 director rounds applied. The blocker is open defect 1 (RED vs must_show on B002),
  a repeat in 2 arms. Per the coordinator's stop rule there was no retry 3 and no new arm. A fix needs the design
  change in defect 1 (the pinned-prop rating resolves "on it", so B002 is RED at r00; a RED must_show carrier is
  restaged and hinted as a static insert, item in view, no hands), and that is the coordinator's call.
- The verify pass is built, Codex-reviewed and tested, but not yet exercised in a live arm. Its b4-copy check shows
  that it closes real fixes (3 of 5) and exposes new S1 from patches (defect 2).
- Wall: 4.35 min per film min raw, about 4.1 estimated; the director is 76 % of it.
- Arm copies are in `D:/film-work/wp_p_arms`: b3, b3r, b4 (unmodified), b4v (b4 copy with the verify pass), b5
  (round 4b, unmodified).
