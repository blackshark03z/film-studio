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
- **usable_s (Phase 0 proxy):** min(longest clean segment with no cut and no stray speech, longest gated face run
  ≥ 0.45 cosine) when QC gates the lead face.
  - These are two separate run lengths, not an intersection of intervals, so usable_s is an **upper bound** for every
    take. Phase 2 measures the intersection (§2).
  - A take rejected for any defect other than face drift counts as 0, and so does a window under 2 s.
  - Dialogue takes have no clean-segment measure (treated as 10 s), so their values are a looser upper bound.
- **Threshold:** a take "holds L" when usable_s ≥ L − 0.5 s (one QC face-sample step); computed from counts and rounded
  once. Phase 0 reports L ≤ 8 only, because the clean-segment measure never reaches 10 s on silent takes (max 9.75).

Delivered seconds per generation, d(L) = L × P(usable_s ≥ L − 0.5), with today's prompts (the action always spans
0.5–9.5 s):

| shot type | n | median usable | d(3.5) | d(6) | d(8) |
|---|---|---|---|---|---|
| silent WS/EWS | 91 | 9.8 | 3.2 | 5.4 | **6.9** |
| silent TWO | 22 | 9.8 | 3.5 | 4.9 | 5.5 |
| silent MCU/CU | 47 | 8.0 | 3.0 | 4.1 | 4.6 |
| silent INSERT | 13 | 9.8 | 2.4 | 4.2 | 4.3 |
| silent MS | 79 | 5.0 | 2.1 | 3.0 | 3.5 |
| dialogue MS | 12 | 10.0 | 2.9 | 5.0 | 6.0 |
| dialogue MCU/CU | 31 | 10.0 | 2.6 | 3.9 | 4.9 |
| dialogue OTS | 25 | 10.0 | 2.2 | 3.6 | 4.8 |
| dialogue TWO | 22 | 9.2 | 2.1 | 3.3 | 4.4 |

Findings:

1. **The planner asks for too little.**
   - Silent shots are trimmed to 3.5 s: `SHORT_SILENT_TRIM_S`, with `world_rules.long_shots` off in all three projects
     (`screenplay_compiler.py:186-199`; 127 of 183 silent PASS takes had a 3.5 s target).
   - Yet 62 % of silent generations hold ≥ 8 s.
   - Asking 8 s instead of 3.5 s more than doubles the delivered seconds per generation for WS (3.2 → 6.9) and
     raises TWO by 57 % (3.5 → 5.5) and MCU/CU by 1.6 s (3.0 → 4.6). These are upper bounds (see usable_s).
   - This is a planner and pace decision that needs no sends, but the creative "does 8 s hold" question is still open.
2. **Silent MS is the weak type.** It gives 3.5 s at L = 8, with face drift the main cause. Prefer WS + MCU coverage
   over MS for long uses.
3. **The keyframe decides the drift** (side finding, face-gated sizes):
   - KF anchor cosine ≥ 0.75: pass 0.87 / face reject 0.11 (silent, n=55) and 0.86 / 0.04 (dialogue, n=28).
   - KF cosine < 0.6: face reject 0.41 (silent) and 0.58 (dialogue).
   - 25 % of shots went out with a KF cosine below 0.6.
4. Camera wording and the silent action timeline were identical in all silent takes (static, 0.5–9.5 s), so history
   cannot show their effect. Dialogue timing already follows the line (compiler speech window, then hold).

## 2. Phase 1 design: one wave of 30 slots, plus at most one confirm wave

**Question (silent):** if the prompt's action timeline is matched to the requested length L, does a generation
deliver L more often than today's 0.5–9.5 s timeline scored at the **same** L?

- **Arms per silent shot** (same keyframe, same action, paired within the shot):
  - T4: action in 0.5–4.0 s, then hold.
  - T7: action in 0.5–7.0 s, then hold.
  - C (control): today's production prompt, action in 0.5–9.5 s.
  - Comparisons: T4 vs C, both scored at L = 4; T7 vs C, both scored at L = 7. C is also scored at 3.5 and 8 for the
    table. No length reward: both arms of a comparison are capped at the same L.
- **Dialogue (descriptive only, never nominated):** production already ties the speech window to the line, so there is
  no separate timeline control. One single-speaker shot type (MCU or OTS) with production-compiled lines of about 8,
  14 and 20 words (all within the compiler's 20-word / 8.5 s cap), L = speech end + 0.5 s. The result is the yield of
  that combination by line length, nothing more.
- **Shot types:** silent WS, silent MS, silent MCU/CU, silent TWO (2 shots × 3 arms = 24 slots) + dialogue single
  speaker (2 shots × 3 lines = 6 slots) = 30 slots = 5 lanes × 6.
- **Shot rules:**
  - Keyframe exactly 1280×720 with content checked before the send (verified fact); lead KF anchor cosine ≥ 0.75,
    so keyframe quality is not the variable; 2 redraws at most, otherwise swap the shot.
  - One action per shot, no chain refs. Run order shuffled with a recorded seed and mixed across lanes; the lane index
    is recorded, never account ids.
- **Project:** a NEW `projects/muse_io_probe`, seeded by copying the bible, anchors and keyframes from `farmer25_s2`
  / `farmer25_ap1` (`farmer25_s3` is in use by another session and is not touched). Never send from `farmer25_s3` or
  `BLACK_PILOT_P0_20261120`. Variants are manifest entries with an authored `compiled_prompt`; the lane sends it
  verbatim (`parallel_pool_engine.py:1390`).
- **Metric per generation (Phase 2 measure):**
  - Usable window = intersection of the clean-segment interval (`settled_in`–`settled_out`), the longest gated face
    run interval and the absence of stray speech.
  - The window counts only if it shows the intended action performed correctly; a window holding only the post-action
    rest does not count (same rule for every arm). For dialogue the whole line (speech start–end) must lie inside the
    window with words OK.
  - d = L if the window is ≥ L − 0.5 s, else 0. A failed render counts as 0 and stays in the denominator. **No
    retries** in the study.
- **Reported:** a type × L table of mean d and P(holds L), Phase 0 beside it as the prior.

**Decision rule** (fixed before any send):

- **Wave 1 is exploratory** (2 shots per cell). A silent type is nominated when T4 − C at L = 4 or T7 − C at L = 7
  is ≥ 1.5 s per generation; the larger one is that type's candidate T*.
- **Confirm wave** (≤ 30 slots) runs only if something is nominated: the 1–2 nominated types with the largest
  gain × share of film minutes, on fresh shots, T* against C at the same L (15 pairs for 1 type, or 7 + 8).
- **Adopt** T* for a type only from the **confirm wave alone**: mean paired gain ≥ 1.5 s and the 95 % paired-bootstrap
  CI above 0 (97.5 % per type when two types are confirmed). Otherwise keep the default. No third wave.
- **Power:** none is claimed. With 7–15 pairs and d in {0, L}, only large, consistent gains can pass; a smaller real
  gain ends as "keep the default", by design.
- **Zero-spend part, before wave 1:** 20 silent PASS takes with usable_s ≥ 8 s, each cut to 3.5 s and to 8 s, blind
  `film-creative-review` of both with a "holds for its length" item. `long_shots` goes into the Phase 3 flag only if
  the 8 s cuts score no more than 0.3 lower and at least 14 of 20 hold.
- **Stop rules:**
  - A CAPTCHA or unusual-activity notice stops all sends (OWNER_POLICY).
  - An account out of quota moves its runs to the other lanes in the same wave.
  - If more than 30 % of the wave fails to render, stop and report. A bad take is data and is never re-sent.

## 3. Budget and follow-ups

- **Slots:**
  - 30 attempts (wave 1), plus 30 only if something is nominated, so 60 attempts at most (no retries).
  - About 4 min per 6-slot batch in production (235–246 s), so each wave is one parallel round across 5 accounts.
- **Follow-ups (not this study):**
  - (a) `qc-audit` lists the same clip under several candidates (313 of 1265 rows were duplicates), which inflates any
    take statistics.
  - (b) Possible dialogue QC false positives: 8 of 14 DIALOGUE_MISMATCH rejects have recall ≥ 0.9 with no extra
    words, for example "family's" → "family is" flagged NEGATION_MISMATCH. Needs a listening check.
  - (c) A pre-send gate on keyframe anchor cosine (finding 3).
