# Pipeline v2 — faster stages, earlier defect catch (2026-11-24)

Source: farmer25 measurements (313 shots) and the P1 2-min pilot (`projects/p1_farmer_demo`, 23 shots, 160 s).
Owner order 2026-11-24: implement this first, then run it on the 2-min demo as benchmark + quality test.

## Measured problems (farmer25)

| Stage | Measured | Cause |
|---|---|---|
| QC audit | 193 min total; one run 43 s → 1464 s; 46 runs refused (lock) | every run re-audits ALL candidates; SessionLock conflict exits instead of waiting |
| Keyframes | 190 min; half was resends (v2 80 min, kz 10, kq 3) | axis/wardrobe defects (L58) found after the wave, not at intake |
| Video job | median 313 s, p90 624 s; 40/96 exit 1; yield ~60 % | ~240 s/job overhead outside Muse render (~70 s) — not broken down yet |
| Disk | 13.9 GB | job input copies 4.2 GB, MP4 x3 2.4 GB, asset PNG copies 2.1 GB, KF 2048 px PNG 1.1 GB, 2 runtime tags 3.3 GB |

## Changes

| # | Change | Expected gain | Owner of work | State |
|---|---|---|---|---|
| V1 | Incremental QC: per-candidate cache (clip sha + shot fields + engine version), lock wait, process pool | QC re-runs ~seconds; no refused runs | executor qc-incremental | merged (main) |
| V2 | Hard links instead of copies for job inputs / verified clips / asset PNGs | disk −6 GB, faster prepare | executor hard-link | merged (main) |
| V3 | Runtime tag retention (keep 2) + LOW_DISK preflight (L59) | disk −1.6 GB, no mid-wave disk failure | merged ede051fa | done |
| V4 | Per-substep timing inside lane_producer/intake (refs upload, send, render wait, download, verify) | find the ~240 s overhead | executor producer-timing (Sonnet) | merged 98b39a26 |
| V5 | KF auto-check at intake: SFace identity vs character ref, person count vs `characters_present`, screen side vs axis plan; fail → resend in the same wave | KF resends move in-wave (no second 80-min wave) | executor kf-intake-check (Opus); reuses SFace/YuNet from `film_pipeline/drama/autoqc.py` | merged (main; check + resend list in intake report; P 1.00 / R 0.70 on farmer25, see `docs/production/KF_INTAKE_CHECK_CALIBRATION.md`); auto-resend merged 2feea66a, runtime `studio-rt-20261124-19`: plan key `kf_resend_max` (default 1), a stills wave whose only attention is KF_CHECK_FAIL is DONE and queues `<wave>_r1` (failed ids, take index +1, correction sentence appended to the prompt); dependents wait for it; still failing after the last round → `kf_unresolved` + timings row UNRESOLVED. Promotion of the passing take stays with the wave `pre` / session |
| V6 | KF at 1280x720 (Muse normalises T0 to 1280x720 anyway) | −0.8 GB, faster upload | with V4 (producer-timing) | merged 98b39a26 |
| V7 | Per-scene overlap: a scene's video jobs start as soon as its KFs pass V5, not after all KFs | wall time ≈ max(KF, video) instead of sum | `lane_runner` already supports per-wave `after` deps; benchmark declares one KF wave + one video wave per scene | in the run spec |
| V8 | Endpoint-frame chaining for consecutive same-location+cast shots (proven 34.7 dB) | fewer KFs, steadier identity | exists only in the drama generate path (`film_pipeline/production/generate.py` end_frame), not in Muse lanes; needs serial order | deferred, not in this benchmark |
| V9 | ASR on all shots (catch speech on silent shots) on GPU (faster-whisper, GTX 1650) | catches unwanted talking; faster | follow-up of qc-incremental (same files); ctranslate2 sees 1 CUDA device | next (V1 merged) |
| V10 | KF layout-reference test: fixed character refs + (A) text only, (B) 2D top-down sketch, (C) 3D grey blockout; sketch never first image | pick the layout route by axis-correct rate | C (3D blockout) wins: kf_check axis 3/4 and identity 3/4 (A 1/4), SFace C 0.61 > B 0.51; 12 KFs in 205 s; projects/p1_farmer_v2/V10_RESULT.md | done, C used for all two-person KFs |
| V11 | Burned-in text (subtitle) OCR check (L66) | — | — | DROPPED by Owner 2026-11-24 ("Bỏ phụ đề không làm nhé") |

## Benchmark protocol (P1 2-min demo)

- New project `projects/p1_farmer_v2`, same frozen inputs as P1 (`story_bible.json`, `beats.json`,
  `shots_manifest.json`, character refs). Production stages run fresh: KF → video → intake/QC → assemble.
- Baseline (P1, `timings.jsonl`, s): lane_spec 304, lane_acquire 120, lane_wait 949, lane_prepare 37,
  lane_producer 2783, lane_intake 1058, lane_run 2128, qc_audit 1497, assemble 966. P1 was the first lane pilot and
  includes debugging, so compare per-job medians as well as totals.
- Measure: wall time per stage and per substep (V4), KF resend count and when found (intake vs later), video yield
  (verified / requested), QC run times (first vs repeat), disk used by the project.
- V10 runs on CH02 (LOC_FAIR_RING, Bryce + Andre, 13 two-person shots): each variant on the same 4 setups; score
  axis-correct, face match (SFace), cast count, time per KF.
- Accounts: m5 acc_aecf92e2, m6 acc_39d43480, m7 acc_af885766 (added 2026-11-24). Stop only on Muse quota-out.

## Quality test

- Technical PASS: QC report, master loudness, sync.
- Product proof: `film-creative-review` of the v2 master against the P1 master (contact sheet per scene, flagged
  takes at full res, dialogue shots checked for lip sync and speaker), verdict lines per shot.
- Owner acceptance: the Owner watches both masters; not claimed by the agent.

## Result

(filled after the run)
