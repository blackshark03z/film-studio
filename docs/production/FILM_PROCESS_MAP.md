# Film process map: how a narrative film is made, top-down

Status: reference, 2026-11-26. Companion to `DIRECTOR_DECISION_INVENTORY.md` (one row per decision, with Muse coverage),
`DRY_GAP_PASS_FARMER_FULL.md` (what the full farmer script needs) and `DIRECTING_GAP_ROADMAP.md` (work packages).
Code state: `main` at 324f8d44.

This map describes the work a human crew does to make a narrative film, from development to delivery. For each stage it
names who decides, what comes out, and where the Muse pipeline does that work today (or does not). The decisions inside
each stage are numbered in the inventory (`D-<level>-nn`); this file gives the shape and the reasons.

A human crew carries most continuity in its heads: the script supervisor remembers the bandage, the actor remembers
being angry, the gaffer keeps the sun on the same side. An AI generator is stateless per clip, so every one of those
facts has to be written into data and handed to every clip. Section 5 lists what has to be made explicit.

---

## 1. The five levels

| Level | Unit | Human owner | Muse unit today |
|---|---|---|---|
| FILM | the whole story: theme, value at stake, runtime, look, sound policy | writer, director, producer | `story_bible.json` (`world_rules`, characters, locations, `props_ledger`, `must_show`), `treatment.md` (the preprod answer's `treatment` block; `build_story_bible` does not copy it into the bible) |
| SEQUENCE | a run of scenes with one dramatic purpose (a chase, a trial, "the farm is lost") — often spans locations and intercuts | director, editor | `chapter_id` from `chapters.txt` (a SOURCE chapter, not a dramatic sequence). No sequence object. |
| SCENE | one continuous time at one place: goal, conflict, turn, exit state | director, 1st AD, script supervisor | no single boundary: blocking uses `scene_id`, the compiler a change of `(chapter_id, location)`, `take_chaining` also starts a scene on a time jump / transition / flashback change; so continuity can reset in one subsystem and continue in another |
| SHOT | one camera set-up: size, angle, lens, height, movement, who is in frame, what they do | director, DoP | `shots_manifest.json` shot (from `screenplay_compiler.compile_shots` after `director_pass`) |
| CUT | the join between two shots: where, how (cut, dissolve, J/L), why | editor | `transition_in` / `transition_out`, `master_assembler` (fades, dissolve, J/L dialogue stem) |

The upper three levels hold meaning; the lower two hold execution. Most AI-film defects come from the upper levels being
thin: a shot can be generated perfectly and still be wrong because nobody decided what the scene was for, which day it
is, or where the character came from.

---

## 2. Relations between units

Units are not independent. These relations cross levels and are the part a stateless generator cannot infer.

| Relation | What it is | Who keeps it on a human set | Failure in an AI film when nobody writes it down |
|---|---|---|---|
| Cause → effect | action A produces result B the audience must see or hear | director, editor | effect with no cause on screen (a man is suddenly bleeding), or cause with no visible effect |
| Setup → payoff | a planted object/line/gesture returns with meaning | writer, director | payoff with no plant (the scar matters but was never shown); plant never paid off |
| Relationship and status | who dominates, who owes whom, how that shifts per scene | director, actors | every two-shot played at the same flat status; reactions that ignore history |
| Knowledge state | who knows what, when; what the audience knows that a character does not (dramatic irony) | writer, director | a character reacts to news they have not heard; suspense lost because the audience was not shown the secret |
| Emotional state | each character's inner state entering and leaving each scene | actors, director | a man who was humiliated in the last scene smiles at the next; jumps of intensity with no cause beat |
| Parallel storylines | two lines of action that run at once and are intercut | writer, editor | intercut read as sequential; time order broken; cross-cutting with no rhythm |
| Time continuity | story day, time of day, elapsed time, season, weather | script supervisor, AD | day exterior cut against night exterior of the same evening; weather changes in a scene |
| Space continuity | where places are relative to each other, travel between them, screen direction of travel, what is visible from where | director, location manager, DoP | a character is in the kitchen, then in the barn, with no path; screen direction of a journey flips; window shows the wrong view |
| Character state | wardrobe, injury, dirt, wetness, held props, hair, carried over scenes until changed | script supervisor, costume, make-up | bandage appears and disappears; the towel over the shoulder comes and goes |
| Prop state and custody | where each story prop is, who holds it, what state it is in | props master, script supervisor | the cash is on the table after it was handed over; a mug from the kitchen shows up in the gym |
| Geography inside a scene | the axis, who stands where, entrances and exits, eyelines | director, DoP, script supervisor | speakers swap screen sides; a character appears in a wide where they were not; eyelines miss |

---

## 3. Stages, from development to delivery

Each stage: what a crew decides, what it produces, and the Muse stage that holds it today. "Muse today" names modules and
fields checked on `main`; the inventory carries the status per decision.

### 3.1 Development and script

Decisions: premise, theme, value at stake, protagonist's want and need, antagonist, structure (acts, midpoint, climax,
resolution), each scene's purpose, point of view, which facts the audience must learn and when, runtime.

Output: script; logline; beat sheet; scene list.

Muse today: the source is an SRT (narrated YouTube story). `srt_normalizer` turns it into beat skeletons; `preprod`
(LLM: prepare → condense → bible → chunks) turns story text into beats. Treatment fields (`theme`, `value_at_stake`,
`emotional_curve`, `motifs`, `restraint_rules`) exist in the preprod answer schema and are written to `treatment.md`
(not into the generated `story_bible.json`); `causal_state.read_treatment` scans `emotional_curve` for the
climax window when `treatment_v1` is on; shots inside the window are flagged `is_climax_closeup` whatever their size. There is no scene purpose / scene turn / POV field, and the climax
otherwise falls back to line length (`is_climax_closeup`).

### 3.2 Breakdown (1st AD, script supervisor, department heads)

Every scene is broken down into elements, each of which becomes a list, a schedule constraint and a continuity entry.

| Element | Crew question | Muse field today |
|---|---|---|
| Scene | number, INT/EXT, location, day/night, pages, story day | `scene_id` (chunk schema), `location`; no INT/EXT, no story day, no per-scene time of day |
| Characters | who is in it, speaking or not | `characters_present`, `speaker` |
| Extras / crowd | how many, doing what, featured or background | not modelled; crowd-like characters (`CHAR_STUDENT`) are treated as principals |
| Props | story props and their state | `props_ledger` (`keywords`, `state_tracking`), `prop_states` |
| Wardrobe | per character per story day, changes | `wardrobe_by_chapter` (per source chapter, not per story day) |
| Make-up / injury | wounds, dirt, sweat, age | not modelled; `take_chaining` derives wet/dirty/injury text per scene only |
| Location | which set, what part of it, what is visible | `locations[]` (`look_verbatim`, `set_facts`, `lighting_mood`, `color_mood`, `ambient_sound`); `location_graph_v1` in flight |
| Time of day | dawn/day/dusk/night per scene | `time_of_day_lock` per LOCATION (not per scene); `take_chaining` derives it per scene from text; `location_graph_v1` adds per-beat `time_of_day` + plate variants |
| Day/night continuity | story day count, elapsed time | not modelled |
| Weather | rain, wind, snow; continuity across a scene | `take_chaining` derives it per scene from text; no authored field |
| Vehicles | which, who drives, where it is parked | not modelled (regex `_VEHICLE` in `director_pass` only for fills) |
| Animals | which, what they do, handler limits | modelled as characters (`CHAR_DOG`), with an `axis_gaze` like people |
| Special effects / VFX | fire, smoke, screens, composites, set extensions | not modelled; screens/text banned by content rule (no readable text) |
| Stunts / fights | who does what, safety, how it is covered | not modelled; `causal_state.multi_action_warning` warns (it does not split) on two contact verbs |
| Sound | playback, special sound, off-screen sources | `ambient_sound` per location, `audio_mode` per shot |

### 3.3 Treatment and look (director, DoP, production designer)

Decisions: theme statement; emotional curve per scene and character; motifs (plant → payoff); colour script; shot
grammar tied to intensity; restraint rules; sound motif and silence plan; music policy.

Muse today: `treatment.md` (from the preprod answer); `treatment_v1` hands the climax window to the compiler (no per-scene
charge);
`lighting_mood` / `color_mood` per location (copied onto fill beats by `director_pass`); `world_rules.audio_policy`
now read by `master_assembler` (no-music policy honoured). Motif plants/payoffs, colour script per scene and the
intensity grammar are not consumed by any stage.

### 3.4 Pre-production

| Sub-stage | Crew decisions | Muse today |
|---|---|---|
| Casting / look | face, body, age, voice, wardrobe per character | `characters[].look_verbatim`, `anchor_image`, `turnaround_images`, `voice_profile`; anchors drawn in stage 2.5 |
| Location look and geography | which real place, how places relate (distance, direction, adjacency, travel time), what is visible from where, which parts are used | `locations[]` look + `set_facts`; master plate per location; reverse plates (blocking v2). Geography: `location_graph_v1` (in flight) |
| Blocking | where each person stands and moves in the set, marks, entrances and exits, who crosses where | `blocking.py` (`blocking_v1`/v2: marks-driven pair sides, group/move shot lints); no entrance/exit side field |
| Staging | how action is laid out for the camera: depth, foreground/background, who is hidden | `staging` (reaction / state_insert / source_action / omit), `opening_state`, `foreground_element` |
| Coverage plan | master, two-shot, singles, OTS, inserts, reactions per scene | `director_pass` fills (establish, listener, onlooker, arrival, time, prop_insert, movement, chain_step) + budgets (CU share, face share, runs) |
| Shot list | every set-up with size, angle, lens, movement, purpose | `shots_manifest.json` (framing, lens_mm, camera_angle, camera_motion, gaze, shot_role) — no per-shot intent field |
| Storyboard | key frames per shot | keyframes (stage 2.5), contact sheets |
| Animatic | timed boards with scratch sound | `cli animatic` |
| Schedule | order of shooting, cross-boarding by location/time of day | `lane_plan` (stills grouped by setup); not by time of day |

### 3.5 Production (camera and performance)

Decisions per shot: camera angle, size, lens, height, movement (and its motivation), the 180° axis, eyelines, screen
direction of movement, entrances and exits, how many people are in frame and who, background action, performance
(objective, beat change, subtext), continuity of state (props, wardrobe, injury, wet/dirty, position).

Muse today: framing/lens/angle per shot; axis locked per CHARACTER film-wide (`axis_gaze`) and checked by
`preprod_axis` (AXIS_MISMATCH, PAIR_FACES_AWAY) and preflight; `gaze` text; `opening_state` for the first frame;
`causal_state_v1` `state_in`/`state_out`; `take_chaining` per-scene continuity facts; `MAX_CAST_IN_FRAME=3` and 3-char
wide refs (blocking v2). Missing: camera movement as a directing decision (every farmer shot compiles `static`),
per-scene axis (it is per character), entrance/exit side, background action / extras, performance objective per beat.

### 3.6 Editing

Decisions: scene order and structure; intercut / parallel action; montage; time compression and ellipsis; match cuts;
J and L cuts; pacing and shot length; reaction placement; what is held and what is cut.

Muse today: shot order = beat order; `target_trim_duration_s` per shot; `transition_in`/`transition_out` (cut, fade,
dissolve, honoured by `master_assembler` on `main`); J/L dialogue stem (`build_dialogue_stem_with_jl_cuts`); scene
card overlays. Missing: intercut and montage as structures, match-cut planning, pacing tied to intensity.

### 3.7 Sound

Decisions: dialogue route per line (native, ADR, voice-over), voice per character, ambience bed per location, room tone,
foley for visible contacts, hard effects, off-screen action carried by sound, music spotting, silence, bridges across
cuts, mix and loudness.

Muse today: `audio_mode` (NATIVE_DIALOGUE / SILENT_ACTION / HYBRID_VO); `CinemaAudioEngine` (synthesized location
ambience, keyword foley, mood, `VoiceTimbreMatcher`); music policy from `world_rules.audio_policy`; J/L; loudness
target `LOUDNESS_TARGET_LUFS = -16.0` with `resolve_loudness_target`. Missing: a spotting plan (music in/out per
scene), off-screen sound events, sound bridges as decisions, a voice bible with reference clips.

### 3.8 VFX, grade, titles

Decisions: composites and screen inserts, clean-up (watermarks, gibberish text), one grade over the film and per-scene
colour shifts, titles and supers placed on the shot that shows the thing.

Muse today: `color_mood` per location and a master grade flag; supers via `scene_card_overlay`; story facts checked by
`story_fact_audit` (MISSING_CARRIER). Missing: VFX/screen-content plan (text is banned rather than planned),
per-scene colour script.

### 3.9 Delivery

Decisions: master spec, loudness on the encoded file, subtitles, stems, trailer/shorts/poster, metadata, archive.

Muse today: `master_assembler` + `delivery_packager` (`deliver` refuses without a matching `master_lock.json`, loudness
and stem gates), SRT from spoken lines, trailer/shorts/poster. Covered enough for this inventory; post QC is outside
the director scope.

---

## 4. Order of decisions (why the order matters)

1. Story meaning before shots: value at stake, scene purpose and turn, knowledge state. A shot list written before
   these is coverage without intent.
2. Geography and time before blocking: where places are, how people move between them, which day and hour. Blocking
   without geography produces teleporting characters; plates without time of day produce noon at midnight.
3. Blocking before coverage: the axis and the marks decide which singles and OTS exist.
4. Coverage before stills: the shot list decides which plates, references and keyframes are needed.
5. Continuity state before every clip: each clip receives the state it inherits (props, wardrobe, injury, light,
   weather, emotion) as visible facts.
6. Sound with the picture, not after: dialogue route and music policy shape shot design (lip-sync shots are expensive).
7. Edit decisions planned, not discovered: intercut, montage and ellipsis need shots designed for them.

---

## 5. What a generator must be told that a crew carries implicitly

A human crew shares one continuous world. A per-clip generator gets only its prompt and references. Everything below
must be written into data and delivered to each clip (prompt text, references, first frame) or it will be invented
fresh each time.

| Implicit on set | Must be explicit for AI | Where it should live |
|---|---|---|
| "It's still the same night" | story day + time of day + light direction per scene, carried to every shot | scene-level `time_of_day` (location_graph_v1 adds a beat field), plate variant |
| "He just walked in from the field" | where each character came from and how, and what that leaves on them (mud, sweat) | location graph travel edge + carried character state |
| "She's still angry" | emotional state entering the scene and its change in the scene | beat/scene emotional state, from treatment curve |
| "He doesn't know yet" | who knows which fact at this point | knowledge ledger per character |
| "Same bandage as yesterday" | injury, wardrobe, dirt and held props carried ACROSS scenes until changed | cross-scene character state ledger (take_chaining resets per scene today) |
| "The crowd is still there" | extras count, placement, activity, and whether they react | scene-level background action / extras field |
| "The barn is behind the house" | relative position, what is visible from where, screen direction of travel | location graph (`world_pos`, `adjacent`, `visible_from`, edges) |
| "We're on the left side of the line" | per-scene axis and side for every person, including re-crossings with a shown move | per-scene axis (today per character film-wide) |
| "He enters from the door, camera right" | entrance/exit side and door/landmark | beat field enter/exit side |
| "Music only at the end" | music policy and spotting per scene | `audio_policy` (now honoured) + a spotting list |
| "The phone call is heard from the other side" | off-screen voice source, channel (phone, TV), what is seen vs heard | dialogue source/channel field |
| "Meanwhile, at the academy" | parallel line id and the time relation between intercut scenes | sequence / intercut group |
| "This is the payoff of the scar" | motif plant/payoff ids and how each is shown | treatment motifs consumed per shot |
| "Hold on his face; the shot is about the silence" | shot intent and the emotional beat of the shot | shot intent field |
| "Camera pushes in because he realises" | camera movement with a motivation | camera_motion as a decision tied to intensity |
| "The dog is a dog" | animals and crowds are not principal actors (no face lock, no axis) | character kind (principal / animal / crowd) |

The inventory turns each of these into a decision row with its current status in Muse and in AFP/Flow.

## 6. One pipeline, one provider boundary (Owner direction 2026-11-26)

Everything before and after the video send is one shared pipeline: script → story bible → treatment → breakdown →
directing / blocking / coverage → shot list → location and character design → keyframes, and after the takes:
edit → sound → grade → QC → delivery. **Only video generation differs per provider** (Muse and Flow now; MiniMax,
Seedance later).

```
 shared pre-production                         per provider                     shared post
 script → bible → treatment → breakdown   ┌──────────────────────────┐   takes → QC → edit → sound
 → directing/blocking/coverage → shots  ─►│ adapter: prompt dialect, │─► → grade → master → delivery
 → design → keyframes                     │ submit / poll / download │
        ▲                                 └──────────────────────────┘
        └── capability registry (data): clip length range, max refs, frame roles, native dialogue audio,
            prompt length, moderation map, price, model-specific limits
```

**The provider-neutral shot package** (the only thing that crosses the boundary), one per shot:
shot id and intent; duration; framing (size, lens, angle, movement); in-frame cast with blocking sides; first / last
frame (path + sha) and references with roles (character, look, location plate, previous take); `audio_mode`
(native dialogue / ambient / silent / hybrid voice-over, the last with `voiceover_text`, as Muse `HYBRID_VO` is read by
`master_assembler.py:1205`) and the dialogue lines — several per shot allowed, each with speaker and one or more
addressees, as AFP `production/sections.py` already allows; continuity state in; the neutral prompt text. AFP already has the request half of this: `film_pipeline/providers/request.py`
`GenerationRequest` (prompt + sha, duration, aspect, tier, `first_frame`/`last_frame`, `references[]` with roles,
`audio_mode`).

**The adapter** (thin, per provider): turns the neutral package into the provider's prompt dialect (tags, length,
phrasing), submits, polls, downloads, and maps raw outcomes onto the five normalized results (NOT_SUBMITTED,
REJECTED_POLICY, PROVIDER_FAILED, AMBIGUOUS, PASSED); for a batch provider the mapping is per slot and keeps what
recovery needs (account, chat URL, result zip). The interface exists: `film_pipeline/providers/base.py`
`VideoProvider` (`capabilities`, `preflight`, `submit`, `poll`, `fetch_outputs`, `cancel`), with `FlowUiAdapter`,
`OpenAIVideosAdapter` (Vilao) and `MiniMaxAdapter`. The signature is not uniform yet: `FlowUiAdapter.submit` also
needs a keyword-only `prompt_file` (`flow_ui_adapter.py:144`), and AFP production builds the argv itself and calls
`.send()` through a runner (`production/generate.py`), so a plain `submit(request)` call would fail on Flow today.
Muse does not use the interface at all and has two send paths: the production lane path
(`pool_runner.py:272` → `core/lane_producer.run_lane_videos` → `engine._lane_send_async`, `lane_producer.py:1434`,
with broker lease guard, `PENDING_SEND` checkpoint and custody of held child takes) and the standalone path
(`pool_runner.py:425` → `core/parallel_pool_engine.run_videos`). Both end in
`core/headless_muse_client.HeadlessMuseClient.generate_videos_batch` (batches of up to 6 shots per account, not one
job per shot); recovery is `recover_result_zip` (`headless_muse_client.py:1204`). AFP's `production/muse_gateway.py`
already hands Muse a packet that embeds `GenerationRequest` and registers returned takes with `provider="muse"`.

**The capability registry** is data (`film_pipeline/providers/registry/{flow,minimax,vilao}.json`, loaded by
`providers/capability.py`; e.g. Flow Omni 1.2 Flash `duration_s` [3, 15], `max_refs` 0 on the start-frame route,
`native_audio` true). There is no Muse entry yet; Muse limits live in code and memory notes (6 shots per batch,
200 per day, reference portrait keeps type not face; "no talking from a first-frame still" is a quality note, not a
hard limit — Muse compiles and sends `NATIVE_DIALOGUE` with a first frame today, `batch_packager.py:264`, `:305` — so
it belongs in the registry as a generability warning, not a preflight block). Pre-production reads the
registry to rate generability per (provider, model) — AFP already keys ratings that way
(`drama/generability.rate_shot(decl, provider, model)`) — while the directing logic itself stays shared.

**What changes in the stage map above:** stages 3.1–3.4 and 3.6–3.9 are shared and must not import a provider;
stage 3.5 (production) splits into a shared part (the shot package, keyframes, generability against the registry)
and the adapter. Today both stacks implement most shared stages twice — the inventory's Muse and AFP/Flow columns
show where.
The migration (Muse core as the base, AFP pieces ported, a `MuseAdapter` behind `VideoProvider`, `registry/muse.json`)
is batch U of `DIRECTING_GAP_ROADMAP.md`.

## 7. Entities across the levels: persona (P) and world (W)

The five levels say *when* a decision is made. Two kinds of entity run through all of them: the people (persona) and
the things and places (world). A crew keeps both in a few standard documents; each maps to one light home here.
Rows and evidence: inventory sections P and W.

### 7.1 Persona — the character bible a crew uses

| crew practice / document | who keeps it | what it holds | Muse home (lightest) | inventory |
|---|---|---|---|---|
| character bible; actor prep (given circumstances, objective, obstacle) | writer, director, actor | 4–6 observable trait lines (temperament, physicality, gait, mannerisms, tells); want / need; arc | bible `traits` (new field) appended to the character line in frame; `arc` one line per lead (P2) | P01, P02 |
| director's notes to actors (playable actions) | director | how emotion shows or is hidden ("anger: goes still, never shouts") | one bible line per character, fills the beat `performance` when the beat names only an emotion | P04 → H16 |
| listening / reaction notes; editor's reaction cutting | actor, editor | 2–3 reaction rules per character | bible `reaction_rules` → default `visible_behavior` of reaction / listener shots | P05 → S12 |
| voice bible / casting | casting, sound | one locked voice, reference take | `voice_profile` (already in every spoken-line instruction) + reference take id | P06 → F12 |
| dialogue polish, dialect coach | writer, coach | vocabulary, register, what the character never says | review checklist line when a line is split or tightened (lines are source text) | P03 |
| actor prep: relationships, status | director, actors | who is above / below whom, and when it shifts | one line per pair (P2) | P07 → Q11 |
| costume / makeup continuity sheets | costume, makeup, script supervisor | age, injury, dirt, wet, wardrobe per story day | `wardrobe_by_chapter` + `character_state` carried like props | P08 → Q08, F11 |
| script supervisor and director review | script supervisor | "would she do that?" | one line in the creative-review PERFORMANCE item | P09 |

Deliberately left out: a psychology model, per-emotion matrices, generated backstory. A crew does not hand an actor a
matrix; it hands a few observable notes, and the generator can only act on observable notes.

### 7.2 World — breakdown sheet, prop list, location pack

| crew practice / document | who keeps it | what it holds | Muse home (lightest) | inventory |
|---|---|---|---|---|
| location list, scout pack, floor plan | production designer, location manager | look, geography, time variants | bible `locations` + `location_graph_v1` (in flight) | W01 → F13, Q03–Q05 |
| prop list, hero-prop photos | property master | owner / holder, size, look, state per scene | `props_ledger` + `holder` per state; size words in `description` | W02 → Q09 |
| timeline, scene outline | script supervisor, writer | event order, cause → effect, story day | beats order, causal state, `chain_step` | W03 → Q14, Q02 |
| backstory / reveal list | writer | off-screen events, who saw them, who knows | fact carrier audit + beat `reveals` | W04 → F10, Q10 |
| breakdown sheet: animals, picture vehicles | 1st AD | kind, wrangler, continuity | character `kind`; props_ledger kind (P2) | W05 → F15, S22 |
| breakdown sheet: weather / SFX | 1st AD | rain, wind, heat per scene | scene `weather` (P2) | W06 → S05 |
| background breakdown, extras casting | 1st AD | count, look, activity, local norms | scene `extras` line (P2) | W07 → S09, S17 |
| research pack; technical / legal advisor | production designer, advisor | place and era: signage, food, speech, court procedure | one `world_rules.setting` line in every plate / keyframe prompt + a review checklist line (P2, after F14) | W08 |
| story points; graphics department hero documents | script supervisor, graphics | money, numbers, documents the audience must get | `story_fact_audit` carrier check; text by subtitle / insert | W09 → F10, H23 |

Farmer counts behind these rows (dry pass, `DRY_GAP_PASS_FARMER_FULL.md` §P/W): 13 characters, 0 with any trait
field; 105 of 193 silent cast beats with no expression cue; 16 props without holder or size; 117 of 198 story facts
without a carrier; 33 legal-procedure, 37 crowd, 18 off-screen-event beats.
