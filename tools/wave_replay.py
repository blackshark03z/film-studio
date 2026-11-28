"""Replay a finished autopilot run's video stage under the old packer, WAVE_SCHEDULER_V1 and SPEC_TAKES_V1 (read-only).

Usage: python tools/wave_replay.py <autopilot run dir> <muse project dir> [--accounts 5] [--max-attempts 3] [--qc-s 0]
       python tools/wave_replay.py --pass-rates <run dir> <muse dir> [<run dir> <muse dir> ...]

Inputs (never written): <run>/autopilot_state.json (each video shot's waves in send order and final status),
<muse>/timings.jsonl (lane_producer start of each wave) and <muse>/shots_manifest.json (framing + dialogue = shot type).
A shot is first ready at the start of its first wave's producer; every attempt but its last failed (the last failed too
unless the shot PASSed); a redo is ready when every take of the attempt before it finished. Render time of a batch of
n shots: R1 * (1 + 0.12 * (n - 1)) (a 6-shot batch ~1.6x a 1-shot one; medians n1 248 s, n6 406 s in
WALL_TIME_BREAKDOWN_20261127). One batch per account at a time; a batch's attempts are committed when it is queued.
Old = THROUGHPUT_WP1 pull: on every event, the ready ids packed over the idle accounts (pack_sizes).
New = wave_scheduler.full_sizes: full batches, a remainder below half a batch waits while anything is in flight.
Spec = New + SPEC_TAKES_V1: a shot whose take 1 is in flight may get ONE spare take (its attempt 2, inside the
attempt cap): spare-only batches on accounts idle after the queue is empty ("idle"), and optionally the free slots of
partial batches ("idle+partial"), ranked by the measured first-take pass rate of the shot type. The spare consumes the
attempt-2 outcome; a spare not yet queued when its take 1 settles is dropped.
"""
import argparse
import heapq
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from film_pipeline.agentic import spec_takes as SP   # noqa: E402
from film_pipeline.agentic.lane_autopilot import pack_sizes   # noqa: E402
from film_pipeline.agentic.wave_scheduler import _ts, full_sizes, read_timings   # noqa: E402

R1 = 248.0
CAP = 6


def render_s(n):
    return R1 * (1 + 0.12 * (n - 1))


def _manifest(muse):
    p = Path(muse) / "shots_manifest.json"
    if not p.is_file():
        return {}
    m = json.loads(p.read_text(encoding="utf-8"))
    rows = m.get("shots") if isinstance(m, dict) else m
    return {str(s.get("shot_id")): s for s in rows or [] if isinstance(s, dict)}


def _take1_waves(st, it):
    return [w for w in it.get("waves") or [] if (st["wmeta"].get(w) or {}).get("take", 1) == 1]


def load(run_dir, muse):
    st = json.loads((Path(run_dir) / "autopilot_state.json").read_text(encoding="utf-8"))
    starts = {}
    for r in read_timings(Path(muse) / "timings.jsonl"):
        if r.get("stage") == "lane_producer" and r.get("wave_id"):
            t = _ts(r["start"])
            if t is not None:
                starts[r["wave_id"]] = min(t, starts.get(r["wave_id"], t))
    man = _manifest(muse)
    shots = {}
    for sid, it in st["video"].items():
        waves = _take1_waves(st, it)
        t0 = [starts[w] for w in waves if w in starts]
        if waves and t0:
            shots[sid] = {"ready": min(t0), "attempts": len(waves), "pass": it["status"] == "PASS",
                          "cls": SP.shot_class(man.get(sid) or {})}
    return shots


def first_take_samples(run_dir, muse):
    """(shot type, first take passed) per settled shot of one run: a first take passed when the shot's only take-1 wave
    PASSed; a shot still in flight, never sent or flagged after one take (not a QC verdict) is left out."""
    st = json.loads((Path(run_dir) / "autopilot_state.json").read_text(encoding="utf-8"))
    man = _manifest(muse)
    out = []
    for sid, it in st["video"].items():
        waves = _take1_waves(st, it)
        if not waves or it.get("pending"):
            continue
        if len(waves) == 1 and it["status"] not in ("PASS", "CAPPED", "PENDING"):
            continue
        out.append((SP.shot_class(man.get(sid) or {}), len(waves) == 1 and it["status"] == "PASS"))
    return out


def simulate(shots, accounts, new, spec=None, max_attempts=3, qc_s=0.0):
    """``spec``: None, or {"partial": bool, "rates": {class: rate}, "ceiling": float}. ``qc_s``: the per-wave QC +
    intake time between a batch's render end and its verdict (a redo is ready, a shot settled, that much later)."""
    t0 = min(s["ready"] for s in shots.values())
    future = [(s["ready"] - t0, sid) for sid, s in shots.items()]   # (ready time, shot)
    heapq.heapify(future)
    used = {sid: 0 for sid in shots}       # attempts committed
    out = {sid: 0 for sid in shots}        # takes of the current attempt set still queued or running
    won = {sid: False for sid in shots}
    spare_ok = []                          # shots whose take 1 is in flight and that may still get a spare
    spares = wasted = 0
    ready, queue, running, batches = [], [], [], []   # running: (end, seq, account, entries); entry = (sid, attempt)
    free = list(range(accounts))
    seq = 0
    now = 0.0
    settled = {}

    def rate(sid):
        return float(spec["rates"].get(shots[sid]["cls"], spec["rates"].get(SP.OTHER, 0.2)))

    def commit(sid):
        used[sid] += 1
        out[sid] += 1
        return sid, used[sid]

    def take_spares(n, exclude=()):
        nonlocal spares
        picked = [s for s in SP.rank([s for s in spare_ok if s not in exclude], rate, spec["ceiling"])][:n]
        for s in picked:
            spare_ok.remove(s)
            spares += 1
        return [commit(s) for s in picked]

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
            off, built = 0, []
            for z in sizes:
                ids = ready[off:off + z]
                off += z
                entries = [commit(s) for s in ids]
                for s in ids:
                    if spec is not None and used[s] == 1 and used[s] < max_attempts:
                        spare_ok.append(s)
                built.append(entries)
            if spec is not None and spec["partial"]:
                for entries in built:   # a spare never shares a batch with its own take 1
                    entries += take_spares(CAP - len(entries), {s for s, _ in entries})
            queue.extend(built)
            ready = ready[off:]
        if spec is not None and spare_ok:
            extra = len(free) - len(queue)
            while extra > 0 and spare_ok:
                got = take_spares(CAP)
                if not got:
                    break
                queue.append(got)
                extra -= 1
        while queue and free:
            entries = queue.pop(0)
            acct = free.pop(0)
            batches.append(len(entries))
            seq += 1
            heapq.heappush(running, (now + render_s(len(entries)), seq, acct, entries))
        nxt = [x for x in (running[0][0] if running else None, future[0][0] if future else None) if x is not None]
        if not nxt:
            if ready:   # nothing in flight and nothing to come: the new packer sends it as the last wave next loop
                continue
            break
        now = min(nxt)
        while running and running[0][0] <= now:
            _, _, acct, entries = heapq.heappop(running)
            free.append(acct)
            for sid, att in entries:
                s = shots[sid]
                out[sid] -= 1
                if s["pass"] and att == s["attempts"]:
                    won[sid] = True
                if out[sid] > 0:
                    continue
                if sid in spare_ok:   # take 1 settled before a spare went: the spare is dropped
                    spare_ok.remove(sid)
                if won[sid]:
                    if used[sid] > s["attempts"]:
                        wasted += 1   # the attempt that passed was the first; the spare after it was not needed
                    settled[sid] = now + qc_s
                    continue
                if used[sid] < s["attempts"]:
                    heapq.heappush(future, (now + qc_s, sid))
                else:
                    settled[sid] = now + qc_s
    hist = Counter(batches)
    lat = sorted((settled[s] - (shots[s]["ready"] - t0)) / 60.0 for s in settled)
    res = {"batches": len(batches), "mean_slots_per_batch": round(sum(batches) / len(batches), 2),
           "single_shot_batches": hist.get(1, 0), "sizes": dict(sorted(hist.items())),
           "video_makespan_min": round(max(settled.values(), default=now) / 60.0, 1), "slots": sum(batches),
           "shot_latency_mean_min": round(sum(lat) / len(lat), 1) if lat else 0.0,
           "shot_latency_p90_min": round(lat[int(0.9 * (len(lat) - 1))], 1) if lat else 0.0}
    if spec is not None:
        res.update(spares=spares, spares_not_needed=wasted)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+", help="<run dir> <muse dir> (pairs with --pass-rates)")
    ap.add_argument("--accounts", type=int, default=5)
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--qc-s", type=float, default=0.0, help="per-wave QC + intake s before a verdict (default 0)")
    ap.add_argument("--pass-rates", action="store_true", help="print the measured first-take pass rate per shot type")
    a = ap.parse_args(argv)
    if len(a.paths) % 2:
        ap.error("paths come in <run dir> <muse dir> pairs")
    pairs = list(zip(a.paths[0::2], a.paths[1::2]))
    if a.pass_rates:
        samples = [x for run, muse in pairs for x in first_take_samples(run, muse)]
        print(json.dumps(SP.measure(samples)))
        return
    if len(pairs) != 1:
        ap.error("one <run dir> <muse dir> pair")
    shots = load(*pairs[0])
    print(f"shots {len(shots)}  attempts {sum(s['attempts'] for s in shots.values())}  accounts {a.accounts}  "
          f"qc_s {a.qc_s:g}")
    rates = dict(SP.DEFAULT_PASS_RATES)
    for name, new, spec in (("old pack_sizes", False, None), ("wave_scheduler_v1", True, None),
                            ("spec idle", True, {"partial": False}), ("spec idle+partial", True, {"partial": True})):
        if spec is not None:
            spec = {**spec, "rates": rates, "ceiling": SP.DEFAULT_MAX_RATE}
        print(f"{name:18} {json.dumps(simulate(shots, a.accounts, new, spec, a.max_attempts, a.qc_s))}")


if __name__ == "__main__":
    main()
