"""Scene-row review at master time (S1 group 14, checklist C10 / C11 of muse-director).

A take can pass every check alone and still jump across a cut: the speaker changes screen side, the background changes,
somebody who is in the scene is gone from a wide. Only the kept takes laid out in story order show it. Before the master
is assembled each scene gets

* ``SCENE_REVIEW/<scene>.jpg``: ONE contact sheet (<= 1280 px wide), one tile per kept take in story order (middle frame,
  shot id, framing, who is in frame and on which side). A scene with more than ``MAX_PER_ROW`` shots wraps into more rows.
* ``SCENE_REVIEW.json``: the recorded verdict file. The tool writes the facts (shots, the sha256 of each kept clip, the
  machine pre-check of every adjacent pair: background / eyeline side / presence) and leaves ``verdict`` empty. The
  reviewer (agent or human) fills ``verdict`` = PASS | RESTAGE | CUT with ``evidence`` and ``reviewer``. A verdict
  whose clip hashes no longer match the kept takes is STALE (the take changed after the review).

``check`` returns one status per scene: PASS | CUT (settled), RESTAGE (blocks: the fix goes to stage 3 / the shot cards),
PENDING (no verdict), STALE, INVALID (unknown verdict, no evidence or no reviewer). The master is blocked by anything
but PASS / CUT, only when ``world_rules.scene_row_review_v1`` is true (default OFF: nothing here runs, the assemble
path is byte-identical). A pair fact is a hint for the reviewer, never a verdict: the sheet and the clips decide.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from studio_face import scene_boundary as _sb

from .blocking import STRAND_SEP, gap_g2_enabled

FLAG = "scene_row_review_v1"
VERDICT_FILE = "SCENE_REVIEW.json"
SHEET_DIR = "SCENE_REVIEW"
VERDICTS = ("PASS", "RESTAGE", "CUT")
SETTLED = ("PASS", "CUT")
MAX_SHEET_W = 1280
MAX_PER_ROW = 6
TILE_ASPECT = 9 / 16
LABEL_H = 34
VERSION = 1


def enabled(bible: Any) -> bool:
    """JSON ``true`` only (a string / 1 does not count)."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


# ---- scenes and pair facts -------------------------------------------------------------------------------------------
def scene_key(shot: Mapping[str, Any], bible: Any = None) -> str:
    """gap_g2_v1 (``bible`` given and the flag on): ``blocking.scene`` may name a strand (``SC@strand``); the row is the
    scene ``SC``, because the cuts between the strands of an intercut are what its review judges."""
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    scene = str(blk.get("scene") or "")
    if scene and gap_g2_enabled(bible):
        scene = scene.split(STRAND_SEP)[0]
    return str(scene or shot.get("scene_id") or shot.get("location") or shot.get("chapter_id") or "SCENE")


def scene_rows(manifest: Mapping[str, Any], bible: Any = None) -> List[Tuple[str, List[Dict[str, Any]]]]:
    """[(scene key, shots in story order)]: consecutive shots of one scene key form a row; a scene that comes back later
    is a new row (``<key>#2``) so a return is reviewed as its own run of cuts.

    scene_boundary_v1 (``bible`` given and the flag on): the rows are the shared scene boundary's scenes, so a return to
    a place after a time jump, a scene-card overlay or an authored ``scene_id`` change is its own row, labelled by the
    helper's scene id (unique per scene)."""
    shots = [s for s in (manifest.get("shots") or []) if isinstance(s, dict) and s.get("shot_id")]
    shots.sort(key=lambda s: (s.get("order") if isinstance(s.get("order"), (int, float)) else 1e9))
    if _sb.enabled(bible):
        ids = _sb.scene_ids(shots)
        return [(ids[a], shots[a:b]) for a, b in _sb.runs(shots)]
    rows: List[Tuple[str, List[Dict[str, Any]]]] = []
    seen: Dict[str, int] = {}
    prev = None
    for s in shots:
        key = scene_key(s, bible)
        if key != prev:
            seen[key] = seen.get(key, 0) + 1
            rows.append((key if seen[key] == 1 else f"{key}#{seen[key]}", []))
            prev = key
        rows[-1][1].append(s)
    return rows


def _marks(shot: Mapping[str, Any]) -> Dict[str, str]:
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    marks = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
    return {str(c): str(m.get("side")) for c, m in marks.items() if isinstance(m, Mapping) and m.get("side")}


def _in_frame(shot: Mapping[str, Any]) -> List[str]:
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    cast = blk.get("in_frame")
    return [str(c) for c in (cast if isinstance(cast, list) else shot.get("characters_present") or [])]


def _background(shot: Mapping[str, Any]) -> str:
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    return str(blk.get("plate") or shot.get("location") or "")


def pair_facts(a: Mapping[str, Any], b: Mapping[str, Any]) -> Dict[str, Any]:
    """The machine pre-check of one cut (C10). Each fact is ``same`` | ``differs`` | ``unknown`` (never a verdict)."""
    from . import sequence_continuity as _seq_pair

    bg_a, bg_b = _background(a), _background(b)
    background = "unknown" if not (bg_a and bg_b) else ("same" if bg_a == bg_b else "differs")
    ma, mb = _marks(a), _marks(b)
    shared = sorted(set(ma) & set(mb) & (set(_in_frame(a)) & set(_in_frame(b))))
    moved = {c: f"{ma[c]}->{mb[c]}" for c in shared if ma[c] != mb[c]}
    eyeline = "unknown" if not shared else ("differs" if moved else "same")
    presence = sorted(set(_in_frame(a)) ^ set(_in_frame(b)))
    trans_issues = _seq_pair.detect_pair_transition_issues(a, b)
    return {"from": str(a["shot_id"]), "to": str(b["shot_id"]), "background": background, "eyeline": eyeline,
            **({"side_changes": moved} if moved else {}), "cast_changes": presence,
            **({"transition_issues": trans_issues} if trans_issues else {})}


import threading as _threading

_ROW_SHA_LOCK = _threading.Lock()
_ROW_SHA_CACHE: Dict[Tuple[str, int, int, bytes], str] = {}


def _sha(path: Path) -> str:
    p = Path(path)
    st = p.stat()
    size = st.st_size
    with open(p, "rb") as fh:
        head = fh.read(8192)
        if size > 8192:
            fh.seek(max(0, size - 8192))
            tail = fh.read(8192)
        else:
            tail = b""
    sig = hashlib.blake2b(head + tail, digest_size=8).digest()
    key = (str(p.resolve()), st.st_mtime_ns, size, sig)
    with _ROW_SHA_LOCK:
        hit = _ROW_SHA_CACHE.get(key)
    if hit is not None:
        return hit
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    with _ROW_SHA_LOCK:
        if len(_ROW_SHA_CACHE) >= 2048:
            _ROW_SHA_CACHE.clear()
        _ROW_SHA_CACHE[key] = digest
    return digest


def _hashes(ids: Iterable[str], clips: Mapping[str, Path]) -> Tuple[Dict[str, str], List[str]]:
    """({shot: sha256}, [shots whose clip is missing or cannot be read]): a locked / vanished file is reported, never raised."""
    shas: Dict[str, str] = {}
    bad: List[str] = []
    for sid in ids:
        if sid not in clips:
            bad.append(sid)
            continue
        try:
            shas[sid] = _sha(Path(clips[sid]))
        except OSError:
            bad.append(sid)
    return shas, bad


def cut_shot_ids(manifest: Mapping[str, Any], statuses: Mapping[str, Mapping[str, str]], bible: Any = None) -> List[str]:
    """The shots of every scene row recorded CUT: the verdict means the scene is not in the master."""
    return [str(s["shot_id"]) for key, shots in scene_rows(manifest, bible) if statuses.get(key, {}).get("status") == "CUT"
            for s in shots]


def kept_clips(project: Path) -> Dict[str, Path]:
    """Shot id -> the kept take: ``qc_audit_report.json`` ``passed_clips`` that exist on disk ({} without an audit)."""
    try:
        audit = json.loads((Path(project) / "qc_audit_report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    passed = audit.get("passed_clips") if isinstance(audit, dict) else None
    out: Dict[str, Path] = {}
    for sid, p in (passed.items() if isinstance(passed, dict) else []):
        if Path(p).is_file():
            out[str(sid)] = Path(p)
    return out


def _judge_on(bible: Any) -> bool:
    from . import inrun_judge as _ij   # lazy: inrun_judge imports this module for the row facts
    return _ij.enabled(bible)


def kept_trims(project: Path, ids: Sequence[str]) -> Dict[str, Any]:
    """SO2: shot id -> the kept window ``[in, out]`` of its audited take (None when the record has none)."""
    from . import inrun_judge as _ij
    try:
        audit = json.loads((Path(project) / "qc_audit_report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        audit = {}
    psq = audit.get("per_shot_qc") if isinstance(audit, dict) and isinstance(audit.get("per_shot_qc"), dict) else {}
    return {i: _ij.trim_of(psq.get(i)) for i in ids}


def _mid_frame(clip: Path):
    import cv2   # lazy: the module's data part needs neither OpenCV nor PIL
    from PIL import Image
    cap = cv2.VideoCapture(str(clip))
    try:
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if n > 1:
            cap.set(cv2.CAP_PROP_POS_FRAMES, n // 2)
        ok, frame = cap.read()
    finally:
        cap.release()
    if not ok or frame is None:
        return None
    return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))


def _tile_label(shot: Mapping[str, Any]) -> str:
    marks = _marks(shot)
    who = ",".join(f"{c.split('_')[-1][:6]}:{s[:1].upper()}" for c, s in marks.items() if c in _in_frame(shot))
    return f"{shot['shot_id']} {str(shot.get('framing') or '')[:10]} {who}".strip()


def build_sheet(shots: Sequence[Mapping[str, Any]], clips: Mapping[str, Path], out: Path,
                max_w: int = MAX_SHEET_W, loader=None, label_fn=None) -> Optional[Path]:
    """One contact sheet of a scene (width <= ``max_w``): a tile per kept take, ``MAX_PER_ROW`` per row. A shot with
    no readable kept clip gets a grey tile saying so. None when no shot has a clip at all."""
    from PIL import Image, ImageDraw
    if not any(str(s["shot_id"]) in clips for s in shots):
        return None
    cols = max(1, min(len(shots), MAX_PER_ROW))
    tw = max_w // cols
    th = int(tw * TILE_ASPECT)
    rows = (len(shots) + cols - 1) // cols
    sheet = Image.new("RGB", (tw * cols, rows * (th + LABEL_H)), (18, 22, 30))
    draw = ImageDraw.Draw(sheet)
    for i, shot in enumerate(shots):
        x, y = (i % cols) * tw, (i // cols) * (th + LABEL_H)
        sid = str(shot["shot_id"])
        frame = (loader or _mid_frame)(clips[sid]) if sid in clips else None
        if frame is not None:
            sheet.paste(frame.resize((tw, th)), (x, y))
        else:
            draw.rectangle([x, y, x + tw - 1, y + th - 1], fill=(60, 60, 60))
            draw.text((x + 8, y + th // 2), "no kept clip" if sid not in clips else "unreadable clip", fill=(235, 235, 235))
        draw.text((x + 6, y + th + 6), (label_fn or _tile_label)(shot), fill=(235, 240, 245))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, quality=88)
    return out


# ---- the verdict file --------------------------------------------------------------------------------------------------
def _read(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: Mapping[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def build(project: Path, manifest: Mapping[str, Any], sheets: bool = True,
          clips: Optional[Mapping[str, Path]] = None, bible: Any = None) -> Dict[str, Any]:
    """(Re)build the facts of every scene row. A recorded verdict is kept as long as the kept clips are the ones it
    reviewed; when a clip changed the verdict is cleared to ``stale_verdict`` (the old one is kept for the record).
    Returns the file content. Sheets are drawn for every row (``sheets=False`` for facts only). ``clips`` = the kept
    takes (default: the audit's ``passed_clips``)."""
    project = Path(project)
    path = project / VERDICT_FILE
    old = _read(path).get("scenes") or {}
    clips = kept_clips(project) if clips is None else clips
    judged = _judge_on(bible)
    scenes: Dict[str, Any] = {}
    for key, shots in scene_rows(manifest, bible):
        ids = [str(s["shot_id"]) for s in shots]
        shas, bad = _hashes(ids, clips)
        rec: Dict[str, Any] = {"shots": ids, "clip_sha256": shas, "missing_clips": bad,
                               "pairs": [pair_facts(a, b) for a, b in zip(shots, shots[1:])]}
        if judged:
            rec["trims"] = kept_trims(project, ids)   # SO2: a row verdict binds the kept windows too
        if sheets:
            sheet = build_sheet(shots, {i: clips[i] for i in shas}, project / SHEET_DIR / f"{_safe(key)}.jpg")
            rec["sheet"] = str(Path(SHEET_DIR) / f"{_safe(key)}.jpg") if sheet else ""
        prev = old.get(key) if isinstance(old.get(key), dict) else {}
        if prev.get("verdict"):
            keep = {k: prev.get(k) for k in ("verdict", "evidence", "reviewer", "reviewed_at", "self_review")}
            if judged and prev.get("judge"):
                keep["judge"] = prev.get("judge")
            if prev.get("clip_sha256") == shas and prev.get("shots") == ids and (
                    not judged or prev.get("trims") == rec["trims"]):
                rec.update(keep)
            else:
                rec["stale_verdict"] = keep
        scenes[key] = rec
    data = {"version": VERSION, "scenes": scenes}
    project.mkdir(parents=True, exist_ok=True)
    _write(path, data)
    return data


def record(project: Path, manifest: Mapping[str, Any], scene: str, verdict: str, evidence: str, reviewer: str,
           self_review: bool = False, clips: Optional[Mapping[str, Path]] = None, bible: Any = None,
           proposal: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Write one scene's verdict into ``SCENE_REVIEW.json`` (facts rebuilt first, so the verdict is bound to the clips
    that exist NOW). ValueError for an unknown scene / verdict, empty evidence, or a reviewer that is not one token.

    SO2 (``world_rules.inrun_judge_v1``): ``proposal`` = an in-run judge row proposal. It is recorded only as a PASS
    whose binding (ordered shots, clip SHA-256s, kept windows) is the row as it is NOW; anything else is a ValueError."""
    if proposal is not None:
        from . import inrun_judge as _ij
        if not _ij.enabled(bible):
            raise ValueError(f"JUDGE_FLAG_OFF: a judge proposal needs world_rules.{_ij.FLAG} and {_ij.NEEDS_FLAG}")
        verdict, reviewer, self_review = "PASS", _ij.REVIEWER, False
        evidence = f"{proposal.get('sheet')}: {str(proposal.get('evidence') or '')[:240]}"
    verdict = str(verdict or "").upper()
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {'/'.join(VERDICTS)}, got {verdict!r}")
    if not str(evidence or "").strip():
        raise ValueError("evidence is required (sheet file + cell, or clip + timecode)")
    if not str(reviewer or "").strip() or len(str(reviewer).split()) != 1:
        raise ValueError("reviewer is one token: agent:<name> or human:<id>")
    data = build(project, manifest, sheets=False, clips=clips, bible=bible)
    rec = data["scenes"].get(scene)
    if rec is None:
        raise ValueError(f"unknown scene {scene!r}; scenes: {', '.join(data['scenes'])}")
    if proposal is not None:
        if rec.get("missing_clips"):
            raise ValueError("JUDGE_ROW_INCOMPLETE: " + ", ".join(rec["missing_clips"]))
        ok, why = _ij.bound_ok(proposal, kind="row", item=scene, shots=rec["shots"], shas=rec["clip_sha256"],
                               trims=rec.get("trims") or {})
        if not ok:
            raise ValueError(f"{why}: the judge proposal is not a PASS bound to scene {scene} as it is now")
    rec.pop("stale_verdict", None)
    rec.update(verdict=verdict, evidence=str(evidence).strip(), reviewer=str(reviewer).strip(),
               reviewed_at=_now(), self_review=bool(self_review))
    if proposal is not None:
        rec["judge"] = _ij.stamp(proposal)
    _write(Path(project) / VERDICT_FILE, data)
    return rec


def _now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe(key: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in key)[:80] or "scene"


def check(project: Path, manifest: Mapping[str, Any],
          clips: Optional[Mapping[str, Path]] = None, bible: Any = None) -> Dict[str, Dict[str, str]]:
    """{scene: {"status", "why"}} against the CURRENT manifest rows and kept clips (nothing is written)."""
    project = Path(project)
    recorded = _read(project / VERDICT_FILE).get("scenes") or {}
    clips = kept_clips(project) if clips is None else clips
    judged = _judge_on(bible)
    out: Dict[str, Dict[str, str]] = {}
    for key, shots in scene_rows(manifest, bible):
        ids = [str(s["shot_id"]) for s in shots]
        shas, bad = _hashes(ids, clips)
        unreadable = [i for i in bad if i in clips]
        rec = recorded.get(key) if isinstance(recorded.get(key), dict) else None
        if rec is None or not rec.get("verdict"):
            why = "stale verdict (a kept clip changed)" if rec and rec.get("stale_verdict") else "no verdict recorded"
            out[key] = {"status": "STALE" if rec and rec.get("stale_verdict") else "PENDING", "why": why}
            continue
        verdict = str(rec.get("verdict")).upper()
        if verdict not in VERDICTS:
            out[key] = {"status": "INVALID", "why": f"verdict {rec.get('verdict')!r} is not one of {'/'.join(VERDICTS)}"}
        elif not str(rec.get("evidence") or "").strip() or not str(rec.get("reviewer") or "").strip():
            out[key] = {"status": "INVALID", "why": "a verdict needs evidence (file + cell or timecode) and a reviewer"}
        elif unreadable:
            out[key] = {"status": "INVALID", "why": "a kept clip cannot be read: " + ", ".join(unreadable)}
        elif rec.get("shots") != ids or rec.get("clip_sha256") != shas:
            out[key] = {"status": "STALE", "why": "the shots or a kept clip changed after the review"}
        elif judged and rec.get("trims") != kept_trims(project, ids):
            out[key] = {"status": "STALE", "why": "a kept trim window changed after the review (or none was bound)"}
        else:
            out[key] = {"status": verdict, "why": str(rec.get("evidence"))[:120]}
    return out


def blocking(statuses: Mapping[str, Mapping[str, str]]) -> Dict[str, Dict[str, str]]:
    """The scenes that hold the master: anything but a settled PASS / CUT."""
    return {k: dict(v) for k, v in statuses.items() if v.get("status") not in SETTLED}


# =====================================================================================================================
# WP G8 (``world_rules.gap_g8_v1``, default OFF): the same row review on the APPROVED STILLS, before any video spend.
#
# farmer25_s3 L90: a posture jump (seated -> standing, side swap) between two stills was only seen on the master. Here the
# stills of one scene, in story order, get ONE contact sheet and a recorded verdict file (STILL_ROW_REVIEW.json) that the
# video spec requires. There is no pose detector, so posture is a REQUIRED reviewer field per tile (never guessed by a
# heuristic); the tool only extracts what the shot card itself AUTHORS (``opening_state`` "<Name> sits / stands ...") and
# carries it forward along the row as the expectation the reviewer's tile must match or explain (``note``).
# =====================================================================================================================
G8_FLAG = "gap_g8_v1"
STILL_VERDICT_FILE = "STILL_ROW_REVIEW.json"
STILL_SHEET_DIR = "STILL_ROW_REVIEW"
STILL_SETTLED = SETTLED + ("NOT_REQUIRED",)
POSTURES = ("seated", "standing", "kneeling", "crouching", "lying")
POSTURE_OTHER = ("unseen", "other")        # unseen: back / edge crop hides it; other: needs a note
_POSTURE_WORD = {"seated": r"seated|sits?|sitting|sat", "standing": r"stands?|standing|stood",
                 "kneeling": r"kneel\w*", "crouching": r"crouch\w*|squat\w*", "lying": r"lies|lying|lay"}


def g8_enabled(bible: Any) -> bool:
    """JSON ``true`` only at ``world_rules.gap_g8_v1``."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(G8_FLAG) is True


def authored_posture(shot: Mapping[str, Any], chars: Sequence[Mapping[str, Any]]) -> Dict[str, str]:
    """{character id: posture} the shot card AUTHORS for a person: a name, at most 3 plain words (no punctuation), then
    a posture verb in ``opening_state`` ("Bryce sits on the bench", "Andre stays seated", "Andre stands"). The first
    mention wins. A posture with no such name next to it ("the mug standing on the bench") is not attributed."""
    import re
    from studio_face.characters import is_animal, name_tokens
    text = str(shot.get("opening_state") or "")
    out: Dict[str, str] = {}
    if not text:
        return out
    for c in chars:
        if not isinstance(c, Mapping) or not c.get("id") or is_animal(dict(c)):
            continue
        toks = "|".join(re.escape(t) for t in sorted(name_tokens(dict(c)), key=len, reverse=True))
        if not toks:
            continue
        best: Optional[Tuple[int, str]] = None
        for posture, words in _POSTURE_WORD.items():
            m = re.search(rf"\b(?:{toks})(?:'s)?(?:[ \t]+[\w'-]+){{0,3}}[ \t]+(?:{words})\b", text, re.I)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), posture)
        if best:
            out[str(c["id"])] = best[1]
    return out


def _expected_postures(shots: Sequence[Mapping[str, Any]], chars: Sequence[Mapping[str, Any]]
                       ) -> List[Dict[str, Dict[str, str]]]:
    """Per shot of the row: {character: {"posture", "source"}} = authored on that card, else carried from the latest
    earlier card of the row that authored one. A character nobody authored a posture for has no entry (unknown)."""
    last: Dict[str, Tuple[str, str]] = {}
    rows: List[Dict[str, Dict[str, str]]] = []
    for sh in shots:
        here = authored_posture(sh, chars)
        row: Dict[str, Dict[str, str]] = {}
        listed = [str(c) for c in _in_frame(sh)] + [str(c) for c in (sh.get("characters_present") or [])
                                                    if str(c) not in _in_frame(sh)]
        for cid in listed:
            if cid in here:
                row[cid] = {"posture": here[cid], "source": "authored"}
            elif cid in last:
                row[cid] = {"posture": last[cid][0], "source": f"carried from {last[cid][1]}"}
        for cid, p in here.items():
            last[cid] = (p, str(sh["shot_id"]))
        rows.append(row)
    return rows


def still_pair_facts(a: Mapping[str, Any], b: Mapping[str, Any], exp_a: Mapping[str, Mapping[str, str]],
                     exp_b: Mapping[str, Mapping[str, str]]) -> Dict[str, Any]:
    """``pair_facts`` plus the posture fact: ``same`` | ``differs`` | ``unknown`` for the people in both frames, from
    the authored / carried postures only."""
    facts = pair_facts(a, b)
    shared = sorted(set(_in_frame(a)) & set(_in_frame(b)))
    known = [c for c in shared if c in exp_a and c in exp_b]
    changed = {c: f"{exp_a[c]['posture']}->{exp_b[c]['posture']}" for c in known
               if exp_a[c]["posture"] != exp_b[c]["posture"]}
    facts["posture"] = "unknown" if not known else ("differs" if changed else "same")
    if changed:
        facts["posture_changes"] = changed
    facts["presence_count"] = {"a": len(_in_frame(a)), "b": len(_in_frame(b))}
    return facts


def approved_stills(manifest: Mapping[str, Any], project: Optional[Path] = None) -> Dict[str, Path]:
    """Shot id -> the still (``first_frame_path``) that exists on disk. A relative path resolves inside ``project``
    (the lane resolves the same way), never against the caller's cwd."""
    out: Dict[str, Path] = {}
    for s in manifest.get("shots") or []:
        if not (isinstance(s, dict) and s.get("shot_id") and s.get("first_frame_path")):
            continue
        p = Path(str(s["first_frame_path"]))
        if not p.is_absolute() and project is not None:
            p = Path(project) / p
        if p.is_file():
            out[str(s["shot_id"])] = p
    return out


def _still_image(path: Path):
    from PIL import Image
    try:
        return Image.open(path).convert("RGB")
    except (OSError, ValueError):
        return None


def _still_label(exp: Mapping[str, Mapping[str, Mapping[str, str]]]):
    def label(shot: Mapping[str, Any]) -> str:
        marks = _marks(shot)
        row = exp.get(str(shot["shot_id"]), {})
        who = ",".join(f"{c.split('_')[-1][:6]}:{marks.get(c, '?')[:1].upper()}/{(row.get(c) or {}).get('posture', '?')[:5]}"
                       for c in _in_frame(shot))
        return f"{shot['shot_id']} {str(shot.get('framing') or '')[:8]} {who}".strip()
    return label


def _row_shots(manifest: Mapping[str, Any], stills: Mapping[str, Path], bible: Any
               ) -> List[Tuple[str, List[Dict[str, Any]]]]:
    """The scene rows reduced to the shots that HAVE an approved still (a row with a gap reviews what exists; a still
    that appears later changes the shot list, so the earlier verdict goes STALE)."""
    return [(k, [s for s in shots if str(s["shot_id"]) in stills]) for k, shots in scene_rows(manifest, bible)]


_VERDICT_KEYS = ("verdict", "evidence", "reviewer", "reviewed_at", "self_review", "reviewed_tiles")


def still_row_build(project: Path, manifest: Mapping[str, Any], bible: Any, sheets: bool = True,
                    stills: Optional[Mapping[str, Path]] = None,
                    presence: Optional[Mapping[str, Mapping[str, Any]]] = None) -> Dict[str, Any]:
    """(Re)build the facts + sheet of every still row into ``STILL_ROW_REVIEW.json``. A verdict is kept while the stills
    and the shot list are the ones it reviewed, else it moves to ``stale_verdict``. ``presence`` (the
    ``still_presence`` rows) is copied into each tile's facts so the reviewer sees the UNKNOWNs. Every row with a still
    gets a sheet (a single still can need a review: ``still_row_check`` ``presence``), bound to the still bytes it was
    drawn from (``sheet_still_sha256``) and to its own bytes (``sheet_sha256``)."""
    project = Path(project)
    path = project / STILL_VERDICT_FILE
    if sheets and path.is_file():
        # P1-4: a verdict whose sheet is not current (STALE in `still_row_check`) is demoted ON DISK before any sheet
        # is redrawn at the same path, so a rebuild that stops half way cannot leave it bound to a fresh sheet
        try:   # a verdict file that cannot be read now (e.g. locked) must not be skipped: it may hold a PASS
            old = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise RuntimeError(f"{STILL_VERDICT_FILE} cannot be read ({exc}); no sheet is redrawn over it") from exc
        except ValueError:
            old = {}   # unparseable: no verdict in it can come back
        old = old if isinstance(old, dict) else {}
        moved = False
        for rec in (old.get("scenes") or {}).values():
            if isinstance(rec, dict) and rec.get("verdict") and _sheet_is_current(project, rec) is not None:
                rec["stale_verdict"] = {k: rec.pop(k) for k in _VERDICT_KEYS if k in rec}
                moved = True
        if moved:
            _write(path, old)
    data = _still_row_facts(project, manifest, bible, sheets=sheets, stills=stills, presence=presence)
    project.mkdir(parents=True, exist_ok=True)
    _write(project / STILL_VERDICT_FILE, data)
    return data


def _still_row_facts(project: Path, manifest: Mapping[str, Any], bible: Any, sheets: bool,
                     stills: Optional[Mapping[str, Path]], presence: Optional[Mapping[str, Mapping[str, Any]]]
                     ) -> Dict[str, Any]:
    """The ``still_row_build`` content; writes sheets (``sheets=True``) but never the verdict file. ``sheets=False``
    keeps the previous sheet binding only while it was drawn from the current stills and shot list."""
    path = project / STILL_VERDICT_FILE
    old = _read(path).get("scenes") or {}
    stills = approved_stills(manifest, project) if stills is None else stills
    chars = [c for c in (bible or {}).get("characters") or [] if isinstance(c, dict)]
    scenes: Dict[str, Any] = {}
    for key, shots in _row_shots(manifest, stills, bible):
        ids = [str(s["shot_id"]) for s in shots]
        shas, bad = _hashes(ids, stills)
        exp = _expected_postures(shots, chars)
        exp_by = {ids[i]: exp[i] for i in range(len(ids))}
        tiles: Dict[str, Any] = {}
        for i, s in enumerate(shots):
            t: Dict[str, Any] = {"in_frame": _in_frame(s), "expected_posture": exp[i],
                                 "authored_posture": authored_posture(s, chars), "people_listed": len(_in_frame(s))}
            prow = (presence or {}).get(ids[i])
            if prow:
                t["presence"] = {"status": prow.get("status"), "unknown": prow.get("unknown") or [],
                                 "identified": prow.get("identified") or {}}
            tiles[ids[i]] = t
        rec: Dict[str, Any] = {"shots": ids, "still_sha256": shas, "missing_stills": bad, "tiles": tiles,
                               "pairs": [still_pair_facts(a, b, exp[i], exp[i + 1])
                                         for i, (a, b) in enumerate(zip(shots, shots[1:]))]}
        prev = old.get(key) if isinstance(old.get(key), dict) else {}
        # P1-4: read BEFORE the sheet is redrawn (same path): was the previous verdict bound to a sheet of these bytes?
        prev_bound = bool(prev.get("verdict")) and _sheet_is_current(project, prev) is None
        if sheets and ids:
            sheet = build_sheet(shots, stills, project / STILL_SHEET_DIR / f"{_safe(key)}.jpg",
                                loader=_still_image, label_fn=_still_label(exp_by))
            rec["sheet"] = str(Path(STILL_SHEET_DIR) / f"{_safe(key)}.jpg") if sheet else ""
            if sheet:
                rec.update(sheet_sha256=_sha(sheet), sheet_still_sha256=dict(shas))
        elif not sheets and prev.get("sheet") and prev.get("sheet_still_sha256") == shas and prev.get("shots") == ids:
            rec.update({k: prev.get(k) for k in ("sheet", "sheet_sha256", "sheet_still_sha256")})
        if prev.get("verdict"):
            keep = {k: prev.get(k) for k in _VERDICT_KEYS}
            # kept only when the reviewed shots, stills AND sheet are the current ones: a rebuild never turns a verdict
            # that was not bound to a current sheet (STALE in `still_row_check`) into PASS without a new review
            same_sheet = not rec.get("sheet_sha256") or rec.get("sheet_sha256") == prev.get("sheet_sha256")
            if prev.get("still_sha256") == shas and prev.get("shots") == ids and prev_bound and same_sheet:
                rec.update(keep)
            else:
                rec["stale_verdict"] = keep
        elif prev.get("stale_verdict"):   # stays STALE until a new review records a verdict
            rec["stale_verdict"] = prev["stale_verdict"]
        scenes[key] = rec
    return {"version": VERSION, "scenes": scenes}


def _sheet_is_current(project: Path, rec: Mapping[str, Any]) -> Optional[str]:
    """None when the row's sheet was drawn from the CURRENT still bytes and is still that file; else why not."""
    if not rec.get("sheet") or not rec.get("sheet_sha256"):
        return "no sheet drawn from the current stills"
    if rec.get("sheet_still_sha256") != rec.get("still_sha256"):
        return "the sheet was drawn from other still bytes"
    try:
        if _sha(Path(project) / str(rec["sheet"])) != rec["sheet_sha256"]:
            return "the sheet file changed after it was built"
    except OSError:
        return "the sheet file cannot be read"
    return None


def _tile_conflicts(rec: Mapping[str, Any], tiles: Mapping[str, Any]) -> List[str]:
    """What a PASS would have to explain: a reviewer tile that is incomplete, or disagrees with the authored / carried
    posture or with the number of people the card lists, without a ``note`` on that tile. [] = consistent."""
    problems: List[str] = []
    prev_post: Dict[str, str] = {}
    for sid in rec.get("shots") or []:
        t = tiles.get(sid) if isinstance(tiles.get(sid), Mapping) else None
        if t is None:
            problems.append(f"{sid}: no reviewer tile (people / characters{{side, posture}})")
            continue
        facts = (rec.get("tiles") or {}).get(sid) or {}
        note = str(t.get("note") or "").strip()
        people = t.get("people")
        if isinstance(people, bool) or not isinstance(people, int) or people < 0:
            problems.append(f"{sid}: 'people' must be the number of people you count in the still")
        elif people != facts.get("people_listed") and not note:
            problems.append(f"{sid}: you count {people} people, the card lists {facts.get('people_listed')}: explain in 'note'")
        chars = t.get("characters") if isinstance(t.get("characters"), Mapping) else {}
        for cid in facts.get("in_frame") or []:
            c = chars.get(cid) if isinstance(chars.get(cid), Mapping) else None
            if c is None or not str(c.get("side") or "").strip():
                problems.append(f"{sid}: {cid} needs side (left|center|right|away) from the still")
                continue
            post = str(c.get("posture") or "").strip().lower()
            if post not in POSTURES + POSTURE_OTHER:
                problems.append(f"{sid}: {cid} posture must be one of {'/'.join(POSTURES + POSTURE_OTHER)}")
                continue
            exp = (facts.get("expected_posture") or {}).get(cid) or {}
            if post == "other" and not note:
                problems.append(f"{sid}: {cid} posture 'other' needs a 'note'")
            if post in POSTURES and exp.get("posture") in POSTURES and post != exp["posture"] and not note:
                problems.append(f"{sid}: {cid} is {post} in the still but the cards say {exp['posture']} "
                                f"({exp.get('source')}): RESTAGE, or explain the motivated change in 'note'")
            if post in POSTURES and cid in prev_post and prev_post[cid] != post and exp.get("source") != "authored" and not note:
                problems.append(f"{sid}: {cid} goes {prev_post[cid]}->{post} with no authored posture change: "
                                "RESTAGE, or explain in 'note'")
            if post in POSTURES:
                prev_post[cid] = post
    return problems


def still_row_record(project: Path, manifest: Mapping[str, Any], bible: Any, scene: str, verdict: str, evidence: str,
                     reviewer: str, tiles: Mapping[str, Any], self_review: bool = False,
                     stills: Optional[Mapping[str, Path]] = None) -> Dict[str, Any]:
    """Write one still row's verdict. PASS needs a complete reviewer tile for EVERY still of the row and no unexplained
    posture / people conflict (``_tile_conflicts``); RESTAGE / CUT need evidence only. Any verdict needs the row's sheet
    to be drawn from the CURRENT still bytes (``_sheet_is_current``: a still re-keyed after ``still-row build`` makes
    the reviewed sheet stale). ValueError otherwise, and then nothing is written."""
    verdict = str(verdict or "").upper()
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {'/'.join(VERDICTS)}, got {verdict!r}")
    if not str(evidence or "").strip():
        raise ValueError("evidence is required (sheet file + cell)")
    if not str(reviewer or "").strip() or len(str(reviewer).split()) != 1:
        raise ValueError("reviewer is one token: agent:<name> or human:<id>")
    data = _still_row_facts(Path(project), manifest, bible, sheets=False, stills=stills, presence=None)
    rec = data["scenes"].get(scene)
    if rec is None:
        raise ValueError(f"unknown scene {scene!r}; scenes: {', '.join(data['scenes'])}")
    stale = _sheet_is_current(Path(project), rec)
    if stale:   # the reviewer's tiles / evidence must come from a sheet of the stills that exist NOW
        raise ValueError(f"record refused: {stale} for {scene!r}; run `muse still-row build` and review the new sheet")
    if verdict == "PASS":
        problems = _tile_conflicts(rec, tiles or {})
        if problems:
            raise ValueError("PASS refused: " + "; ".join(problems)[:700])
    rec.pop("stale_verdict", None)
    rec.update(verdict=verdict, evidence=str(evidence).strip(), reviewer=str(reviewer).strip(), reviewed_at=_now(),
               self_review=bool(self_review), reviewed_tiles=dict(tiles or {}))
    _write(Path(project) / STILL_VERDICT_FILE, data)
    return rec


def still_row_check(project: Path, manifest: Mapping[str, Any], bible: Any,
                    stills: Optional[Mapping[str, Path]] = None,
                    presence: Optional[Mapping[str, Mapping[str, Any]]] = None) -> Dict[str, Dict[str, Any]]:
    """{scene: {"status", "why", "shots"}} for the CURRENT stills (nothing is written). A row with fewer than two stills
    has no cut to review (NOT_REQUIRED) unless ``presence`` (shot id -> ``still_presence`` row) has a still of it that is
    not OK (UNKNOWN / HARD): who is in that still is not measured, so it needs a recorded review like any row.
    Otherwise PASS | CUT settled; RESTAGE / PENDING / STALE / INVALID block."""
    project = Path(project)
    recorded = _read(project / STILL_VERDICT_FILE).get("scenes") or {}
    stills = approved_stills(manifest, project) if stills is None else stills
    out: Dict[str, Dict[str, Any]] = {}
    for key, shots in _row_shots(manifest, stills, bible):
        ids = [str(s["shot_id"]) for s in shots]
        unsure = [i for i in ids if presence is not None and i in presence
                  and not (isinstance(presence[i], Mapping) and presence[i].get("status") == "OK")]
        if len(ids) < 2 and not unsure:
            out[key] = {"status": "NOT_REQUIRED", "why": "fewer than two approved stills in this scene", "shots": ids}
            continue
        shas, bad = _hashes(ids, stills)
        rec = recorded.get(key) if isinstance(recorded.get(key), dict) else None
        if rec is None or not rec.get("verdict"):
            stale = bool(rec and rec.get("stale_verdict"))
            why = ("stale still-row verdict (a still or the shot list changed)" if stale
                   else "no still-row verdict recorded")
            if len(ids) < 2:
                why += f" (presence not OK for {', '.join(unsure)}: review the still)"
            out[key] = {"status": "STALE" if stale else "PENDING", "shots": ids, "why": why}
            continue
        verdict = str(rec.get("verdict")).upper()
        if verdict not in VERDICTS:
            out[key] = {"status": "INVALID", "shots": ids, "why": f"verdict {rec.get('verdict')!r} is not one of {'/'.join(VERDICTS)}"}
        elif not str(rec.get("evidence") or "").strip() or not str(rec.get("reviewer") or "").strip():
            out[key] = {"status": "INVALID", "shots": ids, "why": "a verdict needs evidence (sheet + cell) and a reviewer"}
        elif bad:
            out[key] = {"status": "INVALID", "shots": ids, "why": "a still cannot be read: " + ", ".join(bad)}
        elif rec.get("shots") != ids or rec.get("still_sha256") != shas:
            out[key] = {"status": "STALE", "shots": ids, "why": "the shots or a still changed after the review"}
        elif _sheet_is_current(project, rec):   # a verdict not bound to a sheet of these bytes (e.g. recorded pre-r1)
            out[key] = {"status": "STALE", "shots": ids,
                        "why": f"{_sheet_is_current(project, rec)}: run `muse still-row build` and review the new sheet"}
        elif verdict == "PASS" and _tile_conflicts(rec, rec.get("reviewed_tiles") or {}):
            out[key] = {"status": "INVALID", "shots": ids, "why": "PASS without a complete, consistent reviewer tile per still"}
        else:
            out[key] = {"status": verdict, "shots": ids, "why": str(rec.get("evidence"))[:120]}
    return out


def still_row_blocking(statuses: Mapping[str, Mapping[str, Any]], shot_ids: Optional[Iterable[str]] = None
                       ) -> Dict[str, Dict[str, Any]]:
    """The rows that hold the video spend: anything not settled. ``shot_ids`` restricts to the rows containing them."""
    want = set(shot_ids) if shot_ids is not None else None
    return {k: dict(v) for k, v in statuses.items() if v.get("status") not in STILL_SETTLED
            and (want is None or want & set(v.get("shots") or []))}
