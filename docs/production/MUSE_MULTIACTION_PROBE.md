# Muse multi-action probe: can one 10 s generation carry 2-3 ordered actions?

Date: 2026-11-29. Owner: "Chạy phép thử" + "Chạy rồi để mình kiểm tra từng cái bằng mắt".
Question: today every shot carries ONE action stretched over `[0.5-9.5s]` and is trimmed to 3.5 s, so ~6 s of each
10 s render is wasted. MUSE_IO_STUDY showed Muse finishes one action at 2-3 s whatever the timeline says; it never
tested several ORDERED actions in one generation (`muse_io_budget.BUDGETS` `max_actions` 2 is "untested").

## Design (fixed; the executor does not change it)

- 6 source shots from `projects/farmer25_s3` (read-only), each sent in 3 arms = **18 sends** (3 batches of 6).
  Same start frame, same refs, same compiled prompt; only the action segment changes.
  - **A** = the s3 compiled prompt verbatim (today: one action).
  - **B** = 2 ordered actions. **C** = 3 ordered actions.
- One take per arm, first take only, no QC retakes, no chain refs (`chain = {"decision": "NONE"}`).
  n = 1 per cell: this is a first look for the Owner's eye, not a statistic.
- Batch order: shuffle with seed 20261129 so every batch mixes arms (no account/time confound by arm).

### How B/C prompts are written

Replace ONLY the text between `[0.5-9.5s] ` and the next sentence that starts `Lips remain` (silent) with:

`Actions in this exact order, each one finished before the next begins: (1) <a1>; (2) <a2>[; (3) <a3>]. After the
last action, hold the final position still, breathing naturally, with natural blinks and no new action.`

Everything else (opening hold `[0-0.5s]`, lips/hands lines, `[9.5-10s]`, sound, refs) stays byte-identical.
No per-action time codes (Muse ignores them; the variable under test is ORDER, not timing).

### The 6 cases

| # | type | base shot | a1 | a2 | a3 (C only) |
|---|---|---|---|---|---|
| 1 | wide | S003__dp_arrival1 | Andre, seated on the bench, leans forward and rests his forearms on his knees | he lowers his eyes to his open hands | he stands up from the bench and steps toward the porch steps |
| 2 | wide | S035 | Andre pushes the shed door wider with one flat hand | he steps inside through the doorway into the dusty light | he walks to the stacked sacks at the back and kneels in front of them |
| 3 | two-shot (Owner's example) | S006 | Deborah lifts the steaming mug from the bench beside Andre and sets it down on the bench between them | she turns her eyes to Andre and leans slightly toward him | she speaks to him (see below) |
| 4 | two-shot | S020b | Jaylen slowly lowers himself to sit on the top porch step, eyes on Andre | Andre lifts his eyes from the phone glow to Jaylen's face | Andre turns the glowing phone face-down on his thigh |
| 5 | MS | S037 | Andre slowly raises the unlocked trunk lid with both hands | he looks down into the open trunk | he reaches in with one hand and lifts out a set of dog tags on a chain, holding them in his open palm |
| 6 | MWS | S047 | Andre drives two heavy punches into the swinging bag | he steps back as the bag swings | he lowers his gloved fists and stands breathing hard, watching the bag |

Case 3 arm C (dialogue, the Owner's "put it down -> turn -> speak" example):
- a3 = `she says to Andre in English, verbatim: "You can keep it with what God gave you."` followed by the voice
  description copied from S007's compiled prompt (the parenthesis after `Speaking directly in English`).
- In that one prompt, replace Deborah's `Lips remain completely closed, no speaking, no lip movement.` with
  `Deborah's lips stay closed until action 3; Andre's lips stay completely closed throughout.` and change the sound
  line's `no speech` to `only Deborah's one line, no other speech`. Nothing else changes.

Rev 2 (2026-11-29, before any send): cases 1-3 rewritten so a1 starts from the state the first frame shows
(case 1 frame = Andre already seated; case 2 has no trunk in view; case 3 mug already by Andre's hand).

Pre-send check (executor, no spend): open each base shot's first frame (one contact sheet of the 6, not 6 reads).
If a named place/prop is clearly impossible from that frame (e.g. no bench for case 1), say so in the report and
send anyway: the test is what Muse does with the chain, not a staged success.

## Run

- Scratch project `C:/Temp/muse_ma_probe` (must be empty; never send from `farmer25_s3` or any real film).
  Build it like `D:/film-work/_codex/muse_io_study/scripts/build_probe.py` did (copy manifest entries + their
  first frames/refs/anchors/bible with paths rewritten; `C:/Temp/muse_io_probe` is a finished example of the layout).
- Send through the AFP broker lane exactly as the MUSE_IO probe did (`afp-film lane onboard` -> `lane autopilot`,
  read `--help`; QC retakes OFF / attempt cap 1). Muse sends are delegated by OWNER_POLICY; no credit limit.
- A render that fails for lane/infra reasons is re-sent once. Quota-out on one account: requeue on the other.

## Output for the Owner (the Owner reviews every take by eye)

`D:/FilmStudio/projects/_muse_ma_probe_review/` (git-ignored):
- `takes/<case>_<arm>.mp4` (copies of the received MP4s, original bytes).
- `index.html`: one row per case, 3 columns A | B | C, each a `<video controls>` (relative path), under it the
  action list sent (a1..a3) and the model reviewer's verdict line. No autoplay. Plain HTML, no external assets.
- `sheets/<case>_<arm>.jpg`: 5x4 timestamped contact sheets (one frame per 0.5 s), as in the earlier study.
- `verdicts.jsonl`: model review per take, from the contact sheet + ASR facts:
  `{"take": "3_C", "actions": [{"n": 1, "done": true, "ok": true, "end_s": 2.5}, ...], "window": [s, e] | null,
  "beats_in_window": <ordered actions fully inside the window>, "defects": ["..."]}`.
  Reviewer brief = `review/take_review_brief.md` of the earlier study, extended to judge each ordered action.
- `SUMMARY.md`: table per case x arm: usable window s, actions done in order, beats in window, main defect.

Done = 18 takes received (or each missing one explained), page + sheets + verdicts + summary written, report to the
coordinator with the path, send count, and the first error if any. No code changes to `src/`.
