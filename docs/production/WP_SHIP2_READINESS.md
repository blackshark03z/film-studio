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
