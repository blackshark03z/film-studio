# Gap close plan before real production (2026-11-28)

Owner 2026-11-28: "Hoàn thiện các gap trước khi sản xuất thật, không lại phải đi vá" — every known gap is closed
before real production starts. farmer25_s3 keeps running as the sample/benchmark bed; it is not real production.

## Rules (all WPs)
- One WP = one branch in its own worktree, one new flag `world_rules.<wp_flag> is True`; flag OFF = byte-identical.
- Every fix ships with a test that fails on main and passes on the branch. Report: branch, sha, test command + tail.
- Children never run Codex (one Codex at a time): the coordinator queues one Codex review per WP, max 2 rounds,
  fixes Highs, merges with the flag OFF.
- "Done" for the whole plan = all WPs merged AND one benchmark on a farmer sample with every merged flag ON shows
  zero HARD preprod findings and no new defect class. A defect found there goes back to its WP, not a patch.

## Base
main after the two in-flight merges: preprod-guard (`claude/preprod-guard-next12-d4da63` 64c033ed) and craft-s2
(`codex/craft-s2`, the 9 S-size items of GAP_S2_REMEASURE_20261128.md). WPs branch from that main (coordinator sends
`GO base=<sha>`; the child runs `git merge --no-edit <sha>` before editing).

## Work packages (file ownership avoids two writers on one file)
| WP | Owner | Items | Main files |
|---|---|---|---|
| G1 authoring | Sonnet session | F04 motif plant/payoff check; Q12 emotion_in/out state patch -> persona cue; S22 vehicle/animal ledger kind/look/state; S21 one blow-reaction per shot (split beat); S05 authored weather per scene/variant; H24 authored light source/practicals per variant into prompts | preprod.py, preprod_review.py, preprod_director.py, location_graph.py, take_chaining.py (weather read) |
| G2 blocking + cut grammar | Sonnet session | Q06 strand/axis for intercut; S11 group/master fill for 3+; C08 size progression per scene; lead_face: `_mark_lead_face` derives from framing + who faces camera for dialogue OTS/profile beats | blocking.py, director_pass.py |
| G3 compiler + refs | Sonnet session | F03 chapter charge curve -> size/rhythm bias; N13 prop anchor object-only (no interior/background); insert prompts (lead_face_required=false) drop the face description; F12 voice pin (check Muse adapter audio-ref capability; if none: document + WARN) | causal_state.py, screenplay_compiler.py, ref_pack.py, keyframe_composer.py |
| G4 take QC | Codex | L70 absolute size check from frame 1 vs planned framing; profile/size-aware face identity check (no threshold widening; profile/small face routed to a profile check, not waived) | studio_face/take_drift.py, studio_face face gate |
| G5 lane | Opus session | speed-t r2-H1 + the 2 High of the Codex attempt (recovery save order lane_runner.py:1180; settled-only reconcile :1378); autopilot never replaces an approved still without a fresh review verdict | film_pipeline/agentic/lane_runner.py, lane_autopilot.py |
| G6 post | Codex | Pack B Mediums (bgm stop/start false cues, ON PHONE label without model_first_preprod_v1, negated ambience cued); Pack A Mediums (dissolve rounding drift, last clip padded past source); scene_grade works without scene_boundary_v1 (scene_id fallback); craft-s2 Lows | master_assembler.py, sdh, otio export, scene grade |
| Pack C | agy (Owner-run) | bench-report 5 High | bench report |
| G7 leftovers | Codex, after G1/G2/G5 merge (same files) | Open Mediums of the 1127 Codex finish lanes: WP-MF2 (speaker_turn_merges false HARD on a phrase repeated in one cue; __mf_bridge shot loses the inherited prop sheet in _prop_refs); NEXT-10 (PASS does not cap a HYBRID_VO extension past the judged span; an unrelated reviewer "ok" clears all flags); NEXT-9 (chain_step fill split from its time-jump anchor; auto location overlays split an intercut into rows; numeric-suffix scene id inherits another scene's blocking); s3 06:25 finds: negation check false positive on a contraction ("family's" -> "family is"); beat `dialogue` field carries narration ('Then, quietly,' / 'He exhaled slow and whispered...') -> WER inflated and SRT prints narration (needs a preprod validator: dialogue = spoken words only) | preprod_review, keyframe refs, lane review, director_pass/blocking |

2026-11-28 06:40 update: Pack A Mediums (dissolve rounding, tail padding) were fixed by agy on `agy/otio-fix-r2`
992a2988 (Codex NO_HIGH) and left G6. Pack B Mediums sit with agy (`agy/sdh-fix-r2`), so they are not in G6 either.
G6 now = scene_grade scene key without scene_boundary_v1 + NEXT-13 J/L laps under HYBRID_VO (flag `gap_g6_v1`).
No craft-s2 Lows were recorded (the r2 review found no High or Medium, and the review did not list Lows).

Shared file note: G1 (Q12) and G3 may both touch screenplay_compiler.py; the coordinator resolves at merge.

## Order
1. Merge preprod-guard + craft-s2 (in progress). 2. GO to G1/G2/G3/G5 with the base sha; Codex G4 then G6.
3. Merge each WP as it passes. 4. Benchmark all flags ON on a farmer sample. 5. Fix-back loop (1 round per WP).
6. Owner: real production go.

## Progress (2026-11-28 18:00, coordinator)
All flags OFF on main. Codex round cap reached for G1-G4/G6: fixes after the last round are verified by exact-repro
tests only, not re-reviewed.
| WP | State | Codex |
|---|---|---|
| G1 | r1 fixes 80f14377 + r2 fix e039e09b merged | r1 2 High/6 Medium fixed (M1 WONTFIX by design); r2 1 High fixed after the cap |
| G2 | r1 fixes 309a8c6d + r2 fixes 57502d28 merged | r1 3 High/4 Medium/1 Low fixed; r2 1 High + 1 Medium fixed after the cap |
| G3 | r1 fixes 1d45fa97 + r2 fixes 97096444 merged | r1 7 Medium/1 Low fixed; r2 3 Medium fixed after the cap |
| G4 | merged f0c212e6 | r1 2 High fixed, r2 2 High fixed (cap) |
| G5 | merged 3f63ea9a | r2 0/0/0 (closed) |
| G6 | merged 33cbc680 | r2 0/0/0 (closed); real FFmpeg master byte parity checked in the benchmark |
| agy SDH | sdh-fix-r2 bbdc5bea merged | 4 rounds NO_HIGH; the 2 open Mediums fixed after (negation scope, "nearby") |
| G7a | codex/gap-g7 a3aa3443 merged (L84 contractions, L85 narration leak, L89 stray-speech trim) | r1 1 High/3 Medium/1 Low fixed; r2 1 High fixed after the cap (positional expansion); r2 3 Medium OPEN (L85: false HARD on `I said, "Stay here."` / `Say "Go." Then wait.`, adverb before a first-person speech verb; miss on single/curly quote closed before attribution) |
| G7b | 9bd4c3a4 merged (L86 arrival insert, L89 silent listener in director_pass, flag gap_g7b_v1) | r1 pending (combined G7b/G8/G9) |
| G8 | c20850cd merged (still presence, still-row review, flag gap_g8_v1) | r1 pending |
| G9 | b24b4b1d + assembly hold 68586ff0 merged (temporal objects, TEMPORAL_REVIEW_PENDING clears only on reviewer evidence covering each flagged span) | r1 pending |
| test-rel r2 | c87de135 merged (disk gate, monkeypatch.undo, wall-clock QC bound) | - |
Dry preprod, all flags ON (report branch 0e759f04, run on 91ddb94a without G6-G9): HARD open on s3 0 -> 29 (9
SET_FACT_NAMES_CHARACTER real, 8 STORY_FIELDS_MISSING = s3 predates a1_fields, 8 SEGMENT_SPEAKER_MERGE, 4 ENTITY_*
incl. "dog tags" false positive). s3 cannot be replayed as-is with all flags ON: the benchmark needs the authoring
waves re-run or a fresh project. Fix-backs in progress: (a) ENTITY multi-word prop + remedy, (b) single-narrator rolling
caption speaker split, (c) scene_boundary_v1 + director pass dropping a bound fill on a frozen project, (d) craft_s2
double period, (e) `preprod review --code-only` traceback without beats.json.
Wide run 2 on s2: 5424 passed; the 153 failures sat in tests/test_lane_runner.py + tests/test_round_b_halt.py under
load with D: near full, 287 passed alone.
Next: Codex r1 on G7b/G8/G9, merge fix-backs (a)-(e), then the all-flags benchmark on a re-authored or fresh farmer sample.
