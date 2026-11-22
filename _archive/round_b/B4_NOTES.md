# B4 notes (halt bridge) - executor wt-round-b4, branch studio/round-b4, base a56cb130

## Step
B4 DONE (code + both test files green). Only the final commit of this notes file/tests and the report remain.

## Real halt sha256 (never read/written by tests; hashed only)
before: d96b396e6f9ede3ebf6bc2abbca01b92a7b6a1224931d896ae99b46041d947af
after:  d96b396e6f9ede3ebf6bc2abbca01b92a7b6a1224931d896ae99b46041d947af (equal)

## Done (shas)
- 0a5e08ff notes only; 7fb80e00 single halt_publication name set + broker halt notify; a4523bc8 Muse-side tests (16)
- final WIP commit: AFP-side tests tests/test_round_b_halt.py (11) + this file

## Test counts (PYTHONPATH=<wt>/src, -p no:cacheprovider)
tests/test_round_b_halt.py 11 | src/muse_studio/tests/test_round_b_halt_muse.py 16 | test_blocked_halt 17 |
test_stop_all_r14 17 | test_stop_all_r15 43 | test_broker_bridge 26 | tests/test_s2_lite_intake 63 |
tests/test_broker_lane_contract 41 | tests/test_production_halt 16. All green, no xfail.

## Contract decisions
- One name set halt_publication = {PUBLISHED, HALT_PUBLICATION_PENDING, HALT_PENDING_UNWRITTEN}; renamed in send_halt,
  lane_intake, test_stop_all_r15, contract doc, commands.md in one commit; no dual-name fallback.
- Broker `halt(provider="muse", kind="CAPTCHA")` is called by send_halt.notify_broker only: lane mode only, only after
  _PUBLICATION == PUBLISHED, no lock held, idempotent once OK. Failure/UNCERTAIN -> broker_halt()=="BROKER_HALT_FAILED";
  the lane still exits 4 and intake sets the AFP halt.
- Lock: Muse writer lock stays muse_halt.json.lock (M3 data migration depends on it). New send_halt.halt_file_lock takes
  Muse lock then AFP production_halt.json.lock (the contract's shared lock; skipped if same path) under one deadline.
- Marker fix: mkdir failure -> False (UNWRITTEN); a regular file named halt_pending is not a marker.
- lane_intake: HALT_PENDING_UNWRITTEN and HALT_PUBLICATION_PENDING set the AFP halt and raise ALARM state MUSE_<name>.
- halt.clear_halt(include_pending) and unreadable halt_pending refusal were already correct; covered by tests.

## Wiring needed (files not mine, no xfail rows needed - behaviour is tested through send_halt/pool_runner.main)
1. src/muse_studio/pool_runner.py `_halt_publication` (~:161) and src/muse_studio/cli.py ~:1189 (cmd_run_pool): after
   finish_publication also set `res["broker_halt"] = send_halt.broker_halt()` and include it in the printed JSON keys.
   (finish_publication already performs the bridge call itself, so exit 4 behaviour is already right.)
   Also pool_runner docstring still says "PENDING": should read HALT_PUBLICATION_PENDING.
2. Muse never writes lane_result.json (no non-test writer found). Whichever file produces it (lane.py / pool_runner) must
   copy `halt_publication` and `broker_halt` from `res`; intake reads halt_publication from it.
3. Contract doc docs/muse/AFP_MUSE_LANE_CONTRACT.md s11: state the lock order (Muse lock then AFP halt lock) and the
   HALT_PENDING_UNWRITTEN intake behaviour (not edited here, owner of the doc is A4).

## Open defects
- tests/test_m3_data_migrate.py: 46 failures, environmental (lock-holder child runs `python -I`, muse_studio not
  installed in this worktree); not caused by B4, not in the required set.
