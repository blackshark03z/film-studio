"""Shared fixture for the causal_state_v1 / treatment_v1 tests: the blocking_v1 yard scene plus a tracked bucket.

The bucket is the cause -> effect chain: upright (B1) -> kicked over by Bryce (B5) -> on its side while Andre gathers
the nails (B6) -> upright again (B11). ``digest`` comes from ``blocking_fixture`` (manifest + KF plan + plate plan).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import blocking_fixture as bf

BUCKET = {
    "id": "PROP_BUCKET", "name": "bucket of nails", "description": "a dented metal bucket of nails",
    "keywords": ["bucket", "nails"],
    "state_tracking": {
        "B1": "upright beside the fence post",
        "B5": "kicked over on its side, nails spilling across the dirt",
        "B6": "lying on its side while Andre gathers the nails back into it",
        "B11": "upright again beside the fence post, refilled",
    },
}

TREATMENT = """# Treatment

## 2. Emotional Curve
1. **Arrival (B1-B4)** - calm.
2. **The Kick (B5-B8)** - rising.
3. **Controlled Lightning (B9-B10, Climax)** - the peak.
4. **Aftermath (B11-B12)** - release.

```json
{"treatment_version": 1,
 "restraint_rules": [{"rule": "Locked-off static tripod shots only", "why": "the film watches, it never pushes"}]}
```
"""


def beats() -> List[Dict[str, Any]]:
    out = bf.beats()
    out[4]["opening_state"] = "Bryce stands beside the upright bucket of nails, right foot planted, mouth closed."
    return out


def bible(*, causal: bool = False, treatment: bool = False, blocking: bool = False,
          extra_rules: Dict[str, Any] | None = None) -> Dict[str, Any]:
    rules: Dict[str, Any] = {}
    if causal:
        rules["causal_state_v1"] = True
    if treatment:
        rules["treatment_v1"] = True
    rules.update(extra_rules or {})
    doc = bf.bible(blocking=blocking, extra_rules=rules)
    doc["props_ledger"] = [json.loads(json.dumps(BUCKET))]
    return doc


def make_project(root: Path, *, causal: bool = False, treatment: bool = False, blocking: bool = False,
                 with_treatment_md: bool = True, extra_rules: Dict[str, Any] | None = None,
                 beats_doc: List[Dict[str, Any]] | None = None) -> Path:
    bf.make_project(root)
    (root / "story_bible.json").write_text(
        json.dumps(bible(causal=causal, treatment=treatment, blocking=blocking, extra_rules=extra_rules)),
        encoding="utf-8")
    (root / "beats.json").write_text(json.dumps(beats_doc if beats_doc is not None else beats()), encoding="utf-8")
    if with_treatment_md:
        (root / "treatment.md").write_text(TREATMENT, encoding="utf-8")
    return root


digest = bf.digest
