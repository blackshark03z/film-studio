# Ship stop line (Owner decision 2026-11-28)

Owner: "Chốt mốc dừng". This file is the single finish line. Anything not listed here waits until after ship.

## Ship = all three, on ONE fresh farmer sample run end to end
1. Stable: the run finishes without hand edits or manual restarts (usage-limit waits excepted).
2. Full-quality film: passes the director/creative review; Owner approves the master.
3. Speed: <= 10 wall minutes per film minute, measured from script in to master out.

## Scope freeze
- No new gap WPs. Open items (G7a Mediums, scene_boundary_v1 not in inputs_sha256, cue 65 split, MF2 comma-join,
  G8 `still_row_record` drops `tiles[*].presence`, old STILL_ROW_REVIEW rebuild) are logged, not worked, unless the
  benchmark run is blocked by one of them.
- Only two work items remain before the benchmark:
  - A. Muse I/O wave (docs/production/MUSE_IO_STUDY.md on branch claude/muse-io-study-03d9cc): one 30-slot wave + at
    most one confirm wave. Output: usable seconds per generation by shot type and requested length -> shot design rule.
  - B. Fill 30 slots: full-film wave scheduler, redos pooled into full batches, autopilot review without stopping,
    producer timeout ON, no duplicate full QC, assemble < 1 wall min per film min.
- Caps unchanged: 1 director round, 2 attempts per still/take, 2 Codex rounds per WP.

## Outcome rule
- Benchmark meets 1-3 -> ship.
- Benchmark misses -> stop, report the measured breakdown, and cut scope (shot types, film length, features).
  No new round of gap work is opened without the Owner.
