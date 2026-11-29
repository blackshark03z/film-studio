# Speed levers — ranked (speed lane, 2026-11-29)

Goal: ≤ 10 wall min per film min end to end (`SHIP_STOP_LINE.md`) at unchanged quality. Measured today: 84–125
(s3 without the usage-limit/overnight gaps: 153.9). Evidence: `projects/farmer25_{ap1,s2,s3}` timings,
`films/farmer25_*/_autopilot/*` state, producer `jobs/*/timings.jsonl`. Projection tool: `tools/speed_stack_sim.py`.

Short verdict: **no speed lever alone reaches 10.** Fixing the speed levers brings s3-shaped work from ~91 (model) to ~20.
Reaching ≤ 10 also needs WP D1 (≤ 15 generations per film min). The largest single items are not render speed:
- re-audits after a mid-run manifest rewrite: 15.0 / film min on s3.
- agent turns between autopilot rounds: 10.6–12.2 / film min.
- live-account quota: s3 rendered on one account.

## 1. Where the time went (measured)

### Per-stage facts (ana1/ana3/phases over ap1, s2, s3 producer rows)

| Fact | ap1 | s2 | s3 |
|---|---|---|---|
| Video 6-batch median wall | 235 s | 246 s | 193 s |
| Video 1-batch median wall | 109 s | 113 s | 115 s |
| Mean accounts rendering at once (while busy) | 1.67 of 5 | 2.27 of 6 | 1.0 (one live account) |
| Stills 4-batch median wall | 129 s | 151 s | 134 s |
| Video items sent / film min | 33.7 | 49.9 | 41.5 |
| Stills items sent / film min | 28.6 | 29.1 | 47.6 |
| QC wall per evaluated candidate (qc_audit) | 12.3 s | 17.5 s | 15.2 s |
| ASR device | cpu:int8 | cpu:int8 | cpu:int8 |

- **6-batch wall by concurrency** (all runs): 193 s alone, 207 s with 1–2 others, 283 s with ≥ 3 others (+47 %).
  - The penalty sits in `render_wait`: 113 s alone, 137–168 s at ≥ 3 concurrent. It is server side or local headless
    contention.
  - Upload is ~40 s per 6-batch. It is a blind settle sleep, `min(90, 3 + 4 s/MB)`, in
    `src/muse_studio/core/headless_muse_client.py:48-55,833`.
- **Time of day** is confounded with concurrency: n=6 took 195 s at 0–4 h and 241 s at 20–24 h (UTC+7). It is not a
  lever on its own.
- **Why s3 had one account:** every other account had `weekly_remaining_pct` 0.0, an ERROR state, or was PARKed
  (600 s × 31 on `acc_7e5b5970`). There were 88 acquire WAITs on `acc_af885766`. The 48 nominal slots are therefore
  bounded by live quota, not by code.
- **QC cost:** a raw 10 s take costs 3.1–4.5 s single-threaded (cProfile per clip: ASR ~0.6 s, `detect_hard_cuts`
  ~0.87 s, cv2 retrieve ~0.77 s). qc_audit pays 12–17 s per evaluation. The difference is the face-identity gate, the
  render-fingerprint hashing and strips, and ASR serialised by `_whisper_transcribe_lock`.

### Idle between autopilot rounds, split by cause and owner (gaps > 5 min matched to autopilot events)

| Cause (owner) | ap1 (3.50 film min) | s2 (3.57) | s3 (4.22) |
|---|---|---|---|
| Agent approve/requeue turns (**autopilot in-run approval → WP S**) | 42.8 min = **12.2 / film min** | 37.8 min = **10.6** | most of ~100 min of gaps > 5 min |
| Post-master requeue/redo churn (**P/D**) | 61.8 min = 17.7 | – | in the above |
| STOP_HELD job (**WP S**, `--reconcile-request-held` f6af0fb3) | – | ~74 min = 20.8 | – |
| Muse 503 / breaker open (external, excluded) | – | 163.9 min | – |
| Usage limit / overnight (excluded) | – | – | 905.9 + 444.4 min |
| Short gaps < 5 min | ~22 min = 6.3 | 14.7 min = 4.1 | 26.1 min = 6.2 |

s3 without the two huge gaps, per film min: idle 29.9, QC 31.9, video 30.9, stills 26.7, lane_wait 15.1, assemble 9.4,
overhead 7.8. Total 153.9.

### QC re-audits after a manifest rewrite (s3, measured)

- **23:51:50Z:** whole-project qc_audit, 0 evaluated, 213 reused.
- **00:02Z:** `shots_manifest.json` was rewritten (its mtime). A requeue snapshot `autopilot_state.pre_requeue_20261128T000333Z.json` sits in the same minute.
- **00:06:44Z:** whole-project qc_audit evaluated **147** and reused 66. 213 = 147 + 66, so **zero new takes** were
  involved. The same thing happened at 22:13:45Z: 118 evaluated.
- The two audits took 1684.66 + 2102.5 s = **63.1 min, i.e. 15.0 wall min per film min on s3**. That is half of s3's
  QC bucket.
- **Cause:** the QC cache key hashes the whole QC shot record (`src/muse_studio/cli.py:1378`). The engine reads
  `first_frame_path` and `blocking` (`film_qc_engine.py:282,377,432`). A rewrite that touches these fields on shots
  whose takes did not change invalidates their cached verdicts.
- Whether the rewrite changed those fields' meaning, or only their bytes, cannot be proven after the fact. No
  pre-rewrite canonical manifest was kept. Job-local manifest copies differ on the same 4 fields on all 66 shots,
  which looks like a systematic job-time rewrite, so they are not cited as evidence.

### Redo causes by shot type (WP D evidence; not implemented here)

Waves per shot (ap1_r2 + s2_b1a + s3_b1a2, 160 shots, 503 waves; mean 3.14):

| Shot type | Shots | Waves/shot | Top QC REJECT defects |
|---|---|---|---|
| dialogue:two | 8 | **5.00** | FACE_IDENTITY_DRIFT 11, DIALOGUE_MISMATCH 3, HARD_CUT 2 |
| dialogue:ots | 8 | **4.75** | FACE_IDENTITY_DRIFT 15, DIALOGUE_MISMATCH 7 |
| dialogue:mcu | 13 | 3.62 | DIALOGUE_MISMATCH 6, HARD_CUT 5, INTERNAL_SCENE_CUT 2 |
| silent:ms | 34 | 3.21 | FACE_IDENTITY_DRIFT 37, STRAY_SPEECH 9, CAMERA_DRIFT 3 |
| silent:two | 10 | 3.10 | FACE_IDENTITY_DRIFT 6 |
| silent:mcu | 25 | 3.04 | FACE_IDENTITY_DRIFT 14 |
| dialogue:ms | 7 | 3.00 | INTERNAL_SCENE_CUT 1, HARD_CUT 1, FACE_IDENTITY_DRIFT 1 |
| silent:insert | 7 | 2.71 | TAKE_SIZE_DRIFT 4 |
| silent:wide | 47 | 2.55 | FACE_IDENTITY_DRIFT 13, CAMERA_DRIFT 4, INTERNAL_SCENE_CUT 3 |

- The autopilot `last_defect` on the final state is IDENTITY_DRIFT 24, WRONG_SPEAKER_LIPSYNC 7, PROVIDER_ARTEFACT 4,
  TAKE_SIZE_DRIFT 3. The final reasons include STALE_RENDER 18 and NOT_REGISTERED 6.
- Code QC passes 63–83 % of the candidates it evaluates (ap1 84/99, s2 161/195, s3 134/214). Most redo waves come
  from identity drift, stale renders, requeues and agent rejects, not from code-QC rejects.
- **Identity drift is the single largest redo cause.** Two-shot and OTS dialogue cost about 2× the waves of a wide.

## 2. Ranked levers

Saving is in wall min per film min, on s3-shaped work unless noted. Evidence: **M** = measured here, **C** = cited
(doc or commit), **E** = estimate. Owner: the WP whose files the change needs. "Mine" = outside P/S/D.

| # | Lever | Saving (arithmetic) | Quality risk / guard | Ev. | Files / owner | Effort |
|---|---|---|---|---|---|---|
| 1 | **WP D1: ≤ 15 gens / film min** (merge beats, fewer redos on dialogue:two/ots) | video 15.4 → 6.1 with 4 accounts; stills and QC scale too. Sim row "+ WP D1": 20.1 → 10.8 | Owner-judged probe set; D3 reviewer calibration | C (plan §2, s3 38.6) + M (redo table) | `lane_plan`/compile → **WP D** | L |
| 2 | **No mid-run re-audit**: a requeue/chain rewrite must not change the QC-read fields (`first_frame_path`, `blocking`) of shots whose takes did not change; or the QC key should hash the referenced file content instead of the path | (1684.66 + 2102.5) s / 60 / 4.22 = **15.0** on s3; sim 25.4 → 9.7 QC | None if the bytes the gates read are unchanged; guard = a unit test that a rewrite leaves the key unchanged | **M** | manifest writer on requeue → **WP S**; key change in `cli.py:1378` (mine; needs a key-content test) | M |
| 3 | **Autopilot in-run approval** (approve/requeue inside the round, no agent turn) | agent turns 42.8 / 37.8 min → **12.2 / 10.6**; sim 11.4 → 0.5 | Same approval rules; signed rows as today (`_promote` ~1102) | **M** | `lane_autopilot.py` → **WP S** | M |
| 4 | **Live accounts 1 → 4** (quota hygiene, PARK/ERROR recovery) | sim 90.8 → 56.7 (video 22.3 → 8.7, stills 27.8 → 7.2) | none (same renders) | **M** (s3 single account) | broker/lease → **WP S** + Owner accounts | S–M |
| 5 | **QC overlap**: QC of wave n while wave n+1 renders; final audit reuses the cache | sim QC 9.7 → 1.8 (only the last wave or the backlog stays visible) | byte-identical verdicts (same evaluate call) | C (`lane_qc_async` exists) + E | lane runner `qc_full_audit=false` base plan → **WP S** | S |
| 6 | **Warm assemble** (`assemble_fast_v1`, kept warm as takes are kept) | 1.447 → 0.300 = **1.15** | golden `assemble_fast_off_golden.json` | **C** (S1) | `assemble_fast` (done) + warm trigger in lane → **WP S** | S |
| 7 | **QC parallel** (`qc_parallel_v1`, merged OFF, 4 High open) | −40 % QC wall (S2) → sim 1.8 → 0.9 | golden `qc_parallel_off_report.json` | C | `cli.py` QC → S2 follow-up | M |
| 8 | **8 live accounts** (the 48-slot lever, quota-bound) | after D1: 10.8 → 9.5 | none | E (needs 8 accounts with quota) | Owner accounts + broker → **WP S** | – |
| 9 | **Upload settle: poll instead of blind sleep** | ~40 s of a 184–270 s 6-batch; if halved, ~20 s × waves: ~1.0 / film min at 4 accounts | upload must still be complete before send; needs real sends | M (phase medians) / E saving | `headless_muse_client.py:48-55,833` (mine; real-send test needed) | M |
| 10 | **Stills overlap** (wave n+1 stills while wave n renders) | ≈ 0 when account-bound (stills share video accounts; the sim moves capacity, it does not remove it); saves only on the redo-latency tail | none | M (sim) | lane scheduler → **WP S** | S |
| 11 | **Coverage: one 10 s render feeds 2 shots** | used window 3.9–4.4 s of 10 s; up to −40 % gens on silent MS/wide pairs | cut point must be clean; Owner-judged probes; HARD_CUT gate | E | shot design → **WP D** | M |
| 12 | **GPU ASR** | ASR ~0.6 s of 3.1–4.5 s per clip; < 0.2 / film min | none | M | cuBLAS 12 / cuDNN 9 not loadable on the GTX 1650 host | S |
| 13 | **Codex image_gen stills next to Muse** | adds still capacity outside Muse quota; matters only while stills are account-bound (s3: 27.8 on 1 account) | look must match Muse stills; Owner-judged | E | `tools/codex_stills.py` (exists) | S |
| 14 | **Per-job overhead** (spec/acquire/prepare/intake) | lane_spec 6–25 s with exit-1 retries, acquire 2–6 s, intake 2–8 s per batch: ~0.5 / film min | none | M | lane runner → **WP S** | S |
| 15 | **Time-of-day scheduling** | not separable from concurrency in the data | – | M | – | – |

## 3. Projected stack (`python tools/speed_stack_sim.py --film-min 4.2`)

Video wall = midpoint of `max(cap, lat)` and `cap + lat`, where:
- cap = ceil(gens / (6 × accounts)) × T6, with T6 = 283 s at ≥ 4 accounts (degraded, measured).
- lat = redo depth × (110 s + QC 15 s + intake 8 s).

The redo depth is fixed latency and is amortised over longer films.

| Scenario (cumulative) | stills | video | QC | assemble | idle | total | needed? |
|---|---|---|---|---|---|---|---|
| s3 today: 1 account, 38.6 gens, 265 re-audit evals | 27.78 | 22.29 | 25.42 | 1.45 | 11.40 | **90.84** | (calibration: measured 84–125) |
| + 4 live accounts | 7.22 | 8.71 | 25.42 | 1.45 | 11.40 | 56.70 | needed |
| + in-run approval | 7.22 | 8.71 | 25.42 | 1.45 | 0.50 | 45.80 | needed |
| + no mid-run re-audit | 7.22 | 8.71 | 9.65 | 1.45 | 0.50 | 30.02 | needed |
| + QC overlap | 7.22 | 8.71 | 1.79 | 1.45 | 0.50 | 22.16 | needed |
| + QC parallel | 7.22 | 8.71 | 0.86 | 1.45 | 0.50 | 21.23 | optional |
| + stills overlap | 0.56 | 15.37 | 0.86 | 1.45 | 0.50 | 21.23 | optional (≈ 0 here) |
| + warm assemble | 0.56 | 15.37 | 0.86 | 0.30 | 0.50 | 20.08 | needed |
| + WP D1 (15 gens, redo depth 2) | 0.56 | 6.12 | 0.86 | 0.30 | 0.50 | **10.83** | needed |
| + 8 live accounts | 0.56 | 3.88 | 1.71 | 0.30 | 0.50 | **9.45** | needed at 4.2 film min |

Preprod (2.0, WP P) and lane (0.5) are included in every total.

At 10 film min (`--film-min 10`), the D1 row reaches **9.98** with 4 accounts, because the redo latency is amortised.
At sample length (4.2 film min), it needs 8 live accounts.

**Two stacks, as the brief asked:**

| Stack | 4 accounts | 8 accounts |
|---|---|---|
| Without WP D (38.6 gens, all speed levers on) | 20.08 (10 film min: 19.03) | 14.24 (10 film min: 12.12) |
| With D1 (15 gens) | 10.8 | 9.5 |

The line is reachable only with D1, plus either a longer film or 8 live accounts.

## 4. Handoff

Filled in at the end of the lane: decisions, files, SHAs, tests, experiments, Codex verdict and open items.
