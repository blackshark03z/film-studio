# WP R0 + R2: rule-scope guard tests and the dialogue expected-text contract

Date: 2026-11-30. Status: IN PROGRESS. Source: [RULE_SCOPE_AUDIT.md](RULE_SCOPE_AUDIT.md) §4.3, §5 (R0, R2), §7.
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
- QC's `evaluate_generated_clip` reads the clean line as the ASR reference only when present AND its tokens are an
  ordered subsequence of the current `dialogue` (stale guard: a director split/merge rewrites `dialogue`).
  Otherwise it behaves exactly as today. `has_dialogue` is still computed on `dialogue`.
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

## Invariant checklist
(ticked with evidence at the end)

## Handoff
(written at the end)
