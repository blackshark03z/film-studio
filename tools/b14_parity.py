#!/usr/bin/env python3
"""B14 custody parity (M3 plan section 7, Step 6 "Done"): compare two `pool_runner --simulate` runs on NORMALIZED custody
records, not counts. Standard library only; reads files, never runs or sends anything.

A run is a directory with the pool_runner outputs (`BATCHES_V2/<batch>/...`, `verified_clips/`, optional ledger files
`unconfirmed_submissions.json` / `unconfirmed_keyframes.json`) and the JSON the command printed (`run_stdout.json`).

Per child (shot) the record holds: the AFP-mapped state (RESULT / AMBIGUOUS / NOT_SENT, derived here from the pool
outcome because M3 has no production mapper), every attempt (`batch` ordinal, `slot_id`, `request_id`, receipt status,
clip sha256), the send attempt count and the quarantine decision per file. Per batch: sha256 of the normalized receipt
JSON, of the render fingerprints and of the result zip members. Plus the ledger record sequence.

Normalization is deliberately narrow; anything it does not recognise stays verbatim and therefore shows as a diff:
  - a `request_id` becomes `REQ(<batch ordinal>/<shot or kf id>)` ONLY when it equals the documented derivation
    (`sha256(batch_id:shot_id:prompt_sha256:image_sha256)` for a shot, `sha256(batch_id:kf_id:prompt_sha256)` for a keyframe,
    taken from that run's own manifest); any other value is kept as is;
  - each `batch_id` becomes `BATCH-<ordinal>` (creation order = round, then batch index), also inside the receipt JSON BEFORE
    its sha256 is taken; the run's own random pool prefix becomes `POOL-X`;
  - only the listed volatile fields (VOLATILE_KEYS: timestamps, epochs, durations, pids, temp paths) have their VALUE replaced
    by `<VOLATILE>`; the key stays, so a missing field is still a diff;
  - `retry_at` is never removed: a wall time is rewritten to its offset from the nearest anchor timestamp of the same or an
    enclosing record (`+<seconds>s`); with no anchor it is kept verbatim;
  - a path is rewritten only when it starts with a known run root (the run dir, `--baseline-root`/`--run-root`, the run data
    dir): the root becomes `<RUN_ROOT>`/`<DATA_ROOT>` and the rest is kept in full, so distinct targets stay distinct.

  b14_parity.py BASELINE_DIR RUN_DIR [--baseline-stdout F] [--run-stdout F] [--baseline-root D]... [--run-root D]...
                [--baseline-data-sha F] [--run-data-dir D] [--dump DIR]

Exit 0 = identical after normalization; 1 = any difference (short diff on stdout); 2 = usage or unreadable input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BATCH_ID_RE = re.compile(r"POOL_[0-9A-Za-z]+_R(\d+)_B(\d+)")
POOL_PREFIX_OF_RE = re.compile(r"POOL_([0-9A-Za-z]+)_R\d+_B\d+")
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
# The ONLY fields whose value is replaced (exact key names, case-insensitive): timestamps, epochs, durations, pids, temp paths.
VOLATILE_KEYS = frozenset({
    "created_at", "updated_at", "started_at", "finished_at", "completed_at", "sent_at", "submitted_at", "last_seen_at",
    "timestamp", "ts", "created", "started", "finished", "epoch", "created_epoch", "updated_epoch", "started_epoch",
    "finished_epoch", "elapsed_s", "elapsed_ms", "age_min", "duration_ms", "pid", "ppid",
    "tmp_dir", "tmpdir", "temp_dir", "tmp_path", "temp_path"})
ANCHOR_KEYS = ("created_at", "updated_at", "started_at", "sent_at", "submitted_at", "timestamp", "ts", "epoch",
               "created_epoch", "started_epoch")  # a wall time `retry_at` is measured from the first of these
RELATIVE_KEYS = frozenset({"retry_at"})  # kept, never removed; a wall time becomes an offset
VOLATILE_PLACEHOLDER = "<VOLATILE>"
DISK_STATE_FILES = ("unconfirmed_submissions.json", "unconfirmed_keyframes.json")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def expected_request_id(batch_id: str, item: dict, group: str) -> "str | None":
    """The documented request_id derivation (batch_packager): shot = sha256(batch:shot:prompt_sha:image_sha), keyframe =
    sha256(batch:kf:prompt_sha). None when the manifest entry lacks an input."""
    if group == "keyframes":
        parts = (batch_id, item.get("kf_id"), item.get("prompt_sha256"))
    else:
        parts = (batch_id, item.get("shot_id"), item.get("prompt_sha256"), item.get("image_sha256"))
    if any(not isinstance(x, str) or not x for x in parts):
        return None
    return sha256_bytes(":".join(parts).encode("utf-8"))


def _wall_seconds(value: Any) -> "float | None":
    """Seconds since the epoch for an ISO timestamp or an epoch number (seconds or milliseconds); None otherwise."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value / 1000.0 if value > 1e11 else float(value)
    if isinstance(value, str) and TS_RE.fullmatch(value.strip()):
        text = value.strip().replace(" ", "T", 1)
        text = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()
    return None


class Normalizer:
    """Maps batch ids to ordinals and rewrites ONLY what the module docstring lists; everything else stays verbatim."""

    def __init__(self, batch_ids, roots=()):
        keyed = sorted({b for b in batch_ids}, key=lambda b: tuple(int(x) for x in BATCH_ID_RE.fullmatch(b).groups()))
        self.ordinal = {b: f"BATCH-{i:02d}" for i, b in enumerate(keyed, 1)}
        prefixes = {m.group(1) for b in keyed for m in [POOL_PREFIX_OF_RE.fullmatch(b)] if m}
        self.pool_prefixes = sorted(prefixes, key=len, reverse=True)
        self.request_ids: dict = {}  # VERIFIED request_id -> stable label
        self.roots = self._compile_roots(roots)

    @staticmethod
    def _compile_roots(roots) -> list:
        """(regex, label) per known root, longest first; separator style and case are not significant."""
        out = []
        for root, label in roots:
            parts = [x for x in re.split(r"[\\/]+", str(root).rstrip("\\/")) if x]
            if not parts:
                continue
            body = r"[\\/]+".join(re.escape(x) for x in parts)
            rest = r"(?P<rest>(?:[\\/][^\s\"'<>|]*)?)"
            out.append((len(body), re.compile(r"(?<![^\s\"'<>|=,;(\[{])" + body + rest + r"(?![^\\/\s\"'<>|])", re.IGNORECASE), label))
        return [(rx, label) for _, rx, label in sorted(out, key=lambda t: -t[0])]

    def add_request(self, request_id: Any, label: str, key: Any, expected: "str | None" = None) -> bool:
        """Label `request_id` only if it equals `expected` (the documented derivation); otherwise leave it verbatim."""
        if isinstance(request_id, str) and request_id and expected is not None and request_id == expected:
            self.request_ids[request_id] = f"REQ({label}/{key})"
            return True
        return False

    def _under_roots(self, value: str) -> str:
        for rx, label in self.roots:
            value = rx.sub(lambda m: label + m.group("rest").replace("\\", "/"), value)
        return value

    def text(self, value: str) -> str:
        value = BATCH_ID_RE.sub(lambda m: self.ordinal.get(m.group(0), "BATCH-?"), value)
        for prefix in self.pool_prefixes:
            value = value.replace(f"POOL_{prefix}", "POOL-X")
        for rid, token in self.request_ids.items():
            if rid in value:
                value = value.replace(rid, token)
        return self._under_roots(value)

    def _relative(self, value: Any, anchor: "float | None") -> Any:
        seconds = _wall_seconds(value)
        if seconds is None or anchor is None:
            return self.obj(value, anchor)  # not a wall time, or nothing to measure from: kept (ids/roots still mapped)
        return f"+{round(seconds - anchor)}s"

    def obj(self, value: Any, anchor: "float | None" = None) -> Any:
        if isinstance(value, dict):
            for name in ANCHOR_KEYS:
                found = next((v for k, v in value.items() if str(k).lower() == name), None)
                if _wall_seconds(found) is not None:
                    anchor = _wall_seconds(found)
                    break
            out = {}
            for k, v in value.items():
                low = str(k).lower()
                if low in VOLATILE_KEYS:
                    out[self.text(str(k))] = VOLATILE_PLACEHOLDER
                elif low in RELATIVE_KEYS:
                    out[self.text(str(k))] = self._relative(v, anchor)
                else:
                    out[self.text(str(k))] = self.obj(v, anchor)
            return out
        if isinstance(value, list):
            return [self.obj(v, anchor) for v in value]
        if isinstance(value, str):
            return self.text(value)
        return value

    def json_sha256(self, raw: bytes) -> str:
        """sha256 of the canonical normalized JSON (ids replaced BEFORE hashing); non-JSON falls back to normalized text."""
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return sha256_bytes(self.text(raw.decode("utf-8", "replace")).encode("utf-8"))
        return sha256_bytes(json.dumps(self.obj(data), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _stdout_json(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    start = text.find("{")
    if start < 0:
        raise ValueError(f"{path}: no JSON object")
    return json.JSONDecoder().raw_decode(text[start:])[0]


def _decision(rel: Path, excluded: set) -> str:
    if any("quarantine" in part.lower() for part in rel.parts):
        return "QUARANTINED"
    return "EXCLUDED" if rel.name in excluded else "KEPT"


def _excluded_names(directory: Path) -> set:
    data = _read_json(directory / "integrity_failed.json")
    names: set = set()
    if isinstance(data, list):
        names = {str(x.get("output_file") or x.get("file") or x) if isinstance(x, dict) else str(x) for x in data}
    elif isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list):
                names |= {str(x.get("output_file") or x.get("file") or x) if isinstance(x, dict) else str(x) for x in value}
    return names


def _afp_state(shot_id: str, passed: bool, sends: int, ledger_status: "str | None") -> str:
    if passed:
        return "RESULT"
    if ledger_status in ("PENDING_SEND", "UNCONFIRMED", "EXPIRED_NEEDS_RECONCILE", "RESULT_CORRUPT"):
        return "AMBIGUOUS"
    return "NOT_SENT" if sends == 0 else "AMBIGUOUS"


def normalize_run(run_dir: Path, stdout_file: "Path | None" = None, data_clips: "dict | None" = None,
                  run_roots=(), data_roots=()) -> dict:
    run_dir = Path(run_dir)
    stdout = _stdout_json(Path(stdout_file) if stdout_file else run_dir / "run_stdout.json")
    batches_dir = run_dir / "BATCHES_V2"
    ledgers = {name: _read_json(run_dir / name) for name in DISK_STATE_FILES if (run_dir / name).is_file()}

    ids = {p.name for p in batches_dir.iterdir() if p.is_dir() and BATCH_ID_RE.fullmatch(p.name)} if batches_dir.is_dir() else set()
    blob = json.dumps(stdout) + json.dumps(ledgers)
    ids |= {m.group(0) for m in BATCH_ID_RE.finditer(blob)}
    roots = [(r, "<RUN_ROOT>") for r in (str(run_dir), str(run_dir.resolve()), *map(str, run_roots))]
    roots += [(r, "<DATA_ROOT>") for r in map(str, data_roots)]
    norm = Normalizer(ids, roots)

    # request_id embeds the run-specific batch_id in its hash: map it to REQ(<batch ordinal>/<shot or kf id>) only when it
    # equals the documented derivation for this run; anything else stays verbatim (and shows as a diff)
    for bid in sorted(norm.ordinal, key=lambda b: norm.ordinal[b]):
        pre = _read_json(batches_dir / bid / f"{bid}_manifest.json")
        if isinstance(pre, dict):
            for group in ("shots", "keyframes"):
                for item in pre.get(group) or []:
                    if isinstance(item, dict):
                        norm.add_request(item.get("request_id"), norm.ordinal[bid], item.get("shot_id") or item.get("kf_id"),
                                         expected_request_id(bid, item, group))

    batches: dict = {}
    attempts: dict = {}
    clip_files: dict = {}
    for bid in sorted(norm.ordinal, key=lambda b: norm.ordinal[b]):
        label = norm.ordinal[bid]
        bdir = batches_dir / bid
        rec: dict = {"present": bdir.is_dir()}
        manifest = _read_json(bdir / f"{bid}_manifest.json") if bdir.is_dir() else None
        receipt_path = bdir / "verified_clips" / "batch_receipt.json"
        receipt = _read_json(receipt_path) if receipt_path.is_file() else None
        fingerprints_path = bdir / "render_fingerprints.json"
        rec["files"] = sorted(norm.text(str(p.relative_to(bdir)).replace("\\", "/")) for p in bdir.rglob("*") if p.is_file()) if bdir.is_dir() else []
        rec["receipt_sha256"] = norm.json_sha256(receipt_path.read_bytes()) if receipt_path.is_file() else None
        rec["fingerprints_sha256"] = norm.json_sha256(fingerprints_path.read_bytes()) if fingerprints_path.is_file() else None
        rec["manifest_sha256"] = norm.json_sha256((bdir / f"{bid}_manifest.json").read_bytes()) if manifest is not None else None
        zip_path = bdir / f"{bid}_result.zip"
        if zip_path.is_file():
            with zipfile.ZipFile(zip_path) as zf:
                rec["result_members"] = {
                    norm.text(i.filename): (norm.json_sha256(zf.read(i)) if i.filename.lower().endswith(".json") else sha256_bytes(zf.read(i)))
                    for i in sorted(zf.infolist(), key=lambda i: i.filename)}
        excluded = _excluded_names(bdir / "verified_clips") if bdir.is_dir() else set()
        if bdir.is_dir():
            for p in sorted((bdir / "verified_clips").rglob("*")) if (bdir / "verified_clips").is_dir() else []:
                if p.is_file() and p.suffix.lower() == ".mp4":
                    clip_files[f"{label}/{p.name}"] = {"decision": _decision(p.relative_to(bdir), excluded), "sha256": sha256_file(p)}
        batches[label] = rec

        receipt_by_slot = {}
        for item in (receipt or {}).get("shots", []) if isinstance(receipt, dict) else []:
            receipt_by_slot[item.get("slot_id")] = item
        failed_by_shot = {f.get("shot_id"): f for f in (receipt or {}).get("failed_shots", [])} if isinstance(receipt, dict) else {}
        if manifest:
            for shot in manifest.get("shots", []):
                item = receipt_by_slot.get(shot.get("slot_id"), {})
                attempts.setdefault(shot["shot_id"], []).append({
                    "batch": label, "slot_id": shot.get("slot_id"), "request_id": norm.text(str(shot.get("request_id"))),
                    "receipt_status": item.get("status") or ("failed" if shot["shot_id"] in failed_by_shot else None),
                    "clip_sha256": item.get("sha256")})
        else:
            fp = _read_json(fingerprints_path) if fingerprints_path.is_file() else None
            for shot_id in sorted((fp or {}).get("shots", {})):
                attempts.setdefault(shot_id, []).append({"batch": label, "slot_id": None, "request_id": None,
                                                         "receipt_status": "NO_MANIFEST", "clip_sha256": None})

    top_clips: dict = {}
    vdir = run_dir / "verified_clips"
    if vdir.is_dir():
        excluded = _excluded_names(vdir)
        for p in sorted(vdir.rglob("*")):
            if p.is_file():
                top_clips[p.name] = {"decision": _decision(p.relative_to(run_dir), excluded), "sha256": sha256_file(p)}

    remaining = set(stdout.get("remaining_shot_ids") or [])
    sends = stdout.get("sends_by_shot") or {}
    ledger_status: dict = {}
    for entries in ledgers.values():
        for e in (entries or {}).get("entries", []) if isinstance(entries, dict) else []:
            if isinstance(e, dict):
                ledger_status[e.get("shot_id") or e.get("kf_id")] = e.get("status")
    children = {}
    for shot_id in sorted(set(attempts) | set(stdout.get("takes_by_shot") or {}) | set(sends) | remaining):
        children[norm.text(shot_id)] = {
            "afp_state": _afp_state(shot_id, shot_id not in remaining, int(sends.get(shot_id, 0)), ledger_status.get(shot_id)),
            "send_attempts": int(sends.get(shot_id, 0)),
            "takes": (stdout.get("takes_by_shot") or {}).get(shot_id),
            "attempts": attempts.get(shot_id, []),
        }

    summary = {k: v for k, v in stdout.items() if k not in ("sends_by_shot", "takes_by_shot")}
    ledger_seq = {name: [norm.obj(e) for e in (data or {}).get("entries", [])] if isinstance(data, dict) else norm.obj(data)
                  for name, data in sorted(ledgers.items())}
    return {
        "summary": norm.obj(summary),
        "children": children,
        "batches": batches,
        "batch_clips": clip_files,
        "verified_clips": top_clips,
        "ledger": ledger_seq,
        "data_clips": dict(sorted((data_clips or {}).items())) if data_clips is not None else None,
    }


def clips_from_data_dir(data_dir: Path) -> dict:
    out = {}
    for p in sorted(Path(data_dir).glob("projects/*/clips/*.mp4")):
        out[p.name] = sha256_file(p)
    return out


def clips_from_sha_file(path: Path) -> dict:
    out = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if "/clips/" in line and line.strip().endswith(".mp4"):
            digest, _, name = line.strip().partition(" ")
            out[name.lstrip("*").rsplit("/", 1)[-1]] = digest
    return out


def _flatten(value: Any, prefix: str = "") -> dict:
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
        return out or {prefix: {}}
    if isinstance(value, list):
        out = {}
        for i, v in enumerate(value):
            out.update(_flatten(v, f"{prefix}[{i}]"))
        return out or {prefix: []}
    return {prefix: value}


def compare(a: dict, b: dict) -> list:
    """Short diff lines (empty = identical)."""
    fa, fb = _flatten(a), _flatten(b)
    diff = []
    for key in sorted(set(fa) | set(fb)):
        if key not in fa:
            diff.append(f"+ {key}: only in run = {fb[key]!r}")
        elif key not in fb:
            diff.append(f"- {key}: only in baseline = {fa[key]!r}")
        elif fa[key] != fb[key]:
            diff.append(f"~ {key}: baseline={fa[key]!r} run={fb[key]!r}")
    return diff


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Compare two pool_runner --simulate runs on normalized custody records.")
    ap.add_argument("baseline")
    ap.add_argument("run")
    ap.add_argument("--baseline-stdout", default=None)
    ap.add_argument("--run-stdout", default=None)
    ap.add_argument("--baseline-root", action="append", default=[], help="a run root the BASELINE recorded in its paths (repeatable)")
    ap.add_argument("--run-root", action="append", default=[], help="an extra run root of the RUN (repeatable)")
    ap.add_argument("--baseline-data-sha", default=None, help="sha256 list of the baseline data-dir files (clips)")
    ap.add_argument("--run-data-dir", default=None, help="MUSE_DATA_DIR of the run (its projects/*/clips are compared)")
    ap.add_argument("--dump", default=None, help="write both normalized records to this directory")
    args = ap.parse_args(argv)
    try:
        base_clips = run_clips = None
        if args.run_data_dir:
            sha_file = Path(args.baseline_data_sha) if args.baseline_data_sha else Path(args.baseline) / "clone_data_dir_new_files.sha256"
            base_clips, run_clips = clips_from_sha_file(sha_file), clips_from_data_dir(Path(args.run_data_dir))
        a = normalize_run(Path(args.baseline), Path(args.baseline_stdout) if args.baseline_stdout else None, base_clips,
                          args.baseline_root)
        b = normalize_run(Path(args.run), Path(args.run_stdout) if args.run_stdout else None, run_clips, args.run_root,
                          [args.run_data_dir] if args.run_data_dir else [])
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        print(f"B14_PARITY_ERROR: {exc}", file=sys.stderr)
        return 2
    if args.dump:
        out = Path(args.dump)
        out.mkdir(parents=True, exist_ok=True)
        (out / "baseline.normalized.json").write_text(json.dumps(a, indent=2, sort_keys=True), encoding="utf-8")
        (out / "run.normalized.json").write_text(json.dumps(b, indent=2, sort_keys=True), encoding="utf-8")
    diff = compare(a, b)
    if diff:
        print(f"B14_PARITY_FAIL: {len(diff)} difference(s) after normalization")
        for line in diff[:40]:
            print(line[:300])
        return 1
    print(f"B14_PARITY_OK: {len(a['children'])} children, {len(a['batches'])} batches, {len(_flatten(a))} fields identical")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
