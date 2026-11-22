#!/usr/bin/env python3
"""Round A2 copy of the M3 Step 6-live verification driver (new tag studio-rt-20261122-2, scratch root D:\m3tmp_6live\a2).

M3 Step 6-live verification driver (scratch data only; the REAL runtime is read-only).

  python -B 6live_drill.py setup     scratch clone + annotated tag + `studio runtime build` into D:\\m3tmp_6live\\rt
  python -B 6live_drill.py A_clone   section 8 wrong-tree drills (12 rows + decoy audit) on the scratch runtime (mutating)
  python -B 6live_drill.py A_real    the non-mutating rows (3, 4, 8a-8d + decoy audit) against the REAL runtime
  python -B 6live_drill.py B         gate H1 drills B1 (legacy halt), B2 (lane A halt stops lane B), B3 (missing marker)
  python -B 6live_drill.py C         B14 simulate through build_lane_argv from the REAL runtime + parity
  python -B 6live_drill.py D         final real-runtime check + `git status --porcelain` of the real tree
  python -B 6live_drill.py cleanup   remove D:\\m3tmp_6live\\clone, \\rt and \\lane_h1_fixture (mine)

Safety: every child env sets MUSE_DATA_DIR / MUSE_HALT_FILE / MUSE_LEASES_FILE / AFP_STATE_DIR / TEMP / TMP to scratch paths
under D:\\m3tmp_6live. No real Muse data path is ever named. All pool_runner runs are --simulate. Mutations touch only
D:\\m3tmp_6live\\rt (every mutated path is asserted to lie under it) and the scratch clone's tags.
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

MODE = sys.argv[1] if len(sys.argv) > 1 else ""

S = Path(r"D:\m3tmp_6live")
STEP6 = Path(r"D:\AI FILM MAKER\AFP-stable\_archive\round_a2")
RESULTS = STEP6 / "a2_drill_results.json"
LOGS = S / "logs" / "drill_a2"
W = S / "a2"  # Round A2: fresh mutable scratch root, earlier 6-live lane dirs untouched
TMP = S / "tmp" / "da2"
MERGE = Path(r"D:\AI FILM MAKER\wt-m3-merge")
MERGE_HEAD = "f00ca43d"
DEV_VENV = S / "venv"
DEV_PY = DEV_VENV / "Scripts" / "python.exe"
STUDIO = DEV_VENV / "Scripts" / "studio.exe"
PARITY = MERGE / "tools" / "b14_parity.py"
BASELINE = Path(r"D:\AI FILM MAKER\AFP-stable\_archive\m3_merge_plan\step2\b14_custody\full")
BASELINE_ROOT = r"C:\m3tmp\b14_plus"
FIXTURE = W / "fixture"  # Round A2: fresh copy, 6-live C run outputs excluded
FIXTURE_H1 = W / "lane_h1_fixture"  # copy used by the H1 drills so a halted/aborted run cannot touch the B14 fixture

TAG = "studio-rt-drill-a2-1"
CLONE = W / "clone"
RT = W / "rt"
S_MANIFEST = RT / f"{TAG}.runtime_manifest.json"
S_TREE = RT / TAG
S_VENV = RT / f"{TAG}.venv"

REAL_TAG = "studio-rt-20261122-2"
REAL_ROOT = Path(r"C:\film-work\_rt")
REAL_MANIFEST = REAL_ROOT / f"{REAL_TAG}.runtime_manifest.json"
REAL_SHA = "694769dd149c907ad654d33cc2b53449f0dc12a8425c5ef57dae172b10418cc4"
REAL_TREE = REAL_ROOT / REAL_TAG
REAL_PY = REAL_ROOT / f"{REAL_TAG}.venv" / "Scripts" / "python.exe"

# The code under test: the scratch clone for A_clone, the REAL runtime tree for everything else.
_SRC = CLONE / "src" if MODE in ("A_clone", "setup", "cleanup") else REAL_TREE / "src"
if MODE:
    sys.path.insert(0, str(_SRC))
    from film_studio import runtime  # noqa: E402

CLEAR_HALT_HINT = "clear the CAPTCHA / verification by hand on Muse, then rerun with --clear-halt"
POOL_ARGS = ["videos", str(FIXTURE), "--simulate"]
FORBIDDEN_MARKS = ("filmstudio", "muse-data", "moved_pre_m3", "d:\\muse", "d:/muse")


# ---------------------------------------------------------------------------------------------------------------
def under(path, root) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def scratch(path) -> Path:
    p = Path(path)
    assert under(p, S), f"not a scratch path: {p}"
    low = str(p).lower()
    assert not any(m in low for m in FORBIDDEN_MARKS), f"forbidden path: {p}"
    return p


def lane_env(base: Path, halt=None, leases=None, afp=None) -> dict:
    """Scratch lane env: <base>\\data (+ marker is the caller's job), <base>\\afp."""
    data = scratch(base / "data")
    env = {
        "MUSE_DATA_DIR": str(data),
        "MUSE_HALT_FILE": str(scratch(halt or data / "muse_halt.json")),
        "MUSE_LEASES_FILE": str(scratch(leases or data / "lane_leases.json")),
        "AFP_STATE_DIR": str(scratch(afp or base / "afp")),
        "PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "TEMP": str(TMP), "TMP": str(TMP),
    }
    return env


def write_marker(data: Path, note="scratch 6-live drill marker (not a real migration)") -> None:
    scratch(data).mkdir(parents=True, exist_ok=True)
    (data / "MIGRATED_FROM.json").write_text(json.dumps({"scratch": True, "note": note, "at": time.time()}), encoding="utf-8")


def base_env(real_localappdata=False) -> dict:
    env = dict(os.environ)
    for k in ("MUSE_DATA_DIR", "MUSE_HALT_FILE", "MUSE_LEASES_FILE", "AFP_STATE_DIR", "AFP_HALT_FILE", "PYTHONPATH",
              "STUDIO_RUNTIME_MANIFEST", "STUDIO_LANE_MODE"):
        env.pop(k, None)
    env.update({"TEMP": str(TMP), "TMP": str(TMP), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
    if not real_localappdata:
        la = TMP / "localappdata"
        la.mkdir(parents=True, exist_ok=True)
        env["LOCALAPPDATA"] = str(la)
    return env


def run(argv, env, cwd, log=None, timeout=900):
    p = subprocess.run([str(a) for a in argv], env=env, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    if log:
        (LOGS / f"{log}.out").write_text(p.stdout or "", encoding="utf-8")
        (LOGS / f"{log}.err").write_text(p.stderr or "", encoding="utf-8")
    return p


def first_line(text):
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()[:240]
    return ""


def child_summary(p):
    fl = first_line(p.stderr)
    return {"exit": p.returncode, "stderr": fl, "token": (fl.split(":")[0] if p.returncode == 7 else "")}


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(f"{p.relative_to(root).as_posix()}|{p.stat().st_size}\n".encode())
    return h.hexdigest()


def do_check(manifest, sha=None, log=None):
    cmd = [STUDIO, "runtime", "check", str(manifest)]
    if sha:
        cmd += ["--manifest-sha256", sha]
    p = run(cmd, base_env(), MERGE, log=log)
    try:
        out = json.loads(p.stdout)
        codes = sorted({e["code"] for e in out.get("errors", [])})
    except ValueError:
        codes = ["<unparsed>"]
    return {"exit": p.returncode, "codes": codes}


def save(key, value):
    LOGS.mkdir(parents=True, exist_ok=True)
    data = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    data[key] = value
    RESULTS.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def judge(rec, exp_codes=None, exp_child=None):
    why = []
    if exp_codes is not None:
        c = rec.get("check") or {}
        if c.get("exit") != 1 or set(c.get("codes", [])) != set(exp_codes):
            why.append(f"check {c} != exit 1 {sorted(exp_codes)}")
    if exp_child:
        ch = rec.get("child") or {}
        if ch.get("exit") != 7 or ch.get("token") != exp_child:
            why.append(f"child {ch.get('exit')}/{ch.get('token')} != 7/{exp_child}")
    rec["verdict"] = "FAIL" if why else "PASS"
    if why:
        rec["why"] = why
    return rec


def mark(results, name, rec, **exp):
    judge(rec, **exp)
    results[name] = rec
    print(name, rec["verdict"], json.dumps({k: v for k, v in rec.items() if k != "verdict"})[:260], flush=True)


def git(*a, cwd):
    return subprocess.run(["git", "-c", "user.name=drill", "-c", "user.email=drill@example.invalid", "-C", str(cwd), *a],
                          check=True, capture_output=True, text=True, env=base_env(True)).stdout.strip()


def rmtree_force(path: Path):
    def onerr(func, p, exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=onerr)


# audit-hook wrapper: runs pool_runner as `-m` would and logs every open() of a decoy path
WRAPPER = (
    "import os, runpy, sys\n"
    "log = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_APPEND)\n"
    "marks = tuple(m.lower() for m in sys.argv[2].split('|'))\n"
    "def hook(event, args):\n"
    "    if event == 'open' and args and isinstance(args[0], (str, bytes, os.PathLike)):\n"
    "        p = os.fsdecode(args[0]).lower()\n"
    "        if any(m in p for m in marks):\n"
    "            os.write(log, ('OPEN ' + p + '\\n').encode())\n"
    "sys.addaudithook(hook)\n"
    "sys.argv = ['pool_runner'] + sys.argv[3:]\n"
    "runpy.run_module('muse_studio.pool_runner', run_name='__main__', alter_sys=True)\n"
)


# ===============================================================================================================
def setup():
    LOGS.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    assert not CLONE.exists() and not RT.exists(), "scratch clone/rt already exist"
    head = git("rev-parse", "HEAD", cwd=MERGE)
    assert head.startswith(MERGE_HEAD), head
    p = subprocess.run(["git", "clone", str(MERGE), str(CLONE)], capture_output=True, text=True, env=base_env(True))
    assert p.returncode == 0, p.stderr[-300:]
    git("checkout", "--detach", head, cwd=CLONE)
    git("tag", "-a", TAG, "-m", "6-live scratch drill tag", head, cwd=CLONE)
    print("clone ok", git("rev-parse", "HEAD", cwd=CLONE), flush=True)
    t0 = time.time()
    p = run([STUDIO, "runtime", "build", TAG, "--root", RT, "--repo", CLONE, "--browsers-from", r"C:\m3tmp\pw-browsers"],
            base_env(True), MERGE, log="rtbuild", timeout=3000)
    print("build exit", p.returncode, f"{time.time() - t0:.0f}s", first_line(p.stdout), flush=True)
    clean = do_check(S_MANIFEST)
    save("setup", {"build_exit": p.returncode, "manifest": str(S_MANIFEST), "clean_check": clean,
                   "manifest_sha256": sha256_file(S_MANIFEST) if S_MANIFEST.exists() else None})
    return 0 if p.returncode == 0 and clean["exit"] == 0 else 1


# ===============================================================================================================
def _decoy(tag):
    d = scratch(W / f"lane_decoy_{tag}")
    if d.exists():
        rmtree_force(d)
    (d / "profiles").mkdir(parents=True)
    (d / "accounts.json").write_text('[{"id": "decoy", "email": "decoy@example.invalid"}]', encoding="utf-8")
    return d


def a_common(results, manifest, tree, lane_base, tag, sha_clean=None, mutating=True):
    """Rows 3, 4, 8a-8d and the decoy audit; also rows 1, 2, 5, 6, 7 when `mutating` (scratch runtime only)."""
    manifest, tree = Path(manifest), Path(tree)
    write_marker(lane_base / "data")
    (lane_base / "afp").mkdir(parents=True, exist_ok=True)
    proj = scratch(lane_base / "proj_empty")  # the child must exit 7 before it reads any project
    proj.mkdir(parents=True, exist_ok=True)
    pool_args = ["videos", str(proj), "--simulate"]
    LE = lane_env(lane_base)

    def launch(mutate_env=None, mutate_argv=None, man=manifest):
        argv, env, cwd = runtime.build_lane_argv(man, pool_args, LE)
        if mutate_env:
            mutate_env(env)
        if mutate_argv:
            argv = mutate_argv(argv)
        return run(argv, env, cwd, log=f"{tag}_child_{len(results)}")

    man = json.loads(manifest.read_text(encoding="utf-8"))
    assert do_check(manifest, sha_clean)["exit"] == 0, "runtime is not clean before the drills"
    results["clean_check"] = {"exit": 0, "codes": []}

    if mutating:
        assert under(tree, RT) and under(S_VENV, RT)
        # 1 modified file
        target = tree / "src" / "muse_studio" / "pool_runner.py"
        orig = target.read_bytes()
        try:
            target.write_bytes(orig + b"\n# tamper\n")
            mark(results, "1_modified_file", {"check": do_check(manifest), "child": child_summary(launch())},
                 exp_codes={"RUNTIME_SOURCE_HASH", "RUNTIME_TREE_DIRTY"}, exp_child="RUNTIME_MANIFEST_MISMATCH")
        finally:
            target.write_bytes(orig)
        assert do_check(manifest)["exit"] == 0

        # 2 tag remade (same commit) / moved (other commit); tags live in the SCRATCH clone only
        common = git("rev-parse", "--git-common-dir", cwd=tree)
        assert under(Path(common) if Path(common).is_absolute() else tree / common, CLONE), common
        orig_tag = git("rev-parse", f"refs/tags/{TAG}", cwd=tree)
        try:
            git("tag", "-d", TAG, cwd=tree)
            git("tag", "-a", TAG, "-m", "remade", cwd=tree)
            remade = do_check(manifest)
            git("tag", "-d", TAG, cwd=tree)
            git("tag", "-a", TAG, "-m", "moved", f"{git('rev-parse', 'HEAD', cwd=tree)}~1", cwd=tree)
            moved = do_check(manifest)
        finally:
            subprocess.run(["git", "-C", str(tree), "tag", "-d", TAG], capture_output=True, env=base_env(True))
            git("update-ref", f"refs/tags/{TAG}", orig_tag, cwd=tree)
        mark(results, "2a_tag_remade_same_commit", {"check": remade, "note": "pre-spawn only: the child cannot see tags"},
             exp_codes={"RUNTIME_TAG_MOVED"})
        mark(results, "2b_tag_moved_other_commit", {"check": moved, "note": "pre-spawn only: the child cannot see tags"},
             exp_codes={"RUNTIME_COMMIT_MISMATCH", "RUNTIME_TAG_MOVED"})
        assert do_check(manifest)["exit"] == 0 and git("rev-parse", f"refs/tags/{TAG}", cwd=tree) == orig_tag

    # 3 different interpreter (non-mutating: an edited COPY of the manifest in scratch)
    p = launch(mutate_argv=lambda a: [str(DEV_PY), *a[1:]])
    alt = dict(man)
    alt["python_executable"] = str(DEV_PY)
    alt_path = TMP / f"{tag}_alt_interpreter.runtime_manifest.json"
    alt_path.write_text(json.dumps(alt, indent=2, sort_keys=True), encoding="utf-8")
    mark(results, "3_other_interpreter", {"child": child_summary(p), "check": do_check(alt_path, runtime.sha256_file(alt_path))},
         exp_codes={"RUNTIME_INTERPRETER"}, exp_child="RUNTIME_MANIFEST_MISMATCH")

    # 4 PYTHONPATH at the dev tree
    p = launch(mutate_env=lambda e: e.__setitem__("PYTHONPATH", str(MERGE / "src")))
    mark(results, "4_pythonpath_dev_tree", {"child": child_summary(p)}, exp_child="RUNTIME_MANIFEST_MISMATCH")

    if mutating:
        # 5 changed browser executable (pre-spawn)
        rel = sorted(man["browser_executables"])[0]
        exe = Path(man["browsers"]) / rel
        assert under(exe, RT), f"browser exe is outside the scratch runtime: {exe}"
        size = exe.stat().st_size
        try:
            with open(exe, "ab") as fh:
                fh.write(b"\0")
            mark(results, "5_changed_browser_exe", {"check": do_check(manifest), "exe": rel,
                                                    "note": "pre-spawn only: bootstrap does not read the browser"},
                 exp_codes={"RUNTIME_BROWSER"})
        finally:
            with open(exe, "r+b") as fh:
                fh.truncate(size)
        assert do_check(manifest)["exit"] == 0

        # 6 extra importable file
        extra = tree / "src" / "muse_studio" / "zz_extra_importable.py"
        try:
            extra.write_text("X = 1\n", encoding="utf-8")
            mark(results, "6_extra_importable_file", {"check": do_check(manifest), "child": child_summary(launch())},
                 exp_codes={"RUNTIME_TREE_DIRTY", "RUNTIME_UNTRACKED_IMPORTABLE"}, exp_child="RUNTIME_MANIFEST_MISMATCH")
        finally:
            if extra.exists():
                extra.unlink()
        assert do_check(manifest)["exit"] == 0

        # 7 film-studio / muse copy in site-packages of the scratch venv
        site = S_VENV / "Lib" / "site-packages"
        copies = []
        try:
            for name in ("film_studio", "muse_studio"):
                dst = site / name
                shutil.copytree(tree / "src" / name, dst, ignore=shutil.ignore_patterns("__pycache__"))
                copies.append(dst)
            chk = do_check(manifest)
            child = launch(mutate_env=lambda e: e.pop("PYTHONPATH", None))
        finally:
            for dst in copies:
                if dst.exists():
                    rmtree_force(dst)
        mark(results, "7_site_packages_copy", {"check": chk, "child": child_summary(child)},
             exp_codes={"RUNTIME_VENV_FOREIGN_CODE"}, exp_child="RUNTIME_MANIFEST_MISMATCH")
        assert do_check(manifest)["exit"] == 0

    # 8 lane mode, manifest unset or wrong; the decoy accounts store is never opened
    decoy = _decoy(tag)
    store = decoy / "accounts.json"
    before = store.read_bytes()
    audit_log = LOGS / f"{tag}_decoy_open_audit.log"
    audit_log.write_text("", encoding="utf-8")
    decoy_env = {"MUSE_DATA_DIR": str(decoy), "MUSE_HALT_FILE": str(decoy / "muse_halt.json"),
                 "MUSE_LEASES_FILE": str(decoy / "lane_leases.json")}
    marks = "accounts|profiles|lane_leases|muse_halt|cookie|migrated_from"
    wrap = lambda a: [a[0], "-c", WRAPPER, str(audit_log), marks, *a[3:]]  # noqa: E731

    def mut_unset(e):
        e.pop("STUDIO_RUNTIME_MANIFEST", None)
        e.update(decoy_env)

    def mut_wrong_path(e):
        e["STUDIO_RUNTIME_MANIFEST"] = str(TMP / "no_such_manifest.json")
        e.update(decoy_env)

    other = dict(man)
    other["tree"] = str(W / "elsewhere")
    wrong_manifest = TMP / f"{tag}_wrong_tree.runtime_manifest.json"
    wrong_manifest.write_text(json.dumps(other, indent=2, sort_keys=True), encoding="utf-8")

    def mut_wrong_tree(e):
        e["STUDIO_RUNTIME_MANIFEST"] = str(wrong_manifest)
        e.update(decoy_env)

    bad = dict(man)
    bad["source_sha256"] = "0" * 64
    bad_path = TMP / f"{tag}_wrong_hash.runtime_manifest.json"
    bad_path.write_text(json.dumps(bad), encoding="utf-8")

    def mut_wrong_hash(e):
        e["STUDIO_RUNTIME_MANIFEST"] = str(bad_path)
        e.update(decoy_env)

    for name, mut, tok in (("8a_lane_manifest_unset", mut_unset, "RUNTIME_LANE_NO_MANIFEST"),
                           ("8b_lane_manifest_unreadable", mut_wrong_path, "RUNTIME_MANIFEST_MISMATCH"),
                           ("8c_lane_manifest_wrong_tree", mut_wrong_tree, "RUNTIME_MANIFEST_MISMATCH"),
                           ("8d_lane_manifest_wrong_hash", mut_wrong_hash, "RUNTIME_MANIFEST_MISMATCH")):
        mark(results, name, {"child": child_summary(launch(mutate_env=mut, mutate_argv=wrap))}, exp_child=tok)
    opened = [ln for ln in audit_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    tree_prefix = "open " + str(tree).lower()
    source_hits = [ln for ln in opened if ln.lower().startswith(tree_prefix)]
    data_hits = [ln for ln in opened if ln not in source_hits]
    rec = {"data_path_opens": data_hits,
           "source_file_name_matches_hashed_by_the_check": sorted({ln.rsplit("\\", 1)[-1] for ln in source_hits}),
           "accounts_json_unchanged": store.read_bytes() == before}
    rec["verdict"] = "PASS" if not data_hits and rec["accounts_json_unchanged"] else "FAIL"
    results["8_decoy_audit"] = rec
    print("8_decoy_audit", rec["verdict"], json.dumps(rec)[:300], flush=True)
    assert do_check(manifest, sha_clean)["exit"] == 0
    results["final_check"] = {"exit": 0}
    return results


def a_clone():
    LOGS.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    res = {}
    try:
        a_common(res, S_MANIFEST, S_TREE, W / "lane_a_clone", "aclone", mutating=True)
    finally:
        save("A_clone", res)
    return 0


def a_real():
    LOGS.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    res = {}
    try:
        a_common(res, REAL_MANIFEST, REAL_TREE, W / "lane_a_real", "areal", sha_clean=REAL_SHA, mutating=False)
    finally:
        save("A_real", res)
    return 0


# ===============================================================================================================
PUBLISH_SCRIPT = (
    "from muse_studio.core import send_halt\n"
    "send_halt.set_lane_id('laneA')\n"
    "info = send_halt.halt_info(RuntimeError('6-live B2 lane A drill halt'), 'drill_acc_a', 'drill_batch_a')\n"
    "print(send_halt.publish_halt(info))\n"
)


def b_drills():
    LOGS.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    res = {}
    if FIXTURE_H1.exists():
        rmtree_force(scratch(FIXTURE_H1))  # mine: a copy of the fixture; a simulate run writes into it
    if True:
        shutil.copytree(FIXTURE, FIXTURE_H1, ignore=shutil.ignore_patterns("__pycache__"))
    fixture_before = tree_digest(FIXTURE)
    res["fixture_digest_before"] = fixture_before
    assert do_check(REAL_MANIFEST, REAL_SHA)["exit"] == 0, "real runtime check not ok"
    args = ["videos", str(FIXTURE_H1), "--simulate"]

    def lane_run(env, tag):
        argv, cenv, _ = runtime.build_lane_argv(REAL_MANIFEST, args, env)
        assert argv[0] == str(runtime_python()), argv[0]
        return run(argv, cenv, FIXTURE_H1, log=tag)

    # ---- B1 legacy-path halt carried over by the move -------------------------------------------------------
    h = scratch(W / "lane_h1_legacy")
    assert not h.exists(), "lane_h1_legacy exists from an earlier run"
    legacy = h / "data"
    legacy.mkdir(parents=True)
    halt = {"reason": "BLOCKED", "account_id": "drill_acc_legacy", "batch_id": "drill_batch_legacy",
            "at": "2026-11-22T00:00:00Z", "detail": "6-live B1 planted legacy halt", "clear_with": CLEAR_HALT_HINT}
    (legacy / "muse_halt.json").write_text(json.dumps(halt, indent=2), encoding="utf-8")
    (legacy / "lane_leases.json").write_text(json.dumps({"version": 1, "leases": {}, "projects": {}}), encoding="utf-8")
    src_sha = sha256_file(legacy / "muse_halt.json")
    newdata = h / "newdata"
    menv = base_env()
    menv["AFP_STATE_DIR"] = str(scratch(h / "afp_migrate"))
    mig = {}
    for label, extra in (("dry_run", ["--dry-run"]), ("real", [])):
        p = run([STUDIO, "data", "migrate", "--source", legacy, "--dest", newdata, *extra], menv, MERGE, log=f"b1_migrate_{label}")
        mig[label] = {"exit": p.returncode, "last": [ln for ln in (p.stdout or "").splitlines() if ln.strip()][-3:]}
        print("B1 migrate", label, p.returncode, flush=True)
    backup = h / "data.MOVED_PRE_M3"
    dest_halt = newdata / "muse_halt.json"
    rec = {"migrate": mig, "halt_sha256_source_before": src_sha,
           "halt_sha256_backup": sha256_file(backup / "muse_halt.json") if (backup / "muse_halt.json").exists() else None,
           "halt_sha256_dest": sha256_file(dest_halt) if dest_halt.exists() else None}
    rec["halt_sha_equal"] = rec["halt_sha256_source_before"] == rec["halt_sha256_backup"] == rec["halt_sha256_dest"]
    marker = newdata / "MIGRATED_FROM.json"
    rec["marker_present"] = marker.is_file()
    if rec["marker_present"]:
        try:
            m = json.loads(marker.read_text(encoding="utf-8"))
            rec["marker_halt_sha256"] = json.dumps(m.get("files", {}).get("muse_halt.json"))[:100]
        except ValueError:
            pass
    if mig["real"]["exit"] == 0 and dest_halt.exists():
        env = lane_env(h / "x", halt=dest_halt, leases=newdata / "lane_leases.json", afp=h / "afp")
        env["MUSE_DATA_DIR"] = str(newdata)
        p = lane_run(env, "b1_pool_runner")
        rec["child"] = {"exit": p.returncode, "stderr": first_line(p.stderr)}
        rec["halt_sha256_after_run"] = sha256_file(dest_halt)
        rec["simulate_halt_evidence"] = halt_evidence(p)
        rec["gate_probe"] = gate_probe(env, "b1")
        ok = p.returncode == 4 and rec["halt_sha_equal"] and rec["halt_sha256_after_run"] == src_sha
    else:
        ok = False
        rec["note"] = "migrate did not succeed; pool_runner not launched"
    rec["verdict"] = "PASS" if ok else "FAIL"  # literal brief: exit 4 under --simulate
    ev = rec.get("simulate_halt_evidence") or {}
    gp = rec.get("gate_probe") or {}
    rec["halt_visible_at_new_path"] = bool(rec.get("halt_sha_equal") and ev.get("halt_file_reported")
                                           and gp.get("send_stop_reason") == "BLOCKED")
    res["B1_legacy_halt"] = rec
    print("B1", rec["verdict"], json.dumps({k: v for k, v in rec.items() if k != "migrate"})[:300], flush=True)

    # ---- B2 lane A halt stops lane B ------------------------------------------------------------------------
    shared = scratch(W / "lane_b2_shared")
    if shared.exists():
        rmtree_force(shared)
    shared.mkdir(parents=True)
    shared_halt = shared / "muse_halt.json"
    a_base, b_base = W / "lane_b2a", W / "lane_b2b"
    for b in (a_base, b_base):
        if b.exists():
            rmtree_force(scratch(b))
        write_marker(b / "data")
        (b / "afp").mkdir(parents=True)
    env_a = lane_env(a_base, halt=shared_halt)
    env_b = lane_env(b_base, halt=shared_halt)
    pub_env = {**base_env(), **{k: v for k, v in env_a.items() if k not in ("PATH", "SYSTEMROOT")},
               "PYTHONPATH": str(REAL_TREE / "src")}
    p = run([REAL_PY, "-B", "-c", PUBLISH_SCRIPT], pub_env, shared, log="b2_publish")
    rec = {"publish": {"exit": p.returncode, "status": first_line(p.stdout), "stderr": first_line(p.stderr)},
           "halt_exists": shared_halt.exists()}
    rec["halt_sha256"] = sha256_file(shared_halt) if shared_halt.exists() else None
    rec["lane_a_halt_pending_markers"] = sorted(x.name for x in (a_base / "afp" / "halt_pending").glob("*")) \
        if (a_base / "afp" / "halt_pending").exists() else []
    rec["b_with_lane_flag"] = None
    p = lane_run_with_lane(env_b, args + ["--lane", "laneB"], "b2_lane_b")
    rec["b_with_lane_flag"] = {"exit": p.returncode, "stderr": first_line(p.stderr)}
    p2 = lane_run(env_b, "b2_lane_b_nolane")
    rec["b_without_lane_flag"] = {"exit": p2.returncode, "stderr": first_line(p2.stderr)}
    rec["halt_sha256_after"] = sha256_file(shared_halt) if shared_halt.exists() else None
    rec["b_with_lane_flag"]["simulate_halt_evidence"] = halt_evidence(p)
    rec["b_without_lane_flag"]["simulate_halt_evidence"] = halt_evidence(p2)
    rec["b_gate_probe"] = gate_probe(env_b, "b2")
    ok = (rec["publish"]["exit"] == 0 and rec["publish"]["status"] == "PUBLISHED" and rec["halt_exists"]
          and rec["b_with_lane_flag"]["exit"] == 4 and rec["halt_sha256_after"] == rec["halt_sha256"])
    rec["verdict"] = "PASS" if ok else "FAIL"  # literal brief: exit 4 under --simulate
    gp = rec["b_gate_probe"]
    rec["halt_visible_to_lane_b"] = bool(rec["b_with_lane_flag"]["simulate_halt_evidence"].get("halt_file_reported")
                                         and rec["b_without_lane_flag"]["simulate_halt_evidence"].get("halt_file_reported")
                                         and gp.get("send_stop_reason") == "BLOCKED")
    res["B2_lane_a_halt_stops_lane_b"] = rec
    print("B2", rec["verdict"], json.dumps(rec)[:400], flush=True)

    # ---- B3 missing marker -----------------------------------------------------------------------------------
    b3 = W / "lane_b3"
    if b3.exists():
        rmtree_force(scratch(b3))
    b3.mkdir()
    rec = {}
    # (i) data dir and afp dir do not exist at all
    env = lane_env(b3 / "absent")
    p = lane_run(env, "b3_absent")
    rec["absent_dir"] = {"exit": p.returncode, "stderr": first_line(p.stderr),
                         "token": first_line(p.stderr).split(":")[0],
                         "data_created": (b3 / "absent" / "data").exists(), "afp_created": (b3 / "absent" / "afp").exists()}
    # (ii) data dir exists with a sentinel but no MIGRATED_FROM.json
    pre = b3 / "present" / "data"
    pre.mkdir(parents=True)
    (pre / "sentinel.txt").write_text("sentinel", encoding="utf-8")
    snap = {x.name: sha256_file(x) for x in pre.iterdir()}
    env = lane_env(b3 / "present")
    p = lane_run(env, "b3_present")
    after = {x.name: sha256_file(x) for x in pre.iterdir()}
    rec["present_dir_no_marker"] = {"exit": p.returncode, "stderr": first_line(p.stderr),
                                    "token": first_line(p.stderr).split(":")[0], "listing_unchanged": snap == after,
                                    "afp_created": (b3 / "present" / "afp").exists()}
    ok = all(v["exit"] == 7 and v["token"] == "RUNTIME_DATA_NOT_MIGRATED" for v in rec.values()) \
        and not rec["absent_dir"]["data_created"] and not rec["absent_dir"]["afp_created"] \
        and rec["present_dir_no_marker"]["listing_unchanged"] and not rec["present_dir_no_marker"]["afp_created"]
    rec["verdict"] = "PASS" if ok else "FAIL"
    res["B3_missing_marker"] = rec
    print("B3", rec["verdict"], json.dumps(rec)[:400], flush=True)

    res["fixture_untouched"] = tree_digest(FIXTURE) == fixture_before
    save("B", res)
    return 0


def halt_evidence(p):
    """What a --simulate run reports about the halt: `halt_file` in the result JSON (reported, not enforced: the engine's
    _halt_gate returns None for a dry run, parallel_pool_engine.py:454-456)."""
    try:
        res = json.loads(p.stdout)
    except ValueError:
        return {"stdout_json": False}
    hf = res.get("halt_file") or {}
    return {"status": res.get("status"), "halt_file_reported": bool(hf), "halt_file_reason": hf.get("reason"),
            "halt_file_detail": hf.get("detail"), "halted_key": "halted" in res}


def gate_probe(env_dict, tag):
    """The machine-wide stop every non-simulate send gate reads (`send_halt.send_stop`), asked from the REAL runtime
    interpreter with the lane's env. No pool_runner, no send."""
    script = "import json\nfrom muse_studio.core import send_halt\nprint(json.dumps(send_halt.send_stop()))\n"
    penv = {**base_env(), **{k: v for k, v in env_dict.items() if k not in ("PATH", "SYSTEMROOT")},
            "PYTHONPATH": str(REAL_TREE / "src")}
    p = run([REAL_PY, "-B", "-c", script], penv, S, log=f"{tag}_gate_probe")
    try:
        rec = json.loads(p.stdout)
    except ValueError:
        return {"exit": p.returncode, "parsed": False, "stderr": first_line(p.stderr)}
    return {"exit": p.returncode, "send_stop_reason": (rec or {}).get("reason"), "send_stop_signal": (rec or {}).get("signal"),
            "send_stop_detail": (rec or {}).get("detail")}


def runtime_python():
    return Path(json.loads(REAL_MANIFEST.read_text(encoding="utf-8"))["python_executable"])


def lane_run_with_lane(env, args, tag):
    argv, cenv, _ = runtime.build_lane_argv(REAL_MANIFEST, args, env)
    return run(argv, cenv, FIXTURE_H1, log=tag)


# ===============================================================================================================
def c_parity():
    LOGS.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    res = {}
    for stale in ("BATCHES_V2", "run_stdout.json", "verified_clips", "qc_audit_report.json"):
        assert not (FIXTURE / stale).exists(), f"fixture is not fresh: {stale}"
    imgs = {x: sha256_file(FIXTURE / x) for x in ("shot01_after_tag_fadeout.png", "shot02_after_tag_fadeout.png",
                                                 "officer_craig_anchor.png", "todd_wilson_anchor.png")}
    want = {}
    for line in (BASELINE / "supplement_images.sha256").read_text(encoding="utf-8").splitlines():
        if line.strip():
            digest, name = line.split(" *", 1)
            want[name.strip()] = digest
    res["fixture_supplement_images_match_baseline"] = imgs == want
    res["fixture_digest"] = tree_digest(FIXTURE)
    assert imgs == want, "fixture supplement images differ from the baseline sha256 list"
    lane = W / "lane"
    assert not (lane / "data").exists() or not any(x.name != "MIGRATED_FROM.json" for x in (lane / "data").iterdir())
    write_marker(lane / "data")
    (lane / "afp").mkdir(parents=True, exist_ok=True)
    chk = do_check(REAL_MANIFEST, REAL_SHA, log="c_check_before")
    res["check_before"] = chk
    assert chk["exit"] == 0
    env = lane_env(lane)
    argv, cenv, _ = runtime.build_lane_argv(REAL_MANIFEST, ["videos", str(FIXTURE), "--simulate"], env)
    t0 = time.time()
    p = run(argv, cenv, FIXTURE, log="c_pool_runner")  # cwd = fixture: shots_manifest.json holds bare file names
    (FIXTURE / "run_stdout.json").write_text(p.stdout, encoding="utf-8")
    status = ""
    try:
        status = json.loads(p.stdout).get("status", "")
    except ValueError:
        pass
    res["run"] = {"exit": p.returncode, "status": status, "seconds": round(time.time() - t0),
                  "stderr": first_line(p.stderr),
                  "passed_line": [ln.strip()[:160] for ln in (p.stdout or "").splitlines() if "passed" in ln.lower()][:3]}
    print("pool_runner", res["run"], flush=True)
    r = run([DEV_PY, "-B", PARITY, BASELINE, FIXTURE, "--baseline-root", BASELINE_ROOT, "--run-data-dir", lane / "data",
             "--dump", LOGS / "parity"], base_env(), MERGE, log="c_parity")
    first = first_line(r.stdout)
    res["parity"] = {"exit": r.returncode, "line": first}
    res["verdict"] = "PASS" if (p.returncode == 1 and r.returncode == 0 and
                                first == "B14_PARITY_OK: 21 children, 8 batches, 448 fields identical") else "FAIL"
    print("parity", res["parity"], res["verdict"], flush=True)
    save("C", res)
    return 0


# ===============================================================================================================
def d_final():
    res = {"manifest_sha256": sha256_file(REAL_MANIFEST)}
    res["manifest_sha_equal"] = res["manifest_sha256"] == REAL_SHA
    res["check"] = do_check(REAL_MANIFEST, REAL_SHA, log="d_check_final")
    st = subprocess.run(["git", "-C", str(REAL_TREE), "status", "--porcelain"], capture_output=True, text=True,
                        env=base_env(True))
    res["git_status_porcelain"] = [ln for ln in st.stdout.splitlines() if ln.strip()]
    res["git_status_exit"] = st.returncode
    res["pycache_dirs_in_tree"] = len(list(REAL_TREE.rglob("__pycache__")))
    res["verdict"] = "PASS" if (res["check"]["exit"] == 0 and res["manifest_sha_equal"] and not res["git_status_porcelain"]
                                and st.returncode == 0) else "FAIL"
    print("D", json.dumps(res), flush=True)
    save("D", res)
    return 0


def cleanup():
    for p in (CLONE, RT, FIXTURE_H1):
        p = scratch(p)
        assert p.name in ("clone", "rt", "lane_h1_fixture") and p.parent == W
        if p.exists():
            rmtree_force(p)
            print("removed", p, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit({"setup": setup, "A_clone": a_clone, "A_real": a_real, "B": b_drills, "C": c_parity, "D": d_final,
              "cleanup": cleanup}[MODE]())
