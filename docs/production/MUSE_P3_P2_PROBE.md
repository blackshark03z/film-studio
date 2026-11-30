# Muse probes P3 + P2 (R4 inputs) - PARKED (2026-12-01)

Status: **PARKED after wave 1 of 7.** The Owner dropped the <= 10 wall min/fm target on 2026-11-30, so R4
(`WP_R5_R4_PLAN.md` §5) is parked; the coordinator stopped the probes. No code change in `src/`.

Sends used: **6** (batch `p3a`, runtime lane tag `studio-rt-20261130-49`, account `acc_731af8bd`, budget was 48).
Built but never sent: 36 shots in 6 batches (`p3b`, `p2a`, `p2b1`, `p2b2`, `p2c1`, `p2c2`). **P2 is unmeasured; P3 is
measured only for 6 dialogue cells at n = 1.** The pass rules of `RULE_SCOPE_AUDIT.md` §2.9 need 3 takes per cell, so
nothing below is a final `hold_s` or `max_actions` value.

## Account state at park
- Lease `L-p3p2-p3a-ap0_video_0-video-acc_731af8bd-1`: RELEASED (broker `lease_pool.sqlite3`, read-only check).
- No `muse_halt.json` (only the `.lock` file); no quarantine set by this session.
- Three other leases of `agent:film-farmer25_s2` (one ACTIVE, two QUARANTINED_PENDING_RECONCILE) belong to the s2 film,
  not to this probe; untouched.

## Wave 1: P3 dialogue (6 sends, 1 take per cell, 10 s, static camera)
Design: the authored business_line (BL) is a silent pre-action + a line merged into one 10 s render; the control (D)
is the same pattern as a single authored beat. All six have `pre_action_s` 3.5 and the line from 4.0 s.
Review: 0.5 s timestamped 5x4 contact sheets (one grid per take) read by this session; speech span from the code QC
(Vosk). Sound not heard. QC = the lane's code QC (`qc_audit_report.json`).

| cell | shot / framing | planned line | heard span (s) | pre-action visible | usable window | QC |
|---|---|---|---|---|---|---|
| BL1 | s2 S512+S513, OTS MCU | 4.0-6.1 | 3.84-6.36 | yes (boy stares down, then looks up at 4.0) | [0, 7.5]; the foreground man turns his head at ~8.0 (not in the prompt) | PASS |
| BL2 | s2 S514+S515, TWO | 4.0-6.8 | 4.56-8.10 (end +1.3 s) | **no** (Andre already kneeling at 0 s, hand on shoulder not seen) | [0, 9.5] stable, no cuts | REJECT: `DIALOGUE_MISMATCH` (`NEGATION_MISMATCH`) |
| BL3 | s3 B008+B009, OTS MCU | 4.0-8.6 | 3.86-7.84 | yes (static by design: jaw tight, slow breath) | [0, 9.5] | REJECT: `FACE_IDENTITY_DRIFT` on Andre |
| D1 | s2 S508, MS | 4.0-8.6 | 4.10-8.34 | yes (cardigan drawn closed 1.0-2.5) | [0, 10], clean hold after the line | PASS |
| D2 | s2 S522, MS | 4.0-6.1 | **8.46-10.0** (start +4.5 s) | partial (head turn / lean 1-2.5; phone not seen) | [0, 10]; a 9.5 trim would cut the word "finally" | PASS |
| D3 | s2 S525, MS | 4.0-8.5 | 5.34-8.56 (start +1.3 s) | yes (arms lowered, glance 2-3; "rises from the bench" not seen, he is standing at 0 s) | [0, 9.5]; arms spread again 5.5-10 | PASS |

Readings (n = 1 each, indicative):
1. **The merge pattern fits one 10 s render on Muse in 6/6 by ASR span:** the line finished at <= 8.56 s in 5/6; D2
   ran to the clip end. So "pre-action 3.5 s + line <= ~4.6 s" is reachable; a 6 s `pre_action_over_6s` guard is not
   contradicted.
2. **Timing drift is the risk, not capacity.** Heard line start vs the authored 4.0 s: BL1 -0.2, BL3 -0.1, D1 +0.1, BL2 +0.6, D3 +1.3, D2 +4.5 s (BL2 also ends +1.3 s late).
   Any trim writer must take the speech span from QC (hard fact), not from the authored 4.0 s.
3. **Pre-action actually performed: 4/6 yes, 1 partial (D2), 1 no (BL2).** Props and posture changes (phone down,
   kneel + hand on shoulder) are the ones that did not show; self-contained body moves did.
4. **Two code-QC rejects look like QC false positives, not take defects** (n = 1, not proven): BL2 was heard as
   "No son, we are not nothing." and the QC flagged a negation move; BL3 is a screen-right back-of-head / profile
   Andre, the same pattern as the face-identity flags noted in `MUSE_STAGING_PROMPT_PROBE.md` (supports SO3). The
   autopilot reported ITEMS_FLAGGED for exactly these two.
5. Partial `hold_s` (upper bound only, one take per cell): dialogue MS >= 9.5 (D1, D3), dialogue OTS/TWO >= 7.5-9.5
   (BL1-BL3). Machine-clean prior from 348 earlier takes (upper bound, unmeasured here): SIL WS 9.5, TWO 8, MCU/CU 6,
   INSERT 6.5, MS 0, DLG MCU 5, DLG MS 9.5, DLG OTS 0, DLG TWO 0. The 6 cells above are consistent with DLG MS 9.5 and
   do not support the prior's 0 for DLG OTS / TWO (BL1-BL3 produced usable windows), but one take is not a measurement.

## Not run (what is ready)
42 shots built by `D:/film-work/_codex/muse_p3p2_build.py` (outside the repo): 12 silent sources (WS, MS, MCU, TWO x 3)
x arms A (recompile), B (MULTIACTION wrapper), C' (`merge_beats`, then compile), plus the 6 dialogue cells above.
Scratch projects `C:/Temp/muse_p3p2_<batch>` exist for all 7 batches (shuffled, seed 20261130); only `p3a` was sent. To
resume: `afp-film lane onboard` + `lane autopilot --spec` with the spec writer `muse_p3p2_spec.py`, one batch per
wave, cooldown 30 s, `max_sends` 6, a free account, QC retakes OFF.

## `beat_merge` reachability (0 sends, measured while building)
- Real path: in s2 almost all silent chains are refused; the reachable merges are `business_line`: BL1 s2 B512+B513,
  BL2 s2 B514+B515, BL3 s3 B008+B009 (all `pre_action_s` 3.5). Silent reachability on the real path: s3 S032+S033 (MS).
- MCU is mergeable (`protected` CLOSE = {ECU, CU} only); inserts and director_pass_fill stay protected.
- Guards seen to fire: `prop_window_anchor`, `prop_state_differs`, `cast_differs`, `over_9.5s`, `pre_action_over_6s`,
  `line_over_capacity`. Four candidate sources were replaced because they could not merge (two `over_9.5s`, two with no
  merge partner).
- **Caveat:** the 12 silent C' arms are synthetic clones (the authored 2nd beat shares the 1st beat's number), so
  `prop_window_anchor` was bypassed for the clone only (the survivor keeps the anchor). All 12 then pass the guards as
  [b1, x2] with the same prefix and suffix as arm A. They show the merge can compile, not that real chains merge.

## Evidence (git-ignored / outside the repo)
- Takes: `C:/Temp/afp_films/muse_p3p2_p3a/takes/P3_*_v1_t1.mp4`; contact sheets, copies and facts:
  `D:/FilmStudio/projects/_muse_p3p2_probe_review/` (`sheets/`, `takes/`, `p3a_facts.json`).
- Autopilot log `C:/Temp/afp_films/muse_p3p2_p3a/_probe/autopilot_w1.log`; plan note in the coordinator's shared notes
  folder (`p3p2_probe_plan.md`).

## If R4 is un-parked
Run `p3b`, `p2a`, then `p2b1/2`, `p2c1/2` (30 sends), 3 takes per cell for the cells that matter (the 6 dialogue cells
need two more takes each: 12 sends), with the speech span taken from QC and the trim point set from it.
