# Director decision inventory (Muse, with AFP/Flow evidence)

Every decision a director makes on a narrative film, checked against where Muse encodes it today. It is the backlog
input for `DIRECTING_GAP_ROADMAP.md`. The process it rests on: `FILM_PROCESS_MAP.md`. Measured evidence:
`DRY_GAP_PASS_FARMER_FULL.md`.

Code state: `main` at `324f8d44` (2026-11-26). All symbols below were checked by grep on that commit; a line number
is a pointer, not a contract.

## How to read the table

- **level** — F film, Q sequence, S scene, H shot, C cut (the five levels of `FILM_PROCESS_MAP.md` §1).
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

## F — film level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|
| F01 | Theme and value at stake | Shots are designed one by one with no reason; generic "cinematic" filler | treatment schema requires `theme`, `value_at_stake` (`preprod.py` schema ~l.368); `causal_state.read_treatment` returns only path / locked_off / locked_rule / climax / climax_source | none | PARTIAL | `production/direction.py` `Vision` (tone, references) | PARTIAL | P2 | per-scene value charge read by director_pass (with S01) | shared `treatment` |
| F02 | Climax and reserved devices (first CU, first push, first silence) | Strong devices spent everywhere, the climax has nothing left; farmer: `is_climax_closeup` true on 39 of 353 shots | `read_treatment` climax / climax_source; shot `is_climax_closeup`; r2: with `treatment_v1` the climax window replaces the framing test (`causal_state.py:354`, `:397`), so `is_climax_closeup` (farmer 39) can flag wides or silent shots: a window count, not a close-up count | none counts reserved devices | PARTIAL | `direction.Emphasis` (moment, device, fact_id); Gate 2 `direction_issues` | PARTIAL | P1 | director_pass budget: one climax CU run per climax scene; preprod_review WARN over budget | shared `treatment` |
| F03 | Emotional curve per scene | Size, rhythm and music do not follow intensity; flat film | treatment schema requires `emotional_curve`; not read by director_pass or compiler; r2 correction: `read_treatment` scans `emotional_curve` for the climax (`causal_state.py:354`); it returns no per-scene charge | none | PARTIAL | `direction.Curve` per scene + `jump_cause_beat` (`direction.py:72`, checked `:144`) | COVERED | P1 | director_pass size bias by scene intensity (with S01) | shared `treatment` |
| F04 | Motifs, plant → payoff | A payoff with no visible plant; motifs vanish | written only into `treatment.md` (`preprod._write_treatment`) | none | MISSING | none (`motif` 0 hits) | MISSING | P1 | treatment motifs → `must_show` rows with plant/payoff beat ids (with Q13) | shared `treatment` |
| F05 | Colour script per act/scene | One grade for the whole film; no shift at turning points | `world_rules.visual_style` only; farmer25_s2 treatment has `colour_script`, never read; r2: a beat can override location lighting and colour (`screenplay_compiler.py:900`, `:907`) and the master passes colour mood to the grade (`master_assembler.py:1215`); missing is mapping a colour script onto those controls | none | PARTIAL | `production/camera.py` `LightingPlan` colour temperature per scene | PARTIAL | P2 | per-scene grade preset in master_assembler | shared `treatment` |
| F06 | Shot grammar and restraint rules | Camera does whatever the model defaults to | treatment restraint → `locked_off` governs post motion only; beat `camera_motion` absent from the preprod chunk schema → farmer 353/353 static | none | PARTIAL | `direction.VisualRule` (rule, why) | PARTIAL | P1 | compile grammar table: intensity → size/lens/motion (with H04) | shared `treatment` |
| F07 | Music policy | Wall-to-wall music against the treatment | `master_assembler.resolve_music_policy` honours `world_rules.audio_policy` "no music" | test_post_defects_2611 | COVERED | not checked | n/c | — | — | shared `sound` (post) |
| F08 | Loudness target | Uneven level across platforms | `LOUDNESS_TARGET_LUFS=-16.0`, `resolve_loudness_target` | master/delivery gates | COVERED | not checked | n/c | — | — | shared `sound` (post) |
| F09 | Runtime / adaptation ratio | Story cut so far it no longer reads; farmer: planned 32.7 min of 58.6 min source | `srt_normalizer.audit_srt_coverage` (≥ 0.28, chapter coverage, tail) | `srt-audit` HARD | COVERED | not checked | n/c | — | — | shared `story_facts` |
| F10 | Story facts carried (money, deadlines, stakes) | The audience misses a fact the plot needs | `story_fact_audit.audit_project`, `story_fact_waivers` | `tools/story_fact_audit.py` run by hand; not in preflight | PARTIAL | not checked | n/c | P1 | call from `preprod review` / preflight as WARN | shared `story_facts` |
| F11 | Cast identity lock | Faces drift between shots | `look_verbatim`, `anchor_image`, turnarounds, strict bible | preflight MISSING_ANCHOR_FILE, face gate | COVERED | not checked | n/c | — | — | shared `cast` |
| F12 | Voice per character | Same character sounds different shot to shot | native clip audio; `cinema_audio_engine.VoiceTimbreMatcher` in post; no voice field in the bible; r2 correction: the bible requires `voice_profile` (`preprod.py:346`, `:1229`) and the compiler puts it in the spoken-line instruction (`screenplay_compiler.py:833`); missing is a reference recording / locked voice id | none before generation | PARTIAL | not checked | n/c | P1 | bible `voice` description used in the video prompt + reference clip id | shared `cast` |
| F13 | Location look lock | Set changes between shots | location `look_verbatim`, `<LOC>__master_plate.png` | strict compile, preflight | COVERED | not checked | n/c | — | (time variants: Q03, IN-FLIGHT) | shared `world` (location graph + traversal) |
| F14 | Authored world rules survive preprod | Flags (`treatment_v1`, `causal_state_v1`, `blocking_v1`, …) and content rules silently dropped on the fast route | `preprod.build_story_bible` rebuilds `world_rules` with only `visual_style` + `audio_policy` (`preprod.py:1255`); 0 hits for the flag names in `preprod.py` | none | MISSING | not checked | n/c | P0 | carry every authored `world_rules` key through; test that a flag set before `bible` survives | shared story-bible builder (U8) |
| F15 | Character kind (human / animal / crowd) | Animals treated as speaking leads; false HARD errors | `studio_face.characters.is_animal` (word based); `framing_gate` excludes animals, `preprod_axis` does not → farmer PAIR_FACES_AWAY on CHAR_DOG (S207, S227) | test_framing_gate | PARTIAL | not found | MISSING | P1 | bible `kind` field; every gate reads it | shared `cast` |
| F16 | Point of view per scene | Whose experience the scene follows is unclear; reactions go to the wrong person | none | none | MISSING | `direction.POV.whose` required per scene, viewpoint character validated by Gate 2 (`direction.py:34`, `:126`; `tests/test_production_direction.py:106`) (r3) | COVERED | P2 | scene `pov` (with S01) | shared `treatment` |
| F17 | Content rules (no readable text, no logos) | Garbled text on screens, signs, documents | `meaning_guard`; generability rules in skills | partial (kf_check v3) | PARTIAL | not checked | n/c | P2 | (with H23) | shared `shot_package` + capability registry |
| F18 | Master lock and delivery | Wrong version shipped | master_lock, delivery gates | test_review_* (master_lock identity) | COVERED | not checked | n/c | — | — | shared `delivery` |

## Q — sequence level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|
| Q01 | Sequence / strand unit | No unit between chapter and scene; intercut strands are not tracked | `chapters.txt` only; no `sequence_id` | none | MISSING | not checked | n/c | P2 | beat `strand` (with Q06) | shared `scene` |
| Q02 | Story day / story clock | "Three days later" with the same wardrobe and wounds; time jumps unreadable; farmer: 13 SRT time cues, no field | none (`story_day` 0 hits) | none | MISSING | `StoryTime` per scene: chronological order, transition type, visible time-change marker (`drama/scene_bible.py:120`); `check_temporal` blocks unmarked nonlinear transitions (`continuity.py:215`); no elapsed days for healing / wardrobe (r3) | PARTIAL | P1 | beat `story_day`; drives wardrobe/injury (Q08) and light (Q03) | shared `continuity` |
| Q03 | Time of day per location visit | Day/night flips inside a scene; same plate day and night; farmer: 7 of 13 locations seen day and night, `time_of_day_lock` on 0 of 13, 20 flips | IN-FLIGHT: shot `time_of_day`, keyframe key `tod_<v>`, `time_variants`, `<LOC>__<v>_plate.png`, WARN LOCATION_TIME_VARIANT_MISSING | IN-FLIGHT | IN-FLIGHT | `drama/continuity.py:29` `time_of_day` | PARTIAL | P0 | `location_graph_v1` — do not duplicate | shared `world` (location graph + traversal) |
| Q04 | Travel between locations | A character is in the field, then the shed, with no move shown; farmer: 26 of 69 trips have no travel beat | IN-FLIGHT: `location_graph` edges, director_pass "travel" fill, WARN LOCATION_TRAVEL_NO_EDGE | IN-FLIGHT | IN-FLIGHT | `director_blocking.TravelPath` (`:142`); `world_geography_v2_009.TraversalGeometrySpec` (`:69`, one-scene authority) | PARTIAL | P0 | `location_graph_v1` | shared `world` (location graph + traversal) |
| Q05 | Space relations (adjacent, visible from) | Windows and doors look onto the wrong place; eyelines across rooms are wrong | IN-FLIGHT: `adjacent`, `visible_from`, `world_pos` | IN-FLIGHT | IN-FLIGHT | `world_geography_v2_009` traversal + wind causality gates | PARTIAL | P1 | `location_graph_v1` | shared `world` (location graph + traversal) |
| Q06 | Intercut / parallel action | Two strands read as one place; phone calls read as same-room; farmer: 8 parallel/screen beats, 13 A-B-A location patterns | `director_pass._contract_mode` / `_is_remote` (phone, remote, voice); scene range keeps intercut changes inside one scene; r2: conflict: director_pass allows location changes inside one scene id (`director_pass.py:716`) but preprod review raises HARD `LOCATION_JUMP` for it (`preprod_review.py:165`), so an intercut blocks review | test_director_pass_addressee | PARTIAL | not checked | n/c | P1 | beat `strand` + intercut rule in blocking (one axis per strand) | shared `scene` |
| Q07 | Montage / time compression | A montage is shot as dialogue coverage | none | none | MISSING | not checked | n/c | P2 | scene `mode: montage` → no master, insert-heavy | shared `scene` |
| Q08 | Character state across scenes (injury, wet, dirty, wardrobe) | Wound appears and disappears; dry after the rain; farmer: injury in 22 beats (Andre 4 scenes, Bryce 3), wet/dirty 16, wardrobe change 4 | `take_chaining.continuity_states` carries wet/dirty/injury/held_props per character across shots (regex-derived or explicit `continuity.characters`; wet/dirty reset on a wardrobe change, `take_chaining.py:425-433`), only under `take_chaining_v1` and fed to the video chain; injury never heals (no story clock); keyframe state from `causal_state` is props-first; `wardrobe_by_chapter`; r2: injury survives scene changes; wet/dirty survive when the wardrobe hash is unchanged (`take_chaining.py:420-431`); the gap is *when* a character heals, dries or changes (needs Q02) | test_take_chaining, test_causal_state_v1 | PARTIAL | `drama/continuity.py` generation hand-over; `agentic/lane_autopilot.py:221` compares wet/dirty/injury/held_props | PARTIAL | P1 | `character_state` ledger keyed by story_day/scene, carried like props | shared `continuity` |
| Q09 | Prop custody across scenes | Prop held by the wrong person, back after it was destroyed; farmer: PROP_AFTER_REMOVAL 10 (cash removed at B331, "bills" at B415/B417) | `props_ledger.state_tracking` (text per beat); `take_chaining` `held_props` per character; preprod review PROP_AFTER_REMOVAL | test_preprod_review | PARTIAL | not checked | n/c | P1 | `holder` field per state; split "same word, other object" | shared `continuity` |
| Q10 | Knowledge / reveal state (who knows what; audience vs character) | Reactions to news the character has not heard; reveals land flat; farmer: 29 knowledge-shift beats | none (`knowledge` 0 directing hits) | none | MISSING | `direction.Reveal` (`:78`), `narrative/narrative.py` Reveal; `POV.audience_knows` / `characters_know` per scene, facts checked by Gate 2 (`direction.py:34`, `:126`) (r3); open: *when* a character learns a fact | PARTIAL | P1 | beat `reveals` + `knows` set per character; reaction fills pick the one who learns | shared `story_facts` |
| Q11 | Relationship and status between characters | Staging (height, distance, who sits) contradicts the power balance | none | none | MISSING | not checked | n/c | P2 | scene `status` note → blocking marks | shared `scene` |
| Q12 | Emotional state carried across scenes | A character grieving in one scene is neutral in the next | none; video prompt tail is generic | none | MISSING | not checked | n/c | P1 | per-scene `emotion_in`/`emotion_out` per lead (with H16) | shared `scene` |
| Q13 | Setup → payoff legibility | The payoff refers to something the audience never saw; farmer: MUST_SHOW_UNSHOWN 1 (laptop evidence + sling, best overlap 43 %); scar hidden at B510, paid off B603–605 | `must_show` + preprod review word overlap (~50 %) | MUST_SHOW_UNSHOWN | PARTIAL | `drama/comprehension.py:55` `fact_id`; `Emphasis.fact_id` | PARTIAL | P1 | `must_show` with plant/payoff beat ids and a carrier shot id | shared `story_facts` |
| Q14 | Cause → effect chain | An action with no visible setup or result; farmer: after the pass CHAIN_ACTION_WITHOUT_SETUP 21, _WITHOUT_RESULT 8, CHAIN_SETUP_WITHOUT_ACTION 4 | `director_pass` chain findings; `chain_step` fill needs the drafter (off → 0 fills, 4 rejected); r2 correction: `chain_step` has a deterministic path for a recognised finished action (`director_pass.py:1188-1205`); the drafter is needed only for setup-without-action (the 4 farmer rejects) | director_pass findings (warnings only) | PARTIAL | not checked | n/c | P0 | deterministic chain_step fill (no LLM) for the common setup/result shapes | shared `scene` |

## S — scene level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|
| S01 | Scene objective and turn | Coverage and close-ups do not land on the turn; the peak is guessed | none (`scene_goal`/`turn` 0 hits); `director_pass._peak_score` is keyword / short-line based | none | MISSING | `Curve` stores only start / end intensity per character (`direction.py:47`), compared across scene boundaries (`:151`); no mid-scene peak or turn beat; `Emphasis.moment` marks a device moment, not the turn (r3) | PARTIAL | P0 | beat-range `scene_turn` beat id (deterministic default = `_peak_score`, override in beats) | shared `scene` |
| S02 | Scene identity across preprod chunks | One scene split in two at a chunk edge: presence, marks and axis reset mid-scene | `preprod.merge_answers` sets `scene_id = f"{chunk_id}::{scene_id}"` (`preprod.py:1331`, `:1350`); `blocking.resolve` resets present/marks per scene; r2: there is no single scene boundary: blocking uses `scene_id` (`blocking.py:70`), the compiler chapter+location (`screenplay_compiler.py:966`), take_chaining also time jumps / transitions (`take_chaining.py:334`) | none | MISSING | not checked | n/c | P0 | merge adjacent same-location scenes across chunk edges; test with a 2-chunk scene | shared `scene` |
| S03 | Establishing shot | Audience does not know where they are | director_pass `establish` fill (farmer 17) | test_director_pass | COVERED | not checked | n/c | — | — | shared `scene` |
| S04 | Time / light of the scene | Night interior lit like noon; farmer: continuity time_of_day None on 107 shots | IN-FLIGHT: compiler shot `time_of_day` from beat field or scene_id token | IN-FLIGHT | IN-FLIGHT | not checked | n/c | P0 | `location_graph_v1` | shared `world` (location graph + traversal) |
| S05 | Weather per scene | Rain in one shot, dry in the next; farmer: 38 weather beats, continuity weather None on 140 shots | `take_chaining` continuity only; r2: `beat.continuity.weather` overrides inference (`take_chaining.py:327`, `:361`); the preprod chunk schema does not expose it | none before stills | PARTIAL | `drama/scene_bible.py` `check_environment` (rain inside a room) | PARTIAL | P1 | beat/scene `weather` carried like time of day | shared `world` (location graph + traversal) |
| S06 | Axis / eyeline per scene | Pairs face away from each other; flips across a cut; farmer: PAIR_FACES_AWAY 14 (S207/S227 Andre vs CHAR_DOG, S304 Bryce vs CHAR_STUDENT) | `preprod_axis.axis_block` uses each character's film-wide `axis_gaze`; reverse wide/two still `BLOCKING_REVERSE_UNSUPPORTED` | test_preprod_axis, preflight PAIR_FACES_AWAY | PARTIAL | `drama/axis.py` pair on opposite sides per scene (`for_pair(scene_id, a, b)`) | COVERED | P0 | axis per scene from blocking marks (pair sides already come from marks in v2); skip animals (F15) | shared `scene` |
| S07 | Blocking and marks | Characters jump places between shots | `blocking` v1/v2: marks, pair sides, reverse plates, `size_drift` | test_blocking_v1/v2, test_director_blocking_v2_003 | COVERED | not checked | n/c | — | (farmer lint: SINGLES_RUN 11, MOVE_SHOT_MISSING 6, GROUP_SHOT_MISSING 1) | shared `blocking` |
| S08 | Presence (who is in the scene) | Someone vanishes from a wide | `blocking` present list | test_blocking_v1 | COVERED | not checked | n/c | — | (prompt conflict: H09) | shared `blocking` |
| S09 | Crowd and extras | Courtroom, fair, classroom with no people, or random faces drifting; farmer: 95 beats with crowd words, no field, only CHAR_STUDENT | none | none | MISSING | not checked | n/c | P1 | scene `extras` (count, look, activity) into plate and keyframe text | shared `cast` |
| S10 | Entrances and exits (side, door) | Character leaves screen-left and enters the next room from screen-left; farmer: 23 entrances, 17 exits, no side field | none (`enter/exit side` 0 hits) | blocking MOVE_SHOT_MISSING | MISSING | `director_blocking` `screen_direction` (`:163`) | PARTIAL | P1 | beat `exit_side`/`enter_side` from blocking marks (with H07) | shared `world` (location graph + traversal) |
| S11 | Coverage plan | Talking heads with no master; or coverage blind to the turn | director_pass fills (cap `max_fill_ratio=0.25`, `director_pass.py:163`), DIALOGUE_NO_MASTER, TALKING_HEAD | test_director_pass | PARTIAL | `director_blocking.CameraCoveragePlan`; `narrative/director.py` `ShotGraph` minimum shot set | PARTIAL | P1 | coverage weighted to S01 turn (astra r1 #6) | shared `blocking` |
| S12 | Listener / reaction | Long line on the speaker only | director_pass `listener` fill (farmer 5); staging `reaction`; r2: the listener fill triggers on a run of same-speaker lines and inserts a silent beat before the line (`director_pass.py:1142`, `:1164`); no decision on which words play over the listener's face | test_director_pass, test_kf_staging | PARTIAL | not checked | n/c | P1 | — | shared `blocking` |
| S13 | Addressee per line | Who is talking to whom is unreadable; wrong person reacts; farmer: 42 of 98 dialogue beats with ≥ 2 present and no addressee | director_pass contract string; `addressee`/`listener_side` 0 hits in `screenplay_compiler`; r2: the preprod route has `addressee` in the chunk schema (`preprod.py:400`) and defaults it to the first other person present (`preprod.py:1394`), writing the listener into `gaze` / OTS foreground; the authored-beats route (farmer) gets none. Residual risk: wrong pick when several listeners are plausible | none | PARTIAL | `production/interaction.py` `generations[].addressees` (`:10`), `drama/preflight.py` (opt-in) | COVERED | P1 | beat `addressee` (default: other present lead in a pair) → prompt gaze line + reverse pairing | shared `blocking` |
| S14 | Ambience bed per scene | Room sound jumps at every cut | `cinema_audio_engine.build_scene_ambience_track`; r2: contiguous segments with the same location id are merged (`cinema_audio_engine.py:468`), so two scenes in one place share one bed | post tests | PARTIAL | not checked | n/c | P2 | — | shared `sound` (post) |
| S15 | Off-screen sound and sound cues | A door slam in the SRT never happens; foley not on the action | `sound_cues` built in `preprod.merge_answers` (`preprod.py:1367`), 0 hits in compiler / assembler; foley evenly spaced (`detect_foley_events`) | none | PARTIAL | not checked | n/c | P1 | carry `sound_cues` to shots; place foley at the action phase | shared `sound` (post) |
| S16 | Music spotting | Music enters/leaves at random | `resolve_music_policy` (film-wide on/off) | test_post_defects_2611 | PARTIAL | not checked | n/c | P2 | per-scene `music_in`/`music_out` | shared `treatment` |
| S17 | Background action / depth | Empty, staged-looking frames | none (`foreground_element` 0 of 353); r2: an authored `OTS_FOREGROUND` listener produces an out-of-focus shoulder in still and video prompts (`preprod.py:1413`, `keyframe_composer.py:841`); farmer 0 = authored route unused; background crowd action is still missing | none | PARTIAL | not checked | n/c | P2 | scene `background_action` into plate/keyframe | shared `blocking` |
| S18 | Transition placement | Fades in mid-scene, hard cuts on time jumps; farmer: 330 cut, 22 fade, 1 fade_in | compiler `transition_in`; `transition_out` pass-through; `master_assembler._wants_fade_in`, `_render_dissolve_runs` | master tests | PARTIAL | `direction.Transition` in / out required per scene (`direction.py:74`); edit compares them at each scene boundary and emits `DIRECTION_TRANSITION_MISMATCH` (`edit.py:1103`; `tests/test_foley_and_triage.py:81`) (r3); open: choosing a transition for a time jump | COVERED | P2 | rule: time jump (Q02) → dissolve/fade; same scene → cut | shared `edit` (post) |
| S19 | Phone / remote channel | Caller staged in the same room | `director_pass._contract_mode`, `_is_remote`; farmer 8 phone/off-screen beats | test_director_pass_addressee | PARTIAL | not checked | n/c | P1 | remote speaker → own location + intercut (with Q06) | shared `scene` |
| S20 | Scene pacing target | Scenes all run at the same rate | none (`pacing` 0 hits) | none | MISSING | `direction.Pacing.target_avg_shot_s`, read by `production/edit.py:982` | COVERED | P1 | scene `target_avg_shot_s` from intensity (F03) | shared `treatment` |
| S21 | Fights and stunts | Fight beats sent as one clip; unreadable action; farmer: 23 fight beats | `causal_state.beat_generability` (rates risk); r2 correction: risk is computed by preprod `rate_shot` (`preprod.py:1583`), restaged in `finish`, RED left open = `RED_SHOT_OPEN` (`preprod_review.py:249`); `beat_generability` only copies/raises it | generability rating | PARTIAL | not checked | n/c | P1 | fight breakdown rule: one blow per shot, reaction cut | shared `scene` |
| S22 | Vehicles and animals as continuity objects | Car colour / dog breed drifts | animals as characters (`CHAR_DOG`); no `vehicle_id` | face gate (humans) | PARTIAL | not checked | n/c | P2 | props_ledger kind `vehicle`/`animal` with `look_verbatim` | shared `cast` |

## H — shot level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|
| H01 | Shot size | Wrong emphasis | director_pass sizes (farmer: ECU 2, CU 41, MCU 62, MS 87, OTS 19, TWO 24, MWS 18, WS 97, EWS 1, INSERT 2) | test_director_pass, preflight CU runs | COVERED | `production/camera.py:80` `CameraSetup.size` + `camera_issues` | COVERED | — | — | shared `shot_package` |
| H02 | Lens | Perspective inconsistent | `director_pass` `lens_mm = FRAMING_LENS[framing]` (`director_pass.py:865`) | — | COVERED | `CameraSetup` lens intent | COVERED | — | — | shared `shot_package` |
| H03 | Camera angle / height | Status and POV not expressed | beat `camera_angle` read by compiler (`screenplay_compiler.py:899`); preprod chunk schema does not write it; r2 correction: the preprod chunk schema does expose `camera_angle` (`preprod.py:395`) and merge keeps it | none | PARTIAL | `CameraSetup` angle, height | COVERED | P2 | grammar table (F06) | shared `shot_package` |
| H04 | Camera movement | All static: the film looks like a slideshow; farmer: 353/353 static, `allow_camera_motion` False on all | beat `camera_motion` else "static"; dialogue forces static unless `force_native_camera_motion`; not in the preprod chunk schema; r2: post adds motion (`master_assembler.py:406`, `:1242`: push-in at climax, drifts on wides, handheld on two-shots); farmer 353/353 static = native camera only | none | MISSING | `CameraSetup` movement | COVERED | P1 | grammar table: motivated moves on establishing, travel, climax; static on dialogue | shared `shot_package` |
| H05 | Shot intent (what the viewer learns) | Beautiful frames that say nothing | staging `purpose` (cutaways only); director_pass fill reason | staging_review | PARTIAL | not checked | n/c | P1 | every shot carries `intent` (source line, fill reason or turn) | shared `shot_package` |
| H06 | Eyeline / gaze per shot | Characters look past each other | character `axis_gaze`; beat `gaze` (farmer: 0 filled); `framing_gate` LEAD_LOOK_HEAD_DOWN | preflight AXIS_JUMP_180, test_framing_gate | PARTIAL | not checked | n/c | P1 | gaze from S13 addressee + blocking side | shared `blocking` |
| H07 | Screen direction of movement | Walks reverse direction across cuts | none | none | MISSING | `director_blocking` `screen_direction` | PARTIAL | P1 | blocking travel direction (with S10, Q04) | shared `world` (location graph + traversal) |
| H08 | Cast cap per shot | Too many faces for the model | compiler cast cap; r2: the 3-person warning skips wides (`preprod_review.py:45`, `:153`) and blocking appends the rest of the scene cast to a wide's in-frame list with no cap (`blocking.py:258`, `:299`) | preflight | PARTIAL | not checked | n/c | P1 | — | shared `shot_package` carries the intended in-frame cast; the cast cap is per (provider, model) in the capability registry (r3) |
| H09 | One in-frame list for still, video and QC | Listener pushed out of frame by the prompt while blocking puts two in frame (astra r1: S523/S515/S612 in farmer25_s2) | compiler emits "Only this character in frame" (`screenplay_compiler.py:1000`, `:1103`) independent of `blocking.in_frame`; r2 narrowing: blocking overrides the clause for multi-person wides and some medium/two-shots (`blocking.py:299-320`); the conflict is in the fallback tiers | none | MISSING | not checked | n/c | P0 | compiler reads `blocking.in_frame`; test: two in frame → no solo clause | shared `blocking` |
| H10 | Opening state (first frame) | Hands already on the prop; wrong pose; farmer: CAUSAL_NO_OPENING_STATE 14 | beat `opening_state` | compile warning | COVERED | not checked | n/c | — | — | shared `continuity` |
| H11 | One principal action / dependent actions | Two-step action in one clip fails | `causal_state.dependent_actions`, `multi_action_warning`; r2: `multi_action_warning` counts contact verbs only; two ordered state changes (`changes_object`) do not count, and it warns, it does not split (`causal_state.py:233`, `:249`, `:261`) | test_causal_state_v1 | PARTIAL | not checked | n/c | P1 | — | shared `continuity` |
| H12 | State entering the shot (per attribute) | An entity named in `opening_state` loses every other carried state (e.g. "holding the jar" drops "jar cracked") | `causal_state.keyframe_state_text` skips the whole entity when `mentions(opening_state, ent)` (`causal_state.py:170`) | test_causal_state_v1 (no per-attribute case) | PARTIAL | not checked | n/c | P0 | per-attribute merge: opening_state wins only on the attributes it names | shared `continuity` |
| H13 | Continuity facts on the shot | Time/weather unset → model picks | `take_chaining.continuity_states`; farmer: time_of_day None 107, weather None 140 | test_take_chaining | PARTIAL | not checked | n/c | P1 | fed by Q03 (IN-FLIGHT) and S05 | shared `continuity` |
| H14 | Lead face visible | Back of head on the key line | `framing_gate.lead_face_required`, `kf_staging.lead_face_findings` | test_framing_gate, test_kf_staging | COVERED | not checked | n/c | — | (LEAD_FACE_UNVERIFIABLE 58 before stills is expected) | shared `shot_package` |
| H15 | Opening-state cast check | False HARD errors block review; farmer: OPENING_STATE_UNLISTED_CHAR 25, possessive "Bryce's" matches CHAR_STUDENT "Bryce's student" (B106, B323) | preprod review name match | preprod review HARD | PARTIAL | not checked | n/c | P1 | match whole names, not possessive substrings; test case | shared `continuity` |
| H16 | Performance direction | Generic "lingering gaze"; same face for grief and relief | video prompt tail is generic; r2: `subtext` is in the chunk schema (`preprod.py:404`) and reaches native dialogue delivery (`screenplay_compiler.py:1039`); silent beats get no performance direction | none | PARTIAL | `drama/choreography.py:32` `PerformanceCue` (emotion, visible behaviour, intensity, prohibited misreading), validated in preflight (`:114`), rendered by `drama/prompt.py:196`; tests `tests/test_drama_choreography.py:127` (r3) | COVERED | P1 | beat `performance` (one observable behaviour) from Q12 | shared `shot_package` |
| H17 | Dialogue capacity | Line longer than the shot | `dialogue_timing`, DIALOGUE_OVER_CAPACITY | preflight warning | COVERED | not checked | n/c | — | — | shared `shot_package` |
| H18 | Dialogue route per shot | Lip-sync where none was needed | native clip audio; listener/OTS fills | `speaker_lip` QC (WARNING) | PARTIAL | `production/generate.py:294` `audio_mode` NATIVE_DIALOGUE/AMBIENT/SILENT | PARTIAL | P1 | shot `dialogue_route` (A/N) set at compile | shared `shot_package` + capability registry |
| H19 | Silent mouth for non-speakers | Listener mouths along | `speaker_lip` (`src/studio_face/speaker_lip.py`) after the take | QC WARNING | PARTIAL | not checked | n/c | P1 | prompt clause per non-speaker in frame (with H09) | shared `blocking` |
| H20 | Foreground / depth layering | Flat frames | none (`foreground_element` 0); r2: OTS foreground shoulder implemented (see S17); other foreground layers missing | none | PARTIAL | not checked | n/c | P2 | (with S17) | shared `blocking` |
| H21 | Inserts | Story prop never seen | staging `source_action`, director_pass `prop_insert`; r2: a director `prop_insert` asks for the prop at rest with no hands (`director_pass.py:1351`) but the keyframe says "before any contact" and the video compiler lets a hand settle (`keyframe_composer.py:777`, `screenplay_compiler.py:1135`), so an untouched-evidence insert can show handling | staging_review | PARTIAL | not checked | n/c | P1 | — | shared `shot_package` |
| H22 | Shot duration | 5 s or 10 s only; held shots too long, short lines in long windows; farmer: 255 × 5 s, 98 × 10 s, SHORT_LINE_LONG_WINDOW 12 | `SHOT_DURATIONS_S = (5.0, 10.0)` (`screenplay_compiler.py:162`); model allows 3–15 s | compile warning | PARTIAL | `providers/registry/flow.json` 3-15 s; `ShotDecl` duration | COVERED | P1 | duration from content (line length, action) within the model range | shared `shot_package` + capability registry |
| H23 | Readable text and screens | Garbled screens and documents carry plot | generability rules; `meaning_guard` | kf_check v3 (partial) | PARTIAL | not checked | n/c | P1 | text carried by subtitle/insert card, screen shot from behind | shared `shot_package` |
| H24 | Lighting motivation | Light source contradicts time of day | `visual_style` only; r2: beat lighting override enters the prompt (`screenplay_compiler.py:921`) and lighting mood drives exposure in the master (`master_assembler.py:1232`) | none | PARTIAL | `camera.LightingPlan` (key, quality, motivation, practicals) | COVERED | P1 | follows Q03 (IN-FLIGHT) | shared `world` (location graph + traversal) |
| H25 | Generability rating | RED beats sent | `causal_state.beat_generability`; r2 correction: the rater is `preprod.rate_shot` (`preprod.py:1583`) + `RED_SHOT_OPEN` (`preprod_review.py:249`); `causal_state.beat_generability` copies and can raise GREEN to AMBER (`causal_state.py:273`) | test_causal_state_v1 | COVERED | `drama/generability.py` `rate_shot(decl, provider, model)`; `generate` rates the routed model (`generate.py:445`) but Gate 3 calls `generability_issues(decl)` with the Flow default (`plan.py:591`) (r3) | PARTIAL | — | — | shared `shot_package` + capability registry |
| H26 | Whose action the audience watches on a silent beat | Reordering the cast list makes a bystander the video subject while the action text describes the performer | compiler takes the first of `characters_present` as primary on an unstaged silent beat (`screenplay_compiler.py:403`, `:816`) (r2) | none | MISSING | n/c | n/c | P1 | `performer` / subject id on the beat; default = actor named in `action_summary` | shared `shot_package` |
| H27 | Which physical actions must survive restaging | A RED `source_action` becomes `omit` or a face + off-screen sound; if *who did it* is the point, the story fact is lost | preprod restage cycle (`preprod.py:1685`, `:1694`, `:1725`) (r2) | none | MISSING | n/c | n/c | P1 | beat flag `must_see_actor`; restage keeps the actor visible (wider frame) instead of omit | shared `scene` |

## C — cut level

| id | decision | why it matters (failure if missing) | Muse today | gate / test (Muse) | Muse status | AFP/Flow today | AFP status | prio | fix | shared target home |
|---|---|---|---|---|---|---|---|
| C01 | Shot order | Story out of order | manifest order from beats | srt-audit, preflight | COVERED | not checked | n/c | — | — | shared `edit` (post) |
| C02 | Jump cuts (< 30°) | Jarring cuts | preflight jump-cut check; r2: the check compares angle and framing labels for exact equality and skips multi-person shots (`screenplay_compiler.py:1525-1533`): `5°` vs `10°` passes | preflight | PARTIAL | not checked | n/c | P2 | — | shared `edit` (post) |
| C03 | Transition rendering | Fade/dissolve asked, hard cut rendered | `_wants_fade_in` (fade, dissolve), `_render_dissolve_runs` | master tests | COVERED | not checked | n/c | — | — | shared `edit` (post) |
| C04 | J / L cuts | Dialogue jumps at every cut | `build_dialogue_stem_with_jl_cuts`, lead capped at `0.26 * sr` (`cinema_audio_engine.py:1044`) | none | PARTIAL | not checked | n/c | P2 | per-boundary lead/trail from the next speaker | shared `edit` (post) |
| C05 | Match cuts / action overlap | Action restarts or skips at a cut | none (`match_cut` 0 hits) | none | MISSING | `drama/choreography.py:23` `Phase` (action once, trailing HOLD flagged) | PARTIAL | P1 | shot `action_phase` in/out + edit handles | shared `edit` (post) |
| C06 | Trim by comprehension | Trim keeps the line, drops the reaction that sells it | trim follows line length | none | PARTIAL | `production/edit.py` pacing | PARTIAL | P1 | trim window keeps reaction tail on turn beats | shared `edit` (post) |
| C07 | Subtitle timing | Subs off the speaking shot | adapted SRT (farmer 259 cues); r2: the compile-time adapted SRT keeps source timestamps (`srt_export.py:95`), which drift past the speaking shot after compression; the master SRT uses the edited timeline (`master_assembler.py:1645`): two subtitle paths | srt-audit | PARTIAL | not checked | n/c | P1 | — | shared `delivery` |
| C08 | Size progression | Wide→CU jumps with no step; size drift on the same pair | `blocking.size_drift`, BLOCKING_SIZE_DRIFT | test_blocking_v2 | PARTIAL | `narrative/director.py:25` `CameraContinuityState` | PARTIAL | P2 | scene-level size curve (with S01) | shared `edit` (post) |
| C09 | Loudness / mix order | Uneven mix | stems, `resolve_loudness_target` | delivery gates | COVERED | not checked | n/c | — | — | shared `sound` (post) |
| C10 | Adjacent-take compatibility | Each take best alone, the pair does not cut (eyeline, energy) | `film_qc_engine.select_best_candidate` judges one shot_spec | none | MISSING | not checked | n/c | P1 | pairwise check of kept takes per boundary | shared `edit` (post) |
| C11 | Whole-scene review after rough cut | Every shot passes, the scene does not read | none | none | MISSING | not checked | n/c | P1 | per-scene contact row + review step before master | shared `edit` (post) |
| C12 | Stale direction on resume | A blocking/bible edit reuses old director fills | `director_wiring.read_directed` fresh = same source beats hash only (`director_wiring.py:174`) | none | PARTIAL | not checked | n/c | P1 | hash bible + blocking inputs too | route-specific today (`director_wiring`); shared once direction is shared |
| C13 | Deliberate continuity exception | A wanted change (torn sleeve) is "fixed" back by a gate | none (`continuity_exception` 0) | none | MISSING | not checked | n/c | P2 | beat `continuity_exception` with reason | shared `continuity` |
| C14 | Absence as a decision (empty chair, hidden scar) | The thing the audience must notice missing is not framed | none | none | MISSING | not checked | n/c | P2 | `must_show` kind `absence` | shared `story_facts` |
| C15 | Sound captions / audio description | Accessibility deliverable missing | none | none | MISSING | not checked | n/c | P2 | delivery kit | shared `sound` (post) |
| C16 | When a character may be identified on screen (name super) | A disguised character is named before the reveal, or the name lands on a face-free shot | master burns name + role into the first eligible primary shot (`master_assembler.py:1247-1263`) (r2) | none | PARTIAL | n/c | n/c | P1 | `name_super_beat` per character (or `none`), checked against reveals (Q10) | shared `edit` |

## Counts per level

Muse (after the round-2 merge, 97 rows):

| level | COVERED | PARTIAL | MISSING | IN-FLIGHT | total |
|---|---|---|---|---|---|
| F | 6 | 9 | 3 | 0 | 18 |
| Q | 0 | 5 | 6 | 3 | 14 |
| S | 3 | 13 | 5 | 1 | 22 |
| H | 6 | 16 | 5 | 0 | 27 |
| C | 3 | 7 | 6 | 0 | 16 |
| **all** | **18** | **50** | **25** | **4** | **97** |

Round 2 moved 7 COVERED rows to PARTIAL (H08, H11, H21, S12, S14, C02, C07), 4 MISSING rows to PARTIAL (S13, S17,
H20, F05) and H16 from MISSING to PARTIAL, and added H26, H27 (MISSING) and C16 (PARTIAL).

AFP/Flow column (evidence of duplication, not a full audit):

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

P0 rows (10): F14, Q03*, Q04*, Q14, S01, S02, S04*, S06, H09, H12 (* IN-FLIGHT). Round 2 lowered S13 and Q08 to P1.

## Top 10 gaps (excluding IN-FLIGHT)

1. **H09** (P0) the fallback "Only this character in frame" clause disagrees with `blocking.in_frame` — still,
   video and QC disagree.
2. **S02** (P0) a scene is split at every preprod chunk edge, and three subsystems use three scene boundaries.
3. **F14** (P0) `build_story_bible` drops authored `world_rules` flags and content rules on the fast route.
4. **S01** (P0) no scene objective/turn — coverage and climax are guessed from keywords.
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
