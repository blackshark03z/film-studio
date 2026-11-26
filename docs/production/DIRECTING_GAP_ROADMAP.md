# Directing gap roadmap

Work packages (WPs) that close the MISSING / PARTIAL rows of `DIRECTOR_DECISION_INVENTORY.md`, ordered by value.
Evidence for the counts: `DRY_GAP_PASS_FARMER_FULL.md`. Code state `main` at `324f8d44`.

In flight, not in this roadmap: **`location_graph_v1`** (branch `claude/location-map-v1-a57b1a`) — Q03 time of day
per visit, Q04 travel, Q05 space relations, S04 scene light. It touches `story_bible.location_graph`,
`core/location_graph.py` (new), `director_pass` (travel fill), `screenplay_compiler` (shot `time_of_day`, key
`tod_<v>`), `ref_pack` / `keyframe_composer` (time plates) and `preprod_review` (three WARNs). Every WP below that
touches those files waits for it to merge, or rebases on it.

Rules for every WP (from AGENTS.md and the pipeline rules): new behaviour behind a `world_rules` flag, default off
until one film proves it; no change of story meaning; deterministic first (no LLM needed for the default path);
a test that fails before and passes after; Codex pre-review for anything touching gates, resume or the compiler's
prompt text.

## Order

| # | WP | rows | value | files | flag | depends on | home |
|---|---|---|---|---|---|---|---|
| 1 | WP-A one in-frame list | H09, H19 | P0, every two-person shot | `screenplay_compiler.py` | `blocking_v1` (existing) | — | shared data (`shared.blocking` in-frame list) + Muse prompt dialect |
| 2 | WP-B preprod fidelity | F14, S02 | P0, every preprod-route film | `preprod.py` | none (bug fix) | — | Muse preprod today; shared story-bible builder once U8 lands |
| 3 | WP-C addressee and gaze | S13, H06 | P1 (r2): preprod route already defaults `addressee`; authored route has none, ≥ 3 present is a guess | `director_pass.py`, `screenplay_compiler.py`, preprod chunk schema in `preprod.py` | `director_pass` (existing) + `addressee_v1` | WP-A (same compiler block), WP-B (same preprod file) | shared (port AFP `interaction.py` addressees) |
| 4 | WP-D per-scene axis + character kind | S06, F15, H15 | P0, false and real HARD axis errors | `preprod_axis.py`, `src/studio_face/characters.py`, preprod review name match | `scene_axis_v1` | — | shared (port AFP `drama/axis.py` per-scene sides) |
| 5 | WP-E character state + story day | Q08, Q02, H12 | P0 for H12; Q08/Q02 P1 (state carries, but never heals or dries by story time) | `causal_state.py`, `screenplay_compiler.py`, `take_chaining.py` | `causal_state_v1` + `character_state_v1` | location_graph_v1 (compiler), WP-A | shared `continuity` |
| 6 | WP-F scene turn | S01, S11, F02, F03, S20 | P0, coverage lands on the turn | `director_pass.py` | `scene_turn_v1` | location_graph_v1 (director_pass) | shared `scene` (reuse AFP `Curve`/`Emphasis`) |
| 7 | WP-G deterministic chain fills | Q14 | P0, 33 open chain findings (a deterministic path exists for finished actions only) | `director_pass.py` | `director_pass` | WP-F (same file) | shared `scene` |
| 8 | WP-H sound cues to shots | S15, C04 | P1 | `screenplay_compiler.py`, `cinema_audio_engine.py` | `sound_cues_v1` | WP-C | shared `sound` |
| 9 | WP-I camera grammar + duration | F06, H04, H03, H22 | P1, the static slideshow look | `screenplay_compiler.py`, treatment reader in `causal_state.py` | `shot_grammar_v1` | WP-C, WP-E | shared `shot_package` + registry durations |
| 10 | WP-J knowledge + payoff | Q10, Q13, F04 | P1 | `preprod_review.py`, bible `must_show` | `reveals_v1` | WP-F | shared `story_facts` (reuse AFP `Reveal`, `comprehension.fact_id`) |
| 11 | WP-K extras, entrances, screen direction | S09, S10, H07 | P1 | `blocking.py`, `screenplay_compiler.py` | `blocking_v1` | location_graph_v1 (travel direction) | shared `world` / `blocking` |
| 12 | WP-L cut-level review | C05, C06, C10, C11 | P1 | `film_qc_engine.py`, `master_assembler.py` | `cut_review_v1` | — | shared `edit` |
| 13 | WP-M resume freshness | C12 | P1, small | `director_wiring.py` | none (bug fix) | — | Muse only (`director_wiring`) |
| 14 | WP-N story facts in review | F10 | P1, small | `preprod_review.py` (call `story_fact_audit.audit_project`) | none (WARN only) | — | shared `story_facts` |
| 15 | WP-O prompt consistency (r2) | H21, H08, H26 | P1, self-contradicting inserts, crowded wides, wrong subject | `screenplay_compiler.py`, `keyframe_composer.py`, `blocking.py` | `blocking_v1` (existing) | WP-A (same compiler block) | shared `shot_package` + Muse dialect |
| 16 | WP-P restage + intercut rules (r2) | H27, Q06 | P1, lost story facts, HARD on legal intercuts | `preprod.py` restage, `preprod_review.py` | `restage_keep_actor_v1` | WP-B (same file), WP-N | shared `scene` |
| 17 | WP-Q subtitles + name supers (r2) | C07, C16 | P1, subtitles off the speaking shot, early reveals | `srt_export.py`, `master_assembler.py` | none (bug fix) / `name_super_v1` | WP-L (same assembler) | shared `edit` |

P2 rows (F01, F05, F16, F17, Q01, Q07, Q11, S16, S17, S18, S22, H20, C08, C13, C14, C15) are left for later; S18
(transition at time jumps) becomes cheap once WP-E adds `story_day`.

## Parallel groups

Two writers never touch the same file. Run these groups at the same time, each group in order:

- **Group 1 (compiler line):** WP-A → WP-O → WP-C → WP-H → WP-I. WP-E joins after WP-A and location_graph_v1.
- **Group 2 (preprod):** WP-B → (hand `preprod.py` to WP-C's schema step) → WP-N → WP-P.
- **Group 3 (axis/kind):** WP-D alone (`preprod_axis.py`, `characters.py`).
- **Group 4 (director_pass):** after location_graph_v1 merges: WP-F → WP-G → WP-J.
- **Group 5 (post):** WP-L → WP-Q, and WP-M at any time.

Safe to start now, in parallel: WP-A, WP-B, WP-D, WP-L, WP-M.

## WP details

### WP-A one in-frame list (H09, H19)
- Scope: the keyframe and video prompts take the in-frame cast from `blocking.in_frame` when `blocking_v1` is on;
  the "Only this character in frame" clause (`screenplay_compiler.py:1000`, `:1103`) is emitted only when that list
  has one person. Every other in-frame character gets a "listens, mouth closed" clause.
- Invariants: no change when `blocking_v1` is off; cast cap unchanged; the QC cast count reads the same list.
- Test: beat with speaker + listener both in `in_frame` → prompt has no solo clause and names both; single in frame →
  clause kept.

### WP-B preprod fidelity (F14, S02)
- Scope: `build_story_bible` (`preprod.py:1255`) copies every authored `world_rules` key and only defaults the two
  it sets today. `merge_answers` (`preprod.py:1331`, `:1350`) joins a scene split at a chunk edge (same location,
  consecutive, no time cue between) into one `scene_id`.
- Invariants: scene ids stay unique; beats keep source order; no beat changes chunk.
- Test: bible answer with `causal_state_v1: true` → flag in the output; two chunks ending/starting in the same
  location → one scene id.

### WP-C addressee and gaze (S13, H06)
- Scope: the preprod chunk schema already has `addressee` and defaults it to the first other person present
  (`preprod.py:400`, `:1394`); extend it to the authored-beats route and make the default safe. Beat `addressee`
  (character id). Default for a dialogue beat with exactly two present: the other one.
  With ≥ 3 present and no addressee: director_pass WARN `ADDRESSEE_AMBIGUOUS`. The compiler writes the gaze line
  ("speaks to X, screen-left") from addressee + blocking side, and pairs the reverse on the addressee.
- Invariants: no change to dialogue text or timing; axis rules unchanged.
- Test: 3-person beat without addressee → WARN; 2-person beat → gaze line names the other.

### WP-D per-scene axis + character kind (S06, F15, H15)
- Scope: bible `kind` (human / animal / extra; default from `is_animal`); `preprod_axis.pair_faces_away` skips
  non-human pairs; axis side per scene from blocking marks instead of film-wide `axis_gaze` when `scene_axis_v1`.
  Opening-state cast match uses whole names (no possessive substring hits).
- Invariants: human pairs keep today's HARD; no flag → same result except the animal skip and the name fix.
- Test: Andre vs CHAR_DOG → no PAIR_FACES_AWAY; "Bryce's" no longer matches "Bryce's student".

### WP-E character state + story day (Q08, Q02, H12)
- Scope: beat `story_day` (int, carried forward); `character_state` ledger per character (injury, wet, dirty,
  wardrobe) carried like props, reset rules by story_day; `keyframe_state_text` (`causal_state.py:170`) merges per
  attribute: the opening state wins only on what it names.
- Invariants: props behaviour unchanged; no state invented without a source beat.
- Test: injury at B1, opening_state naming the character's pose at B5 → injury still in state_in.

### WP-F scene turn (S01, S11, F02, F03, S20)
- Scope: one `scene_turn` beat per scene (default from `_peak_score`, authored override wins); director_pass puts
  the closest size and the listener fill on the turn; one climax CU run per climax scene; per-scene
  `target_avg_shot_s` from treatment intensity.
- Invariants: `max_fill_ratio` unchanged; no new story events.
- Test: scene with authored turn → CU on that beat, not on the keyword peak; climax CUs ≤ budget.

### WP-G deterministic chain fills (Q14)
- Scope: `chain_step` already fills a recognised finished action deterministically (`director_pass.py:1188`); extend
  rules to action-without-result and setup-without-action shapes, adding a setup or result shot from the beat's own
  text and props ledger without the drafter.
- Invariants: fill cap; no new dialogue; every fill names its source excerpt.
- Test: farmer chain findings 33 → fewer, no new HARD.

### WP-H sound cues to shots (S15, C04)
- Scope: carry `sound_cues` (built at `preprod.py:1367`) to the shot; foley at the action phase instead of even
  spacing; J/L lead per boundary instead of the fixed `0.26 * sr` cap (`cinema_audio_engine.py:1044`).
- Test: beat with a door-slam cue → shot carries it; foley timestamp inside the action window.

### WP-I camera grammar + duration (F06, H04, H03, H22)
- Scope: treatment grammar table → `camera_motion` / `camera_angle` per shot (static on dialogue stays the default);
  shot duration from content in the model range instead of `SHOT_DURATIONS_S = (5.0, 10.0)`
  (`screenplay_compiler.py:162`).
- Invariants: locked_off restraint wins; dialogue capacity rules unchanged.
- Test: establishing shot under a "slow push on arrivals" rule → motion set; short line → shorter shot.

### WP-J knowledge + payoff (Q10, Q13, F04)
- Scope: beat `reveals` (fact id, who learns); `must_show` rows with `plant_beat` / `payoff_beat` / carrier shot;
  preprod review checks the plant is shown before the payoff.
- Test: payoff with no shown plant → HARD.

### WP-K extras, entrances, screen direction (S09, S10, H07)
- Scope: scene `extras` (count, look, activity) into plate and keyframe text; beat `exit_side` / `enter_side` from
  blocking marks; travel direction kept across the cut.
- Test: exit screen-left → next entrance screen-right.

### WP-L cut-level review (C05, C06, C10, C11)
- Scope: per-scene contact row of kept takes; pairwise boundary check (eyeline side, size step, action phase);
  trim keeps the reaction tail on turn beats.
- Test: two kept takes with opposite eyelines on a pair → boundary finding.

### WP-M resume freshness (C12)
- Scope: `director_wiring.read_directed` (`director_wiring.py:174`) treats a fill as stale when the bible or
  blocking inputs changed, not only the source beats.
- Test: edit a blocking mark → state "stale", pass reruns.

### WP-N story facts in review (F10)
- Scope: `preprod review` calls `story_fact_audit.audit_project` and reports MISSING_CARRIER as WARN.
- Test: fact with no carrier → WARN in PREPROD_REVIEW.json.

### WP-O prompt consistency (H21, H08, H26) — from astra r2
- Scope: a director `prop_insert` at rest keeps "no hands" in both keyframe and video prompts (today the keyframe
  says "before any contact" and the video lets a hand settle); the shot package keeps the director's intended
  in-frame cast (beat cast first, then scene cast by depth); the Muse dialect trims it to the cap of the routed
  (provider, model) — from the capability registry, not a shared constant — with a WARN naming who was dropped; on a silent unstaged
  beat the subject is the actor named in `action_summary`, not the first of `characters_present`.
- Invariants: dialogue shots unchanged; cast cap unchanged for non-wides.
- Test: `prop_insert` fill → no hand words in either prompt; 4-person wide → capped list + WARN; reordered cast on a
  silent beat → same subject.

### WP-P restage + intercut rules (H27, Q06) — from astra r2
- Scope: beat flag `must_see_actor`; the restage cycle keeps the actor visible (wider frame, hands small) instead of
  `omit` or face + off-screen sound. Preprod review accepts a location change inside one scene id when the beats are
  marked as an intercut (phone / parallel), matching `director_pass` scene ranges.
- Test: RED `source_action` with `must_see_actor` → restaged shot names the actor; intercut pair → no HARD
  `LOCATION_JUMP`.

### WP-Q subtitles + name supers (C07, C16) — from astra r2
- Scope: one subtitle path: the compile-time adapted SRT is marked as a preview, and the delivered SRT comes only
  from the edited timeline. Name supers follow a per-character `name_super_beat` (or `none`), checked against
  reveals (Q10), and need a visible face.
- Test: compressed scene → delivered cue inside its speaking shot; character with a reveal → no super before it.

## Batch U — unify pre-production / post + provider adapter boundary

Owner direction 2026-11-26: one shared pre-production and post pipeline; only video generation differs per provider
(`FILM_PROCESS_MAP.md` §6). Today two stacks implement most directing decisions twice (inventory columns "Muse today"
and "AFP/Flow today").

**Base: Muse core.** It is the active route (video provider since 2026-11-20), carries the farmer and Black Pilot
films, and its directing modules are already stdlib-only: `causal_state.py`, `preprod_axis.py`, `staging.py`,
`story_fact_audit.py`, `director_pass.py` (stdlib only); `blocking.py` imports only `director_pass` and
`preprod_axis`, and `director_pass` imports `blocking` lazily (`director_pass.py:1036`, `:1254`, `:1267`), so the two
move together. They can move into `src/film_studio/shared/` almost as they are. AFP modules depend on
`film_pipeline.core.ContractModel` (pydantic); they are ported as data models + rules, not imported.

**Port from AFP (what Muse lacks or has weaker):**

| AFP piece | closes rows | into shared |
|---|---|---|
| `world_geography_v2_009` `TraversalGeometrySpec` + traversal / wind gates | Q04, Q05 | `world` (merge with in-flight `location_graph_v1`) |
| `production/direction.py` `Vision`, `VisualRule`, `POV`, `Curve` + `jump_cause_beat`, `Pacing`, `Emphasis`, `Reveal`, `Transition`, `direction_issues` | F01–F03, F06, F16, S18, S20, Q10 | `treatment` |
| `drama/axis.py` per-scene pair sides | S06 | `scene` (WP-D) |
| `production/interaction.py` `addressees` | S13 | `blocking` (WP-C) |
| `production/camera.py` `CameraSetup`, `LightingPlan`, `camera_issues` | H01–H04, H24, F05 | `shot_package` |
| `drama/choreography.py` `Phase`, `PerformanceCue` | H16, C05 | `shot_package` |
| `director_blocking.py` `TravelPath`, `screen_direction` | Q04, S10, H07 | `blocking` / `world` |
| `providers/base.py` `VideoProvider`, `providers/request.py` `GenerationRequest`, `providers/capability.py` + `registry/*.json`, `providers/route.py`, `drama/generability.rate_shot(decl, provider, model)` | H18, H22, H25 | the provider boundary itself (`shared.provider`) |

**Where Muse's send paths plug into `VideoProvider`:** Muse has two send paths and the adapter must cover both. The
production lane path is `pool_runner.py:272` → `core/lane_producer.run_lane_videos` → `engine._lane_send_async`
(`lane_producer.py:1434`); the standalone path is `pool_runner.py:425` → `core/parallel_pool_engine.run_videos`. Both
end in `core/headless_muse_client.HeadlessMuseClient.generate_videos_batch`. A `MuseAdapter` wraps that call. Muse is
batch-shaped (up to 6 shots per account batch) while `VideoProvider.submit` is per request, so the adapter takes the
batch the lane broker already formed — it does not rebuild batches from shot contents — and keeps the account pool,
lease, halt file and recovery (`recover_result_zip`, `headless_muse_client.py:1204`) inside. The interface itself is
not uniform yet: `FlowUiAdapter.submit` needs a keyword-only `prompt_file` (`flow_ui_adapter.py:144`) and AFP
production calls `.send()` through a runner, so U4 first settles one signature (prompt file and pre-submit checkpoint
as part of the request or adapter contract) and keeps Flow green. A `registry/muse.json` entry carries the Muse limits
now held in code and notes (clip lengths, batch size, daily cap, reference behaviour); "no talking from a first-frame
still" goes in as a generability warning, not a hard limit (Muse sends `NATIVE_DIALOGUE` with a first frame today,
`batch_packager.py:264`, `:305`). `pool_runner` keeps its CLI; it calls the shared pipeline for the shot packages and
the adapter for the send.

| WP | scope | files | depends on | parallel |
|---|---|---|---|---|
| U1 shared package skeleton | `src/film_studio/shared/` with its own base model (port the pydantic `ContractModel` base, or dataclasses) — `GenerationRequest` imports `film_pipeline.core.ContractModel` (`request.py:13`), so it is re-declared on the shared base, not extended; the shot package adds intent, framing, intended in-frame cast, several dialogue lines each with speaker + addressees, `audio_mode` incl. `HYBRID_VO` + `voiceover_text`, state in; import-boundary test (no `muse_studio` / `film_pipeline` imports) | new files only | — | yes |
| U2 move Muse pure modules | `causal_state`, `preprod_axis`, `staging`, `story_fact_audit`, then `blocking`, `director_pass` into `shared`; Muse keeps thin re-export shims | Muse core + shims | U1; after location_graph_v1 merges (touches `director_pass`) | no (touches WP files: run between WPs) |
| U3 capability registry for Muse | re-declare `ModelCapability` / `ProviderCapabilities` on the U1 base (`capability.py` imports both from `film_pipeline.core`, `:24`); extend the schema first — `adapter` is a `Literal` of three names (`:78`), extra fields are forbidden and `load_registry` validates every file, so a bad `muse.json` would also break Flow lookups — then add `muse.json`; test that every registry file loads; Muse preprod generability reads it | new + `film_pipeline/providers` shim | U1 | yes |
| U4 MuseAdapter | one `VideoProvider` signature (Flow `prompt_file` / `.send()` runner aligned); `MuseAdapter` over `HeadlessMuseClient` for both the lane path (`_lane_send_async`) and `run_videos`; keeps the broker's exact batch membership (no two takes of one shot version per batch), the `PENDING_SEND` checkpoint before dispatch and the `BrokerLeaseGuard` final halt / lease check (`headless_muse_client.py:434`); results per slot, not per batch, with held children kept until intake settles them and a durable account / chat URL / result-zip mapping for `recover_result_zip`; the five normalized results are a view on top of that record | new adapter; `lane_producer.py` + `parallel_pool_engine.py` call sites; `providers/base.py`, `flow_ui_adapter.py` | U3 | yes (does not touch directing files) |
| U5 port AFP directing models | treatment, camera, choreography, axis, interaction, traversal (table above) into `shared`; AFP imports them back | `film_pipeline` production/drama + shared | U1 | yes, one module per WP |
| U6 AFP route on shared | AFP `plan` / `generate` read the shared shot package; Flow keeps `FlowUiAdapter` | `film_pipeline/production/{plan,generate}.py` | U2, U5 | after U2 |
| U7 shared post | one edit / sound / master path (Muse `master_assembler` + `cinema_audio_engine` as base; AFP `production/edit.py` pacing ported) and AFP's cut-lock guarantees kept: take accepted, shot version, clip hash, blocking continuity findings (`edit.py:280-293`, `lock.py:108`), with a test that a superseded or changed clip blocks the master | post modules | U2; after WP-H, WP-L, WP-Q (same files) | no — sequential after H, L, Q |
| U8 shared pre-production builders | one story-bible builder (keeps every authored `world_rules` key: F14), one shot compiler and one keyframe planner in `shared`, from Muse `preprod.build_story_bible` (`preprod.py:1218`), `screenplay_compiler` (`:734`) and `keyframe_composer` (`:552`); AFP `plan.py` character / plate / start-frame instructions (`:548`, `:583`) move onto them; golden: both routes produce the same shot packages from the same story | Muse core + `film_pipeline/production/plan.py` | U2, U5; after WP-B, WP-A, WP-O (same files) | no — one route at a time |

Invariants for every U-WP: no behaviour change on either route (golden tests: Muse compile of farmer25 manifest
identical; AFP film04 ledger pin from Phase A stays green; U8 adds the cross-route golden: one story in, the same
shot packages out on both routes); Flow stays usable; Muse remains first priority — a U-WP
never blocks a Muse directing WP for more than its own merge.

**`PROVIDER_INDEPENDENCE.md` (2026-11-09) — done vs open, checked on `324f8d44`:**

| item | state |
|---|---|
| 1 `GenerationRequest` | done (`film_pipeline/providers/request.py`), AFP only |
| 2 adapters (Flow UI, Vilao, MiniMax) | done (`flow_ui_adapter.py`, `http_adapters.py`); `production/generate.py` sends through `FlowUiAdapter`; API adapters tested on mocks only |
| 3 capability registry | done for flow / minimax / vilao (`registry/*.json`); **no Muse entry** |
| 4 normalized results | done (registry `error_map`) |
| 5 money ledger | done (`production/money.py`) |
| 6 data model `provider`, `provider_job_id` | done on AFP `TakeEntry` (`production/takes.py:55-57`); `GenerationAttempt` carries `provider_id` (`core.py:251`); Muse-native takes do not carry it |
| 6a AFP → Muse handoff | done: `production/muse_gateway.py` embeds `GenerationRequest` in the packet (`:37`) and ingest registers `TakeEntry(provider="muse", provider_job_id="", cost_unit="muse_requests")` (`:373`); no per-take Muse job id yet (U4 mapping) |
| 7 generability per (provider, model) | done in AFP (`rate_shot`); Muse rates without a provider key |
| 8 routing per film / shot | done in AFP (`route.py`) |
| 9 prompt dialect layer | **open** |
| 10 stills adapters | **open** |
| Phase B live probe (Vilao) | **blocked** (HTTP 401 buyer identity, Owner account step) |
| resume a pending API job; gate3 preflight on the routed model | **open** |
| Muse behind `VideoProvider` | **open** — not in the 2026-11-09 plan (Muse was not the provider then); U3 + U4 |
| one `submit` signature for all adapters | **open** — Flow needs `prompt_file` and production uses `.send()`; U4 |
