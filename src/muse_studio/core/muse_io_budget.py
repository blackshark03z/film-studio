"""Content budget per shot type (``world_rules.muse_io_v1``; default OFF, only JSON ``true``).

docs/production/MUSE_IO_STUDY.md: Muse always returns 10 s, and each shot type keeps a usable window of a measured
length. The director MODEL plans each shot's content to its type's budget (and merges adjacent beats when one shot of
that type can carry them); code only measures the numbers below and reports them (Owner rule 2026-11-28: model
judges, code measures / validates / schedules). Nothing here edits a beat.

- ``task_lines``: the budget table + rules appended to the pre-production director task.
- ``review_rows``: WARN findings with numbers only:
  - MUSE_IO_WORDS_OVER: a dialogue line has more words than its shot type holds;
  - MUSE_IO_MERGE_ROOM: a run of adjacent silent beats of one chapter, location and shot type, each planned at the
    short silent trim, would fit in one shot of that type.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

FLAG = "muse_io_v1"
OVERRIDE_KEY = "muse_io_budgets"   # optional world_rules override: {"<mode>:<class>": {"hold_s": .., ...}}
WORDS_OVER = "MUSE_IO_WORDS_OVER"
MERGE_ROOM = "MUSE_IO_MERGE_ROOM"
CODES = (WORDS_OVER, MERGE_ROOM)
SHORT_SILENT_S = 3.5               # ScreenplayCompiler.SHORT_SILENT_TRIM_S: what one silent beat is planned at today
MAX_MERGE = 3                      # beat_merge.MAX_MEMBERS: never suggest more than three beats in one shot

# Measured usable seconds per generation (MUSE_IO_STUDY.md section 4): the probe wave's model-review windows (first
# take per shot, n = 6 per type) with the ap1/s2/s3 long-shot curve (425 takes) as prior where the wave has no data.
# hold_s = the window a shot of that type keeps usable; max_actions = ordered principal actions per shot (Muse
# finishes one simple action in ~2-3 s whatever the timeline says, then holds; 2 for the stable types is provisional,
# untested); max_words = dialogue words whose whole line (~2.4 words/s from 0.5 s) ends inside hold_s.
BUDGETS: Dict[str, Dict[str, float]] = {
    "silent:wide": {"hold_s": 8.0, "max_actions": 2},
    "silent:two": {"hold_s": 8.0, "max_actions": 2},
    "silent:mcu": {"hold_s": 6.5, "max_actions": 1},
    "silent:ms": {"hold_s": 4.0, "max_actions": 1},
    "silent:insert": {"hold_s": 8.0, "max_actions": 1},
    "silent:ots": {"hold_s": 4.0, "max_actions": 1},
    "dialogue:mcu": {"hold_s": 6.5, "max_words": 14},
    "dialogue:ms": {"hold_s": 8.5, "max_words": 19},
    "dialogue:two": {"hold_s": 7.5, "max_words": 16},
    "dialogue:ots": {"hold_s": 4.5, "max_words": 9},
    "dialogue:wide": {"hold_s": 6.0, "max_words": 12},
    "dialogue:insert": {"hold_s": 6.0, "max_words": 12},
}


_CLASS_BY_FRAMING = {
    "wide establishing shot": "wide", "wide shot": "wide", "medium wide shot": "wide",
    "medium shot": "ms", "medium two-shot": "two",
    "medium close-up": "mcu", "close-up": "mcu", "extreme close-up": "mcu",
    "medium close-up over-the-shoulder": "ots", "insert": "insert",
}


def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def budgets(bible: Mapping[str, Any]) -> Dict[str, Dict[str, float]]:
    out = {k: dict(v) for k, v in BUDGETS.items()}
    over = (bible.get("world_rules") or {}).get(OVERRIDE_KEY) if isinstance(bible, Mapping) else None
    if isinstance(over, Mapping):
        for k, v in over.items():
            if k in out and isinstance(v, Mapping):
                out[k].update({f: float(x) for f, x in v.items() if isinstance(x, (int, float))
                               and not isinstance(x, bool) and f in out[k]})
    return out


def _words(text: Any) -> int:
    return len(re.findall(r"[^\W_]+(?:'[^\W_]+)*", text if isinstance(text, str) else ""))


def shot_class(beat: Mapping[str, Any]) -> Optional[str]:
    """``<mode>:<class>`` of a beat (dialogue when it carries a line), None for a framing with no budget."""
    cls = _CLASS_BY_FRAMING.get(str(beat.get("framing") or "").strip().lower())
    if cls is None:
        return None
    return ("dialogue:" if _words(beat.get("dialogue")) else "silent:") + cls


def _fmt(key: str, b: Mapping[str, float]) -> str:
    extra = (f"up to {int(b['max_words'])} words" if "max_words" in b
             else f"up to {int(b['max_actions'])} ordered action(s)")
    return f"- {key}: usable {b['hold_s']:g} s per generation; {extra}"


DIRECTOR_RULES = """\
Plan each shot's content to its shot type's budget above (Muse renders 10 s; only the usable window reaches the film):
- a silent shot carries up to the type's ordered actions, spread over its usable seconds; a dialogue shot carries up
  to the type's words. More content than that loses the whole take: `split` the beat instead.
- MUSE_IO_MERGE_ROOM: adjacent silent beats of one chapter and location that together fit one shot of that type should
  be one shot: `merge` them (the merged `action_summary` lists the actions in story order) unless the cut itself
  carries meaning (a reveal, a reaction, a change of place); then `waive` the finding with that reason.
- MUSE_IO_WORDS_OVER: the line is longer than the type holds: reframe to a type that holds it (`set` framing), or
  `split` the beat at a sentence boundary. Never change the words."""


def task_lines(bible: Mapping[str, Any]) -> List[str]:
    b = budgets(bible)
    return ["## muse_io_v1: content budget per shot type", ""] + [_fmt(k, v) for k, v in b.items()] \
        + ["", DIRECTOR_RULES]


def _row(code: str, beat_id: Any, text: str, ref: str) -> Dict[str, Any]:
    return {"class": code, "severity": "WARN", "beat_id": beat_id, "text": text, "ref": ref}


def review_rows(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """All muse_io_v1 review rows (empty with the flag off): ``{class, severity, beat_id, text, ref}``."""
    if not enabled(bible):
        return []
    b = budgets(bible)
    rows: List[Dict[str, Any]] = []
    for beat in beats:
        key = shot_class(beat)
        if key and key.startswith("dialogue:"):
            n, cap = _words(beat.get("dialogue")), int(b[key]["max_words"])
            if n > cap:
                rows.append(_row(WORDS_OVER, beat.get("beat_id"),
                                 f"{n} words > {cap} that {key} holds ({b[key]['hold_s']:g} s usable)", key))
    run: List[Mapping[str, Any]] = []

    def flush() -> None:
        if len(run) >= 2:
            key = shot_class(run[0])
            fit = min(MAX_MERGE, int(b[key]["hold_s"] // SHORT_SILENT_S))
            if fit >= 2:
                ids = [r.get("beat_id") for r in run]
                rows.append(_row(MERGE_ROOM, ids[0],
                                 f"{len(ids)} adjacent silent {key} beats {ids} planned at {SHORT_SILENT_S:g} s each; "
                                 f"one {key} shot holds {b[key]['hold_s']:g} s (up to {fit} beats)", key))

    def same(a: Mapping[str, Any], c: Mapping[str, Any]) -> bool:
        return all(a.get(k) == c.get(k) for k in ("chapter_id", "location")) and shot_class(a) == shot_class(c)

    for beat in beats:
        key = shot_class(beat)
        if key and key.startswith("silent:") and (not run or same(run[-1], beat)):
            run.append(beat)
            continue
        flush()
        run = [beat] if key and key.startswith("silent:") else []
    flush()
    return rows
