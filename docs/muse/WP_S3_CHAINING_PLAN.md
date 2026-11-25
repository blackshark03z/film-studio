# WP-S3 — take chaining + continuity state (gap R2)

Flag: `story_bible.world_rules.take_chaining_v1` (missing/false = OFF = today byte-for-byte).
Owner of new code: `src/muse_studio/core/take_chaining.py` (new) + one flag-gated call in
`screenplay_compiler.compile_project_dir`. No S1 file (lane_intake, lane runner/orchestrator, autopilot) and no S2 file
(keyframe_composer, design_stills, kf_check, face_identity) is edited.

## Findings (code map)
- Lane video payload = live `shots_manifest.json` shot (`compiled_prompt`, `first_frame_path`, `extra_refs`) frozen by
  `job_dir._freeze_shot`; `lane_plan.spec` takes each slot's `input_digest` from `design_check.render_fingerprint`
  (prompt, duration, audio, dialogue, speaker, sha of first frame + extra refs). Extra manifest keys do not change it.
- The lane path never uses `queue_dispatcher` (legacy UI dispatcher; its chain = raw last frame inserted as ref 0).
  `cli.py:329` / `batch_packager.py:313` stay untouched: `batch_packager` `last_frame` is the END-frame field, not a chain.
- "Accepted" take = `qc_audit_report.json.passed_clips[sid]` whose recorded fingerprint equals the shot's current
  fingerprint (`autoprod_orchestrator._load_render_checkpoint`, reused as is).
- Muse continue-from-clip (option B): NOT available. `batch_packager.py:373` tells Muse to call `media.generate_video`
  with prompt.txt + image inputs only; no request field carries a clip/snapshot to continue (the receipt's
  `snapshot_id` is output metadata, nothing consumes it). Enabling it needs a real Muse probe -> out of scope; every
  pair records `option_b: UNVERIFIED ... Never chosen` (coordinator 2026-11-25: 3C probe did not verify it; `option_b()` stub).
- Video ref cap: no code cap for video today; WP rule = 4 images total (first frame + <= 3 extra refs), same as
  `STILL_MAX_REFS`. farmer25: 243 shots carry 1 extra ref, 70 carry 2 -> the chain ref fits without displacement.

## Design
### 1. Continuity state (`continuity_states(bible, beats, shots)`)
Per shot, in manifest `order`: `{version, scene_key, time_of_day, light, weather, characters: {CHAR: {wardrobe_id,
wardrobe, wet, dirty, injury, held_props[]}}}`.
- Scene key = (chapter_id, location). A new scene starts on: chapter/location change, `transition_in` not `cut`
  (fade/dissolve = time cut), non-empty `scene_card_overlay` that differs from the previous shot's, `is_flashback`
  flip, explicit beat `continuity.time_jump: true`.
- time_of_day: explicit beat `continuity.time_of_day` > keyword in shot `lighting_mood`/`opening_state`/
  `action_summary` > location look/lighting > inherited within the scene. Vocabulary: dawn, morning, midday,
  afternoon, golden hour, dusk, evening, night (first match wins, fixed order).
- light: explicit > shot `lighting_mood` > location `lighting_mood`; inherited within scene when empty.
- weather: explicit > keywords (rain, drizzle, snow, fog, mist, wind, storm, overcast, sunny/clear) in location look +
  shot text; "indoors" when the location look says barn/room/hall/interior and nothing else; inherited.
- per character (characters_present): wardrobe = `wardrobe_resolved` (single-char shots) else
  bible `wardrobe_by_chapter[chapter]`, id = sha1[:8] of the text. wet/dirty/injury: explicit beat
  `continuity.characters.CHAR.{wet,dirty,injury}` (string or false to clear) > keyword clauses in
  `opening_state`/`action_summary` attributed to a character (clause names the character's name/first name, or the shot
  has one character). Persistence: wet/dirty persist within the scene and reset on a new scene only when the wardrobe
  id changes; injury persists film-wide for that character until explicitly cleared. held_props: props_ledger
  `state_tracking[beat_id]` text containing hold verbs (held, holding, grips, gripped, in <name>'s hand, carries) and the
  character's name; ledger entry for the beat wins, else carried within the scene.
- Stored in the manifest shot as `continuity` (not part of the fingerprint).

### 2. Prompt handover (flag ON only)
One sentence `Continuity (visible facts, keep exactly): time of day: night; light: ...; weather: ...; Andre: bruised
left wrist, sweat-wet t-shirt, holding the white towel.` inserted immediately before the first `[0-` timing segment
(else appended). Wardrobe text is NOT repeated (the compiler already writes it). Empty facts are omitted; no size or
framing words, no dialogue, no duration words. `continuity_still_facts(shot)` returns the same sentence for S2.

### 3. Chain decision per adjacent pair (`chain_plan(shots)`, pure)
`chain = {version, prev_shot_id, decision: CHAIN|NONE, reason, option_b: "UNVERIFIED ...", run_index}`.
CHAIN iff all: same scene key (above), next has >= 1 character and its characters are a subset of prev's (face-bleed
guard: the ref image must not show a person absent from the next shot... prev extras are allowed only when next is a
subset; the chain sentence forbids adding people from it), prev is not a design still, the predecessor's depth < `max_chain_depth`
(default 2, superseded by "Coordinator additions" below), and the pair passes the action -> consequence filter.
Otherwise NONE with the first failing reason.

### 4. Applying the chain ref (`refresh(project_dir)`, flag ON only, under `film_ledger_lock`)
For each CHAIN shot S with prev P:
- P accepted (passed clip, fingerprint match) -> extract the frame at the END OF P's USED WINDOW
  (`target_trim_duration_s` when shorter than the clip, else the last frame via `VideoProcessor.extract_last_frame`)
  into `assets/chain/<P>__<clip_sha12>.png` (content-addressed: never overwritten, so a passed successor's fingerprint
  never goes stale). Append it as the LAST extra ref (image numbers of existing refs unchanged) and add one sentence:
  `Image k is the last frame of the previous shot: match its light, wardrobe, wet/dirty state and held props; do not
  copy its framing, pose or camera position and add nobody from it.`
- Cap: if first frame + extra refs + chain ref > 4, drop the last location/master plate ref (`__master_plate` or
  `LOC_` name) — the chain frame shows the same set; character anchors are never dropped; if nothing is droppable the
  pair is NONE (`ref cap full of character refs`). Recorded: `chain.applied = {ref, frame_s, clip_sha256, dropped_ref,
  dropped_index, sentence}`.
- P not accepted -> no ref, `chain.applied = null`, `chain.waiting = "predecessor has no accepted take"`.
- Idempotent: before re-applying, the recorded `applied` block is stripped (ref removed, dropped ref restored at its
  index, sentence removed exactly once). Never touched: a shot whose current version has a valid passed clip
  (sticky), a shot in an outstanding wave (`outstanding_wave_conflicts` -> skip + report, never raise mid-run).
- `compile_project_dir` (flag ON): after `compile_shots` (+ lead-face copy), calls `annotate(project_dir, bible, beats,
  manifest)` = continuity + sentence + chain plan + re-apply of each shot's recorded `applied` block from the previous
  manifest when its chain ref file still exists (so a recompile keeps passed successors byte-identical).

### 5. Ordering (S1 consumes, I do not edit S1)
`chain_dependencies(shots) -> {shot_id: prev_shot_id | None}` (pure, from `chain` blocks or recomputed). Unchained shots
stay fully parallel. Proposed S1 hook (for the coordinator; NOT applied here):
```
# autopilot / lane wave picker, before choosing video slots (flag ON projects only)
deps = take_chaining.chain_dependencies(manifest_shots)
ready = [s for s in pending if deps.get(s) is None or deps[s] in accepted or released(s)]
take_chaining.refresh(project_dir)        # before lane_plan.spec(kind="video", ids=ready)
# release rule: predecessor exhausted its attempt budget -> send S unchained (refresh leaves it without a ref)
```
Trade-off: a chained shot waits one accept cycle of its predecessor (critical path = max_chain_depth accept cycles per
run instead of 1); bounded by the run cap; runs across scenes and NONE shots keep the waves full.

### 6. Adjacency continuity check (advisory)
`check(project_dir)` -> `chain_continuity_report.json` (new file): per adjacent same-scene pair with both clips
accepted: prev used-window end frame vs next first frame: mean-luma delta, R/B ratio delta (colour temperature),
3-channel histogram correlation; `flag` when luma delta > 0.12, R/B delta > 0.15 or correlation < 0.6. Optional
`judge=True` calls take_judge `judge_take(next, spec, previous=prev)` when importable and records CONTINUITY. Report
only: no gate, no fingerprint, no verdict change.

### CLI
`python -m muse_studio.core.take_chaining {plan|refresh|check} <project> [--json]` (no `cli.py` edit; plan = dry run, writes
nothing). Refuses with `FLAG_OFF` for refresh when the flag is off; plan works read-only either way (for dry runs).

## Invariants check
1 resume: refresh skips outstanding waves; job dirs freeze payloads; content-addressed frames. 2 flag OFF: compile path
calls nothing, refresh refuses, no file written. 3 version: `continuity.version` / `chain.version` = `take_chaining/1`;
fingerprint change only for flag-ON shots via prompt/refs (the normal design-change path). 4 n/a (no slots). 5 no
dialogue/story/framing/duration change; sentences carry no size words. 6-9 tests in tmp dirs with fakes; no sends.

## Tests (worker)
flag OFF compile byte-identical; state derivation (time/light/weather/wet/dirty/injury/held, inheritance, reset,
explicit override); scene-break rules; CHAIN/NONE reasons incl. subset guard and run cap; chain_dependencies; refresh:
ref appended, cap displacement (plate dropped, anchors kept, all-anchor -> NONE), waiting when prev not accepted,
idempotent second run byte-identical, passed successor untouched, outstanding wave skipped, content-addressed frame;
check: synthetic frames flag a light jump, report-only.

## Pre-review fixes (Codex pre_review.md: BLOCK, 2 High + 4 Medium, all accepted)
- H1 accepted take made stale by annotate(): annotate() now applies the sticky guard too. It loads the OLD manifest +
  `_load_render_checkpoint`; for each shot passed in the old manifest it strips the old shot to its base (remove the
  recorded `chain.applied` and the recorded `continuity.sentence`) and compares `render_fingerprint(new compiled shot)`
  with `render_fingerprint(old base)`. Equal -> the new shot keeps the OLD `compiled_prompt` / `extra_refs` (and old
  continuity/chain blocks, `chain.frozen = "accepted take"`), so turning the flag on never stales an accepted take.
  Different -> the compiler itself changed the design (today's stale path, not caused by chaining).
- H2 prepared-but-unledgered waves: a shot is IN FLIGHT when it is named in any `jobs/*/batch_request.json` slot whose
  job dir has no `lane_result.json` yet (prepared / running), OR `outstanding_wave_conflicts` reports it. refresh and
  annotate never change an in-flight shot (kept, listed `skipped_in_flight`). The window between `lane_plan.spec` and
  `lane prepare` (no job dir yet) is closed by contract: refresh is called by the single wave picker immediately before
  spec, never concurrently with it (S1 hook below). A late mismatch is refused by job_dir STALE_INPUT (safe).
- M3 replay of a stale chain: an old `applied` block is replayed only when the new chain_plan says CHAIN with the same
  `prev_shot_id`; otherwise it is dropped (shot unchained, unless it is a kept accepted take).
- M4 image numbering: displacement may only replace a plate that is the LAST extra ref (the chain ref takes its
  position); a plate earlier in the list is never removed -> no other ref changes position. No trailing plate and no
  room -> NONE (`ref cap: no trailing plate to replace`).
- M5 state_tracking windows: prop states use `ScreenplayCompiler._match_window_key` with the compiler's precedence
  (beat match over chapter match); wardrobe uses `_resolve_chapter_wardrobe`.
- M6 frame cache key: `assets/chain/<prev>__<clip_sha12>__t<ms>.png` (`tlast` for the last frame).

## Coordinator additions (2026-11-25, supersede the run cap above)
- Chain frame = the predecessor's KEPT end: `qc_audit_report.per_shot_qc[P].metrics.trim_window.trim_out_s` (incl. the
  face-gate suggested trim) minus 0.05 s, same cut rule as master_assembler.py:746-751; fallback
  `min(raw duration, target_trim_duration_s)`, else the raw last frame. `chain.applied.frame_source` records
  `qc_trim_window` | `target_trim` | `raw_last`; the cache key carries the time.
- `max_chain_depth = 2` (world_rules `take_chaining_max_depth`, int >= 2): a shot whose predecessor is already at the
  cap re-anchors on its own keyframe/anchor refs (NONE, `depth cap`). No shot depends on a chained shot.
- Default pair filter (world_rules `take_chaining_pairs: "all"` disables it): no establishing shot on either side, no
  dialogue -> dialogue exchange; CHAIN only when the predecessor is `reaction_or_action` (action -> consequence) or a
  shared character's wet/dirty/injury/held props change. Each pair records its reason and depth.

## Diff-review fixes (Codex diff_review.md .. diff_review4.md)
- Freeze (accepted / in flight / take sent) only when the compiler's base fingerprint is unchanged; a compiler-side design
  change takes the flag-OFF path (no half-restored payload).
- `_sent_designs`: a job slot whose `input_digest` equals the shot's current fingerprint (finished or not) means a take of
  this design exists or is coming and QC (no film lock) may accept it any time -> annotate freezes, refresh skips
  (`skipped_take_sent`) and re-checks accepted + sent under the lock before the atomic replace.
- `_enforce_depth` after annotate: an unfrozen CHAIN predecessor of a frozen CHAIN shot is demoted first, then any unfrozen
  CHAIN shot past `max_chain_depth` is demoted (ref and sentence stripped).
- Round 3: `_enforce_depth` follows the real `prev_shot_id` links (not manifest position), loops included, iterating
  until stable; past the cap it demotes the shot itself if unfrozen, else its nearest unfrozen CHAIN ancestor.
  refresh keys the outstanding-wave conflict map by each shot's own id (a leaked loop variable skipped non-last shots).
- Round 4: `_sent_designs` also counts fingerprints QC already recorded (`per_shot_qc[sid].fingerprint` and
  `candidates[*].fingerprint`), so a legacy take with no job dir that QC has seen freezes its shot.
- Residual (GAPS_FOUND.md): the qc-audit writer takes no film lock, so a never-audited legacy take accepted by a
  concurrent QC run during a flag-ON design write can still be staled; closing it needs a QC-side lock in cli.py.
- Option B: `option_b()` stub returns UNVERIFIED and is never chosen (coordinator, 3C probe P3C_REPORT.md §5-6).
