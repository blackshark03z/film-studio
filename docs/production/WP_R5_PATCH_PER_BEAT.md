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

## Handoff (2026-12-01)

Branch `claude/wp-r5-patch-per-beat-80d186` (merged origin/main, no rebase). Not merged to main. Flag
`world_rules.preprod_patch_per_beat_v1` default OFF; flag-off paths unchanged (flag-off tests pin today's reject).

### Files

- `src/muse_studio/core/preprod.py`: pronoun pinned-prop rule (`_HAND_ON_PRONOUN`, `_pronoun_prop`), `must_show_insert`,
  the must_show static-insert restage in `restage_red`, the must_show `red_gate` hint text.
- `src/muse_studio/core/preprod_director.py`: `op_beats`, `error_target`, `_replay_view`, `_judge`, `reduce_answer`,
  `merge_kept`, `kept_path`, `_per_beat_step` (called from `auto_step` only with the flag), director-task must_show
  section and kept note; lens retry keeps every earlier rejection binding (`lens_reject_hist`, the "Earlier answers
  REJECTED" task section, the "rejected earlier" WAIT line), flag on only.
- `src/muse_studio/core/preprod_review.py`: `_PATCH_GATE_RULES` + the SCREEN AXIS block in the patching lens task
  (flag on; r5u1 lens stability defect).
- `src/muse_studio/tests/test_r5_patch_per_beat.py`: 65 tests (b5 texts, the three b5 answers, flag off, crash /
  resume, reduction search).

### Decisions (and why)

- The must_show insert may tighten the framing (to Insert) even on `allow_tighten=False` projects: the Owner rule is
  about tightening on a character; the insert shows no character (it is only built when the item without its hand
  clauses names nobody, the insert is not RED and every must_show item covered before stays covered - Codex r1 #3).
- Reduction is a search, not a parser: an error that names a beat drops the op groups touching that beat; a new HARD
  on an untouched beat is blamed by leave-one-out over suspects (the groups within 2 beats, then the beat's scene, the
  bible ops in both); no single suspect clears it -> all suspects go; nothing to blame -> the whole answer is rejected
  as today. Every pass re-judges the kept set with every gate, so blame choice can only drop more or fewer ops, never
  let a failing op land.
- A whole reject shows the full answer's errors (as today), not the last reduction pass's.
- Reject idempotency: the answer's sha256 is stored (`pb_judged`) with the counter before the answer is removed and
  cleared after; a crash-resume on the same bytes does not count twice; a later byte-equal retry is a new attempt.
- The cap acceptance (attempt `MAX_REJECTS` with a non-empty kept subset) is a partial accept: `st["partial"][r]`
  holds kept / dropped / unfixed; the unfixed beats keep their open findings and still block the verdict.

### Codex review (2 rounds, cap reached)

- r1 (astra, pre-review of the design): #1 replay view, #2 per-item must_show check, #3 insert validation, #6 write
  order, #7 carrier culprits, #8 bible ops fail closed, #9 kept struct ops, #10 pronoun antecedent: fixed with tests.
  #4, #5: open (below).
- r2 (diff): #4 crash double count, #5 cap partial lost, #7 retried bridge: fixed with tests. #1, #2, #3, #6, #8: open
  (below).
- Changed after r2, NOT reviewed by Codex: the `pb_judged` clear after unlink (r2 #4 fix made a byte-equal retry
  uncounted - caught by the cap test), the leave-one-out suspect search and the full error list on a whole reject
  (both found on the b5pb replay, commit `a6d6d18d`), and the lens reject history (`8cfb43bc`, found on b5pb2).

### Open defects

1. r1 #4: chained merges (merge of a merge) can drop an origin, so a gate on the first source beat is not seen.
2. r1 #5 / r2 #3: `hard_gate` keys by (beat, class): a second violation of a class the beat already had passes.
   Existing gate gap, not new.
3. r2 #1: `_replay_view` restores `restage_from[0]` over later lens edits. Not reachable in today's order (beats.json
   `restage_from` comes only from the review restage, which runs after lens harvest and skips patched beats).
4. r2 #2: a restaged beat is judged with the previous restage's fields; the real restage re-ranks carriers (a tie can
   uncover a must_show item). The r01 review raises MUST_SHOW_UNSHOWN film-wide HARD, which blocks.
5. r2 #6: a caption-only NUMBER fact is not protected (`carrier_gate` checks MONEY / DEADLINE / STAKE). Existing gap.
6. r2 #8: MF2 `finish_fp` hashes the core sources, so any code change re-runs finish on resume and re-opens the review
   (seen on the replay probe). Existing rule; a replay must stay on one code snapshot.
7. The lens patch gate hint (`_patch_red`) does not carry the must_show hint (only `red_gate` / the director task do).
8. The must_show insert keeps the beat's CHAR `first_frame_path` / `keyframe_key`; the still stage must not reuse a
   character keyframe for an object insert (check before the flag goes on in a real run).
9. Lens retry oscillation (b5pb2 r00, generability CH01 B012), a repeated defect: attempt 1 patch "holds his phone
   high" -> RED hands_on_small_prop; attempt 2 "hands out of shot" -> AXIS_MISMATCH; attempt 3 fixed the axis and
   brought back "holds his phone" -> RED again; attempt 4 (chest-up, no hands, no phone) passed.
   Stage that missed it: the lens retry prompt. `preprod_review._task_feedback` cuts the task at its feedback mark and
   writes only the current errors on every gate run (the auto loop's own appended lines sit after the mark and go
   too), so only the latest rejection was shown and an earlier one was free to come back (the validator itself
   caught it every time).
   Fix (`8cfb43bc`, flag on): `auto_state["lens_reject_hist"]` keeps every error of the answer this round; a retry's
   task gets "Earlier answers REJECTED (still binding)" and the WAIT shows "rejected earlier (do not bring back)".
   Test `test_lens_retry_keeps_every_earlier_rejection_binding[True|None]`. The replay ran on `a6d6d18d` (one code
   snapshot, see 6), so this fix is not measured there. Not reviewed by Codex (cap reached).
   Not done: a validator keyed on the RED family across attempts is not needed - the existing `_patch_red` gate
   already refuses any patch that is still RED; the gap was the prompt.

### Replay (dry, 0 Muse sends)

Bed `D:/film-work/wp_p_arms/b5pb2` (the b5 inputs re-staged clean), code snapshot `a6d6d18d` (git archive, one
snapshot for the whole run, see open defect 6), flag ON, lenses answered by sonnet, director by opus
(`preprod-answerer`), driven by `r5pb2_step.sh N` (11 steps).

| measure | b5 baseline (flag off) | b5pb2 (flag on) |
|---|---|---|
| verdict | BLOCKED | BLOCKED (cap: 1 director round) |
| converged in 1 director round | no | **no** |
| open S1 / S2 | 19 / - | **5** / 5 (+2 waived) |
| director attempts in r01 | 3, all rejected whole | 2: attempt 1 kept 48 of 51 ops, attempt 2 (7 ops) accepted |
| lens answers | - | 19 (7 rejected; generability CH01 r00 needed 4) |
| preprod wall | 4.35 min/fm | **5.04 min/fm** (1269 s / 4.2 fm; target 2.5 not met) |
| must_show lost | - | **0** of 10 (film-wide cover, MUST_SHOW_UNSHOWN rule) |

- Per beat (honest count): 7 beats needed a second director attempt (B014, B015, B032, B034, B038, B057, B059: the
  two-shot fix on B015/B032/B057 made the single neighbours pop the partner out, PRESENCE_CUT_HIDDEN); per-beat
  accept kept the other 48 ops, so attempt 2 only redid those. The partial b5pb run (snapshot `69a9876a`) found the
  two reduction bugs fixed in `a6d6d18d` and was restarted clean because a code change re-runs finish (defect 6).
- The 5 S1 left are r01 review findings that no director round is left to fix: B007 mug custody (story_flow +
  generability), B035 Bryce rises unshown, B063 time jump unclear, B046 glove state. None is a must_show loss.
- must_show detail: the director removed Andre from B002 to clear LOOK_TOKEN_DRIFT, so item 0 keeps its cover (the
  notice on the bench) but no shot shows it "under Andre's scarred hand". The cover rule (half the words) passes it.
- Wall: director attempts 214 s + 107 s; the rest is 19 lens answers, 4 of them for B012 (defect 9), and the
  orchestration between steps. The target needs fewer lens retries (defect 9 fix, not measured here) and the S1 left
  to be fixable in the same round.
- The numbers are optimistic: two retry prompts were steered by the orchestrating session (B012 attempt 4 was told
  "chest up, phone out of frame"; director attempt 2 was told about the two-shot cascade). An unattended run gives
  the answerer only the task file, so it may need more attempts or hit the cap.
- 0 Muse sends (preprod only, no stills, no takes).

### Unattended run r5u1 (flag ON, tip `293c823a`)

Setup (written before the first answer):
- Bed `D:/film-work/wp_p_arms/r5u1`. It holds adapted farmer SRT cues 38-67, source 03:28.2-08:55.2: Bryce's gym, his pick of Andre, the farm, the county fair, and the refused $5,000 challenge. No earlier bed used this window (s2-s4, slice1/2 and b5 used 13:28-18:54; the demo used the first 2 min).
  - Two chapters: "Bryce Picks His Mark" and "The County Fair" at 02:42.
  - Target 3.5 fm, chunk 30.
  - Seed flags are `arm_flags.json["b"]` plus `preprod_patch_per_beat_v1: true`.
- Code is a `git archive` snapshot `D:/film-work/_rt/r5u-293c823a/src`.
  - Each step runs `preprod auto --audio-mode native_drama --cinematic-cutaways --wave-size 6 --max-rounds 2` (`r5u1_step.sh`).
- Every answer comes from a `preprod-answerer` subagent. Each subagent gets the `subagent prompt:` line that `wait_lines` prints, taken verbatim from the run log, and runs on opus where the task says `[model opus]`. Nobody adds hints or edits an answer.
  - A wave's tasks go out in parallel.
  - Wall time includes the time the answerer agents take.
- Limits: the code's own, nothing added. A director answer gets `MAX_REJECTS` = 3 attempts, and the 3rd reject is a per-beat partial accept. A lens answer gets 4. `--max-rounds 2` applies, and the no-progress stop still applies.
- **Correction (coordinator, 2026-12-01): the first pass stopped at director r01 attempt 2 because of a brief error, not a code limit.** The brief set a cap of 2 attempts per answer. That cap belongs to Muse renders (still/take, SHIP_STOP_LINE), not to preprod answers. The run resumed at director r01 attempt 3, on the same bed and the same snapshot, and ran to the final verdict under the code's limits. The 1063 s between the stop and the resume are excluded from wall, like the usage-limit pause.

Result (16 `preprod auto` steps, 35 answers, 0 Muse sends): **BLOCKED after 2 director rounds (exit 8), not converged.** Open findings per review: r00 38 -> r01 10 -> r02 6.

| measure | r01 (director r01 + review r01) | r02 (director r02 + review r02) |
|---|---|---|
| converged | **no**: director accepted on attempt 3 (0 errors, a full accept, not a partial one); review r01 left 10 open | **no**: director accepted on attempt 1 (17 ops, no waive); review r02 left 6 open; the cap of 2 rounds was reached, so the verdict is BLOCKED |
| open S1 / S2 after the round's review | **4 / 6** (was 16 / 22 after r00) | **4 / 2** |
| must_show lost | **1** of 7: generability CH02 lens patch on B022 (HANDS_ON_SMALL_PROPS) rewrote action_summary without the stand's produce; code raised S2 MUST_SHOW_VOICE_ONLY | **0** of 7: director r02 put it back (cover script: 7 items, 0 uncovered) |
| preprod wall | director 707 s (557 s before the brief stop + 150 s attempt 3) + review 120 s = **827 s = 4.6 min/fm** | director 126 s + review 137 s = **263 s = 1.5 min/fm** |
| attempts per answer | director 3 (rejected, rejected, accepted); lens 6 x 1 | director 1; lens 5 x 1, generability CH02 x 2 (attempt 1: HARD AXIS_MISMATCH B043) |
| oscillation | none within an answer (no A -> B -> A); cascade B040 -> B028 in attempts 1-2 (below) | none within an answer; across rounds and lenses, see B009 and B040 below |

- Whole run: 492 s (r00: prepare -> director WAIT) + 827 s + 263 s = **1582 s = 8.9 min/fm** (2.97 fm). Excluded: the 3.4 h usage-limit pause and the 1063 s brief stop. Attempts before r01: bible 1, chunk_01 1, chunk_02 1, lens r00 6 x 2 (all 6 rejected on attempt 1).
- The 4 S1 left (B009 PROP_CUSTODY + PROP_STATE, B037 PROP_CUSTODY, B040 OPENING_STATE_NOT_STILL) were all raised by the r02 review.
  - All 4 are findings whose own patch lost a same-field collision (next bullet). A finding whose patch applied did not stay open: B020 got a continuity opening_state patch and a generability action_summary patch, and both closed.
  - The 2 S2 left: B032 PROP_HOLDER_NO_HANDOVER (code) and B011 HANDS_SMALL_PROP_CLOSEUP (generability; no patch, the agent judged the beat already safe).
- **New defect: same-field lens collision (B009, B037, B040), traced in `lens_patch_r02.json`.**
  - The harvest keeps one patch per (beat, field), in lens order: continuity, then story_flow, then generability. The loser's whole patch is dropped, and its finding stays open.
  - B009: continuity won opening_state. The story_flow and generability patches, both custody/state fixes on the phone, were dropped. Generability's patch also carried an action_summary, and that was dropped with it.
  - B037: continuity won. Its text already holds the cash stack, so story_flow's custody finding stays open although beats.json covers it.
  - B040: story_flow won with a cash custody patch that kept "fingers flexing". Generability's fix for OPENING_STATE_NOT_STILL was dropped, so the defect is still in beats.json.
  - Nothing merges two patches, flags the collision, or closes a finding the winning text covers.
- **New defect: the lens gate does not check must_show** (the r01 B022 loss above). `_patch_rejections` checks HARD findings and RED, but a lens patch can drop a must_show item's words. Only the next director task shows the loss (S2 MUST_SHOW_VOICE_ONLY). The same gap exists for the lens hint (open defect 7).
- B009 phone across rounds: in r00, lens attempt 1 put the phone in Bryce's hand (RED hands on a small object), and attempt 2 took it out. The r02 review raised custody S1 because the phone was missing from the opening state, and the same review's continuity patch put it back ("held low in one hand at his side"); the gate accepted that patch. This is a flip between rounds, not a retry loop. The phone is a story prop the source needs.
- B045 (stuck in r01 attempts 1-2) was not traced: attempt 3 cleared it, so it does not change the result.

First pass (to the brief stop at director r01 attempt 2):

- Director r01 attempt 1 (opus, 39 ops, 451 s): 5 errors, per-beat accept kept 35.
  - B040 PRESENCE_CUT_HIDDEN, a new error.
  - B003 AXIS_MISMATCH, also new.
  - B003 and B045 PRESENCE_CUT_HIDDEN, still open.
- Director r01 attempt 2 (5 ops, 65 s): the B003 op was kept (36 kept in all).
  - The B040 two-shot made its neighbour B028 drop Andre out of frame. That is a new HARD PRESENCE_CUT_HIDDEN, the same neighbour-pop cascade as b5pb2 B015/B032/B057.
  - B045 "stays open" in both attempts: its two-shot op was dropped each time. The cause was not traced.
  - The earlier-rejection list from `dfe66f22` showed up on the WAIT line ("rejected earlier (do not bring back)"), and neither of attempt 1's two new errors (B040, B003 AXIS_MISMATCH) came back.
- **Stability defect: all 6 lens r00 answers were rejected on their first attempt** (8 gate errors in all):
  - 4 RED-left "hands on small object / hand on pinned prop" (B009 phone, B035 cash twice, B031 tomato);
  - 2 HARD OPENING_STATE_UNLISTED_CHAR (B012, the same patch from two lenses);
  - 1 HARD PRESENCE_CUT_HIDDEN (B040);
  - 1 HARD AXIS_MISMATCH (B046).

  Every class is a rule the gate enforces, but the lens task does not state it up front. The answerer learns it only from the rejection. Fix (done on this branch, after the run, so r5u1 does not measure it): with the flag on, a patching lens task now states the gate's binding rules before the answer-file line. These are the RED staging families, cast in the opening state, partner presence, and the SCREEN AXIS table (`preprod_review._PATCH_GATE_RULES` + `preprod_axis.axis_block`). The gate is unchanged. Flag off: the task is byte-identical (test `test_lens_task_states_the_patch_gate_rules_up_front`). The r02 generability CH02 reject (AXIS_MISMATCH B043) is another case this text targets.
- Quality cost of the accepted lens patches: generability CH02 attempt 2 dropped three story actions to pass the RED rules.
  - B031: the tomato toss.
  - B035: the cash slap. It is now already lying on the tomatoes.
  - B046: the walk-off.

  The director's r01 answer kept B031 and B035 without the toss and the slap, and gave B046 its walk-off back. must_show still passes, because the cover rule (half the words) is satisfied, but the source beats are gone from the picture.
- Minor: the director WAIT prints an error twice when two ops cause it (B040 in attempt 1, B028 in attempt 2).
- Run notes:
  - The usage limit hit during lens attempt 2. Two answers were already written (valid JSON, different from attempt 1) and were kept. The third was re-sent with the same verbatim prompt and still counts as attempt 2.
  - Per-stage snapshots are in `r5u1_snap/`, labelled epochs in `r5u1_marks.txt`, and step logs in `r5u1_run1..16.log`; final snapshot `r5u1_snap/r02_final`.

### Tests

```
PYTHONPATH=src python -m pytest -q -p no:cacheprovider src/muse_studio/tests/test_r5_patch_per_beat.py
PYTHONPATH=src python -m pytest -q -p no:cacheprovider src/muse_studio/tests/ -k "preprod or review or director or story_fact or craft_s2 or r5"
```

### Next step

1. Coordinator: Codex has not reviewed `a6d6d18d`, the `pb_judged` clear or `8cfb43bc` (cap of 2 rounds reached);
   decide whether a review is worth it before the flag goes on in a real run.
2. Re-run the b5 replay on the branch tip to measure the lens-retry fix (defect 9) on wall and lens attempts.
3. Convergence is still not one round: the S1 left come from the r01 review (new findings on the patched beats).
   R5 step 2 should let the director round fix the r01 review's findings, or run the review before the director
   accepts (judge the patched beats in the same round).
4. Before the flag goes on: defect 8 (insert keyframe reuse), defect 4 (restage re-rank).
5. Done in `dfe66f22`: the flag-on director retry lost its earlier rejections too; it now keeps every earlier
   rejection binding (r5u1 attempt 2 brought none back).
6. Done (coordinator decision 2026-12-01): `preprod_director.MAX_ROUNDS = 2` (was 1), no third round; the
   no-progress stop still ends a run early. Tests: `test_auto_default_cap_is_two_director_rounds`,
   `test_auto_default_cap_still_stops_on_no_progress`; the R5 within-round retry tests pin `max_rounds=1`.
7. Done (lens stability, task text only): the lens task states the patch gate rules up front (see r5u1 stability
   defect). Measure it on the next unattended run: lens r00 attempt-1 rejections (r5u1: 6 of 6).
8. Open from r5u1 r02: the same-field lens collision (B009, B037, B040). Fix candidates: merge the patches into one
   task or answer, or flag the collision and give the losing lens a retry. A re-review after the last round would not fix it.
   Also open: the lens gate's missing must_show check (B022).
