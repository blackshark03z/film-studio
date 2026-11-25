"""WP-S4 Part 1: how many face-gate REJECTs would a windowed gate recover? Offline, read-only, no models.

Re-judges stored face-gate results (``samples`` kept in each result) with the current ``studio_face.face_identity``
code. For every take the gate REJECTs on its engine window it tries:

* (b) the same window with every sample at/after trim-out dropped (today ``judge_face_track`` takes the median and the
  drift over the whole tail after trim-in);
* (a) non-dialogue only: a later trim-in, window = needed duration + ``--handle`` s each side, slid by ``--step`` s
  inside the REAL clip duration (last sample + half a step; farmer25 non-dialogue takes are 5 s clips, not 10 s).

A window counts as "strict" only when the lead track is PASS on face frames covering >= half the window samples (a
window where the lead's face is mostly absent PASSes on the support track alone and proves nothing).

Input rows (jsonl): ``{"take", "shot", "needed_s", "result": <face gate result>}``. Dialogue shots: ``--dialogue S508,..``
and ``--stt stt.json`` (``{take: {"speech_start_s", "speech_end_s"}}`` from ``FilmQCEngine.verify_native_dialogue``);
their window is ``[speech_start - 0.25, speech_end + 0.6]`` as in the engine and cannot move (lip-sync).

    python tools/bench_take_window.py ROWS.jsonl --dialogue S508,S509 --stt stt.json --out rows.json
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from studio_face import face_identity as F  # noqa: E402


def judge(res: dict, a: float, b: float) -> dict:
    """``judge_take`` over ``[a, b)`` with the tail (samples at/after ``b``) dropped; head kept as the drift seed."""
    chars = res.get("characters") or {}
    tracks = {c: [(float(t), x, k) for t, x, k in v.get("samples") or [] if float(t) < b - 1e-9] for c, v in chars.items()}
    hts = {c: [h for h in v["heights"] if float(h[0]) < b - 1e-9] for c, v in chars.items() if v.get("heights")}
    return F.judge_take(tracks, needed_s=b, from_s=a, lead=res.get("lead"), kf_cos=res.get("keyframe_anchor_cos"),
                        heights=hts, advisory=res.get("advisory_characters"))


def strict_pass(res: dict, j: dict) -> bool:
    if j["status"] != F.PASS:
        return False
    ch, lead = j["characters"], res.get("lead")
    keys = [lead] if lead in ch else list(ch)
    return all(ch[k]["status"] == F.PASS and ch[k]["face_frames"] >= max(F.MIN_FACE_FRAMES, 0.5 * ch[k]["frames"])
               for k in keys)


def measure(rows: list[dict], dialogue: set[str], stt: dict, handle: float, step: float) -> list[dict]:
    latest = {r["take"]: r for r in rows}   # a re-gated take keeps its last row
    out = []
    for take, r in sorted(latest.items()):
        shot, need, res = r["shot"], float(r["needed_s"]), r["result"]
        dlg = shot in dialogue
        if not res.get("characters"):
            out.append({"take": take, "shot": shot, "dlg": dlg, "base": res.get("status")})
            continue
        dur = max(float(x[0]) for v in res["characters"].values() for x in v.get("samples") or [[0]]) + F.STEP_S / 2
        sp = stt.get(take) or {}
        if dlg and sp.get("speech_end_s") is not None:
            a0, b0 = max(0.0, round((sp.get("speech_start_s") or 0.0) - 0.25, 2)), min(dur, round(sp["speech_end_s"] + 0.6, 2))
        else:
            a0, b0 = 0.0, min(need, dur)
        row = {"take": take, "shot": shot, "dlg": dlg, "dur": dur, "need": need, "window": [a0, b0],
               "base": F.rejudge(res, needed_s=b0, from_s=a0)["status"]}
        if row["base"] == F.REJECT:
            jb = judge(res, a0, b0)
            row["b"], row["b_strict"] = jb["status"], strict_pass(res, jb)
            row["a"] = row["a_strict"] = None
            a = step
            while not dlg and a + need + handle <= dur + 1e-9:
                jj = judge(res, max(0.0, a - handle), a + need + handle)
                if jj["status"] == F.PASS and row["a"] is None:
                    row["a"] = [round(a, 2), round(a + need, 2)]
                if strict_pass(res, jj):
                    row["a_strict"] = [round(a, 2), round(a + need, 2)]
                    break
                a += step
            row["recover"] = row["b"] == F.PASS or row["a"] is not None
            row["recover_strict"] = row["b_strict"] or row["a_strict"] is not None
        out.append(row)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("rows")
    ap.add_argument("--dialogue", default="", help="comma-separated dialogue shot ids")
    ap.add_argument("--stt", help="json {take: {speech_start_s, speech_end_s}}")
    ap.add_argument("--handle", type=float, default=0.3)
    ap.add_argument("--step", type=float, default=0.25)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    rows = [json.loads(line) for line in Path(a.rows).read_text(encoding="utf-8").splitlines() if line.strip()]
    stt = json.loads(Path(a.stt).read_text(encoding="utf-8")) if a.stt else {}
    out = measure(rows, {s for s in a.dialogue.split(",") if s}, stt, a.handle, a.step)
    if a.out:
        Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    rej = [r for r in out if r["base"] == F.REJECT]
    print(f"takes {len(out)} baseline {dict(collections.Counter(r['base'] for r in out))} "
          f"REJECT durations {dict(collections.Counter((r['dur'], r['need']) for r in rej))}")
    for d in (False, True):
        g = [r for r in rej if r["dlg"] == d]
        print(f"{'dialogue' if d else 'non-dialogue'}: REJECT {len(g)} recoverable {sum(r['recover'] for r in g)} "
              f"strict {sum(r['recover_strict'] for r in g)} "
              f"{[r['take'] for r in g if r['recover_strict']]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
