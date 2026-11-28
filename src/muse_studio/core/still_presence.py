"""WP G8 item 1 (``world_rules.gap_g8_v1``): who is IN the approved still, measured before any video spend.

farmer25_s3 showed three still defects that only the master revealed (lessons L87 / L91 / L92): the same character
twice (S012), a person who is not in ``characters_present`` in the foreground (S054), extra people in an insert. This
module measures the still with the detectors the take gate already uses (``studio_face.face_identity``: YuNet faces,
SFace embeddings, the same ``FACE_MIN_SCORE`` / ``FACE_MIN_HEIGHT`` candidate rule and ``FACE_ID_MIN`` identity bar; no
new model) and compares the people it can see with the shot card:

* HARD ``PRESENCE_DUPLICATE_IDENTITY``: two faces both match the same character's anchor.
* HARD ``PRESENCE_UNLISTED_PERSON``: a face matches a character who is not in the shot's ``characters_present``.
* HARD ``PRESENCE_EXTRA_PERSON``: a large face (>= ``SMALL_FACE_HR``) matches nobody and no listed character is left
  that it could be (a listed person turned away stays UNKNOWN, an extra-type listed character is a crowd, not a count).
* HARD ``PRESENCE_DUPLICATE_BACK_FIGURE``: the shot card says character X is only a foreground shoulder / back of head
  (``foreground_element``), yet a face matching X is also measured: X is in the frame twice.
* UNKNOWN (recorded for the reviewer, never PASS): a listed character with no identified face (back of head, profile,
  small), an unmatched mid-size face, models missing, no still. A back of head carries no face, so a person count
  cannot be measured from faces alone; the still-row reviewer states the count per tile (``scene_row_review``).

Read-only. Flag OFF: nothing here is called. Detector output is injectable (``faces_fn`` / ``refs_fn``) for tests.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    from . import scene_row_review as _sr
except ImportError:  # script-style import (see cli.py)
    from core import scene_row_review as _sr

DUPLICATE = "PRESENCE_DUPLICATE_IDENTITY"
UNLISTED = "PRESENCE_UNLISTED_PERSON"
EXTRA = "PRESENCE_EXTRA_PERSON"
BACK_TWICE = "PRESENCE_DUPLICATE_BACK_FIGURE"
HARD_CODES = (DUPLICATE, UNLISTED, EXTRA, BACK_TWICE)
OK, HARD, UNKNOWN = "OK", "HARD", "UNKNOWN"
FIX = ("re-key the still so that every listed character appears once and nobody else is in frame (add the missing "
       "'nobody else in frame / each person once' line to the shot card or key a second angle), then re-run the check")
# the shot card puts a character at the frame edge as a shoulder / back of head
_BACK_RE = re.compile(r"\b(?:back\s+of\s+(?:the\s+|his\s+|her\s+|[A-Za-z]+['’]s\s+)?head|nape|shoulder|from\s+behind"
                      r"|over[- ]the[- ]shoulder)\b", re.I)
_WORD_RE = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*")
# "<Name>'s [<= 2 words]" right before the shoulder / back phrase: the possessor governs it
_POSS_BEFORE_RE = re.compile(r"([A-Za-z]+)['’]s(?:\s+[A-Za-z-]+){0,2}\s*$")
# "back of <Name>'s head" inside the phrase
_POSS_INNER_RE = re.compile(r"([A-Za-z]+)['’]s\s+head$", re.I)
# "shoulder of [the] <Name>" right after the phrase
_OF_AFTER_RE = re.compile(r"^\s+of\s+(?:the\s+|his\s+|her\s+)?([A-Za-z]+)")
# "from behind [the] [<= 2 words] <Name>" right after the phrase
_BEHIND_AFTER_RE = re.compile(r"^\s+(?:the\s+)?((?:[A-Za-z-]+\s+){0,2}[A-Za-z]+)")
_CLAUSE_RE = re.compile(r"[.;!?,]")
UNBOUND = "*"   # _back_figures: a shoulder / back phrase whose clause and text name nobody


def enabled(bible: Any) -> bool:
    return _sr.g8_enabled(bible)


def _humans(shot: Mapping[str, Any], chars_by_id: Mapping[str, Mapping[str, Any]]) -> Tuple[List[str], List[str]]:
    """(listed named humans, listed extra-type people) of the shot card, in card order."""
    from studio_face.characters import is_animal, is_extra
    listed = [str(c) for c in dict.fromkeys(shot.get("characters_present") or []) if isinstance(c, str)]
    named = [c for c in listed if c in chars_by_id and not is_animal(chars_by_id[c]) and not is_extra(chars_by_id[c])]
    extras = [c for c in listed if c in chars_by_id and is_extra(chars_by_id[c])]
    return named, extras


def _norm_word(w: str) -> str:
    """Lower-case name token of a text word; a possessive 's / ’s is not part of the name (Anna's -> anna)."""
    w = w.replace("’", "'").lower()
    return w[:-2] if w.endswith("'s") else w


def _back_figures(shot: Mapping[str, Any], chars: Sequence[Mapping[str, Any]]) -> Tuple[List[str], List[str]]:
    """``(bound, ambiguous)``: who the card's ``foreground_element`` makes the shoulder / back of head (text only, never
    guessed). Each shoulder / back phrase binds to the name governing it, in this order: the possessor ("Anna's
    shoulder", "back of Anna's head"), "shoulder of <Name>" / "from behind <Name>", the first name of its clause before
    it ("Anna occupies the foreground shoulder, with Ivan ..." -> Anna only), else the only name of its clause. A
    phrase nothing binds leaves its clause's names (the text's, when the clause names nobody) ``ambiguous``: the caller
    reports them UNKNOWN, never OK and never a guessed HARD."""
    from studio_face.characters import name_tokens
    text = str(shot.get("foreground_element") or "")
    if not text or not _BACK_RE.search(text):
        return [], []
    by_tok: Dict[str, List[str]] = {}
    for c in chars:
        if isinstance(c, dict) and c.get("id"):
            for t in name_tokens(c):
                by_tok.setdefault(_norm_word(t), []).append(str(c["id"]))

    def ids_of(word: str) -> List[str]:
        return by_tok.get(_norm_word(word), [])

    def names_in(seg: str) -> List[str]:
        return list(dict.fromkeys(cid for m in _WORD_RE.finditer(seg) for cid in ids_of(m.group(0))))

    bound: List[str] = []
    ambiguous: List[str] = []
    start = 0
    for cut in [m.start() for m in _CLAUSE_RE.finditer(text)] + [len(text)]:
        clause, start = text[start:cut], cut + 1
        for m in _BACK_RE.finditer(clause):
            phrase, after = m.group(0), clause[m.end():]
            got: List[str] = []
            inner = _POSS_INNER_RE.search(phrase)
            if inner:
                got = ids_of(inner.group(1))
            if not got:
                pm = _POSS_BEFORE_RE.search(clause[:m.start()])
                got = ids_of(pm.group(1)) if pm else []
            # "over-the-shoulder view of Ivan": the hyphenated compound names who is SEEN, not whose shoulder it is
            compound = phrase.lower() == "over-the-shoulder"
            if not got and not compound:
                am = (_BEHIND_AFTER_RE if phrase.lower().startswith("from") else _OF_AFTER_RE).match(after)
                got = names_in(am.group(1))[:1] if am else []
            if not got and not compound:
                got = names_in(clause[:m.start()])[:1]
            if not got and not compound and len(names_in(clause)) == 1:
                got = names_in(clause)
            if got:
                bound.extend(got)
            else:   # nobody named ("over her shoulder"): UNBOUND makes the caller treat every listed human as a candidate
                ambiguous.extend(names_in(clause) or names_in(text) or [UNBOUND])
    bound = list(dict.fromkeys(bound))
    return bound, [c for c in dict.fromkeys(ambiguous) if c not in bound]


def _pcts(faces: Sequence[Mapping[str, Any]]) -> str:
    """'35%, 20%': face heights as a share of frame height (no nested same-quote f-string: Python 3.11 is supported)."""
    return ", ".join("{:.0f}%".format(float(f["hr"]) * 100) for f in faces)


def judge(shot: Mapping[str, Any], faces: Sequence[Mapping[str, Any]], refs: Mapping[str, Sequence[Sequence[float]]],
          chars: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """The presence verdict of ONE still: ``{"status": OK|HARD|UNKNOWN, "findings": [..], "unknown": [..], ...}``.
    ``faces``: ``real_faces`` output of the still; ``refs``: character id -> anchor embeddings (every named human)."""
    from studio_face import face_identity as fi
    chars_by_id = {str(c["id"]): c for c in chars if isinstance(c, dict) and c.get("id")}
    named, extras = _humans(shot, chars_by_id)
    cands = fi._candidates(list(faces))
    ident: Dict[str, List[Dict[str, Any]]] = {}
    unmatched: List[Dict[str, Any]] = []
    for f in cands:
        sims = {cid: max(fi.cosine(f["emb"], r) for r in rs) for cid, rs in refs.items() if rs}
        best = max(sims, key=lambda k: sims[k]) if sims else None
        if best is not None and sims[best] >= fi.FACE_ID_MIN:
            ident.setdefault(best, []).append({"hr": float(f["hr"]), "cos": round(sims[best], 3)})
        else:
            unmatched.append({"hr": float(f["hr"]), "best": best, "cos": round(sims[best], 3) if best else None})
    findings: List[Dict[str, str]] = []
    unknown: List[str] = []
    for cid, fs in sorted(ident.items()):
        if cid not in named:
            findings.append({"class": UNLISTED, "character": cid,
                             "finding": f"{cid} is visible (cos {max(x['cos'] for x in fs):.2f}) but is not in characters_present"})
        elif len(fs) > 1:
            findings.append({"class": DUPLICATE, "character": cid,
                             "finding": f"{cid} appears {len(fs)} times (faces {_pcts(fs)} of frame height)"})
    back, back_unbound = _back_figures(shot, chars)
    if UNBOUND in back_unbound:   # a shoulder / back of head the card names nobody for: any listed human may own it
        back_unbound = list(dict.fromkeys([c for c in back_unbound if c != UNBOUND] + named))
    for cid in back:
        if cid in ident and cid in named:
            findings.append({"class": BACK_TWICE, "character": cid,
                             "finding": f"the card makes {cid} the foreground shoulder / back of head, but a face matching "
                                        f"{cid} is also in frame (cos {max(x['cos'] for x in ident[cid]):.2f}): {cid} is there twice"})
    missing = [c for c in named if c not in ident]
    big = [u for u in unmatched if u["hr"] >= fi.SMALL_FACE_HR]
    small = [u for u in unmatched if u["hr"] < fi.SMALL_FACE_HR]
    if len(big) > len(missing) and not extras:
        findings.append({"class": EXTRA, "character": "",
                         "finding": f"{len(big)} large face(s) match nobody ({_pcts(big)} of "
                                    f"frame height) but only {len(missing)} listed character(s) lack a matched face: a person who "
                                    f"is not in characters_present"})
    elif big:
        unknown.append(f"{len(big)} large face(s) match no anchor: a listed character turned away, or a crowd person")
    if small:
        unknown.append(f"{len(small)} small unidentified face(s) (background people?)")
    seen = [c for c in back_unbound if c in ident and c in named]
    if seen:
        unknown.append("the card's foreground shoulder / back of head is not bound to one character ("
                       + ", ".join(back_unbound) + "); " + ", ".join(seen)
                       + " also has a face in frame: check by eye that nobody is there twice")
    for cid in missing:
        unknown.append(f"{cid}: no identified face (back of head, profile, small or cropped): count him by eye")
    status = HARD if findings else (UNKNOWN if unknown else OK)
    return {"status": status, "findings": findings, "unknown": unknown, "faces": len(cands),
            "identified": {c: len(v) for c, v in sorted(ident.items())}, "listed": named,
            "unmatched_large": len(big), "unmatched_small": len(small)}


def _all_refs(project: Path, chars: Sequence[Mapping[str, Any]], refs_fn) -> Dict[str, List[List[float]]]:
    """Anchor embeddings of EVERY named human of the bible (a visible unlisted character must be recognised)."""
    from studio_face import face_identity as fi
    from studio_face.characters import is_cast
    anchors_dir = Path(project) / "assets" / "anchors"
    pack_v2 = fi.ref_pack_v2_for_project(Path(project))
    ids = [str(c["id"]) for c in chars if isinstance(c, dict) and c.get("id") and is_cast(c)]
    ctx = fi.build_context({"characters_present": ids}, list(chars), anchors_dir, ref_pack_v2=pack_v2)
    paths = {cid: [p for p, _ in lst] for cid, lst in (ctx.get("anchors") or {}).items()}
    out = (refs_fn or fi.reference_embeddings_from_paths)(paths) or {}
    return {cid: v for cid, v in out.items() if v}


def check_shots(shots: Sequence[Mapping[str, Any]], bible: Mapping[str, Any], project_dir: Path, *,
                only_ids: Optional[Sequence[str]] = None,
                faces_fn: Optional[Callable[[Path], List[Dict[str, Any]]]] = None,
                refs_fn: Optional[Callable[[Dict[str, List[str]]], Dict[str, List[List[float]]]]] = None
                ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """``(findings, summary)`` for every shot that has a still. ``summary["rows"][shot_id]`` is the ``judge`` result
    (status OK | HARD | UNKNOWN, or UNKNOWN with ``reason`` when nothing could be measured). Never raises; a missing
    model / still is UNKNOWN, never OK."""
    summary: Dict[str, Any] = {"checked": 0, "hard": 0, "unknown": 0, "skipped": None, "rows": {}}
    chars = [c for c in (bible or {}).get("characters") or [] if isinstance(c, dict)]
    keep = set(only_ids) if only_ids is not None else None
    todo = [s for s in shots if isinstance(s, dict) and s.get("shot_id") and (keep is None or str(s["shot_id"]) in keep)]
    if faces_fn is None or refs_fn is None:
        try:
            import cv2  # noqa: F401
            from studio_face.backend import models_available
            if not models_available():
                summary["skipped"] = "MODELS_MISSING"
        except ImportError as exc:
            summary["skipped"] = f"OPENCV_MISSING: {exc}"[:120]
    if summary["skipped"]:
        for s in todo:
            summary["rows"][str(s["shot_id"])] = {"status": UNKNOWN, "reason": summary["skipped"], "findings": [], "unknown": [summary["skipped"]]}
        summary["unknown"] = len(todo)
        return [], summary
    if faces_fn is None:
        def faces_fn(path: Path) -> List[Dict[str, Any]]:  # noqa: E306 - the take gate's own detector on the still
            import cv2
            from studio_face import face_identity as fi
            img = cv2.imread(str(path))
            return fi.real_faces(img) if img is not None else []
    try:
        refs = _all_refs(Path(project_dir), chars, refs_fn)
    except Exception as exc:  # noqa: BLE001 - never a silent pass: every row is UNKNOWN
        reason = f"REFS_ERROR: {type(exc).__name__}: {exc}"[:160]
        summary["skipped"] = reason
        for s in todo:
            summary["rows"][str(s["shot_id"])] = {"status": UNKNOWN, "reason": reason, "findings": [], "unknown": [reason]}
        summary["unknown"] = len(todo)
        return [], summary
    out: List[Dict[str, Any]] = []
    for s in todo:
        sid = str(s["shot_id"])
        ff = str(s.get("first_frame_path") or "")
        if ff and not Path(ff).is_absolute():
            ff = str(Path(project_dir) / ff)
        if not ff or not Path(ff).is_file():
            summary["rows"][sid] = {"status": UNKNOWN, "reason": "NO_STILL", "findings": [], "unknown": ["no still on disk"]}
            summary["unknown"] += 1
            continue
        try:
            rep = judge(s, faces_fn(Path(ff)), refs, chars)
        except Exception as exc:  # noqa: BLE001
            rep = {"status": UNKNOWN, "reason": f"ERROR: {type(exc).__name__}: {exc}"[:160], "findings": [],
                   "unknown": ["presence check crashed"]}
        summary["rows"][sid] = rep
        summary["checked"] += 1
        if rep["status"] == HARD:
            summary["hard"] += 1
            for f in rep["findings"]:
                out.append({"source": "still_presence", "class": f["class"], "severity": "HARD", "shot_id": sid,
                            "beat_id": s.get("beat_id"), "finding": f["finding"], "fix": FIX})
        elif rep["status"] == UNKNOWN:
            summary["unknown"] += 1
    return out, summary
