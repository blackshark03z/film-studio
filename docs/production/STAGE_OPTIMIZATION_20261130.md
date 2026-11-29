# Stage optimization study 2026-11-30 — where the wall time goes, per stage, and the path to ≤10 wall min per film min

Status: DRAFT r2 (stage-opt session, not committed), revised after Codex astra rounds 1 and 2 (§10; round 2 was
the last). Design and research only: no code, no sends.
Owner ask (2026-11-30): "Cùng astra tìm cách tối ưu từng khâu đi, không thể lãng phí thời gian như vậy được, tìm
kiếm, nghiên cứu phương pháp tối ưu. Chắc chắn là có". Owner priority (same day, via coordinator): "cứ tối ưu các
khâu khác trước, số lượng tài khoản có thể cân nhắc sau".

Inputs: `SLICE_20261130.md` (the only end-to-end measurement, 38.4 min/fm), slice run files
(`projects/farmer25_slice1/timings.jsonl`, `films/farmer25_slice1/_autopilot/` specs, `qc_audit_report.json`,
`approvals.jsonl`), `SPEED_LEVERS_20261129.md`, `RULE_SCOPE_AUDIT.md` (draft, read only; its R0-R6, GP, OE ids are
referenced, not redone), `OWNER_POLICY.md`, `SHIP_STOP_LINE.md`, s3 assets, code at the lines cited.
Units: **min/fm** = wall minutes per film minute. The slice master is 65.02 s = 1.0837 fm.

## 1. Verdict

Criterion used everywhere (astra r1 #6): a scenario is **robust ≤10** when its HIGH (pessimistic) end is ≤ 10, and
**possible ≤10** when only its LOW (every lever at its best measured value) end is. The benchmark is the ship line:
one fresh farmer sample, script in → master out (`SHIP_STOP_LINE.md:8`), modelled at F = 4.2 fm, with foundation
stills (anchors, plates, prop sheets) drawn fresh.

- **No scenario is robust ≤10 on 2-4 accounts, at F 4.2 or at F 10.** Stage-opt alone (SO1-SO6) takes a fresh
  4.2-fm film from 31.9-35.9 (today's method, 3 accounts) to **14.3-20.0**. Audit R5 is an unmeasured 2.5-4.1
  min/fm (astra r2 #1), so it moves only the LOW end: 12.7-20.0.
- **≤10 is possible (LOW end only) at F 4.2 on 3 accounts with the full stack SO1-SO6 + R5 + R4**, in three
  configs: D (R4 1.77×) 9.47; C (R4 1.5×) + SO5b 9.84; D + SO5b 9.11. Their HIGH ends are 15.3-15.7. C without SO5b
  is 10.17 — just over. On 4 accounts (hypothetical, §5.5) C gives 9.3-16.8. The model is ~9 % fast on the video
  lane (§5.2), worth ~0.9-1.3 min/fm here, so these LOW ends sit **at the line**, not safely under it.
- **A longer film helps:** at F 10 (10-min film) C gives 8.4-13.1 and D 7.7-12.1 on 3 accounts, because foundation
  stills, preprod start and the tail are per-film costs. Possible, not robust.
- **Which WPs are required** (astra r2 #4, drop-one test §5.4): from D + SO5b at 3 accounts (9.11), dropping
  SO1+SO2, SO3, the cooldown cut or R5 goes over 10; dropping SO5, the upload poll, the reprobe, SO6 or SO5b alone
  stays ≤ 10. From C + SO5b (9.84) every single drop goes over 10.
- **Biggest lever: remove the human-paced steps between stages** (SO1 + SO2): 8.8-8.9 at 3 accounts (marginal
  7.8-10.4), the largest under every ordering. Then **send pacing** (SO4, 4.1-5.0), **assemble prewarm** (SO6, 1.5),
  **fewer renders** (SO3 + SO5: 1.3-2.3 min/fm, gens/fm 28.8 → 17.9-22.4). Audit R4 then takes gens/fm to
  11.7-14.8 and saves 2.5-3.7 min/fm. A new small lever from r2: let one Muse wave carry mixed take indices
  (SO5b, 0.6-0.8 on the SO stack; today waves average 3.1-3.4 items of 6).
- More accounts help less than these: 3 → 4 accounts gives ~0.9 on the SO stack (LOW) and nothing at HIGH, while
  the ≥ 4-concurrent slowdown (SPEED_LEVERS:32-36) is unexplained (probe P-CONC). Today only 3 FREE accounts have
  quota (`STATUS.md:68`), so A4 and A7 are hypothetical.
- For 3-5 films/day the binding resource is Muse renders per day, then judge/agent minutes, disk and the Owner's
  master viewing — not render latency (§6a, §6b). Recommended ship line: sustained fm/day at Owner-pass quality, with
  gens/fm ≤ 15 and agent review ≤ 1 min/fm as sub-limits.

## 2. Method

1. Per stage, the slice seconds (SLICE §5) split by the run files (`timings.jsonl`, one line per lane step).
2. Levers from the code, the slice evidence and outside research (§9). Each lever has a counted basis (renders,
   seconds), not a guessed factor.
3. One discrete-event schedule model (§5) turns the levers into min/fm. Integer items, real caps, ready times, a QC
   queue and per-item/per-run/per-scene in-session costs. It is checked window by window against the slice (§5.2).
4. Savings are the model's sequential deltas at F 4.2, plus one-at-a-time marginals ("what if we skip it").
5. Prefer removing work over adding machinery; over-engineering is flagged (§7).

## 3. Per-stage table

Columns: (a) time now, (b) critical path or overlappable, (c) methods, (d) saving at F 4.2, 3 accounts, LOW / HIGH,
sequential step of §5.4 unless noted, (e) quality and shared/branch risk + guard test, (f) effort. "WP" → §8.

| # | Stage | (a) now (slice) | (b) path | (c) methods | (d) saving min/fm | (e) risk, boundary, guard | (f) |
|---|---|---|---|---|---|---|---|
| 0 | Foundation stills (anchors, plates, prop sheets) | not in slice (reused from s3, SLICE:37). s3: 6 anchors, 10 location plates, 7 prop sheets = 23 finals; fresh runs drew 28.6 / 29.1 / 47.6 still items per fm in total (SPEED_LEVERS:28) | critical (keyframes need anchors + plates); per film, **not** reduced by R4 | Judge flagged foundation stills in-run (SO2); keep the barrier. Streaming keyframes per scene once that scene's plate + cast anchors pass: modelled, **≤ 0.4** (accounts are busy anyway) → not proposed (§7). | inside SO2 | Same judge risk as row 3. Model: 30 (LOW) / 60 (HIGH) items per film; turnarounds wait for their anchor (astra r2 #11, `lane_autopilot.py:1446`). | — |
| 1 | Preprod | not in slice; ~4.1 est (`STATUS.md` WP P b5: 4.35 raw); director 831 s vs lens waves 126 s (audit R5) | critical | Audit R5 (OE1/OE2/OE5, lens fold). Scene-streamed preprod: deferred (§7). | 0-1.6 (4.1 → 2.5-4.1), **R5's range, unmeasured** | R5's guards (audit §4.3). Not owned here. | R5 |
| 2 | Stills send / wait | 6 batches 84-112 s (3-4 items); per-account gaps 68-74 s, of which `lane_wait` 35-44 s is the 60 s lease cooldown; stills lane windows 443 + 130 s (`timings.jsonl:100,115`) | capacity-bound: stills and video share the accounts, so streaming removes idle, not stills work | Cooldown (SO4); upload settle poll (SO4). Off-Muse stills (P-IMG) need an **Owner decision** (§8). | inside SO4 | Cooldown risk as row 5. | — |
| 3 | Still review | agent review 190 s + approve 35 s ≈ 227 s barrier (model fit 227 vs 232 measured); 8 of 16 final stills FLAGGED (identity on small/side faces), all 8 agent-passed (0 redraws from review); 8 auto-PASS (`slice1_stills/autopilot_state.json`). Stills run 2 (130 s) resent 4 NOT_SENT items, not review redraws (astra r2 #5) | critical (barrier) | (i) PASS stills already auto-promote (`lane_autopilot.py:1058-1059`). (ii) FLAGGED stills → in-run judge per item as each lands (SO2). (iii) Do **not** lower still thresholds: `kf_check.py:45-48` keeps ID_MIN 0.35 and LEAD_ID_MIN 0.50 separate (off-identity farmer keyframes scored 0.28-0.35, `kf_check.py:15-16`); only unmeasurable faces may go INCONCLUSIVE → judge. | inside SO1+SO2 | Judge permissiveness (batched judges pass more, [J1][J2]) → one item per call. Codex error → stays FLAGGED. kf_check is shared (`film_pipeline/agentic`), so any change is keyed by provider/route. Guard: G-JUDGE identity cases, G-ID still cases. | M |
| 4 | Openings / compile / bind | `describe_openings` 65 s (4 workers, `shot_design.py:266`) + compile/bind 10 s + recompile 31 s + 164 s unitemised in-session time (mid gap 270 s, `timings.jsonl:115→117`) | critical (hard barrier) | Per-shot hand-off in the autopilot (SO1): on promote, describe that shot from the **promoted path + SHA**, one writer for `shot_design_openings.json`, compile/bind that shot, re-check the SHA at eligibility and at dispatch; for CHAIN shots check the **final image 1 after `_chain_refresh`** (parent take SHA + extracted frame, astra r2 #6). | inside SO1+SO2 | `describe_openings` reads `manifest.first_frame_path` and rewrites the whole openings file per call (`shot_design.py:276,288,307`) → concurrent promotes can overwrite each other; the bind check runs once per resume (`lane_autopilot.py:2648`). `build()` replaces the first frame of CHAIN shots from the parent take (`lane_autopilot.py:1665`, `take_chaining.py:794`); the slice had no chain shots. Guard: G-HANDOFF incl. two concurrent promotes, a still replaced after describe, a parent take replaced between eligibility and dispatch (s3 chain shots). Muse-only path. | M |
| 5 | Video send / wait | 8 batches, k = 5,4,6,6,1,1,4,4, video lane 863 s (`timings.jsonl:244`); per-account gaps 69-92 s = intake + `lane_spec` + refused acquire + `lane_wait` 42-54 s (cooldown) + spec again + acquire; 31 renders for 16 shots | capacity-bound | Cooldown 60 → 0 under a provider/account-scoped config (SO4); upload settle poll (SO4); if the cooldown must stay, build the spec while the cooldown runs (SO4c, astra r1 #14) — the saving is unproven: the broker returns the seconds to the same deadline (`broker.py:706`), so only a G-PACE replay of acquire→submit against `cooldown_until` can show it (astra r2 #14). Waves carry one take index and one plain/variant group (`lane_autopilot.py:1753`), so streamed waves average 3.1-3.4 items: **SO5b** lets one wave carry mixed take indices. Hedging rejected (§7). | SO4 5.0 / 4.1 (marginals: cooldown 3.3 / 3.8, upload 1.0 / 0, reprobe 0.5 / 0.3); SO4c not counted; SO5b 0.6 / 0.8 | Account-flag risk. `AFP_LEASE_COOLDOWN_S` is broker-wide (`broker_api.py:61-64`, `leases.py:45`; settled at `broker.py:1614`), so P-COOL needs a scoped setting first. A CAPTCHA / unusual-activity notice halts **all** Muse sending, quarantines the account and tells the Owner (`OWNER_POLICY.md:105-107`), even with other workers waiting. No evasion. Guard: G-PACE. | S-M |
| 6 | Take QC (automated) | 8 `lane_qc_async` = 459.7 worker-s on one worker (26-94 s per batch); only the last batch's QC (51 s) is on the tail today; QC verdicts gate redo (`lane_runner.py:879,2935`) | overlappable, but a QC backlog can delay redo | Modelled as a queue taken when a batch lands (astra r2 #9), one worker in every band (astra r2 #13): a 2nd worker saves ≤ 0.1 at 3 accounts → `qc_parallel_v1` waits (its 4 Codex Highs stay). Promote `seq_decode_v1`, `qc_key_content_v1` (built, OFF) for the tail. QC early-exit: none in code; small. | ≤ 0.1 | Shared QC code (`studio_face`): same verdicts ON/OFF. Guard: existing parity tests + verdict-diff replay. | S |
| 7 | Take review (flagged takes) | 191 s for 4 flagged takes + 18 s approve; all 4 agent-approved over a REJECT (3 identity, 1 dialogue WER) | critical (after the video run) | SO3 removes most identity flags; the rest → in-run judge per take with **evidence by failure type** (SO2): identity → face crops of the kept window vs anchor; dialogue → transcript, expected text, audio (an image cannot judge WER, S053). | inside SO1+SO2 | Judge signs per `OWNER_POLICY.md` §1 (identity/look, 4 relations, continuity with the adjacent cut, `:80-87`). Guard: G-JUDGE incl. negative continuity and wrong-dialogue cases. | M |
| 8 | Retake (redo + twins) | 31 = 16 base + 7 first-attempt twins + 4 redo + 4 redo twins (SLICE:66-68). Twins rescued 2 of 11 (S054, S052b, both identity false rejects); S044 and S052 failed their redo too and went to agent review. `variant_pass` (`lane_autopilot.py:2466`) reads `[]` even when a twin won | capacity-bound | SO3 (identity verdict) removes the identity false-reject redo: 31 → 23. SO5: AMBER 1 take; **both** dialogue shots (S051, S053) keep 2 → 23 → 18, floor **18/16 = 1.125** on this evidence (astra r1 #1). | SO3 1.6 / 0.2, SO5 0.7 / 1.2; gens/fm 28.8 → 17.9-22.4 | SO5 after SO3 (else the 2 rescues are lost). AMBER = 1 is a per-run take choice (policy: "the agent picks", `OWNER_POLICY.md:89`); changing the written default is a separate coordinator/Owner decision. Guard: G-ID, G-TAKES (per shot, incl. dialogue at the send cap and UNKNOWN needing 3 waves, astra r2 #15). | S (SO5), M (SO3) |
| 9 | Assemble / mix | blocked assemble 3 s + master 102 s (16 clips); s3 4.22 fm: cold 526.5 s, warm 72.4 s (SPEED_LEVERS:105-112) | tail | Assemble only after the row verdict; **prewarm** normalise per take as it passes, so the final pass is warm clips + the last scene + loudness/mux (SO6). | 1.5 / 1.5 (model: 8.1 s/clip cold vs 1.1 s/clip warm + last scene cold) | Needs the real prewarm cache-hit rate (astra r1 #5): G-PREWARM measures it on an s3 replay; master sha / loudness identical. | S-M |
| 10 | Row review (scene rows) | 102 s (2 sheets, 8 row verdicts; only 2 rows had footage in the slice, 6 were CUT) | critical (gate before master) | Per scene, in-run, when the scene's takes pass, on a full-scene ordered sheet whose tiles come from the **kept window** plus frames either side of each cut (SO2); the verdict binds ordered shot ids, take SHA, trim and sheet hash; only the last scene is on the tail. | inside SO1+SO2 | Today the sheet takes the middle frame of the whole clip and a trim change keeps PASS (`scene_row_review.py:163,245,310`, astra r2 #8). Guard: G-JUDGE row cases from s3 (rows with footage); a trim-only change turns PASS → STALE. | S |
| 11 | Lane overhead | reprobe serial 121 s (`timings.jsonl:1-3`, probes 11 h old vs `reprobe_after_s` 18000, `lane_runner.py:313`); one account EXIT_8 at stills start; lane start 7 s | critical (start) | Parallel reprobe (`lane_runner.py:2785`), run during preprod (SO4). | 0.3-0.5 (marginal) | A failing account is still excluded. Guard: G-PACE reprobe case. | S |
| — | In-session harness steps | 125 s (SLICE §5) | — | — | 0 (excluded) | — | — |

## 4. Evidence behind the levers

### 4.1 Identity rejects (SO3)

`studio_face/face_identity.py`: FACE_ID_MIN 0.45 (:34), DRIFT_RUN_S 1.0 (:35), STEP_S 0.5 (:36), FACE_MIN_SCORE 0.7
(:38), MIN_FACE_FRAMES 2 (:40), SMALL_FACE_HR 0.12 (:47), GATE_VERSION "2026-11-25.4" (:63). `judge_face_track`
(:134-178) REJECTs on a drift run ≥ 1 s (two samples at 0.5 s) or a median below 0.45; INCONCLUSIVE only for small
faces. `judge_profile_track` (:329+, `gap_g4_v1`) already routes profile/tiny samples to view references.

Slice `qc_audit_report.json` (Andre, agent labels — not Owner labels):

| Shot | take verdict | median / kf_median | note |
|---|---|---|---|
| S043 | REJECT | 0.32 / 0.67 | the keyframe matches; the video samples do not |
| S044 | REJECT ×4 | 0.28-0.43 | face h_norm ~0.18-0.20: not "small" by the 0.12 rule |
| S052 | REJECT ×4 | 0.30-0.42 | |
| S052b | REJECT ×3, PASS ×1 | 0.38-0.43 | twin 589f0c (take 2) passed |
| S054 | REJECT, PASS | 0.465-0.467 | **median above 0.45, rejected by the 2-sample run rule**; twin passed |
| S042b, S046, S047, S050, S055 | ADVISORY-PASS | 0.15-0.36 | gate mode differed, not the evidence |

Medians of 0.28-0.43 on a face the agent judged to be the same man, at h_norm ~0.19, mean the gate measures
something it cannot measure reliably here (lighting, motion blur, 3/4 views). Face-quality research says the same:
recognition scores on low-quality samples are not comparable, and video verdicts should weight frames by quality
([F1]-[F5]); frontal-vs-profile matching drops >10 % accuracy, worst past ~60° yaw ([F6]).

**The INCONCLUSIVE path must not become a silent PASS (astra r1 #7).** Today a small face is a QC *warning*
(`film_qc_engine.py:2784-2786`), the clip can land in `passed_clips`, and `shot_verdict()` returns PASS as soon as
the shot is there (`lane_autopilot.py:436-438`; also `cli.py:2211`). So SO3 must hold an INCONCLUSIVE take out of
`passed_clips` until a signed judge verdict on the **kept window** exists, and the guard must run down to the lane
and assemble, not only the face function (audit test 13 alone would miss it).

### 4.2 Twins (SO5)

Wave → batch → take index, from `slice1_video/round_0/*.spec.json`: v2 take 1 / v3 take 2 (6 shots); v4 / v5 S053
take 1 / 2; v6 take 1 / v7 take 2 (S044, S052, S052b, S054). First pair — S042b__dp_movement1, S049, S051 passed in
both; S044, S052, S052b rejected in both. Redo pair — S054 and S052b passed only in the twin. S053 — both takes
REJECT on WER (expected text includes an action clause; audit R2 fixes). Twins rescued 2 of 11; both rescues were
identity false rejects. With SO3 the expected twin value on this evidence is ~0 for AMBER; dialogue keeps 2 because
its failure classes (speaker, lip, WER) are not identity. Ledger after SO3 + SO5: 16 + 2 (S051, S053 second takes)
= **18 renders, r = 1.125**. The model's LOW adds one true redo of 1 take per 16 shots; HIGH keeps the slice's
3 redos of **2 takes** per 16 shots, and a redo fails again with p 0.5 (slice: S044 and S052 failed both redo
takes), which sends that shot to the judge / in-session review (astra r2 #3). Modelled renders per shot r =
1.21 (LOW) to 1.52 (HIGH), i.e. 17.9-22.4 gens/fm.

**SO5b — wave mixing (astra r2 #2).** Today a wave carries one `--take-index` and plain and variant groups are sent
apart (`lane_autopilot.py:1753`), so a 6-slot batch often leaves for 3-4 items (slice mean k 3.9). Carrying the take
index per item inside `build()` lets one batch hold take 1 of shot X and take 2 of shot Y (two takes of one shot
still never share a batch). Model: mean k 3.4 → 4.7 at A3; 0.6 (LOW) / 0.8 (HIGH) min/fm. It is part of SO5.

### 4.3 Cooldown and gaps (SO4)

`broker.py:260` `cooldown_s: float = 60.0`; `AFP_LEASE_COOLDOWN_S` is read for **every** broker instance
(`broker_api.py:61-64`, `production/leases.py:45`) and applied when a lease settles (`broker.py:1614`). It is not
per provider or account, so a production probe on one Muse account is not possible with the env alone (astra r1 #9).

Per-account gap anatomy, `ap0_video_2` on acc_524 (`timings.jsonl:132-155`): intake 9.2 s, `lane_spec` 11.5 s,
refused acquire 3.9 s, `lane_wait` 45.0 s, `lane_spec` again 20.4 s, acquire 1.8 s, prepare 0.5 s = 92 s. Without the
cooldown there is no refused acquire and one spec: ~25-30 s. With the cooldown kept, deferring the spec until the
account is eligible could remove one spec per gap (SO4c), but whether the second spec is caused by the refusal or
by `cooldown_until` itself is not proven from this one log; **SO4c is not counted** until a G-PACE replay of
acquire → submit against `cooldown_until` shows it (astra r2 #14).

Upload: `headless_muse_client.py:60-67, 906` sleeps a blind `min(90, 3 + 4 s/MB)` after attaching the handoff zip
(~40 s per 6-batch, SPEED_LEVERS). A DOM poll for upload-done replaces the sleep; the blind value stays as the cap.

## 5. Schedule model

### 5.1 Model

Scripts: `sim3.py` (model), `scen3.py` (bands), `ladder3.py` (ladder, marginals, drop-one), `extra3.py` (SO5b) in the
coordinator's notes folder (scratch, not repo code); outputs `scen3_out.txt`, `ladder3_out.txt`, `extra3_out.txt`.
`sim2/scen2/ladder2` (r1) are kept only to reproduce r1; r0 `stage_opt_sched.py` / `marg.py` are superseded.

- Discrete events. An account takes the next batch when it is free (batch wall + per-account gap). A batch result
  **lands** as an event; still QC, video QC and judges take a worker at landing (astra r2 #9). Items carry a ready
  time: a keyframe is ready when foundation has passed; a **turnaround still waits for its anchor's pass**
  (`lane_autopilot.py:1446`, `projects/farmer25_s3/design_stills.json:15`; 20 % of foundation items are anchors,
  astra r2 #11); a video take when its still is promoted (+ 8 s hand-off in SO1, + judge latency if FLAGGED); a
  redo when its QC verdict exists. Caps: video 6, stills 4.
- **Wave rule as the code has it (astra r2 #2):** one take index per wave; plain and variant groups are separate
  batches (`lane_autopilot.py:1753`). SO5b (`wave_mix`) lifts that rule; two takes of one shot never share a batch.
- Walls fitted on the slice: video `72.5 + 14.6·k` s; stills `60 + 10·k` s; still QC 9 s; video QC `20 + 8.5·k` s
  per batch on **one** QC worker (`qc_parallel_v1` OFF, `lane_runner.py:717`; astra r2 #13). Gaps 79 / 70 s with
  the cooldown, 30-35 / 25-30 s without.
- Concurrency: ×1.37 on a batch dispatched while ≥ 4 accounts are busy (SPEED_LEVERS:32-36). HIGH uses ×1.8 and
  applies it to still batches as well; LOW applies it to video only (astra r2 #12). P-CONC measures it per batch
  type and size.
- Random draws are a **seeded permutation with exact counts** (`round(n·frac)` items), not per-item coin flips, so a
  band does not move with the seed (astra r2 #10).
- Today's in-session steps, per item / run / scene: still review 35 s + 24 s per FLAGGED still; openings 4.1 s per
  shot; compile + recompile 41 s per run; 164 s unitemised mid-gap time; take review 48 s per flagged take + 18 s;
  row review 51 s per scene (1.85 scenes per fm); assemble cold 8.1 s per clip. Stills NOT_SENT in run 1 (slice
  4/16) are resent in run 2 (today mode only; astra r2 #5).
- Streamed mode (SO1 + SO2): judge 60 (LOW) / 120 s (HIGH) per call, 4 in parallel; tail = last row judge +
  assemble (prewarm: 1.1 s per clip + 6.9 s per clip of the last scene).
- Work: shots = 14.8 per fm / R4 factor; foundation 30 (LOW) / 60 (HIGH) items per film; keyframe auto-redraws 6/16
  sent shots; FLAGGED stills 50 % today (25 % LOW after SO3); review redraws = a fraction of FLAGGED stills, each at
  most once (LOW 0 — slice 0/8 — HIGH 0.25; astra r2 #5); flagged takes 2/16; true redos as in §4.2. Dialogue 2/16.
- **min/fm = (end of the last tail step) / 60 / F + preprod.** No calibration factor. Verdicts use unrounded values.

### 5.2 Calibration, window by window

Today's mode on the slice (2 accounts, 16 shots, no foundation, no preprod), same start/end marks as the log:

| Window | Log (`timings.jsonl`) | Model v3 | Error |
|---|---|---|---|
| reprobe + stills run 1 | 0 → 564 s (`:1-3`, `:100` 442.99 s) | 557 | −1 % |
| still review gap | 564 → 796 | 227 | −2 % |
| stills run 2 (NOT_SENT + redraws) | 796 → 926 (`:115` 130.33 s) | 116 | −11 % |
| openings / compile / mid gap | 926 → 1196 | 270 (164 s fitted residual) | fit |
| video lane | 1196 → 2059 (`:244` 862.62 s) | 784 | **−9 %** |
| take review, row, assemble | 2059 → 2495 | 458 | +5 % |
| **total** | **2495 s = 38.4 min/fm** | 2411 s = 37.1 | −3.4 % |

Renders 31 = 31, stills 22 = 22; video batches 7 vs 8, mean k 4.4 vs 3.9 (the model packs the slice's last waves
slightly better than the log). The model is **~9 % low on the video lane**, the capacity-bound part, so the bands
below are ~0.9-1.3 min/fm optimistic at F 4.2 / A3. Treat a LOW value within ~1 min/fm of 10 as "at the line".

### 5.3 Bands (min/fm, LOW-HIGH; A4 and A7 are hypothetical)

F = 4.2 fm (ship benchmark):

| Scenario | A2 | A3 | A4 | A7 | gens/fm | stills/fm |
|---|---|---|---|---|---|---|
| T: today's method, fresh film, preprod 4.1 | 37.96-43.22 | 31.93-35.88 | 29.73-35.06 | 28.69-32.51 | 28.8 | 29.5-40.7 |
| A: SO1-SO6 | 18.11-26.00 | 14.29-20.03 | 13.36-20.63 | 11.67-17.36 | 17.9-22.4 | 29.5-40.7 |
| B: A + R5 (preprod 2.5 LOW / 4.1 HIGH) | 16.51-26.00 | 12.69-20.03 | 11.76-20.63 | 10.07-17.36 | 17.9-22.4 | 29.5-40.7 |
| C: B + R4 1.5× | 12.40-20.47 | 10.17-16.34 | 9.32-16.79 | 8.52-14.99 | 11.7-14.8 | 22.6-33.1 |
| D: B + R4 1.77× | 11.60-19.71 | **9.47**-15.65 | **8.60**-16.06 | 7.80-14.31 | 9.8-12.6 | 20.7-31.0 |
| E: A + R4 1.5× (preprod 4.1) | 14.00-20.47 | 11.77-16.34 | 10.92-16.79 | 10.12-14.99 | 11.7-14.8 | 22.6-33.1 |

F = 10 fm:

| Scenario | A2 | A3 | A4 | A7 | gens/fm | stills/fm |
|---|---|---|---|---|---|---|
| T | 33.69-36.21 | 27.87-29.68 | 25.74-29.06 | 24.70-26.78 | 28.6 | 24.3-30.0 |
| A | 16.14-21.14 | 12.47-16.18 | 11.09-16.81 | 9.57-13.60 | 17.7-22.2 | 24.3-30.0 |
| B | 14.54-21.14 | 10.87-16.18 | 9.49-16.81 | 7.97-13.60 | 17.7-22.2 | 24.3-30.0 |
| C | 10.81-16.49 | **8.35**-13.08 | 7.42-13.21 | 6.60-11.44 | 11.7-14.9 | 17.5-22.6 |
| D | 9.86-15.42 | **7.73**-12.12 | 7.01-12.38 | 6.14-10.71 | 9.9-12.6 | 15.5-20.4 |
| E | 12.41-16.49 | 9.95-13.08 | 9.02-13.21 | 8.20-11.44 | 11.7-14.9 | 17.5-22.6 |

LOW: foundation 30, judge 60 s, FLAGGED stills 25 %, review redraws 0, one true redo of 1 take per 16 shots, gaps
30/25, upload −20 s, reprobe 0 (done during preprod), ×1.37 at ≥ 4 busy (video only), preprod 2.5 with R5. HIGH:
foundation 60, judge 120 s, FLAGGED stills 50 %, review redraws 25 % of FLAGGED, 3 redos of 2 takes per 16 shots with
50 % second failure → judge, gaps 35/30, no upload cut, reprobe 50 s, ×1.8 on video and stills, **preprod 4.1 even
with R5** (R5 is an unmeasured audit estimate, `RULE_SCOPE_AUDIT.md:663`; astra r2 #1). All bands use one QC worker
and today's wave rule: **SO5b is part of the SO5 WP but not in these bands** (its effect is in §5.4).

**Verdict (unrounded): no scenario is robust ≤ 10 (HIGH ≤ 10) at any account count; the lowest HIGH is 10.71 (D, A7,
F 10).** Possible (LOW ≤ 10) at F 4.2 on 3 accounts: **D 9.47**, and with SO5b **C 9.84 / D 9.11** (HIGH 15.5 /
15.3; `extra3_out.txt`, `extra4_out.txt`). All three are inside the ~9 % video-lane bias of 10, so "at the line".
C/D at A4 are possible but A4 is hypothetical. At F 10: C and D at A3.

A4 HIGH is worse than A3 HIGH in several rows: that is the ×1.8 slowdown on every batch once ≥ 4 accounts are busy,
plus a list-scheduling anomaly (in the A4 ladder, SO3 made HIGH slightly worse). P-CONC decides whether A4 helps.

### 5.4 Lever ladder (sequential, F 4.2, A3, LOW | HIGH)

| Step | min/fm LOW | min/fm HIGH | gens/fm LOW / HIGH | basis |
|---|---|---|---|---|
| T: today's method, fresh film | 31.93 | 35.88 | 28.8 | slice-fitted, foundation 30/60, preprod 4.1 |
| SO1 + SO2 in-run hand-offs + judges | −8.82 → 23.10 | −8.94 → 26.94 | 28.8 | barrier + in-session per-item steps → judge per item, 4 parallel |
| SO3 identity verdict | −1.60 → 21.51 | −0.18 → 26.76 | 22.4 / 26.9 | identity false-reject redo removed; FLAGGED stills 50 → 25 % (LOW) |
| SO5 takes policy | −0.73 → 20.77 | −1.15 → 25.61 | 17.9 / 22.4 | AMBER twins off; dialogue and redos keep 2 (HIGH) |
| SO4 pacing | −4.98 → 15.79 | −4.08 → 21.53 | — | gaps 79/70 → 30/25 (35/30), upload poll, reprobe |
| SO6 prewarm | −1.50 → 14.29 | −1.50 → 20.03 | — | assemble cold → warm + last scene |
| R5 preprod (audit) | −1.60 → 12.69 | 0 → 20.03 | — | 4.1 → 2.5 LOW only; HIGH keeps 4.1 (unmeasured) |
| R4 1.5× fewer shots (audit) | −2.52 → 10.17 | −3.69 → 16.34 | 11.7 / 14.8 | audit estimate, probes P2 + P3 |
| SO5b wave mixing (inside SO5) | −0.33 → 9.84 | −0.80 → 15.54 | — | per-item take index, mean k 3.4 → 4.7 |

One-at-a-time marginals, removing one lever from the A stack (A3, 14.29 | 20.03): SO1+SO2 7.80 | 10.43; SO4
cooldown 3.30 | 3.79; SO6 prewarm 1.50 | 1.50; SO3 1.39 | 0.57; SO4 upload 0.99 | 0; SO5 0.88 | 1.13; SO4 reprobe
0.48 | 0.28; adding a 2nd QC worker 0.12 | −0.17. Removing the foundation barrier altogether (upper bound, not a
lever) 1.74 | 3.92. SO5b on stage A: 0.64 | 0.81 (A3), 0.67 | 1.00 (A4). SO3's time saving is small once SO1/SO2
exist; its value is **gens/fm** (28.8 → 22.4 LOW) and quota, which binds throughput (§6a).

**Drop-one test, LOW, F 4.2 (astra r2 #4; `ladder3_out.txt`, `extra4_out.txt`).** Only stacks that are ≤ 10 tell
anything (C at A3, 10.17, is already over).
- C + SO5b, A3 (9.84): without SO1+SO2 16.36, SO4 cooldown 11.58, R5 11.44, SO6 10.78, SO3 10.72, SO5 10.49, upload
  10.34, reprobe 10.32, SO5b 10.17 — **every single drop goes over 10**.
- D + SO5b, A3 (9.11): over 10 without SO1+SO2 (15.12), cooldown (10.76), R5 (10.71), SO3 (10.17); still ≤ 10
  without SO5 (10.00, at the line), SO6 (9.92), upload (9.61), reprobe (9.59) or SO5b (9.47).
- D, A3 (9.47): ≤ 10 only without reprobe (9.95) or SO5 (9.99); every other drop goes over.
- C, A4 (9.32): ≤ 10 without SO5 (9.62), upload (9.77) or reprobe (9.80); every other drop goes over.
So on 3 accounts the must-haves are SO1+SO2, the cooldown cut, SO3 and R5 (plus R4); the small levers each give
< 1 min/fm and only matter at C.

### 5.5 Accounts and caps

- Confirmed: 3 FREE accounts with quota (`STATUS.md:68`); acc_af885766 FREE at 0 %; s2 leases sit on 0 % accounts;
  6 NEEDS_LOGIN (Owner). A4 / A7 rows are hypothetical.
- Muse quota: no cap in code (`broker.py:100-107`; `routes.json` `muse_requests: null`); the real 429 came at ~200
  renders per rolling 24 h (memory muse-video-limits); a weekly quota exists (`weekly_remaining_pct`), size unknown
  (P-WEEK). At 17.9-22.4 gens/fm one account covers ~9-11 fm/day of video if 200/day holds; not binding for one
  4-min film, binding for 3-5 films/day (§6a).
- In-run judges spend Codex quota: ~10 (LOW) to ~20 (HIGH) calls per fm (flagged stills + foundation + flagged takes
  + rows).

### 5.6 Reconciliation

- `tools/speed_stack_sim.py` gave 10.30 at 4 accounts: 15 renders per fm, preprod 2.0, stills 47.6 per fm, no gap
  or cooldown term, no foundation barrier. This model adds the measured gaps, counted renders, foundation, QC queue
  and in-session steps.
- Audit §6c gave 15-20 from summed buckets (no overlap). This doc schedules the overlap and adds SO2, SO4, SO5, SO6;
  for GP7 and OE7 this doc supersedes §6c (as §6c says).

## 6. The ≤10 path, in order (no new accounts)

1. SO4 scoped pacing config + P-COOL, and SO1 hand-offs (no quality change) → the barrier and the 79/70 s gaps go.
2. SO2 in-run judges (after G-JUDGE) → in-session minutes go off the critical path.
3. SO6 prewarm (after G-PREWARM). **Measure here** on a fresh 4.2-fm sample at 3 accounts: the model gives
   16.0-21.6 min/fm for SO1+SO2+SO4+SO6 without SO3/SO5 (`extra4_out.txt`, gens/fm 28.8). If the measured value is
   above 21.6 (+ the 9 % lane bias), stop and re-fit the model before adding more.
4. SO3 identity verdict (after G-ID, astra pre-review) and SO5 takes policy incl. SO5b → gens/fm 28.8 → 17.9-22.4;
   stage A = 14.3-20.0 at A3 (13.7-19.2 with SO5b).
5. Audit R5 → 12.7-20.0; audit R4 after P2 + P3 → C 10.2-16.3 (9.8-15.5 with SO5b); with R4 1.77× → D 9.5-15.7.
6. Accounts only after P-CONC shows the ≥ 4-concurrent slowdown is local and fixable, or the Owner re-logs accounts.

Honest bottom line: on the 4-min ship sample, **≤ 10 is not robust with any stack or account count in this model**
(lowest HIGH anywhere: 10.71, D at A7, F 10). On 3 accounts it is possible at the LOW end only with the full stack
SO1-SO6 + R5 + R4: D 9.47, C + SO5b 9.84, D + SO5b 9.11 — all at the line once the 9 % video-lane bias is counted,
with HIGH ends 15.3-15.7. A hypothetical 4th account gives C 9.32. On a 10-min film C/D at A3 are 7.7-8.4 LOW but HIGH
stays 12-13. What would make it robust is evidence, not machinery: measured judge latency (G-JUDGE), R5 measured, R4
confirmed by P2+P3, and the HIGH redo rate (2 takes × 50 % second failure) shown false by SO3 on real takes.

## 6a. Throughput for 3-5 films/day (context, no WP)

Target (Owner via coordinator): 3-5 films of 25 min a day = **75-125 film min/day**.

| Resource per day | Evidence | Need at 75-125 fm/day | Binds? |
|---|---|---|---|
| Muse video renders | ~200 per account per rolling 24 h (observed 429, not a coded cap); weekly quota exists, size unknown (s3 accounts read 0.0, SPEED_LEVERS:39) | accounts = fm/day × gens/fm / 200: **today 28.8 → 10.8-18; SO3+SO5 17.9-22.4 → 6.7-14; + R4 11.7-14.8 → 4.4-9.3; D 9.8-12.6 → 3.7-7.9** | yes, first; weekly cap may bind earlier (P-WEEK) |
| Muse stills | fresh film 29.5-40.7 per fm at F 4.2, 24-30 at F 10 (foundation amortises); whether stills count against the video quota is **unverified** | if counted: +6-20 accounts | unknown → P-WEEK |
| Agent / judge review | today 7.4-9.0 min/fm serial in the coordinator's Claude window | today 9-19 h/day; after SO2 Codex ~10-20 calls per fm → 750-2 500 calls/day | yes today; Codex quota after SO2 (limit unknown, quota-out → Owner) |
| Owner master review | accepting a master is reserved (`OWNER_POLICY.md:117`) | ≥ 75-125 min viewing/day | yes for the Owner's day |
| Per-film fixed costs | preprod, foundation stills, tail | no Muse video quota except foundation stills; overlap with other films | no, if films overlap |

Conclusion:
1. Latency (min/fm of one film) and throughput (fm/day) differ: with films overlapped, fm/day = min over resources,
   first **Muse renders/day = 200 × accounts / gens per fm**.
2. ≤ 10 min/fm for one film = 250 min per 25-min film; 3-5 films/day can be met at 15-20 min/fm with two films
   overlapping, **if** renders/day and review minutes/day allow.
3. Measured full films ran 84-125 min/fm (s3 153.9 without overnight gaps, SPEED_LEVERS:3); the slice 38.4 reused
   preprod and foundation, so it is not a full-film number.
4. **gens/fm and review min/fm move fm/day**; render latency does not (§6b).
5. Ship-line recommendation: **sustained film min/day at Owner-pass quality on a stated account count**, on a 24 h
   multi-film run, with sub-limits gens/fm ≤ 15 and agent review ≤ 1 min/fm; wall min/fm of one film stays as a
   turnaround cap.

## 6b. 10 accounts × 6 = 60 concurrent renders (context, no WP)

Per-batch latency from the slice: `T(k) = 72.5 + 14.6·k` s at 2 concurrent → a 6-batch ≈ 160 s + ~79 s gap today;
across runs the 6-batch median is 193 s alone and 283 s with ≥ 3 other accounts (SPEED_LEVERS:32-36). At 10 accounts
it is unmeasured (P-CONC). At ~313 s per batch an account could send ~1 650 renders/day but has ~200: the quota is
spent in ~34 batches ≈ 3 h, so render latency stops binding. 10 accounts ≈ 2 000 renders/day = 69 fm/day at 28.8
gens/fm, 89-112 at 17.9-22.4, 135-171 at 11.7-14.8.

| Where the bottleneck moves | Number at 10 accounts | What must change to feed 60 streams |
|---|---|---|
| Daily / weekly cap | 2 000 renders/day if 200/day holds; weekly unknown | P-WEEK: log `weekly_remaining_pct` per batch; plan per week |
| Stills on the same quota? | unverified; 21-41 stills/fm | P-WEEK stills case; off-Muse stills need an Owner decision |
| Judge / agent review | today 7.4-9.0 min/fm serial → 9-20 h/day | SO2 (Codex, parallel) + SO3 (fewer flags) |
| Local QC (face id, ASR cpu int8, ffmpeg) | 12.3-17.5 s per evaluated take (SPEED_LEVERS:28-30); 60 takes per ~5 min ≈ 15 min of serial QC per 5 min | ≥ 3-4 QC workers on 12 logical cores: `qc_parallel_v1` (merged OFF, 4 Codex Highs open), `seq_decode_v1` |
| Disk (D: floor 5.4 GB, 5.7 GB free) | ~155 MB/fm of takes (slice 116 MB / 31 takes) → ~7.8 GB/day at 2 000 takes | binds at once: move unkept takes off D: after master; per-film offload junctions; `tools/bench_disk.py` per stage |
| Broker / leases | one exclusive lease per account, 6 video / 4 stills slots (`broker.py:67`); cooldown broker-wide | scoped cooldown (SO4); 10 headless browsers on one PC (P-CONC: CPU/RAM per browser) |
| Owner review | ≥ film length per master | batch masters into one Owner session per day |

## 7. Over-engineering flags (not proposed)

- **Hedged duplicate sends** ([S2]): doubles renders in a quota-bound system; gain is the last batch only. Rejected.
- **Multi-item batched judge prompts**: more permissive and position-biased ([J1], [J2]). One item per call.
- **A new scheduler engine** (ILP/CP): LPT is within 4/3 of optimal on identical machines ([S1]); our loss is idle,
  barriers and half-empty waves. `wave_scheduler_v1` stays. Batch fill does **not** emerge under the real wave rule
  (mean k 3.1-3.4 in the model, astra r2 #2); the fix is SO5b's per-item take index (a small change in `build()`),
  not a fill/hold rule that waits for a full batch.
- **Foundation streaming per scene**: the whole foundation barrier is worth ≤ 1.7 (LOW) at A3, and per-scene
  streaming recovers only part of it. Not worth a second dependency graph now.
- **2nd QC worker now**: +0.12 / −0.17 min/fm at A3; `qc_parallel_v1` matters only at ≥ 7-10 accounts (§6b).
- **SO4c spec-after-eligibility**: not counted until G-PACE shows the second `lane_spec` is caused by the refusal.
- **E1 segmented pipeline**: already NO-GO (SPEED_LEVERS).
- **Scene-streamed preprod**: R5 is changing preprod; revisit after R5.

## 8. Ordered WP list (≤ 7)

Question answered (Owner 2026-11-30): **with the current 2-4 accounts, what cuts the most wall min/fm and gens/fm?**
None needs more accounts. Savings: F 4.2, 3 accounts, LOW | HIGH, model v3 §5.4 (sequential ladder; marginals in
§5.4).

| Rank | WP | Lever class | wall min/fm saved | gens/fm | Order constraint |
|---|---|---|---|---|---|
| 1 | SO1 + SO2 | stills→video barrier, per-shot streaming; review cost | 8.8 / 8.9 (marginal 7.8 / 10.4) | 0 | SO1 first; SO2 after G-JUDGE |
| 2 | SO4 | send pacing: scoped cooldown, upload poll, parallel reprobe | 5.0 / 4.1 | 0 | scoped config before P-COOL |
| 3 | SO3 + SO5 (+ SO5b) | false identity rejects; takes policy; mixed waves | 2.3 / 1.3 (+ SO5b 0.6 / 0.8) | **28.8 → 17.9-22.4** | SO3 before SO5 |
| 4 | SO6 | assemble prewarm | 1.5 / 1.5 | 0 | G-PREWARM first |
| 5 | audit R5 (not duplicated) | preprod | 1.6 / 0 (unmeasured) | 0 | audit order |
| 6 | audit R4 (not duplicated) | renders per fm (GP1/GP2) | 2.5 / 3.7 | 17.9-22.4 → 11.7-14.8 | audit order, P2 + P3 |

Every WP is Muse-first and flag-gated, default OFF, with a flag-OFF byte-identical test; AFP/Flow, Seedance, MiniMax
and mixed routes keep today's behaviour unless stated.

**One shared verdict check (astra r2 #7).** A take or row counts as passed only through one function used by the
lane, `promote-take`, re-audit and assemble: it requires a signed verdict (agent, judge or QC) bound to the take SHA
and the **current trim / kept window**. Legacy fields (`shot_verdict` PASS via `passed_clips`, `lane_autopilot.py:436`;
`cli.py:2155,2293,2485`) stop being a pass on their own for Muse runs with the flag ON. SO2, SO3 and SO5 all depend on
it; it ships with SO2.

| WP | What | Files | Invariant checklist | Guard tests | Saving (A3) | Audit overlap |
|---|---|---|---|---|---|---|
| **SO1** In-run hand-offs | On still promote: describe that shot from the promoted path + SHA, compile/bind it, make it eligible | `lane_autopilot.py` promote (~1035-1070), pick (~1432), chain refresh (1665), bind check (2648); `take_chaining.py:794`; `shot_design.py:266-307` | One writer for `shot_design_openings.json` and the manifest; openings SHA = promoted still SHA, re-checked at eligibility **and** at dispatch; the check runs on the **final first image after `_chain_refresh`** (parent take SHA + frame index for chained shots; astra r2 #6); no send without a bound first frame; chain order; resume idempotent | **G-HANDOFF**: slice still order replay → each shot eligible once, bound to the promoted still; two promotes at once (no lost opening); still replaced after describe (re-describe, no send on the old SHA); **parent take replaced between eligibility and dispatch** (no send on the old chain frame); kill/resume mid-hand-off | with SO2: 8.8 / 8.9 | **GP7** (this is GP7) |
| **SO2** In-run judge | FLAGGED foundation/key stills, FLAGGED/INCONCLUSIVE takes, per-scene rows → one Codex call per item as each lands; the judge returns a **proposal**; the lock-holding autopilot applies it after checking item, take SHA, trim and custody | new judge adapter; autopilot apply step (not `approve()`/`requeue()`, which refuse a live lane: `lane_autopilot.py:2800,2932,3209`); shared verdict check; `scene_row_review.py:163,245,310` | Evidence by failure type: identity → kept-window face crops + anchor; dialogue → transcript + expected text + audio; **row → sheet from each clip's kept window plus both sides of every cut**, not the whole-clip middle frame (astra r2 #8); row verdict bound to clip ids, SHAs, trims and sheet hash, a trim change makes it STALE; continuity with the adjacent cut (`OWNER_POLICY.md:80-87`). Codex error/timeout → stays FLAGGED; no Gemini/agy; signed with judge model + prompt SHA; exactly-once apply | **G-JUDGE**: replay slice + s3 flagged stills, takes, rows **with footage**; 0 passes of agent/Owner-rejected items; negative continuity and wrong-dialogue cases; batch-vs-single permissiveness; late verdict after a requeue is dropped; kill/resume applies once. **G-VERDICT** (shared check): legacy PASS without a signature → not passed; verdict pinned to an old take SHA → not passed; trim changed while the judge ran → STALE | inside SO1+SO2 | model-first rule; share the adapter with R5's lens fold |
| **SO4** Send pacing | Cooldown per provider/account at settle (R3 profile field); upload-done DOM poll with the blind sleep as cap; parallel reprobe during preprod | `broker.py:260,706,1614`, `broker_api.py:61-64`, `production/leases.py:45`, `headless_muse_client.py:60-67,906`, `lane_runner.py:313,2785` | Flow keeps its own cooldown (`flow_pool_runner.py:616`); persisted `cooldown_until` checked outside the probe; CAPTCHA / unusual activity → halt all Muse, quarantine, tell Owner, even with workers waiting; no randomisation or disguise; a failing account stays excluded | **G-PACE**: scoped value per provider/account; Flow unchanged; challenge halts every waiting worker; upload poll falls back to the cap; reprobe exclusion; acquire → submit replay against `cooldown_until` (decides SO4c). **P-COOL** on production batches | 5.0 / 4.1 (SO4c not counted) | **R3** (cooldown is a profile field; one config path) |
| **SO3** Identity verdict on Muse | Multi-reference anchor (portrait + this film's approved stills); quality-filtered samples (YuNet score, face h, blur, yaw unless profile refs); run rule needs ≥ 3 quality samples; unmeasurable → INCONCLUSIVE → SO2 | `studio_face/face_identity.py:34-63,134-178,654`, `film_qc_engine.py:2784`, `lane_autopilot.py:436`, `cli.py:1436,2211`, `agentic/kf_check.py:45-48` | Measurable drift keeps REJECT; INCONCLUSIVE never passes without a signed verdict (shared check); still LEAD_ID_MIN 0.50 and ID_MIN 0.35 unchanged; AFP keeps REJECT (audit test 13); **GATE_VERSION gets a route-scoped suffix plus a reference-set hash** so flag-OFF routes keep their cache keys (astra r2 #16) | **G-ID**: 0-send replay on slice + s3 takes incl. true drift positives (cf766f4b, L67, s3 Owner rejects): 0 false accepts; flag-ON fixtures down to lane/assemble for AFP/Flow, Seedance, MiniMax and mixed still/video routes keep old verdicts; with the flag OFF, the QC context bytes and cache key are identical to today. Astra pre-review | 1.6 / 0.2 (gens 28.8 → 22.4-26.9) | **OE7** (this is OE7); audit Q1, test 13 |
| **SO5** Takes policy (+ SO5b) | AMBER 1 take per attempt for this run (dialogue ≥ 2, twins never share a batch); fix `variant_pass`; **SO5b**: take index per item in the lane `build()` so one wave mixes take 1 / take 2 and plain / variant items | `lane_autopilot.py:1636,1681-1769,1753,2466` | Only after SO3; RED never sent; UNKNOWN keeps 3; the per-shot cap is never exceeded by mixing; written OWNER_POLICY §2 default unchanged until the coordinator/Owner decides | **G-TAKES** per shot: slice plan gives 18 (S051, S053 two each, in separate batches); dialogue shot near its cap; UNKNOWN shot needs 3 waves and gets them; AMBER gets 1; mixed wave never puts two takes of one shot together; metric test with a twin win | 0.7 / 1.2 (gens 22.4 → 17.9 LOW); SO5b 0.6 / 0.8 | audit R5 (UNKNOWN cap per provider, R3 field) |
| **SO6** Tail | Normalise each take as it passes (prewarm); assemble after the row verdict; promote `seq_decode_v1`, `qc_key_content_v1` | `delivery_packager.py:903,1020`, autopilot assemble call, `studio_face/seq_frames.py`, `muse_studio/cli.py:1408` | Master sha / loudness identical; same QC verdicts ON/OFF; a trim change invalidates the prewarmed clip | **G-PREWARM**: s3 replay, cache-hit rate and final-pass wall; existing flag parity tests | 1.5 / 1.5 | none |
| **P-IMG** (Owner decision, not a WP) | Codex image_gen for stills as off-Muse capacity | — | Sending stills to a non-Muse provider is reserved to the Owner (`OWNER_POLICY.md:53,118`); no call before that decision; if approved, check the still route in `keyframe_key` so Muse PNGs are not reused | P-IMG gate (identity vs anchor ≥ kf_check; Muse accepts it as a first frame) | up to the stills share of account time | R1 uses Codex only for post inserts |

### Probes and cost

| Probe | What it measures | Cost |
|---|---|---|
| P-COOL | scoped cooldown 15 s then 0 on one account, production batches; refusals, flags, gap | 0 extra sends; needs SO4's scoped config first |
| P-CONC | CPU, RAM, browsers during a ≥ 4-account production run; batch wall vs concurrency, per batch type and size | 0 extra sends |
| G-ID / G-PREWARM replays | SO3 on stored takes; prewarm on s3 | 0 sends; CPU only |
| G-JUDGE replay | SO2 on stored stills/takes/rows; judge latency per call | 0 Muse sends; ~60 Codex calls |
| P-WEEK | `weekly_remaining_pct` before/after each batch (video and stills) | 0 extra sends |
| Upload poll | DOM signal for upload done | 0 extra sends |
| Audit P2 + P3 (R4) | 1.5-1.77× fewer renders | 48 Muse sends (audit's) |
| P-IMG | only if the Owner allows: Codex stills → Muse first frame | ~16 Codex image calls + ≤ 6 Muse renders |

## 9. Sources (read 2026-11-30)

- [F1] CR-FIQA, face image quality via certainty ratio — https://arxiv.org/abs/2112.06592
- [F2] MagFace, magnitude as quality — https://arxiv.org/abs/2103.06627
- [F3] EQFace, explicit quality for video face recognition — https://openaccess.thecvf.com/content/CVPR2021W/AMFG/papers/Liu_EQFace_A_Simple_Explicit_Quality_Network_for_Face_Recognition_CVPRW_2021_paper.pdf
- [F4] Geometry-guided feature aggregation in video face recognition — https://openaccess.thecvf.com/content_ICCVW_2019/papers/LSR/Peng_Geometry_Guided_Feature_Aggregation_in_Video_Face_Recognition_ICCVW_2019_paper.pdf
- [F5] Face image quality assessment survey — https://arxiv.org/pdf/2009.01103
- [F6] CFP frontal-to-profile benchmark (>10 % drop; worst past ~60° yaw) — https://engineering.jhu.edu/vpatel36/wp-content/uploads/2018/08/WACV2016_CFP.pdf
- [J1] Batched LLM judging is more permissive — https://arxiv.org/pdf/2609.37145
- [J2] Position bias in LLM judges — https://arxiv.org/html/2602.02219v1
- [S1] LPT / list scheduling bounds — https://arxiv.org/pdf/1801.05489 and https://en.wikipedia.org/wiki/List_scheduling
- [S2] The Tail at Scale (hedged requests) — https://www.andrew.cmu.edu/user/gaurij/18-847F-Readings/tail_at_scale.pdf ; erasure coding vs hedging — https://brooker.co.za/blog/2023/01/06/erasure/
- Audit §6a W1-W14 (how pro AI film producers work; e.g. W3 one session chains the tools, W9 best-of-2).

## 10. Codex astra findings

Model gpt-6.2-astra high, read-only, via `codex-review.sh`. Round 1 attacked the r0 table and model (exit 0).

| # | Sev | Finding (short) | Decision | Reason / change |
|---|---|---|---|---|
| r1-1 | High | SO5 ledger wrong: S051 is dialogue too; floor 18/16 not 17; G-TAKES per shot; AMBER default is a separate decision | Accepted | §4.2 ledger 18/16; G-TAKES per shot; SO5 is a per-run choice, policy text left to coordinator/Owner |
| r1-2 | High | Calibration subtracted the reprobe twice; +8 % unfounded | Accepted | Event model checked window by window (§5.2); factor withdrawn |
| r1-3 | High | Fresh film needs foundation stills; R4 does not reduce them | Accepted | Foundation 30/60 items per film, barrier + review, not divided by R4 (§5.1, row 0) |
| r1-4 | High | LPT assumed all batches ready at t0; 6.28 items/batch > cap; S053 singles | Accepted | Integer items, caps 6/4, ready times, takes of one shot never share a batch |
| r1-5 | High | 8.6 fixed by formula; judge queue, per-run compile, cold assemble ignored | Accepted | In-session costs per item/run/scene; judge latency + parallelism; cold vs prewarm assemble; G-PREWARM |
| r1-6 | High | Inconsistent ≤10 criterion | Accepted | "Robust" = HIGH ≤ 10, "possible" = LOW ≤ 10, used in §1 and §6 |
| r1-7 | High | SO3 INCONCLUSIVE can reach PASS via `passed_clips`; still thresholds | Accepted | §4.1; SO3 invariant + lane/assemble fixtures per route; still 0.50/0.35 unchanged |
| r1-8 | High | One contact cell is not enough evidence for SO2 | Accepted | Evidence by failure type, full-scene row sheets, rows with footage from s3, negative cases |
| r1-9 | High | Cooldown env is broker-wide; challenge must halt all Muse | Accepted | Scoped config before P-COOL; halt-all in invariants and G-PACE |
| r1-10 | High | SO1 race on `describe_openings` and one-shot bind check | Accepted | Promoted path + SHA, one writer, SHA re-check at eligibility and dispatch; G-HANDOFF cases |
| r1-11 | High | P-IMG outside the Muse-only delegation | Accepted | Marked Owner decision; no call before it; `keyframe_key` still-route check |
| r1-12 | Med | A4 unconfirmed; ×1.37 applied to whole run; cooldown-kept row changed two variables | Accepted | A4/A7 hypothetical; slowdown per batch from real concurrency; cooldown marginal changes only the gap |
| r1-13 | Med | QC backlog can delay redo | Accepted | QC queue in the model; 2nd worker worth 0-0.4 at 2-4 accounts |
| r1-14 | Med | Repeated `lane_spec` on refused acquires | Accepted | SO4c added; its saving later withdrawn (r2-14) |
| r1-15 | Med | `approve()`/`requeue()` refuse a live lane | Accepted | SO2 returns proposals applied by the lock holder; late-verdict and kill/resume cases |

Round 2 (last; exit 0, `STAGE_OPT_astra_out_r2.md` in the notes folder) attacked r1 and `sim2.py`. All 16 findings
were checked against the cited lines and accepted; the model became `sim3.py` and every number in §1, §3, §5, §6
and §8 was recomputed. No third round (cap 2).

| # | Sev | Finding (short) | Decision | Reason / change |
|---|---|---|---|---|
| r2-1 | High | R5 preprod 2.5 used in HIGH although R5 is unmeasured (`RULE_SCOPE_AUDIT.md:663`) | Accepted | HIGH keeps preprod 4.1 in B/C/D; R5 saves 1.6 LOW / 0 HIGH |
| r2-2 | High | Model mixed take indices and plain/variant groups in one wave; the code does not (`lane_autopilot.py:1753`) | Accepted | Wave rule modelled (k 3.1-3.4); mixing became the lever SO5b (0.6 / 0.8) inside SO5 |
| r2-3 | High | HIGH redo used 1 take; slice redos used 2 and S044/S052 failed both; verdicts on rounded values | Accepted | HIGH 3 redos × 2 takes, second failure 50 % → judge; gens 17.9-22.4; verdicts on unrounded values |
| r2-4 | High | "All levers needed for ≤ 10" not shown | Accepted | Drop-one test (§5.4): holds at A3, not at A4; claim narrowed |
| r2-5 | High | Run-2 stills mixed NOT_SENT with review redraws; redraw rate not from evidence | Accepted | NOT_SENT resent separately (today mode); redraws a fraction of FLAGGED once each (slice 0/8 → LOW 0, HIGH 0.25) |
| r2-6 | High | SO1 SHA check misses `_chain_refresh` replacing the first frame (`lane_autopilot.py:1665`, `take_chaining.py:794`) | Accepted | Check runs on the final first image + parent take SHA + frame; G-HANDOFF case: parent replaced between eligibility and dispatch |
| r2-7 | High | `shot_verdict` can PASS via legacy fields (`lane_autopilot.py:436`, `cli.py:2155,2293,2485`) | Accepted | One shared signed-verdict check for lane, promote-take, re-audit, assemble; bound to take SHA + current trim; G-VERDICT cases |
| r2-8 | High | Row sheet uses the whole clip's middle frame (`scene_row_review.py:163,245,310`), not the kept window | Accepted | Sheet from kept window + both sides of each cut; verdict bound to ids/SHA/trim/sheet hash; trim change → STALE |
| r2-9 | Med | QC/judge started at dispatch time, not when the batch lands | Accepted | Landing events in `sim3.py` |
| r2-10 | Med | Per-item coin flips made bands seed-dependent | Accepted | Seeded permutation with exact counts; asserts for n 35 / 99 |
| r2-11 | Med | Turnaround stills wait for their anchor (`lane_autopilot.py:1446`, `design_stills.json:15`) | Accepted | Anchor → turnaround dependency, 20 % anchors |
| r2-12 | Med | ×1.8 applied to stills in LOW too; slowdown untested by batch type | Accepted | Stills slowdown in HIGH only; P-CONC per batch type and size |
| r2-13 | Med | Bands assumed 2 QC workers; `qc_parallel_v1` is OFF (`lane_runner.py:717`) | Accepted | One QC worker in all bands; a 2nd worker is a marginal (+0.12 / −0.17) |
| r2-14 | Med | SO4c saving rests on one log; second spec cause unproven | Accepted | SO4c not counted until a G-PACE acquire → submit replay against `cooldown_until` |
| r2-15 | Med | G-TAKES lacks cap cases | Accepted | Cases: dialogue near cap, UNKNOWN needs 3 waves, AMBER 1, mixed wave never pairs takes of one shot |
| r2-16 | Med | GATE_VERSION in the QC cache key (`face_identity.py:654`, `cli.py:1436`) would change flag-OFF routes | Accepted | Route-scoped suffix + reference-set hash; G-ID checks context bytes / cache key are identical with the flag OFF |
