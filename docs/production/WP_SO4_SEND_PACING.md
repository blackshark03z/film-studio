# WP SO4 - send pacing (scoped cooldown, upload poll, parallel reprobe)

Source: `STAGE_OPTIMIZATION_20261130.md` §4.3, §8 (SO4 row), §10 (astra). Overlap: `RULE_SCOPE_AUDIT.md` R3.
Branch `claude/wp-so4-pacing-caf0a9`. No real Muse send in this WP (fixtures, fakes and replays only).
Status: implemented behind three flags, all default OFF. Nothing is live until the coordinator runs the P-COOL probe (§7).

## 1. What the code did before (verified on this branch)

| Piece | Where | Before |
|---|---|---|
| Cooldown value | `broker.py` `Broker.__init__(cooldown_s=60.0)`; `AFP_LEASE_COOLDOWN_S` read in `broker_api._broker` and `production/leases.machine_pool` | one value per `Broker`, the same for every provider |
| Cooldown applied | `broker.py` `_settle_batch` | `cd = self.cooldown_s if cooldown is None else cooldown`; `accounts.cooldown_until = MAX(old, ts+cd)`; an explicit `cooldown=` (NOT_SENT = 0.0) wins |
| Cooldown checked | `broker.py` `_account_refusal` | after status and lease-held, **before** the probed-quota branch |
| Upload wait | `headless_muse_client.py` | blind `sleep(min(90, 3 + 4 s/MB))` after `set_input_files` |
| Reprobe | worker-driven `LaneRunner._reprobe` (one thread per account, so already parallel inside a runner); the **serial** loop is `lane_autopilot._stale_probe` -> `_do_reprobe`, owned by another WP | serial in the autopilot |
| Halt | `broker.account_warning`, `send_halt`, `halt.stop_signals` | a runner worker sleeping in `_idle_sleep` woke only on its own `stop_event`; a halt raised by **another** process was noticed at its next acquire |

Who settles a Muse batch (every one builds a `Broker`/`AccountLeasePool`): `broker_api._broker` (mark / settle /
settle_not_sent / settle_never_started; used by the lane intake and the `film_pipeline.cli broker` verbs),
`production.leases.machine_pool`, `cli lease release` (default `AccountLeasePool(db)`), `lane_autopilot._broker`
(read-only look-ahead). `rehearsal_pool` and the legacy-import pool use `cooldown_s=0.0`. So the profile is resolved
**inside `Broker.__init__`**, not in two call sites: no settler can miss it, and a settler in a subprocess gets it from
the inherited env.

## 2. Design (as built)

### 2.1 One config path (R3-shaped) - `src/film_pipeline/agentic/send_pacing.py`

* Flags (default OFF; `1/true/yes/on` turn one on): `AFP_PACING_COOLDOWN_V1`, `AFP_PACING_UPLOAD_POLL_V1`
  (also `shadow`), `AFP_PACING_REPROBE_V1`.
* Profile, read only when `AFP_PACING_COOLDOWN_V1` is on: `AFP_PACING_PROFILE` = inline JSON object **or the path of a JSON
  file**. Keys `provider` or `provider:account_id`; field `cooldown_s` (finite number >= 0). R3 adds its fields to the same
  dict. One invalid entry rejects the whole profile (fail slow: today's global value).
* `resolve_cooldown_s(provider, account, default, profile)`: account key, provider key, else `default`. Only
  `PACED_PROVIDERS = {"muse"}` are scoped; a `flow` key is ignored, Flow keeps the global value (and
  `flow_pool_runner.do_submit`'s own manifest cooldown, untouched).
* `Broker(cooldown_profile=...)` (default: read from the env). `Broker.cooldown_for(provider, account)` is the one
  lookup. `_settle_batch` uses it only when the call passed no explicit `cooldown` and a profile exists; otherwise the
  line is the old expression. A broker with `cooldown_s <= 0` (rehearsal) never gets a profile.
* The value is a fixed number. No randomisation, no jitter, nothing that varies timing to look human.

### 2.2 `cooldown_until` outside the probe

Unchanged: the check stays before the probe branch; `record_probe` never writes `cooldown_until`. G-PACE proves it
(stale probe + cooling down refuses with the cooldown reason and no reprobe; a fresh probe does not shorten it).

### 2.3 Upload-done poll (`headless_muse_client.py`)

`AFP_PACING_UPLOAD_POLL_V1`: unset = the old blind sleep line, same code path. `shadow` = poll and **record** when the
composer looked done, still wait the whole cap (zero risk). `1` = end the wait early.
`wait_for_upload(probe, cap_s, ...)`: polls every 1 s; done = `probe()` returns exactly `True` on 2 consecutive polls and
>= 3 s elapsed. A probe error, a probe that never says True, or a flapping probe runs to `cap_s` = today's
`upload_settle_seconds(...)`. The page probe (`make_upload_probe`) needs (astra r1) a non-GET request seen after the attach that **finished ok**
(tracked per request object: another request finishing does not count, a failed one poisons the probe, none seen = no
evidence), the file name shown in the composer, **and** no progressbar/spinner/"uploading". A probe call is bounded by
the cap (`asyncio.wait_for`), so a hung `page.evaluate` cannot stretch the wait. The result
(`mode poll|cap|shadow`, `waited_s`, `cap_s`, `poll_done_s`, `errors`) goes into the dispatch receipt as `upload_wait`.
**Unverified:** the DOM selectors are written without a live composer (no fixture has one, and no live send is allowed
here). P1 (2026-11-23) lost batches to an early Enter, so `1` must not be turned on before P-COOL step 0.

### 2.4 Parallel reprobe (`lane_runner.py`)

`reprobe_accounts_parallel(reprobe, accts, stop_event, max_workers)` + `LaneRunner.reprobe_many(accts, why)`. A `halt`
result sets the shared stop event and accounts not yet started return `skipped:halt` (never `ok`); a `retire:` result
retires the account (it stays excluded); an exception becomes `retire:... crashed`. astra r1 additions:
`halt_check` (machine-wide halt) is asked before each account starts, so no login starts while a halt stands;
`reprobe_many` calls `_reprobe(strict_login=True)`: a login that did not reach READY/COOLDOWN is `retire:` (the old
`usage_info` of a failed login must not read as ok; the worker's own `_reprobe` call is unchanged); a `halt` result runs
`broker halt --provider muse --account <id>` (quarantine; `accounts-verify` halts from its own process with no broker lane). Flag: plan key `reprobe_parallel` or
`AFP_PACING_REPROBE_V1`; off = one at a time with the same results. `load_plan` adds `world_rules.send_pacing_v1` only when a
flag is on (OFF leaves the plan as before; tested).
**Saves 0 until the autopilot WP uses it:** the serial caller is `lane_autopilot._stale_probe`, which this WP may not edit.

### 2.5 Challenge halts every waiting worker

With `AFP_PACING_COOLDOWN_V1` on (process env **or** `plan.env`), `LaneRunner._idle_sleep` **and the `_next` wait** also read `halt.stop_signals()` every `PACE_HALT_POLL_S` (2 s);
on a signal it calls `_stop("PRODUCTION_HALT: ...")` which wakes every waiter. The broker side already quarantines the
account, holds its children and sets the halt (`account_warning`). Nothing solves or bypasses a CAPTCHA. OFF: unchanged.

### 2.6 Profile hardening (astra r1)
`parse_profile` never raises: a huge int (`OverflowError`), absurd JSON nesting (`RecursionError`) or an unreadable file
gives `None` (today's value); an empty account id (`"muse:"`) rejects the profile instead of becoming a provider-wide override.

## 3. Invariant checklist (evidence in §6)

1. Flags default OFF; OFF = byte-identical.
2. Flow keeps its own cooldown, unchanged.
3. Persisted `cooldown_until` is checked outside the probe.
4. CAPTCHA / unusual activity / challenge halts ALL Muse workers (waiting ones too), quarantines the account, surfaces it.
5. No randomisation / jitter-as-disguise / anti-bot work.
6. A failing account stays excluded.
7. No real Muse send.
8. No Gemini / agy.

## 4. Guard tests G-PACE - `tests/test_so4_send_pacing.py` (24 tests)

profile parse/resolve/flag gate; scoped per provider+account; Flow unchanged (and through `broker_api._broker`); zero-cooldown
pool gets no profile; flag-OFF DB rows identical across four constructions; `load_plan` OFF unchanged; `cooldown_until` vs
probe; acquire->submit replay; challenge halts three waiting workers (flag on) and does not end a wait (flag off); upload
poll early / cap fallback / error / flapping / shadow / mode flag / page probe; parallel reprobe (barrier proves
concurrency), halt skips, failure never `ok`, `reprobe_many` retire + halt.

## 5. SO4c decision (spec after eligibility) - NOT built

Read of `LaneRunner._attempt`: it runs the account-bound `lane-design spec` (needs `--account-id`, `--lease-key`) **before**
`broker acquire`. A worker takes a wave as soon as one is ready, so the spec already overlaps the account's cooldown.
Replay (`test_replay_spec_before_acquire_already_overlaps_the_cooldown`, fake clock, settle at t0, spec takes S s, then
acquire): admitted iff `S >= cooldown`; idle gap = `max(0, cooldown - S)`:

| cooldown | S=5 | S=15 | S=40 | S=70 |
|---|---|---|---|---|
| 15 s | 10 | 0 | 0 | 0 |
| 60 s | 55 | 45 | 20 | 0 |

So SO4c can only remove the part of the cooldown a spec does not cover. With the scoped Muse value (15 s) and a spec of
about 15 s or more it removes nothing; the measured spec time per wave (stage timings `lane_spec*`) decides. Not built.
Caveat: the replay models the broker only; a wave refused after its spec reruns the spec on the retry (`_attempt` pops
and redoes it), which a P-COOL run would show as `lane_wait` after a long spec.

## 6. Invariant evidence
Codex astra review round 1 (read-only): 2 High + 7 Medium reported, all fixed in this commit with tests (see §2.2-2.6); one
Medium (a challenge in a *worker's* own `_reprobe` is not broker-quarantined) is pre-existing in the worker path and left
as an open item (§8). Round 2 not needed (cap 2).

Command: `PYTHONPATH=src python -m pytest -q -p no:cacheprovider tests/test_so4_send_pacing.py tests/test_broker_s1.py tests/test_lane_runner.py tests/test_s1_autopilot.py tests/test_ap1_autopilot_fixes.py tests/test_lease_exclusivity.py tests/test_broker_lane_contract.py tests/test_production_halt.py src/muse_studio/tests/test_handoff_size.py src/muse_studio/tests/test_round_b_halt_muse.py src/muse_studio/tests/test_lane_mode_headless_gate.py` -> `583 passed in 193.88s` (24 of them new, after the astra r1 fixes).
(`PYTHONPATH=src` is needed on this machine only for the tests that spawn `python -m film_pipeline.cli`; without it
`test_accounts_cli_lists_by_id_and_label_and_never_prints_a_profile` fails with ModuleNotFoundError before and after this WP.)

| # | Item | Evidence |
|---|---|---|
| 1 | OFF byte-identical | `test_flag_off_behaviour_is_byte_identical`, `test_load_plan_flags_off_leave_the_plan_as_before`; existing broker/runner suites unchanged |
| 2 | Flow unchanged | `test_scoped_cooldown_per_provider_and_account_flow_unchanged`, `test_a_flow_cooldown_is_not_touched_by_the_flag_env` |
| 3 | cooldown outside probe | `test_cooldown_until_is_checked_before_and_outside_the_probe` |
| 4 | challenge halts all waiters | `test_a_challenge_halts_every_waiting_worker_flag_on` (3 waiting threads, `account_warning` from another object, all end, account `COOLDOWN_QUARANTINE`); flag off control test |
| 5 | no evasion | fixed numeric value only; no random/jitter code added (review the diff) |
| 6 | failing account excluded | `test_reprobe_halt_skips_unstarted_accounts_and_a_failure_is_never_ok`, `test_reprobe_many_retires_failed_accounts_and_stops_on_halt`; broker `MAX(cooldown_until, ...)` never shortens a quarantine |
| 7 | no real send | fixtures/fakes only |
| 8 | no Gemini/agy | none called |

## 7. P-COOL probe recipe (coordinator step; needs real Muse sends, not run here)

0. **Upload poll, shadow:** run a normal Muse wave with `AFP_PACING_UPLOAD_POLL_V1=shadow`. Read `upload_wait` in each
   `dispatch_receipt.json`: `poll_done_s` should be present and well under `cap_s`. If it is `null` on every batch the
   selectors do not match the live composer: fix the probe, do not enable `1`. Only after the batches that waited the full
   cap all succeeded can `1` be tried (one account, small handoffs first).
1. **Cooldown:** `AFP_PACING_COOLDOWN_V1=1` and `AFP_PACING_PROFILE='{"muse":{"cooldown_s":15}}'` (or a file path; account
   override `muse:<account_id>`) in the env of **every** process that settles (lane runner, lane intake, `broker` CLI
   verbs inherit it). Start at 30 s, step down; one account first. Stop on any challenge / unusual-activity (the halt
   fires machine-wide and the account is quarantined; the Owner decides).
2. Measure per send: `lane_wait` (cooldown) seconds, `lane_spec*`, sends/hour. Compare against the 60 s baseline.
3. Roll back: unset the flag. Rows already written keep their `cooldown_until`; nothing else to undo.

## 8. Hand-offs / open items

* **Autopilot WP:** replace the serial loop in `lane_autopilot._stale_probe` with `LaneRunner.reprobe_many` (or call
  `reprobe_accounts_parallel`) and start it during preprod; until then (c) saves 0. `_default_free_check` reads
  `broker.cooldown_s` (global) as its look-ahead: use `Broker.cooldown_for("muse", account)`; with a shorter Muse value
  the look-ahead over-counts the cooldown (harmless, conservative).
* **R3:** absorb `cooldown_s` into the capability profile; `send_pacing.parse_profile` / `resolve_cooldown_s` are the one
  place. The profile env is per process tree; R3's file-backed profile removes that.
* **Upload poll selectors unverified** (see §2.3) - P-COOL step 0. **Ran 2026-11-30 (slice 2, `SLICE2_20261130.md`
  §4): probe NOT trustworthy.** 14 receipts: `poll_done_s` 10.06-10.11 (8), 3.03-3.17 = the floor (3), null (3), flat
  against cap 8.5-35.4 s. Any non-GET request after the attach satisfies the probe, so an unrelated POST can. Keep
  `shadow`; next: record the matched request's URL path/method/body size in `upload_wait` and count only a request
  whose body is >= the zip size. P-COOL step 1 at 30 s on acc_524d3622: mean wait 14.7 s vs 31.4 s at 60 s, no
  challenge. Parallel reprobe: 22 s wall vs 121 s serial.
* `Broker.snapshot()` still reports only the global `cooldown_s`.
* Pre-existing (not changed): the worker's own `LaneRunner._reprobe` (flag-OFF path) treats `accounts-verify` exit 1 with
  a stale `usage_info` as ok and does not quarantine on exit 4; only `reprobe_many` is strict. Same for the autopilot.
* Not touched: `lane_autopilot.py`, `docs/drama/STATUS.md`, Flow code.

## 9. Files changed

`src/film_pipeline/agentic/send_pacing.py` (new), `broker.py` (`cooldown_profile`, `cooldown_for`, `_settle_batch`),
`lane_runner.py` (`reprobe_accounts_parallel`, `reprobe_many`, `_pace_halt_*`, `load_plan` flags),
`src/muse_studio/core/headless_muse_client.py` (`upload_poll_mode`, `wait_for_upload`, `make_upload_probe`, receipt
`upload_wait`), `tests/test_so4_send_pacing.py` (new), this doc.

## 10. SO4c autopilot follow-up (branch `claude/wp-so4c-autopilot-0e5281`)

Closes the first bullet of §8. Only `src/film_pipeline/agentic/lane_autopilot.py` changed (plus `tests/test_so4c_autopilot_reprobe.py`).

**Files / decisions**
* `Ctx._stale_probe`: with `AFP_PACING_REPROBE_V1` OFF the loop is the old serial `_do_reprobe` call per stale account (same
  `why` text, same `halt` -> `STOP_HALTED`). ON: the stale accounts are collected first, then re-probed together by
  `Ctx._reprobe_stale_parallel`:
  * default path: `LR.LaneRunner(plan with reprobe_parallel).reprobe_many(accts, why)` = strict (a login that did not reach
    READY/COOLDOWN is `retire:`, never `ok`; the probe is not recorded, so the broker keeps refusing the account; a challenge
    quarantines the account with `broker halt`); the machine-wide halt is checked before each login starts;
  * injected `reprobe` (tests / custom driver): `LR.reprobe_accounts_parallel` with the same halt rule.
  A `halt` result **or** `skipped:halt` (a machine halt already standing) stops the autopilot with `STOP_HALTED` before any wave
  is sent. `retire:` results are not a stop (as before): the account is simply not probed, so the runner's refusal path excludes it.
* `_default_free_check`: with `AFP_PACING_COOLDOWN_V1` ON the look-ahead per account is `Broker.cooldown_for("muse", account) + 1`
  (was `broker.cooldown_s + 1`); OFF = unchanged. Read-only: it never writes `cooldown_until`, so a quarantine is never shortened.
* SO4c proper ("spec after eligibility") is **not built** (§5 stands until a G-PACE replay proves it).
* No randomisation, no jitter, no disguise; no real Muse send.

**Tests** (`tests/test_so4c_autopilot_reprobe.py`, 16): flag-OFF parity (serial order, `why`, parallel fn never touched, halt/retire
semantics); ON runs all stale accounts concurrently (barrier), only stale ones, a halt skips unstarted accounts and stops before
any wave, a failed login stays excluded (`fake.probes` lacks it) via `reprobe_many`, a login challenge quarantines + stops, a standing
machine halt starts no login; look-ahead OFF = global, ON = scoped per account (provider vs `muse:<id>`), quarantine untouched and DB unchanged.

Command: `TEMP=D:/_tmp_so4c TMP=D:/_tmp_so4c PYTHONPATH=src python -m pytest -q -p no:cacheprovider tests/test_so4c_autopilot_reprobe.py tests/test_rule_scope_guards.py tests/test_so4_send_pacing.py tests/test_s1_autopilot.py tests/test_ap1_autopilot_fixes.py tests/test_so1_inrun_handoff.py` -> `216 passed, 2 xfailed`;
`... tests/test_lane_runner.py tests/test_wp1_scheduler.py tests/test_spec_takes_v1.py` -> `336 passed`.

**Codex astra r1 (read-only, 4 P1 + 2 P2) and dispositions** - round 2 not run (changes are small and covered by tests).
* Fixed (flag ON only): a `retire:` result is now kept out of the next plan (`Ctx._probe_excluded`, in `_plan_accounts`; rebuilt on
  every `_stale_probe`, so a recovered account is tried again; OFF = empty set = today); the injected re-prober now also honours the
  machine-wide halt (`_machine_halted` as `halt_check`); accounts the lane refused as not ACTIVE (`st.inactive_accounts`) are not logged
  in again; a standing halt is reported as "a machine-wide halt stands", not blamed on account A.
* Open, pre-existing and shared with the serial path (left alone, flag OFF must stay byte-identical): (a) `_default_probe_age` reads
  only `probed_at`, so a broker `NEEDS_LOGIN` row with a stale probe still gets a login attempt (broker refuses its lease regardless);
  (b) `LaneRunner._reprobe` / `reprobe_many` call `broker probe|halt` without `--db`, so a spec `broker_db` override (tests only; production
  uses the default DB) is not written to; (c) `_default_free_check` reads `AFP_PACING_*` from the process env, not from `plan.env` (the
  worker reads both): set the flag/profile in the autopilot's own env.
