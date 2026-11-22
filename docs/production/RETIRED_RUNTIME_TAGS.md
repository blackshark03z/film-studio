# Retired runtime tags

Rule: a runtime tag (`studio-rt-<yyyymmdd>-<n>`) is never reused and never deleted. A bad tag is retired by adding a row here; the next build uses a new `<n>`.
See `docs/production/M3_MERGE_PLAN.md` section 8 and `docs/muse/AFP_MUSE_LANE_CONTRACT.md` section 12.

| Tag | Retired on | Reason | Replaced by |
|---|---|---|---|
| studio-rt-20261122-3 | 2026-11-22 | Build failed at RUNTIME_BUILD_SCANNER (two test sentinel TOKEN constants not allowlisted); partial tree left, no manifest, never used | studio-rt-20261122-4 |
