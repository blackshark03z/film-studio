# WP G1 "authoring fields" — design and what shipped (2026-11-28, base 7e5bfa18)

Flag: `world_rules.gap_g1_v1` — JSON `true` only, default OFF. Items: F04 Q12 S22 S21 S05 H24
(evidence: `GAP_S2_REMEASURE_20261128.md`). Status: implemented, offline tests only. Not run on a real film; no model
answer, Muse or Flow send.

## Shape of the change
- `src/muse_studio/core/gap_g1.py` owns the rules: `enabled(bible)`, findings, ops, carry resolvers. It imports
  `persona` (and `blocking` lazily for scene keys).
- Thin flag-guarded hooks: `preprod.py` (bible rules/schema/validate/build, `treatment.md`), `preprod_review.py`
  (rows + checks version), `preprod_director.py` (ops, attrs, state seeding, task block), `location_graph.py` (variant
  object, plate weather, light review row; it has its own inline flag check), `take_chaining.py` (weather precedence),
  `screenplay_compiler.py` (+6 lines: Q12 cue, S05 weather stamp).
- No edit to blocking.py, director_pass.py, causal_state.py, ref_pack.py, keyframe_composer.py, studio_face/,
  lane_runner.py, master_assembler.py.
- Review rows are added in `review_gate` (`preprod_review._g1_rows`), not inside `code_checks`.
- `insert_bridge` copies `time_of_day` from the scene it joins (flag ON), so a split night beat stays night.
- Director ops `motif`, `scene_weather`, `add_prop` exist only with the flag. A replayed patch that holds them does
  nothing once the flag is off.

## Severity
| Finding | Severity |
|---|---|
| `BODY_ACTION_MULTI_BLOW` (S21), `ENTITY_LEDGER_FIELDS`, `ENTITY_NOT_IN_LEDGER` (S22) | HARD |
| `MOTIF_*` (F04), `WEATHER_UNAUTHORED` (S05), `LOCATION_LIGHT_SOURCE_MISSING` (H24) | WARN |

A HARD finding cannot be waived: for a false positive the director rewords the beat (`set`) or sets the prop's `kind`
to `"object"`.

## F04 motif plant/payoff
- Flag ON: `build_story_bible` copies `treatment.motifs` to `story_bible.motifs[] = {motif, plant, payoff, plant_beat?,
  payoff_beat?}`. A row without plant and payoff stays, so review reports it.
- Findings `MOTIF_NO_PAYOFF`, `MOTIF_NO_PLANT`, `MOTIF_UNMAPPED`, `MOTIF_ORDER`.
- Op `motif {index, plant?, payoff?, plant_beat?, payoff_beat?}`. `finish` writes `treatment.md` from the patched
  `bible.motifs`.

## Q12 emotion_in / emotion_out
- `character_state[window]` attrs accept the two keys (`CHAR_ATTRS` unchanged; the causal ledger ignores them).
- `emotion_carry`: a beat window's `emotion_in` applies to that beat; `emotion_out` carries on until another window
  sets one; a chapter window applies at the chapter's first beat.
- Cue in the persona-cue block, so it needs `persona_v1` or `craft_s2_v1`. Precedence: authored `performance` /
  `visible_behavior` > carried emotion (the `emotion_line` behaviour, else `carrying <emotion>`) > text-matched cue
  (`gap_g1.derived_cue`). With `craft_s2_v1` the beat's own `emotion` still comes first. No carried cue on a
  listening shot.

## S22 vehicle / animal ledger
- `props_ledger[]` gains `kind` (`object|vehicle|animal`), `look`, `state`; answer validation rejects a vehicle/animal
  without them. For vehicle/animal `description = look`, so the compiler's prop detail repeats it in every matching shot.
- `ENTITY_LEDGER_FIELDS`, `ENTITY_NOT_IN_LEDGER` (once per noun, first uncovered beat; quoted dialogue, "hot dog",
  hyphen compounds and food — "fried chicken", "eats pork"-style context for chicken/pig/goat/sheep/cow/ox/buffalo —
  excluded). A ledger entry covers a beat only in its `locations` (the compiler's rule); the finding names the entry
  that lists other locations. Fix: op `prop` (`prop_id`, `kind/look/state`) or `add_prop {id, name, kind, look, state,
  keywords}`.
- `seed_entity_states`: the authored `state` becomes `state_tracking` at the first beat naming the entity (whole word,
  in the prop's `locations`), also when `state_tracking` exists, unless one of its windows already applies at or
  before that beat.
- The nouns are a fixed English list; an unlisted vehicle or animal is not detected.

## S21 one blow + reaction per shot
- Counts blow verbs outside quotes. Sure verbs (punch, slap, kick, shove, ...) are ignored when only an object follows
  ("kicks the door"); ambiguous verbs (hit, swing, lunge, ...) count only with a person/body target close by.
- A swing / lunge directly followed by its contact ("swings his fist and punches him") is one blow, unless a
  miss / "again" / sentence break or another actor comes between. "swings at him" is an attempt of its own. The
  receiver's recoil (flung back, arms flailing, slammed into a wall, "to keep his balance") is no second blow.
- Fix: `set` the beat to the first blow + reaction, `insert_bridge` for each further one. Word heuristic: it can miss
  a blow told without a listed verb.

## S05 authored weather
- `bible.scene_weather = {scene_key: text}` (op `scene_weather`) or `time_variants[v].weather`.
- take_chaining precedence: `continuity.weather` > scene weather > variant weather > keyword inference > indoors >
  inherit. `DERIVATION` unchanged.
- `WEATHER_UNAUTHORED` per outdoor scene. The plate `Weather:` line needs `location_graph_v1`; it reads the
  `authored_weather` the compiler stamps on each shot (same precedence as the video), names none when the shots of one
  variant disagree, and falls back to the variant's weather for a manifest without the stamp.

## H24 light source / practicals
- `time_variants[v]` may be `{light, source, practicals[], weather}`; composed to `<light>; motivated by <source>;
  practicals: a, b`, carried by `lighting_for` into still, video and variant plate prompts. Needs `location_graph_v1`.
- `LOCATION_LIGHT_SOURCE_MISSING` once per used location variant without source and practicals.

## Tests
`src/muse_studio/tests/test_gap_g1_{motif,emotion,entity,combat,weather_light,flag_off}.py`. `_flag_off` compares a
fixture carrying all G1 data with the stripped fixture: manifest shots, KF plan and plate plan (flag absent / false /
"true" / 1), review rows and checks version (false). It also checks the bible task is the same with the flag false or
absent, and that G1 ops are rejected without the flag.

## Codex review r1 (2026-11-28)
Fixed: blow wind-up / recoil, food nouns, emotion precedence, seeding with existing tracking, ledger locations, plate
weather precedence, bridge time_of_day. WONTFIX: `code_version()` hashes every `core` module by design (a code change
re-runs finish + review for `mf_pipeline_v2` films; `test_wp_mf2_preprod.py::test_fingerprint_carries_the_code_version_only_with_the_flag`).

## Open
- Not exercised with a real model: whether it fills the new fields from the prompt rules, and how often the S21 / S22
  word heuristics fire falsely on a real script.
