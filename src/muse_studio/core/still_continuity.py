"""WP-C still continuity (``world_rules.still_continuity_v1``; JSON ``true`` only; default OFF: nothing here runs).

ship1 D66-D68: keyframes that contradicted their shot card or their scene passed still QC and the video followed them
(a truck leaving while its driver stays behind, golden hour after a blue night, a side flip, a face close-up drawn as
a waist-up at another place, a prop that changes look between two shots). This module closes that at the still stage.

* Prevention (``time_locks`` / ``still_clause``): every scene keyframe prompt carries one "Continuity lock" sentence:
  the scene's time of day (the first value the scene AUTHORS, carried forward; the location's lock only when the scene
  authors none), what each person in frame wears, who holds which prop at this beat (props ledger / ``prop_states``)
  and the ledger props that are not in the story yet.
* Detection, model-first (``judge_scene``): before any video of a scene is sent, one read-only Codex call per window of
  the scene's keyframe row (one contact sheet, a context tile = the still before the window) judges every keyframe
  against its card (opening, action, time of day, wardrobe, props, place, framing) and against the tile before it.
  Code builds the sheet and the field list; the model gives PASS / RESTAGE (with the reason) per keyframe. A Codex
  error, a timeout or an answer that is not the strict JSON is NO verdict (never a PASS). A check the image cannot show
  (``unclear``) with no failure is UNCLEAR: not a PASS, not a redraw.
* ``STILL_CONTINUITY.json`` records each verdict bound to its window (ordered shot ids + the SHA-256 of every tile's
  still). ``check`` re-derives the windows from the current manifest and stills: a changed still, or a changed row, makes
  the verdict STALE. The video spec (``lane_plan``) refuses any shot that is not PASS here; the autopilot sends the
  RESTAGE reason back through the still redo route.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

FLAG = "still_continuity_v1"
VERDICT_FILE = "STILL_CONTINUITY.json"
SHEET_DIR = "STILL_CONTINUITY"
VERSION = 1
PROMPT_VERSION = "sc1"
CHECKS = ("opening", "action", "time", "wardrobe", "props", "place", "framing")
CHECK_VALUES = ("ok", "fail", "unclear")
VERDICTS = ("PASS", "RESTAGE", "UNCLEAR")     # recorded; NO_VERDICT is never recorded
MAX_JUDGED = 6                                 # judged tiles per call (+ 1 context tile)
SHEET_COLS = 3
TIMEOUT_S = 300
_BEAT_NO = re.compile(r"^B(\d+)$")


def enabled(bible: Any) -> bool:
    """JSON ``true`` only at ``world_rules.still_continuity_v1``."""
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def _txt(v: Any) -> str:
    return " ".join(str(v).split()) if isinstance(v, str) else ""


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- facts of a shot (shared by the prompt clause and the judge) ------------------------------------------------------
def _ordered(manifest: Mapping[str, Any]) -> List[Dict[str, Any]]:
    shots = [s for s in (manifest.get("shots") or []) if isinstance(s, dict) and s.get("shot_id")]
    return sorted(shots, key=lambda s: (s.get("order") if isinstance(s.get("order"), (int, float)) else 1e9))


def _authored_tod(shot: Mapping[str, Any]) -> Optional[str]:
    """The time of day this shot AUTHORS: its ``time_of_day_lock``, else a time word in its opening / action, else in its
    authored weather. Lighting moods and the location's description are not authored per scene (D66: the porch's
    "low amber evening or early-morning light" and a "warm low sun" mood turned a night scene into golden hour)."""
    from .take_chaining import _keyword_tod
    lock = _txt(shot.get("time_of_day_lock"))
    if lock:
        return lock
    for key in ("opening_state", "action_summary", "authored_weather"):
        word = _keyword_tod(_txt(shot.get(key)))
        if word:
            return word
    return None


def time_locks(manifest: Mapping[str, Any], bible: Any) -> Dict[str, Dict[str, str]]:
    """{shot id: {"time_of_day", "source"}} per scene row: the first value the row authors, carried forward until a
    later shot authors another; shots before the first authored one take it too (one scene, one time). A row that
    authors none takes its location's ``time_of_day_lock``. Rows are ``scene_row_review.scene_rows``."""
    from .scene_row_review import scene_rows
    locs = {str(x.get("id")): x for x in ((bible or {}).get("locations") or []) if isinstance(x, dict)}
    out: Dict[str, Dict[str, str]] = {}
    for _key, shots in scene_rows(manifest, bible):
        own = [_authored_tod(s) for s in shots]
        carried = next(((v, str(shots[i]["shot_id"])) for i, v in enumerate(own) if v), None)
        for s, v in zip(shots, own):
            sid = str(s["shot_id"])
            if v:
                carried = (v, sid)
            if carried:
                out[sid] = {"time_of_day": carried[0],
                            "source": "authored" if carried[1] == sid else f"scene ({carried[1]})"}
            else:
                lock = _txt((locs.get(str(s.get("location"))) or {}).get("time_of_day_lock"))
                if lock:
                    out[sid] = {"time_of_day": lock, "source": "location"}
    return out


def _in_frame(shot: Mapping[str, Any]) -> List[str]:
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    cast = blk.get("in_frame")
    return [str(c) for c in (cast if isinstance(cast, list) else shot.get("characters_present") or [])]


def _names(bible: Any) -> Dict[str, str]:
    return {str(c.get("id")): _txt(c.get("name")) or str(c.get("id")) for c in ((bible or {}).get("characters") or [])
            if isinstance(c, dict) and c.get("id")}


def wardrobe(shot: Mapping[str, Any], bible: Any) -> Dict[str, str]:
    """{character id: what they wear in this shot} for the people in frame: the shot's continuity record (causal
    character state), else the primary's resolved wardrobe, else the chapter wardrobe from the bible."""
    chars = {str(c.get("id")): c for c in ((bible or {}).get("characters") or []) if isinstance(c, dict)}
    cont = shot.get("continuity") if isinstance(shot.get("continuity"), Mapping) else {}
    cc = cont.get("characters") if isinstance(cont.get("characters"), Mapping) else {}
    chapter = str(shot.get("chapter_id") or "")
    out: Dict[str, str] = {}
    for cid in _in_frame(shot):
        info = cc.get(cid)
        w = _txt(info.get("wardrobe")) if isinstance(info, Mapping) else ""
        if not w and cid == str(shot.get("primary_character_id") or ""):
            w = _txt(shot.get("wardrobe_resolved")) or _txt(shot.get("wardrobe_override"))
        if not w:
            wbc = (chars.get(cid) or {}).get("wardrobe_by_chapter")
            w = _txt(wbc.get(chapter)) if isinstance(wbc, Mapping) else ""
        if w:
            out[cid] = w
    return out


def _parent_beat(shot: Mapping[str, Any]) -> str:
    return str(shot.get("beat_id") or "").split("__")[0]


def _beat_no(beat: str) -> Optional[int]:
    m = _BEAT_NO.match(beat)
    return int(m.group(1)) if m else None


def props(shot: Mapping[str, Any], bible: Any) -> Dict[str, List[str]]:
    """{"states": ["<prop>: <state>", ...], "not_yet": [<prop name>, ...]}: the props-ledger state authored for THIS beat,
    the beat's ``prop_states`` and the held props of the continuity record (who holds what); ``not_yet`` = ledger props
    whose first tracked beat comes after this one and that the shot's own text names (ship1: combat gloves on the porch,
    pasted from a chapter wardrobe "from the trunk scene onward", long before the trunk is opened)."""
    ledger = [p for p in ((bible or {}).get("props_ledger") or []) if isinstance(p, dict) and p.get("id")]
    names = {str(p["id"]): _txt(p.get("name")) or str(p["id"]) for p in ledger}
    beat = _parent_beat(shot)
    states: List[str] = []
    seen = set()
    for p in ledger:
        st = p.get("state_tracking") if isinstance(p.get("state_tracking"), Mapping) else {}
        txt = _txt(st.get(beat)) if beat else ""
        if txt:
            states.append(f"{names[str(p['id'])]}: {txt}")
            seen.add(str(p["id"]))
    ps = shot.get("prop_states")
    if isinstance(ps, Mapping):
        for pid, txt in ps.items():
            if str(pid) not in seen and _txt(txt):
                states.append(f"{names.get(str(pid), str(pid))}: {_txt(txt)}")
    cont = shot.get("continuity") if isinstance(shot.get("continuity"), Mapping) else {}
    cc = cont.get("characters") if isinstance(cont.get("characters"), Mapping) else {}
    nm = _names(bible)
    stated = [names[p].lower() for p in seen]
    for cid in _in_frame(shot):
        info = cc.get(cid)
        held = [_txt(h) for h in (info.get("held_props") or []) if _txt(h)] if isinstance(info, Mapping) else []
        # the ledger state authored for this beat wins over a hold carried from an earlier shot (B008: the mug rests
        # on the step, although Andre held it in B007)
        held = [h for h in held if not any(n and n in h.lower() for n in stated)]
        if held:
            states.append(f"{nm.get(cid, cid)} holds {' and '.join(held)}")
    not_yet: List[str] = []
    here = _beat_no(beat)
    text = " ".join([_txt(shot.get("opening_state"))] + list(wardrobe(shot, bible).values())).lower()
    if here is not None and text.strip():
        for p in ledger:
            keys = [str(k).split("__")[0] for k in (p.get("state_tracking") or {})]
            nos = [_beat_no(k) for k in keys]
            if not nos or any(n is None for n in nos) or min(n for n in nos if n is not None) <= here:
                continue   # a chapter window or an earlier beat: the prop may already be in the story
            words = [_txt(w).lower() for w in (p.get("keywords") or []) if _txt(w)] + [_txt(p.get("name")).lower()]
            if any(w and re.search(rf"\b{re.escape(w)}\b", text) for w in words):
                not_yet.append(names[str(p["id"])])
    return {"states": states, "not_yet": not_yet}


def still_clause(shot: Mapping[str, Any], bible: Any, lock: Optional[Mapping[str, str]], people: bool = True) -> str:
    """The one "Continuity lock" sentence of a keyframe prompt ("" when there is nothing to lock). ``people=False`` (an
    insert or an empty set drawn without anybody) leaves the wardrobe out."""
    nm = _names(bible)
    parts: List[str] = []
    tod = _txt((lock or {}).get("time_of_day")).rstrip(".")
    if tod:
        parts.append(f"time of day: {tod} (the light must read as {tod})")
    for cid, w in (wardrobe(shot, bible).items() if people else ()):
        parts.append(f"{nm.get(cid, cid)} wears {w.rstrip('.')}")
    pr = props(shot, bible)
    parts += [s.rstrip(".") for s in pr["states"]]
    if pr["not_yet"]:
        parts.append(f"not in the story yet, never drawn here: {', '.join(pr['not_yet'])}")
    if not parts:
        return ""
    return "Continuity lock (wins over any other light, clothing or prop wording above): " + "; ".join(parts) + "."


def card(shot: Mapping[str, Any], bible: Any, lock: Optional[Mapping[str, str]]) -> Dict[str, Any]:
    """The field list the judge compares one keyframe against."""
    nm = _names(bible)
    blk = shot.get("blocking") if isinstance(shot.get("blocking"), Mapping) else {}
    marks = blk.get("marks") if isinstance(blk.get("marks"), Mapping) else {}
    who = []
    for cid in _in_frame(shot):
        m = marks.get(cid) if isinstance(marks.get(cid), Mapping) else {}
        who.append(f"{nm.get(cid, cid)}" + (f" screen-{m['side']}" if m.get("side") else ""))
    locs = {str(x.get("id")): x for x in ((bible or {}).get("locations") or []) if isinstance(x, dict)}
    loc = locs.get(str(shot.get("location"))) or {}
    facts = blk.get("set_facts") if isinstance(blk.get("set_facts"), list) else (loc.get("set_facts") or [])
    pr = props(shot, bible)
    out = {
        "framing": _txt(shot.get("framing")),
        "in_frame": who or ["nobody"],
        "opening": _txt(shot.get("opening_state")),
        "action": _txt(shot.get("action_summary")),
        "place": _txt(shot.get("location_name")) or _txt(loc.get("name")) or str(shot.get("location") or ""),
        "set_facts": [_txt(f) for f in facts[:4] if _txt(f)],
        "time_of_day": _txt((lock or {}).get("time_of_day")) or "not authored",
        "wardrobe": {nm.get(c, c): w for c, w in wardrobe(shot, bible).items()},
        "props": pr["states"],
        "not_in_story_yet": pr["not_yet"],
    }
    return {k: v for k, v in out.items() if v not in ("", [], {})}


# ---- rows, windows, stills ---------------------------------------------------------------------------------------------
def _abs(project: Path, raw: str) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else Path(project) / p


def _kf_targets(project: Path) -> Dict[str, Path]:
    """keyframe_key -> the design target of its scene keyframe (``design_stills.json``); {} when unreadable."""
    data = _read(Path(project) / "design_stills.json")
    out: Dict[str, Path] = {}
    for it in data.get("items") or []:
        if isinstance(it, dict) and it.get("kf_id") and it.get("design_target")                 and str(it.get("design_kind") or "plate") == "plate":
            out[str(it["kf_id"])] = _abs(project, str(it["design_target"]))
    return out


def _still_path(project: Path, shot: Mapping[str, Any], kf: Mapping[str, Path]) -> Optional[Path]:
    """The keyframe still of the shot. A chained shot (take_chaining) whose first frame is now a frame of the previous
    take is judged on its own scene keyframe: the verdict stays bound to the keyframe, not to a take frame."""
    ff = _txt(shot.get("first_frame_path"))
    if not ff:
        return None
    p = _abs(project, ff)
    chain = shot.get("chain") if isinstance(shot.get("chain"), Mapping) else {}
    applied = chain.get("applied") if isinstance(chain.get("applied"), Mapping) else {}
    if applied.get("ref") and Path(str(applied["ref"])).name == p.name:
        p = kf.get(str(shot.get("keyframe_key") or "")) or Path("")
    return p if str(p) and p.is_file() else None


def rows(project: Path, manifest: Mapping[str, Any], bible: Any,
         only: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """[{"scene", "shots": [ids in story order], "stills": {id: path}, "windows": [{"ctx", "judged"}]}]. Only shots with
    a still on disk take a tile (``only`` restricts them further). A window = up to ``MAX_JUDGED`` consecutive judged
    tiles + the tile before them (the previous window's last tile; for the first window the still of the last earlier
    shot in story order that has one), so both sides of every cut are on one sheet."""
    from .scene_row_review import scene_rows
    want = set(only) if only else None
    ordered = _ordered(manifest)
    order = [str(s["shot_id"]) for s in ordered]
    have: Dict[str, Path] = {}
    kf = _kf_targets(project)
    for s in ordered:
        p = _still_path(project, s, kf)
        if p is not None:
            have[str(s["shot_id"])] = p
    out: List[Dict[str, Any]] = []
    for key, shots in scene_rows(manifest, bible):
        ids = [str(s["shot_id"]) for s in shots]
        judged = [i for i in ids if i in have and (want is None or i in want)]
        if not judged:
            continue
        first = order.index(judged[0])
        ctx = next((order[k] for k in range(first - 1, -1, -1) if order[k] in have), None)
        windows = []
        for a in range(0, len(judged), MAX_JUDGED):
            chunk = judged[a:a + MAX_JUDGED]
            windows.append({"ctx": ctx, "judged": chunk})
            ctx = chunk[-1]
        tiles = set(judged) | {w["ctx"] for w in windows if w["ctx"]}
        out.append({"scene": key, "shots": ids, "stills": {i: have[i] for i in tiles}, "windows": windows})
    return out


def _binding(win: Mapping[str, Any], stills: Mapping[str, Path]) -> Dict[str, Any]:
    tiles = ([win["ctx"]] if win.get("ctx") else []) + list(win["judged"])
    return {"tiles": tiles, "still_sha256": {t: _sha(stills[t]) for t in tiles}}


# ---- judge -------------------------------------------------------------------------------------------------------------
_PROMPT = """You are the continuity supervisor of a live-action drama. The attached contact sheet shows the KEYFRAME
stills of one scene in story order, three tiles per line. Each tile is labelled "<n> <shot id>"; a tile labelled
"<n> <shot id> CONTEXT" is the still just before them, shown only so the first cut can be judged: do not judge it.
Every still is the FIRST FRAME of its video shot: the action on its card has NOT happened yet. A fist not yet raised,
a walk not yet begun is fine; judge the opening and whether the action can still start from this frame.

For every JUDGED tile compare the image with ITS card below and with the tile before it:
- opening: who is in frame, posture, and on which screen side each person is, as "in_frame" and "opening" say.
- action: the card's action can start from this frame: the people and things it needs are where it needs them; it
  has not already happened or been made impossible (a person who must drive away is not shown staying behind while
  the vehicle leaves).
- time: the light reads as the card's time_of_day, and as the tile before it unless the cards author a change.
- wardrobe: each person wears what the card's wardrobe says; no clothing change against the tile before it that the
  cards do not author.
- props: who holds what matches "props"; a prop keeps its look (colour, material, shape) across tiles; nothing listed
  in "not_in_story_yet" is visible.
- place: the set matches "place" / "set_facts" and the tile before it; no move to another place that no card shows.
- framing: the shot size matches "framing" (a planned face close-up drawn as a waist-up wide is "fail").
Each check is "ok", "fail" (you can see the contradiction) or "unclear" (the image cannot show it). Never guess in
favour of the still. A difference the cards themselves author is not a failure.

Answer with ONE JSON object and nothing else:
{{"tiles": {{"<shot id>": {{"verdict": "PASS" or "RESTAGE", "checks": {{{checks}}}, "reason": "<for RESTAGE: one sentence naming what is wrong and what the redrawn still must show; empty for PASS>"}}}}}}
List every judged shot id exactly once: {judged}. PASS only when every check is "ok".

Cards (JSON, by shot id):
{cards}
"""


def build_prompt(judged: Sequence[str], cards: Mapping[str, Any], ctx: Optional[str]) -> str:
    checks = ", ".join(f'"{c}": "ok|fail|unclear"' for c in CHECKS)
    body: Dict[str, Any] = {}
    if ctx and ctx in cards:
        body[f"{ctx} (CONTEXT, not judged)"] = cards[ctx]
    body.update({sid: cards[sid] for sid in judged})
    return _PROMPT.format(checks=checks, judged=", ".join(judged), cards=json.dumps(body, ensure_ascii=False, indent=1))


def _no_dup(pairs: List[Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def parse(text: Optional[str], judged: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """{shot id: {"verdict", "checks", "reason", "failed"}} for the judged ids the answer settles; an id missing from the
    result has NO verdict. The whole answer must be the one JSON object with only judged ids (else nothing is settled).
    Per tile: every check present with a known value; any ``fail`` or a RESTAGE -> RESTAGE (needs a reason, else no
    verdict); no fail but an ``unclear`` -> UNCLEAR; PASS only when the model says PASS and every check is ``ok``."""
    if not isinstance(text, str):
        return {}
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip()).strip()
    if not (s.startswith("{") and s.endswith("}")):
        return {}
    try:
        obj = json.loads(s, object_pairs_hook=_no_dup)
    except ValueError:
        return {}
    tiles = obj.get("tiles") if isinstance(obj, dict) else None
    if not isinstance(tiles, dict) or any(k not in judged for k in tiles):
        return {}   # an id that was not asked for: the answer is not about this sheet
    out: Dict[str, Dict[str, Any]] = {}
    for sid in judged:
        t = tiles.get(sid)
        if not isinstance(t, dict):
            continue
        verdict = str(t.get("verdict") or "").strip().upper()
        checks = t.get("checks") if isinstance(t.get("checks"), dict) else None
        if verdict not in ("PASS", "RESTAGE") or checks is None:
            continue
        norm = {c: str(checks.get(c) or "").strip().lower() for c in CHECKS}
        if any(v not in CHECK_VALUES for v in norm.values()):
            continue
        reason = _txt(t.get("reason"))[:400]
        failed = [c for c, v in norm.items() if v == "fail"]
        if verdict == "RESTAGE" or failed:
            if not reason:
                continue   # a redraw must know what to fix
            out[sid] = {"verdict": "RESTAGE", "checks": norm, "reason": reason,
                        "failed": failed or [c for c, v in norm.items() if v != "ok"]}
        elif any(v == "unclear" for v in norm.values()):
            out[sid] = {"verdict": "UNCLEAR", "checks": norm, "failed": [],
                        "reason": reason or "unclear: " + ", ".join(c for c, v in norm.items() if v == "unclear")}
        else:
            out[sid] = {"verdict": "PASS", "checks": norm, "reason": "", "failed": []}
    return out


def sheet(win: Mapping[str, Any], stills: Mapping[str, Path], out: Path) -> Path:
    from .inrun_judge import _open, compose
    tiles = ([(win["ctx"], True)] if win.get("ctx") else []) + [(s, False) for s in win["judged"]]
    labelled = [(_open(stills[sid]), f"{n} {sid}" + (" CONTEXT" if is_ctx else ""))
                for n, (sid, is_ctx) in enumerate(tiles, 1)]
    return compose([labelled[i:i + SHEET_COLS] for i in range(0, len(labelled), SHEET_COLS)], out)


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


def _safe(key: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in key)[:80] or "scene"


def _load(project: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    manifest = json.loads((Path(project) / "shots_manifest.json").read_text(encoding="utf-8"))
    bible = json.loads((Path(project) / "story_bible.json").read_text(encoding="utf-8"))
    return manifest, bible


def check(project: Path, manifest: Mapping[str, Any], bible: Any,
          only: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """{"rows": [{"scene", "shots"}], "shots": {id: {"status", "why", "scene"}}} for every shot that has a still: PASS |
    RESTAGE | UNCLEAR (a current recorded verdict), STALE (recorded for another window or other still bytes) or
    UNJUDGED. Nothing is written. A shot without a still on disk is absent (its still is not made yet)."""
    rec = _read(Path(project) / VERDICT_FILE).get("shots") or {}
    rws = rows(project, manifest, bible, only)
    shots: Dict[str, Dict[str, Any]] = {}
    for r in rws:
        for win in r["windows"]:
            bind = _binding(win, r["stills"])
            for sid in win["judged"]:
                v = rec.get(sid) if isinstance(rec.get(sid), dict) else None
                if v is None or not v.get("verdict"):
                    shots[sid] = {"status": "UNJUDGED", "why": "no continuity verdict", "scene": r["scene"]}
                elif v.get("tiles") != bind["tiles"] or v.get("still_sha256") != bind["still_sha256"]:
                    shots[sid] = {"status": "STALE", "why": "a still or the row changed after the verdict",
                                  "scene": r["scene"]}
                elif str(v.get("verdict")) not in VERDICTS:
                    shots[sid] = {"status": "UNJUDGED", "why": f"unknown verdict {v.get('verdict')!r}",
                                  "scene": r["scene"]}
                else:
                    shots[sid] = {"status": str(v["verdict"]), "why": _txt(v.get("reason"))[:300], "scene": r["scene"]}
    return {"rows": [{"scene": r["scene"], "shots": r["shots"]} for r in rws], "shots": shots}


def judge_scene(project: Path, scene: str, *, only: Optional[Sequence[str]] = None,
                runner: Optional[Callable[..., Optional[str]]] = None, timeout: int = TIMEOUT_S,
                force: bool = False) -> Dict[str, Any]:
    """Judge the windows of ``scene`` that hold a shot without a current verdict (``force``: every window). One Codex
    call per window; each settled tile is recorded bound to its window. Returns {"ok", "code", "scene", "shots": {id:
    {"status", "reason"}}, "calls"}: code JUDGED (every tile got a verdict), PARTIAL / NO_VERDICT (some / all tiles got
    none: their status is NO_VERDICT and any old record of them is dropped), NOTHING_TO_JUDGE, UNKNOWN_SCENE, FLAG_OFF."""
    project = Path(project)
    manifest, bible = _load(project)
    if not enabled(bible):
        return {"ok": False, "code": "FLAG_OFF", "reason": f"world_rules.{FLAG} is not true"}
    row = next((r for r in rows(project, manifest, bible, only) if r["scene"] == scene), None)
    if row is None:
        return {"ok": False, "code": "UNKNOWN_SCENE", "scene": scene}
    if runner is None:
        from .take_chaining import codex_text as runner
    from .inrun_judge import codex_model
    by_id = {str(s["shot_id"]): s for s in _ordered(manifest)}
    locks = time_locks(manifest, bible)
    cur = check(project, manifest, bible, only)["shots"]
    path = project / VERDICT_FILE
    result: Dict[str, Dict[str, Any]] = {}
    calls = 0
    for w_i, win in enumerate(row["windows"]):
        if not force and all(cur.get(s, {}).get("status") in VERDICTS for s in win["judged"]):
            result.update({s: {"status": cur[s]["status"], "reason": cur[s]["why"]} for s in win["judged"]})
            continue
        bind = _binding(win, row["stills"])
        cards = {sid: card(by_id[sid], bible, locks.get(sid)) for sid in bind["tiles"]}
        prompt = build_prompt(win["judged"], cards, win.get("ctx"))
        out = sheet(win, row["stills"], project / SHEET_DIR / f"{_safe(scene)}_w{w_i + 1}.jpg")
        sheet_sha = _sha(out)
        t0 = time.monotonic()
        try:
            raw = runner(prompt, image=out, timeout=timeout)
        except Exception:   # noqa: BLE001 - a runner error is no verdict
            raw = None
        calls += 1
        got = parse(raw, win["judged"])
        # the sheet and every still must still be the bytes the verdict was given on
        if _sha(out) != sheet_sha or any(_sha(row["stills"][t]) != bind["still_sha256"][t] for t in bind["tiles"]):
            got = {}
        stamp = {"at": _now(), "model": codex_model(), "prompt_version": PROMPT_VERSION,
                 "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                 "sheet": str(Path(SHEET_DIR) / out.name), "sheet_sha256": sheet_sha,
                 "latency_s": round(time.monotonic() - t0, 1)}
        data = _read(path)
        data.setdefault("shots", {})
        for sid in win["judged"]:
            g = got.get(sid)
            if g is None:
                result[sid] = {"status": "NO_VERDICT",
                               "reason": "CODEX_NO_OUTPUT" if not raw else "UNPARSEABLE_OR_INCOMPLETE"}
                data["shots"].pop(sid, None)   # an old verdict never stands in for a failed judge call
                continue
            data["shots"][sid] = {"verdict": g["verdict"], "reason": g["reason"], "checks": g["checks"],
                                  "failed": g["failed"], "scene": scene, "tiles": bind["tiles"],
                                  "still_sha256": bind["still_sha256"], **stamp}
            result[sid] = {"status": g["verdict"], "reason": g["reason"]}
        data["version"] = VERSION
        _write(path, data)
    if not calls:
        code = "NOTHING_TO_JUDGE"
    elif all(v["status"] != "NO_VERDICT" for v in result.values()):
        code = "JUDGED"
    elif any(v["status"] != "NO_VERDICT" for v in result.values()):
        code = "PARTIAL"
    else:
        code = "NO_VERDICT"
    return {"ok": code in ("JUDGED", "NOTHING_TO_JUDGE"), "code": code, "scene": scene, "shots": result,
            "calls": calls}


def video_block(project: Path, manifest: Mapping[str, Any], bible: Any, ids: Sequence[str]) -> Dict[str, str]:
    """{shot id: why} for the listed video shots that may NOT be sent: no still on disk, or a continuity status other
    than a current PASS. {} when the flag is off."""
    if not enabled(bible):
        return {}
    st = check(project, manifest, bible)["shots"]
    out: Dict[str, str] = {}
    for sid in ids:
        s = st.get(sid)
        if s is None:
            out[sid] = "no keyframe still on disk to judge"
        elif s["status"] != "PASS":
            out[sid] = f"{s['status']}: {s['why']}"[:200]
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m muse_studio.core.still_continuity")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="continuity status of every shot that has a still (read-only)")
    c.add_argument("project_dir")
    c.add_argument("--shots", default="", help="comma-separated shot ids (default: all)")
    j = sub.add_parser("judge", help="judge the stale windows of one scene row (one Codex call per window)")
    j.add_argument("project_dir")
    j.add_argument("--scene", required=True)
    j.add_argument("--shots", default="", help="comma-separated shot ids to restrict the row to (replay)")
    j.add_argument("--force", action="store_true", help="judge every window even when its verdicts are current")
    j.add_argument("--timeout", type=int, default=TIMEOUT_S)
    a = ap.parse_args(argv)
    only = [s.strip() for s in a.shots.split(",") if s.strip()] or None
    try:
        if a.cmd == "check":
            manifest, bible = _load(Path(a.project_dir))
            res = ({"ok": True, "code": "OK", **check(Path(a.project_dir), manifest, bible, only)} if enabled(bible)
                   else {"ok": False, "code": "FLAG_OFF"})
        else:
            res = judge_scene(Path(a.project_dir), a.scene, only=only, timeout=a.timeout, force=a.force)
    except Exception as exc:   # noqa: BLE001 - unreadable evidence = no verdict; the caller holds the video
        res = {"ok": False, "code": "STILL_CONTINUITY_ERROR", "reason": f"{type(exc).__name__}: {exc}"[:300]}
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
