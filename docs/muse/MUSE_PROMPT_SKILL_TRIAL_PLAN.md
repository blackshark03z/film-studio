# Trial plan: ideas from `masonmosen/muse-video-prompt-skill` (2026-11-23)

Source: https://github.com/masonmosen/muse-video-prompt-skill (MIT, 127 stars, last push 2026-11-05). Read in full
(SKILL.md, CONSTITUTION.md, 7 reference files, `bin/extract_frames.py`). Nothing is vendored or installed; we
write our own variant only for the parts that win the trial below.

**Owner rule for this trial:** adopt a change only if it measurably improves our current video quality. Default
outcome is "keep what we have".

## 1. What the skill is, and what we already do

The skill is a prompt-writing workflow for Muse's built-in `media.generate_video` (Chinese, Taiwanese-Mandarin
dialogue by default, single 10 s clips, frame extraction for self-check, case cards).

| Skill idea | Our pipeline today | Delta |
|---|---|---|
| Character description reused verbatim in every prompt | `look_verbatim` required by `screenplay_compiler` and `keyframe_composer` | none |
| Time-coded beats inside the 10 s clip | `[0-0.5s] ...` timelines in compiled prompts | none |
| Declare aspect ratio, camera, sound, "no ..." list | compiled: "exactly 16:9", camera rig line, `Sound design:`, no text/watermark/lens look | partial |
| 10 s hard limit, long scenes split into segments | 10 s shots, one shot per beat | none |
| Frame extraction to check prompt adherence | contact sheets, QC engine, creative review | none |
| Case cards per experiment | lessons ledger (film-lessons) | none |
| **Six labelled sections** (Characters / Scene / Timeline / Camera / Sound / Reference scope / Restrictions) | one run-on paragraph | **H1** |
| **Reference scope line** ("use the image only for the face, not clothing/background") + explicit identity-lock line | first frame + refs, no scope line | **H2** |
| **Failure-mode negatives** (no face drift, no body-proportion change, no clothing deformation, no finger deformation, no clipping, no skin smoothing) | text/watermark/lens negatives only | **H3** |
| **`resume_from_snapshot_id` chain** for consecutive segments of one scene | snapshot_id recorded in receipts, every request is a fresh run | **H4** |
| ASCII-only reference file names (non-ASCII upload -> 400) | not checked | hygiene guard, no trial |

Not taken: Taiwanese-Mandarin default, "user signs off every prompt" (Owner delegated this), Seedance route (other
provider = Owner), Chinese-only replies.

Our own research is deeper on H4: R30/R48 (`docs/muse/research/Bao-cao-tong-hop-kiem-chung-Muse-FINAL.md`) measured
snapshot alone at the seam ~9-11 dB vs endpoint image ~35-37 dB, snapshot + endpoint 35.35 dB with better motion
continuity (0.909), but one clip per arm; cross-scene stability is "not verified". The skill's 3-segment mahjong case
is anecdotal. So H4 is a real open question, not a known win.

## 2. Hypotheses

- **H1+H2+H3 ("six-part prompt", arm B):** same content as the current compiled prompt, re-laid out in labelled
  sections, plus the reference-scope line, the identity-lock line and the failure-mode negatives. Expected effect:
  fewer identity drifts and deformation defects, better timeline adherence. Risk: longer prompt dilutes the action
  beat, more refusals.
- **H4 ("chain", arm C):** for two consecutive shots of the same scene, shot N+1 = arm B prompt + endpoint frame of
  shot N + `resume_from_snapshot_id` of shot N. Expected: same face/voice/props across the cut. Risk: serial (cannot
  batch in parallel), drift compounds, more refusals.

## 3. Design (runs inside P1, no extra film)

Test bed = the P1 farmer 2-min demo shots, after S5 is merged (tag -7) and the P1 pack and keyframes are approved.
Every trial clip is a candidate take for the film, so the spend is not wasted.

- **Shots:** 6 shots, stratified: 2 dialogue, 2 action/insert, 1 two-character interaction, 1 wide/establishing;
  plus 2 consecutive same-scene pairs for H4.
- **Arms:** A = current compiler (baseline), B = six-part, C = B + chain (pairs only).
- **Takes:** 2 per arm per shot (Muse variance); two takes of one shot never share a batch (OWNER_POLICY).
  About 6x2x2 = 24 clips for A/B + 2 pairs x 2 takes = 8 clips for C (with their A/B counterparts already in the
  24) = ~32 clips, ~6 batches, well under one account's weekly quota.
- **Same everything else:** same keyframes, same accounts pool, same day, same resolution; arm order interleaved
  across batches.
- **Implementation:** `screenplay_compiler` gets an opt-in `prompt_style="sixpart"` (default unchanged, golden test
  that arm A output is byte-identical); chain mode needs the lane to pass `resume_from_snapshot_id` + an endpoint
  image for one request: check S5/lane support first; if missing, H4 moves to round 2 and is not hacked in.

## 4. Measures (fixed before the first send)

Hard gates (any regression = arm fails):
1. QC engine pass rate (duration, single take, no text/watermark, no lens look, gaze/addressee rules).
2. Refusal / failed-generation rate.
3. Dialogue: STT word error vs the script line (vosk), on dialogue shots.

Quality scores:
4. **Blind creative review**: clips renamed to random ids, contact sheet per clip, scored with the
   film-creative-review rubric (intention, performance, legibility, composition, slop checklist) by a reviewer that
   does not know the arm; a second blind opinion from Codex/ChatGPT on the same sheets.
5. **Identity**: face similarity of each clip's frames vs the approved anchor (the identity metric used in the R-series
   if still runnable; else blind same/different rating), and within-clip drift (first vs last second).
6. **Timeline adherence**: per-beat hit rate (each `[t-t s]` beat seen at roughly its time).
7. **Defect count**: hands/fingers, clothing deformation, clipping, face drift, skin smoothing.
8. Chain only: seam PSNR/SSIM at the cut (R30 method), cross-cut face similarity, prop/hand state.

## 5. Decision rule

- **Adopt B as the compiler default** only if: no hard-gate regression, AND blind creative score B > A on at least
  4 of 6 shots, AND defect count or identity better with neither worse.
- Mixed result -> round 2 ablation (H1 layout alone vs H2+H3 lines alone) on 6 new shots before adopting any part.
- Tie or worse -> keep the current compiler; record the result in the lessons ledger; close the trial.
- **Adopt C (chain)** for same-scene consecutive shots only if seam and cross-cut identity beat B with no rise in
  refusals, confirmed on a second scene.
- Regardless of outcome: add the ASCII file-name guard for reference uploads (hygiene, no quality claim).
- Any adoption ships behind the flag first for one more film, then becomes default; Owner sees the A/B contact sheet
  with the demo.

## 6. Steps

1. (after S5 merged + tag -7, P1 pack and keyframes approved) Executor implements `prompt_style="sixpart"` + golden
   test for arm A + ASCII guard; check lane support for snapshot chaining. Fake-engine tests only.
2. Coordinator selects the 6 shots + 2 pairs, compiles arms A/B(/C), freezes the measures above in the P1 review file.
3. Sends through the runtime-tag lane (interleaved batches).
4. Blind scoring (subagent returns verdict lines only) + metric scripts.
5. Decide per section 5, record in STATUS and the lessons ledger; best take per shot goes into the P1 cut either way.
