# Director gap re-measure — 2026-11-27

Question (Owner): are the filmmaking-craft gaps closed, or is something new missing every time?

Baseline: `docs/production/DIRECTOR_DECISION_INVENTORY.md` (106 counted rows, measured on `324f8d44`).
Measured here: `405e2642`. `main` moved to `53a0c373` during the session (compiler Mediums of WP-C/R/I); the dry pass was
repeated on an export of it: 355/355 compiled shots identical, same finding counts. **All `file:line` references are to
`405e2642`** (compiler lines shift by about +14 on `53a0c373`).

## 0. Open items by severity

Scale (Owner, 11-27): **S1** blocks ship (seen at once or story misread; or a pipeline fault that disables a fix or lets
an S1 defect through a gate). **S2** looks unprofessional, story still reads. **T** speed / tooling, ranked by wall
minutes per film minute. **S3** minor or rare. Order below: S1, S2, T, S3.

Grading rules used: effect on screen with today's gates; an item an existing gate reliably blocks is T (S06 is kept in
S1 because axis jumps are a named S1 example); an inert inventory row is graded by its own visible effect, with the
authoring gap itself as one S1 group. Covers all 75 open effective rows (S1 20, S2 24, T 1, S3 30), every line of
`D:/film-work/_codex/GAPS_FOUND.md` (105 lines at classification time), N1-N15 and the risks in
`docs/muse/WP_TAKE_DRIFT_GATE.md`. L-nn = log line; s3 = `projects/farmer25_s3`; DG = drift-gate doc.

### S1 (blocks ship): 15 open fix groups in suggested fix order (group 16 was fixed during the session)

| # | ids | origin | evidence | lightest fix |
|---|---|---|---|---|
| 1 | H19, N6, L39 | PIPELINE | "any mouth movement stays silent" on 120/212 farmer and 36/39 s3 silent-branch shots; AP1 S514 spoke an invented line; screenplay_compiler.py:1213,1461 | `mouth_action` ignores closed / set / negated mouth phrases; silent prompts keep "lips closed" |
| 2 | L71 | PIPELINE | shot_id still binding beats the blocking key, warning only (compiler:1577-1582). s3: BLOCKING_STILL_PREDATES on 59/59 shots because the index is keyed by shot id only, so the warning cannot tell stale from fresh; 27 shots on AP1 | store the blocking key with each binding; on mismatch do not bind (redraw) |
| 3 | H21, N7, L52, L54, L58 | PIPELINE | s3 D22: KF_S002 insert drawn as the wide and passed the still check; keyframe_composer.py:694 | authored inserts use the insert still path (no layout), strip face/gaze/head cues; KF check compares subject size |
| 4 | N1, N2, Q03, S04, H13, Q04, Q08, S10, H07 | PIPELINE | no preprod stage writes the data these gates read: LOCATION_TRAVEL_NO_EDGE farmer 10 / s3 2, no `character_state`, no `blocking.exits` on s3; s3 18 AI-lens findings stay WARN with no patch path (B011 day/night, B021 pop-in, B046 dog, B037/B041 prop custody, B052 exit); directing flags default OFF | preprod answers author location_graph + time_variants + edges, character_state, exits, must_show plant/payoff; `finish` writes the directing flags by default (fits queued WP-MF) |
| 5 | Q09, N9, L32 | PIPELINE | 0/8 s3 props have a holder; PROP_AFTER_REMOVAL 10 on farmer mixes same-word objects; AP1 S522 carried the kitchen-mug clause into the academy (`_match_props`, compiler:794-871, has no location filter; today's farmer/s3 ledgers have beat keys only, so 0 chapter-wide hits) | `holder` per state; filter state/description by location; split prop instances |
| 6 | S08, N3 (L001) | PIPELINE | present character hidden on tight cuts: PRESENCE_CUT_HIDDEN farmer 59, s3 6 (medium tier already fixed) | director_pass widens the tight beat / restage on that warning |
| 7 | Q14 | PIPELINE | CHAIN_ACTION_WITHOUT_SETUP farmer 21 (s3 6), no fill path; director_pass.py:1624-1688 | deterministic setup fill from the previous end state |
| 8 | S06, L73 | PIPELINE | farmer 12 HARD PAIR_FACES_AWAY, all from derived blocking marks (preprod_axis.py:91-121); reverse side is warning-only (blocking.py:394) | when a pair's marks land on one side, assign the opposite side before preflight |
| 9 | H08, N11, L74 | PIPELINE | cast cap never gets a capability lookup (compiler:430-432,494-506; providers/capability.py:88); identity refs capped 2 (3 on blocking wide tier): AP1 S415/S421 drew people from text only (ref_pack.py:352-375, keyframe_composer.py:56) | add `max_cast_in_frame`, pass `capability_lookup`; split wides above the ref cap |
| 10 | H23, F17, L65 | MODEL render + PIPELINE (no check) | AP1 S501 gibberish academy sign on screen 6 s, no still check | blank/off-frame sign clause (or readable insert) + legibility item in kf_check |
| 11 | F06, H04, N10 | PIPELINE | a per-section treatment line, or "not a static camera film", locks the whole film static (causal_state.py:365-378,446-467); farmer scratch 353/353 static; wider since 53a0c373 (also beats authored motion under shot_grammar_v1) | handle section scope and negation in the prose lock fallback |
| 12 | L22, L29 | PIPELINE | unapproved character views used as refs (keyframe_composer.py:509 `_find_view_file`); no gate judges a view (kf_check.py:337) | require approved provenance; identity check against the anchor before use |
| 13 | L43 | MODEL render + PIPELINE (no lint) | AP1 S518, S511-S514 blood-like blotches from "red eyes" wording | compile lint rewrites to "eyes glistening with tears, skin clean and unmarked" |
| 14 | C10, C11 | PIPELINE | only a checklist line in muse-director; no scene-row sheet, no gate, so cross-take jumps pass | script writes the scene-row contact sheet; master step requires a recorded verdict |
| 15 | N4, N5, L82, L84-85, drift-gate risks | N4 MODEL, rest PIPELINE | AP1 S510 / s2 calibration (47 takes, S520 not judged); L82, L84-85; WP_TAKE_DRIFT_GATE.md:3,19-23,29. IN FLIGHT `claude/wp-take-drift-repair-loop` (uncommitted): correction_text not appended; AUTO_SETTLE_TRIM keeps the drifted span. Also check the branch covers: not-judged take passes with a warning only (WP_TAKE_DRIFT_GATE.md:19-23, S520 1/47); flag default OFF (:3) | merge branch; not-judged -> FLAG for review; flag on by default for new projects |
| 16 | L90-91, L94-95 (D2, D7) | PIPELINE | FIXED during this session: 57c7c553, merged on main as 50a495dd (merge not re-measured here) | none; residual is L100-105 |

### S2 (unprofessional, story still reads)

| ids | origin | evidence | lightest fix |
|---|---|---|---|
| F02 (P1) | PIPELINE | `scene_turn_v1` gives the turn the close size and keeps the climax one run (`director_pass.py:1097-1180`); CU 41→11, `is_climax_closeup` 39→31; no push/silence reservation, no preprod WARN | (c) preprod WARN when the climax window flags more than one close run; count `is_climax_closeup` only on close sizes |
| F03 (P1) | PIPELINE | `emotional_curve` read only to find climax ids (`causal_state.py:423`); no per-scene charge drives size/rhythm; turn is the derived peak | (a) per-chapter charge from `emotional_curve` as director_pass size bias |
| F04 (P1) | PIPELINE | `payoff_v1` WARN on `plant_beat`/`payoff_beat`/`carrier_shot` (`preprod_review.py:375-400`, test_wp_j); preprod writes `must_show` as {what, chapter_id} only (`preprod.py:501-509`) | A1: map treatment `motifs[plant,payoff]` onto `must_show.plant_beat/payoff_beat`; WARN unmapped |
| Q05 (P1) | PIPELINE | `adjacent`/`visible_from` → plate prompt sentences (`location_graph.py:362-367`); no graph authored | A1: `adjacent` / `visible_from` in the same step |
| Q06 (P1) | PIPELINE | LOCATION_JUMP conflict fixed (`preprod_review.py:158-182`, regex intercut); no `strand` field (0 hits) | (a) beat `strand`; one axis per strand |
| Q12 (P1) | PIPELINE | `emotion_in`/`emotion_out` 0 hits | (a) scene `emotion_in/out` per lead, reused by the persona cue |
| Q13 (P1) | PIPELINE | `payoff_v1` WARN (`preprod_review.py:375-400`); unauthored, so only MUST_SHOW_UNSHOWN word overlap runs (1→1) | A1: same as F04, plus `carrier_shot` at compile |
| S01 (P1) | PIPELINE | `scene_turn` beat field, default `_peak_score` (`director_pass.py:685-696`, test_wp_f); farmer 13/13 and farmer25_s3 8/8 turns are the derived peak (nobody authors it) | A1: chunk schema asks one `scene_turn: true` per scene |
| S11 (P1) | PIPELINE | turn boost affects close-up choice only; DIALOGUE_NO_MASTER 2, TALKING_HEAD 1, SINGLES_RUN 11, GROUP_SHOT_MISSING 1 unchanged | (c) fill a master/group shot where DIALOGUE_NO_MASTER / GROUP_SHOT_MISSING fire |
| S12 (P1) | PIPELINE | listener fill uses persona reaction rules (`director_pass.py:1410`, `staging.py:279-283`); no decision on words over the listener's face | (a) L-cut: the end of a long line plays over the listener fill |
| S14 (P1) | PIPELINE | unchanged bed per location (`cinema_audio_engine.py:450`); no vocal-word lint; AP1 S522/S523 voiced ambience words; L31 AP1 S522/S523 spoke ambience words (QC catches it as DIALOGUE_MISMATCH) | (c) lint vocal words in the ambience of dialogue shots |
| H16 (P1) | PIPELINE | persona emotion cue only (`persona.py:84`); preprod writes no `performance` (0/55 beats; cue on 2/59 shots) | A1: chunk schema asks one observable `performance` |
| H18 (P1) | PIPELINE | `dialogue_route` 0 hits | (a) compile sets `dialogue_route` from the addressee plan |
| H22 (P1) | PIPELINE | dialogue trim follows the line (`screenplay_compiler.py:1236-1242`): SHORT_LINE_LONG_WINDOW 12→0; silent shots still fixed buckets | (a) silent-shot trim from the number of chain steps |
| H24 (P1) | PIPELINE | light text follows time variant (`location_graph.py:332`); inert without a graph; no practicals | with Q03 |
| P04 (P1) | PIPELINE | `emotion_line` fills only when a mapped emotion word appears (`screenplay_compiler.py:1052`); 2/59 shots | A1: beat `emotion` field so the cue does not depend on word matching |
| W02 (P1) | PIPELINE | prop `holder` schema gate exists; farmer25_s3 0/8 holder, no size field | A1: `holder` + size words (with Q09) |
| F12 (P2) | PIPELINE | unchanged: bible `voice_profile` into prompt; no voice lock before generation (`voice_ref` 0 hits) | one locked voice reference line per character, injected into every dialogue prompt |
| S05 (P2) | PIPELINE | unchanged: weather only in continuity (`take_chaining.py:364-371`); farmer25_s3 36/59 shots | weather inside the time-variant clause (with Q03) |
| S21 (P2) | PIPELINE | unchanged: generability rating only | restage fights to one action per shot |
| S22 (P2) | PIPELINE | unchanged: no `vehicle_id` | vehicles / animals as ledger entries with state |
| C02 (P2) | PIPELINE | unchanged label-equality check (`screenplay_compiler.py:1884`, `director_pass.py:819-825`); farmer25_s3 JUMP_CUT 2 | director_pass changes size when the same subject cuts under 30 degrees |
| C08 (P2) | PIPELINE | unchanged: size drift WARN (`blocking.py:491,525`) | rule on the size sequence per scene |
| C16 (P2) | PIPELINE | super on the first eligible shot, no kind/face-free filter (`master_assembler.py:1250-1268`); AP1 S608; L64 AP1 S608 super ~3 s over an empty yard | skip name supers on non-human and face-free shots |
| L17 | MODEL | 3C probe: a 30-word line triggers a hard reframe mid-clip (QC catches HARD_CUT) | split lines at a sentence boundary before send |
| L70 | PIPELINE | agy S415 rendered tighter than S417; rendered size never compared with planned (BLOCKING_COVERAGE_DESIGN.md §6.1) | WARN framing classifier on the take |
| L72 | PIPELINE | director_pass two-shot bridge not built (BLOCKING_COVERAGE_DESIGN.md §6) | build the bridge beat before lane custody is created |
| DG threshold (WP_TAKE_DRIFT_GATE.md) | PIPELINE | gate trips only at >= 2 rungs; s2 S601/S610 borderline | WARN band below the trip threshold |
| N13 | PIPELINE | s3 D13 prop sheet drew a container; D20 identity anchors over gym/barn backgrounds (open) | plain-background and object-only clauses in reference prompts; reference check |

### T (speed / tooling)

Only the drift analysis has a measured per-clip cost. The other ranks are a judgement, not a measurement:
2 = stalls or blocks a run, 3 = forces a resend or rework, 4 = wasted rounds, seconds or noise.

| rank | ids | origin | wall min per film min | evidence | lightest fix |
|---|---|---|---|---|---|
| 1 | L83, DG cost | PIPELINE | up to 0.65 min per film minute per judged take (computed) | ~6.5 s per 10 s clip (L83); 4-4.5 s per clip (WP_TAKE_DRIFT_GATE.md:30) | analyse at 480x270 |
| 2 | L9 | PIPELINE | not measured; unbounded stall | producer step has no timeout, holds the lease (lane_runner.py:297-310) | step timeout and lease release |
| 2 | L55 | PIPELINE | not measured; one case held 2 h before 88632288 | residual: runner does not take over journals of other rounds | take over dead-owner journals |
| 2 | L4, L5 | PIPELINE | not measured; stall / failed wave | resume loses resend waves; partly registered wave fails TAKE_IDENTITY_EXISTS (lane_runner.py:796-824) | persist dynamic waves; credit registered children |
| 2 | L27, L28, L34, L37 | PIPELINE | not measured; hand steps | no tool binds keyframes_index before autopilot; mixed spec goes stale; no restage verb; 13 shots re-queued by hand | preprod writes the index; views first; restage verb; re-check PASS fingerprints at start |
| 2 | H15, N8 | PIPELINE | not measured; blocks the run | 12 HARD false positives, off-frame eyeline targets (preprod_review.py:129-144) | skip names used only as eyeline / contact target |
| 2 | L88-89 | PIPELINE | not measured; blocks the run | s3 stale chunk answers: 4-5 HARD, D5 unproven | regenerate the chunk answers |
| 2 | L92-93, L98-99 (D8) | PIPELINE | not measured; hand step | lead edit skips RED restage, finish needs --force (preprod_review.py review_gate) | restage after lead edits |
| 3 | L8 | PIPELINE | not measured; full video resend | risky lines have no planned L/J split | split rule in director_pass |
| 3 | L78-81, DG redraw | PIPELINE | not measured; redraws a good keyframe | router sends drift to restage_start_still (WP_TAKE_DRIFT_GATE.md:28) | own defect class: re-send the take with the hold-camera correction |
| 3 | L30 | PIPELINE | not measured; extra still send | residual after 3529102a: still request does not pin aspect | pin aspect in the request |
| 3 | L59, N14 | MODEL | not measured; wasted attempt | KF_S505 returned 1920x1280; s3 D21 3:2 plate | centre crop to 16:9 at intake when the subject fits |
| 3 | L47, L44 | PIPELINE | not measured; failed wave | restage / hand promote reuses a take number (KF_S603 t3) | advance take_index past every indexed take |
| 3 | L48 | PIPELINE | not measured; shot capped | provider restart used the 3rd video attempt (S520) | do not count outages as quality attempts |
| 3 | L57 | PIPELINE | not measured; accepted takes go stale | any prompt change stales accepted takes (S510/S604/S605) | freeze compiled_prompt for accepted takes |
| 3 | L23, L33, L36, L49 | PIPELINE | not measured; false flags, hand promote | identity gate on non-lead / small / profile faces and face-free inserts (S510, S518, S520, S609) | mark unverifiable faces SKIPPED_BY_DESIGN |
| 3 | L62 | PIPELINE | not measured; false HARD | 6 MISSING_ANCHOR_FILE for unused characters | check only characters a shot names |
| 4 | L68, L69 | PIPELINE | not measured; 1 wasted round (L68) | requeue skips the stale check; max_rounds counted across resumes | requeue re-plans; count rounds per process |
| 4 | L3 | PIPELINE | not measured | spec re-run on every BUSY retry (92 runs on one wave) | cache spec per wave fingerprint |
| 4 | L10 | PIPELINE | not measured | blind upload sleep min(90, 3+4 s/MB) (headless_muse_client.py:48-55) | needs real-send proof of a ready signal |
| 4 | L6, L7 | PIPELINE | not measured; manual repair | no prompt-rewrite executor; promote does not rebind first frame (lane_plan.py:353-381) | writer step with dialogue lock; rebind on promote |
| 4 | L18 | PIPELINE | not measured | pointer: lane budget double count, stale-probe NO_ACCOUNT_LEASE (state not re-verified) | verify, then fix in the lane budget |
| 4 | L19, L45 | PIPELINE | not measured | prepared job dir overwritten silently (screenplay_compiler.py:1543-1548); LOW_DISK fails tests | extend the wave guard; pin pytest basetemp |
| 4 | L102-103, L104-105 | PIPELINE | not measured; small hand step | D7 split noise: 2 of 8 flags on the farmer SRT; no-capital tracks flag every overlap | accept; lead rejoins by speaker |

### S3 (minor or rare)

| ids | origin | evidence | lightest fix |
|---|---|---|---|
| F01 (P2) | PIPELINE | unchanged: theme/value_at_stake written (`preprod.py:421`), no consumer | treatment fields theme / value at stake; preprod review WARN when empty |
| F05 (P2) | PIPELINE | unchanged: `colour_script` 0 hits | per-scene colour line from the treatment into plate and keyframe prompts |
| F15 (P1) | PIPELINE | bible `kind` read by gates (`studio_face/characters.py:19-35`, `preprod_axis.py:74`, `framing_gate.py:183`); animal pairs gone (PAIR_FACES_AWAY 14→12); preprod never writes `kind` (word fallback only) | A1: bible schema asks `kind` (human/animal/extra) |
| F16 (P2) | PIPELINE | `pov` 0 hits | scene `pov` field that biases coverage |
| Q01 (P2) | PIPELINE | `sequence_id` 0 hits | `strand` / sequence id on beats (with Q06) |
| Q02 (P2) | PIPELINE | `story_day` 0 hits | `story_day` per scene, in the same step as time_variants |
| Q07 (P2) | PIPELINE | `montage` 0 hits | beat kind `montage` with its own duration rule |
| Q10 (P2) | PIPELINE | `knows`/`reveals` 0 hits | per-scene `knows` ledger; WARN on reveal before plant |
| Q11 (P2) | PIPELINE | `relationship` 0 hits in core | scene `status` pair feeding the persona cue |
| S09 (P2) | PIPELINE | `extras`/`background_action` 0 hits; AP1 B520 crowd listed as a named character | `kind: extra` in the bible; identity gate skips it; background-extras clause |
| S15 (P2) | PIPELINE | unchanged: `sound_cues` stop at preprod/beat_merge (0 hits in compiler and assembler) | `sound_cues` per beat into prompt and mix |
| S16 (P2) | PIPELINE | unchanged: film-wide music policy (`music_in` 0 hits) | cue sheet from the treatment into assemble `--bgm` |
| S17 (P2) | PIPELINE | unchanged: OTS foreground only (`kf_staging.py:88`, `keyframe_composer.py:885`) | one `background_action` per wide |
| S18 (P2) | PIPELINE | unchanged: fade 22, fade_in 1 | `transition_in` per scene, read by the assembler |
| S19 (P2) | PIPELINE | unchanged remote/phone contract | `channel: phone` on dialogue: framing rule and audio filter |
| S20 (P2) | PIPELINE | no per-scene pacing target field | per-scene duration target with WARN |
| H03 (P2) | PIPELINE | grammar camera rules add angle (`causal_state.py:470-570`); preprod authors none | preprod authors camera angle rules |
| H05 (P1) | PIPELINE | no `intent` field on shots; staging purpose / fill reason only | (a) compile writes `intent` (source line / fill reason / turn); WARN empty |
| H20 (P2) | PIPELINE | unchanged: OTS shoulder only | `foreground` field in the layout clause |
| H27 (P2) | PIPELINE | no protected-action field (restage only) | `must_keep` flag on a beat, honoured by restage |
| C04 (P2) | PIPELINE | unchanged: lead/post capped at 0.26 s (`cinema_audio_engine.py:1044,1053`) | J/L split from dialogue timing (edit side exists: master_assembler.py:620) |
| C05 (P2) | PIPELINE | `match_cut`/`action_phase` 0 hits; the roadmap's replacement checklist line is absent | `match_action` field on the cut pair |
| C13 (P2) | PIPELINE | `continuity_exception` 0 hits | `continuity_exception` waiver with a reason |
| C14 (P2) | PIPELINE | no absence decision field | `must_show` accepts an absence |
| C15 (P2) | PIPELINE | SDH / audio description 0 hits | caption track from the sound cues |
| P02 (P2) | PIPELINE | `want_need`/`arc_change` 0 hits | bible want / need field feeding the persona cue |
| P03 (P2) | PIPELINE | `speech_style` 0 hits | bible `speech_style`; lint condensed lines against it |
| P09 (P2) | PIPELINE | no out-of-character check | out-of-character question in the AI review lens |
| W04 (P2) | PIPELINE | unchanged: narration + story-fact audit | witness ledger derived from presence |
| W08 (P2) | PIPELINE | no `world_rules.setting` consumer (0 hits) | era / place clause in location `look_verbatim` plus a review lens |
| L2, L11, L20 | PIPELINE | video refs uncapped (job_dir.py:236-242); ref cap defined 3 times (job_dir.py:51); long view ids DESIGN_ID_INVALID (ref_pack.py) | one shared constant and length check; short-name map |
| L13, L14, L15, L16 | PIPELINE | 3C probe: no T2V without first frame; no text-only ask; runtime venv lacks vosk (L16 is information only) | none until a shot needs it |
| L21 | PIPELINE | qc-audit writes without film_ledger_lock (cli.py:1578) | take the lock on the QC side |
| L24 | PIPELINE | design_exempt clause parsing, fails closed (design_exempt.py:62,90,105) | explicit per-shot `face_exempt` field |
| L26 | PIPELINE | look text 'head kept low' blocked leads; fixed in the AP1 bible only | lint look_verbatim for pose words |
| L42 | PIPELINE | crowd listed as a character compared against one face (B520) | identity gate only for named acting characters |
| L60 | PIPELINE | autopilot ends 'max_rounds used' after a clean round | report DONE when nothing is left |
| L63 | PIPELINE | assemble targets -16 LUFS (master_assembler.py:590,932), sample gate -14 +-1.5; AP1 -16.6 | loudness target flag plus true-peak limiter |
| L66 | PIPELINE | acted night / rain dropped with a speaking clause (accepted fail-safe) | split the clause at the verb |
| L75 | PIPELINE | KF-to-plate check uncalibrated, advisory only; 10 false flags on 276 keyframes | calibrate on side-crop keyframes |
| L100-101 | PIPELINE | D7 residual: lower-case second cue and overlaps under 0.5 s still merge | extend the split heuristic when seen |
| DG hard cut (WP_TAKE_DRIFT_GATE.md:27) | PIPELINE | a hard cut inside a take breaks the reference chain | HARD_CUT gate already covers the cut |
| N12 | PIPELINE | close-up share fell 41 -> 11; effect on screen unknown | watch on the next cut |
| N15 | PIPELINE | skill checklist id 'C12' collides with inventory C12 | rename the checklist id |

### Log lines with nothing left open

- Closed on main: L25 (964a3f24), L35 and L38 (78a73794), L40 (9f138774), L41 (89139fed), L46 (802586fb), L50 and
  L51 (compiler fixes), L53 (902b7574), L56 (26b706f7), L67 (the named test passed on 405e2642, 1 passed in 25 s).
- Information only: L61 (build folders deleted). Headers and pointers: L1, L12, L76-77, L86-87, L96-97.
- Blank lines carry no item. L31 is under S14, L39 / L43 / L52 / L54 / L58 / L65 / L71 / L73 / L74 under S1, L64 under C16.

## 1. Answer

**Not closed.**

| | baseline (`324f8d44`) | now, code view | now, effective view |
|---|---|---|---|
| COVERED rows (of 106) | 18 | 42 | 31 |
| PARTIAL / MISSING / IN-FLIGHT | 52 / 32 / 4 | 46 / 18 / 0 | 52 / 23 / 0 |
| P0 not COVERED (9 rows) | 9 | 2 | 5 |
| P1 not COVERED (44 rows after regrade) | 43 | 26 | 34 |
| **P0 + P1 not COVERED** | **52** | **28** | **39** |

- *Code view*: the flag is on and the data is present. *Effective view*: what a real preprod project gets with all flags on and
  no hand authoring (`projects/farmer25_s3`).
- The "52" includes S14, promoted here from P2. On the original priority list (without S08, regraded here, and S14) the open
  P0/P1 rows went from 51 to 26 (code) and 37 (effective).
- Open P0, code: **Q14, S06**. Open P0, effective: **Q03, Q04, Q14, S04, S06**.
- Open P1, code (26): F02 F03 F06 Q06 Q09 Q12 S08 S11 S12 S14 H04 H05 H08 H13 H15 H16 H18 H19 H21 H22 H23 H24 C10 C11 P04 W02.
- Open P1, effective (34): the 26 above plus F04 F15 Q05 Q08 Q13 S01 S10 H07.
- **11 rows are COVERED in code and inert on a real project** (F04 F15 Q03 Q04 Q05 Q08 Q13 S01 S04 S10 H07; three are P0): the
  gate exists, but no preprod stage writes the data it reads.
- **Is something new missing every time?** In the classes seen since 11-26 (section 6), every directing defect falls on an
  existing row or lies outside directing scope, so no new inventory row is proposed. What keeps appearing is different:
  rows marked closed that fail on a prompt or on screen (S08 via L001; H19 and H21 graded closed on a first code read and
  reopened here after reading prompts and the s3 ledger).
- Limit: this table measures the plan and the prompts, not pixels. `farmer25_s3` had no video takes at measurement time, so
  no row is proven on screen by this document.

## 2. Method

- Dry pass as in `DRY_GAP_PASS_FARMER_FULL.md`, deterministic code only, no LLM, no provider call. `projects/` read only.
- Inputs copied from the original scratch (`story_bible.json`, `beats.json`, `chapters.txt`, `treatment.md`; sha1 identical)
  into new scratch projects under `D:/film-work/_dry_inventory/`:

| run | code | flags | scratch |
|---|---|---|---|
| before | baseline pass | 5 old flags | `farmer_full/` |
| base5 | `405e2642` | 5 old flags (isolates code fixes) | `farmer_full_1127_base5/` |
| all | `405e2642` | 19 flags | `farmer_full_1127/` |
| main | `53a0c373` export | 19 flags | `farmer_full_1127_main/` |

- The 19 flags: `director_pass`, `causal_state_v1`, `treatment_v1`, `blocking_v1`, `take_chaining_v1`, `addressee_v1`,
  `scene_turn_v1`, `chain_fill_v1`, `shot_grammar_v1`, `persona_v1`, `prop_holder_v1`, `character_state_v1`, `scene_axis_v1`,
  `payoff_v1`, `presence_edge_v1`, `location_graph_v1`, `cut_review_v1`, `take_drift_gate_v1`, `ref_pack_v2`.
  Not enabled (production/lane options, not directing gates): `beat_merge_v2`, `muse_request_10s`, `long_shots`.
- Status definitions are the inventory's. COVERED = a field carries the decision AND a gate or test checks it; PARTIAL = one
  is missing or it is only right in some cases; MISSING = neither. Rows were graded from code, tests and compiled output, not
  commit messages. For the 17 baseline-COVERED rows other than S08 the cited symbol was checked present; they were not regraded.
- Pointer rows (P06–P08, W01, W03, W05–W07, W09) are not counted, as in the baseline.
- `origin`: PIPELINE = wrong in data, prompt, still, gate or edit, or a check let it pass; MODEL = prompt and still were right
  and the provider output broke the instruction. Everything found by the dry pass itself is pre-pixel: PIPELINE.

## 3. Counts per level, before → after

| level | rows | COVERED before | PARTIAL before | MISSING before | IN-FLIGHT before | COVERED code | PARTIAL code | MISSING code | COVERED effective | PARTIAL effective | MISSING effective |
|---|---|---|---|---|---|---|---|---|---|---|---|
| F | 18 | 6 | 9 | 3 | 0 | 10 | 7 | 1 | 8 | 8 | 2 |
| Q | 14 | 0 | 5 | 6 | 3 | 5 | 3 | 6 | 0 | 7 | 7 |
| S | 22 | 3 | 13 | 5 | 1 | 7 | 13 | 2 | 4 | 15 | 3 |
| H | 27 | 6 | 16 | 5 | 0 | 12 | 14 | 1 | 11 | 13 | 3 |
| C | 16 | 3 | 7 | 6 | 0 | 6 | 6 | 4 | 6 | 6 | 4 |
| P | 6 | 0 | 0 | 6 | 0 | 2 | 1 | 3 | 2 | 1 | 3 |
| W | 3 | 0 | 2 | 1 | 0 | 0 | 2 | 1 | 0 | 2 | 1 |
| all | 106 | 18 | 52 | 32 | 4 | 42 | 46 | 18 | 31 | 52 | 23 |

| priority (after regrade) | rows | not COVERED before | not COVERED code | not COVERED effective |
|---|---|---|---|---|
| P0 | 9 | 9 | 2 | 5 |
| P1 | 44 | 43 | 26 | 34 |
| P2 | 36 | 36 | 36 | 36 |
| COVERED at baseline | 17 | 0 | 0 | 0 |

## 4. Finding counts, before → after

Columns: before = baseline pass; base5 = new code, old flags; all = new code, 19 flags (identical on `53a0c373`).
Every row is a planning-stage finding (`origin: PIPELINE`); `LEAD_FACE_UNVERIFIABLE` and `REVERSE_OTS_SWAP_RISK` warn about a
possible model limit, not an observed defect.

| stage / severity | code | before | base5 | all |
|---|---|---|---|---|
| review HARD | OPENING_STATE_UNLISTED_CHAR | 25 | 12 | 12 |
| review HARD | PROP_AFTER_REMOVAL | 10 | 10 | 10 |
| review HARD | MUST_SHOW_UNSHOWN | 1 | 1 | 1 |
| review HARD | LOOK_TOKEN_DRIFT | 1 | 1 | 1 |
| **review HARD total** | | **37** | **24** | **24** |
| review WARN | LEAD_FACE_UNVERIFIABLE | 58 | 58 | 58 |
| review WARN | REVERSE_OTS_SWAP_RISK | 2 | 2 | 2 |
| review WARN | MISSING_CARRIER | 0 | 117 | 117 |
| review WARN | PRESENCE_CUT_HIDDEN | 0 | 54 | 59 |
| review WARN | PRESENCE_HIDDEN | 0 | 33 | 0 |
| review WARN | LOCATION_GRAPH_MISSING | 0 | 0 | 1 |
| review WARN | LOCATION_TRAVEL_NO_EDGE | 0 | 0 | 10 |
| **review WARN total** | | **60** | **264** | **247** |
| compile warn | CAUSAL_NO_OPENING_STATE | 14 | 6 | 7 |
| compile warn | SHORT_LINE_LONG_WINDOW | 12 | 12 | 0 |
| compile warn | STATE_FIRST_AT_CHANGE | 3 | 3 | 3 |
| compile warn | MULTI_DEPENDENT_ACTION | 0 | 0 | 4 |
| **compile total** | | **29** | **21** | **14** |
| preflight HARD | MISSING_REF_FILE (expected before stills) | 309 | 309 | 310 |
| preflight HARD | MISSING_ANCHOR_FILE (expected before stills) | 13 | 13 | 13 |
| preflight HARD | PAIR_FACES_AWAY | 14 | 12 | 12 |
| **preflight HARD total** | | **336** | **334** | **335** |
| gate | kf_staging | 19 | 19 | 19 |
| gate | framing_gate (MARK / RESTAGE; plus 1 LEAD_LOOK_HEAD_DOWN) | 63 (48/14) | 63 | 61 (50/10) |
| director pass | CHAIN_ACTION_WITHOUT_SETUP | 21 | 21 | 21 |
| director pass | CHAIN_ACTION_WITHOUT_RESULT | 8 | 8 | 7 |
| director pass | CHAIN_SETUP_WITHOUT_ACTION | 4 | 4 | 4 |
| director pass | DIALOGUE_NO_MASTER / LONG_MONOLOGUE_NO_LISTENER / TALKING_HEAD | 2 / 2 / 1 | 2 / 2 / 1 | 2 / 2 / 1 |
| **director pass total** | | **38** | **38** | **37** |
| blocking | SINGLES_RUN / MOVE_SHOT_MISSING / GROUP_SHOT_MISSING | 11 / 6 / 1 | 11 / 6 / 1 | 11 / 6 / 1 |

Other measures:

| measure | before | base5 | all |
|---|---|---|---|
| shots | 353 | 353 | 355 |
| size labels CU / MCU / MS / WS / insert (other shots carry other labels) | 41 / 62 / 87 / 97 / 2 | same | 11 / 57 / 123 / 97 / 3 |
| face share / longest tight run | .297 / 3 | same | .197 / 2 |
| static camera | 353 | 353 | 355 |
| durations 5 s / 10 s | 255 / 98 | 255 / 98 | 257 / 98 |
| trimmed targets | 255 | 255 | 332 |
| "Only this character in frame" (with 2+ present) | 163 (21) | 141 (0) | 115 (0) |
| shots with `eyeline` | 0 | 0 | 17 |
| `kf_state_in` / `kf_context` | 121 / 141 | 111 / 141 | 152 / 182 |
| story facts without carrier (money/deadline/stake) | not run | 117/198 (37) | 117/198 (37) |

`projects/farmer25_s3` (real preprod, all flags, 59 shots): review 0 HARD / 27 WARN (MISSING_CARRIER 17, PRESENCE_CUT_HIDDEN 6,
LOCATION_TRAVEL_NO_EDGE 2, ADDRESSEE_MISSING 1, LOCATION_GRAPH_MISSING 1); director findings CHAIN_ACTION_WITHOUT_SETUP 6,
JUMP_CUT 2, SCREEN_DIRECTION_FLIP 2, CHAIN_ACTION_WITHOUT_RESULT 1; static camera 59/59. Bible and 55 beats carry no
`location_graph`, character `kind` or `character_state`, no prop `holder`, no `performance`, `blocking` or `time_of_day`
(`addressee` on 12 beats).

## 5. Open P0/P1 rows and the lightest fix

Fix levels: (a) field, (b) checklist line, (c) lint WARN or deterministic fill, (d) new module; bug.

"A1" below is one work package, **preprod authoring pass**: the preprod bible/chunk schema writes `location_graph` with
`time_variants` and edges, character `kind`, `must_show` plant/payoff, `character_state`, `scene_turn`, `blocking.exits`.
It is the lightest route to the 11 inert rows and feeds F06, Q09, H04, H13, H16, P04, W02. If all 11 take effect, open P0/P1
on a real project drops from 39 to 28 (expected, not measured).

Suggested order:
1. H19 bug (one regex; 36 of 39 silent shots on `farmer25_s3`).
2. A1.
3. P0 code bugs: S06 (derived marks put a pair on one side) and Q14 (no fill for CHAIN_ACTION_WITHOUT_SETUP, 21).
4. Small bugs: H21 (authored inserts), H15 (12 HARD false positives), F06 (prose camera lock), H08 (cast cap never injected), Q09.

### P0 still open (2 in code, 5 on a real project)

| id | decision | code | effective | lightest fix | origin |
|---|---|---|---|---|---|
| Q03 | Time of day per location visit | COVERED | PARTIAL | A1: preprod writes `location_graph` + `time_variants` | PIPELINE |
| Q04 | Travel between locations | COVERED | PARTIAL | A1: edges for each consecutive location pair (the pairs LOCATION_TRAVEL_NO_EDGE already lists) | PIPELINE |
| Q14 | Cause → effect chain | PARTIAL | PARTIAL | (a) deterministic setup fill for CHAIN_ACTION_WITHOUT_SETUP (borrow previous end state), else restage writes `chain_step` | PIPELINE |
| S04 | Time / light of the scene | COVERED | PARTIAL | A1: with Q03 | PIPELINE |
| S06 | Axis / eyeline per scene | PARTIAL | PARTIAL | bug: when a pair's derived marks land on one side, re-assign the opposite side before preflight | PIPELINE |

### P1 still open (26 in code, 34 on a real project)

| id | decision | code | effective | lightest fix | origin |
|---|---|---|---|---|---|
| F02 | Climax and reserved devices (first CU, first push, first silence) | PARTIAL | PARTIAL | (c) preprod WARN when the climax window flags more than one close run; count `is_climax_closeup` only on close sizes | PIPELINE |
| F03 | Emotional curve per scene | PARTIAL | PARTIAL | (a) per-chapter charge from `emotional_curve` as director_pass size bias | PIPELINE |
| F04 | Motifs, plant → payoff | COVERED | MISSING | A1: map treatment `motifs[plant,payoff]` onto `must_show.plant_beat/payoff_beat`; WARN unmapped | PIPELINE |
| F06 | Shot grammar and restraint rules | PARTIAL | PARTIAL | bug: negation/scope in the prose lock fallback; A1: treatment schema asks grammar bands and camera rules | PIPELINE |
| F15 | Character kind (human / animal / crowd) | COVERED | PARTIAL | A1: bible schema asks `kind` (human/animal/extra) | PIPELINE |
| Q05 | Space relations (adjacent, visible from) | COVERED | MISSING | A1: `adjacent` / `visible_from` in the same step | PIPELINE |
| Q06 | Intercut / parallel action | PARTIAL | PARTIAL | (a) beat `strand`; one axis per strand | PIPELINE |
| Q08 | Character state across scenes (injury, wet, dirty, wardrobe) | COVERED | PARTIAL | A1: chunk schema writes `character_state` changes | PIPELINE |
| Q09 | Prop custody across scenes | PARTIAL | PARTIAL | A1: `holder` per state; PROP_AFTER_REMOVAL splits instances (WARN when no holder) | PIPELINE |
| Q12 | Emotional state carried across scenes | MISSING | MISSING | (a) scene `emotion_in/out` per lead, reused by the persona cue | PIPELINE |
| Q13 | Setup → payoff legibility | COVERED | PARTIAL | A1: same as F04, plus `carrier_shot` at compile | PIPELINE |
| S01 | Scene objective and turn | COVERED | PARTIAL | A1: chunk schema asks one `scene_turn: true` per scene | PIPELINE |
| S08 | Presence (who is in the scene) | PARTIAL | PARTIAL | (c) director_pass widens tight beats that hide a present character (restage on PRESENCE_CUT_HIDDEN) | PIPELINE |
| S10 | Entrances and exits (side, door) | COVERED | MISSING | A1: chunk schema writes `blocking.exits` / enters | PIPELINE |
| S11 | Coverage plan | PARTIAL | PARTIAL | (c) fill a master/group shot where DIALOGUE_NO_MASTER / GROUP_SHOT_MISSING fire | PIPELINE |
| S12 | Listener / reaction | PARTIAL | PARTIAL | (a) L-cut: the end of a long line plays over the listener fill | PIPELINE |
| S14 | Ambience bed per scene | PARTIAL | PARTIAL | (c) lint vocal words in the ambience of dialogue shots | PIPELINE |
| H04 | Camera movement | PARTIAL | MISSING | with F06 | PIPELINE |
| H05 | Shot intent (what the viewer learns) | PARTIAL | PARTIAL | (a) compile writes `intent` (source line / fill reason / turn); WARN empty | PIPELINE |
| H07 | Screen direction of movement | COVERED | MISSING | with S10 | PIPELINE |
| H08 | Cast cap per shot | PARTIAL | PARTIAL | (c) add `max_cast_in_frame` to the registry and pass `capability_lookup` (code already there) | PIPELINE |
| H13 | Continuity facts on the shot | PARTIAL | PARTIAL | with Q03 | PIPELINE |
| H15 | Opening-state cast check | PARTIAL | PARTIAL | bug: skip names used only as eyeline/contact target (clears 12 HARD) | PIPELINE |
| H16 | Performance direction | PARTIAL | PARTIAL | A1: chunk schema asks one observable `performance` | PIPELINE |
| H18 | Dialogue route per shot | PARTIAL | PARTIAL | (a) compile sets `dialogue_route` from the addressee plan | PIPELINE |
| H19 | Silent mouth for non-speakers | PARTIAL | PARTIAL | bug: `mouth_action` ignores closed / set / negated mouth phrases, so silent shots keep 'Lips remain completely closed' | PIPELINE |
| H21 | Inserts | PARTIAL | PARTIAL | bug: send authored insert framings down the insert still path (no layout, plate as surface/light only); KF check compares subject size | PIPELINE |
| H22 | Shot duration | PARTIAL | PARTIAL | (a) silent-shot trim from the number of chain steps | PIPELINE |
| H23 | Readable text and screens | PARTIAL | PARTIAL | (a)+(b) readable-text beats: insert or back-of-screen clause plus carrier subtitle | PIPELINE |
| H24 | Lighting motivation | PARTIAL | PARTIAL | with Q03 | PIPELINE |
| C10 | Adjacent-take compatibility | PARTIAL | PARTIAL | (c) script writes the scene-row contact sheet; master step records the verdict | PIPELINE |
| C11 | Whole-scene review after rough cut | PARTIAL | PARTIAL | (c) with C10 | PIPELINE |
| P04 | How emotion shows or is hidden (expression range) | PARTIAL | PARTIAL | A1: beat `emotion` field so the cue does not depend on word matching | PIPELINE |
| W02 | Prop description: owner, scale, look, sound | PARTIAL | PARTIAL | A1: `holder` + size words (with Q09) | PIPELINE |

## 6. Defect classes seen since 11-26 that the inventory did not have

| # | defect class and evidence | origin | state | inventory row? |
|---|---|---|---|---|
| N1 | Authoring gap: gates need data that no preprod stage writes, so they pass silently (11 rows; farmer25_s3 bible and beats; s3 D17 flag on without block) | PIPELINE | open | no new row; effective view of the 11 rows; fix A1 |
| N2 | Flags default OFF and most are not named by the director skills, so a new project does not get them | PIPELINE | open | no (process); fold into A1 |
| N3 | L001: a present character pops out and in across cuts (`farmer25_s2`, 2 films; `docs/muse/WP_PRESENCE_EDGE_PLAN.md`) | PIPELINE | medium tier fixed by `presence_edge_v1`; tight cuts WARN only (farmer 59, s3 6) | no new row; **S08 amended to presence AND visibility, regraded COVERED → PARTIAL, P1** |
| N4 | L002 / L-S510: size or light drifts inside a take (`docs/muse/WP_TAKE_DRIFT_GATE.md`) | MODEL | detected by `take_drift_gate_v1` | no new row; H01 / C10 |
| N5 | L002, second layer: QC and AUTO_SETTLE_TRIM passed the drifted tail | PIPELINE | gate added; correction text not appended on resend, router redraws a good keyframe, trim still trims toward the drifted tail | no new row. Recommend an extra inventory column "verified on still/take", empty for most rows |
| N6 | Silent shots get "any mouth movement stays silent" because `mouth_action` matches "mouth closed" / "jaw tight" in the opening state (`screenplay_compiler.py:1213,1461`): farmer 120 of 212 silent-branch shots, s3 36 of 39; AP1 S514 spoke an invented line | PIPELINE | **open** (also on `53a0c373`) | no new row; **H19 PARTIAL** |
| N7 | Authored insert drawn as the wide shot and passed by the still check (s3 D22) | PIPELINE | open | no new row; **H21 PARTIAL** |
| N8 | Off-frame eyeline / contact target raises HARD OPENING_STATE_UNLISTED_CHAR (all 12 remaining on farmer) | PIPELINE | open | no; H15 |
| N9 | PROP_AFTER_REMOVAL matches the same word for a different object (10 → 10) | PIPELINE | open | no; Q09 |
| N10 | A per-section treatment line is read as a film-wide camera lock: farmer scratch "0-1: wide / medium wide, locked off, long takes (farm, kitchen)." sets `locked_off`; "This is not a static camera film." also matches (`causal_state.py:365-378,446-467`). On `53a0c373` the lock also overrides authored camera motion under `shot_grammar_v1` (no effect on farmer, which authors none) | PIPELINE | **open, wider since `e6ebd02e`** | no; F06 / H04 |
| N11 | Cast cap code is never fed a capability lookup | PIPELINE | open | no; H08 |
| N12 | Close-up share fell 41 → 11 shots under `scene_turn_v1` + grammar; effect on screen unknown | PIPELINE | watch | no; F02 / C08 |
| N13 | Reference asset content: prop sheet drew a container (s3 D13); identity anchors drawn over gym/barn backgrounds (s3 D20) | PIPELINE | D13 worked around; D20 open | no; F11 / F13 note |
| N14 | A returned plate has the wrong aspect and is refused only at promote (s3 D21) | MODEL | open (no intake check) | no; outside directing |
| N15 | The skill checklist uses the ID "C12 (presence_edge_v1)", which collides with inventory C12 | PIPELINE | open | no; rename the checklist ID |

## 7. Ledgers

### 7.1 L001 and L002

Neither needs a new row: L001 is N3 (S08 amended), L002 is N4 + N5 (drift is a take property that H01 / C10 should verify on
pixels).

### 7.2 `D:/film-work/_codex/GAPS_FOUND.md`

Only directing-relevant entries are mapped one by one. The AP1 11-25 entries are older than the baseline but were not counted
in it. "Not re-verified" = the entry was mapped from the log, the code was not re-read for it.

| entry | origin | state | row |
|---|---|---|---|
| AP1 S522/S523 voiced ambience words | PIPELINE | open, no lint | **S14 promoted to P1** |
| AP1 S522 prop clause leaks from another location | PIPELINE | not re-verified | Q09 |
| AP1 S520/S609 `lead_face_required` stays true on small-face mediums | PIPELINE | not re-verified | H14 note |
| AP1 S514 silent prompt invites speech | PIPELINE | open (N6) | H19 |
| AP1 B520 anonymous crowd listed as a named character | PIPELINE | not re-verified | F15 / S09 |
| AP1 red-eye wording drew red blotches (render) | MODEL | not re-verified | H16 note |
| ...no wording lint for it | PIPELINE | not re-verified | H16 note |
| AP1 KF_S515 still wider than the shot framing, take cuts mid-way | PIPELINE | open for inserts (N7); general case not re-verified | H01 / H21 |
| AP1 S603 insert prompts keep face / head cues | PIPELINE | face traits are stripped for face-free inserts (`screenplay_compiler.py:1038`); gaze and head cues still compiled on farmer S603 | H21 |
| AP1 S608 name super over an empty yard | PIPELINE | open | C16 |
| AP1 S501 gibberish signage (render) | MODEL | no still check | F17 / H23 |
| ...no legibility check | PIPELINE | open | F17 / H23 |
| AP1 speech clause drops night/rain derivation | PIPELINE | accepted fail-safe | H13 / S05 |
| AP1 wardrobe primary-only; solo clause with 2 people; tears → wet | PIPELINE | fixed (`screenplay_compiler.py:1280-1283`, H09, `9f138774`) | closed |
| 11-26 blocking_v1: rendered vs planned size unchecked; old `shot_id` still wins over the blocking key; two-shot bridge not built; reverse side not drawn; identity refs capped at 2; still↔plate check uncalibrated | PIPELINE | open | H01 / S06 / S07 / H08 |
| 11-26 QC: ~200 ms AV offset undetected, speaker-lip only WARNING, profile faces | PIPELINE (miss) | open | QC, not a directing row; source: side note `qc_review_gaps_1126.md:27`, not a GAPS_FOUND line |
| 11-26 `shows_handover` ignores direction (WP-S) | PIPELINE | open | Q09; source: side note `WP_E_S_HANDOFF.md:24`, not a GAPS_FOUND line |
| 11-27 take drift: router class, correction text, analysis cost, trim choice | PIPELINE | open | N5 |
| 11-27 D19 / D19b: stale chunk answers (D5 unproven), restage skipped after lead edits (D8), speaker-split residuals (D7) | PIPELINE | open; D2 / D7 main cases fixed by 57c7c553, merged on main as 50a495dd during the session | outside directing / H15 |
| lane and run operations (custody, take index, round caps, requeue, provider restarts, stale fingerprints, flaky test) | PIPELINE | various | outside directing |

### 7.3 `farmer25_s3` defect ledger

D1–D9 are preprod friction addressed by WP-D19 (`405e2642`); the gap log keeps D8 and D7 residuals open, and ledger status
cells that still read open were not re-verified here. D10–D12, D14–D16, D18, D19 are lane/custody defects, outside directing (PIPELINE). D13, D17, D20,
D22: N13, N1, N13, N7. D21: N14 (MODEL).

## 8. P2 rows: keep deferred or promote

Promote **S14** only. All others stay deferred; C16, F17 and S09 gained observed evidence but not enough to change priority
or are carried by a P1 row.

| id | decision | code / effective | verdict |
|---|---|---|---|
| F01 | Theme and value at stake | P / P | keep deferred (no new evidence) |
| F05 | Colour script per act/scene | P / P | keep deferred (no new evidence) |
| F12 | Voice per character | P / P | keep deferred (no new evidence) |
| F16 | Point of view per scene | M / M | keep deferred (no new evidence) |
| F17 | Content rules (no readable text, no logos) | P / P | keep; AP1 S501 gibberish signage adds to L66/L70; carried by H23 (P1) |
| Q01 | Sequence / strand unit | M / M | keep deferred (no new evidence) |
| Q02 | Story day / story clock | M / M | keep deferred (no new evidence) |
| Q07 | Montage / time compression | M / M | keep deferred (no new evidence) |
| Q10 | Knowledge / reveal state (who knows what; audience vs charac | M / M | keep deferred (no new evidence) |
| Q11 | Relationship and status between characters | M / M | keep deferred (no new evidence) |
| S05 | Weather per scene | P / P | keep deferred (no new evidence) |
| S09 | Crowd and extras | M / M | keep; AP1 B520 crowd-as-character belongs to F15 (P1) |
| S14 | Ambience bed per scene | P / P | **promote to P1**: AP1 S522/S523 voiced ambience words in dialogue shots (DIALOGUE_MISMATCH, second occurrence); no lint. origin: PIPELINE |
| S15 | Off-screen sound and sound cues | P / P | keep deferred (no new evidence) |
| S16 | Music spotting | P / P | keep deferred (no new evidence) |
| S17 | Background action / depth | P / P | keep deferred (no new evidence) |
| S18 | Transition placement | P / P | keep deferred (no new evidence) |
| S19 | Phone / remote channel | P / P | keep deferred (no new evidence) |
| S20 | Scene pacing target | M / M | keep deferred (no new evidence) |
| S21 | Fights and stunts | P / P | keep deferred (no new evidence) |
| S22 | Vehicles and animals as continuity objects | P / P | keep deferred (no new evidence) |
| H03 | Camera angle / height | P / P | keep deferred (no new evidence) |
| H20 | Foreground / depth layering | P / P | keep deferred (no new evidence) |
| H27 | Which physical actions must survive restaging | M / M | keep deferred (no new evidence) |
| C02 | Jump cuts (< 30°) | P / P | keep deferred (no new evidence) |
| C04 | J / L cuts | P / P | keep deferred (no new evidence) |
| C05 | Match cuts / action overlap | M / M | keep deferred (no new evidence) |
| C08 | Size progression | P / P | keep deferred (no new evidence) |
| C13 | Deliberate continuity exception | M / M | keep deferred (no new evidence) |
| C14 | Absence as a decision (empty chair, hidden scar) | M / M | keep deferred (no new evidence) |
| C15 | Sound captions / audio description | M / M | keep deferred (no new evidence) |
| C16 | When a character may be identified on screen (name super) | P / P | keep; evidence THEORY → OBS (AP1 S608 name super over an empty yard). Cheap fix: skip non-human / face-free shots |
| P02 | Want / need and arc | M / M | keep deferred (no new evidence) |
| P03 | Speech style (vocabulary, dialect, sentence length, what the | M / M | keep deferred (no new evidence) |
| P09 | Out-of-character check | M / M | keep deferred (no new evidence) |
| W04 | Off-screen events and who witnessed them | P / P | keep deferred (no new evidence) |
| W08 | Culture / era / place authenticity (US rural Georgia: signag | M / M | keep deferred (no new evidence) |

## 9. All 106 rows

C = COVERED, P = PARTIAL, M = MISSING, I = IN-FLIGHT. "—" priority = COVERED at baseline.

### F (film level)

| id | prio | before | code | effective | evidence on main |
|---|---|---|---|---|---|
| F01 | P2 | P | P | P | unchanged: theme/value_at_stake written (`preprod.py:421`), no consumer |
| F02 | P1 | P | P | P | `scene_turn_v1` gives the turn the close size and keeps the climax one run (`director_pass.py:1097-1180`); CU 41→11, `is_climax_closeup` 39→31; no push/silence reservation, no preprod WARN |
| F03 | P1 | P | P | P | `emotional_curve` read only to find climax ids (`causal_state.py:423`); no per-scene charge drives size/rhythm; turn is the derived peak |
| F04 | P1 | M | C | M | `payoff_v1` WARN on `plant_beat`/`payoff_beat`/`carrier_shot` (`preprod_review.py:375-400`, test_wp_j); preprod writes `must_show` as {what, chapter_id} only (`preprod.py:501-509`) |
| F05 | P2 | P | P | P | unchanged: `colour_script` 0 hits |
| F06 | P1 | P | P | P | grammar bands → motion/angle (`causal_state.py:470-570`, test_wp_c_r_i_compiler); schema never authors bands; prose 'locked off' line locks the whole film (`causal_state.py:446-467`); static 353/353 and 59/59 |
| F07 | — | C | C | C | baseline COVERED: `master_assembler.py:1000` resolve_music_policy |
| F08 | — | C | C | C | baseline COVERED: `master_assembler.py:932,937` loudness target |
| F09 | — | C | C | C | baseline COVERED: `srt_normalizer.py:244` audit_srt_coverage |
| F10 | P1 | P | C | C | `MISSING_CARRIER` WARN in review (`preprod_review.py:469-490`, `:930-933`, test_wp_n): farmer 0→117, farmer25_s3 17 |
| F11 | — | C | C | C | baseline COVERED: `blocking.py:249` look_verbatim |
| F12 | P2 | P | P | P | unchanged: bible `voice_profile` into prompt; no voice lock before generation (`voice_ref` 0 hits) |
| F13 | — | C | C | C | baseline COVERED: `keyframe_composer.py:347` master plates (s3 D20: identity anchors drawn over backgrounds) |
| F14 | P0 | M | C | C | authored `world_rules` carried through (`preprod.py:1386-1389`, test_wp_b); farmer25_s3 keeps all flags |
| F15 | P1 | P | C | P | bible `kind` read by gates (`studio_face/characters.py:19-35`, `preprod_axis.py:74`, `framing_gate.py:183`); animal pairs gone (PAIR_FACES_AWAY 14→12); preprod never writes `kind` (word fallback only) |
| F16 | P2 | M | M | M | `pov` 0 hits |
| F17 | P2 | P | P | P | unchanged: 'No text' prompt lines (`keyframe_composer.py:153,326,378`); AP1 S501 gibberish signage |
| F18 | — | C | C | C | baseline COVERED: `master_assembler.py:818` master_lock.json |

### Q (sequence level)

| id | prio | before | code | effective | evidence on main |
|---|---|---|---|---|---|
| Q01 | P2 | M | M | M | `sequence_id` 0 hits |
| Q02 | P2 | M | M | M | `story_day` 0 hits |
| Q03 | P0 | I | C | P | `location_graph.beat_time_of_day` + variant plates + `LOCATION_TIME_VARIANT_MISSING` (`location_graph.py:305,437`); farmer25_s3: no graph block (LOCATION_GRAPH_MISSING), time of day only in continuity text 59/59 |
| Q04 | P0 | I | C | P | edges, travel fill, `LOCATION_TRAVEL_NO_EDGE` (`location_graph.py:245,415`): farmer 0→10, farmer25_s3 2; no edges authored |
| Q05 | P1 | I | C | M | `adjacent`/`visible_from` → plate prompt sentences (`location_graph.py:362-367`); no graph authored |
| Q06 | P1 | P | P | P | LOCATION_JUMP conflict fixed (`preprod_review.py:158-182`, regex intercut); no `strand` field (0 hits) |
| Q07 | P2 | M | M | M | `montage` 0 hits |
| Q08 | P1 | P | C | P | per-character ledger under `character_state_v1` (`causal_state.py:571-830`, test_wp_e); authored `character_state` only, none on farmer25_s3 |
| Q09 | P1 | P | P | P | `holder` gate and test exist; 0/8 props have a holder on farmer25_s3; PROP_AFTER_REMOVAL 10→10 (same word, other object not split) |
| Q10 | P2 | M | M | M | `knows`/`reveals` 0 hits |
| Q11 | P2 | M | M | M | `relationship` 0 hits in core |
| Q12 | P1 | M | M | M | `emotion_in`/`emotion_out` 0 hits |
| Q13 | P1 | P | C | P | `payoff_v1` WARN (`preprod_review.py:375-400`); unauthored, so only MUST_SHOW_UNSHOWN word overlap runs (1→1) |
| Q14 | P0 | P | P | P | `chain_fill_v1` fills result shapes only (`director_pass.py:1624-1688`); chain findings 33→32, CHAIN_ACTION_WITHOUT_SETUP 21→21 has no fill path; CAUSAL_NO_OPENING_STATE 14→7 |

### S (scene level)

| id | prio | before | code | effective | evidence on main |
|---|---|---|---|---|---|
| S01 | P1 | M | C | P | `scene_turn` beat field, default `_peak_score` (`director_pass.py:685-696`, test_wp_f); farmer 13/13 and farmer25_s3 8/8 turns are the derived peak (nobody authors it) |
| S02 | P0 | M | C | C | same-location scenes merged across chunk edges (`preprod.py:1505-1516`, test_wp_b) |
| S03 | — | C | C | C | baseline COVERED; symbol still present on main, not regraded |
| S04 | P0 | I | C | P | `lighting_for` from the map (`location_graph.py:332`); farmer25_s3 has no graph: continuity text only |
| S05 | P2 | P | P | P | unchanged: weather only in continuity (`take_chaining.py:364-371`); farmer25_s3 36/59 shots |
| S06 | P0 | P | P | P | per-scene marks drive the check (`preprod_axis.py:91-121`, `film_qc_engine.py:403-410`); PAIR_FACES_AWAY 14→12 HARD, all 12 from blocking marks; reverse side still BLOCKING_REVERSE_UNSUPPORTED (`blocking.py:394`) |
| S07 | — | C | C | C | baseline COVERED: `blocking.py:525` size_drift / blocking tests |
| S08 | P1 | C | P | P | L001: present characters popped in/out (farmer25_s2, 2 films); `presence_edge_v1` fixes the medium tier, tight cuts only WARN PRESENCE_CUT_HIDDEN (farmer 59, farmer25_s3 6) |
| S09 | P2 | M | M | M | `extras`/`background_action` 0 hits; AP1 B520 crowd listed as a named character |
| S10 | P1 | M | C | M | `exit_side`/`enter_side` (`blocking.py:138-242`, test_wp_k); needs authored `blocking.exits`, never authored; MOVE_SHOT_MISSING 6→6 |
| S11 | P1 | P | P | P | turn boost affects close-up choice only; DIALOGUE_NO_MASTER 2, TALKING_HEAD 1, SINGLES_RUN 11, GROUP_SHOT_MISSING 1 unchanged |
| S12 | P1 | P | P | P | listener fill uses persona reaction rules (`director_pass.py:1410`, `staging.py:279-283`); no decision on words over the listener's face |
| S13 | P1 | P | C | C | beat `addressee` → gaze plan and pairing (`screenplay_compiler.py:574-611`, test_wp_c_r); farmer25_s3 ADDRESSEE_MISSING 1 |
| S14 | P1 | P | P | P | unchanged bed per location (`cinema_audio_engine.py:450`); no vocal-word lint; AP1 S522/S523 voiced ambience words |
| S15 | P2 | P | P | P | unchanged: `sound_cues` stop at preprod/beat_merge (0 hits in compiler and assembler) |
| S16 | P2 | P | P | P | unchanged: film-wide music policy (`music_in` 0 hits) |
| S17 | P2 | P | P | P | unchanged: OTS foreground only (`kf_staging.py:88`, `keyframe_composer.py:885`) |
| S18 | P2 | P | P | P | unchanged: fade 22, fade_in 1 |
| S19 | P2 | P | P | P | unchanged remote/phone contract |
| S20 | P2 | M | M | M | no per-scene pacing target field |
| S21 | P2 | P | P | P | unchanged: generability rating only |
| S22 | P2 | P | P | P | unchanged: no `vehicle_id` |

### H (shot level)

| id | prio | before | code | effective | evidence on main |
|---|---|---|---|---|---|
| H01 | — | C | C | C | baseline COVERED: director_pass sizes; take drift now checked by `take_drift_gate_v1` (L002) |
| H02 | — | C | C | C | baseline COVERED: `director_pass.py:1100` FRAMING_LENS |
| H03 | P2 | P | P | P | grammar camera rules add angle (`causal_state.py:470-570`); preprod authors none |
| H04 | P1 | M | P | M | `_resolve_post_camera_motion` (`screenplay_compiler.py:679-720`); triggers arrival/establishing/entrance only; static 353/353 and 59/59 |
| H05 | P1 | P | P | P | no `intent` field on shots; staging purpose / fill reason only |
| H06 | P1 | P | C | C | gaze from addressee + blocking side (`screenplay_compiler.py:574-611,1267`); `eyeline` on 17 shots (0 before) |
| H07 | P1 | M | C | M | travel direction kept via enter/exit side (`blocking.py:138-242`, `location_graph.py:271-295`, test_wp_k); nothing authored |
| H08 | P1 | P | P | P | cap lookup never injected (`screenplay_compiler.py:430-432,494-506`); registry JSON has no `max_cast_in_frame` (`providers/capability.py:88`) |
| H09 | P0 | M | C | C | one in-frame list from blocking (`screenplay_compiler.py:512-548`); solo clause with 2+ present 21→0 |
| H10 | — | C | C | C | baseline COVERED: `causal_state.py:253` CAUSAL_NO_OPENING_STATE |
| H11 | P1 | P | C | C | ordered state changes counted: MULTI_DEPENDENT_ACTION 0→4 (B611, B732, B936, B950) |
| H12 | P0 | P | C | C | per-attribute merge under `character_state_v1` (`causal_state.py:204-232`); CAUSAL_NO_OPENING_STATE 14→7 |
| H13 | P1 | P | P | P | map-fed facts inert without a graph; farmer `kf_state_in` 121→152, `kf_context` 141→182 |
| H14 | — | C | C | C | baseline COVERED: `framing_gate.py:354`, `kf_staging.py:443` |
| H15 | P1 | P | P | P | whole-name match fixed (`preprod_review.py:129-144`); HARD 25→12, the 12 are off-frame eyeline/contact targets (false positives) |
| H16 | P1 | P | P | P | persona emotion cue only (`persona.py:84`); preprod writes no `performance` (0/55 beats; cue on 2/59 shots) |
| H17 | — | C | C | C | baseline COVERED: `screenplay_compiler.py:1767` DIALOGUE_OVER_CAPACITY |
| H18 | P1 | P | P | P | `dialogue_route` 0 hits |
| H19 | P1 | P | P | P | non-speaker mouth clause per in-frame person (`screenplay_compiler.py:526`); but a silent shot whose opening state says 'mouth closed' matches `mouth_action` (`screenplay_compiler.py:1213`) and gets 'any mouth movement stays silent' (`:1461`): farmer 120 of 212 silent-branch shots, farmer25_s3 36 of 39; AP1 S514 invented line |
| H20 | P2 | P | P | P | unchanged: OTS shoulder only |
| H21 | P1 | P | P | P | prop-at-rest wording is now shared (`screenplay_compiler.py:442-446`, `keyframe_composer.py:794`), but the still composer treats only `cutaway_type == prop_insert` as an insert (`keyframe_composer.py:694`): an authored insert beat gets the wide plate and full layout (farmer25_s3 D22, KF_S002 letter tiny, KF check PASS); farmer S603 insert prompt keeps a gaze and head cues |
| H22 | P1 | P | P | P | dialogue trim follows the line (`screenplay_compiler.py:1236-1242`): SHORT_LINE_LONG_WINDOW 12→0; silent shots still fixed buckets |
| H23 | P1 | P | P | P | no text-carrier rule beyond 'No text' prompts and kf_check |
| H24 | P1 | P | P | P | light text follows time variant (`location_graph.py:332`); inert without a graph; no practicals |
| H25 | — | C | C | C | baseline COVERED: `preprod.py:1794` rate_shot; `preprod_review.py:363` RED_SHOT_OPEN |
| H26 | P1 | M | C | C | subject taken from the acting character (`screenplay_compiler.py:464-478,1028`) |
| H27 | P2 | M | M | M | no protected-action field (restage only) |

### C (cut level)

| id | prio | before | code | effective | evidence on main |
|---|---|---|---|---|---|
| C01 | — | C | C | C | baseline COVERED: baseline shot order, unchanged |
| C02 | P2 | P | P | P | unchanged label-equality check (`screenplay_compiler.py:1884`, `director_pass.py:819-825`); farmer25_s3 JUMP_CUT 2 |
| C03 | — | C | C | C | baseline COVERED: `master_assembler.py:141,681` |
| C04 | P2 | P | P | P | unchanged: lead/post capped at 0.26 s (`cinema_audio_engine.py:1044,1053`) |
| C05 | P2 | M | M | M | `match_cut`/`action_phase` 0 hits; the roadmap's replacement checklist line is absent |
| C06 | P1 | P | C | C | reaction tail on turn shots under `cut_review_v1` (`film_qc_engine.py:2050-2086,2553-2576`, test_wp_l) |
| C07 | P1 | P | C | C | delivered SRT from the edited timeline (`srt_export.py:213-232`, test_wp_q) |
| C08 | P2 | P | P | P | unchanged: size drift WARN (`blocking.py:491,525`) |
| C09 | — | C | C | C | baseline COVERED: `master_assembler.py:932` loudness / mix order |
| C10 | P1 | M | P | P | checklist line only (muse-director SKILL.md, Scene geography); no sheet generator or gate |
| C11 | P1 | M | P | P | checklist line only (muse-director SKILL.md); no gate |
| C12 | P1 | P | C | C | bible and blocking inputs hashed; stale detection (`director_wiring.py:66-110,320-332`, test_wp_m) |
| C13 | P2 | M | M | M | `continuity_exception` 0 hits |
| C14 | P2 | M | M | M | no absence decision field |
| C15 | P2 | M | M | M | SDH / audio description 0 hits |
| C16 | P2 | P | P | P | super on the first eligible shot, no kind/face-free filter (`master_assembler.py:1250-1268`); AP1 S608 |

### P (persona level)

| id | prio | before | code | effective | evidence on main |
|---|---|---|---|---|---|
| P01 | P1 | M | C | C | `traits` into the in-frame character line (`persona.py`, test_wp_c_r); farmer25_s3 52/59 shots |
| P02 | P2 | M | M | M | `want_need`/`arc_change` 0 hits |
| P03 | P2 | M | M | M | `speech_style` 0 hits |
| P04 | P1 | M | P | P | `emotion_line` fills only when a mapped emotion word appears (`screenplay_compiler.py:1052`); 2/59 shots |
| P05 | P1 | M | C | C | `reaction_rules` default reaction/listener behaviour (`director_pass.py:1410`, `staging.py:279-283`) |
| P09 | P2 | M | M | M | no out-of-character check |

### W (world level)

| id | prio | before | code | effective | evidence on main |
|---|---|---|---|---|---|
| W02 | P1 | P | P | P | prop `holder` schema gate exists; farmer25_s3 0/8 holder, no size field |
| W04 | P2 | P | P | P | unchanged: narration + story-fact audit |
| W08 | P2 | M | M | M | no `world_rules.setting` consumer (0 hits) |

## 10. Commands and test evidence

From the repo root; `D` = scratch project, `SRT` = `source_srt_path` from its bible.

```bash
export PYTHONPATH=src PYTHONIOENCODING=utf-8
python -m muse_studio.cli normalize-srt "$SRT" --output "$D/beats_norm.json"          # rc 0, 136 skeletons (before 140)
python -m muse_studio.cli srt-audit "$D/beats.json" --srt "$SRT"                      # rc 0
python -m muse_studio.cli compile "$D" --beats "$D/beats.json" --cinematic-cutaways --director-pass   # rc 0
python -m muse_studio.cli preprod review "$D" --code-only                             # rc 6 (HARD findings)
python -m muse_studio.cli preflight "$D" --no-srt-gate                                # rc 1 (HARD findings)
python -I D:/film-work/_dry_inventory/tools/dry_gap_scan.py "$D" "$SRT" "$D/dry_gap_scan.json"        # rc 0
python -I D:/film-work/_dry_inventory/tools/pw_counts.py "$D" > "$D/pw_counts.json"   # rc 0
python tools/story_fact_audit.py "$D" --out D:/film-work/_dry_inventory/story_fact_audit_farmer_1127.json   # --out outside the project
```

The `main` run used the same commands with `PYTHONPATH` and `tools/` taken from
`git archive 53a0c373 src tools` unpacked in `D:/film-work/_dry_inventory/src_53a0c373/`.
`dry_gap_scan` and `pw_counts` outputs are essentially unchanged from the baseline pass.

Targeted tests on `405e2642`:

```bash
export PYTHONPATH=src PYTHONIOENCODING=utf-8 PYTHONDONTWRITEBYTECODE=1
T=src/muse_studio/tests
python -m pytest -q -p no:cacheprovider $(ls $T/test_wp_*.py $T/test_{blocking_v1,blocking_v2,causal_state_v1,director_pass,director_pass_addressee,director_pass_wiring,framing_gate,kf_staging,location_graph_v1,post_defects_2611,presence_edge_v1,preprod_axis,preprod_review,srt_export,take_drift_gate_v1,take_drift_take_v1}.py)
# 838 passed in 879.52s
```

Not run: the full suite, and `test_wp_cri_mediums.py` (exists only on `53a0c373`). Passing tests do not show the open defects
above: `test_compiler_source_behavior.py:181` asserts the silent-mouth sentence for a real mouth action, and no run test
failed on the "mouth closed" case.

## 11. Proposal: split wides above the still ref cap (S1 group 9, not implemented)

1. Problem: a wide with more people in frame than `ref_pack.still_character_cap` (2, or 3 for a blocking wide) draws the extra people from text only (AP1 S415/S421, L74).
2. Today `world_rules.max_cast_in_frame` (commit 2a86f144) only trims the cast; the trimmed people leave the frame, so the story loses them from the wide.
3. Proposal: in the compiler, a wide whose `in_frame` count exceeds the cap becomes two shots: the wide keeps the first `cap` people plus a `Wide Shot` of the group at distance, and a follow-up two-shot / single names the rest, with a `SPLIT_WIDE_REF_CAP` coverage warning and a stable `keyframe_key` per half.
4. Needs a design decision before code: shot ids and numbering (downstream QC, takes, the manifest hash), the 20% cutaway budget, and who owns `blocking.in_frame` ordering (presence_edge_v1 and kf-drift-gate both read it).
5. Gate: new flag `world_rules.wide_ref_split_v1`, default OFF; test by flag-off golden hashes plus a 4-person wide fixture; start only after groups 4 and 6/7/8 land, since they change the same blocking block.
