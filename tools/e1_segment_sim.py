"""E1 (SPEED_LEVERS_20261129 section 5) projection: whole-film vs independent segments vs pipelined segments (wall min per film min)."""
import math, sys
from dataclasses import replace
sys.path.insert(0, r"D:\FilmStudio\.claude\worktrees\speed-lane-c8ad7b\tools")
import speed_stack_sim as S

# D1 stack (last-but-one sim row), preprod removed: segmented preprod is added here.
BASE = [st for st, _ in S.scenarios()][-2]
BASE = replace(BASE, preprod=0.0)
NODE1 = replace([st for st, _ in S.scenarios()][-3], preprod=0.0)   # all speed levers, no D1 (38.6 gens)

def render_min(stack, seg_fm, seg_acc, total_acc, tail=True):
    """stills + video + qc wall (min) for one segment on seg_acc accounts while total_acc render at once."""
    orig = S.t6
    S.t6 = lambda a: orig(total_acc)          # concurrency = all accounts on the machine, not the segment's share
    try:
        st = replace(stack, accounts=1)
        # fractional share of accounts: scale capacity by hand
        n = st.gens_per_film_min * seg_fm
        waves = math.ceil(round(n / (S.CAP * seg_acc), 9))
        cap_s = waves * orig(total_acc)
        lat_s = st.redo_depth * (st.t1_s + st.qc_eval_s + st.intake_s) if tail else 0.0
        ns = st.stills_per_film_min * seg_fm
        stills_s = math.ceil(ns / (4 * seg_acc)) * st.t4_s
        if st.stills_overlap and stills_s > st.t4_s:
            cap_s += stills_s - st.t4_s
            stills_s = st.t4_s
        video_s = (max(cap_s, lat_s) + cap_s + lat_s) / 2.0
        w = max(1.0, st.qc_workers_eff)
        qc_total = n * st.qc_eval_s / w
        per_wave = S.CAP * seg_acc
        last_n = n - (waves - 1) * per_wave
        qc_s = max(min(last_n, 1.0) * st.qc_eval_s, last_n * st.qc_eval_s / w, qc_total - (cap_s - orig(total_acc)))
        return (stills_s + video_s + qc_s) / 60.0
    finally:
        S.t6 = orig

# Preprod components (min), measured: s4 mtimes (bible 2.0, chunks 4.4 longest of 3 parallel), WP P arms.
ARMS = {
    # name: (director whole-film min, lens min per round, other per-run min (code, finish, agent turns, rejects))
    "arm b (5.0)": (15.0, 1.0, 4.3),
    "b2 (7.5)": (24.0, 2.35, 2.1),
    "s4 (12.4)": (21.7 + 2 * 3.0, 3.0, 9.4),   # 3 director rounds; review rounds ~3 min; rest of 52.2 incl. setup
}
LEVERS_REST = lambda F: (BASE.idle + BASE.lane + BASE.assemble_warm_v) * F   # film-level, min

def bible_min(F):
    return 1.0 + 0.24 * F      # 2.0 at 4.2 (s4), assumption beyond

def chunk_min(seg_fm):
    return 4.4 if seg_fm > 1.5 else 2.4     # chunks already run in parallel; longest chunk sets the wall

def preprod_seg(arm, seg_fm, F, fixed):
    d, lens, other = ARMS[arm]
    director = d * (fixed + (1 - fixed) * seg_fm / 4.2)     # d measured on 4.2 fm
    return chunk_min(seg_fm) + 2 * lens + director + other

def whole(arm, F, A, fixed=0.0, stack=BASE):
    d, lens, other = ARMS[arm]
    P = bible_min(F) + chunk_min(F) + 2 * lens + d * (fixed + (1 - fixed) * F / 4.2) + other
    R = render_min(stack, F, A, A)
    return (P + R + LEVERS_REST(F)) / F, P / F


def independent(arm, F, A, K, fixed, stack=BASE):
    s = F / K
    P = preprod_seg(arm, s, F, fixed)
    R = render_min(stack, s, A / K, A)
    film = (bible_min(F) + P + R + LEVERS_REST(F)) / F
    avg_seg = (P + R) / s        # Owner's per-segment ratio (each segment on A/K accounts)
    return film, avg_seg, (bible_min(F) + P) / F

def pipelined(arm, F, A, K, fixed, stack=BASE, tails="hi"):
    s = F / K
    t_pre = bible_min(F)
    t_ren = 0.0
    first_start = None
    for k in range(K):
        t_pre += preprod_seg(arm, s, F, fixed)
        start = max(t_pre, t_ren)
        if first_start is None:
            first_start = start
        last = k == K - 1
        t_ren = start + render_min(stack, s, A, A, tail=(tails == "hi" or last))
    film = (t_ren + LEVERS_REST(F)) / F
    return film, first_start

if __name__ == "__main__":
    for F in (4.2, 10.0):
        print(f"\n=== film {F} fm ===")
        for A in (3, 4, 8):
            r = render_min(BASE, F, A, A) / F
            print(f"A={A}: render-only {r:.2f}/fm, +idle/lane/asm {(render_min(BASE, F, A, A) + LEVERS_REST(F)) / F:.2f};"
                  f" no-D1 render {(render_min(NODE1, F, A, A) + LEVERS_REST(F)) / F:.2f}")
            for arm in ARMS:
                w, wp = whole(arm, F, A, 0.0)
                row = [f"  {arm:12s} whole {w:5.2f} (pre {wp:4.2f})"]
                for K in ((2, 4) if F < 5 else (2, 5, 10)):
                    for fx in (0.0, 0.5):
                        fi, avg, ip = independent(arm, F, A, K, fx)
                        pl, st1 = pipelined(arm, F, A, K, fx)
                        pl_lo, _ = pipelined(arm, F, A, K, fx, tails="lo")
                        row.append(f"K{K} f{fx}: ind {fi:5.2f} (pre {ip:4.2f}, seg-avg {avg:5.1f}) pipe {pl_lo:5.2f}-{pl:5.2f} st1 {st1:4.1f}m")
                print("\n    ".join(row))
