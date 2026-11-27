"""WP-MF item 2: preprod data the gates read, carried from the beat / bible onto each compiled shot.

Only with ``world_rules.model_first_preprod_v1`` (JSON true); with the flag off the compiler adds nothing (the manifest
stays byte-identical). Keys a shot gets (each only when it has a value):

* ``must_show``: ``[{"index", "what", "roles"}]`` - the bible must_show rows this shot plants (``plant_beat``), pays off
  (``payoff_beat``) or carries (``carrier_shot`` = this shot id).
* ``enters`` / ``exits``: character ids from the beat's ``blocking`` (who walks in / out during this beat).
* ``prop_holder``: ``{prop_id: {"in": holder, "out": holder}}`` from the resolved causal state (prop_holder_v1), so a
  shot names who holds each tracked prop when it opens and when it ends.
* ``addressee`` / ``listener_anchor``: the beat's addressee id and the resolved listener anchor
  (``{mode, side, character}``) of a dialogue beat.

Pure data: no prompt text changes here.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

FLAG = "model_first_preprod_v1"


def enabled(bible: Mapping[str, Any]) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _must_show(bible: Mapping[str, Any], beat_id: str, shot_id: str) -> List[Dict[str, Any]]:
    out = []
    for i, row in enumerate(bible.get("must_show") or []):
        if not isinstance(row, Mapping):
            continue
        roles = [r for r, hit in (("plant", row.get("plant_beat") == beat_id),
                                  ("payoff", row.get("payoff_beat") == beat_id),
                                  ("carrier", row.get("carrier_shot") == shot_id)) if hit]
        if roles:
            out.append({"index": i, "what": str(row.get("what") or ""), "roles": roles})
    return out


def _holders(bible: Mapping[str, Any], cs: Optional[Mapping[str, Any]]) -> Dict[str, Dict[str, str]]:
    if not cs:
        return {}
    try:
        from . import causal_state as _causal
    except ImportError:  # pragma: no cover - legacy flat import path
        from core import causal_state as _causal
    if not _causal.prop_holder_enabled(bible):
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for p in bible.get("props_ledger") or []:
        if not (isinstance(p, Mapping) and p.get("id")):
            continue
        key = _causal.holder_state_key(str(p["id"]))
        h_in = _causal.holder_value((cs.get("state_in") or {}).get(key))
        h_out = _causal.holder_value((cs.get("state_out") or {}).get(key))
        if h_in or h_out:
            out[str(p["id"])] = {"in": h_in, "out": h_out}
    return out


def _listener(beat: Mapping[str, Any]) -> Dict[str, Any]:
    if not beat.get("dialogue"):
        return {}
    try:
        from . import director_pass as _dp
    except ImportError:  # pragma: no cover - legacy flat import path
        from core import director_pass as _dp
    return dict(_dp._listener_anchor(dict(beat)))


def shot_fields(bible: Mapping[str, Any], beat: Mapping[str, Any], beat_id: str, shot_id: str,
                cs: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The carried keys of one shot (empty dict = nothing to add)."""
    out: Dict[str, Any] = {}
    ms = _must_show(bible, beat_id, shot_id)
    if ms:
        out["must_show"] = ms
    blk = beat.get("blocking") if isinstance(beat.get("blocking"), Mapping) else {}
    for k in ("enters", "exits"):
        ids = [str(c) for c in blk.get(k) or [] if c]
        if ids:
            out[k] = ids
    holders = _holders(bible, cs)
    if holders:
        out["prop_holder"] = holders
    if isinstance(beat.get("addressee"), str) and beat["addressee"]:
        out["addressee"] = beat["addressee"]
    anchor = _listener(beat)
    if anchor:
        out["listener_anchor"] = anchor
    return out
