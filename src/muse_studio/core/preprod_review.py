"""Pre-production review gate: runs after `preprod finish`, before any keyframe is sent.

Three lenses per chapter -- continuity, story flow, generability -- over the compiled beats and shots.

* Deterministic code checks run first (free, instant). They are the HARD gate for what a rule can decide.
* LLM lenses (Claude Code subagents, one per lens per chapter, in parallel) catch what a rule cannot. They answer with
  findings plus an optional whitelisted patch to one beat. Story flow is report-only unless world_rules.review_s1_v1
  is on: then it may patch too, and any lens finding of a ship-blocking class is HARD until an applied patch or a lead
  waiver with a reason (preprod/review/waivers.json) closes it.
* One fix round: patches are applied to ``beats.json``, the project is recompiled, re-rated and RED shots are restaged.
  A HARD code check that still fails, or a HARD lens finding that got no applied patch, stays OPEN and blocks keyframes
  (exit 6).

A code-only run carries the last report's open HARD lens findings: only a full review closes them.

Enforcement: ``keyframes_block`` reads the report's ``keyframes_blocked``; the lane autopilot does not send a scene
keyframe (``KF_*``) while it is set (override: run spec ``allow_open_review``, logged). Manual ``lane-design spec`` and
a direct ``pool_runner keyframes`` do not check it.

Outputs: ``PREPROD_REVIEW.json`` and ``PREPROD_REVIEW.md`` in the project folder.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    from . import preprod as P
    from . import addressee as _addr
    from . import director_wiring as _dw, stale_lock as _stale
    from .film_ledger_lock import film_ledger_lock
    from .preprod_axis import axis_block, beat_axis_findings
    from . import kf_staging
    from . import causal_state as _causal
    from . import location_graph as _lgraph
    from . import set_facts_guard as _sfguard
    from . import a1_fields as _a1
    from . import gap_g1 as _g1
    from . import muse_io_budget as _mio
    from . import coverage_variety as _cv
    from . import still_continuity as _sc
    from . import blocking as _blk
    from .screenplay_compiler import ScreenplayCompiler
except ImportError:  # pragma: no cover - legacy flat import path
    from core import preprod as P
    from core import addressee as _addr
    from core import director_wiring as _dw, stale_lock as _stale
    from core.film_ledger_lock import film_ledger_lock
    from core.preprod_axis import axis_block, beat_axis_findings
    from core import kf_staging
    from core import causal_state as _causal
    from core import location_graph as _lgraph
    from core import set_facts_guard as _sfguard
    from core import a1_fields as _a1
    from core import gap_g1 as _g1
    from core import muse_io_budget as _mio
    from core import coverage_variety as _cv
    from core import still_continuity as _sc
    from core import blocking as _blk
    from core.screenplay_compiler import ScreenplayCompiler

LENSES = ("continuity", "story_flow", "generability")
PATCH_FIELDS = ("opening_state", "action_summary", "framing", "gaze", "camera_angle", "subtext", "characters_present")
PATCHING_LENSES = ("continuity", "generability")  # story_flow is report-only unless S1_FLAG is on
# world_rules.review_s1_v1 (default OFF, only JSON true): see the module docstring
S1_FLAG = "review_s1_v1"
WAIVERS_FILE = "waivers.json"  # preprod/review/: {"waivers": [{"key": <finding key>, "reason": "why it ships"}]}
# one class word is enough: time of day, opening state, arrival / exit, prop custody / state, unestablished element
_S1_WORD = re.compile(r"(?:TIME|DAY|NIGHT|DAYTIME|NIGHTTIME|DAYLIGHT|OPENING|ARRIV\w*|APPEAR\w*|DISAPPEAR\w*|VANISH\w*|"
                      r"EXIT\w*|CUSTODY|LOCK|LOCKED|UNESTABLISH\w*|UNPLANT\w*)")
_CLASH_NOTE = ("patch refused: another finding or a restage set the same beat field to something else. Edit the beat "
               "and waive this finding, or re-answer the lens")
_LOST_NOTE = ("the beat no longer carries the patch an earlier review applied (edited or restaged since). Edit the "
              "beat back or waive this finding, or re-answer the lens")
SEVERITIES = ("HARD", "WARN", "OK")
MAX_CAST_IN_FRAME = 3
EXIT_REVIEW_OPEN = 6
EXIT_REVIEW_WAITING = 2
EXIT_REVIEW_REJECTED = 3
REPORT_FILE = "PREPROD_REVIEW.json"

_STOP = frozenset("""the and with from that this into over onto then than they them their there while where when his her
its out off for are was were has have had not but all any one two own per via near after before again just only very
more most some such like each both toward towards across behind beside around under until inside outside through""".split())
_DAY = re.compile(r"\b(dawn|sunrise|morning|noon|midday|afternoon|golden|daylight|sunny)\b", re.I)
_NIGHT = re.compile(r"\b(night|midnight|moonlit|moonlight|dusk|nighttime)\b", re.I)


# ------------------------------------------------------------------------------------------------ helpers
def review_dir(project_dir: Path) -> Path:
    return P.preprod_dir(project_dir) / "review"


def _file_sha256_safe(path: Path) -> Optional[str]:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except OSError:
        return None


_VALID_CHECKS_VERSIONS = frozenset({
    f"{base}{g7}{sd}{p1c}"
    for base in ("preprod-review/3", "preprod-review/4")
    for g7 in ("", "+gap-g7/1")
    for sd in ("", "+scene-drama/1")
    for p1c in ("", "+p1-causality/1")
})


def _is_sha256_hex(val: Any) -> bool:
    return isinstance(val, str) and len(val) == 64 and all(c in "0123456789abcdef" for c in val.lower())


def _is_valid_verify_block(v: Any) -> Tuple[bool, Optional[int]]:
    if not isinstance(v, dict):
        return False, None
    rnd = v.get("round")
    if type(rnd) is not int or rnd < 1:
        return False, None
    vbeats = v.get("beats")
    vanswered = v.get("answered")
    if not isinstance(vbeats, list) or not vbeats:
        return False, None
    if not isinstance(vanswered, list) or not vanswered:
        return False, None
    if not all(isinstance(a, str) and a in LENSES for a in vanswered):
        return False, None
    return True, rnd


def _read_review_beats(path: Path) -> List[Dict[str, Any]]:
    """Both the screenplay list and the authored-contract mirror are read-only lens inputs."""
    data = P._read_json(path)
    rows = data.get("beats") if isinstance(data, dict) else data
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"{path}: expected a list of beat objects")
    return rows


def _film_chapters_from_beats(project_dir: Path) -> List[str]:
    bp = Path(project_dir) / "beats.json"
    if not bp.is_file():
        return []
    try:
        raw = json.loads(bp.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            raw = raw.get("beats") or []
        if not isinstance(raw, list):
            return []
        chs: List[str] = []
        for b in raw:
            if isinstance(b, dict) and b.get("chapter_id"):
                ch = str(b["chapter_id"]).strip()
                if ch and ch not in chs:
                    chs.append(ch)
        return chs
    except (OSError, ValueError):
        return []


def _valid_lens_answer_file(path: Path, expected_lens: str = "", expected_chapter: str = "") -> bool:
    if not path.is_file():
        return False
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict):
        return False
    lens_v = str(doc.get("lens") or "").strip()
    ch_v = str(doc.get("chapter_id") or "").strip()
    if not lens_v or not ch_v or not isinstance(doc.get("findings"), list):
        return False
    if expected_lens and lens_v != expected_lens:
        return False
    if expected_chapter and ch_v != expected_chapter:
        return False
    return True


def _collect_reviewed_hashes(project_dir: Path, verify_rnd: Optional[int] = None) -> Dict[str, Any]:
    """Snapshot SHA-256 digests of beats, story_bible, shots_manifest, review_state, lens answers, and verify artifacts."""
    pdir = Path(project_dir)
    out: Dict[str, Any] = {
        "beats_sha256": _file_sha256_safe(pdir / "beats.json"),
        "bible_sha256": _file_sha256_safe(pdir / "story_bible.json"),
        "manifest_sha256": _file_sha256_safe(pdir / "shots_manifest.json"),
    }
    state_path = pdir / "preprod" / "review" / "review_state.json"
    st_sha = _file_sha256_safe(state_path)
    if st_sha:
        out["review_state_sha256"] = st_sha
    ans_dir = pdir / "preprod" / "answers"
    ans_hashes: Dict[str, str] = {}
    if state_path.is_file():
        try:
            st = json.loads(state_path.read_text(encoding="utf-8"))
            for t in (st.get("lens_tasks") or []) if isinstance(st, dict) else []:
                if isinstance(t, dict) and t.get("answer"):
                    aname = Path(str(t["answer"])).name
                    asha = _file_sha256_safe(ans_dir / aname)
                    if asha:
                        ans_hashes[aname] = asha
        except (OSError, ValueError):
            pass
    if ans_hashes:
        out["answers_sha256"] = dict(sorted(ans_hashes.items()))
    if verify_rnd is not None:
        vst_path = pdir / "preprod" / "review" / f"verify_r{verify_rnd:02d}_state.json"
        vst_sha = _file_sha256_safe(vst_path)
        if vst_sha:
            out["verify_state_sha256"] = vst_sha
        v_ans_hashes: Dict[str, str] = {}
        if vst_path.is_file():
            try:
                vst = json.loads(vst_path.read_text(encoding="utf-8"))
                skipped_v = set((vst.get("skipped") or []) if isinstance(vst, dict) else [])
                for t in (vst.get("tasks") or []) if isinstance(vst, dict) else []:
                    if isinstance(t, dict) and t.get("lens") not in skipped_v and t.get("answer"):
                        aname = Path(str(t["answer"])).name
                        asha = _file_sha256_safe(ans_dir / aname)
                        if asha:
                            v_ans_hashes[aname] = asha
            except (OSError, ValueError):
                pass
        if v_ans_hashes:
            out["verify_answers_sha256"] = dict(sorted(v_ans_hashes.items()))
    return out


def _pending_lens_tasks(project_dir: Path) -> Tuple[bool, int, List[str]]:
    """Return (has_review_state, unanswered_or_invalid_count, expected_answer_names) deriving required chapters from beats.json."""
    state_path = Path(project_dir) / "preprod" / "review" / "review_state.json"
    if not state_path.is_file():
        return False, 0, []
    try:
        st = json.loads(state_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return True, 1, []
    tasks = st.get("lens_tasks") if isinstance(st, dict) else None
    if not isinstance(tasks, list) or not tasks:
        return True, 1, []
    ans_dir = Path(project_dir) / "preprod" / "answers"
    unanswered = 0
    seen_pairs: Set[Tuple[str, str]] = set()
    seen_answer_files: Dict[str, Tuple[str, str]] = {}
    ans_names: List[str] = []
    for t in tasks:
        if not isinstance(t, dict):
            unanswered += 1
            continue
        ch_id = str(t.get("chapter_id") or "").strip()
        lens_name = str(t.get("lens") or "").strip()
        if ch_id and lens_name:
            seen_pairs.add((ch_id, lens_name))
        raw_ans = str(t.get("answer") or "").strip()
        ans_name = Path(raw_ans).name if raw_ans else ""
        if ans_name:
            prev_pair = seen_answer_files.get(ans_name)
            if prev_pair is not None and prev_pair != (ch_id, lens_name):
                unanswered += 1
            else:
                seen_answer_files[ans_name] = (ch_id, lens_name)
            ans_names.append(ans_name)
        local_ans = (ans_dir / ans_name) if ans_name else None
        if not (local_ans and _valid_lens_answer_file(local_ans, expected_lens=lens_name, expected_chapter=ch_id)):
            unanswered += 1
    state_chapters = [str(ch or "").strip() for ch in (st.get("chapters") or []) if str(ch or "").strip()] if isinstance(st.get("chapters"), list) else []
    film_chapters = _film_chapters_from_beats(project_dir)
    req_chapters = sorted(set(state_chapters) | set(film_chapters))
    if not req_chapters:
        unanswered += 1
    for ch_s in req_chapters:
        for req_lens in LENSES:
            if (ch_s, req_lens) not in seen_pairs:
                unanswered += 1
    return True, unanswered, sorted(set(ans_names))


def _unsettled_blocking_lens_finding(
    ans_dir: Path,
    ans_hashes: Mapping[str, Any],
    findings_list: Sequence[Any],
    *,
    s1_on: bool,
) -> Optional[str]:
    """R7-H01: verify every HARD (and S1-blocking WARN when `s1_on`) finding inside the chapter lens answer files on disk
    has a corresponding `fixed` or `waived` row in `PREPROD_REVIEW.json['findings']`, so replacing a chapter lens answer
    and refreshing `reviewed_hashes` (or both hash dicts) can NEVER preserve a false PASS."""
    settled = _settled_index(findings_list)
    for aname in sorted(ans_hashes.keys()):
        ap = ans_dir / Path(str(aname)).name
        if not ap.is_file():
            return f"missing answer file {aname}"
        try:
            adoc = json.loads(ap.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return f"unreadable answer file {aname}"
        if not isinstance(adoc, dict) or not isinstance(adoc.get("findings"), list):
            return f"malformed answer file {aname}"
        alens = str(adoc.get("lens") or "").strip()
        for af in adoc["findings"]:
            if not isinstance(af, dict):
                return f"non-object finding in {aname}"
            asev = str(af.get("severity") or "").strip().upper()
            acls = str(af.get("class") or "").strip().upper()
            abid = str(af.get("beat_id") or "").strip()
            is_s1_warn = s1_on and asev == "WARN" and is_s1_class(acls)
            if (asev == "HARD" or is_s1_warn) and not _finding_settled(settled, alens, acls, abid, af.get("finding")):
                return f"{alens}|{acls}|{abid} in {aname}"
    return None


def _norm_ft(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _ft_digest(text: Any) -> str:
    return hashlib.sha256(_norm_ft(text).encode("utf-8")).hexdigest()


class _SettledIndex:
    """R8-H02 / R9-H01: what a report row settles is bound to (lens, class, beat_id, exact finding text), one row per
    answer finding (a second HARD with the same wording needs a second settled row). A row the D32 coverage-elsewhere
    pass rewrote carries `orig_finding_sha256`, the digest of the full original wording."""

    def __init__(self, findings_list: Sequence[Any]) -> None:
        self.exact: Dict[Tuple[str, str, str, str], int] = {}
        self.cover_digest: Dict[Tuple[str, str, str], int] = {}
        self.waivers = {}
        self.used_waivers = {}
        for fr in findings_list:
            if not isinstance(fr, Mapping):
                continue
            src = str(fr.get("source") or "").strip()
            cls = str(fr.get("class") or "").strip().upper()
            bid = str(fr.get("beat_id") or "").strip()
            raw_txt = str(fr.get("finding") or "")
            if str(fr.get("status") or "open").strip().lower() in ("fixed", "waived"):
                mf_list = fr.get("merged_findings")
                segs = [s for s in (_norm_ft(x) for x in mf_list) if s] if isinstance(mf_list, list) and mf_list else []
                for seg in segs or [_norm_ft(raw_txt)]:
                    k = (src, cls, bid, seg)
                    counts = self.waivers if fr.get("status") == "waived" else self.exact
                    counts[k] = counts.get(k, 0) + 1
            if cls == "COVERAGE_ELSEWHERE":
                dg = fr.get("orig_finding_sha256")
                if isinstance(dg, str) and dg:
                    k3 = (src, bid, dg)
                    self.cover_digest[k3] = self.cover_digest.get(k3, 0) + 1

    def consume(self, lens: str, cls: str, bid: str, text: Any) -> bool:
        nt = _norm_ft(text)
        if not nt:
            return False
        k = (lens, cls, bid, nt)
        if self.used_waivers.get(k, 0) < self.waivers.get(k, 0):
            self.used_waivers[k] = self.used_waivers.get(k, 0) + 1
            return True
        if self.exact.get(k, 0) > 0:
            self.exact[k] -= 1
            return True
        if re.search(r"MUST[\W_]*SHOW", cls):
            k3 = (lens, bid, _ft_digest(text))
            if self.cover_digest.get(k3, 0) > 0:
                self.cover_digest[k3] -= 1
                return True
        return False


def _settled_index(findings_list: Sequence[Any]) -> _SettledIndex:
    return _SettledIndex(findings_list)


def _finding_settled(index: _SettledIndex, lens: str, cls: str, bid: str, text: Any) -> bool:
    return index.consume(lens, cls, bid, text)


_VERIFY_STATE_RE = re.compile(r"verify_r(\d+)_state\.json$")


def _archive_verify_trail(project_dir: Path) -> None:
    """R9-H02 / R9-M01: a fresh full `review_gate(code_only=False)` supersedes any prior verify trail on disk by moving
    live `verify_r*` files into `stale/`, so live files in `preprod/review/` always belong strictly to the active review."""
    rdir = review_dir(project_dir)
    adir = P.preprod_dir(project_dir) / "answers"
    tag = str(int(time.time() * 1000))
    for base_d, pat in ((rdir, "verify_r*"), (adir, "verify_r*.json")):
        if not base_d.is_dir():
            continue
        for fp in sorted(base_d.glob(pat)):
            if not fp.is_file():
                continue
            dst_dir = base_d / STALE_DIR
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst = dst_dir / fp.name
            if dst.exists():
                dst = dst_dir / f"{fp.stem}.{tag}{fp.suffix}"
            fp.replace(dst)


def _valid_verify_tasks(doc: dict, rnd: int) -> bool:
    tasks = doc.get("tasks")
    skipped = doc.get("skipped")
    digest = doc.get("digest")
    if (doc.get("round") != rnd or not isinstance(tasks, list) or len(tasks) != len(LENSES)
            or not isinstance(skipped, list) or len(skipped) >= len(LENSES)
            or not isinstance(digest, str) or not digest.strip()):
        return False
    if not all(isinstance(t, dict) and t.get("lens") in LENSES and
               Path(str(t.get("answer"))).name == f"verify_r{rnd:02d}_{t['lens']}.{digest[:8]}.json"
               for t in tasks):
        return False
    if sorted(t["lens"] for t in tasks) != sorted(LENSES) or not all(x in LENSES for x in skipped):
        return False
    if len(set(skipped)) != len(skipped):
        return False
    applied = doc.get("applied")
    return applied is None or (isinstance(applied, dict) and applied.get("round") == rnd
                               and applied.get("skipped") == skipped
                               and applied.get("answered") == sorted(set(LENSES) - set(skipped)))


def _valid_verify_findings(rows: Any) -> bool:
    return isinstance(rows, list) and all(
        isinstance(f, dict) and f.get("severity") in SEVERITIES
        and all(isinstance(f.get(k), str) and f[k].strip() for k in ("beat_id", "class", "finding"))
        for f in rows
    )


def _verify_history_broken(
    pdir: Path,
    current_round: Optional[int],
    findings_list: Optional[Sequence[Any]] = None,
    *,
    shared_idx: Optional[_SettledIndex] = None,
    s1_on: bool = False,
) -> Optional[str]:
    """R8-H03 / R9-H02: every live verify round other than the current round in `preprod/review/` that was ever applied (or left
    answers on disk) must be readable, non-invalidated, with non-skipped answers present and valid, and (when
    `findings_list` is given) every HARD / S1-blocking finding in those answers must be a settled row of the report.
    No file-local anchor skip is trusted; only a fresh full `review_gate(code_only=False)` archives old trails."""
    rdir = pdir / "preprod" / "review"
    adir = pdir / "preprod" / "answers"
    if not rdir.is_dir():
        return None
    idx = shared_idx or _SettledIndex(findings_list or [])
    for sp in sorted(rdir.glob("verify_r*_state.json")):
        m = _VERIFY_STATE_RE.search(sp.name)
        if not m or sp.name != f"verify_r{int(m.group(1)):02d}_state.json":
            return "invalid verify state filename"
        if int(m.group(1)) == current_round:
            continue
        rr = int(m.group(1))
        try:
            sdoc = json.loads(sp.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return f"verify round {rr} state unreadable"
        if not isinstance(sdoc, dict) or not _valid_verify_tasks(sdoc, rr):
            return f"verify round {rr} state malformed"
        applied_doc = sdoc.get("applied")
        if isinstance(applied_doc, dict) and applied_doc.get("full_review_invalidated") is True:
            return f"verify round {rr} invalidated the full review"
        skipped = {str(x) for x in (sdoc.get("skipped") or [])}
        tasks = [t for t in sdoc["tasks"] if isinstance(t, dict)]
        names = [(str(t.get("lens") or "").strip(), Path(str(t.get("answer") or "")).name) for t in tasks]
        any_answer = any(n and (adir / n).is_file() for _l, n in names)
        if not isinstance(applied_doc, dict) and not any_answer:
            continue   # prepared, never applied, nothing answered
        if not isinstance(applied_doc, dict):
            return f"verify round {rr} has unapplied answers"
        # verify_gate deduplicates active waivers across rounds. Fixed rows stay consumed.
        idx.used_waivers.clear()
        for tlens, tname in names:
            if tlens in skipped:
                if (adir / tname).is_file():
                    return f"verify round {rr} skipped answer present"
                continue
            ap = adir / tname if tname else None
            if ap is None or not ap.is_file():
                return f"verify round {rr} answer {tname or tlens} missing"
            try:
                adoc = json.loads(ap.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return f"verify round {rr} answer {tname} unreadable"
            if (
                not isinstance(adoc, dict)
                or adoc.get("lens") != tlens
                or adoc.get("round") != rr
                or not _valid_verify_findings(adoc.get("findings"))
                or not isinstance(adoc.get("closed"), list)
            ):
                return f"verify round {rr} answer {tname} invalid"
            if findings_list is not None:
                bad = _verify_answer_unsettled(adoc, tlens, findings_list or [], s1_on=s1_on, index=idx)
                if bad:
                    return f"verify round {rr} answer {tname} has unsettled blocking finding ({bad})"
    return None


def _verify_answer_unsettled(adoc: Mapping[str, Any], lens: str, findings_list: Sequence[Any], *, s1_on: bool,
                             index: Optional[_SettledIndex] = None) -> Optional[str]:
    """R8-H03: a HARD (or S1-blocking WARN) finding inside a verify answer on disk must be a settled row of the report."""
    idx = index if index is not None else _SettledIndex(findings_list)
    for af in adoc.get("findings") or []:
        if not isinstance(af, Mapping):
            return "non-object finding"
        asev = str(af.get("severity") or "").strip().upper()
        acls = str(af.get("class") or "").strip().upper()
        abid = str(af.get("beat_id") or "").strip()
        if (asev == "HARD" or (s1_on and asev == "WARN" and is_s1_class(acls))) and not idx.consume(lens, acls, abid, af.get("finding")):
            return f"{lens}|{acls}|{abid}"
    return None


def keyframes_block(project_dir: Path) -> str:
    """Why scene keyframes may not be sent now ("" = they may): fail-closed on unreadable/malformed report,
    missing/non-bool keyframes_blocked, missing/non-int/negative summary.hard_open, non-int exit_code, open HARD rows
    in findings list, obsolete checks_version, missing schema_version, forged verify block, missing/tampered
    review_state.json or lens answers, or stale reviewed_hashes across beats/bible/manifest/state/answers."""
    pdir = Path(project_dir)
    path = pdir / REPORT_FILE
    has_state, unanswered, expected_answers = _pending_lens_tasks(pdir)
    if not path.is_file():
        if has_state:
            return f"{REPORT_FILE} missing while preprod lens review tasks are pending"
        if (pdir / "shots_manifest.json").is_file() and (
            (pdir / "preprod" / "manifest.json").is_file()
            or (pdir / "story_bible.json").is_file()
            or (pdir / "handoff_lock.json").is_file()
            or (pdir / "cs_handoff_meta.json").is_file()
        ):
            return f"{REPORT_FILE} missing (film has not completed preprod review)"
        return ""
    try:
        rep = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(rep, dict):
            return f"{REPORT_FILE} cannot be read (TypeError)"
        kb = rep.get("keyframes_blocked")
        if not isinstance(kb, bool):
            return f"{REPORT_FILE} is incomplete (missing or non-bool keyframes_blocked)"
        is_real_film = (
            (pdir / "beats.json").is_file()
            or (pdir / "story_bible.json").is_file()
            or (pdir / "preprod" / "manifest.json").is_file()
            or (pdir / "handoff_lock.json").is_file()
            or (pdir / "cs_handoff_meta.json").is_file()
            or has_state
            or bool(rep.get("lenses_verified"))
            or isinstance(rep.get("reviewed_hashes"), dict)
            or ("verify" in rep and rep.get("verify") is not None)
        )
        summary = rep.get("summary")
        if summary is not None and not isinstance(summary, dict):
            return f"{REPORT_FILE} is incomplete (invalid summary)"
        if is_real_film and not isinstance(summary, dict):
            return f"{REPORT_FILE} is incomplete (missing or invalid summary)"
        hard_open_n = summary.get("hard_open") if isinstance(summary, dict) else None
        if hard_open_n is not None and (type(hard_open_n) is not int or hard_open_n < 0):
            return f"{REPORT_FILE} is incomplete (invalid summary.hard_open)"
        if is_real_film and type(hard_open_n) is not int:
            return f"{REPORT_FILE} is incomplete (missing or invalid summary.hard_open)"
        if kb:
            if rep.get("lens_pending") and not hard_open_n:
                return f"{REPORT_FILE}: lens review pending (beats or bible changed since the lens answers were asked)"
            return f"{REPORT_FILE} has {'unresolved' if hard_open_n is None else hard_open_n} open HARD finding(s)"
        if type(hard_open_n) is int and hard_open_n > 0:
            return f"{REPORT_FILE} has {hard_open_n} open HARD finding(s)"
        if rep.get("lens_pending"):
            return f"{REPORT_FILE}: lens review pending (beats or bible changed since the lens answers were asked)"
        ec = rep.get("exit_code")
        if ec is not None and type(ec) is not int:
            return f"{REPORT_FILE} is incomplete (non-int exit_code)"
        if ec in (EXIT_REVIEW_WAITING, EXIT_REVIEW_REJECTED, EXIT_REVIEW_OPEN):
            return f"{REPORT_FILE} exited {ec} (review incomplete or open)"
        if rep.get("code_only") is True and rep.get("lenses_verified") is not True:
            return f"{REPORT_FILE}: lens review pending (code-only report cannot unblock keyframes)"
        if not is_real_film:
            return ""
        if rep.get("schema_version") != P.SCHEMA_VERSION:
            return f"{REPORT_FILE} is incomplete (invalid schema_version {rep.get('schema_version')!r})"
        # R8-H03: a verify pass that found the full review tampered stays invalidated until review_gate() runs again
        if rep.get("full_review_invalidated") is True or (
            isinstance(rep.get("verify"), dict) and rep["verify"].get("full_review_invalidated") is True
        ):
            return f"{REPORT_FILE}: full review invalidated by a verify pass (run the full review again)"
        expected_cv: Optional[str] = None
        _b_kb: Dict[str, Any] = {}
        bible_path_kb = pdir / "story_bible.json"
        if bible_path_kb.is_file():
            try:
                _b_kb = json.loads(bible_path_kb.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return f"{REPORT_FILE} cannot verify checks_version (story_bible.json unreadable)"
            if not isinstance(_b_kb, dict):
                return f"{REPORT_FILE} cannot verify checks_version (story_bible.json invalid)"
            expected_cv = _checks_version(_b_kb)
        if expected_cv is not None:
            if rep.get("checks_version") != expected_cv:
                return f"{REPORT_FILE} has mismatched checks_version ({rep.get('checks_version')!r} != {expected_cv!r})"
        elif rep.get("checks_version") not in _VALID_CHECKS_VERSIONS:
            return f"{REPORT_FILE} has unsupported checks_version ({rep.get('checks_version')!r})"
        findings_list = rep.get("findings")
        if not isinstance(findings_list, list):
            return f"{REPORT_FILE} is incomplete (missing findings list)"
        open_hard_rows = [
            f for f in findings_list
            if isinstance(f, dict)
            and str(f.get("severity") or "").strip().upper() == "HARD"
            and str(f.get("status") or "open").strip().lower() not in ("fixed", "waived")
        ]
        if open_hard_rows:
            return f"{REPORT_FILE} has {len(open_hard_rows)} open HARD finding(s) in findings list"
        if rep.get("lenses_verified") is not True or type(ec) is not int or ec != 0:
            return f"{REPORT_FILE}: lens review pending (missing lenses_verified=True or exit_code=0)"
        rev_hashes = rep.get("reviewed_hashes")
        if not isinstance(rev_hashes, dict):
            return f"{REPORT_FILE} is incomplete (missing reviewed_hashes)"
        if "full_review_hashes" in rep:
            full_rh = rep.get("full_review_hashes")
            if not isinstance(full_rh, dict) or not full_rh:
                return f"{REPORT_FILE} is incomplete (invalid full_review_hashes)"
            for fk_rh in ("beats_sha256", "bible_sha256", "manifest_sha256", "review_state_sha256", "answers_sha256"):
                if fk_rh in full_rh or fk_rh in rev_hashes:
                    if full_rh.get(fk_rh) != rev_hashes.get(fk_rh):
                        return f"{REPORT_FILE} is inconsistent (reviewed_hashes disagrees with full_review_hashes on {fk_rh})"
        _s1_kb = s1_enabled(_b_kb) if _b_kb else False
        for fname, hkey in (
            ("beats.json", "beats_sha256"),
            ("story_bible.json", "bible_sha256"),
            ("shots_manifest.json", "manifest_sha256"),
        ):
            want = rev_hashes.get(hkey)
            exists_now = (pdir / fname).is_file()
            cur = _file_sha256_safe(pdir / fname)
            if not want or not _is_sha256_hex(want):
                return f"{REPORT_FILE} is incomplete (missing or invalid {hkey})"
            if not exists_now or not cur:
                return f"{REPORT_FILE} is stale ({fname} missing after review)"
            if cur != want:
                return f"{REPORT_FILE} is stale ({fname} changed after review)"
        has_verify_key = "verify" in rep and rep.get("verify") is not None
        if not has_verify_key and any(k in rev_hashes for k in ("verify_state_sha256", "verify_answers_sha256")):
            return f"{REPORT_FILE} is incomplete (verify block missing but reviewed_hashes record a verify pass)"
        if not has_verify_key:
            # R9-H02: deleting the verify block and its hashes does not hide a verify trail of this full review on disk
            broken_trail = _verify_history_broken(pdir, None, findings_list, s1_on=_s1_kb)
            if broken_trail:
                return f"{REPORT_FILE} is stale ({broken_trail})"
        if has_verify_key:
            valid_v, v_rnd = _is_valid_verify_block(rep.get("verify"))
            if not valid_v or v_rnd is None:
                return f"{REPORT_FILE} is incomplete (invalid verify block)"
            want_vst = rev_hashes.get("verify_state_sha256")
            if not _is_sha256_hex(want_vst):
                return f"{REPORT_FILE} is incomplete (missing verify_state_sha256)"
            vst_path = pdir / "preprod" / "review" / f"verify_r{v_rnd:02d}_state.json"
            if _file_sha256_safe(vst_path) != want_vst:
                return f"{REPORT_FILE} is stale (verify state missing or changed after review)"
            try:
                vst_doc = json.loads(vst_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return f"{REPORT_FILE} is incomplete (unreadable verify state)"
            v_block = rep.get("verify")
            if (
                not isinstance(vst_doc, dict)
                or vst_doc.get("round") != v_rnd
                or not (isinstance(vst_doc.get("digest"), str) and vst_doc["digest"].strip())
                or vst_doc.get("applied") != v_block
                or not isinstance(vst_doc.get("tasks"), list)
                or not _valid_verify_tasks(vst_doc, v_rnd)
            ):
                return f"{REPORT_FILE} is incomplete (invalid verify state contents)"
            v_task_lenses = {
                str(t.get("lens") or "").strip()
                for t in vst_doc["tasks"]
                if isinstance(t, dict)
            }
            if not set(LENSES).issubset(v_task_lenses):
                return f"{REPORT_FILE} is incomplete (verify state missing required lenses)"
            v_skipped = {str(s) for s in (v_block.get("skipped") or [])}
            if len(v_skipped) >= len(LENSES):
                return f"{REPORT_FILE} is incomplete (all verify lenses skipped)"
            v_ans_hashes = rev_hashes.get("verify_answers_sha256")
            if not isinstance(v_ans_hashes, dict) or not v_ans_hashes:
                return f"{REPORT_FILE} is incomplete (missing verify_answers_sha256)"
            ans_dir = pdir / "preprod" / "answers"
            v_idx = _SettledIndex(findings_list)
            for t in vst_doc["tasks"]:
                if not isinstance(t, dict):
                    return f"{REPORT_FILE} is incomplete (malformed verify task)"
                tlens = str(t.get("lens") or "").strip()
                tname = Path(str(t.get("answer") or "")).name
                if tlens in v_skipped:
                    if (ans_dir / tname).is_file():
                        return f"verify round {v_rnd} skipped answer present"
                    continue
                if not tname or tname not in v_ans_hashes:
                    return f"{REPORT_FILE} is incomplete (verify answer {tname or tlens} missing from reviewed_hashes)"
                v_ap = ans_dir / tname
                if not _is_sha256_hex(v_ans_hashes.get(tname)) or _file_sha256_safe(v_ap) != v_ans_hashes.get(tname):
                    return f"{REPORT_FILE} is stale (verify answer {tname} missing or changed after review)"
                try:
                    v_adoc = json.loads(v_ap.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    return f"{REPORT_FILE} is stale (verify answer {tname} unreadable)"
                if (
                    not isinstance(v_adoc, dict)
                    or v_adoc.get("lens") != tlens
                    or v_adoc.get("round") != v_rnd
                    or not _valid_verify_findings(v_adoc.get("findings"))
                    or not isinstance(v_adoc.get("closed"), list)
                ):
                    return f"{REPORT_FILE} is stale (verify answer {tname} invalid)"
                unsettled_va = _verify_answer_unsettled(v_adoc, tlens, findings_list, s1_on=_s1_kb, index=v_idx)
                if unsettled_va:
                    return f"{REPORT_FILE} has unverified blocking verify finding ({unsettled_va} in {tname})"
            broken_hist = _verify_history_broken(pdir, v_rnd, findings_list, s1_on=_s1_kb, shared_idx=v_idx)
            if broken_hist:
                return f"{REPORT_FILE} is stale ({broken_hist})"
            for aname, want_asha in v_ans_hashes.items():
                if not _is_sha256_hex(want_asha) or _file_sha256_safe(ans_dir / Path(aname).name) != want_asha:
                    return f"{REPORT_FILE} is stale (verify answer {aname} missing or changed after review)"
            rdir_kb = pdir / "preprod" / "review"
            prior_verify_full = False
            if rdir_kb.is_dir():
                for vp_kb in rdir_kb.glob("verify_r*_state.json"):
                    if not vp_kb.is_file():
                        continue
                    try:
                        vdoc_kb = json.loads(vp_kb.read_text(encoding="utf-8-sig"))
                        if not isinstance(vdoc_kb, dict) or vdoc_kb.get("had_full_review") is True:
                            prior_verify_full = True
                            break
                    except (OSError, ValueError):
                        prior_verify_full = True
                        break
            has_prior_full_trace = (
                v_rnd > 1
                or v_block.get("had_full_review") is True
                or vst_doc.get("had_full_review") is True
                or isinstance(rep.get("full_review_hashes"), dict)
                or prior_verify_full
                or (rdir_kb.is_dir() and any(
                    p_kb.name.startswith("review_")
                    or (p_kb.name.endswith("_view.md") and not p_kb.name.startswith("verify_"))
                    or p_kb.name in ("applied_patches.json", "merge_state.json")
                    for p_kb in rdir_kb.iterdir()
                ))
            )
            if has_state or has_prior_full_trace or rev_hashes.get("review_state_sha256") or rev_hashes.get("answers_sha256"):
                if not has_state:
                    return f"{REPORT_FILE} is stale (review_state.json missing after review)"
                if unanswered > 0:
                    return f"{REPORT_FILE}: lens review pending ({unanswered} unanswered or invalid lens answer(s))"
                want_st = rev_hashes.get("review_state_sha256")
                if not _is_sha256_hex(want_st) or _file_sha256_safe(pdir / "preprod" / "review" / "review_state.json") != want_st:
                    return f"{REPORT_FILE} is stale (review_state.json missing or changed after review)"
                ans_hashes = rev_hashes.get("answers_sha256")
                if not isinstance(ans_hashes, dict) or not ans_hashes:
                    return f"{REPORT_FILE} is incomplete (missing answers_sha256)"
                for aname in expected_answers:
                    if aname not in ans_hashes:
                        return f"{REPORT_FILE} is incomplete (answer {aname} missing from reviewed_hashes)"
                for aname, want_asha in ans_hashes.items():
                    if not _is_sha256_hex(want_asha) or _file_sha256_safe(ans_dir / Path(aname).name) != want_asha:
                        return f"{REPORT_FILE} is stale (lens answer {aname} changed after review)"
                unsettled_v = _unsettled_blocking_lens_finding(ans_dir, ans_hashes, findings_list, s1_on=_s1_kb)
                if unsettled_v:
                    return f"{REPORT_FILE} has unverified blocking lens finding ({unsettled_v})"
        else:
            if not has_state:
                return f"{REPORT_FILE}: lens review pending (preprod review_state.json missing)"
            if unanswered > 0:
                return f"{REPORT_FILE}: lens review pending ({unanswered} unanswered or invalid lens answer(s))"
            want_st = rev_hashes.get("review_state_sha256")
            if not _is_sha256_hex(want_st):
                return f"{REPORT_FILE} is incomplete (missing review_state_sha256)"
            cur_st = _file_sha256_safe(pdir / "preprod" / "review" / "review_state.json")
            if cur_st != want_st:
                return f"{REPORT_FILE} is stale (review_state.json changed after review)"
            ans_hashes = rev_hashes.get("answers_sha256")
            if not isinstance(ans_hashes, dict) or not ans_hashes:
                return f"{REPORT_FILE} is incomplete (missing answers_sha256)"
            ans_dir = pdir / "preprod" / "answers"
            for aname in expected_answers:
                if aname not in ans_hashes:
                    return f"{REPORT_FILE} is incomplete (answer {aname} missing from reviewed_hashes)"
            for aname, want_asha in ans_hashes.items():
                if not _is_sha256_hex(want_asha):
                    return f"{REPORT_FILE} is incomplete (invalid answer digest for {aname})"
                cur_asha = _file_sha256_safe(ans_dir / Path(aname).name)
                if not cur_asha:
                    return f"{REPORT_FILE} is stale (lens answer {aname} missing after review)"
                if cur_asha != want_asha:
                    return f"{REPORT_FILE} is stale (lens answer {aname} changed after review)"
            unsettled_f = _unsettled_blocking_lens_finding(ans_dir, ans_hashes, findings_list, s1_on=_s1_kb)
            if unsettled_f:
                return f"{REPORT_FILE} has unverified blocking lens finding ({unsettled_f})"
    except (OSError, ValueError, AttributeError) as exc:
        return f"{REPORT_FILE} cannot be read ({type(exc).__name__})"
    # G04: live pre-keyframe check for runtime drift decision under model_first_preprod_v1 (R3-H01/R3-H02 fail-closed parity!)
    if (pdir / "story_bible.json").is_file() and (pdir / "shots_manifest.json").is_file():
        try:
            _bbl_rt = json.loads((pdir / "story_bible.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return "runtime drift undecided (INPUT_UNREADABLE): story_bible.json is malformed or unreadable JSON"
        if not isinstance(_bbl_rt, dict):
            return "runtime drift undecided (INPUT_UNREADABLE): story_bible.json must be a JSON object"
        _wr_rt = _bbl_rt.get("world_rules") if isinstance(_bbl_rt.get("world_rules"), dict) else {}
        if _wr_rt.get(MODEL_FIRST_FLAG) is True:
            try:
                _man_rt = json.loads((pdir / "shots_manifest.json").read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return "runtime drift undecided (INPUT_UNREADABLE): shots_manifest.json is malformed or unreadable JSON"
            if not isinstance(_man_rt, dict):
                return "runtime drift undecided (INPUT_UNREADABLE): shots_manifest.json must be a JSON object"
            _raw_shots_rt = _man_rt.get("shots")
            if _raw_shots_rt is not None and _raw_shots_rt != []:
                _rt_chk = P.evaluate_runtime_drift_decision(pdir, _raw_shots_rt, _bbl_rt)
                if not _rt_chk.get("ok"):
                    return f"runtime drift undecided ({_rt_chk.get('status')}): {_rt_chk.get('detail')}"
    return ""


def _runtime_rows(pdir_rt: Path, bbl_rt: Dict[str, Any], man_rt: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    shots_rt = list((man_rt or {}).get("shots") or []) if isinstance(man_rt, dict) else []
    if not shots_rt:
        return []
    rt_chk = P.evaluate_runtime_drift_decision(pdir_rt, shots_rt, bbl_rt)
    if rt_chk.get("ok"):
        return []
    wr_rt = bbl_rt.get("world_rules") if isinstance(bbl_rt.get("world_rules"), dict) else {}
    sev_rt = "HARD" if wr_rt.get(MODEL_FIRST_FLAG) is True else "WARN"
    return [_finding("RUNTIME_DRIFT_UNDECIDED", sev_rt, None, str(rt_chk.get("detail") or "runtime drift undecided"))]


def s1_enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get(S1_FLAG) is True


# world_rules.preprod_verify_v1 (default OFF, only JSON true): the WP P round 4b lens-only verify pass at the round cap
VERIFY_FLAG = "preprod_verify_v1"


def verify_enabled(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get(VERIFY_FLAG) is True


def is_s1_class(name: str) -> bool:
    """True when a lens finding class names a ship-blocking defect (the lenses coin their own class names)."""
    words = re.findall(r"[A-Z0-9]+", str(name).upper())
    if any(_S1_WORD.fullmatch(w) for w in words) or "_MUST_SHOW_" in f"_{'_'.join(words)}_":
        return True
    # WP P round 4b: a prop alone is not a blocking class (HAND_ON_SMALL_PROP, TEXT_NUMBER_ON_PROP are generability
    # advisories); a prop's state is (prop custody is caught by CUSTODY above)
    if {"PROP", "PROPS"} & set(words) and "STATE" in words:
        return True
    return "STATE" in words and any(w.startswith(("MISMATCH", "JUMP")) for w in words)


def _lens_key(row: Dict[str, Any]) -> str:
    """What a waiver names: this lens, beat, class and wording. A re-worded finding needs a new waiver."""
    raw = json.dumps([row.get("source"), row.get("beat_id"), row.get("class"), row.get("finding")], ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _load_waivers(project_dir: Path) -> Tuple[Dict[str, str], str]:
    """({finding key: reason}, problem). A waiver without a reason waives nothing; nor does an unreadable file."""
    path = review_dir(project_dir) / WAIVERS_FILE
    if not path.is_file():
        return {}, ""
    try:
        rows = list(json.loads(path.read_text(encoding="utf-8-sig"))["waivers"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {}, f"{WAIVERS_FILE} cannot be read ({type(exc).__name__}): nothing is waived"
    usable = [w for w in rows if isinstance(w, dict) and w.get("key") and isinstance(w.get("reason"), str)
              and w["reason"].strip()]
    bad = len(rows) - len(usable)
    problem = f"{bad} waiver(s) without a key or a reason waive nothing" if bad else ""
    return {str(w["key"]): w["reason"].strip() for w in usable}, problem


def _s1_judge(row: Dict[str, Any], waivers: Dict[str, str]) -> bool:
    """Make a lens row of an S1 class HARD and apply the lead's waiver. True when it is waived."""
    if not is_s1_class(row["class"]):
        return False
    row["key"] = _lens_key(row)
    if row["severity"] != "HARD":
        row.update(severity="HARD", lens_severity=row["severity"])
        if row.get("status") == "noted":
            row["status"] = "open"
    reason = waivers.get(row["key"])
    if reason and row.get("status", "open") != "fixed":
        row.update(status="waived", waiver_reason=reason)
        return True
    return False


def _lens_row(lens: str, f: Dict[str, Any]) -> Dict[str, Any]:
    row = _finding(str(f["class"]).strip().upper(), f["severity"], f["beat_id"], str(f["finding"]).strip(), lens=lens)
    row.update(patch=f.get("patch"), status="open")
    if isinstance(f.get("orig_finding_sha256"), str):
        row["orig_finding_sha256"] = f["orig_finding_sha256"]
    return row


def _lens_rows_unapplied(answers: List[Dict[str, Any]], beats: List[Dict[str, Any]], applied: set,
                         waivers: Dict[str, str]) -> List[Dict[str, Any]]:
    """S1 rows for a run that writes no beat (code-only, or an early stop): a patch counts only once it was applied,
    or when the beat already carries it."""
    by_id = {b["beat_id"]: b for b in beats}
    out: List[Dict[str, Any]] = []
    for ans in answers:
        for f in ans.get("findings") or []:
            row = _lens_row(ans["lens"], f)
            if f.get("patch"):
                key = _patch_key(ans["lens"], f)
                if key in applied and _lost_patch(row, by_id[f["beat_id"]]):
                    row["note"] = _LOST_NOTE
                elif key in applied:
                    row.update(status="fixed", no_change=True,
                               note="patch applied by an earlier review; edits since kept")
                elif _patch_in_beat(row, by_id[f["beat_id"]]):
                    row.update(status="fixed", no_change=True, note="the beat already carries this patch")
                else:
                    row["note"] = (_CLASH_NOTE if "refused:" + key in applied
                                   else "patch not applied yet: run the full review")
            if not _s1_judge(row, waivers) and row["severity"] == "WARN" and row["status"] == "open":
                row["status"] = "noted"
            out.append(row)
    return out


def _merge_lens_rows(first: List[Dict[str, Any]], more: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = {_lens_key(r) for r in first}
    return first + [r for r in more if _lens_key(r) not in seen]


def _s1_rows_on_disk(project_dir: Path, beats: List[Dict[str, Any]], bible: Dict[str, Any],
                     waivers: Dict[str, str], audio_mode: str = "native_drama",
                     cinematic_cutaways: bool = False) -> List[Dict[str, Any]]:
    """The lens answers on disk, judged without writing anything. A rejected answer is one open HARD row."""
    if not (review_dir(project_dir) / "review_state.json").is_file():
        return []
    try:
        val = validate_review_answers(project_dir, beats, bible, audio_mode, cinematic_cutaways)
        rejected = sorted(val["rejected"])
        rows = _lens_rows_unapplied(val["ok"], beats, _load_applied(project_dir), waivers)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        rejected, rows = [f"review_state.json ({type(exc).__name__})"], []
    if rejected:
        bad = _finding("LENS_ANSWER_UNREADABLE", "HARD", None,
                       f"lens answers cannot be judged: {', '.join(rejected[:6])}", lens="report")
        rows.append({**bad, "status": "open"})
    return rows


def _open_lens_findings(project_dir: Path, waivers: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """HARD lens findings the last report left open. A code-only run reads no lens answers, so it cannot close them.
    A report that exists but cannot be read counts as one open finding: what it held is unknown."""
    path = Path(project_dir) / REPORT_FILE
    if not path.is_file():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8")).get("findings") or []
        if waivers is not None:   # S1_FLAG on
            rows = [dict(f) for f in rows]
            for f in rows:
                if f.get("source") in LENSES and f.get("status") != "fixed" and is_s1_class(f.get("class")):
                    f.pop("waiver_reason", None)
                    f["status"] = "open"
                    _s1_judge(f, waivers)
        keep = [f for f in rows if f.get("source") != "code" and f.get("severity") == "HARD"
                and f.get("status") in (("open", "waived") if waivers is not None else ("open",))]
        return [{**f, "note": "from the last full review; only a full review can close it"} for f in keep]
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        unknown = _finding("PRIOR_REVIEW_UNREADABLE", "HARD", None,
                           f"the last {REPORT_FILE} could not be read, so its open lens findings are unknown; "
                           "only a full review can close this", lens="report")
        return [{**unknown, "status": "open"}]


def _tokens(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z][a-z'-]{3,}", (text or "").lower()) if w not in _STOP]


def _stem(w: str) -> str:
    return w[:5]


def _finding(code: str, severity: str, beat_id: Optional[str], text: str, shot_id: Optional[str] = None,
             lens: str = "code") -> Dict[str, Any]:
    return {"source": lens, "class": code, "severity": severity, "beat_id": beat_id, "shot_id": shot_id,
            "finding": text}


def _beat_text(b: Dict[str, Any]) -> str:
    return " ".join(str(b.get(k) or "") for k in ("action_summary", "opening_state", "framing", "subtext",
                                                    "foreground_element", "gaze"))


def _voice_text(b: Dict[str, Any]) -> str:
    """What a beat says out loud (narration + dialogue): a carrier of a story fact, not a picture of it (D6)."""
    return " ".join(str(b.get(k) or "") for k in ("narration", "dialogue"))


def _first_names(bible: Dict[str, Any]) -> Dict[str, Tuple[str, int]]:
    """{character id: (text that names them, regex flags)}. An ordinary name is its first word, matched as written. A
    name led by an article ("the farm dog") is the whole phrase after the article, in any case; "a"/"an" counts as an
    article only before a lower-case word, so a person called "An Nguyen" keeps their name. A name led by a
    possessive ("Bryce's student") is the whole phrase, in any case: its first word names someone else."""
    out: Dict[str, Tuple[str, int]] = {}
    for c in bible.get("characters") or []:
        words = (c.get("name") or "").split()
        article = len(words) > 1 and (words[0].lower() == "the"
                                      or (words[0].lower() in ("a", "an") and words[1][:1].islower()))
        possessive = len(words) > 1 and re.fullmatch(r"[^\W\d_]+['’]s", words[0], re.I) is not None
        name = " ".join(words[1:]) if article else (" ".join(words) if possessive else "".join(words[:1]))
        if len(name) >= 3:
            out[c["id"]] = (name.replace("’", "'"), re.I if article or possessive else 0)
    return out


def _unlisted_in(text: str, present: List[str], firsts: Dict[str, Tuple[str, int]]) -> List[Tuple[str, str]]:
    """[(character id, name)] named in ``text`` who are not in ``present``. A name that only occurs inside a longer
    name of another character ("Bryce" in "Bryce's student") is that other character's mention, not theirs."""
    text = text.replace("’", "'")   # a curly apostrophe is the same name (same length: offsets hold)
    hits = [(cid, name, m.start(), m.end()) for cid, (name, flags) in firsts.items()
            for m in re.finditer(rf"(?<![\w'-]){re.escape(name)}(?![\w-])", text, flags)]
    found: List[Tuple[str, str]] = []
    for cid, name, a, z in hits:
        if cid in present or any(o != cid and oa <= a and z <= oz and (oz - oa) > (z - a)
                                 for o, _, oa, oz in hits):
            continue
        if (cid, name) not in found:
            found.append((cid, name))
    return found


# ------------------------------------------------------------------------------------------------ code checks
# a remote line as director_pass reads a contract; "PA" (public address) only as the capital word, never a name "Pa"
_REMOTE_MODE = re.compile(r"(?i:phone|remote|voice|video|called|off-screen)|\bPA\b")
_INTERCUT_CUT = re.compile(r"intercut|parallel|cross-?cut", re.I)


def _remote_mode(b: Dict[str, Any]) -> str:
    """How the line reaches the listener: a dict contract's ``mode``; a string contract's mode segment (the one after
    "Speaker -> Listener;", never a listener / gaze / props segment); and the addressee ("PHONE:<who>")."""
    contract = b.get("contract")
    parts = [str(b.get("addressee") or "")]
    if isinstance(contract, dict):
        parts.append(str(contract.get("mode") or ""))
    elif isinstance(contract, str):
        segs = contract.split(";")
        if len(segs) > 1 and not re.match(r"\s*(?:listener|gaze|props)\b", segs[1], re.I):
            parts.append(segs[1])
    return " ".join(parts)


def _is_intercut(b: Dict[str, Any]) -> bool:
    """A beat marked as one end of an intercut: its line reaches the listener by phone / video / voice, or its
    transition says intercut / parallel. director_pass keeps such a location change inside one scene id, so the review
    does not call it a jump."""
    return bool(_REMOTE_MODE.search(_remote_mode(b)) or _INTERCUT_CUT.search(str(b.get("transition_in") or "")))


def _presence_hidden_findings(bible: Dict[str, Any], manifest: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """blocking_v1 presence findings (WARN; PRESENCE_CUT_HIDDEN is HARD with presence_edge_v1 on).

    * ``PRESENCE_HIDDEN`` (presence_edge_v1 off): a medium single whose same-depth-band (or nearer) neighbour is staged
      off-frame makes the model draw an empty mark ("people pop in and out").
    * ``PRESENCE_CUT_HIDDEN``: a medium / tight single (MCU included) whose present neighbour is off-frame although the
      adjacent shot of the scene shows both people together: the cut makes the partner pop in and out. Marks cannot
      tell (a derived ``back`` mark hides a person who stands right beside the subject), so the cut is the evidence;
      the fix is a two-shot / edge restage, not a prompt retry."""
    try:
        from muse_studio.core import blocking as _blk
    except ImportError:  # pragma: no cover - legacy flat import path
        from core import blocking as _blk
    if not manifest or not _blk.enabled(bible):
        return []
    edge_on = _blk.edge_enabled(bible)
    shots = [s for s in manifest.get("shots") or [] if isinstance(s.get("blocking"), dict)]
    out: List[Dict[str, Any]] = []
    for i, s in enumerate(shots):
        blk = s["blocking"]
        in_frame, off = list(blk.get("in_frame") or []), list(blk.get("off_frame") or [])
        hidden = [] if edge_on else _blk.edge_candidates(
            str(blk.get("tier") or ""), in_frame, off, blk.get("marks") or {},
            s.get("primary_character_id"), reverse=blk.get("plate") == "reverse")
        if hidden:
            out.append(_finding(
                "PRESENCE_HIDDEN", "WARN", s.get("beat_id"),
                f"medium single keeps {', '.join(hidden)} off-frame on the same depth band: the model may draw an "
                "empty mark. Set world_rules.presence_edge_v1: true (partner partly in frame at the edge) or "
                "restage the shot as MCU", s.get("shot_id")))
            continue
        if len(in_frame) != 1 or blk.get("tier") not in ("medium", "tight") or not off:
            continue
        together = sorted({o for k in (i - 2, i - 1, i + 1, i + 2) if 0 <= k < len(shots)
                           and shots[k]["blocking"].get("scene") == blk.get("scene")
                           for o in off if in_frame[0] in (shots[k]["blocking"].get("in_frame") or [])
                           and o in (shots[k]["blocking"].get("in_frame") or [])})
        if together:
            out.append(_finding(
                "PRESENCE_CUT_HIDDEN", "HARD" if edge_on else "WARN", s.get("beat_id"),
                f"{', '.join(together)} is off-frame here but stands in frame with {in_frame[0]} in a shot within 2 cuts: "
                "the cut makes the partner pop in and out. Restage as a two-shot, or give this shot an edge presence "
                "(mark the neighbour on the subject's depth band)", s.get("shot_id")))
    return out


def _face_free_as_compiled(bible: Mapping[str, Any], beat: Mapping[str, Any], shot: Mapping[str, Any]) -> bool:
    """R5 (r5u2 B009, flag preprod_patch_per_beat_v1): the face-free insert test the compiler ran on this shot. The
    director pass marks an insert `lead_face_required: false` on the beats it compiles (never in beats.json) and the
    shot carries the mark, so LOOK_TOKEN_DRIFT read the unmarked beat and raised HARD on a phone-photo insert whose
    face traits the compiler had left out on purpose. Same selector as the compiler (gap_g3_v1 -> v2)."""
    view = {**beat, **{k: shot[k] for k in ("lead_face_required", "framing_gate") if k in shot}}
    if _causal.gap_g3_enabled(bible):
        return ScreenplayCompiler._is_face_free_insert_v2(view)
    return ScreenplayCompiler._is_face_free_insert(view)


def _source_id(bid: str) -> str:
    """The source beat of a compiled shot's beat id: a director-pass fill (``<beat>__dp_...``) and a compiler staging
    shot (``<beat>__st_...``, reaction cutaways) belong to their anchor."""
    return re.split(r"__(?:dp|st)_", bid, maxsplit=1)[0]


def _whos(f: Mapping[str, Any]) -> Tuple[str, ...]:
    """Who a shot finding is about: PRESENCE_CUT_HIDDEN names the off-frame partners first. A patch that hides one more
    person on a beat that already had the finding adds a finding, so the key carries the person."""
    if f.get("class") == "PRESENCE_CUT_HIDDEN":
        head = str(f.get("finding") or "").split(" is off-frame", 1)[0]
        return tuple(x.strip() for x in head.split(",") if x.strip()) or ("",)
    return ("",)


def shot_keys(findings: Sequence[Mapping[str, Any]]) -> set:
    """(source beat, class, person) of every HARD beat finding of `shot_code_findings`."""
    return {(str(f["beat_id"]), str(f["class"]), w) for f in findings
            if f.get("severity") == "HARD" and f.get("beat_id") is not None for w in _whos(f)}


def shot_code_findings(bible: Mapping[str, Any], beats: Sequence[Mapping[str, Any]],
                       audio_mode: str = "native_drama", cinematic_cutaways: bool = False
                       ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """WP P round 4: the code findings that exist only on compiled shots (PRESENCE_CUT_HIDDEN), computed in memory the
    way `finish` builds them - the director pass (when on), then the compiler - so a patch can be judged on what its
    beats will compile to. Round 3's accepted director patch reframed four beats into singles next to two-shots and the
    beat-level gate could not see it. Beat ids are mapped back to their source beat (a fill counts for its anchor).
    Returns (findings, error): a director pass / compile failure is ([], its message), so a gate can reject a patch
    whose beats no longer compile while the beats before it did."""
    bible = copy.deepcopy(dict(bible))
    if not _blk.enabled(bible):
        return [], None
    work = copy.deepcopy([dict(b) for b in beats])
    try:
        if _dw.enabled(bible):
            work = _dw.direct(bible, work, {})["beats"]
        manifest = ScreenplayCompiler.compile_shots(bible=bible, beats=work, audio_mode=audio_mode, strict_bible=False,
                                                    cinematic_cutaways=cinematic_cutaways)
    except Exception as exc:   # noqa: BLE001 - a gate reports a compile failure, it never crashes the loop
        return [], f"{type(exc).__name__}: {str(exc)[:200]}"
    out = []
    for f in _presence_hidden_findings(bible, manifest):
        if f.get("beat_id") is not None:
            f = {**f, "beat_id": _source_id(str(f["beat_id"]))}
        out.append(f)
    return out, None


def _unsure_segments(project_dir: Path) -> List[str]:
    """Segment ids `preprod prepare` split off an overlapping caption without knowing the speaker (D7)."""
    try:
        man = P._read_json(P._manifest_path(project_dir))
    except (OSError, ValueError):
        return []
    return list(man.get("overlap_splits") or [])


_G7_QUOTE = re.compile(
    r'"[^"\n]+"|“[^”\n]+”'
    # Single quotes close only after punctuation or before the end / punctuation, so a plural possessive
    # ("the dogs' owner") is not read as a closing quote.
    r"|(?<!\w)'(?:[^'\n]|'(?=\w))+?(?:(?<=[.!?,…])'|'(?=\s*$|[,.;:!?]))"
    r"|‘[^\n]+?(?:(?<=[.!?,…])’|’(?=\s*$|[,.;:!?]))")
_G7_SPEECH_VERB = re.compile(
    r"\b(said|says|asked|replied|whispered|muttered|shouted|exclaimed|murmured|exhaled)\b", re.I)
_G7_SPEAKER_SELF = {"i", "you", "we"}   # "I said "stay" for a reason." is the character speaking, not narration


def _dialogue_narration_leak(text: str) -> bool:
    """Quoted speech with an outside attribution/action, rather than a quoted word inside spoken dialogue."""
    quotes = list(_G7_QUOTE.finditer(text))
    if not quotes:
        return False
    outside = text
    for match in reversed(quotes):
        outside = outside[:match.start()] + " " + outside[match.end():]
    if not re.search(r"\w", outside):
        return False
    for verb in _G7_SPEECH_VERB.finditer(outside):
        before = re.findall(r"[\w']+", outside[:verb.start()])
        if not before or before[-1].lower() not in _G7_SPEAKER_SELF:
            return True
    for m in quotes:
        prefix = text[:m.start()].rstrip()
        # Narration before the quote ends in a clause mark: 'Then, quietly, "..."', 'He smiled. "Stay here"'.
        if re.search(r"\w", prefix) and re.search(r"[,:;.!?…]$", prefix):
            return True
        # A closed sentence in quotes followed by a new capitalised sentence: '"Go." He turns away.'
        if re.search(r"[.!?…]\s*$", m.group()[1:-1]) and re.match(r"\s*[A-Z]", text[m.end():]):
            return True
    return False


_NEGATION_RE = re.compile(
    r"\b(?:never|not|no\s+longer|does\s+not|did\s+not|doesn't|didn't|won't|cannot|can't|"
    r"refuses?\s+to|refused\s+to|fails?\s+to)\b",
    re.IGNORECASE,
)
_BENIGN_WITHOUT_RE = re.compile(
    r"\bwithout\s+(?:speaking|saying|talking|accusing|looking|hesitating|pausing|blinking|moving|"
    r"smiling|frowning|flinching|waving|answering|turning|stopping|raising|touching|disturbing|lifting)\b",
    re.IGNORECASE,
)
_ACTION_WITHOUT_RE = re.compile(r"\bwithout\s+\w+ing\b", re.IGNORECASE)
_TRANSFER_VERB = (
    r"(?:gives?|giving|hands?|handing|passes?|passing|offers?|offering|shows?|returns?|returning|"
    r"sends?|sending|slips?|slipping|delivers?|delivering|pays?|paying|leaves?|leaving|"
    r"entrusts?|entrusting|slides?|sliding|nudges?|nudging|hands?\s+over)"
)
_POSSESSIVE_SPATIAL_DEST_NOUNS = frozenset({
    "side", "hand", "hands", "palm", "palms", "fingers", "lap", "desk", "ledge",
    "counter", "table", "pocket", "coat", "chair", "seat", "door", "gate", "feet",
    "arm", "arms", "reach", "half", "end", "edge", "corner", "spot", "space",
    "plate", "tray", "bag", "folder", "box", "drawer", "shelf", "threshold", "mat",
})
_POSS_SPATIAL_ALT = "|".join(sorted(_POSSESSIVE_SPATIAL_DEST_NOUNS))
_RECIPIENT_NP_RE = (
    r"(?:to|toward|towards|onto|into)\s+(?:(?:the|his|her|their|a|an)\s+)?"
    r"([A-Za-z][a-z]{1,20})(?:['’]s\s+(?:(?:left|right|open|empty|outstretched|near|far)\s+)?"
    r"([A-Za-z][a-z]{1,20}(?:['’]s\s+[A-Za-z][a-z]{1,20})?))?\b"
)
_TRANSFER_TO_RE = re.compile(
    rf"\b([A-Z][a-z]{{1,20}})\b[^.;\n]{{0,35}}?\b{_TRANSFER_VERB}\b"
    rf"[^.;\n]{{0,65}}?\b{_RECIPIENT_NP_RE}",
)
_TRANSFER_DITRANSITIVE_RE = re.compile(
    rf"\b([A-Z][a-z]{{1,20}})\b[^.;\n]{{0,20}}?\b{_TRANSFER_VERB}\s+"
    rf"([A-Z][a-z]{{1,20}})(?:['’]s\s+([A-Za-z][a-z]{{1,20}}(?:['’]s\s+[A-Za-z][a-z]{{1,20}})?))?\s+"
    rf"(?:the|a|an|his|her|their|its|\d)\b",
)
_SPEAKER_PREFIX_LEAK_RE = re.compile(
    r"^\s*(?:[A-Z][A-Z0-9 .'\-]{1,24}|[A-Z][a-z]{1,18}(?:\s+[A-Z][a-z]{1,18}){0,2}):\s*\S"
)
_SHORT_FACT_NOUNS = {
    "key", "lot", "pen", "bus", "car", "gun", "box", "bag", "map", "doc",
    "day", "tax", "fee", "law", "sum", "tag", "pin", "red", "ink", "lid",
}
_NUM_CODE_RE = re.compile(r"\b\d+(?:[:,./-]\d+)*\b")
_LABELED_NUM_RE = re.compile(r"\b([a-z]{3,})\s*(?:#|no\.?|number)?\s*(\d+(?:[:,./-]\d+)*)\b", re.IGNORECASE)
_NUM_UNIT_RE = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(dollars?|usd|euros?|eur|pounds?|gbp|yen|cents?|"
    r"minutes?|mins?|hours?|hrs?|days?|weeks?|months?|years?|miles?|feet|meters?|km|kg|lbs?|percent)\b",
    re.IGNORECASE,
)
_UNIT_CANON = {
    "dollar": "usd", "dollars": "usd", "usd": "usd", "$": "usd",
    "euro": "eur", "euros": "eur", "eur": "eur", "€": "eur",
    "pound": "gbp", "pounds": "gbp", "gbp": "gbp", "£": "gbp",
    "yen": "jpy", "cent": "cent", "cents": "cent",
    "minute": "min", "minutes": "min", "min": "min", "mins": "min",
    "hour": "hr", "hours": "hr", "hr": "hr", "hrs": "hr",
    "day": "day", "days": "day", "week": "week", "weeks": "week",
    "month": "month", "months": "month", "year": "year", "years": "year",
    "mile": "mile", "miles": "mile", "feet": "ft", "meter": "m", "meters": "m",
    "km": "km", "kg": "kg", "lb": "lb", "lbs": "lb", "percent": "pct", "%": "pct",
}
_TRANSFER_OBJ_TO_RE = re.compile(
    rf"\b([A-Z][a-z]{{1,20}})\b[^.;\n]{{0,35}}?\b({_TRANSFER_VERB})\s+([^.;\n]{{2,75}}?)\s+"
    rf"{_RECIPIENT_NP_RE}"
)
_TRANSFER_OBJ_ONLY_RE = re.compile(
    rf"\b([A-Z][a-z]{{1,20}})\b[^.;\n]{{0,35}}?\b({_TRANSFER_VERB})\s+(?:the|a|an|his|her|their|its)\s+"
    rf"([a-z][a-z\s'\-]{{1,45}}?)(?=[.,;!?]|$|\s+(?:over|back|down|away|out|in|on|at|by|across|past|through|while|without)\b)",
)
_PROMPT_NEG_BOILERPLATE_RE = re.compile(
    r"(?:the\s+camera\s+does\s+not\s+move[^.,;]*|"
    r"no\s+(?:hands|face|new\s+lettering|on-screen\s+text|background\s+music|speech|extra\s+fingers|fused\s+digits|lead\s+character|head\s+nodding)[^.,;]*|"
    r"nobody\s+looks\s+into\s+the\s+lens|"
    r"zero\s+(?:scene\s+cuts|camera\s+angle\s+changes|speaking|mouth\s+opening|lip\s+movement|unattended\s+object\s+movement))",
    re.IGNORECASE,
)
_CLAUSE_BOUND_SPLIT_RE = re.compile(r"[.!?;]+|\b(?:while|whereas|but)\b", re.IGNORECASE)
_TRANSFER_OBJ_DITRANS_RE = re.compile(
    rf"\b([A-Z][a-z]{{1,20}})\b[^.;\n]{{0,20}}?\b({_TRANSFER_VERB})\s+"
    rf"([A-Z][a-z]{{1,20}})(?:['’]s\s+([A-Za-z][a-z]{{1,20}}(?:['’]s\s+[A-Za-z][a-z]{{1,20}})?))?\s+"
    rf"(?:the|a|an|his|her|their|its)\s+([a-z][a-z\s'\-]{{1,40}}?)(?=[.,;!?]|$|\s+(?:at|on|in|by|after|before|without|while)\b)"
)
_ANY_TRANSFER_VERB_RE = re.compile(rf"\b{_TRANSFER_VERB}\b", re.IGNORECASE)
_OBJ_MODIFIER_WORDS = frozenset({
    "the", "a", "an", "his", "her", "their", "its", "my", "our", "your", "this", "that",
    "brass", "gold", "silver", "iron", "steel", "metal", "wood", "wooden", "plastic", "paper",
    "old", "new", "small", "large", "big", "tiny", "heavy", "light", "red", "blue", "green",
    "black", "white", "yellow", "pink", "dark", "pale", "tarnished", "worn", "sealed", "open", "closed",
})
_STATE_OPPOSITION_PAIRS = (
    (re.compile(r"\bopens?\b|\bopening\b|\bopened\b", re.I), re.compile(r"\bclosed\b|\bshut\b|\bunopened\b", re.I), "open vs closed"),
    (re.compile(r"\blocks?\b|\blocking\b|\blocked\b", re.I), re.compile(r"\bunlocked\b|\bunlatched\b", re.I), "locked vs unlocked"),
    (re.compile(r"\bsigns?\b|\bsigning\b|\bsigned\b", re.I), re.compile(r"\bunsigned\b|\brefuses?\s+to\s+sign\b", re.I), "signed vs unsigned"),
    (re.compile(r"\bcloses?\b|\bclosing\b|\bshuts?\b", re.I), re.compile(r"\bremains?\s+open\b|\bstays?\s+open\b", re.I), "closed vs open"),
)
_CORE_ACTION_VERB_RE = re.compile(
    r"\b(opens?|closes?|locks?|unlocks?|signs?|draws?|writes?|nudges?|slides?|pushes?|pulls?|"
    r"lowers?|raises?|hands?|gives?|passes?|sets?|places?|turns?|pivots?|lifts?|drops?|entrusts?|"
    r"clicks?|rings?|walks?|steps?|enters?|exits?|shakes?|nods?)\b",
    re.IGNORECASE,
)
_COMPILED_ACTION_SEG_RE = re.compile(
    r"\[\s*(?:0*\.[1-9]\d*|[1-9]\d*(?:\.\d+)?)\s*-\s*\d+(?:\.\d+)?[sS]\s*\]\s*"
    r"(.*?)(?=\s*\[\d|\s*Lips remain|\s*Hands stay|\s*Visible acting hands|\s*Sound design:|$)",
    re.DOTALL | re.IGNORECASE,
)
_PROMPT_BOILERPLATE_RE = re.compile(
    r"(?:Setting:|Set layout lock:|Subject:|\[0[^\]]*\]|Sound design:)[^.\n]*(?:\.[^.\n]*)?",
    re.IGNORECASE,
)
_NOMINAL_HANDS_PRE_RE = re.compile(
    r"\b(?:his|her|their|both|two|bare|empty|open|closed|pocketed|visible|acting|my|your|our|no|the|with|in|on|by|from|of)\s+hands\b",
    re.IGNORECASE,
)
_NOMINAL_HANDS_POST_RE = re.compile(
    r"\bhands\s+(?:in|inside|on|at|by|behind|out|stay|remain|rest|resting|kept|tucked|folded|clenched|visible)\b",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_MS_RE = re.compile(r"\s*(?:[,;]|\b(?:while|and|then|as)\b)\s*", re.IGNORECASE)


_LEADING_PARTICLE_RE = re.compile(r"^\s*(?:over|out|back|away|down|up|forth)\s+", re.IGNORECASE)
_POST_OBJ_PREP_RE = re.compile(
    r"\s+(?:past|across|through|over|along|down|up|into|from|under|above|around|"
    r"between|beside|behind|beyond|near|against|at|on|in|by|out|back|away|with|without)\b",
    re.IGNORECASE,
)


def _obj_head_from_phrase(phrase: str) -> Optional[str]:
    clean = _LEADING_PARTICLE_RE.sub("", (phrase or "").strip())
    head_np = _POST_OBJ_PREP_RE.split(clean, maxsplit=1)[0]
    words = [w.lower() for w in re.findall(r"[a-zA-Z]{2,}", head_np) if w.lower() not in _OBJ_MODIFIER_WORDS]
    if not words:
        words = [w.lower() for w in re.findall(r"[a-zA-Z]{2,}", clean) if w.lower() not in _OBJ_MODIFIER_WORDS]
    return words[-1] if words else None


def _resolve_transfer_recipient(owner: str, possessed: Optional[str]) -> str:
    """Distinguish spatial destinations ('Mara's side', 'Mara's palm') from third-party human recipients ('Mara's brother') (R6-C04)."""
    if not possessed:
        return owner
    p_clean = possessed.strip()
    if p_clean.lower() in _POSSESSIVE_SPATIAL_DEST_NOUNS:
        return owner
    return f"{owner}'s {p_clean}"


def _extract_transfer_clause(text: str) -> Optional[Tuple[str, str, Optional[str], str]]:
    """Extract (actor, verb, object_head, recipient) bound inside a single transfer clause (R4-H04 / R6-C04)."""
    m = _TRANSFER_OBJ_TO_RE.search(text or "")
    if m:
        return m.group(1), m.group(2), _obj_head_from_phrase(m.group(3)), _resolve_transfer_recipient(m.group(4), m.group(5))
    m2 = _TRANSFER_OBJ_DITRANS_RE.search(text or "")
    if m2:
        return m2.group(1), m2.group(2), _obj_head_from_phrase(m2.group(5)), _resolve_transfer_recipient(m2.group(3), m2.group(4))
    return None


def _extract_transfer_object_head(text: str) -> Optional[str]:
    cl = _extract_transfer_clause(text)
    return cl[2] if cl else None


def _has_transfer_verb(text: str) -> bool:
    """Return True only when text has a genuine transfer verb, ignoring nominal 'his hands' / 'hands in pockets' (R4-H04)."""
    scrubbed = _NOMINAL_HANDS_PRE_RE.sub(" ", text or "")
    scrubbed = _NOMINAL_HANDS_POST_RE.sub(" ", scrubbed)
    return bool(_ANY_TRANSFER_VERB_RE.search(scrubbed))


def _extract_num_units(text: str) -> Dict[str, Set[str]]:
    out: Dict[str, Set[str]] = {}
    s = text or ""
    for num, unit in _NUM_UNIT_RE.findall(s):
        canon = _UNIT_CANON.get(unit.lower(), unit.lower())
        out.setdefault(num.replace(",", ""), set()).add(canon)
    for sym, num in re.findall(r"([$€£])\s*(\d+(?:[.,]\d+)?)", s):
        canon = _UNIT_CANON.get(sym, sym)
        out.setdefault(num.replace(",", ""), set()).add(canon)
    return out


def _must_show_tokens(text: str) -> Set[str]:
    """Tokens for must_show matching: includes normal content stems, key 3-letter nouns, AND numeric/code tokens."""
    toks = {_stem(t) for t in _tokens(text)}
    low = (text or "").lower()
    for w in re.findall(r"\b[a-z]{3}\b", low):
        if w in _SHORT_FACT_NOUNS:
            toks.add(w)
    for num in _NUM_CODE_RE.findall(low):
        toks.add(num)
    return toks


def _extract_transfer_pair(text: str) -> Optional[Tuple[str, str]]:
    m = _TRANSFER_TO_RE.search(text or "")
    if m:
        return m.group(1), _resolve_transfer_recipient(m.group(2), m.group(3))
    m2 = _TRANSFER_DITRANSITIVE_RE.search(text or "")
    if m2:
        return m2.group(1), _resolve_transfer_recipient(m2.group(2), m2.group(3))
    return None


def _must_show_semantic_mismatch(required: str, candidate: str) -> Optional[Tuple[str, str]]:
    """Detect negation, reversed/wrong transfer roles, wrong object/verb, unit/number swaps, or state opposition (G06)."""
    req_s = str(required or "")
    cand_s = str(candidate or "")
    req_nums = _NUM_CODE_RE.findall(req_s)
    if req_nums:
        cand_nums = set(_NUM_CODE_RE.findall(cand_s))
        missing_nums = [n for n in req_nums if n not in cand_nums]
        if missing_nums:
            return ("MUST_SHOW_NUMBER_MISMATCH", f"required number/code {missing_nums} missing from beat")
        req_bindings: Dict[str, Set[str]] = {}
        for lbl, num in _LABELED_NUM_RE.findall(req_s):
            req_bindings.setdefault(lbl.lower(), set()).add(num)
        cand_bindings: Dict[str, Set[str]] = {}
        for lbl, num in _LABELED_NUM_RE.findall(cand_s):
            cand_bindings.setdefault(lbl.lower(), set()).add(num)
        for lbl, want_nums in req_bindings.items():
            got_nums = cand_bindings.get(lbl)
            if got_nums and not want_nums.issubset(got_nums):
                return (
                    "MUST_SHOW_NUMBER_MISMATCH",
                    f"field '{lbl}' bound to {sorted(got_nums)} instead of required {sorted(want_nums)}",
                )
        req_units = _extract_num_units(req_s)
        if req_units:
            cand_units = _extract_num_units(cand_s)
            for num, want_u in req_units.items():
                got_u = cand_units.get(num)
                if not got_u or not want_u.issubset(got_u):
                    return (
                        "MUST_SHOW_UNIT_MISMATCH",
                        f"unit mismatch for {num} (required {sorted(want_u)}, got {sorted(got_u or [])})",
                    )
    cand_scrubbed = _BENIGN_WITHOUT_RE.sub(" ", cand_s)
    req_scrubbed = _BENIGN_WITHOUT_RE.sub(" ", req_s)
    req_neg = bool(_NEGATION_RE.search(req_scrubbed) or _ACTION_WITHOUT_RE.search(req_scrubbed))
    m_neg = _NEGATION_RE.search(cand_scrubbed) or _ACTION_WITHOUT_RE.search(cand_scrubbed)
    if not req_neg and m_neg:
        return ("MUST_SHOW_NEGATED", f"negated by {m_neg.group(0)!r}")
    pair_r = _extract_transfer_pair(req_s)
    if pair_r:
        actor_r, recip_r = pair_r[0].lower(), pair_r[1].lower()
        if actor_r != recip_r:
            obj_r = _extract_transfer_object_head(req_s)
            clauses_c = [c.strip() for c in _CLAUSE_BOUND_SPLIT_RE.split(cand_s) if c.strip()] or [cand_s]
            # First detect explicit reversed/wrong roles or wrong object on any matching transfer clause
            any_valid_transfer_clause = False
            saw_transfer_verb = False
            best_err: Optional[Tuple[str, str]] = None
            for cl_txt in clauses_c:
                if not _has_transfer_verb(cl_txt):
                    continue
                saw_transfer_verb = True
                cl_c = _extract_transfer_clause(cl_txt)
                pair_c = (cl_c[0], cl_c[3]) if cl_c else _extract_transfer_pair(cl_txt)
                if pair_c:
                    actor_c, recip_c = pair_c[0].lower(), pair_c[1].lower()
                    if actor_c == recip_r and recip_c == actor_r:
                        return (
                            "MUST_SHOW_ROLE_REVERSAL",
                            f"roles reversed (required {pair_r[0]}->{pair_r[1]}, beat has {pair_c[0]}->{pair_c[1]})",
                        )
                    if actor_c != actor_r:
                        best_err = best_err or (
                            "MUST_SHOW_GIVER_MISMATCH",
                            f"giver mismatch (required {pair_r[0]}->{pair_r[1]}, beat has {pair_c[0]}->{pair_c[1]})",
                        )
                        continue
                    if recip_c != recip_r:
                        best_err = best_err or (
                            "MUST_SHOW_RECIPIENT_MISMATCH",
                            f"recipient mismatch (required {pair_r[0]}->{pair_r[1]}, beat has {pair_c[0]}->{pair_c[1]})",
                        )
                        continue
                    if obj_r:
                        obj_c = cl_c[2] if cl_c else None
                        if obj_c and obj_c.rstrip("s") != obj_r.rstrip("s"):
                            best_err = (
                                "MUST_SHOW_OBJECT_MISMATCH",
                                f"transferred object in clause is '{obj_c}' instead of required '{obj_r}'",
                            )
                            continue
                        if not re.search(rf"\b{re.escape(obj_r)}(?:e?s)?\b", cl_txt, re.IGNORECASE):
                            best_err = (
                                "MUST_SHOW_OBJECT_MISMATCH",
                                f"required transferred object '{obj_r}' missing from transfer clause",
                            )
                            continue
                    any_valid_transfer_clause = True
                    break
                else:
                    # Transfer verb in clause without explicit recipient (e.g. "Elias hands the brass ring over.")
                    m_obj_only = _TRANSFER_OBJ_ONLY_RE.search(cl_txt)
                    if m_obj_only:
                        act_o = m_obj_only.group(1).lower()
                        obj_o = _obj_head_from_phrase(m_obj_only.group(3))
                        if act_o == actor_r and obj_r and obj_o and obj_o.rstrip("s") != obj_r.rstrip("s"):
                            best_err = (
                                "MUST_SHOW_OBJECT_MISMATCH",
                                f"transferred object in clause is '{obj_o}' instead of required '{obj_r}'",
                            )
                            continue
                    # Allow clause without 'to' ONLY if actor_r, recip_r (not possessive human third-party), AND obj_r all appear bound in the same transfer clause
                    has_actor_cl = bool(re.search(rf"\b{re.escape(actor_r)}\b", cl_txt, re.IGNORECASE))
                    has_recip_cl = bool(re.search(
                        rf"\b{re.escape(recip_r)}\b(?!['’]s\s+(?!{_POSS_SPATIAL_ALT}\b)[A-Za-z])",
                        cl_txt, re.IGNORECASE,
                    ))
                    has_obj_cl = (not obj_r) or bool(re.search(rf"\b{re.escape(obj_r)}(?:e?s)?\b", cl_txt, re.IGNORECASE))
                    if has_actor_cl and has_recip_cl and has_obj_cl:
                        any_valid_transfer_clause = True
                        break
            if not any_valid_transfer_clause:
                if best_err is not None:
                    return best_err
                if not saw_transfer_verb:
                    return (
                        "MUST_SHOW_ACTION_MISSING",
                        f"required transfer action ({pair_r[0]}->{pair_r[1]}) replaced with non-transfer posture",
                    )
                if obj_r and not re.search(rf"\b{re.escape(obj_r)}(?:e?s)?\b", cand_s, re.IGNORECASE):
                    return ("MUST_SHOW_OBJECT_MISMATCH", f"required transferred object '{obj_r}' missing from beat")
                return (
                    "MUST_SHOW_RECIPIENT_MISMATCH",
                    f"no clause binds required transfer ({pair_r[0]}->{pair_r[1]} of '{obj_r or 'object'}')",
                )
    for pos_re, opp_re, label in _STATE_OPPOSITION_PAIRS:
        if pos_re.search(req_s) and not opp_re.search(req_s):
            if not pos_re.search(cand_s) and opp_re.search(cand_s):
                return ("MUST_SHOW_STATE_OPPOSED", f"required action state opposed ({label})")
    return None


def _must_show_beat_matches(required: str, toks: Set[str], beat_text: str) -> Tuple[float, Optional[Tuple[str, str]]]:
    req_toks = _must_show_tokens(required) if required else toks
    use_toks = req_toks or toks
    have = _must_show_tokens(beat_text)
    ratio = (len(use_toks & have) / len(use_toks)) if use_toks else 0.0
    if ratio < 0.5:
        return ratio, None
    return ratio, _must_show_semantic_mismatch(required, beat_text)


def code_checks(beats: List[Dict[str, Any]], bible: Dict[str, Any], manifest: Optional[Dict[str, Any]] = None,
                unsure_segments: Sequence[str] = ()) -> List[Dict[str, Any]]:
    """Deterministic review of the compiled package. HARD = blocks keyframes; WARN = reported."""
    out: List[Dict[str, Any]] = []
    chars = {c["id"]: c for c in bible.get("characters") or []}
    by_name = {c.get("name"): c["id"] for c in chars.values()}
    firsts = _first_names(bible)
    locs = {l["id"]: l for l in bible.get("locations") or []}

    prev: Optional[Dict[str, Any]] = None
    for b in beats:
        bid = b.get("beat_id")
        if ((bible.get("world_rules") or {}).get("gap_g7_v1") is True
                and isinstance(b.get("dialogue"), str) and _dialogue_narration_leak(b["dialogue"])):
            out.append(_finding("DIALOGUE_NARRATION_LEAK", "HARD", bid,
                                "dialogue contains quoted speech plus narration outside the quotes; move the "
                                "narration to action_summary/narration and keep only spoken words in dialogue"))
        present = list(b.get("characters_present") or [])
        spk = b.get("speaker")
        spk_id = by_name.get(spk) if spk else None
        unsure = [i for i in b.get("segment_ids") or [] if i in unsure_segments]
        if unsure:
            out.append(_finding("OVERLAP_SPEAKER_UNSURE", "WARN", bid,
                                f"segment(s) {', '.join(unsure)} overlapped an unfinished caption: check against the "
                                "source who says each line"))
        if b.get("dialogue") and spk and spk_id and spk_id not in present:
            out.append(_finding("SPEAKER_NOT_PRESENT", "HARD", bid,
                                f"speaker {spk} is not in characters_present {present}"))
        if b.get("dialogue") and spk and not spk_id:
            out.append(_finding("SPEAKER_UNKNOWN", "HARD", bid, f"speaker '{spk}' matches no bible character"))
        if b.get("dialogue") and len(present) >= 2 and not b.get("addressee")                 and not b.get("contract"):
            out.append(_finding("ADDRESSEE_MISSING", "HARD" if _addr.enabled(bible) else "WARN", bid,
                                "dialogue beat with 2+ present and no addressee"))
        if len(present) > MAX_CAST_IN_FRAME and "wide" not in str(b.get("framing", "")).lower():
            out.append(_finding("CAST_OVER_FRAME", "WARN", bid,
                                f"{len(present)} characters in a non-wide frame ({b.get('framing')})"))
        opening = (b.get("opening_state") or "") + " " + (b.get("action_summary") or "")
        for cid, first in _unlisted_in(b.get("opening_state") or "", present, firsts):
            out.append(_finding("OPENING_STATE_UNLISTED_CHAR", "HARD", bid,
                                f"opening_state names {first} ({cid}) who is not in characters_present"))
        for why in beat_axis_findings(b, bible):  # L48: the screen axis is the bible's, never the agent's
            out.append(_finding("AXIS_MISMATCH", "HARD", bid, why))
        if b.get("location") not in locs:
            out.append(_finding("LOCATION_UNKNOWN", "HARD", bid, f"location {b.get('location')} is not in the bible"))
        if prev is not None:
            same_scene = prev.get("scene_id") == b.get("scene_id") and b.get("scene_id")
            if same_scene and prev.get("location") != b.get("location") and not (
                    _is_intercut(prev) or _is_intercut(b)):
                out.append(_finding("LOCATION_JUMP", "HARD", bid,
                                    f"scene {b.get('scene_id')} changes location {prev.get('location')} -> "
                                    f"{b.get('location')} without a new scene"))
            elif not same_scene and prev.get("location") and b.get("location") and prev.get("location") != b.get("location") and not (
                    _is_intercut(prev) or _is_intercut(b)):
                from . import sequence_continuity as _seq_cc
                wr_cc = bible.get("world_rules") if isinstance(bible.get("world_rules"), dict) else {}
                p1_caus_on = (
                    wr_cc.get("model_first_preprod_v1") is True
                    or _seq_cc.enabled(bible)
                    or wr_cc.get("cinema_staging_v2") is True
                )
                x_issues = [x for x in _seq_cc.detect_pair_transition_issues(prev, b, strict_p1=p1_caus_on)
                            if x.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_")]
                if x_issues:
                    sev_cc = "HARD" if (p1_caus_on or s1_enabled(bible)) else "WARN"
                    out.append(_finding(
                        "CROSS_SCENE_LOCATION_JUMP", sev_cc, bid,
                        f"unmotivated cross-scene location jump {prev.get('location')} -> {b.get('location')} "
                        f"({x_issues[0]}); add an exit/departure, establishing wide bridge, time ellipsis, or transition_motivation",
                    ))
            ps, cs = prev.get("source_start_s"), b.get("source_start_s")
            if (isinstance(ps, (int, float)) and isinstance(cs, (int, float)) and cs < ps - 2.0
                    and not b.get("is_flashback") and not prev.get("is_flashback")):
                out.append(_finding("SOURCE_TIME_REGRESS", "HARD", bid,
                                    f"source time goes back {ps:.1f}s -> {cs:.1f}s outside a flashback"))
            if same_scene:
                pt, ct = _beat_text(prev), _beat_text(b)
                if (_DAY.search(pt) and _NIGHT.search(ct)) or (_NIGHT.search(pt) and _DAY.search(ct)):
                    out.append(_finding("DAY_NIGHT_CONTRADICTION", "WARN", bid,
                                        "time-of-day words flip inside one scene"))
            if (prev.get("action_summary") or "").strip() and prev.get("action_summary") == b.get("action_summary") \
                    and not b.get("dialogue"):
                out.append(_finding("DUPLICATE_ACTION", "WARN", bid, "same action_summary as the previous beat"))
        prev = b

    # WS-B keyframe staging: axis words, framing vs opening_state, reverse OTS (the fix hint rides in the finding)
    for f in kf_staging.check(beats, bible):
        out.append(_finding(f["class"], f["severity"], f.get("beat_id"), f"{f['finding']} | fix: {f['fix']}"))

    # props: a prop named in a beat should have a tracked state somewhere in the ledger
    for prop in bible.get("props_ledger") or []:
        kws = [k.lower() for k in (prop.get("keywords") or [prop.get("name", "")]) if k]
        if not kws or prop.get("state_tracking"):
            continue
        hit = next((b for b in beats if any(re.search(rf"\b{re.escape(k)}", _beat_text(b).lower()) for k in kws)), None)
        if hit:
            out.append(_finding("PROP_NO_CUSTODY", "WARN", hit.get("beat_id"),
                                f"prop {prop.get('id')} appears but has no state_tracking in the ledger"))

    # a prop that left the story (thrown, pulled off, taken) must not reappear without a new tracked state
    out.extend(_prop_after_removal(beats, bible))
    out.extend(_prop_holder_findings(beats, bible))  # prop_holder_v1 (default OFF; empty when off)
    if (bible.get("world_rules") or {}).get("craft_s2_v1") is True:
        from .director_pass import scene_turn_findings
        out.extend(_finding(f["code"], f["severity"], f["beat_id"], f["detail"])
                   for f in scene_turn_findings(beats))
        for prop in bible.get("props_ledger") or []:
            if not _SIZE_WORDS.search(str(prop.get("description") or "")) and not any(
                    f.get("class") == "PROP_NO_SIZE_WORD" and str(prop.get("id")) in str(f) for f in out):
                out.append(_finding("PROP_NO_SIZE_WORD", "WARN", None,
                                    f"{prop.get('id')}: author physical size in the prop description"))

    # G05: cross-route scene drama contract (HARD when scene_drama_contract_v1=True; validated when scene_drama authored)
    wr_dr = bible.get("world_rules") if isinstance(bible.get("world_rules"), dict) else {}
    if wr_dr.get("scene_drama_contract_v1") is True or isinstance(bible.get("scene_drama"), dict):
        from .director_pass import validate_scene_drama_contract
        dr_sev = "HARD" if wr_dr.get("scene_drama_contract_v1") is True else "WARN"
        out.extend(
            _finding(f["code"], f["severity"], f["beat_id"], f["detail"])
            for f in validate_scene_drama_contract(beats, bible, severity=dr_sev)
        )

    # G07-P1 / R2-H04 / R3-H04: validate BOTH authored beats AND compiled manifest shots with conflict & union enforcement
    from . import sequence_continuity as _seq_pc
    _man_shots_pc = [s for s in ((manifest.get("shots") or []) if isinstance(manifest, dict) else []) if isinstance(s, dict)]
    pc_breaks = _seq_pc.merge_and_check_causal_dependencies(beats or [], _man_shots_pc, bible=bible)
    if pc_breaks:
        pc_sev = "HARD" if (
            wr_dr.get("model_first_preprod_v1") is True
            or _seq_pc.enabled(bible)
            or wr_dr.get("cinema_staging_v2") is True
        ) else "WARN"
        for pb in pc_breaks:
            out.append(_finding("CAUSAL_PRECONDITION_BROKEN", pc_sev, pb["shot_id"], pb["issue"]))

    # must_show: each item needs one beat whose text covers >=50% of its significant words WITHOUT negation or role reversal
    for item in bible.get("must_show") or []:
        item = item.get("what", "") if isinstance(item, dict) else str(item)
        toks = {_stem(t) for t in _tokens(item)}
        if not toks:
            continue
        best_clean = 0.0
        best_any = 0.0
        mismatch_hit: Optional[Tuple[str, str, Optional[str]]] = None
        mismatch_rank: Tuple[int, float] = (-1, -1.0)
        for b in beats:
            btxt = _beat_text(b)
            r, mism = _must_show_beat_matches(item, toks, btxt)
            best_any = max(best_any, r)
            if r >= 0.5 and mism is None:
                best_clean = max(best_clean, r)
            elif r >= 0.5 and mism is not None:
                cand_rank = (0 if mism[0] == "MUST_SHOW_ACTION_MISSING" else 1, r)
                if cand_rank > mismatch_rank:
                    mismatch_rank = cand_rank
                    mismatch_hit = (mism[0], mism[1], b.get("beat_id"))
        if best_clean < 0.5:
            if mismatch_hit is not None:
                m_cls, m_why, m_bid = mismatch_hit
                out.append(_finding(
                    m_cls, "HARD", m_bid,
                    f"must_show '{item[:80]}' fails semantic check on {m_bid or 'beat'}: {m_why}",
                ))
                continue
            # D6: a fact only the narration / dialogue carries is heard, not shown: WARN (the picture may still need it),
            # never a pass; a fact neither the picture nor the voice carries stays HARD
            heard = max(
                (
                    _must_show_beat_matches(item, toks, _voice_text(b))[0]
                    for b in beats
                    if _must_show_beat_matches(item, toks, _voice_text(b))[1] is None
                ),
                default=0.0,
            )
            if heard >= 0.5:
                out.append(_finding("MUST_SHOW_VOICE_ONLY", "WARN", None,
                                    f"must_show '{item[:80]}' is carried by narration/dialogue only (overlap "
                                    f"{heard:.0%}), not by any picture field (best overlap {best_any:.0%})"))
            else:
                out.append(_finding("MUST_SHOW_UNSHOWN", "HARD", None,
                                    f"must_show '{item[:80]}' is not covered by any beat (best overlap {best_any:.0%})"))

    # Dialogue hygiene (L0046 / G06): reject raw speaker prefixes ("MARA: ...") or stage brackets ("[...]") inside spoken dialogue
    for b in beats:
        bid = b.get("beat_id")
        dlg_raw = b.get("dialogue")
        dlg_items = (
            [x for x in dlg_raw if isinstance(x, str)]
            if isinstance(dlg_raw, list)
            else ([dlg_raw] if isinstance(dlg_raw, str) else [])
        )
        for dlg_s in dlg_items:
            if dlg_s and (_SPEAKER_PREFIX_LEAK_RE.match(dlg_s) or "[" in dlg_s or "]" in dlg_s):
                out.append(_finding(
                    "DIALOGUE_SPEAKER_LABEL_OR_STAGE_DIR", "HARD", bid,
                    f"dialogue contains raw speaker label or bracketed stage direction ({dlg_s[:90]!r}); "
                    "strip speaker prefix to speaker field and move stage directions to action_summary/sound",
                ))
                break
        dropped_ms = b.get("restage_dropped_must_show")
        if isinstance(dropped_ms, list) and dropped_ms:
            still_missing = []
            for d_item in dropped_ms:
                d_toks = {_stem(t) for t in _tokens(str(d_item))}
                if not d_toks:
                    continue
                covered_now = any(
                    _must_show_beat_matches(str(d_item), d_toks, _beat_text(ob))[0] >= 0.5
                    and _must_show_beat_matches(str(d_item), d_toks, _beat_text(ob))[1] is None
                    for ob in beats
                )
                if not covered_now:
                    still_missing.append(str(d_item)[:80])
            if still_missing:
                out.append(_finding(
                    "RESTAGE_DROPPED_EVIDENCE", "HARD", bid,
                    f"RED restage on {bid} dropped required must_show evidence without replacement: {'; '.join(still_missing)}",
                ))

    out.extend(_payoff_findings(beats, bible, manifest))   # WP-J (default OFF; empty when off)

    if manifest:
        shot_by_beat: Dict[str, List[Dict[str, Any]]] = {}
        for s in manifest.get("shots") or []:
            shot_by_beat.setdefault(P._source_beat_id(s), []).append(s)
        beat_by_id = {b.get("beat_id"): b for b in beats}
        for s in manifest.get("shots") or []:
            prompt = s.get("compiled_prompt") or ""
            # multi-person shots carry only the primary look in text; the others ride on anchor references
            for cid in [s.get("primary_character_id")] if s.get("primary_character_id") else []:
                look = (chars.get(cid) or {}).get("look_verbatim") or ""
                if look and look not in prompt:
                    # a face-free insert (hands, body part) leaves the face traits out by design; the rest of the look
                    # (age, build, skin tone, clothing) must still be there
                    beat = beat_by_id.get(s.get("beat_id")) or beat_by_id.get(P._source_beat_id(s)) or {}
                    if P.patch_per_beat_enabled(bible) and _face_free_as_compiled(bible, beat, s) and \
                            ScreenplayCompiler.strip_face_traits(look) in prompt:
                        continue   # R5: an object / face-free insert as compiled: no face on screen, no drift
                    by_design = (ScreenplayCompiler._is_face_free_insert(beat)
                                 and ScreenplayCompiler.strip_face_traits(look) in prompt)
                    why = (f"face traits of {cid} are left out of this face-free insert" if by_design
                           else f"look of {cid} is missing from the compiled prompt")
                    out.append(_finding("LOOK_TOKEN_DRIFT", "WARN" if by_design else "HARD", s.get("beat_id"), why,
                                        s.get("shot_id")))
            loc = locs.get(s.get("location")) or {}
            beat_for_loc = beat_by_id.get(s.get("beat_id")) or beat_by_id.get(P._source_beat_id(s)) or {}
            is_macro_insert = (
                s.get("cutaway_type") == "prop_insert"
                or kf_staging.is_insert_item(beat_for_loc)
            )
            if loc.get("look_verbatim") and loc["look_verbatim"] not in prompt and not is_macro_insert:
                out.append(_finding("LOCATION_LOOK_DRIFT", "HARD", s.get("beat_id"),
                                    f"look of {s.get('location')} is missing from the compiled prompt",
                                    s.get("shot_id")))
            # C04 / P0-03 / P0-F / R4-C01 / R5-C01: detect when sanitizer OR unmarked compiled-prompt edit erased a required must_show action
            # (skipping non-sanitized macro inserts / empty establishing shots which have no character timeline block, and scrubbing camera boilerplate negations).
            san_from = str(s.get("action_sanitized_from") or "").strip()
            m_seg = _COMPILED_ACTION_SEG_RE.search(prompt)
            is_empty_est = (
                "the empty setting itself" in prompt.lower()
                or (not s.get("characters_present") and "establishing view of" in prompt.lower())
                or (is_macro_insert and not san_from and not m_seg)
            )
            beat_act_ref = str(beat_for_loc.get("action_summary") or "").strip()
            ref_action = san_from or (beat_act_ref if (prompt.strip() and not is_empty_est) else "")
            if ref_action and (san_from or (prompt.strip() and not is_empty_est)):
                if m_seg:
                    compiled_action = _PROMPT_NEG_BOILERPLATE_RE.sub(" ", m_seg.group(1)).strip()
                elif prompt.strip():
                    compiled_action = _PROMPT_NEG_BOILERPLATE_RE.sub(" ", _PROMPT_BOILERPLATE_RE.sub(" ", prompt)).strip()
                else:
                    compiled_action = str(s.get("action_summary") or "")
                san_verbs = {_stem(v.lower()) for v in _CORE_ACTION_VERB_RE.findall(ref_action)}
                act_verbs = {_stem(v.lower()) for v in _CORE_ACTION_VERB_RE.findall(compiled_action)}
                for ms_item in bible.get("must_show") or []:
                    ms_txt = ms_item.get("what", "") if isinstance(ms_item, dict) else str(ms_item)
                    clauses = [c.strip() for c in _CLAUSE_SPLIT_MS_RE.split(ms_txt) if len(c.strip().split()) >= 3]
                    candidates_ms = [ms_txt] + [c for c in clauses if c != ms_txt]
                    dropped_reason = ""
                    for seg_ms in candidates_ms:
                        ms_toks = _must_show_tokens(seg_ms)
                        if not ms_toks:
                            continue
                        r_before, m_before = _must_show_beat_matches(seg_ms, ms_toks, ref_action)
                        if r_before >= 0.5 and m_before is None:
                            r_after, m_after = _must_show_beat_matches(seg_ms, ms_toks, compiled_action)
                            seg_verbs = {_stem(v.lower()) for v in _CORE_ACTION_VERB_RE.findall(seg_ms)}
                            lost_verbs = sorted((seg_verbs & san_verbs) - act_verbs)
                            if r_after < 0.5 or m_after is not None or lost_verbs:
                                dropped_reason = (
                                    f"compiled prompt erased or altered required must_show action '{ms_txt[:80]}' "
                                    f"from {s.get('shot_id')} (beat matched {r_before:.0%}, compiled action {r_after:.0%}"
                                    + (f", mismatch {m_after[0]}" if m_after else "")
                                    + (f", lost verbs {lost_verbs}" if lost_verbs else "")
                                    + ")"
                                )
                                break
                    if dropped_reason:
                        out.append(_finding("PROMPT_ACTION_DROPPED", "HARD", s.get("beat_id"), dropped_reason, s.get("shot_id")))
        # a model-added beat (B5__mf_bridge1) keeps its own id on its shot; _source_beat_id strips the suffix
        own_beat = {str(s.get("beat_id")) for s in manifest.get("shots") or [] if s.get("beat_id")}
        for b in beats:
            if b.get("beat_id") not in shot_by_beat and str(b.get("beat_id")) not in own_beat and not any(
                    P._source_beat_id(s) == b.get("beat_id") for s in manifest.get("shots") or []):
                out.append(_finding("BEAT_WITHOUT_SHOT", "HARD", b.get("beat_id"), "beat produced no shot"))
        for s in manifest.get("shots") or []:
            # the shot's own rating; without one, its beat's (the keys the send gate reads)
            beat = beat_by_id.get(s.get("beat_id")) or beat_by_id.get(s.get("shot_id")) or {}
            level = P.rating_level(s.get("generability")) or P.rating_level(beat.get("generability"))
            if level == "RED":
                text = "shot is still RED after restage"
                if P.mf2_enabled(bible):  # MF2: name what keeps it RED, so a model round can change exactly that
                    gen = s.get("generability") if isinstance(s.get("generability"), dict) else beat.get("generability")
                    why = [f"{x.get('family')} ({x.get('phase')}: \"{x.get('evidence')}\")"
                           for x in ((gen or {}).get("reasons") or []) if isinstance(x, dict) and x.get("level") == "RED"]
                    if why:
                        text += ("; RED because: " + "; ".join(why) + ". Rewrite that field of this beat without it "
                                 "(set op) - e.g. the hands and the prop out of view, no readable text, no moving "
                                 "small object")
                out.append(_finding("RED_SHOT_OPEN", "HARD", s.get("beat_id"), text, s.get("shot_id")))
            elif not level:
                out.append(_finding("RATING_MISSING", "HARD", s.get("beat_id"),
                                    "shot has no generability rating: nothing is sent until it is rated "
                                    "(preprod finish)", s.get("shot_id")))
    # location_graph_v1 (default OFF; empty when off): unmapped trips, time of day without a plate variant
    out.extend(_finding(code, "WARN", bid, text, sid) for code, bid, text, sid in _lgraph.review(beats, bible, manifest))
    out.extend(_presence_hidden_findings(bible, manifest))   # blocking_v1 on + presence_edge_v1 off only
    # gap_g2_v1 (default OFF; both lists are empty when off): 3+ present with no group shot, unmotivated size reversals
    for f in _blk.group_fill_findings(bible, beats):
        out.append(_finding(f["code"], "WARN", f.get("beat_id"),
                            f"{f['why']} (scene {f['scene']}, present {', '.join(map(str, f['present']))})"))
    for f in _blk.size_progression_findings(bible, beats):
        out.append(_finding(f["code"], "WARN", f.get("beat_id"),
                            f"{f['why']} (scene {f['scene']}: {' -> '.join(f['sizes'])})"))
    return out


PAYOFF_FLAG = "payoff_v1"


def _payoff_findings(beats: List[Dict[str, Any]], bible: Dict[str, Any],
                     manifest: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """WP-J (``world_rules.payoff_v1``: default OFF, only JSON ``true`` turns it on). A ``must_show`` row may name its
    ``plant_beat``, its ``payoff_beat`` and optionally the ``carrier_shot`` that shows the plant. WARN when the plant is
    not shown before the payoff: the plant beat is not in the package, does not come before the payoff beat, or the named
    carrier shot is not in the manifest / is not a shot of the plant beat. A row missing ``plant_beat`` or
    ``payoff_beat`` is not checked; so is a payoff beat that is not in the package (that is the row's own problem).
    WARN only: it becomes HARD after one film proves the rule."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    if not (isinstance(rules, dict) and rules.get(PAYOFF_FLAG) is True):
        return []
    order = {b.get("beat_id"): i for i, b in enumerate(beats)}
    shot_beat: Dict[str, Any] = {}
    for s in (manifest or {}).get("shots") or []:
        shot_beat[s.get("shot_id")] = P._source_beat_id(s)
    out: List[Dict[str, Any]] = []
    for item in bible.get("must_show") or []:
        if not isinstance(item, dict):
            continue
        plant, payoff, carrier = item.get("plant_beat"), item.get("payoff_beat"), item.get("carrier_shot")
        if not (isinstance(plant, str) and plant and isinstance(payoff, str) and payoff and payoff in order):
            continue
        what = str(item.get("what") or "")[:60]
        why = ""
        if plant not in order:
            why = f"plant beat {plant} is not in the package"
        elif order[plant] >= order[payoff]:
            why = f"plant beat {plant} does not come before the payoff beat {payoff}"
        elif isinstance(carrier, str) and carrier and manifest:
            if carrier not in shot_beat:
                why = f"carrier shot {carrier} is not in the manifest"
            elif shot_beat[carrier] != plant:
                why = f"carrier shot {carrier} belongs to beat {shot_beat[carrier]}, not to the plant beat {plant}"
        if why:
            out.append(_finding("PAYOFF_NO_PLANT", "WARN", payoff,
                                f"must_show '{what}': payoff has no plant shown before it ({why})"))
    return out


_REMOVED = re.compile(r"\b(thrown|throws?|hurled|pulled off|pulls? off|taken|takes|removed|dropped|discarded|"
                      r"gone|off-?frame|out of frame|snatched|ripped)\b", re.I)
_NEGATED = r"(?:no|without|not|bare|gone|missing|absent|empty|never)\W+(?:\w+\W+){0,2}"


def _carrier_beat(beats: List[Dict[str, Any]], bible: Dict[str, Any], prop: Dict[str, Any],
                  start: int) -> Optional[int]:
    """prop_holder_v1: the first beat after ``start`` whose holder entry gives the prop to a character and whose action
    shows it."""
    if not _causal.prop_holder_enabled(bible):
        return None
    eid = _causal.holder_state_key(str(prop.get("id")))
    states = _causal.resolve(bible, beats, ScreenplayCompiler._match_window_key)
    for i in range(start + 1, len(beats)):
        old, new = (_causal.holder_value(states[i][f].get(eid)) for f in ("state_in", "state_out"))
        if new not in ("", old, _causal.NOBODY) and _causal.shows_handover(beats[i], prop, new):
            return i
    return None


def _prop_after_removal(beats: List[Dict[str, Any]], bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    order = {b["beat_id"]: i for i, b in enumerate(beats)}
    for prop in bible.get("props_ledger") or []:
        track = prop.get("state_tracking") or {}
        kws = [k.lower() for k in (prop.get("keywords") or [prop.get("name", "")]) if k]
        removed_at = [order[bid] for bid, st in track.items() if bid in order and _REMOVED.search(str(st))]
        if not kws or not removed_at:
            continue
        start = min(removed_at)
        later_states = sorted(order[bid] for bid in track if bid in order and order[bid] > start)
        back = _carrier_beat(beats, bible, prop, start)  # None with prop_holder_v1 off
        for i in range(start + 1, len(beats)):
            if i == back:  # a character visibly brings it back
                break
            if i in later_states:  # a newer tracked state re-introduces it on purpose
                break
            b = beats[i]
            text = " ".join(str(b.get(k) or "") for k in ("opening_state", "action_summary")).lower()
            for kw in kws:
                for m in re.finditer(rf"\b{re.escape(kw)}", text):
                    if not re.search(_NEGATED + re.escape(kw), text[max(0, m.start() - 24):m.end()]):
                        out.append(_finding("PROP_AFTER_REMOVAL", "HARD", b.get("beat_id"),
                                            f"{prop.get('id')} was removed at {beats[start].get('beat_id')} but "
                                            f"'{kw}' appears again with no new tracked state"))
                        break
                else:
                    continue
                break
    return out


MODEL_FIRST_FLAG = "model_first_preprod_v1"   # core.preprod_director.FLAG (that module imports this one)


def _model_patched(project_dir: Path, bible: Dict[str, Any], changed: Sequence[str] = ()) -> set:
    """WP P, model-first flag on: the beats the replayed director / lens patches wrote (finish records them in
    preprod_report.json model_first.patched_beat_ids) plus `changed`, the beats this round's lens patches just wrote
    (their lens_patch file is harvested only after the review). Flag off: empty."""
    if ((bible or {}).get("world_rules") or {}).get(MODEL_FIRST_FLAG) is not True:
        return set()
    rp = Path(project_dir) / "preprod_report.json"
    ids = (P._read_json(rp).get("model_first") or {}).get("patched_beat_ids") if rp.is_file() else None
    return {str(x) for x in ids or ()} | {str(x) for x in changed}


def story_fact_findings(project_dir: Path, blocking: bool = False) -> List[Dict[str, Any]]:
    """WP-N: the story-fact carrier audit as WARN rows. A money / deadline / stake line the source states but no
    dialogue, voice-over or on-picture text carries is reported, never blocking (the audit is advisory by design).
    A crash or a missing input inside the audit becomes ONE WARN: the review must not fail because of it.
    ``blocking`` (model_first_preprod_v1): a HIGH fact (money / deadline / stake) is HARD on the beat of its shot, so
    the preprod model must make it readable (caption, insert, voice-over) before any still."""
    try:
        try:
            from . import story_fact_audit as _sfa
        except ImportError:  # pragma: no cover - legacy flat import path
            from core import story_fact_audit as _sfa
        res = _sfa.audit_project(Path(project_dir), plan_only=True)
        facts = [f for f in (res.get("facts") or []) if isinstance(f, dict) and f.get("status") == "MISSING_CARRIER"]
        partial = [f"{k}: {str(res[k])[:100]}" for k in ("srt_error", "lock_error") if res.get(k)]
        unverified = " (unverified: " + "; ".join(partial) + ")" if res.get("lock_error") else ""
        out = []
        shot_beat: Dict[str, str] = {}
        if blocking:
            man = P._read_json(Path(project_dir) / "shots_manifest.json")
            beats = _read_review_beats(Path(project_dir) / "beats.json")
            beats = beats.get("beats") if isinstance(beats, dict) else beats
            bmap = {str(b.get("beat_id")): b for b in beats or [] if isinstance(b, dict) and b.get("beat_id")}
            for s in man.get("shots") or []:
                if not isinstance(s, dict):
                    continue
                # the shot's own beat when beats.json has it (a model split B1__mf_split1), else its source beat
                # (director_pass inserts B1__dp_establish1); a beat beats.json lacks is not patchable: WARN
                bid = str(s.get("beat_id") or "")
                bid = bid if bid in bmap else str(P._source_beat_id(s) or "")
                if bid in bmap:
                    shot_beat[str(s.get("shot_id"))] = bid
                    card = " ".join(str(bmap[bid].get("scene_card_overlay") or "").split())
                    dur = s.get("target_trim_duration_s") if s.get("target_trim_duration_s") is not None                         else s.get("duration_s")
                    if card and " ".join(str(s.get("scene_card_overlay") or "").split()) == card                             and isinstance(dur, (int, float)) and not isinstance(dur, bool)                             and _sfa.card_window_s(dur) < _sfa.card_read_s(card):
                        out.append(_finding(
                            "CAPTION_UNREADABLE", "HARD", bid,
                            f"scene_card_overlay '{card[:80]}' ({len(card)} chars) needs "
                            f"{_sfa.card_read_s(card):.1f} s to read but shot {s.get('shot_id')} "
                            f"({float(dur):.1f} s) shows a card for {_sfa.card_window_s(dur):.1f} s: shorten it "
                            f"or put it on a longer shot", str(s.get("shot_id"))))
        hard_by_shot: Dict[str, List[Dict[str, Any]]] = {}
        dropped_by_shot: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
        for f in facts:
            if blocking and f.get("severity") == "HIGH" and not f.get("shot_id") and f.get("srt_cue") is not None:
                # a HIGH fact only a cue of a line condense dropped states: PIPELINE loss of a story fact, the model
                # restores it on screen in the source's words (the caption guard reads segments_full.json)
                hit = _condense_dropped(Path(project_dir), f, man, shot_beat, _sfa)
                if hit:
                    dropped_by_shot.setdefault(hit[1], []).append((f, hit[0]))
                    continue
            # only a fact on a compiled shot (its beat is patchable); a cue whose segment the condense step dropped
            # stays WARN: segment use is source, the model cannot caption a fact the film no longer states
            hard = blocking and f.get("severity") == "HIGH" and bool(shot_beat.get(str(f.get("shot_id"))))
            if hard:   # one finding per shot (key source|class|beat|shot), every fact listed so none is hidden
                hard_by_shot.setdefault(str(f["shot_id"]), []).append(f)
                continue
            where = (f"shot {f['shot_id']}" if f.get("shot_id") else
                     f"source SRT cue {f['srt_cue']}" if f.get("srt_cue") is not None else "the source")
            out.append(_finding("MISSING_CARRIER", "WARN", None,
                                f"{f.get('severity', 'MEDIUM')} {f.get('kind', 'FACT')} '{str(f.get('text', ''))[:80]}' "
                                f"({where}) is stated in the source but no spoken line, voice-over or on-picture text "
                                f"carries it{unverified}",
                                f.get("shot_id")))
        for sid, rows in dropped_by_shot.items():
            listed = "; ".join(f"{f.get('kind', 'FACT')} '{str(f.get('text', ''))[:60]}' (source line {seg.get('id')}: "
                               f"\"{str(seg.get('text') or '')[:100]}\")" for f, seg in rows)
            out.append(_finding("CONDENSE_DROPPED_FACT", "HARD", shot_beat[sid],
                                f"HIGH {listed} dropped by condense and no kept line carries "
                                f"{'it' if len(rows) == 1 else 'them'}: restore it on screen in the source's own "
                                f"words (scene_card_overlay on this beat or a nearby one; dialogue and narration stay "
                                f"unchanged){unverified}", sid))
        for sid, rows in hard_by_shot.items():
            listed = ", ".join(f"{f.get('kind', 'FACT')} '{str(f.get('text', ''))[:80]}'" for f in rows)
            out.append(_finding("MISSING_CARRIER", "HARD", shot_beat[sid],
                                f"HIGH {listed} (shot {sid}) stated in the source but no spoken line, voice-over or "
                                f"on-picture text carries {'it' if len(rows) == 1 else 'them'}: make every one "
                                f"readable on screen{unverified}", sid))
        if partial:   # an input the audit could not read: say so once, so an empty list is not read as "all carried"
            out.append(_finding("STORY_FACT_AUDIT_PARTIAL", "WARN", None,
                                "story-fact audit ran on part of its inputs: " + "; ".join(partial)))
        return out
    except Exception as exc:  # noqa: BLE001 - advisory lens: any failure is one WARN, never a failed review
        return [_finding("STORY_FACT_AUDIT_UNAVAILABLE", "WARN", None,
                         f"story-fact audit could not run ({type(exc).__name__}: {str(exc)[:120]})")]


def dropped_segment(project_dir: Path, fact: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The source line condense dropped (in segments_full.json, not in segments.json) whose cues include the SRT cue
    fact ``fact`` and whose text states it; None otherwise (also for a project without segments_full.json)."""
    try:
        from . import story_fact_audit as sfa
    except ImportError:  # pragma: no cover - legacy flat import path
        from core import story_fact_audit as sfa
    pdir = P.preprod_dir(project_dir)
    if fact.get("srt_cue") is None or not (pdir / "segments_full.json").is_file()             or not (pdir / "segments.json").is_file():
        return None
    full = P._read_json(pdir / "segments_full.json")
    kept = {str(sg.get("id")) for sg in P._read_json(pdir / "segments.json") or [] if isinstance(sg, dict)}
    return next((sg for sg in (full if isinstance(full, list) else []) if isinstance(sg, dict)
                 and str(sg.get("id")) not in kept and fact.get("srt_cue") in (sg.get("cues") or [])
                 and sfa._carries(fact, str(sg.get("text") or ""))), None)


def _condense_dropped(project_dir: Path, fact: Dict[str, Any], man: Dict[str, Any], shot_beat: Dict[str, str],
                      sfa: Any) -> Optional[Tuple[Dict[str, Any], str]]:
    """``(dropped segment, anchor shot id)`` when ``fact`` (an SRT cue fact) is stated by a segment condense dropped:
    the anchor is the first patchable shot at or after that line in source time, else the last one before it."""
    seg = dropped_segment(project_dir, fact)
    if seg is None:
        return None
    t = float(seg.get("start_s") or 0.0)
    timed = [(float(s["source_start_s"]), str(s.get("shot_id"))) for s in man.get("shots") or []
             if isinstance(s, dict) and isinstance(s.get("source_start_s"), (int, float))
             and shot_beat.get(str(s.get("shot_id")))]
    after = [x for x in timed if x[0] >= t]
    before = [x for x in timed if x[0] < t]
    anchor = min(after) if after else (max(before) if before else None)
    return (seg, anchor[1]) if anchor else None


_SIZE_WORDS = re.compile(r"\b(?:tiny|small|little|large|big|huge|giant|long|short|tall|wide|narrow|thick|thin|slim|"
                         r"heavy|pocket|palm|hand|fist|finger|thumb|arm|knee|waist|[a-z]+-sized|[a-z]+-sheet|"
                         r"\d+\s*(?:mm|cm|m|inch(?:es)?|ft|feet|foot))\b|\b\d+-(?:inch|foot|metre|meter)\b", re.I)


def _prop_holder_findings(beats: List[Dict[str, Any]], bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    """prop_holder_v1: a prop changes holder only on a beat that shows it, and a prop that left the scene comes back
    only with a carrier. WARN only; props without ``holder_tracking`` are not checked."""
    if not _causal.prop_holder_enabled(bible):
        return []
    authored = {str(k) for b in beats for f in ("state_in", "state_out") if isinstance(b.get(f), dict) for k in b[f]}
    tracked = [p for p in bible.get("props_ledger") or [] if isinstance(p, dict) and p.get("id")
               and (_causal.holder_windows(p) or _causal.holder_state_key(str(p["id"])) in authored)]
    if not tracked:
        return []
    match = ScreenplayCompiler._match_window_key
    states = _causal.resolve(bible, beats, match)
    people = {str(c.get("id")): str(c.get("name") or c.get("id"))
              for c in bible.get("characters") or [] if isinstance(c, dict)}
    who = lambda h: "nobody" if h == _causal.NOBODY else people.get(h, h)
    out: List[Dict[str, Any]] = []
    for prop in tracked:
        pid = str(prop["id"])
        eid = _causal.holder_state_key(pid)
        windows = _causal.holder_windows(prop)
        kws = [k for k in prop.get("keywords") or [] if k]
        word = str(kws[0] if kws else prop.get("name") or pid)
        if not _SIZE_WORDS.search(str(prop.get("description") or "")):
            out.append(_finding("PROP_NO_SIZE_WORD", "WARN", None,
                                f"{pid} changes hands but its description has no size word (e.g. palm-sized, A4-sheet)"))
        for holder in sorted(set(windows.values()) - set(people) - {_causal.NOBODY}):
            out.append(_finding("PROP_HOLDER_UNKNOWN", "WARN", None,
                                f"{pid} holder_tracking names '{holder}': use a character id or 'none'"))
        track = {str(k): str(v) for k, v in (prop.get("state_tracking") or {}).items()}
        last: Optional[str] = None  # the holder as last recorded
        since = -1  # beat index of that record
        removed: Optional[int] = None  # beat index where the prop left the scene with nobody
        for i, (b, st) in enumerate(zip(beats, states)):
            bid = b.get("beat_id")
            key = str(b.get("prop_source_beat_id") or bid or "")
            chapter = str(b.get("chapter_id") or "CH01")
            own = _causal.window_values(windows, chapter, key, match)[0] is not None or any(
                eid in (b.get(f) or {}) for f in ("state_in", "state_out") if isinstance(b.get(f), dict))
            if any(w.get("entity") == eid and w.get("code") == _causal.STATE_CHAPTER_RESET for w in st["warnings"]):
                own, removed = True, None  # an authored chapter reset: a holder change that still needs a beat
            if last is None and st["state_in"].get(eid):
                last, since = _causal.holder_value(st["state_in"][eid]), i - 1  # known from a chapter window
            new = _causal.holder_value(st["state_out"].get(eid))
            carried = bool(own and new and new != _causal.NOBODY)
            if own and new:
                if last is not None and new != last and not _causal.shows_handover(b, prop, new):
                    shown = next((beats[j].get("beat_id") for j in range(since + 1, i)
                                  if _causal.shows_handover(beats[j], prop, new)), None)
                    hint = ""
                    if _causal.NOBODY not in (new, last):
                        hint = (f"; if {who(new)}'s '{word}' is another object, give it a second prop id "
                                f"(e.g. {pid}_2)")
                    if shown is None:
                        out.append(_finding("PROP_HOLDER_NO_HANDOVER", "WARN", bid,
                                            f"{pid} goes from {who(last)} to {who(new)} and no beat shows it{hint}"))
                    else:  # a beat window is the END state: the entry belongs on the beat that shows the hand-over
                        out.append(_finding("PROP_HOLDER_ENTRY_LATE", "WARN", bid,
                                            f"{pid} goes from {who(last)} to {who(new)} at {shown}: put the "
                                            "holder_tracking entry on that beat"))
                last, since = new, i
                if new != _causal.NOBODY:
                    removed = None
            beat_out = b.get("state_out") if isinstance(b.get("state_out"), dict) else {}
            here = beat_out.get(pid) or _causal.window_values(track, chapter, key, match)[0]
            if here and not carried and (_REMOVED.search(here) or kf_staging.is_gone(here)):
                removed, last, since = i, _causal.NOBODY, i
            elif here and removed is not None and not carried:
                out.append(_finding("PROP_RETURN_NO_CARRIER", "WARN", bid,
                                    f"{pid} left the scene at {beats[removed].get('beat_id')} and is back with no "
                                    "carrier: author holder_tracking and the beat that brings it"))
                removed = None
    return out


def hard_open(findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [f for f in findings if f.get("severity") == "HARD" and f.get("status", "open") == "open"]


# ------------------------------------------------------------------------------------------------ tasks
_STORY_FLOW_REPORT_ONLY = "REPORT ONLY - set patch to null on every finding."
_STORY_FLOW_PATCHES = ("Propose a patch (opening_state, action_summary, framing, characters_present, ...) whenever an "
                       "edit of that one beat fixes the finding without changing the story. Never dialogue or narration.")
_S1_RULE = """\
- Blocking classes: a finding about time of day, opening state vs action, an unexplained arrival / appearance / exit, a
  missed must_show, prop custody / state / a locked thing, or an unestablished / unplanted element blocks the film even
  as WARN until a patch fixes it. Name its class with those words and give the patch whenever a beat edit fixes it.
"""
_LENS_FOCUS = {
    "continuity": (
        "Check CONTINUITY across the beats: who is on screen vs who speaks or is addressed; props in the right "
        "hands and state (custody, before/after); wardrobe and injuries carried forward; location and time of day "
        "stable inside a scene; eyeline and screen side unchanged unless the cut explains it; nobody appears "
        "or vanishes without a reason in the text."),
    "story_flow": (
        "Check STORY FLOW: does each beat follow from the previous one; is the order of events the source's order; "
        "any beat that repeats another or adds nothing; any jump the audience cannot follow; does the chapter "
        "open and close on something. " + _STORY_FLOW_REPORT_ONLY),
    "generability": (
        "Check GENERABILITY for an image-to-video model with 5-10 s shots: more than 3 characters in frame; fast or "
        "multi-step motion; hands on small props in close-up; two people touching; text or numbers on screen; "
        "a prop that must change state mid-shot; a first frame (opening_state) that cannot be held still. "
        "Propose a patch that frames the problem out (wider frame, hands out of shot, one action per beat) "
        "without changing the story."),
}

# R5 (r5u1, 2026-12-01): all 6 lens r00 answers were rejected on attempt 1 for gate rules the task never stated (RED
# hands on a small prop x4, OPENING_STATE_UNLISTED_CHAR x2, PRESENCE_CUT_HIDDEN, AXIS_MISMATCH). With
# world_rules.preprod_patch_per_beat_v1 on, a patching lens task states the gate's binding rules before the first answer;
# the gate itself (_patch_rejections) is unchanged. Off: the task is byte-identical.
_PATCH_GATE_RULES = """\
- Patch gate (binding): code checks every patch on the beat and the film it leaves, before it applies, and REJECTS one
  that breaks any rule below. Write every patch to keep them; when no patch can, set patch null.
  - RED staging (action_summary and opening_state): no hand, finger, palm or grip on a small object (phone, cash,
    bills, coins, keys, card, cup, glass, pen, letter, fruit ...); no hand resting on a story prop from the props list;
    no pouring; no counting money; no readable text (a sign, label, screen, note or headline someone reads); no
    dropped, released, thrown or falling small object; no mechanism stopped part way; no body squeezing or crawling
    through a gap. Keep the action by showing the prop at rest with the hands out of view, or the face reacting.
  - Cast in the opening state: opening_state names (full or first name) only characters in characters_present.
  - Partner presence: a medium or close single must not leave out a character who stands in frame with the subject
    in a beat within 2 cuts of the same scene (the cut makes the partner pop in and out). Before you narrow a beat to
    a single, or widen one to a two-shot, check both neighbours on each side: a two-shot next to a single that drops
    the partner fails the single.
  - Screen axis: every side (screen-left / screen-right) and gaze you write follows the SCREEN AXIS table below.
"""


_REVIEW_RULES = """\
Rules:
- Work only from this chapter view. Do not open other files unless a beat id needs the story bible check below.
  Never run, copy or dry-run the pipeline: code checks your answer in seconds and sends back every error to fix.
- Do not change story meaning. Never touch dialogue or narration text. A finding is about something a viewer or the
  video model would get wrong, not about taste.
- severity: HARD = will visibly break the film or the generation (blocks keyframes); WARN = worth knowing; OK is not used.
- Each finding names one beat_id from this chapter and a short class (UPPER_SNAKE). At most 12 findings; none is fine.
- patch is null or an object with only these fields of that one beat: {fields}. `characters_present` must list
  bible character ids. `framing` must be one of: {framings}.
- A HARD finding without a valid patch stays open and blocks the film, so give a patch whenever a fix exists.
- Write ONLY the answer JSON file named below, as: {{"lens": "{lens}", "chapter_id": "{ch}", "findings": [
  {{"beat_id": "B01", "severity": "HARD", "class": "PROP_CUSTODY", "finding": "...", "patch": {{"action_summary": "..."}}}}]}}
"""


def _must_show_lines(ch_id: str, beats: List[Dict[str, Any]], bible: Dict[str, Any]) -> List[str]:
    """D32: the chapter's own must_show items, each with where it is covered film-wide; items of other chapters are
    listed apart so the lens does not call them missing from this view."""
    mine: List[str] = []
    other: List[str] = []
    for c in _must_show_cover(beats, bible):
        (other if c["chapter_id"] not in (None, ch_id) else mine).append(f"{c['what']} [{_cover_note(c)}]")
    lines = ["must_show (coverage is judged film-wide; report only an item marked NOT covered): " + " | ".join(mine)]
    if other:
        lines.append("must_show of other chapters (checked in their own view, never missing from this one): "
                     + " | ".join(other))
    return lines


def _chapter_view(ch_id: str, beats: List[Dict[str, Any]], bible: Dict[str, Any], manifest: Dict[str, Any],
                  code_found: List[Dict[str, Any]]) -> str:
    chars = {c["id"]: c for c in bible.get("characters") or []}
    shots_by_beat: Dict[str, List[str]] = {}
    for s in manifest.get("shots") or []:
        lvl = P.rating_level(s.get("generability")) or "?"
        shots_by_beat.setdefault(P._source_beat_id(s), []).append(f"{s['shot_id']}:{lvl}")
    lines = [f"# Chapter {ch_id} review view", "",
             "Characters: " + "; ".join(f"{c['id']} = {c.get('name')}" for c in chars.values()),
             "Locations: " + "; ".join(f"{l['id']} = {l.get('name')}" for l in bible.get("locations") or []),
             "Props: " + "; ".join(f"{p['id']} ({p.get('name')})" for p in bible.get("props_ledger") or []),
             *_must_show_lines(ch_id, beats, bible), "", "## Beats", ""]
    shots_by_beat_obj: Dict[str, List[Dict[str, Any]]] = {}
    for s in manifest.get("shots") or []:
        if isinstance(s, dict):
            shots_by_beat_obj.setdefault(P._source_beat_id(s), []).append(s)
    for b in beats:
        if b.get("chapter_id") != ch_id:
            continue
        bshots = shots_by_beat_obj.get(str(b.get("beat_id") or ""), [])
        all_silent_mode = bool(bshots) and all(
            str(s.get("audio_mode") or "").upper() == "SILENT_ACTION" for s in bshots
        )
        shot_vo = (
            ""
            if all_silent_mode
            else next(
                (str(s.get("voiceover_text") or "").strip() for s in bshots if str(s.get("voiceover_text") or "").strip()),
                "",
            )
        )
        vo_text = "" if all_silent_mode else str(b.get("voiceover_text") or shot_vo or "").strip()
        spoken = b.get("dialogue") or vo_text or b.get("narration") or ""
        if b.get("dialogue"):
            who = f"{b.get('speaker')} -> {b.get('addressee')}"
        elif vo_text:
            who = "VO (HYBRID_VO)"
        elif spoken:
            who = "SILENT_ACTION (unspoken source note; audience hears NO voice)" if all_silent_mode else "VO"
        else:
            who = "silent"
        ri_line = (
            f"\n    readable_insert: {b['readable_insert'].get('text')!r}"
            if isinstance(b.get("readable_insert"), dict) and b["readable_insert"].get("text")
            else ""
        )
        lines.append(
            f"- {b['beat_id']} [{b.get('scene_id', '')}] {b.get('location')} present={b.get('characters_present')} "
            f"framing={b.get('framing')} gaze={b.get('gaze', '-')}\n"
            f"    action_summary: {b.get('action_summary')}\n    opening_state: {b.get('opening_state')}\n"
            f"    {who}: {spoken[:160]}{ri_line}\n    shots: {', '.join(shots_by_beat.get(b['beat_id'], [])) or '-'}"
            + (f"\n    props: {b['prop_states']}" if b.get("prop_states") else ""))
    mine = [f for f in code_found if any(b["beat_id"] == f.get("beat_id") and b.get("chapter_id") == ch_id
                                         for b in beats)]
    if mine:
        lines += ["", "## Already found by code (do not repeat)", ""]
        lines += [f"- {f['beat_id']} {f['class']} ({f['severity']}): {f['finding']}" for f in mine]
    return "\n".join(lines) + "\n"


STALE_DIR = "stale"   # preprod/answers/stale/: lens answers set aside because the beats or the bible moved on


def _digest(blob: Any) -> str:
    return hashlib.sha1(json.dumps(blob, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:16]


def _chapter_keys(beats: List[Dict[str, Any]]) -> Dict[str, str]:
    """D30: a hash per chapter of the beats a lens view and its answers were computed from."""
    rows: Dict[str, List[Dict[str, Any]]] = {}
    for b in beats:
        rows.setdefault(str(b.get("chapter_id")), []).append(b)
    return {ch: _digest(r) for ch, r in rows.items()}


def _bible_key(bible: Dict[str, Any]) -> str:
    """Only what a chapter view shows (plus the look and set facts the lenses judge against); a keyframe run that
    rewrites turnaround image paths in the bible must not invalidate every answer."""
    def pick(rows: Any, keys: Sequence[str]) -> List[Dict[str, Any]]:
        return [{k: r.get(k) for k in keys} for r in rows or [] if isinstance(r, dict)]
    return _digest({"characters": pick(bible.get("characters"), ("id", "name", "axis_gaze", "look_verbatim")),
                    "locations": pick(bible.get("locations"), ("id", "name", "look_verbatim", "set_facts")),
                    "props_ledger": bible.get("props_ledger") or [], "must_show": bible.get("must_show") or []})


def _stale_chapters(
    state: Any,
    beats: List[Dict[str, Any]],
    bible: Dict[str, Any],
    manifest_sha: Optional[str] = None,
) -> List[str]:
    """Chapters whose beats, bible, OR compiled shots_manifest differ from what the cached view and answers were computed from.
    R4-C01: check manifest_sha256 & bible_hash independently of chapter_hashes, and fail closed on missing hashes when model_first_preprod_v1 is ON."""
    if state is None:
        return []
    now = _chapter_keys(beats)
    if not isinstance(state, dict):
        return list(now)
    old = state.get("chapter_hashes")
    old_msha = state.get("manifest_sha256")
    manifest_moved = bool(manifest_sha and old_msha and old_msha != manifest_sha)
    bible_moved = ("bible_hash" in state) and (state.get("bible_hash") != _bible_key(bible))
    mf_on = ((bible.get("world_rules") or {}).get(MODEL_FIRST_FLAG) is True)
    missing_hashes_strict = mf_on and (
        not isinstance(old, dict)
        or not old
        or not state.get("bible_hash")
        or (bool(manifest_sha) and not old_msha)
    )
    if manifest_moved or bible_moved or missing_hashes_strict:
        return list(now)
    if not isinstance(old, dict):
        return []
    moved = state.get("bible_hash") != _bible_key(bible) or (bool(manifest_sha) and old_msha != manifest_sha)
    return [ch for ch in now if moved or old.get(ch) != now[ch]] + [ch for ch in old if ch not in now]


def _set_aside_answers(project_dir: Path, chapters: Sequence[str], tag: str) -> List[str]:
    adir = P.preprod_dir(project_dir) / "answers"
    moved: List[str] = []
    for ch in chapters:
        for lens in LENSES:
            src = adir / f"review_{lens}_{ch}.json"
            if src.is_file():
                (adir / STALE_DIR).mkdir(parents=True, exist_ok=True)
                src.replace(adir / STALE_DIR / f"{src.stem}.{tag}.json")
                moved.append(src.name)
    return moved


def _refresh_state_hashes(project_dir: Path, bible: Dict[str, Any]) -> None:
    """The gate's own writes (applied patches, auto-fixes, restage) are what its answers asked for: re-key the state
    to them, so only an edit made outside the gate makes the cached answers stale."""
    path = review_dir(project_dir) / "review_state.json"
    try:
        state = P._read_json(path)
        if isinstance(state, dict) and isinstance(state.get("chapter_hashes"), dict):
            state["chapter_hashes"] = _chapter_keys(_read_review_beats(project_dir / "beats.json"))
            state["bible_hash"] = _bible_key(bible)
            msha = _file_sha256_safe(project_dir / "shots_manifest.json")
            if msha:
                state["manifest_sha256"] = msha
            P._write_json(path, state)
    except (OSError, ValueError):
        pass


def review_prepare(project_dir: Path) -> Dict[str, Any]:
    """Write chapter views and lens tasks. Returns the plan (answer files per lens and chapter)."""
    project_dir = Path(project_dir).resolve()
    beats = _read_review_beats(project_dir / "beats.json")
    bible = P._read_json(project_dir / "story_bible.json")
    manifest = P._read_json(project_dir / "shots_manifest.json")
    found = code_checks(beats, bible, manifest, _unsure_segments(project_dir))
    s1 = s1_enabled(bible)
    rdir = review_dir(project_dir)
    adir = P.preprod_dir(project_dir) / "answers"
    adir.mkdir(parents=True, exist_ok=True)
    rdir.mkdir(parents=True, exist_ok=True)
    try:   # D30: answers asked about beats or a bible that have since changed are never replayed
        old_state = P._read_json(rdir / "review_state.json") if (rdir / "review_state.json").is_file() else None
    except (OSError, ValueError):
        old_state = None
    cur_msha = _file_sha256_safe(project_dir / "shots_manifest.json")
    stale = _stale_chapters(old_state, beats, bible, manifest_sha=cur_msha)
    moved = _set_aside_answers(project_dir, stale, _digest(old_state.get("chapter_hashes"))[:8]) if stale else []
    chapters: List[str] = []
    for b in beats:
        if b.get("chapter_id") not in chapters:
            chapters.append(b["chapter_id"])
    plan: List[Dict[str, Any]] = []
    for ch in chapters:
        view = rdir / f"{ch}_view.md"
        view.write_text(_chapter_view(ch, beats, bible, manifest, found), encoding="utf-8")
        for lens in LENSES:
            ans = adir / f"review_{lens}_{ch}.json"
            task = rdir / f"review_{lens}_{ch}_task.md"
            focus = _LENS_FOCUS[lens]
            if s1:
                focus = focus.replace(_STORY_FLOW_REPORT_ONLY, _STORY_FLOW_PATCHES)
            body = (
                f"# Pre-production review: {lens} lens, chapter {ch}\n\n"
                f"Read the chapter view: {view}\n\n{focus}\n\n"
                + _REVIEW_RULES.format(fields=", ".join(PATCH_FIELDS), framings=", ".join(P.FRAMINGS),
                                       lens=lens, ch=ch)
                + (_S1_RULE if s1 else "")
                + (_PATCH_GATE_RULES + "\n" + axis_block(bible) + "\n"
                   if P.patch_per_beat_enabled(bible) and lens in (LENSES if s1 else PATCHING_LENSES) else "")
                + f"\nAnswer file (write only this): {ans}\n")
            task.write_text(body, encoding="utf-8")
            plan.append({"lens": lens, "chapter_id": ch, "task": str(task), "answer": str(ans),
                         "exists": ans.is_file()})
    state = {"schema_version": P.SCHEMA_VERSION, "prepared_epoch": time.time(), "chapters": chapters,
             "lens_tasks": plan, "code_findings": len(found),
             "chapter_hashes": _chapter_keys(beats), "bible_hash": _bible_key(bible),
             "manifest_sha256": cur_msha}
    P._write_json(rdir / "review_state.json", state)
    pending_answers = [t["answer"] for t in plan if not t.get("exists")]
    if pending_answers:
        rep_path = Path(project_dir) / REPORT_FILE
        prior_rep: Dict[str, Any] = {}
        if rep_path.is_file():
            try:
                loaded = P._read_json(rep_path)
                if isinstance(loaded, dict):
                    prior_rep = loaded
            except (OSError, ValueError):
                prior_rep = {}
        pending_rep = {
            **prior_rep,
            "schema_version": P.SCHEMA_VERSION,
            "checks_version": CHECKS_VERSION,
            "project_dir": str(Path(project_dir)),
            "code_only": False,
            "prepared_only": True,
            "lens_pending": True,
            "lenses_verified": False,
            "keyframes_blocked": True,
            "exit_code": EXIT_REVIEW_WAITING,
            "pending_tasks": pending_answers,
        }
        P._write_json(rep_path, pending_rep)
    return {"plan": plan, "chapters": chapters, "code_findings": found, "stale": stale, "moved": moved}


# ------------------------------------------------------------------------------------------------ answers
def _must_show_cover(beats: List[Dict[str, Any]], bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    """D32 + G06: where each must_show item is covered film-wide, enforcing semantic mismatch checks (no false cover on
    reversed roles, wrong giver/recipient, negated action, state opposition, or swapped numbers)."""
    have = [(b, _beat_text(b)) for b in beats]
    out: List[Dict[str, Any]] = []
    for item in bible.get("must_show") or []:
        what = item.get("what", "") if isinstance(item, dict) else str(item)
        toks = _must_show_tokens(what)
        covers: List[Tuple[str, Any, List[str], float]] = []
        for b, btxt in have:
            r, mismatch = _must_show_beat_matches(what, toks, btxt)
            if r >= 0.5 and mismatch is None:
                covers.append((str(b.get("beat_id")), b.get("chapter_id"), [str(s) for s in b.get("segment_ids") or []], r))
        covers.sort(key=lambda c: -c[3])
        out.append({"what": what, "toks": toks, "covers": covers,
                    "chapter_id": item.get("chapter_id") if isinstance(item, dict) else None})
    return out


def _cover_note(c: Dict[str, Any]) -> str:
    if not c["covers"]:
        return "NOT covered by any beat"
    bid, ch, segs, _ = c["covers"][0]
    return f"covered by {bid} ({ch}, segments {', '.join(segs) or '-'})"


def _covered_elsewhere(f: Dict[str, Any], chapter_of: Dict[str, Any], cover: List[Dict[str, Any]]) -> Optional[str]:
    """D32: a lens finding that a must_show is missing from a beat of chapter X, when the item is covered by a beat of
    another chapter (or belongs to another chapter): the lens saw one chapter view, the coverage is film-wide. Returns
    the reason, or None when the finding stands."""
    if not re.search(r"MUST[\W_]*SHOW", str(f.get("class")).upper()):
        return None
    ftoks = {_stem(t) for t in _tokens(str(f.get("finding")))}
    best, item = 0.0, None
    for c in cover:
        r = len(c["toks"] & ftoks) / len(c["toks"]) if c["toks"] else 0.0
        if r > best:
            best, item = r, c
    if item is None or best < 0.5 or not item["covers"]:
        return None
    mine = chapter_of.get(f.get("beat_id"))
    elsewhere = [c for c in item["covers"] if c[1] != mine]
    if item["chapter_id"] not in (None, mine) or len(elsewhere) == len(item["covers"]):
        pick = (elsewhere or item["covers"])[0]
        return f"must_show '{item['what'][:80]}' is {_cover_note({**item, 'covers': [pick]})} film-wide"
    return None


def _patch_red(new: Dict[str, Any], values: Dict[str, Any], bible: Dict[str, Any]) -> List[str]:
    """WP P round 2, model-first flag on: a lens patch that writes a restage field protects the beat from the code
    restage, so a beat it leaves RED stays RED. Returns the RED families ("family (phase: "evidence")"), empty = OK."""
    if ((bible or {}).get("world_rules") or {}).get(MODEL_FIRST_FLAG) is not True:
        return []
    if not set(values) & set(P.RESTAGE_FIELDS):
        return []
    r = P.rate_shot(dict(new), bible)
    if r.get("level") != "RED":
        return []
    return [f"{x['family']} ({x['phase']}: \"{x['evidence']}\")" for x in r["reasons"] if x["level"] == "RED"]


_PATCH_REJECTED = "patch rejected"
_FEEDBACK_MARK = "## Gate feedback: answer rejected, every error listed (answer this file again)"


def _patch_rejections(data: Dict[str, Any], lens: str, beats: List[Dict[str, Any]], idx: Dict[str, int],
                      work: Dict[str, Dict[str, Any]], bible: Dict[str, Any], applied: set, patching: Sequence[str],
                      waivers: Optional[Dict[str, str]], audio_mode: str = "native_drama",
                      cinematic_cutaways: bool = False, merged: Optional[set] = None) -> List[str]:
    """D31: run the deterministic beat checks (axis, opening_state cast, location, staging ...) on the beat as the patch
    would leave it, before the patch is ever applied. A patch that adds a HARD finding the beat did not have is
    rejected; `work` carries the patches accepted so far, so two patches on one beat are judged together.
    WP P round 4: a HARD finding the patch adds on a neighbour counts too, and so does one on the compiled shots of any
    beat (PRESENCE_CUT_HIDDEN: a single next to a two-shot); every added finding is named, not only the first."""
    out: List[str] = []
    if lens not in patching:
        return out
    # R5 (r5u1 r01 B022): flag on, a patch that leaves a covered must_show item uncovered film-wide is rejected
    ms_check = P.patch_per_beat_enabled(bible) and bool(bible.get("must_show"))
    now: Optional[Tuple[Dict[str, set], Dict[Tuple[str, str, str], str], Optional[str]]] = None   # accepted so far
    for i, f in enumerate(data.get("findings") or []):
        if not f.get("patch"):
            continue
        if waivers is not None and _s1_judge(_lens_row(lens, f), waivers):
            continue   # a waived finding's patch is never applied
        if _patch_key(lens, f) in applied:
            continue   # applied by an earlier review: the gate never writes it again
        if merged is not None and "refused:" + _patch_key(lens, f) in applied:
            continue   # R5 (Codex r2 H3): a refused patch is never written, so the film is not judged with it
        if merged and _patch_key(lens, f) in merged:
            continue   # R5: resolved by a same-field merge this round; the beat carries the merged value
        bid = f["beat_id"]
        cur = work.get(bid, beats[idx[bid]])
        values = {k: _patch_value(k, v) for k, v in f["patch"].items()}
        if all(cur.get(k) == v for k, v in values.items()):
            continue
        new = {**cur, **values}
        base = [work.get(b["beat_id"], b) for b in beats]
        if now is None:
            now = _film_hard(base, bible, audio_mode, cinematic_cutaways)
        then = _film_hard([new if b["beat_id"] == bid else b for b in base], bible, audio_mode, cinematic_cutaways)
        added = _added_hard(now, then, bid)
        red = _patch_red(new, values, bible)
        lost = _must_show_dropped(base, new, bid, bible) if ms_check and not added and not red else []
        if added:
            out.append(f"findings[{i}]: {_PATCH_REJECTED}: it would add HARD " + "; ".join(added)
                       + ". Give a patch that keeps the bible (axis_gaze, characters_present, location) and the "
                       "partner in frame, or patch null")
        elif red:
            out.append(f"findings[{i}]: {_PATCH_REJECTED}: it would leave {bid} RED: {'; '.join(red)}. Code never "
                       "restages a beat a patch wrote, so rewrite that field without it (the hands and the prop out "
                       "of view, no readable text, no moving small object), or patch null")
        elif lost:
            out.append(f"findings[{i}]: {_PATCH_REJECTED}: {MUST_SHOW_DROPPED} on {bid}: " + "; ".join(lost)
                       + ". Keep the item's words in a picture field (action_summary or opening_state), or patch null")
        else:
            work[bid] = new
            now = then   # the accepted patch is part of the film the next patch is judged on
    return out


MUST_SHOW_DROPPED = "MUST_SHOW_DROPPED"


def _must_show_dropped(base: List[Dict[str, Any]], new: Dict[str, Any], bid: str, bible: Dict[str, Any]) -> List[str]:
    """R5: the must_show items the film covered before this beat change and no beat covers after it (the director
    gate's per-item check, preprod_director must_show [i] ... was covered by)."""
    c0 = _must_show_cover(base, bible)
    c1 = _must_show_cover([new if b["beat_id"] == bid else b for b in base], bible)
    return [f"must_show [{k}] {a['what'][:120]!r} was covered by {', '.join(c[0] for c in a['covers'])} and no beat "
            "covers it after this patch" for k, (a, b) in enumerate(zip(c0, c1)) if a["covers"] and not b["covers"]]


def _film_hard(beats: List[Dict[str, Any]], bible: Dict[str, Any], audio_mode: str, cinematic_cutaways: bool
               ) -> Tuple[Dict[str, set], Dict[Tuple[str, str, str], str], Optional[str]]:
    """({beat: {(class, finding)}} of the beat checks over the whole film, {shot key: finding} of the compiled shots,
    compile error). The whole film, not a window: a prop removed many beats earlier makes a later mention HARD."""
    per: Dict[str, set] = {}
    for f in code_checks(copy.deepcopy(beats), bible, None):
        if f["severity"] == "HARD" and f.get("beat_id") is not None:
            per.setdefault(str(f["beat_id"]), set()).add((f["class"], str(f["finding"])))
    found, err = shot_code_findings(bible, beats, audio_mode, cinematic_cutaways)
    shots = {k: str(f["finding"]) for f in found for k in shot_keys([f])}
    return per, shots, err


def _added_hard(now: Tuple[Dict[str, set], Dict[Tuple[str, str, str], str], Optional[str]],
                then: Tuple[Dict[str, set], Dict[Tuple[str, str, str], str], Optional[str]], bid: str) -> List[str]:
    """Every HARD finding `then` has that `now` has not: on the patched beat by class and text, on any other beat by
    class (its text may name the patched neighbour), on the compiled shots by beat, class and person, and a compile
    failure the film did not have."""
    out: List[str] = []
    for b2, rows in sorted(then[0].items()):
        old = now[0].get(b2, set())
        old_cls = {c for c, _ in old}
        out += [f"{c} on {b2} ({x})" for c, x in sorted(rows)
                if ((c, x) not in old if b2 == bid else c not in old_cls)]
    seen: set = set()
    for (b2, c, w), x in sorted(then[1].items()):
        if (b2, c, w) not in now[1] and (b2, c, x) not in seen:
            seen.add((b2, c, x))
            out.append(f"{c} on {b2} ({x})")
    if then[2] and not now[2]:
        out.append(f"a compile failure ({then[2]}): the beats no longer compile")
    return out


def _task_feedback(task: Any, lines: List[str]) -> None:
    """D31: the rejection goes back to the model as lines at the end of the lens task; a clean answer removes them."""
    if not task:
        return
    path = Path(task)
    try:
        text = path.read_text(encoding="utf-8")
        head = text.split(_FEEDBACK_MARK)[0].rstrip("\n") + "\n"
        new = head + (f"\n{_FEEDBACK_MARK}\n" + "\n".join(f"- {x}" for x in lines) + "\n" if lines else "")
        if new != text:
            path.write_text(new, encoding="utf-8")
    except OSError:
        pass


def validate_review_answers(project_dir: Path, beats: List[Dict[str, Any]], bible: Dict[str, Any],
                            audio_mode: str = "native_drama", cinematic_cutaways: bool = False) -> Dict[str, Any]:
    state = P._read_json(review_dir(project_dir) / "review_state.json")
    beat_ids = {b["beat_id"]: b.get("chapter_id") for b in beats}
    char_ids = {c["id"] for c in bible.get("characters") or []}
    cover = _must_show_cover(beats, bible) if bible.get("must_show") else []   # D32
    idx = {b["beat_id"]: i for i, b in enumerate(beats)}   # D31
    work: Dict[str, Dict[str, Any]] = {}
    s1 = s1_enabled(bible)
    patching = LENSES if s1 else PATCHING_LENSES
    waivers = _load_waivers(project_dir)[0] if s1 else None
    applied = _load_applied(project_dir)
    merged = _merged_keys(project_dir, beats) if P.patch_per_beat_enabled(bible) else None   # R5
    missing: List[str] = []
    rejected: Dict[str, List[str]] = {}
    ok: List[Dict[str, Any]] = []
    expected_chapters = sorted({str(b.get("chapter_id")) for b in beats if isinstance(b, dict) and b.get("chapter_id")})
    seen_task_pairs: Set[Tuple[str, str]] = set()
    for t in state.get("lens_tasks") or []:
        if not isinstance(t, dict):
            continue
        seen_task_pairs.add((str(t.get("chapter_id") or ""), str(t.get("lens") or "")))
        path = Path(t["answer"])
        if not path.is_file():
            missing.append(path.name)
            continue
        data, err = P._load_answer(path)
        errs: List[str] = []
        if err:
            errs.append(err)
        elif not isinstance(data, dict) or data.get("lens") != t["lens"] or data.get("chapter_id") != t["chapter_id"]:
            errs.append(f"lens/chapter_id must be {t['lens']}/{t['chapter_id']}")
        else:
            for i, f in enumerate(data.get("findings") or []):
                tag = f"findings[{i}]"
                if not isinstance(f, dict):
                    errs.append(f"{tag} is not an object")
                    continue
                if beat_ids.get(f.get("beat_id")) != t["chapter_id"]:
                    errs.append(f"{tag}: beat_id {f.get('beat_id')} is not in {t['chapter_id']}")
                if f.get("severity") not in ("HARD", "WARN"):
                    errs.append(f"{tag}: severity must be HARD or WARN")
                if not str(f.get("class") or "").strip() or not str(f.get("finding") or "").strip():
                    errs.append(f"{tag}: class and finding are required")
                patch = f.get("patch")
                if patch is not None:
                    if not isinstance(patch, dict) or not patch:
                        errs.append(f"{tag}: patch must be null or a non-empty object")
                        continue
                    for k, v in patch.items():
                        if k not in PATCH_FIELDS:
                            errs.append(f"{tag}: patch field {k} is not allowed")
                        elif k == "characters_present" and not (isinstance(v, list) and v
                                                                  and all(x in char_ids for x in v)):
                            errs.append(f"{tag}: characters_present must be bible character ids")
                        elif k == "framing" and str(v).strip().lower() not in P._FRAMING_BY_KEY:
                            errs.append(f"{tag}: framing must be one of the listed framings")
                        elif k not in ("characters_present", "framing") and not (isinstance(v, str) and v.strip()):
                            errs.append(f"{tag}: patch {k} must be a non-empty string")
        snap = dict(work)
        if not errs:
            for f in data.get("findings") or []:   # D32: a must_show met in another chapter is not missing
                why = _covered_elsewhere(f, beat_ids, cover) if cover else None
                if why:
                    f.update({"class": "COVERAGE_ELSEWHERE", "severity": "WARN", "patch": None,
                              "orig_finding_sha256": _ft_digest(str(f["finding"]).strip()),
                              "finding": f"{why} (the lens saw one chapter): {str(f['finding']).strip()[:160]}"})
            errs.extend(_patch_rejections(data, t["lens"], beats, idx, work, bible, applied, patching, waivers,
                                          audio_mode, cinematic_cutaways, merged))
        # WP P round 4: the retry task lists every error of the answer (schema errors too), never only the first six
        _task_feedback(t.get("task"), errs)
        if errs:
            rejected[path.name] = errs
            work.clear()
            work.update(snap)   # a rejected answer's patches are not applied: the next answer is judged without them
        else:
            ok.append(data)
    # R3-C02: required chapter x lens coverage derived directly from beats.json (never trust tampered chapters=[] in state!)
    for req_ch in expected_chapters:
        for req_lens in LENSES:
            if (req_ch, req_lens) not in seen_task_pairs:
                missing.append(f"review_{req_lens}_{req_ch}.json")
    out = {"ok": ok, "missing": missing, "rejected": rejected}
    if merged is not None:
        out["work"] = work   # R5: the film the gate accepted, the reference of the same-field merge gate
    return out


APPLIED_FILE = "applied_patches.json"
CHECKS_VERSION = "preprod-review/3"  # bump when the same input can be judged differently (3: OVERLAP_SPEAKER_UNSURE)
# 4: films with review_s1_v1, addressee_v1 or presence_edge_v1 (their S1 classes are HARD); other films stay on 3
CHECKS_VERSION_S1 = "preprod-review/4"


def _patch_value(key: str, value: Any) -> Any:
    """A patch value as it is written into the beat."""
    if key == "framing":
        return P._FRAMING_BY_KEY[str(value).strip().lower()]
    return list(value) if key == "characters_present" else str(value).strip()


def _patch_key(lens: str, f: Dict[str, Any]) -> str:
    patch = {k: _patch_value(k, v) for k, v in f["patch"].items()}
    raw = json.dumps([lens, f.get("beat_id"), str(f.get("class")).strip().upper(), patch],
                     sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _load_applied(project_dir: Path) -> set:
    try:
        return set(json.loads((review_dir(project_dir) / APPLIED_FILE).read_text(encoding="utf-8")).get("applied") or [])
    except (OSError, ValueError, AttributeError):
        return set()


def _s1_patch_clashes(beat: Dict[str, Any], lens: str, f: Dict[str, Any], applied: set,
                      written: Dict[Tuple[str, str], Any]) -> bool:
    """S1_FLAG: True when this patch would replace the value another finding of this run set (both would read fixed).
    A refused patch is remembered in `applied` and never written later: only a beat that matches it, a waiver or a new
    answer closes its finding. A patch an earlier review applied claims nothing: a later answer may move on from it."""
    key = _patch_key(lens, f)
    values = {(f["beat_id"], k): _patch_value(k, v) for k, v in f["patch"].items()}
    if all(beat.get(k) == v for (_, k), v in values.items()):
        written.update(values)
        return False
    if key in applied:
        return False
    if "refused:" + key not in applied and all(written.get(k, v) == v for k, v in values.items()):
        written.update(values)
        return False
    applied.add("refused:" + key)
    return True


def _apply_patches(beats: List[Dict[str, Any]], answers: List[Dict[str, Any]], applied: Optional[set] = None,
                   waivers: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """Apply whitelisted patches from patching lenses; return every lens finding with its status. D8: a patch is applied
    once. `applied` holds the keys of the patches an earlier review already applied: those are never written again (a
    lead's later edit of the beat stays) and read as fixed; a patch the beat already matches is recorded as applied.

    `waivers` given = S1_FLAG on: every lens may patch, S1 classes are HARD and patch first, a waived finding's patch is
    not applied, and a patch that clashes with another one stays open."""
    s1 = waivers is not None
    patching = LENSES if s1 else PATCHING_LENSES
    written: Dict[Tuple[str, str], Any] = {}
    applied = set() if applied is None else applied
    by_id = {b["beat_id"]: b for b in beats}
    out: List[Dict[str, Any]] = []
    todo = [(ans["lens"], f) for ans in answers for f in ans.get("findings") or []]
    if s1:   # stable: a blocking finding gets its patch before an advisory one
        todo.sort(key=lambda t: not is_s1_class(t[1]["class"]))
    for lens, f in todo:
        row = _lens_row(lens, f)
        patch = f.get("patch")
        if s1:
            if _s1_judge(row, waivers):
                out.append(row)
                continue
            if patch and _s1_patch_clashes(by_id[f["beat_id"]], lens, f, applied, written):
                row["note"] = _CLASH_NOTE
                if row["severity"] == "WARN":
                    row["status"] = "noted"
                out.append(row)
                continue
        if patch and lens in patching:
            beat = by_id[f["beat_id"]]
            changed = False
            key = _patch_key(lens, f)
            if key in applied:
                if s1 and _lost_patch(row, beat):
                    row["note"] = _LOST_NOTE   # stays open: only the beat, a waiver or a new answer closes it
                else:
                    row.update(status="fixed", no_change=True,
                               note="patch applied by an earlier review; edits since kept")
                out.append(row)
                continue
            for k, v in patch.items():
                nv = _patch_value(k, v)
                if beat.get(k) != nv:
                    beat[k] = nv
                    changed = True
            row["status"] = "fixed"
            row["no_change"] = not changed
            applied.add(key)
        elif patch:
            row["status"] = "open"
            row["note"] = "story_flow is report-only; patch ignored"
        if row["severity"] == "WARN" and row["status"] == "open":
            row["status"] = "noted"
        out.append(row)
    return out


def _patch_in_beat(row: Dict[str, Any], beat: Dict[str, Any]) -> bool:
    return all(beat.get(k) == _patch_value(k, v) for k, v in row["patch"].items())


def _lost_patch(row: Dict[str, Any], beat: Dict[str, Any]) -> bool:
    """S1_FLAG: a blocking finding an earlier review patched counts as fixed only while the beat still carries it."""
    return is_s1_class(row["class"]) and not _patch_in_beat(row, beat)


def _reopen_restaged(rows: List[Dict[str, Any]], by_id: Dict[str, Dict[str, Any]], applied: set) -> bool:
    """S1_FLAG: `rows` had their patch in the beat before the restage. One the restage rewrote is not fixed."""
    lost = [r for r in rows if not _patch_in_beat(r, by_id[r["beat_id"]])]
    for r in lost:
        key = _patch_key(r["source"], r)
        applied.discard(key)
        applied.add("refused:" + key)
        r.pop("no_change", None)
        r.update(status="open" if r["severity"] == "HARD" else "noted", note=_CLASH_NOTE)
    return bool(lost)


# ------------------------------------------------------------------------------------------------ R5 same-field merge
# r5u1 (2026-12-01): all 4 open S1 came from two lenses patching the same field of one beat. S1 on, the first patch won
# and the other stayed open; S1 off, the later one overwrote the first and both read fixed. With
# world_rules.preprod_patch_per_beat_v1 on, every such beat gets one merge task: the model writes one value per collided
# field and lists the findings that value fixes; the value goes through the same patch gate; a finding closes only when
# the gate passes the merge and the answer lists it. Flag off: none of this runs.
MERGE_STATE = "merge_state.json"
MERGE_MAX_REJECTS = 3   # = preprod_director.MAX_REJECTS; at the cap the first patch that passes the gate is applied
_MERGE_ANSWER = "review_merge_{bid}_{digest}.json"   # answers/review_*.json: preprod_director archives it per round


def _merge_todo(answers: List[Dict[str, Any]], s1: bool) -> List[Tuple[str, Dict[str, Any]]]:
    """= the order _apply_patches walks the findings in (S1: blocking classes first)."""
    todo = [(ans["lens"], f) for ans in answers for f in ans.get("findings") or []]
    if s1:
        todo.sort(key=lambda t: not is_s1_class(t[1]["class"]))
    return todo


def _merge_eligible(lens: str, f: Dict[str, Any], patching: Sequence[str], waivers: Optional[Dict[str, str]],
                    applied: set) -> bool:
    """A patch this review would write: a patching lens, not waived, not applied or refused by an earlier review."""
    if not isinstance(f.get("patch"), dict) or not f["patch"] or lens not in patching:
        return False
    if waivers is not None and _s1_judge(_lens_row(lens, f), waivers):
        return False
    key = _patch_key(lens, f)
    return key not in applied and "refused:" + key not in applied


def _merge_groups(answers: List[Dict[str, Any]], beats: List[Dict[str, Any]], waivers: Optional[Dict[str, str]],
                  applied: set) -> List[Dict[str, Any]]:
    """Beats where two eligible patches set one field to different values: {beat_id, fields, members [(label, lens,
    finding)]}, members in apply order, beats in film order. Every eligible patch that writes a collided field joins."""
    s1 = waivers is not None
    patching = LENSES if s1 else PATCHING_LENSES
    todo = [(lens, f) for lens, f in _merge_todo(answers, s1) if _merge_eligible(lens, f, patching, waivers, applied)]
    vals: Dict[Tuple[str, str], List[str]] = {}
    for _, f in todo:
        for k, v in f["patch"].items():
            vals.setdefault((f["beat_id"], k), []).append(json.dumps(_patch_value(k, v), ensure_ascii=False))
    hit: Dict[str, set] = {}
    for (bid, k), vs in vals.items():
        if len(set(vs)) > 1:
            hit.setdefault(bid, set()).add(k)
    out: List[Dict[str, Any]] = []
    for b in beats:
        fields = hit.get(b["beat_id"])
        if not fields:
            continue
        members = [(lens, f) for lens, f in todo if f["beat_id"] == b["beat_id"] and set(f["patch"]) & fields]
        out.append({"beat_id": b["beat_id"], "fields": sorted(fields),
                    "members": [(f"F{i}", lens, f) for i, (lens, f) in enumerate(members, 1)]})
    return out


_MERGE_SHOW = ("framing", "characters_present", "location", "action_summary", "opening_state", "speaker", "narration")


def _merge_task_body(g: Dict[str, Any], beats: List[Dict[str, Any]], bible: Dict[str, Any]) -> str:
    bid, fields = g["beat_id"], g["fields"]
    i = next(n for n, b in enumerate(beats) if b["beat_id"] == bid)
    beat = beats[i]
    lines = [f"# Same-field merge: beat {bid}, field(s) {', '.join(fields)}", "",
             "Two or more review findings patch the same field of this beat with different values, and a beat field "
             "holds one value. Write ONE value for each field below that fixes as many of the findings as it can, and "
             "list exactly the findings your value fixes. A finding you do not list stays open: it is never closed by "
             "a value it did not ask for. Do not list a finding your value does not fix.", "",
             f"## Beat {bid} now"]
    lines += [f"- {k}: {json.dumps(beat.get(k), ensure_ascii=False)}" for k in _MERGE_SHOW if beat.get(k) is not None]
    near = [b for b in beats[max(0, i - 2):i + 3] if b["beat_id"] != bid and b.get("chapter_id") == beat.get("chapter_id")]
    if near:
        lines += ["", "## Neighbours (2 each side, same chapter)"]
        lines += [f"- {b['beat_id']}: {b.get('framing')}; cast {b.get('characters_present')}; "
                  f"action {json.dumps(b.get('action_summary'), ensure_ascii=False)}" for b in near]
    lines += ["", "## Findings and their patches"]
    for label, lens, f in g["members"]:
        lines.append(f"- {label}: {lens} {str(f['class']).strip().upper()} ({f['severity']}) on {bid}: "
                     f"{str(f['finding']).strip()}")
        lines.append(f"  patch: {json.dumps({k: _patch_value(k, v) for k, v in f['patch'].items()}, ensure_ascii=False)}")
    items = [c for c in (_must_show_cover(beats, bible) if bible.get("must_show") else [])
             if any(x[0] == bid for x in c["covers"])]
    if items:
        lines += ["", "## must_show items this beat shows (keep their words in the picture fields)"]
        lines += [f"- {c['what']}" for c in items]
    lines += ["", "## Rules",
              f"- values: exactly the field(s) {', '.join(fields)}, each a non-empty string (characters_present: a list "
              "of bible character ids; framing: one of the listed framings). It must change the beat: a value equal "
              "to the beat as it is now fixes nothing.",
              "- fixes: the labels (F1, F2 ...) of the findings your values fix; at least one. The other fields of a "
              "listed finding's patch are written with it; an unlisted finding's patch is not written at all.",
              _PATCH_GATE_RULES.rstrip("\n"), axis_block(bible), "",
              "## Answer (JSON only)",
              json.dumps({"beat_id": bid, "values": {k: "..." for k in fields}, "fixes": ["F1", "F2"]}), ""]
    return "\n".join(lines)


def _merge_answer_errors(data: Any, g: Dict[str, Any], beat: Dict[str, Any], char_ids: set) -> List[str]:
    """Schema of a merge answer (the per-field checks of a lens patch, with a type guard)."""
    if not isinstance(data, dict) or data.get("beat_id") != g["beat_id"]:
        return [f"the answer must be an object with beat_id {g['beat_id']}"]
    errs: List[str] = []
    values, fixes = data.get("values"), data.get("fixes")
    if not isinstance(values, dict) or sorted(values) != g["fields"]:
        errs.append(f"values must set exactly {', '.join(g['fields'])}")
    else:
        for k, v in values.items():
            if k == "characters_present":
                if not (isinstance(v, list) and v and all(isinstance(x, str) and x in char_ids for x in v)):
                    errs.append("values: characters_present must be bible character ids")
            elif k == "framing":
                if not (isinstance(v, str) and v.strip().lower() in P._FRAMING_BY_KEY):
                    errs.append("values: framing must be one of the listed framings")
            elif not (isinstance(v, str) and v.strip()):
                errs.append(f"values: {k} must be a non-empty string")
    labels = [m[0] for m in g["members"]]
    if not (isinstance(fixes, list) and fixes and all(isinstance(x, str) and x in labels for x in fixes)):
        errs.append(f"fixes must list at least one of {', '.join(labels)}")
    if errs:
        return errs
    vals = {k: _patch_value(k, v) for k, v in values.items()}
    own = [{k: _patch_value(k, v) for k, v in f["patch"].items() if k in vals} for _, _, f in g["members"]]
    if all(beat.get(k) == v for k, v in vals.items()) and vals not in own:
        errs.append(f"values equal {g['beat_id']} as it is now: a merge must write the value that fixes the findings")
    return errs


def _carries(beat: Dict[str, Any], cand: Dict[str, Any]) -> bool:
    """The beat still holds the merged value (the speaker auto-fix may add a cast id after the merge: Codex r2 M8)."""
    return all(set(v) <= set(beat.get(k) or []) if k == "characters_present" else beat.get(k) == v
               for k, v in cand.items())


def _merge_gate(bid: str, cand: Dict[str, Any], base: Dict[str, Dict[str, Any]], film: Dict[str, Dict[str, Any]],
                beats: List[Dict[str, Any]], bible: Dict[str, Any], audio_mode: str, cinematic_cutaways: bool
                ) -> List[str]:
    """The lens patch gate on the merged beat. `film` is the film the lens gate accepted (every accepted lens patch,
    the colliding ones overwriting each other) with the merges resolved so far: the merged beat (the other lens
    patches of this beat + the merge) may add no HARD finding and lose no must_show item that film has, and may not be
    RED (Codex r2 H1/H2: a non-group patch may rely on a value of the group). Accepted: `film` carries the merged beat."""
    new = {**base.get(bid, beats[[b["beat_id"] for b in beats].index(bid)]), **cand}
    cur = [film.get(b["beat_id"], b) for b in beats]
    then_film = [new if b["beat_id"] == bid else b for b in cur]
    added = _added_hard(_film_hard(cur, bible, audio_mode, cinematic_cutaways),
                        _film_hard(then_film, bible, audio_mode, cinematic_cutaways), bid)
    if added:
        return [f"{_PATCH_REJECTED}: it would add HARD " + "; ".join(added) + ". Keep the bible (axis_gaze, "
                "characters_present, location) and the partner in frame"]
    red = _patch_red(new, cand, bible)
    if red:
        return [f"{_PATCH_REJECTED}: it would leave {bid} RED: {'; '.join(red)}. Write the value without it (the hands "
                "and the prop out of view, no readable text, no moving small object)"]
    lost = _must_show_dropped(cur, new, bid, bible) if bible.get("must_show") else []
    if lost:
        return [f"{_PATCH_REJECTED}: {MUST_SHOW_DROPPED} on {bid}: " + "; ".join(lost)
                + ". Keep the item's words in the merged value"]
    film[bid] = new
    return []


def _merge_records(project_dir: Path) -> Dict[str, Any]:
    try:
        st = json.loads((review_dir(project_dir) / MERGE_STATE).read_text(encoding="utf-8"))
        return st["beats"] if isinstance(st.get("beats"), dict) else {}
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return {}


def _merged_keys(project_dir: Path, beats: List[Dict[str, Any]]) -> set:
    """Patch keys of the merge groups this round already wrote (the beat still carries the merged value): the lens gate
    does not judge them again on the merged beat (a rerun of the gate in the same round)."""
    by_id = {b["beat_id"]: b for b in beats}
    out: set = set()
    for bid, rec in _merge_records(project_dir).items():
        acc = (rec or {}).get("accepted") if isinstance(rec, dict) else None
        if acc and bid in by_id and _carries(by_id[bid], acc.get("candidate") or {}):
            out.update(acc.get("keys") or [])
    return out


def _drop_merge_records(project_dir: Path, bids: Sequence[str]) -> None:
    recs = _merge_records(project_dir)
    for bid in bids:
        recs.pop(bid, None)
    P._write_json(review_dir(project_dir) / MERGE_STATE, {"beats": recs})


def _stale_merges(project_dir: Path, beats: List[Dict[str, Any]], answers: List[Dict[str, Any]], applied: set,
                  waivers: Optional[Dict[str, str]]) -> List[str]:
    """Codex r2 H4: beats whose merge record the lens gate trusted (_merged_keys skipped its patches) though the lens
    answers no longer form that group (a member waived or changed). The record is dropped and the answers validated
    again, so every patch the gate writes was judged."""
    by_id = {b["beat_id"]: b for b in beats}
    groups = {g["beat_id"]: sorted(_patch_key(lens, f) for _, lens, f in g["members"])
              for g in _merge_groups(answers, beats, waivers, applied)}
    return sorted(bid for bid, rec in _merge_records(project_dir).items()
                  if isinstance(rec, dict) and isinstance(rec.get("accepted"), dict) and bid in by_id
                  and _carries(by_id[bid], rec["accepted"].get("candidate") or {})
                  and groups.get(bid) != rec["accepted"].get("keys"))


def _resolve_merges(project_dir: Path, beats: List[Dict[str, Any]], bible: Dict[str, Any],
                    answers: List[Dict[str, Any]], applied: set, waivers: Optional[Dict[str, str]],
                    audio_mode: str, cinematic_cutaways: bool, ref: Optional[Dict[str, Dict[str, Any]]] = None
                    ) -> Dict[str, Any]:
    """{"tasks": merge tasks still to answer (the gate waits), "groups": resolved groups, "answers": a copy of the lens
    answers whose group findings carry no patch (the merge writes them)}. `ref` = the film the lens gate accepted
    (validate_review_answers "work")."""
    groups = _merge_groups(answers, beats, waivers, applied)
    by_id = {b["beat_id"]: b for b in beats}
    recs = _merge_records(project_dir)
    out: Dict[str, Any] = {"tasks": [], "groups": [], "answers": answers}
    if groups:
        s1 = waivers is not None
        patching = LENSES if s1 else PATCHING_LENSES
        rdir, adir = review_dir(project_dir), P.preprod_dir(project_dir) / "answers"
        adir.mkdir(parents=True, exist_ok=True)
        rdir.mkdir(parents=True, exist_ok=True)
        idx = {b["beat_id"]: i for i, b in enumerate(beats)}
        char_ids = {c["id"] for c in bible.get("characters") or []}
        gids = {id(f) for g in groups for _, _, f in g["members"]}
        base: Dict[str, Dict[str, Any]] = {}
        for lens, f in _merge_todo(answers, s1):   # the beat as every other lens patch of this review leaves it
            if id(f) not in gids and _merge_eligible(lens, f, patching, waivers, applied):
                bid = f["beat_id"]
                base[bid] = {**base.get(bid, beats[idx[bid]]),
                             **{k: _patch_value(k, v) for k, v in f["patch"].items()}}
        film = dict(ref or {})

        def keys_of(g: Dict[str, Any], labels: Sequence[str]) -> List[str]:
            return sorted({_patch_key(lens, f) for label, lens, f in g["members"] if label in labels})

        def fallback(g: Dict[str, Any]) -> Dict[str, Any]:
            for label, _, f in g["members"]:
                cand = {k: _patch_value(k, v) for k, v in f["patch"].items()}
                if not _merge_gate(g["beat_id"], cand, base, film, beats, bible, audio_mode, cinematic_cutaways):
                    return {"source": "fallback", "candidate": cand, "fixes": [label], "fixed_keys": keys_of(g, [label])}
            return {"source": "fallback", "candidate": {}, "fixes": [], "fixed_keys": []}   # nothing written, all open

        for g in groups:
            bid = g["beat_id"]
            keys = sorted(_patch_key(lens, f) for _, lens, f in g["members"])
            rec = recs.get(bid) if isinstance(recs.get(bid), dict) else {}
            acc = rec.get("accepted")
            if acc and acc.get("keys") == keys and _carries(by_id[bid], acc["candidate"]):
                g["resolved"] = acc   # written by an earlier run of this round: the same decision, never judged again
                g["reused"] = True
                film[bid] = by_id[bid]
                out["groups"].append(g)
                continue
            body = _merge_task_body(g, beats, bible)
            digest = hashlib.sha1(body.encode("utf-8")).hexdigest()[:10]
            task = rdir / f"review_merge_{bid}_task.md"
            ans = adir / _MERGE_ANSWER.format(bid=bid, digest=digest)
            full = body + f"\nAnswer file (write only this): {ans}\n"
            if rec.get("digest") != digest:
                rec = {"digest": digest, "rejects": 0}   # a new question: a late answer to the old one lands elsewhere
                recs[bid] = rec
            try:
                head = task.read_text(encoding="utf-8").split(_FEEDBACK_MARK)[0].rstrip("\n") + "\n"
            except OSError:
                head = None
            if head != full:
                task.write_text(full, encoding="utf-8")
            res: Optional[Dict[str, Any]] = None
            if rec.get("rejects", 0) >= MERGE_MAX_REJECTS:
                res = fallback(g)
            elif ans.is_file():
                data, err = P._load_answer(ans)
                errs = [err] if err else _merge_answer_errors(data, g, by_id[bid], char_ids)
                cand: Dict[str, Any] = {}
                if not errs:
                    for label, _, f in g["members"]:
                        if label in data["fixes"]:
                            cand.update({k: _patch_value(k, v) for k, v in f["patch"].items() if k not in g["fields"]})
                    cand.update({k: _patch_value(k, v) for k, v in data["values"].items()})
                    errs = _merge_gate(bid, cand, base, film, beats, bible, audio_mode, cinematic_cutaways)
                if errs:
                    rec["rejects"] = n = int(rec.get("rejects", 0)) + 1
                    kept = ans.with_name(f"{ans.stem}.rejected{n}.json")
                    ans.replace(kept)
                    _task_feedback(task, errs + [f"your previous answer is kept at {kept}: start from it and fix only "
                                                 "the errors named above"])
                    if n >= MERGE_MAX_REJECTS:
                        res = fallback(g)
                    else:
                        out["tasks"].append({"task": str(task), "answer": str(ans), "rejected": errs,
                                             "previous": str(kept)})
                else:
                    _task_feedback(task, [])
                    res = {"source": "merge", "candidate": cand, "fixes": sorted(set(data["fixes"])),
                           "fixed_keys": keys_of(g, data["fixes"]), "answer": ans.name}
            else:
                out["tasks"].append({"task": str(task), "answer": str(ans)})
            if res is not None:
                res.update(keys=keys, fields=g["fields"])
                g["resolved"] = res
                out["groups"].append(g)
        P._write_json(rdir / MERGE_STATE, {"beats": recs})
    if out["tasks"] or not groups:
        return out
    copies = copy.deepcopy(answers)
    for ai, ans_ in enumerate(answers):
        for fi, f in enumerate(ans_.get("findings") or []):
            if id(f) in gids:
                copies[ai]["findings"][fi]["patch"] = None   # the merge writes these
    out["answers"] = copies
    return out


def _apply_merges(project_dir: Path, beats: List[Dict[str, Any]], answers: List[Dict[str, Any]], merge: Dict[str, Any],
                  rows: List[Dict[str, Any]], pre_lens: Dict[str, Dict[str, Any]], s1: bool) -> None:
    """Write each resolved merge into its beat and set its findings' rows: listed -> fixed with the merged patch (the
    harvest replays it, the restage keeps it); unlisted -> open (WARN: noted). Then an S1 row closed on a merged beat
    counts only while the beat still carries its patch. The record makes a rerun the same decision."""
    if not merge.get("groups"):
        return
    by_id = {b["beat_id"]: b for b in beats}
    order = _merge_todo([{**a, "findings": [dict(f, _pos=(ai, fi)) for fi, f in enumerate(a.get("findings") or [])]}
                         for ai, a in enumerate(answers)], s1)
    assert len(order) == len(rows), "merge rows out of step with the lens answers"
    row_at = {f["_pos"]: rows[n] for n, (_, f) in enumerate(order)}
    loc = {id(f): (ai, fi) for ai, ans in enumerate(answers) for fi, f in enumerate(ans.get("findings") or [])}
    st_path = review_dir(project_dir) / MERGE_STATE
    st = json.loads(st_path.read_text(encoding="utf-8"))
    for g in merge["groups"]:
        bid, res = g["beat_id"], g["resolved"]
        beat = by_id[bid]
        if "no_change" not in res:
            res["no_change"] = all(pre_lens[bid].get(k) == v for k, v in res["candidate"].items())
        for k, v in res["candidate"].items():
            # verifier (M8 follow-up): only a group an earlier run of this round wrote may keep a grown cast (the
            # speaker auto-fix); a first write always writes the merged value, a narrower cast included
            if beat.get(k) != v and not (g.get("reused") and k == "characters_present" and _carries(beat, {k: v})):
                beat[k] = copy.deepcopy(v)
        where = (f"same-field merge on {', '.join(g['fields'])} "
                 f"({res.get('answer') or 'capped: the first patch that passes the gate'})")
        mine = set()
        for label, lens, f in g["members"]:
            row = row_at[loc[id(f)]]
            mine.add(id(row))
            row["patch"] = f["patch"]
            if _patch_key(lens, f) in res["fixed_keys"]:
                row.update(status="fixed", patch=dict(res["candidate"]), no_change=res["no_change"],
                           note=f"{where}: fixes this finding")
            else:
                row.pop("no_change", None)
                row.update(status="noted" if row["severity"] == "WARN" else "open",
                           note=f"{where} did not list this finding: its patch is not written")
        st["beats"].setdefault(bid, {})["accepted"] = res
        if s1:   # Codex r2 H6: any other row closed on this beat (an earlier review, a matched refused patch)
            for row in rows:
                if (id(row) not in mine and row.get("beat_id") == bid and row.get("status") == "fixed"
                        and row.get("patch") and not _patch_in_beat(row, beat)):
                    row.pop("no_change", None)
                    row.update(status="noted" if row["severity"] == "WARN" else "open", note=_LOST_NOTE)
    P._write_json(st_path, st)


# ------------------------------------------------------------------------------------------------ gate
def _checks_version(bible: Dict[str, Any]) -> str:
    try:
        from muse_studio.core import blocking as _blk
    except ImportError:  # pragma: no cover - legacy flat import path
        from core import blocking as _blk
    changed = (s1_enabled(bible) or _addr.enabled(bible) or _blk.edge_enabled(bible) or _stale.enabled(bible)
               or _sfguard.enabled(bible) or _a1.enabled(bible) or _g1.enabled(bible) or _mio.enabled(bible)
               or _cv.enabled(bible))
    wr = bible.get("world_rules") if isinstance(bible, dict) and isinstance(bible.get("world_rules"), dict) else {}
    version = CHECKS_VERSION_S1 if changed else CHECKS_VERSION
    if wr.get("gap_g7_v1") is True:
        version += "+gap-g7/1"
    if wr.get("scene_drama_contract_v1") is True:
        version += "+scene-drama/1"
    if (
        wr.get("model_first_preprod_v1") is True
        or wr.get("sequence_continuity_v1") is True
        or wr.get("cinema_staging_v2") is True
    ):
        version += "+p1-causality/1"
    return version


def _stale_rows(project_dir: Path, bible: Dict[str, Any], beats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """D33 (world_rules.stale_lock_v1): a beat locked by a still / take that keeps staging its source no longer says."""
    if not _stale.enabled(bible) or not _dw.enabled(bible):
        return []
    return [_finding(_stale.CODE, "HARD", r["beat_id"], _stale.message(r)) for r in _stale.locked(project_dir, bible, beats)]


def _set_fact_rows(bible: Dict[str, Any]) -> List[Dict[str, Any]]:
    """world_rules.set_facts_guard_v1: one HARD finding per location fact that names a character (``fact_ref`` tells
    the findings of one bible apart)."""
    if not _sfguard.enabled(bible):
        return []
    return [{**_finding(_sfguard.CODE, "HARD", None, _sfguard.message(r)), "fact_ref": _sfguard.ref(r)}
            for r in _sfguard.offending(bible)]


def _story_rows(bible: Dict[str, Any], beats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """world_rules.a1_fields_v1: HARD story-state findings (``fact_ref`` = the scene id, or character.fact)."""
    if not _a1.enabled(bible):
        return []
    return [{**_finding(r["class"], "HARD", r["beat_id"], r["text"]), "fact_ref": r["ref"]}
            for r in _a1.review_rows(beats)]


def _g1_rows(bible: Dict[str, Any], beats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """world_rules.gap_g1_v1: motif / blow / vehicle-animal / weather findings (``fact_ref`` tells rows of one class apart);
    BODY_ACTION_MULTI_BLOW and the vehicle / animal ledger findings are HARD (on-screen defects), the rest WARN."""
    return [{**_finding(r["class"], r["severity"], r["beat_id"], r["text"]), "fact_ref": r["ref"]}
            for r in _g1.review_rows(beats, bible)]


def _cv_rows(bible: Dict[str, Any], beats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """world_rules.coverage_variety_v1: setup-repetition numbers per scene (WARN; the director model decides the fix)."""
    return [{**_finding(r["class"], r["severity"], r["beat_id"], r["text"]), "fact_ref": r["ref"]}
            for r in _cv.review_rows(beats, bible)]


def _scc_rows(bible: Dict[str, Any], manifest: Any) -> List[Dict[str, Any]]:
    """world_rules.still_continuity_v1 (ship2 WP-C): compiled shot cards that contradict themselves (a mark's side vs
    the opening's side; a marked / named person not in in_frame and the reverse). WARN; the director model decides."""
    if not isinstance(manifest, dict):
        return []
    return [{**_finding(r["class"], r["severity"], r["beat_id"], r["text"], r["shot_id"]), "fact_ref": r["ref"]}
            for r in _sc.card_conflicts(manifest, bible)]


def _mio_rows(bible: Dict[str, Any], beats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """world_rules.muse_io_v1: content-budget numbers per shot type (WARN; the director model decides the fix)."""
    return [{**_finding(r["class"], r["severity"], r["beat_id"], r["text"]), "fact_ref": r["ref"]}
            for r in _mio.review_rows(beats, bible)]


SEGMENT_SPEAKER_MERGE = "SEGMENT_SPEAKER_MERGE"


def _segment_rows(project_dir: Path, bible: Dict[str, Any], beats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """WP-MF2 (world_rules.mf_pipeline_v2): one HARD finding (S1, never waivable) per project segment that merges two
    speaker turns (P.speaker_turn_merges against the source re-segmented by the current code)."""
    if not P.mf2_enabled(bible):
        return []
    pdir = P.preprod_dir(Path(project_dir))
    try:
        man = P._read_json(P._manifest_path(project_dir))
        if not isinstance(man, dict) or not isinstance(man.get("source_path"), str) or not man["source_path"].strip():
            raise ValueError("source_path missing or invalid")
        src = Path(man["source_path"])
        full = pdir / "segments_full.json"
        selected = P._read_json(pdir / "segments.json")
        project_segments = P._read_json(full) if full.is_file() else selected
        for rows in (selected, project_segments):
            if not isinstance(rows, list) or any(
                not isinstance(s, dict) or not isinstance(s.get("id"), str) or not s["id"]
                or not isinstance(s.get("cues"), list) or not isinstance(s.get("text"), str) for s in rows
            ):
                raise ValueError("invalid segment rows")
        selected_ids = {s["id"] for s in selected}
        project_segments = [s for s in project_segments if s["id"] in selected_ids]
        if src.suffix.lower() != ".srt":
            return []
        fresh, _ = P.segment_srt(src, mf2=True)  # flag-gated above: same segmenter as an MF2 prepare
        if not fresh:
            raise ValueError("source has no usable segments")
    except (OSError, ValueError):
        return [_finding("SEGMENT_SOURCE_UNREADABLE", "HARD", None,
                         "source, preprod manifest or segments cannot be read: restore them and re-run "
                         "`preprod prepare`; speaker turns inside segments not checked")]
    beat_of = {sid: b.get("beat_id") for b in beats for sid in b.get("segment_ids") or []}
    out = []
    for m in P.speaker_turn_merges(project_segments, fresh):
        out.append(_finding(SEGMENT_SPEAKER_MERGE, "HARD", beat_of.get(m["segment_id"]), (
            f"segment {m['segment_id']} \"{m['text']}\" holds a second speaker turn \"{m['turn_text']}\" (cue "
            f"{m['cue']}{', an overlapping caption' if m['overlap'] else ''}): the segments are stale (an older "
            "segmenter merged them). Re-run `preprod prepare` (and condense / the waves); no beat patch can split a "
            "segment")))
    return out


def _summary(findings: List[Dict[str, Any]], s1: bool) -> Dict[str, Any]:
    classes: Dict[str, int] = {}
    for f in findings:
        if f["severity"] == "HARD":
            classes[f["class"]] = classes.get(f["class"], 0) + 1
    return {"total": len(findings),
            "hard": sum(1 for f in findings if f["severity"] == "HARD"),
            "hard_open": len(hard_open(findings)),
            "hard_fixed": sum(1 for f in findings if f["severity"] == "HARD" and f.get("status") == "fixed"),
            "warn": sum(1 for f in findings if f["severity"] == "WARN"),
            "hard_by_class": classes,
            **(_lens_summary(findings) if s1 else {})}


def _lens_summary(findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    lens: Dict[str, Dict[str, int]] = {}
    for f in findings:
        if f.get("source") in LENSES:
            row = lens.setdefault(f["source"], {"HARD": 0, "WARN": 0, "hard_open": 0})
            row[f["severity"]] = row.get(f["severity"], 0) + 1
            row["hard_open"] += len(hard_open([f]))
    return {"lens": lens, "hard_waived": sum(1 for f in findings if f.get("status") == "waived")}


def review_gate(project_dir: Path, audio_mode: str = "native_drama", cinematic_cutaways: bool = False,
                code_only: bool = False) -> Tuple[int, Dict[str, Any]]:
    """Run the gate. Exit: 0 clear, 2 lens answers missing, 3 rejected, 6 HARD findings still open."""
    t_all = time.perf_counter()
    project_dir = Path(project_dir).resolve()
    beats_path = project_dir / "beats.json"
    bible_path = project_dir / "story_bible.json"
    beats = _read_review_beats(beats_path)
    bible = P._read_json(bible_path)
    manifest = P._read_json(project_dir / "shots_manifest.json")
    report: Dict[str, Any] = {"schema_version": P.SCHEMA_VERSION, "checks_version": CHECKS_VERSION,
                              "project_dir": str(project_dir), "reviewed_at": P._now_iso(), "code_only": code_only}
    phases: Dict[str, float] = {}
    report["phases_s"] = phases
    prior_block = bool(keyframes_block(project_dir))
    s1 = s1_enabled(bible)
    waivers: Optional[Dict[str, str]] = None
    if s1:
        waivers, problem = _load_waivers(project_dir)
        if problem:
            report["waivers_problem"] = problem
    report["checks_version"] = _checks_version(bible)
    carried = _open_lens_findings(project_dir, waivers)
    state_path = review_dir(project_dir) / "review_state.json"
    try:   # D30 + R3-C02 + R4-C01: views/answers belong to beats, bible, AND compiled shots_manifest; corrupt state invalidates all chapters
        _cur_msha_gate = _file_sha256_safe(project_dir / "shots_manifest.json")
        stale_now = _stale_chapters(P._read_json(state_path), beats, bible, manifest_sha=_cur_msha_gate) if state_path.is_file() else []
    except (OSError, ValueError):
        stale_now = list(_chapter_keys(beats)) if state_path.is_file() else []
    prior_report: Dict[str, Any] = {}
    try:
        _pr = P._read_json(project_dir / REPORT_FILE)
        if isinstance(_pr, dict):
            prior_report = _pr
    except (OSError, ValueError, AttributeError):
        prior_report = {}
    has_lens_state, unanswered_lens, _ = _pending_lens_tasks(project_dir)
    cur_hashes_start = _collect_reviewed_hashes(project_dir)
    _pr_h = prior_report.get("reviewed_hashes") if isinstance(prior_report.get("reviewed_hashes"), dict) else {}
    prior_verified_fresh = (
        prior_report.get("lenses_verified") is True
        and all(
            _pr_h.get(k) == cur_hashes_start.get(k)
            for k in ("beats_sha256", "bible_sha256", "manifest_sha256")
            if _pr_h.get(k) or cur_hashes_start.get(k)
        )
    )
    prior_pending = bool(
        (prior_report.get("lens_pending") and (unanswered_lens > 0 or not prior_report.get("prepared_only")))
        or (has_lens_state and unanswered_lens > 0 and not prior_verified_fresh)
    )
    if stale_now:
        prep = review_prepare(project_dir)   # fresh views and tasks; the stale answers are set aside
        report["stale_lens"] = {"chapters": prep["stale"], "set_aside": prep["moved"]}
        report["lens_pending"] = prior_pending = True   # a changed chapter has no lens verdict until it is re-asked
        chapter_of = {b["beat_id"]: str(b.get("chapter_id")) for b in beats}
        carried = [f for f in carried if chapter_of.get(f.get("beat_id")) not in set(prep["stale"])]   # no cached verdict

    def save(code: int) -> Tuple[int, Dict[str, Any]]:
        phases["review_total"] = round(time.perf_counter() - t_all, 3)
        report["exit_code"] = code
        if prior_block:   # a rerun that stops early (lens answers missing / rejected) does not lift an earlier block
            report.setdefault("keyframes_blocked", True)
        if prior_pending and code in (EXIT_REVIEW_WAITING, EXIT_REVIEW_REJECTED):
            report["lens_pending"] = True
        if carried:
            report.setdefault("findings", carried)   # an early stop keeps the open lens findings on record
        P._write_json(project_dir / REPORT_FILE, report)
        _write_md(project_dir / "PREPROD_REVIEW.md", report)
        return code, report

    t = time.perf_counter()
    first = (code_checks(beats, bible, manifest, _unsure_segments(project_dir)) + _stale_rows(project_dir, bible, beats)
             + _segment_rows(project_dir, bible, beats) + _set_fact_rows(bible) + _story_rows(bible, beats)
             + _g1_rows(bible, beats) + _mio_rows(bible, beats) + _cv_rows(bible, beats) + _scc_rows(bible, manifest)
             + _runtime_rows(project_dir, bible, manifest))
    phases["code_checks_1"] = round(time.perf_counter() - t, 3)
    lens_rows: List[Dict[str, Any]] = []
    if not code_only:
        if not (review_dir(project_dir) / "review_state.json").is_file():
            review_prepare(project_dir)
        val = validate_review_answers(project_dir, beats, bible, audio_mode, cinematic_cutaways)
        if P.patch_per_beat_enabled(bible) and not (val["missing"] or val["rejected"]):
            stale = _stale_merges(project_dir, beats, val["ok"], _load_applied(project_dir), waivers)
            if stale:   # R5 (Codex r2 H4): the gate skipped patches on a merge record that no longer holds
                _drop_merge_records(project_dir, stale)
                val = validate_review_answers(project_dir, beats, bible, audio_mode, cinematic_cutaways)
        report["lens_answers"] = {"ok": len(val["ok"]), "missing": val["missing"], "rejected": val["rejected"]}
        if val["missing"] or val["rejected"]:
            # G10: an incomplete or rejected lens review ALWAYS blocks keyframes regardless of review_s1_v1
            report["keyframes_blocked"] = True
            report["lens_pending"] = True
            report["lenses_verified"] = False
        if s1 and (val["missing"] or val["rejected"]):   # the answers that did arrive already block
            carried = _merge_lens_rows(
                carried, _lens_rows_unapplied(val["ok"], beats, _load_applied(project_dir), waivers))
            carried += [{**f, "status": "open"} for f in first if f["severity"] == "HARD"]   # not re-checked yet
            if val["rejected"]:
                carried.append({**_finding("LENS_ANSWER_UNREADABLE", "HARD", None,
                                           f"lens answers rejected: {', '.join(sorted(val['rejected'])[:6])}",
                                           lens="report"), "status": "open"})
            report["keyframes_blocked"] = True   # an incomplete review never lets keyframes start
            report["summary"] = _summary(carried, s1)   # without it the report would read as HARD 0
        if val["missing"] and not val["rejected"]:
            return save(EXIT_REVIEW_WAITING)
        if val["rejected"] or val["missing"]:
            return save(EXIT_REVIEW_REJECTED)
        applied = _load_applied(project_dir)
        merge = (_resolve_merges(project_dir, beats, bible, val["ok"], applied, waivers, audio_mode, cinematic_cutaways,
                                 val.get("work")) if P.patch_per_beat_enabled(bible) else None)   # R5: same-field lens collisions
        if merge and merge["tasks"]:   # nothing is written until every merge is answered and passes the gate
            report["merge"] = {"tasks": merge["tasks"]}
            report["keyframes_blocked"] = report["lens_pending"] = True
            if s1:
                carried = _merge_lens_rows(carried, _lens_rows_unapplied(val["ok"], beats, applied, waivers))
                report["summary"] = _summary(carried, s1)
            return save(EXIT_REVIEW_WAITING)
        pre_lens = {b["beat_id"]: copy.deepcopy(b) for b in beats}
        authored = manifest.get("authoring_mode") == "model_first_contracts_v1"
        if authored:
            # beats.json is a generated mirror. Keep suggestions in the report,
            # and require changes to the authored source for open HARD findings.
            lens_rows = _lens_rows_unapplied(val["ok"], beats, set(), waivers or {})
            for row in lens_rows:
                if row.get("patch") and row["status"] in {"open", "noted"}:
                    row["note"] = "Suggested edit to authored_shots.json. Recompile after changes."
        else:
            lens_rows = _apply_patches(beats, merge["answers"] if merge else val["ok"], applied, waivers)
        if merge and not authored:
            _apply_merges(project_dir, beats, val["ok"], merge, lens_rows, pre_lens, s1)
        lens_changed = {b["beat_id"] for b in beats if b["beat_id"] in pre_lens and any(
            b.get(k) != pre_lens[b["beat_id"]].get(k) for k in P.RESTAGE_FIELDS)}   # = preprod_director.changed_beat_ids
    else:
        lens_changed = set()
        lens_rows = carried
        if s1:   # a code-only run must not report HARD 0 over lens answers that are on disk
            lens_rows = _merge_lens_rows(carried, _s1_rows_on_disk(project_dir, beats, bible, waivers,
                                                                             audio_mode, cinematic_cutaways))

    # deterministic auto-fixes (one round): a speaker must be on screen
    auto: List[Dict[str, Any]] = []
    chars = {c.get("name"): c["id"] for c in bible.get("characters") or []}
    by_id = {b["beat_id"]: b for b in beats}
    for f in first:
        if f["class"] == "SPEAKER_NOT_PRESENT":
            b = by_id[f["beat_id"]]
            cid = chars.get(b.get("speaker"))
            if cid and cid not in b["characters_present"]:
                b["characters_present"] = list(b["characters_present"]) + [cid]
                auto.append({"beat_id": b["beat_id"], "fix": f"added {cid} to characters_present"})

    pm = P._manifest_path(project_dir)
    ours = (P._read_json(pm).get("written") or {}).get("beats.json") if pm.is_file() else None
    lead_edited = bool(ours) and ours != P._sha256(beats_path)   # D8: the manifest may be older than the lead's edit
    changed = bool(auto) or any(r.get("status") == "fixed" and not r.get("no_change") for r in lens_rows) or (
        lead_edited and not code_only)
    if changed and manifest.get("authoring_mode") == "model_first_contracts_v1":
        # A screenplay recompile would replace the authored prompts and camera contracts.
        report.update(keyframes_blocked=True, lenses_verified=False,
                      reason="Update authored_shots.json and re-run compile-contracts before reviewing changes.",
                      proposed_fixes=lens_rows, proposed_auto_fixes=auto)
        return save(EXIT_REVIEW_REJECTED)
    final_manifest = manifest
    ratings = {s["shot_id"]: s.get("generability") or {} for s in manifest.get("shots") or []}
    restage_log: List[Dict[str, Any]] = []
    if changed:
        P._write_json(beats_path, beats)
    if not code_only:   # recorded only once the patched beats are on disk: a failed save re-applies them
        P._write_json(review_dir(project_dir) / APPLIED_FILE, {"applied": sorted(applied)})
    if changed:
        t = time.perf_counter()
        _, _, final_manifest = ScreenplayCompiler.compile_project_dir(
            project_dir, story_bible_path=bible_path, beats_path=beats_path, audio_mode=audio_mode,
            strict_bible=True, cinematic_cutaways=cinematic_cutaways)
        ratings = P.rate_manifest(final_manifest, bible)
        held = [r for r in lens_rows if s1 and r.get("status") == "fixed" and r.get("patch")
                and _patch_in_beat(r, by_id[r["beat_id"]])]
        # WP P: beats an accepted director / lens patch wrote stay as the model wrote them (B012)
        # plus every beat that still carries a lens patch of an earlier review (harvested, but no finish ran since)
        patched = _model_patched(project_dir, bible, lens_changed | {
            r["beat_id"] for r in lens_rows if r.get("status") == "fixed" and r.get("patch")
            # a patch this review found already equal to the beat wrote nothing: it protects nothing (Codex r3 M5);
            # one an earlier review applied is still the model's text (Codex r2 H1)
            and not (r.get("no_change") and "earlier review" not in str(r.get("note") or ""))
            and set(r["patch"]) & set(P.RESTAGE_FIELDS)
            and r.get("beat_id") in by_id and _patch_in_beat(r, by_id[r["beat_id"]])})
        for _ in range(0 if lead_edited else 2):   # a restage would rewrite beats the lead edited
            if not any(r["level"] == "RED" for r in ratings.values()):
                break
            ch = P.restage_red(beats, final_manifest, ratings, bible, cinematic_cutaways, patched=patched,
                               **({"frozen": _dw.frozen_beat_ids(project_dir, beats)} if _stale.enabled(bible) else {}))
            if not ch:
                break
            restage_log.extend(ch)
            P._write_json(beats_path, beats)
            _, _, final_manifest = ScreenplayCompiler.compile_project_dir(
                project_dir, story_bible_path=bible_path, beats_path=beats_path, audio_mode=audio_mode,
                strict_bible=True, cinematic_cutaways=cinematic_cutaways)
            ratings = P.rate_manifest(final_manifest, bible)
        if held and _reopen_restaged(held, by_id, applied):
            P._write_json(review_dir(project_dir) / APPLIED_FILE, {"applied": sorted(applied)})
        for s in final_manifest["shots"]:
            s["generability"] = ratings[s["shot_id"]]
        final_manifest["generability_summary"] = P._count_levels(ratings)
        text = json.dumps(final_manifest, indent=2, ensure_ascii=False)
        with film_ledger_lock(project_dir):
            (project_dir / "shots_manifest.json").write_text(text, encoding="utf-8")
        if pm.is_file() and not lead_edited:   # a lead's beats.json stays protected from the next finish
            man = P._read_json(pm)
            man.setdefault("written", {})["beats.json"] = P._sha256(beats_path)
            P._write_json(pm, man)
        _refresh_state_hashes(project_dir, bible)
        # M05: keep preprod/review/<ch>_view.md synchronized with patched beats/manifest on disk
        rdir_sync = review_dir(project_dir)
        if rdir_sync.is_dir():
            post_cc = code_checks(beats, bible, final_manifest, _unsure_segments(project_dir))
            seen_chs: List[str] = []
            for _b_sync in beats:
                _cid = str(_b_sync.get("chapter_id") or "")
                if _cid and _cid not in seen_chs:
                    seen_chs.append(_cid)
            for _cid in seen_chs:
                (rdir_sync / f"{_cid}_view.md").write_text(
                    _chapter_view(_cid, beats, bible, final_manifest, post_cc), encoding="utf-8"
                )
        phases["fix_round"] = round(time.perf_counter() - t, 3)

    t = time.perf_counter()
    final = (code_checks(beats, bible, final_manifest, _unsure_segments(project_dir)) + _stale_rows(project_dir, bible, beats)
             + _segment_rows(project_dir, bible, beats) + _set_fact_rows(bible) + _story_rows(bible, beats)
             + _g1_rows(bible, beats) + _mio_rows(bible, beats) + _cv_rows(bible, beats)
             + _scc_rows(bible, final_manifest) + _runtime_rows(project_dir, bible, final_manifest))
    phases["code_checks_2"] = round(time.perf_counter() - t, 3)
    def key_of(f: Dict[str, Any]) -> Tuple[Any, ...]:
        # severity is part of the identity: a WARN that turns HARD in the fix round is a new open problem
        return (f["class"], f["severity"], f.get("beat_id"), f.get("shot_id"), f.get("fact_ref"))

    still = {key_of(f) for f in final}
    findings: List[Dict[str, Any]] = []
    for f in first:
        f = dict(f)
        f["status"] = "open" if key_of(f) in still else "fixed"
        if f["severity"] == "WARN" and f["status"] == "open":
            f["status"] = "noted"
        findings.append(f)
    first_keys = {key_of(f) for f in first}
    for f in final:  # problems the fix round introduced
        if key_of(f) not in first_keys:
            g = dict(f)
            g["status"] = "open" if g["severity"] == "HARD" else "noted"
            g["note"] = "introduced by the fix round"
            findings.append(g)
    findings.extend(lens_rows)
    t = time.perf_counter()
    mf_on = (bible.get("world_rules") or {}).get(MODEL_FIRST_FLAG) is True
    for f in story_fact_findings(project_dir, blocking=mf_on):   # WP-N: on the manifest as it is after the fix round
        findings.append({**f, "status": "open" if f["severity"] == "HARD" else "noted"})
    phases["story_facts"] = round(time.perf_counter() - t, 3)
    opened = hard_open(findings)
    report.update({
        "findings": findings,
        "summary": _summary(findings, s1),
        "shot_budget": _shot_budget(project_dir, final_manifest),
        "auto_fixes": auto, "restaged": restage_log,
        "levels_final": P._count_levels(ratings) if ratings else {},
        "keyframes_blocked": bool(opened) or (code_only and prior_pending),
    })
    if not code_only:
        _archive_verify_trail(project_dir)
    cur_hashes = _collect_reviewed_hashes(project_dir)
    if not code_only:
        report["full_review_hashes"] = cur_hashes
    if not code_only and not opened:
        report["lenses_verified"] = True
        report["reviewed_hashes"] = cur_hashes
    elif code_only and not opened and not prior_pending:
        # Preserve an existing verified full-review stamp only if all hashes (including answers) still match disk
        prev_rep = prior_report
        prev_h = prev_rep.get("reviewed_hashes") if isinstance(prev_rep.get("reviewed_hashes"), dict) else {}
        verify_trail = (
            prev_rep.get("lenses_verified") is True
            and isinstance(prev_rep.get("verify"), dict)
            and any(k in prev_h for k in ("verify_state_sha256", "verify_answers_sha256"))
            and all(prev_h.get(k) == v for k, v in cur_hashes.items())
        )
        if verify_trail:
            # R9-M01: a code-only run after a valid narrow verify keeps the verify block, its rows and its hashes, so the
            # PASS survives and the verify trail stays checkable
            carried_keys = {
                row_key(r) for r in prev_rep.get("findings") or []
                if isinstance(r, dict) and r.get("source") in LENSES and (r.get("verify_new") or r.get("verified") or r.get("verify_closed"))
            }
            findings[:] = [f for f in findings if not (isinstance(f, dict) and f.get("source") in LENSES and row_key(f) in carried_keys)]
            findings.extend(
                copy.deepcopy(r) for r in prev_rep.get("findings") or []
                if isinstance(r, dict) and r.get("source") in LENSES and row_key(r) in carried_keys
            )
            opened = hard_open(findings)
            report["summary"] = _summary(findings, s1)
            report["keyframes_blocked"] = bool(opened)
            report["verify"] = copy.deepcopy(prev_rep["verify"])
            report["reviewed_hashes"] = prev_h
            if isinstance(prev_rep.get("full_review_hashes"), dict):
                report["full_review_hashes"] = copy.deepcopy(prev_rep["full_review_hashes"])
            if not opened:
                report["lenses_verified"] = True
        elif prev_rep.get("lenses_verified") is True and prev_h == cur_hashes:
            report["lenses_verified"] = True
            report["reviewed_hashes"] = cur_hashes
            if isinstance(prev_rep.get("full_review_hashes"), dict):
                report["full_review_hashes"] = copy.deepcopy(prev_rep["full_review_hashes"])
        elif (
            prev_rep.get("lenses_verified") is True
            and prev_h
            and all(prev_h.get(k) == cur_hashes.get(k) for k in ("beats_sha256", "bible_sha256", "manifest_sha256"))
        ):
            # Film inputs unchanged while answers were cleaned up: keep prior reviewed_hashes intact so keyframes_block
            # still sees missing answers and blocks, while code_only waiver checks can inspect findings.
            report["reviewed_hashes"] = prev_h
    if code_only and prior_pending:   # a code-only run never answers the lens question the stale chapters left open
        report["lens_pending"] = True
    return save(EXIT_REVIEW_OPEN if opened else EXIT_REVIEW_WAITING if code_only and prior_pending else 0)


def _shot_budget(project_dir: Path, manifest: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """WP1 item 4: the preprod target (if any) against the shots now in the manifest. Advisory, never blocks."""
    pm = P._manifest_path(project_dir)
    try:
        target = P._read_json(pm).get("target_minutes") if pm.is_file() else None
    except (OSError, ValueError):
        return None
    shots = (manifest or {}).get("shots")
    return P.shot_budget(target, len(shots) if isinstance(shots, list) else None)


def _write_md(path: Path, report: Dict[str, Any]) -> None:
    s = report.get("summary") or {}
    lines = ["# Pre-production review", "",
             f"- exit: {report.get('exit_code')}  keyframes blocked: {report.get('keyframes_blocked', 'n/a')}",
             f"- HARD {s.get('hard', 0)} (open {s.get('hard_open', 0)}, fixed {s.get('hard_fixed', 0)}); "
             f"WARN {s.get('warn', 0)}"]
    for name, n in sorted((s.get("lens") or {}).items()):
        lines.append(f"- lens {name}: HARD {n['HARD']} (open {n['hard_open']}), WARN {n['WARN']}")
    if report.get("waivers_problem"):
        lines.append(f"- {report['waivers_problem']}")
    if report.get("shot_budget"):
        lines.append(f"- {P.shot_budget_line(report['shot_budget'])}")
    if report.get("stale_lens"):
        sl = report["stale_lens"]
        lines.append(f"- stale lens answers set aside (beats or bible changed since they were asked) for chapters "
                     f"{', '.join(sl['chapters'])}: {len(sl['set_aside'])} file(s) moved to preprod/answers/{STALE_DIR}; "
                     "the lens tasks were rewritten, re-run them")
    if report.get("lens_answers"):
        la = report["lens_answers"]
        lines.append(f"- lens answers ok {la['ok']}, missing {len(la['missing'])}, rejected {len(la['rejected'])}")
        for name in la["missing"][:20]:
            lines.append(f"  - missing: {name}")
        for name, errs in list(la["rejected"].items())[:20]:
            lines.append(f"  - rejected {name}: {errs[0]}")
    for sev in ("HARD", "WARN"):
        rows = [f for f in report.get("findings") or [] if f["severity"] == sev]
        if rows:
            lines += ["", f"## {sev}", ""]
            for f in rows:
                extra = f" (waived: {f['waiver_reason']})" if f.get("waiver_reason") else (
                    f" (waiver key {f['key']})" if f.get("key") and f.get("status") == "open" else "")
                lines.append(f"- {f.get('beat_id') or '-'} {f['class']} [{f['source']}/{f.get('status')}]: "
                             f"{f['finding']}{extra}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ------------------------------------------------------------------------------------------------ verify pass
# WP P round 4b: the review of the last director round applies lens patches that no lens ever sees again (the cap
# leaves no round). ONE lens-only pass re-reviews just those beats, one task per lens (one wave). It applies nothing:
# it may only close a listed open finding (explicitly, with a reason) or report findings on the beats it re-reviews.
VERIFY_MAX_REJECTS = 2
VERIFY_MAX_FINDINGS = 12
_VERIFY_CLOSED_NOTE = "closed by the verify pass r{rnd:02d}: {why}"
_VERIFY_NEW_NOTE = "found by the verify pass r{rnd:02d}"


def row_key(f: Mapping[str, Any]) -> str:
    """= preprod_director.finding_key for a lens row (source|class|beat_id|shot_id)."""
    return "|".join(str(f.get(k) or "-") for k in ("source", "class", "beat_id", "shot_id"))


def _verify_paths(project_dir: Path, rnd: int, lens: Optional[str] = None, digest: str = "") -> Dict[str, Path]:
    """The answer file name carries the view digest: an answer written for an earlier view (a late agent) lands on
    another name and is never read for this one."""
    rdir, adir = review_dir(project_dir), P.preprod_dir(project_dir) / "answers"
    out = {"state": rdir / f"verify_r{rnd:02d}_state.json", "view": rdir / f"verify_r{rnd:02d}_view.md"}
    if lens:
        tag = f".{digest[:8]}" if digest else ""
        out.update(task=rdir / f"verify_r{rnd:02d}_{lens}_task.md",
                   answer=adir / f"verify_r{rnd:02d}_{lens}{tag}.json")
    return out


def _listed(rows: Sequence[Mapping[str, Any]]) -> List[Tuple[str, Dict[str, Any]]]:
    """(task key, row) per listed row. Two rows with one row_key get `#2`, `#3`...: one closure closes one row."""
    seen: Dict[str, int] = {}
    out = []
    for f in rows:
        k = row_key(f)
        seen[k] = seen.get(k, 0) + 1
        out.append((k if seen[k] == 1 else f"{k}#{seen[k]}", f))
    return out


def verify_beats(project_dir: Path, rnd: int) -> List[str]:
    """The beats the review of round `rnd` wrote after the lenses saw them: its harvested lens patches
    (lens_patch_rNN.json) and its restage. In film order."""
    project_dir = Path(project_dir)
    ids: set = set()
    lp = P.preprod_dir(project_dir) / "answers" / f"lens_patch_r{rnd:02d}.json"
    if lp.is_file():
        ids |= {str(op["beat_id"]) for op in P._read_json(lp).get("ops") or []
                if isinstance(op, dict) and op.get("beat_id")}
    rp = project_dir / REPORT_FILE
    if rp.is_file():
        ids |= {str(r["beat_id"]) for r in P._read_json(rp).get("restaged") or []
                if isinstance(r, dict) and r.get("beat_id")}
    order = [str(b.get("beat_id")) for b in _read_review_beats(project_dir / "beats.json")]
    return [b for b in order if b in ids]


def _verify_rows(report: Mapping[str, Any], lens: str, ids: Sequence[str], rnd: int) -> List[Dict[str, Any]]:
    """The rows the verify pass of round `rnd` is asked about: this lens's open rows on the re-reviewed beats, plus
    the ones this pass already closed (so applying it, or re-applying it after the review report is rebuilt,
    leaves the task and its digest unchanged). Rows the pass itself added are not asked about."""
    return [f for f in report.get("findings") or [] if f.get("source") == lens and str(f.get("beat_id")) in ids
            and f.get("verify_new") != rnd
            and (f.get("status", "open") in ("open", "noted") or f.get("verify_closed") == rnd)]


def _beat_block(b: Mapping[str, Any], shots: Sequence[str], mark: str = "") -> str:
    spoken = b.get("dialogue") or b.get("narration") or ""
    who = f"{b.get('speaker')} -> {b.get('addressee')}" if b.get("dialogue") else ("VO" if spoken else "silent")
    return (f"- {b['beat_id']}{mark} [{b.get('chapter_id')} {b.get('scene_id', '')}] {b.get('location')} "
            f"present={b.get('characters_present')} framing={b.get('framing')} gaze={b.get('gaze', '-')}\n"
            f"    action_summary: {b.get('action_summary')}\n    opening_state: {b.get('opening_state')}\n"
            f"    {who}: {spoken[:160]}\n    shots: {', '.join(shots) or '-'}"
            + (f"\n    props: {b['prop_states']}" if b.get("prop_states") else ""))


def _verify_view(project_dir: Path, rnd: int, ids: Sequence[str], beats: List[Dict[str, Any]],
                 bible: Dict[str, Any], manifest: Dict[str, Any]) -> str:
    chars = {c["id"]: c for c in bible.get("characters") or []}
    shots_by_beat: Dict[str, List[str]] = {}
    for s in manifest.get("shots") or []:
        lvl = P.rating_level(s.get("generability")) or "?"
        shots_by_beat.setdefault(P._source_beat_id(s), []).append(f"{s['shot_id']}:{lvl}")
    lp = P.preprod_dir(project_dir) / "answers" / f"lens_patch_r{rnd:02d}.json"
    ops = (P._read_json(lp).get("ops") or []) if lp.is_file() else []
    pos = {str(b.get("beat_id")): i for i, b in enumerate(beats)}
    chapters: List[str] = []
    for bid in ids:
        ch = str(beats[pos[bid]].get("chapter_id"))
        if ch not in chapters:
            chapters.append(ch)
    lines = [f"# Verify pass r{rnd:02d} view", "",
             "Characters: " + "; ".join(f"{c['id']} = {c.get('name')}" for c in chars.values()),
             "Locations: " + "; ".join(f"{l['id']} = {l.get('name')}" for l in bible.get("locations") or []),
             "Props: " + "; ".join(f"{p['id']} ({p.get('name')})" for p in bible.get("props_ledger") or [])]
    for ch in chapters:
        lines += [f"{ch} " + x for x in _must_show_lines(ch, beats, bible)]
    lines += ["", "## Beats to re-review (marked VERIFY), each with the beat before and after it as context", ""]
    for bid in ids:
        i = pos[bid]
        lines.append(f"### {bid}")
        for op in ops:
            if isinstance(op, dict) and str(op.get("beat_id")) == bid:
                lines.append(f"    applied after the lenses saw it ({op.get('why') or 'lens patch'}): "
                             f"{json.dumps(op.get('fields'), ensure_ascii=False)}")
        for j in (i - 1, i, i + 1):
            if 0 <= j < len(beats):
                b = beats[j]
                lines.append(_beat_block(b, shots_by_beat.get(str(b["beat_id"]), []),
                                         " VERIFY" if j == i else " (context)"))
        lines.append("")
    return "\n".join(lines) + "\n"


def _verify_focus(lens: str) -> str:
    """The lens's own focus without its patch instruction: this pass never patches."""
    return re.split(r" (?:Propose a patch|REPORT ONLY)", _LENS_FOCUS[lens], maxsplit=1)[0]


def _verify_task(lens: str, rnd: int, ids: Sequence[str], rows: Sequence[Mapping[str, Any]], view: Path,
                 answer: Path, s1: bool) -> str:
    listed = "\n".join(
        f"- key `{k}`: {f.get('beat_id')} {f['class']} ({f.get('lens_severity') or f['severity']}): "
        f"{f['finding']}" for k, f in _listed(rows)) or "- (none: report only what is wrong now)"
    s1_rule = _S1_RULE.replace("give the patch whenever a beat edit fixes it",
                               "it stays open and blocks; this pass only reports it") if s1 else ""
    return (
        f"# Pre-production verify pass r{rnd:02d}: {lens} lens\n\n"
        "These beats were changed after the lenses last saw them (lens patches the review applied, and its "
        f"restage): {', '.join(ids)}. Re-review ONLY these beats, as they are now.\n\nRead the view: {view}\n\n"
        f"{_verify_focus(lens)}\n\n"
        f"## Open findings of your lens on these beats ({len(rows)})\n\n{listed}\n\n"
        "Rules:\n"
        "- Work only from this view. Never run, copy or dry-run the pipeline: code checks your answer in seconds.\n"
        "- This pass changes nothing: there is no patch field. It only closes findings or reports them.\n"
        "- `closed`: an open finding above that the beats as they are now no longer have, by its key, with the "
        "reason (what in the current beat fixes it). A finding you do not close stays open.\n"
        "- `findings`: a defect the beats marked VERIFY have now that is not an open finding above; beat_id must be "
        f"one of {', '.join(ids)}. severity HARD = will visibly break the film or the generation; WARN = worth "
        f"knowing. Class UPPER_SNAKE. At most {VERIFY_MAX_FINDINGS}; none is fine.\n"
        + s1_rule
        + f"- Write ONLY the answer JSON file named below, as: {{\"lens\": \"{lens}\", \"round\": {rnd}, "
        "\"closed\": [{\"key\": \"...\", \"reason\": \"...\"}], \"findings\": [{\"beat_id\": \"...\", "
        "\"severity\": \"WARN\", \"class\": \"...\", \"finding\": \"...\"}]}\n"
        f"\nAnswer file (write only this): {answer}\n")


def _verify_digest(ids: Sequence[str], view: str, rows: Mapping[str, List[Dict[str, Any]]], s1: bool) -> str:
    """Over everything the tasks show: the rendered view (beats, context, bible, shots, must_show), the listed
    rows with their texts and severities, and the S1 rule."""
    return _digest({"ids": list(ids), "view": view, "s1": s1,
                    "rows": {lens: [[k, f.get("finding"), f.get("lens_severity") or f.get("severity")]
                                    for k, f in _listed(v)] for lens, v in sorted(rows.items())}})


def verify_prepare(project_dir: Path, rnd: int, ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Write the verify view and one task per lens; kept as they are while nothing they show changed. Answers
    asked about other beats or other open rows are set aside to preprod/answers/stale/."""
    project_dir = Path(project_dir).resolve()
    beats = _read_review_beats(project_dir / "beats.json")
    bible = P._read_json(project_dir / "story_bible.json")
    report = P._read_json(project_dir / REPORT_FILE)
    ids = list(verify_beats(project_dir, rnd) if ids is None else ids)
    paths = _verify_paths(project_dir, rnd)
    old = P._read_json(paths["state"]) if paths["state"].is_file() else {}
    carried_full = bool(
        (isinstance(old, dict) and old.get("had_full_review") is True)
        or (isinstance(report.get("verify"), dict) and report["verify"].get("had_full_review") is True)
        or (review_dir(project_dir) / "review_state.json").is_file()
        or isinstance(report.get("full_review_hashes"), dict)
        or (isinstance(report.get("reviewed_hashes"), dict) and (
            report["reviewed_hashes"].get("review_state_sha256") or report["reviewed_hashes"].get("answers_sha256")
        ))
    )
    rows = {lens: _verify_rows(report, lens, ids, rnd) for lens in LENSES}
    s1 = s1_enabled(bible)
    view = _verify_view(project_dir, rnd, ids, beats, bible, P._read_json(project_dir / "shots_manifest.json"))
    digest = _verify_digest(ids, view, rows, s1)
    if (old.get("digest") == digest and paths["view"].is_file()
            and all(Path(t["task"]).is_file() for t in old.get("tasks") or [])):
        if carried_full and old.get("had_full_review") is not True:
            old["had_full_review"] = True
            P._write_json(paths["state"], old)
        return old
    adir = P.preprod_dir(project_dir) / "answers"
    for a in sorted(adir.glob(f"verify_r{rnd:02d}_*.json")) if adir.is_dir() else []:
        # answers (and rejected answers) of an earlier verify view never close rows of this one
        (adir / STALE_DIR).mkdir(parents=True, exist_ok=True)
        a.replace(adir / STALE_DIR / a.name)
    paths["view"].parent.mkdir(parents=True, exist_ok=True)
    paths["view"].write_text(view, encoding="utf-8")
    tasks = []
    for lens in LENSES:
        lp = _verify_paths(project_dir, rnd, lens, digest)
        lp["answer"].parent.mkdir(parents=True, exist_ok=True)
        lp["task"].write_text(_verify_task(lens, rnd, ids, rows[lens], paths["view"], lp["answer"], s1),
                              encoding="utf-8")
        tasks.append({"lens": lens, "task": str(lp["task"]), "answer": str(lp["answer"]),
                      "keys": [k for k, _ in _listed(rows[lens])]})
    state = {"round": rnd, "beats": ids, "digest": digest, "tasks": tasks, "rejects": {}, "skipped": [],
             **({"had_full_review": True} if carried_full else {})}
    P._write_json(paths["state"], state)
    return state


def validate_verify_answer(data: Any, lens: str, ids: Sequence[str], keys: Sequence[str],
                           rnd: Optional[int] = None) -> List[str]:
    """Every error of one verify answer (empty = accepted)."""
    if not isinstance(data, dict):
        return ["the answer must be a JSON object"]
    errs: List[str] = []
    if data.get("lens") != lens:
        errs.append(f"lens must be {lens!r}")
    if rnd is not None and data.get("round") != rnd:
        errs.append(f"round must be {rnd}")
    closed, found = data.get("closed", []), data.get("findings", [])
    if not isinstance(closed, list):
        errs.append("closed must be a list")
        closed = []
    if not isinstance(found, list):
        errs.append("findings must be a list")
        found = []
    if len(found) > VERIFY_MAX_FINDINGS:
        errs.append(f"at most {VERIFY_MAX_FINDINGS} findings ({len(found)} given)")
    shut: set = set()
    for i, c in enumerate(closed):
        if not isinstance(c, dict):
            errs.append(f"closed[{i}] must be an object with key and reason")
            continue
        if c.get("key") not in keys:
            errs.append(f"closed[{i}]: key {c.get('key')!r} is not an open finding of this task (keys: "
                        f"{', '.join(keys) or 'none'})")
        else:
            shut.add(str(c["key"]).split("#")[0])
        if not isinstance(c.get("reason"), str) or not c["reason"].strip():
            errs.append(f"closed[{i}]: give the reason (what in the current beat fixes it)")
    for i, f in enumerate(found):
        if not isinstance(f, dict):
            errs.append(f"findings[{i}] must be an object")
            continue
        if str(f.get("beat_id")) not in ids:
            errs.append(f"findings[{i}]: beat_id {f.get('beat_id')!r} is not re-reviewed here ({', '.join(ids)})")
        if f.get("severity") not in ("HARD", "WARN"):
            errs.append(f"findings[{i}]: severity must be HARD or WARN")
        if not isinstance(f.get("class"), str) or not re.fullmatch(r"[A-Z0-9]+(?:_[A-Z0-9]+)*", f["class"].strip()):
            errs.append(f"findings[{i}]: class must be UPPER_SNAKE")
        if not isinstance(f.get("finding"), str) or not f["finding"].strip():
            errs.append(f"findings[{i}]: finding text is empty")
        if f.get("patch") not in (None, {}):
            errs.append(f"findings[{i}]: no patch in the verify pass (it changes nothing); drop the patch field")
        k = row_key({"source": lens, "class": str(f.get("class") or "").strip().upper(), "beat_id": f.get("beat_id")})
        if k in shut:
            errs.append(f"findings[{i}]: {k} is both closed and reported; keep one")
    return errs


def verify_gate(project_dir: Path, rnd: int, ids: Optional[Sequence[str]] = None) -> Tuple[int, Dict[str, Any]]:
    """Judge the verify answers and apply them to PREPROD_REVIEW.json. Exit 2 (info["tasks"]: answers to write), 3
    (info["tasks"]: rejected answers, every error listed and appended to the task), 0 applied (info["verify"]).
    An answer rejected VERIFY_MAX_REJECTS times is skipped: its lens's rows stay as they were. Applying is
    idempotent, so a gate re-run (or a rebuilt review report) re-applies the same answers with no new agent call."""
    project_dir = Path(project_dir).resolve()
    state = verify_prepare(project_dir, rnd, ids)
    paths = _verify_paths(project_dir, rnd)
    missing = [t for t in state["tasks"] if t["lens"] not in state["skipped"] and not Path(t["answer"]).is_file()]
    if missing:
        return EXIT_REVIEW_WAITING, {"tasks": [{"task": t["task"], "answer": t["answer"]} for t in missing]}
    answers: Dict[str, Dict[str, Any]] = {}
    again: List[Dict[str, Any]] = []
    rejected: Dict[str, List[str]] = {}   # answer file name -> every error (a skipped lens included)
    for t in state["tasks"]:
        if t["lens"] in state["skipped"]:
            continue
        data, err = P._load_answer(Path(t["answer"]))
        errs = [err] if err else validate_verify_answer(data, t["lens"], state["beats"], t["keys"], rnd)
        if not errs:
            answers[t["lens"]] = data
            continue
        n = state["rejects"].get(t["lens"], 0) + 1
        state["rejects"][t["lens"]] = n
        rejected[Path(t["answer"]).name] = errs
        kept = Path(t["answer"]).with_suffix(f".rejected{n}.json")
        Path(t["answer"]).replace(kept)
        if n >= VERIFY_MAX_REJECTS:
            state["skipped"].append(t["lens"])
            continue
        with open(t["task"], "a", encoding="utf-8") as fh:
            fh.write("\n## Previous answer REJECTED\n" + "\n".join(f"- {e}" for e in errs)
                     + f"\n\nYour previous answer is kept at {kept}: start from it and fix only what is named.\n")
        again.append({"task": t["task"], "answer": t["answer"], "rejected": errs, "previous": str(kept)})
    if again:
        P._write_json(paths["state"], state)
        return EXIT_REVIEW_REJECTED, {"tasks": again, "rejected": rejected}
    report = P._read_json(project_dir / REPORT_FILE)
    bible = P._read_json(project_dir / "story_bible.json")
    s1 = s1_enabled(bible)
    waivers = _load_waivers(project_dir)[0] if s1 else {}
    findings = report.get("findings") or []
    closed = kept_n = new = 0
    for lens in LENSES:
        data = answers.get(lens)   # None: the lens was skipped, so it closes nothing and reports nothing new
        why = {str(c["key"]): c["reason"].strip() for c in (data or {}).get("closed") or []}
        for k, f in _listed(_verify_rows(report, lens, state["beats"], rnd)):
            if k in why:
                if f.get("verify_closed") != rnd:
                    f["verify_prev"] = {"status": f.get("status", "open"), "note": f.get("note")}
                f.update(status="fixed", note=_VERIFY_CLOSED_NOTE.format(rnd=rnd, why=why[k]), verified=rnd,
                         verify_closed=rnd)
                closed += 1
                continue
            if f.get("verify_closed") == rnd:   # closed by an answer of an earlier view, not by the current one
                prev = f.pop("verify_prev", None) or {"status": "open", "note": None}
                f.pop("verify_closed", None)
                f["status"] = prev.get("status") or "open"
                if prev.get("note") is None:
                    f.pop("note", None)
                else:
                    f["note"] = prev["note"]
            if data is not None:
                f["verified"] = rnd
            kept_n += 1
        if data is None:
            continue
        # the rows this pass adds come from the current answers only (re-applying adds the same rows again)
        findings[:] = [f for f in findings if not (f.get("source") == lens and f.get("verify_new") == rnd)]
        rank = lambda r: 2 if r.get("severity") == "HARD" or r.get("status") == "waived" else 1
        have = {}
        for f in findings:
            if f.get("source") == lens and f.get("status", "open") in ("open", "noted", "waived"):
                have[row_key(f)] = max(have.get(row_key(f), 0), rank(f))
        added: Dict[str, Dict[str, Any]] = {}
        # HARD first: two reports of one key in one answer keep the most severe, with both texts
        for x in sorted(data.get("findings") or [], key=lambda x: x.get("severity") != "HARD"):
            row = _lens_row(lens, {**x, "patch": None})
            k = row_key(row)
            if k in added:
                added[k].setdefault("merged_findings", [added[k]["finding"]]).append(row["finding"])
                added[k]["finding"] = f"{added[k]['finding']} / {row['finding']}"
                continue
            if s1:
                _s1_judge(row, waivers)
            if row["status"] != "waived":
                row["status"] = "open" if row["severity"] == "HARD" else "noted"
            if have.get(k, 0) >= rank(row):   # already open at least as severe
                continue
            row.update(note=_VERIFY_NEW_NOTE.format(rnd=rnd), verified=rnd, verify_new=rnd)
            findings.append(row)
            added[k] = row
            new += 1
    # R4-H03 / R5-H01 / R6-H01 / R6-H02: always re-run deterministic checks before verify_gate can ever unblock
    # keyframes, refuse to silently upgrade checks_version, refuse to bless unreviewed beat/bible/manifest edits
    # made outside review_gate(), and persist full-review context across rounds so deleting review_state.json,
    # chapter lens answers, or reviewed_hashes always fails closed without overwriting reviewed_hashes!
    prev_cv = report.get("checks_version")
    cur_cv = _checks_version(bible)
    cv_changed = isinstance(prev_cv, str) and bool(prev_cv.strip()) and prev_cv.strip() != cur_cv
    raw_prev_rh = report.get("reviewed_hashes")
    has_prev_hashes_dict = isinstance(raw_prev_rh, dict) and bool(raw_prev_rh)
    prev_hashes = raw_prev_rh if has_prev_hashes_dict else {}
    has_full_hashes_key = "full_review_hashes" in report
    full_hashes_raw = report.get("full_review_hashes") if isinstance(report.get("full_review_hashes"), dict) else {}
    has_prior_verify_key = "verify" in report and report.get("verify") is not None
    prev_verify_doc = report.get("verify") if isinstance(report.get("verify"), dict) else {}
    # R7-H02: once a report has lenses_verified=True, a verify block, or a reviewed_hashes key, reviewed_hashes MUST
    # remain present and complete (never silently reconstructed from full_review_hashes after deletion or truncation)!
    rh_must_exist = (
        report.get("lenses_verified") is True
        or has_prior_verify_key
        or ("reviewed_hashes" in report)
    )
    report_missing_expected_hashes = (
        (rh_must_exist and not has_prev_hashes_dict)
        or (has_full_hashes_key and (not isinstance(report.get("full_review_hashes"), dict) or not full_hashes_raw))
        or (
            any(k in report for k in ("schema_version", "checks_version", "lenses_verified", "verify"))
            and not has_prev_hashes_dict
            and not full_hashes_raw
        )
    )
    base_hashes = prev_hashes if rh_must_exist else (full_hashes_raw or prev_hashes)
    ans_dir_check = project_dir / "preprod" / "answers"
    rdir_check = project_dir / "preprod" / "review"
    rs_p = rdir_check / "review_state.json"
    has_rs = rs_p.is_file()
    has_chapter_answers = (
        (ans_dir_check.is_dir() and any(ans_dir_check.glob("review_*.json")))
        or ((ans_dir_check / STALE_DIR).is_dir() and any((ans_dir_check / STALE_DIR).glob("review_*.json")))
    )
    has_rdir_full_files = rdir_check.is_dir() and any(
        p_chk.name.startswith("review_")
        or (p_chk.name.endswith("_view.md") and not p_chk.name.startswith("verify_"))
        or p_chk.name in ("applied_patches.json", "merge_state.json")
        for p_chk in rdir_check.iterdir()
    )
    prior_vst_had_full = False
    if rdir_check.is_dir():
        for vp_chk in rdir_check.glob("verify_r*_state.json"):
            if not vp_chk.is_file():
                continue
            try:
                vp_doc = json.loads(vp_chk.read_text(encoding="utf-8-sig"))
                if not isinstance(vp_doc, dict) or vp_doc.get("had_full_review") is True:
                    prior_vst_had_full = True
                    break
            except (OSError, ValueError):
                prior_vst_had_full = True
                break
    had_full_review = bool(
        has_rs
        or base_hashes.get("review_state_sha256")
        or base_hashes.get("answers_sha256")
        or has_chapter_answers
        or has_rdir_full_files
        or prev_verify_doc.get("had_full_review") is True
        or prior_vst_had_full
        or rnd > 1
        or report_missing_expected_hashes
        or (isinstance(prev_cv, str) and bool(prev_cv.strip()) and not prev_verify_doc)
    )
    beats_v = None
    man_v = None
    beats_corrupt = False
    if (project_dir / "beats.json").is_file() and (project_dir / "shots_manifest.json").is_file():
        try:
            raw_bv = json.loads((project_dir / "beats.json").read_text(encoding="utf-8-sig"))
            beats_v = raw_bv if isinstance(raw_bv, list) else (list(raw_bv.get("beats") or []) if isinstance(raw_bv, dict) else None)
            raw_mv = json.loads((project_dir / "shots_manifest.json").read_text(encoding="utf-8-sig"))
            man_v = raw_mv if isinstance(raw_mv, dict) else None
            if beats_v is None or man_v is None:
                beats_corrupt = True
        except (OSError, ValueError):
            beats_corrupt = True
    full_review_tampered = bool(report_missing_expected_hashes)
    # R8-H03: invalidation is sticky (a retry of the same or a later round never clears it, only review_gate() does), a
    # deleted verify block cannot hide a recorded verify pass, and an earlier round on disk must still be intact
    if report.get("full_review_invalidated") is True or prev_verify_doc.get("full_review_invalidated") is True:
        full_review_tampered = True
    if not has_prior_verify_key and any(k in prev_hashes for k in ("verify_state_sha256", "verify_answers_sha256")):
        full_review_tampered = True
    if _verify_history_broken(project_dir, rnd, findings, s1_on=s1):
        full_review_tampered = True
    if has_prev_hashes_dict and full_hashes_raw:
        for fk_cmp in ("beats_sha256", "bible_sha256", "manifest_sha256", "review_state_sha256", "answers_sha256"):
            if (fk_cmp in full_hashes_raw or fk_cmp in prev_hashes) and full_hashes_raw.get(fk_cmp) != prev_hashes.get(fk_cmp):
                full_review_tampered = True
    # R7-H02: if an earlier verify round existed on a full-reviewed report, verify its state and answers are still intact!
    if has_prior_verify_key and (had_full_review or rh_must_exist):
        pv_ok, pv_rnd = _is_valid_verify_block(report.get("verify"))
        if not pv_ok or pv_rnd is None:
            full_review_tampered = True
        elif pv_rnd != rnd or (had_full_review and report.get("lenses_verified") is True):
            want_pvst = prev_hashes.get("verify_state_sha256")
            pvst_path = rdir_check / f"verify_r{pv_rnd:02d}_state.json"
            pv_ans_h = prev_hashes.get("verify_answers_sha256")
            if (
                not _is_sha256_hex(want_pvst)
                or _file_sha256_safe(pvst_path) != want_pvst
                or not isinstance(pv_ans_h, dict)
                or not pv_ans_h
            ):
                full_review_tampered = True
            else:
                try:
                    pvst_doc = json.loads(pvst_path.read_text(encoding="utf-8-sig"))
                    pv_tasks = pvst_doc.get("tasks") if isinstance(pvst_doc, dict) else None
                    pv_skipped = {str(x) for x in (prev_verify_doc.get("skipped") or [])}
                    if not isinstance(pv_tasks, list) or not pv_tasks or pvst_doc.get("applied") != prev_verify_doc:
                        full_review_tampered = True
                    else:
                        for pvt in pv_tasks:
                            if not isinstance(pvt, dict):
                                full_review_tampered = True
                                break
                            pvlens = str(pvt.get("lens") or "").strip()
                            if pvlens in pv_skipped:
                                continue
                            pvname = Path(str(pvt.get("answer") or "")).name
                            pvap = ans_dir_check / pvname
                            if not pvname or pvname not in pv_ans_h or _file_sha256_safe(pvap) != pv_ans_h.get(pvname):
                                full_review_tampered = True
                                break
                            pv_data, pv_err = P._load_answer(pvap)
                            if pv_err or validate_verify_answer(pv_data, pvlens, pvst_doc.get("beats") or [], pvt.get("keys") or [], pv_rnd):
                                full_review_tampered = True
                                break
                except (OSError, ValueError):
                    full_review_tampered = True
    if had_full_review:
        want_rsha = base_hashes.get("review_state_sha256")
        if not has_rs or not _is_sha256_hex(want_rsha) or _file_sha256_safe(rs_p) != want_rsha:
            full_review_tampered = True
        for fn_chk, hk_chk in (
            ("beats.json", "beats_sha256"),
            ("story_bible.json", "bible_sha256"),
            ("shots_manifest.json", "manifest_sha256"),
        ):
            want_fsha = base_hashes.get(hk_chk)
            if not _is_sha256_hex(want_fsha) or _file_sha256_safe(project_dir / fn_chk) != want_fsha:
                full_review_tampered = True
        if has_rs and beats_v is not None:
            try:
                rs_doc_v = json.loads(rs_p.read_text(encoding="utf-8-sig"))
                if _stale_chapters(rs_doc_v, beats_v, bible, manifest_sha=_file_sha256_safe(project_dir / "shots_manifest.json")):
                    full_review_tampered = True
            except (OSError, ValueError):
                full_review_tampered = True
        prev_ans_h = base_hashes.get("answers_sha256")
        if not isinstance(prev_ans_h, dict) or not prev_ans_h:
            full_review_tampered = True
        else:
            ans_dir_v = project_dir / "preprod" / "answers"
            for aname_v, want_asha_v in prev_ans_h.items():
                if not _is_sha256_hex(want_asha_v) or _file_sha256_safe(ans_dir_v / Path(aname_v).name) != want_asha_v:
                    full_review_tampered = True
                    break
            if not full_review_tampered and has_rs:
                _, unans_v, exp_ans_v = _pending_lens_tasks(project_dir)
                if unans_v > 0 or any(en not in prev_ans_h for en in exp_ans_v):
                    full_review_tampered = True
            if not full_review_tampered:
                if _unsettled_blocking_lens_finding(ans_dir_v, prev_ans_h, findings, s1_on=s1) is not None:
                    full_review_tampered = True
    has_full_review_ctx = has_rs or had_full_review
    if beats_v is not None and man_v is not None:
        if has_full_review_ctx:
            fresh_code = code_checks(beats_v, bible, man_v) + _runtime_rows(project_dir, bible, man_v)
        else:
            # Minimal synthetic verify fixture (no full review_state/checks_version yet): still enforce P1 drama, causality, and runtime!
            from . import director_pass as _dp_vg, sequence_continuity as _seq_vg
            fresh_code = _runtime_rows(project_dir, bible, man_v)
            if _dp_vg.scene_drama_enabled(bible):
                for _dr_i in _dp_vg.validate_scene_drama_contract(beats_v, bible):
                    fresh_code.append(_finding(_dr_i["code"], "HARD", _dr_i.get("beat_id"), _dr_i["message"]))
            for _pb_v in _seq_vg.merge_and_check_causal_dependencies(beats_v, list(man_v.get("shots") or []), bible=bible):
                fresh_code.append(_finding("CAUSAL_PRECONDITION_BROKEN", "HARD", _pb_v.get("shot_id"), _pb_v["issue"]))
        fresh_hard = [r for r in fresh_code if r.get("severity") == "HARD"]
        # Replace stale code HARD rows from prior verify passes with fresh deterministic HARDs (preserving waivers if s1 is on)
        findings[:] = [
            f for f in findings
            if not (f.get("source") == "code" and f.get("verify_code_refresh") is True)
        ]
        existing_open_keys = {row_key(f) for f in findings if f.get("source") == "code" and f.get("status", "open") in ("open", "waived")}
        for cr in fresh_hard:
            if s1:
                _s1_judge(cr, waivers)
            if cr.get("status") != "waived":
                cr["status"] = "open"
            ck = row_key(cr)
            if ck not in existing_open_keys:
                cr["verify_code_refresh"] = True
                findings.append(cr)
                existing_open_keys.add(ck)
    report["findings"] = findings
    report["summary"] = _summary(findings, s1)
    report["keyframes_blocked"] = (
        bool(hard_open(findings))
        or bool(report.get("lens_pending"))
        or cv_changed
        or beats_corrupt
        or full_review_tampered
    )
    info = {"round": rnd, "beats": state["beats"], "closed": closed, "kept_open": kept_n, "new": new,
            "skipped": list(state["skipped"]), "answered": sorted(answers), "had_full_review": bool(had_full_review)}
    if cv_changed:
        info["checks_version_changed"] = {"previous": prev_cv, "current": cur_cv}
    if full_review_tampered:
        info["full_review_invalidated"] = True
        report["full_review_invalidated"] = True
    report["verify"] = info
    state["had_full_review"] = bool(had_full_review)
    state["applied"] = info
    P._write_json(paths["state"], state)
    report["schema_version"] = P.SCHEMA_VERSION
    if not cv_changed:
        report["checks_version"] = cur_cv
    if not report["keyframes_blocked"]:
        report["lenses_verified"] = True
        report["exit_code"] = 0
        report["reviewed_hashes"] = _collect_reviewed_hashes(project_dir, verify_rnd=rnd)
    else:
        if full_review_tampered or cv_changed or beats_corrupt:
            report["lenses_verified"] = False
        report["exit_code"] = EXIT_REVIEW_OPEN
    P._write_json(project_dir / REPORT_FILE, report)
    _write_md(project_dir / "PREPROD_REVIEW.md", report)
    return 0, {"verify": info, "rejected": rejected}
