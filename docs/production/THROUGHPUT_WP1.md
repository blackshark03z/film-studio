# THROUGHPUT WP1 — fixes measured by two real farmer runs

Evidence: AP1 (`projects/farmer25_ap1/_review/AP1_REPORT.md`, `bench_stages_ap1.json`) and the 3-min run on the E:
worktree (`E2E_TIMINGS_REPORT.md`, `bench_stages_agy3m.json`). Owner target: 5-10 wall min per film minute.

| Item | What | Commit |
|---|---|---|
| 1 | Keyframe preflight: an on-identity small lead face (cos >= 0.55) waives the 12% SMALL_FACE floor | 52fbc791 |
| 2 | Intake QC off the account path (async qc-audit / UI projection) | dec0d1ab, 5ac1a51c |
| 5 | Scheduler: balanced packing over free accounts, pull follow-ups, spec prune, retry variants, per-character Phase A | fc200024, 4f198bc0, ff6bf35c |
| 3 | `lane-design promote --replace`, `--requeue` re-plans stale design stills, `max_rounds` per run | 06be6497 |
| 4 | Preprod warnings: wide + long dialogue, 16:9 cue on portrait anchors, shots-per-target-minute | 14cd2d24 |

## Item 1 — why the cos waiver, not `lead_face_required: false` on mediums

`lead_face_required: false` makes the take gate advisory for the whole shot: only a judgeable (>= 12 %) wrong face
would still reject, so identity checking of medium takes gets weaker. The waiver only touches the keyframe preflight
(`judge_keyframe_face`): the take gate params / GATE_VERSION (the QC cache key) are unchanged, OFF_IDENTITY
(cos < FACE_ID_MIN 0.45) is never waived, and the waiver needs cos >= 0.55 (same person ~0.70, different ~0.40), so a
small face passes only when it clearly is the anchored lead. It is text-independent, so two-shots whose framing text
does not say "Medium" are covered too (agy: 9 KFs at cos 0.51-0.76, face 6.6-11.6 %, +17 min).

## Item 2 — intake QC off the account path

### Measured cost

`lane_intake` is the step between the producer and the account's next wave. AP1: 91 intakes, 3731 s; inside it
`intake_qc` 2766 s (median 18 s, p90 83 s, max 219 s) and `intake_ui` 536 s (median 5 s). The custody parts
(`intake_stage` + `intake_commit` + `intake_design_check`) are 55 s in total; `intake_kf_check` 320 s (stills only,
median 6.6 s). agy run: `intake_qc` 1062 s. So ~90 % of the intake wall is qc-audit + UI projection, which settle
nothing and send nothing.

### Today (lane_runner `_attempt`)

producer → `lane intake --job jd --lane-exit-code rc [--qc-scope wave]` (one process: stage, commit, halt, quota park,
halt publication, broker settle, **qc-audit, UI projection**, kf_check) → `_settled_intake` (retry until the broker
rows are settled) → `_kf_gate` / `_outage_gate` (resend waves) → `_proven_settled` → journal drop → `_finish` (wave
state, feed due) → stop on halt / retire on unsettled, unproven or quota-out → the account takes its next wave.

The autopilot feed reads, per settled wave: stills → `takes/jobs/<jd>/kf_check.json` (written by kf_check, part of the
custody intake); video → `qc_audit_report.json` (`shot_verdict`; a shot missing from the report is `FAIL/MISSING`
→ retry = a new send). So a video wave must not be finished before its qc-audit ran; a stills wave does not need it.

### Design

1. **New intake flag** `lane intake --defer-muse-steps` (`intake_job(defer_muse_steps=True)`): everything runs as
   today (stage, commit, halt set, quota park, `HALT_PENDING_UNWRITTEN` stop-all, **halt publication resume**, broker
   settle, kf_check) except `_muse_steps` (qc-audit + UI projection). If the job still owes one of them (qc_state or
   ui_state in STEP_OPEN) the result carries `post.qc = "DEFERRED"`, `post.qc_deferred_by = "RUNNER_ASYNC"`. The job DB
   keeps qc/ui PENDING (the truth; any later intake runs them). `_result` already treats `post.qc == DEFERRED` as
   queued, not ATTENTION (T4 precedent). `--no-muse-steps` is unchanged (it also skips the halt publication resume, so
   it is not reused).
2. **Runner plan key** `qc_async` (bool, default false = today's argv and flow on every path). The autopilot sets it
   with `qc_scope: "wave"`.
3. **Account thread** (`_attempt`, `qc_async` on): the intake argv gets `--defer-muse-steps`. Everything after it is
   computed exactly as today from that (custody) intake: `_settled_intake`, `unsettled`, `_proven_settled`, journal
   drop, halt stop, retire reasons, quota-out, and the gates' inputs (`_outage_gate` reads only the intake's children,
   which the Muse steps never change; `_kf_gate` reads kf_check, which is in the custody intake). The custody intake is
   kept as written (`logs/<wave>.custody_intake.json`) so no later intake can erase its alarms (Codex pre-1 M3). Then:
   - **custody path not clean** (unsettled, not proven, halted, a STOP code, custody code not OK, the intake did not
     defer (`post.qc_deferred_by != RUNNER_ASYNC`), or the run is stopping): run the QC step inline (the same
     idempotent `lane intake --job jd` without the defer flag) when the custody intake deferred it and custody is proven,
     then finish as below; otherwise behave exactly as today. No async state for the hard cases.
   - **stills wave, clean**: finish now (below) with qc = the custody intake, and queue the job for **background QC**
     (no wave attached). The stills feed reads only kf_check.
   - **video wave, clean**: the wave goes to a new state **`QC_PENDING`** (detail: job_dir, jd_path, lease_key,
     producer_rc, children, intake_code, `qc_async: true`), saved to runner_state.json, and is queued for **wave QC**.
     The account returns `done` (or its retire reason) and takes its next wave. **Before that**, under `cond` and
     exactly once, the outage verdict of the custody intake (`_outage_gate(custody)`) is applied (`_apply_outage`,
     canary_inflight cleared when this wave was the canary), so a 502/503 wave puts the run into the outage / canary
     mode before any account takes another video wave (Codex pre-2 H). The outage resend wave it computed is kept in
     the detail and added only when the wave is finished OK-or-FAILED after QC (never on QC_UNVERIFIED); that finish
     passes no verdict, so the outage is never applied twice.

   **Finish rule** (inline, stills and the QC thread share it): `ok = rc_prod == 0 and not unsettled and
   custody.code == "OK" and qc.code == "OK"` (qc = the QC intake, or the custody intake when nothing was deferred).
   A custody ATTENTION (e.g. `UNKNOWN_EVIDENCE`) therefore stays FAILED whatever the QC intake says (M3). Gates use the
   custody intake: `_kf_gate(custody)`, `_outage_gate(custody)`, `_resend_block(rc_prod, custody)`. `_kf_attention_only`
   ignores open qc/ui only when `qc_async` is on and the custody intake says `qc_deferred_by == RUNNER_ASYNC` (those
   are exactly the deferred steps; every other check stays) (M2).
4. **One QC thread** (started in `run()` when `qc_async` is on **or** a QC_PENDING wave was restored (M4)): a FIFO with
   wave QC before background QC. Each item runs `lane intake --job jd [--qc-scope wave]` (idempotent; custody is
   already settled, so it only runs the Muse steps; sends nothing, settles nothing new), retried `qc_async_retries`
   times (default 2, `backoff_s` apart) while it is not `code == OK` with qc/ui closed. It updates the `_qc_deferred`
   bookkeeping exactly like `_drain_qc`. A wave item is then finished with the finish rule.
   **QC not proven** (retries used, an exception, an unparseable answer): the wave is finished `FAILED` with
   `reason = QC_UNVERIFIED`, `qc_unverified: true`, **no resend wave** (no `_kf_gate` / `_outage_gate` wave added), and
   the job stays in `qc_deferred` for the end drain. The autopilot treats a row with `qc_unverified` as FLAGGED
   `QC_UNVERIFIED` for every registered shot of the wave (a shot that was not sent / not registered keeps the usual
   unsent / NOT_REGISTERED path) — never `MISSING` → retry (feed, after_round and the R1 replay all go through
   `_proc_video`) (Codex pre-1 H1).
5. **Scheduling**: `QC_PENDING` counts as "work may still appear" in `_none_left` and in `_next`'s per-account check
   (its finish may add a resend wave or feed new waves), so no worker exits early. Its dependents wait (it is not
   DONE). `_sweep` never touches it. A stop does not drop it: the QC thread drains its queue (it sends nothing).
6. **Run end**: after the account threads join, the QC thread is told to finish and joined (it drains its queue); any
   wave still `QC_PENDING` after that (cannot happen without a bug) is finished `QC_UNVERIFIED` as in 4. Then
   `_drain_qc` and `_qc_full_audit` as today. `run()` never returns a QC_PENDING wave.
7. **Crash / resume**: the custody journal entry of a QC_PENDING wave was dropped only after the intake proved custody
   settled (as today). `qc_deferred` already carries the job (`_note_qc_deferred`). With `resume` in the plan, a prior
   wave in `QC_PENDING` with the same fingerprint, a job_dir and its saved custody intake is restored as `QC_PENDING`
   and re-queued (never re-sent), whatever `qc_async` says now (M4); without the saved custody intake it is finished
   `QC_UNVERIFIED`. No outage resend wave is derived on resume (the outage verdict was applied at custody time in the
   earlier run). Without `resume`, waves are not credited across runs (today's rule for DONE waves too).

### Invariant checklist (must hold after the change; each has a test)

- [x] I1 Lease settlement: the broker settle runs in the custody intake exactly as today (`--defer-muse-steps` skips
      only `_muse_steps`); `_settled_intake` retries and `unsettled` → retire are unchanged.
- [x] I2 Unconfirmed-submissions ledger / halt: halt set, halt publication resume (`HALT_NOT_PUBLISHED`), stop-all on
      `HALT_PENDING_UNWRITTEN`, quota-out park run in the custody intake; the account thread stops the run on
      `EXIT_HALTED` / STOP codes before taking another wave.
- [x] I3 Journal: an entry is dropped only when the custody intake is `_proven_settled` (same predicate, same intake as
      today); the QC thread never touches the journal, a lease, the broker or `_custody`.
- [x] I4 Resend decisions: the feed of a video wave sees the qc verdict (QC_PENDING until the QC intake ran); a QC that
      is not proven is FLAGGED `QC_UNVERIFIED`, never retried; gates read the custody intake (children / kf_check, the
      same values as today); stills resend uses kf_check as today; custody alarms are never cleared by the QC intake.
- [x] I5 No new sends: the QC step is `lane intake --job` (idempotent, no producer, no lease).
- [x] I6 No lost obligation: every deferred qc/ui is in `_qc_deferred` (persisted) until an intake proves it done; the
      end drain + `run_plan`'s QC_DEFERRED code are unchanged.
- [x] I7 No early exit / no orphan: workers wait while a wave is QC_PENDING; `run()` returns with none QC_PENDING; the
      autopilot never sees QC_PENDING in a final summary (its `_unsent` refund list does not include it).
- [x] I8 Resume: a QC_PENDING wave is re-queued for QC, never re-sent (with `resume`), also when `qc_async` is off now.
- [x] I9 Default off: without `qc_async` the argv and the flow are byte-identical to today (existing tests unchanged).
- [x] I11 Outage timing: a QC_PENDING video wave's outage verdict (custody children) is applied before its account
      takes another wave, exactly once (Codex pre-2 H).
- [x] I10 `pre_submit_gate`, `CHALLENGE_PROBE_JS`, halt files, leases, the broker check: not touched.

### Expected gain

The account's post-producer path drops from `lane_intake` median 28 s / p90 88 s to the custody part (~1-8 s; kf_check
6.6 s on stills). AP1: ~2766 + 536 s of qc/UI wall leave the account path (≈ 55 min of account time over 5 accounts,
~11 min wall); the QC thread runs them in parallel with the next producers. Video waves' dependents still wait for QC.

## Item 5 — scheduler (packing, pull follow-ups, retry latency, per-character Phase A)

### Evidence

- agy `round_0`: 30 waves, many 0-child; 6 of the 7 FAILED waves had 0 children, all `SPEC_FAILED KF_LEAD_FACE_WEAK:
  S4xx` (one shot's face gate fails the whole wave spec, ~5-7 s, no lease). `round_1`: 11 small waves. AP1
  `ap1_r2/round_1`: 34 waves, mostly 1 child. A video wave costs ~127 s whatever its size (1..6).
- Cause 1 (`build`): chunks of `min(wave_size, SLOTS_MAX)` (stills 4, video 6) whatever the number of free accounts
  (9 shots on 5 accounts = 6 + 3: two accounts busy, three idle).
- Cause 2 (streaming push): every settled wave's feed (`process_wave` → `_followups`) builds waves from whatever is
  ready at that instant, so each settle emits a 1-shot wave.
- Retry latency: a retry goes as one more serial take; a defect that recurs (agy S407 hard cut on a wide + long line)
  was re-keyed by hand after the 3rd fail. Phase A (anchors → views) ran as 6 manual waves.

### Design

**5a Balanced packing.** Pure `pack_sizes(n, free, cap)`: `k = max(min(max(free, 1), n), ceil(n / cap))`, sizes
`n // k` (+1 for the first `n % k`); never a 0 size (9, 5, 6 → 2/2/2/2/1; 9, 1, 6 → 5/4; 3, 5, 6 → 1/1/1).
`build(stills, videos, trim, free=None)`: `free=None` keeps today's chunking byte for byte (other callers, tests).
With `free` given, the accounts are shared out: each group gets its minimum `ceil(n / cap)` waves (stills cap
`min(wave_size, 4)`, plain video `min(wave_size, 6)`, variant chunks by cap as today, 2 waves each), the spare
accounts go to plain video first (the 127 s waves), then stills; each group is then packed with `pack_sizes`.
**Free accounts** = the accounts that can take a wave now: in pull mode the runner's idle accounts (not retired, no
wave RUNNING / SUBMITTED on them, minus one per PENDING wave already queued; a QC_PENDING wave no longer holds its
account), at round start the plan accounts; both filtered by a read-only `free_check(accts)` (default:
`Broker.availability(account_id, provider="muse", unit="muse_requests", cost_credits=1, now=now+cooldown+1)`, no
lease, writes nothing; an exception or `AFP_AUTOPILOT_NO_PROBE_CHECK` = counted free). At least 1. Caps unchanged:
`SLOTS_MAX` per wave, `max_sends`, `variant_daily_cap`, the broker lease per attempt.

**5b Pull, not push.** New autopilot cfg `pull` (bool, default true; only with `streaming`). Runner: optional
`pull(idle_accounts) -> (waves, stop)` callback (only with a feed; `None` = today on every path).
- `_next(acct)`: FEED first (as today); then a ready wave; else, when `pull` is set, no pull is running, no feed is due
  or running, and `_pull_gen != _pulled_gen`, it returns `("PULL", idle)` to this one worker (`_pulling = True`,
  `_pulled_gen = _pull_gen`). `_pull_gen` starts at 1 and is bumped at the end of every `_run_feed` (state changed):
  a pull that found nothing is not repeated until another wave settles (no busy loop).
- `_run_pull`: calls `pull` outside the lock, validates exactly like `_run_feed` (shared helper: unique, new ids,
  known `after`), appends the waves to `order`, applies a stop under `cond`, `_pulling = False`, `notify_all`,
  `_save_state`. An exception = `PULL_ERROR` stop (as FEED_ERROR).
- `_none_left` (feed on) also waits while a pull runs or is owed (`_pulling or _pull_gen != _pulled_gen`).
- Autopilot: in pull mode `on_row` (feed) only processes the row (verdicts, `_reeval_restage`, stop text) and
  builds nothing. `on_pull(idle)` runs `_followups(free=n)` (pick both + build with packing), validates with
  `LR.load_plan`, appends to `fed_waves`, **saves (F1: one commit) before returning**, then `_write_plan`. Replay is
  unchanged: `run_current` rewrites the plan from `initial + fed_waves`; the R1 replay of unprocessed DONE/FAILED rows
  only processes them, and the runner's first pull (gen 1 ≠ 0) builds their follow-ups.
- **Spec prune (no 0-child wave).** Runner plan key `spec_prune` (bool, default false; the autopilot sets it). When
  the spec refuses and its reason names (`<id>:`, word-bounded, the autopilot's `_named_ids` moved to the runner)
  a strict non-empty subset of `w.ids`, the spec is re-run once in the same attempt (still before any journal entry
  or lease) without them. `w.ids` and the wave fingerprint are not changed (resume identity); the dropped ids go to
  `w.detail["spec_dropped"]` + `spec_dropped_reason` (reset at each attempt) **and into the custody journal entry
  written before the acquire** (Codex pre-review H1: a crash after the lease must not lose which ids were dropped).
  The resume check that compares the job's children with the wave's ids uses `ids - spec_dropped` of the journal
  entry (the previous run's row as fallback) and restores the detail. If every id is named, or the
  second spec fails, the wave is FAILED before any lease, as today. Autopilot `_proc_stills` / `_proc_video` settle the
  `spec_dropped` ids first through the existing `_unsent(SPEC_FAILED)` path (named → refund + FLAGGED; never
  `sent_any`), and process the rest as today.

**5c Retry latency.**
- *Retry variants*: cfg `retry_variants` (bool, default true; only when `free` is known and `variants` is off — with
  `variants` on, `_variant_ok` already sends a rejected shot as a variant). Rejected shots (`rejected`) in the pick
  become a variant group (take 1 + `--parallel-take` take 2) only while the packed plan still fits in the free
  accounts; bounded by `variant_daily_cap` room and `max_sends` exactly like today's variants (a variant is the first
  thing given up).
- *Early re-key*: `_route` counts each raw `DEFECT_<X>` token per shot (`defects_seen`). When the route is a plain
  resend (`retry_transient_once`, e.g. `HARD_CUT` / `INTERNAL_SCENE_CUT` → PROVIDER_ARTEFACT) and one of the take's
  tokens is seen for the 2nd time on this shot, the shot takes `restage_start_still` (`_restage`: sharers / RESTAGE_WAIT
  rules unchanged) instead of a 3rd identical send. The IDENTITY_DRIFT rule (1st in-take drift = resend, 2nd = router
  restage) is unchanged.

**5d Phase A per character.** Still → still dependencies derived from `design_stills.json`: a `turnaround` id
`<ANCHOR>__<view>` needs `<ANCHOR>` when that id is an `anchor` still of this run; any still whose `extra_refs` name
the `design_target` of another still of this run needs that still. `pick()` holds a still until its dependencies are
PASS; a FLAGGED / CAPPED dependency flags it `STILL_DEP_<status>:<id>` (as video `needs`). A dependency not in this
run is ignored. With pull, the views of character X go in the first pull after X's anchor passes; plates go at once.

**5e** = item 2 (not duplicated).

### Invariant checklist

- [x] S1 Caps: `SLOTS_MAX` per wave, `max_sends`, `variant_daily_cap`, broker lease/admission per attempt unchanged;
      `free_check` is read-only (no lease, no write).
- [x] S2 Ledger / refund / held: `_unsent`, `_refund`, `_detect_held`, `STOP_HELD`, BLOCKING_STATUSES unchanged; a
      spec-dropped id is refunded exactly as a SPEC_FAILED mate / named id is today.
- [x] S3 Crash replay (R1/F1): pulled waves are in `fed_waves` and saved before `on_pull` returns; a crash before the
      save sends nothing (nothing was committed); after it the plan holds them. Replayed rows build no follow-up in pull
      mode; the first pull does. Test: pull-mode replay.
- [x] S4 No 0-child wave: `pack_sizes` never yields 0; a spec naming a strict subset is pruned before the lease.
- [x] S5 No busy loop / no early exit: a pull runs only after a state change; workers stay while a pull is owed.
- [x] S6 Defaults: `pull=None` / `spec_prune` false / `free=None` = today's runner and build on every path.
- [x] S7 `pre_submit_gate`, `CHALLENGE_PROBE_JS`, halt files, leases, the broker check: not touched.

### Tests (`tests/test_wp1_scheduler.py`)

`pack_sizes` (9/5/6 → 2,2,2,2,1; 9/1/6; 3/5/6; cap bound; never 0); build with `free` (9 videos, 5 free → 5 waves
2/2/2/2/1; stills + video share-out; `free=None` unchanged); runner pull (one pull per state change, waves appended,
stop, PULL_ERROR, `_none_left` waits); autopilot pull run end-to-end on the World fake (no 0-child wave, follow-ups
packed); pull-mode replay (crash after `on_pull` save → plan holds the waves, no rebuild / double send); spec prune
(runner re-runs spec without the named id, `spec_dropped` row, autopilot flags only that id and refunds nothing else;
all named → FAILED as today); retry variants (spare accounts → take 1 + take 2; no spare → plain); early re-key (2nd
HARD_CUT → restage_start_still); Phase A (view held until its anchor PASS; anchor FLAGGED → view flagged).

## Codex verdicts

- **Final review round 1** (fc0c8dfc..fc200024, `D:/film-work/_codex/wp1_final_out.md`): 1 High, no Medium. H a
  variant take's `qc_unverified` (take 1 REGISTERED, QC never proven) was skipped while take 2 was pending and not kept
  on the shot; take 2's row (prepare failed, no job dir) read an empty report → MISSING → retry sent a new shot
  version. Fixed in 4f198bc0: `qc_unv_any` per shot (reset when queued); only a proven PASS from a QC-verified row
  settles the shot, otherwise FLAGGED `QC_UNVERIFIED`. Test:
  `test_a_qc_unverified_variant_take_is_not_lost_when_the_sibling_take_settles_last` (sends a 3rd wave on fc200024,
  none after the fix).

- **Final review round 3** (fc0c8dfc..ff6bf35c, `D:/film-work/_codex/wp1_final3_out.md`): round-1 and round-2
  fixes confirmed; 1 High, no Medium/Low. H crash replay: a wave saved FAILED/qc_unverified was re-attempted on resume
  (only DONE / QC_PENDING were restored); the broker refused the reused take, the new row lost job_dir, children and
  qc_unverified, and a non-streaming autopilot (no R1 replay) refunded the send and built a new shot version. Fixed in
  5ac1a51c: resume keeps a matching-fingerprint FAILED wave with `qc_unverified` finished, with its previous evidence;
  other FAILED waves are retried as before. Test:
  `test_resume_keeps_a_qc_unverified_wave_finished_and_never_re_attempts_it` (fails on ff6bf35c). This was the last
  review round allowed (max 3), so the 5ac1a51c fix is test-verified but not re-reviewed by Codex.

- **Final review round 2** (fc0c8dfc..4f198bc0, `D:/film-work/_codex/wp1_final2_out.md`): round-1 fix confirmed; 1
  High, no Medium/Low. H the held-sibling path: take 2 held (custody ambiguous) and reconciled later went through
  `_consume_reconciled`, which ignored `qc_unv_any` and routed the stale report's reject (or MISSING) into a retry → a
  new shot version. Fixed in ff6bf35c: `_consume_reconciled` flags `QC_UNVERIFIED` when `qc_unv_any` is set and the
  report proves no PASS. Test: `test_a_qc_unverified_variant_take_is_not_lost_when_the_held_sibling_is_reconciled`
  (4f198bc0 sends version 3; after the fix 3 sends, FLAGGED `QC_UNVERIFIED`).

- **Item 5 pre-review** (`D:/film-work/_codex/wp1_item5_pre_out.md`): 1 High, no Medium. H1 `spec_dropped` lived only
  in the wave detail, not in the custody journal written before the acquire: after a crash between lease and
  settle, resume compared the job's children (kept ids) with all wave ids, did not credit the wave and resent the
  REGISTERED shots as a new version. Fixed: the journal entry carries `spec_dropped` + reason; `_resume_wave` reads it
  first. Test: `test_spec_prune_drops_only_the_named_shot_before_any_lease` (journal at acquire) +
  `test_a_pruned_wave_is_credited_on_resume_with_the_kept_children_only`.

- **Pre-review 1** (`D:/film-work/_codex/wp1_item2_pre_out.md`): 1 High, 3 Medium, all accepted and folded into the
  design above. H1 a QC fallback finished the wave so the feed saw `MISSING` and retried a REGISTERED shot → QC not
  proven = FLAGGED `QC_UNVERIFIED`, no resend. M2 `_kf_attention_only` refused stills with deferred qc/ui → ignore
  exactly the RUNNER_ASYNC-deferred steps. M3 a QC re-intake (alarms `[]`) could turn a custody ATTENTION into OK → ok
  needs both intakes OK, gates read the saved custody intake. M4 QC_PENDING restored with `qc_async` off had no
  consumer → the QC thread starts whenever one is restored.
- **Pre-review 2** (`D:/film-work/_codex/wp1_item2_pre2_out.md`): the 4 fixes above confirmed; 1 High, no Medium.
  H the outage verdict was applied only at `_finish`, after QC: a 502/503-only wave could be custody OK → QC_PENDING
  and the next full video batch went out without a canary → the custody outage verdict is applied under `cond`, once,
  before the account takes its next wave (design 3, I11). Accepted and fixed.
