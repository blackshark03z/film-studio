# WP R0 + R2: rule-scope guard tests and the dialogue expected-text contract

Date: 2026-11-30. Status: DONE (pending Owner/coordinator merge). Source: [RULE_SCOPE_AUDIT.md](RULE_SCOPE_AUDIT.md) §4.3, §5 (R0, R2), §7.
Branch: `claude/wp-r0-r2-guards-b6bb87`. Base: `87202d0c`.

Two commits, in this order, so R2 lands under the R0 guards:
1. **R0** touches `tests/` and this doc only. Evidence: `git diff --stat 87202d0c -- src/` is empty.
2. **R2** touches `src/` (three narrow edits) and adds its own tests.

## Plan

### R0 (guards, no behaviour change)
- New `tests/test_rule_scope_guards.py` reuses the scanner in `tests/test_provider_boundary_constants.py`
  (no edit to that file) and adds guard tests 1, 2, 3, 4, 8, 10. Allow-list data lives in
  `tests/fixtures/rule_scope_allowlist.json`, one entry per today's hit with the removing WP named. Keys: (file, kind,
  name) for constants, defaults and imports; (file, template hash) for prose. `python tests/test_rule_scope_guards.py
  --write-allowlist` regenerates it and keeps reviewed `wp`/`why` text.
- Tests 11 and 12 are `xfail(strict=True, raises=AssertionError)`. They fail on a behaviour assertion against
  today's code, so they flip to XPASS (a strict failure) only when R6 really fixes the behaviour.
- Tests 5, 6, 7, 9, 13 are not R0 (R3, R3, R3/R5, R6, stage-opt).

### R2 (expected-text contract)
- Preprod writes `spoken_line` on a beat only when the `dialogue` text carries a direction (a `(...)`/`[...]`
  group, or quoted speech plus narration outside the quotes) and the clean line differs from `dialogue`.
  `dialogue` itself is never rewritten, so `compiled_prompt` and `render_fingerprint` are unchanged.
- The compiler copies `spoken_line` to the shot only when present (same pattern as `speaker_id`).
- QC's `evaluate_generated_clip` reads the clean line as the ASR reference only when present AND
  `spoken_line_src == source_key(dialogue)` (exact stale guard, see R2 decisions). Otherwise it behaves exactly as today. `has_dialogue` is still computed on `dialogue`.
- No flag: with no `spoken_line` in the shot the code path is the old one, proven by a byte-identical snapshot of
  QC output on old-shape shots (base code, `87202d0c`).
- No `QC_ENGINE_VERSION` bump (the QC cache key already hashes the whole shot, so a shot with the new field misses
  the cache by itself, and old shots keep their keys).

### R0 decisions
- Scope of the scan: the old 35 shared modules + the nine of audit GAP-2 + `src/studio_face/*.py`. Provider ids =
  registry entries + `boundary/*.json` stems + the static floor + "seedance" (GAP-5).
- Test 1 adds the GAP-1 name patterns, lower-case `*duration*_s` / `clip_s` numbers and numeric dict budgets. For
  `x == "muse"` / `x or "muse"` the key is `function|literal`, so a new provider literal in an exempt function fails.
- Test 2 scans string literals and f-strings (formatted values become `{}`). Docstrings are not scanned (they are not
  prompts). The `[a-b s]` timeline form needs the closing `s`, so `[{}-{}]` index text does not match. The `wp` of each
  entry is a first estimate by file/name (R3 profile, R4 hold/trim/merge, R5 preprod rater, R6 chaining): a reviewer may change it.
- Test 4 pins named divergences (cast per meaning, 5 s authored short use, allowed shot lengths) at today's values.
- Test 8 prompt level runs the real compiler on the blocking fixture (dialogue + silent shots) with and without a
  `text.diegetic_text` rule; output level uses `detect_caption_rows` (lower-third caption found, prop letter at y=300 not).
- Tests 11-12 are `xfail(strict=True, raises=AssertionError)`. 11 asserts `keyframe_key` and `render_fingerprint`
  differ when only `video_provider` changes; the rating-cache half is NOT asserted: `keep_ratings` has no route-keyed
  cache to assert against (open item for R6). 12 asserts `validate_shot_preflight` passes a valid prompt whose aspect is
  in the request (today: `MISSING_ASPECT_RATIO`).
- Tests 5, 6, 7, 9, 13 are not R0.

### R2 decisions
- New `core/spoken_line.py` (shared, no provider import): `clean_spoken_line`, `source_key`, `expected_spoken_text`.
  Cleaning = drop a `(...)`/`[...]` group at the START or END of the line (a group inside a sentence is spoken), then
  strip wrapping quotes. Nothing to clean, or nothing spoken (all direction) => `""` => no field written => old
  behaviour. Narration around quoted speech is NOT cut (see Codex r1).
- Stale guard is an exact key, not the subsequence guard first planned: `spoken_line_src` = sha1[:12] of the
  lower-cased, whitespace-collapsed `dialogue` text it was cut from (brackets and quotes count). A subsequence test would accept a director rewrite that
  keeps the old words inside new text; the exact key falls back to `dialogue` on ANY rewrite (director_pass.py,
  preprod_director.py rewrite `dialogue` after preprod).
- Edits (all narrow): `preprod.py` beat creation (2 import lines + 3 lines after `beat["dialogue"] = line`),
  `screenplay_compiler.py` (2 lines, copied only when present, like `speaker_id`), `film_qc_engine.py` (import +
  `spoken = expected_spoken_text(shot_spec)` used for `verify_native_dialogue` and `find_repeated_copy`; `has_dialogue`
  and the preflight still read `dialogue`). The WER maths and its threshold are untouched (diff has no threshold line).
- No flag, no `QC_ENGINE_VERSION` bump: the QC cache key hashes the whole shot dict, so a shot that gains the fields
  misses the cache by itself and old shots keep their keys. `render_fingerprint` uses a fixed field list: unchanged.
- The compiled prompt still sends the full `dialogue` (direction included) to the video model; only QC's reference text
  changed. Whether the direction should leave the prompt is a separate decision (not R2).

## Invariant checklist
- [x] R0 changes no runtime behaviour: `git diff --stat 87202d0c e3fbd07a -- src/` empty (R0 commit touches tests/ + docs only).
- [x] R2 old manifests give identical QC verdicts: `test_old_manifests_give_identical_dialogue_qc` compares 9 old-shape
  cases with `golden/spoken_line_old_shape_qc.json`, written on base code before any R2 src edit (commit 2da34bfc);
  passes after the R2 edits.
- [x] R2 WER threshold unchanged, only the reference text: `git diff 87202d0c..HEAD -- src/muse_studio/core/film_qc_engine.py` holds
  no threshold or WER-maths line (import + `spoken = expected_spoken_text(shot_spec, expected_dialogue)` + 2 call sites).
  `test_qc_scores_the_clean_line_and_keeps_the_threshold` shows the effect (S053 take: old shape WER > 0.2 and fails; clean
  line WER 0.0 and passes; a really wrong take still fails against the clean line); it does not pin the numeric threshold.
- [x] The old path is identical by construction: when no clean line applies, QC scores the very `expected_dialogue` it built before.
- [x] Subtitle and burned-text bans untouched: `test_subtitle_ban_survives_in_every_prompt` + `test_burned_text_exposure.py` pass.
- [x] No Gemini/agy calls, no Muse sends, no `lane_autopilot.py`/`broker*`/`headless_muse_client.py` edit (git diff names only the 4 src files + spoken_line.py).

## Tests run (worktree root, branch `claude/wp-r0-r2-guards-b6bb87`)
```
python -m pytest tests/test_rule_scope_guards.py tests/test_provider_boundary_constants.py tests/test_provider_boundary_registry.py   tests/test_provider_boundary_sync.py tests/test_m3_import_boundary.py src/muse_studio/tests/test_spoken_line_contract.py   src/muse_studio/tests/test_short_line_checks.py src/muse_studio/tests/test_p3a_quick_fixes.py   src/muse_studio/tests/test_director_wiring_invariants.py src/muse_studio/tests/test_wp_d19_preprod_fixes.py   src/muse_studio/tests/test_burned_text_exposure.py -q          -> 231 passed, 2 xfailed (before Codex r1 fix; all 16 files together after it: 406 passed, 2 xfailed)
python -m pytest src/muse_studio/tests/test_film_qc_engine.py src/muse_studio/tests/test_gap_g2_v1.py   src/muse_studio/tests/test_preprod_fast.py src/muse_studio/tests/test_a1_fields_v1.py   src/muse_studio/tests/test_preprod_review.py -q                -> 172 passed
```
The 2 xfails are guard tests 11 and 12 (strict, R6 acceptance).

## Handoff
- Files: `tests/test_rule_scope_guards.py`, `tests/fixtures/rule_scope_allowlist.json` (R0);
  `src/muse_studio/core/spoken_line.py` (new), `preprod.py`, `screenplay_compiler.py`, `film_qc_engine.py`,
  `src/muse_studio/tests/test_spoken_line_contract.py`, `src/muse_studio/tests/golden/spoken_line_old_shape_qc.json` (R2).
- Existing projects: a re-run of `preprod finish` (or any re-merge) adds `spoken_line` to beats that carry a direction;
  manifests already compiled keep no field and keep scoring as before until recompiled.
- Other WER/ASR consumers: `verify_native_dialogue` and `find_repeated_copy` are called only from `evaluate_generated_clip`
  (grep over `src/`, no other file); `jiwer` is imported only in `film_qc_engine.py`.
- Codex astra r1 (5 findings, all reproduced): fixed 1 (key ignored brackets: `(Quiet) now.` == `Quiet now.`),
  2 and 3 (the quote-extraction branch cut real words: `My father said "stay" and I listened.` -> `stay`; merged segments
  lost a spoken sentence), 4 (a mid-sentence `(with my own money)` was cut). The branch was removed and only
  leading/trailing groups are cut. Finding 5 (`"Go home," he rasps.` scored whole) is today's behaviour, unchanged:
  a narration-in-dialogue line stays on old scoring; the real fix is upstream (preprod review DIALOGUE_NARRATION_LEAK).
  Round 2 not run (the fix removes behaviour); focused tests re-run green.
- Open items: (0) narration around quoted speech in `dialogue` keeps old scoring (WER can fail a correct take); rating-cache half of guard test 11 is not asserted (no route-keyed cache exists to assert against; R6);
  (2) the `wp` labels in the allow-list are first estimates by file/name; (3) the compiled prompt still carries the
  stage direction to the video model; (4) regenerate the golden snapshot only on known-old code
  (`python src/muse_studio/tests/test_spoken_line_contract.py --write-snapshot`).
- Next: R1 session also edits preprod (insert carrier, story_fact_audit, KF suffix): the R2 hunk is the 3 lines after
  `beat["dialogue"] = line` in `merge_answers`; merge conflicts there should be trivial.
