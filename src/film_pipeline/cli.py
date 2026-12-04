"""Generic film CLI over a Production Package (`films/<film_id>/`): new, validate, status."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if (ROOT / "src").is_dir() and str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
DEFAULT_FILMS_DIR = (ROOT / "films") if (ROOT / "films").is_dir() else (Path.cwd() / "films")

from typing import TYPE_CHECKING, Any  # noqa: E402

if TYPE_CHECKING:
    from film_pipeline.production.gates import evaluate_gates, summary
    from film_pipeline.production.package import (
        SCRIPT_FILE, STAGE_FILES, FilmHeader, PackageError, load_package, save_header,
    )
    from film_pipeline.production.plan import plan_package


def __getattr__(name: str) -> Any:
    if name in ("evaluate_gates", "summary"):
        from film_pipeline.production import gates as _gates
        value = getattr(_gates, name)
    elif name == "plan_package":
        from film_pipeline.production.plan import plan_package as value
    elif name in ("SCRIPT_FILE", "STAGE_FILES", "FilmHeader", "PackageError", "load_package", "save_header"):
        from film_pipeline.production import package as _pkg
        value = getattr(_pkg, name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


GENERATORS_FILE_HELP = ("JSON list of {role: video+audio|image|voice|music, name, model, settings}: what each generator made "
                        "(instead of --generators)")


def _emit(payload: dict) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _muse_clear_halt() -> tuple[bool, str]:
    """``(ok, detail)``: clear the Muse halt through Muse's own ``clear-halt`` command in a child process (injectable:
    tests replace this function; it never runs a real child under test)."""
    from film_pipeline.agentic.lane_intake import run_muse_clear_halt

    return run_muse_clear_halt()


def _generators(args):
    """The generator input of titles / versions / deliver: the --generators text, or the records of --generators-file."""
    if args.generators_file is None:
        return args.generators
    if args.generators:
        raise ValueError("use --generators or --generators-file, not both")
    from film_pipeline.production.generators import load_generators_file
    return load_generators_file(args.generators_file)


def scaffold(film_id: str, profile: str, root: Path, title: str | None, *, portrait_9x16: bool = False) -> Path:
    from film_pipeline.production.package import SCRIPT_FILE, STAGE_FILES, FilmHeader, PackageError, save_header
    target = root / film_id
    if target.exists() and any(target.iterdir()):
        raise PackageError(f"{target} is not empty; refusing to overwrite")
    header = FilmHeader(film_id=film_id, title=title or film_id, profile=profile, portrait_9x16=portrait_9x16,
                        qc_evidence_version=2, defaults_version=2)
    save_header(target, header)
    for name in STAGE_FILES.values():
        (target / name).write_text("{}\n", encoding="utf-8", newline="\n")
    if profile == "drama":
        (target / SCRIPT_FILE).write_text("", encoding="utf-8", newline="\n")
    (target / "media").mkdir(exist_ok=True)
    return target


def _narration(args, rest: list[str], parser) -> int:
    from film_pipeline.production.narration import build_package, status_report
    if args.verb in ("prepare", "resume", "finish"):  # thin wrappers: same arguments as tools/film_e2e.py
        sys.path.insert(0, str(ROOT / "tools"))
        import film_e2e
        forwarded = [args.verb, *rest]
        for flag, value in (("--db", args.db), ("--project-id", args.project_id), ("--project", args.project),
                            ("--out", args.out)):
            if value is not None:
                forwarded += [flag, str(value)]
        sys.argv = ["film_e2e.py", *forwarded]
        film_e2e.main()
        return 0
    if rest:
        parser.error(f"unrecognized arguments: {' '.join(rest)}")
    if args.verb == "import":
        if not args.project or not args.out:
            parser.error("narration import needs --project and --out")
        _emit(build_package(args.project, args.out, film_id=args.film_id, title=args.title,
                            language=args.language, refresh=args.refresh))
        return 0
    if not args.film:
        parser.error("narration status needs --film")
    from film_pipeline.production.package import PackageError, load_package
    pkg = load_package(args.film)
    if pkg.header.profile != "narration":
        raise PackageError(f"{args.film} is a {pkg.header.profile} package, not narration")
    report = status_report(pkg, args.db, args.project_id)
    _emit(report)
    return 1 if report["package"]["blocked"] or report.get("error") else 0


def _motion(args, pkg) -> int:
    """`motion`: exit 0 PASS, 1 FLAG (findings for the reviewer), 2 error."""
    from film_pipeline.drama import trajectory as tj
    shots = pkg.typed.get("shots")
    decl = next((g for g in shots.generations if g.generation_id == args.gid), None) if shots is not None else None
    if decl is None:
        _emit({"error": f"unknown generation {args.gid!r}"})
        return 2
    if decl.tracked is None:
        _emit({"error": f"{args.gid} has no `tracked` motion in 04_shots.json"})
        return 2
    if not args.clip.is_file():
        _emit({"error": f"clip not found: {args.clip}"})
        return 2
    acts = [p for p in decl.choreography.phases if p.kind == "ACTION"]
    phase = next((p for p in acts if p.motion), acts[0] if acts else None)
    if phase is None:
        _emit({"error": f"{args.gid} has no ACTION phase"})
        return 2
    window = (phase.start_s, phase.end_s)
    t = decl.tracked
    try:
        curve = tj.motion_curve(args.clip, t.roi, t.axis)
    except ValueError as exc:
        _emit({"error": str(exc)})
        return 2
    verdict = tj.judge_motion(curve, direction=t.direction, action=window)
    if args.plot:
        tj.plot_curve(curve, window, args.plot)
    _emit({"gid": args.gid, "clip": str(args.clip), "verdict": "FLAG" if verdict["findings"] else "PASS",
           "note": "a measurement for the reviewer, not an acceptance of the take", "tracked": t.model_dump(),
           "action_window": list(window), "findings": verdict["findings"], "peak_t": verdict["peak_t"],
           "peak": verdict["peak"], "final": verdict["final"], "curve": verdict["curve"],
           **({"plot": str(args.plot)} if args.plot else {})})
    return 1 if verdict["findings"] else 0


def _accounts(args: argparse.Namespace) -> int:
    """``afp-film accounts``: the broker's accounts by id/label only. Never enumerates browser profiles and never reads
    cookies; a stored CDP endpoint is never printed."""
    from film_pipeline.agentic.broker import Broker, default_db_path
    broker = Broker(args.db or default_db_path())

    def view(extra: dict[str, object] | None = None) -> dict[str, object]:
        return {**(extra or {}), "db": str(broker.db_path), "accounts": broker.accounts_view()}

    try:
        if args.verb == "list":
            _emit(view({"readonly": True}))
            return 0
        if not args.account:
            _emit({"ok": False, "error": f"accounts {args.verb} needs --account"})
            return 2
        if args.verb == "register":
            slots = {}
            for item in args.slots:
                kind, _, n = item.partition("=")
                slots[kind.strip()] = int(n)
            broker.register_account(args.account, args.credits, provider=args.provider, label=args.label,
                                    slots=slots or None, quota_mode=args.quota_mode, quota_unit=args.quota_unit,
                                    daily_quota=args.daily_quota, daily_video_cap=args.daily_video_cap,
                                    probe_max_age_s=args.probe_max_age_s,
                                    reserve_pct=args.reserve_pct, cdp_endpoint=args.cdp_endpoint, project=args.project)
        elif args.verb == "set-state":
            if not args.state:
                _emit({"ok": False, "error": "accounts set-state needs --state, --by and --reason"})
                return 2
            broker.set_state(args.account, args.state, by=args.by, reason=args.reason)
        elif args.verb == "probe":
            if args.weekly_remaining_pct is None:
                _emit({"ok": False, "error": "accounts probe needs --weekly-remaining-pct"})
                return 2
            broker.record_probe(args.account, args.weekly_remaining_pct,
                                bonus_remaining_pct=args.bonus_remaining_pct)
    except (KeyError, ValueError, RuntimeError) as exc:
        _emit({"ok": False, "error": str(exc.args[0] if isinstance(exc, KeyError) and exc.args else exc)})
        return 1
    _emit(view({"ok": True}))
    return 0


TOKEN_VERBS = ("check", "mark", "release", "login-check", "settle", "settle-not-sent")


def _lease_token(args: argparse.Namespace) -> tuple[str, str]:
    """``(token, usage error)``: ``--token-stdin`` reads one JSON line ``{"lease_token": "..."}`` from stdin (the
    lanes' way: the token never appears on a command line); ``--token`` is for tests. No error repeats the input."""
    if not args.token_stdin:
        return args.token, ""
    if args.token:
        return "", "pass --token or --token-stdin, not both"
    line = sys.stdin.readline()
    try:
        body = json.loads(line)
    except ValueError:
        body = None
    token = body.get("lease_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token.strip():
        return "", '--token-stdin needs one JSON line {"lease_token": "..."} on stdin (the input is not shown)'
    return token.strip(), ""


def _lane_record_attempt(args: argparse.Namespace) -> int:
    """``afp-film lane record-attempt``: one JSON object on stdin (lane_ledger.py documents it), one JSON object out.
    Exit 0 recorded, 2 usage, 3 every refusal or error. Takes no token and no other option."""
    from film_pipeline.agentic import lane_ledger as LL
    if args.spec or args.job:
        out = {"ok": False, "code": "USAGE", "reason": "record-attempt takes only the JSON payload on stdin"}
    else:
        try:
            raw = json.loads(sys.stdin.read())
        except ValueError:
            out = {"ok": False, "code": "USAGE", "reason": "stdin must be one JSON object (the input is not shown)"}
        else:
            out = LL.record_attempts(raw)
    _emit(out)
    if out.get("ok"):
        return 0
    return 2 if out.get("code") == "USAGE" else 3


LANE_SHOTS_STUB = {"generations": []}


def lane_onboard(muse_film: str | Path, *, cap: str | None, film_id: str | None = None,
                 root: Path = DEFAULT_FILMS_DIR, title: str | None = None) -> dict:
    """Create or refresh the lane-only AFP film package of an existing Muse project (idempotent).

    The package carries what the lane reads from AFP: film.json (film_id, a ``muse_requests`` cap), an empty-but-typed
    04_shots.json (``{"generations": []}``: Muse shots have no AFP choreography/coverage, so none are invented; the
    lane's slots and takes come from the Muse manifest) and the takes ledger. A refresh never rewrites a non-empty
    04_shots.json and changes the cap only when ``cap`` is given. Fail closed: ``{"ok": False, "code", "reason"}``."""
    def no(code: str, reason: str) -> dict:
        return {"ok": False, "code": code, "reason": reason}
    muse = Path(muse_film).resolve()
    bible_path, manifest_path = muse / "story_bible.json", muse / "shots_manifest.json"
    try:
        bible = json.loads(bible_path.read_text(encoding="utf-8"))
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return no("MUSE_PROJECT_INVALID", f"{muse}: story_bible.json / shots_manifest.json unreadable "
                                          f"({type(exc).__name__})")
    if not isinstance(bible, dict) or not isinstance(manifest, dict) or not isinstance(manifest.get("shots"), list):
        return no("MUSE_PROJECT_INVALID", f"{muse}: story_bible.json or shots_manifest.json is not a Muse project")
    bible_id = str(bible.get("film_id") or "").strip()
    fid = (film_id or bible_id or muse.name).strip()
    if bible_id and fid != bible_id:
        return no("FILM_ID_CONFLICT", f"--film-id {fid!r} differs from the Muse bible's film_id {bible_id!r}")
    cap_value: float | str | None = None
    if cap is not None:
        if str(cap).strip().lower() == "unlimited":
            cap_value = "unlimited"
        else:
            try:
                cap_value = float(cap)
            except ValueError:
                cap_value = -1.0
            if not cap_value >= 0:
                return no("USAGE", "--cap must be a number >= 0 or 'unlimited'")
    target = Path(root) / fid
    created = not (target / "film.json").is_file()
    from film_pipeline.production.package import STAGE_FILES, FilmHeader, PackageError, save_header
    try:
        if created:
            if target.exists() and any(target.iterdir()):
                return no("PACKAGE_NOT_EMPTY", f"{target} exists without film.json; refusing to overwrite")
            if cap_value is None:
                return no("USAGE", "a new lane film needs --cap N|unlimited (muse_requests)")
            scaffold(fid, "drama", Path(root), title or str(bible.get("project_title") or fid))
        header = FilmHeader.model_validate(json.loads((target / "film.json").read_text(encoding="utf-8")))
        if header.film_id != fid:
            return no("FILM_ID_CONFLICT", f"{target}/film.json is film {header.film_id!r}, not {fid!r}")
        if cap_value is not None:
            header.budget.caps["muse_requests"] = cap_value
            save_header(target, header)
        shots_file = target / STAGE_FILES["shots"]
        shots_raw = json.loads(shots_file.read_text(encoding="utf-8")) if shots_file.is_file() else {}
        stubbed = shots_raw == {}
        if stubbed:
            shots_file.write_text(json.dumps(LANE_SHOTS_STUB) + "\n", encoding="utf-8", newline="\n")
    except (OSError, ValueError, PackageError) as exc:
        return no("ERROR", f"{type(exc).__name__}: {exc}"[:300])
    cap_now = FilmHeader.model_validate(json.loads((target / "film.json").read_text(encoding="utf-8"))).budget.caps.get("muse_requests")
    return {"ok": True, "code": "OK", "reason": "", "film_id": fid, "film_root": str(target.resolve()),
            "muse_film": str(muse), "created": created, "shots_stubbed": stubbed, "cap_muse_requests": cap_now,
            "manifest_shots": len(manifest["shots"])}


def lane_bootstrap(muse_film: str | Path, *, cap: str | None = None, film_id: str | None = None,
                   root: Path = DEFAULT_FILMS_DIR, title: str | None = None, from_spec: Path | None = None,
                   spec_out: Path | None = None, dry_run: bool = False, muse_cmd=None) -> tuple[dict, int]:
    """``lane bootstrap`` (WP LANE_STABILITY_SHIP1 S4): onboard -> lane-design plan -> keyframes_index -> compile ->
    first-frame check -> autopilot spec, idempotent, stops at the first failing step. ``muse_cmd`` runs the Muse CLI
    (argv -> (rc, stdout)); tests inject a fake. Returns (summary, exit code)."""
    from film_pipeline.agentic import lane_bootstrap as LB
    return LB.bootstrap(muse_film, onboard=lane_onboard, cap=cap, film_id=film_id, root=root, title=title,
                        from_spec=from_spec, spec_out=spec_out, dry_run=dry_run, muse_cmd=muse_cmd)


def _lane(args: argparse.Namespace) -> int:
    """``afp-film lane``: S2-lite jobs and intake, synchronous. Exit 0 ok, 1 needs attention, 2 usage, 3 refused/error."""
    stray = [flag for flag, used in (("--reconcile-stale", args.reconcile_stale), ("--operator", args.operator),
                                     ("--reconcile-not-delivered", args.reconcile_not_delivered),
                                     ("--vm-receipt-only", args.vm_receipt_only),
                                     ("--declare-lost", args.declare_lost), ("--reason", args.reason),
                                     ("--dry-run", args.dry_run and args.verb != "bootstrap")) if used]
    if stray and args.verb != "intake":   # a silently ignored --dry-run would turn a rehearsal into a real run
        _emit({"ok": False, "code": "USAGE", "reason": f"{', '.join(stray)} applies to 'lane intake' only"})
        return 2
    if args.verb == "accounts":   # ship2-readiness W4: Muse Studio account -> ACTIVE in the lease pool
        if args.rest[:1] != ["onboard"]:
            _emit({"ok": False, "code": "USAGE", "reason": "lane accounts onboard <account_id ...> | --all-new"})
            return 2
        from film_pipeline.agentic import lane_accounts
        out, code = lane_accounts.onboard(args.rest[1:], all_new=args.all_new, broker_db=args.broker_db)
        _emit(out)
        return code
    if args.rest or args.all_new:
        _emit({"ok": False, "code": "USAGE", "reason": f"unexpected arguments for 'lane {args.verb}'"})
        return 2
    if args.verb == "record-attempt":   # the lane's locked check-and-record: no job store, no token, no broker call
        return _lane_record_attempt(args)
    import sqlite3
    from film_pipeline.agentic import lane_intake as LI
    from film_pipeline.agentic import lane_jobs as LJ
    if args.verb == "run":   # multi-account wave runner (agentic/lane_runner.py); no job store of its own
        from film_pipeline.agentic import lane_runner as LR
        if not args.plan:
            out, code = {"ok": False, "code": "USAGE", "reason": "run needs --plan"}, 2
        else:
            out, code = LR.run_plan(args.plan)
        _emit(out)
        return code
    if args.verb == "autopilot":   # film-level driver over `lane run` rounds (agentic/lane_autopilot.py); no job store
        from film_pipeline.agentic import lane_autopilot as AP
        if not args.spec:
            out, code = {"ok": False, "code": "USAGE", "reason": "autopilot needs --spec"}, 2
        elif args.pause:
            out, code = AP.request_pause(args.spec, args.why)
        elif args.reset_breaker:
            out, code = AP.reset_breaker(args.spec)
        elif args.requeue:
            out, code = AP.requeue(args.spec, args.requeue.split(","), args.requeue_reason)
        elif args.approve:
            out, code = AP.approve(args.spec, args.approve, args.why)
        elif args.reject:
            out, code = AP.reject(args.spec, args.reject, args.why)
        else:
            out, code = AP.run_autopilot(args.spec)
        _emit(out)
        return code
    if args.verb == "onboard":   # create / refresh the lane-only film package of a Muse project; no job store
        if not args.muse_film:
            out = {"ok": False, "code": "USAGE", "reason": "onboard needs --muse-film"}
        else:
            out = lane_onboard(args.muse_film, cap=args.cap, film_id=args.film_id, root=args.root, title=args.title)
        _emit(out)
        return 0 if out.get("ok") else (2 if out.get("code") == "USAGE" else 3)
    if args.verb == "bootstrap":   # onboard + plan + index + compile + spec in one idempotent step; no job store, no send
        out, code = lane_bootstrap(args.muse_film, cap=args.cap, film_id=args.film_id, root=args.root, title=args.title,
                                   from_spec=args.from_spec, spec_out=args.spec_out, dry_run=args.dry_run)
        _emit(out)
        return code
    cleanup = contextlib.ExitStack()
    try:
        # a --dry-run reads a copy: building a JobStore on the real DB would create or migrate it
        store = cleanup.enter_context(LJ.rehearsal_store(args.jobs_db)) if args.dry_run else LJ.JobStore(args.jobs_db)
        if args.verb == "prepare":
            if not args.spec:
                out = {"ok": False, "code": "USAGE", "reason": "prepare needs --spec"}
            else:
                try:
                    spec = json.loads(args.spec.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    out = {"ok": False, "code": "USAGE", "reason": f"--spec unreadable: {type(exc).__name__}"}
                else:
                    out = LJ.prepare_job(spec, store=store)
        elif not args.job:
            out = {"ok": False, "code": "USAGE", "reason": f"{args.verb} needs --job"}
        elif args.verb == "intake":
            out = LI.intake_job(args.job, store=store, broker_db=args.broker_db, lane_exit_code=args.lane_exit_code,
                                settle_broker=not args.no_broker_settle, settle_unsent=not args.no_settle_not_sent,
                                run_muse_steps=not args.no_muse_steps,
                                reconcile_prepared=args.reconcile_prepared,
                                reconcile_late_result=args.reconcile_late_result,
                                reconcile_request_held=args.reconcile_request_held,
                                reconcile_no_result=args.reconcile_no_result,
                                reconcile_stale=args.reconcile_stale, stale_operator=args.operator,
                                reconcile_not_delivered=args.reconcile_not_delivered,
                                vm_receipt_only=args.vm_receipt_only,
                                declare_lost=args.declare_lost, lost_reason=args.reason,
                                dry_run=args.dry_run,
                                qc_scope=args.qc_scope, defer_muse_steps=args.defer_muse_steps)
        else:
            job = store.find_job(args.job)
            out = {"ok": False, "code": "NOT_FOUND", "reason": f"no job {args.job!r}"} if job is None else {
                "ok": True, "code": "OK", "reason": "", "job": job, "children": store.children(job["job_key"]),
                "events": store.events(job_key=job["job_key"])}
    except (sqlite3.Error, OSError) as exc:
        out = {"ok": False, "code": "ERROR", "reason": f"{type(exc).__name__}: {exc}"[:300]}
    finally:
        cleanup.close()
    _emit(out)
    if out.get("ok"):
        return 1 if out.get("attention") else 0
    return 2 if out.get("code") == "USAGE" else 3


def _broker_api(args: argparse.Namespace) -> int:
    """``afp-film broker``: the lane API verbs; prints the result dict as JSON, exits with its stable code."""
    from film_pipeline.agentic import broker_api as api
    db = args.db
    one = args.child[0].partition("=")[0].strip() if args.child else ""
    token, bad = _lease_token(args) if args.verb in TOKEN_VERBS else ("", "")
    if args.verb not in TOKEN_VERBS and (args.token or args.token_stdin):
        bad = f"{args.verb} takes no lease token"
    if bad:
        out = {"ok": False, "code": "USAGE", "reason": bad}
    elif args.verb == "acquire":
        try:
            children = []
            for item in args.child:
                key, _, rest = item.partition("=")
                amount, _, shot = rest.partition("@")
                children.append({"child_key": key.strip(), "take_id": key.strip(), "shot_key": shot.strip(),
                                 "amount": float(amount) if amount.strip() else None})
        except ValueError:
            out = {"ok": False, "code": "USAGE", "reason": "--child takes KEY=AMOUNT@SHOT_KEY"}
        else:
            out = api.acquire(args.account, args.lease_key, children, unit=args.unit, provider=args.provider,
                              film_root=args.film, job_kind=args.job_kind, holder=args.holder, epoch=args.epoch,
                              db=db)
    elif args.verb == "check":
        keys = [c.partition("=")[0].strip() for c in args.child]
        out = api.check_before_enter(args.lease_key, token, child_keys=keys, epoch=args.epoch,
                                     incarnation=args.incarnation, db=db)
    elif args.verb == "mark":
        out = api.mark(args.lease_key, token, one, args.state, spent=args.spent, reason=args.reason,
                       epoch=args.epoch, incarnation=args.incarnation, db=db)
    elif args.verb == "release":
        out = api.release(args.lease_key, token, db=db)
    elif args.verb == "status":
        out = api.status(db=db)
    elif args.verb == "allocator-claim":
        out = api.allocator_claim(by=args.by, db=db)
    elif args.verb == "allocator-release":
        out = api.allocator_release(by=args.by, db=db)
    elif args.verb == "settle":
        out = api.settle(args.lease_key, spent=args.spent, child_key=one or None, note=args.reason,
                         lease_token=token or None, db=db)
    elif args.verb == "settle-not-sent":
        if len(args.child) != 1 or not args.evidence.strip():
            out = {"ok": False, "code": "USAGE", "reason": "settle-not-sent needs one --child and --evidence"}
        else:
            out = api.settle_not_sent(one, args.evidence, lease_key=args.lease_key, lease_token=token, db=db)
    elif args.verb == "login-check":
        if args.epoch is None:
            out = {"ok": False, "code": "USAGE", "reason": "login-check needs --epoch"}
        else:
            out = api.check_before_login(args.account, cause=args.cause, epoch=args.epoch, lease_key=args.lease_key,
                                         lease_token=token, claimant=args.claimant, db=db)
    elif args.verb == "login-result":
        if args.result not in ("ok", "failed"):
            out = {"ok": False, "code": "USAGE", "reason": "login-result needs --result ok|failed"}
        else:
            out = api.login_result(args.account, ok=args.result == "ok", db=db)
    elif args.verb == "claim":
        if args.epoch is None:
            out = {"ok": False, "code": "USAGE", "reason": "claim needs --epoch and --claimant"}
        else:
            out = api.claim_profile(args.account, claimant=args.claimant, epoch=args.epoch, db=db)
    elif args.verb == "probe":
        if args.weekly_remaining_pct is None:
            out = {"ok": False, "code": "USAGE", "reason": "probe needs --weekly-remaining-pct"}
        else:
            out = api.probe(args.account, weekly_remaining_pct=args.weekly_remaining_pct,
                            bonus_remaining_pct=args.bonus_remaining_pct, db=db)
    elif args.verb == "import-legacy":
        out = api.import_legacy(args.films_dir or "", db=db) if args.films_dir else             {"ok": False, "code": "USAGE", "reason": "import-legacy needs --films-dir"}
    elif args.verb == "import-resolve":
        out = api.import_resolve(args.films_dir, args.key, by=args.by, reason=args.reason, amount=args.amount,
                                 unit=args.unit, day=args.day, provider=args.provider, db=db) if args.films_dir else \
            {"ok": False, "code": "USAGE", "reason": "import-resolve needs --films-dir, --key, --by and --reason"}
    else:
        out = api.halt(args.provider, args.account, args.reason, kind=args.kind, db=db)
    _emit(out)
    return api.exit_code(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    new = actions.add_parser("new", help="scaffold an empty package")
    new.add_argument("film_id")
    new.add_argument("--profile", required=True, choices=["drama", "narration"])
    new.add_argument("--title")
    new.add_argument("--root", type=Path, default=DEFAULT_FILMS_DIR, help="directory holding film packages")
    new.add_argument("--portrait-9x16", action="store_true", help="enable 9:16 portrait delivery in film.json (default: 16:9 only)")
    for name, text in (("validate", "evaluate gates; exit 1 if any gate BLOCKs"),
                       ("status", "stages present, gates, counts")):
        sub = actions.add_parser(name, help=text)
        sub.add_argument("--film", required=name != "status", type=Path)
        if name == "validate":
            sub.add_argument("--sync-gates", action="store_true",
                             help="sync evaluated gate statuses into film.json['gates'] when safe")
        if name == "status":
            sub.add_argument("--all", nargs="?", const=DEFAULT_FILMS_DIR, type=Path, metavar="FILMS_DIR",
                             help="one row per package under FILMS_DIR (default: films/): gates, credits, usable seconds, retake rate, next action")
            sub.add_argument("--package", type=Path, help="restore check of a delivery/ archive, wherever it was copied to: every hash, the package, the disclosure, missing dependencies")
    plan = actions.add_parser("plan", help="write prompts, start-frame still prompts, storyboard and gate3.json")
    plan.add_argument("--film", required=True, type=Path)
    plan.add_argument("--out", required=True, type=Path)
    plan.add_argument("--takes", type=Path, help="directory of reviewed <gid>.mp4 takes (marks end states verified)")
    plan.add_argument("--no-storyboard", action="store_true")
    plan.add_argument("--approve-storyboard", metavar="REVIEWER",
                      help="mark every rendered storyboard frame APPROVED by this reviewer (explicit; default PENDING)")
    imp = actions.add_parser("impact", help="what to redo when a versioned design changes")
    imp.add_argument("--film", required=True, type=Path)
    imp.add_argument("--design", required=True)
    cont = actions.add_parser("continuity", help="continuity bible: action/spatial/object/temporal/visual/emotional")
    cont.add_argument("--film", required=True, type=Path)
    cam = actions.add_parser("camera", help="camera & lighting plan: sizes, axis side, size runs, light consistency")
    cam.add_argument("--film", required=True, type=Path)
    gen_r = actions.add_parser("generability", help="rate each shot GREEN/AMBER/RED for the video model, with findings and drafts")
    gen_r.add_argument("--film", required=True, type=Path)
    ani = actions.add_parser("animatic", help="timed storyboard animatic (mp4 + srt + timing report), 0 credits")
    ani.add_argument("--film", required=True, type=Path)
    ani.add_argument("--out", type=Path, help="output directory (default: <film>/media)")
    ani.add_argument("--stills", type=Path, help="directory of approved start stills <gid>.png")
    ani.add_argument("--storyboard", type=Path, help="directory of plan storyboard frames <gid>.png")
    ani.add_argument("--audio", type=Path, help="directory of temp dialogue tracks <gid>.wav (silence if absent)")
    voi = actions.add_parser("voice", help="synthesize dialogue/narration audio via external D:\\Voice Studio engine")
    voi.add_argument("--film", required=True, type=Path)
    voi.add_argument("--out", type=Path, help="output directory (default: <film>/audio/voice_studio)")
    voi.add_argument("--script", type=Path, help="override script path (default: <film>/script.fountain for drama)")
    voi.add_argument("--ir", type=Path, help="optional pre-directed/edited voice_script.json")
    voi.add_argument("--cast", type=Path, help="optional cast.yaml for multi-speaker drama")
    voi.add_argument("--provider", default=None, help="override provider: vieneu, kokoro, elevenlabs, edge")
    voi.add_argument("--voice", default=None, help="logical voice id or provider:voice")
    voi.add_argument("--language", default="auto")
    voi.add_argument("--fps", type=int, default=24)
    voi.add_argument("--llm", action="store_true", help="enable LLM Voice Director")
    voi.add_argument("--llm-provider", default=None, help="LLM provider: gemini, openai, deepseek, openrouter, ollama")
    voi.add_argument("--llm-model", default=None, help="override LLM model ID (e.g. gemini-4-neon, deepseek-flash)")
    voi.add_argument("--voice-server", default=None, help="Voice Studio gateway URL (default: auto-detect :8890; pass 'off' for standalone)")
    voi.add_argument("--voice-engine", type=Path, default=None, help="Voice Studio dir (default: AFP_VOICE_STUDIO_DIR or D:\\Voice Studio)")
    pln = actions.add_parser("planning", help="budget, schedule, risk register and rights ledger")
    pln.add_argument("--film", required=True, type=Path)
    tk = actions.add_parser("takes", help="take log: --register a rendered clip, or list the log")
    tk.add_argument("--film", required=True, type=Path)
    tk.add_argument("--register", metavar="GENERATION_ID")
    tk.add_argument("--clip", type=Path)
    tk.add_argument("--prompt", type=Path, help="the exact prompt text that was sent")
    tk.add_argument("--start-frame", type=Path)
    tk.add_argument("--route", default="start_frame+Khung hinh")
    tk.add_argument("--model", default="")
    tk.add_argument("--credits", type=float)
    tk.add_argument("--merge-from", metavar="GIT_REF", help="union a shard branch's takes/index.json and takes/send_log.jsonl "
                    "into this checkout (same take_id with different content = error); reports a 04_shots.json conflict")
    mo = actions.add_parser("motion", help="trajectory QC: measure a tracked prop's travel in a take (a measurement for the reviewer, not an acceptance)")
    mo.add_argument("--film", required=True, type=Path)
    mo.add_argument("--gid", required=True, metavar="GENERATION_ID")
    mo.add_argument("--clip", required=True, type=Path)
    mo.add_argument("--plot", type=Path, help="write the displacement curve as a PNG")
    rv = actions.add_parser("review", help="write dailies templates for new takes, or --ingest a filled review")
    rv.add_argument("--film", required=True, type=Path)
    rv.add_argument("--ingest", type=Path, help="filled review sheet (or bare TakeQc) JSON")
    rv.add_argument("--supplement", metavar="TAKE_ID",
                    help="write the relation-questions sheet for an already-reviewed take (interaction contract on)")
    rv.add_argument("--clips", type=Path, help="directory holding the take mp4s (enables autoqc warnings)")
    gn = actions.add_parser("generate", help="send payload + intent receipt for one generation (--dry-run: nothing is sent)")
    gn.add_argument("--film", required=True, type=Path)
    gn.add_argument("--gid", required=True, metavar="GENERATION_ID")
    gn.add_argument("--dry-run", action="store_true")
    gn.add_argument("--plan-out", type=Path, help="where the plan is (re)written (default <film>/media/plan)")
    gn.add_argument("--stills", type=Path, help="directory of approved start stills start_<gid>.png")
    gn.add_argument("--start-token", help="tok:<tail> of the start still uploaded to Flow (live only)")
    gn.add_argument("--end-token", help="tok:<tail> of the end still uploaded to Flow (live only; shots with end_frame)")
    gn.add_argument("--backlog", type=Path, help="file holding the OWNER_GO_LIVE line (default: the loop backlog)")
    gn.add_argument("--no-auto-resend", action="store_true",
                    help="do not resend once after a provider failure (P18-03; default: resend once)")
    gn.add_argument("--critic", action="store_true",
                    help="run blocking PreSendCritic check on this generation before submitting")
    gn.add_argument("--no-critic", action="store_true",
                    help="skip advisory PreSendCritic warnings on generate")
    mg = actions.add_parser("muse", help="browser-assisted Muse shot handoff; no automatic generation")
    mg.add_argument("verb", choices=["prepare", "dispatch", "ingest"])
    mg.add_argument("--film", required=True, type=Path)
    mg.add_argument("--gid")
    mg.add_argument("--condition-camera", action="store_true", help="render the declared camera plan as Muse prompt text")
    mg.add_argument("--request", type=Path, help="immutable request directory returned by prepare")
    mg.add_argument("--backlog", type=Path, help="OWNER_GO_LIVE file required by dispatch")
    mg.add_argument("--clip", type=Path, help="actual downloaded video for ingest")
    mg.add_argument("--response", type=Path, help="observed Muse response JSON for ingest")
    rc = actions.add_parser("reconcile", help="resolve one existing Flow send without submitting another job")
    rc.add_argument("--film", required=True, type=Path)
    rc.add_argument("--take-id", required=True)
    fi = actions.add_parser("finish", help="run/resume local finishing from a locked EDL; never accepts for the Owner")
    fi.add_argument("--film", required=True, type=Path)
    fi.add_argument("--dry-run", action="store_true")
    fi_p = fi.add_mutually_exclusive_group()
    fi_p.add_argument("--portrait", dest="portrait_override", action="store_true", help="include 9:16 portrait rendering & delivery")
    fi_p.add_argument("--no-portrait", dest="portrait_override", action="store_false", help="ship 16:9 master only (skip 9:16)")
    fi_p.set_defaults(portrait_override=None)
    fi.add_argument("--jobs", type=int, default=None, help="parallel chunk render workers")
    fi.add_argument("--hwaccel", action="store_true", default=None, help="use GPU h264_nvenc when available")
    st = actions.add_parser("stills", help="start stills: list their state, --register an image made elsewhere, --approve it")
    st.add_argument("--film", required=True, type=Path)
    st.add_argument("--register", metavar="GENERATION_ID|end:GENERATION_ID")
    st.add_argument("--image", type=Path, help="the PNG/JPEG to register for --register")
    st.add_argument("--source", default="", help='where the image came from, e.g. "ChatGPT GPM tab 2"')
    st.add_argument("--credits", type=float, default=0.0)
    st.add_argument("--approve", metavar="GENERATION_ID|end:GENERATION_ID")
    st.add_argument("--by", help="reviewer name for --approve or --bind-matching")
    st.add_argument("--bind-matching", action="store_true", help="copy approved stills onto unapproved shots with identical prompt_sha256")
    st.add_argument("--dry-run", action="store_true", help="preview --bind-matching without modifying 03_preprod.json")
    st.add_argument("--tighten", metavar="GENERATION_ID", help="crop the current start still away from the off-frame listener and register it (unapproved)")
    st.add_argument("--side", choices=("left", "right"), help="frame side of the off-frame listener for --tighten (default: from the shot)")
    st.add_argument("--scale", type=float, default=0.85, help="--tighten box size, 0.80-0.95 (default 0.85)")
    st.add_argument("--y", type=float, default=None, help="--tighten box top as a fraction of the height (default: centred)")
    rt = actions.add_parser("retake", help="retake/pickup policy over the take log; --pickup GID starts a new shot version")
    rt.add_argument("--film", required=True, type=Path)
    rt.add_argument("--pickup", metavar="GENERATION_ID")
    rt.add_argument("--reason")
    rt.add_argument("--edits", type=Path, help="JSON object of ShotDecl fields to change in the new version")
    ct = actions.add_parser("cut", help="check the EDL (05_edit.json) against the take log; --render writes the assembly (hard cuts, dissolves, J/L cuts)")
    ct.add_argument("--film", required=True, type=Path)
    ct.add_argument("--render", action="store_true", help="render with ffmpeg (default: check and print the timeline)")
    ct.add_argument("--out", type=Path, help="output mp4 (default <film>/media/cut/rough_cut.mp4)")
    ct.add_argument("--clips", type=Path, help="directory holding the take mp4s (default <film>/media/takes)")
    ct.add_argument("--accepted-only", action="store_true", help="a take nobody accepted blocks instead of warning")
    ct.add_argument("--color", action="store_true", help="apply the colour match and look of color/color.json (film.py grade)")
    ct.add_argument("--jobs", type=int, default=None, help="parallel chunk render workers")
    ct.add_argument("--hwaccel", action="store_true", default=None, help="use GPU h264_nvenc when available")
    gr = actions.add_parser("grade", help="colour matching: per-scene reference, per-shot gains, before/after deviation; --render writes the matched cut")
    gr.add_argument("--film", required=True, type=Path)
    gr.add_argument("--clips", type=Path, help="directory holding the take mp4s (default <film>/media/takes)")
    gr.add_argument("--render", action="store_true", help="also render the cut with the corrections and the look")
    gr.add_argument("--out", type=Path, help="matched cut (default <film>/media/cut/graded_cut.mp4)")
    gr.add_argument("--jobs", type=int, default=None, help="parallel chunk render workers")
    gr.add_argument("--hwaccel", action="store_true", default=None, help="use GPU h264_nvenc when available")
    tt = actions.add_parser("titles", help="credits card, dialogue cues, EN/VI sidecar SRTs, reframe check; --render writes the cut with them")
    tt.add_argument("--film", required=True, type=Path)
    tt.add_argument("--clips", type=Path, help="directory holding the take mp4s (default <film>/media/takes)")
    tt.add_argument("--langs", default="en,vi", help="sidecar languages (default en,vi)")
    tt.add_argument("--generators", default="", help="generator line of the AI credit, e.g. 'Google Flow Omni 1.1 Flash'")
    tt.add_argument("--generators-file", type=Path, help=GENERATORS_FILE_HELP)
    tt.add_argument("--render", action="store_true", help="also render the cut with credits, burned-in cues and reframes")
    tt.add_argument("--out", type=Path, help="titled cut (default <film>/media/cut/titled_cut.mp4)")
    tt.add_argument("--color", action="store_true", help="also apply the colour match of color/color.json")
    tt.add_argument("--clean-copy", action="store_true",
                    help="with --render: also render <out>.clean.mp4 with no burned cues (versions re-lays the cues for 9:16)")
    tt.add_argument("--jobs", type=int, default=None, help="parallel chunk render workers")
    tt.add_argument("--hwaccel", action="store_true", default=None, help="use GPU h264_nvenc when available")
    mq = actions.add_parser("mastercheck", help="technical QC of a rendered master (black/freeze/duplicate frames, format, loudness, clipping, sync, colour, faststart) -> qc/master_qc.json")
    mq.add_argument("--film", required=True, type=Path)
    dc = actions.add_parser("dialoguecheck", help="advisory STT check that the actors said the scripted lines (Vosk + offline faster-whisper, en only) -> qc/dialogue_stt.json")
    dc.add_argument("--film", required=True, type=Path)
    dc.add_argument("--engine", choices=["auto", "vosk", "faster-whisper"], default=None,
                    help="STT engine mode (default: auto = Vosk fast pass + offline faster-whisper verification)")
    mq.add_argument("--video", type=Path, help="the master (default <film>/media/cut/mixed.mp4)")
    mq.add_argument("--cut-report", type=Path, help="the .cut.json holding the planned clock (default: next to the video, else media/cut/rough_cut.cut.json)")
    vs = actions.add_parser("versions", help="thumbnail candidates, metadata draft with AI disclosure, and opt-in 9:16 version -> versions/ (nothing is published)")
    vs.add_argument("--film", required=True, type=Path)
    vs.add_argument("--video", type=Path, help="the 16:9 master (default <film>/media/cut/mixed.mp4)")
    vs.add_argument("--cut-report", type=Path, help="the .cut.json holding the planned clock (default: next to the video, else media/cut/rough_cut.cut.json)")
    vs.add_argument("--portrait-source", type=Path, help="clean cut (no burned-in cues) with the master's clock and sound, cropped instead of the master")
    vs.add_argument("--generators", default="", help="generator line of the AI disclosure, e.g. 'Google Flow Omni 1.1 Flash'")
    vs.add_argument("--generators-file", type=Path, help=GENERATORS_FILE_HELP)
    vs_p = vs.add_mutually_exclusive_group()
    vs_p.add_argument("--portrait", dest="portrait_override", action="store_true", help="render 9:16 portrait version")
    vs_p.add_argument("--no-portrait", dest="portrait_override", action="store_false", help="skip 9:16 portrait version (16:9 only)")
    vs_p.set_defaults(portrait_override=None)
    vs.add_argument("--jobs", type=int, default=None, help="parallel chunk render workers")
    vs.add_argument("--hwaccel", action="store_true", default=None, help="use GPU h264_nvenc when available")
    lg = actions.add_parser("ledger", help="learnings ledger of a film (ledger.json): observation until a second film shows it again")
    lg.add_argument("--film", required=True, type=Path)
    lg.add_argument("--add", metavar="TEXT", help="record a learning (needs --ref)")
    lg.add_argument("--area", default="", help="stage or category the learning is about")
    lg.add_argument("--ref", help="where the evidence can be checked: a file, commit or take id")
    lg.add_argument("--replicate", metavar="LEARNING_ID", help="add evidence from another film (needs --from-film and --ref)")
    lg.add_argument("--from-film", help="film_id of the film that shows the learning again")
    la = actions.add_parser("ledger-adjust", help="audited money adjustments & scene balance checkpoints (takes/adjustments.json)")
    la.add_argument("--film", required=True, type=Path)
    la.add_argument("--add-adjustment", action="store_true", help="record a delta adjustment (needs --delta, --reason, --evidence, --by)")
    la.add_argument("--delta", type=float)
    la.add_argument("--unit", default="credits")
    la.add_argument("--reason", default="")
    la.add_argument("--evidence", default="")
    la.add_argument("--by", default="")
    la.add_argument("--checkpoint-scene", metavar="SCENE_ID", help="record Flow balance checkpoint at scene start/end")
    la.add_argument("--boundary", choices=["start", "end"], default="end")
    la.add_argument("--account", default="")
    la.add_argument("--observed-balance", type=float)
    la.add_argument("--note", default="")
    dv = actions.add_parser("deliver", help="delivery archive: marked masters (AI disclosure, optional C2PA), sidecars, thumbnails, metadata, QC, rights, package JSON, MANIFEST with hashes -> delivery/")
    dv.add_argument("--film", required=True, type=Path)
    dv.add_argument("--video", type=Path, help="the 16:9 master (default <film>/media/cut/mixed.mp4)")
    dv.add_argument("--cut-report", type=Path, help="the .cut.json of the master (default: next to the video, else media/cut/rough_cut.cut.json)")
    dv.add_argument("--generators", default="", help="generator line of the disclosure, e.g. 'Google Flow Omni 1.1 Flash' (';' between several)")
    dv.add_argument("--generators-file", type=Path, help=GENERATORS_FILE_HELP)
    dv.add_argument("--c2pa-cert", type=Path, help="PEM certificate chain for C2PA signing (with --c2pa-key)")
    dv.add_argument("--c2pa-key", type=Path, help="PEM private key for C2PA signing")
    dv.add_argument("--accept", metavar="NAME", help="record the Owner's acceptance of the current delivery (gates 1-5 must pass); builds nothing")
    dv_p = dv.add_mutually_exclusive_group()
    dv_p.add_argument("--portrait", dest="portrait_override", action="store_true", help="require & ship 9:16 version")
    dv_p.add_argument("--no-portrait", dest="portrait_override", action="store_false", help="ship 16:9 master only")
    dv_p.set_defaults(portrait_override=None)
    lk = actions.add_parser("lock", help="picture lock: status and dirty post/delivery items; --lock freezes the cut")
    lk.add_argument("--film", required=True, type=Path)
    lk.add_argument("--lock", action="store_true", help="freeze the cut (every take accepted, no BLOCK at a cut)")
    lk.add_argument("--by", help="who locks the picture (required with --lock)")
    lk.add_argument("--reason", default="")
    lk.add_argument("--clips", type=Path, help="directory holding the take mp4s (default <film>/media/takes)")
    mx = actions.add_parser("mix", help="audio stems (dialogue, ambience, sfx, music), ducked mix, -14 LUFS / -1 dBTP master of a rendered cut")
    mx.add_argument("--film", required=True, type=Path)
    mx.add_argument("--cut", type=Path, help="rendered cut mp4 with its .cut.json (default <film>/media/cut/rough_cut.mp4)")
    mx.add_argument("--out", type=Path, help="mixed mp4 (default <film>/media/cut/mixed.mp4)")
    mx.add_argument("--stems", type=Path, help="stem directory (default <film>/audio/stems)")
    mx.add_argument("--engine", type=Path, help="delegate the final mix/master to the AutoEdit v2 post engine in this "
                    "directory (default: env AFP_POST_ENGINE_DIR; unset = AFP's own mix)")
    sn = actions.add_parser("sounds", help="rights check of the sound assets the mix uses + music cue sheet; --record registers an asset")
    sn.add_argument("--film", required=True, type=Path)
    sn.add_argument("--record", metavar="ASSET", help="path under the film, e.g. audio/music/theme.wav (hash is taken from the file)")
    sn.add_argument("--kind", choices=["music", "sfx"])
    sn.add_argument("--license", dest="license_id")
    sn.add_argument("--source-url", default="")
    sn.add_argument("--status", default="pending", choices=["cleared", "pending", "restricted", "unknown"])
    sn.add_argument("--attribution", default="")
    sn.add_argument("--note", default="")
    sn.add_argument("--usage", action="append", default=[], metavar="START:END", help="usage range in seconds, END may be empty")
    fl = actions.add_parser("foley", help="synthesize offline-cleared foley/sfx WAVs from assets/sfx_catalog.json and register sound_rights")
    fl.add_argument("--film", required=True, type=Path)
    fl.add_argument("--ids", default="", help="comma-separated catalog ids to synthesize (default: match 04_shots.sfx)")
    fl.add_argument("--all", action="store_true", help="synthesize every entry in assets/sfx_catalog.json")
    fl.add_argument("--list", action="store_true", help="list available catalog ids without writing files")
    tr = actions.add_parser("triage", help="advisory pre-dailies scanner (edge intrusion, corner mark, R44F stability, speech trim hint)")
    tr.add_argument("--film", required=True, type=Path)
    tr.add_argument("--take-id", required=True)
    tr.add_argument("--clips", type=Path, help="directory holding take clips (default <film>/media/takes)")
    ap = actions.add_parser("agentic-plan", help="compute DAG waves, pre-send critic report, incremental scene conform status, and CP1-CP3 checkpoints")
    ap.add_argument("--film", required=True, type=Path)
    ap.add_argument("--plan-dir", type=Path, help="plan output directory holding compiled prompts (default <film>/media/plan)")
    ap.add_argument("--json-out", type=Path, help="optional path OUTSIDE <film> to write JSON report")
    ap.add_argument("--lookahead", type=int, default=0, help="optimistic lookahead hops over clean GENERATED takes into speculative_frontier")
    sa = actions.add_parser("setup-anchors", help="suggest or apply independent start-still anchors to shorten deep sequential DAG chains")
    sa.add_argument("--film", required=True, type=Path)
    sa.add_argument("--max-depth", type=int, default=4, help="maximum sequential chain depth before breaking cleanly (default 4)")
    sa.add_argument("--apply", action="store_true", help="write independent_still=true into 04_shots.json")
    rui = actions.add_parser("review-ui", help="generate a local HTML batch dailies reviewer page without changing stage files")
    rui.add_argument("--film", required=True, type=Path)
    rui.add_argument("--out", type=Path, help="output directory (default <film>/media/review_ui)")
    rui.add_argument("--scene", default=None, help="optional scene_id filter")
    rui.add_argument("--triage", action="store_true", help="run advisory dailies triage across clips on disk")
    rui.add_argument("--clips", type=Path, help="directory holding take clips (default <film>/media/takes)")
    dc = actions.add_parser("doctor", help="read-only runtime environment, FFmpeg filter, font, packaged resource and Flow check")
    dc.add_argument("--film", type=Path, help="optional film directory to check free disk space on")
    dc.add_argument("--probe-flow", action="store_true", help="also probe active CDP endpoint for a Flow tab")
    dc.add_argument("--operation", choices=["render", "send"], default="render", help="disk reserve profile to check")
    ls = actions.add_parser("lease", help="inspect or manage the machine-wide Flow account lease pool "
                                          "(<state dir: $AFP_STATE_DIR or ~/.afp>/lease_pool.sqlite3, or --db); "
                                          "settle --film F --take TID releases an uncertain lease once its receipt is reconciled; "
                                          "unquarantine --account A --by human:ID|agent:ID --reason TEXT returns a quarantined "
                                          "account to ACTIVE (only with the production halt cleared)")
    ls.add_argument("verb", choices=["status", "register", "quarantine", "release", "settle", "unquarantine"])
    ls.add_argument("--by", default="", help="unquarantine: who restores the account: human:<id> or agent:<id>")
    ls.add_argument("--film", type=Path, help="film package (release: lease key film_id; settle: where the receipt is)")
    ls.add_argument("--db", type=Path, help="lease pool database (default: the machine-wide pool in the state dir)")
    ls.add_argument("--account")
    ls.add_argument("--credits", type=float)
    ls.add_argument("--cdp-endpoint", help="register: the Flow profile (CDP endpoint) leases on this account must use")
    ls.add_argument("--project", help="register: the Flow project id leases on this account must use")
    ls.add_argument("--reason", default="")
    ls.add_argument("--gid")
    ls.add_argument("--key", help="release: the exact lease key (instead of --gid/--film/--shot-version)")
    ls.add_argument("--take", help="settle: the take id whose receipt names the lease")
    ls.add_argument("--lease-token", help="release: the holder's lease token (required)")
    ls.add_argument("--spent", type=float)
    ls.add_argument("--shot-version", type=int, default=1)
    ls.add_argument("--release-leases", action="store_true")
    ac = actions.add_parser("accounts", help="the S1 broker's accounts by id/label only (state, film, children in flight "
                                             "n/slots, quota or probe age, epoch, held reason): list | register | "
                                             "set-state --state FREE|QUARANTINED|NEEDS_LOGIN|HALTED --by --reason | "
                                             "probe --weekly-remaining-pct P. Never lists browser profiles or cookies")
    ac.add_argument("verb", choices=["list", "register", "set-state", "probe"])
    ac.add_argument("--db", type=Path, help="broker database (default: the machine-wide one in the state dir)")
    ac.add_argument("--account")
    ac.add_argument("--provider", choices=["flow", "muse"], help="register: the account's provider")
    ac.add_argument("--label", help="register: a display label")
    ac.add_argument("--credits", type=float, help="register: constant quota remaining (in --quota-unit)")
    ac.add_argument("--quota-mode", choices=["constant", "probed"], help="register: where the quota comes from")
    ac.add_argument("--quota-unit", choices=["credits", "VND", "USD", "muse_requests"])
    ac.add_argument("--daily-quota", type=float, help="register: a per-day quota on this account (constant mode)")
    ac.add_argument("--daily-video-cap", type=float,
                    help="register: video generations per day on this account (default: none; an account is out "
                         "only when the provider reports quota-out, which parks it with a 2 h+ backoff)")
    ac.add_argument("--probe-max-age-s", type=float, help="register: a probe older than this is refused")
    ac.add_argument("--reserve-pct", type=float, help="register: a probe below this weekly %% is refused")
    ac.add_argument("--slots", action="append", default=[], metavar="KIND=N",
                    help="register: slots per job kind, e.g. video=6 (repeatable)")
    ac.add_argument("--cdp-endpoint", help="register: the Flow profile's CDP endpoint (stored, never printed)")
    ac.add_argument("--project", help="register: the Flow project id leases on this account must use")
    ac.add_argument("--state", help="set-state: FREE, QUARANTINED, NEEDS_LOGIN or HALTED")
    ac.add_argument("--by", default="", help="set-state: human:<id> or agent:<id>")
    ac.add_argument("--reason", default="")
    ac.add_argument("--weekly-remaining-pct", type=float, help="probe: the weekly quota left, in percent")
    ac.add_argument("--bonus-remaining-pct", type=float, help="probe: the bonus tokens left, in percent (optional)")
    bk = actions.add_parser(
        "broker", formatter_class=argparse.RawDescriptionHelpFormatter,
        help="the broker's public lane API (agentic/broker_api.py), JSON out; exit 0 ok, 1 refused (NOT_SENT_PROVEN, "
             "ALREADY_SUBMITTING: possibly sent, no lease, halt, epoch, cap), 2 usage, 3 not found / token mismatch: "
             "acquire | check | mark | release | settle | halt | login-check | login-result | claim | probe | "
             "import-legacy | import-resolve | status | allocator-claim | allocator-release | settle-not-sent",
        description="Lanes give the lease token on stdin (--token-stdin, one JSON line {\"lease_token\": \"...\"}), "
                    "never on the command line; --token is for tests only. The token is printed once, by the acquire "
                    "that created the lease, and never again.\n\n"
                    "check: every --child goes PREPARING -> SUBMITTING in one transaction, or none.\n"
                    "  exit 0: press Enter.\n"
                    "  exit 1, code NOT_SENT_PROVEN: the only proven pre-submit refusal; do not press Enter (the "
                    "children are closed NOT_SENT).\n"
                    "  exit 1, code ALREADY_SUBMITTING: a check already passed (a lost reply): possibly sent; never press "
                    "Enter again, treat the children as AMBIGUOUS and reconcile. Any other refusal is possibly sent too.\n"
                    "mark --state NOT_SENT --reason ENTER_NOT_ISSUED --incarnation ID --epoch N: only the live holder's "
                    "same incarnation closes a SUBMITTING child NOT_SENT; otherwise refused and held AMBIGUOUS.\n"
                    "settle-not-sent --child KEY --evidence TEXT [--lease-key L]: a child still PREPARING becomes "
                    "terminal NOT_SENT and fenced in one transaction (a later check or acquire of it is refused); a "
                    "SUBMITTING child is refused (possibly sent).\n"
                    "status --json: read-only (live, owner, db path, stop signals, pending markers).\n"
                    "allocator-claim: write the afp-broker allocator claim (idempotent); admission and check refuse "
                    "ALLOCATOR_UNKNOWN without it.\n"
                    "allocator-release: remove the claim; refused (OWNER_BUSY) while a lease is live or a child "
                    "unresolved.")
    bk.add_argument("verb", choices=["acquire", "check", "mark", "release", "settle", "halt", "login-check",
                                     "login-result", "claim", "probe", "import-legacy", "import-resolve", "status",
                                     "allocator-claim", "allocator-release", "settle-not-sent"])
    bk.add_argument("--db", type=Path, help="broker database (default: the machine-wide one in the state dir)")
    bk.add_argument("--account", default="", help="acquire/halt: the account id")
    bk.add_argument("--provider", default="", help="acquire/halt: the provider (muse, flow, ...)")
    bk.add_argument("--lease-key", default="")
    bk.add_argument("--token", default="", help="tests only: the lease token acquire returned (lanes: --token-stdin)")
    bk.add_argument("--token-stdin", action="store_true",
                    help='check/mark/release/settle/settle-not-sent/login-check: read the lease token from stdin, one '
                         'JSON line {"lease_token": "..."}; lanes must use this')
    bk.add_argument("--evidence", default="", help="settle-not-sent: why the child is known unsent (audited)")
    bk.add_argument("--child", action="append", default=[], metavar="KEY=AMOUNT@SHOT_KEY",
                    help="acquire: one child of the batch, its take id = KEY (repeatable); check: every child of the "
                         "atomic batch check (repeatable); mark/settle: the child key")
    bk.add_argument("--incarnation", default="", help="check/mark: this lane process's incarnation id (the check binds "
                                                       "it; only it may report ENTER_NOT_ISSUED)")
    bk.add_argument("--json", action="store_true", help="status: JSON output (always JSON)")
    bk.add_argument("--unit", default="", help="acquire: credits, VND, USD or muse_requests")
    bk.add_argument("--job-kind", default="video", choices=["video", "stills"])
    bk.add_argument("--film", type=Path, help="acquire: the film package (its budget and scope; required)")
    bk.add_argument("--films-dir", type=Path, help="import-legacy/import-resolve: a directory of film packages")
    bk.add_argument("--key", default="", help="import-resolve: the unreadable receipt's key (import-legacy lists it)")
    bk.add_argument("--by", default="", help="import-resolve: human:<id> or agent:<id>; allocator-claim/release: who")
    bk.add_argument("--amount", type=float, help="import-resolve: what the receipt charged (omit: nothing)")
    bk.add_argument("--day", default="", help="import-resolve: the day it was charged, YYYY-MM-DD")
    bk.add_argument("--cause", default="", help="login-check: AUTH_EXPIRED (the only cause that allows a re-login)")
    bk.add_argument("--claimant", default="", help="login-check/claim: the lane's profile-claim id")
    bk.add_argument("--result", default="", help="login-result: ok or failed")
    bk.add_argument("--weekly-remaining-pct", type=float, help="probe: the weekly quota left, in percent")
    bk.add_argument("--bonus-remaining-pct", type=float, help="probe: the bonus tokens left, in percent (optional)")
    bk.add_argument("--holder", default="")
    bk.add_argument("--epoch", type=int)
    bk.add_argument("--state", default="", help="mark: SUBMITTING, AMBIGUOUS, PASSED, PROVIDER_FAILED, "
                                               "REJECTED_POLICY, NOT_SUBMITTED or NOT_SENT")
    bk.add_argument("--spent", type=float, default=0.0)
    bk.add_argument("--reason", default="")
    bk.add_argument("--kind", default="ACCOUNT_WARNING",
                    help="halt: CAPTCHA, VERIFICATION, UNUSUAL_ACTIVITY or ACCOUNT_WARNING")
    ln = actions.add_parser(
        "lane", formatter_class=argparse.RawDescriptionHelpFormatter,
        help="S2-lite Muse lane jobs, run synchronously (agentic/lane_jobs.py, lane_intake.py), JSON out; exit 0 ok, 1 "
             "needs attention (an AMBIGUOUS child, an alarm), 2 usage, 3 refused/error: prepare | intake | status",
        description="prepare --spec FILE: freeze a batch (job row, frozen inputs under <film>/takes/jobs/<job_dir>/, the "
                    "Muse job dir created exclusively, batch_request.json per contract section 5; no token, no broker "
                    "call, nothing is sent). The spec is a JSON object: film_root, muse_film, wave_id, kind (video), "
                    "account_id, lease_key, epoch, muse_tag, quality, slots[{slot_id, child_key, shot_id, shot_version, "
                    "take_index, input_digest, prompt_text, request_id?, depends_on?, rebind_of?, inputs?[{role, path}]}].\n"
                    "intake --job KEY_OR_DIR [--lane-exit-code N]: read the lane's job dir (section 8) and decide each "
                    "child (section 10): RESULT only with exact evidence, NOT_SENT only when the broker committed it, "
                    "everything else AMBIGUOUS (held). Copies accepted clips into the film package, quarantines integrity "
                    "failures (never deletes), updates the film ledger attempts, writes event rows in the same "
                    "transaction as each state change. Idempotent.\n"
                    "status --job KEY_OR_DIR: the job, its children and events.\n"
                    "onboard --muse-film DIR [--cap N|unlimited] [--film-id ID] [--root DIR]: create or refresh the "
                    "lane-only film package of an existing Muse project (film.json with a muse_requests cap, "
                    "04_shots.json {\"generations\": []}); idempotent, never rewrites a non-empty 04_shots.json.\n"
                    "bootstrap --muse-film DIR --from-spec TEMPLATE [--spec-out FILE] [--cap ..] [--dry-run]: onboard, "
                    "`lane-design plan`, bind each shot's first-need design still in assets/keyframes/keyframes_index.json "
                    "(missing shots only, never overwrites), `muse compile` with preprod_report finish_args, check every "
                    "first frame is its design target, write the autopilot spec; idempotent, stops at the first failing "
                    "step (summary JSON {ok, step, code}).\n"
                    "record-attempt (JSON payload on stdin, no token): the lane's one locked check-and-record of a whole "
                    "batch in the film ledger before Enter (contract section 5), all slots or none; refuses with "
                    "FILM_LEDGER_UNREADABLE, BLOCKED_BY_FILM_LEDGER, TAKE_IDENTITY_EXISTS or REBIND_REFUSED (exit 3).\n"
                    "run --plan FILE: every free account pulls the next ready wave (spec -> acquire -> prepare -> "
                    "producer -> intake); a refused wave is re-queued for another account, never dropped. Exit 0 all "
                    "done, 1 incomplete, 2 bad plan, 4 halted.\n"
                    "autopilot --spec FILE: drive one film to PASS in bounded rounds of `run` (stills, then video, "
                    "routing defects, reconciling held takes); exit 0 DONE, 1 stopped, 2 usage, 3 already running. "
                    "--pause [--why TEXT] requests STOP_PAUSED at the next idle, custody-clear boundary (exit 0 JSON); "
                    "NOT_RUNNING writes nothing. Normal restart resumes; stale pause requests older than its start "
                    "are cleared and logged. "
                    "autopilot --spec FILE --requeue ID[,ID]: put stills/shots of a stopped run back to PENDING after an "
                    "upstream fix (exit 3 while running, with a round in flight or for a held slot). "
                    "autopilot --spec FILE --approve ID=PATH [--approve ...] --why TEXT: agent review PASS of flagged "
                    "stills (lane-design promote) / takes (promote-take --allow-qc-reject), signed in approvals.jsonl.")
    ln.add_argument("verb", choices=["prepare", "intake", "status", "record-attempt", "onboard", "bootstrap", "run",
                                     "autopilot", "accounts"])
    ln.add_argument("rest", nargs="*",
                    help="accounts onboard <account_id ...>: login check with stored cookies (no password, no mail code), "
                         "Muse onboarding, usage probe, then ACTIVE in the lease pool")
    ln.add_argument("--all-new", action="store_true",
                    help="accounts onboard: every Muse Studio account not in the lease pool, never probed or NEEDS_LOGIN")
    ln.add_argument("--muse-film", type=Path, help="onboard/bootstrap: the Muse project directory")
    ln.add_argument("--cap", help="onboard/bootstrap: the film's muse_requests cap (a number or 'unlimited'; required on create)")
    ln.add_argument("--film-id", help="onboard/bootstrap: film id (default: the bible's film_id, else the Muse dir name)")
    ln.add_argument("--root", type=Path, default=DEFAULT_FILMS_DIR, help="onboard/bootstrap: directory holding film packages")
    ln.add_argument("--title", help="onboard/bootstrap: film title on create (default: the bible's project_title)")
    ln.add_argument("--from-spec", type=Path, help="bootstrap: template autopilot spec (accounts, muse_tag, python and the "
                    "runtime keys are copied; stills / video / needs are derived; film_root / muse_film are this film's)")
    ln.add_argument("--spec-out", type=Path, help="bootstrap: where the autopilot spec is written "
                    "(default <film_root>/_autopilot/spec_bootstrap.json)")
    ln.add_argument("--spec", type=Path, help="prepare/autopilot: the batch / autopilot spec (JSON)")
    ln.add_argument("--requeue", default="", help="autopilot: comma-separated still / shot ids to put back to PENDING "
                    "(stills re-key from attempts 0; a PASS shot is re-made; refused while the autopilot runs)")
    ln.add_argument("--requeue-reason", default="", help="autopilot --requeue: reason recorded on each item")
    ln.add_argument("--reset-breaker", action="store_true",
                    help="autopilot: close the outage breakers of a stopped run (the state is backed up first; refused "
                         "while the autopilot runs or with a round in flight)")
    ln.add_argument("--approve", action="append", default=[], help="autopilot: ID=PATH of a flagged still (take png) "
                    "or shot (clip) the agent review passed; repeatable; refused while the autopilot runs")
    ln.add_argument("--reject", action="append", default=[], help="autopilot: comma-separated flagged still / shot ids "
                    "to reject after review; repeatable; needs --why")
    ln.add_argument("--pause", action="store_true", help="autopilot: request a safe pause without killing the process; "
                    "NOT_RUNNING writes nothing; restart clears and logs requests older than its start")
    ln.add_argument("--why", default="", help="autopilot --approve / --reject: review evidence (required); --pause: optional reason")
    ln.add_argument("--plan", type=Path, help="run: the wave plan (JSON): accounts pull waves from one shared queue")
    ln.add_argument("--job", default="", help="intake/status: the job_key or the 12-hex job_dir")
    ln.add_argument("--jobs-db", type=Path, help="job database (default: <state dir>/studio_jobs.sqlite3)")
    ln.add_argument("--broker-db", type=Path, help="intake: broker database (default: the machine-wide one)")
    ln.add_argument("--lane-exit-code", type=int, help="intake: the pool_runner exit code (4 sets the AFP halt; 8 = Muse quota-out, "
                         "parks that account with a 2 h+ backoff)")
    ln.add_argument("--no-broker-settle", action="store_true",
                    help="intake: do not settle RESULT / FAILED_TERMINAL children in the broker afterwards")
    ln.add_argument("--no-settle-not-sent", action="store_true",
                    help="intake: never call settle_not_sent (a child with no evidence stays AMBIGUOUS)")
    ln.add_argument("--qc-scope", choices=["full", "wave"], default="full",
                    help="intake: 'full' (default) = the project-wide qc-audit; 'wave' (WP-S1) = audit only this job's "
                         "shots (Muse qc-audit --shots) with a timeout sized to them, no sibling cover; the lane run "
                         "then owes one full audit at its end")
    ln.add_argument("--no-muse-steps", action="store_true",
                    help="intake: do not run qc-audit / the UI projection (they stay PENDING and block 'ok' until a "
                         "later intake runs them)")
    ln.add_argument("--defer-muse-steps", action="store_true",
                    help="intake: everything as usual (halt publication, broker settle, kf_check) except qc-audit / "
                         "the UI projection; a job that still owes them reports post.qc DEFERRED (RUNNER_ASYNC) and "
                         "the lane runner (qc_async) runs the plain intake for them off the account path")
    ln.add_argument("--reconcile-prepared", action="store_true",
                    help="intake: audited release of a job sent before the lane consulted the broker (D2): registers "
                         "the exact RESULTs whose broker child is still PREPARING and settles them RECONCILE_RESULT; "
                         "refuses (job stays held) unless EVERY child is an exact RESULT with a PENDING_SEND attempt")
    ln.add_argument("--reconcile-late-result", action="store_true",
                    help="intake: audited release of a job held LANE_CUSTODY_AMBIGUOUS after the lane gave up waiting "
                         "(SUBMITTED_NO_RESULT) once Muse 'pool_runner recover-result' fetched the result zip: registers "
                         "the exact RESULTs and settles them RECONCILE_LATE_RESULT (a child whose own failed receipt has no "
                         "clip settles at 0 as RECONCILE_LATE_FAILED); refuses (job stays held) unless EVERY child "
                         "is one of the two")
    ln.add_argument("--reconcile-request-held", action="store_true",
                    help="intake: audited release of a job the old D26 bug held REQUEST_MODIFIED_OR_MISSING although "
                         "the lane finished (D29), or RECEIPT_IDENTITY_MISMATCH:slot_id because a verified-clip receipt "
                         "had no slot_id (D29d; attributed by request_id + batch_id + shot_id), or RECEIPT_STATUS_UNKNOWN "
                         "for a success status the intake did not know (D29e; siblings already FAILED_TERMINAL / "
                         "RECEIPT_EXPLICIT_FAILURE stay as they are): only when EVERY child is "
                         "held for one of those reasons and the request now "
                         "passes its sha256 / batch / slot checks; registers the exact RESULTs and settles them "
                         "RECONCILE_REQUEST_HELD (a receipt-proven failure settles at 0 as RECONCILE_REQUEST_HELD_FAILED); "
                         "exclusive with the other reconcile flags; refuses (job stays held) unless EVERY child is one "
                         "of the two (D29b: an exact RESULT whose shot was re-designed or removed after the send is "
                         "never registered; it settles as spent, RECONCILE_INELIGIBLE_SPENT; the same holds for "
                         "--reconcile-late-result)")
    ln.add_argument("--reconcile-no-result", action="store_true",
                    help="intake: audited close for a send that never returned a result (D29c): only when EVERY child "
                         "is held LANE_CUSTODY_AMBIGUOUS, the lane has no RESULT / clip / result zip, Muse's "
                         "recover-result --discover left a conclusive NO_RESULT record (no_result_check.json) and that "
                         "check ran >= 2 h after "
                         "the prompt_send; every child becomes FAILED_TERMINAL / NO_RESULT_ABANDONED, the broker settles "
                         "the normal per-child spend as RECONCILE_NO_RESULT and the lease is RELEASED; a result that "
                         "arrives afterwards is never auto-registered (it needs a new job); exclusive with the other "
                         "reconcile flags")
    ln.add_argument("--reconcile-stale", action="store_true",
                    help="intake: operator's audited close for a job whose broker lease has been held >= 48 h (needs "
                         "--operator): only when EVERY child is held LANE_CUSTODY_AMBIGUOUS or LANE_RESULT_MISSING, "
                         "nothing was delivered, the batch lock is free (the close holds it) and Muse's recover-result "
                         "--stale-check record (stale_check.json, <= 2 h old) is a complete, clean Activity read that "
                         "reached back past the send and shows no task made since it; writes stale_close_audit.json "
                         "first, settles the spend as RECONCILE_STALE and releases the lease; exclusive with the other "
                         "reconcile flags; the live close is disabled until its review has no High finding")
    ln.add_argument("--reconcile-not-delivered", action="store_true",
                    help="intake: close a held job whose batch provably never reached Muse: only when EVERY child is "
                         "held LANE_CUSTODY_AMBIGUOUS and has evidence (a) a VM receipt saying the handoff input is "
                         "missing, or (b) a dispatch receipt with user_attachment_card false, no result card ever found "
                         "and a send >= 2 h old, or (d) the same with the card false or missing plus a fresh "
                         "recover-result --stale-check showing the relay message absent from the account's thread and "
                         "every Activity task since the send belonging to other batches; "
                         "children become NOT_SENT, the film-ledger attempts RESOLVED/NOT_SENT "
                         "(fenced), the broker children settle at 0 as RECONCILE_NOT_DELIVERED; prints the evidence per "
                         "child; a job held entirely SLOT_INELIGIBLE_DESIGN_CHANGED is closed instead as superseded "
                         "(each an exact RESULT: INELIGIBLE_SPENT, paid, files kept, never registered); exclusive with "
                         "the other reconcile flags")
    ln.add_argument("--vm-receipt-only", action="store_true",
                    help="intake --reconcile-not-delivered: take evidence (a) only (what the autopilot runs by itself)")
    ln.add_argument("--declare-lost", action="store_true",
                    help="intake: close a held job whose account was removed (absent from Muse accounts.json AND the "
                         "lease pool) and whose batch dir holds nothing of a render: children become FAILED_TERMINAL / "
                         "DECLARED_LOST, the film-ledger attempts RESOLVED/LOST (not a paid render), the broker children "
                         "settle at 0 as RECONCILE_DECLARED_LOST; needs --reason; exclusive with the reconcile flags")
    ln.add_argument("--reason", default="", help="intake --declare-lost: why (recorded; never an e-mail address)")
    ln.add_argument("--operator", default="", help="intake --reconcile-stale: who closes (id, never an e-mail address)")
    ln.add_argument("--dry-run", action="store_true",
                    help="intake --reconcile-stale / --reconcile-not-delivered / --declare-lost: run the gates and "
                    "decisions on a copy of the jobs DB, change nothing; "
                    "bootstrap: print the plan and the keyframes_index entries it would write, run and write nothing")
    ht =actions.add_parser("halt", help="machine-wide production halt (any Flow account warning stops ALL sending): "
                                          "status | set --reason | clear --by human:ID|agent:ID --reason [--include-pending]")
    ht.add_argument("verb", choices=["status", "set", "clear"])
    ht.add_argument("--reason", default="")
    ht.add_argument("--by", default="", help="who clears the halt: human:<id> or agent:<id>")
    ht.add_argument("--include-pending", action="store_true",
                    help="clear: first publish every halt_pending/ marker into the halt history, remove exactly "
                         "those, then clear (without it, clear refuses while any exists)")
    sc = actions.add_parser("scene-conform", help="inspect or incrementally conform completed scenes cleanly")
    sc.add_argument("--film", required=True, type=Path)
    sc.add_argument("--render", action="store_true", help="render READY_TO_CONFORM scenes to media/scenes/<scene>.mkv")
    sc.add_argument("--scenes", nargs="*", help="optional subset of scene IDs")
    sc.add_argument("--jobs", type=int, default=None, help="parallel chunk render workers")
    sc.add_argument("--hwaccel", action="store_true", default=None, help="use GPU h264_nvenc when available")
    qcp = actions.add_parser("qc", help="validate a take QC record (JSON object or list) and print each verdict")
    qcp.add_argument("--record", required=True, type=Path)
    rh = actions.add_parser("rehearse", help="offline dress rehearsal: run the whole chain on a COPY of the package with a mock "
                                             "video runner (no provider, no credits); the result is stamped REHEARSAL and never releasable")
    rh.add_argument("--film", required=True, type=Path, help="the package to copy (it is not modified)")
    rh.add_argument("--out", required=True, type=Path, help="new empty directory for the rehearsal copy (media stays inside it)")
    rh.add_argument("--keep-going", action="store_true", help="continue after a failed step instead of stopping")
    rp = actions.add_parser("reviewpack", help="write one self-contained HTML page the Owner can decide from (gates, storyboard, "
                                               "budget, risks, rights, takes awaiting review); changes nothing in the package")
    rp.add_argument("--film", required=True, type=Path)
    rp.add_argument("--out", type=Path, help="page to write (default <film>/media/review/index.html)")
    ed = actions.add_parser("edit", help="--init drafts 05_edit.json from the shot list and the latest ACCEPTED takes plus a title card with the AI line (a draft for a human to edit)")
    ed.add_argument("--film", required=True, type=Path)
    ed.add_argument("--init", action="store_true", required=True, help="write the draft (refused when 05_edit.json already has events)")
    gs = actions.add_parser("generators", help="--init drafts generators.json (video tool from the take log, image tool from the registered stills) for review")
    gs.add_argument("--film", required=True, type=Path)
    gs.add_argument("--init", action="store_true", required=True, help="write the draft (refused when generators.json already has entries)")
    narr = actions.add_parser("narration", help="narration profile over an E2E project (import, status, or delegate)")
    narr.add_argument("verb", choices=["import", "status", "prepare", "resume", "finish"])
    narr.add_argument("--project", type=Path, help="E2E project directory (import)")
    narr.add_argument("--out", type=Path, help="package directory to write (import)")
    narr.add_argument("--film-id")
    narr.add_argument("--title")
    narr.add_argument("--language", default="en")
    narr.add_argument("--refresh", action="store_true", help="rewrite story + shots of an existing package")
    narr.add_argument("--film", type=Path, help="narration package (status)")
    narr.add_argument("--db", type=Path)
    narr.add_argument("--project-id", help="exact Flow project ID")
    fq = actions.add_parser("flow-queue", help="deterministic staggered dual-lane batch queue runner for Google Flow (Ultra 25k)")
    fq.add_argument("--spec", required=True, type=Path, help="Path to JSON batch queue specification")
    fq.add_argument("--dry-run", action="store_true", help="Validate & route items without sending")
    fq.add_argument("--owner-approved-spend", action="store_true", help="Explicit Owner approval for >0 Flow credit spend")
    fq.add_argument("--max-inflight", type=int, default=6)
    fq.add_argument("--min-spacing-s", type=float, default=5.0)
    fq.add_argument("--reload-every", type=int, default=60)
    fq.add_argument("--retry-backoff-s", type=float, default=None)
    fq.add_argument("--endpoint", default="", help="Override Flow CDP endpoint")
    fq.add_argument("--reconcile-mode", choices=("", "shared_wave", "per_job"), default="")
    args, rest = parser.parse_known_args(argv)
    if args.action != "narration" and rest:
        parser.error(f"unrecognized arguments: {' '.join(rest)}")

    from film_pipeline.production.runtime import writer, WriterBusy
    readonly = {"status", "validate", "qc", "impact", "camera", "continuity", "triage", "agentic-plan", "doctor", "review-ui"}
    is_readonly = (
        (args.action in readonly and not (args.action == "validate" and getattr(args, "sync_gates", False)))
        or (args.action == "foley" and getattr(args, "list", False))
        or (args.action == "lease" and getattr(args, "verb", None) == "status")
        or (args.action == "accounts" and getattr(args, "verb", None) == "list")
        or (args.action == "scene-conform" and not getattr(args, "render", False))
        or (args.action == "setup-anchors" and not getattr(args, "apply", False))
        or (args.action == "stills" and getattr(args, "bind_matching", False) and getattr(args, "dry_run", False))
    )
    try:
        # generate takes film_lock itself; broker, accounts and lease touch the broker, a leaf lock never taken
        # inside film_lock (F2): lease settle reads its receipt under film_lock and settles after releasing it
        if getattr(args, "film", None) and args.action not in ("generate", "broker", "accounts", "lease")                 and not is_readonly:
            with writer(args.film, flow=args.action == "reconcile"):
                return _run(args, rest, parser)
        return _run(args, rest, parser)
    except WriterBusy as exc:
        _emit({"ok": False, "code": "FILM_BUSY", "error": str(exc)})
        return 1


def _run(args, rest, parser) -> int:
    try:
        if args.action == "flow-queue":
            from film_pipeline.providers import flow_staggered_queue as _fq
            fq_argv = ["--spec", str(args.spec), "--max-inflight", str(args.max_inflight),
                       "--min-spacing-s", str(args.min_spacing_s), "--reload-every", str(args.reload_every)]
            if args.dry_run:
                fq_argv.append("--dry-run")
            if args.owner_approved_spend:
                fq_argv.append("--owner-approved-spend")
            if args.retry_backoff_s is not None:
                fq_argv.extend(["--retry-backoff-s", str(args.retry_backoff_s)])
            if args.endpoint:
                fq_argv.extend(["--endpoint", args.endpoint])
            if args.reconcile_mode:
                fq_argv.extend(["--reconcile-mode", args.reconcile_mode])
            return _fq.main(fq_argv)
        if args.action == "narration":
            return _narration(args, rest, parser)
        if args.action == "rehearse":
            from film_pipeline.production import rehearsal as rh_mod
            report = rh_mod.rehearse(args.film, args.out, stop_on_fail=not args.keep_going)
            _emit(report)
            return 0 if report["all_steps_ok"] and report["reached_delivery"] else 1
        if args.action == "qc":
            from pydantic import ValidationError

            from film_pipeline.production.qc_model import TakeQc, verdict_report
            raw = json.loads(args.record.read_text(encoding="utf-8"))
            try:
                takes = [TakeQc.model_validate(item) for item in (raw if isinstance(raw, list) else [raw])]
            except ValidationError as exc:
                _emit({"ok": False, "error": [e["msg"] for e in exc.errors()]})
                return 2
            reports = [verdict_report(t) for t in takes]
            _emit({"ok": all(r["status"] == "ACCEPTED" for r in reports), "takes": reports})
            return 0 if all(r["status"] != "REJECTED" for r in reports) else 1
        if args.action == "status" and args.package:
            from film_pipeline.production import deliver as dl_mod
            report = dl_mod.verify_archive(args.package)
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "status" and args.all:
            from film_pipeline.production import report as rp_mod
            _emit({"films": rp_mod.all_films(args.all)})
            return 0
        if args.action == "status" and not args.film:
            _emit({"error": "status needs --film DIR, --all FILMS_DIR or --package DIR"})
            return 2
        if args.action == "ledger":
            from film_pipeline.production.package import load_package
            from film_pipeline.production import report as rp_mod
            root = args.film
            film_id = load_package(root).header.film_id
            try:
                if args.add:
                    if not args.ref:
                        raise ValueError("--add needs --ref (where the evidence can be checked)")
                    rp_mod.add_learning(root, film_id, args.add, args.ref, area=args.area)
                elif args.replicate:
                    if not (args.from_film and args.ref):
                        raise ValueError("--replicate needs --from-film (the film that shows it again) and --ref")
                    rp_mod.add_evidence(root, args.replicate, args.from_film, args.ref)
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 1
            _emit(rp_mod.ledger_view(root, film_id))
            return 0
        if args.action == "new":
            target = scaffold(args.film_id, args.profile, args.root, args.title, portrait_9x16=args.portrait_9x16)
            _emit({"created": str(target), "profile": args.profile, "portrait_9x16": args.portrait_9x16})
            return 0
        if args.action == "doctor":
            from PIL import ImageFont
            from film_pipeline.drama.post import DEFAULT_FONTS, FPS, H, W
            from film_pipeline.film_package_export import validate as export_validate
            from film_pipeline.production import ffjoin, foley as foley_mod, post_engine, preflight
            from film_pipeline.providers import flow_ui_adapter

            env = preflight.check(args.film or Path.cwd(), probe_flow=args.probe_flow, operation=args.operation)
            required_filters = {"xfade": False, "ebur128": False, "loudnorm": False}
            try:
                filt_out = subprocess.run(
                    ["ffmpeg", "-v", "error", "-filters"],
                    capture_output=True, text=True, check=True, timeout=15,
                ).stdout
                for name in list(required_filters):
                    required_filters[name] = (f" {name} " in filt_out) or (f"\n {name} " in filt_out) or (name in filt_out)
            except (OSError, subprocess.SubprocessError):
                pass
            font_info = {}
            for font_path in DEFAULT_FONTS:
                fp = Path(font_path)
                loaded = fp.is_file()
                if loaded:
                    try:
                        ImageFont.truetype(str(fp), 24)
                    except OSError:
                        loaded = False
                font_info[font_path] = {"present": fp.is_file(), "loadable": loaded}
            resources_info = {}
            resources_ok = True
            try:
                cat = foley_mod.load_catalog()
                resources_info["sfx_catalog"] = {"ok": True, "entries": len(cat.get("entries", []))}
            except Exception as exc:  # noqa: BLE001
                resources_info["sfx_catalog"] = {"ok": False, "error": str(exc)[:160]}
                resources_ok = False
            try:
                schema = export_validate._load_schema()
                resources_info["film_package_schema"] = {"ok": bool(schema), "title": schema.get("title", "")}
            except Exception as exc:  # noqa: BLE001
                resources_info["film_package_schema"] = {"ok": False, "error": str(exc)[:160]}
                resources_ok = False
            flow_send_ok = flow_ui_adapter.FLOW_SEND.is_file()
            resources_info["flow_ui"] = {"ok": flow_send_ok, "path": str(flow_ui_adapter.FLOW_SEND)}
            if not flow_send_ok:
                resources_ok = False
            engine = post_engine.resolve_engine_dir()
            filters_ok = all(required_filters.values())
            all_ok = bool(env["ok"]) and filters_ok and resources_ok
            _emit({
                "ok": all_ok,
                "readonly": True,
                "preflight": env,
                "ffmpeg_filters": required_filters,
                "fonts": font_info,
                "resources": resources_info,
                "post_engine": str(engine) if engine else None,
                "render_profile": {"width": W, "height": H, "fps": FPS},
                "nvenc_available": ffjoin.nvenc_available(),
                "default_render_workers": ffjoin.render_workers(),
            })
            return 0 if all_ok else 1
        if args.action == "halt":
            from film_pipeline.production import halt as halt_mod

            if args.verb == "status":
                current = halt_mod.read_halt()
                _emit({"ok": True, "halted": current is not None, "halt": current, "halt_file": str(halt_mod.halt_path())})
                return 0
            try:
                if args.verb == "set":
                    if not args.reason.strip():
                        _emit({"ok": False, "error": "halt set needs --reason"})
                        return 1
                    _emit({"ok": True, "halted": True, "halt": halt_mod.set_halt(args.reason, source="cli")})
                    return 0
                cleared = halt_mod.clear_halt(args.by, args.reason, include_pending=args.include_pending)
            except (ValueError, RuntimeError) as exc:
                _emit({"ok": False, "error": str(exc)})
                return 1
            out = {"ok": True, "halted": False, "cleared": cleared}
            # contract s11 'Clearing': the AFP halt is cleared (its locks are released); now the Muse halt, by Muse code
            # in a child process (the Muse writer lock is Muse's to take). A failed Muse clear is the safe side: non-zero.
            try:
                muse_configured = halt_mod.muse_halt_path() is not None
                muse_ok, muse_detail = _muse_clear_halt() if muse_configured else (True, "")
            except Exception as exc:  # noqa: BLE001 - never a crash: the Muse halt is reported as still set
                muse_configured, muse_ok, muse_detail = True, False, f"{type(exc).__name__}: {exc}"[:200]
            if muse_configured:
                out["muse_cleared"] = bool(muse_ok)
                if not muse_ok:
                    out["ok"] = False
                    out["muse_error"] = (f"the Muse halt is STILL SET: {muse_detail}")[:300]
                    _emit(out)
                    return 1
            _emit(out)
            return 0
        if args.action == "accounts":
            return _accounts(args)
        if args.action == "broker":
            return _broker_api(args)
        if args.action == "lane":
            return _lane(args)
        if args.action == "lease":
            from film_pipeline.agentic.lease_pool import AccountLeasePool, default_db_path

            if args.verb == "settle":
                from film_pipeline.production.leases import settle_take
                if not args.film or not args.take:
                    _emit({"error": "lease settle needs --film and --take"})
                    return 2
                try:
                    _emit({"ok": True, **settle_take(Path(args.film), args.take, db=args.db)})
                    return 0
                except (OSError, KeyError, ValueError) as exc:
                    _emit({"ok": False, "error": str(exc)})
                    return 1
            db_path = args.db or default_db_path()
            film_id = Path(args.film).name if args.film else "default"
            if args.film and (Path(args.film) / "film.json").is_file():
                try:
                    film_id = json.loads((Path(args.film) / "film.json").read_text(encoding="utf-8")).get("film_id") or film_id
                except (OSError, ValueError):
                    pass
            pool = AccountLeasePool(db_path)
            if args.verb == "status":
                _emit({"readonly": True, "db": str(db_path), **pool.snapshot()})
                return 0
            if args.verb == "register":
                if not args.account or args.credits is None:
                    _emit({"error": "lease register needs --account and --credits"})
                    return 2
                pool.register_account(args.account, args.credits, cdp_endpoint=args.cdp_endpoint, project=args.project)
                _emit({"ok": True, "db": str(db_path), **pool.snapshot()})
                return 0
            if args.verb == "quarantine":
                if not args.account:
                    _emit({"error": "lease quarantine needs --account"})
                    return 2
                out = pool.quarantine_account(
                    args.account,
                    args.reason or "operator_quarantine",
                    release_active_leases=args.release_leases,
                )
                _emit({"ok": True, "quarantine": out, **pool.snapshot()})
                return 0
            if args.verb == "unquarantine":
                if not args.account:
                    _emit({"error": "lease unquarantine needs --account, --by and --reason"})
                    return 2
                try:
                    event = pool.unquarantine_account(args.account, by=args.by, reason=args.reason)
                except (KeyError, ValueError, RuntimeError) as exc:
                    _emit({"ok": False, "error": str(exc.args[0] if isinstance(exc, KeyError) and exc.args else exc)})
                    return 1
                _emit({"ok": True, "unquarantined": event, **pool.snapshot()})
                return 0
            if args.verb == "release":
                if not (args.gid or args.key) or not args.lease_token:
                    _emit({"error": "lease release needs --key or --gid, and --lease-token"})
                    return 2
                spent = 0.0 if args.spent is None else args.spent
                try:
                    if args.key:
                        out = pool.release(lease_key=args.key, lease_token=args.lease_token, credits_spent=spent)
                    else:
                        try:
                            out = pool.release(args.gid, film_id=film_id if args.film else "",
                                               shot_version=args.shot_version, lease_token=args.lease_token,
                                               credits_spent=spent)
                        except KeyError:
                            out = pool.release(args.gid, film_id="", shot_version=args.shot_version,
                                               lease_token=args.lease_token, credits_spent=spent)
                except (KeyError, ValueError) as exc:
                    _emit({"ok": False, "error": str(exc)})
                    return 1
                out = {k: v for k, v in out.items() if k != "lease_token"}
                _emit({"ok": True, "lease": out, **pool.snapshot()})
                return 0
        from film_pipeline.production.package import load_package
        pkg = load_package(args.film)
        if args.action == "finish":
            from film_pipeline.production.finish import finish
            report = finish(pkg, command=main, dry_run=args.dry_run, include_portrait=args.portrait_override,
                            jobs=args.jobs, hwaccel=args.hwaccel)
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "reconcile":
            from film_pipeline.production.recovery import reconcile
            def no_live_scan(*_a, **_k):   # a rehearsal must never scan a real Flow profile; offline resolutions still run
                raise OSError("rehearsal package: reconcile would scan live Flow; resolve the receipt in-process with "
                              "recovery.reconcile(pkg, take_id, runner=<scan stub>)")
            try:
                report = reconcile(pkg, args.take_id, runner=no_live_scan if pkg.header.rehearsal else None)
            except (ValueError, OSError) as exc:
                _emit({"resolved": False, "error": str(exc)})
                return 1
            _emit(report)
            return 0 if report["resolved"] else 1
        if args.action == "impact":
            from film_pipeline.production.impact import affected_by
            try:
                _emit(affected_by(pkg, args.design).model_dump(mode="json"))
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 2
            return 0
        if args.action == "continuity":
            from film_pipeline.production.continuity import continuity_report
            pre, shots = pkg.typed.get("preprod"), pkg.typed.get("shots")
            if pre is None or shots is None:
                _emit({"error": "continuity needs a valid 03_preprod.json and 04_shots.json"})
                return 2
            report = continuity_report(pre, shots)
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "camera":
            from film_pipeline.production.camera import camera_report
            pre, shots = pkg.typed.get("preprod"), pkg.typed.get("shots")
            if pre is None or shots is None:
                _emit({"error": "camera needs a valid 03_preprod.json and 04_shots.json"})
                return 2
            report = camera_report(pre, shots)
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "generability":
            from film_pipeline.drama.generability import rate_shot
            shots = pkg.typed.get("shots")
            if shots is None:
                _emit({"error": "generability needs a valid 04_shots.json"})
                return 2
            _emit({d.generation_id: {**{k: v for k, v in rate_shot(d).model_dump().items() if k != "generation_id"},
                                     "accepted_take_reuse": d.accepted_take_reuse,
                                     "exception": bool(d.generability_exception)}
                   for d in shots.generations})
            return 0
        if args.action == "animatic":
            from film_pipeline.production.animatic import build_animatic
            report = build_animatic(pkg, args.out, stills_dir=args.stills, storyboard_dir=args.storyboard,
                                    audio_dir=args.audio)
            _emit({k: report[k] for k in ("video", "subtitles", "planned_duration_s", "actual_duration_s", "ok",
                                          "findings")})
            return 0 if report["ok"] else 1
        if args.action == "voice":
            from film_pipeline.production.voice_engine import synthesize_film_voice
            try:
                report = synthesize_film_voice(
                    pkg.root,
                    profile=pkg.header.profile,
                    out_dir=args.out,
                    script_path=args.script,
                    ir_path=args.ir,
                    cast_path=args.cast,
                    provider=args.provider,
                    voice=args.voice,
                    language=args.language,
                    fps=args.fps,
                    use_llm=args.llm,
                    llm_provider=args.llm_provider,
                    llm_model=args.llm_model,
                    server_url=args.voice_server,
                    engine_dir=args.voice_engine,
                )
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 1
            _emit(report)
            return 0 if report.get("ok") else 1
        if args.action == "motion":
            return _motion(args, pkg)
        if args.action == "takes":
            from film_pipeline.production import takes as tk_mod
            if args.merge_from:
                from film_pipeline.production.shard_merge import ShardMergeError, merge_shard_takes
                try:
                    report = merge_shard_takes(pkg.root, args.merge_from)
                except ShardMergeError as exc:
                    _emit({"error": str(exc)})
                    return 2
                _emit(report)
                return 1 if report["conflicts"] else 0
            if args.register:
                missing = [f for f, v in (("--clip", args.clip), ("--prompt", args.prompt), ("--model", args.model),
                                          ("--credits", args.credits)) if v in (None, "")]
                if missing:
                    _emit({"error": f"--register needs {', '.join(missing)}"})
                    return 2
                known = {g.generation_id for g in pkg.typed["shots"].generations} if "shots" in pkg.typed else None
                try:
                    entry, created = tk_mod.register_take(
                        pkg.root, pkg.header.film_id, args.register, args.clip,
                        prompt_text=args.prompt.read_text(encoding="utf-8").strip(), route=args.route, model=args.model,
                        credits=args.credits, start_frame=args.start_frame, known_generations=known,
                        shot_version=next((g.version for g in pkg.typed["shots"].generations
                                           if g.generation_id == args.register), 1) if "shots" in pkg.typed else 1)
                except (ValueError, OSError) as exc:
                    _emit({"error": str(exc)})
                    return 2
                _emit({"created": created, "take": entry.model_dump(mode="json")})
                return 0
            log = tk_mod.load_log(pkg.root, pkg.header.film_id)
            _emit({"film_id": log.film_id, "takes": [t.model_dump(mode="json") for t in log.takes]})
            return 0
        if args.action == "muse":
            from film_pipeline.production import muse_gateway as mg_mod
            try:
                if args.verb == "prepare":
                    if not args.gid:
                        raise ValueError("muse prepare needs --gid")
                    folder = mg_mod.prepare(pkg, args.gid, condition_camera=args.condition_camera)
                    _emit({"request": str(folder), "handoff": str(folder / "handoff.zip"), "sent": False})
                else:
                    if args.request is None:
                        raise ValueError("muse dispatch/ingest needs --request")
                    if args.verb == "dispatch":
                        _emit(mg_mod.dispatch(pkg, args.request, backlog=args.backlog))
                    else:
                        if args.clip is None or args.response is None:
                            raise ValueError("muse ingest needs --clip and --response")
                        _emit(mg_mod.ingest(pkg, args.request, args.clip,
                                          json.loads(args.response.read_text(encoding="utf-8"))))
                return 0
            except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                _emit({"error": str(exc)})
                return 2
        if args.action == "generate":
            from film_pipeline.production.generate import generate
            critic_report = None
            critic_warnings: list[dict] = []
            if getattr(args, "critic", False):
                from film_pipeline.agentic.pre_send_critic import PreSendCritic

                plan_dir_for_critic = args.plan_out or (Path(pkg.root) / "media" / "plan")
                critic_report = PreSendCritic().inspect(
                    pkg, plan_dir=plan_dir_for_critic, include_accepted=True, generation_id=args.gid
                )
                if not critic_report["ok"] and not args.dry_run:
                    _emit({
                        "sent": False,
                        "dry_run": False,
                        "generation_id": args.gid,
                        "blocked": [f["detail"] for f in critic_report["findings"] if f.get("severity") == "BLOCK"],
                        "critic": critic_report,
                    })
                    return 1
            elif not getattr(args, "no_critic", False) and "preprod" in pkg.typed and "shots" in pkg.typed:
                from film_pipeline.agentic.pre_send_critic import PreSendCritic

                plan_dir_for_critic = args.plan_out or (Path(pkg.root) / "media" / "plan")
                adv = PreSendCritic().inspect(
                    pkg, plan_dir=plan_dir_for_critic, include_accepted=True, generation_id=args.gid
                )
                critic_warnings = [f for f in adv["findings"] if f.get("severity") == "WARN"]
            runner = None
            if pkg.header.rehearsal:
                # a rehearsal package never reaches the real Flow controller: always the mock runner, its own lease pool
                # and, unless the caller chose one, a halt file inside the copy (a rehearsed account warning must not
                # halt the machine's real production)
                from film_pipeline.production import rehearsal as rh_mod
                from film_pipeline.production.takes import takes_dir
                runner = rh_mod.mock_runner
                os.environ.setdefault("AFP_HALT_FILE", str(takes_dir(Path(pkg.root)) / "production_halt.json"))
            try:
                done = generate(pkg, args.gid, dry_run=args.dry_run, plan_out=args.plan_out, stills_dir=args.stills,
                                start_token=args.start_token, backlog=args.backlog, end_token=args.end_token,
                                auto_resend=0 if args.no_auto_resend else 1, runner=runner)
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 2
            if critic_report is not None:
                done["critic"] = critic_report
            elif critic_warnings:
                done["critic_warnings"] = critic_warnings
            _emit(done)
            if args.dry_run:
                return 0
            last = done
            while last.get("auto_resend"):   # P18-03: the outcome is the last send's
                last = last["auto_resend"]
            return 0 if last["sent"] and last.get("manifest_result") == "PASSED" else 1
        if args.action == "stills":
            from film_pipeline.production import stills as st_mod
            if "preprod" not in pkg.typed or "shots" not in pkg.typed:
                _emit({"error": "stills needs a valid 03_preprod.json and 04_shots.json"})
                return 2
            try:
                if args.register:
                    if args.image is None:
                        _emit({"error": "--register needs --image"})
                        return 2
                    out = st_mod.register_still(pkg, args.register, args.image, source=args.source,
                                                credits=args.credits)
                    rel = st_mod.relation_questions_for(pkg, args.register)
                    if rel:  # informational: the Owner answers in chat; approval logic is unchanged
                        out = {**out, "relation_questions": rel}
                    look = st_mod.still_checks_for(pkg, args.register)
                    if look:  # informational too: eyeline + corner marks (film08 pilot)
                        out = {**out, "still_checks": look}
                    _emit({"registered": out})
                    return 0
                if args.tighten:
                    out = st_mod.tighten_still(pkg, args.tighten, side=args.side, scale=args.scale, y=args.y)
                    box = out["box"]
                    print(f"tightened {out['file']} box x={box['x']} y={box['y']} w={box['w']} h={box['h']} "
                          f"(listener {out['side']})")
                    return 0
                if args.bind_matching:
                    out = st_mod.bind_matching_stills(pkg, by=args.by or "", dry_run=args.dry_run)
                    _emit(out)
                    return 0
                if args.approve:
                    _emit({"approved": st_mod.approve_still(pkg, args.approve, args.by or "")})
                    return 0
            except (ValueError, OSError) as exc:
                _emit({"error": str(exc)})
                return 1
            rows = st_mod.list_stills(pkg)
            missing = [r["generation_id"] for r in rows if r["needs_still"] and r["state"] != "APPROVED"]
            _emit({"stills": rows, "waiting": missing})
            return 0 if not missing else 1
        if args.action in ("edit", "generators"):
            from film_pipeline.production import draft as dr_mod
            try:
                if args.action == "edit":
                    draft = dr_mod.edit_draft(pkg)
                    missing = draft.pop("missing")
                    path = dr_mod.write_json(Path(pkg.root) / "05_edit.json", draft)
                    _emit({"written": str(path), "events": len(draft["events"]), "missing_takes": missing,
                           "note": "a draft: check the order, the cuts and the title card before film.py cut"})
                else:
                    records = dr_mod.generators_draft(pkg)
                    path = dr_mod.write_json(Path(pkg.root) / "generators.json", records)
                    _emit({"written": str(path), "generators": records,
                           "note": "a draft: check the provider names, models and settings before film.py deliver"})
            except (ValueError, OSError) as exc:
                _emit({"error": str(exc)})
                return 1
            return 0
        if args.action == "reviewpack":
            from film_pipeline.production import reviewpack as rv_mod
            _emit(rv_mod.build(pkg, args.out))
            return 0
        if args.action == "lock":
            from film_pipeline.production import lock as lk_mod
            if args.lock:
                try:
                    _emit({"locked": lk_mod.lock_picture(pkg, args.by or "", args.reason, args.clips)})
                except ValueError as exc:
                    _emit({"error": str(exc)})
                    return 1
                return 0
            status = lk_mod.lock_status(pkg)
            dirty = lk_mod.dirty_items(pkg) if status["locked"] else {"dirty": [], "clean": []}
            _emit({"status": status, **dirty})
            return 0 if status["fresh"] and not dirty["dirty"] else 1
        if args.action == "grade":
            from film_pipeline.production import color as col_mod
            from film_pipeline.production import edit as ed_mod
            from film_pipeline.production.mix import stamp_post_item
            try:
                report = col_mod.match(pkg, clips_dir=args.clips, jobs=args.jobs)
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 1
            col_mod.write_report(pkg, report)
            stamp_post_item(pkg, "color", {"report": "color/color.json", "ok": report["ok"], "summary": report["summary"]})
            if args.render and report["ok"]:
                section = pkg.typed.get("edit")
                if section is None:
                    _emit({"error": "grade --render needs a valid 05_edit.json"})
                    return 2
                try:
                    rendered = ed_mod.render_cut(pkg, section, args.out or pkg.root / "media" / "cut" / "graded_cut.mp4",
                                                 clips_dir=args.clips, corrections=col_mod.corrections_of(report),
                                                 look=report["plan"]["look"] or None,
                                                 jobs=args.jobs, hwaccel=args.hwaccel)
                except ValueError as exc:
                    _emit({"error": str(exc)})
                    return 1
                report["render"] = {k: rendered[k] for k in ("output", "output_sha256", "total_s", "path")}
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "mastercheck":
            from film_pipeline.production import master_qc as mq_mod
            from film_pipeline.production.mix import stamp_post_item
            video = args.video or pkg.root / "media" / "cut" / "mixed.mp4"
            if not video.is_file():
                _emit({"error": f"{video} not found (render and mix the cut first)"})
                return 2
            report_path = args.cut_report
            if report_path is None:
                report_path = next((p for p in (video.with_suffix(".cut.json"), pkg.root / "media" / "cut" / "rough_cut.cut.json")
                                    if p.is_file()), None)
            try:
                record = mq_mod.check_master(video, pkg=pkg, cut_report=report_path)
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 2
            path = mq_mod.write_record(pkg, record)
            stamp_post_item(pkg, "master_qc", {"report": "qc/master_qc.json", "sha256": record.sha256, "ok": record.ok})
            _emit({"ok": record.ok, "record": str(path), "metrics": record.metrics,
                   "checks": {c.group: c.result for c in record.checks},
                   "findings": [f.model_dump(mode="json") for f in record.findings]})
            return 0 if record.ok else 1
        if args.action == "dialoguecheck":
            from film_pipeline.production import dialogue_stt as ds_mod
            from film_pipeline.production.mix import stamp_post_item
            report = ds_mod.check(pkg, engine_mode=args.engine) if args.engine else ds_mod.check(pkg)
            stamp_post_item(pkg, "dialogue_stt", {"report": "qc/dialogue_stt.json", "ok": report["ok"], "summary": report["summary"]})
            _emit(report)
            return 0
        if args.action == "deliver":
            from film_pipeline.production import deliver as dl_mod
            if args.accept is not None:
                try:
                    _emit(dl_mod.accept_delivery(pkg, args.accept))
                except ValueError as exc:
                    _emit({"error": str(exc)})
                    return 1
                return 0
            video = args.video or pkg.root / "media" / "cut" / "mixed.mp4"
            if not video.is_file():
                _emit({"error": f"{video} not found (render and mix the cut first)"})
                return 2
            report_path = args.cut_report or next((p for p in (video.with_suffix(".cut.json"), pkg.root / "media" / "cut" / "rough_cut.cut.json")
                                                   if p.is_file()), None)
            if report_path is None:
                _emit({"error": "deliver needs the .cut.json of the master (--cut-report)"})
                return 2
            if bool(args.c2pa_cert) != bool(args.c2pa_key):
                _emit({"error": "--c2pa-cert and --c2pa-key go together"})
                return 2
            try:
                report = dl_mod.deliver(pkg, video, report_path, generators=_generators(args),
                                        c2pa=(args.c2pa_cert, args.c2pa_key) if args.c2pa_cert else None,
                                        require_portrait=args.portrait_override)
            except (ValueError, KeyError) as exc:
                _emit({"error": str(exc)})
                return 1
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "versions":
            from film_pipeline.production import versions as vs_mod
            from film_pipeline.production.mix import stamp_post_item
            video = args.video or pkg.root / "media" / "cut" / "mixed.mp4"
            if not video.is_file():
                _emit({"error": f"{video} not found (render and mix the cut first)"})
                return 2
            report_path = args.cut_report or next((p for p in (video.with_suffix(".cut.json"), pkg.root / "media" / "cut" / "rough_cut.cut.json")
                                                   if p.is_file()), None)
            if report_path is None:
                _emit({"error": "versions needs the .cut.json of the master (--cut-report)"})
                return 2
            try:
                report = vs_mod.build(pkg, video, report_path, portrait_source=args.portrait_source, generators=_generators(args),
                                      include_portrait=args.portrait_override, jobs=args.jobs, hwaccel=args.hwaccel)
            except (ValueError, KeyError) as exc:
                _emit({"error": str(exc)})
                return 1
            stamp_post_item(pkg, "versions", {"report": "versions/versions.json", "ok": report["ok"], "summary": report["summary"]})
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "titles":
            from film_pipeline.production import edit as ed_mod
            from film_pipeline.production import titles as ti_mod
            from film_pipeline.production.mix import stamp_post_item
            try:
                prepared = ti_mod.prepare(pkg, clips_dir=args.clips, generators=_generators(args),
                                          langs=tuple(x for x in args.langs.split(",") if x), jobs=args.jobs)
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 1
            report = ti_mod.write_outputs(pkg, prepared)
            if args.render and report["ok"]:
                extra = {}
                if args.color:
                    from film_pipeline.production import color as col_mod
                    found = col_mod.load_report(pkg.root)
                    if found is None:
                        _emit({"error": "--color needs color/color.json (run film.py grade first)"})
                        return 1
                    extra = {"corrections": col_mod.corrections_of(found), "look": found["plan"]["look"] or None}
                try:
                    rendered = ed_mod.render_cut(pkg, pkg.typed["edit"], args.out or pkg.root / "media" / "cut" / "titled_cut.mp4",
                                                 clips_dir=args.clips, cues=prepared["cues"], reframes=prepared["reframes"],
                                                 end_lines=prepared["credits"][pkg.header.language],
                                                 jobs=args.jobs, hwaccel=args.hwaccel, **extra)
                except (ValueError, KeyError) as exc:
                    _emit({"error": str(exc)})
                    return 1
                report["render"] = {k: rendered[k] for k in ("output", "output_sha256", "total_s", "path")}
                if args.clean_copy:
                    out_path = Path(rendered["output"])
                    clean_out = out_path.with_name(out_path.stem + ".clean.mp4")
                    try:
                        clean = ed_mod.render_cut(pkg, pkg.typed["edit"], clean_out, clips_dir=args.clips, cues=[],
                                                  reframes=prepared["reframes"],
                                                  end_lines=prepared["credits"][pkg.header.language],
                                                  jobs=args.jobs, hwaccel=args.hwaccel, **extra)
                    except (ValueError, KeyError) as exc:
                        _emit({"error": f"clean copy: {exc}"})
                        return 1
                    try:
                        rel = Path(clean["output"]).resolve().relative_to(Path(pkg.root).resolve()).as_posix()
                    except ValueError:
                        rel = str(Path(clean["output"]).resolve())
                    report["clean_render"] = {"output": rel, "sha256": clean["output_sha256"]}
                    titles_json = ti_mod.titles_dir(pkg.root) / "titles.json"
                    stored = json.loads(titles_json.read_text(encoding="utf-8"))
                    stored["clean_render"] = report["clean_render"]
                    titles_json.write_text(json.dumps(stored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            stamp_post_item(pkg, "titles", {"report": "titles/titles.json", "ok": report["ok"], "summary": report["summary"]})
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "sounds":
            from film_pipeline.production import sound_rights as sr_mod
            if args.record:
                try:
                    ranges = []
                    for spec in args.usage:
                        a, _, b = spec.partition(":")
                        ranges.append(sr_mod.UsageRange(start_s=float(a or 0), end_s=float(b) if b else None))
                    if not (args.kind and args.license_id):
                        raise ValueError("--record needs --kind and --license")
                    rec = sr_mod.record_asset(pkg, args.record, args.kind, args.license_id, source_url=args.source_url,
                                              status=args.status, attribution=args.attribution, note=args.note, usage=ranges)
                except ValueError as exc:
                    _emit({"error": str(exc)})
                    return 1
                _emit({"recorded": rec.model_dump(mode="json")})
                return 0
            checked = sr_mod.check_assets(pkg)
            try:
                sheet = sr_mod.cue_sheet(pkg)
            except ValueError as exc:
                sheet = {"error": str(exc)}
            _emit({"ok": not checked["issues"], **checked, "attributions": sr_mod.attributions(pkg), "cue_sheet": sheet})
            return 1 if checked["issues"] else 0
        if args.action == "foley":
            from film_pipeline.production import foley as fl_mod
            if args.list:
                cat = fl_mod.load_catalog()
                _emit({"license": cat.get("license"), "entries": [{"id": e["id"], "category": e.get("category"), "duration_s": e.get("duration_s"), "description": e.get("description")} for e in cat["entries"]]})
                return 0
            ids = [x.strip() for x in args.ids.split(",") if x.strip()] if args.ids else None
            try:
                _emit(fl_mod.materialize_film_foley(pkg, ids, all_catalog=args.all))
            except (ValueError, FileNotFoundError) as exc:
                _emit({"error": str(exc)})
                return 1
            return 0
        if args.action == "triage":
            from film_pipeline.production import dailies_triage as dt_mod
            try:
                _emit(dt_mod.triage_take(pkg, args.take_id, clips_dir=args.clips))
            except (ValueError, KeyError, FileNotFoundError) as exc:
                _emit({"error": str(exc)})
                return 2
            return 0
        if args.action == "agentic-plan":
            from film_pipeline.agentic import (
                CapabilityRouter,
                CausalRepairRouter,
                PreSendCritic,
                SceneIncrementalConformer,
                WaveDAGScheduler,
            )
            from film_pipeline.agentic.scheduler import hash_files_parallel
            from film_pipeline.production.takes import load_log

            root_dir = Path(pkg.root)
            log = load_log(root_dir, pkg.header.film_id)
            candidate_paths: list[Path] = [
                root_dir / "media" / "takes" / Path(t.output_file).name
                for t in log.takes
                if t.output_file and t.output_sha256
            ]
            scenes_dir = root_dir / "media" / "scenes"
            if scenes_dir.is_dir():
                candidate_paths.extend(scenes_dir.glob("*.mkv"))
            verified_hashes = hash_files_parallel([p for p in candidate_paths if p.is_file()])
            waves = WaveDAGScheduler(pkg, optimistic_lookahead=args.lookahead, verified_hashes=verified_hashes).plan_waves()
            critic = PreSendCritic().inspect(pkg, plan_dir=args.plan_dir) if "preprod" in pkg.typed and "shots" in pkg.typed else None
            repairs = CausalRepairRouter().diagnose_take_log(pkg)
            conform = (
                SceneIncrementalConformer().scene_status(pkg, verified_hashes=verified_hashes)
                if "shots" in pkg.typed
                else None
            )
            checkpoints = CapabilityRouter().checkpoint_plan(pkg, wave_info=waves)
            report = {
                "film_id": pkg.header.film_id,
                "readonly": True,
                "waves": waves,
                "critic": critic,
                "repairs": repairs,
                "incremental_conform": conform,
                **checkpoints,
            }
            if args.json_out is not None:
                out_p = Path(args.json_out).resolve()
                film_root = Path(pkg.root).resolve()
                if out_p == film_root or film_root in out_p.parents:
                    _emit({"error": "agentic-plan --json-out must point outside the film package directory"})
                    return 2
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            _emit(report)
            return 0
        if args.action == "setup-anchors":
            from film_pipeline.agentic import suggest_setup_anchors

            try:
                report = suggest_setup_anchors(pkg, max_chain_depth=args.max_depth, apply=args.apply)
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 2
            _emit(report)
            return 0
        if args.action == "review-ui":
            from film_pipeline.production.review_ui import build_review_ui

            try:
                report = build_review_ui(pkg, out_dir=args.out, scene_id=args.scene,
                                         run_triage=args.triage, clips_dir=args.clips)
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 2
            _emit(report)
            return 0
        if args.action == "scene-conform":
            from film_pipeline.agentic.incremental_conform import SceneIncrementalConformer

            report = SceneIncrementalConformer().conform_ready_scenes(
                pkg, render=args.render, scenes=args.scenes, jobs=args.jobs, hwaccel=args.hwaccel
            )
            _emit(report)
            return 0
        if args.action == "mix":
            from film_pipeline.production import mix as mix_mod
            from film_pipeline.production import post_engine
            section = pkg.typed.get("edit")
            if section is None:
                _emit({"error": "mix needs a valid 05_edit.json"})
                return 2
            cut_path = args.cut or pkg.root / "media" / "cut" / "rough_cut.mp4"
            try:
                report = mix_mod.mix_cut(pkg, section, cut_path, args.out or pkg.root / "media" / "cut" / "mixed.mp4",
                                         stems_dir=args.stems,
                                         engine_dir=post_engine.resolve_engine_dir(args.engine))
            except ValueError as exc:
                _emit({"error": str(exc)})
                return 1
            mix_mod.stamp_post_item(pkg, "mix", {"output_sha256": report["output_sha256"], "cut_sha256": report["cut_sha256"],
                                                 "report": "audio/mix.json", "ok": report["ok"]})
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "cut":
            from film_pipeline.production import edit as ed_mod
            section = pkg.typed.get("edit")
            if section is None:
                _emit({"error": "cut needs a valid 05_edit.json"})
                return 2
            if args.render:
                out = args.out or pkg.root / "media" / "cut" / "rough_cut.mp4"
                try:
                    extra = {}
                    if args.color:
                        from film_pipeline.production import color as col_mod
                        found = col_mod.load_report(pkg.root)
                        if found is None:
                            raise ValueError("--color needs color/color.json (run film.py grade first)")
                        extra = {"corrections": col_mod.corrections_of(found), "look": found["plan"]["look"] or None}
                    _emit(ed_mod.render_cut(pkg, section, out, clips_dir=args.clips, require_accepted=args.accepted_only,
                                            jobs=args.jobs, hwaccel=args.hwaccel, **extra))
                except ValueError as exc:
                    _emit({"error": str(exc)})
                    return 1
                return 0
            problems, durations = ed_mod.edit_problems(pkg, section, clips_dir=args.clips,
                                                       require_accepted=args.accepted_only)
            blocked = [p for p in problems if p["severity"] == "BLOCK"]
            plan = None if blocked else ed_mod.timeline(section, durations)
            cont = ed_mod.cut_continuity(pkg, section, durations)
            blocked += [i for i in cont["issues"] if i["severity"] == "BLOCK"]
            _emit({"ok": not blocked, "problems": problems, "timeline": plan,
                   "rhythm": ed_mod.rhythm_report(pkg, section, durations), "continuity": cont})
            return 1 if blocked else 0
        if args.action == "retake":
            from film_pipeline.production import retake as rt_mod
            from film_pipeline.production import takes as tk_mod
            if "shots" not in pkg.typed:
                _emit({"error": "retake needs a valid 04_shots.json"})
                return 2
            if args.pickup:
                if not (args.reason and args.edits):
                    _emit({"error": "--pickup needs --reason and --edits"})
                    return 2
                try:
                    _emit(rt_mod.apply_pickup(pkg.root, pkg.header.film_id, args.pickup, args.reason,
                                              json.loads(args.edits.read_text(encoding="utf-8"))))
                except ValueError as exc:
                    _emit({"error": str(exc)})
                    return 2
                return 0
            report = rt_mod.retake_report(tk_mod.load_log(pkg.root, pkg.header.film_id), pkg.typed["shots"])
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "review":
            from film_pipeline.production import takes as tk_mod
            if args.ingest:
                from pydantic import ValidationError
                try:
                    payload = json.loads(args.ingest.read_text(encoding="utf-8"))
                    if isinstance(payload, list):
                        if not payload:
                            raise ValueError("batch review list is empty")
                        ingested = [
                            tk_mod.ingest_review(pkg.root, pkg.header.film_id, item, pkg=pkg)
                            for item in payload
                        ]
                        _emit({"batch": True, "count": len(ingested), "ingested": ingested})
                    else:
                        _emit(tk_mod.ingest_review(pkg.root, pkg.header.film_id, payload, pkg=pkg))
                except ValidationError as exc:
                    _emit({"error": [e["msg"] for e in exc.errors()]})
                    return 2
                except (ValueError, KeyError) as exc:
                    _emit({"error": str(exc.args[0] if exc.args else exc)})
                    return 2
                return 0
            if args.supplement:
                try:
                    entry = tk_mod.load_log(pkg.root, pkg.header.film_id).get(args.supplement)
                    _emit({"written": str(tk_mod.supplemental_template(pkg, entry))})
                except (ValueError, KeyError) as exc:
                    _emit({"error": str(exc.args[0] if exc.args else exc)})
                    return 2
                return 0
            written = tk_mod.write_dailies(pkg, pkg.root, clips_dir=args.clips)
            _emit({"written": written, "pending": [t.take_id for t in tk_mod.load_log(pkg.root, pkg.header.film_id).takes
                                                   if t.status in ("GENERATED", "INCOMPLETE")]})
            return 0
        if args.action == "planning":
            from film_pipeline.production.planning import planning_report
            if "shots" not in pkg.typed:
                _emit({"error": "planning needs a valid 04_shots.json"})
                return 2
            report = planning_report(pkg)
            _emit(report)
            return 0 if report["ok"] else 1
        if args.action == "plan":
            from film_pipeline.production.plan import plan_package
            result = plan_package(pkg, args.out, takes_dir=args.takes, storyboard=not args.no_storyboard,
                                  approve_storyboard=args.approve_storyboard)
            record = result.record
            _emit({"out": str(args.out), "ok": result.ok, "problems": result.problems,
                   "generations": {g: {"verdict": v["verdict"], "words": v["words"]}
                                   for g, v in record["generations"].items()}})
            return 0 if result.ok else 1
        if args.action == "ledger-adjust":
            from film_pipeline.production import money as mn_mod
            from film_pipeline.production import takes as tk_mod
            root = Path(pkg.root)
            if args.add_adjustment:
                missing = [f for f, v in (("--delta", args.delta), ("--reason", args.reason),
                                          ("--evidence", args.evidence), ("--by", args.by)) if v in (None, "")]
                if missing:
                    _emit({"error": f"--add-adjustment needs {', '.join(missing)}"})
                    return 2
                mn_mod.record_adjustment(root, args.delta, args.reason, args.evidence, args.by, unit=args.unit)
            if args.checkpoint_scene:
                if args.observed_balance is None or not args.account:
                    _emit({"error": "--checkpoint-scene needs --account and --observed-balance"})
                    return 2
                log = tk_mod.load_log(root, pkg.header.film_id)
                adj_log = mn_mod.load_adjustments(root)
                spent = mn_mod.money_ledger(log, {}, adj_log.adjustments).get("credits", {}).get("spent", 0.0)
                mn_mod.record_checkpoint(root, args.checkpoint_scene, args.boundary, args.account,
                                         args.observed_balance, spent, note=args.note)
            log = tk_mod.load_log(root, pkg.header.film_id)
            adj_log = mn_mod.load_adjustments(root)
            _emit({"film_id": pkg.header.film_id, "money": mn_mod.money_ledger(log, {}, adj_log.adjustments),
                   "adjustments": [a.model_dump(mode="json") for a in adj_log.adjustments],
                   "checkpoints": [c.model_dump(mode="json") for c in adj_log.checkpoints]})
            return 0
        from film_pipeline.production.gates import evaluate_gates, summary
        results = evaluate_gates(pkg)
        report = summary(results)
        if args.action == "validate":
            from film_pipeline.production.gates import sync_header_gates
            report["package_issues"] = pkg.issues
            blocked_by_planning = False
            if pkg.header.profile == "drama" and "preprod" in pkg.typed and "shots" in pkg.typed:
                from film_pipeline.production.planning import planning_report
                plan = planning_report(pkg)
                report["planning"] = {"budget": {k: plan["budget"][k] for k in (
                    "generations", "expected_credits", "high_credits", "cap_credits", "owner_estimate")},
                    "risk_summary": plan["risk_summary"], "legal": plan["legal"]["status"],
                    "owner_decisions": plan["legal"]["owner_decisions"], "issues": plan["issues"]}
                blocked_by_planning = not plan["ok"]
            report["blocked"] = report["blocked"] or bool(pkg.issues) or blocked_by_planning
            if args.sync_gates:
                report["synced_gates"] = sync_header_gates(pkg, results)
            _emit(report)
            return 1 if report["blocked"] else 0
        from film_pipeline.production.report import status_report
        full = status_report(pkg)
        _emit({
            "next_action": full["next_action"],
            "runbook": full["runbook"],
            "report": full,
            "film_id": pkg.header.film_id,
            "profile": pkg.header.profile,
            "stages_present": sorted(pkg.stages),
            "stages_missing": pkg.missing_stages,
            "stages_empty": sorted(k for k, v in pkg.stages.items() if not v),
            "script_scenes": len(pkg.script.scenes) if pkg.script else None,
            "package_issues": pkg.issues,
            "gates": {r.gate: r.status for r in results},
        })
        return 0
    except Exception as exc:
        pkg_mod = sys.modules.get("film_pipeline.production.package")
        if pkg_mod is not None and isinstance(exc, pkg_mod.PackageError):
            _emit({"error": str(exc)})
            return 2
        raise


if __name__ == "__main__":
    raise SystemExit(main())
