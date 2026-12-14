#!/usr/bin/env python3
r"""
Muse Studio Unified CLI (End-to-End Headless Filmmaking Orchestrator)
Chạy từ `d:\Muse`: `python -m muse_studio.cli <command> ...`
Commands:
  accounts-import   Nhập danh sách tài khoản từ file hoặc chuỗi
  accounts-verify   Đăng nhập & xác thực headless toàn bộ Pool tài khoản
  compile           Biên dịch Story Bible + Beats -> shots_manifest.json & CSV
  preflight         Tiền kiểm toàn bộ Story Bible, Keyframes & 180-axis Prompt
  keyframes         Dry run (--simulate) of keyframe generation; real sends: pool_runner keyframes
  package           Đóng gói các shot chưa xong thành batch <= 6 shots
  qc-audit          Hậu kiểm 5-Gate tất cả clips hiện có & lưu qc_audit_report.json
  promote-take      Promote a self-reviewed passing take into the canonical clip/strip/audit
  run-pool          Điều phối Headless đa tài khoản chạy đủ toàn bộ phim + tự retry lỗi
  assemble          Hậu kỳ 1080p @ 24fps, Tag nhân vật, Hòa âm 4 tầng & EBU R128 2-Pass
  job-dir           Build <film_project>/jobs/<batch_id> from a lane batch_request.json (deterministic, sends nothing)
"""

try:
    from . import _runtime_bootstrap  # must stay the first statement: verifies the runtime tree before core imports
except ImportError:
    import _runtime_bootstrap  # dual-import fallback (script run / muse_studio dir on sys.path)

import argparse
import copy
import hashlib
import importlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

# `run-pool` is the real send path: verify the data marker before `core.config` (imported below) creates anything.
# Process-level check on the command line; main() repeats it for in-process callers. Lane mode is refused in main().
if __name__ == "__main__" and sys.argv[1:2] == ["run-pool"] and not _runtime_bootstrap.lane_mode():
    _runtime_bootstrap.require_data_marker()

_LAZY_CORE: Dict[str, Tuple[str, str]] = {
    "AccountManager": ("account_manager", "AccountManager"),
    "AnimaticBuilder": ("animatic_builder", "AnimaticBuilder"),
    "BatchPackager": ("batch_packager", "BatchPackager"),
    "ShotItem": ("batch_packager", "ShotItem"),
    "PROJECTS_DIR": ("config", "PROJECTS_DIR"),
    "DeliveryPackager": ("delivery_packager", "DeliveryPackager"),
    "QC_ENGINE_VERSION": ("film_qc_engine", "QC_ENGINE_VERSION"),
    "FilmQCEngine": ("film_qc_engine", "FilmQCEngine"),
    "send_halt": ("send_halt", ""),
    "_scene_review": ("scene_row_review", ""),
    "_still_presence": ("still_presence", ""),
    "_take_review": ("take_review", ""),
    "_take_verdict": ("take_verdict", ""),
    "_trim_quality": ("trim_quality", ""),
    "_native_audio": ("native_audio", ""),
    "stage_timings": ("stage_timings", ""),
    "GenerationFailedException": ("headless_muse_client", "GenerationFailedException"),
    "HeadlessMuseClient": ("headless_muse_client", "HeadlessMuseClient"),
    "QuotaExceededException": ("headless_muse_client", "QuotaExceededException"),
    "SessionInvalidException": ("headless_muse_client", "SessionInvalidException"),
    "KeyframeComposer": ("keyframe_composer", "KeyframeComposer"),
    "director_wiring": ("director_wiring", ""),
    "framing_gate": ("framing_gate", ""),
    "kf_face_check": ("kf_face_check", ""),
    "kf_staging": ("kf_staging", ""),
    "WaveInFlightError": ("design_check", "WaveInFlightError"),
    "resolve_paths": ("design_check", "resolve_paths"),
    "LeaseRegistry": ("lane_leases", "LeaseRegistry"),
    "MasterAssembler": ("master_assembler", "MasterAssembler"),
    "NO_FINGERPRINT": ("autoprod_orchestrator", "NO_FINGERPRINT"),
    "SessionConflictError": ("autoprod_orchestrator", "SessionConflictError"),
    "SessionLock": ("autoprod_orchestrator", "SessionLock"),
    "_render_fingerprint": ("autoprod_orchestrator", "_render_fingerprint"),
    "_write_json_atomic": ("autoprod_orchestrator", "_write_json_atomic"),
    "current_render_fingerprints": ("autoprod_orchestrator", "current_render_fingerprints"),
    "resolve_eval_shot": ("autoprod_orchestrator", "resolve_eval_shot"),
    "stale_audit_shots": ("autoprod_orchestrator", "stale_audit_shots"),
    "BATCH_FINGERPRINTS_FILE": ("parallel_pool_engine", "BATCH_FINGERPRINTS_FILE"),
    "ParallelPoolEngine": ("parallel_pool_engine", "ParallelPoolEngine"),
    "ScreenplayCompiler": ("screenplay_compiler", "ScreenplayCompiler"),
    "SRTNormalizer": ("srt_normalizer", "SRTNormalizer"),
}
_LAZY_STDLIB: Dict[str, Tuple[str, str]] = {
    "asyncio": ("asyncio", ""),
    "ThreadPoolExecutor": ("concurrent.futures", "ThreadPoolExecutor"),
}


def _lazy(name: str) -> Any:
    """Resolve a lazily imported CLI dependency, honoring module-level monkeypatches in ``globals()``."""
    g = globals()
    if name in g:
        return g[name]
    if name in _LAZY_STDLIB:
        mod_name, attr = _LAZY_STDLIB[name]
        mod = importlib.import_module(mod_name)
        val = getattr(mod, attr) if attr else mod
        g[name] = val
        return val
    if name in _LAZY_CORE:
        submod, attr = _LAZY_CORE[name]
        pkg = __package__
        if pkg:
            try:
                mod = importlib.import_module(f".core.{submod}", package=pkg)
            except ImportError:
                here = str(Path(__file__).resolve().parent)
                if here not in sys.path:
                    sys.path.insert(0, here)
                mod = importlib.import_module(f"core.{submod}")
        else:
            here = str(Path(__file__).resolve().parent)
            if here not in sys.path:
                sys.path.insert(0, here)
            mod = importlib.import_module(f"core.{submod}")
        val = getattr(mod, attr) if attr else mod
        g[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __getattr__(name: str) -> Any:
    if name in _LAZY_CORE or name in _LAZY_STDLIB:
        return _lazy(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _load_manifest_and_bible(project_dir: Path) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    manifest_p = project_dir / "shots_manifest.json"
    if not manifest_p.exists():
        raise FileNotFoundError(f"Chưa có {manifest_p}. Hãy chạy lệnh `compile` trước.")
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    sb_p = project_dir / "story_bible.json"
    bible = json.loads(sb_p.read_text(encoding="utf-8")) if sb_p.exists() else None
    return manifest, bible


def _clip_integrity_bad(clip: Path, qc_rec: Optional[Dict[str, Any]] = None) -> bool:
    """True when a batch clip failed (or fails) its receipt SHA-256: listed in the batch's `integrity_failed.json`,
    quarantined, or its content differs from the receipt (older batches unpacked before quarantine existed). A
    canonical copy (`<project>/verified_clips/<sid>.mp4`) is judged through its audit record `qc_rec`: the copy's SHA
    must match the recorded one and the source batch clip must pass this same check."""
    BatchPackager = _lazy("BatchPackager")
    clip = Path(clip)
    bdir = _batch_dir_of(clip)
    if bdir is None:
        if BatchPackager.clip_currently_excluded(clip, qc_rec):
            return True
        for key in ("clip_path", "source_clip_path"):  # the source batch clip, and the recorded provenance of a copy
            src = qc_rec.get(key) if isinstance(qc_rec, dict) else None
            if src and _batch_dir_of(Path(src)) is not None and _clip_integrity_bad(Path(src)):
                return True
        return False
    list_ok, excluded = BatchPackager.read_integrity_failed(bdir)
    if not list_ok:
        return True  # the exclusion list exists but cannot be read or has a bad schema: fail closed
    if clip.name in excluded:
        return True
    if not clip.exists():
        return (bdir / "integrity_failed" / clip.name).exists()
    want = BatchPackager.receipt_sha_by_file(clip.parent).get(clip.stem)
    return bool(want) and _file_sha256(clip) != want


MIN_CLIP_BYTES = 100 * 1024  # smaller files are treated as truncated/corrupt and never become candidates


def _discover_all_clip_candidates(
    project_dir: Path,
    manifest: Dict[str, Any],
    prefer_canonical: bool = True,
) -> Dict[str, List[Path]]:
    """Thu thập toàn bộ ứng viên MP4 không trùng lặp cho mỗi `shot_id` theo thứ tự ưu tiên."""
    shots = manifest.get("shots", [])
    cand_map: Dict[str, List[Path]] = {}
    seen_resolved: Dict[str, set] = {}

    logged_small: Set[str] = set()

    def _add_candidate(sid: str, path: Path) -> None:
        if not path.exists():
            return
        size = path.stat().st_size
        if size < MIN_CLIP_BYTES:
            key = str(path.resolve())
            if key not in logged_small:
                logged_small.add(key)
                print(f"[!] clip skipped for shot {sid}: {path} is {size} bytes (< {MIN_CLIP_BYTES} bytes, "
                      "likely truncated or corrupt)", file=sys.stderr)
            return
        res_str = str(path.resolve())
        seen = seen_resolved.setdefault(sid, set())
        if res_str in seen:
            return
        seen.add(res_str)
        cand_map.setdefault(sid, []).append(path)

    def _scan_batch_dir(bdir: Path) -> None:
        vdir = bdir / "verified_clips"
        if not vdir.exists():
            return
        batch_manifest_json = next(iter(sorted(bdir.glob("*_manifest.json"))), None)
        slot_to_shot: Dict[str, str] = {}
        if batch_manifest_json:
            bm = json.loads(batch_manifest_json.read_text(encoding="utf-8"))
            for entry in bm.get("shots", []):
                if entry.get("slot_id") and entry.get("shot_id"):
                    slot_to_shot[entry["slot_id"]] = entry["shot_id"]
        if not batch_manifest_json:
            # A lane job batch (`BATCHES_V2/<job>/`) has no handoff manifest: its batch receipt names the shot of
            # each output file (`shot_01.mp4` -> `S15`). The receipt SHA is still checked by _clip_integrity_bad.
            try:
                receipt = json.loads((vdir / "batch_receipt.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                receipt = None
            items = receipt.get("shots") if isinstance(receipt, dict) else None
            known_ids = {s["shot_id"] for s in shots}
            for item in items if isinstance(items, list) else []:
                if isinstance(item, dict) and item.get("output_file") and item.get("shot_id") in known_ids:
                    slot_to_shot[Path(str(item["output_file"])).stem] = str(item["shot_id"])
        if not batch_manifest_json and not slot_to_shot:
            m_num = re.search(r"(\d+)$", bdir.name)
            if m_num:
                b_num = int(m_num.group(1))
                start_idx = (b_num - 1) * 6
                for slot_i in range(1, 7):
                    if start_idx + slot_i - 1 < len(shots):
                        slot_to_shot[f"shot_{slot_i:02d}"] = shots[start_idx + slot_i - 1]["shot_id"]

        for mp4 in sorted(vdir.glob("*.mp4")):
            stem = mp4.stem
            target_sid = slot_to_shot.get(stem)
            if not target_sid and any(s["shot_id"] == stem for s in shots):
                target_sid = stem
            if target_sid and not _clip_integrity_bad(mp4):
                _add_candidate(target_sid, mp4)

    def _scan_canonical() -> None:
        canonical_dir = project_dir / "verified_clips"
        if canonical_dir.exists():
            for s in shots:
                sid = s["shot_id"]
                _add_candidate(sid, canonical_dir / f"{sid}.mp4")

    def _scan_batches_v2() -> None:
        batches_v2_dir = project_dir / "BATCHES_V2"
        if batches_v2_dir.exists():
            for bdir in sorted(
                (p for p in batches_v2_dir.iterdir() if p.is_dir()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            ):
                _scan_batch_dir(bdir)

    if prefer_canonical:
        _scan_canonical()
        _scan_batches_v2()
    else:
        _scan_batches_v2()
        _scan_canonical()

    batches_dir = project_dir / "BATCHES"
    if batches_dir.exists():
        for bdir in sorted(p for p in batches_dir.iterdir() if p.is_dir()):
            _scan_batch_dir(bdir)

    return cand_map


def _discover_existing_clip_map(project_dir: Path, manifest: Dict[str, Any]) -> Dict[str, Path]:
    """Ánh xạ `shot_id -> path.mp4` ưu tiên `BATCHES_V2` (mới nhất) -> `verified_clips/` -> `BATCHES/`."""
    cand_map = _discover_all_clip_candidates(project_dir, manifest, prefer_canonical=False)
    return {sid: paths[0] for sid, paths in cand_map.items() if paths}


def sync_project_to_web_ui(
    project_dir: Path,
    project_id: Optional[str] = None,
) -> Optional[Path]:
    """Đồng bộ tiến độ dự án `shots_manifest.json` & `qc_audit_report.json` lên Web UI Muse Studio."""
    PROJECTS_DIR = _lazy("PROJECTS_DIR")
    project_dir = Path(project_dir)
    if project_id is None:
        try:
            if project_dir.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
                return None
        except Exception:
            pass
        if project_dir.name == "BLACK_PILOT_EXTENDED_FEATURE_FILM":
            project_id = "proj_black_pilot_160"
        else:
            project_id = "proj_" + hashlib.md5(str(project_dir.resolve()).encode()).hexdigest()[:8]
    if not _qc_parallel_on(_read_bible_quiet(project_dir)):
        return _sync_project_to_web_ui_locked(project_dir, project_id, False)
    # qc_parallel_v1: projections of concurrent intakes run one at a time and each reads the report under this lock, so
    # a later projection never publishes an older report; project.json is replaced atomically. Never takes the project
    # lock (qc-audit calls this while holding it).
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(PROJECTS_DIR / f".{project_id}.ui.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + UI_SYNC_LOCK_WAIT_S
        while not _os_trylock(fd):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"UI projection lock of {project_id} busy for {UI_SYNC_LOCK_WAIT_S:.0f}s")
            time.sleep(0.2)
        try:
            return _sync_project_to_web_ui_locked(project_dir, project_id, True)
        finally:
            _os_unlock(fd)
    finally:
        os.close(fd)


def _sync_project_to_web_ui_locked(project_dir: Path, project_id: str, atomic: bool) -> Optional[Path]:
    PROJECTS_DIR = _lazy("PROJECTS_DIR")
    manifest_p = project_dir / "shots_manifest.json"
    if not manifest_p.exists():
        raise FileNotFoundError(f"Chưa có {manifest_p}")
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))

    audit_p = project_dir / "qc_audit_report.json"
    passed_clips: Dict[str, str] = {}
    if audit_p.exists():
        _audit = json.loads(audit_p.read_text(encoding="utf-8"))
        _recs = _audit.get("per_shot_qc") or {}
        passed_clips = {
            sid: p for sid, p in (_audit.get("passed_clips") or {}).items()
            if not (p and _clip_integrity_bad(Path(p), _recs.get(sid)))
        }

    dest_dir = PROJECTS_DIR / project_id
    clips_dir = dest_dir / "clips"
    refs_dir = dest_dir / "refs"
    clips_dir.mkdir(parents=True, exist_ok=True)
    refs_dir.mkdir(parents=True, exist_ok=True)

    min_free_gb = float(os.environ.get("STUDIO_UI_SYNC_MIN_FREE_GB", "4.0") or "4.0")

    def _mirror_media(src: Path, dst: Path) -> Path:
        if src.resolve() == dst.resolve():
            return dst
        if dst.exists():
            try:
                ds, ss = dst.stat(), src.stat()
                if ds.st_size == ss.st_size and (ds.st_ino == ss.st_ino or abs(ds.st_mtime_ns - ss.st_mtime_ns) < 2_000_000_000):
                    return dst
            except Exception:
                pass
            dst.unlink()
        try:
            os.link(src, dst)
            return dst
        except Exception:
            pass
        try:
            os.symlink(src, dst)
            return dst
        except Exception:
            pass
        try:
            if shutil.disk_usage(dst.parent).free < int(min_free_gb * (1024 ** 3)):
                return src
        except Exception:
            pass
        shutil.copy2(src, dst)
        return dst

    now_iso = datetime.now().isoformat()
    ui_shots: List[Dict[str, Any]] = []
    completed = 0
    for idx, s in enumerate(manifest.get("shots", []), start=1):
        sid = s["shot_id"]
        cpath = passed_clips.get(sid)
        is_done = bool(cpath and Path(cpath).exists())
        ui_clip_path: Optional[str] = None
        if is_done and cpath:
            completed += 1
            mirrored_clip = _mirror_media(Path(cpath), clips_dir / f"{sid}.mp4")
            ui_clip_path = str(mirrored_clip)

        ui_refs: List[str] = []
        ff = s.get("first_frame_path")
        if ff and Path(ff).exists():
            ff_p = Path(ff)
            mirrored_ref = _mirror_media(ff_p, refs_dir / ff_p.name)
            ui_refs = [str(mirrored_ref)]

        ui_shots.append({
            "id": sid,
            "order": s.get("order", idx),
            "prompt": s.get("compiled_prompt", ""),
            "dialogue": s.get("dialogue"),
            "reference_images": ui_refs,
            "status": "COMPLETED" if is_done else "PENDING",
            "assigned_account": None,
            "progress": 100 if is_done else 0,
            "output_clip": ui_clip_path,
            "last_frame_path": None,
            "error": None,
            "updated_at": now_iso,
        })

    proj_file = dest_dir / "project.json"
    prev_created = now_iso
    if proj_file.exists():
        try:
            prev_created = json.loads(proj_file.read_text(encoding="utf-8")).get("created_at", now_iso)
        except Exception:
            pass

    proj_data = {
        "id": project_id,
        "name": manifest.get("project_title") or project_dir.name,
        "mode": "batch_parallel",
        "status": "COMPLETED" if completed == len(ui_shots) and ui_shots else ("PAUSED" if completed > 0 else "IDLE"),
        "created_at": prev_created,
        "updated_at": now_iso,
        "shots": ui_shots,
        "total_shots": len(ui_shots),
        "completed_shots": completed,
    }
    if atomic:
        _qc_write_json_shared(proj_file, proj_data)
    else:
        proj_file.write_text(json.dumps(proj_data, indent=2, ensure_ascii=False), encoding="utf-8")
    return proj_file


def cmd_accounts_import(args) -> int:
    AccountManager = _lazy("AccountManager")
    mgr = AccountManager()
    raw = Path(args.source).read_text(encoding="utf-8") if Path(args.source).exists() else args.source
    res = mgr.bulk_import_accounts(raw)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_accounts_verify(args) -> int:
    AccountManager = _lazy("AccountManager")
    LeaseRegistry = _lazy("LeaseRegistry")
    send_halt = _lazy("send_halt")
    mgr = AccountManager()
    accounts = mgr.list_accounts()
    if args.account_id:
        accounts = [a for a in accounts if a["id"] == args.account_id]
    else:
        # A bulk verify opens every profile: leave accounts held by a production lane alone.
        leased = LeaseRegistry().live_leases()
        for a in accounts:
            if a["id"] in leased:
                print(f"[*] Bỏ qua {a['id']}: đang thuộc lane {leased[a['id']].get('lane_id')}")
        accounts = [a for a in accounts if a["id"] not in leased]
    results = {}
    for acc in accounts:
        aid = acc["id"]
        print(f"[*] Xác thực headless {aid} ({acc.get('email') or acc.get('name')})...")
        results[aid] = mgr.auto_login_and_verify(aid)
        usage_summary = (results[aid].get("usage_info") or {}).get("summary")
        extra = f" | Hạn mức: {usage_summary}" if usage_summary else ""
        print(f"    -> {results[aid].get('status')}: {results[aid].get('message')}{extra}")
        if results[aid].get("status") == "BLOCKED":
            # Stop at the first block: no further account touches Muse; the halt is machine-wide (the login
            # detector already published it; publishing again is a no-op that keeps the first record).
            info = send_halt.halt_info(Exception(results[aid].get("message") or "BLOCKED at login"), aid, "LOGIN")
            send_halt.publish_halt(info)
            send_halt.finish_publication()
            print(send_halt.halted_line(info), file=sys.stderr)
            return send_halt.HALTED_EXIT_CODE
    ready_count = sum(1 for r in results.values() if r.get("status") == "READY")
    print(f"[+] Tổng kết Pool: {ready_count}/{len(results)} tài khoản READY.")
    return 0 if ready_count > 0 else 1


def cmd_accounts_onboard(args) -> int:
    """One account's login check and Muse onboarding with stored cookies only (no password, no mail code), for
    ``afp-film lane accounts onboard``. The last line is a JSON object naming the account id and nothing personal."""
    AccountManager = _lazy("AccountManager")
    LeaseRegistry = _lazy("LeaseRegistry")
    send_halt = _lazy("send_halt")
    mgr = AccountManager()
    aid = args.account_id

    def done(status: str, code: str = "", onboarding: str = "unknown", rc: int = 1) -> int:
        print(json.dumps({"account_id": aid, "status": status, "code": code, "onboarding": onboarding}))
        return rc

    if not mgr.get_account(aid):
        return done("ERROR", "ACCOUNT_UNKNOWN")
    if aid in LeaseRegistry().live_leases():
        return done("SKIPPED", "LEASED", rc=0)
    res = mgr.auto_login_and_verify(aid, cookies_only=True)
    status = str(res.get("status") or "ERROR")
    if status == "BLOCKED":
        info = send_halt.halt_info(Exception(res.get("message") or "BLOCKED at login"), aid, "LOGIN")
        send_halt.publish_halt(info)
        send_halt.finish_publication()
        done("BLOCKED")
        print(send_halt.halted_line(info), file=sys.stderr)
        return send_halt.HALTED_EXIT_CODE
    onboarding = str(res.get("onboarding") or "unknown")
    ok = status in ("READY", "COOLDOWN") and onboarding in ("none", "answered")
    return done(status, str(res.get("code") or ""), onboarding, 0 if ok else 1)


def cmd_accounts_redeem(args) -> int:
    AccountManager = _lazy("AccountManager")
    mgr = AccountManager()
    accounts = mgr.list_accounts()
    if args.account_id:
        accounts = [a for a in accounts if a["id"] == args.account_id]
    results = {}
    for acc in accounts:
        aid = acc["id"]
        print(f"[*] Nhập mã mời '{args.code}' cho {aid} ({acc.get('email') or acc.get('name')})...")
        res = mgr.redeem_invite_code(aid, args.code)
        results[aid] = res
        print(f"    -> {res.get('status')}: {res.get('message')}")
    ready_count = sum(1 for r in results.values() if r.get("status") == "READY")
    print(f"[+] Sau Redeem '{args.code}': {ready_count}/{len(results)} tài khoản READY.")
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0 if ready_count > 0 else 1


def cmd_compile(args) -> int:
    ScreenplayCompiler = _lazy("ScreenplayCompiler")
    WaveInFlightError = _lazy("WaveInFlightError")
    director_wiring = _lazy("director_wiring")
    kf_staging = _lazy("kf_staging")
    pdir = Path(args.project_dir)
    try:
        j_out, c_out, manifest = ScreenplayCompiler.compile_project_dir(
            project_dir=pdir,
            beats_path=Path(args.beats) if args.beats else None,
            audio_mode=args.audio_mode,
            strict_bible=not args.no_strict_bible,
            cinematic_cutaways=bool(getattr(args, "cinematic_cutaways", False)),
            prompt_style=getattr(args, "prompt_style", "default") or "default",
            allow_wave_conflict=bool(getattr(args, "allow_wave_conflict", False)),
            director_pass=getattr(args, "director_pass", None),
        )
    except WaveInFlightError as exc:
        print(f"[!] compile refused, nothing written: {exc}", file=sys.stderr)
        return 1
    except director_wiring.DirectorPassError as exc:
        print(f"[!] compile refused, director pass failed: {exc}", file=sys.stderr)
        return 1
    print(f"[+] Đã biên dịch {manifest['total_shots']} shots -> {j_out}")
    print(f"    CSV: {c_out}")
    if manifest["bible_warnings"]:
        print("[!] Bible warnings:", manifest["bible_warnings"])
    if manifest["coverage_warnings"]:
        print(f"[!] Coverage warnings ({len(manifest['coverage_warnings'])}):")
        for w in manifest["coverage_warnings"][:10]:
            print(f"    - {w}")
    for f in kf_staging.rekey_findings(list(manifest.get("shots") or [])):
        print(f"[!] {kf_staging.format_finding(f)}")
    if not getattr(args, "no_export_srt", False):
        _export_srt_after_compile(pdir)
    from muse_studio.core import stale_lock
    stale = stale_lock.compile_rows(pdir, Path(args.beats) if args.beats else None, getattr(args, "director_pass", None))
    for row in stale:
        print(f"[!] HARD {stale_lock.CODE}: {stale_lock.message(row)}", file=sys.stderr)
    return 6 if stale else 0


def cmd_unlock_stale(args) -> int:
    """D33: drop the still binding of the locked beats whose source changed (dry run unless --apply)."""
    from muse_studio.core import stale_lock

    try:
        rep = stale_lock.unlock(Path(args.project_dir), beat_ids=args.beats or None, apply=bool(args.apply),
                                beats_path=Path(args.beats_file) if args.beats_file else None)
    except (ValueError, OSError) as exc:
        print(f"[!] unlock-stale refused: {exc}", file=sys.stderr)
        return 1
    verb = "unlocked" if rep["applied"] else "would unlock"
    for row in rep["unlock"]:
        print(f"[+] {verb} {row['beat_id']} (changed: {', '.join(row['fields'])})")
    for bid, why in sorted(rep["blocked"].items()):
        print(f"[!] {bid} stays locked: {why}", file=sys.stderr)
    for bid in rep["not_stale"]:
        print(f"[i] {bid}: not a stale locked beat, nothing to do")
    for k, v in sorted(rep["kept"].items()):
        print(f"[i] binding kept for {k}: {v}")
    for p in rep["left_in_place"]:
        print(f"[!] outside assets/keyframes, left in place: {p}", file=sys.stderr)
    print(f"    {len(rep['dropped_bindings'])} binding(s) dropped, {len(rep['moved'])} still(s) "
          f"{'moved to' if rep['applied'] else 'would move to'} assets/{stale_lock.ARCHIVE_DIR}/")
    if rep["applied"] and rep["unlock"]:
        print("    next: compile, then redraw the stills (the keyframe step stamps each one it draws)")
    elif not rep["applied"] and rep["unlock"]:
        print("    dry run: nothing written; add --apply")
    return 1 if rep["blocked"] or (not rep["applied"] and rep["unlock"]) else 0


def _export_srt_after_compile(pdir: Path) -> None:
    """Best effort: save the adapted SRT in `<project>/final/`. Never fails the compile."""
    from muse_studio.core.srt_export import export_adapted_srt_with_count

    try:
        sb_p = pdir / "story_bible.json"
        bible = json.loads(sb_p.read_text(encoding="utf-8-sig")) if sb_p.exists() else None
        if not (isinstance(bible, dict) and bible.get("source_srt_path")):
            return
        out, n_cues = export_adapted_srt_with_count(pdir, prefer="manifest")
        print(f"[+] Adapted SRT -> {out} ({n_cues} cues)")
    except (ValueError, OSError) as exc:
        print(f"[!] export-srt skipped: {exc}", file=sys.stderr)


def cmd_export_srt(args) -> int:
    from muse_studio.core.srt_export import export_adapted_srt_with_count

    try:
        out, n_cues = export_adapted_srt_with_count(
            Path(args.project_dir),
            source_srt=Path(args.source_srt) if args.source_srt else None,
            name=args.name,
            prefer=args.prefer,
            out_dir=Path(args.out_dir) if args.out_dir else None,
        )
    except ValueError as exc:
        print(f"[!] export-srt: {exc}", file=sys.stderr)
        return 2
    print(f"[+] Adapted SRT -> {out} ({n_cues} cues)")
    return 0


def _resolve_srt_and_chapters(
    pdir: Path,
    bible: Optional[Dict[str, Any]],
    srt_arg: Optional[str] = None,
    chapters_arg: Optional[str] = None,
) -> Tuple[Optional[Path], Optional[Path]]:
    """Tìm file `.srt` và `chapters.txt` từ tham số CLI hoặc cấu hình `story_bible.json`."""
    def _pick(explicit: Optional[str], field: str) -> Optional[Path]:
        raw = explicit or ((bible or {}).get(field) if isinstance(bible, dict) else None)
        if not raw:
            return None
        p = Path(raw)
        return p if p.is_absolute() else (pdir / p)

    return _pick(srt_arg, "source_srt_path"), _pick(chapters_arg, "source_chapters_path")


def cmd_normalize_srt(args) -> int:
    SRTNormalizer = _lazy("SRTNormalizer")
    data = SRTNormalizer.normalize_srt_to_beats_skeleton(
        srt_path=Path(args.srt),
        chapters_path=Path(args.chapters) if args.chapters else None,
        window_s=float(args.window),
    )
    out_txt = json.dumps(data, indent=2, ensure_ascii=False)
    if args.output:
        out_p = Path(args.output)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(out_txt, encoding="utf-8")
        print(f"[+] Normalized {data['total_beats']} beat skeletons ({data['story_end_s']}s) -> {out_p}")
    else:
        print(out_txt)
    return 0


def _cmd_preprod_review(project_dir: Path, args) -> int:
    """Review gate after `preprod finish`: prepares lens tasks (exit 2), then applies one fix round (exit 0 / 6)."""
    try:
        from .core import preprod_review as rv
        from .core import preprod as pp
    except ImportError:  # pragma: no cover
        from core import preprod_review as rv
        from core import preprod as pp
    missing = [n for n in ("beats.json", "story_bible.json", "shots_manifest.json") if not (project_dir / n).is_file()]
    if missing:   # e.g. after a rejected `preprod finish`: say so instead of a FileNotFoundError traceback
        print(json.dumps({"success": False, "error": "REVIEW_INPUT_MISSING", "missing": missing,
                          "message": f"preprod review needs {', '.join(missing)} in {project_dir}; "
                                     "run `preprod finish` until it passes first"}, indent=2, ensure_ascii=False))
        return 1
    fa = {}
    rep_path = project_dir / "preprod_report.json"
    if rep_path.is_file():
        fa = (json.loads(rep_path.read_text(encoding="utf-8")).get("finish_args") or {})
    audio_mode = args.audio_mode or fa.get("audio_mode") or "native_drama"
    cutaways = args.cinematic_cutaways or bool(fa.get("cinematic_cutaways"))
    state = rv.review_dir(project_dir) / "review_state.json"
    if not args.code_only and (args.prepare or not state.is_file()):
        plan = rv.review_prepare(project_dir)
        print(f"[i] preprod review: wrote {len(plan['plan'])} lens tasks for {len(plan['chapters'])} chapters; "
              f"{len(plan['code_findings'])} code findings so far")
        print("    run one subagent per task (parallel), each writes only its answer file, then re-run `preprod review`")
        print(f"    tasks: {rv.review_dir(project_dir)}")
        return rv.EXIT_REVIEW_WAITING
    code, rep = rv.review_gate(project_dir, audio_mode=audio_mode, cinematic_cutaways=cutaways,
                               code_only=args.code_only)
    la = rep.get("lens_answers") or {}
    if rep.get("stale_lens"):
        print(f"[!] preprod review: beats or bible changed since the lens answers for {rep['stale_lens']['chapters']} "
              "were asked; those answers were set aside and their tasks rewritten")
    if code in (2, 3):
        print(f"[!] preprod review exit {code}: missing {la.get('missing', [])[:10]} "
              f"rejected {list((la.get('rejected') or {}).items())[:3]}")
    else:
        s = rep["summary"]
        tag = "[!]" if code else "[+]"
        print(f"{tag} preprod review exit {code}: HARD {s['hard']} (open {s['hard_open']}, fixed {s['hard_fixed']}), "
              f"WARN {s['warn']}; classes {s['hard_by_class']}; review {rep['phases_s']['review_total']} s")
        if code:
            print("    keyframes are BLOCKED until the open HARD findings are fixed (see PREPROD_REVIEW.md)")
    print(f"    report: {project_dir / 'PREPROD_REVIEW.md'}")
    return code


def cmd_preprod(args) -> int:
    """Fast pre-production: prepare tasks -> (LLM fan-out) -> finish. Prints a short summary only."""
    try:
        from .core import preprod as pp
    except ImportError:  # pragma: no cover
        from core import preprod as pp
    project_dir = Path(args.project_dir).resolve()
    if args.preprod_cmd == "auto":
        try:
            from .core import preprod_director as pdir
        except ImportError:  # pragma: no cover
            from core import preprod_director as pdir
        code, info = pdir.auto_step(project_dir, srt=Path(args.srt) if args.srt else None, force=args.force,
                                    audio_mode=args.audio_mode, cinematic_cutaways=args.cinematic_cutaways,
                                    wave_size=args.wave_size, director=args.director,
                                    max_rounds=args.max_rounds,
                                    fresh=args.fresh)
        if code == pdir.EXIT_WAIT:
            for line in pdir.wait_lines(info):
                print(line)
        else:
            print(info["summary"])
        return code
    if args.preprod_cmd == "prepare":
        project_dir.mkdir(parents=True, exist_ok=True)
        man = pp.prepare(project_dir, Path(args.srt).resolve(),
                         chapters_path=Path(args.chapters).resolve() if args.chapters else None,
                         chunk_segments=int(args.chunk_segments), title=args.title,
                         target_minutes=args.target_minutes)
        print(f"[+] preprod prepare: {man['segments_total']} segments, {man['words_total']} words, "
              f"{len(man['chunks'])} chunks, {len(man['chapters'])} chapters in {man['prepare_s']} s")
        for line in pp.chapter_summary_lines(man["chapters"]):
            print(f"    {line}")
        print(f"    chapter files: {pp.preprod_dir(project_dir) / 'chapters'}")
        if args.target_minutes:
            print(f"    condense tasks (one per chapter): {pp.preprod_dir(project_dir) / 'tasks'}/condense_*_task.md; "
                  f"then `preprod condense-apply`")
            if man.get("shot_budget"):
                print(f"    {pp.shot_budget_line(man['shot_budget'])}")
        if man.get("overlap_splits"):
            print(f"    WARN OVERLAP_SPEAKER_SPLIT: {len(man['overlap_splits'])} overlapping cue(s) split off, speaker "
                  f"unconfirmed (check who says each): {', '.join(man['overlap_splits'][:8])}")
        print(f"    bible task : {man['bible']['task']}")
        print(f"    chunk tasks: {pp.preprod_dir(project_dir) / 'tasks'} (answers -> {pp.preprod_dir(project_dir) / 'answers'})")
        return 0
    if args.preprod_cmd == "condense-apply":
        rep = pp.apply_condense(project_dir, tolerance=float(args.tolerance))
        if not rep["ok"]:
            print(f"[!] preprod condense-apply: re-run only {', '.join(rep['rerun'])}")
            for cid, errs in rep["errors"].items():
                print(f"    {cid}: {errs[0]}")
            return 3
        print(f"[+] preprod condense-apply: kept {rep['segments_kept']}/{rep['segments_full']} segments, "
              f"est {rep['kept_est_s']:.0f} s vs target {rep['target_s']:.0f} s; {rep['chunks']} chunks")
        for r in rep["chapters"]:
            flag = "" if r["within_tolerance"] else "  <-- off budget"
            print(f"    {r['chapter_id']}: kept {r['kept']}/{r['of']}, {r['kept_est_s']:.0f} s "
                  f"(budget {r['budget_s']:.0f} s, {r['off_pct']:+.0f}%){flag}")
        return 0
    if args.preprod_cmd == "axis":
        from .core import preprod_axis as ax
        if not args.check:
            inj = ax.inject_axis(project_dir)
            print(f"[i] preprod axis: {inj['status']} ({inj['changed']}/{inj['tasks']} chunk briefs changed)")
        rep = ax.verify_briefs(project_dir)
        if rep["ok"]:
            print("[+] preprod axis: every chunk brief carries the bible screen axis")
            return 0
        print(f"[!] preprod axis: {len(rep['problems'])} brief problem(s)")
        for pr in rep["problems"][:10]:
            print(f"    {pr['task']}: {pr['problem']}")
        return 5
    if args.preprod_cmd == "waves":
        try:
            cp = pp.plan_waves(project_dir, args.stage, args.wave_size, limit_hit=args.limit_hit)
        except (FileNotFoundError, ValueError) as exc:
            print(f"[!] preprod waves: {exc}")
            return 2
        if cp["stage"] == "chunks":
            from .core import preprod_axis as ax
            bad = ax.verify_briefs(project_dir)
            if not bad["ok"] and cp["next_wave"] and cp["next_wave"]["wave"] != "bible":
                print(f"[!] preprod waves: chunk briefs lack the bible screen axis ({bad['problems'][0]['problem']}); "
                      "run `preprod axis` before starting agents")
                return 5
        print(f"[i] preprod waves ({cp['stage']}, wave size {cp['wave_size']}): done {len(cp['done'])}, "
              f"pending {len(cp['pending'])}, waves left {len(cp['waves'])}; checkpoint {pp.preprod_dir(project_dir) / 'checkpoint.json'}")
        if cp.get("usage_limit"):
            print(f"    usage limit hit at {cp['usage_limit']['hit_at']}: wait for the reset, then re-run this command")
        nxt = cp["next_wave"]
        if nxt:
            print(f"    next wave {nxt['wave']}: {', '.join(nxt['units'])} (start only these agents, then re-run `preprod waves`)")
            for t in nxt["tasks"]:
                print(f"      task {t['task']}")
            return 1
        print("    nothing pending for this stage")
        return 0
    if args.preprod_cmd == "status":
        st = pp.status(project_dir)
        counts: Dict[str, int] = {}
        for row in st["tasks"]:
            counts[row["state"]] = counts.get(row["state"], 0) + 1
        print(f"[i] preprod status: {st['chunks']} chunks, {st['segments']} segments; "
              + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        for row in st["tasks"]:
            if row["state"] != "answered":
                print(f"    {row['task']}: {row['state']} {('- ' + row['errors'][0]) if row['errors'] else ''}")
        return 0
    if args.preprod_cmd == "review":
        return _cmd_preprod_review(project_dir, args)
    code, rep = pp.finish(project_dir, audio_mode=args.audio_mode, cinematic_cutaways=args.cinematic_cutaways,
                          force=args.force,
                          flag_overrides={"muse_request_10s": getattr(args, "request_10s", None),
                                          "director_pass": getattr(args, "director_pass", None)})
    val = rep.get("validation", {})
    if code in (2, 3):
        print(f"[!] preprod finish exit {code}: re-run only {', '.join(val.get('rerun', []))}")
        for name, errs in list((val.get("rejected") or {}).items())[:10]:
            print(f"    {name}: {errs[0]}{f' (+{len(errs) - 1} more)' if len(errs) > 1 else ''}")
    elif code == 4:
        cov = rep.get("coverage", {})
        print(f"[!] preprod finish exit 4: coverage hole, missing {cov.get('missing_ids', [])[:10]} "
              f"text {cov.get('text_missing_ids', [])[:10]}")
    elif code == 5:
        print(f"[!] preprod finish exit 5: {rep.get('error')}")
    elif code == 6:
        from muse_studio.core import stale_lock
        print(f"[!] preprod finish exit 6: {len(rep.get('stale_locked_beats') or [])} locked beat(s) keep stale staging "
              f"(files written; {stale_lock.CODE} is HARD)")
        for row in rep.get("stale_locked_beats") or []:
            print(f"    HARD {stale_lock.CODE}: {stale_lock.message(row)}")
    else:
        c = rep["counts"]
        print(f"[+] preprod finish: {c['beats']} beats -> {c['shots']} shots; {c['characters']} characters, "
              f"{c['locations']} locations, {c['props']} props; levels {rep['levels_final']} "
              f"(before restage {rep['levels_before_restage']}); finish {rep['phases_s']['finish_total']} s")
    print(f"    report: {project_dir / 'preprod_report.json'}")
    return code


def cmd_srt_audit(args) -> int:
    SRTNormalizer = _lazy("SRTNormalizer")
    target = Path(args.target)
    if target.is_dir():
        pdir = target
        manifest, bible = _load_manifest_and_bible(pdir)
        payload = manifest
    else:
        pdir = target.parent
        sb_p = pdir / "story_bible.json"
        bible = json.loads(sb_p.read_text(encoding="utf-8")) if sb_p.exists() else None
        payload = json.loads(target.read_text(encoding="utf-8"))

    srt_p, ch_p = _resolve_srt_and_chapters(pdir, bible, args.srt, args.chapters)
    if not srt_p or not srt_p.exists():
        raise FileNotFoundError(f"Không tìm thấy file SRT nguồn để kiểm định ({srt_p}).")

    rep = SRTNormalizer.audit_srt_coverage(srt_p, payload, chapters_path=ch_p)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep["passed"] else 1


def _keyframe_gate_errors(pdir: Path, manifest: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    """Keyframe gate: once `assets/keyframes/keyframes_index.json` exists, every shot's `first_frame_path` must be an
    existing file outside `assets/anchors` (compile silently falls back to an anchor / empty when a keyframe is
    missing). Returns (`PASS` | `FAIL` | `NO_INDEX`, HARD errors). No index -> check skipped."""
    if not (pdir / "assets" / "keyframes" / "keyframes_index.json").exists():
        return "NO_INDEX", []
    anchors_dir = os.path.normcase(str((pdir / "assets" / "anchors").resolve()))
    errors: List[Dict[str, Any]] = []
    for shot in manifest.get("shots") or []:
        sid = shot.get("shot_id", "?")
        ff = str(shot.get("first_frame_path") or "").strip()
        if not ff:
            errors.append({"shot_id": sid, "severity": "HARD", "error": "KEYFRAME_MISSING: first_frame_path is empty"})
            continue
        ff_p = Path(ff)
        if not ff_p.is_file():
            errors.append({"shot_id": sid, "severity": "HARD", "error": f"KEYFRAME_MISSING: file not found: {ff}"})
            continue
        resolved = os.path.normcase(str(ff_p.resolve()))
        if resolved == anchors_dir or resolved.startswith(anchors_dir + os.sep):
            errors.append({
                "shot_id": sid,
                "severity": "HARD",
                "error": f"FIRST_FRAME_IS_ANCHOR: first_frame_path is a character anchor, not a scene keyframe: {ff}",
            })
    return ("FAIL" if errors else "PASS"), errors


def cmd_framing_gate(args) -> int:
    """T2: report (or with ``--apply`` settle) every lead framing the take face gate cannot verify. Exit 1 when an
    UNRESOLVED item remains (or, without --apply, when anything is left to settle)."""
    framing_gate = _lazy("framing_gate")
    pdir = Path(args.project_dir)
    if args.apply:
        rep = framing_gate.apply_project(pdir)
        print(json.dumps({k: rep.get(k) for k in ("lead", "restaged", "marked", "unmarked", "unresolved", "frozen",
                                                  "written", "strict_face", "skipped")},
                         indent=2, ensure_ascii=False))
        for w in rep.get("warnings") or []:
            print(f"[!] {framing_gate.format_finding(w)}")
        return 1 if rep.get("unresolved") or rep.get("skipped") else 0
    try:
        data = json.loads((pdir / "beats.json").read_text(encoding="utf-8"))
        bible = json.loads((pdir / "story_bible.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[-] framing-gate: cannot read beats.json / story_bible.json: {type(exc).__name__}: {exc}")
        return 1
    beats = [b for b in (data.get("beats") if isinstance(data, dict) else data) or [] if isinstance(b, dict)]
    findings, summary = framing_gate.check(beats, bible, strict=True,
                                           frozen=framing_gate.frozen_beats(pdir, beats))
    for f in findings:
        print(f"[{'!' if f['severity'] == 'WARN' else '-'}] {framing_gate.format_finding(f)}")
    print(f"[+] framing-gate: lead={summary.get('lead')} counts={summary.get('counts')} "
          f"to settle={sum(1 for f in findings if f['severity'] == 'HARD')}")
    return 1 if any(f["severity"] == "HARD" for f in findings) else 0


def _strict_face_arg(args, bible: Optional[Dict[str, Any]]) -> bool:
    """T2: ``--strict-face`` / ``--no-strict-face`` win; else the film's ``story_bible.json`` ``face_gate.strict``;
    else strict (the default for lead video shots)."""
    framing_gate = _lazy("framing_gate")
    cli: Optional[bool] = True if getattr(args, "strict_face", False) else (
        False if getattr(args, "no_strict_face", False) else None)
    return framing_gate.strict_face(bible, cli)


def cmd_preflight(args) -> int:
    ScreenplayCompiler = _lazy("ScreenplayCompiler")
    FilmQCEngine = _lazy("FilmQCEngine")
    director_wiring = _lazy("director_wiring")
    framing_gate = _lazy("framing_gate")
    kf_staging = _lazy("kf_staging")
    kf_face_check = _lazy("kf_face_check")
    _scene_review = _lazy("_scene_review")
    _still_presence = _lazy("_still_presence")
    SRTNormalizer = _lazy("SRTNormalizer")
    pdir = Path(args.project_dir)
    manifest, bible = _load_manifest_and_bible(pdir)
    all_errors: List[Any] = []
    if bible:
        anchors_dir = pdir / "assets" / "anchors"
        b_errs = ScreenplayCompiler.validate_story_bible(bible, anchors_dir=anchors_dir, strict_files=True)
        for e in b_errs:
            all_errors.append({"shot_id": "STORY_BIBLE", "severity": "HARD", "error": e})

    ok_m, m_findings = FilmQCEngine.validate_manifest_preflight(manifest, bible=bible, project_dir=pdir)
    manifest_warnings: List[str] = []
    for mf in m_findings:
        if str(mf.get("severity") or "HARD").upper() == "WARN":
            manifest_warnings.append(f"{mf.get('shot_id') or '?'}: {mf.get('error') or ''}")
        else:
            all_errors.append(mf)

    keyframe_gate, kf_errors = _keyframe_gate_errors(pdir, manifest)
    all_errors.extend(kf_errors)

    # 3B: a pending or failed merge / director pass is an error, the pass's findings are warnings
    dp_errors, dp_warnings = director_wiring.preflight_items(pdir, bible)
    all_errors.extend(dp_errors)

    # T2: strict face is the default (film opt-out: story_bible face_gate.strict false; CLI flags win)
    strict_face = _strict_face_arg(args, bible)
    # the compiler drops lead_face_required: every shot check below reads it from the shot's beat
    flagged_shots = framing_gate.with_beat_flags(list((manifest or {}).get("shots") or []), framing_gate.load_beats(pdir))

    # WS-B: keyframe staging defects (axis words, framing vs opening_state, reverse OTS, prop-state key) before any still
    staging_warnings: List[str] = []
    if manifest and bible:
        for f in kf_staging.check(flagged_shots, bible):
            if f["severity"] == "HARD":
                all_errors.append({"shot_id": f.get("shot_id") or f.get("beat_id") or "KF_STAGING",
                                   "severity": "HARD", "error": f"{f['class']}: {f['finding']} | fix: {f['fix']}"})
            else:
                staging_warnings.append(kf_staging.format_finding(f))

    # T2 framing gate: every lead framing the face gate cannot verify must be settled (restaged when the face is
    # needed, else marked lead_face_required: false) before any still; HARD under strict face
    framing_warnings: List[str] = []
    framing_summary: Dict[str, Any] = {"skipped": "NO_MANIFEST_OR_BIBLE"}
    if manifest and bible:
        fg_findings, framing_summary = framing_gate.check_project_shots(list(manifest.get("shots") or []), bible, pdir,
                                                                        strict=strict_face)
        for f in fg_findings:
            if f["severity"] == "HARD":
                all_errors.append({"shot_id": f.get("shot_id") or f.get("beat_id") or "FRAMING_GATE",
                                   "severity": "HARD", "error": f"{f['class']}: {f['finding']} | fix: {f['fix']}"})
            else:
                framing_warnings.append(framing_gate.format_finding(f))

    # L69b: measure each lead shot's keyframe still with the take face gate (HARD under strict face, else WARN)
    face_warnings: List[str] = []
    face_summary: Dict[str, Any] = {"checked": 0, "weak": 0, "skipped": "NO_MANIFEST_OR_BIBLE"}
    if manifest and bible:
        try:
            face_findings, face_summary = kf_face_check.check_shots(
                list(manifest.get("shots") or []), bible, pdir, strict=strict_face)
        except Exception as exc:  # noqa: BLE001 - never let the WARN check break preflight; strict reports it
            face_findings, face_summary = [], {"checked": 0, "weak": 0, "rows": [],
                                               "skipped": f"ERROR: {type(exc).__name__}: {exc}"[:160]}
        for f in face_findings:
            if f["severity"] == "HARD":
                all_errors.append({"shot_id": f.get("shot_id") or "KF_FACE", "severity": "HARD",
                                   "error": f"{f['class']}: {f['finding']} | fix: {f['fix']}"})
            else:
                face_warnings.append(kf_staging.format_finding(f))
        # explicit --strict-face also refuses a lead shot whose still is not drawn yet; the default (T2) does not, so
        # preflight can run before stills (KEYFRAME_MISSING and the video spec's own strict check cover a missing still)
        unverified_summary = face_summary if getattr(args, "strict_face", False) else {
            **face_summary, "unmeasured": [u for u in face_summary.get("unmeasured") or []
                                           if not str(u).endswith(":NO_KEYFRAME")]}
        if strict_face and kf_face_check.unverified(unverified_summary):
            all_errors.append({"shot_id": "KF_FACE", "severity": "HARD",
                               "error": f"KF_LEAD_FACE_UNVERIFIED: strict face could not measure the keyframes "
                                        f"({kf_face_check.why_unverified(unverified_summary)}); opt out per film with "
                                        f"story_bible face_gate.strict false, or --no-strict-face"})

    # WP G8 (world_rules.gap_g8_v1, default OFF): who is in each still vs characters_present (measured mismatch = HARD;
    # what cannot be measured is UNKNOWN for the reviewer, never a pass)
    g8_presence: Optional[Dict[str, Any]] = None
    if manifest and bible and _scene_review.g8_enabled(bible):
        try:
            pres_findings, g8_presence = _still_presence.check_shots(list(manifest.get("shots") or []), bible, pdir)
        except Exception as exc:  # noqa: BLE001 - an unmeasurable still is UNKNOWN, never a crash or a pass
            pres_findings, g8_presence = [], {"checked": 0, "hard": 0, "unknown": 0, "rows": {},
                                              "skipped": f"ERROR: {type(exc).__name__}: {exc}"[:160]}
        for f in pres_findings:
            all_errors.append({"shot_id": f.get("shot_id") or "STILL_PRESENCE", "severity": "HARD",
                               "error": f"{f['class']}: {f['finding']} | fix: {f['fix']}"})

    srt_coverage: Optional[Dict[str, Any]] = None
    srt_p, ch_p = _resolve_srt_and_chapters(
        pdir,
        bible,
        getattr(args, "srt", None),
        getattr(args, "chapters", None),
    )
    if getattr(args, "no_srt_gate", False):
        srt_gate = "SKIPPED_BY_FLAG"
    elif srt_p and srt_p.exists():
        srt_coverage = SRTNormalizer.audit_srt_coverage(srt_p, manifest, chapters_path=ch_p)
        for e in srt_coverage.get("errors", []):
            all_errors.append({"shot_id": "SRT_COVERAGE", "severity": "HARD", "error": e})
        srt_gate = "FAIL" if srt_coverage.get("errors") else "PASS"
    else:
        srt_gate = "NO_SRT"

    # Failure-to-check guard: surface un-restaged RED generability shots in preflight (HARD when opted in).
    generability_red_warnings: List[str] = []
    if manifest and bible:
        try:
            from muse_studio.core import preprod as preprod_mod
        except ImportError:
            from core import preprod as preprod_mod
        strict_gen_red = bool((bible.get("world_rules") or {}).get("strict_generability_preflight_v1"))
        beats_by_id = framing_gate.load_beats(pdir)
        waived_ids: set = set()
        waivers_p = pdir / "preprod" / "review" / "waivers.json"
        if waivers_p.is_file():
            try:
                w_raw = json.loads(waivers_p.read_text(encoding="utf-8"))
                w_items = w_raw.get("waivers") if isinstance(w_raw, dict) else w_raw
                if isinstance(w_items, list):
                    for wi in w_items:
                        if isinstance(wi, dict):
                            for wk in ("shot_id", "beat_id", "target"):
                                if wi.get(wk):
                                    waived_ids.add(str(wi[wk]))
            except (OSError, ValueError):
                pass
        for sh in flagged_shots:
            sid = sh.get("shot_id") or sh.get("beat_id") or "UNKNOWN"
            bid = str(sh.get("beat_id") or "")
            src_b = beats_by_id.get(bid) if isinstance(beats_by_id, dict) else None
            cand_sh = dict(sh)
            if isinstance(src_b, dict):
                for bk in ("staging", "staging_plan", "pre_action", "opening_state", "generability_waiver", "generability"):
                    if bk not in cand_sh and bk in src_b:
                        cand_sh[bk] = src_b[bk]
            if "staging" not in cand_sh and isinstance(cand_sh.get("staging_plan"), dict):
                cand_sh["staging"] = cand_sh["staging_plan"]
            st_kind = (cand_sh.get("staging") or {}).get("kind") if isinstance(cand_sh.get("staging"), dict) else None
            if st_kind in ("omit", "state_insert"):
                continue
            if cand_sh.get("generability_waiver") or sid in waived_ids or (bid and bid in waived_ids):
                continue
            rated = preprod_mod.rate_shot(cand_sh, bible)
            carried_lvl = preprod_mod.rating_level(cand_sh.get("generability"))
            if rated.get("level") == "RED" or carried_lvl == "RED":
                reasons = ", ".join(r.get("family", "?") for r in rated.get("reasons") or () if r.get("level") == "RED")
                if not reasons and carried_lvl == "RED":
                    gen_obj = cand_sh.get("generability")
                    reasons = str(gen_obj.get("reason") or "carried RED") if isinstance(gen_obj, dict) else "carried RED"
                msg = f"GENERABILITY_RED_UNRESTAGED ({sid}): un-restaged RED action [{reasons or 'risk'}]"
                if strict_gen_red:
                    all_errors.append({"shot_id": sid, "severity": "HARD", "error": msg})
                else:
                    generability_red_warnings.append(msg)

    spatial_continuity_warnings: List[str] = []
    if manifest and bible and (bible.get("world_rules") or {}).get("spatial_continuity_v1") is True:
        try:
            from muse_studio.core import spatial_continuity as spatial_mod
        except ImportError:
            from core import spatial_continuity as spatial_mod
        for sf in spatial_mod.audit_spatial_continuity(flagged_shots, bible):
            s_msg = f"{sf['class']}: {sf['finding']}"
            if sf["severity"] == "HARD":
                all_errors.append({"shot_id": sf["shot_id"], "severity": "HARD", "error": s_msg})
            else:
                spatial_continuity_warnings.append(f"{sf['shot_id']}: {s_msg}")

    cov_warnings = list(manifest.get("coverage_warnings") or []) + manifest_warnings
    report_payload: Dict[str, Any] = {
        "passed": len(all_errors) == 0,
        "errors": all_errors,
        "warnings": cov_warnings,
        "kf_staging_warnings": staging_warnings,
        "kf_face_warnings": face_warnings,
        **({"generability_red_warnings": generability_red_warnings} if generability_red_warnings else {}),
        **({"spatial_continuity_warnings": spatial_continuity_warnings} if spatial_continuity_warnings else {}),
        "kf_face_check": {k: face_summary.get(k) for k in ("checked", "weak", "skipped", "unmeasured", "not_required")
                          + (("unverified_by_design",) if face_summary.get("unverified_by_design") else ())},
        "strict_face": strict_face,
        "framing_gate_warnings": framing_warnings,
        "framing_gate": {k: framing_summary.get(k) for k in ("lead", "counts", "skipped")},
        **({"director_pass_warnings": dp_warnings} if dp_warnings else {}),
        "srt_gate": srt_gate,
        "keyframe_gate": keyframe_gate,
    }
    if srt_coverage is not None:
        report_payload["srt_coverage"] = srt_coverage
    if g8_presence is not None:
        report_payload["still_presence"] = {
            **{k: g8_presence.get(k) for k in ("checked", "hard", "unknown", "skipped")},
            "unknown_rows": {sid: r.get("unknown") for sid, r in (g8_presence.get("rows") or {}).items() if r.get("unknown")}}

    from muse_studio.core.native_readiness import host_project, input_digest

    if host_project(pdir, bible or {}):

        report_payload["inputs_sha256"] = input_digest(pdir, manifest)
    report_p = pdir / "preflight_report.json"
    report_p.write_text(json.dumps(report_payload, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"[+] Preflight Report: {len(all_errors)} lỗi HARD | {len(cov_warnings)} cảnh báo DOP -> {report_p}")
    for item in all_errors[:15]:
        print(f"    [{item['severity']}] {item['shot_id']}: {item['error']}")
    for w in cov_warnings[:8]:
        print(f"    [DOP_WARNING] {w}")
    for w in staging_warnings[:8]:
        print(f"    [KF_STAGING_WARN] {w}")
    for w in framing_warnings[:8]:
        print(f"    [FRAMING_GATE_WARN] {w}")
    for w in dp_warnings[:8]:
        print(f"    [DIRECTOR_PASS_WARN] {w}")
    for w in generability_red_warnings[:8]:
        print(f"    [GENERABILITY_RED_WARN] {w}")
    for w in face_warnings[:8]:
        print(f"    [KF_FACE_WARN] {w}")
    if face_summary.get("skipped") and face_summary.get("skipped") != "NO_LEAD":
        print(f"    [KF_FACE_SKIPPED] keyframe face check did not run: {face_summary['skipped']}")
    return 0 if len(all_errors) == 0 else 1


def _resolve_keyframes_lane(args):
    """Same lane resolution as `pool_runner`: `--lane`, else an open `<project_dir>/lane.json`."""
    try:
        from .pool_runner import _resolve_lane
    except ImportError:
        from pool_runner import _resolve_lane
    return _resolve_lane(args)


POOL_KEYFRAMES_CMD = "python -m muse_studio.pool_runner keyframes <project_dir> [--include-setups] [--include-turnarounds]"


def cmd_keyframes(args) -> int:
    AccountManager = _lazy("AccountManager")
    LeaseRegistry = _lazy("LeaseRegistry")
    HeadlessMuseClient = _lazy("HeadlessMuseClient")
    asyncio = _lazy("asyncio")
    KeyframeComposer = _lazy("KeyframeComposer")
    pdir = Path(args.project_dir)
    if not args.simulate:
        # One production send path: the pool engine (keyframe ledger, machine-wide halt, leases, failover).
        print(json.dumps({
            "status": "REFUSED_USE_POOL_RUNNER",
            "message": "cli keyframes only runs with --simulate. Real keyframe sends go through the pool: "
                       + POOL_KEYFRAMES_CMD.replace("<project_dir>", str(pdir)),
        }, indent=2, ensure_ascii=False))
        return 2
    mgr = AccountManager()
    lane = _resolve_keyframes_lane(args)
    if lane is not None:
        # A lane uses its own leased accounts only (never another lane's, never a bulk verify of the pool).
        held = lane.renew()
        if args.simulate:
            ready_ids = sorted(a for a in held if a.startswith("sim_acc_"))
            if not ready_ids:
                ready_ids = [f"sim_acc_{i:02d}" for i in range(1, max(1, len(held)) + 1)]
        else:
            ready = {a["id"] for a in mgr.list_accounts() if a.get("status") == "READY"}
            ready_ids = sorted(a for a in held if a in ready)
        if not ready_ids:
            print(json.dumps({
                "status": "BLOCKED_NO_LANE_ACCOUNTS",
                "lane": lane.report(),
                "message": f"Lane {lane.lane_id} holds no READY account; renew or reopen the lane first.",
            }, indent=2, ensure_ascii=False))
            return 2
    else:
        leased = LeaseRegistry().live_leases()  # never touch accounts held by a production lane
        if args.simulate:
            ready_ids = ["sim_acc_01"]  # a dry run never selects a real account
        else:
            return 2  # unreachable: a real run was refused above

    client = HeadlessMuseClient(mgr)
    rep = asyncio.run(
        KeyframeComposer.generate_and_verify_keyframes(
            project_dir=pdir,
            account_ids=ready_ids,
            client=client,
            simulate=args.simulate,
            include_setups=bool(getattr(args, "include_setups", False)),
            include_turnarounds=bool(getattr(args, "include_turnarounds", False)),
        )
    )
    if lane is not None:
        lane.renew()
        rep["lane"] = lane.report()
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if not rep.get("rejected") else 1


def cmd_animatic(args) -> int:
    AnimaticBuilder = _lazy("AnimaticBuilder")
    pdir = Path(args.project_dir)
    out_p = Path(args.output) if args.output else None
    rep = AnimaticBuilder.build_animatic(
        project_dir=pdir,
        output_mp4=out_p,
        fps=int(args.fps),
        scratch_audio=getattr(args, "scratch_audio", None),
    )
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep.get("success") else 1


def cmd_compile_contracts(args) -> int:
    try:
        from muse_studio.core import model_first_contracts as mfc
    except ImportError:
        from core import model_first_contracts as mfc  # type: ignore[no-redef]
    pdir = Path(args.project_dir)
    if getattr(args, "record_observed_plate", None):
        landmarks = [x.strip() for x in str(args.landmarks or "").split(",") if x.strip()]
        rec = mfc.record_observed_plate(
            pdir,
            scene_id=str(args.scene),
            plate_ref=str(args.record_observed_plate),
            observed_landmarks=landmarks,
            reviewed_by=str(args.reviewer or "agent:gpt-6-astra"),
            notes=str(args.notes or ""),
        )
        print(json.dumps(rec, indent=2, ensure_ascii=False))
        return 0
    try:
        res = mfc.compile_authored_contracts(
            pdir,
            require_observed_lock=bool(getattr(args, "require_observed_lock", False)),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_dailies_recut(args) -> int:
    try:
        from muse_studio.core import dailies_recut as dr
    except ImportError:
        from core import dailies_recut as dr  # type: ignore[no-redef]
    pdir = Path(args.project_dir)
    if args.action == "packet":
        pkt = dr.build_dailies_packet(pdir, scene_id=getattr(args, "scene", None))
        print(json.dumps({
            "ok": True,
            "packet_path": str(pdir / dr.DAILIES_PACKET_FILE),
            "shots_count": pkt["shots_count"],
            "missing_or_failed_shots": pkt["missing_or_failed_shots"],
        }, indent=2, ensure_ascii=False))
        return 0
    if not getattr(args, "selects", None):
        print("[-] dailies-recut apply requires --selects <path_to_selects.json>", file=sys.stderr)
        return 2
    sel_doc = json.loads(Path(args.selects).read_text(encoding="utf-8"))
    try:
        rep = dr.apply_scene_recut(pdir, sel_doc)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


def cmd_continuity_audit(args) -> int:
    try:
        from muse_studio.core import continuity_forensics as cf
    except ImportError:
        from core import continuity_forensics as cf  # type: ignore[no-redef]
    pdir = Path(args.project_dir)
    stage = str(getattr(args, "stage", "keyframes") or "keyframes")
    if args.action == "build":
        try:
            pkt = cf.build_continuity_forensics_pack(pdir, stage=stage)
        except (OSError, ValueError) as exc:
            print(f"[-] continuity-audit build failed: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({
            "ok": True,
            "stage": pkt["stage"],
            "pack_sha256": pkt["pack_sha256"],
            "anatomy_cards_count": pkt["anatomy_cards_count"],
            "cut_pairs_count": pkt["cut_pairs_count"],
            "automated_alerts_count": pkt["automated_alerts_count"],
            "automated_alerts": pkt["automated_alerts"],
            "packet_path": str(pdir / cf.FORENSIC_DIR_NAME / stage / f"cold_audience_packet_{stage}.json"),
        }, indent=2, ensure_ascii=False))
        return 0
    if args.action == "record":
        if not getattr(args, "verdict", None):
            print("[-] continuity-audit record requires --verdict <path_to_verdict.json>", file=sys.stderr)
            return 2
        try:
            v_doc = json.loads(Path(args.verdict).read_text(encoding="utf-8"))
            rec = cf.record_cold_audience_verdict(pdir, stage=stage, verdict_doc=v_doc)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(rec, indent=2, ensure_ascii=False))
        return 0 if rec.get("overall_verdict") == "PASS" else 1
    res = cf.check_cold_audience_gate(pdir, stage=stage)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


_TAKE_SUFFIX_RE = re.compile(r"_T(\d+)(?:_FO\d+)*$")


def _batch_take(batch_name: str) -> int:
    """Take number from a pool batch id (`..._T<k>`, optionally `_FO<n>`); single-take batches are take 1."""
    m = _TAKE_SUFFIX_RE.search(batch_name)
    return int(m.group(1)) if m else 1


def _batch_dir_of(clip: Path) -> Optional[Path]:
    """`<project>/BATCHES_V2|BATCHES/<bid>/verified_clips/<x>.mp4` -> the batch dir (else None)."""
    clip = Path(clip)
    if clip.parent.name == "verified_clips" and clip.parent.parent.parent.name in ("BATCHES_V2", "BATCHES"):
        return clip.parent.parent
    return None


def _resolved(raw: Any) -> str:
    try:
        return str(Path(raw).resolve())
    except (OSError, TypeError, ValueError):
        return str(raw)


def _lane_custody_block(pdir: Path, clip: Path, shot_id: str) -> Optional[str]:
    """Why ``clip`` (a batch clip of ``shot_id``) may not be selected: its lane did not prove custody, else None.

    Read from the Muse-side record the lane wrote (``jobs/<batch>/lane_result.json`` + ``unconfirmed_submissions.json``;
    never from the AFP package). A batch with no lane record (legacy batches) is eligible. An unreadable record fails
    closed. A take whose child is not RESULT (AMBIGUOUS = unregistered/unproven, FAILED_TERMINAL, NOT_SENT_PROVEN), or
    that carries ``ineligible_reason``, or whose submission is still unconfirmed, is blocked."""
    bdir = _batch_dir_of(Path(clip))
    if bdir is None:
        return None
    jdir = Path(pdir) / "jobs" / bdir.name
    lane = jdir / "lane_result.json"
    if not lane.is_file():
        return None
    try:
        data = json.loads(lane.read_text(encoding="utf-8"))
        # slot_id and shot_id are different fields of the contract: the request names the slots of this shot (Codex N4)
        slot_ids = {shot_id}
        req_path = jdir / "batch_request.json"
        if req_path.is_file():
            slot_ids |= {str(sl.get("slot_id")) for sl in (json.loads(req_path.read_text(encoding="utf-8")).get("slots") or [])
                         if isinstance(sl, dict) and sl.get("shot_id") == shot_id and sl.get("slot_id")}
        kids = [c for c in (data.get("children") or []) if c.get("slot_id") in slot_ids]
        unconf = jdir / "unconfirmed_submissions.json"
        entries = ([e for e in (json.loads(unconf.read_text(encoding="utf-8")).get("entries") or [])
                    if e.get("shot_id") == shot_id or e.get("slot_id") in slot_ids] if unconf.is_file() else [])
    except (OSError, ValueError, AttributeError, TypeError):
        return f"lane record of batch {bdir.name} is unreadable"
    for c in kids:
        if c.get("custody") != "RESULT":
            return f"lane custody {c.get('custody')} ({c.get('reason') or 'no reason'}) in batch {bdir.name}"
        if c.get("ineligible_reason"):
            return f"lane ineligible ({c.get('ineligible_reason')}) in batch {bdir.name}"
    for e in entries:
        if e.get("status") in ("UNCONFIRMED", "PENDING_SEND"):
            return f"submission still {e.get('status')} in batch {bdir.name}"
    return None


def _pin_accepts_reject(res: Dict[str, Any], pin: Dict[str, Any]) -> bool:
    """A reviewer pin accepts any engine reject; an SO2 judge pin (``pin.judge``) only the defects it judged PASS."""
    if not pin or not pin.get("allow_qc_reject"):
        return False
    if "judge" not in pin:
        return True
    from .core import inrun_judge as _ij
    return _ij.pin_releases(list(res.get("defects") or []), pin.get("judge"))


def _copy_canonical_file(src: Path, dest: Path) -> bool:
    """Copy ``src`` onto ``dest`` without crashing on hardlinked same-inode pairs or mutating an old hardlink target."""
    src_p, dest_p = Path(src), Path(dest)
    if src_p.resolve() == dest_p.resolve():
        return False
    if src_p.exists() and dest_p.exists():
        try:
            if os.path.samefile(src_p, dest_p):
                return False
        except OSError:
            pass
    dest_p.parent.mkdir(parents=True, exist_ok=True)
    if dest_p.exists() or dest_p.is_symlink():
        dest_p.unlink()
    shutil.copyfile(src_p, dest_p)
    return True


def _apply_pin_to_result(res: Dict[str, Any], pin: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of an evaluation ``res`` with a promote-take pin applied: the reviewer's trim window replaces the
    engine's (``master_assembler`` reads ``metrics.trim_window``) and an accepted QC reject becomes PASS, the engine
    verdict kept as ``qc_verdict``. With no pin it is an unchanged copy."""
    out = copy.deepcopy(res)
    if not pin:
        return out
    if _pin_accepts_reject(out, pin) and out.get("verdict") != "PASS":
        out["qc_verdict"] = out.get("verdict")
        out["qc_defects"] = list(out.get("defects") or [])
        out["verdict"] = "PASS"
    if pin.get("trim_in_s") is not None and pin.get("trim_out_s") is not None:
        m = dict(out.get("metrics") or {})
        tw = dict(m.get("trim_window") or {})
        tw["engine_trim_in_s"], tw["engine_trim_out_s"] = tw.get("trim_in_s"), tw.get("trim_out_s")
        tw["trim_in_s"], tw["trim_out_s"] = float(pin["trim_in_s"]), float(pin["trim_out_s"])
        tw["trimmed_duration_s"] = round(tw["trim_out_s"] - tw["trim_in_s"], 2)
        tw["override"] = "promote-take"
        m["trim_window"] = tw
        out["metrics"] = m
    out["pin_why"] = pin.get("why")
    return out


def _qc_scope(args, shots: List[Dict[str, Any]], prev: Dict[str, Any]) -> Optional[set]:
    """WP-S1 wave-scoped audit: the manifest shots ``qc-audit --shots`` re-audits, or None for today's full audit (no
    ``--shots``, or no usable previous report to carry the other shots from: missing, unreadable or another engine
    version). A manifest shot the previous report has no record of is always audited, so every shot keeps a verdict."""
    QC_ENGINE_VERSION = _lazy("QC_ENGINE_VERSION")
    raw = getattr(args, "shots", None)
    if raw is None:
        return None
    per_shot = prev.get("per_shot_qc")
    if (not isinstance(per_shot, dict) or not isinstance(prev.get("failed_or_missing"), list)
            or (prev.get("qc_cache") or {}).get("engine_version") != QC_ENGINE_VERSION):
        return None
    want = {x.strip() for x in str(raw).split(",") if x.strip()}
    known = set(per_shot) | {f.get("shot_id") for f in prev["failed_or_missing"] if isinstance(f, dict)}
    return {s["shot_id"] for s in shots if s["shot_id"] in want or s["shot_id"] not in known}


def _carry_prev_shot(sid: str, prev: Dict[str, Any], per_shot: Dict[str, Any], passed_clips: Dict[str, str],
                     failed_or_missing: List[Dict[str, Any]], render_fingerprints: Dict[str, str]) -> None:
    """An out-of-scope shot of a wave-scoped audit keeps the previous report's records verbatim (nothing re-read)."""
    rec = (prev.get("per_shot_qc") or {}).get(sid)
    if rec is not None:
        per_shot[sid] = copy.deepcopy(rec)
    if sid in (prev.get("passed_clips") or {}):
        passed_clips[sid] = prev["passed_clips"][sid]
    failed_or_missing.extend(copy.deepcopy(f) for f in prev.get("failed_or_missing") or []
                             if isinstance(f, dict) and f.get("shot_id") == sid)
    if sid in (prev.get("render_fingerprints") or {}):
        render_fingerprints[sid] = prev["render_fingerprints"][sid]


def _prev_candidate_index(prev: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Resolved clip path -> what an earlier audit / generation run knew about it (fingerprint, take, source)."""
    idx: Dict[str, Dict[str, Any]] = {}
    fps = prev.get("render_fingerprints") or {}
    passed = prev.get("passed_clips") or {}
    for sid, rec in (prev.get("per_shot_qc") or {}).items():
        rec = rec or {}
        for c in rec.get("candidates") or []:
            if c.get("clip_path"):
                idx.setdefault(_resolved(c["clip_path"]), dict(c))
        fp = fps.get(sid)
        if fp is None or sid not in passed:
            continue
        # The recorded winner: its source clip and its canonical copy carry the shot's recorded fingerprint.
        meta = {
            k: v for k, v in {
                "fingerprint": fp, "take": rec.get("take"), "clip_path": rec.get("clip_path"),
                "batch_id": rec.get("batch_id"),
            }.items() if v is not None
        }
        for raw in (rec.get("clip_path"), passed.get(sid)):
            if raw:
                idx.setdefault(_resolved(raw), {}).update(meta)
    return idx


def _candidate_info(sid: str, clip: Path, prev_idx: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Design fingerprint + take metadata of one clip candidate (None fingerprint = unknown, e.g. legacy batch)."""
    BATCH_FINGERPRINTS_FILE = _lazy("BATCH_FINGERPRINTS_FILE")
    bdir = _batch_dir_of(clip)
    meta = prev_idx.get(_resolved(clip)) or {}
    fp = None
    if bdir is not None:
        side = bdir / BATCH_FINGERPRINTS_FILE
        if side.is_file():
            try:
                fp = (json.loads(side.read_text(encoding="utf-8")).get("shots") or {}).get(sid)
            except (OSError, ValueError, AttributeError):
                fp = None
    return {
        "fingerprint": fp or meta.get("fingerprint"),
        "take": _batch_take(bdir.name) if bdir is not None else meta.get("take"),
        "batch_id": bdir.name if bdir is not None else meta.get("batch_id"),
        "clip_path": str(clip) if bdir is not None else (meta.get("clip_path") or str(clip)),
        "strip_path": meta.get("strip_path"),
    }


def _file_sha256(path: Path) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return None
    return h.hexdigest()


def _copy_integrity_bad(cp: Path, info: Dict[str, Any], prev_rec: Dict[str, Any],
                        prev_idx: Dict[str, Dict[str, Any]]) -> bool:
    """True when a copy (e.g. the canonical clip) of a batch clip cannot be trusted.

    The copy is judged by its OWN SHA-256 against the recorded one (the source's batch receipt, else the SHA recorded
    by promote-take or an earlier audit), so an intact copy survives its source going missing or corrupt. Without any
    recorded SHA it inherits the source's integrity state."""
    BatchPackager = _lazy("BatchPackager")
    src = info.get("clip_path")
    if not src or _resolved(src) == _resolved(cp):
        return False  # not a copy: batch clips are filtered by discovery
    # A copy whose content differs from the SHA the last audit / promote-take recorded for it has drifted: it is never
    # trusted just because its source batch is still clean (that would let qc-audit bless whatever sits there now).
    want_copy = prev_rec.get("copy_sha256")
    if want_copy and _file_sha256(cp) != want_copy:
        return True
    src_p = Path(src)
    if not _clip_integrity_bad(src_p):
        return False
    expected = None
    if _batch_dir_of(src_p) is not None:
        expected = BatchPackager.receipt_sha_by_file(src_p.parent).get(src_p.stem)
    if not expected and prev_rec.get("clip_path") and _resolved(prev_rec["clip_path"]) == _resolved(src):
        expected = prev_rec.get("sha256")
    if not expected:
        expected = (prev_idx.get(_resolved(src)) or {}).get("sha256")
    if expected:
        return _file_sha256(cp) != expected
    return True


def _quarantine_copy(cp: Path) -> Tuple[Optional[str], Optional[str]]:
    """Move an untrusted copy to `<dir>/integrity_failed/` (never deleted). Returns (new path, error)."""
    qdir = cp.parent / "integrity_failed"
    try:
        qdir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%y%m%d%H%M%S")
        dest = qdir / f"{cp.stem}_{stamp}{cp.suffix}"
        n = 1
        while dest.exists():
            dest = qdir / f"{cp.stem}_{stamp}_{n}{cp.suffix}"
            n += 1
        os.replace(cp, dest)
        return str(dest), None
    except OSError as e:
        return None, str(e)


QC_AUDIT_CACHE_FILE = "qc_audit_cache.json"
QC_LOCK_WAIT_S = 3600.0         # how long a manual qc-audit waits for another holder of the project lock before exit 3
                                # (a real deadlock bound; lane intake passes a short --lock-wait-s and DEFERS on exit 3)
QC_LOCK_BACKOFF_MAX_S = 30.0


def _acquire_lock_with_wait(project_dir: Path, session_tag: str, wait_s: float, *,
                            sleep=time.sleep, clock=time.monotonic) -> "Tuple[SessionLock, float]":
    """Take the project `SessionLock`, retrying with bounded exponential backoff (1 s .. 30 s) while another session
    holds it, for at most `wait_s` seconds. Returns (the held lock, seconds waited); raises the last
    `SessionConflictError` once the wait is over. The lock itself is unchanged: this only retries `acquire()`."""
    SessionLock = _lazy("SessionLock")
    SessionConflictError = _lazy("SessionConflictError")
    t0 = clock()
    deadline = t0 + max(0.0, float(wait_s))
    delay = 1.0
    announced = False
    while True:
        lock = SessionLock(project_dir, session_tag=session_tag)
        try:
            lock.acquire()
            return lock, clock() - t0
        except SessionConflictError as ce:
            remaining = deadline - clock()
            if remaining <= 0:
                raise
            if not announced:
                print(f"[*] {session_tag}: project lock busy ({ce}); waiting up to {wait_s:.0f}s", file=sys.stderr)
                announced = True
            sleep(min(delay, remaining))
            delay = min(delay * 2.0, QC_LOCK_BACKOFF_MAX_S)


def _read_bible_quiet(pdir: Path) -> Any:
    try:
        return json.loads((pdir / "story_bible.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cmd_qc_audit(args) -> int:
    # Every project-state writer holds the project lock (generation, keyframes, qc-audit, promote-take).
    try:
        from studio_face.cpu_governor import apply_worker_governor, trim_process_working_set
        apply_worker_governor(set_cv2=True)
    except Exception:
        trim_process_working_set = None  # type: ignore[assignment]
    stage_timings = _lazy("stage_timings")
    SessionConflictError = _lazy("SessionConflictError")
    with stage_timings.timed(Path(args.project_dir), "qc_audit") as span:
        stats: Dict[str, Any] = {}
        prefetched: Optional[Dict[str, Dict[str, Any]]] = None
        claim_deadline = 0.0
        parallel = _qc_parallel_on(_read_bible_quiet(Path(args.project_dir)))
        if parallel:
            t_pf = time.monotonic()
            claim_deadline = t_pf + QC_CLAIM_WAIT_S   # one budget for both phases (inside the lane's intake timeout)
        if parallel and getattr(args, "full", False):
            # --full: no phase A, but phase B still goes through the per-key claims (concurrent audits' phase A runs
            # unlocked) and writes the report / cache atomically.
            prefetched = {}
        elif parallel:
            try:   # qc_parallel_v1 phase A: evaluate outside the project lock
                prefetched = _qc_prefetch(args, stats, deadline=claim_deadline)
            except Exception as exc:   # noqa: BLE001 - phase B plans and evaluates everything under the lock as today
                prefetched = {}
                stats["qc_prefetch_error"] = f"{type(exc).__name__}: {exc}"[:200]
            stats["qc_prefetch_s"] = round(time.monotonic() - t_pf, 2)
        wait_s = getattr(args, "lock_wait_s", None)
        wait_s = QC_LOCK_WAIT_S if wait_s is None else float(wait_s)
        try:
            lock, waited = _acquire_lock_with_wait(Path(args.project_dir), "qc_audit", wait_s)
        except SessionConflictError as ce:
            print(f"[!] qc-audit refused: {ce}", file=sys.stderr)
            span.set(stage_timings.status_for_exit(3), exit_code=3, lock_wait_s=round(wait_s, 1))
            return 3
        try:
            code = (_qc_audit(args, stats) if prefetched is None
                    else _qc_audit(args, stats, prefetched, claim_deadline=claim_deadline))
        finally:
            lock.release()
            if callable(trim_process_working_set):
                try:
                    trim_process_working_set()
                except Exception:
                    pass
        span.set(stage_timings.status_for_exit(code), exit_code=code, lock_wait_s=round(waited, 1), **stats)
        return code


QC_KEY_CONTENT_ENV = "STUDIO_QC_KEY_CONTENT_V1"   # speed lane, default OFF: see _qc_key_shot


def _qc_file_sha(p: Path) -> Optional[str]:
    # No memo: a same-size, same-mtime in-place rewrite must still change the key (Codex 2026-11-29 Medium).
    h = hashlib.sha256()
    try:
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


# Only these subtrees hold reference-file paths the gates read as files (first frame, extra refs, chain ref, face-gate
# anchors / keyframe). A path-looking string anywhere else (prompt, notes) is text a gate may read words from, so it
# keeps its full string in the key.
_QC_REF_KEYS = frozenset({"first_frame_path", "extra_refs", "ref", "anchors", "profile_anchors", "keyframe"})


def _qc_key_shot(shot: Any, _ref: bool = False) -> Any:
    """qc_key_content_v1 (``STUDIO_QC_KEY_CONTENT_V1=1``): the shot record as the QC key sees it, with every absolute
    path to an existing file under a reference field (``_QC_REF_KEYS``) replaced by ``{"file": basename, "sha256":
    content}``. The engine only reads those files and prints their basename (KEYFRAME_DEFECT), never the directory, so
    a manifest rewrite that moves a first frame / ref to a byte-identical file keeps the cached verdict instead of
    re-evaluating (s3: 265 re-evals, 15.0 wall min per film min). Missing or unreadable files, relative paths and
    strings outside reference fields stay as strings, so their key behaviour is unchanged. Flag OFF: not called."""
    if isinstance(shot, dict):
        return {k: _qc_key_shot(v, _ref or k in _QC_REF_KEYS) for k, v in shot.items()}
    if isinstance(shot, (list, tuple)):
        return [_qc_key_shot(v, _ref) for v in shot]
    if _ref and isinstance(shot, str) and len(shot) < 1024 and ("/" in shot or "\\" in shot):
        p = Path(shot)
        try:
            is_file = p.is_absolute() and p.is_file()
        except OSError:   # e.g. PermissionError from stat() on a denied directory: keep the string
            is_file = False
        if is_file:
            digest = _qc_file_sha(p)
            if digest:
                return {"file": p.name, "sha256": digest}
    return shot


def _qc_cache_key(clip_sha: str, shot: Dict[str, Any], render_fp: str, min_dur: float,
                  *, force_legacy: bool = False) -> str:
    """Everything one `evaluate_generated_clip` result depends on: the engine version, the clip content, the whole shot
    record (every field the gates read) and its render fingerprint (which hashes the first-frame / extra-ref files the
    identity gate compares against), and the minimum duration. The clip's path is not part of it: the engine only
    reads the file, so a byte-identical copy (the canonical `verified_clips/<shot>.mp4`) shares its source's result."""
    QC_ENGINE_VERSION = _lazy("QC_ENGINE_VERSION")
    payload = {
        "engine": QC_ENGINE_VERSION, "clip_sha256": clip_sha, "shot": shot,
        "render_fingerprint": render_fp, "min_duration_s": min_dur,
    }
    if not force_legacy and os.environ.get(QC_KEY_CONTENT_ENV, "").strip() == "1":
        payload["shot"] = _qc_key_shot(shot)
        payload["key_mode"] = "content_v1"
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _qc_cache_lookup(cache_in: Dict[str, Dict[str, Any]], clip_sha: str, shot: Dict[str, Any],
                     render_fp: str, min_dur: float) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Return `(active_key, cached_entry_or_None)`. Under `STUDIO_QC_KEY_CONTENT_V1=1`, seamlessly falls back
    to the exact legacy path-mode key so enabling content_v1 mid-film migrates existing entries in O(1)."""
    key = _qc_cache_key(clip_sha, shot, render_fp, min_dur)
    hit = cache_in.get(key)
    if hit is None and os.environ.get(QC_KEY_CONTENT_ENV, "").strip() == "1":
        hit = cache_in.get(_qc_cache_key(clip_sha, shot, render_fp, min_dur, force_legacy=True))
    return key, hit


def _load_qc_cache(path: Path) -> Dict[str, Dict[str, Any]]:
    QC_ENGINE_VERSION = _lazy("QC_ENGINE_VERSION")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("engine_version") != QC_ENGINE_VERSION:
        return {}
    entries = data.get("entries")
    return {k: v for k, v in entries.items() if isinstance(v, dict)} if isinstance(entries, dict) else {}


def _qc_workers(n_tasks: int) -> int:
    # Measured on farmer25 clips: threads beat processes (ffmpeg/cv2/ASR release the GIL; each process would reload
    # the ASR model). Capped so the host keeps cores for the lanes.
    return max(1, min(6, max(1, (os.cpu_count() or 2) - 2), n_tasks))


def _face_gate_inputs(pdir: Path) -> Tuple[Optional[str], List[Dict[str, Any]], Optional[str]]:
    """(lead character id, characters, not-run reason) of the project for the take identity gate. The reason is set
    when the characters cannot be read: every shot with a character then carries an explicit NOT_RUN gate."""
    try:
        from studio_face import face_identity
        lead, chars, _shots = face_identity.lead_for_project(pdir)
    except Exception as exc:  # noqa: BLE001 - the gate is then NOT_RUN per shot, the audit goes on
        return None, [], f"FACE_GATE_SETUP_ERROR: {type(exc).__name__}: {exc}"[:200]
    if not chars:
        return lead, [], "NO_CHARACTERS: story_bible.json missing, unreadable or without characters"
    return lead, chars, None


def _gap_g7_on(bible: Any) -> bool:
    """``world_rules.gap_g7_v1`` is JSON ``true``; the flag then rides on the QC shot record (and so the cache key)."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get("gap_g7_v1") is True


def _identity_v1_on(bible: Any) -> bool:
    """SO3 identity verdict: ``world_rules.identity_verdict_v1`` is JSON ``true`` AND the film is on this pipeline's own
    video route (``world_rules.video_provider`` absent, empty or this route). Any other route keeps today's verdict and
    a byte-identical ``face_gate`` block (RULE_SCOPE_AUDIT test 13)."""
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    if not isinstance(rules, dict) or rules.get("identity_verdict_v1") is not True:
        return False
    route = rules.get("video_provider")
    return route is None or (isinstance(route, str) and route.strip().lower() in ("", "muse"))


def _take_drift_key(bible: Any) -> Optional[str]:
    """The per-shot spec value of ``take_drift_gate`` (the analysis version, so it is part of the QC cache key) when
    ``world_rules.take_drift_gate_v1`` is JSON ``true``, else None (flag OFF: the shot record is left untouched)."""
    from studio_face import kf_drift, take_drift
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    rules = rules if isinstance(rules, dict) else {}
    # gap_g4_v1 alone turns the take-drift gate on too (G4 extends it; take_review.enabled already treats it so).
    if not kf_drift.enabled(bible) and rules.get("gap_g4_v1") is not True:
        return None
    craft = rules.get("craft_s2_v1") is True
    if rules.get("gap_g4_v1") is True:   # G4 L70: absolute size rungs; the version string carries the flag to the engine
        return take_drift.G4_CRAFT_VERSION if craft else take_drift.G4_VERSION
    return take_drift.CRAFT_VERSION if craft else take_drift.ANALYSIS_VERSION


def _with_face_gate(shot: Dict[str, Any], pdir: Path, chars: List[Dict[str, Any]], lead: Optional[str],
                    setup_error: Optional[str] = None,
                    lead_counts: Optional[Dict[str, int]] = None, identity_v1: bool = False,
                    v3_on: bool = False, mfc_on: bool = False) -> Dict[str, Any]:
    """A copy of ``shot`` carrying the ``face_gate`` context (anchor images + SHA-256, keyframe, lead) the QC engine's
    take identity gate reads; being part of the shot record it is part of the QC cache key, so a new anchor re-audits.
    A shot that lists characters whose context cannot be prepared gets an explicit NOT_RUN block (reason recorded by the
    engine), never none. Shots with no character at all, or no anchored human character, are returned unchanged.
    ``identity_v1`` (``_identity_v1_on``): the block also carries the SO3 identity verdict context (this film's stills)."""
    framing_gate = _lazy("framing_gate")
    if not shot.get("characters_present"):
        return shot
    rc_fg = shot.get("resolved_camera_craft")
    if v3_on and isinstance(rc_fg, dict) and rc_fg.get("faces") == "forbidden":
        return shot
    cc_fg = shot.get("camera_contract")
    if mfc_on and isinstance(cc_fg, dict) and bool(cc_fg.get("forbid_faces")):
        return shot

    def not_run(reason: str) -> Dict[str, Any]:   # plain dict: must work even when face_identity cannot be imported
        return {**shot, "face_gate": {"anchors": {}, "keyframe": None, "lead": None, "not_run": reason[:200]}}

    if setup_error:
        return not_run(setup_error)
    try:
        from studio_face import face_identity
        # T2: the compiler drops lead_face_required; read the framing-gate flag back from beats.json by beat_id
        flagged = framing_gate.shot_with_beat_flag(shot, pdir)
        ctx = face_identity.build_context(flagged, chars, face_identity.anchors_dir_for(shot, pdir), lead=lead,
                                         ref_pack_v2=face_identity.ref_pack_v2_for_project(pdir),
                                         lead_counts=lead_counts,
                                         gap_g4_v1=face_identity.gap_g4_for_project(pdir),
                                         **({"identity_v1": True,
                                             "still_candidates": face_identity.still_candidates_for_project(pdir),
                                             "signed_stills": face_identity.signed_stills_for_project(pdir)}
                                            if identity_v1 else {}))
    except Exception as exc:  # noqa: BLE001
        return not_run(f"FACE_GATE_CONTEXT_ERROR: {type(exc).__name__}: {exc}")
    return {**shot, "face_gate": ctx} if ctx.get("anchors") else shot


def _qc_eval_shot(resolved_shot: Dict[str, Any], pdir: Path, bible: Any, bible_chars: List[Dict[str, Any]],
                  lead_id: Optional[str], gate_setup_error: Optional[str], lead_counts: Optional[Dict[str, int]],
                  turn_tail: bool) -> Dict[str, Any]:
    """The shot record a candidate is evaluated against (and so part of its QC cache key)."""
    FilmQCEngine = _lazy("FilmQCEngine")
    _trim_quality = _lazy("_trim_quality")
    _b_wr = (bible.get("world_rules") if isinstance(bible, dict) else None) or {}
    v3_bible_on = isinstance(_b_wr, dict) and _b_wr.get("cinema_camera_craft_v3") is True
    mfc_bible_on = isinstance(_b_wr, dict) and _b_wr.get("model_first_contracts_v1") is True
    qc_shot = _with_face_gate(resolved_shot, pdir, bible_chars, lead_id, gate_setup_error, lead_counts,
                              identity_v1=_identity_v1_on(bible), v3_on=v3_bible_on, mfc_on=mfc_bible_on)
    if turn_tail:   # part of the QC cache key, so switching the flag re-evaluates the take
        qc_shot = {**qc_shot, "reaction_tail_s": FilmQCEngine.REACTION_TAIL_S}
    if (drift_key := _take_drift_key(bible)):   # take_drift_gate_v1: kept window vs keyframe / plan (default OFF)
        qc_shot = {**qc_shot, "take_drift_gate": drift_key}
    if _gap_g7_on(bible):   # gap_g7_v1: contraction-aware negation + silent-shot trim candidate (default OFF)
        qc_shot = {**qc_shot, "world_rules": {**(qc_shot.get("world_rules") or {}), "gap_g7_v1": True}, "gap_g7": FilmQCEngine.GAP_G7_VERSION}
    if isinstance(_b_wr, dict) and _b_wr.get("asr_currency_norm_v1") is True:
        _, speech = _lazy("_native_audio").clip_speech(resolved_shot)
        if speech:
            qc_shot = {**qc_shot, "world_rules": {**(qc_shot.get("world_rules") or {}), "asr_currency_norm_v1": True}}
    if v3_bible_on and isinstance(resolved_shot.get("resolved_camera_craft"), dict):
        qc_shot = {**qc_shot, "world_rules": {**(qc_shot.get("world_rules") or {}), "cinema_camera_craft_v3": True}}
    if mfc_bible_on and isinstance(resolved_shot.get("camera_contract"), dict):
        qc_shot = {**qc_shot, "world_rules": {**(qc_shot.get("world_rules") or {}), "model_first_contracts_v1": True}}
    if _trim_quality.enabled(bible):   # trim_by_quality_v1: record whole-take trim facts (default OFF, cache key)
        qc_shot = {**qc_shot, _trim_quality.SHOT_KEY: _trim_quality.VERSION}
    return qc_shot


def _qc_evaluate(cp: Path, s: Dict[str, Any], min_dur: float) -> Dict[str, Any]:
    FilmQCEngine = _lazy("FilmQCEngine")
    res = FilmQCEngine.evaluate_generated_clip(cp, shot_spec=s, min_duration_s=min_dur, strip_output_path=None)
    # JSON round trip: fresh and cached results then have the same types, and the cache gets its own copy.
    return json.loads(json.dumps(res, ensure_ascii=False, default=str))


# ---- qc_parallel_v1 (SPEED WP S2): evaluate outside the project lock, merge + write under it ------------------------
# Phase A (no lock) evaluates every uncached candidate into a content-addressed store `<project>/qc_eval_store/`
# (<cache key>.json); one OS-locked claim file per key makes sure a take is evaluated once even when several audits
# (concurrent lane waves) want it. Phase B is today's `_qc_audit` under the project lock: it takes a stored result whose
# key (engine version + clip SHA-256 + shot record + render fingerprint + min duration) still matches, and plans and
# evaluates anything that changed in between itself. Flag OFF: nothing here runs. `--full` with the flag ON skips phase
# A (it ignores the cache) but phase B still claims each key and writes atomically, as other audits run unlocked.
QC_EVAL_STORE_DIR = "qc_eval_store"
UI_SYNC_LOCK_WAIT_S = 120.0   # qc_parallel_v1: one UI projection of a project at a time
# Total time one audit (phase A + phase B together, from its start) waits for other audits evaluating the same takes.
# Kept well inside the lane's scoped intake timeout (90 s lock wait + 300 s + 60 s/shot): after it, phase B evaluates
# what is left itself.
QC_CLAIM_WAIT_S = 240.0
QC_STORE_ORPHAN_S = 86400.0      # a full audit drops store files older than this (keys nobody consumed)


def _qc_parallel_on(bible: Any) -> bool:
    rules = bible.get("world_rules") if isinstance(bible, dict) else None
    return isinstance(rules, dict) and rules.get("qc_parallel_v1") is True


def _qc_store_read(store: Path, key: str) -> Optional[Dict[str, Any]]:
    QC_ENGINE_VERSION = _lazy("QC_ENGINE_VERSION")
    try:
        data = json.loads((store / f"{key}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("engine_version") != QC_ENGINE_VERSION \
            or not isinstance(data.get("result"), dict):
        return None
    return data["result"]


def _qc_cache_has(cache_path: Path, keys: Set[str]) -> Set[str]:
    return keys & set(_load_qc_cache(cache_path))


def _os_trylock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _os_unlock(fd: int) -> None:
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


def _qc_claim(store: Path, key: str) -> Optional[int]:
    """The fd of an OS lock on `<key>.claim` (held while this audit evaluates the key), or None when another audit
    holds it. A crashed holder's lock is released by the OS; nothing to clean up."""
    path = store / f"{key}.claim"
    for _ in range(5):
        try:
            fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
        except OSError:
            return None
        if not _os_trylock(fd):
            os.close(fd)
            return None
        try:
            same = os.path.samestat(os.fstat(fd), os.stat(path))
        except OSError:
            same = False
        if same:
            return fd
        _os_unlock(fd)   # the holder removed the file while we opened it: lock the current one instead
        os.close(fd)
    return None


def _qc_release(store: Path, key: str, fd: int) -> None:
    path = store / f"{key}.claim"
    if os.name != "nt":
        try:
            path.unlink()   # still locked: a later claimant re-checks the path (samestat)
        except OSError:
            pass
    _os_unlock(fd)
    try:
        os.close(fd)
    except OSError:
        pass
    if os.name == "nt":   # Windows cannot delete an open file: unlink after close; it fails (harmlessly, the file
        try:              # stays) while another audit has it open, so a claimant never locks a deleted path
            path.unlink()
        except OSError:
            pass


def _qc_prefetch(args, stats: Dict[str, Any], *, sleep=time.sleep, clock=time.monotonic,
                 deadline: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """Phase A of a qc_parallel_v1 audit, without the project lock: plan the same evaluation jobs `_qc_audit` would
    (same scope, candidates, integrity / custody filters and shot records) and return {cache key: result} for every
    uncached one, evaluating each key at most once across concurrent audits. Writes only `qc_eval_store/`; never the
    report, the cache, canonical clips or quarantine (phase B does all of that under the lock). Canonical copies
    (`verified_clips/`, rewritten by phase B and promote-take) are left to phase B, which owns them under the lock.
    `deadline` (clock time) bounds the wait for other audits' claims."""
    FilmQCEngine = _lazy("FilmQCEngine")
    resolve_eval_shot = _lazy("resolve_eval_shot")
    _render_fingerprint = _lazy("_render_fingerprint")
    current_render_fingerprints = _lazy("current_render_fingerprints")
    pdir = Path(args.project_dir)
    manifest, bible = _load_manifest_and_bible(pdir)
    cand_map = _discover_all_clip_candidates(pdir, manifest, prefer_canonical=True)
    try:
        prev_audit = dict(json.loads((pdir / "qc_audit_report.json").read_text(encoding="utf-8")) or {})
    except (OSError, ValueError, TypeError):
        prev_audit = {}
    prev_idx = _prev_candidate_index(prev_audit)
    shots = manifest.get("shots", [])
    scope = _qc_scope(args, shots, prev_audit)
    lead_id, bible_chars, gate_setup_error = _face_gate_inputs(pdir)
    from studio_face.characters import human_counts as _human_counts
    lead_counts = _human_counts([s for s in shots if isinstance(s, dict)], bible_chars)
    turn_tails = FilmQCEngine.turn_tail_shot_ids(shots, pdir, bible)
    cache_path = pdir / QC_AUDIT_CACHE_FILE
    cache_in = _load_qc_cache(cache_path)
    sha_cache: Dict[str, Optional[str]] = {}
    jobs: Dict[str, Tuple[Path, Dict[str, Any], float, str]] = {}
    canonical_dir = _resolved(pdir / "verified_clips")
    for shot in shots:
        sid = shot["shot_id"]
        if scope is not None and sid not in scope:
            continue
        cands = [p for p in cand_map.get(sid, []) if p.exists()]
        if not cands:
            continue
        resolved_shot = resolve_eval_shot(shot, pdir)
        render_fp = _render_fingerprint(resolved_shot, False)
        current = current_render_fingerprints(shot, film=pdir)
        prev_rec = (prev_audit.get("per_shot_qc") or {}).get(sid) or {}
        infos = []
        for cp in cands:
            info = _candidate_info(sid, cp, prev_idx)
            if _copy_integrity_bad(cp, info, prev_rec, prev_idx):
                continue   # phase B quarantines it under the lock
            if _lane_custody_block(pdir, Path(info["clip_path"]), sid):
                continue
            fp = info["fingerprint"]
            infos.append((cp, "current" if fp in current else ("stale" if fp else "unknown")))
        known = any(st != "unknown" for _, st in infos)
        eligible = [cp for cp, st in infos if st == "current" or not known]
        if not eligible:
            continue
        min_dur = FilmQCEngine.min_duration_for_shot(resolved_shot)
        qc_shot = _qc_eval_shot(resolved_shot, pdir, bible, bible_chars, lead_id, gate_setup_error, lead_counts,
                                sid in turn_tails)
        for cp in eligible:
            if not Path(cp).is_file():
                continue
            k = _resolved(cp)
            if os.path.dirname(k) == canonical_dir:
                continue   # mutable copy: phase B evaluates it under the lock
            if k not in sha_cache:
                sha_cache[k] = _file_sha256(cp)
            if not sha_cache[k]:
                continue   # unhashable: phase B evaluates it as today
            key, hit_pre = _qc_cache_lookup(cache_in, sha_cache[k], qc_shot, render_fp, min_dur)
            if hit_pre is None:
                jobs.setdefault(key, (Path(cp), qc_shot, min_dur, sha_cache[k]))

    counts = _qc_sf_counts()
    out = _qc_singleflight(pdir / QC_EVAL_STORE_DIR, cache_path, jobs, counts, sleep=sleep, clock=clock,
                           deadline=clock() + QC_CLAIM_WAIT_S if deadline is None else deadline)
    stats.update(qc_prefetch_jobs=len(jobs), qc_prefetch_evaluated=counts["evaluated"],
                 qc_prefetch_stored=counts["stored"], qc_prefetch_waited=counts["waited"],
                 qc_prefetch_cached=counts["cached"], qc_prefetch_changed=counts["changed"],
                 qc_prefetch_left=counts["left"])
    return out


def _qc_sf_counts() -> Dict[str, int]:
    return {"evaluated": 0, "stored": 0, "waited": 0, "cached": 0, "changed": 0, "failed": 0, "left": 0}


def _qc_singleflight(store: Path, cache_path: Path, jobs: Dict[str, Tuple[Path, Dict[str, Any], float, str]],
                     counts: Dict[str, int], *, deadline: float, sleep=time.sleep,
                     clock=time.monotonic) -> Dict[str, Dict[str, Any]]:
    """Evaluate each key of `jobs` ({cache key: (clip, shot record, min duration, clip SHA-256)}) at most once across
    concurrent audits; returns {key: result} for the keys found in the store or evaluated here.

    Per key: store read -> OS-locked claim -> store re-read -> cache re-read -> evaluate -> re-hash the clip (the
    result is kept only when the file still has the key's content: a path can be rewritten while it is evaluated) ->
    store write -> release. A key another audit holds is polled (0.5 s doubling to 5 s) until it shows up in the store
    (or in the cache: consumed by that audit's phase B, which writes the cache before it drops the store file), its
    holder dies (the OS releases the lock and this audit takes the key over) or `deadline` passes. Keys missing from
    the result (consumed into the cache, past the deadline, evaluation failed or clip changed) are the caller's: phase
    B reads the cache under the lock and evaluates whatever is still missing itself. This audit never waits on a
    claim while it holds one (owned keys are evaluated and released before the next poll), so audits cannot deadlock."""
    _write_json_atomic = _lazy("_write_json_atomic")
    QC_ENGINE_VERSION = _lazy("QC_ENGINE_VERSION")
    ThreadPoolExecutor = _lazy("ThreadPoolExecutor")
    out: Dict[str, Dict[str, Any]] = {}
    if not jobs:
        return out
    store.mkdir(parents=True, exist_ok=True)

    def _eval_owned(owned: Dict[str, int]) -> None:
        def one(key: str) -> Tuple[str, Optional[Dict[str, Any]], str]:
            fd = owned[key]
            try:
                cp, s, md, sha = jobs[key]
                res = _qc_evaluate(cp, s, md)
                if _file_sha256(cp) != sha:
                    return key, None, "changed"
                try:
                    _write_json_atomic(store / f"{key}.json", {"engine_version": QC_ENGINE_VERSION, "result": res})
                except OSError:
                    pass   # this audit still uses it; a later audit evaluates the key itself
                return key, res, "evaluated"
            except Exception:   # noqa: BLE001 - the caller evaluates it under the lock and fails as today
                return key, None, "failed"
            finally:
                _qc_release(store, key, fd)
        if not owned:
            return
        if len(owned) > 1:
            with ThreadPoolExecutor(max_workers=_qc_workers(len(owned))) as pool:
                done = list(pool.map(one, sorted(owned)))
        else:
            done = [one(k) for k in owned]
        for key, res, how in done:
            counts[how] += 1
            if res is not None:
                out[key] = res

    pending = sorted(jobs)
    first = True
    delay = 0.5
    while pending:
        owned: Dict[str, int] = {}
        busy: List[str] = []
        try:
            for key in pending:
                got = _qc_store_read(store, key)
                fd = None if got is not None else _qc_claim(store, key)
                if got is None and fd is not None:
                    got = _qc_store_read(store, key)   # stored by another audit between the read and the claim
                    if got is not None:
                        _qc_release(store, key, fd)
                        fd = None
                if got is not None:
                    out[key] = got
                    counts["stored" if first else "waited"] += 1
                elif fd is not None:
                    owned[key] = fd
                else:
                    busy.append(key)
            check = set(owned) | set(busy)
            in_cache = _qc_cache_has(cache_path, check) if check else set()
            for key in sorted(in_cache & set(owned)):
                _qc_release(store, key, owned.pop(key))
        except BaseException:   # never keep a claim this audit will not evaluate
            for key, fd in owned.items():
                _qc_release(store, key, fd)
            raise
        counts["cached"] += len(in_cache)
        _eval_owned(owned)   # includes keys whose holder died since the last poll
        pending = [k for k in busy if k not in in_cache]
        if not pending:
            break
        if clock() >= deadline:
            counts["left"] += len(pending)
            break
        sleep(max(0.0, min(delay, deadline - clock())))
        delay = min(delay * 2.0, 5.0)
        first = False
    return out


def _qc_write_json_shared(path: Path, payload: Dict[str, Any], *, sleep=time.sleep) -> None:
    """qc_parallel_v1: `_write_json_atomic` for a file other audits read without the lock. On Windows os.replace fails
    (sharing violation) while a reader has the target open; reads take milliseconds, so retry for a few seconds."""
    _write_json_atomic = _lazy("_write_json_atomic")
    delay = 0.02
    for attempt in range(12):
        try:
            _write_json_atomic(path, payload)
            return
        except PermissionError:
            if attempt == 11:
                raise
            sleep(delay)
            delay = min(delay * 2.0, 1.0)


def _qc_store_cleanup(pdir: Path, consumed: Set[str], full_scope: bool) -> None:
    """After the cache holds them: drop the store results this audit consumed (readers look in the store, then the
    cache, so a result is always in one of them). A full audit also drops files nobody consumed for a day."""
    store = pdir / QC_EVAL_STORE_DIR
    if not store.is_dir():
        return
    for key in consumed:
        try:
            (store / f"{key}.json").unlink()
        except OSError:
            pass
    if full_scope:
        now = time.time()
        for p in sorted(store.iterdir()):
            try:
                if now - p.stat().st_mtime <= QC_STORE_ORPHAN_S:
                    continue
                if p.suffix == ".claim":
                    # an old claim file may be locked again right now (re-opening it keeps its mtime): drop it only
                    # while this audit holds its lock, so no live claimant ever loses its path
                    fd = _qc_claim(store, p.stem)
                    if fd is not None:
                        _qc_release(store, p.stem, fd)
                else:
                    p.unlink()
            except OSError:
                pass


def _qc_audit(args, stats: Optional[Dict[str, Any]] = None,
              prefetched: Optional[Dict[str, Dict[str, Any]]] = None, *,
              claim_deadline: Optional[float] = None) -> int:
    """`prefetched` (qc_parallel_v1 only, None = OFF): results phase A evaluated outside the lock, by cache key.
    `claim_deadline` (time.monotonic; None = do not wait): until when a key another audit is evaluating is awaited."""
    FilmQCEngine = _lazy("FilmQCEngine")
    QC_ENGINE_VERSION = _lazy("QC_ENGINE_VERSION")
    ThreadPoolExecutor = _lazy("ThreadPoolExecutor")
    _render_fingerprint = _lazy("_render_fingerprint")
    _write_json_atomic = _lazy("_write_json_atomic")
    current_render_fingerprints = _lazy("current_render_fingerprints")
    resolve_eval_shot = _lazy("resolve_eval_shot")
    stats = {} if stats is None else stats
    pdir = Path(args.project_dir)
    manifest, bible = _load_manifest_and_bible(pdir)
    cand_map = _discover_all_clip_candidates(pdir, manifest, prefer_canonical=True)

    canonical_dir = pdir / "verified_clips"
    canonical_dir.mkdir(parents=True, exist_ok=True)
    strips_dir = pdir / "qc_strips"
    strips_dir.mkdir(parents=True, exist_ok=True)

    audit_path = pdir / "qc_audit_report.json"
    prev_audit: Dict[str, Any] = {}
    if audit_path.exists():
        try:
            prev_audit = dict(json.loads(audit_path.read_text(encoding="utf-8")) or {})
        except (OSError, ValueError):
            prev_audit = {}
    prev_idx = _prev_candidate_index(prev_audit)

    shots = manifest.get("shots", [])
    scope = _qc_scope(args, shots, prev_audit)   # None: full audit (today's behaviour)
    if scope is not None:
        stats["qc_scope_shots"] = len(scope)
    lead_id, bible_chars, gate_setup_error = _face_gate_inputs(pdir)
    from studio_face.characters import human_counts as _human_counts
    lead_counts = _human_counts([s for s in shots if isinstance(s, dict)], bible_chars)
    # Only takes rendered for the CURRENT design may win. A shot with no fingerprint knowledge at all (legacy batches)
    # is audited as before, but its winner gets no fingerprint (the next generation run treats it as unproven).
    plans: Dict[str, List[Tuple[Path, Dict[str, Any]]]] = {}
    integrity_dropped: Dict[str, Dict[str, Any]] = {}
    lane_excluded: Dict[str, List[Dict[str, Any]]] = {}
    # A `promote-take` pin (trim / allow-qc-reject / cut) survives re-audits until a plain
    # promote-take of another take replaces the record.
    prev_pins: Dict[str, Dict[str, Any]] = {
        psid: dict(prec["pin"]) for psid, prec in (prev_audit.get("per_shot_qc") or {}).items()
        if isinstance(prec, dict) and prec.get("selected_by") == "promote-take" and isinstance(prec.get("pin"), dict)}
    shots_with_cands: List[Tuple[Dict[str, Any], List[Path], Optional[Path], float, str]] = []
    turn_tails = FilmQCEngine.turn_tail_shot_ids(shots, pdir, bible)   # cut_review_v1; empty when off
    for shot in shots:
        sid = shot["shot_id"]
        if scope is not None and sid not in scope:
            continue
        cands = [p for p in cand_map.get(sid, []) if p.exists()]
        if not cands:
            continue
        resolved_shot = resolve_eval_shot(shot, pdir)
        render_fp = _render_fingerprint(resolved_shot, False)
        current = current_render_fingerprints(shot, film=pdir)
        infos = []
        for cp in cands:
            info = _candidate_info(sid, cp, prev_idx)
            prev_rec = (prev_audit.get("per_shot_qc") or {}).get(sid) or {}
            if _copy_integrity_bad(cp, info, prev_rec, prev_idx):
                # A copy (e.g. the canonical clip) whose own SHA-256 is not the recorded one: quarantined, not audited.
                moved, err = _quarantine_copy(cp)
                integrity_dropped[sid] = {"quarantined_to": moved} if moved else {"quarantine_error": err}
                if prev_rec.get("copy_sha256") and info["clip_path"] != str(cp):
                    integrity_dropped[sid]["cause"] = "CANONICAL_SHA_MISMATCH"
                continue
            block = _lane_custody_block(pdir, Path(info["clip_path"]), sid)
            if block:
                # No proven lane custody (AMBIGUOUS / unregistered / unconfirmed): never evaluated, never selected.
                lane_excluded.setdefault(sid, []).append(
                    {"clip_path": info["clip_path"], "take": info["take"], "batch_id": info["batch_id"], "reason": block})
                continue
            fp = info["fingerprint"]
            info["fingerprint_status"] = "current" if fp in current else ("stale" if fp else "unknown")
            infos.append((cp, info))
        plans[sid] = infos
        known = any(i["fingerprint_status"] != "unknown" for _, i in infos)
        eligible = [cp for cp, i in infos if i["fingerprint_status"] == "current" or not known]
        if eligible:
            strip_p = (strips_dir / f"{sid}_strip.jpg") if args.strips else None
            min_dur = FilmQCEngine.min_duration_for_shot(resolved_shot)
            qc_shot = _qc_eval_shot(resolved_shot, pdir, bible, bible_chars, lead_id, gate_setup_error, lead_counts,
                                    sid in turn_tails)
            shots_with_cands.append((qc_shot, eligible, strip_p, min_dur, render_fp))

    # Incremental audit: a candidate's `evaluate_generated_clip` result is reused from the cache while its key (engine
    # version, clip SHA-256, shot record, render fingerprint, min duration) is unchanged, and byte-identical candidates
    # of one shot are evaluated once; `--full` ignores the cache. Selection then runs over cached + fresh results
    # exactly as `select_best_candidate` does.
    cache_path = pdir / QC_AUDIT_CACHE_FILE
    full = bool(getattr(args, "full", False))
    cache_in = {} if full else _load_qc_cache(cache_path)
    # A scoped audit keeps every other shot's cache entries (it only adds / replaces its own keys); the full audit at
    # the end of a lane run prunes the cache to the current candidates as before.
    cache_out: Dict[str, Dict[str, Any]] = dict(_load_qc_cache(cache_path)) if scope is not None else {}
    sha_cache: Dict[str, Optional[str]] = {}

    def _sha(cp: Path) -> Optional[str]:
        k = _resolved(cp)
        if k not in sha_cache:
            sha_cache[k] = _file_sha256(cp)
        return sha_cache[k]

    # per shot: [(path, cache key, cached result or None, evaluation job id)] in candidate order
    shot_items: Dict[str, List[Tuple[Path, Optional[str], Optional[Dict[str, Any]], Any]]] = {}
    jobs: Dict[Any, Tuple[Path, Dict[str, Any], float]] = {}
    for s, cands, _strip_p, min_dur, render_fp in shots_with_cands:
        items: List[Tuple[Path, Optional[str], Optional[Dict[str, Any]], Any]] = []
        for cp in cands:
            if not Path(cp).is_file():
                continue  # select_best_candidate skips these too
            digest = _sha(cp)
            key, hit = _qc_cache_lookup(cache_in, digest, s, render_fp, min_dur) if digest else (None, None)
            job = None
            if hit is None:
                job = key or ("unhashed", s["shot_id"], len(items))
                jobs.setdefault(job, (cp, s, min_dur))
            items.append((cp, key, copy.deepcopy(hit) if hit is not None else None, job))
        shot_items[s["shot_id"]] = items

    _evaluate = _qc_evaluate

    # qc_parallel_v1: a job whose content key phase A (or a concurrent audit, via the store) already evaluated takes
    # that result. Whatever changed since phase A goes through the same claims (another audit's phase A may be
    # evaluating that key right now: wait for it within the audit's claim budget instead of evaluating it twice);
    # only what is still missing after that (unhashable, budget spent, failed) is evaluated here directly, as today.
    fresh: Dict[Any, Dict[str, Any]] = {}
    todo = jobs
    if prefetched is not None:
        store = pdir / QC_EVAL_STORE_DIR
        for job in jobs:
            if isinstance(job, str):
                got = prefetched.get(job)
                if got is None:
                    got = _qc_store_read(store, job)
                if got is not None:
                    fresh[job] = copy.deepcopy(got)
        todo = {j: v for j, v in jobs.items() if j not in fresh}
        stats.update(qc_prefetched=len(fresh), qc_eval_locked=len(todo))
        keyed = {j: (cp, s, md, sha_cache[_resolved(cp)]) for j, (cp, s, md) in todo.items() if isinstance(j, str)}
        if keyed:
            counts = _qc_sf_counts()
            got_sf = _qc_singleflight(store, cache_path, keyed, counts,
                                      deadline=time.monotonic() if claim_deadline is None else claim_deadline)
            fresh.update(got_sf)
            todo = {j: v for j, v in todo.items() if j not in got_sf}
            stats.update(qc_eval_waited=counts["stored"] + counts["waited"], qc_claim_timeout=counts["left"])

    # Every evaluated shot is listened to (dialogue WER, or stray speech on a silent shot). The ASR model (GPU when
    # usable) loads on first use under FilmQCEngine's lock, so worker threads do not race; nothing loads when every
    # candidate comes from the cache.
    if len(todo) > 1:
        with ThreadPoolExecutor(max_workers=_qc_workers(len(todo))) as pool:
            futs = {job: pool.submit(_evaluate, cp, s, md) for job, (cp, s, md) in todo.items()}
            for job, fut in futs.items():
                fresh[job] = fut.result()
    else:
        for job, (cp, s, md) in todo.items():
            fresh[job] = _evaluate(cp, s, md)
    n_items = sum(len(v) for v in shot_items.values())
    stats.update(qc_evaluated=len(jobs), qc_reused=n_items - len(jobs), qc_full=full)
    if jobs:
        stats["asr_device"] = FilmQCEngine.whisper_device() or "unavailable"

    eval_map: Dict[str, Tuple[Optional[Path], Dict[str, Any], List[Dict[str, Any]]]] = {}
    for s, _cands, strip_p, min_dur, _fp in shots_with_cands:
        sid = s["shot_id"]
        items = shot_items.get(sid) or []
        if not items:
            eval_map[sid] = FilmQCEngine.select_best_candidate([], s, min_duration_s=min_dur, strip_output_path=strip_p)
            continue
        evaluated: List[Tuple[Path, Dict[str, Any]]] = []
        for cp, key, hit, job in items:
            res = hit if hit is not None else copy.deepcopy(fresh[job])
            if key:
                cache_out[key] = copy.deepcopy(res)
            res["candidate_path"] = str(cp)
            evaluated.append((cp, res))
        reuse_for = None
        if strip_p is not None and all(hit is not None for _, _, hit, _ in items):
            # Every result is the one the last audit saw: its strip still shows the same winner and trim window.
            prev_rec = (prev_audit.get("per_shot_qc") or {}).get(sid) or {}
            prev_cp = prev_rec.get("candidate_path")
            prev_sha = next((c.get("sha256") for c in prev_rec.get("candidates") or []
                             if prev_cp and c.get("candidate_path") == prev_cp), None)
            if (prev_cp and prev_rec.get("selected_by") != "promote-take"
                    and (prev_rec.get("metrics") or {}).get("qc_strip") == str(strip_p)
                    and prev_sha and Path(prev_cp).is_file() and _sha(Path(prev_cp)) == prev_sha):
                reuse_for = Path(prev_cp)
        eval_map[sid] = FilmQCEngine.choose_best_result(evaluated, s, strip_output_path=strip_p,
                                                        reuse_strip_for=reuse_for)

    passed_clips: Dict[str, str] = {}
    failed_or_missing: List[Dict[str, Any]] = []
    per_shot: Dict[str, Any] = {}
    render_fingerprints: Dict[str, str] = {}

    for shot in shots:
        sid = shot["shot_id"]
        if scope is not None and sid not in scope:
            _carry_prev_shot(sid, prev_audit, per_shot, passed_clips, failed_or_missing, render_fingerprints)
            continue
        infos = plans.get(sid)
        cut_pin = prev_pins.get(sid) or {}
        if cut_pin.get("cut"):
            # Reviewer's CUT override: the shot stays out of the cut until a plain promote-take replaces it.
            cut_rec = (prev_audit.get("per_shot_qc") or {}).get(sid) or {}
            why = str(cut_pin.get("why") or "cut by reviewer")
            per_shot[sid] = {**{k: cut_rec[k] for k in ("selected_by", "promoted_at", "pin", "candidates") if k in cut_rec},
                             "verdict": "CUT", "defect_code": "CUT_OVERRIDE", "defects": [why]}
            cut_canon = canonical_dir / f"{sid}.mp4"
            if cut_canon.exists():
                cut_canon.unlink()
            failed_or_missing.append({"shot_id": sid, "reason": "CUT_OVERRIDE", "defects": [why]})
            continue
        if not infos and sid in lane_excluded:
            why = [f"{e['reason']} ({e['clip_path']})" for e in lane_excluded[sid]]
            per_shot[sid] = {"verdict": "REJECT", "defect_code": "LANE_CUSTODY_AMBIGUOUS", "defects": why,
                             "lane_custody_excluded": lane_excluded[sid]}
            stale_lane = canonical_dir / f"{sid}.mp4"
            if stale_lane.exists():
                stale_lane.unlink()
            failed_or_missing.append({"shot_id": sid, "reason": "LANE_CUSTODY_AMBIGUOUS", "defects": why})
            continue
        if not infos:
            if sid in integrity_dropped:
                dropped = dict(integrity_dropped[sid])
                failed_or_missing.append({"shot_id": sid, "reason": "INTEGRITY_FAILED",
                                          "defects": ["Clip SHA-256 differs from the recorded SHA-256"], **dropped})
                continue
            failed_or_missing.append({"shot_id": sid, "reason": "MISSING_CLIP", "defects": ["Chưa có file MP4"]})
            continue

        passed_cpath, best_res, all_res = eval_map.get(sid, (None, None, []))
        res_by_path = {_resolved(r.get("candidate_path")): r for r in all_res or []}
        candidates = []
        sha_by_cp: Dict[str, Optional[str]] = {}
        for cp, info in infos:
            r = res_by_path.get(_resolved(cp))
            sha_by_cp[_resolved(cp)] = _sha(cp)
            candidates.append({
                "candidate_path": str(cp),
                "clip_path": info["clip_path"],
                "take": info["take"],
                "batch_id": info["batch_id"],
                "verdict": (r or {}).get("verdict", "NOT_EVALUATED"),
                "quality_score": float(((r or {}).get("metrics") or {}).get("quality_score") or 0.0),
                "defects": list((r or {}).get("defects") or []),
                "metrics": dict((r or {}).get("metrics") or {}),
                "fingerprint": info["fingerprint"],
                "fingerprint_status": info["fingerprint_status"],
                "strip_path": info["strip_path"],
                # Content hash at audit time: promote-take only substitutes a copy that still matches it.
                "sha256": sha_by_cp[_resolved(cp)],
            })

        stale_canonical = canonical_dir / f"{sid}.mp4"
        if best_res is None:
            # Every take was rendered for an older design: nothing may be kept.
            defects = ["Only takes of an older design exist (render fingerprint mismatch): render the current design."]
            per_shot[sid] = {
                "verdict": "REJECT", "defect_code": "STALE_RENDER", "defects": defects, "candidates": candidates,
            }
            if stale_canonical.exists():
                stale_canonical.unlink()
            failed_or_missing.append({"shot_id": sid, "reason": "STALE_RENDER", "defects": defects})
            continue

        # A take chosen by `promote-take` stays the shot's take while it still passes for the current design.
        prev_rec = (prev_audit.get("per_shot_qc") or {}).get(sid) or {}
        kept_promotion: Dict[str, Any] = {}
        if prev_rec.get("selected_by") == "promote-take" and prev_rec.get("clip_path"):
            want = _resolved(prev_rec["clip_path"])
            want_sha = prev_rec.get("sha256")

            def _is_promoted(cp: Path, info: Dict[str, Any]) -> bool:
                if _resolved(cp) == want:
                    return True
                # A copy (the canonical clip) of the promoted source, proven by the recorded SHA-256.
                return bool(want_sha) and _resolved(info["clip_path"]) == want and sha_by_cp.get(_resolved(cp)) == want_sha

            ordered = sorted(infos, key=lambda ci: _resolved(ci[0]) != want)  # the source itself first
            for cp, info in ordered:
                r = res_by_path.get(_resolved(cp))
                pin = prev_pins.get(sid) or {}
                if (_is_promoted(cp, info) and r and (r.get("verdict") == "PASS" or _pin_accepts_reject(r, pin))
                        and info["fingerprint_status"] == "current"):
                    passed_cpath, best_res = cp, _apply_pin_to_result(r, pin)
                    kept_promotion = {k: prev_rec[k] for k in ("selected_by", "promoted_at", "previous_take",
                                                                 "previous_clip_path", "sha256", "source_clip_path",
                                                                 "copy_source_path", "pin") if k in prev_rec}
                    strip_p = (strips_dir / f"{sid}_strip.jpg") if args.strips else None
                    if strip_p is not None:
                        try:
                            if not FilmQCEngine.generate_qc_strip(cp, strip_p, label_prefix=sid) and strip_p.exists():
                                strip_p.unlink()
                        except Exception:
                            if strip_p.exists():
                                strip_p.unlink()
                    break

        chosen = passed_cpath or Path(best_res.get("candidate_path") or infos[-1][0])
        chosen_info = next((i for cp, i in infos if _resolved(cp) == _resolved(chosen)), infos[-1][1])
        per_shot[sid] = {
            **best_res,
            "take": chosen_info["take"],
            "clip_path": chosen_info["clip_path"],
            "batch_id": chosen_info["batch_id"],
            "fingerprint": chosen_info["fingerprint"],
            **kept_promotion,
            "candidates": candidates,
            **({"lane_custody_excluded": lane_excluded[sid]} if sid in lane_excluded else {}),
        }
        if passed_cpath is not None:
            dest = canonical_dir / f"{sid}.mp4"
            same_resolved = passed_cpath.resolve() == dest.resolve()
            copied_now = _copy_canonical_file(passed_cpath, dest)
            passed_clips[sid] = str(dest)
            # A later reader re-checks the copy against this. Only a copy made NOW from a verified source gets a new
            # SHA; an existing canonical that won keeps the SHA recorded for it (its match was checked above).
            _dest_copy_sha = (
                prev_rec.get("copy_sha256")
                if (not copied_now and same_resolved and prev_rec.get("copy_sha256"))
                else _file_sha256(dest)
            )
            per_shot[sid]["copy_sha256"] = _dest_copy_sha
            if not per_shot[sid].get("sha256") and _dest_copy_sha:
                per_shot[sid]["sha256"] = _dest_copy_sha
            if chosen_info["fingerprint_status"] == "current":
                render_fingerprints[sid] = chosen_info["fingerprint"]
        else:
            if stale_canonical.exists():
                stale_canonical.unlink()
            # SO3: a current take whose only defect is IDENTITY_INCONCLUSIVE is held for a signed judge verdict (the
            # lane flags it, 0 sends), never resent as a QC_REJECT and never kept without that verdict
            held = [c for c in candidates if c.get("fingerprint_status") == "current" and c.get("verdict") != "PASS"
                    and c.get("defects") and all(str(d).startswith("DEFECT_IDENTITY_INCONCLUSIVE")
                                                 for d in c["defects"])]
            failed_or_missing.append({
                "shot_id": sid,
                "reason": "IDENTITY_INCONCLUSIVE" if held else "QC_REJECT",
                "clip_path": chosen_info["clip_path"],
                "defects": best_res.get("defects", []),
                **({"inconclusive_takes": [c["clip_path"] for c in held]} if held else {}),
            })

    # Kept takes the agent should still look at: the engine trimmed them on its own (cut / repeated line) or saw a
    # clothing-colour change. Everything else that passed needs no frame review (SPEED_PLAN WS-A).
    _review_codes = ("WARDROBE_DRIFT_REVIEW", "HARD_CUT_TRIMMED", "REPEATED_LINE_TRIMMED",
                     "FACE_IDENTITY_INCONCLUSIVE_SMALL_FACE", "FACE_UNVERIFIED_BY_DESIGN",
                     "FACE_UNVERIFIED_PROFILE", "TAKE_SIZE_WARN")   # last two: gap_g4_v1 only
    review_flags: dict[str, list[str]] = {}
    for _sid in passed_clips:
        _hits = [w.split(":", 1)[0] for w in ((per_shot.get(_sid) or {}).get("warnings") or [])
                 if isinstance(w, str) and w.split(":", 1)[0] in _review_codes]
        if _hits:
            review_flags[_sid] = sorted(set(_hits))
    audit_data = {
        "total_shots": len(shots),
        "passed_count": len(passed_clips),
        "failed_or_missing_count": len(failed_or_missing),
        "passed_clips": passed_clips,
        "failed_or_missing": failed_or_missing,
        "review_flags": review_flags,
        "per_shot_qc": per_shot,
        # Fingerprint of each kept clip, taken from the winning take itself (never inherited per shot).
        "render_fingerprints": render_fingerprints,
        # This run's incremental-audit counters (`qc_audit_cache.json` holds the reused evaluations).
        "qc_cache": {"engine_version": QC_ENGINE_VERSION, "evaluated": stats.get("qc_evaluated", 0),
                     "reused": stats.get("qc_reused", 0), "full": full, "asr_device": stats.get("asr_device")},
    }
    if scope is not None:   # a partial report: only these shots were re-audited, the others carried from the last one
        audit_data["audit_scope"] = {"shots": sorted(scope), "carried": len(shots) - len(scope)}
    if prefetched is None:
        audit_path.write_text(json.dumps(audit_data, indent=2, ensure_ascii=False), encoding="utf-8")
    else:   # qc_parallel_v1: same bytes, atomically (phase A of other audits and the UI projection read it unlocked)
        _qc_write_json_shared(audit_path, audit_data)
    try:
        # Only this run's keys are kept, so the cache never outgrows the current candidate set.
        (_write_json_atomic if prefetched is None else _qc_write_json_shared)(
            cache_path, {"engine_version": QC_ENGINE_VERSION, "entries": cache_out})
        if prefetched is not None:
            _qc_store_cleanup(pdir, {j for j in fresh if isinstance(j, str) and j in cache_out}, scope is None)
    except OSError as e:
        print(f"[!] qc-audit: cache not written ({e}); the next run re-evaluates", file=sys.stderr)
    if not getattr(args, "no_ui_sync", False):
        sync_project_to_web_ui(pdir)

    print(
        f"[+] 5-Gate QC Audit: PASS {audit_data['passed_count']}/{audit_data['total_shots']} "
        f"| Cần render/bù: {audit_data['failed_or_missing_count']} -> {audit_path}"
    )
    return 0


def cmd_promote_take(args) -> int:
    """Make a self-reviewed passing take the shot's canonical clip, strip and audit record (read by `assemble`)."""
    SessionLock = _lazy("SessionLock")
    SessionConflictError = _lazy("SessionConflictError")
    if getattr(args, "judge_proposal", None):
        from .core import inrun_judge as _ij
        if not _ij.enabled(_ij._load(Path(args.project_dir) / "story_bible.json", {})):
            # refused before the lock: with the flag OFF this option writes nothing at all
            print(json.dumps({"success": False, "error": "JUDGE_FLAG_OFF",
                              "message": f"--judge-proposal needs world_rules.{_ij.FLAG} and {_ij.NEEDS_FLAG} true"},
                             indent=2, ensure_ascii=False))
            return 1
    try:
        with SessionLock(Path(args.project_dir), session_tag="promote_take"):
            return _promote_take(args)
    except SessionConflictError as ce:
        print(json.dumps({"success": False, "error": "PROJECT_LOCKED", "message": str(ce)}, indent=2,
                         ensure_ascii=False))
        return 3


def _promote_take(args) -> int:
    FilmQCEngine = _lazy("FilmQCEngine")
    _write_json_atomic = _lazy("_write_json_atomic")
    current_render_fingerprints = _lazy("current_render_fingerprints")
    pdir = Path(args.project_dir)
    sid = args.shot_id

    def _fail(code: str, message: str, **extra: Any) -> int:
        print(json.dumps({"success": False, "error": code, "message": message, **extra}, indent=2,
                         ensure_ascii=False))
        return 1

    manifest, _bible = _load_manifest_and_bible(pdir)
    shot = next((s for s in manifest.get("shots", []) if s.get("shot_id") == sid), None)
    if shot is None:
        return _fail("UNKNOWN_SHOT", f"{sid} is not in shots_manifest.json")
    judge_files = list(getattr(args, "judge_proposal", None) or [])
    if judge_files:
        # SO2: a signed in-run judge PASS releases a FLAGGED / INCONCLUSIVE take on exactly the window it judged.
        from .core import inrun_judge as _ij
        if not _ij.enabled(_bible):
            return _fail("JUDGE_FLAG_OFF", f"--judge-proposal needs world_rules.{_ij.FLAG} and {_ij.NEEDS_FLAG} true")
        if getattr(args, "cut", False) or getattr(args, "trim_in", None) is not None \
                or getattr(args, "trim_out", None) is not None or getattr(args, "allow_qc_reject", False) \
                or getattr(args, "why", None):
            return _fail("JUDGE_EXCLUSIVE", "--judge-proposal takes no --cut, trim, --allow-qc-reject or --why: the "
                                            "proposal is the reason and its judged window is the trim")
    audit_path = pdir / "qc_audit_report.json"
    if not audit_path.exists():
        return _fail("NO_AUDIT", f"{audit_path} not found: run the generation step and qc-audit first")
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    rec = dict((audit.get("per_shot_qc") or {}).get(sid) or {})
    cands = list(rec.get("candidates") or [])
    available = sorted({c.get("take") for c in cands if c.get("take") is not None})

    # Reviewer overrides recorded as a pin on the shot's record (they survive qc-audit re-runs):
    # --trim-in/--trim-out replace the engine's trim window, --allow-qc-reject keeps a take the engine rejected
    # (the reviewer saw it), --cut drops the shot from the cut. Every override needs --why.
    cut = bool(getattr(args, "cut", False))
    trim_in_arg, trim_out_arg = getattr(args, "trim_in", None), getattr(args, "trim_out", None)
    allow_rej = bool(getattr(args, "allow_qc_reject", False))
    why = str(getattr(args, "why", None) or "").strip()
    judged: List[Dict[str, Any]] = []
    if judge_files:
        for f in judge_files:
            prop = _ij.read_proposal(Path(f))
            if prop is None:
                return _fail("JUDGE_PROPOSAL_UNREADABLE", f"{f} is not a readable judge proposal")
            judged.append(prop)
        allow_rej = True
        why = "in-run judge PASS " + ", ".join(
            f"{p.get('kind')} {((p.get('judge') or {}).get('model'))} prompt {str((p.get('judge') or {}).get('prompt_sha256'))[:12]}"
            f" sheet {str((p.get('bound') or {}).get('sheet_sha256'))[:12]}" for p in judged) + f" ({_ij.SIGNED})"
    if (cut or allow_rej or trim_in_arg is not None or trim_out_arg is not None) and not why:
        return _fail("WHY_REQUIRED", "--cut, --trim-in/--trim-out and --allow-qc-reject need --why (the reviewer's reason)")
    if cut and (args.take or allow_rej or trim_in_arg is not None or trim_out_arg is not None):
        return _fail("CUT_EXCLUSIVE", "--cut takes no take, trim or --allow-qc-reject")
    if not cut and not args.take:
        return _fail("TAKE_REQUIRED", "Give the take to promote (or --cut)", available_takes=available)
    if cut:
        pin = {"cut": True, "why": why}
        new_rec = {
            "verdict": "CUT", "defect_code": "CUT_OVERRIDE", "defects": [why], "selected_by": "promote-take",
            "promoted_at": datetime.now().isoformat(timespec="seconds"), "pin": pin, "candidates": cands,
            "previous_take": rec.get("take"), "previous_clip_path": rec.get("clip_path"),
        }
        audit.setdefault("per_shot_qc", {})[sid] = new_rec
        (audit.setdefault("passed_clips", {})).pop(sid, None)
        (audit.setdefault("render_fingerprints", {})).pop(sid, None)
        audit["failed_or_missing"] = [f for f in audit.get("failed_or_missing") or [] if f.get("shot_id") != sid] + [
            {"shot_id": sid, "reason": "CUT_OVERRIDE", "defects": [why]}]
        audit["passed_count"] = len(audit["passed_clips"])
        audit["failed_or_missing_count"] = len(audit["failed_or_missing"])
        canon = pdir / "verified_clips" / f"{sid}.mp4"
        if canon.exists():
            canon.unlink()   # never leave a clip of a cut shot where `assemble` could pick it up
        _write_json_atomic(audit_path, audit)
        print(json.dumps({"success": True, "cut": {"shot_id": sid, "why": why}}, indent=2, ensure_ascii=False))
        return 0

    sel = str(args.take).strip()
    if sel.isdigit():
        matches = [c for c in cands if c.get("take") == int(sel)]
    else:
        target = _resolved(sel)
        matches = [c for c in cands if target in (_resolved(c.get("clip_path")), _resolved(c.get("candidate_path")))]
    uniq: Dict[str, Dict[str, Any]] = {}
    for c in matches:
        uniq.setdefault(_resolved(c.get("clip_path") or c.get("candidate_path")), c)
    if not uniq:
        return _fail("TAKE_NOT_FOUND", f"No take {sel!r} recorded for {sid}", available_takes=available)
    if allow_rej:
        passing = [c for c in uniq.values() if c.get("verdict") not in (None, "NOT_EVALUATED", "ERROR")]
    else:
        passing = [c for c in uniq.values() if c.get("verdict") == "PASS"]
    if not passing:
        return _fail("TAKE_NOT_PASSING", f"Take {sel!r} of {sid} did not pass FilmQC: only passing takes are promoted "
                                         f"(a reviewer who watched it may use --allow-qc-reject --why ...)")
    current = current_render_fingerprints(shot, film=pdir)
    valid = [c for c in passing if c.get("fingerprint") in current]
    if not valid:
        if any(not c.get("fingerprint") for c in passing):
            # A legacy batch (no render fingerprint) cannot prove it matches the current design.
            return _fail(
                "TAKE_UNPROVEN",
                f"Take {sel!r} of {sid} has no render fingerprint (legacy batch), so it cannot be proven to match "
                f"the current design. Migration path: render the shot again with `pool_runner videos` (new batches "
                f"carry fingerprints), run `cli qc-audit`, then promote one of the new takes.",
            )
        return _fail("TAKE_STALE", f"Take {sel!r} of {sid} was rendered for an older design")
    if len(valid) > 1:
        return _fail("AMBIGUOUS_TAKE", f"Several passing takes match {sel!r}: pass the clip path instead",
                     options=[c.get("clip_path") for c in valid])
    chosen = valid[0]

    # The audit record may be stale: re-check the CURRENT exclusion list / receipt before picking or copying any
    # candidate. Nothing is deleted or moved here.
    for raw in (chosen.get("clip_path"), chosen.get("candidate_path")):
        if raw and _clip_integrity_bad(Path(raw)):
            return _fail(
                "CLIP_INTEGRITY_FAILED",
                f"The clip of take {sel!r} of {sid} is excluded or fails its batch receipt SHA-256 "
                f"(integrity_failed.json): it cannot be promoted. Nothing was copied or deleted.",
                clip_path=raw,
            )

    def _source_of(c: Dict[str, Any]) -> Optional[Path]:
        # The immutable batch clip, or a copy whose content hash proves it is this take (never the mutable canonical
        # file on trust: it may hold another take by now).
        want = c.get("sha256")
        for raw in (c.get("clip_path"), c.get("candidate_path")):
            if not raw or not Path(raw).is_file():
                continue
            if want:
                if _file_sha256(Path(raw)) == want:
                    return Path(raw)
            elif _batch_dir_of(Path(raw)) is not None:
                return Path(raw)
        return None

    src = _source_of(chosen)
    if src is not None and _clip_integrity_bad(src):
        return _fail("CLIP_INTEGRITY_FAILED", f"The clip of take {sel!r} of {sid} is excluded or fails its batch "
                                              f"receipt SHA-256: it cannot be promoted.", clip_path=str(src))
    if src is None:
        return _fail("CLIP_MISSING", f"The clip of take {sel!r} is no longer on disk (or no longer matches its audit "
                                     f"hash)", clip_path=chosen.get("clip_path"))

    dest = pdir / "verified_clips" / f"{sid}.mp4"
    # Provenance = the batch clip this take came from. `src` (the file copied) may be a copy of it (the canonical clip,
    # when the batch clip is gone): then the record must still name the batch, or a later exclusion of that batch would
    # no longer reach the new record. No batch provenance = no promotion (fail closed).
    raw_prov = chosen.get("source_clip_path") or chosen.get("clip_path")
    if raw_prov and _batch_dir_of(Path(raw_prov)) is not None:
        prov: Optional[Path] = Path(raw_prov)
    elif _batch_dir_of(src) is not None:
        prov = src
    elif raw_prov and _resolved(raw_prov) == _resolved(src) and src.resolve() != dest.resolve():
        prov = src  # a legacy original outside any batch (never the mutable canonical file itself)
    else:
        prov = None
    if prov is None:
        return _fail("PROVENANCE_UNKNOWN",
                     f"Take {sel!r} of {sid} cannot be traced to a batch clip (the audit record names no batch source "
                     f"and the only copy left is the canonical file): it cannot be promoted. Nothing was copied.",
                     clip_path=chosen.get("clip_path"))
    if _clip_integrity_bad(prov):
        return _fail("CLIP_INTEGRITY_FAILED", f"The source batch clip of take {sel!r} of {sid} is excluded or fails its "
                                              f"receipt SHA-256: it cannot be promoted.", clip_path=str(prov))
    block = _lane_custody_block(pdir, prov, sid)
    if block:
        return _fail("LANE_CUSTODY_AMBIGUOUS", f"Take {sel!r} of {sid} has no proven lane custody ({block}): it cannot be "
                                               f"promoted. Nothing was copied.", clip_path=str(prov))
    pin: Dict[str, Any] = {}
    if judged:
        prev_pin = rec.get("pin") if isinstance(rec.get("pin"), dict) else {}
        if prev_pin and "judge" not in prev_pin:
            # a reviewer's decision on this shot (CUT, trim window, accepted reject) stands: a judge never overrides it
            return _fail("JUDGE_REVIEWER_PIN", f"{sid} carries a reviewer pin ({'CUT' if prev_pin.get('cut') else 'pinned'}"
                                               f"): the judge proposal is not applied. Nothing was copied.")
        if rec.get("verdict") == "CUT":
            return _fail("JUDGE_REVIEWER_PIN", f"{sid} is CUT: the judge proposal is not applied. Nothing was copied.")
        # Re-check every binding against the take as it is NOW (item id, take SHA-256, trim window); the verdict of
        # each failure kind the take carries must be a signed PASS, else nothing is promoted.
        need = _ij.judge_kinds(list(chosen.get("defects") or []))
        if not need:
            return _fail("JUDGE_NOT_APPLICABLE", f"Take {sel!r} of {sid} carries a defect the judge may not release",
                         defects=list(chosen.get("defects") or []))
        take_sha = _file_sha256(Path(prov))
        if not take_sha or (chosen.get("sha256") and chosen.get("sha256") != take_sha):
            return _fail("JUDGE_STALE_SHA", f"Take {sel!r} of {sid} no longer matches its audited SHA-256")
        trim_now = _ij.trim_of(chosen)
        if trim_now is None or trim_now[1] - trim_now[0] < 1.0:
            return _fail("JUDGE_NO_TRIM", f"Take {sel!r} of {sid} has no kept window of >= 1 s")
        stamps: List[Dict[str, Any]] = []
        for kind in need:
            verdicts = [_ij.bound_ok(p, kind=kind, item=sid, take_sha256=take_sha, trim=trim_now) for p in judged]
            hit = next((p for p, (ok, _w) in zip(judged, verdicts) if ok), None)
            if hit is None:
                whys = sorted({w for ok, w in verdicts if not ok and w != "JUDGE_WRONG_ITEM"}) or ["JUDGE_NOT_COVERED"]
                return _fail(whys[0], f"No signed judge PASS bound to {kind} of take {sel!r} of {sid} as it is now "
                                      f"({', '.join(whys)}). Nothing was copied.")
            stamps.append(_ij.stamp(hit))
        pin.update(trim_in_s=trim_now[0], trim_out_s=trim_now[1], judge=stamps)
    if trim_in_arg is not None or trim_out_arg is not None:
        probe, perr = FilmQCEngine.probe_clip(src)
        if probe is None:
            return _fail("PROBE_FAILED", f"Cannot read the duration of take {sel!r} of {sid}: {perr}")
        dur = float(probe["duration"])
        tw0 = (chosen.get("metrics") or {}).get("trim_window") or {}
        t_in = float(trim_in_arg) if trim_in_arg is not None else float(tw0.get("trim_in_s") or 0.0)
        t_out = float(trim_out_arg) if trim_out_arg is not None else float(tw0.get("trim_out_s") or dur)
        t_out = min(t_out, dur)
        if not (math.isfinite(t_in) and math.isfinite(t_out)) or t_in < 0 or t_out - t_in < 1.0:
            return _fail("TRIM_INVALID", f"Trim {t_in:.2f}-{t_out:.2f}s of a {dur:.2f}s clip keeps under 1.0 s "
                                         f"or is not a finite number", duration_s=round(dur, 2))
        pin.update(trim_in_s=round(t_in, 3), trim_out_s=round(t_out, 3))
    if allow_rej:
        pin["allow_qc_reject"] = True
        if any(str(d).startswith("DEFECT_IDENTITY_INCONCLUSIVE") for d in chosen.get("defects") or []):
            # SO3: the signed verdict releases THIS kept window of THIS clip (sha in the promotion record): pin it, so a
            # later engine window can never widen what the judge looked at
            pin["identity_release"] = True
            tw2 = (chosen.get("metrics") or {}).get("trim_window") or {}
            if ("trim_in_s" not in pin and tw2.get("trim_in_s") is not None and tw2.get("trim_out_s") is not None
                    and float(tw2["trim_out_s"]) - float(tw2["trim_in_s"]) >= 1.0):
                pin.update(trim_in_s=round(float(tw2["trim_in_s"]), 3), trim_out_s=round(float(tw2["trim_out_s"]), 3))
        if "trim_in_s" not in pin:
            # A rejected take can carry a degenerate engine window; the assembler would silently fall back to the whole
            # clip. Record the window actually used so the pin is explicit about it.
            tw1 = (chosen.get("metrics") or {}).get("trim_window") or {}
            a1, b1 = tw1.get("trim_in_s"), tw1.get("trim_out_s")
            if a1 is None or b1 is None or float(b1) - float(a1) < 1.0:
                probe, _perr = FilmQCEngine.probe_clip(src)
                if probe is not None:
                    pin.update(trim_in_s=0.0, trim_out_s=round(float(probe["duration"]), 3))
    if pin:
        pin["why"] = why
    dest.parent.mkdir(parents=True, exist_ok=True)
    _copy_canonical_file(src, dest)
    canonical_strip = pdir / "qc_strips" / f"{sid}_strip.jpg"
    canonical_strip.parent.mkdir(parents=True, exist_ok=True)
    strip_raw = chosen.get("strip_path")
    strip_out: Optional[str] = None
    if (strip_raw and Path(strip_raw).is_file()
            and not (canonical_strip.exists() and Path(strip_raw).samefile(canonical_strip))):
        # The take's own strip; the canonical strip itself is never trusted (it may belong to another take).
        _copy_canonical_file(Path(strip_raw), canonical_strip)
        strip_out = str(canonical_strip)
    else:
        try:
            made = FilmQCEngine.generate_qc_strip(src, canonical_strip, label_prefix=sid)
            strip_out = str(made) if made else None
        except Exception:
            strip_out = None
        if strip_out is None and canonical_strip.exists():
            canonical_strip.unlink()  # never leave another take's strip under the canonical name

    applied = _apply_pin_to_result({"verdict": chosen.get("verdict"), "defects": list(chosen.get("defects") or []),
                                    "metrics": dict(chosen.get("metrics") or {"quality_score": chosen.get("quality_score", 0.0)})},
                                   pin)
    if pin:
        pin.setdefault("approved_by", getattr(args, "reviewer", None) or "operator:promote-take")
        _tw_applied = (applied.get("metrics") or {}).get("trim_window") or {}
        if pin.get("trim_in_s") is None and _tw_applied.get("trim_out_s") is not None:
            pin["trim_in_s"] = float(_tw_applied.get("trim_in_s", 0.0))
            pin["trim_out_s"] = float(_tw_applied["trim_out_s"])
        elif pin.get("trim_in_s") is None:
            _rt_ch = chosen.get("recommended_trim")
            if isinstance(_rt_ch, (list, tuple)) and len(_rt_ch) == 2:
                try:
                    pin["trim_in_s"] = float(_rt_ch[0])
                    pin["trim_out_s"] = float(_rt_ch[1])
                except (TypeError, ValueError):
                    pass
    _dest_prom_sha = _file_sha256(dest)
    new_rec = {
        **({"qc_verdict": applied["qc_verdict"], "qc_defects": applied["qc_defects"]} if "qc_verdict" in applied else {}),
        **({"pin": pin, "pin_why": why} if pin else {}),
        "verdict": "PASS",
        "defects": list(chosen.get("defects") or []),
        "metrics": applied["metrics"],
        "take": chosen.get("take"),
        "clip_path": str(prov),
        "source_clip_path": str(prov),  # provenance: exclusion checks always go through this batch clip
        "copy_source_path": str(src),  # the file that was actually copied (may be a copy of the source)
        "candidate_path": chosen.get("candidate_path") or str(src),
        "batch_id": chosen.get("batch_id"),
        "fingerprint": chosen.get("fingerprint"),
        "sha256": chosen.get("sha256") or _dest_prom_sha,
        "copy_sha256": _dest_prom_sha,
        "selected_by": "promote-take",
        "promoted_by": pin.get("approved_by", "operator:promote-take") if pin else "operator:promote-take",
        "promoted_at": datetime.now().isoformat(timespec="seconds"),
        "previous_take": rec.get("take"),
        "previous_clip_path": rec.get("clip_path"),
        "candidates": cands,
    }
    audit.setdefault("per_shot_qc", {})[sid] = new_rec
    audit.setdefault("passed_clips", {})[sid] = str(dest)
    fps = audit.setdefault("render_fingerprints", {})
    if chosen.get("fingerprint"):
        fps[sid] = chosen["fingerprint"]
    else:
        fps.pop(sid, None)
    audit["failed_or_missing"] = [f for f in audit.get("failed_or_missing") or [] if f.get("shot_id") != sid]
    audit["passed_count"] = len(audit["passed_clips"])
    audit["failed_or_missing_count"] = len(audit["failed_or_missing"])
    _write_json_atomic(audit_path, audit)
    print(json.dumps({
        "success": True,
        "promoted": {"shot_id": sid, "take": chosen.get("take"), "clip_path": str(prov), "copy_source": str(src),
                     "canonical": str(dest),
                     "strip": strip_out, "previous_take": rec.get("take")},
    }, indent=2, ensure_ascii=False))
    return 0


def cmd_package(args) -> int:
    BatchPackager = _lazy("BatchPackager")
    ShotItem = _lazy("ShotItem")
    resolve_eval_shot = _lazy("resolve_eval_shot")
    pdir = Path(args.project_dir)
    manifest, _ = _load_manifest_and_bible(pdir)
    audit_path = pdir / "qc_audit_report.json"
    if audit_path.exists():
        audit_data = json.loads(audit_path.read_text(encoding="utf-8"))
        done_ids = {
            sid for sid, p in audit_data.get("passed_clips", {}).items()
            if Path(p).exists() and not _clip_integrity_bad(Path(p), (audit_data.get("per_shot_qc") or {}).get(sid))
        }
    else:
        done_ids = set(_discover_existing_clip_map(pdir, manifest).keys())

    pending_items: List["ShotItem"] = []
    for s in manifest.get("shots", []):
        sid = s["shot_id"]
        if not args.all and sid in done_ids:
            continue
        es = resolve_eval_shot(s, pdir)
        ff_raw = es.get("first_frame_path")
        ff = Path(ff_raw) if ff_raw else Path("")
        pending_items.append(
            ShotItem(
                shot_id=sid,
                prompt=es["compiled_prompt"],
                first_frame_path=ff,
                duration_s=float(es.get("duration_s", 10.0)),
                dialogue=es.get("dialogue") or "",
                speaker=es.get("speaker") or "",
                audio_mode=es.get("audio_mode") or "NATIVE_DIALOGUE",
                extra_refs=[Path(r) for r in (es.get("extra_refs") or []) if r and Path(r).exists()],
            )
        )

    out_root = pdir / "BATCHES_V2"
    batches = []
    for idx in range(0, len(pending_items), 6):
        chunk = pending_items[idx : idx + 6]
        bnum = (idx // 6) + 1
        bid = f"{args.batch_prefix}_{bnum:02d}"
        zp, _ = BatchPackager.create_batch_handoff(bid, chunk, out_root / bid)
        batches.append((bid, str(zp), len(chunk)))

    print(f"[+] Đã đóng gói {len(pending_items)} shots thành {len(batches)} batches tại {out_root}")
    return 0


def _sorted_ready_account_ids(mgr: "AccountManager") -> List[str]:
    """Lấy danh sách tài khoản READY ưu tiên tổng hạn mức (weekly + bonus) còn lại cao nhất trước."""
    AccountManager = _lazy("AccountManager")
    accs = [a for a in mgr.list_accounts() if a.get("status") == "READY"]
    accs.sort(
        key=AccountManager.get_effective_quota_pct,
        reverse=True,
    )
    return [a["id"] for a in accs]


def cmd_run_pool(args) -> int:
    """Ủy quyền điều phối sang `ParallelPoolEngine` (SessionLock + BusyAccountDetector + Dynamic Nx6 Queue + Self-Heal)."""
    AccountManager = _lazy("AccountManager")
    ParallelPoolEngine = _lazy("ParallelPoolEngine")
    send_halt = _lazy("send_halt")
    pdir = Path(args.project_dir)
    mgr = AccountManager()
    engine = ParallelPoolEngine(account_manager=mgr, sync_ui=True)
    res = engine.run_videos(
        project_dir=pdir,
        max_accounts=getattr(args, "max_accounts", None),
        max_rounds=int(args.max_rounds),
        auto_repair=not bool(getattr(args, "no_auto_repair", False)),
        simulate=bool(args.simulate),
        session_tag="cli_run_pool",
    )
    if res["status"] == "HALTED":
        res["halt_publication"] = send_halt.finish_publication() or "ALREADY_HALTED"
        res["broker_halt"] = send_halt.broker_halt()
        print(json.dumps({k: res.get(k) for k in ("status", "halted", "halt_publication", "broker_halt", "message")},
                         indent=2, ensure_ascii=False))
        print(send_halt.halted_line(res.get("halted")), file=sys.stderr)
        return send_halt.HALTED_EXIT_CODE
    print(
        f"[+] KẾT THÚC RUN-POOL ({res['status']}): "
        f"Đạt {res['passed_count']}/{res['total_shots']} shots. "
        f"Còn thiếu: {len(res['remaining_shot_ids'])}"
    )
    if res["status"] == "COMPLETED":
        return 0
    if res["status"] == "INTEGRITY_UNPERSISTED":
        # Same exit code as pool_runner (INTEGRITY_EXIT_CODE): a clip failed its receipt SHA and could not be recorded.
        print("[!] INTEGRITY_UNPERSISTED: a clip failed its receipt SHA-256 and could be neither listed in "
              "integrity_failed.json nor quarantined; the batch is UNCONFIRMED. Fix the batch dir, then reconcile "
              "by hand.", file=sys.stderr)
        return 5
    return 2 if res["status"] == "BLOCKED_NO_ACCOUNTS" else 1


def cmd_assemble(args) -> int:
    stage_timings = _lazy("stage_timings")
    with stage_timings.timed(Path(args.project_dir), "assemble") as span:
        code = int(_assemble(args) or 0)
        span.set(stage_timings.status_for_exit(code), exit_code=code)
        return code


def cmd_assemble_prewarm(args) -> int:
    """assemble_prewarm_v1 (SO6): the final pass's own input path, ending after Phase B of the settled colour scenes."""
    args.prewarm_open_shots = [x.strip() for x in str(args.open_shots or "").split(",") if x.strip()]
    sb_p = Path(args.project_dir) / "story_bible.json"
    try:   # the flag first: with it OFF (or no bible) nothing else is read, parsed or created
        wr = (json.loads(sb_p.read_text(encoding="utf-8")) or {}).get("world_rules") if sb_p.exists() else None
    except (OSError, ValueError, AttributeError):
        wr = None
    if not (isinstance(wr, dict) and wr.get("assemble_prewarm_v1") is True and wr.get("assemble_fast_v1") is True):
        print(json.dumps({"success": True, "prewarm": {"skipped": "flag_off"}}, ensure_ascii=False))
        return 0
    return int(_assemble(args) or 0)   # no stage_timings span: the prewarm must not count as a pipeline stage


def cmd_scene_review(args) -> int:
    """S1 group 14: build the per-scene contact sheets + facts, check the recorded verdicts, record one verdict."""
    _scene_review = _lazy("_scene_review")
    pdir = Path(args.project_dir)
    manifest, _bible = _load_manifest_and_bible(pdir)
    if args.action == "build":
        data = _scene_review.build(pdir, manifest, bible=_bible)
        print(json.dumps({"verdict_file": str(pdir / _scene_review.VERDICT_FILE),
                          "scenes": {k: {"shots": len(v["shots"]), "sheet": v.get("sheet", ""),
                                         "missing_clips": v["missing_clips"]} for k, v in data["scenes"].items()}},
                         indent=2, ensure_ascii=False))
        return 0
    if args.action == "check":
        statuses = _scene_review.check(pdir, manifest, bible=_bible)
        print(json.dumps(statuses, indent=2, ensure_ascii=False))
        return 1 if _scene_review.blocking(statuses) else 0
    proposal = None
    if getattr(args, "judge_proposal", None):
        from .core import inrun_judge as _ij
        proposal = _ij.read_proposal(Path(args.judge_proposal))
        if proposal is None or args.verdict or args.evidence or args.reviewer or args.self_review:
            print(json.dumps({"success": False, "error": "SCENE_REVIEW_INVALID",
                              "message": "--judge-proposal must be a readable proposal and takes no --verdict, "
                                         "--evidence, --reviewer or --self-review"}, ensure_ascii=False))
            return 2
    try:
        rec = _scene_review.record(pdir, manifest, args.scene or "", args.verdict or "", args.evidence or "",
                                   args.reviewer or "", self_review=bool(args.self_review), bible=_bible,
                                   **({"proposal": proposal} if proposal is not None else {}))
    except ValueError as exc:
        print(json.dumps({"success": False, "error": "SCENE_REVIEW_INVALID", "message": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"success": True, "scene": args.scene, "verdict": rec["verdict"]}, ensure_ascii=False))
    return 0


def cmd_still_row(args) -> int:
    """WP G8 (gap_g8_v1): the scene-row review on the approved stills, before video spend. build | check | record."""
    _scene_review = _lazy("_scene_review")
    _still_presence = _lazy("_still_presence")
    pdir = Path(args.project_dir)
    manifest, _bible = _load_manifest_and_bible(pdir)
    if not _scene_review.g8_enabled(_bible):
        print(json.dumps({"success": False, "error": "GAP_G8_OFF",
                          "message": "world_rules.gap_g8_v1 is not true: the still-row review is off for this film"}))
        return 2
    if args.action == "build":
        presence = None
        try:
            _f, summ = _still_presence.check_shots(list(manifest.get("shots") or []), _bible, pdir)
            presence = summ.get("rows")
        except Exception:  # noqa: BLE001 - the sheet and facts are still useful without the presence rows
            presence = None
        data = _scene_review.still_row_build(pdir, manifest, _bible, presence=presence)
        print(json.dumps({"verdict_file": str(pdir / _scene_review.STILL_VERDICT_FILE),
                          "scenes": {k: {"shots": len(v["shots"]), "sheet": v.get("sheet", ""),
                                         "pairs_posture": [p["posture"] for p in v["pairs"]]}
                                     for k, v in data["scenes"].items()}}, indent=2, ensure_ascii=False))
        return 0
    if args.action == "check":
        shots = [s for s in manifest.get("shots") or [] if isinstance(s, dict) and s.get("shot_id")]
        try:   # same rule as the video spec: a still with presence not OK needs a review, also alone in its scene
            presence = _still_presence.check_shots(shots, _bible, pdir)[1].get("rows") or {}
        except Exception:  # noqa: BLE001 - unmeasured is UNKNOWN, never OK
            presence = {}
        presence = {str(s["shot_id"]): presence.get(str(s["shot_id"])) or {"status": _still_presence.UNKNOWN}
                    for s in shots}
        statuses = _scene_review.still_row_check(pdir, manifest, _bible, presence=presence)
        print(json.dumps(statuses, indent=2, ensure_ascii=False))
        return 1 if _scene_review.still_row_blocking(statuses) else 0
    try:
        tiles = json.loads(Path(args.tiles).read_text(encoding="utf-8")) if args.tiles else {}
        rec = _scene_review.still_row_record(pdir, manifest, _bible, args.scene or "", args.verdict or "",
                                             args.evidence or "", args.reviewer or "", tiles,
                                             self_review=bool(args.self_review))
    except (OSError, ValueError) as exc:
        print(json.dumps({"success": False, "error": "STILL_ROW_INVALID", "message": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"success": True, "scene": args.scene, "verdict": rec["verdict"]}, ensure_ascii=False))
    return 0


def _kept_takes(pdir: Path, manifest: Dict[str, Any]) -> Tuple[Dict[str, Path], Dict[str, Any]]:
    """The kept takes and their QC records as ``assemble`` reads them (``take-review`` judges the same set).
    ValueError when the audit report cannot be used (truncated, not an object): nothing can be reviewed from it."""
    audit_path = pdir / "qc_audit_report.json"
    if not audit_path.exists():
        return _discover_existing_clip_map(pdir, manifest), {}
    try:
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{audit_path} cannot be read ({type(exc).__name__}): run qc-audit again") from exc
    reports = audit.get("per_shot_qc") if isinstance(audit, dict) else None
    passed = audit.get("passed_clips") if isinstance(audit, dict) else None
    if not isinstance(audit, dict) or any(x is not None and not isinstance(x, dict) for x in (reports, passed)):
        raise ValueError(f"{audit_path} is not a QC audit report: run qc-audit again")
    reports, passed = reports or {}, passed or {}
    clips = {sid: Path(p) for sid, p in passed.items()
             if isinstance(p, str) and Path(p).exists() and not _clip_integrity_bad(Path(p), reports.get(sid))}
    return clips, reports


def cmd_take_review(args) -> int:
    """take_drift_gate_v1: list the kept takes that need a verdict on their kept span, or record one verdict."""
    _take_review = _lazy("_take_review")
    pdir = Path(args.project_dir)
    manifest, _bible = _load_manifest_and_bible(pdir)
    try:
        clips, reports = _kept_takes(pdir, manifest)
    except ValueError as exc:
        print(json.dumps({"success": False, "error": "TAKE_REVIEW_INVALID", "message": str(exc)}, ensure_ascii=False))
        return 2
    if args.action == "check":
        statuses = _take_review.check(pdir, manifest, clips, reports)
        print(json.dumps({"verdict_file": str(pdir / _take_review.VERDICT_FILE), "shots": statuses},
                         indent=2, ensure_ascii=False))
        return 1 if _take_review.blocking(statuses) else 0
    try:
        rec = _take_review.record(pdir, manifest, clips, reports, args.shot or "", args.verdict or "",
                                  args.evidence or "", args.reviewer or "", self_review=bool(args.self_review))
    except ValueError as exc:
        print(json.dumps({"success": False, "error": "TAKE_REVIEW_INVALID", "message": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"success": True, "shot": args.shot, "verdict": rec["verdict"]}, ensure_ascii=False))
    return 0


def cmd_take_verdict(args) -> int:
    """take_verdict_v1: list the verdict status of every kept take, or record one verdict file."""
    _take_verdict = _lazy("_take_verdict")
    _trim_quality = _lazy("_trim_quality")
    pdir = Path(args.project_dir)
    manifest, _bible = _load_manifest_and_bible(pdir)
    try:
        clips, reports = _kept_takes(pdir, manifest)
    except ValueError as exc:
        print(json.dumps({"success": False, "error": "TAKE_VERDICT_INVALID", "message": str(exc)}, ensure_ascii=False))
        return 2
    if args.action == "check":
        statuses = _take_verdict.check(pdir, manifest, clips, reports)
        print(json.dumps({"verdict_dir": str(pdir / _take_verdict.VERDICT_DIR), "shots": statuses},
                         indent=2, ensure_ascii=False))
        return 1 if _take_verdict.blocking(statuses) else 0
    try:
        own = [_take_verdict.parse_evidence(x) for x in (args.evidence or [])]
        kept = None
        if args.kept_start is not None or args.kept_end is not None:
            kept = (float(args.kept_start if args.kept_start is not None else 0.0),
                    float(args.kept_end if args.kept_end is not None else float("nan")))
        window = None
        w_start, w_end = getattr(args, "window_start", None), getattr(args, "window_end", None)
        w_reason = getattr(args, "window_reason", None) or ""
        if w_start is not None or w_end is not None:   # trim_by_quality_v1: the picked window
            if not _trim_quality.enabled(_bible):
                raise ValueError("--window-start/--window-end need world_rules.trim_by_quality_v1")
            facts = _trim_quality.facts_of_record((reports or {}).get(args.shot or ""))
            from muse_studio.core import cinema_grammar_v3 as _cg3_tv

            _shot_tv = (
                next((s for s in (manifest.get("shots") or []) if isinstance(s, dict) and s.get("shot_id") == args.shot), None)
                if _cg3_tv.enabled(_bible)
                else None
            )
            problems = _trim_quality.validate_window(facts, w_start, w_end, reason=w_reason, evidence=own, shot=_shot_tv)
            if problems:
                raise ValueError("TRIM_WINDOW_REJECTED: " + "; ".join(problems))
            window = _trim_quality.window_record(facts or {}, w_start, w_end, w_reason)
        rec = _take_verdict.record(pdir, manifest, clips, reports, args.shot or "", args.verdict or "",
                                   args.reviewer or "", own, kept, self_review=bool(args.self_review),
                                   trim_window=window)
    except (ValueError, TypeError, OverflowError) as exc:
        print(json.dumps({"success": False, "error": "TAKE_VERDICT_INVALID", "message": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"success": True, "shot": args.shot, "verdict": rec["verdict"],
                      "evidence_items": len(rec["evidence"])}, ensure_ascii=False))
    return 0


def cmd_trim_facts(args) -> int:
    """trim_by_quality_v1: per kept take, the whole-take hard facts the QC recorded (forbidden spans, dialogue lines,
    stray words) as JSON plus one timestamped contact sheet (<= 1280 px). Reads the QC record only; writes
    <project>/trim_facts/. The reviewer picks the window from these and records it with `take-verdict record
    --window-start/--window-end`."""
    import subprocess
    _trim_quality = _lazy("_trim_quality")
    _take_verdict = _lazy("_take_verdict")
    pdir = Path(args.project_dir)
    manifest, bible = _load_manifest_and_bible(pdir)
    if not _trim_quality.enabled(bible):
        print(json.dumps({"enabled": False}))
        return 0
    try:
        clips, reports = _kept_takes(pdir, manifest)
    except ValueError as exc:
        print(json.dumps({"success": False, "error": "TRIM_FACTS_INVALID", "message": str(exc)}, ensure_ascii=False))
        return 2
    out_dir = pdir / "trim_facts"
    rows: Dict[str, Any] = {}
    for sid, clip in clips.items():
        if args.shot and sid != args.shot:
            continue
        facts = _trim_quality.facts_of_record((reports or {}).get(sid))
        if facts is None:
            rows[sid] = {"error": "no trim facts: re-run qc-audit with trim_by_quality_v1 on"}
            continue
        stem = _take_verdict.verdict_path(out_dir, sid).stem
        out_dir.mkdir(parents=True, exist_ok=True)
        facts_path = out_dir / f"{stem}.json"
        facts_path.write_text(json.dumps(facts, indent=2, ensure_ascii=False), encoding="utf-8")
        row: Dict[str, Any] = {"facts": str(facts_path), "current": facts["current"], "measured": facts["measured"],
                               "forbidden": len(facts["forbidden"]), "unmeasured": facts["unmeasured"]}
        try:
            row["sheet"] = _trim_quality.write_sheet(Path(clip), out_dir / f"{stem}.jpg", facts)["sheet"]
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            row["error"] = f"contact sheet: {type(exc).__name__}: {exc}"[:200]
        rows[sid] = row
    if args.shot and args.shot not in rows:
        rows[args.shot] = {"error": "not a kept take of this film"}
    ok = not any("error" in r for r in rows.values())
    print(json.dumps({"success": ok, "dir": str(out_dir), "shots": rows}, indent=2, ensure_ascii=False))
    return 0 if ok else 1


def cmd_temporal_check(args) -> int:
    """gap_g9_v1 (L88): temporal object-consistency check on the used window of every kept take.

    Flag OFF: prints ``enabled: false`` and writes nothing. Flag ON: writes TEMPORAL_REVIEW.json + window sheets and exits 1
    when a take needs a reviewer (WARN / REVIEW_REQUIRED / UNKNOWN). Never a PASS: NO_SIGNAL is the best status."""
    from studio_face import temporal_objects as _temporal
    pdir = Path(args.project_dir)
    manifest, bible = _load_manifest_and_bible(pdir)
    if not _temporal.enabled(bible):
        print(json.dumps({"enabled": False, "flag": _temporal.FLAG}, ensure_ascii=False))
        return 0
    try:
        clips, reports = _kept_takes(pdir, manifest)
    except ValueError as exc:
        print(json.dumps({"success": False, "error": "TEMPORAL_CHECK_INVALID", "message": str(exc)}, ensure_ascii=False))
        return 2
    result = _temporal.check_project(pdir, clips, reports, shots=args.shot or None)
    held = _temporal.blocking(result)
    summary = {sid: {"status": r["status"], "window": r["window"],
                     "events": [f'{e["code"]} {e["level"]} {e["t_start"]:.2f}-{e["t_end"]:.2f}s' for e in r["events"]],
                     "trim_candidate": r.get("trim_candidate"), "sheet": r.get("sheet")}
               for sid, r in result["shots"].items() if r["status"] != _temporal.NO_SIGNAL}
    print(json.dumps({"report": str(pdir / _temporal.REPORT_FILE), "counts": result["counts"], "needs_review": held,
                      "shots": summary}, indent=2, ensure_ascii=False))
    return 1 if held else 0


def _effective_beats(pdir: Path, bible: Any, beats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """R9-H05: shots are compiled from `beats.directed.json` when the director pass ran; it is authoritative only while
    fresh (source beats AND bible inputs hash-match), preserving authored causal keys from beats.json."""
    if not beats or not (pdir / "beats.directed.json").is_file():
        return beats
    try:
        from .core import director_wiring as _dw
        from .core import sequence_continuity as _seq_eb
        directed, state = _dw.read_directed(pdir, beats, bible if isinstance(bible, dict) else None)
    except Exception:
        return beats
    if state != "fresh" or not directed:
        return beats
    src_by_id = {
        str(b.get("beat_id") or "").strip(): b
        for b in beats
        if isinstance(b, dict) and str(b.get("beat_id") or "").strip()
    }
    # Input hashes alone cannot authenticate inserted rows or a reordered source.
    ids = [b.get("beat_id") for b in directed]
    if (len(src_by_id) != len(beats) or not all(isinstance(i, str) for i in ids)
            or len(set(ids)) != len(ids) or [i for i in ids if i in src_by_id] != list(src_by_id)):
        return beats
    fills = {}
    if len(ids) > len(beats):
        if not _dw.report_matches(pdir, beats, bible):
            return beats
        try:
            report = json.loads((pdir / _dw.REPORT_NAME).read_text(encoding="utf-8-sig"))
            for item in report.get("added", []) + report.get("kept_fills", []):
                fills[item["beat_id"]] = item
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return beats
        if report.get("beats_after") != len(ids) or set(fills) != set(ids) - set(src_by_id):
            return beats
    merged: List[Dict[str, Any]] = []
    for db in directed:
        row = dict(db)
        src_b = src_by_id.get(str(row.get("beat_id") or "").strip())
        if src_b:
            for ck in _seq_eb.CAUSAL_DEPENDENCY_KEYS:
                if ck in src_b:
                    row[ck] = src_b[ck]
            if not _beat_has_content(src_b):
                return beats
        else:
            item = fills[row["beat_id"]]
            meta = row.get("director_pass")
            anchor = item.get("anchor_beat_id")
            kind = item.get("class")
            if (not isinstance(meta, dict) or meta.get("inserted") is not True
                    or not isinstance(anchor, str) or anchor not in src_by_id
                    or not isinstance(kind, str) or not kind
                    or meta.get("anchor_beat_id") != anchor or meta.get("class") != kind
                    or not row["beat_id"].startswith(f"{anchor}__dp_")
                    or ("action_summary" in item and item["action_summary"] != row.get("action_summary"))):
                return beats
        merged.append(row)
    return merged


def _beat_has_content(beat: Dict[str, Any]) -> bool:
    return any(isinstance(beat.get(k), str) and beat[k].strip()
               for k in ("action_summary", "opening_state", "dialogue", "narration"))


def _beats_json_gap(pdir: Path, bible: Any, shots: Sequence[Any], beats: Sequence[Any]) -> List[str]:
    """R8-H04 / R9-H03 / R9-H05: a film assembled from beat-bound shots needs a readable, non-empty beats.json whose
    beats carry real content (not bare id stubs) and cover every beat the shots claim (including fresh directed fills).
    Legacy films (no beats.json and no model-first/continuity flag) are unaffected."""
    rules = (bible or {}).get("world_rules") if isinstance(bible, dict) else None
    strict = isinstance(rules, dict) and any(rules.get(k) is True for k in ("model_first_preprod_v1", "sequence_continuity_v1", "cinema_staging_v2"))
    has_file = (pdir / "beats.json").is_file()
    claimed = {str(s.get("beat_id") or "").strip() for s in shots if isinstance(s, dict) and s.get("beat_id")}
    beat_by_id = {
        str(b.get("beat_id") or "").strip(): b
        for b in beats
        if isinstance(b, dict) and str(b.get("beat_id") or "").strip()
    }
    known = set(beat_by_id.keys())
    out: List[str] = []
    if not has_file:
        if strict:
            out.append("BEATS_JSON_MISSING")
    elif not known:
        if strict or claimed:
            out.append("BEATS_JSON_EMPTY_OR_UNMAPPED")
    elif claimed - known:
        out.append("BEATS_JSON_EMPTY_OR_UNMAPPED")
    if has_file and known:
        if any(not _beat_has_content(beat_by_id[bid]) for bid in (claimed & known if claimed else known)):
            out.append("BEATS_JSON_MALFORMED_OR_STRIPPED")
    if has_file and (pdir / "PREPROD_REVIEW.json").is_file():
        # R9-H03: beats.json rewritten after the review (e.g. reduced to bare ids) no longer speaks for the reviewed film
        try:
            rep_h = json.loads((pdir / "PREPROD_REVIEW.json").read_text(encoding="utf-8-sig"))
            want_b = ((rep_h.get("reviewed_hashes") or {}).get("beats_sha256") if isinstance(rep_h, dict) else None)
            if isinstance(want_b, str) and want_b and hashlib.sha256((pdir / "beats.json").read_bytes()).hexdigest() != want_b:
                out.append("BEATS_JSON_CHANGED_AFTER_REVIEW")
        except (OSError, ValueError, AttributeError):
            out.append("BEATS_JSON_CHANGED_AFTER_REVIEW")
    return out


def _assemble(args) -> int:
    MasterAssembler = _lazy("MasterAssembler")
    NO_FINGERPRINT = _lazy("NO_FINGERPRINT")
    _scene_review = _lazy("_scene_review")
    _take_review = _lazy("_take_review")
    _take_verdict = _lazy("_take_verdict")
    _trim_quality = _lazy("_trim_quality")
    stale_audit_shots = _lazy("stale_audit_shots")
    pdir = Path(args.project_dir)
    manifest, bible = _load_manifest_and_bible(pdir)
    audit_path = pdir / "qc_audit_report.json"
    # assemble_prewarm_v1 (SO6): `assemble-prewarm` runs this same input path (same clip map, trims and gates' effects),
    # but a gate that would HOLD the master is skipped (its effect is simply not applied: a later key mismatch is only a
    # cache miss), nothing is printed or written for a hold, and the call ends after normalising the settled scenes.
    prewarm = getattr(args, "prewarm_open_shots", None) is not None
    if prewarm:
        wr = bible.get("world_rules") if isinstance(bible, dict) else None
        wr = wr if isinstance(wr, dict) else {}
        if not (wr.get("assemble_prewarm_v1") is True and wr.get("assemble_fast_v1") is True):
            # flag OFF (or fast path OFF): nothing is read, parsed or created
            print(json.dumps({"success": True, "prewarm": {"skipped": "flag_off"}}, ensure_ascii=False))
            return 0
        if not audit_path.exists():
            # no audit = no passed clip yet; a prewarm never falls back to raw BATCHES clips
            print(json.dumps({"success": True, "prewarm": {"skipped": "no_audit"}}, ensure_ascii=False))
            return 0

    clip_map: Dict[str, Path] = {}
    qc_reports: Dict[str, Dict[str, Any]] = {}
    if audit_path.exists():
        try:
            audit = json.loads(audit_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            print(json.dumps({
                "success": False,
                "error": "QC_AUDIT_UNREADABLE",
                "message": f"{audit_path} cannot be parsed ({type(exc).__name__}); re-run `qc-audit`. Nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1
        if not isinstance(audit, dict):
            print(json.dumps({
                "success": False,
                "error": "QC_AUDIT_UNREADABLE",
                "message": f"{audit_path} must be a JSON object; re-run `qc-audit`. Nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1
        if "audit_scope" in audit and not prewarm:   # (prewarm: the scoped audit carries the other shots' passes)
            # WP-S1: a wave-scoped audit carries other shots' verdicts as of an older run; never cut from it.
            print(json.dumps({
                "success": False,
                "error": "QC_AUDIT_PARTIAL",
                "message": f"{audit_path} is a scoped (partial) qc-audit; run a full `qc-audit` before assembling.",
            }, indent=2, ensure_ascii=False))
            return 1
        qc_reports = audit.get("per_shot_qc") if isinstance(audit.get("per_shot_qc"), dict) else {}
        # G13 / P0-05 / P0-07: single shared validator with effective_profile (no legacy SHA bypass, strict promote-take provenance)
        from .core import effective_profile as _ep_qc
        _mf_prod_on = isinstance((bible or {}).get("world_rules"), dict) and bible["world_rules"].get("model_first_preprod_v1") is True
        _man_shots_qc = {str(s.get("shot_id")): s for s in manifest.get("shots", []) if isinstance(s, dict) and s.get("shot_id")}
        qc_chk = _ep_qc.validate_qc_audit_records(
            audit,
            strict_model_first=_mf_prod_on,
            hash_fn=_file_sha256,
            pin_accepts_reject_fn=_pin_accepts_reject,
            manifest_shots=_man_shots_qc,
        )
        verdict_contradictions = qc_chk["verdict_contradictions"]
        sha_mismatches = qc_chk["sha_mismatches"]
        passed_map_raw = audit.get("passed_clips") if isinstance(audit.get("passed_clips"), dict) else {}
        for sid, p in passed_map_raw.items():
            if not isinstance(p, str) or not p.strip():
                continue
            rec = qc_reports.get(sid) if isinstance(qc_reports, dict) else None
            clip_p = Path(p)
            # The audit may predate an integrity failure: re-check the current exclusion list per clip.
            if clip_p.exists() and not _clip_integrity_bad(clip_p, rec):
                clip_map[sid] = clip_p
        if verdict_contradictions and not prewarm:
            print(json.dumps({
                "success": False,
                "error": "QC_VERDICT_CONTRADICTION",
                "shots": verdict_contradictions,
                "message": f"passed_clips contradicts per_shot_qc verdict for {', '.join(sorted(verdict_contradictions))}; "
                           "re-run qc-audit or promote explicitly with `promote-take --allow-qc-reject --why ...`. "
                           "Nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1
        if sha_mismatches and not prewarm:
            print(json.dumps({
                "success": False,
                "error": "CLIP_SHA256_MISMATCH",
                "shots": sha_mismatches,
                "message": f"clip bytes on disk differ from audited/promoted sha256 for {', '.join(sorted(sha_mismatches))}; "
                           "re-run qc-audit or promote-take before assembling. Nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1
        # M1: the audit must have been proven against the CURRENT design. A clip whose recorded render fingerprint no
        # longer matches its manifest shot (dialogue / KF / prompt / duration changed after the audit) is refused here,
        # before any render. A shot with no recorded fingerprint (legacy audit) needs --allow-unproven-audit.
        manifest_shots = {str(s.get("shot_id")): s for s in manifest.get("shots", []) if isinstance(s, dict)}
        stale = {sid: why for sid, why in stale_audit_shots(audit, manifest_shots, None, film=pdir).items()
                 if sid in clip_map}
        # A take the audit itself saw without any render sidecar (per-shot record has a "fingerprint" key that is empty:
        # hand-placed) cannot be proven against any design; it assembles as before, with a note. Only a recorded
        # mismatch, or an audit that says nothing about the shot's provenance, is refused.
        # R3-H03: in model-first production mode, empty-fingerprint hand-placed takes require explicit --allow-unproven-audit!
        hand_placed = sorted(sid for sid, why in stale.items() if why == NO_FINGERPRINT
                             and "fingerprint" in (qc_reports.get(sid) or {}) and not qc_reports[sid]["fingerprint"])
        if hand_placed and not _mf_prod_on:
            print(f"[!] audit recorded no render provenance for {', '.join(hand_placed)} (hand-placed take); "
                  "assembling unverified against the current design", file=sys.stderr)
            stale = {sid: why for sid, why in stale.items() if sid not in hand_placed}
        if bool(getattr(args, "allow_unproven_audit", False)):
            unproven = sorted(sid for sid, why in stale.items() if why == NO_FINGERPRINT)
            if unproven:
                print(f"[!] --allow-unproven-audit: no render fingerprint recorded for {', '.join(unproven)}; "
                      "assembling their clips unverified against the current design", file=sys.stderr)
            stale = {sid: why for sid, why in stale.items() if why != NO_FINGERPRINT}
        if prewarm:   # a stale shot is left out of the prewarm cut; the final pass refuses it as before
            clip_map = {sid: p for sid, p in clip_map.items() if sid not in stale}
            stale = {}
        if stale:
            print(json.dumps({
                "success": False,
                "error": "QC_AUDIT_STALE",
                "stale_shots": stale,
                "message": f"{audit_path} was not produced for the current design of {', '.join(sorted(stale))} "
                           "(dialogue, keyframe, prompt or duration changed after the audit, or the audit recorded "
                           "no render fingerprint). Re-render if needed and rerun `qc-audit`; nothing was assembled."
                           " Legacy audits without fingerprints only: --allow-unproven-audit.",
            }, indent=2, ensure_ascii=False))
            return 1
        if not clip_map and prewarm:
            return 0
        if not clip_map:
            # An audit exists and nothing passed it: never fall back to raw (unverified) BATCHES clips.
            print(json.dumps({
                "success": False,
                "error": "NO_QC_PASSED_CLIPS",
                "message": f"{audit_path} lists no passed clip on disk. Re-render or fix the rejected shots and "
                           "rerun qc-audit before assembling. Raw BATCHES clips are used only when no audit exists.",
            }, indent=2, ensure_ascii=False))
            return 1
    else:
        _mf_prod_no_audit = isinstance((bible or {}).get("world_rules"), dict) and bible["world_rules"].get("model_first_preprod_v1") is True
        if _mf_prod_no_audit and not prewarm:
            print(json.dumps({
                "success": False,
                "error": "QC_AUDIT_REQUIRED",
                "message": f"{audit_path} is missing; production model-first assembly refuses raw BATCHES fallback without qc-audit.",
            }, indent=2, ensure_ascii=False))
            return 1
        clip_map = _discover_existing_clip_map(pdir, manifest)

    cut_ids: Set[str] = set()
    if _scene_review.enabled(bible):
        # S1 group 14 (flag scene_row_review_v1): each scene row is reviewed as one row BEFORE the master (C10 / C11).
        statuses = _scene_review.check(pdir, manifest, clip_map, bible=bible)
        held = _scene_review.blocking(statuses)
        if held and not prewarm:
            _scene_review.build(pdir, manifest, clips=clip_map, bible=bible)   # sheets + facts for the reviewer; verdicts are kept
            print(json.dumps({
                "success": False,
                "error": "SCENE_REVIEW_PENDING",
                "scenes": held,
                "verdict_file": str(pdir / _scene_review.VERDICT_FILE),
                "message": f"{len(held)} scene row(s) have no settled review ({', '.join(held)}). Look at "
                           f"{pdir / _scene_review.SHEET_DIR}/<scene>.jpg, then record PASS / RESTAGE / CUT with "
                           "`scene-review record`; RESTAGE is fixed at stage 3, not by assembling. Nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1
        cut_ids = set(_scene_review.cut_shot_ids(manifest, statuses, bible))   # a scene recorded CUT is not in the master
        if cut_ids:
            print(f"[!] scene review: CUT scene shots left out of the master: {', '.join(sorted(cut_ids))}", file=sys.stderr)
            orig_shots = [x for x in manifest.get("shots", []) if isinstance(x, dict)]
            orig_index = {str(x.get("shot_id")): idx for idx, x in enumerate(orig_shots)}
            surviving_shots = [x for x in orig_shots if str(x.get("shot_id")) not in cut_ids]
            manifest = {**manifest, "shots": surviving_shots}
            clip_map = {k: v for k, v in clip_map.items() if k not in cut_ids}
            if not manifest["shots"]:
                print(json.dumps({"success": False, "error": "SCENE_REVIEW_ALL_CUT",
                                  "message": "every scene row is recorded CUT: nothing is left to assemble."}, indent=2))
                return 1
            # G15: re-verify spatial/cross-scene causality across every newly adjacent boundary created by CUT!
            if not prewarm:
                from .core import sequence_continuity as _seq_cut
                seq_strict = _seq_cut.enabled(bible)
                broken_cuts: List[Dict[str, Any]] = []
                for idx_s in range(1, len(surviving_shots)):
                    prev_s, curr_s = surviving_shots[idx_s - 1], surviving_shots[idx_s]
                    p_id, c_id = str(prev_s.get("shot_id") or ""), str(curr_s.get("shot_id") or "")
                    if orig_index.get(c_id, 0) - orig_index.get(p_id, 0) > 1:
                        issues = _seq_cut.detect_pair_transition_issues(prev_s, curr_s)
                        if not seq_strict:
                            issues = [x for x in issues if x.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_")]
                        if issues:
                            broken_cuts.append({"from": p_id, "to": c_id, "issues": issues})
                _beats_cut: List[Dict[str, Any]] = []
                if (pdir / "beats.json").is_file():
                    try:
                        _raw_bc = json.loads((pdir / "beats.json").read_text(encoding="utf-8-sig"))
                        if isinstance(_raw_bc, list):
                            _beats_cut = _raw_bc
                        elif isinstance(_raw_bc, dict) and isinstance(_raw_bc.get("beats"), list):
                            _beats_cut = list(_raw_bc["beats"])
                        else:
                            broken_cuts.append({"from": "beats.json", "to": "assemble", "issues": ["BEATS_JSON_MALFORMED"]})
                    except (OSError, ValueError):
                        broken_cuts.append({"from": "beats.json", "to": "assemble", "issues": ["BEATS_JSON_UNREADABLE"]})
                _beats_cut = _effective_beats(pdir, bible, _beats_cut)
                for pb_cut in _seq_cut.merge_and_check_causal_dependencies(_beats_cut, surviving_shots, all_shots=orig_shots, bible=bible):
                    broken_cuts.append({"from": pb_cut["required_id"], "to": pb_cut["shot_id"], "issues": [pb_cut["issue"]]})
                if not any("BEATS_JSON_" in str(x) for bc in broken_cuts for x in bc.get("issues", [])):
                    for _gap in _beats_json_gap(pdir, bible, orig_shots, _beats_cut):
                        broken_cuts.append({"from": "beats.json", "to": "assemble", "issues": [_gap]})
                if broken_cuts:
                    print(json.dumps({
                        "success": False,
                        "error": "POST_CUT_CONTINUITY_BROKEN",
                        "cut_shots": sorted(cut_ids),
                        "broken_cuts": broken_cuts,
                        "message": "CUT removed a required bridge/transition and left an unmotivated jump in the "
                                   "surviving EDL; add a bridge/time-card or revise the scene cut. Nothing was assembled.",
                    }, indent=2, ensure_ascii=False))
                    return 1

    tq_cap_reports = qc_reports   # trim_by_quality_v1: only a measured drift cap limits a picked window
    if _take_review.enabled(bible):
        # take_drift_gate_v1: a kept take the gate did not really judge needs a verdict on its kept span first.
        statuses = _take_review.check(pdir, manifest, clip_map, qc_reports)
        held = _take_review.blocking(statuses)
        if held and not prewarm:
            try:
                _take_review.build(pdir, manifest, clip_map, qc_reports)
            except ValueError as exc:   # the unreadable verdict file is already reported as INVALID per shot
                print(f"[!] take review: {exc}", file=sys.stderr)
            print(json.dumps({
                "success": False,
                "error": "TAKE_DRIFT_REVIEW_PENDING",
                "shots": {sid: statuses[sid] for sid in held},
                "verdict_file": str(pdir / _take_review.VERDICT_FILE),
                "message": f"{len(held)} kept take(s) were not judged by the take-drift gate and have no PASS review "
                           f"({', '.join(held)}). Watch the kept span of each clip, then record PASS / RETAKE with "
                           "`take-review <project> record`; run `qc-audit` first when a shot says so. "
                           "Nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1
        qc_reports = _take_review.capped_reports(qc_reports, clip_map)

    if _take_verdict.enabled(bible):
        # take_verdict_v1: every kept take needs a recorded, evidence-backed verdict for THIS clip; FAIL, a stale hash and
        # a FLAGGED take without a kept span hold the master.
        statuses = _take_verdict.check(pdir, manifest, clip_map, qc_reports)
        held = _take_verdict.blocking(statuses)
        if held and not prewarm:
            print(json.dumps({
                "success": False,
                "error": "TAKE_VERDICT_MISSING",
                "shots": {sid: statuses[sid] for sid in held},
                "verdict_dir": str(pdir / _take_verdict.VERDICT_DIR),
                "message": f"{len(held)} kept take(s) have no valid verdict ({', '.join(held)}). Watch each take, then "
                           "record PASS / FLAGGED (with --kept-start/--kept-end) / FAIL with `take-verdict <project> "
                           "record`; FAIL is retaken, not assembled. Nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1
        if _trim_quality.enabled(bible):   # trim_by_quality_v1: the reviewer's picked window, validated again now
            from muse_studio.core import cinema_grammar_v3 as _cg3_aw

            _v3_shots_aw = (
                {str(s.get("shot_id")): s for s in (manifest.get("shots") or []) if isinstance(s, dict) and s.get("shot_id")}
                if _cg3_aw.enabled(bible)
                else None
            )
            qc_reports, tq_held = _trim_quality.apply_windows(
                qc_reports, statuses, {sid: _take_verdict._read(_take_verdict.verdict_path(pdir, sid)) or {}
                                       for sid in statuses}, _take_verdict.OK_STATUSES, cap_reports=tq_cap_reports,
                shots_by_id=_v3_shots_aw)
            if tq_held and not prewarm:
                print(json.dumps({"success": False, "error": "TRIM_WINDOW_REJECTED", "shots": tq_held,
                                  "message": f"{len(tq_held)} picked window(s) fail validation; record a valid window "
                                             "(or none) with `take-verdict <project> record`. Nothing was assembled."},
                                 indent=2, ensure_ascii=False))
                return 1
        qc_reports = _take_verdict.capped_reports(qc_reports, _take_verdict.kept_flagged(statuses))
        tv_statuses = statuses
    else:
        tv_statuses = {}

    from studio_face import temporal_objects as _temporal
    if _temporal.enabled(bible) and not prewarm:   # (prewarm: the gate is slow and only ever holds; skipped)
        # gap_g9_v1 (L88): an object that pops in / morphs inside the used window holds the master until a reviewer
        # clears it in the take verdict of THIS clip, or the trim is re-pinned and re-checks NO_SIGNAL.
        t_result = _temporal.check_project(pdir, clip_map, qc_reports)
        verdicts: Dict[str, Any] = {sid: _take_verdict._read(_take_verdict.verdict_path(pdir, sid))
                                    for sid, row in tv_statuses.items()
                                    if row.get("status") in _take_verdict.OK_STATUSES}
        cleared = set(_temporal.reviewed(t_result, verdicts))
        held = [sid for sid in _temporal.blocking(t_result) if sid not in cleared]
        if held:
            print(json.dumps({
                "success": False,
                "error": "TEMPORAL_REVIEW_PENDING",
                "report": str(pdir / _temporal.REPORT_FILE),
                "shots": {sid: {k: t_result["shots"][sid].get(k) for k in ("status", "window", "trim_candidate", "sheet")}
                          for sid in held},
                "message": f"{len(held)} kept take(s) show an object popping in or changing inside the used window "
                           f"({', '.join(held)}). Watch each window sheet; then re-pin a clean trim (`promote-take`), or "
                           f"record a take verdict with reviewer evidence `START-END|{_temporal.REVIEW_CHECK}|<what you "
                           "saw>|ok` covering each flagged span. Nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1

    shot_ids = [str(s["shot_id"]) for s in manifest.get("shots", [])]
    missing_shots = [sid for sid in shot_ids if sid not in clip_map]
    allow_missing = bool(getattr(args, "allow_missing", False))
    if prewarm:   # missing shots are normal while takes are still arriving
        pass
    elif missing_shots and not allow_missing:
        print(json.dumps({
            "success": False,
            "error": "MISSING_SHOTS",
            "total_shots": len(shot_ids),
            "shots_found": len(shot_ids) - len(missing_shots),
            "missing_shots": missing_shots,
            "message": f"{len(missing_shots)} of {len(shot_ids)} manifest shots have no usable clip "
                       f"({', '.join(missing_shots)}). Clips under {MIN_CLIP_BYTES} bytes are ignored (see the "
                       "'clip skipped' lines above). Fix them, or pass --allow-missing to assemble a partial master.",
        }, indent=2, ensure_ascii=False))
        return 1
    if missing_shots and not prewarm:
        print(f"[!] --allow-missing: assembling {len(shot_ids) - len(missing_shots)}/{len(shot_ids)} shots; "
              f"missing: {', '.join(missing_shots)}", file=sys.stderr)
        # H08: missing shots skipped by --allow-missing can also drop a scene bridge; re-check newly adjacent cuts!
        from .core import sequence_continuity as _seq_miss
        _seq_strict_m = _seq_miss.enabled(bible)
        _all_sh_m = [x for x in manifest.get("shots", []) if isinstance(x, dict)]
        _idx_m = {str(x.get("shot_id")): idx for idx, x in enumerate(_all_sh_m)}
        _kept_m = [x for x in _all_sh_m if str(x.get("shot_id")) in clip_map]
        _broken_m: List[Dict[str, Any]] = []
        for _im in range(1, len(_kept_m)):
            _ps, _cs = _kept_m[_im - 1], _kept_m[_im]
            _pid, _cid = str(_ps.get("shot_id") or ""), str(_cs.get("shot_id") or "")
            if _idx_m.get(_cid, 0) - _idx_m.get(_pid, 0) > 1:
                _iss = _seq_miss.detect_pair_transition_issues(_ps, _cs)
                if not _seq_strict_m:
                    _iss = [x for x in _iss if x.startswith("SEQ_CROSS_SCENE_UNMOTIVATED_")]
                if _iss:
                    _broken_m.append({"from": _pid, "to": _cid, "issues": _iss})
        _beats_miss: List[Dict[str, Any]] = []
        if (pdir / "beats.json").is_file():
            try:
                _raw_bm = json.loads((pdir / "beats.json").read_text(encoding="utf-8-sig"))
                if isinstance(_raw_bm, list):
                    _beats_miss = _raw_bm
                elif isinstance(_raw_bm, dict) and isinstance(_raw_bm.get("beats"), list):
                    _beats_miss = list(_raw_bm["beats"])
                else:
                    _broken_m.append({"from": "beats.json", "to": "assemble", "issues": ["BEATS_JSON_MALFORMED"]})
            except (OSError, ValueError):
                _broken_m.append({"from": "beats.json", "to": "assemble", "issues": ["BEATS_JSON_UNREADABLE"]})
        _beats_miss = _effective_beats(pdir, bible, _beats_miss)
        for _pbm in _seq_miss.merge_and_check_causal_dependencies(_beats_miss, _kept_m, all_shots=_all_sh_m, bible=bible):
            _broken_m.append({"from": _pbm["required_id"], "to": _pbm["shot_id"], "issues": [_pbm["issue"]]})
        if not any("BEATS_JSON_" in str(x) for bm in _broken_m for x in bm.get("issues", [])):
            for _gapm in _beats_json_gap(pdir, bible, _all_sh_m, _beats_miss):
                _broken_m.append({"from": "beats.json", "to": "assemble", "issues": [_gapm]})
        if _broken_m:
            print(json.dumps({
                "success": False,
                "error": "POST_CUT_CONTINUITY_BROKEN",
                "missing_shots": missing_shots,
                "broken_cuts": _broken_m,
                "message": "--allow-missing dropped a required bridge/transition and created an unmotivated jump; nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1
    elif not prewarm:
        # R9-H03: full-clip assemble (no CUT / no --allow-missing) on a beat-bound strict film OR any project with
        # beats.json on disk still enforces beats.json integrity and causal dependency mapping before assembling!
        _all_sh_n = [x for x in manifest.get("shots", []) if isinstance(x, dict)]
        _rules_n = (bible or {}).get("world_rules") if isinstance(bible, dict) else None
        _strict_n = isinstance(_rules_n, dict) and any(
            _rules_n.get(k) is True for k in ("model_first_preprod_v1", "sequence_continuity_v1", "cinema_staging_v2")
        )
        _has_beats_n = (pdir / "beats.json").is_file()
        _has_beat_ids_n = any(bool(str(s.get("beat_id") or "").strip()) for s in _all_sh_n)
        if _has_beats_n or (_strict_n and _has_beat_ids_n):
            from .core import sequence_continuity as _seq_norm
            _broken_n: List[Dict[str, Any]] = []
            _beats_norm: List[Dict[str, Any]] = []
            if _has_beats_n:
                try:
                    _raw_bn = json.loads((pdir / "beats.json").read_text(encoding="utf-8-sig"))
                    if isinstance(_raw_bn, list):
                        _beats_norm = _raw_bn
                    elif isinstance(_raw_bn, dict) and isinstance(_raw_bn.get("beats"), list):
                        _beats_norm = list(_raw_bn["beats"])
                    else:
                        _broken_n.append({"from": "beats.json", "to": "assemble", "issues": ["BEATS_JSON_MALFORMED"]})
                except (OSError, ValueError):
                    _broken_n.append({"from": "beats.json", "to": "assemble", "issues": ["BEATS_JSON_UNREADABLE"]})
            _beats_norm = _effective_beats(pdir, bible, _beats_norm)
            for _pbn in _seq_norm.merge_and_check_causal_dependencies(_beats_norm, _all_sh_n, all_shots=_all_sh_n, bible=bible):
                _broken_n.append({"from": _pbn["required_id"], "to": _pbn["shot_id"], "issues": [_pbn["issue"]]})
            if not any("BEATS_JSON_" in str(x) for bn in _broken_n for x in bn.get("issues", [])):
                for _gapn in _beats_json_gap(pdir, bible, _all_sh_n, _beats_norm):
                    _broken_n.append({"from": "beats.json", "to": "assemble", "issues": [_gapn]})
            if _broken_n:
                print(json.dumps({
                    "success": False,
                    "error": "POST_CUT_CONTINUITY_BROKEN",
                    "broken_cuts": _broken_n,
                    "message": "beats.json integrity or causal continuity check failed before assemble; nothing was assembled.",
                }, indent=2, ensure_ascii=False))
                return 1

    # C03 (G15): compute current EDL BEFORE assembling and enforce against any reviewed EDL lock!
    _pre_edl: Optional[Dict[str, Any]] = None
    if not prewarm:
        from .core import edl_lock as _edl_pre
        _reviewed_edl = None
        try:
            _reviewed_edl = _edl_pre.load_reviewed_edl(pdir)
        except (OSError, ValueError) as _edl_exc:
            print(json.dumps({
                "success": False,
                "error": "EDL_LOCK_UNREADABLE",
                "message": f"Reviewed EDL lock cannot be read ({type(_edl_exc).__name__}); nothing was assembled.",
            }, indent=2, ensure_ascii=False))
            return 1
        if _reviewed_edl is not None:
            _kept_shots_edl = [s for s in (manifest.get("shots") or []) if isinstance(s, dict) and str(s.get("shot_id")) in clip_map]
            _pre_edl = _edl_pre.compute_edl(_kept_shots_edl, clip_map, qc_reports)
            _edl_chk = _edl_pre.check_edl_staleness(_reviewed_edl, _pre_edl)
            if _edl_chk["stale"]:
                print(json.dumps({
                    "success": False,
                    "error": "EDL_LOCK_STALE",
                    "recorded_sha256": _edl_chk["recorded_sha256"],
                    "current_sha256": _edl_chk["current_sha256"],
                    "changed_shots": _edl_chk["changed_shots"],
                    "message": "Current shot order, clip hashes, or trim windows differ from the reviewed EDL lock; "
                               "re-review the updated EDL before assembling. Nothing was assembled.",
                }, indent=2, ensure_ascii=False))
                return 1

    out_mp4 = Path(args.output) if args.output else (pdir / "MASTER_OUTPUT" / "final_master_1080p.mp4")
    _prev_prune_env = os.environ.get("STUDIO_PRUNE_ASSEMBLE_SCRATCH")
    if getattr(args, "prune_scratch", False) and not prewarm:
        os.environ["STUDIO_PRUNE_ASSEMBLE_SCRATCH"] = "1"
    from studio_face import readable_insert as _ri_asm
    _pass_project_dir = _ri_asm.enabled(bible)
    try:
        res = MasterAssembler.assemble_project(
            **({"prewarm_open_shots": set(args.prewarm_open_shots)} if prewarm else {}),
            shots_manifest=manifest,
            clip_paths_by_shot=clip_map,
            output_mp4=out_mp4,
            story_bible=bible,
            **({"project_dir": pdir} if _pass_project_dir else {}),
            qc_reports=qc_reports,
            bgm_path=Path(args.bgm) if args.bgm else None,
            room_tone_path=Path(args.room_tone) if args.room_tone else None,
            capcut_draft=args.capcut_draft,
            color_mood=getattr(args, "color_mood", "cinematic_neutral"),
            enable_film_grain=not bool(getattr(args, "no_grain", False)),
            # Legacy callers pass a partial namespace. Leave absent options to
            # the assembler defaults and preserve the original call signature.
            **({"enable_character_tags": not bool(args.no_character_tags)} if hasattr(args, "no_character_tags") else {}),
            **({"native_post": bool(args.native_post)} if hasattr(args, "native_post") else {}),
            enable_voice_timbre_lock=not bool(getattr(args, "no_timbre_lock", False)),
            enable_j_l_cuts=not bool(getattr(args, "no_jl_cuts", False)),
            with_titles=bool(getattr(args, "with_titles", False)),
            export_stems=not bool(getattr(args, "no_stems", False)),
            build_promo_kit=bool(getattr(args, "promo_kit", False)),
        )
    finally:
        if getattr(args, "prune_scratch", False) and not prewarm:
            if _prev_prune_env is None:
                os.environ.pop("STUDIO_PRUNE_ASSEMBLE_SCRATCH", None)
            else:
                os.environ["STUDIO_PRUNE_ASSEMBLE_SCRATCH"] = _prev_prune_env
    if prewarm:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if isinstance(res, dict) and res.get("success", True) is not False else 1
    if isinstance(res, dict):
        res["total_shots"] = len(shot_ids)
        res["missing_shots"] = missing_shots
        if cut_ids:
            res["scene_review_cut_shots"] = sorted(cut_ids)
    gate_fail = (not isinstance(res, dict)) or (res.get("success") is False)
    _mf_assemble_on = isinstance((bible or {}).get("world_rules"), dict) and bible["world_rules"].get("model_first_preprod_v1") is True
    if not gate_fail and isinstance(res, dict) and not out_mp4.is_file():
        if _mf_assemble_on or ("master_lock" in res) or ("output_mp4" in res):
            gate_fail = True
            res["success"] = False
            res["error"] = "MASTER_OUTPUT_MISSING"
    if not gate_fail and isinstance(res, dict) and out_mp4.is_file():
        try:
            _out_mp4_size = out_mp4.stat().st_size
        except OSError:
            _out_mp4_size = 0
        if _out_mp4_size <= 0:
            gate_fail = True
            res["success"] = False
            res["error"] = "MASTER_OUTPUT_EMPTY"
    if not gate_fail and isinstance(res, dict) and out_mp4.is_file():
        from .core import edl_lock as _edl
        _kept_edl_shots = [s for s in (manifest.get("shots") or []) if isinstance(s, dict) and str(s.get("shot_id")) in clip_map]
        edl_doc = _pre_edl or _edl.compute_edl(_kept_edl_shots, clip_map, qc_reports)
        _ml_path = out_mp4.parent / "master_lock.json"
        _tl_ok = False
        if not _ml_path.is_file():
            gate_fail = True
            res["success"] = False
            res["error"] = "MASTER_LOCK_MISSING"
        else:
            try:
                _ml_doc = json.loads(_ml_path.read_text(encoding="utf-8"))
                if not isinstance(_ml_doc, dict):
                    raise ValueError("master_lock.json must be a JSON object")
                _ml_sha = str(_ml_doc.get("sha256") or "").strip().lower()
                _mp4_sha = _file_sha256(out_mp4)
                if (
                    str(_ml_doc.get("master_mp4") or "") != out_mp4.name
                    or not _mp4_sha
                    or _ml_sha != _mp4_sha.lower()
                ):
                    gate_fail = True
                    res["success"] = False
                    res["error"] = "MASTER_LOCK_SHA_MISMATCH"
                else:
                    _tl_chk = _edl.verify_master_timeline(edl_doc, _ml_doc)
                    if not _tl_chk["ok"]:
                        gate_fail = True
                        res["success"] = False
                        res["error"] = "EDL_TIMELINE_MISMATCH"
                        res["edl_timeline_check"] = _tl_chk
                    else:
                        _tl_ok = True
            except (OSError, ValueError):
                gate_fail = True
                res["success"] = False
                res["error"] = "MASTER_LOCK_UNREADABLE"
        if _tl_ok:
            _edl.write_edl_lock(out_mp4.parent, edl_doc)
    if isinstance(res, dict) and res.get("success", True) is not False:
        gate = _master_story_fact_gate(pdir, bible, out_mp4)
        if gate is not None:
            res["story_fact_audit"] = gate
            if not gate["ok"]:
                gate_fail = True
                res["success"] = False
                res["error"] = "STORY_FACT_MISSING"
    if getattr(args, "prune_scratch", False):
        res["scratch_prune"] = MasterAssembler.prune_assemble_scratch(out_mp4)
    if not getattr(args, "no_ui_sync", False):
        sync_project_to_web_ui(pdir)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 1 if gate_fail else 0


def _master_story_fact_gate(pdir: Path, bible: Any, out_mp4: Path) -> Optional[Dict[str, Any]]:
    """WP-MF item 2: with ``model_first_preprod_v1`` the master runs ``story_fact_audit --fail-on-missing-high`` on the
    assembled MP4 (cards credited from its master_lock.json, carriers only from shots in its shot_timeline). None with
    the flag off (no change); ``ok`` False on any HIGH fact of a compiled shot without a carrier, a HIGH fact carried
    only by a card shown too briefly to read, an unread SRT or an unverified master lock. The full report is written
    next to the master as ``story_fact_audit.json``."""
    rules = (bible or {}).get("world_rules") if isinstance(bible, dict) else None
    if not (isinstance(rules, dict) and rules.get("model_first_preprod_v1") is True):
        return None
    from .core.story_fact_audit import audit_project
    try:
        rep = audit_project(pdir, master_path=Path(out_mp4))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        rep = {"missing_high": 0, "audit_error": f"{type(exc).__name__}: {exc}"[:200]}
    from .core.story_fact_audit import card_read_s
    high = [f for f in rep.get("facts") or [] if isinstance(f, dict) and f.get("severity") == "HIGH"]
    # a fact only an SRT cue states (shot_id None) fails the master when its line is one condense dropped: preprod
    # raised it HARD (CONDENSE_DROPPED_FACT) and the model restores it on screen. Any other cue-only fact (a number a
    # cue break splits, "$24" / "thousand") is listed, not failed: no patch could clear it
    from .core.preprod_review import dropped_segment
    unplaced = [f for f in high if f.get("status") == "MISSING_CARRIER" and not f.get("shot_id")]
    has_condense_full = (pdir / "preprod" / "segments_full.json").is_file()
    asr_impacted = bool(rep.get("trimmed_out_shots") or rep.get("asr_unverified_shots"))
    if rep.get("source_kind") in ("fountain", "story_facts") or not has_condense_full or asr_impacted:
        # H10 / R3-C05: only exempt a cue-break fragment when condense ran (segments_full.json exists) AND ASR did not drop/fail it!
        dropped = list(unplaced)
    else:
        dropped = [f for f in unplaced if dropped_segment(pdir, f) is not None]
    missing = [f for f in high if f.get("status") == "MISSING_CARRIER" and f.get("shot_id")] + dropped
    source_only = [f for f in unplaced if f not in dropped]
    # a fact carried only by burned-in cards must stay up long enough to read (lock super_log t0 / t1)
    lock_doc: Dict[str, Any] = {}
    cards: Dict[str, Dict[str, Any]] = {}
    inserts: Dict[str, Dict[str, Any]] = {}   # readable_insert_v1: lock insert_log, one per shot
    try:
        raw_lock = json.loads((Path(out_mp4).parent / "master_lock.json").read_text(encoding="utf-8-sig"))
        if isinstance(raw_lock, dict):
            lock_doc = raw_lock
            cards = {str(x.get("shot_id")): x for x in lock_doc.get("super_log") or []
                     if isinstance(x, dict) and x.get("kind") == "card"}
            from studio_face import readable_insert as _ri0
            if _ri0.enabled(bible):      # flag OFF: the key is never read (a stray insert_log cannot crash the gate)
                from .core.story_fact_audit import parse_insert_log
                inserts = parse_insert_log(lock_doc)[0]
    except (OSError, ValueError, AttributeError, TypeError):
        cards = {}
    from studio_face import readable_insert as _ri
    on_picture = {"scene_card_overlay", _ri.FIELD}
    unreadable = []
    for f in high:
        hits = f.get("carriers") or [] if f.get("status") == "CARRIED" else []
        if not hits or any(h.get("field") not in on_picture for h in hits):
            continue
        def _log(h: Dict[str, Any]) -> Dict[str, Any]:
            src = inserts if h.get("field") == _ri.FIELD else cards
            return src.get(str(h.get("shot_id"))) or {}

        def _shown(h: Dict[str, Any]) -> float:
            c = _log(h)
            try:
                t0_raw, t1_raw = c.get("t0_s"), c.get("t1_s")
                if isinstance(t0_raw, bool) or isinstance(t1_raw, bool):
                    return 0.0
                t0, t1 = float(t0_raw), float(t1_raw)
                if not (math.isfinite(t0) and math.isfinite(t1)) or t1 <= t0:
                    return 0.0
                # R3-06: clamp visibility strictly inside actual master bounds [0, master_dur]
                v0 = max(0.0, t0)
                md_raw = lock_doc.get("duration_s")
                if isinstance(md_raw, (int, float)) and not isinstance(md_raw, bool) and math.isfinite(float(md_raw)) and float(md_raw) > 0.0:
                    v1 = min(t1, float(md_raw))
                else:
                    v1 = t1
                return max(0.0, v1 - v0)
            except (TypeError, ValueError):
                return 0.0

        def _need(h: Dict[str, Any]) -> float:
            txt = str(_log(h).get("text") or "")
            return _ri.read_s(txt) if h.get("field") == _ri.FIELD else card_read_s(txt)
        # card-only facts keep the original pick (longest shown); with an insert the best margin decides
        best = max(hits, key=(lambda h: _shown(h) - _need(h)) if any(h.get("field") == _ri.FIELD for h in hits)
                   else _shown)
        need = _need(best)
        if _shown(best) < need - (_ri.EPS_S if best.get("field") == _ri.FIELD else 0.0):
            unreadable.append({"kind": f.get("kind"), "text": f.get("text"), "shot_id": best.get("shot_id"),
                               "shown_s": round(_shown(best), 2), "needs_s": round(need, 2)})
    errors = {k: rep[k] for k in ("srt_error", "lock_error", "audit_error", "timeline_error") if rep.get(k)}
    if rep.get("asr_unverified_shots"):
        errors["asr_error"] = f"UnverifiedASR: missing or invalid ASR evidence on {rep['asr_unverified_shots']}"
    raw_vs = str(rep.get("verification_status") or "").strip().upper()
    ok = (
        not errors
        and not missing
        and not unreadable
        and raw_vs not in ("FAIL", "PARTIAL")
    )
    # R2-H06 / R3-06: persist the FINAL master gate verdict (including readability failures, master_sha256 & master_lock_sha256 binding) to disk!
    lock_sha = str(lock_doc.get("sha256") or "").strip().lower()
    if not (len(lock_sha) == 64 and all(ch in "0123456789abcdef" for ch in lock_sha)):
        lock_sha = ""
        if Path(out_mp4).is_file() and Path(out_mp4).stat().st_size > 0:
            try:
                from .core import edl_lock as _edl_sfa
                lock_sha = _edl_sfa._file_sha256(Path(out_mp4)).lower()
            except OSError:
                lock_sha = ""
    lock_file_p = Path(out_mp4).parent / "master_lock.json"
    lock_file_sha = ""
    if lock_file_p.is_file():
        try:
            from .core import edl_lock as _edl_sfa2
            lock_file_sha = _edl_sfa2._file_sha256(lock_file_p).lower()
        except OSError:
            lock_file_sha = ""
    final_rep = dict(rep)
    final_rep["plan_only"] = False
    final_rep["master_mp4"] = Path(out_mp4).name
    final_rep["master_sha256"] = lock_sha
    if lock_file_sha:
        final_rep["master_lock_sha256"] = lock_file_sha
    try:
        from .core.delivery_packager import DeliveryPackager as _dp_src_sfa
        _src_sha_sfa, _ = _dp_src_sfa.compute_current_story_source_sha256(pdir, bible=bible if isinstance(bible, dict) else None)
        if _src_sha_sfa:
            final_rep["source_sha256"] = _src_sha_sfa
    except Exception:
        pass
    final_rep["missing_high"] = len(missing)
    final_rep["unreadable"] = unreadable[:20]
    final_rep["unreadable_high"] = len(unreadable)
    final_rep["gate_errors"] = dict(errors)
    final_rep["gate_ok"] = bool(ok)
    final_rep["verification_status"] = "PASS" if ok else (raw_vs if raw_vs in ("FAIL", "PARTIAL") else "FAIL")
    report_path = Path(out_mp4).parent / "story_fact_audit.json"
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(final_rep, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        report_path = None
    return {"ok": ok, "missing_high": len(missing), **errors,
            "missing": [{k: f.get(k) for k in ("kind", "text", "shot_id") if f.get(k) is not None}
                        for f in missing][:20],
            **({"unreadable": unreadable[:20]} if unreadable else {}),
            **({"source_only": [{"kind": f.get("kind"), "text": f.get("text"), "srt_cue": f.get("srt_cue")}
                                for f in source_only][:20]} if source_only else {}),
            "report": str(report_path) if report_path else None}


def cmd_job_dir(args) -> int:
    """Lane job-dir helper (contract section 5): one JSON object on stdout; exit 0 built/verified, 1 refused."""
    try:
        from .core.job_dir import JobDirError, build_job_dir
    except ImportError:
        from core.job_dir import JobDirError, build_job_dir
    try:
        out = build_job_dir(Path(args.film_project), Path(args.batch_request))
        code = 0
    except JobDirError as exc:
        out, code = {"ok": False, "code": exc.code, "reason": exc.reason}, 1
    sys.stdout.write(json.dumps(out, indent=2, sort_keys=True, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return code


def cmd_lane_design(args) -> int:
    """Plan, package and promote design stills and video lane inputs. Sends nothing."""
    try:
        from .core.lane_plan import main_json
    except ImportError:
        from core.lane_plan import main_json
    project = Path(args.project)
    if args.action == "plan":
        out = main_json("plan", project, groups=args.group or None,
                        allow_staging=getattr(args, "allow_staging", False),
                        allow_wave_conflict=getattr(args, "allow_wave_conflict", False))
    elif args.action == "spec":
        missing = [n for n in ("kind", "ids", "film_root", "wave_id", "account_id", "lease_key", "epoch", "muse_tag")
                   if getattr(args, n) in (None, "")]
        corrections = None
        bad = ""
        if getattr(args, "corrections", None):
            try:
                corrections = json.loads(Path(args.corrections).read_text(encoding="utf-8"))
                if not isinstance(corrections, dict):
                    bad = "--corrections must hold a JSON object {id: text}"
            except (OSError, ValueError) as exc:
                bad = f"--corrections unreadable: {type(exc).__name__}: {exc}"[:300]
        stale: List[str] = []
        pin = None
        if not missing and not bad and getattr(args, "handoff_pin", None):
            # WP SO1 (inrun_handoff_v1): the design each shot was checked with at dispatch must still be the live one.
            # Flag off = the pin is ignored (a wave persisted while the flag was on keeps today's flag-off spec).
            try:
                from .core import shot_design as _sd
            except ImportError:  # pragma: no cover
                from core import shot_design as _sd
            if _sd.handoff_enabled(_sd._load_json(project / "story_bible.json", {})):
                try:
                    pin = json.loads(Path(args.handoff_pin).read_text(encoding="utf-8"))
                    if not isinstance(pin, dict):
                        raise ValueError("not a JSON object")
                    stale = _sd.handoff_pin_check(project, [i.strip() for i in args.ids.split(",")], pin)
                except (OSError, ValueError) as exc:
                    pin = None
                    bad = f"--handoff-pin unreadable: {type(exc).__name__}: {exc}"[:300]
        out = ({"ok": False, "code": "USAGE", "reason": f"spec needs --{', --'.join(m.replace('_', '-') for m in missing)}"}
               if missing else {"ok": False, "code": "USAGE", "reason": bad} if bad else
               {"ok": False, "code": "HANDOFF_PIN_STALE", "reason": "; ".join(stale)[:900]} if stale else main_json(
                   "spec", project, kind=args.kind, ids=[i.strip() for i in args.ids.split(",")],
                   film_root=Path(args.film_root), wave_id=args.wave_id, account_id=args.account_id,
                   lease_key=args.lease_key, epoch=args.epoch, muse_tag=args.muse_tag, quality=args.quality,
                   shot_version=args.shot_version, take_index=args.take_index,
                   corrections=corrections, parallel=bool(args.parallel_take),
                   **({"host_request": Path(args.host_request)} if args.host_request else {}),
                   **({"muse_image_approval": Path(args.muse_image_approval)} if args.muse_image_approval else {}),
                   strict_face=(True if getattr(args, "strict_face", False) else
                                False if getattr(args, "no_strict_face", False) else None)))
        if pin is not None and out.get("ok"):
            # the spec re-read the manifest: its slots must carry the fingerprints the pin check accepted
            moved = _sd.handoff_spec_digests(pin, out.get("spec") or {})
            if moved:
                out = {"ok": False, "code": "HANDOFF_PIN_STALE", "reason": "; ".join(moved)[:900]}
        if out.get("ok") and args.out:
            Path(args.out).write_text(json.dumps(out["spec"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            out = {**out, "spec_path": str(Path(args.out).resolve())}
    elif args.action in ("host-export", "host-import"):
        out = _cmd_lane_host_images(project, args)
    else:
        out = (main_json("promote", project, shot_id=args.shot_id, take=Path(args.take),
                         replace=bool(getattr(args, "replace", False)),
                         **({"expect_sha256": args.expect_sha256} if getattr(args, "expect_sha256", None) else {}))
               if args.shot_id and args.take else {"ok": False, "code": "USAGE", "reason": "promote needs --shot-id and --take"})
    sys.stdout.write(json.dumps(out, indent=2, sort_keys=True, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return 0 if out.get("ok") else 1


def _cmd_lane_host_images(project: Path, args) -> Dict[str, Any]:
    try:
        from .core import host_images
        from .core.lane_plan import LanePlanError
    except ImportError:
        from core import host_images
        from core.lane_plan import LanePlanError

    try:
        if args.action == "host-export":
            corrections = None
            if args.corrections:
                corrections = json.loads(Path(args.corrections).read_text(encoding="utf-8"))
                if not isinstance(corrections, dict):
                    raise LanePlanError("USAGE", "--corrections must hold a JSON object {id: text}")
            return host_images.export_request(
                project, [sid.strip() for sid in (args.ids or "").split(",")], host=args.host,
                tool=args.image_tool, unavailable=args.host_image_unavailable, corrections=corrections,
                out=Path(args.out) if args.out else None,
            )
        required = {
            "--request": args.host_request, "--shot-id": args.shot_id, "--take": args.take,
            "--expect-sha256": args.expect_sha256, "--reviewer": args.reviewer,
            "--review-note": args.review_note, "--effective-prompt-file": args.effective_prompt_file,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise LanePlanError("USAGE", f"host-import needs {', '.join(missing)}")
        if args.replace:
            raise LanePlanError("USAGE", "host-import requires a planned target without another accepted image")
        return host_images.import_reviewed(
            project, Path(args.host_request), args.shot_id, Path(args.take), expect_sha256=args.expect_sha256,
            reviewer=args.reviewer, note=args.review_note, effective_prompt_file=Path(args.effective_prompt_file),
            approval_file=Path(args.muse_image_approval) if args.muse_image_approval else None,
        )
    except LanePlanError as exc:
        return {"ok": False, "code": exc.code, "reason": exc.reason}
    except (OSError, ValueError) as exc:
        return {"ok": False, "code": "HOST_IMAGE_IO_ERROR", "reason": f"{type(exc).__name__}: {exc}"[:300]}


def cmd_halt_resume(args) -> int:
    """AFP lane intake's resume of a Muse halt the lane could not publish (contract s7.4 / s11 step 4). One bounded
    publication through ``send_halt.publish_halt`` (Muse writer lock first, then the AFP lock, the normal lock timeout);
    it never blocks like ``finish_publication`` and never removes a ``halt_pending`` marker. One JSON line on stdout:
    exit 0 PUBLISHED / ALREADY_HALTED, exit 4 anything else."""
    send_halt = _lazy("send_halt")
    path = Path(args.job_dir) / "lane_result.json"
    try:
        lane = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        lane = None
    lane = lane if isinstance(lane, dict) else {}
    info = lane.get("halted")
    if not isinstance(info, dict):
        info = {"reason": "HALT_PUBLICATION_PENDING from lane_result", "account_id": lane.get("account_id"),
                "batch_id": lane.get("batch_id"), "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if send_halt.halt_path().exists():
        print(json.dumps({"halt_publication": "ALREADY_HALTED"}))
        return 0
    status = send_halt.publish_halt(info)
    print(json.dumps({"halt_publication": status}))
    return 0 if status == send_halt.PUBLISHED else send_halt.HALTED_EXIT_CODE


def cmd_clear_halt(args) -> int:
    """AFP ``halt clear`` also clears the Muse halt (contract s11 'Clearing'): ``send_halt.clear_halt`` under the halt
    lock; ``halt_pending`` markers are never removed. One JSON line ``{"cleared": bool}``; exit 1 on an error."""
    send_halt = _lazy("send_halt")
    try:
        cleared = send_halt.clear_halt(Path(args.project) if args.project else None)
    except Exception as exc:  # noqa: BLE001 - the caller must see the Muse halt as still set
        print(json.dumps({"cleared": False, "error": f"{type(exc).__name__}: {exc}"[:200]}))
        return 1
    print(json.dumps({"cleared": cleared is not None}))
    return 0


def cmd_deliver(args) -> int:
    MasterAssembler = _lazy("MasterAssembler")
    DeliveryPackager = _lazy("DeliveryPackager")
    pdir = Path(args.project_dir)
    manifest, bible = _load_manifest_and_bible(pdir)
    audit_path = pdir / "qc_audit_report.json"
    qc_doc_full: Optional[Dict[str, Any]] = None
    qc_reports: Dict[str, Dict[str, Any]] = {}
    qc_unreadable_err: Optional[str] = None
    if audit_path.exists():
        try:
            raw_qc = json.loads(audit_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw_qc, dict):
                qc_doc_full = raw_qc
                qc_reports = raw_qc.get("per_shot_qc", {}) if isinstance(raw_qc.get("per_shot_qc"), dict) else {}
            else:
                qc_unreadable_err = "qc_audit_report.json must be a JSON object"
        except (OSError, ValueError) as exc:
            qc_unreadable_err = f"qc_audit_report.json unreadable ({type(exc).__name__})"

    # The master is the one the last assemble/mix step LOCKED (MASTER_OUTPUT/master_lock.json), never a guessed
    # file name; --master overrides; an ambiguous folder is refused instead of picking one.
    try:
        picked = MasterAssembler.resolve_locked_master(
            pdir / "MASTER_OUTPUT", Path(args.master) if args.master else None
        )
    except ValueError as exc:
        print(f"deliver: refused - {exc}")
        return 2
    master_mp4 = picked["master"]
    lock = picked["lock"]
    if not master_mp4.exists():
        raise FileNotFoundError(f"Chưa tìm thấy Master MP4 tại {master_mp4}. Hãy chạy `assemble` trước.")

    # Promos are cut by time range from the locked master (final mix). Without a matching lock, or when the lock
    # records a failed gate, nothing is delivered.
    if not lock:
        print(
            f"deliver: refused - no master lock matches {master_mp4.name}, so the trailer/shorts cannot be cut "
            "from the final mix. Re-run assemble."
        )
        return 2
    blocked = MasterAssembler.delivery_gate_failures(lock.get("loudness_ok"), lock.get("stem_ok"))
    if blocked:
        print(
            f"deliver: refused - the locked master did not pass the {' and '.join(blocked)} gate (failed or not "
            f"checked; loudness {lock.get('loudness')}). Fix the mix and re-run assemble without --no-stems."
        )
        return 2
    norm_dir = (
        Path(lock["normalized_clips_dir"])
        if lock.get("normalized_clips_dir")
        else master_mp4.parent / f"_build_{master_mp4.stem}" / "normalized_clips"
    )
    strict_release = bool(getattr(args, "strict_release", False)) or (
        isinstance((bible or {}).get("world_rules"), dict)
        and bible["world_rules"].get("model_first_preprod_v1") is True
    )
    # A stale or invalid timeline is refused, never bypassed (R2-H07: shared edl_lock validator for strict delivery!).
    try:
        lock_dur = float(lock["duration_s"])
        if not math.isfinite(lock_dur) or lock_dur <= 0.0:
            raise ValueError("invalid master duration_s")
        if abs(MasterAssembler._probe_duration(master_mp4) - lock_dur) > 0.2:
            raise ValueError("master duration differs from the lock")
        master_timeline: Dict[str, Dict[str, float]] = {}
        for t in lock["shot_timeline"]:
            st_s = float(t["start_s"])
            du_s = float(t["duration_s"])
            if not (math.isfinite(st_s) and math.isfinite(du_s)) or st_s < 0.0 or du_s <= 0.0:
                raise ValueError(f"invalid start_s/duration_s for {t.get('shot_id')}")
            if st_s + du_s > lock_dur + 0.35:
                raise ValueError(f"shot {t.get('shot_id')} exceeds master duration ({st_s + du_s:.2f}s > {lock_dur:.2f}s)")
            if "end_s" in t and t.get("end_s") is not None:
                en_s = float(t["end_s"])
                if not math.isfinite(en_s) or en_s <= st_s or en_s > lock_dur + 0.35:
                    raise ValueError(f"invalid end_s for {t.get('shot_id')} ({en_s:.2f}s vs master {lock_dur:.2f}s)")
            master_timeline[t["shot_id"]] = {
                "start_s": st_s,
                "duration_s": du_s,
                "ov_in_s": float(t.get("ov_in_s") or 0.0),
                "ov_out_s": float(t.get("ov_out_s") or 0.0),
            }
        if not master_timeline:
            raise ValueError("the lock has no shot timeline")
        has_ot = (
            ("opening_title_s" in lock and lock.get("opening_title_s") is not None)
            or ("opening_title_slate" in lock and lock.get("opening_title_slate") is not None)
        )
        from .core import edl_lock as _edl_deliv
        edl_verified_present = False
        if strict_release or has_ot:
            tl_schema = _edl_deliv.validate_master_timeline_schema(lock, master_output_dir=master_mp4.parent)
            if not tl_schema.get("ok"):
                raise ValueError(f"master_lock timeline schema invalid ({tl_schema.get('reason')})")
            edl_live = _edl_deliv.verify_live_edl_for_master(
                pdir, master_mp4, lock, manifest=manifest, qc_doc=qc_doc_full, strict_release=strict_release,
            )
            if not edl_live.get("ok"):
                raise ValueError(str(edl_live.get("reason") or "EDL freshness check failed"))
            edl_verified_present = bool(edl_live.get("edl_present"))
        else:
            edl_probe = _edl_deliv.verify_live_edl_for_master(
                pdir, master_mp4, lock, manifest=manifest, qc_doc=qc_doc_full, strict_release=False,
            )
            edl_verified_present = bool(edl_probe.get("ok") and edl_probe.get("edl_present"))
    except Exception as exc:  # noqa: BLE001 - any doubt about the timeline refuses
        print(f"deliver: refused - stale or incomplete master lock ({exc}). Re-run assemble.")
        return 2
    from .core import effective_profile as _ep_deliv
    _ep_gates = _ep_deliv.build_effective_profile(pdir)["gates"]
    _qc_gate = _ep_gates["qc_audit"]
    _edl_gate = _ep_gates["edl_lock"]
    _man_shots_deliv = {
        str(s.get("shot_id")): s
        for s in (manifest.get("shots") or [])
        if isinstance(s, dict) and s.get("shot_id")
    }
    _qc_strict_override_ok = (_qc_gate["status"] == "PASS")
    if _qc_strict_override_ok and isinstance(qc_doc_full, dict):
        _qc_so = _ep_deliv.validate_qc_audit_records(
            qc_doc_full,
            strict_model_first=bool(
                isinstance((bible or {}).get("world_rules"), dict)
                and bible["world_rules"].get("model_first_preprod_v1") is True
            ),
            strict_override_provenance=True,
            manifest_shots=_man_shots_deliv,
        )
        _qc_strict_override_ok = bool(_qc_so.get("ok"))
    qc_strict_pass = (not qc_unreadable_err) and (_qc_gate["status"] == "PASS") and _qc_strict_override_ok
    edl_strict_pass = (_edl_gate["status"] == "PASS") and edl_verified_present
    if strict_release:
        if qc_unreadable_err:
            print(f"deliver: refused - qc_audit gate FAILED ({qc_unreadable_err})")
            return 2
        if _qc_gate["status"] != "PASS" or not _qc_strict_override_ok:
            print(f"deliver: refused - qc_audit gate not PASS ({_qc_gate['status']}: {_qc_gate['detail']})")
            return 2
        if _edl_gate["status"] != "PASS":
            print(f"deliver: refused - edl_lock gate not PASS ({_edl_gate['status']}: {_edl_gate['detail']})")
            return 2
    usable_shots: List[Dict[str, Any]] = []
    norm_clips: List[Path] = []
    for s in manifest.get("shots", []):
        sid = s["shot_id"]
        if sid not in master_timeline:
            continue  # not in the locked master: nothing of it may enter a promo
        cand_norm = norm_dir / f"norm_{sid}.mp4"
        cand_ver = pdir / "verified_clips" / f"{sid}.mp4"
        chosen = cand_norm if cand_norm.exists() else (cand_ver if cand_ver.exists() else master_mp4)
        usable_shots.append(s)
        norm_clips.append(chosen)

    project_title = DeliveryPackager.resolve_film_title(
        bible, manifest, fallback=str((lock or {}).get("title") or pdir.name)
    )
    def_lufs, def_tp = MasterAssembler.resolve_loudness_target(bible)
    lt = (lock or {}).get("loudness_target") if isinstance((lock or {}).get("loudness_target"), dict) else {}
    tgt_lufs = float(lt["integrated_lufs"]) if isinstance(lt.get("integrated_lufs"), (int, float)) else def_lufs
    tgt_tp = float(lt["true_peak_dbfs"]) if isinstance(lt.get("true_peak_dbfs"), (int, float)) else def_tp
    attestation = DeliveryPackager.validate_delivery_attestation(
        pdir, master_mp4, lock, bible=bible, strict_release=strict_release,
    )
    if not attestation["ok"]:
        print(f"deliver: refused - release attestation failed ({'; '.join(attestation['errors'])})")
        return 2
    try:
        kit = DeliveryPackager.build_delivery_kit(
            output_mp4=master_mp4,
            normalized_clips=norm_clips,
            shots=usable_shots,
            project_title=str(project_title),
            qc_reports=qc_reports,
            master_timeline=master_timeline,
            target_lufs=tgt_lufs,
            true_peak_db=tgt_tp,
        )
    except ValueError as exc:  # id-like title, or a promo that missed the loudness gate
        print(f"deliver: refused - {exc}")
        return 2
    expected_exts = {"trailer_mp4": (".mp4",), "shorts_mp4": (".mp4",), "poster_png": (".png", ".jpg", ".jpeg")}
    missing_arts: List[str] = []
    kit_strict_errors: List[str] = []
    seen_art_paths: Dict[str, str] = {}
    seen_art_shas: Dict[str, str] = {}
    norm_master_p = os.path.normcase(str(master_mp4.resolve()))
    lock_m_sha = str((lock or {}).get("sha256") or "").strip().lower()
    for ak in DeliveryPackager.REQUIRED_KIT_ARTIFACTS:
        raw_ap = kit.get(ak)
        if not isinstance(raw_ap, str) or not raw_ap.strip():
            missing_arts.append(ak)
            continue
        ap = Path(raw_ap)
        if ap.suffix.lower() not in expected_exts[ak] or not ap.is_file() or ap.stat().st_size <= 0:
            missing_arts.append(ak)
            continue
        norm_ap = os.path.normcase(str(ap.resolve()))
        if norm_ap == norm_master_p:
            kit_strict_errors.append(f"delivery kit artifact {ak} aliases the locked master MP4")
            continue
        if norm_ap in seen_art_paths:
            kit_strict_errors.append(f"delivery kit artifact {ak} aliases {seen_art_paths[norm_ap]}")
            continue
        a_sha = DeliveryPackager._file_sha256_safe(ap)
        if lock_m_sha and a_sha and a_sha == lock_m_sha:
            kit_strict_errors.append(f"delivery kit artifact {ak} has identical bytes to master MP4")
            continue
        if a_sha and a_sha in seen_art_shas:
            kit_strict_errors.append(f"delivery kit artifact {ak} has identical bytes to {seen_art_shas[a_sha]}")
            continue
        seen_art_paths[norm_ap] = ak
        if a_sha:
            seen_art_shas[a_sha] = ak
    if missing_arts:
        kit_strict_errors.append(f"incomplete delivery kit missing required artifact(s): {missing_arts}")
    if strict_release and kit_strict_errors:
        print(f"deliver: refused - {kit_strict_errors[0]}")
        return 2
    kit["master"] = str(master_mp4)
    kit["master_source"] = picked["source"]
    kit["delivery_status"] = "DELIVERED"
    kit["upload_status"] = "NOT_UPLOADED"
    kit["publish_acceptance_status"] = "PENDING_OWNER_ACCEPTANCE"
    if strict_release:
        strict_att_ready = bool(attestation["release_ready"])
    else:
        strict_att_chk = DeliveryPackager.validate_delivery_attestation(
            pdir, master_mp4, lock, bible=bible, strict_release=True,
        )
        strict_att_ready = bool(strict_att_chk["release_ready"])
    effective_release_ready = bool(strict_att_ready and not kit_strict_errors and edl_strict_pass and qc_strict_pass)
    attestation["release_ready"] = effective_release_ready
    kit["release_ready"] = effective_release_ready
    kit_dir_p = Path(kit["kit_dir"]) if kit.get("kit_dir") else (master_mp4.parent / "DELIVERY_KIT")
    man_p = DeliveryPackager.write_delivery_manifest(kit_dir_p, kit, attestation)
    kit["delivery_manifest"] = str(man_p)
    print(json.dumps(kit, indent=2, ensure_ascii=False))
    return 0


def cmd_route_init(args) -> int:
    from .core import effective_profile as _ep_ri, preprod as _pp_ri
    pdir = Path(args.project_dir)
    tm_arg = getattr(args, "target_minutes", None)
    if tm_arg is not None:
        if isinstance(tm_arg, bool) or not isinstance(tm_arg, (int, float)) or not math.isfinite(float(tm_arg)) or float(tm_arg) <= 0:
            print(f"route-init: refused - INVALID_TARGET_MINUTES ({tm_arg!r})")
            return 2
    if getattr(args, "write", False):
        bible_p_ri = pdir / "story_bible.json"
        if bible_p_ri.is_file() and _ep_ri._read_json_safe(bible_p_ri) is None:
            print("route-init: refused - STORY_BIBLE_UNREADABLE: story_bible.json is malformed or unreadable JSON")
            return 2
        bible_ri = _ep_ri._read_json_safe(bible_p_ri) or {}
        if tm_arg is not None:
            bible_t_ri, bible_err_ri = _pp_ri._resolve_authored_target_info(None, bible_ri)
            if bible_err_ri:
                print(f"route-init: refused - TARGET_INVALID: {bible_err_ri}")
                return 2
            exp_t_ri = float(tm_arg) * 60.0
            if bible_t_ri is not None and abs(bible_t_ri - exp_t_ri) > 0.15:
                print(
                    f"route-init: refused - TARGET_CONFLICT: --target-minutes ({exp_t_ri:.1f}s) conflicts with "
                    f"authored story_bible target ({bible_t_ri:.1f}s). Update story_bible.json or match the authored target."
                )
                return 2
        else:
            _, existing_t_err = _pp_ri._resolve_authored_target_info(pdir, bible_ri)
            if existing_t_err:
                print(f"route-init: refused - TARGET_INVALID: {existing_t_err}")
                return 2
    plan = _ep_ri.build_route_plan(
        pdir,
        route=getattr(args, "route", None),
        target_minutes=tm_arg,
    )
    if getattr(args, "write", False):
        pdir.mkdir(parents=True, exist_ok=True)
        out_p = pdir / "route_init.json"
        out_p.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        plan["written_to"] = str(out_p)
    print(json.dumps(plan, indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Muse Studio Headless Filmmaking CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_imp = sub.add_parser("accounts-import")
    p_imp.add_argument("source", help="Đường dẫn file tài khoản hoặc chuỗi")
    p_imp.set_defaults(func=cmd_accounts_import)

    p_ver = sub.add_parser("accounts-verify")
    p_ver.add_argument("--account-id", default=None)
    p_ver.set_defaults(func=cmd_accounts_verify)

    p_onb = sub.add_parser("accounts-onboard")
    p_onb.add_argument("--account-id", required=True)
    p_onb.set_defaults(func=cmd_accounts_onboard)

    p_red = sub.add_parser("accounts-redeem")
    p_red.add_argument("--code", required=True, help="Mã invite code để nạp token bonus trên Muse")
    p_red.add_argument("--account-id", default=None)
    p_red.set_defaults(func=cmd_accounts_redeem)

    p_comp = sub.add_parser("compile")
    p_comp.add_argument("project_dir")
    p_comp.add_argument("--beats", default=None)
    p_comp.add_argument("--audio-mode", default="native_drama", choices=["native_drama", "hybrid_narrated"])
    p_comp.add_argument("--no-strict-bible", action="store_true")
    p_comp.add_argument("--cinematic-cutaways", action="store_true", help="Chèn cảnh phản ứng im lặng và đặc tả đạo cụ")
    p_comp.add_argument("--prompt-style", default="default", choices=["default", "sixpart"],
                        help="Prompt layout: default (frozen arm A) or sixpart (opt-in labelled sections, arm B)")
    p_comp.add_argument("--no-export-srt", action="store_true",
                        help="Do not save the adapted SRT to <source srt folder>/final/ after compiling")
    p_comp.add_argument("--allow-wave-conflict", action="store_true",
                        help="Write the manifest even if it re-fingerprints a slot of a lane wave still in flight (D6)")
    p_comp.add_argument("--director-pass", dest="director_pass", action=argparse.BooleanOptionalAction, default=None,
                        help="Run the T5 director pass (fills + framing rebalance) into beats.directed.json before "
                             "compiling; default: story_bible world_rules.director_pass, a missing key is OFF")
    p_comp.set_defaults(func=cmd_compile)

    p_pre = sub.add_parser("preprod", help="Fast pre-production: prepare LLM tasks, then finish to a rated manifest")
    pre_sub = p_pre.add_subparsers(dest="preprod_cmd", required=True)
    p_pre_prep = pre_sub.add_parser("prepare")
    p_pre_prep.add_argument("project_dir")
    p_pre_prep.add_argument("--srt", required=True, help="Source .srt or plain-text script")
    p_pre_prep.add_argument("--chapters", default=None)
    p_pre_prep.add_argument("--chunk-segments", type=int, default=30)
    p_pre_prep.add_argument("--title", default=None)
    p_pre_prep.add_argument("--target-minutes", type=float, default=None,
                            help="Film length to condense to: writes a per-chapter time budget and condense tasks")
    p_pre_cond = pre_sub.add_parser("condense-apply", help="Keep only the segments the condense answers chose")
    p_pre_cond.add_argument("project_dir")
    p_pre_cond.add_argument("--tolerance", type=float, default=0.25,
                            help="Flag a chapter whose kept time is off budget by more than this fraction")
    p_pre_fin = pre_sub.add_parser("finish")
    p_pre_fin.add_argument("project_dir")
    p_pre_fin.add_argument("--audio-mode", default="native_drama", choices=["native_drama", "hybrid_narrated"])
    p_pre_fin.add_argument("--cinematic-cutaways", action="store_true")
    p_pre_fin.add_argument("--force", action="store_true",
                           help="Overwrite a beats.json / story_bible.json that preprod did not write")
    p_pre_fin.add_argument("--request-10s", dest="request_10s", action=argparse.BooleanOptionalAction, default=None,
                           help="Set world_rules.muse_request_10s in the written bible (default: seed bible / new project)")
    p_pre_fin.add_argument("--director-pass", dest="director_pass", action=argparse.BooleanOptionalAction,
                           default=None, help="Set world_rules.director_pass in the written bible (default: seed bible "
                                              "/ new project)")
    p_pre_st = pre_sub.add_parser("status")
    p_pre_st.add_argument("project_dir")
    p_pre_wv = pre_sub.add_parser("waves", help="Resumable agent batching: bible, 1 probe, then waves; writes checkpoint.json")
    p_pre_wv.add_argument("project_dir")
    p_pre_wv.add_argument("--stage", default="chunks", choices=["chunks", "condense", "review"])
    p_pre_wv.add_argument("--wave-size", type=int, default=4, help="Agents per wave (3-4 keeps the shared usage limit safe)")
    p_pre_wv.add_argument("--limit-hit", default=None, metavar="MSG",
                          help="Record that the previous wave stopped on a usage-limit error (the error text)")
    p_pre_ax = pre_sub.add_parser("axis", help="Copy the bible screen axis into every chunk brief (L48); --check only verifies")
    p_pre_ax.add_argument("project_dir")
    p_pre_ax.add_argument("--check", action="store_true", help="Verify only; exit 5 when a brief lacks or reverses the axis")
    p_pre_rv = pre_sub.add_parser("review", help="Review gate after finish: continuity / story flow / generability")
    p_pre_rv.add_argument("project_dir")
    p_pre_rv.add_argument("--audio-mode", default=None, choices=["native_drama", "hybrid_narrated"])
    p_pre_rv.add_argument("--cinematic-cutaways", action="store_true")
    p_pre_rv.add_argument("--prepare", action="store_true", help="Rewrite the lens tasks (after a new finish)")
    p_pre_rv.add_argument("--code-only", action="store_true", help="Deterministic checks only, no lens answers")
    p_pre_auto = pre_sub.add_parser(
        "auto", help="Model-first preprod (WP-MF): prepare -> waves -> finish -> review -> director rounds -> verdict; "
                     "exit 2 = answer the printed tasks and re-run, 0 PASS, 7 WARN, 8 BLOCKED")
    p_pre_auto.add_argument("project_dir")
    p_pre_auto.add_argument("--srt", default=None, help="Source .srt / script (only when the project is not prepared)")
    p_pre_auto.add_argument("--force", action="store_true",
                            help="Run even when takes exist / beats.json was edited outside preprod")
    p_pre_auto.add_argument("--audio-mode", default="native_drama", choices=["native_drama", "hybrid_narrated"])
    p_pre_auto.add_argument("--cinematic-cutaways", action="store_true")
    p_pre_auto.add_argument("--wave-size", type=int, default=4)
    p_pre_auto.add_argument("--director", dest="director", action=argparse.BooleanOptionalAction, default=True,
                            help="Set world_rules.model_first_preprod_v1 and run the director loop (default on); "
                                 "--no-director stops after the first review")
    p_pre_auto.add_argument("--max-rounds", type=int, default=None,
                            help="Director rounds before the verdict (default: the cap this run recorded, else preprod_director.MAX_ROUNDS = 2)")
    p_pre_auto.add_argument("--fresh", action="store_true",
                            help="First call of a new run: move the previous run's director/patch/review files to "
                                 "preprod/director_runs/run_<UTC>/ so it starts at round 1 (never on a resume call)")
    for _p in (p_pre_prep, p_pre_cond, p_pre_fin, p_pre_st, p_pre_wv, p_pre_ax, p_pre_rv, p_pre_auto):
        _p.set_defaults(func=cmd_preprod)

    p_norm = sub.add_parser("normalize-srt")
    p_norm.add_argument("srt", help="Đường dẫn file phụ đề .srt nguồn")
    p_norm.add_argument("--chapters", default=None)
    p_norm.add_argument("--output", default=None)
    p_norm.add_argument("--window", type=float, default=22.0)
    p_norm.set_defaults(func=cmd_normalize_srt)

    p_esrt = sub.add_parser("export-srt")
    p_esrt.add_argument("project_dir")
    p_esrt.add_argument("--source-srt", default=None, help="Original SRT; default: story_bible.json source_srt_path")
    p_esrt.add_argument("--name", default=None,
                        help="Output base name (a trailing `_adapted.srt`/`.srt` is stripped); default: project folder name")
    p_esrt.add_argument("--out-dir", default=None,
                        help="Output folder; default: <project_dir>/final (never the original script folder)")
    p_esrt.add_argument("--prefer", default="auto", choices=["auto", "manifest", "master"])
    p_esrt.set_defaults(func=cmd_export_srt)

    p_saud = sub.add_parser("srt-audit")
    p_saud.add_argument("target", help="Thư mục dự án hoặc file beats JSON")
    p_saud.add_argument("--srt", default=None)
    p_saud.add_argument("--chapters", default=None)
    p_saud.set_defaults(func=cmd_srt_audit)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument("project_dir")
    p_pre.add_argument("--srt", default=None)
    p_pre.add_argument("--chapters", default=None)
    p_pre.add_argument("--no-srt-gate", action="store_true",
                       help="Skip the SRT coverage gate (preflight_report.json: srt_gate=SKIPPED_BY_FLAG)")
    p_pre.add_argument("--strict-face", action="store_true",
                       help="KF_LEAD_FACE_WEAK and framing-gate findings are HARD (the T2 default), and a lead shot "
                            "the check cannot measure (no models, no still yet) is HARD too")
    p_pre.add_argument("--no-strict-face", action="store_true",
                       help="Opt out of the strict face default for this run: face/framing findings are WARN "
                            "(per film: story_bible.json face_gate.strict false)")
    p_pre.set_defaults(func=cmd_preflight)

    p_us = sub.add_parser("unlock-stale", help="D33: unlock locked beats whose source changed since their still "
                                               "(world_rules.stale_lock_v1); dry run unless --apply")
    p_us.add_argument("project_dir")
    p_us.add_argument("--apply", action="store_true", help="drop the bindings and move the old stills aside")
    p_us.add_argument("--beats", nargs="+", default=None, metavar="BEAT_ID", help="only these beats (default: all)")
    p_us.add_argument("--beats-file", default=None, help="source beats file (default: beats.json)")
    p_us.set_defaults(func=cmd_unlock_stale)

    p_fg = sub.add_parser("framing-gate", help="T2: settle lead framings the face gate cannot verify, before stills")
    p_fg.add_argument("project_dir")
    p_fg.add_argument("--apply", action="store_true",
                      help="write beats.json: restage face-needed shots (camera only), mark the rest "
                           "lead_face_required: false. Without it: report only")
    p_fg.set_defaults(func=cmd_framing_gate)

    p_kf = sub.add_parser("keyframes")
    p_kf.add_argument("project_dir")
    p_kf.add_argument("--simulate", action="store_true")
    p_kf.add_argument("--lane", default=None, help="Lane id; default: the open <project_dir>/lane.json")
    p_kf.add_argument("--include-setups", action="store_true", help="Sinh thêm Master Location Plates vào assets/setups")
    p_kf.add_argument("--include-turnarounds", action="store_true", help="Sinh ảnh nhân vật góc 3/4 và toàn thân còn thiếu")
    p_kf.set_defaults(func=cmd_keyframes)

    p_anim = sub.add_parser("animatic")
    p_anim.add_argument("project_dir")
    p_anim.add_argument("--output", default=None, help="Đường dẫn xuất file Animatic MP4")
    p_anim.add_argument("--fps", type=int, default=12)
    p_anim.add_argument("--scratch-audio", dest="scratch_audio", action=argparse.BooleanOptionalAction, default=None,
                        help="Render timed per-character scratch dialogue + sound cues + animatic_report.json")
    p_anim.set_defaults(func=cmd_animatic)

    p_pkg = sub.add_parser("package")
    p_pkg.add_argument("project_dir")
    p_pkg.add_argument("--batch-prefix", default="FILM_BATCH")
    p_pkg.add_argument("--all", action="store_true")
    p_pkg.set_defaults(func=cmd_package)

    p_qc = sub.add_parser("qc-audit")
    p_qc.add_argument("project_dir")
    p_qc.add_argument("--strips", action="store_true")
    p_qc.add_argument("--no-ui-sync", action="store_true",
                      help="skip the Web UI sync; the caller runs the projection itself")
    p_qc.add_argument("--full", action="store_true",
                      help="re-evaluate every candidate, ignoring qc_audit_cache.json")
    p_qc.add_argument("--shots", default=None,
                      help="comma-separated shot ids: re-audit only these (a lane wave); every other shot keeps the "
                           "previous report's record. Falls back to a full audit without a usable previous report")
    p_qc.add_argument("--lock-wait-s", type=float, default=QC_LOCK_WAIT_S,
                      help="seconds to wait for a busy project lock before exit 3 (default 3600)")
    p_qc.set_defaults(func=cmd_qc_audit)

    p_promote = sub.add_parser(
        "promote-take", help="Promote a self-reviewed passing take into verified_clips/, qc_strips/ and the audit"
    )
    p_promote.add_argument("project_dir")
    p_promote.add_argument("shot_id")
    p_promote.add_argument("take", nargs="?", default=None,
                           help="Take number (as in per_shot_qc[shot].candidates[].take) or the take's clip path "
                                "(omit with --cut)")
    p_promote.add_argument("--trim-in", type=float, default=None, help="reviewer's trim-in (s); replaces the engine's")
    p_promote.add_argument("--trim-out", type=float, default=None, help="reviewer's trim-out (s); replaces the engine's")
    p_promote.add_argument("--allow-qc-reject", action="store_true",
                           help="keep a take the engine rejected (needs --why); the engine verdict stays as qc_verdict")
    p_promote.add_argument("--judge-proposal", action="append", default=None,
                           help="SO2 (world_rules.inrun_judge_v1): a signed in-run judge PASS proposal bound to this "
                                "take's SHA-256 and kept window; one per failure kind (identity, dialogue)")
    p_promote.add_argument("--cut", action="store_true", help="drop the shot from the cut (needs --why)")
    p_promote.add_argument("--why", default=None, help="reviewer's reason (required with any override)")
    p_promote.set_defaults(func=cmd_promote_take)

    p_run = sub.add_parser("run-pool")
    p_run.add_argument("project_dir")
    p_run.add_argument("--max-accounts", "-n", type=int, default=None)
    p_run.add_argument("--max-rounds", type=int, default=3)
    p_run.add_argument("--no-auto-repair", action="store_true")
    p_run.add_argument("--simulate", action="store_true")
    p_run.set_defaults(func=cmd_run_pool)

    p_asm = sub.add_parser("assemble")
    p_asm.add_argument("project_dir")
    p_asm.add_argument("--output", default=None)
    p_asm.add_argument("--bgm", default=None)
    p_asm.add_argument("--room-tone", default=None)
    p_asm.add_argument("--capcut-draft", action="store_true")
    p_asm.add_argument("--color-mood", default="cinematic_neutral")
    p_asm.add_argument("--with-titles", action="store_true", help="Ghép thêm Opening Title & End Credits")
    p_asm.add_argument("--promo-kit", action="store_true", help="Xuất kèm gói Trailer + Shorts 9:16 + Poster")
    p_asm.add_argument("--no-stems", action="store_true", help="Bỏ qua xuất rời M&E Stem và Dialogue Stem")
    p_asm.add_argument("--no-grain", action="store_true", help="Tắt lớp hạt phim 35mm")
    p_asm.add_argument("--native-post", action="store_true",
                       help="Use a picture-only concat and skip automatic Foley. Keep the mix, ambience and score policy.")
    p_asm.add_argument("--no-character-tags", action="store_true",
                       help="Omit first-appearance name and role overlays. Keep story cards and subtitles.")
    p_asm.add_argument("--no-timbre-lock", action="store_true", help="Tắt khóa màu giọng nhân vật FIR")
    p_asm.add_argument("--no-jl-cuts", action="store_true", help="Tắt gối thoại J/L-Cut")
    p_asm.add_argument("--allow-unproven-audit", action="store_true",
                       help="Legacy audits only: also assemble shots whose audit recorded no render fingerprint "
                            "(a fingerprint that MISMATCHES the current design is always refused)")
    p_asm.add_argument("--allow-missing", action="store_true",
                       help="Assemble even if some manifest shots have no usable clip (default: fail and list them)")
    p_asm.add_argument("--no-ui-sync", action="store_true",
                       help="Skip syncing project media to Web UI data directory after assembly")
    p_asm.add_argument("--prune-scratch", action="store_true",
                       help="Reclaim multi-GiB intermediate concat/bus/per-shot WAV scratch files after master lock")
    p_asm.set_defaults(func=cmd_assemble)

    p_aw = sub.add_parser("assemble-prewarm", help="assemble_prewarm_v1 (SO6): normalise the settled colour scenes into "
                          "the build dir's clip cache while takes are still arriving (no master, no sends)")
    p_aw.add_argument("project_dir")
    p_aw.add_argument("--open-shots", default="", help="comma list: shots still being produced (their scenes wait)")
    for _opt in ("--output", "--bgm", "--room-tone"):   # the final pass's own values: they decide the cache keys
        p_aw.add_argument(_opt, default=None)
    p_aw.add_argument("--color-mood", default="cinematic_neutral")
    for _opt in ("--no-grain", "--native-post", "--no-character-tags", "--no-timbre-lock", "--no-jl-cuts",
                 "--allow-unproven-audit"):
        p_aw.add_argument(_opt, action="store_true")
    p_aw.set_defaults(func=cmd_assemble_prewarm, capcut_draft=False, with_titles=False, promo_kit=False, no_stems=False,
                      allow_missing=True)

    p_sr = sub.add_parser("scene-review", help="Per-scene contact sheets + recorded verdicts (S1 group 14, master gate)")
    p_sr.add_argument("project_dir")
    p_sr.add_argument("action", choices=["build", "check", "record"])
    p_sr.add_argument("--scene", default=None, help="record: the scene key from SCENE_REVIEW.json")
    p_sr.add_argument("--verdict", default=None, help="record: PASS | RESTAGE | CUT")
    p_sr.add_argument("--evidence", default=None, help="record: sheet file + cell, or clip + timecode")
    p_sr.add_argument("--reviewer", default=None, help="record: agent:<name> | human:<id> (one token)")
    p_sr.add_argument("--self-review", action="store_true", help="record: the reviewer made the material (self_review=yes)")
    p_sr.add_argument("--judge-proposal", default=None,
                      help="record (SO2, world_rules.inrun_judge_v1): a signed in-run judge row PASS bound to the row")
    p_sr.set_defaults(func=cmd_scene_review)

    p_str = sub.add_parser("still-row", help="Scene-row review of the approved stills before video spend (gap_g8_v1)")
    p_str.add_argument("project_dir")
    p_str.add_argument("action", choices=["build", "check", "record"])
    p_str.add_argument("--scene", default=None, help="record: the scene key from STILL_ROW_REVIEW.json")
    p_str.add_argument("--verdict", default=None, help="record: PASS | RESTAGE | CUT")
    p_str.add_argument("--evidence", default=None, help="record: sheet file + cell")
    p_str.add_argument("--reviewer", default=None, help="record: agent:<name> | human:<id> (one token)")
    p_str.add_argument("--tiles", default=None, help="record: JSON file {shot: {people, characters{id:{side,posture}}, note}}")
    p_str.add_argument("--self-review", action="store_true", help="record: the reviewer made the material (self_review=yes)")
    p_str.set_defaults(func=cmd_still_row)

    p_tr = sub.add_parser("take-review", help="Verdicts on kept takes the take-drift gate could not judge (master gate)")
    p_tr.add_argument("project_dir")
    p_tr.add_argument("action", choices=["check", "record"])
    p_tr.add_argument("--shot", default=None, help="record: the shot id")
    p_tr.add_argument("--verdict", default=None, help="record: PASS | RETAKE")
    p_tr.add_argument("--evidence", default=None, help="record: clip + timecode of what is seen in the kept span")
    p_tr.add_argument("--reviewer", default=None, help="record: agent:<name> | human:<id> (one token)")
    p_tr.add_argument("--self-review", action="store_true", help="record: the reviewer made the material (self_review=yes)")
    p_tr.set_defaults(func=cmd_take_review)

    p_tv = sub.add_parser("take-verdict", help="Evidence-backed verdict file per kept take (master gate, take_verdict_v1)")
    p_tv.add_argument("project_dir")
    p_tv.add_argument("action", choices=["check", "record"])
    p_tv.add_argument("--shot", default=None, help="record: the shot id")
    p_tv.add_argument("--verdict", default=None, help="record: PASS | FLAGGED | FAIL")
    p_tv.add_argument("--reviewer", default=None, help="record: agent:<name> | human:<id> (one token)")
    p_tv.add_argument("--evidence", action="append", default=None,
                      help="record: reviewer evidence START-END|check|value|result (repeatable); QC evidence is added automatically")
    p_tv.add_argument("--kept-start", type=float, default=None, help="record FLAGGED: start (s) of the span that is kept")
    p_tv.add_argument("--kept-end", type=float, default=None, help="record FLAGGED: end (s) of the span that is kept")
    p_tv.add_argument("--self-review", action="store_true", help="record: the reviewer made the material (self_review=yes)")
    p_tv.add_argument("--window-start", type=float, default=None,
                      help="record (trim_by_quality_v1): start (s) of the window the reviewer picks")
    p_tv.add_argument("--window-end", type=float, default=None,
                      help="record (trim_by_quality_v1): end (s) of the window the reviewer picks")
    p_tv.add_argument("--window-reason", default=None,
                      help="record (trim_by_quality_v1): why the picked window is shorter than the QC window")
    p_tv.set_defaults(func=cmd_take_verdict)

    p_tf = sub.add_parser("trim-facts", help="trim_by_quality_v1: whole-take hard facts + one timestamped contact sheet "
                                             "per kept take, for the reviewer who picks the window")
    p_tf.add_argument("project_dir")
    p_tf.add_argument("--shot", default=None, help="only this shot id")
    p_tf.set_defaults(func=cmd_trim_facts)

    p_tc = sub.add_parser("temporal-check", help="gap_g9_v1: objects appearing / morphing inside each kept take's used "
                                                 "window -> TEMPORAL_REVIEW.json + sheets (never a PASS)")
    p_tc.add_argument("project_dir")
    p_tc.add_argument("--shot", action="append", default=None, help="only this shot id (repeatable)")
    p_tc.set_defaults(func=cmd_temporal_check)

    p_del = sub.add_parser("deliver")
    p_del.add_argument("project_dir")
    p_del.add_argument("--master", default=None, help="Đường dẫn file Master MP4 nguồn")
    p_del.add_argument("--strict-release", action="store_true",
                       help="Require cleared rights_ledger, AI disclosure, master-bound creative/poster approval, and 9:16 safe-zone")
    p_del.set_defaults(func=cmd_deliver)

    p_ri = sub.add_parser("route-init", help="Emit canonical route, authority, runtime lane, effective profile, target budget, and next step (G01)")
    p_ri.add_argument("project_dir")
    p_ri.add_argument("--route", choices=["muse_native", "cs_handoff", "afp_legacy"], default=None)
    p_ri.add_argument("--target-minutes", type=float, default=None)
    p_ri.add_argument("--write", action="store_true", help="Write route_init.json inside project_dir")
    p_ri.set_defaults(func=cmd_route_init)

    p_jd = sub.add_parser("job-dir", help="Build <film_project>/jobs/<batch_id> from a lane batch_request.json")
    p_jd.add_argument("film_project", help="Muse film project dir (holds shots_manifest.json)")
    p_jd.add_argument("batch_request", help="Path of the frozen batch_request.json")
    p_jd.set_defaults(func=cmd_job_dir)

    p_ld = sub.add_parser("lane-design", help="Plan and promote design stills, exchange host images, build lane specs")
    p_ld.add_argument("project", help="Muse film project dir")
    p_ld.add_argument("action", choices=["plan", "spec", "promote", "host-export", "host-import"])
    p_ld.add_argument("--group", action="append", choices=["anchors", "plates", "turnarounds", "scenes"],
                      help="plan: planner group (repeatable; default all four)")
    p_ld.add_argument("--kind", choices=["stills", "video"])
    p_ld.add_argument("--ids", help="spec and host-export: comma-separated planned still or manifest shot ids")
    p_ld.add_argument("--film-root", help="spec: the AFP film package (afp-film lane onboard)")
    p_ld.add_argument("--wave-id")
    p_ld.add_argument("--account-id")
    p_ld.add_argument("--lease-key")
    p_ld.add_argument("--epoch", type=int)
    p_ld.add_argument("--muse-tag")
    p_ld.add_argument("--quality", default="max")
    p_ld.add_argument("--shot-version", type=int, default=1)
    p_ld.add_argument("--take-index", type=int, default=1)
    p_ld.add_argument("--parallel-take", action="store_true",
                      help="spec: this wave is one of several takes of the same shot version made in one round on "
                           "different accounts (each its own --take-index); without it a second send of a shot version "
                           "is refused while the first is unresolved")
    p_ld.add_argument("--corrections", help="spec: JSON object {id: sentence} appended to that id's prompt (a retry's correction)")
    p_ld.add_argument("--handoff-pin", help="spec: JSON {id: pin} the autopilot wrote at dispatch (inrun_handoff_v1); "
                      "a shot whose live design is not the pinned one is refused")
    p_ld.add_argument("--out", help="write the lane spec or an extra copy of the host request JSON here")
    p_ld.add_argument("--host", choices=["codex", "antigravity", "other"], help="host-export: active agent host")
    p_ld.add_argument("--image-tool", help="host-export: supported image tool name (Codex defaults to gpt-image)")
    p_ld.add_argument("--host-image-unavailable", help="host-export: record the reason to ask for a Muse fallback")
    p_ld.add_argument("--host-request", "--request", dest="host_request",
                      help="the exported host image request JSON for import or a Muse image fallback")
    p_ld.add_argument("--muse-image-approval", help="Owner confirmation JSON scoped to a Muse stills fallback")
    p_ld.add_argument("--reviewer", help="host-import: agent or person who reviewed these exact image bytes")
    p_ld.add_argument("--review-note", help="host-import: the reviewer's PASS rationale")
    p_ld.add_argument("--effective-prompt-file", help="host-import: UTF-8 file with the exact prompt used by the tool")
    p_ld.add_argument("--allow-staging", action="store_true",
                      help="plan: plan scene keyframes despite HARD kf_staging findings (recorded in the result)")
    p_ld.add_argument("--allow-wave-conflict", action="store_true",
                      help="plan: write even though it re-fingerprints a slot of a wave still in flight (recorded)")
    p_ld.add_argument("--strict-face", action="store_true",
                      help="spec (video): refuse with KF_LEAD_FACE_WEAK when a lead shot's first frame would fail the "
                           "take face gate (the T2 default unless the film opts out: story_bible face_gate.strict false)")
    p_ld.add_argument("--no-strict-face", action="store_true",
                      help="spec (video): face findings are WARN in the result's face_warnings for this run")
    p_ld.add_argument("--shot-id", help="promote: design still id")
    p_ld.add_argument("--take", help="promote: the reviewed lane take image")
    p_ld.add_argument("--replace", action="store_true",
                      help="promote: a deliberate re-key; archive the existing design image (other bytes) under "
                           "_archive/design_replaced/ and write the take instead of refusing DESIGN_STILL_CONFLICT")
    p_ld.add_argument("--expect-sha256", help="promote: refuse TAKE_SHA_MISMATCH (nothing written) unless the take "
                      "bytes read for the copy have this SHA-256 (SO2: the judged bytes)")
    p_ld.set_defaults(func=cmd_lane_design)

    p_hr = sub.add_parser("halt-resume", help="Publish the Muse halt a lane could not publish (AFP lane intake)")
    p_hr.add_argument("--job-dir", required=True, help="Lane job dir holding lane_result.json")
    p_hr.set_defaults(func=cmd_halt_resume)

    p_ch = sub.add_parser("clear-halt", help="Remove the Muse halt file (AFP `halt clear`); markers are kept")
    p_ch.add_argument("--project", default=None, help="Also remove this project's own halt copy")
    p_ch.set_defaults(func=cmd_clear_halt)

    p_mfc = sub.add_parser("compile-contracts", help="Model-First zero-mutation contract validator & manifest adapter")
    p_mfc.add_argument("project_dir")
    p_mfc.add_argument("--require-observed-lock", action="store_true",
                       help="Require OBSERVED_VERIFIED pixel reconciliation on all ScenePackage plates")
    p_mfc.add_argument("--record-observed-plate", default=None,
                       help="Record OBSERVED_VERIFIED SHA-256 lock for <plate_ref> in scene_packages.json")
    p_mfc.add_argument("--scene", default=None, help="Scene ID when recording observed plate")
    p_mfc.add_argument("--landmarks", default="", help="Comma-separated observed landmarks in rendered plate")
    p_mfc.add_argument("--reviewer", default="agent:gpt-6-astra", help="Independent reviewer token")
    p_mfc.add_argument("--notes", default="", help="Optional pixel observation notes")
    p_mfc.set_defaults(func=cmd_compile_contracts)

    p_dr = sub.add_parser("dailies-recut", help="Post-generation Dailies -> Selects -> Scene Recut editorial loop")
    p_dr.add_argument("project_dir")
    p_dr.add_argument("action", choices=["packet", "apply"])
    p_dr.add_argument("--scene", default=None, help="packet: optional scene_id filter")
    p_dr.add_argument("--selects", default=None, help="apply: JSON file of independent reviewer selects & recut windows")
    p_dr.set_defaults(func=cmd_dailies_recut)

    p_ca = sub.add_parser("continuity-audit", help="Build shadow-lifted anatomy crops, neutral A|B cut-pairs, and Cold-Audience continuity gate")
    p_ca.add_argument("project_dir")
    p_ca.add_argument("action", choices=["build", "record", "check"])
    p_ca.add_argument("--stage", choices=["keyframes", "master"], default="keyframes")
    p_ca.add_argument("--verdict", default=None, help="record: JSON file of independent Cold-Audience continuity verdict")
    p_ca.set_defaults(func=cmd_continuity_audit)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    try:
        from studio_face.cpu_governor import apply_worker_governor

        apply_worker_governor()
    except Exception:
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run-pool" and _runtime_bootstrap.lane_mode():
        _runtime_bootstrap.refuse(
            _runtime_bootstrap.TOKEN_LANE_RUN_POOL_REFUSED,
            "a lane process sends only through `python -m muse_studio.pool_runner`",
        )
    if args.command == "run-pool":
        _runtime_bootstrap.require_data_marker()  # H1: also for in-process callers (the import-time check is argv-based)
    # After all imports, before any command reads an account (run-pool, keyframes, accounts-*, ...).
    _runtime_bootstrap.recheck_import_origins()
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
