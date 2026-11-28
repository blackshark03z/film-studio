# WP G8 — still-stage checks for the s3 master-time defects

Flag: `world_rules.gap_g8_v1` (JSON `true` only; `"true"`, `1`, `{}` stay OFF). OFF is byte-identical: no `gap_g8` key
in the lane spec, no `still_presence` key in the preflight report, no G8 file or sheet written, `build_sheet` draws the
same bytes. Tests: `src/muse_studio/tests/test_gap_g8_v1.py` (30 tests, real s3 fixtures, no models, no sends).

## As built

### Item 1 — who is in the still (L87 / L91 / L92) — `core/still_presence.py`
`check_shots(shots, bible, project_dir, *, only_ids, faces_fn, refs_fn)` reads each approved still with the existing
`studio_face` detectors (YuNet + SFace through `face_identity`; anchors of every cast character from `build_context` /
`ref_pack_v2_for_project`). `judge()` returns HARD only on a **measured** mismatch with `characters_present`:

| class | rule |
|---|---|
| `PRESENCE_UNLISTED_PERSON` | a face identified as a cast character the card does not list |
| `PRESENCE_DUPLICATE_IDENTITY` | the same character identified twice |
| `PRESENCE_DUPLICATE_BACK_FIGURE` | the card puts the person as foreground back of head, yet their face is measured too (S012) |
| `PRESENCE_EXTRA_PERSON` | more large unmatched faces than listed characters still unaccounted for (no extra-type listed) |

What cannot be measured is `UNKNOWN` for the reviewer, never OK: no face for a listed person (back of head, S027, S011),
small background faces, a still missing on disk, models missing, detector error. Wiring: `cli preflight` (HARD into the
error list, `still_presence` summary in the report) and `lane_plan.spec(kind="video")` (`STILL_PRESENCE_MISMATCH`).

Real s3 results (YuNet/SFace on the s3 stills, 67 checked): 6 HARD, 27 UNKNOWN. Reproduced as tests: S012, S054, S029,
S032, S014 listener (HARD); S011 `dp_arrival1` and S030 (clean, no false positive); S027 (UNKNOWN).

### Item 2 — posture continuity (L90) — `core/scene_row_review.py` (`still_row_*`)
No pose detector exists and none was added. The tool writes the facts, the reviewer states the posture:
`still-row build` makes one sheet per scene row of the approved stills in story order (≤1280 px) with pair facts
(presence / side / posture-expected); `still-row record` stores a sha-bound verdict (`STILL_ROW_REVIEW.json`).
PASS needs one reviewer tile per still: `{people, characters:{id:{side, posture}}, note?}`. It is refused when the people
count differs from the card, when a posture contradicts the authored (or carried-forward) one, or when a posture changes
between adjacent tiles — unless the tile carries a `note` that explains it. Authored posture is read only from
`opening_state` (name + ≤3 plain words + posture verb) and carried along the row; nothing is guessed. A row with <2 stills
is `NOT_REQUIRED` unless that still's presence is not OK (UNKNOWN / HARD / unmeasured: it needs a recorded review);
record refuses a verdict unless the row's sheet was drawn from the current still bytes (`sheet_still_sha256`, `sheet_sha256`); PENDING / STALE / INVALID / RESTAGE block the video spend (`STILL_ROW_UNREVIEWED`).

### Item 3 — S027 back-of-head OTS (L93 / L94) — no change to `face_identity.py`
Replaying the real S027 take through `run_gate`: G4 off → REJECT (Andre `median_below_min`); G4 on →
`UNVERIFIED_PROFILE` (Andre ADVISORY, Bryce `NO_PROFILE_REFERENCE`), a hold for a human, never PASS. G2 `_mark_lead_face`
+ G4 routing already do what item 3 asked, so there is no threshold change and no waiver. Pinned by a regression test
replaying `fixtures/gap_g8/s027_take.json`.

## Limits (reported, not fixed)
- S011's L92 extra people appear only in the takes, not in the still: not catchable at still stage.
- S032: the unlisted Bryce is identified at cos 0.47 (FACE_ID_MIN 0.45) — borderline; a weaker match would be UNKNOWN.
- Posture is only as good as the reviewer's tile; the tool enforces that it is stated and consistent, not that it is true.
- The task named `src/film_pipeline/production/stills.py`; that is the film-package pipeline, not the Muse still review,
  so it was not touched.
- Files touched outside the named ownership: `cli.py`, `core/lane_plan.py`, new `core/still_presence.py`.
