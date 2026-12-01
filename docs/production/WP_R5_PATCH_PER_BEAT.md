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
8. Closed (Step 9, proof + tests, no code change): the must_show insert showed the beat's CHAR `first_frame_path`.
   The still stage never gives an object insert a character keyframe; see Step 9.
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

### Step 8: same-field lens merge + lens must_show gate (`a73860ae`, flag `preprod_patch_per_beat_v1`)

Design. Everything below runs only with the flag on; the flag-off path is unchanged (tests below).
- **Merge task.** Sometimes two eligible lens patches (patching lens, not waived, not applied or refused earlier) set one field of a beat to different values. When that happens, `review_gate` writes nothing and waits on one merge task per beat: `review/review_merge_<BID>_task.md`, answer `preprod/answers/review_merge_<BID>_<digest>.json`.
  - The task shows the beat, the neighbours in the same chapter, every colliding finding with its patch (F1, F2 ...), the must_show items the beat shows, and the gate rules.
  - The answer gives one value per collided field plus the findings that value fixes. The other fields of a listed finding's patch are written with it. An unlisted finding's patch is not written, and its row stays open (WARN: noted) with a note.
  - One task per beat rather than per field: in r5u1 B009 the patches carry other fields as well (generability's action_summary), so the beat is the unit that has to read as one picture.
- **Merge gate.** It is the same patch gate, run on the merged beat. The reference is the film the lens gate accepted (`validate_review_answers` returns `work` when the flag is on), with the merges resolved so far. The merge may not add HARD, leave the beat RED or drop a covered must_show item.
  - A rejected answer goes the lens way: kept as `.rejectedN.json`, with feedback in the task.
  - At `MERGE_MAX_REJECTS` = 3 the first member patch that passes the gate is written, and every other finding stays open. If none passes, nothing is written and all stay open.
- **Closed means listed and gated.** A finding counts as fixed only when the gate passed the merge and the answer lists it.
  - The row's patch is the merged value, so the harvest replays it and the restage keeps it.
  - `review/merge_state.json` holds the decision for the round, keyed by patch keys (not F labels). A rerun of the gate in the same round makes the same decision and the lens gate does not judge the merged patches again.
  - `_archive_review` drops the record when the round is archived (flag on only).
- **Lens must_show gate (B022).** `_patch_rejections` rejects a lens patch that leaves a covered must_show item uncovered film-wide, with its own class: `patch rejected: MUST_SHOW_DROPPED on <beat>: must_show [k] ...` (the director gate's per-item check). It also no longer counts a `refused:` patch, because that patch is never written.
- **Auto loop.** A merge WAIT is its own stage, `review rNN (merge)`. It is never reported as `review exit`.
- The simpler alternative, flagging the collision and giving the losing lens a retry, was not taken. The retry would be judged against the winner's value and could still collide with a third lens. One merged value judged once is the smaller loop.

Codex astra (2 rounds, cap reached):
- r1 (design pre-review, before code: `merge_design_review.md`): 6 High, 1 Medium, all designed in before coding.
  - A film-wide must_show loss through a non-group patch.
  - An S1 fixed row overwritten by the merge.
  - `fixes` listing a finding the value does not fix (B040 unchanged value).
  - A rerun losing replay and no_change.
  - A rerun rejecting the lens answers before reading a valid merge.
  - code_only lifting the WAIT.
  - Medium: a digest that did not bind the task version.
- r2: 6 High, 3 Medium. Fixed in `a73860ae`:
  - H1: the merge gate's reference hid a HARD the group removed. It now judges against the lens gate's accepted film.
  - H2: two dependent merges at the cap both fell back to nothing. The film reference makes each judged on the other's lens value; with no passing member, nothing is written and all rows stay open.
  - H3: the lens gate counted a refused patch's coverage. It now skips `refused:` keys when the flag is on.
  - H4: a waived member left a stale record whose patches the gate had skipped. `_stale_merges` drops it, and the answers are validated again.
  - H5: verdicts were stored by F label. They are now stored as `fixed_keys` (patch keys); test `test_a_merge_record_follows_the_finding_not_its_position`.
  - H6: a refused row that matched the beat read fixed after the merge overwrote it. With S1, every other fixed row on a merged beat whose patch is no longer in the beat reopens with `_LOST_NOTE`.
  - M8: the speaker auto-fix broke record reuse. `_carries` lets characters_present grow.
  - M9: the flag-off archive deleted `merge_state.json`. The unlink is now flag-gated; test `test_flag_off_archive_leaves_a_merge_record_as_it_was`.
- Known limit, not fixed:
  - M7: `code_only` and early-stop rows rebuild lens rows from the original patches, so a merge-closed finding can read open there. This only blocks, never closes.
  - H2 rest: if no member of a dependent pair passes at the cap, both items can stay lost. The rows stay open and the code checks raise the loss.
  - No third Codex round (cap), so the flag stays default OFF. Correction (verifier, 2026-12-01): at `a73860ae` only
    H5, M9 and the lens must_show gate had a test that fails when the fix is disabled; a mutant of H1/H2, H3, H4, H6
    or M8 still gave a green suite. Step 10 adds one mutation-killing test per fix.

### Unattended run r5u2 (flag ON, tip `a73860ae`)

Setup: the same as r5u1, with these differences.
- Bed `D:/film-work/wp_p_arms/r5u2` is a new copy of the same farmer window (cues 38-67, 2 chapters, flags `arm_flags["b"]` + `preprod_patch_per_beat_v1: true`).
- Snapshot `D:/film-work/_rt/r5u-a73860ae/src`.
- `--max-rounds 2`. Code limits only: director `MAX_REJECTS` 3 + per-beat partial accept, lens 4, merge 3.
- 0 Muse sends.
- Every answer comes from a `preprod-answerer` on the verbatim `subagent prompt:` line, on opus where the task says so. Nobody edits an answer or adds a hint.

Result (19 `preprod auto` steps, 0 Muse sends): **BLOCKED after 2 director rounds (exit 8), not converged.** Open findings per review: r00 23 -> r01 5 -> r02 3.

| measure | r00 | r01 | r02 |
|---|---|---|---|
| lens first-attempt rejects | **0 / 6** (r5u1: 6 / 6) | **0 / 6** | **0 / 6** |
| same-field collisions | 3: B008 action_summary, B015 action_summary, B020 opening_state | 4: B004 opening_state, B008 opening_state, B010 action_summary + opening_state (3 lenses), B011 opening_state | 0 |
| merges | 3 / 3 passed the gate on attempt 1; every member listed (6 rows fixed by merge) | 4 / 4 passed on attempt 1; every member listed (9 rows fixed by merge) | - |
| open S1 / S2 after the review | 9 / 14 | **2 / 3** (r5u1: 4 / 6) | **1 / 2** (r5u1: 4 / 2) |
| must_show lost (of 8) | 0 | 0 | 0 |
| director attempts | - | 3, then partial accept: 26 kept, 3 dropped, B037 left unfixed | 3 (rejected, rejected, accepted) |

- The merge fallback (`MERGE_MAX_REJECTS`) never fired. No merge answer was rejected.
- No lens patch was rejected, so `MUST_SHOW_DROPPED` never fired. Its coverage comes from the tests (B022), not from this run.
- In both rounds every open row at the end came from code. Every lens row was fixed.
- No collision left a lens finding open. r5u1 left all 4 of its S1 there.
- The S1 left: `LOOK_TOKEN_DRIFT B009`.
  - B009 is an insert of Bryce's phone screen showing a photo of Andre. Compile wants Andre's look token in the prompt.
  - Director r02 attempt 1 emptied the cast, which was rejected as HARD OPENING_STATE_UNLISTED_CHAR. Attempt 3 kept the insert, and the finding stayed open.
  - This is the insert-shot problem (open defect 8 family), not a lens collision.
- The S2 left:
  - `REVERSE_OTS_SWAP_RISK B037`: the director's r02 restage to an over-the-shoulder shot closed the S1 PRESENCE_CUT_HIDDEN and raised this risk.
  - `LEAD_FACE_UNVERIFIABLE B026`: "eyes lowered".
- The director rounds keep re-raising PRESENCE_CUT_HIDDEN on neighbours, the same cascade as r5u1:
  - r01: B036 and B037;
  - r02: B036, B009 and B041.
  - PRESENCE_CUT_HIDDEN is in all 5 rejected director attempts. Gate errors were 7 + 2 + 3 in r01 and 3 + 4 in r02 (19).
  - On the four printed WAITs (r01 attempts 1-2, r02 attempts 1-2), it is 11 of the 15 error lines. The other 4 are 3 listener_side values and 1 OPENING_STATE_UNLISTED_CHAR.

Wall time. It counts from the prepare start to the BLOCKED verdict, answerer agents included. Film minutes are 2.91 fm, the sum of shot `target_trim_duration_s` in the post-run `shots_manifest.json`.

| segment | wall | min/fm |
|---|---|---|
| r00: prepare -> director WAIT (bible, 2 chunks, 6 lenses, 3 merges) | 390 s | 2.2 |
| r01: director 258 s + review and merges 129 s | 387 s | 2.2 |
| r02: director 687 s + review 69 s | 756 s | 4.3 |
| **whole run** | **1533 s = 25.6 min** | **8.8** |

- Whole-run wall is flat against r5u1. On the same basis (post-run manifest), r5u1 is 3.01 fm, and 1582 s / 3.01 fm = 8.8 min/fm. (The 8.9 in the r5u1 section used 2.97 fm.)
  - The lens fixes saved roughly what the director PRESENCE_CUT_HIDDEN cascade cost in r02.
  - r5u1 spent 6 lens retries in r00. r5u2 spent 0 lens retries and 7 single-attempt merges.
- r02 includes about 180 s of driver wait: after each director answer file appeared, the driver waited for it to stay unchanged for 60 s (next bullet). Without that wait, r02 is about 576 s (3.3 min/fm) and the run is about 7.7 min/fm.
- Driver race in r01. This is a bug in the run driver, not in the code.
  - `r5u2_next.sh` ran the next step 8 s after the answer file appeared. Director answerers sometimes write once and then plan a second edit.
  - In r01, two director answerers ran at once for a while: attempt 1's agent was still alive when attempt 2's agent started. Attempt 1's agent made no second write; its write failed because the pipeline had already moved the file.
  - Attempt 3's agent wanted to drop two gaze fields from B036 after its write, but the step had already judged it.
  - Every judged answer is one agent's own write. Two r01 director attempts were judged while their agents still had edits planned:
    - attempt 1's agent had a fuller version planned, including a B035 two-shot;
    - attempt 3's agent planned the B036 gaze change.
  - So the r01 director numbers may be driver artifacts: the attempt count, the partial accept, and B037 left unfixed. B037 is one of r01's 2 S1.
  - Not affected:
    - the lens and merge counts (one write per agent);
    - must_show;
    - every r02 count and the verdict.
  - The r01 director wall is understated. The segment is 258 s, shorter than attempt 1's agent runtime of about 355 s.
  - From r02 the driver waits for the file to stay unchanged for 60 s.
- Snapshots are in `r5u2_snap/` (r00_pre, r00_merge, r00_final, r01_merge, r01_final, r02_final), labelled epochs in `r5u2_marks.txt`, and step logs in `r5u2_run1..19.log`.
- Minor: archiving a round leaves the earlier round's `review_merge_<BID>_task.md` files in `preprod/review/` (the r00 B015 and B020 tasks stayed through r02). Nothing reads them, because the merge WAIT lists only the current tasks.

### Step 9: director gate rules up front, B009 look drift, defect 8 (flag `preprod_patch_per_beat_v1`)

1. **Director task** (`preprod_director.gate_up_front_lines`, `neighbour_cut_lines`; task text only, gates unchanged).
   - With the flag on, a `## Gate rules (binding: read before you write any op)` block comes before `## Story bible`.
     - It reuses the lens task's rule text (`R._PATCH_GATE_RULES`): RED staging, opening-state cast, partner presence and screen axis.
     - It adds:
       - the **cascade** rule: widening a beat to a two-shot makes each medium or tight single of the pair within 2 cuts fail;
       - the fix for a single that drops a partner: add the partner and use a Medium Two-Shot or OTS, or use a Wide Shot;
       - the **object-insert** rule: keep framing `Insert`, and keep a person seen only in a photo in characters_present;
       - the listener_anchor / listener_side enums (r5u2 r01 rejected 3 listener_side values);
       - the bible's SCREEN AXIS table.
   - Under the findings, a `## Neighbour cuts` table covers each beat with an open finding or named in a rejected or earlier op.
     - It lists every compiled cut within 2 of that beat in the same `blocking.scene`, fills included.
     - Columns: cut, shot, beat (`*` = focus, `(fill)`), framing, tier (`single` marked), in frame, off frame, characters_present.
     - This is the window `_presence_hidden_findings` counts.
   - Flag off: the task is byte-identical (test strips both blocks and compares).
   - Measure on r5u3: director attempts and the PRESENCE_CUT_HIDDEN reject lines (r5u2: 11 of 15).
2. **B009 LOOK_TOKEN_DRIFT was a false positive.**
   - B009 is an insert of Bryce's phone screen showing a photo of Andre.
   - The director pass sets `lead_face_required: false` on the INSERT beat it compiles (`director_pass.py` ~1626, in memory only; beats.json never has it), and the shot carries the mark.
   - The compiler then leaves Andre's face traits out on purpose (`screenplay_compiler` ~1264, `_is_face_free_insert[_v2]`).
   - The review read the unmarked beats.json beat, so it wanted the full look and raised HARD.
   - Fix (flag on, `preprod_review._face_free_as_compiled`): judge the shot as compiled, with the compiler's own selector on the beat plus the shot's `lead_face_required` / `framing_gate`.
     - A face-free insert whose stripped look is in the prompt has no finding.
     - A live framing of the same beat, or an insert that lost the rest of the look, is still HARD.
     - Flag off: unchanged (HARD, as before).
   - No Codex round: this is a rule-scope fix on one class; it only removes a finding that the compiler's own decision makes false.
   - What the director tried in r5u2 r02 was wrong both ways:
     - emptying the cast was rejected as OPENING_STATE_UNLISTED_CHAR;
     - a Close-up of the photo makes Andre a live tight single, which raises PRESENCE_CUT_HIDDEN.
     - The new task rule says to keep `Insert`.
   - Not fixed, out of scope: the insert prompt still carries the "Subject: ... wardrobe" body text.
3. **Defect 8 closed by proof plus tests; no still-stage change.**
   - Keys:
     - `keyframe_key` = `loc__framing_slug__cast__ctx__prop_tag` (`screenplay_compiler` ~1890), and an insert also carries `ins{idx:03d}` (~1862).
     - So an insert key never equals a Close-up's or another insert's key, and stills are drawn and bound by key.
   - Binding order (~1909-1927):
     1. shot-id binding;
     2. the key in `keyframes_map`;
     3. a prop insert gets "";
     4. otherwise the character anchor fallback.
   - The `CHAR_*.png` in the preprod manifest is that fallback. Before stills exist, every non-prop shot shows it.
   - Preflight's keyframe gate (`cli._keyframe_gate_errors`) raises FIRST_FRAME_IS_ANCHOR (HARD) for it once `assets/keyframes/keyframes_index.json` exists.
   - Residual gap, not insert-specific: with no index, the gate returns NO_INDEX and skips. Nothing in preprod sends.
   - Tests:
     - `test_defect8_an_insert_never_takes_a_character_keyframe`: three keys are distinct, and an insert with no still of its own never binds the Close-up's or the other insert's still;
     - `test_defect8_preflight_rejects_an_insert_bound_to_a_character_anchor`.

### Step 10: M8 follow-up (cast-narrowing merge) and mutation-killing tests for the Step 8 fixes

1. **HIGH (verifier): a merge that drops a character was never written.** `_apply_merges` skipped the write when the
   merged `characters_present` was a strict subset of the beat's (the M8 `_carries` superset check), yet the rows read
   `fixed`. Fix (`preprod_review.py:1846`, `:1932-1934`): `_resolve_merges` marks a group it reuses from an earlier
   run of this round (`g["reused"]`, never serialized: `report["merge"]` holds the tasks only), and only such a group
   may keep a grown cast (the speaker auto-fix after the first write). A first write always writes the merged value,
   a narrower cast included. The record-reuse checks (`_merged_keys`, `_stale_merges`, the reuse branch) keep the
   superset rule. Why not "always write `v`": under reuse the beat already carries the merged value plus the speaker
   the auto-fix added; writing `v` again would drop that speaker and re-open SPEAKER_NOT_PRESENT on every rerun.
2. **Mutation-killing tests** (`src/muse_studio/tests/test_r5_merge_mutants.py`, new; each passes on the real code and
   fails under the mutant that disables its fix):

   | Fix | Mutant | Test | Fails with |
   |---|---|---|---|
   | H1 | `_resolve_merges(..., None)` | `test_h1_a_merge_is_judged_on_the_film_the_lens_gate_accepted` | exit 6, not 2 (the merge that drops the towel is accepted) |
   | H2 | same | `test_h2_two_merges_at_the_cap_are_judged_on_each_others_lens_value` | neither beat keeps the towel |
   | H3 | delete the `refused:` skip | `test_h3_a_refused_patch_never_counts_in_the_lens_gate` | exit 6, not 3 |
   | H4 | `_stale_merges` returns `[]` | `test_h4_a_merge_record_whose_group_changed_is_dropped_and_judged_again` | exit 6, not 3 |
   | H6 | `if s1:` -> `if False:` | `test_h6_a_row_closed_on_a_merged_beat_reopens_when_the_merge_overwrote_its_patch` | row reads `fixed`, not `open` |
   | M8 | `_carries` -> equality | `test_m8_the_speaker_auto_fix_after_a_merge_keeps_the_rerun_idempotent` | rerun rejected: SPEAKER_NOT_PRESENT on B005 |
   | M8 follow-up | drop `g.get("reused") and` | `test_m8_a_first_merge_write_narrows_the_cast` | cast stays `[a, b, c]` |

   Limits: H1 is killed through MUST_SHOW_DROPPED (a patch outside the group removes the towel the group's value put
   on B001), not through a hidden HARD, because `_added_hard` also compares the finding text and a HARD case drifts
   for other reasons. H3 and H6 seed `applied_patches.json` with a `refused:<key>` entry instead of running a real
   refusing round. The M8 follow-up test is unit-level (`_apply_merges`), not end to end. Mutation runs: a scratch
   copy of `src` with one mutant at a time (`H1H2`: 2 failed; each other mutant: 1 failed; no mutant: all passed);
   H6 re-checked by hand on a separate copy (1 failed, 6 passed).
3. **Noted, not fixed (Medium, predates Step 8):**
   - With S1 off, the H6 reopen loop does not run, so a merged beat's overwritten patch can read `fixed`.
   - Serial lens-gate judging: a later patch that removes a must_show an earlier patch of the same review added can be
     rejected before the merge runs, which can reach MAX_REJECTS and then director EXIT_REJECTED. Fix only if a run
     hits it (r5u3: see below).

### Unattended run r5u3 (flag ON, tip `84f78580`)

Setup: the same as r5u2, with these differences.
- Bed `D:/film-work/wp_p_arms/r5u3` is a new copy of the same farmer window (cues 38-67, 2 chapters, 47 shots,
  flags `arm_flags["b"]` + `preprod_patch_per_beat_v1: true`); snapshot `D:/film-work/_rt/r5u-84f78580/src` (Step 9,
  without the Step 10 M8 follow-up).
- Driver race fixed: `r5u3_next.sh` steps only when every answer file exists and the newest one has been unchanged
  for >= 60 s.
- `--max-rounds 2`, code limits only, 0 Muse sends, answers from `preprod-answerer` on the verbatim prompts (opus
  where the task says so); nobody edits an answer or adds a hint.

Result (20 `preprod auto` steps, 0 Muse sends): **WARN after 2 director rounds (exit 7): open S1 0, S2 1, waived 2,
Owner questions 0.** Open findings per review: r00 31 -> r01 7 -> r02 1. r5u2 ended BLOCKED (S1 1).

| measure | r00 | r01 | r02 |
|---|---|---|---|
| lens first-attempt rejects | 1 / 6 (continuity CH02, B043) | 2 / 6 (continuity CH02: empty `characters_present`; generability CH02: `MUST_SHOW_DROPPED` B043) | 0 / 6 |
| lens attempts beyond the first | 2 (continuity CH02; attempt 3 set B043 to `patch: null`) | 2 (1 each, both passed) | 0 |
| same-field collisions = merges | 4: B007, B021, B032, B034 | 2: B009, B021 | 1: B040 |
| merge rejects | 0 | 0 | 0 |
| merge members left open on purpose | B007 F1, B034 F2 | B021 F3 | 0 |
| open S1 / S2 after the review | 12 / 19 | 2 / 5 | **0 / 1** |
| must_show lost (of 7) | 0 | 0 | 0 |
| director attempts | - | 2 (rejected 5 errors, accepted) | 2 (rejected 1 error, accepted) |
| director PRESENCE_CUT_HIDDEN error lines | - | 3 of 5 | 0 of 1 |

- Director cascade (item 1): PRESENCE_CUT_HIDDEN error lines fell from 11 of 15 (r5u2) to 3 of 6, and director
  attempts from 3 + 3 to 2 + 2, with no partial accept. The 3 lines are one cascade: B043's two-shot against the Andre
  singles B037 / B038 (same scene; B039-B042 sit between them in the neighbour table). Attempt 2 (3 ops) closed it.
- The same B043 cascade cost the r00 continuity lens 2 retries: the lens task has the gate rules up front but no
  neighbour table. A lens neighbour table is the next candidate, task text only.
- `MUST_SHOW_DROPPED` fired for the first time in a real run (r01 generability B043) and the retry kept the item.
- Cast-narrowing check (verifier request): no merge value in r5u3 sets `characters_present` (all 7 merge answers write
  `action_summary` or `opening_state` only), and no beat's cast shrank across any merge step (beats.json diffed before
  and after each merge). No "fixed" row is suspect, so no re-run.
- The Medium items did not occur: S1 was on (H6 ran), and no serial lens-gate reject reached `MAX_REJECTS`.
- New gap seen: a lens patch with `characters_present: []` (a shot with nobody in frame) is rejected as "must be bible
  character ids". The lens dropped the field; B021 still lists Bryce. Not fixed (no S1 left from it). B021's cast
  grew [] -> [Bryce] at the r00 merge step without any merge value writing the field (the speaker auto-fix), so the
  final Bryce on B021 stands because the gate blocks an empty cast, not because a model judged him in that shot.
- The S2 left: `TWO_PEOPLE_TOUCHING B041` (the shove is must_show). Waived by the director r02: `CROWD_OVER_THREE`
  B002 and B005 (six students is a source fact and must_show[0]).

Wall time from the prepare start to the verdict, answerers included. Film minutes 3.04 fm (sum of shot
`target_trim_duration_s`, 47 shots; r5u2 used 2.91).

| segment | wall | min/fm |
|---|---|---|
| r00: prepare -> director WAIT (bible, chunk, 6 lenses + 2 retries, 4 merges) | 920 s | 5.0 |
| r01: director 763 s (attempt 1 alone 557 s) + review, 2 lens retries, merges 385 s | 1148 s | 6.3 |
| r02: director 331 s + review and merge 260 s | 591 s | 3.2 |
| **whole run** | **2659 s = 44.3 min** | **14.6** (r5u2: 8.8) |

- The wall is not comparable to r5u2. The 60 s settle rule runs before each of the 17 steps after the first lens
  WAIT, so up to about 17 min of the 44 min is driver wait, not pipeline or answerer time (not measured per step).
  r5u2 waited 8 s per step, so the like-for-like excess is at most 17 x 52 s = about 15 min: the comparable wall is
  at least about 30 min, i.e. at least about 9.7 min/fm (a floor, not an estimate). The r00 lens retries (about 3 min)
  are the other difference.
- Snapshots `r5u3_snap/` (beats before and after each merge, final), marks `r5u3_marks.txt`, step logs
  `r5u3_run1..20.log`.

### Tests

```
PYTHONPATH=src python -m pytest -q -p no:cacheprovider src/muse_studio/tests/test_r5_patch_per_beat.py src/muse_studio/tests/test_r5_merge_mutants.py
PYTHONPATH=src python -m pytest -q -p no:cacheprovider src/muse_studio/tests/ -k "preprod or review or director or story_fact or craft_s2 or r5 or wp_p or wp_mf or kf_staging or preflight_keyframe or insert_still"
```

### Next step

1. Coordinator: Codex has not reviewed `a6d6d18d`, the `pb_judged` clear or `8cfb43bc` (cap of 2 rounds reached);
   decide whether a review is worth it before the flag goes on in a real run. Same for the Step 10 M8 follow-up
   (`59879e1c`, `_apply_merges` write condition + `g["reused"]`): it changes gate logic but belongs to the Step 8
   merge sub-WP whose cap is spent; `test_m8_a_first_merge_write_narrows_the_cast` is its guard. Checked by hand:
   `reused` is set only on the in-memory group (preprod_review.py:1846, read only at :1933); the persisted merge record
   (`recs[bid]["accepted"]`) never gets it, so a later load cannot treat a first write as reused.
2. Re-run the b5 replay on the branch tip to measure the lens-retry fix (defect 9) on wall and lens attempts.
3. Convergence is still not one round: the S1 left come from the r01 review (new findings on the patched beats).
   R5 step 2 should let the director round fix the r01 review's findings, or run the review before the director
   accepts (judge the patched beats in the same round).
4. Before the flag goes on: defect 4 (restage re-rank; r5u3 did not hit it). Defect 8 is closed (Step 9).
5. Done in `dfe66f22`: the flag-on director retry lost its earlier rejections too; it now keeps every earlier
   rejection binding (r5u1 attempt 2 brought none back).
6. Done (coordinator decision 2026-12-01): `preprod_director.MAX_ROUNDS = 2` (was 1), no third round; the
   no-progress stop still ends a run early. Tests: `test_auto_default_cap_is_two_director_rounds`,
   `test_auto_default_cap_still_stops_on_no_progress`; the R5 within-round retry tests pin `max_rounds=1`.
7. Done (lens stability, task text only): the lens task states the patch gate rules up front (see r5u1 stability
   defect). Measure it on the next unattended run: lens r00 attempt-1 rejections (r5u1: 6 of 6).
8. Done in `a73860ae` (Step 8): the same-field lens collision is one merge task per collided beat, and the lens gate
   checks must_show (`MUST_SHOW_DROPPED`). r5u2: 7 collisions, all merged on attempt 1, 0 lens findings left open by
   a collision, 0 must_show lost, lens first-attempt rejects 0 / 6 in each review. The flag stays default OFF: Codex
   r2 found 6 High; they are fixed and tested, but no Codex round checked the fixes (cap of 2 reached).
9. Mostly done (Step 9, r5u3): the director cascade fell to 3 of 6 error lines, 2 + 2 attempts, final WARN with
   S1 0. Left: the lens task has no neighbour table (r00 continuity lens 2 retries on the same cascade); the empty
   `characters_present` lens patch is rejected. History: the director's PRESENCE_CUT_HIDDEN neighbour cascade was the main cost. In r5u2 it appeared in all 5
   rejected director attempts, as 11 of 15 printed error lines, and r02's director took 687 s. The r5u2 S1 left (LOOK_TOKEN_DRIFT on the B009 phone-photo insert) belongs to the
   insert-shot work (defect 8).
10. Open, minor: M7 (`code_only` rebuilds lens rows from the original patches) and the rest of H2 (Step 8 known limits).
    r5u3 hit neither.
