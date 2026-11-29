"""Projected wall minutes per film minute for a stack of speed levers (read-only arithmetic, no I/O on projects).

Usage: python tools/speed_stack_sim.py [--film-min 4.2] [--json]

Every input is a measured or cited number from docs/production/SPEED_LEVERS_20261129.md (the doc cites the source of
each default below). The model, per film of F film minutes:

  video   N = gens_per_film_min * F generations, batches of 6 per live account.
          capacity term  = ceil(N / (6 * A)) * T6(A)          (T6 = 6-batch wall at A concurrent accounts, measured)
          latency term   = redo_depth * (T1 + qc_eval_s + intake_s)   (serial redo chain of the slowest shot)
          video wall lies between max(cap, lat) (redo of early shots fully overlapped) and cap + lat (no overlap);
          both are reported, the midpoint is the projection.
  stills  Ns = stills_per_film_min * F stills, batches of 4 per live account, T4 per batch: stills wall =
          ceil(Ns / (4 * A)) * T4. Stills share the video accounts, so overlap ON moves all but the first still wave
          into the video capacity term (it then only saves time where the video stage is latency-bound, i.e. while
          accounts would idle on the redo chain); overlap OFF keeps the whole stills wall on the critical path.
  QC      overlap OFF: every evaluation is on the critical path. Overlap ON: the last wave's evaluations, or the
          backlog when QC is slower than video (N * qc_eval_s / workers - video capacity seconds), whichever is
          larger. Re-audits after a mid-run manifest rewrite add `reaudit_evals` evaluations on the critical path.
  assemble cold or warm (assemble_fast_v1, S1 measured).
  idle    agent turns between autopilot rounds (measured) or in-run approval (planned).
  preprod, lane overhead: plan figures (owned by WP P / WP S).

Output: one row per stage in wall minutes per film minute and the total, for each scenario.
"""
import argparse
import json
import math
from dataclasses import asdict, dataclass, replace
from typing import Dict, List, Tuple

CAP = 6

# 6-batch video wall (s) by number of accounts rendering at once: ana3 over ap1/s2/s3 producer rows
# (alone 193 s, 1-2 others 207 s, >= 3 others 283 s).
T6_BY_CONCURRENCY = ((1, 193.0), (3, 207.0), (10 ** 6, 283.0))


def t6(accounts: int) -> float:
    for upto, secs in T6_BY_CONCURRENCY:
        if accounts <= upto:
            return secs
    return T6_BY_CONCURRENCY[-1][1]


@dataclass(frozen=True)
class Stack:
    name: str
    gens_per_film_min: float      # video generations sent per film minute, redos included
    accounts: int                 # live accounts rendering at once (quota-bound, not the 48 nominal slots)
    redo_depth: float             # serial attempts of the slowest shot (waves per shot, tail)
    t1_s: float = 110.0           # 1-2 shot redo batch wall (measured n=1 median 109-115 s)
    qc_eval_s: float = 15.0       # wall per QC evaluation in qc_audit (measured 12.3-17.5 s)
    qc_workers_eff: float = 1.0   # effective QC parallelism (ASR lock serialises; 1.0 = measured behaviour)
    intake_s: float = 8.0         # lane_intake wall per batch (measured 2-8 s)
    qc_overlap: bool = False      # QC of wave n runs while wave n+1 renders
    reaudit_evals: int = 0        # evaluations re-run after a mid-run manifest rewrite (s3: 118 + 147)
    stills_overlap: bool = False  # stills of wave n+1 made while wave n renders
    stills_per_film_min: float = 47.6    # stills sent per film minute, redos included (s3 201 / 4.22)
    t4_s: float = 140.0           # 4-still batch wall (n=4 median 129-151 s)
    assemble_warm: bool = False   # assemble_fast_v1 warm cache kept warm during the run
    assemble_cold: float = 1.447  # S1 measured
    assemble_warm_v: float = 0.300
    idle: float = 11.4            # agent turns between rounds (measured ap1 12.2, s2 10.6)
    preprod: float = 2.0          # plan figure, WP P
    lane: float = 0.5             # plan figure, WP S


def project(s: Stack, film_min: float) -> Dict[str, float]:
    """Wall minutes per film minute by stage, plus video bounds and the total (midpoint of the video bounds)."""
    f = float(film_min)
    if not f > 0 or math.isinf(f):
        raise ValueError("film_min must be a finite number > 0")
    n = s.gens_per_film_min * f
    waves = math.ceil(round(n / (CAP * max(1, s.accounts)), 9)) if n > 0 else 0   # round: 42.00000000000001 is 42
    cap_s = waves * t6(s.accounts)
    lat_s = s.redo_depth * (s.t1_s + s.qc_eval_s + s.intake_s)
    ns = s.stills_per_film_min * f
    stills_s = math.ceil(ns / (4 * max(1, s.accounts))) * s.t4_s if ns > 0 else 0.0
    if s.stills_overlap and stills_s > s.t4_s:
        cap_s += stills_s - s.t4_s      # shared accounts: the later still waves take video capacity
        stills_s = s.t4_s
    video_lo = max(cap_s, lat_s) / 60.0 / f
    video_hi = (cap_s + lat_s) / 60.0 / f
    video = (video_lo + video_hi) / 2.0
    w = max(1.0, s.qc_workers_eff)
    qc_total_s = n * s.qc_eval_s / w
    if s.qc_overlap and waves:
        per_wave = CAP * max(1, s.accounts)
        last_n = n - (waves - 1) * per_wave
        last_wave_s = max(min(last_n, 1.0) * s.qc_eval_s, last_n * s.qc_eval_s / w)   # one eval is never split
        # QC can start only when the first wave lands, so it overlaps the remaining (waves - 1) renders
        qc_s = max(last_wave_s, qc_total_s - (cap_s - t6(s.accounts)))
    else:
        qc_s = qc_total_s
    qc = (qc_s + s.reaudit_evals * s.qc_eval_s / w) / 60.0 / f
    stills = stills_s / 60.0 / f
    assemble = s.assemble_warm_v if s.assemble_warm else s.assemble_cold
    rows = {"preprod": s.preprod, "stills": stills, "video": video, "qc": qc, "assemble": assemble,
            "idle": s.idle, "lane": s.lane}
    out = {k: round(v, 2) for k, v in rows.items()}
    out["video_lo"] = round(video_lo, 2)
    out["video_hi"] = round(video_hi, 2)
    out["waves"] = waves
    out["total"] = round(sum(rows.values()), 2)
    return out


def scenarios() -> List[Tuple[Stack, str]]:
    """Today's measured stack, then levers added one at a time (each row keeps the levers above it)."""
    today = Stack("s3 today (1 live account, 38.6 gens)", gens_per_film_min=38.6, accounts=1, redo_depth=3.2,
                  reaudit_evals=265, idle=11.4)
    rows = [(today, "measured inputs")]
    s = replace(today, name="+ 4 live accounts", accounts=4)
    rows.append((s, "quota-bound; 48 slots need 8 live accounts"))
    s = replace(s, name="+ in-run approval (idle -> 0.5)", idle=0.5)
    rows.append((s, "WP S route; agent turns off the critical path"))
    s = replace(s, name="+ no mid-run re-audit", reaudit_evals=0)
    rows.append((s, "requeue/chain must not rewrite untouched shots"))
    s = replace(s, name="+ QC overlap", qc_overlap=True)
    rows.append((s, "lane_qc_async already overlaps scoped QC; final audit reuse"))
    s = replace(s, name="+ QC parallel (-40% QC wall)", qc_workers_eff=1.67)
    rows.append((s, "qc_parallel_v1 (S2 measured -40%), 4 High open"))
    s = replace(s, name="+ stills overlap", stills_overlap=True)
    rows.append((s, "wave n+1 stills while wave n renders"))
    s = replace(s, name="+ warm assemble", assemble_warm=True)
    rows.append((s, "assemble_fast_v1 warm 0.300"))
    s = replace(s, name="+ seq_decode_v1 (QC eval -34.7%)", qc_eval_s=round(15.0 * 57.4 / 87.9, 1))
    rows.append((s, "measured 87.9 -> 57.4 s over 5 candidates, same verdicts"))
    s = replace(s, name="+ WP D1 (15 gens, redo depth 2)", gens_per_film_min=15.0, redo_depth=2.0,
                stills_per_film_min=round(47.6 * 15.0 / 38.6, 1))
    rows.append((s, "planned gens per film min <= 15"))
    s = replace(s, name="+ 8 live accounts", accounts=8)
    rows.append((s, "optional: needs quota on 8 accounts"))
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--film-min", type=float, default=4.2)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    out = []
    for s, note in scenarios():
        out.append({"scenario": s.name, "note": note, **project(s, a.film_min), "inputs": asdict(s)})
    if a.json:
        print(json.dumps(out, indent=1))
        return 0
    cols = ("preprod", "stills", "video", "qc", "assemble", "idle", "lane", "total")
    print(f"film minutes = {a.film_min}")
    print(f"{'scenario':38s} " + " ".join(f"{c:>8s}" for c in cols) + "   video lo-hi")
    for r in out:
        print(f"{r['scenario'][:38]:38s} " + " ".join(f"{r[c]:8.2f}" for c in cols)
              + f"   {r['video_lo']:.2f}-{r['video_hi']:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
