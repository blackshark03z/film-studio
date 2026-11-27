"""Opt-in preprod guard (``world_rules.set_facts_guard_v1``): the location facts that feed a still's "Layout:" line
describe the place and never name a character (a named clause makes the still draw strangers or a second copy)."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping

from . import still_scope

FLAG = "set_facts_guard_v1"
CODE = "SET_FACT_NAMES_CHARACTER"
OP = "location_facts"
# ``locations[]`` keys that become the Layout line: set_facts (master / side plates), reverse_facts (reverse plate)
FIELDS = ("set_facts", "reverse_facts")
# Words of a role name ("The Referee", "Man from the Bank") that name nobody on their own.
_NOT_A_NAME = frozenset(("the", "and", "for", "from", "with"))

# The bible task's set_facts rule, flag off / flag on.
RULE_OFF = "(who stands where, fixed objects)"
RULE_ON = ("(fixed objects only; never a character's name or alias in them: people are staged by the beats, not by "
           "the set)")


def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def named_in(fact: str, bible: Mapping[str, Any]) -> List[str]:
    """The characters ("CHAR_ID (Name)") a fact names, clause by clause as ``still_scope.layout`` reads it."""
    named = still_scope.person_matcher(bible)
    if named is None:
        return []
    said: set = set()
    for clause in str(fact).split(";"):
        said |= named(clause)
    said -= _NOT_A_NAME
    return [f"{c.get('id')} ({c.get('name')})" for c in bible.get("characters") or []
            if said & still_scope.name_words(still_scope.full_names(c))]


def offending(bible: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """One row per location fact that names a character."""
    out: List[Dict[str, Any]] = []
    for loc in bible.get("locations") or []:
        if not isinstance(loc, Mapping):
            continue
        for field in FIELDS:
            facts = loc.get(field) or []
            for index, fact in enumerate([facts] if isinstance(facts, str) else facts):
                who = named_in(fact, bible) if fact else []
                if who:
                    out.append({"location_id": loc.get("id"), "field": field, "index": index, "fact": str(fact),
                                "characters": who})
    return out


def ref(row: Mapping[str, Any]) -> str:
    return f"{row['location_id']}.{row['field']}[{row['index']}]"


def message(row: Mapping[str, Any]) -> str:
    return (f"story_bible.json locations {row['location_id']} {row['field']}[{row['index']}] names "
            f"{', '.join(row['characters'])}: \"{row['fact']}\". This text becomes the still's \"Layout:\" line and "
            f"describes the place only: rewrite it without any character (patch op `{OP}`, or fix the bible and re-run "
            "`preprod finish`)")


TASK = """\
## Location facts that name a character ({code})
set_facts / reverse_facts describe the place only (fixed objects, screen sides), never a character's name or alias.
Rewrite each offending list with this op: give the WHOLE new list, keep every fixed object and screen side, and drop
only the person (who stands where in a scene belongs in `scene_blocking`).
{{"op": "{op}", "location_id": "LOC_X", "field": "set_facts", "facts": ["...", "..."]}}
Current lists:
"""


def task_lines(bible: Mapping[str, Any]) -> List[str]:
    """The director task's section for the offending lists ([] when none)."""
    rows = offending(bible)
    if not rows:
        return []
    locs = {loc.get("id"): loc for loc in bible.get("locations") or [] if isinstance(loc, Mapping)}
    lists = dict.fromkeys((r["location_id"], r["field"]) for r in rows)
    return [TASK.format(code=CODE, op=OP).rstrip("\n"),
            *[f"- {lid} {field} = {json.dumps(locs[lid].get(field), ensure_ascii=False)}" for lid, field in lists]]
