"""WP SO1 test scenario: a World film with shot design on (characters, planned openings) for the in-run hand-off tests
and the flag-OFF golden (tests/fixtures/so1_flag_off_golden.json). Fakes only: no Muse, no model, no account."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_s1_autopilot import World  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "so1_flag_off_golden.json"


def planned_prompt(sid: str) -> str:
    return (f"Wide shot of the farm yard for {sid}. Opening state: the farmer stands by the gate, planned. "
            f"One continuous action: the farmer walks to the well. [0-5s] he lifts the bucket.")


class SO1World(World):
    """World + story bible + compiled prompts with a planned opening; optional pull-mode round runner."""

    def __init__(self, tmp: Path, *, flags: Optional[Dict[str, Any]] = None, pull: bool = False, **kw: Any) -> None:
        super().__init__(tmp, **kw)
        rules = {"shot_design_v1": True, **(flags or {})}
        (self.muse / "story_bible.json").write_text(json.dumps({
            "world_rules": rules,
            "characters": [{"id": "C1", "name": "Farmer", "age": 50, "gender": "male"}]}), encoding="utf-8")
        doc = json.loads((self.muse / "shots_manifest.json").read_text(encoding="utf-8"))
        for s in doc["shots"]:
            s["compiled_prompt"] = planned_prompt(s["shot_id"])
            s["characters_present"] = ["C1"]
            s["shot_design"] = {"version": "shot_design/1", "opening_source": "planned"}
        (self.muse / "shots_manifest.json").write_text(json.dumps({"shots": doc["shots"]}, indent=2), encoding="utf-8")
        self.pull = pull
        self.handoff_calls: List[List[str]] = []

    def run_round_pull(self, plan_path, feed=None, pull=None):
        """Like World.run_round, but after each feed the runner asks ``pull`` for follow-ups (pull mode)."""
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        queue = list(plan["waves"])
        self.rounds.append([w["wave_id"] for w in queue])
        rows: Dict[str, Any] = {}
        stop = self.stop_reason
        while not stop:
            if not queue and pull is not None:
                new, pstop = pull(["A"])
                queue.extend({"wave_id": w.wave_id, "kind": w.kind, "ids": w.ids, "spec_args": w.spec_args}
                             for w in new)
                stop = stop or pstop
                if not new:
                    break
                continue
            if not queue:
                break
            wd = queue.pop(0)
            row = self.exec_wave(wd)
            rows[wd["wave_id"]] = row
            if feed is not None:
                new, fstop = feed(SimpleNamespace(wave_id=wd["wave_id"], account="A"), "DONE",
                                  {k: v for k, v in row.items() if k != "state"})
                queue.extend({"wave_id": w.wave_id, "kind": w.kind, "ids": w.ids, "spec_args": w.spec_args}
                             for w in new)
                stop = stop or fstop
        for wd in queue:
            rows[wd["wave_id"]] = {"state": "NOT_RUN", "reason": "stopped"}
        return {"stop_reason": stop, "waves": rows,
                "accounts": {"A": {"retired": "", "retired_kind": "", "quota_out": False}}}, (4 if stop else 0)

    def go(self, **kw: Any):
        if self.pull and "run_round" not in kw:
            kw["run_round"] = self.run_round_pull
        return super().go(**kw)


GOLDEN_MODES = ("feed", "pull")


def golden_world(tmp: Path, mode: str = "feed", flags: Optional[Dict[str, Any]] = None) -> SO1World:
    """The flag-OFF golden scenario: 4 stills (one redone once), 4 shots, streaming in feed or pull mode."""
    w = SO1World(tmp, stills=("S1", "S2", "S3", "S4"), video=("V1", "V2", "V3", "V4"), streaming=True,
                 pull=(mode == "pull"), flags=flags)
    w.still_script["S2"] = ["FAIL", "PASS"]
    return w


def _norm(obj: Any, tmp: Path) -> Any:
    """Replace the tmp root (both slash styles) so the golden does not depend on the test's tmp dir."""
    text = json.dumps(obj, sort_keys=True, ensure_ascii=False)
    root = str(tmp)
    for k in (8, 4, 2, 1):   # a path inside a JSON string inside a JSON string is escaped twice
        text = text.replace(root.replace("\\", "\\" * k), "<TMP>")
    text = text.replace(root.replace("\\", "/"), "<TMP>")
    from film_pipeline.agentic import lane_autopilot as AP
    signed = json.dumps(AP.SIGNED)[1:-1]
    for k in (2, 1):
        text = text.replace(signed.replace("\\", "\\" * k), "<SIGNED>")
    return json.loads(text)


def capture(w: SO1World, out: Any) -> Dict[str, Any]:
    """Every byte the flag must not change: manifest, openings file, autopilot state, approvals, muse argv, waves."""
    st = w.state()
    approvals = w.film / "_autopilot" / "r1" / "approvals.jsonl"
    openings = w.muse / "shot_design_openings.json"
    return _norm({
        "out": out,
        "manifest": (w.muse / "shots_manifest.json").read_text(encoding="utf-8"),
        "openings": openings.read_text(encoding="utf-8") if openings.exists() else None,
        "state": st,
        "approvals": approvals.read_text(encoding="utf-8") if approvals.exists() else "",
        "muse_calls": w.muse_calls,
        "rounds": w.rounds,
        "sent": [x["wave"] for x in w.sent],
    }, w.tmp)


def strip_volatile(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Fields that differ run to run at the same code (none known; the clock is fake). Kept as one place to say so."""
    return doc


def handoff_argv(argv: List[str]) -> bool:
    return len(argv) > 3 and argv[2] == "muse_studio.core.shot_design"

