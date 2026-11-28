# WP G3 "compiler + refs" — design (flag `world_rules.gap_g3_v1`, default OFF)

Status: IMPLEMENTED (2026-11-28) on branch `claude/gap-g3-compiler-6c82bc`; see "As built" below. Original design text kept.
Owned files: `causal_state.py`, `screenplay_compiler.py`, `ref_pack.py`, `keyframe_composer.py`.
Not touched: `preprod*.py`, `blocking.py`, `director_pass.py`, `studio_face/`, `lane_*.py`, `master_assembler.py`.

## Invariants
- Flag key `GAP_G3_FLAG = "gap_g3_v1"`; read with `world_rules.gap_g3_v1 is True` (same style as `_flag` in
  `causal_state.py:48`). OFF => every compiled prompt, manifest field, ref prompt and warning list is byte-identical.
- Golden test: compile the same fixture bible/beats with the flag absent and with `gap_g3_v1: false`, and against a copy of
  main's compiler (monkeypatched-off helpers, as `test_insert_prompt_face_free.py` does); outputs equal.
- Every item has a test that fails when the item's code is removed (listed per item).
- Edits stay in new small functions + one-line guarded call sites, so G1's emotion/weather/light carry in
  `screenplay_compiler.py` merges without overlap.

## F03 — chapter charge curve biases size and rhythm
**Gap.** `causal_state.py:478` reads `emotional_curve` rows only when the row's JSON text contains "climax"
(`_climax_from_json`); markdown path the same (`:496`). The row's other content (`note`, chapter) is dropped, so the film
has one peak and no per-chapter intensity. Schema in `preprod.py:554`: `emotional_curve: [{"chapter_id", "note"}]`
(no number), so a charge has to come from an optional number or from the note's words.

**Change (`causal_state.py`, new functions only).**
- `chapter_charge(data_or_text) -> Dict[str, float]`: per `chapter_id` (or `CHn` found in a markdown curve line) a charge in
  0..1.
  - numeric field `charge | intensity | tension | level` on the row: <=1 as is, <=10 -> /10, <=100 -> /100;
  - else lexicon on `note` (case-insens.): peak/climax/breaking/devastat/explod -> 1.0; confront/rupture/fear/rage/dread
    -> 0.8; tense/rising/uneasy/doubt/anger -> 0.6; calm/quiet/tender/settle/release/relief/resolution/rest -> 0.2;
    no match -> chapter absent (no bias, never guessed).
- `read_treatment` gets one extra key `charge` (dict) and `charge_peak` (chapter ids with the max charge, only when
  max >= 0.8 and no climax was found); added only when `gap_g3_v1` is passed in (`read_treatment(..., charge=True)`), so
  the OFF return dict is unchanged.
- `charge_band(charge) -> "high" (>=0.7) | "low" (<=0.3) | "mid"`.

**Consumer (`screenplay_compiler.py`, guarded by `gap_g3_on`).**
1. Rhythm: in the silent-clip trim, when the trim comes from the default (no authored `target_trim_duration_s`),
   `high` -> trim `min(trim, 6.5)` (tighter), `low` -> `max(trim, 8.5)` when the long-use path applies (breathes).
   Implemented as a post-step `_charge_trim(trim, band, authored)` after `_silent_clip_plan`, never inside it; authored trims
   win; short-use trims (3.5) are untouched.
2. Size: the compiler only defaults framing (`b.get("framing") or "Medium Shot"`, `screenplay_compiler.py:1145`). Under the
   flag a beat with NO authored framing takes `Medium Close-up` in a `high` chapter and `Medium Wide Shot` in a `low`
   one. An authored framing is never changed.
3. Size mismatch WARN (to `causal_warnings`, never blocks): `CHARGE_SIZE_MISMATCH (<beat>)` when a `high` chapter has no
   close/medium-close shot at all, or a `low` chapter opens on an Extreme Close-up. Per chapter, one line.
4. Climax: with `charge_peak` and no treatment climax, `is_climax` (`:1757-1762`) uses the peak chapter, so a curve that
   never says the word "climax" still produces a climax close-up.
5. Director_pass is G2's file; the new `chapter_charge` / `charge_band` are public so a later WP can read them there.

**Tests (new `test_gap_g3_charge.py`).**
- numeric and word-only curve rows parse to the expected charges; a row with no signal is absent.
- compile fixture, flag ON, `high` chapter: unframed beat -> "Medium Close-up"; authored framing kept; trim 6.5; a
  `low` chapter long trim 8.5; short-use trim unchanged. Each assertion fails if the call site is removed.
- peak-only curve -> `is_climax_closeup` true on the peak chapter's close-up.
- flag OFF golden: byte-identical shots.

## N13 — prop sheets object-only on a neutral ground
**Gap.** `ref_pack.py:486` prop sheet prompt already says plain mid-grey seamless backdrop, but it appends the prop's
free `description` verbatim ("a mug on the kitchen counter" brings an interior), and nothing says "no room / surface /
setting"; nothing checks the drawn sheet. `keyframe_composer.py:330` (character anchor) defaults to
"neutral realistic interior background softly blurred" and accepts a free `anchor_setting`, so the anchor carries a room
into every still that uses it as a reference.

**Change.**
- `ref_pack._prop_prompt(prop, strict=False)`: with `strict` (flag ON) the description is cleaned by
  `_object_only_desc(desc)`: clauses that place the object (on/in/inside/beside/near/against/behind/hanging/resting/
  lying + a noun, or a room/furniture word) are dropped; the object's own look stays. The prompt then adds
  "Nothing but the object: no room, interior, table, shelf, surface, scenery or setting; only a soft contact shadow."
  `prop_slots` passes `strict=gap_g3_on(bible)`; OFF prompt unchanged.
- `keyframe_composer.plan_missing_character_anchors` (`:330`): with the flag, the setting is fixed to
  "plain mid-grey seamless backdrop, no room, no furniture" and an authored `anchor_setting` is ignored (it stays in the
  bible, only not drawn into the anchor). Matches the v2 character sheets already drawn on a grey backdrop
  (`ref_pack.py:40`).
- Reference-content check `ref_pack.prop_ground_check(path) -> (ok, metrics)`: the outer 8% ring of the image must be
  near-uniform grey (ring luminance std <= 14 and mean 90..170) and the three-view sheet must not have edge density above
  the ring threshold. Wired at the prop-sheet intake after `verify_keyframe_image` (`keyframe_composer.py` v2 intake near
  `:1250`, only for ids ending `__sheet` with the flag ON): a failed ground check goes to `report["rejected"]` with
  `PROP_SHEET_BACKGROUND`. No threshold is touched for any other still.

**Tests (new `test_gap_g3_refs.py`).**
- prompt: flag ON, prop "mug on the kitchen counter, white enamel" -> prompt has no "kitchen", no "counter", keeps
  "white enamel", has the "no room" sentence; flag OFF equals old string byte for byte.
- anchor: flag ON -> prompt has the grey backdrop and not "interior" / the authored `anchor_setting`; OFF unchanged.
- ground check: synthetic plain-grey sheet passes; a sheet with a noisy room-like border fails.

## insert-face — face-free inserts carry no face text
**State in main.** `49293511` (2026-11-25) already strips face clauses and "isolating facial emotion" for beats with
`lead_face_required: false` whose gate class is `INSERT_OR_BODY_PART` or whose framing says insert/macro
(`_is_face_free_insert`, `screenplay_compiler.py:673`; test `test_insert_prompt_face_free.py`). The STATUS.md "OPEN gap
(compiler)" note predates that commit. What still leaks in the same prompt (generic silent-beat branch, `:1585-1609`):
- `opening` carries `locked_gaze` ("looking screen-right"), `hold_clause` says "Hold exact opening posture and gaze, lips
  completely closed", `silence_clause` says "Lips remain completely closed, no speaking, no lip movement" — all three tell
  the model there is a face to find (the S603 failure: the camera tilts up to find a face);
- `_is_face_free_insert` misses a `lead_face_required: false` beat that is a hand/detail close-up with no "insert" word
  and no gate class (e.g. framing "Close-up on hands" with class `COMPILER_STAGING` or none).

**Change (guarded, `gap_g3_on and face_free_insert`).**
- `_is_face_free_insert_v2(beat)`: also true when `lead_face_required is False` and the beat's `shot_role` is insert/
  cutaway or its framing/action names only hands/feet/object detail ("hands", "fingers", "detail", "forearm", "top-down",
  "close-up on") and no face word. Class-`PROFILE_SIDE_ON`/`BACK_TO_CAMERA`/`SILHOUETTE` shots stay NOT face-free (the
  face is partly there by design; existing test B3 pins that).
- Opening line: drop `locked_gaze`. Hold clause: "Hold the exact opening framing, nothing in frame moves except the
  action." Silence clause: "No speech sound." (no "lips"/"gaze"/"mouth").
- Everything else (char_desc strip, DOF swap) stays as in main.

**Tests (extend `test_insert_prompt_face_free.py`, new cases).** flag ON: face-free insert prompt contains none of
`lips`, `gaze`, `looking screen`, keeps skin/build/clothes; an "extreme close-up on hands" beat with no gate class is now
face-free; B1/B3/B4 prompts byte-identical to flag OFF; flag OFF: B2 prompt equals today's byte for byte.

## F12 — voice pin
**Finding (code).** Muse has no audio/voice reference channel:
- `batch_packager.py:274-319` writes `assets/00.png` plus `references` that are images only (`_shrink_reference` ->
  png/jpg); `request.json` has `audio_mode`, `speaker`, `dialogue` and no audio file or voice id field;
- `headless_muse_client.py` / `muse_rpc.py`: the transport is a browser chat attachment of one zip; no voice parameter;
- `registry/boundary/muse.json` lists `native_dialogue_audio: true` (Muse voices the line) and no audio-reference field.
So pinning "one voice sample per character and passing it" is impossible on this provider. Not a code gap we can close
here: it is a provider limit. Voice cloning stays Owner-reserved and is not attempted.

**Change (what we can do honestly).**
- Document the limit here and add an `audio_reference` row to `boundary/muse.json` (`value: false`, source = the three
  files above, status `code`). Data-only file, not loaded by the compiler.
- Compiler WARNs under the flag (new function `_voice_pin_warnings(characters_with_lines, char_map)` -> `causal_warnings`):
  - `VOICE_PIN_UNSUPPORTED (<char_id>)`: speaks at least one line and Muse takes no audio reference; the voice is pinned by
    `voice_profile` text only (one line per speaking character, not per shot);
  - `VOICE_PROFILE_MISSING (<char_id>)`: speaks but has no `voice_profile`, so `:1141` falls back to the generic default
    "calm, natural measured English voice"; `VOICE_PROFILE_SHARED (<a>,<b>)`: two speaking characters have an identical
    profile text (voices will drift together / swap).
- The compiled voice text itself is NOT changed (keeps byte-identity of prompts); only the warning list grows.

**Tests (`test_gap_g3_voice.py`).** flag ON: speaking characters with/without a profile and with a duplicate profile
produce exactly the expected warnings; a non-speaking character none; flag OFF: no new warnings and shots identical.
Plus a test that `batch_packager` request.json has no audio-reference key (guards the "provider limit" claim; if Muse
ever gains one the test points here).

## Order of work after GO
1. `git merge --no-edit <sha>`; 2. flag helper + F03 (`causal_state.py`, compiler call sites); 3. N13; 4. insert-face v2;
5. F12 warnings + `muse.json` row; 6. golden OFF test; 7. run new tests + every module importing the changed files
(`test_causal_state_v1`, `test_insert_prompt_face_free`, `test_ref_pack_v2`, `test_wp_mf_preprod_carry`,
`test_m3_import_boundary`, plus compiler-importing tests found by `rg -l "screenplay_compiler|ref_pack|keyframe_composer"`)
in the background.

## Not closed / limits stated up front
- F12 cannot pass a voice sample: Muse adapter has no audio-reference field (WARN + doc only).
- F03 size bias in the compiler is limited to un-framed beats and a mismatch WARN: authored framing belongs to
  `director_pass.py` (G2). `chapter_charge` is exported for that file.

## As built (differences from the design above)
Tests: `src/muse_studio/tests/test_gap_g3_v1.py` (one file instead of the three planned). Flag helper:
`causal_state.gap_g3_enabled(bible)`; same helper in `ref_pack.gap_g3_enabled`.
- **F03.** `causal_state.chapter_charge / charge_band / read_charge` (no change to `read_treatment`; the compiler calls
  `read_charge(treatment_dir)` only under the flag, so the OFF path is untouched). Compiler: `charge_default_framing` (unframed
  beats only: high -> Medium Close-up, low -> Medium Wide Shot), `charge_trim` (long use only: high caps the default trim at
  6.5 s, low raises it to 8.5 s; an authored `target_trim_duration_s` wins), peak-chapter `is_climax` fallback when the
  treatment has no climax, `charge_size_warnings` -> `CHARGE_SIZE_MISMATCH` in `coverage_warnings`.
- **N13.** `ref_pack._prop_prompt(prop, strict)` + `object_only_desc`; character anchor setting is the plain grey backdrop
  under the flag (`keyframe_composer.plan_missing_character_anchors`); `ref_pack.prop_ground_check` is wired at the
  `keyframe_composer` setups intake (error `PROP_SHEET_BACKGROUND`).
- **insert-face.** `_is_face_free_insert_v2` (flag only) + gaze/lips scrub in the generic silent-beat branch: no
  `locked_gaze`, silence clause "No speech sound.", hold clause names the framing instead of "posture and gaze".
- **F12.** `voice_pin_warnings` -> `VOICE_PIN_UNSUPPORTED`, `VOICE_PROFILE_MISSING`, `VOICE_PROFILE_SHARED`;
  a test guards that `ShotItem` has no voice/audio-reference field. The planned `audio_reference` row in
  `boundary/muse.json` was dropped: the boundary schema forbids unknown fields and every code-status field needs a pin
  (both outside this WP). The provider limit is recorded here only.

## Not closed (final)
- F12: Muse takes no voice sample; WARN + doc only. No voice is cloned.
- F03: size bias only for unframed beats plus a WARN; authored framing / cut rhythm belong to `director_pass.py` (G2), which
  can read `chapter_charge` / `charge_band`.
- N13: the prop-sheet ground check is wired at the `keyframe_composer` intake only; the `parallel_pool_engine.py` intake
  (not an owned file) does not run it. Character anchors also lose an authored `anchor_setting` under the flag.
- OFF byte-identity: every change is behind `g3_on` / `gap_g3_enabled`; verified by flag-absent vs flag-false equality and the
  existing compiler/ref_pack/keyframe suites, not by a diff against a second checkout of main.

## Codex review r1 fixes (8 findings, tests `test_r1_*` in `test_gap_g3_v1.py`)
- **Trim order (1).** clip plan -> source-action hold -> `craft_s2_v1` event time -> chapter charge. The charge is the last
  bias; with `craft_s2_v1` it may add breath (low charge) but never cuts below the craft_s2 event time.
- **(2)** only `explod*` / `explosi*` read as climax, not "exploration". **(3)** `voice_pin_warnings` takes compiled shots and
  resolves the used voice character (`voice_character_id`, `primary_character_id`, then `speaker`), so an inferred speaker warns too.
- **(4)** `no_face = g3_on and face-free insert` now covers the dialogue and sixpart branches: no gaze tag, no lips / blinks /
  brow text, the line is heard off screen over the detail, sixpart uses the prop scope / lock and drops "No face drift" and
  "Nobody looks into the lens". **(5)** `_is_face_free_insert_v2` returns False when `opening_state` names a visible face; a
  face put out of frame ("no face visible", "face out of frame", "watch face") is not a face; the bare "cutaway" role no longer counts.
- **(6)(7)** `object_only_desc` cuts the placement phrase (preposition + noun phrase) wherever it sits, keeps phrases whose head
  is the object's own part / material / shape ("in a faded glaze", "on the handle", "in the shape of"), and keeps `with ...` attributes after it.
- **(8)** `prop_ground_check` also needs a near-neutral ring (R/G/B spread <= 18) and >= 30 % of the interior to match the ring
  ground, so a coloured backdrop or a scene inside a grey border fails.
- **Still open:** for a face-free insert that is not an authored Insert / prop insert, the keyframe *still* prompt
  (`keyframe_composer.py` subject text) still says "Single character ... eyes open, mouth closed"; the video prompt is clean.

## Codex review r2 fixes (3 findings, tests `test_r2_*` in `test_gap_g3_v1.py`)

- **(1)** `object_only_desc`: a colour name or a tie / fold shape ("in a distinctive cobalt blue", "tied in a loose knot") is the
  object's own look, not a placement (`_OWN_PART_RX` now lists colours and shape words).
- **(2)** `prop_ground_check` no longer demands a minimum share of free ground (three large views of one object are valid). The
  interior check counts colour regions that are not ground (4 levels per channel, >= 4 % of the non-ground pixels) and fails above 6, so a
  scene (many colours) inside a grey border still fails. **Limit:** a room of <= 6 flat colours inside a grey border is no longer
  caught by this check; the strict prompt and the ring check remain.
- **(3)** `profile` is a face only for a person ("stands / turns / looks ... in profile", "profile close-up / shot / view"), not
  for an object ("a brass key in profile").
