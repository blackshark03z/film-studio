"""WP SO2 in-run judge (``world_rules.inrun_judge_v1``; JSON ``true`` only, needs ``inrun_handoff_v1``; default OFF).

One independent visual review per item (never batched: batched LLM judges pass more and depend on position), on evidence
chosen by the failure type:

* ``still``    -- the FLAGGED still next to its cast anchors;
* ``identity`` -- frames and face crops from the take's KEPT window (trim in/out), next to the cast anchors;
* ``dialogue`` -- the spoken line expected, the transcript with word timings and the audio facts, plus kept-window frames;
* ``row``      -- one ordered sheet of a whole scene: per clip the first, middle and last frame of its kept window, so
  both sides of every cut are on the sheet (never the middle frame of the whole clip).

The judge only returns a PROPOSAL bound to what it saw (item id, take SHA-256, trim window, sheet SHA-256; a row also
the ordered shot ids, SHAs and trims). The lock-holding autopilot applies it after re-checking that binding; the Muse
writers (``promote-take --judge-proposal``, ``scene-review record --judge-proposal``) check it again. A reviewer process error, a
timeout or output that is not the strict JSON gives NO verdict: the item stays FLAGGED / INCONCLUSIVE. A PASS needs
every check ``ok``; anything ``fail`` or ``unclear`` is a REJECT, with ONE exception (WP slice2 fixes, so2.2): for a
``still`` or ``identity`` item whose only non-ok check is ``identity`` = ``unclear`` (the face is too small, turned or
blurred to compare; wardrobe / look, stability and content are ok) the verdict is INCONCLUSIVE: recorded, never applied,
the item stays FLAGGED for the agent / Owner. A visible face that differs is ``fail`` = REJECT. A still is judged as the
FIRST FRAME of its shot (opening state), not against the action peak of the card. The default compatibility adapter is read-only Codex. An explicitly configured local reviewer may supply the verdict.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from film_pipeline.agentic import vision_runner

_JUDGE_SHA_LOCK = threading.Lock()
_MAX_JUDGE_SHA_CACHE = 512
_JUDGE_SHA_CACHE: Dict[Tuple[str, int, int, bytes], str] = {}

FLAG = "inrun_judge_v1"
NEEDS_FLAG = "inrun_handoff_v1"
VERSION = 1
PROMPT_VERSION = "so2.2"
KINDS = ("still", "identity", "dialogue", "row")
VERDICTS = ("PASS", "REJECT", "INCONCLUSIVE")   # INCONCLUSIVE is derived from the checks (see parse)
INCONCLUSIVE_KINDS = ("still", "identity")
CHECK_VALUES = ("ok", "fail", "unclear")
SIGNED = "agent:tech-lead (delegated by owner-khoikk03, OWNER_POLICY.md)"
REVIEWER = "agent:tech-lead"          # the one-token reviewer field of SCENE_REVIEW.json
TIMEOUT_S = 240                       # per call; a timeout is "no verdict", never a PASS
MAX_SHEET_W = 1280
TRIM_TOL_S = 0.011                    # trim windows are rounded to 2 decimals in the QC record
WINDOW_FRAMES = 6                     # identity / dialogue frames sampled inside the kept window
EDGE_S = 0.05                         # first / last row frame sit this far inside the kept window
JUDGEABLE_DEFECTS = {"identity": ("DEFECT_IDENTITY_INCONCLUSIVE", "DEFECT_FACE_IDENTITY_DRIFT")}
# Dialogue proposals are ADVISORY in v1: the judge reads the STT text, it cannot hear whether a name was misspoken or
# misheard (G-JUDGE S053: it called "Holden" -> "holding" a recogniser slip and passed the take). A
# DEFECT_DIALOGUE_MISMATCH take is therefore never released by the judge (judge_kinds returns [] for it).
ADVISORY_KINDS = ("dialogue",)

CHECKS = {
    "still": ("identity", "look", "content", "artifacts"),
    "identity": ("identity", "stable", "look"),
    "dialogue": ("words", "speaker", "audio"),
    "row": ("order", "continuity", "identity", "relations"),
}

_COMMON = """You are the film's tech-lead reviewer. Judge ONE item from the evidence below and the attached image.
Answer with ONE JSON object and nothing else:
{{"verdict": "PASS" or "REJECT", "checks": {{{checks}}}, "evidence": "<= 2 sentences naming what you saw, with tile labels"}}
Each check is "ok", "fail" or "unclear". PASS only when EVERY check is "ok"; when a check is "fail" or "unclear",
or the image does not show what the check needs, the verdict is REJECT. Never guess in favour of the item.
"""

_TASK = {
    "still": """Item: keyframe still {item} of a live-action drama.
Tiles: "STILL" is the image under review; "ANCHOR <name>" tiles are the approved look of each cast member.
Shot card: {card}
checks:
- identity: every cast member visible in STILL is the same person as their ANCHOR (face, age, build, skin, hair).
- look: wardrobe and props agree with the anchors and the shot card.
- content: the staging matches the shot card's OPENING state (see below).
- artifacts: no extra or missing limbs, melted faces, readable invented text, watermarks or duplicated people.
STILL is the FIRST FRAME of a video shot: the action the card describes has NOT happened yet. Judge "content" against the
OPENING state (who is in frame, where they stand, what they hold, which way they face, what is about to start), not
against the action peak or the end of the card: a fist not yet raised, a walk or entrance not yet begun is "ok". It is
"fail" only when who / where / props / screen side contradict the opening, or the action has already finished.
For "identity": "unclear" = a face too small, turned away or blurred to compare with its ANCHOR; "fail" = a face you can
see clearly that is a different person. When identity is "unclear" still judge look, content and artifacts honestly:
if identity is the ONLY check that is not "ok", the verdict is INCONCLUSIVE (handed to the agent), never PASS.""",
    "identity": """Item: video take of shot {item}; only its KEPT window {trim} s is judged.
Tiles: "ANCHOR <name>" = approved look of each cast member; "KF" = the take's first-frame still; "t=<s>" tiles are
frames of the kept window; "face t=<s>" tiles are face crops of those frames. The face gate flagged: {why}.
Shot card: {card}
checks:
- identity: the person on screen in EVERY kept-window frame is the same person as the ANCHOR (not a look-alike,
  not another age or build). A face too small, turned or blurred to tell is "unclear", not "ok".
- stable: the face does not morph or change into someone else inside the window.
- look: wardrobe, hair and props stay those of the anchor / KF.
"unclear" identity = a face too small, turned away or blurred to compare; "fail" = a face you can see clearly that is
a different person or morphs. When identity is "unclear" but the wardrobe, hair and props match the anchor / KF and
"stable" and "look" are "ok", the verdict is INCONCLUSIVE (handed to the agent), never PASS. If identity is the only
check that is not "ok", use that verdict; any other "fail" or "unclear" is a REJECT.""",
    "dialogue": """Item: dialogue take of shot {item}; only its KEPT window {trim} s is used in the film.
Expected spoken line (stage directions removed): {expected}
Full script field (may hold stage directions that are NOT spoken): {script}
Speaker: {speaker}
Transcript of the take (speech recogniser): {transcript}
Word timings (s): {words}
Audio facts: {audio}
Tiles: "t=<s>" frames of the kept window.
checks:
- words: the transcript says the expected line with the same meaning (small recogniser slips on names or
  homophones are ok; a different, missing or extra sentence is "fail").
- speaker: the speech sits inside the kept window and nothing suggests another character is the one speaking.
- audio: no stray speech, no cut-off word at the window edges, no silence where the line should be.""",
    "row": """Item: scene row {item}, the kept takes of one scene in story order, as they will be cut together.
Tiles: per shot, one line of three frames: "<shot> IN" (first kept frame), "<shot> MID", "<shot> OUT" (last kept
frame). Each cut is between one shot's OUT tile and the next shot's IN tile.
Shots: {card}
checks:
- order: the action reads in this order; no shot repeats or undoes the previous one.
- continuity: across every cut, positions, screen direction, wardrobe, props in hand and light agree
  (a prop that moves hands or a person who jumps sides without a shown reason is "fail").
- identity: each character is the same person in every shot.
- relations: who speaks to whom, who listens, where they look and what stands between them read the same across
  the cuts.""",
}


# ---- flag ------------------------------------------------------------------------------------------------------------
def enabled(bible: Any) -> bool:
    """True only for JSON ``true`` on both ``inrun_judge_v1`` and ``inrun_handoff_v1`` (SO1) in world_rules."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True and rules.get(NEEDS_FLAG) is True


def codex_model() -> str:
    """The model the Codex CLI runs (its config ``model =``); ``codex-default`` when it cannot be read."""
    try:
        cfg = (Path.home() / ".codex" / "config.toml").read_text(encoding="utf-8")
    except OSError:
        return "codex-default"
    m = re.search(r'(?m)^\s*model\s*=\s*"([^"]+)"', cfg)
    return m.group(1) if m else "codex-default"


# ---- small helpers ---------------------------------------------------------------------------------------------------
def sha256_file(path: Path) -> str:
    p = Path(path)
    skey: Optional[Tuple[str, int, int, bytes]] = None
    try:
        st = p.stat()
        size = int(st.st_size)
        with open(p, "rb") as fh:
            head = fh.read(8192)
            if size > 8192:
                fh.seek(max(0, size - 8192))
                tail = fh.read(8192)
            else:
                tail = b""
        sig = hashlib.blake2b(head + tail, digest_size=12).digest()
        skey = (os.path.normcase(str(p.resolve())), int(st.st_mtime_ns), size, sig)
    except OSError:
        skey = None
    if skey is not None:
        with _JUDGE_SHA_LOCK:
            hit = _JUDGE_SHA_CACHE.get(skey)
            if hit is not None:
                return hit
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if skey is not None:
        with _JUDGE_SHA_LOCK:
            if len(_JUDGE_SHA_CACHE) >= _MAX_JUDGE_SHA_CACHE:
                _JUDGE_SHA_CACHE.pop(next(iter(_JUDGE_SHA_CACHE)))
            _JUDGE_SHA_CACHE[skey] = digest
    return digest


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def trim_of(record: Optional[Mapping[str, Any]]) -> Optional[List[float]]:
    """``[trim_in_s, trim_out_s]`` of a QC record (pinned window first), None when it has none."""
    rec = record if isinstance(record, Mapping) else {}
    pin = rec.get("pin") if isinstance(rec.get("pin"), Mapping) else {}
    if _num(pin.get("trim_in_s")) is not None and _num(pin.get("trim_out_s")) is not None:
        return [round(float(pin["trim_in_s"]), 3), round(float(pin["trim_out_s"]), 3)]
    tw = (rec.get("metrics") or {}).get("trim_window") if isinstance(rec.get("metrics"), Mapping) else None
    if isinstance(tw, Mapping) and _num(tw.get("trim_in_s")) is not None and _num(tw.get("trim_out_s")) is not None:
        return [round(float(tw["trim_in_s"]), 3), round(float(tw["trim_out_s"]), 3)]
    return None


def same_trim(a: Any, b: Any, tol: float = TRIM_TOL_S) -> bool:
    try:
        return len(a) == 2 and len(b) == 2 and all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))
    except (TypeError, ValueError):
        return False


def pin_releases(defects: Sequence[Any], stamps: Any) -> bool:
    """A judge pin (``pin.judge`` = the stamps of the PASSes it was promoted on) accepts an engine reject only while
    every defect is one the judge may release AND a PASS stamp of that kind is on the pin: a later QC that finds
    another defect (hard cut, dialogue, ...) is never turned into PASS by an earlier identity verdict."""
    need = judge_kinds(defects)
    have = {s.get("kind") for s in (stamps or []) if isinstance(s, Mapping) and s.get("verdict") == "PASS"}
    return bool(need) and all(k in have for k in need)


def _inside(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def judge_kinds(defects: Sequence[Any]) -> List[str]:
    """The take judge kinds a QC defect list needs ([] when any defect is outside what the judge may release)."""
    kinds: List[str] = []
    for d in defects or []:
        k = next((k for k, codes in JUDGEABLE_DEFECTS.items() if any(str(d).startswith(c) for c in codes)), None)
        if k is None:
            return []
        if k not in kinds:
            kinds.append(k)
    return kinds


def spoken_line(script: str) -> str:
    """The words meant to be spoken: the quoted part(s) of a dialogue field that also holds stage directions."""
    text = str(script or "")
    quoted = re.findall(r'["“]([^"”]+)["”]', text)
    return " ".join(q.strip() for q in quoted if q.strip()) or text.strip()


# ---- images ----------------------------------------------------------------------------------------------------------
def frames_at(clip: Path, times: Sequence[float]):
    """``[(t, PIL RGB image or None)]`` for each time (seconds) of ``clip``.

    Uses one forward ``cap.grab()`` pass across unique sorted frame indices so H.264 GOPs are never decoded multiple times.
    """
    if not times:
        return []
    import cv2
    from PIL import Image
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        return [(float(t), None) for t in times]
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        req_indices = [max(0, min(int(round(float(t) * fps)), max(0, n - 1))) for t in times]
        uniq_sorted = sorted(set(req_indices))
        decoded_by_idx: Dict[int, Any] = {}
        first_idx = uniq_sorted[0]
        last_idx = uniq_sorted[-1]
        if first_idx > 0:
            cap.set(cv2.CAP_PROP_POS_FRAMES, first_idx)
        wanted = set(uniq_sorted)
        cur = first_idx
        while cur <= last_idx and cap.grab():
            if cur in wanted:
                ok, frame = cap.retrieve()
                if ok and frame is not None:
                    decoded_by_idx[cur] = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            cur += 1
        return [(float(t), decoded_by_idx.get(idx)) for t, idx in zip(times, req_indices)]
    finally:
        cap.release()


def window_times(trim: Sequence[float], n: int = WINDOW_FRAMES) -> List[float]:
    a, b = float(trim[0]), float(trim[1])
    if b - a <= 2 * EDGE_S or n < 2:
        return [round((a + b) / 2, 3)]
    a, b = a + EDGE_S, b - EDGE_S
    return [round(a + (b - a) * k / (n - 1), 3) for k in range(n)]


def face_crops(img) -> list:
    """Up to two largest face crops (with margin) of a PIL image; [] when the detector is unavailable."""
    try:
        import numpy as np
        from studio_face.backend import detect_faces
        bgr = np.asarray(img)[:, :, ::-1].copy()
        boxes = sorted(detect_faces(bgr, min_score=0.6), key=lambda b: -b.h)[:2]
    except Exception:   # noqa: BLE001 - evidence only: no crop is shown, the frames still are
        return []
    out = []
    for b in boxes:
        m = 0.35 * b.h
        box = (max(0, int(b.x - m)), max(0, int(b.y - m)), min(img.width, int(b.x + b.w + m)),
               min(img.height, int(b.y + b.h + m)))
        if box[2] - box[0] >= 12 and box[3] - box[1] >= 12:
            out.append(img.crop(box))
    return out


def _open(path: Path):
    from PIL import Image
    try:
        with Image.open(path) as im:
            return im.convert("RGB")
    except Exception:   # noqa: BLE001
        return None


def compose(rows: Sequence[Sequence[Tuple[Any, str]]], out: Path, max_w: int = MAX_SHEET_W, label_h: int = 26) -> Path:
    """One labelled contact sheet (width <= ``max_w``): ``rows`` of ``(PIL image or None, label)`` tiles."""
    from PIL import Image, ImageDraw
    cols = max(1, max((len(r) for r in rows), default=1))
    tw = max_w // cols
    heights = []
    for r in rows:
        hs = [int(tw * im.height / im.width) for im, _ in r if im is not None and im.width]
        heights.append(min(max(hs) if hs else int(tw * 9 / 16), int(tw * 1.4)))
    sheet = Image.new("RGB", (tw * cols, sum(h + label_h for h in heights) or 1), (18, 22, 30))
    draw = ImageDraw.Draw(sheet)
    y = 0
    for r, th in zip(rows, heights):
        for c, (im, label) in enumerate(r):
            x = c * tw
            if im is not None:
                fit = im.copy()
                fit.thumbnail((tw, th))
                sheet.paste(fit, (x + (tw - fit.width) // 2, y + (th - fit.height) // 2))
            else:
                draw.rectangle([x, y, x + tw - 1, y + th - 1], fill=(60, 60, 60))
                draw.text((x + 8, y + th // 2), "unreadable", fill=(235, 235, 235))
            draw.text((x + 6, y + th + 6), str(label)[:40], fill=(235, 240, 245))
        y += th + label_h
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, quality=88)
    return out


def _anchor_tiles(anchors: Mapping[str, Path]) -> List[Tuple[Any, str]]:
    return [(_open(Path(p)), f"ANCHOR {name.replace('CHAR_', '')[:14]}") for name, p in anchors.items()]


def _evidence(tiles: Sequence[Tuple[Any, str]]) -> None:
    """A judged tile that does not decode is no evidence: no sheet, no call (an "unreadable" tile still reads as a
    sheet, and a blind judge still answers)."""
    bad = [label for im, label in tiles if im is None]
    if bad:
        raise ValueError(f"SHEET_TILE_UNREADABLE: {', '.join(bad)[:120]}")


def still_sheet(still: Path, anchors: Mapping[str, Path], out: Path) -> Path:
    tile = [(_open(still), "STILL")]
    _evidence(tile)
    return compose([tile, _anchor_tiles(anchors)] if anchors else [tile], out)


def take_sheet(clip: Path, trim: Sequence[float], anchors: Mapping[str, Path], out: Path, *,
               keyframe: Optional[Path] = None, crops: bool = True) -> Path:
    frames = frames_at(clip, window_times(trim))
    rows: List[List[Tuple[Any, str]]] = []
    head = _anchor_tiles(anchors) + ([(_open(keyframe), "KF")] if keyframe else [])
    if head:
        rows.append(head)
    _evidence([(im, f"t={t:.2f}") for t, im in frames])
    rows += [[(im, f"t={t:.2f}") for t, im in frames[:3]], [(im, f"t={t:.2f}") for t, im in frames[3:]]]
    if crops:
        faces = [(c, f"face t={t:.2f}") for t, im in frames if im is not None for c in face_crops(im)[:1]]
        if faces:
            rows.append(faces[:6])
    return compose([r for r in rows if r], out)


def row_sheet(items: Sequence[Mapping[str, Any]], out: Path) -> Path:
    """``items`` = ``[{"shot_id", "clip", "trim": [in, out]}]`` in story order: one line per clip (IN, MID, OUT of its
    kept window) so both sides of every cut are on the sheet."""
    rows = []
    for it in items:
        a, b = float(it["trim"][0]), float(it["trim"][1])
        ts = [a + EDGE_S, (a + b) / 2, max(a + EDGE_S, b - EDGE_S)]
        fr = frames_at(Path(it["clip"]), ts)
        rows.append([(im, f"{it['shot_id']} {tag} t={t:.2f}") for (t, im), tag in zip(fr, ("IN", "MID", "OUT"))])
        _evidence(rows[-1])
    return compose(rows, out)


# ---- prompt / parse --------------------------------------------------------------------------------------------------
def build_prompt(kind: str, item: str, facts: Mapping[str, Any]) -> str:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    checks = ", ".join(f'"{c}": "ok|fail|unclear"' for c in CHECKS[kind])
    fields = {k: (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)) for k, v in facts.items()}
    task = _TASK[kind].format(item=item, **{k: fields.get(k, "n/a") for k in
                                            ("card", "trim", "why", "expected", "script", "speaker", "transcript",
                                             "words", "audio")})
    return _COMMON.format(checks=checks) + "\n" + task + "\n"


def prompt_sha(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _no_duplicate_keys(pairs: List[Any]) -> Dict[str, Any]:
    """``json.loads`` hook: a repeated key is an ambiguous answer (the last one would silently win): no verdict."""
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def parse(text: Optional[str], kind: str) -> Optional[Dict[str, Any]]:
    """The strict verdict object, or None (no verdict) for anything else. A PASS with a check that is not ``ok`` is
    turned into a REJECT (the rule in the prompt), never kept as a PASS. The verdict follows the checks: a still / identity
    item whose only non-ok check is an ``unclear`` identity is INCONCLUSIVE whatever the model wrote."""
    if not isinstance(text, str) or not text.strip():
        return None
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s).strip()
    # the whole answer must be the one JSON object: text around it ("Unable to judge. Example: {...}") is no verdict
    if not (s.startswith("{") and s.endswith("}")):
        return None
    try:
        obj = json.loads(s, object_pairs_hook=_no_duplicate_keys)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    verdict = str(obj.get("verdict") or "").strip().upper()
    checks = obj.get("checks")
    evidence = str(obj.get("evidence") or "").strip()
    if verdict not in VERDICTS or not isinstance(checks, dict) or not evidence:
        return None
    want = CHECKS[kind]
    norm = {c: str(checks.get(c) or "").strip().lower() for c in want}
    if any(v not in CHECK_VALUES for v in norm.values()):
        return None
    not_ok = [c for c, v in norm.items() if v != "ok"]
    # a check the rubric does not name is still a statement of the model: anything but ok (a problem it saw) blocks a PASS
    not_ok += [str(c) for c, v in checks.items() if c not in norm and str(v or "").strip().lower() != "ok"]
    if kind in INCONCLUSIVE_KINDS and not_ok == ["identity"] and norm["identity"] == "unclear":
        # an unreadable face with look / content / stability ok: not a wrong person, not a pass. Never applied.
        return {"verdict": "INCONCLUSIVE", "checks": norm, "evidence": evidence[:600]}
    if verdict == "PASS" and not not_ok:
        return {"verdict": "PASS", "checks": norm, "evidence": evidence[:600]}
    forced = verdict != "REJECT"   # a PASS / INCONCLUSIVE that the checks do not support is turned into a REJECT
    return {"verdict": "REJECT", "checks": norm, "evidence": evidence[:600], **({"forced_reject": True} if forced else {})}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def judge(kind: str, item: str, sheet: Path, facts: Mapping[str, Any], bound: Mapping[str, Any], *,
          runner: Optional[Callable[..., Optional[str]]] = None, timeout: int = TIMEOUT_S) -> Dict[str, Any]:
    """One visual review on one item. Always returns a proposal; ``verdict`` is None when the call failed, timed out or its
    output was not the strict JSON (the item then stays FLAGGED / INCONCLUSIVE). Never raises on a runner failure."""
    external = runner is None and vision_runner.configured()
    provenance = {}
    if runner is not None:
        provenance = {"backend": "callable", "model": "injected-runner", "model_source": "unreported"}
    elif not external:
        provenance = {"backend": "codex", "model": codex_model(), "model_source": "configured_default"}
        from .take_chaining import codex_text   # read-only sandbox, Codex only; a non-zero exit is no verdict

        def runner(p: str, image: Optional[Path] = None, timeout: int = TIMEOUT_S) -> Optional[str]:
            return codex_text(p, image=image, timeout=timeout, require_rc0=True)
    prompt = build_prompt(kind, item, facts)
    img = Path(os.path.abspath(sheet))   # never a relative path: Codex runs in a temp cwd and would see no image
    # the sheet is hashed BEFORE the call and again after it: a sheet rewritten while Codex reads it is no verdict
    sheet_sha = sha256_file(img) if img.is_file() else ""
    refused = "" if sheet_sha else "SHEET_MISSING"
    if sheet_sha and _open(img) is None:
        refused = "SHEET_UNREADABLE"   # a sheet that does not decode is never sent (a blind judge still answers)
    t0 = time.monotonic()
    raw: Optional[str] = None
    if not refused:
        try:
            if external:
                reply = vision_runner.review(prompt, [img], timeout=timeout)
                if reply is not None:
                    raw, provenance = reply
            else:
                raw = runner(prompt, image=img, timeout=timeout)
        except Exception:   # noqa: BLE001 - a runner error is "no verdict"
            raw = None
    latency = round(time.monotonic() - t0, 1)
    no_output = "REVIEWER_NO_OUTPUT" if external else "CODEX_NO_OUTPUT"
    got = parse(raw, kind) if not refused else None
    changed = not refused and (sha256_file(img) if img.is_file() else "") != sheet_sha
    if changed:
        got = None
    return {
        "version": VERSION, "flag": FLAG, "kind": kind, "item": item, "at": _now(),
        "status": "OK" if got else "NO_VERDICT",
        "verdict": got["verdict"] if got else None,
        "checks": got["checks"] if got else {},
        "evidence": got["evidence"] if got else "",
        **({"forced_reject": True} if got and got.get("forced_reject") else {}),
        "reason": "" if got else (refused or ("SHEET_CHANGED" if changed else no_output if not raw
                                              else "UNPARSEABLE")),
        "latency_s": latency,
        "bound": {**dict(bound), "sheet_sha256": sheet_sha},
        "judge": {**provenance, "prompt_version": PROMPT_VERSION, "prompt_sha256": prompt_sha(prompt)},
        "sheet": str(sheet),
    }


# ---- the binding re-check (shared verdict check for SO2 items) ---------------------------------------------------------
def bound_ok(proposal: Any, *, kind: str, item: str, take_sha256: str = "", trim: Any = None,
             shots: Optional[Sequence[str]] = None, shas: Optional[Mapping[str, str]] = None,
             trims: Optional[Mapping[str, Any]] = None) -> Tuple[bool, str]:
    """(ok, why). ok only for a signed-able judge PASS whose binding is the item as it is NOW: same kind and id, and
    for a take the same SHA-256 and trim window; for a row the same ordered shots, SHAs and trims. A proposal without
    a binding (legacy / hand-written) is never ok."""
    if not isinstance(proposal, Mapping) or proposal.get("flag") != FLAG:
        return False, "NOT_A_JUDGE_PROPOSAL"
    if kind in ADVISORY_KINDS:
        return False, "JUDGE_ADVISORY_ONLY"
    if proposal.get("verdict") != "PASS" or proposal.get("status") != "OK":
        return False, "JUDGE_NOT_PASS"
    b = proposal.get("bound")
    if not isinstance(b, Mapping) or proposal.get("kind") != kind or str(proposal.get("item")) != str(item):
        return False, "JUDGE_WRONG_ITEM"
    j = proposal.get("judge") if isinstance(proposal.get("judge"), Mapping) else {}
    if not j.get("prompt_sha256") or not j.get("model") or not b.get("sheet_sha256") or not vision_runner.valid_record(j):
        return False, "JUDGE_UNSIGNED"
    # a proposal read from disk is re-checked against the strict rule: every check of its kind "ok", no forced REJECT
    checks = proposal.get("checks") if isinstance(proposal.get("checks"), Mapping) else {}
    if proposal.get("forced_reject") or not all(str(checks.get(c) or "") == "ok" for c in CHECKS.get(kind, ("?",))) \
            or not str(proposal.get("evidence") or "").strip():
        return False, "JUDGE_NOT_PASS"
    # the verdict is bound to the evidence bytes it was given: the sheet must still be there, unchanged
    sheet = Path(str(proposal.get("sheet") or ""))
    if not str(proposal.get("sheet") or "") or not sheet.is_file() or sha256_file(sheet) != b.get("sheet_sha256"):
        return False, "JUDGE_SHEET_MISMATCH"
    if kind == "row":
        if list(b.get("shots") or []) != list(shots or []) or dict(b.get("shas") or {}) != dict(shas or {}):
            return False, "JUDGE_STALE_ROW"
        cur = dict(trims or {})
        got = b.get("trims") if isinstance(b.get("trims"), Mapping) else {}
        if set(got) != set(cur) or not all(same_trim(got[k], cur[k]) for k in cur):
            return False, "JUDGE_STALE_TRIM"
        return True, ""
    if not take_sha256 or b.get("take_sha256") != take_sha256:
        return False, "JUDGE_STALE_SHA"
    if kind in ("identity", "dialogue") and not same_trim(b.get("trim"), trim):
        return False, "JUDGE_STALE_TRIM"
    return True, ""


def read_proposal(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def proposal_sha(proposal: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(proposal, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def stamp(proposal: Mapping[str, Any]) -> Dict[str, Any]:
    """What a writer records next to an applied judge verdict (model, prompt, sheet, binding, signature)."""
    b = proposal.get("bound") if isinstance(proposal.get("bound"), Mapping) else {}
    j = proposal.get("judge") if isinstance(proposal.get("judge"), Mapping) else {}
    out = {"kind": proposal.get("kind"), "verdict": proposal.get("verdict"), "model": j.get("model"),
           "prompt_version": j.get("prompt_version"), "prompt_sha256": j.get("prompt_sha256"),
           "sheet_sha256": b.get("sheet_sha256"), "take_sha256": b.get("take_sha256"), "trim": b.get("trim"),
           "evidence": str(proposal.get("evidence") or "")[:300], "signed": SIGNED,
           "proposal_sha256": proposal_sha(proposal)}
    out.update({k: j[k] for k in ("backend", "model_source", "request_id", "reviewer_schema") if k in j})
    if proposal.get("kind") == "row":
        out.update(shots=b.get("shots"), shas=b.get("shas"), trims=b.get("trims"))
    return out


# ---- project facts (read-only) ---------------------------------------------------------------------------------------
def _load(path: Path, default: Any) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _list(v: Any) -> List[Any]:
    if isinstance(v, list):
        return v
    if isinstance(v, str) and v.strip().startswith("["):
        try:
            import ast
            x = ast.literal_eval(v)
            return x if isinstance(x, list) else []
        except (ValueError, SyntaxError):
            return []
    return []


def _shot(manifest: Mapping[str, Any], ident: str) -> Dict[str, Any]:
    shots = {str(s.get("shot_id")): s for s in manifest.get("shots") or [] if isinstance(s, dict)}
    base = ident[3:] if ident.startswith("KF_") else ident
    for key in (ident, base, base.split("__")[0]):
        if key in shots:
            return dict(shots[key])
    return {}


def cast_anchors(project: Path, shot: Mapping[str, Any]) -> Dict[str, Path]:
    d = Path(project) / "assets" / "anchors"
    out: Dict[str, Path] = {}
    for c in _list(shot.get("characters_present")) or [shot.get("primary_character_id")]:
        if c and (d / f"{c}.png").is_file():
            out[str(c)] = d / f"{c}.png"
    return out


def shot_card(shot: Mapping[str, Any]) -> str:
    opening = str(shot.get("opening_state") or "").strip()[:200]   # so2.2: a still is judged against the OPENING state
    return (f"{shot.get('framing')}; cast {_list(shot.get('characters_present'))}; action: "
            f"{str(shot.get('action_summary') or '')[:260]}; wardrobe: {str(shot.get('wardrobe_resolved') or '')[:140]}; "
            f"light: {shot.get('lighting_mood')}" + (f"; opening: {opening}" if opening else ""))


def take_record(audit: Mapping[str, Any], sid: str, clip: Optional[Path] = None) -> Dict[str, Any]:
    """The audit record of the take to judge: the shot's record, or the candidate whose clip is ``clip``."""
    psq = audit.get("per_shot_qc") if isinstance(audit.get("per_shot_qc"), Mapping) else {}
    rec = psq.get(sid)
    rec = dict(rec) if isinstance(rec, Mapping) else {}
    if clip is None:
        return rec
    want = str(Path(clip).resolve()).lower()

    def same(raw: Any) -> bool:
        return bool(raw) and str(Path(str(raw)).resolve()).lower() == want
    if same(rec.get("clip_path")) or same(rec.get("source_clip_path")):
        return rec
    return next((dict(c) for c in rec.get("candidates") or [] if isinstance(c, Mapping)
                 and (same(c.get("clip_path")) or same(c.get("candidate_path")))), {})


def record_candidate(rec: Mapping[str, Any]) -> Dict[str, Any]:
    """The candidate entry of the shot's current take (what ``promote-take`` re-checks: its own defects, SHA-256 and
    kept window), or {} when the record lists none for that clip."""
    def key(raw: Any) -> str:
        return str(Path(str(raw)).resolve()).lower() if raw else ""
    mine = {key(rec.get(k)) for k in ("clip_path", "source_clip_path", "candidate_path")} - {""}
    hits = [dict(c) for c in rec.get("candidates") or [] if isinstance(c, Mapping)
            and ({key(c.get("clip_path")), key(c.get("candidate_path"))} & mine)]
    same = [c for c in hits if rec.get("sha256") and c.get("sha256") == rec.get("sha256")]
    return (same or hits or [{}])[0]


def defects_of(rec: Mapping[str, Any]) -> List[str]:
    return [str(d) for d in (rec.get("qc_defects") or rec.get("defects") or [])]


def row_facts(project: Path, manifest: Mapping[str, Any], bible: Any, scene: str):
    """(shot ids, {shot: clip}, {shot: sha256}, {shot: [in, out]}) of one scene row's kept takes, or a refusal code."""
    from . import scene_row_review as SR
    rows = dict(SR.scene_rows(manifest, bible))
    if scene not in rows:
        return "JUDGE_UNKNOWN_SCENE"
    ids = [str(s["shot_id"]) for s in rows[scene]]
    clips = SR.kept_clips(Path(project))
    if not ids or any(i not in clips for i in ids):
        return "JUDGE_ROW_INCOMPLETE"
    trims = SR.kept_trims(Path(project), ids)
    if any(t is None for t in trims.values()):
        return "JUDGE_ROW_NO_TRIM"
    shas, bad = SR._hashes(ids, clips)
    if bad:
        return "JUDGE_ROW_INCOMPLETE"
    return ids, {i: clips[i] for i in ids}, shas, trims


def judge_project(project: Path, kind: str, item: str, out: Path, *, still: Optional[Path] = None,
                  clip: Optional[Path] = None, runner: Optional[Callable[..., Optional[str]]] = None,
                  timeout: int = TIMEOUT_S) -> Dict[str, Any]:
    """Build the evidence of one item of a Muse project, judge it and write the proposal to ``out`` (sheet next to it).
    Read-only on the project. {"ok", "code", ...}; ``code`` JUDGED (see ``status`` / ``verdict``) or a refusal."""
    project, out = Path(project), Path(out)
    bible = _load(project / "story_bible.json", {})
    if not enabled(bible):
        return {"ok": False, "code": "JUDGE_FLAG_OFF", "reason": f"world_rules.{FLAG} and {NEEDS_FLAG} must be true"}
    if kind not in KINDS:
        return {"ok": False, "code": "USAGE", "reason": f"kind must be one of {KINDS}"}
    sheet = out.with_suffix(".jpg")
    if out.suffix != ".json" or _inside(out, project) and out.parent.name != "judge":
        return {"ok": False, "code": "JUDGE_BAD_OUT", "reason": "--out must be a .json outside the project "
                                                                 "(or in a judge/ folder)"}
    prev = read_proposal(out) if out.exists() else {"flag": FLAG}
    if not isinstance(prev, dict) or prev.get("flag") != FLAG:
        return {"ok": False, "code": "JUDGE_BAD_OUT", "reason": "--out would overwrite a file that is not a judge proposal"}
    inputs = [Path(x).resolve() for x in (still, clip) if x is not None]
    own = bool(prev.get("sheet")) and Path(str(prev["sheet"])).resolve() == sheet.resolve()
    if sheet.resolve() in inputs or (sheet.exists() and not own):
        return {"ok": False, "code": "JUDGE_BAD_OUT", "reason": "the sheet next to --out would overwrite an input or "
                                                                 "a file this judge did not write"}
    manifest = _load(project / "shots_manifest.json", {})
    out.parent.mkdir(parents=True, exist_ok=True)
    if kind == "still":
        if still is None or not Path(still).is_file():
            return {"ok": False, "code": "JUDGE_NO_STILL", "reason": "--still must be the take image"}
        shot = _shot(manifest, item)
        still_sheet(Path(still), cast_anchors(project, shot), sheet)
        facts: Dict[str, Any] = {"card": shot_card(shot)}
        bound: Dict[str, Any] = {"kind": kind, "item": item, "take_sha256": sha256_file(Path(still)),
                                 "path": str(still)}
    elif kind in ("identity", "dialogue"):
        audit = _load(project / "qc_audit_report.json", {})
        rec = take_record(audit, item, clip)
        if clip is None and rec:
            rec = record_candidate(rec) or rec   # promote-take re-checks the candidate, so judge exactly that one
        raw = rec.get("source_clip_path") or rec.get("clip_path") or clip
        take = rec.get("clip_path") or rec.get("candidate_path") or raw   # the path promote-take is given
        if not rec or not raw or not Path(str(raw)).is_file():
            return {"ok": False, "code": "JUDGE_NO_TAKE", "reason": f"no audited take of {item} on disk"}
        path = Path(str(raw))
        sha = sha256_file(path)
        if rec.get("sha256") and rec["sha256"] != sha:
            return {"ok": False, "code": "JUDGE_CLIP_CHANGED", "reason": "the clip no longer matches its audit sha256"}
        need = judge_kinds(defects_of(rec)) if kind not in ADVISORY_KINDS else (
            [kind] if any(str(d).startswith("DEFECT_DIALOGUE_MISMATCH") for d in defects_of(rec)) else [])
        if kind not in need:
            return {"ok": False, "code": "JUDGE_NOT_APPLICABLE",
                    "reason": f"the take's defects are not all judgeable, or none is a {kind} defect"}
        trim = trim_of(rec)
        if trim is None or trim[1] - trim[0] < 1.0:
            return {"ok": False, "code": "JUDGE_NO_TRIM", "reason": "the take has no kept window of >= 1 s"}
        shot = _shot(manifest, item)
        m = rec.get("metrics") if isinstance(rec.get("metrics"), Mapping) else {}
        facts = {"card": shot_card(shot), "trim": f"{trim[0]:.2f}-{trim[1]:.2f}"}
        if kind == "identity":
            facts["why"] = next((d for d in defects_of(rec) if "IDENTITY" in d), "")[:200]
            ff = shot.get("first_frame_path")
            kf = Path(str(ff)) if ff and Path(str(ff)).is_file() else None
            take_sheet(path, trim, cast_anchors(project, shot), sheet, keyframe=kf)
        else:
            dq = m.get("dialogue_qc") if isinstance(m.get("dialogue_qc"), Mapping) else {}
            al = m.get("audio_lipsync") if isinstance(m.get("audio_lipsync"), Mapping) else {}
            script = str(shot.get("dialogue") or "")
            facts.update(expected=spoken_line(script), script=script, speaker=shot.get("speaker"),
                         transcript=dq.get("transcript"),
                         words=[(w.get("word"), _num(w.get("start")), _num(w.get("end")))
                                for w in (dq.get("words") or []) if isinstance(w, Mapping)][:80],
                         audio={"speech_s": [dq.get("speech_start_s"), dq.get("speech_end_s")],
                                "pauses": dq.get("pauses"), "rms_dbfs": al.get("rms_dbfs"),
                                "peak_dbfs": al.get("peak_dbfs"), "clipping_ratio": al.get("clipping_ratio")})
            take_sheet(path, trim, {}, sheet, crops=False)
        bound = {"kind": kind, "item": item, "take_sha256": sha, "trim": trim, "clip": str(path), "take": str(take)}
    else:
        got = row_facts(project, manifest, bible, item)
        if isinstance(got, str):
            return {"ok": False, "code": got, "reason": f"scene {item} cannot be judged as a row"}
        ids, clips, shas, trims = got
        row_sheet([{"shot_id": i, "clip": str(clips[i]), "trim": trims[i]} for i in ids], sheet)
        shots = {str(s.get("shot_id")): s for s in manifest.get("shots") or [] if isinstance(s, dict)}
        facts = {"card": " | ".join(f"{i}: {shots.get(i, {}).get('framing')}, "
                                    f"{str(shots.get(i, {}).get('action_summary') or '')[:110]}" for i in ids)}
        bound = {"kind": kind, "item": item, "shots": ids, "shas": shas, "trims": trims}
    proposal = judge(kind, item, sheet, facts, bound, runner=runner, timeout=timeout)
    write_json(out, proposal)
    return {"ok": True, "code": "JUDGED", "status": proposal["status"], "verdict": proposal["verdict"],
            "out": str(out), "latency_s": proposal["latency_s"]}


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m muse_studio.core.inrun_judge")
    sub = ap.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("judge", help="judge one item (read-only on the project); writes the proposal JSON + sheet")
    j.add_argument("project_dir")
    j.add_argument("--kind", required=True, choices=KINDS)
    j.add_argument("--item", required=True, help="KF id (still), shot id (identity / dialogue) or scene key (row)")
    j.add_argument("--out", required=True, help="proposal JSON path (the sheet is written next to it)")
    j.add_argument("--still", default=None, help="still: the take image")
    j.add_argument("--clip", default=None, help="identity / dialogue: a candidate clip (default: the audited take)")
    j.add_argument("--timeout", type=int, default=TIMEOUT_S)
    a = ap.parse_args(argv)
    try:
        res = judge_project(Path(a.project_dir), a.kind, a.item, Path(a.out),
                            still=Path(a.still) if a.still else None, clip=Path(a.clip) if a.clip else None,
                            timeout=a.timeout)
    except Exception as exc:   # noqa: BLE001 - evidence failure = no verdict; the caller keeps the item FLAGGED
        res = {"ok": False, "code": "JUDGE_ERROR", "reason": f"{type(exc).__name__}: {exc}"[:300]}
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
