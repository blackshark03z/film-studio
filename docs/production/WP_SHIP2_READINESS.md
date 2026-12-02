# WP ship2-readiness: make ship run 2 need no hand edits (ship1e defects D16-D40)

Owner of the decisions: coordinator (Opus), 2026-12-02. Executor: one Claude session (Sonnet high) in its own
worktree, branch `claude/wp-ship2-readiness`. Evidence: `D:/film-work/ship1/defects.md` (git-ignored ledger; read the
entries named below, never quote account emails, proxies or cookies). Already done on main: D19 quota reader
(cbdaf9b0), D33/D34 onboarding + thread-load wait + `user_attachment_card` receipt (ab6ddfe4), D24 settle env
overrides (7c307ce6).

Goal: every hand step of ship1e becomes either an automatic behaviour or one official command, so ship run 2
(criterion 1 of `SHIP_STOP_LINE.md`) can run without hand edits of state, ledger, broker or runtime.

## Items (decided; implement in this order, one commit each, tests per item)

W1. Close a proven-not-delivered attempt (D25, D28, D32, D38, D39, D40). The biggest gap.
- Evidence that a batch was NOT delivered (any one): (a) a VM receipt saying the handoff input is missing
  (`missing_input`, `input_file_not_found`, `handoff_found=false`, `attempted=false` with that error), even without a
  request_id; (b) the dispatch receipt has `user_attachment_card: false` AND no result card was ever found.
- Automatic in intake: a job whose every child has evidence (a) closes as NOT_SENT: jobs DB child -> NOT_SENT, film
  ledger attempt PENDING_SEND -> RESOLVED/NOT_SENT (fenced), broker lease settled spent 0, autopilot `held` key
  removed, attempt NOT counted toward `max_attempts_per_shot` nor the 2-real-renders cap. D25's REQUEST_ID_MISMATCH
  on such a receipt must not make the job AMBIGUOUS.
- Official command for (b) and for older jobs: `lane intake --job <id> --reconcile-not-delivered` with the same writes;
  refuses (RECONCILE_NOT_APPLICABLE, nothing written) unless every child has evidence (a) or (b); prints per child
  which evidence it used. Dry run flag `--dry-run` prints the plan only.
- Removing a `held` key must always go with closing its film-ledger attempt (D39: option B removed keys but left
  PENDING_SEND, and the next run stopped STOP_HELD). Add a check: autopilot start reports any PENDING_SEND attempt
  whose job is not held and not in flight, with the exact command that resolves it.

W2. Declared-lost path for jobs on deleted or removed accounts (D26). `lane intake --job <id> --declare-lost
--reason "<text>"`: allowed only when the job's account is no longer in accounts.json or the lease pool; closes the
children LOST (not a render, not counted), ledger attempts RESOLVED/LOST, held key removed, lease settled spent 0.

W3. Design-changed stills job (D36: 5a9ea04152ca, SLOT_INELIGIBLE_DESIGN_CHANGED blocks SHOT_VERSION_UNRESOLVED).
A child AMBIGUOUS only for SLOT_INELIGIBLE_DESIGN_CHANGED is closed as SUPERSEDED (results kept on disk, never
promoted), which unblocks the new shot version. Automatic at intake; also reachable through W1's command.

W4. Accounts onboarding as one pipeline step (D19, D33, D34). `lane accounts onboard <account_id>` (and `--all-new`):
login check with stored cookies (never passwords, never mail codes unless OWNER_POLICY allows), Muse onboarding via
`_complete_onboarding_sync` (ab6ddfe4), usage probe, then ACTIVE in the lease pool. An account whose onboarding state
is `pending` (muse_onboarding.onboarding_state) is never ACTIVE. `_stale_probe` treats probed_at None as stale.

W5. Breaker and attempt counting (D18, D20, D21).
- A resume after STOP_OUTAGE re-arms the breaker (probes 0, one probe wave allowed); plus `lane autopilot
  --reset-breaker` (writes a backup of the state first).
- Only sends that reached Muse count as dead waves; broker refusals (NOT_SENT, never-probed, busy lease) do not.
- A send that failed with a provider outage (403 video_not_available, NOT_REGISTERED) does not count toward
  `max_attempts_per_shot`.

W6. Run-level faults stop once and flag nothing (D23). RUNTIME_MANIFEST_MISMATCH, missing python/browsers, env errors:
autopilot stops STOP_RUNTIME with the error, no item gets FLAGGED.

W7. Stale flags re-checked (D31, D30). Every wave re-evaluates HANDOFF_FIRST_FRAME_MISSING items: when the first frame
now exists and its sha is a promoted still of the shot's needs, the flag clears automatically. The STOP_HELD /
no-candidate message names chain-blocked shots and their held predecessor.

## Invariants (check each before commit)
- Nothing after Enter changes except receipt reading in intake. No resend of a batch with any result card, any
  RESULT child or any evidence of rendering. A batch without evidence stays held (safe default).
- No change to the 2-real-renders cap, the Codex/director caps, CAPTCHA/verification stop-all, lease fencing.
- Every state/ledger write goes through the existing writers (atomic, with history entry). No hand-written JSON.
- Flags: new behaviour that changes what gets resent (W1 automatic close, W3, W7 auto-clear) ships behind the
  existing `lane_stability_v1` flag (ON for ship run 2), with tests for flag OFF = old behaviour.
- No secrets, emails, proxies, account display names in code, tests, logs or docs.

## Tests and done
- Unit tests per item with fixtures shaped like the real ledger entries (D32 receipt text, D36 refusal text, D39 stop).
- Focused runs: the touched test files plus `test_lane_*`, `test_late_result_discovery.py`, `test_stop_all_r15.py`.
  Report the exact commands and summary lines. Do not run the full suite (~50 min) unless asked.
- Codex review (`codex-review.sh`, default astra high), max 2 rounds, fix confirmed High/Medium.
- Done = all items committed on the branch, tests green, Codex rounds done, a handoff section at the end of this file
  (decisions + why, files, open defects, test commands, next step), message to the coordinator. No merge to main,
  no runtime build, no real Muse sends: the coordinator merges and cuts the ship run 2 runtime.

## Handoff (executor session, 2026-12-03)

Branch `claude/wp-ship2-readiness-4adc14` (main 810e8e01 merged in). Not merged, not pushed, no runtime built, no real
send, no browser, nothing edited under `films/`, `projects/` or `D:/film-work/_rt/`.

### Commits
- 8663c4cf W1, 2978b2ef W2, 585be260 W3, 3c7cb68b W4, 540b4273 W5, 41d35eff W6, 6c697090 W7,
  51d3f1a0 W1 follow-up (Activity load wait, evidence (d)), 13210a07 Codex round 1 fixes, b6fc67a0 round 2 fixes,
  then the merge of main and W8 (last commit of the branch).

### Decisions (choice: why)
- W1 evidence (a) includes a `missing_handoff` code; the coded forms require the batch's own handoff zip to be named; a
  result zip holding receipts only is tolerated for (a). (b) needs a literal `user_attachment_card: false`, no
  `producer.download` row and a send >= 2 h old. The command re-opens only AMBIGUOUS / LANE_CUSTODY_AMBIGUOUS.
- W1: the autopilot refunds an undelivered send at most twice (`UNDELIVERED_MAX`), then flags NOT_DELIVERED_REPEATED.
  Behind `lane_stability_v1`: with the flag off a command-closed send is counted as before (W2 too).
- W1: by itself the autopilot takes evidence (a) only (`--reconcile-not-delivered --vm-receipt-only`); (b) and (d) are an
  operator's command. (b) also refuses while `stale_check.json` shows a task naming the batch that has not failed.
  (a) with a `late_result` needs that very zip in the batch dir (receipts only). Every not-delivered close holds the
  Muse batch lock while it writes.
- W1: a receipt inside a result zip counts too: a render claim, a success count, a listed shot or unreadable JSON
  refuses. A zip-citing `reclassified` record counts like `late_result`. (b) also refuses on `unopened_named`.
  (d)'s `history_seen` needs a 12-hex batch id on the header line.
- W2: the account must be absent from accounts.json AND the lease pool; any render trace refuses.
- W3: only exact results of re-designed shots close as INELIGIBLE_SPENT (DESIGN_CHANGED).
- W4: login with stored cookies only; never READY while onboarding is pending; a never-probed probed row is infinitely
  stale; retried after `NEVER_PROBED_RETRY_S` (2 h).
- W5: give-back and breaker changes are behind `lane_stability_v1`; `--reset-breaker` is explicit and unflagged, writes
  `autopilot_state.pre_reset_breaker_<ts>.json` first and is refused while a run is live. Outage give-backs are bounded
  (`OUTAGE_REFUND_MAX` 4). Policy / no-evidence failures still count. Under the flag a single probe prefers a still
  (a video probe cannot close the stills breaker: the root cause of D20).
- W6: not flagged (it changes no resend). A registered take whose QC could not run keeps QC_UNVERIFIED (safe hold); a
  producer-stage fault still goes through intake for custody; a refused promote is owed (`promote_owed`), not flagged.
- W7: behind `shot_design_v1` + `inrun_handoff_v1` + `lane_stability_v1`; once per frame sha; the still must still be
  PASS and promoted.
- W1 follow-up: the Activity list counts as loaded after 4 identical reads (cap 90 s, `AFP_ACTIVITY_LOAD_MAX_S`); an
  empty panel never counts. An unloaded read sets `inconclusive.not_loaded`, so it writes no no-result record, and
  `--reconcile-stale` needs `scan.loaded: true`. Evidence (b) never reads a discovery, so an unloaded "0" cannot count.
  Evidence (d) is command-only (never automatic) and needs, from a `stale_check.json` at most 2 h old, run >= 2 h after
  the send: main chat (and the receipt's chat URL when recorded) loaded and read to the top without the batch id;
  Activity list loaded and read whole in this machine's time zone; every task opened since the send names another
  batch; no muse_failure. Anything else stays held. `--stale-check` opens every task since the send (no 6 h window),
  and (d) also needs `thread.history_seen`: another batch's relay message seen in the main chat, so an unrendered
  history is never read as "absent". An account whose first relay was the lost one stays held.
- W4: a chat that never loaded gives onboarding `unknown`, which `lane accounts onboard` never makes ACTIVE.

### W8: receipt identity by content hashes (coordinator add-on, ship1 D51)
- Behind `lane_stability_v1`, video only. The producer (`classify_children`: the live run and `reclassify`) and AFP
  intake (`decide_child`) each prove it from the files. Evidence key: `identity_from="content_hashes"`.
- All of: no `request_id` in the slot receipt or its batch item; exactly one batch receipt and it names this batch; the
  slot receipt names this batch; both name the shot and a success status; `input.handoff_sha256` is the sha of
  `<batch>_handoff.zip`; both carry `prompt_sha256` and `first_frame_sha256` equal to what that zip holds for this
  request id (recomputed from its prompt and first-frame bytes); the clip is `<slot_id>.mp4` and its sha is the batch
  item's (any sha the slot receipt states agrees); no failed entry for the slot.
- Expected hashes come from the dispatched zip: the request id ties its folder to the AFP request, the batch receipt
  binds the zip by sha. A present, different `request_id` stays a mismatch. Stills are not covered (stay held), and a
  slot receipt without `batch_id` is not combined with the D18 voucher.
- Replay on a scratch copy of the real job f142d75e2d0a: flag off = 6 AMBIGUOUS / RECEIPT_CONFLICT (as recorded);
  flag on = 6 RESULT, `reclassify_job` = COMPLETED with the 6 ledger entries RESOLVED / RESULT_RECEIVED; the intake
  identity check proves 6/6 (before: RECEIPT_IDENTITY_MISMATCH:request_id). NOT replayed: the intake decision against
  the real jobs DB, broker and film ledger (covered by fixtures only).
- No Codex review for W8 (the 2-round cap was used on W1-W7).
- To release f142d75e2d0a (not done: no runtime build, no edits under `projects/`): a runtime holding this branch AND
  `world_rules.lane_stability_v1: true` in `projects/farmer25_ship1/story_bible.json` (not set today; it also switches
  the other flagged behaviour on, so that is the coordinator's call); then `python -m muse_studio.pool_runner
  reclassify <job_dir>`; then `lane intake --job <id>` (plain while the AFP job is ADMITTED;
  `--reconcile-late-result` if it is held AMBIGUOUS / LANE_CUSTODY_AMBIGUOUS).

### Codex review (astra high, 2 rounds, the cap)
- Round 1: 6 High, 4 Medium. Fixed 9; the W3 mixed job is left (below).
- Round 2: 6 High, 2 Medium. Fixed 6 (zip receipts, `reclassified`, unopened named task, `history_seen` regex, a
  judge fault flagging or feeding waves, a final judge fault reported as ITEMS_FLAGGED). Those fixes had no third
  review round.
- Not changed, "the batch lock is released before the broker settles at 0": the lock covers proof re-check and the
  decision write. The settle only follows that committed decision, and a result arriving after any audited close is
  never auto-registered, before or after the settle.
- Not changed, "login saves READY with onboarding `unknown`": main read the same unloaded chat as `none` and saved
  READY. `lane accounts onboard` refuses to activate it, and the send path re-checks for a pending question after the
  thread loads (`_wait_for_thread_loaded`, then `_is_chat_ready`). Marking a slow account ERROR is what D47 removed.

### Open defects / limits
- Old `stale_check.json` files have no `scan.loaded` / `thread`: run `recover-result --stale-check` again.
- Evidence (d) and the load wait are tested on fake DOMs only. The thread scroll scripts and the "4 identical reads"
  rule have not run against the live page; the first real `--stale-check` should be read before `--reconcile-not-delivered`.
- (d) assumes a send lands in the main chat or in the chat URL its receipt recorded. A side chat with no URL of its own
  is covered only by the Activity check. A thread longer than 150 scroll steps is never "read to the top": stays held.
- Jobs 6fadc533be67 and bade8ecde02b have no `user_attachment_card` key: only (d), after a fresh stale check, closes
  them. Job 64fc7573c672 has a `producer.download` row, so `--declare-lost` refuses it; try
  `--reconcile-not-delivered`.
- W3 (Codex round 1, Medium, left open): the command does not close a held job mixing design-changed and
  already-decided siblings; it stays held. With `lane_stability_v1` on, the first intake decides such a batch itself, so
  only a job held by an earlier runtime can have this shape (D36's job is not mixed). Closing it needs a partial
  re-open in the job/broker writers.
- Seen while doing W8, not changed: `BatchPackager.unpack_batch_result` lists a shot whose status is "success" under
  `failed_shots` (it accepts only none / ok / OK / COMPLETED), so such a batch records `unpack_verified: false`.
  Custody does not read that field.
- Pre-existing on main, not touched: 2 failures in `tests/test_m3_import_boundary.py`
  (`headless_muse_client.py`, `src/muse_studio/tests/test_assemble_prewarm.py` name film_pipeline).

### Files
`src/film_pipeline/agentic/{lane_intake,lane_autopilot,lane_runner,lane_accounts,broker}.py`, `src/film_pipeline/cli.py`,
`src/muse_studio/cli.py`,
`src/muse_studio/core/{account_manager,headless_muse_client,late_result,lane_producer,parallel_pool_engine}.py`, tests
`tests/test_ship2_*.py`, `src/muse_studio/tests/test_ship2_*.py`.

### Test commands (Git Bash, from the repo root; PowerShell does not expand the globs)
After the merge of main, with W8 applied:
```bash
export PYTHONPATH=src
# A
python -m pytest -q -p no:cacheprovider tests/test_s1_*.py tests/test_ap1_autopilot_fixes.py \
  tests/test_wave_scheduler_v1.py tests/test_spec_takes_v1.py tests/test_so*.py tests/test_wp_g5_lane.py \
  tests/test_gap_g4_take_qc.py tests/test_wp_s_stale_close.py tests/test_gate_rating_and_stale_audit.py \
  tests/test_late_result_intake.py tests/test_s2_lite_*.py tests/test_m3_import_boundary.py
# B
python -m pytest -q -p no:cacheprovider src/muse_studio/tests/test_late_result_*.py \
  src/muse_studio/tests/test_wp_s_*.py src/muse_studio/tests/test_review_d30_stale.py \
  src/muse_studio/tests/test_stale_lock_d33.py src/muse_studio/tests/test_stop_all_r15.py \
  src/muse_studio/tests/test_lane_*.py src/muse_studio/tests/test_muse_onboarding.py \
  src/muse_studio/tests/test_handoff_size.py src/muse_studio/tests/test_round_a_lane_muse.py \
  src/muse_studio/tests/test_s1_receipt_drift.py src/muse_studio/tests/test_s5_stills_lane.py \
  src/muse_studio/tests/test_design_marks_d3.py src/muse_studio/tests/test_i2_session_id.py \
  src/muse_studio/tests/test_ship2_*.py tests/test_ship2_*.py tests/test_lane_*.py
```
- A: 2 failed, 1201 passed, 1 skipped (the 2 are the pre-existing boundary tests)
- B: 1161 passed

### Next step (coordinator)
Review, merge, build the ship run 2 runtime from main with `lane_stability_v1` ON. Before the run: `lane accounts
onboard --all-new`; close the old held jobs with `lane intake --job <id> --reconcile-not-delivered --dry-run` first;
`lane autopilot --reset-breaker` only if the breaker is still open. For f142d75e2d0a see W8.
