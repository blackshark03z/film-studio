# WP R1: readable insert route

Branch `claude/wp-r1-insert-040809`. Audit source: `RULE_SCOPE_AUDIT.md` §5 R1, §3.4 carrier contract, §7 astra r2-06.
Probe evidence: `MUSE_STAGING_PROMPT_PROBE.md` "Results": a full-frame letter insert stays readable for 10 s; a letter held
in front of a face gets invented text, so that case is a still, not a video prompt.

Flag: `world_rules.readable_insert_v1` (JSON `true` only, default OFF). Same pattern as `kf_text.blank_sign_v1`.

## Design

A letter or sign the story needs read is an **insert on its host shot**, not a new shot:

- Planned field on the beat and the compiled shot: `readable_insert: {"text", "hold_s", "at_s"}` (`hold_s` default
  `read_s(text)+1`, 1.5..10 s; `at_s` default 0.4). The host stays an ordinary Muse take. Its prompt, its audio and
  the timeline are untouched, so shot count, SRT and `shot_timeline` do not change.
- The page is drawn once as a PNG by Codex image_gen (`tools/readable_insert.py draw`, same `codex exec` route as
  `tools/codex_stills.py`) into `assets/inserts/<shot>.png`, with one review record per shot,
  `<shot>.provenance.json` (sha256, `text_verified`), written atomically so two approvals cannot erase each other.
- `master_assembler.assemble_project` cuts it over the host inside the kept window as a full-frame overlay with a slow
  Ken Burns push-in (6 % over the window, 0.2 s fades, ends 0.15 s before the last frame). The host's sound runs under it.
  The page is never cropped (image_gen often returns 3:2): it is fitted whole inside the area that stays on screen at
  the end of the push-in, over a blurred, darkened copy of itself.
  The asset is a PNG, so the route is provider-neutral (no profile needed). The overlay stream lives exactly as long as
  its window and uses `eof_action=pass`, so the host clip keeps its length (a longer stream stretched the shot and shifted
  later audio/SRT). The insert is drawn UNDER the tag and the scene card, so a card logged in `super_log` stays visible.

### Carrier contract (§3.4)

| part | where | rule |
|---|---|---|
| (a) planned carrier | `story_fact_audit.shot_carriers(planned_inserts=True)`, used by the preprod `plan_only` review | credits `readable_insert.text` only when its window on the host's *planned* duration is at least `read_s(text)` (18 cps, min 2 s) |
| (b) kept carrier | `master_lock.json` top-level `insert_log` `[{shot_id,t0_s,t1_s,text,asset_sha256,clip_dur_s}]` | the only thing that counts once a master exists. Not a `super_log` kind: `_resolve_lock_cards` rejects unknown kinds, which would drop every card's credit. `story_fact_audit.parse_insert_log` validates the whole log (finite `0 <= t0 < t1 <= clip_dur_s`, a sha256, unique shot,
and `t1` inside that shot's delivered `duration_s` in the lock's `shot_timeline`); one bad row is a lock error and nothing is credited. With the flag OFF the key is never read. The cli master gate also checks `t1_s - t0_s >= read_s(text)` (`unreadable`) |
| (c) no T8 suffix | `studio_face/readable_insert.insert_prompt` | built outside `keyframe_composer`, so it never gets "Strictly NO text" or `kf_text.CLAUSE`. It asks FOR the text |

The manifest field alone never counts after assembly. No page drawn, not reviewed, replaced after review, or reviewed text
different from the planned text → no overlay → no `insert_log` → the fact is `MISSING_CARRIER` (fails safe).

### Why a reviewer step

There is no OCR in the stack and Codex can misspell "$24,800". `tools/readable_insert.py approve <project> <shot>
--reviewer ... --text-seen "<what the reviewer read>"` records `text_verified: true` only when the text equals the plan
character for character; the sha256 must still match the file at assembly.

### Director patch

`readable_insert` is a patchable beat field only when the flag is ON. `_caption_guard` holds the insert text to the source:
every money/number/date/name fact in it must be stated by the source text (error: "insert fact ... is not in the source
text"). `hold_s` / `at_s` / text length are validated by `ri.normalise`. A flag-gated paragraph in the director task tells
the model when to use it (a letter/sign the story needs read, on a host long enough to read it).

### Round-1 review (Codex astra) fixes

Director answer gate now counts planned inserts (`_carried`); overlay no longer lengthens the host; insert under the card;
strict `insert_log`; flag OFF ignores `insert_log` in the cli gate; a delivered mp4 without `master_lock.json` is a lock
error with the flag ON; a stale QC trim never widens the planned window (min of plan and trim); the asset bytes are read
once, checked against the review record and rendered from a copy (`verified_copy`); `approve` needs `--text-seen` and a PNG
that still matches the `draw` record; `draw` writes provenance per shot; merge keeps the head's page only, split keeps the
first part's. Tests: `test_director_answer_gate_*`, `test_merge_and_split_*`, `test_a_stale_longer_qc_trim_*`,
`test_the_overlay_keeps_the_host_clip_length_*`, `test_flag_off_gate_ignores_*`, and the extended `insert_log` / tool tests.

### Round-2 review (Codex astra) fixes

13 findings, all patched. The 2-round cap is used, so **these fixes have had no further Codex review**.

| finding | fix | test |
|---|---|---|
| gate credited time outside the delivered shot | `parse_insert_log(lock)` checks each row against `shot_timeline` | malformed-log test (undelivered window, unknown shot) |
| `approve` hashed twice and could certify swapped bytes | one hash, the same digest is checked and saved | `test_approve_certifies_the_digest_it_checked` |
| archived lock credited an unlocked delivery | flag ON: with an mp4 in `MASTER_OUTPUT` the lock must sit there; its `master_mp4` bytes are verified | `test_an_archived_lock_never_supplies_insert_credit_*` |
| render cropped approved words | fit whole page + blurred fill | `test_no_word_of_a_non_16_9_page_is_cropped_*` |
| concurrent approvals lost records | one record file per shot | `test_each_shot_has_its_own_record_*` |
| director gate accepted a page that never appears | `_page_text` applies the host window | `test_director_gate_rejects_a_page_that_can_never_show_*` |
| a later patch could erase a page-only fact | preservation check covers HIGH facts held by an earlier page | same test |
| flag OFF still affected patches and `draw` | `_caption_guard`, merge/split and the tool are flag-gated (tool exits 2) | `test_flag_off_a_stale_page_field_*`, tool test |
| web merge omitted inserts | `app.py` passes `project_dir` | `test_the_web_merge_passes_the_project_dir_*` (source check only) |
| five short inserts hid a spoken carrier | carriers not truncated when an insert is among them | `test_short_inserts_never_hide_a_later_spoken_carrier` |
| exact 2 s hold failed on float error | `EPS_S` tolerance for inserts only | `test_an_exact_two_second_hold_*` |
| QC trim alone gave planned credit | planned credit needs a numeric plan duration | same test |
| `10**400` crashed the parser | bounded range check | malformed-log test |

### Not in scope (documented, not built)

- No RED→AMBER change, no prompt change: T1-T5, T7, T8, T10 are as they were. The video prompt of the host is the same
  bytes with or without the insert (test: `compiled_prompt` equal before/after the patch).
- **Future option, not implemented, default OFF:** feed the Codex still to Muse I2V as the first frame of a take that
  animates the letter, behind its own flag (e.g. `readable_insert_i2v_v1`). A send is a P-IMG decision reserved to the
  Owner and needs probe P1 first.
- `lane_autopilot.py`, `broker*`, `headless_muse_client.py` untouched.

## Invariant checklist (test evidence)

Run: `PYTHONPATH=src python -m pytest src/muse_studio/tests/test_wp_r1_readable_insert.py -q`
Result after the round-2 fixes: `26 passed in 95.12s`.
Regression set (second command under "Test commands"): `1 failed, 325 passed, 9 xfailed in 226.00s`; the failure is
`seq_frames-afp` (see open defects).

Not proven by these tests: the round-2 fixes had no further Codex review (2-round cap used);
`test_the_web_merge_passes_the_project_dir_to_the_assembler` is a source check, the web endpoint is not run; no real
Codex draw has run.

- [x] Flag default OFF, JSON `true` only: `test_flag_is_json_true_only_and_window_rules`.
- [x] Flag OFF = byte-identical outputs: `test_flag_off_assemble_is_byte_identical_and_ignores_the_insert` (normalised clip
  sha, SRT, no `insert_log` key, even with a field + a reviewed asset present); preprod beats/shots identical
  with the flag ON and no insert: `test_flag_off_the_field_is_not_settable_and_compiles_unchanged`; existing golden
  `test_assemble_fast.py::test_flag_off_matches_golden_commands_and_bytes` still passes.
- [x] Subtitle ban holds, insert text never a cue: `test_assembler_overlays_the_insert_and_the_lock_carries_it` (SRT with
  the insert == SRT without it, insert text absent) and the compiled prompts unchanged in
  `test_planned_insert_clears_the_plan_only_fact_and_changes_no_prompt`.
- [x] `story_fact_audit` still fails a missing fact: planned page too long for its host stays HARD
  (`test_a_page_too_long_for_its_host_is_not_credited`); invented fact rejected
  (`test_insert_text_is_held_to_the_source_facts`); unreviewed/missing/replaced page → no credit
  (`test_unreviewed_missing_or_replaced_asset_is_not_overlaid`, farmer test step 2a); short shown window → `unreadable`
  (farmer test step 3); flag OFF ignores `insert_log` (step 4); malformed `insert_log` is a lock error
  (`test_a_malformed_insert_log_is_a_lock_error_not_a_credit`).
- [x] Insert asset provider-neutral: a PNG + `insert_log`; nothing imports a provider module (`studio_face` neutral module;
  `tests/test_provider_boundary_*` pass except `seq_frames-afp`, see open defects).
- [x] Master sha unchanged for films with no insert: flag ON, no insert on the shot → same normalised clip sha as flag OFF
  (same test as above, `out_c` vs `out_b`).
- [x] No Gemini/agy calls, no Muse sends, no Codex call in tests: the tool test injects a fake runner.
- [x] Fixture: the farmer letter ("$24,800 in 30 days or public auction") flows plan_only → assemble → story_fact_audit:
  `test_farmer_letter_flows_plan_only_to_assemble_to_story_fact_audit`.

## Handoff

### Decisions and why

- Host-attached overlay, not a new shot: no timeline/SRT/shot-count ripple, no new Muse send, and the host's audio carries on.
- Separate `insert_log` key, not a `super_log` kind: unknown kinds make `_resolve_lock_cards` reject the whole lock.
- T8 by construction (neutral prompt module) instead of patching the KF builder: zero edits to T8.
- Reviewer-verified text (no OCR): an unverified drawing never counts; it fails safe.
- Flags persist across re-`finish` only through a flags-only seed `story_bible.json` written before the first `finish`
  (`flag_overrides` is for one call only): same as the other `world_rules` flags.

### Files changed

`src/studio_face/readable_insert.py` (new), `tools/readable_insert.py` (new),
`src/muse_studio/core/story_fact_audit.py`, `master_assembler.py`, `preprod_director.py`, `screenplay_compiler.py`,
`src/muse_studio/cli.py` (master gate + `project_dir`), `src/muse_studio/app.py` (web merge passes `project_dir`), `tests/test_provider_boundary_coverage.py` (KNOWN_GAPS entry: the module is tested in the Muse suite only),
`src/muse_studio/tests/test_wp_r1_readable_insert.py` (new), this doc.

### Open defects / not done

- Codex still → Muse I2V first frame: not implemented (see above).
- The drawn text is checked by a reviewer only (no OCR); the Codex draw step has never run for real in this WP.
- Upstream lane/send/QC stages have no insert awareness: a host that Muse renders badly is still a QC matter.
- `master_assembler` cannot find the project dir if `output_mp4` is not under `<project>/MASTER_OUTPUT` and the caller does
  not pass `project_dir`; in that case no insert is overlaid (fails safe).
- Real-film use needs the seed-bible flag and `draw` + `approve` before assembly.
- The caption/insert source guard inherits the shared fact extractor's limits (a lone sentence-initial name is skipped; a
  multiword name matches on its first word): an invented surname on the page can pass. Pre-existing in `_caption_guard` /
  `story_fact_audit`; the reviewer's `--text-seen` check is the backstop. Not changed here.
- A merge drops a page that sits on a later member (its `at_s` was measured from that member): the audit then reports the
  fact uncarried and the director re-plans it.
- `tests/test_provider_boundary_coverage.py::...seq_frames-afp` fails without this WP: reproduced on a `git archive`
  copy of base `87202d0c` (1 failed, 30 passed, 8 xfailed). Not touched.

### Test commands

```
PYTHONPATH=src python -m pytest src/muse_studio/tests/test_wp_r1_readable_insert.py -q
PYTHONPATH=src python -m pytest src/muse_studio/tests/test_assemble_fast.py tests/test_astra_post_merge_review.py tests/test_qc_review_gaps.py src/muse_studio/tests/test_wp_n_story_facts_review.py src/muse_studio/tests/test_wp_mf_preprod_carry.py src/muse_studio/tests/test_wp_mf_preprod_director.py src/muse_studio/tests/test_wp_mf2_preprod.py src/muse_studio/tests/test_wp_p_preprod_converge.py src/muse_studio/tests/test_blank_sign_v1.py tests/test_provider_boundary_constants.py tests/test_provider_boundary_coverage.py tests/test_provider_boundary_registry.py tests/test_provider_boundary_sync.py -q -p no:cacheprovider
```

Next step: Owner/tech lead decides whether to run `draw` on a real film; I2V option stays behind its own future flag.
