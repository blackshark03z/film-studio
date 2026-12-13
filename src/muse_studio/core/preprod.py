"""Fast Muse pre-production: SRT/script -> rated `shots_manifest.json` in minutes.

Two machine steps around one LLM fan-out:

1. `prepare(P, source)` splits the source into numbered segments (sentences, speaker turns `>>`, sound tags
   `[...]`), groups them into chunks per chapter and writes one bible task plus one task per chunk under
   `<P>/preprod/tasks/`. Each task names its answer file under `<P>/preprod/answers/`.
2. The LLM step answers the tasks: the bible task first, then every chunk task in parallel. Answers reference
   segment ids, never retyped text, so the source words reach the beats verbatim. Any runner works: subagents
   following `.claude/skills/muse-director/SKILL.md` or `run_with_callable` with a
   `llm_callable(prompt) -> dict | str`.
3. `finish(P)` validates every answer (bad chunks are listed for re-run only), merges them into
   `story_bible.json` + `beats.json` with deterministic interaction-contract defaults, splits over-long lines at
   segment/comma boundaries, checks that every source segment is used exactly once, compiles, rates each shot's
   generability by rule (`references/generability.md`), restages RED shots by rule, recompiles and writes
   `preprod_report.json` + `generability_review.md`.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

try:
    from . import dialogue_budget
    from . import spoken_line as _spoken_line
    from .srt_diarizer import parse_srt
    from .srt_normalizer import SRTNormalizer
    from .screenplay_compiler import ScreenplayCompiler, StoryBibleError
    from .staging import plan_staging
    from .film_ledger_lock import film_ledger_lock
    from . import preprod_axis as axis_mod
    from . import kf_staging
    from . import causal_state as _causal
    from . import beat_merge, director_wiring, stale_lock
    from . import addressee as addr_mod, persona as persona_mod
    from . import a1_fields, set_facts_guard
    from . import gap_g1 as _g1
    from .director_pass import TIGHTNESS as _TIGHTNESS, size_class, tightness as _tightness, _TIME_CUE
except ImportError:  # pragma: no cover - legacy flat import path
    from core import dialogue_budget
    from core import spoken_line as _spoken_line
    from core.srt_diarizer import parse_srt
    from core.srt_normalizer import SRTNormalizer
    from core.screenplay_compiler import ScreenplayCompiler, StoryBibleError
    from core.staging import plan_staging
    from core.film_ledger_lock import film_ledger_lock
    from core import preprod_axis as axis_mod
    from core import kf_staging
    from core import causal_state as _causal
    from core import beat_merge, director_wiring, stale_lock
    from core import addressee as addr_mod, persona as persona_mod
    from core import a1_fields, set_facts_guard
    from core import gap_g1 as _g1
    from core.director_pass import TIGHTNESS as _TIGHTNESS, size_class, tightness as _tightness, _TIME_CUE


SCHEMA_VERSION = "preprod/1"
DEFAULT_CHUNK_SEGMENTS = 30
MAX_FORCED_SEGMENT_WORDS = 40
MIN_TAIL_SEGMENTS = 8
SYNTH_WORDS_PER_S = dialogue_budget.SPEECH_WORDS_PER_S

FRAMINGS = (
    "Wide Establishing Shot",
    "Wide Shot",
    "Medium Wide Shot",
    "Medium Shot",
    "Medium Two-Shot",
    "Medium Close-up",
    "Medium Close-up over-the-shoulder",
    "Close-up",
    "Extreme Close-up",
    "Insert",
)
_FRAMING_BY_KEY = {f.lower(): f for f in FRAMINGS}
LISTENER_ANCHORS = ("VISIBLE", "OTS_FOREGROUND", "OFF_FRAME", "NONE")
SIDES = ("screen-left", "screen-right")
STAGING_KINDS = ("omit", "reaction", "state_insert", "source_action")
TAKES_BY_LEVEL = {"GREEN": 1, "AMBER": 2, "UNKNOWN": 3, "RED": 0}
LEVEL_RANK = {"GREEN": 0, "AMBER": 1, "UNKNOWN": 2, "RED": 3}

_ABBREV = {"mr.", "mrs.", "ms.", "dr.", "st.", "jr.", "sr.", "vs.", "etc.", "mt."}
_TAG_RE = re.compile(r"\[[^\]]{1,500}\]")
_TOKEN_RE = re.compile(r">>|\[[^\]]{1,500}\]|\S+")
_SENT_END_RE = re.compile(r"[.!?…]+[\"'”’)\]]*$")
_COLON_SPEAKER_RE = re.compile(r"^\s*([A-Z][A-Za-z0-9 .'\-]{0,24}):\s*(\S.*)$")
_NON_SPEAKER_PREFIXES = {
    "note", "warning", "chapter", "scene", "part", "act", "time", "date",
    "case", "lot", "receipt", "title", "credit", "draft", "http", "https",
    "update", "alert", "insert", "super", "card",
}


def _match_cue_speaker_prefix(raw: str) -> Tuple[Optional[str], str]:
    """Extract speaker label from 'MARA: No.', 'Mara: No.', or 'MARA:No.' without misclassifying prose headers."""
    m = _COLON_SPEAKER_RE.match(raw or "")
    if not m:
        return None, raw
    lbl = m.group(1).strip()
    rest = m.group(2).strip()
    if not lbl or not rest or lbl.lower() in _NON_SPEAKER_PREFIXES:
        return None, raw
    words_lbl = lbl.split()
    if len(words_lbl) > 3:
        return None, raw
    if lbl.isupper() or all(w[0].isupper() and w[1:].islower() for w in words_lbl if len(w) > 1):
        return lbl, rest
    return None, raw


# --------------------------------------------------------------------------------------------------- paths


def preprod_dir(project_dir: Path) -> Path:
    return Path(project_dir) / "preprod"


resolve_preprod_path = axis_mod.resolve_preprod_path


def _manifest_path(project_dir: Path) -> Path:
    return preprod_dir(project_dir) / "manifest.json"


def _read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------- G02: script-to-manifest provenance ledger
PROVENANCE_LEDGER_NAME = "provenance_ledger.json"
RUNTIME_DECISION_NAME = "runtime_decision.json"


def _sha256_safe(path: Path) -> Optional[str]:
    try:
        p = Path(path)
        return _sha256(p) if p.is_file() else None
    except OSError:
        return None


def _is_canon_sha256(val: Any) -> bool:
    return isinstance(val, str) and len(val) == 64 and val == val.lower() and all(ch in "0123456789abcdef" for ch in val)


def validate_provenance_ledger(doc: Any) -> Tuple[bool, str]:
    """Validate provenance ledger integrity (Audit G02 / M02 / R2-M02 / R3-07 / R3-M01): exact schema_version,
    event field & nested 64-hex hash types, contiguous 1..N event_ids, and exact key/type/value summary equality."""
    if not isinstance(doc, dict):
        return False, "provenance ledger must be a JSON object"
    if doc.get("schema_version") != SCHEMA_VERSION or type(doc.get("schema_version")) is not str:
        return False, f"invalid provenance ledger schema_version={doc.get('schema_version')!r}"
    events = doc.get("events")
    if not isinstance(events, list):
        return False, "provenance ledger events must be a list"
    for idx, ev in enumerate(events, start=1):
        if not isinstance(ev, dict):
            return False, f"event[{idx - 1}] is not an object"
        eid = ev.get("event_id")
        if type(eid) is not int or eid != idx:
            return False, f"non-contiguous event_id at index {idx - 1}: expected {idx}, got {eid!r}"
        st = ev.get("stage")
        if not isinstance(st, str) or not st.strip():
            return False, f"event {idx} missing non-empty stage"
        for str_opt in ("mode", "author", "timestamp", "resumed_from"):
            if str_opt in ev and ev[str_opt] is not None and not isinstance(ev[str_opt], str):
                return False, f"event {idx} invalid {str_opt} type ({type(ev[str_opt]).__name__})"
        if "source_sha256" in ev and ev["source_sha256"] is not None:
            if not _is_canon_sha256(ev["source_sha256"]):
                return False, f"event {idx} invalid source_sha256 ({ev['source_sha256']!r})"
        if "decisions" in ev and ev["decisions"] is not None:
            if not isinstance(ev["decisions"], list) or not all(isinstance(d, dict) for d in ev["decisions"]):
                return False, f"event {idx} invalid decisions list"
        if "pending_tasks" in ev and ev["pending_tasks"] is not None:
            if not isinstance(ev["pending_tasks"], list) or not all(isinstance(t, str) for t in ev["pending_tasks"]):
                return False, f"event {idx} invalid pending_tasks list"
        for map_opt in ("input_hashes", "output_hashes"):
            if map_opt in ev:
                mval = ev[map_opt]
                if not isinstance(mval, dict):
                    return False, f"event {idx} invalid {map_opt} dict (got {type(mval).__name__})"
                for hk, hv in mval.items():
                    if not isinstance(hk, str) or not hk.strip() or not _is_canon_sha256(hv):
                        return False, f"event {idx} invalid {map_opt}[{hk!r}] hash ({hv!r})"
    summary = doc.get("summary")
    if not isinstance(summary, dict):
        return False, "provenance ledger missing summary object"
    if not events:
        if not summary:
            return True, ""
        empty_exp = {
            "event_count": 0,
            "stages": [],
            "modes_seen": [],
            "authors_seen": [],
            "resumed_count": 0,
            "decision_count": 0,
            "raw_source_sha256": None,
            "latest_manifest_sha256": None,
            "last_event": None,
        }
        if set(summary.keys()) != set(empty_exp.keys()):
            return False, "empty events list has inconsistent summary keys"
        for k_e, v_e in empty_exp.items():
            if type(summary[k_e]) is not type(v_e) or summary[k_e] != v_e:
                return False, f"empty events list conflicts with summary.{k_e}={summary[k_e]!r}"
        return True, ""
    latest_manifest_sha = next(
        (
            e["output_hashes"].get("shots_manifest.json")
            for e in reversed(events)
            if isinstance(e.get("output_hashes"), dict) and e["output_hashes"].get("shots_manifest.json")
        ),
        None,
    )
    last_ev = events[-1]
    expected_summary = {
        "event_count": len(events),
        "stages": [e["stage"] for e in events],
        "modes_seen": sorted({str(e.get("mode") or "manual") for e in events}),
        "authors_seen": sorted({str(e.get("author") or "") for e in events if e.get("author")}),
        "resumed_count": sum(1 for e in events if e.get("resumed_from")),
        "decision_count": sum(len(e.get("decisions") or []) for e in events),
        "raw_source_sha256": next((e.get("source_sha256") for e in events if e.get("source_sha256")), None),
        "latest_manifest_sha256": latest_manifest_sha,
        "last_event": {k: last_ev.get(k) for k in ("event_id", "timestamp", "stage", "mode", "author", "pending_tasks", "resumed_from")},
    }
    if set(summary.keys()) != set(expected_summary.keys()):
        return False, "provenance ledger summary keys mismatch"
    for k_sum, exp_val in expected_summary.items():
        got_val = summary[k_sum]
        if type(got_val) is not type(exp_val) or got_val != exp_val:
            return False, f"summary.{k_sum} mismatch (expected {exp_val!r}, got {got_val!r})"
    # Also enforce exact type check on last_event.event_id (prevent bool True == 1)
    if type(summary["last_event"].get("event_id")) is not int:
        return False, "summary.last_event.event_id must be int"
    return True, ""


def read_provenance_ledger(project_dir: Path) -> Dict[str, Any]:
    """Read & validate `<project>/preprod/provenance_ledger.json` (fails visibly on corruption/tampering, never silent empty)."""
    root = Path(project_dir).resolve()
    lp = preprod_dir(root) / PROVENANCE_LEDGER_NAME
    if not lp.is_file():
        return {"ok": True, "corrupted": False, "schema_version": SCHEMA_VERSION, "project_dir": str(root), "events": [], "summary": {}}
    try:
        doc = json.loads(lp.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {
            "ok": False, "corrupted": True, "error": f"unreadable provenance ledger ({type(exc).__name__})",
            "schema_version": SCHEMA_VERSION, "project_dir": str(root), "events": [], "summary": {},
        }
    ok, err = validate_provenance_ledger(doc)
    if not ok:
        return {
            "ok": False, "corrupted": True, "error": err,
            "schema_version": SCHEMA_VERSION, "project_dir": str(root), "events": [], "summary": {},
        }
    return {"ok": True, "corrupted": False, **doc}


def record_provenance_event(
    project_dir: Path,
    *,
    stage: str,
    mode: str = "manual",
    author: str = "preprod",
    source_sha256: Optional[str] = None,
    input_hashes: Optional[Dict[str, Optional[str]]] = None,
    output_hashes: Optional[Dict[str, Optional[str]]] = None,
    pending_tasks: Optional[Sequence[str]] = None,
    decisions: Optional[Sequence[Dict[str, Any]]] = None,
    resumed_from: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Append one immutable provenance event recording script->manifest decisions, pending tasks, resume time,
    author, raw inputs, and post-edit outputs (Audit G02). Refuses to overwrite a corrupted/tampered ledger."""
    pdir_root = Path(project_dir).resolve()
    pp = preprod_dir(pdir_root)
    pp.mkdir(parents=True, exist_ok=True)
    ledger = read_provenance_ledger(pdir_root)
    if ledger.get("corrupted"):
        raise ValueError(f"cannot append to corrupted provenance ledger: {ledger.get('error')}")
    events: List[Dict[str, Any]] = list(ledger.get("events") or [])
    prev_ev = events[-1] if events else None
    auto_resumed_from = resumed_from
    if auto_resumed_from is None and prev_ev is not None:
        if prev_ev.get("pending_tasks") or prev_ev.get("stage") in ("waves_plan", "auto_step", "run_callable"):
            auto_resumed_from = str(prev_ev.get("timestamp") or "")
    ev: Dict[str, Any] = {
        "event_id": len(events) + 1,
        "timestamp": _now_iso(),
        "stage": str(stage),
        "mode": str(mode),
        "author": str(author),
        "source_sha256": source_sha256 or (prev_ev.get("source_sha256") if prev_ev else None),
        "input_hashes": {k: v for k, v in (input_hashes or {}).items() if v},
        "output_hashes": {k: v for k, v in (output_hashes or {}).items() if v},
        "pending_tasks": [str(x) for x in (pending_tasks or [])],
        "resumed_from": auto_resumed_from or None,
        "decisions": [dict(d) for d in (decisions or []) if isinstance(d, dict)],
    }
    if extra:
        ev["extra"] = dict(extra)
    events.append(ev)
    latest_manifest_sha = next(
        (
            e["output_hashes"].get("shots_manifest.json")
            for e in reversed(events)
            if isinstance(e.get("output_hashes"), dict) and e["output_hashes"].get("shots_manifest.json")
        ),
        None,
    )
    ledger = {
        "schema_version": SCHEMA_VERSION,
        "project_dir": str(pdir_root),
        "events": events,
        "summary": {
            "event_count": len(events),
            "stages": [e["stage"] for e in events],
            "modes_seen": sorted({str(e.get("mode") or "manual") for e in events}),
            "authors_seen": sorted({str(e.get("author") or "") for e in events if e.get("author")}),
            "resumed_count": sum(1 for e in events if e.get("resumed_from")),
            "decision_count": sum(len(e.get("decisions") or []) for e in events),
            "raw_source_sha256": next((e.get("source_sha256") for e in events if e.get("source_sha256")), None),
            "latest_manifest_sha256": latest_manifest_sha,
            "last_event": {k: ev[k] for k in ("event_id", "timestamp", "stage", "mode", "author", "pending_tasks", "resumed_from")},
        },
    }
    _write_json(pp / PROVENANCE_LEDGER_NAME, ledger)
    return ev


def _words(text: str) -> int:
    return len(re.findall(r"[^\W_]+(?:'[^\W_]+)*", text or ""))


def _norm_tokens(text: str) -> List[str]:
    return re.sub(r"[^\w\s']", " ", (text or "").lower().replace("’", "'")).split()


# ------------------------------------------------------------------------------------------------ segmenter


def _is_sentence_end(word: str, next_word: Optional[str] = None) -> bool:
    low = word.lower()
    if low == "no.":
        # L0046: "No." is an abbreviation ONLY when followed by a number (e.g. "Lot No. 12"), NEVER standalone "No."
        return not (bool(next_word) and bool(re.match(r"^\d", str(next_word).lstrip("#"))))
    if low in _ABBREV or re.fullmatch(r"(?:[A-Za-z]\.){2,}", word):
        return False
    return bool(_SENT_END_RE.search(word))


def _cue_lines_dedup(cues: List[Any]) -> List[Tuple[Any, str]]:
    """Drop exact repeats and rolling-caption overlap (first line == previous cue's last line)."""
    out: List[Tuple[Any, str]] = []
    prev_lines: List[str] = []
    for cue in cues:
        lines = [ln.strip() for ln in (cue.text or "").splitlines() if ln.strip()]
        if not lines:
            continue
        if lines == prev_lines:
            continue
        if prev_lines and len(lines) > 1 and lines[0] == prev_lines[-1]:
            lines = lines[1:]
        prev_lines = [ln.strip() for ln in (cue.text or "").splitlines() if ln.strip()]
        out.append((cue, " ".join(lines)))
    return out


OVERLAP_SPLIT_MIN_S = 0.5  # a cue that starts this long before the previous one ends is on screen with it
_OPENERS = "\"'“‘("


def _uses_capitals(texts: List[str]) -> bool:
    """True when a track capitalises more than the pronoun "I": only then does a lower-case start mean "goes on"."""
    words = (t.lstrip(_OPENERS) for text in texts for t in _TOKEN_RE.findall(text) if not _TAG_RE.fullmatch(t))
    return any(w[:1].isupper() and not re.match(r"I(?![A-Za-z])", w) for w in words)


def _open_quote(text: str) -> bool:
    """True when `text` leaves a double quote open (odd count of straight quotes, or more “ than ”)."""
    return text.count('"') % 2 == 1 or text.count("“") > text.count("”")


def _punct_continues(prev_text: str, next_text: str) -> bool:
    """MF2: the caption punctuation proves one speaker goes on (a single narrator's rolling captions, farmer25_s3
    cues 9/19/35/41/126/133). A cue that ends on a clause comma / semicolon was cut mid-sentence by the captioner, not by
    a second voice (an interrupted line ends bare or on a dash); a quote the previous cue opened and the next cue closes
    is one utterance. A bare cut-off ("look who finally" + "I'll take it.") and a dash are still split."""
    last = prev_text.rstrip()
    if last.endswith((",", ";")):
        return True
    first = next_text.lstrip()
    return _open_quote(prev_text) and bool(first) and first[0] not in _OPENERS + "”" and (
        '"' in first or "”" in first)


def _overlap_starts_new_speaker(prev_text: str, next_text: str, overlap_s: float, cased: bool = True,
                                punct: bool = False) -> bool:
    """True when a cue on screen with an unfinished previous cue cannot be shown to continue it (D7, fail safe).

    A merged second voice puts a line on the wrong speaker with no warning; a wrong split costs the lead one look. So
    only positive evidence merges the two: a lower-case start in a track that uses capitals, and with `punct`
    (world_rules.mf_pipeline_v2) a clause comma / an open quote the next cue closes (`_punct_continues`). Everything
    else (a name, a quote, a number, a word no list knows) is split and flagged for review.
    """
    if overlap_s < OVERLAP_SPLIT_MIN_S:
        return False
    prev_words = (prev_text or "").split()
    tokens = [t for t in _TOKEN_RE.findall(next_text or "") if not _TAG_RE.fullmatch(t)]
    if not prev_words or not tokens or tokens[0] == ">>":  # `>>` already marks the turn
        return False
    if _is_sentence_end(prev_words[-1]):  # already two segments
        return False
    if punct and _punct_continues(prev_text, next_text):
        return False
    return not (cased and tokens[0].lstrip(_OPENERS)[:1].islower())


def segment_srt(srt_path: Path, mf2: bool = False) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Split an SRT into sentence segments; `>>` starts a new speaker turn, `[tag]` becomes a sound segment.

    Returns (segments, dropped_cta_texts). Times are interpolated per word inside each cue; an overlapping
    YouTube cue ends where the next cue starts. A cue that overlaps an unfinished previous cue and cannot be shown to
    continue it may be a second speaker: it starts its own turn and the segment carries `overlap_split` (D7).
    `mf2` (world_rules.mf_pipeline_v2) also takes caption punctuation as proof of one speaker (`_punct_continues`).
    """
    cues = parse_srt(Path(srt_path))
    entries = _cue_lines_dedup(cues)
    cased = _uses_capitals([text for _, text in entries])
    words: List[Dict[str, Any]] = []  # {"w", "t0", "t1", "cue", "turn"} or {"tag", ...}
    for i, (cue, text) in enumerate(entries):
        start, end = float(cue.start_s), float(cue.end_s)
        overlap_split = bool(i and _overlap_starts_new_speaker(
            entries[i - 1][1], text, float(entries[i - 1][0].end_s) - start, cased, punct=mf2))
        if i + 1 < len(entries):
            nxt = float(entries[i + 1][0].start_s)
            if start < nxt < end:
                end = nxt
        cue_spk, cue_text = _match_cue_speaker_prefix(text)
        tokens = _TOKEN_RE.findall(cue_text)
        spoken = [t for t in tokens if t != ">>" and not _TAG_RE.fullmatch(t)]
        step = (end - start) / max(1, len(spoken))
        k = 0
        turn = bool(cue_spk)
        first_spoken = True
        for tok in tokens:
            if tok == ">>":
                turn = True
                continue
            t0 = start + k * step
            if _TAG_RE.fullmatch(tok):
                inner_tag = tok.strip("[]").strip()
                is_narrative_action = len(inner_tag.split()) >= 4
                tag_t0 = round(start if (not spoken and is_narrative_action) else t0, 2)
                tag_t1 = round(end if (not spoken and is_narrative_action) else (min(end, t0 + max(0.5, step)) if is_narrative_action else t0), 2)
                words.append({
                    "tag": inner_tag,
                    "kind": "action" if is_narrative_action else "sound",
                    "t0": tag_t0,
                    "t1": max(tag_t0, tag_t1),
                    "cue": cue.index,
                })
                continue
            word = {"w": tok, "t0": round(t0, 2), "t1": round(t0 + step, 2), "cue": cue.index, "turn": turn}
            if cue_spk and first_spoken:
                word["speaker_hint"] = cue_spk
            if overlap_split and first_spoken:
                word["turn"] = True
                word["overlap"] = True
            first_spoken = False
            words.append(word)
            turn = False
            k += 1

    segments: List[Dict[str, Any]] = []
    buf: List[Dict[str, Any]] = []
    pending_turn = True

    def flush() -> None:
        nonlocal buf, pending_turn
        if not buf:
            return
        raw_text = " ".join(w["w"] for w in buf)
        speaker_hint = buf[0].get("speaker_hint")
        if not speaker_hint:
            speaker_hint, raw_text = _match_cue_speaker_prefix(raw_text)
        seg = {
            "kind": "text",
            "text": raw_text,
            "start_s": buf[0]["t0"],
            "end_s": buf[-1]["t1"],
            "turn_start": pending_turn,
            "cues": sorted({w["cue"] for w in buf}),
        }
        if speaker_hint:
            seg["speaker_hint"] = speaker_hint
        if buf[0].get("overlap"):
            seg["overlap_split"] = True
        segments.append(seg)
        buf = []
        pending_turn = False

    for w_idx, w in enumerate(words):
        if "tag" in w:
            flush()
            tag_kind = str(w.get("kind") or "sound")
            segments.append({
                "kind": tag_kind,
                "text": w["tag"] if tag_kind == "action" else f"[{w['tag']}]",
                "start_s": w["t0"],
                "end_s": w["t1"],
                "turn_start": tag_kind == "action",
                "cues": [w["cue"]],
            })
            continue
        if w["turn"]:
            flush()
            pending_turn = True
        buf.append(w)
        nxt_w = words[w_idx + 1]["w"] if (w_idx + 1 < len(words) and "w" in words[w_idx + 1]) else None
        if _is_sentence_end(w["w"], nxt_w) or len(buf) >= MAX_FORCED_SEGMENT_WORDS:
            flush()
    flush()
    return _drop_cta_and_number(segments)


def segment_text_script(path: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Plain-text script: paragraphs -> sentences; `NAME: line` starts a turn. Synthetic timing at 2.4 words/s."""
    raw = Path(path).read_text(encoding="utf-8-sig", errors="ignore")
    segments: List[Dict[str, Any]] = []
    t = 0.0
    for para in re.split(r"\n\s*\n", raw):
        para = " ".join(ln.strip() for ln in para.splitlines() if ln.strip())
        if not para:
            continue
        hint = None
        m = _COLON_SPEAKER_RE.match(para)
        if m:
            hint, para = m.group(1).strip(), m.group(2).strip()
        first = True
        for tag_or_text in re.split(r"(\[[^\]]{1,40}\])", para):
            if not tag_or_text.strip():
                continue
            if _TAG_RE.fullmatch(tag_or_text.strip()):
                segments.append({"kind": "sound", "text": tag_or_text.strip(), "start_s": round(t, 2),
                                 "end_s": round(t, 2), "turn_start": False, "cues": []})
                continue
            for sent in re.split(r"(?<=[.!?…])\s+", tag_or_text.strip()):
                if not sent:
                    continue
                dur = max(0.8, _words(sent) / SYNTH_WORDS_PER_S)
                seg = {"kind": "text", "text": sent, "start_s": round(t, 2), "end_s": round(t + dur, 2),
                       "turn_start": first, "cues": []}
                if hint and first:
                    seg["speaker_hint"] = hint
                segments.append(seg)
                first = False
                t += dur + 0.3
    return _drop_cta_and_number(segments)


def _drop_cta_and_number(segments: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    kept: List[Dict[str, Any]] = []
    dropped: List[str] = []
    carry_turn = False
    for seg in segments:
        low = seg["text"].lower()
        if seg["kind"] == "text" and any(ph in low for ph in SRTNormalizer.CTA_PHRASES):
            dropped.append(seg["text"])
            carry_turn = carry_turn or seg["turn_start"]
            continue
        if carry_turn and seg["kind"] == "text":
            seg["turn_start"] = True
            carry_turn = False
        kept.append(seg)
    for n, seg in enumerate(kept, start=1):
        seg["id"] = f"L{n:04d}"
    if kept:
        kept[0]["turn_start"] = True
    return [{"id": s.pop("id"), **s} for s in kept], dropped


def segment_source(path: Path, mf2: bool = False) -> Tuple[List[Dict[str, Any]], List[str]]:
    path = Path(path)
    if path.suffix.lower() == ".srt":
        return segment_srt(path, mf2=mf2)
    return segment_text_script(path)


def speaker_turn_merges(project_segments: List[Dict[str, Any]], fresh_segments: List[Dict[str, Any]]
                        ) -> List[Dict[str, Any]]:
    """WP-MF2: project segments that hold a speaker turn after their first word. `fresh_segments` = the source
    segmented by the current `segment_srt`; each of its turn starts (`>>`, or a D7 overlap split `>>?`) must open a
    segment of the project. A project segment that has the turn's cue and the turn's words after other words merged two
    turns into one line (farmer25_s3 L0043: Bryce's "Well, well, look who finally" + Andre's "I'll take it."). Pre-D7
    segments are stale: only a new `preprod prepare` (and its waves) splits them; no beat patch can."""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    rows = [s for s in project_segments if s.get("kind", "text") == "text"]
    for f in fresh_segments:
        if f.get("kind", "text") != "text" or not (f.get("turn_start") or f.get("overlap_split")) or not f.get("cues"):
            continue
        words = str(f.get("text") or "").strip()
        for seg in rows:
            if not words or seg.get("id") in seen or f["cues"][0] not in (seg.get("cues") or []):
                continue
            text = str(seg.get("text") or "")
            pos = text.find(words)
            # The old segment can end partway through the new turn, or repeat its opening words.
            timed = all(isinstance(v, (int, float)) for v in (seg.get("start_s"), seg.get("end_s"), f.get("start_s")))
            # A repeated phrase in a later sentence of the same cue is not this earlier turn.
            merged = (pos > 0 and bool(text[:pos].strip()) and (not timed or seg["start_s"] <= f["start_s"])) or (
                timed and seg["start_s"] < f["start_s"] < seg["end_s"])
            if merged:
                out.append({"segment_id": seg.get("id"), "text": text, "turn_text": words, "cue": f["cues"][0],
                            "overlap": bool(f.get("overlap_split"))})
                seen.add(seg.get("id"))
    return out


# -------------------------------------------------------------------------------------------------- chunker


def assign_chapters(segments: List[Dict[str, Any]], chapters: List[Dict[str, Any]]) -> None:
    for seg in segments:
        ch = chapters[0]
        for c in chapters:
            if float(c["start_s"]) <= float(seg["start_s"]) + 1e-6:
                ch = c
        seg["chapter_id"] = ch["chapter_id"]


def build_chunks(segments: List[Dict[str, Any]], chapters: List[Dict[str, Any]],
                 target: int = DEFAULT_CHUNK_SEGMENTS) -> List[Dict[str, Any]]:
    """Chunks never cross a chapter; cut at the first speaker turn after `target`, hard cut at 1.5x target."""
    hard = max(target + 1, int(target * 1.5))
    titles = {c["chapter_id"]: c.get("title") or c["chapter_id"] for c in chapters}
    groups: List[Tuple[str, List[Dict[str, Any]]]] = []
    for seg in segments:
        if not groups or groups[-1][0] != seg["chapter_id"]:
            groups.append((seg["chapter_id"], []))
        groups[-1][1].append(seg)

    chunks: List[Dict[str, Any]] = []
    for ch_id, segs in groups:
        parts: List[List[Dict[str, Any]]] = [[]]
        for seg in segs:
            cur = parts[-1]
            if cur and ((len(cur) >= target and seg["turn_start"]) or len(cur) >= hard):
                parts.append([])
            parts[-1].append(seg)
        if len(parts) > 1 and len(parts[-1]) < MIN_TAIL_SEGMENTS:
            tail = parts.pop()
            parts[-1].extend(tail)
        for part in parts:
            n = len(chunks) + 1
            chunks.append({
                "chunk_id": f"chunk_{n:02d}",
                "chapter_id": ch_id,
                "chapter_title": titles.get(ch_id, ch_id),
                "segment_ids": [s["id"] for s in part],
                "start_s": part[0]["start_s"],
                "end_s": part[-1]["end_s"],
                "words": sum(_words(s["text"]) for s in part if s["kind"] == "text"),
            })
    return chunks


# ---------------------------------------------------------------------------------------------- task files


def bible_schema(persona: bool = False, a1: bool = False, craft_s2: bool = False, g1: bool = False) -> Dict[str, Any]:
    s = {"type": "string", "minLength": 1}
    schema = _bible_schema_base(s)
    if persona:   # persona_v1: three optional short-text fields per character
        schema["properties"]["characters"]["items"]["properties"].update({
            "traits": {"type": "array", "items": s},
            "emotion_line": s,
            "reaction_rules": {"type": "array", "items": s},
        })
    elif craft_s2:
        schema["properties"]["characters"]["items"]["properties"]["emotion_line"] = s
    if a1:   # a1_fields_v1: the story's fact ledger and a day per chapter
        a1_fields.add_bible_schema(schema)
    if g1:   # gap_g1_v1: kind / look / state on a prop
        _g1.add_bible_schema(schema)
    return schema


def _bible_schema_base(s: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "preprod bible answer",
        "type": "object",
        "required": ["project_title", "world_rules", "characters", "locations", "props", "must_show", "treatment"],
        "properties": {
            "project_title": s,
            "world_rules": {"type": "object", "required": ["visual_style", "audio_policy"],
                            "properties": {"visual_style": s, "audio_policy": s}},
            "characters": {"type": "array", "minItems": 1, "items": {
                "type": "object",
                "required": ["id", "name", "age", "gender", "look_verbatim", "voice_profile", "axis_gaze",
                             "wardrobe_by_chapter"],
                "properties": {
                    "id": {"type": "string", "pattern": "^CHAR_[A-Z0-9_]+$"}, "name": s,
                    "aliases": {"type": "array", "items": s}, "age": s, "gender": s, "role": s,
                    "look_verbatim": s, "voice_profile": s,
                    "axis_gaze": {"enum": ["looking screen-left", "looking screen-right"]},
                    "wardrobe_by_chapter": {"type": "object", "additionalProperties": s},
                }}},
            "locations": {"type": "array", "minItems": 1, "items": {
                "type": "object", "required": ["id", "name", "look_verbatim", "set_facts"],
                "properties": {
                    "id": {"type": "string", "pattern": "^LOC_[A-Z0-9_]+$"}, "name": s, "look_verbatim": s,
                    "set_facts": {"type": "array", "items": s}, "time_of_day_lock": s, "ambient_sound": s,
                    "lighting_mood": s, "color_mood": s,
                }}},
            "props": {"type": "array", "items": {
                "type": "object", "required": ["id", "name", "description", "keywords"],
                "properties": {"id": {"type": "string", "pattern": "^PROP_[A-Z0-9_]+$"}, "name": s,
                               "description": s, "keywords": {"type": "array", "minItems": 1, "items": s}}}},
            "must_show": {"type": "array", "items": {
                "type": "object", "required": ["what"], "properties": {"what": s, "chapter_id": s}}},
            "treatment": {"type": "object", "required": ["theme", "value_at_stake", "emotional_curve", "motifs"],
                          "properties": {"theme": s, "value_at_stake": s,
                                         "emotional_curve": {"type": "array"}, "motifs": {"type": "array"},
                                         "restraint_rules": {"type": "array"}}},
        },
    }


def chunk_schema(addressee: bool = False, a1: bool = False, craft_s2: bool = False) -> Dict[str, Any]:
    s = {"type": "string", "minLength": 1}
    schema = _chunk_schema_base(s)
    if addressee:   # addressee_v1: what the subject looks at (a CHAR id, a set object or LENS)
        schema["properties"]["beats"]["items"]["properties"]["gaze_target"] = s
    if a1:   # a1_fields_v1: per scene story_day / value_shift, per beat knows / reveals
        a1_fields.add_chunk_schema(schema)
    if craft_s2:
        schema["properties"]["beats"]["items"]["properties"].update({
            "scene_turn": {"type": "boolean"},
            "performance": {**s, "description": "One observable face/body action for this beat."},
            "emotion": {**s, "description": "Exact primary-character emotion_line key."},
        })
    return schema


def _chunk_schema_base(s: Dict[str, Any]) -> Dict[str, Any]:
    ids = {"type": "array", "items": {"type": "string", "pattern": "^L[0-9]{4}$"}}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "preprod chunk answer",
        "type": "object",
        "required": ["chunk_id", "beats"],
        "properties": {
            "chunk_id": s,
            "beats": {"type": "array", "minItems": 1, "items": {
                "type": "object",
                "required": ["scene_id", "location", "characters_present", "framing", "action_summary",
                             "opening_state", "dialogue", "narration", "sound"],
                "properties": {
                    "scene_id": s,
                    "location": {"type": "string", "pattern": "^LOC_[A-Z0-9_]+$"},
                    "characters_present": {"type": "array", "items": {"type": "string", "pattern": "^CHAR_"}},
                    "framing": {"enum": list(FRAMINGS)},
                    "camera_angle": {"type": "string"},
                    "action_summary": s,
                    "opening_state": s,
                    "dialogue": ids, "narration": ids, "sound": ids,
                    "speaker": {"type": ["string", "null"], "pattern": "^CHAR_"},
                    "addressee": {"type": ["string", "null"]},
                    "listener_anchor": {"enum": list(LISTENER_ANCHORS)},
                    "listener_side": {"enum": list(SIDES)},
                    "gaze": {"type": "string"},
                    "subtext": {"type": "string"},
                    "prop_states": {"type": "object", "additionalProperties": s},
                    "staging": {"type": "object"},
                    "is_flashback": {"type": "boolean"},
                    "transition_in": {"type": "string"},
                    "target_trim_duration_s": {"type": "number", "minimum": 2.5, "maximum": 9.5},
                    "duration_s": {"enum": [5, 10]},
                }}},
        },
    }


def _fmt_t(sec: float) -> str:
    m, s = divmod(float(sec), 60)
    return f"{int(m):02d}:{s:04.1f}"


_UNSURE_NOTE = ("(`>>?` = this caption overlapped an unfinished line and nothing shows who says it: a second voice, or "
                "the rest of the line before it. Decide the speaker from context; do not assume either.)")


def _unsure_note(segments: List[Dict[str, Any]]) -> List[str]:
    return [_UNSURE_NOTE] if any(s.get("overlap_split") for s in segments) else []


def _seg_line(seg: Dict[str, Any]) -> str:
    turn = ">>? " if seg.get("overlap_split") else ">> " if seg.get("turn_start") else ""
    hint = f"({seg['speaker_hint']}) " if seg.get("speaker_hint") else ""
    kind = "SOUND " if seg["kind"] == "sound" else ""
    return f"{seg['id']} [{_fmt_t(seg['start_s'])}] {kind}{turn}{hint}{seg['text']}"


_BIBLE_RULES = """\
Rules
- Characters: every person who speaks or acts on screen. A third-person narrator is NOT a character (its lines
  become picture). A first-person narrator IS a character. Do not merge two people; give nicknames in `aliases`.
- `id`: CHAR_<UPPER_SNAKE> (e.g. CHAR_ANDRE). `name`: the full name used in the source.
- `look_verbatim`: 30-70 words, one paragraph, concrete and photoreal-safe: age, ethnicity, build, height, face,
  hair, skin, base outfit. Stay faithful to the source; invent plausibly only where it is silent. No celebrities,
  no logos, no text on clothing.
- `axis_gaze`: "looking screen-left" or "looking screen-right". Two characters who face each other in a scene
  get opposite sides (e.g. hero screen-left, antagonist screen-right). Keep it fixed for the whole film.
- `wardrobe_by_chapter`: one entry per chapter id in which the character appears (ids listed below).
- `voice_profile`: pitch, pace, accent, texture in one line.
- Locations: every distinct place. `id` LOC_<UPPER_SNAKE>; `look_verbatim` 25-60 words with time of day and
  light; `set_facts`: 2-4 layout locks naming screen-left / screen-right (who stands where, fixed objects).
- Props: only story-critical objects that recur or must be seen. `keywords`: lowercase words exactly as they
  appear in the source text. No state here; the chunk passes track states.
- `must_show`: 3-10 items the audience must see (plants and payoffs), each `{"what": ..., "chapter_id": ...}`.
  Word each as the picture: the visible thing and its action or state (what a beat's `action_summary` /
  `opening_state` will show). A fact that is only told by narration or dialogue is not shown by that text: write
  what the camera sees of it (the notice on the bench, the phone screen), not the sentence that says it.
- `treatment`: theme (one line), value_at_stake, emotional_curve `[{"chapter_id", "note"}]`, motifs
  `[{"motif", "plant", "payoff"}]`, restraint_rules (list of short rules).
- `world_rules`: visual_style (one line, photoreal film look), audio_policy (native clip audio; what carries
  narration).
"""

_CHUNK_RULES = """\
Rules (read all before writing)
1. Coverage: every id listed under SEGMENTS goes into exactly one beat, in exactly one of that beat's lists
   `dialogue`, `narration` or `sound`. Keep source order: within a beat and across beats the ids only increase.
   CONTEXT lines are read-only; never use their ids. Do not retype or change source text: list ids only.
2. Dialogue: a line spoken by a character on screen -> `dialogue` ids + `speaker` (CHAR id, must be in
   `characters_present`). One speaker per beat. Keep a beat's dialogue to at most {dlg_words} words (one sentence;
   {dlg_words_2} words in two sentences); a longer speech becomes several consecutive beats. `>>` marks a new speaker turn in the source; a turn may
   still be the narrator.
3. Narration (third-person narrator lines) -> `narration` ids; the beat's `action_summary` shows what the line
   tells as picture, performance or sound. Narration about faces, hands or props becomes performance, not text.
4. SOUND segments ([laughter], [applause]...) -> `sound` ids of the beat where the sound happens.
5. One principal observable action per beat. `action_summary`: present tense, names characters by name,
   at most 45 words, what the camera sees. Silent beats (all three lists empty) are allowed for an
   establishing wide or a reaction, at most one per four voiced beats.
6. Avoid designs the video model cannot do (they are restaged automatically): hands handling small objects
   (keys, coins, glasses, tickets, pens, phones being typed on), pouring, counting, readable text, a held object
   released to fall, a door/drawer stopping part way, a body squeezing through a gap. Prefer faces, looks,
   small gestures with empty hands, one body movement.
7. `opening_state`: the first frame: who stands where (screen-left/right), posture, where the eyes look,
   hands empty and away from props, mouth closed. Name only characters listed in `characters_present`: a listener who
   is off frame is written as "the listener" (or "someone off-screen"), never by name, in `opening_state` and
   `action_summary`. Every side you write (`opening_state`, `action_summary`, `gaze`) keeps the bible `axis_gaze` and
   the AXIS block below: a character whose `axis_gaze` is looking screen-left looks and faces screen-left in every
   beat, also in the reverse shot. A bible `must_show` of this chapter is shown by the beat that carries it: reuse its
   key nouns and verbs in that beat's `action_summary` or `opening_state` (narration and dialogue do not count).
8. Interaction contract on every dialogue beat: `addressee` (a CHAR id, or "CROWD", "OFFSCREEN:<who>",
   "PHONE:<who>", "VO", "SELF"); `listener_anchor` VISIBLE (listener in frame) | OTS_FOREGROUND (listener's
   shoulder in the foreground) | OFF_FRAME (listener just outside the frame) | NONE; `listener_side`
   screen-left/screen-right for OTS_FOREGROUND and OFF_FRAME. The speaker's gaze must point to the listener's
   side; keep each character's `axis_gaze` from the bible (never name the opposite side in `gaze`).
9. Props from the bible that are visible: `prop_states` {{PROP_ID: "state, incl. who holds it or where it is"}}.
10. `framing` is one of: {framings}. Use a wide at each new scene or location, two-shots and OTS for exchanges,
   close-ups for peaks; no more than three close shots in a row.
11. `scene_id`: same string for consecutive beats in one place and time (e.g. "{chunk}_S1").
12. `location`: a LOC id from the bible; `characters_present`: CHAR ids in frame.
13. Optional `staging` (rarely needed): {{"kind": "omit"|"reaction"|"state_insert", "purpose": ...,
    "source_field": "dialogue"|"narration"|"action_summary", "source_excerpt": exact substring of the beat's
    text, "character_id": listener for reaction, "prop_id": for state_insert}}. Never use "source_action".
14. Optional: `gaze`, `subtext` (the unspoken intention), `camera_angle`, `is_flashback`, `transition_in`.
"""


_PERSONA_RULES = """\
- `persona_v1` (per character, short observable text, no backstory): `traits` 4-6 lines (temperament, physical habits);
  `emotion_line` one `emotion: behaviour` entry per line ("anger: goes still, jaw tight, never shouts"); `reaction_rules`
  2-3 lines (what the face and body do while another person speaks to them).
"""

_ADDRESSEE_RULES = """\
15. `addressee_v1`: every dialogue beat names its `addressee` (a CHAR id, or SELF / VO / CROWD / OFFSCREEN:<who> /
    PHONE:<who>) - never leave it out when three or more people are in frame. Optional `gaze_target`: what the speaker
    looks at (a CHAR id, a set object, or LENS only for a deliberate look into the camera).
"""

_CRAFT_S2_RULES = """\
- `craft_s2_v1`: author `scene_turn: true` on exactly ONE beat per scene (false on the others).
  It is the irreversible change in the scene, not merely its loudest line. A scene continuing across chunks
  still has only one turn; use context and mark it only in the chunk containing that change.
- Author one short observable `performance` per beat: a concrete face/body action, not an emotion adjective.
- Author `emotion` as an exact key from the primary character's `emotion_line` (e.g. anger), never infer it
  from words in the dialogue. Use the speaker, otherwise the first character present; omit on empty-set inserts.
"""


def _project_flags(project_dir: Path) -> Dict[str, bool]:
    """Task-text flags of an existing story_bible.json (a new project has none: off)."""
    try:
        old = json.loads((Path(project_dir) / "story_bible.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"persona": False, "addressee": False, "set_facts_guard": False, "a1": False, "craft_s2": False,
                "g1": False, "quoted_speech": False}
    rules = old.get("world_rules") if isinstance(old, dict) else None
    return {"persona": persona_mod.enabled(old), "addressee": addr_mod.enabled(old),
            "set_facts_guard": set_facts_guard.enabled(old), "a1": a1_fields.enabled(old),
            "craft_s2": isinstance(rules, dict) and rules.get("craft_s2_v1") is True,
            "g1": _g1.enabled(old),
            "quoted_speech": isinstance(rules, dict) and rules.get(QUOTED_SPEECH_FLAG) is True}


# -- world_rules.quoted_speech_dialogue_v1 (ship2 S2-D2): a quoted spoken line of the source never ends up only in
# narration (native_drama never voices narration, so the line would vanish from the film). OFF = nothing changes. --
QUOTED_SPEECH_FLAG = "quoted_speech_dialogue_v1"
_QUOTED_SPEECH_RULES = (
    "\n- QUOTED SPEECH IS DIALOGUE: every segment marked [QUOTED SPEECH] below holds a character's spoken words (in"
    " quotes, or the continuation of an open quote). Put it in `dialogue` of a beat whose `speaker` is the character"
    " who says it, never in `narration`. A narrated lead-in in the same segment (\"she said\", \"Then, quietly,\") is"
    " fine: the compiler keeps only the quoted words. Split the beat if needed. A quoted line in narration is"
    " rejected, unless no on-screen character can say it (e.g. reported words of someone who is not in the bible):"
    " then add `\"quoted_speech_waiver\": {\"<segment id>\": \"<why>\"}` to that beat.\n")


def quoted_speech_ids(segments: Sequence[Dict[str, Any]]) -> Set[str]:
    """Ids of text segments that carry quoted speech: a double quote mark (straight or curly) in the text, or a
    segment that starts while a quote opened in an earlier segment is still open (a line split over cues)."""
    out: Set[str] = set()
    open_q = False
    for seg in segments:
        if seg.get("kind") == "sound":
            continue
        text = str(seg.get("text") or "")
        marks = [c for c in text if c in '"“”']
        if marks or open_q:
            out.add(str(seg.get("id")))
        for c in marks:
            open_q = True if c == "“" else False if c == "”" else not open_q
    return out


_SEED_CONTENT_KEYS = ("characters", "locations", "props_ledger", "must_show", "chapters", "treatment")


def _seed_world_rules(project_dir: Path) -> Optional[Dict[str, Any]]:
    """world_rules of a flags-only seed story_bible.json (a new project's flags, D2/D3), else None. A bible that holds
    any story content (characters, locations, props, must_show, ...) is an authored one, never a seed."""
    try:
        old = json.loads((Path(project_dir) / "story_bible.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(old, dict) or not isinstance(old.get("world_rules"), dict):
        return None
    if any(old.get(k) for k in _SEED_CONTENT_KEYS):
        return None
    return dict(old["world_rules"])


def _write_bible_task(pdir: Path, segments: List[Dict[str, Any]], chapters: List[Dict[str, Any]],
                      title: str, answer_path: Path, schema_path: Path, persona: bool = False,
                      set_guard: bool = False, a1: bool = False, craft_s2: bool = False, g1: bool = False) -> Path:
    rules = _BIBLE_RULES
    if set_guard:
        rules = rules.replace(set_facts_guard.RULE_OFF, set_facts_guard.RULE_ON)
    lines = [
        f"# Pre-production task: story bible for \"{title}\"",
        "",
        "You are the director's story analyst. Read the whole source below and write ONE JSON object to",
        f"`{answer_path.as_posix()}` (UTF-8, nothing else in the file). It must match the JSON Schema",
        f"`{schema_path.as_posix()}`. Do not write any other file.",
        "",
        rules + (_PERSONA_RULES if persona else "")
        + ("\n- For each character author `emotion_line`: one `emotion: observable behaviour` entry per line.\n"
           if craft_s2 and not persona else "")
        + ("\n- `craft_s2_v1`: every prop description includes physical scale (e.g. palm-sized or 20 cm).\n"
           if craft_s2 else "")
        + (a1_fields.BIBLE_RULES if a1 else "")
        + (_g1.BIBLE_RULES if g1 else ""),
        "Chapters",
        *[f"- {c['chapter_id']} [{_fmt_t(c['start_s'])}-{_fmt_t(c['end_s'])}] {c.get('title') or ''}" for c in chapters],
        "",
        "SOURCE (segment id, start time, `>>` = new speaker turn)",
        *_unsure_note(segments),
        "```",
        *[_seg_line(s) for s in segments],
        "```",
    ]
    path = pdir / "tasks" / "bible_task.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_chunk_task(pdir: Path, chunk: Dict[str, Any], seg_by_id: Dict[str, Dict[str, Any]],
                      ordered_ids: List[str], bible_answer: Path, answer_path: Path, schema_path: Path,
                      addressee: bool = False, a1: bool = False, craft_s2: bool = False,
                      quoted: Optional[Set[str]] = None) -> Path:
    first = ordered_ids.index(chunk["segment_ids"][0])
    last = ordered_ids.index(chunk["segment_ids"][-1])
    before = [seg_by_id[i] for i in ordered_ids[max(0, first - 5):first]]
    after = [seg_by_id[i] for i in ordered_ids[last + 1:last + 4]]
    rules = _CHUNK_RULES.format(
        framings=" | ".join(FRAMINGS), chunk=chunk["chunk_id"].upper(),
        dlg_words=dialogue_budget.max_words(), dlg_words_2=dialogue_budget.max_words(sentences=2))
    if addressee:
        rules += _ADDRESSEE_RULES
    if craft_s2:
        rules += _CRAFT_S2_RULES
    if a1:
        rules += a1_fields.CHUNK_RULES
    if quoted is not None:
        rules += _QUOTED_SPEECH_RULES
    shape = ', "scenes": [...]' if a1 else ""
    lines = [
        f"# Pre-production task: beats for {chunk['chunk_id']} ({chunk['chapter_id']} \"{chunk['chapter_title']}\")",
        "",
        "You are the director's breakdown artist. First read the story bible JSON at",
        f"`{bible_answer.as_posix()}` (characters, axis_gaze, locations, props). Then write ONE JSON object",
        f"`{{\"chunk_id\": \"{chunk['chunk_id']}\", \"beats\": [...]{shape}}}` to `{answer_path.as_posix()}`",
        f"(UTF-8, nothing else in the file) matching the JSON Schema `{schema_path.as_posix()}`.",
        "Do not write any other file.",
        "",
        axis_mod.PLACEHOLDER,
        "",
        rules,
        *_unsure_note(before + [seg_by_id[i] for i in chunk["segment_ids"]] + after),
        "CONTEXT BEFORE (read-only)",
        "```",
        *([_seg_line(s) for s in before] or ["(start of film)"]),
        "```",
        "SEGMENTS (use every id exactly once)",
        "```",
        *[_seg_line(seg_by_id[i]) + (" [QUOTED SPEECH]" if quoted is not None and i in quoted else "")
          for i in chunk["segment_ids"]],
        "```",
        "CONTEXT AFTER (read-only)",
        "```",
        *([_seg_line(s) for s in after] or ["(end of film)"]),
        "```",
    ]
    path = pdir / "tasks" / f"{chunk['chunk_id']}_task.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _materialize(project_dir: Path, pdir: Path, segments: List[Dict[str, Any]], chapters: List[Dict[str, Any]],
                 chunk_segments: int, title: str) -> Tuple[List[Dict[str, Any]], Path]:
    """Write schemas, segments.json, the bible task and one task per chunk for exactly these segments."""
    chunks = build_chunks(segments, chapters, target=chunk_segments)
    flags = _project_flags(project_dir)
    schemas = pdir / "schemas"
    answers = pdir / "answers"
    _write_json(schemas / "bible.schema.json", bible_schema(persona=flags["persona"], a1=flags["a1"],
                                                            craft_s2=flags["craft_s2"], g1=flags["g1"]))
    _write_json(schemas / "chunk.schema.json", chunk_schema(addressee=flags["addressee"], a1=flags["a1"],
                                                            craft_s2=flags["craft_s2"]))
    _write_json(pdir / "segments.json", segments)
    answers.mkdir(parents=True, exist_ok=True)
    tasks = pdir / "tasks"
    if tasks.is_dir():
        for old in list(tasks.glob("chunk_*_task.md")):
            old.unlink()
    bible_answer = answers / "bible.json"
    bible_task = _write_bible_task(pdir, segments, chapters, title, bible_answer, schemas / "bible.schema.json",
                                   persona=flags["persona"], set_guard=flags["set_facts_guard"], a1=flags["a1"],
                                   craft_s2=flags["craft_s2"], g1=flags["g1"])
    seg_by_id = {s["id"]: s for s in segments}
    ordered = [s["id"] for s in segments]
    for ch in chunks:
        ans = answers / f"{ch['chunk_id']}.json"
        ch["task"] = str(_write_chunk_task(pdir, ch, seg_by_id, ordered, bible_answer, ans,
                                           schemas / "chunk.schema.json", addressee=flags["addressee"],
                                           a1=flags["a1"], craft_s2=flags["craft_s2"],
                                           quoted=quoted_speech_ids(segments) if flags["quoted_speech"] else None))
        ch["answer"] = str(ans)
    return chunks, bible_task


def _resegmented(segments_path: Path, segments: List[Dict[str, Any]]) -> bool:
    """True when a segment id no longer names the same line as in the last prepare (answers cite segments by id)."""
    def lines(rows: List[Dict[str, Any]]) -> List[Tuple[Any, ...]]:
        return [(s.get("id"), s.get("kind"), s.get("text"), bool(s.get("turn_start"))) for s in rows]

    return segments_path.is_file() and lines(_read_json(segments_path)) != lines(segments)


def _carried_over(project_dir: Path, manifest_path: Path) -> Dict[str, Any]:
    """D2: what a re-prepare keeps from the manifest it replaces: the seed flags an earlier finish remembered (after that
    finish no seed file holds them any more) and the hashes that tell preprod's own outputs from a lead's edits."""
    try:
        prev = _read_json(manifest_path)
    except (OSError, ValueError):
        return {}
    kept = {k: prev[k] for k in ("seed_world_rules", "written") if prev.get(k)}
    if kept.get("seed_world_rules") and _seed_world_rules(project_dir) is None:
        try:  # a finished bible: a flag the lead changed or removed there since stays so, even if a new seed omits it
            rules = json.loads((Path(project_dir) / "story_bible.json").read_text(encoding="utf-8-sig"))["world_rules"]
            kept["seed_world_rules"] = {k: rules[k] for k in kept["seed_world_rules"] if k in rules}
        except (OSError, ValueError, KeyError, TypeError):
            pass  # no readable bible: keep what the last finish remembered
    return kept


def _mf2_prepare(project_dir: Path) -> bool:
    """world_rules.mf_pipeline_v2 is on for a (re-)prepare: the project's story bible (seed or authored) has it, or the
    manifest a finish left remembers it as a seed flag."""
    try:
        if mf2_enabled(json.loads((Path(project_dir) / "story_bible.json").read_text(encoding="utf-8-sig"))):
            return True
    except (OSError, ValueError):
        pass
    try:
        seed = _read_json(_manifest_path(project_dir)).get("seed_world_rules") or {}
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(seed, dict) and seed.get(MF2_KEY) is True


def prepare(project_dir: Path, source_path: Path, chapters_path: Optional[Path] = None,
            chunk_segments: int = DEFAULT_CHUNK_SEGMENTS, title: Optional[str] = None,
            target_minutes: Optional[float] = None, _mode: str = "manual") -> Dict[str, Any]:
    """Machine step 1: segments, chunks and task files under `<P>/preprod/`. Returns the preprod manifest."""
    t0 = time.perf_counter()
    project_dir = Path(project_dir).resolve()
    source_path = Path(source_path).resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"source not found: {source_path}")
    pdir = preprod_dir(project_dir)
    pdir.mkdir(parents=True, exist_ok=True)
    source_sha = _sha256(source_path)

    segments, dropped = segment_source(source_path, mf2=_mf2_prepare(project_dir))
    if not segments:
        raise ValueError(f"no usable text in {source_path}")

    old = _manifest_path(project_dir)
    answers = pdir / "answers"
    if old.is_file() and answers.is_dir() and any(answers.iterdir()):
        prev = _read_json(old)
        if (prev.get("source_sha256") != source_sha or prev.get("chunk_segments") != chunk_segments
                or prev.get("target_minutes") != target_minutes or prev.get("condensed")
                or _resegmented(pdir / "segments.json", segments)):
            stale = pdir / f"answers_stale_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            shutil.move(str(answers), str(stale))

    (pdir / "segments_full.json").unlink(missing_ok=True)
    story_end = max(float(s["end_s"]) for s in segments)
    chapters = SRTNormalizer.parse_chapters_file(Path(chapters_path) if chapters_path else None, story_end)
    assign_chapters(segments, chapters)

    title = title or project_dir.name
    chunks, bible_task = _materialize(project_dir, pdir, segments, chapters, chunk_segments, title)
    bible_answer = answers / "bible.json"
    _enrich_chapters(chapters, segments, target_minutes)
    _write_chapter_files(pdir, chapters, segments, target_minutes)
    if target_minutes:
        _write_condense_tasks(pdir, chapters, target_minutes)

    if source_path.suffix.lower() == ".srt":
        try:  # keeps `cli srt-audit` usable on the same skeleton the manual route uses
            skeleton = SRTNormalizer.normalize_srt_to_beats_skeleton(
                source_path, Path(chapters_path) if chapters_path else None)
            _write_json(project_dir / "beats_norm.json", skeleton)
        except Exception as exc:  # pragma: no cover - advisory only
            dropped.append(f"(beats_norm skipped: {exc})")

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "title": title,
        "source_path": str(source_path),
        "source_sha256": source_sha,
        "chapters_path": str(Path(chapters_path).resolve()) if chapters_path else None,
        "chunk_segments": chunk_segments,
        "target_minutes": target_minutes,
        "shot_budget": shot_budget(target_minutes),
        "story_end_s": story_end,
        "chapters": chapters,
        "segments_total": len(segments),
        "segments_text": sum(1 for s in segments if s["kind"] == "text"),
        "words_total": sum(_words(s["text"]) for s in segments if s["kind"] == "text"),
        "dropped_cta": dropped,
        "overlap_splits": [s["id"] for s in segments if s.get("overlap_split")],
        "bible": {"task": str(bible_task), "answer": str(bible_answer)},
        "condensed": False,
        "chunks": chunks,
        "prepared_at": _now_iso(),
        "prepared_epoch": time.time(),
        "prepare_s": round(time.perf_counter() - t0, 3),
    }
    manifest.update(_carried_over(project_dir, old))
    _write_json(_manifest_path(project_dir), manifest)
    record_provenance_event(
        project_dir,
        stage="prepare",
        mode=_mode,
        author="preprod:prepare",
        source_sha256=source_sha,
        input_hashes={source_path.name: source_sha},
        output_hashes={
            "preprod/manifest.json": _sha256_safe(_manifest_path(project_dir)),
            "preprod/segments.json": _sha256_safe(pdir / "segments.json"),
        },
        pending_tasks=["bible"] + [str(c["chunk_id"]) for c in chunks],
        decisions=(
            [{"kind": "cta_drop", "target": str(d), "source": "preprod.prepare", "reason": "dropped non-story CTA/header"} for d in dropped[:20]]
            + ([{"kind": "target_budget", "target": "film", "source": "preprod.prepare", "reason": f"target_minutes={target_minutes}"}] if target_minutes else [])
        ),
    )
    return manifest


# ------------------------------------------------------------------------------------- chapters + condense

_NAME_STOP = {
    "The", "A", "An", "And", "But", "So", "Then", "He", "She", "They", "We", "I", "You", "It", "His", "Her", "Their",
    "This", "That", "These", "Those", "What", "When", "Where", "Why", "How", "Who", "If", "Oh", "Yeah", "Yes", "No",
    "Okay", "Well", "Now", "Just", "Not", "Do", "Did", "Don't", "Didn't", "There", "Here", "In", "On", "At", "To",
    "For", "With", "As", "My", "Your", "Our", "Mr.", "Mrs.", "Ms.", "Dr.", "Let", "Look", "Come", "Go", "Get", "Is",
    "Was", "Are", "Were", "Be", "Can", "Could", "Would", "Will", "Should", "Let's", "I'm", "I'll", "I've", "It's",
}
_PLACE_RE = re.compile(r"\b(?:in|at|to|into|inside|outside|from|toward|towards|across|behind)\s+"
                       r"(?:the|a|his|her|their)\s+([a-z][a-z\-]{2,}(?:\s+[a-z][a-z\-]{2,})?)", re.I)


# Measured cut rhythm (agy 3-min farmer run, 2026-11): 270 s of raw takes became a 139.6 s cut at ~5.17 s per shot.
# A film of T seconds therefore needs about T / 5.17 shots in the plan, plus ~10 % for shots the edit drops.
CUT_S_PER_SHOT = 5.17
SHOT_PLAN_MARGIN = 0.10


def shot_budget(target_minutes: Optional[float], shots_planned: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Shots-per-target-minute estimate: ``{target_s, cut_s_per_shot, shots_min, shots_max, shots_planned, note}``,
    or None without a target. Advisory only (180 s -> 35-38 shots)."""
    try:
        target_s = float(target_minutes or 0) * 60.0
    except (TypeError, ValueError):
        return None
    if target_s <= 0:
        return None
    est = target_s / CUT_S_PER_SHOT
    lo, hi = int(-(-est // 1)), int(est * (1.0 + SHOT_PLAN_MARGIN))
    hi = max(hi, lo)
    out: Dict[str, Any] = {"target_s": round(target_s, 1), "cut_s_per_shot": CUT_S_PER_SHOT,
                           "shots_min": lo, "shots_max": hi, "shots_planned": shots_planned, "note": ""}
    if shots_planned is not None:
        if shots_planned < lo:
            out["note"] = (f"{shots_planned} shots planned < {lo}: the cut will run short of {target_s:.0f} s "
                           f"at ~{CUT_S_PER_SHOT} s per shot")
        elif shots_planned > hi:
            out["note"] = (f"{shots_planned} shots planned > {hi}: about {shots_planned - hi} shots will be sent "
                           f"and then cut to reach {target_s:.0f} s")
    return out


def shot_budget_line(b: Optional[Dict[str, Any]]) -> str:
    if not b:
        return ""
    planned = "" if b.get("shots_planned") is None else f", planned {b['shots_planned']}"
    note = f" — {b['note']}" if b.get("note") else ""
    return (f"shot budget: target {b['target_s']:.0f} s at ~{b['cut_s_per_shot']} s/shot in the cut -> "
            f"plan {b['shots_min']}-{b['shots_max']} shots{planned}{note}")


# Runtime from KEPT windows (WHOLE_PIPELINE_REVIEW finding 7). The master holds what film_qc_engine keeps of each take,
# not the clip. This mirrors its trim windows: a source action keeps the whole clip (a `short_use` one its authored hold);
# a spoken shot keeps lead (0.25 s) + the line (words / SPEECH_WORDS_PER_S) + the hold after it (0.60 s), and with
# `pre_action_s` the window opens at the clip start, so the speech start and the business before the line count too;
# floored at 1.5 s and capped at the clip. Any other shot keeps its authored `target_trim_duration_s` (else 3.5 s for a
# clip <= 5.5 s, 7.5 s for a longer one). Calibrated on two finished films (25 spoken shots: 121 s estimated vs 122 s kept).
KEPT_LEAD_S = 0.25
KEPT_HOLD_S = 0.60
KEPT_MIN_S = 1.5
KEPT_TOLERANCE = 0.10


def _validate_runtime_shots(shots: Any) -> Optional[str]:
    """Fail-closed validation of manifest shots before runtime drift gating (R3-H01)."""
    if not isinstance(shots, list) or not shots:
        return "shots_manifest.json has no valid shots"
    for idx, sh in enumerate(shots):
        if not isinstance(sh, Mapping):
            return f"shots_manifest.json shot[{idx}] is not a JSON object ({type(sh).__name__})"
        sid = str(sh.get("shot_id") or f"shot[{idx}]")
        if "duration_s" in sh and sh["duration_s"] is not None:
            d = sh["duration_s"]
            if isinstance(d, bool) or not isinstance(d, (int, float)) or not math.isfinite(float(d)) or float(d) <= 0.0:
                return f"{sid}: invalid duration_s ({d!r})"
        if "target_trim_duration_s" in sh and sh["target_trim_duration_s"] is not None:
            t = sh["target_trim_duration_s"]
            if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(float(t)) or float(t) < 0.0:
                return f"{sid}: invalid target_trim_duration_s ({t!r})"
        if "pre_action_s" in sh and sh["pre_action_s"] is not None:
            pa = sh["pre_action_s"]
            if isinstance(pa, bool) or not isinstance(pa, (int, float)) or not math.isfinite(float(pa)) or float(pa) < 0.0:
                return f"{sid}: invalid pre_action_s ({pa!r})"
    return None


def kept_seconds(shot: Dict[str, Any]) -> float:
    """Expected seconds one shot (a manifest shot or a beat) contributes to the master."""
    try:
        raw_d = shot.get("duration_s")
        clip = 10.0 if (raw_d is None or isinstance(raw_d, bool)) else float(raw_d)
        if not math.isfinite(clip) or clip <= 0.0:
            clip = 10.0
    except (TypeError, ValueError):
        clip = 10.0
    try:
        raw_t = shot.get("target_trim_duration_s")
        trim = 0.0 if (raw_t is None or isinstance(raw_t, bool)) else float(raw_t)
        if not math.isfinite(trim) or trim < 0.0:
            trim = 0.0
    except (TypeError, ValueError):
        trim = 0.0
    staging = shot.get("staging") or shot.get("staging_plan")   # compiled shot / beat
    if isinstance(staging, dict) and staging.get("kind") == "source_action":
        return round(trim if shot.get("short_use") and trim > 0 and clip > trim + 0.5 else clip, 2)
    line = shot.get("dialogue")
    if isinstance(line, str) and _words(line):
        speech = _words(line) / dialogue_budget.SPEECH_WORDS_PER_S
        pre = shot.get("pre_action_s")
        lead = KEPT_LEAD_S
        if isinstance(pre, (int, float)) and not isinstance(pre, bool) and math.isfinite(float(pre)) and pre > 0:
            lead = dialogue_budget.SPEECH_START_S + float(pre)
        # Authored edits budget the reaction after speech. Never let a short
        # trim mask a line that needs more time, or inflate legacy estimates.
        planned = trim if shot.get("model_first_authored") is True and trim <= clip else 0.0
        return round(min(clip, max(KEPT_MIN_S, lead + speech + KEPT_HOLD_S, planned)), 2)
    return round(min(clip, trim) if trim > 0 else min(clip, 3.5 if clip <= 5.5 else 7.5), 2)


def _shot_runtime_components(shot: Dict[str, Any]) -> Tuple[float, float, float, float]:
    """Return `(kept_s, dialogue_s, action_s, silence_s)` for one shot where components sum to `kept_s` (G04)."""
    kept = kept_seconds(shot)
    staging = shot.get("staging") or shot.get("staging_plan")
    if isinstance(staging, dict) and staging.get("kind") == "source_action":
        return kept, 0.0, kept, 0.0
    line = shot.get("dialogue")
    vo_line = shot.get("voiceover_text") if str(shot.get("audio_mode") or "").upper() == "HYBRID_VO" else None
    spoken_text = line if (isinstance(line, str) and _words(line)) else (vo_line if (isinstance(vo_line, str) and _words(vo_line)) else None)
    if spoken_text:
        speech_raw = _words(spoken_text) / dialogue_budget.SPEECH_WORDS_PER_S
        pre = shot.get("pre_action_s")
        pre_s = float(pre) if (isinstance(pre, (int, float)) and not isinstance(pre, bool) and pre > 0) else 0.0
        dlg_s = round(min(kept, speech_raw), 2)
        act_s = round(min(max(0.0, kept - dlg_s), pre_s), 2)
        sil_s = round(max(0.0, kept - dlg_s - act_s), 2)
        return kept, dlg_s, act_s, sil_s
    is_insert = (
        "insert" in str(shot.get("framing") or "").lower()
        or bool(shot.get("is_macro_insert"))
        or str(shot.get("cutaway_type") or "") == "prop_insert"
    )
    act_txt = str(shot.get("action_summary") or "").strip()
    if is_insert or not act_txt:
        return kept, 0.0, 0.0, kept
    has_prop_act = bool(shot.get("preserve_prop_action")) or str(shot.get("continuity_role") or "") in (
        "character_entrance", "character_cross", "character_exit", "arrival_bridge", "reveal_action",
    )
    if has_prop_act:
        act_s = round(max(0.0, kept - KEPT_HOLD_S), 2) if kept > KEPT_HOLD_S + 0.5 else kept
        sil_s = round(max(0.0, kept - act_s), 2)
        return kept, 0.0, act_s, sil_s
    # Silent beat with physical movement + motivated stillness: split action vs hold
    act_s = round(kept * 0.5, 2)
    sil_s = round(max(0.0, kept - act_s), 2)
    return kept, 0.0, act_s, sil_s


def kept_runtime_estimate(shots: List[Dict[str, Any]], target_s: Optional[float] = None,
                          chapter_budgets: Optional[Dict[str, float]] = None,
                          tolerance: float = KEPT_TOLERANCE,
                          animatic_s: Optional[float] = None) -> Dict[str, Any]:
    """Read-only runtime plan of `shots` by expected kept seconds:
    - `per_scene`: backward-compatible chapter grouping (`scene` = `chapter_id`)
    - `per_scene_breakdown`: granular `scene_id` breakdown measuring `dialogue_s`, `action_s`, and motivated `silence_s` (G04)
    - `breakdown`: film-wide totals (`dialogue_s`, `action_s`, `silence_s`)
    - `animatic_s` / `animatic_delta_pct`: optional comparison against rendered placeholder animatic."""
    scenes: Dict[str, Dict[str, Any]] = {}
    scene_id_rows: Dict[str, Dict[str, Any]] = {}
    valid_shots = [sh for sh in shots if isinstance(sh, Mapping)]
    tot_kept_cs = 0
    tot_clip_cs = 0
    tot_dlg = tot_act = tot_sil = 0.0
    for sh in valid_shots:
        ch_key = str(sh.get("chapter_id") or "-")
        sc_key = str(sh.get("scene_id") or ch_key)
        k_s, d_s, a_s, si_s = _shot_runtime_components(sh)
        try:
            c_s = float(sh.get("duration_s") or 10.0)
            if not math.isfinite(c_s) or c_s <= 0.0:
                c_s = 10.0
        except (TypeError, ValueError):
            c_s = 10.0
        tot_kept_cs += int(round(k_s * 100))
        tot_clip_cs += int(round(c_s * 100))
        row = scenes.setdefault(ch_key, {"scene": ch_key, "shots": 0, "kept_s": 0.0, "clip_s": 0.0})
        row["shots"] += 1
        row["kept_s"] += k_s
        row["clip_s"] += c_s
        srow = scene_id_rows.setdefault(sc_key, {
            "scene_id": sc_key, "chapter_id": ch_key, "shots": 0,
            "kept_s": 0.0, "clip_s": 0.0, "dialogue_s": 0.0, "action_s": 0.0, "silence_s": 0.0,
        })
        srow["shots"] += 1
        srow["kept_s"] += k_s
        srow["clip_s"] += c_s
        srow["dialogue_s"] += d_s
        srow["action_s"] += a_s
        srow["silence_s"] += si_s
        tot_dlg += d_s
        tot_act += a_s
        tot_sil += si_s
    rows = list(scenes.values())
    for row in rows:
        row["kept_s"], row["clip_s"] = round(row["kept_s"], 1), round(row["clip_s"], 1)
        budget = (chapter_budgets or {}).get(row["scene"])
        if budget:
            row["budget_s"] = round(float(budget), 1)
            row["delta_pct"] = round(100.0 * (row["kept_s"] - budget) / budget, 1)
    bd_rows = list(scene_id_rows.values())
    for srow in bd_rows:
        for k_f in ("kept_s", "clip_s", "dialogue_s", "action_s", "silence_s"):
            srow[k_f] = round(srow[k_f], 1)
    kept_exact = tot_kept_cs / 100.0
    kept = round(kept_exact, 1)
    out: Dict[str, Any] = {
        "estimate_s": kept,
        "exact_estimate_s": round(kept_exact, 2),
        "clip_s": round(tot_clip_cs / 100.0, 1),
        "shots": len(valid_shots),
        "target_s": None,
        "delta_pct": None,
        "warning": "",
        "per_scene": rows,
        "per_scene_breakdown": bd_rows,
        "breakdown": {
            "dialogue_s": round(tot_dlg, 1),
            "action_s": round(tot_act, 1),
            "silence_s": round(tot_sil, 1),
        },
    }
    if isinstance(animatic_s, (int, float)) and not isinstance(animatic_s, bool) and math.isfinite(float(animatic_s)) and float(animatic_s) > 0:
        out["animatic_s"] = round(float(animatic_s), 2)
    if target_s and target_s > 0:
        out["target_s"] = round(float(target_s), 1)
        out["delta_pct"] = round(100.0 * (kept_exact - target_s) / target_s, 1)
        if "animatic_s" in out:
            out["animatic_delta_pct"] = round(100.0 * (out["animatic_s"] - target_s) / target_s, 1)
        if abs(kept_exact - target_s) > tolerance * target_s + 1e-9:
            worst = sorted((r for r in rows if "delta_pct" in r), key=lambda r: -abs(r["delta_pct"]))[:3]
            where = "; ".join(f"{r['scene']} {r['kept_s']:.0f}s vs {r['budget_s']:.0f}s ({r['delta_pct']:+.0f}%)"
                              for r in worst)
            out["warning"] = (f"RUNTIME_MISS: expected kept runtime {kept:.0f} s vs target {target_s:.0f} s "
                              f"({out['delta_pct']:+.0f}%; clip length alone would say {out['clip_s']:.0f} s)"
                              + (f"; largest scene gaps: {where}" if where else ""))
    return out


def _pos_finite_num(val: Any, name: str) -> Tuple[Optional[float], Optional[str]]:
    if val is None:
        return None, None
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) <= 0.0:
        return None, f"invalid {name} ({val!r})"
    return float(val), None


def _resolve_authored_target_info(
    project_dir: Optional[Path], bible: Optional[Mapping[str, Any]] = None
) -> Tuple[Optional[float], Optional[str]]:
    """Resolve `(target_s, error)` across `story_bible.json`, `route_init.json`, and `preprod/manifest.json`
    (R3-H02: validate ALL present target files unconditionally, reject non-numeric/bool/negative targets, and
    fail closed on target conflict between story_bible and route_init.json)."""
    b = bible if isinstance(bible, Mapping) else {}
    wr = b.get("world_rules") if isinstance(b.get("world_rules"), Mapping) else {}
    bible_t: Optional[float] = None
    for fld, raw in (("story_bible.target_runtime_s", b.get("target_runtime_s")), ("world_rules.target_runtime_s", wr.get("target_runtime_s"))):
        v, err = _pos_finite_num(raw, fld)
        if err:
            return None, err
        if v is not None:
            if bible_t is not None and abs(bible_t - v) > 0.5:
                return None, f"TARGET_CONFLICT: conflicting {fld} ({v:.1f}s vs {bible_t:.1f}s)"
            if bible_t is None:
                bible_t = v
    for fld, raw_m in (("story_bible.target_minutes", b.get("target_minutes")), ("world_rules.target_minutes", wr.get("target_minutes"))):
        v, err = _pos_finite_num(raw_m, fld)
        if err:
            return None, err
        if v is not None:
            v_sec = v * 60.0
            if bible_t is not None and abs(bible_t - v_sec) > 0.5:
                return None, f"TARGET_CONFLICT: conflicting {fld} ({v_sec:.1f}s vs {bible_t:.1f}s)"
            if bible_t is None:
                bible_t = v_sec

    ri_t: Optional[float] = None
    pm_t: Optional[float] = None
    if project_dir is not None:
        pdir = Path(project_dir)
        ri_p = pdir / "route_init.json"
        if ri_p.is_file():
            try:
                ri_doc = _read_json(ri_p)
            except (OSError, ValueError):
                return None, "route_init.json is malformed or unreadable JSON"
            if not isinstance(ri_doc, dict):
                return None, "route_init.json must be a JSON object"
            tgt = ri_doc.get("target")
            if tgt is not None and not isinstance(tgt, dict):
                return None, "route_init.json target field must be an object"
            if isinstance(tgt, dict):
                v_ts, e_ts = _pos_finite_num(tgt.get("target_s"), "route_init.target.target_s")
                if e_ts:
                    return None, e_ts
                v_tm, e_tm = _pos_finite_num(tgt.get("target_minutes"), "route_init.target.target_minutes")
                if e_tm:
                    return None, e_tm
                if v_ts is not None and v_tm is not None and abs(v_ts - v_tm * 60.0) > 0.5:
                    return None, f"TARGET_CONFLICT: route_init.json target_s ({v_ts:.1f}s) conflicts with target_minutes ({v_tm * 60.0:.1f}s)"
                if v_ts is not None:
                    ri_t = v_ts
                elif v_tm is not None:
                    ri_t = v_tm * 60.0
        mp = _manifest_path(pdir)
        if mp.is_file():
            try:
                man = _read_json(mp)
            except (OSError, ValueError):
                return None, "preprod/manifest.json is malformed or unreadable JSON"
            if not isinstance(man, dict):
                return None, "preprod/manifest.json must be a JSON object"
            v_pm, e_pm = _pos_finite_num(man.get("target_minutes"), "preprod/manifest.json target_minutes")
            if e_pm:
                return None, e_pm
            if v_pm is not None:
                pm_t = v_pm * 60.0
    if bible_t is not None and ri_t is not None and abs(bible_t - ri_t) > 0.15:
        return None, f"TARGET_CONFLICT: story_bible target ({bible_t:.1f}s) conflicts with route_init.json ({ri_t:.1f}s)"
    if bible_t is not None:
        return bible_t, None
    if ri_t is not None:
        return ri_t, None
    if pm_t is not None:
        return pm_t, None
    return None, None


def _resolve_authored_target_s(project_dir: Optional[Path], bible: Optional[Mapping[str, Any]] = None) -> Optional[float]:
    """Resolve an authored runtime target in seconds (never raw clip-length sum `shots_manifest.target_duration_s`)."""
    val, _ = _resolve_authored_target_info(project_dir, bible)
    return val


def _read_animatic_info(project_dir: Optional[Path]) -> Tuple[Optional[float], Optional[str], Optional[str]]:
    """Return `(duration_s, sha256, error)` for `ANIMATIC/animatic_report.json` (fails closed on corrupt/invalid report)."""
    if project_dir is None:
        return None, None, None
    rp = Path(project_dir) / "ANIMATIC" / "animatic_report.json"
    if not rp.is_file():
        return None, None, None
    rsha = _sha256_safe(rp)
    try:
        doc = json.loads(rp.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None, rsha, "ANIMATIC/animatic_report.json is malformed or unreadable JSON"
    if not isinstance(doc, dict):
        return None, rsha, "ANIMATIC/animatic_report.json must be a JSON object"
    d = doc.get("duration_s")
    if isinstance(d, bool) or not isinstance(d, (int, float)) or not math.isfinite(float(d)) or float(d) <= 0:
        return None, rsha, f"ANIMATIC/animatic_report.json has invalid duration_s ({d!r})"
    return float(d), rsha, None


def _read_animatic_duration_s(project_dir: Optional[Path]) -> Optional[float]:
    dur, _, _ = _read_animatic_info(project_dir)
    return dur


def evaluate_runtime_drift_decision(
    project_dir: Optional[Path],
    shots: Sequence[Dict[str, Any]],
    bible: Optional[Mapping[str, Any]] = None,
    *,
    tolerance: float = KEPT_TOLERANCE,
    target_s_override: Optional[float] = None,
) -> Dict[str, Any]:
    """Audit G04: measure per-scene kept runtime + animatic duration vs authored target; require a fresh, hash-bound
    decision (`runtime_decision.json` or `bible.runtime_decision`) bound to manifest_sha256, target_s, and
    animatic_report_sha256 (when present) before keyframes when any measurement drifts > tolerance."""
    pdir = Path(project_dir) if project_dir is not None else None
    shot_err = _validate_runtime_shots(list(shots) if isinstance(shots, (list, tuple)) else shots)
    target_err: Optional[str] = None
    if (
        isinstance(target_s_override, (int, float))
        and not isinstance(target_s_override, bool)
        and math.isfinite(float(target_s_override))
        and float(target_s_override) > 0
    ):
        target_s: Optional[float] = float(target_s_override)
    else:
        target_s, target_err = _resolve_authored_target_info(pdir, bible)
    anim_s, anim_sha, anim_err = _read_animatic_info(pdir)
    safe_shots = [s for s in (shots or []) if isinstance(s, Mapping)] if isinstance(shots, (list, tuple)) else []
    plan = kept_runtime_estimate(safe_shots, target_s=target_s, tolerance=tolerance, animatic_s=anim_s)
    if shot_err:
        return {"ok": False, "status": "MANIFEST_SHOTS_INVALID", "detail": shot_err, "runtime_plan": plan}
    if target_err:
        st_te = "TARGET_CONFLICT" if "TARGET_CONFLICT" in target_err else "ROUTE_INIT_UNREADABLE"
        return {"ok": False, "status": st_te, "detail": target_err, "runtime_plan": plan}
    if anim_err:
        return {"ok": False, "status": "ANIMATIC_REPORT_UNREADABLE", "detail": anim_err, "runtime_plan": plan}

    # Always inspect runtime_decision.json when present (R3-H02: restage_script / corrupt decision / orphan digest hold even without target!)
    dec_doc: Optional[Dict[str, Any]] = None
    dec_src = ""
    if pdir is not None and (pdir / RUNTIME_DECISION_NAME).is_file():
        try:
            raw_d = json.loads((pdir / RUNTIME_DECISION_NAME).read_text(encoding="utf-8-sig"))
            if isinstance(raw_d, dict):
                dec_doc = raw_d
                dec_src = RUNTIME_DECISION_NAME
            else:
                return {"ok": False, "status": "DECISION_UNREADABLE", "detail": f"{RUNTIME_DECISION_NAME} must be a JSON object", "runtime_plan": plan}
        except (OSError, ValueError):
            return {"ok": False, "status": "DECISION_UNREADABLE", "detail": f"{RUNTIME_DECISION_NAME} is malformed JSON", "runtime_plan": plan}
    elif isinstance(bible, Mapping) and isinstance(bible.get("runtime_decision"), Mapping):
        dec_doc = dict(bible["runtime_decision"])
        dec_src = "story_bible.runtime_decision"

    if target_s is None or target_s <= 0:
        if dec_doc is not None:
            _ch_nt = dec_doc.get("decision").strip().lower() if isinstance(dec_doc.get("decision"), str) else ""
            _ra_nt = dec_doc.get("animatic_report_sha256").strip().lower() if isinstance(dec_doc.get("animatic_report_sha256"), str) else ""
            if _ra_nt and anim_sha is None:
                return {"ok": False, "status": "DECISION_STALE", "detail": f"{dec_src}: decision references animatic_report_sha256 but ANIMATIC/animatic_report.json is missing", "runtime_plan": plan}
            if _ch_nt == "restage_script":
                return {"ok": False, "status": "RESTAGE_REQUIRED", "detail": f"{dec_src}: decision=restage_script holds keyframes until restaged", "runtime_plan": plan}
        return {"ok": True, "status": "NO_TARGET", "detail": "no authored target_minutes / target_runtime_s", "runtime_plan": plan}

    kept_exact = float(plan.get("exact_estimate_s", plan["estimate_s"]))
    kept_drift = abs(kept_exact - target_s) > tolerance * target_s + 1e-9
    anim_drift = (anim_s is not None) and (abs(anim_s - target_s) > tolerance * target_s + 1e-9)

    if not kept_drift and not anim_drift:
        if dec_doc is not None:
            _ch_nd = dec_doc.get("decision").strip().lower() if isinstance(dec_doc.get("decision"), str) else ""
            _ra_nd = dec_doc.get("animatic_report_sha256").strip().lower() if isinstance(dec_doc.get("animatic_report_sha256"), str) else ""
            if _ra_nd and anim_sha is None:
                return {"ok": False, "status": "DECISION_STALE", "detail": f"{dec_src}: decision references animatic_report_sha256 but ANIMATIC/animatic_report.json is missing", "runtime_plan": plan}
            if _ch_nd == "restage_script":
                return {"ok": False, "status": "RESTAGE_REQUIRED", "detail": f"{dec_src}: decision=restage_script holds keyframes until restaged", "runtime_plan": plan}
        return {"ok": True, "status": "WITHIN_TARGET", "detail": f"kept={plan['estimate_s']}s vs target={target_s:.1f}s", "runtime_plan": plan}

    # Drift beyond tolerance -> require explicit, fresh, hash- & target-bound, direction-consistent decision!
    if dec_doc is None:
        return {
            "ok": False,
            "status": "UNDECIDED",
            "detail": (
                f"runtime drift exceeds {int(tolerance * 100)}% (kept={plan['estimate_s']}s"
                + (f", animatic={anim_s:.1f}s" if anim_s is not None else "")
                + f" vs target={target_s:.1f}s); record {RUNTIME_DECISION_NAME} before keyframes"
            ),
            "runtime_plan": plan,
        }
    raw_choice = dec_doc.get("decision")
    raw_by = dec_doc.get("decided_by")
    raw_reason = dec_doc.get("reason")
    choice = raw_choice.strip().lower() if isinstance(raw_choice, str) else ""
    if choice not in ("accept_shortfall", "accept_overrun", "adjust_target", "restage_script"):
        return {"ok": False, "status": "INVALID_DECISION", "detail": f"{dec_src}: invalid decision {raw_choice!r}", "runtime_plan": plan}
    if (
        not isinstance(raw_by, str)
        or not raw_by.strip()
        or not isinstance(raw_reason, str)
        or len(raw_reason.strip()) < 10
    ):
        return {"ok": False, "status": "INVALID_DECISION", "detail": f"{dec_src}: requires string decided_by and reason (>=10 chars)", "runtime_plan": plan}
    decided_by = raw_by.strip()
    if pdir is not None and (pdir / "shots_manifest.json").is_file():
        cur_msha = _sha256_safe(pdir / "shots_manifest.json")
        rec_msha = str(dec_doc.get("manifest_sha256") or "").strip().lower()
        if not rec_msha or (cur_msha and rec_msha != cur_msha.lower()):
            return {"ok": False, "status": "DECISION_STALE", "detail": f"{dec_src}: manifest_sha256 missing or stale vs current shots_manifest.json", "runtime_plan": plan}
    rec_tgt = dec_doc.get("target_s")
    if isinstance(rec_tgt, bool) or not isinstance(rec_tgt, (int, float)) or not math.isfinite(float(rec_tgt)) or abs(float(rec_tgt) - target_s) > 0.15:
        return {"ok": False, "status": "DECISION_STALE", "detail": f"{dec_src}: target_s ({rec_tgt!r}) missing or stale vs current target={target_s:.1f}s", "runtime_plan": plan}
    rec_asha = str(dec_doc.get("animatic_report_sha256") or "").strip().lower()
    if anim_sha is not None:
        if not rec_asha or rec_asha != anim_sha.lower():
            return {"ok": False, "status": "DECISION_STALE", "detail": f"{dec_src}: animatic_report_sha256 missing or stale vs current ANIMATIC/animatic_report.json", "runtime_plan": plan}
    elif rec_asha:
        return {"ok": False, "status": "DECISION_STALE", "detail": f"{dec_src}: decision references animatic_report_sha256 but ANIMATIC/animatic_report.json is missing", "runtime_plan": plan}
    if choice == "restage_script":
        return {"ok": False, "status": "RESTAGE_REQUIRED", "detail": f"{dec_src}: decision=restage_script holds keyframes until restaged", "runtime_plan": plan}
    drifting_vals: List[Tuple[str, float]] = []
    if kept_drift:
        drifting_vals.append(("kept", kept_exact))
    if anim_drift and anim_s is not None:
        drifting_vals.append(("animatic", anim_s))
    if choice == "accept_shortfall":
        bad_over = [f"{lbl}={val:.1f}s>{target_s:.1f}s" for lbl, val in drifting_vals if val >= target_s]
        if bad_over:
            return {"ok": False, "status": "DECISION_DIRECTION_MISMATCH", "detail": f"{dec_src}: accept_shortfall cannot waive overrun ({', '.join(bad_over)})", "runtime_plan": plan}
    if choice == "accept_overrun":
        bad_under = [f"{lbl}={val:.1f}s<{target_s:.1f}s" for lbl, val in drifting_vals if val <= target_s]
        if bad_under:
            return {"ok": False, "status": "DECISION_DIRECTION_MISMATCH", "detail": f"{dec_src}: accept_overrun cannot waive shortfall ({', '.join(bad_under)})", "runtime_plan": plan}
    if choice == "adjust_target":
        nt = dec_doc.get("new_target_s")
        if isinstance(nt, bool) or not isinstance(nt, (int, float)) or not math.isfinite(float(nt)) or float(nt) <= 0:
            return {"ok": False, "status": "INVALID_DECISION", "detail": f"{dec_src}: adjust_target requires positive numeric new_target_s", "runtime_plan": plan}
        nt_f = float(nt)
        if abs(kept_exact - nt_f) > tolerance * nt_f + 1e-9 or (anim_s is not None and abs(anim_s - nt_f) > tolerance * nt_f + 1e-9):
            return {"ok": False, "status": "INVALID_DECISION", "detail": f"{dec_src}: new_target_s={nt_f:.1f}s still disagrees with measured runtime by >{int(tolerance * 100)}%", "runtime_plan": plan}
    return {"ok": True, "status": "DECIDED", "detail": f"{choice} by {decided_by} ({dec_src})", "decision": dec_doc, "runtime_plan": plan}


def seg_est_s(seg: Dict[str, Any]) -> float:
    """Screen-time estimate for one segment: speech capacity 2.4 words/s, at least 1.2 s per text segment."""
    if seg.get("kind") != "text":
        return 0.0
    return max(1.2, _words(seg["text"]) / SYNTH_WORDS_PER_S)


def name_index(segments: List[Dict[str, Any]], top: int = 12) -> Dict[str, List[List[Any]]]:
    """Name-frequency scan: capitalised words that are not at a sentence start, and `in/at/to the <place>` phrases."""
    names: Dict[str, int] = {}
    places: Dict[str, int] = {}
    for seg in segments:
        if seg.get("kind") != "text":
            continue
        words = seg["text"].split()
        for i, w in enumerate(words):
            core = re.sub(r"[^A-Za-z'\-]", "", w)
            if core.endswith("'s"):
                core = core[:-2]
            if len(core) < 3 or not core[0].isupper() or core in _NAME_STOP:
                continue
            if i == 0 or _is_sentence_end(words[i - 1]):
                continue
            names[core] = names.get(core, 0) + 1
        for m in _PLACE_RE.finditer(seg["text"]):
            ph = m.group(1).lower()
            places[ph] = places.get(ph, 0) + 1

    def rank(d: Dict[str, int]) -> List[List[Any]]:
        return [[k, v] for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0])) if v >= 2][:top]

    return {"names": rank(names), "places": rank(places)}


def _enrich_chapters(chapters: List[Dict[str, Any]], segments: List[Dict[str, Any]],
                     target_minutes: Optional[float]) -> None:
    """Per chapter: segment/word counts, source and estimated screen seconds, name index and (if a target length
    is given) a time budget proportional to the chapter's estimated screen time."""
    by_ch: Dict[str, List[Dict[str, Any]]] = {}
    for seg in segments:
        by_ch.setdefault(seg["chapter_id"], []).append(seg)
    total_est = sum(seg_est_s(s) for s in segments) or 1.0
    for ch in chapters:
        segs = by_ch.get(ch["chapter_id"], [])
        est = sum(seg_est_s(s) for s in segs)
        ch["segments"] = len(segs)
        ch["words"] = sum(_words(s["text"]) for s in segs if s["kind"] == "text")
        ch["source_s"] = round(float(ch["end_s"]) - float(ch["start_s"]), 1)
        ch["est_s"] = round(est, 1)
        ch["name_index"] = name_index(segs)
        if target_minutes:
            ch["budget_s"] = round(float(target_minutes) * 60.0 * est / total_est, 1)


def chapter_summary_lines(chapters: List[Dict[str, Any]]) -> List[str]:
    out = []
    for c in chapters:
        names = ", ".join(n for n, _ in c.get("name_index", {}).get("names", [])[:5]) or "-"
        bud = f" budget {c['budget_s']:.0f}s" if c.get("budget_s") is not None else ""
        out.append(f"{c['chapter_id']} [{_fmt_t(c['start_s'])}-{_fmt_t(c['end_s'])}] {c.get('title') or ''}: "
                   f"{c['segments']} seg, {c['words']} w, est {c['est_s']:.0f}s{bud}; names: {names}")
    return out


def _write_chapter_files(pdir: Path, chapters: List[Dict[str, Any]], segments: List[Dict[str, Any]],
                         target_minutes: Optional[float]) -> None:
    """One compact file per chapter (id, time, text only) so no agent ever opens the whole source."""
    cdir = pdir / "chapters"
    cdir.mkdir(parents=True, exist_ok=True)
    glob_idx = name_index(segments, 16)
    glob_names = ", ".join(f"{n} x{k}" for n, k in glob_idx["names"]) or "-"
    glob_places = ", ".join(f"{n} x{k}" for n, k in glob_idx["places"]) or "-"
    for ch in chapters:
        segs = [s for s in segments if s["chapter_id"] == ch["chapter_id"]]
        idx = ch.get("name_index", {})
        budget = (f", TIME BUDGET {ch['budget_s']:.0f} s (film target {target_minutes:g} min)"
                  if ch.get("budget_s") is not None and target_minutes else "")
        lines = [
            f"# {ch['chapter_id']} \"{ch.get('title') or ''}\" [{_fmt_t(ch['start_s'])}-{_fmt_t(ch['end_s'])}]",
            f"segments {ch['segments']}, words {ch['words']}, estimated screen time {ch['est_s']:.0f} s{budget}",
            "chapter names: " + (", ".join(f"{n} x{k}" for n, k in idx.get("names", [])) or "-"),
            "chapter places: " + (", ".join(f"{n} x{k}" for n, k in idx.get("places", [])) or "-"),
            "film names: " + glob_names,
            "film places: " + glob_places,
            "(`>>` = new speaker turn; SOUND = sound note)",
            *_unsure_note(segs),
            "```",
            *[_seg_line(s) for s in segs],
            "```",
        ]
        (cdir / f"{ch['chapter_id']}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


_CONDENSE_RULES = """\
Rules
1. Choose which segment ids to KEEP. You never edit, merge or reword text: a segment is kept whole or dropped whole.
2. Keep the estimated screen time of the kept segments within +-10% of the TIME BUDGET (est = words / 2.4 s,
   min 1.2 s per text segment; the sum of your kept segments is what counts).
3. Keep cause and effect: every kept payoff keeps its setup; drop repetition, recaps, filler, asides and the
   viewer-address ("subscribe", "comment below"). Source order is implicit (ids ascend).
4. Keep the lines that carry the turn of each scene, and the chapter's first and last beat of action.
5. No line with a slur or a race word survives; if it carried plot, say so in story_cost.
6. `story_cost`: plot facts that the cut removes (short strings); `[]` if none.
"""


def _write_condense_tasks(pdir: Path, chapters: List[Dict[str, Any]], target_minutes: float) -> None:
    tdir = pdir / "tasks"
    tdir.mkdir(parents=True, exist_ok=True)
    for ch in chapters:
        ans = pdir / "answers" / f"condense_{ch['chapter_id']}.json"
        cfile = pdir / "chapters" / f"{ch['chapter_id']}.md"
        body = [
            f"# Condense task: {ch['chapter_id']} \"{ch.get('title') or ''}\"",
            "",
            f"Read ONLY `{cfile.as_posix()}` (one chapter; do not open the full source or other chapters).",
            "Then write ONE JSON object",
            f"`{{\"chapter_id\": \"{ch['chapter_id']}\", \"keep\": [\"L0001\", ...], \"story_cost\": [...]}}` to",
            f"`{ans.as_posix()}` (UTF-8, nothing else in the file). Do not write any other file.",
            "",
            f"TIME BUDGET for this chapter: {ch.get('budget_s', ch['est_s']):.0f} s of screen time "
            f"(film target {target_minutes:g} min; this chapter's uncut estimate {ch['est_s']:.0f} s).",
            "",
            _CONDENSE_RULES,
        ]
        (tdir / f"condense_{ch['chapter_id']}_task.md").write_text("\n".join(body) + "\n", encoding="utf-8")


def apply_condense(project_dir: Path, tolerance: float = 0.25) -> Dict[str, Any]:
    """Read `answers/condense_<CH>.json`, keep only the chosen segments and rebuild the bible + chunk tasks.

    A chapter whose answer is missing or invalid is listed in `rerun` and nothing is changed. Kept ids are stable
    (`finish` coverage then works on the kept segments only). The full list stays in `segments_full.json`."""
    project_dir = Path(project_dir).resolve()
    pdir = preprod_dir(project_dir)
    man = _read_json(_manifest_path(project_dir))
    if not man.get("target_minutes"):
        raise ValueError("prepare was run without --target-minutes: nothing to condense")
    full_path = pdir / "segments_full.json"
    segments = _read_json(full_path if full_path.is_file() else pdir / "segments.json")
    by_ch: Dict[str, List[Dict[str, Any]]] = {}
    for seg in segments:
        by_ch.setdefault(seg["chapter_id"], []).append(seg)
    rerun: List[str] = []
    errors: Dict[str, List[str]] = {}
    keep_all: set = set()
    rows: List[Dict[str, Any]] = []
    costs: Dict[str, Any] = {}
    for ch in man["chapters"]:
        cid = ch["chapter_id"]
        ans, err = _load_answer(pdir / "answers" / f"condense_{cid}.json")
        if err:
            rerun.append(cid)
            errors[cid] = [err]
            continue
        ids = {s["id"] for s in by_ch.get(cid, [])}
        keep = ans.get("keep") if isinstance(ans, dict) else None
        bad: List[str] = []
        if not isinstance(keep, list) or not keep or not all(isinstance(k, str) for k in keep):
            bad.append("`keep` must be a non-empty list of segment ids")
        else:
            unknown = [k for k in keep if k not in ids]
            if unknown:
                bad.append(f"ids not in this chapter: {unknown[:5]}")
            if len(set(keep)) != len(keep):
                bad.append("duplicate ids in keep")
        if bad:
            rerun.append(cid)
            errors[cid] = bad
            continue
        keep_set = set(keep)
        kept_est = sum(seg_est_s(s) for s in by_ch[cid] if s["id"] in keep_set)
        budget = float(ch.get("budget_s") or ch["est_s"])
        off = (kept_est - budget) / budget if budget else 0.0
        rows.append({"chapter_id": cid, "budget_s": round(budget, 1), "kept_est_s": round(kept_est, 1),
                     "off_pct": round(100 * off, 1), "kept": len(keep), "of": len(ids),
                     "within_tolerance": abs(off) <= tolerance})
        costs[cid] = (ans.get("story_cost") if isinstance(ans, dict) else None) or []
        keep_all.update(keep)
    if rerun:
        return {"ok": False, "rerun": rerun, "errors": errors}
    if not full_path.is_file():
        _write_json(full_path, segments)
    kept = [s for s in segments if s["id"] in keep_all]
    answers = pdir / "answers"
    old_answers = [p for p in list(answers.glob("chunk_*.json")) + [answers / "bible.json"] if p.is_file()]
    if old_answers:
        stale = pdir / f"answers_stale_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        stale.mkdir()
        for p in old_answers:
            shutil.move(str(p), str(stale / p.name))
    chunks, bible_task = _materialize(project_dir, pdir, kept, man["chapters"], int(man["chunk_segments"]),
                                      man["title"])
    man["chunks"] = chunks
    man["bible"] = {"task": str(bible_task), "answer": str(answers / "bible.json")}
    man["segments_total"] = len(kept)
    man["segments_text"] = sum(1 for s in kept if s["kind"] == "text")
    man["words_total"] = sum(_words(s["text"]) for s in kept if s["kind"] == "text")
    man["condensed"] = True
    total_est = sum(seg_est_s(s) for s in kept)
    report = {"ok": True, "rerun": [], "target_s": float(man["target_minutes"]) * 60.0,
              "kept_est_s": round(total_est, 1), "chapters": rows, "story_cost": costs,
              "off_tolerance": [r["chapter_id"] for r in rows if not r["within_tolerance"]],
              "segments_kept": len(kept), "segments_full": len(segments), "chunks": len(chunks)}
    man["condense"] = {k: report[k] for k in ("target_s", "kept_est_s", "off_tolerance", "segments_kept",
                                              "segments_full")}
    _write_json(_manifest_path(project_dir), man)
    _write_json(pdir / "condense_report.json", report)
    record_provenance_event(
        project_dir,
        stage="condense_apply",
        mode="manual",
        author="preprod:condense",
        source_sha256=man.get("source_sha256"),
        output_hashes={"preprod/manifest.json": _sha256_safe(_manifest_path(project_dir))},
        pending_tasks=["bible"] + [str(c["chunk_id"]) for c in chunks],
        decisions=[
            {"kind": "condense", "target": str(r["chapter_id"]), "source": "preprod.apply_condense",
             "reason": f"kept_est_s={r.get('kept_est_s')} within_tolerance={r.get('within_tolerance')}"}
            for r in rows
        ],
    )
    return report


# ------------------------------------------------------------------------------------------------ validate


def _load_answer(path: Path) -> Tuple[Optional[Any], Optional[str]]:
    if not Path(path).is_file():
        return None, "missing"
    text = Path(path).read_text(encoding="utf-8-sig").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text)
    try:
        return json.loads(text), None
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc}"


def _nonempty_str(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def validate_bible(ans: Any, chapters: List[Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    if not isinstance(ans, dict):
        return ["bible answer is not a JSON object"], warnings
    for key in ("project_title", "characters", "locations"):
        if not ans.get(key):
            errors.append(f"bible: missing {key}")
    seen: set = set()
    for c in ans.get("characters") or []:
        cid = c.get("id") if isinstance(c, dict) else None
        if not isinstance(cid, str) or not re.fullmatch(r"CHAR_[A-Z0-9_]+", cid):
            errors.append(f"bible: bad character id {cid!r}")
            continue
        if cid in seen:
            errors.append(f"bible: duplicate id {cid}")
        seen.add(cid)
        for k in ("name", "look_verbatim"):
            if not _nonempty_str(c.get(k)):
                errors.append(f"bible: {cid} missing {k}")
        if _words(c.get("look_verbatim") or "") < 25:
            warnings.append(f"bible: {cid} look_verbatim under 25 words")
        gaze = str(c.get("axis_gaze") or "")
        if "screen-left" not in gaze and "screen-right" not in gaze:
            errors.append(f"bible: {cid} axis_gaze must name screen-left or screen-right")
        if persona_mod.enabled(ans) or (ans.get("world_rules") or {}).get("craft_s2_v1") is True:
            e, w = persona_mod.issues(c)
            errors.extend(e)
            warnings.extend(w)
    for loc in ans.get("locations") or []:
        lid = loc.get("id") if isinstance(loc, dict) else None
        if not isinstance(lid, str) or not re.fullmatch(r"LOC_[A-Z0-9_]+", lid):
            errors.append(f"bible: bad location id {lid!r}")
            continue
        if lid in seen:
            errors.append(f"bible: duplicate id {lid}")
        seen.add(lid)
        if not _nonempty_str(loc.get("look_verbatim")):
            errors.append(f"bible: {lid} missing look_verbatim")
    for p in ans.get("props") or []:
        pid = p.get("id") if isinstance(p, dict) else None
        if not isinstance(pid, str) or not re.fullmatch(r"PROP_[A-Z0-9_]+", pid):
            errors.append(f"bible: bad prop id {pid!r}")
            continue
        if pid in seen:
            errors.append(f"bible: duplicate id {pid}")
        seen.add(pid)
        kws = p.get("keywords")
        if not isinstance(kws, list) or not [k for k in kws if _nonempty_str(k)]:
            errors.append(f"bible: {pid} needs keywords")
    if not ans.get("treatment"):
        warnings.append("bible: no treatment")
    if a1_fields.enabled(ans):
        errors.extend(a1_fields.bible_issues(ans))
    if _g1.enabled(ans):
        errors.extend(_g1.bible_issues(ans))
    return errors, warnings


def validate_chunk(ans: Any, chunk: Dict[str, Any], seg_by_id: Dict[str, Dict[str, Any]],
                   bible: Dict[str, Any], quoted: Optional[Set[str]] = None) -> Tuple[List[str], List[str]]:
    """Structural + semantic checks of one chunk answer. Any error rejects the chunk (re-run it only)."""
    errors: List[str] = []
    warnings: List[str] = []
    long_shots = bool(((bible or {}).get("world_rules") or {}).get("long_shots"))
    addr_on = addr_mod.enabled(bible)
    cid = chunk["chunk_id"]
    if not isinstance(ans, dict):
        return [f"{cid}: answer is not a JSON object"], warnings
    if ans.get("chunk_id") not in (None, cid):
        errors.append(f"{cid}: chunk_id is {ans.get('chunk_id')!r}")
    beats = ans.get("beats")
    if not isinstance(beats, list) or not beats:
        return errors + [f"{cid}: beats must be a non-empty list"], warnings
    chars = {c["id"] for c in bible.get("characters", [])}
    locs = {loc["id"] for loc in bible.get("locations", [])}
    props = {p["id"] for p in bible.get("props", [])}
    expected = chunk["segment_ids"]
    order = {sid: n for n, sid in enumerate(expected)}
    used: List[str] = []
    silent = 0
    for n, b in enumerate(beats, start=1):
        tag = f"{cid} beat {n}"
        if not isinstance(b, dict):
            errors.append(f"{tag}: not an object")
            continue
        if (bible.get("world_rules") or {}).get("craft_s2_v1") is True:
            if "scene_turn" in b and not isinstance(b["scene_turn"], bool):
                errors.append(f"{tag}: scene_turn must be boolean")
            for field in ("performance", "emotion"):
                if field in b and not _nonempty_str(b[field]):
                    errors.append(f"{tag}: {field} must be non-empty text")
                elif field not in b and (field == "performance" or b.get("characters_present")):
                    warnings.append(f"{tag}: CRAFT_S2_MISSING_{field.upper()}")
            primary = b.get("speaker") or next(iter(b.get("characters_present") or []), None)
            char = next((c for c in bible.get("characters", []) if c.get("id") == primary), {})
            if _nonempty_str(b.get("emotion")) and not persona_mod.emotion_behaviour(char, "", b["emotion"]):
                warnings.append(f"{tag}: EMOTION_UNKNOWN: {b['emotion']!r} is not an emotion_line key for {primary}")
        for k in ("action_summary", "opening_state", "scene_id"):
            if not _nonempty_str(b.get(k)):
                errors.append(f"{tag}: missing {k}")
        if b.get("location") not in locs:
            errors.append(f"{tag}: location {b.get('location')!r} not in bible")
        present = b.get("characters_present")
        if not isinstance(present, list) or any(c not in chars for c in present):
            errors.append(f"{tag}: characters_present {present!r} has ids not in bible")
            present = [c for c in present or [] if c in chars] if isinstance(present, list) else []
        if str(b.get("framing") or "").strip().lower() not in _FRAMING_BY_KEY:
            errors.append(f"{tag}: framing {b.get('framing')!r} not in enum")
        lists: Dict[str, List[str]] = {}
        for field in ("dialogue", "narration", "sound"):
            val = b.get(field, [])
            if val is None:
                val = []
            if not isinstance(val, list) or any(not isinstance(x, str) for x in val):
                errors.append(f"{tag}: {field} must be a list of segment ids")
                val = []
            lists[field] = val
            for sid in val:
                if sid not in order:
                    errors.append(f"{tag}: {field} id {sid} is not in this chunk")
                    continue
                kind = seg_by_id[sid]["kind"]
                if field == "sound" and kind != "sound":
                    errors.append(f"{tag}: {sid} is text, not a sound segment")
                if field != "sound" and kind == "sound":
                    errors.append(f"{tag}: {sid} is a sound segment; put it in `sound`")
        if quoted:   # quoted_speech_dialogue_v1 (ship2 S2-D2)
            waiver = b.get("quoted_speech_waiver") if isinstance(b.get("quoted_speech_waiver"), dict) else {}
            for sid in lists["narration"]:
                if sid in quoted and _nonempty_str(waiver.get(sid)):
                    warnings.append(f"{tag}: QUOTED_SPEECH_WAIVED {sid}: {str(waiver[sid])[:120]}")
                elif sid in quoted:
                    errors.append(f"{tag}: QUOTED_SPEECH_IN_NARRATION {sid}: a quoted spoken line goes in `dialogue` "
                                  "with its speaker (a narrated lead-in in the same segment is fine)")
        ids = sorted((x for x in lists["dialogue"] + lists["narration"] + lists["sound"] if x in order),
                     key=order.get)
        used.extend(ids)
        if not ids:
            silent += 1
        if lists["dialogue"]:
            spk = b.get("speaker")
            if spk not in chars:
                errors.append(f"{tag}: dialogue beat needs speaker CHAR id (got {spk!r})")
            elif spk not in present:
                errors.append(f"{tag}: speaker {spk} not in characters_present")
            if lists["narration"]:
                warnings.append(f"{tag}: dialogue and narration in one beat")
        elif b.get("speaker"):
            warnings.append(f"{tag}: speaker set on a beat without dialogue (dropped)")
        if addr_on:
            e, w = addr_mod.chunk_issues(b, sorted(chars))
            errors.extend(f"{tag}: {x}" for x in e)
            warnings.extend(f"{tag}: {x}" for x in w)
        la = b.get("listener_anchor")
        if la is not None and la not in LISTENER_ANCHORS:
            errors.append(f"{tag}: listener_anchor {la!r} not in {LISTENER_ANCHORS}")
        side = b.get("listener_side")
        if side is not None and side not in SIDES:
            errors.append(f"{tag}: listener_side {side!r} not in {SIDES}")
        if long_shots or "duration_s" in b:     # flag off and no duration_s: the old (unchecked) trim is kept as is
            for issue in ScreenplayCompiler.beat_duration_issues(b):
                errors.append(f"{tag}: {issue}")
        ps = b.get("prop_states") or {}
        if not isinstance(ps, dict) or any(k not in props or not _nonempty_str(v) for k, v in ps.items()):
            errors.append(f"{tag}: prop_states must map bible PROP ids to non-empty states")
        st = b.get("staging")
        if st is not None:
            if not isinstance(st, dict) or st.get("kind") not in STAGING_KINDS:
                errors.append(f"{tag}: staging.kind must be one of {STAGING_KINDS}")
            elif st.get("kind") == "source_action":
                errors.append(f"{tag}: staging source_action is not allowed (RED macro shape)")
    # exactly-once, in order
    dup = sorted({x for x in used if used.count(x) > 1})
    if dup:
        errors.append(f"{cid}: ids used more than once: {', '.join(dup[:8])}")
    missing = [x for x in expected if x not in set(used)]
    if missing:
        errors.append(f"{cid}: ids never used: {', '.join(missing[:12])}{' ...' if len(missing) > 12 else ''}")
    if used != sorted(used, key=order.get):
        errors.append(f"{cid}: segment ids out of source order across beats")
    voiced = len(beats) - silent
    if silent > max(2, voiced // 3):
        warnings.append(f"{cid}: {silent} silent beats for {voiced} voiced")
    if a1_fields.enabled(bible):
        errors.extend(a1_fields.chunk_issues(ans, cid, bible))
    return errors, warnings


def _bible_answer(project_dir: Path, man: Dict[str, Any]) -> Tuple[Optional[Any], Optional[str]]:
    """The bible answer, with `addressee_v1` / `persona_v1` / `a1_fields_v1` / `set_facts_guard_v1` of the existing
    story_bible.json carried into its world_rules: the flags the task text was written with also drive validation and
    the rebuild."""
    ans, err = _load_answer(resolve_preprod_path(project_dir, man["bible"]["answer"]))
    flags = _project_flags(project_dir)
    carried = {mod.FLAG: True for key, mod in (("persona", persona_mod), ("addressee", addr_mod), ("a1", a1_fields),
                                               ("set_facts_guard", set_facts_guard)) if flags[key]}
    if flags["craft_s2"]:
        carried["craft_s2_v1"] = True
    if flags["g1"]:
        carried[_g1.FLAG] = True
    if carried and isinstance(ans, dict) and isinstance(ans.get("world_rules"), dict):
        ans = {**ans, "world_rules": {**ans["world_rules"], **carried}}
    return ans, err


def validate_answers(project_dir: Path) -> Dict[str, Any]:
    """Validate bible + every chunk answer. Writes `<P>/preprod/validation.json`."""
    project_dir = Path(project_dir).resolve()
    man = _read_json(_manifest_path(project_dir))
    segments = _read_json(preprod_dir(project_dir) / "segments.json")
    seg_by_id = {s["id"]: s for s in segments}
    result: Dict[str, Any] = {"checked_at": _now_iso(), "missing": [], "rejected": {}, "warnings": [], "ok": []}
    bible, err = _bible_answer(project_dir, man)
    if err == "missing":
        result["missing"].append("bible")
    elif err:
        result["rejected"]["bible"] = [err]
    else:
        e, w = validate_bible(bible, man["chapters"])
        if e:
            result["rejected"]["bible"] = e
        else:
            result["ok"].append("bible")
        result["warnings"].extend(w)
    bible_ok = "bible" in result["ok"]
    quoted = quoted_speech_ids(segments) if _project_flags(project_dir)["quoted_speech"] else None
    for ch in man["chunks"]:
        ans, err = _load_answer(resolve_preprod_path(project_dir, ch["answer"]))
        if err == "missing":
            result["missing"].append(ch["chunk_id"])
            continue
        if err:
            result["rejected"][ch["chunk_id"]] = [err]
            continue
        if not bible_ok:
            continue
        e, w = validate_chunk(ans, ch, seg_by_id, bible, quoted=quoted)
        if e:
            result["rejected"][ch["chunk_id"]] = e
        else:
            result["ok"].append(ch["chunk_id"])
        result["warnings"].extend(w)
    result["rerun"] = result["missing"] + sorted(result["rejected"])
    _write_json(preprod_dir(project_dir) / "validation.json", result)
    return result


# --------------------------------------------------------------------------------------------------- merge


def _side(text: str) -> Optional[str]:
    t = (text or "").lower()
    has_l, has_r = "screen-left" in t, "screen-right" in t
    if has_l and not has_r:
        return "screen-left"
    if has_r and not has_l:
        return "screen-right"
    return None


def _opposite(side: Optional[str]) -> Optional[str]:
    return {"screen-left": "screen-right", "screen-right": "screen-left"}.get(side or "")


def build_story_bible(ans: Dict[str, Any], source_path: str) -> Dict[str, Any]:
    chars = []
    persona_on = persona_mod.enabled(ans)
    craft_s2 = (ans.get("world_rules") or {}).get("craft_s2_v1") is True
    for c in ans["characters"]:
        side = _side(c.get("axis_gaze")) or "screen-right"
        chars.append({
            "id": c["id"],
            "name": c["name"].strip(),
            "aliases": [a for a in c.get("aliases") or [] if _nonempty_str(a)],
            "age": str(c.get("age") or ""),
            "gender": str(c.get("gender") or ""),
            "look_verbatim": c["look_verbatim"].strip(),
            "voice_profile": c.get("voice_profile") or "calm, natural measured English voice",
            "anchor_image": f"{c['id']}.png",
            "axis_gaze": f"looking {side}",
            "wardrobe_by_chapter": {k: v for k, v in (c.get("wardrobe_by_chapter") or {}).items() if _nonempty_str(v)},
            **(persona_mod.clean(c) if persona_on else {}),   # persona_v1 (default OFF): traits / emotion_line / reaction_rules
            **({k: v for k, v in persona_mod.clean(c).items() if k == "emotion_line"}
               if craft_s2 and not persona_on else {}),
        })
    locs = []
    for loc in ans["locations"]:
        out = {"id": loc["id"], "name": loc.get("name") or loc["id"], "look_verbatim": loc["look_verbatim"].strip(),
               "set_facts": [f for f in loc.get("set_facts") or [] if _nonempty_str(f)]}
        for k in ("time_of_day_lock", "ambient_sound", "lighting_mood", "color_mood"):
            if _nonempty_str(loc.get(k)):
                out[k] = loc[k]
        locs.append(out)
    props = [{"id": p["id"], "name": p.get("name") or p["id"], "description": p.get("description") or p.get("name"),
              "keywords": [k.lower() for k in p.get("keywords") or [] if _nonempty_str(k)], "state_tracking": {}}
             for p in ans.get("props") or []]
    must = []
    for m in ans.get("must_show") or []:
        if isinstance(m, str) and m.strip():
            must.append(m.strip())
        elif isinstance(m, dict) and _nonempty_str(m.get("what")):
            must.append({k: m[k] for k in ("what", "chapter_id") if _nonempty_str(m.get(k))})
    wr = ans.get("world_rules") if isinstance(ans.get("world_rules"), dict) else {}
    world_rules = dict(wr)  # F14: every authored key (flags, content rules) survives; only these two get a default
    world_rules["visual_style"] = wr.get("visual_style") or "cinematic photorealistic 35mm film, natural film grain"
    world_rules["audio_policy"] = wr.get("audio_policy") or "native clip audio only; ambience and foley carry the room"
    if _causal.prop_holder_enabled({"world_rules": world_rules}):  # prop_holder_v1: keep the authored holder windows
        for prop, authored in zip(props, ans.get("props") or []):
            if isinstance(authored.get("holder_tracking"), dict) and authored["holder_tracking"]:
                prop["holder_tracking"] = dict(authored["holder_tracking"])
    out = {
        "project_title": ans.get("project_title") or "AI Film Project",
        "source_srt_path": source_path,
        "world_rules": world_rules,
        "characters": chars,
        "locations": locs,
        "props_ledger": props,
        "must_show": must,
    }
    if world_rules.get(_g1.FLAG) is True:   # gap_g1_v1 (default OFF): motifs reach review, props keep kind / look / state
        out["motifs"] = _g1.motif_rows(ans)
        for prop, authored in zip(props, ans.get("props") or []):
            prop.update(_g1.prop_extra(authored))
    if isinstance(ans.get("scene_drama"), dict) and ans["scene_drama"]:
        out["scene_drama"] = dict(ans["scene_drama"])
    return out


def _split_long_text(text: str) -> List[str]:
    """Split one over-long line at commas/semicolons so each piece fits a 10 s clip; text kept verbatim."""
    if ScreenplayCompiler.estimate_dialogue_timing(text)["status"] != "OVER_CAPACITY":
        return [text]
    parts = re.split(r"(?<=[,;:])\s+", text)
    out: List[str] = []
    cur = ""
    for p in parts:
        cand = f"{cur} {p}".strip()
        if cur and ScreenplayCompiler.estimate_dialogue_timing(cand)["status"] == "OVER_CAPACITY":
            out.append(cur)
            cur = p
        else:
            cur = cand
    if cur:
        out.append(cur)
    return out


def _dialogue_groups(texts: List[str]) -> List[str]:
    """Greedy grouping of verbatim sentences into lines that fit one dialogue clip."""
    pieces: List[str] = []
    for t in texts:
        pieces.extend(_split_long_text(t))
    groups: List[str] = []
    cur = ""
    for p in pieces:
        cand = f"{cur} {p}".strip()
        if cur and ScreenplayCompiler.estimate_dialogue_timing(cand)["status"] == "OVER_CAPACITY":
            groups.append(cur)
            cur = p
        else:
            cur = cand
    if cur:
        groups.append(cur)
    return groups


def _opens_with_time_cue(text: Any) -> bool:
    """A time jump opens the text ("Three hours later, ..."): the rule director_pass applies to action_summary."""
    m = _TIME_CUE.search(text) if isinstance(text, str) else None
    return bool(m and m.start() <= 24)


def _scene_continues(prev: Dict[str, Any], cur: Dict[str, Any], seg_by_id: Dict[str, Dict[str, Any]]) -> bool:
    """True when ``cur`` (first beat of a new chunk) carries on the scene of ``prev`` (last beat of the chunk before):
    same chapter and location, same flashback state, no fade / dissolve opening it and no time cue in what it shows
    (action_summary, opening_state) or in the source narration it carries."""
    if prev["_chunk"]["chapter_id"] != cur["_chunk"]["chapter_id"] or prev.get("location") != cur.get("location"):
        return False
    if bool(prev.get("is_flashback")) != bool(cur.get("is_flashback")):
        return False
    if re.search(r"fade|dissolve|time|later", str(cur.get("transition_in") or ""), re.I):
        return False
    narration = [seg_by_id[i]["text"] for i in cur.get("narration") or [] if i in seg_by_id]
    return not any(_opens_with_time_cue(t) for t in [cur.get("action_summary"), cur.get("opening_state"), *narration])


def _model_first():
    """core.preprod_director, imported late (it imports this module)."""
    try:
        from . import preprod_director
    except ImportError:  # pragma: no cover - legacy flat import path
        from core import preprod_director
    return preprod_director


def merge_answers(project_dir: Path, man: Dict[str, Any], segments: List[Dict[str, Any]],
                  flag_overrides: Optional[Dict[str, Optional[bool]]] = None
                  ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any]]:
    """Answers -> (story_bible, beats, merge_stats). Pure function of the answer files (and a flags-only seed bible).
    `flag_overrides`: world_rules keys set from the CLI (None = not given)."""
    seg_by_id = {s["id"]: s for s in segments}
    bible_ans, _ = _bible_answer(project_dir, man)
    bible = build_story_bible(bible_ans, man["source_path"])
    bible["world_rules"][ScreenplayCompiler.REQUEST_10S_KEY] = ScreenplayCompiler.request_10s_for_project(project_dir)
    bible["world_rules"][ScreenplayCompiler.DIRECTOR_PASS_KEY] = ScreenplayCompiler.director_pass_for_project(project_dir)
    beat_merge.carry_flag(project_dir, bible)
    stale_lock.carry_flag(project_dir, bible)
    _model_first().carry_flag(project_dir, bible)
    seed_rules = _seed_world_rules(project_dir)
    if seed_rules is not None:  # D2: every flag of a flags-only seed wins; remembered for the next finish
        for k in (ScreenplayCompiler.REQUEST_10S_KEY, ScreenplayCompiler.DIRECTOR_PASS_KEY):
            if k in seed_rules:
                seed_rules[k] = bool(seed_rules[k])
        man["seed_world_rules"] = {**(man.get("seed_world_rules") or {}), **seed_rules}  # a newer seed wins per key
        bible["world_rules"].update(man["seed_world_rules"])
    elif man.get("seed_world_rules"):  # a re-finish: the seed's keys stay as the current bible has them
        current = dict(man["seed_world_rules"])
        if (Path(project_dir) / "story_bible.json").is_file():
            current = _read_json(Path(project_dir) / "story_bible.json").get("world_rules") or {}
        bible["world_rules"].update({k: current[k] for k in man["seed_world_rules"] if k in current})
    for k, v in (flag_overrides or {}).items():
        if v is not None:
            bible["world_rules"][k] = bool(v)
    if man.get("seed_world_rules"):  # remembered as this finish leaves them: a flag the lead turned off is not revived
        rules = bible["world_rules"]
        man["seed_world_rules"] = {k: rules[k] for k in man["seed_world_rules"] if k in rules}
    char ={c["id"]: c for c in bible["characters"]}
    addr_on = addr_mod.enabled(bible)
    a1_on = a1_fields.enabled(bible)
    if a1_on:
        bible.update(a1_fields.bible_extra(bible_ans))
    stats: Dict[str, Any] = {"defaults": {}, "dialogue_splits": 0, "gaze_dropped": [], "staging_dropped": []}

    def bump(key: str) -> None:
        stats["defaults"][key] = stats["defaults"].get(key, 0) + 1

    src_name = Path(man["source_path"]).name
    raw: List[Dict[str, Any]] = []
    for ch in man["chunks"]:
        ans, _ = _load_answer(resolve_preprod_path(project_dir, ch["answer"]))
        entries = a1_fields.scene_entries(ans) if a1_on else {}
        for b in ans["beats"]:
            b = dict(b)
            b["_chunk"] = ch
            if a1_on:   # a1_fields_v1: this answer's `scenes` row of the beat's (chunk-local) scene_id
                b["_story"] = entries.get(b.get("scene_id"))
            raw.append(b)

    # S02: one scene id per scene. An answer's scene_id is local to its chunk; a scene cut at a chunk edge (same chapter
    # and location, no time cue, no flashback change) keeps the id of the previous chunk's last scene.
    scene_of: Dict[Tuple[str, Any], str] = {}
    prev_b: Optional[Dict[str, Any]] = None
    for b in raw:
        local = (b["_chunk"]["chunk_id"], b.get("scene_id"))
        if local not in scene_of:
            joins = (prev_b is not None and prev_b["_chunk"]["chunk_id"] != local[0]
                     and _scene_continues(prev_b, b, seg_by_id))
            scene_of[local] = (scene_of[(prev_b["_chunk"]["chunk_id"], prev_b.get("scene_id"))] if joins
                               else f"{local[0]}::{local[1]}")
        b["_scene"] = scene_of[local]
        prev_b = b
    if a1_on:
        a1_fields.attach(raw)

    # scene membership, so a listener outside the frame can still be named
    scene_cast: Dict[str, List[str]] = {}
    for b in raw:
        key = b["_scene"]
        for c in b.get("characters_present") or []:
            scene_cast.setdefault(key, [])
            if c not in scene_cast[key]:
                scene_cast[key].append(c)

    beats: List[Dict[str, Any]] = []
    seen_cast: Dict[str, List[str]] = {}   # addressee_v1: a later arrival is never the listener of an earlier line
    for b in raw:
        ch = b["_chunk"]
        dlg_ids = list(b.get("dialogue") or [])
        nar_ids = list(b.get("narration") or [])
        snd_ids = list(b.get("sound") or [])
        all_ids = sorted(dlg_ids + nar_ids + snd_ids)
        present = list(b.get("characters_present") or [])
        speaker_id = b.get("speaker") if dlg_ids else None
        earlier = list(seen_cast.get(b["_scene"], []))
        seen_cast.setdefault(b["_scene"], []).extend(present)
        base: Dict[str, Any] = {
            "chapter_id": ch["chapter_id"],
            "chapter_title": ch["chapter_title"],
            "location": b["location"],
            "scene_id": b["_scene"],
            "characters_present": present,
            "framing": _FRAMING_BY_KEY[str(b["framing"]).strip().lower()],
            "action_summary": b["action_summary"].strip(),
            "opening_state": b["opening_state"].strip(),
            "segment_ids": all_ids,
        }
        if all_ids:
            segs = [seg_by_id[i] for i in all_ids]
            cues = sorted({c for s in segs for c in s.get("cues") or []})
            base["source_start_s"] = round(min(s["start_s"] for s in segs), 2)
            base["source_end_s"] = round(max(s["end_s"] for s in segs), 2)
            ref = f"{src_name} segments {all_ids[0]}-{all_ids[-1]}"
            base["source_reference"] = ref + (f" (cues {cues[0]}-{cues[-1]})" if cues else "")
        if nar_ids:
            base["narration"] = " ".join(seg_by_id[i]["text"] for i in nar_ids)
        if snd_ids:
            base["sound_cues"] = [seg_by_id[i]["text"].strip("[]") for i in snd_ids]
        for k in ("camera_angle", "subtext", "transition_in", "transition_motivation", "scene_transition"):
            if _nonempty_str(b.get(k)):
                base[k] = b[k].strip()
        for k_caus in ("requires_beat_id", "requires_shot_id", "causal_precondition_beat_id", "causal_precondition_shot_id", "transition_bridge_for"):
            if b.get(k_caus):
                base[k_caus] = b[k_caus]
        if (bible.get("world_rules") or {}).get("craft_s2_v1") is True:
            for field in ("scene_turn", "emotion"):
                if field in b:
                    base[field] = b[field]
        elif (bible.get("world_rules") or {}).get("scene_drama_contract_v1") is True and "scene_turn" in b:
            base["scene_turn"] = b["scene_turn"]
        if (persona_mod.enabled(bible) or (bible.get("world_rules") or {}).get("craft_s2_v1") is True) \
                and _nonempty_str(b.get("performance")):
            base["performance"] = b["performance"].strip()
        if b.get("is_flashback"):
            base["is_flashback"] = True
        if a1_on:
            base.update(b["_a1"])
        if isinstance(b.get("target_trim_duration_s"), (int, float)) and b["target_trim_duration_s"] > 0:
            base["target_trim_duration_s"] = float(b["target_trim_duration_s"])
        if isinstance(b.get("duration_s"), (int, float)) and not isinstance(b["duration_s"], bool) \
                and float(b["duration_s"]) in ScreenplayCompiler.SHOT_DURATIONS_S:
            base["duration_s"] = float(b["duration_s"])
        if b.get("prop_states"):
            base["prop_states"] = dict(b["prop_states"])
        if isinstance(b.get("staging"), dict):
            base["staging"] = dict(b["staging"])

        primary = speaker_id or (present[0] if present else None)
        axis = _side(char[primary]["axis_gaze"]) if primary in char else None
        gaze = (b.get("gaze") or "").strip()
        if gaze and axis and _side(gaze) == _opposite(axis):
            stats["gaze_dropped"].append(f"{ch['chunk_id']}: '{gaze}' vs axis {axis}")
            gaze = ""

        if speaker_id:
            base["speaker"] = char[speaker_id]["name"]
            others = [c for c in present if c != speaker_id]
            scene_others = [c for c in scene_cast.get(base["scene_id"], []) if c != speaker_id]
            addressee = b.get("addressee")
            if addr_on:   # addressee_v1: one other person -> that one; 3+ with none authored -> unresolved, not guessed
                addressee, src = addr_mod.resolve(speaker_id, present, earlier, addressee)
                if src == addr_mod.ONE_OTHER:
                    bump("addressee")
                elif src == addr_mod.AMBIGUOUS:
                    stats.setdefault("addressee_ambiguous", []).append(f"{ch['chunk_id']}: {dlg_ids[0]}")
            elif not addressee:
                addressee = (others or scene_others or [None])[0]
                if addressee:
                    bump("addressee")
            anchor = b.get("listener_anchor")
            if not anchor:
                if addressee in present:
                    anchor = "VISIBLE"
                elif addressee in char:
                    anchor = "OFF_FRAME"
                else:
                    anchor = "NONE"
                bump("listener_anchor")
            side = b.get("listener_side")
            if anchor in ("OFF_FRAME", "OTS_FOREGROUND") and not side:
                side = axis or "screen-right"
                bump("listener_side")
            addr_name = char[addressee]["name"] if addressee in char else (addressee or "no one")
            if anchor == "OTS_FOREGROUND" and addressee in char:
                base["foreground_element"] = (
                    f"{addr_name}'s shoulder and the back of the head, out of focus, in the {side} foreground")
                bump("foreground_element")
            if not gaze and axis:
                gaze = f"looking {axis} toward {addr_name}" if addressee in char else f"looking {axis}"
                bump("gaze")
            if addressee or not addr_on:
                base["addressee"] = addressee
            if addr_on:   # what the subject looks at: authored, else the addressee when a bible character
                target = b.get("gaze_target")
                target = target.strip() if _nonempty_str(target) else (addressee if addressee in char else None)
                if target:
                    base["gaze_target"] = target
            base["listener_anchor"] = anchor
            if side:
                base["listener_side"] = side
            props_note = "; ".join(f"{k}: {v}" for k, v in (b.get("prop_states") or {}).items())
            who = char[speaker_id]["name"]
            if addressee or not addr_on:   # addressee_v1 unresolved: no arrow, so no reader takes "no one" as a name
                who += f" -> {addr_name}"
            base["contract"] = (
                f"{who}; listener {anchor}{' ' + side if side else ''}; "
                f"gaze {gaze or 'axis'}" + (f"; props {props_note}" if props_note else ""))
        if gaze:
            base["gaze"] = gaze

        if dlg_ids:
            lines = _dialogue_groups([seg_by_id[i]["text"] for i in dlg_ids])
            if len(lines) > 1:
                stats["dialogue_splits"] += len(lines) - 1
            for n, line in enumerate(lines):
                beat = dict(base)
                beat["dialogue"] = line
                clean_line = _spoken_line.clean_spoken_line(line)   # WP R2: the words QC scores, apart from a direction
                if clean_line:
                    beat["spoken_line"], beat["spoken_line_src"] = clean_line, _spoken_line.source_key(line)
                if n > 0:
                    if (bible.get("world_rules") or {}).get("craft_s2_v1") is True and "scene_turn" in beat:
                        beat["scene_turn"] = False   # splitting a line must not multiply its authored turn
                    addr = char.get(base.get("addressee") or "", {}).get("name") or "the listener"
                    beat["action_summary"] = (
                        f"{char[speaker_id]['name']} keeps speaking to {addr}, holding the look, hands still.")
                    beat.pop("narration", None)
                    beat.pop("sound_cues", None)
                    beat.pop("staging", None)
                    if a1_on:
                        a1_fields.strip_knowledge(beat)
                    beat["transition_in"] = "cut"
                if n < len(lines) - 1:
                    beat.pop("narration", None) if n > 0 else None
                beats.append(beat)
        else:
            beats.append(base)

    # silent beats take their time window from the neighbours
    for i, b in enumerate(beats):
        if "source_start_s" not in b:
            prev_end = next((x["source_end_s"] for x in reversed(beats[:i]) if "source_end_s" in x), 0.0)
            nxt = next((x["source_start_s"] for x in beats[i + 1:] if "source_start_s" in x), prev_end)
            b["source_start_s"] = round(prev_end, 2)
            b["source_end_s"] = round(max(prev_end, nxt), 2)
            b["source_reference"] = f"{src_name} (silent beat, picture only)"

    for n, b in enumerate(beats, start=1):
        b["beat_id"] = f"B{n:03d}"
        b["shot_id"] = f"S{n:03d}"
    beats = [{"beat_id": b.pop("beat_id"), "shot_id": b.pop("shot_id"), **b} for b in beats]

    ledger = {p["id"]: p for p in bible["props_ledger"]}
    for b in beats:
        for pid, state in (b.get("prop_states") or {}).items():
            if pid in ledger:
                ledger[pid]["state_tracking"][b["beat_id"]] = state

    # staging that fails the resolver is dropped (logged), so one bad optional direction never blocks a film
    for _ in range(3):
        try:
            _, review = plan_staging(bible, beats, include_optional=True)
        except Exception as exc:  # pragma: no cover - resolver raises only on malformed input
            stats["staging_dropped"].append(f"resolver error: {exc}")
            for b in beats:
                b.pop("staging", None)
            break
        bad = {r["source_beat_id"] for r in review if r.get("outcome") == "invalid"}
        if not bad:
            break
        for b in beats:
            if b["beat_id"] in bad and "staging" in b:
                stats["staging_dropped"].append(
                    f"{b['beat_id']}: " + next(r["reason"] for r in review if r["source_beat_id"] == b["beat_id"]))
                b.pop("staging")
    return bible, beats, stats


def coverage_check(segments: List[Dict[str, Any]], beats: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Every source segment used exactly once (by id) and its words present verbatim in the beat text."""
    used: List[str] = []
    seen_ids: set = set()
    for b in beats:
        for sid in b.get("segment_ids") or []:
            if sid not in seen_ids:  # a split dialogue beat repeats its ids
                used.append(sid)
        seen_ids.update(b.get("segment_ids") or [])
    all_ids = [s["id"] for s in segments]
    missing = [i for i in all_ids if i not in seen_ids]
    corpus = " ".join(
        " ".join(_norm_tokens(" ".join([b.get("dialogue") or "", b.get("narration") or "",
                                        " ".join(b.get("sound_cues") or [])])))
        for b in beats)
    seg_tokens = {s["id"]: _norm_tokens(s["text"].strip("[]")) for s in segments}
    seg_pos = {s["id"]: i for i, s in enumerate(segments)}

    def _in_order(part: List[str], whole: List[str]) -> bool:
        it = iter(whole)
        return all(t in it for t in part)

    def _held_by_own_beats(sid: str) -> bool:
        # a restaged beat may split one line into narration + dialogue in another order ('Then,' / '"Your daddy..."',
        # '"I know..." she said, "and..."'): the line still counts when its beats hold every word of the segments they
        # carry (multiset: a dropped word fails) and each field keeps the source word order (a word swapped between
        # or inside the lines, "He kept the farm. She sold the house.", fails)
        own = [b for b in beats if sid in (b.get("segment_ids") or [])]
        if not own:
            return False
        ids = sorted(dict.fromkeys(x for b in own for x in b.get("segment_ids") or []),
                     key=lambda x: seg_pos.get(x, len(seg_pos)))
        source = [t for x in ids for t in seg_tokens.get(x, [])]
        fields = [_norm_tokens(str(t)) for b in own
                  for t in [b.get("dialogue"), b.get("narration"), *(b.get("sound_cues") or [])] if t]
        if Counter(source) - Counter(t for f in fields for t in f):
            return False
        return all(_in_order(f, source) for f in fields)

    text_missing = []
    for s in segments:
        toks = seg_tokens[s["id"]]
        if toks and " ".join(toks) not in corpus and not _held_by_own_beats(s["id"]):
            text_missing.append(s["id"])
    dialogue_segments = sum(1 for b in beats for _ in [0] if b.get("dialogue"))
    return {
        "segments_total": len(all_ids),
        "segments_used": len(seen_ids & set(all_ids)),
        "missing_ids": missing,
        "text_missing_ids": text_missing,
        "dialogue_beats": dialogue_segments,
        "passed": not missing and not text_missing,
    }


# ---------------------------------------------------------------------------------------------- rating


def _rx(words: str) -> re.Pattern:
    return re.compile(r"\b(?:" + words + r")\b", re.I)


_SMALL_OBJ = (r"keys?|coins?|glass(?:es)?|tickets?|pens?|pencils?|cards?|cash|bills|banknotes?|money|envelopes?|"
              r"letters?|notes?|needles?|cups?|mugs?|bottles?|wallets?|lighters?|cigarettes?|matches|watch|"
              r"necklace|ring|rings|buttons?|screws?|bolts?|zippers?|spoons?|forks?|knife|phone|smartphone|"
              r"remote|photo|photograph|paper|papers|documents?|contract|check|cheque|receipt|badge|chips?|dice|"
              r"cards")
_HAND_VERB = (r"picks? up|picking up|pick up|hands? over|handing over|hands? (?:him|her|them)|passes|passing|"
              r"flips?|flipping|unlocks?|unlocking|inserts?|inserting|twists?|twisting|pulls? out|takes? out|"
              r"slides? (?:across|over)|fumbles?|fumbling|grips?|gripping|holds? up|holding up|holds?|holding|"
              r"clutch(?:es|ing)?|turns? over|opens? the|unfolds?|unfolding|tears?|tearing|rips?|signs?|signing|"
              r"writes?|writing|types?|typing|dials?|dialing|taps? (?:the|on)|scrolls?|counts?|counting|"
              r"pockets?|tucks?|places? (?:the|a)|sets? down|puts? down|lays? down|offers?|accepts?|takes the")

RED_RULES: List[Tuple[str, re.Pattern]] = [
    ("pouring", _rx(r"pour(?:s|ed|ing)?")),
    ("counting", _rx(r"count(?:s|ing)? (?:out |the )?(?:money|cash|bills|coins|notes)")),
    ("readable text", _rx(r"(?:reads?|reading) (?:the |a )?(?:sign|label|letter|note|screen|text|message|headline)|"
                          r"text (?:on|that) |words? on the|screen (?:shows|reads)|sign (?:says|reads)|"
                          r"headline|written on")),
    ("released object falls", _rx(r"(?:drops?|dropping|dropped|lets? (?:it |the \w+ )?(?:fall|go|slip)|"
                                  r"falls? from (?:his|her|their) hand|slips? from (?:his|her|their)|releases?)")),
    ("mechanism stops part way", _rx(r"half[- ]open|halfway (?:open|closed|down|up)|part way|stops? mid")),
    ("body enters fixed gap", _rx(r"squeez(?:es|ing) (?:through|into|between)|crawls? (?:into|under|through)|"
                                  r"climbs? (?:through|into the (?:window|vent|car))|slides? (?:into|under)")),
]
AMBER_RULES: List[Tuple[str, re.Pattern]] = [
    ("walks in/out", _rx(r"walks?|walking|enters?|entering|exits?|exiting|strides?|steps? (?:in|out|into|"
                         r"forward|back|away|toward|towards|closer)|approaches|runs?|running|leaves|arrives?")),
    ("sit/stand", _rx(r"sits? down|sitting down|stands? up|standing up|rises|gets? up|kneels?|kneeling|"
                      r"crouch(?:es)?|lies? down|sits on|stands from")),
    ("door", _rx(r"doors?|gates?")),
    ("places a large object", _rx(r"(?:carries|carrying|lifts?|lifting|drags?|pushes) (?:a |the )?"
                                  r"(?:box|crate|bag|sack|chair|table|bale|bucket|suitcase|body)")),
    ("turns toward partner", _rx(r"turns? (?:to|toward|towards|around|away)|spins?|swivels?")),
    ("crowd", _rx(r"crowd|audience|onlookers|spectators|people (?:watch|cheer|laugh|gasp)")),
    ("throw/toss", _rx(r"throws?|tossed|tosses|tossing|thrown|flings?|hurls?")),
]
_TWO_BODY = _rx(r"shoves?|shoving|pushes|pushing|grabs?|grabbing|hugs?|hugging|embraces?|punch(?:es|ing)?|"
                r"hits?|strikes?|slaps?|shakes? (?:his|her|their)? ?hands?|handshake|wrestles?|tackles?|"
                r"kicks?|pulls? (?:him|her|them)|drags? (?:him|her|them)|kiss(?:es)?|swings? at|blocks?|"
                r"dodges?|ducks?|lunges?|catches? (?:his|her) (?:fist|arm|wrist)")
_OFFSCREEN_TURN = _rx(r"(?:turns?|looks?|glances?|stares?) (?:\w+ )?(?:to|toward|towards|at|into|out at) "
                      r"(?:the )?(?:crowd|audience|off-?screen|someone off|camera|lens|room)")
_HAND_ON = re.compile(r"\b(?:hand|hands|palm|palms|fingers|fingertips|fist)\b[^.;]{0,40}?\b(?:on|resting on|rests on|"
                      r"around|gripping|grips|holding|holds|clutching|over)\b[^.;]{0,30}", re.I)
_NO_HANDS = re.compile(r"hands? (?:empty|still|at (?:his|her|their) sides?|down|below the (?:bottom )?frame|"
                       r"out of frame|in (?:his|her|their) pockets?)|empty hands|hands below|no hands", re.I)
_DIGITS = re.compile(r"\d")


def _strip_no_hand_phrases(text: str) -> str:
    return _NO_HANDS.sub(" ", text or "")


# WP R5 step 1 (world_rules.preprod_patch_per_beat_v1; default OFF, only JSON true): the director patch is judged per
# beat (preprod_director), a must_show item survives the RED retries and the rule restage, and a pronoun object of a
# hand ("hand rests flat on it") resolves to the pinned prop it names (b5 B002 entered the director round AMBER).
PATCH_PER_BEAT_KEY = "preprod_patch_per_beat_v1"


def patch_per_beat_enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(PATCH_PER_BEAT_KEY) is True


# contact prepositions only: "holds it" names the hand's own pose ("closes his hand into a fist and holds it")
_HAND_ON_PRONOUN = re.compile(r"\b(?:hand|hands|palm|palms|fingers|fingertips|fist)\b[^.;]{0,40}?"
                              r"\b(?:on|onto|upon|around|over)\s+(?P<pron>it|them)\b", re.I)
_SENTENCE = re.compile(r"[^.!?]+[.!?]*")
# an object named between the prop and the pronoun ("He pulls up a chair and rests his hand on it") takes the reference
_ARTICLE_NP = re.compile(r"\b(?:a|an|the)\s+((?:(?!(?:and|or|on|onto|upon|in|into|with|of|at|to|by|from|under|over|"
                         r"beside|near|while|as)\b)[a-z][\w'-]*\s*){1,4})", re.I)


def _last_keyword(text: str, prop_kw: List[str]) -> Optional[Tuple[int, str]]:
    best: Optional[Tuple[int, str]] = None
    for k in prop_kw:
        for m in re.finditer(rf"\b{re.escape(k)}\b", text):
            if best is None or m.end() > best[0]:
                best = (m.end(), k)
    return best


def _pronoun_prop(text: str, other: str, prop_kw: List[str]) -> Optional[str]:
    """A hand on "it" / "them" whose antecedent is a pinned prop: "<hand phrase> (it = <keyword>)", else None. The
    antecedent is the nearest ledger keyword before the pronoun in its own sentence; else in an earlier sentence of the
    same field, or (the field names no prop) in the beat's other picture field - only when every object the pronoun's
    sentence names before it is also named there (the same thing described twice, not a new object)."""
    low, other_low = text.lower(), other.lower()
    for m in _HAND_ON_PRONOUN.finditer(low):
        pos = m.start("pron")
        sent = next((s for s in _SENTENCE.finditer(low) if s.start() <= pos < s.end()), None)
        s0 = sent.start() if sent else 0
        prefix = low[s0:pos]
        own = _last_keyword(prefix, prop_kw)
        if own:
            return f"{text[m.start():m.end()]} ({m.group('pron')} = {own[1]})"
        ctx = low[:s0] if _last_keyword(low[:s0], prop_kw) else (other_low if not _last_keyword(low, prop_kw) else "")
        hit = _last_keyword(ctx, prop_kw) if ctx else None
        if not hit:
            continue
        named = [[w for w in np.group(1).split() if len(w) >= 3] for np in _ARTICLE_NP.finditer(prefix)]
        if all(not ws or any(re.search(rf"\b{re.escape(w)}\b", ctx) for w in ws) for ws in named):
            return f"{text[m.start():m.end()]} ({m.group('pron')} = {hit[1]})"
    return None


_HAND_CLAUSE = re.compile(r"\b(?:hand|hands|palm|palms|finger|fingers|fingertips|fist|fists|knuckles|grip|grips|"
                          r"gripping)\b", re.I)


def must_show_plain(what: str) -> str:
    """A must_show item without its hand clauses ("..., under Andre's scarred hand" -> "..."): what a static insert
    can show with no hands in frame. Clauses are split at commas / semicolons; empty when every clause holds a hand."""
    parts = re.split(r"([,;])", str(what or ""))
    keep: List[str] = []
    for i in range(0, len(parts), 2):
        clause = parts[i]
        if clause.strip() and not _HAND_CLAUSE.search(clause):
            keep.append((parts[i - 1] if keep and i else "") + clause)
    return "".join(keep).strip().rstrip(",;.").strip()


def must_show_insert(what: str) -> Tuple[str, str]:
    """(action_summary, opening_state) of a static insert of a must_show item: the item at rest, no hands, no
    readable print (WP R5 step 1)."""
    plain = must_show_plain(what)
    return (f"Insert: {plain}, at rest in view, untouched; any print on it too small to read; no hands in frame.",
            f"{plain}, at rest, no hands in frame.")


def _names_a_character(text: str, bible: Mapping[str, Any]) -> bool:
    for c in bible.get("characters") or []:
        name = str(c.get("name") or "").strip()
        for n in {name, name.split(" ")[0] if name else ""}:
            if len(n) >= 3 and re.search(rf"\b{re.escape(n)}\b", text):
                return True
    return False


def _must_show_restage(b: Dict[str, Any], beats: List[Dict[str, Any]], bible: Dict[str, Any]
                       ) -> Optional[Tuple[Dict[str, Any], str]]:
    """WP R5 step 1: a RED beat that is the best carrier of a must_show item becomes a static insert of the item
    (framing Insert, no hands, no readable print) instead of a face / empty-set frame-out that drops it. Only when the
    item without its hand clauses names no character (the insert shows nobody), the insert is not RED, and every
    must_show item covered before stays covered. Returns (fields, note) or None (today's restage)."""
    try:
        from . import preprod_review as _R
    except ImportError:  # pragma: no cover - legacy flat import path
        from core import preprod_review as _R
    if not bible.get("must_show"):
        return None
    cover = _R._must_show_cover(beats, bible)
    bid = b.get("beat_id")
    item = next(((i, c) for i, c in enumerate(cover) if c["covers"] and c["covers"][0][0] == bid), None)
    if item is None:
        return None
    i, c = item
    plain = must_show_plain(c["what"])
    if not plain or _names_a_character(plain, bible):
        return None
    action, opening = must_show_insert(c["what"])
    fields = {"framing": "Insert", "action_summary": action, "opening_state": opening}
    cand = {k: v for k, v in b.items() if k != "staging"}
    cand.update(fields)
    if rate_shot(dict(cand), bible)["level"] == "RED":
        return None
    after = _R._must_show_cover([cand if x is b else x for x in beats], bible)
    if any(old["covers"] and not new["covers"] for old, new in zip(cover, after)):
        return None
    return fields, f"static insert of must_show [{i}] (item in view at rest, hands out of frame, no readable print)"


def rate_shot(shot: Dict[str, Any], bible: Dict[str, Any]) -> Dict[str, Any]:
    """Rule rating of one compiled shot (generability.md). Returns {level, reasons[], takes}."""
    reasons: List[Dict[str, str]] = []
    action = shot.get("action_summary") or ""
    opening = shot.get("opening_state") or ""
    pre_act = shot.get("pre_action") or ""
    stage_kind = (shot.get("staging") or {}).get("kind")
    present = shot.get("characters_present") or []
    prop_kw = sorted({k.lower() for p in bible.get("props_ledger", []) for k in p.get("keywords") or [] if k},
                     key=len, reverse=True)
    per_beat = patch_per_beat_enabled(bible)

    def add(level: str, phase: str, family: str, evidence: str) -> None:
        reasons.append({"level": level, "phase": phase, "family": family, "evidence": evidence.strip()[:160]})

    if stage_kind == "source_action":
        add("RED", "action", "source_action macro (hand on prop)", action)
    bp = kf_staging.body_part_only(shot) if stage_kind != "state_insert" else None
    if bp:  # D17: a body-part-only frame (shins and feet) is restored to a full figure by the image-to-video model
        add(bp["level"], "opening", "body-part-only frame" if bp["level"] == "RED" else "hands/eyes-only frame",
            bp["evidence"])
    phase_pairs = [("action", action), ("opening", opening)]
    if pre_act:
        phase_pairs.append(("pre_action", pre_act))
    for phase, text in phase_pairs:
        clean = _strip_no_hand_phrases(text)
        for fam, rx in RED_RULES:
            m = rx.search(clean)
            if m:
                add("RED", phase, fam, m.group(0))
        clean_hv = re.sub(r"^\s*insert\s*:\s*", "", clean, flags=re.I)
        hv = re.search(rf"\b(?:{_HAND_VERB})\b[^.;]{{0,30}}?\b(?:{_SMALL_OBJ})\b", clean_hv, re.I)
        if hv and stage_kind != "state_insert":
            add("RED", phase, "hands on small object", hv.group(0))
        for m in _HAND_ON.finditer(clean):
            frag = m.group(0).lower()
            hit = next((k for k in prop_kw if re.search(rf"\b{re.escape(k)}\b", frag)), None)
            if hit:
                add("RED", phase, "hand rests on pinned prop", m.group(0))
                break
        if per_beat and not any(x["family"] == "hand rests on pinned prop" and x["phase"] == phase for x in reasons):
            pron = _pronoun_prop(clean, _strip_no_hand_phrases(opening if phase == "action" else action), prop_kw)
            if pron:
                add("RED", phase, "hand rests on pinned prop", pron)
    clean_action = _strip_no_hand_phrases(action)
    if _OFFSCREEN_TURN.search(clean_action):
        add("UNKNOWN", "action", "turn/look toward off-screen person or crowd", _OFFSCREEN_TURN.search(clean_action).group(0))
    for fam, rx in AMBER_RULES:
        m = rx.search(clean_action)
        if m:
            add("AMBER", "action", fam, m.group(0))
    if len(present) >= 2:
        m = _TWO_BODY.search(clean_action)
        if m:
            add("AMBER", "action", "two people with a body action", m.group(0))
    if shot.get("dialogue") and _DIGITS.search(shot["dialogue"]):
        add("AMBER", "dialogue", "number must be heard", _DIGITS.search(shot["dialogue"]).string[:60])
    if stage_kind == "state_insert":
        add("GREEN", "action", "state_insert without hands", action)

    level = "GREEN"
    for r in reasons:
        if LEVEL_RANK[r["level"]] > LEVEL_RANK[level]:
            level = r["level"]
    takes = TAKES_BY_LEVEL[level]
    if shot.get("dialogue") and level != "RED":
        takes = max(2, takes)
    return {"level": level, "reasons": reasons, "takes": takes, "rated_by": RULES_RATER}


def rating_level(raw: Any) -> str:
    """The level of a generability value (a bare string or {"level": ...}); "" when missing or not a known level."""
    level = str((raw.get("level") if isinstance(raw, dict) else raw) or "").strip().upper()
    return level if level in LEVEL_RANK else ""


def rate_manifest(manifest: Dict[str, Any], bible: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {s["shot_id"]: rate_shot(s, bible) for s in manifest.get("shots", [])}


RULES_RATER = "preprod-rules/1"
_RATED_FIELDS = ("action_summary", "opening_state", "pre_action", "framing", "staging", "characters_present", "dialogue")


def keep_ratings(project_dir: Path, manifest: Dict[str, Any], bible: Dict[str, Any]) -> bool:
    """D1: a plain re-compile must not drop the generability ratings `preprod finish` wrote (every shot then reads
    RATING_MISSING). When the manifest about to be replaced was rated by the preprod rules, each shot of the new one is
    rated again by the same rules, never below the rating its beat carries. A rating someone else set is kept only while
    the fields it rated are unchanged. A never-rated project is left exactly as compiled. True = ratings written."""
    try:
        old = json.loads((Path(project_dir) / "shots_manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    old_shots = {s.get("shot_id"): s for s in (old.get("shots") or []) if isinstance(s, dict)}

    def by_rules(r: Any) -> bool:
        return isinstance(r, dict) and r.get("rated_by") == RULES_RATER and bool(rating_level(r))

    if not any(by_rules(s.get("generability")) for s in old_shots.values()):
        return False
    ratings: Dict[str, Dict[str, Any]] = {}
    for s in manifest.get("shots") or []:
        before = old_shots.get(s["shot_id"]) or {}
        prev, beat = before.get("generability"), s.get("generability")
        foreign = (isinstance(prev, dict) and bool(rating_level(prev)) and not by_rules(prev)
                   and not str(prev.get("source") or "").startswith("beat"))
        if foreign and all(before.get(k) == s.get(k) for k in _RATED_FIELDS):
            r = prev
        else:
            r = rate_shot(s, bible)
            level = rating_level(beat)
            if level and LEVEL_RANK[level] > LEVEL_RANK[r["level"]]:
                why = {"level": level, "phase": "beat", "family": "rating carried by the beat",
                       "evidence": str(beat.get("reason") or "")[:160]}
                r = {**r, "level": level, "takes": TAKES_BY_LEVEL[level], "reasons": [*r["reasons"], why]}
        ratings[s["shot_id"]] = s["generability"] = r
    manifest["generability_summary"] = _count_levels(ratings)
    return True


def _source_beat_id(shot: Dict[str, Any]) -> str:
    st = shot.get("staging") or {}
    return st.get("source_beat_id") or str(shot.get("beat_id") or "").split("__")[0]


# WP-MF2 (world_rules.mf_pipeline_v2; default OFF, only JSON true): fixes of the model-first loop - a director-added
# `__mf_` beat is restaged as itself, prop windows of its parent do not leak into it, the review fingerprint carries the
# code version, and one beat / segment never holds two speakers' turns.
MF2_KEY = _causal.MF2_KEY


def mf2_enabled(bible: Optional[Mapping[str, Any]]) -> bool:
    rules = (bible or {}).get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get(MF2_KEY) is True


def _restage_beat_id(shot: Dict[str, Any], by_id: Mapping[str, Any], mf2: bool) -> str:
    """The beat a RED shot is restaged on. A director-added `__mf_` beat (bridge / split / merge) is a real beat of
    beats.json: with MF2 on it is restaged as itself, never through its parent (whose design it does not share)."""
    own = str(shot.get("beat_id") or "")
    if mf2 and "__mf_" in own and "__dp_" not in own and own in by_id and not (shot.get("staging") or {}).get("source_beat_id"):
        return own
    return _source_beat_id(shot)


# the beat fields the rule restage rewrites; a patch that wrote one of them protects the beat from it (WP P)
RESTAGE_FIELDS = ("action_summary", "opening_state", "framing", "staging")


def restage_red(beats: List[Dict[str, Any]], manifest: Dict[str, Any], ratings: Dict[str, Dict[str, Any]],
                bible: Dict[str, Any], cinematic_cutaways: bool, allow_tighten: bool = True,
                frozen: Any = (), patched: Any = (), skipped: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Rule restage of RED beats (option 1/4 of generability.md): frame the hands and the prop out, carry the
    action by off-screen sound, keep the face. A `source_action` becomes a `state_insert` (cutaways on and a
    ledger state exists) or `omit`. The original design is kept in `restage_from`. Returns the change log.

    `allow_tighten=False` (opt-in projects, Owner rule: never tighten a framing): the face restage keeps a framing that
    is already looser than a Medium Close-up and only moves the hands and the prop out of view.
    `frozen` = beat ids with an approved still or take: they are never restaged (an approved shot is not rewritten).
    `patched` = beat ids a replayed director / lens patch wrote (`preprod_director.finish_hook` records them): the model already
    decided their content, so code never rewrites them (WP P, B012); a beat that stays RED is raised by the review
    (RED_SHOT_OPEN) for the next model round. Skipped patched ids are appended to `skipped` when given."""
    by_id = {b["beat_id"]: b for b in beats}
    char_by_name = {c["name"]: c for c in bible.get("characters", [])}
    char_by_id = {c["id"]: c for c in bible.get("characters", [])}
    ledger = {p["id"]: p for p in bible.get("props_ledger", [])}
    log: List[Dict[str, Any]] = []
    done: set = set()
    mf2 = mf2_enabled(bible)
    per_beat = patch_per_beat_enabled(bible)
    for shot in manifest.get("shots", []):
        r = ratings.get(shot["shot_id"]) or {}
        if r.get("level") != "RED":
            continue
        bid = _restage_beat_id(shot, by_id, mf2)
        b = by_id.get(bid)
        if not b or bid in done or bid in frozen:
            continue
        if bid in patched:
            if skipped is not None and bid not in skipped:
                skipped.append(bid)
            continue
        done.add(bid)
        fams = sorted({x["family"] for x in r["reasons"] if x["level"] == "RED"})
        before = {k: b.get(k) for k in RESTAGE_FIELDS}
        # G09/H04: use shared semantic matcher from preprod_review so restage never silently drops must_show evidence
        from . import preprod_review as _rv_ms
        before_pic = f"{b.get('action_summary') or ''} {b.get('opening_state') or ''}"
        covered_before = []
        for ms_it in bible.get("must_show") or []:
            ms_w = ms_it.get("what", "") if isinstance(ms_it, dict) else str(ms_it)
            mt = _rv_ms._must_show_tokens(ms_w)
            if not mt:
                continue
            r_pre, mism_pre = _rv_ms._must_show_beat_matches(ms_w, mt, before_pic)
            if r_pre >= 0.5 and mism_pre is None:
                covered_before.append((ms_w, mt))
        st = b.get("staging") or {}
        if st.get("kind") == "source_action":
            pid = st.get("prop_id")
            if cinematic_cutaways and pid in ledger and ledger[pid]["state_tracking"].get(bid):
                b["staging"] = {"kind": "state_insert", "purpose": "restaged RED source_action: show the state, "
                                "no hands", "source_field": "action_summary",
                                "source_excerpt": b["action_summary"], "prop_id": pid}
                choice = "state_insert"
            else:
                b["staging"] = {"kind": "omit", "purpose": "restaged RED source_action: cut around it",
                                "source_field": "action_summary", "source_excerpt": b["action_summary"]}
                choice = "omit (cut around)"
        elif per_beat and (ms := _must_show_restage(b, beats, bible)):
            # WP R5: an object insert of a must_show carrier (not a character framing, so allow_tighten does not
            # apply); the face / empty-set restage below would drop the item
            b.pop("staging", None)
            b.update(ms[0])
            choice = ms[1]
        else:
            spk = char_by_name.get(b.get("speaker") or "")
            cid = (spk or {}).get("id") or next(iter(b.get("characters_present") or []), None)
            c = char_by_id.get(cid or "", {})
            name = c.get("name") or "The character"
            side = _side(c.get("axis_gaze")) or "screen-right"
            obj = "the object"
            for p in ledger.values():
                if any(re.search(rf"\b{re.escape(k)}\b", (b.get("action_summary") or "").lower())
                       for k in p.get("keywords") or []):
                    obj = f"the {p.get('name') or p['id']}"
                    break
            if cid and "body-part-only frame" in fams:  # D17: widen to the whole figure, never a crop of a body part
                b["framing"] = "Low-angle Medium Wide Shot"
                b["action_summary"] = (f"Low angle at ground level: {name} stands whole in frame from head to feet, "
                                       f"still, weight shifting once; the feet are part of the full figure, not the "
                                       f"frame.")
                b["opening_state"] = (f"{name} standing, whole body in frame from head to feet, arms down, mouth "
                                      f"closed, eyes looking {side}.")
                b.pop("staging", None)
                choice = "widen to the whole figure (body-part-only frame is RED)"
            elif cid and not allow_tighten and _tightness(b.get("framing")) < _TIGHTNESS["MCU"]:
                b["action_summary"] = (
                    f"{name}'s face carries the moment; the hands and {obj} stay out of view, the action heard only "
                    f"as a soft off-screen sound. {name} looks {side}, breathing once.")
                b["opening_state"] = (f"{name} in frame, hands out of view, eyes looking {side}, mouth closed.")
                b.pop("staging", None)
                choice = "frame-out kept at the beat's own size (hands and prop out of view, off-screen sound)"
            elif cid:
                b["framing"] = "Medium Close-up"
                b["action_summary"] = (
                    f"{name}'s face carries the moment; the hands and {obj} stay below the bottom frame edge, "
                    f"the action heard only as a soft off-screen sound. {name} looks {side}, breathing once.")
                b["opening_state"] = (f"{name} framed chest-up, hands below the bottom frame edge, eyes looking "
                                      f"{side}, mouth closed.")
                b.pop("staging", None)
                choice = "frame-out (face, hands and prop below frame, off-screen sound)"
            else:
                loc = b.get("location") or "the set"
                if allow_tighten or _tightness(b.get("framing")) > _TIGHTNESS["WS"]:
                    b["framing"] = "Wide Shot"           # (a looser framing is kept when tightening is not allowed)
                b["action_summary"] = (f"The empty set of {loc} holds still; the action is heard off-screen "
                                       f"only, no hands and no moving object in frame.")
                b["opening_state"] = "Empty set, nothing moving, no hands in frame."
                b.pop("staging", None)
                choice = "empty set + off-screen sound"
        b.setdefault("restage_from", []).append({**before, "level": "RED", "families": fams})
        b["restage_note"] = choice
        dropped_ms: List[str] = []
        for ms_w, mt in covered_before:
            still_cov = any(
                _rv_ms._must_show_beat_matches(
                    ms_w, mt, f"{ob.get('action_summary') or ''} {ob.get('opening_state') or ''}"
                )[0] >= 0.5
                and _rv_ms._must_show_beat_matches(
                    ms_w, mt, f"{ob.get('action_summary') or ''} {ob.get('opening_state') or ''}"
                )[1] is None
                for ob in beats
            )
            if not still_cov:
                dropped_ms.append(ms_w)
        if dropped_ms:
            b["restage_dropped_must_show"] = dropped_ms
        log.append({
            "beat_id": bid,
            "shot_id": shot["shot_id"],
            "families": fams,
            "restage": choice,
            **({"dropped_must_show": dropped_ms} if dropped_ms else {}),
        })
    return log


# ---------------------------------------------------------------------------------------------- finish


def _guard_overwrite(project_dir: Path, name: str, man: Dict[str, Any], force: bool) -> None:
    """Never write over an authored beats.json / story_bible.json: only over a file preprod wrote itself."""
    path = project_dir / name
    if not path.is_file() or force:
        return
    if name == "story_bible.json" and _seed_world_rules(project_dir) is not None:
        return   # D3: a flags-only seed holds nothing authored to lose
    written = (man.get("written") or {}).get(name)
    if written and written == _sha256(path):
        return
    raise FileExistsError(f"{path} exists and was not written by preprod; pass --force to overwrite it")


def _write_review_md(path: Path, manifest: Dict[str, Any], ratings: Dict[str, Dict[str, Any]],
                     beats_by_id: Dict[str, Dict[str, Any]]) -> None:
    rows = ["# Generability review (preprod rules, auto)", "",
            "Rated by code from `references/generability.md` families; review AMBER/UNKNOWN before stills.", "",
            "| shot_id | level | phase/reason | evidence | restage chosen | cap | Owner exception |",
            "|---|---|---|---|---|---|---|"]
    for s in manifest.get("shots", []):
        r = ratings[s["shot_id"]]
        worst = [x for x in r["reasons"] if x["level"] == r["level"]] or r["reasons"]
        reason = "; ".join(f"{x['phase']}: {x['family']}" for x in worst) or "faces/looks/dialogue (no risk family)"
        ev = "; ".join(x["evidence"] for x in worst)[:120].replace("|", "/")
        b = beats_by_id.get(_source_beat_id(s), {})
        rows.append(f"| {s['shot_id']} | {r['level']} | {reason} | {ev or '-'} | {b.get('restage_note') or '-'} | "
                    f"{r['takes']} takes | - |")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


_SCORE_WORD_RE = re.compile(r"\b(?:score|music|soundtrack|underscore)\b", re.I)


def score_line(audio_policy: Any) -> str:
    """Treatment 'Score' line derived from `world_rules.audio_policy` (D9): native-audio only means no score."""
    pol = str(audio_policy or "").strip()
    if not pol:
        return ""
    from .master_assembler import MasterAssembler  # the wording the mix itself reads as "no music"
    if MasterAssembler._NO_MUSIC_RE.search(pol) or (re.search(r"\bnative\b", pol, re.I) and not _SCORE_WORD_RE.search(pol)):
        return "Score: none. Native clip audio only (audio_policy); ambience and foley carry the room."
    return f"Score: as the audio policy states: {pol}"


def _write_treatment(path: Path, bible_ans: Dict[str, Any]) -> None:
    t = bible_ans.get("treatment") or {}
    if not t:
        return
    sound = score_line((bible_ans.get("world_rules") or {}).get("audio_policy"))
    if sound.startswith("Score: none") and t.get("restraint_rules"):
        # a rule that talks about a score contradicts a native-audio-only policy: keep the policy, drop the rule
        t = {**t, "restraint_rules": [r for r in t["restraint_rules"] if not _SCORE_WORD_RE.search(str(r))]}
    lines = [f"# Treatment — {bible_ans.get('project_title', '')}", "",
             f"**Theme:** {t.get('theme', '')}", "", f"**Value at stake:** {t.get('value_at_stake', '')}", ""]
    if t.get("emotional_curve"):
        lines += ["## Emotional curve", *[f"- {x.get('chapter_id', '')}: {x.get('note', '')}" if isinstance(x, dict)
                                          else f"- {x}" for x in t["emotional_curve"]], ""]
    if t.get("motifs"):
        lines += ["## Motifs", *[f"- {x.get('motif', '')}: plant {x.get('plant', '')} -> payoff {x.get('payoff', '')}"
                                 if isinstance(x, dict) else f"- {x}" for x in t["motifs"]], ""]
    if t.get("restraint_rules"):
        lines += ["## Restraint rules", *[f"- {x}" for x in t["restraint_rules"]], ""]
    if sound:
        lines += ["## Sound", f"- {sound}", ""]
    if t.get("climax_beats"):
        lines += ["## Climax beats", f"- {', '.join(str(x) for x in t['climax_beats'])}", ""]
    lines += ["```json", json.dumps(t, indent=2, ensure_ascii=False), "```"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _warning_codes(warnings: List[str]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for w in warnings:
        code = re.match(r"[A-Z0-9_]+", w)
        key = code.group(0) if code else "OTHER"
        out[key] = out.get(key, 0) + 1
    return out


def finish(project_dir: Path, audio_mode: str = "native_drama", cinematic_cutaways: bool = False,
           force: bool = False, max_restage_rounds: int = 2,
           flag_overrides: Optional[Dict[str, Optional[bool]]] = None, _mode: str = "manual") -> Tuple[int, Dict[str, Any]]:
    """Machine step 2. Returns (exit_code, report). Exit: 0 ok, 2 missing answers, 3 rejected answers,
    4 coverage hole, 5 compile/bible error, 6 (world_rules.stale_lock_v1) locked beats keep stale staging: files are
    written, `stale_locked_beats` in the report lists them (`cli unlock-stale`)."""
    t_all = time.perf_counter()
    project_dir = Path(project_dir).resolve()
    pdir = preprod_dir(project_dir)
    man = _read_json(_manifest_path(project_dir))
    segments = _read_json(pdir / "segments.json")
    phases: Dict[str, float] = {}
    report: Dict[str, Any] = {"schema_version": SCHEMA_VERSION, "project_dir": str(project_dir),
                              "finished_at": _now_iso(), "phases_s": phases,
                              "finish_args": {"audio_mode": audio_mode, "cinematic_cutaways": cinematic_cutaways}}

    def save(code: int) -> Tuple[int, Dict[str, Any]]:
        phases["finish_total"] = round(time.perf_counter() - t_all, 3)
        report["exit_code"] = code
        _write_json(project_dir / "preprod_report.json", report)
        _raw_in: Dict[str, Optional[str]] = {"bible.json": _sha256_safe(resolve_preprod_path(project_dir, man["bible"]["answer"]))}
        for _c_p in man.get("chunks") or []:
            _raw_in[str(_c_p.get("chunk_id") or "chunk")] = _sha256_safe(resolve_preprod_path(project_dir, _c_p["answer"]))
        _decs: List[Dict[str, Any]] = []
        for _rk, _rv in (report.get("validation", {}).get("rejected") or {}).items():
            _decs.append({"kind": "validation_reject", "target": str(_rk), "source": "preprod.finish", "reason": "; ".join(str(x) for x in (_rv or [])[:3])})
        for _rs in (report.get("restaged") or []):
            if isinstance(_rs, dict):
                _decs.append({"kind": "restage_red", "target": str(_rs.get("beat_id") or _rs.get("shot_id") or ""), "source": "preprod.restage_red", "reason": str(_rs.get("reason") or _rs.get("change") or "RED restage")})
        if report.get("director_pass"):
            _decs.append({"kind": "director_pass", "target": "beats", "source": "director_wiring.direct", "reason": str(report["director_pass"])})
        record_provenance_event(
            project_dir,
            stage="finish",
            mode=_mode,
            author="preprod:finish",
            source_sha256=man.get("source_sha256"),
            input_hashes=_raw_in,
            output_hashes={
                "story_bible.json": _sha256_safe(project_dir / "story_bible.json"),
                "beats.json": _sha256_safe(project_dir / "beats.json"),
                "shots_manifest.json": _sha256_safe(project_dir / "shots_manifest.json"),
            },
            pending_tasks=list(report.get("validation", {}).get("rerun") or []),
            decisions=_decs,
            extra={"exit_code": code},
        )
        return code, report

    t = time.perf_counter()
    val = validate_answers(project_dir)
    phases["validate"] = round(time.perf_counter() - t, 3)
    report["validation"] = {"ok": len(val["ok"]), "missing": val["missing"], "rejected": val["rejected"],
                            "warnings": val["warnings"][:50], "rerun": val["rerun"]}
    if val["missing"] and not val["rejected"]:
        return save(2)
    if val["rejected"] or val["missing"]:
        return save(3)

    # agent phase: from the end of prepare to the newest answer file
    answer_files = [resolve_preprod_path(project_dir, man["bible"]["answer"])] + [
        resolve_preprod_path(project_dir, c["answer"]) for c in man["chunks"]]
    mtimes = [p.stat().st_mtime for p in answer_files]
    bible_mtime = mtimes[0]
    phases["prepare"] = man.get("prepare_s")
    phases["agents_bible_est"] = round(max(0.0, bible_mtime - man["prepared_epoch"]), 1)
    phases["agents_chunks_est"] = round(max(0.0, max(mtimes[1:]) - bible_mtime), 1)
    phases["agents_total_est"] = round(max(0.0, max(mtimes) - man["prepared_epoch"]), 1)

    t = time.perf_counter()
    bible, beats, mstats = merge_answers(project_dir, man, segments, flag_overrides)
    phases["merge"] = round(time.perf_counter() - t, 3)
    report["merge"] = mstats

    # 3B: opt-in beat consolidation (world_rules.beat_merge_v2 + muse_request_10s), before the coverage check so the
    # check sees the merged list. Any failure is an error here and in preflight, never a silent fallback.
    merge_resumed = False   # WP P: the replay below then runs on beats that already carry the accepted patches
    if beat_merge.enabled(bible):
        t = time.perf_counter()
        try:
            frozen = director_wiring.frozen_beat_ids(project_dir, beats)
            merge_rep = None
            if frozen and _previously_merged(project_dir):
                # approved shots exist on a merged list: a new merge would renumber or re-cut them, so the existing
                # merged beats.json is resumed as it is (and its merge report is left alone)
                existing = director_wiring._read_json(project_dir / "beats.json")
                existing = existing.get("beats") if isinstance(existing, dict) else existing
                if not isinstance(existing, list) or not existing:
                    raise director_wiring.DirectorPassError(
                        "stills or takes exist and the project was merged before, but beats.json cannot be resumed")
                beats = existing
                merge_resumed = True
                # reconcile the report from the resumed list so preflight sees a valid one (never a stale error / gap)
                merge_rep = beat_merge.reconcile_report(
                    beats, director_wiring._read_json(project_dir / beat_merge.REPORT_NAME))
                beat_merge.write_report(project_dir, merge_rep)
                report["beat_merge"] = {"state": "resumed", "beats_after": len(beats),
                                        **{k: merge_rep[k] for k in ("beats_before", "merges_by_type", "refusals")}}
            else:
                # a scene may now span chunks (S02) but a merged beat must not: the beat keeps its chunk
                chunk_of = {sid: c["chunk_id"] for c in man["chunks"] for sid in c["segment_ids"]}
                beat_chunk = {b["beat_id"]: chunk_of.get((b.get("segment_ids") or [None])[0]) for b in beats}
                beats, merge_rep = beat_merge.merge_beats(beats, bible, frozen_beat_ids=frozen, audio_mode=audio_mode,
                                                          chunk_of=beat_chunk)
                beat_merge.write_report(project_dir, merge_rep)
        except Exception as exc:  # noqa: BLE001
            report["error"] = f"beat merge failed: {exc}"
            report["beat_merge"] = {"error": str(exc)}
            (project_dir / beat_merge.REPORT_NAME).write_text(
                json.dumps({"schema_version": beat_merge.SCHEMA_VERSION, "error": str(exc)}, indent=2), encoding="utf-8")
            return save(5)
        if merge_rep is not None:
            report["beat_merge"] = {k: merge_rep[k] for k in ("beats_before", "beats_after", "merges_by_type", "refusals")}
            if merge_rep.get("state"):
                report["beat_merge"]["state"] = merge_rep["state"]
        phases["beat_merge"] = round(time.perf_counter() - t, 3)

    # WP-MF (world_rules.model_first_preprod_v1): directing flags + the accepted director/lens patches, replayed in
    # order on the merged beats. A patch that no longer applies stops here (never a silent skip).
    mf = _model_first()
    if mf.enabled(bible):
        t = time.perf_counter()
        prev_rep = _read_json(project_dir / "preprod_report.json") if merge_resumed and (
            project_dir / "preprod_report.json").is_file() else {}
        bible, beats, report["model_first"] = mf.finish_hook(project_dir, bible, beats, segments)
        phases["model_first"] = round(time.perf_counter() - t, 3)
        if report["model_first"].get("error"):
            report["error"] = report["model_first"]["error"]
            return save(5)
        if merge_resumed:
            # WP P: a resumed merged beats.json already holds the patches, so their replay changes nothing there; the
            # beats the previous finish recorded as model-written stay protected
            prev_ids = ((prev_rep if isinstance(prev_rep, dict) else {}).get("model_first") or {}).get(
                "patched_beat_ids") or ()
            ids = {str(b.get("beat_id")) for b in beats}
            report["model_first"]["patched_beat_ids"] = sorted(
                set(report["model_first"].get("patched_beat_ids") or ()) | ({str(x) for x in prev_ids} & ids))

    cov = coverage_check(segments, beats)
    report["coverage"] = cov
    if not cov["passed"]:
        return save(4)

    try:
        _guard_overwrite(project_dir, "beats.json", man, force)
        _guard_overwrite(project_dir, "story_bible.json", man, force)
    except FileExistsError as exc:
        report["error"] = str(exc)
        return save(5)

    bible_path = project_dir / "story_bible.json"
    beats_path = project_dir / "beats.json"

    def write_inputs() -> None:
        _write_json(bible_path, bible)
        _write_json(beats_path, beats)
        man.setdefault("written", {})
        man["written"]["story_bible.json"] = _sha256(bible_path)
        man["written"]["beats.json"] = _sha256(beats_path)
        _write_json(_manifest_path(project_dir), man)

    # 3B: the directed candidate is built ONCE here (never re-run by a recompile, never read back from a stale file); the
    # restage loop works on it and beats.directed.json is written once from the final list.
    dp_on = director_wiring.enabled(bible)
    # WP P: beats a replayed director / lens patch wrote are the model's decision, never rewritten by the template
    patched_ids = set((report.get("model_first") or {}).get("patched_beat_ids") or ()) if mf.enabled(bible) else set()
    work: List[Dict[str, Any]] = beats
    pass_report: Optional[Dict[str, Any]] = None
    resumed = False
    dp_frozen: Dict[str, str] = {}
    if dp_on:
        t = time.perf_counter()
        dp_frozen = director_wiring.frozen_beat_ids(project_dir, beats)
        directed, dstate = director_wiring.read_directed(project_dir, beats, bible)
        old = director_wiring._read_json(project_dir / director_wiring.REPORT_NAME)
        sha = director_wiring.beats_sha256(beats)
        if directed is not None and stale_lock.outdated(project_dir, bible, beats):
            directed = None   # D33, flag on: a beat that was unlocked is rebuilt from its source, not resumed
        if directed is not None and any(str(b.get("beat_id")) in patched_ids and str(b.get("beat_id")) not in dp_frozen
                                        and b.get("restage_note") for b in directed):
            directed = None   # WP P: a model-patched beat was templated by an older finish: rebuild it from the patch
        if (directed is not None and isinstance(old, dict) and not old.get("error") and old.get("source_sha256") == sha
                and old.get("inputs_sha256") == director_wiring.inputs_sha256(bible)):
            # a rerun on an unchanged source whose report is valid for the saved file: the directed list is
            # authoritative (frozen beats and fills come from it verbatim, nothing is re-directed); a changed restage
            # may still rewrite it below. A missing / failed / mismatched report is never resumed over (it would leave
            # a preflight blocker behind): the pass is rebuilt with the frozen beats and fills kept verbatim.
            resumed = True
            work = directed
            pass_report = {**old, "source_sha256": sha}
            report["director_pass"] = {"state": "resumed", "beats": len(work)}
        else:
            try:
                pass_report = director_wiring.direct(
                    bible, beats, dp_frozen, director_wiring.previous_for_rebuild(project_dir, beats, dp_frozen),
                    source_same=director_wiring.source_unchanged(project_dir, beats))
            except director_wiring.DirectorPassError as exc:
                report["error"] = str(exc)
                report["director_pass"] = {"error": str(exc)}
                director_wiring.write_error(project_dir, str(exc), director_wiring.beats_sha256(beats))
                return save(5)
            work = pass_report["beats"]
            report["director_pass"] = {"added": len(pass_report["added"]), "adjusted": len(pass_report["adjusted"]),
                                       "findings_after": len(pass_report["findings_after"])}
        phases["director_pass"] = round(time.perf_counter() - t, 3)

    def compile_once() -> Dict[str, Any]:
        _, _, m = ScreenplayCompiler.compile_project_dir(
            project_dir, story_bible_path=bible_path, beats_path=beats_path, audio_mode=audio_mode,
            strict_bible=True, cinematic_cutaways=cinematic_cutaways,
            beats=work if dp_on else None)
        return m

    write_inputs()
    (preprod_dir(project_dir) / "review" / "applied_patches.json").unlink(missing_ok=True)  # D8: beats are fresh again
    bible_ans, _ = _load_answer(resolve_preprod_path(project_dir, man["bible"]["answer"]))
    treat_ans = _g1.treatment_answer(bible_ans, bible) if _g1.enabled(bible) else bible_ans   # F04: checked motifs
    _write_treatment(project_dir / "treatment.md", {**treat_ans, "world_rules": bible["world_rules"]})
    t = time.perf_counter()
    try:
        manifest = compile_once()
    except (StoryBibleError, ValueError, KeyError) as exc:
        report["error"] = f"compile failed: {exc}"
        return save(5)
    phases["compile_1"] = round(time.perf_counter() - t, 3)

    t = time.perf_counter()
    ratings = rate_manifest(manifest, bible)
    phases["rate_1"] = round(time.perf_counter() - t, 3)
    levels_before = _count_levels(ratings)
    restage_log: List[Dict[str, Any]] = []
    restage_skipped: List[str] = []
    t_restage = 0.0
    t_recompile = 0.0
    for _ in range(max_restage_rounds):
        if not any(r["level"] == "RED" for r in ratings.values()):
            break
        t = time.perf_counter()
        changes = restage_red(work, manifest, ratings, bible, cinematic_cutaways,
                              allow_tighten=not (dp_on or bible["world_rules"].get(ScreenplayCompiler.REQUEST_10S_KEY)),
                              frozen=dp_frozen, patched=patched_ids, skipped=restage_skipped)
        t_restage += time.perf_counter() - t
        if not changes:
            break
        restage_log.extend(changes)
        write_inputs()
        t = time.perf_counter()
        manifest = compile_once()
        ratings = rate_manifest(manifest, bible)
        t_recompile += time.perf_counter() - t
    phases["restage"] = round(t_restage, 3)
    phases["recompile_rate"] = round(t_recompile, 3)
    if dp_on and pass_report is not None and (not resumed or restage_log):
        director_wiring.write_directed(project_dir, work, pass_report)

    for s in manifest["shots"]:
        s["generability"] = ratings[s["shot_id"]]
    manifest["generability_summary"] = _count_levels(ratings)
    manifest_path = project_dir / "shots_manifest.json"
    text = json.dumps(manifest, indent=2, ensure_ascii=False)
    with film_ledger_lock(project_dir):
        manifest_path.write_text(text, encoding="utf-8")
    _write_review_md(project_dir / "generability_review.md", manifest, ratings, {b["beat_id"]: b for b in work})

    # Finding 7 / G04: plan runtime per chapter AND per scene_id (dialogue/action/silence) + animatic contrast.
    budgets = {c["chapter_id"]: c["budget_s"] for c in man.get("chapters") or [] if c.get("budget_s")}
    target_s = float(man["target_minutes"]) * 60.0 if man.get("target_minutes") else _resolve_authored_target_s(project_dir, bible)
    report["runtime_plan"] = kept_runtime_estimate(
        manifest["shots"], target_s, budgets, animatic_s=_read_animatic_duration_s(project_dir),
    )
    if report["runtime_plan"]["warning"]:
        report.setdefault("warnings", []).append(report["runtime_plan"]["warning"])

    chars_in_beats = {c for b in beats for c in b.get("characters_present") or []}
    report.update({
        "counts": {
            "segments": len(segments), "chunks": len(man["chunks"]), "beats": len(beats),
            "shots": manifest["total_shots"], "characters": len(bible["characters"]),
            "characters_on_screen": len(chars_in_beats), "locations": len(bible["locations"]),
            "props": len(bible["props_ledger"]), "must_show": len(bible["must_show"]),
            "dialogue_beats": sum(1 for b in beats if b.get("dialogue")),
            "narration_beats": sum(1 for b in beats if b.get("narration")),
            "silent_beats": sum(1 for b in beats if not b.get("dialogue") and not b.get("narration")),
            "target_duration_s": manifest.get("target_duration_s"),
            "source_end_s": man.get("story_end_s"),
        },
        "levels_before_restage": levels_before,
        "levels_final": manifest["generability_summary"],
        "restaged": restage_log,
        "restage_skipped_patched": restage_skipped,
        "compile": {"coverage_warnings": _warning_codes(manifest.get("coverage_warnings") or []),
                    "bible_warnings": len(manifest.get("bible_warnings") or []),
                    "staging_review": len(manifest.get("staging_review") or [])},
        "remaining": [
            {"shot_id": s["shot_id"], "level": ratings[s["shot_id"]]["level"],
             "reasons": [f"{x['phase']}: {x['family']}" for x in ratings[s["shot_id"]]["reasons"]
                         if x["level"] == ratings[s["shot_id"]]["level"]]}
            for s in manifest["shots"] if ratings[s["shot_id"]]["level"] != "GREEN"],
        "outputs": {"story_bible": str(bible_path), "beats": str(beats_path), "manifest": str(manifest_path),
                    "review": str(project_dir / "generability_review.md"),
                    "treatment": str(project_dir / "treatment.md")},
    })
    stale = stale_lock.locked(project_dir, bible, beats) if dp_on else []
    try:
        from . import effective_profile as _eff_prof
        _eff_prof.write_effective_profile(project_dir)
    except OSError:
        pass
    if stale:   # D33: compile succeeded but a frozen beat keeps staging its source no longer says
        report["stale_locked_beats"] = stale
        return save(6)
    return save(0)


def _previously_merged(project_dir: Path) -> bool:
    """True when the project's current beats.json already holds a merged beat (a rerun must not re-cut it)."""
    try:
        data = json.loads((project_dir / "beats.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    beats = data.get("beats") if isinstance(data, dict) else data
    return any(isinstance(b, dict) and b.get("merged_from") for b in beats or [])


def _count_levels(ratings: Dict[str, Dict[str, Any]]) -> Dict[str, int]:
    out = {k: 0 for k in ("GREEN", "AMBER", "UNKNOWN", "RED")}
    for r in ratings.values():
        level = rating_level(r) or "UNRATED"   # a shot with no rating is counted, never a crash
        out[level] = out.get(level, 0) + 1
    return out


# ---------------------------------------------------------------------------------------- status / runner


def status(project_dir: Path) -> Dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    man = _read_json(_manifest_path(project_dir))
    val_path = preprod_dir(project_dir) / "validation.json"
    val = _read_json(val_path) if val_path.is_file() else {}
    tasks = [("bible", resolve_preprod_path(project_dir, man["bible"]["task"]),
              resolve_preprod_path(project_dir, man["bible"]["answer"]))] + [
        (c["chunk_id"], resolve_preprod_path(project_dir, c["task"]),
         resolve_preprod_path(project_dir, c["answer"])) for c in man["chunks"]]
    rows = []
    for name, task, ans in tasks:
        state = "answered" if ans.is_file() else "pending"
        if name in (val.get("rejected") or {}):
            state = "rejected" if ans.is_file() else "pending"
        rows.append({"task": name, "state": state, "task_file": str(task), "answer_file": str(ans),
                     "errors": (val.get("rejected") or {}).get(name, [])[:5]})
    ledger = read_provenance_ledger(project_dir)
    prov_summary = dict(ledger.get("summary") or {})
    if ledger.get("corrupted"):
        prov_summary["corrupted"] = True
        prov_summary["error"] = ledger.get("error")
    return {
        "project_dir": str(project_dir),
        "chunks": len(man["chunks"]),
        "segments": man["segments_total"],
        "words": man["words_total"],
        "tasks": rows,
        "provenance": prov_summary,
    }


# --------------------------------------------------------------------------------------------------- waves
# A fan-out of many agents at once drains the shared 5-hour usage limit (farmer25: 10 parallel agents). The plan is
# therefore: the bible, then ONE probe unit, then waves of `wave_size` units. State lives in answer files plus
# `preprod/checkpoint.json`, so a run that hits the limit stops cleanly and resumes with the same command.

DEFAULT_WAVE_SIZE = 4
_LIMIT_RX = re.compile(
    r"usage limit|5-hour limit|hit your limit|rate[_ ]?limit|\b429\b|quota (exceeded|exhausted)", re.I)


def is_usage_limit_error(err: Any) -> bool:
    """True when an agent/API error text or exception is a usage-limit / rate-limit stop."""
    return bool(_LIMIT_RX.search(str(err or "")))


def _answered_ok(project_dir: Path, name: str, answer: str) -> bool:
    """A task counts as done when its answer file exists and the last validation did not reject it."""
    if not resolve_preprod_path(project_dir, answer).is_file():
        return False
    val_path = preprod_dir(project_dir) / "validation.json"
    if val_path.is_file():
        try:
            return name not in (_read_json(val_path).get("rejected") or {})
        except ValueError:
            return True
    return True


def stage_units(project_dir: Path, kind: str) -> List[Dict[str, Any]]:
    """Units of one fan-out stage: [{name, tasks: [{task, answer}], done}]. A unit is done when all its answer
    files exist (chunks: and were not rejected by the last validation)."""
    project_dir = Path(project_dir).resolve()
    man = _read_json(_manifest_path(project_dir))
    pdir = preprod_dir(project_dir)
    units: List[Dict[str, Any]] = []
    if kind == "chunks":
        for c in man["chunks"]:
            units.append({"name": c["chunk_id"], "tasks": [{
                "task": str(resolve_preprod_path(project_dir, c["task"])),
                "answer": str(resolve_preprod_path(project_dir, c["answer"]))}]})
    elif kind == "condense":
        for ch in man["chapters"]:
            cid = ch["chapter_id"]
            units.append({"name": cid, "tasks": [{
                "task": str(resolve_preprod_path(project_dir, pdir / "tasks" / f"condense_{cid}_task.md")),
                "answer": str(resolve_preprod_path(project_dir, pdir / "answers" / f"condense_{cid}.json"))}]})
    elif kind == "review":
        st_path = pdir / "review" / "review_state.json"
        if not st_path.is_file():
            raise FileNotFoundError("no lens tasks yet: run `preprod review` first")
        by_ch: Dict[str, List[Dict[str, Any]]] = {}
        for t in _read_json(st_path)["lens_tasks"]:
            by_ch.setdefault(t["chapter_id"], []).append({
                "task": str(resolve_preprod_path(project_dir, t["task"])),
                "answer": str(resolve_preprod_path(project_dir, t["answer"]))})
        units = [{"name": ch, "tasks": ts} for ch, ts in by_ch.items()]
    else:
        raise ValueError(f"unknown stage kind: {kind}")
    for u in units:
        u["done"] = all(_answered_ok(project_dir, u["name"], t["answer"]) for t in u["tasks"])
    return units


def plan_waves(project_dir: Path, kind: str = "chunks", wave_size: int = DEFAULT_WAVE_SIZE,
               limit_hit: Optional[str] = None, _mode: str = "manual") -> Dict[str, Any]:
    """Build (or refresh) the resumable wave plan of one stage and write `preprod/checkpoint.json`.
    Order: [bible] -> probe (1 unit, only while nothing is answered yet) -> waves of `wave_size` units. Units already
    answered are skipped, so re-running after a usage-limit stop resumes where it stopped."""
    project_dir = Path(project_dir).resolve()
    wave_size = max(1, int(wave_size))
    man = _read_json(_manifest_path(project_dir))
    if kind == "chunks":
        axis_mod.inject_axis(project_dir)  # briefs carry the bible's screen axis, never the agent's guess (L48)
    units = stage_units(project_dir, kind)
    pending = [u for u in units if not u["done"]]
    waves: List[Dict[str, Any]] = []
    if kind == "chunks" and not _answered_ok(project_dir, "bible", man["bible"]["answer"]):
        waves.append({"wave": "bible", "units": ["bible"],
                      "tasks": [{"task": str(resolve_preprod_path(project_dir, man["bible"]["task"])),
                                 "answer": str(resolve_preprod_path(project_dir, man["bible"]["answer"]))}]})
    queue = list(pending)
    if queue and len(queue) == len(units):  # nothing answered yet: one probe shows answer shape and cost first
        u = queue.pop(0)
        waves.append({"wave": "probe", "units": [u["name"]], "tasks": u["tasks"]})
    n = 0
    for i in range(0, len(queue), wave_size):
        grp = queue[i:i + wave_size]
        n += 1
        waves.append({"wave": f"W{n}", "units": [u["name"] for u in grp],
                      "tasks": [t for u in grp for t in u["tasks"]]})
    for w in waves:
        for t in w["tasks"]:
            axis_mod.rebase_task_brief(project_dir, Path(t["task"]))
    cp_path = preprod_dir(project_dir) / "checkpoint.json"
    prev: Dict[str, Any] = {}
    if cp_path.is_file():
        try:
            prev = _read_json(cp_path)
        except ValueError:
            prev = {}
    limit = ({"hit_at": _now_iso(), "message": str(limit_hit)[:300]} if limit_hit
             else (prev.get("usage_limit") if pending and prev.get("stage") == kind else None))
    cp = {"schema_version": SCHEMA_VERSION, "stage": kind, "wave_size": wave_size,
          "done": [u["name"] for u in units if u["done"]], "pending": [u["name"] for u in pending],
          "waves": waves, "next_wave": waves[0] if waves else None, "updated": _now_iso(), "usage_limit": limit}
    _write_json(cp_path, cp)
    record_provenance_event(
        project_dir,
        stage="waves_plan",
        mode=_mode,
        author="preprod:plan_waves",
        source_sha256=man.get("source_sha256"),
        pending_tasks=list(cp["pending"]),
        decisions=([{"kind": "usage_limit_stop", "target": kind, "source": "preprod.plan_waves", "reason": str(limit_hit)[:200]}] if limit_hit else []),
        extra={"kind": kind, "done": cp["done"]},
    )
    return cp


def _parse_llm_output(out: Any) -> Any:
    if isinstance(out, (dict, list)):
        return out
    text = str(out).strip()
    m = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if m:
        text = m.group(1)
    start = text.find("{")
    end = text.rfind("}")
    return json.loads(text[start:end + 1] if start >= 0 and end > start else text)


def run_with_callable(project_dir: Path, llm_callable: Callable[[str], Any], max_workers: int = 8,
                      only: Optional[List[str]] = None, wave_size: Optional[int] = None) -> Dict[str, Any]:
    """Answer the tasks with any `llm_callable(prompt) -> dict | JSON str` (e.g. a Gemini/API client).
    The bible runs first; chunk prompts get the bible answer appended. `only` limits to named tasks (re-run).
    With `wave_size`, unanswered chunks run as one probe, then waves of that size; a usage-limit error stops the
    run after the current wave, writes `checkpoint.json` and returns `stopped="usage_limit"` (call again to resume)."""
    project_dir = Path(project_dir).resolve()
    man = _read_json(_manifest_path(project_dir))
    timings: Dict[str, float] = {}
    bible_answer = resolve_preprod_path(project_dir, man["bible"]["answer"])
    if (only is None or "bible" in only) and not (wave_size and only is None and _answered_ok(
            project_dir, "bible", man["bible"]["answer"])):
        t = time.perf_counter()
        prompt = axis_mod.rebase_task_text(
            project_dir, resolve_preprod_path(project_dir, man["bible"]["task"]).read_text(encoding="utf-8"))
        _write_json(bible_answer, _parse_llm_output(llm_callable(prompt)))
        timings["bible"] = round(time.perf_counter() - t, 3)
    bible_text = bible_answer.read_text(encoding="utf-8")
    axis_mod.inject_axis(project_dir)

    def one(ch: Dict[str, Any]) -> Tuple[str, float, Optional[str]]:
        t0 = time.perf_counter()
        prompt = axis_mod.rebase_task_text(
            project_dir, resolve_preprod_path(project_dir, ch["task"]).read_text(encoding="utf-8")) + (
            f"\n\nSTORY BIBLE ({bible_answer.as_posix()})\n```json\n{bible_text}\n```\n"
            "Reply with the JSON object only.\n")
        try:
            _write_json(resolve_preprod_path(project_dir, ch["answer"]), _parse_llm_output(llm_callable(prompt)))
            return ch["chunk_id"], round(time.perf_counter() - t0, 3), None
        except Exception as exc:  # one failed chunk is re-run alone later
            return ch["chunk_id"], round(time.perf_counter() - t0, 3), str(exc)

    todo = [c for c in man["chunks"] if only is None or c["chunk_id"] in only]
    if wave_size and only is None:
        todo = [c for c in todo if not _answered_ok(project_dir, c["chunk_id"], c["answer"])]
    errors: Dict[str, str] = {}
    stopped: Optional[str] = None
    batches = [todo]
    if wave_size:
        w = max(1, int(wave_size))
        first = 1 if (todo and len(todo) == len(man["chunks"])) else 0   # probe only while nothing is answered
        batches = ([todo[:1]] if first else []) + [todo[i:i + w] for i in range(first, len(todo), w)]
    t = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        for k, batch in enumerate(batches):
            tw = time.perf_counter()
            for cid, dt, err in pool.map(one, batch):
                timings[cid] = dt
                if err:
                    errors[cid] = err
            if wave_size:
                timings["wave_probe" if (k == 0 and first) else f"wave_{k + 1 - first}"] = round(time.perf_counter() - tw, 3)
            if any(is_usage_limit_error(e) for e in errors.values()):
                stopped = "usage_limit"
                break
    timings["chunks_wall"] = round(time.perf_counter() - t, 3)
    out: Dict[str, Any] = {"timings_s": timings, "errors": errors}
    if wave_size:
        cp = plan_waves(project_dir, "chunks", wave_size,
                        limit_hit=next((e for e in errors.values() if is_usage_limit_error(e)), None),
                        _mode="auto")
        out["checkpoint"] = {"done": len(cp["done"]), "pending": cp["pending"]}
    if stopped:
        out["stopped"] = stopped
    caller_name = getattr(llm_callable, "__name__", type(llm_callable).__name__)
    record_provenance_event(
        project_dir,
        stage="run_callable",
        mode="auto",
        author=f"callable:{caller_name}",
        source_sha256=man.get("source_sha256"),
        input_hashes={
            "bible.json": _sha256_safe(bible_answer),
            **{str(c["chunk_id"]): _sha256_safe(resolve_preprod_path(project_dir, c["answer"])) for c in man["chunks"]},
        },
        pending_tasks=list((out.get("checkpoint") or {}).get("pending") or list(errors.keys())),
        decisions=[
            {"kind": "auto_task_error", "target": str(ek), "source": f"callable:{caller_name}", "reason": str(ev)[:200]}
            for ek, ev in errors.items()
        ],
        extra={"stopped": stopped, "answered_chunks": len(timings)},
    )
    return out
