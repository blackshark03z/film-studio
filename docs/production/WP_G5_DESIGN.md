# WP G5 "lane" — design

Scope: `src/film_pipeline/agentic/lane_runner.py` (behind `world_rules.speed_t_v1`) and
`src/film_pipeline/agentic/lane_autopilot.py` (behind the new `world_rules.gap_g5_v1`, read from the Muse
`story_bible.json` like `take_chaining_v1`). Both flags OFF = byte-identical behaviour (every change sits behind
`if self.speed_t` / `self._g5_on()`).

Items:

| # | Item | Fix |
|---|------|-----|
| 1 | speed-t r2-H1: a held job that settles on the next start-up drops its facts; the old wave is resent | facts kept for the whole round + start-up reconcile row (R3, R5) |
| 2 | Codex High A: a recovery save writes fresh PENDING waves before prior terminal rows are restored | restore-first ordering (R1), save hold during restore (R2) |
| 3 | Codex High B: settled-only reconcile lists only the NOT_SENT sibling; a resumed DONE wave is demoted | never demote a resumed DONE wave without a held job; resumed DONE/FAILED evidence joins every custody row (R5, R6) |
| 4 | Autopilot replaced an approved still after video drift on a kf PASS alone (s3 S004) | `gap_g5_v1`: a redo of an approved still is FLAGGED for review; the approved still is put back (A1) |

## 1. Durable custody state (one round = one `logs_dir`)

Evidence that a shot was sent lives in exactly three places:

* **journal** `custody-<pid>.json`: one entry per leased job until an intake proves it settled.
* **runner_state.json** `waves`: DONE / QC_PENDING / FAILED(qc_unverified) rows the next start-up credits by
  fingerprint (`resume`).
* **runner_state.json** `custody_settled` (speed-t): settled jobs whose journal entry is gone.

Invariant **I1** (no evidence lost): at every instant, for every job that may have sent a shot, at least one of the
three holds it. Invariant **I2** (no resend): a start-up never makes a wave PENDING (runnable) while one of its ids is
covered by a held job, a settled fact, or a resumed DONE/FAILED/QC_PENDING row of this round. Invariant **I3**: a
resumed DONE wave is never demoted unless a *held* job covers it (then its own job becomes a settled fact).

## 2. Start-up state machine (`_resume`, speed-t)

```
R0 read prior runner_state (no write)
R1 restore: facts -> _custody_jobs (all, fail closed)                    [no save]
            resume: DONE / FAILED(qc_unverified) / QC_PENDING by fingerprint  [saves held, R2]
R3 journal: read files (unreadable -> stop, prior state untouched by any save)
            take-over write (one write), unlink old files                [save point J]
R4 per entry: live pid / unconfirmed tree / no jd -> HELD
              else intake (idempotent)                                   [save point Q: post.qc DEFERRED]
              settled -> fact appended, SAVE (publish: fact only, the wave is NOT credited yet)  [save point P]
                         save failed -> stop CUSTODY_STATE_UNWRITABLE, keep this + unvisited entries as HELD
R5 _resume_wave credits (journal order); _block_held_waves: resumed DONE covered by a held job -> fact;
   PENDING/NOT_RUN/SKIPPED get the held row, or (new) the reconcile row when settled evidence OF THAT WAVE (or of a
   wave the plan does not name) covers them; settle FAILED via _finish (saves held: no half-written rows)
   ONE SAVE: credits + held/reconcile rows                              [save point B]
   then journal drop of every published entry (B save failed -> stop, entries kept)  [save point D]
R6 run(): save                                                            [save point S]
```

Old order (HEAD / Codex): R3, R4 (saves at Q and, in Codex, P) ran **before** R1's fingerprint credit, so a save there
wrote today's fresh PENDING rows over yesterday's DONE (High A). New order: R1 first, so every later save already
carries the restored rows and facts.

R2: `_resume_qc_pending` may `_finish` (QC_UNVERIFIED), which saves. While R1 runs, `_save_state` is a no-op
(`_save_hold`), so no save is taken while some prior rows are restored and others are not.

## 3. Crash points

| Point | What is on disk after a crash there | Next start-up |
|-------|-------------------------------------|---------------|
| J take-over | entries in old and/or new journal file | both read; duplicate keys collapse in `_journal`; idempotent intake |
| Q qc-deferred save | prior rows already restored (R1) + facts | same as before the crash |
| P publish save | fact on disk, wave row not credited, journal entry still present | re-intake (idempotent), fact deduplicated |
| P save fails | journal untouched; run stops, nothing sent | re-intake |
| D journal drop | fact + credited / held rows on disk (B came first), entry gone | fact and rows restored in R1 |
| B held/reconcile save | rows + facts, journal entries still present | re-intake, recomputed identically |
| S run() save | rows + facts | same |

## 4. Facts retention (item 1)

`_settled_facts` saves every settled job of the run (no longer only while a held sibling exists), deduplicated by
(lease_key, job_dir); `_restore_settled_facts` restores every fact, including old `while`-scoped ones (fail closed:
a restored fact can only turn a resend into a reconcile row). A new round has a new `logs_dir`, so facts never cross
rounds. `_sweep` stays held-only: a wave the autopilot feeds later (its decision after reading the row) is not blocked.

## 5. Reconcile rows (items 1, 3)

`_held_row(w, reconcile=False)`:

* evidence = `_custody_jobs` + **resumed evidence**: each resumed DONE / FAILED / QC_PENDING row with a `job_dir`
  and no `custody_jobs` of its own, whose job is not already a custody job (ids = wave ids − spec_dropped −
  custody_unsent). Listed after the custody jobs.
* held mode (default; `_sweep`, resumed DONE waves): a row only when a held job covers an id (as before).
* reconcile mode (start-up only, PENDING / NOT_RUN / SKIPPED waves): a row also when only settled evidence covers an
  id; reason `CUSTODY_RECONCILE`, `custody_held` false, uncovered ids in `custody_unsent`.

High B: the resumed DONE wave keeps DONE (I3); the variant wave's row lists `job-bad` **and** `job-good`, so the
autopilot's last-cleared-job rule sees a REGISTERED child and flags instead of retrying.

## 6. Autopilot guard (item 4, `gap_g5_v1`)

A1: in `_promote`, when the still is a redo (`redo`) and an approved version existed (`promoted`, a moved-aside
design target, or an approvals.jsonl row for the id): do not promote. The approved still is moved back to its design
target when that is empty; the candidate take and its kf verdict are stored on the item; the still becomes FLAGGED
`RESTAGE_NEEDS_REVIEW:<take>` with an ATTENTION line. `approve S1=<take>` (the review verdict) then promotes it with
`--replace` and requeues the waiting shot (existing path).

## 7. Tests (`tests/test_wp_g5_lane.py`)

* r2-H1: Codex reproduction (stills + video, through the autopilot reader), and no-held-sibling variant.
* High A: w1=DONE, w2 interrupted; crash right after the first start-up save → w1 still DONE, not resent.
* High B: job-good REGISTERED (w1 DONE) + job-bad NOT_SENT variant → w1 DONE, variant row lists both; autopilot
  consumer flags, does not retry.
* Crash injection per save point: J, Q, P, D, B, S, plus P save failure.
* Flag OFF: same scenarios with `speed_t_v1` off produce the base summary (golden comparison against `git show
  5b1d71a4:` module loaded side by side, one account so the order is deterministic); autopilot test 6 unchanged with `gap_g5_v1` off.
* G5 ON: test 6 scenario → FLAGGED for review, approved still back in place, one promote; `approve` promotes with
  `--replace`.

## 8. Review r1 (Codex on 5f11b2c2)

* H1: a start-up credit reached disk (save P) before the held jobs were marked; a crash there left a bare DONE row the
  autopilot replays as PASS. Credits now wait until every entry is visited; credits and held rows share save B; the
  published entries are dropped only after B.
* M2: reconcile matched settled evidence by shot id alone, so a retry wave (new shot version) was reconciled from the
  old wave's job. A reconcile row now needs settled evidence sent for this wave (custody job `wave_id`), or for a wave
  today's plan does not name (fail closed); once opened, the row still lists every job of the shot (High B).
* M3: `run_plan` never reports OK (exit 0) when the run stopped with `CUSTODY_STATE_UNWRITABLE`.
