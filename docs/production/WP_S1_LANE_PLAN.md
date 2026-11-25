# WP-S1 plan — parts 2 and 3 (pre-review)

Part 1 is done (commit f32c0ea1): intake step timing rows and `docs/production/LANE_WALL_BREAKDOWN.md`.
Key finding: stills intake has a median of 639 s, and 91 % of it is the project-wide qc-audit (project-lock waits, plus
cache-miss re-evaluations of hundreds of clips). About 6 h of the 12 h redo span had no lane running.

## Part 2 — wave-scoped intake qc-audit, sized timeout

### Muse `qc-audit --shots S1,S2,...` (src/muse_studio/cli.py)
- `scope` = given ids ∩ manifest ids. No `--shots` means the run is byte-for-byte the same as today (invariant 2).
- If the previous `qc_audit_report.json` is missing or unreadable, or its `qc_cache.engine_version` differs from
  `QC_ENGINE_VERSION`, the run falls back to a full audit. The report then has no `audit_scope` key, as today.
- A manifest shot out of scope that has no record in the previous report (not in `per_shot_qc` nor in
  `failed_or_missing`) is added to the scope, so every manifest shot always gets a verdict.
- In-scope shots go through exactly today's code path: candidates, integrity, custody, face gate, cache, selection,
  canonical copy or unlink.
- Out-of-scope shots are never read, evaluated, copied or unlinked. Their previous `per_shot_qc` record,
  `passed_clips` entry, `failed_or_missing` entries and `render_fingerprints` entry are carried over verbatim, in
  manifest order. `review_flags` is recomputed from the carried records, which is the same as before.
- Cache: in scoped mode `cache_out` starts from the loaded cache (`--full` included), so other shots' entries are
  never pruned. The full audit at the end of the run prunes as today.
- The report gets `"audit_scope": {"shots": [...], "carried": N}`, and the `qc_audit` timing row gets
  `qc_scope_shots`. Evaluated results are unchanged (same engine), so `QC_ENGINE_VERSION` is not bumped. The report
  is marked partial by `audit_scope`, and the version of the shape is the presence of that key.
- The project lock is the same SessionLock: a scoped audit is still a project-state writer.

### Intake (`lane intake --qc-scope wave`, src/film_pipeline/agentic/lane_intake.py + cli.py)
- New flag, default `full` (today's behaviour). `wave` passes `--shots <the job's children shot ids>` to the qc-audit
  child.
- In wave mode, `_cover_sibling_qc` is not called: siblings' shots were not audited.
- Timeout sized to the work: `min(1800, 90 lock wait + 300 + 60 × n_scope_shots)` s, so 750 s for 6 shots. Full mode
  keeps 1800. Why: measured steady state is 16-107 s for 0-6 evaluated clips (fixed ~16 s, ASR model load ~30 s), and
  a mass re-evaluation runs ~4 s per clip with 6 threads. 60 s per shot covers several candidates per shot with ~5×
  headroom. 1800 s for 6 shots only hid a stuck child for 30 min.
- `MuseRunner` stays `runner(op, project)`. The scope goes in as a keyword (`shots=`) only in wave mode, so the
  existing fakes and runners are untouched.

### Runner (src/film_pipeline/agentic/lane_runner.py)
- New plan key `"qc_scope": "wave"` (default `"full"` = today). In wave mode, the normal and resume intake calls add
  `--qc-scope wave`. The deferred-qc drain keeps a full intake, so the full audit doubles as the catch-up.
- At the end of a wave-mode run (after the drain), the runner runs one full `qc-audit --no-ui-sync --lock-wait-s 90`
  off the per-wave critical path (`lane_qc_full` timing row). If it fails or the lock is busy, `run_plan` returns
  `QC_DEFERRED` (never a plain OK, invariant 4) and the summary gets `qc_full`.

### Proof
- Tests with fakes in tmp dirs:
  - the argv/timeout of the scoped vs the full step;
  - no sibling cover in wave mode;
  - runner plan flag OFF gives identical argv;
  - the Muse scoped audit carries out-of-scope records verbatim, never touches out-of-scope canonicals, merges the
    cache, and falls back to full;
  - default output is byte-identical to today on a fixture project.
- Dry measurement on a copy of `projects/farmer25` in a tmp dir on D: (JSON and verified_clips copied, other media
  hardlinked; nothing written to the real project). Measure:
  - a cached full audit vs a cached scoped audit (6 shots);
  - `--full --shots <6>` vs the historical 1408 s full re-evaluation;
  - the intake qc step through `run_muse_cli` with the scope.

## Part 3 — `film_pipeline.cli lane autopilot --spec FILE` (new verb; existing verbs unchanged)

New module `src/film_pipeline/agentic/lane_autopilot.py`. It reuses `LaneRunner` / `load_plan` (plans generated per
round), `lane-design promote`, `kf_check` output, `qc_audit_report.json` and `CausalRepairRouter`. It does not fork
any of them.

### Spec
The spec is a LaneRunner base plan (film_root, muse_film, muse_tag, python, accounts, env, ...) plus:
- `stills`: [design ids]; `video`: [shot ids];
- `needs`: {shot: [design ids]}, the stills a shot's first frame comes from;
- `wave_size` (6), `max_attempts_per_shot` (3), `max_sends` (budget of video and stills slots, required),
  `max_rounds` (10), `dead_round_backoff_s` (600, doubling), `dead_rounds_stop` (2), `stills_spec_args`,
  `video_spec_args`.
- `qc_scope: "wave"` is forced into every generated plan.

### State
`<film_root>/_autopilot/<run_id>/autopilot_state.json` (atomic replace after every step). Per item:
- status PENDING | SENT | PASS | FLAGGED | CAPPED;
- attempts, the versions/takes used, the last defect, the route.

Each round has its own `logs_dir` (`round_<n>`) and runs `resume=True`. A crash and restart re-reads the state and
re-runs the current round's plan with the same wave ids. LaneRunner's custody journal (D13) then skips the finished
waves and re-intakes the in-flight ones: no lost slot, no double send (invariant 1). A round's sends are added to the
budget before the plan runs (worst case), and corrected after the round from the runner summary.

### Loop (one process per film: no parallel lane runs fighting over leases)
1. **Stills round** — ids that are PENDING with `attempts < max`:
   - `LaneRunner` stills waves (kf_check plus the runner's own kf resend, `kf_resend_max` from the spec).
   - Read `takes/jobs/<job>/kf_check.json` for each DONE wave.
   - PASS → promote: if the design target exists with other bytes (a restage redo), move it to
     `assets/setups/_replaced_<UTC stamp>/` first.
   - Record the approval in `<film_root>/_autopilot/<run_id>/approvals.jsonl` signed
     `agent:autopilot (delegated by owner-khoikk03, OWNER_POLICY.md)`, with the kf verdict items, sha256 and take path
     as evidence.
   - FAIL or NOT_RUN after the runner's resends → attempts += 1. At max → FLAGGED (`KF_CHECK_UNRESOLVED`).
2. **Video round** — shots PENDING whose `needs` are all PASS (promoted):
   - Waves of `wave_size`. Shot-version = (max shot_version in the film ledger for the wave's shots, or in the state) + 1,
     so a re-send never collides with a version in flight (the farmer25 `ACQUIRE_SHOT_VERSION_UNRESOLVED`). Take
     index 1.
3. **Verdicts** — read `qc_audit_report.json` `per_shot_qc[sid]` after the round:
   - PASS → done.
   - REJECT → map the first `DEFECT_*` line to a registry code:
     - FACE_IDENTITY_DRIFT → IDENTITY_DRIFT;
     - CAMERA_DRIFT → CAMERA_INSTABILITY;
     - DIALOGUE_MISMATCH / SILENT_DIALOGUE_TRACK → WRONG_SPEAKER_LIPSYNC;
     - INTERNAL_SCENE_CUT / HARD_CUT / PROBE_FAILED → PROVIDER_ARTEFACT;
     - other → '' (CLASSIFY).
   - Then `CausalRepairRouter.route(sid, code, failed_attempts=attempts, max_attempts=max)`.
   - Executable actions:
     - `restage_clean_character_still`, `regenerate_start_still`, `restage_start_still` → the shot's `needs`
       stills go back to PENDING with a correction sentence ("keep the same framing and shot size; match each
       character's face to their reference portrait"; never tightens framing, no story/dialogue change), then the
       shot is re-sent after promotion. Allowed only if no PASS shot shares that still (a new still would make its
       take STALE); otherwise FLAGGED `RESTAGE_SHARED_STILL`.
     - `retry_transient_once` (auto_retry_allowed) → re-send with a new shot-version.
   - ESCALATE / HALT / STOP / CLASSIFY and prompt-rewrite actions (need a writer, not mechanical) → FLAGGED with the
     route recorded.
   - STALE_RENDER / MISSING / NO_CANDIDATES → PENDING (re-send; counts as an attempt).
   - LANE_CUSTODY_AMBIGUOUS or held/AMBIGUOUS jobs → stop the loop (`STOP_HELD`): never re-send over a held slot
     (invariant 4).
4. **Outage / quota stop**
   - A round is dead if it sent ≥ 1 slot and registered no take.
   - Runner `stop_reason` or all accounts retired for quota → `STOP_QUOTA` at once (no backoff).
   - Otherwise a dead round → back off `dead_round_backoff_s × 2^(k-1)`. After `dead_rounds_stop` dead rounds in a
     row → `STOP_OUTAGE`.
   - Inside a round, LaneRunner's canary (D14) already sends only one 1-shot canary while it suspects an outage.
   - The budget `max_sends` stops the loop (`STOP_BUDGET`) before a plan would exceed it.
5. **End**
   - All items are PASS / FLAGGED / CAPPED → `DONE`. Exit 0 only if every item is PASS, the last runner `run_plan`
     was OK, and the final full qc-audit ran; else exit 1.
   - Per-wave summary: `round_<n>/summary.json` (waves, sent, registered, PASS, REJECT with code and route, promoted,
     wall per stage) plus a one-line `autopilot_summary.jsonl` row per round.

### Tests (fakes only: a fake LaneRunner factory and fake promote/kf/qc report files in tmp dirs)
- stills → promote → video → PASS end to end;
- face REJECT → restage → still re-sent → promote (with move-aside) → video re-send PASS;
- the shared-still restage refusal;
- max attempts → CAPPED / ESCALATE flagged;
- dead rounds → backoff → STOP_OUTAGE without further sends;
- quota → STOP_QUOTA;
- budget stop;
- crash mid-round → restart re-runs the same round plan with `resume=True` and the same wave ids;
- held job → STOP_HELD;
- shot-version bump.

### Risks / decisions
- Prompt-rewrite routes are FLAGGED, not executed: no mechanical writer exists, and rewording risks story/dialogue
  changes.
- One take per shot per round (OWNER_POLICY suggests ≥ 2 for dialogue). A spec can list a dialogue shot twice only
  through separate versions; this is left for later.
- A scoped audit leaves out-of-scope verdicts as of the previous run until the final full audit. Consumers that gate
  on the whole report (assemble, compile) must not run between; the autopilot runs the full audit before it reports
  DONE.

## Codex pre-review (D:/film-work/_codex/s1/pre_out.md, VERDICT BLOCK) — responses

| # | Sev | Finding | Decision |
|---|-----|---------|----------|
| 1 | High | resume of a partly registered wave re-runs the wave | Confirmed, pre-existing runner behaviour. No double send: prepare refuses the registered child (`TAKE_IDENTITY_EXISTS`), the wave ends FAILED. The autopilot re-plans the unregistered shots next round with a new shot-version. Gap line added for the runner. |
| 2 | High | dynamic kf/outage resend waves not restored on resume | Autopilot plans set `kf_resend_max: 0` and `outage_resend_max: 0`; every resend is its own autopilot round (persisted in state before the plan runs). Gap line for the runner. |
| 3 | High | version bump past a held slot | Before a video round, any ledger attempt of the shot (any version) in `BLOCKING_STATUSES` excludes the shot and stops the loop `STOP_HELD`. |
| 4 | High | final audit rc 0 with REJECT | The final full report is re-read; exit 0 only if every video item has a fresh PASS (`per_shot_qc` and `failed_or_missing`). |
| 5 | High | promote does not rebind the first frame | After a promote, each dependent shot's manifest `first_frame_path` must resolve to the design target or the same sha256; else the shot is FLAGGED `FIRST_FRAME_NOT_BOUND` (no send). |
| 6 | High | first defect only | All `DEFECT_*` lines are mapped and `route_defects` picks the most restrictive row; an unknown code is passed raw (STOP → FLAGGED). |
| 7 | High | outage memory lost between rounds | Persisted in state: after a dead round the next round is a 1-shot canary; bulk resumes only after the canary registers. |
| 8 | Medium | restage blocked by freshness check | The old still is moved aside to `assets/setups/_replaced_<stamp>/` BEFORE the stills round (only when no PASS shot shares it); a later promote conflict → FLAGGED. |
| 9 | Medium | scoped timeout vs full fallback | Fixed: `run_muse_cli` keeps 1800 s unless the previous report is usable for a scoped run (shape + `QC_ENGINE_VERSION`, read from Muse's source). Test `test_run_muse_cli_scoped_falls_back_to_the_full_timeout`. |
| 10 | Medium | anchors/plates cannot pass kf_check | Autopilot stills = scene keyframes only (`KF_<shot>` / manifest shots). kf NOT_RUN → FLAGGED `KF_NOT_RUN:<reason>`, no retry. |
| 11 | Medium | missing verdict lives in `failed_or_missing` | Verdicts are normalised from both `per_shot_qc` and `failed_or_missing`. |
| 12 | Medium | attempts counted per round | With in-runner resends off (#2), every send is one attempt; the cap counts sends. |
| 13 | Medium | consumers may use a partial report | Fixed: `muse_studio.cli assemble` refuses a report with `audit_scope` (`QC_AUDIT_PARTIAL`, rc 1). Test `test_assemble_refuses_a_scoped_report`. |

## Part 3 addendum — coordinator additions (pre-review 2)

Evidence for each point: `docs/production/LANE_WALL_BREAKDOWN.md` (barrier, sleep audit, AMBIGUOUS, disk, T0).

### A. Streaming per shot (no stills-round barrier)
Measured gap still-intake → first video send of that shot: median 25 min, p90 63 min. Inside one Muse batch the
per-item finish time is not observable (one result zip), so streaming works at wave granularity.

- **Runner feed hook** (lane_runner.py): new constructor argument `LaneRunner(plan, ..., feed=None)`. It is not a plan
  key, so plans and the `lane run` verb are unchanged; `feed=None` is today's behaviour byte-for-byte (invariant 2).
- `feed(wave, state, detail) -> (new_waves, stop_reason)` is called by the worker for a wave that reached DONE or
  FAILED, **before** `_finish` takes the lock (the callback runs subprocesses; it must not hold `cond`). While it runs,
  the wave is still RUNNING, so no worker can see `_none_left()` and exit early.
- `_finish(w, state, fed=new_waves)` adds the fed waves in the same locked section that settles `w` (like
  `add_wave`): each is queued right after `w` in `order` (video for ready shots goes before later stills). A duplicate
  wave id or an `after` naming an unknown wave → `_stop("FEED_INVALID: ...")`, nothing added. An exception in the
  feed → `_stop("FEED_ERROR: ...")`. A non-empty `stop_reason` → `_stop(stop_reason)` after the waves are added
  (in-flight waves finish; no new wave starts).
- Fed waves are ordinary plan waves (not `resend_of`), so they are in the state fingerprints.
- **Autopilot feed.** It runs in worker threads, so it is serialised by an autopilot lock.
  - For a stills wave: read kf_check → promote → first-frame binding check → approval line. Then build ONE video
    wave for the shots whose `needs` are now all PASS and not yet queued (≤ `wave_size`; deterministic id
    `v<round>_<n>`).
  - For a video wave: read the wave's verdicts from the scoped report (shot_verdict). Route each shot. A re-send
    becomes a new video wave with a new shot-version; a restage becomes a stills wave plus the shot waiting in state.
  - It **persists** the state (items, breaker, `fed_waves`: the full wave dicts, `fed_for[wave_id]`) and rewrites
    the round's plan file atomically **before** returning.
- **Resume (invariant 1).** A restart rebuilds the round plan = initial waves + `fed_waves` (same ids, same content)
  with `resume=True`. The custody journal skips DONE waves and re-intakes in-flight ones.
  - If the crash happened inside the feed, the wave is still RUNNING in runner state, so the runner re-intakes it and
    calls the feed again.
  - The feed is idempotent:
    - promote answers ALREADY_PROMOTED;
    - approvals are de-duplicated by (id, sha256);
    - for a wave that already has a `fed_for` entry, the feed returns `[]`: its waves are already in the rebuilt
      plan, so returning them again would make FEED_INVALID duplicate ids.
- Rounds remain, but normally one round runs the whole film. A new round starts only after a runner stop (breaker,
  quota, disk) or for items still PENDING when the run ended.
- **Barrier metric.** Each round summary records, per wave, first_item_done → last_item_done. This equals the
  intake end, since items share one result zip. Per shot it records still PASS → video wave queued → video sent, and
  the round's p50/p90 `still_to_video_s`, the number that replaces the 25/63 min.

### B. Speculative variants (flag `variants: true` in the spec, default false)
- Eligible shots:
  - manifest `generability.level` (or a bare string) is RED or AMBER; or
  - the shot already has ≥ 1 QC_REJECT in state.
- A variant is a sibling parallel take: the same shot_version, `take_index` 2. `lane_plan.py:215-291` supports a
  parallel take (`child_key` with `PARALLEL_TAKE_SUFFIX`). The worker finds the spec flag. If no spec flag reaches it,
  `variants` stays unsupported: plan error if set, and the reason is recorded.
- It is queued as its own wave right after the take-1 wave, so the two can run on two accounts at once.
- Caps:
  - ≤ 1 variant per shot per attempt;
  - every wave ≤ 6 slots;
  - variants count against `max_sends`;
  - a daily cap `variant_daily_cap` (default 200) minus the film's ledger attempts with `recorded_at` today (UTC).
    This is conservative: Muse's 200/day is per account and we count per film, all accounts.
- A shot is PASS if the report passes it: Muse's qc picks the candidate.
- The round summary records `variant_slots`, `variant_pass` (shots whose only PASS came from take 2) and the attempts
  saved, so slots-vs-wall can be read per film.

### C. Polls and the circuit breaker
- Autopilot plans set `collect_interval_s: 60` (the default 180 s against 4-8 min jobs loses ~90 s per wave). The
  runner defaults are unchanged.
- Breaker state (persisted): `{"dead": k, "open": bool, "next_probe_at": t, "probes": p}`.
  - A **dead wave** reached a job_dir and registered nothing.
  - After `breaker_n` (default 3) consecutive dead waves, the feed returns `stop_reason="AUTOPILOT_BREAKER_OPEN"`.
  - The outer loop then probes: a round with ONE 1-shot canary (the first PENDING video shot, else still) every
    `probe_interval_s` (300 s), doubling to `probe_interval_max_s` (1800 s).
  - The canary registers → the breaker closes and bulk resumes.
  - After `max_probes` (12) → `STOP_OUTAGE` plus an ATTENTION entry.
  - A live wave resets `dead` to 0.
- This replaces the per-round `dead_rounds` backoff of the first plan.
- Quota: runner `stop_reason` QUOTA* or all accounts retired for quota → pause.
  - Write one ATTENTION entry, then probe every `quota_probe_s` (1800 s) with a 1-shot canary round, up to
    `max_quota_wait_s` (86400).
  - Then `STOP_QUOTA`.
  - In-runner outage resends stay off (`outage_resend_max: 0`).

### D. Plain Python process, ATTENTION.md
- `python -m film_pipeline.cli lane autopilot --spec FILE` needs no Claude session. It is meant to be started
  detached (`Start-Process -WindowStyle Hidden`, stdout/stderr to `_autopilot/<run_id>/autopilot.log`).
- **Single instance per film:** the autopilot and the stopped-run editors (`requeue`, `approve`) hold an OS lock on
  `_autopilot/autopilot.lock` (msvcrt byte 0 / flock) for their whole life; a second taker gets exit 3
  `AUTOPILOT_RUNNING`. The OS frees it when the holder dies, so the file is never deleted; the {pid, run_id} note in
  it is information only (AP1 fixes-6 H2).
- **`<film_root>/_autopilot/ATTENTION.md`** is the only agent queue: append-only lines
  `- <UTC> [<run_id>] <CODE> <ids> — <what is needed>`. Written for:
  - every FLAGGED item;
  - every STOP_*;
  - a breaker open with no registered take for ≥ 1 h;
  - a disk pause;
  - a held slot not cleared by auto-reconcile;
  - the final DONE.
  Agents read it; the autopilot never waits for an answer.

### 1. Disk
- Before each round and in the feed before returning new waves: free space of the film_root drive vs
  `AFP_MIN_FREE_GB` (the runner's D21 floor) + `disk_margin_gb` (0.5).
- Below that floor, first run the cleanup. If it is still below:
  - the feed returns `stop_reason="AUTOPILOT_DISK_PAUSE"`: in-flight waves finish, none fail mid-wave;
  - one ATTENTION entry is written;
  - free space is probed every 600 s; the run resumes at floor + margin.
- **Cleanup**, the autopilot's own intermediates only, for a wave DONE whose every child is REGISTERED in the ledger:
  - Delete the job's `BATCHES_V2/<job>/<job>_handoff.zip`.
  - Delete `<job>_result.zip` only if every media member's sha256 equals the sha256 of a registered take file of
    that job.
  - Result zips are hardlinked (nlink 2), so every link the autopilot can name is removed: the BATCHES_V2 path and
    the same (dev, inode) file under `<film_root>/takes/jobs/<jd>/`.
  - A path is deleted only if no component from the film/project root down is a reparse point
    (`st_file_attributes & 0x400`), and never through a junction.
  - Each deletion → `cleanup.jsonl` {path, bytes, sha256, nlink_before, reason}.
  - Off by default (`cleanup: true` in the spec).
- **Measured:** the lane's own intermediates are 0.06 GB/h of 0.23 GB/h written on D:. The ~6 GB/h peak is master
  builds and worktree copies, outside the lane.
- Before/after: on a tmp hardlink copy of farmer25, compare eligible vs freed bytes per production hour.

### 2. AMBIGUOUS auto-reconcile (D29 family)
Before any re-send or shot-version bump of a shot with a ledger attempt in `BLOCKING_STATUSES`, the autopilot does not
stop at once:
1. Wait `reconcile_settle_s` (300 s) after the hold.
2. Run `python -m film_pipeline.cli lane intake --job <jd> --reconcile-request-held`, then `--reconcile-late-result`,
   then (only if the hold is ≥ 2 h old, the D29c evidence rule) `--reconcile-no-result`. Each flag is audited,
   exclusive and refuses unless its own preconditions hold; the autopilot only calls them in order.
3. Re-read the ledger.
4. If the shot is still held → wait and retry until `held_max_wait_s` (9000 s, so the no-result path can become
   eligible), then `STOP_HELD` plus ATTENTION.

The autopilot never quarantines accounts and never bumps a version past a held slot (pre-review #3 still holds).
Farmer25 had 51 AMBIGUOUS transitions and 0 account quarantines; all were cleared by manual reconciles (13
request-held, 6 late, 3 result, 3 no-result across films).

### 3. Upload settle — kept
`headless_muse_client.py:48-55, :833` is a blind `min(90, 3 + 4 s/MB)` sleep. There is no readiness signal before
send: `set_input_files` returns before the upload ends, and `_find_attachment_card` is the result card. A replacement
cannot be proven without real sends. Gap line added.

### 4. T0 size — no change
`batch_packager.py:22` normalises to 1280x720 before handoff: 103 of 103 PNGs in the handoff zips are 1280x720.

### Tests added (fakes only)
19. Feed hook OFF: an existing plan run gives an identical summary (no `feed` key anywhere).
20. Streaming: two stills waves. The video wave for wave 1's shots is queued (and run by the fake) before stills
    wave 2 starts, when one account is free.
21. Crash inside the feed (exception after persist, before return) → restart → no duplicate wave, no double send,
    same fed wave ids.
22. A feed returning a duplicate wave id → FEED_INVALID stop.
23. Variants: AMBER shot → two waves, take 1 and 2; the daily cap reached → no variant; `max_sends` counts both.
24. Breaker: 3 dead waves → stop → probe round with one 1-shot canary → registers → bulk resumes; 12 dead probes →
    STOP_OUTAGE plus an ATTENTION line.
25. Disk: below the floor → cleanup deletes only REGISTERED-and-sha-matching zips (a junction component → skipped);
    still low → DISK_PAUSE plus ATTENTION, no wave failed.
26. Held → reconcile commands called in order with `--job` (fake runner); cleared → continue; still held after the
    max → STOP_HELD.
27. A second autopilot on the same film → exit 3 AUTOPILOT_RUNNING.

## Codex pre-review 2 (D:/film-work/_codex/s1/pre2_out.md, CHANGES REQUIRED) — responses

All 8 findings were confirmed in the code and are accepted. The design changes below replace the matching text in the
addendum.

| # | Sev | Finding | Decision |
|---|-----|---------|----------|
| R1 | High | The custody journal is dropped before `_finish` (lane_runner.py:1125-1127, 1516-1518), so a crash between the journal drop and the feed's persist loses the feed | Feed **after** settle. `_finish(w)` saves the wave DONE/FAILED with `feed_pending` += 1 (in memory; `_none_left` is false while it is > 0). The feed runs outside the lock. Then `_add_fed(w, waves, stop)` inserts the waves under the lock, decrements, and calls `notify_all`. **Replay:** at autopilot start (and before each round), every DONE/FAILED wave in the runner state without a `fed_for` entry gets its feed run before the runner opens. The feed reads only durable facts (jobs DB, kf_check, scoped report) and is idempotent. The journal → `_finish` window is today's runner behaviour, unchanged. |
| R2 | High | `outage_canary` defaults True (lane_runner.py:248); `_split_canary` (541-565) makes `_c1` waves and changes the parent's ids outside the persisted plan | Autopilot round plans set `outage_canary: false` (and `outage_resend_max: 0`, `qc_resend_max: 0`). Outage probing is the autopilot breaker's 1-shot canary round only. Test: a fed plan never contains a runtime-split wave. |
| R3 | High | The ledger goes RESOLVED before broker settlement (lane_intake.py:2058-2075 vs 2555-2651); REFUSED can follow side effects | The "cleared" check reuses the runner's `_settled_intake` / `_positively_settled` (lane_runner.py:1375-1399). It is not a fork: they are called through a runner instance, or lifted unchanged to module functions. A held shot is clear only when all of these hold: (a) the ledger attempt is not blocking; (b) the job is REGISTERED/FAILED with `broker_settled=1`; (c) no RESERVED reservation is left for its child; (d) no custody journal entry. If the job is committed but unsettled → run plain `lane intake --job <jd>` (post-commit retry) before any reconcile flag. **DONE gate**, across all rounds: every item PASS + every job of the film satisfies (b)-(d) + no stop reason. |
| R4 | High | A restage in the feed can move aside a still that a sibling in-flight take uses; design_check fingerprints first-frame bytes, so the sibling becomes INELIGIBLE_SPENT | A restage is **deferred**: the shot goes to `RESTAGE_WAIT` until every item whose first frame is that still has no wave PENDING/RUNNING/SUBMITTED (variants included). Its verdict is re-read, and only then is the restage decided. The check runs at each feed call and in the outer loop. |
| R5 | Med | A variant needs `--parallel-take` on **both** take 1 and take 2 (lane_plan.py:258,290-291; lane_jobs.py:532-536; lane_ledger.py:335-341; broker.py:89-92,1120-1127) | Variant eligibility is decided when take 1 is queued. Then both waves are built with `parallel_take: true` before the first acquire. A shot that becomes eligible only after a reject gets its variant on the **next** attempt (new shot_version, both takes parallel). It never gets one added beside a plain take 1 already in flight. |
| R6 | Med | Reconcile flags do not discover anything; late-result needs a downloaded zip and no-result needs `no_result_check.json` (lane_intake.py:1004-1018, 1074-1137) | The order per held job: (1) `python -m muse_studio.pool_runner recover-result <job_dir> --discover` (read-only, no send; exit 0 result / 3 none / 6 MUSE_TASK_FAILED); (2) the matching intake flag (`--reconcile-late-result` after exit 0; `--reconcile-request-held` for REQUEST_HELD reasons; `--reconcile-no-result` after exit 6, or after exit 3 when `checked_epoch - send_epoch` ≥ 7200 s); (3) the R3 clear check. Discovery is re-run once after send + 2 h when the first one was earlier. Then `STOP_HELD` + ATTENTION. |
| R7 | Med | Workers exit on per-account eligibility (lane_runner.py:525-529) and ignore SUBMITTED (1470-1473, 500-501) | With `feed` set only: `_none_left` also counts SUBMITTED and `feed_pending`. The account-eligibility exit in `_next` is replaced by a wait (`cond.wait(5)`) until `_none_left`. With `feed=None` both are unchanged (invariant 2; test 19). |
| R8 | Med | `run_plan` returns OK/exit 0 with all waves DONE even after a feed `stop_reason` (lane_runner.py:1742-1754) | The autopilot never reads OK from `run_plan` as DONE. It reads `stop_reason` from the runner summary first, and DONE is decided only by the R3 gate. `run_plan` itself is unchanged. |

## 3C probe defects (coordinator, 2026-11-25; projects/probe_3c/_review/P3C_REPORT.md §5)

**(1) Budget double count — fixed in this WP** (broker_api.py `_with_lane_aliases`; test tests/test_s1_budget_alias.py).
- Lane reservations carry the child key (`<shot>_v<ver>_t<idx>`) as their take id. `film_budget` counts a registered take under its log id (`<gen>_t<N>`).
- `broker._cap_refusal` credits `film_counted[take_id]`, so it never credited a lane take. Each one was counted as baseline + reservation: 9 under cap 9 was refused as "12 spent + 3 > cap 9".
- `_film_admission` now adds, from the lane jobs DB (`children.child_key → take_id`, written at REGISTERED), an alias `counted[child_key] = counted[log take id]`.
- It falls back to today's full count (refuse, never overspend) when:
  - the jobs DB is missing or unreadable;
  - one take maps to several children, or one child to several takes;
  - the child key is already a counted id;
  - another film's rows are involved;
  - a live reservation already carries the log take id.
- Only admission reads it. The ledger, gate verdicts and fingerprints are untouched, so there is no version bump (invariant 3).

**(2) Stale quota probe.**
- Inside a runner round, L63 already covers it: `_classify_account_refusal` maps "re-probe requested" to REPROBE, and `_reprobe` runs accounts-verify → `lane accounts --json` → `broker probe`, then retries, up to `max_reprobes`. The 3C refusal came from a plain `broker acquire` outside the runner.
- Autopilot additions:
  - (a) Before each round and each canary probe, read the broker's probe age per account. Any account at or above `reprobe_after_s` gets `_reprobe` (the runner's method, through a runner instance; not forked).
  - (b) A round that ends with every account retired for REPROBE/NO_ACCOUNT_LEASE gets one more re-probe per account and **one** retry round. Only then comes `STOP_REPROBE` + ATTENTION.
- Test 29: a fake broker refuses "probe is 30030 s old (max 21600 s); re-probe requested" once. The fake re-probe is called with accounts-verify, the wave registers, and no ATTENTION line is written.

**3C wall numbers** (added to LANE_WALL_BREAKDOWN.md): intake + qc-audit took 1.7-5.3 min per wave (the largest slice of wave 1); the Muse producer took ~1.4 min per slot when batched.

### Tests added for pre-review 2
- 28. R1: a crash after `_finish` saved DONE but before the feed persisted → restart → replay runs the feed once, with no lost video wave and no duplicate.
- 29. 3C (2): stale probe → re-probe → retry (above).
- 30. R4: A REJECT while B (same still) is RUNNING → `RESTAGE_WAIT`; after B settles → the restage happens once.
- 31. R5: a variant shot → both waves `parallel_take`, accepted by the fake acquire.
- 32. R6: the held order `recover-result --discover` → flag → clear check, with a fake `lane_cmd` (exit codes 0/3/6).
- 33. R8: a stop_reason with all waves DONE → the autopilot is not DONE (exit ≠ 0, ATTENTION line).

## gpt1min defects (coordinator, 2026-11-25) — fixed in this WP

**(1) Receipt schema drift (High)** — commit 1b6ddbe2.
- Muse batch receipts now carry `{file, shot_id, request_id, status, sha256}` with no `slot_id` or `output_file`. Every item was keyed `''`, so the whole batch went UNKNOWN_SLOT_IN_RESULT and the job was held AMBIGUOUS.
- `lane_producer._batch_item_key` keys an item by its file stem. Failing that, it needs a **unique** `request_id` (plus `shot_id` when present) match in the job's own slot manifest, and never guesses.
- A batch item whose `shot_id` disagrees is a RECEIPT_CONFLICT. The sha256 checks are unchanged.
- `reclassify_job` now cites the batch's own `<batch>_result.zip` and its sha256 in `reclassified`. `lane_intake._late_record` accepts that record as the late-result evidence (`source=reclassify`) under the same exact-evidence, all-or-nothing rules.
- This changes no evaluated result: classification of a correct receipt is unchanged, and the intake fingerprint is untouched.
- Real job dbe4532e8bf4 (farmer_gpt1min): reclassify gave COMPLETED. `intake --reconcile-late-result` then registered 5/5 with RESULT_EXACT_EVIDENCE_LATE and settled the broker. Lease L-gpt1min-v1_a-video-acc_aecf92e2-2 is RELEASED and acc_aecf92e2 is ACTIVE. Nothing was re-sent.
- One alarm: AFP_EVIDENCE_CONFLICT on lane_result.json. The first intake's evidence copy is the pre-reclassify file; the new one is kept in the conflict folder. Expected, and both are kept.

**(2) Cap refusal retried 6x** — commit ea9b0999.
- BUDGET_EXCEEDED and BUDGET_DAILY_EXCEEDED are now in WAVE_FATAL_CODES: the wave fails on the first refusal and other waves still run. Test: tests/test_s1_cap_failfast.py.
- The budget double count itself was fixed in 70fe8eb5.

**(3) Stale probe** — covered by the part 3 autopilot re-probe (3C (2) above).

## Autopilot x take chaining (WP-S3, coordinator 2026-11-25) — decisions
Gate: story_bible `world_rules.take_chaining_v1`. If the flag is missing or false, `_chain_on()` is False: no manifest re-read, no refresh, and the waves are byte-for-byte as before. Test: `tests/test_s1_chaining.py::test_flag_off_never_waits_or_refreshes`.
- **Wait.** `pick()` holds a shot whose `chain_dependencies()` predecessor is in this run and is not yet settled. Unchained shots stay in the same parallel wave.
- **Release.** A chained shot goes when its predecessor is PASS, FLAGGED or CAPPED (attempt budget used up), or when the predecessor is not in this run. With no accepted predecessor take, `refresh()` strips the chain sentence and ref, so the shot is sent unchained, as in S3 §5.
- **Refresh before budgeting.** `build()` calls `take_chaining.refresh(muse)` only when a picked video is chained. It is called with no extractor or duration_probe arguments, so the S3 defaults apply. MANIFEST_CHANGED or an exception gets one more try. A second error stops the run with STOP_CHAIN_REFRESH and sends nothing. Each call is logged to `_autopilot/<run>/chain.jsonl`.
- **No ref after a PASS predecessor** (no accepted take seen, frame extraction failed): the shot is FLAGGED `CHAIN_REF_NOT_APPLIED: <prev>`. It is never sent without the ref its prompt was planned around. The run then re-picks: an empty build with no stop now means `continue`, which only this path can produce.
- **Codex ap_chain F1 (Medium, fixed).** After refresh, the guard reads the chain block in the manifest itself, not only `refresh()["waiting"]`. A shot that is still CHAIN with no `applied` ref after its predecessor PASSed (for example `skipped_take_sent`, or a missing block) is flagged. A refresh demotion to NONE is S3's own decision, so the shot is sent. Review: D:/film-work/_codex/s1/ap_chain_out.md.
