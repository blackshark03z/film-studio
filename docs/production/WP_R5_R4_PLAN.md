# WP R5 + R4 plan (audit `RULE_SCOPE_AUDIT.md` §5, planned 2026-11-30)

Status: PLAN. No code yet. Coordinator draft, not Codex-reviewed (pre-review is step 0 of each WP, see §5).

## 1. Why now

`STAGE_OPTIMIZATION_20261130.md` §6: on 3 accounts the ≤ 10 wall min/fm line needs SO1+SO2, the cooldown cut, SO3
**and R5 + R4** (config D 9.47, C + SO5b 9.84, D + SO5b 9.11; each is over 10 without R5). Both are audit estimates
and unmeasured: R5 = preprod 4.1 → 2.5 min/fm (LOW only), R4 = 1.5-1.77× fewer renders (gens/fm 17.9-22.4 → 9.8-14.8).

## 2. Dependency: R3 first, minimal

Audit §5: R4 and R5 both read the provider capability profile (R3). Plan R3 as small as R4/R5 need:
- Schema + the Muse profile only for the fields R4/R5 read: `hold_s[type × audio]`, `max_actions[type]`,
  `families{name: VERIFIED_RED | PORTED | UNKNOWN | OK}`, `unknown_cap` (Muse 3, dialogue ≥ 2; AFP 1),
  `text.diegetic_text`, plus `cooldown_s` (already shaped that way by SO4 `send_pacing.py`, so R3 absorbs it).
- Flag `capability_profile_v1` default OFF; flag-off output byte-identical (audit test 5; registry tests
  `test_provider_boundary_registry.py:139-146`, `test_provider_routing.py:32` updated in the same WP).
- The AFP registry fold-in stays in R3 as the audit wrote it; nothing beyond that.

## 3. Probes first (Muse sends, no Owner approval; 0 code)

| probe | for | sends | state |
|---|---|---|---|
| P3 usable hold per (type × audio) at 10 s | R4 | 0 + 12 | re-measure from MUSE_IO_STUDY + MULTIACTION first |
| P2 max ordered actions per type (+ arm C' = `beat_merge`, + two-shot cell) | R4 | 36 | MULTIACTION had 6/12 in window |
| P4 ported RED/AMBER families on Muse I2V (19 families, n=2) | R5 | ~38 | not run |
| P5 cast in frame (4-5 in wide, 4 in medium, n=3) | R5 | 9 | not run |
| P1 readable letter on I2V | R5 text split | ~6 | insert half done (`MUSE_STAGING_PROMPT_PROBE.md`: full-frame insert readable 10 s; held letter → invented text); I2V cell left |

~100 sends ≈ half a day on one account. Run them on an account that no film lane holds, one probe per batch
(AGENTS.md: one change per benchmark). Verdicts by model review on contact sheets; pass rules as in audit §2.9.

## 4. R5 preprod simplification + keyed rater

Order inside R5 (cheapest proof first):
1. **Director patch per beat (OE2)** — 0 sends, largest preprod lever (director 831 s vs lens waves 126 s). Reject
   per failing beat, keep the good ops; keep `must_show` across retries; the rater resolves pronouns ("on it")
   before rating. Failing tests first: the three WP P b5 errors (`WP_P_PREPROD_CONVERGE.md:26, :343`). This is the
   "P-design" scope cut put to the Owner on 2026-11-30; it is already R5 work, so no extra WP is needed.
2. `rate_shot(shot, bible, profile)`: L18/L27 enter the Muse profile as VERIFIED RED; with the flag ON a PORTED
   family becomes UNKNOWN on Muse until P4 confirms it, and uses the provider's UNKNOWN cap.
3. Text split (T1-T5, T10, T8 `blank_sign_v1`) behind `text.diegetic_text`; `hands_on_small_prop` stays separate.
4. AFP Gate 3 and the CLI `generability` command pass the route (G10; `plan.py:589-592`, `cli.py:1321`).
5. Sparkle exception keyed to Flow (B6).
6. Lens fold into one model review: last and optional (saves ≤ ~2 min/run); only after each lens lesson maps to a
   code or a profile field.
7. Promote proven flags, delete old paths (OE5, rolling).

Acceptance (TECHNICAL / PRODUCT kept apart, AGENTS.md):
- TECHNICAL: focused tests + flag-off byte-identical goldens; no RED family sent; preprod gate still blocks the
  WP P b5 cases.
- PRODUCT: a fresh-film preprod run (farmer sample bed) passes preprod with preprod wall ≤ 2.5 min/fm (from ~4.1)
  and no lost `must_show`.

## 5. R4 shot-level plan

1. **Measure first (OE3, 0 sends)**: count mergeable pairs on s3 with prop-state boundaries kept hard. D1 refused
   every merge (`WP_D_SHOT_DESIGN.md:130`); if pairs stay few, R4 shrinks to longer holds on dialogue and wide shots.
2. `hold_s` by (type × audio) and `max_actions` by type from P3/P2, applied in every trim writer and consumer
   (A1/A3, `preprod_director.py:1230`, `shot_design.py:486-490, 575-608`). Two actions stay off for a type until
   P2 passes for that type.
3. `beat_merge` ON only with the three guards (audit §5 "R4 merge guards": type budget not 9.5 s; carriers unioned;
   cross-route members refused on both merge paths).
4. Goldens for the legacy, dialogue and hybrid paths.

Acceptance:
- TECHNICAL: s3 recompile planned gens/fm ≤ 12 (D1 was 16.35); master length within the SRT plan; QC speech span and
  pre-action survive the trim (P3 dialogue case).
- PRODUCT: one slice render (same bed as `SLICE_20261130.md` / slice2) with realised factor ≥ 1.5× and redo no worse
  than the slice baseline.

## 6. How it runs

- Sequence: R3-min → (probes P3/P2/P4/P5/P1 on a free account) → R5 step 1 in parallel with the probes (0 sends) →
  R5 2-5 after P4 → R4 after P2 + P3.
- Every WP: invariant checklist in the brief; Codex astra pre-review (gates/preprod are risky, feedback-precheck);
  cap 2 Codex rounds; flags default OFF; an open High keeps the flag OFF; executors in their own worktrees, merged
  one at a time by the coordinator.
- Out of scope: R6 renderer (largest blast radius, last), scene-streamed preprod (revisit after R5), GP5.
