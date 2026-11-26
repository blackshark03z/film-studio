"""Offline calibration of the per-speaker lip check (``studio_face.speaker_lip``) on a Muse project's kept takes.

Read-only: reads ``shots_manifest.json``, ``story_bible.json``, ``qc_audit_report.json`` (ASR speech span per shot),
``assets/anchors`` and ``verified_clips/<shot>.mp4``; writes only ``--out`` (JSON) and prints a short summary.

Cases per dialogue shot with an on-screen speaker:
  * positive: the real speaker over the ASR speech span (expected PASS; anything else is a false positive);
  * swapped:  in a two-person shot, the listener labelled as speaker (expected WRONG_MOUTH_MOVING or
    SPEAKER_MOUTH_IDLE; PASS is a miss);
  * silent:   the speaker's mouth over the part of the take outside the speech span (raw numbers only: video models
    often keep mouths moving after the line, so it is a reference, not a label).
Silent-action single-character shots give a second idle reference (a fake 3 s window).

    python tools/calibrate_speaker_lip.py projects/farmer25_ap1 --out D:/film-work/speaker_lip_ap1.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from studio_face import speaker_lip as sl  # noqa: E402
from studio_face.face_identity import (  # noqa: E402
    build_context, lead_for_project, ref_pack_v2_for_project, reference_embeddings_from_paths,
)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _duration(clip: Path) -> float:
    import cv2
    cap = cv2.VideoCapture(str(clip))
    try:
        return (cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / (cap.get(cv2.CAP_PROP_FPS) or 24.0)
    finally:
        cap.release()


def collect(project: Path) -> dict[str, Any]:
    lead, chars, shots = lead_for_project(project)
    v2 = ref_pack_v2_for_project(project)
    qc = _read(project / "qc_audit_report.json").get("per_shot_qc", {})
    anchors_dir = project / "assets" / "anchors"
    ref_cache: dict[str, list[list[float]]] = {}
    rows: list[dict[str, Any]] = []
    for shot in shots:
        sid = shot.get("shot_id")
        clip = project / "verified_clips" / f"{sid}.mp4"
        if not clip.is_file():
            continue
        ctx = build_context(shot, chars, anchors_dir, lead=lead, ref_pack_v2=v2)
        need = {c: [p for p, _ in v] for c, v in ctx["anchors"].items() if c not in ref_cache}
        ref_cache.update(reference_embeddings_from_paths(need) if need else {})
        refs = {c: ref_cache.get(c, []) for c in ctx["anchors"]}
        dq = ((qc.get(sid) or {}).get("metrics") or {}).get("dialogue_qc") or {}
        speaker, how = sl.shot_speaker(shot, chars)
        dur = _duration(clip)
        if shot.get("dialogue") and str(shot.get("audio_mode") or "").upper() == "NATIVE_DIALOGUE":
            s0, s1 = dq.get("speech_start_s"), dq.get("speech_end_s")
            if speaker is None or s0 is None or s1 is None or not refs.get(speaker):
                rows.append({"shot": sid, "case": "positive", "status": sl.NOT_RUN,
                             "reason": how if speaker is None else "NO_WINDOW_OR_ANCHOR"})
                continue
            m = sl.measure_mouths(clip, refs, float(s0), float(s1))
            rows.append({"shot": sid, "case": "positive", "speaker": speaker, "window": [s0, s1], "mouths": m})
            for other in refs:
                if other != speaker:
                    rows.append({"shot": sid, "case": "swapped", "speaker": other, "true_speaker": speaker,
                                 "window": [s0, s1], "mouths": m})
            gaps = [(0.0, float(s0) - 0.3), (float(s1) + 0.3, dur)]
            gap = max(gaps, key=lambda g: g[1] - g[0])
            if gap[1] - gap[0] >= 1.0:
                rows.append({"shot": sid, "case": "silent", "speaker": speaker, "window": list(gap),
                             "mouths": sl.measure_mouths(clip, {speaker: refs[speaker]}, *gap)})
        elif str(shot.get("audio_mode") or "").upper() == "SILENT_ACTION" and len(refs) == 1:
            cid = next(iter(refs))
            if refs[cid]:
                rows.append({"shot": sid, "case": "silent_action", "speaker": cid, "window": [3.0, 6.0],
                             "mouths": sl.measure_mouths(clip, {cid: refs[cid]}, 3.0, 6.0)})
    return {"project": str(project), "version": sl.SPEAKER_LIP_VERSION, "rows": rows}


def judge(data: dict[str, Any], **kw: Any) -> dict[str, Any]:
    out = {"positive": {}, "swapped": {}}
    for r in data["rows"]:
        if r["case"] in out and "mouths" in r:
            out[r["case"]][f"{r['shot']}:{r['speaker']}"] = sl.judge_speaker_lip(r["mouths"], r["speaker"], **kw)["status"]
    pos = [s for s in out["positive"].values() if s != sl.NOT_RUN]
    neg = [s for s in out["swapped"].values() if s != sl.NOT_RUN]
    return {"params": {**sl.PARAMS, **kw}, "positive": out["positive"], "swapped": out["swapped"],
            "false_positive": sum(s != sl.PASS for s in pos), "positive_judged": len(pos),
            "positive_not_run": len(out["positive"]) - len(pos),
            "swapped_caught": sum(s != sl.PASS for s in neg), "swapped_judged": len(neg)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--raw", type=Path, help="reuse a previous --out instead of measuring again")
    args = ap.parse_args(argv)
    data = _read(args.raw)["raw"] if args.raw else collect(args.project)
    verdict = judge(data)
    args.out.write_text(json.dumps({"raw": data, "verdict": verdict}, indent=2), encoding="utf-8")
    print(f"positives: {verdict['false_positive']}/{verdict['positive_judged']} false positives "
          f"({verdict['positive_not_run']} not run); swapped labels caught: "
          f"{verdict['swapped_caught']}/{verdict['swapped_judged']} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
