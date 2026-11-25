"""AP1 (first real autopilot run) fixes: wave chunks respect the per-kind batch limit; a spec refusal is not a send."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict

from test_s1_autopilot import World, _no_real_probe_db  # noqa: F401  (autouse fixture re-exported)


class SpecFailWorld(World):
    """Fails the spec step of every stills wave whose ids include one in ``spec_fail`` (no job dir, nothing sent)."""

    def __init__(self, tmp, spec_fail=(), **kw: Any) -> None:
        super().__init__(tmp, **kw)
        self.spec_fail = set(spec_fail)

    def exec_wave(self, wd: Dict[str, Any], prefix: str = "j-") -> Dict[str, Any]:
        if wd["kind"] == "stills" and self.spec_fail & set(wd["ids"]):
            self.sent.append({"wave": wd, "spec_failed": True})
            return {"state": "FAILED", "account": "A", "reason": "SPEC_FAILED USAGE: a stills batch holds at most 4 slots"}
        return super().exec_wave(wd, prefix)

    def run_round(self, plan_path, feed=None):
        plan = json.loads(plan_path.read_text(encoding="utf-8")) if hasattr(plan_path, "read_text") else \
            json.loads(open(plan_path, encoding="utf-8").read())
        queue = list(plan["waves"])
        self.rounds.append([w["wave_id"] for w in queue])
        rows: Dict[str, Any] = {}
        while queue:
            wd = queue.pop(0)
            row = self.exec_wave(wd)
            rows[wd["wave_id"]] = row
            if feed is not None:
                new, _ = feed(SimpleNamespace(wave_id=wd["wave_id"], account="A"), row["state"],
                              {k: v for k, v in row.items() if k != "state"})
                queue.extend({"wave_id": w.wave_id, "kind": w.kind, "ids": w.ids, "spec_args": w.spec_args} for w in new)
        return {"stop_reason": "", "waves": rows,
                "accounts": {"A": {"retired": "", "retired_kind": "", "quota_out": False}}}, 0


def _plan(w, rnd):
    return json.loads((w.film / "_autopilot" / "r1" / f"round_{rnd}" / "plan.json").read_text(encoding="utf-8"))


def test_stills_waves_hold_at_most_four_and_video_waves_at_most_six(tmp_path):
    stills = tuple(f"S{i}" for i in range(9))
    video = tuple(f"V{i}" for i in range(9))
    w = World(tmp_path, stills=stills, video=video, wave_size=8)
    out, code = w.go()
    assert code == 0, out
    kinds = [x["wave"] for x in w.sent]
    st_sizes = [len(x["ids"]) for x in kinds if x["kind"] == "stills"]
    v_sizes = [len(x["ids"]) for x in kinds if x["kind"] == "video"]
    assert st_sizes and max(st_sizes) <= 4 and sum(st_sizes) == 9
    assert v_sizes and max(v_sizes) <= 6 and sum(v_sizes) == 9


def test_a_spec_refusal_flags_the_still_once_refunds_the_attempt_and_costs_no_send(tmp_path):
    w = SpecFailWorld(tmp_path, spec_fail={"S1"}, stills=("S1", "S2"), video=("V1", "V2"), wave_size=1,
                      max_attempts_per_shot=3)
    out, code = w.go()
    st = w.state()
    s1 = st["stills"]["S1"]
    assert s1["status"] == "FLAGGED" and s1["reason"].startswith("SPEC_FAILED") and s1["attempts"] == 0
    assert sum(1 for x in w.sent if x.get("spec_failed")) == 1          # never re-sent with the identical spec
    assert out["items"]["stills"]["S2"] == "PASS" and out["items"]["video"]["V2"] == "PASS"
    assert out["items"]["video"]["V1"] == "FLAGGED"
    assert "FLAGGED S1" in w.attention()
    assert code == 1 and out["sends"] == 2   # S2 and V2: the refused spec is not a send
