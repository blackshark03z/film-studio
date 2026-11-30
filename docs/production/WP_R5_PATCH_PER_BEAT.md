# WP R5 step 1 (OE2) - director patch per beat

Plan: `WP_R5_R4_PLAN.md` §4 step 1. Causes: `WP_P_PREPROD_CONVERGE.md` verdict (round 4b, b5) and open defect 1.
Branch `claude/wp-r5-patch-per-beat-80d186`. Flag `world_rules.preprod_patch_per_beat_v1`, default OFF (only JSON
`true` turns it on); flag off = today's code paths, byte-identical.

## The three b5 errors (reproduced on the stored answers, current gates, 0.7 s each)

Bed `D:/film-work/wp_p_arms/b5` (unmodified round 4b arm), answers `preprod/answers/director_patch_r01.rejected{1,2,3}.json`
(102 ops each, 61 `set`). Open findings at r00: 55 (S1 19).

| attempt | errors today |
|---|---|
| 1 | `ops[77] (prop)` no size; `B002` still RED (action "hand pressed flat on the county final notice"); `B033` adds HARD PRESENCE_CUT_HIDDEN |
| 2 | film-wide HARD MUST_SHOW_UNSHOWN (county notice, best overlap 43 %): the hand came off B002 and the notice left with it |
| 3 | `B002` still RED (opening "hand rests flat and still on the county final notice") |

Each reject threw away all 102 ops; after 3 rejects (`MAX_REJECTS`) no director patch landed and 19 S1 stayed open.
B002 entered the round AMBER: its r00 text says "hand rests flat and still on it" / "settles flat onto it", and the
pinned-prop family of `preprod.rate_shot` only fires when a ledger keyword follows the verb. must_show [0] itself reads
"... under Andre's scarred hand", and `_RED_HINT` told the director "the hands and the prop out of view".

## Design (all behind the flag)

### 1. Per-beat accept (`preprod_director`)

- `op_beats(op)`: the beat ids an op names (`beat_id`, `beat_ids`, `after`, `before`, `plant_beat`, `payoff_beat`),
  each reduced to its base id (`_ID_RE`: `B010__mf_split1` -> `B010`). Ops are grouped into components (union-find
  over shared base ids); an op with no beat (bible ops: prop, location_graph, ...) is its own component.
- `reduce_answer(bible, beats, ops, ...)`: gate the ops (`apply_ops` + `answer_gates`, unchanged). For each error:
  - `ops[N] (...)` -> drop the component of op N.
  - `Bxxx: ...` -> the components whose ops touch `Bxxx` (or its origins: merge / split sources). If none touches
    it and the error is a residual kind (`still RED after this patch` on an open RED_SHOT_OPEN beat, `MISSING_CARRIER
    stays open`, `PRESENCE_CUT_HIDDEN stays open`, `action_summary is unchanged`), it is the status quo of an open
    finding the answer did not fix: allowed, and the beat is listed as unfixed. A new HARD on an untouched beat
    (neighbour effect: LOCATION_JUMP, PRESENCE_CUT_HIDDEN within 2 cuts) -> drop the components touching beats within
    ±2 film positions.
  - film-wide `MUST_SHOW_UNSHOWN` -> for each must_show item covered before (`R._must_show_cover`) and not after,
    drop the components touching its carriers before the patch.
  - `Bxxx: this patch drops a story fact ...` (carrier_gate) -> the components touching `Bxxx` and every beat whose
    caption / dialogue / planned page changed.
  - anything else (source / coverage guard, compile failure, other film-wide HARD, a prefix that is no beat id of the
    beats before or after, an unknown message format) is unattributable -> the whole answer is rejected exactly as
    today.
  Message formats (prefix `Bxxx` may be a derived id `B032__mf_merge`, resolved by `_ID_RE` base and the after beat's
  origins; the suffix " (judged on the ops that applied)" is ignored): apply_ops `ops[N] (kind): ...`, `ops[N]: op
  must be one of ...`; `_whitelist_guard` / `_caption_guard` `Bxxx: ...`; `source_guard` (no prefix, unattributable);
  `red_gate` `Bxxx: still RED after this patch`; `hard_gate` `Bxxx: this patch adds HARD`, `this patch adds film-wide
  HARD`, `the beats of this patch no longer compile`; `carrier_gate` `Bxxx: this patch drops ...`, `Bxxx:
  MISSING_CARRIER stays open`; `presence_gate` `Bxxx: PRESENCE_CUT_HIDDEN stays open`; `must_show_gate` `Bxxx: the
  lens left ... unchanged`.
  Repeat (≤ 8 passes) until the remaining ops give only residual errors. Result: kept ops (original order), dropped
  components with the errors that dropped them, unfixed beats.
- `auto_step`, flag on, director answer of round r:
  - ops judged = kept ops of earlier attempts (`answers/director_patch_rNN.kept.json`, not a patch file: `_PATCH_RE`
    does not match it, `leftover_run_files` archives it) + the new answer's ops. A new op on a beat replaces the kept
    component of that beat (no two `set` ops of different attempts on one beat); a new op JSON-equal to a kept op is
    dropped.
  - no error -> accepted as today; the answer file is rewritten with the full judged op list (replayable alone by
    `finish_hook`), the kept file removed.
  - only residual / attributable errors -> counted as a reject (same counter, same `.rejectedN` copy). The passing
    subset is written to the kept file. Below `MAX_REJECTS`, the task is rewritten with the errors of the failing
    beats only, plus a section: "N ops passed and are kept (file); answer ONLY ops for the beats named below". At
    `MAX_REJECTS` with a non-empty kept subset: the kept subset is re-gated alone, written as the round's answer and
    accepted (`round = r`, `st["partial"][r]` = kept / dropped / unfixed); the run continues to the r01 review, whose
    open findings decide the verdict. Empty kept subset or unattributable errors -> today's BLOCKED verdict.
- The gate is not weaker: every op that lands passed every gate; an unfixed beat keeps its open finding (RED_SHOT_OPEN,
  MISSING_CARRIER, ...), which the review raises again and which still blocks the verdict.

### 2. must_show survives retries and RED restage

- `red_gate` hint, for a beat that carries a must_show item before the patch (`_must_show_cover`, ≥ 50 % of the item's
  words): "keep <item without its hand clause> in view, at rest, untouched; take the hands off it (out of frame or at
  the side); any print on it too small to read" instead of "the hands and the prop out of view".
- Director task: a section listing each S1 RED_SHOT_OPEN beat that carries a must_show item, with the same hint.
- `preprod.restage_red` (code restage of a RED beat no model wrote): a RED beat that is the best carrier of a
  must_show item becomes a static Insert of the item: framing Insert, action / opening = the item text without its
  hand clause, "at rest, no hands in frame", any print too small to read. Today's face / empty-set restage drops it.
- Per-beat accept (1) drops the components of an item's carriers when the answer uncovers it, so a must_show item
  covered before the round is covered after it.

### 3. Pronoun objects in `rate_shot`

Pinned-prop family: when the hand phrase (`_HAND_ON`, plus `onto` / `upon` with the flag) has no ledger keyword but
holds a contact preposition with an object pronoun ("on it", "onto it", "around it", "over them"; never "holds it",
which names the hand's own pose: "closes his hand into a fist and holds it"), the pronoun resolves to the nearest ledger keyword
before it in the same text, else in the beat's other picture field (opening <-> action). A hit is RED "hand rests on
pinned prop" with evidence "<phrase> (it = <keyword>)". B002 at r00 then rates RED, so the r00 lens patch gate
(`_patch_red`) and the review (RED_SHOT_OPEN) see it before the director round.

Blast radius (prototype over every beats.json in `D:/film-work/wp_p_arms/*`, `D:/film-work/*`, `projects/*`: 1799
beats): 10 unique non-RED beats flip with "holds it" included, 5 of them false ("fist ... holds it", "fists and holds
them" -> gloves). With contact prepositions only: 3 unique flips, all true (B002 county notice "rests flat and still on
it" / "settles flat onto it"; b4 B005 "hands around it" = coffee mug; farmer25 B226 "hand rests on it" = notice).

Order matters for b5: B002's opening "rests flat and still on it" comes from the chunk answer; the lens patch only
wrote the action. With the flag, B002 is RED at the first finish; in a fresh run the restage (2) rewrites it unless a
patch wrote it, so the static-insert restage is on the critical path. Checked on the b5 bible: the insert text
"Insert: The county final notice on the porch bench, a white sheet stamped with a county seal and a typed 30-day
deadline, at rest in view, untouched; any print on it too small to read; no hands in frame." rates GREEN and covers
must_show [0] at 79 % (needs 50 %).

## Failing tests first

`src/muse_studio/tests/test_r5_patch_per_beat.py`, built from the b5 texts (B002 opening / action, must_show [0],
the PROP_FINAL_NOTICE keywords) and the three answer shapes (good ops + a RED B002 op + an op error; an answer that
uncovers the notice; an answer that leaves the hand on the notice). Flag-off assertions pin today's behaviour.

## Open (to fill at handoff)

Decisions, Codex review, replay numbers, open defects, test commands, next step.
