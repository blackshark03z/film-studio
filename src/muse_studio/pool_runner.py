#!/usr/bin/env python3
"""
Muse Studio Parallel Pool Runner (`N tài khoản × 6 video shots` / `N × 4 keyframes`).
Công cụ thực thi chuyên biệt cho Gemini Agent (kỹ năng `muse-filmmaker`):
  python -m muse_studio.pool_runner capacity  [--max-accounts N]
  python -m muse_studio.pool_runner keyframes <project_dir> [--max-accounts N]
  python -m muse_studio.pool_runner videos    <project_dir> [--max-accounts N] [--max-rounds 3] [--auto-repair]
Lanes: `--lane <id>` (or an open `<project_dir>/lane.json`) restricts the run to that lane's leased accounts;
without a lane every account leased by a live lane is skipped (see `python -m muse_studio.lane`).
"""

try:
    from . import _runtime_bootstrap  # must stay the first statement: verifies the runtime tree before core imports
except ImportError:
    import _runtime_bootstrap  # dual-import fallback (script run / muse_studio dir on sys.path)
_runtime_bootstrap.require_data_marker()  # exit 7 RUNTIME_DATA_NOT_MIGRATED before core.config creates anything

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import List, Optional, Set

try:
    from .core import allocator_claim, lane_producer, send_halt
    from .core.account_manager import AccountManager
    from .core.autoprod_orchestrator import SessionConflictError
    from .core.config import ACCOUNTS_FILE, PROFILES_DIR
    from .core.lane_leases import LaneContext, LeaseRegistry, default_leases_path, read_lane_file, real_leases_path
    from .core.parallel_pool_engine import ParallelPoolEngine
except ImportError:
    from core import allocator_claim, lane_producer, send_halt
    from core.account_manager import AccountManager
    from core.autoprod_orchestrator import SessionConflictError
    from core.config import ACCOUNTS_FILE, PROFILES_DIR
    from core.lane_leases import LaneContext, LeaseRegistry, default_leases_path, read_lane_file, real_leases_path
    from core.parallel_pool_engine import ParallelPoolEngine


def _add_common_pool_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--max-accounts",
        "-n",
        type=int,
        default=None,
        help="Số tài khoản tối đa được cấp N (mặc định dùng toàn bộ tài khoản READY đang rảnh -> công suất N x 6 shots)",
    )
    p.add_argument("--accounts", default="", help="Chỉ định danh sách account_id cụ thể (phẩy cách)")
    p.add_argument("--exclude-accounts", default="", help="Danh sách account_id cần chừa lại cho session khác")
    p.add_argument("--simulate", action="store_true", help="Chạy mô phỏng kiểm thử offline")
    p.add_argument("--accounts-file", default=None, help="File accounts.json tùy chỉnh")
    p.add_argument("--profiles-dir", default=None, help="Thư mục profiles tùy chỉnh")
    p.add_argument(
        "--lane",
        default=None,
        help="Lane id: chỉ dùng tài khoản lane này đang giữ lease (mặc định lấy từ <project_dir>/lane.json nếu đang open)",
    )


def _add_lane_args(p: argparse.ArgumentParser) -> None:
    """AFP/Muse lane mode (contract afp-muse-lane/1). The lease token is NEVER an argument: it arrives on stdin."""
    p.add_argument("--batch-request", default=None, metavar="PATH",
                   help="Lane mode: the AFP batch_request.json (the lease token is read once from stdin)")
    p.add_argument("--film-project", default=None, metavar="DIR", help="Lane mode: the AFP film project directory")
    p.add_argument("--account", default=None, metavar="ID", help="Lane mode: the one account leased to this run")


def _parse_csv_set(raw: str) -> Set[str]:
    return {x.strip() for x in (raw or "").split(",") if x.strip()}


def _resolve_lane(args: argparse.Namespace) -> Optional[LaneContext]:
    """`--lane` wins; otherwise an open `<project_dir>/lane.json` selects the lane automatically."""
    simulate = bool(getattr(args, "simulate", False))
    lane_id = (getattr(args, "lane", None) or "").strip() or None
    leases_file: Optional[str] = None
    project_dir = getattr(args, "project_dir", None)
    lj = read_lane_file(Path(project_dir)) if project_dir else None
    if lj and lj.get("status") == "open":
        if lane_id is None:
            lane_id = lj.get("lane_id") or None
        if lane_id and lj.get("lane_id") == lane_id:
            leases_file = lj.get("leases_file") or None
    if not lane_id:
        return None
    path = Path(leases_file) if leases_file else default_leases_path(simulate=simulate)
    # A --simulate run never writes the production registry.
    read_only = simulate and path.resolve() == real_leases_path().resolve()
    return LaneContext(lane_id, LeaseRegistry(path), read_only=read_only)


def _build_engine(args: argparse.Namespace) -> ParallelPoolEngine:
    storage_f = Path(args.accounts_file) if getattr(args, "accounts_file", None) else ACCOUNTS_FILE
    profiles_d = Path(args.profiles_dir) if getattr(args, "profiles_dir", None) else PROFILES_DIR
    mgr = AccountManager(storage_file=storage_f, profiles_dir=profiles_d)
    return ParallelPoolEngine(
        account_manager=mgr,
        sync_ui=not getattr(args, "no_ui_sync", False),
        lane=_resolve_lane(args),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Muse Parallel Pool Runner: Điều phối cực đại (N tài khoản x 6 video shots)"
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_cap = sub.add_parser("capacity", help="Kiểm tra công suất thực tế (N x 6) & tự lọc tài khoản bận")
    p_cap.add_argument("--verify-unchecked", action="store_true", help="Tự đăng nhập kiểm tra các tài khoản UNCHECKED đang rảnh")
    _add_common_pool_args(p_cap)

    p_kf = sub.add_parser("keyframes", help="Sinh song song Keyframes 00.png trên N tài khoản (N x 4 ảnh/đợt)")
    p_kf.add_argument("project_dir")
    p_kf.add_argument("--include-setups", action="store_true", help="Sinh thêm Master Location Plates vào assets/setups")
    p_kf.add_argument("--include-turnarounds", action="store_true", help="Sinh ảnh nhân vật góc 3/4 và toàn thân còn thiếu")
    p_kf.add_argument("--session-tag", default="pool_keyframes")
    p_kf.add_argument("--clear-halt", action="store_true",
                      help="Remove the machine-wide Muse halt (muse_halt.json, left by a CAPTCHA / verification page) "
                           "after clearing it on Muse; "
                           "unconfirmed keyframe sends stay withheld")
    p_kf.add_argument(
        "--release-unconfirmed", action="store_true",
        help="Release every unconfirmed keyframe send (unconfirmed_keyframes.json) so those images may be resent; "
             "use only after checking on Muse that the earlier generation is finished or dead",
    )
    p_kf.add_argument(
        "--release-unconfirmed-kf", action="append", default=[], metavar="KF_ID",
        help="Release the unconfirmed sends of one keyframe id (repeatable); same check on Muse first",
    )
    p_kf.add_argument("--no-ui-sync", action="store_true")
    _add_lane_args(p_kf)
    _add_common_pool_args(p_kf)

    p_vid = sub.add_parser("videos", help="Sản xuất video hàng đợi động trên N tài khoản (N x 6 shots song song)")
    p_vid.add_argument("project_dir")
    p_vid.add_argument("--max-rounds", type=int, default=3)
    p_vid.add_argument("--auto-repair", action="store_true", default=True, help="Tự chữa prompt các lỗi kỹ thuật QC giữa các vòng")
    p_vid.add_argument("--no-auto-repair", dest="auto_repair", action="store_false", help="Tắt tự chữa tự động để Gemini tự sửa tay")
    p_vid.add_argument(
        "--takes", type=int, default=1,
        help="Independent takes per shot sent in parallel each round (a shot's manifest `takes` field overrides it)",
    )
    p_vid.add_argument(
        "--release-unconfirmed", action="store_true",
        help="Release every unconfirmed submission (batch sent, no result) so those shots may be resent; use only "
             "after checking on Muse that the earlier generation is finished or dead",
    )
    p_vid.add_argument(
        "--release-unconfirmed-shot", action="append", default=[], metavar="SHOT_ID",
        help="Release the unconfirmed submissions of one shot (repeatable); same check on Muse first",
    )
    p_vid.add_argument(
        "--unconfirmed-ttl-min", type=float, default=None,
        help="Minutes after which an unconfirmed submission is flagged EXPIRED_NEEDS_RECONCILE (it still blocks a "
             "resend until released; default env MUSE_UNCONFIRMED_TTL_MIN or 120)",
    )
    p_vid.add_argument("--session-tag", default="pool_videos")
    p_vid.add_argument("--clear-halt", action="store_true",
                       help="Remove the machine-wide Muse halt (muse_halt.json, left by a CAPTCHA / verification "
                            "page) after clearing it on Muse")
    p_vid.add_argument("--no-ui-sync", action="store_true")
    p_vid.add_argument("--ui-sync", action="store_true",
                       help="Explicit UI project sync (the default outside lane mode; refused in lane mode)")
    _add_lane_args(p_vid)
    _add_common_pool_args(p_vid)

    p_rc = sub.add_parser(
        "reclassify",
        help="Lane job dir: recompute lane_result.json from the files on disk (no network, no send); the previous "
             "result is kept as lane_result.prev-<utc>.json",
    )
    p_rc.add_argument("job_dir")

    p_rr = sub.add_parser(
        "recover-result",
        help="Lane job dir of a sent batch with no result (FAILED/SUBMITTED_NO_RESULT): reopen its Muse chat headless "
             "(read-only, no send, no login), download <batch>_result.zip and recompute lane_result.json; no result "
             "leaves everything as it was",
    )
    p_rr.add_argument("job_dir")
    p_rr.add_argument("--chat-url", default=None,
                      help="Muse chat URL found by the operator (only when the dispatch receipt has none)")
    p_rr.add_argument("--wait-s", type=float, default=60.0, help="How long to wait for the result card (s)")
    p_rr.add_argument("--discover", action="store_true",
                      help="Also when the receipt chat holds no result (or there is no chat URL): look for "
                           "<batch>_result.zip in the account's main Muse chat, "
                           "then open the Activity tasks nearest the submit time (read-only) until one shows it; a "
                           "task that proves the handoff never reached Muse exits 6 (MUSE_TASK_FAILED); no result "
                           "exits 3 and keeps the lease held")
    p_rr.add_argument("--max-chats", type=int, default=40,
                      help="With --discover: most Activity tasks to open (default 40)")
    p_rr.add_argument("--stale-check", action="store_true",
                      help="WP S item 0, read-only: for AFP `lane intake --reconcile-stale`. Works also for a job with no "
                           "lane_result.json (account and send time come from the dispatch receipt). Searches the receipt "
                           "chat and the Activity tasks for this job's own batch id only and writes <job>/stale_check.json "
                           "(scan coverage + opened tasks); never writes lane_result.json, never unpacks. Exit 0 = checked, "
                           "7 = a result was found (late-recovery case, not a stale close)")
    _add_common_pool_args(p_rr)

    p_rj = sub.add_parser(
        "rejudge-marks",
        help="Lane job dir: clear DESIGN_CHANGED marks the live design no longer justifies (fingerprint matches); "
             "ledger and result are kept as *.prev-<utc>.json first (no network, no send)",
    )
    p_rj.add_argument("job_dir")

    return parser


HALTED_EXIT_CODE = 4


def _halt_publication(res) -> None:
    """Before exit 4: finish a pending locked publication (backoff, bounded window) and report its outcome
    (PUBLISHED / HALT_PUBLICATION_PENDING / HALT_PENDING_UNWRITTEN; ALREADY_HALTED when another run or process
    published it) plus the broker halt call's outcome (`broker_halt`: None / OK / BROKER_HALT_FAILED)."""
    if res.get("status") == "HALTED":
        res["halt_publication"] = send_halt.finish_publication() or "ALREADY_HALTED"
        res["broker_halt"] = send_halt.broker_halt()


INTEGRITY_EXIT_CODE = 5
# recover-result --discover: a Muse task proves the handoff never reached Muse (or nothing rendered); no result can come.
MUSE_TASK_FAILED_EXIT_CODE = 6
STALE_FOUND_EXIT_CODE = 7   # recover-result --stale-check found the result: a late-recovery case, not a stale close


def _integrity_exit(res) -> int:
    clips = sorted({c for e in res.get("integrity_unpersisted") or [] for c in e.get("clips", [])})
    print(f"[!] INTEGRITY_UNPERSISTED: clip(s) {clips} failed their receipt SHA-256 and could be neither listed in "
          f"integrity_failed.json nor quarantined; the run stopped and the batch is UNCONFIRMED. Fix the batch dir "
          f"(permissions / disk), then reconcile by hand.", file=sys.stderr)
    return INTEGRITY_EXIT_CODE


def _halted_exit(res) -> int:
    print(send_halt.halted_line(res.get("halted")), file=sys.stderr)
    return HALTED_EXIT_CODE


def _refuse_lane(code: str, reason: str, exit_code: int = 1) -> int:
    print(json.dumps({"status": "REFUSED", "code": code, "reason": reason}, indent=2, ensure_ascii=False))
    return exit_code


def _main_lane(args: argparse.Namespace, given: List[str]) -> int:
    """`videos|keyframes --batch-request ... --film-project ... --account ...`: one AFP batch on one leased account.

    `videos` runs a kind=video request, `keyframes` a kind=stills request (the existing keyframe send path); the
    request kind must match the subcommand (checked in lane_producer.run_lane_videos).
    The lease token is read once from stdin and kept in memory only; it never reaches argv, env, logs or files."""
    if args.subcommand not in lane_producer.LANE_SUBCOMMAND_KIND:
        return _refuse_lane("LANE_SUBCOMMAND_REFUSED",
                            f"--{given[0].replace('_', '-')} is only valid for 'videos' or 'keyframes'")
    missing = [f"--{f.replace('_', '-')}" for f in ("batch_request", "film_project", "account")
               if not getattr(args, f, None)]
    if missing:
        return _refuse_lane("LANE_ARGS_INCOMPLETE", "lane mode needs " + ", ".join(missing))
    bad = lane_producer.lane_flag_problem(args)
    if bad:
        return _refuse_lane("LANE_FLAG_REFUSED", f"{bad} is not valid in lane mode (one account, no failover)")
    try:
        token = lane_producer.read_token_stdin()
    except lane_producer.LaneRefusal as r:
        return _refuse_lane(r.code, r.reason, r.exit_code)
    # Lane mode: never a UI sync, no Muse lease registry; the broker lease is the only authority.
    args.no_ui_sync = True
    args.lane = None
    storage_f = Path(args.accounts_file) if getattr(args, "accounts_file", None) else ACCOUNTS_FILE
    profiles_d = Path(args.profiles_dir) if getattr(args, "profiles_dir", None) else PROFILES_DIR
    engine = ParallelPoolEngine(account_manager=AccountManager(storage_file=storage_f, profiles_dir=profiles_d),
                                sync_ui=False, lane=None)
    # A lane process is not "standalone": without an id send_halt never calls the AFP broker for a halt it published.
    send_halt.set_lane_id("lane-" + re.sub(r"[^A-Za-z0-9_.-]", "_", str(args.account))[:64])
    try:
        res, code = lane_producer.run_lane_videos(engine, args, token)
    except lane_producer.LaneRefusal as r:
        return _refuse_lane(r.code, r.reason, r.exit_code)
    print(json.dumps(lane_producer.scrub(res, [token.reveal()]), indent=2, ensure_ascii=False))
    if code == lane_producer.EXIT_HALTED:
        print(send_halt.halted_line(res.get("halted")), file=sys.stderr)
    elif code == lane_producer.EXIT_INTEGRITY:
        print("[!] INTEGRITY_UNPERSISTED: the batch is AMBIGUOUS; reconcile by hand.", file=sys.stderr)
    return code


def _main_reclassify(args: argparse.Namespace) -> int:
    """`reclassify <job_dir>`: offline recompute of a finished lane job's result. No account, no token, no bridge."""
    try:
        out = lane_producer.reclassify_job(Path(args.job_dir))
    except lane_producer.LaneRefusal as r:
        return _refuse_lane(r.code, r.reason, r.exit_code)
    print(json.dumps({"status": "RECLASSIFIED" if out["changed"] else "UNCHANGED", **out}, indent=2,
                     ensure_ascii=False))
    return 0


def _main_recover_result(args: argparse.Namespace) -> int:
    """`recover-result <job_dir>`: late-result recovery (L47). Read-only on Muse; never prints cookies or tokens."""
    import asyncio
    try:
        from .core import late_result
        from .core.headless_muse_client import HeadlessMuseClient
    except ImportError:
        from core import late_result
        from core.headless_muse_client import HeadlessMuseClient

    storage_f = Path(args.accounts_file) if getattr(args, "accounts_file", None) else ACCOUNTS_FILE
    profiles_d = Path(args.profiles_dir) if getattr(args, "profiles_dir", None) else PROFILES_DIR
    client = HeadlessMuseClient(AccountManager(storage_file=storage_f, profiles_dir=profiles_d))
    client.allow_auto_login = False
    job_dir = Path(args.job_dir)
    project_dir = job_dir.resolve().parent.parent if job_dir.resolve().parent.name == "jobs" else None
    if getattr(args, "stale_check", False):
        out = asyncio.run(late_result.stale_check(job_dir, client, wait_seconds=args.wait_s, project_dir=project_dir,
                                                  max_chats=max(1, int(getattr(args, "max_chats", 40) or 40))))
        print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
        return {"STALE_CHECKED": 0, "FOUND_RESULT": STALE_FOUND_EXIT_CODE, "BLOCKED": HALTED_EXIT_CODE,
                "HALTED": HALTED_EXIT_CODE}.get(out.get("status"), 1)
    out = asyncio.run(late_result.recover_job(job_dir, client, chat_url_override=args.chat_url,
                                              wait_seconds=args.wait_s, project_dir=project_dir,
                                              discover=bool(getattr(args, "discover", False)),
                                              max_chats=max(1, int(getattr(args, "max_chats", 40) or 40))))
    print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    return {"RECOVERED": 0, "NO_RESULT": 3, "BLOCKED": HALTED_EXIT_CODE, "HALTED": HALTED_EXIT_CODE,
            "MUSE_TASK_FAILED": MUSE_TASK_FAILED_EXIT_CODE}.get(out.get("status"), 1)


def _main_rejudge_marks(args: argparse.Namespace) -> int:
    """`rejudge-marks <job_dir>`: offline audited clearing of false DESIGN_CHANGED marks. No account, token or bridge."""
    try:
        out = lane_producer.rejudge_design_marks(Path(args.job_dir))
    except lane_producer.LaneRefusal as r:
        return _refuse_lane(r.code, r.reason, r.exit_code)
    print(json.dumps({"status": "REJUDGED" if out["changed"] else "UNCHANGED", **out}, indent=2,
                     ensure_ascii=False))
    return 0


def _allocator_guard(args: argparse.Namespace, lane_mode: bool) -> Optional[int]:
    """Allocator single mode (contract section 11): one plain read of the AFP claim, before any write or browser start.

    Lane mode needs the claim to say afp-broker; standalone real sends refuse while it does (or when it is unreadable).
    --simulate and the read-only capacity probe (no --verify-unchecked login) are never refused."""
    if getattr(args, "simulate", False):
        return None
    if lane_mode:
        try:
            allocator_claim.require_broker_owner()
        except allocator_claim.AllocatorRefused as r:
            return _refuse_lane(r.code, str(r))
        return None
    if args.subcommand == "capacity" and not getattr(args, "verify_unchecked", False):
        return None
    code = allocator_claim.allocator_refusal(False)
    if code:
        return _refuse_lane(code, "refused by the AFP allocator claim (allocator_owner.json); nothing was written")
    return None


def _lane_mode_standalone_guard(args: argparse.Namespace) -> Optional[int]:
    """Runtime lane mode (STUDIO_LANE_MODE=1): a send without lane flags would skip the broker CHECK_GO. Refuse it.

    Mirrors the _allocator_guard exemptions: --simulate and the read-only capacity probe are never refused."""
    if os.environ.get("STUDIO_LANE_MODE") != "1" or getattr(args, "simulate", False):
        return None
    if args.subcommand == "capacity" and not getattr(args, "verify_unchecked", False):
        return None
    return _refuse_lane("LANE_MODE_STANDALONE_REFUSED",
                        "in runtime lane mode Muse sends only through the AFP lane (videos --batch-request "
                        "--film-project --account); nothing was written")


def main(argv: Optional[List[str]] = None) -> int:
    try:
        from studio_face.cpu_governor import apply_worker_governor
        apply_worker_governor()
    except Exception:
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    _runtime_bootstrap.recheck_import_origins()  # after all imports, before the first account is read
    if args.subcommand == "reclassify":
        return _main_reclassify(args)
    if args.subcommand == "rejudge-marks":
        return _main_rejudge_marks(args)
    if args.subcommand == "recover-result":
        return _main_recover_result(args)
    lane_flags = [f for f in ("batch_request", "film_project", "account") if getattr(args, f, None)]
    if not lane_flags:
        blocked = _lane_mode_standalone_guard(args)
        if blocked is not None:
            return blocked
    blocked = _allocator_guard(args, bool(lane_flags))
    if blocked is not None:
        return blocked
    if lane_flags:
        return _main_lane(args, lane_flags)
    engine = _build_engine(args)
    send_halt.set_lane_id(engine.lane.lane_id if getattr(engine, "lane", None) is not None else None)
    only = _parse_csv_set(args.accounts)
    excl = _parse_csv_set(args.exclude_accounts)

    try:
        if args.subcommand == "capacity":
            res = engine.inspect_capacity(
                max_accounts=args.max_accounts,
                only_accounts=only,
                exclude_accounts=excl,
                auto_verify_unchecked=args.verify_unchecked,
                simulate=args.simulate,
            )
            if engine.lane is not None:
                res["lane"] = engine.lane.report()
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if res["granted_accounts"] > 0 else 2

        if args.subcommand == "keyframes":
            res = engine.run_keyframes(
                project_dir=Path(args.project_dir),
                max_accounts=args.max_accounts,
                only_accounts=only,
                exclude_accounts=excl,
                simulate=args.simulate,
                include_setups=bool(getattr(args, "include_setups", False)),
                include_turnarounds=args.include_turnarounds,
                session_tag=args.session_tag,
                clear_halt=args.clear_halt,
                release_unconfirmed=(True if args.release_unconfirmed else list(args.release_unconfirmed_kf)),
            )
            _halt_publication(res)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            if res["status"] == "HALTED":
                return _halted_exit(res)
            if res["status"] == "COMPLETED":
                return 0
            return 2 if res["status"] == "BLOCKED_NO_ACCOUNTS" else 1

        if args.subcommand == "videos":
            res = engine.run_videos(
                project_dir=Path(args.project_dir),
                max_accounts=args.max_accounts,
                only_accounts=only,
                exclude_accounts=excl,
                max_rounds=args.max_rounds,
                auto_repair=args.auto_repair,
                simulate=args.simulate,
                session_tag=args.session_tag,
                takes=args.takes,
                release_unconfirmed=(True if args.release_unconfirmed
                                     else list(args.release_unconfirmed_shot)),
                unconfirmed_ttl_min=args.unconfirmed_ttl_min,
                clear_halt=args.clear_halt,
            )
            _halt_publication(res)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            if res["status"] == "HALTED":
                return _halted_exit(res)
            if res["status"] == "INTEGRITY_UNPERSISTED":
                return _integrity_exit(res)
            if res["status"] == "COMPLETED":
                return 0
            return 2 if res["status"] == "BLOCKED_NO_ACCOUNTS" else 1

    except SessionConflictError as ce:
        print(f"[-] SESSION_CONFLICT: {ce}")
        return 3

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
