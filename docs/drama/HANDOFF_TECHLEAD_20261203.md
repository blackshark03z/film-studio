# Tech lead handoff, 2026-12-03 (Claude coordinator -> next tech lead, any model)

Written because Claude weekly usage reached 89% (reset 2026-12-05 21:59Z). The Owner said (2026-12-03): "Trước khi
còn 5% hạn mức tuần thì tạo toàn bộ handoff bàn giao nhé, nếu không xong mình cho gemini 4 carbon tiếp quản techlead
làm tiếp". Read this file, then `AGENTS.md`, `docs/production/OWNER_POLICY.md`, `docs/production/SHIP_STOP_LINE.md`,
`docs/drama/STATUS.md` (one page, current). Answer the Owner in Vietnamese; code and commits in English.

## 1. Goal and where we are
- Ship = SHIP_STOP_LINE criteria 1 (one fresh farmer sample run end to end with no hand edits / manual restarts) +
  2 (creative review, then the Owner approves the master). Speed (criterion 3) is measured only.
- Ship run 1 (`projects/farmer25_ship1`, ship1e) FAILED criterion 1 (hand edits D18-D71, `D:/film-work/ship1/defects.md`);
  partial review-only master 55/66; creative review RECOMMEND_REVISE 4/10.
- Step 4 DONE (all merged to main and pushed; plan + briefs `docs/production/PRE_SHIP2_FIXES.md`):
  - WP-A 22847d7c (+ test fix 1914c6e1): `max_render_rounds` (default 2) = paid-render ceiling per item, separate from
    `max_attempts_per_shot` (D70); AMBIGUOUS + broker_settled jobs are custody-clear unless a delivered result is
    unregistered, code `AMBIGUOUS_RESULT_UNREGISTERED`; pause and final audit share `Ctx.custody_open` (D61).
  - WP-B f803a222: SRT cues max 7 s, 2-frame gap, no overlap; "if if" stutter collapse under `dialogue_speech_only_v1`.
  - WP-C 5071114f: `still_continuity_v1` (+ `still_continuity_advisory_v1`): a Codex judge checks each scene's keyframe
    row (time of day, wardrobe, props, opening state, place) before its video; RESTAGE redraws inside the cap; with
    advisory ON a keyframe still failing at the cap is KEPT and recorded `SC_ADVISORY_KEPT`. Preprod WARNs plan-card
    contradictions. `inrun_judge.judge` is fail-closed (absolute image paths, Codex exit code checked).
  - WP-D 8dee7be1: `coverage_variety_v1`: setup-repetition WARN findings per scene go to the director round.
- Step 5 IN FLIGHT: ship run 2, plan `docs/production/SHIP_RUN2_20261203.md`. UPDATE: first attempt `farmer25_ship2`
  held at preprod (S2-D2, quoted lines in narration); fixed 97100efa (`quoted_speech_dialogue_v1`), runtime
  `studio-rt-20261203-63` (-63 48ae8cf5 speech_only lead-in; -64 e1f4916c token addressee in patch replay, S2-D3); the run restarts fresh on -64 (project name in `D:/film-work/ship2/RESUME.md`; use it and -64 below where -61/ship2 are named).
  - Runtime `studio-rt-20261203-61` (tag on main 5071114f, pushed; manifest `D:\film-work\_rt\studio-rt-20261203-61.
    runtime_manifest.json`, sha256 0b6fee0d...; `runtime check` ok; secret scan 0 failed). The only built runtime.
  - Project `projects/farmer25_ship2` (git-ignored), input copied from `projects/farmer25_ship1/input/`.
  - world_rules: ship1 set + `dialogue_speech_only_v1`, `still_continuity_v1`, `still_continuity_advisory_v1`,
    `coverage_variety_v1`. 10 Muse accounts ACTIVE (weekly 54-100% at start).
  - Executor: Claude session "Ship run: fresh farmer sample end to end" (local_6c463cfa). Its resume file:
    `D:/film-work/ship2/RESUME.md`; its defect log: `D:/film-work/ship2/defects.md`. At handoff time it was in
    preprod (director round r01). If that session is stopped by the usage limit, the next tech lead resumes the run
    from RESUME.md.
  - Defect so far: S2-D1 (executor stepped a preprod answer before the answerer finished; two writers on one answer
    file). Ruled NOT a criterion-1 failure (no hand edit/restart); code fix parked post-ship.

## 2. How to continue ship run 2 (if the Claude executor is gone)
1. Read `D:/film-work/ship2/RESUME.md` and the tail of `D:/film-work/ship2/defects.md`.
2. Preprod (if not finished): `preprod auto --audio-mode native_drama --cinematic-cutaways --wave-size 6
   --max-rounds 2` in the project. At each WAIT it prints task files; each needs an answer JSON written from the task
   text alone. **Owner takeover decision (2026-12-03):** Coordinator = Gemini 4 Carbon (`high`, orchestrates only; never
   writes preprod answers or judges media itself per OWNER_POLICY item 5); Worker = Codex CLI `gpt-6.2-sol` (`high`) for
   preprod task answers and bounded code WPs; Reviewer = Codex CLI `gpt-6-astra` (`high`, read-only) for code review and
   contact-sheet / creative reviews. Step only after the answerer has exited 0 + 60 s file stability (S2-D1).
3. Lane: `lane accounts onboard --all-new` (already done), `lane bootstrap --muse-film projects/farmer25_ship2
   --from-spec <ship1 template spec in projects/farmer25_ship1/_review/lane/>`, then
   `$RTPY -m film_pipeline.cli lane autopilot --spec <spec>` where `$RTPY` is the python of
   `D:\film-work\_rt\studio-rt-20261203-61.venv`. Spec must hold `max_render_rounds` 2, `max_attempts_per_shot` <= 3.
   Real sends only from the -61 runtime, never from the dev tree.
4. Agent approvals the autopilot asks for (`--approve ID=PATH --why ...`) are delegated by OWNER_POLICY item 1
   (written film-creative-review per item). The still-continuity and scene-row judges are Codex (allowed).
5. Stop and report instead of improvising: a master-path shot FLAGGED/CAPPED at the end (no `--allow-missing`);
   CAPTCHA / verification / unusual activity (stop all sends, quarantine, tell the Owner); no usable account; Codex
   quota out (tell the Owner); D: under 6 GB.
6. After the master: fill the Result section of SHIP_RUN2_20261203.md and `projects/farmer25_ship2/BENCH_SHIP.md`;
   judge criterion 1 honestly from defects.md (any hand edit/restart = FAILED); run the creative review (skill
   `film-creative-review`, contact sheet, blind read); report the master path to the Owner in Vietnamese. The Owner
   decides acceptance (criterion 2).

## 3. Rules that bite (full list in OWNER_POLICY / AGENTS.md)
- Never print or commit proxies, tokens, cookies, emails, account ids, profile lists. Never commit films/,
  projects/, accounts/leases, .env, uv.lock. No reset/clean/bare stash/force push. Check `gh repo view --json
  visibility` = PRIVATE before every push. Never delete through a junction (`C:\Temp\afp_ntfs_offload` targets).
- No Gemini API; agy only as an unmodified CLI code worker in its own worktree (item 5).
- Caps: 2 director rounds, 2 paid render rounds per still/take, 2 Codex review rounds per WP. Codex review:
  `bash ~/.claude/bin/codex-review.sh <repo> <prompt.md> <out.md>` (read out.md only on exit 0).
- Creative/business calls are the tech lead's (item 6); the Owner keeps publishing, accounts/purchases, final master
  acceptance.

## 4. State of the machine
- D: 14 GB free (floor 5.4). Reserve if needed (permanent deletion: ask the Owner first): old benchmark projects
  `projects/farmer25_ap1` 3.1 GB, `farmer25_s2` 3.1 GB, `farmer25_slice1/2` 1.5 GB. Keep `farmer25_ship1` (ship run 1
  evidence) and BLACK_PILOT.
- Worktrees left: `.claude/worktrees/wp-d-shot-design-ca5efb` (detached d24a5724, NOT merged, owner unknown: keep),
  agy/codex worktrees under `D:/film-work/_wt_*` and `C:/Users/ADMIN/.gemini/...` (not ours to clean).
- Known failing tests on main (pre-existing, not blockers): `tests/test_m3_import_boundary.py` (2: muse test imports
  film_pipeline), `tests/test_so3_identity_verdict.py::test_gate_version_carries_the_suffix_...`. Hang: `test_gate_sync::
  test_deliver_syncs_film_json_gates_and_reuses_archive`.
- Focused test command: `PYTHONPATH=src python -m pytest -q -p no:cacheprovider <files>`.

## 5. Open items after ship run 2 (parked, see STATUS "Parked until after ship")
- Preprod answer handoff guard (completion marker / single writer), S2-D1.
- `_resume_recheck` does not re-check the render ceiling for a wave planned before an upgrade (WP-A Codex #3).
- Judge left/right inconsistency on wide porch shots; S026 video prompt says "morning" (take_chaining) (WP-C).
- Coverage: cross-scene setup reuse not measured (WP-D).
- 64fc7573c672 (ship1) needs an official `settle_child`; ship1-only, does not block.
- SRT: a line spoken faster than 20 chars/s only gets a warning (needs an upstream text split).
