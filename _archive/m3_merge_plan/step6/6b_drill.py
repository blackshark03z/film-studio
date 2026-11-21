#!/usr/bin/env python3
"""Step 6b drill driver (scratch only). Runs against the runtime built under D:\\m3tmp_s6b\\rt from the scratch clone.

  python drill.py parity   -> clean check + B14 simulate run through build_lane_argv + parity (exit code of parity)
  python drill.py drills   -> the section 8 wrong-tree drills; every mutation is reverted; results in logs\\drill\\results.json

Never touches real Muse data: MUSE_DATA_DIR / halt / leases / AFP_STATE_DIR all live under D:\\m3tmp_s6b\\lane.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

S = Path(r"D:\m3tmp_s6b")
TAG = os.environ.get("DRILL_TAG", "studio-rt-drill-1")
RT = S / "rt"
CLONE = S / "clone"
MANIFEST = RT / f"{TAG}.runtime_manifest.json"
TREE = RT / TAG
VENV = RT / f"{TAG}.venv"
FIXTURE = S / "fixture"
LANE = S / "lane"
LOGS = S / "logs" / "drill"
DEV_SRC = Path(r"D:\AI FILM MAKER\wt-m3-6b\src")
DEV_PY = S / "venv" / "Scripts" / "python.exe"
BASELINE = Path(r"D:\AI FILM MAKER\AFP-stable\_archive\m3_merge_plan\step2\b14_custody\full")
PARITY = Path(r"D:\AI FILM MAKER\wt-m3-6b\tools\b14_parity.py")

sys.path.insert(0, str(CLONE / "src"))
from film_studio import runtime  # noqa: E402  (the clone's copy: the code under test)

LANE_ENV = {
    "MUSE_DATA_DIR": str(LANE / "data"),
    "MUSE_HALT_FILE": str(LANE / "data" / "muse_halt.json"),
    "MUSE_LEASES_FILE": str(LANE / "data" / "lane_leases.json"),
    "AFP_STATE_DIR": str(LANE / "afp"),
    "PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
    "TEMP": str(S / "tmp"), "TMP": str(S / "tmp"),
}
POOL_ARGS = ["videos", str(FIXTURE), "--simulate"]

# audit-hook wrapper: runs pool_runner exactly as `-m` would, and logs every open() of a decoy path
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


def run(argv, env, cwd, timeout=900):
    p = subprocess.run(argv, env=env, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout)
    return p


def first_line(text):
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()[:240]
    return ""


def launch(manifest=MANIFEST, mutate_env=None, mutate_argv=None, cwd=None, args=None):
    argv, env, tree_cwd = runtime.build_lane_argv(manifest, args or POOL_ARGS, LANE_ENV)
    if mutate_env:
        mutate_env(env)
    if mutate_argv:
        argv = mutate_argv(argv)
    p = run(argv, env, cwd or tree_cwd)
    return p


def do_check(manifest=MANIFEST, sha=None):
    cmd = [sys.executable, "-m", "film_studio.cli", "runtime", "check", str(manifest)]
    if sha:
        cmd += ["--manifest-sha256", sha]
    env = {**os.environ, "PYTHONPATH": str(CLONE / "src")}
    p = run(cmd, env, CLONE)
    try:
        out = json.loads(p.stdout)
        codes = sorted({e["code"] for e in out.get("errors", [])})
    except ValueError:
        codes = ["<unparsed>"]
    return {"exit": p.returncode, "codes": codes}


def child_summary(p):
    return {"exit": p.returncode, "stderr": first_line(p.stderr),
            "token": (first_line(p.stderr).split(":")[0] if p.returncode == 7 else "")}


def git(*a, cwd=TREE):
    return subprocess.run(["git", "-c", "user.name=drill", "-c", "user.email=drill@example.invalid", "-C", str(cwd), *a],
                          check=True, capture_output=True, text=True).stdout.strip()


def parity():
    LOGS.mkdir(parents=True, exist_ok=True)
    clean = do_check()
    print("check clean:", clean)
    for d in (LANE / "data", LANE / "afp"):
        d.mkdir(parents=True, exist_ok=True)
    argv, env, _ = runtime.build_lane_argv(MANIFEST, POOL_ARGS, LANE_ENV)
    p = run(argv, env, FIXTURE)  # cwd = fixture: shots_manifest.json holds bare file names (baseline README)
    (FIXTURE / "run_stdout.json").write_text(p.stdout, encoding="utf-8")
    (LOGS / "parity_run_stderr.txt").write_text(p.stderr, encoding="utf-8")
    print("pool_runner exit", p.returncode, "stderr:", first_line(p.stderr))
    r = subprocess.run([sys.executable, str(PARITY), str(BASELINE), str(FIXTURE), "--run-data-dir", str(LANE / "data"),
                        "--dump", str(LOGS / "parity")], capture_output=True, text=True)
    (LOGS / "parity_result.txt").write_text(r.stdout + r.stderr, encoding="utf-8")
    print("parity exit", r.returncode, first_line(r.stdout))
    for line in r.stdout.splitlines()[1:12]:
        print(line[:200])
    return r.returncode


def drills():
    LOGS.mkdir(parents=True, exist_ok=True)
    results = {}
    decoy = S / "decoy"
    if decoy.exists():
        shutil.rmtree(decoy)
    (decoy / "profiles").mkdir(parents=True)
    store = decoy / "accounts.json"
    store.write_text('[{"id": "decoy", "email": "decoy@example.invalid"}]', encoding="utf-8")
    before = store.read_bytes()
    audit_log = LOGS / "decoy_open_audit.log"
    audit_log.write_text("", encoding="utf-8")
    decoy_env = {"MUSE_DATA_DIR": str(decoy), "MUSE_HALT_FILE": str(decoy / "muse_halt.json"),
                 "MUSE_LEASES_FILE": str(decoy / "lane_leases.json")}

    def mark(name, **kw):
        results[name] = kw
        print(name, json.dumps(kw)[:300])

    assert do_check()["exit"] == 0, "runtime is not clean before the drills"

    # 1 modified file ---------------------------------------------------------------------------------------
    target = TREE / "src" / "muse_studio" / "pool_runner.py"
    orig = target.read_bytes()
    target.write_bytes(orig + b"\n# tamper\n")
    mark("1_modified_file", check=do_check(), child=child_summary(launch()))
    target.write_bytes(orig)
    assert do_check()["exit"] == 0

    # 2 tag remade (same commit) / moved (other commit) -------------------------------------------------------
    orig_tag = git("rev-parse", f"refs/tags/{TAG}")
    git("tag", "-d", TAG)
    git("tag", "-a", TAG, "-m", "remade")
    remade = do_check()
    git("tag", "-d", TAG)
    git("tag", "-a", TAG, "-m", "moved", f"{git('rev-parse', 'HEAD')}~1")
    moved = do_check()
    git("tag", "-d", TAG)
    git("update-ref", f"refs/tags/{TAG}", orig_tag)
    mark("2a_tag_remade_same_commit", check=remade, note="pre-spawn only: the child cannot see tags")
    mark("2b_tag_moved_other_commit", check=moved, note="pre-spawn only: the child cannot see tags")
    assert do_check()["exit"] == 0 and git("rev-parse", f"refs/tags/{TAG}") == orig_tag

    # 3 different interpreter ---------------------------------------------------------------------------------
    p = launch(mutate_argv=lambda a: [str(DEV_PY), *a[1:]])
    alt = json.loads(MANIFEST.read_text(encoding="utf-8"))
    alt["python_executable"] = str(DEV_PY)
    alt_path = S / "tmp" / "alt_interpreter.runtime_manifest.json"
    alt_path.write_text(json.dumps(alt, indent=2, sort_keys=True), encoding="utf-8")
    mark("3_other_interpreter", child=child_summary(p),
         check=do_check(alt_path, runtime.sha256_file(alt_path)))

    # 4 PYTHONPATH at the dev tree -----------------------------------------------------------------------------
    p = launch(mutate_env=lambda e: e.__setitem__("PYTHONPATH", str(DEV_SRC)))
    mark("4_pythonpath_dev_tree", child=child_summary(p))

    # 5 changed browser executable (pre-spawn) -----------------------------------------------------------------
    man = json.loads(MANIFEST.read_text(encoding="utf-8"))
    rel = sorted(man["browser_executables"])[0]
    exe = Path(man["browsers"]) / rel
    size = exe.stat().st_size
    with open(exe, "ab") as fh:
        fh.write(b"\0")
    mark("5_changed_browser_exe", check=do_check(), exe=rel, note="pre-spawn only: bootstrap does not read the browser")
    with open(exe, "r+b") as fh:
        fh.truncate(size)
    assert do_check()["exit"] == 0

    # 6 extra importable file ----------------------------------------------------------------------------------
    extra = TREE / "src" / "muse_studio" / "zz_extra_importable.py"
    extra.write_text("X = 1\n", encoding="utf-8")
    mark("6_extra_importable_file", check=do_check(), child=child_summary(launch()))
    extra.unlink()
    assert do_check()["exit"] == 0

    # 7 film-studio copy in site-packages ----------------------------------------------------------------------
    site = VENV / "Lib" / "site-packages"
    copies = []
    for name in ("film_studio", "muse_studio"):
        dst = site / name
        shutil.copytree(TREE / "src" / name, dst, ignore=shutil.ignore_patterns("__pycache__"))
        copies.append(dst)
    chk = do_check()
    child = launch(mutate_env=lambda e: e.pop("PYTHONPATH", None))  # the copy, not the tree, is what the child imports
    for dst in copies:
        shutil.rmtree(dst)
    mark("7_site_packages_copy", check=chk, child=child_summary(child))
    assert do_check()["exit"] == 0

    # 8 lane mode, manifest unset or wrong; decoy accounts store is never opened -------------------------------
    marks = "accounts|profiles|lane_leases|muse_halt|cookie"
    wrap = lambda a: [a[0], "-c", WRAPPER, str(audit_log), marks, *a[3:]]  # noqa: E731

    def mut_unset(e):
        e.pop("STUDIO_RUNTIME_MANIFEST", None)
        e.update(decoy_env)

    def mut_wrong_path(e):
        e["STUDIO_RUNTIME_MANIFEST"] = str(S / "tmp" / "no_such_manifest.json")
        e.update(decoy_env)

    other = json.loads(MANIFEST.read_text(encoding="utf-8"))
    other["tree"] = str(S / "elsewhere")
    wrong_manifest = S / "tmp" / "wrong_tree.runtime_manifest.json"
    wrong_manifest.write_text(json.dumps(other, indent=2, sort_keys=True), encoding="utf-8")

    def mut_wrong_tree(e):
        e["STUDIO_RUNTIME_MANIFEST"] = str(wrong_manifest)
        e.update(decoy_env)

    def mut_wrong_hash(e):
        bad = json.loads(MANIFEST.read_text(encoding="utf-8"))
        bad["source_sha256"] = "0" * 64
        path = S / "tmp" / "wrong_hash.runtime_manifest.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        e["STUDIO_RUNTIME_MANIFEST"] = str(path)
        e.update(decoy_env)

    for name, mut in (("8a_lane_manifest_unset", mut_unset), ("8b_lane_manifest_unreadable", mut_wrong_path),
                      ("8c_lane_manifest_wrong_tree", mut_wrong_tree), ("8d_lane_manifest_wrong_hash", mut_wrong_hash)):
        mark(name, child=child_summary(launch(mutate_env=mut, mutate_argv=wrap)))
    opened = [ln for ln in audit_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    tree_prefix = "open " + str(TREE).lower()
    source_hits = [ln for ln in opened if ln.lower().startswith(tree_prefix)]  # tracked source files whose NAME matches
    data_hits = [ln for ln in opened if ln not in source_hits]
    results["8_decoy_audit"] = {"data_path_opens": data_hits,
                                "source_file_name_matches_hashed_by_the_check": [ln.rsplit("\\", 1)[-1] for ln in source_hits],
                                "accounts_json_unchanged": store.read_bytes() == before}
    print("8_decoy_audit", results["8_decoy_audit"])
    assert do_check()["exit"] == 0
    (LOGS / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit({"parity": parity, "drills": drills}[sys.argv[1]]())
