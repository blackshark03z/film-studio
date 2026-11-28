# Muse I/O study: usable seconds per generation

Date: 2026-11-28. Phase 0 (observational, no spend) is done and Phase 1 is designed. Phase 2 (sends) and Phase 3
(codify behind `world_rules.muse_io_v1`) are separate.

- **Single output metric:** usable seconds per generation, broken down by shot type and requested length.
- **Built only on facts already verified** (`D:/film-work/_codex/muse_verified_facts.md`); none of them is re-tested:
  - Muse always returns 10 s.
  - The start frame must be exactly 1280×720.
  - Chaining from the `out-1` frame keeps the seam.
  - 18–25 words fit in 10 s.
  - 6 videos per message.

## 1. Phase 0: what the existing takes say

- **Data:** every candidate in `qc_audit_report.json` of `farmer25_ap1`, `_s2` and `_s3`, joined to the exact
  prompt that was sent (`jobs/<batch>/shots_manifest.json`).
  - Deduplicated by clip path, because the report lists some clips twice.
  - That leaves 348 evaluated 10 s generations, rejects included.
  - Data and scripts are in `D:/film-work/_codex/muse_io_study/` (`scripts/extract.py`, `scripts/by_type.py`,
    `by_type.txt`).
- **usable_s:** the longest window with no cut and no stray speech, capped by the gated face run (≥ 0.45 cosine)
  when QC gates the lead face.
  - A take rejected for any defect other than face drift counts as 0, and so does a window under 2 s.
  - Dialogue takes have no clean-segment measure, so their values are an upper bound.

Delivered seconds per generation, d(L) = L × P(usable ≥ L), with today's prompts (the action always spans 0.5–9.5 s):

| shot type | n | median usable | d(3.5) | d(6) | d(8) |
|---|---|---|---|---|---|
| silent WS/EWS | 91 | 9.8 | 3.2 | 5.3 | **6.9** |
| silent TWO | 22 | 9.8 | 3.5 | 4.4 | 5.4 |
| silent MCU/CU | 47 | 8.0 | 2.9 | 4.0 | 4.1 |
| silent INSERT | 13 | 9.8 | 2.4 | 4.1 | 4.3 |
| silent MS | 79 | 5.0 | 2.1 | 2.9 | 3.5 |
| dialogue MS | 12 | 10.0 | 2.9 | 4.5 | 5.4 |
| dialogue MCU/CU | 31 | 10.0 | 2.6 | 3.9 | 4.9 |
| dialogue OTS | 25 | 10.0 | 2.2 | 3.6 | 4.8 |
| dialogue TWO | 22 | 8.5 | 2.1 | 3.3 | 4.4 |

Findings:

1. **The planner asks for too little.**
   - Silent shots are trimmed to 3.5 s: `SHORT_SILENT_TRIM_S`, with `world_rules.long_shots` off in all three projects
     (`screenplay_compiler.py:186-199`; 127 of 183 silent PASS takes had a 3.5 s target).
   - Yet 62 % of silent generations hold ≥ 8 s.
   - Asking 8 s instead of 3.5 s doubles the delivered seconds per generation for WS (3.2 → 6.9) and TWO
     (3.5 → 5.4). For MCU/CU the gain is +1.2 s.
   - This is a planner and pace decision that needs no sends, but the creative "does 8 s hold" question is still open.
2. **Silent MS is the weak type.** It gives 3.5 s at L = 8, with face drift the main cause. Prefer WS + MCU coverage
   over MS for long uses.
3. **The keyframe decides the drift** (side finding, face-gated sizes):
   - KF anchor cosine ≥ 0.75: pass 0.87 / face reject 0.11 (silent, n=55) and 0.86 / 0.04 (dialogue, n=28).
   - KF cosine < 0.6: face reject 0.41 (silent) and 0.58 (dialogue).
   - 25 % of shots went out with a KF cosine below 0.6.
4. Camera wording and the action timeline were identical in all takes (static, 0.5–9.5 s), so history cannot show
   their effect.

## 2. Phase 1 design: one wave of 30 slots, plus at most one confirm wave

**Question:** if the prompt's action timeline is matched to the requested length L, does a generation deliver
more of L than today's 0.5–9.5 s timeline does?

- **Requested length L:**
  - 4 s: action in 0.5–4.0 s, then hold.
  - 7 s: action in 0.5–7.0 s, then hold.
  - 10 s: action in 0.5–9.5 s; this is today's production prompt and the control.
  - For dialogue, L sets the line length: about 8, 15 and 22 words, all inside the verified 18–25 words per 10 s.
- **Shot types (5):**
  - silent WS
  - silent MS
  - silent MCU/CU
  - silent TWO
  - dialogue single speaker (MCU or OTS)
- **Layout:**
  - 2 shots per type × 3 L = 30 slots = 5 accounts × 6.
  - Each shot keeps one keyframe across its 3 runs, so L is paired within the shot.
  - Run order is shuffled with a recorded seed and mixed across accounts. Lane index is recorded, never account ids.
- **Shot rules:**
  - Keyframe exactly 1280×720, with content checked before the send (verified fact).
  - Lead KF anchor cosine ≥ 0.75, so keyframe quality is not the variable; 2 redraws at most, otherwise swap the shot.
  - One action per shot.
  - No chain refs, which keeps each run independent.
- **Project:** a NEW `projects/muse_io_probe`, seeded by copying the bible, anchors and keyframes from `farmer25_s3`.
  - Never send from `farmer25_s3` or `BLACK_PILOT_P0_20261120`.
  - Variants are manifest entries with an authored `compiled_prompt`; the lane sends it verbatim
    (`parallel_pool_engine.py:1390`).
- **Metric per generation:**
  - usable_s as in §1, plus d = L if the window holds L (for dialogue, the whole line with words-OK), else 0.
  - A failed render counts as 0.
- **Reported:**
  - A type × L table of mean d and P(usable ≥ L).
  - Phase 0 is shown beside it as the prior for L = 10.

**Decision rule** (fixed before any send):

- **Wave 1 nominates; it does not decide.** Each type has only 2 shots per cell.
  - A type is nominated when the best L* beats the control's d at the planner's current length by ≥ 1.5 s per
    generation.
  - The planner's current length is 3.5 s for silent and the line length for dialogue.
- **Confirm wave** (≤ 30 slots): runs only if something is nominated.
  - It takes the 1–2 nominated types with the largest gain × share of film minutes.
  - Fresh shots, paired: L* against the control (15 pairs for 1 type, or 7 + 8 for 2 types).
  - **Adopt** L* for a type when the pooled (wave 1 + confirm) mean d gain is ≥ 1.5 s and its 95 % paired-bootstrap
    CI is above 0.
  - Otherwise keep the default. No third wave.
- **Power:**
  - Within-shot SD of usable_s is 2.6 s silent and 2.15 s dialogue (Phase 0, after dedupe).
  - 17 pairs give 80 % power for a gain of about 2.5 s. Smaller real gains end as "keep the default", by design.
- **Zero-spend part, before wave 1:**
  - Material: 20 silent PASS takes with usable_s ≥ 8 s.
  - Cut each to 3.5 s and to 8 s and run a blind `film-creative-review` of both, including a "holds for its length"
    item.
  - `long_shots` goes into the Phase 3 flag only if the 8 s cuts score no more than 0.3 lower and at least 14 of 20
    hold.
- **Stop rules:**
  - A CAPTCHA or unusual-activity notice stops all sends (OWNER_POLICY).
  - An account out of quota moves its runs to the other accounts in the same wave.
  - A render that fails is re-sent once; if more than 30 % of the wave fails, stop and report.
  - A bad take is data and is never re-sent.

## 3. Budget and follow-ups

- **Slots:**
  - 30 (wave 1), plus 30 only if something is nominated, so 60 at most.
  - About 4 min per 6-slot batch in production (235–246 s), so each wave is one parallel round across 5 accounts.
- **Follow-ups (not this study):**
  - (a) `qc-audit` lists the same clip under several candidates (313 of 1265 rows were duplicates), which inflates any
    take statistics.
  - (b) Possible dialogue QC false positives: 8 of 14 DIALOGUE_MISMATCH rejects have recall ≥ 0.9 with no extra
    words, for example "family's" → "family is" flagged NEGATION_MISMATCH. Needs a listening check.
  - (c) A pre-send gate on keyframe anchor cosine (finding 3).
