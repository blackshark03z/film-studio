# Ship-stable plan (2026-11-29, rev 2 after Codex astra high round 1)

Owner: "Lên kế hoạch ship stable nhé". Finish line unchanged: `SHIP_STOP_LINE.md` (stable + Owner-approved master +
<= 10 wall min per film min, one fresh farmer sample run). s4 missed it in preprod, so by the stop line's outcome
rule anything beyond the retro's (a)+(b) is new work and needs the Owner's scope decision (section 1).
Method = retro section 7: constraint first, fast loop before full run, ONE change per measurement against the s3
baseline, and every measurement says which change it isolates.

## 1. Owner decisions (WHAT)
1. Scope: lift the freeze for exactly WP P + WP S + WP D below (recommended), or P only (retro (a)+(b)) and decide
   the rest from its numbers.
2. Accounts: done 2026-11-29 (Owner added 4; 5 FREE in the broker, 3 more READY once WP S closes the stale s2 leases).
3. Separate experiment E1 (Owner 2026-11-29, outside the P+S+D ship scope): **segmented pipeline**. Today preprod
   runs for the whole film (director answer ~24 min on a ~90 KB task) before any still or video starts, while the
   Muse accounts sit idle. E1 = one film-wide bible step, then preprod per segment (chapter or ~1 film min) in a
   pipeline: segment n renders video while segment n+1 is in preprod/stills. Expected: smaller, parallel director
   tasks and preprod hidden behind video wait. Risk: continuity across segment edges (props, character state, story
   facts). Video itself is already parallel per shot across accounts (wave_scheduler), so E1 adds no render
   capacity. Measured first (speed lane, no change to the ship path); it enters the ship config only on a new Owner
   decision with the numbers.
Everything else (HOW, order, reviews, Muse sends) is delegated.

## 2. Steps (<= 7)

| # | step | done = (evidence) | runs |
|---|---|---|---|
| 1 | **WP P - preprod converges** (retro (a)+(b), 0 Muse sends). restage_red respects director-patched beats; P1-4 still-row rebuild cannot turn STALE into PASS; baseline = s3 flag set + `muse_request_10s: true`; 0-send recompile of the 66 s4 shots + B012 trace to its final prompt; P1-1 path traversal and P1-2 bench_report alias ride along. **Measurement rule:** `preprod auto` reloads `auto_state.json` and keeps the round count (`preprod_director.py:1264,1337`) and the CLI does not pass `max_rounds` (`cli.py:651`, default 3). So: add a `--max-rounds` CLI flag, and each A/B arm ((a) same flags, (b) s3 flags) starts from a copy of the same pre-round-1 inputs with no `auto_state.json`, run with `--max-rounds 1`. | Both arms converge in 1 round under an enforced cap of 1, preprod <= 2 wall min per film min (~8 min for 4.2 min). If the lens review still churns: option (c) lens findings advisory beyond S1 codes, as a separate measured A/B. | child, Opus or Codex implementer; astra high r1 |
| 2 | **WP S - stops seen in real runs** (parallel with 1; lane/QC files only, no preprod files). (0) audited close of the 3 stale AMBIGUOUS farmer25_s2 leases that block 3 READY accounts (`lane intake --reconcile-no-result`); (i) ACCOUNT_NOT_ACTIVE shots are left unsent instead of re-routed to a live account (seen today); (ii) the strict face gate KF_LEAD_FACE_WEAK refuses a chain first frame where the lead looks down (chain probe ran `--no-strict-face`); (iii) one overdue job must not stop the run: with `wave_scheduler_v1` OFF a held job goes straight to STOP_HELD (`lane_autopilot.py:607,2202`; s2 lost 9548 s). The scheduler (wave packing, default producer timeout, no duplicate full QC) is part of the ship config, so it is tested here, alone, in a scratch lane with one deliberately overdue job; (iv) STOP_CHAIN_REFRESH: Windows 0xC0000142 process-init failure, autopilot refreshes twice then stops the run (`lane_autopilot.py:1490-1502`); test a transient refresh failure before a chained shot and recover without a manual restart. No runtime tag here (see step 4). | Each stop reproduced in a test, fixed, test green; scratch lane run with `wave_scheduler_v1` ON, one dead account and one overdue job finishes without hand help. | child, Sonnet + astra high r1 (lane = Muse spend) |
| 3 | **WP D - shot design v2 from the probes** (only after 1 converges). Three changes, three measurements, never bundled: **D1 compile check + merge** (reviewer frozen at today's version): every position statement agrees (layout/continuity/opening/blocking); opening state written by the model from the frame that is actually sent as `first_frame`; one face line per character; no bible trait/habit lines in video prompts (probe case 2, case 4, S006 text-vs-frame). Merge consecutive same-angle beats of ONE actor into one 10 s generation with <= 3 ordered actions (held in cases 1, 5, 6); not merged: hand contact between characters (CH_2, CH_6 hand morph); dialogue stays MCU/OTS (3 of 6 dialogue takes cut); chain only inside one continuous moment. **D2 chain path = production path:** production keeps the next shot's own `first_frame_path` and only adds the previous take's frame to `extra_refs` (`take_chaining.py:697-714`, `lane_plan.py:335-345`), unlike the probe. Decide and test one rule: a chained shot's `first_frame` input IS the last clean pre-cut frame of the previous take, and the opening-state text is written from that same file; a test asserts the sent `first_frame` hash equals the chain frame. **D3 reviewer calibration** measured separately on the same fixed take set (the 24 Owner-judged probe takes; it failed 1_A that the Owner passed): agreement with the Owner before/after. | D1: 0-send recompile of s3, planned first-pass generations per film min <= 12 with rule-allowed merges only (s3 planned 16.4 = 69 shots / 4.22 fm; its 38.6 is ACTUAL sends incl. redos, factor 2.35), projected-actual and the redo factor that reaches actual <= 15 reported, every story fact still carried, compile check 0 contradictions. D2: test green on a chained pair. D3: agreement with the Owner up, no Owner-FAIL take passed. Planned numbers only; actual numbers come from step 4. | child, Opus; astra high r1 |
| 4 | **Integrate, tag, slice.** After P, S, D are merged: build a NEW runtime tag (runtime checks out the annotated tag's commit and refuses to rebuild a tag, `runtime.py:475-487`), verify the tag's commit contains P/S/D before measuring. Ship config = s3 baseline + P + S + D + `wave_scheduler_v1` ON (as tested in step 2) + `assemble_fast_v1` ON; all other flags OFF (qc_parallel_v1 4 High open, spec_takes_v1 no astra pass). Run 1 film minute, fresh, end to end. | stage_times per bucket vs section 3, plus ACTUAL renders (incl. rejected candidates and redos) and ACTUAL master seconds -> actual generations per film min. Projected > 10 wall min per film min -> stop and report the breakdown (outcome rule); because each change was measured alone in steps 1-3, the report names which one to keep or drop. Owner looks at the slice. | coordinator |
| 5 | **Benchmark: fresh full farmer sample** on the same tag and config, unattended. | Runs without hand edits; creative review PASS; measured wall min per film min. | coordinator |
| 6 | **Owner reviews the master** -> ship, or per the stop line: report and cut scope. | Owner decision recorded. | Owner |

Parallelism: at most 2 children (P + S, then D). The benchmark gets the usage window. Codex astra high on code with
an explicit scope and stop rule (no High in scope -> stop; 2 rounds max). STATUS keeps one flag readiness list.

## 3. Speed budget (wall min per film min; ship line <= 10)

Today = WALL_TIME_BREAKDOWN_20261127 (ap1 / s2, exclusive attribution), preprod from s3/s4. The rows sum to
85.1 / 137.0 because preprod is added here; the original measured windows were 84.1 / 124.8 (s2 preprod was outside
its window).

| bucket | today | projection with the levers in this plan | how | proven? |
|---|---:|---:|---|---|
| Between rounds / idle | 39.7 / 81.4 | 0.5 | wave scheduler + no STOP_HELD / STOP_CHAIN_REFRESH (WP S), no agent turn between stages | no |
| Preprod | 4.5 / 12.4 | 2.0 | WP P | no |
| Stills | 5.0 / 7.2 | 1.5 | merged beats need fewer keyframes (D1) | no |
| Video wait | 21.2 / 21.3 | 3.0 | 15 ACTUAL gens per film min (= planned x redo factor; D1 cuts planned, compile check + D2 + D3 cut redos), full 6-slot batches, 4 live accounts: 4 x 191 s / 60 / 4.2 = 3.03 (1 account: ~8.4) | render time yes, gens/min no |
| QC / judge | 5.7 / 9.4 | 2.2 - 3.7 | scales with generations: x 15/38.6 | no |
| Assemble | 6.9 / 3.7 | 1.45 | assemble_fast_v1, cold 1.447 (warm 0.300) | on a copy |
| Lane overhead + intake | 2.1 / 1.6 | 0.5 | full batches | no |
| **Sum** | **85.1 / 137.0** | **11.2 - 12.6** | | |

Honest reading: even if every unproven lever works, the plan as written projects 11.2-12.6, above 10. The gap
(1.2-2.6) has to come from QC overlapping video wait instead of following it (exclusive QC time -> near 0 when QC of
batch n runs while batch n+1 renders; the wave scheduler is the place to check this in step 2) and from the warm
assemble path (1.45 -> 0.3). Both are unmeasured. The step-4 slice is the checkpoint: if it projects > 10 the outcome
rule applies (stop, report, Owner cuts scope) - no new gap work without the Owner.

## 4. What does not change
- The ship film stays in English (Vietnamese was only for the Owner's probe review).
- Caps: 1 director round, 2 attempts per still/take, 2 Codex rounds per WP.
- No other gap work; open items stay logged in the retro.

## 5. Estimate
P ~3-4 h and S ~3 h in parallel; D ~4-5 h (three measurements); integrate + tag + slice ~1.5 h; full run ~45-60 min
if on budget. About 1.5-2 days, mostly unattended.

## 6. Review log
- Codex astra high r1 (2026-11-29): 8 findings (7 High, 1 Medium), all accepted and applied in rev 2: enforced
  max-rounds 1 from a fresh pre-round state (P); wave_scheduler_v1 tested and in the ship config; runtime tag built
  after integration and its commit verified; chain path aligned with production `first_frame_path`; actual renders
  and master seconds recorded in the slice; D split into D1/D2/D3 with the reviewer frozen; budget arithmetic
  corrected (11.2-12.6); STOP_CHAIN_REFRESH added to WP S.
