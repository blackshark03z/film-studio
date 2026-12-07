"""scene_grade_v1: one colour look per scene from ``color_mood``, with skin-tone protection (default OFF).

Flag off, `MasterAssembler._build_di_grade_vf` grades each shot on its own ``color_mood`` (three known keys; any other
text falls to the neutral look) and the grade hits the whole frame, skin included. With
``world_rules.scene_grade_v1: true``:

* the look is chosen per SCENE (`scene_color_key`): the majority mood of the scene's non-flashback shots, so two
  shots of one scene never grade apart; flashback shots keep ``warm_flashback``;
* free-text moods ("cold steel blue night", "golden hour", "sickly green") map to a look by keyword;
* the mood look (colour balance, contrast, saturation) is merged back over a soft skin mask, so faces keep the
  colour the take gave them while walls, clothes and sky take the scene look. The colour-match and exposure-floor
  steps still run on the whole frame first.

The mask is built with ffmpeg filters already in the toolchain (`geq` on a quarter-size copy, `gblur`,
`maskedmerge`): skin = a YCbCr box (Cb 77..127, Cr 133..173) with soft edges.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

FLAG = "scene_grade_v1"
NEUTRAL = "cinematic_neutral"

# name -> (rs, gs, bs, rm, gm, bm, rh, bh, contrast, sat); the two legacy keys keep their legacy numbers exactly.
LOOKS: Dict[str, Tuple[float, ...]] = {
    "warm_flashback": (0.04, 0.01, -0.05, 0.04, 0.02, -0.04, 0.03, -0.03, 0.98, 0.88),
    "cold_thriller": (-0.04, -0.01, 0.05, -0.02, 0.00, 0.03, -0.01, 0.02, 1.04, 0.93),
    "chiaroscuro_contrast": (-0.05, -0.01, 0.06, -0.03, 0.00, 0.03, 0.05, -0.05, 1.06, 0.92),
    "warm": (0.08, 0.03, -0.09, 0.08, 0.03, -0.08, 0.06, -0.06, 1.00, 1.00),
    "cold": (-0.09, -0.02, 0.10, -0.07, 0.00, 0.08, -0.05, 0.06, 1.06, 0.88),
    "green": (-0.05, 0.08, -0.03, -0.05, 0.07, -0.03, -0.03, 0.02, 1.04, 0.88),
    "desaturated": (0.00, 0.00, 0.00, 0.00, 0.00, 0.00, 0.01, -0.01, 1.06, 0.60),
    "noir_isolation": (-0.06, -0.02, 0.08, -0.04, -0.01, 0.05, 0.03, -0.03, 1.09, 0.86),
    "action_kinetic": (-0.04, -0.01, 0.05, -0.02, 0.00, 0.02, 0.04, -0.03, 1.08, 0.96),
}
_KEYWORDS: List[Tuple[str, Tuple[str, ...]]] = [   # first family that matches wins
    ("warm_flashback", ("warm_flashback", "flashback")),
    ("cold_thriller", ("cold_thriller",)),
    ("chiaroscuro_contrast", ("chiaroscuro_contrast", "chiaroscuro", "split_contrast")),
    ("noir_isolation", ("noir_isolation", "noir", "psychological_isolation")),
    ("action_kinetic", ("action_kinetic", "martial_arts", "kinetic_combat")),
    ("desaturated", ("desatur", "bleak", "drab", "muted", "washed", "faded", "grey", "gray")),
    ("green", ("green", "sickly", "toxic", "teal", "swamp", "fluorescent")),
    ("cold", ("cold", "cool", "blue", "steel", "icy", "winter", "moonlit", "moonlight", "night", "dusk")),
    ("warm", ("warm", "amber", "golden", "gold", "sunset", "sunrise", "candle", "firelight", "sepia", "nostalg")),
]
_FIELDS = ("rs", "gs", "bs", "rm", "gm", "bm", "rh", "bh", "contrast", "sat")


def enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = (bible or {}).get("world_rules")
    return isinstance(rules, dict) and rules.get(FLAG) is True   # only JSON true


def inferred_scene_ids(
    shots: Sequence[Mapping[str, Any]], on_error: Optional[Callable[[Exception], None]] = None
) -> Dict[int, Any]:
    """Read-only boundary keys, including shots without usable clips; never stamp the manifest.

    If inference fails, every shot becomes its own grade group (never merged) and ``on_error`` is told why.
    """
    try:
        from studio_face.scene_boundary import scene_ids

        return {id(shot): sid for shot, sid in zip(shots, scene_ids(shots))}
    except (ImportError, KeyError, TypeError, ValueError, AttributeError) as exc:
        if on_error is not None:
            on_error(exc)
        return {id(shot): ("shot", i) for i, shot in enumerate(shots)}


def look_name(mood: Optional[str]) -> Optional[str]:
    """Look family for a ``color_mood`` string; None = the neutral look (nothing to grade)."""
    low = re.sub(r"[\s\-]+", "_", str(mood or "").strip().lower())
    if not low or low == NEUTRAL:
        return None
    for name, words in _KEYWORDS:
        if any(w in low for w in words):
            return name
    return None


def look_for(mood: Optional[str]) -> Optional[Dict[str, float]]:
    name = look_name(mood)
    return None if name is None else dict(zip(_FIELDS, LOOKS[name]))


def scene_moods(
    shots: Iterable[Mapping[str, Any]], default_mood: str, key_fn: Callable[[Mapping[str, Any]], Any]
) -> Dict[Any, str]:
    """scene key -> the majority ``color_mood`` of its non-flashback shots (ties go to the earliest shot)."""
    votes: Dict[Any, Counter] = {}
    first_seen: Dict[Any, Dict[str, int]] = {}
    representatives: Dict[Any, Dict[str, str]] = {}
    for i, s in enumerate(shots):
        if s.get("is_flashback"):
            continue
        k = key_fn(s)
        mood = str(s.get("color_mood") or default_mood or NEUTRAL)
        family = look_name(mood) or NEUTRAL
        votes.setdefault(k, Counter())[family] += 1
        first_seen.setdefault(k, {}).setdefault(family, i)
        representatives.setdefault(k, {}).setdefault(family, mood)
    return {
        k: representatives[k][max(c, key=lambda m: (c[m], -first_seen[k][m]))] for k, c in votes.items()
    }


# ---- skin protection graph -------------------------------------------------------------------------------------

_CB = "(128-0.168736*r(X,Y)-0.331264*g(X,Y)+0.5*b(X,Y))"
_CR = "(128+0.5*r(X,Y)-0.418688*g(X,Y)-0.081312*b(X,Y))"
_YL = "(0.299*r(X,Y)+0.587*g(X,Y)+0.114*b(X,Y))"
SKIN_MASK_EXPR = (
    f"255*clip(({_CB}-73)/6,0,1)*clip((131-{_CB})/6,0,1)"
    f"*clip(({_CR}-129)/6,0,1)*clip((177-{_CR})/6,0,1)*clip(({_YL}-14)/18,0,1)"
)


def look_filter(look: Mapping[str, float]) -> str:
    """The mood look as plain ffmpeg filters (contrast/saturation + colour balance)."""
    return (
        f"eq=contrast={look['contrast']:.3f}:saturation={look['sat']:.3f},"
        f"colorbalance=rs={look['rs']:.3f}:gs={look['gs']:.3f}:bs={look['bs']:.3f}:"
        f"rm={look['rm']:.4f}:gm={look['gm']:.4f}:bm={look['bm']:.4f}:"
        f"rh={look['rh']:.3f}:bh={look['bh']:.3f}"
    )


def skin_protected_tail(pre_parts: Sequence[str], look: Mapping[str, float], post_parts: Sequence[str]) -> str:
    """Filter tail: ``pre_parts`` (colour match + exposure, whole frame) -> mood look on the non-skin part of the
    frame, original skin merged back -> ``post_parts`` (sharpen, grain, fps, fades).

    Contains a labelled sub-graph (`;`), so it must be the LAST thing of the chain that gets the `[v0]` label."""
    look_vf = look_filter(look)
    head = ",".join([*pre_parts, "split=2[sg_a][sg_b]"])
    return (
        f"{head};"
        f"[sg_a]{look_vf},format=gbrp[sg_g];"
        f"[sg_b]format=gbrp,split=2[sg_o][sg_m0];"
        f"[sg_m0]scale=iw/6:ih/6,geq=r='{SKIN_MASK_EXPR}':g='{SKIN_MASK_EXPR}':b='{SKIN_MASK_EXPR}',"
        f"scale=iw*6:ih*6:flags=bicubic,gblur=sigma=6[sg_m];"
        f"[sg_g][sg_o][sg_m]maskedmerge,format=yuv420p,"
        + ",".join(post_parts)
    )
