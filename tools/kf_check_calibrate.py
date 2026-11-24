"""Re-run the V5 keyframe-check calibration on the farmer25 labelled keyframes (read-only).

    python tools/kf_check_calibrate.py [--project D:/FilmStudio/projects/farmer25]
                                       [--takes D:/FilmStudio/films/farmer25/takes]

Labels: the eye review of the farmer25 keyframe rounds (LANE_REVIEW.md). Prints precision / recall of the FAIL verdict
and the reasons hit. Needs OpenCV and the autoqc models. See docs/production/KF_INTAKE_CHECK_CALIBRATION.md.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from film_pipeline.agentic import kf_check as KC  # noqa: E402
from film_pipeline.drama.autoqc import models_available  # noqa: E402

V1_FAIL = "S213 S722 S724 S730 S741 S749 S815 S816 S823 S832 S902 S920 S935 SA20 SA22 S717 S743".split()
R2_FAIL = {"S415", "S427", "S505"}
KZ_FAIL = {"S717", "S743", "S902"}


def labelled(project: Path, takes: Path) -> list[tuple[str, Path, str]]:
    """(kf_id, image, PASS|FAIL) of every reviewed round that still has its image."""
    names = {p.name for p in takes.iterdir()}

    def img(kf: str, v: int, crop: bool = False) -> Path | None:
        n = f"{kf}_v{v}_t1{'c' if crop else ''}.png"
        return takes / n if n in names else None

    lane = project / "_lane"
    v1 = json.loads((lane / "kf_v1_best.json").read_text(encoding="utf-8"))
    r2 = json.loads((lane / "kf_resend_v2.json").read_text(encoding="utf-8"))
    out = [(k, img(k, 1), "FAIL" if k[3:] in V1_FAIL else "PASS") for k in v1]
    out += [(k, img(k, 2) or img(k, 3), "FAIL" if k[3:] in R2_FAIL else "PASS") for k in r2]
    out += [("KF_" + s, img("KF_" + s, 4), "PASS") for s in sorted(R2_FAIL)]
    out += [("KF_" + s, img("KF_" + s, 2, crop=True) or img("KF_" + s, 2), "FAIL" if s in KZ_FAIL else "PASS")
            for s in V1_FAIL]
    out += [("KF_" + s, img("KF_" + s, 3), "PASS") for s in sorted(KZ_FAIL)]
    return [(k, p, lab) for k, p, lab in out if p is not None]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", type=Path, default=Path("D:/FilmStudio/projects/farmer25"))
    ap.add_argument("--takes", type=Path, default=Path("D:/FilmStudio/films/farmer25/takes"))
    a = ap.parse_args()
    if not models_available():
        print("NOT_RUN: autoqc models missing")
        return 2
    items = [{"slot_id": f"{k}@{p.name}", "shot_id": k, "path": str(p), "label": lab}
             for k, p, lab in labelled(a.project, a.takes)]
    out = KC.check_keyframes(a.project, items)
    if out["status"] != "RUN":
        print("NOT_RUN:", out["reason"])
        return 2
    label = {i["slot_id"]: i["label"] for i in items}
    c: collections.Counter = collections.Counter()
    reasons: collections.Counter = collections.Counter()
    missed = []
    for r in out["results"]:
        lab, fail = label[r["slot_id"]], r["verdict"] == "FAIL"
        c[(lab, fail)] += 1
        reasons.update(x.split(":")[0] for x in r["reasons"])
        if lab == "FAIL" and not fail:
            missed.append(r["slot_id"])
    tp, fp, fn, tn = c[("FAIL", True)], c[("PASS", True)], c[("FAIL", False)], c[("PASS", False)]
    print(f"n={len(items)} TP {tp} FP {fp} FN {fn} TN {tn} "
          f"precision {tp / max(tp + fp, 1):.2f} recall {tp / max(tp + fn, 1):.2f}")
    print("reasons", dict(reasons))
    print("missed", missed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
