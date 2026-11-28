# Muse I/O study: usable seconds per generation

Date: 2026-11-28. Phases 0–3 done. Objective (Owner): 10 s is the ceiling; each shot uses the longest window that
passes review; target = fewest generations per finished film minute (gpm = 60 / mean used s per generation).

- **Built only on verified facts** (`D:/film-work/_codex/muse_verified_facts.md`), not re-tested: Muse always returns
  10 s; start frame exactly 1280×720; chaining from `out-1` keeps the seam; 18–25 words fit in 10 s; 6 per message.
- **Owner rule (2026-11-28):** the model judges, code measures. The usable window is judged by a model reviewer from
  a timestamped contact sheet; code only adds hard facts (cuts, stray words, ASR speech span). No hand/eye detectors.
- Data and scripts: `D:/film-work/_codex/muse_io_study/` (`scripts/`, `sheets/`, `review/`, `probe_out/`).

## 1. Phase 0 prior (no spend)

- 348 deduplicated generations from `farmer25_ap1/_s2/_s3` (`by_type.txt`), plus the long-shot curve of 425 takes
  (`D:/film-work/_codex/longshot_curve/REPORT.md`, machine-clean only).
- Median longest clean window: insert 9.5 s, medium dialogue 8.8, wide silent 8.1, two-shot dialogue 7.5, MCU
  dialogue 6.5, closeup 6.0, OTS dialogue 4.4, MS / MCU / two-shot under narration 3.4–3.5 (clean prefix 1.2–1.5 s,
  identity and face-count failures). Kept today: 3.5 s per generation (gpm 17.1); trim alone could reach ~5 s.
- The keyframe decides most drift: KF anchor cosine ≥ 0.75 → face reject 0.04–0.11; < 0.6 → 0.41–0.58.
- History cannot show the effect of content load: every silent prompt spread its action over 0.5–9.5 s.

## 2. Phase 1–2: the probe wave

- **Design:** 8 silent source shots (2 each of WS, MS, MCU, TWO; keyframes from `farmer25_s2` / `_ap1`), each sent in
  3 arms that change only the planned content load: T4 = action over 0.5–4.0 s, T7 = 0.5–7.0 s, C = today's
  0.5–9.5 s. Dialogue: 2 MCU source shots × lines of 8–9 / 12–14 / 19 words. 30 generations, no chain refs.
- **Run:** scratch project `C:/Temp/muse_io_probe` through the AFP broker lane (`lane onboard` → `lane autopilot`),
  never from `farmer25_s3` or `BLACK_PILOT_P0_20261120`. 38 sends: 30 first takes, 2 QC retakes, the rest lost to
  one account's quota-out and requeued on the other account. **Only the first take per shot is scored**
  (one generation = one take; QC's best-of-N would flatter the curve).
- **Scoring** (`score_probe.py`): 5 parallel reviewer subagents (`review/take_review_brief.md`) returned one JSON
  verdict per take: window, action_ok, action_end_s, defects. Code then splits the window at hard cuts and cuts out
  confident stray words. A silent take scores 0 unless the action is right and the window shows ≥ 0.5 s of it plus
  its end. A dialogue take scores 0 unless ASR words pass and the whole line lies inside the window.

## 3. Results (first take per shot, n = 6 per type)

| type | takes with a window | mean used s / gen | gpm | prior (longest clean) | what limited it |
|---|---|---|---|---|---|
| silent TWO | 6/6 | **8.25** | **7.3** | 7.5–9.8 | late hand drift at 8 s; one cut at 4.9 s |
| silent MCU | 3/6 | 3.50 | 17.1 | 3.5–6.0 | S605: wrong action in all 3 arms; S524: face drift 0.5 s after the action |
| silent WS | 2/6 | 3.00 | 20.0 | 8.1 | S601: identity and background drift at 2 s in all 3 arms; one bag pop |
| silent MS | 3/6 | 2.33 | 25.7 | 3.4 | S520: cut, camera drift, wrong action in all arms; S602: prop morph at 4.5–6 s |
| dialogue MCU | 2/6 | 2.67 | 22.5 | 6.5 | 2 takes with audio but no ASR speech; 2 lines cut by a pose jump at 6–7 s |
| **all** | 16/30 | **3.95** | **15.2** | — | 12.1 gpm without the 2 source shots that failed in every arm |

**Usable seconds vs planned content load** (silent, 8 generations per arm): T4 4.44 s, T7 3.69 s, C 4.69 s. The
fixed decision rule scores both arms at the same L: T4 vs C at L = 4 is 2.50 vs 2.50; T7 vs C at L = 7 is 2.63 vs
2.63. The gain is 0, so no type is nominated and there is **no confirm wave**. Dialogue words vs usable:
8–9 words 3.0 s, 12–14 words 0, 19 words 5.0 s (n = 2 each; the failures are pose jumps and missing speech, not length).

Findings:

1. **Load does not move the window; the shot does.** In TWO and WS, Muse finished the single action at 2.0–3.0 s in
   every arm, whatever the timeline said, and then held. In 3 of 8 silent source shots, all three arms failed the
   same way. Only MCU S524 followed the timeline (action end 5.5 / 7.0 / 8.0 s), with drift 0.5 s after it.
2. **Stable types carry long windows.** Two-shots held 7.5–10 s in 5 of 6 takes. Wides hold about 8 s when the
   keyframe holds (S606: 8.5–9.5 s). MS stays the weak type (≤ 5.5 s, prop morph).
3. **A prop state written as "already done" gets performed.** "With the gloves already on" made the model pull the
   gloves on in all 3 S605 takes. This is a prompt/generability defect, not load.
4. **The model review overrules code QC in both directions.** ap1 S505 T7 was a QC REJECT (face flag 0.8) but held
   10 s on review. WS S601 T4 was a QC PASS, but the face drifts at 2 s.

## 4. Shot-design rule and Phase 3

**Rule:** a silent shot is ONE simple action that Muse completes in the first ~3 s, followed by a hold. Its screen
time comes from its type's measured hold (two-shot and wide 8 s, MCU 6.5 s, MS 4 s), never from how long the action
is written to take: stretching the action's timeline does not lengthen the usable window. More content per
generation comes only from merging adjacent beats into a type that holds it.

- **Phase 3** (commit 567cb067, budgets from this table in the follow-up commit), behind `world_rules.muse_io_v1`
  (default OFF; flag off = byte-identical):
  - `core/muse_io_budget.py` gives the director model the budget table plus rules in the pre-production director task.
  - `preprod review` adds WARN rows with numbers only:
    - `MUSE_IO_WORDS_OVER`: the director reframes or splits the line.
    - `MUSE_IO_MERGE_ROOM`: adjacent silent beats of one scene that fit one shot of a stable type; the director merges
      them or waives with a reason.
  - The model plans the content; code only checks the numbers.
- **Budgets:** silent wide 8.0 / two 8.0 / MCU 6.5 / MS 4.0 / insert 8.0 / OTS 4.0 s. Dialogue (words whose line ends
  inside the hold): MCU 6.5 s / 14 words, MS 8.5 / 19, two-shot 7.5 / 16, OTS 4.5 / 9.
  - n = 6 per type: these are provisional, and the prior decides where the wave is silent.
  - `max_actions` 2 for wide and two-shot is untested.
  - A `world_rules.muse_io_budgets` override changes any number without code.

## 5. Follow-ups (not this study)

- (a) Two silent actions in one stable shot (MERGE_ROOM) are untested. Test that before turning `muse_io_v1` on in a film.
- (b) Two dialogue takes have audio at −16 / −18 dB but empty ASR (WER 100 %). Listen: is Muse speechless, or is ASR missing it?
- (c) `qc-audit` lists the same clip twice under `candidates` (21 of 30 shots here). It also reports dialogue false
  positives ("family's" → "family is" flagged NEGATION_MISMATCH).
- (d) Pre-send gates: keyframe anchor cosine ≥ 0.75 (§1), and no "already <state>" prop wording in action text (§3.3).
