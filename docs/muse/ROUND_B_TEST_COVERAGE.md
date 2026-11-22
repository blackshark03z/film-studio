# Round B test coverage map (B6)

Spec: `AFP_MUSE_LANE_CONTRACT.md` (v8) lines 898-935, "Round B tests" (P1 single-mode scope freeze). One row per bullet.
Status: COVERED (existing test), ADDED (B6 test in this change), NOT_IMPLEMENTED (no code behind the bullet; evidence
given), OUT_OF_SCOPE (v7-only, dropped by v8). No bullet violates v8, so there is no xfail.

Ids: `A:` = `tests/`, `M:` = `src/muse_studio/tests/`. New files: `A:test_round_b_contract.py` (`A:rbc`),
`M:test_round_b_contract_muse.py` (`M:rbcm`). `A:blc` = `test_broker_lane_contract.py`, `A:rbh` = `test_round_b_halt.py`,
`M:rbhm` = `test_round_b_halt_muse.py`, `M:lbg` = `test_lane_broker_gate.py`, `M:bb` = `test_broker_bridge.py`,
`M:alloc` = `test_round_b_alloc.py`, `M:b5` = `test_b5_allocator.py`, `A:b7a` = `test_b7a_halt_resume_supervisor.py`,
`M:b7a` = `test_b7a_halt_resume_muse.py`.

## v8 bullets

| v8 bullet | Status | Test ids | Note |
|---|---|---|---|
| Settlement race: settlement commits first -> lane check refused (fenced), nothing sent | COVERED + ADDED | `A:blc::test_settle_not_sent_and_the_check_race_in_both_orders[settle]`; `A:rbc::test_a_settlement_that_commits_first_refuses_the_whole_batch_check_and_nothing_enters`; `M:lbg::test_real_check_not_sent_proven_means_no_enter_and_a_fence` | |
| Settlement race: check commits first -> settlement refused, child stays AMBIGUOUS | COVERED + ADDED | `A:blc::test_settle_not_sent_and_the_check_race_in_both_orders[check]`; `A:rbc::test_a_batch_check_that_commits_first_refuses_every_settlement_and_the_children_stay_unresolved` | AMBIGUOUS = SUBMITTING, final 0 |
| Batch check: `NOT_SENT_PROVEN` before Enter -> NOT_SENT | COVERED | `A:blc::test_the_batch_check_moves_every_child_or_none`; `M:lbg::test_real_check_not_sent_proven_means_no_enter_and_a_fence` | |
| Batch check: re-check of the same children refused (fenced) | ADDED | `A:rbc::test_batch_not_sent_proven_then_a_recheck_of_the_same_children_is_fenced` | single-child form: `A:blc::test_enter_not_issued_from_the_live_holder_closes_and_fences_the_child` |
| Batch check: lost reply / timeout / `ALREADY_SUBMITTING` / unreachable broker -> no Enter AND AMBIGUOUS | COVERED + ADDED | lost reply: `A:blc::test_a_repeated_pre_enter_check_is_already_submitting_never_not_sent`, `A:rbc::test_a_lost_batch_check_reply_is_possibly_sent_and_every_child_stays_unresolved`; timeout/unreachable: `M:bb::test_timeout_kills_the_whole_tree_and_is_uncertain`, `test_oserror_on_spawn_is_uncertain`, `test_anything_odd_is_uncertain_never_not_sent`; gate: `M:lbg::test_gate_no_enter_unless_check_ok[ALREADY_SUBMITTING]`, `test_real_check_uncertain_means_no_enter_and_ambiguous`, `test_real_check_refused_means_no_enter_and_children_held` | |
| Batch check is all-or-nothing | COVERED + ADDED | `A:blc::test_the_batch_check_moves_every_child_or_none`; `A:rbc::test_a_settlement_that_commits_first_refuses_the_whole_batch_check_and_nothing_enters` | |
| Incarnation: original, `enter_issued == False` -> `mark(NOT_SENT, ENTER_NOT_ISSUED)` accepted | COVERED + ADDED | `A:blc::test_enter_not_issued_from_the_live_holder_closes_and_fences_the_child`; `M:lbg::test_real_enter_not_issued_after_a_passed_check`; `A:rbc::test_the_original_lane_with_the_matching_incarnation_still_claims_enter_not_issued` | |
| Incarnation: original, `enter_issued == True` cannot claim it | COVERED | `M:lbg::test_real_a_failure_after_the_enter_holds_the_children`, `test_gate_hold_after_send_marks_every_child_ambiguous` | lane side (`parallel_pool_engine.gate_failure`); the broker cannot see `enter_issued` |
| Incarnation: replacement lane's mark refused; children stay AMBIGUOUS | ADDED | `A:rbc::test_a_replacement_lane_cannot_claim_enter_not_issued_and_the_children_stay_unresolved`; related `A:blc::test_enter_not_issued_is_refused_unless_everything_matches[incarnation]` | |
| Incarnation: acquire replay returns no token | COVERED | `A:blc::test_an_acquire_replay_never_returns_the_token_again` | |
| Halt: Muse halt between the lane's gate and the broker commit -> committed before publication or refused | COVERED | `A:rbh::test_halt_between_gate_and_commit`; `A:blc::test_a_muse_halt_published_during_the_check_waits_for_its_commit`, `test_a_muse_halt_published_first_holds_the_check_until_it_is_written` | |
| Halt: both write orders (Muse first / AFP first) | COVERED | `A:rbh::test_halt_order_muse_first`, `test_halt_order_afp_first`; `M:rbhm::test_halt_order_muse_first` | |
| Halt: broker unreachable -> Muse file under the lock, exit 4, intake sets the AFP halt | COVERED | `A:rbh::test_halt_broker_unreachable`; `M:rbhm::test_halt_broker_unreachable`, `test_halt_broker_timeout_is_uncertain_and_never_raises` | |
| Halt: lock held past timeout -> no halt file, `HALT_PUBLICATION_PENDING`, `halt_pending/` marker before the first retry, lane sends nothing more, exit 4 | COVERED + ADDED | `A:rbh::test_halt_lock_timeout_marker`; `M:rbhm::test_halt_lock_timeout_marker`; `M:rbcm::test_halt_lock_timeout_lane_exits_4_with_a_pending_marker_and_sends_nothing_more` | exit 4 for PENDING was only proven for UNWRITTEN / ALREADY_HALTED before |
| Halt: intake resumes the locked publication | COVERED | `A:b7a::test_intake_resumes_the_pending_publication_once`, `test_a_later_intake_that_finds_the_muse_halt_does_nothing`, `test_a_failed_resume_is_an_alarm_not_a_crash_and_the_next_intake_retries`, `test_a_runner_exception_is_a_failed_resume_never_a_crashed_intake`; Muse child: `M:b7a::test_halt_resume_publishes_the_lane_halt_info`, `test_halt_resume_with_a_halt_already_there_changes_nothing`, `test_halt_resume_lock_held_past_the_timeout_exits_4_and_writes_no_halt_file`; end to end: `M:rbcm::test_a_pending_publication_is_resumed_then_cleared_with_the_afp_halt` | B7a: intake runs one Muse child `halt-resume` (single bounded attempt, not the 15-minute `finish_publication` loop); a failure is an ALARM `HALT_RESUME_FAILED` and the next intake retries |
| Halt: two lanes, A latches marker, B takes the lock between A's retries -> B's check refused, zero sends | ADDED | `A:rbc::test_a_lane_that_latched_a_marker_and_another_taking_the_lock_between_retries_still_refuse_every_check`; related `A:rbh::test_halt_two_lanes`, `M:rbhm::test_halt_two_lanes_contended_lock_two_markers` | |
| Halt: unreadable `halt_pending/` dir -> check and lane gate refuse | COVERED | `A:rbh::test_halt_pending_unreadable`; `M:rbhm::test_halt_pending_unreadable`; `A:blc::test_an_unreadable_pending_dir_refuses` | |
| Halt: clear without `--include-pending` refuses; with it each marker published into history first, only those ids removed | COVERED | `A:rbh::test_halt_clear_pending`; `A:blc::test_halt_clear_publishes_pending_markers_first_and_removes_only_those`, `test_halt_clear_keeps_the_first_halt_and_refuses_an_unreadable_pending_dir` | |
| Residual (lane side): lock held AND marker dir unwritable -> lane sends nothing more, exit 4 `HALT_PENDING_UNWRITTEN` | COVERED | `A:rbh::test_halt_pending_unwritten`; `M:rbhm::test_halt_pending_unwritten` | |
| Residual (supervisor side): supervisor terminates every Muse lane and refuses new starts | COVERED | stop-all: `A:b7a::test_unwritten_stops_the_lanes_once_before_the_resume`, `test_a_failed_stop_is_an_alarm_and_the_next_intake_tries_again`, `test_stop_all_matches_only_lane_command_lines_and_excludes_self_and_parent`, `test_the_default_lister_and_killer_refuse_under_pytest_and_touch_nothing`; refuses new starts: `A:rbc::test_with_the_afp_halt_set_a_new_lane_is_refused_at_admission_and_at_the_check` | B7a: `lane_supervisor.stop_all_muse_lanes` runs from intake on `HALT_PENDING_UNWRITTEN`, after the AFP halt is set; see "Residual window" below |
| Clearing: AFP `halt clear` also clears the Muse halt | ADDED | `A:b7a::test_halt_clear_clears_the_muse_halt_after_the_afp_clear`, `test_halt_clear_refused_by_afp_never_attempts_the_muse_clear`, `test_a_failed_muse_clear_exits_non_zero_and_says_the_muse_halt_is_still_set`; `M:b7a::test_clear_halt_removes_the_halt_file_and_keeps_the_markers` | contract s11 "Clearing" |
| Allocator: claim `afp-broker` -> `lane open` and standalone real-send pool_runner refuse (`ALLOCATOR_IS_BROKER`), write nothing; `--simulate` runs | COVERED | `M:alloc::test_alloc_is_broker`, `test_alloc_never_written` | |
| Allocator: claim unreadable/invalid -> standalone refuses (`ALLOCATOR_UNKNOWN`); lane mode refuses | COVERED | `M:alloc::test_alloc_unknown[...]`, `test_alloc_unknown_when_claim_is_a_directory`; broker: `A:blc::test_an_unreadable_claim_refuses_and_is_never_overwritten` | `muse-standalone` as owner is invalid too |
| Allocator: no claim file -> lane mode refuses; standalone runs as today | COVERED + ADDED | `M:alloc::test_alloc_absent`; `M:rbcm::test_an_absent_claim_refuses_lane_mode_while_standalone_is_not_refused` (seam `allocator_refusal` / `require_broker_owner` plus both entry points); broker side: `A:blc::test_the_check_refuses_without_the_claim` | |
| Allocator: `allocator-release` refused while any broker lease or unresolved child exists; on success the claim is removed | COVERED | `A:blc::test_allocator_claim_and_release_round_trip`, `test_only_the_claiming_database_may_release_the_machine_claim`; `A:rbc::test_a_lost_batch_check_reply_is_possibly_sent_and_every_child_stays_unresolved` (unresolved child -> `OWNER_BUSY`) | |
| Allocator: Muse never writes `allocator_owner.json` | COVERED | `M:alloc::test_allocator_claim_module_only_reads`, `test_alloc_never_written` | |
| Other: probe JSON has no secret field | COVERED | `M:b5::test_probe_whitelist_and_shape` | |
| Other: a Muse block sets both halts | COVERED | `A:rbh::test_block_sets_both_halts`; `M:rbhm::test_block_sets_both_halts` | |
| Recovery drills (s14): (1) kill the lane after Enter -> no resend, child AMBIGUOUS then reconciled; (2) kill the brain mid-film -> a fresh session resumes from the journal, zero resends | COVERED | (1) `M:test_round_a_lane_muse.py::test_a_ledger_blocks_after_kill`, `test_a_token_never_stored_after_kill`, `test_a_design_change_outstanding` (real process kill after `.sending`); real pilot `5b7651c5547e` AMBIGUOUS -> reconciled -> REGISTERED, zero resends. (2) `A:test_sequence_orchestrator.py::test_crash_mid_scene1_reenters_once`, `A:test_v2_010e_journal_001.py` (01-06) | B7 2026-11-23: each drill set run 3x, 3/3 + 15/15 passed every run, no flake |

## Residual window (accepted, contract s11)

Between the lane's exit 4 (`HALT_PENDING_UNWRITTEN`) and intake's stop-all, another lane may still pass its pre-Enter check:
the AFP halt is only set when intake runs, and the stop-all only follows it. Intake sets the AFP halt first, then stops the
lanes, so every check and admission after that point is refused; a send that passed before it is not recalled.

## v7-only items (superseded / Appendix M, out of P1 scope)

Dropped by v8 (P1 single-mode freeze, see the `tests/test_broker_lane_contract.py` docstring). No code exists for them
and no test is expected; status OUT_OF_SCOPE.

| v7 item | Status | Note |
|---|---|---|
| Send-stop event across two processes (A sets event, B check / standalone gate / new project process refused `SEND_STOP`) | OUT_OF_SCOPE | no OS event or `SEND_STOP` in `send_halt.py`; `A:blc::test_status_is_read_only_and_names_no_secret` asserts no `send_stop` key |
| Event set before any disk write | OUT_OF_SCOPE | only the in-memory stop precedes the writes (own process) |
| A exits only after a durable signal; event query error refuses; session 0 sender refused | OUT_OF_SCOPE | no event handle, no session check |
| Per-incident flags (`halt_pending_unwritten/`) | OUT_OF_SCOPE | no flag dir in code |
| Abandonment (standalone submission continuation, `ABANDONED`, join timeout) | OUT_OF_SCOPE | no such verb or state |
| Windows fencing (AccessDenied -> UNKNOWN, termination unconfirmed, Chromium child alive, pid reuse) | OUT_OF_SCOPE | no pid / creation-time fencing |
| `allocator-transfer` refused while a lease or unresolved child exists (broker or `lane_leases.json`) | OUT_OF_SCOPE | only claim / release exist (`broker.py:1363,1388`) |
| Standalone crash after Enter -> lease expiry + GC -> transfer still refused; obligations survive `lane close`; unwritable registry refuses send | OUT_OF_SCOPE | no `muse_obligations.json` |
| Obligation bootstrap (`muse_obligations_required`, empty / invalid / deleted registry) | OUT_OF_SCOPE | |
| Per-child obligation removal (6-child batch, chunk-wide RESULT_RECEIVED removes nothing) | OUT_OF_SCOPE | per-slot lane receipts are tested separately (`test_round_a_lane_muse.py`) |
| Obligation fencing (paused standalone process, new incarnation cannot remove earlier obligations) | OUT_OF_SCOPE | |
| Stale `--expect-epoch` refused | OUT_OF_SCOPE | no `claim_epoch` in the claim file (`A:blc::test_allocator_claim_and_release_round_trip` asserts none) |
| Admission racing a transfer | OUT_OF_SCOPE | no transfer |
