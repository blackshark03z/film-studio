"""Draw and approve the readable-insert stills of a Muse project (``world_rules.readable_insert_v1``).

    python tools/readable_insert.py draw <project> [--ids S3,S7] [--redo] [--timeout 300] [--dry-run]
    python tools/readable_insert.py approve <project> <shot_id> --reviewer "agent:tech-lead ..." --text-seen "<the text you read on the page>"

``draw``: for every shot whose ``readable_insert`` is planned (shots_manifest.json) and whose ``assets/inserts/<shot>.png``
is missing, one ``codex exec`` (ChatGPT login, no API key, same route as ``tools/codex_stills.py``) draws the page from
``studio_face.readable_insert.insert_prompt`` (it asks FOR the text; the keyframe builder is not involved). The PNG is
copied in and ``assets/inserts/<shot>.provenance.json`` records its sha256 with ``text_verified: false``.
Both commands do nothing unless ``story_bible.json`` has the flag on.

``approve``: a reviewer opens the PNG, reads the drawn text and, if it equals the planned text character for character,
records ``text_verified: true``. There is no OCR in the stack and Codex can misspell "$24,800", so the assembler overlays
an insert only after this step (and only while the file's sha256 still matches).

Exit: 0 ok, 1 some shot not drawn, 2 usage error, 3 quota-out. Never run from tests (tests inject a runner).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "src", ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from studio_face import readable_insert as ri  # noqa: E402
import codex_stills as cs  # noqa: E402

Runner = Callable[[list, str, float, str], tuple]


def flag_on(project: Path) -> bool:
    try:
        return ri.enabled(json.loads((project / "story_bible.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return False


def planned(project: Path) -> dict:
    """shot id -> normalised insert spec for every shot of the manifest that plans one; empty with the flag OFF (a
    stale manifest field never draws)."""
    if not flag_on(project):
        return {}
    man = json.loads((project / "shots_manifest.json").read_text(encoding="utf-8"))
    shots = man.get("shots") if isinstance(man, dict) else man
    out = {}
    for s in shots or []:
        sp = ri.spec(s)
        if sp and s.get("shot_id"):
            out[str(s["shot_id"])] = sp
    return out


def draw(project: Path, ids: Optional[set] = None, redo: bool = False, exe: str = "codex",
         runner: Runner = cs.subprocess_runner, timeout_s: float = cs.CALL_TIMEOUT_S, dry_run: bool = False) -> dict:
    """Draw the missing insert stills. Returns ``{"drawn": [...], "failed": {shot: reason}, "quota_out": bool}``."""
    res: dict = {"drawn": [], "failed": {}, "quota_out": False, "planned": []}
    for sid, sp in sorted(planned(project).items()):
        if ids and sid not in ids:
            continue
        dest = ri.asset_path(project, sid)
        if dest.exists() and ri.load_record(project, sid) is not None and not redo:
            continue
        res["planned"].append(sid)
        if dry_run:
            continue
        tmp = Path(tempfile.mkdtemp(prefix=f"insert_{sid[:24]}_"))
        out_file = tmp / "last.txt"
        argv = [exe, "exec", "--skip-git-repo-check", "-s", "read-only", "--color", "never", "-o", str(out_file), "-"]
        prompt = (ri.insert_prompt(sp["text"])
                  + "\nWhen the image is saved, reply with only the absolute file path of the PNG, nothing else.\n")
        try:
            rc, so, se = runner(argv, prompt, timeout_s, str(tmp))
        except subprocess.TimeoutExpired:
            rc, so, se = -9, "", "TIMEOUT"
        last = out_file.read_text(encoding="utf-8", errors="replace") if out_file.exists() else ""
        png = cs.parse_png_path(last) if rc == 0 else None
        if png is None and cs.LIMIT_RE.search(" ".join((last, so[-4000:], se[-4000:]))):
            res["quota_out"] = True
            res["failed"][sid] = "RATE_LIMIT"
            shutil.rmtree(tmp, ignore_errors=True)
            break
        if png is None:
            res["failed"][sid] = "TIMEOUT" if rc == -9 else ("NO_IMAGE" if rc == 0 else f"CODEX_EXIT_{rc}")
            shutil.rmtree(tmp, ignore_errors=True)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(png, dest)
        # the shot's own record, written right after its PNG (a PNG with no record counts as not drawn)
        ri.save_record(project, sid, {"text": sp["text"], "sha256": ri.sha256_file(dest), "source": cs.SOURCE,
                                      "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                                      "text_verified": False, "drawn_at": cs.now_iso(time.time())})
        shutil.rmtree(tmp, ignore_errors=True)
        res["drawn"].append(sid)
    return res


def approve(project: Path, shot_id: str, reviewer: str, text_seen: Optional[str] = None) -> str:
    """Record that ``reviewer`` read the drawn page of ``shot_id``. ``text_seen`` (the reviewer's transcription of the
    page) is required and must equal the planned text; the PNG must still be the one ``draw`` recorded for that text,
    so a replaced file or a changed plan is never certified by a transcription of something else. Returns "" on
    success, else the reason."""
    sp = planned(project).get(shot_id)
    png = ri.asset_path(project, shot_id)
    rec = ri.load_record(project, shot_id)
    if sp is None:
        return f"{shot_id} plans no readable_insert"
    if not png.is_file() or rec is None:
        return f"{shot_id} has no drawn insert to approve"
    if not reviewer.strip():
        return "a reviewer name is required"
    if not isinstance(text_seen, str) or not text_seen.strip():
        return "the reviewer must transcribe the text drawn on the page (--text-seen)"
    if " ".join(text_seen.split()) != sp["text"]:
        return "the text the reviewer read differs from the planned text; redraw it"
    digest = ri.sha256_file(png)     # hashed once: the digest checked is the digest certified
    if rec.get("sha256") != digest or " ".join(str(rec.get("text") or "").split()) != sp["text"]:
        return "the page changed or was drawn for another text since `draw`; redraw it (draw --redo)"
    ri.save_record(project, shot_id, {**rec, "text": sp["text"], "sha256": digest, "text_verified": True,
                                      "reviewer": reviewer.strip(), "verified_at": cs.now_iso(time.time())})
    return ""


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draw")
    d.add_argument("project", type=Path)
    d.add_argument("--ids", default="")
    d.add_argument("--redo", action="store_true")
    d.add_argument("--timeout", type=float, default=cs.CALL_TIMEOUT_S)
    d.add_argument("--dry-run", action="store_true")
    a_ = sub.add_parser("approve")
    a_.add_argument("project", type=Path)
    a_.add_argument("shot_id")
    a_.add_argument("--reviewer", required=True)
    a_.add_argument("--text-seen", required=True)
    a = ap.parse_args(argv)
    project = a.project.resolve()
    if not (project / "shots_manifest.json").exists():
        print("[readable_insert] no shots_manifest.json; compile first", file=sys.stderr)
        return 2
    if not flag_on(project):
        print(f"[readable_insert] world_rules.{ri.FLAG} is not on in story_bible.json", file=sys.stderr)
        return 2
    if a.cmd == "approve":
        why = approve(project, a.shot_id, a.reviewer, a.text_seen)
        print("[readable_insert] approved" if not why else f"[readable_insert] NOT approved: {why}")
        return 0 if not why else 1
    ids = {x.strip() for x in a.ids.split(",") if x.strip()}
    exe = "codex" if a.dry_run else cs.find_codex_exe()
    res = draw(project, ids or None, a.redo, exe=exe, timeout_s=a.timeout, dry_run=a.dry_run)
    print(f"[readable_insert] planned {res['planned']} drawn {res['drawn']} failed {res['failed']} "
          f"quota_out={res['quota_out']}")
    if res["quota_out"]:
        return 3
    return 0 if not res["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
