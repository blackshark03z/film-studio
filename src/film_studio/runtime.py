"""Runtime-tree fingerprint, build, check and lane-launch helpers (M3 plan section 8). Stdlib only.

The hashing algorithm is duplicated in `muse_studio/_runtime_bootstrap.py` (that module may not import this
package); a test asserts both give the same hash on the same tree. Keep the two in lockstep.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

SOURCE_ROOTS = ("src", "pyproject.toml", "constraints")
_IMPORTABLE_SUFFIXES = (".py", ".pyd", ".dll")
_MISSING = "<missing>"


def _tracked_files(tree: Path, commit: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(tree), "ls-tree", "-r", "-z", "--full-tree", commit, "--",
         "src/", "pyproject.toml", "constraints/"],
        check=True, capture_output=True,
    ).stdout
    paths = []
    for rec in out.split(b"\0"):
        if not rec:
            continue
        meta, _, name = rec.partition(b"\t")
        if meta.split()[1:2] != [b"blob"]:
            continue
        paths.append(name.decode("utf-8"))
    return sorted(paths)


def source_sha256(tree: Path, commit: str) -> str:
    """sha256 over sorted (path, file sha256) of the tracked files of `commit`; the file bytes come from the working tree."""
    tree = Path(tree)
    digest = hashlib.sha256()
    for rel in _tracked_files(tree, commit):
        try:
            file_hash = hashlib.sha256((tree / rel).read_bytes()).hexdigest()
        except OSError:
            file_hash = _MISSING
        digest.update(rel.encode("utf-8") + b"\0" + file_hash.encode("ascii") + b"\n")
    return digest.hexdigest()


def untracked_importables(tree: Path, commit: str) -> list[str]:
    """`.py/.pyd/.dll` files inside the source roots that are not tracked by `commit` (`__pycache__` excluded)."""
    tree = Path(tree)
    tracked = set(_tracked_files(tree, commit))
    found = []
    for root in ("src", "constraints"):
        base = tree / root
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in _IMPORTABLE_SUFFIXES:
                continue
            rel = path.relative_to(tree)
            if "__pycache__" in rel.parts:
                continue
            posix = rel.as_posix()
            if posix not in tracked:
                found.append(posix)
    return sorted(found)


# --- runtime build / check / launch (M3 step 6b) ----------------------------------------------------------------

RUNTIME_ROOT_ENV = "STUDIO_RUNTIME_ROOT"
DEFAULT_RUNTIME_ROOT = r"D:\film-work\_rt"  # C: is nearly full; runtimes live on D: since tag -5
STABLE_POINTER_FILENAME = "stable_runtime.json"
STABLE_WORKSPACE_ENV = "STUDIO_STABLE_WORKSPACE"
DEFAULT_STABLE_WORKSPACE = r"D:\FilmStudio-Stable"
PINNED_PYTHON = "3.11"
MANIFEST_SCHEMA = 1
MANIFEST_SUFFIX = ".runtime_manifest.json"
MANIFEST_HASH_SUFFIX = ".runtime_manifest.sha256"
DEFAULT_KEEP_TAGS = 2   # L59: runtime tags kept on disk (newest N) besides any tag a QUEUED/ADMITTED job still names
JOBS_DB_FILENAME = "studio_jobs.sqlite3"
TAG_RE = re.compile(r"^studio-rt-[A-Za-z0-9][A-Za-z0-9.]*(-[A-Za-z0-9.]+)*$")
_OUR_TOP_LEVEL = ("film_studio", "film_pipeline", "muse_studio", "studio_face")
_OUR_DIST_NAMES = ("film-studio", "film-pipeline", "muse-studio")
_BROWSER_EXE_NAMES = ("chrome-headless-shell.exe", "chrome.exe", "chrome-headless-shell", "chrome")
# Names that must never exist in a runtime tree (the data side lives in MUSE_DATA_DIR).
_FORBIDDEN_DIRS = ("profiles",)
_FORBIDDEN_FILE_RE = re.compile(
    r"^(\.env(\..*)?|accounts\.json.*|muse_halt\.json.*|lane_leases\.json.*|cookies?(\.json|\.sqlite|\.txt)?|"
    r"storage_state.*\.json)$", re.IGNORECASE)
# Environment a lane child may inherit from its supervisor (never PYTHONPATH, PYTHONHOME, STUDIO_*, ...).
_ENV_PASSTHROUGH = ("PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE",
                    "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "HOME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")
_LANE_PATH_ENV = ("MUSE_DATA_DIR", "MUSE_HALT_FILE", "MUSE_LEASES_FILE", "AFP_STATE_DIR")


class RuntimeFault(Exception):
    """A runtime build/check/launch refusal. `code` is a stable token, `detail` a short reason."""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def runtime_root(root: "str | Path | None" = None) -> Path:
    raw = str(root) if root else os.environ.get(RUNTIME_ROOT_ENV, "").strip() or DEFAULT_RUNTIME_ROOT
    return Path(raw)


def layout(root: Path, tag: str) -> dict:
    root = Path(root)
    return {"tree": root / tag, "venv": root / f"{tag}.venv", "browsers": root / f"{tag}.browsers",
            "manifest": root / f"{tag}{MANIFEST_SUFFIX}", "manifest_sha256": root / f"{tag}{MANIFEST_HASH_SUFFIX}"}


def venv_python(venv: Path) -> Path:
    return Path(venv) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _git(tree: "Path | str", *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8")
    if check and proc.returncode != 0:
        raise RuntimeFault("RUNTIME_GIT_FAILED", f"git {' '.join(args)}: {proc.stderr.strip()[:200]}")
    return proc.stdout.strip()


_FREEZE_SCRIPT = (
    "import importlib.metadata as m, sys, sysconfig\n"
    "rows = sorted({(d.metadata['Name'] or '').lower().replace('_', '-') + '==' + (d.version or '') "
    "for d in m.distributions() if d.metadata['Name']})\n"
    "sys.stdout.write('\\n'.join(rows) + '\\n#SITE\\n' + sysconfig.get_paths()['purelib'])\n"
)
_INTERP_SCRIPT = (
    "import json, platform, sys\n"
    "print(json.dumps({'version': platform.python_version(), 'executable': sys.executable, "
    "'base_executable': getattr(sys, '_base_executable', sys.executable)}))\n"
)


def _clean_child_env() -> dict:
    env = {k: os.environ[k] for k in _ENV_PASSTHROUGH if os.environ.get(k)}
    if os.environ.get("MUSE_HALT_FILE"):  # the one machine-wide halt reaches every child (M3 plan section 1.4)
        env["MUSE_HALT_FILE"] = os.environ["MUSE_HALT_FILE"]
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def venv_freeze(venv: Path) -> tuple:
    """(sorted `name==version` lines of the venv, its site-packages dir). Same content as `pip freeze` for the pinned
    dependencies, without needing pip in a uv-made venv."""
    py = venv_python(venv)
    proc = subprocess.run([str(py), "-I", "-c", _FREEZE_SCRIPT], capture_output=True, text=True, encoding="utf-8",
                          env=_clean_child_env())
    if proc.returncode != 0:
        raise RuntimeFault("RUNTIME_VENV_UNREADABLE", f"cannot list the venv packages: {proc.stderr.strip()[:200]}")
    body, _, site = proc.stdout.partition("\n#SITE\n")
    return [ln for ln in body.split("\n") if ln], Path(site.strip())


def venv_fingerprint(freeze_lines: list) -> str:
    return hashlib.sha256(("\n".join(sorted(freeze_lines)) + "\n").encode("utf-8")).hexdigest()


def venv_foreign_problems(freeze_lines: list, site_packages: Path) -> list:
    """Our own code must not be installed in the runtime venv: no distribution, no editable hook, no copy."""
    problems = []
    for line in freeze_lines:
        if line.split("==")[0] in _OUR_DIST_NAMES:
            problems.append(f"distribution {line} is installed in the venv")
    if site_packages.is_dir():
        for child in sorted(site_packages.iterdir()):
            low = child.name.lower()
            stem = low.split(".")[0].split("-")[0]
            if stem in _OUR_TOP_LEVEL:
                problems.append(f"{child.name} sits in site-packages")
            elif low.startswith("__editable__") or low.endswith(".egg-link"):
                problems.append(f"{child.name} is an editable hook in site-packages")
    return sorted(set(problems))


def interpreter_info(venv: Path) -> dict:
    py = venv_python(venv)
    proc = subprocess.run([str(py), "-I", "-c", _INTERP_SCRIPT], capture_output=True, text=True, encoding="utf-8",
                          env=_clean_child_env())
    if proc.returncode != 0:
        raise RuntimeFault("RUNTIME_INTERPRETER", f"cannot run {py}: {proc.stderr.strip()[:200]}")
    return json.loads(proc.stdout)


def browser_executables(browsers: Path) -> dict:
    """{relative posix path: sha256} of the bundled Chromium executables under a Playwright browsers dir."""
    found = {}
    browsers = Path(browsers)
    for top in sorted(browsers.glob("chromium*-*")):
        for path in top.rglob("*"):
            if path.is_file() and path.name in _BROWSER_EXE_NAMES and len(path.relative_to(top).parts) <= 2:
                found[path.relative_to(browsers).as_posix()] = sha256_file(path)
    return found


def tree_forbidden_problems(tree: Path) -> list:
    """No data dir, `.env`, cookie, accounts, halt or lease file anywhere in the runtime tree."""
    problems = []
    tree = Path(tree)
    for dirpath, dirnames, filenames in os.walk(tree):
        rel_dir = Path(dirpath).relative_to(tree)
        if ".git" in dirnames:
            dirnames.remove(".git")
        for d in dirnames:
            if d in _FORBIDDEN_DIRS or (d == "data" and not rel_dir.parts):
                problems.append((rel_dir / d).as_posix())
        for name in filenames:
            if _FORBIDDEN_FILE_RE.match(name):
                problems.append((rel_dir / name).as_posix())
    return sorted(problems)


def allowlist_problems(allow: Path) -> list:
    """Rows of `tools/secret_scan_allow.txt` (`path|rule|reason`) the runtime build accepts: three non-empty fields, an
    EXACT path (no glob characters) and an exact rule (no `*`). One reviewed row per hit, never a pattern."""
    try:
        raw = Path(allow).read_text(encoding="utf-8")
    except OSError as exc:
        return [f"cannot read {allow}: {type(exc).__name__}"]
    problems = []
    for n, line in enumerate(raw.splitlines(), 1):
        row = line.strip()
        if not row or row.startswith("#"):
            continue
        parts = [x.strip() for x in row.split("|", 2)]
        if len(parts) != 3 or not all(parts):
            problems.append(f"allowlist line {n}: expected `path|rule|reason`, all three non-empty (a reason is required)")
        elif any(ch in parts[0] for ch in "*?[") or parts[1] == "*":
            problems.append(f"allowlist line {n}: the path and the rule must be exact (no glob, no `*`)")
    return problems


def scanner_problems(tree: Path) -> tuple:
    """Run the repo's own secret scanner over the whole tree. Returns (problems, summary). EVERY hit is a problem unless
    its exact (path, rule) is a reviewed row of `tools/secret_scan_allow.txt` (the scanner then reports it as allowed);
    no rule and no path is ignored."""
    tree = Path(tree)
    scanner = tree / "tools" / "secret_scan.py"
    if not scanner.is_file():
        return [f"{scanner} not found"], {}
    allow = tree / "tools" / "secret_scan_allow.txt"
    if allow.is_file():
        bad = allowlist_problems(allow)
        if bad:
            return bad, {}
    cmd = [sys.executable, str(scanner), "--tree", str(tree)] + (["--allow", str(allow)] if allow.is_file() else [])
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode not in (0, 1):
        return [f"scanner failed (exit {proc.returncode}): {proc.stderr.strip()[:160]}"], {}
    problems = []
    for line in proc.stdout.splitlines():
        parts = [p.strip() for p in line.split(" | ")]
        if len(parts) >= 4 and parts[1] == "tree":
            problems.append(f"{parts[0]} [{parts[2]}]")
    if proc.returncode == 1 and not problems:
        problems.append("the scanner reported hits that could not be read from its output")
    allowed = re.search(r"(\d+) allowed", proc.stdout.splitlines()[0] if proc.stdout else "")
    return problems, {"hits_failed": len(problems), "hits_allowed": int(allowed.group(1)) if allowed else 0}


def _manifest_dict(path: Path) -> dict:
    try:
        manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeFault("RUNTIME_MANIFEST_UNREADABLE", f"cannot read {path}: {exc}")
    if not isinstance(manifest, dict):
        raise RuntimeFault("RUNTIME_MANIFEST_UNREADABLE", f"{path} is not a JSON object")
    return manifest


_NEEDED_FIELDS = ("tag", "tag_object_id", "commit", "root_tree_id", "tree", "venv", "source_sha256", "python_executable",
                  "python_version", "python_exe_sha256", "venv_fingerprint", "browsers", "browser_revision",
                  "browser_exe_sha256", "browser_executables")


def check(manifest_path: "Path | str", expected_manifest_sha256: "str | None" = None) -> list:
    """Section 8 "before spawn" checks. Returns a list of `{"code", "detail"}` problems (empty = pass); a mismatch never
    raises. The manifest hash is compared with `expected_manifest_sha256`, else with the sidecar written at build."""
    manifest_path = Path(manifest_path)
    problems: list = []

    def bad(code: str, detail: str) -> None:
        problems.append({"code": code, "detail": detail})

    try:
        manifest = _manifest_dict(manifest_path)
    except RuntimeFault as exc:
        return [{"code": exc.code, "detail": exc.detail}]
    actual_hash = sha256_file(manifest_path)
    expected = expected_manifest_sha256
    if not expected:
        sidecar = manifest_path.with_name(manifest_path.name[: -len(".json")] + ".sha256")
        expected = sidecar.read_text(encoding="utf-8").split()[0] if sidecar.is_file() else None
    if not expected:
        bad("RUNTIME_MANIFEST_HASH", "no recorded manifest sha256 (pass --manifest-sha256 or keep the build sidecar)")
    elif actual_hash != expected.lower():
        bad("RUNTIME_MANIFEST_HASH", f"manifest sha256 {actual_hash} != recorded {expected}")

    missing = [k for k in _NEEDED_FIELDS if not manifest.get(k)]
    if missing:
        bad("RUNTIME_MANIFEST_INCOMPLETE", "manifest lacks " + ", ".join(missing))
        return problems
    tree, venv = Path(manifest["tree"]), Path(manifest["venv"])
    commit, tag = manifest["commit"], manifest["tag"]

    if not (tree / ".git").exists():
        bad("RUNTIME_TREE_MISSING", f"{tree} is not a git worktree")
        return problems
    tag_id = _git(tree, "rev-parse", "--verify", "-q", f"refs/tags/{tag}", check=False)
    if tag_id != manifest["tag_object_id"]:
        bad("RUNTIME_TAG_MOVED", f"tag {tag} is {tag_id or '<absent>'}, manifest has {manifest['tag_object_id']}")
    if _git(tree, "rev-parse", "--verify", "-q", f"refs/tags/{tag}^{{commit}}", check=False) != commit:
        bad("RUNTIME_COMMIT_MISMATCH", f"tag {tag} does not point at commit {commit}")
    head = _git(tree, "rev-parse", "HEAD", check=False)
    if head != commit:
        bad("RUNTIME_COMMIT_MISMATCH", f"worktree HEAD {head} != manifest commit {commit}")
    if _git(tree, "rev-parse", f"{commit}^{{tree}}", check=False) != manifest["root_tree_id"]:
        bad("RUNTIME_COMMIT_MISMATCH", "root tree id differs from the manifest")
    dirty = _git(tree, "status", "--porcelain", "--untracked-files=all", check=False)
    if dirty:
        bad("RUNTIME_TREE_DIRTY",
            f"{len(dirty.splitlines())} changed or untracked path(s), first: {dirty.splitlines()[0][:120]}")
    try:
        if source_sha256(tree, commit) != manifest["source_sha256"]:
            bad("RUNTIME_SOURCE_HASH", "source_sha256 of the tree differs from the manifest")
        extra = untracked_importables(tree, commit)
        if extra:
            bad("RUNTIME_UNTRACKED_IMPORTABLE", "untracked importable file(s): " + ", ".join(extra[:5]))
    except (OSError, subprocess.CalledProcessError) as exc:
        bad("RUNTIME_SOURCE_HASH", f"cannot hash the tree: {exc}")

    py = venv_python(venv)
    if os.path.normcase(str(py)) != os.path.normcase(manifest["python_executable"]):
        bad("RUNTIME_INTERPRETER", f"manifest interpreter {manifest['python_executable']} is not the venv python {py}")
    if not py.is_file():
        bad("RUNTIME_INTERPRETER", f"{py} does not exist")
    else:
        if sha256_file(py) != manifest["python_exe_sha256"]:
            bad("RUNTIME_INTERPRETER", "venv interpreter executable sha256 differs from the manifest")
        try:
            info = interpreter_info(venv)
        except RuntimeFault as exc:
            bad(exc.code, exc.detail)
        else:
            if info["version"] != manifest["python_version"]:
                bad("RUNTIME_INTERPRETER", f"python {info['version']} != manifest {manifest['python_version']}")
            base_hash = manifest.get("python_base_exe_sha256")
            base_exe = Path(info["base_executable"])
            if base_hash and (not base_exe.is_file() or sha256_file(base_exe) != base_hash):
                bad("RUNTIME_INTERPRETER", "base interpreter executable differs from the manifest")
            try:
                lines, site = venv_freeze(venv)
            except RuntimeFault as exc:
                bad(exc.code, exc.detail)
            else:
                if venv_fingerprint(lines) != manifest["venv_fingerprint"]:
                    bad("RUNTIME_VENV_FINGERPRINT", "venv package set differs from the manifest")
                for problem in venv_foreign_problems(lines, site):
                    bad("RUNTIME_VENV_FOREIGN_CODE", problem)

    browsers = Path(manifest["browsers"])
    try:
        current = browser_executables(browsers) if browsers.is_dir() else {}
    except OSError as exc:
        current = {}
        bad("RUNTIME_BROWSER", f"cannot read {browsers}: {exc}")
    if not current:
        bad("RUNTIME_BROWSER", f"no Chromium executable under {browsers}")
    elif current != manifest["browser_executables"]:
        bad("RUNTIME_BROWSER", "browser executable set or sha256 differs from the manifest")
    return problems


def _pool_args(args: "list | tuple") -> list:
    out = []
    for arg in args:
        if not isinstance(arg, str) or not arg or "\0" in arg or "\n" in arg or "\r" in arg:
            raise RuntimeFault("RUNTIME_LAUNCH_ARGS", f"refused argument {arg!r}")
        if arg in ("-c", "-m") or (arg[:1] == "-" and arg[1:2] in ("c", "m") and not arg.startswith("--") and len(arg) > 2):
            raise RuntimeFault("RUNTIME_LAUNCH_ARGS", f"refused interpreter-style argument {arg!r}")
        if arg.lower().endswith((".py", ".pyw", ".pyc", ".pyz", ".zip")):
            raise RuntimeFault("RUNTIME_LAUNCH_ARGS", f"refused script-like argument {arg!r}")
        out.append(arg)
    return out


def build_lane_argv(manifest: "Path | str | dict", pool_runner_args: "list | tuple", environ: "dict | None" = None,
                    manifest_path: "Path | str | None" = None) -> tuple:
    """(argv, env, cwd) for one lane child: always `[<venv python>, "-m", "muse_studio.pool_runner", *args]`, started in
    the runtime tree with `PYTHONPATH=<tree>/src`. No free command: `-c`, a second `-m` and script paths are refused.
    The child env is a scrubbed copy of the supervisor env plus the lane variables; the four data/state paths must be
    set and absolute and are taken from `environ` (default `os.environ`), except `MUSE_HALT_FILE`: it is ALWAYS set,
    to the caller's absolute value, else to `film_studio.paths.machine_muse_halt_file()`."""
    environ = os.environ if environ is None else environ
    if isinstance(manifest, dict):
        data = manifest
        if manifest_path is None:
            raise RuntimeFault("RUNTIME_LAUNCH_ARGS", "a manifest dict needs manifest_path")
    else:
        manifest_path = Path(manifest)
        data = _manifest_dict(manifest_path)
    if not all(data.get(k) for k in ("tree", "venv", "python_executable", "browsers")):
        raise RuntimeFault("RUNTIME_MANIFEST_INCOMPLETE", "manifest lacks tree, venv, python_executable or browsers")
    args = _pool_args(pool_runner_args)
    env = {k: environ[k] for k in _ENV_PASSTHROUGH if environ.get(k)}
    for name in _LANE_PATH_ENV:
        value = (environ.get(name) or "").strip()
        if name == "MUSE_HALT_FILE" and not value:
            from film_studio.paths import machine_muse_halt_file, require_test_owned

            # MUSE_DATA_DIR (first in `_LANE_PATH_ENV`) is already validated and in `env`
            value = str(machine_muse_halt_file() if environ is os.environ else
                        require_test_owned(Path(env["MUSE_DATA_DIR"]) / "muse_halt.json").absolute().resolve(strict=False))
        if not value or not os.path.isabs(value):
            raise RuntimeFault("RUNTIME_LAUNCH_ENV", f"{name} must be set to an absolute path (got {value!r})")
        env[name] = value
    env.update({
        "PYTHONPATH": str(Path(data["tree"]) / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "STUDIO_RUNTIME_MANIFEST": str(Path(manifest_path).resolve()),
        "STUDIO_LANE_MODE": "1",
        "PLAYWRIGHT_BROWSERS_PATH": str(data["browsers"]),
    })
    argv = [str(data["python_executable"]), "-m", "muse_studio.pool_runner", *args]
    return argv, env, str(data["tree"])


def _run(cmd: list, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


_LAUNCH_SCRIPT = (
    "from playwright.sync_api import sync_playwright\n"
    "with sync_playwright() as p:\n"
    "    b = p.chromium.launch(headless=True, args=['--host-resolver-rules=MAP * ~NOTFOUND'])\n"
    "    pg = b.new_page(); pg.goto('about:blank'); print(b.version); b.close()\n"
)


def build(tag: str, root: "Path | str | None" = None, repo: "Path | str | None" = None,
          browsers_from: "Path | str | None" = None, prune_keep: "int | None" = DEFAULT_KEEP_TAGS,
          jobs_db: "Path | str | None" = None, *, standalone_clone: bool = False) -> dict:
    """Build the runtime for an existing annotated tag under `root`; returns a short summary of the manifest. Never
    reuses an existing tree, venv or browsers dir (a tag is never re-made: use a new tag name). The output of a failed
    build stays in place for inspection; the tag is retired by hand. After a successful build `prune` keeps the newest
    `prune_keep` tags (L59; `None` skips it); a prune failure never fails the build, it is reported under `prune`."""
    if not TAG_RE.match(tag or ""):
        raise RuntimeFault("RUNTIME_BUILD_TAG", f"{tag!r} is not a studio-rt-<...> tag name")
    root = runtime_root(root).resolve()
    repo = Path(repo).resolve() if repo else Path(__file__).resolve().parents[2]
    top = Path(_git(repo, "rev-parse", "--show-toplevel")).resolve()
    paths = layout(root, tag)
    if root == top or top in root.parents or root in top.parents:
        raise RuntimeFault("RUNTIME_BUILD_DEV_TREE", f"runtime root {root} overlaps the dev tree {top}")
    if _git(top, "status", "--porcelain", "--untracked-files=no"):
        raise RuntimeFault("RUNTIME_BUILD_DIRTY", f"dev tree {top} has uncommitted tracked changes; commit or restore first")
    if _git(top, "cat-file", "-t", f"refs/tags/{tag}", check=False) != "tag":
        raise RuntimeFault("RUNTIME_BUILD_TAG", f"{tag} is missing or is not an annotated tag in {top}")
    tag_object = _git(top, "rev-parse", f"refs/tags/{tag}")
    commit = _git(top, "rev-parse", f"refs/tags/{tag}^{{commit}}")
    for key in ("tree", "venv", "browsers", "manifest"):
        if paths[key].exists():
            raise RuntimeFault("RUNTIME_BUILD_EXISTS", f"{paths[key]} exists; a runtime is never re-made, use a new tag")
    root.mkdir(parents=True, exist_ok=True)

    tree = paths["tree"]
    if standalone_clone:
        # An isolated runtime must survive removal of the DEV checkout. Fetch
        # only the local annotated tag, with no shared object store or remote.
        _git(top, "clone", "--no-local", "--depth=1", "--single-branch", "--branch", tag, str(top), str(tree))
        _git(tree, "remote", "remove", "origin")
        if _git(tree, "rev-parse", f"refs/tags/{tag}") != tag_object:
            raise RuntimeFault("RUNTIME_TAG_MOVED", "the isolated clone did not retain the pinned tag")
    else:
        _git(top, "worktree", "add", "--detach", str(tree), tag)
    if _git(tree, "rev-parse", "HEAD") != commit or _git(tree, "status", "--porcelain", "--untracked-files=all"):
        raise RuntimeFault("RUNTIME_BUILD_DIRTY", "fresh worktree is not clean at the tag commit")
    forbidden = tree_forbidden_problems(tree)
    if forbidden:
        raise RuntimeFault("RUNTIME_BUILD_SCANNER", "forbidden path(s) in the tree: " + ", ".join(forbidden[:5]))
    scan_problems, scan_summary = scanner_problems(tree)
    if scan_problems:
        raise RuntimeFault("RUNTIME_BUILD_SCANNER", "scanner hit(s) in the runtime scope: " + "; ".join(scan_problems[:5]))

    uv = shutil.which("uv")
    if not uv:
        raise RuntimeFault("RUNTIME_BUILD_TOOL", "uv is required to build the venv")
    uv_cache_dir = Path(os.environ.get("UV_CACHE_DIR") or str(root / "_uv_cache"))
    uv_env = {**os.environ, "UV_CACHE_DIR": str(uv_cache_dir)}
    proc = _run([uv, "venv", "--python", PINNED_PYTHON, str(paths["venv"])], env=uv_env)
    if proc.returncode != 0:
        raise RuntimeFault("RUNTIME_BUILD_VENV", f"uv venv failed: {proc.stderr.strip()[:200]}")
    py = venv_python(paths["venv"])
    proc = _run([uv, "pip", "install", "--python", str(py), "-r", str(tree / "constraints" / "runtime.txt")], env=uv_env)
    if proc.returncode != 0:
        raise RuntimeFault("RUNTIME_BUILD_VENV", f"uv pip install failed: {proc.stderr.strip()[-300:]}")
    lines, site = venv_freeze(paths["venv"])
    foreign = venv_foreign_problems(lines, site)
    if foreign:
        raise RuntimeFault("RUNTIME_VENV_FOREIGN_CODE", "; ".join(foreign))
    info = interpreter_info(paths["venv"])
    if not info["version"].startswith(PINNED_PYTHON + "."):
        raise RuntimeFault("RUNTIME_INTERPRETER", f"python {info['version']} is not the pinned {PINNED_PYTHON}")

    if browsers_from:
        src = Path(browsers_from)
        if not src.is_dir():
            raise RuntimeFault("RUNTIME_BROWSER", f"--browsers-from {src} is not a directory")
        shutil.copytree(src, paths["browsers"])
    else:
        env = {**_clean_child_env(), "PLAYWRIGHT_BROWSERS_PATH": str(paths["browsers"])}
        proc = _run([str(py), "-m", "playwright", "install", "chromium"], env=env)
        if proc.returncode != 0:
            raise RuntimeFault("RUNTIME_BROWSER", f"playwright install failed: {proc.stderr.strip()[-300:]}")
    exes = browser_executables(paths["browsers"])
    if not exes:
        raise RuntimeFault("RUNTIME_BROWSER", f"no Chromium executable under {paths['browsers']}")
    revisions = sorted({p.split("/")[0].rsplit("-", 1)[-1] for p in exes})
    tmp_cwd = Path(os.environ.get("TEMP") or os.environ.get("TMP") or str(root))
    proc = _run([str(py), "-I", "-c", _LAUNCH_SCRIPT], cwd=str(tmp_cwd), timeout=120,
                env={**_clean_child_env(), "PLAYWRIGHT_BROWSERS_PATH": str(paths["browsers"])})
    if proc.returncode != 0:
        raise RuntimeFault("RUNTIME_BROWSER_LAUNCH",
                           f"offline launch check failed: {(proc.stderr or proc.stdout).strip()[-300:]}")
    browser_version = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "tag": tag,
        "tag_object_id": tag_object,
        "commit": commit,
        "root_tree_id": _git(top, "rev-parse", f"{commit}^{{tree}}"),
        "tree": str(tree),
        "venv": str(paths["venv"]),
        "browsers": str(paths["browsers"]),
        "source_sha256": source_sha256(tree, commit),
        "python_executable": str(py),
        "python_version": info["version"],
        "python_exe_sha256": sha256_file(py),
        "python_base_executable": info["base_executable"],
        "python_base_exe_sha256": sha256_file(Path(info["base_executable"])),
        "venv_fingerprint": venv_fingerprint(lines),
        "venv_package_count": len(lines),
        "browser_revision": "+".join(revisions),
        "browser_version": browser_version,
        "browser_executables": exes,
        "browser_exe_sha256": hashlib.sha256(
            "\n".join(f"{k}\0{v}" for k, v in sorted(exes.items())).encode("utf-8")).hexdigest(),
        "offline_launch_check": "ok",
        "scanner": scan_summary,
    }
    paths["manifest"].write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    manifest_hash = sha256_file(paths["manifest"])
    paths["manifest_sha256"].write_text(f"{manifest_hash} *{paths['manifest'].name}\n", encoding="utf-8")
    problems = check(paths["manifest"], manifest_hash)
    if problems:
        raise RuntimeFault("RUNTIME_BUILD_SELFCHECK", "; ".join(f"{p['code']}: {p['detail']}" for p in problems[:3]))
    result = {"manifest": str(paths["manifest"]), "manifest_sha256": manifest_hash, **{k: manifest[k] for k in (
        "tag", "tag_object_id", "commit", "source_sha256", "python_version", "venv_fingerprint", "browser_revision")}}
    if prune_keep is not None:
        try:
            result["prune"] = prune(root, keep=prune_keep, jobs_db=jobs_db, protect=(tag,))
        except Exception as exc:  # noqa: BLE001 - the build succeeded; a failed cleanup is reported, never fatal
            result["prune"] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    return result


# --- runtime tag retention (L59) --------------------------------------------------------------------------------

_PRUNE_TAG_RE = re.compile(r"^(studio-rt-.+?)(\.venv|\.browsers|\.runtime_manifest\.json|\.runtime_manifest\.sha256)?$")
_SORTABLE_TAG_RE = re.compile(r"^studio-rt-(\d{8})-(\d+)$")
_LIVE_JOB_STATES = ("QUEUED", "ADMITTED")
_PRUNE_STAGE = ".prune-"   # D28: suffix of a part renamed away before it is deleted
_REPARSE_FLAG = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def default_jobs_db() -> Path:
    """`$AFP_STATE_DIR/studio_jobs.sqlite3`, else `~/.afp/studio_jobs.sqlite3` (the job store's own default)."""
    state = os.environ.get("AFP_STATE_DIR", "").strip()
    return (Path(state) if state else Path.home() / ".afp") / JOBS_DB_FILENAME


def _is_reparse(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE_FLAG)


def _scan_tree(path: Path) -> "tuple[int, str | None]":
    """(total bytes, first reparse point found). Never descends into a symlink or junction; `path` itself counts."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        return 0, f"{path} ({type(exc).__name__})"
    if _is_reparse(st):
        return 0, str(path)
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size, None
    total, stack = 0, [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    est = entry.stat(follow_symlinks=False)
                    if _is_reparse(est):
                        return total, entry.path
                    if stat.S_ISDIR(est.st_mode):
                        stack.append(Path(entry.path))
                    else:
                        total += est.st_size
        except OSError as exc:
            return total, f"{cur} ({type(exc).__name__})"
    return total, None


def _live_manifest_hashes(jobs_db: Path) -> "tuple[set, str]":
    """sha256 values of the manifests that QUEUED/ADMITTED jobs name, read-only. A missing DB means no jobs; a DB that
    exists but cannot be read raises RuntimeFault (nothing is pruned on a guess)."""
    if not jobs_db.is_file():
        return set(), "missing"
    try:
        conn = sqlite3.connect(f"{jobs_db.resolve().as_uri()}?mode=ro", uri=True, timeout=10.0)
        try:
            marks = ",".join("?" * len(_LIVE_JOB_STATES))
            rows = conn.execute(f"SELECT runtime_manifest_sha256 FROM jobs WHERE state IN ({marks})",
                                _LIVE_JOB_STATES).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise RuntimeFault("RUNTIME_PRUNE_JOBS_DB", f"cannot read {jobs_db} read-only: {type(exc).__name__}: {exc}") from None
    return {str(r[0]).strip().lower() for r in rows if r[0]}, "ok"


def _tag_sort_key(tag: str) -> "tuple[int, int] | None":
    m = _SORTABLE_TAG_RE.match(tag)
    return (int(m.group(1)), int(m.group(2))) if m else None


def _manifest_hashes(paths: dict) -> set:
    """The sha256 a job could have recorded for this tag: the manifest file bytes and the sidecar's recorded value."""
    found = set()
    try:
        found.add(sha256_file(paths["manifest"]))
    except OSError:
        pass
    try:
        found.add(paths["manifest_sha256"].read_text(encoding="utf-8").split()[0].lower())
    except (OSError, IndexError, ValueError):
        pass
    return found


def _remove_worktree(tree: Path) -> str:
    """`git worktree remove --force --force`, run from the worktree's common git dir; falls back to rmtree. Returns the
    method used. The caller has already checked that nothing under `tree` is a reparse point."""
    gdir = None
    try:
        common = subprocess.run(["git", "-C", str(tree), "rev-parse", "--git-common-dir"], capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=60)
        if common.returncode == 0 and common.stdout.strip():
            gdir = Path(common.stdout.strip())
            gdir = gdir if gdir.is_absolute() else tree / gdir
            done = subprocess.run(["git", "-C", str(gdir), "worktree", "remove", "--force", "--force", str(tree)],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
            if done.returncode == 0 and not tree.exists():
                return "git_worktree_remove"
    except (OSError, subprocess.SubprocessError):
        pass
    if tree.exists():
        shutil.rmtree(tree)
    if gdir is not None:
        try:
            subprocess.run(["git", "-C", str(gdir), "worktree", "prune"], capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
    return "rmtree"


def prune(root: "Path | str | None" = None, keep: int = DEFAULT_KEEP_TAGS, dry_run: bool = False,
          jobs_db: "Path | str | None" = None, protect: "tuple | list" = ()) -> dict:
    """Remove the tree, `.venv` and `.browsers` of old runtime tags under `root` (L59); the manifest files stay.

    Kept: the newest `keep` tags (sorted by the date, then the number, of `studio-rt-<YYYYMMDD>-<N>`), every tag in
    `protect`, every tag whose manifest sha256 a QUEUED/ADMITTED job names (jobs DB opened read-only), tags without a
    manifest (a build in progress or a failed build is retired by hand) and tags whose name does not sort. A component
    that is, or holds, a symlink/junction is skipped and reported, never followed or deleted. D28: the parts of a tag
    are first all renamed to `.prune-<stamp>` siblings; if any rename fails (in use / locked) every rename is rolled back
    and the tag is kept whole with reason `in_use_or_locked`. A running process image of the venv is not probed
    separately (no psutil dependency): its locked python.exe makes the rename fail."""
    if keep < 0:
        raise RuntimeFault("RUNTIME_PRUNE_ARGS", "--keep must be >= 0")
    root = runtime_root(root)
    db = Path(jobs_db) if jobs_db else default_jobs_db()
    live, db_state = _live_manifest_hashes(db)
    names: set = set()
    if root.is_dir():
        for entry in os.listdir(root):
            if _PRUNE_STAGE in entry:
                continue   # a part staged by an earlier prune whose delete failed and whose rename back failed too
            m = _PRUNE_TAG_RE.match(entry)
            if m and TAG_RE.match(m.group(1)):
                names.add(m.group(1))
    kept, removed, skipped, candidates = [], [], [], []
    for tag in sorted(names):
        paths = layout(root, tag)
        if not paths["manifest"].is_file():
            kept.append({"tag": tag, "reason": "no_manifest"})
        elif _tag_sort_key(tag) is None:
            kept.append({"tag": tag, "reason": "unsortable_name"})
        elif any(os.path.lexists(paths[k]) for k in ("tree", "venv", "browsers")):
            candidates.append(tag)   # tags with only their manifest left were pruned before: nothing to count or remove
    candidates.sort(key=_tag_sort_key, reverse=True)
    stable_rec = resolve_stable(root)
    stable_tag = str(stable_rec["tag"]) if isinstance(stable_rec, dict) and stable_rec.get("tag") else ""
    protected, freed = set(protect), 0
    for rank, tag in enumerate(candidates):
        paths = layout(root, tag)
        if tag in protected:
            kept.append({"tag": tag, "reason": "protected"})
        elif tag == stable_tag:
            kept.append({"tag": tag, "reason": "stable_pinned"})
        elif rank < keep:
            kept.append({"tag": tag, "reason": f"newest_{keep}"})
        elif _manifest_hashes(paths) & live:
            kept.append({"tag": tag, "reason": "queued_or_admitted_job"})
        else:
            parts, tag_bytes, plan, staged = [], 0, [], {}
            for key in ("tree", "venv", "browsers"):
                path = paths[key]
                if not os.path.lexists(path):
                    continue
                size, reparse = _scan_tree(path)
                if reparse:
                    skipped.append({"path": str(path), "reason": f"reparse_point: {reparse}"})
                    continue
                plan.append((key, path, size))
            if plan and not dry_run:
                # D28: stage every part by renaming it to a `.prune-<stamp>` sibling BEFORE deleting any. A part held by a
                # running process (a python from the venv, a browser, a shell cwd) cannot be renamed on Windows; then the
                # renames are rolled back and the tag keeps all its parts instead of being left half removed.
                stamp = f"{os.getpid()}-{int(time.time())}"
                locked = None
                for key, path, _ in plan:
                    dest = path.with_name(f"{path.name}{_PRUNE_STAGE}{stamp}")
                    try:
                        os.rename(path, dest)
                    except OSError as exc:
                        locked = (path, exc)
                        break
                    staged[key] = dest
                if locked is not None:
                    for key, dest in reversed(list(staged.items())):
                        try:
                            os.rename(dest, paths[key])
                        except OSError as exc:
                            skipped.append({"path": str(dest), "reason": f"rollback_failed: {type(exc).__name__}: "
                                                                         f"{str(exc)[:120]}"})
                    skipped.append({"path": str(locked[0]), "reason": f"in_use_or_locked: {type(locked[1]).__name__}: "
                                                                     f"{str(locked[1])[:120]}"})
                    kept.append({"tag": tag, "reason": "in_use_or_locked"})
                    continue
            for key, path, size in plan:
                if not dry_run:
                    target = staged[key]
                    try:
                        _remove_worktree(target) if key == "tree" else shutil.rmtree(target)
                    except OSError as exc:
                        try:
                            if os.path.lexists(target):
                                os.rename(target, path)   # what is left stays findable by the next prune
                        except OSError:
                            pass
                        skipped.append({"path": str(path),
                                        "reason": f"remove_failed: {type(exc).__name__}: {str(exc)[:120]}"})
                        continue
                parts.append(key)
                tag_bytes += size
            if parts:
                removed.append({"tag": tag, "parts": parts, "bytes": tag_bytes})
                freed += tag_bytes
            else:
                kept.append({"tag": tag, "reason": "skipped_reparse_or_error"})
    return {"ok": True, "root": str(root), "keep": keep, "dry_run": dry_run, "jobs_db": db_state, "removed": removed,
            "kept": sorted(kept, key=lambda k: k["tag"]), "skipped": skipped, "bytes_freed": freed}


# --- Dev vs Stable Production pointer & isolated workspace ------------------------------------------------------

def stable_pointer_path(root: "Path | str | None" = None) -> Path:
    from film_studio.paths import require_test_owned

    return require_test_owned(runtime_root(root) / STABLE_POINTER_FILENAME)


def stable_workspace_dir(workspace: "Path | str | None" = None) -> Path:
    from film_studio.paths import require_test_owned

    raw = str(workspace).strip() if workspace else os.environ.get(STABLE_WORKSPACE_ENV, "").strip() or DEFAULT_STABLE_WORKSPACE
    return require_test_owned(Path(raw))


def resolve_stable(root: "Path | str | None" = None) -> "dict | None":
    """Read `stable_runtime.json` if present; returns `None` if no stable runtime has been promoted yet."""
    ptr = stable_pointer_path(root)
    if not ptr.is_file():
        return None
    try:
        rec = json.loads(ptr.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeFault("RUNTIME_STABLE_UNREADABLE", f"cannot read {ptr}: {exc}") from None
    if not isinstance(rec, dict) or not rec.get("tag") or not rec.get("manifest"):
        raise RuntimeFault("RUNTIME_STABLE_INVALID", f"{ptr} lacks tag or manifest")
    return rec


def promote_stable(tag: str, root: "Path | str | None" = None, workspace: "Path | str | None" = None,
                   verify: bool = True) -> dict:
    """Atomically promote a verified `studio-rt-*` tag to be the active Stable Production runtime and ensure the
    isolated Stable workspace (`D:\\FilmStudio-Stable\\{projects,films,logs}`) exists on internal SSD."""
    if not TAG_RE.match(tag or ""):
        raise RuntimeFault("RUNTIME_STABLE_TAG", f"{tag!r} is not a studio-rt-<...> tag name")
    r_root = runtime_root(root).resolve()
    paths = layout(r_root, tag)
    if not paths["manifest"].is_file():
        raise RuntimeFault("RUNTIME_STABLE_MISSING", f"manifest {paths['manifest']} does not exist")
    manifest = _manifest_dict(paths["manifest"])
    manifest_sha = sha256_file(paths["manifest"])
    if verify:
        problems = check(paths["manifest"], manifest_sha)
        if problems:
            raise RuntimeFault(
                "RUNTIME_STABLE_CHECK_FAILED",
                "; ".join(f"{p['code']}: {p['detail']}" for p in problems[:3]),
            )
    ws = stable_workspace_dir(workspace).resolve()
    for sub in ("projects", "films", "logs"):
        (ws / sub).mkdir(parents=True, exist_ok=True)

    ptr = stable_pointer_path(r_root)
    ptr.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "schema": 1,
        "tag": tag,
        "commit": manifest.get("commit", ""),
        "source_sha256": manifest.get("source_sha256", ""),
        "manifest": str(paths["manifest"]),
        "manifest_sha256": manifest_sha,
        "tree": str(paths["tree"]),
        "python_executable": str(manifest.get("python_executable", "")),
        "browsers": str(paths["browsers"]),
        "stable_workspace": str(ws),
        "promoted_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    tmp = ptr.with_name(f"{ptr.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, ptr)

    helper_ps1 = ws / "run_stable.ps1"
    ps1_body = (
        "# Auto-generated launcher for FilmStudio Stable Production\n"
        f'$StablePtr = "{ptr}"\n'
        '$Rec = Get-Content -Raw -Encoding UTF8 $StablePtr | ConvertFrom-Json\n'
        '$env:PYTHONPATH = Join-Path $Rec.tree "src"\n'
        '$env:PYTHONIOENCODING = "utf-8"\n'
        '$env:PYTHONHASHSEED = "0"\n'
        '$env:PLAYWRIGHT_BROWSERS_PATH = $Rec.browsers\n'
        '$env:STUDIO_RUNTIME_MANIFEST = $Rec.manifest\n'
        '& $Rec.python_executable @args\n'
        'exit $LASTEXITCODE\n'
    )
    helper_ps1.write_text(ps1_body, encoding="utf-8")
    return record

