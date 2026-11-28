# WAVE_SCHEDULER_V1 — fill the 30 slots (SHIP_STOP_LINE item B)

Flag: `world_rules.wave_scheduler_v1: true` in the film's `muse/story_bible.json` (the same place as
`gap_g5_v1`, `take_chaining_v1`; one flag for the autopilot and the assemble). Missing / not `true` = OFF:
every code path below is skipped and the run is byte-identical to today.

## Measured problem (ap1 / s2, docs/production/WALL_TIME_BREAKDOWN_20261127.md)
- Mean slots per video batch 2.6 / 3.7; single-shot batches 26/46 and 18/48; 1.7-2.3 accounts busy; slot use 15-28 %.
- Cause: `pack_sizes(n, free, cap)` spreads the ready ids over every free account (9 ready, 5 free ->
  [2,2,2,2,1]) and every idle account pulls on every state change, so each finished wave sends 1-2 shots.
  A 6-shot batch costs ~1.6x a 1-shot batch in render wait (medians n1 248 s, n6 406 s), not 6x.
- 21/48 batches failed and still paid the full wait (no producer timeout in those runs).
- Between rounds 40-81 wall min / film min: STOP_HELD (whole run stopped while ONE job stayed unclear, s2_b1a
  stopped after 9548 s on one job of 6 shots), breaker probe singles, and the operator restart gap.
- Duplicate full QC: every round runs `lane_qc_full`, then the autopilot runs `final_audit` again.

## Invariants (checked by tests; any change that breaks one is a bug)
1. Flag OFF: plan files, wave ids, wave sizes, state keys and stop codes are byte-identical to today
   (test: the same fixture run with and without the module produces the same plan.json bytes / waves).
2. Custody: a held / custody-unknown / ledger-blocked shot is never picked or resent. A producer timeout goes
   through the existing failed-command intake (`--lane-exit-code 124`); an unconfirmed kill stays held
   (`broker_hold`). The scheduler never resends uncertain provider work.
3. Attempt caps (`max_attempts_per_shot`), `max_sends`, the breaker, quota, disk floor and every gate
   (rating, review, chain, G5 restage review, first-frame bind) are unchanged. Nothing is auto-approved.
4. Two takes of one shot never share a batch. Under the flag a redo is one take (retry variants off), so
   each shot appears at most once per wave set.
5. Batch caps: video <= 6 (`MAX_SLOTS["video"]`), stills <= 4; `wave_size` still caps both.
6. Liveness: an id is only held back while some wave of this run is in flight; when nothing is in flight
   every ready id is sent (no deadlock, no starvation past one in-flight completion).
7. No per-round full QC. At least one project-wide full QC per run (`final_audit`), also when the run stops
   (Codex r1 H2), also when no video is PASS yet but something was sent this run (Codex r2 High: the audit then
   reports the held / failed shots instead of being skipped). Not run on STOP_RUNTIME_MISMATCH /
   STATE_PREDATES_F2 / STOP_DISK (Codex r2 Medium: qc-audit copies winners into canonical with no disk check).
   At most 1 + `final_loops` (<= 2): a regression found by the first audit is redone and the redo is audited once
   more. Per-wave QC (intake + async) unchanged. The two r2 fixes are tested but NOT Codex-verified (round cap) ->
   OPEN; the flag stays OFF until a reviewer closes them.
8. Tests never send to Muse and never write under `films/` (tmp dirs only).
9. Resume custody (Codex r1 H1): a dead runner's journal entry still holds its job while the producer pid is alive,
   the entry has `tree_unconfirmed`, or the runner's `tree_unconfirmed-*.flag` marker exists (the runner's own
   startup checks).

## Design
### 1. Full-film packing (autopilot `build`)
- Under the flag the autopilot always picks stills and video together (`both=True`) and runs streaming + pull
  (pull still needs a runner that accepts it).
- New `wave_scheduler.full_sizes(n, cap, last, min_fill)`:
  - `last` (nothing can join): send everything in `ceil(n/cap)` balanced batches (20 -> [5,5,5,5], 9 -> [5,4]).
  - not last: send `n // cap` full batches of `cap`; the remainder `r` is also sent when `r >= min_fill`
    (default `ceil(cap/2)`: 3 video, 2 stills; spec key `wave_min_fill` overrides it, `1` = never hold) as one
    batch; otherwise it is held back (left PENDING, not committed: no attempt, no pending, no send counted) for
    the next pull.
- `last` = no item of this run has a pending wave (stills or video in flight) AND the build sends no stills
  (a still in flight or in this build can unlock more video). Held custody ids do not count.
  Breaker / quota probing (`single=True`) sends its one id as today.
- The free-account count no longer shapes batch sizes under the flag; batches that outnumber idle accounts wait
  in the runner's shared queue (`_idle_accounts` already subtracts queued waves).
- Liveness: the runner pulls after every state change; the pull after the last in-flight wave finishes sees
  nothing in flight -> `last` -> the remainder goes. A round with nothing in flight at its start (`run()` loop)
  is always `last`.

### 2. Redos pooled
- `retry_variants` (two parallel takes for a rejected shot, item 5c) is off under the flag. A rejected / failed
  shot whose attempts are left goes back to PENDING (existing `_retry_or_cap`) and joins the next pick with
  every other ready id, packed by rule 1. No 1-slot batch unless `last` (or a breaker / quota probe).

### 3. No stop between rounds
- `held_max_wait_s` exceeded: today `STOP_HELD` stops the whole run. Under the flag the held ids stay held (never
  picked, invariant 2), one `HELD_LONG` attention line is written, and the run continues with every other id.
  `STOP_HELD` is raised only when nothing else can be picked and the held job is still past its limit.
- `max_rounds` default under the flag: 50 when the spec does not set it (rounds are streaming; attempt caps and
  `max_sends` stay the real limits). A spec value is honoured.
- FLAGGED / CAPPED items never block the rest (already true). G5 `RESTAGE_NEEDS_REVIEW` stays a hold.

### 4. Producer timeout on
- Under the flag `Ctx.base` (so both validation and every round plan) carries `world_rules.speed_t_v1: true`,
  `producer_timeout_s` (spec value, else 2700 s: above the client's 2400 s video render ceiling + margin) and
  `qc_full_audit: false`. Requeue after a timeout = existing intake -> `_retry_or_cap` path (or held if the kill
  was not confirmed).

### 5. One QC pass, faster assemble
- `qc_full_audit: false` per round (runner writes `SKIPPED_PLAN`); the autopilot `final_audit` is the one full QC.
- Assemble under the flag (bible read in `MasterAssembler.assemble_project`): per-shot norm workers
  `min(cpu//2, jobs)` instead of `min(4, cpu//2, jobs)`. Default path unchanged.
- Measured 2026-11-28 (copy of projects/farmer25_s2, 269 s film, 12 CPU, `assemble`, no Muse send): flag OFF
  1177.7 s (4.38 wall min / film min; the OFF run overlapped a pytest run), flag ON 1018.4 s (3.79). Both masters
  rc 0, same size. Target < 1 wall min / film min is NOT met: worker count is not the bottleneck; the assemble needs
  its own WP (profile norm / concat / mix stages, reuse normalised clips across runs).

### 6. Wall breakdown per run
- At the end of each `run()` (any stop) the autopilot writes `<run_dir>/wall_breakdown.json` (flag ON only):
  exclusive attribution of the muse project's `timings.jsonl` rows inside the run window (same buckets as
  `tools/bench_wall_attr.py`: video_gen, stills_gen, assemble, qc_judge, ..., between_rounds = idle), wall
  min per film min when the film length is known (sum of the run's shots' manifest `target_trim_duration_s`,
  else `duration_s`), video batch
  size histogram, mean slots per batch, single-shot batch count, slot utilisation
  (sum over video producer rows of duration x slots) / (accounts x 6 x window).

## Replay (s2_b1a: 46 shots, 121 attempts, 5 accounts; `python tools/wave_replay.py <run> <muse> --accounts 5`)
Ready time = first lane_producer start of a shot's take-1 waves; attempts = its take-1 waves; render time
248 s x (1 + 0.12 (n-1)).

| policy | batches | mean slots/batch | 1-shot batches | video makespan |
|---|---|---|---|---|
| old `pack_sizes` | 46 | 2.63 | 22 | 115.2 min |
| full_sizes, min_fill 3 (default) | 24 | 5.04 | 0 | 121.9 min (119.0-126.4 for slope 0-0.3) |
| full_sizes, no hold (`wave_min_fill: 1`) | 32 | 3.78 | 13 | 115.2 min |
| min_fill 2 | 25 | 4.84 | 0 | 118.3-124.5 min |

Finding: packing fills batches (2.6 -> 5.0 slots) but does not shorten the s2 video stage: it is bound by when shots
become ready (stills gating) and by sequential redo chains, not by account capacity; holding a remainder costs
3-11 min. When more ids are ready than the accounts take, the old packer already made full batches. The wall gains of
this WP are sections 3-5 (no whole-run STOP_HELD, producer timeout, one full QC, assemble workers).

## Review parallelism (Owner rule 2026-11-28: take/still review is model work fanned out in parallel)
This WP adds no serial review step. The autopilot never judges a take itself: still approvals are signed rows any
number of parallel reviewers may write; per-wave take QC is the runner's intake QC. Pre-existing limits (not changed
here, follow-up): with `qc_async` the runner has ONE `lane-qc` thread, and Muse `qc-audit` holds the project lock for
the whole audit, so per-wave QC of different waves runs one at a time; inside one audit up to 6 takes are evaluated in
parallel (`_qc_workers`), so full 6-take waves get more of their QC in parallel than 1-2-take waves did.
