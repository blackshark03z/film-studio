# Dry preprod, all merged gap flags ON — farmer25_s3 (2026-11-28)

Read-only, no spend. Code = branch `claude/dry-preprod-allflags-19e189` = main + `91ddb94a` (G1-G5, G6 not merged; G7a/b, G8, G9 flags not in it).
No Muse / Flow / Codex / Gemini / VLM / TTS call was made. Nothing was written under `projects/` or `films/`
(`projects/farmer25_s3/input` checked unchanged, no `final/`). All runs were on scratch copies in `D:/film-work/_dry_preprod/`.

## 0. Headline
1. **s3's stored preprod answers cannot be re-finished with the flags ON.** `preprod finish --force` is rejected at the bible
   (3 errors) and then at both chunks (`scenes` list per scene_id missing). The "all flags ON" benchmark therefore needs the
   LLM authoring waves re-run on s3, it is not a cheap replay.
2. **Crash-class finding: `scene_boundary_v1` + any of `a1_fields_v1` / `craft_s2_v1` / `line_split_v1` makes compile refuse
   on a project that already has stills** (`DirectorPassError`: the rebuilt director pass drops the bound fill `B011__dp_arrival1`).
   Each flag alone compiles fine; the pair does not. Every other single flag and pair I tried compiles.
3. ON vs OFF review, frozen s3 (stills bound): **HARD open 0 -> 29** (+34 WARN vs 9). All 29 come from 5 classes below.
   Of them I judge 1 class a real script defect (SET_FACT_NAMES_CHARACTER x9), 2 classes need re-authoring, not script defects
   (STORY_FIELDS_MISSING x8), 1 partial false positive (ENTITY_* x4) and 1 correct-but-stale (SEGMENT_SPEAKER_MERGE x8).
4. Fresh compile, all ON: 68 shots (OFF 69); preflight HARD 70 vs 11, of which 59 `DIRECTOR_PASS_PENDING` + 1 `BEAT_MERGE_PENDING`
   are "pipeline step not run yet" (expected offline), not content defects.

## 1. Method and caveats
- Flags = the 24 gap flags listed in section 6, set `world_rules.<flag> = true`; OFF = those 24 keys removed (s3's other 35 world_rules untouched).
- Two modes: **frozen** (`on/`, `off/`: s3 stills + takes metadata present, so the frozen guard is live) and **fresh** (`on_fresh/`, `off_fresh/`: no `assets/keyframes`, no `beats.directed.json`, no frozen beats).
- Stage chain per copy: `axis --check`, `srt-audit`, `compile --cinematic-cutaways --no-export-srt`, `preprod review --code-only`, `preflight --no-srt-gate`, `framing-gate` (report only), keyframe prompt composition (`KeyframeComposer.plan_missing_scene_keyframes`, pure code).
- `preprod review --code-only` still folds in the stored lens answers/waivers of s3 (4 waived HARD); fresh compiles have no generability ratings, so they show 59 `RATING_MISSING` HARD in OFF and ON alike (ignore).
- Frozen ON compile was **refused** (finding 2), so the frozen `on/` review ran on the OFF manifest: it shows only bible/beats/segment-driven classes.
- Per-flag sweep: `sw_frozen` (one flag ON, compile + review, 25 runs) and `sw_fresh` (compile only). Leave-one-out and pair runs for the refusal.
- `preprod finish` with the old patches could not replay: director patches reference beats that no longer exist (B020b); I moved them aside, so `off_fin` shows 18 HARD (PRESENCE_CUT_HIDDEN x8, OPENING_STATE_UNLISTED_CHAR x4, MISSING_CARRIER x4, AXIS_MISMATCH, CONDENSE_DROPPED_FACT). Those are an artefact of dropping s3's patches, not a flag effect.

Stage rc (frozen on / fresh off / fresh on): axis 0/0/0, srt-audit 0/0/0, compile **1**/0/0, review 6/6/6 (6 = HARD open), preflight 1/1/1, framing-gate 0/1/1 (2 `LEAD_SECONDARY` marks in both, identical OFF vs ON), kfplan 0/0/0.

## 2. Per flag / WP (frozen s3, one flag ON vs baseline OFF: HARD open 0, WARN 9, 4 waived)
Only flags that change anything are listed; the rest are "no change" in compile + review.

| Flag / WP | HARD open | WARN | What changes | Top findings |
|---|---|---|---|---|
| `set_facts_guard_v1` (preprod-guard) | +9 | 0 | review only | `SET_FACT_NAMES_CHARACTER` x9, LOC_FARM_PORCH set_facts[0..2]... |
| `a1_fields_v1` (preprod-guard) | +8 | 0 | review only | `STORY_FIELDS_MISSING` B001, B011, B016, B019, B022b, B035, B042b, B050 |
| `gap_g1_v1` (G1) | +4 | +5 | `authored_weather` field on 69/69 shots | `ENTITY_LEDGER_FIELDS` PROP_ANDRE_TRUCK, PROP_DOG_TAGS; `ENTITY_NOT_IN_LEDGER` B022, B042b; `LOCATION_LIGHT_SOURCE_MISSING` B019, B022, B050, B055; `WEATHER_UNAUTHORED` B035 |
| `gap_g2_v1` (G2) | 0 | +5 | review only (compile output byte-equal) | `SIZE_REVERSAL` B001, B019, B025, B044, B052 |
| `craft_s2_v1` (craft-s2) | 0 | +14 | 6 prompts, 6 `target_trim_duration_s` | `SCENE_TURN_COUNT` x8 (B001, B011, B016, B019, B022b, B035, B042b, B050); `PROP_NO_SIZE_WORD` x6 (PROP_FINAL_NOTICE, PROP_BRYCE_PHONE, PROP_ANDRE_TRUCK...) |
| `gap_g3_v1` (G3) | 0 | 0 (+5 coverage) | 5 prompts | `VOICE_PIN_UNSUPPORTED` x5 coverage warnings (CHAR_DEBORAH, CHAR_JAYLEN...: Muse takes no audio reference) |
| `ambience_lint_v1` | 0 | 0 (+4 coverage) | 4 prompts | `AMBIENCE_VOCAL_REMOVED` B027, B028 (+2): "murmur of students" dropped from dialogue shots |
| `mf_pipeline_v2` | +8 | 0 | `continuity` changed on 69/69 shots | `SEGMENT_SPEAKER_MERGE` B003, B007, B012, B014, B023, B027, B051, B053 |
| `scene_boundary_v1` | 0 | 0 (+1 coverage) | scene_id/scene_transition_in 69/69, continuity 57, blocking 48, 10 director_pass, 9 scene_card_overlay | `BLOCKING_STILL_PREDATES` S022__dp_travel1 (+ S022b): bound still drawn under a different blocking key |
| `gap_g4/g5/g6`, `foley_on_action`, `jl_speech`, `line_split`, `otio_export`, `pair_side`, `presence_widen`, `scene_grade`, `sdh`, `setup_fill`, `speed_t`, `take_verdict`, `beat_merge_v2` | 0 | 0 | none in compile/review | their code paths run on takes / assembly / lane, none exist offline (see NOT_RUN) |

Flags already ON in s3 (not swept): addressee, blocking, causal_state, chain_fill, character_state, cut_review, location_graph, payoff, persona, presence_edge, prop_holder, ref_pack_v2, review_s1, scene_axis, scene_turn, shot_grammar, silent_mouth, still_scope, take_chaining, take_drift_gate, treatment(+_scope), view_gate, insert_still, blank_sign, stale_lock, wording_lint, model_first_preprod, scene_row_review.

## 3. Judgement: real defect vs false positive
- **SET_FACT_NAMES_CHARACTER x9 — real, in the s3 bible.** LOC_FARM_PORCH set_facts[0]: "Andre sits at screen-right on the porch bench, facing screen-left toward the yard"; [1]: "Deborah sits screen-left of Andre, close beside him"; [2]: "Porch steps run down screen-left to the yard; Jaylen sits on the steps screen-left of Andre". These become the still's Layout line and name characters in a place description.
- **STORY_FIELDS_MISSING x8 — not a script defect.** B001 etc. open a scene (e.g. `chunk_01::CHUNK_01_S1`) and the authored `story_day` / `value_shift` are simply absent because s3 was authored before `a1_fields_v1`. Needs re-authoring.
- **SEGMENT_SPEAKER_MERGE x8 — correct about staleness, speaker claim unconfirmed.** Re-running `preprod prepare` into a scratch dir (current segmenter) gives 94 segments vs 58 stored, and splits L0005 into "Three generations, 80 acres," + L0006 "Andre's father had worked that land until his hands bled." (cues 9-10, `overlap_split`). The finding message ("an older segmenter merged them") is therefore accurate. But `prepare` itself prints `OVERLAP_SPEAKER_SPLIT: 8 overlapping cue(s) split off, speaker unconfirmed` for L0006, L0012, L0022, L0027, L0043, L0049, L0084, L0089: the text is one narrator's rolling captions (B003 narration "Three generations, 80 acres, Andre's father had worked that land until his hands bled."), so the split is likely a false "second speaker". Needs a decision on whether a rolling caption in a single-narrator source should become two turns.
- **ENTITY_LEDGER_FIELDS PROP_DOG_TAGS — false positive.** "Military dog tags inside the trunk." is a metal ID tag; the check read the keyword `dog` as an animal. PROP_ANDRE_TRUCK ("Old faded pickup truck Andre drives to the gym and back.") is a true positive (vehicle with no kind/look/state).
- **ENTITY_NOT_IN_LEDGER B022 — true.** "The old faded pickup begins to roll forward; seen through the windshield Andre drives..." in LOC_FARM_PORCH, no ledger entry covers the truck there.
- **ENTITY_NOT_IN_LEDGER B042b — real gap, wrong remedy.** "Andre carries the heavy bag slowly across the straw toward the beam while the dog watches him pass." A dog is on screen with no ledger entry, but the message tells the author to add LOC_BARN to PROP_DOG_TAGS (the dog-tags false match above); the right fix is a dog animal entry.
- **LOCATION_LIGHT_SOURCE_MISSING x4 — true authoring gap** (LOC_FARM_PORCH night/afternoon, LOC_BARN dusk have no `{light, source, practicals}` variant).
- **WEATHER_UNAUTHORED B035 — low value.** The scene `chunk_02::CHUNK_02_S1` mixes the drive home and the shed (B035 "Andre drove home and went straight to the storage shed."); the shot itself is interior. Real only for the outdoor beats of that scene.
- **SIZE_REVERSAL x5 — real pacing signal, plausible.** B001 scene S1: "Wide Establishing -> Medium -> Medium Wide -> Close-up -> Medium Two-Shot -> Medium Two-Shot -> Medium Close-up..." (5 reversals / 9 shots, no `size_exception`). B025: 5 reversals / 10 shots. Judge as true (director-pass material), WARN-level is right.
- **SCENE_TURN_COUNT x8 — true** (0 authored `scene_turn` on every scene opener) but authoring work only, not a defect in the script. **PROP_NO_SIZE_WORD x6 — true** (props have no size word, e.g. PROP_FINAL_NOTICE).
- **BLOCKING_STILL_PREDATES (scene_boundary_v1) — true by construction:** the stills were drawn before `scene_boundary_v1`, so blocking keys changed; they must be redrawn or rebound if the flag goes ON for a project with stills.

## 4. Flag interactions
- **`scene_boundary_v1` + `a1_fields_v1`, + `craft_s2_v1`, or + `line_split_v1` (frozen project): compile refused** with `the rebuilt director pass drops fill(s) that already have a still or take: ['B011__dp_arrival1']` (`director_wiring.py:279`). Pair runs: `a1_fields` rc=1, `craft_s2` rc=1, `line_split` rc=1; `set_facts_guard`, `beat_merge_v2`, `gap_g1`, `gap_g2`, `mf_pipeline_v2`, `pair_side`, `presence_widen`, `setup_fill` with `scene_boundary_v1` all rc=0. Leave-one-out of the 24: only dropping `scene_boundary_v1` clears the refusal (dropping `a1_fields`, `craft_s2`, `line_split` alone does not, because each of the other two still triggers it). Any of the three flags turns the director pass on (`director_wiring.py:111-118`), and with scene_boundary's `authored_scene_id` the rebuilt pass no longer reproduces B011's arrival fill.
- The same family shows in the fresh all-ON preflight: 59 `DIRECTOR_PASS_PENDING` ("B001 changed (authored_scene_id) since beats.directed.json was built and is not locked (run compile)"). `scene_boundary_v1` alone gives 0 of them; I did not isolate which partner in fresh mode.
- `beat_merge_v2` alone: preflight `BEAT_MERGE_PENDING` (needs `beat_merge_report.json`, written by finish). Expected until finish runs.
- Review classes are additive across flags (all-ON frozen = sum of single-flag classes: 9+8+8+2+2 HARD); no review finding appears only with two flags ON.
- Keyframe prompts (`plan_missing_scene_keyframes`): fresh OFF 68 items vs ON 67; the only prompt that differs is a missing Jaylen porch wide that exists only in OFF (shot `S011__dp_arrival1`). Prompts of the other 67 are identical; reference lists differ only in scratch paths. So no gap flag changes a still prompt on s3.
- Visible side effects in the video prompts (ON vs OFF fresh, attributed by the single-flag sweep): `gap_g3_v1` drops "Nobody looks into the lens" from 5 insert shots (S002, S036, S038, S039, S040); `craft_s2_v1` drops the "Performance: ..." sentence from 6 shots (S005, S013, S014, S015, S017, S029); `ambience_lint_v1` drops "murmur of students" from 4 dialogue shots (S017, S018, S027, S028). Cosmetic: with `craft_s2_v1` the prop detail ends with a double period (S005/S014 "...drives to the gym and back.."; the bible description already ends with a period), low severity.

## 5. Crashes / tracebacks
- `preprod review <dir> --code-only` when `beats.json` is absent (after a rejected finish): raw traceback, `FileNotFoundError`, `preprod.py:111` via cli. No clean message. Low severity (my harness triggered it).
- `preprod finish` rc=3 for s3 answers with flags ON: not a crash (clean rejection), listed in section 0.1 with its 3 + 2 messages:
  `bible: knowledge_facts must be a list ([] when the story hides nothing)`; `PROP_ANDRE_TRUCK is a vehicle or an animal: set kind and give it look + state`; `PROP_DOG_TAGS is a vehicle or an animal` (false positive, see 3); then `chunk_01/chunk_02: scenes must be a list with one entry per scene_id`.
- Compile refusal (rc=1) as in section 4: clean `DirectorPassError`, no traceback.
- No other tracebacks in any stage of 4 copies + 50 sweep compiles.

## 6. Stages NOT_RUN and why
| Stage | Why |
|---|---|
| `preprod prepare` condense / bible / chunk / review-lens / director rounds (LLM) | need the model; `prepare` itself was run once into a scratch dir (segmenting only) |
| `preprod finish` with flags ON | rejected at validation (no s3 answers for the new schemas); a patched bible got one level further and was rejected at the chunks, patching further = LLM authoring |
| `keyframes` / `pool_runner` stills and videos | Muse spend; only the offline prompt composition ran |
| `qc-audit`, `take-review`, `take-verdict` (take_verdict_v1), `scene-review`, face gate / take drift (gap_g4) | need takes / VLM |
| `animatic`, `assemble`, `deliver`, master assembler (gap_g6, scene_grade_v1), `otio_export_v1`, `sdh_v1` export, `jl_speech_v1` | need rendered clips / audio |
| lane runner / autopilot (`gap_g5_v1`, `speed_t_v1`), `foley_on_action_v1` | run on generated lane state / takes |
| `framing-gate --apply`, any write to the real s3 | not allowed (read-only) |
| G6 (`gap_g6_v1` branch `codex/gap-g6`, not merged), G7a/b, G8, G9 | not in `91ddb94a` |

Flags read in code and covered above (24): a1_fields_v1, set_facts_guard_v1, ambience_lint_v1, beat_merge_v2, craft_s2_v1, foley_on_action_v1, gap_g1..g6_v1, jl_speech_v1, line_split_v1, mf_pipeline_v2, otio_export_v1, pair_side_v1, presence_widen_v1, scene_boundary_v1, scene_grade_v1, sdh_v1, setup_fill_v1, speed_t_v1, take_verdict_v1.

## 7. What this means for the paid benchmark
1. Do not run the benchmark on s3 as it stands: re-run `preprod prepare` + the authoring waves with all flags ON first (new segmenter, `story_day`/`value_shift`, `scene_turn`, ledger kind/look/state, location light, weather, set_facts without character names).
2. Settle the `scene_boundary_v1` + (`a1_fields_v1` | `craft_s2_v1` | `line_split_v1`) refusal before it: either fix the director pass so it keeps a frozen fill when `authored_scene_id` changes, or run the benchmark on a project with no stills yet (fresh mode compiles fine).
3. Two check bugs to send back to their WP: the `dog tags` animal match (G1 `ENTITY_*`, wrong remedy on B042b), and whether `OVERLAP_SPEAKER_SPLIT` should apply to a single-narrator rolling caption (mf_pipeline_v2 / segmenter).
