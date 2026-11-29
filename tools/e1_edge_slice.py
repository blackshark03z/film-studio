"""E1 (SPEED_LEVERS_20261129 section 5) smallest test. Usage: e1_edge_slice.py [src_dir] [work_dir].
 slice a finished preprod package at the chapter edge, run the deterministic review per slice,
count findings that exist only because of the slicing. Read-only on code; works on copies under C:/Temp/speedlane/e1."""
import json, shutil, sys
from collections import Counter
from pathlib import Path

SRC = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, SRC)
from muse_studio.core import preprod as P                      # noqa: E402
from muse_studio.core import preprod_review as R               # noqa: E402

ROOT = Path(sys.argv[2] if len(sys.argv) > 2 else r"C:\Temp\speedlane\e1")   # holds whole/ = a COPY of the package
WHOLE = ROOT / "whole"


def rd(p):
    return json.loads(Path(p).read_text(encoding="utf-8-sig"))


def wr(p, d):
    Path(p).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def make_slice(ch):
    dst = ROOT / ch
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(WHOLE, dst)
    beats = [b for b in rd(WHOLE / "beats.json") if b.get("chapter_id") == ch]
    ids = {b["beat_id"] for b in beats}
    wr(dst / "beats.json", beats)
    m = rd(WHOLE / "shots_manifest.json")
    m["shots"] = [s for s in m.get("shots") or [] if P._source_beat_id(s) in ids]
    wr(dst / "shots_manifest.json", m)
    segp = dst / "preprod" / "segments.json"
    if segp.is_file():
        wr(segp, [s for s in rd(segp) if s.get("chapter_id") == ch])
    return dst


def findings(pdir):
    beats, bible, man = rd(pdir / "beats.json"), rd(pdir / "story_bible.json"), rd(pdir / "shots_manifest.json")
    mf_on = (bible.get("world_rules") or {}).get(R.MODEL_FIRST_FLAG) is True
    rows = []
    for name, fn in (("code", lambda: R.code_checks(beats, bible, man, R._unsure_segments(pdir))),
                     ("segment", lambda: R._segment_rows(pdir, bible, beats)),
                     ("story", lambda: R._story_rows(bible, beats)),
                     ("fact", lambda: R.story_fact_findings(pdir, blocking=mf_on))):
        try:
            for f in fn():
                rows.append((name, f.get("class"), f.get("severity"), f.get("beat_id"), str(f.get("finding"))[:90]))
        except Exception as e:  # report, do not hide
            rows.append((name, "CRASH", "ERR", None, repr(e)[:120]))
    return rows


if __name__ == "__main__":
    whole = findings(WHOLE)
    slices = {ch: findings(make_slice(ch)) for ch in ("CH01", "CH02")}
    key = lambda r: (r[0], r[1], r[2], r[3])
    wk = Counter(key(r) for r in whole)
    sk = Counter(key(r) for ch in slices for r in slices[ch])
    only_slice = sk - wk
    only_whole = wk - sk
    print("whole rows", sum(wk.values()), "HARD", sum(v for k, v in wk.items() if k[2] == "HARD"))
    for ch, rows in slices.items():
        print(ch, "rows", len(rows), "HARD", sum(1 for r in rows if r[2] == "HARD"))
    print("\nONLY IN SLICES (slicing artefacts):")
    for (src, cls, sev, bid), n in sorted(only_slice.items(), key=lambda kv: (kv[0][2] != "HARD", kv[0][1] or "")):
        ex = next(r[4] for ch in slices for r in slices[ch] if key(r) == (src, cls, sev, bid))
        print(f"  {sev:4s} {src:7s} {cls} {bid} x{n} :: {ex}")
    print("\nONLY IN WHOLE (lost by slicing):")
    for (src, cls, sev, bid), n in sorted(only_whole.items(), key=lambda kv: (kv[0][2] != "HARD", kv[0][1] or "")):
        print(f"  {sev:4s} {src:7s} {cls} {bid} x{n}")
