# WP-P2 presence_edge_v1 — people pop in and out between cuts

Owner report 2026-11-27: "video output có lỗi người thoắt ẩn thoắt hiện" (staging defect).

## Ledger

### L001 present character vanishes in medium singles            status: OPEN
- film / shot / take: farmer25_s2 (blocking_v1 ON) / S507, S508, S521, S522, S524, S526 / master b0644c74
- defect: a character who is in the scene, on a mark the camera can see, is missing from the frame (empty porch
  chair beside Andre in S507; no Andre beside Deborah in S508; Andre gone from beside Bryce in S521/S522/S524 while
  S523 shows him standing right there; S526 student shot shows neither Andre nor Bryce). Cut to the next shot and
  the person is back: "thoắt ẩn thoắt hiện".
- evidence: contact sheets D:/film-work/_review_s2pop/sheet1.jpg, sheet2.jpg (3 frames per shot from
  MASTER_OUTPUT/_build_final_master_1080p/normalized_clips).
- defect class: presence-continuity (blocking).
- origin: PIPELINE (not MODEL). Evidence chain prompt -> KF -> raw take -> master cut: the compiled prompts of S507 /
  S508 / S522 / S526 literally say "The others in the scene stay off-frame" and S521 / S524 (MCU, tight tier) say
  "Only this character in frame"; the KF stills already lack the partner (`D:/film-work/_review_s2pop/kf_sheet.jpg`).
  The image model obeyed the prompt; the video model continued image 1. Our blocking design wrote the instruction and
  KF review passed the empty marks.
- occurrences: 2 films (agy 3-min farmer 2026-11-26 "teleport", fixed only for wide shots by blocking_v1; now
  farmer25_s2 medium singles). Second occurrence -> approach change, not a prompt retry.
- stage that should have caught it: shot design (blocking) — `blocking.shot_blocking` medium tier always writes
  "The others in the scene stay off-frame on their marks", with no geometry: at medium size a neighbour on the same
  depth band is inside the field of view, so the model draws an empty mark. KF review — no check that a visible mark
  of a present character is empty; agent self-review approved the stills.
- new check: (1) blocking rule (edge presence, below); (2) preprod_review WARN `PRESENCE_HIDDEN`; (3) KF review
  checklist line "a present character's visible mark is never empty".
- film fix: none yet (farmer25_s2 delivered; Owner acceptance pending). Next films compile with the flag on.
- approach change: dirty singles (partner partly in frame at the edge) instead of telling the model to leave them out.
- related, separate class: S510 planned ECU of hands rendered as a daytime medium (night -> day, size drift);
  BLOCKING_SIZE_DRIFT exists but is warn-only and was not acted on. Logged as follow-up, not in this WP.

## Design (flag `world_rules.presence_edge_v1`, only JSON true; requires blocking_v1; default OFF)

Flag off: byte-identical compile (golden test like `test_blocking_flag_off_golden`) and no fingerprint change.

1. `blocking.shot_blocking` — tier `medium` with exactly one person in frame (also director_pass listener fills,
   which compile as ordinary beats): every off-frame present character whose mark is on the same depth band as the
   subject or nearer the camera becomes an EDGE presence (max 2, nearest first). Others (deeper, behind the subject's
   plate) stay off-frame as today. Tight / OTS / insert / wide / two tiers: unchanged.
   - new block keys: `edge: [cid...]`, `edge_side: {cid: "left"|"right"}` (their mark side).
   - cast clause for edge people: "<short look> stays partly in frame at the screen-<side> edge on their mark
     (shoulder, arm and side of the head, soft focus, turned toward <subject>), silent and still; nobody walks into
     frame." The subject part of the clause is unchanged.
2. Compiler / KF: KF prompt and video prompt carry the same edge clause; the edge character's ref is added as a
   secondary ref after the subject (ref_pack order: subject first), never as lead_face. `characters_present` of the
   shot stays the subject only (axis / pair / addressee gates unchanged).
3. Face / identity gates (kf_face_check, face_identity, take judge cast count): the expected cast is `in_frame`;
   `edge` people are allowed extra partial persons — not COUNT_DUPLICATE, not identity-checked, not lead.
4. preprod_review: WARN `PRESENCE_HIDDEN` when blocking_v1 is on, presence_edge_v1 is off, and a medium single has
   an off-frame present character on the same depth band (tells the author to turn the flag on or restage to MCU).
5. Docs: KF review checklist line (muse-director skill / BLOCKING_COVERAGE_DESIGN §edge).
6. Tight singles (S521 / S524, MCU) — decision 2026-11-27: edge presence is NOT extended to the tight tier. Reasons:
   the farmer25_s2 partner there (Andre, derived mark `back`) is deeper than the subject (Bryce, `mid`), so a
   "same band" edge rule would not stage him anyway, and a partner in an MCU contradicts the tight contract ("only this
   character in frame", never tighten framing). Instead `preprod_review` WARN `PRESENCE_CUT_HIDDEN`: a medium / tight
   single with a present neighbour off-frame while a shot within 2 cuts of the same scene shows both together (the cut
   is the evidence; marks cannot tell). On the dry pass it fires on S521, S522, S524, S525 (+S527, S611). The fix is a
   restage (two-shot) by the author, not a prompt retry.

## Tests (new file `src/muse_studio/tests/test_presence_edge_v1.py`)
- flag off: golden manifest + KF prompt sha unchanged; no `edge` key.
- porch fixture (two people, both `front`, sides left/right): medium single of A -> B in `edge`, clause names B at
  screen-left edge; MCU single -> no edge (off-frame clause as today); wide -> unchanged.
- deeper character (`back` mark behind a `front` subject) -> stays off-frame.
- max 2 edge people, nearest first.
- listener fill from scene_turn_v1 gets the edge partner (the speaker).
- face gate: an edge person does not raise COUNT_DUPLICATE / identity failure.
- preprod_review: PRESENCE_HIDDEN only with blocking_v1 on and presence_edge_v1 off.

## Proof
Dry pass (no Muse) on a copy of projects/farmer25_s2 with presence_edge_v1 on: S507, S508, S521, S522, S524,
S508__dp_turn_listener1 gain an edge partner; tight shots unchanged; preprod review HARD 0. Then the next real
sample: contact sheet check that no visible mark is empty.
