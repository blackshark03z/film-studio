# WP G7b design: director_pass / blocking mediums (2026-11-28)

One flag: `world_rules.gap_g7b_v1` (JSON `true` only; absent / false / "true" / 1 = OFF). Helper
`director_pass.gap_g7b_enabled(bible)`. Flag OFF: no new branch runs and the report has no `insert_validator` key;
`test_flag_off_is_byte_identical_to_the_base` compares a sha256 of `run_director_pass` (arrival + listener fixture, three
rule sets, flag absent and `false`) with a digest taken before the change.

Files owned and touched: `src/muse_studio/core/director_pass.py`, tests `src/muse_studio/tests/test_gap_g7b_v1.py`.
`blocking.py` needed no change. The location-overlay code is `screenplay_compiler.py` (the automatic `scene_card_overlay`
from the location name) with the boundary rule in `src/studio_face/scene_boundary.py` (not edited here).

## Items 1-4 (NEXT-9 a-d): ALREADY_FIXED
The four Mediums were closed by `9923c348` ("fix(next9): close the OPEN Codex Mediums") before G7b started. For each
item `test_gap_g7b_v1.py` re-runs the Codex scenario through the real stages (`compile_shots(..., cinematic_cutaways=True)`
for a, `run_director_pass` + compiler + `scene_row_review` + `take_chaining` for b/c, `blocking.resolve` for d). Evidence
that the tests are real: the same file run against `git archive 9923c348^` fails 7 of 13 (a, b, c, and d for `S`/`S~2` and
`SC1`/`SC1~2`, directed and not); on this base all 13 pass.
- a `blocking.resolve`: `authored_keys` keeps the first beat that records `authored_scene_id` (a staging cutaway has none).
- b `scene_boundary.py`: a `chain_step` fill before a time-jump anchor shares the anchor's scene.
- c `screenplay_compiler.py`: auto location cards are marked non-authored, so `scene_boundary` does not treat them as breaks;
  an authored card with the same text still splits.
- d `blocking._authored_scene`: exact source identity (`authored_scene_id`), no numeric-suffix guessing. `SC1` vs `SC12` and
  `S` vs `S~2` never share blocking.

## L86 arrival insert vs the opening state (flag-gated)
Defect: `__dp_arrival1` says "X walks into the porch alone and stops" but the insert's own still (cast = [X]) and the
anchor's approved still already hold X in place, so the take adds a second copy or a stranger. The planner only emits an
arrival when the anchor does NOT show the arrival, so the contradiction is built in.
Rule, `director_pass._validate_inserts` (runs after fills and line splits, before `a1` inheritance and `findings_after`):
- blocking (`blocking_v1`) already holds the actor in the scene before the anchor (authored `scene_blocking.present`, anyone
  carried in, minus the previous beat's `exits`): the insert is DROPPED, recorded in `rejected` and `insert_validator`.
- otherwise the entrance is REWRITTEN to an in-place action ("X is already in Office, still, in the same place and posture
  as in the next shot, looking ahead, alone in frame."); `director_pass.entrance_rewritten=True`; `added` is updated.
Only class `arrival` (inserted, one actor, entrance verb) is touched. The `movement` / `travel` fills (an actor really
crossing between places) are out of scope.

## L89 silent reaction insert (flag-gated)
`__dp_listener*` / `__dp_turn_listener*` (class `listener`) must carry no `speaker`, `dialogue` or `narration`, and the action
must say the character does not speak (`does not speak`, `never speaks`, `says nothing`). The stock text said only "without
speaking ... mouth closed", which a model read as a cue; the validator appends "<Name> does not speak and says nothing." and
clears the fields. `line_split` shots (class `line_split`, which do carry the rest of a line) are not touched.

## Not covered / follow-up
- QC-side person count vs `characters_present` and silent-window salvage (L86/L89 second half) belong to `film_qc_engine`
  (G7a / lane), not this file.
- Real s3 inserts (`S003/S006/S011__dp_arrival1`) are not regenerated: the validator changes the next director pass only.

## As built
- Items 1-4: ALREADY_FIXED (regression tests only). Items L86 and L89: FIXED behind `gap_g7b_v1` in `director_pass.py`
  (`gap_g7b_enabled`, `_validate_inserts`, `_present_before`; report key `insert_validator`).
- Tests: `src/muse_studio/tests/test_gap_g7b_v1.py` (21). Wider run, 21 director_pass / blocking / scene_boundary / g2 /
  line_split / chain-fill modules + `tests/test_scene_boundary.py` + `tests/test_m3_import_boundary.py`: 876 passed.
- Deviation from the brief: item 1-4 need no flag (already on the base behind `scene_boundary_v1`); only L86/L89 use `gap_g7b_v1`.
