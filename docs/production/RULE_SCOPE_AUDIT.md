# Rule scope audit: shared stages vs provider branches

Date: 2026-11-30. Status: DRAFT r2 (final: astra r2 applied, not re-reviewed), proposals only. No code changed.

**Owner request (2026-11-30).** State which stages are shared and which gates are branch-only. Check that the rules in
shared stages are right for every provider. Check that the rules inside a branch are right for that branch. The
risk to prevent: a future branch (Seedance, MiniMax, mixed routing) changes one branch and silently breaks the shared
part, so another branch fails.

**Inputs.**
- Prior maps: [PROVIDER_BOUNDARY.md](PROVIDER_BOUNDARY.md) (2026-11-27, D1-D16, M1-M10),
  [PROVIDER_INDEPENDENCE.md](PROVIDER_INDEPENDENCE.md), and
  [DIRECTOR_DECISION_INVENTORY.md](DIRECTOR_DECISION_INVENTORY.md).
- Muse measurements: [MUSE_IO_STUDY](MUSE_IO_STUDY.md) (2026-11-28) and the multi-action probe
  `projects/_muse_ma_probe_review/SUMMARY.md` (2026-11-29).
- [MUSE_STAGING_PROMPT_PROBE.md](MUSE_STAGING_PROMPT_PROBE.md) (2026-11-30). Its results are not in the repo yet.
- Code was read at `main` ef1a868a. Line numbers are from that commit.

## 0. Definitions and counting rule

- **Shared stage.** A decision that every provider route must obey: story, beats, continuity, rating mechanics, the
  cut plan, QC verdicts and assembly.
- **Branch.** Code or data that only shapes one provider's input or output: prompt wording, request size, batch and
  quota handling, the chaining trick, provider defect checks.
- Each rule gets one **primary verdict**:
  - **(a) SHARED.** The rule is true for any generator, so it belongs where it is.
  - **(b) LEAK.** A provider capability fact changes a shared-stage decision (a beat split, rating, gate, trim, cut
    plan or QC verdict), and it is not keyed by provider. It is a leak wherever the file lives.
  - **(c) BRANCH.** The rule only shapes one provider's input or output, and it is correct for that provider. If the
    code sits in a shared module with no plug-in, the row says so under "location". That is a structural issue, not
    a wrong rule.
- **(d) STALE / needs probe** is a separate column on top of the primary verdict. It means the rule was never
  verified on the route that uses it today, or later evidence contradicts it. Each row with (d) names a probe and
  its cost in sends.
- Counts below count rows. A row is one rule family (one or more file:line that make the same decision). Families
  whose scope nobody disputes are grouped into one row.

## 1. Stage map

| # | Stage | Scope | Module(s) | Branch plug-in interface today |
|---|---|---|---|---|
| S1 | Ingest (SRT/script → lines) | SHARED | `muse_studio/core/script_ingestor.py`, `srt_normalizer.py` | none. The line splitter reads `dialogue_budget.CLIP_S` (10 s) directly (`script_ingestor.py:181`). |
| S2 | Chunk / beats | SHARED | `preprod.py` chunk task `_CHUNK_RULES` (:611-622), `beat_merge.py` | none. Task text hard-codes "video model" weaknesses and "one principal action". |
| S3 | Bible / story facts | SHARED | `preprod.py` bible tasks, `story_fact_audit.py` | n/a (no provider facts found except the card read time, which is a viewer fact). |
| S4 | Lens reviews | SHARED | `preprod_review.py` `LENSES` :63, `_LENS_FOCUS` :984-1000 | none. The `generability` lens text names "image-to-video model with 5-10 s shots". |
| S5 | Director patch | SHARED | `preprod_director.py` (task :1228-1262, `_RED_HINT` :312) | none. Its accept gate rejects any beat left RED, and the RED list is Muse/Flow-derived. |
| S6 | Accept gates | SHARED mechanism | `preprod_review.py` HARD/WARN codes, `preprod_director.py:481` `red_open`, `blocking.py`, `director_pass.py`, `causal_state.py`, `muse_io_budget.py` (flag `muse_io_v1`, OFF) | none. `muse_io_budget.BUDGETS` + `world_rules.muse_io_budgets` override is a proto-profile, but it has no provider key. |
| S7 | Compile (beats → shot requests + prompts) | SHARED plan + BRANCH renderer, both in one file | `screenplay_compiler.py` | partial. `ScreenplayCompiler.capability_lookup` reads `world_rules.video_provider/video_model/max_cast_in_frame` (:608-615), but no Muse entry is loaded, so it returns None. The registry folder `providers/registry/boundary/{schema,muse}.json` exists but `load_registry` does not read it. Prompt text (six-part, timeline, negatives) is Muse wording inline. |
| S8 | Generability rating | SHOULD BE BRANCH-keyed, is SHARED | Muse: `preprod.py:2049 rate_shot(shot, bible)` + tables :1994-2040. AFP: `film_pipeline/drama/generability.py:118 rate_shot(decl, provider, model)` | AFP has the right shape (`RULES_MODEL`, `RATED_MODELS`, unknown model → UNKNOWN). Muse has no provider argument. |
| S9 | Stills (keyframes, refs) | BRANCH (stills provider: Muse Image, Codex image_gen, Flow image) | `keyframe_composer.py`, `ref_pack.py`, `job_dir.py`, `kf_staging.py`, `agentic/kf_check.py` | none. Still caps and "No text" suffixes live in shared builders. |
| S10 | Video send | BRANCH (Muse) | `batch_packager.py`, `parallel_pool_engine.py`, `lane_producer.py`, `prompt_repair_agent.py`, `core/broker_bridge.py`, `take_chaining.py` | AFP: `providers/base.py:19 VideoProvider`. Muse: none (direct). Import boundary is guarded (`tests/test_m3_import_boundary.py`). |
| S11 | QC / judge | SHARED core, Muse-calibrated thresholds | `film_qc_engine.py`, `studio_face/face_identity.py`, `speaker_lip.py`, `take_judge.py`, `take_review.py`, `take_verdict.py` (flag `take_verdict_v1`) | none. Thresholds are not keyed by route. |
| S12 | Take window (which seconds of a raw take are kept) | SHARED decision on BRANCH-shaped input | `screenplay_compiler.py` trims :191-203, `film_qc_engine.py:2216/2227/2664-2671/2705`, `shot_design.py:39`, `take_review.py:29`, `muse_io_budget.py` | none. The 10 s raw length is assumed in four modules. |
| S13 | Assemble | SHARED | `master_assembler.py`, `animatic_builder.py` | n/a |
| S14 | Sound | SHARED mix; BRANCH dialogue route (native audio vs voice + lip-sync) | `master_assembler.py:1402-1404`, `speaker_lip.py`, `srt_diarizer.py`, `dialogue_budget.py` | `muse.json native_dialogue_audio` (not read by code). |

**Structural findings.**
- **SF1.** S7 mixes the shared shot plan with the Muse prompt renderer. A second branch today would have to edit the
  shared compiler.
- **SF2.** S8 has two raters. The Muse rater has no provider key, and its tables were ported from the Flow/AFP rater
  (`.claude/skills/muse-director/references/generability.md` header: "Ported from AFP-stable … film04").
- **SF3.** Two proto-profiles exist and neither is read as a profile: `registry/boundary/muse.json` and
  `muse_io_budget.BUDGETS`. AFP has a third shape: `providers/capability.py` with `registry/{flow,minimax,vilao}.json`.
- **SF4.** The facts disagree with each other. Cast in frame is 3 (`preprod_review.py:77`), 4
  (`blocking.py:33 GROUP_CAST_MAX`) and null (`muse.json max_cast_in_frame`). The send cap for UNKNOWN is 3 in
  `preprod.py:86` and in the skill's line 47, but 1 in the skill's line 39. **Corrected after astra r1-01/r1-14:**
  the three cast values have different meanings (non-wide warning, wide group-fill trim, no compiler cap). The send
  caps are per provider: Muse 3 per OWNER_POLICY:89-91, AFP 1. They are not one fact stated in three places.
  Only the skill's line 39 is a real mismatch, and it is a doc fix.

## 2. Rule inventory

Columns: id · file:line · stage · rule · origin (route, date, defect) · primary verdict · stale/probe.

### 2.1 Text on screen

The Owner's no-readable-text rule is five different rules. They need separate verdicts, because relaxing one must
not delete another.

| id | file:line | stage | rule | origin | verdict | stale / probe |
|---|---|---|---|---|---|---|
| T1 | `preprod.py:2011` (RED_RULES) | S8 | "readable text" → RED (never sent) | Flow film04 SC02_g1 t2 reject: `film_pipeline/drama/generability.py` READABLE_TEXT, d9f453ad 2026-11-08. Ported to Muse in b03ae765 2026-11-23. The Owner gives 2026-11-13/14 (Flow / Muse chat) as the origin; no repo doc confirms that date (searched DIRECTOR_DECISION_INVENTORY F17/H23, GAP_REMEASURE:405 AP1 gibberish signage, STATUS_ARCHIVE). | **b** | **d.** The Owner test of 2026-11-30 (Muse **T2V**, one 10 s take: a readable letter plus a front-to-over-shoulder move) contradicts it. That test is n=1, owner-reported, with no file in the repo. The pipeline route is **I2V** from a first frame, which is unverified. Probe P1. |
| T2 | `preprod.py:618-619` chunk rule 6 | S2 | the beat writer must avoid "readable text" (with pouring, counting, …) because "the video model cannot do" them | b03ae765 2026-11-23 | **b** | d, P1 |
| T3 | `preprod_review.py:984-1000` `_LENS_FOCUS["generability"]` | S4 | lens prompt: "image-to-video model with 5-10 s shots … text or numbers on screen … one action per beat … more than 3 characters" | 92b30876 2026-11-23 | **b** (four provider facts in one shared prompt) | d, P1/P2/P5 |
| T4 | `preprod_review.py:644`, `:1282` | S6 | patch hint "no readable text" attached to RED_SHOT_OPEN | 92b30876 2026-11-23 | **b** | follows T1 |
| T5 | `preprod_director.py:312` `_RED_HINT`, `:1258-1259` | S5 | the director's answer is REJECTED if a written beat stays RED for readable text | WP P, 2026-11-29 | **b** | d, P1 |
| T6 | `preprod_director.py:97` CAPTION_MAX, `:1232-1244`; `story_fact_audit.py:32-34` | S5/S13 | `scene_card_overlay` is a post-burned card (≤64 chars, ≤2.6 s, 25 cps) and "the only on-picture text" | WP P | **a**. The carrier works for any generator. Only the word "only" inherits T1, so it changes when T1 changes. | — |
| T7 | `screenplay_compiler.py:1629, 1649, 1811, 1824`; `srt_diarizer.py:294` | S7 renderer | prompt line "No new lettering. No on-screen text, subtitles, watermarks, or logos." | In the M6 Muse baseline 725a7f06 2026-11-21. The earlier history is squashed. The documented defect is Muse native-audio takes with burned-in subtitles: lessons L66 (fe63c302 2026-11-24) and L70 (2740a806 2026-11-25). | **c**: correct for Muse. It is over-broad: it also forbids diegetic text. | Split it into "no subtitles/captions/watermarks" (keep for Muse; never removed by a text relaxation) and "no lettering" (profile-keyed). |
| T8 | `keyframe_composer.py:163, 338, 390, 635, 1005-1013`; `ref_pack.py:53`; `batch_packager.py:514, 527`; `studio_face/kf_text.py:27-36, 50-60` (`blank_sign_v1`: if a first frame shows text but is missing any of the four story-text fields, the still prompt asks for "every surface blank") | S9/S10 | still and send prompts end "No text …" | stills gibberish lettering (AP1 S501 signage, GAP_REMEASURE:405). Exact origin unknown. | **c** for stills routes that render gibberish | d. It blocks a readable-letter first frame even when Codex image_gen can draw one (the codex-cli-image-gen route). Probe P1 (the first-frame half). |
| T9 | `film_pipeline/drama/generability.py:28-67` READABLE_TEXT (and 7 sibling rules) | S8 AFP | RED for Flow omni-1.2-flash, keyed by `RULES_MODEL` | d9f453ad 2026-11-08, film04 evidence | **c**. The shape is right. | Flow paused; no probe. |
| T10 | `preprod.py:1994-2003` `_SMALL_OBJ` (letters, notes, paper, documents) + `_HAND_VERB` → RED at `:2076-2081` | S8 | hands on a small object → RED | ported Flow HANDS_SMALL_OBJECTS (generability.md). No single Muse commit was found. | **b** | d. It also blocks "she holds the letter", the shot the Owner tested. P1 + P4. |

### 2.2 Duration, trim and window

| id | file:line | stage | rule | origin | verdict | stale / probe |
|---|---|---|---|---|---|---|
| D1 | `screenplay_compiler.py:183-190` SHOT_DURATIONS_S (5,10), REQUEST_DURATION_S 10, REQUEST_10S_KEY "muse_request_10s" | S7 | every shot requests 10 s | 448e06a8 / 86080b9e 2026-11-25. Owner confirmed Muse renders 10 s natively (STATUS_ARCHIVE:786-789). | **b**. Allow-listed in the guard as M1. | — |
| D2 | `screenplay_compiler.py:191-203` BEAT_TRIM_MIN/MAX/TAIL, SHORT_SILENT_TRIM_S 3.5, SHORT_USE_CLIP_S 5.0, LONG_SILENT_TRIM_S 8.0, LONG_TRIM_OVERRIDE_MIN_S 6.5, PRE_ACTION_MAX_S 6.0 | S7/S12 | kept length per silent shot | 3.5 s from 725a7f06 (5 s era). The 10 s request came in 48699d7a 2026-11-25. | **b**. **Unguarded**: `LIMIT_NAME` has no TRIM, so SHORT_SILENT_TRIM_S and LONG_SILENT_TRIM_S are invisible to the guard. | **d.** MUSE_IO_STUDY measured a usable silent window of wide 8.0 / two 8.0 / MCU 6.5 / MS 4.0 / insert 8.0 / OTS 4.0 s. Kept today is 3.5 s/gen. This is the ship-gate waste: s3 B001-B004 rendered 4 × 10 s for 14 s of film. P3 (0 sends: re-measure from existing verdicts) + a 6-send confirm. |
| D3 | `screenplay_compiler.py:150` `estimate_dialogue_timing(dialogue, clip_s=10.0)` | S7 | dialogue fit assumes a 10 s clip | 725a7f06 baseline | **b**. Unguarded (a parameter default). | — |
| D4 | `screenplay_compiler.py:176-181` SHORT_LINE_MAX_WORDS 3, SHORT_LINE_WINDOW_S 8.0, DIALOGUE_FIT_MIN_S 4.0, DIALOGUE_FIT_MAX_S 8.0 | S7 | dialogue window bounds inside a 10 s take | b2dfdd04 2026-11-25 era | **b**. Unguarded (no CLIP/DURATION in the names). | — |
| D5 | `dialogue_budget.py:11-34` CLIP_S 10, SPEECH_WORDS_PER_S 2.4, SPEECH_START_S 0.5, SPEECH_TAIL_S 1.0, ≤20 words | S1/S2/S7 | words per line | b2dfdd04 2026-11-25 (measured pace B14, doc not located) | **b**. CLIP_S is allow-listed (D14). SPEECH_WORDS_PER_S, START and TAIL are unguarded. The speech rate is the provider's native-audio pace, not a story fact. | MUSE_IO_STUDY per-shot word budgets (MCU 14, MS 19, two 16, OTS 9) already differ from the flat 20. |
| D6 | `script_ingestor.py:181`, `preprod.py:1604` ("fits a 10 s clip"), `director_pass.py:2338, 2350` | S1/S2/S6 | split long lines to fit 10 s | 2026-11-25 | **b** | — |
| D7 | `beat_merge.py:39-50, 262` MAX_MEMBERS 3, SILENT_CHAIN_MAX_S 9.5, CLIP_S 10, gated on `muse_request_10s` | S2/S6 | merge silent beats into one 10 s render | 2026-11-25 | **b** | — |
| D8 | `muse_io_budget.py:23-45, 91` SHORT_SILENT_S 3.5, MAX_MERGE 3, BUDGETS (hold_s, max_actions, max_words per shot type), task text "Muse always returns 10 s" | S6 | Muse-measured window budget (flag `muse_io_v1`, OFF) | MUSE_IO_STUDY 2026-11-28 | **b** today (no provider key). It is the right content and should become the Muse profile. | — |
| D9 | `shot_design.py:39` TRIM_MAX_S 9.5; `:105` matches the compiler string "One continuous action:" | S7/S12 | trim cap; the shot designer parses the Muse prompt text | 2026-11-25/26 | **b**. The `:105` string coupling means a renderer change breaks a shared stage. | — |
| D10 | `film_qc_engine.py:2216` fallback trim 3.5 if clip ≤5.5 else 7.5; `:2224-2230` `short_trim_of_long_clip` ≤5.0 (`:2705` is the repeated-line cut, not a trim: astra r1-06) | S11/S12 | QC trim assumes 5 s or 10 s raw | 2026-11-25 | **b** | follows D2 |
| D11 | `preprod.py:943-964` CUT_S_PER_SHOT 5.17 | S2 | shot-count estimate from mean kept seconds per shot | Muse-measured | **b** (low impact, estimate only) | — |
| D12 | `screenplay_compiler.py:1551, 1555` ("exactly 10 seconds", "exactly 16:9"), `:1749, 1783` timeline `[0-0.5s] … settle`; `srt_diarizer.py:287` "[0.5-9s]" | S7 renderer | Muse prompt timing format | 725a7f06 | **c** (location: shared module, no renderer) | — |
| D13 | `film_qc_engine.py:2664-2671` dialogue kept window −0.25/+0.60 s, min 1.5 s; duplicate `preprod.py:986-989` KEPT_* | S12 | editorial lead and hold around speech | 2026-11-25 | **a** (an editing fact). It is a duplicate that should have one source. | — |
| D14 | `take_review.py:29` MIN_WINDOW_S 0.5 | S12 | minimum usable window | — | **a** | — |
| D15 | `story_fact_audit.py:32-34` SCENE_CARD_MIN_CLIP_S 0.6, CARD_READ_CPS 25, CARD_READ_MIN_S 1.0 | S3/S13 | card read time | WP P | **a** (a viewer fact) | — |

### 2.3 Actions per shot

| id | file:line | stage | rule | origin | verdict | stale / probe |
|---|---|---|---|---|---|---|
| A1 | `preprod.py:613` chunk rule 5 "One principal observable action per beat" (+ lens T3 "one action per beat", "fast or multi-step motion") | S2/S4 | beat granularity | b03ae765 2026-11-23. Earlier: H11 causal dependent actions (Flow: clip two-step fails), DIRECTOR_DECISION_INVENTORY:127. | **b** | **d.** In MULTIACTION 2026-11-29 (n=1 per cell), arm B (two ordered actions) scored 8/12 actions in order with a 7.0 s window; arm A (one action) had a 5.4 s window. MUSE_IO_STUDY: Muse finishes one action at 2-3 s whatever the timeline says. P2. |
| A2 | `screenplay_compiler.py:1732` "One continuous action:" | S7 renderer | prompt wording | 725a7f06 | **c**. Coupled to D9 `shot_design.py:105`. | — |
| A3 | `causal_state.py:39-45` MULTI_DEPENDENT_ACTION (GREEN → AMBER) | S6 | a shot whose second action depends on the first is downgraded | H11, STATUS_ARCHIVE:626 | **b**. The causal check is shared; the downgrade level is a capability fact. | d, P2 |

### 2.4 Generability tables and rater

| id | file:line | stage | rule | origin | verdict | stale / probe |
|---|---|---|---|---|---|---|
| G1 | `preprod.py:2008-2025` RED_RULES: pouring, counting, released object falls, mechanism stops part way, body enters a fixed gap | S8 | RED (0 sends) | Flow film04 (AFP RULES), ported 2026-11-23 | **b** | **d.** Unverified on Muse I2V. P4. |
| G2 | `preprod.py:~2017-2024` AMBER_RULES: walks in/out, sit/stand, any door, large object, turn to partner, crowd, throw | S8 | AMBER (2 sends) | same | **b** | d, P4 |
| G3 | `preprod.py:2049` `rate_shot(shot, bible)` | S8 | the Muse rater has no provider/model key; an unknown provider gets Muse/Flow levels instead of UNKNOWN | b03ae765 | **b** (structural) | — |
| G4 | `preprod.py:86-87` TAKES_BY_LEVEL GREEN 1 / AMBER 2 / UNKNOWN 3 / RED 0; floor of 2 for dialogue `:2104` | S8/S10 | sends per level | — | **b** (retake economy is a provider fact: price, quota, variance) | **d.** Divergence: `generability.md:39` says UNKNOWN 1 exploratory send; `:47` and the code say 3. |
| G5 | `preprod.py:2063, 2066` source_action / body-part-only opening → RED; `kf_staging.py:186-232` lower limbs RED, hands AMBER in wide/medium | S8/S9 | anatomy weaknesses | 2026-11-24 kf staging (bb3cb53d era) | **b** | d, P4 |
| G6 | `preprod.py:2095` digit in dialogue → AMBER | S8 | spoken numbers misheard | — | **b** (native-audio fact) | — |
| G7 | `director_pass.py:1970, 1985, 2075` AMBER hand-on-prop → "framed medium wide so hands stay small"; `:2122, 2278` insert text "no hands, no face in frame" | S6 | shot design steered by a hand weakness | WP-MF 2026-11-27 | **b** | d. It blocks the letter-in-hand insert. P1/P4 |
| G8 | `location_graph.py:300` vehicle in a wide → AMBER | S6 | — | gap_g1 | **b** (low) | — |
| G10 | `film_pipeline/production/plan.py:589-592` (Gate 3), `film_pipeline/cli.py:1321` | S8 AFP | `generability_issues(decl)` is called **without the route**. A MiniMax shot can therefore be blocked by Flow READABLE_TEXT at plan time, even though `generate.py:444-450` rates the correct route. | ported b03ae765 | **b** (astra r1-08). The table itself (T9) is branch; using it here is a leak. AFP is paused, so ship impact is low. | — |
| G9 | `preprod_review.py:636-648` RED_SHOT_OPEN HARD, RATING_MISSING HARD; `preprod_director.py:481` red_open blocks ship | S6 | "a RED shot is never sent" | 92b30876 | **a**. The mechanism is shared; what counts as RED, and whether an exception exists, come from the route's profile (`sends`; astra r2-13). | — |

### 2.5 Cast and refs

| id | file:line | stage | rule | origin | verdict | stale / probe |
|---|---|---|---|---|---|---|
| C1 | `preprod_review.py:77` MAX_CAST_IN_FRAME 3 → CAST_OVER_FRAME (:517) | S6 | — | 92b30876; film08 cast-in-frame (STATUS_ARCHIVE:580) | **b**. Allow-listed M1 / D13. | d. A different meaning from C2 and `muse.json` (null), not a conflict (r1-01, r2-17). P5 measures each meaning. |
| C2 | `blocking.py:33` GROUP_CAST_MAX 4 ("video cast cap") | S6 | group fill keeps ≤4 in frame | blocking_v1 | **b**. **Unguarded** (the name has no CAST_IN_FRAME). | d, P5 |
| C3 | `keyframe_composer.py:64` MAX_STILL_CHARACTERS 2; `ref_pack.py:30, 357-358` MAX_STILL_REFS 4, LEGACY 2 / GROUP 3; `job_dir.py:51` STILL_MAX_REFS 4 | S9 | stills input limits | M1 list | **c** (location: shared builders). Allow-listed. | — |
| C4 | `kf_staging.py:477` WIDE_DIALOGUE_MAX_WORDS 12 | S9 | lips are unreadable in a wide | — | **a** (viewer legibility). The same 12 words also cap one clip's line length (`kf_staging.py:489`, `screenplay_compiler.py:602`); that use is a provider fact and moves to `speech.max_words` (astra r2-17). | — |

### 2.6 Send branch (Muse) and Flow

| id | file:line | rule | verdict |
|---|---|---|---|
| B1 | `parallel_pool_engine.py:87-88`, `lane_producer.py:60-61` | batch 6 video / 4 still (muse.json video_batch_size 6, still_batch_size 4) | **c** |
| B2 | `take_chaining.py:53-70, 688, 757-758` | MAX_CHAIN_DEPTH 2, VIDEO_MAX_IMAGES 4, luma/RB/hist thresholds, chain sentence, OPENING_MAX 400 | **c**. Muse: a chain holds its own face (`chain_keeps_face`). Invalid across providers: see §3.4. |
| B3 | `batch_packager.py:22, 32-34, 184`; `lane_producer.py:568` | 1280×720, ref ≤1 MB / 1536 px, duration 10.0 | **c** |
| B4 | `prompt_repair_agent.py` | "Hands remain completely below frame", articulation repair, timecode strip | **c** |
| B5 | `screenplay_compiler.py:87` HAND_GUARD, `:1091` SIXPART_NEGATIVES, `:62-63` SIXPART_MAX_CHARS 2800, `:1766` "Lips remain completely closed…" | Muse prompt guards. The closed-lips line ties to the 2026-11-13 no-talking-from-still finding (STATUS_ARCHIVE:3188). | **c** (location: shared compiler) |
| B6 | `film_pipeline/production/takes.py:184-191, 237, 246-252`, `dailies_triage.py:316-321` | Flow Gemini sparkle exception (f12dc28d 2026-11-14) | **b** (astra r1-18). The question builder adds the exception to the review of **every** take, with no provider key. Triage warns using one corner threshold shared by all providers. |

### 2.7 Shared QC and story gates (grouped)

| id | file:line | rule | verdict | note |
|---|---|---|---|---|
| Q1 | `studio_face/face_identity.py:34-53` FACE_ID_MIN 0.45, OTHER_ID_MIN 0.30, DRIFT_RUN_S 1.0, small-face waivers; `agentic/kf_check.py:45-48` ID_MIN 0.35 | face identity | **a** | Calibrated on Muse (cf766f4b, L67). MULTIACTION case 4: small-face median 0.17-0.30, unreliable. Recalibrate per branch on its golden. **Proposed change, owned by `STAGE_OPTIMIZATION_20261130.md` (stage-opt session) (OE7):** below the measurable floor (small, moving, occluded) the verdict becomes INCONCLUSIVE, not REJECT; measurable faces keep REJECT; a test like test 13 pins both. On Muse, INCONCLUSIVE goes to the agent's sheet-based review of the kept window. AFP's handling of IDENTITY_DRIFT was not checked in this audit: until AFP is shown to have an equivalent review, AFP keeps today's REJECT, so the shared change does not loosen the other branch. |
| Q2 | `film_qc_engine.py:715-750` | cut detection | **a** | MULTIACTION: false cut flags (quality defect, not scope). |
| Q3 | `film_qc_engine.py:2541` FROZEN_MOUTH 0.15; `speaker_lip.py:35-48` | lip activity | **a** | Native-audio calibration; separate voice + lip-sync branches need their own calibration. |
| Q4 | `film_qc_engine.py:1758` | WER ≤ 15 % | **a** | — |
| Q5 | `film_qc_engine.py:2375`; `animatic_builder.py:27-28` | 16:9, 1280×720 delivery | **a** | — |
| Q6 | `master_assembler.py:1402-1404`, `:209` | −16 LUFS ±1.5, TP −1.5; blackdetect | **a** | — |
| Q7 | `take_verdict.py` (take_verdict_v1) | PASS/FLAGGED/FAIL; the kept span caps the master cut | **a** | — |
| Q8 | `preprod_review.py` AXIS_MISMATCH, LOCATION_*, PRESENCE_*, ADDRESSEE_MISSING, MUST_SHOW_*, PROP_*, MISSING_CARRIER, CAPTION_UNREADABLE, CONDENSE_DROPPED_FACT, BEAT_WITHOUT_SHOT; `causal_state.py`, `location_graph.py`, `preprod_axis.py`, `addressee.py` | story and continuity gates | **a** | `preprod_review.py:369` PRESENCE_HIDDEN text "the model may draw an empty mark" is a generic generator fact. Keep it. |
| Q9 | `blocking.py`, `director_pass.py:762-1162` codes (SIZE_REVERSAL, CU_BUDGET, FACE_SHARE, CU_RUN, JUMP_CUT, SINGLES_RUN, …) | film grammar | **a** | thresholds not audited (no provider wording found) |

### 2.8 Counts

| primary verdict | rows |
|---|---|
| (a) SHARED | 15: T6, D13, D14, D15, G9, C4, Q1-Q9 |
| (b) LEAK | 31: T1-T5, T10, D1-D11, A1, A3, G1-G8, G10, C1, C2, B6 |
| (c) BRANCH | 11: T7, T8, T9, D12, A2, C3, B1-B5 |
| total | 57 (r1 added G10 and moved B6 from c to b) |
| (d) stale / needs probe (overlay) | 16: T1, T2, T3, T5, T8, T10, D2, A1, A3, G1, G2, G4, G5, G7, C1, C2 (astra r2-17; P5 measures each cast meaning, it does not pick one number) |

**Top 5 leaks** (by ship impact and by branch-break risk):
1. **Readable-text RED cluster.** `preprod.py:2011` (+ `:618`, `preprod_review.py:994-998`, `preprod_director.py:312/1258`,
   `_SMALL_OBJ` `preprod.py:1994`). A Flow film04 fact is gated as universal, and the Owner's 2026-11-30 test
   contradicts it on Muse T2V.
2. **Silent trim 3.5 s.** `screenplay_compiler.py:197-199` (SHORT_SILENT_TRIM_S, LONG_SILENT_TRIM_S), + `film_qc_engine.py:2216`.
   This is the ship-gate waste, and the guard cannot see it.
3. **One action per beat.** `preprod.py:613` (+ `causal_state.py` MULTI_DEPENDENT_ACTION, lens T3).
4. **Unkeyed rater with Flow-ported tables.** `preprod.py:2049` + `:2008-2025`. A new provider inherits Flow/Muse
   RED/AMBER instead of UNKNOWN.
5. **Cast facts with different meanings; one is unguarded.** These are not one number (astra r1-01). The profile
   needs one field per meaning.
   - `preprod_review.py:77` = 3. Warns on a **non-wide** frame (`:500, 516-518`).
   - `blocking.py:33` = 4. **Trims** who appears in the wide group fill (`director_pass.py:2209-2227`).
   - `muse.json` = null. The compiler applies no cap, and an author cap wins (`screenplay_compiler.py:602-619`).

### 2.9 Probes (none run here; Muse sends need no Owner approval, other providers do)

| probe | question | design | cost |
|---|---|---|---|
| P1 | Can Muse **I2V** keep a readable letter (insert, and held in hand at MCU) without burned subtitles? Can a still route draw the readable first frame? | Reuse MUSE_STAGING_PROMPT_PROBE cells L1 (letter insert) + L2 (MCU, 2 ordered actions). n ≥ 3 per cell. First frame by Codex image_gen. Pass = ≥2/3 readable through the kept window, 0 burned subtitles. | ~6-12 Muse sends (the probe is already designed; its results are not in the repo at 2026-11-30) |
| P2 | Max ordered actions per shot type | Confirm wave of MULTIACTION arms A/B at n=3 × wide / MS / MCU. **Add arm C' = today's path** (two beats merged into one shot by `beat_merge`). C' shows whether beat granularity must change, or whether merging already suffices (astra r1-07). Add a **two-shot** cell, the other type with a two-action budget (6/6 windows in MUSE_IO_STUDY). Pass = both actions inside the kept window, not merely in order: today 8/12 in order, 6/12 in window, one take (2_B) held both (astra r2-20). | 24 + 12 = 36 sends |
| P3 | Usable hold per (shot type × silent/dialogue) at a 10 s request | Re-measure from MUSE_IO_STUDY + MULTIACTION verdicts. Then confirm two cases: wide/two silent at 8.0 s, **and** MS dialogue with action before speech. In the second case, the QC speech span and the pre-action must survive the trim (astra r1-06). | 0 + 12 sends |
| P4 | Which ported Flow RED/AMBER families hold on Muse I2V | One cell per family, n=2: 6 RED + 7 AMBER table families, plus off-screen turn (UNKNOWN) and two-body action (AMBER), so 15 families. G5 is split. Hands-only is a model fact, so it is probed. "Only hands in a wide/medium" is a framing contradiction, so it stays HARD (astra r1-15). Add four families rated outside both tables (`preprod.py:2062, 2074`, `kf_staging.py:190`): hands-only, lower-limb-only, `source_action`, hand on a pinned prop, so 19 families (astra r2-18). | ~38 sends |
| P5 | Cast in frame, per meaning | 4 and 5 people in a wide (C2), and 4 in a medium (C1, non-wide), n=3 | 9 sends |

## 3. Target design: provider capability profile

### 3.1 One profile, grown from what exists

There are three proto-profiles: `registry/boundary/muse.json`, `muse_io_budget.BUDGETS` (+ the
`world_rules.muse_io_budgets` override), and AFP's `providers/capability.py` + `registry/{flow,minimax,vilao}.json`.
Merge them into one schema. Do not add a fourth. The profile key is
**(stage ∈ {still, video}, provider, model, input_mode ∈ {i2v, t2v, ref, chain})**. Stills and video are different
providers, and T2V and I2V have different capabilities (the Owner letter test was T2V).

Fields. Each fact carries `{value, status: VERIFIED|PORTED|UNKNOWN, evidence: path/commit, date}`.
- `render`: request lengths allowed (e.g. [10]), aspect, resolution, cost per second.
- `hold_s` by **(shot type × audio: silent | dialogue)**: usable seconds per take.
  - Why audio is part of the key: MS today holds 4.0 s silent and 8.5 s dialogue (`muse_io_budget.py:33-44`). One
    value per framing would cut lines (astra r1-06).
  - Replaces D2/D4/D7/D9/D10.
  - Also replaces every trim **writer**: `director_pass.py:182-191, 1674-1685`, `staging.py:274-293` and
    `preprod.py:992-1013, 2606-2611` (astra r1-16).
  - Also replaces the legacy 5 s path and the dialogue/hybrid 10.0/7.5 literals
    (`screenplay_compiler.py:191-195, 1477-1489, 1652-1664`, astra r1-05).
- `max_actions` by shot type: ordered actions that land in the window. Replaces A1/A3.
- `speech`: words/s, start/tail, `max_words` by shot type, `native_dialogue_audio`, `talking_from_still`. Replaces D5/D6.
- `text`: `diegetic_text` (readable | gibberish | unknown) and `burns_subtitles` (bool). These are two fields, so the
  subtitle ban (T7) and the diegetic-text rule (T1) can never be confused.
  - Hands on a small prop are a **separate** field, `hands_on_small_prop`. This covers keys, money, glasses and
    phone in T10, and `source_action` and hand-on-prop in G5/G7. Relaxing text then never relaxes hands
    (astra r1-03).
  - The still-side `blank_sign_v1` suffix (T8) reads the still route's `diegetic_text`, not a constant
    (astra r1-02).
- `cast_in_frame`: `{non_wide_warn, wide_fill_cap}`, plus the rule that an author cap wins. Two meanings, so two
  values (astra r1-01).
- `refs`: max_still_refs, max_video_refs, first_frame, last_frame, `chain_keeps_face`, `ref_keeps_face`, plus two new
  fields (astra r1-19):
  - `chain_mode`: extra_ref | replace_first_frame (`take_chaining.py:730-747, 776-799`).
  - `frame_and_refs_combinable`: MiniMax is "no" (`route.py:84-90`).
- `generability`: list of rule families `{id, pattern-or-lens-text, level, status, evidence}`. These are the Muse and
  Flow RED/AMBER tables as data. A family missing from a profile → UNKNOWN.
- `sends`: takes per level, batch sizes, daily quota. These are **per provider and stay separate** (astra r1-14):
  - Muse: UNKNOWN 3, dialogue ≥ 2 (OWNER_POLICY:89-91).
  - AFP: UNKNOWN 1, plus its RED exception bound to version, prompt hash, expiry and budget (`generate.py:455-475`).
- `preflight`: the renderer's own pre-dispatch checks. These are camera/aspect keywords, the hold + hand sentence,
  and Unicode ref names (`film_qc_engine.py:269-278, 328-342`, `screenplay_compiler.py:1112-1119, 1943-1946`).
  They move with the renderer, so Muse wording never blocks a new renderer (astra r1-09).
- `prompt`: renderer id, max chars, format (six-part, timeline), the negatives list.

### 3.2 How shared stages read it

- Each shared stage takes a resolved `profile` argument. It never imports a provider module, and it never names a
  provider in a prompt. Prompt text in S2/S4/S5 is rendered from profile fields ("the video model renders
  {render}s; it keeps {hold_s[type]}s of a {type}; weaknesses: {families with level RED/AMBER}").
- The rater becomes `rate_shot(shot, bible, profile)`: the AFP shape, applied to Muse. RED/AMBER come from
  `profile.generability`. Flag OFF: PORTED rules keep their level (today's behaviour). Flag ON: a PORTED family is
  UNKNOWN on that route until a probe marks it VERIFIED. Families with Muse evidence enter the Muse profile as
  VERIFIED, not PORTED: L18 (hand on a small prop) and L27 (held object released to fall) stay RED (astra r2-04).
- Trims and holds come from `profile.hold_s`. The 10 s assumption disappears from the compiler, QC, shot_design and
  beat_merge.
- Renderer interface: `render_video_prompt(shot_plan, profile) -> str`, plus `render_still_prompt`. The Muse renderer
  keeps today's text byte for byte. `shot_design` must read structured fields from the plan, not parse
  "One continuous action:" (D9).
- **Three states, never merged** (astra r1-10; the r0 draft contradicted itself here):
  1. Flag OFF → today's Muse constants, byte-identical output.
  2. Flag ON, route registered, no rating data for a family → that family is UNKNOWN.
     - Sends = that provider's UNKNOWN cap.
     - No trims are taken from another route.
     - A stage that needs `hold_s` and has none fails loudly.
  3. Route not registered → stop at payload build, with no fallback to Muse. This is the AFP rule
     (`tests/test_provider_routing.py:292-295`).

### 3.3 Mixed per-shot routing

- `film.json` / `world_rules` gives a default route. A shot may override it (`route: {still, video}`). This is the
  PROVIDER_INDEPENDENCE §3 per-shot override.
- **Route before split** (astra r1-11).
  - Key the route on the **source segment** (SRT line / script segment id), so it exists before ingest split
    (`script_ingestor.py:181-191, 276, 473`), chunk word limits (`preprod.py:606-608`) and merge. A shot or beat
    override is written back to its source segments (astra r2-10).
  - Both merge paths must refuse members on different routes: `beat_merge` and the director's `_op_merge`
    (`preprod_director.py:708`), which can copy a dialogue beat (astra r2-10).
  - `beat_merge` copies the first beat. It must not drop a later member's override when it does so
    (`beat_merge.py:136-145, 258-265`).
- **Route selection** (astra r1-13).
  1. The shot's explicit override.
  2. Drop routes that cannot do the shot, e.g. native dialogue or a frame + refs combination
     (`route.py:52-61, 77-99`).
  3. Rate each remaining route.
  4. Pick by a **fixed preference order** from film.json. Never compare cost across routes, because the units
     differ: Flow credits, MiniMax USD/s, Vilao VND/request.
  - The chosen route and its level are recorded on the shot. Rating never depends on a route that rating itself
    chooses, so there is no loop.
- **Re-use keys.** `render_fingerprint` (`design_check.py:44-57`) and the rating cache (`preprod.py:2119-2153`) must
  include provider, model and input_mode. Otherwise a route change re-uses the old route's take or rating
  (astra r1-12). `keyframe_key` (`screenplay_compiler.py:1888`) must include the **still** route too. Today the
  composer skips generation when a full-size PNG exists under the key (`keyframe_composer.py:679`), so a still-route
  change would feed the old still into the new video (astra r2-11).
- Hold, trim and the word budget are read from the **chosen** route's profile. The cut plan is computed after
  routing.
- **What must not cross routes.**
  - Chaining (B2): a chain parent must share the child's video route, because `chain_keeps_face` is a per-provider
    fact.
  - Q1/Q3 depend on the speech route, not only on thresholds (astra r1-17).
    - Native audio: lip QC runs on the raw take, as today.
    - Post-dub route: lip QC **and WER** move to the dubbed cut. Today `verify_native_dialogue` runs on the raw
      clip whenever the shot has lines and emits DIALOGUE_MISMATCH (`film_qc_engine.py:2383, 2475, 2502`). A
      post-dub route skips it at take level (astra r2-12).
    - A face that cannot be measured (back to camera) stays INCONCLUSIVE. It never gates a cross-route cosine
      check.
  - The subtitle ban is per renderer.
- **Cross-branch risk: identity.** The KF anchor and the face gate are image-level and shared. A cut between two
  routes can drift in face and colour even when each passes its own gate. Add a cross-route continuity check: the
  face cosine between adjacent shots of the same character, with grade/LUT matching in assembly.

### 3.4 What stays shared (must not move into branches)

- Story, beats, bible, must_show, story-fact carriers, `scene_card_overlay`. Carrier rule (astra r1-04; this is why
  T6 keeps "only"):
  - A carrier counts only if it is **visible in the kept master** (`story_fact_audit.py:228-250`,
    `master_assembler.py:1815-1826`).
  - An insert still with a readable letter counts only after it is assembled and audited the same way.
  - Prompt wording never counts.
  - Planned vs kept (astra r2-06). Preprod reviews with `plan_only` and can raise HARD MISSING_CARRIER before a
    master exists (`preprod_review.py:783, 845`). After assembly the audit reads only `kind=card` entries from
    `scene_card_overlay`. A new carrier kind therefore needs a planned entry that preprod accepts **and** a
    kept-master entry that the audit reads.
  - Merging beats must keep carriers. Today a silent merge copies the first beat and `_union_fields` skips cards,
    so a card on the second beat is lost (`beat_merge.py:225, 258`, astra r2-07).
- The axis, addressee, presence, location, causal state and prop custody gates.
- The RED-blocks-send mechanism (G9). Its exception policy is per provider: none on Muse; on AFP an Owner exception
  bound to version, prompt hash, expiry and budget (`generate.py:455-475`, astra r2-13).
- The take verdict, the kept span capping the cut, and assembly, loudness and delivery spec.
- Face identity, as an algorithm.

## 4. Regression guard

### 4.1 Existing guards

- `tests/test_provider_boundary_registry.py`, `_coverage.py`, `_constants.py`, `_sync.py`.
- `tests/test_m3_import_boundary.py`: muse_studio does not import film_pipeline except through `core/broker_bridge.py`.
- Goldens: `tests/test_production_film03_golden.py`, `src/muse_studio/tests/golden/`.
- 19 test files under `tests/` match "flag off" or "byte-identical" (case-sensitive grep, 2026-11-30), e.g.
  `test_gap_g1_flag_off.py`. Astra counts 53 more under `src/muse_studio/tests`, case-insensitive (r2-21).

### 4.2 Gaps, proved against `tests/test_provider_boundary_constants.py`

- **GAP-1.** `LIMIT_NAME` (:68-69) misses TRIM, HOLD, WORDS_PER_S, WINDOW, FIT, CAST_MAX and MEMBERS. Unguarded: D2
  (SHORT_SILENT_TRIM_S, LONG_SILENT_TRIM_S, BEAT_TRIM_*), D4, D5 (SPEECH_WORDS_PER_S), C2 (GROUP_CAST_MAX), D7
  (MAX_MEMBERS, SILENT_CHAIN_MAX_S). The file has no TRIM/WORDS_PER/HOLD/SPEECH entry at all.
- **GAP-2.** `NEUTRAL_MODULES` (:28-) omits nine modules: `preprod_director`, `shot_design`, `muse_io_budget`,
  `take_chaining`, `take_review`, `take_verdict`, `scene_row_review`, `master_assembler`, `srt_diarizer`. That leaves
  T5, D8, D9 and D12 (diarizer) unscanned.
- **GAP-3.** String scanning is exact match only. `_provider_str` (:111-112) flags a string equal to "muse", not one
  that contains it. Prose and f-strings are never scanned. That misses "exactly 10 seconds", the `[0.5-{dur-0.5}s]`
  timeline, "image-to-video model with 5-10 s shots", "Muse always returns 10 s" and "fits a 10 s clip": T2, T3, T5,
  D6, D8 and D12.
- **GAP-4.** Parameter defaults are not scanned: `clip_s: float = 10.0` (D3).
- **GAP-5.** `PROVIDERS` (:70) has no "seedance".
- **GAP-6.** Partly guarded already (astra r1-21).
  - Guarded: clip, refs and batch, including the "total images minus first frame" unit change
    (`tests/test_provider_boundary_registry.py:70-83, 125-130`, `_sync.py:67-72`).
  - Open: cast and send caps. Cast values have different meanings (C1/C2), and send caps are per provider (G4).
    The test therefore checks one value per meaning and per provider, not that the values are equal.
- **GAP-7.** No golden exists for the preprod output (beats, rating, trims) per branch. The goldens cover film03
  production and Muse compile only.
- **GAP-8.** No test pins that the Muse subtitle ban (T7) survives a text-capability change.

### 4.3 Concrete test list

1. `test_rule_scope_constants_ext` (astra r1-20):
   - Extend `LIMIT_NAME` with `TRIM|HOLD|WORDS_PER|WINDOW_S|FIT_\w*_S|CAST_MAX|MEMBERS|MAX_ACTIONS|CHAIN_MAX_S|MAX_WORDS`.
   - Also flag numeric literals assigned to `*duration*_s` / `clip_s`, and dict budgets. Examples:
     `shot_duration_s = 10.0`, `SILENT_CHAIN_MAX_S`, `WIDE_DIALOGUE_MAX_WORDS`.
   - Add the nine modules.
   - Replace the closed PROVIDERS list check with "any registered provider id", so adding "seedance" is not a
     one-name patch.
   - Allow-list by (file, name), not by function, so a new phrase in an exempt function is still caught.
2. `test_rule_scope_prose_scan`: AST-walk string literals and f-string parts in the shared modules. Flag
   seconds phrases, `\bMuse\b`, `image-to-video` and `video model`.
   - The regex ships with fixture cases that must match: "shot of exactly 10 seconds", "[0.5-9s]" and
     "fits a 10 s clip". The r0 regex missed the first two (astra r1-20).
   - Allow-list today's hits by (file, literal hash).
3. `test_rule_scope_param_defaults`: flag numeric defaults on parameters named clip_s, duration*, hold*.
4. `test_capability_consistency`: muse.json ↔ code constants (clip, cast, refs, batch) must be equal or appear in a
   named divergence list. Cast is compared per meaning (`non_wide_warn` 3, `wide_fill_cap` 4, compiler cap null), so
   cast is not a divergence (astra r2-17).
5. `test_profile_contract_<stage>` for S2, S4, S5, S7, S8 and S12 (lands in R3; astra r2-16):
   - with a stub profile ("unknown"), the rater returns UNKNOWN for every family;
   - the compiler requests the profile's render length;
   - **planned** trims never exceed `hold_s`;
   - two negative cases through the real resolver: a registered route with no `hold_s` fails loudly, and an
     unregistered route stops at payload build; neither falls back to Muse;
   - over-hold dialogue case (astra r2-09): an MS take whose line ends at 9 s, after a pre-action, keeps the whole
     line (`speech_end + 0.60`, `film_qc_engine.py:2195`) or rejects the take. `hold_s` caps the plan, never a
     shot take's speech span.
6. `test_profile_flag_off_byte_identical`: preprod + compile on a fixture, with the profile flag off and with the Muse
   profile (which reproduces the constants). Byte-identical to today.
7. `test_golden_preprod_<branch>` (astra r1-05, r1-22):
   - Start from the **chunk/lens/director task text**, not from finished beats.
   - Pin today's output as a committed snapshot. Precedent: `test_gap_g2_v1.py:483-505`.
   - Name the pinned artifacts. MF2 is excluded, because it hashes source on purpose
     (`preprod_director.py:1572-1608`).
   - Cases: farmer s3 B001-B004; a legacy project without `muse_request_10s`; a dialogue shot; a hybrid narration
     shot.
8. `test_subtitle_ban_survives` (astra r1-23):
   - Prompt level: every Muse dialogue **and silent** prompt keeps the ban, for any `text.diegetic_text`.
   - Output level: a fixture take with a prop letter passes `DEFECT_BURNED_TEXT`. A take with a burned lower-third
     subtitle is still rejected (`film_qc_engine.py:62-75, 2406-2410`).
9. `test_chain_same_route`: chaining refuses a parent from another video route.
10. `test_shared_no_provider_import`: shared modules do not import `muse_io_budget`, `batch_packager`, `take_chaining`
    or `film_pipeline.providers.*`.
    - **Allow-list today's imports** (astra r1-21): `preprod_review.py:44`, `preprod_director.py:62`,
      `shot_design.py:324-327, 462-467`.
    - Each entry names the WP that removes it.
11. `test_route_reuse_keys`: changing only the route changes `render_fingerprint` and `keyframe_key`, and misses
    the rating cache. Expected-fail at R0; R6 acceptance (astra r2-11, r2-15).
12. `test_preflight_per_renderer`: a stub renderer with a valid prompt, and the aspect in the request, passes
    preflight. Expected-fail at R0; R6 acceptance (astra r2-15).
13. `test_identity_inconclusive_floor` (handed to stage-opt with OE7; listed here because Q1 is a shared gate): a face below the measurable floor (small, moving or occluded) returns
    INCONCLUSIVE and goes to the sheet-based review; a fixture with a large, measurable identity drift still returns
    REJECT (OE7).

## 5. Ordered proposal (≤ 7 WPs; folds §2-§4 and the §6 verdicts; revised after astra r1 and r2)

Ship context:
- The gate is ≤10 wall min per film min.
- Measured on the 2026-11-30 production-only slice (`SLICE_20261130.md`, commit aa0fbbbf; 16 shots, 65 s master,
  2 accounts, preprod reused): 38.4 wall min/film min.
  - The two largest buckets are video wait (11.7) and in-session steps between stages (9.0).
  - Redo 1.94, a lower bound: 4 shots were agent-approved over a QC REJECT.
  - 28.6 actual gens per film min against 14.8 planned.
- s3 B001-B004 spent 4 × 10 s of render for 14 s of film.
- Silent shots keep 3.5 s per gen, against a measured usable window of 4.0-8.0 s.

WPs are ordered smallest first, except where a dependency or a measured lever forces a different order. The last
column names the reason.

WP ids changed in r2:
- R2 is new: the S053 expected-text contract. The stage hand-off and identity-verdict work found in r2 (GP7, OE7)
  is handed to `STAGE_OPTIMIZATION_20261130.md` (stage-opt session) by coordinator decision, so this audit does not schedule it.
- The profile moved from R2 to R3.
- The old R3 (shot plan) and R4 (two actions) are now one WP, R4, because the merge in R4 already creates two-action
  shots (astra r2-08).

| WP | scope | from | risk | probe first | order note |
|---|---|---|---|---|---|
| R0 Guards | Tests 1-4, 8 and 10 green, with today's hits allow-listed. Tests 11-12 are committed as expected-fail; they are R6's acceptance (astra r2-15). No behaviour change. | §4 | low | none | First: every later change then shows up as a visible diff. |
| R1 Readable insert route | A readable letter or sign is drawn as an insert still (Codex image_gen) and cut in as a post asset. **No** RED→AMBER change and no prompt change: T1-T5, T7, T8 and T10 stay as they are. Carrier contract (§3.4, astra r2-06): a planned-insert carrier kind that the preprod `plan_only` review accepts; a kept-master carrier entry that `story_fact_audit` reads besides `kind=card`; an insert path that does not pass the KF builder's T8 "no text" suffix. The insert counts only when it is visible in the kept master. | GP3 | low | none | Smallest product win. The insert asset is provider-neutral, so it needs no profile. |
| R2 Dialogue expected-text contract | Preprod writes the clean spoken line; QC's WER reads only that line (see below). | slice S053 | low (shared preprod → QC contract) | none | Small, shared, no profile needed. |
| R3 Profile as data | One schema built from muse.json + BUDGETS + the AFP registry. The Muse profile reproduces today's behaviour. Covers the three absent-profile states (§3.2, test 5), cast as two values, and sends and the RED exception per provider. The existing registry tests are updated in the same WP (`test_provider_boundary_registry.py:139-146`, `test_provider_routing.py:32`, astra r1-19). Flag `capability_profile_v1`, default OFF. | §3, OE6 | medium; flag-off output must be byte-identical | none | Before R4-R6, because they all read it. |
| R4 Shot-level plan | `hold_s` by (type × audio) and `max_actions` by type, applied in every trim writer and consumer, and read in A1/A3, `preprod_director.py:1230` and `shot_design.py:486-490, 575-608`. `beat_merge` is ON only with the three guards listed below this table. Two actions stay off for a type until P2 passes for that type. Goldens cover the legacy, dialogue and hybrid paths. | GP1, GP2, OE3, D-rows | medium-high (cut length) | P3 (12 sends), P2 (36 sends) | After R3, which defines the fields. |
| R5 Preprod simplification + keyed rater | See the list below this table. | OE1, OE2, OE5, G-rows, T-rows | medium-high (main gate) | P1 (~6-12), P4 (~38), P5 (9) | Needs R3. |
| R6 Renderer + mixed route | See the list below this table. | GP4, OE4, SF1 | high | SP probe; R3-R5 green; tests 9, 11, 12 | Last, because it has the largest blast radius. |

R2 contents:
- Expected-text normalisation: a stage direction in the `dialogue` field is not scored by WER (S053, WER 57 % on a
  correct line). Preprod writes the clean line; QC reads it.
- Not in R2: GP7 (stage hand-offs, stills streamed into video) and OE7 (identity INCONCLUSIVE below the measurable
  floor). They are owned by `STAGE_OPTIMIZATION_20261130.md` (stage-opt session). The rule-scope constraint for that work: Q1 is a
  shared gate, so the change applies to Muse first and AFP keeps REJECT (Q1 row, test 13).

R4 merge guards:
1. The merged shot's action count and hold are checked against the type's budget, not against 9.5 s
   (`beat_merge.py:179`; MS budget = 4 s and 1 action, `muse_io_budget.py:36`; astra r2-08).
2. Carriers are unioned, not dropped (`_union_fields` skips cards today, `beat_merge.py:225, 258`; astra r2-07).
3. Members on different routes are refused on both merge paths: `beat_merge` and the director's `_op_merge`
   (`preprod_director.py:708`; astra r2-10).

R5 contents:
- `rate_shot(shot, bible, profile)`.
- With the flag ON, a PORTED RED family becomes UNKNOWN on that route unless a probe confirms it. UNKNOWN uses that
  provider's own cap (astra r2-13):
  - Muse: 3 takes, dialogue ≥ 2 (OWNER_POLICY:89-91).
  - AFP: 1.
- L18 and L27 are Muse evidence, so they enter the Muse profile as VERIFIED RED, not PORTED (astra r2-04):
  - L18: hand on a small prop; the key tilted and lifted, and QC still passed.
  - L27: held object released to fall; release-only takes failed.
- The text split (T1-T5, T10, T8 `blank_sign_v1`) moves behind `text.diegetic_text`. `hands_on_small_prop` stays a
  separate field.
- Director patch (OE2, astra r2-05):
  - reject per failing beat, not the whole patch;
  - keep `must_show` across retries;
  - the rater resolves pronouns ("on it") before rating.
- The three lenses fold into one model review. Before that, each lesson they encode is mapped to a deterministic code
  or a profile field (OE2). This is lower priority: lens waves measured 126 s, against 831 s for the director.
- AFP Gate 3 **and** the CLI `generability` command pass the route (G10; `plan.py:589-592`, `cli.py:1321`, astra
  r2-19).
- The sparkle exception is keyed to Flow (B6).
- Proven flags are promoted and the old paths deleted.

R6 contents:
- `render_video_prompt` and `render_still_prompt`, each with its own per-renderer preflight.
- A short prompt only if the SP probe passes and the lesson behind each removed line is covered elsewhere (OE4).
- The route is fixed on the source segment before ingest split, then carried through chunk and merge (§3.3).
- Selection rules and re-use keys as in §3.3, including `keyframe_key` (astra r2-11).
- Post-dub routes move lip QC and WER to the dubbed cut (astra r2-12).
- Chaining only within the same route.
- A cross-route identity check.
- The stub second branch exists as a golden only.

The Owner's letter case is covered in two steps:
- R1 ships the letter as an insert now.
- R5 allows a letter rendered in the video only on a route whose `diegetic_text` has been probed as readable (P1).
- Test 8 keeps the subtitle ban in both cases.

## 6. Are we on the professional track? (scope addendum, Owner 2026-11-30)

Owner: "Không chỉ review trên cái đã xây, hãy đánh giá xem pipeline sản xuất hiện tại đã tối ưu, và đi đúng hướng của
các nhà sản xuất phim AI chuyên nghiệp hay chưa. Tránh thiếu, tránh over engineer."

### 6a. How professional AI film producers work (public record, read 2026-11-30)

Source quality varies. **[V]** = vendor claim (the source sells the tool). **[P]** = paper. **[J]** = journalism.
**[S]** = studio's own production write-up.

| # | Source | Date | What it shows |
|---|---|---|---|
| W1 | Google DeepMind, [Dear Upstairs Neighbors](https://blog.google/innovation-and-ai/models-and-research/google-deepmind/dear-upstairs-neighbors/) [S] | 2026-01-26 | Storyboard → concept/character design → rough 3D/2D animation as motion control → video-to-video with Veo/Imagen **fine-tuned on the artists' work** → upscale. Artists judge every shot in **dailies**, with several feedback rounds. No automated gates are described. Fixes are local: region refinement and masks. |
| W2 | Google DeepMind, [Behind ANCESTRA](https://blog.google/technology/google-deepmind/ancestra-behind-the-scenes/) [S] | 2025-06-13 | Script → storyboard → Imagen stills → Veo, with motion matched from a 3D camera draft → composited in a traditional VFX pipeline. Human-led, 200+ people. |
| W3 | Adobe, [Generative AI Film Festival at MAX 2025](https://blog.adobe.com/en/publish/2025/10/29/how-shorts-for-generative-ai-film-festival-max-2025-were-made) [S] | 2025-10-29 | Hand designs → generated stills → **animatic in an NLE** → video → music/finish. Human judgment throughout. |
| W4 | invideo, [How long does it take to make an AI short film](https://invideo.io/faq/how-long-does-it-take-to-make-an-ai-short-film/) [V] | updated 2026-11-13 | **~3 generations per usable shot.** One 3-min episode kept 41 of 164 clips (~25 %) and used ~5 s of each 15 s clip. 2-5 days and $315-750 per finished minute, with 1-4 people. |
| W5 | invideo, [Frames-first pipeline](https://invideo.io/faq/what-is-the-frames-first-pipeline-for-ai-video/) [V] | updated 2026-11-13 | Lock the cast, locations and props as stills (sheets, 4 variations) → **one human approval gate before any video credit** → video. Fixes go into the sheet and propagate; video is not re-rolled. Two characters were held without a LoRA. |
| W6 | invideo, [Best AI short-film workflow](https://invideo.io/faq/what-is-the-best-ai-workflow-for-producing-a-short-film/) [V] | 2026 | **Pick the model per shot.** Runway references for identity-critical coverage, Kling for motion-heavy multi-shot, Veo for adherence and audio, Seedance for chained takes. That is mixed routing as normal practice. |
| W7 | Kling, [3.0 user guide](https://kling.ai/quickstart/klingai-video-3-model-user-guide) and [15 s narrative control](https://kling.ai/blog/kling-3-15s-video-narrative-control-duration) [V] | 2026 | Up to 15 s, a custom duration, **up to 6 shots in one generation**, "Elements" (subject binding from 2-4 images or a video), native audio with speaker targeting. |
| W8 | Seedance 2.0 guides: [Luma](https://lumalabs.ai/learning-center/articles/seedance-2.0-complete-guide), [Kapwing](https://www.kapwing.com/resources/how-to-use-seedance-2-0-a-guide-for-ai-video-creators/), [Scenario](https://help.scenario.com/articles/7140699840-seedance-2-0-the-complete-guide); paper [arXiv 2604.14148](https://arxiv.org/pdf/2604.14148) [V/P] | 2026 | 4-15 s. **Multi-shot in one generation.** References with assigned roles: image = appearance, video = motion/camera, audio = voice/lip-sync. Up to 9 images, 3 videos and 3 audio clips (paper). Dialogue in quotes is lip-synced in the same pass. |
| W9 | ViMax, [arXiv 2606.07649](https://arxiv.org/abs/2606.07649) [P] | 2026-06 (v2 07) | Agents for script, shot plan, character styling, video and **VLM QC**. Shot-dependency graph. **Best-of-2 keyframes chosen by a VLM**; k=3/4 scored lower ("selection noise"). |
| W10 | VTR-Bench, [arXiv 2610.01499](https://arxiv.org/pdf/2610.01499) [P] | 2026-10 | On-screen text is hard for all 11 video models tested. The **best model has a word error rate of 0.25.** |
| W11 | [arXiv 2611.00079](https://arxiv.org/pdf/2611.00079) "Anchor-based evaluation hides text fabrication in image-conditioned video generation" [P]; [TextVBench arXiv 2610.13412](https://arxiv.org/pdf/2610.13412) [P] | 2026-10/11 | Title-level evidence only (not read in full): **image-conditioned** video fabricates or loses text that was in the first frame. Text "preservation" is a separate problem from rendering. |
| W12 | Veo 3.1 text: [review](https://blog.picassoia.com/what-veo-3-1-can-and-cant-do), [Adobe community report](https://community.adobe.com/bug-reports-403/wrong-spelling-output-jumbled-letters-generation-was-perfect-except-the-spelling-was-wrong-veo-3-1-16-9-it-used-400-credits-not-usable-video-1641585) | 2026 | Practitioners **add text in post**. They report garbled spelling in otherwise good takes. |
| W13 | Chinese AI micro-drama: [Caixin](https://www.caixinglobal.com/2026-06-01/cover-story-how-ai-took-over-chinas-micro-drama-industry-in-90-days-102449814.html), [Caixin 03-17](https://www.caixinglobal.com/2026-03-17/chinas-short-drama-makers-rush-to-ride-ai-boom-as-production-costs-plunge-102423944.html), [SCMP](https://www.scmp.com/tech/tech-trends/article/3362333/how-bytedances-seedance-model-empowers-chinas-nascent-ai-comic-drama-industry), [yage.ai](https://yage.ai/share/ai-micro-drama-cost-revisited-en-20261013.html) [J] | 2026-03 → 10 | Over 95 % of 128k new micro-dramas in Q1 2026 were AI-made. A 100-min drama takes 3-7 days for under ¥20k. Contract prices are ~¥200-300 per finished minute. **Video generation is >95 % of cost.** Studios mix Nano Banana (stills) + Seedance + Kling. |
| W14 | Our 2026-11-07 comparables (memory `reference-external-ai-film-landscape`): manju-laoli, Dramake (4 gates), OpenMontage, Story Claw (VLM first/last-frame gate), DramaChain Bench (AV sync weakest) | 2026-11-07 | Our grammar/gates were deeper than all of them. Gaps then: VLM judge + best-of-N stills, voice bible/lip-sync, API fallback. |

**Typical professional sequence.**
- Steps 1, 2, 6 and 7 appear in W1-W3, W5 and W13.
- Steps 3-5 rest mostly on vendor pages (W4-W6 [V]). The studio write-ups describe them more loosely (astra r2-22).

1. Script.
2. Storyboard / animatic.
3. **Lock look, cast and props as stills**, with human approval before video spend.
   - W5 [V] calls this the one hard gate.
   - W1 [S] also runs several dailies rounds after video.
4. Video per shot.
   - The model is chosen per shot (W6 [V], W13 [J]).
   - Some models make multi-shot clips (W7/W8 [V]).
5. **Overgenerate and pick in the edit.** About 3 gens per usable shot; keep ~25 % of clips and ~5 s of each (W4 [V],
   one episode).
6. Edit, with text added in post (W10-W12).
7. Sound/music, grade, deliver.

**Judging.**
- Humans judge at the frames gate and in dailies/edit, in several rounds where a studio describes it (W1).
- Papers add one VLM pick (best-of-2, W9).
- No source describes more than a handful of automated gates.
- Continuity is carried by references: sheets, elements/subject binding, fine-tunes, and image/video/audio refs with
  roles. Start/end frames are used for controlled moves.

### 6b. Side by side

Ours, measured on the 2026-11-30 production-only slice (`SLICE_20261130.md`). Units are wall min per film min, on
2 accounts, with preprod reused:

| bucket | wall min/film min |
|---|---|
| video wait | 11.7 |
| in-session steps between stages | 9.0 |
| stills | 6.2 |
| lane overhead | 4.0 |
| QC | 2.2 |
| assemble | 1.7 |
| scene-row review | 1.6 |
| harness-only | 1.9 |
| **total** | **38.4** |

- Redo was 1.94, and that is a lower bound.
- Actual gens were 28.6 per film min, against 14.8 planned.
- Preprod is not in the slice. The last estimate is ~4.1.
- s3 B001-B004 used 4 renders × 10 s for 14 s of film.

| stage | professionals | ours | note |
|---|---|---|---|
| Script → beats | a writer/director breaks into shots; shot = unit | **one principal action per beat** (chunk rule 5, `preprod.py:613`; rule 1 lets a beat hold several segment ids, `:603`) → one 10 s render per beat. `beat_merge` is OFF unless `world_rules.beat_merge_v2` is set, and it also needs `muse_request_10s` (`beat_merge.py:6, 36, 48`). On the s3 D1 recompile no pair merged, because every candidate pair crossed a prop-state change. | we render per action; this is the root of the 14 s / 40 s waste |
| Pre-production review | a human reads the board/animatic; papers: none | 3 model lenses (story/continuity/generability) + whole-film director patch (`MAX_ROUNDS` 1, `MAX_REJECTS` 3) + HARD/WARN gates (≤48 upper-case code strings in preprod.py + preprod_review.py; a loose grep, so an upper bound). The verify pass is behind `preprod_verify_v1`, default OFF (7b18b2ba). ~4.1 wall min/film min (estimate). | WP P b5 had three independent errors in one attempt: the rater missed "on it" (AMBER), the retry lost `must_show`, and the whole 102-op patch was rejected. Measured: lens waves 126 s, director 831 s. |
| Look/cast lock | sheets + references, human approval (W5 [V], W1 [S]) | anchors/plates/KF + agent self-approval (delegated) | equivalent |
| Stills per shot | best-of-2 + VLM pick (W9); vendor: ~5 gens per identity (W5 [V]) | one KF per render + code gates (kf_staging, kf_face_check, framing, plate, presence) + agent still review; **6.2** (slice) | scales with renders, so over-splitting inflates it too |
| Stage hand-offs | one person chains the tools in one session/NLE (W3) | `describe_openings`, recompile/bind and approvals are manual steps between stages; **9.0** (slice). The openings step makes video wait for every still. | GP7 (stage-opt) |
| Video | per-shot model choice; 5-15 s; multi-shot per gen (W7/W8 [V]); ~3 gens per usable shot (W4 [V]) | Muse only, fixed 10 s, one action per beat, takes by level (1/2/3); **video wait 11.7**, the largest bucket | we keep 3.5 s of a 4-8 s usable window (MUSE_IO_STUDY) |
| Usable ratio | ~25 % of clips, ~5 of 15 s (W4 [V], one episode) | 3.5 of 10 s = 35 % per take; redo 1.94 (lower bound) | the waste is the render count **and** identity false rejects: 9 of 31 slice renders went to 3 shots that never passed (OE7) |
| Continuity | refs with roles, elements, fine-tunes, start/end frames | KF first frame + chain own take (`take_chaining`) + face gate | branch facts; fine as is |
| Text/props | **text added in post** (W10-W12) | `scene_card_overlay` post card; readable-text RED | we match pros on the card. Missing: a readable insert still, cut in as an insert (GP3). |
| Dialogue | native audio with speaker targeting (W7/W8 [V]), audio refs for voice | Muse native audio; speaker_lip/WER QC | fine, except expected text: S053's `dialogue` field carried a stage direction, so WER scored 57 % on a correct line |
| QC | humans in dailies; papers: VLM check | ~10 code detectors (face, lip, WER, cut, drift, aspect, loudness) + take_judge; **2.2** (slice) | defensible for an unattended pipeline, except identity on small, moving or occluded faces (OE7) |
| Edit | pick the best windows (W4 [V]: 41 of 164 clips kept); cutaways | kept span per take, gap-fill shots, master assembler; scene-row review 1.6 (slice) | ours: one take per shot |

### 6c. Verdicts

**GAPS: things pros do that we lack and that would move quality or speed.**
- Ranked by expected effect on the ≤10 target: GP7 > GP1 > GP2 > GP3 > GP4.
- GP7 is owned by `STAGE_OPTIMIZATION_20261130.md` (stage-opt session); it is kept here as a finding because the comparison found it.
- GP2 sits inside GP1's ceiling, not on top of it (astra r2-08).
- GP5 is deferred. GP6 is a measurement, not a ranked gap.

| # | gap | evidence | expected effect on ≤10 wall min/film min | rec |
|---|---|---|---|---|
| GP7 | **Stage hand-offs inside the autopilot, with stills streamed into video** | Slice: in-session steps take 9.0. Of that, `describe_openings` (65 s), compile/bind/recompile (41 s) and approvals (100 s) ≈ 3.2 are mechanical. The manual openings step is a hard barrier, so video waits for every still (SLICE §5 #2). Pros chain the tools in one session/NLE (W3). | Measured, not estimated: ~3.2 of mechanical steps, plus the stills (~3.5-4.1 after GP1) hidden under video wait. No quality risk. | **add** (stage-opt, not a WP here) |
| GP1 | **Shot-level planning: hold the measured usable window instead of one render per action.** Pros plan shots. | W4/W7/W8 [V]; MUSE_IO_STUDY hold 4.0-8.0 s vs kept 3.5 s; s3 4 × 10 s for 14 s. If every s3 shot is planned to its full `BUDGETS` hold, the mean is 6.49 s against 3.67 s of master per shot, so **1.77× is the ceiling** (astra r2-02). The probe had only 16 of 30 first takes usable, at 3.95 s per gen. | Video 11.7 → 6.6-7.8 and stills 6.2 → 3.5-4.1, at 1.5-1.77× fewer renders. The realised factor depends on merges, and on s3 those were blocked by prop state (OE3). | **add** (R4, after P3) |
| GP2 | **2 ordered actions per take** where the shot type allows | MULTIACTION: 8/12 in order, but only 6/12 in the kept window, and only take 2_B held both actions (astra r2-20). Multi-shot per generation in W7/W8 [V]. | Inside GP1's 1.77× ceiling. It is how GP1 is reached on MS/MCU, not an extra saving. Needs P2, including the two-shot cell. | **add** (R4, per type after P2) |
| GP3 | **Readable text as a post or insert asset** (a card, or a readable still cut in as an insert with a slow push) instead of RED-restaging the beat | W10 best WER 0.25; W11 I2V text fabrication; W12 pros add text in post | Removes restage loops on letter/sign beats. A small preprod saving, and the Owner gets the letter. | **add** (R1; video-native text stays a P1 probe) |
| GP4 | **Per-shot model routing** (mixed) | W6 [V], W13 [J] | None today (Muse only). It is a quality lever later. The profile and route-before-rate design (§3.3) make it a data change. | **add later** (R6) |
| GP5 | **Stitch one final shot from 2 takes' windows** | No 6a source shows two takes stitched into one final shot. W4 only counts kept clips, 41 of 164 (astra r2-22). The motivation is our own: one dialogue take rarely holds the whole line. | Modest and unproven. | **defer** (post-ship) |
| GP6 | **VLM best-of-2 still pick** instead of check-and-retry | W9 (k=2 best; more is worse) | Slice stills take 6.2, of which agent still review is 190 s. Measure the split first. | **measure** (not a WP) |

**Shared defect found on the slice (not a gap).** S053's `dialogue` field carried a stage direction, so WER scored
57 % on a correct line.
- This is a shared preprod → QC contract.
- Preprod must write the clean spoken line; QC scores only that.
- Fixed in R2 (this audit).

**OVER-ENGINEERING: what we run that pros don't, or whose cost exceeds the defects it catches.**
- Ranked: OE7 > OE2 > OE3 > OE1 > OE4 > OE5.
- OE7 is owned by `STAGE_OPTIMIZATION_20261130.md` (stage-opt session); kept here as a finding, with the shared-gate constraint in the Q1 row.
- OE6 is correctness only.

| # | item | evidence | expected effect | rec |
|---|---|---|---|---|
| OE7 | **IDENTITY_DRIFT as a hard REJECT on faces it cannot measure** (small, moving, occluded) | Slice: identity false rejects were the main reject class. 9 of 31 renders went to 3 shots that never passed QC, and 4 shots were agent-approved over a REJECT (SLICE §4). MULTIACTION: small-face median 0.17-0.30 (Q1). | Video wait: redo 1.94 → ~1.5, i.e. 6.6-7.8 → 5.1-6.0 after GP1. Also fewer flagged-take reviews. The redo is a lower bound, so this is optimistic. | **simplify** (stage-opt, not a WP here). Measurable faces keep REJECT (cf766f4b, L67). Below the floor the verdict is INCONCLUSIVE, and the check moves to the agent's sheet-based review of the kept window plus the cross-route identity check (§3.3). Test 13 pins both cases. |
| OE2 | **Whole-film director patch, rejected as a whole** | WP P b5 had three independent errors in one attempt (WP_P_PREPROD_CONVERGE:26, :343): the rater missed "on it" and left B002 AMBER; the retry lost `must_show`; the whole 102-op patch was rejected. Measured: lens waves 126 s, director 831 s. | In preprod the director is the cost, not the lenses. Per-beat rejection keeps the good ops. Folding the lenses saves at most ~2 min per run. | **simplify** (R5): reject per failing beat; keep `must_show` across retries; resolve pronouns before rating. Fold the lenses only after each lens lesson is mapped to a code or a profile field. Premise corrected: W1 runs several dailies rounds, so "pros run one review pass" is not the argument; cost is (astra r2-22). |
| OE3 | **One principal action per beat, one 10 s render per beat** (chunk rule 5, `preprod.py:613`; rule 1 lets one beat hold several segments, `:603`) | `beat_merge_v2` is default OFF and needs `muse_request_10s` (`beat_merge.py:48`). On the s3 D1 recompile all 69 shots stayed, because every candidate pair crossed a prop-state change (WP_D_SHOT_DESIGN:130). The r1 claim "one beat per SRT segment" was wrong (astra r2-03). | The same lever as GP1, seen from the cost side, and bounded by prop state. | **simplify, measure first** (R4): count the mergeable pairs with prop-state boundaries kept hard. If there are few, GP1 shrinks to longer holds on dialogue and wide shots. |
| OE1 | **Flow-ported RED/AMBER enforced as HARD on Muse with no Muse evidence** (T1, G1, G2, G7, and the parts of T10/G5 that have no Muse takes) | §2 origins (d9f453ad film04 → b03ae765); generability.md "Ported from AFP-stable". **Not** L18 (hand on a key, prop jumped, QC PASS) or L27 (release-to-fall failed twice): those are Muse evidence and stay VERIFIED RED (astra r2-04). | Restage loops on letter/prop beats. Smaller than r1 claimed, because b5 had three causes (OE2). | **simplify** (R5): PORTED → UNKNOWN until P4 verifies it, with the provider's own UNKNOWN cap (Muse 3, dialogue ≥ 2; astra r2-13) |
| OE4 | **Six-part prompt increment.** `SIXPART_MAX_CHARS` 2800 is the whole-prompt cap on a golden fixture. The six-part increment is tested at 700 chars, and six-part is opt-in (`test_sixpart_prompt_style.py:91`, astra r2-21). | W7/W8 [V] favour short structured prompts with role-tagged refs. MUSE_STAGING_PROMPT_PROBE compares ≤300 chars against long prompts. | Small: ≤700 chars on an opt-in path. | **simplify after probe** (R6), same condition as OE2: each removed line names the lesson it encodes and where that check moves. Branch-correct guards stay: T7 subtitle ban, B5 lips closed, preflight keywords (r1-09). |
| OE5 | **~35 versioned `*_vN` flags read via `.get()` in `src/muse_studio`** (grep, 2026-11-30); most default OFF, many with byte-identical flag-off tests | `craft_s2_v1`: 50 lines in 15 files in `src/muse_studio` (astra recount). Test files matching "flag off / byte-identical": 19 under `tests/`, plus 53 under `src/muse_studio/tests` (case-insensitive). | No wall-time effect. It is a development cost, and the flag interactions hide which combination ships. After each probe, promote the proven flags to default and delete the old path. | **simplify** (rolling, inside R3-R5) |
| OE6 | **Duplicated facts**: `KEPT_*` defined twice (D13: `film_qc_engine.py:2664-2671` and `preprod.py:986-989`), plus the trim fallbacks re-derived in D10 and in the trim writers listed in §3.1 | SF4, D13, astra r1-16 | Correctness, not speed | **cut** the duplicates (R3). Cast 3/4/null and UNKNOWN 1 vs 3 are **not** duplicates: they are different meanings (r1-01) and per-provider policy (r1-14), and both stay as separate profile values. |

**Kept as is** (not over-engineered, given no human dailies):
- the deterministic story/continuity gates (Q8);
- face identity on **measurable** faces (Q1). Small, moving and occluded faces move to OE7.
- lip/WER QC (Q3-Q4), with the S053 expected-text fix;
- take_verdict and scene_card_overlay;
- the frames-first approval (agent-delegated, per shot).

Pros run these checks as people. We run them as code because nobody watches dailies.

**Projection.** This is rebased on the measured slice. It replaces the r1 projection, which was preprod 4.1, stills
5.0, video 3.3 × 4/N, QC 2.4 and assemble 1.45, for ≈ 9.95. That projection was wrong on its own terms (astra r2-01,
r2-02):
- It left out ~1.0 of idle/lane time, so its real total was ≈ 10.95.
- It assumed redo 1.0 for video.
- It assumed 1.85× fewer renders, but the s3 shots give at most 1.77×.

All "after" numbers below are planning estimates. The GP7 and OE7 lines depend on `STAGE_OPTIMIZATION_20261130.md` (stage-opt session); that doc supersedes them where they differ. Each line applies the named lever to one measured bucket.

| bucket (wall min/film min) | slice | after | lever and assumption |
|---|---|---|---|
| in-session steps | 9.0 | 3.0-4.0 | GP7 (stage-opt) removes the mechanical steps (≈ 3.2). The agent still review (190 s) and flagged-take review (191 s) stay, scaled down by fewer renders and fewer false rejects. |
| video wait | 11.7 | 6.6-7.8 | GP1: 1.5-1.77× fewer renders. GP2 is inside this, not on top. |
| video wait (cont.) | 6.6-7.8 | 5.1-6.0 | OE7 (stage-opt): redo 1.94 → ~1.5 |
| stills | 6.2 | 3.5-4.1 | GP1: fewer renders |
| lane overhead | 4.0 | ~2.1 | the one-time 121 s account reprobe drops out |
| QC | 2.2 | 1.0-1.3 | fewer takes |
| assemble | 1.7 | 1.7 | none |
| scene-row review | 1.6 | 0.9-1.1 | fewer rows |
| harness-only | 1.9 | 0 | not ship cost (SLICE §4) |
| preprod (not in the slice) | ~4.1 | 2.5-4.1 | OE2 (per-beat director rejection), OE1; unmeasured |

**Totals**, in wall min/film min:

| setup | summed | with stills streamed under video (GP7, stage-opt) |
|---|---|---|
| 2 accounts | 19.8-24.4 | 16.3-20.3 |
| 4 accounts (video wait halves to 2.6-3.0) | 17.3-21.4 | 14.7-18.4 (overlap hides only the shorter bucket: video 2.6-3.0, not stills 3.5-4.1) |

Going to 4 accounts is an account decision, not a WP.

**Verdict.** These levers take 38.4 (≈ 42.5 with preprod) down to about 15-20. They do not reach ≤10. Even the r1
projection did not, once idle was counted.

Reaching 10 needs a decision outside this audit:
- the Owner scope decision that has been open since ef1a868a ("floor > 10 at redo 1.0");
- more accounts, with measured overlap;
- or a cheaper review path.

### 6d. WP order

The §6c verdicts are folded into the single WP table in §5. There is no second order.

| WP | §6c items |
|---|---|
| R1 | GP3 |
| R2 | S053 (GP7 and OE7 → stage-opt) |
| R3 | OE6 |
| R4 | GP1, GP2, OE3 |
| R5 | OE1, OE2, OE5 |
| R6 | GP4, OE4 |

GP5 is deferred post-ship. GP6 is a measurement.

## 7. Codex review findings (gpt-6.2-astra high)

Run by `bash ~/.claude/bin/codex-review.sh D:/FilmStudio <prompt> <out>`. Output files are in `D:/film-work/_codex/rule_scope/`.

### 7.1 Round 1 (r0 draft, §1-§5)

- Result: exit 0, 23 findings (13 High, 10 Medium).
- All 23 were accepted.
- I re-read the code for four of them (01, 05, 08, 12) before accepting: `director_pass.py:2209-2227`,
  `screenplay_compiler.py:1477-1489`, `plan.py:589-592` and `design_check.py:44-57`. For the rest I relied on the
  file:line evidence astra gave; I did not re-read that code. Each of those changes is scoped to one row, section or
  test.

| r1 | sev | finding (short) | resolution in this doc |
|---|---|---|---|
| 01 | High | Cast 3/4/null measure different things | Top-5 #5 rewritten, `cast_in_frame` split into two values, SF4 corrected, P5 adds a medium cell |
| 02 | High | `blank_sign_v1` is a second still-side text ban | Added to T8; reads the still route's `diegetic_text` (§3.1); in R5 |
| 03 | High | Relaxing text would relax hands-on-small-prop | Separate `hands_on_small_prop` field (§3.1) |
| 04 | High | T6 "only" must stay: a carrier must be visible in the master | §3.4 carrier rule; R1 insert counts only when assembled and audited |
| 05 | High | Legacy 5 s path and dialogue/hybrid 10.0/7.5 literals | §3.1 `hold_s` replaces them; test 7 adds legacy, dialogue and hybrid cases |
| 06 | High | `hold_s` needs a silent/dialogue key; D10 cite was wrong | Key is (type × audio); P3 adds MS dialogue; D10 cite fixed |
| 07 | High | P2 does not decide beat granularity; more two-action blockers | P2 adds arm C' (merge path); R4 covers `preprod_director.py:1230` and `shot_design.py` |
| 08 | High | AFP Gate 3 calls the rater without the route | New row G10 (LEAK); fixed in R5 |
| 09 | High | Renderer wording decides preflight | `preflight` profile field; test 12; in R6 |
| 10 | High | §3.2 contradicted itself on an absent profile | Three explicit states (§3.2) |
| 11 | High | Route must be set before split/merge | §3.3 "route before split"; merge refuses mixed routes |
| 12 | High | Fingerprint and rating cache ignore the route | §3.3 re-use keys; test 11 |
| 13 | High | "Best level then lowest cost" is unworkable | Override → capability filter → rate → fixed preference; no cross-unit cost |
| 14 | Med | Send caps are per-provider policy | `sends` stay per provider; OE6 corrected |
| 15 | Med | P4 family count; G5 mixes two decisions; C4 | P4 = 15 families, ~30 sends; G5 split |
| 16 | Med | Trim writers missed | Listed in §3.1 `hold_s` |
| 17 | Med | Q1/Q3 depend on the audio route | §3.3: native vs post-dub; INCONCLUSIVE never gates |
| 18 | Med | Sparkle exception in shared review | B6 moved c → b; in R5 |
| 19 | Med | Registry merge hits pinned tests; chain mode | R3 (R2 before the r2 renumber) updates the tests; `chain_mode` and `frame_and_refs_combinable` fields |
| 20 | Med | Guard regex misses real cases | Test 1 widened; test 2 ships fixture strings; allow-list by (file, name) |
| 21 | Med | Test 10 cannot be on as-is; GAP-6 partly guarded | Test 10 allow-lists today's imports; GAP-6 rewritten |
| 22 | Med | Golden must start from task text and pin a snapshot | Test 7 rewritten |
| 23 | Med | Subtitle test must be output-level, silent too | Test 8 rewritten (prompt + QC cases) |

Verdict changes from r1:
- G10 added as a new row (b).
- B6 moved from c to b.
- New totals: a 15, b 31, c 11 (57 rows).

### 7.2 Round 2 (r1 revision + §6)

- Result: exit 0, 22 findings (14 High, 8 Medium).
- All 22 were accepted.
- Round 2 is the last round (stop rule: 2 rounds max), so astra did **not re-review** the resolutions below.
- They were applied together with the coordinator's measured slice (`SLICE_20261130.md`, commit aa0fbbbf). Where the
  slice and the older stage estimates disagree, the slice wins.

| r2 | sev | finding (short) | resolution in this doc |
|---|---|---|---|
| 01 | High | The projection left out ~1.0 idle/lane (10.95, not 9.95); video assumed redo 1.0 | Projection rebuilt on the slice (§6c). Verdict: ≤10 is not reachable from these levers. |
| 02 | High | The s3 shots give ≤1.77×, not 1.85×; the probe had 16/30 first takes usable | GP1 uses 1.5-1.77× as a ceiling range |
| 03 | High | "One beat per SRT segment" is not the rule; merges are blocked by prop state | 6b row 1 and OE3 rewritten: one action per beat; measure mergeable pairs first |
| 04 | High | L18 and L27 are Muse evidence, not PORTED | §3.2 PORTED wording; R5 and OE1 keep them VERIFIED RED |
| 05 | High | b5 had three independent errors; director 831 s vs lenses 126 s | OE2 rewritten around per-beat director rejection; R5 list |
| 06 | High | R1 carrier contract missing (plan_only HARD, audit reads only cards, KF suffix) | R1 scope; §3.4 planned vs kept carriers |
| 07 | High | `beat_merge` drops the second beat's card | §3.4; R4 merge guard 2 |
| 08 | High | Merge makes two-action shots before P2; the guard checks 9.5 s, not the budget; GP1 and GP2 double-count | Old R3 and R4 merged into R4, with merge guard 1; GP2 sits inside GP1's ceiling |
| 09 | High | `trim ≤ hold_s` would cut a late line | Test 5 gains an over-hold dialogue case; `hold_s` caps the plan only |
| 10 | High | The route must be keyed on the source segment; the director's `_op_merge` is a second merge path | §3.3; R4 merge guard 3; R6 |
| 11 | High | `keyframe_key` has no still route, so the composer re-uses the old PNG | §3.3 re-use keys; test 11 |
| 12 | High | Post-dub: WER still runs on the raw take | §3.3 post-dub line; R6 |
| 13 | High | The UNKNOWN cap and the RED exception are per provider | G9 row, §3.4, R5, OE1 |
| 14 | High | Slice gaps missing: the manual openings barrier and identity false rejects (9/31) | GP7 and OE7 added as findings, owned by stage-opt; R2 = S053; "Kept as is" list changed |
| 15 | Med | Tests 11 and 12 cannot pass at R0 | Expected-fail at R0; R6 acceptance |
| 16 | Med | Test 5 needs negative resolver cases and an owning WP | Test 5 rewritten; lands in R3 |
| 17 | Med | Cast is still treated as one number; the d count is 16; C4 also caps duration | C1, test 4, §2.8 (d = 16), C4 note |
| 18 | Med | P4 has no cells for hands-only, lower-limb, `source_action` and pinned prop | P4 = 19 families, ~38 sends |
| 19 | Med | The CLI `generability` command also calls the rater without the route | R5 list |
| 20 | Med | The P2 metric should be "both actions in the window"; the two-shot cell is missing | P2 row; 36 sends |
| 21 | Med | 2800 is the whole-prompt cap; the increment is 700 chars and opt-in; flag/test counts | OE4, OE5, §4.1 |
| 22 | Med | [V] lost in the 6a synthesis; W1 has several dailies rounds; W4 does not show stitching | 6a synthesis re-marked; OE2 premise and GP5 evidence fixed |

Verdict changes from r2:
- Primary verdicts are unchanged: a 15, b 31, c 11 (57 rows).
- The overlay (d) is corrected from 14 to 16, adding C1 and C2.
- WP ids changed:
  - R2 is new (S053). GP7 and OE7 went to stage-opt (coordinator, 2026-11-30).
  - The profile is now R3.
  - The old R3 and R4 are one WP, R4.

High findings still open: none in the text. All 14 r2 Highs have a resolution above, but none of these
resolutions has been reviewed.
