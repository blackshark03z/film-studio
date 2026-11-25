# WP-S4 Part 1 — windowed face gate: measured gain on farmer25 (2026-11-25)

Verdict: **STOP after Part 1** (spec threshold ~10 %). A windowed face gate recovers **2 of 59** farmer25 face-gate
REJECTs (3.4 %). No gate code was changed; `world_rules.take_window_v1` was not built.

## Method
- Source (read-only): `projects/farmer25_sample/_investigation/redo_takes_raw.jsonl`, 146 rows, last row per take =
  95 takes. Each row keeps the gate's per-character samples, so the gate is re-judged offline with the current
  `studio_face.face_identity` code (GATE_VERSION 2026-11-25.3); no video decoding for the face part.
- Baseline window = the engine's: non-dialogue `[0, needed)`; dialogue `[speech_start - 0.25, speech_end + 0.6]` from
  `FilmQCEngine.verify_native_dialogue` run on tmp copies of the 6 dialogue REJECT clips (on C: scratch, 20 MB).
- (b) same window, samples after trim-out dropped (today the median/drift also see the tail after trim-in).
- (a) non-dialogue: trim-in slid by 0.25 s, window = needed + 0.3 s handle each side, inside the REAL clip duration.
- "Strict": the lead track must PASS on face frames covering >= half the window (else a window where the lead's face
  is absent PASSes on the support track alone).
- Tool: `python tools/bench_take_window.py <rows.jsonl> --dialogue S508,S509,S513,S522,S523,S610,S612 --stt <stt.json>`.

## Numbers
| | REJECT | recoverable | strict | takes |
|---|---|---|---|---|
| non-dialogue | 54 | 1 | 1 | S504_v17_t1 (via b) |
| dialogue | 5 | 1 | 1 | S523_v16_t1 (via b, window 2.19-4.16 s) |
| total | 59 | 2 | 2 (3.4 %) | |

Baseline over 95 takes: PASS 20, REJECT 59, INCONCLUSIVE_SMALL_FACE 6, NOT_RUN 10 (S509_v16_t1 moves from REJECT
to INCONCLUSIVE once judged on its speech window, which the engine already does).

## Why so little
- **Every farmer25 non-dialogue REJECT is a 5 s clip** (32 need 5.0 s, 22 need 3.5 s; ffprobe confirms 5.000 s). There
  is no later window: 0 s slack for 5.0 s shots, 0.9 s for 3.5 s shots after handles. The WP premise ("Muse always
  returns 10 s") holds only for the dialogue shots here.
- Drift starts at 0.25-2.75 s in nearly every failing take and rarely recovers; the low-median REJECTs are wide/small
  faces that stay low for the whole clip.
- Dialogue windows cannot move (lip-sync); 4 of 5 dialogue REJECTs are off identity inside the spoken line itself.
- Whole-project check (`projects/farmer25/qc_audit_report.json`, 186 unique gated results): 73 non-dialogue REJECTs,
  all 5 s clips; 19 dialogue 10 s REJECTs -> 1 strict recovery (S523), 2 more PASS only on weak evidence (S102, S506).
- Measurement trap found on the way: assuming 10 s clips gave a false 14/54 "recoverable" (windows ran past the end of
  5 s clips, judged on 2-3 samples). The tool now takes the duration from the samples.

## When to re-measure
After the first project that requests 10 s for silent shots (`short_use`, Owner rule) has gated takes: 6.5 s slack per
3.5 s beat could change the answer. Rerun the tool on that project's gate rows; build Part 2 only if strict >= ~10 %.

## Design notes kept for a possible Part 2
- Gate the window on lead evidence (face frames >= half the window), never on "no REJECT" alone.
- Prefer the earliest clean window; a late window skips the keyframe's opening state, so flag it for the take judge.
- Gap (b) alone (drop the tail after trim-out when judging) recovered both takes; it is the cheapest change if built.
- `face_identity.py` overlaps S2 (reference set): new logic in a separate function behind the flag.
