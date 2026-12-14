"""Pre-Video & Pre-Master Forensic Continuity, Anatomy & Cold-Audience Audit (`continuity_forensics_v1`).

Addresses the exact QA blindspots exposed by live pilot forensics:
1. Shadow-lifted (`gamma=1.45`) high-resolution full-frame + 2x lower-body anatomy crops so extra limbs,
   hand defects, and prop drops cannot hide inside dark (`YAVG ~ 50`) `420px` thumbnail strips.
2. Consecutive Cut-Pair (`Shot N tail | Shot N+1 head`) side-by-side sheets carrying ONLY neutral
   timecodes and spoken dialogue (zero `treatment.json` or author rationale) for Cold-Audience review.
3. Deterministic OpenCV telemetry alerts:
   - Roof-interior rain-streak detector on `covered_canopy` plates/keyframes (`AUTO_CANOPY_RAIN_STREAKS_DETECTED`).
   - Same-location upper-band architectural backdrop drift (`AUTO_SAME_LOCATION_BACKDROP_DRIFT`).
   - Cross-location cut & brand-new character appearance flags for mandatory visual bridge/entrance checks.
4. SHA-256-bound, fail-closed Cold-Audience Continuity Verdict (`cold_continuity_verdict_<stage>.json`)
   requiring explicit non-self-reviewed verdicts across all 6 physical/narrative checks.

Provider-neutral shared core module (zero provider limits or provider names).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw

try:
    from . import edl_lock
    from . import model_first_contracts as mfc
except ImportError:  # dual-import fallback
    from core import edl_lock  # type: ignore[no-redef]
    from core import model_first_contracts as mfc  # type: ignore[no-redef]

FORENSIC_DIR_NAME = "FORENSIC_PACK"
REQUIRED_COLD_CHECKS: Tuple[str, ...] = (
    "weather_roof_physics",
    "set_architecture_match",
    "anatomy_limb_count",
    "cervical_head_torso_alignment",
    "spatial_entrance_causality",
    "visible_zone_honesty",
    "wet_dry_costume_continuity",
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 19), b""):
            h.update(chunk)
    return h.hexdigest()


def _pack_fingerprint(file_hashes: Mapping[str, str]) -> str:
    payload = json.dumps(dict(sorted(file_hashes.items())), sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def gamma_shadow_lift_rgb(img_rgb: np.ndarray, gamma: float = 1.45) -> np.ndarray:
    """Apply non-destructive shadow lift for visual anatomy inspection without altering source assets."""
    inv = 1.0 / max(0.1, float(gamma))
    lut = np.array([min(255, int(round(((i / 255.0) ** inv) * 255.0))) for i in range(256)], dtype=np.uint8)
    lifted = cv2.LUT(img_rgb, lut)
    lab = cv2.cvtColor(lifted, cv2.COLOR_RGB2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    l_eq = clahe.apply(l_ch)
    blended_l = cv2.addWeighted(l_ch, 0.65, l_eq, 0.35, 0)
    return cv2.cvtColor(cv2.merge([blended_l, a_ch, b_ch]), cv2.COLOR_LAB2RGB)


def detect_rain_under_canopy(img_bgr: np.ndarray) -> Dict[str, Any]:
    """Detect bright high-frequency vertical/diagonal rain streak impulses inside a covered-canopy upper band."""
    if img_bgr is None or img_bgr.size == 0:
        return {"checked": False, "flagged": False, "streak_ratio": 0.0, "dark_roof_ratio": 0.0}
    h, w = img_bgr.shape[:2]
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    # Inspect upper roof/under-canopy zone (top 38% height, middle 80% width)
    roi = gray[int(h * 0.04) : int(h * 0.42), int(w * 0.10) : int(w * 0.90)]
    if roi.size == 0:
        return {"checked": False, "flagged": False, "streak_ratio": 0.0, "dark_roof_ratio": 0.0}
    # Thin bright rain streaks stand out sharply under horizontal median background vs pixel value
    horiz_med = cv2.medianBlur(roi, 9)
    dark_roof_mask = horiz_med < 85
    dark_roof_ratio = float(dark_roof_mask.mean())
    bright_thin = cv2.subtract(roi, horiz_med)
    # Subtract long continuous vertical architectural ribs/seams (>=38px) first, then detect vertical & slanted rain streaks
    _, bin_thin = cv2.threshold(bright_thin, 20, 255, cv2.THRESH_BINARY)
    tall_rib_k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 38))
    bin_no_ribs = cv2.subtract(bin_thin, cv2.morphologyEx(bin_thin, cv2.MORPH_OPEN, tall_rib_k))
    # Bridge 1px horizontal stair-stepping on 10-25 deg slanted rain lines while remaining immune to subtracted vertical ribs
    bridged = cv2.dilate(bin_no_ribs, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 1)))
    vert_k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 7))
    streaks_v = cv2.bitwise_and(cv2.morphologyEx(bridged, cv2.MORPH_OPEN, vert_k), bin_no_ribs)
    diag_k = np.eye(5, dtype=np.uint8)
    streaks_d = cv2.bitwise_or(
        cv2.morphologyEx(bin_no_ribs, cv2.MORPH_OPEN, diag_k),
        cv2.morphologyEx(bin_no_ribs, cv2.MORPH_OPEN, np.fliplr(diag_k)),
    )
    streaks = cv2.bitwise_or(streaks_v, streaks_d)
    # Count streak pixels occurring specifically over dark sheltered roof/under-canopy regions
    if dark_roof_ratio >= 0.25:
        streak_on_dark = float(((streaks > 0) & dark_roof_mask).sum()) / max(1.0, float(dark_roof_mask.sum()))
    else:
        streak_on_dark = 0.0
    flagged = bool(dark_roof_ratio >= 0.30 and streak_on_dark >= 0.0022)
    return {
        "checked": True,
        "flagged": flagged,
        "dark_roof_ratio": round(dark_roof_ratio, 4),
        "streak_ratio": round(streak_on_dark, 6),
    }


def measure_same_location_set_drift(img_a_bgr: np.ndarray, img_b_bgr: np.ndarray) -> Dict[str, Any]:
    """Compare upper-third architectural backdrop color/luminance structure between two same-location shots."""
    if img_a_bgr is None or img_b_bgr is None or img_a_bgr.size == 0 or img_b_bgr.size == 0:
        return {"checked": False, "flagged": False, "upper_hist_corr": 1.0, "green_foliage_delta": 0.0}

    def _upper_features(bgr: np.ndarray) -> Tuple[np.ndarray, float, float]:
        sm = cv2.resize(bgr, (320, 180), interpolation=cv2.INTER_AREA)
        top = sm[0:62, :]
        hsv = cv2.cvtColor(top, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [18, 8], [0, 180, 0, 256])
        cv2.normalize(hist, hist)
        # Green foliage / open-park hue band (H in 32..88, S >= 45, V >= 25)
        green_mask = (hsv[:, :, 0] >= 32) & (hsv[:, :, 0] <= 88) & (hsv[:, :, 1] >= 45) & (hsv[:, :, 2] >= 25)
        # Strong architectural horizontal/vertical straight edge ratio in upper band
        gray = cv2.cvtColor(top, cv2.COLOR_BGR2GRAY)
        gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
        gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
        struct_energy = float(np.mean(np.maximum(gx, gy)))
        return hist, float(green_mask.mean()), struct_energy

    ha, ga, ea = _upper_features(img_a_bgr)
    hb, gb, eb = _upper_features(img_b_bgr)
    corr = float(cv2.compareHist(ha, hb, cv2.HISTCMP_CORREL))
    green_delta = abs(ga - gb)
    flagged = bool(corr < 0.42 or (corr < 0.62 and green_delta >= 0.09))
    return {
        "checked": True,
        "flagged": flagged,
        "upper_hist_corr": round(corr, 4),
        "green_foliage_delta": round(green_delta, 4),
        "upper_edge_delta": round(abs(ea - eb), 2),
    }


def _camera_frames(project: Path, bible: Mapping[str, Any]) -> Optional[Dict[str, Path]]:
    """For directed openings only the compiled, composition-bound frame is evidence."""
    if (bible.get("world_rules") or {}).get(mfc.camera.FLAG) is not True:
        return None
    manifest = project / "shots_manifest.json"
    if not manifest.is_file():
        return {}
    frames: Dict[str, Path] = {}
    seen = set()
    for row in json.loads(manifest.read_text(encoding="utf-8")).get("shots", []):
        sid = row.get("shot_id")
        if not sid or sid in seen:
            return {}
        seen.add(sid)
        if not mfc.camera.frame_matches(row):
            continue
        path = (project / row["first_frame_path"]).resolve()
        if path.is_relative_to(project.resolve()) and path.is_file():
            frames[sid] = path
    return frames


def _resolve_shot_image_path(project_dir: Path, shot: Mapping[str, Any]) -> Optional[Path]:
    sid = str(shot.get("shot_id") or "")
    ff = str(shot.get("first_frame_path") or shot.get("first_frame_rel") or "").strip()
    candidates: List[Path] = []
    if ff:
        p = Path(ff)
        candidates.append(p if p.is_absolute() else (project_dir / p))
    if sid:
        candidates.append(project_dir / "assets" / "setups" / f"KF_{sid}.png")
    for c in candidates:
        if c.is_file():
            return c.resolve()
    return None


def _extract_master_shot_endpoints(
    project_dir: Path,
    shots: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[str, Tuple[np.ndarray, np.ndarray, float, float]], Optional[float]]:
    """Extract (head_bgr, tail_bgr, t0, t1) for each shot from final_master_1080p.mp4, scaling cleanly on crossfade/slate drift."""
    master = project_dir / "MASTER_OUTPUT" / "final_master_1080p.mp4"
    if not master.is_file():
        return {}, None
    # A trim pin can move individual cuts even when the total runtime is identical.
    lock_path = master.with_name("master_lock.json")
    windows: Dict[str, Tuple[float, float]] = {}
    if lock_path.is_file():
        lock = json.loads(lock_path.read_text(encoding="utf-8-sig"))
        if not edl_lock.validate_master_timeline_schema(lock, master_output_dir=master.parent)["ok"]:
            raise ValueError("Invalid locked master timeline for continuity review")
        if lock.get("sha256") != _sha256_file(master):
            raise ValueError("Master media does not match the locked timeline")
        for row in lock["shot_timeline"]:
            sid = row["shot_id"]
            if sid in windows:
                raise ValueError("Duplicate shot in locked master timeline")
            windows[sid] = (float(row["start_s"]), float(row["end_s"]))
        if list(windows) != [sh["shot_id"] for sh in shots]:
            raise ValueError("Locked master shot order differs from continuity review")
    recut_p = project_dir / "scene_recut_report.json"
    dur_by_sid: Dict[str, float] = {}
    if not windows and recut_p.is_file():
        try:
            rd = json.loads(recut_p.read_text(encoding="utf-8"))
            for row in rd.get("applied") or []:
                if isinstance(row, Mapping) and row.get("shot_id"):
                    dur_by_sid[str(row["shot_id"])] = float(row.get("kept_duration_s") or 0.0)
        except Exception:
            dur_by_sid = {}
    cap = cv2.VideoCapture(str(master))
    if not cap.isOpened():
        return {}, None
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    master_dur = (total_f / fps) if (fps > 0 and total_f > 0) else 0.0
    raw_durs = [
        max(0.5, dur_by_sid.get(str(sh.get("shot_id") or "")) or float(sh.get("target_trim_duration_s") or sh.get("duration_s") or 4.0))
        for sh in shots
    ]
    planned_sum = max(t1 for _, t1 in windows.values()) if windows else sum(raw_durs)
    drift_s = round(master_dur - planned_sum, 3) if master_dur > 0.0 else 0.0
    scale = (master_dur / planned_sum) if (master_dur > 0.0 and planned_sum > 0.0 and abs(drift_s) > 0.25) else 1.0
    out: Dict[str, Tuple[np.ndarray, np.ndarray, float, float]] = {}
    t_cur = 0.0
    for sh, raw_d in zip(shots, raw_durs):
        sid = str(sh.get("shot_id") or "")
        t0, t1 = windows.get(sid, (t_cur, t_cur + raw_d * scale))
        dur = t1 - t0
        t_head = t0 + min(0.35, max(0.08, dur * 0.15))
        t_tail = max(t_head, t1 - min(0.35, max(0.08, dur * 0.15)))
        fi0 = min(max(0, total_f - 1), int(round(t_head * fps)))
        fi1 = min(max(0, total_f - 1), int(round(t_tail * fps)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, fi0)
        ok0, f0 = cap.read()
        cap.set(cv2.CAP_PROP_POS_FRAMES, fi1)
        ok1, f1 = cap.read()
        if ok0 and ok1 and f0 is not None and f1 is not None:
            out[sid] = (f0, f1, round(t0, 2), round(t1, 2))
        t_cur = t1
    cap.release()
    return out, drift_s


def _save_anatomy_inspection_card(bgr: np.ndarray, out_path: Path, label: str) -> None:
    """Save 1280x776 4-quadrant shadow-lifted Forensic Card: Full Frame + 2x Cervical/Neck + 2x Torso/Fastener + 2x Lower-Body."""
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    lifted = gamma_shadow_lift_rgb(rgb, gamma=1.45)
    h, w = lifted.shape[:2]
    # Q1 (Top-Left): full shadow-lifted frame (640x360)
    q1_full = Image.fromarray(lifted).resize((640, 360), Image.Resampling.LANCZOS)
    # Q2 (Top-Right): 2x Cervical / Head-Neck-Shoulder alignment crop (y=0%..58%)
    q2_cerv = Image.fromarray(lifted[0 : max(1, int(h * 0.58)), :]).resize((640, 360), Image.Resampling.LANCZOS)
    # Q3 (Bottom-Left): 2x Mid-Torso / Garment Fastener / Hands crop (y=22%..80%)
    q3_torso = Image.fromarray(lifted[int(h * 0.22) : max(int(h * 0.22) + 1, int(h * 0.80)), :]).resize((640, 360), Image.Resampling.LANCZOS)
    # Q4 (Bottom-Right): 2x Lower-Body & Lap-to-Floor limb crop (y=42%..100%)
    q4_lower = Image.fromarray(lifted[int(h * 0.42) : h, :]).resize((640, 360), Image.Resampling.LANCZOS)

    top_bar = 28
    mid_bar = 28
    card = Image.new("RGB", (1280, top_bar + 360 + mid_bar + 360), (18, 18, 22))
    draw = ImageDraw.Draw(card)
    draw.rectangle([0, 0, 1279, top_bar - 1], fill=(32, 36, 48))
    draw.text(
        (8, 6),
        f"{label} | Q1(TL): Full Frame (gamma=1.45) | Q2(TR): 2x CERVICAL NECK-SHOULDER ZOOM (FAIL if frontal chest + twisted head!)",
        fill=(245, 245, 245),
    )
    card.paste(q1_full, (0, top_bar))
    card.paste(q2_cerv, (640, top_bar))
    y_mid = top_bar + 360
    draw.rectangle([0, y_mid, 1279, y_mid + mid_bar - 1], fill=(28, 34, 44))
    draw.text(
        (8, y_mid + 6),
        "Q3(BL): 2x TORSO / FASTENER / HANDS ZOOM (open-vs-buttoned parity, 5 fingers, no migrated buttons) | Q4(BR): 2x LOWER-BODY / LIMB ZOOM (2 legs, 2 shoes)",
        fill=(235, 240, 250),
    )
    card.paste(q3_torso, (0, y_mid + mid_bar))
    card.paste(q4_lower, (640, y_mid + mid_bar))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    card.save(out_path, "JPEG", quality=90)


def _save_cut_pair_card(
    bgr_a: np.ndarray,
    bgr_b: np.ndarray,
    out_path: Path,
    header: str,
    left_cap: str,
    right_cap: str,
) -> None:
    """Save 1280x412 neutral side-by-side Cut-Pair A|B card (zero treatment/author rationale)."""
    im_a = Image.fromarray(gamma_shadow_lift_rgb(cv2.cvtColor(bgr_a, cv2.COLOR_BGR2RGB), gamma=1.25)).resize((638, 359), Image.Resampling.LANCZOS)
    im_b = Image.fromarray(gamma_shadow_lift_rgb(cv2.cvtColor(bgr_b, cv2.COLOR_BGR2RGB), gamma=1.25)).resize((638, 359), Image.Resampling.LANCZOS)
    top_h = 26
    bot_h = 26
    card = Image.new("RGB", (1280, top_h + 359 + bot_h), (16, 16, 20))
    draw = ImageDraw.Draw(card)
    draw.rectangle([0, 0, 1279, top_h - 1], fill=(30, 34, 46))
    draw.text((8, 6), header[:155], fill=(245, 245, 245))
    card.paste(im_a, (0, top_h))
    draw.rectangle([638, top_h, 641, top_h + 359], fill=(220, 170, 60))
    card.paste(im_b, (642, top_h))
    draw.rectangle([0, top_h + 359, 1279, top_h + 359 + bot_h - 1], fill=(24, 26, 34))
    draw.text((8, top_h + 365), left_cap[:82], fill=(220, 225, 235))
    draw.text((648, top_h + 365), right_cap[:82], fill=(220, 225, 235))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    card.save(out_path, "JPEG", quality=90)


def build_continuity_forensics_pack(
    project_dir: Path | str,
    *,
    stage: str = "keyframes",
) -> Dict[str, Any]:
    """Generate shadow-lifted anatomy cards, neutral A|B cut-pair sheets, and automated continuity telemetry."""
    st = str(stage or "keyframes").strip().lower()
    if st not in ("keyframes", "master"):
        raise ValueError(f"stage must be 'keyframes' or 'master', got {stage!r}")

    pdir = Path(project_dir)
    bible = json.loads((pdir / "story_bible.json").read_text(encoding="utf-8")) if (pdir / "story_bible.json").is_file() else {}
    sps = mfc.load_scene_packages(bible, pdir)
    sp_by_id = {str(s.get("scene_id") or ""): s for s in sps if s.get("scene_id")}
    pw_by_scene = {sc_k: mfc._infer_physical_world(sp_v) for sc_k, sp_v in sp_by_id.items()}

    if (pdir / mfc.AUTHORED_SHOTS_FILE).is_file():
        _, shots = mfc.load_authored_shots(pdir)
    elif (pdir / "shots_manifest.json").is_file():
        man = json.loads((pdir / "shots_manifest.json").read_text(encoding="utf-8"))
        shots = [dict(s) for s in (man.get("shots") or []) if isinstance(s, Mapping)]
    else:
        raise FileNotFoundError(f"Neither {mfc.AUTHORED_SHOTS_FILE} nor shots_manifest.json found in {pdir}")

    stage_dir = pdir / FORENSIC_DIR_NAME / st
    anat_dir = stage_dir / "anatomy_crops"
    cut_dir = stage_dir / "cut_pairs"
    anat_dir.mkdir(parents=True, exist_ok=True)
    cut_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale cards from prior runs so reviewers never inspect orphaned frames
    for old_jpg in list(anat_dir.glob("*.jpg")) + list(cut_dir.glob("*.jpg")):
        try:
            old_jpg.unlink()
        except OSError:
            pass

    master_frames, master_drift_s = _extract_master_shot_endpoints(pdir, shots) if st == "master" else ({}, None)

    file_hashes: Dict[str, str] = {}
    anatomy_cards: List[Dict[str, Any]] = []
    cut_pairs: List[Dict[str, Any]] = []
    automated_alerts: List[Dict[str, Any]] = []
    missing_media_shots: List[str] = []

    # Check covered_canopy location plates for roof-piercing rain streaks right at plate level
    seen_plates: set = set()
    for sc_id, sp in sp_by_id.items():
        pw = pw_by_scene.get(sc_id) or {}
        if pw.get("enclosure") != "covered_canopy":
            continue
        views = sp.get("approved_views") if isinstance(sp.get("approved_views"), Mapping) else {}
        for vid, vinfo in views.items():
            if not isinstance(vinfo, Mapping) or not vinfo.get("plate_ref"):
                continue
            pref = str(vinfo["plate_ref"])
            if pref in seen_plates:
                continue
            seen_plates.add(pref)
            pp = (pdir / pref).resolve()
            if pp.is_file():
                file_hashes[f"plate:{pref}"] = _sha256_file(pp)
                bgr = cv2.imread(str(pp))
                rc = detect_rain_under_canopy(bgr)
                if rc.get("flagged"):
                    automated_alerts.append({
                        "code": "AUTO_CANOPY_RAIN_STREAKS_DETECTED",
                        "severity": "HARD",
                        "target": pref,
                        "detail": f"Plate {pref!r} ({sc_id}:{vid}) shows bright thin rain streaks across dark sheltered roof/canopy interior (streak_ratio={rc['streak_ratio']}, dark_roof_ratio={rc['dark_roof_ratio']}).",
                        "metrics": rc,
                    })

    shot_heads: Dict[str, np.ndarray] = {}
    shot_tails: Dict[str, np.ndarray] = {}
    shot_times: Dict[str, Tuple[float, float]] = {}
    ever_seen_chars: set = set()
    directed = _camera_frames(pdir, bible) if st == "keyframes" else None

    for idx, sh in enumerate(shots):
        sid = str(sh.get("shot_id") or f"SHOT_{idx + 1:03d}")
        sc_id = str(sh.get("scene_id") or "SC01")
        pw = pw_by_scene.get(sc_id) or {}

        bgr_head: Optional[np.ndarray] = None
        bgr_tail: Optional[np.ndarray] = None
        if st == "master":
            if sid in master_frames:
                bgr_head, bgr_tail, t0, t1 = master_frames[sid]
                shot_times[sid] = (t0, t1)
        else:
            kp = directed.get(sid) if directed is not None else _resolve_shot_image_path(pdir, sh)
            if kp is not None:
                file_hashes[f"kf:{sid}"] = _sha256_file(kp)
                bgr_head = cv2.imread(str(kp))
                bgr_tail = bgr_head

        if bgr_head is None or bgr_tail is None:
            missing_media_shots.append(sid)
            continue
        shot_heads[sid] = bgr_head
        shot_tails[sid] = bgr_tail

        # Determine if shot has visible characters
        chars_pre = ((sh.get("state_pre") or {}).get("characters") or {}) if isinstance(sh.get("state_pre"), Mapping) else {}
        vis_chars = [
            cid for cid, row in chars_pre.items()
            if isinstance(row, Mapping) and bool(row.get("visible_in_frame"))
        ]
        if not vis_chars and isinstance(sh.get("characters_present"), list):
            vis_chars = [str(c) for c in sh["characters_present"] if c]
        if vis_chars:
            card_p = anat_dir / f"{sid}_anatomy.jpg"
            _save_anatomy_inspection_card(bgr_head, card_p, f"{sid} ({st}) | visible_cast={','.join(vis_chars)}")
            anatomy_cards.append({
                "shot_id": sid,
                "scene_id": sc_id,
                "visible_cast": vis_chars,
                "anatomy_card_path": str(card_p),
            })

        # Roof-interior rain check on covered_canopy keyframes
        if st == "keyframes" and pw.get("enclosure") == "covered_canopy":
            rc = detect_rain_under_canopy(bgr_head)
            if rc.get("flagged"):
                automated_alerts.append({
                    "code": "AUTO_CANOPY_RAIN_STREAKS_DETECTED",
                    "severity": "WARN",
                    "target": sid,
                    "detail": f"Keyframe {sid!r} shows bright thin rain streaks over dark sheltered roof region (streak_ratio={rc['streak_ratio']}).",
                    "metrics": rc,
                })

        # Build neutral Cut-Pair A|B card against previous shot
        if idx > 0:
            prev = shots[idx - 1]
            prev_sid = str(prev.get("shot_id") or f"SHOT_{idx:03d}")
            if prev_sid in shot_tails:
                cut_p = cut_dir / f"CUT_{idx:02d}_{prev_sid}_to_{sid}.jpg"
                prev_dlg = str(prev.get("dialogue") or "(silent)")
                curr_dlg = str(sh.get("dialogue") or "(silent)")
                t_tag = ""
                if sid in shot_times and prev_sid in shot_times:
                    t_tag = f" | t={shot_times[prev_sid][1]:.1f}s"
                header = f"CUT {idx:02d}: {prev_sid} -> {sid}{t_tag}"
                _save_cut_pair_card(
                    shot_tails[prev_sid],
                    bgr_head,
                    cut_p,
                    header=header,
                    left_cap=f"PREV ({prev_sid}): {prev_dlg}",
                    right_cap=f"NEXT ({sid}): {curr_dlg}",
                )
                cut_flags: List[str] = []
                prev_loc = str(prev.get("location") or "")
                curr_loc = str(sh.get("location") or "")
                if prev_loc and curr_loc and prev_loc != curr_loc:
                    cut_flags.append("CROSS_LOCATION_CUT")
                    automated_alerts.append({
                        "code": "AUTO_CROSS_LOCATION_HARD_JUMP",
                        "severity": "WARN",
                        "target": f"{prev_sid}->{sid}",
                        "detail": f"Location switches {prev_loc!r} -> {curr_loc!r} across Cut {idx:02d}; Cold-Audience reviewer must confirm visual bridge or motivated transition.",
                    })
                new_chars = [c for c in vis_chars if c not in ever_seen_chars]
                if new_chars and idx > 0:
                    cut_flags.append(f"NEW_CAST:{','.join(new_chars)}")
                    automated_alerts.append({
                        "code": "AUTO_NEW_CAST_APPEARANCE",
                        "severity": "WARN",
                        "target": f"{prev_sid}->{sid}",
                        "detail": f"Brand-new character(s) {new_chars} appear for the first time in {sid!r}; Cold-Audience reviewer must confirm clear arrival/entrance causality.",
                    })

                cut_pairs.append({
                    "cut_index": idx,
                    "from_shot_id": prev_sid,
                    "to_shot_id": sid,
                    "from_dialogue": prev_dlg,
                    "to_dialogue": curr_dlg,
                    "cut_pair_path": str(cut_p),
                    "flags": cut_flags,
                })

        for c in vis_chars:
            ever_seen_chars.add(c)

    # Same-location upper-band backdrop drift check across non-CU (lens_mm <= 55) shots sharing the same view/location
    by_loc_view_med: Dict[Tuple[str, str], List[Tuple[str, np.ndarray]]] = {}
    for sh in shots:
        sid = str(sh.get("shot_id") or "")
        loc = str(sh.get("location") or "")
        vw = str(sh.get("view_id") or "")
        cc = sh.get("camera_contract") if isinstance(sh.get("camera_contract"), Mapping) else {}
        lens_mm = float(cc.get("lens_mm") or sh.get("lens_mm") or 50.0)
        framing = str(cc.get("framing") or sh.get("framing") or "")
        if sid in shot_heads and loc and vw and lens_mm <= 55.0 and not any(k in framing.lower() for k in ("insert", "macro", "low detail", "footwear")):
            by_loc_view_med.setdefault((loc, vw), []).append((sid, shot_heads[sid]))

    for (loc, vw), rows in by_loc_view_med.items():
        for i in range(1, len(rows)):
            sa, ba = rows[i - 1]
            sb, bb = rows[i]
            drift = measure_same_location_set_drift(ba, bb)
            if drift.get("flagged"):
                automated_alerts.append({
                    "code": "AUTO_SAME_LOCATION_BACKDROP_DRIFT",
                    "severity": "HARD",
                    "target": f"{sa}->{sb}",
                    "detail": (
                        f"Same-view shots {sa!r} and {sb!r} ({loc!r}/{vw!r}, lens<=55mm) show severe upper-band "
                        f"architectural/backdrop mismatch (upper_hist_corr={drift['upper_hist_corr']}, "
                        f"green_foliage_delta={drift['green_foliage_delta']}). Check for dropped roof/canopy or swapped set."
                    ),
                    "metrics": drift,
                })

    if missing_media_shots:
        automated_alerts.append({
            "code": "AUTO_MISSING_FORENSIC_MEDIA",
            "severity": "HARD",
            "target": ",".join(missing_media_shots[:10]),
            "detail": (
                f"Stage {st!r} is missing inspectable media for {len(missing_media_shots)}/{len(shots)} shot(s) "
                f"({missing_media_shots[:6]}); Cold-Audience gate cannot pass without complete media."
            ),
            "missing_shots": missing_media_shots,
        })

    if st == "master":
        mp4 = pdir / "MASTER_OUTPUT" / "final_master_1080p.mp4"
        if mp4.is_file():
            file_hashes["master_mp4"] = _sha256_file(mp4)
            lock_path = mp4.with_name("master_lock.json")
            if lock_path.is_file():
                file_hashes["MASTER_OUTPUT/master_lock.json"] = _sha256_file(lock_path)
        else:
            automated_alerts.append({
                "code": "AUTO_MISSING_FORENSIC_MEDIA",
                "severity": "HARD",
                "target": "MASTER_OUTPUT/final_master_1080p.mp4",
                "detail": "Master MP4 file is missing on disk; stage='master' continuity audit cannot pass.",
            })

    if st == "keyframes":
        for name in ("authored_shots.json", "shots_manifest.json", "scene_packages.json", "story_bible.json"):
            if (pdir / name).is_file():
                file_hashes[name] = _sha256_file(pdir / name)
    pack_sha = _pack_fingerprint(file_hashes)
    packet = {
        "schema": "cold_audience_continuity_packet_v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project_dir": str(pdir.resolve()),
        "stage": st,
        "pack_sha256": pack_sha,
        "reviewed_files": file_hashes,
        "shots_count": len(shots),
        "missing_media_shots": missing_media_shots,
        **({"master_timecode_drift_s": master_drift_s} if master_drift_s is not None else {}),
        "required_cold_checks": list(REQUIRED_COLD_CHECKS),
        "cold_audience_instructions": (
            "Inspect ONLY the 4-quadrant anatomy cards (Q1 full, Q2 2x cervical neck-shoulder zoom, Q3 2x torso/fastener/hands zoom, "
            "Q4 2x lower-limb zoom) and neutral A|B cut-pair images below WITHOUT reading treatment.json or authored_shots.json. "
            "Grade every required check PASS or FAIL with concrete pixel evidence. Specifically FAIL 'cervical_head_torso_alignment' "
            "if any actor's shoulders/lapels sit frontal (~0-10 deg) while their head twists sideways (>=40 deg 'owl-neck'), and FAIL "
            "'wet_dry_costume_continuity' if any jacket/coat flips between buttoned-closed and unbuttoned-open without an on-camera action."
        ),
        "anatomy_cards_count": len(anatomy_cards),
        "cut_pairs_count": len(cut_pairs),
        "automated_alerts_count": len(automated_alerts),
        "automated_alerts": automated_alerts,
        "anatomy_cards": anatomy_cards,
        "cut_pairs": cut_pairs,
    }
    pkt_path = stage_dir / f"cold_audience_packet_{st}.json"
    pkt_path.write_text(json.dumps(packet, indent=2, ensure_ascii=False), encoding="utf-8")
    return packet


def _alert_key(alert: Mapping[str, Any]) -> str:
    return f"{alert.get('code') or ''}:{alert.get('target') or ''}"


def _unresolved_hard_alerts(
    pkt: Mapping[str, Any],
    alert_resolutions: Optional[Mapping[str, Any]] = None,
) -> List[str]:
    res_map = alert_resolutions if isinstance(alert_resolutions, Mapping) else {}
    unresolved: List[str] = []
    for a in (pkt.get("automated_alerts") or []):
        if not isinstance(a, Mapping) or str(a.get("severity") or "").upper() != "HARD":
            continue
        code = str(a.get("code") or "")
        key = _alert_key(a)
        # Missing media can NEVER be waived by reviewer prose
        if code == "AUTO_MISSING_FORENSIC_MEDIA":
            unresolved.append(key)
            continue
        entry = res_map.get(key)
        if not (isinstance(entry, Mapping) and str(entry.get("action") or "").upper() == "WAIVED_WITH_EVIDENCE" and str(entry.get("evidence") or "").strip()):
            unresolved.append(key)
    return unresolved


def record_cold_audience_verdict(
    project_dir: Path | str,
    *,
    stage: str,
    verdict_doc: Mapping[str, Any],
) -> Dict[str, Any]:
    """Record a fail-closed, SHA-256-bound Cold-Audience Continuity verdict for `stage`."""
    st = str(stage or "keyframes").strip().lower()
    if st not in ("keyframes", "master"):
        raise ValueError(f"stage must be 'keyframes' or 'master', got {stage!r}")
    pdir = Path(project_dir)
    pkt_path = pdir / FORENSIC_DIR_NAME / st / f"cold_audience_packet_{st}.json"
    if not pkt_path.is_file():
        raise FileNotFoundError(f"Missing cold audience packet {pkt_path}; run continuity-audit build first.")
    pkt = json.loads(pkt_path.read_text(encoding="utf-8"))

    reviewer = str(verdict_doc.get("reviewer") or "").strip()
    if not reviewer:
        raise ValueError("COLD_VERDICT_INVALID: 'reviewer' is required.")
    if bool(verdict_doc.get("self_review")):
        raise ValueError("COLD_VERDICT_SELF_REVIEW_FORBIDDEN: cold audience continuity review must be independent (self_review=false).")

    checks = verdict_doc.get("checks")
    if not isinstance(checks, Mapping):
        raise ValueError("COLD_VERDICT_INVALID: 'checks' object is required.")
    missing = [k for k in REQUIRED_COLD_CHECKS if k not in checks]
    if missing:
        raise ValueError(f"COLD_VERDICT_INCOMPLETE: missing required checks {missing}.")

    normalized_checks: Dict[str, Dict[str, str]] = {}
    failed_checks: List[str] = []
    for k in REQUIRED_COLD_CHECKS:
        row = checks[k]
        if not isinstance(row, Mapping):
            raise ValueError(f"COLD_VERDICT_INVALID: check {k!r} must be an object with 'verdict' and 'evidence'.")
        v = str(row.get("verdict") or "").strip().upper()
        ev = str(row.get("evidence") or "").strip()
        if v not in ("PASS", "FAIL") or not ev:
            raise ValueError(f"COLD_VERDICT_INVALID: check {k!r} requires verdict in ('PASS','FAIL') and non-empty evidence.")
        normalized_checks[k] = {"verdict": v, "evidence": ev}
        if v == "FAIL":
            failed_checks.append(k)

    resolutions = verdict_doc.get("alert_resolutions") if isinstance(verdict_doc.get("alert_resolutions"), Mapping) else {}
    unresolved_hard = _unresolved_hard_alerts(pkt, resolutions)
    no_media = int(pkt.get("shots_count") or 0) > 0 and (int(pkt.get("anatomy_cards_count") or 0) + int(pkt.get("cut_pairs_count") or 0)) == 0
    overall = "PASS" if (not failed_checks and not unresolved_hard and not no_media) else "FAIL"

    out = {
        "schema": "cold_audience_continuity_verdict_v1",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "stage": st,
        "pack_sha256": str(pkt["pack_sha256"]),
        "reviewer": reviewer,
        "self_review": False,
        "overall_verdict": overall,
        "failed_checks": failed_checks,
        "unresolved_hard_alerts": unresolved_hard,
        "alert_resolutions": dict(resolutions),
        "checks": normalized_checks,
        "blocking_shots": [str(x) for x in (verdict_doc.get("blocking_shots") or []) if str(x).strip()],
    }
    v_path = pdir / FORENSIC_DIR_NAME / st / f"cold_continuity_verdict_{st}.json"
    v_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def check_cold_audience_gate(
    project_dir: Path | str,
    *,
    stage: str = "keyframes",
) -> Dict[str, Any]:
    """Fail-closed check verifying that an up-to-date, independent PASS Cold-Audience Continuity verdict exists."""
    st = str(stage or "keyframes").strip().lower()
    if st not in ("keyframes", "master"):
        return {"ok": False, "stage": st, "reason": "INVALID_STAGE"}
    pdir = Path(project_dir)
    stage_dir = pdir / FORENSIC_DIR_NAME / st
    pkt_path = stage_dir / f"cold_audience_packet_{st}.json"
    v_path = stage_dir / f"cold_continuity_verdict_{st}.json"
    if not pkt_path.is_file():
        return {"ok": False, "stage": st, "reason": "FORENSIC_PACKET_MISSING"}
    if not v_path.is_file():
        return {"ok": False, "stage": st, "reason": "COLD_VERDICT_MISSING"}
    pkt = json.loads(pkt_path.read_text(encoding="utf-8"))
    ver = json.loads(v_path.read_text(encoding="utf-8"))
    if int(pkt.get("shots_count") or 0) > 0 and (int(pkt.get("anatomy_cards_count") or 0) + int(pkt.get("cut_pairs_count") or 0)) == 0:
        return {"ok": False, "stage": st, "reason": "NO_INSPECTABLE_MEDIA"}
    if str(ver.get("pack_sha256") or "") != str(pkt.get("pack_sha256") or ""):
        return {
            "ok": False,
            "stage": st,
            "reason": "STALE_PACK_SHA256",
            "recorded_sha256": ver.get("pack_sha256"),
            "current_sha256": pkt.get("pack_sha256"),
        }
    bound = pkt.get("reviewed_files")
    if isinstance(bound, dict):
        if _pack_fingerprint(bound) != pkt.get("pack_sha256"):
            return {"ok": False, "stage": st, "reason": "STALE_PACK_SHA256"}
        shots = {}
        directed = None
        if st == "keyframes":
            bible_path = pdir / "story_bible.json"
            directed = _camera_frames(pdir, json.loads(bible_path.read_text(encoding="utf-8")) if bible_path.is_file() else {})
            if (pdir / mfc.AUTHORED_SHOTS_FILE).is_file():
                _, rows = mfc.load_authored_shots(pdir)
            else:
                rows = json.loads((pdir / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]
            shots = {s["shot_id"]: s for s in rows}
        for key, expected in bound.items():
            if key.startswith("kf:"):
                file = directed.get(key[3:]) if directed is not None else _resolve_shot_image_path(pdir, shots.get(key[3:], {}))
            elif key == "master_mp4":
                file = pdir / "MASTER_OUTPUT/final_master_1080p.mp4"
            else:
                file = pdir / key.removeprefix("plate:")
            if not file or not file.is_file() or _sha256_file(file) != expected:
                return {"ok": False, "stage": st, "reason": "STALE_REVIEWED_MEDIA", "input": key}
    if bool(ver.get("self_review")) or not str(ver.get("reviewer") or "").strip():
        return {"ok": False, "stage": st, "reason": "INVALID_REVIEWER"}
    unresolved_hard = _unresolved_hard_alerts(pkt, ver.get("alert_resolutions"))
    if unresolved_hard:
        return {
            "ok": False,
            "stage": st,
            "reason": "UNRESOLVED_HARD_AUTOMATED_ALERTS",
            "unresolved_hard_alerts": unresolved_hard,
        }
    if str(ver.get("overall_verdict") or "") != "PASS":
        return {
            "ok": False,
            "stage": st,
            "reason": "COLD_CONTINUITY_FAILED",
            "failed_checks": ver.get("failed_checks") or [],
            "blocking_shots": ver.get("blocking_shots") or [],
        }
    return {
        "ok": True,
        "stage": st,
        "pack_sha256": ver["pack_sha256"],
        "reviewer": ver["reviewer"],
        "overall_verdict": "PASS",
    }
