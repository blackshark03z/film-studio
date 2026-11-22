# Round B plan (M4 reopened + M5, Muse TL, 2026-11-22) — ACCEPTED with changes, coordinator 2026-11-22

Worktree `D:\AI FILM MAKER\wt-round-b`, branch `studio/round-b` @ c011774f (docs: M4 reopened as phase A). Scratch data
and `--simulate` only. No real Muse data, account, cookie or halt is touched, OWNER_PAUSE stays in place, and
Appendix M is out of scope.

**Shape.** Phase A is Round A in full: contract §5 plus the §14 "Round A tests". It ends in a checkpoint. Phase B is
the Round B bridge. One runtime tag is cut, at the end of phase B.

**Executor.** One Sonnet-high child session at a time, working in this worktree. The Opus TL reviews every diff
before the next step starts.

## 1. What exists vs. what is missing (read-only mapping @ c011774f)

**AFP side: built.**
- `agentic/broker_api.py`:
  - acquire :136 (a replay gets `LEASE_EXISTS` with the token withheld, :144);
  - `check_before_enter(..., child_keys, epoch, incarnation)` :230;
  - mark :257, settle_not_sent :327, halt :345;
  - `halt_file_lock_path` :366, `halt_file_lock` :374;
  - allocator_claim :420, allocator_release :431.
- The CLI `afp-film broker <verb>` takes `--token-stdin`, a repeatable `--child` and `--incarnation` (cli.py:629-660).
- Also built: `afp-film halt clear --include-pending` (cli.py:882-897) and `afp-film lane prepare|intake|status`.
- `agentic/lane_ledger.py` has ledger_path, film_ledger_lock, read_ledger and update_attempts. It has **no** attempt
  creator.
- `agentic/lane_jobs.py:376` builds `batch_request.json`.
- `agentic/lane_intake.py:121` reads `lane_result.json`.

**Muse side (`src/muse_studio`): missing.**

| Item | State | Where |
|---|---|---|
| `python -m muse_studio.cli job-dir <film_project> <batch_request.json>` | MISSING | cli.py has no such subparser |
| `pool_runner --batch-request`, slots honoured exactly, `--account` turns failover off | MISSING | pool_runner.py args :41-153 (only `--lane` → local `lane.json`) |
| Lease token read once from stdin | MISSING | — |
| Film-ledger record before Enter | MISSING | there is only the per-project PENDING_SEND ledger (parallel_pool_engine.py:709, :1404) |
| `lane_result.json` with `children[]` | MISSING | intake reads it; the tests write fakes (`tests/s2_lite_support.py`) |
| Lane-mode restrictions (no auto-login/OTP, `--ui-sync` refused, write set) | PARTIAL | `_runtime_bootstrap.lane_mode()` :61, `refuse_in_lane_mode` :71 |
| Broker client | MISSING | `lease_guard` = the local `_send_allowed` → `LeaseRegistry` (parallel_pool_engine.py:415, :712, :1409) |
| `enter_issued`, ENTER_NOT_ISSUED, BROKER_CHECK_UNCERTAIN | MISSING | — |
| Halt lock, `halt_pending/` marker, HALT_PENDING_UNWRITTEN, exit 4 | EXISTS | send_halt.py:134, :256, :286-338; pool_runner.py:156 |
| Single name `HALT_PUBLICATION_PENDING` | PARTIAL | Muse writes `PENDING` (send_halt.py:308, :338); intake matches `PENDING` (lane_intake.py:22, :794) |
| Allocator refusal, `lane accounts --json` probe | MISSING | lane.py:344-372 has only open/status/renew/close/gc |

**Constraint.** `tests/test_m3_import_boundary.py` forbids `muse_studio` from importing `film_pipeline`. Every AFP call
is therefore a subprocess of the same runtime.

## 2. Decisions (coordinator, 2026-11-22)

- **Q1 Scope.** Phase A covers all of §5 plus the §14 Round A tests, mapped 1:1 in §4. Phase A ends with:
  - a Codex checkpoint with no High in scope;
  - identical B14 `--simulate` parity.
  Both come **before B3 starts**. One tag is cut, at the end.
  - `lane_result.json` is written atomically (tmp + fsync + `os.replace`).
  - Reconciliation must still work without `lane_result.json`.
- **Q2 Broker client.** `muse_studio/core/broker_bridge.py`.
  - argv: `[sys.executable, "-B", "-m", "film_pipeline.cli", "broker", <verb>, "--token-stdin", ...]`.
    - No shell.
    - The environment is inherited.
    - On Windows, `CREATE_NO_WINDOW`.
  - It is the **only** `muse_studio` module that names `film_pipeline`, even as a string. Extend
    `test_m3_import_boundary.py` to assert exactly that.
  - Timeout: first measure the cold-start p95 of `film_pipeline.cli broker check` (n ≥ 20). Then set the timeout to
    max(20 s, 3 × p95) and record both numbers in the report.
  - On timeout, kill the whole process tree. The result is UNCERTAIN, which maps to AMBIGUOUS, never to NOT_SENT.
  - Parsing is strict: exactly one JSON object with a code from the known set. Anything else is UNCERTAIN.
  - Tests assert:
    - the token is absent from argv, env, logs and the job dir;
    - no Muse lock is held during a call.
- **Q3 Film-ledger writer.** ACCEPT the new AFP verb `afp-film lane record-attempt`.
  - It reads stdin JSON and takes no token. It is backed by `lane_ledger.py`, which stays the only writer and lock
    owner.
  - Order and placement follow §5 exactly.
  - It is called through the same subprocess helper in `broker_bridge.py`.
  - If the record fails or times out: no Enter, and the attempt is treated as possibly recorded (blocking).
  - Test: a record timeout, then a second lane on the same take identity → refused.
- **Q4.** The AFP supervisor stays out of Round B (S5/A3, backlog item 4). Tests drive `pool_runner` directly and write
  the token on its stdin.
- **Other decisions.**
  - `HALT_PUBLICATION_PENDING` is the single name. Muse, intake and their tests change in the same commit, with no
    dual-name fallback.
  - The standalone path keeps `LeaseRegistry`.
  - B14 parity must be identical after phase A and again after phase B.
  - The B7 drills add the Round A token check after `kill -9`. The real halt sha is asserted before and after every
    drill batch.

## 3. Steps

### Phase A: Round A (M4)

1. **A1 Subprocess bridge + p95.**
   - Measure the broker-check cold start (scratch `AFP_STATE_DIR`, n ≥ 20) and write the result to
     `_archive/round_b/a1_broker_p95.json`.
   - `broker_bridge.py`: one `_run(verb_argv, stdin_obj, timeout)` helper used for every call:
     - it kills the process tree on timeout;
     - its parser is strict;
     - it returns a result type `OK | NOT_SENT_PROVEN | REFUSED(code) | UNCERTAIN(reason)`.
   - Extend the boundary test.
   - Unit tests use a fake CLI (a scratch module on `PYTHONPATH`) and cover: lost reply, timeout, garbage, two JSON
     objects, unknown code, OSError, token not in argv or env.
2. **A2 `afp-film lane record-attempt`** (AFP side, `cli.py` + `lane_ledger.py`):
   - one locked check-and-record for the whole batch, following §5 steps 1-3;
   - refusals: `FILM_LEDGER_UNREADABLE`, `BLOCKED_BY_FILM_LEDGER`, `TAKE_IDENTITY_EXISTS`, `REBIND_REFUSED`;
   - the four §5 rebind rules;
   - no broker call made under the lock.
   - AFP tests: concurrent record (exactly one attempt per identity, nothing lost), unreadable ledger, and rebind
     accept and refuse.
3. **A3 `cli job-dir`.**
   - Builds the job dir deterministically and byte-identically: the manifest subset, first frames, references and
     `render_fingerprints.json`.
   - Sends nothing.
4. **A4 Lane producer** in `pool_runner` and the engine:
   - `--batch-request`, `--film-project` and `--account` (exactly one; failover off), lane mode only;
   - the token is read once from stdin and kept in memory only; without it the run is refused;
   - tag, commit and manifest-sha mismatch → refused;
   - exact slots; two takes of one shot version → refused; a digest that differs from the frozen fingerprint →
     `STALE_INPUT` with nothing sent;
   - before Enter: `record-attempt`, then the job-dir PENDING_SEND as today;
   - there is no `update-attempt` verb: the film-ledger attempt stays PENDING_SEND for the whole lane run, the job-dir
     ledger carries UNCONFIRMED / RESOLVED / NOT_SENT, and only intake settles the attempt (contract §5, §10);
   - per-child RESULT (§10): partial ZIP, receipt sha, request_id, duplicate or unknown slot → AMBIGUOUS;
     NO_RESULT_IN_BATCH is never re-admitted;
   - `lane_result.json` with `children[]` and the ffprobe quality evidence, written atomically;
   - exit 2/3 write no film-ledger attempt.
5. **A5 Lane-mode restrictions and accounts.**
   - No auto-login or OTP path is reachable: a stale session gives NEEDS_LOGIN, NOT_SENT_PROVEN.
   - `--ui-sync` is refused and `PROJECTS_DIR` stays untouched.
   - A write-set snapshot test checks §6.
   - `accounts.json` survives 3 lanes plus a UI edit with nothing lost, and a reader error never yields `[]`.
6. **A6 Round A test file + checkpoint.**
   - `tests/test_round_a_lane.py` is cross-package and real-CLI. Muse-only cases go in
     `src/muse_studio/tests/test_round_a_lane_muse.py`. Every §14 Round A row maps to one named test (§4).
   - The TL then runs the checkpoint:
     - targeted suites GREEN;
     - B14 `--simulate` parity identical;
     - Codex review with no High in scope;
     - the confirmed findings fixed and committed.
   - **B3 does not start before this checkpoint passes.**

### Phase B: Round B (M5)

7. **B3 Pre-Enter gate.** The lane-mode `lease_guard` runs, in this order:
   film-ledger record (A4) → R15 gate → `broker check(child_keys, epoch, incarnation=INCARNATION_ID)`, with no Muse
   lock held → `enter_issued = True` → Enter.
   - OK followed by Enter → UNCONFIRMED, then `mark` per child.
   - NOT_SENT_PROVEN → RESOLVED / NOT_SENT with `fenced: true`.
   - Anything else → no Enter, BROKER_CHECK_UNCERTAIN, AMBIGUOUS.
   - OK without Enter → `mark(NOT_SENT, ENTER_NOT_ISSUED)`, from the same incarnation only.
   - The standalone path keeps `LeaseRegistry`.
8. **B4 Halt bridge.**
   - After the locked `muse_halt.json` publication and the lock release → broker `halt(provider="muse")`. If that
     fails → exit 4, and intake sets the AFP halt.
   - `halt_publication` ∈ {PUBLISHED, HALT_PUBLICATION_PENDING, HALT_PENDING_UNWRITTEN}, the single name in Muse and
     intake and their tests, in one commit.
   - An unreadable `halt_pending/` → the lane gate refuses.
9. **B5 Allocator single mode + probe.**
   - `core/allocator_claim.py` reads `<AFP_STATE_DIR or ~/.afp>/allocator_owner.json` and never writes it.
   - `lane open` and standalone real-send `pool_runner` refuse with `ALLOCATOR_IS_BROKER`, or with `ALLOCATOR_UNKNOWN`
     when the claim is unreadable or invalid. The refusal comes before any write.
   - Lane mode requires `afp-broker`.
   - `--simulate` is never refused.
   - `python -m muse_studio.lane accounts --json` prints account_id, status, weekly_remaining_pct and probed_at, and
     nothing else (whitelist).
10. **B6 §14 Round B tests**, 1:1 (§5): `tests/test_round_b_bridge.py` and
    `src/muse_studio/tests/test_round_b_lane.py`.
    - Real broker on a scratch `AFP_STATE_DIR`.
    - Scratch `MUSE_DATA_DIR` and `MUSE_HALT_FILE`.
    - A fake page at `pre_submit_gate`, so no browser.
11. **B7 Close-out**, run by the TL:
    - Codex review with no High; the confirmed findings fixed;
    - full AFP + Muse suite GREEN;
    - new tag `studio-rt-<yyyymmdd>-N`, built and checked with `runtime check` plus a negative control, the old tags
      untouched;
    - drills on scratch:
      - kill after Enter → AMBIGUOUS → reconciled;
      - kill the brain mid-film → zero resends;
      - token search after `kill -9`;
      - B14 parity;
      - the real halt sha asserted before and after every batch;
    - the H1 probe;
    - `_archive/round_b/ROUND_B_REPORT.md`, with the p95 and the timeout;
    - MERGE_INVENTORY rows M4 and M5 closed.

## 4. §14 Round A test map (phase A)

| §14 Round A case | Test | Step |
|---|---|---|
| batch_request honoured exactly | `test_a_request_exact_slots` | A4 |
| Two takes of one shot version refused | `test_a_two_takes_refused` | A4 |
| Duplicate take identity refused unless valid rebind | `test_a_duplicate_identity_refused` | A2/A4 |
| Stale digest → STALE_INPUT, no send | `test_a_stale_input` | A4 |
| Failover off with `--account` | `test_a_failover_off` | A4 |
| Two lanes of one film in parallel | `test_a_two_lanes_parallel` | A4 |
| `lane_result.json` with `children[]` (atomic) | `test_a_lane_result_children` | A4 |
| PENDING_SEND, job A killed before intake → job B (other wave) BLOCKED_BY_FILM_LEDGER, 0 sends | `test_a_ledger_blocks_after_kill` | A2/A4 |
| Two lanes recording at once → one attempt per identity, nothing lost | `test_a_ledger_concurrent_record` | A2 |
| Unreadable film ledger → refused | `test_a_ledger_unreadable` | A2 |
| Record timeout, then a second lane on the same identity → refused (Q3) | `test_a_record_timeout_blocks` | A1/A4 |
| Rebind: settled + fenced NOT_SENT + matching → accepted, history kept, one identity | `test_a_rebind_accepted` | A2 |
| Rebind of unfenced / AMBIGUOUS / non-matching → refused | `test_a_rebind_refused` | A2 |
| Partial ZIP → only matching slots RESULT, rest AMBIGUOUS | `test_a_partial_zip` | A4 |
| No receipt sha, wrong request_id, duplicate or unknown slot → AMBIGUOUS | `test_a_result_mismatch` | A4 |
| NO_RESULT_IN_BATCH never re-admitted | `test_a_no_result_not_readmitted` | A4 |
| Design change while outstanding → blocking, `result_eligible: false`, account HELD | `test_a_design_change_outstanding` | A4 |
| No auto-login / OTP → NEEDS_LOGIN, NOT_SENT_PROVEN | `test_a_no_auto_login` | A5 |
| `--ui-sync` refused, `PROJECTS_DIR` untouched | `test_a_ui_sync_refused` | A5 |
| Write-set snapshot shows only allowed paths | `test_a_write_set` | A5 |
| 3 lanes + UI edit keep `accounts.json` valid; reader error never `[]` | `test_a_accounts_concurrent` | A5 |
| Token missing on stdin → refused | `test_a_token_missing` | A4 |
| No token on disk or in logs after a normal run AND after `kill -9`; never in argv | `test_a_token_never_stored` | A4 |
| Exit 2/3 write no film-ledger attempt | `test_a_exit23_no_attempt` | A4 |
| Tag / commit / manifest-sha mismatch → refused | `test_a_tag_mismatch` | A4 |
| `cli job-dir` deterministic, sends nothing | `test_a_job_dir_deterministic` | A3 |
| Ledger gone/unreadable + broker SUBMITTING → AMBIGUOUS, never NOT_SENT | `test_a_reconcile_no_ledger` | A6 |
| No attempt + valid ledger → NOT_SENT only after `settle_not_sent` commits; `fenced` only after | `test_a_reconcile_settle_then_fence` | A6 |
| Boundary: only `broker_bridge.py` names `film_pipeline` | `test_m3_import_boundary` (extended) | A1 |
| Token absent from argv, env, logs and job dir; no Muse lock held during a call | `test_bridge_token_and_locks` | A1 |

## 5. §14 Round B test map (phase B)

| §14 case | Test | Step |
|---|---|---|
| Settlement race: settle first → lane check refused (fenced), 0 sends | `test_race_settle_first` | B3 |
| Settlement race: check first → settle refused, child AMBIGUOUS | `test_race_check_first` | B3 |
| NOT_SENT_PROVEN before Enter → NOT_SENT; re-check refused | `test_check_not_sent_proven_fenced` | B3 |
| Lost reply / timeout / ALREADY_SUBMITTING / unreachable → no Enter, AMBIGUOUS | `test_check_uncertain_{lost,timeout,already,unreachable}` | B3 |
| Batch check all-or-nothing | `test_check_all_or_nothing` | B3 |
| Original incarnation, enter_issued False → ENTER_NOT_ISSUED accepted | `test_inc_original_not_issued` | B3 |
| Original incarnation, enter_issued True cannot claim | `test_inc_original_issued_refused` | B3 |
| Replacement lane mark refused, AMBIGUOUS | `test_inc_replacement_refused` | B3 |
| Acquire replay returns no token | `test_acquire_replay_no_token` (lane side) | B6 |
| Halt between own gate and broker commit → committed before or refused | `test_halt_between_gate_and_commit` | B4 |
| Both write orders | `test_halt_order_{muse,afp}_first` | B4 |
| Broker unreachable → Muse halt under lock, exit 4, intake sets AFP halt | `test_halt_broker_unreachable` | B4 |
| Lock timeout → no unlocked write, marker before first retry, no sends, exit 4, intake resumes | `test_halt_lock_timeout_marker` | B4 |
| Two lanes: A latches marker, B's check refused, 0 sends | `test_halt_two_lanes` | B4 |
| Unreadable `halt_pending/` → check and lane gate refuse | `test_halt_pending_unreadable` | B4 |
| Clear without / with `--include-pending` | `test_halt_clear_pending` (lane-written marker) | B4 |
| Lock held + marker dir unwritable → exit 4 HALT_PENDING_UNWRITTEN | `test_halt_pending_unwritten` | B4 |
| Claim afp-broker → `lane open` + standalone refuse, write nothing; `--simulate` runs | `test_alloc_is_broker` | B5 |
| Claim unreadable/invalid → ALLOCATOR_UNKNOWN; lane refuses | `test_alloc_unknown` | B5 |
| No claim → lane refuses; standalone runs | `test_alloc_absent` | B5 |
| allocator-release refused with leases/unresolved; success removes claim | `test_alloc_release` | B6 |
| Muse never writes `allocator_owner.json` | `test_alloc_never_written` | B5 |
| Probe JSON has no secret field | `test_probe_whitelist` | B5 |
| A Muse block sets both halts | `test_block_sets_both_halts` | B4 |
| Drill: kill after Enter → AMBIGUOUS → reconciled | D1 | B7 |
| Drill: kill brain mid-film → zero resends | D2 | B7 |
| Drill: token after `kill -9` (Round A) | D3 | B7 |

## 6. Done

- **Tests.** All §14 Round A and Round B tests are green. The rule tests are unchanged and green.
- **Checkpoint.** The phase A checkpoint passed: B14 parity identical and Codex with no High.
- **Final Codex review.** No High.
- **Full suite.** GREEN, excluding only the 2 known real-data node ids.
- **One new tag.**
  - It is built.
  - `runtime check` passes, and a negative control fails as expected.
  - The old tags are untouched.
- **Drills, H1 and parity.** The drills D1-D3, the H1 probe and the final B14 parity all PASS, on scratch only.
- **Real halt.** The sha is unchanged (d96b396e6f9ede3e…) before and after every drill batch.
- **Report.** `ROUND_B_REPORT.md` records the p95 and the timeout, and MERGE_INVENTORY rows M4 and M5 are closed.

## 7. Checkpoint (A4 executor) - 2026-11-22

**Commits** (branch studio/round-b, on top of c13bac46):
- `f6dbab31` fix(lane-ledger): `record_attempts` wrote `result_eligible: false`, so `lane_intake.py:413` returned AMBIGUOUS
  `LEDGER_ATTEMPT_FENCED_OR_INELIGIBLE` for every RESULT. It now writes `true` (`lane_ledger.py:368`, docstring updated);
  contract s5 step 3 lists the full record-time value set; `test_a_ledger_record_attempt.py:97` expects it.
- `52cba33d` A4 gap check: contract s5 "After the record" and s10, plus this plan's A4 line, now say there is no
  `lane update-attempt` verb; three new tests and one stronger assertion (below).

**New or changed tests** (`tests/test_round_a_lane.py`, `src/muse_studio/tests/test_round_a_lane_muse.py`):
- `test_a_recorded_attempt_is_result_eligible`, `test_a_record_then_result_is_accepted_and_settles_the_attempt` (real
  record-attempt -> broker check -> RESULT -> intake REGISTERED, attempt RESOLVED / RESULT_RECEIVED),
  `test_a_ineligible_attempt_makes_the_result_ambiguous` (negative). The first two fail with the old `false`.
- `test_a_recorded_never_sent_attempt_settles_from_broker_not_sent`: real recorded attempt + broker `settle_not_sent` +
  lane child NOT_SENT_PROVEN -> intake NOT_SENT / BROKER_COMMITTED_NOT_SENT, attempt RESOLVED / NOT_SENT, fenced.
- `test_a_too_many_slots_refused_before_record`: the lane subprocess refuses 7 slots with no film ledger, no job dir, no send.
- `test_a_ledger_blocks_after_kill` now asserts the killed lane left PENDING_SEND (blocking) for every slot.

**Checked, no change needed**
- Check order in `lane_producer.run_lane_videos`: `load_request`, `validate_lane_request` (slots, two takes, duplicates),
  `check_runtime`, `BatchLock`, `job_dir_started`, `build_job_dir` (STALE_INPUT), then the engine; `record_before_enter` is
  inside `_lane_send_async`. So every refusal precedes the record. Already pinned by `test_a_stale_input`,
  `test_a_two_takes_refused`, `test_a_duplicate_identity_refused`, `test_a_exit23_no_attempt` (no film ledger written).
- Intake: no bug found. A recorded-but-never-sent attempt is settled by intake (broker NOT_SENT + lane NOT_SENT_PROVEN).
  `lane_intake.py` and `send_halt.py` were not touched.

**Tests** (4-file targeted command): 73 passed, 1 skipped. The brief's baseline at c13bac46 was 62 passed, 1 skipped; this
work adds 5 tests, so 11 of the difference is not accounted for by my changes (the baseline figure was not re-measured).
The skip is `test_a_design_change_outstanding` in `tests/test_round_a_ledger.py` (A5 gap). One earlier full run had
`test_a_two_lanes_parallel` fail once (second lane exit 1, machine under load from other sessions); it passed 8/8 alone
and in the repeat full run. Possible flake, cause not found; watch it.

**Still open in A4 / for later**
- A5 gap: no code path sets `result_eligible: false` on the FILM-ledger attempt for a design change
  (`parallel_pool_engine.py:1151-1167`). The job-dir ledger does carry it (`test_a_design_change_outstanding` in the Muse
  file asserts that), the film-ledger attempt stays `true` -> intake would accept a stale RESULT. Skipped test in
  `test_round_a_ledger.py` marks it. Needs a verb or a writer decision (there is no `update-attempt`).
- Job-dir ledger `result_eligible` semantics (false at PENDING_SEND, true at RESULT_RECEIVED) differ from the film ledger
  (true from record). Left as is; do not unify without a decision.
- s4 map names that do not exist: `test_a_reconcile_no_ledger`, `test_a_reconcile_settle_then_fence` (A6, not built),
  `test_m3_import_boundary` (A1 extension, no such test found); `test_a_job_dir_deterministic` lives in `test_a3_job_dir.py`
  and the CLI one is `test_a_cli_job_dir_deterministic`. All other A4 rows have a test.
- A5 (lane restrictions, no auto-login, `--ui-sync`, write-set) and A6 not started.

**Wiring needed / intake findings:** none.

## 8. Checkpoint A5 (executor) - 2026-11-22

Commits: A5.1 `9b1146ad`, A5.2 `8807aafb`, A5.3 `e46ab34f` (halt publication names, contract s11) + `7566f01a`
(broker_halt on the non-lane HALTED exit path). All on `studio/round-b`.

- **A5.1** durable `ineligible_reason` mark (DESIGN_CHANGED / SHOT_REMOVED) in the job-dir ledger; intake holds marked
  slots AMBIGUOUS. Same-process marked slots are downgraded to AMBIGUOUS.
- **A5.2** lane restrictions: no implicit login (`NEEDS_LOGIN`, exit 1), `--ui-sync` is an explicit no-op flag that lane
  mode refuses, write-set snapshot test, `accounts.json` untouched test. The engine hook is lane-side (the TL pointer was
  the non-lane path).
- **A5.3** the lane reports `HALT_PUBLICATION_PENDING` / `HALT_PENDING_UNWRITTEN` (names intake recognises) plus
  `broker_halt` (OK / BROKER_HALT_FAILED / null, informational). A real halted lane_result drives the real intake ALARM
  `MUSE_<name>` (test in `tests/test_round_a_lane.py`). `pool_runner._halt_publication` and `cli videos` also record
  `broker_halt`. Contract s8 and s11 (lock order, intake names) updated.

**Tests (offline, targeted):** 14-file set (7 in `tests/`, 7 in `src/muse_studio/tests/`) = 376 passed, 0 failed
(8 min). `test_a_two_lanes_parallel` flaked once earlier (exit 0,1; not reproduced in later runs).

**Open / known nits:**
- `send_halt.notify_broker` keeps `kind="CAPTCHA"`: `halt_info()` carries no block kind, so there is none to pass.
- The PUBLISHED lane case is not run end to end (`notify_broker` would call the real broker bridge); only the two
  not-published names use a real lane run.
- A6-fix: see the next section.

## 9. Checkpoint A6-fix (executor) - 2026-11-22

One commit per item, each with a test that failed before the fix, on `studio/round-b`:
- **H2** `b53dd7eb`.
- **H3** `804134f2`: take identity of existing ledger entries and attempts is validated.
- **M4** `dee1463e`: `_main_lane` sets the lane id, so a published halt reaches the broker.
- **M5** `bfe22fa1`: a missing per-slot receipt is AMBIGUOUS `RECEIPT_MISSING`, not RESULT.
- **H1** `5e3abf86`: intake re-checks every RESULT child against the LIVE design with the same predicate as
  `lp.design_marks`, now ONE function in the new light module `muse_studio/core/design_check.py` (also the single
  definition of the render fingerprint, used by `autoprod_orchestrator._render_fingerprint`). Redesigned -> AMBIGUOUS
  `SLOT_INELIGIBLE_DESIGN_CHANGED`; removed -> `SLOT_INELIGIBLE_SHOT_REMOVED`; unreadable design -> AMBIGUOUS
  `DESIGN_UNREADABLE` (fail closed; the lane stays fail open). AFP calls it through a child process (no in-process import).
  Contract s10 (#6 and the table) updated.

**Tests (offline, targeted):** 14-file set + `test_design_check.py` = 507 passed, 2 skipped, 0 failed (8m44s).

**B14 `--simulate` parity rerun: yes**, because H1 touched `_render_fingerprint` (non-lane code path). Baseline `c011774f`
output reused; run side `5e3abf86` on a fresh fixture copy: `B14_PARITY_OK: 21 children, 8 batches, 448 fields identical`
(both sides exit 1 / INCOMPLETE, as pinned in MANIFEST.json). No real send.

**Open:** symlink tests cannot run on this Windows box (skipped); leftover scratch `C:14` (~470 MB, `fx_*`, `data_*`,
`afp_*`, `dump*`), delete not done (a recursive delete of the whole dir was denied).

## 10. Checkpoint A6-fix2 (executor) - 2026-11-22

Codex round 2 left two partial items; one commit each, each with a test that failed before the fix:
- **M5b** `cfaed86f`: in `lane_producer.classify_children` the per-slot receipt guard now precedes both terminal-failure
  branches (a "shots" entry with a failed status, and "failed_shots"). Without a `<slot_id>_receipt.json` -> AMBIGUOUS
  `RECEIPT_MISSING`; with one -> `FAILED_TERMINAL` as before. Lane and intake now agree.
- **H1 TOCTOU (a)** `07d213d9`: `lane_intake._commit` re-runs the design check (same shared `design_check` function, via the
  child process) under `film_lock` + film-ledger lock, right before `register_take`. Changed / removed ->
  `SLOT_INELIGIBLE_DESIGN_CHANGED` / `SLOT_INELIGIBLE_SHOT_REMOVED`; unreadable -> `DESIGN_UNREADABLE`; nothing registered
  or settled. Test: a checker that moves the design on its 2nd call (redesign / remove / unreadable).
- **H1 (b) BACKLOGGED, not done** (invasive). The Muse design writers: `screenplay_compiler` (plain `write_text` of
  `shots_manifest.json`), `PromptRepairAgent` rewrites in `parallel_pool_engine` (2 sites) and `autoprod_orchestrator`, and
  the keyframe composer. They serialise on `.autoprod.lock` in the Muse project dir, not `.film_ledger.lock`, and
  `muse_studio` does not import `film_pipeline` (the lock primitive lives there). More than one writer plus a lock-order
  question -> residual window written into contract s10 #6.

**Backlog:** make every design writer take the film-ledger lock innermost (move or duplicate the lock primitive into
`muse_studio`, fix the order `.autoprod.lock` -> film lock -> ledger lock, test with a writer racing intake).

**Tests (offline, targeted):** 14-file set + `test_design_check.py` = 514 passed, 2 skipped, 0 failed (9m14s).

**B14 rerun: no.** Only lane-only code changed (`lane_intake`, `lane_producer.classify_children`); no non-lane path
(`_render_fingerprint`, compile, pool engine) was touched in A6-fix2.
