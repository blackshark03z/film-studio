"""WP D1 shot design: compile check + beat merge + opening state from the frame that is sent (flag ``shot_design_v1``).

Rule: the model judges content, code measures and validates.

- ``plan_merges`` (model) proposes which consecutive single-actor silent beats become ONE 10 s generation with at most
  3 ordered actions and writes ``shot_design_merge_plan.json``; ``merge_beats`` (code, at compile) applies only groups
  that pass every rule (``merge_candidates``) and whose member beats are unchanged since the plan (fingerprint).
- ``describe_openings`` (model) writes the opening state of every shot from its ``first_frame_path`` file into
  ``shot_design_openings.json`` (keyed by the frame's sha256); ``apply`` (code, at compile) puts the cached text into
  the prompt only when the file the shot will send still has that hash.
- ``apply`` also keeps ONE position statement per character: the set-layout clauses that name a character and the
  static "Blocking for the whole take" marks are removed (the opening state places everyone; the continuity sentence
  drops its position part in take_chaining under the same flag).
- ``contradictions`` (code) is the compile check: every left/right position claim a prompt makes about a character
  must agree; ``report`` writes ``shot_design_report.json``.

Flag missing = OFF: ``compile_project_dir`` never calls this module and the manifest is unchanged byte for byte.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

VERSION = "shot_design/1"
FLAG = "shot_design_v1"
# Beat merge APPLY is its own flag (OFF even with FLAG on): plan_merges / validate_group only report until the open
# merge defects in docs/production/WP_D_SHOT_DESIGN.md (state_out, shot ids, code-built actions, ...) are fixed.
MERGE_FLAG = "shot_design_merge_v1"
PLAN_FILE = "shot_design_merge_plan.json"
OPENINGS_FILE = "shot_design_openings.json"
REPORT_FILE = "shot_design_report.json"
MAX_ACTIONS = 3
ACTION_MAX_CHARS = 220
TRIM_MAX_S = 9.5          # ScreenplayCompiler.BEAT_TRIM_MAX_S (10 s clip - 0.5 s tail)


def enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(FLAG) is True


def merge_enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return enabled(bible) and isinstance(rules, Mapping) and rules.get(MERGE_FLAG) is True


def _write_if_changed(path: Path, text: str) -> None:
    """Idempotent write: an unchanged file is not touched (a recompile with the same inputs writes nothing)."""
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    path.write_text(text, encoding="utf-8")


def _txt(value: Any) -> str:
    return " ".join(str(value).split()) if isinstance(value, str) else ""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _chars(bible: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    rows = bible.get("characters") if isinstance(bible, Mapping) else None
    rows = list(rows.values()) if isinstance(rows, dict) else rows if isinstance(rows, list) else []
    return {str(r["id"]): r for r in rows if isinstance(r, dict) and r.get("id")}


def _load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# ================================================================================================= compile check
_SIDE_RX = re.compile(r"\b(?:screen|frame)[- ](left|right)\b|\b(left|right) of (?:the )?frame\b", re.I)
_RELATIVE_RX = re.compile(r"^\s*of\s+(\w+(?:\s\w+)?)", re.I)
# a side word right after one of these is a direction / a gaze, not where the person is
_DIRECTION_WORDS = {
    "toward", "towards", "to", "into", "from", "facing", "faces", "face", "faced", "looking", "looks", "look",
    "gaze", "gazes", "gazing", "eyes", "glances", "glance", "turns", "turning", "turned", "out", "off", "across",
    "through", "past", "aimed", "points", "pointing", "pointed", "leans", "leaning", "nods", "tilted", "angled",
}
# a clause with one of these verbs describes a movement (start and end marks may differ): not a static claim
_MOVE_RX = re.compile(
    r"\b(?:walks?|walking|walked|steps?|stepping|stepped|moves?|moving|moved|cross(?:es|ing|ed)?|drives?|driving|"
    r"drove|rolls?|rolling|rolled|runs?|running|ran|comes?|coming|came|enters?|entering|entered|exits?|exiting|"
    r"exited|leaves?|leaving|left the|arrives?|arriving|arrived|carries|carrying|carried|bolts?|bolting|bolted|"
    r"heads?|heading|headed|starts .{0,40}? and moves|moves to end)\b", re.I)
_SOURCES = (("Set layout lock:", "layout"), ("Subject:", "subject"), ("Primary speaker:", "subject"),
            ("Also in frame", "subject"), ("Other character present", "subject"),
            ("Continuity (visible facts", "continuity"), ("[0-0.5s]", "opening"), ("Opening state:", "opening"),
            ("Hold the exact opening state", "opening"), ("[0.5-", "action"), ("One continuous action:", "action"),
            ("Blocking", "blocking"), ("Sound design:", "other"), ("Keep exact spatial", "other"))
# "<the|a> ... <noun> at screen-X" right before the side word: the side is the noun's; kept only for place nouns
_OBJECT_BEFORE_RX = re.compile(r"\b(?:the|a|an|its|his|her)\s+(?:[\w-]+\s+){0,3}?([\w-]+)\s+(?:at|on|in|by)\s+(?:the\s+)?$",
                               re.I)
_PLACE_NOUNS = {
    "doorway", "door", "background", "foreground", "edge", "side", "frame", "porch", "wall", "bulb", "window",
    "threshold", "corner", "beam", "light", "room", "barn", "yard", "kitchen", "field", "road", "steps", "step",
    "bench", "table", "seat", "chair", "mark", "spot", "position", "midground", "middle", "center", "centre",
}
_LEADING_SUBJECT_RX = re.compile(r"^\s*(?:the|an?)\s+\w", re.I)
_SETTLE_RX = re.compile(r"\[\d+(?:\.\d+)?-\d+(?:\.\d+)?s\] (?:Posture settles|Hold)")


def aliases(bible: Mapping[str, Any]) -> Dict[str, List[str]]:
    """``{cid: [text forms that name the character]}``: full name, first name, a last name no one else has, and the
    short look the blocking clause uses ("black man in his early forties")."""
    try:
        from muse_studio.core.blocking import short_look
    except ImportError:  # pragma: no cover - legacy flat import path
        from core.blocking import short_look
    chars = _chars(bible)
    tokens: Dict[str, int] = {}
    for info in chars.values():
        for t in set(_txt(info.get("name")).split()):
            tokens[t.lower()] = tokens.get(t.lower(), 0) + 1
    out: Dict[str, List[str]] = {}
    for cid, info in chars.items():
        name = _txt(info.get("name")) or cid
        forms = {name}
        forms |= {t for t in name.split() if len(t) >= 3 and tokens.get(t.lower()) == 1}
        look = short_look(info)
        if look and look != "a person":
            forms.add(look)
        out[cid] = sorted(forms, key=len, reverse=True)
    return out


def _source_at(prompt: str, at: int) -> str:
    best, label = -1, "other"
    for marker, name in _SOURCES:
        i = prompt.rfind(marker, 0, at)
        if i > best:
            best, label = i, name
    return label


def _clauses(prompt: str) -> Iterable[Tuple[int, str]]:
    start = 0
    for m in re.finditer(r";|(?<=[.!?])\s+(?=[A-Z\[])|\]\s", prompt):
        yield start, prompt[start:m.start()]
        start = m.end()
    yield start, prompt[start:]


def position_claims(prompt: str, names: Mapping[str, Sequence[str]]) -> List[Dict[str, Any]]:
    """Every static left/right claim about a named character: ``{cid, side, source, text}`` (absolute) or
    ``{cid, side, of, source, text}`` (``side`` of another character). Movement clauses and gaze/direction phrases are
    not claims; a clause (split at ; and sentence ends) that names nobody before the side word is not attributed.
    Only the first side word after a name counts: later ones in that clause place what the sentence goes on to
    describe ("Andre sits screen-right, legs extending screen-left, a swing screen-left behind him")."""
    rx = {cid: re.compile(r"\b(?:" + "|".join(re.escape(f) for f in forms) + r")\b", re.I)
          for cid, forms in names.items() if forms}
    pron = {"him": None, "her": None}
    claims: List[Dict[str, Any]] = []
    for offset, clause in _clauses(prompt):
        if _MOVE_RX.search(clause):
            continue
        placed = set()  # name mentions (start offsets) that already got their side in this clause
        for m in _SIDE_RX.finditer(clause):
            before = clause[:m.start()].split()
            if before and before[-1].lower().strip(",") in _DIRECTION_WORDS:
                continue
            if len(before) >= 2 and before[-2].lower() in _DIRECTION_WORDS and before[-1].lower() in ("the", "his", "her"):
                continue
            side = (m.group(1) or m.group(2)).lower()
            hits = [(h.start(), cid) for cid, r in rx.items() for h in r.finditer(clause)]
            prior = sorted(h for h in hits if h[0] < m.start())
            bearer = prior[-1][1] if prior else None
            if bearer is None or prior[-1][0] in placed:
                continue
            obj = _OBJECT_BEFORE_RX.search(clause[:m.start()])
            if obj and obj.start() > prior[-1][0] and obj.group(1).lower() not in _PLACE_NOUNS:
                continue  # "Andre faces the heavy bag at screen-left": the bag's side
            first = min(h for h in hits if h[1] == bearer)[0]
            if _LEADING_SUBJECT_RX.match(clause[:first]):
                continue  # "The heavy bag Andre has hung turns ... at screen-left": the clause is about the bag
            row = {"cid": bearer, "side": side, "source": _source_at(prompt, offset + m.start()),
                   "text": clause.strip()[:160]}
            rel = _RELATIVE_RX.match(clause[m.end():])
            if rel:
                other = next((cid for cid, r in rx.items() if cid != bearer and r.match(rel.group(1))), None)
                if other is None and rel.group(1).split()[0].lower() in pron and len({c for _, c in hits}) == 2:
                    other = next(c for _, c in hits if c != bearer)
                if other is None:
                    continue
                row["of"] = other
            placed.add(prior[-1][0])
            claims.append(row)
    return claims


def contradictions(prompt: str, names: Mapping[str, Sequence[str]]) -> List[Dict[str, Any]]:
    """The compile check: characters whose position claims disagree (left vs right; or ``A left of B`` against
    absolute claims that put A right and B left). Empty list = every position statement agrees."""
    claims = position_claims(prompt, names)
    absolute: Dict[str, Dict[str, List[str]]] = {}
    for c in claims:
        if "of" not in c:
            absolute.setdefault(c["cid"], {}).setdefault(c["side"], []).append(c["source"])
    out: List[Dict[str, Any]] = []
    for cid, sides in absolute.items():
        if len(sides) > 1:
            out.append({"cid": cid, "kind": "side", "claims": {k: sorted(set(v)) for k, v in sides.items()}})
    for c in claims:
        if "of" in c:
            mine, theirs = absolute.get(c["cid"], {}), absolute.get(c["of"], {})
            opp = "right" if c["side"] == "left" else "left"
            if opp in mine and len(mine) == 1 and c["side"] in theirs and len(theirs) == 1:
                out.append({"cid": c["cid"], "kind": "relative", "of": c["of"], "side": c["side"],
                            "source": c["source"]})
    return out


# ================================================================================================= one position each
_LAYOUT_RX = re.compile(r"Set layout lock: (.*?)\.(?= )")
_WHOLE_TAKE_RX = re.compile(r"Blocking for the whole take: [^\[]*?\. Every one of them stays on their mark and in "
                            r"frame; nobody else enters\.")
WHOLE_TAKE_LOCK = "Everyone stays on their mark and in frame; nobody else enters."


def _strip_positions(prompt: str, names: Mapping[str, Sequence[str]]) -> str:
    rx = re.compile(r"\b(?:" + "|".join(re.escape(f) for forms in names.values() for f in forms) + r")\b", re.I) \
        if any(names.values()) else None
    m = _LAYOUT_RX.search(prompt)
    if m and rx is not None:
        keep = [c for c in m.group(1).split("; ") if not rx.search(c)]
        new = ("Set layout lock: " + "; ".join(keep) + ".") if keep else ""
        prompt = prompt[:m.start()] + new + prompt[m.end():]
        prompt = re.sub(r"  +", " ", prompt)
    return _WHOLE_TAKE_RX.sub(WHOLE_TAKE_LOCK, prompt)


# ================================================================================================= openings from frame
_OPEN_PROMPT = (
    "Image 1 is the first frame of a film shot. Write ONE plain sentence (at most 50 words, under 380 characters) "
    "that states, for every visible person, where they are in the frame (screen-left / centre / screen-right, "
    "foreground / background), their posture, which way they look, what their hands do, any prop they hold and "
    "whether the mouth is closed; then name the story props visible in the frame and where they are. Use these "
    "names: {names}. Visible facts only: no camera words, no story, no feelings beyond the visible facial "
    "expression, no quotation marks, no brackets. Output the sentence only.")


def _resolve(project: Path, raw: Any) -> Optional[Path]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw)
    p = p if p.is_absolute() else project / p
    return p if p.is_file() else None


def describe_openings(project_dir: Any, manifest: Mapping[str, Any], bible: Mapping[str, Any], *,
                      describer: Optional[Callable[..., Optional[str]]] = None, workers: int = 4,
                      only: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Model step: the opening state of each shot written from its ``first_frame_path`` file, cached by the frame's
    sha256 in ``shot_design_openings.json`` (a cached frame is never described again). Returns a summary."""
    try:
        from muse_studio.core import take_chaining as tc
    except ImportError:  # pragma: no cover
        from core import take_chaining as tc
    project = Path(project_dir)
    path = project / OPENINGS_FILE
    cache = _load_json(path, {})
    rows = cache.get("shots") if isinstance(cache.get("shots"), dict) else {}
    want = set(only) if only is not None else None
    if describer is None:
        def describer(frame, shot, names):  # noqa: E306 - default: one read-only Codex exec per frame
            return tc.codex_opening_describer(frame, shot, names, prompt=_OPEN_PROMPT)
    jobs = []
    for shot in manifest.get("shots") or []:
        sid = str(shot.get("shot_id"))
        if want is not None and sid not in want:
            continue
        frame = _resolve(project, shot.get("first_frame_path"))
        if frame is None or not tc._characters(shot):
            continue
        sha = _sha256(frame)
        old = rows.get(sid) or {}
        if old.get("frame_sha256") == sha and tc.clean_opening(old.get("text")):
            continue
        jobs.append((sid, frame, sha, shot))

    def run(job):
        sid, frame, sha, shot = job
        try:
            text = describer(frame, shot, tc._names(bible, shot))
        except Exception:
            text = None
        return sid, frame, sha, tc.clean_opening(text)

    done, failed = [], []

    def save():
        path.write_text(json.dumps({"version": VERSION, "shots": rows}, indent=1, ensure_ascii=False),
                        encoding="utf-8")

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for sid, frame, sha, text in pool.map(run, jobs):
            if text:
                rows[sid] = {"frame": str(frame), "frame_sha256": sha, "text": text, "source": "model"}
                done.append(sid)
                save()  # after each frame: a stopped run keeps what it paid for
            else:
                failed.append(sid)
    return {"described": done, "failed": failed, "cached": len(rows)}


def _apply_opening(prompt: str, text: str) -> Tuple[str, bool]:
    try:
        from muse_studio.core import take_chaining as tc
    except ImportError:  # pragma: no cover
        from core import take_chaining as tc
    m = tc._OPENING_RX.search(prompt)
    if m:
        new = f"Opening state: {text}." if m.group(0).startswith("Opening state:") else \
            f"Hold the exact opening state of image 1: {text}."
        return prompt[:m.start()] + new + prompt[m.end():], True
    new = f"Hold the exact opening state of image 1: {text}."
    out = tc._insert_sentence(prompt, new)
    return out, out != prompt


def apply(project_dir: Any, bible: Mapping[str, Any], manifest: Dict[str, Any],
          merge: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Compile hook (before take_chaining.annotate): one position statement per character, and the opening state
    written from the frame that is sent where the cache has it. Records ``shot["shot_design"]``."""
    project = Path(project_dir)
    names = aliases(bible)
    cache = _load_json(project / OPENINGS_FILE, {})
    rows = cache.get("shots") if isinstance(cache.get("shots"), dict) else {}
    try:
        from muse_studio.core import take_chaining as tc
    except ImportError:  # pragma: no cover
        from core import take_chaining as tc
    out = {"opening_from_frame": [], "opening_planned": []}
    heads = {str(ids[0]): list(ids) for ids in (merge or {}).get("applied") or [] if ids}
    held = _held_openings(project, tc)
    for shot in manifest.get("shots") or []:
        sid = str(shot.get("shot_id"))
        prompt = _strip_positions(shot.get("compiled_prompt") or "", names)
        rec = {"version": VERSION, "opening_source": "planned"}
        head_of = heads.get(sid) or heads.get(str(shot.get("beat_id")))
        if head_of:
            rec["merged_from"] = head_of
        frame = _resolve(project, shot.get("first_frame_path"))
        row = rows.get(sid) or {}
        text = tc.clean_opening(row.get("text"))
        sha = _sha256(frame) if frame is not None else None
        if sha:
            rec["frame_sha256"] = sha
        old = held.get(sid)
        if old is not None and old.get("frame_sha256") not in (None, sha):
            old = None   # image 1 changed since the take / job: that payload is gone, describe the new frame
        if old is not None:   # a take / job of this shot exists: its opening decision does not move (cache fill later)
            if old.get("opening_source") == "model":
                text = tc.clean_opening(old.get("opening_text")) or (text if row.get("frame_sha256") == sha else None)
            else:
                text = None
        if frame is not None and text and (old is not None or row.get("frame_sha256") == sha):
            prompt, ok = _apply_opening(prompt, text)
            if ok:
                rec.update(opening_source="model", frame_sha256=sha, opening_text=text)
        if tc._characters(shot):
            out["opening_from_frame" if rec["opening_source"] == "model" else "opening_planned"].append(sid)
        shot["compiled_prompt"] = prompt
        shot["shot_design"] = rec
    return out


def _held_openings(project: Path, tc: Any) -> Dict[str, Dict[str, Any]]:
    """``{shot_id: previous shot_design record}`` for shots of the previous manifest that have an accepted take, a job
    in flight or a sent design: their opening stays what it was sent with."""
    old = tc._load_manifest(project)
    shots = [s for s in (old or {}).get("shots") or [] if isinstance(s, dict) and isinstance(s.get("shot_design"), dict)]
    if not shots:
        return {}
    keep = set(tc._accepted(project, shots)) | tc._in_flight(project) | tc._sent_designs(project, shots)
    return {str(s.get("shot_id")): s["shot_design"] for s in shots if str(s.get("shot_id")) in keep}


def check(bible: Mapping[str, Any], manifest: Mapping[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """``{shot_id: contradictions}`` for every shot with at least one (after take_chaining added its sentences)."""
    names = aliases(bible)
    out = {}
    for shot in manifest.get("shots") or []:
        found = contradictions(shot.get("compiled_prompt") or "", names)
        if found:
            out[str(shot.get("shot_id"))] = found
    return out


# ================================================================================================= beat merge
_HAND_CONTACT_RX = re.compile(r"\b(?:hug|hugs|embrace|embraces|hand on|hands on|touch(?:es)?|holds? (?:his|her) hand|"
                              r"shake hands|shakes hands|handshake|grabs? (?:him|her)|pats?)\b", re.I)


def _is_dialogue(beat: Mapping[str, Any]) -> bool:
    return bool(_txt(beat.get("dialogue")) or _txt(beat.get("speaker")) or beat.get("dialogue_lines"))


def _beat_id(beat: Mapping[str, Any]) -> str:
    return str(beat.get("shot_id") or beat.get("beat_id") or "")


def _fingerprint(beat: Mapping[str, Any]) -> str:
    keep = {k: beat.get(k) for k in ("shot_id", "beat_id", "scene_id", "location", "characters_present", "framing",
                                       "action_summary", "opening_state", "narration", "source_start_s",
                                       "source_end_s", "dialogue", "speaker")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _mergeable(beat: Mapping[str, Any]) -> Optional[str]:
    """The single actor of a beat that may join a merge, else None (dialogue, no one or several in frame, contact)."""
    chars = [str(c) for c in beat.get("characters_present") or []]
    if len(chars) != 1 or _is_dialogue(beat):
        return None
    if (beat.get("director_pass") or {}).get("inserted"):
        return None  # a director gap-fill shot keeps its own generation (standing direction: keep gap-fill shots)
    if _HAND_CONTACT_RX.search(_txt(beat.get("action_summary"))):
        return None
    return chars[0]


def merge_candidates(beats: Sequence[Mapping[str, Any]]) -> List[List[str]]:
    """Runs of >= 2 consecutive beats that the rules allow to merge: one and the same actor alone in frame, silent, no
    contact, same scene and location. The model picks groups of <= 3 inside a run (one continuous moment)."""
    runs: List[List[str]] = []
    cur: List[str] = []
    prev: Optional[Mapping[str, Any]] = None
    for beat in beats:
        actor = _mergeable(beat)
        same = (prev is not None and actor is not None and _mergeable(prev) == actor
                and all(beat.get(k) == prev.get(k) for k in ("scene_id", "location", "chapter_id")))
        if same:
            cur.append(_beat_id(beat))
        else:
            if len(cur) >= 2:
                runs.append(cur)
            cur = [_beat_id(beat)] if actor is not None else []
        prev = beat
    if len(cur) >= 2:
        runs.append(cur)
    return runs


def _bible_tools():
    try:
        from muse_studio.core import beat_merge, muse_io_budget
        from muse_studio.core.screenplay_compiler import ScreenplayCompiler
    except ImportError:  # pragma: no cover
        from core import beat_merge, muse_io_budget
        from core.screenplay_compiler import ScreenplayCompiler
    return beat_merge, muse_io_budget, ScreenplayCompiler


def member_trims(beats: Sequence[Mapping[str, Any]], bible: Mapping[str, Any]) -> List[float]:
    """The seconds the compiler keeps of each beat on its own (its resolver, no second opinion)."""
    _, _, sc = _bible_tools()
    long_shots = bool((bible.get("world_rules") or {}).get("long_shots"))
    return [float(sc.silent_clip_plan(dict(b), long_shots, False, True)[1]) for b in beats]


def validate_group(group: Mapping[str, Any], beats: Sequence[Mapping[str, Any]],
                   runs: Optional[List[List[str]]] = None,
                   bible: Optional[Mapping[str, Any]] = None) -> Optional[str]:
    """None when the group may be applied, else the reason. Code checks the rules; the content is the model's.
    The merged generation keeps the screen time its members had (sum of their trims), so it must fit the usable
    window and the ordered-action count of the first beat's shot type (muse_io_budget), and every member must share
    the first member's resolved wardrobe / prop state (beat_merge guards)."""
    ids = [str(i) for i in group.get("beats") or []]
    actions = group.get("actions")
    if not (2 <= len(ids) <= MAX_ACTIONS):
        return "group needs 2-3 beats"
    if not isinstance(actions, list) or not (len(ids) <= len(actions) <= MAX_ACTIONS) \
            or not all(isinstance(a, str) and 8 <= len(_txt(a)) <= ACTION_MAX_CHARS for a in actions):
        return "actions must be 2-3 plain lines (one per beat, at most 3)"
    if any(ch in a for a in actions for ch in "[]{}\"“”"):
        return "actions must not quote speech or use brackets"
    runs = merge_candidates(beats) if runs is None else runs
    if not any(" ".join(ids) in " ".join(r) and ids[0] in r for r in runs):
        return "not consecutive beats of one actor in one scene (rule)"
    by_id = {_beat_id(b): b for b in beats}
    cards = [i for i in ids if _txt(by_id[i].get("scene_card_overlay"))]
    if len(cards) > 1:
        return "two members carry a scene card"
    for i in ids[1:]:  # a voice-over is timed to its own beat; a card moves to the group's start (one moment, <= 7 s)
        b = by_id[i]
        if _txt(b.get("voiceover_text")):
            return "a later member carries a voice-over (story fact timed to its beat)"
        if str(b.get("transition_in") or "cut").lower() != "cut" or bool(b.get("is_flashback")) !=                 bool(by_id[ids[0]].get("is_flashback")):
            return "a later member starts after a time jump (not one continuous moment)"
    fps = group.get("fingerprints") or {}
    if any(fps.get(i) != _fingerprint(by_id[i]) for i in ids):
        return "a member beat changed since the plan"
    framing = group.get("framing")
    if framing is not None and framing != by_id[ids[0]].get("framing"):
        return "framing must be the first beat's framing (the group keeps its keyframe)"
    bible = bible or {}
    bm, mib, _ = _bible_tools()
    members = [by_id[i] for i in ids]
    key = mib.shot_class(members[0])
    budget = mib.budgets(bible).get(key or "") if key else None
    if not budget or "max_actions" not in budget:
        return f"no silent budget for framing {members[0].get('framing')!r}"
    if len(actions) > int(budget["max_actions"]):
        return f"{len(actions)} actions > {int(budget['max_actions'])} that {key} holds"
    total, cap = sum(member_trims(members, bible)), min(float(budget["hold_s"]), TRIM_MAX_S)
    if total > cap + 1e-6:
        return f"members keep {total:g} s > {cap:g} s that {key} holds"
    for k in ("wardrobe_override", "prop_states", "prop_source_beat_id"):
        if any((m.get(k) or None) != (members[0].get(k) or None) for m in members[1:]):
            return f"members differ in {k} (story state)"
    try:
        state = bm._Ctx(dict(bible), (), "native_drama", [dict(b) for b in beats]).state_reason(
            [dict(m) for m in members])
    except Exception as exc:  # a guard that cannot run refuses the merge
        state = f"state check failed: {type(exc).__name__}"
    if state:
        return f"story state: {state}"
    return None


_LEAD_WORDS = {"the", "a", "an", "he", "she", "his", "her", "from", "with", "in", "on", "at", "still", "slowly", "now",
               "as", "after", "before", "while", "together", "without", "then", "both", "one", "it", "its", "they"}


def _lower_lead(action: str) -> str:
    """"From the same stance, he ..." -> "from the same stance, he ..." (names keep their capital)."""
    first = action.split(" ", 1)[0]
    return action[0].lower() + action[1:] if first.lower() in _LEAD_WORDS else action


def merge_beats(project_dir: Any, beats: List[Dict[str, Any]],
                bible: Optional[Mapping[str, Any]] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Compile hook (before compile_shots): the valid groups of ``shot_design_merge_plan.json`` become one beat each
    (first beat's ids, keyframe and opening; the model's ordered actions; span and narration of all members)."""
    if not merge_enabled(bible or {}):
        return beats, {"applied": [], "rejected": []}
    plan = _load_json(Path(project_dir) / PLAN_FILE, {})
    groups = plan.get("groups") if isinstance(plan, dict) and isinstance(plan.get("groups"), list) else []
    runs = merge_candidates(beats)
    applied, rejected = [], []
    merged: Dict[str, Dict[str, Any]] = {}
    absorbed: set = set()
    for g in groups:
        if not isinstance(g, dict):
            continue
        why = validate_group(g, beats, runs, bible)
        ids = [str(i) for i in g.get("beats") or []]
        if why is None and (set(ids) & absorbed or set(ids) & set(merged)):
            why = "overlaps another group"
        if why:
            rejected.append({"beats": ids, "reason": why})
            continue
        by_id = {_beat_id(b): b for b in beats}
        members = [by_id[i] for i in ids]
        head = copy.deepcopy(members[0])
        actions = [_txt(a).rstrip(".") for a in g["actions"]]
        head["action_summary"] = ". Then ".join([actions[0]] + [_lower_lead(a) for a in actions[1:]]) + "."
        head["framing"] = g.get("framing") or head.get("framing")
        head["duration_s"] = 10
        head["target_trim_duration_s"] = round(sum(member_trims(members, bible or {})), 2)  # same screen time
        head["source_end_s"] = members[-1].get("source_end_s", head.get("source_end_s"))
        segs: List[Any] = []
        for b in members:
            segs += [s for s in b.get("segment_ids") or [] if s not in segs]
        head["segment_ids"] = segs
        narr = [_txt(b.get("narration")) for b in members if _txt(b.get("narration"))]
        head["narration"] = " ".join(dict.fromkeys(narr)) or head.get("narration")
        props: Dict[str, Any] = {}
        for b in members:
            props.update(b.get("prop_states") or {})
        head["prop_states"] = props
        card = next((_txt(b.get("scene_card_overlay")) for b in members if _txt(b.get("scene_card_overlay"))), "")
        if card:
            head["scene_card_overlay"] = card  # carried: the group shows it from its first frame
        head["merged_from"] = ids
        merged[ids[0]] = head
        absorbed |= set(ids[1:])
        applied.append(ids)
    out = [merged.get(_beat_id(b), b) for b in beats if _beat_id(b) not in absorbed]
    return out, {"applied": applied, "rejected": rejected}


_MERGE_PROMPT = """You are the film's director. Below are runs of consecutive beats in which ONE actor is alone in
frame, silent, in one scene. Each beat is now its own 10-second generation (about 3.5 s of it is used).
Merge beats into ONE 10-second generation where they are one continuous moment that one fixed camera set-up can hold:
- at most 3 beats per group, one ordered action per beat (2-3 actions, each a short visible action, present tense),
  the actor's position at the end of one action is where the next starts; no new person enters;
- keep a beat alone when it needs its own framing for a story reason (a reveal, an insert detail the audience must
  read, a big emotional close-up), when a cut is the point, or when time or place jumps;
- the group keeps the keyframe, framing and opening of its FIRST beat, so group beats only when that first framing
  shows every action of the group (an insert or close-up first beat cannot hold a walk across the room);
- the group keeps the screen time its beats had (about 3.5 s each), and each shot type holds only so much usable
  time and so many ordered actions per generation (a group over its first beat's budget is refused):
{budget}
The film's standing direction: keep long shots, fewer close-ups, ordered action chains; cut only for a story reason.
Return ONLY JSON: {{"groups": [{{"beats": ["id", ...], "framing": "...", "actions": ["...", ...],
"why": "one line"}}]}}. Beats you do not list stay as they are.

RUNS:
{runs}
"""


def plan_merges(project_dir: Any, beats: List[Dict[str, Any]], *,
                runner: Optional[Callable[[str], Optional[str]]] = None,
                bible: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Model step: write ``shot_design_merge_plan.json`` (groups validated by code; rejected ones kept with reasons)."""
    runs = merge_candidates(beats)
    by_id = {_beat_id(b): b for b in beats}
    lines = []
    for n, run in enumerate(runs, 1):
        lines.append(f"Run {n}:")
        for i in run:
            b = by_id[i]
            lines.append(f"  {i} | framing: {b.get('framing')} | action: {_txt(b.get('action_summary'))} | "
                         f"opening: {_txt(b.get('opening_state'))[:220]} | narration: {_txt(b.get('narration'))[:160]}")
    _, mib, _ = _bible_tools()
    budget = "\n".join("  " + mib._fmt(k, v) for k, v in mib.budgets(bible or {}).items() if k.startswith("silent:"))
    prompt = _MERGE_PROMPT.format(runs="\n".join(lines) or "(none)", budget=budget)
    if runner is None:
        try:
            from muse_studio.core import take_chaining as tc
        except ImportError:  # pragma: no cover
            from core import take_chaining as tc
        runner = tc.codex_text
    raw = runner(prompt) if runs else '{"groups": []}'
    groups: List[Dict[str, Any]] = []
    try:
        text = raw or ""
        doc = json.loads(text[text.find("{"): text.rfind("}") + 1])
        groups = [g for g in doc.get("groups") or [] if isinstance(g, dict)]
    except (ValueError, AttributeError):
        groups = []
    kept, rejected = [], []
    for g in groups:
        ids = [str(i) for i in g.get("beats") or []]
        g = {"beats": ids, "framing": g.get("framing"), "actions": g.get("actions"), "why": _txt(g.get("why")),
             "fingerprints": {i: _fingerprint(by_id[i]) for i in ids if i in by_id}}
        why = validate_group(g, beats, runs, bible)
        (rejected if why else kept).append(dict(g, reason=why) if why else g)
    doc = {"version": VERSION, "runs": runs, "groups": kept, "rejected": rejected}
    (Path(project_dir) / PLAN_FILE).write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    return doc


# ================================================================================================= report
def report(project_dir: Any, bible: Mapping[str, Any], manifest: Mapping[str, Any], merge: Mapping[str, Any],
           openings: Mapping[str, Any]) -> Dict[str, Any]:
    found = check(bible, manifest)
    shots = manifest.get("shots") or []
    doc = {"version": VERSION, "generations": len(shots),
           "planned_screen_s": round(sum(float(s.get("target_trim_duration_s") or s.get("duration_s") or 0)
                                         for s in shots), 2),
           "merges_applied": merge.get("applied", []), "merges_rejected": merge.get("rejected", []),
           "opening_from_frame": len(openings.get("opening_from_frame", [])),
           "opening_planned": openings.get("opening_planned", []),
           "contradictions_total": sum(len(v) for v in found.values()), "contradictions": found}
    _write_if_changed(Path(project_dir) / REPORT_FILE, json.dumps(doc, indent=1, ensure_ascii=False))
    return doc
