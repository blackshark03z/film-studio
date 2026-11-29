# Speed levers — ranked (speed lane, 2026-11-29)

Goal: ≤ 10 wall min per film min end to end (`SHIP_STOP_LINE.md`) at unchanged quality. Measured today: 84–125
(s3 without the usage-limit/overnight gaps: 153.9). Evidence: `projects/farmer25_{ap1,s2,s3}` timings,
`films/farmer25_*/_autopilot/*` state, producer `jobs/*/timings.jsonl`. Projection tool: `tools/speed_stack_sim.py`.

Short verdict: **no speed lever alone reaches 10.** Fixing the speed levers brings s3-shaped work from ~91 (model) to ~20.
Reaching ≤ 10 also needs WP D1 (≤ 15 generations per film min). The largest single items are not render speed:
- re-audits after a mid-run manifest rewrite: 15.0 / film min on s3.
- agent turns between autopilot rounds: 10.6–12.2 / film min.
- live-account quota: s3 rendered on one account.

Follow-up measurements (§1): QC overlapping the next wave's render hides only **0.9–3.1** more per film min (the
overlap code already ran in s2/s3). The first assemble is cold because a new project has an empty normalise cache;
on the s3 copy it was further slowed by an exposure-probe hang (fixed here). Ranked table by saving / risk: §2.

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
- **Where qc_audit eval time goes (cProfile, 5 candidates of S005/S014 on the s3 copy, 1 worker):** 104.9 s of
  evaluation, of which **42.6 s are `cv2.VideoCapture.set` seeks** in `face_identity.real_frames` (face gate, wardrobe)
  and `take_drift.read_frames`. Each seek re-decodes from the previous keyframe. Per candidate the face gate makes an
  eval 14–53 s. Seek reads equal forward-decode frames on Muse takes: **164 clips, 3280 POS_FRAMES + 3280 POS_MSEC
  reads, 0 mismatches** (`C:/Temp/speedlane/seekeq_all.out`; t_seq 199 s vs t_seek 1410 s for the same frames).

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

### QC of wave n overlapping render of wave n+1 (measured, read-only on `timings.jsonl`)

Method (`qcover.py` in scratch): QC rows = `qc_audit`, `intake_qc`, `lane_qc_async`, `lane_qc_full`, `lane_qc_drain`;
render = `lane_producer`; account wait = `lane_wait`/`lane_acquire`/`lane_reprobe`. Exclusive QC = union of QC
intervals minus union of render intervals.

| Wall min (per film min) | ap1 (3.50) | s2 (3.57) | s3 (4.22) |
|---|---|---|---|
| Exclusive QC, total | 19.8 (5.67) | 33.5 (9.37) | 134.7 (31.92) |
| qc_async in the run | OFF | ON | ON |
| Per-wave QC hideable now (no account wait in the gap) | 3.2 (**0.92**) | 11.1 (**3.11**) | 5.9 (**1.40**) |
| Per-wave QC hideable if accounts never wait | 3.5 (1.01) | 11.8 (3.29) | 56.5 (13.39) — 50.6 min sat in account waits |
| Last-wave tail (cannot overlap) | 7.5 | 3.2 | 11.8 |
| Full audits, exclusive | 8.8 (2.51) | 18.6, of it one 17.8-min run (likely a re-audit, unverified) | 66.4, of it the 28.2 + 35.1-min re-audits (#2) |
| Irreducible (tail + full audits without re-audits) | 4.66 | 1.12 | 3.53 |

- **Answer: 0.9–3.1 wall min per film min** of exclusive QC disappears with overlap on today's runs. The sim's
  post-overlap QC (2.91) sits inside the measured irreducible range (1.1–4.7).
- The overlap code already exists and ran in s2/s3 (`lane_runner.py:245`, plan key `qc_async`). The large s3 figure
  (13.4) is QC that was exclusive only because the single live account was waiting; it becomes hidden by itself once
  ≥ 4 accounts render (#4), with no new code.
- Most of what stays visible is a redo dependency: wave n+1 needs wave n's verdict. Only faster QC shrinks it
  (seq_decode #6, QC parallel #8).

### Assemble: why the first assemble is cold (measured on the s3 copy, `assemble_fast_v1` ON)

`python asmbench.py` → `cli.main(['assemble', s3copy, '--output', out, '--allow-missing'])`, 65 clips (4 shots have
no clip), master 253.23 s = 4.22 film min, 6 normalise workers, 12 logical CPUs.

| Run | Wall | / film min | normalise | loudness + mux | other stages |
|---|---|---|---|---|---|
| Cold (empty `_build_master/normalized_clips`) | 1035.7 s | **4.09** | 939.3 s (63 probe, 2 fallback, 45 relifted) | 46.2 s | ~47 s |
| Cold after the probe fix (063663e7, fresh `asm2/` cache) | 526.5 s | **2.08** | 403.8 s (65 probe, 0 fallback, 45 relifted) | 61.3 s | ~61 s |
| Warm, same cut (65/65 cache hits) | 72.4 s | **0.29** | 0.5 s | 45.6 s | ~26 s |

- **The cold run was dominated by a defect, not by normalise cost.** S016 and S050 (the clips with looped-PNG
  tag/card overlays) took 611 s each: the exposure probe (`_probe_norm_luma`) hung until its 600 s timeout, then
  fell back to encode → measure → relift. Reproduced: the probe graph with two sinks (trimmed `[lumav]` + full
  `[aout]`) hung in **2 of 12** runs at 6 in parallel and never alone (8/8 at ~2 s). With audio routed to an in-graph
  `anullsink` (one sink) it hung in **0 of 24** parallel runs, with identical YAVG (91.6 / 63.9). In a real film every
  clip with a character tag or card can hit it.
- **Fixed here** (flag-ON path only): one-sink probe, `-nostdin`, timeout `max(60, 15 × clip_dur)` instead of 600 s.
  A timeout already routes to the flag-OFF relift rule, so the fix changes speed, not the decided lift.
- Cold after the fix, measured: **526.5 s = 2.08 / film min** (projection was ~1.66; loudness/mux 61 s vs 46 s points
  at host load). Per clip, the decided Y and relift are identical to the first cold run on all 65 clips (S016/S050
  now relift from the probe instead of the fallback, same Y).
- **Why a fresh run is cold:** (1) the cache lives under `<master parent>/_build_<stem>/normalized_clips`, empty in a
  new project; (2) the key holds the per-scene colour median (`scene_color_key` = chapter, location, day/night), so a
  changed take re-normalises its whole scene. s3 has 6 colour groups (22, 17, 11, 10, 5, 4 shots): **15 clips on
  average** per changed take (Σ size² / n), ≈ 3 worker rounds × 27 s median + 72 s floor ≈ **0.6 / film min**; worst
  case the 22-shot scene; (3) loudness/mux (~46 s) and the final encode are never cached: the 0.29 floor.
- **All real assembles ran with `assemble_fast_v1` OFF** (no `world_rules` key in ap1/s2/s3): ap1 12.3 and 12.0 min,
  s2 13.1, s3 24.9 and 14.9 (+ one EXIT_1). s3's assemble bucket is 9.4 / film min. Later assembles in the same project
  already reuse the cache (default master path `MASTER_OUTPUT/final_master_1080p.mp4`, `cli.py:3008`).
- **Warm by default** for the first assemble needs each scene normalised once its takes are kept, during render: a
  trigger in the lane/autopilot (**WP S**) calling the existing normalise path. Not built here.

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
| 1 | **WP D1: ≤ 15 gens / film min** (merge beats, fewer redos on dialogue:two/ots) | video 15.4 → 6.1 with 4 accounts; stills and QC scale too. Sim row "+ WP D1": 19.6 → 10.3 | Owner-judged probe set; D3 reviewer calibration | C (plan §2, s3 38.6) + M (redo table) | `lane_plan`/compile → **WP D** | L |
| 2 | **No mid-run re-audit**: a requeue/chain rewrite must not change the QC-read fields (`first_frame_path`, `blocking`) of shots whose takes did not change; or the QC key should hash the referenced file content instead of the path | (1684.66 + 2102.5) s / 60 / 4.22 = **15.0** on s3; sim 25.4 → 9.7 QC | None if the bytes the gates read are unchanged; guard = a unit test that a rewrite leaves the key unchanged | **M** | manifest writer on requeue → **WP S**; key change done here: `STUDIO_QC_KEY_CONTENT_V1=1` (`cli.py` `_qc_key_shot`, default OFF, 10 tests; s3copy path move: OFF 5 evals 87.0 s → ON 0 evals 1.7 s, same verdicts). **Upper bound**: the s3 rewrite may also have changed `blocking`, which stays in the key; only a pure path/byte-identical move is saved. Codex r1: 0 High, 3 Medium, all fixed (5058f41e) | M (key: S, done) |
| 3 | **Autopilot in-run approval** (approve/requeue inside the round, no agent turn) | agent turns 42.8 / 37.8 min → **12.2 / 10.6**; sim 11.4 → 0.5 | Same approval rules; signed rows as today (`_promote` ~1102) | **M** | `lane_autopilot.py` → **WP S** | M |
| 4 | **Live accounts 1 → 4** (quota hygiene, PARK/ERROR recovery) | sim 90.8 → 56.7 (video 22.3 → 8.7, stills 27.8 → 7.2) | none (same renders) | **M** (s3 single account) | broker/lease → **WP S** + Owner accounts | S–M |
| 5 | **QC overlap**: QC of wave n while wave n+1 renders; final audit reuses the cache | **measured 0.9–3.1** still hideable on ap1/s2/s3 (§1); s3's other 13.4 hides by itself once ≥ 4 accounts render; sim QC 9.7 → 2.9 = qc_async (already ON in s2/s3) + accounts | byte-identical verdicts (same evaluate call) | **M** (§1 overlap table) | `qc_async` exists (`lane_runner.py:245`); default it ON + `qc_full_audit=false` base plan → **WP S** | S |
| 6 | **seq_decode_v1: forward decode instead of per-sample seeks in the take gates** (`STUDIO_SEQ_DECODE_V1=1`, merged here OFF) | QC eval wall **−34.7 % / −36.3 %** in two back-to-back OFF→ON pairs (87.9 → 57.4 s, 80.4 → 51.2 s, 5 candidates; one unpaired ON run 74.3 s); the readers alone 24.2 → 2.8 s; sim qc_eval 15 → 9.8 s: today's stack 90.8 → 82.0 (**8.9**); after re-audit fix 30.0 → 26.6 (3.4); in the final D1 stack 10.51 → 10.30 (0.2, QC mostly hidden by overlap) — its real value there is keeping QC (14–53 s/eval with the face gate) from becoming the backlog | **none by construction**: same frames (164-clip corpus 0 mismatches), same verdict JSON on 5 candidates incl. a FACE_IDENTITY_DRIFT reject; any undecodable sample, or a frame whose pts is off the CFR grid by > 0.25 frame, falls back to the seek loop | **M** | `studio_face/seq_frames.py`, `face_identity.py`, `take_drift.py` (**mine**, done) ; turning it on = env in the lane runner → **WP S** | S (done) |
| 7a | **`assemble_fast_v1` ON + probe-hang fix** (fix done here, 063663e7) | real assembles ran OFF: s3 9.4 / film min over 2 assembles (24.9 + 14.9 min). ON: cold 4.09 with the hang, **2.08 measured after the fix**; later assembles in the same project 0.29 (same cut) / ~0.6 (one take changed) → s3 ≈ 2.08 + 0.6 ≈ 2.7: **~6.7** on s3; ~4.2 on ap1 (2 assembles, 24.3 min = 6.9 / film min), ~1.6 on s2 (1 assemble, 3.7) | ON is not byte-equal to OFF: lift decided on the filter-graph probe (within tol/2 of the encoded mean, test), OFF relift rule as fallback; S1 golden for OFF | **M** (s3 copy) + C (S1) | `master_assembler.py` (not P/S/D); turning ON = `world_rules.assemble_fast_v1` in the story bible (project/operator) | S |
| 7b | **Pre-warm per scene during render** (normalise a colour group once its takes are kept) | first assemble 2.08 → 0.3–0.6: **~1.5–1.8** | same cache key as 7a: a changed take re-normalises its scene | E (from the measured cold/warm/partial) | trigger in lane/autopilot → **WP S** | M |
| 8 | **QC parallel** (`qc_parallel_v1`, merged OFF, 4 High open) | −40 % QC wall (S2) → sim 2.9 → 0.65 | golden `qc_parallel_off_report.json` | C | `cli.py` QC → S2 follow-up | M |
| 9 | **8 live accounts** (the 48-slot lever, quota-bound) | after D1: 10.3 → 8.1 | none | E (needs 8 accounts with quota) | Owner accounts + broker → **WP S** | – |
| 10 | **Upload settle: poll instead of blind sleep** | ~40 s of a 184–270 s 6-batch; if halved, ~20 s × waves: ~1.0 / film min at 4 accounts | upload must still be complete before send; needs real sends | M (phase medians) / E saving | `headless_muse_client.py:48-55,833` (mine; real-send test needed) | M |
| 11 | **Stills overlap** (wave n+1 stills while wave n renders) | ≈ 0 when account-bound (stills share video accounts; the sim moves capacity, it does not remove it); saves only on the redo-latency tail | none | M (sim) | lane scheduler → **WP S** | S |
| 12 | **Coverage: one 10 s render feeds 2 shots** | used window 3.9–4.4 s of 10 s; up to −40 % gens on silent MS/wide pairs | cut point must be clean; Owner-judged probes; HARD_CUT gate | E | shot design → **WP D** | M |
| 13 | **GPU ASR** | ASR ~0.6 s of 3.1–4.5 s per clip; < 0.2 / film min | none | M | cuBLAS 12 / cuDNN 9 not loadable on the GTX 1650 host | S |
| 14 | **Codex image_gen stills next to Muse** | adds still capacity outside Muse quota; matters only while stills are account-bound (s3: 27.8 on 1 account) | look must match Muse stills; Owner-judged | E | `tools/codex_stills.py` (exists) | S |
| 15 | **Per-job overhead** (spec/acquire/prepare/intake) | lane_spec 6–25 s with exit-1 retries, acquire 2–6 s, intake 2–8 s per batch: ~0.5 / film min | none | M | lane runner → **WP S** | S |
| 16 | **Time-of-day scheduling** | not separable from concurrency in the data | – | M | – | – |

### Ranked by saving / quality risk (remaining levers)

Risk to quality: **1** = none by construction (same renders, same frames or same verdict) · **2** = output or decision
path changes, guarded by tests/goldens · **3** = changes what is generated or judged; Owner-judged probes needed ·
**4** = high (none listed). Saving = wall min per film min from the §2 row, measured against today's stack unless a
final-stack figure is given; savings are not additive (see §3 for the cumulative stack). **D1** = only pays (or only
matters) after WP D1; **Acc** = needs more live accounts with quota.

| Rank | Lever | Saving | Risk | Saving / risk | D1 | Acc | Gate before it counts | Owner |
|---|---|---|---|---|---|---|---|---|
| 1 | #4 live accounts 1 → 4 | 34.1 | 1 | **34.1** | – | **yes** | Owner accounts, quota hygiene | WP S + Owner |
| 2 | #2 no mid-run re-audit (key flag) | ≤ 15.0 (upper bound) | 1 | **15.0** | – | – | WP S stops rewriting `blocking` (Codex r1 done, fixes 5058f41e) | done here (OFF) + WP S |
| 3 | #6 seq_decode_v1 | 8.9 today / 0.2 in the final stack | 1 | **8.9** | – | – | env ON in lane runs | done here (OFF) + WP S |
| 4 | #3 autopilot in-run approval | 10.9 (measured 10.6–12.2) | 2 | **5.5** | – | – | same approval rules, signed rows | WP S |
| 5 | #7a assemble_fast ON + probe-hang fix | ~6.7 s3, ~4.2 ap1, ~1.6 s2 | 2 | **3.4** | – | – | Codex r1: 0 findings; flag ON per project | done here + project flag |
| 6 | #1 WP D1 ≤ 15 gens / film min | 9.3 (19.6 → 10.3) | 3 | **3.1** | is D1 | – | Owner-judged probe set | WP D |
| 7 | #9 live accounts 4 → 8 | 2.2 (after D1) | 1 | **2.2** | **yes** | **yes** | 8 accounts with quota | Owner + WP S |
| 8 | #5 QC overlap (rest of it) | 0.9–3.1 measured (the 13.4 on s3 comes with #4) | 1 | **~2.0** | – | for the s3 ceiling | default `qc_async` ON in the base plan | WP S |
| 9 | #7b pre-warm assemble per scene | 1.5–1.8 | 1 | **~1.6** | – | – | needs 7a ON | WP S |
| 10 | #8 QC parallel | 2.26 (0.3 after D1) | 3 | **0.75** | – | – | 4 Codex Highs + ffprobe `0xC0000142` false rejects | S2 follow-up |
| 11 | #12 coverage (one render, 2 shots) | ≤ ~2 (E: −40 % gens on silent MS/wide pairs) | 3 | **≤ 0.7** | overlaps D1 | – | HARD_CUT gate, Owner probes | WP D |
| 12 | #10 upload settle poll | ~1.0 | 2 | **0.5** | – | – | real-send test | mine |
| 13 | #15 per-job overhead | ~0.5 | 1 | **0.5** | – | – | – | WP S |
| 14 | #13 GPU ASR | < 0.2 | 1 | **< 0.2** | – | – | blocked: GTX 1650 cannot load cuBLAS 12 / cuDNN 9 | – |
| 15 | #14 Codex stills | ≈ 0 once stills overlap (stills 0.56 in the stack) | 3 | **≈ 0** | – | substitutes for accounts | Owner look match | mine (tool exists) |
| 16 | #11 stills overlap | ≈ 0 when account-bound | 1 | **≈ 0** | – | – | – | WP S |
| 17 | #16 time of day | not separable | – | – | – | – | – | – |

Reading it: the top three need no new quality judgement and two of them are already coded here behind flags;
the ≤ 10 line still needs rank 6 (D1) and, at sample length, rank 7 (8 accounts).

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
| + QC overlap | 7.22 | 8.71 | 2.91 | 1.45 | 0.50 | 23.29 | needed |
| + QC parallel | 7.22 | 8.71 | 0.65 | 1.45 | 0.50 | 21.02 | optional |
| + stills overlap | 0.56 | 15.37 | 0.65 | 1.45 | 0.50 | 21.02 | optional (≈ 0 here) |
| + warm assemble | 0.56 | 15.37 | 0.65 | 0.30 | 0.50 | 19.87 | needed |
| + seq_decode_v1 (QC eval −34.7 %, done here, OFF) | 0.56 | 15.34 | 0.42 | 0.30 | 0.50 | 19.62 | optional here; needed if QC is the backlog |
| + WP D1 (15 gens, redo depth 2) | 0.56 | 6.10 | 0.35 | 0.30 | 0.50 | **10.30** | needed |
| + 8 live accounts | 0.56 | 3.86 | 0.35 | 0.30 | 0.50 | **8.07** | needed at 4.2 film min |

Preprod (2.0, WP P) and lane (0.5) are included in every total.

The assemble column uses S1's 1.45 (fast path, cold, on s2). The real s3 runs assembled with the flag OFF, twice:
9.4 / film min. So the "today" rows understate s3 by ~8, and lever #7a's saving does not show in this stack; the
"+ warm assemble" row (0.30) assumes 7a + 7b.

At 10 film min (`--film-min 10`), the D1 row reaches **9.67** with 4 accounts, because the redo latency is amortised.
At sample length (4.2 film min), it needs 8 live accounts.

**Two stacks, as the brief asked:**

| Stack | 4 accounts | 8 accounts |
|---|---|---|
| Without WP D (38.6 gens, all speed levers on) | 19.62 (10 film min: 18.68) | 12.91 (10 film min: 11.41) |
| With D1 (15 gens) | 10.30 (10 film min: 9.67) | 8.07 (10 film min: 6.86) |

The line is reachable only with D1, plus either a longer film or 8 live accounts.

## 4. Handoff

**Decisions and why**
- Most of the gap to 10 is not render speed: re-audits (15.0), agent turns between rounds (10.6–12.2), quota on one
  live account, and gens per film min. Those levers sit in WP S/D files, so they are written up and routed here, not coded.
- Lever proven in code here: **seq_decode_v1** (#6). It is outside P/S/D (`studio_face`), measured, and cannot change
  a verdict by construction (same frames, else the seek path). Default OFF; turning it on is one env var
  (`STUDIO_SEQ_DECODE_V1=1`) in the lane runner (WP S) or the operator shell.
- The projection is a tool, not a claim: `tools/speed_stack_sim.py` with measured inputs, so WP S/D can re-run it with
  their numbers. Model bias kept on purpose (Codex r1 Medium, not fixed): with QC overlap OFF an eval is counted in both
  the redo latency and the QC stage; this only overstates the "today" rows.
- Second lever in code: **qc_key_content_v1** (#2). The QC key replaces absolute paths to existing files with
  basename + sha256, so a manifest rewrite that only moves first frames / refs to byte-identical files keeps the cached
  verdict. After Codex r1 only reference fields are rewritten (`first_frame_path`, `extra_refs`, `ref`, `anchors`,
  `profile_anchors`, `keyframe` and their subtrees); a path-looking string elsewhere (e.g. `prompt`, which a gate reads
  words from) keeps its full string. Basename stays in the key because KEYFRAME_DEFECT lines print it; missing or
  unreadable files and relative paths keep the path string. The 15.0 saving is an upper bound (see §1). Default OFF.
- Advisor-directed limits: the job-local manifest diff is not cited as evidence; s3copy is not a golden for a full audit.
- QC overlap was measured, not coded: the overlap (`qc_async`) already exists and ran in s2/s3; what stays visible is
  mostly the next wave waiting for this wave's verdict, so the remaining work is a WP S default (`qc_async` ON).
- Third change in code: the **assemble_fast_v1 probe-hang fix** (063663e7). Found while measuring the warm path; it is
  in `master_assembler.py` (not P/S/D), touches only the flag-ON path, and a probe timeout already falls back to the
  flag-OFF relift rule, so it cannot change a decided lift. Codex r1: 0 findings.
- Warm-by-default for the first assemble needs a lane/autopilot trigger (WP S); not built here. No third benchmark
  run with one changed take: the partial-warm figure (~0.6) is computed from the measured cold/warm/per-clip numbers.

**Files and commits** (branch `claude/speed-lane-c8ad7b`, not pushed, not merged)
- 53f7eaa5 — this doc, `tools/speed_stack_sim.py`, `tests/test_speed_stack_sim.py`.
- c30ee625 — `src/studio_face/seq_frames.py`, flag branches in `face_identity.real_frames` and `take_drift.read_frames`,
  `src/muse_studio/tests/test_seq_decode_v1.py`.
- 12d9c629 — Codex r1 fixes: seek fallback on a mid-stream decode failure, lazy `iter_at`, pristine duplicate frames,
  one-shot `times` iterator, `step_s > 0` guard; sim QC-overlap arithmetic and `film_min > 0`.
- 7e2d9be8 — lever #6 measured, stack and this handoff; sim row "+ seq_decode_v1".
- 3a8b7bea — Codex r2 fixes: pts-on-grid guard (`seq_frames._on_grid`, 0.0 ms drift measured on 6 Muse takes),
  `take_drift` plan consumes `times` exactly like the seek loop, sim float-noise wave and single-eval QC.
- 77ebe8a6 — lever #6 re-measured after the r2 fixes.
- 934e4623 — lever #2 flag: `QC_KEY_CONTENT_ENV`, `_qc_file_sha`, `_qc_key_shot`, branch in `_qc_cache_key`
  (`src/muse_studio/cli.py`), `src/muse_studio/tests/test_qc_key_content_v1.py`. Codex r1: 3 Medium, fixed in 5058f41e.
- 5a1a7bc7 — lever #2 measured, handoff SHAs, Codex-unreviewed note.
- 063663e7 — assemble_fast_v1 probe: one sink (`[aout]anullsink`), `-nostdin`, timeout `max(60, 15 × clip_dur)`
  (`master_assembler._probe_norm_luma`), test `test_probe_luma_single_sink_scaled_timeout_and_timeout_is_none`.
  Codex r1: 0 findings.
- 5058f41e — Codex r1 fixes for the key flag: reference-field scope (`_QC_REF_KEYS`), no sha memo, `OSError` from
  `is_file()` kept as string; 4 new tests.
- The commit carrying this handoff update (see `git log -1`): §1 QC-overlap and assemble tables, §2 rows #5/#7a/#7b
  and the ranked table, §3 assemble note.

**Tests**
- `python -m pytest -q src/muse_studio/tests/test_face_identity_gate.py src/muse_studio/tests/test_take_drift_gate_v1.py src/muse_studio/tests/test_take_drift_take_v1.py src/muse_studio/tests/test_seq_decode_v1.py tests/test_speed_stack_sim.py`
  → `145 passed in 187.67s` (after 12d9c629); `151 passed in 70.95s` (after 3a8b7bea, 28 of them in the two new test files).
- `python -m pytest -q src/muse_studio/tests/test_qc_key_content_v1.py src/muse_studio/tests/test_take_drift_take_v1.py`
  → `54 passed in 34.70s` (after 934e4623).
- `python -m pytest -q src/muse_studio/tests/test_qc_key_content_v1.py src/muse_studio/tests/test_take_drift_take_v1.py tests/test_gap_g4_take_qc.py`
  → `101 passed in 43.08s` (after the Codex r1 fixes).
- `python -m pytest -q src/muse_studio/tests/test_assemble_fast.py` → `18 passed in 188.54s` (after 063663e7).

**Experiments** (scratch only, `C:/Temp/speedlane/`, copy of farmer25_s3 at `s3copy`, no Muse sends)
- Seek vs forward decode, full corpus: `seekeq_all.out` → `clips 164 pos_frames reads 3280 mismatch {'pos_frames': 0,
  'msec_round': 0, 'msec_int': 0} ... t_seq 199.1 t_seek 1409.8`.
- qc-audit `--full --shots S005,S014`, 1 worker, flag OFF then ON (`gold_off.out`, `gold_on.out`):
  `EVALS 5 EVAL_S 87.9` → `EVALS 5 EVAL_S 57.4` (−34.7 %); `gold_off.json` vs `gold_on.json`: 5/5 `_qc_evaluate`
  results byte-identical, including one `DEFECT_FACE_IDENTITY_DRIFT` reject.
- After the Codex r2 fixes (3a8b7bea): ON alone `EVAL_S 74.3` (unpaired, load unknown); then a back-to-back pair
  `gold_off3.out` / `gold_on3.out`: `EVAL_S 80.4` → `EVAL_S 51.2` (−36.3 %). All three ON results and `gold_off3`
  are 5/5 identical to `gold_off.json`. The two readers alone over the 5 clips, alternating twice: 24.05 / 24.32 s OFF,
  2.85 / 2.69 s ON; pts drift 0.0 ms on every frame, so no fallback ran. The sim keeps −34.7 % (lower paired figure).
- Key flag (#2), `qc-audit --shots S005,S014` without `--full`, 1 worker (`kb_fill.out`, `kb_moved.out`): caches filled
  for OFF and ON (`EVALS 0` OFF, `EVALS 5` ON fill); then the 4 ref paths of S005/S014 rewritten to byte-identical
  copies in `refs_moved/` (`rewrite_refs.py`): OFF `WALL 87.0 EVALS 5`, ON `WALL 1.7 EVALS 0`; both PASS/PASS on the
  same clips. Manifest restored from `manifest_before_keybench.json` afterwards.
- Key flag false-reuse check (by hand, Codex unavailable): the engine reads ref files only by path and prints only the
  basename; face anchors are resolved and sha-hashed when the record is built (`cli.py:1506`), not at eval time; no
  gate reads a sibling of a ref at eval time (grep of `film_qc_engine.py`, `studio_face/*.py`).
- QC overlap: `python qcover.py` (scratch) over `projects/farmer25_{ap1,s2,s3}/timings.jsonl`, read-only; table in §1.
- Assemble on `s3copy` (`story_bible.json` `world_rules.assemble_fast_v1=true`, full `qc_audit_report.json` copied
  from the real project, `--allow-missing`; real project untouched — `find projects/farmer25_s3 -newer` empty):
  `asm_cold.log` `RC 0 WALL 1035.7`, `asm_warm.log` `RC 0 WALL 72.4`; per-clip `how` probe 63 / fallback 2 (S016,
  S050 at 611 s each, `y_probe` None) cold, hit 65 warm.
- Probe hang repro (S016/S050 graphs from the cache sidecars): alone 8/8 at ~2 s; 6 in parallel, two sinks
  `HANG` 2 of 12; one sink (`anullsink`) 0 of 24, YAVG 91.6 / 63.9 in every run (same as two sinks).
- Cold re-run after 063663e7 on a fresh cache (`asm2/`, `asm_cold2.log`): `RC 0 WALL 526.5`; 65 probe, 0 fallback,
  0 `y_probe` None, slowest clip 91.8 s; decided Y and relift equal to `asm_cold.log` on 65/65 clips.
- Quality guard: no rendered or kept content changes (same frames, same verdict JSON), so no take reviewer run was needed.

**Codex (gpt-6.2-astra high)**
- r1 on c30ee625 + sim: `VERDICT: 1 High 4 Medium 4 Low` — High (mid-stream grab failure drops samples) and all but one
  Medium fixed in 12d9c629.
- r2 on 12d9c629: `VERDICT: 3 High 1 Medium 3 Low`. Fixed in the final commit: High non-CFR pts (forward index ≠ seek
  frame; now guarded by pts, fallback to seek), High float noise adds a wave, High one eval split across workers,
  Medium `list(times)` read past the seek stop, Low test spied the wrong function, Low NaN `film_min`. Not fixed:
  Low `step_s=0` loops forever — the unchanged OFF path does the same (no caller passes 0). Round cap (2) reached;
  the fixes were not re-reviewed by Codex — tests + the re-measured gold run below are the check.
- Lever #2 (934e4623): review attempted, `CODEX_FAILED rc=1` — "Your workspace is out of credits". Coordinator told;
  **unreviewed by Codex**. Re-run when the coordinator reports Codex is back (prompt: scratch `codex_k1.md`).
- 063663e7 (probe-hang fix): not sent, credits still out; review it in the same round as 934e4623.
- **r1 on 934e4623 + 063663e7** (credits back; prompt scratch `codex_r1.md`, out `C:/Temp/speedlane/codex_r1_out.md`):
  `VERDICT: 0 High 3 Medium 0 Low`, all on 934e4623; 063663e7 0 findings. Stop rule (no High in scope) → no r2.
  Fixed in 5058f41e, each with a test in `test_qc_key_content_v1.py`:
  - M1 a path-looking `prompt` was content-keyed, so two prompts naming byte-identical files in `plain/` vs `hand/`
    shared a verdict although the hand gate reads the word `hand` → only reference fields are rewritten.
  - M2 the `(path, size, mtime_ns)` sha memo returned a stale digest for a same-size, same-mtime rewrite (reachable
    via pre-built `face_gate` anchors, which `render_fingerprint` does not re-hash) → memo removed, files hashed each
    key build.
  - M3 `Path.is_file()` raising `PermissionError` escaped `_qc_cache_key` and aborted the audit → caught, string kept.
  - After the fixes the s3copy key bench is unchanged: ON on the original manifest `EVALS 0` (old ON cache still
    hits), after the 4-path byte-identical move `WALL 1.7 EVALS 0`, PASS/PASS (`kb2.out`).
**Open items (first is the most urgent)**
1. Turn on `STUDIO_SEQ_DECODE_V1=1` in lane runs and qc-audit (WP S / operator), then watch the first real run's QC
   wall against this doc's per-eval numbers.
2. `STUDIO_QC_KEY_CONTENT_V1=1` is reviewed (r1 + fixes 5058f41e) and can be enabled by WP S / the operator. The WP S
   manifest writer should still stop rewriting `blocking` on unchanged shots — the flag does not cover that.
3. Parallel ffprobe under load returned `0xC0000142` and produced 95 false REJECTs in a full parallel qc-audit on the
   copy: a false-reject risk for `qc_parallel_v1` (#8) — needs a retry or a lower ffprobe concurrency (S2 follow-up).
4. `cli.py:2191` print raises `UnicodeEncodeError` under cp1252 after the report is written; run with
   `PYTHONIOENCODING=utf-8` until fixed.
5. Real runs that set `world_rules.assemble_fast_v1=true` must include 063663e7 (Codex r1: 0 findings); without it a
   cold assemble can burn 600 s per tag/card clip on the probe hang.
6. In-run approval (#3), QC overlap default (#5), per-scene assemble pre-warm (#7b), live accounts (#4, #9) → WP S;
   D1 and coverage (#1, #12) → WP D.

## 5. E1 segmented pipeline (Owner-approved experiment; measure only, ship path unchanged)

Question: does splitting the film into segments (one film-wide bible, then preprod → stills → video per segment) cut
wall per film min, and with how many accounts does it reach ≤ 10? Two variants: **pipelined** (one preprod at a time;
segment n renders while n+1 is in preprod) and **independent** (all segments in preprod at once, then render in
parallel on a shared account pool). Code read-only on main `b40cc826` (WP P owns these files). Tools:
`tools/e1_segment_sim.py` (projection) and `tools/e1_edge_slice.py` (edge test).

### 5.1 Dependency map

| Step | Scope today | Code | Segment-local? |
|---|---|---|---|
| SRT segmentation, chapters | film, code, < 1 s | `preprod.py:212` `segment_srt`, `:392` `assign_chapters` | yes (cheap either way) |
| Bible task (cast, locations, props, must_show, axis) | **film**: lists every segment | `preprod.py:697` `_write_bible_task` | **no** — stays one step, 2.0 min (s4 task 21:42:42 → answer 21:44:42) |
| Chunk tasks (beats) | **already per chapter**, run in parallel | `preprod.py:401` `build_chunks` ("never cross a chapter"); `:732` context = bible + 5 lines before / 3 after | yes, already; wall = longest chunk 1.6–4.4 min |
| merge / finish / code checks | film-order loop, seconds | `preprod_review.py:419` `code_checks` (prev-beat checks) | yes, with the handoff's last beat |
| Lens review | **already per chapter**, waves of 4 | `preprod_review.py:956` `_chapter_view` shows only that chapter's beats | yes, already (and already blind to the previous chapter's last beat) |
| Director | **film**, one serial task: all segments, all beats, all open findings (~90 KB, 111 ops) | `preprod_director.py:1030` `write_director_task` | **the only big serial step**: 12–24 min, 76 % of b2 wall |
| Director ops on beats | merge (adjacent in film order), split, bridge, scene_blocking | `preprod_director.py:463/521/580/707` | yes; a merge cannot cross an edge |
| Director ops on the bible | location_graph, character_state, must_show, prop, location_facts, `_resync_ledger` | `preprod_director.py:618/629/646/666/725/745` | **no**: any bible write moves `_bible_key` (`preprod_review.py:1002`) and `_stale_chapters` (`:1012`) sets aside every chapter's lens answers, also for segments already rendering |
| Film-wide checks | MUST_SHOW_UNSHOWN (any beat), PROP_NO_CUSTODY (first hit), payoff plant-before-payoff, story-fact carriers (whole SRT), prop holder | `code_checks`; `_payoff_findings :603`; `story_fact_findings :697`; `_prop_holder_findings :822` | **no** without a handoff record (§5.3) |

So chunks and lenses are already parallel and the bible must stay whole. E1 in practice = **K directors on 1/K of
the beats each, against a frozen bible**. That is the only time it can save.

### 5.2 Projection (wall min per film min, film level = bible + slowest segment + render + idle/lane/assemble)

Model (`tools/e1_segment_sim.py`):
- Render stack = sim row "+ WP D1" with preprod removed (15 gens/fm, all speed levers, warm assemble).
- T6 always uses the **total** concurrency (283 s at ≥ 4 accounts). Per-segment wave rounding and redo tail are kept.
- Preprod per segment = chunk (4.4 min if the segment > 1.5 fm, else 2.4) + 2 lens rounds + director + other.
  - The 2.4 is an **assumption**: the measured range is 1.6–4.4, and finer chunks would help whole-film too. Holding the chunk
    at 4.4 adds +0.48/fm at 4.2 fm K=4 (8 accounts: 9.7 / 10.4) and +0.20/fm at 10 fm K=10 (4 accounts: 9.4 / 9.7).
  - Lens round: 1.0 min (arm b) or 2.35 min (b2).
  - Other (code, finish, agent turns, rejects): 4.3 min (arm b) or 2.1 min (b2).
  - Director = D × (f + (1−f)·s/4.2), with D = 15 min (arm b) or 24 min (b2).
  - f = 0 means it scales with 1/K (optimistic). f = 0.5 means half fixed; b2's dry-run loop does not shrink with the task.
- Whole-film calibration: 27.7 min (arm b, measured 20.9 + 6.8 bible/chunks) and 37.2 min (b2, measured 38.3).

**Sample length, 4.2 fm.** Cells read arm b (5.0) / b2 (7.5), at f = 0. Values in brackets are at f = 0.5.

| Variant | 3 accounts | 4 accounts | 8 accounts | preprod term |
|---|---|---|---|---|
| Whole film (today's shape) | 15.8 / 18.1 | 14.9 / 17.2 | 12.7 / 14.9 | 6.6 / 8.9 |
| Independent K=2 (chapter edges) | 13.9 / 15.1 (14.8 / 16.5) | 12.9 / 14.1 (13.8 / 15.6) | 10.7 / 11.9 (11.6 / 13.3) | 4.8 / 6.0 |
| Independent K=4 (~1 fm, cuts mid-chapter: s4 has 2 chapters) | 12.5 / 13.1 (13.8 / 15.3) | 11.5 / 12.1 (12.8 / 14.3) | **9.2 / 9.9** (10.6 / 12.0) | 3.4 / 4.1 |
| Pipelined K=2 | 15.5 / 17.5 | 15.3 / 17.4 | 13.9 / 16.3 | – |
| Pipelined K=4 | 16.4 / 19.1 | 17.2 / 19.4 | 16.2 / 18.8 | – |
| Reference: render + rest only (preprod 0) | 9.2 | 8.3 | 6.1 | 0 |
| Reference: plan stack (WP P at 2.0, whole film) | 11.2 | 10.3 | 8.1 | 2.0 |

**Full length, 10 fm.** Bible time assumed 3.4 min. Cells read arm b / b2 at f = 0. Values in brackets are at f = 0.5.

| Variant | 3 accounts | 4 accounts | 8 accounts |
|---|---|---|---|
| Whole film | 13.4 / 15.6 | 12.7 / 14.8 | 9.8 / 12.0 |
| Independent K=5 | 10.5 / 11.0 (10.9 / 11.6) | **9.8** / 10.2 (10.2 / 10.9) | 6.9 / 7.4 (7.3 / 8.1) |
| Independent K=10 | **9.9** / 10.2 (10.5 / 11.1) | **9.2 / 9.5** (**9.8** / 10.4) | 6.4 / 6.6 (7.0 / 7.6) |
| Pipelined K=5 | 13.2 / 14.9 | 13.0 / 14.9 | 12.0 / 14.4 |
| Plan stack (WP P 2.0) | 10.4 | 9.7 | 6.9 |

- **Owner's per-segment average** (each segment on A/K accounts, its wall over its own film minutes):
  - 4.2 fm at 4 accounts: 22–28 (K=2) and 39–50 (K=4).
  - 10 fm, K=10: 76–87.
  - This number is not comparable to the ≤ 10 line. K segments sharing A accounts each run about K× the film rate by
    construction. Only the film-level figure (above) is the ship metric.
- **Startup latency of segment 1** (render can start):
  - Whole film: 27.7–37.2 min.
  - Independent: bible + slowest segment = 14.5–17.2 min (K=4, f=0) and 20.1–26.2 min (f=0.5).
- **Pipelined hides nothing at these sizes.** One segment's preprod at 1.05 fm (chunk + 2 lens rounds + director +
  turns) takes 12.4–15.2 min. That is about equal to the segment's render at 4 accounts (13.1 min), so the pipeline is
  preprod-bound. It also pays the fixed per-run costs (chunk, lens, turns: 8–9 min) K times in series. So it is worse
  than whole-film at 4.2 fm, and only 0–1.7 better at 10 fm.
- **Independent hides nothing either.** It shortens preprod by running directors in parallel; the render itself is
  unchanged. Video, stills and QC capacity are the shared pool: same total gens, the same or one more partial wave.
- **Without D1**, render + rest alone is 19.8 / 17.6 / 10.9 (4.2 fm) and 18.6 / 16.7 / 9.4 (10 fm) at 3 / 4 / 8
  accounts. No segmentation reaches ≤ 10 without D1.

**Owner hypothesis: partly confirmed.**
- Independent segments do make ≤ 10 reachable without WP P hitting its 2.0 preprod target:
  - 10 fm, 4 accounts: yes for the arm-b director shape at K ≥ 5 (9.2–9.8), or for b2 only at K = 10 if the director
    scales about 1/K (9.5). No for b2 with a fixed director share (10.2–10.9). With the chunk held at 4.4, arm b K=10
    f=0.5 is 9.96: marginal.
  - 10 fm, 3 accounts: no. The best cell is 9.9 (arm b, K=10, f=0), which becomes 10.1 with the chunk held. Other cells
    are 10.2–11.6.
  - 4.2 fm sample: only at 8 accounts, K = 4, f = 0. arm b gives 9.2 (9.7 with the chunk held); b2 gives 9.9 (10.4 with
    the chunk held, so no). At 4 accounts the best is 11.5.
- It does **not** lower the account count below the plan's own projection. It is worth what WP P at 2.0 is worth
  (4 accounts at 10 fm, 8 at 4.2), and D1 plus the accounts still decide the line.
- Not modelled: K Opus directors at once raise the burst rate on Claude usage. s4 lost 55.1 min when one Opus
  director hit the 5-hour limit; that alone is 13 / film min at 4.2 fm.

### 5.3 Continuity at segment edges (measured, 0 Muse sends, 0 agents)

Test: `tools/e1_edge_slice.py` on a copy of WP P arm b2's final package (63 beats, 78 shots). The package was sliced
at the CH01 | CH02 edge (B040 | B041), and the main code review ran per slice: `code_checks`, segment and story
rows, `story_fact_findings`.

| | rows | HARD |
|---|---|---|
| whole film | 3 | 1 (PRESENCE_CUT_HIDDEN B032 = b2's open code S1) |
| CH01 slice + CH02 slice | 7 + 7 | 5 + 5 |

Every extra row comes only from the slicing. Nothing was lost:
- **9 HARD MUST_SHOW_UNSHOWN.** The bible has 10 must_show rows, and each slice flags the rows the other slice shows.
- 1 WARN PAYOFF_NO_PLANT on B046: the plant is in CH01, the payoff in CH02.
- 1 WARN MISSING_CARRIER for 'Andre': the name is carried in the other half.

Prop holder (2 tracked props) did not fire across this edge. The prev-beat checks (LOCATION_JUMP,
SOURCE_TIME_REGRESS, DAY_NIGHT_CONTRADICTION) did not fire because this chapter edge is also a scene and location edge.
On a mid-scene cut (K=4) they would go silent, a miss rather than a false alarm.

Not measurable without agents:
- **Lens S1 classes at an edge:** OPENING_STATE_*, PROP_CUSTODY, PROP_STATE_CONTINUITY, arrival/exit. The chapter view
  already hides the previous chapter's last beat, so these are blind at chapter edges today.
- PRESENCE_CUT_HIDDEN over its ±2-shot window.
- Bible-writing director ops in a later segment would make the earlier segments stale (§5.1).

**Handoff record** (written when segment n's preprod is accepted, read-only for n+1):
1. The frozen bible hash. Bible-writing director ops are forbidden in segments, or queued as one delta merged serially
   before the next segment starts.
2. The last beat: beat_id, scene_id, location, time of day, story day, source_start_s, characters_present, screen
   side / axis, framing, and closing state (what the next opening_state must match).
3. Holder and state for each props_ledger id at the edge (`causal_state.resolve`).
4. character_state per character (wardrobe and injury windows).
5. The must_show rows owned by each segment, marked done or pending, so MUST_SHOW_UNSHOWN is scoped.
6. Open plants (plant shown, payoff pending) and the story facts carried so far.
7. The cast of the last 2 shots, for the PRESENCE_CUT_HIDDEN window.
8. Waivers and finding keys that span the edge.

Code this needs (WP P files, not done here):
- Scope MUST_SHOW, payoff and story-fact checks by segment plus handoff.
- Show the handoff's last beat in the lens view and the director task.
- Add a per-segment director task mode.

### 5.4 Smallest proof test and go/no-go

- **Test 1 (done, §5.3).** Edge artefacts are 9 HARD + 2 WARN. All come from 3 film-wide checks, and all can be
  removed by scoping with the handoff record. So continuity is not the blocker; the work is code in WP P files.
- **Test 2 (next; Claude usage only, 0 Muse sends).**
  - Setup: a copy of the s4 pre-round-1 inputs (`D:/film-work/wp_p_arms` seed) with the bible frozen.
  - Run 2 director tasks in parallel on Opus: CH01 beats + findings, and CH02 beats + findings.
  - Measure each wall against the whole-film task (b2 24.0 min, arm b 15 min), with and without the dry-run loop.
  - Join the results and run Test 1's whole-film review.
  - This measures f (the director's fixed share). Every K>1 cell above hinges on it.
  - It needs a per-chapter director task (WP P files), so it runs after WP P merges, or as a scratch harness reading
    main read-only.

**Verdict: NO-GO as a ship-path change now. GO for test 2 once WP P's dry-run fix lands.**
1. Render sets the line, not preprod. Without D1 nothing reaches ≤ 10 at 4 accounts (render + rest = 17.6).
2. At 4 accounts, whole minus independent gives:
   - 4.2 fm, K=2–4: 2.0–5.0 / fm at f=0 and 1.1–2.9 at f=0.5.
   - 10 fm, K=5–10: 2.5–5.4.
   - Almost all of it is the director term. Up to 0.5 / fm comes from the assumed smaller chunk, which whole-film could
     also get.
3. Pipelined is worse than whole-film at the sample size; drop it.
4. Independent needs three things: a frozen bible, scoped film-wide checks plus the handoff record (WP P code), and
   K× burst on Claude usage.
5. A cheaper lever comes first: stop the director's dry-run loop (99 tool calls, 76 % of b2 wall). Bringing b2 to the
   arm-b shape takes 17.2 → 14.9 at 4 accounts; independent K=4 then takes 14.9 → 11.5–12.8.
6. Where E1 is worth building: full-length films (≥ 10 fm), K = chapters. There it is the difference between 12.7 and
   9.2–9.8 at 4 accounts (arm-b shape).
