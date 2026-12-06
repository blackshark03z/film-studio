"""Drama P0 #12 — storyboard still-frame gate (Gate 2).

No video is generated for a scene until the Owner has approved a still
frame for (at least) its first shot. Approvals are hash-pinned: replacing
the image after approval re-opens the gate. The board is a JSON file so
the decision survives sessions and can be reviewed in Git.

``render_schematic_frame`` draws an offline 16:9 blocking sketch (who is
where, shot size, eyeline, time marks, line) with Pillow; it costs no
provider credit. A painted frame from any tool can replace it — the gate
only cares about the approved file hash.

A frame also records the fingerprint of the shot it was drawn from (``shot_fingerprint``). An approval holds only for
that fingerprint: a changed shot decl (new version, other coverage, size, subject, lines ...) makes the approval stale
even when nobody re-ran the plan. Frames without a fingerprint (boards from before P16-11) keep the hash-only rule.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field

from ..core import ContractModel
from .bible import hash_file
from .coverage import CoverageShot, SceneUnit

FrameStatus = Literal["PENDING", "APPROVED", "REJECTED"]


class StoryboardFrame(ContractModel):
    scene_id: str
    shot_id: str
    image_path: str            # relative to the board root
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    status: FrameStatus = "PENDING"
    reviewer: str = ""
    reviewed_at: str = ""
    note: str = ""
    fingerprint: str = ""      # shot_fingerprint() of the decl the frame was drawn from ("" = legacy frame)


def shot_fingerprint(generation_id: str, shot_version: int, unit: SceneUnit, shot: CoverageShot) -> str:
    """`<generation>@v<version>:<sha256>` of everything the board draws (coverage, size, subject, foreground, axis,
    timing, lines, action and the caption)."""
    drawn = {"scene_id": unit.scene_id, "shot": shot.model_dump(mode="json"), "caption": shot.describe(unit.axis_book)}
    digest = hashlib.sha256(json.dumps(drawn, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return f"{generation_id}@v{shot_version}:{digest}"


class StoryboardBoard(ContractModel):
    frames: list[StoryboardFrame] = Field(default_factory=list)


class StoryboardGate:
    def __init__(self, root: Path, board_file: str = "storyboard.json"
                 ) -> None:
        self.root = Path(root)
        self.path = self.root / board_file
        self.board = (StoryboardBoard.model_validate_json(
            self.path.read_text(encoding="utf-8"))
            if self.path.is_file() else StoryboardBoard())

    def save(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.board.model_dump(mode="json"),
                                        ensure_ascii=False, indent=2),
                             encoding="utf-8")
        return self.path

    def frame(self, shot_id: str) -> StoryboardFrame | None:
        return next((f for f in self.board.frames if f.shot_id == shot_id),
                    None)

    def register(self, scene_id: str, shot_id: str,
                 image_path: str, fingerprint: str = "") -> StoryboardFrame:
        """(Re)register a frame; a new image or a new shot fingerprint always resets to PENDING.

        The same image (same path and hash) of the same shot keeps its review: re-running the plan must not drop the
        Owner's approval. A legacy frame (no fingerprint) whose image is redrawn byte-for-byte adopts the fingerprint:
        the Owner approved exactly this drawing."""
        sha = hash_file(self.root / image_path)
        old = self.frame(shot_id)
        if old is not None and old.sha256 == sha and old.image_path == image_path and old.scene_id == scene_id                 and (not old.fingerprint or old.fingerprint == fingerprint):
            if fingerprint:
                old.fingerprint = fingerprint
            return old
        frame = StoryboardFrame(
            scene_id=scene_id, shot_id=shot_id, image_path=image_path, sha256=sha, fingerprint=fingerprint)
        self.board.frames = [f for f in self.board.frames
                             if f.shot_id != shot_id] + [frame]
        return frame

    def review(self, shot_id: str, *, status: FrameStatus, reviewer: str,
               note: str = "") -> StoryboardFrame:
        frame = self.frame(shot_id)
        if frame is None:
            raise KeyError(f"no storyboard frame registered for {shot_id}")
        if not reviewer.strip():
            raise ValueError("a review needs a named reviewer")
        frame.status = status
        frame.reviewer = reviewer
        frame.note = note
        frame.reviewed_at = datetime.now(timezone.utc).isoformat(
            timespec="seconds")
        return frame

    def stale(self, shot_id: str, fingerprint: str) -> str | None:
        """Why the frame's approval does not cover the shot as declared now (None = it does, or a legacy frame)."""
        frame = self.frame(shot_id)
        if frame is None or frame.status != "APPROVED" or not frame.fingerprint or frame.fingerprint == fingerprint:
            return None
        def short(fp: str) -> str:
            head, _, digest = fp.partition(":")
            return f"{head}:{digest[:12]}"
        return f"{shot_id}: the storyboard was approved for {short(frame.fingerprint)} but the shot is now {short(fingerprint)}"

    def problems(self, units: list[SceneUnit], *,
                 require_all_shots: bool = False) -> list[str]:
        """Empty list == Gate 2 open for these scenes."""
        found: list[str] = []
        for unit in units:
            shots = unit.shots if require_all_shots else unit.shots[:1]
            for shot in shots:
                frame = self.frame(shot.shot_id)
                if frame is None:
                    found.append(f"{shot.shot_id}: no storyboard frame")
                    continue
                if frame.status != "APPROVED":
                    found.append(f"{shot.shot_id}: storyboard "
                                 f"{frame.status}")
                path = self.root / frame.image_path
                if not path.is_file():
                    found.append(f"{shot.shot_id}: frame file missing")
                elif hash_file(path) != frame.sha256:
                    found.append(f"{shot.shot_id}: frame changed after "
                                 "review")
        return found


# ------------------------------------------------------------- rendering

_SIZE_SCALE = {"WIDE": 0.42, "MEDIUM": 0.62, "MEDIUM_CLOSE": 0.85,
               "CLOSE": 1.15}


@lru_cache(maxsize=8)
def _font(size: int):
    from PIL import ImageFont
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf",
                 "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render_schematic_frame(unit: SceneUnit, shot: CoverageShot,
                           out_path: Path, *, width: int = 1280) -> Path:
    """Blocking sketch: grey silhouettes on their axis side, the subject
    highlighted, an arrow for the eyeline, time marks and the spoken line.
    Vietnamese text needs a TrueType font with diacritics (Arial/Segoe on
    Windows, DejaVu on Linux)."""
    from PIL import Image, ImageDraw

    height = width * 9 // 16
    image = Image.new("RGB", (width, height), (238, 236, 230))
    draw = ImageDraw.Draw(image)
    book = unit.axis_book
    scale = _SIZE_SCALE[shot.shot_size]
    head = int(height * 0.11 * scale)
    floor = int(height * (0.80 + 0.25 * (scale - 0.42)))
    visible = list(shot.axis.visible.items())
    # film08: a third person off the axis pair (HOLLIS) was not drawn at all,
    # so his singles were blank boards; draw them at frame centre
    visible += [(c, "CENTER") for c in shot.axis.eyelines
                if c not in shot.axis.visible]
    is_ots = shot.coverage in ("OTS", "OTS_LISTENER")
    if shot.coverage == "ELEVATED_MASTER":
        # Subtle top-down room perspective trapezoid for elevated high-angle spatial geography
        draw.polygon(
            [(int(width * 0.14), int(height * 0.18)), (int(width * 0.86), int(height * 0.18)),
             (int(width * 0.94), int(height * 0.84)), (int(width * 0.06), int(height * 0.84))],
            outline=(195, 192, 184),
        )
    for character, side in visible:
        is_subject = character == shot.subject or not shot.subject
        # OTS / OTS_LISTENER: the foreground shoulder sits large at the frame edge
        if is_ots and character == shot.foreground:
            cx = int(width * (0.08 if side == "LEFT" else 0.92))
            body_head = int(head * 1.6)
            fill = (120, 120, 120)
        else:
            if side == "CENTER":
                cx = width // 2
            elif len(visible) == 1:
                cx = int(width * (0.42 if side == "LEFT" else 0.58))
            else:
                cx = int(width * (0.30 if side == "LEFT" else 0.70))
                if is_ots:
                    cx = int(width * (0.62 if side == "RIGHT" else 0.38))
            body_head = head
            fill = (60, 90, 140) if is_subject else (150, 150, 150)
        cy = floor - body_head * 5
        draw.ellipse([cx - body_head, cy - body_head, cx + body_head,
                      cy + body_head], fill=fill)
        draw.rounded_rectangle([cx - body_head * 2, cy + body_head * 1.2,
                                cx + body_head * 2, floor + body_head * 3],
                               radius=body_head, fill=fill)
        eyeline = shot.axis.eyelines.get(character, "none")
        if eyeline in ("screen-left", "screen-right") and \
                character != shot.foreground:
            direction = 1 if eyeline == "screen-right" else -1
            x0 = cx + direction * body_head * 1.3
            x1 = x0 + direction * body_head * 2.2
            draw.line([x0, cy, x1, cy], fill=(200, 60, 40), width=4)
            draw.polygon([(x1, cy - 8), (x1, cy + 8),
                          (x1 + direction * 14, cy)], fill=(200, 60, 40))
        label_font = _font(max(16, height // 36))
        draw.text((cx, max(8, cy - body_head - 34)), character,
                  fill=(20, 20, 20), font=label_font, anchor="mm")
    small = _font(max(16, height // 34))
    header = (f"{shot.shot_id}  {shot.coverage} / {shot.shot_size}   "
              f"{shot.start_s:.1f}–{shot.end_s:.1f}s   "
              f"[{unit.scene_id}]")
    draw.rectangle([0, 0, width, height // 13], fill=(30, 30, 30))
    draw.text((16, height // 26), header, fill=(240, 240, 240),
              font=small, anchor="lm")
    caption = shot.describe(book)
    if shot.lines:
        caption = " / ".join(f"{l.character}: “{l.text}”"
                             for l in shot.lines)
    draw.rectangle([0, height - height // 9, width, height],
                   fill=(30, 30, 30))
    draw.text((16, height - height // 18), caption[:140],
              fill=(240, 240, 240), font=small, anchor="lm")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(out_path)
    return out_path
