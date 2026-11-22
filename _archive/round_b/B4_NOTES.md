# B4 notes (halt bridge) - executor wt-round-b4, branch studio/round-b4, base a56cb130

## Step
B4 Halt bridge, just started. Nothing implemented yet (analysis only).

## Real halt sha256 (never touched by tests)
before: d96b396e6f9ede3ebf6bc2abbca01b92a7b6a1224931d896ae99b46041d947af (measured at start, %LOCALAPPDATA%\FilmStudio\muse-data\muse_halt.json)
after: not measured yet

## Done
- Baseline: 206 existing tests green (test_stop_all_r14/r15, test_broker_bridge, test_s2_lite_intake, test_broker_lane_contract, test_production_halt).

## Findings that drive the work
- send_halt.py (src/muse_studio/core): _PUBLICATION "PENDING" at ~:45, :308, :338 -> rename to HALT_PUBLICATION_PENDING.
- lane_intake.py: matcher "PENDING" at :935, :961 (+ docstring :22) -> HALT_PUBLICATION_PENDING.
- Tests naming PENDING publication: src/muse_studio/tests/test_stop_all_r15.py:540 (status == "PENDING"). Docs: contract s7.4/s11, commands.md:98.
- Broker `halt` already exists in broker_bridge.py (halt verb); no change needed so far -> do not touch broker_bridge.py.
- Wiring needed (files not mine): pool_runner.py/_halt_publication + cli.py (login block path, cmd_run_pool): after finish_publication, call bridge halt; failure/UNCERTAIN -> exit 4 with halt_broker status.
- clear --include-pending already implemented in film_pipeline/production/halt.py (clear_halt); unreadable halt_pending dir already refuses in both AFP stop_signals and Muse _read_machine_signals.

## Next action
1. Add send_halt.bridge_halt() (no Muse lock held) + rename PENDING; update intake matcher + tests in ONE commit.
2. Tests: tests/test_round_b_halt.py, src/muse_studio/tests/test_round_b_halt_muse.py.

## Open defects / xfails / wiring-needed
none yet
