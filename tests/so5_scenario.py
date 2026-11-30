"""WP SO5 (takes_policy_v1 / wave_mix_v1): shared scenarios for the flag-OFF golden and the G-TAKES tests.

Fakes only (the World / PullWorld / SO1World round runners): no Muse, no model, no account, no send."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from so1_scenario import _norm  # noqa: E402
from test_s1_autopilot import World  # noqa: E402
from test_wp1_scheduler import PullWorld  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "so5_flag_off_golden.json"

SEVEN = ("V1", "V2", "V3", "V4", "V5", "V6", "V7")
# shot -> (level, takes, dialogue): GREEN, AMBER, UNKNOWN, GREEN dialogue (takes 2), GREEN redo, AMBER redo, GREEN
RATINGS: Dict[str, Any] = {
    "V1": ("GREEN", 1, ""), "V2": ("AMBER", 2, ""), "V3": ("UNKNOWN", 3, ""), "V4": ("GREEN", 2, "Ra day."),
    "V5": ("GREEN", 1, ""), "V6": ("AMBER", 2, ""), "V7": ("GREEN", 1, ""),
}
REJECT_ONCE = ("V5", "V6")


def rate(w: World, ratings: Dict[str, Any]) -> None:
    p = w.muse / "shots_manifest.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    for s in doc["shots"]:
        r = ratings.get(s["shot_id"])
        if r:
            level, takes, line = r
            s["generability"] = {"level": level, "reason": "test", "takes": takes}
            if line:
                s["dialogue"] = line
                s["speaker"] = "C1"
    p.write_text(json.dumps(doc), encoding="utf-8")


def rules(w: World, flags: Dict[str, Any]) -> None:
    """Merge `flags` into the story bible's world_rules (creating the bible when there is none)."""
    p = w.muse / "story_bible.json"
    bible = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    bible["world_rules"] = {**(bible.get("world_rules") or {}), **flags}
    p.write_text(json.dumps(bible), encoding="utf-8")


def _script(w: World) -> World:
    for v in REJECT_ONCE:
        if v in w.video:
            w.video_script[v] = [("QC_REJECT", ["DEFECT_HARD_CUT"]), "PASS"]
    return w


def _feed(tmp: Path, **kw: Any) -> World:
    return World(tmp, stills=(), video=SEVEN, needs={}, wave_size=3, **kw)


def _pull(tmp: Path, **kw: Any) -> World:
    return PullWorld(tmp, stills=(), video=SEVEN, needs={}, wave_size=3, **kw)


def _handoff(tmp: Path, mp: pytest.MonkeyPatch, **kw: Any) -> World:
    from test_so1_inrun_handoff import HWorld   # the hand-off CLI in process + the spec pin check
    return HWorld(tmp, mp, stills=("S1", "S2", "S3", "S4"), video=("V1", "V2", "V3", "V4"), streaming=True,
                  variants=True, flags={"inrun_handoff_v1": True}, **kw)


# name -> (factory(tmp, monkeypatch), base world_rules)
SCENARIOS: Dict[str, Any] = {
    "feed_variants": (lambda t, mp: _feed(t, variants=True), {}),
    "feed_plain": (lambda t, mp: _feed(t), {}),
    "pull_retry": (lambda t, mp: _pull(t), {}),
    "pull_variants": (lambda t, mp: _pull(t, variants=True), {}),
    "ws_spec": (lambda t, mp: _pull(t), {"wave_scheduler_v1": True, "spec_takes_v1": True}),
    "budget_tight": (lambda t, mp: _feed(t, variants=True, max_sends=9), {}),
    "handoff_variants": (lambda t, mp: _handoff(t, mp), {}),
    "handoff_pull": (lambda t, mp: _handoff(t, mp, pull=True), {}),
}

# flag states that must all be OFF (the golden is captured with none of them)
OFF_FLAGS: List[Dict[str, Any]] = [
    {},
    {"takes_policy_v1": False},
    {"takes_policy_v1": "true"},
    {"takes_policy_v1": 1},
    {"wave_mix_v1": True},                                   # the sub-flag alone is OFF
    {"takes_policy_v1": "yes", "wave_mix_v1": True},
]


def make(name: str, tmp: Path, mp: pytest.MonkeyPatch, flags: Optional[Dict[str, Any]] = None) -> World:
    factory, base = SCENARIOS[name]
    w = _script(factory(tmp, mp))
    rate(w, RATINGS)
    rules(w, {**base, **(flags or {})})
    return w


def capture(w: World, out: Any) -> Dict[str, Any]:
    """Waves sent (ids + spec args), the autopilot state (wmeta, attempts, sends) and the outcome, tmp-normalised.
    The story bible's own world_rules are left out (they carry the flag under test)."""
    return _norm({"out": out, "state": w.state(), "rounds": w.rounds,
                  "sent": [x["wave"] for x in w.sent]}, w.tmp)


def run(name: str, tmp: Path, flags: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("AFP_AUTOPILOT_NO_PROBE_CHECK", "1")
        mp.setenv("AFP_MIN_FREE_GB", "1")
        w = make(name, tmp, mp, flags)
        out, code = w.go()
        return capture(w, {"out": out, "code": code})


def write_golden(tmp: Path) -> None:
    doc = {name: run(name, tmp / name) for name in SCENARIOS}
    GOLDEN.write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":   # python tests/so5_scenario.py --write-golden <tmpdir>  (at the commit BEFORE the change)
    if len(sys.argv) == 3 and sys.argv[1] == "--write-golden":
        write_golden(Path(sys.argv[2]))
        print(f"wrote {GOLDEN}")
    else:
        raise SystemExit("usage: so5_scenario.py --write-golden <tmpdir>")
