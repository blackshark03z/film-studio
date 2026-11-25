# WP-S2 plan: reference pack v2 (flag `world_rules.ref_pack_v2`, default OFF)

Branch `claude/s2-ref-pack-v2-e1c44f`. Spec: `D:/film-work/_codex/wp_s2_ref_pack.md`; rules: `wp_speed_common.md`.
Status: PLAN v2 (after Codex pre-review `D:/film-work/_codex/review_s2_pre_out.md`: 2 High, 4 Medium, all adopted below).

## Facts found (code, not memory)
- **Muse still ref limit = 4.** `core/job_dir.py:51 STILL_MAX_REFS = 4` (refused `job_dir.py:144`), `agentic/lane_jobs.py:49,407`,
  `docs/muse/AFP_MUSE_LANE_CONTRACT.md:207` ("<=4 refs"). The legacy keyframe sender (`batch_packager.py:447`) has no
  limit of its own. N = 4 for every selection below. `ref_pack.MAX_STILL_REFS = 4` is a local constant (importing `job_dir` from the composer creates an import cycle through autoprod_orchestrator -> film_qc_engine -> KeyframeComposer); a test asserts it equals `job_dir.STILL_MAX_REFS` and `lane_jobs.STILL_MAX_REFS`.
- Character refs today: `_turnaround_slots` (`keyframe_composer.py:84`) = `three_quarter` + `full_body`, both drawn from the
  anchor only. `_resolve_character_ref` (:332) returns ONE image per character (`profile` is looked up, never drawn).
  Scene refs (:436-468) = one image per character (<=2) + `master_plate`; prop inserts: hand ref + plate.
- `lane_plan._planned` (`lane_plan.py:77`) calls `plan_missing_character_turnarounds(bible, anchors)` (group `turnarounds`),
  `plan_missing_location_plates(bible, setups)` (group `plates`), `plan_missing_scene_keyframes` (group `scenes`).
  `promote` of a `turnaround` item re-syncs `bible.characters[].turnaround_images` through `_turnaround_slots`
  (`lane_plan.py:375`). Design item roots are fixed to `assets/anchors|setups/*.png` (`design_stills.py:28,57`).
- The face gates take their reference files from `anchor_image` + every value of `turnaround_images`:
  `kf_check.reference_embeddings` (:237-255) and `face_identity.build_context` (:483-512). Match = max cosine over refs,
  so more refs = more matches, and also more chances for IDENTITY_UNEXPECTED between two characters.
- farmer25 baseline: 13 characters, refs = anchor + three_quarter + full_body; 13 locations, one master plate each;
  `props_ledger` = list of `{id, name, description, keywords, state_tracking{beat_id: state}}`; shots carry `beat_id`,
  `framing`, `gaze`, `chapter_id`, `wardrobe_resolved`, `characters_present`, `primary_character_id`, `location`.
- gpt1min A/B report (`projects/farmer_gpt1min/_review/GPT1MIN_REPORT.md`) does not exist yet; will be read and cited
  at the end if present (read-only).

## Design

New module `src/muse_studio/core/ref_pack.py` (stdlib + pathlib only, no I/O beyond `Path.is_file`). Everything v2 lives
there; `keyframe_composer` gets one `if ref_pack.enabled(bible):` branch at each of 4 points. Flag OFF takes today's
code path unchanged (no new keys, same prompts, same refs, same `PARAMS`, same `gate` string).

`enabled(bible)` = `(bible.get("world_rules") or {}).get("ref_pack_v2") is True` (default-safe lookup, never KeyError) (a string "false" never enables it).

### 1. Character views (assets/anchors, design_kind `turnaround`, keys in `turnaround_images`)
Keys / files `<anchor stem>__<key>.png`: `front_neutral`, `three_quarter_left`, `three_quarter_right`, `profile`,
`back_ots`, `full_body_standing`. "left/right" = the direction the face points on screen (matches `axis_gaze`
"looking screen-left"). Prompt = one shared template: same person/wardrobe/age/build as Image 1, neutral relaxed
expression, plain mid-grey seamless backdrop, soft even light, no props, nothing in hands, 16:9, no text; plus a per-view
sentence. Refs: `front_neutral` <- `[anchor]`; the other five <- `[front_neutral]` (so the neutral look carries; costs one
extra wave: anchor -> front_neutral -> rest). A slot is yielded only when its source file exists (same rule as today's
turnarounds). Legacy keys `three_quarter` / `full_body` are NOT generated under the flag, but stay in
`turnaround_images` if present (existing projects) and keep working as fallbacks.
Usage tiers (coordinator change; needs the manifest, a new optional kwarg), counted per character as shots whose
`characters_present` has it. Thresholds live in `world_rules.ref_pack_tiers = {"full_min_shots": 6, "side_min_shots": 3}`
(invalid values fall back to the defaults; sides is clamped to <= full):
- >= 6 shots: `full`, all six views.
- 3..5 shots: `sides`, front_neutral + the three_quarter side(s) the character's shots ask for (the same `choose_view` rule
  that `select_refs` uses, so a side is never drawn that no still would pick).
- 1..2 shots: `anchor`, no pack (today's behaviour).
Without a manifest (promote/sync path) usage is unknown: every slot is yielded; sync only maps files that exist, so the
superset is harmless. Wardrobe variants (>= 2 distinct wardrobes) are independent of the tier and draw from front_neutral
when the tier has it, else from the anchor. `ref_pack_manifest.json` (project root, written by `lane_plan.plan` under the
film lock, flag ON only) records tier + reason per character and location, the thresholds and the planned files.

### 2. Wardrobe variants (assets/anchors, `turnaround_images["wd_<sha1(wardrobe)[:6]>"]`)
One knee-up front image per DISTINCT wardrobe string used by the character's shots (manifest) when the character has
>= 2 distinct wardrobes; source `[front_neutral]`. Wardrobe string for a shot+character = `wardrobe_resolved` /
`wardrobe_override` / `wardrobe_by_chapter[chapter]` for the primary, `ScreenplayCompiler._resolve_chapter_wardrobe` for the others
(passed in as a callable so `ref_pack` has no heavy import). Hash of the whitespace-normalised, lower-cased string = key.

### 3. Location pack (assets/setups, design_kind `plate`; folded into `plan_missing_location_plates`)
`<loc>__master_plate` unchanged; plus, only when a reason exists (`location_tiers`), `<loc>__reverse_plate` (180-degree
reverse of Image 1) when the shots at the location face both left and right (shot / reverse shot, OTS both ways), and
`<loc>__detail_plate` (close angle of one set fact) when a prop insert is cut there or a key prop (held / changing state) is
staged in a shot there. Both `[master_plate]`, yielded only once the master exists. No manifest = both (superset).

### 4. Prop sheets (assets/setups, kind `plate`; same planner function, no new lane group so `lane_plan.GROUPS` is untouched)
`<PROP_ID>__sheet.png`, one per key prop: `props_ledger` entry whose `state_tracking` has >= 2 distinct states or whose
state text says held/gripped/carried/in hand/on shoulder. Prompt: front/side/detail on mid-grey, no hands, no people. No refs.

### 5. Per-still reference selection (`ref_pack.select_refs`, <= N = 4, deterministic)
Per character in `chars_present[:2]` (primary first): gaze dir from `shot.gaze` for the primary of a single-character
shot, else the character's `axis_gaze` (mirrors the prompt code). View:
`profile` in framing -> `profile`; OTS framing and 2 characters: primary = facing -> by gaze, the other -> `back_ots`;
`wide`/`full`/`establishing`/`long` -> `full_body_standing`; else gaze left -> `three_quarter_left`, right ->
`three_quarter_right`, unknown/camera -> `front_neutral`. Fallback chain when the file is missing: view ->
`front_neutral` -> legacy key (`full_body` / `three_quarter`) -> anchor.
Location angle: insert shot (`cutaway_type=prop_insert` or `staging.kind=state_insert`) -> `detail`; wide/establishing
or empty scene or two-shot -> master; else primary gaze left -> `reverse`, otherwise master (shot/reverse-shot puts
the two speakers on opposite sides of the set); missing file -> master -> none.
Props: ledger props whose `state_tracking` has `shot.beat_id`, state not gone/destroyed/out of frame, sheet file exists.
Priority order, then cut to N: (1) per character: wardrobe variant if the shot's wardrobe has one, else the angle view;
(2) location angle; (3) for characters that used a variant: also the angle view; (4) props. Prop insert: the hand ref
stays Image 1 (variant if any, else `front_neutral`, else anchor), then prop sheet, then detail plate.
Under the flag the prompt gets one sentence "Image 1 is ...; Image 2 is ..." (role labels only, no names) so the
generator knows which ref is which. Refs are de-duplicated by file.

### 6. Face gates (flag ON only)
- `ref_pack.face_gate_files(char, anchors_dir)`: `front_neutral`, `three_quarter_left/right`, every `wd_*`, `anchor_image`,
  then legacy keys. **Excluded**: `profile`, `back_ots`, `full_body_standing` (tiny / non-frontal faces are poor identity
  evidence and widen cross-character false matches). Order: front_neutral first (primary), rest after.
- `kf_check.reference_embeddings(..., ref_pack_v2=False)` and `face_identity.build_context(..., ref_pack_v2=False)` use it
  when on. Callers pass the flag: `kf_check.check_keyframes` (bible already read), `cli.py:1256`, `kf_face_check.py:114`
  (one-word edits). Thresholds are NOT touched.
- Version (invariant 3): flag ON sets `ctx["gate"] = GATE_VERSION + "+refpack2"` and `PARAMS` of kf_check gets
  `"ref_set": "v2"`; flag OFF keeps `GATE_VERSION` and `PARAMS` byte-identical, so no existing QC cache key moves.
  The ref file list + sha are already in `ctx["anchors"]`, so adding views also changes the key.

### 7. Planner plumbing
- `plan_missing_character_turnarounds(bible, anchors_dir, *, manifest=None)` and
  `plan_missing_location_plates(bible, setups_dir, *, manifest=None)`: new optional kwarg. `lane_plan._planned` (2 call
  sites) and `generate_and_verify_keyframes` pass `manifest`. Flag OFF ignores it.
- `_turnaround_slots` gets a v2 twin `ref_pack.character_slots` returning `(char, key, ref_files, target, prompt)`;
  `plan_missing_character_turnarounds` uses `ref_files` as the item's `reference_images` under the flag.
- `design_stills.py`: no schema change (kinds/roots already cover the new images). Docstring only.
- Waves (autopilot owner = S1; documented in STATUS): anchors -> front_neutral -> other views + wardrobe variants +
  master plates + prop sheets -> reverse/detail plates -> scenes. `plan_missing_scene_keyframes` appends a
  `REF_PACK_INCOMPLETE` entry to `last_plan_warnings` (flag ON) listing pack items not on disk; it never blocks.

## Invariants check
1. Resume: no state added; plans are pure functions of (bible, manifest, files on disk). `spec` refuses `DESIGN_STALE` when recorded
   refs differ from the fresh plan. `WAVE_IN_FLIGHT` only guards items of the NEW plan (Codex M3), so it does not protect a flag
   flip: rule = set the flag on a project before its first design wave, or between waves with no outstanding PENDING_SEND; a
   legacy item already sent and promoted after a flip still registers (sync keeps the legacy keys, see Pre-review fixes).
2. Flag OFF byte-for-byte: golden JSON of today's planner output (turnarounds, plates, scene refs/prompts, gate ctx) on a
   fixture project, produced BEFORE any code change and committed with the tests. Existing kf/gate tests must pass.
3. Gate result changes only under the flag, version string bumped (see 6).
4. No change to OK/lease logic.  5. Never tighten framing / request 10 s / story: untouched (refs only).
6. No media, projects/ or accounts committed.  7. Tests use tmp dirs and fake files; no Muse send, no real state.
8. No real Muse sends in this WP.

## Tests (new `tests/test_ref_pack_v2.py` + golden)
flag-off goldens; flag-string "false" stays off; view slots/dependencies/prompt rules; usage thresholds; location pack;
prop key rule; `select_refs` parametrised on framing x gaze x OTS x insert x wardrobe x budget (cap 4, order,
fallbacks); `lane_plan.plan` with v2 yields valid design items (<=4 refs, allowed roots) and `promote` sync of new keys;
`build_context`/`reference_embeddings` file sets and version strings flag on/off.

## Measurement
No Muse sends allowed, so no new images: report offline baseline (SFace score of anchor vs 3/4 vs full_body refs of
farmer25, face found yes/no) and the exact ref sets before/after per shot of farmer25 (`select_refs` dry run: how many
shots would get 1 / 2 / 3 / 4 refs, which views). Real before/after cosines need the gpt1min or a Muse render.

## Open risks
- Back/OTS role assumption (primary = facing) and the reverse-plate gaze rule are heuristics; pinned by tests, easy to
  override later with explicit shot fields.
- Extra wave (front_neutral first) adds ~1-4 min per project; accepted for look consistency.
- More refs per still = prompt-adherence risk; gpt1min A/B is the evidence to check before turning the flag on.

## Pre-review fixes (Codex review_s2_pre, all adopted)
- H1 flag lookup default-safe (above). H2 local `MAX_STILL_REFS` + equality test (above); `ref_pack` imports nothing heavy.
- M3 see invariant 1: no claim that WAVE_IN_FLIGHT covers flag flips. Sync (`save_character_turnarounds` via promote) under the
  flag registers: the six v2 keys, the legacy `three_quarter`/`full_body` keys (sync-only slots, so a legacy item promoted
  after a flip still maps), and every `<stem>__wd_*.png` found by glob (no manifest, no hash needed).
- M4 wardrobe files are discovered by glob in sync and in `face_gate_files`; `select_refs` builds the path by the same naming
  convention (`<stem>__wd_<hash6>.png`), it never needs `turnaround_images` for variants.
- M5 supported entry points: AFP lane (`lane_plan`, one group per call, operator/S1 waves) and
  `generate_and_verify_keyframes`, which under the flag repeats the turnaround and plate planners up to 3 rounds until no
  slot is planned (drains the dependency chain anchor -> front_neutral -> rest, master -> reverse/detail). The legacy
  `parallel_pool_engine` is left unchanged (manifest=None => bible-only superset plan, one dependency level per run; a repeat
  run drains the rest). Not an AFP production path.
- M6 prop state per shot uses the compiler's own `_match_window_key(win_key, chapter_id, beat_id)` (beat ranges and chapter
  windows), passed into `ref_pack` as a callable; same for the wardrobe resolver.
