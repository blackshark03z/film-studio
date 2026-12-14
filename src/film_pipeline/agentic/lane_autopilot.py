"""WP-S1 part 3: ``lane autopilot`` - one film, stills then video, in bounded rounds of ``lane run``.

The autopilot is a plain process (no model): it writes one ``LaneRunner`` plan per round, reads the evidence the lane
leaves (``kf_check.json`` per stills job, ``qc_audit_report.json`` per video shot), promotes passed stills, routes
defects through ``CausalRepairRouter``, reconciles held takes and stops with a named reason. It never sends outside
a round plan, never re-sends over a held slot, never deletes a still (it moves it aside) and never quarantines an
account. All state is in ``<film_root>/_autopilot/<run_id>/autopilot_state.json`` (atomic writes), so a crash resumes
the exact round plan that was running. Exit 0 = every item PASS + a clean final full audit + clear custody.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from film_pipeline.agentic import lane_ledger
from film_pipeline.agentic import lane_runner as LR
from film_pipeline.agentic.causal_repair import CausalRepairRouter
from film_pipeline.agentic.lane_jobs import MAX_SLOTS as SLOTS_MAX, NON_BLOCKING_CHILD_STATES, sha256_file
from film_pipeline.agentic import spec_takes as SP
from film_pipeline.agentic import takes_policy as TP
from film_pipeline.agentic import vision_runner
from film_pipeline.agentic import wave_scheduler as WS
from studio_face import take_drift

SCHEMA = 2
STATE_REV = 2   # 2: video items carry done_no_ev (F2); an older state with processed rows is not resumed
SIGNED = "agent:autopilot (delegated by owner-khoikk03, OWNER_POLICY.md)"
def _same_window(a: Any, b: Any, tol: float = 0.011) -> bool:
    """Two [in, out] windows (s) equal within the QC record's 2-decimal rounding; anything unreadable is not equal."""
    try:
        return len(a) == 2 and len(b) == 2 and all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))
    except (TypeError, ValueError):
        return False


# WP SO2 (world_rules.inrun_judge_v1): a release by the in-run judge is signed as the delegated tech-lead, never owner
JUDGE_SIGNED = "agent:tech-lead (delegated by owner-khoikk03, OWNER_POLICY.md)"
# SO2: every check a judge PASS must report "ok" (a copy of muse_studio.core.inrun_judge.CHECKS: AFP never imports
# muse_studio, tests/test_so2_inrun_judge.py pins the copy)
JUDGE_CHECKS = {"still": ("identity", "look", "content", "artifacts"), "identity": ("identity", "stable", "look")}
JUDGE_CAND_V = 2   # a judge candidate stored by this version (picked with the FAIL-row rule)
JUDGE_CAND_VERDICTS = ("NOT_RUN", "UNVERIFIED_BY_DESIGN")
GIB = 1024 ** 3
AP_KEYS = ("stills", "video", "needs", "wave_size", "max_attempts_per_shot", "max_sends", "max_rounds",
           "stills_spec_args", "video_spec_args", "run_id", "streaming", "variants", "variant_daily_cap", "breaker_n",
           "probe_interval_s", "probe_interval_max_s", "max_probes", "quota_probe_s", "max_quota_wait_s", "cleanup",
           "disk_margin_gb", "max_disk_wait_s", "reconcile_settle_s", "held_max_wait_s", "jobs_db", "broker_db",
           "pull", "retry_variants", "allow_unrated", "allow_open_review", "wave_min_fill", "max_render_rounds")
PLAN_OWN_KEYS = ("waves", "logs_dir", "resume", "qc_scope", "qc_async", "spec_prune")
# what every autopilot round plan forces (R2: no in-runner resend, no canary split; every resend is an autopilot attempt)
KF_DRIFT_CODES = ("KF_SIZE_DRIFT", "KF_LIGHT_DRIFT")   # take_drift_gate_v1 reasons of a FAILed keyframe (kf_check.json)
FORCED = {"kf_resend_max": 0, "outage_resend_max": 0, "qc_resend_max": 0, "outage_canary": False}
# take_drift_gate_v1: take-stage drift codes (emitted only with the flag ON) and the second-drift action
TAKE_DRIFT_CODES = ("TAKE_SIZE_DRIFT", "TAKE_FRAMING_DRIFT", "TAKE_LIGHT_DRIFT")
SPLIT_ACTION = "split_into_shorter_beat"
KF_OFF_NOTE = "keyframe itself is off identity"   # face_identity.defect_message: the still, not the take, is wrong
RESTAGE_ACTIONS = ("restage_clean_character_still", "regenerate_start_still", "restage_start_still")
DEFECT_MAP = {"FACE_IDENTITY_DRIFT": "IDENTITY_DRIFT", "CAMERA_DRIFT": "CAMERA_INSTABILITY",
              "DIALOGUE_MISMATCH": "WRONG_SPEAKER_LIPSYNC", "SILENT_DIALOGUE_TRACK": "WRONG_SPEAKER_LIPSYNC",
              "INTERNAL_SCENE_CUT": "PROVIDER_ARTEFACT", "HARD_CUT": "PROVIDER_ARTEFACT",
              "PROBE_FAILED": "PROVIDER_ARTEFACT",
              # AP1: every QC speech defect is "an unscripted line is heard / the mouth does not follow the line";
              # unmapped they stopped the whole run (STOP_UNKNOWN_DEFECT) instead of flagging the one shot
              "STRAY_SPEECH": "WRONG_SPEAKER_LIPSYNC", "REPEATED_LINE": "WRONG_SPEAKER_LIPSYNC",
              "SPOKEN_STAGE_DIRECTION": "WRONG_SPEAKER_LIPSYNC", "LIPSYNC_FROZEN_MOUTH": "WRONG_SPEAKER_LIPSYNC",
              "VISUAL_IDENTITY_DRIFT": "IDENTITY_DRIFT",
              # take_drift_gate_v1 (S510): the kept window zoomed away from the plan / changed light mid-take. A prompt-family
              # defect (hold the camera / light), same router, same attempt cap as the other camera defects
              "TAKE_SIZE_DRIFT": "CAMERA_INSTABILITY", "TAKE_LIGHT_DRIFT": "CAMERA_INSTABILITY",
              "TAKE_FRAMING_DRIFT": "CAMERA_INSTABILITY",
              **{c: "CAMERA_INSTABILITY" for c in ("CAMERA_HORIZON_ROLL", "CAMERA_TRAJECTORY_MISMATCH",
                                                    "CAMERA_TRAJECTORY_REVERSAL", "CAMERA_UNINTENDED_ZOOM",
                                                    "DOLLY_FACE_LOST")},
              # Preserve an inconclusive measurement as a stop, never a resendable glitch.
              "CAMERA_TRAJECTORY_UNVERIFIED": "CAMERA_INSTABILITY",
              "MOVING_BG_ANOMALY": "PROP_CONTINUITY_BREAK",
              "MOVING_CAM_UNATTENDED_OBJECT_MOTION": "PROP_CONTINUITY_BREAK",
              "SPECIALTY_SPEECH_OVERFLOW": "DIALOGUE_TRUNCATED",
              # AP1 S510: a nod/shake or pull-back the prompt did not ask for is unplanned motion (prompt family);
              # the rest of film_qc_engine's codes are render glitches a fresh send may clear
              "UNLICENSED_HEAD_MOTION": "CAMERA_INSTABILITY", "FLICKER_OR_JUMPCUT": "PROVIDER_ARTEFACT",
              "UNATTENDED_BACKGROUND_MOTION": "PROVIDER_ARTEFACT",
              **{c: "PROVIDER_ARTEFACT" for c in ("ANATOMICAL_HAND_MUTATION", "FROZEN_VIDEO", "PARTIAL_FREEZE",
                                                  "BLACK_FRAMES", "TINY_FILE", "CORRUPT_STREAM", "DURATION_SHORT",
                                                  "ASPECT_RATIO", "AUDIO_CLIPPING", "BURNED_TEXT")}}
MISSING_REASONS = ("MISSING", "MISSING_CLIP", "STALE_RENDER", "INTEGRITY_FAILED")
REGISTERED = ("RESULT", "REGISTERED")
RESTAGE_TEXT = "Keep the same framing and shot size; match each character's face to their reference portrait."
SC_KEPT = "SC_ADVISORY_KEPT"   # WP-C advisory mode: a keyframe that did not PASS, sent to video with the reason
SC_JUDGE_TRIES = 2   # WP-C: a scene whose continuity judge gave no verdict twice has its unjudged stills FLAGGED
REQUEST_HELD_REASONS = ("REQUEST_MODIFIED_OR_MISSING", "RECEIPT_IDENTITY_MISMATCH:slot_id",
                        "RECEIPT_STATUS_UNKNOWN", "BATCH_RECEIPT_MALFORMED", "LANE_RECEIPT_DISAGREE")
REQUEST_HELD_SETTLED_SIBLING = ("FAILED_TERMINAL", "RECEIPT_EXPLICIT_FAILURE")
REQUEST_HELD_REGISTERED_SIBLING = ("REGISTERED", "RESULT_EXACT_EVIDENCE")
NO_RESULT_MIN_AGE_S = 7200.0
MEDIA_EXT = (".mp4", ".mov", ".png", ".jpg", ".jpeg", ".webp")
_lstat = os.lstat   # indirection: tests simulate a junction by replacing it


# ---- small helpers ----------------------------------------------------------------------------------------------
def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, doc: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


_AP_SHA256_CACHE: Dict[tuple, str] = {}
_AP_SHA256_CACHE_MAX = 2048


def _ap_head_tail_sig(p: Path, size: int) -> str:
    b = hashlib.blake2b(digest_size=8)
    with open(p, "rb") as fh:
        b.update(fh.read(4096))
        if size > 4096:
            fh.seek(max(0, size - 4096))
            b.update(fh.read(4096))
    return b.hexdigest()


def _sha256(path: Path) -> str:
    try:
        st = path.stat()
        ck = (
            os.path.normcase(os.path.abspath(path)),
            int(st.st_size),
            int(st.st_mtime_ns),
            _ap_head_tail_sig(path, int(st.st_size)),
        )
        if ck in _AP_SHA256_CACHE:
            return _AP_SHA256_CACHE[ck]
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()
        if len(_AP_SHA256_CACHE) >= _AP_SHA256_CACHE_MAX:
            _AP_SHA256_CACHE.clear()
        _AP_SHA256_CACHE[ck] = digest
        return digest
    except OSError:
        return ""


_PREPROD_REPORT_FILE = "PREPROD_REVIEW.json"
_DESIGN_STILLS_NAME = "design_stills.json"
_DESIGN_KINDS = ("anchor", "turnaround", "plate")
_DESIGN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
_DESIGN_TARGET_ROOTS = (("assets", "anchors"), ("assets", "setups"))
_DESIGN_ITEM_KEYS = {"shot_id", "design_kind", "kf_id", "compiled_prompt", "aspect_ratio", "extra_refs", "design_target"}


def _file_sha256_safe(path: Path) -> Optional[str]:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except OSError:
        return None


_PREPROD_SCHEMA_VERSION = "preprod/1"
_VALID_CHECKS_VERSIONS = frozenset({
    f"{base}{g7}{sd}{p1c}"
    for base in ("preprod-review/3", "preprod-review/4")
    for g7 in ("", "+gap-g7/1")
    for sd in ("", "+scene-drama/1")
    for p1c in ("", "+p1-causality/1")
})
_S1_CHECKS_VERSION_FLAGS = (
    "review_s1_v1",
    "addressee_v1",
    "stale_lock_v1",
    "set_facts_guard_v1",
    "a1_fields_v1",
    "gap_g1_v1",
    "muse_io_v1",
    "coverage_variety_v1",
)


def _expected_checks_version(bible: Any) -> str:
    """Pure-stdlib mirror of muse_studio.core.preprod_review._checks_version(bible) (R4-H01)."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    if not isinstance(rules, dict):
        return "preprod-review/3"
    edge_on = rules.get("blocking_v1") is True and rules.get("presence_edge_v1") is True
    changed = edge_on or any(rules.get(k) is True for k in _S1_CHECKS_VERSION_FLAGS)
    ver = "preprod-review/4" if changed else "preprod-review/3"
    if rules.get("gap_g7_v1") is True:
        ver += "+gap-g7/1"
    if rules.get("scene_drama_contract_v1") is True:
        ver += "+scene-drama/1"
    if (
        rules.get("model_first_preprod_v1") is True
        or rules.get("sequence_continuity_v1") is True
        or rules.get("cinema_staging_v2") is True
    ):
        ver += "+p1-causality/1"
    return ver
_PREPROD_LENSES = ("continuity", "story_flow", "generability")
_AP_S1_WORD_RE = re.compile(
    r"(?:TIME|DAY|NIGHT|DAYTIME|NIGHTTIME|DAYLIGHT|OPENING|ARRIV\w*|APPEAR\w*|DISAPPEAR\w*|VANISH\w*|"
    r"EXIT\w*|CUSTODY|LOCK|LOCKED|UNESTABLISH\w*|UNPLANT\w*)"
)


def _ap_is_s1_class(name: Any) -> bool:
    """Pure-stdlib mirror of preprod_review.is_s1_class (R8-H01: whole-word match, so CLOCK_MOTION_RISK is not LOCK)."""
    words = re.findall(r"[A-Z0-9]+", str(name).upper())
    if any(_AP_S1_WORD_RE.fullmatch(w) for w in words) or "_MUST_SHOW_" in f"_{'_'.join(words)}_":
        return True
    if {"PROP", "PROPS"} & set(words) and "STATE" in words:
        return True
    return "STATE" in words and any(w.startswith(("MISMATCH", "JUMP")) for w in words)


def _ap_norm_ft(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _ap_ft_digest(text: Any) -> str:
    return hashlib.sha256(_ap_norm_ft(text).encode("utf-8")).hexdigest()


class _ApSettledIndex:
    """Pure-stdlib mirror of preprod_review._SettledIndex (exact wording, one settled row per answer finding)."""

    def __init__(self, findings_list: Sequence[Any]) -> None:
        self.exact: Dict[Tuple[str, str, str, str], int] = {}
        self.cover_digest: Dict[Tuple[str, str, str], int] = {}
        self.waivers = {}
        self.used_waivers = {}
        for fr in findings_list:
            if not isinstance(fr, dict):
                continue
            src = str(fr.get("source") or "").strip()
            cls = str(fr.get("class") or "").strip().upper()
            bid = str(fr.get("beat_id") or "").strip()
            raw_txt = str(fr.get("finding") or "")
            if str(fr.get("status") or "open").strip().lower() in ("fixed", "waived"):
                mf_list = fr.get("merged_findings")
                segs = [s for s in (_ap_norm_ft(x) for x in mf_list) if s] if isinstance(mf_list, list) and mf_list else []
                for seg in segs or [_ap_norm_ft(raw_txt)]:
                    k = (src, cls, bid, seg)
                    counts = self.waivers if fr.get("status") == "waived" else self.exact
                    counts[k] = counts.get(k, 0) + 1
            if cls == "COVERAGE_ELSEWHERE":
                dg = fr.get("orig_finding_sha256")
                if isinstance(dg, str) and dg:
                    k3 = (src, bid, dg)
                    self.cover_digest[k3] = self.cover_digest.get(k3, 0) + 1

    def consume(self, lens: str, cls: str, bid: str, text: Any) -> bool:
        nt = _ap_norm_ft(text)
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
            k3 = (lens, bid, _ap_ft_digest(text))
            if self.cover_digest.get(k3, 0) > 0:
                self.cover_digest[k3] -= 1
                return True
        return False


def _ap_unsettled_blocking_lens_finding(
    ans_dir: Path,
    ans_hashes: Dict[str, Any],
    findings_list: List[Any],
    *,
    s1_on: bool,
) -> Optional[str]:
    settled = _ApSettledIndex(findings_list)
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
            is_s1_warn = s1_on and asev == "WARN" and _ap_is_s1_class(acls)
            if (asev == "HARD" or is_s1_warn) and not settled.consume(alens, acls, abid, af.get("finding")):
                return f"{alens}|{acls}|{abid} in {aname}"
    return None


_AP_VERIFY_STATE_RE = re.compile(r"verify_r(\d+)_state\.json$")


def _ap_verify_answer_unsettled(adoc: Dict[str, Any], lens: str, findings_list: List[Any], *, s1_on: bool,
                                index: Optional[_ApSettledIndex] = None) -> Optional[str]:
    idx = index if index is not None else _ApSettledIndex(findings_list)
    for af in adoc.get("findings") or []:
        if not isinstance(af, dict):
            return "non-object finding"
        asev = str(af.get("severity") or "").strip().upper()
        acls = str(af.get("class") or "").strip().upper()
        abid = str(af.get("beat_id") or "").strip()
        if (asev == "HARD" or (s1_on and asev == "WARN" and _ap_is_s1_class(acls))) and not idx.consume(lens, acls, abid, af.get("finding")):
            return f"{lens}|{acls}|{abid}"
    return None


def _valid_verify_tasks(doc: dict, rnd: int) -> bool:
    tasks = doc.get("tasks")
    skipped = doc.get("skipped")
    digest = doc.get("digest")
    if (doc.get("round") != rnd or not isinstance(tasks, list) or len(tasks) != len(_PREPROD_LENSES)
            or not isinstance(skipped, list) or len(skipped) >= len(_PREPROD_LENSES)
            or not isinstance(digest, str) or not digest.strip()):
        return False
    if not all(isinstance(t, dict) and t.get("lens") in _PREPROD_LENSES and
               Path(str(t.get("answer"))).name == f"verify_r{rnd:02d}_{t['lens']}.{digest[:8]}.json"
               for t in tasks):
        return False
    if sorted(t["lens"] for t in tasks) != sorted(_PREPROD_LENSES) or not all(x in _PREPROD_LENSES for x in skipped):
        return False
    if len(set(skipped)) != len(skipped):
        return False
    applied = doc.get("applied")
    return applied is None or (isinstance(applied, dict) and applied.get("round") == rnd
                               and applied.get("skipped") == skipped
                               and applied.get("answered") == sorted(set(_PREPROD_LENSES) - set(skipped)))


def _valid_verify_findings(rows: Any) -> bool:
    return isinstance(rows, list) and all(
        isinstance(f, dict) and f.get("severity") in ("HARD", "WARN", "OK")
        and all(isinstance(f.get(k), str) and f[k].strip() for k in ("beat_id", "class", "finding"))
        for f in rows
    )


def _ap_verify_history_broken(
    pdir: Path,
    current_round: Optional[int],
    findings_list: Optional[List[Any]] = None,
    *,
    shared_idx: Optional[_ApSettledIndex] = None,
    s1_on: bool = False,
) -> Optional[str]:
    rdir = pdir / "preprod" / "review"
    adir = pdir / "preprod" / "answers"
    if not rdir.is_dir():
        return None
    idx = shared_idx or _ApSettledIndex(findings_list or [])
    for sp in sorted(rdir.glob("verify_r*_state.json")):
        m = _AP_VERIFY_STATE_RE.search(sp.name)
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
            continue
        if not isinstance(applied_doc, dict):
            return f"verify round {rr} has unapplied answers"
        # verify_gate deduplicates active waivers across rounds. Fixed rows stay consumed.
        idx.used_waivers.clear()
        for tlens, tname in names:
            if tlens in skipped:
                if (adir / tname).is_file():
                    return f"verify round {rr} skipped answer present"
                continue
            apth = adir / tname if tname else None
            if apth is None or not apth.is_file():
                return f"verify round {rr} answer {tname or tlens} missing"
            try:
                adoc = json.loads(apth.read_text(encoding="utf-8-sig"))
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
                bad = _ap_verify_answer_unsettled(adoc, tlens, findings_list or [], s1_on=s1_on, index=idx)
                if bad:
                    return f"verify round {rr} answer {tname} has unsettled blocking finding ({bad})"
    return None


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
    if not all(isinstance(a, str) and a in _PREPROD_LENSES for a in vanswered):
        return False, None
    return True, rnd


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


def _pending_lens_tasks(project_dir: Path) -> Tuple[bool, int, List[str]]:
    """Mirror muse_studio.core.preprod_review._pending_lens_tasks without cross-package import."""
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
        for req_lens in _PREPROD_LENSES:
            if (ch_s, req_lens) not in seen_pairs:
                unanswered += 1
    return True, unanswered, sorted(set(ans_names))


def keyframes_block(project_dir: Path) -> str:
    """Why scene keyframes may not be sent now ("" = they may): mirrors muse_studio.core.preprod_review.keyframes_block
    without importing muse_studio across the M3 package boundary."""
    pdir = Path(project_dir)
    path = pdir / _PREPROD_REPORT_FILE
    has_state, unanswered, expected_answers = _pending_lens_tasks(pdir)
    if not path.is_file():
        if has_state:
            return f"{_PREPROD_REPORT_FILE} missing while preprod lens review tasks are pending"
        if (pdir / "shots_manifest.json").is_file() and (
            (pdir / "preprod" / "manifest.json").is_file()
            or (pdir / "story_bible.json").is_file()
            or (pdir / "handoff_lock.json").is_file()
            or (pdir / "cs_handoff_meta.json").is_file()
        ):
            return f"{_PREPROD_REPORT_FILE} missing (film has not completed preprod review)"
        return ""
    try:
        rep = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(rep, dict):
            return f"{_PREPROD_REPORT_FILE} cannot be read (TypeError)"
        kb = rep.get("keyframes_blocked")
        if not isinstance(kb, bool):
            return f"{_PREPROD_REPORT_FILE} is incomplete (missing or non-bool keyframes_blocked)"
        is_real_film = (
            (pdir / "beats.json").is_file()
            or (pdir / "story_bible.json").is_file()
            or (pdir / "preprod" / "manifest.json").is_file()
            or (pdir / "cs_handoff_meta.json").is_file()
            or has_state
            or bool(rep.get("lenses_verified"))
            or isinstance(rep.get("reviewed_hashes"), dict)
            or ("verify" in rep and rep.get("verify") is not None)
        )
        summary = rep.get("summary")
        if summary is not None and not isinstance(summary, dict):
            return f"{_PREPROD_REPORT_FILE} is incomplete (invalid summary)"
        if is_real_film and not isinstance(summary, dict):
            return f"{_PREPROD_REPORT_FILE} is incomplete (missing or invalid summary)"
        hard_open_n = summary.get("hard_open") if isinstance(summary, dict) else None
        if hard_open_n is not None and (type(hard_open_n) is not int or hard_open_n < 0):
            return f"{_PREPROD_REPORT_FILE} is incomplete (invalid summary.hard_open)"
        if is_real_film and type(hard_open_n) is not int:
            return f"{_PREPROD_REPORT_FILE} is incomplete (missing or invalid summary.hard_open)"
        if kb:
            if rep.get("lens_pending") and not hard_open_n:
                return f"{_PREPROD_REPORT_FILE}: lens review pending (beats or bible changed since the lens answers were asked)"
            return f"{_PREPROD_REPORT_FILE} has {'unresolved' if hard_open_n is None else hard_open_n} open HARD finding(s)"
        if type(hard_open_n) is int and hard_open_n > 0:
            return f"{_PREPROD_REPORT_FILE} has {hard_open_n} open HARD finding(s)"
        if rep.get("lens_pending"):
            return f"{_PREPROD_REPORT_FILE}: lens review pending (beats or bible changed since the lens answers were asked)"
        ec = rep.get("exit_code")
        if ec is not None and type(ec) is not int:
            return f"{_PREPROD_REPORT_FILE} is incomplete (non-int exit_code)"
        if ec in (2, 3, 6):
            return f"{_PREPROD_REPORT_FILE} exited {ec} (review incomplete or open)"
        if rep.get("code_only") is True and rep.get("lenses_verified") is not True:
            return f"{_PREPROD_REPORT_FILE}: lens review pending (code-only report cannot unblock keyframes)"
        if not is_real_film:
            return ""
        if rep.get("schema_version") != _PREPROD_SCHEMA_VERSION:
            return f"{_PREPROD_REPORT_FILE} is incomplete (invalid schema_version {rep.get('schema_version')!r})"
        if rep.get("full_review_invalidated") is True or (
            isinstance(rep.get("verify"), dict) and rep["verify"].get("full_review_invalidated") is True
        ):
            return f"{_PREPROD_REPORT_FILE}: full review invalidated by a verify pass (run the full review again)"
        expected_cv: Optional[str] = None
        _b_kb: Dict[str, Any] = {}
        bible_path_kb = pdir / "story_bible.json"
        if bible_path_kb.is_file():
            try:
                _b_kb = json.loads(bible_path_kb.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return f"{_PREPROD_REPORT_FILE} cannot verify checks_version (story_bible.json unreadable)"
            if not isinstance(_b_kb, dict):
                return f"{_PREPROD_REPORT_FILE} cannot verify checks_version (story_bible.json invalid)"
            expected_cv = _expected_checks_version(_b_kb)
        if expected_cv is not None:
            if rep.get("checks_version") != expected_cv:
                return f"{_PREPROD_REPORT_FILE} has mismatched checks_version ({rep.get('checks_version')!r} != {expected_cv!r})"
        elif rep.get("checks_version") not in _VALID_CHECKS_VERSIONS:
            return f"{_PREPROD_REPORT_FILE} has unsupported checks_version ({rep.get('checks_version')!r})"
        findings_list = rep.get("findings")
        if not isinstance(findings_list, list):
            return f"{_PREPROD_REPORT_FILE} is incomplete (missing findings list)"
        open_hard_rows = [
            f for f in findings_list
            if isinstance(f, dict)
            and str(f.get("severity") or "").strip().upper() == "HARD"
            and str(f.get("status") or "open").strip().lower() not in ("fixed", "waived")
        ]
        if open_hard_rows:
            return f"{_PREPROD_REPORT_FILE} has {len(open_hard_rows)} open HARD finding(s) in findings list"
        if rep.get("lenses_verified") is not True or type(ec) is not int or ec != 0:
            return f"{_PREPROD_REPORT_FILE}: lens review pending (missing lenses_verified=True or exit_code=0)"
        rev_hashes = rep.get("reviewed_hashes")
        if not isinstance(rev_hashes, dict):
            return f"{_PREPROD_REPORT_FILE} is incomplete (missing reviewed_hashes)"
        if "full_review_hashes" in rep:
            full_rh = rep.get("full_review_hashes")
            if not isinstance(full_rh, dict) or not full_rh:
                return f"{_PREPROD_REPORT_FILE} is incomplete (invalid full_review_hashes)"
            for fk_rh in ("beats_sha256", "bible_sha256", "manifest_sha256", "review_state_sha256", "answers_sha256"):
                if fk_rh in full_rh or fk_rh in rev_hashes:
                    if full_rh.get(fk_rh) != rev_hashes.get(fk_rh):
                        return f"{_PREPROD_REPORT_FILE} is inconsistent (reviewed_hashes disagrees with full_review_hashes on {fk_rh})"
        _s1_ap = bool(isinstance(_b_kb.get("world_rules"), dict) and _b_kb["world_rules"].get("review_s1_v1") is True)
        for fname, hkey in (
            ("beats.json", "beats_sha256"),
            ("story_bible.json", "bible_sha256"),
            ("shots_manifest.json", "manifest_sha256"),
        ):
            want = rev_hashes.get(hkey)
            exists_now = (pdir / fname).is_file()
            cur = _file_sha256_safe(pdir / fname)
            if not want or not _is_sha256_hex(want):
                return f"{_PREPROD_REPORT_FILE} is incomplete (missing or invalid {hkey})"
            if not exists_now or not cur:
                return f"{_PREPROD_REPORT_FILE} is stale ({fname} missing after review)"
            if cur != want:
                return f"{_PREPROD_REPORT_FILE} is stale ({fname} changed after review)"
        has_verify_key = "verify" in rep and rep.get("verify") is not None
        if not has_verify_key and any(k in rev_hashes for k in ("verify_state_sha256", "verify_answers_sha256")):
            return f"{_PREPROD_REPORT_FILE} is incomplete (verify block missing but reviewed_hashes record a verify pass)"
        if not has_verify_key:
            broken_trail = _ap_verify_history_broken(pdir, None, findings_list, s1_on=_s1_ap)
            if broken_trail:
                return f"{_PREPROD_REPORT_FILE} is stale ({broken_trail})"
        if has_verify_key:
            valid_v, v_rnd = _is_valid_verify_block(rep.get("verify"))
            if not valid_v or v_rnd is None:
                return f"{_PREPROD_REPORT_FILE} is incomplete (invalid verify block)"
            want_vst = rev_hashes.get("verify_state_sha256")
            if not _is_sha256_hex(want_vst):
                return f"{_PREPROD_REPORT_FILE} is incomplete (missing verify_state_sha256)"
            vst_path = pdir / "preprod" / "review" / f"verify_r{v_rnd:02d}_state.json"
            if _file_sha256_safe(vst_path) != want_vst:
                return f"{_PREPROD_REPORT_FILE} is stale (verify state missing or changed after review)"
            try:
                vst_doc = json.loads(vst_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return f"{_PREPROD_REPORT_FILE} is incomplete (unreadable verify state)"
            v_block = rep.get("verify")
            if (
                not isinstance(vst_doc, dict)
                or vst_doc.get("round") != v_rnd
                or not (isinstance(vst_doc.get("digest"), str) and vst_doc["digest"].strip())
                or vst_doc.get("applied") != v_block
                or not isinstance(vst_doc.get("tasks"), list)
                or not _valid_verify_tasks(vst_doc, v_rnd)
            ):
                return f"{_PREPROD_REPORT_FILE} is incomplete (invalid verify state contents)"
            v_task_lenses = {
                str(t.get("lens") or "").strip()
                for t in vst_doc["tasks"]
                if isinstance(t, dict)
            }
            if not set(_PREPROD_LENSES).issubset(v_task_lenses):
                return f"{_PREPROD_REPORT_FILE} is incomplete (verify state missing required lenses)"
            v_skipped = {str(s) for s in (v_block.get("skipped") or [])}
            if len(v_skipped) >= len(_PREPROD_LENSES):
                return f"{_PREPROD_REPORT_FILE} is incomplete (all verify lenses skipped)"
            v_ans_hashes = rev_hashes.get("verify_answers_sha256")
            if not isinstance(v_ans_hashes, dict) or not v_ans_hashes:
                return f"{_PREPROD_REPORT_FILE} is incomplete (missing verify_answers_sha256)"
            ans_dir = pdir / "preprod" / "answers"
            v_idx = _ApSettledIndex(findings_list)
            for t in vst_doc["tasks"]:
                if not isinstance(t, dict):
                    return f"{_PREPROD_REPORT_FILE} is incomplete (malformed verify task)"
                tlens = str(t.get("lens") or "").strip()
                tname = Path(str(t.get("answer") or "")).name
                if tlens in v_skipped:
                    if (ans_dir / tname).is_file():
                        return f"verify round {v_rnd} skipped answer present"
                    continue
                if not tname or tname not in v_ans_hashes:
                    return f"{_PREPROD_REPORT_FILE} is incomplete (verify answer {tname or tlens} missing from reviewed_hashes)"
                v_ap = ans_dir / tname
                if not _is_sha256_hex(v_ans_hashes.get(tname)) or _file_sha256_safe(v_ap) != v_ans_hashes.get(tname):
                    return f"{_PREPROD_REPORT_FILE} is stale (verify answer {tname} missing or changed after review)"
                try:
                    v_adoc = json.loads(v_ap.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    return f"{_PREPROD_REPORT_FILE} is stale (verify answer {tname} unreadable)"
                if (
                    not isinstance(v_adoc, dict)
                    or v_adoc.get("lens") != tlens
                    or v_adoc.get("round") != v_rnd
                    or not _valid_verify_findings(v_adoc.get("findings"))
                    or not isinstance(v_adoc.get("closed"), list)
                ):
                    return f"{_PREPROD_REPORT_FILE} is stale (verify answer {tname} invalid)"
                unsettled_va = _ap_verify_answer_unsettled(v_adoc, tlens, findings_list, s1_on=_s1_ap, index=v_idx)
                if unsettled_va:
                    return f"{_PREPROD_REPORT_FILE} has unverified blocking verify finding ({unsettled_va} in {tname})"
            broken_hist = _ap_verify_history_broken(pdir, v_rnd, findings_list, s1_on=_s1_ap, shared_idx=v_idx)
            if broken_hist:
                return f"{_PREPROD_REPORT_FILE} is stale ({broken_hist})"
            for aname, want_asha in v_ans_hashes.items():
                if not _is_sha256_hex(want_asha) or _file_sha256_safe(ans_dir / Path(aname).name) != want_asha:
                    return f"{_PREPROD_REPORT_FILE} is stale (verify answer {aname} missing or changed after review)"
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
                    return f"{_PREPROD_REPORT_FILE} is stale (review_state.json missing after review)"
                if unanswered > 0:
                    return f"{_PREPROD_REPORT_FILE}: lens review pending ({unanswered} unanswered or invalid lens answer(s))"
                want_st = rev_hashes.get("review_state_sha256")
                if not _is_sha256_hex(want_st) or _file_sha256_safe(pdir / "preprod" / "review" / "review_state.json") != want_st:
                    return f"{_PREPROD_REPORT_FILE} is stale (review_state.json missing or changed after review)"
                ans_hashes = rev_hashes.get("answers_sha256")
                if not isinstance(ans_hashes, dict) or not ans_hashes:
                    return f"{_PREPROD_REPORT_FILE} is incomplete (missing answers_sha256)"
                for aname in expected_answers:
                    if aname not in ans_hashes:
                        return f"{_PREPROD_REPORT_FILE} is incomplete (answer {aname} missing from reviewed_hashes)"
                for aname, want_asha in ans_hashes.items():
                    if not _is_sha256_hex(want_asha) or _file_sha256_safe(ans_dir / Path(aname).name) != want_asha:
                        return f"{_PREPROD_REPORT_FILE} is stale (lens answer {aname} changed after review)"
                unsettled_v = _ap_unsettled_blocking_lens_finding(ans_dir, ans_hashes, findings_list, s1_on=_s1_ap)
                if unsettled_v:
                    return f"{_PREPROD_REPORT_FILE} has unverified blocking lens finding ({unsettled_v})"
        else:
            if not has_state:
                return f"{_PREPROD_REPORT_FILE}: lens review pending (preprod review_state.json missing)"
            if unanswered > 0:
                return f"{_PREPROD_REPORT_FILE}: lens review pending ({unanswered} unanswered or invalid lens answer(s))"
            want_st = rev_hashes.get("review_state_sha256")
            if not _is_sha256_hex(want_st):
                return f"{_PREPROD_REPORT_FILE} is incomplete (missing review_state_sha256)"
            cur_st = _file_sha256_safe(pdir / "preprod" / "review" / "review_state.json")
            if cur_st != want_st:
                return f"{_PREPROD_REPORT_FILE} is stale (review_state.json changed after review)"
            ans_hashes = rev_hashes.get("answers_sha256")
            if not isinstance(ans_hashes, dict) or not ans_hashes:
                return f"{_PREPROD_REPORT_FILE} is incomplete (missing answers_sha256)"
            ans_dir = pdir / "preprod" / "answers"
            for aname in expected_answers:
                if aname not in ans_hashes:
                    return f"{_PREPROD_REPORT_FILE} is incomplete (answer {aname} missing from reviewed_hashes)"
            for aname, want_asha in ans_hashes.items():
                if not _is_sha256_hex(want_asha):
                    return f"{_PREPROD_REPORT_FILE} is incomplete (invalid answer digest for {aname})"
                cur_asha = _file_sha256_safe(ans_dir / Path(aname).name)
                if not cur_asha:
                    return f"{_PREPROD_REPORT_FILE} is stale (lens answer {aname} missing after review)"
                if cur_asha != want_asha:
                    return f"{_PREPROD_REPORT_FILE} is stale (lens answer {aname} changed after review)"
            unsettled_f = _ap_unsettled_blocking_lens_finding(ans_dir, ans_hashes, findings_list, s1_on=_s1_ap)
            if unsettled_f:
                return f"{_PREPROD_REPORT_FILE} has unverified blocking lens finding ({unsettled_f})"
    except (OSError, ValueError, AttributeError) as exc:
        return f"{_PREPROD_REPORT_FILE} cannot be read ({type(exc).__name__})"
    rt_blk = _runtime_drift_block(pdir)
    if rt_blk:
        return rt_blk
    return ""


def _runtime_drift_block(pdir: Path) -> str:
    """Pure-stdlib mirror of G04 runtime drift decision block in preprod_review.keyframes_block (M3 boundary-safe,
    R3-H01/R3-H02 exact parity)."""
    bible_p = pdir / "story_bible.json"
    man_p = pdir / "shots_manifest.json"
    if not (bible_p.is_file() and man_p.is_file()):
        return ""
    try:
        bible = json.loads(bible_p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return "runtime drift undecided (INPUT_UNREADABLE): story_bible.json is malformed or unreadable JSON"
    if not isinstance(bible, dict):
        return "runtime drift undecided (INPUT_UNREADABLE): story_bible.json must be a JSON object"
    wr = bible.get("world_rules") if isinstance(bible.get("world_rules"), dict) else {}
    if wr.get("model_first_preprod_v1") is not True:
        return ""
    try:
        man = json.loads(man_p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return "runtime drift undecided (INPUT_UNREADABLE): shots_manifest.json is malformed or unreadable JSON"
    if not isinstance(man, dict):
        return "runtime drift undecided (INPUT_UNREADABLE): shots_manifest.json must be a JSON object"
    raw_shots = man.get("shots")
    if raw_shots is None or raw_shots == []:
        return ""
    if not isinstance(raw_shots, list):
        return "runtime drift undecided (MANIFEST_SHOTS_INVALID): shots_manifest.json shots must be a list"
    for idx, sh in enumerate(raw_shots):
        if not isinstance(sh, dict):
            return f"runtime drift undecided (MANIFEST_SHOTS_INVALID): shots_manifest.json shot[{idx}] is not a JSON object"
        sid = str(sh.get("shot_id") or f"shot[{idx}]")
        if "duration_s" in sh and sh["duration_s"] is not None:
            d = sh["duration_s"]
            if isinstance(d, bool) or not isinstance(d, (int, float)) or not math.isfinite(float(d)) or float(d) <= 0.0:
                return f"runtime drift undecided (MANIFEST_SHOTS_INVALID): {sid}: invalid duration_s ({d!r})"
        if "target_trim_duration_s" in sh and sh["target_trim_duration_s"] is not None:
            t = sh["target_trim_duration_s"]
            if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(float(t)) or float(t) < 0.0:
                return f"runtime drift undecided (MANIFEST_SHOTS_INVALID): {sid}: invalid target_trim_duration_s ({t!r})"
        if "pre_action_s" in sh and sh["pre_action_s"] is not None:
            pa = sh["pre_action_s"]
            if isinstance(pa, bool) or not isinstance(pa, (int, float)) or not math.isfinite(float(pa)) or float(pa) < 0.0:
                return f"runtime drift undecided (MANIFEST_SHOTS_INVALID): {sid}: invalid pre_action_s ({pa!r})"
    shots = list(raw_shots)

    def _pos_num(val: Any, lbl: str) -> Tuple[Optional[float], Optional[str]]:
        if val is None:
            return None, None
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) <= 0.0:
            return None, f"invalid {lbl} ({val!r})"
        return float(val), None

    bible_t: Optional[float] = None
    for lbl, raw in (("story_bible.target_runtime_s", bible.get("target_runtime_s")), ("world_rules.target_runtime_s", wr.get("target_runtime_s"))):
        v, e = _pos_num(raw, lbl)
        if e:
            return f"runtime drift undecided (ROUTE_INIT_UNREADABLE): {e}"
        if v is not None:
            if bible_t is not None and abs(bible_t - v) > 0.5:
                return f"runtime drift undecided (TARGET_CONFLICT): conflicting {lbl} ({v:.1f}s vs {bible_t:.1f}s)"
            if bible_t is None:
                bible_t = v
    for lbl, raw_m in (("story_bible.target_minutes", bible.get("target_minutes")), ("world_rules.target_minutes", wr.get("target_minutes"))):
        v, e = _pos_num(raw_m, lbl)
        if e:
            return f"runtime drift undecided (ROUTE_INIT_UNREADABLE): {e}"
        if v is not None:
            v_sec = v * 60.0
            if bible_t is not None and abs(bible_t - v_sec) > 0.5:
                return f"runtime drift undecided (TARGET_CONFLICT): conflicting {lbl} ({v_sec:.1f}s vs {bible_t:.1f}s)"
            if bible_t is None:
                bible_t = v_sec
    ri_t: Optional[float] = None
    if (pdir / "route_init.json").is_file():
        try:
            ri = json.loads((pdir / "route_init.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return "runtime drift undecided (ROUTE_INIT_UNREADABLE): route_init.json is malformed or unreadable JSON"
        if not isinstance(ri, dict):
            return "runtime drift undecided (ROUTE_INIT_UNREADABLE): route_init.json must be a JSON object"
        tgt = ri.get("target")
        if tgt is not None and not isinstance(tgt, dict):
            return "runtime drift undecided (ROUTE_INIT_UNREADABLE): route_init.json target field must be an object"
        if isinstance(tgt, dict):
            v_ts, e_ts = _pos_num(tgt.get("target_s"), "route_init.target.target_s")
            if e_ts:
                return f"runtime drift undecided (ROUTE_INIT_UNREADABLE): {e_ts}"
            v_tm, e_tm = _pos_num(tgt.get("target_minutes"), "route_init.target.target_minutes")
            if e_tm:
                return f"runtime drift undecided (ROUTE_INIT_UNREADABLE): {e_tm}"
            if v_ts is not None and v_tm is not None and abs(v_ts - v_tm * 60.0) > 0.5:
                return f"runtime drift undecided (TARGET_CONFLICT): route_init.json target_s ({v_ts:.1f}s) conflicts with target_minutes ({v_tm * 60.0:.1f}s)"
            if v_ts is not None:
                ri_t = v_ts
            elif v_tm is not None:
                ri_t = v_tm * 60.0
    pm_t: Optional[float] = None
    if (pdir / "preprod" / "manifest.json").is_file():
        try:
            pm = json.loads((pdir / "preprod" / "manifest.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return "runtime drift undecided (ROUTE_INIT_UNREADABLE): preprod/manifest.json is malformed or unreadable JSON"
        if not isinstance(pm, dict):
            return "runtime drift undecided (ROUTE_INIT_UNREADABLE): preprod/manifest.json must be a JSON object"
        v_pm, e_pm = _pos_num(pm.get("target_minutes"), "preprod/manifest.json target_minutes")
        if e_pm:
            return f"runtime drift undecided (ROUTE_INIT_UNREADABLE): {e_pm}"
        if v_pm is not None:
            pm_t = v_pm * 60.0
    if bible_t is not None and ri_t is not None and abs(bible_t - ri_t) > 0.15:
        return f"runtime drift undecided (TARGET_CONFLICT): story_bible target ({bible_t:.1f}s) conflicts with route_init.json ({ri_t:.1f}s)"
    target_s: Optional[float] = bible_t if bible_t is not None else (ri_t if ri_t is not None else pm_t)

    # Check ANIMATIC/animatic_report.json BEFORE returning early on missing target (R2-H01 parity!)
    anim_s: Optional[float] = None
    anim_sha: Optional[str] = None
    anim_p = pdir / "ANIMATIC" / "animatic_report.json"
    if anim_p.is_file():
        anim_sha = _file_sha256_safe(anim_p)
        try:
            adoc = json.loads(anim_p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return "runtime drift undecided (ANIMATIC_REPORT_UNREADABLE): ANIMATIC/animatic_report.json is malformed or unreadable JSON"
        if not isinstance(adoc, dict):
            return "runtime drift undecided (ANIMATIC_REPORT_UNREADABLE): ANIMATIC/animatic_report.json must be a JSON object"
        ad = adoc.get("duration_s")
        if isinstance(ad, bool) or not isinstance(ad, (int, float)) or not math.isfinite(float(ad)) or float(ad) <= 0:
            return f"runtime drift undecided (ANIMATIC_REPORT_UNREADABLE): ANIMATIC/animatic_report.json has invalid duration_s ({ad!r})"
        anim_s = float(ad)

    dec_p = pdir / "runtime_decision.json"
    dec_doc: Optional[Dict[str, Any]] = None
    if dec_p.is_file():
        try:
            raw_d = json.loads(dec_p.read_text(encoding="utf-8-sig"))
            if not isinstance(raw_d, dict):
                return "runtime drift undecided (DECISION_UNREADABLE): runtime_decision.json must be a JSON object"
            dec_doc = raw_d
        except (OSError, ValueError):
            return "runtime drift undecided (DECISION_UNREADABLE): runtime_decision.json is malformed JSON"
    elif isinstance(bible.get("runtime_decision"), dict):
        dec_doc = dict(bible["runtime_decision"])

    if target_s is None or target_s <= 0:
        if dec_doc is not None:
            _ch_nt = dec_doc.get("decision").strip().lower() if isinstance(dec_doc.get("decision"), str) else ""
            _ra_nt = dec_doc.get("animatic_report_sha256").strip().lower() if isinstance(dec_doc.get("animatic_report_sha256"), str) else ""
            if _ra_nt and anim_sha is None:
                return "runtime drift undecided (DECISION_STALE): decision references animatic_report_sha256 but ANIMATIC/animatic_report.json is missing"
            if _ch_nt == "restage_script":
                return "runtime drift undecided (RESTAGE_REQUIRED): decision=restage_script holds keyframes until restaged"
        return ""

    def _kept_s(sh: Dict[str, Any]) -> float:
        clip = 10.0 if sh.get("duration_s") is None else float(sh["duration_s"])
        trim = 0.0 if sh.get("target_trim_duration_s") is None else float(sh["target_trim_duration_s"])
        stg = sh.get("staging") or sh.get("staging_plan")
        if isinstance(stg, dict) and stg.get("kind") == "source_action":
            return round(trim if sh.get("short_use") and trim > 0 and clip > trim + 0.5 else clip, 2)
        line = sh.get("dialogue")
        wcnt = len(re.findall(r"[^\W_]+(?:'[^\W_]+)*", line)) if isinstance(line, str) else 0
        if wcnt > 0:
            speech = wcnt / 2.4
            pre = sh.get("pre_action_s")
            lead = (0.5 + float(pre)) if (pre is not None and float(pre) > 0) else 0.25
            return round(min(clip, max(1.5, lead + speech + 0.60)), 2)
        return round(min(clip, trim) if trim > 0 else min(clip, 3.5 if clip <= 5.5 else 7.5), 2)

    est_exact = sum(int(round(_kept_s(s) * 100)) for s in shots) / 100.0
    est_s = round(est_exact, 1)
    tol = 0.10
    kept_drift = abs(est_exact - target_s) > tol * target_s + 1e-9
    anim_drift = (anim_s is not None) and (abs(anim_s - target_s) > tol * target_s + 1e-9)
    if not kept_drift and not anim_drift:
        if dec_doc is not None:
            _ch_nd = dec_doc.get("decision").strip().lower() if isinstance(dec_doc.get("decision"), str) else ""
            _ra_nd = dec_doc.get("animatic_report_sha256").strip().lower() if isinstance(dec_doc.get("animatic_report_sha256"), str) else ""
            if _ra_nd and anim_sha is None:
                return "runtime drift undecided (DECISION_STALE): decision references animatic_report_sha256 but ANIMATIC/animatic_report.json is missing"
            if _ch_nd == "restage_script":
                return "runtime drift undecided (RESTAGE_REQUIRED): decision=restage_script holds keyframes until restaged"
        return ""
    if dec_doc is None:
        return f"runtime drift undecided (UNDECIDED): kept={est_s}s vs target={target_s:.1f}s; record runtime_decision.json before keyframes"
    raw_choice = dec_doc.get("decision")
    raw_by = dec_doc.get("decided_by")
    raw_reason = dec_doc.get("reason")
    choice = raw_choice.strip().lower() if isinstance(raw_choice, str) else ""
    if choice not in ("accept_shortfall", "accept_overrun", "adjust_target", "restage_script"):
        return f"runtime drift undecided (INVALID_DECISION): invalid decision {raw_choice!r}"
    if (
        not isinstance(raw_by, str)
        or not raw_by.strip()
        or not isinstance(raw_reason, str)
        or len(raw_reason.strip()) < 10
    ):
        return "runtime drift undecided (INVALID_DECISION): requires string decided_by and reason (>=10 chars)"
    cur_msha = _file_sha256_safe(man_p)
    rec_msha = str(dec_doc.get("manifest_sha256") or "").strip().lower()
    if not rec_msha or (cur_msha and rec_msha != cur_msha.lower()):
        return "runtime drift undecided (DECISION_STALE): manifest_sha256 missing or stale vs current shots_manifest.json"
    rec_tgt = dec_doc.get("target_s")
    if isinstance(rec_tgt, bool) or not isinstance(rec_tgt, (int, float)) or not math.isfinite(float(rec_tgt)) or abs(float(rec_tgt) - target_s) > 0.15:
        return f"runtime drift undecided (DECISION_STALE): target_s ({rec_tgt!r}) missing or stale vs current target={target_s:.1f}s"
    rec_asha = str(dec_doc.get("animatic_report_sha256") or "").strip().lower()
    if anim_sha is not None:
        if not rec_asha or rec_asha != anim_sha.lower():
            return "runtime drift undecided (DECISION_STALE): animatic_report_sha256 missing or stale vs current ANIMATIC/animatic_report.json"
    elif rec_asha:
        return "runtime drift undecided (DECISION_STALE): decision references animatic_report_sha256 but ANIMATIC/animatic_report.json is missing"
    if choice == "restage_script":
        return "runtime drift undecided (RESTAGE_REQUIRED): decision=restage_script holds keyframes until restaged"
    drifting_vals: List[Tuple[str, float]] = []
    if kept_drift:
        drifting_vals.append(("kept", est_exact))
    if anim_drift and anim_s is not None:
        drifting_vals.append(("animatic", anim_s))
    if choice == "accept_shortfall" and any(val >= target_s for _, val in drifting_vals):
        return "runtime drift undecided (DECISION_DIRECTION_MISMATCH): accept_shortfall cannot waive an overrun"
    if choice == "accept_overrun" and any(val <= target_s for _, val in drifting_vals):
        return "runtime drift undecided (DECISION_DIRECTION_MISMATCH): accept_overrun cannot waive a shortfall"
    if choice == "adjust_target":
        nt = dec_doc.get("new_target_s")
        if isinstance(nt, bool) or not isinstance(nt, (int, float)) or not math.isfinite(float(nt)) or float(nt) <= 0:
            return "runtime drift undecided (INVALID_DECISION): adjust_target requires positive numeric new_target_s"
        nt_f = float(nt)
        if abs(est_exact - nt_f) > tol * nt_f + 1e-9 or (anim_s is not None and abs(anim_s - nt_f) > tol * nt_f + 1e-9):
            return "runtime drift undecided (INVALID_DECISION): new_target_s still disagrees with measured runtime"
    return ""


def _safe_design_rel(raw: Any, what: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{what} must be a non-empty relative path")
    pure = PurePosixPath(raw.replace("\\", "/"))
    if pure.is_absolute() or re.match(r"^[A-Za-z]:", raw) or ".." in pure.parts:
        raise ValueError(f"{what} must stay inside the film dir: {raw!r}")
    return pure.as_posix()


def _load_design_items(film: Path) -> Dict[str, Dict[str, Any]]:
    """Pure stdlib reader for ``<film>/design_stills.json`` (matches ``muse_studio.core.design_stills.load_design_items``)."""
    path = Path(film) / _DESIGN_STILLS_NAME
    if not path.is_file():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("items"), list):
        raise ValueError(f"{path}: expected {{version: 1, items: [...]}}")
    items: Dict[str, Dict[str, Any]] = {}
    for raw in doc["items"]:
        if not isinstance(raw, dict) or set(raw) != _DESIGN_ITEM_KEYS:
            raise ValueError(f"a design still item has exactly the keys {sorted(_DESIGN_ITEM_KEYS)}")
        sid = raw["shot_id"]
        if not isinstance(sid, str) or not _DESIGN_NAME_RE.match(sid):
            raise ValueError(f"design still shot_id invalid: {sid!r}")
        if raw["design_kind"] not in _DESIGN_KINDS:
            raise ValueError(f"{sid}: design_kind must be one of {_DESIGN_KINDS}")
        if not isinstance(raw["compiled_prompt"], str) or not raw["compiled_prompt"].strip():
            raise ValueError(f"{sid}: compiled_prompt is empty")
        if not isinstance(raw["extra_refs"], list):
            raise ValueError(f"{sid}: extra_refs must be a list")
        refs = [_safe_design_rel(r, f"{sid}.extra_refs") for r in raw["extra_refs"]]
        target = _safe_design_rel(raw["design_target"], f"{sid}.design_target")
        parts = PurePosixPath(target).parts
        if len(parts) != 3 or tuple(parts[:2]) not in _DESIGN_TARGET_ROOTS or not target.lower().endswith(".png"):
            raise ValueError(f"{sid}: design_target must be assets/anchors/<name>.png or assets/setups/<name>.png")
        if sid in items:
            raise ValueError(f"{path}: duplicate design still {sid}")
        items[sid] = {**raw, "extra_refs": refs, "design_target": target}
    return items


def _muse_in_film(film: Path, raw: str) -> Optional[Path]:
    """``muse_studio.core.design_check.resolve_in_film_path`` (stdlib copy): a relative path resolves strictly inside
    ``film``, also with a legacy project prefix (``proj/assets/KF.png``); an escaping one resolves to nothing."""
    root = Path(os.path.abspath(film))

    def inside(c: Path) -> Optional[Path]:
        c = Path(os.path.abspath(c))
        if not (c.is_relative_to(root) and c.is_file()):
            return None
        try:
            return c if c.resolve().is_relative_to(root.resolve()) else None
        except OSError:
            return None

    p = Path(raw)
    hit = inside(root / p)
    if hit is not None:
        return hit
    parts, rparts = p.parts, root.parts
    norm = (lambda t: tuple(x.lower() for x in t)) if os.name == "nt" else (lambda t: t)
    for k in range(min(len(parts) - 1, len(rparts)), 0, -1):
        if norm(parts[:k]) == norm(rparts[-k:]):
            hit = inside(root / Path(*parts[k:]))
            if hit is not None:
                return hit
    return None


def _render_fingerprint(film: Path, shot: Mapping[str, Any], simulate: bool = False, *,
                        muse_paths: bool = False) -> str:
    """Pure stdlib shot/design digest matching ``muse_studio.core.design_check.render_fingerprint(resolve_paths(...))``.
    ``muse_paths`` (WP SO1 pin only): relative paths resolve exactly as Muse ``resolve_paths`` does (legacy project
    prefix, no escape); off = ``film / raw`` as always (fingerprints already in run state keep their value)."""
    film = Path(film)

    def resolve_hash(raw: Any) -> Optional[str]:
        if not raw:
            return None
        if Path(str(raw)).is_absolute():
            p = Path(raw)
        elif muse_paths:
            p = _muse_in_film(film, str(raw))
            if p is None:
                return None
        else:
            p = film / str(raw)
        if not p.is_file():
            return None
        digest = _sha256(p)
        if not digest:
            raise OSError(f"unreadable reference file: {p}")
        return digest

    payload: Dict[str, Any] = {
        name: shot.get(name) for name in ("compiled_prompt", "duration_s", "audio_mode", "dialogue", "speaker")
    }
    payload.update(
        first_frame=resolve_hash(shot.get("first_frame_path")),
        extra_refs=[d for raw in (shot.get("extra_refs") or []) if (d := resolve_hash(raw))],
        simulate=simulate,
    )
    if shot.get("design_kind"):
        payload["aspect_ratio"] = shot.get("aspect_ratio")
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


class _TakeChainingBridge:
    """AFP-side boundary adapter for Muse take chaining (no in-process ``muse_studio`` import; subprocess CLI for refresh)."""

    @staticmethod
    def enabled(bible: Any) -> bool:
        rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
        return bool(rules.get("take_chaining_v1")) if isinstance(rules, Mapping) else False

    @staticmethod
    def _order_sorted(shots: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
        def key(pair: Tuple[int, Mapping[str, Any]]) -> Tuple[float, int]:
            order = pair[1].get("order")
            val = float(order) if isinstance(order, (int, float)) and not isinstance(order, bool) else float(pair[0])
            return val, pair[0]
        return [s for _, s in sorted(enumerate(shots), key=key)]

    @staticmethod
    def _scene_key(shot: Mapping[str, Any]) -> List[Any]:
        cont = shot.get("continuity")
        if isinstance(cont, dict) and cont.get("scene_key"):
            return list(cont["scene_key"])
        return [shot.get("chapter_id"), shot.get("location"), None]

    @staticmethod
    def _state_change(prev: Mapping[str, Any], nxt: Mapping[str, Any], shared: Sequence[str]) -> bool:
        ps = prev.get("continuity") if isinstance(prev.get("continuity"), dict) else {}
        ns = nxt.get("continuity") if isinstance(nxt.get("continuity"), dict) else {}
        for cid in shared:
            a = (ps.get("characters") or {}).get(cid) or {}
            b = (ns.get("characters") or {}).get(cid) or {}
            for field in ("wet", "dirty", "injury", "held_props"):
                if (a.get(field) or None) != (b.get(field) or None):
                    return True
        return False

    def _fallback_plan(self, ordered: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
        """Pure replica of ``muse_studio.core.take_chaining.chain_plan(shots)`` defaults (max_depth=2, pairs='filtered')."""
        plan: Dict[str, Dict[str, Any]] = {}
        prev: Optional[Mapping[str, Any]] = None
        prev_depth = 1
        for shot in ordered:
            sid = str(shot.get("shot_id"))
            if prev is None:
                plan[sid] = {"prev_shot_id": None, "decision": "NONE"}
                prev, prev_depth = shot, 1
                continue
            pid = str(prev.get("shot_id"))
            mine = [str(c) for c in (shot.get("characters_present") or []) if c]
            theirs = [str(c) for c in (prev.get("characters_present") or []) if c]
            role, prev_role = shot.get("shot_role"), prev.get("shot_role")
            chain = True
            if self._scene_key(shot) != self._scene_key(prev):
                chain = False
            elif not mine or not set(mine) <= set(theirs) or prev.get("design_kind") or prev_depth >= 2:
                chain = False
            elif "establishing" in (role, prev_role) or (role == "dialogue" and prev_role == "dialogue"):
                chain = False
            elif prev_role != "reaction_or_action":
                if not self._state_change(prev, shot, [c for c in mine if c in theirs]):
                    chain = False
            if not chain:
                plan[sid] = {"prev_shot_id": pid, "decision": "NONE"}
                prev_depth = 1
            else:
                prev_depth += 1
                plan[sid] = {"prev_shot_id": pid, "decision": "CHAIN"}
            prev = shot
        return plan

    def chain_dependencies(self, shots: Sequence[Mapping[str, Any]], **_kw: Any) -> Dict[str, Optional[str]]:
        ordered = self._order_sorted(shots)
        fallback = self._fallback_plan(ordered) if any(not isinstance(s.get("chain"), dict) for s in ordered) else {}
        deps: Dict[str, Optional[str]] = {}
        for shot in ordered:
            sid = str(shot.get("shot_id"))
            block = shot.get("chain") if isinstance(shot.get("chain"), dict) else fallback.get(sid) or {}
            deps[sid] = block.get("prev_shot_id") if block.get("decision") == "CHAIN" else None
        return deps

    @staticmethod
    def refresh(project_dir: Any, *, cmd: Optional[Callable[[List[str]], Tuple[int, str]]] = None,
                py: Optional[str] = None, **_kw: Any) -> Dict[str, Any]:
        runner = cmd or _default_cmd
        rc, out = runner([py or sys.executable, "-m", "muse_studio.core.take_chaining", "refresh", str(project_dir), "--json"])
        doc = _json_out(out)
        if rc != 0:
            if isinstance(doc, dict) and doc.get("error"):
                return doc
            # WP S (iv): a process that could not start (Windows 0xC0000142 loader init failure, CreateProcess OSError) says
            # nothing about the manifest: the caller backs off and tries again instead of stopping the run
            transient = LR.is_spawn_failure(rc) or rc == 127
            slow = rc == 127 and (out or "").startswith("TimeoutExpired")   # each try already cost the full timeout
            return {"error": f"EXIT_{rc}: {(out or '').strip()[:160]}", **({"transient": True} if transient else {}),
                    **({"timed_out": True} if slow else {})}
        if not isinstance(doc, dict) or (
            not doc.get("error")
            and not (
                isinstance(doc.get("applied"), list)
                and isinstance(doc.get("waiting"), list)
                and all(isinstance(x, str) for x in doc["applied"])
                and all(isinstance(x, str) for x in doc["waiting"])
            )
        ):
            return {"error": f"MALFORMED_OUTPUT: {(out or '').strip()[:160]}"}
        return doc


take_chaining = _TakeChainingBridge()


def _json_out(text: str) -> Dict[str, Any]:
    """The JSON object a command printed (whole stdout, else the last line that starts with '{')."""
    for cand in [text or ""] + [ln for ln in reversed((text or "").splitlines()) if ln.lstrip().startswith("{")]:
        try:
            doc = json.loads(cand)
        except ValueError:
            continue
        if isinstance(doc, dict):
            return doc
    return {}


def _default_cmd(argv: Sequence[str], *, extra_env: Optional[Mapping[str, Any]] = None) -> Tuple[int, str]:
    """Run a child CLI; UTF-8 stdio (Muse prints Vietnamese text: a cp1252 pipe crashes it, as lane_intake does)."""
    merged_env = dict(os.environ)
    if isinstance(extra_env, Mapping):
        for k, v in extra_env.items():
            if v is not None:
                merged_env[str(k)] = str(v)
    merged_env["PYTHONIOENCODING"] = "utf-8"
    merged_env["PYTHONUTF8"] = "1"
    try:
        p = subprocess.run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=900, env=merged_env)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, f"{type(exc).__name__}: {exc}"[:300]
    out = p.stdout or ""
    if p.returncode != 0 and not _json_out(out) and (p.stderr or "").strip():
        # AP1: a refusal (e.g. exit 7 RUNTIME_MANIFEST_MISMATCH) prints only on stderr; keep its tail for the reason
        out = (out + "\n" + p.stderr.strip()[-300:]).strip()
    return p.returncode, out


def _cmd_with_spec_env(raw: Mapping[str, Any]) -> Callable[[Sequence[str]], Tuple[int, str]]:
    """Bind spec ``env`` (e.g. ``MUSE_DATA_DIR``, ``MUSE_HALT_FILE``) into child CLI calls (``reconcile_held``, ``approve``)."""
    spec_env = raw.get("env") if isinstance(raw, Mapping) and isinstance(raw.get("env"), Mapping) else None
    if not spec_env:
        return _default_cmd
    return lambda argv: _default_cmd(argv, extra_env=spec_env)


def _runtime_mismatch(python: str, environ: Optional[Mapping[str, str]] = None) -> str:
    """Why `python` (the spec interpreter for child CLIs) cannot run under the runtime manifest in the environment;
    "" when it can or no manifest is set. AP1: a spec left on the previous runtime's venv made every child CLI exit 7."""
    env = os.environ if environ is None else environ
    mpath = str(env.get("STUDIO_RUNTIME_MANIFEST") or "").strip()
    if not mpath:
        return ""
    man = _read_json(Path(mpath), None)
    want = str((man or {}).get("python_executable") or "") if isinstance(man, dict) else ""
    if not want:
        return f"runtime manifest {mpath} is unreadable or names no python_executable"
    def where(exe: str) -> str:
        # a bare name ("python") is looked up on PATH, not under the cwd (Codex AP1 batch M6)
        found = shutil.which(exe) if exe and os.path.dirname(exe) == "" else None
        return os.path.normcase(os.path.abspath(found or exe))

    if where(python) != where(want):
        return f"spec python {python} is not the manifest interpreter {want} ({mpath})"
    return ""


def _runtime_missing(python: str, env: Mapping[str, str]) -> str:
    """Why no child CLI or browser of this run can start ("" = nothing found): the spec interpreter or the Playwright
    browsers directory it names does not exist."""
    if python and os.path.dirname(python) and not os.path.isfile(python):
        return f"spec python {python} does not exist"
    browsers = str(env.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if browsers not in ("", "0") and not os.path.isdir(browsers):
        return f"PLAYWRIGHT_BROWSERS_PATH {browsers} is not a directory"
    return ""


def _pctl(vals: Sequence[float], q: float) -> float:
    s = sorted(vals)
    return round(s[min(len(s) - 1, int(q * len(s)))], 1) if s else 0.0


def defect_codes(lines: Sequence[str]) -> List[str]:
    """Every ``DEFECT_<X>`` token of the defect lines, mapped to the router's code, de-duplicated in order."""
    out: List[str] = []
    for ln in lines:
        for m in re.finditer(r"DEFECT_([A-Z0-9_]+)", str(ln)):
            code = DEFECT_MAP.get(m.group(1), m.group(1))
            if code not in out:
                out.append(code)
    return out


_DRIFT_FROM = re.compile(r"DEFECT_(?:FACE_)?IDENTITY_DRIFT\b.*?\bfrom (\d+(?:\.\d+)?)s\b")


def _drift_in_take(lines: Sequence[str]) -> bool:
    """True when every face-identity defect line says the drift starts after frame 0 ("from 1.8s") and none says the
    keyframe itself is off identity: the opening frames match the anchor, so the still is not the cause."""
    hits = [str(ln) for ln in lines if "IDENTITY_DRIFT" in str(ln)]
    if not hits:
        return False
    for ln in hits:
        m = _DRIFT_FROM.search(ln)
        if KF_OFF_NOTE in ln or not m or float(m.group(1)) <= 0.0:
            return False
    return True


def take_drift_codes(lines: Sequence[str]) -> List[str]:
    """The take-drift codes of the defect lines (raw, before ``DEFECT_MAP``), de-duplicated in order."""
    found = (m.group(1) for ln in lines for m in re.finditer(r"DEFECT_([A-Z0-9_]+)", str(ln)))
    return [c for c in dict.fromkeys(found) if c in TAKE_DRIFT_CODES]


def take_drift_record(report: Any, sid: str) -> Dict[str, Any]:
    """``per_shot_qc[sid].metrics.take_drift`` of qc_audit_report.json ({} when absent)."""
    node: Any = report
    for key in ("per_shot_qc", sid, "metrics", "take_drift"):
        node = node.get(key) if isinstance(node, Mapping) else None
    return dict(node) if isinstance(node, Mapping) else {}


def take_drift_unchecked(report: Any, sid: str) -> str:
    """Why the take-drift gate could not judge the PASSed take of ``sid`` ("" when it did, or when the gate is off).
    A take that was not judged must not pass silently (WP_TAKE_DRIFT_GATE group 15): the caller flags it for review."""
    rec = take_drift_record(report, sid)
    if str(rec.get("status") or "") == "FAIL":
        return ""
    return str(rec.get("unchecked") or "")


def retake_correction(record: Mapping[str, Any], codes: Sequence[str]) -> str:
    """What the re-sent take's prompt adds after a take drift: ``take_drift.correction_text`` of the audited take, plus
    the code's generic sentence for a tripped code the record does not describe. Never empty for non-empty ``codes``."""
    parts = take_drift.correction_text(record)
    covered = set(record.get("reasons") or []) if parts else set()
    parts += [take_drift.generic_correction(c) for c in codes if c not in covered]
    return " ".join(dict.fromkeys(p for p in parts if p))


def shot_verdict(report: Any, sid: str) -> Tuple[str, str, List[str]]:
    """One verdict per shot from BOTH structures of qc_audit_report.json: ("PASS", "", lines) or ("FAIL", reason, lines)
    with reason QC_REJECT | MISSING_CLIP | STALE_RENDER | INTEGRITY_FAILED | LANE_CUSTODY_AMBIGUOUS | CUT_OVERRIDE | MISSING
    | IDENTITY_INCONCLUSIVE (SO3: identity not measurable; FLAGGED for a signed judge verdict, never resent)."""
    rep = report if isinstance(report, Mapping) else {}
    passed = rep.get("passed_clips")
    pq = (rep.get("per_shot_qc") or {}).get(sid) if isinstance(rep.get("per_shot_qc"), Mapping) else None
    pq = pq if isinstance(pq, Mapping) else {}
    extra: List[str] = []
    if isinstance(pq.get("issues"), list):
        extra += [str(x) for x in pq["issues"]]
    if (isinstance(passed, (Mapping, list)) and sid in passed) or pq.get("passed") is True \
            or str(pq.get("status") or "").upper() == "PASS":
        return "PASS", "", extra
    rows = [r for r in (rep.get("failed_or_missing") or []) if isinstance(r, Mapping) and r.get("shot_id") == sid]
    if rows:
        row = rows[-1]
        return "FAIL", str(row.get("reason") or "QC_REJECT"), [str(x) for x in (row.get("defects") or [])] + extra
    return "FAIL", "MISSING", extra


def _parse_spec(raw: Any) -> Tuple[Dict[str, Any], str]:
    """(cfg, "") or ({}, why). Validates types; the base plan keys are checked by LR.load_plan."""
    if not isinstance(raw, dict):
        return {}, "the spec must be a JSON object"

    def num(key: str, default: Any, lo: float = 0, integer: bool = False, required: bool = False) -> Any:
        v = raw.get(key, None)
        if v is None:
            if required:
                raise ValueError(f"{key} is required")
            return default
        if isinstance(v, bool) or not isinstance(v, (int, float)) or (integer and not isinstance(v, int)) or v < lo:
            raise ValueError(f"{key} must be {'an integer' if integer else 'a number'} >= {lo}")
        return v

    def names(key: str) -> List[str]:
        v = raw.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise ValueError(f"{key} must be a list of ids")
        return list(dict.fromkeys(v))

    def args(key: str) -> List[str]:
        v = raw.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError(f"{key} must be a list of strings")
        return list(v)

    try:
        cfg: Dict[str, Any] = {"stills": names("stills"), "video": names("video")}
        needs = raw.get("needs", {})
        if not isinstance(needs, dict) or not all(isinstance(k, str) and isinstance(v, list)
                                                   and all(isinstance(x, str) for x in v) for k, v in needs.items()):
            raise ValueError("needs must be {shot: [design ids]}")
        for k, v in needs.items():
            bad = [x for x in v if x not in cfg["stills"]]
            if bad:
                raise ValueError(f"needs[{k}] names ids that are not in stills: {bad}")
        cfg["needs"] = {k: list(dict.fromkeys(v)) for k, v in needs.items()}
        cfg["wave_size"] = num("wave_size", 6, 1, True)
        cfg["max_attempts_per_shot"] = num("max_attempts_per_shot", 3, 1, True)
        cfg["max_render_rounds"] = num("max_render_rounds", 2, 1, True)   # ship2 D70: paid send rounds per item
        cfg["max_sends"] = num("max_sends", 0, 1, True, required=True)
        cfg["max_rounds"] = num("max_rounds", 10, 1, True)
        cfg["variant_daily_cap"] = num("variant_daily_cap", 200, 0, True)
        cfg["breaker_n"] = num("breaker_n", 3, 1, True)
        cfg["probe_interval_s"] = num("probe_interval_s", 300, 0)
        cfg["probe_interval_max_s"] = num("probe_interval_max_s", 1800, 0)
        cfg["max_probes"] = num("max_probes", 12, 1, True)
        cfg["quota_probe_s"] = num("quota_probe_s", 1800, 0)
        cfg["max_quota_wait_s"] = num("max_quota_wait_s", 86400, 0)
        cfg["disk_margin_gb"] = num("disk_margin_gb", 0.5, 0)
        cfg["max_disk_wait_s"] = num("max_disk_wait_s", 86400, 0)
        cfg["reconcile_settle_s"] = num("reconcile_settle_s", 300, 0)
        cfg["held_max_wait_s"] = num("held_max_wait_s", 9000, 0)
        cfg["wave_min_fill"] = num("wave_min_fill", 0, 0, True)   # WAVE_SCHEDULER_V1: 0 = half a batch, 1 = no hold
        cfg["stills_spec_args"], cfg["video_spec_args"] = args("stills_spec_args"), args("video_spec_args")
        for key, dflt in (("streaming", False), ("variants", False), ("cleanup", False),
                          ("pull", True), ("retry_variants", True),   # THROUGHPUT_WP1 item 5: pull / retry_variants
                          ("allow_unrated", False),    # GATE_WP: send shots with no generability rating (logged)
                          ("allow_open_review", False)):   # GATE_WP: send keyframes past an open preprod review
            v = raw.get(key, dflt)
            if not isinstance(v, bool):
                raise ValueError(f"{key} must be true or false")
            cfg[key] = v
        for key in ("run_id", "jobs_db", "broker_db"):
            v = raw.get(key)
            if v is not None and not (isinstance(v, str) and v):
                raise ValueError(f"{key} must be a non-empty string")
            cfg[key] = v
        if cfg["run_id"] is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", cfg["run_id"]):
            raise ValueError("run_id must be 1-60 of [A-Za-z0-9_.-]")
    except ValueError as exc:
        return {}, str(exc)
    return cfg, ""


# ---- the run -----------------------------------------------------------------------------------------------------

def _named_ids(reason: str, ids: Sequence[str]) -> Set[str]:
    """Wave ids a spec refusal names as ``<id>:`` (word-bounded, so ``S610:`` never matches ``S610__dp_x:``)."""
    return LR.named_ids(reason, ids)


def pack_sizes(n: int, free: int, cap: int) -> List[int]:
    """THROUGHPUT_WP1 item 5a: wave sizes for ``n`` ids over ``free`` accounts, at most ``cap`` per wave. As many waves
    as free accounts (never more than ids, never fewer than ``ceil(n/cap)``), sizes balanced, none empty:
    9 over 5 free, cap 6 -> [2, 2, 2, 2, 1] (not [6, 3] on two accounts while three idle)."""
    if n <= 0:
        return []
    cap = max(1, int(cap))
    k = max(min(max(int(free), 1), n), math.ceil(n / cap))
    base, rem = divmod(n, k)
    return [base + 1] * rem + [base] * (k - rem)


def _chunks(ids: Sequence[str], sizes: Sequence[int]) -> List[List[str]]:
    out, off = [], 0
    for z in sizes:
        out.append(list(ids[off:off + z]))
        off += z
    return out


def _accepts(fn: Any, name: str) -> bool:
    """``fn`` takes keyword ``name`` (or ``**kw``): a round runner without ``pull`` keeps push-mode follow-ups."""
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(q.kind == q.VAR_KEYWORD for q in ps.values())

RATING_LEVELS = ("GREEN", "AMBER", "UNKNOWN", "RED")
MANIFEST_FILE = "shots_manifest.json"
BEATS_FILES = ("beats.directed.json", "beats.json")   # current rating first: the directed beats win over the raw beats


def _rating_level(raw: Any) -> str:
    """Level of a generability value (a bare string or {"level": ...}); "" when absent or not a known level."""
    level = str((raw.get("level") if isinstance(raw, Mapping) else raw) or "").strip().upper()
    return level if level in RATING_LEVELS else ""


def _beat_rows(path: Path, key: str = "beats") -> Dict[str, Dict[str, Any]]:
    """{beat_id or shot_id: row} of a beats / manifest file (a list, or {key: [...]}); {} when absent or unreadable."""
    return _beat_rows_doc(_read_json(path, None), key)


def _beat_rows_doc(doc: Any, key: str = "beats") -> Dict[str, Dict[str, Any]]:
    """``_beat_rows`` of an already parsed document."""
    rows = doc.get(key) if isinstance(doc, dict) else doc
    out: Dict[str, Dict[str, Any]] = {}
    for b in rows if isinstance(rows, list) else []:
        if isinstance(b, dict):
            for key in (b.get("beat_id"), b.get("shot_id")):
                if key:
                    out.setdefault(str(key), b)
    return out


class Ctx:
    """State + spec + paths + injected callables of one autopilot run (also the home of ``_process_wave``)."""
    handoff_on = False   # WP SO1 flag; class default for a Ctx built without __init__ (tests)
    judge_on = False     # WP SO2 flag; same
    ls_on = False        # lane_stability_v1 flag; same
    seq_on = False       # sequence_continuity_v1 / cinema_staging_v2 master-still ordering flag; same
    sc_on = sc_adv = False   # WP-C still_continuity_v1 flags; same
    _vprobed = _vprobe_now = False   # S6 video probe of this process; same
    _probe_excluded: Set[str] = frozenset()   # type: ignore[assignment]  # WP SO4c: failed re-probe this round (flag on only)

    def __init__(self, cfg: Dict[str, Any], base: Dict[str, Any], run_dir: Path, st: Dict[str, Any], *,
                 run_round: Callable[..., Tuple[Dict[str, Any], int]], muse_cmd: Callable[[List[str]], Tuple[int, str]],
                 lane_cmd: Callable[[List[str]], Tuple[int, str]], sleep: Callable[[float], None],
                 clock: Callable[[], float], free_bytes: Callable[[Path], int],
                 custody_check: Optional[Callable[..., Any]], probe_age: Optional[Callable[[str], Optional[float]]],
                 reprobe: Optional[Callable[[str, str], str]],
                 job_children: Optional[Callable[[str], List[Tuple[str, str]]]],
                 free_check: Optional[Callable[[List[str]], List[str]]] = None) -> None:
        self.cfg, self.D, self.st = cfg, Path(run_dir), st
        self.base = {"max_park_s": 300, **base, **FORCED}
        self.film_root, self.muse = Path(base["film_root"]), Path(base["muse_film"])
        self.py = str(base["python"])
        self.run_round, self.muse_cmd, self.lane_cmd = run_round, muse_cmd, lane_cmd
        self._sleep, self.clock, self.free_bytes = sleep, clock, free_bytes
        self._custody, self._probe_age, self._reprobe, self._job_children = custody_check, probe_age, reprobe, job_children
        self.lock = threading.RLock()
        self.run_id = st["run_id"]
        self.attn_path = self.film_root / "_autopilot" / "ATTENTION.md"
        self.max_attempts = cfg["max_attempts_per_shot"]
        self.router = CausalRepairRouter(max_attempts=self.max_attempts)
        self.floor = float(os.environ.get("AFP_MIN_FREE_GB") or 5.0)
        self._manifest: Optional[Dict[str, Any]] = None
        self._beats: Dict[str, Tuple[Optional[str], Dict[str, Dict[str, Any]]]] = {}   # file -> (content sha, rows)
        self._override_logged: Set[str] = set()
        self._defer = 0   # F1: >0 while on_row builds one atomic state commit
        # THROUGHPUT_WP1 item 5: pull mode (streaming + cfg pull + a round runner that takes ``pull``): a finished wave
        # is only processed; the runner asks for follow-ups when an account is idle and they are packed over the free
        # accounts. free_check(accounts) -> the ones the broker would lease now (read-only); None = all of them.
        self.free_check = free_check
        # WAVE_SCHEDULER_V1 (story_bible world_rules.wave_scheduler_v1; OFF = nothing below changes): the whole film is
        # picked and streamed at once, redos are one pooled take, every round plan runs speed-t with the producer
        # timeout on and the per-round full QC off (final_audit is the one full QC).
        bible = _read_json(self.muse / "story_bible.json", {})
        self.ws_on = WS.enabled(bible)
        # WP SO1 (world_rules.inrun_handoff_v1, only with shot_design_v1; OFF = nothing changes): a promoted still's
        # opening is described, bound and pinned during the run (the one writer of openings + manifest is this process)
        _rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
        self.handoff_on = (isinstance(_rules, Mapping) and _rules.get("shot_design_v1") is True
                           and _rules.get("inrun_handoff_v1") is True)
        # WP SO2 (world_rules.inrun_judge_v1, only with inrun_handoff_v1; OFF = nothing changes): FLAGGED stills and
        # takes get one read-only Codex verdict each; this process (the lock holder) re-checks and applies a PASS
        self.judge_on = (isinstance(_rules, Mapping) and _rules.get("inrun_judge_v1") is True
                         and _rules.get("inrun_handoff_v1") is True)
        # WP LANE_STABILITY_SHIP1 (world_rules.lane_stability_v1; OFF = nothing changes): S6 per-kind breaker (a video
        # outage never stops stills), a 403 video_not_available is refunded and never resent, one video probe a process
        self.ls_on = isinstance(_rules, Mapping) and _rules.get("lane_stability_v1") is True
        self.seq_on = isinstance(_rules, Mapping) and (
            _rules.get("sequence_continuity_v1") is True or _rules.get("cinema_staging_v2") is True
        )
        self._vprobed = False      # S6: this process picked its one video probe
        # WP-C (world_rules.still_continuity_v1; OFF = nothing changes): a scene's video waits for a model judge PASS of
        # its keyframe row; a RESTAGE redraws the still through the redo route under the render cap
        self.sc_on = isinstance(_rules, Mapping) and _rules.get("still_continuity_v1") is True
        # still_continuity_advisory_v1: a keyframe that does not PASS by its cap / after two judge misses is KEPT
        # (recorded, reported, sent to video) instead of FLAGGED
        self.sc_adv = self.sc_on and _rules.get("still_continuity_advisory_v1") is True
        self._sc_memo: Optional[Tuple[str, Set[str]]] = None
        self._vprobe_now = False   # S6: the next build is that probe (one shot, one take, no variant, no spare)
        if self.ls_on:
            self.base["video_unavailable_hold"] = True   # S6: the runner drops its pending video on that 403
        self._late_checked: Set[str] = set()   # held keys looked at by a check that began past held_max_wait_s
        self._audited = False   # a full qc-audit ran in this process (WAVE_SCHEDULER_V1: one even on a stop)
        if self.ws_on:
            cfg.update(streaming=True, pull=True, retry_variants=False)
            rules = dict(self.base.get("world_rules") or {}) if isinstance(self.base.get("world_rules"), Mapping) else {}
            rules["speed_t_v1"] = True
            self.base["world_rules"] = rules
            if self.base.get("producer_timeout_s") in (None, 0):
                self.base["producer_timeout_s"] = WS.DEFAULT_PRODUCER_TIMEOUT_S
            self.base["qc_full_audit"] = False
        self.pull_mode = bool(cfg.get("streaming") and cfg.get("pull") and _accepts(run_round, "pull"))
        # SPEC_TAKES_V1 (world_rules.spec_takes_v1, only on top of WAVE_SCHEDULER_V1 in pull mode; OFF = nothing changes):
        # accounts left idle by the real waves carry a spare take 2 of shots whose take 1 is in flight.
        self.spec_on = bool(self.ws_on and self.pull_mode and SP.enabled(bible))
        if self.spec_on:
            self.spec_rates, self.spec_ceiling = SP.pass_rates(bible), SP.max_rate(bible)
        # WP SO5 (world_rules.takes_policy_v1; OFF = nothing changes): takes per attempt from the rating, dialogue and
        # redo (takes_policy.py); SO5b (wave_mix_v1, only with the policy): one wave carries takes of different shots
        self.takes_on, self.mix_on = TP.enabled(bible), TP.mix_enabled(bible)

    # -- bookkeeping --
    @property
    def stills(self) -> Dict[str, Any]:
        return self.st["stills"]

    @property
    def video(self) -> Dict[str, Any]:
        return self.st["video"]

    def now(self) -> float:
        return float(self.clock())

    def iso(self) -> str:
        return datetime.fromtimestamp(self.now(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def save(self, force: bool = False) -> None:
        if getattr(self, "_defer", 0) and not force:
            return   # F1: on_row saves once, after processed + pending + fed_waves are all in place
        _write_json(self.D / "autopilot_state.json", self.st)

    def sleep(self, secs: float) -> None:
        self.save()
        self._sleep(secs)

    def attention(self, code: str, ids: Sequence[str], text: str) -> None:
        line = f"- {self.iso()} [{self.run_id}] {code} {','.join(ids) if ids else '-'} — {' '.join(str(text).split())}"
        try:
            self.attn_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.attn_path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")
        except OSError:
            pass

    run_fault = ""   # ship2-readiness W6: the run-level fault one of this process's own commands met

    def _muse(self, argv: List[str]) -> Tuple[int, str]:
        """A Muse child command; a run-level fault it reports is kept (``_faulted`` turns it into the stop). May be
        called from worker threads: it only records."""
        rc, out = self.muse_cmd(argv)
        fault = LR.runtime_fault(rc, out)
        if fault:
            self.run_fault = fault
        return rc, out

    def _faulted(self) -> bool:
        if not self.run_fault:
            return False
        self.stop("STOP_RUNTIME", self.run_fault)
        return True

    def stop(self, code: str, reason: str, ids: Sequence[str] = ()) -> None:
        if not self.st["stop"]:
            self.st["stop"], self.st["stop_reason"] = code, str(reason)[:300]
            self.attention(code, ids, reason)
        self.save()

    def set_status(self, kind: str, ident: str, status: str, reason: str = "") -> None:
        it = self.st[kind][ident]
        it["status"], it["reason"] = status, str(reason)[:200]
        if status in ("FLAGGED", "CAPPED"):
            self.attention(status, [ident], f"{kind} {reason}")

    def _approvals(self) -> Path:
        return self.D / "approvals.jsonl"

    def _jsonl(self, name: str, row: Dict[str, Any]) -> bool:
        try:
            self.D.mkdir(parents=True, exist_ok=True)
            with open(self.D / name, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        except OSError:
            return False
        return True

    def manifest_shot(self, sid: str) -> Dict[str, Any]:
        if self._manifest is None:
            doc = _read_json(self.muse / "shots_manifest.json", {})
            shots = doc.get("shots") if isinstance(doc, dict) else doc
            self._manifest = {str(s.get("shot_id")): s for s in (shots or []) if isinstance(s, dict)}
        return self._manifest.get(sid) or {}

    def _beat_file(self, name: str) -> Dict[str, Dict[str, Any]]:
        """Rows of a muse-film file by beat/shot id, re-read when it changes. Not `manifest_shot`'s cache: that one is
        taken once and a rating read must not freeze the manifest before the first-frame binding check."""
        path = self.muse / name
        try:
            data: Optional[bytes] = path.read_bytes()
        except OSError:
            data = None
        # keyed on the content hash, re-hashed on every read: a rating rewrite under an equal mtime / size (one clock
        # tick on Windows) is never missed, so a shot re-rated RED is never sent from a stale cache
        stamp = hashlib.sha256(data).hexdigest() if data is not None else None
        cached = self._beats.get(name)
        if cached is None or cached[0] != stamp:
            rows: Dict[str, Dict[str, Any]] = {}
            if data is not None:
                try:
                    doc = json.loads(data.decode("utf-8"))
                except ValueError:
                    doc = None
                rows = _beat_rows_doc(doc, "shots" if name == MANIFEST_FILE else "beats")
            cached = (stamp, rows)
            self._beats[name] = cached
        return cached[1]

    def rating(self, sid: str) -> Tuple[str, str]:
        """(level, source) of the CURRENT generability rating of a video shot, read where it is authored (the directed
        beats, then the raw beats, by the shot's beat id) so it works before the compiler copies it into the manifest;
        the manifest's own ``generability`` is the last resort. ("", "") = never rated."""
        shot = self._beat_file(MANIFEST_FILE).get(sid) or {}
        keys = [k for k in (str(shot.get("beat_id") or ""), sid) if k]
        for name in BEATS_FILES:
            rows = self._beat_file(name)
            for key in keys:
                level = _rating_level((rows.get(key) or {}).get("generability"))
                if level:
                    return level, f"{name}:{key}"
        level = _rating_level(shot.get("generability"))
        return (level, MANIFEST_FILE) if level else ("", "")

    def _rating_block(self, sid: str) -> str:
        """Why `sid` may not be sent now ("" = it may). RED is never sent (OWNER_POLICY: restaged); a missing rating is
        not sent unless the run spec says ``allow_unrated``. Read only."""
        level, source = self.rating(sid)
        if level == "RED":
            return f"RESTAGE_REQUIRED:{source}"
        return "" if level or self.cfg.get("allow_unrated") else "NEEDS_RATING"

    def _rating_gate(self, sid: str) -> bool:
        """True when `sid` may be sent. A blocked shot is FLAGGED with a stated reason; an unrated shot let through by
        ``allow_unrated`` is logged once."""
        why = self._rating_block(sid)
        if why:
            self.set_status("video", sid, "FLAGGED", why)
            return False
        if not self.rating(sid)[0] and sid not in self._override_logged:
            self._override_logged.add(sid)
            self.attention("RATING_OVERRIDE", [sid], "sent with no generability rating (spec allow_unrated)")
            self._jsonl("rating_override.jsonl", {"at": self.iso(), "run": self.run_id, "shot": sid})
        return True

    def _review_block(self, ident: str) -> str:
        """Why the still `ident` may not be sent now ("" = it may). A scene keyframe (``KF_*``) waits for the preprod
        review: while its last report says ``keyframes_blocked`` it is not sent unless the run spec says
        ``allow_open_review``. Anchors, turnarounds and plates are not gated. Read only."""
        if not ident.startswith("KF_") or self.cfg.get("allow_open_review"):
            return ""
        why = keyframes_block(self.muse)
        return f"PREPROD_REVIEW_OPEN: {why}"[:200] if why else ""

    def _review_gate(self, ident: str) -> bool:
        """True when the still `ident` may be sent. A blocked keyframe is FLAGGED with a stated reason; one let through
        by ``allow_open_review`` is logged once."""
        why = self._review_block(ident)
        if why:
            self.set_status("stills", ident, "FLAGGED", why)
            return False
        if ident.startswith("KF_") and ident not in self._override_logged:
            open_why = keyframes_block(self.muse)
            if open_why:
                self._override_logged.add(ident)
                self.attention("REVIEW_OVERRIDE", [ident],
                               f"sent past the preprod review (spec allow_open_review): {open_why}")
                self._jsonl("review_override.jsonl",
                            {"at": self.iso(), "run": self.run_id, "still": ident, "why": open_why})
        return True

    def _resume_recheck(self, cur: Dict[str, Any], rdir: Path) -> bool:
        """GATE_WP: a resumed round was planned before the crash, so every wave the runner could still send passes its
        send gate again right before it runs (video: the rating; keyframes: the preprod review). A blocked wave with no
        trace of ever having started is withdrawn and settled as NOT_RUN (its attempt comes back; the next pick flags
        the blocked item and repicks its wave mates). If a blocked wave may have started, the run stops: nothing is
        dispatched and custody stays as found (False)."""
        st = self.st
        state: Optional[Dict[str, Any]] = None
        withdraw: Dict[str, Tuple[str, List[str]]] = {}   # wave id -> (gate that blocks it, blocked ids)
        unclear: Dict[str, Tuple[str, List[str]]] = {}
        for w in list(cur["initial"]) + list(st["fed_waves"]):
            video = w["kind"] == "video"
            live_ids = [i for i in w["ids"] if i in (self.video if video else self.stills)]
            check, gate = ((self._rating_block, self._rating_gate) if video
                           else (self._review_block, self._review_gate))
            blocked = [i for i in live_ids if check(i)]
            kind = "RATING" if video else "REVIEW"
            if video and self.handoff_on and "--handoff-pin" not in (w.get("spec_args") or []):
                # WP SO1: a video wave planned while inrun_handoff_v1 was off carries no pin: never resumed unbound
                blocked, kind = list(live_ids), "HANDOFF"
            if not blocked:
                for ident in live_ids:
                    gate(ident)   # passes: only logs an override of this resumed send
                continue
            if state is None:
                state = _read_json(rdir / "runner_state.json", {}) or {}
            wid = w["wave_id"]
            row = (state.get("waves") or {}).get(wid) or {}
            planned = LR.load_plan({**self.base, "waves": [w], "logs_dir": str(rdir)})["waves"][0]
            if _never_rerun(row, (state.get("fingerprints") or {}).get(wid), planned):
                continue
            started = wid in st["processed"] or _wave_started(rdir, wid, row)
            (unclear if started else withdraw)[wid] = (kind, blocked)
        if unclear and any(k == "HANDOFF" for k, _ in unclear.values()):
            ids = sorted({i for k, v in unclear.values() if k == "HANDOFF" for i in v})
            self.stop("STOP_HANDOFF_RESUME",
                      f"{','.join(ids)}: wave(s) {','.join(w for w, (k, _) in unclear.items() if k == 'HANDOFF')} were "
                      f"planned without the in-run hand-off pin (inrun_handoff_v1 was off) and may already have started; "
                      f"nothing dispatched. Settle them (or turn inrun_handoff_v1 off for this run), then rerun", ids)
            return False
        if unclear:
            ids = sorted({i for _, v in unclear.values() for i in v})
            rating = any(k == "RATING" for k, _ in unclear.values())
            what = "is now RED or unrated" if rating else "waits for the preprod review"
            fix = ("Fix the rating (restage, or allow_unrated if unrated)" if rating
                   else "Close the preprod review (or allow_open_review)")
            self.stop("STOP_RATING_RESUME" if rating else "STOP_REVIEW_RESUME",
                      f"{','.join(ids)} {what} but wave(s) {','.join(unclear)} may already have started; "
                      f"nothing dispatched. {fix}, then rerun", ids)
            return False
        for wid, (kind, ids) in withdraw.items():   # the removal and the settlement are committed by the same save
            cur["initial"] = [x for x in cur["initial"] if x["wave_id"] != wid]
            st["fed_waves"] = [x for x in st["fed_waves"] if x["wave_id"] != wid]
            self.attention(f"{kind}_WITHDRAWN", ids, f"wave {wid} not sent: its send gate changed after it was planned")
            self.process_wave(wid, {"state": "NOT_RUN", "reason": f"{kind}_BLOCKED"}, False)
        if withdraw:
            self._write_plan(cur)
        return True

    def design_target(self, ident: str) -> Optional[Path]:
        try:
            item = _load_design_items(self.muse).get(ident)
        except Exception:   # noqa: BLE001 - a malformed design file means "no known target", never a crash
            return None
        return self.muse / item["design_target"] if item else None

    # -- the pure per-wave verdict (streaming feed and round end both call it) --
    def process_wave(self, wid: str, row: Mapping[str, Any], streaming: bool,
                     build: bool = True) -> Tuple[List[Dict[str, Any]], str]:
        """Settle ONE runner summary row. Idempotent: a processed wave id is skipped. Returns (follow-up wave dicts,
        runner stop text); the follow-ups are only built when ``streaming``."""
        with self.lock:
            st = self.st
            if wid in st["processed"]:
                return [], ""
            meta = st["wmeta"].get(wid)
            if meta is None:
                st["processed"].append(wid)
                return [], ""
            state = str(row.get("state") or "")
            if state in ("DONE", "FAILED"):
                st["metrics"]["done_at"][wid] = self.now()
            if meta["kind"] == "stills":
                self._proc_stills(wid, row, meta)
            else:
                self._proc_video(wid, row, meta)
            st["processed"].append(wid)
            new: List[Dict[str, Any]] = []
            stop = ""
            if streaming:
                self._reeval_restage()
                if build:
                    new, stop = self._followups()
                if st["stop"] and not stop:
                    stop = "AUTOPILOT_STOP: " + st["stop"]
            self.save()
            return new, stop

    def on_row(self, wid: str, row: Mapping[str, Any]) -> Tuple[List[Any], str]:
        """The feed body (R1/R7): process the wave, validate + persist the follow-ups BEFORE returning them."""
        with self.lock:
            waves: List[Any] = []
            self._defer += 1
            try:
                new, stop = self.process_wave(wid, row, True, build=not self.pull_mode)
                if new:
                    waves = LR.load_plan({**self.base, "waves": new, "logs_dir": str(self.D)})["waves"]
                    self.st["fed_waves"].extend(new)
            finally:
                self._defer -= 1
            # F1: ONE commit holds the processed row, the follow-ups' pending/wmeta/sends AND their wave definitions;
            # the plan file is derived from it (run_current rewrites it from the state before any replay).
            self.save()
            if new:
                self._write_plan(self.st["current"])
            return waves, stop

    def feed(self, w: Any, state: str, detail: Dict[str, Any]) -> Tuple[List[Any], str]:   # the runner callback
        return self.on_row(w.wave_id, {"state": state, "account": w.account, **detail})

    def free_count(self, accounts: Sequence[str]) -> int:
        """How many of ``accounts`` the broker would lease now (read-only; an error counts them all). At least 1."""
        accts = [str(a) for a in accounts if a]
        if self.free_check is not None and accts:
            try:
                accts = [a for a in self.free_check(list(accts)) if a in accts]
            except Exception:   # noqa: BLE001 - a broker read error must not stop the run: pack as if all were free
                pass
        return max(1, len(accts))

    def _leasable(self, accounts: Sequence[str]) -> int:
        """SPEC_TAKES_V1: exactly how many of ``accounts`` the broker would lease now; a broker read error counts none
        (a spare is optional: it never goes on a guess)."""
        accts = [str(a) for a in accounts if a]
        if self.free_check is None or not accts:
            return len(accts)
        check = getattr(self.free_check, "strict", self.free_check)   # an unreadable account counts as not free
        try:
            return len([a for a in check(list(accts)) if a in accts])
        except Exception:   # noqa: BLE001 - unknown = no idle account for a spare
            return 0

    def on_pull(self, idle: List[str]) -> Tuple[List[Any], str]:
        """The pull body (item 5b; runner callback when an account is idle): build follow-ups packed over the free idle
        accounts, validate + persist them BEFORE returning them (F1, as on_row). No idle account: nothing is built (the
        next finished wave frees one and pulls again)."""
        with self.lock:
            st = self.st
            if st["stop"]:
                return [], "AUTOPILOT_STOP: " + st["stop"]
            if not idle:
                return [], ""
            waves: List[Any] = []
            self._defer += 1
            try:
                self._reeval_restage()
                new, stop = self._followups(free=self.free_count(idle),
                                            spare_free=self._leasable(idle) if self.spec_on else None)
                if st["stop"] and not stop:
                    stop = "AUTOPILOT_STOP: " + st["stop"]
                if new:
                    waves = LR.load_plan({**self.base, "waves": new, "logs_dir": str(self.D)})["waves"]
                    st["fed_waves"].extend(new)
            finally:
                self._defer -= 1
            self.save()
            if new:
                self._write_plan(st["current"])
            return waves, stop

    # -- unsent / held / breaker --
    def _unsent(self, kind: str, ident: str, row: Mapping[str, Any], wave_ids: Sequence[str] = ()) -> None:
        it = self.st[kind][ident]
        why = str(row.get("reason") or "")
        if why.startswith("SPEC_FAILED"):
            named = _named_ids(why, wave_ids)
            if self.handoff_on and kind == "video" and "HANDOFF_PIN_STALE" in why and ident in named:
                # WP SO1: the design moved between the dispatch check and the spec (a still replaced, a predecessor take
                # replaced, a recompile): nothing was sent; the shot is handed off again on its new frame by the next pick
                _refund(it)
                self._handoff_stale(ident, "", "HANDOFF_PIN_STALE")
                if it["status"] == "PENDING":
                    it["reason"] = "NOT_SENT: HANDOFF_PIN_STALE"
                return
            if named and ident not in named:
                # AP1 r2: one shot's refusal (e.g. "KF_LEAD_FACE_WEAK: S516: ...") fails the whole wave spec; only the
                # named shot is flagged, its wave mates are refunded and stay PENDING for the next wave.
                _refund(it)
                it["reason"] = f"NOT_SENT: wave spec refused for {','.join(sorted(named))}"[:200]
                return
            if (self.ls_on or self.seq_on) and kind == "stills" and "DESIGN_STALE" in why and not it.get("stale_replans"):
                # S2 (D7): the recorded prompt predates a promote; one re-plan per still, then the same spec again
                _refund(it)
                it["stale_replans"] = 1
                it["reason"] = "NOT_SENT: DESIGN_STALE, re-plan before the next send"
                self.st.setdefault("design_replan", {"sig": "", "fails": 0, "attn": False})["stale"] = True
                return
            # AP1: the spec step runs before any lease or send, and the same spec fails the same way again:
            # refund the attempt and flag the item instead of burning its attempts on identical retries.
            _refund(it)
            self.set_status(kind, ident, "FLAGGED", why[:200])
            return
        if row.get("state") in ("NOT_RUN", "SKIPPED", "PENDING", "RUNNING", "SUBMITTED", "") or row.get("state") is None:
            _refund(it)   # nothing left the machine: the attempt is refunded
            it["reason"] = f"NOT_SENT: {row.get('reason') or row.get('state') or ''}"[:200]
        else:
            self._retry_or_cap(kind, ident, f"NOT_SENT: {row.get('reason') or row.get('state')}")

    def _retry_or_cap(self, kind: str, ident: str, why: str) -> None:
        it = self.st[kind][ident]
        if it["attempts"] >= self.max_attempts:
            self.set_status(kind, ident, "CAPPED",
                            why if kind == "video" or why.startswith(("TAKE_REJECTED", "KF_LEAD_FACE_WEAK") + KF_DRIFT_CODES)
                            else "KF_CHECK_UNRESOLVED")
        else:
            it["reason"] = str(why)[:200]
            if kind == "stills":
                it["take_index"] += 1

    def _detect_held(self, wid: str, row: Mapping[str, Any], meta: Mapping[str, Any]) -> Set[str]:
        if row.get("custody_jobs"):
            held = set()
            now = self.now()
            for job in row["custody_jobs"]:
                ids = set(job["ids"]) & set(meta["ids"])
                jd = str(job.get("job_dir") or "")
                for sid in ids:
                    self._hold(jd, sid, wid, meta["kind"], now)
                    if self.ls_on and job.get("settled"):
                        self.st["held"][f"{jd}|{sid}"]["next_try"] = now
                if ids and not jd:
                    self.stop("STOP_HELD", "held with no job dir known", sorted(ids))
                held.update(ids)
            return held
        children = [c for c in (row.get("children") or []) if isinstance(c, (list, tuple)) and len(c) > 1]
        amb = {str(c[0]) for c in children if c[1] == "AMBIGUOUS"}
        if not (row.get("broker_hold") or amb or row.get("intake_code") == "LANE_CUSTODY_AMBIGUOUS"):
            return set()
        ids = [i for i in meta["ids"] if i in amb] or list(meta["ids"])
        jd, now = str(row.get("job_dir") or ""), self.now()
        for i in ids:
            self._hold(jd, i, wid, meta["kind"], now)
        if not jd:
            self.stop("STOP_HELD", f"held with no job dir known: {','.join(ids)}", ids)
        return set(ids)

    def _hold(self, jd: str, sid: str, wid: str, kind: str, now: float) -> None:
        """F4: one held entry per (job, shot): two variant takes of one shot held in two jobs keep both pointers."""
        self.st["held"][f"{jd}|{sid}"] = {"since": now, "job_dir": jd, "sid": sid, "wave": wid, "tries": 0, "kind": kind,
                                          "next_try": now + self.cfg["reconcile_settle_s"]}

    def _held_ids(self) -> Set[str]:
        return {str(h.get("sid") or k) for k, h in self.st["held"].items()}

    def _vbreaker(self) -> Dict[str, Any]:
        """S6 (lane_stability_v1): the video breaker (``st["breaker"]`` is then the stills one)."""
        return self.st.setdefault("vbreaker", {"dead": 0, "open": False, "probes": 0, "next_probe_at": 0,
                                               "opened_at": 0, "cls": "", "attn": False})

    def _vb_open(self, cls: str, wait_s: float) -> None:
        """S6: open (or keep open) the video breaker; no video send before ``next_probe_at``."""
        b, now = self._vbreaker(), self.now()
        if not b["open"]:
            b.update(open=True, opened_at=now, attn=False)
            self.attention("OUTAGE_VIDEO", [], f"video breaker open ({cls}); stills go on, one video probe after "
                                               f"{int(wait_s)} s")
        b["cls"], b["next_probe_at"] = cls, now + wait_s

    def _video_unavailable(self, row: Mapping[str, Any]) -> bool:
        """S6: Muse refused video for the region / account (403 video_not_available): the runner marked the row, or a
        failed receipt of its job says so."""
        if row.get("video_unavailable") or str(row.get("reason") or "").startswith("VIDEO_UNAVAILABLE"):
            return True
        jd = str(row.get("job_dir") or "")
        return bool(jd) and any(LR.VIDEO_UNAVAILABLE_TEXT in t
                                for _s, t in LR.LaneRunner._failed_texts(str(self.muse / "jobs" / jd)))

    def _breaker(self, row: Mapping[str, Any], kind: str = "stills", probe: bool = False) -> None:
        if not row.get("job_dir"):
            return
        b = self._vbreaker() if self.ls_on and kind == "video" else self.st["breaker"]
        children = [c for c in (row.get("children") or []) if isinstance(c, (list, tuple)) and len(c) > 1]
        if row.get("lane_refused") == LANE_REFUSED:
            return   # WP S (i): a batch the lane refused before any send says nothing about Muse being up or down
        if self.ls_on and children and all(c[1] == "NOT_SENT" for c in children):
            return   # ship2-readiness W5 (D21): nothing reached Muse (broker refusal, stop before Enter): not a dead wave
        if row.get("producer_rc") == LR.EXIT_QUOTA_OUT and not any(c[1] in REGISTERED for c in children):
            return   # Dev Pkg #37: an account 24h quota-out is parked per-account in the broker, never a service outage
        if any(c[1] in REGISTERED for c in children):
            if b is self.st.get("vbreaker") and b["open"] and b.get("cls") == "VIDEO_UNAVAILABLE" and not probe:
                return   # S6 (Codex r2 #3): only the probe closes a 403 hold, not a wave queued before the 403
            b.update(dead=0, open=False, probes=0, attn=False)
            self.st["quota"]["probe"] = False
            return
        was_open = b["open"]
        b["dead"] += 1
        if was_open:
            b["probes"] += 1
        if b is self.st.get("vbreaker"):   # S6: no video until the next probe time; a failed probe backs off
            if was_open:
                b["next_probe_at"] = self.now() + min(self.cfg["probe_interval_s"] * 2 ** b["probes"],
                                                      self.cfg["probe_interval_max_s"])
            elif b["dead"] >= self.cfg["breaker_n"]:
                self._vb_open("NO_VIDEO", self.cfg["probe_interval_s"])
            return
        if b["dead"] >= self.cfg["breaker_n"] and not was_open:
            b.update(open=True, opened_at=self.now(), attn=False)

    # -- provider outage (ship2-readiness W5, D18) --
    def _outage_send(self, jd: str, sid: str, children: Sequence[Any]) -> bool:
        """The send of ``sid`` in job ``jd`` ended in a provider outage (403 video_not_available, an upstream-outage text
        in its failed receipt) or never left the machine (every child NOT_SENT). ``children`` = ``(shot, state)`` pairs.
        Anything else (a quality or policy failure, an open or registered child, no evidence) is False."""
        states = [str(c[1]) for c in children
                  if isinstance(c, (list, tuple)) and len(c) > 1 and str(c[0]) == sid]
        if not jd or not states or any(s in REGISTERED or s == "AMBIGUOUS" for s in states):
            return False
        if all(s == "NOT_SENT" for s in states):
            return True
        path = str(self.muse / "jobs" / jd)
        return sid in LR.LaneRunner._outage_ids(path) or any(
            s == sid and LR.VIDEO_UNAVAILABLE_TEXT in t for s, t in LR.LaneRunner._failed_texts(path))

    def _quota_unrendered_send(self, jd: str, sid: str, row: Mapping[str, Any], children: Sequence[Any]) -> bool:
        """Dev Pkg #37: ``sid`` failed unregistered because the leased account hit its 24h quota limit before rendering
        anything (``producer_rc == EXIT_QUOTA_OUT`` or explicit 24h quota receipt with no video/still produced)."""
        states = [str(c[1]) for c in children
                  if isinstance(c, (list, tuple)) and len(c) > 1 and str(c[0]) == sid]
        if not jd or not states or any(s in REGISTERED or s == "AMBIGUOUS" for s in states):
            return False
        if row.get("producer_rc") == LR.EXIT_QUOTA_OUT:
            return True
        path = str(self.muse / "jobs" / jd)
        return any(
            s == sid and any(q in t for q in QUOTA_UNRENDERED_TEXTS)
            for s, t in LR.LaneRunner._failed_texts(path)
        )

    def _quota_refund(self, kind: str, ident: str) -> bool:
        """Refund an unpaid 24h account quota-out send so pool quota exhaustion never caps an unrendered shot."""
        it = self.st[kind][ident]
        n = int(it.get("quota_refunds") or 0)
        if n >= QUOTA_REFUND_MAX:
            return False
        _refund(it)
        it["quota_refunds"] = n + 1
        if kind == "stills":
            it["take_index"] = int(it["take_index"]) + 1
        it["reason"] = "QUOTA_OUT_UNRENDERED: account hit 24h limit before rendering; attempt refunded"
        return True

    def _outage_refund(self, kind: str, ident: str) -> bool:
        """Give the attempt of a provider-outage send back (it never counts toward ``max_attempts_per_shot``), at most
        OUTAGE_REFUND_MAX times per item; False = the budget is used up and the send counts like any other."""
        it = self.st[kind][ident]
        n = int(it.get("outage_refunds") or 0)
        if n >= OUTAGE_REFUND_MAX:
            return False
        _refund(it)
        it["outage_refunds"] = n + 1
        if kind == "stills":
            it["take_index"] = int(it["take_index"]) + 1   # the closed attempt keeps its take identity
        it["reason"] = "PROVIDER_OUTAGE: nothing was rendered; the attempt is given back"
        return True

    # -- stills --
    def _proc_stills(self, wid: str, row: Mapping[str, Any], meta: Mapping[str, Any]) -> None:
        all_ids, jd = [i for i in meta["ids"] if i in self.stills], str(row.get("job_dir") or "")
        for i in all_ids:
            if wid in self.stills[i]["pending"]:
                self.stills[i]["pending"].remove(wid)
        # item 5b: the runner re-ran the spec without the ids it refused; those were never sent (refund + FLAGGED as a
        # whole-wave refusal did), the rest of the wave ran
        unsent = [i for i in all_ids if i in set(row.get("custody_unsent") or [])]
        for i in unsent:
            if self.stills[i]["status"] == "PENDING":
                self._unsent("stills", i, {"state": "NOT_RUN", "reason": "sibling shot custody held"}, all_ids)
        dropped = [i for i in all_ids if i in set(row.get("spec_dropped") or [])]
        for i in dropped:
            if self.stills[i]["status"] == "PENDING":
                self._unsent("stills", i, {"state": "FAILED", "reason": _spec_why(row)}, all_ids)
        ids = [i for i in all_ids if i not in dropped and i not in unsent]
        meta = {**meta, "ids": ids}
        if not jd:
            held = self._detect_held(wid, row, meta) if row.get("custody_jobs") else set()
            for i in ids:
                if i in held:
                    continue
                if row.get("state") == "DONE":   # F2: it ran; never refund or resend on missing evidence
                    if self.stills[i]["status"] == "PENDING":
                        self.set_status("stills", i, "FLAGGED", "DONE_WITHOUT_JOB_EVIDENCE")
                else:
                    self._unsent("stills", i, row, ids)
            return
        self.st["jobs"][jd] = {"wave": wid, "slots": ids}
        held = self._detect_held(wid, row, meta)
        self._breaker(row) if not held else None
        kf = _read_json(self.film_root / "takes" / "jobs" / jd / "kf_check.json", None)
        kf = kf if isinstance(kf, dict) else None
        results = [r for r in ((kf or {}).get("results") or []) if isinstance(r, dict)]
        uncounted = self._uncounted_shots(jd)
        for i in ids:
            it = self.stills[i]
            if i in held or it["status"] != "PENDING":
                continue
            if i in uncounted:
                self._undelivered("stills", i, uncounted[i])
                continue
            if row.get("lane_refused") == LANE_REFUSED:
                n = it["refused_unsent"] = int(it.get("refused_unsent") or 0) + 1
                if n <= REFUSED_UNSENT_MAX:
                    _refund(it)
                    it["take_index"] = int(it["take_index"]) + 1
                    it["reason"] = "NOT_SENT: the lane refused the batch before any send"
                    continue
                self._retry_or_cap("stills", i, "NOT_SENT: refused before send, again")
                continue
            mine = [r for r in results if (r.get("shot_id") or r.get("slot_id")) == i]
            passes = [r for r in mine if str(r.get("verdict") or "").upper() == "PASS"]
            if self.ls_on and mine:   # S3 (D3): a take the provider returned off 16:9 is redone, not judged
                off = [self._take_aspect(r) for r in mine]
                if all(off) and self._aspect_redo(i, off[-1]):
                    continue
            if passes:
                self._promote(i, passes[-1])
            elif (not mine and self._quota_unrendered_send(jd, i, row, row.get("children") or [])
                    and self._quota_refund("stills", i)):
                continue
            elif (self.ls_on and not mine and self._outage_send(jd, i, row.get("children") or [])
                    and self._outage_refund("stills", i)):
                continue
            elif kf is not None and (str(kf.get("status") or "").upper() == "NOT_RUN"
                                     or any(str(r.get("verdict") or "").upper() == "NOT_RUN" for r in mine)):
                self.set_status("stills", i, "FLAGGED", f"KF_NOT_RUN:{_kf_not_run_note(kf, mine)}"[:200])
                self._judge_candidate(i, mine)
            elif any(str(r.get("verdict") or "").upper() == "UNVERIFIED_BY_DESIGN" for r in mine):
                # AP1: the staging hides the face the check needs (head down, back to camera); an identical resend
                # gets the same verdict, so the still goes to agent review instead of burning its attempts.
                notes = next((r.get("notes") for r in mine if r.get("notes")), None) or []
                self.set_status("stills", i, "FLAGGED", f"KF_UNVERIFIED_BY_DESIGN:{notes[0] if notes else ''}"[:200])
                self._judge_candidate(i, mine)
            else:
                self._retry_or_cap("stills", i, self._drift_redraw(i, mine) or "KF_CHECK_UNRESOLVED")

    def _take_aspect(self, krow: Mapping[str, Any]) -> str:
        p = Path(str(krow.get("path") or ""))
        if not str(krow.get("path") or ""):
            return ""
        return _off_aspect(p if p.is_absolute() else self.muse / p)

    def _aspect_redo(self, ident: str, why: str) -> bool:
        """S3 (D3): the provider sometimes returns 3:2 for a 16:9 ask; the same request comes back right later (GLOVES
        t4). Up to ASPECT_REDO_MAX times the attempt is given back and the still is sent again at the next take
        number; the render still counts for the ledger cap, whose ceiling grows by the same redo. False = no redo left
        (the miss is then a quality attempt)."""
        it = self.stills[ident]
        n = int(it.get("aspect_redos") or 0)
        if n >= ASPECT_REDO_MAX:
            return False
        _refund(it)
        it["aspect_redos"] = n + 1
        it["take_index"] = int(it["take_index"]) + 1
        it["reason"] = f"ASPECT_REDO: {why}"[:200]
        return True

    def _drift_redraw(self, ident: str, rows: Sequence[Mapping[str, Any]]) -> str:
        """take_drift_gate_v1: a keyframe that FAILED for size / light drift is redrawn through the same attempt-capped retry
        as any failed keyframe, with the check's correction sentence on the next prompt. Returns the reason ("" = none:
        no drift code, so a flag-OFF run is unchanged)."""
        for r in reversed(list(rows)):
            codes = [c for c in KF_DRIFT_CODES if c in (r.get("reasons") or [])]
            if str(r.get("verdict") or "").upper() == "FAIL" and codes:
                if r.get("correction"):
                    self.stills[ident]["correction"] = str(r["correction"])
                return f"{codes[0]}: keyframe drifted from the plan"
        return ""

    def _g5_on(self) -> bool:
        """WP G5 (story_bible world_rules.gap_g5_v1; missing/false = OFF: nothing below runs)."""
        bible = _read_json(self.muse / "story_bible.json", {})
        rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
        return isinstance(rules, Mapping) and rules.get("gap_g5_v1") is True

    def _assemble_prewarm_on(self) -> bool:
        """assemble_prewarm_v1 (SO6; story_bible world_rules, needs assemble_fast_v1; missing/false = OFF: nothing runs)."""
        bible = _read_json(self.muse / "story_bible.json", {})
        rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
        return isinstance(rules, Mapping) and rules.get("assemble_prewarm_v1") is True and rules.get("assemble_fast_v1") is True

    def _kick_assemble_prewarm(self) -> None:
        """assemble_prewarm_v1 (SO6): after a round's verdicts are applied, normalise the colour scenes that have no
        shot still being produced (``muse assemble-prewarm``: CPU only, no sends, no master) in a background thread.
        One at a time, and only when the set of passed takes changed since the last kick. Failures are never fatal."""
        if not self._assemble_prewarm_on():
            return
        t = getattr(self, "_prewarm_thread", None)
        if t is not None and t.is_alive():
            return
        if self.st.get("stop"):   # a stopped lane (STOP_DISK, STOP_QUOTA, ...) starts no new CPU or disk work
            return
        passed = sorted(i for i, it in self.video.items() if it["status"] == "PASS")
        if not passed:
            return
        open_ids = sorted(i for i, it in self.video.items() if it["status"] == "PENDING")
        sig = (passed, open_ids)   # a scene whose last open shot just resolved changes `open` only
        if sig == getattr(self, "_prewarm_sig", None):
            return
        self._prewarm_sig = sig
        argv = [self.py, "-m", "muse_studio.cli", "assemble-prewarm", str(self.muse), "--open-shots", ",".join(open_ids)]

        def _run() -> None:
            try:
                rc, _out = self.muse_cmd(argv)
                self._jsonl("autopilot_summary.jsonl", {"assemble_prewarm": rc, "open": len(open_ids), "passed": len(passed)})
            except Exception:   # noqa: BLE001 - an optimisation must never stop the film
                pass

        try:
            self._prewarm_thread = threading.Thread(target=_run, name="assemble-prewarm", daemon=True)
            self._prewarm_thread.start()
        except Exception:   # noqa: BLE001 - e.g. "can't start new thread": an optimisation must never stop the film
            self._prewarm_thread = None
            self._prewarm_sig = None

    def _was_approved(self, ident: str) -> bool:
        it = self.stills[ident]
        return bool(it.get("promoted") or it.get("moved_to")) or any(
            r.get("id") == ident for r in self._approval_rows() if isinstance(r, Mapping))

    def _hold_for_review(self, ident: str, path: str, krow: Mapping[str, Any]) -> None:
        """WP G5 (s3 S004): a restaged take of an already approved still passed the keyframe check only. That check
        missed a wrong prop once, so it never replaces an approved still on its own: the approved still goes back to its
        design target, the take waits for a review verdict (``approve ID=<take>`` promotes it with --replace)."""
        it = self.stills[ident]
        tgt, back = self.design_target(ident), Path(str(it.get("moved_to") or ""))
        if tgt is not None and not tgt.exists() and it.get("moved_to") and back.is_file():
            tgt.parent.mkdir(parents=True, exist_ok=True)
            os.replace(back, tgt)
            it["restored_from"], it["moved_to"] = str(back), ""
        it["review_candidate"], it["review_kf"] = path, dict(krow)
        self.set_status("stills", ident, "FLAGGED", f"RESTAGE_NEEDS_REVIEW:{path}"[:200])
        self.attention("REVIEW", [ident], f"approved still kept; review the restaged take {path}, then approve "
                                          f"{ident}=<take> to replace it")

    def _promote(self, ident: str, krow: Mapping[str, Any], *, signed: str = SIGNED,
                 judge: Optional[Mapping[str, Any]] = None) -> None:
        it, path = self.stills[ident], str(krow.get("path") or "")
        if it.get("redo") and self._g5_on() and self._was_approved(ident):
            self._hold_for_review(ident, path, krow)
            return
        # a re-keyed still (requeue / restage) replaces its design image: the old one is archived, not a conflict
        rc, out = self._muse([self.py, "-m", "muse_studio.cli", "lane-design", str(self.muse), "promote",
                              "--shot-id", ident, "--take", path] + (["--replace"] if it.get("redo") else [])
                             + (["--expect-sha256", str(judge.get("take_sha256") or "")] if judge is not None else []))
        if LR.runtime_fault(rc, out):
            # W6: the still has its passing take; the promote is owed (never a flag, never another send)
            if judge is None:
                it["promote_owed"] = dict(krow)
            self._faulted()
            return
        res = _json_out(out)
        code = str(res.get("code") or "")
        if code == "TAKE_REJECTED" and self.ls_on and "BAD_ASPECT_RATIO" in str(res.get("reason") or "") \
                and self._aspect_redo(ident, str(res.get("reason") or "")):
            return   # S3: the same technical redo as an off-aspect take caught at intake
        if code in ("TAKE_REJECTED", "KF_LEAD_FACE_WEAK"):
            # AP1: the take failed the image check (e.g. Muse returned 3:2 for a 16:9 ask): a provider miss, not a
            # design fault, so the still is sent again under the attempt cap instead of being flagged. Slice 2 fixes:
            # the same for a still whose lead face the approval-time precheck refused (a re-roll of that still).
            self._retry_or_cap("stills", ident, f"{code}: {res.get('reason') or ''}")
            return
        if not (res.get("ok") is True or code == "ALREADY_PROMOTED"):
            tail = (out or "").strip().splitlines()[-1:] if not code else []
            self.set_status("stills", ident, "FLAGGED", (code or f"PROMOTE_RC_{rc}" + (f": {tail[0]}" if tail else ""))[:200])
            return
        sha = _sha256(Path(path))
        if judge is not None and (str(res.get("sha256") or "") != judge.get("take_sha256") or sha != judge.get("take_sha256")):
            # SO2: the promoted bytes are not the judged bytes (file replaced in between): no signature, no PASS
            self.set_status("stills", ident, "FLAGGED", "JUDGE_STALE_SHA")
            return
        if judge is not None:   # SO2: a per-line read, so a torn line never hides (or duplicates) the signed row
            done = self._approval_recorded(ident, sha, signed)
        else:
            done = (ident, sha) in {(r.get("id"), r.get("sha256")) for r in self._approval_rows()}
        if not done and not self._jsonl(
                "approvals.jsonl", {"at": self.iso(), "kind": "still", "id": ident, "take": path, "sha256": sha,
                                    "kf_verdict": dict(krow), "signed": signed,
                                    **({"judge": dict(judge)} if judge is not None else {})}):
            self.set_status("stills", ident, "FLAGGED", "APPROVAL_NOT_RECORDED")   # F5: no signature, no PASS
            return
        if judge is not None and not self._approval_recorded(ident, sha, signed):
            # SO2: the row must read back (a torn earlier line would swallow it): no readable signature, no PASS
            self.set_status("stills", ident, "FLAGGED", "APPROVAL_NOT_RECORDED")
            return
        it.update(promoted=path, redo=False, correction="")
        self.set_status("stills", ident, "PASS", "")
        self.st["metrics"]["still_pass_at"][ident] = self.now()
        self._release_still_dependents(self.muse, self.stills, "REQUEUE:design dep passed")
        for sid, need in self.cfg["needs"].items():
            sh = self.video.get(sid)
            if sh and ident in need and sh["status"] == "PENDING" and all(self.stills[n]["status"] == "PASS" for n in need) \
                    and not self._bound(sid, need):
                self.set_status("video", sid, "FLAGGED", "FIRST_FRAME_NOT_BOUND")

    def _settle_owed_promotes(self) -> None:
        """W6: promote the passing takes a run-level fault left unpromoted."""
        for i, it in list(self.stills.items()):
            if self.run_fault or self.st["stop"]:
                return
            if it.get("promote_owed") and it["status"] == "PENDING":
                self._promote(i, it.pop("promote_owed"))
                self.save()

    def _approval_recorded(self, ident: str, sha: str, signed: str) -> bool:
        """SO2: a readable approvals row for ``ident`` + ``sha`` signed ``signed`` (line by line: a torn line is
        skipped, not fatal)."""
        try:
            lines = self._approvals().read_text(encoding="utf-8").splitlines()
        except OSError:
            return False
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("id") == ident and r.get("sha256") == sha and r.get("signed") == signed:
                return True
        return False

    def _approval_rows(self) -> List[Dict[str, Any]]:
        try:
            rows = [json.loads(ln) for ln in self._approvals().read_text(encoding="utf-8").splitlines() if ln.strip()]
            return [r for r in rows if isinstance(r, dict) and r.get("verdict", "PASS") == "PASS"]
        except (OSError, ValueError):
            return []

    def _bound(self, sid: str, need: Sequence[str]) -> bool:
        """The shot's manifest first frame is one of its promoted design stills (same file or same bytes)."""
        ff = str(self.manifest_shot(sid).get("first_frame_path") or "")
        if not ff:
            return False
        p = Path(ff) if Path(ff).is_absolute() else self.muse / ff
        sha = _sha256(p) if p.is_file() else ""
        for n in need:
            tgt = self.design_target(n)
            if tgt is not None and p.exists() and tgt.exists() and p.resolve() == tgt.resolve():
                return True
            prom = self.stills[n].get("promoted")
            if sha and prom and _sha256(Path(prom)) == sha:
                return True
        return False

    # -- video --
    def _proc_video(self, wid: str, row: Mapping[str, Any], meta: Mapping[str, Any]) -> None:
        row_in = row
        all_ids, jd = [i for i in meta["ids"] if i in self.video], str(row.get("job_dir") or "")
        unsent = set(row.get("custody_unsent") or [])
        for sid in all_ids:   # SPEC_TAKES_V1: the take 1 settled first: a spare not built yet is not needed any more
            if self.video[sid].get("spare_ok") == wid:
                self.video[sid].pop("spare_ok")
                self.st["metrics"]["spares_dropped"] = self.st["metrics"].get("spares_dropped", 0) + 1
        # SPEC_TAKES_V1: a spare that never left gives back only its own attempt; its shot is decided from the take 1
        gone = self._spare_gone(wid, row, all_ids, unsent) if meta.get("spare") else set()
        so5 = bool(meta.get("so5"))   # WP SO5: the stored wave shape, not the flag now (a resume after a flag flip)
        if so5 and not meta.get("spare"):   # WP SO5: a twin that never left, like a spare, but no attempt
            gone = self._twin_gone(wid, row, meta, all_ids, unsent)
        for sid in all_ids:
            if sid in unsent and sid not in gone:
                if wid in self.video[sid]["pending"]:
                    self.video[sid]["pending"].remove(wid)
                if so5 and _item_take(meta, sid) == 1 and self.video[sid]["pending"]:
                    # WP SO5: its twins are still out: the last one back decides (once), from this row if none leaves
                    self.video[sid]["spare_t1_row"] = {"state": "NOT_RUN", "reason": "sibling shot custody held",
                                                       "wave_ids": list(all_ids)}
                    continue
                if self.video[sid]["status"] == "PENDING":
                    self._unsent("video", sid, {"state": "NOT_RUN", "reason": "sibling shot custody held"}, all_ids)
        all_ids = [i for i in all_ids if i not in unsent or i in gone]
        children = [c for c in (row.get("children") or []) if isinstance(c, (list, tuple)) and len(c) > 1]
        reg = {str(c[0]) for c in children if c[1] in REGISTERED}
        # WP S (i): the runner marked the wave as refused by the lane before any send and intake proved these NOT_SENT
        refused = {str(c[0]) for c in children if c[1] == "NOT_SENT"} if row.get("lane_refused") == LANE_REFUSED else set()
        dropped = {i for i in all_ids if i in set(row.get("spec_dropped") or []) and i not in gone}   # item 5b
        ids = [i for i in all_ids if i not in dropped and i not in gone]
        for sid in dropped:
            it = self.video[sid]
            if wid in it["pending"]:
                it["pending"].remove(wid)
            it["spec_refused"] = _spec_why(row)
        uncounted = self._uncounted_shots(jd)   # W1: closed as never delivered by the wave's own intake
        for sid in ids:
            it = self.video[sid]
            if wid in it["pending"]:
                it["pending"].remove(wid)
            if sid in uncounted:
                it["undelivered_wave"] = uncounted[sid]
            if meta.get("spare") or (so5 and not it["pending"]):   # WP SO5: the last take back decides
                it.pop("spare_t1_row", None)
            elif any((self.st["wmeta"].get(w) or {}).get("spare") for w in it["pending"]) or (
                    so5 and it["pending"] and _item_take(meta, sid) == 1):   # WP SO5: twins still out
                # SPEC_TAKES_V1: the take 1 row, for the verdict if its spare never leaves (e.g. a SPEC_FAILED refusal)
                it["spare_t1_row"] = {**{k: row.get(k) for k in ("state", "reason", "job_dir", "qc_unverified")
                                         if row.get(k) is not None}, "wave_ids": list(ids)}   # a refusal names its shots
                if so5 and sid in refused:
                    it["spare_t1_row"]["t1_lane_refused"] = True   # WP SO5: the take 1 was refused before any send
            it["sent_any"] = it["sent_any"] or (bool(jd) and sid not in refused and sid not in uncounted)
            it["reg_any"] = it["reg_any"] or sid in reg or (bool(jd) and not children)
            if row.get("qc_unverified") and (sid in reg or (bool(jd) and not children)):
                it["qc_unv_any"] = True   # Codex final H: kept per shot, a sibling variant's later row must not drop it
            if not jd and row.get("state") == "DONE":
                it["done_no_ev"] = True   # F2: that wave ran, its result is unknown: never refund, retry or resend
        meta = {**meta, "ids": ids}
        held = self._detect_held(wid, row, meta) if ids else set()
        if jd:
            self.st["jobs"][jd] = {"wave": wid, "slots": ids}
            if not held:
                self._breaker(row, "video", bool(meta.get("vprobe")))
        if self.ls_on and jd:   # W5: one unregistered send that was no provider outage makes the attempt count
            for sid in ids:
                if sid not in held and sid not in reg | refused and sid not in uncounted and children \
                        and not self._outage_send(jd, sid, children) \
                        and not self._quota_unrendered_send(jd, sid, row_in, children):
                    self.video[sid]["counted_fail"] = True
        # S6 (lane_stability_v1): a 403 video_not_available is a provider block, not a render: refund, no resend loop
        vu = self.ls_on and self._video_unavailable(row_in)
        if vu:
            self._vb_open("VIDEO_UNAVAILABLE", self.cfg["probe_interval_max_s"])
        report = _read_json(self.muse / "qc_audit_report.json", {}) if jd or gone else {}
        rows = {sid: self._spare_take1_row(sid) for sid in gone if not (so5 and self.video[sid]["pending"])}
        for sid in all_ids:
            it = self.video[sid]
            row = rows.get(sid, row_in)
            if sid in held or it["status"] != "PENDING" or it["pending"]:
                continue   # held / settled / a sibling (variant) wave still in flight: its verdict decides
            undelivered = it.pop("undelivered_wave", "")
            if undelivered and not it["sent_any"] and not it.get("done_no_ev"):
                it.pop("spec_refused", None)
                self._undelivered("video", sid, str(undelivered))
                continue
            spec_why = it.pop("spec_refused", "")
            if spec_why and not it["sent_any"] and not it.get("done_no_ev"):
                self._unsent("video", sid, {"state": "FAILED", "reason": spec_why}, all_ids)   # item 5b: never sent
                continue   # (a dropped shot whose sibling take was sent is decided from that take below)
            if (sid in refused and row is row_in or row.get("t1_lane_refused")) and not it["sent_any"]:
                # WP S (i): the lane refused this batch before any send (e.g. ACCOUNT_NOT_ACTIVE): give the attempt back
                # and queue the shot again, a bounded number of times, instead of burning an attempt per refusal
                n = it["refused_unsent"] = int(it.get("refused_unsent") or 0) + 1
                if n <= REFUSED_UNSENT_MAX:
                    _refund(it)
                    it["reason"] = "NOT_SENT: the lane refused the batch before any send"
                    continue
                self._retry_or_cap("video", sid, "NOT_SENT: refused before send, again")
                continue
            no_ev = bool(it.get("done_no_ev"))
            if not it["sent_any"] and (no_ev or row.get("state") == "DONE"):   # F2: it ran; never refund or resend
                self.set_status("video", sid, "FLAGGED", "DONE_WITHOUT_JOB_EVIDENCE")
            elif not it["sent_any"]:
                self._unsent("video", sid, row, row.get("wave_ids", ids) if sid in rows else ids)
            elif not it["reg_any"] and vu and not no_ev:
                _refund(it)   # S6: nothing was rendered; the shot waits for the video breaker's probe
                it["reason"] = "VIDEO_UNAVAILABLE: 403 video_not_available, refunded"
            elif not it["reg_any"]:
                if no_ev:
                    self.set_status("video", sid, "FLAGGED", "DONE_WITHOUT_JOB_EVIDENCE")
                elif self._quota_unrendered_send(jd, sid, row, children) and self._quota_refund("video", sid):
                    pass
                elif not (self.ls_on and not it.get("counted_fail") and self._outage_refund("video", sid)):
                    self._retry_or_cap("video", sid, "NOT_REGISTERED")
            elif row.get("qc_unverified") or it.get("qc_unv_any"):
                # THROUGHPUT_WP1 (Codex pre-1 H1): a registered take whose QC was never proven: never MISSING -> retry
                # (a new send). Codex final H: also when that was a sibling variant's row; only a proven PASS in the
                # report of a QC-verified row settles the shot otherwise.
                status, reason, lines = (("", "", []) if row.get("qc_unverified") else shot_verdict(report, sid))
                if status == "PASS":
                    self._apply_video(sid, status, reason, lines, meta=meta, row=row)
                else:
                    self.set_status("video", sid, "FLAGGED", "QC_UNVERIFIED")
            else:
                status, reason, lines = shot_verdict(report, sid)
                if no_ev and status != "PASS":   # a sibling's take passed = settled; anything else would resend
                    self.set_status("video", sid, "FLAGGED", "DONE_WITHOUT_JOB_EVIDENCE")
                else:
                    self._apply_video(sid, status, reason, lines, meta=meta, row=row)

    def _apply_video(self, sid: str, status: str, reason: str, lines: List[str], *, meta: Mapping[str, Any],
                     row: Mapping[str, Any]) -> None:
        it = self.video[sid]
        if status == "PASS":
            if take_drift_unchecked(_read_json(self.muse / "qc_audit_report.json", {}), sid):
                # take_drift_gate_v1 group 15: a take the gate could not judge is never kept silently: review forced
                it.update(reason="TAKE_DRIFT_UNCHECKED", rejected=False)
                self.set_status("video", sid, "FLAGGED", "TAKE_DRIFT_UNCHECKED")
                return
            it.update(reason="", rejected=False)
            self.set_status("video", sid, "PASS", "")
            return
        if reason == "LANE_CUSTODY_AMBIGUOUS":
            jd = str(row.get("job_dir") or "")
            self._hold(jd, sid, str(meta.get("wave", "")), "video", self.now())
            if not jd:
                self.stop("STOP_HELD", f"{sid} is LANE_CUSTODY_AMBIGUOUS and no job dir is known", [sid])
        elif reason in MISSING_REASONS:
            self._retry_or_cap("video", sid, reason)
        elif reason == "CUT_OVERRIDE":
            self.set_status("video", sid, "FLAGGED", "CUT_OVERRIDE")
        elif reason == "QC_REJECT":
            self._route(sid, lines)
        else:
            self.set_status("video", sid, "FLAGGED", reason or "UNKNOWN_VERDICT")

    def _route(self, sid: str, lines: List[str]) -> None:
        it = self.video[sid]
        codes = defect_codes(lines)
        if any(re.search(r"\bDEFECT_CAMERA_TRAJECTORY_UNVERIFIED\b", str(ln)) for ln in lines):
            it.update(last_defect="CAMERA_TRAJECTORY_UNVERIFIED", rejected=True,
                      route={"action": "CLASSIFY", "defect_codes": codes, "actions": ["CLASSIFY"]})
            self.set_status("video", sid, "FLAGGED", "CAMERA_TRAJECTORY_UNVERIFIED")
            return
        drift = take_drift_codes(lines)
        if drift and self._route_take_drift(sid, lines, drift):
            return
        if ("IDENTITY_DRIFT" in codes and set(codes) <= {"IDENTITY_DRIFT", "PROVIDER_ARTEFACT"}
                and not it.get("drift_resent") and _drift_in_take(lines)):
            # AP1 S605/S613 + Dev Pkg #37: the face drifts only later in the take (often right after a mid-clip
            # HARD_CUT / INTERNAL_SCENE_CUT) and the keyframe matches the anchor: the still is not the cause.
            # adds "keyframe itself is off identity" otherwise): the still is not the cause. Re-keying a good still
            # wasted a still and, at the still's cap, flagged the shot with no send. Resend the take once; a second
            # drift on this shot takes the restage route (quality stop rule: 2nd occurrence -> change approach).
            it.update(last_defect="IDENTITY_DRIFT", rejected=True, drift_resent=True,
                      route={"action": "resend_take", "defect_codes": codes, "actions": ["resend_take"]})
            it["reason"] = "RETRY_TAKE:IDENTITY_DRIFT_IN_TAKE"
            return
        route = self.router.route_defects(sid, codes, failed_attempts=it["attempts"], max_attempts=self.max_attempts)
        action = str(route.get("action") or "")
        # THROUGHPUT_WP1 item 5c: the same raw defect (e.g. HARD_CUT) twice on one shot is not transient: re-key the
        # still at the 2nd occurrence instead of a blind 3rd send. Only when the re-key can happen (a still to restage,
        # no sharer already PASSed on it); otherwise the router's answer stands.
        seen = it.setdefault("defects_seen", {})
        raw = list(dict.fromkeys(m.group(1) for ln in lines for m in re.finditer(r"DEFECT_([A-Z0-9_]+)", str(ln))))
        repeat = [c for c in raw if seen.get(c, 0) >= 1]
        for c in raw:
            seen[c] = int(seen.get(c, 0)) + 1
        if action == "retry_transient_once" and repeat and self.cfg["needs"].get(sid) \
                and not any(self.video[o]["status"] == "PASS" for o in self._sharers(sid)):
            action = "restage_start_still"
            route = {**route, "actions": list(route.get("actions") or []) + [f"early_rekey:{repeat[0]}"]}
        it.update(last_defect=codes[0] if codes else "", rejected=True,
                  route={"action": action, "defect_codes": list(route.get("defect_codes") or codes),
                         "actions": list(route.get("actions") or [])})
        if action in RESTAGE_ACTIONS:
            self._restage(sid, action)
        elif action == "retry_transient_once":
            it["reason"] = "RETRY_TRANSIENT"
        else:
            self.set_status("video", sid, "FLAGGED", action or "NO_ROUTE")

    def _sharers(self, sid: str) -> List[str]:
        mine = set(self.cfg["needs"].get(sid, []))
        return [o for o in self.video if o != sid and mine & set(self.cfg["needs"].get(o, []))]

    def _route_take_drift(self, sid: str, lines: List[str], drift: List[str]) -> bool:
        """take_drift_gate_v1: a take that drifted from the plan (origin MODEL). Keyframe right -> 1st: re-send the take
        with the correction sentence; 2nd (or no attempt left): shorten / split the beat, flagged for the agent (another
        send would repeat a prompt that already failed). Keyframe wrong (the only case that touches the still) ->
        restage. False = the take has another defect the router must decide; the correction is stored either way, so no
        later send of this shot goes out without it."""
        it = self.video[sid]
        record = take_drift_record(_read_json(self.muse / "qc_audit_report.json", {}), sid)
        # one sentence set per tripped code, the latest measurement wins: light then size keeps both holds
        texts = dict(it.get("take_corrections") or {})
        for code in drift:
            one = {**record, "items": {k: v for k, v in (record.get("items") or {}).items()
                                       if code in ((v or {}).get("reasons") or [])},
                   "reasons": [code] if code in (record.get("reasons") or []) else []}
            texts[code] = retake_correction(one, [code])
        it["take_corrections"] = texts
        other = [ln for ln in lines if not any(f"DEFECT_{c}" in str(ln) for c in TAKE_DRIFT_CODES)]
        extra = defect_codes(other)
        names = list(dict.fromkeys(drift + extra))
        route = {"defect_codes": names, "origin": "MODEL"}
        if any(KF_OFF_NOTE in str(ln) or "DEFECT_KF_" in str(ln) for ln in lines):
            action = "restage_start_still"
            it.update(last_defect=drift[0], rejected=True,
                      route={**route, "action": action, "actions": [action], "origin": "PIPELINE"})
            self._restage(sid, action)
            return True
        resendable = {"CAMERA_INSTABILITY", "PROVIDER_ARTEFACT"} | ({"IDENTITY_DRIFT"} if _drift_in_take(other) else set())
        if not set(extra) <= resendable:
            return False
        if not it.get("take_drift_resent") and it["attempts"] < self.max_attempts:
            it.update(last_defect=drift[0], rejected=True, take_drift_resent=True,
                      route={**route, "action": "resend_take", "actions": ["resend_take"]})
            it["reason"] = f"RETRY_TAKE:{drift[0]}"
            return True
        starts = [r.get("from_s") for r in record.get("spans") or [] if isinstance(r, Mapping)]
        it.update(last_defect=drift[0], rejected=True,
                  route={**route, "action": SPLIT_ACTION, "actions": [SPLIT_ACTION],
                         **({"drift_from_s": min(starts)} if starts else {})})
        self.set_status("video", sid, "FLAGGED", SPLIT_ACTION)
        return True

    def _restage(self, sid: str, action: str) -> None:
        it, needs = self.video[sid], self.cfg["needs"].get(sid, [])
        if not needs:
            self.set_status("video", sid, "FLAGGED", "NO_STILL_TO_RESTAGE")
            return
        sharers = self._sharers(sid)
        if any(self.video[o]["status"] == "PASS" for o in sharers):
            self.set_status("video", sid, "FLAGGED", "RESTAGE_SHARED_STILL")
        elif any(self.video[o]["pending"] for o in sharers):
            it["status"], it["reason"] = "RESTAGE_WAIT", f"RESTAGE_WAIT:{action}"   # R4: decide after the sharer settles
        elif all(str(self.stills[n].get("reason") or "").startswith("AGENT_REVIEW_PASS:") for n in needs):
            # Dev Pkg #37: never silently overwrite an explicitly human/agent-approved still from an auto video miss;
            # retry the video take while within max_attempts, otherwise flag for explicit review.
            if int(it.get("attempts") or 0) < self.max_attempts:
                it["reason"] = "RETRY_TAKE:SIGNED_STILL_HELD"
            else:
                self.set_status("video", sid, "FLAGGED", "RESTAGE_SIGNED_STILL")
        else:
            for n in needs:
                s = self.stills[n]
                if s["redo"] and s["status"] == "PENDING":
                    continue   # one restage, not two
                s.update(status="PENDING", redo=True, correction=RESTAGE_TEXT, reason=f"RESTAGE:{sid}")
                s["take_index"] += 1
            it["status"], it["reason"] = "PENDING", f"RESTAGE:{action}"

    def _reeval_restage(self) -> None:
        for sid, it in self.video.items():
            if it["status"] == "RESTAGE_WAIT" and not any(self.video[o]["pending"] for o in self._sharers(sid)):
                it["status"] = "PENDING"
                self._restage(sid, (it.get("route") or {}).get("action", "restage_start_still"))

    # -- picking and building --
    def _inflight(self) -> bool:
        return any(it["pending"] for kind in ("stills", "video") for it in self.st[kind].values())

    def pick(self, single: bool = False, both: bool = False) -> Tuple[List[str], List[str]]:
        """(stills, video) ready to send now: not in flight, not held. Round mode: stills first, else video."""
        if self.handoff_on and self.ls_on:
            self._recheck_first_frames()
        if self.judge_on:
            self._judge_stills()   # WP SO2: before a FLAGGED still marks the shots that need it
            if self._faulted():    # W6: nothing is flagged or built from a run that cannot run
                return [], []
        # WP-C: before the stills are picked, so a keyframe sent back by the continuity judge goes out in this pick
        sc_hold = self._still_continuity() if self.sc_on else set()
        if self.sc_on and (self._faulted() or self.st["stop"]):
            return [], []
        held = self._held_ids()
        for i, it in self.stills.items():   # a still PENDING at its cap can never be sent again
            if it["status"] == "PENDING" and not it["pending"] and it["attempts"] >= self.max_attempts                     and i not in held and not it.get("promote_owed"):   # a held one has a result still to be read (_consume_reconciled decides)
                self.set_status("stills", i, "CAPPED", "KF_CHECK_UNRESOLVED")
        s = [i for i, it in self.stills.items() if it["status"] == "PENDING" and not it["pending"] and i not in held
             and not it.get("promote_owed")]
        s = [i for i in s if self._review_gate(i)]   # GATE_WP: scene keyframes wait for the preprod review
        sdeps = self._still_deps(self.muse, self.stills)   # item 5d: views wait for their anchor and refs
        if sdeps:
            ready = []
            for i in s:
                bad = [d for d in sdeps.get(i, ()) if self.stills[d]["status"] in ("FLAGGED", "CAPPED")]
                if bad:
                    self.set_status("stills", i, "FLAGGED", f"STILL_DEP_{self.stills[bad[0]]['status']}:{bad[0]}")
                elif all(self.stills[d]["status"] == "PASS" for d in sdeps.get(i, ())):
                    ready.append(i)
            s = ready
        if self.seq_on and sdeps:
            master_passed = sorted(
                {
                    d
                    for deps_i in sdeps.values()
                    for d in deps_i
                    if d.startswith("KF_") and (self.stills.get(d) or {}).get("status") == "PASS"
                }
            )
            m_sig = hashlib.sha256(json.dumps(master_passed).encode("utf-8")).hexdigest()[:16] if master_passed else ""
            dr_seq = self.st.setdefault("design_replan", {"sig": "", "fails": 0, "attn": False})
            need_seq_replan = bool(dr_seq.get("stale") or (m_sig and m_sig != dr_seq.get("seq_master_sig", "")))
            if need_seq_replan:
                if not self._inflight():
                    if self._replan_once(dr_seq, master_passed, self._scene_kf_ids()):
                        dr_seq["stale"] = False
                        dr_seq["seq_master_sig"] = m_sig
                else:
                    s = [i for i in s if not any(d.startswith("KF_") for d in sdeps.get(i, ()))]
        if self.ls_on and s:   # S1 cap first (Codex r2 #6): a design still capped here settles the design phase now
            s = self._render_cap(s, [])[0]
        if self.ls_on and s:   # S2 (D2/D7): scene keyframes wait for the design stills and one re-plan after them
            s = self._design_phase(s)
        v: List[str] = []
        deps = self._chain_deps() if self._chain_on() else {}
        for sid, it in self.video.items():
            if it["status"] != "PENDING" or it["pending"] or sid in held:
                continue
            if it.get("done_no_ev"):
                self.set_status("video", sid, "FLAGGED", "DONE_WITHOUT_JOB_EVIDENCE")
                continue
            if not self._rating_gate(sid):   # GATE_WP (M3): RED / unrated never reaches a send
                continue
            need = self.cfg["needs"].get(sid, [])
            bad = [n for n in need if self.stills[n]["status"] in ("FLAGGED", "CAPPED")]
            if bad:
                self.set_status("video", sid, "FLAGGED", f"STILL_{self.stills[bad[0]]['status']}:{bad[0]}")
            elif it["attempts"] >= self.max_attempts:
                self.set_status("video", sid, "CAPPED", it["reason"] or "ATTEMPTS")
            elif all(self.stills[n]["status"] == "PASS" for n in need) and not self._chain_wait(sid, deps) \
                    and sid not in sc_hold:
                v.append(sid)
        if self.ls_on and v:
            v = self._render_cap([], v)[1]
        if single and s and self.ls_on and self.st["breaker"]["open"]:
            # ship2-readiness W5 (D20): the stills breaker is only answered by a still; a video probe would leave it
            # open (and spend the video probe), so a resumed run would stop again without having tried one
            return s[:1], []
        if self.handoff_on and v and (single or both or not s):
            cand, v = v, self._handoff_gate(v)   # WP SO1: only shots bound to their promoted still go out
            if not v and any(self.video[x]["status"] != "PENDING" for x in cand):
                # every candidate was flagged: a chained successor it held back may be free now. Bounded: each repeat
                # follows at least one more FLAGGED shot
                return self.pick(single, both)
        if self.ls_on and v and (single or both or not s):   # only when the video is what goes out
            v = self._vbreaker_pick(v)
        if single:
            return ([], v[:1]) if v else (s[:1], [])
        if both:
            return s, v
        return (s, []) if s else ([], v)

    def _item_takes(self, kind: str, ident: str) -> int:
        """Takes one send round of ``ident`` carries: a still 1; a video its own takes_policy count (RED sends none, so
        at least 1 here), else the global parallel slots (variants / retry twin / spec spare); a SPEC_TAKES spare makes
        any shot two."""
        if kind == "stills":
            return 1
        rejected = bool(self.video[ident]["rejected"])
        if self.takes_on:
            level = self.rating(ident)[0]
            dialogue = bool(str((self._beat_file(MANIFEST_FILE).get(ident) or {}).get("dialogue") or "").strip())
            k = max(1, TP.wanted(level, dialogue, rejected))
            spare = self.spec_on and level != "AMBER"   # _spare_eligible: AMBER never gets a spare
        else:
            k = 2 if (self.cfg["variants"] or (self.cfg["retry_variants"] and rejected)) else 1
            spare = self.spec_on
        return max(k, 2) if spare else k

    def _render_ceiling(self, kind: str, ident: str) -> int:
        """ship2 D70: paid renders one item may ever get = ``max_render_rounds`` x its takes per round (SHIP_STOP_LINE: two
        paid send rounds per still / take). A still's first technical aspect redo is outside the cap (recorded in
        ``aspect_redos``); later ones count. ``max_attempts_per_shot`` only budgets unpaid failures, never this."""
        it = self.st[kind][ident]
        extra = min(int(it.get("aspect_redos") or 0), ASPECT_REDO_MAX) if kind == "stills" else 0
        return int(self.cfg["max_render_rounds"]) * self._item_takes(kind, ident) + extra

    def _render_cap(self, s: List[str], v: List[str]) -> Tuple[List[str], List[str]]:
        """S1 ledger backstop (D4/D15, D70): whatever the state says, no item gets a render past its ceiling, counted from
        the film ledger over every run and shot version (see ``_render_ceiling``)."""
        attempts, why = self._ledger_attempts()
        if why:
            self.stop("STOP_HELD", f"render cap: the film ledger is unreadable ({why})", s + v)
            return [], []
        keep: Tuple[List[str], List[str]] = ([], [])
        for kind, ids, out in (("stills", s, keep[0]), ("video", v, keep[1])):
            for i in ids:
                slots = self._item_takes(kind, i)
                ceiling = self._render_ceiling(kind, i)
                paid = _paid_renders(attempts, i)
                # takes policy: the build trims the takes to the room left, so any room at all keeps the shot
                if paid + (1 if self.takes_on and kind == "video" else slots) > ceiling:
                    self.set_status(kind, i, "CAPPED", f"RENDER_CAP_REACHED: {paid} paid renders, cap {ceiling}")
                else:
                    out.append(i)
        return keep

    def _vbreaker_pick(self, v: List[str]) -> List[str]:
        """S6: while the video breaker is open no video goes out, except one probe a process after ``next_probe_at``."""
        b = self.st.get("vbreaker")
        if not b or not b["open"]:
            return v
        if self._vprobed or self.now() < b["next_probe_at"]:
            return []
        self._vprobed = self._vprobe_now = True
        return v[:1]

    def _video_outage_left(self) -> List[str]:
        """S6: video shots that only the open video breaker keeps from going out."""
        b = self.st.get("vbreaker")
        if not (self.ls_on and b and b["open"]):
            return []
        return [x for x, it in self.video.items() if it["status"] == "PENDING" and not it["pending"]]

    # -- WP-C still continuity (world_rules.still_continuity_v1; OFF = none of this runs) --
    def _still_continuity(self) -> Set[str]:
        """The PENDING video shots held this pick. A scene's video waits until every keyframe still of the scene is
        settled and the continuity judge (Muse ``still_continuity``, one read-only Codex call per window) gave each
        keyframe a current PASS. RESTAGE: the still is redrawn with the reason (``_sc_restage``); UNCLEAR: the still is
        FLAGGED; no verdict (judge error / timeout): held and asked once more, then FLAGGED. Never stops the run. The
        answer is reused while no still or video candidate changed (no Muse call per pick)."""
        hold: Set[str] = set()
        for _ in range(3):   # a pass that restaged / flagged a still is followed by one on the new statuses
            cand = sorted(x for x, it in self.video.items() if it["status"] == "PENDING" and not it["pending"])
            if not cand:
                return set()
            sig = self._sc_sig(cand)
            if self._sc_memo is not None and self._sc_memo[0] == sig:
                return set(self._sc_memo[1])
            hold, again = self._sc_rows(cand)
            if again:   # no verdict: asked once more now (a second miss FLAGS the scene's unjudged stills)
                hold, again = self._sc_rows(cand)
            if self.st["stop"] or self.run_fault:
                return set(cand)
            if self._sc_sig(cand) == sig:
                self._sc_memo = None if again else (sig, set(hold))
                return hold
        return hold

    def _sc_sig(self, cand: Sequence[str]) -> str:
        try:
            items = _load_design_items(self.muse)
        except Exception:   # noqa: BLE001 - no known targets: the statuses alone key the memo
            items = {}

        def disk(n: str) -> List[int]:   # a still redrawn outside this run (same status / take) is a new memo key
            try:
                fs = (self.muse / items[n]["design_target"]).stat() if n in items else None
            except OSError:
                fs = None
            return [fs.st_mtime_ns, fs.st_size] if fs is not None else []
        return json.dumps([list(cand), [[n, it["status"], it["take_index"], bool(it["pending"]), disk(n)]
                                        for n, it in sorted(self.stills.items())], sorted(self._held_ids())])

    def _sc_rows(self, cand: List[str]) -> Tuple[Set[str], bool]:
        rc, txt = self._muse([self.py, "-m", "muse_studio.core.still_continuity", "check", str(self.muse)])
        res = _json_out(txt)
        sc = self.st.setdefault("still_continuity", {"errors": {}})
        if self._faulted() or res.get("code") != "OK":
            why = f"{res.get('code') or f'rc={rc}'}: {str(res.get('reason') or '')[:120]}".rstrip(": ")
            self.attention("STILL_CONTINUITY", [], f"check failed ({why}): video held")
            if self._faulted():
                return set(cand), False
            sc["check_errors"] = int(sc.get("check_errors") or 0) + 1
            if sc["check_errors"] < SC_JUDGE_TRIES:
                return set(cand), True   # asked once more now
            for x in cand:   # bounded: a shot whose stills are all settled is FLAGGED, never held forever
                need = [n for n in self.cfg["needs"].get(x, []) if n in self.stills]
                if not any(self.stills[n]["status"] == "PENDING" or self.stills[n]["pending"] for n in need):
                    self.set_status("video", x, "FLAGGED", f"STILL_CONTINUITY_CHECK_FAILED: {why}"[:200])
            return set(cand), False
        sc.pop("check_errors", None)
        shots = res.get("shots") if isinstance(res.get("shots"), Mapping) else {}
        errors = sc["errors"]
        hold: Set[str] = set()
        again = False
        settled = ("PASS", "RESTAGE", "UNCLEAR", SC_KEPT)
        for row in res.get("rows") or []:
            ids = [x for x in (row.get("shots") or []) if x in self.video]
            waiting = [x for x in ids if x in cand]
            needs = {x: [n for n in self.cfg["needs"].get(x, []) if n in self.stills] for x in ids}
            if not waiting:
                continue
            if any(self.stills[n]["status"] == "PENDING" or self.stills[n]["pending"] for x in ids for n in needs[x]):
                hold.update(waiting)   # judged once every still of the scene is made
                continue
            # a shot whose keyframe is on disk but is no still item of this run is judged too (the spec gate checks it)
            live = [x for x in ids if all(self.stills[n]["status"] == "PASS" for n in needs[x])
                    and (needs[x] or x in shots)]
            got = {x: dict(shots.get(x) or {}) for x in live}
            scene = str(row.get("scene") or "")
            for x in live:   # a keep Muse holds but this state does not (resume after a crash): reported all the same
                if got[x].get("status") == SC_KEPT:
                    self._sc_note_kept(x, str(got[x].get("why") or "").split(":", 1)[0], str(got[x].get("why") or ""),
                                       str(got[x].get("sha") or ""))
            if any(got[x].get("status") not in settled for x in live):
                code, out = self._sc_judge(scene)
                if self.run_fault:
                    return set(cand), False
                for x in live:
                    if isinstance(out.get(x), Mapping):
                        got[x] = {"status": out[x].get("status"), "why": out[x].get("reason"),
                                  "sha": out[x].get("sha") or got[x].get("sha")}
                if code == "JUDGED":
                    errors.pop(scene, None)
            missing = [x for x in live if got[x].get("status") not in settled]
            if missing:
                errors[scene] = int(errors.get(scene) or 0) + 1
                if errors[scene] < SC_JUDGE_TRIES:
                    again = True   # asked once more on the next pick
                else:
                    errors.pop(scene, None)   # settled now: a later still of the scene gets its own two asks
                    for x in missing:
                        why = f"{got[x].get('why') or got[x].get('status') or 'unjudged'}"
                        if self._sc_keep(x, "NO_VERDICT", why, str(got[x].get("sha") or "")):
                            got[x] = {"status": SC_KEPT, "why": why}
                        else:
                            self._sc_fail(x, needs[x], "NO_VERDICT", why)
            for x in live:
                why = str(got[x].get("why") or "")
                if got[x].get("status") == "RESTAGE":
                    causes = [c for c in (self._sc_restage(n, x, why) for n in needs[x]) if c] if needs[x] \
                        else ["NO_REDRAW_ROUTE"]   # no still item of this run to redraw
                    # kept / failed once no still of the shot is being redrawn (else judged again after the redraw)
                    if causes and all(self.stills[n]["status"] == "PASS" for n in needs[x]):
                        if self._sc_keep(x, causes[0], why, str(got[x].get("sha") or "")):
                            got[x] = {"status": SC_KEPT, "why": why}
                        else:   # strict, or the keep was not recorded (fail closed)
                            self._sc_fail(x, needs[x], causes[0].split(" ")[0], why)
                elif got[x].get("status") == "UNCLEAR":
                    if self._sc_keep(x, "UNCLEAR", why, str(got[x].get("sha") or "")):
                        got[x] = {"status": SC_KEPT, "why": why}
                    else:
                        self._sc_fail(x, needs[x], "UNCLEAR", why)
            if self.st["stop"]:
                return set(cand), False
            if any(got[x].get("status") not in (("PASS", SC_KEPT) if self.sc_adv else ("PASS",)) for x in live):
                hold.update(waiting)   # the row goes out together, after its re-judge
        return hold, again

    def _sc_fail(self, sid: str, needs: Sequence[str], code: str, why: str) -> None:
        """Strict end of a keyframe that did not PASS: its stills FLAGGED; with no still item of this run, the video."""
        text = f"STILL_CONTINUITY_{code}: {sid}: {why}"[:200]
        for n in needs:
            if self.stills[n]["status"] == "PASS":
                self.set_status("stills", n, "FLAGGED", text)
        if not needs and self.video[sid]["status"] == "PENDING":
            self.set_status("video", sid, "FLAGGED", text)

    def _sc_keep(self, sid: str, cause: str, why: str, sha: str) -> bool:
        """Advisory mode only: the keyframe of ``sid`` the decision was made on (``sha``) goes to video; recorded in Muse
        (the spec gate reads it, a changed still is refused) and in the state / attention / final report. False (strict
        path) when off, without a SHA, or when Muse did not record it."""
        if not self.sc_adv or not sha:
            return False
        rc, txt = self._muse([self.py, "-m", "muse_studio.core.still_continuity", "keep", str(self.muse),
                              "--shots", sid, "--cause", cause, "--reason", why[:300], "--expect-sha", sha])
        if self.run_fault or _json_out(txt).get("code") != "KEPT":
            return False
        self._sc_note_kept(sid, cause, why, sha)
        return True

    def _sc_note_kept(self, sid: str, cause: str, why: str, sha: str) -> None:
        kept = self.st.setdefault("still_continuity", {"errors": {}}).setdefault("advisory_kept", {})
        if (kept.get(sid) or {}).get("sha") == sha and sha:
            return
        kept[sid] = {"status": SC_KEPT, "cause": cause[:40], "reason": why[:200], "sha": sha, "at": self.iso()}
        self.attention(SC_KEPT, [sid], f"{cause}: {why}")

    def _sc_judge(self, scene: str) -> Tuple[str, Dict[str, Any]]:
        rc, txt = self._muse([self.py, "-m", "muse_studio.core.still_continuity", "judge", str(self.muse),
                              "--scene", scene])
        res = _json_out(txt)
        code = str(res.get("code") or f"JUDGE_RC_{rc}")
        out = res.get("shots") if isinstance(res.get("shots"), Mapping) else {}
        self._jsonl("still_continuity.jsonl", {"at": self.iso(), "scene": scene, "code": code, "calls": res.get("calls"),
                                               "shots": dict(out), "reason": str(res.get("reason") or "")[:300]})
        return code, dict(out)

    def _sc_restage(self, ident: str, sid: str, why: str) -> Optional[str]:
        """A keyframe the continuity judge sent back is redrawn through the still redo route with the reason on its
        prompt, inside the attempt cap and the render cap. At a cap, or once a take of a shot using it exists, it is
        FLAGGED with the reason (reported, never sent to video); advisory mode: it stays PASS and the cause is returned
        (the caller keeps it)."""
        it = self.stills[ident]
        if it["status"] != "PASS":
            return None   # already restaged / flagged this pick (a still shared by two shots)
        users = [x for x, need in self.cfg["needs"].items() if ident in need and x in self.video]
        if set(users) & self._held_ids():
            return None   # a take of a shot using it is still in custody: decided after its reconcile (row held)
        if any(self.video[x]["status"] == "PASS" or self.video[x]["pending"] for x in users):
            if self.sc_adv:
                return "RESTAGE_AFTER_VIDEO"
            self.set_status("stills", ident, "FLAGGED", f"STILL_CONTINUITY_RESTAGE_AFTER_VIDEO: {sid}: {why}"[:200])
            return None
        if it["attempts"] >= self.max_attempts:
            if self.sc_adv:
                return "AT_CAP"
            self.set_status("stills", ident, "FLAGGED", f"STILL_CONTINUITY_AT_CAP: {sid}: {why}"[:200])
            return None
        before = dict(it)
        it.update(status="PENDING", redo=True, correction=f"Continuity fix: {why}"[:400],
                  reason=f"STILL_CONTINUITY_RESTAGE: {sid}: {why}"[:200])
        it["take_index"] += 1
        # the film-ledger ceiling holds for every continuity redraw, lane_stability_v1 or not (WP-A D70)
        if not self._render_cap([ident], [])[0] and not self.st["stop"]:
            if self.sc_adv:   # the render ceiling: the current keyframe is the best there will be
                capped = it["reason"]
                it.clear()
                it.update(before)
                return f"AT_CAP ({capped})"[:120]
            self.set_status("stills", ident, "FLAGGED", f"STILL_CONTINUITY_AT_CAP: {sid}: {why} ({it['reason']})"[:200])
        return None

    # -- WP SO2 in-run judge (world_rules.inrun_judge_v1 + inrun_handoff_v1; OFF = none of this runs) --
    def _judge_candidate(self, ident: str, rows: Sequence[Mapping[str, Any]]) -> None:
        """A still FLAGGED because the check could not measure it keeps the take it can be judged on."""
        if not self.judge_on:
            return
        if any(str(r.get("verdict") or "").upper() in ("FAIL", "REJECT") for r in rows):
            return   # a measured failure is never judged (thresholds stand), only an unmeasurable still
        row = next((r for r in reversed(list(rows)) if r.get("path") and Path(str(r["path"])).is_file()
                    and str(r.get("verdict") or "").upper() in JUDGE_CAND_VERDICTS), None)
        if row is not None:
            self.stills[ident]["judge_candidate"] = {"path": str(row["path"]), "kf": dict(row), "v": JUDGE_CAND_V}

    def _judge_call(self, kind: str, item: str, out: Path, extra: List[str]) -> Tuple[str, Dict[str, Any]]:
        """(code, proposal) of one judge child (one visual reviewer call, never batched). The proposal is on disk
        before anything is applied; an existing one (resume) is reused, never judged again."""
        prop = _read_json(out, None) if out.is_file() else None
        if not isinstance(prop, dict):
            out.parent.mkdir(parents=True, exist_ok=True)
            rc, txt = self._muse([self.py, "-m", "muse_studio.core.inrun_judge", "judge", str(self.muse),
                                     "--kind", kind, "--item", item, "--out", str(out)] + list(extra))
            code = str(_json_out(txt).get("code") or f"JUDGE_RC_{rc}")
            if code != "JUDGED":
                return code, {}
            prop = _read_json(out, None)
        return ("JUDGED", prop) if isinstance(prop, dict) else ("JUDGE_PROPOSAL_MISSING", {})

    @staticmethod
    def _judge_pass(prop: Mapping[str, Any], kind: str, item: str, sha: str) -> bool:
        b = prop.get("bound") if isinstance(prop.get("bound"), Mapping) else {}
        j = prop.get("judge") if isinstance(prop.get("judge"), Mapping) else {}
        checks = prop.get("checks") if isinstance(prop.get("checks"), Mapping) else {}
        sheet = Path(str(prop.get("sheet") or ""))
        # the proposal on disk is re-checked: strict PASS (every check "ok"), signed by a model + prompt, bound to
        # these bytes and to the evidence sheet it was given (still on disk, same SHA-256)
        return (prop.get("flag") == "inrun_judge_v1" and prop.get("status") == "OK" and prop.get("verdict") == "PASS"
                and prop.get("kind") == kind and str(prop.get("item")) == item and bool(sha)
                and b.get("take_sha256") == sha and bool(b.get("sheet_sha256")) and not prop.get("forced_reject")
                and all(str(checks.get(c) or "") == "ok" for c in JUDGE_CHECKS.get(kind, ("?",)))
                and bool(str(prop.get("evidence") or "").strip())
                and bool(j.get("model")) and bool(j.get("prompt_sha256")) and vision_runner.valid_record(j)
                and bool(prop.get("sheet")) and sheet.is_file() and _sha256(sheet) == b.get("sheet_sha256"))

    @staticmethod
    def _judge_stamp(prop: Mapping[str, Any], out: Path) -> Dict[str, Any]:
        b = prop.get("bound") if isinstance(prop.get("bound"), Mapping) else {}
        j = prop.get("judge") if isinstance(prop.get("judge"), Mapping) else {}
        provenance = {k: j[k] for k in ("backend", "model_source", "request_id", "reviewer_schema") if k in j}
        return {"proposal": str(out), "model": j.get("model"), "prompt_sha256": j.get("prompt_sha256"), **provenance,
                "sheet_sha256": b.get("sheet_sha256"), "take_sha256": b.get("take_sha256"), "trim": b.get("trim"),
                "evidence": str(prop.get("evidence") or "")[:300], "signed": JUDGE_SIGNED}

    def _judge_book(self, key: str, entry: Dict[str, Any]) -> None:
        self.st.setdefault("judge", {})[key] = {k: entry.get(k) for k in ("code", "verdict", "applied")}
        self._jsonl("judge.jsonl", entry)

    def _judge_stills(self) -> None:
        """One judge verdict per FLAGGED still take (id + SHA-256). PASS: re-checked here (same item, same bytes, still
        FLAGGED) and promoted through the normal path, signed JUDGE_SIGNED; REJECT / no verdict: stays FLAGGED."""
        book = self.st.get("judge") or {}
        for i, it in self.stills.items():
            cand = it.get("judge_candidate")
            if it["status"] != "FLAGGED" or not isinstance(cand, Mapping) or not Path(str(cand.get("path"))).is_file():
                continue
            kf = cand.get("kf") if isinstance(cand.get("kf"), Mapping) else {}
            if cand.get("v") != JUDGE_CAND_V or str(kf.get("verdict") or "").upper() not in JUDGE_CAND_VERDICTS:
                continue   # a candidate stored by an older rule (or a measured failure) is never judged
            path = Path(str(cand["path"]))
            sha = _sha256(path)
            key = f"{i}.{sha[:12]}"
            if key in book:
                continue
            out = self.D / "judge" / f"{key}.json"
            code, prop = self._judge_call("still", i, out, ["--still", str(path)])
            if self.run_fault:
                return   # W6: nothing is booked from a run that cannot run; the next run asks again
            ok = (code == "JUDGED" and self._judge_pass(prop, "still", i, sha) and _sha256(path) == sha
                  and it["status"] == "FLAGGED")
            entry = {"at": self.iso(), "kind": "still", "id": i, "sha256": sha, "code": code,
                     "status": prop.get("status"), "verdict": prop.get("verdict"), "proposal": str(out), "applied": ok}
            if ok:
                # booked only after the apply: a kill in between reuses the proposal file, and the promote and the
                # approvals row are idempotent (ALREADY_PROMOTED; one row per id + SHA-256)
                self._promote(i, {**dict(cand.get("kf") or {}), "path": str(path)}, signed=JUDGE_SIGNED,
                              judge=self._judge_stamp(prop, out))
                if self.run_fault:
                    return   # W6: not applied for a run-level fault: not booked, so it is applied next run
                entry["applied"] = it["status"] == "PASS"
                if entry["applied"]:
                    self._judge_release_shots(i)
                elif it.get("reason") == "APPROVAL_NOT_RECORDED":
                    self._jsonl("judge.jsonl", {**entry, "code": "APPROVAL_NOT_RECORDED"})
                    continue   # not booked: the next pass retries the (idempotent) promote + approvals row
            elif prop.get("verdict") == "REJECT":
                self.set_status("stills", i, "FLAGGED", f"JUDGE_REJECT:{it.get('reason') or ''}"[:200])
            self._judge_book(key, entry)

    def _judge_release_shots(self, ident: str) -> None:
        """Shots FLAGGED only because this still was FLAGGED go back to PENDING when every still they need is PASS
        (attempts unchanged: a shot at its cap stays put), then must bind like any other."""
        for sid, need in self.cfg["needs"].items():
            v = self.video.get(sid)
            if (not v or ident not in need or v["status"] != "FLAGGED" or v.get("reason") != f"STILL_FLAGGED:{ident}"
                    or int(v.get("attempts") or 0) >= self.max_attempts
                    or not all(self.stills[n]["status"] == "PASS" for n in need)):
                continue
            if self._bound(sid, need):
                v.update(status="PENDING", reason="REQUEUE:still judged")
            else:
                self.set_status("video", sid, "FLAGGED", "FIRST_FRAME_NOT_BOUND")

    def _judge_takes(self) -> None:
        """One judge verdict per FLAGGED take (shot + audited SHA-256) after the full audit. PASS: applied through
        ``promote-take --judge-proposal``, which re-checks item, SHA, kept window and custody; the shot is PASS only
        with a signed approvals row. Anything else leaves it FLAGGED (never resent from here)."""
        report = _read_json(self.muse / "qc_audit_report.json", {}) or {}
        psq = report.get("per_shot_qc") if isinstance(report.get("per_shot_qc"), Mapping) else {}
        book = self.st.get("judge") or {}
        for sid, it in self.video.items():
            reason = str(it.get("reason") or "")
            if it["status"] != "FLAGGED" or it.get("done_no_ev") or reason.startswith(("STILL_", "DONE_WITHOUT")):
                continue
            rec = psq.get(sid) if isinstance(psq.get(sid), Mapping) else {}
            raw, sha = rec.get("source_clip_path") or rec.get("clip_path"), str(rec.get("sha256") or "")
            if not raw or not sha or not Path(str(raw)).is_file():
                continue
            key = f"{sid}.{sha[:12]}"
            if key in book:
                continue
            out = self.D / "judge" / f"{key}.json"
            code, prop = self._judge_call("identity", sid, out, [])
            if self.run_fault:
                return
            applied = False
            if code == "JUDGED" and self._judge_pass(prop, "identity", sid, sha):
                pin = rec.get("pin") if isinstance(rec.get("pin"), Mapping) else {}
                bt = (prop.get("bound") or {}).get("trim")
                canon = (report.get("passed_clips") or {}).get(sid) if isinstance(report.get("passed_clips"), Mapping) else None
                if shot_verdict(report, sid)[0] == "PASS" and _same_window(bt, [pin.get("trim_in_s"), pin.get("trim_out_s")]) \
                        and _sha256(Path(str(raw))) == sha and bool(canon) and Path(str(canon)).is_file() \
                        and _sha256(Path(str(canon))) == sha \
                        and any(isinstance(j, Mapping) and j.get("take_sha256") == sha and _same_window(j.get("trim"), bt)
                                and j.get("sheet_sha256") == (prop.get("bound") or {}).get("sheet_sha256")
                                for j in pin.get("judge") or []):
                    applied, code = True, "ALREADY_APPLIED"   # resume after the promote, before the state was saved
                else:
                    take = (prop.get("bound") or {}).get("take") or raw
                    rc, txt = self._muse([self.py, "-m", "muse_studio.cli", "promote-take", str(self.muse), sid,
                                             str(take), "--judge-proposal", str(out)])
                    if self.run_fault:
                        return   # W6: see _judge_stills
                    res = _json_out(txt)
                    applied = rc == 0 and res.get("success") is True
                    code = "PROMOTED" if applied else str(res.get("error") or res.get("code") or f"PROMOTE_RC_{rc}")
            entry = {"at": self.iso(), "kind": "take", "id": sid, "sha256": sha, "code": code,
                     "status": prop.get("status"), "verdict": prop.get("verdict"), "proposal": str(out),
                     "applied": applied}
            if applied:
                if not self._approval_recorded(sid, sha, JUDGE_SIGNED):
                    self._jsonl("approvals.jsonl", {"at": self.iso(), "kind": "take", "id": sid, "take": str(raw),
                                                    "sha256": sha, "judge": self._judge_stamp(prop, out),
                                                    "signed": JUDGE_SIGNED})
                if not self._approval_recorded(sid, sha, JUDGE_SIGNED):   # not written, or swallowed by a torn line
                    entry["applied"], entry["code"] = False, "APPROVAL_NOT_RECORDED"
                    self.set_status("video", sid, "FLAGGED", "APPROVAL_NOT_RECORDED")   # F5: no signature, no PASS
                    self._jsonl("judge.jsonl", entry)
                    continue   # not booked: the next pass finds it ALREADY_APPLIED and writes the approvals row
                self.set_status("video", sid, "PASS", "")
            elif prop.get("verdict") == "REJECT":
                self.set_status("video", sid, "FLAGGED", f"JUDGE_REJECT:{reason}"[:200])
            self._judge_book(key, entry)

    # -- WP SO1 in-run hand-off (world_rules.inrun_handoff_v1; OFF = none of this runs) --
    def _handoff_shot(self, sid: str) -> Dict[str, Any]:
        """The manifest shot as it is on disk now (never the cached copy: a hand-off / refresh may have rewritten it)."""
        doc = _read_json(self.muse / "shots_manifest.json", {})
        shots = doc.get("shots") if isinstance(doc, dict) else doc
        return next((s for s in shots or [] if isinstance(s, dict) and str(s.get("shot_id")) == sid), {})

    def _handoff_base(self, shot: Mapping[str, Any]) -> Optional[Path]:
        """The shot's own first frame: the promoted still, also when a first-frame chain made the chain frame image 1."""
        chain = shot.get("chain") if isinstance(shot.get("chain"), dict) else {}
        applied = chain.get("applied") if isinstance(chain.get("applied"), dict) else {}
        raw = applied.get("dropped_first_frame") if applied.get("ref") and applied.get("mode") == "first_frame" \
            else shot.get("first_frame_path")
        if not isinstance(raw, str) or not raw.strip():
            return None
        p = Path(raw) if Path(raw).is_absolute() else self.muse / raw
        return p if p.is_file() else None

    def _openings_rows(self) -> Dict[str, Any]:
        doc = _read_json(self.muse / "shot_design_openings.json", {})
        rows = doc.get("shots") if isinstance(doc, dict) else None
        return rows if isinstance(rows, dict) else {}

    def _handoff_ok(self, sid: str, rows: Mapping[str, Any]) -> Tuple[bool, str, str]:
        """(bound now, base sha, permanent refusal). Bound = the hand-off recorded for this shot is for the sha its base
        first frame has now, that sha is a promoted still of its needs, and the manifest / openings file still carry it."""
        shot = self._handoff_shot(sid)
        base = self._handoff_base(shot) if shot else None
        if base is None:
            return False, "", "HANDOFF_FIRST_FRAME_MISSING"
        sha = _sha256(base)
        need = self.cfg["needs"].get(sid, [])
        promoted = {_sha256(Path(p)) for p in (self.stills[n].get("promoted") for n in need) if p and Path(p).is_file()}
        if need and sha not in promoted:
            return False, sha, "HANDOFF_FRAME_NOT_PROMOTED"
        h = self.video[sid].get("handoff") or {}
        if h.get("sha") != sha:
            return False, sha, ""
        rec = shot.get("shot_design") if isinstance(shot.get("shot_design"), dict) else {}
        state = h.get("state")
        if state == "BOUND":
            row = rows.get(sid) if isinstance(rows.get(sid), dict) else {}
            ok = rec.get("opening_source") == "model" and rec.get("frame_sha256") == sha and row.get("frame_sha256") == sha
        elif state == "NO_OPENING":   # still no characters: a recompile that added one needs a hand-off again
            ok = rec.get("frame_sha256") == sha and not shot.get("characters_present")
        elif state == "HELD":
            ok = rec.get("frame_sha256") == sha and (rec.get("opening_source") == "model"
                                                    or not shot.get("characters_present"))
        else:
            ok = False
        return ok, sha, ""

    def _recheck_first_frames(self) -> None:
        """ship2-readiness W7 (D31): a shot flagged HANDOFF_FIRST_FRAME_MISSING goes back to PENDING once its first
        frame exists and is a promoted still of its needs. Once per frame: the same bytes never clear a second flag."""
        held, cleared = self._held_ids(), []
        for sid, it in self.video.items():
            if it["status"] != "FLAGGED" or not str(it.get("reason") or "").startswith("HANDOFF_FIRST_FRAME_MISSING") \
                    or it["pending"] or sid in held or it.get("done_no_ev"):
                continue
            shot = self._handoff_shot(sid)
            base = self._handoff_base(shot) if shot else None
            if base is None:
                continue
            sha = _sha256(base)
            stills = [self.stills[n] for n in self.cfg["needs"].get(sid, [])]
            promoted = {_sha256(Path(s["promoted"])) for s in stills
                        if s["status"] == "PASS" and s.get("promoted") and Path(s["promoted"]).is_file()}
            if sha not in promoted or it.get("frame_unflagged") == sha:
                continue
            it.update(status="PENDING", reason="", frame_unflagged=sha)
            it.pop("handoff", None)
            cleared.append(sid)
        if cleared:
            self._manifest = None
            self.attention("FLAG_CLEARED", cleared, "the missing first frame now exists and is the promoted still")
            self.save()

    def _handoff_text(self, sid: str, sha: str) -> Path:
        return self.D / "handoff" / f"{sid}.{sha[:12]}.txt"

    def _handoff_cmd(self, cmd: str, sid: str, sha: str, text_file: Optional[Path] = None) -> Dict[str, Any]:
        argv = [self.py, "-m", "muse_studio.core.shot_design", cmd, str(self.muse), "--shot-id", sid,
                "--expect-sha", sha, "--json"] + (["--text-file", str(text_file)] if text_file is not None else [])
        try:
            rc, out = self._muse(argv)
        except Exception as exc:   # noqa: BLE001 - a runner failure is a transient result
            return {"ok": False, "code": "RC", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        res = _json_out(out)
        return res if res.get("code") else {"ok": False, "code": "RC", "reason": f"rc={rc}"}

    def _handoff_run(self, queue: Sequence[Tuple[str, str]]) -> Dict[str, Dict[str, Any]]:
        """One hand-off pass: describe (read-only, parallel; skipped when this sha's text is already on disk), then
        apply one shot after another (the single writer). {sid: apply or describe result}."""
        from concurrent.futures import ThreadPoolExecutor

        todo = [(sid, sha) for sid, sha in queue if not self._handoff_text(sid, sha).is_file()]
        described: Dict[str, Dict[str, Any]] = {}
        if todo:
            with ThreadPoolExecutor(max_workers=min(HANDOFF_WORKERS, len(todo))) as ex:
                for (sid, _), res in zip(todo, ex.map(lambda q: self._handoff_cmd("handoff-describe", *q), todo)):
                    described[sid] = res
        for sid, sha in todo:   # every text is on disk before the first apply: a resume never describes twice
            d = described[sid]
            if d.get("ok") and d.get("text"):
                tf = self._handoff_text(sid, sha)
                tf.parent.mkdir(parents=True, exist_ok=True)
                tmp = tf.with_name(tf.name + ".tmp")
                tmp.write_text(str(d["text"]), encoding="utf-8")
                os.replace(tmp, tf)
        out: Dict[str, Dict[str, Any]] = {}
        for sid, sha in queue:
            tf: Optional[Path] = self._handoff_text(sid, sha)
            d = described.get(sid)
            if d is not None and not (d.get("ok") and d.get("text")):
                if d.get("ok") and d.get("code") == "NO_OPENING":
                    tf = None
                else:
                    out[sid] = d
                    self._jsonl("handoff.jsonl", {"at": self.iso(), "shot": sid, "sha": sha, "step": "describe",
                                                  "code": d.get("code"), "reason": str(d.get("reason") or "")[:200]})
                    continue
            res = self._handoff_cmd("handoff-apply", sid, sha, tf)
            out[sid] = res
            self._jsonl("handoff.jsonl", {"at": self.iso(), "shot": sid, "sha": sha, "step": "apply",
                                          "code": res.get("code"), "written": res.get("written"),
                                          "source": (d or {}).get("source", "file")})
        return out

    def _handoff_gate(self, cand: List[str]) -> List[str]:
        """The candidates whose opening is bound to their promoted still now, in candidate order (chain order kept).
        The others are handed off here, synchronously (bounded passes); a shot is never left PENDING unbound: it is
        returned bound or FLAGGED, so a run whose last still just passed still sends that shot."""
        ready: Set[str] = set()
        todo, last = list(cand), {}
        for rnd in range(HANDOFF_TRIES + 1):
            rows = self._openings_rows()
            queue: List[Tuple[str, str]] = []
            for sid in todo:
                ok, sha, why = self._handoff_ok(sid, rows)
                if ok:
                    ready.add(sid)
                elif why:
                    self.set_status("video", sid, "FLAGGED", why)
                else:
                    queue.append((sid, sha))
            todo = [sid for sid, _ in queue]
            if not queue or rnd == HANDOFF_TRIES:
                break
            results = self._handoff_run(queue)
            if self._faulted():   # W6: no shot is flagged for a fault of the run
                self._manifest = None
                return []
            todo = []
            for sid, sha in queue:
                res = results.get(sid) or {}
                code = str(res.get("code") or "RC")
                if res.get("ok") and code in HANDOFF_OK:
                    self.video[sid]["handoff"] = {"sha": sha, "state": code}
                    todo.append(sid)   # re-checked from the files at the top of the next pass
                elif code in HANDOFF_TRANSIENT:
                    last[sid] = code
                    todo.append(sid)
                else:
                    self.video[sid].pop("handoff", None)
                    self.set_status("video", sid, "FLAGGED", f"HANDOFF_{code}: {res.get('reason') or ''}"[:200])
            self._manifest = None
            self.save()
        for sid in todo:
            self.video[sid].pop("handoff", None)
            self.set_status("video", sid, "FLAGGED", f"HANDOFF_{last.get(sid) or 'NOT_BOUND'}")
        if todo:
            self.save()
        self._manifest = None
        return [sid for sid in cand if sid in ready]

    def _handoff_stale(self, sid: str, why: str, code: str) -> None:
        """A bound shot that is no longer bound at dispatch / spec: dropped from this send, handed off again by the next
        pick; a permanent refusal, or more than HANDOFF_PIN_STALE_MAX of these, FLAGS it (never an endless loop)."""
        it = self.video[sid]
        it.pop("handoff", None)
        it["handoff_stale"] = int(it.get("handoff_stale") or 0) + 1
        self._jsonl("handoff.jsonl", {"at": self.iso(), "shot": sid, "step": "stale", "code": why or code,
                                      "count": it["handoff_stale"]})
        if why or it["handoff_stale"] > HANDOFF_PIN_STALE_MAX:
            self.set_status("video", sid, "FLAGGED", (why or code)[:200])

    def _handoff_pin(self, rdir: Path, wid: str, chunk: Sequence[str],
                     verified: Optional[Mapping[str, str]] = None) -> List[str]:
        """``--handoff-pin`` args for a video wave: per shot the base still sha its binding was verified on at dispatch
        (``verified``, after the chain refresh), the render fingerprint and the predecessor take its chain frame came
        from; the spec refuses a shot whose still, binding or design moved since. Without ``verified`` (a spare) the
        entry its take 1 was sent with is reused verbatim (``video[sid]["handoff_pin"]``)."""
        pin: Dict[str, Any] = {}
        for sid in chunk:
            if verified is None:
                pin[sid] = dict(self.video[sid].get("handoff_pin") or {})
                continue
            shot = self._handoff_shot(sid)
            chain = shot.get("chain") if isinstance(shot.get("chain"), dict) else {}
            applied = chain.get("applied") if isinstance(chain.get("applied"), dict) else {}
            pin[sid] = {"base_sha256": verified.get(sid) or "",
                        "render_fingerprint": (_render_fingerprint(self.muse, shot, False, muse_paths=True)
                                               if shot else ""),
                        "chain_clip_sha256": (applied.get("clip_sha256") or None) if applied.get("ref") else None}
            self.video[sid]["handoff_pin"] = dict(pin[sid])
        path = rdir / f"handoff_pin_{wid}.json"
        _write_json(path, pin)
        return ["--handoff-pin", str(path)]

    @staticmethod
    def _still_deps(muse: Path, still_ids: Iterable[str]) -> Dict[str, List[str]]:
        """{still: stills of this run it needs PASSed first} (item 5d). A turnaround ``<ANCHOR>__<view>`` needs
        ``<ANCHOR>``; an ``extra_refs`` path that is another still's design target needs that still. Ids outside this
        run are ignored (their image is already on disk). Edges on a cycle are dropped (never a deadlock)."""
        try:
            items = _load_design_items(muse)
        except Exception:   # noqa: BLE001 - no design file / unreadable: no ordering (today's behaviour)
            return {}
        mine = set(still_ids)
        by_target = {str(it.get("design_target") or "").replace("\\", "/"): i for i, it in items.items()
                     if i in mine and isinstance(it, Mapping)}
        deps: Dict[str, List[str]] = {}
        for i in mine:
            it = items.get(i) if isinstance(items.get(i), Mapping) else {}
            d: List[str] = []
            anchor = i.split("__", 1)[0] if "__" in i else ""
            if anchor and anchor in mine and str((it or {}).get("design_kind") or "") == "turnaround":
                d.append(anchor)
            for r in (it or {}).get("extra_refs") or []:
                j = by_target.get(str(r).replace("\\", "/"))
                if j and j != i and j not in d:
                    d.append(j)
            if d:
                deps[i] = d

        bible_doc = _read_json(Path(muse) / "story_bible.json", {})
        wr_doc = bible_doc.get("world_rules") if isinstance(bible_doc, Mapping) else None
        if isinstance(wr_doc, Mapping) and (
            wr_doc.get("sequence_continuity_v1") is True or wr_doc.get("cinema_staging_v2") is True
        ):
            man_doc = _read_json(Path(muse) / "shots_manifest.json", {})
            shots_raw = [s for s in ((man_doc or {}).get("shots") or []) if isinstance(s, Mapping) and s.get("shot_id")]
            first_sid_by_key: Dict[str, str] = {}
            for s_it in shots_raw:
                kk = str(s_it.get("keyframe_key") or "")
                if kk:
                    first_sid_by_key.setdefault(kk, str(s_it["shot_id"]))
            runs_m: List[Tuple[str, List[Mapping[str, Any]]]] = []
            for s_it in shots_raw:
                blk_it = s_it.get("blocking") if isinstance(s_it.get("blocking"), Mapping) else {}
                sk_it = str(s_it.get("scene_id") or blk_it.get("scene") or f"{s_it.get('chapter_id')}|{s_it.get('location')}")
                if not runs_m or runs_m[-1][0] != sk_it:
                    runs_m.append((sk_it, []))
                runs_m[-1][1].append(s_it)
            for _sk_it, sc_list_it in runs_m:
                m_sh = next((x for x in sc_list_it if str(x.get("continuity_role") or "") == "scene_establish"), None)
                if m_sh is None and sc_list_it:
                    b0_it = sc_list_it[0].get("blocking") if isinstance(sc_list_it[0].get("blocking"), Mapping) else {}
                    if str(b0_it.get("tier") or "") == "wide":
                        m_sh = sc_list_it[0]
                if m_sh is None:
                    continue
                m_kk = str(m_sh.get("keyframe_key") or "")
                m_kf = "KF_" + str(first_sid_by_key.get(m_kk, m_sh["shot_id"]))
                if m_kf not in mine:
                    continue
                m_blk = m_sh.get("blocking") if isinstance(m_sh.get("blocking"), Mapping) else {}
                m_marks = m_blk.get("marks") if isinstance(m_blk.get("marks"), Mapping) else {}
                m_in = [str(c) for c in (m_blk.get("in_frame") or m_sh.get("characters_present") or []) if c]
                m_banks = {
                    "left": [c for c in m_in if str((m_marks.get(c) or {}).get("side") or "") == "left"],
                    "right": [c for c in m_in if str((m_marks.get(c) or {}).get("side") or "") == "right"],
                }
                for c_sh in sc_list_it:
                    c_blk = c_sh.get("blocking") if isinstance(c_sh.get("blocking"), Mapping) else {}
                    c_plate = str(c_blk.get("plate") or "")
                    if c_plate not in ("side_left", "side_right"):
                        continue
                    b_side_c = c_plate.split("_", 1)[1]
                    m_cids_b = m_banks.get(b_side_c) or []
                    if not m_cids_b:
                        continue
                    c_kk = str(c_sh.get("keyframe_key") or "")
                    c_kf = "KF_" + str(first_sid_by_key.get(c_kk, c_sh["shot_id"]))
                    if c_kf not in mine or c_kf == m_kf:
                        continue
                    c_in = [str(c) for c in (c_blk.get("in_frame") or c_sh.get("characters_present") or []) if c]
                    ots_shd_c = str(c_sh.get("ots_shoulder_cid") or c_blk.get("ots_shoulder_cid") or "")
                    if ots_shd_c and ots_shd_c != str(c_sh.get("primary_character_id") or ""):
                        c_in = [c for c in c_in if c != ots_shd_c]
                    c_marks = c_blk.get("marks") if isinstance(c_blk.get("marks"), Mapping) else {}
                    vis_b = [
                        c for c in c_in if str((c_marks.get(c) or {}).get("side") or c_blk.get("bank_side") or "") == b_side_c
                    ]
                    if set(m_cids_b).issubset(set(vis_b)):
                        d_list = deps.setdefault(c_kf, [])
                        if m_kf not in d_list:
                            d_list.append(m_kf)

        def reaches(a: str, b: str) -> bool:   # a depends (transitively) on b
            seen, todo = set(), [a]
            while todo:
                x = todo.pop()
                for y in deps.get(x, ()):
                    if y == b:
                        return True
                    if y not in seen:
                        seen.add(y)
                        todo.append(y)
            return False
        return {i: [j for j in d if not reaches(j, i)] for i, d in deps.items()}

    @staticmethod
    def _release_still_dependents(muse: Path, stills: Mapping[str, Any], reason: str) -> List[str]:
        flagged = {i for i, it in stills.items()
                   if it["status"] == "FLAGGED" and str(it.get("reason") or "").startswith("STILL_DEP_FLAGGED:")}
        if not flagged:
            return []
        released = []
        for i, deps in Ctx._still_deps(muse, stills).items():
            if i in flagged and deps and all(stills[d]["status"] == "PASS" for d in deps):
                stills[i].update(status="PENDING", reason=reason, pending=[])
                released.append(i)
        return released

    # -- take chaining (WP-S3; story_bible world_rules.take_chaining_v1, missing/false = OFF: nothing here runs) --
    def _chain_on(self) -> bool:
        return take_chaining.enabled(_read_json(self.muse / "story_bible.json", {}) or {})

    def _chain_deps(self) -> Dict[str, Optional[str]]:
        """{shot: predecessor} from the manifest as it is now (never the cached copy: refresh rewrites it)."""
        doc = _read_json(self.muse / "shots_manifest.json", {})
        shots = doc.get("shots") if isinstance(doc, dict) else doc
        shots = [x for x in (shots or []) if isinstance(x, dict) and x.get("shot_id")]
        return take_chaining.chain_dependencies(shots) if shots else {}

    def _chain_wait(self, sid: str, deps: Mapping[str, Optional[str]]) -> str:
        """The predecessor a chained shot still waits for, or "" when it may go: predecessor PASS (its last frame becomes
        the chain ref), FLAGGED/CAPPED (released: sent unchained) or not in this run (refresh decides). Unchained = ""."""
        p = deps.get(sid)
        pit = self.video.get(str(p)) if p else None
        return str(p) if pit is not None and pit["status"] not in ("PASS", "FLAGGED", "CAPPED") else ""

    def _chain_blocked_note(self, held: Set[str]) -> str:
        """ship2-readiness W7 (D30): the pending shots that only wait behind a held predecessor ("" = none), named in
        the STOP_HELD message."""
        if not self._chain_on():
            return ""
        deps, pairs = self._chain_deps(), []
        for sid, it in self.video.items():
            if it["status"] != "PENDING" or sid in held:
                continue
            p, seen = deps.get(sid), {sid}
            while p and p not in seen:
                if p in held:
                    pairs.append(f"{sid} behind held {p}")
                    break
                seen.add(p)
                if (self.video.get(p) or {}).get("status") != "PENDING":
                    break
                p = deps.get(p)
        if not pairs:
            return ""
        more = f" +{len(pairs) - 6} more" if len(pairs) > 6 else ""
        return f" (chain-blocked: {', '.join(pairs[:6])}{more})"

    def _park_chains(self, videos: List[str], chained: List[str], error: str) -> List[str]:
        """WP S (iv): the refresh kept failing to START (transient process failure). Only the chained shots wait: this round
        goes on without them and the next pick tries them again; after CHAIN_REFRESH_PARK_ROUNDS failed rounds a chained
        shot is FLAGGED (its dependants are released unchained, as for any flagged predecessor). Never sent without its
        ref, never a whole-run stop."""
        flagged: List[str] = []
        for x in chained:
            it = self.video[x]
            it["chain_refresh_fails"] = int(it.get("chain_refresh_fails") or 0) + 1
            if it["chain_refresh_fails"] >= CHAIN_REFRESH_PARK_ROUNDS:
                self.set_status("video", x, "FLAGGED", f"CHAIN_REFRESH_FAILED: {error}"[:200])
                flagged.append(x)
        self.attention("CHAIN_REFRESH_PARKED", chained,
                       f"take_chaining.refresh could not start ({error[:120]}); these chained shots wait, "
                       f"the rest of the run continues" + (f"; flagged after {CHAIN_REFRESH_PARK_ROUNDS} rounds: "
                                                           f"{','.join(flagged)}" if flagged else ""))
        self.save()
        return [x for x in videos if x not in chained]

    def _chain_refresh(self, videos: List[str]) -> List[str]:
        """Apply the chain refs before the video waves are built. A chained shot whose predecessor PASSed in this run but
        got no ref (no accepted take seen, frame extraction failed) is flagged, never sent without its ref."""
        deps = self._chain_deps()
        chained = [x for x in videos if deps.get(x)]
        if not chained:
            return videos
        res: Dict[str, Any] = {}
        tries = 0
        while True:
            tries += 1
            try:
                res = take_chaining.refresh(self.muse, cmd=self._muse, py=self.py) or {}
            except Exception as exc:   # noqa: BLE001
                res = {"error": f"{type(exc).__name__}: {exc}"[:200]}
            if not res.get("error"):
                break
            # MANIFEST_CHANGED = another writer between read and lock: one more try. A refresh that could not even start
            # (WP S iv, 0xC0000142) is retried with a backoff, a few times, before this round gives up on it.
            # a timed-out refresh gets no backoff series (each try costs the whole command timeout), only the second try
            transient = bool(res.get("transient")) and not res.get("timed_out")
            if tries >= (1 + len(CHAIN_REFRESH_BACKOFF_S) if transient else 2):
                break
            if transient:
                self.sleep(CHAIN_REFRESH_BACKOFF_S[tries - 1])
        self._manifest = None
        self._jsonl("chain.jsonl", {"at": self.iso(), "round": self.st["round"], "videos": list(videos),
                                    "chained": chained, "refresh": res, "tries": tries})
        if res.get("error") and self._faulted():
            return []
        if res.get("error") and res.get("transient"):
            return self._park_chains(videos, chained, str(res["error"]))
        if res.get("error"):
            self.stop("STOP_CHAIN_REFRESH", f"take_chaining.refresh: {res['error']}", chained)
            return []
        for x in chained:
            self.video[x].pop("chain_refresh_fails", None)
        waiting = set(res.get("waiting") or [])
        doc = _read_json(self.muse / "shots_manifest.json", {})   # the manifest as refresh left it
        blocks = {str(s.get("shot_id")): s.get("chain") for s in ((doc.get("shots") if isinstance(doc, dict) else doc) or [])
                  if isinstance(s, dict)}
        out: List[str] = []
        for x in videos:
            p = deps.get(x)
            b = blocks.get(x)
            # still CHAIN after refresh but no applied ref (waiting, or skipped e.g. skipped_take_sent): never send it
            # unchained after its predecessor PASSed; a refresh demotion to NONE is S3's own decision and is sent
            no_ref = x in waiting or not isinstance(b, dict) or (b.get("decision") == "CHAIN" and not b.get("applied"))
            if p and no_ref and (self.video.get(str(p)) or {}).get("status") == "PASS":
                self.set_status("video", x, "FLAGGED", f"CHAIN_REF_NOT_APPLIED: {p}")
            else:
                out.append(x)
        return out

    def _ledger_attempts(self) -> Tuple[List[Dict[str, Any]], str]:
        """(attempts with their identity merged in, "") or ([], why) when the ledger is unreadable."""
        try:
            led = lane_ledger.read_ledger(self.muse)
        except lane_ledger.LedgerAbsent:
            return [], ""
        except lane_ledger.LedgerError as exc:
            return [], str(exc)[:200]
        out: List[Dict[str, Any]] = []
        for e in led.get("entries") or []:
            ident = e.get("take_identity") or {}
            for a in e.get("attempts") or []:
                out.append({**a, "_shot": a.get("shot_id") or ident.get("shot_id"),
                            "_version": a.get("shot_version", ident.get("shot_version"))})
        legacy = [a for a in out if a.get("status") == "RESOLVED" and a.get("reason") == "FAILED_TERMINAL"
                  and all(a.get(k) for k in ("batch_id", "slot_id", "request_id", "child_key"))]
        if legacy:
            why = _read_legacy_rejected(legacy, _custody_jobs_db(self))
            if why:
                return [], why
        return out, ""

    def _move_aside(self, ident: str) -> None:
        it = self.stills[ident]
        if not it["redo"] or it["moved_take"] == it["take_index"]:
            return
        tgt = self.design_target(ident)
        it["moved_take"] = it["take_index"]
        if tgt is not None and tgt.exists():
            dest = self.muse / "assets" / "setups" / f"_replaced_{datetime.fromtimestamp(self.now(), tz=timezone.utc):%Y%m%dT%H%M%SZ}" / tgt.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tgt, dest)
            it["moved_from"], it["moved_to"] = str(tgt), str(dest)
        d, self._defer = getattr(self, "_defer", 0), 0   # the file moved: record it now (no pending is set yet)
        try:
            self.save()
        finally:
            self._defer = d

    def _scene_kf_ids(self) -> Set[str]:
        """S2: this run's scene keyframes, by the planner's own naming (``lane_plan._planned`` "scenes": always
        ``KF_<first manifest shot of a keyframe_key>`` or ``KF_<kf_id>``); never by design_kind (scenes are "plate"
        too, like location plates). An item design_stills.json lists with another kind (an anchor whose image stem is
        ``KF_*``) is not a scene (Codex r2 #8); an unreadable file falls back to the name rule."""
        try:
            items = _load_design_items(self.muse)
        except (OSError, ValueError):
            items = {}
        return {i for i in self.stills
                if i.startswith("KF_") and (items.get(i) or {}).get("design_kind", "plate") == "plate"}

    def _design_needs_review(self, ident: str) -> bool:
        still = self.stills[ident]
        return still["status"] == "FLAGGED" and not str(still.get("reason") or "").startswith("STILL_DEP_CAPPED:")

    def _design_phase(self, s: List[str]) -> List[str]:
        """S2 (D2/D7): while any other still of the run (anchor, turnaround, plate, prop) is PENDING, scene keyframes
        are not picked: in ship1 30 KF stills went out with no reference inputs. Once the design stills are settled
        and any of them PASSed since the last re-plan, ``lane-design plan`` runs once (no scene keyframe in flight)
        so the scene prompts use the promoted refs; items it adds (turnarounds) join the run PENDING. When the in-run
        judge is off, FLAGGED design stills need agent review before scene keyframes can be sent unless blocked by a
        capped dependency. Capped design stills and their blocked dependents raise DESIGN_INCOMPLETE and let keyframes
        proceed. Three failed re-plans stop STOP_DESIGN_REPLAN."""
        scenes = self._scene_kf_ids()
        design = [i for i in self.stills if i not in scenes]
        dr = self.st.setdefault("design_replan", {"sig": "", "fails": 0, "attn": False})
        if dr.get("stale"):   # a SPEC_FAILED DESIGN_STALE: re-plan once no still wave is out, before it is sent again
            if not self._inflight() and self._replan_once(dr, [], scenes):
                dr["stale"] = False
            if dr.get("stale"):
                s = [i for i in s if not str(self.stills[i]["reason"]).startswith("NOT_SENT: DESIGN_STALE")]
        rest = [i for i in s if i not in scenes]
        if any(self.stills[i]["status"] == "PENDING" for i in design):
            return rest
        passed = sorted(i for i in design if self.stills[i]["status"] == "PASS")
        sig = hashlib.sha256(json.dumps(passed).encode("utf-8")).hexdigest()[:16] if passed else ""
        if sig != dr["sig"]:
            if any(self.stills[i]["pending"] for i in scenes):
                return rest   # lane_plan refuses WAVE_IN_FLIGHT: re-plan when the keyframe waves are back
            if not self._replan_once(dr, passed, scenes):
                return rest
            dr["sig"] = sig
            added = self._add_planned(scenes)
            if added:
                return rest + added   # their deps (the anchors) are settled: the design phase goes on with them
        bad = sorted(i for i in design if self.stills[i]["status"] in ("FLAGGED", "CAPPED"))
        if not self.judge_on and any(self._design_needs_review(i) for i in bad):
            return rest
        if bad and not dr["attn"]:
            dr["attn"] = True
            self.attention("DESIGN_INCOMPLETE", bad, "scene keyframes go with the design refs that exist")
        return s

    def _replan_once(self, dr: Dict[str, Any], passed: Sequence[str], scenes: Set[str]) -> bool:
        """Up to 3 tries in a row (nothing else may be left to send meanwhile), then STOP_DESIGN_REPLAN."""
        for _ in range(3):
            if self._replan_all(passed):
                dr["fails"] = 0
                return True
            if self._faulted():
                return False
            dr["fails"] = int(dr["fails"]) + 1
        self.stop("STOP_DESIGN_REPLAN", "lane-design plan failed 3 times after the design stills", sorted(scenes))
        return False

    def _replan_all(self, passed: Sequence[str]) -> bool:
        argv = [self.py, "-m", "muse_studio.cli", "lane-design", str(self.muse), "plan"]
        rc, out = self._muse(argv)
        res = _json_out(out)
        ok = rc == 0 and res.get("ok") is True
        self._jsonl("replan.jsonl", {"at": self.iso(), "round": self.st["round"], "after_design": list(passed),
                                     "groups": "all", "rc": rc, "ok": ok, "code": res.get("code") or "",
                                     "reason": str(res.get("reason") or "")[:300]})
        return ok

    def _add_planned(self, scenes: Set[str]) -> List[str]:
        """S2: design items the re-plan added (e.g. turnarounds once an anchor exists) whose image is not on disk."""
        try:
            items = _load_design_items(self.muse)
        except Exception:   # noqa: BLE001 - unreadable: the spec reports it
            return []
        added = []
        for i, it in items.items():
            if i in self.stills or i in scenes or i.startswith("KF_") or not isinstance(it, Mapping):
                continue
            tgt = self.design_target(i)
            if tgt is None or tgt.exists():
                continue
            self.stills[i] = _new_state(self.run_id, {**self.cfg, "stills": [i], "video": []})["stills"][i]
            added.append(i)
        if added:
            self.st.setdefault("planned_added", []).extend(added)
            self._jsonl("replan.jsonl", {"at": self.iso(), "added": added})
        return added

    def _replan(self, ids: Sequence[str]) -> None:
        """Re-record the planner's current form of re-keyed stills (their targets were just moved aside) before the
        spec reads ``design_stills.json``: after a restage / recompile the recorded prompt is stale and the spec would
        refuse DESIGN_STALE, losing a round (AP1 redo). Only the groups of ``ids``; a refusal is logged and left to the
        spec (same outcome as before)."""
        if not ids:
            return
        try:
            design = _load_design_items(self.muse)
        except Exception as exc:   # noqa: BLE001 - the spec reports the unreadable design file itself
            self._jsonl("replan.jsonl", {"at": self.iso(), "ids": list(ids), "error": f"{type(exc).__name__}: {exc}"[:300]})
            return
        groups: List[str] = []
        for i in ids:
            kind = str((design.get(i) or {}).get("design_kind") or "")
            g = {"anchor": "anchors", "turnaround": "turnarounds"}.get(kind) or (
                ("scenes" if i.startswith("KF_") else "plates") if kind == "plate" else "")
            if g and g not in groups:
                groups.append(g)
        if not groups:
            return
        argv = [self.py, "-m", "muse_studio.cli", "lane-design", str(self.muse), "plan"]
        for g in groups:
            argv += ["--group", g]
        rc, out = self._muse(argv)
        res = _json_out(out)
        self._jsonl("replan.jsonl", {"at": self.iso(), "round": self.st["round"], "ids": list(ids), "groups": groups,
                                     "rc": rc, "ok": res.get("ok") is True, "code": res.get("code") or "",
                                     "reason": str(res.get("reason") or "")[:300]})

    def _variant_ok(self, sid: str) -> bool:
        gen = self.manifest_shot(sid).get("generability")
        level = str((gen.get("level") if isinstance(gen, Mapping) else gen) or "").upper()
        req_takes = 1
        if isinstance(gen, Mapping) and isinstance(gen.get("takes"), int) and not isinstance(gen.get("takes"), bool):
            req_takes = gen["takes"]
        return level in ("RED", "AMBER") or req_takes >= 2 or bool(self.video[sid]["rejected"])

    def _variants_today(self, attempts: Sequence[Mapping[str, Any]]) -> int:
        today = datetime.fromtimestamp(self.now(), tz=timezone.utc).strftime("%Y-%m-%d")
        ledger_n = sum(1 for a in attempts if str(a.get("recorded_at") or "").startswith(today))
        v = self.st["variants_sent_today"]
        return ledger_n + (v["n"] if v["day"] == today else 0)

    # -- WP SO5 takes policy (takes_policy.py; only with world_rules.takes_policy_v1) --
    def _takes_for(self, videos: Sequence[str], room: int) -> Dict[str, int]:
        """Takes per picked shot this build: wanted by rating / dialogue / redo, extras cut to ``room`` (the smaller
        of the variant_daily_cap room and the sends left after one take each). A dropped extra take is logged."""
        want = []
        for sid in videos:
            level = self.rating(sid)[0]
            dialogue = bool(str((self._beat_file(MANIFEST_FILE).get(sid) or {}).get("dialogue") or "").strip())
            want.append((sid, max(1, TP.wanted(level, dialogue, bool(self.video[sid]["rejected"]))), level, dialogue))
        takes, dropped = TP.allocate(want, room)
        for row in dropped:
            self._jsonl("takes_dropped.jsonl", {"at": self.iso(), "run": self.run_id, "round": self.st["round"],
                                                "room": max(0, room), **row})
        return takes

    def _so5_slots(self, videos: Sequence[str], takes: Mapping[str, int], p_chunks: Sequence[List[str]],
                   multi: Sequence[Sequence[Tuple[str, ...]]], mix_n: int, vsize: int, led_ver: Mapping[str, int]
                   ) -> List[Tuple[List[str], int, bool, int, Optional[Dict[str, int]], List[str]]]:
        """Video wave slots under the takes policy: (ids, physical take index, parallel, shot version, {id: logical
        take} for a mixed wave else None, spare-eligible ids). Every take of a shot carries the same shot version."""
        def ver_of(ids: Sequence[str]) -> int:
            return 1 + max(max(led_ver.get(s, 0), self.video[s]["shot_version"]) for s in ids)

        out: List[Tuple[List[str], int, bool, int, Optional[Dict[str, int]], List[str]]] = []
        if mix_n:   # SO5b: one shot version for every mixed wave; physical take index = wave position 1..W
            ver = ver_of(videos)
            for j, tmap in enumerate(TP.pack_mixed(list(videos), takes, mix_n, vsize)):
                if not tmap:
                    continue
                ids = list(tmap)
                # a SPEC_TAKES spare is take 2: only beside a single-take shot sent at physical take 1
                ok = [x for x in ids if takes[x] == 1 and self._spare_eligible(x)] if self.spec_on and j == 0 else []
                out.append((ids, j + 1, any(takes[x] > 1 for x in ids), ver, dict(tmap), ok))
            return out
        for chunk in p_chunks:
            ok = [x for x in chunk if self._spare_eligible(x)] if self.spec_on else []
            out.append((list(chunk), 1, False, ver_of(chunk), None, ok))
        for layers in multi:
            ver = ver_of(layers[0])
            for t, ids in enumerate(layers, start=1):
                out.append((list(ids), t, True, ver, None, []))
        return out

    def build(self, stills: List[str], videos: List[str], *, trim: bool = False,
              free: Optional[int] = None, probe: bool = False) -> Tuple[List[Dict[str, Any]], str]:
        """Wave dicts for the picked ids (state committed: attempts, pending, sends, wmeta) and the runner stop text, or
        ([], text) with ``state["stop"]`` set when nothing may go out. ``free`` (item 5a, pull mode): the number of
        accounts free now; the waves are packed over them (balanced, never empty). None = chunks of the cap (today)."""
        st, cfg = self.st, self.cfg
        attempts, why = self._ledger_attempts()
        if self.ls_on and why and (stills or videos):   # ship2 D70: no send, still or video, on an unreadable ledger
            self.stop("STOP_HELD", f"custody unknown: the film ledger is unreadable ({why})", stills + videos)
            return [], "AUTOPILOT_STOP: STOP_HELD"
        if self.ls_on and (stills or videos):   # ship2 D70: the ceiling again on the ledger read now (replan-added items)
            stills, videos = self._render_cap(stills, videos)
            if st["stop"]:
                return [], "AUTOPILOT_STOP: " + st["stop"]
            if not (stills or videos):
                self.save()
                return [], ""
        if videos:
            if why:
                self.stop("STOP_HELD", f"custody unknown: the film ledger is unreadable ({why})", videos)
                return [], "AUTOPILOT_STOP: STOP_HELD"
            blocked = sorted({a["_shot"] for a in attempts if a["_shot"] in videos and a.get("status") in lane_ledger.BLOCKING_STATUSES})
            if blocked:
                self.stop("STOP_HELD", f"the film ledger holds {','.join(blocked)} (blocking attempt); not held by this run"
                          + self._chain_blocked_note(set(blocked) | self._held_ids()), blocked)
                return [], "AUTOPILOT_STOP: STOP_HELD"
            if self._chain_on():
                videos = self._chain_refresh(videos)
                if st["stop"]:
                    return [], "AUTOPILOT_STOP: " + st["stop"]
                if not (stills or videos):
                    self.save()
                    return [], ""   # every picked shot was flagged: the next pick re-evaluates
            if self.handoff_on:
                # WP SO1: re-checked on the final first image, after the chain refresh; one that moved waits for the
                # next pick (which hands it off again), never goes out on the old frame
                rows = self._openings_rows()
                keep = []
                self._handoff_verified = {}
                for sid in videos:
                    ok, sha, why = self._handoff_ok(sid, rows)
                    if ok:
                        keep.append(sid)
                        self._handoff_verified[sid] = sha
                    else:
                        self._handoff_stale(sid, why, "HANDOFF_NOT_BOUND_AT_DISPATCH")
                videos = keep
                if not (stills or videos):
                    self.save()
                    return [], ""
        if self.ws_on:
            # WAVE_SCHEDULER_V1: full batches; a remainder below min_fill waits for the next pull while any wave of this
            # run is in flight (a round start has none in flight: everything goes). Held-back ids are not committed.
            last = not st["current"] or not self._inflight()
            stills = stills[:sum(self._ws_sizes(len(stills), "stills", last))]
            videos = videos[:sum(self._ws_sizes(len(videos), "video", last and not stills))]
            if not (stills or videos):
                self.save()
                return [], ""
        if self.takes_on and videos:   # WP SO5: RED is never sent (the pick's rating gate already holds it back)
            videos = [x for x in videos if TP.wanted(self.rating(x)[0], False, False) or self._rating_gate(x)]
            if not (stills or videos):
                self.save()
                return [], ""
        variants: List[str] = []
        if cfg["variants"] and not self.takes_on:
            room = cfg["variant_daily_cap"] - self._variants_today(attempts)
            variants = [s for s in videos if self._variant_ok(s)][:max(0, room)]
            if room < len(variants):
                variants = variants[:max(0, room)]
        n = len(stills) + len(videos)
        left = cfg["max_sends"] - st["sends"]
        vsize = min(cfg["wave_size"], SLOTS_MAX["video"])
        ssize = min(cfg["wave_size"], SLOTS_MAX["stills"])   # AP1: a stills batch holds at most 4 slots
        if free is not None and cfg["retry_variants"] and not cfg["variants"] and videos and not self.takes_on:
            # item 5c: a retry of a rejected take goes as two parallel takes while the waves still fit the free accounts
            room = min(cfg["variant_daily_cap"] - self._variants_today(attempts), left - n)
            cand = [x for x in videos if self.video[x]["rejected"]][:max(0, room)]
            while cand:
                plain_n = len(videos) - len(cand)
                need = (math.ceil(len(stills) / ssize) + math.ceil(plain_n / vsize)
                        + 2 * math.ceil(len(cand) / vsize))
                if need <= free:
                    break
                cand.pop()
            variants = cand
        if n + len(variants) > left:
            variants = []   # a variant is the first thing to give up
        if n > left:
            if not trim or left <= 0:
                self.stop("STOP_BUDGET", f"max_sends {cfg['max_sends']}: {st['sends']} used, next round needs {n}")
                return [], "AUTOPILOT_BUDGET"
            keep = (stills + videos)[:left]
            stills, videos = [i for i in stills if i in keep], [i for i in videos if i in keep]
            n = len(keep)
        vprobe, self._vprobe_now = self._vprobe_now and bool(videos), False
        if vprobe:   # S6: the video breaker's probe is one shot, one take, in every configuration
            variants = []
        takes: Dict[str, int] = {}   # WP SO5: shot -> takes this build (empty = flag OFF)
        if self.takes_on and videos and not probe and not vprobe:   # WP SO5: the breaker / quota canary build is one take
            takes = self._takes_for(videos, min(cfg["variant_daily_cap"] - self._variants_today(attempts), left - n))
            if self.ls_on:   # S1 (Codex r2 #1): the takes policy never sends past the ledger render cap
                for x in takes:
                    takes[x] = max(1, min(takes[x], self._render_ceiling("video", x) - _paid_renders(attempts, x)))
            variants = [x for x in videos if takes[x] > 1]
        extra = sum(takes.values()) - len(takes) if takes else len(variants)   # sends beyond one per id
        rnd = st["round"]
        rdir = self.D / f"round_{rnd}"
        rdir.mkdir(parents=True, exist_ok=True)
        if self.ls_on:   # S1 (D9): never a take number the ledger or the disk already used for this still
            for i in stills:
                it = self.stills[i]
                used = [int(a.get("take_index") or 0) for a in attempts if a.get("_shot") == i]
                used += _made_takes({"film_root": str(self.film_root)}, i, it.get("promoted") or "")
                it["take_index"] = max([int(it["take_index"])] + [u + 1 for u in used])
        for i in stills:
            self._move_aside(i)
        self._replan([i for i in stills if self.stills[i].get("redo")])
        seq = dict(st["seq"])
        waves: List[Dict[str, Any]] = []
        metas: Dict[str, Dict[str, Any]] = {}

        def new_id(kind: str) -> str:
            key = f"{rnd}_{kind}"
            k = seq.get(key, 0)
            seq[key] = k + 1
            return f"ap{rnd}_{kind}_{k}", k

        plain = [x for x in videos if x not in variants]
        multi = TP.chunk_multi(variants, takes, vsize) if takes else []   # WP SO5: waves by take per multi chunk
        multi_n = sum(len(c) for c in multi) if takes else 2 * math.ceil(len(variants) / vsize)
        mix_n = TP.mixed_wave_count(takes, vsize) if takes and self.mix_on else 0   # SO5b: all video ids mixed
        if mix_n:
            plain, multi, multi_n = [], [], 0
        if self.ws_on:   # the ids left after the hold above, in the fewest balanced batches
            s_chunks = _chunks(stills, WS.full_sizes(len(stills), ssize, True))
            p_chunks = _chunks(plain, WS.full_sizes(len(plain), vsize, True))
        elif free is None:
            s_chunks = [stills[o:o + ssize] for o in range(0, len(stills), ssize)]
            p_chunks = [plain[o:o + vsize] for o in range(0, len(plain), vsize)]
        else:   # item 5a: every group gets its minimum waves; spare accounts split plain video first, then stills
            s_min, p_min = math.ceil(len(stills) / ssize), math.ceil(len(plain) / vsize)
            spare = max(0, free - s_min - p_min - multi_n - mix_n)
            p_k = min(len(plain), p_min + spare)
            spare -= p_k - p_min
            if mix_n:   # SO5b: the spare accounts split the mixed video waves first (as they split plain video)
                grown = min(sum(takes.values()), mix_n + spare)
                spare -= grown - mix_n
                mix_n = grown
            s_k = min(len(stills), s_min + spare)
            s_chunks = _chunks(stills, pack_sizes(len(stills), s_k, ssize))
            p_chunks = _chunks(plain, pack_sizes(len(plain), p_k, vsize))
        for chunk in s_chunks:
            wid, k = new_id("stills")
            sargs = list(cfg["stills_spec_args"]) + ["--take-index", str(max(self.stills[i]["take_index"] for i in chunk))]
            corr = {i: self.stills[i]["correction"] for i in chunk if self.stills[i]["correction"]}
            if corr:
                cf = rdir / f"corrections_{k}.json"
                _write_json(cf, corr)
                sargs += ["--corrections", str(cf)]
            waves.append({"wave_id": wid, "kind": "stills", "ids": chunk, "spec_args": sargs})
            metas[wid] = {"kind": "stills", "ids": chunk, "round": rnd, "take": 1}
        groups: List[Tuple[List[str], bool]] = [(c, False) for c in p_chunks]
        groups += [(variants[o:o + vsize], True) for o in range(0, len(variants), vsize)]
        led_ver: Dict[str, int] = {}
        for a in attempts:
            if isinstance(a["_version"], int):
                led_ver[a["_shot"]] = max(led_ver.get(a["_shot"], 0), a["_version"])
        spare_ok: Dict[str, List[str]] = {}   # SPEC_TAKES_V1: take-1 wave -> its shots that may get a spare later
        # (ids, physical take index, parallel, shot version, {id: logical take} or None, spare-eligible ids)
        slots: List[Tuple[List[str], int, bool, int, Optional[Dict[str, int]], List[str]]] = []
        if takes:
            slots = self._so5_slots(videos, takes, p_chunks, multi, mix_n, vsize, led_ver)
        for chunk, var in (groups if not takes else ()):
            ver = 1 + max(max(led_ver.get(s, 0), self.video[s]["shot_version"]) for s in chunk)
            ok = [x for x in chunk if self._spare_eligible(x)] if self.spec_on and not var else []
            for take in ((1, 2) if var else (1,)):
                slots.append((list(chunk), take, var, ver, None, ok))
        for chunk, take, var, ver, tmap, ok in slots:
            wid, _ = new_id("video")
            sargs = list(cfg["video_spec_args"]) + ["--shot-version", str(ver), "--take-index", str(take)]
            if var or ok:   # D25: a later spare is accepted only beside a take 1 that opted in to parallel takes
                sargs.append("--parallel-take")
            if ok:
                spare_ok[wid] = ok
            corr = {x: " ".join(dict.fromkeys(self.video[x]["take_corrections"].values()))
                    for x in chunk if self.video[x].get("take_corrections")}
            if corr:   # take_drift_gate_v1: a re-sent drifted take carries its correction (no file otherwise)
                cf = rdir / f"take_corrections_{wid}.json"
                _write_json(cf, corr)
                sargs += ["--corrections", str(cf)]
            if self.handoff_on:   # WP SO1: the spec refuses a shot whose design moved after this check
                sargs += self._handoff_pin(rdir, wid, chunk, self._handoff_verified)
            waves.append({"wave_id": wid, "kind": "video", "ids": list(chunk), "spec_args": sargs})
            metas[wid] = {"kind": "video", "ids": list(chunk), "round": rnd, "take": take, "variant": var,
                          "shot_version": ver}
            if tmap is not None:   # SO5b: per-id logical take (the wave's --take-index is only the physical one)
                metas[wid]["takes"] = dict(tmap)
            if vprobe:
                metas[wid]["vprobe"] = True   # S6: the breaker's probe wave (only it closes a 403 hold)
            if self.takes_on:
                metas[wid]["so5"] = True   # WP SO5: twin rules follow the stored wave, never the flag at resume
        try:   # validate before anything is committed
            LR.load_plan({**self.base, "waves": waves, "logs_dir": str(rdir)})
        except LR.PlanError as exc:
            self.stop("STOP_PLAN_ERROR", str(exc))
            return [], "AUTOPILOT_STOP: STOP_PLAN_ERROR"
        now = self.now()
        st["seq"] = seq
        cost = n
        for wid, meta in metas.items():
            st["wmeta"][wid] = meta
            ids = meta["ids"]
            for i in ids:
                it = self.stills[i] if meta["kind"] == "stills" else self.video[i]
                it["pending"].append(wid)
                it["waves"].append(wid)
                if _item_take(meta, i) == 1:
                    it["attempts"] += 1
                    # H1 (Codex AP1 fixes-6): the design this attempt sends, recorded where the attempt is counted;
                    # requeue/approve give attempts back only when the design differs from it. A refund restores it.
                    it["sent_fingerprint_prev"] = it.get("sent_fingerprint")
                    it["sent_fingerprint"] = _design_fingerprint(self.muse, i)
                if meta["kind"] == "video":
                    it.update(shot_version=meta["shot_version"], sent_any=False, reg_any=False, qc_unv_any=False)
                    it.pop("counted_fail", None)
                    it.pop("spec_refused", None)
                    it.pop("undelivered_wave", None)
                    if self.takes_on:
                        it.pop("spare_t1_row", None)   # WP SO5: a new attempt; a take 1 row saved before is stale
                    if i in spare_ok.get(wid, ()):
                        it["spare_ok"] = wid
                    if _item_take(meta, i) == 1:
                        st["metrics"]["queued_at"][i] = now
                        need = [st["metrics"]["still_pass_at"].get(x) for x in self.cfg["needs"].get(i, [])]
                        if need and all(x is not None for x in need):
                            st["metrics"]["still_to_video_s"].append(round(now - max(need), 1))
        if extra:
            cost += extra
            today = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
            v = st["variants_sent_today"]
            v["n"] = (v["n"] if v["day"] == today else 0) + extra
            v["day"] = today
            st["metrics"]["variant_slots"] += extra
        st["sends"] += cost
        st["final_audit"] = None
        if st["current"]:
            st["current"]["budgeted"] += cost
        else:
            st["_cost"] = cost
        self.save()
        return waves, ""

    def _ws_sizes(self, n: int, kind: str, last: bool) -> List[int]:
        cap = min(self.cfg["wave_size"], SLOTS_MAX[kind])
        fill = self.cfg.get("wave_min_fill") or WS.min_fill(cap)
        if last or fill <= 1:
            return WS.full_sizes(n, cap, True)
        full, rem = divmod(n, cap)
        return [cap] * full + ([rem] if rem and rem >= fill else [])

    # -- SPEC_TAKES_V1 (docs/production/WAVE_SCHEDULER_V1.md section 7) --
    _SPARE_UNCERTAIN = ("EXPIRED_NEEDS_RECONCILE", "RESULT_CORRUPT", "AMBIGUOUS")   # take 1 custody unknown: no spare

    def _spare_rate(self, sid: str) -> float:
        return SP.rate_of(self.manifest_shot(sid), self.spec_rates)

    def _spare_eligible(self, sid: str) -> bool:
        """Before its take 1 is committed: a first attempt whose spare (attempt 2) still fits max_attempts, of a shot
        type whose measured first-take pass rate is below the ceiling."""
        if self.takes_on and self.rating(sid)[0] == "AMBER":
            return False   # WP SO5: AMBER is one take per attempt; a parallel spare would be its twin again
        return (self.video[sid]["attempts"] == 0 and self.max_attempts >= 2
                and self._spare_rate(sid) < self.spec_ceiling)

    def _spares(self, extra: int) -> List[Dict[str, Any]]:
        """Spare-only video waves (take 2, ``--parallel-take``, the take 1 shot version) for shots whose take 1 is still
        in flight, at most one wave per account in ``extra`` (leasable accounts the real waves leave idle). A spare is
        the shot's next attempt (counted against max_attempts) and a send (max_sends, variant_daily_cap). Validated,
        then committed with the same state commit as the real waves. Nothing on a stop, open breaker, quota probe, low
        disk or unreadable ledger; a plan error drops the spares (they are optional) and never stops the run."""
        st, cfg = self.st, self.cfg
        if extra <= 0 or st["stop"] or st["breaker"]["open"] or st["quota"]["probe"] or self._disk_low():
            return []
        if self.ls_on and (st.get("vbreaker") or {}).get("open"):
            return []   # S6: no spare take while video is out (a probe is one take)
        attempts, why = self._ledger_attempts()
        if why:
            return []
        left = min(cfg["max_sends"] - st["sends"], cfg["variant_daily_cap"] - self._variants_today(attempts))
        if left <= 0:
            return []
        held = self._held_ids()
        cand = []
        for sid, it in self.video.items():
            wid = it.get("spare_ok")
            if not wid:
                continue
            ver = it["shot_version"]
            if (it["status"] != "PENDING" or it["pending"] != [wid] or sid in held or it.get("done_no_ev")
                    or it["attempts"] >= self.max_attempts
                    or (self.ls_on and _paid_renders(attempts, sid) + 1 > self._render_ceiling("video", sid))   # D70
                    or _design_fingerprint(self.muse, sid) != it.get("sent_fingerprint")
                    or (self.handoff_on and not (it.get("handoff_pin") or {}).get("base_sha256"))
                    or (self.takes_on and (self._rating_block(sid) or self.rating(sid)[0] == "AMBER"))   # WP SO5
                    or any(a["_shot"] == sid and a.get("status") in lane_ledger.BLOCKING_STATUSES
                           and (a["_version"] != ver or a.get("status") in self._SPARE_UNCERTAIN) for a in attempts)):
                continue   # settled, held, uncertain (in custody or the ledger), at its cap, redesigned, or another
                #            version open in the ledger
            cand.append(sid)
        vsize = min(cfg["wave_size"], SLOTS_MAX["video"])
        groups: List[Tuple[int, List[str]]] = []   # one shot version per wave (one --shot-version)
        n = 0
        for sid in SP.rank(cand, self._spare_rate, self.spec_ceiling):
            if n >= left:
                break
            ver = self.video[sid]["shot_version"]
            g = next((g for v, g in groups if v == ver and len(g) < vsize), None)
            if g is None:
                if len(groups) >= extra:
                    continue
                g = []
                groups.append((ver, g))
            g.append(sid)
            n += 1
        if not groups:
            return []
        rnd = st["round"]
        rdir = self.D / f"round_{rnd}"
        rdir.mkdir(parents=True, exist_ok=True)
        seq = dict(st["seq"])
        waves: List[Dict[str, Any]] = []
        metas: Dict[str, Dict[str, Any]] = {}
        for ver, chunk in groups:
            k = seq.get(f"{rnd}_video", 0)
            seq[f"{rnd}_video"] = k + 1
            wid = f"ap{rnd}_video_{k}"
            sargs = list(cfg["video_spec_args"]) + ["--shot-version", str(ver), "--take-index", "2", "--parallel-take"]
            corr = {x: " ".join(dict.fromkeys(self.video[x]["take_corrections"].values()))
                    for x in chunk if self.video[x].get("take_corrections")}
            if corr:   # the same correction its take 1 carries
                cf = rdir / f"take_corrections_{wid}.json"
                _write_json(cf, corr)
                sargs += ["--corrections", str(cf)]
            if self.handoff_on:   # WP SO1: take 1's own pin entries (the spare carries the design take 1 was sent with)
                sargs += self._handoff_pin(rdir, wid, chunk)
            waves.append({"wave_id": wid, "kind": "video", "ids": list(chunk), "spec_args": sargs})
            metas[wid] = {"kind": "video", "ids": list(chunk), "round": rnd, "take": 2, "variant": True,
                          "shot_version": ver, "spare": True}
        try:
            LR.load_plan({**self.base, "waves": waves, "logs_dir": str(rdir)})
        except LR.PlanError as exc:
            self._jsonl("spare_takes.jsonl", {"at": self.iso(), "round": rnd, "error": str(exc)[:300]})
            return []
        if self.takes_on:
            for meta in metas.values():
                meta["so5"] = True   # WP SO5: the stored wave decides the twin rules at resume
        now = self.now()
        st["seq"] = seq
        for wid, meta in metas.items():
            st["wmeta"][wid] = meta
            for i in meta["ids"]:
                it = self.video[i]
                it["pending"].append(wid)
                it["waves"].append(wid)
                it["attempts"] += 1   # the spare is the shot's next attempt: it counts against max_attempts
                it.pop("spare_ok", None)
        today = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
        v = st["variants_sent_today"]
        v["n"] = (v["n"] if v["day"] == today else 0) + n
        v["day"] = today
        st["metrics"]["spare_slots"] = st["metrics"].get("spare_slots", 0) + n
        st["sends"] += n
        st["final_audit"] = None
        if st["current"]:
            st["current"]["budgeted"] += n
        self._jsonl("spare_takes.jsonl", {"at": self.iso(), "round": rnd, "waves": {w: m["ids"] for w, m in metas.items()}})
        self.save()
        return waves

    def _spare_gone(self, wid: str, row: Mapping[str, Any], ids: Sequence[str], unsent: Set[str]) -> Set[str]:
        """The shots of spare wave ``wid`` whose spare never left the machine (custody-unsent, pruned by the spec step,
        or the whole wave unsent): its own attempt is given back (the take 1 attempt and fingerprint stay)."""
        jd, state = str(row.get("job_dir") or ""), row.get("state")
        nothing = not jd and (state in ("NOT_RUN", "SKIPPED", "PENDING", "RUNNING", "SUBMITTED", "") or state is None
                              or str(row.get("reason") or "").startswith("SPEC_FAILED"))
        dropped = set(row.get("spec_dropped") or [])
        gone = {i for i in ids if nothing or i in unsent or i in dropped}
        for sid in gone:
            it = self.video[sid]
            if wid in it["pending"]:
                it["pending"].remove(wid)
            it["attempts"] = max(0, it["attempts"] - 1)
            self.st["metrics"]["spares_refunded"] = self.st["metrics"].get("spares_refunded", 0) + 1
        return gone

    def _twin_gone(self, wid: str, row: Mapping[str, Any], meta: Mapping[str, Any], ids: Sequence[str],
                   unsent: Set[str]) -> Set[str]:
        """WP SO5: the shots of video wave ``wid`` sent there as a twin (logical take >= 2) whose twin never left the
        machine (custody-unsent, pruned by the spec step, or the whole wave unsent). A twin holds no attempt, so nothing
        is given back; the shot is decided from its take 1 (``_spare_take1_row``), as a spare that never left."""
        twins = [i for i in ids if _item_take(meta, i) >= 2]
        if not twins:
            return set()
        jd, state = str(row.get("job_dir") or ""), row.get("state")
        nothing = not jd and (state in ("NOT_RUN", "SKIPPED", "PENDING", "RUNNING", "SUBMITTED", "") or state is None
                              or str(row.get("reason") or "").startswith("SPEC_FAILED"))
        dropped = set(row.get("spec_dropped") or [])
        gone = {i for i in twins if nothing or i in unsent or i in dropped}
        for sid in gone:
            if wid in self.video[sid]["pending"]:
                self.video[sid]["pending"].remove(wid)
        return gone

    def _spare_take1_row(self, sid: str) -> Dict[str, Any]:
        """The row a shot whose spare never left is decided with: nothing of the spare's own row (its state, QC flag)
        applies. The take 1 row when it settled first (its refusal stands); else the shot's last recorded job dir."""
        saved = self.video[sid].pop("spare_t1_row", None)
        if isinstance(saved, dict):
            return dict(saved)
        jd = next((j for j, v in reversed(list(self.st["jobs"].items())) if sid in (v.get("slots") or [])), "")
        return {"state": "NOT_RUN", "reason": "SPARE_NOT_SENT", "job_dir": jd}

    def _plan_accounts(self) -> List[str]:
        """The run's accounts without those the lane refused as not ACTIVE (all of them when none would be left)."""
        accts = list(self.base.get("accounts") or [])
        bad = set(self.st.get("inactive_accounts") or []) | self._probe_excluded
        return [a for a in accts if a not in bad] or accts

    def _write_plan(self, cur: Mapping[str, Any]) -> None:
        plan = {**self.base, "accounts": self._plan_accounts(), "waves": list(cur["initial"]) + list(self.st["fed_waves"]),
                "logs_dir": str(self.D / f"round_{cur['round']}"), "resume": True, "qc_scope": "wave",
                "qc_async": True,   # THROUGHPUT_WP1 item 2: qc-audit / UI projection off the account path
                "spec_prune": True}   # item 5b: one refused shot no longer fails its whole wave with 0 children
        _write_json(Path(cur["plan"]), plan)

    def _followups(self, free: Optional[int] = None,
                   spare_free: Optional[int] = None) -> Tuple[List[Dict[str, Any]], str]:
        """``spare_free`` (SPEC_TAKES_V1 only): the leasable idle accounts; those the real waves leave idle carry spares."""
        st = self.st
        if st["stop"]:
            return [], "AUTOPILOT_STOP: " + st["stop"]
        if isinstance(_read_json(self.D / "autopilot_pause.json"), dict):
            return [], ""
        if st["breaker"]["open"]:
            return [], "AUTOPILOT_BREAKER_OPEN"
        if self._disk_low() and not (self.cfg["cleanup"] and self.cleanup_registered() and not self._disk_low()):
            if not st["disk"]["attn"]:
                st["disk"]["attn"] = True
                self.attention("DISK_PAUSE", [], "free space is below the floor; waiting")
            return [], "AUTOPILOT_DISK_PAUSE"
        s, v = self.pick(both=True)
        if not (s or v):
            if spare_free is not None:
                return self._spares(spare_free), ""
            return [], ""
        waves, stop = self.build(s, v, trim=True, free=free)
        if spare_free is not None and not stop and not st["stop"]:
            waves = waves + self._spares(spare_free - len(waves))
        return waves, stop

    # -- disk --
    def _disk_low(self) -> bool:
        return self.free_bytes(self.film_root) < (self.floor + self.cfg["disk_margin_gb"]) * GIB

    def _disk_gate(self) -> str:
        d = self.st["disk"]
        if not self._disk_low():
            d.update(waited_s=0, attn=False)
            return "ok"
        if self.cfg["cleanup"]:
            self.cleanup_registered()
            if not self._disk_low():
                return "ok"
        if not d["attn"]:
            d["attn"] = True
            self.attention("DISK_PAUSE", [], f"free space below {self.floor + self.cfg['disk_margin_gb']:g} GiB; waiting")
        if d["waited_s"] >= self.cfg["max_disk_wait_s"]:
            self.stop("STOP_DISK", "free space stayed below the floor")
            return "stop"
        self.sleep(600)
        d["waited_s"] += 600
        return "wait"

    @staticmethod
    def _reparse(path: Path) -> bool:
        try:
            attrs = getattr(_lstat(path), "st_file_attributes", None)
        except OSError:
            return True   # unknown = refuse
        if attrs is None:
            return os.name == "nt"
        return bool(attrs & 0x400)

    def _junction_in(self, path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
        except ValueError:
            return True
        # F6: the path and EVERY ancestor up to the drive (a junction above the project root redirects the delete too)
        for cur in (path, *path.parents):
            if cur == Path(cur.anchor):
                break
            if self._reparse(cur):
                return True
        return False

    def _canonical_media_index(
        self, extra_roots: Sequence[Path] = ()
    ) -> Dict[str, Set[Tuple[str, int, int]]]:
        """Map sha256 -> {(norm_path, st_dev, st_ino)} across canonical non-job storage (takes, verified_clips, assets)."""
        cache = getattr(self, "_cleanup_hash_cache", None)
        if cache is None:
            cache = {}
            self._cleanup_hash_cache = cache
        out: Dict[str, Set[Tuple[str, int, int]]] = {}
        roots: List[Tuple[Path, Path]] = []
        film_root = getattr(self, "film_root", None)
        muse_root = getattr(self, "muse", None)
        if film_root is not None:
            for r in extra_roots:
                if r is not None:
                    roots.append((r, film_root))
            roots.append((film_root / "takes", film_root))
        if muse_root is not None:
            roots.append((muse_root / "verified_clips", muse_root))
            roots.append((muse_root / "assets", muse_root))
        seen: Set[str] = set()
        for base, anchor_root in roots:
            if not base.is_dir() or self._junction_in(base, anchor_root):
                continue
            for f in base.rglob("*"):
                if not f.is_file() or not f.name.lower().endswith(MEDIA_EXT):
                    continue
                norm_p = os.path.normcase(os.path.abspath(str(f)))
                if norm_p in seen or self._junction_in(f, anchor_root):
                    continue
                seen.add(norm_p)
                try:
                    st = f.stat()
                except OSError:
                    continue
                ckey = (norm_p, st.st_size, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                digest = cache.get(ckey)
                if digest is None:
                    try:
                        digest = _sha256(f)
                    except OSError:
                        continue
                    cache[ckey] = digest
                out.setdefault(digest, set()).add((norm_p, st.st_dev, st.st_ino))
        return out

    def cleanup_registered(self) -> int:
        """Delete the handoff / result zips and unlinked duplicate verified media of jobs whose takes are all registered
        (never rmtree, never through a junction, a result zip or duplicate media file only when every media payload is
        already stored at a canonical non-job location). Returns the freed bytes."""
        attempts, why = self._ledger_attempts()
        if why or not attempts:
            return 0
        by_wave: Dict[str, List[Mapping[str, Any]]] = {}
        for a in attempts:
            by_wave.setdefault(str(a.get("wave_id") or ""), []).append(a)
        takes_root = self.film_root / "takes"
        base_store: Optional[Dict[str, Set[Tuple[str, int, int]]]] = None
        freed = 0
        for jd, info in list(self.st["jobs"].items()):
            wid = info.get("wave")
            rows = by_wave.get(str(wid))
            if wid not in self.st["processed"] or not rows or not all(
                    a.get("status") == "RESOLVED" and a.get("reason") == "RESULT_RECEIVED" for a in rows):
                continue
            jdir, tdir = self.muse / "jobs" / jd, takes_root / "jobs" / jd
            bdirs = sorted(p for p in jdir.glob("BATCHES_V2/*") if p.is_dir())
            top_bdir = self.muse / "BATCHES_V2" / jd
            if top_bdir.is_dir():
                bdirs.append(top_bdir)
            candidates: List[Path] = []
            for bd in bdirs:
                candidates.extend(sorted(bd.glob("*handoff.zip")))
                candidates.extend(sorted(bd.glob("*result.zip")))
                for sub in ("verified_clips", "verified_keyframes"):
                    candidates.extend(
                        mf for mf in sorted((bd / sub).glob("*"))
                        if mf.is_file() and mf.name.lower().endswith(MEDIA_EXT)
                    )
            if not candidates:
                continue
            if base_store is None:
                base_store = self._canonical_media_index()
            store = base_store
            if tdir.is_dir():
                extra = self._canonical_media_index((tdir,))
                if extra:
                    store = {k: set(v) for k, v in base_store.items()}
                    for k, v in extra.items():
                        store.setdefault(k, set()).update(v)
            for z in candidates:
                freed += self._cleanup_one(z, jdir, tdir, store=store)
        return freed

    def _cleanup_one(
        self,
        z: Path,
        jdir: Path,
        tdir: Path,
        *,
        stored_shas: Optional[Set[str]] = None,
        store: Optional[Dict[str, Set[Tuple[str, int, int]]]] = None,
    ) -> int:
        name_low = z.name.lower()
        is_handoff = name_low.endswith("handoff.zip")
        is_result = name_low.endswith("result.zip")
        is_dup_media = not is_handoff and not is_result and name_low.endswith(MEDIA_EXT)
        row = {"at": self.iso(), "path": str(z), "bytes": 0, "sha256": "", "nlink_before": 0, "action": ""}
        try:
            stz = z.stat()
        except OSError:
            return 0
        row.update(bytes=stz.st_size, nlink_before=stz.st_nlink)
        if self._junction_in(z, self.muse):
            row["action"] = "SKIP_JUNCTION"
            self._jsonl("cleanup.jsonl", row)
            return 0
        links = [z]
        if is_result or is_dup_media:
            if store is None and stored_shas is None:
                store = self._canonical_media_index((tdir,))
            row["sha256"] = _sha256(z)
            if is_result:
                have = set(stored_shas) if stored_shas is not None else set(store or ())
                if stored_shas is not None and tdir.is_dir():
                    have |= {_sha256(f) for f in tdir.rglob("*") if f.is_file()}
                try:
                    with zipfile.ZipFile(z) as zf:
                        members = [m for m in zf.namelist() if m.lower().endswith(MEDIA_EXT)]
                        ok = bool(members) and all(hashlib.sha256(zf.read(m)).hexdigest() in have for m in members)
                except (OSError, zipfile.BadZipFile, RuntimeError):
                    ok = False
                if not ok:
                    row["action"] = "SKIP_NOT_STORED"
                    self._jsonl("cleanup.jsonl", row)
                    return 0
                for base, root in ((tdir, self.film_root), (jdir, self.muse)):   # every other link of the same file
                    for f in (base.rglob("*") if base.is_dir() else []):
                        try:
                            s = f.stat()
                        except OSError:
                            continue
                        if f != z and f.is_file() and s.st_ino and (s.st_dev, s.st_ino) == (stz.st_dev, stz.st_ino) \
                                and f not in links:
                            if self._junction_in(f, root):
                                row["action"] = "SKIP_JUNCTION"
                                self._jsonl("cleanup.jsonl", row)
                                return 0
                            links.append(f)
            else:
                if stz.st_nlink != 1:
                    return 0
                if store is None:
                    store = self._canonical_media_index((tdir,))
                norm_z = os.path.normcase(os.path.abspath(str(z)))
                holders = store.get(row["sha256"]) or set()
                has_distinct_canonical = any(
                    cp != norm_z and (not stz.st_ino or (cdev, cino) != (stz.st_dev, stz.st_ino))
                    for (cp, cdev, cino) in holders
                )
                if not has_distinct_canonical:
                    row["action"] = "SKIP_NOT_STORED"
                    self._jsonl("cleanup.jsonl", row)
                    return 0
        for f in links:
            try:
                os.unlink(f)
            except OSError:
                row["action"] = "SKIP_UNLINK_FAILED"
                self._jsonl("cleanup.jsonl", row)
                return 0
        row["action"] = "DELETED"
        self._jsonl("cleanup.jsonl", row)
        return stz.st_size if len(links) >= stz.st_nlink or stz.st_nlink <= 1 else 0

    # -- held: reconcile (R6) + custody (R3) --
    def _intake_argv(self, jd: str, *flags: str) -> List[str]:
        argv = [self.py, "-m", "film_pipeline.cli", "lane", "intake", "--job", jd]
        if self.cfg["jobs_db"]:
            argv += ["--jobs-db", self.cfg["jobs_db"]]
        if self.cfg["broker_db"]:
            argv += ["--broker-db", self.cfg["broker_db"]]
        if "--qc-scope" not in flags:
            argv += ["--qc-scope", "wave"]
        return argv + list(flags)

    def _lane(self, argv: List[str]) -> Tuple[int, str]:
        rc, out = self.lane_cmd(argv)
        self._jsonl("reconcile.jsonl", {"at": self.iso(), "argv": [a for a in argv[2:]], "rc": rc, "out": (out or "")[:300]})
        return rc, out

    def _send_epoch(self, jobp: Path) -> Optional[float]:
        best: Optional[float] = None
        try:
            for ln in (jobp / "timings.jsonl").read_text(encoding="utf-8").splitlines():
                r = json.loads(ln)
                if r.get("stage") == "producer.prompt_send" and r.get("status") == "OK" and r.get("end"):
                    t = datetime.strptime(str(r["end"])[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
                    best = t if best is None else max(best, t)
        except (OSError, ValueError):
            pass
        if best is None:
            for f in jobp.rglob("dispatch_receipt.json"):
                v = (_read_json(f, {}) or {}).get("submitted_epoch")
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    best = float(v) if best is None else max(best, float(v))
        return best

    def custody_clear(self, jd: str, info: Mapping[str, Any]) -> Tuple[bool, str]:
        if self._custody is not None:
            res = self._custody(jd, dict(info))
            return (bool(res[0]), str(res[1])) if isinstance(res, tuple) else (bool(res), "")
        return self._custody_default(jd, info)

    def _custody_default(self, jd: str, info: Mapping[str, Any]) -> Tuple[bool, str]:
        """Read-only. Not clear on any doubt: ledger attempt blocking, job not REGISTERED/FAILED/NOT_SENT (or AMBIGUOUS
        or INCOMPLETE with no unregistered delivered result) + broker-settled, a RESERVED reservation of the job's lease, a
        custody journal entry naming the job."""
        import sqlite3
        attempts, why = self._ledger_attempts()
        if why:
            return False, "LEDGER_UNREADABLE"
        shots, wid = set(info.get("slots") or []), info.get("wave")

        def mine(a: Mapping[str, Any]) -> bool:
            # WP LANE_STABILITY_SHIP1 S7 (D14): wave ids restart per run_id (three runs each had ap0_stills_12), so an
            # attempt belongs to this job by its batch id (= the job dir name); the wave id only for an attempt that
            # carries no batch id. An open attempt of one of the job's shots still blocks, whatever job it is in.
            bid = a.get("batch_id")
            return (bid == jd if bid else a.get("wave_id") == wid) or a["_shot"] in shots

        if any(a.get("status") in lane_ledger.BLOCKING_STATUSES and mine(a) for a in attempts):
            return False, "LEDGER_BLOCKING"
        try:
            from film_pipeline.agentic import lane_jobs, broker
            jdb = Path(self.cfg["jobs_db"] or lane_jobs.default_jobs_db())
            bdb = Path(self.cfg["broker_db"] or broker.default_db_path())
            con = sqlite3.connect(f"file:{jdb.as_posix()}?mode=ro", uri=True)
            try:
                con.execute("BEGIN")   # read the job and its children from the same snapshot
                job = con.execute("SELECT state, broker_settled, lease_key FROM jobs WHERE job_dir = ?", (jd,)).fetchone()
                if job is None or job[0] not in ("REGISTERED", "FAILED", "NOT_SENT", "AMBIGUOUS", "INCOMPLETE"):
                    return False, "JOB_NOT_SETTLED"
                if int(job[1]) != 1:
                    return False, "UNSETTLED"
                mixed_custody = job[0] in ("AMBIGUOUS", "INCOMPLETE")
                if mixed_custody:
                    key, directory = con.execute("SELECT job_key, job_dir_path FROM jobs WHERE job_dir = ?", (jd,)).fetchone()
                    kids = con.execute("SELECT slot_id, state, clip_sha256, evidence FROM children WHERE job_key = ?",
                                       (key,)).fetchall()
            finally:
                con.close()
            if mixed_custody:
                code = _unregistered_delivery(directory, kids, require_children=job[0] == "INCOMPLETE")
                if code:
                    return False, code
            con = sqlite3.connect(f"file:{bdb.as_posix()}?mode=ro", uri=True)
            try:
                held = con.execute("SELECT 1 FROM reservations WHERE lease_key = ? AND state = 'RESERVED' LIMIT 1",
                                   (job[2],)).fetchone()
            finally:
                con.close()
            if held:
                return False, "RESERVATION_OPEN"
        except Exception as exc:   # noqa: BLE001 - fail closed
            return False, f"CUSTODY_UNREADABLE:{type(exc).__name__}"
        if _journal_holds(self.D, jd, LR._pid_alive, producer=getattr(self, "ws_on", False), jobs_db=_custody_jobs_db(self)):
            return False, "CUSTODY_JOURNAL"
        return True, ""

    def custody_open(self) -> Dict[str, str]:
        """{job dir: why} of every job of this run whose custody is not clear. The one predicate behind both the pause
        gate (``pause_if_safe``) and the final audit's CUSTODY_OPEN (ship2 D61)."""
        out: Dict[str, str] = {}
        for jd, info in self.st["jobs"].items():
            ok, why = self.custody_clear(jd, info)
            if not ok:
                out[jd] = why
        return out

    def _job_state(self, jd: str) -> str:
        """The jobs-DB state of job dir ``jd``, read-only ("" = unknown)."""
        import sqlite3
        try:
            from film_pipeline.agentic import lane_jobs
            con = sqlite3.connect(f"file:{Path(self.cfg['jobs_db'] or lane_jobs.default_jobs_db()).as_posix()}?mode=ro", uri=True)
            try:
                row = con.execute("SELECT state FROM jobs WHERE job_dir = ?", (jd,)).fetchone()
            finally:
                con.close()
            return str(row[0]) if row else ""
        except Exception:   # noqa: BLE001
            return ""

    def _children_reasons(self, jd: str, sid: str) -> List[str]:
        """Read reasons for the logical shot ID, which may differ from the provider slot ID."""
        if self._job_children is not None:
            return [str(r) for _, r in self._job_children(jd)]
        import sqlite3
        try:
            from film_pipeline.agentic import lane_jobs
            con = sqlite3.connect(f"file:{Path(self.cfg['jobs_db'] or lane_jobs.default_jobs_db()).as_posix()}?mode=ro", uri=True)
            try:
                return [r[0] for r in con.execute(
                    "SELECT c.reason FROM children c JOIN jobs j ON j.job_key = c.job_key "
                    "WHERE j.job_dir = ? AND c.shot_id = ?", (jd, sid))]
            finally:
                con.close()
        except Exception:   # noqa: BLE001
            return []

    def _reconciled_aspect_failure(self, jd: str, sid: str) -> str:
        reasons = self._children_reasons(jd, sid)
        result = _read_json(self.muse / "jobs" / jd / "lane_result.json", {})
        if isinstance(result, dict):
            for key in ("children", "failed_shots"):
                reasons.extend(r.get("reason") for r in result.get(key) or [] if isinstance(r, dict)
                               and (r.get("shot_id") or r.get("slot_id")) == sid)
            if {i for i, _ in self._children_states(jd)} == {sid}:
                reasons.append(result.get("reason"))
        for reason in reasons:
            why = str(reason or "")
            low = why.lower()
            if "bad_aspect_ratio" in low or ("expected" in low and "(16:9)" in low):
                return why
            for w, h in re.findall(r"\b(\d{2,5})[x×](\d{2,5})\b", low):
                if int(h) and abs(int(w) / int(h) - ASPECT_TARGET) > ASPECT_TOL:
                    return why
        return ""

    def _request_held_eligible(self, jd: str) -> bool:
        """True iff intake's ``--reconcile-request-held`` gate accepts ``jd``: at least one AMBIGUOUS child held for a
        ``REQUEST_HELD_REASONS`` code (no take_id) and every other child either eligible or already decided by normal intake."""
        def _eligible(rows: Sequence[Sequence[Any]]) -> bool:
            def _is_held(r: Sequence[Any]) -> bool:
                return r[0] == "AMBIGUOUS" and r[1] in REQUEST_HELD_REASONS and not r[2]

            def _is_decided(r: Sequence[Any]) -> bool:
                return (((r[0], r[1]) == REQUEST_HELD_SETTLED_SIBLING and not r[2])
                        or ((r[0], r[1]) == REQUEST_HELD_REGISTERED_SIBLING and bool(r[2])))

            return any(_is_held(r) for r in rows) and all(_is_held(r) or _is_decided(r) for r in rows)

        if self._job_children is not None:
            rows = list(self._job_children(jd))
            if not rows:
                return False
            if len(rows[0]) >= 3:
                return _eligible(rows)
            reasons = [str(r[1]) for r in rows]
            return (any(r in REQUEST_HELD_REASONS for r in reasons)
                    and all(r in REQUEST_HELD_REASONS
                            or r in (REQUEST_HELD_SETTLED_SIBLING[1], REQUEST_HELD_REGISTERED_SIBLING[1])
                            for r in reasons))
        import sqlite3
        try:
            from film_pipeline.agentic import lane_jobs
            con = sqlite3.connect(f"file:{Path(self.cfg['jobs_db'] or lane_jobs.default_jobs_db()).as_posix()}?mode=ro", uri=True)
            try:
                rows = con.execute(
                    "SELECT c.state, c.reason, c.take_id FROM children c JOIN jobs j ON j.job_key = c.job_key WHERE j.job_dir = ?",
                    (jd,)).fetchall()
            finally:
                con.close()
        except Exception:   # noqa: BLE001
            return False
        return _eligible(rows)

    def reconcile_held(self) -> None:
        st, cfg = self.st, self.cfg
        by_job: Dict[str, List[str]] = {}
        for key, h in st["held"].items():
            by_job.setdefault(h["job_dir"], []).append(key)
        for jd, keys in by_job.items():
            h = st["held"][keys[0]]
            sids = [str(st["held"][k].get("sid") or k) for k in keys]
            now = self.now()
            if now < h["next_try"]:
                continue
            self._late_checked.update(k for k in keys if now - st["held"][k]["since"] >= cfg["held_max_wait_s"])
            # ship2-readiness W1: a job an official command (or the first intake) already closed in every book is
            # released at once, before any age stop or browser check
            if self.ls_on and self.custody_clear(jd, st["jobs"].get(jd) or {"slots": sids, "wave": h.get("wave")})[0]:
                self._release_held(jd, keys)
                continue
            if now - h["since"] >= cfg["held_max_wait_s"]:
                if not self.ws_on:
                    self.stop("STOP_HELD", f"{jd} still not clear after {int(now - h['since'])} s"
                              + self._chain_blocked_note(self._held_ids()), sids)
                    return
                if not h.get("long_attn"):   # WAVE_SCHEDULER_V1: these ids stay held; the rest of the film goes on
                    for k in keys:
                        st["held"][k]["long_attn"] = True
                    self.attention("HELD_LONG", sids, f"{jd} still not clear after {int(now - h['since'])} s; "
                                   "held (never resent), the rest of the run continues")
            # WP S (Codex r1 H5): a runner that died before it intook the job (its producer outlived it) leaves it ADMITTED,
            # which no --reconcile-* flag decides. Once the producer is provably gone, run the idempotent plain intake: it
            # never sends; without a lane_result the job lands AMBIGUOUS and the flags below take over.
            if self._job_state(jd) == "ADMITTED" and _producer_done(self.D, jd, LR._pid_alive, _custody_jobs_db(self)):
                self._lane(self._intake_argv(jd))
            jobp = self.muse / "jobs" / jd
            rc1, _ = self._lane([self.py, "-m", "muse_studio.pool_runner", "recover-result", str(jobp), "--discover", "--wait-s", "15", "--max-chats", "3"])
            if rc1 == 0:
                lr_doc = _read_json(jobp / "lane_result.json")
                if (
                    isinstance(lr_doc, dict)
                    and lr_doc.get("status") not in (None, "OK")
                    and "late_result" not in lr_doc
                    and "late_recovery" not in lr_doc
                    and "reclassified" not in lr_doc
                ):
                    self._lane([self.py, "-m", "muse_studio.pool_runner", "reclassify", str(jobp)])
            send = self._send_epoch(jobp)
            checked = (_read_json(jobp / "no_result_check.json", {}) or {}).get("checked_epoch")
            aged = bool(send is not None and isinstance(checked, (int, float)) and checked - send >= NO_RESULT_MIN_AGE_S)
            flag = ""
            if self._request_held_eligible(jd):
                flag = "--reconcile-request-held"
            elif rc1 == 0:
                flag = "--reconcile-late-result"
            elif rc1 == 6 or (rc1 == 3 and aged):
                flag = "--reconcile-no-result"
            if self.ls_on and flag in ("--reconcile-late-result", "--reconcile-no-result"):
                # W1: a batch proven never delivered closes at spend 0 and costs no attempt; anything else refuses
                # without writing and goes on to the flag chosen above
                # by itself the autopilot takes only a VM receipt; evidence (b) / (d) stay an operator's command
                if self._lane(self._intake_argv(jd, "--reconcile-not-delivered", "--vm-receipt-only"))[0] == 0:
                    flag = ""
            if flag:
                self._lane(self._intake_argv(jd, flag))
            info = st["jobs"].get(jd) or {"slots": sids, "wave": h.get("wave")}
            ok, why = self.custody_clear(jd, info)
            if not ok and why == "UNSETTLED":   # committed but the broker settlement is missing: the idempotent intake
                self._lane(self._intake_argv(jd))
                ok, why = self.custody_clear(jd, info)
            for k in keys:
                prev_tries = int(st["held"][k].get("tries") or 0)
                st["held"][k]["tries"] = prev_tries + 1
                st["held"][k]["next_try"] = now + cfg["reconcile_settle_s"]
                if rc1 == 3 and not aged and send is not None:
                    # Allow one fast early discovery retry at send + 300s (for quota-stopped VM result.zips), then wait until send + 2 h
                    early_gate = send + 300.0
                    if prev_tries == 0 and now < early_gate:
                        st["held"][k]["next_try"] = max(st["held"][k]["next_try"], early_gate)
                    else:
                        st["held"][k]["next_try"] = max(st["held"][k]["next_try"], send + NO_RESULT_MIN_AGE_S + 1)
            if ok:
                self._release_held(jd, keys)
        self.save()

    def _release_held(self, jd: str, keys: Sequence[str]) -> None:
        """Custody of ``jd`` is clear in every book: drop its held entries and read each result."""
        for k in keys:
            hk = self.st["held"].pop(k)
            self._consume_reconciled(jd, {**hk, "sid": str(hk.get("sid") or k)})

    def _uncounted_shots(self, jd: str) -> Dict[str, str]:
        """``{shot: child reason}`` for the shots of job ``jd`` whose every child the books closed without a render to
        count (W1 NOT_DELIVERED_PROVEN, W2 DECLARED_LOST): their attempt is given back. Read-only; any doubt = the shot
        is counted."""
        if not jd or getattr(self, "_job_children", None) is not None:
            return {}
        import sqlite3
        try:
            from film_pipeline.agentic import lane_intake, lane_jobs
            con = sqlite3.connect(f"file:{Path(self.cfg['jobs_db'] or lane_jobs.default_jobs_db()).as_posix()}?mode=ro", uri=True)
            try:
                rows = con.execute("SELECT c.shot_id, c.state, c.reason FROM children c JOIN jobs j ON j.job_key = "
                                   "c.job_key WHERE j.job_dir = ?", (jd,)).fetchall()
            finally:
                con.close()
        except Exception:   # noqa: BLE001
            return {}
        never = {("NOT_SENT", lane_intake.NOT_DELIVERED), ("FAILED_TERMINAL", lane_intake.DECLARED_LOST)}
        out: Dict[str, str] = {}
        for shot in {str(r[0]) for r in rows}:
            mine = [(str(r[1]), str(r[2])) for r in rows if str(r[0]) == shot]
            if all(m in never for m in mine):
                out[shot] = mine[0][1]
        return out

    def _undelivered(self, kind: str, ident: str, why: str) -> None:
        """Give the attempt back (it never counts toward ``max_attempts_per_shot``); an item whose sends keep ending
        without anything to count is FLAGGED instead of being sent without end."""
        it = self.st[kind][ident]
        n = it["undelivered"] = int(it.get("undelivered") or 0) + 1
        _refund(it)
        if kind == "stills":
            it["take_index"] = int(it["take_index"]) + 1   # the closed attempt keeps its take identity
        lost = why == "DECLARED_LOST"
        it["reason"] = (("DECLARED_LOST: the account was removed" if lost else "NOT_DELIVERED: nothing reached Muse")
                        + "; the attempt is given back")
        if n > UNDELIVERED_MAX:
            self.set_status(kind, ident, "FLAGGED", f"NOT_DELIVERED_REPEATED: {n} sends ended with nothing to count")

    def _report_orphan_attempts(self) -> None:
        """W1 (D39): a PENDING_SEND film-ledger attempt whose job is neither held by this run nor still in flight blocks
        its shot (STOP_HELD in build()). Name each with the command that looks at it; report only, nothing changes."""
        attempts, why = self._ledger_attempts()
        if why:
            return
        held = {str(h.get("job_dir") or "") for h in self.st["held"].values()}
        by_job: Dict[str, Set[str]] = {}
        for a in attempts:
            jd = str(a.get("batch_id") or "")
            if a.get("status") == "PENDING_SEND" and jd not in held:
                by_job.setdefault(jd, set()).add(str(a.get("_shot")))
        lines: List[str] = []
        shots: Set[str] = set()
        for jd, ids in sorted(by_job.items()):
            state = self._job_state(jd) if jd else ""
            if state == "ADMITTED" and not _producer_done(self.D, jd, LR._pid_alive, _custody_jobs_db(self)):
                continue   # still in flight
            flags = () if state == "ADMITTED" else ("--reconcile-not-delivered", "--dry-run")
            cmd = " ".join(self._intake_argv(jd, *flags)) if jd else "(attempt without a batch id: read the ledger)"
            lines.append(f"{','.join(sorted(ids))} (job {jd or '?'} {state or 'unknown'}): {cmd}")
            shots |= ids
        if lines:
            self.attention("ORPHAN_ATTEMPT", sorted(shots), "film-ledger attempts PENDING_SEND, not held by this run: "
                           + "; ".join(lines[:12]))

    def _children_states(self, jd: str) -> List[Tuple[str, str]]:
        """(shot_id, child state) of a job from the jobs DB (read-only); [] = unknown (injected reasons, no DB)."""
        if self._job_children is not None:
            return []
        import sqlite3
        try:
            from film_pipeline.agentic import lane_jobs
            con = sqlite3.connect(f"file:{Path(self.cfg['jobs_db'] or lane_jobs.default_jobs_db()).as_posix()}?mode=ro", uri=True)
            try:
                return [(str(r[0]), str(r[1])) for r in con.execute(
                    "SELECT c.shot_id, c.state FROM children c JOIN jobs j ON j.job_key = c.job_key WHERE j.job_dir = ?",
                    (jd,))]
            finally:
                con.close()
        except Exception:   # noqa: BLE001
            return []

    def _consume_reconciled(self, jd: str, h: Mapping[str, Any]) -> None:
        """F3: custody cleared. Read the reconciled result (kf-check / qc verdict) BEFORE the item may be picked again:
        a verdict settles it; no verdict with the take registered (or its state unknown) is flagged, never resent; only a
        take known NOT registered goes back to retry."""
        sid, kind = str(h.get("sid") or ""), str(h.get("kind") or "video")
        items = self.stills if kind == "stills" else self.video
        it = items.get(sid)
        if it is None or it["status"] != "PENDING" or it["pending"]:
            if it is not None:
                it.pop("reconciled_jobs", None)
            return   # settled, or a sibling wave in flight: that one decides
        jds = it.setdefault("reconciled_jobs", [])
        if jd not in jds:
            jds.append(jd)
        if sid in self._held_ids():
            return   # another job of the shot still held: the last one decides, from EVERY job's evidence (recovery H3)
        jds = list(it.pop("reconciled_jobs"))
        mine = [[s for x, s in self._children_states(j) if x == sid] for j in jds]
        # known NOT registered only when every job of the shot knows its child and none is registered
        known_unregistered = all(mine) and not any(s in REGISTERED for m in mine for s in m)
        closed = [self._uncounted_shots(j).get(sid, "") for j in jds]
        if self.ls_on and all(closed) and not (
                it.get("done_no_ev") or it.get("qc_unv_any") or (kind == "video" and it.get("reg_any"))):
            self._undelivered(kind, sid, closed[0])   # W1 / W2: no render to count; no verdict to read
            return
        outage = bool(self.ls_on and known_unregistered and not it.get("counted_fail")
                      and all(self._outage_send(j, sid, self._children_states(j)) for j in jds))   # W5
        if kind == "stills":
            res = []
            for j in jds:
                kf = _read_json(self.film_root / "takes" / "jobs" / j / "kf_check.json", None)
                res += [r for r in ((kf or {}).get("results") or []) if isinstance(r, dict)] if isinstance(kf, dict) else []
            mine = [r for r in res if (r.get("shot_id") or r.get("slot_id")) == sid]
            if self.ls_on:
                off = [self._take_aspect(r) for r in mine if r.get("path")]
                if not off:
                    takes = ((int(m.group(1)), p) for p in (self.film_root / "takes").glob(f"{sid}_v*_t*.*")
                             if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and (m := _TAKE_NO.search(p.name)))
                    _, latest = max(takes, default=(0, None))
                    if latest is not None:
                        off = [_off_aspect(latest)]
                if off and all(off) and self._aspect_redo(sid, off[-1]):
                    return
            passes = [r for r in mine if str(r.get("verdict") or "").upper() == "PASS"]
            if passes:
                self._promote(sid, passes[-1])
            elif known_unregistered:
                if self.ls_on:
                    why = next((r for j in jds if (r := self._reconciled_aspect_failure(j, sid))), "")
                    if why and self._aspect_redo(sid, why):
                        return
                if not (outage and self._outage_refund("stills", sid)):
                    self._retry_or_cap("stills", sid, "RECONCILED_NOT_REGISTERED")
            elif drift := self._drift_redraw(sid, mine):
                # take_drift_gate_v1: the redraw the drift verdict asked for survives a crash between intake and here
                self._retry_or_cap("stills", sid, drift)
            else:
                self.set_status("stills", sid, "FLAGGED", "RECONCILED_NO_VERDICT")
            return
        status, reason, lines = shot_verdict(_read_json(self.muse / "qc_audit_report.json", {}), sid)
        if it.get("done_no_ev") and status != "PASS":   # F2: another wave of the shot ran with no evidence
            self.set_status("video", sid, "FLAGGED", "DONE_WITHOUT_JOB_EVIDENCE")
        elif it.get("qc_unv_any") and status != "PASS":   # Codex final r2 H: a sibling take is registered, QC unproven
            self.set_status("video", sid, "FLAGGED", "QC_UNVERIFIED")
        elif status == "PASS" or reason not in ("MISSING", "LANE_CUSTODY_AMBIGUOUS"):
            meta = {**(self.st["wmeta"].get(str(h.get("wave") or "")) or {}), "wave": h.get("wave", "")}
            self._apply_video(sid, status, reason, lines, meta=meta, row={"job_dir": jd})
        elif known_unregistered:
            if not (outage and self._outage_refund("video", sid)):
                self._retry_or_cap("video", sid, "RECONCILED_NOT_REGISTERED")
        else:
            self.set_status("video", sid, "FLAGGED", "RECONCILED_NO_VERDICT")

    # -- quota / probes --
    def _stale_probe(self) -> None:
        if self._probe_age is None:
            return
        after = float(self.base.get("reprobe_after_s", 18000))
        stale: List[Tuple[str, float]] = []
        for acct in self.base["accounts"]:
            try:
                age = self._probe_age(acct)
            except Exception:   # noqa: BLE001 - unknown age: the runner's own refusal path handles a stale probe
                age = None
            if age is not None and age >= after:
                if age == math.inf:   # W4: never probed. One login attempt per account per re-login interval
                    tried = self.st.setdefault("never_probed_tried", {})
                    if self.now() - float(tried.get(acct, -NEVER_PROBED_RETRY_S)) < NEVER_PROBED_RETRY_S:
                        continue
                    tried[acct] = self.now()
                    self.save()
                if not _pacing_reprobe_on(self.base):
                    res = self._do_reprobe(acct, _probe_why(age))
                    if res == "halt":
                        self.stop("STOP_HALTED", f"re-probe login of {acct} was blocked")
                else:
                    stale.append((acct, age))
        if stale:   # WP SO4c: AFP_PACING_REPROBE_V1 on: every stale account at once, same verdicts as the serial loop
            self._reprobe_stale_parallel(stale)

    def _reprobe_stale_parallel(self, stale: Sequence[Tuple[str, float]]) -> None:
        """Re-probe the stale accounts at once. Strict like ``LaneRunner.reprobe_many``: a failed login is ``retire:``
        (never ``ok``; the probe is not recorded) and the account is kept out of this round's plan (``_probe_excluded``,
        rebuilt on every call, so a recovered account is tried again); a ``halt`` - or a machine-wide halt seen before an
        account starts (``skipped:halt``) - stops the autopilot before any wave is sent. Accounts the lane refused as not
        ACTIVE are not logged in again."""
        bad = set(self.st.get("inactive_accounts") or [])
        accts = [a for a, _ in stale if a not in bad]
        self._probe_excluded = set()
        if not accts:
            return
        why = _probe_why(max(s for a, s in stale if a in accts))
        if self._reprobe is not None:   # an injected re-prober (tests, a custom driver): same fan-out, same halt rules
            res = LR.reprobe_accounts_parallel(lambda a: str(self._reprobe(a, why) or ""), accts,   # type: ignore[misc]
                                               stop_event=threading.Event(), max_workers=len(accts),
                                               halt_check=_machine_halted)
        else:
            logs = self.D / "reprobe"
            logs.mkdir(parents=True, exist_ok=True)
            plan = LR.load_plan({**self.base, "logs_dir": str(logs), "reprobe_parallel": True,
                                 "waves": [{"wave_id": "reprobe", "kind": "video", "ids": ["x"]}]})
            res = LR.LaneRunner(plan).reprobe_many(accts, why)
        self._probe_excluded = {a for a, r in res.items() if str(r).startswith("retire:")}
        challenged = [a for a in accts if res.get(a) == "halt"]
        if challenged:
            self.stop("STOP_HALTED", f"re-probe login of {challenged[0]} was blocked")
        elif any(res.get(a) == "skipped:halt" for a in accts):
            self.stop("STOP_HALTED", "a machine-wide halt stands; no re-probe login was started")

    def _do_reprobe(self, acct: str, why: str) -> str:
        if self._reprobe is not None:
            return str(self._reprobe(acct, why) or "")
        logs = self.D / "reprobe"
        logs.mkdir(parents=True, exist_ok=True)
        plan = LR.load_plan({**self.base, "logs_dir": str(logs),
                             "waves": [{"wave_id": "reprobe", "kind": "video", "ids": ["x"]}]})
        return str(LR.LaneRunner(plan)._reprobe(acct, why))

    # -- after a round --
    def after_round(self, cur: Dict[str, Any], summary: Mapping[str, Any], rc: int) -> None:
        st = self.st
        sr = str(summary.get("stop_reason") or "")   # R8: read before anything else
        rows = summary.get("waves") or {}
        plan_ids = [w["wave_id"] for w in list(cur["initial"]) + list(st["fed_waves"])]
        sent = 0
        for wid in plan_ids:
            row = rows.get(wid) or {"state": "NOT_RUN", "reason": "never reached the runner"}
            if row.get("job_dir") or row.get("state") == "DONE":   # F2: a DONE wave was sent, evidence or not
                kids = row.get("children") or []
                if row.get("lane_refused") == LANE_REFUSED:   # WP S (i): refused before any send: not a send
                    kids = [c for c in kids if not (len(c) > 1 and c[1] == "NOT_SENT")]
                    sent += len(kids)
                else:
                    sent += len(kids) or len((st["wmeta"].get(wid) or {}).get("ids") or [])
            self.process_wave(wid, row, False)
        st["sends"] = max(cur["sends_before"], st["sends"] - cur["budgeted"] + sent)
        accounts = summary.get("accounts") or {}
        for acct, a in accounts.items():   # WP S (i): Muse does not hold it ACTIVE: later rounds do not plan onto it
            if a.get("retired_kind") == "ACCOUNT_STATE" and "ACCOUNT_NOT_ACTIVE" in str(a.get("retired"))                     and acct not in st.setdefault("inactive_accounts", []):
                st["inactive_accounts"].append(acct)
                self.attention("ACCOUNT_NOT_ACTIVE", [], f"{acct} is not ACTIVE in Muse; later rounds route around it")
        live = any(any(c[1] in REGISTERED for c in (rows.get(w, {}).get("children") or []) if len(c) > 1) for w in plan_ids)
        summ = self._round_summary(cur, rows, plan_ids, sent, sr, rc)
        _write_json(self.D / f"round_{cur['round']}" / "summary.json", summ)
        self._jsonl("autopilot_summary.jsonl", {k: summ[k] for k in ("round", "kind", "n", "sent", "pass", "reject", "flagged", "stop")})
        st["current"], st["fed_waves"] = None, []
        st["round"] += 1
        if live:
            st["reprobe_retry"] = 0
            st["disk"].update(waited_s=0)
        self._map_stop(sr, accounts, live)
        self.save()
        self._kick_assemble_prewarm()

    def _round_summary(self, cur: Mapping[str, Any], rows: Mapping[str, Any], plan_ids: Sequence[str], sent: int,
                       sr: str, rc: int) -> Dict[str, Any]:
        st = self.st
        ids = [i for w in plan_ids for i in (st["wmeta"].get(w) or {}).get("ids", [])]
        kinds = [st["wmeta"][w]["kind"] for w in plan_ids if w in st["wmeta"]]
        items = {**{i: self.stills[i] for i in self.stills}, **{i: self.video[i] for i in self.video}}
        picked = [i for i in dict.fromkeys(ids) if i in items]
        report = _read_json(self.muse / "qc_audit_report.json", {}) or {}
        passed = report.get("passed_clips") if isinstance(report.get("passed_clips"), Mapping) else {}
        v2 = [i for w in plan_ids if w in st["wmeta"] for i in st["wmeta"][w]["ids"] if _item_take(st["wmeta"][w], i) >= 2]
        m = st["metrics"]
        return {"round": cur["round"], "kind": "+".join(sorted(set(kinds))) or "-", "n": len(ids), "sent": sent,
                "waves": {w: {"state": (rows.get(w) or {}).get("state"), "job_dir": (rows.get(w) or {}).get("job_dir"),
                              "wall_s": (rows.get(w) or {}).get("wall_s")} for w in plan_ids},
                "registered": sum(1 for w in plan_ids for c in (rows.get(w, {}).get("children") or []) if len(c) > 1 and c[1] in REGISTERED),
                "pass": [i for i in picked if items[i]["status"] == "PASS"],
                "reject": [{"id": i, "code": items[i].get("last_defect", ""), "action": (items[i].get("route") or {}).get("action", "")}
                           for i in picked if i in self.video and items[i].get("route")],
                "flagged": [i for i in picked if items[i]["status"] in ("FLAGGED", "CAPPED")],
                "promoted": [i for i in picked if i in self.stills and items[i]["status"] == "PASS"],
                "variant_slots": len(v2), "variant_pass": self._twin_wins(plan_ids, v2, passed),
                "still_to_video_s": {"p50": _pctl(m["still_to_video_s"], 0.5), "p90": _pctl(m["still_to_video_s"], 0.9)},
                "runner_stop": sr, "runner_exit": rc, "stop": st["stop"]}

    def _twin_wins(self, plan_ids: Sequence[str], v2: Sequence[str],
                   passed: Optional[Mapping[str, Any]] = None) -> List[str]:
        """Shots of this round that passed on a take >= 2 (WP SO5 fix: the QC report's ``passed_clips`` names the
        canonical ``verified_clips/<shot>.mp4``, never the take). The canonical clip is compared, by sha256, with the
        verified clip each of the shot's waves left in its job dir; a match in a wave where the shot's logical take is
        >= 2 is a twin win. Read only; no clip, job dir or match = not counted."""
        st = self.st
        by_wave: Dict[str, List[str]] = {}
        for jd, row in (st.get("jobs") or {}).items():
            if isinstance(row, Mapping) and row.get("wave") in plan_ids:
                by_wave.setdefault(str(row["wave"]), []).append(str(jd))
        out: List[str] = []
        for sid in dict.fromkeys(v2):
            canon = Path(str((passed or {}).get(sid) or ""))   # QC's passed clip first, then the canonical copy
            if not (str(canon) and canon.is_file()):
                canon = self.muse / "verified_clips" / f"{sid}.mp4"
            if self.video.get(sid, {}).get("status") != "PASS" or not canon.is_file():
                continue
            want = _sha256(canon)
            for wid in plan_ids:
                meta = st["wmeta"].get(wid) or {}
                if meta.get("kind") != "video" or sid not in meta.get("ids", ()) or _item_take(meta, sid) < 2:
                    continue
                clips = [c for jd in by_wave.get(wid, ()) for c in (self.muse / "jobs" / jd).glob(
                    "BATCHES_V2/*/verified_clips/*.mp4")]   # intake may keep a slot name (shot_01.mp4): match by sha
                if want and any(_sha256(c) == want for c in clips):
                    out.append(sid)
                    break
        return out

    def _map_stop(self, sr: str, accounts: Mapping[str, Any], live: bool) -> None:
        st, cfg = self.st, self.cfg
        if st["stop"]:
            return
        low = sr.lower()
        if sr.startswith(LR.RUNTIME_FAULT):   # W6 (D23): one stop for the run; its unsent waves are refunded above
            self.stop("STOP_RUNTIME", sr)
        elif "halt" in low:
            self.stop("STOP_HALTED", sr)
        elif "quota" in low or (accounts and all(a.get("quota_out") for a in accounts.values())):
            q = st["quota"]
            q["wait_s"] += cfg["quota_probe_s"]
            if q["wait_s"] > cfg["max_quota_wait_s"]:
                self.stop("STOP_QUOTA", f"quota stayed out for {q['wait_s']} s")
                return
            if not q["attn"]:
                q["attn"] = True
                self.attention("QUOTA_WAIT", [], "every account is out of quota; probing every "
                               f"{cfg['quota_probe_s']} s")
            q["waits"] += 1
            q["probe"] = True
            self.sleep(cfg["quota_probe_s"])
        elif sr.startswith("AUTOPILOT_BUDGET"):
            self.stop("STOP_BUDGET", sr)
        elif sr.startswith("AUTOPILOT_BREAKER_OPEN") or sr.startswith("AUTOPILOT_DISK_PAUSE"):
            pass
        elif sr.startswith("LOW_DISK"):
            d = st["disk"]
            if d["waited_s"] >= cfg["max_disk_wait_s"]:
                self.stop("STOP_DISK", sr)
            else:
                d["waited_s"] += 600
                self.sleep(600)
        elif sr.startswith("AUTOPILOT_STOP"):
            pass
        elif sr:
            self.stop("STOP_RUNNER", sr)
        elif accounts and all(a.get("retired") and a.get("retired_kind") in ("REPROBE_FAILED", "WAITS")
                              for a in accounts.values()):
            if st["reprobe_retry"] >= 1:
                self.stop("STOP_REPROBE", "every account stayed retired after a re-probe and one retry round")
            else:
                st["reprobe_retry"] += 1
                for acct in accounts:
                    if self._do_reprobe(acct, "every account retired for a stale or failed probe") == "halt":
                        self.stop("STOP_HALTED", f"re-probe login of {acct} was blocked")
                        return
        b = st["breaker"]
        if b["open"] and b["probes"] >= cfg["max_probes"] and not st["stop"]:
            self.stop("STOP_OUTAGE", f"Muse produced nothing for {b['dead']} waves and {b['probes']} probes")

    # -- the round loop --
    def start_round(self, waves: List[Dict[str, Any]], kind: str) -> None:
        st, rnd = self.st, self.st["round"]
        rdir = self.D / f"round_{rnd}"
        st["fed_waves"] = []
        st["current"] = {"round": rnd, "kind": kind, "plan": str(rdir / "plan.json"), "budgeted": st.pop("_cost", 0),
                         "sends_before": st["sends"] - st.get("_cost_last", 0), "initial": waves}
        st["current"]["sends_before"] = st["current"]["sends_before"]
        self._write_plan(st["current"])
        self.save()

    def run_current(self) -> None:
        st = self.st
        cur = st["current"]
        plan_path = Path(cur["plan"])
        self._write_plan(cur)   # F1: the plan always matches the committed state (initial + fed waves)
        if self.cfg["streaming"]:
            rs = _read_json(plan_path.parent / "runner_state.json", {}) or {}
            for w in [x["wave_id"] for x in list(cur["initial"]) + list(st["fed_waves"])]:   # R1 replay
                row = (rs.get("waves") or {}).get(w)
                if row and row.get("state") in ("DONE", "FAILED") and w not in st["processed"]:
                    self.on_row(w, row)
        if not self._resume_recheck(cur, plan_path.parent):
            return
        if not (cur["initial"] or st["fed_waves"]):   # every wave was withdrawn (an empty plan is not runnable)
            self.after_round(cur, {"waves": {}}, 0)
            return
        if self.cfg["streaming"]:
            out = (self.run_round(plan_path, feed=self.feed, pull=self.on_pull) if self.pull_mode
                   else self.run_round(plan_path, feed=self.feed))
        else:
            out = self.run_round(plan_path)
        summary, rc = out if isinstance(out, tuple) else (out, 0)
        self.after_round(cur, summary, rc)

    def final_audit(self) -> bool:
        """The full qc-audit; True when shots regressed and another round should run."""
        st = self.st
        pass_shots = [s for s, it in self.video.items() if it["status"] == "PASS"]
        # WAVE_SCHEDULER_V1 (Codex r2 H): the rounds run no full QC, so a run that sent video gets its one full audit
        # even with no PASS shot to re-check (its verdicts only refresh the report; nothing is resent from here)
        sent = getattr(self, "ws_on", False) and any(it.get("sent_any") for it in self.video.values())
        if not pass_shots and not sent:
            st["final_audit"] = {"rc": None, "scoped": False, "pass_count": 0, "regressed": []}
            return False
        rc, _ = self._muse([self.py, "-m", "muse_studio.cli", "qc-audit", str(self.muse), "--no-ui-sync",
                            "--lock-wait-s", "90"])
        if self.run_fault:   # W6: the report is not this run's; no verdict is taken from it
            self._faulted()
            return False
        self._audited = True
        report = _read_json(self.muse / "qc_audit_report.json", {}) or {}
        scoped = "audit_scope" in report
        regressed = [s for s in pass_shots if shot_verdict(report, s)[0] != "PASS"] if not scoped else []
        # take_drift_gate_v1 group 15: a PASS the gate could not judge is not kept silently here either
        unchecked = [s for s in pass_shots if s not in regressed and not scoped and take_drift_unchecked(report, s)]
        st["final_audit"] = {"rc": rc, "scoped": scoped, "pass_count": len(pass_shots) - len(regressed) - len(unchecked),
                             "regressed": regressed}
        for s in unchecked:
            self.video[s].update(reason="TAKE_DRIFT_UNCHECKED", rejected=False)
            self.set_status("video", s, "FLAGGED", "TAKE_DRIFT_UNCHECKED")
        again = False
        for s in regressed:
            it = self.video[s]
            if it.get("done_no_ev"):   # F2: a resend could double a take whose result is still unknown
                self.set_status("video", s, "FLAGGED", "DONE_WITHOUT_JOB_EVIDENCE")
            elif shot_verdict(report, s)[1] == "IDENTITY_INCONCLUSIVE":
                # SO3: a face the gate cannot measure is no reason to pay for another take: held for a signed verdict
                it.update(reason="IDENTITY_INCONCLUSIVE", rejected=False)
                self.set_status("video", s, "FLAGGED", "IDENTITY_INCONCLUSIVE")
            elif st["final_loops"] < 1 and self._rounds_used() < self.cfg["max_rounds"] and it["attempts"] < self.max_attempts:
                it.update(status="PENDING", reason="FINAL_AUDIT_REJECT", rejected=True)
                _status, reason, lines = shot_verdict(report, s)
                drift = take_drift_codes(lines) if reason == "QC_REJECT" else []
                if drift:   # the re-send carries the correction (or the shot is split / restaged), never an unchanged prompt
                    self._route_take_drift(s, lines, drift)
                again = again or it["status"] in ("PENDING", "RESTAGE_WAIT")
            else:
                self.set_status("video", s, "FLAGGED", "FINAL_AUDIT_REJECT")
        if again:
            st["final_loops"] += 1
        return again

    def _unbound_at_start(self) -> List[str]:
        """AP1: PENDING shots whose manifest first frame can never bind to one of their `needs` stills (neither the
        design target path, which may not exist yet, nor an already bound file). Such a shot would only be FLAGGED
        FIRST_FRAME_NOT_BOUND after its still was paid for, so the run stops before any send instead."""
        out: List[str] = []
        for sid, it in self.video.items():
            need = self.cfg["needs"].get(sid, [])
            if it["status"] != "PENDING" or not need or self._bound(sid, need):
                continue
            ff = str(self.manifest_shot(sid).get("first_frame_path") or "")
            p = (Path(ff) if Path(ff).is_absolute() else self.muse / ff) if ff else None
            tgts = [t for t in (self.design_target(n) for n in need) if t is not None]
            if p is None or not any(os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(t))
                                    for t in tgts):
                out.append(sid)
        self._manifest = None   # later checks read the manifest as it is then, as before
        return out

    def _rounds_used(self) -> int:
        """Rounds started by THIS run (max_rounds is per run, not across resumes: AP1 redo had to raise it 10 -> 16).
        A round in flight at resume was started by the earlier run and is not counted again."""
        return self.st["round"] - int(getattr(self, "_round_start", 0))   # not run(): every round counts (as before)

    def pause_if_safe(self) -> bool:
        path = self.D / "autopilot_pause.json"
        request = _read_json(path)
        if not isinstance(request, dict) or self.st["current"] or self.st["held"] or self._inflight():
            return False
        if self.custody_open():
            return False
        self.stop("STOP_PAUSED", f"pause requested: {request.get('why') or 'operator request'}")
        path.unlink(missing_ok=True)
        return True

    def _recover_orphans(self) -> None:
        """WP LANE_STABILITY_SHIP1 S8: a state saved by a build whose round never started (killed between the two saves,
        before S8 made them one commit) has pending waves that no round names, so pick() skips the item for good. With
        no round in flight, such a wave never reached the runner unless the ledger says so: matched by take identity
        (shot id + take index, video also shot version), never by wave id (wave ids repeat across run ids, D14). No
        attempt -> the wave is dropped and its attempt refunded; an attempt (or an unreadable ledger) -> FLAGGED, never
        resent."""
        st = self.st
        orphans = [(kind, i, wid) for kind in ("stills", "video") for i, it in st[kind].items()
                   for wid in list(it.get("pending") or [])]
        if not orphans:
            return
        attempts, why = self._ledger_attempts()
        refunded = 0
        for kind, i, wid in orphans:
            it, meta = st[kind][i], st["wmeta"].get(wid) or {}
            take = _item_take(meta, i)
            # Codex r2 #7: match the ledger by the physical --take-index: a stills wave's meta says take 1 (its index is
            # the chunk's max take_index); a mixed video wave (SO5b) keeps the logical take in "takes", the physical in
            # "take". The refund below still follows the logical take.
            phys = int(meta.get("take") or 1) if kind == "video" else take
            if kind == "stills":
                phys = max([int(st["stills"][x].get("take_index") or 1) for x in meta.get("ids") or [i]
                            if x in st["stills"]] or [take])
            sent = bool(why) or any(
                a.get("_shot") == i and int(a.get("take_index") or 0) == phys
                and (kind == "stills" or int(a.get("_version") or 0) == int(meta.get("shot_version") or 0))
                for a in attempts)
            it["pending"].remove(wid)
            if sent:
                self.set_status(kind, i, "FLAGGED", "ORPHAN_WAVE_LEDGER_UNREADABLE" if why else "ORPHAN_WAVE_SENT")
                continue
            if take == 1:
                _refund(it)
            it["reason"] = f"NOT_SENT: orphan wave {wid} (no round started it)"[:200]
            refunded += 1
        if refunded and refunded == len(orphans):
            st["sends"] = max(0, st["sends"] - int(st.pop("_cost", 0) or 0))
        self.attention("ORPHAN_WAVES", sorted({i for _k, i, _w in orphans}),
                       f"{len(orphans)} pending wave(s) with no round in flight: {refunded} refunded (no ledger "
                       "attempt), the rest FLAGGED")
        self.save()

    def run(self) -> None:
        st, cfg = self.st, self.cfg
        if st["stop"] == "STOP_PAUSED":
            st["stop_reason"] = ""
        st["stop"] = ""
        b = st["breaker"]
        if self.ls_on and b["open"] and b["probes"] >= cfg["max_probes"]:
            # ship2-readiness W5 (D20): a resume after STOP_OUTAGE gets a new probe budget; the breaker stays open, so
            # the next send is one probe wave and everything else waits for its verdict
            b.update(probes=0, attn=False, opened_at=self.now())
            self.save()
        if not st["current"]:
            self._recover_orphans()
        self._round_start = st["round"] + (1 if st["current"] else 0)
        why = _runtime_mismatch(self.py)
        if why:   # before any child CLI (re-intake, promote, qc-audit) runs on the wrong interpreter
            self.stop("STOP_RUNTIME_MISMATCH", why)
            return
        why = _runtime_missing(self.py, {**os.environ, **(self.base.get("env") or {}),
                                         **(self.base.get("producer_env") or {})})
        if why:   # ship2-readiness W6 (D23)
            self.stop("STOP_RUNTIME", why)
            return
        bind_checked = False
        while True:
            if st["current"]:
                self.run_current()
                if st["stop"]:
                    return
                continue
            if self.pause_if_safe():
                return
            if not bind_checked:
                # after any in-flight round of a resume is re-intaken, before the first new wave is planned
                bind_checked = True
                self._report_orphan_attempts()
                unbound = self._unbound_at_start()
                if unbound:
                    self.stop("STOP_FIRST_FRAME_UNBOUND",
                              f"{len(unbound)} shot(s) have a manifest first_frame_path that is not their needs' "
                              "design target: write assets/keyframes/keyframes_index.json {shot: design target} and "
                              f"compile again before any send ({', '.join(unbound[:8])})", unbound)
                    return
            self._reeval_restage()
            self._settle_owed_promotes()
            self.reconcile_held()
            if self._faulted() or st["stop"]:
                return
            if self.pause_if_safe():
                return
            gate = self._disk_gate()
            if gate == "stop":
                return
            if gate == "wait":
                continue
            if self.ls_on and st["breaker"]["open"] and \
                    not any(it["status"] == "PENDING" for it in st["stills"].values()):
                st["breaker"] = _new_breaker()   # W5: no still is left to probe it; it must not slow the video down
                self.save()
            if isinstance(_read_json(self.D / "autopilot_pause.json"), dict):
                # Dev Package #46: once pause is requested, never pick/start new rounds while waiting
                # for held jobs or open custody to reconcile — drain held cleanly and then STOP_PAUSED.
                s, v = [], []
                if not st["held"]:
                    self.sleep(cfg["reconcile_settle_s"])
                    continue
            else:
                probing = st["breaker"]["open"] or st["quota"]["probe"]
                s, v = self.pick(single=probing, both=cfg["streaming"])
            if self._faulted():
                return
            if not (s or v):
                if st["held"]:
                    if self.ws_on:   # WAVE_SCHEDULER_V1: the stop deferred by reconcile_held, now that nothing else can go
                        old = [(k, h) for k, h in st["held"].items()
                               if self.now() - h["since"] >= cfg["held_max_wait_s"]]
                        unlooked = {h["job_dir"] for k, h in old if k not in self._late_checked}
                        if unlooked:   # never stop on hold age alone: it may have cleared since the last check
                            for h in st["held"].values():
                                if h["job_dir"] in unlooked:
                                    h["next_try"] = self.now()
                            continue
                        late = sorted({str(h.get("sid") or k) for k, h in old})
                        if late:
                            self.stop("STOP_HELD", f"held past held_max_wait_s and nothing else to send"
                                      f"{self._chain_blocked_note(self._held_ids())}: {','.join(late)}", late)
                            return
                    self.sleep(cfg["reconcile_settle_s"])
                    continue
                if self.ls_on and not self.judge_on and not self._inflight():
                    scenes = self._scene_kf_ids()
                    flagged_design = sorted(i for i in self.stills if i not in scenes and self._design_needs_review(i))
                    if flagged_design and any(self.stills[i]["status"] == "PENDING" for i in scenes):
                        self.stop("STOP_DESIGN_REVIEW", "design stills await agent review (--approve / --reject): "
                                  + ",".join(flagged_design), flagged_design)
                        return
                if self.final_audit():
                    continue
                if self._faulted():
                    return
                left = self._video_outage_left()
                if left:   # S6: stills are done; video waits for the provider, never a resend loop in this process
                    b = st["vbreaker"]
                    self.stop("STOP_OUTAGE_VIDEO", f"video breaker open ({b['cls']}): {len(left)} shot(s) wait; "
                              f"one probe on a resume after {int(b['next_probe_at'])}", left)
                    return
                if self.judge_on:
                    self._judge_takes()   # WP SO2: FLAGGED / INCONCLUSIVE takes, after the one full audit
                    self._faulted()       # W6: a judge that cannot run is STOP_RUNTIME, not ITEMS_FLAGGED
                return
            if self._rounds_used() >= cfg["max_rounds"]:
                self.stop("STOP_ROUNDS", f"max_rounds {cfg['max_rounds']} used by this run "
                          f"(rounds {self._round_start}-{st['round'] - 1})")
                return
            if st["breaker"]["open"]:
                b = st["breaker"]
                if not b["attn"] and self.now() - b["opened_at"] >= 3600:
                    b["attn"] = True
                    self.attention("OUTAGE", [], "Muse has produced nothing for over an hour; probing")
                self.sleep(min(cfg["probe_interval_s"] * 2 ** b["probes"], cfg["probe_interval_max_s"]))
            self._stale_probe()
            if st["stop"]:
                return
            before = st["sends"]
            # WP LANE_STABILITY_SHIP1 S8 (Codex r1 #8): the build's pending / attempts / sends and start_round's
            # ``current`` are one state commit; a kill in between used to leave pending waves no round would replay
            self._defer += 1
            try:
                waves, rstop = self.build(s, v, trim=cfg["streaming"], probe=probing,
                                          free=self.free_count(self._plan_accounts()) if self.pull_mode else None)
            finally:
                self._defer -= 1
            if st["stop"]:
                self.save()
                return
            if self.spec_on and waves and not rstop:   # SPEC_TAKES_V1: accounts this round start leaves idle
                self._defer += 1   # F1: the spares are committed by start_round's save, with current + their waves
                try:
                    spares = self._spares(self._leasable(self._plan_accounts()) - len(waves))
                finally:
                    self._defer -= 1
                waves = waves + spares
            if not waves:
                self.save()
                continue
            st["_cost"] = st["sends"] - before
            self.start_round(waves, "+".join(k for k, ids in (("stills", s), ("video", v)) if ids))
            st["current"]["sends_before"] = before
            self.run_current()
            if st["stop"]:
                return


# ---- entry point ---------------------------------------------------------------------------------------------------
def _new_breaker() -> Dict[str, Any]:
    return {"dead": 0, "open": False, "probes": 0, "next_probe_at": 0, "opened_at": 0, "attn": False}


def _new_state(run_id: str, cfg: Mapping[str, Any]) -> Dict[str, Any]:
    still = lambda: {"status": "PENDING", "attempts": 0, "take_index": 1, "redo": False, "correction": "", "reason": "",
                     "promoted": "", "waves": [], "pending": [], "moved_from": "", "moved_to": "", "moved_take": 0}
    video = lambda: {"status": "PENDING", "attempts": 0, "shot_version": 0, "last_defect": "", "route": {}, "reason": "",
                     "waves": [], "pending": [], "rejected": False, "sent_any": False, "reg_any": False}
    return {"schema": SCHEMA, "run_id": run_id, "round": 0, "sends": 0, "stop": "", "stop_reason": "", "current": None,
            "stills": {i: still() for i in cfg["stills"]}, "video": {s: video() for s in cfg["video"]},
            "processed": [], "fed_waves": [], "wmeta": {}, "seq": {},
            "breaker": _new_breaker(),
            "quota": {"waits": 0, "wait_s": 0, "probe": False, "attn": False},
            "held": {}, "jobs": {}, "disk": {"waited_s": 0, "attn": False}, "reprobe_retry": 0, "final_audit": None,
            "final_loops": 0, "variants_sent_today": {"day": "", "n": 0}, "state_rev": STATE_REV,
            "metrics": {"done_at": {}, "queued_at": {}, "still_pass_at": {}, "still_to_video_s": [], "variant_slots": 0}}


def _default_probe_age(db: Optional[str]) -> Callable[[str], Optional[float]]:
    def age(acct: str) -> Optional[float]:
        import sqlite3
        from film_pipeline.agentic import broker
        con = sqlite3.connect(f"file:{Path(db or broker.default_db_path()).as_posix()}?mode=ro", uri=True)
        try:
            row = con.execute("SELECT probed_at, quota_mode FROM accounts WHERE account_id = ?", (acct,)).fetchone()
        finally:
            con.close()
        if not row:
            return None
        if row[0] is None:   # W4 (D19): a probed account never probed is as stale as it gets
            return math.inf if row[1] == "probed" else None
        return max(0.0, time.time() - float(row[0]))
    return age


def _probe_why(age: float) -> str:
    return "the account was never probed" if age == math.inf else f"probe is {int(age)} s old"


def _machine_halted() -> bool:
    """True while a machine-wide halt (CAPTCHA / unusual activity / owner stop) stands: no login may start."""
    try:
        from film_pipeline.production.halt import stop_signals
        return bool(stop_signals()[0])
    except Exception:   # noqa: BLE001 - unknown is not a halt (the broker still refuses every lease under a halt)
        return False


def _pacing_reprobe_on(base: Optional[Mapping[str, Any]] = None) -> bool:
    """Same resolution as ``LR.load_plan``: the plan's explicit ``reprobe_parallel``, else the process env overlaid by the
    plan's ``env`` (default ON; ``AFP_PACING_REPROBE_V1=0`` is the off switch)."""
    from film_pipeline.agentic import send_pacing
    base = base or {}
    return send_pacing.reprobe_parallel(base.get("reprobe_parallel"), base.get("env"))


def _pacing_cooldown_on() -> bool:
    from film_pipeline.agentic import send_pacing
    return send_pacing.cooldown_enabled()


def _default_free_check(db: Optional[str]) -> Callable[[List[str]], List[str]]:
    """Item 5a: the accounts the broker would lease a muse request on now: read-only ``Broker.availability`` (no lease,
    no write), looked at one cooldown ahead (an account that just released is idle, not refused)."""
    def scan(accts: List[str], strict: bool) -> List[str]:
        from film_pipeline.agentic.broker_api import _broker
        b = _broker(db)
        glob_cd = float(getattr(b, "cooldown_s", 0.0) or 0.0)
        ahead = time.time() + glob_cd + 1.0
        scoped = _pacing_cooldown_on()   # WP SO4c: look one SCOPED cooldown ahead per account (flag off: the global one)
        out = []
        for a in accts:
            try:
                if scoped:
                    ahead = time.time() + float(b.cooldown_for("muse", a)) + 1.0
                ok, _ = b.availability(account_id=a, provider="muse", unit="muse_requests", cost_credits=1.0, now=ahead)
            except Exception:   # noqa: BLE001 - unknown counts as free (packing); strict (SPEC_TAKES_V1 spares): not free
                ok = not strict
            if ok:
                out.append(a)
        return out

    def check(accts: List[str]) -> List[str]:
        return scan(accts, False)

    check.strict = lambda accts: scan(accts, True)   # type: ignore[attr-defined]
    return check


_TAKE_NO = re.compile(r"_t(\d+)\.[A-Za-z0-9]+$")


AGENT_SIGNED = "agent:tech-lead (delegated by Owner, OWNER_POLICY.md; self-review)"


def _lock_info(lock: Path) -> Dict[str, Any]:
    """The holder's note in ``autopilot.lock`` (information only: the OS lock decides). Byte 0 is the locked byte, so
    the note is read from byte 1, which Windows lets other processes read while the lock is held."""
    try:
        with open(lock, "rb") as fh:
            fh.seek(1)
            doc = json.loads(fh.read().decode("utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def _take_lock(lock: Path, body: Mapping[str, Any], *, probe: bool = False
               ) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
    """Take the OS lock on ``autopilot.lock`` for the autopilot and for a stopped-run editor alike: (fd, None) when
    taken, else (None, AUTOPILOT_RUNNING refusal). The fd is held for the writer's whole life and released by
    ``_drop_lock``; the OS frees it when the process dies, so no stale lock exists and the file is never deleted
    (Codex AP1 fixes-6 H2: the pid/age/snapshot judgement had a check-then-unlink race). Windows: ``msvcrt.locking``
    on byte 0; posix: ``flock``. The pid/run note written after byte 0 is information only."""
    if not probe:
        lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock), os.O_RDWR | (0 if probe else os.O_CREAT) | getattr(os, "O_BINARY", 0), 0o644)
    except FileNotFoundError:
        if probe:
            return None, None
        raise
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        info = _lock_info(lock)
        return None, {"ok": False, "code": "AUTOPILOT_RUNNING", "pid": info.get("pid"), "run_id": info.get("run_id"),
                      "reason": "autopilot.lock is held by another process"}
    legacy = _legacy_holder(fd)
    if legacy is not None:   # an older runtime's O_EXCL lock: no OS lock, so its owner is judged here, fail-closed
        _unlock(fd)
        os.close(fd)
        return None, legacy
    if probe:
        return fd, None
    try:   # the note is information only: a failed write leaves the lock held and valid
        data = b"\n" + json.dumps(dict(body)).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, data)
        os.ftruncate(fd, len(data))
    except OSError:
        pass
    return fd, None


def _legacy_holder(fd: int) -> Optional[Dict[str, Any]]:
    """Read the whole lock file through the held ``fd`` before it is overwritten: None when it may be taken (empty, or
    a note of this format: ``\n`` + JSON), else an AUTOPILOT_RUNNING refusal. A file starting with ``{`` is the
    pre-OS-lock format (O_EXCL + pid JSON at byte 0, unlinked at exit, no OS lock held), so the OS lock alone does not
    prove its writer gone: it is taken over only when it parses with a pid that is not alive; an unparseable, pid-less
    or live one is refused, as is any other content. Codex AP1 fix6c High (rt -23 -> new runtime transition)."""
    chunks: List[bytes] = []
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
    except OSError as exc:
        return {"ok": False, "code": "AUTOPILOT_RUNNING", "pid": None, "run_id": None,
                "reason": f"autopilot.lock could not be read: {type(exc).__name__}"}
    data = b"".join(chunks)
    if not data or data[:1] == b"\n":
        return None
    doc: Any = None
    if data[:1] == b"{":
        try:
            doc = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            doc = None
    pid = doc.get("pid") if isinstance(doc, dict) else None
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and not LR._pid_alive(pid):
        return None
    alive = isinstance(pid, int) and not isinstance(pid, bool)
    return {"ok": False, "code": "AUTOPILOT_RUNNING", "pid": pid if alive else None,
            "run_id": doc.get("run_id") if isinstance(doc, dict) else None,
            "reason": ("autopilot.lock is held by a live older-runtime autopilot" if alive else
                       "autopilot.lock has unreadable or pid-less content (an older runtime may be writing it); "
                       "remove the file only once no autopilot runs")}


def _unlock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _drop_lock(fd: Optional[int]) -> None:
    """Release the OS lock taken by ``_take_lock`` and close its fd; the file stays."""
    if fd is None:
        return
    try:
        try:
            os.ftruncate(fd, 1)   # clear the note; byte 0 is ours until the unlock
        except OSError:
            pass
        _unlock(fd)
    finally:
        os.close(fd)


def request_pause(spec_path: Any, why: str = "", *, clock: Callable[[], float] = time.time
                  ) -> Tuple[Dict[str, Any], int]:
    """Request a stop between rounds; probing an idle run never creates or updates files."""
    try:
        raw = json.loads(Path(spec_path).read_text(encoding="utf-8"))
        cfg, error = _parse_spec(raw)
        if error:
            return {"ok": False, "code": "USAGE", "reason": error}, 2
        root = Path(raw["film_root"]) / "_autopilot"
        fd, running = _take_lock(root / "autopilot.lock", {}, probe=True)
        if fd is not None:
            try:
                _unlock(fd)
            finally:
                os.close(fd)
        rid = (running or {}).get("run_id")
        if not rid or (cfg["run_id"] and cfg["run_id"] != rid):
            return {"ok": True, "code": "NOT_RUNNING"}, 0
        path = root / rid / "autopilot_pause.json"
        _write_json(path, {"time": float(clock()), "why": str(why)})
        return {"ok": True, "code": "PAUSE_REQUESTED", "run_id": rid, "pause_path": str(path)}, 0
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"ok": False, "code": "USAGE", "reason": f"{type(exc).__name__}: {exc}"}, 2


def _stopped_edit(spec_path: Any, ids: Sequence[str], tag: str, edit: Callable[..., Any], *,
                  pid_alive: Optional[Callable[[int], bool]], clock: Callable[[], float],
                  run_wide: Optional[Tuple[str, str]] = None) -> Tuple[Dict[str, Any], int]:
    """Run ``edit(st, raw, cfg, D, wanted)`` on the state of a stopped run under the autopilot lock (requeue / review;
    ``run_wide=(code, key)`` = an edit that names no item, e.g. reset-breaker).

    Refused while the autopilot runs (exit 3 AUTOPILOT_RUNNING), with a round in flight (exit 3 ROUND_IN_FLIGHT) or for
    a held slot (exit 3 HELD_IN_SCOPE: reconcile first). ``edit`` returns the done list, or an (out, code) refusal that
    leaves the state untouched; the old state is kept as autopilot_state.pre_<tag>_<ts>.json.
    """
    def usage(why: str) -> Tuple[Dict[str, Any], int]:
        return {"ok": False, "code": "USAGE", "reason": why[:300]}, 2

    try:
        raw = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return usage(f"{type(exc).__name__}: {exc}")
    cfg, why = _parse_spec(raw)
    if why:
        return usage(why)
    if not cfg["run_id"]:
        return usage(f"{tag} needs the spec's run_id")
    wanted = [i for i in dict.fromkeys(x.strip() for x in ids) if i]
    if not wanted and run_wide is None:
        return usage(f"{tag} needs at least one id")
    root = Path(raw["film_root"]) / "_autopilot"
    D = root / cfg["run_id"]
    st = _read_json(D / "autopilot_state.json", None)
    if not isinstance(st, dict):
        return usage(f"no autopilot state under {D}")
    unknown = [i for i in wanted if i not in st["stills"] and i not in st["video"]]
    if unknown:
        return usage(f"unknown ids: {', '.join(unknown)}")
    lock = root / "autopilot.lock"
    lock_fd, refused = _take_lock(lock, {"pid": os.getpid(), tag: True})
    if refused is not None:
        return refused, 3
    try:
        st = _read_json(D / "autopilot_state.json", None)   # re-read under the lock
        if not isinstance(st, dict):
            return usage(f"autopilot state under {D} unreadable on re-read")
        if st.get("current"):
            return {"ok": False, "code": "ROUND_IN_FLIGHT", "reason": "a round is in flight: resume the autopilot"}, 3
        held = sorted({str(k).split("|")[-1] for k in (st.get("held") or {})} & set(wanted))
        if held:
            return {"ok": False, "code": "HELD_IN_SCOPE", "held": held, "reason": "reconcile the held slot first"}, 3
        before = json.loads(json.dumps(st))
        done = edit(st, raw, cfg, D, wanted)
        if isinstance(done, tuple):
            return done
        st["stop"], st["stop_reason"] = "", ""
        stamp = datetime.fromtimestamp(clock(), tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        _write_json(D / f"autopilot_state.pre_{tag}_{stamp}.json", before)
        _write_json(D / "autopilot_state.json", st)
        edited = tag + ("d" if tag.endswith("e") else "ed")
        code, key = run_wide or (edited.upper(), edited)
        return {"ok": True, "code": code, "run_id": cfg["run_id"], key: done}, 0
    finally:
        _drop_lock(lock_fd)


_MEDIA_SUFFIXES = (".mp4", ".mov", ".webm", ".m4v", ".mkv", ".png", ".jpg", ".jpeg", ".webp")


def _rejected_clip_sha(evidence: str) -> str:
    marks = json.loads(evidence or "{}")
    rejected = marks.get("rejected_clip_sha256") if isinstance(marks, dict) else None
    return rejected if isinstance(rejected, str) and re.fullmatch(r"[0-9a-f]{64}", rejected) else ""


def _unregistered_delivery(directory: str, kids: Sequence[Tuple[str, str, str, str]], *, require_children: bool) -> str:
    """Check verified clips against registered hashes and archives against registered or proven rejected hashes."""
    if require_children and not kids:
        return "CUSTODY_UNREADABLE:NoChildren"
    if any(state not in (*NON_BLOCKING_CHILD_STATES, "FAILED", "AMBIGUOUS") for _, state, _, _ in kids):
        return "JOB_NOT_SETTLED"
    if any(state != "REGISTERED" and str(sha or "").strip() for _, state, sha, _ in kids):
        return "AMBIGUOUS_RESULT_UNREGISTERED"
    reg_shas = Counter(str(sha).strip().lower() for _, state, sha, _ in kids
                       if state == "REGISTERED" and str(sha or "").strip())
    zip_allowed_shas = reg_shas.copy()
    for _, state, _, evidence in kids:
        if state != "FAILED_TERMINAL":
            continue
        if rejected := _rejected_clip_sha(evidence):
            zip_allowed_shas[rejected] += 1

    if not str(directory or "").strip() or not Path(directory).is_dir():
        return "CUSTODY_UNREADABLE:JobDirMissing"
    root = Path(directory)

    def fail(err: OSError) -> None:
        raise err   # an unreadable directory does not establish that nothing was delivered

    clip_shas: Counter[str] = Counter()
    for dirpath, _, files in os.walk(root, onerror=fail):
        in_clips = "verified_clips" in Path(dirpath).relative_to(root).as_posix().casefold().split("/")
        for name in files:
            low, path = name.lower(), Path(dirpath) / name
            if in_clips and low.endswith(_MEDIA_SUFFIXES) and path.stat().st_size > 0:
                sha = sha256_file(path)
                clip_shas[sha] += 1
                if clip_shas[sha] > reg_shas[sha]:
                    return "AMBIGUOUS_RESULT_UNREGISTERED"
            if low.endswith("result.zip"):
                zip_shas: Counter[str] = Counter()
                try:
                    with zipfile.ZipFile(path) as archive:
                        for member in archive.infolist():
                            if not member.filename.lower().endswith(_MEDIA_SUFFIXES):
                                continue
                            if not member.file_size:
                                return "AMBIGUOUS_RESULT_UNREGISTERED"
                            with archive.open(member) as media:
                                sha = hashlib.file_digest(media, "sha256").hexdigest()
                            zip_shas[sha] += 1
                            if zip_shas[sha] > zip_allowed_shas[sha]:
                                return "AMBIGUOUS_RESULT_UNREGISTERED"
                except (zipfile.BadZipFile, OSError):
                    return "AMBIGUOUS_RESULT_UNREGISTERED"
    return ""


def _journal_holds(D: Path, jd: str, alive: Callable[[int], bool], producer: bool = False,
                   jobs_db: Optional[Path] = None) -> bool:
    """A runner custody journal of any round still names job ``jd`` (or cannot be read: fail closed). Called only after
    the jobs DB proved the job settled (REGISTERED/FAILED/NOT_SENT, broker settled, no RESERVED reservation): then an
    entry of a runner that is dead is a leftover, not custody. Each round's runner resumes only its own round's journals,
    so a runner killed in round 1 left its entry there for good (AP1 p8: KF_S505 held 2 h on a FAILED, settled job).
    WP S (Codex r1 H4): the autopilot runs the lane runner IN ITS OWN PROCESS and checks custody only after that runner
    joined all its threads, so an entry owned by this very pid is a leftover too; its producer is always checked."""
    for f in D.glob("round_*/runner_custody.*.json"):
        doc = _read_json(f, None)
        if not isinstance(doc, dict):
            return True
        if not any(isinstance(e, dict) and e.get("jd") == jd for e in doc.get("entries") or []):
            continue
        owner = doc.get("owner_pid")
        if not isinstance(owner, int) or isinstance(owner, bool):
            return True
        own = owner == os.getpid()
        if not own and alive(owner):
            return True
        if (producer or own) and any(_producer_holds(f.parent, e, alive, jobs_db) for e in doc.get("entries") or []
                            if isinstance(e, dict) and e.get("jd") == jd):
            return True
    return False


def _producer_done(D: Path, jd: str, alive: Callable[[int], bool], jobs_db: Optional[Path] = None) -> bool:
    """WP S (Codex r1 H5): a journal names job ``jd`` and nothing it names can still send: every owner is dead (or is
    this process, whose runner has returned), no producer is alive and no producer tree is unconfirmed. Fail closed."""
    named = False
    for f in D.glob("round_*/runner_custody.*.json"):
        doc = _read_json(f, None)
        if not isinstance(doc, dict):
            return False
        mine = [e for e in doc.get("entries") or [] if isinstance(e, dict) and e.get("jd") == jd]
        if not mine:
            continue
        owner = doc.get("owner_pid")
        if not isinstance(owner, int) or isinstance(owner, bool) or (owner != os.getpid() and alive(owner)):
            return False
        if any(_producer_holds(f.parent, e, alive, jobs_db) for e in mine):
            return False
        named = True
    return named


def _custody_jobs_db(ap: Any) -> Optional[Path]:
    """ship1 D60 (Codex r1 #2): the jobs DB the autopilot's ``_intake_argv`` names (None = the default one)."""
    cfg = getattr(ap, "cfg", None)
    db = cfg.get("jobs_db") if isinstance(cfg, Mapping) else None
    return Path(db) if db else None


def _producer_holds(logs: Path, e: Mapping[str, Any], alive: Callable[[int], bool],
                    jobs_db: Optional[Path] = None) -> bool:
    """WAVE_SCHEDULER_V1 (Codex r1 H1): the dead runner's entry still holds while its producer runs or its producer tree
    is unconfirmed (``lane_runner.producer_tree_held``) - the same checks as LaneRunner's startup resume."""
    ppid = e.get("producer_pid")
    if isinstance(ppid, int) and not isinstance(ppid, bool) and ppid > 0 and alive(ppid):
        return True
    lk = str(e.get("lease_key") or "")
    marker = logs / f"tree_unconfirmed-{hashlib.sha1(lk.encode('utf-8')).hexdigest()[:16]}.flag"
    if not lk:   # no lease key names no marker file: the journal flags alone decide
        return bool(e.get("tree_unconfirmed") or e.get("kill_unconfirmed"))
    return LR.producer_tree_held(e, marker, alive, jobs_db)


def _never_rerun(row: Mapping[str, Any], fingerprint: Any, planned: Any) -> bool:
    """The runner restores this planned wave from the previous run's row instead of sending it (``LaneRunner._resume``)."""
    if not fingerprint or fingerprint != LR.wave_fingerprint(planned):
        return False
    return row.get("state") in ("DONE", "QC_PENDING") or (row.get("state") == "FAILED" and row.get("qc_unverified") is True)


def _wave_started(rdir: Path, wid: str, row: Mapping[str, Any]) -> bool:
    """Anything in the round dir that says the runner may have started ``wid``: a row past pending, an attempt or a job,
    a step file, or a custody journal that names it (or cannot be read: fail closed)."""
    if row.get("state") not in (None, "", "PENDING", "NOT_RUN", "SKIPPED") or row.get("job_dir") or row.get("attempts"):
        return True
    if any(rdir.glob(f"{wid}-*")):
        return True
    for f in rdir.glob(LR.CUSTODY_GLOB):
        doc = _read_json(f, None)
        entries = doc.get("entries") if isinstance(doc, dict) else None
        if not isinstance(entries, list) or any(not isinstance(e, dict) or e.get("wave_id") == wid for e in entries):
            return True
    return False


def _kf_not_run_note(kf: Mapping[str, Any], mine: Sequence[Mapping[str, Any]]) -> str:
    """Why the keyframe check did not run on a still: its notes, the check's reason, else the item reasons
    (AP1 p8 KF_S603: a face-free insert flagged as "KF_NOT_RUN:" with no word of NO_FACES)."""
    notes = next((r.get("notes") for r in mine if r.get("notes")), None) or []
    if notes:
        return str(notes[0])
    if kf.get("reason"):
        return str(kf["reason"])
    why = sorted({str(x) for r in mine for it in (r.get("items") or {}).values() if isinstance(it, dict)
                  for x in it.get("reasons") or []})
    return ",".join(why)


def _made_takes(raw: Mapping[str, Any], ident: str, promoted: str = "") -> List[int]:
    """Take numbers a still already used: its promoted file and every take file under <film_root>/takes (a hand
    promote does not move take_index; reusing a number fails the wave with ACQUIRE_TAKE_REUSED, AP1 p5 KF_S603)."""
    names = [promoted] + [q.name for q in (Path(raw["film_root"]) / "takes").glob(f"{ident}_v*_t*.*")]
    return [int(m.group(1)) for n in names for m in [_TAKE_NO.search(n or "")] if m]


# -- WP LANE_STABILITY_SHIP1 S1 (world_rules.lane_stability_v1): one memory per film across run_ids --
PAID_RESOLVED = ("RESULT_RECEIVED", lane_ledger.RESULT_REJECTED, "INELIGIBLE_SPENT", "NO_RESULT_ABANDONED")


def _read_legacy_rejected(attempts: List[Dict[str, Any]], jobs_db: Optional[Path]) -> str:
    """Older intake wrote FAILED_TERMINAL even when the exact child carried paid rejection evidence."""
    import sqlite3

    from film_pipeline.agentic.lane_jobs import default_jobs_db

    db = jobs_db or default_jobs_db()
    if not db.is_file():
        return ""
    try:
        with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as con:
            for a in attempts:
                row = con.execute(
                    "SELECT c.evidence FROM jobs j JOIN children c ON c.job_key = j.job_key "
                    "WHERE j.job_dir = ? AND c.slot_id = ? AND c.request_id = ? AND c.child_key = ? "
                    "AND c.state = 'FAILED_TERMINAL'",
                    (a["batch_id"], a["slot_id"], a["request_id"], a["child_key"]),
                ).fetchone()
                if row and _rejected_clip_sha(row[0]):
                    a["reason"] = lane_ledger.RESULT_REJECTED
    except (OSError, ValueError, sqlite3.Error) as exc:
        return f"cannot read legacy rejection evidence: {exc}"[:200]
    return ""


def _ls_flag(base: Mapping[str, Any]) -> bool:
    """lane_stability_v1 from the film's story_bible (read before a Ctx exists: it decides the run dir)."""
    bible = _read_json(Path(str(base.get("muse_film") or "")) / "story_bible.json", {})
    rules = bible.get("world_rules") if isinstance(bible, Mapping) else None
    return isinstance(rules, Mapping) and rules.get("lane_stability_v1") is True


def _run_states(root: Path, skip: Path) -> List[Tuple[float, Path, Dict[str, Any]]]:
    """(mtime, run dir, state) of every other readable autopilot state of the film."""
    out = []
    for f in sorted(root.glob("*/autopilot_state.json")):
        if f.parent == skip:
            continue
        doc = _read_json(f, None)
        if isinstance(doc, dict) and doc.get("schema") == SCHEMA:
            try:
                out.append((f.stat().st_mtime, f.parent, doc))
            except OSError:
                continue
    return out


def _round_floor(root: Path, skip: Path, own: Optional[Mapping[str, Any]] = None) -> int:
    """S1: the first round whose wave ids no run of the film used (``ap<round>_<kind>_<k>``), ``own`` included
    (``round`` is the next round to build: it is raised when a round ends)."""
    top = -1
    for doc in [d for _m, _d, d in _run_states(root, skip)] + ([own] if own else []):
        top = max([top, int(doc.get("round") or 0)]
                  + [int(m.group(1)) for w in (doc.get("wmeta") or {}) for m in [re.match(r"ap(\d+)_", str(w))] if m])
    return top + 1


def _park(st: Dict[str, Any], fresh: Mapping[str, Any]) -> None:
    """S1: items of an adopted state that this spec does not name wait in ``parked`` (never picked, never judged for
    DONE) unless a wave of theirs is in flight or held; a later spec that names one brings it back as it was."""
    parked = st.setdefault("parked", {"stills": {}, "video": {}})
    held = {str(h.get("sid") or k) for k, h in (st.get("held") or {}).items() if isinstance(h, Mapping)} | set(
        k for k in (st.get("held") or {}))
    for kind in ("stills", "video"):
        for i in list(parked[kind]):
            if i in fresh[kind]:
                st[kind][i] = parked[kind].pop(i)
        for i in list(st[kind]):
            added = st.get("planned_added") or [] if kind == "stills" else []   # S2: the planner's own additions stay
            if i not in fresh[kind] and i not in added and not st[kind][i].get("pending") and i not in held:
                parked[kind][i] = st[kind].pop(i)


def _paid_renders(attempts: Sequence[Mapping[str, Any]], ident: str) -> int:
    """S1 ledger backstop: Muse renders charged to ``ident`` over every run and shot version, one per physical slot
    (batch, take). A rejected delivery still counts."""
    slots = set()
    for a in attempts:
        if a.get("_shot") != ident:
            continue
        st, why = str(a.get("status") or ""), str(a.get("reason") or "")
        if st in lane_ledger.BLOCKING_STATUSES or (st == "RESOLVED" and why in PAID_RESOLVED):
            slots.add((str(a.get("batch_id") or a.get("wave_id") or ""), int(a.get("take_index") or 0)))
    return len(slots)


def _spec_why(row: Mapping[str, Any]) -> str:
    why = str(row.get("spec_dropped_reason") or "")
    return why if why.startswith("SPEC_FAILED") else ("SPEC_FAILED: " + why)[:420]


LANE_REFUSED = "ACCOUNT_NOT_ACTIVE"   # the runner's ``lane_refused`` wave marker (lane_runner._attempt)
REFUSED_UNSENT_MAX = 2   # WP S (i): refused-before-send refunds per shot before the normal attempt cap applies
UNDELIVERED_MAX = 2   # ship2-readiness W1: undelivered sends refunded and queued again per item; the next one FLAGS it
NEVER_PROBED_RETRY_S = 7200.0   # W4: OWNER_POLICY allows one login attempt per account per 2 h
OUTAGE_REFUND_MAX = 4   # ship2-readiness W5: provider-outage sends given back per item; the next one counts
QUOTA_REFUND_MAX = 24   # Dev Pkg #37: unpaid 24h account quota-out sends refunded per item across pool rotation
QUOTA_UNRENDERED_TEXTS = (
    "daily video limit",
    "video_daily_budget_exhausted",
    "limit for the last 24 hours",
    "no video was produced",
)
CHAIN_REFRESH_BACKOFF_S = (5.0, 15.0, 45.0)   # WP S (iv): waits between tries of a refresh that could not start
HANDOFF_TRIES = 2   # WP SO1: hand-off passes per pick before a shot whose opening will not bind is FLAGGED
HANDOFF_WORKERS = 4   # parallel read-only describes per pass
HANDOFF_OK = frozenset({"BOUND", "NO_OPENING", "HELD"})
HANDOFF_TRANSIENT = frozenset({"OPENINGS_UNREADABLE", "DESCRIBE_FAILED", "LOCK_BUSY", "SHA_MISMATCH", "RC"})
HANDOFF_PIN_STALE_MAX = 2   # pin refusals of one shot before it is FLAGGED (each one is re-handed-off first)
CHAIN_REFRESH_PARK_ROUNDS = 2   # failed rounds before a parked chained shot is FLAGGED


def _item_take(meta: Mapping[str, Any], ident: str) -> int:
    """The logical take of ``ident`` in a wave: the per-id map of a mixed wave (WP SO5b), else the wave's own take.
    Read from the stored wave shape, never from the current flag, so either shape resumes under either flag."""
    tmap = meta.get("takes")
    if isinstance(tmap, Mapping) and ident in tmap:
        return int(tmap[ident])
    return int(meta.get("take") or 1)


ASPECT_TARGET, ASPECT_TOL = 16.0 / 9.0, 0.08   # the promote check's own rule (keyframe_composer BAD_ASPECT_RATIO)
ASPECT_REDO_MAX = 1   # S3: technical redos of an off-aspect still on top of the quality cap


def _off_aspect(path: Path) -> str:
    """S3: ``"<w>x<h>"`` when the image at ``path`` is off 16:9 by more than the promote tolerance; "" when it is
    within it or cannot be read (an unreadable take goes to the usual check)."""
    try:
        from PIL import Image   # lazy: only a flag-on run reads pixels here
        with Image.open(path) as im:
            w, h = im.size
    except Exception:   # noqa: BLE001 - missing file, not an image, no PIL
        return ""
    return f"{w}x{h}" if abs(w / max(1, h) - ASPECT_TARGET) > ASPECT_TOL else ""


def _refund(it: Dict[str, Any]) -> None:
    """Give back an attempt that never left the machine, with the design fingerprint recorded before it."""
    it["attempts"] = max(0, it["attempts"] - 1)
    if "sent_fingerprint_prev" in it:
        it["sent_fingerprint"] = it.pop("sent_fingerprint_prev")


def _design_changed(it: Mapping[str, Any], muse: Path, ident: str) -> bool:
    """The design of ``ident`` changed since its last counted send: the recorded ``sent_fingerprint`` is a non-empty
    string and the current render fingerprint is known and differs. Missing, null, non-string or empty records (older
    state, never sent) and an unknown current design all mean unchanged: the cap holds (Codex AP1 fixes-6 H1)."""
    sent = it.get("sent_fingerprint")
    if not isinstance(sent, str) or not sent:
        return False
    cur = _design_fingerprint(muse, ident)
    return bool(cur) and cur != sent


def _design_fingerprint(muse: Path, ident: str) -> str:
    """The render fingerprint ``ident`` (manifest shot or design still) would be sent with now; "" when unknown."""
    try:
        shot = _load_design_items(Path(muse)).get(ident)
        if shot is None:
            doc = _read_json(Path(muse) / "shots_manifest.json", {})
            shots = doc.get("shots") if isinstance(doc, dict) else doc
            shot = next((s for s in shots or [] if isinstance(s, dict) and str(s.get("shot_id")) == ident), None)
        return _render_fingerprint(Path(muse), shot, False) if shot else ""
    except Exception:   # noqa: BLE001 - unknown design = unchanged: requeue keeps the attempts (fails closed)
        return ""


def reset_breaker(spec_path: Any, *, pid_alive: Optional[Callable[[int], bool]] = None,
                  clock: Callable[[], float] = time.time) -> Tuple[Dict[str, Any], int]:
    """``lane autopilot --reset-breaker`` (ship2-readiness W5, D20): close the stills and video breakers of a stopped
    run. The state before the edit is kept as autopilot_state.pre_reset_breaker_<ts>.json."""
    def edit(st: Dict[str, Any], raw: Mapping[str, Any], cfg: Mapping[str, Any], D: Path, wanted: List[str]) -> Any:
        was = {
            "breaker": st.get("breaker"),
            "vbreaker": st.pop("vbreaker", None),
            "inactive_accounts": st.pop("inactive_accounts", None),
        }
        st["breaker"] = _new_breaker()
        return was

    return _stopped_edit(spec_path, [], "reset_breaker", edit, pid_alive=pid_alive, clock=clock,
                         run_wide=("BREAKER_RESET", "was"))


def requeue(spec_path: Any, ids: Sequence[str], reason: str = "", *, pid_alive: Optional[Callable[[int], bool]] = None,
            clock: Callable[[], float] = time.time) -> Tuple[Dict[str, Any], int]:
    """Put stills / video shots of a stopped run back to PENDING after an upstream fix (beat restage, recompile).

    Attempts restart from 0 only when the design changed since the last send (its render fingerprint now differs from
    the ``sent_fingerprint`` the autopilot recorded when it counted that send); an unchanged or unknown design keeps
    its attempts, and one already at max_attempts_per_shot refuses the whole requeue (exit 3 CAP_REACHED; Codex AP1
    batch H2). A still is re-keyed: redo, take_index past every take it already made or promoted. Other refusals: see ``_stopped_edit``.
    """
    why = f"REQUEUE:{reason}" if reason else "REQUEUE"

    def edit(st: Dict[str, Any], raw: Mapping[str, Any], cfg: Mapping[str, Any], D: Path, wanted: List[str]) -> Any:
        muse = Path(str(raw["muse_film"]))
        changed = {i: _design_changed(st["stills"].get(i) or st["video"][i], muse, i) for i in wanted}
        cap = int(cfg["max_attempts_per_shot"])
        capped = [i for i in wanted if not changed[i]
                  and int((st["stills"].get(i) or st["video"].get(i) or {}).get("attempts") or 0) >= cap]
        if capped:
            return {"ok": False, "code": "CAP_REACHED", "ids": capped,
                    "reason": f"design unchanged since the last send and attempts at max_attempts_per_shot {cap}: "
                              "change the design (beats/staging/still) and recompile first"}, 3
        done: List[Dict[str, Any]] = []
        for i in wanted:
            it = st["stills"].get(i) or st["video"][i]
            attempts = 0 if changed[i] else int(it.get("attempts") or 0)
            it.pop("undelivered", None)       # W1 / W5: a requeued item gets its give-back budgets again
            it.pop("outage_refunds", None)
            it.pop("quota_refunds", None)
            it.pop("promote_owed", None)      # W6: requeued = a new take is asked for
            it.pop("frame_unflagged", None)   # W7
            if i in st["stills"]:
                made = _made_takes(raw, i, it.get("promoted") or "")
                it.update(status="PENDING", redo=True, correction="", reason=why, pending=[], attempts=attempts,
                          take_index=max([int(it.get("take_index") or 0)] + made) + 1)
                done.append({"id": i, "kind": "still", "take_index": it["take_index"], "attempts": attempts,
                             "design_changed": changed[i], "fingerprint_recorded": bool(it.get("sent_fingerprint")),
                             "replan": "at the next stills build (target moved aside, lane-design plan)"})
            else:
                was = it["status"]
                it.pop("drift_resent", None)
                it.pop("defects_seen", None)
                if changed[i]:   # a new design: the drift history and corrections (they name the old framing) are void
                    it.pop("take_corrections", None)
                    it.pop("take_drift_resent", None)
                it.update(status="PENDING", reason=why, pending=[], attempts=attempts)
                done.append({"id": i, "kind": "video", "was": was, "attempts": attempts, "design_changed": changed[i],
                             "fingerprint_recorded": bool(it.get("sent_fingerprint"))})
        return done

    return _stopped_edit(spec_path, ids, "requeue", edit, pid_alive=pid_alive, clock=clock)


def _batch_clip(muse: str, ident: str, take: Path) -> Path:
    """The project clip promote-take knows for a take copy (AP1 r7: ``films/<id>/takes/S513_v7_t1.mp4`` is a copy of
    ``<muse>/BATCHES_V2/<batch>/verified_clips/S513.mp4``; promote-take matches only recorded candidate paths).
    Same size and sha256; the given path when it already lives in the project or nothing matches."""
    root = Path(muse)
    try:
        take.resolve().relative_to(root.resolve())
        return take
    except (OSError, ValueError):
        pass
    try:
        size = take.stat().st_size
    except OSError:
        return take
    digest = ""
    for cand in sorted((root / "BATCHES_V2").glob(f"*/verified_clips/{ident}.mp4")):
        try:
            if cand.stat().st_size != size:
                continue
        except OSError:
            continue
        digest = digest or _sha256(take)
        if _sha256(cand) == digest:
            return cand
    for rec_p in sorted((root / "BATCHES_V2").glob(f"*/verified_clips/{ident}_receipt.json")):
        rec = _read_json(rec_p)
        if not isinstance(rec, dict):
            continue
        rec_bytes = rec.get("bytes")
        if rec_bytes is not None and int(rec_bytes) != size:
            continue
        digest = digest or _sha256(take)
        if str(rec.get("sha256") or "").lower() != digest.lower():
            continue
        restored = rec_p.with_name(f"{ident}.mp4")
        if not restored.exists():
            try:
                os.link(take, restored)
            except OSError:
                shutil.copyfile(take, restored)
        return restored
    return take


def reject(spec_path: Any, raw_ids: Sequence[str], why: str, *, signed: str = AGENT_SIGNED,
           pid_alive: Optional[Callable[[int], bool]] = None,
           clock: Callable[[], float] = time.time) -> Tuple[Dict[str, Any], int]:
    """Record a signed rejection and requeue flagged items that have paid renders left."""
    if not why.strip():
        return {"ok": False, "code": "USAGE", "reason": "reject needs --why (the review evidence)"}, 2

    def edit(st: Dict[str, Any], raw: Mapping[str, Any], cfg: Dict[str, Any], D: Path, wanted: List[str]) -> Any:
        kinds = {i: "stills" if i in st["stills"] else "video" for i in wanted}
        refused = {i: st[kind][i]["status"] for i, kind in kinds.items() if st[kind][i]["status"] != "FLAGGED"}
        if refused:
            return {"ok": False, "code": "NOT_FLAGGED", "items": refused, "reason": "reject requires FLAGGED items"}, 2
        spec_cmd = _cmd_with_spec_env(raw)
        ctx = Ctx(cfg, dict(raw), D, st, run_round=LR.run_plan, muse_cmd=spec_cmd, lane_cmd=spec_cmd,
                  sleep=time.sleep, clock=clock, free_bytes=lambda p: shutil.disk_usage(p).free,
                  custody_check=None, probe_age=None, reprobe=None, job_children=None)
        attempts, error = ctx._ledger_attempts()
        if error:
            return {"ok": False, "code": "LEDGER_UNREADABLE", "reason": error}, 1
        rows, done = [], []
        for i, kind in kinds.items():
            it = st[kind][i]
            it["pending"] = []
            if _paid_renders(attempts, i) >= ctx._render_ceiling(kind, i):
                it.update(status="CAPPED", reason=f"RENDER_CAP_AFTER_REJECT:{why}"[:200])
            else:
                # The explicit review authorizes a correction attempt within the paid ceiling.
                it.update(status="PENDING", reason=f"AGENT_REVIEW_REJECT:{why}"[:200],
                          attempts=min(int(it.get("attempts") or 0), ctx.max_attempts - 1))
                if kind == "stills":
                    it.update(redo=True, correction=f"Review reject fix: {why}"[:400],
                              take_index=max([int(it.get("take_index") or 0)]
                                             + _made_takes(raw, i, it.get("promoted") or "")) + 1)
                else:
                    it["rejected"] = True
                    it.setdefault("take_corrections", {})["agent_review"] = f"Review reject fix: {why}"[:400]
            item_kind = "still" if kind == "stills" else "take"
            rows.append({"at": ctx.iso(), "id": i, "kind": item_kind, "verdict": "REJECT", "why": why, "signed": signed})
            done.append({"id": i, "kind": item_kind, "status": it["status"]})
        rejected_stills = st["stills"].keys() & kinds.keys()
        if rejected_stills:
            for sid, deps in ctx._still_deps(ctx.muse, st["stills"]).items():
                dep = st["stills"][sid]
                reason = str(dep.get("reason") or "")
                if dep["status"] != "FLAGGED" or not reason.startswith("STILL_DEP_FLAGGED:"):
                    continue
                if any(st["stills"][d]["status"] == "PENDING" for d in rejected_stills.intersection(deps)):
                    dep.update(status="PENDING", reason="REQUEUE:design dep rejected", pending=[])
                else:
                    blocker = reason.removeprefix("STILL_DEP_FLAGGED:")
                    if blocker in rejected_stills and blocker in deps and st["stills"][blocker]["status"] == "CAPPED":
                        dep["reason"] = f"STILL_DEP_CAPPED:{blocker}"
        with open(D / "approvals.jsonl", "a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
        return done

    ids = [i for arg in raw_ids for i in arg.split(",")]
    return _stopped_edit(spec_path, ids, "reject", edit, pid_alive=pid_alive, clock=clock)


def approve(spec_path: Any, pairs: Sequence[str], why: str, *, signed: str = AGENT_SIGNED,
            muse_cmd: Optional[Callable[[List[str]], Tuple[int, str]]] = None,
            pid_alive: Optional[Callable[[int], bool]] = None,
            clock: Callable[[], float] = time.time) -> Tuple[Dict[str, Any], int]:
    """Agent review verdict PASS on FLAGGED / CAPPED items of a stopped run (``ID=PATH`` pairs).

    A still ``KF_X=<take png>`` is promoted through ``muse_studio.cli lane-design <P> promote``; a shot ``S1=<clip>``
    through ``muse_studio.cli promote-take <P> S1 <clip> --allow-qc-reject --why``. Each gets a signed approvals.jsonl
    row and PASS; dependent stills and shots can go back to PENDING when their required stills have passed.
    Replaces the hand state surgery of AP1 r5/r6. A failed promote stops before any state change (exit 1).
    """
    if not why.strip():
        return {"ok": False, "code": "USAGE", "reason": "approve needs --why (the review evidence)"}, 2
    items: Dict[str, str] = {}
    for pair in pairs:
        ident, _, path = str(pair).partition("=")
        if not ident.strip() or not path.strip():
            return {"ok": False, "code": "USAGE", "reason": f"approve wants ID=PATH, got {pair!r}"[:300]}, 2
        items[ident.strip()] = path.strip()
    def edit(st: Dict[str, Any], raw: Mapping[str, Any], cfg: Mapping[str, Any], D: Path, wanted: List[str]) -> Any:
        run = muse_cmd or _cmd_with_spec_env(raw)
        py, muse = str(raw["python"]), str(raw["muse_film"])
        iso = datetime.fromtimestamp(clock(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        missing = [i for i in wanted if not Path(items[i]).is_file()]
        if missing:
            return {"ok": False, "code": "USAGE", "reason": f"no file for {', '.join(missing)}"[:300]}, 2
        rows: List[Dict[str, Any]] = []
        done: List[Dict[str, Any]] = []
        for i in wanted:
            p = Path(items[i])
            still = i in st["stills"]
            clip = p if still else _batch_clip(muse, i, p)
            argv = ([py, "-m", "muse_studio.cli", "lane-design", muse, "promote", "--shot-id", i, "--take", str(p)]
                    + (["--replace"] if st["stills"][i].get("redo") else [])
                    if still else [py, "-m", "muse_studio.cli", "promote-take", muse, i, str(clip), "--allow-qc-reject",
                                   "--why", why])
            rc, out = run(argv)
            res = _json_out(out)
            code = str(res.get("code") or res.get("error") or "")
            if not still and code in ("TAKE_NOT_FOUND", "TAKE_NOT_PASSING"):
                # AP1 r7: a take of the last wave is not yet a scored candidate of the project report (NOT_EVALUATED,
                # or absent): score this shot only, then promote once more
                run([py, "-m", "muse_studio.cli", "qc-audit", muse, "--shots", i])
                rc, out = run(argv)
                res = _json_out(out)
                code = str(res.get("code") or res.get("error") or "")
            if not ((rc == 0 and res.get("ok") is not False and res.get("success") is not False)
                    or code == "ALREADY_PROMOTED"):
                tail = (out or "").strip().splitlines()[-1:]
                # promotes already done stay on disk; the state is not written, so the run sees none of them
                detail = str(res.get("reason") or res.get("message") or "")
                return {"ok": False, "code": "PROMOTE_FAILED", "id": i, "rc": rc,
                        "reason": (": ".join(x for x in (code, detail) if x) or (tail[0] if tail else ""))[:300],
                        "promoted_before_failure": [d["id"] for d in done]}, 1
            rows.append({"at": iso, "id": i, "kind": "still" if still else "take", "take": str(p),
                         "sha256": _sha256(p), "why": why, "signed": signed,
                         **({} if clip == p else {"clip": str(clip)})})
            if still:
                s = st["stills"][i]
                s.update(status="PASS", reason=f"AGENT_REVIEW_PASS:{why}"[:200], promoted=str(p), pending=[],
                         redo=False, correction="",
                         take_index=max([int(s.get("take_index") or 0)] + _made_takes(raw, i, str(p))))
            else:
                st["video"][i].update(status="PASS", reason=f"AGENT_REVIEW_PASS:{why}"[:200], pending=[])
            done.append({"id": i, "kind": "still" if still else "take"})
        if st["stills"].keys() & items.keys():
            for sid in Ctx._release_still_dependents(Path(muse), st["stills"], "REQUEUE:design dep approved"):
                done.append({"id": sid, "kind": "still", "requeued": True})
        for sid, need in cfg["needs"].items():
            v = st["video"].get(sid)
            if (v and sid not in items and v["status"] in ("FLAGGED", "CAPPED")
                    and str(v.get("reason") or "").startswith("STILL_") and set(need) & set(items)
                    and all(st["stills"][n]["status"] == "PASS" for n in need)):
                # same cap rule as requeue (Codex AP1 batch H2): only a changed design (the approved still is a new
                # first frame since the last send) earns attempts back; an unchanged one at the cap stays put
                changed = _design_changed(v, Path(muse), sid)
                had = int(v.get("attempts") or 0)
                if not changed and had >= int(cfg["max_attempts_per_shot"]):
                    done.append({"id": sid, "kind": "video", "requeued": False, "code": "CAP_REACHED", "attempts": had})
                    continue
                v.update(status="PENDING", reason="REQUEUE:still approved", pending=[],
                         attempts=min(had, 1) if changed else had)
                done.append({"id": sid, "kind": "video", "requeued": True, "attempts": v["attempts"],
                             "design_changed": changed})
        with open(D / "approvals.jsonl", "a", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
        return done

    return _stopped_edit(spec_path, list(items), "approve", edit, pid_alive=pid_alive, clock=clock)


def run_autopilot(spec_path: Any, *, run_round: Optional[Callable[..., Tuple[Dict[str, Any], int]]] = None,
                  muse_cmd: Optional[Callable[[List[str]], Tuple[int, str]]] = None,
                  lane_cmd: Optional[Callable[[List[str]], Tuple[int, str]]] = None,
                  sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
                  run_id: Optional[str] = None, free_bytes: Optional[Callable[[Path], int]] = None,
                  pid_alive: Optional[Callable[[int], bool]] = None,
                  custody_check: Optional[Callable[..., Any]] = None,
                  probe_age: Optional[Callable[[str], Optional[float]]] = None,
                  reprobe: Optional[Callable[[str, str], str]] = None,
                  job_children: Optional[Callable[[str], List[Tuple[str, str]]]] = None) -> Tuple[Dict[str, Any], int]:
    def usage(why: str) -> Tuple[Dict[str, Any], int]:
        return {"ok": False, "code": "USAGE", "reason": why[:300]}, 2

    try:
        raw = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return usage(f"{type(exc).__name__}: {exc}")
    cfg, why = _parse_spec(raw)
    if why:
        return usage(why)
    base = {k: v for k, v in raw.items() if k not in AP_KEYS and k not in PLAN_OWN_KEYS}
    try:
        LR.load_plan({**base, "logs_dir": "x", "waves": [{"wave_id": "x", "kind": "video", "ids": ["x"]}]})
    except LR.PlanError as exc:
        return usage(str(exc))
    base.setdefault("collect_interval_s", 60)
    film_root = Path(base["film_root"])
    rid = run_id or cfg["run_id"] or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = film_root / "_autopilot"
    lock = root / "autopilot.lock"
    root.mkdir(parents=True, exist_ok=True)
    started_at = float(clock())
    lock_fd, refused = _take_lock(lock, {"pid": os.getpid(), "run_id": rid,
                                                 "started_at": datetime.now(timezone.utc).isoformat()})
    if refused is not None:
        return refused, 3
    D = root / rid
    if _ls_flag(base) and not (D / "autopilot_state.json").exists():
        # S1 (D6/D9/D15): a new run_id continues the film's newest run where it lives (state, round plans, runner
        # state, custody journals, approvals); the new id is only a label (``adopted_as``)
        prior = _run_states(root, D)
        if prior:
            D = max(prior, key=lambda r: r[0])[1]
    try:
        spec_cmd = _cmd_with_spec_env(raw)
        return _run(cfg, base, raw, rid, D, run_round, muse_cmd or spec_cmd, lane_cmd or spec_cmd,
                    sleep, clock, free_bytes, custody_check, probe_age, reprobe, job_children, started_at)
    finally:
        _drop_lock(lock_fd)


# No final audit on a wrong runtime, untrusted state, low disk, or while the design review gate is waiting.
WS_NO_STOP_AUDIT = ("STOP_RUNTIME_MISMATCH", "STOP_RUNTIME", "STATE_PREDATES_F2", "STOP_DISK", "STOP_DESIGN_REVIEW")


def _write_wall_breakdown(ctx: "Ctx", started_at: float) -> None:
    """WAVE_SCHEDULER_V1 item 6: <run_dir>/wall_breakdown.json for this invocation's window (never fails the run)."""
    try:
        film_s = 0.0
        for sid in ctx.video:
            shot = ctx.manifest_shot(sid)
            d = shot.get("target_trim_duration_s")
            d = d if isinstance(d, (int, float)) and not isinstance(d, bool) and d > 0 else shot.get("duration_s")
            film_s += float(d) if isinstance(d, (int, float)) and not isinstance(d, bool) and d > 0 else 0.0
        doc = WS.breakdown(WS.read_timings(ctx.muse / LR.TIMINGS_NAME), ctx.st["wmeta"], float(started_at), ctx.now(),
                           len(ctx.base.get("accounts") or []), film_s or None)
        doc["run_id"], doc["stop"] = ctx.run_id, ctx.st.get("stop") or ""
        _write_json(ctx.D / "wall_breakdown.json", doc)
    except Exception as exc:   # noqa: BLE001 - a report must not change the run's outcome
        ctx.attention("WALL_BREAKDOWN_FAILED", [], str(exc)[:200])


def _run(cfg, base, raw, rid, D, run_round, muse_cmd, lane_cmd, sleep, clock, free_bytes, custody_check, probe_age,
         reprobe, job_children, started_at) -> Tuple[Dict[str, Any], int]:
    D = Path(D)
    D.mkdir(parents=True, exist_ok=True)
    st = _read_json(D / "autopilot_state.json", None)
    predates = False
    if not isinstance(st, dict) or st.get("schema") != SCHEMA:
        st = _new_state(rid, cfg)
    else:
        predates = int(st.get("state_rev") or 0) < STATE_REV and bool(st.get("processed"))
        fresh = _new_state(rid, cfg)
        for kind in ("stills", "video"):
            for i, it in fresh[kind].items():
                st[kind].setdefault(i, it)
        for k, v in fresh.items():
            st.setdefault(k, v)
        if _ls_flag(base):   # S1: this spec's items only; the rest of an adopted state waits, as it was
            _park(st, fresh)
            if D.name != rid and rid not in st.setdefault("adopted_as", []):
                st["adopted_as"].append(rid)
        if predates:
            st["state_rev"] = 0   # stays refused on every rerun until a person moves the state aside
        for k, h in list(st["held"].items()):   # F3: migrate holds saved before F4 (key = shot id, no sid/kind)
            if isinstance(h, dict) and not h.get("sid"):
                h["sid"] = k
                h.setdefault("kind", "stills" if k in st["stills"] and k not in st["video"] else "video")
                h.setdefault("job_dir", "")
                h.setdefault("tries", 0)
                h.setdefault("next_try", 0.0)
    if free_bytes is None:
        def free_bytes(p: Path) -> int:   # noqa: F811 - the nearest existing ancestor holds the drive
            q = Path(p)
            while not q.exists() and q.parent != q:
                q = q.parent
            return shutil.disk_usage(q).free
    if run_round is None:
        run_round = lambda p, feed=None, pull=None: LR.run_plan(p, feed=feed, pull=pull)   # noqa: E731
    if _ls_flag(base) and not st["current"]:   # S1: never a wave id another run of the film used
        st["round"] = max(int(st["round"]), _round_floor(D.parent, D, st))
    if probe_age is None and not os.environ.get("AFP_AUTOPILOT_NO_PROBE_CHECK"):
        probe_age = _default_probe_age(cfg["broker_db"])
    ctx = Ctx(cfg, base, D, st, run_round=run_round, muse_cmd=muse_cmd, lane_cmd=lane_cmd, sleep=sleep, clock=clock,
              free_bytes=free_bytes, custody_check=custody_check, probe_age=probe_age, reprobe=reprobe,
              job_children=job_children,
              free_check=None if os.environ.get("AFP_AUTOPILOT_NO_PROBE_CHECK") else _default_free_check(cfg["broker_db"]))
    if ctx.ws_on and raw.get("max_rounds") is None:
        cfg["max_rounds"] = WS.DEFAULT_MAX_ROUNDS   # WAVE_SCHEDULER_V1: rounds stream; caps + max_sends stay the limits
    ctx.save()
    pause_path = D / "autopilot_pause.json"
    request = _read_json(pause_path)
    if isinstance(request, dict) and float(request.get("time", 0)) < started_at:
        pause_path.unlink(missing_ok=True)
        ctx.attention("STALE_PAUSE_CLEARED", [], f"pause request predates this start: {request.get('why') or ''}")
    if predates:   # F2a: never resume it (a refunded DONE wave could be resent); a person decides
        ctx.stop("STATE_PREDATES_F2", "autopilot_state.json was written before the done_no_ev marker; "
                 "check every processed video wave for a DONE row without job evidence, then move the state aside")
    else:
        ctx.run()
    if ctx.ws_on and st["stop"] and not ctx._audited and st["stop"] not in WS_NO_STOP_AUDIT:
        # Codex r1 H2: the rounds run no full QC under the flag, so a run that stops still gets its one full audit; a
        # regression goes back to PENDING (final_audit's own rules) for the resumed run, never resent by this one
        ctx.final_audit()
    if ctx.ws_on:
        _write_wall_breakdown(ctx, started_at)
    # DONE gate: every item PASS, a clean full audit, clear custody everywhere, nothing held, no stop
    items = {"stills": {i: it["status"] for i, it in st["stills"].items()},
             "video": {s: it["status"] for s, it in st["video"].items()}}
    fa = st.get("final_audit") or {}
    not_clear: List[str] = []
    why_open: Dict[str, str] = {}   # S7 (D14): the reason each job is not clear, so CUSTODY_OPEN names its cause
    if not st["stop"]:
        why_open = ctx.custody_open()
        not_clear = list(why_open)
    all_pass = all(v == "PASS" for k in items.values() for v in k.values())
    audit_ok = (fa.get("rc") == 0 and not fa.get("scoped") and not fa.get("regressed")) or not st["video"] \
        or not any(v == "PASS" for v in items["video"].values())
    signed = {r.get("id") for r in ctx._approval_rows() if r.get("kind") == "still"}
    unsigned = sorted(i for i, v in items["stills"].items() if v == "PASS" and i not in signed)   # F5
    code = st["stop"] or ("DONE" if all_pass and audit_ok and not not_clear and not st["held"] and not unsigned else "")
    if not code:
        code = "CUSTODY_OPEN" if not_clear or st["held"] else ("APPROVAL_MISSING" if unsigned else (
            "FINAL_AUDIT_FAILED" if all_pass else "ITEMS_FLAGGED"))
        ctx.attention(code, [i for k in items.values() for i, v in k.items() if v != "PASS"] or not_clear,
                      "not every item is PASS with a clean audit and clear custody; see autopilot_state.json"
                      + (f" (custody: {', '.join(f'{j} {w}' for j, w in list(why_open.items())[:6])})"
                         if why_open else ""))
    elif code == "DONE":
        ctx.attention("DONE", [], f"{sum(len(k) for k in items.values())} items PASS; final audit rc {fa.get('rc')}")
    kept_rows = (st.get("still_continuity") or {}).get("advisory_kept") or {}
    sc_kept = {"count": len(kept_rows), "ids": sorted(kept_rows),
               "why": {k: f"{v.get('cause')}: {v.get('reason')}"[:200] for k, v in kept_rows.items()}} if kept_rows else {}
    if sc_kept:
        ctx.attention("SC_ADVISORY_SUMMARY", sc_kept["ids"], f"{sc_kept['count']} keyframes sent to video without a "
                      f"continuity PASS (still_continuity_advisory_v1); reasons in autopilot_state.json")
    ctx.save()
    out = {"ok": code == "DONE", "code": code, "run_id": rid, "state_path": str(D / "autopilot_state.json"),
           "rounds": st["round"], "sends": st["sends"], "items": items, "final_audit_rc": fa.get("rc"),
           "final_audit": fa or None, "held": sorted(ctx._held_ids()), "custody_open": not_clear,
           **({"custody_why": why_open} if why_open else {}),   # S7: only when custody is open (output unchanged otherwise)
           **({"still_continuity_advisory": sc_kept} if sc_kept else {}),   # WP-C advisory (output unchanged otherwise)
           "stop_reason": st.get("stop_reason", ""), "attention": str(ctx.attn_path)}
    return out, 0 if code == "DONE" else 1
