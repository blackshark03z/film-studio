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
