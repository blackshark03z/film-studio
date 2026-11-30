"""WP SO5 takes policy (story_bible ``world_rules.takes_policy_v1``) and SO5b wave mixing (``wave_mix_v1``).

Pure functions: no I/O, no state. The lane autopilot calls them from one branch of ``Ctx.build`` that runs only when
``takes_policy_v1`` is the JSON literal ``true``; OFF = the autopilot does exactly what it did before (flag-OFF golden,
``tests/fixtures/so5_flag_off_golden.json``). Design: ``docs/production/WP_SO5_TAKES_POLICY.md``.

Takes per attempt (flag ON; replaces ``variants`` / ``retry_variants`` / the manifest ``takes`` for video sends):

    RED      0   never sent (the rating gate restages it; build drops it defensively)
    dialogue >= 2 (any level but RED: the second take is the dialogue shot's safety net)
    UNKNOWN  3
    AMBER    1   (a per-run take choice, OWNER_POLICY "the agent picks"; the written section 2 default is unchanged)
    GREEN    1
    unrated  1   (only reaches build under ``allow_unrated``)
    redo     >= 2 for a rejected GREEN / UNKNOWN / unrated shot (today's retry twin); an AMBER redo stays at 1

Extra takes (every take after the first) cost a send and a ``variant_daily_cap`` slot. When the room is short they are
kept in this order and the rest dropped: dialogue 2nd take, UNKNOWN 2nd take, redo 2nd take, any 3rd take. A twin is
never an attempt (``max_attempts_per_shot`` counts take 1 only), so the per-shot cap is never exceeded by a twin.

Wave mixing (flag ON and ``wave_mix_v1`` true): the video ids of one build go out in W waves, each with its own
physical ``--take-index`` 1..W and one shot version for all of them; a shot with n takes sits in n distinct waves
(its logical takes 1..n in wave order), single-take shots fill the rest. Two takes of one shot never share a wave
(a wave holds each id at most once)."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

FLAG = "takes_policy_v1"
MIX_FLAG = "wave_mix_v1"

BASE_TAKES = {"GREEN": 1, "AMBER": 1, "UNKNOWN": 3}

# keep-order of extra takes (lower rank survives a short budget first)
RANK_DIALOGUE, RANK_UNKNOWN, RANK_REDO, RANK_THIRD = 0, 1, 2, 3


def _rules(bible: Any) -> Mapping[str, Any]:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return rules if isinstance(rules, Mapping) else {}


def enabled(bible: Any) -> bool:
    """``world_rules.takes_policy_v1`` is the JSON literal ``true`` (a string, 1 or anything else is OFF)."""
    return _rules(bible).get(FLAG) is True


def mix_enabled(bible: Any) -> bool:
    """SO5b: ``wave_mix_v1`` is ``true`` AND the takes policy is on (the sub-flag alone is OFF)."""
    return enabled(bible) and _rules(bible).get(MIX_FLAG) is True


def wanted(level: str, dialogue: bool, redo: bool) -> int:
    """Takes this attempt asks for (before the budget). ``level`` is the shot's current generability level ("" =
    unrated)."""
    level = str(level or "").upper()
    if level == "RED":
        return 0
    n = BASE_TAKES.get(level, 1)
    if dialogue:
        n = max(n, 2)
    if redo and level != "AMBER":
        n = max(n, 2)
    return n


def allocate(want: Sequence[Tuple[str, int, str, bool]], room: int) -> Tuple[Dict[str, int], List[Dict[str, Any]]]:
    """Grant takes within ``room`` extra slots. ``want``: (shot, wanted takes >= 1, level, dialogue) in pick order.
    Returns ({shot: takes}, [dropped extra take rows]). Every shot keeps its first take."""
    extras: List[Tuple[int, int, int, str]] = []
    for idx, (sid, n, level, dialogue) in enumerate(want):
        for t in range(2, int(n) + 1):
            if t == 2 and dialogue:
                rank = RANK_DIALOGUE
            elif t == 2 and str(level).upper() == "UNKNOWN":
                rank = RANK_UNKNOWN
            elif t == 2:
                rank = RANK_REDO
            else:
                rank = RANK_THIRD
            extras.append((rank, idx, t, sid))
    extras.sort()
    keep = extras[:max(0, int(room))]
    out = {sid: 1 for sid, _n, _l, _d in want}
    for _rank, _idx, _t, sid in sorted(keep, key=lambda e: (e[1], e[2])):
        out[sid] += 1   # take 2 of a shot always ranks before its take 3, so the granted takes are 2..k
    dropped = [{"shot": sid, "take": t, "rank": rank} for rank, _idx, t, sid in extras[len(keep):]]
    return out, dropped


def chunk_multi(multi: Sequence[str], takes: Mapping[str, int], size: int) -> List[List[Tuple[str, ...]]]:
    """Non-mixed layout: the multi-take shots (most takes first, pick order kept) in chunks of ``size``; each chunk is
    sent as one wave per take t = 1..max, holding the chunk's shots with at least t takes. Returns, per chunk, the
    wave id lists by take."""
    order = sorted(multi, key=lambda s: -int(takes[s]))
    out: List[List[Tuple[str, ...]]] = []
    for o in range(0, len(order), size):
        chunk = order[o:o + size]
        top = max(int(takes[s]) for s in chunk)
        out.append([tuple(s for s in chunk if int(takes[s]) >= t) for t in range(1, top + 1)])
    return out


def mixed_wave_count(takes: Mapping[str, int], size: int, free: Optional[int] = None) -> int:
    """Waves for a mixed layout: enough for the renders at ``size`` per wave and for the most takes of one shot; with
    ``free`` accounts (pull mode) up to one wave per free account, never more waves than renders."""
    renders = sum(int(n) for n in takes.values())
    if not renders:
        return 0
    w = max(max(int(n) for n in takes.values()), math.ceil(renders / size))
    if free is not None:
        w = max(w, min(renders, int(free)))
    return w


def pack_mixed(order: Sequence[str], takes: Mapping[str, int], n_waves: int, size: int) -> List[Dict[str, int]]:
    """Mixed layout over ``n_waves`` waves: [{shot: logical take}] per wave (wave index i = physical take i + 1).

    Multi-take shots go first (most takes first), each take into a distinct least-loaded wave, then single-take shots
    into the least-loaded wave (ties: lower index). The loads stay within one of each other, so no wave holds more
    than ceil(renders / n_waves) <= ``size`` items. Inside a wave the ids keep pick order."""
    if n_waves <= 0:
        return []
    top = max((int(takes[s]) for s in order), default=0)
    renders = sum(int(takes[s]) for s in order)
    if top > n_waves or renders > n_waves * size:
        raise ValueError(f"cannot pack {renders} renders (max {top} takes of one shot) into {n_waves} waves of {size}")
    pos = {s: i for i, s in enumerate(order)}
    loads = [0] * n_waves
    waves: List[Dict[str, int]] = [{} for _ in range(n_waves)]
    multi = sorted((s for s in order if int(takes[s]) > 1), key=lambda s: (-int(takes[s]), pos[s]))
    for sid in multi:
        picks = sorted(sorted(range(n_waves), key=lambda j: (loads[j], j))[:int(takes[sid])])
        for t, j in enumerate(picks, start=1):
            waves[j][sid] = t
            loads[j] += 1
    for sid in order:
        if int(takes[sid]) > 1:
            continue
        j = min(range(n_waves), key=lambda k: (loads[k], k))
        waves[j][sid] = 1
        loads[j] += 1
    return [{s: w[s] for s in sorted(w, key=lambda s: pos[s])} for w in waves]


def mean_k(sizes: Sequence[int]) -> float:
    return round(sum(sizes) / len(sizes), 2) if sizes else 0.0
