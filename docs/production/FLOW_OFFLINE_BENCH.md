# Flow queue offline benchmark

**Technical pass for the synthetic checks on DEV.** Across 32 cases the queues made 640 mock submissions with zero duplicate sends, 624 successful bindings, and 16 expected unresolved outcomes. Flow capacity, product performance, and Owner acceptance remain unverified.

At six slots on one simulated endpoint, per-job reconciliation reduced elapsed time by 31% on the regular workload and 37% on the mixed workload. Shared waves used 4 versus 20 reconcile calls on regular inputs and 5 versus 22 on mixed inputs. With two endpoints at ten slots each, both modes finished the regular workload in 207 simulated seconds. The same provider assumptions apply throughout.

In the mixed six-slot case, job-01 was ready at 104 seconds with shared waves and 106 with per-job reconciliation. Its download completed at 226 and 111 seconds respectively. The shared wave waited for slow job-00, which was ready at 214 seconds.

## Reproduce

Run from the DEV checkout with Python 3.12. The script runs the actual FlowStaggeredQueue and FlowMultiAccountPool against mock callbacks, with real queue pacing, local guard writes and slot bookkeeping under a temporary test root. Default subprocess and CDP paths are blocked inside the benchmark process. The inputs use the zero-credit route. [Benchmark script](../../tools/bench_flow_offline.py)

```powershell
$env:PYTHONPATH = 'src'
$env:PYTHONIOENCODING = 'utf-8'
& D:/FilmStudio/.venv/Scripts/python.exe -B tools/bench_flow_offline.py
& D:/FilmStudio/.venv/Scripts/python.exe -B tools/bench_flow_offline.py --json
```

The regular and mixed scenarios each enqueue the same 20 jobs at time zero. One endpoint receives all 20, and the pool assigns 10 jobs to each of two endpoints. Each endpoint has one mock project, eight seconds of minimum spacing after submit acknowledgement, and the configured slot limit. The mocked baseline, submit preparation, reconciliation scan and download take 2, 2, 3 and 2 seconds respectively. Each wave does one baseline, waits for the whole endpoint to settle and downloads sequentially from the scan. A per-job attempt uses its own baseline and waits independently for its own render. Shared polling uses the queue defaults of a 45-second minimum settle and a 15-second cadence.

Regular renders take 90 seconds. The mixed scenario assigns job-00 a 210-second render, makes the first download of job-02 fail and recover on reconciliation, and returns an inconclusive UNBOUND for job-03. The mock never reports confirmed absence or provider failure for that unresolved job. Both queues leave it failed and produce no file. Every job is submitted once, including both post-submit exception cases. Every successful mock output is checked against its original job ID and result media ID. The checks also require the expected endpoint assignment, per-endpoint submit spacing, slot caps and zero held slots at the end.

The JSON includes per-job time to the submit callback, submit acknowledgement, scheduled render readiness, each binding lookup and successful download. All times share the batch start. Makespan includes failures. P95 is nearest-rank time to successful download and excludes the unresolved job. Peak counts queue reservations across endpoints, including the slots held around submit and reconcile. Scans count provider reconciliation callback invocations, including single-job binds and recovery calls.

## Results

Each cell containing a pair lists **shared_wave / per_job**. Each regular case passes 20 of 20 jobs and each mixed case passes 19 of 20. Every case sends exactly 20 times and has zero duplicates.

| Workload | Endpoints | Slots each | Peak | Makespan (s) | P95 (s) | Clips / simulated hour | Baselines | Scans |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Regular | 1 | 1 | 1 / 1 | 1980 / 1980 | 1881 / 1881 | 36.4 / 36.4 | 20 / 20 | 20 / 20 |
| Regular | 1 | 3 | 3 / 3 | 849 / 705 | 847 / 693 | 84.8 / 102.1 | 7 / 20 | 7 / 20 |
| Regular | 1 | 6 | 6 / 6 | 588 / 408 | 586 / 396 | 122.4 / 176.5 | 4 / 20 | 4 / 20 |
| Regular | 1 | 10 | 10 / 9 | 414 / 327 | 412 / 315 | 173.9 / 220.2 | 2 / 20 | 2 / 20 |
| Regular | 2 | 1 | 2 / 2 | 990 / 990 | 990 / 990 | 72.7 / 72.7 | 20 / 20 | 20 / 20 |
| Regular | 2 | 3 | 6 / 6 | 468 / 396 | 468 / 396 | 153.8 / 181.8 | 8 / 20 | 8 / 20 |
| Regular | 2 | 6 | 12 / 12 | 294 / 234 | 294 / 234 | 244.9 / 307.7 | 4 / 20 | 4 / 20 |
| Regular | 2 | 10 | 20 / 18 | 207 / 207 | 207 / 207 | 347.8 / 347.8 | 2 / 20 | 2 / 20 |
| Mixed | 1 | 1 | 1 / 1 | 2118 / 2098 | 2118 / 2098 | 32.3 / 32.6 | 20 / 20 | 21 / 22 |
| Mixed | 1 | 3 | 3 / 3 | 972 / 727 | 972 / 727 | 70.4 / 94.1 | 7 / 20 | 8 / 22 |
| Mixed | 1 | 6 | 6 / 6 | 681 / 432 | 681 / 432 | 100.4 / 158.3 | 4 / 20 | 5 / 22 |
| Mixed | 1 | 10 | 10 / 10 | 462 / 327 | 462 / 327 | 148.1 / 209.2 | 2 / 20 | 3 / 22 |
| Mixed | 2 | 1 | 2 / 2 | 1130 / 1110 | 1130 / 1110 | 60.5 / 61.6 | 20 / 20 | 21 / 22 |
| Mixed | 2 | 3 | 6 / 6 | 593 / 420 | 593 / 420 | 115.3 / 162.9 | 8 / 20 | 9 / 22 |
| Mixed | 2 | 6 | 12 / 12 | 389 / 246 | 389 / 246 | 175.8 / 278.0 | 4 / 20 | 5 / 22 |
| Mixed | 2 | 10 | 20 / 19 | 257 / 219 | 257 / 219 | 266.1 / 312.3 | 2 / 20 | 3 / 22 |

## Evidence limits

The source revision is 3ad25072bb625f9fb7825651be684dc71f8c6195. Two subprocess runs on Python 3.12.13 exited successfully with byte-identical JSON stdout. Its SHA-256 was `4c12ed0a508f9a7e516518917b5db159b7845da7c16a825bf517f8ff9f0cc49b`. Five focused regression tests separately passed for mock endpoint concurrency, warning halt, staggered submits and fail-closed reconciliation.

The timing differences depend on synthetic assumptions about render duration, scan and download cost, readiness polling and overlapping per-job I/O. The model omits browser and network contention, gallery matching, media quality, provider quotas, actual timeouts, profile behavior and shared provider limits across accounts. The files are identity-marker fixtures. Callback counts measure work at the queue boundary and do not estimate CDP navigation counts. Production guard values and Flow authorization stay governed by Owner policy.
