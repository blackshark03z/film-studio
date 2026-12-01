"""``afp-film lane bootstrap`` (WP LANE_STABILITY_SHIP1 S4, defect D1): one idempotent verb from a Muse project to a
spec the autopilot can start on, replacing the hand steps (onboard, ``lane-design plan``, a hand-written
``assets/keyframes/keyframes_index.json``, a hand-written spec, ``muse compile``).

Steps, in order, stopping at the first failure (``{"ok": False, "step", "code", "reason"}``):
  onboard -> plan (``lane-design plan``) -> index -> compile (``preprod_report.json`` ``finish_args``) -> verify -> spec.
Nothing is sent: every Muse command here is a pure design / compile step. The Muse commands run through ``muse_cmd``
(default: a UTF-8 subprocess on this interpreter), so a test injects a fake. Pure stdlib plus the autopilot's own
readers; no network, no token."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import lane_autopilot as AP
from . import lane_runner as LR

MuseCmd = Callable[[Sequence[str]], Tuple[int, str]]
SPEC_NAME = "spec_bootstrap.json"
SPEC_OWN_KEYS = ("stills", "video", "needs")      # what bootstrap derives; every other template key is copied
SPEC_FILM_KEYS = ("film_root", "muse_film")        # always this film's, whatever the template says
INDEX_REL = ("assets", "keyframes", "keyframes_index.json")


def _no(step: str, code: str, reason: str, **extra: Any) -> Tuple[Dict[str, Any], int]:
    return {"ok": False, "step": step, "code": code, "reason": str(reason)[:300], **extra}, (2 if code == "USAGE" else 3)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _dump(doc: Any) -> bytes:
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _manifest_shots(muse: Path) -> List[Dict[str, Any]]:
    """Manifest shot rows in file order (same reading as the autopilot's ``manifest_shot``)."""
    doc = _read_json(muse / "shots_manifest.json")
    shots = doc.get("shots") if isinstance(doc, dict) else doc
    return [s for s in (shots or []) if isinstance(s, dict) and s.get("shot_id")]


def derive_needs(shots: Sequence[Mapping[str, Any]], items: Mapping[str, Mapping[str, Any]]) -> Dict[str, List[str]]:
    """{shot: [its scene keyframe design id]}. The planner names a scene keyframe ``KF_<first manifest shot of a
    keyframe_key>`` (a plate-kind item whose ``kf_id`` is that key; ``muse_studio/core/lane_plan.py`` ``_planned``,
    group "scenes"). A shot without a keyframe_key, or whose key has no such item, has no needs."""
    first: Dict[str, str] = {}
    for s in shots:
        if s.get("keyframe_key"):
            first.setdefault(str(s["keyframe_key"]), str(s["shot_id"]))
    out: Dict[str, List[str]] = {}
    for s in shots:
        key = s.get("keyframe_key")
        if not key:
            continue
        did = "KF_" + first[str(key)]
        item = items.get(did)
        if item is not None and item.get("design_kind") == "plate" and item.get("kf_id") == key:
            out[str(s["shot_id"])] = [did]
    return out


def needs_mismatch(shots: Sequence[Mapping[str, Any]], items: Mapping[str, Mapping[str, Any]]) -> List[str]:
    """Shots whose keyframe_key names a ``KF_<first shot>`` item that is not that key's scene plate (another
    ``kf_id`` or kind). ``derive_needs`` gives such a shot no needs, which would read as "no scene still" and pass."""
    first: Dict[str, str] = {}
    for s in shots:
        if s.get("keyframe_key"):
            first.setdefault(str(s["keyframe_key"]), str(s["shot_id"]))
    out: List[str] = []
    for s in shots:
        key = s.get("keyframe_key")
        item = items.get("KF_" + first[str(key)]) if key else None
        if item is not None and not (item.get("design_kind") == "plate" and item.get("kf_id") == key):
            out.append(str(s["shot_id"]))
    return out


def _target(muse: Path, items: Mapping[str, Mapping[str, Any]], design_id: str) -> Path:
    return muse / items[design_id]["design_target"]


def index_additions(shots: Sequence[Mapping[str, Any]], needs: Mapping[str, Sequence[str]],
                    items: Mapping[str, Mapping[str, Any]], index: Mapping[str, Any], muse: Path) -> Dict[str, str]:
    """{shot: design target of its first need} for the shots the index does not bind yet. A shot counts as bound when
    the index holds its shot id OR its keyframe_key (``framing_gate`` reads the index the same way); an existing entry
    is never replaced (a wrong one is caught by ``unbound_shots`` after the compile). Values are absolute paths: the
    preflight keyframe gate resolves ``first_frame_path`` against the cwd, the autopilot against the Muse dir."""
    add: Dict[str, str] = {}
    for s in shots:
        sid = str(s["shot_id"])
        if sid in index or (s.get("keyframe_key") and str(s["keyframe_key"]) in index) or not needs.get(sid):
            continue
        add[sid] = str(_target(muse, items, needs[sid][0]))
    return add


def unbound_shots(shots: Sequence[Mapping[str, Any]], needs: Mapping[str, Sequence[str]],
                  items: Mapping[str, Mapping[str, Any]], muse: Path) -> List[str]:
    """Shots with needs whose manifest ``first_frame_path`` is not one of their needs' design targets. The path rule of
    the autopilot's ``_unbound_at_start`` (``lane_autopilot.py``); without autopilot state there is no promoted-sha
    exemption, so this is the stricter reading."""
    out: List[str] = []
    for s in shots:
        sid = str(s["shot_id"])
        need = [n for n in needs.get(sid, []) if n in items]
        if not need:
            continue
        ff = str(s.get("first_frame_path") or "")
        got = os.path.normcase(os.path.abspath(Path(ff) if os.path.isabs(ff) else muse / ff)) if ff else None
        want = {os.path.normcase(os.path.abspath(_target(muse, items, n))) for n in need}
        if got is None or got not in want:
            out.append(sid)
    return out


def _check_spec(doc: Dict[str, Any]) -> str:
    """"" when the autopilot would accept ``doc``, else why not (the checks of ``run_autopilot``)."""
    _cfg, why = AP._parse_spec(doc)
    if why:
        return why
    base = {k: v for k, v in doc.items() if k not in AP.AP_KEYS and k not in AP.PLAN_OWN_KEYS}
    try:
        LR.load_plan({**base, "logs_dir": "x", "waves": [{"wave_id": "x", "kind": "video", "ids": ["x"]}]})
    except LR.PlanError as exc:
        return str(exc)
    return ""


def _finish_args(muse: Path) -> Tuple[Optional[Dict[str, Any]], str]:
    """(finish_args or None when the report is unreadable, source). Absent report -> the compile defaults."""
    path = muse / "preprod_report.json"
    if not path.is_file():
        return {}, "defaults"
    doc = _read_json(path)
    if not isinstance(doc, dict):
        return None, "preprod_report.json"
    fa = doc.get("finish_args") or {}
    return (fa if isinstance(fa, dict) else None), "preprod_report.json"


def _compile_argv(py: str, muse: Path, fa: Mapping[str, Any]) -> List[str]:
    """The ``compile`` flags ``preprod finish`` recorded (same mapping as ``muse_studio/cli.py`` ``_cmd_preprod_review``)."""
    argv = [py, "-m", "muse_studio.cli", "compile", str(muse), "--audio-mode", str(fa.get("audio_mode") or "native_drama")]
    if fa.get("cinematic_cutaways"):
        argv.append("--cinematic-cutaways")
    return argv


def _tail(out: str) -> str:
    return " ".join((out or "").split())[-240:]


def _template(path: Optional[Path]) -> Tuple[Dict[str, Any], str]:
    if path is None:
        return {}, "bootstrap needs --from-spec (a template autopilot spec: accounts, muse_tag, python, runtime keys)"
    doc = _read_json(Path(path))
    if not isinstance(doc, dict):
        return {}, f"--from-spec {path} is unreadable or not a JSON object"
    return doc, ""


def bootstrap(muse_film: Any, *, onboard: Callable[..., Dict[str, Any]], cap: Optional[str] = None,
              film_id: Optional[str] = None, root: Path, title: Optional[str] = None,
              from_spec: Optional[Path] = None, spec_out: Optional[Path] = None, dry_run: bool = False,
              muse_cmd: Optional[MuseCmd] = None) -> Tuple[Dict[str, Any], int]:
    """Run the steps; returns (summary, exit code): 0 ok, 2 usage, 3 a step failed (summary names it)."""
    if not muse_film:
        return _no("usage", "USAGE", "bootstrap needs --muse-film")
    template, why = _template(from_spec)
    if why:
        return _no("usage", "USAGE", why)
    base = {k: v for k, v in template.items() if k not in SPEC_OWN_KEYS}
    base.setdefault("python", sys.executable)
    why = _check_spec({**base, "film_root": "x", "muse_film": "x", "stills": [], "video": [], "needs": {}})
    if why:   # before any step runs: a template the autopilot would refuse is no reason to onboard first
        return _no("usage", "USAGE", f"--from-spec is not a usable autopilot template: {why}")
    run = muse_cmd or AP._default_cmd
    py = sys.executable
    muse = Path(muse_film).resolve()
    steps: List[Dict[str, Any]] = []

    if dry_run:
        bible, manifest = _read_json(muse / "story_bible.json"), _read_json(muse / "shots_manifest.json")
        if not isinstance(bible, dict) or not isinstance(manifest, (dict, list)):
            return _no("onboard", "MUSE_PROJECT_INVALID", f"{muse}: story_bible.json / shots_manifest.json unreadable")
        fid = (film_id or str(bible.get("film_id") or "").strip() or muse.name).strip()
        film_root = (Path(root) / fid).resolve()
    else:
        out = onboard(muse, cap=cap, film_id=film_id, root=root, title=title)
        if not out.get("ok"):
            return _no("onboard", str(out.get("code") or "ONBOARD_FAILED"), out.get("reason") or "onboard failed")
        fid, film_root, muse = out["film_id"], Path(out["film_root"]), Path(out["muse_film"])
        steps.append({"step": "onboard", "created": out.get("created"), "cap_muse_requests": out.get("cap_muse_requests")})
    spec_path = Path(spec_out) if spec_out else film_root / "_autopilot" / SPEC_NAME

    plan_argv = [py, "-m", "muse_studio.cli", "lane-design", str(muse), "plan"]
    fa, fa_src = _finish_args(muse)
    if fa is None:
        return _no("compile", "PREPROD_REPORT_INVALID", f"{muse / 'preprod_report.json'}: finish_args unreadable")
    compile_argv = _compile_argv(py, muse, fa)
    index_path = muse.joinpath(*INDEX_REL)

    if dry_run:   # reads only: onboard, plan, index, compile and the spec all write
        try:
            items = AP._load_design_items(muse)
        except (OSError, ValueError) as exc:
            items = {}
            steps.append({"step": "plan", "note": f"design_stills.json unreadable now ({type(exc).__name__})"})
        shots = _manifest_shots(muse)
        index = _read_json(index_path) if index_path.is_file() else {}
        if not isinstance(index, dict):
            return _no("index", "INDEX_INVALID", f"{index_path} is not a JSON object; fix or remove it")
        would = index_additions(shots, derive_needs(shots, items), items, index, muse)
        return {"ok": True, "step": "dry_run", "code": "OK", "dry_run": True, "film_id": fid, "film_root": str(film_root),
                "muse_film": str(muse), "plan": ["onboard", "plan: " + " ".join(plan_argv[1:]),
                                                 "index: write the entries below", "compile: " + " ".join(compile_argv[1:]),
                                                 "verify: FIRST_FRAME_UNBOUND check", f"spec: {spec_path}"],
                "finish_args_source": fa_src, "index_would_add": would,
                "note": "entries are an estimate from design_stills.json and the manifest as they are now; "
                        "plan and compile run later and may change them"}, 0

    before = _read_json(index_path) if index_path.is_file() else {}   # Codex r2 #4: plan must not move a binding
    rc, text = run(plan_argv)
    res = AP._json_out(text)
    if rc != 0 or res.get("ok") is not True:
        return _no("plan", str(res.get("code") or "PLAN_FAILED"), res.get("reason") or f"lane-design plan rc={rc}: {_tail(text)}",
                   rc=rc)
    steps.append({"step": "plan", "planned": len(res.get("planned") or []), "items_total": res.get("items_total")})

    try:
        items = AP._load_design_items(muse)
    except (OSError, ValueError) as exc:
        return _no("index", "DESIGN_STILLS_INVALID", f"{type(exc).__name__}: {exc}")
    shots = _manifest_shots(muse)
    index = _read_json(index_path) if index_path.is_file() else {}
    if not isinstance(index, dict):   # never replace what cannot be read: it may hold bindings
        return _no("index", "INDEX_INVALID", f"{index_path} is not a JSON object; fix or remove it")
    restored = {k: v for k, v in before.items() if index.get(k) != v} if isinstance(before, dict) else {}
    index = {**index, **restored}   # an existing binding the plan rewrote or dropped is put back
    added = index_additions(shots, derive_needs(shots, items), items, index, muse)
    if added or restored:
        _write_atomic(index_path, _dump({**index, **added}))
    steps.append({"step": "index", "added": sorted(added), "kept": len(index), "restored": sorted(restored)})

    rc, text = run(compile_argv)
    if rc != 0:   # exit 6 = stale-locked beats (files written, but the film is not ready); 1 = refused
        return _no("compile", "COMPILE_FAILED", f"muse compile rc={rc}: {_tail(text)}", rc=rc)
    steps.append({"step": "compile", "finish_args": dict(fa), "finish_args_source": fa_src})

    try:
        items = AP._load_design_items(muse)
    except (OSError, ValueError) as exc:
        return _no("verify", "DESIGN_STILLS_INVALID", f"{type(exc).__name__}: {exc}")
    shots = _manifest_shots(muse)   # re-read: the compile moved first_frame_path and may have moved keys
    needs = derive_needs(shots, items)
    odd = needs_mismatch(shots, items)
    if odd:
        return _no("verify", "NEEDS_MISMATCH",
                   f"{len(odd)} shot(s) whose KF_<first shot> design item is not the scene plate of their keyframe_key "
                   f"(kf_id or kind differs; re-run lane-design plan): {', '.join(odd[:8])}", shots=odd)
    bad = unbound_shots(shots, needs, items, muse)
    if bad:
        return _no("verify", "FIRST_FRAME_UNBOUND",
                   f"{len(bad)} shot(s) have a manifest first_frame_path that is not their needs' design target "
                   f"(a stale binding in {index_path.name}?): {', '.join(bad[:8])}", shots=bad)

    doc = {**base, **{"film_root": str(film_root), "muse_film": str(muse)},
           "stills": list(items), "video": [str(s["shot_id"]) for s in shots], "needs": needs}
    why = _check_spec(doc)
    if why:
        return _no("spec", "SPEC_INVALID", why)
    data = _dump(doc)
    try:
        same = spec_path.is_file() and spec_path.read_bytes() == data
        if not same:
            _write_atomic(spec_path, data)
    except OSError as exc:
        return _no("spec", "ERROR", f"{type(exc).__name__}: {exc}")
    no_scene = [str(s["shot_id"]) for s in shots if str(s["shot_id"]) not in needs]
    return {"ok": True, "step": "done", "code": "OK", "film_id": fid, "film_root": str(film_root), "muse_film": str(muse),
            "spec_path": str(spec_path.resolve()), "spec_written": not same, "index_added": sorted(added),
            "index_restored": sorted(restored),
            "stills": len(items), "video": len(shots), "shots_without_scene_still": len(no_scene),
            "finish_args_source": fa_src, "steps": steps}, 0
