"""Beat consolidation v2: fewer, longer clips for projects that request 10 s renders (3B).

Offline, deterministic and pure: the input is never mutated, a merged beat is a barrier (a second pass is a no-op), and
every refusal carries a reason that is counted in the report (`beat_merge_report.json`).

Gate: `world_rules.beat_merge_v2` AND `world_rules.muse_request_10s`. The first key is NOT written at project creation
(generability of a merged clip is unproven until the 3C probe), a missing key means OFF.

Two merge forms, adjacent beats only, at most 3 members, business BEFORE the line only:

* silent chain: silent beats become one beat whose `action_summary` lists the actions in source order ("A. Then B.")
  and whose trim is the sum of the member trims (<= 9.5 s of the 10 s render);
* business + line: one or two silent beats followed by one dialogue beat. The merged beat is the line beat plus
  `pre_action` (the business, source order) and `pre_action_s` (its seconds). The compiler starts speech at
  0.5 + `pre_action_s`, puts the business into the pre-speech window, and sizes the line against the clip that is left,
  so `pre_action_s + 0.5 + est_speech_s + speech tail <= 10`.

The first member keeps its `beat_id` / `shot_id` / `order`; survivors are never renumbered. A merge is refused when the
compiler's own resolvers (chapter wardrobe windows, prop state windows, carried props) would resolve a later member
differently from the first one, so no wardrobe or prop state is lost with the removed ids.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import a1_fields, kf_staging
from .director_pass import CLOSE, size_class, tightness
from .screenplay_compiler import ScreenplayCompiler

KEY = "beat_merge_v2"
REPORT_NAME = "beat_merge_report.json"
SCHEMA_VERSION = 1
MAX_MEMBERS = 3
SILENT_CHAIN_MAX_S = 9.5          # the 10 s render keeps a 0.5 s tail
CLIP_S = ScreenplayCompiler.REQUEST_DURATION_S

_PEAK_KEYS = ("is_peak", "is_climax", "emotional_peak", "is_climax_closeup")
_STAGING_KEYS = ("staging", "staging_plan", "cutaway_type", "state_insert", "source_action", "listener_reaction")
_PROTECTED_ROLES = ("insert", "reaction", "cutaway", "peak", "climax")


def enabled(bible: Dict[str, Any]) -> bool:
    """`beat_merge_v2` is the JSON true (never a string such as "false") and the project requests 10 s clips (a missing key is OFF)."""
    rules = (bible or {}).get("world_rules") or {}
    return rules.get(KEY) is True and bool(rules.get(ScreenplayCompiler.REQUEST_10S_KEY))


def carry_flag(project_dir: Path, bible: Dict[str, Any]) -> None:
    """Keep an Owner-set `world_rules.beat_merge_v2: true` of the project's existing story_bible.json when preprod rebuilds
    the bible from the answers. The key is never written at creation; a missing key stays missing."""
    try:
        old = json.loads((Path(project_dir) / "story_bible.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(old, dict) and ((old.get("world_rules") or {}).get(KEY)) is True:
        bible.setdefault("world_rules", {})[KEY] = True


def _t(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def _nums(value: Any) -> List[int]:
    return [int(x) for x in re.findall(r"\d+", str(value or ""))]


class _Ctx:
    def __init__(self, bible: Dict[str, Any], frozen: Iterable[str], audio_mode: str, beats: List[Dict[str, Any]],
                 chunk_of: Optional[Dict[str, str]] = None):
        rules = bible.get("world_rules") or {}
        self.long_shots = bool(rules.get("long_shots"))
        self.audio_mode = audio_mode
        self.frozen = set(frozen or ())
        self.chunk_of = dict(chunk_of or {})   # beat_id -> pre-production chunk: a merged beat never spans two chunks
        self.chars = {c["id"]: c for c in bible.get("characters") or [] if isinstance(c, dict) and c.get("id")}
        self.ledger = [p for p in bible.get("props_ledger") or [] if isinstance(p, dict)]
        self.carried = kf_staging.CarriedProps(self.ledger, beats)
        # first beat number of every beat-keyed prop window: CarriedProps maps that number to a chapter through a
        # SURVIVING beat, so a removed beat that anchors a window would silently drop the carried state
        self.anchors = set()
        for p in self.ledger:
            for key in (p.get("state_tracking") or {}):
                if re.match(r"^(?:beat|b)[_\-\s]*\d+", str(key).strip(), re.I):
                    ns = _nums(key)
                    if ns:
                        self.anchors.add(ns[0])

    # ------------------------------------------------------------------ classification
    def protected(self, b: Dict[str, Any]) -> str:
        """Reason a beat may not join any group ('' = free)."""
        if not b.get("beat_id"):
            return "no_beat_id"
        if b.get("merged_from"):
            return "already_merged"
        if b["beat_id"] in self.frozen:
            return "frozen"
        if (b.get("director_pass") or {}).get("inserted"):
            return "director_pass_fill"
        if b.get("duration_s") is not None:
            return "authored_duration"
        if any(b.get(k) for k in _STAGING_KEYS):
            return "staging"
        if any(b.get(k) for k in _PEAK_KEYS) or _t(b.get("shot_role")).lower() in _PROTECTED_ROLES:
            return "peak_or_cutaway_role"
        size = size_class(b.get("framing"))
        if size in CLOSE:
            return "close_up"
        if size == "INSERT":
            return "insert"
        if b.get("transition_in"):
            return "transition_in"
        if b.get("is_flashback"):
            return "flashback"
        if self.audio_mode == "hybrid_narrated" and b.get("narration"):
            return "hybrid_narration"
        return ""

    @staticmethod
    def is_line(b: Dict[str, Any]) -> bool:
        return bool(_t(b.get("dialogue")))

    def is_business(self, b: Dict[str, Any]) -> bool:
        return not self.is_line(b) and not _t(b.get("speaker")) and not self.protected(b)

    def trim(self, b: Dict[str, Any]) -> float:
        """The seconds the compiler would keep of this silent beat (its own resolver, no second opinion)."""
        return float(ScreenplayCompiler.silent_clip_plan(b, self.long_shots, False, True)[1])

    # ------------------------------------------------------------------ shared guards
    def same_context(self, first: Dict[str, Any], other: Dict[str, Any]) -> str:
        for key in ("scene_id", "location", "chapter_id"):
            if not _t(first.get(key)) or _t(first.get(key)) != _t(other.get(key)):
                return f"different_{key}"
        if self.chunk_of.get(first.get("beat_id")) != self.chunk_of.get(other.get("beat_id")):
            return "different_chunk"
        for key in ("wardrobe_override", "prop_states", "prop_source_beat_id"):
            if (first.get(key) or None) != (other.get(key) or None):
                return f"different_{key}"
        return ""

    def _state(self, b: Dict[str, Any], chars: List[str]) -> Tuple[Any, ...]:
        chapter = b.get("chapter_id") or "CH01"
        key_id = b.get("prop_source_beat_id") or b["beat_id"]
        wardrobe = tuple(
            (c, ScreenplayCompiler._resolve_chapter_wardrobe(self.chars.get(c, {}), chapter, b["beat_id"]))
            for c in chars)
        notes, tag = ScreenplayCompiler._match_props(chapter, "", self.ledger, key_id)   # window state only, no text
        return wardrobe, notes, tag, tuple(self.carried.at(key_id, chapter))

    def state_reason(self, group: List[Dict[str, Any]]) -> str:
        """Resolved wardrobe / prop state of every later member must equal the first member's (the id that survives)."""
        chars = sorted({c for b in group for c in b.get("characters_present") or []})
        base = self._state(group[0], chars)
        for b in group[1:]:
            ns = _nums(b.get("prop_source_beat_id") or b["beat_id"])
            if ns and ns[0] in self.anchors:
                return "prop_window_anchor"
            state = self._state(b, chars)
            if state[0] != base[0]:
                return "wardrobe_differs"
            if state[1:] != base[1:]:
                return "prop_state_differs"
        return ""

    # ------------------------------------------------------------------ group rules
    def chain_step_reason(self, group: List[Dict[str, Any]], nxt: Dict[str, Any]) -> str:
        """Why `nxt` cannot extend the silent chain `group` ('' = it can)."""
        why = self.protected(nxt)
        if why:
            return f"protected:{why}"
        if _t(nxt.get("speaker")):
            return "speaker_without_line"
        if len(group) >= MAX_MEMBERS:
            return "over_3_beats"
        why = self.same_context(group[0], nxt)
        if why:
            return why
        first_chars, chars = set(group[0].get("characters_present") or []), set(nxt.get("characters_present") or [])
        if bool(first_chars) != bool(chars) or not chars <= first_chars or len(first_chars | chars) > 2:
            return "cast_differs"
        if sum(self.trim(b) for b in group + [nxt]) > SILENT_CHAIN_MAX_S:
            return "over_9.5s"
        return self.state_reason(group + [nxt])

    def business_line_reason(self, group: List[Dict[str, Any]]) -> str:
        """Why `group` (business members + one line) cannot be one clip ('' = it can)."""
        *business, line = group
        why = self.protected(line)
        if why:
            return f"protected:{why}"
        if not _t(line.get("speaker")):
            return "line_without_speaker"
        for b in business:
            why = self.same_context(group[0], b) or self.same_context(group[0], line)
            if why:
                return why
        line_chars = set(line.get("characters_present") or [])
        if len(line_chars) > 2:
            return "cast_over_2"
        for b in business:
            chars = set(b.get("characters_present") or [])
            if not chars or not chars <= line_chars:
                return "cast_not_in_line_shot"
        pre = sum(self.trim(b) for b in business)
        if pre > ScreenplayCompiler.PRE_ACTION_MAX_S:
            return "pre_action_over_6s"
        timing = ScreenplayCompiler.estimate_dialogue_timing(_t(line.get("dialogue")), CLIP_S - pre)
        if timing["status"] != "FITS":
            return "line_over_capacity"
        return self.state_reason(group)


# ---------------------------------------------------------------------------------------------------- combining

def _widest(group: List[Dict[str, Any]]) -> Dict[str, Any]:
    return min(group, key=lambda b: tightness(b.get("framing")))


def _union_fields(beat: Dict[str, Any], group: List[Dict[str, Any]]) -> None:
    for key in ("segment_ids", "sound_cues"):
        values = [v for b in group for v in b.get(key) or []]
        if values:
            beat[key] = list(dict.fromkeys(values))
    for key, choose in (("source_start_s", min), ("source_end_s", max)):
        values = [b[key] for b in group if isinstance(b.get(key), (int, float)) and not isinstance(b.get(key), bool)]
        if values:
            beat[key] = choose(values)
    refs = list(dict.fromkeys(b["source_reference"] for b in group if b.get("source_reference")))
    if refs:
        beat["source_reference"] = " | ".join(refs)
    narration = [b["narration"] for b in group if b.get("narration")]
    if narration:
        beat["narration"] = " ".join(narration)


def _widen(beat: Dict[str, Any], group: List[Dict[str, Any]]) -> None:
    wide = _widest(group)
    beat["framing"] = wide.get("framing")
    if wide.get("lens_mm") is not None:
        beat["lens_mm"] = wide["lens_mm"]


def _sentence(text: str) -> str:
    text = _t(text)
    return text if not text or text[-1] in ".!?" else text + "."


def _provenance(group: List[Dict[str, Any]], kind: str, **extra: Any) -> Dict[str, Any]:
    return {"kind": kind, "members": [b["beat_id"] for b in group], **extra}


def _combine_silent(group: List[Dict[str, Any]], trims: List[float]) -> Dict[str, Any]:
    beat = deepcopy(group[0])
    beat["merged_from"] = [b["beat_id"] for b in group]
    beat["action_summary"] = " Then ".join(_sentence(b.get("action_summary")) for b in group if _t(b.get("action_summary")))
    beat["duration_s"] = 10            # a long use of the 10 s clip; target_trim_duration_s is the kept window
    beat["target_trim_duration_s"] = round(sum(trims), 2)
    _widen(beat, group)
    _union_fields(beat, group)
    beat["beat_merge"] = _provenance(group, "silent_chain", trims_s=[round(t, 2) for t in trims])
    return beat


def _combine_business_line(group: List[Dict[str, Any]], trims: List[float]) -> Dict[str, Any]:
    *business, line = group
    first = group[0]
    beat = deepcopy(line)
    for key in ("beat_id", "shot_id", "order"):          # the first member keeps its ids
        if key in first:
            beat[key] = first[key]
    beat["merged_from"] = [b["beat_id"] for b in group]
    beat["pre_action"] = " Then ".join(_sentence(b.get("action_summary")) for b in business if _t(b.get("action_summary")))
    beat["pre_action_s"] = round(sum(trims), 2)
    # the first frame is the start of the business, not of the line
    if first.get("opening_state"):
        beat["opening_state"] = first["opening_state"]
    else:
        beat.pop("opening_state", None)
    beat.pop("duration_s", None)
    beat.pop("target_trim_duration_s", None)
    _widen(beat, group)
    _union_fields(beat, group)
    beat["beat_merge"] = _provenance(group, "business_line", pre_action_s=beat["pre_action_s"])
    return beat


# ---------------------------------------------------------------------------------------------------- the pass

def merge_beats(
    beats: List[Dict[str, Any]],
    bible: Dict[str, Any],
    *,
    frozen_beat_ids: Iterable[str] = (),
    audio_mode: str = "native_drama",
    force: bool = False,
    chunk_of: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Return (beats, report). The input is never mutated; with the gate off the beats come back unchanged."""
    report: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "enabled": bool(force or enabled(bible)),
        "beats_before": len(beats), "beats_after": len(beats),
        "beats_by_type_before": _types(beats), "beats_by_type_after": _types(beats),
        "merges_by_type": {"business_line": 0, "silent_chain": 0}, "merged": [], "refusals": {}, "refused": [],
    }
    if not report["enabled"]:
        return deepcopy(beats), report
    ctx = _Ctx(bible, frozen_beat_ids, audio_mode, beats, chunk_of)
    refusals: Counter = Counter()
    out: List[Dict[str, Any]] = []

    def refuse(a: Dict[str, Any], b: Dict[str, Any], reason: str) -> None:
        refusals[reason] += 1
        report["refused"].append({"beat_id": a.get("beat_id"), "with_beat_id": b.get("beat_id"), "reason": reason})

    def emit_chain(idx: List[int]) -> None:
        group = [beats[k] for k in idx]
        if not group:
            return
        if len(group) == 1:
            out.append(deepcopy(group[0]))
            return
        merged = _combine_silent(group, [ctx.trim(b) for b in group])
        if a1_fields.enabled(bible):   # a1_fields_v1: what is learned in any member happens in the merged clip
            a1_fields.union_knowledge(merged, group)
        out.append(merged)
        report["merges_by_type"]["silent_chain"] += len(group) - 1
        report["merged"].append({"beat_id": merged["beat_id"], "kind": "silent_chain", "merged_from": merged["merged_from"],
                                 "target_trim_duration_s": merged["target_trim_duration_s"]})

    n, i = len(beats), 0
    while i < n:
        first = beats[i]
        if ctx.is_line(first) or not ctx.is_business(first):
            out.append(deepcopy(first))
            i += 1
            continue
        chain = [i]
        while i + len(chain) < n:
            nxt = beats[i + len(chain)]
            if ctx.is_line(nxt):
                break
            why = ctx.chain_step_reason([beats[k] for k in chain], nxt)
            if why:
                refuse(beats[chain[-1]], nxt, why)
                break
            chain.append(i + len(chain))
        e = chain[-1] + 1
        line_at: Optional[Tuple[int, int]] = None
        if e < n and ctx.is_line(beats[e]):
            why = ""
            for t in range(min(len(chain), MAX_MEMBERS - 1), 0, -1):
                why = ctx.business_line_reason([beats[k] for k in chain[-t:]] + [beats[e]])
                if not why:
                    line_at = (t, e)
                    break
            if line_at is None:
                refuse(beats[chain[-1]], beats[e], why)
        if line_at:
            t, e = line_at
            emit_chain(chain[:-t])
            group = [beats[k] for k in chain[-t:]] + [beats[e]]
            merged = _combine_business_line(group, [ctx.trim(b) for b in group[:-1]])
            if a1_fields.enabled(bible):
                a1_fields.union_knowledge(merged, group)
            out.append(merged)
            report["merges_by_type"]["business_line"] += len(group) - 1
            report["merged"].append({"beat_id": merged["beat_id"], "kind": "business_line",
                                     "merged_from": merged["merged_from"], "pre_action_s": merged["pre_action_s"]})
            i = e + 1
        else:
            emit_chain(chain)
            i = e
    report["beats_after"] = len(out)
    report["beats_by_type_after"] = _types(out)
    report["refusals"] = dict(sorted(refusals.items()))
    return out, report


def _types(beats: List[Dict[str, Any]]) -> Dict[str, int]:
    def kind(b: Dict[str, Any]) -> str:
        if (b.get("beat_merge") or {}).get("kind"):
            return b["beat_merge"]["kind"]
        return "dialogue" if _t(b.get("dialogue")) else "silent"
    return dict(Counter(kind(b) for b in beats))


def reconcile_report(beats: List[Dict[str, Any]], previous: Any = None) -> Dict[str, Any]:
    """The merge report of an already merged list that is resumed as it is (stills or takes exist, nothing is re-cut):
    counts come from the beats' own `merged_from` evidence; `beats_before` / `refusals` are carried from a valid earlier
    report. Preflight needs a dict without an `error` key."""
    prev = previous if isinstance(previous, dict) and not previous.get("error") else {}
    by_type = {"business_line": 0, "silent_chain": 0}
    merged: List[Dict[str, Any]] = []
    for b in beats:
        members = b.get("merged_from")
        if not members:
            continue
        kind = (b.get("beat_merge") or {}).get("kind") or ("business_line" if b.get("pre_action_s") else "silent_chain")
        by_type[kind] = by_type.get(kind, 0) + max(0, len(members) - 1)
        merged.append({"beat_id": b.get("beat_id"), "kind": kind, "merged_from": list(members)})
    return {
        "schema_version": SCHEMA_VERSION, "enabled": True, "state": "resumed",
        "beats_before": prev.get("beats_before", len(beats) + sum(m for m in by_type.values())),
        "beats_after": len(beats),
        "beats_by_type_before": prev.get("beats_by_type_before", {}), "beats_by_type_after": _types(beats),
        "merges_by_type": by_type, "merged": merged,
        "refusals": prev.get("refusals", {}), "refused": prev.get("refused", []),
    }


def write_report(project_dir: Path, report: Dict[str, Any]) -> Path:
    path = Path(project_dir) / REPORT_NAME
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
