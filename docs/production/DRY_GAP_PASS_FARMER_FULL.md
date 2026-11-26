# Dry gap pass — full farmer script

A deterministic dry run of the whole farmer script through Muse, to measure where the script needs a director
decision and whether the pipeline produced the data for it. Row ids refer to `DIRECTOR_DECISION_INVENTORY.md`.

- Code: `main` at `324f8d44` (2026-11-26).
- Source: farmer English SRT (full story, 58.6 min) + the authored `projects/farmer25` beats (313) and story bible,
  copied to a scratch project. `projects/` was only read.
- Scratch: `D:/film-work/_dry_inventory/farmer_full/` (flags `director_pass`, `causal_state_v1`, `treatment_v1`,
  `blocking_v1`, `take_chaining_v1` set to true in the scratch bible).
- Scan tool: `D:/film-work/_dry_inventory/tools/dry_gap_scan.py` (regex over beats + manifest; counts are
  approximate, the words it matches are listed in the script). Output: `farmer_full/dry_gap_scan.json`.
- No LLM, no keyframes, no sends, no spend. D: free space stayed ≥ 7 GB (floor 5.4 GB).

## Commands and short output

Run from the worktree root with `PYTHONPATH=src PYTHONIOENCODING=utf-8`, `D=D:/film-work/_dry_inventory/farmer_full`.

| # | command | rc | short output |
|---|---|---|---|
| 1 | `python -m muse_studio.cli normalize-srt "<farmer SRT>" --output $D/beats_norm.json` | 0 | 140 skeleton beats, 3517.52 s |
| 2 | `python -m muse_studio.cli srt-audit $D/beats.json --srt "<farmer SRT>"` | 0 | passed, ratio 0.44, 0 errors |
| 3 | `python -m muse_studio.cli compile $D --beats $D/beats.json --cinematic-cutaways` | 0 | 353 shots from 313 beats; CAUSAL_NO_OPENING_STATE 14, SHORT_LINE_LONG_WINDOW 12, STATE_FIRST_AT_CHANGE 3; adapted SRT 259 cues |
| 4 | `python -m muse_studio.cli preprod review $D --code-only` | 6 | HARD 37 (OPENING_STATE_UNLISTED_CHAR 25, PROP_AFTER_REMOVAL 10, MUST_SHOW_UNSHOWN 1, LOOK_TOKEN_DRIFT 1); WARN 60 (LEAD_FACE_UNVERIFIABLE 58, REVERSE_OTS_SWAP_RISK 2) |
| 5 | `python -m muse_studio.cli preflight $D --no-srt-gate` | 1 | HARD 336 (MISSING_REF_FILE 309, MISSING_ANCHOR_FILE 13 — expected before stills; PAIR_FACES_AWAY 14 — real); warnings 29; kf_staging 19; framing_gate 63 (MARK 48, RESTAGE 14, LEAD_LOOK_HEAD_DOWN 1); director_pass warnings 38. `srt_gate: SKIPPED_BY_FLAG` |
| 6 | `python -I D:/film-work/_dry_inventory/tools/dry_gap_scan.py $D "<farmer SRT>" $D/dry_gap_scan.json` | 0 | counts below |
| 7 | `python -I D:/film-work/_dry_inventory/tools/pw_counts.py $D > D:/film-work/_dry_inventory/farmer_full/pw_counts.json` | 0 | persona / world counts, section "P / W counts" |
| 8 | `PYTHONPATH=src python tools/story_fact_audit.py $D --out D:/film-work/_dry_inventory/story_fact_audit_farmer.json` | 0 | 117/198 facts without a carrier (37 money / deadline / stake) |

Director pass report (`$D/director_pass_report.json`): 40 fills (establish 17, arrival 13, listener 5, time 3,
onlooker 1, prop_insert 1, movement 0, chain_step 0 — 4 chain_step rejected because the drafter is off), fill ratio
0.128; 88 beats adjusted (57 "WS: identity by costume"); findings 64 → 38 after the pass. Blocking report: 18
warnings (SINGLES_RUN 11, MOVE_SHOT_MISSING 6, GROUP_SHOT_MISSING 1).

## Stages skipped (need an LLM or a send)

| stage | why skipped |
|---|---|
| `preprod prepare / condense / bible / chunks` | LLM calls; the authored farmer25 beats and bible were used instead. Consequence: S02 (chunk scene split) and F14 (world_rules rebuild) are not exercised by this pass — they are code facts, see D2 |
| `preprod review` lenses (non `--code-only`) | LLM |
| director_pass drafter (`chain_step`, free fills) | LLM; deterministic fills only |
| `pool_runner keyframes`, animatic on real stills, `pool_runner videos`, `qc-audit`, `assemble`, `deliver` | need stills/sends; out of scope (no spend) |

## Need vs produced, per inventory row

"Need" = where the script asks for the decision. "Produced" = what the pipeline wrote for it.

| row | script needs it | pipeline produced | gap |
|---|---|---|---|
| Q02 story day | 13 SRT time cues ("that night" 4, "three days later" 3, "tonight" 2, "next morning" 1, …) | no `story_day` field | 13 of 13 jumps unencoded |
| Q03 / S04 time of day (IN-FLIGHT) | cues in 157 of 353 beats; 7 locations seen day and night (ACADEMY, BARN, FAIR_STAND, FARMYARD, FARM_FIELD, KITCHEN, +1); 3 scenes mixed (B301, B313, B504) | `time_of_day_lock` on 0 of 13 locations; shot continuity time_of_day: night 162, None 107, afternoon 33, morning 28, dusk 9; 20 day/night flips in story order | 107 shots with no time of day; one plate per location |
| Q04 travel (IN-FLIGHT) | 69 character trips over 41 routes (57 location changes, 61 scene runs, 13 locations) | 13 arrival fills, 0 movement fills | 26 trips with no travel shown (e.g. Andre FARMYARD→FARM_FIELD @B206, GENERAL_STORE→SHED @B216, Bryce ACADEMY→FAIR_STAND @B313) |
| Q06 / S19 intercut, phone | 8 parallel/screen beats (B306, B332, B334, B403, B502, B521 …); 13 A-B-A location patterns; 8 phone/off-screen beats | contract mode detects phone/remote; no strand field | strands not tracked |
| Q08 character state | injury in 22 beats (Andre 4 scenes, Bryce 3); wet/dirty 16 (Andre 7); wardrobe change 4 (Bryce 3) | `take_chaining` carries wet/dirty/injury per character (regex, `take_chaining_v1`, video chain only); keyframe state is props-first; `wardrobe_by_chapter` | no story clock: injury never heals, "three days later" keeps the same state; keyframe state comes from `causal_state` (props + explicit `CHAR_*` overrides only) |
| Q09 prop custody | 13 of 16 props span ≥ 2 chapters | `state_tracking` text; PROP_AFTER_REMOVAL 10 | 10 HARD: PROP_CASH_STACK removed at B331, "bills" again at B415/B417 (other money or a real error — the ledger cannot tell) |
| Q10 knowledge | 29 knowledge-shift beats (learns, finds out, reveals …) | none | 29 unencoded |
| Q13 setup → payoff | must_show rows of the bible | MUST_SHOW_UNSHOWN 1 (courtroom laptop evidence + sling falling, best overlap 43 %) | 1 HARD; scar plant (B510) → payoff (B603–605) not linked |
| Q14 cause → effect | — | director_pass findings after the pass: CHAIN_ACTION_WITHOUT_SETUP 21, CHAIN_ACTION_WITHOUT_RESULT 8, CHAIN_SETUP_WITHOUT_ACTION 4 | 33 open; deterministic `chain_step` covers a recognised finished action only (0 accepted here); the 4 setup-without-action rejects need the drafter |
| S06 axis | 102 beats with 2 people, 7 with 3 | PAIR_FACES_AWAY 14 (S207/S227 Andre vs CHAR_DOG, S304 Bryce vs CHAR_STUDENT); REVERSE_OTS_SWAP_RISK 2 | 14 HARD; part are animals/extras in pair checks (F15) |
| S09 crowd / extras | 95 beats with crowd words; one scene with 8 named people (B901) | no extras field; only CHAR_STUDENT is crowd-like | 95 beats with no extras data |
| S10 / H07 entrances, exits, direction | 23 entrance beats, 17 exit beats | no side field; MOVE_SHOT_MISSING 6 | 40 unencoded sides |
| S13 addressee | 98 dialogue beats; 42 with ≥ 2 present | `addressee` 0, `listener_anchor` 0, beat `gaze` 0; contract string on 313 | 42 lines with no explicit addressee on the authored route (the preprod route would default to the first other person present) |
| S15 sound cues | 6 diegetic music beats, 38 weather beats with sound | `sound_cues` not reached by the compiler | not carried |
| S21 fights | 23 fight beats | generability rating only | no breakdown rule |
| S22 vehicles / animals | vehicles 15 beats, animals 8 | CHAR_DOG as a character; no vehicle id | no look lock for vehicles |
| F02 climax | treatment climax | `is_climax_closeup` true on 39 shots (with `treatment_v1` this is climax-window membership, not a close-up count) | device not reserved |
| F06 / H04 camera motion | travel, arrivals, climax | `camera_motion` static 353/353, `allow_camera_motion` False 353/353 | no native camera motion; post adds push-in/drift/handheld by framing (`master_assembler`), not by story |
| F15 character kind | 1 animal character | animals excluded from lead face, not from pair axis | 2 false PAIR_FACES_AWAY |
| H15 opening-state cast check | possessives in opening states | OPENING_STATE_UNLISTED_CHAR 25 | false positives ("Bryce's" matches "Bryce's student", B106, B323) |
| H20 / S17 foreground, background | — | `foreground_element` 0, staging 0 | none produced: the OTS foreground path exists on the preprod route only |
| H22 duration | lines and actions of many lengths | 5 s × 255, 10 s × 98; SHORT_LINE_LONG_WINDOW 12 | planned 32.7 min vs source 58.6 min |
| S18 transitions | 13 time cues, 10 chapters | transition_in cut 330, fade 22, fade_in 1 | not tied to time jumps |
| H13 / S05 weather | 38 weather beats | continuity weather None 140, indoors 118, overcast 81 | 140 shots unset |
| F07 music | bible `audio_policy`: "native clip audio only; no music; …" | `resolve_music_policy` → none | COVERED |
| H01 sizes | — | ECU 2, CU 41, MCU 62, MS 87, OTS 19, TWO 24, MWS 18, WS 97, EWS 1, INSERT 2 | — |

Other counts from the scan: people per beat 0:44, 1:200, 2:102, 3:7; narration-only beats 161; flashback words 2
(`is_flashback` 0); screens/text/documents 173 (noisy match); money 13.

## P / W counts (persona and world entities)

From commands 7 and 8. Regex counts (marked ~) over-match; they size the exposure, they are not defects. Inventory
rows in the last column.

| measure | farmer | row |
|---|---|---|
| characters / with any trait field (personality, traits, speech_style, mannerisms, want, need, arc, reaction_rules, relationships, backstory, expression) | 13 / **0** | P01, P02 |
| characters with `voice_profile` / mean length | 13 / 6.3 words (one line) | F12, P06 |
| characters with `wardrobe_by_chapter` | 4 of 13 | P08 → Q08 |
| speaking characters (lines) | 11 (Bryce 38, Andre 28, Tamara 7, Deborah 6, Jaylen 5, Pastor 3, Gavin 3, Judge 3, Dale 2, Sarah 2, student 1) | P03 |
| dialogue lines / with subtext / with a listener present (a reaction is needed) | 98 / 98 / 98 | P05, S12 |
| speaking pairs (relationships exercised) | 25 | P07 → Q11 |
| silent beats with cast / with an expression cue in action or opening state (~) | 193 / 88 → **105 without** | P04, H16 |
| narration beats naming an emotion or trait (~) | 10 | P04 |
| props / fields | 16 / id, name, description, keywords, state_tracking (no holder, size, sound) | W02 |
| prop state changes (~, text differences) | 106 | W02 → Q09 |
| locations / with `time_of_day_lock` / with `ambient_sound` | 13 / 0 / 13 | W01 |
| off-screen or past-event narration beats (~) | 18 | W04 |
| animal / vehicle beats (~) | 8 / 16 | W05 |
| weather beats (~) | 14 | W06 → S05 |
| crowd / extras beats (~) | 37 | W07 → S09 |
| legal-procedure beats (~) | 33 | W08 |
| document / money-number beats (~) | 26 / 23 | W09 |
| story facts without a carrier (`story_fact_audit`) | 117 of 198 (37 money / deadline / stake; first: S103 NUMBER "800", S201 DEADLINE "Six weeks") | F10, W09 |

Observed defects (lessons) behind the P1 entity rows: L23, L28, L29 (performance by default), L74 (wrong listener),
L15, L44, L50, L75 (props). None of the culture / court, off-screen-event or crowd counts has a logged defect yet.

## What this pass does not prove

- No picture was made: every "visible defect" above is predicted from data, not seen.
- Regex counts over-match (screens/text especially). Treat them as orders of magnitude.
- The preprod fast route (where S02 and F14 bite) was not run.
