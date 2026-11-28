"""Replay a finished autopilot run's video stage under the old packer and WAVE_SCHEDULER_V1 (read-only).

Usage: python tools/wave_replay.py <autopilot run dir> <muse project dir> [--accounts 5]

Inputs (never written): <run>/autopilot_state.json (each video shot's waves in send order and final status) and
<muse>/timings.jsonl (lane_producer start of each wave). A shot is first ready at the start of its first wave's
producer; every attempt but its last failed (the last failed too unless the shot PASSed); a redo is ready when the
attempt before it finished. Render time of a batch of n shots: R1 * (1 + 0.12 * (n - 1)) (a 6-shot batch ~1.6x a
1-shot one; medians n1 248 s, n6 406 s in WALL_TIME_BREAKDOWN_20261127). One batch per account at a time.
Old = THROUGHPUT_WP1 pull: on every event, the ready ids packed over the idle accounts (pack_sizes).
New = wave_scheduler.full_sizes: full batches, a remainder below half a batch waits while anything is in flight.
"""
import argparse
import heapq
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from film_pipeline.agentic.lane_autopilot import pack_sizes   # noqa: E402
from film_pipeline.agentic.wave_scheduler import _ts, full_sizes, read_timings   # noqa: E402

R1 = 248.0
CAP = 6


def render_s(n):
    return R1 * (1 + 0.12 * (n - 1))


def load(run_dir, muse):
    st = json.loads((Path(run_dir) / "autopilot_state.json").read_text(encoding="utf-8"))
    starts = {}
    for r in read_timings(Path(muse) / "timings.jsonl"):
        if r.get("stage") == "lane_producer" and r.get("wave_id"):
            t = _ts(r["start"])
            if t is not None:
                starts[r["wave_id"]] = min(t, starts.get(r["wave_id"], t))
    shots = {}
    for sid, it in st["video"].items():
        waves = [w for w in it.get("waves") or [] if (st["wmeta"].get(w) or {}).get("take", 1) == 1]
        t0 = [starts[w] for w in waves if w in starts]
        if waves and t0:
            shots[sid] = {"ready": min(t0), "attempts": len(waves), "pass": it["status"] == "PASS"}
    return shots


def simulate(shots, accounts, new):
    t0 = min(s["ready"] for s in shots.values())
    future = [(s["ready"] - t0, sid) for sid, s in shots.items()]   # (ready time, shot)
    heapq.heapify(future)
    left = {sid: s["attempts"] for sid, s in shots.items()}
    ready, queue, running, batches = [], [], [], []   # running: (end, account, ids)
    free = list(range(accounts))
    now = 0.0
    while future or ready or queue or running:
        while future and future[0][0] <= now:
            ready.append(heapq.heappop(future)[1])
        idle = len(free) - len(queue)
        if ready and (new or idle > 0):
            if new:
                last = not running and not queue and not future
                sizes = full_sizes(len(ready), CAP, last)
            else:
                sizes = pack_sizes(len(ready), idle, CAP)
            off = 0
            for z in sizes:
                queue.append(ready[off:off + z])
                off += z
            ready = ready[off:]
        while queue and free:
            ids = queue.pop(0)
            acct = free.pop(0)
            batches.append(len(ids))
            heapq.heappush(running, (now + render_s(len(ids)), acct, ids))
        nxt = [x for x in (running[0][0] if running else None, future[0][0] if future else None) if x is not None]
        if not nxt:
            if ready:   # nothing in flight and nothing to come: the new packer sends it as the last wave next loop
                continue
            break
        now = min(nxt)
        while running and running[0][0] <= now:
            _, acct, ids = heapq.heappop(running)
            free.append(acct)
            for sid in ids:
                left[sid] -= 1
                if left[sid] > 0:
                    heapq.heappush(future, (now, sid))
    hist = Counter(batches)
    return {"batches": len(batches), "mean_slots_per_batch": round(sum(batches) / len(batches), 2),
            "single_shot_batches": hist.get(1, 0), "sizes": dict(sorted(hist.items())),
            "video_makespan_min": round(now / 60.0, 1), "slots": sum(batches)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("muse")
    ap.add_argument("--accounts", type=int, default=5)
    a = ap.parse_args(argv)
    shots = load(a.run_dir, a.muse)
    print(f"shots {len(shots)}  attempts {sum(s['attempts'] for s in shots.values())}  accounts {a.accounts}")
    for name, new in (("old pack_sizes", False), ("wave_scheduler_v1", True)):
        print(f"{name:18} {json.dumps(simulate(shots, a.accounts, new))}")


if __name__ == "__main__":
    main()
