"""Screen axis and blocking: one source of truth (the story bible), copied into every chunk brief by code and checked
against every compiled beat by the review gate (lesson L48).

The bible fixes, per character, `axis_gaze` ("looking screen-left" / "looking screen-right"): the side the eyes point
to for the whole film. Two characters who face each other stand on the opposite sides of that: the one whose eyes point
screen-left stands screen-right. An agent that guesses this from prose can reverse it for a whole film, so:

* `inject_axis` writes a generated AXIS block (marked `AXIS:BEGIN` / `AXIS:END`) into each chunk task once the bible
  answer is valid; `prepare` writes a placeholder block, because the bible does not exist yet at that point.
* `verify_briefs` fails a brief whose block is missing, still a placeholder, or differs from the bible (reversed).
* `beat_axis_findings` / `text_axis_findings` find a beat whose text, gaze or listener side contradicts the bible.

Pure functions over JSON dicts and task files; no provider, no network.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from . import design_check
except ImportError:  # pragma: no cover - legacy flat import path
    from core import design_check

BEGIN = "<!-- AXIS:BEGIN -->"
END = "<!-- AXIS:END -->"
PLACEHOLDER = (
    f"{BEGIN}\n"
    "SCREEN AXIS: pending. The bible answer does not exist yet. After the bible is answered, `preprod waves` (or\n"
    "`preprod axis <project>`) copies each character's axis_gaze and the location blocking here. Until then take\n"
    "`axis_gaze` from the bible JSON; never guess it from prose and never reverse it.\n"
    f"{END}"
)
_BLOCK_RE = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END), re.S)
_RULES_ANCHOR = "Rules (read all before writing)"

_SIDE_RE = re.compile(r"screen[- ]?(left|right)", re.I)
_GAZE_WORD = re.compile(r"\b(look\w*|gaz\w*|glanc\w*|star(?:e|es|ed|ing)|eyes?|eyeline|facing|faces|turn\w*|head)\b", re.I)
_NOT_POSITION = re.compile(r"^\W*(foreground|background|corner|edge|half|third|side|frame|shoulder|portion)", re.I)
_SKIP_BETWEEN = 70


def side_of(text: Any) -> Optional[str]:
    """'screen-left' / 'screen-right' when the text names exactly one of them, else None."""
    sides = {m.group(1).lower() for m in _SIDE_RE.finditer(str(text or ""))}
    if sides == {"left"}:
        return "screen-left"
    if sides == {"right"}:
        return "screen-right"
    return None


def opposite(side: Optional[str]) -> Optional[str]:
    return {"screen-left": "screen-right", "screen-right": "screen-left"}.get(side or "")


def pair_placement(a: Dict[str, Any], b: Dict[str, Any]) -> tuple:
    """(screen-left character, screen-right character) for two characters who face each other (lesson L58).

    The one whose eyes point screen-left stands screen-right, and vice versa. The given order is kept when a gaze is
    missing, or when the two gazes do not point to opposite sides (nothing to infer from)."""
    sa, sb = side_of(a.get("axis_gaze")), side_of(b.get("axis_gaze"))
    a_left = sa == "screen-right" or sb == "screen-left"
    b_left = sa == "screen-left" or sb == "screen-right"
    if b_left and not a_left:
        return b, a
    return a, b


def _both_human(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    from studio_face.characters import character_kind
    return character_kind(a) == "human" and character_kind(b) == "human"


def both_human(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Public name of ``_both_human`` (blocking_v1 pair_side_v1 uses the same human-human rule as the axis gate)."""
    return _both_human(a, b)


def pair_faces_away(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    """True when the screen-left character looks screen-left or the screen-right one looks screen-right.

    Only a human-human pair can face away: an animal or an extra has no eyeline to keep, so such a pair is never flagged."""
    if not _both_human(left, right):
        return False
    return side_of(left.get("axis_gaze")) == "screen-left" or side_of(right.get("axis_gaze")) == "screen-right"


# ------------------------------------------------------------------------------------------------ per-scene axis
SCENE_AXIS_FLAG = "scene_axis_v1"


def scene_axis_enabled(bible: Any) -> bool:
    """True only for the JSON boolean ``true`` at ``world_rules.scene_axis_v1`` (absent, "true" or 1 = OFF)."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get(SCENE_AXIS_FLAG) is True


def scene_char(char: Dict[str, Any], mark: Any) -> Dict[str, Any]:
    """The character with its axis_gaze taken from a scene blocking mark ({"side": "left"|"right", ...}): a character
    standing screen-right faces a partner by looking screen-left. A missing or invalid mark keeps the bible axis_gaze."""
    side = str(mark.get("side") or "").lower().replace("screen-", "") if isinstance(mark, dict) else ""
    if side not in ("left", "right"):
        return char
    out = dict(char)
    out["axis_gaze"] = f"looking {opposite('screen-' + side)}"
    return out


def scene_pair_faces_away(a: Dict[str, Any], b: Dict[str, Any], marks: Optional[Dict[str, Any]] = None) -> tuple:
    """(left, right, faces_away) for the pair in one scene. ``marks`` = the scene's blocking marks by character id
    (`blocking.resolve(bible, beats)[i]["marks"]`). The side each one stands on comes from its mark instead of the
    film-wide axis_gaze; two marks on the same side cannot face each other and so fail like two equal gazes. Unless BOTH
    characters have a valid mark the film-wide axis_gaze is used for the pair (never one of each)."""
    marks = marks or {}
    ma, mb = marks.get(str(a.get("id"))), marks.get(str(b.get("id")))
    a2, b2 = scene_char(a, ma), scene_char(b, mb)
    if a2 is a or b2 is b:
        a2, b2 = a, b
    left, right = pair_placement(a2, b2)
    return left, right, pair_faces_away(left, right)


# ------------------------------------------------------------------------------------------------ the table
def axis_table(bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    """[{id, name, axis, stands}] for every bible character with a valid axis_gaze (stands = side when facing a partner)."""
    rows = []
    for c in bible.get("characters") or []:
        axis = side_of(c.get("axis_gaze"))
        if not axis or not c.get("id"):
            continue
        rows.append({"id": c["id"], "name": str(c.get("name") or c["id"]).strip(), "axis": axis,
                     "stands": opposite(axis), "aliases": [a for a in c.get("aliases") or [] if isinstance(a, str)]})
    return rows


def axis_block(bible: Dict[str, Any]) -> str:
    """The canonical AXIS block for a bible (deterministic; `verify_briefs` compares against it)."""
    rows = axis_table(bible)
    lines = [BEGIN,
             "SCREEN AXIS (copied from the story bible by code; binding. Never guess, reverse or mirror it.)",
             "Each character's eyes point to the `axis_gaze` side for the whole film. Two characters who face each other",
             "stand on the opposite sides: the one whose eyes point screen-left stands screen-right."]
    for r in rows:
        lines.append(f"- {r['id']} ({r['name']}): eyes point {r['axis']} (axis_gaze \"looking {r['axis']}\"); "
                     f"facing a partner, stands {r['stands']}")
    pairs = [(a, b) for i, a in enumerate(rows) for b in rows[i + 1:] if a["axis"] != b["axis"]][:10]
    if pairs:
        lines.append("Face-to-face pairs (use these sides in opening_state, action_summary, gaze and listener_side):")
        for a, b in pairs:
            lines.append(f"- {a['name']} stands {a['stands']} (looks {a['axis']}); "
                         f"{b['name']} stands {b['stands']} (looks {b['axis']})")
    blocking = [(loc, [f for f in loc.get("set_facts") or [] if isinstance(f, str) and f.strip()])
                for loc in bible.get("locations") or []]
    blocking = [(loc, facts) for loc, facts in blocking if facts]
    if blocking:
        lines.append("Location blocking (set_facts, copied from the bible):")
        for loc, facts in blocking:
            lines.append(f"- {loc.get('id')} ({loc.get('name') or loc.get('id')}): " + " | ".join(f.strip() for f in facts))
    lines.append("The review gate fails (AXIS_MISMATCH, HARD) any beat whose opening_state, action_summary, gaze or "
                 "listener_side contradicts this table.")
    lines.append(END)
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------------ briefs
def _norm(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def resolve_preprod_path(project_dir: Path, raw: Any) -> Path:
    """Resolve a preprod manifest task/answer path strictly inside ``project_dir``.

    Handles relative paths (via ``design_check.resolve_in_film_path``) and legacy/copied manifests whose stored
    absolute paths still point at a source project's ``preprod/...`` folder: any absolute path outside ``project_dir``
    carrying a ``preprod`` segment is rebased onto ``project_dir / "preprod" / <tail>`` and validated inside
    ``project_dir``, so a copied project never reads or mutates its source project.
    """
    root = Path(project_dir).resolve()
    text = str(raw or "").strip()
    if not text:
        raise ValueError("empty preprod path in manifest")
    parts = [seg for seg in re.split(r"[\\/]+", text) if seg]
    p = Path(text)
    is_abs = p.is_absolute() or text.startswith(("/", "\\")) or bool(re.match(r"^[A-Za-z]:", text))
    if not is_abs:
        resolved = design_check.resolve_in_film_path(root, text)
        if resolved is None:
            raise ValueError(f"preprod path escapes project_dir: {raw!r}")
        return Path(resolved)
    if p.is_absolute():
        pdir = root / "preprod"
        abs_p = Path(os.path.abspath(p))
        try:
            real_root = root.resolve()
            real_p = abs_p.resolve()
            if (abs_p.is_relative_to(pdir)
                    and real_p.is_relative_to(real_root)
                    and real_p.is_relative_to(real_root / "preprod")):
                return abs_p
        except OSError:
            pass
    lower_parts = [seg.lower() for seg in parts]
    if "preprod" in lower_parts:
        idx = len(lower_parts) - 1 - lower_parts[::-1].index("preprod")
        tail = parts[idx + 1:]
        if tail:
            rel = "/".join(("preprod", *tail))
            resolved = design_check.resolve_in_film_path(root, rel)
            if resolved is None:
                raise ValueError(f"preprod path escapes project_dir: {raw!r}")
            return Path(resolved)
    raise ValueError(f"preprod path is outside project_dir and has no preprod/ segment: {raw!r}")


_BACKTICK_PREPROD_RE = re.compile(r"`([^`\r\n]*?[\\/]preprod[\\/][^`\r\n]+)`", re.I)


def rebase_task_text(project_dir: Path, text: str) -> str:
    """Rewrite backticked ``.../preprod/...`` paths in a task brief to resolve strictly inside ``project_dir``."""
    def _sub(m: "re.Match[str]") -> str:
        raw = m.group(1)
        try:
            resolved = resolve_preprod_path(project_dir, raw)
        except ValueError:
            return m.group(0)
        return f"`{resolved.as_posix()}`"

    return _BACKTICK_PREPROD_RE.sub(_sub, text)


def rebase_task_brief(project_dir: Path, task_path: Path) -> bool:
    """Rewrite any source-project ``.../preprod/...`` paths inside ``task_path`` in place. Returns True if changed."""
    p = resolve_preprod_path(project_dir, task_path)
    if not p.is_file():
        return False
    old = p.read_text(encoding="utf-8")
    new = rebase_task_text(project_dir, old)
    if new != old:
        p.write_text(new, encoding="utf-8")
        return True
    return False


def _manifest(project_dir: Path) -> Dict[str, Any]:
    return _read_json(Path(project_dir) / "preprod" / "manifest.json")


def load_bible_answer(project_dir: Path) -> Optional[Dict[str, Any]]:
    """The bible answer (or None while it is missing, unreadable, or has no character with a valid axis_gaze)."""
    try:
        man = _manifest(project_dir)
        bible = _read_json(resolve_preprod_path(project_dir, man["bible"]["answer"]))
    except (OSError, ValueError, KeyError):
        return None
    if not isinstance(bible, dict) or not axis_table(bible):
        return None
    return bible


def place_block(task_text: str, block: str) -> str:
    """Replace the AXIS block of a task text, or insert one before the rules when it has none."""
    text = task_text.replace("\r\n", "\n")
    if _BLOCK_RE.search(text):
        return _BLOCK_RE.sub(lambda _m: block, text, count=1)
    if _RULES_ANCHOR in text:
        return text.replace(_RULES_ANCHOR, block + "\n\n" + _RULES_ANCHOR, 1)
    return text.rstrip("\n") + "\n\n" + block + "\n"


def inject_axis(project_dir: Path) -> Dict[str, Any]:
    """Copy the bible's axis table into every chunk task. status: injected | unchanged | no_bible."""
    project_dir = Path(project_dir)
    bible = load_bible_answer(project_dir)
    if bible is None:
        return {"status": "no_bible", "tasks": 0, "changed": 0}
    block = axis_block(bible)
    changed = 0
    chunks = _manifest(project_dir)["chunks"]
    for c in chunks:
        p = resolve_preprod_path(project_dir, c["task"])
        if not p.is_file():
            continue
        old = p.read_text(encoding="utf-8")
        new = rebase_task_text(project_dir, place_block(old, block))
        if _norm(new) != _norm(old):
            p.write_text(new, encoding="utf-8")
            changed += 1
    return {"status": "injected" if changed else "unchanged", "tasks": len(chunks), "changed": changed}


def verify_briefs(project_dir: Path) -> Dict[str, Any]:
    """Every chunk task must carry the AXIS block generated from the bible. Returns {ok, problems: [{task, problem}]}."""
    project_dir = Path(project_dir)
    bible = load_bible_answer(project_dir)
    if bible is None:
        return {"ok": False, "problems": [{"task": "bible", "problem": "no valid bible answer with axis_gaze yet"}]}
    want = _norm(axis_block(bible))
    problems: List[Dict[str, str]] = []
    for c in _manifest(project_dir)["chunks"]:
        name = c["chunk_id"]
        p = resolve_preprod_path(project_dir, c["task"])
        if not p.is_file():
            problems.append({"task": name, "problem": "task file missing"})
            continue
        m = _BLOCK_RE.search(p.read_text(encoding="utf-8").replace("\r\n", "\n"))
        if not m:
            problems.append({"task": name, "problem": "no AXIS block in the brief"})
        elif _norm(m.group(0)) == _norm(PLACEHOLDER):
            problems.append({"task": name, "problem": "AXIS block is still the placeholder (run `preprod axis`)"})
        elif _norm(m.group(0)) != want:
            problems.append({"task": name, "problem": "AXIS block differs from the bible (reversed or stale)"})
    return {"ok": not problems, "problems": problems}


# ------------------------------------------------------------------------------------------------ beats
def _name_patterns(rows: List[Dict[str, Any]]) -> List[tuple]:
    pats = []
    for r in rows:
        names = {r["name"]}
        first = r["name"].split()[0] if r["name"].split() else ""
        if len(first) >= 3:
            names.add(first)
        names.update(a for a in r["aliases"] if len(a) >= 3)
        for n in names:
            pats.append((re.compile(rf"\b{re.escape(n)}\b"), r["id"]))
    return pats


def text_axis_findings(text: str, rows: List[Dict[str, Any]], present: List[str], field: str = "text") -> List[str]:
    """Contradictions between free text and the bible axis. Conservative: a side counts only when its subject is the
    nearest character name before it in the same sentence, with nothing but a short plain phrase between them."""
    by_id = {r["id"]: r for r in rows}
    pats = _name_patterns(rows)
    pair_ok = False
    if len(present) == 2 and all(p in by_id for p in present):
        pair_ok = by_id[present[0]]["axis"] != by_id[present[1]]["axis"]
    out: List[str] = []
    for sent in re.split(r"[.;!?\n]+", text or ""):
        mentions = sorted(((m.end(), cid) for rx, cid in pats for m in rx.finditer(sent)))
        for sm in _SIDE_RE.finditer(sent):
            before = [(e, cid) for e, cid in mentions if e <= sm.start()]
            if not before:
                continue
            end, cid = before[-1]
            between = sent[end:sm.start()]
            if len(between) > _SKIP_BETWEEN or "'s" in between or "’s" in between:
                continue
            if "," in between and between.strip(" ,") != "":
                continue
            if _NOT_POSITION.match(sent[sm.end():sm.end() + 20]):
                continue
            side = "screen-" + sm.group(1).lower()
            row = by_id[cid]
            if _GAZE_WORD.search(between):
                if side != row["axis"]:
                    out.append(f"{field}: {row['name']} ({cid}) looks {side} but the bible axis is {row['axis']}: "
                               f"'{sent.strip()[:110]}'")
            elif pair_ok and cid in present and side != row["stands"]:
                out.append(f"{field}: {row['name']} ({cid}) is placed {side} but facing a partner the bible puts "
                           f"them {row['stands']}: '{sent.strip()[:110]}'")
    return out


def beat_axis_findings(beat: Dict[str, Any], bible: Dict[str, Any]) -> List[str]:
    """Every contradiction of one compiled beat with the bible axis (empty list = consistent)."""
    rows = axis_table(bible)
    if not rows:
        return []
    by_id = {r["id"]: r for r in rows}
    by_name = {r["name"]: r["id"] for r in rows}
    present = [str(p) for p in beat.get("characters_present") or []]
    out: List[str] = []
    for field in ("opening_state", "action_summary"):
        out.extend(text_axis_findings(str(beat.get(field) or ""), rows, present, field))
    spk_raw = str(beat.get("speaker") or "")
    spk = by_name.get(spk_raw) or (spk_raw if spk_raw in by_id else None)
    ots_shd = str(beat.get("ots_shoulder_cid") or "").strip()
    on_cam_lst = str(beat.get("on_camera_listener") or "").strip()
    prim_cid = str(beat.get("primary_character_id") or "").strip()
    if scene_axis_enabled(bible):
        blk_m = (beat.get("blocking") or {}).get("marks") if isinstance(beat.get("blocking"), dict) else None
        if isinstance(blk_m, dict):
            for cid_m, mk_m in blk_m.items():
                if cid_m in by_id and isinstance(mk_m, dict) and str(mk_m.get("side") or "") in ("left", "right"):
                    s_m = "screen-" + str(mk_m["side"])
                    by_id[cid_m] = {**by_id[cid_m], "stands": s_m, "axis": opposite(s_m)}
    if on_cam_lst and on_cam_lst in by_id:
        gaze_subject = on_cam_lst
    elif ots_shd and prim_cid in by_id and prim_cid != ots_shd:
        # Dirty OTS coverage (e.g. listener reaction over speaker's shoulder): `gaze` belongs to the facing subject!
        gaze_subject = prim_cid
    else:
        gaze_subject = spk or (present[0] if len(present) == 1 else None)
    row = by_id.get(gaze_subject or "")
    if row:
        gside = side_of(beat.get("gaze"))
        if gside and gside != row["axis"]:
            out.append(f"gaze: {row['name']} ({row['id']}) gaze '{str(beat.get('gaze'))[:80]}' is {gside} but the "
                       f"bible axis is {row['axis']}")
    spk_row = by_id.get(spk or "")
    if spk_row and not (ots_shd and ots_shd == spk):
        lside = side_of(beat.get("listener_side"))
        if lside and beat.get("listener_anchor") in ("OFF_FRAME", "OTS_FOREGROUND") and lside != spk_row["axis"]:
            out.append(f"listener_side: {spk_row['name']} ({spk_row['id']}) speaks toward {spk_row['axis']} but the listener is "
                       f"placed {lside}")
    if ots_shd and ots_shd in by_id:
        shd_side = side_of(beat.get("ots_shoulder_side"))
        if shd_side and shd_side != by_id[ots_shd]["stands"]:
            shd_row = by_id[ots_shd]
            out.append(f"ots_shoulder_side: {shd_row['name']} ({ots_shd}) foreground shoulder is {shd_side} but the "
                       f"bible puts them {shd_row['stands']}")
    return out
