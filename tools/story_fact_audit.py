"""Story-fact carrier audit of a Muse project (read-only; see ``muse_studio.core.story_fact_audit``).

    python tools/story_fact_audit.py projects/farmer25_ap1 [--srt final/x.srt] --out D:/film-work/facts.json

Prints one line per MISSING_CARRIER fact (``shot kind: text``) and a summary; the full report goes to ``--out``.
Exit 0 (advisory); with ``--fail-on-missing-high`` exit 1 when a HIGH fact (money / deadline / stake) has no carrier
or the SRT / master lock could not be read.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from muse_studio.core.story_fact_audit import audit_project, protected_srt_paths  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project", type=Path)
    ap.add_argument("--srt", type=Path)
    ap.add_argument("--master", type=Path, help="explicit assembled master MP4 whose adjacent master_lock.json governs card carriers")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--fail-on-missing-high", action="store_true",
                    help="exit 1 when srt_error/lock_error is set or any HIGH fact lacks a carrier/waiver")
    args = ap.parse_args(argv)
    out, proj = args.out.resolve(), args.project.resolve()
    guarded_srts = {p.resolve() for p in protected_srt_paths(args.project, args.srt)}
    if args.master:
        guarded_srts.add(args.master.resolve())
        guarded_srts.add((args.master.resolve().parent / "master_lock.json").resolve())
    if out == proj or proj in out.parents or out in guarded_srts:
        ap.error(f"--out {args.out} is inside the project or is a source SRT: the audit never overwrites project/SRT files")
    res = audit_project(args.project, args.srt, master_path=args.master)
    if res.get("srt_error"):
        print(f"WARNING srt not read: {res['srt_error']}")
    if res.get("lock_error"):
        print(f"WARNING master lock not verified: {res['lock_error']}")
    args.out.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    for f in res["facts"]:
        if f["status"] == "MISSING_CARRIER":
            where = f["shot_id"] or f"srt cue {f.get('srt_cue')}"
            print(f"MISSING_CARRIER {where} {f['kind']}: {f['text']}")
    print(f"{res['missing_total']}/{res['facts_total']} facts without a carrier "
          f"({res['missing_high']} money/deadline/stake) -> {args.out}")
    if args.fail_on_missing_high and (res.get("srt_error") or res.get("lock_error") or res["missing_high"] > 0):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
