# Provider boundary map (2026-11-27)

Status: MAP + PROPOSALS. Nothing in this file moves code. Moves (M1…) are proposals for later WPs, each to run BOTH
suites (muse `src/muse_studio/tests`, afp `tests/`) separately and prove flag-off byte-identical output.

Related: `PROVIDER_INDEPENDENCE.md` (2026-11-09 research + target architecture, MiniMax/Vilao),
`STUDIO_ARCHITECTURE.md`, `FILM_PROCESS_MAP.md`.

Data: `src/film_pipeline/providers/registry/boundary/schema.json` + `muse.json` (section 3).
Guards (section 6): `tests/test_provider_boundary_registry.py`, `tests/test_provider_boundary_coverage.py`,
`tests/test_provider_boundary_constants.py`, `tests/test_provider_boundary_sync.py`.

## 1. Packages and who runs what

| Package / folder | What it is | Route |
|---|---|---|
| `src/muse_studio/core` | Muse pipeline: ingest → preprod → director pass → compile → stills → batch send → QC → master | Muse (active) |
| `src/film_pipeline/agentic/lane_*`, `kf_check`, `causal_repair`, `broker*` | Lane host: runs Muse lanes (spawns `muse_studio.pool_runner`/cli), autopilot, intake, quota broker | Muse, hosted in the AFP package |
| `src/film_pipeline/agentic/lease_pool`, `pre_send_critic`, `capability_router` | Flow lease / pre-send critic / router | Flow (paused) |
| `src/film_pipeline/{production,drama,providers}` + `compiler.py`, `director_blocking.py`, `action_intent.py`, `performance_compiler.py` | AFP/Flow pipeline (films/<id>/ packages) | Flow (paused 2026-11-20) |
| `src/film_pipeline/production/muse_gateway.py` | Third, manual Muse path (prompt export) | Muse, manual |
| `src/studio_face` | Shared face/drift/lip/wardrobe core, used by both routes | Shared core |
| `src/film_pipeline/providers/capability.py` + `registry/*.json` | `ModelCapability` registry (flow, minimax, vilao) | Shared core (Muse has no entry yet) |

Import rule (`tests/test_m3_import_boundary.py`): `muse_studio` never imports `film_pipeline` except
`core/broker_bridge.py` (subprocess `python -m film_pipeline.cli`: `check`/`mark`/`halt`/`record_attempt`) and the
allow-listed tests. `film_pipeline` may import `muse_studio` and `studio_face`.

## 2. Stage table

"Neutral" = logic that does not depend on what the video model can do. "Specific" = depends on a provider limit
or dialect. A new provider supplies only the last column; everything else must already be shared or data-driven.

| # | Stage | Shared core (neutral) | Muse adapter (specific) | Flow adapter (specific) | A new provider must supply |
|---|---|---|---|---|---|
| 1 | SRT / script ingest | `muse_studio/core/srt_normalizer`, `srt_diarizer`, `script_ingestor`, `story_fact_audit`; AFP `narrative/narrative.py` (parallel copy, D7) | `script_ingestor.py:181,973` and `story_fact_audit.py:32` assume 10 s clips | none | nothing (clip length from capability `clip_seconds`) |
| 2 | Preprod (beats, cast, axis, generability) | `preprod`, `preprod_review`, `preprod_axis`, `beat_merge`, `dialogue_budget`; AFP `drama/generability`, `drama/axis`, `production/continuity` | `preprod.py:830-866,1406` 10 s maths; `preprod_review.py:50 MAX_CAST_IN_FRAME=3`; `dialogue_budget.py:11 CLIP_S`; generability rules `preprod.py:1753-1790` | `drama/generability.py:25-77,99 RULES_MODEL=("flow","omni-1.2-flash")`; `drama/feasibility.py:33` 15 s | generability rule set keyed by provider (D2), `max_cast_in_frame`, words/s budget |
| 3 | Treatment / director pass | `director_pass`, `director_wiring`, `staging`, `blocking`, `location_graph`, `addressee`, `causal_state`; AFP `director_blocking`, `action_intent`, `production/interaction` | `director_pass.py:189-221,1357-1364`, `staging.py:286` duration constants | none (AFP versions are route-local copies, D4/D6) | nothing |
| 4 | Compile (prompts) | `screenplay_compiler` structure; `providers/capability.py` lookup hook `ScreenplayCompiler.capability_lookup` (default None) | `screenplay_compiler.py:169-180` request/use durations, prompt dialect `muse_screenplay` | `compiler.py`, `providers/flow_r2v_prompt.py:9-12,51-60` (8 s, 500 chars / 75 words, one image), `performance_compiler.py:37,136` | prompt dialect (compiler backend), `prompt_limit_chars`, `moderation_rules` |
| 5 | Still / keyframe generation | `ref_pack`, `keyframe_composer`, `kf_staging`, `design_stills` | `job_dir.py:51`, `ref_pack.py:28`, `agentic/lane_jobs.py:49` still ref cap 4 (pinned); `keyframe_composer.py:56`; `parallel_pool_engine` keyframe batches 4 | Flow image mode / ChatGPT / Codex image_gen stills (manual or browser) | `max_still_refs`, `still_batch_size`, still transport |
| 6 | Keyframe checks | `studio_face.face_identity`, `studio_face.kf_drift`, `kf_face_check`, `framing_gate`, `plate_gate`, `agentic/kf_check` | none known | none | nothing (checks are image-level) |
| 7 | Video send | `agentic/broker` (quota lease, reached from Muse via `core/broker_bridge.py`) | `batch_packager` (zip, 6/batch, 10 s, NATIVE_DIALOGUE, no last frame), `headless_muse_client.generate_videos_batch`, `parallel_pool_engine`, `lane_producer`, `pool_runner`, `agentic/lane_runner`, `lane_jobs` | `production/generate.py:67-70`, `providers/route.py:73-96`, `production/takes.py`, `agentic/lease_pool`, `pre_send_critic`, `capability_router` | transport (`send_transport`), batch size, quota owner, error/quota markers |
| 8 | Take QC / judge / drift | `studio_face.take_drift`, `studio_face.speaker_lip`, `studio_face.backend`, `film_qc_engine` | `film_qc_engine.py:507,2111,2119,2447-2453` 10 s / 24 fps assumptions | `drama/autoqc.py` (own face backend copy, D5), sparkle-mark check `production/takes.py:184-187`; `agentic/take_judge.py` orphan | provider-only artifacts to check (watermark, sparkle), native fps/size |
| 9 | Autopilot repair | `take_chaining` (Muse), `agentic/causal_repair` | `agentic/lane_autopilot` (DEFECT_MAP, wave 6, variant cap 200), `lane_intake`, `prompt_repair_agent`, `autoprod_orchestrator` | none live (Flow repair was manual) | `chain_keeps_face`, `supports_last_frame`, `max_video_refs` (chain ref slot) |
| 10 | Trim / edit / assemble | `master_assembler` (Muse), `animatic_builder`; AFP `drama/post.py` | trims 10 s raw to use length (`screenplay_compiler.py:179-180`) | `drama/post.py:31` 1280x720x24 | `native_resolution` |
| 11 | Sound | Muse native dialogue + `delivery_packager`; AFP `production/mix.py`, `voice_engine.py` | native audio from the clip | `voice_engine.py:115` 8 s, `mix.py:68` -14 LUFS | `native_dialogue_audio` |
| 12 | Master QC | `master_assembler` blackdetect, `delivery_packager`; AFP `production/master_qc.py`, `qc_media.py` | -16 LUFS / TP -1.5 | -14 LUFS (`master_qc.py:53`) | nothing (delivery spec, not provider) |

Summary: stages 1, 3, 6 are already provider-neutral except for hard-coded 10 s clip maths. Stages 2, 4, 5, 7, 8, 9
carry real provider limits; today those limits are Python constants, not data. Stages 10-12 depend on the delivery
spec, and the two routes disagree on it (D8, D9).

## 3. Capability fields every provider declares

Every provider gets one `registry/boundary/<provider>.json` file that validates against `schema.json`. Each field is
`{value, source, status}`, where status is one of `code` / `doc` / `owner` / `unverified`. Code-status values are
pinned to constants by `tests/test_provider_boundary_registry.py`.

| Field | Meaning | Existing `ModelCapability` field | Muse value (status) |
|---|---|---|---|
| `clip_seconds` | [min,max] s per request | `duration_s` | [10,10] (code) |
| `native_resolution` | output size/fps | `resolutions` | 1280x720@24fps (owner) |
| `max_still_refs` | refs per still request | none | 4 (code) |
| `max_video_refs` | extra refs per video request (first frame not counted) | `max_refs` | 3 (code, chain stage only) |
| `needs_first_frame` | video needs a first-frame image | `frame_roles` | true (code) |
| `supports_last_frame` | last-frame conditioning | `frame_roles` | false (code) |
| `native_dialogue_audio` | the model voices the line | `native_audio` | true (code) |
| `talking_from_still` | ok / poor / blocked / unknown | none | poor (doc) |
| `max_cast_in_frame` | people one shot holds reliably | `max_cast_in_frame` | null (unverified) |
| `ref_keeps_face` | portrait ref → same face | none | false (doc) |
| `chain_keeps_face` | chaining from own take keeps the face | none | true (doc) |
| `video_batch_size` | shots per send | none | 6 (code) |
| `still_batch_size` | stills per send | none | 4 (code) |
| `daily_video_quota` | fixed daily cap, null = provider quota-out | none (`routes.json`) | null (owner) |
| `prompt_dialect` | which compiler backend | `adapter` (partly) | muse_screenplay (code) |
| `prompt_limit_chars` | max prompt length | `prompt_limit_chars` | null (unverified) |
| `moderation_rules` | words/phrases that get blocked | none | [] (unverified) |
| `send_transport` | how requests go out | `adapter` | browser_cookie_batch_zip (code) |
| `quota_lease_owner` | who leases the account/quota | none | agentic.broker via broker_bridge (code) |

Muse has no `registry/*.json` entry, so `get_capability("muse", None)` raises `KeyError` and
`ScreenplayCompiler.routed_cast_cap` returns None. The boundary folder is not read by `load_registry` (it globs
`registry/*.json` only), which keeps compile output byte-identical (guard: `test_flag_off_compile_byte_identical`).

## 4. Duplicates, ranked by risk

Risk = (runs on the live Muse route) × (no sync test) × (already diverged). The proposed home is where the single
copy should live; nothing is moved in this WP.

| Id | Risk | Duplicate | Evidence | Pinned today | Proposed single home |
|---|---|---|---|---|---|
| D1 | High | Lane autopilot hand-replicas of Muse logic, live on every Muse lane | `agentic/lane_autopilot.py:111 keyframes_block` ↔ `core/preprod_review.keyframes_block`; `:136 _load_design_items` ↔ `core/design_stills.load_design_items`; `:168 _render_fingerprint` ↔ `core/design_check.render_fingerprint`; chain plan replica (~`:233`) ↔ `core/take_chaining.chain_plan`; `lane_intake.py:161 scoped_audit_possible` ↔ `muse_studio/cli._qc_scope` | partly: `tests/test_astra_post_merge_review.py:432-444`, `tests/test_s1_qc_scope.py` | M2: autopilot imports the Muse functions (film_pipeline may import muse_studio) |
| D2 | High | Generability rules, independent and already diverged | Muse `core/preprod.py:1753-1790 RED_RULES/AMBER_RULES`, `:1842 rate_shot`; AFP `drama/generability.py:25-77 RULES`, `:118 rate_shot`. Door: AMBER on any door (Muse) vs opening door only (AFP); pouring: AFP also covers spill/drip/scatter | no | M3: one rule table keyed by provider/model in `studio_face`-like shared module, data in registry |
| D3 | High | Two defect → repair maps + five retry budgets for the same Muse QC output | `agentic/lane_autopilot.py:47 DEFECT_MAP` ↔ `core/prompt_repair_agent.py:68-126` substring routing; budgets: autopilot 3 (`lane_autopilot.py:440`), causal_repair 2, `autoprod_orchestrator.py:498` max_rounds 3, `production/generate.py:561 AUTO_RESEND` 1, `lane_runner.py:210-213` outage 2 / kf 1 | no | M4: one defect taxonomy + budget table in Muse core, autopilot imports it |
| D4 | Medium | Addressee port, diverged | `core/addressee.py:3` "Ported from production/interaction.py"; Muse adds CROWD / PHONE: / OFFSCREEN:, single addressee, WARN only (`director_pass.py:773-777`); AFP list addressee (`interaction.py:246`), BLOCK `ADDRESSEE_ABSENT`. Same SELF sentence `addressee.py:116` = `interaction.py:244,306` | yes (new): `tests/test_provider_boundary_sync.py::test_d4_self_sentence_same` | M5: AFP imports `muse_studio.core.addressee` (or move to shared core) |
| D5 | Medium | Face detector backend copied | `studio_face/backend.py:55-75` ↔ `drama/autoqc.py:204-222` (`FaceDetectorYN.create(..., (320,320), 0.7, 0.3, 50)`); size ladders differ: `blocking.py:490` = `kf_drift.py:43` but `autoqc.py:39 SCALE_BANDS` differs; small-face rule `autoqc.py:38,142` ↔ `agentic/kf_check.py:43-44` | ladder: `src/muse_studio/tests/test_take_drift_gate_v1.py:152`; detector args (new): `test_d5_face_detector_args_same` | M6: `drama/autoqc` uses `studio_face.backend` |
| D6 | Medium | Axis / screen side, three parsers | `core/preprod_axis.py:40` `screen[- ]?(left|right)`; `core/addressee.py:64 _SIDE` (also "frame left"); `drama/axis.py:21-124`; screen direction `director_pass._check_screen_direction` (~`:883`) ↔ `director_blocking.py:374-380` | no | M7: one side parser in Muse core |
| D7 | Medium | SRT parse + timestamp format | parsers `narrative/narrative.py:126` (loose), `core/srt_diarizer.py:70` (strict, strips HTML), `core/story_fact_audit.py:264-285`; formatters `core/srt_export.py:24`, `core/delivery_packager.py:86` (nested, can be 1 ms off), `core/animatic_builder.py:44`, `drama/post.py:84` | no | M8: `core/srt_export.format_srt_time` + one parser |
| D8 | Medium | Loudness target | Muse -16 LUFS / TP -1.5 (`master_assembler.py:590,932`, `delivery_packager.py`); AFP -14 (`production/mix.py:68`, `production/master_qc.py:53`); AFP tolerances disagree (`master_qc.py:54` vs `mix.py:70`) | no | M9: one delivery spec (data), Owner picks the target |
| D9 | Low | Black / freeze detect thresholds | `master_assembler.py:163 blackdetect d=0.02` ↔ `qc_media.py:101 d=0.2` | no | with M9 |
| D10 | Low | Batch caps 6 / 4 written three times in Muse (+ wave 6 in AFP) | `batch_packager.py:230-231`, `lane_producer.py:59-60`, `parallel_pool_engine.py:85-86`, `lane_autopilot.py:439` | yes (new): `test_d10_batch_caps_same` | M1: read `video_batch_size`/`still_batch_size` from capability |
| D11 | Low | Quota / captcha markers + exit codes | `agentic/lane_runner.py:50-64` ↔ `core/headless_muse_client.py:455-480` ↔ `core/lane_producer.py:89-94` | yes (existing tests) | M10: markers live in `headless_muse_client`, others import |
| D12 | Low | Still ref cap 4, three constants | `core/job_dir.py:51`, `core/ref_pack.py:28`, `agentic/lane_jobs.py:49` | yes: `tests/test_astra_post_merge_review.py:385` | M1 (`max_still_refs`) |
| D13 | Low | Cast cap | `core/preprod_review.py:50 MAX_CAST_IN_FRAME = 3` ↔ registry `max_cast_in_frame` through `ScreenplayCompiler.routed_cast_cap` | no | M1 (Muse entry carries the measured cap) |
| D14 | Low | Dialogue speech rate | `core/dialogue_budget.py:12` 2.4 words/s ↔ `production/animatic.py:36` 3.5 words/s | no | one constant in Muse core |
| D15 | Low | Flow compact-prompt guards x3 | `providers/flow_r2v_prompt.py:31`, `performance_compiler.py:37,136` | no | Flow-only, fold into `flow_r2v_prompt` |
| D16 | Low | Small mirrors | `core/film_ledger_lock.py:14` mirrors the AFP lock primitive; `core/design_check.py:152` copies `lane_producer._OUTSTANDING` | partly | leave (import boundary forces the mirror) |

Top 5 to fix first: D1, D2, D3, D4, D5.

## 5. Proposed moves (not done here)

| Id | Move | Touches | Proof needed |
|---|---|---|---|
| M1 | Merge `registry/boundary/muse.json` into a real `registry/muse.json` `ModelCapability` entry; add `"muse_batch"` to `adapter` Literal; update the key set in `tests/test_provider_routing.py:32`; then let `ScreenplayCompiler.capability_lookup` default to `get_capability` behind a flag; replace the allow-listed constants (section 6b) with capability reads | `providers/capability.py`, `registry/`, `screenplay_compiler.py`, `preprod*.py`, `ref_pack.py`, `job_dir.py`, `batch_packager.py`, `lane_producer.py`, `parallel_pool_engine.py` | flag-off byte-identical compile on both suites |
| M2 | Lane autopilot imports Muse functions instead of replicas (D1) | `agentic/lane_autopilot.py`, `lane_intake.py` | both suites; autopilot dry run |
| M3 | One generability rule table keyed by provider (D2) | `core/preprod.py`, `drama/generability.py` | rating diff report on farmer + film04 beats before switching |
| M4 | One defect taxonomy + retry budget table (D3) | `lane_autopilot.py`, `prompt_repair_agent.py`, `causal_repair.py` | autopilot replay of logged lanes |
| M5 | AFP imports Muse addressee (D4) | `production/interaction.py` | AFP suite |
| M6 | `drama/autoqc` uses `studio_face.backend` (D5) | `drama/autoqc.py` | AFP suite, face QC on a fixture take |
| M7 | One screen-side parser (D6) | `preprod_axis.py`, `addressee.py`, `drama/axis.py` | both suites |
| M8 | One SRT parser + formatter (D7) | `srt_export.py`, `delivery_packager.py`, `animatic_builder.py`, `drama/post.py`, `narrative.py` | byte-identical SRT on fixtures |
| M9 | One delivery spec (loudness, black detect) as data (D8, D9) | `master_assembler.py`, `delivery_packager.py`, `mix.py`, `master_qc.py`, `qc_media.py` | Owner picks the LUFS target |
| M10 | One home for quota/captcha markers (D11) | `lane_runner.py`, `lane_producer.py` | existing marker tests |

## 6. Guards (added 2026-11-27, new test files only)

a. **Coverage** (`tests/test_provider_boundary_coverage.py`). Every shared-core module (section 1: `studio_face/*`,
   `providers/capability`, `agentic/kf_check`, `agentic/broker`, `core/film_ledger_lock`) must be imported by at least one
   test in BOTH suites, or carry a strict xfail naming the gap. Gaps today: `studio_face.kf_drift`, `take_drift`,
   `wardrobe`, `backend` (Muse suite only), `speaker_lip`, `design_exempt` (AFP suite only). A strict xfail that starts
   passing fails the run: remove it from `KNOWN_GAPS`.

b. **No provider constants in neutral modules** (`tests/test_provider_boundary_constants.py`). An AST scan of the
   neutral modules (stages 1-6 of section 2 plus `studio_face`) for numeric constants named like a provider limit
   (clip/duration/refs/batch/slots/quota/cast cap) and for provider-name defaults. Hits that exist today are
   allow-listed with the date and the move that removes them (M1). A new hit fails; an allow-listed hit that is gone
   also fails (so the list never goes stale). If you are moving one of these constants, update `ALLOWED` in that test
   and the row here in the same commit.

c. **Duplicate pairs stay in sync** (`tests/test_provider_boundary_sync.py`). Cheap pins for D4 (SELF sentence), D5
   (face detector args), D10 (batch caps). D1 and D12 are already pinned in `tests/test_astra_post_merge_review.py`.
   When a move (M…) removes a duplicate, delete its pin.

Registry data guard (`tests/test_provider_boundary_registry.py`): `schema.json` is a valid draft 2020-12 schema,
`muse.json` validates, every cited source path exists, every `code`-status value equals its constant, the boundary
folder is not loaded by `load_registry`, and compile output with the shipped registry wired in equals output with no
lookup (flag-off byte-identical).

## 7. How to add provider X

1. Write `registry/boundary/<x>.json` against `schema.json`. Every field gets a source; anything not measured is
   `"status": "unverified"`, never a guess. Add it to `BOUNDARY_FILES` in `tests/test_provider_boundary_registry.py`.
2. Add the `ModelCapability` entry `registry/<x>.json` (`duration_s`, `frame_roles`, `max_refs`, `native_audio`,
   `max_cast_in_frame`, `prompt_limit_chars`, `adapter`, pricing) and extend `tests/test_provider_routing.py`.
3. Pick a prompt dialect: reuse `muse_screenplay` or `flow_r2v`, or add a compiler backend. The backend lives with the
   adapter, never in a neutral module (guard b).
4. Write the transport adapter (send, poll, download, quota-out / captcha markers, recovery) in the route package, and
   take the account/quota lease through `agentic/broker` (Muse: via `core/broker_bridge.py`; never import
   `film_pipeline` from `muse_studio`).
5. Supply the generability rules for the model (D2 / M3) and any moderation word list.
6. List provider-only artifacts take QC must check (watermarks, marks, fps/size) as data for stage 8.
7. Run a flag-off byte-identical compile and both suites separately, each with its own TMP.
8. Update this file: the stage table row for every stage the provider touches, section 3, and the duplicates list if
   the adapter copied anything.
