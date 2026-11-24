# Speed plan — least wall time per film minute at good quality (Owner, 2026-11-24)

Owner: "hoàn thiện hệ thống và thử trên mẫu demo 3 - 5 phút để đánh giá chất lượng và benchmark + tìm bottle neck có
thể cải thiện trong toàn bộ quy trình. Mục tiêu dùng thời gian ít nhất để sản xuất mỗi phút phim mà vẫn đảm bảo chất
lượng tốt". No full farmer25 run; the CH05-06 sample (3:08) is the test bed.

## Metric
- Primary: wall minutes per finished film minute (set-up -> master), split by stage (bench_stages), with outage
  (bench_outage) and disk (bench_disk) as their own rows. Baseline: p1-v2-bench (2:40 film) ≈ 2.6 h busy critical
  path, ≈ 1.5 h without the outage (`projects/p1_farmer_v2/BENCHMARK.md` §7).
- Quality floor (must not regress): qc-audit technical PASS, face gate, kf_check lead >= 0.50, exposure floor,
  creative review of the contact sheet; Owner acceptance stays the Owner's.

## Workstreams (parallel, disjoint files, each its own worktree + Codex review before merge)
| WS | Bench row | Items (verify first: skip what main already does, prove it on the bench case) | Main files |
|---|---|---|---|
| A QC automation | #2 agent take review (≈ 1.5 of 5–6 h for 25 min) | D15 hard cut inside a QC-PASS take (S10 t3/t4 cut at 1.21 s), D23 wardrobe drift vs KF, D24 repeated line + cut, D22 qc-audit skips/flags lane-AMBIGUOUS children, D19 take-pin/trim override for assemble | muse_studio/core/film_qc_engine.py, qc-audit / promote-take CLI |
| B KF preflight | #3 KF rework (22 % FAIL) | D1 AXIS_TEXT_CONFLICT, D2 prop state in keyframe_key, D3 framing vs opening_state, D17 RED rating for macro body-part inserts, D6 design lock during a wave | keyframe design / preflight / preprod review |
| C Lane custody | #5 custody + #7 disk | after the lane-prepared fix merges: D18 receipt without batch_id, D20 retired flag vs quota-out, D13 runner resume, D14 video auto-resend, D21 disk headroom alert | lane_runner / lane_intake / lane_producer (same executor as the lane fix, sequential) |
| D Sample run | test bed | farmer25 CH05-06 redo on all usable accounts, per-shot pipeline; at the end bench_* -> `projects/farmer25_sample/BENCHMARK.md` with min per film minute vs baseline | films/farmer25, projects/farmer25_sample |

Video quota (Owner 2026-11-25): 9 Muse accounts ≈ 1800 sends/day, ≈ 54 concurrent jobs; a 25-min film needs
≈ 400–600 sends. Quota is not the bottleneck; video wall = serial rounds × ~7–10 min render (median 436 s, p90 572 s).
So: 2–3 takes per shot in the first round (spend quota to save rounds), fewer rework rounds (WS-A/B), no idle or stuck
accounts (WS-C).

Merge order: whatever passes review first; new runtime tag after each merge batch; the sample's later waves pick up
the newest tag between waves.
