# Director decision inventory (Muse, with AFP/Flow evidence)

Every decision a director makes on a narrative film, checked against where Muse encodes it today. It is the backlog
input for `DIRECTING_GAP_ROADMAP.md`. The process it rests on: `FILM_PROCESS_MAP.md`. Measured evidence:
`DRY_GAP_PASS_FARMER_FULL.md`.

Code state: `main` at `324f8d44` (2026-11-26). All symbols below were checked by grep on that commit; a line number
is a pointer, not a contract.

## How to read the table

- **level** — F film, Q sequence, S scene, H shot, C cut (the five levels of `FILM_PROCESS_MAP.md` §1). Two entity
  sections cut across them: P persona (per character) and W world entities (`FILM_PROCESS_MAP.md` §7).
- **status** — COVERED: a field carries the decision AND a gate or test checks it. PARTIAL: one of the two is missing,
  or it is only right in some cases. MISSING: no field and no check. IN-FLIGHT: being built now on branch
  `claude/location-map-v1-a57b1a` (`location_graph_v1`); listed so no one duplicates it.
- **priority** — P0: a visible defect in most films. P1: a visible defect in many films, or a P0 enabler. P2: craft
  polish or rare.
- **farmer** — the count from the dry pass over the full farmer script (313 beats, 353 shots); see D3.
- Paths are under `src/muse_studio/core/` unless they say otherwise.
- **AFP/Flow today** — the second directing stack, `src/film_pipeline` (drama packages `films/<id>/`, Flow render;
  Flow paused since 2026-11-20 but kept usable). Paths there are under `src/film_pipeline/`. `n/c` = not checked in
  this pass (no grep hit was looked for), not "missing". These two columns are evidence of today's duplication.
- **shared target home** — the provider-neutral module the decision should live in once pre-production and post are
  one pipeline (Owner direction 2026-11-26; see `FILM_PROCESS_MAP.md` §6 and `DIRECTING_GAP_ROADMAP.md` batch U).
  Proposed package `src/film_studio/shared/` (pure data in, data out; no `muse_studio` / `film_pipeline` imports).
- **fix** — what to build; the WP that carries it is in the roadmap.
- **Pro** (start of "why") — the crew practice or document the decision comes from (1st AD breakdown sheet, script
  supervisor continuity log / lined script, character bible / actor prep, shot list / floor plan / storyboard,
  production designer and property lists, costume continuity sheet, sound report / spotting session, editor EDL /
  cutting notes, colourist look, delivery spec). "none in live action; AI reason: …" marks the few rows kept only
  because the generator needs them (H08, H14, H19). Rows with neither were merged (C14 → F04 / Q13).
- **evidence** (in "fix") — OBS: an observed defect (a lesson `Lnn` in
  `.claude/skills/muse-director/references/lessons.md` or a gate finding in the farmer dry pass, D3). CODE: a
  deterministic bug read in the code, hit on every film of that route. EXP: exposure only (how many farmer beats
  the decision would touch; no defect seen). THEORY: neither.
- **fix level** (bold, in "fix") — the lightest fix that closes the evidence, in this order: **(a)** a field in the
  bible / beat / shot that flows into the prompt; **(b)** a line in an existing review checklist; **(c)** a lint
  WARN in an existing gate; **(d)** a new module or gate (only with OBS evidence — no row needs one today).
  **bug** = a defect in existing code, fixed in place (no new field). **none** = keep as is.
- **proportion rule (2026-11-26)** — a MISSING / PARTIAL row with only EXP or THEORY evidence is P2 backlog with fix
  (a) or none, never a WP of its own. "(was Px)" in the prio column marks a row lowered by this rule.

## F — film level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|---|---|---|
| F01 | Theme and value at stake | *Pro: treatment: theme and value at stake (film-treatment step 1).* Shots are designed one by one with no reason; generic "cinematic" filler | treatment schema requires `theme`, `value_at_stake` (`preprod.py` schema ~l.368); `causal_state.read_treatment` returns only path / locked_off / locked_rule / climax / climax_source | none | PARTIAL | `production/direction.py` `Vision` (tone, references) | PARTIAL | P2 | **(a)** · THEORY · per-scene value charge read by director_pass (with S01) | shared `treatment` |
| F02 | Climax and reserved devices (first CU, first push, first silence) | *Pro: treatment reserved devices; shot list.* Strong devices spent everywhere, the climax has nothing left; farmer: `is_climax_closeup` true on 39 of 353 shots | `read_treatment` climax / climax_source; shot `is_climax_closeup`; r2: with `treatment_v1` the climax window replaces the framing test (`causal_state.py:354`, `:397`), so `is_climax_closeup` (farmer 39) can flag wides or silent shots: a window count, not a close-up count | none counts reserved devices | PARTIAL | `direction.Emphasis` (moment, device, fact_id); Gate 2 `direction_issues` | PARTIAL | P1 | **(c)** · OBS L01 (59 % MCU or tighter) · director_pass budget: one climax CU run per climax scene; preprod_review WARN over budget | shared `treatment` |
| F03 | Emotional curve per scene | *Pro: treatment emotional curve; actor scene breakdown.* Size, rhythm and music do not follow intensity; flat film | treatment schema requires `emotional_curve`; not read by director_pass or compiler; r2 correction: `read_treatment` scans `emotional_curve` for the climax (`causal_state.py:354`); it returns no per-scene charge | none | PARTIAL | `direction.Curve` per scene + `jump_cause_beat` (`direction.py:72`, checked `:144`) | COVERED | P1 | **(a)** · OBS L01 · director_pass size bias by scene intensity (with S01) | shared `treatment` |
| F04 | Motifs, plant → payoff | *Pro: treatment motif list; script supervisor lined script.* A payoff with no visible plant; motifs vanish | written only into `treatment.md` (`preprod._write_treatment`) | none | MISSING | none (`motif` 0 hits) | MISSING | P1 | **(a)** · OBS L04, L53, MUST_SHOW_UNSHOWN 1 · treatment motifs → `must_show` rows with plant/payoff beat ids (with Q13) | shared `treatment` |
| F05 | Colour script per act/scene | *Pro: colour script; colourist look.* One grade for the whole film; no shift at turning points | `world_rules.visual_style` only; farmer25_s2 treatment has `colour_script`, never read; r2: a beat can override location lighting and colour (`screenplay_compiler.py:900`, `:907`) and the master passes colour mood to the grade (`master_assembler.py:1215`); missing is mapping a colour script onto those controls | none | PARTIAL | `production/camera.py` `LightingPlan` colour temperature per scene | PARTIAL | P2 | **(a)** · OBS L02, L68 · per-scene grade preset in master_assembler | shared `treatment` |
| F06 | Shot grammar and restraint rules | *Pro: DP shot grammar; treatment restraint rules.* Camera does whatever the model defaults to | treatment restraint → `locked_off` governs post motion only; beat `camera_motion` absent from the preprod chunk schema → farmer 353/353 static | none | PARTIAL | `direction.VisualRule` (rule, why) | PARTIAL | P1 | **(a)** · OBS L01, L06, L13 · compile grammar table: intensity → size/lens/motion (with H04) | shared `treatment` |
| F07 | Music policy | *Pro: music spotting session; cue sheet.* Wall-to-wall music against the treatment | `master_assembler.resolve_music_policy` honours `world_rules.audio_policy` "no music" | test_post_defects_2611 | COVERED | not checked | n/c | — | — | shared `sound` (post) |
| F08 | Loudness target | *Pro: delivery spec (loudness).* Uneven level across platforms | `LOUDNESS_TARGET_LUFS=-16.0`, `resolve_loudness_target` | master/delivery gates | COVERED | not checked | n/c | — | `OBS L03, L72 (closed)` · — | shared `sound` (post) |
| F09 | Runtime / adaptation ratio | *Pro: script timing (script supervisor page-to-time).* Story cut so far it no longer reads; farmer: planned 32.7 min of 58.6 min source | `srt_normalizer.audit_srt_coverage` (≥ 0.28, chapter coverage, tail) | `srt-audit` HARD | COVERED | not checked | n/c | — | — | shared `story_facts` |
| F10 | Story facts carried (money, deadlines, stakes) | *Pro: script supervisor story points; editor cutting notes.* The audience misses a fact the plot needs | `story_fact_audit.audit_project`, `story_fact_waivers` | `tools/story_fact_audit.py` run by hand; not in preflight | PARTIAL | not checked | n/c | P1 | **(c)** · OBS story_fact_audit 117/198 facts without carrier (37 money/deadline/stake), L25 · call from `preprod review` / preflight as WARN | shared `story_facts` |
| F11 | Cast identity lock | *Pro: casting; character reference sheets; makeup continuity.* Faces drift between shots | `look_verbatim`, `anchor_image`, turnarounds, strict bible | preflight MISSING_ANCHOR_FILE, face gate | COVERED | not checked | n/c | — | `OBS L67, LOOK_TOKEN_DRIFT 1` · — | shared `cast` |
| F12 | Voice per character | *Pro: voice bible; casting (one actor per role).* Same character sounds different shot to shot | native clip audio; `cinema_audio_engine.VoiceTimbreMatcher` in post; no voice field in the bible; r2 correction: the bible requires `voice_profile` (`preprod.py:346`, `:1229`) and the compiler puts it in the spoken-line instruction (`screenplay_compiler.py:833`); missing is a reference recording / locked voice id | none before generation | PARTIAL | not checked | n/c | P2 (was P1) | **(a)** · THEORY in farmer (no voice drift logged; `voice_profile` 13/13, mean 6.3 words, already in the spoken-line instruction) · bible `voice` description used in the video prompt + reference clip id | shared `cast` |
| F13 | Location look lock | *Pro: production designer location list; set photos.* Set changes between shots | location `look_verbatim`, `<LOC>__master_plate.png` | strict compile, preflight | COVERED | not checked | n/c | — | `OBS L11 (closed)` · (time variants: Q03, IN-FLIGHT) | shared `world` (location graph + traversal) |
| F14 | Authored world rules survive preprod | *Pro: production bible / show rules handed to every department.* Flags (`treatment_v1`, `causal_state_v1`, `blocking_v1`, …) and content rules silently dropped on the fast route | `preprod.build_story_bible` rebuilds `world_rules` with only `visual_style` + `audio_policy` (`preprod.py:1255`); 0 hits for the flag names in `preprod.py` | none | MISSING | not checked | n/c | P0 | **bug** · CODE (every fast-route film) · carry every authored `world_rules` key through; test that a flag set before `bible` survives | shared story-bible builder (U8) |
| F15 | Character kind (human / animal / crowd) | *Pro: 1st AD breakdown sheet categories: cast / extras / animals.* Animals treated as speaking leads; false HARD errors | `studio_face.characters.is_animal` (word based); `framing_gate` excludes animals, `preprod_axis` does not → farmer PAIR_FACES_AWAY on CHAR_DOG (S207, S227) | test_framing_gate | PARTIAL | not found | MISSING | P1 | **(a)** · OBS PAIR_FACES_AWAY 14 (animals in pair checks) · bible `kind` field; every gate reads it | shared `cast` |
| F16 | Point of view per scene | *Pro: director scene breakdown (whose scene).* Whose experience the scene follows is unclear; reactions go to the wrong person | none | none | MISSING | `direction.POV.whose` required per scene, viewpoint character validated by Gate 2 (`direction.py:34`, `:126`; `tests/test_production_direction.py:106`) (r3) | COVERED | P2 | **(a)** · THEORY · scene `pov` (with S01) | shared `treatment` |
| F17 | Content rules (no readable text, no logos) | *Pro: clearance (no logos, no brand text).* Garbled text on screens, signs, documents | `meaning_guard`; generability rules in skills | partial (kf_check v3) | PARTIAL | not checked | n/c | P2 | **(a)** · OBS L66, L70 (with H23) · (with H23) | shared `shot_package` + capability registry |
| F18 | Master lock and delivery | *Pro: picture lock; delivery spec.* Wrong version shipped | master_lock, delivery gates | test_review_* (master_lock identity) | COVERED | not checked | n/c | — | — | shared `delivery` |

## Q — sequence level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|---|---|---|
| Q01 | Sequence / strand unit | *Pro: 1st AD breakdown sequence numbering; editor sequences.* No unit between chapter and scene; intercut strands are not tracked | `chapters.txt` only; no `sequence_id` | none | MISSING | not checked | n/c | P2 | **none** · THEORY · beat `strand` (with Q06) | shared `scene` |
| Q02 | Story day / story clock | *Pro: script supervisor story-day breakdown (D1, N1, …).* "Three days later" with the same wardrobe and wounds; time jumps unreadable; farmer: 13 SRT time cues, no field | none (`story_day` 0 hits) | none | MISSING | `StoryTime` per scene: chronological order, transition type, visible time-change marker (`drama/scene_bible.py:120`); `check_temporal` blocks unmarked nonlinear transitions (`continuity.py:215`); no elapsed days for healing / wardrobe (r3) | PARTIAL | P2 (was P1) | **(a)** · THEORY (no healing / day defect logged) · beat `story_day`; drives wardrobe/injury (Q08) and light (Q03) | shared `continuity` |
| Q03 | Time of day per location visit | *Pro: 1st AD breakdown D/N column.* Day/night flips inside a scene; same plate day and night; farmer: 7 of 13 locations seen day and night, `time_of_day_lock` on 0 of 13, 20 flips | IN-FLIGHT: shot `time_of_day`, keyframe key `tod_<v>`, `time_variants`, `<LOC>__<v>_plate.png`, WARN LOCATION_TIME_VARIANT_MISSING | IN-FLIGHT | IN-FLIGHT | `drama/continuity.py:29` `time_of_day` | PARTIAL | P0 | `OBS L71` · `location_graph_v1` — do not duplicate | shared `world` (location graph + traversal) |
| Q04 | Travel between locations | *Pro: unit / location map; floor plan.* A character is in the field, then the shed, with no move shown; farmer: 26 of 69 trips have no travel beat | IN-FLIGHT: `location_graph` edges, director_pass "travel" fill, WARN LOCATION_TRAVEL_NO_EDGE | IN-FLIGHT | IN-FLIGHT | `director_blocking.TravelPath` (`:142`); `world_geography_v2_009.TraversalGeometrySpec` (`:69`, one-scene authority) | PARTIAL | P0 | `OBS L73` · `location_graph_v1` | shared `world` (location graph + traversal) |
| Q05 | Space relations (adjacent, visible from) | *Pro: floor plan; location scout pack.* Windows and doors look onto the wrong place; eyelines across rooms are wrong | IN-FLIGHT: `adjacent`, `visible_from`, `world_pos` | IN-FLIGHT | IN-FLIGHT | `world_geography_v2_009` traversal + wind causality gates | PARTIAL | P1 | `THEORY` · `location_graph_v1` | shared `world` (location graph + traversal) |
| Q06 | Intercut / parallel action | *Pro: script INTERCUT convention; editor cutting notes.* Two strands read as one place; phone calls read as same-room; farmer: 8 parallel/screen beats, 13 A-B-A location patterns | `director_pass._contract_mode` / `_is_remote` (phone, remote, voice); scene range keeps intercut changes inside one scene; r2: conflict: director_pass allows location changes inside one scene id (`director_pass.py:716`) but preprod review raises HARD `LOCATION_JUMP` for it (`preprod_review.py:165`), so an intercut blocks review | test_director_pass_addressee | PARTIAL | not checked | n/c | P1 | **bug** · CODE (director_pass vs preprod review conflict); EXP 13 A-B-A patterns · beat `strand` + intercut rule in blocking (one axis per strand) | shared `scene` |
| Q07 | Montage / time compression | *Pro: script MONTAGE slug.* A montage is shot as dialogue coverage | none | none | MISSING | not checked | n/c | P2 | **none** · THEORY · scene `mode: montage` → no master, insert-heavy | shared `scene` |
| Q08 | Character state across scenes (injury, wet, dirty, wardrobe) | *Pro: costume / makeup continuity sheet.* Wound appears and disappears; dry after the rain; farmer: injury in 22 beats (Andre 4 scenes, Bryce 3), wet/dirty 16, wardrobe change 4 | `take_chaining.continuity_states` carries wet/dirty/injury/held_props per character across shots (regex-derived or explicit `continuity.characters`; wet/dirty reset on a wardrobe change, `take_chaining.py:425-433`), only under `take_chaining_v1` and fed to the video chain; injury never heals (no story clock); keyframe state from `causal_state` is props-first; `wardrobe_by_chapter`; r2: injury survives scene changes; wet/dirty survive when the wardrobe hash is unchanged (`take_chaining.py:420-431`); the gap is *when* a character heals, dries or changes (needs Q02) | test_take_chaining, test_causal_state_v1 | PARTIAL | `drama/continuity.py` generation hand-over; `agentic/lane_autopilot.py:221` compares wet/dirty/injury/held_props | PARTIAL | P1 | **(a)** · OBS L43 · `character_state` ledger keyed by story_day/scene, carried like props | shared `continuity` |
| Q09 | Prop custody across scenes | *Pro: property master prop list; script supervisor continuity log.* Prop held by the wrong person, back after it was destroyed; farmer: PROP_AFTER_REMOVAL 10 (cash removed at B331, "bills" at B415/B417) | `props_ledger.state_tracking` (text per beat); `take_chaining` `held_props` per character; preprod review PROP_AFTER_REMOVAL | test_preprod_review | PARTIAL | not checked | n/c | P1 | **(a)** · OBS PROP_AFTER_REMOVAL 10, STATE_FIRST_AT_CHANGE 3, L44, L50, L75 · `holder` field per state; split "same word, other object" | shared `continuity` |
| Q10 | Knowledge / reveal state (who knows what; audience vs character) | *Pro: writer reveal list; director "who knows what".* Reactions to news the character has not heard; reveals land flat; farmer: 29 knowledge-shift beats | none (`knowledge` 0 directing hits) | none | MISSING | `direction.Reveal` (`:78`), `narrative/narrative.py` Reveal; `POV.audience_knows` / `characters_know` per scene, facts checked by Gate 2 (`direction.py:34`, `:126`) (r3); open: *when* a character learns a fact | PARTIAL | P2 (was P1) | **(a)** · EXP 29 knowledge-shift beats; no defect logged · beat `reveals` + `knows` set per character; reaction fills pick the one who learns | shared `story_facts` |
| Q11 | Relationship and status between characters | *Pro: actor prep: relationships and status.* Staging (height, distance, who sits) contradicts the power balance | none | none | MISSING | not checked | n/c | P2 | **(a)** · THEORY (EXP 25 speaking pairs) · scene `status` note → blocking marks | shared `scene` |
| Q12 | Emotional state carried across scenes | *Pro: actor prep: given circumstances, the moment before.* A character grieving in one scene is neutral in the next | none; video prompt tail is generic | none | MISSING | not checked | n/c | P1 | **(a)** · OBS L28; EXP 105/193 silent cast beats without an expression cue · per-scene `emotion_in`/`emotion_out` per lead (with H16) | shared `scene` |
| Q13 | Setup → payoff legibility | *Pro: script supervisor lined script (plant / payoff).* The payoff refers to something the audience never saw; farmer: MUST_SHOW_UNSHOWN 1 (laptop evidence + sling, best overlap 43 %); scar hidden at B510, paid off B603–605 | `must_show` + preprod review word overlap (~50 %) | MUST_SHOW_UNSHOWN | PARTIAL | `drama/comprehension.py:55` `fact_id`; `Emphasis.fact_id` | PARTIAL | P1 | **(a)** · OBS L04, L53, MUST_SHOW_UNSHOWN 1 · `must_show` with plant/payoff beat ids and a carrier shot id | shared `story_facts` |
| Q14 | Cause → effect chain | *Pro: script supervisor matching action; writer scene outline.* An action with no visible setup or result; farmer: after the pass CHAIN_ACTION_WITHOUT_SETUP 21, _WITHOUT_RESULT 8, CHAIN_SETUP_WITHOUT_ACTION 4 | `director_pass` chain findings; `chain_step` fill needs the drafter (off → 0 fills, 4 rejected); r2 correction: `chain_step` has a deterministic path for a recognised finished action (`director_pass.py:1188-1205`); the drafter is needed only for setup-without-action (the 4 farmer rejects) | director_pass findings (warnings only) | PARTIAL | not checked | n/c | P0 | **(a)** · OBS 33 chain findings open, CAUSAL_NO_OPENING_STATE 14, L75 · deterministic chain_step fill (no LLM) for the common setup/result shapes | shared `scene` |

## S — scene level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|---|---|---|
| S01 | Scene objective and turn | *Pro: actor / director scene breakdown: objective, obstacle, turn.* Coverage and close-ups do not land on the turn; the peak is guessed | none (`scene_goal`/`turn` 0 hits); `director_pass._peak_score` is keyword / short-line based | none | MISSING | `Curve` stores only start / end intensity per character (`direction.py:47`), compared across scene boundaries (`:151`); no mid-scene peak or turn beat; `Emphasis.moment` marks a device moment, not the turn (r3) | PARTIAL | P1 (was P0) | **(a)** · OBS indirect: L01, SINGLES_RUN 11 (coverage not weighted to the turn) · beat-range `scene_turn` beat id (deterministic default = `_peak_score`, override in beats) | shared `scene` |
| S02 | Scene identity across preprod chunks | *Pro: 1st AD breakdown: one scene number per slug.* One scene split in two at a chunk edge: presence, marks and axis reset mid-scene | `preprod.merge_answers` sets `scene_id = f"{chunk_id}::{scene_id}"` (`preprod.py:1331`, `:1350`); `blocking.resolve` resets present/marks per scene; r2: there is no single scene boundary: blocking uses `scene_id` (`blocking.py:70`), the compiler chapter+location (`screenplay_compiler.py:966`), take_chaining also time jumps / transitions (`take_chaining.py:334`) | none | MISSING | not checked | n/c | P0 | **bug** · CODE (every chunked film) · merge adjacent same-location scenes across chunk edges; test with a 2-chunk scene | shared `scene` |
| S03 | Establishing shot | *Pro: shot list: establishing / master.* Audience does not know where they are | director_pass `establish` fill (farmer 17) | test_director_pass | COVERED | not checked | n/c | — | — | shared `scene` |
| S04 | Time / light of the scene | *Pro: 1st AD D/N; gaffer lighting plan.* Night interior lit like noon; farmer: continuity time_of_day None on 107 shots | IN-FLIGHT: compiler shot `time_of_day` from beat field or scene_id token | IN-FLIGHT | IN-FLIGHT | not checked | n/c | P0 | `OBS L71` · `location_graph_v1` | shared `world` (location graph + traversal) |
| S05 | Weather per scene | *Pro: 1st AD breakdown weather / SFX column.* Rain in one shot, dry in the next; farmer: 38 weather beats, continuity weather None on 140 shots | `take_chaining` continuity only; r2: `beat.continuity.weather` overrides inference (`take_chaining.py:327`, `:361`); the preprod chunk schema does not expose it | none before stills | PARTIAL | `drama/scene_bible.py` `check_environment` (rain inside a room) | PARTIAL | P2 (was P1) | **(a)** · EXP 14 weather beats; no defect logged · beat/scene `weather` carried like time of day | shared `world` (location graph + traversal) |
| S06 | Axis / eyeline per scene | *Pro: script supervisor 180° / eyeline notes; floor plan.* Pairs face away from each other; flips across a cut; farmer: PAIR_FACES_AWAY 14 (S207/S227 Andre vs CHAR_DOG, S304 Bryce vs CHAR_STUDENT) | `preprod_axis.axis_block` uses each character's film-wide `axis_gaze`; reverse wide/two still `BLOCKING_REVERSE_UNSUPPORTED` | test_preprod_axis, preflight PAIR_FACES_AWAY | PARTIAL | `drama/axis.py` pair on opposite sides per scene (`for_pair(scene_id, a, b)`) | COVERED | P0 | **(a) + bug** · OBS PAIR_FACES_AWAY 14, L05, L12, L48, L58, L60, L62 · axis per scene from blocking marks (pair sides already come from marks in v2); skip animals (F15) | shared `scene` |
| S07 | Blocking and marks | *Pro: floor plan; blocking rehearsal.* Characters jump places between shots | `blocking` v1/v2: marks, pair sides, reverse plates, `size_drift` | test_blocking_v1/v2, test_director_blocking_v2_003 | COVERED | not checked | n/c | — | `OBS L73` · (farmer lint: SINGLES_RUN 11, MOVE_SHOT_MISSING 6, GROUP_SHOT_MISSING 1) | shared `blocking` |
| S08 | Presence (who is in the scene) | *Pro: breakdown sheet cast column.* Someone vanishes from a wide | `blocking` present list | test_blocking_v1 | COVERED | not checked | n/c | — | `OBS L42, L51 (closed)` · (prompt conflict: H09) | shared `blocking` |
| S09 | Crowd and extras | *Pro: 1st AD background breakdown; extras casting.* Courtroom, fair, classroom with no people, or random faces drifting; farmer: 95 beats with crowd words, no field, only CHAR_STUDENT | none | none | MISSING | not checked | n/c | P2 (was P1) | **(a)** · EXP 37 crowd / extras beats; no crowd defect logged (L61 is cast cap, H08) · scene `extras` (count, look, activity) into plate and keyframe text | shared `cast` |
| S10 | Entrances and exits (side, door) | *Pro: script supervisor exit / entry direction; floor plan.* Character leaves screen-left and enters the next room from screen-left; farmer: 23 entrances, 17 exits, no side field | none (`enter/exit side` 0 hits) | blocking MOVE_SHOT_MISSING | MISSING | `director_blocking` `screen_direction` (`:163`) | PARTIAL | P1 | **(a)** · OBS L73, MOVE_SHOT_MISSING 6 · beat `exit_side`/`enter_side` from blocking marks (with H07) | shared `world` (location graph + traversal) |
| S11 | Coverage plan | *Pro: shot list / coverage plan.* Talking heads with no master; or coverage blind to the turn | director_pass fills (cap `max_fill_ratio=0.25`, `director_pass.py:163`), DIALOGUE_NO_MASTER, TALKING_HEAD | test_director_pass | PARTIAL | `director_blocking.CameraCoveragePlan`; `narrative/director.py` `ShotGraph` minimum shot set | PARTIAL | P1 | **(c)** · OBS L01, SINGLES_RUN 11, GROUP_SHOT_MISSING 1 · coverage weighted to S01 turn (astra r1 #6) | shared `blocking` |
| S12 | Listener / reaction | *Pro: coverage: reaction shots; editor cutting notes.* Long line on the speaker only | director_pass `listener` fill (farmer 5); staging `reaction`; r2: the listener fill triggers on a run of same-speaker lines and inserts a silent beat before the line (`director_pass.py:1142`, `:1164`); no decision on which words play over the listener's face | test_director_pass, test_kf_staging | PARTIAL | not checked | n/c | P1 | **(a)** · OBS L28, L74; director_pass listener fills 5 · listener fill uses the listener's reaction rules (P05) as `visible_behavior` instead of the stock line | shared `blocking` |
| S13 | Addressee per line | *Pro: director blocking; actor prep (who is addressed).* Who is talking to whom is unreadable; wrong person reacts; farmer: 42 of 98 dialogue beats with ≥ 2 present and no addressee | director_pass contract string; `addressee`/`listener_side` 0 hits in `screenplay_compiler`; r2: the preprod route has `addressee` in the chunk schema (`preprod.py:400`) and defaults it to the first other person present (`preprod.py:1394`), writing the listener into `gaze` / OTS foreground; the authored-beats route (farmer) gets none. Residual risk: wrong pick when several listeners are plausible | none | PARTIAL | `production/interaction.py` `generations[].addressees` (`:10`), `drama/preflight.py` (opt-in) | COVERED | P1 | **(a)** · OBS 42/98 farmer lines without addressee, L24, L74 · beat `addressee` (default: other present lead in a pair) → prompt gaze line + reverse pairing | shared `blocking` |
| S14 | Ambience bed per scene | *Pro: scene sound plan; spotting session.* Room sound jumps at every cut | `cinema_audio_engine.build_scene_ambience_track`; r2: contiguous segments with the same location id are merged (`cinema_audio_engine.py:468`), so two scenes in one place share one bed | post tests | PARTIAL | not checked | n/c | P2 | **(a)** · OBS L10 (closed by cinema_audio_engine) · — | shared `sound` (post) |
| S15 | Off-screen sound and sound cues | *Pro: spotting session; foley cue sheet.* A door slam in the SRT never happens; foley not on the action | `sound_cues` built in `preprod.merge_answers` (`preprod.py:1367`), 0 hits in compiler / assembler; foley evenly spaced (`detect_foley_events`) | none | PARTIAL | not checked | n/c | P2 (was P1) | **(a)** · THEORY now (L10 "no ambience / Foley" answered by the 4-layer mix; no farmer count of a cue lost or misplaced) · carry `sound_cues` to shots; place foley at the action phase | shared `sound` (post) |
| S16 | Music spotting | *Pro: music spotting session.* Music enters/leaves at random | `resolve_music_policy` (film-wide on/off) | test_post_defects_2611 | PARTIAL | not checked | n/c | P2 | **none** · THEORY · per-scene `music_in`/`music_out` | shared `treatment` |
| S17 | Background action / depth | *Pro: 1st AD background action.* Empty, staged-looking frames | none (`foreground_element` 0 of 353); r2: an authored `OTS_FOREGROUND` listener produces an out-of-focus shoulder in still and video prompts (`preprod.py:1413`, `keyframe_composer.py:841`); farmer 0 = authored route unused; background crowd action is still missing | none | PARTIAL | not checked | n/c | P2 | **(a)** · THEORY · scene `background_action` into plate/keyframe | shared `blocking` |
| S18 | Transition placement | *Pro: editor cutting notes; script transitions.* Fades in mid-scene, hard cuts on time jumps; farmer: 330 cut, 22 fade, 1 fade_in | compiler `transition_in`; `transition_out` pass-through; `master_assembler._wants_fade_in`, `_render_dissolve_runs` | master tests | PARTIAL | `direction.Transition` in / out required per scene (`direction.py:74`); edit compares them at each scene boundary and emits `DIRECTION_TRANSITION_MISMATCH` (`edit.py:1103`; `tests/test_foley_and_triage.py:81`) (r3); open: choosing a transition for a time jump | COVERED | P2 | **(a)** · THEORY · rule: time jump (Q02) → dissolve/fade; same scene → cut | shared `edit` (post) |
| S19 | Phone / remote channel | *Pro: script INTERCUT — PHONE convention.* Caller staged in the same room | `director_pass._contract_mode`, `_is_remote`; farmer 8 phone/off-screen beats | test_director_pass_addressee | PARTIAL | not checked | n/c | P2 (was P1) | **(a)** · EXP 8 phone beats; no defect logged · remote speaker → own location + intercut (with Q06) | shared `scene` |
| S20 | Scene pacing target | *Pro: treatment cut rhythm; editor pacing.* Scenes all run at the same rate | none (`pacing` 0 hits) | none | MISSING | `direction.Pacing.target_avg_shot_s`, read by `production/edit.py:982` | COVERED | P2 (was P1) | **none** · THEORY (duration defects belong to H22) · scene `target_avg_shot_s` from intensity (F03) | shared `treatment` |
| S21 | Fights and stunts | *Pro: stunt coordinator fight breakdown.* Fight beats sent as one clip; unreadable action; farmer: 23 fight beats | `causal_state.beat_generability` (rates risk); r2 correction: risk is computed by preprod `rate_shot` (`preprod.py:1583`), restaged in `finish`, RED left open = `RED_SHOT_OPEN` (`preprod_review.py:249`); `beat_generability` only copies/raises it | generability rating | PARTIAL | not checked | n/c | P2 (was P1) | **(b)** · THEORY (no fight defect logged) · fight breakdown rule: one blow per shot, reaction cut | shared `scene` |
| S22 | Vehicles and animals as continuity objects | *Pro: 1st AD breakdown: picture vehicles, animals / wrangler.* Car colour / dog breed drifts | animals as characters (`CHAR_DOG`); no `vehicle_id` | face gate (humans) | PARTIAL | not checked | n/c | P2 | **(a)** · EXP 8 animal, 16 vehicle beats · props_ledger kind `vehicle`/`animal` with `look_verbatim` | shared `cast` |

## H — shot level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|---|---|---|
| H01 | Shot size | *Pro: shot list (size).* Wrong emphasis | director_pass sizes (farmer: ECU 2, CU 41, MCU 62, MS 87, OTS 19, TWO 24, MWS 18, WS 97, EWS 1, INSERT 2) | test_director_pass, preflight CU runs | COVERED | `production/camera.py:80` `CameraSetup.size` + `camera_issues` | COVERED | — | `OBS L01 (closed)` · — | shared `shot_package` |
| H02 | Lens | *Pro: shot list (lens).* Perspective inconsistent | `director_pass` `lens_mm = FRAMING_LENS[framing]` (`director_pass.py:865`) | — | COVERED | `CameraSetup` lens intent | COVERED | — | — | shared `shot_package` |
| H03 | Camera angle / height | *Pro: shot list; storyboard.* Status and POV not expressed | beat `camera_angle` read by compiler (`screenplay_compiler.py:899`); preprod chunk schema does not write it; r2 correction: the preprod chunk schema does expose `camera_angle` (`preprod.py:395`) and merge keeps it | none | PARTIAL | `CameraSetup` angle, height | COVERED | P2 | **none** · THEORY · grammar table (F06) | shared `shot_package` |
| H04 | Camera movement | *Pro: shot list; DP.* All static: the film looks like a slideshow; farmer: 353/353 static, `allow_camera_motion` False on all | beat `camera_motion` else "static"; dialogue forces static unless `force_native_camera_motion`; not in the preprod chunk schema; r2: post adds motion (`master_assembler.py:406`, `:1242`: push-in at climax, drifts on wides, handheld on two-shots); farmer 353/353 static = native camera only | none | MISSING | `CameraSetup` movement | COVERED | P1 | **(a)** · OBS L06, L13 · grammar table: motivated moves on establishing, travel, climax; static on dialogue | shared `shot_package` |
| H05 | Shot intent (what the viewer learns) | *Pro: storyboard / shot list purpose column.* Beautiful frames that say nothing | staging `purpose` (cutaways only); director_pass fill reason | staging_review | PARTIAL | not checked | n/c | P1 | **(a)** · OBS L28 (stock action where no intent) · every shot carries `intent` (source line, fill reason or turn) | shared `shot_package` |
| H06 | Eyeline / gaze per shot | *Pro: script supervisor eyeline notes.* Characters look past each other | character `axis_gaze`; beat `gaze` (farmer: 0 filled); `framing_gate` LEAD_LOOK_HEAD_DOWN | preflight AXIS_JUMP_180, test_framing_gate | PARTIAL | not checked | n/c | P1 | **(a)** · OBS L05, L24, L40, L58 · gaze from S13 addressee + blocking side | shared `blocking` |
| H07 | Screen direction of movement | *Pro: script supervisor screen-direction log.* Walks reverse direction across cuts | none | none | MISSING | `director_blocking` `screen_direction` | PARTIAL | P1 | **(a)** · OBS L05, L73, MOVE_SHOT_MISSING 6 · blocking travel direction (with S10, Q04) | shared `world` (location graph + traversal) |
| H08 | Cast cap per shot | *Pro: none in live action; AI reason: identity limit per frame.* Too many faces for the model | compiler cast cap; r2: the 3-person warning skips wides (`preprod_review.py:45`, `:153`) and blocking appends the rest of the scene cast to a wide's in-frame list with no cap (`blocking.py:258`, `:299`) | preflight | PARTIAL | not checked | n/c | P1 | **(c)** · OBS L54, L61 · WARN naming dropped cast when a wide exceeds the routed model cap | shared `shot_package` carries the intended in-frame cast; the cast cap is per (provider, model) in the capability registry (r3) |
| H09 | One in-frame list for still, video and QC | *Pro: shot list "in frame" column; storyboard.* Listener pushed out of frame by the prompt while blocking puts two in frame (astra r1: S523/S515/S612 in farmer25_s2) | compiler emits "Only this character in frame" (`screenplay_compiler.py:1000`, `:1103`) independent of `blocking.in_frame`; r2 narrowing: blocking overrides the clause for multi-person wides and some medium/two-shots (`blocking.py:299-320`); the conflict is in the fallback tiers | none | MISSING | not checked | n/c | P0 | **bug** · CODE (every shot without blocking match) · compiler reads `blocking.in_frame`; test: two in frame → no solo clause | shared `blocking` |
| H10 | Opening state (first frame) | *Pro: script supervisor matching (first position).* Hands already on the prop; wrong pose; farmer: CAUSAL_NO_OPENING_STATE 14 | beat `opening_state` | compile warning | COVERED | not checked | n/c | — | `OBS L29 (closed)` · — | shared `continuity` |
| H11 | One principal action / dependent actions | *Pro: storyboard: one panel, one action.* Two-step action in one clip fails | `causal_state.dependent_actions`, `multi_action_warning`; r2: `multi_action_warning` counts contact verbs only; two ordered state changes (`changes_object`) do not count, and it warns, it does not split (`causal_state.py:233`, `:249`, `:261`) | test_causal_state_v1 | PARTIAL | not checked | n/c | P1 | **(c)** · OBS L21, L27, L75 · `multi_action_warning` also counts ordered state changes (existing WARN) | shared `continuity` |
| H12 | State entering the shot (per attribute) | *Pro: script supervisor continuity log (state at start of setup).* An entity named in `opening_state` loses every other carried state (e.g. "holding the jar" drops "jar cracked") | `causal_state.keyframe_state_text` skips the whole entity when `mentions(opening_state, ent)` (`causal_state.py:170`) | test_causal_state_v1 (no per-attribute case) | PARTIAL | not checked | n/c | P0 | **bug** · CODE; OBS L75, CAUSAL_NO_OPENING_STATE 14 · per-attribute merge: opening_state wins only on the attributes it names | shared `continuity` |
| H13 | Continuity facts on the shot | *Pro: script supervisor continuity log.* Time/weather unset → model picks | `take_chaining.continuity_states`; farmer: time_of_day None 107, weather None 140 | test_take_chaining | PARTIAL | not checked | n/c | P1 | **(a)** · OBS L71 (via Q03) · fed by Q03 (IN-FLIGHT) and S05 | shared `continuity` |
| H14 | Lead face visible | *Pro: none in live action; AI reason: identity check needs a face.* Back of head on the key line | `framing_gate.lead_face_required`, `kf_staging.lead_face_findings` | test_framing_gate, test_kf_staging | COVERED | not checked | n/c | — | `OBS L67, L69` · (LEAD_FACE_UNVERIFIABLE 58 before stills is expected) | shared `shot_package` |
| H15 | Opening-state cast check | *Pro: breakdown sheet cast column.* False HARD errors block review; farmer: OPENING_STATE_UNLISTED_CHAR 25, possessive "Bryce's" matches CHAR_STUDENT "Bryce's student" (B106, B323) | preprod review name match | preprod review HARD | PARTIAL | not checked | n/c | P1 | **bug** · CODE; OBS OPENING_STATE_UNLISTED_CHAR 25 · match whole names, not possessive substrings; test case | shared `continuity` |
| H16 | Performance direction | *Pro: director notes to actors (playable action).* Generic "lingering gaze"; same face for grief and relief | video prompt tail is generic; r2: `subtext` is in the chunk schema (`preprod.py:404`) and reaches native dialogue delivery (`screenplay_compiler.py:1039`); silent beats get no performance direction | none | PARTIAL | `drama/choreography.py:32` `PerformanceCue` (emotion, visible behaviour, intensity, prohibited misreading), validated in preflight (`:114`), rendered by `drama/prompt.py:196`; tests `tests/test_drama_choreography.py:127` (r3) | COVERED | P1 | **(a)** · OBS L23, L28, L29; EXP 105/193 silent cast beats without a cue · beat `performance` (one observable behaviour) from Q12 | shared `shot_package` |
| H17 | Dialogue capacity | *Pro: script timing.* Line longer than the shot | `dialogue_timing`, DIALOGUE_OVER_CAPACITY | preflight warning | COVERED | not checked | n/c | — | — | shared `shot_package` |
| H18 | Dialogue route per shot | *Pro: production sound plan: sync / wild / ADR.* Lip-sync where none was needed | native clip audio; listener/OTS fills | `speaker_lip` QC (WARNING) | PARTIAL | `production/generate.py:294` `audio_mode` NATIVE_DIALOGUE/AMBIENT/SILENT | PARTIAL | P1 | **(a)** · OBS L14, L23 · shot `dialogue_route` (A/N) set at compile | shared `shot_package` + capability registry |
| H19 | Silent mouth for non-speakers | *Pro: none in live action; AI reason: model animates every mouth.* Listener mouths along | `speaker_lip` (`src/studio_face/speaker_lip.py`) after the take | QC WARNING | PARTIAL | not checked | n/c | P1 | **(a)** · OBS L14 · prompt clause per non-speaker in frame (with H09) | shared `blocking` |
| H20 | Foreground / depth layering | *Pro: DP composition; storyboard.* Flat frames | none (`foreground_element` 0); r2: OTS foreground shoulder implemented (see S17); other foreground layers missing | none | PARTIAL | not checked | n/c | P2 | **none** · THEORY · (with S17) | shared `blocking` |
| H21 | Inserts | *Pro: shot list inserts; property master.* Story prop never seen | staging `source_action`, director_pass `prop_insert`; r2: a director `prop_insert` asks for the prop at rest with no hands (`director_pass.py:1351`) but the keyframe says "before any contact" and the video compiler lets a hand settle (`keyframe_composer.py:777`, `screenplay_compiler.py:1135`), so an untouched-evidence insert can show handling | staging_review | PARTIAL | not checked | n/c | P1 | **bug** · CODE (prop_insert vs keyframe vs video text); OBS L15, L75 · one insert wording shared by keyframe and video (prop at rest, no hand) | shared `shot_package` |
| H22 | Shot duration | *Pro: editor timing; script timing.* 5 s or 10 s only; held shots too long, short lines in long windows; farmer: 255 × 5 s, 98 × 10 s, SHORT_LINE_LONG_WINDOW 12 | `SHOT_DURATIONS_S = (5.0, 10.0)` (`screenplay_compiler.py:162`); model allows 3–15 s | compile warning | PARTIAL | `providers/registry/flow.json` 3-15 s; `ShotDecl` duration | COVERED | P1 | **(a)** · OBS SHORT_LINE_LONG_WINDOW 12, L20, L28 · duration from content (line length, action) within the model range | shared `shot_package` + capability registry |
| H23 | Readable text and screens | *Pro: graphics / props department; clearance.* Garbled screens and documents carry plot | generability rules; `meaning_guard` | kf_check v3 (partial) | PARTIAL | not checked | n/c | P1 | **(a) + (b)** · OBS L66, L70 · text carried by subtitle/insert card, screen shot from behind | shared `shot_package` |
| H24 | Lighting motivation | *Pro: gaffer / DP lighting plan.* Light source contradicts time of day | `visual_style` only; r2: beat lighting override enters the prompt (`screenplay_compiler.py:921`) and lighting mood drives exposure in the master (`master_assembler.py:1232`) | none | PARTIAL | `camera.LightingPlan` (key, quality, motivation, practicals) | COVERED | P1 | **(a)** · OBS L68, L71 · follows Q03 (IN-FLIGHT) | shared `world` (location graph + traversal) |
| H25 | Generability rating | *Pro: producer risk / difficulty rating in the breakdown.* RED beats sent | `causal_state.beat_generability`; r2 correction: the rater is `preprod.rate_shot` (`preprod.py:1583`) + `RED_SHOT_OPEN` (`preprod_review.py:249`); `causal_state.beat_generability` copies and can raise GREEN to AMBER (`causal_state.py:273`) | test_causal_state_v1 | COVERED | `drama/generability.py` `rate_shot(decl, provider, model)`; `generate` rates the routed model (`generate.py:445`) but Gate 3 calls `generability_issues(decl)` with the Flow default (`plan.py:591`) (r3) | PARTIAL | — | — | shared `shot_package` + capability registry |
| H26 | Whose action the audience watches on a silent beat | *Pro: storyboard / shot list subject column.* Reordering the cast list makes a bystander the video subject while the action text describes the performer | compiler takes the first of `characters_present` as primary on an unstaged silent beat (`screenplay_compiler.py:403`, `:816`) (r2) | none | MISSING | n/c | n/c | P1 | **bug** · CODE (first of `characters_present` becomes the subject) · `performer` / subject id on the beat; default = actor named in `action_summary` | shared `shot_package` |
| H27 | Which physical actions must survive restaging | *Pro: script supervisor story points.* A RED `source_action` becomes `omit` or a face + off-screen sound; if *who did it* is the point, the story fact is lost | preprod restage cycle (`preprod.py:1685`, `:1694`, `:1725`) (r2) | none | MISSING | n/c | n/c | P2 (was P1) | **(a)** · THEORY (no lost-actor fact logged) · beat flag `must_see_actor`; restage keeps the actor visible (wider frame) instead of omit | shared `scene` |

## C — cut level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|---|---|---|
| C01 | Shot order | *Pro: editor EDL.* Story out of order | manifest order from beats | srt-audit, preflight | COVERED | not checked | n/c | — | — | shared `edit` (post) |
| C02 | Jump cuts (< 30°) | *Pro: editor 30° rule.* Jarring cuts | preflight jump-cut check; r2: the check compares angle and framing labels for exact equality and skips multi-person shots (`screenplay_compiler.py:1525-1533`): `5°` vs `10°` passes | preflight | PARTIAL | not checked | n/c | P2 | **none** · THEORY (preflight already warns) · — | shared `edit` (post) |
| C03 | Transition rendering | *Pro: editor EDL transitions.* Fade/dissolve asked, hard cut rendered | `_wants_fade_in` (fade, dissolve), `_render_dissolve_runs` | master tests | COVERED | not checked | n/c | — | — | shared `edit` (post) |
| C04 | J / L cuts | *Pro: dialogue editor J / L cuts.* Dialogue jumps at every cut | `build_dialogue_stem_with_jl_cuts`, lead capped at `0.26 * sr` (`cinema_audio_engine.py:1044`) | none | PARTIAL | not checked | n/c | P2 | **none** · THEORY · per-boundary lead/trail from the next speaker | shared `edit` (post) |
| C05 | Match cuts / action overlap | *Pro: editor cutting on action; script supervisor matching action.* Action restarts or skips at a cut | none (`match_cut` 0 hits) | none | MISSING | `drama/choreography.py:23` `Phase` (action once, trailing HOLD flagged) | PARTIAL | P2 (was P1) | **(a)** · THEORY · shot `action_phase` in/out + edit handles | shared `edit` (post) |
| C06 | Trim by comprehension | *Pro: editor cutting notes.* Trim keeps the line, drops the reaction that sells it | trim follows line length | none | PARTIAL | `production/edit.py` pacing | PARTIAL | P1 | **(a)** · OBS L07, L19, L23 · trim window keeps reaction tail on turn beats | shared `edit` (post) |
| C07 | Subtitle timing | *Pro: delivery spec: timed text.* Subs off the speaking shot | adapted SRT (farmer 259 cues); r2: the compile-time adapted SRT keeps source timestamps (`srt_export.py:95`), which drift past the speaking shot after compression; the master SRT uses the edited timeline (`master_assembler.py:1645`): two subtitle paths | srt-audit | PARTIAL | not checked | n/c | P1 | **bug** · CODE (two subtitle paths, compile SRT keeps source times) · delivered SRT always from the edited timeline | shared `delivery` |
| C08 | Size progression | *Pro: editor / treatment size progression.* Wide→CU jumps with no step; size drift on the same pair | `blocking.size_drift`, BLOCKING_SIZE_DRIFT | test_blocking_v2 | PARTIAL | `narrative/director.py:25` `CameraContinuityState` | PARTIAL | P2 | **none** · THEORY · scene-level size curve (with S01) | shared `edit` (post) |
| C09 | Loudness / mix order | *Pro: re-recording mixer mix order.* Uneven mix | stems, `resolve_loudness_target` | delivery gates | COVERED | not checked | n/c | — | `OBS L72 (closed)` · — | shared `sound` (post) |
| C10 | Adjacent-take compatibility | *Pro: editor assembly; script supervisor matching.* Each take best alone, the pair does not cut (eyeline, energy) | `film_qc_engine.select_best_candidate` judges one shot_spec | none | MISSING | not checked | n/c | P1 | **(b)** · OBS L02, L11, L73 · scene-row contact sheet of kept takes in story order (muse-director stage 5 "scene geography") | shared `edit` (post) |
| C11 | Whole-scene review after rough cut | *Pro: editor rough-cut screening; director cut review.* Every shot passes, the scene does not read | none | none | MISSING | not checked | n/c | P1 | **(b)** · OBS L08, L73 · per-scene contact row + review step before master | shared `edit` (post) |
| C12 | Stale direction on resume | *Pro: script revision pages (revised colours).* A blocking/bible edit reuses old director fills | `director_wiring.read_directed` fresh = same source beats hash only (`director_wiring.py:174`) | none | PARTIAL | not checked | n/c | P1 | **bug** · CODE; OBS L45 · hash bible + blocking inputs too | route-specific today (`director_wiring`); shared once direction is shared |
| C13 | Deliberate continuity exception | *Pro: script supervisor note: intentional mismatch.* A wanted change (torn sleeve) is "fixed" back by a gate | none (`continuity_exception` 0) | none | MISSING | not checked | n/c | P2 | **none** · THEORY · beat `continuity_exception` with reason | shared `continuity` |
| C14 | Absence as a decision (empty chair, hidden scar) | *Pro: director choice; merged into F04 / Q13 motifs.* The thing the audience must notice missing is not framed | none | none | MISSING | not checked | n/c | P2 | **none** · THEORY · `must_show` kind `absence` | shared `story_facts` |
| C15 | Sound captions / audio description | *Pro: delivery spec: SDH captions / audio description.* Accessibility deliverable missing | none | none | MISSING | not checked | n/c | P2 | **none** · THEORY (no platform asks yet) · delivery kit | shared `sound` (post) |
| C16 | When a character may be identified on screen (name super) | *Pro: titles list (lower thirds).* A disguised character is named before the reveal, or the name lands on a face-free shot | master burns name + role into the first eligible primary shot (`master_assembler.py:1247-1263`) (r2) | none | PARTIAL | n/c | n/c | P2 (was P1) | **(a)** · THEORY (no disguised character in farmer) · `name_super_beat` per character (or `none`), checked against reveals (Q10) | shared `edit` |

## P — persona (per character)

Kept minimal on purpose (Owner 2026-11-26): 4–6 trait lines, speech style, how emotion shows or is hidden, 2–3
reaction rules, one locked voice, arc. No psychology engine, no per-emotion matrix. Rows marked → are covered by the
row they point to and are not counted again.

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|---|---|---|
| P01 | Character traits: 4–6 lines (temperament, physicality, gait, mannerisms, tells) | *Pro: character bible; actor prep (given circumstances).* Every character plays the same neutral default; reactions are stock | none: bible schema has no trait field (`preprod.py:335-360`); farmer 0/13 characters with any trait field | none | MISSING | `production/story.py:50` `StoryCharacter` want / need / flaw, validated (`story.py:157`) but never read by a prompt builder | PARTIAL | P1 | **(a)** · OBS L28; EXP 193 silent cast beats · bible `traits` (4–6 short observable lines) appended to the character line when the character is in frame | shared story bible (U8) |
| P02 | Want / need and arc | *Pro: actor prep (objective, super-objective); treatment arc.* Performance does not change across the film | none | none | MISSING | `StoryCharacter` want / need / `arc_change` / `change_scene_id`; protagonist must have an arc (`story.py:157`); not consumed | PARTIAL | P2 | **(a)** · THEORY · one `arc` line per lead (start → turn scene → end); feeds Q12 `emotion_in`/`emotion_out` defaults | shared story bible (U8) |
| P03 | Speech style (vocabulary, dialect, sentence length, what the character never says) | *Pro: character bible voice section; dialect coach notes.* A tightened or split line sounds like another person | none; lines are source text (SRT / authored beats), only split or tightened in lanes | none | MISSING | n/c | n/c | P2 | **(b)** · THEORY (lines are not generated) · checklist line on every split / tightened line: keeps the speaker's words and register | review checklist |
| P04 | How emotion shows or is hidden (expression range) | *Pro: director notes to actors (playable actions); actor prep.* Faces show the generic emotion the narration names, or nothing | beat `performance` / staging `visible_behavior` per beat only (H16); farmer 105 of 193 silent cast beats carry no expression cue; 10 narration beats name an emotion | none | MISSING | `drama/choreography.py:32` `PerformanceCue` per shot (emotion, visible behaviour, prohibited misreading) | PARTIAL | P1 | **(a)** · OBS L23, L28, L29; EXP 105 · one bible line per character (e.g. "anger: goes still, jaw tight, never shouts") used to fill H16 when the beat names an emotion but no behaviour | shared story bible (U8) → shot package performance |
| P05 | Reaction rules (2–3 per character) | *Pro: actor prep (listening); editor reaction cutting.* Listener shots get "a restrained reaction" whoever the listener is | staging `reaction` default "silently takes in the line with a restrained reaction"; director_pass listener fill (farmer 5) | none | MISSING | n/c | n/c | P1 | **(a)** · OBS L28, L74; EXP 98 lines with a listener present · bible `reaction_rules` (2–3) become the default `visible_behavior` of reaction / listener shots | shared story bible (U8) |
| P06 | One locked voice per character | *Pro: voice bible; casting.* → F12 | → F12 | → F12 | → F12 | → F12 | → F12 | → F12 | → F12 | → F12 |
| P07 | Relationship matrix and status shifts | *Pro: actor prep: relationships, status.* → Q11 | → Q11 | → Q11 | → Q11 | → Q11 | → Q11 | → Q11 | → Q11 | → Q11 |
| P08 | Age / body / injury / wardrobe continuity | *Pro: costume and makeup continuity sheets.* → Q08 (state), F11 (identity) | → Q08 / F11; farmer `wardrobe_by_chapter` 4/13 characters | → Q08 | → Q08 | → Q08 | → Q08 | → Q08 | → Q08 | → Q08 |
| P09 | Out-of-character check | *Pro: director / script supervisor review ("would she do that?").* A take acts against the character | none | none | MISSING | n/c | n/c | P2 | **(b)** · THEORY · one line in the PERFORMANCE item of `film-creative-review`: the take matches P01 / P04 / P05 | review checklist |

## W — world entities

Each entity type gets the lightest home: an existing row where one exists, a field otherwise. No new world model.

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|---|---|---|
| W01 | Locations (look, geography, time variants) | *Pro: production designer location list; scout pack; floor plan.* → F13, Q03–Q05, S04 | `location_graph_v1` (in flight); farmer 13 locations, 0 with `time_of_day_lock`, 13 with `ambient_sound` | → Q03 | → Q03 (IN-FLIGHT) | → Q04 | → Q04 | → Q03 | → Q03 | → Q03 |
| W02 | Prop description: owner, scale, look, sound | *Pro: property master prop list; hero-prop photos.* A prop renders unlike the script or in the wrong hands | `props_ledger` id / name / description / keywords / `state_tracking` (farmer 16 props, ~106 state changes); no holder, size or sound | preprod review `PROP_AFTER_REMOVAL` | PARTIAL | `drama/continuity.py:26` props per scene | PARTIAL | P1 | **(a)** · OBS L15, L44, L50, PROP_AFTER_REMOVAL 10 · `holder` per state (Q09) and size words in `description`; prop sound → S15 foley. No affordance model | shared story bible (U8) |
| W03 | Event timeline, cause → effect | *Pro: script supervisor timeline; writer scene outline.* → Q14, Q02 | → Q14 | → Q14 | → Q14 | → Q14 | → Q14 | → Q14 | → Q14 | → Q14 |
| W04 | Off-screen events and who witnessed them | *Pro: writer backstory / reveal list.* An event told in narration has no carrier; a character reacts to news they did not see | narration only; `story_fact_audit` lists facts without a carrier; farmer 18 off-screen / past-event narration beats | `story_fact_audit` (advisory) | PARTIAL | `narrative/narrative.py` `StoryEvent` (who, what changes), used only by `e2e.py` | PARTIAL | P2 | **(a)** · EXP 18; no defect logged · carry through F10 (fact carrier) and Q10 (`reveals`); no new event model | shared story bible (U8) |
| W05 | Animals and vehicles | *Pro: 1st AD breakdown animal / picture-vehicle columns.* → F15 (kind), S22 (continuity) | `framing_gate.is_animal`; farmer 8 animal, 16 vehicle beats | → F15 | → F15 | → F15 | → F15 | → F15 | → F15 | → F15 |
| W06 | Weather and nature | *Pro: 1st AD weather / SFX column.* → S05 | farmer 14 weather beats | → S05 | → S05 | → S05 | → S05 | → S05 | → S05 | → S05 |
| W07 | Crowds, extras, social norms | *Pro: 1st AD background breakdown.* → S09, S17 | farmer 37 crowd / extras beats | → S09 | → S09 | → S09 | → S09 | → S09 | → S09 | → S09 |
| W08 | Culture / era / place authenticity (US rural Georgia: signage, food, speech, court procedure) | *Pro: production designer research pack; technical / legal advisor on courtroom scenes.* A Georgia courtroom or store reads generic or wrong | none: no setting / era field (F14 `world_rules` could carry one line but is dropped on the fast route); farmer 33 legal-procedure beats | none | MISSING | n/c | n/c | P2 | **(a) + (b)** · THEORY (no take reviewed against procedure yet); EXP 33 · one `world_rules.setting` line (place, era, court system) in every plate / keyframe prompt (after F14) + one creative-review checklist line (signage, court procedure, period details) | shared story bible (U8) |
| W09 | Money, numbers, documents | *Pro: script supervisor story points; graphics department hero documents.* → F10, H23 | farmer 23 money / number and 26 document beats; `story_fact_audit` 117/198 facts without carrier | → F10 | → F10 | → F10 | → F10 | → F10 | → F10 | → F10 |

## Counts per level

Muse (after the P / W pass, 106 counted rows: 97 + 6 P + 3 W; 9 pointer rows marked → are not counted):

| level | COVERED | PARTIAL | MISSING | IN-FLIGHT | total |
|---|---|---|---|---|---|
| F | 6 | 9 | 3 | 0 | 18 |
| Q | 0 | 5 | 6 | 3 | 14 |
| S | 3 | 13 | 5 | 1 | 22 |
| H | 6 | 16 | 5 | 0 | 27 |
| C | 3 | 7 | 6 | 0 | 16 |
| P | 0 | 0 | 6 | 0 | 6 |
| W | 0 | 2 | 1 | 0 | 3 |
| **all** | **18** | **52** | **32** | **4** | **106** |

Round 2 moved 7 COVERED rows to PARTIAL (H08, H11, H21, S12, S14, C02, C07), 4 MISSING rows to PARTIAL (S13, S17,
H20, F05) and H16 from MISSING to PARTIAL, and added H26, H27 (MISSING) and C16 (PARTIAL).

AFP/Flow column (evidence of duplication, not a full audit; the 97 F–C rows, P / W not recounted here):

| level | COVERED | PARTIAL | MISSING | n/c | total |
|---|---|---|---|---|---|
| F | 2 | 4 | 2 | 10 | 18 |
| Q | 0 | 7 | 0 | 7 | 14 |
| S | 4 | 4 | 0 | 14 | 22 |
| H | 7 | 3 | 0 | 17 | 27 |
| C | 0 | 3 | 0 | 13 | 16 |
| **all** | **13** | **21** | **2** | **61** | **97** |

Round 3 moved AFP F16, S18, H16 PARTIAL → COVERED, H25 COVERED → PARTIAL and Q02 MISSING → PARTIAL.

36 rows have a checked AFP counterpart; in 22 of them the decision is encoded in both stacks (COVERED or PARTIAL on
each side): that is the duplication batch U removes. AFP is ahead of Muse on treatment (F03, F16), per-scene axis
(S06), addressee (S13), story clock (Q02), performance cues (H16) and provider-aware duration (H22); traversal (Q04/Q05) exists in AFP while Muse's is in flight.

P0 rows (9): F14, Q03*, Q04*, Q14, S02, S04*, S06, H09, H12 (* IN-FLIGHT). Round 2 lowered S13 and Q08 to P1; the
proportion pass lowered S01 to P1 (its farmer evidence is indirect).

Priorities after the P / W and proportion pass (106 counted rows): P0 9, P1 42, P2 37, COVERED 18.

## Proportion pass (Owner 2026-11-26: professional practice, no over-engineering)

Every row now names its crew counterpart, its evidence and the lightest fix. On the 84 MISSING / PARTIAL rows:

| evidence | rows | | fix level | rows |
|---|---|---|---|---|
| OBS (lesson or farmer gate finding) | 40 | | (a) field into the prompt | 49 (+2 with (b), +1 with a bug fix) |
| CODE (deterministic bug) | 10 | | (b) review checklist line | 5 |
| EXP (exposure only) | 6 | | (c) WARN in an existing gate | 5 |
| THEORY | 28 | | bug fix in place | 10 |
| | | | none (keep as is) | 12 |
| | | | (d) new module / gate | **0** |

- 13 rows lowered by the rule (EXP / THEORY only → P2, fix (a) or none): F12, Q02, Q10, S05, S09, S15, S19, S20,
  S21, H27, C05, C16 from P1, S01 from P0 to P1 (indirect OBS). S15's lesson (L10, no ambience / Foley) is answered
  by the 4-layer mix; no farmer count shows a cue lost or misplaced, so it is THEORY now.
- No row needs a new module or gate. The one new concept per entity is a bible field: P01 `traits`, P04 emotion
  line, P05 `reaction_rules`, W02 `holder`, W08 `world_rules.setting`.
- Persona (6 counted rows) is all MISSING in Muse: farmer has 0 / 13 characters with any trait field. Only P01, P04
  and P05 are P1, because they act on observed defects (L23, L28, L29, L74) and on the 105 of 193 silent cast beats
  that carry no expression cue. Arc, speech style and the out-of-character check are P2.
- World (3 counted rows): W02 props is P1 (PROP_AFTER_REMOVAL 10, L15, L44, L50); off-screen events (W04) and
  culture / court authenticity (W08) are P2 until a reviewed take shows the defect. Six entity types point to rows
  that already exist (locations, timeline, animals / vehicles, weather, crowds, money / documents).

Self-review (astra capped at 3 rounds): checked against `film-craft` `director-thinking.md` and `consistency.md`
(intent / state-in / reference anchors → H05, H12, F11), `film-sound-design` §1 voice bible (one locked voice +
reference take → F12 / P06; route N, so no TTS row), and `film-treatment` steps 1–6 (value, curve, motifs, colour,
grammar, sound motif → F01–F07). Every treatment step and voice-bible field has a row; nothing in the P / W pass asks
for a field those references do not name, except W08 (a setting line, AI-specific: the generator has no local
knowledge of Georgia procedure unless told).

## Top 10 gaps (excluding IN-FLIGHT)

1. **H09** (P0) the fallback "Only this character in frame" clause disagrees with `blocking.in_frame` — still,
   video and QC disagree.
2. **S02** (P0) a scene is split at every preprod chunk edge, and three subsystems use three scene boundaries.
3. **F14** (P0) `build_story_bible` drops authored `world_rules` flags and content rules on the fast route.
4. **S01** (P1, was P0) no scene objective/turn — coverage and climax are guessed from keywords; one field (a).
5. **H12** (P0) per-attribute state merge — `opening_state` erases carried state of the same entity.
6. **S06** (P0) axis is per character film-wide; animals/extras enter pair checks (14 PAIR_FACES_AWAY).
7. **Q14** (P0) cause→effect: 33 chain findings stay open; the deterministic `chain_step` covers finished actions
   only.
8. **S13** (P1) addressee: authored-beats route has none (42 of 98 farmer lines); preprod picks the first other.
9. **Q08** (P1) no story clock for state: injuries never heal, wet/dirty only reset on wardrobe change.
10. **H21 / H08** (P1) inserts that contradict themselves; uncapped cast in wides.

IN-FLIGHT P0 (do not duplicate): Q03 time of day per visit, Q04 travel, S04 scene light — all `location_graph_v1`.

## Appendix A — astra review rounds

Reviewer: Codex `gpt-6.2-astra`, read-only, via `~/.claude/bin/codex-review.sh`. Prompts and outputs in
`D:/film-work/_codex/inventory_r{n}_prompt.md` / `_out.md`.

### Round 1 — independent list (EXIT 0)

Astra listed 15 P0 items from its own read of the code, with evidence from `projects/farmer25_s2` (47 beats). Each
claim was re-checked by grep on `324f8d44`.

| astra item | verdict | row | reason |
|---|---|---|---|
| 1 solo clause vs `blocking.in_frame` | ACCEPTED P0 | H09 | confirmed `screenplay_compiler.py:1000`, `:1103` |
| 2 scene reset at chunk boundary | ACCEPTED P0 | S02 | confirmed `preprod.py:1331`, `:1350` |
| 3 `build_story_bible` drops flags/content rules | ACCEPTED P0 | F14 | confirmed `preprod.py:1255`; 0 flag hits in preprod.py |
| 4 no scene objective/turn | ACCEPTED P0 | S01 | `_peak_score` keyword based |
| 5 no knowledge/reveal state | ACCEPTED, lowered to P1 | Q10 | the generator does not render knowledge; it shows as reaction choice, partly served by listener fills; P1 until S13/S01 exist |
| 6 coverage not driven by turns | ACCEPTED P1 | S11 | depends on S01; folded there |
| 7 performance continuity / single-shot best take | ACCEPTED P1 | H16, Q12, C10 | split into prompt, state and selection rows |
| 8 no action overlap at cuts | ACCEPTED P1 | C05 | 0 hits for match_cut/action_phase |
| 9 `keyframe_state_text` skips whole entity | ACCEPTED P0 | H12 | confirmed `causal_state.py:170` |
| 10 no sequence/strand/story clock | ACCEPTED, split | Q01 P2, Q02 P1 | story clock drives visible continuity; strand is bookkeeping |
| 11 eyeline per character film-wide | ACCEPTED P0 | S06 | merged with the animal false positive found in the dry pass |
| 12 plant/payoff legibility | ACCEPTED, P1 | Q13 | one MUST_SHOW_UNSHOWN in farmer; gate exists but is word-overlap |
| 13 trim by line length | ACCEPTED P1 | C06 | |
| 14 `sound_cues` unused, foley evenly spread | ACCEPTED P1 | S15 | confirmed 0 hits in compiler/assembler/audio engine |
| 15 no whole-scene review | ACCEPTED P1 | C11 | |
| `read_directed` stale fills | ACCEPTED P1 | C12 | confirmed hash covers source beats only |
| J/L capped 0.26 s | ACCEPTED P2 | C04 | confirmed `cinema_audio_engine.py:1044` |
| `SHOT_DURATIONS_S=(5,10)` | ACCEPTED P1 | H22 | confirmed `screenplay_compiler.py:162` |
| treatment colour_script/shot_grammar/silence unused | ACCEPTED | F05, F06, S16 | |
| no vehicle/animal id, continuity exception, absence, audio description | ACCEPTED P2 | S22, C13, C14, C15 | |
| COVERED list (cast, music/loudness, refs, dialogue timing, transitions, master lock, presence) | AGREED | F07, F08, F11, H17, C03, F18, S08 | |

### Round 2 — merged D1 + D2 draft

See Appendix B for rounds 2 and 3.

## Appendix B — rounds 2 and 3

### Round 2 — merged D1 + D2 draft (EXIT 0, 25 items)

The round-2 prompt covered the Muse draft only (categories: wrong COVERED rows, missing decisions, priority errors,
wrong code facts). It was launched before the Owner's 2026-11-26 "one shared pipeline" direction reached this work, so
the AFP/Flow columns, the shared target home column and batch U were reviewed in round 3 instead. Each item was
re-checked on `324f8d44` (the cited lines were read; line numbers drift by a few lines in places, the behaviour
matches).

| # | astra item | verdict | change |
|---|---|---|---|
| 1 | H21 insert contradicts itself (at rest vs fingertips/hand settles) | ACCEPTED | H21 COVERED → PARTIAL P1; WP-O |
| 2 | H08 wides bypass the cast cap, blocking appends without limit | ACCEPTED | H08 COVERED → PARTIAL P1; WP-O |
| 3 | C07 adapted SRT keeps source timestamps | ACCEPTED | C07 COVERED → PARTIAL P1; WP-Q |
| 4 | C02 jump-cut check is exact label equality | ACCEPTED | C02 COVERED → PARTIAL P2 |
| 5 | H11 multi-action warning counts contact verbs only; warns, does not split | ACCEPTED | H11 COVERED → PARTIAL P1; D1 §3 wording fixed |
| 6 | S12 listener fill placement, no word-level choice | ACCEPTED | S12 COVERED → PARTIAL P1 |
| 7 | S14 same-location scenes share one ambience bed | ACCEPTED | S14 COVERED → PARTIAL P2 |
| 8 | silent-beat subject = first of `characters_present` | ACCEPTED, new row | H26 MISSING P1; WP-O |
| 9 | name super timing vs reveals | ACCEPTED, new row | C16 PARTIAL P1; WP-Q |
| 10 | restage can drop *who did it* | ACCEPTED, new row | H27 MISSING P1; WP-P |
| 11 | S13 P0 → P1: preprod already has and defaults `addressee` | ACCEPTED | S13 MISSING P0 → PARTIAL P1 (authored route still has none); WP-C scope narrowed |
| 12 | Q08 P0 → P1: state carries; gap is when it heals/dries/changes | ACCEPTED | Q08 → P1, tied to Q02 |
| 13 | F12 `voice_profile` reaches the prompt | ACCEPTED | F12 cell corrected, still PARTIAL (no locked voice reference) |
| 14 | Q14 `chain_step` has a deterministic path | ACCEPTED (`director_pass.py:1186-1212` read) | Q14 cell, D3 row and WP-G corrected; stays P0 |
| 15 | H03/H16 `camera_angle`, `subtext` in the chunk schema | ACCEPTED | H03 cell fixed; H16 MISSING → PARTIAL |
| 16 | S17/H20 OTS foreground implemented | ACCEPTED (`preprod.py:74`, `:1409`) | S17, H20 MISSING → PARTIAL (usage gap) |
| 17 | F05/H24 beat lighting/colour overrides + master grade | ACCEPTED | F05 MISSING → PARTIAL; H24 cell |
| 18 | F02/F03 treatment window replaces framing test; 39 is not a CU count | ACCEPTED | F02, F03 cells; D1 §3.3, D3 row fixed |
| 19 | H04 post adds motion | ACCEPTED (`screenplay_compiler.py:511-519` read) | H04 cell, D3 row |
| 20 | S05 `continuity.weather` override exists | ACCEPTED | S05 cell |
| 21 | Q06 director scene range vs HARD `LOCATION_JUMP` | ACCEPTED (`preprod_review.py:165` read) | Q06 cell; WP-P |
| 22 | S21/H25 risk is rated by `preprod.rate_shot` | ACCEPTED (`preprod.py:1583`) | S21, H25 cells |
| 23 | H09 conflict only in fallback tiers | ACCEPTED | H09 cell narrowed; stays P0 |
| 24 | D1 §1 three scene boundaries | ACCEPTED | D1 §1 SCENE row; S02 cell |
| 25 | D1 treatment is not in the generated bible | ACCEPTED (`build_story_bible` returns no `treatment`) | D1 §1 and §3.3 fixed |

Rejected: none. Round 2 raised real items, so round 3 runs.

### Round 3 — unify scope (EXIT 0, 20 items)

Scope: D1 §6, the AFP/Flow and shared-target-home columns, the roadmap home column and batch U, checked against
`PROVIDER_INDEPENDENCE.md`. Every item was re-checked on `324f8d44` (cited lines read).

| # | astra item | verdict | change |
|---|---|---|---|
| 1 | Muse has two send paths; the lane/broker path (`pool_runner.py:272` → `lane_producer.run_lane_videos` → `_lane_send_async`, `lane_producer.py:1434`) is the production lane, `run_videos` (`pool_runner.py:425`) the standalone one | ACCEPTED | D1 §6; batch U plug point and U4 cover both |
| 2 | `FlowUiAdapter.submit` also needs keyword-only `prompt_file`; production calls `.send()` through a runner | ACCEPTED (`flow_ui_adapter.py:144`) | D1 §6 and batch U: the interface is not uniform yet; U4 aligns it |
| 3 | `muse_gateway` already embeds `GenerationRequest`; ingest registers `TakeEntry(provider="muse")`; `GenerationAttempt` field is `provider_id` | ACCEPTED (`muse_gateway.py:37`, `:373`; `takes.py:55`; `core.py:251`) | done/open item 6 fixed; gateway row added |
| 4 | "no talking from a first-frame still" is a quality note, not a hard limit (`batch_packager.py:264`, `:305`, `:315`) | ACCEPTED | D1 §6 and batch U: generability warning, not a registry hard limit |
| 5 | Q02 AFP has `StoryTime` + `check_temporal` | ACCEPTED (`drama/scene_bible.py:120`) | Q02 AFP MISSING → PARTIAL |
| 6 | S01 `Curve` has no peak | ACCEPTED (`direction.py:47`) | S01 AFP cell fixed, stays PARTIAL |
| 7 | U1/U3 would import `ContractModel` / `ProviderCapabilities` from AFP | ACCEPTED (`request.py:13`, `capability.py:24`) | U1 owns a shared base model; U3 depends on it |
| 8 | `muse.json` breaks `load_registry` (adapter `Literal`, extra fields forbidden) | ACCEPTED (`capability.py:78`) | U3 extends the schema first, test that all files load |
| 9 | per-shot queue loses broker batch membership, `PENDING_SEND`, `BrokerLeaseGuard` | ACCEPTED | U4 invariants |
| 10 | five normalized results not enough for recovery | ACCEPTED (`headless_muse_client.py:1204`) | U4: per-slot results, held children, durable account / chat URL / zip mapping |
| 11 | package must allow several lines / addressees and `HYBRID_VO` + `voiceover_text` | ACCEPTED (`master_assembler.py:1205`) | D1 §6 package and U1 |
| 12 | U7 drops AFP cut-lock checks | ACCEPTED (`edit.py:280-293`, `lock.py:108`) | U7 keeps them + a test |
| 13 | U7 collides with WP-H / L / Q files | ACCEPTED | U7 sequential after H, L, Q |
| 14 | no WP owns the shared bible builder / shot compiler / keyframe planner | ACCEPTED | new U8 |
| 15 | F14 home is the shared bible builder | ACCEPTED | F14 home → U8 |
| 16 | H08 conflates intended cast with a model cap | ACCEPTED | H08 home; WP-O wording |
| 17 | F16 COVERED; Q10 misses `POV` knowledge fields | ACCEPTED (`direction.py:34`, `:126`) | F16 → COVERED; Q10 cell |
| 18 | H16 `PerformanceCue` validated + tested | ACCEPTED | H16 AFP → COVERED |
| 19 | S18 `DIRECTION_TRANSITION_MISMATCH` covers authored transitions | ACCEPTED (`edit.py:1103`, test `test_foley_and_triage.py:81`) | S18 AFP → COVERED |
| 20 | H25 Gate 3 uses the Flow default | ACCEPTED (`plan.py:591`) | H25 AFP → PARTIAL |

Rejected: none. Round 3 was the last round allowed (max 3); its items are merged, no round 4.
