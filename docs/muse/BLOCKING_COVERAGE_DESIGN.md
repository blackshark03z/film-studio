# Blocking & coverage plates (`blocking_v1`)

Status: design + implementation on branch `claude/hopeful-nightingale-ba612e`. Flag `world_rules.blocking_v1`,
default OFF. Flag off compiles byte-identically (golden test + no-touch test).

## 1. Defect (agy farmer 3-min, 27 kept takes)

- Every take has the same camera direction. All 24 farmyard KFs show the master layout: truck/drive on screen-left,
  porch on screen-right. This was checked on a contact sheet.
- 18 KF prompts used the master plate and 8 used the reverse plate. The 8 reverse-plate KFs (S402/406/409/411/413/417/419/422)
  still show the master view, because the reverse plate is a mirror of the master. Pixel check: flip 0.688 vs same 0.33.
- People teleport inside one yard. A shot renders only the beat's `characters_present`. The 4-person scene (B401–B423)
  shows 1–2 people per shot, and wide shots (B410 MWS, B415 MWS, B421 MWS) drop the others who are present.
  The video prompt says "Only this character in frame" for every single, wide shots included.

Root causes and the stage that missed each:

| # | Cause | Stage | Fix here |
|---|---|---|---|
| 1 | `ref_pack.choose_location_angle` picks the plate from face direction only (`face == left` → reverse) | ref_pack | plate from the subject's **mark** (§4) |
| 2 | Nothing checks a reverse plate for mirroring | plates | `plate_gate.mirror_check` (§5) |
| 3 | No KF ↔ plate background check | KF review | `plate_gate.kf_plate_check`, advisory (§5) |
| 4 | Presence = beat `characters_present`; solo lock on every single | compiler | scene presence + tiered cast clause (§3) |
| 5 | take_chaining carries no position | chaining | `position` fact per character (§3) |
| 6 | No group / movement shots inserted | director_pass | preprod lint, warnings only (§6) |
| 7 | `set_facts` hard-code master-relative screen sides and go into every KF and video prompt | compiler/KF | plate-aware facts (§4.3) |

Cause 7 was found during this work. Even with a correct reverse plate, "truck on screen-left" in the text forces the master layout back.

## 2. Flag

- `story_bible.world_rules.blocking_v1: true` enables everything below. Only JSON `true` counts, the same as `ref_pack.enabled`.
- With the flag off:
  - `blocking.py` is never called;
  - no manifest key is added;
  - no kf_key part, no new plate files, no prompt change.
- Tests:
  - `test_blocking_flag_off_golden` compiles a fixture and compares a sha256 of the manifest and the KF prompts with the pre-change HEAD;
  - `test_blocking_flag_off_no_touch` stubs every public function of `blocking`/`plate_gate` to raise and compiles with the flag off.

## 3. Scene blocking (presence + marks)

### 3.1 Scene

- Beats carry no scene id. A scene is `beat.scene_id` when it is authored.
- Otherwise a scene is a run of consecutive beats with the same `(chapter_id, location)`.
- The key is the first beat_id of the run.
- The run is computed on the beat list after `plan_staging`, so staging cutaways stay in their scene.

### 3.2 Schemas (all optional)

Bible:

```json
"scene_blocking": {
  "<scene key>": {
    "present": ["CHAR_A", "CHAR_B"],
    "marks": {"CHAR_A": {"side": "right", "depth": "front", "at": "the porch steps"}}
  }
}
```

- `present` is who is in the scene from its first beat.
- `marks` are the start marks.
  - `side` is `left` or `right`, master-relative (the same frame as `set_facts`).
  - `depth` is `front`, `mid` or `back`.
  - `at` is a landmark in free text.

Beat:

```json
"blocking": {"enters": ["CHAR_C"], "exits": ["CHAR_A"], "moves": {"CHAR_B": {"side": "right", "depth": "mid", "at": "the porch edge"}}}
```

A mark changes **only** through a beat's `moves`, which is the beat that shows the move. Presence changes only through:

- `enters`;
- `exits`;
- the default rule below.

### 3.3 Default (nothing authored)

- **Presence is cumulative.** A character is present from the first beat of the scene that lists them in
  `characters_present`, and stays until an explicit `exits`.
  - Rationale: the agy script never says Andre leaves the yard. A take that drops him is the teleport.
  - Lookahead is not used. A character first listed at B415 is absent in the B410 wide, which matches an arrival.
- **Side.** `opposite(side_of(axis_gaze))` from `preprod_axis`: eyes screen-left means the character stands screen-right.
  This is the same rule as `pair_placement`, so a two-shot and a wide agree.
  - A `gaze`/`axis_gaze` that gives no side → `left` for the first character in **arrival order** (the beat's
    `characters_present` order), `right` for the next, alternating. Codex r1 finding 7: id order disagreed with
    `preprod_axis` (`pair_placement` keeps input order when both gazes are missing), so a `[B, A]` two-shot and the wide
    put B on opposite sides. Arrival order is the same order for the first beat of a pair.
- **Depth.** The first character on a side is `front`, the next `mid`, the rest `back`, in order of arrival.
- **at.** The landmark of the first `set_fact` that names that side, cut at its verb.
  - Example: "The white wooden cottage porch with wooden steps and railing stands on screen-right..." → "the white wooden cottage porch with wooden steps and railing".
  - No match → no `at`.
- **Moves.** None by default. The author adds `moves` for a beat that shows a walk or cross. The lint (§6) flags a scene whose
  action text says a distance changes ("walks / steps up / crosses / approaches") with no wide or movement shot.

### 3.4 Shot tiers (from `director_pass.size_class`)

| tier | sizes | in frame | video cast clause |
|---|---|---|---|
| wide | MWS, WS, EWS | **everyone present**, at their marks; non-speakers at their depth, mid/back by default | "Blocking: …marks…. Every one of them stays on their mark …; nobody else enters." |
| two | TWO | the beat's `characters_present` (legacy two-shot path) | legacy; others present are named off-frame |
| medium | MS | the subject; others present named off-frame at their marks | "X stays on their mark; the others present stay off-frame (…)" |
| tight | ECU, CU, MCU, OTS | the subject (OTS: plus the other's shoulder) | **legacy text unchanged**: "Only this character in frame, …" |
| insert/empty | INSERT, no cast | legacy | legacy |

- **Wide with more than 2 present.** `MAX_STILL_CHARACTERS = 2` stays.
  - The primary character and one other get identity refs: the speaker, else the nearest by depth.
  - The rest are described in the KF prompt by look and wardrobe at their mark, smaller in frame (mid or back).
  - The existing `REF_CHARACTER_DROPPED` warning still fires, so the drop is visible.
- Manifest (flag on only): `shot.blocking = {scene, present, marks, tier, in_frame, plate, set_facts, cast_clause}`.
- **Canonical render cast** (Codex r1). A wide shot's `characters_present` becomes `in_frame` with the beat's own
  characters first, so `primary_character_id`, the identity refs and the video cast clause all name the same people.
  Tight shots keep the legacy cast.
- A `bk_<sha8>` kf_key part makes a still drawn with the new blocking never reuse an old still.
- **Stale stills.** A still bound by `shot_id` in `assets/keyframes/keyframes_index.json` bypasses the kf_key. When it
  differs from the still bound to the new kf_key, the shot gets `BLOCKING_STILL_PREDATES` (warning only: the binding is
  lane custody and is not rewritten here).
- **take_chaining.** `continuity_states` adds `position` ("screen-right, front, by the porch") per in-shot character
  when the shot has `blocking`. `continuity_sentence` prints it. With the flag off there is no `blocking` key, so nothing changes.

## 4. Coverage plates

### 4.1 Geometry, and why the brief's "plate from the opposite side of the axis" is implemented as a side crop

- The agy master is broadside to the axis between the two groups: the truck group is screen-left and the porch group screen-right.
- Standard coverage (180° rule) shoots both singles **from the master's side of the axis**.
  - The camera for Andre's single (porch, screen-right) stands left of the axis centre and looks toward the porch.
  - Its background is the porch half of the set.
  - Bryce's single sees the truck/drive half.
- So the plate "from the opposite side" of a character means the half of the set across the axis from the **other** character.
  That is the subject's own side of the master.
- A camera that truly crosses the axis would see a mirror-like layout.
  - It breaks screen direction for every cut back to the master, which is the 180° rule violation the axis pipeline exists to prevent.
  - It is also exactly the plate the generator cannot draw: it drew a mirror.

Decision:

- A tight or medium single uses `<LOC>__side_<mark side>_plate.png`.
  - It is a deterministic crop of the master: the subject's side, 60% of the width, 16:9, rescaled to the master size.
  - It is made with PIL, with no model call.
  - It is **content-addressed and written once** (Codex r1): the name is `<LOC>__side_<side>_<sha8 of master bytes>_plate.png`.
    A new master gives a new file; an existing file is never rewritten in place. The write goes to a pid tmp file and
    `os.replace`, so two compiles never leave a half-written plate.
- This gives the two singles of a dialogue different backgrounds that match the master. Andre gets the porch; Bryce gets the truck.
- It costs no credits.
- **The true reverse is not drawn in v1** (Codex r1). A beat that sets `camera_side: "reverse"` keeps the side plate and gets
  `BLOCKING_REVERSE_UNSUPPORTED` in its warnings and in `coverage_warnings`. The mirror gate (§5) still runs on an existing
  reverse plate and records `REVERSE_PLATE_MIRROR`; on agy it rejects the real reverse (flip 0.688, same 0.33).

Choice per shot (flag on):

- insert → detail;
- empty → master;
- wide/two → master;
- `camera_side: reverse` → side plate + `BLOCKING_REVERSE_UNSUPPORTED`;
- tight/medium single, or OTS → the side plate of the subject's mark.
  For an OTS the subject is the face toward the camera; the shoulder belongs to the other.

### 4.2 Reverse prompt

Prompt v2 (flag on only; flag off keeps the legacy prompt byte for byte) describes what lies **behind the master camera**:

- the bible's optional `locations[].reverse_facts`, else a generic "the approach to the set, where the master camera stood";
- the master's features (`set_facts`) are named as "behind the camera now, not in view";
- "do NOT mirror Image 1".

It is used only when a reverse plate is generated; v1 shots never select it (§4.1).

### 4.3 Plate-aware set facts

`set_facts` are master-relative.

- With the flag on, the shot's facts are filtered by plate:
  - master: all facts;
  - side_left: the facts that name screen-left, or no side, with the screen-side words stripped (Codex r1: a crop
    shows only that half, so "on screen-left" would push the generator to leave the right half empty);
  - side_right: likewise for screen-right;
  - reverse: `reverse_facts` only. Swapping left and right in the master facts was dropped (Codex r1): what is behind
    the camera is not the mirror of what is in front of it.
- The KF prompt (`set_str`) and the video prompt (`set_facts_str`) both use `shot.blocking.set_facts`.
  This removes cause 7.

## 5. Image gates (`plate_gate.py`, numpy/PIL, no model calls)

Metric:

- Each image becomes grayscale → blur → 64×36 → z-score.
- Pearson correlation, maximised over 19 reframings: scale 1.0/0.9/0.8 × 3×3 anchors, from either image.
- Colour is ignored because a regenerated mirror drifts in grade but keeps its layout.
- Results are cached by (path, mtime).

**Mirror gate.** `flip = sim(reverse, hflip(master))`, `same = sim(reverse, master)`. Reject when
`flip ≥ 0.60 and flip − same ≥ 0.15`.

- The margin keeps a near-symmetric set, where flip ≈ same, from a false reject.
- Wiring (flag on): `select_refs` falls back when the reverse plate fails, and the keyframe planner records `REVERSE_PLATE_MIRROR`.
- Bad plates are not regenerated automatically: the file is lane custody.

**KF ↔ plate check (advisory).** `own = sim(kf, own plate)`, `other = sim(kf, alternative)`. The verdict is
`match`/`mismatch`, or `unsure` when the difference is under 0.05.

- CLI only (`python -m muse_studio.core.plate_gate kf …`).
- It is not wired into `kf_check` or intake, which belong to the parallel Throughput WP and are imported by lane_intake.
- It becomes blocking only after it is calibrated on side-plate KFs (open item).

### Calibration (`tools/calibrate_plate_gates.py`, seed 7)

Raw output: `D:/film-work/_codex/blocking_calib_r2.json` (rows included). Run 2026-11-26.

**Mirror gate.** Positives = the real agy reverse plate + a jittered hflip of every master plate on disk (crop 80–95 %,
shift, brightness/contrast/saturation, blur: what a regenerated mirror looks like). Negatives = master vs other-location
masters, master vs its detail plate, master vs jittered side crops of itself (legit tighter coverage).

| set | pos | neg | TP | FN | FP | TN | precision | recall |
|---|---|---|---|---|---|---|---|---|
| all | 41 | 161 | 34 | 7 | 0 | 161 | **1.00** | 0.83 |

- Score ranges: positive flip min 0.559; negative flip max 0.738 (only with same ≥ flip, so the margin holds); negative
  same max 0.814.
- The 7 misses are near-symmetric sets (arena, church, cockpit, OCC, FAA office, farm field: flip − same < 0.15, the
  margin that protects symmetric sets) and one low-texture studio (flip 0.559). A miss costs a missing warning, not a
  wrong shot, so the thresholds stay on the precision side.
- agy, real files: reverse plate flip 0.688 / same 0.33 → **rejected** (the defect); detail plate flip 0.482 / same 0.469 → ok.

**KF ↔ plate check.**

| set | n | flagged mismatch | TP | FP | unsure | precision | recall |
|---|---|---|---|---|---|---|---|
| agy KFs (own = plate given, other = alternative; truth from the contact sheet: the 8 reverse-plate KFs show the master layout) | 24 | 8 | 8 | 0 | 0 | **1.00** | 1.00 |
| farmer25 KFs (own = location master, other = hflip(master); all true matches) | 276 | 10 | 0 | 10 | 75 | 0 (no positives) | – |

farmer25 by tier (accuracy on decided = 191/201 = 0.95):

| tier | n | match | mismatch (FP) | unsure |
|---|---|---|---|---|
| wide | 76 | 57 | 0 | 19 |
| two | 21 | 16 | 0 | 5 |
| ots | 16 | 11 | 0 | 5 |
| medium | 70 | 44 | 2 | 24 |
| tight | 92 | 63 | 7 | 22 |
| insert | 1 | 0 | 1 | 0 |

- The false flags sit in tight/insert shots, where the face or prop covers most of the frame and the background is a
  small, blurred part of the signal. The check therefore stays **advisory** (CLI only), and a tight-shot flag needs a look.
- Not measured: side-crop KFs (left vs right half of one master). None exist yet (open risk).

## 6. Preprod lint (warnings, never blocking)

`blocking.lint(bible, beats)` warns per scene:

- `GROUP_SHOT_MISSING`: 3 or more people present and no wide (MWS/WS/EWS) shot after the third arrival.
- `MOVE_SHOT_MISSING`: a beat has `moves`, or its action says walks/steps/crosses/approaches/backs away,
  but neither that beat nor the next is wide, two or MWS.
- `SINGLES_RUN`: more than N=4 consecutive single tight/medium shots with no wide re-establish.

It runs from the CLI (`python -m muse_studio.core.blocking lint <project>`) and in `compile_project_dir` when the flag is on.
The report is written to `blocking_report.json`.

The director_pass two-shot bridge (optional in the brief) is **not** implemented. It needs new beats, which change shot
ids and lane custody. It is left as an open item.

### 6.1 director_pass addressee (2026-11-26 review, verdict 4)

The AP1 preproduction writes the interaction contract as a string (`addressee=Andre off screen-right; listener=...`).
`director_pass._addressee` read no addressee from it, so B405 (Bryce + student in frame, line to Andre off-frame) gave
the student as listener and B406 (Andre alone, line to Bryce) gave no listener.

- `_string_contract` reads both the AP1 `addressee=`/`listener=` form and the P0 `Speaker -> Listener; ...` form.
- `_addressee_id(beat, cast)` returns a **character id**: an id given directly, else the first cast member named in the
  addressee text who is not the speaker ("phone audience and Andre" → Andre; "Andre himself" → none).
- `_listener_of` keeps an off-frame addressee as the listener. A planned listener fill needs that character present in
  the scene (any beat of the run, or blocking presence), so a phone call to someone never on set plans no listener shot.
- `_addressee_side`: the contract's `off screen-<side>`, else the addressee's blocking mark (flag on). The listener fill
  then says "without speaking from screen-{side}, eyes toward screen-{other side} where the speaker stands".
- This change is not behind `blocking_v1`: it fixes a parse that silently failed. The director pass itself is opt-in (`world_rules.director_pass` or `--director-pass`; a missing key is OFF).
- agy check (read-only beats): B404–B417 all resolve to the right person; B405 → Andre (right), B406 → Bryce (left),
  B416 → Deborah (right).
- Not done: a rendered-vs-planned shot-size WARN (S415 rendered tighter than S417). It needs a framing classifier on
  the take; it is listed as open.

### 6.2 Dry compile on agy (flag on, D: copy, no sends)

`D:/film-work/_blocking_dry/farmer_agy_3min` (`_dry_table.txt`, `blocking_report.json`).

- Marks: Andre right-front, Bryce left-front, student left-mid, Deborah right-mid.
- Wides S401/S403/S410/S415/S421 draw on the master with everyone present (4 in frame from S415).
- Bryce's tight/medium singles draw on `LOC_FARMYARD__side_left_13d908e9_plate.png`; Andre's and Deborah's on side_right.
  Before: the 8 reverse-plate shots drew on the mirrored reverse.
- Two-shots S405/S418/S420 use the master; the others present are named off-frame at their marks.
- `REVERSE_PLATE_MIRROR` fires on the existing reverse plate (flip 0.688, same 0.33).
- Every shot warns `BLOCKING_STILL_PREDATES`: all 27 agy stills are bound by shot_id and predate the blocking.
- Re-run after the r2 fixes: 27/27 shots identical to r1 in tier, plate, in-frame, off-frame and marks
  (every agy character has `axis_gaze`, so the new fallback order does not apply).

### 6.3 Codex review r2 (1 High, 7 Medium, all fixed; no r3 under the 2-round cap)

- Side plate: hash and crop come from one `read_bytes()`; publish is `os.link` (no overwrite), so a name always
  matches its master bytes even with two compiles racing.
- Every consumer gates on the current bible flag (`keyframe_composer`, `ref_pack`), not on `blocking` keys left in
  an older manifest.
- A wide with a move names the mover ("starts <old> and moves to end <new>"); everyone else holds their mark.
- A set fact naming both sides is split per clause; each side plate keeps only its own side ("screen right" form too).
- Default side: characters with a known gaze are placed first, the rest fill the side with fewer marks
  (matches `pair_placement`).
- director_pass listener fill uses presence at the fill beat (no listener before arrival or after exit);
  a dict contract `listener_anchor.side` wins over the blocking mark.
- An unreadable reverse plate logs `REVERSE_PLATE_UNREADABLE` and planning continues.

## 6.4 Edge presence (`presence_edge_v1`, WP-P2)

Defect (farmer25_s2, 2026-11-27): in a medium single the tier-"medium" clause says "the others stay off-frame", but a
neighbour on the same depth band is inside the field of view, so the model draws an empty mark and the person is back
in the next cut ("thoắt ẩn thoắt hiện").

- Flag `world_rules.presence_edge_v1` (JSON `true` only, needs `blocking_v1`, default OFF). Flag off = byte-identical
  compile and kf_key.
- Medium tier, exactly one person in frame (also director_pass listener fills): every off-frame present character with
  a left/right mark on the subject's depth band or nearer becomes an **edge** presence (max 2, nearest first, ties in
  scene order). Deeper characters stay off-frame. Tight, OTS, insert, wide, two and reverse-plate singles: unchanged.
- Block keys (only when someone is staged): `edge: [cid]`, `edge_side: {cid: left|right}` (their mark side),
  `edge_clause`. The cast clause becomes "Blocking: <subject> ... <look> stays partly in frame at the screen-<side>
  edge on their mark (shoulder, arm and side of the head, soft focus, turned toward <subject>), silent and still;
  nobody walks into frame." The fingerprint (kf_key) adds `edge` only when present.
- KF and video prompts carry the clause. `ref_pack.select_refs` adds the edge person as one secondary ref after the
  subject (never lead_face); `characters_present` stays the subject only (axis / pair / addressee gates unchanged).
- Gates: `kf_check.judge_kf` allows the edge person (no IDENTITY_UNEXPECTED, never `expected`/lead);
  `face_identity` only checks `characters_present` anchors, so an edge person is never identity-checked; the take
  judge prompt says a partial edge person is not an extra (SLOP) when the spec has `blocking.edge`.
- `preprod review` WARN `PRESENCE_HIDDEN` (blocking_v1 on, presence_edge_v1 off): medium single with a hidden
  same-band neighbour. Fix: turn the flag on or restage as MCU.
- `preprod review` WARN `PRESENCE_CUT_HIDDEN` (blocking_v1 on, any edge setting): a medium / tight single (MCU
  included) with a present neighbour off-frame while a shot within 2 cuts of the scene shows both together. Edge is
  not extended to the tight tier (it would break "only this character in frame"; derived marks often put the partner
  deeper): restage as a two-shot.
- KF review checklist: a present character's visible mark is never empty (SKILL stage 5, C12).

## 6.5 Talking pair on opposite sides (`pair_side_v1`, S1 group 8)

- Cause: a derived mark comes from the bible `axis_gaze`. Two people whose gaze points the same way (Bryce and Student,
  both "looking screen-right") both stand screen-left, and the per-scene axis gate fails the pair HARD
  (`PAIR_FACES_AWAY`, farmer 12).
- Flag `world_rules.pair_side_v1` (JSON `true` only, needs `blocking_v1` AND `scene_axis_v1`, default OFF). Flag off =
  byte-identical marks.
- `blocking.resolve` reads, per scene, the pair each multi-person beat names first (the pair the gate checks; human pairs
  only). When it derives a mark whose side equals an already-marked partner's side and no partner stands on the other
  side, it takes the opposite side. Authored marks and `moves` are never changed; a person paired with people on both
  sides (an odd cycle, farmer scene 4 Bryce / Andre / Student) keeps the gaze side and the gate still reports it:
  that needs an authored `moves`.
- Not done: a reverse wide / two-shot is still `BLOCKING_REVERSE_UNSUPPORTED` (warning only; the master plate is drawn).
- Offline check on the farmer scratch compile (355 beats): 20 beats whose first pair shares a side -> 2 (the odd cycle).

## 6.6 Widen a close single that hides a shown partner (`presence_widen_v1`, S1 group 6)

- Cause: `presence_edge_v1` stages the medium single only. A Medium Close-up single keeps a present person off-frame
  while a shot within two cuts shows the two together, so the cut pops the partner in and out (L001; preprod WARN
  `PRESENCE_CUT_HIDDEN`, farmer 59, s3 6).
- Flag `world_rules.presence_widen_v1` (JSON `true` only, needs `blocking_v1`, default OFF). Flag off = identical report.
- `director_pass._widen_hidden` runs after the fills are merged. A **Medium Close-up** single with a present partner
  (`blocking.resolve` presence at that beat) whom a beat within two cuts of the same scene shows with the subject (a
  wide shows everyone present; a two-shot / multi-person beat its own cast) becomes a `Medium Two-Shot` with
  `characters_present = [subject, partner]` (looser, so the never-tighten rule holds; rows in `adjusted`).
- Left alone: a line of dialogue (a lip-sync close stays a close; shot / reverse-shot keeps the partner off-frame by
  design), a Close-up / Extreme Close-up, the scene's turn, a frozen / staged / cutaway / reverse / moving beat, a pair
  that already has a two-shot right beside it (a second one is a jump cut), and a pair the marks or gazes would put back
  to back (`PAIR_FACES_AWAY`; a `rejected` row `presence_widen` says so).
- Farmer dry compile (355 beats, all new flags): 8 beats widened, PRESENCE_CUT_HIDDEN 59 -> 46, review HARD 24 -> 24 (same
  classes), PAIR_FACES_AWAY in preflight 12 -> 1 (with `pair_side_v1`). Still WARN: the dialogue / CU / ECU singles above.
- `setup_fill_v1` (S1 group 7, needs `chain_fill_v1`): `director_pass._plan_setup_fills` writes one Medium Wide approach
  shot before a person-to-person contact verb (grab / rip / slap / push / kick ...) that shows no approach, from the
  beat's own actor and target ("A closes the distance to B, one hand drawing back."). Farmer: CHAIN_ACTION_WITHOUT_SETUP
  21 -> 16 (5 fills); the rest are object / noun uses of the verb (detector false positives, not written).

## 7. Invariants

- No change to:
  - the lane custody code (broker, ledger, intake);
  - leases, caps or halt files;
  - lane_autopilot or lane_runner (kf_check only gained the presence_edge_v1 `allowed` rule, §6.4).
- No Muse sends; no Gemini or agy calls.
- Plate files are written only by `ensure_side_plate`, flag on, inside the project's `assets/setups`.

## 8. Open risks

- A side crop is a 1.67× upscale of the master, so it is softer. It is acceptable as a background ref but not as a final frame.
- Presence is cumulative with no exits authored. A character who left in the story but has no `exits` stays in later wides.
  The lint cannot detect this; it needs an author pass.
- Wides with 3–4 people rely on text for 1–2 identities. Face drift on the mid or back people is likely until stills allow more than 2 refs.
- The KF check is calibrated on a mirror-type mismatch, which is easy. Side-crop mismatches (left vs right half) are untested
  until side-plate KFs exist.
- `REF_CHARACTER_DROPPED`: still refs stay capped at 2 characters, so in the agy 3–4 person wides two people are drawn
  from text only.
- `BLOCKING_STILL_PREDATES` warns on every agy shot. Re-drawing is a lane decision; the compile does not unbind stills.
- The KF check flagged 10 of 276 good farmer25 KFs (tight/medium/insert). It stays advisory.
- Rendered-vs-planned shot size (S415 vs S417) is not checked.
