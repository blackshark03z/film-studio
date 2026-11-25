"""Draw a Muse project's missing scene keyframes with ChatGPT image_gen through the Codex CLI (headless).

    python tools/codex_stills.py <project> [--ids KEY_OR_SHOT,...] [--redo KEY_OR_SHOT,...] [--workers 2]
                                 [--note "extra direction"] [--timings <jsonl>] [--dry-run]

Route (Owner-authorised for the GPT-stills speed test only): one ``codex exec`` per still, on the ChatGPT login of the
local Codex CLI (``auth_mode chatgpt``: no API key, no API billing). The paid ``scripts/image_gen.py`` API fallback is
never used. Auth files are never read or printed.

Per still:
1. the prompt and references come from the pipeline's own planner (``KeyframeComposer.plan_missing_scene_keyframes``:
   character anchors + location plate, the compiled 16:9 still prompt);
2. ``codex exec --skip-git-repo-check -s read-only --color never -i <ref>... -o <last.txt> -`` with the prompt on stdin;
   the saved PNG path is parsed from the last message (timeout 300 s per call);
3. the PNG is copied into ``assets/keyframes/_codex/``, checked with ``verify_keyframe_image`` (16:9, not flat/tiny)
   and ``kf_check.check_keyframes`` (face count, identity, lead cosine, axis) on every shot that uses the key;
4. PASS -> ``assets/keyframes/<key>.png`` + ``keyframes_index.json`` + ``keyframes_provenance.json`` (source
   "ChatGPT image_gen via Codex CLI", sha256, prompt sha256, refs, attempts, wall). One retry with the kf_check
   correction on a failed check, then the still is FLAGGED (not registered).

Character views (``--views all|CHAR,...``): front, 3/4 left, 3/4 right, profile, back, full body standing per
character, drawn from its anchor (neutral, mid-grey backdrop, no props) into ``assets/anchors/views/<char>__<view>.png``
(+ ``views_provenance.json``); gate = 16:9 image check + SFace identity vs the bible's references (cos >= LEAD_ID_MIN,
one face; back view: no face check; profile without a detected face: INCONCLUSIVE, the agent decides). The bible is not
changed. ``--ref-views <dir>`` then gives each still the closest-angle view per character + the plate (<= 3 refs).

Parallel: ``--workers`` concurrent calls (2-3). A rate/usage-limit answer drops the pool to 1 worker and retries that
still once; a second limit answer is QUOTA_OUT: every still not yet started is skipped and the run exits 3.
Exit: 0 all registered, 1 some flagged/failed, 2 usage error, 3 quota-out.
The image creative look and the approval stay with the reviewing agent (OWNER_POLICY delegation); recompile after.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

SOURCE = "ChatGPT image_gen via Codex CLI"
CALL_TIMEOUT_S = 300
MAX_ATTEMPTS = 2  # one retry per still on a failed check
LIMIT_RE = re.compile(r"rate[ _-]?limit|usage[ _-]?limit|quota|too many requests|\b429\b|limit reached", re.I)
PNG_RE = re.compile(r"([A-Za-z]:[\\/][^\s`'\"<>|*?]+?\.png|/[^\s`'\"<>|*?]+?\.png)", re.I)

# runner(argv, stdin_text, timeout_s, cwd) -> (returncode, stdout, stderr); raises subprocess.TimeoutExpired on timeout
Runner = Callable[[list[str], str, float, str], tuple[int, str, str]]
# checker(project_dir, items) -> kf_check.check_keyframes result
Checker = Callable[[Path, list[dict[str, Any]]], dict[str, Any]]


def subprocess_runner(argv: list[str], stdin_text: str, timeout_s: float, cwd: str) -> tuple[int, str, str]:
    p = subprocess.run(argv, input=stdin_text, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout_s, cwd=cwd)
    return p.returncode, p.stdout or "", p.stderr or ""


def find_codex_exe() -> str:
    """``CODEX_EXE`` if set, else the newest OpenAI.Codex* Appx package that ships app/resources/codex.exe."""
    env = os.environ.get("CODEX_EXE")
    if env:
        return env
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "(Get-AppxPackage -Name 'OpenAI.Codex*') | ForEach-Object { $_.InstallLocation }"],
                         capture_output=True, text=True, timeout=60).stdout
    found = [Path(line.strip()) / "app" / "resources" / "codex.exe" for line in out.splitlines() if line.strip()]
    found = [p for p in found if p.exists()]
    if not found:
        raise FileNotFoundError("codex.exe not found in any OpenAI.Codex* package (set CODEX_EXE)")
    return str(sorted(found, key=lambda p: p.parent.parent.parent.name)[-1])


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now_iso(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat(timespec="seconds")


def ref_label(path: Path, names: dict[str, str]) -> str:
    stem = path.stem
    if "__master_plate" in stem:
        return f"location plate of {stem.split('__')[0]} (use it for the set, light and palette only)"
    cid = stem.split("__")[0]
    who = names.get(cid, cid)
    view = stem.split("__")[1].replace("_", " ") if "__" in stem else "portrait"
    if view == "back":
        return f"reference back view of {who} (keep this exact hair, build and clothes)"
    return f"reference {view} of {who} (keep this exact face, hair, skin tone, build and clothes)"


# Character reference views (--views): drawn from the character's anchor, neutral, grey backdrop, no props.
VIEWS: dict[str, str] = {
    "front": "front view: facing the camera straight on, framed from the top of the head to mid-chest",
    "three_quarter_left": "three-quarter view: head and body turned toward screen-left (the viewer sees more of the "
                          "right side of the face), framed from the top of the head to mid-chest",
    "three_quarter_right": "three-quarter view: head and body turned toward screen-right (the viewer sees more of the "
                           "left side of the face), framed from the top of the head to mid-chest",
    "profile": "strict side profile facing screen-left, framed from the top of the head to mid-chest",
    "back": "seen from behind and slightly to one side, like the foreground figure of an over-the-shoulder shot: back "
            "of the head, shoulders and upper back; the face is not visible",
    "full_body_standing": "full body standing upright, head to shoes inside the frame, arms relaxed at the sides, "
                          "facing the camera",
}
NO_FACE_VIEWS = {"back"}          # no face check
INCONCLUSIVE_OK_VIEWS = {"profile"}  # SFace often finds no face in a strict profile: the reviewing agent decides
HUMAN_NOUN_RE = re.compile(r"\b(boy|girl|man|woman|teen(?:ager)?|child|kid|lady)\b", re.I)


def view_prompt(char: dict[str, Any], view: str) -> str:
    name = char.get("name") or char.get("id")
    look = (char.get("look_verbatim") or "").strip().rstrip(".")
    return (f"Character reference photo of {name}" + (f": {look}" if look else "") + f". {VIEWS[view]}. "
            "Same face, hair, skin tone, build and clothes as the reference image. Neutral expression, mouth closed, "
            "eyes open. Plain mid-grey seamless studio backdrop, even soft light, nothing in the hands, no props, no "
            "other people. The figure is centred in a 16:9 frame.")


@dataclass
class ViewItem:
    kf_id: str  # <char_id>__<view>
    prompt: str
    reference_images: list[Path]
    aspect_ratio: str = "16:9"


def _side(text: Any) -> Optional[str]:
    t = str(text or "").lower()
    return "left" if "screen-left" in t or "screen left" in t else ("right" if "screen-right" in t or "screen right" in t
                                                                      else None)


def _mentions(text: str, char: dict[str, Any]) -> bool:
    t = (text or "").lower()
    name = str(char.get("name") or "").lower()
    if name and re.search(rf"\b{re.escape(name)}\b", t):
        return True
    noun = HUMAN_NOUN_RE.search((char.get("look_verbatim") or "")[:80])
    return bool(noun and re.search(rf"\b{noun.group(1).lower()}\b", t))


def pick_view(shot: dict[str, Any], char: dict[str, Any]) -> str:
    """The reference view closest to how this character appears in this shot."""
    framing = str(shot.get("framing") or "").lower()
    angle = str(shot.get("camera_angle") or "").lower()
    ots = "over-the-shoulder" in framing or "over the shoulder" in framing or "ots" in framing.split() \
        or ("shoulder" in angle and "over" in angle)
    if ots and "shoulder" in angle and _mentions(angle, char):
        return "back"
    if "profile" in framing or "profile" in angle:
        return "profile"
    if any(w in framing for w in ("wide", "full shot", "full-body", "full body", "establishing")):
        return "full_body_standing"
    side = _side(char.get("axis_gaze"))
    return {"left": "three_quarter_left", "right": "three_quarter_right"}.get(side or "", "front")


def build_prompt(still_prompt: str, refs: list[Path], names: dict[str, str], note: str = "") -> str:
    lines = ["Use your image generation tool to draw ONE new image (do not edit, crop or return a reference image)."]
    if refs:
        lines.append("Attached reference images, in order:")
        lines += [f"Image {i}: {ref_label(p, names)}." for i, p in enumerate(refs, 1)]
    lines += [
        "Output: one 16:9 landscape photographic film still. People keep the faces and clothes of their reference "
        "images. No text, letters, captions, watermarks or logos anywhere.",
        "",
        "Still description:",
        still_prompt.strip(),
    ]
    if note:
        lines += ["", "Correction for this attempt: " + note.strip()]
    lines += ["", "When the image is saved, reply with only the absolute file path of the PNG, nothing else."]
    return "\n".join(lines) + "\n"


def parse_png_path(text: str) -> Optional[Path]:
    """Last PNG path in the agent's last message that exists on disk."""
    for m in reversed(PNG_RE.findall(text or "")):
        p = Path(m.strip().strip("`'\".,)("))
        if p.exists():
            return p
    return None


class Limiter:
    """Concurrency gate whose limit can drop while running (rate limit -> 1 worker)."""

    def __init__(self, limit: int) -> None:
        self.limit, self.active, self.cv = max(1, limit), 0, threading.Condition()

    def __enter__(self) -> "Limiter":
        with self.cv:
            while self.active >= self.limit:
                self.cv.wait()
            self.active += 1
        return self

    def __exit__(self, *exc: Any) -> None:
        with self.cv:
            self.active -= 1
            self.cv.notify_all()

    def drop_to_one(self) -> None:
        with self.cv:
            self.limit = 1


@dataclass
class StillResult:
    kf_id: str
    shots: list[str]
    status: str = "PENDING"  # REGISTERED | FLAGGED | FAILED | QUOTA_OUT | SKIPPED_QUOTA
    attempts: list[dict[str, Any]] = field(default_factory=list)
    path: Optional[str] = None
    sha256: Optional[str] = None
    wall_s: float = 0.0
    rate_limited: int = 0


class CodexStills:
    def __init__(self, project: Path, *, exe: str, runner: Runner = subprocess_runner, checker: Optional[Checker] = None,
                 workers: int = 2, timeout_s: float = CALL_TIMEOUT_S, note: str = "", timings: Optional[Path] = None,
                 log: Callable[[str], None] = print, ref_views: Optional[Path] = None) -> None:
        self.project = Path(project)
        self.ref_views = Path(ref_views) if ref_views else None
        self.timing_stage = "stills_image"
        self.exe, self.runner, self.timeout_s, self.note = exe, runner, timeout_s, note
        self.checker = checker or self._default_checker
        self.limiter = Limiter(workers)
        self.workers = max(1, workers)
        self.timings, self.log = timings, log
        self.kf_dir = self.project / "assets" / "keyframes"
        self.work_dir = self.kf_dir / "_codex"
        self.lock = threading.Lock()
        self.quota_out = threading.Event()
        self.rate_events = 0
        self.bible = json.loads((self.project / "story_bible.json").read_text(encoding="utf-8"))
        manifest = json.loads((self.project / "shots_manifest.json").read_text(encoding="utf-8"))
        self.manifest = manifest
        self.shots = manifest.get("shots", []) if isinstance(manifest, dict) else manifest
        self.names = {c["id"]: c.get("name") or c["id"] for c in self.bible.get("characters", []) if c.get("id")}
        self.chars = {c["id"]: c for c in self.bible.get("characters", []) if c.get("id")}

    def view_refs(self, kf_id: str, refs: list[Path]) -> list[Path]:
        """--ref-views: per character in the key's first shot its closest-angle view (when drawn), then the location
        plate; at most 3 references. Characters without a view file keep the planner's reference."""
        if not self.ref_views:
            return refs
        shots = self.shots_for(kf_id)
        shot = self._shot(shots[0]) if shots else {}
        plates = [r for r in refs if "__master_plate" in r.stem]
        others = [r for r in refs if "__master_plate" not in r.stem]
        people: list[Path] = []
        for cid in shot.get("characters_present") or []:
            char = self.chars.get(cid)
            view = self.ref_views / f"{cid}__{pick_view(shot, char)}.png" if char else None
            if view is not None and view.is_file():
                people.append(view)
            else:
                people += [r for r in others if r.stem.split("__")[0] == cid][:1]
        people += [r for r in others if r.stem.split("__")[0] not in {p.stem.split("__")[0] for p in people}]
        return (people[:3 - min(1, len(plates))] + plates[:1])[:3]

    # -- helpers ------------------------------------------------------------------------------------------------
    @staticmethod
    def _default_checker(project: Path, items: list[dict[str, Any]]) -> dict[str, Any]:
        from film_pipeline.agentic.kf_check import check_keyframes
        return check_keyframes(project, items)

    def shots_for(self, kf_id: str) -> list[str]:
        return [str(s["shot_id"]) for s in self.shots if s.get("keyframe_key") == kf_id]

    def _shot(self, shot_id: str) -> dict[str, Any]:
        return next((s for s in self.shots if str(s.get("shot_id")) == shot_id), {})

    def _index_path(self) -> Path:
        return self.kf_dir / "keyframes_index.json"

    def _read_json(self, p: Path) -> dict[str, Any]:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def _write_json(self, p: Path, data: dict[str, Any]) -> None:
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)

    def _timing(self, row: dict[str, Any]) -> None:
        if self.timings:
            with self.lock, open(self.timings, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")

    def resolve_keys(self, wanted: list[str]) -> set[str]:
        keys: set[str] = set()
        for w in wanted:
            sh = self._shot(w)
            keys.add(str(sh["keyframe_key"]) if sh.get("keyframe_key") else w)
        return keys

    def set_aside(self, keys: set[str]) -> list[str]:
        """--redo: move the registered still of each key aside (never deleted) and drop it from the index."""
        idx, moved = self._read_json(self._index_path()), []
        replaced = self.work_dir / "replaced"
        for k in sorted(keys):
            cur = self.kf_dir / f"{k}.png"
            if cur.exists():
                replaced.mkdir(parents=True, exist_ok=True)
                shutil.move(str(cur), str(replaced / f"{k}__{int(time.time())}.png"))
                moved.append(k)
            idx.pop(k, None)
        if self._index_path().exists() or idx:
            self._write_json(self._index_path(), idx)
        return moved

    def plan(self, keys: Optional[set[str]] = None) -> list[Any]:
        from muse_studio.core.keyframe_composer import KeyframeComposer
        items = KeyframeComposer.plan_missing_scene_keyframes(self.bible, self.manifest, self.project)
        return [it for it in items if keys is None or it.kf_id in keys]

    # -- one still ----------------------------------------------------------------------------------------------
    def _call(self, kf_id: str, attempt: int, refs: list[Path], prompt: str) -> dict[str, Any]:
        tmp = Path(tempfile.mkdtemp(prefix=f"codex_{kf_id[:24]}_"))
        out_file = tmp / "last.txt"
        argv = [self.exe, "exec", "--skip-git-repo-check", "-s", "read-only", "--color", "never"]
        for r in refs:
            argv += ["-i", str(r)]
        argv += ["-o", str(out_file), "-"]
        t0 = time.time()
        rec: dict[str, Any] = {"attempt": attempt, "start": now_iso(t0)}
        try:
            rc, so, se = self.runner(argv, prompt, self.timeout_s, str(tmp))
        except subprocess.TimeoutExpired:
            rc, so, se = -9, "", "TIMEOUT"
        t1 = time.time()
        last = out_file.read_text(encoding="utf-8", errors="replace") if out_file.exists() else ""
        rec.update(end=now_iso(t1), wall_s=round(t1 - t0, 1), rc=rc)
        png = parse_png_path(last) if rc == 0 else None
        if png is None and LIMIT_RE.search(" ".join((last, so[-4000:], se[-4000:]))):
            rec["outcome"] = "RATE_LIMIT"
        elif rc == -9:
            rec["outcome"] = "TIMEOUT"
        elif png is None:
            rec["outcome"] = "NO_IMAGE" if rc == 0 else f"CODEX_EXIT_{rc}"
            rec["last_message"] = last.strip()[:300]
        else:
            rec["outcome"] = "DRAWN"
            rec["codex_png"] = str(png)
        shutil.rmtree(tmp, ignore_errors=True)
        return rec

    def _check(self, kf_id: str, shots: list[str], img: Path) -> tuple[bool, dict[str, Any]]:
        from muse_studio.core.keyframe_composer import KeyframeComposer
        ok, errs, metrics = KeyframeComposer.verify_keyframe_image(img)
        info: dict[str, Any] = {"image_ok": ok, "image_errors": errs,
                                "size": [metrics.get("width"), metrics.get("height")],
                                "image_warnings": metrics.get("warnings", [])}
        if not ok:
            return False, info
        res = self.checker(self.project, [{"slot_id": kf_id, "shot_id": s, "path": str(img)} for s in shots])
        if res.get("status") != "RUN":
            raise RuntimeError(f"kf_check NOT_RUN: {res.get('reason')}")
        verdicts, passed, correction = {}, True, ""
        for r in res.get("results", []):
            v = r.get("verdict")
            sh = self._shot(str(r.get("shot_id")))
            facial = bool(sh.get("characters_present")) and sh.get("lead_face_required") is not False
            verdicts[str(r.get("shot_id"))] = {"verdict": v, "reasons": r.get("reasons", []),
                                               "lead_cos": (r.get("items", {}).get("lead") or {}).get("cos")
                                               if isinstance(r.get("items", {}).get("lead"), dict) else None}
            if v == "FAIL" or (v != "PASS" and facial):
                passed = False
                correction = correction or r.get("correction") or ""
        info.update(kf_check=verdicts, correction=correction)
        return passed, info

    def draw(self, item: Any) -> StillResult:
        kf_id = item.kf_id
        res = StillResult(kf_id=kf_id, shots=self.shots_for(kf_id))
        refs = self.view_refs(kf_id, [Path(p) for p in item.reference_images])
        note, attempt, limit_retries = self.note, 0, 0
        t_start = time.time()
        while attempt < MAX_ATTEMPTS:
            if self.quota_out.is_set():
                res.status = "SKIPPED_QUOTA"
                break
            prompt = build_prompt(item.prompt, refs, self.names, note)
            with self.limiter:
                if self.quota_out.is_set():
                    res.status = "SKIPPED_QUOTA"
                    break
                rec = self._call(kf_id, attempt + 1, refs, prompt)
            rec["prompt_sha256"] = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
            self._timing({"stage": self.timing_stage, "shot": kf_id, "start": rec["start"], "end": rec["end"],
                          "wall_s": rec["wall_s"], "outcome": rec["outcome"],
                          "note": f"attempt {rec['attempt']} workers {self.limiter.limit}"})
            res.attempts.append(rec)
            if rec["outcome"] == "RATE_LIMIT":
                res.rate_limited += 1
                with self.lock:
                    self.rate_events += 1
                    first = self.rate_events == 1
                if first and limit_retries == 0:
                    self.limiter.drop_to_one()
                    self.log(f"[codex_stills] {kf_id}: rate/usage limit -> 1 worker, retry once")
                    limit_retries += 1
                    continue  # the limit retry does not use up the check retry
                self.quota_out.set()
                res.status = "QUOTA_OUT"
                self.log(f"[codex_stills] {kf_id}: second rate/usage limit -> QUOTA_OUT, stills stop")
                break
            attempt += 1
            if rec["outcome"] != "DRAWN":
                continue
            self.work_dir.mkdir(parents=True, exist_ok=True)
            cand = self.work_dir / f"{kf_id}__a{rec['attempt']}_{int(time.time())}.png"
            shutil.copy2(rec["codex_png"], cand)
            rec["candidate"] = str(cand)
            rec["sha256"] = sha256(cand)
            ok, info = self._check(kf_id, res.shots, cand)
            rec["check"] = info
            if ok:
                self._register(kf_id, cand, rec, res, refs)
                break
            note = "; ".join(x for x in (self.note, info.get("correction") or "",
                                          "; ".join(info.get("image_errors") or [])) if x)
        if res.status == "PENDING":
            res.status = "FLAGGED" if any(a.get("outcome") == "DRAWN" for a in res.attempts) else "FAILED"
        res.wall_s = round(time.time() - t_start, 1)
        self.log(f"[codex_stills] {kf_id}: {res.status} after {len(res.attempts)} call(s), {res.wall_s} s")
        return res

    def _register(self, kf_id: str, cand: Path, rec: dict[str, Any], res: StillResult, refs: list[Path]) -> None:
        from muse_studio.core.film_ledger_lock import write_design_bytes
        dest = self.kf_dir / f"{kf_id}.png"
        write_design_bytes(self.project, dest, cand.read_bytes())
        digest = sha256(dest)
        with self.lock:
            idx = self._read_json(self._index_path())
            idx[kf_id] = str(dest)
            self._write_json(self._index_path(), idx)
            prov_path = self.kf_dir / "keyframes_provenance.json"
            prov = self._read_json(prov_path)
            prov[kf_id] = {"source": SOURCE, "sha256": digest, "prompt_sha256": rec["prompt_sha256"],
                           "refs": [str(r) for r in refs], "shots": res.shots, "attempts": len(res.attempts),
                           "registered_at": now_iso(time.time()), "kf_check": rec["check"].get("kf_check"),
                           "approval": "pending agent creative review"}
            self._write_json(prov_path, prov)
        res.status, res.path, res.sha256 = "REGISTERED", str(dest), digest

    # -- run ----------------------------------------------------------------------------------------------------
    def run(self, items: list[Any]) -> dict[str, Any]:
        t0 = time.time()
        with cf.ThreadPoolExecutor(max_workers=self.workers) as pool:
            results = list(pool.map(self.draw, items))
        t1 = time.time()
        counts: dict[str, int] = {}
        for r in results:
            counts[r.status] = counts.get(r.status, 0) + 1
        return {"project": str(self.project), "source": SOURCE, "start": now_iso(t0), "end": now_iso(t1),
                "wall_s": round(t1 - t0, 1), "workers": self.workers, "final_workers": self.limiter.limit,
                "quota_out": self.quota_out.is_set(), "counts": counts,
                "stills": [r.__dict__ for r in results]}


# face_checker(project_dir, char, image) -> {"status": "RUN"|"NO_FACE"|"NO_REF", "faces": n, "cos": best or None}
FaceChecker = Callable[[Path, dict[str, Any], Path], dict[str, Any]]


class CodexViews(CodexStills):
    """--views: neutral reference views of each character, drawn from its anchor into ``assets/anchors/views/``.
    The story bible is not changed (kf_check keeps the same identity references for every still)."""

    def __init__(self, project: Path, *, face_checker: Optional[FaceChecker] = None, out_dir: Optional[Path] = None,
                 **kw: Any) -> None:
        super().__init__(project, **kw)
        self.out_dir = Path(out_dir) if out_dir else self.project / "assets" / "anchors" / "views"
        self.work_dir = self.out_dir / "_codex"
        self.face_checker = face_checker or self._default_face_checker
        self.timing_stage = "char_refs_image"
        self._refs_cache: dict[str, Any] = {}

    def _default_face_checker(self, project: Path, char: dict[str, Any], img: Path) -> dict[str, Any]:
        from film_pipeline.agentic.kf_check import face_features, reference_embeddings
        cid = str(char["id"])
        with self.lock:
            if cid not in self._refs_cache:
                self._refs_cache[cid] = reference_embeddings(project, [char])
        refs = self._refs_cache[cid]
        if not refs.get(cid):
            return {"status": "NO_REF", "faces": 0, "cos": None}
        faces = face_features(img, refs) or []
        if not faces:
            return {"status": "NO_FACE", "faces": 0, "cos": None}
        return {"status": "RUN", "faces": len(faces), "cos": round(max(f["cos"][cid] for f in faces), 3)}

    def plan_views(self, char_ids: list[str], views: Optional[list[str]] = None) -> list[ViewItem]:
        anchors = self.project / "assets" / "anchors"
        items = []
        for cid in char_ids:
            char = self.chars[cid]
            anchor = anchors / str(char.get("anchor_image") or f"{cid}.png")
            body = anchors / str((char.get("turnaround_images") or {}).get("full_body") or "")
            for v in views or list(VIEWS):
                refs = [anchor] + ([body] if v in ("full_body_standing", "back") and body.is_file() else [])
                items.append(ViewItem(f"{cid}__{v}", view_prompt(char, v), refs))
        return items

    def shots_for(self, kf_id: str) -> list[str]:
        return []

    def view_refs(self, kf_id: str, refs: list[Path]) -> list[Path]:
        return refs

    def _check(self, kf_id: str, shots: list[str], img: Path) -> tuple[bool, dict[str, Any]]:
        from film_pipeline.agentic.kf_check import LEAD_ID_MIN
        from muse_studio.core.keyframe_composer import KeyframeComposer
        cid, view = kf_id.split("__", 1)
        ok, errs, metrics = KeyframeComposer.verify_keyframe_image(img)
        info: dict[str, Any] = {"image_ok": ok, "image_errors": errs,
                                "size": [metrics.get("width"), metrics.get("height")]}
        if not ok:
            return False, info
        if view in NO_FACE_VIEWS:
            info.update(face={"status": "SKIPPED"}, verdict="PASS_NO_FACE_CHECK", correction="")
            return True, info
        face = self.face_checker(self.project, self.chars[cid], img)
        info["face"] = face
        who = self.names.get(cid, cid)
        if face.get("status") == "NO_REF":
            raise RuntimeError(f"no reference face for {cid}")
        if face.get("status") == "NO_FACE":
            if view in INCONCLUSIVE_OK_VIEWS:
                info.update(verdict="INCONCLUSIVE", correction="")
                return True, info
            info.update(verdict="FAIL", correction=f"{who}'s face must be clearly visible and sharp")
            return False, info
        if face.get("faces", 0) > 1:
            info.update(verdict="FAIL", correction=f"only {who}, one person, nobody else in the frame")
            return False, info
        if (face.get("cos") or 0) < LEAD_ID_MIN:
            info.update(verdict="FAIL", correction=f"{who}'s face must match the reference image exactly: same face "
                                                   "shape, features, skin tone, hair and age")
            return False, info
        info.update(verdict="PASS", correction="")
        return True, info

    def _register(self, kf_id: str, cand: Path, rec: dict[str, Any], res: StillResult, refs: list[Path]) -> None:
        dest = self.out_dir / f"{kf_id}.png"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".png.tmp")
        shutil.copy2(cand, tmp)
        os.replace(tmp, dest)
        digest = sha256(dest)
        with self.lock:
            prov_path = self.out_dir / "views_provenance.json"
            prov = self._read_json(prov_path)
            prov[kf_id] = {"source": SOURCE, "sha256": digest, "prompt_sha256": rec["prompt_sha256"],
                           "refs": [str(r) for r in refs], "attempts": len(res.attempts),
                           "registered_at": now_iso(time.time()), "check": rec["check"],
                           "approval": "pending agent creative review"}
            self._write_json(prov_path, prov)
        res.status, res.path, res.sha256 = "REGISTERED", str(dest), digest


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("project", type=Path)
    ap.add_argument("--ids", default="", help="keyframe keys or shot ids to draw (default: every missing one)")
    ap.add_argument("--redo", default="", help="keys or shot ids whose registered still is moved aside and redrawn")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=CALL_TIMEOUT_S)
    ap.add_argument("--note", default="", help="extra direction appended to every prompt of this run")
    ap.add_argument("--timings", type=Path, default=None, help="append one row per codex call to this JSONL")
    ap.add_argument("--report", type=Path, default=None, help="run report JSON (default <project>/_review/)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, call nothing")
    ap.add_argument("--views", default="", help="draw character reference views instead of stills: character ids "
                                                "(comma) or 'all' (every character in the manifest)")
    ap.add_argument("--view-list", default="", help=f"--views subset (default all: {','.join(VIEWS)})")
    ap.add_argument("--ref-views", type=Path, default=None,
                    help="stills: use the closest-angle view from this folder per character (max 3 refs per still)")
    a = ap.parse_args(argv)
    project = a.project.resolve()
    if not (project / "shots_manifest.json").exists():
        print("[codex_stills] no shots_manifest.json; compile first", file=sys.stderr)
        return 2
    exe = "codex" if a.dry_run else find_codex_exe()
    split = lambda s: [x.strip() for x in s.split(",") if x.strip()]  # noqa: E731
    if a.views:
        cv = CodexViews(project, exe=exe, workers=a.workers, timeout_s=a.timeout, note=a.note, timings=a.timings)
        in_manifest = {c for s in cv.shots for c in (s.get("characters_present") or [])}
        chars = sorted(in_manifest & set(cv.chars)) if a.views == "all" else split(a.views)
        views = split(a.view_list) or None
        if any(c not in cv.chars for c in chars) or any(v not in VIEWS for v in views or []):
            print("[codex_stills] unknown character id or view", file=sys.stderr)
            return 2
        redo = set(split(a.redo))
        items = [it for it in cv.plan_views(chars, views)
                 if it.kf_id in redo or not (cv.out_dir / f"{it.kf_id}.png").exists()]
        cs: CodexStills = cv
    else:
        cs = CodexStills(project, exe=exe, workers=a.workers, timeout_s=a.timeout, note=a.note, timings=a.timings,
                         ref_views=a.ref_views.resolve() if a.ref_views else None)
        redo = cs.resolve_keys(split(a.redo))
        if redo and not a.dry_run:
            cs.log(f"[codex_stills] set aside: {cs.set_aside(redo)}")
        wanted = cs.resolve_keys(split(a.ids)) | redo if (a.ids or redo) else None
        items = cs.plan(wanted)
    if a.dry_run:
        for it in items:
            refs = cs.view_refs(it.kf_id, [Path(p) for p in it.reference_images])
            print(it.kf_id, cs.shots_for(it.kf_id), [p.name for p in refs], len(it.prompt))
        return 0
    if not items:
        print("[codex_stills] nothing to draw")
        return 0
    report = cs.run(items)
    out = a.report or project / "_review" / f"codex_stills_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[codex_stills] {report['counts']} wall {report['wall_s']} s workers {report['workers']}->"
          f"{report['final_workers']} quota_out={report['quota_out']} report {out}")
    if report["quota_out"]:
        return 3
    return 0 if set(report["counts"]) == {"REGISTERED"} else 1


if __name__ == "__main__":
    sys.exit(main())
