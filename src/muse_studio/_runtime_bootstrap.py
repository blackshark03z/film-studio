"""Runtime-tree verification inside a Muse process (M3 plan section 8). Stdlib only.

Imported as the first statement of `pool_runner.py`, `cli.py`, `lane.py`, `autoprod.py` and `app.py`, before
`core.config` or `AccountManager` is imported. It must not import `muse_studio.core`, `film_studio` or
`film_pipeline`. It also loads as the top-level module `_runtime_bootstrap` under Muse's dual-import fallback;
running under both names is idempotent.

Guarded entry points (all exit 7 in lane mode where stated):
  pool_runner.py   verified, then runs (the only lane send path)
  cli.py           verified; `run-pool` refused in lane mode (RUNTIME_LANE_RUN_POOL_REFUSED)
  lane.py          verified, then runs
  autoprod.py, app.py   refused in lane mode with RUNTIME_LANE_ENTRY_REFUSED (`refuse_in_lane_mode`)
  pool_runner.py, lane.py   also `require_data_marker()` right after the bootstrap import (before `core.config` creates
                   anything): exit 7 `RUNTIME_DATA_NOT_MIGRATED` when `<MUSE_DATA_DIR>/MIGRATED_FROM.json` is missing
                   (M3 Pre-send gate H1: a fresh default data dir must never silently mean "no halt")
  cli.py run-pool  same gate (non-lane real send path): checked before `core.config` is imported when run as
                   `python -m muse_studio.cli run-pool ...`, and again in `main()` for in-process callers. Other cli
                   subcommands do not require the marker.
  scripts/*.py     each starts with an inline stdlib guard (`STUDIO_LANE_MODE == "1"` -> stderr
                   `RUNTIME_LANE_ENTRY_REFUSED: <script>`, exit 7); they run as `python scripts/x.py`, where the
                   package import does not resolve

  STUDIO_RUNTIME_MANIFEST set          verify against the manifest: tree path, source_sha256, no untracked importable
                                       file in src/ or constraints/, interpreter path, version and exe sha256, and
                                       the import origins (again after the entry point imports).
  unset and STUDIO_LANE_MODE=1         refuse (a lane process needs a runtime manifest).
  both unset                           no-op (dev, standalone, tests).

Intended: with STUDIO_LANE_MODE=1 and no manifest, every `muse_studio.cli` command exits 7 at import, including
read-only ones (qc-audit, assemble, srt-audit, ...). A lane process never runs outside a verified runtime tree.

A refusal prints `<TOKEN>: <reason>` on stderr and exits with EXIT_RUNTIME_REFUSED. The source hash algorithm is
duplicated from `film_studio.runtime` (a test asserts both give the same hash); keep the two in lockstep.
"""
import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

EXIT_RUNTIME_REFUSED = 7
MANIFEST_ENV = "STUDIO_RUNTIME_MANIFEST"
LANE_MODE_ENV = "STUDIO_LANE_MODE"
TOKEN_MISMATCH = "RUNTIME_MANIFEST_MISMATCH"
TOKEN_LANE_NO_MANIFEST = "RUNTIME_LANE_NO_MANIFEST"
TOKEN_LANE_RUN_POOL_REFUSED = "RUNTIME_LANE_RUN_POOL_REFUSED"
TOKEN_LANE_ENTRY_REFUSED = "RUNTIME_LANE_ENTRY_REFUSED"
TOKEN_DATA_NOT_MIGRATED = "RUNTIME_DATA_NOT_MIGRATED"
DATA_DIR_ENV = "MUSE_DATA_DIR"
DATA_MARKER_NAME = "MIGRATED_FROM.json"

_ORIGIN_NAMES = ("muse_studio", "core", "film_pipeline", "film_studio", "studio_face", "_runtime_bootstrap")
_IMPORTABLE_SUFFIXES = (".py", ".pyd", ".dll")
_MISSING = "<missing>"
_TREE = Path(__file__).resolve().parents[2]  # <tree>/src/muse_studio/_runtime_bootstrap.py
_active = False


def lane_mode() -> bool:
    return os.environ.get(LANE_MODE_ENV) == "1"


def refuse(token: str, reason: str) -> None:
    sys.stderr.write(f"{token}: {reason}\n")
    sys.stderr.flush()
    raise SystemExit(EXIT_RUNTIME_REFUSED)


def refuse_in_lane_mode(entry: str) -> None:
    """Entry points that never send from a lane (autoprod, app): refuse with exit 7 when STUDIO_LANE_MODE=1."""
    if lane_mode():
        refuse(TOKEN_LANE_ENTRY_REFUSED, f"{entry}: a lane sends only through `python -m muse_studio.pool_runner`")


def _data_dir() -> Path:
    """`MUSE_DATA_DIR` or the default; inline copy of `core.data_dir.resolve_data_dir` (this module imports no Muse
    module). Keep the two in lockstep. Nothing is created."""
    env = os.environ.get(DATA_DIR_ENV, "").strip()
    if env:
        return Path(env).expanduser()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "FilmStudio" / "muse-data"
    return Path.home() / ".film-studio" / "muse-data"


def require_data_marker() -> None:
    """Fail closed (exit 7, `RUNTIME_DATA_NOT_MIGRATED`) unless `<MUSE_DATA_DIR>/MIGRATED_FROM.json` is a readable JSON
    object. Called by `pool_runner`, `lane` and `cli run-pool` before any account, halt or lease is read, and before `core.config`
    creates directories. Only the marker is read; no other file in the data dir is opened."""
    data = _data_dir()
    marker = data / DATA_MARKER_NAME
    if not data.is_absolute():
        refuse(TOKEN_DATA_NOT_MIGRATED, f"{DATA_DIR_ENV} must be an absolute path (got {str(data)!r})")
    try:
        with open(marker, "r", encoding="utf-8") as fh:
            ok = isinstance(json.load(fh), dict)
    except (OSError, ValueError):
        ok = False
    if not ok:
        refuse(TOKEN_DATA_NOT_MIGRATED,
               f"{marker} is missing or unreadable: the Muse data has not been moved by `studio data migrate`")


def _tracked_files(tree: Path, commit: str) -> list:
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
    """sha256 over sorted (path, file sha256) of the tracked files of `commit`; bytes come from the working tree."""
    tree = Path(tree)
    digest = hashlib.sha256()
    for rel in _tracked_files(tree, commit):
        try:
            file_hash = hashlib.sha256((tree / rel).read_bytes()).hexdigest()
        except OSError:
            file_hash = _MISSING
        digest.update(rel.encode("utf-8") + b"\0" + file_hash.encode("ascii") + b"\n")
    return digest.hexdigest()


def untracked_importables(tree: Path, commit: str) -> list:
    """`.py/.pyd/.dll` files inside `src/` and `constraints/` that `commit` does not track (`__pycache__` excluded).
    Same rule as `film_studio.runtime.untracked_importables`; keep the two in lockstep."""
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
            if rel.as_posix() not in tracked:
                found.append(rel.as_posix())
    return sorted(found)


def _sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def origin_problems(tree: Path) -> list:
    """Modules of ours already in sys.modules whose file lies outside `tree`."""
    root = Path(tree).resolve()
    problems = []
    for name, mod in list(sys.modules.items()):
        if name.split(".")[0] not in _ORIGIN_NAMES:
            continue
        locations = []
        mod_file = getattr(mod, "__file__", None)
        if mod_file:
            locations.append(mod_file)
        else:
            locations.extend(list(getattr(mod, "__path__", None) or []))
        for loc in locations:
            try:
                inside = Path(loc).resolve().is_relative_to(root)
            except (OSError, ValueError):
                inside = False
            if not inside:
                problems.append(f"{name} loaded from {loc}")
    return problems


def _load_manifest() -> dict:
    path = os.environ.get(MANIFEST_ENV, "")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError) as exc:
        refuse(TOKEN_MISMATCH, f"cannot read manifest {path!r}: {exc}")
    if not isinstance(manifest, dict):
        refuse(TOKEN_MISMATCH, f"manifest {path!r} is not a JSON object")
    return manifest


def _verify_manifest() -> None:
    manifest = _load_manifest()
    commit = manifest.get("commit")
    if not isinstance(commit, str) or not commit:
        refuse(TOKEN_MISMATCH, "manifest has no commit")
    if "tree" in manifest and _norm(manifest["tree"]) != _norm(_TREE):
        refuse(TOKEN_MISMATCH, f"code runs from {_TREE}, manifest tree is {manifest['tree']}")
    try:
        actual = source_sha256(_TREE, commit)
    except (OSError, subprocess.CalledProcessError) as exc:
        refuse(TOKEN_MISMATCH, f"cannot compute source_sha256 of {_TREE} at {commit}: {exc}")
    if actual != manifest.get("source_sha256"):
        refuse(TOKEN_MISMATCH, f"source_sha256 {actual} != manifest {manifest.get('source_sha256')}")
    if _norm(sys.executable) != _norm(manifest.get("python_executable") or ""):
        refuse(TOKEN_MISMATCH, f"interpreter {sys.executable} != manifest {manifest.get('python_executable')}")
    if platform.python_version() != manifest.get("python_version"):
        refuse(TOKEN_MISMATCH, f"python {platform.python_version()} != manifest {manifest.get('python_version')}")
    want_exe_hash = manifest.get("python_exe_sha256")
    if want_exe_hash:
        try:
            have_exe_hash = _sha256_file(sys.executable)
        except OSError as exc:
            refuse(TOKEN_MISMATCH, f"cannot hash interpreter {sys.executable}: {exc}")
        if have_exe_hash != want_exe_hash:
            refuse(TOKEN_MISMATCH, f"interpreter {sys.executable} sha256 differs from the manifest")
    try:
        extra = untracked_importables(_TREE, commit)
    except (OSError, subprocess.CalledProcessError) as exc:
        refuse(TOKEN_MISMATCH, f"cannot list untracked importables of {_TREE}: {exc}")
    if extra:
        refuse(TOKEN_MISMATCH, f"untracked importable file(s) in the runtime tree {_TREE}: " + ", ".join(extra[:5]))
    recheck_import_origins(_force=True)


def recheck_import_origins(_force: bool = False) -> None:
    """Re-run the import-origin check; call it again after the entry point's imports. No-op outside a manifest run."""
    if not (_active or _force):
        return
    problems = origin_problems(_TREE)
    if problems:
        refuse(TOKEN_MISMATCH, "import origin outside the runtime tree " + str(_TREE) + ": " + "; ".join(problems))


def _bootstrap() -> None:
    global _active
    if os.environ.get(MANIFEST_ENV) is not None:
        _verify_manifest()
        _active = True
    elif lane_mode():
        refuse(TOKEN_LANE_NO_MANIFEST, f"{LANE_MODE_ENV}=1 requires {MANIFEST_ENV}")


_bootstrap()
