"""
Keyframe Composer & Image Verification (Khâu 2.5)
Chuẩn hóa thư mục `assets/{anchors,setups,keyframes}` trong từng dự án:
- Phát hiện và sinh bổ sung các Character Anchor còn thiếu (ví dụ vai phụ trùng ảnh).
- Sinh bộ Keyframe `00.png` đa góc theo đúng từng bối cảnh + trạng thái đạo cụ qua `HeadlessMuseClient`.
- Tiền kiểm tự động ảnh 16:9, độ tương phản (entropy), chống dải phụ đề đen/chữ rác chìm,
  và xuất `keyframes_contact_sheet.jpg` để Gemini Agent duyệt thị giác trước khi render video.
"""

import json
import logging
import re
import secrets
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageStat

from studio_face.characters import extras_last, identity_cast, is_extra   # neutral package (import boundary)

# insert_still_v1: does an authored insert show a hand? ("no hand in frame yet" does not)
_HAND_RE = re.compile(r"\b(?:hands?|fingers?|fingertips?|palms?|wrists?|sleeves?)\b", re.I)
_NO_HAND_RE = re.compile(r"\b(?:no|without|not|nobody'?s)\s+(?:\w+\s+){0,2}?(?:hands?|fingers?|fingertips?|palms?)\b", re.I)

_DIM_LIGHT_RE = re.compile(
    r"\b(?:night|nighttime|dim|dimly|dark|low[- ]key|chiaroscuro|moonlit?|moonlight|candle(?:light)?|lamplight|dusk|twilight|gloom\w*)\b", re.I)

try:
    from . import exposure as exposure_mod
    from . import ref_pack
    from . import still_scope
    from . import location_graph as _lgraph
    from .batch_packager import BatchPackager, KeyframeItem
    from .staging import require_current_staging
    from .film_ledger_lock import write_design_bytes
    from .headless_muse_client import (
        BlockedException,
        GenerationFailedException,
        HeadlessMuseClient,
        QuotaExceededException,
        SessionInvalidException,
    )
except ImportError:
    from core import exposure as exposure_mod
    from core import ref_pack
    from core import still_scope
    from core import location_graph as _lgraph
    from core.batch_packager import BatchPackager, KeyframeItem
    from core.staging import require_current_staging
    from core.film_ledger_lock import write_design_bytes
    from core.headless_muse_client import (
        BlockedException,
        GenerationFailedException,
        HeadlessMuseClient,
        QuotaExceededException,
        SessionInvalidException,
    )


logger = logging.getLogger(__name__)

# A still draws at most this many characters (reference slots and the two-shot prompt); the limit is a
# generator constraint, so a third present character is dropped from the still, never silently.
MAX_STILL_CHARACTERS = 2
REF_CHARACTER_DROPPED = "REF_CHARACTER_DROPPED"
REF_PACK_INCOMPLETE = "REF_PACK_INCOMPLETE"  # ref_pack_v2 only: wanted pack files not drawn yet (a warning, never a block)


def dropped_still_characters(chars_present: List[str]) -> Tuple[List[str], List[str]]:
    """Return (kept, dropped) character ids for a still, keeping the first MAX_STILL_CHARACTERS."""
    return list(chars_present[:MAX_STILL_CHARACTERS]), list(chars_present[MAX_STILL_CHARACTERS:])


class KeyframeComposer:
    """Quản lý sinh, kiểm định và lập chỉ mục bộ Keyframe `00.png` theo từng bối cảnh."""

    # Structured warnings of the last plan_missing_scene_keyframes call (reset on every call).
    last_plan_warnings: List[Dict[str, Any]] = []

    # Portrait wording pulls the image model to 3:2/4:5 (agy 3-min run: 3 anchors came back 3:2 and were redrawn);
    # the explicit horizontal cue keeps the frame 16:9.
    WIDE_FRAME_CUE = "wide 16:9 horizontal cinema frame with generous background space left and right"

    TURNAROUND_PROMPTS = {
        "three_quarter": (
            "16:9 cinematic medium portrait, " + WIDE_FRAME_CUE + ", 45-degree three-quarter view, "
            "looking slightly off-camera, "
            "preserving the exact face, hair, and wardrobe of Image 1."
        ),
        "full_body": (
            "16:9 cinematic wide full-body shot, head to toe visible, "
            "matching the exact wardrobe, build, and facial features of Image 1."
        ),
    }

    @staticmethod
    def _anchor_path(raw: str, anchors_dir: Path) -> Path:
        path = Path(raw)
        return path if path.is_absolute() else anchors_dir / path.name

    @classmethod
    def _turnaround_slots(cls, bible: Dict[str, Any], anchors_dir: Path):
        for char in bible.get("characters", []):
            if not char.get("anchor_image"):
                continue
            anchor = cls._anchor_path(char["anchor_image"], anchors_dir)
            if not anchor.is_file():
                continue
            refs = char.get("turnaround_images") or {}
            for angle, prompt in cls.TURNAROUND_PROMPTS.items():
                target = anchors_dir / f"{anchor.stem}__{angle}.png"
                configured = refs.get(angle) if isinstance(refs, dict) else None
                if configured and cls._anchor_path(configured, anchors_dir).is_file():
                    continue
                yield char, angle, anchor, target, prompt

    @staticmethod
    def _pack_ok(path: Path) -> bool:
        """A reference-pack file that can be used as a source (same size floor as plates and anchors)."""
        path = Path(path)
        return path.is_file() and path.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES

    @staticmethod
    def ref_pack_on(bible: Dict[str, Any]) -> bool:
        return ref_pack.enabled(bible)

    @classmethod
    def write_ref_pack_manifest(cls, project: Path, bible: Dict[str, Any], manifest: Dict[str, Any]) -> Optional[Path]:
        """ref_pack_manifest.json (tier + reason per character / location); nothing is written with the flag OFF."""
        resolve, match = cls._pack_callables(bible)
        return ref_pack.write_manifest(project, bible, manifest, resolve=resolve, match=match)

    @staticmethod
    def _pack_callables(bible: Optional[Dict[str, Any]] = None):
        """The compiler's own wardrobe and state-window resolvers, handed to ref_pack (lazy: heavy import)."""
        from muse_studio.core.screenplay_compiler import ScreenplayCompiler
        from muse_studio.core import causal_state
        return (ScreenplayCompiler._resolve_chapter_wardrobe,
                causal_state.window_matcher(bible or {}, ScreenplayCompiler._match_window_key))

    @classmethod
    def plan_missing_character_turnarounds(
        cls, bible: Dict[str, Any], anchors_dir: Path, *, manifest: Optional[Dict[str, Any]] = None
    ) -> List[KeyframeItem]:
        if ref_pack.enabled(bible):
            resolve, _ = cls._pack_callables(bible)
            packed: Dict[str, KeyframeItem] = {}
            for _, _, refs, target, prompt in ref_pack.character_slots(
                bible, Path(anchors_dir), manifest, ok=cls._pack_ok, resolve=resolve
            ):
                if target.stem in packed or (target.is_file() and cls.verify_keyframe_image(target)[0]):
                    continue
                packed[target.stem] = KeyframeItem(
                    kf_id=target.stem, prompt=prompt, reference_images=list(refs), aspect_ratio="16:9", output_format="png",
                )
            return list(packed.values())
        items = {}
        for _, _, anchor, target, prompt in cls._turnaround_slots(bible, Path(anchors_dir)):
            if target.stem in items or (target.is_file() and cls.verify_keyframe_image(target)[0]):
                continue
            items[target.stem] = KeyframeItem(
                kf_id=target.stem,
                prompt=f"{prompt} No text, subtitles, logos, or watermarks.",
                reference_images=[anchor],
                aspect_ratio="16:9",
                output_format="png",
            )
        return list(items.values())

    @classmethod
    def save_character_turnarounds(
        cls,
        bible_path: Path,
        bible: Dict[str, Any],
        anchors_dir: Path,
        planned: List[KeyframeItem],
        results: Iterable[Dict[str, Any]],
        report: Dict[str, Any],
    ) -> None:
        # Deferred import because the orchestrator also uses KeyframeComposer.
        try:
            from .autoprod_orchestrator import _write_json_atomic
        except ImportError:
            from core.autoprod_orchestrator import _write_json_atomic

        returned = {}
        for result in results:
            returned.update(result.get("keyframes", {}))

        for item in planned:
            info = returned.get(item.kf_id)
            if not info:
                report["rejected"].append({"id": item.kf_id, "errors": ["MISSING_TURNAROUND_RESULT"]})
                continue
            source = Path(info["path"])
            ok, errors, _ = cls.verify_keyframe_image(source)
            if not ok:
                report["rejected"].append({"id": item.kf_id, "errors": errors})
                continue
            target = anchors_dir / f"{item.kf_id}.png"
            # the film directory is the story bible's (lane contract §10 #6: design write under the film-ledger lock)
            write_design_bytes(Path(bible_path).parent, target, source.read_bytes())
            report["turnarounds_generated"].append(str(target))

        changed = False
        if ref_pack.enabled(bible):
            # v2: map every pack file on disk (views, legacy keys, wd_* by glob; needs no manifest)
            def _usable(p: Path) -> bool:
                return p.is_file() and cls.verify_keyframe_image(p)[0]

            for char in bible.get("characters", []):
                found = ref_pack.character_sync_keys(char, anchors_dir, ok=_usable)
                current = char.get("turnaround_images") if isinstance(char.get("turnaround_images"), dict) else {}
                merged = {**current, **found}
                if found and merged != current:
                    char["turnaround_images"] = merged
                    changed = True
        else:
            for char, angle, _, target, _ in cls._turnaround_slots(bible, anchors_dir):
                if target.is_file() and cls.verify_keyframe_image(target)[0]:
                    if not isinstance(char.get("turnaround_images"), dict):
                        char["turnaround_images"] = {}
                    char["turnaround_images"][angle] = target.name
                    changed = True
        if changed:
            _write_json_atomic(bible_path, bible)

    @staticmethod
    def ensure_asset_dirs(project_dir: Path) -> Dict[str, Path]:
        project_dir = Path(project_dir)
        dirs = {
            "anchors": project_dir / "assets" / "anchors",
            "setups": project_dir / "assets" / "setups",
            "keyframes": project_dir / "assets" / "keyframes",
        }
        for d in dirs.values():
            d.mkdir(parents=True, exist_ok=True)
        return dirs

    @staticmethod
    def verify_keyframe_image(img_path: Path) -> Tuple[bool, List[str], Dict[str, Any]]:
        """Kiểm tra kỹ thuật & độ sạch chữ/sub trên một ảnh keyframe `00.png`."""
        img_path = Path(img_path)
        errors: List[str] = []
        metrics: Dict[str, Any] = {}

        if not img_path.exists():
            return False, [f"MISSING_FILE: {img_path}"], metrics
        size_b = img_path.stat().st_size
        metrics["size_bytes"] = size_b
        if size_b < BatchPackager.MIN_IMAGE_BYTES:
            errors.append(f"TINY_IMAGE: Dung lượng {size_b} bytes < 5KB")

        try:
            with Image.open(img_path) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                metrics["width"] = w
                metrics["height"] = h
                aspect = w / max(1, h)
                metrics["aspect"] = round(aspect, 3)

                if abs(aspect - (16.0 / 9.0)) > 0.08:
                    errors.append(f"BAD_ASPECT_RATIO: {w}x{h} (không đạt chuẩn 16:9)")

                gray = rgb.convert("L")
                stat = ImageStat.Stat(gray)
                stddev = float(stat.stddev[0])
                mean_luma = float(stat.mean[0])
                metrics["luma_mean"] = round(mean_luma, 2)
                metrics["luma_stddev"] = round(stddev, 2)
                # Lesson L68: a dark still makes a dark take (take Y ~ 0.94 * still Y). Warning only: never an error.
                y_lim = round(exposure_mod.full_to_limited(mean_luma), 1)
                metrics["luma_mean_limited"] = y_lim
                kfw = exposure_mod.exposure_warning(
                    y_lim, "keyframe", img_path.stem, exposure_mod.KF_EXPOSURE_LOW_Y, code="KF_EXPOSURE_LOW")
                if kfw:
                    metrics.setdefault("warnings", []).append(kfw)

                if stddev < 5.0:
                    errors.append(f"FLAT_IMAGE: Ảnh phẳng/đơn sắc (stddev={stddev:.2f} < 5.0)")

                # Kiểm tra dải đen letterbox hoặc vùng chữ phụ đề sáng chói ở 16% đáy ảnh
                arr = np.asarray(gray, dtype=np.float32)
                top_strip = arr[: max(1, int(h * 0.08)), :]
                bot_strip = arr[int(h * 0.84) :, :]

                if float(top_strip.mean()) < 4.0 and float(top_strip.std()) < 2.0 and float(bot_strip.mean()) < 4.0 and float(bot_strip.std()) < 2.0:
                    errors.append("LETTERBOX_DETECTED: Phát hiện dải đen letterbox trên/dưới")

                # Quét phát hiện khối chữ trắng viền đen đặc trưng của hardsub ở vùng dưới
                # (pixel rất sáng > 240 xen kẽ pixel tối < 25 có gradient ngang dày đặc)
                sub_band = arr[int(h * 0.80) : int(h * 0.96), int(w * 0.12) : int(w * 0.88)]
                if sub_band.size > 0:
                    bright_ratio = float(np.mean(sub_band > 242))
                    dark_ratio = float(np.mean(sub_band < 20))
                    dx = np.abs(np.diff(sub_band, axis=1))
                    sharp_edges = float(np.mean(dx > 95))
                    metrics["sub_band_bright"] = round(bright_ratio, 4)
                    metrics["sub_band_edges"] = round(sharp_edges, 4)
                    if bright_ratio > 0.03 and dark_ratio > 0.05 and sharp_edges > 0.045:
                        errors.append("SUSPECTED_HARDSUB_TEXT: Vùng đáy ảnh có mật độ cạnh tương phản giống phụ đề cứng")
        except Exception as e:
            errors.append(f"CORRUPT_IMAGE: {e}")

        return len(errors) == 0, errors, metrics

    @classmethod
    def plan_missing_character_anchors(
        cls,
        bible: Dict[str, Any],
        anchors_dir: Path
    ) -> List[KeyframeItem]:
        """Lập danh sách các Character Anchor còn thiếu file trên đĩa."""
        items: List[KeyframeItem] = []
        visual_style = bible.get("world_rules", {}).get(
            "visual_style",
            "cinematic photorealistic 35mm film, realistic lighting"
        )

        for ch in bible.get("characters", []):
            anchor_raw = ch.get("anchor_image")
            if not anchor_raw:
                continue
            target_path = cls._anchor_path(anchor_raw, anchors_dir)
            if target_path.is_file() and target_path.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                continue

            gaze = ch.get("axis_gaze", "looking screen-right")
            anchor_setting = ch.get("anchor_setting") or "neutral realistic interior background softly blurred"
            if ref_pack.gap_g3_enabled(bible):   # gap_g3_v1 (N13): the anchor carries no room into every still
                anchor_setting = "plain mid-grey seamless backdrop, no room, no furniture, no scenery"
            prompt = (
                f"16:9 cinematic medium close-up portrait film still, {cls.WIDE_FRAME_CUE}, {visual_style}. "
                f"Subject: {ch.get('look_verbatim', ch.get('name'))}. "
                f"Composition: {gaze}, eyes clearly open and attentive, {anchor_setting}, "
                f"natural lighting, crisp facial details, five distinct fingers if hands visible. "
                f"No text, no labels, no subtitles, no watermarks, nobody looking directly into the camera lens."
            )
            items.append(
                KeyframeItem(
                    kf_id=target_path.stem,
                    prompt=prompt,
                    reference_images=[],
                    aspect_ratio="16:9",
                    output_format="png",
                )
            )
        return items

    @classmethod
    def plan_missing_location_plates(
        cls,
        bible: Dict[str, Any],
        setups_dir: Path,
        *,
        manifest: Optional[Dict[str, Any]] = None,
    ) -> List[KeyframeItem]:
        """Lập danh sách Master Location Plates 16:9 trống không người (`<loc_id>__master_plate.png`) còn thiếu."""
        setups_dir = Path(setups_dir)
        setups_dir.mkdir(parents=True, exist_ok=True)
        items: List[KeyframeItem] = []
        visual_style = bible.get("world_rules", {}).get(
            "visual_style",
            "cinematic photorealistic 35mm film, realistic lighting"
        )

        for loc in bible.get("locations", []):
            loc_id = loc.get("id")
            if not loc_id:
                continue
            target_path = setups_dir / f"{loc_id}__master_plate.png"
            if target_path.exists() and target_path.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                continue

            loc_name = loc.get("name", loc_id)
            loc_desc = loc.get("look_verbatim") or loc_name
            set_facts = loc.get("set_facts") or []
            set_str = ("Set layout lock: " + "; ".join(set_facts) + ".") if set_facts else ""
            if _lgraph.enabled(bible):  # location_graph_v1: what the set opens onto and its neighbours
                set_str = " ".join([set_str] + [f + "." for f in _lgraph.spatial_facts(bible, loc_id)]).strip()
            lighting = (loc.get("lighting_mood") or "").strip()
            lighting_str = f"Lighting: {lighting.rstrip('.')}." if lighting else ""
            tod_lock_str = ""
            if ((bible.get("world_rules") or {}).get("cinema_staging_v2")) is True:
                from muse_studio.core import cinema_staging_v2 as _cs2_plate

                tod_lock_str = _cs2_plate.infer_location_time_of_day_lock(loc, bible, manifest)

            prompt = (
                f"16:9 widescreen architectural master location plate, empty set with zero people, "
                f"no characters in frame, {visual_style}. "
                f"Setting ({loc_name}): {loc_desc}. {set_str} {lighting_str} {tod_lock_str} "
                f"Establishing architectural perspective, consistent room geometry, natural depth and textures. "
                f"Strictly NO people, NO silhouettes, NO text, NO labels, NO subtitles, NO watermarks, NO logos."
            )
            prompt = re.sub(r"\s+", " ", prompt).strip()
            items.append(
                KeyframeItem(
                    kf_id=f"{loc_id}__master_plate",
                    prompt=prompt,
                    reference_images=[],
                    aspect_ratio="16:9",
                    output_format="png",
                )
            )
        if ref_pack.enabled(bible):
            # v2: reverse/detail angles (need the master first) and key-prop sheets, in the same design group
            _, match = cls._pack_callables(bible)
            extra = list(ref_pack.location_slots(bible, setups_dir, manifest, ok=cls._pack_ok, match=match))
            extra += list(ref_pack.prop_slots(bible, setups_dir, manifest, match))
            for kf_id, target, refs, prompt in extra:
                if cls._pack_ok(target) or any(i.kf_id == kf_id for i in items):
                    continue
                items.append(KeyframeItem(
                    kf_id=kf_id, prompt=prompt, reference_images=list(refs), aspect_ratio="16:9", output_format="png",
                ))
        # location_graph_v1 (default OFF): one plate per (location, time variant) the manifest uses, from the master
        for kf_id, target, refs, prompt in _lgraph.variant_plate_slots(bible, setups_dir, manifest, ok=cls._pack_ok):
            if not any(i.kf_id == kf_id for i in items):
                items.append(KeyframeItem(
                    kf_id=kf_id, prompt=prompt, reference_images=list(refs), aspect_ratio="16:9", output_format="png",
                ))
        # cinema_camera_craft_v3 (default OFF): auto-plan required elevated (elev_diag_35) & detail plates from manifest
        from muse_studio.core import cinema_grammar_v3 as _cg3_pl

        if _cg3_pl.enabled(bible) and isinstance(manifest, dict):
            loc_by_id_pl = {
                str(l.get("id")): l
                for l in (bible.get("locations") or [])
                if isinstance(l, dict) and l.get("id")
            }
            seen_v3_plates: set = set()
            for sh_pl in (manifest.get("shots") or []):
                if not isinstance(sh_pl, dict):
                    continue
                rc_pl = _cg3_pl.get_resolved_craft(sh_pl)
                if rc_pl is None:
                    continue
                lid_pl = str(sh_pl.get("location") or "").strip()
                if not lid_pl or lid_pl not in loc_by_id_pl:
                    continue
                psuf = str(rc_pl.get("plate_suffix") or "").strip()
                tech_pl = str(rc_pl.get("technique") or "").strip()
                if psuf == "elev_diag_35":
                    pkf_id = f"{lid_pl}__elev_diag_35"
                elif psuf == "detail":
                    pkf_id = f"{lid_pl}__detail_plate"
                else:
                    continue
                if pkf_id in seen_v3_plates or any(i.kf_id == pkf_id for i in items):
                    continue
                seen_v3_plates.add(pkf_id)
                ptarget = setups_dir / f"{pkf_id}.png"
                if ptarget.exists() and ptarget.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                    continue
                loc_p = loc_by_id_pl[lid_pl]
                loc_name_p = str(loc_p.get("name") or lid_pl)
                loc_desc_p = str(loc_p.get("look_verbatim") or loc_name_p)
                tod_p = ""
                if ((bible.get("world_rules") or {}).get("cinema_staging_v2")) is True:
                    from muse_studio.core import cinema_staging_v2 as _cs2_pl3

                    tod_p = _cs2_pl3.infer_location_time_of_day_lock(loc_p, bible, manifest)
                master_p = setups_dir / f"{lid_pl}__master_plate.png"
                p_refs = [master_p] if (master_p.exists() and master_p.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES) else []
                cam_p = str(rc_pl.get("camera_clause") or "").strip()
                topo_p = str(rc_pl.get("topology_lock") or "").strip()
                set_p = str(rc_pl.get("setting_clause") or "").strip()
                if psuf == "elev_diag_35":
                    ref_intro = " matching the EXACT room shown in Reference Image 1" if p_refs else ""
                    v3_prompt = (
                        f"16:9 widescreen architectural elevated 35-degree downward diagonal corner plate{ref_intro}, "
                        f"empty unoccupied set with strictly ZERO people, ZERO silhouettes, {visual_style}. "
                        f"Camera: {cam_p}. Setting ({loc_name_p}): {loc_desc_p}. {topo_p} {tod_p} "
                        "Strictly NO duplicated armchairs or furniture, NO people, NO text, NO subtitles, NO watermarks."
                    )
                elif tech_pl in ("footwear_detail_static", "arrival_tilt_feet_to_hand"):
                    ref_intro = " matching the floor material and lighting of Reference Image 1" if p_refs else ""
                    door_extra = (
                        " with the closed oak wooden patient-room doorway threshold and lower vertical door panel clearly visible ahead"
                        if tech_pl == "arrival_tilt_feet_to_hand"
                        else ""
                    )
                    v3_prompt = (
                        f"16:9 widescreen floor-level architectural detail plate of {loc_name_p}{ref_intro}, empty unoccupied floor{door_extra} "
                        f"with strictly ZERO people, ZERO shoes, ZERO silhouettes, {visual_style}. "
                        f"Camera: 50mm lens at 0.20m height (level pitch 0 degrees, roll 0 degrees) over the clean floor surface. "
                        f"Setting: {loc_desc_p}. {tod_p} "
                        "Strictly NO people, NO shoes, NO text, NO subtitles, NO watermarks."
                    )
                else:
                    ref_intro = " matching the EXACT room in Reference Image 1" if p_refs else ""
                    v3_prompt = (
                        f"16:9 widescreen architectural detail plate{ref_intro}, empty unoccupied space with strictly ZERO "
                        f"people, ZERO silhouettes, ZERO reflections of people in glass, {visual_style}. "
                        f"Camera: {cam_p}. Setting ({loc_name_p}): {loc_desc_p}. {set_p} {tod_p} "
                        "Strictly NO people, NO text, NO subtitles, NO watermarks."
                    )
                v3_prompt = re.sub(r"\s+", " ", v3_prompt).strip()
                items.append(
                    KeyframeItem(
                        kf_id=pkf_id,
                        prompt=v3_prompt,
                        reference_images=p_refs,
                        aspect_ratio="16:9",
                        output_format="png",
                    )
                )
        if ((bible.get("world_rules") or {}).get("blocking_v1")) is True:
            from muse_studio.core.plate_gate import reverse_plate_warnings

            # v2: reverse singles whose location has no usable reverse plate (drawn on the side crop meanwhile)
            cls.last_plate_warnings = (cls._mirror_warnings(bible, setups_dir)
                                       + reverse_plate_warnings(manifest or {}, setups_dir))
        return items

    last_plate_warnings: List[Dict[str, Any]] = []

    @staticmethod
    def _mirror_warnings(bible: Dict[str, Any], setups_dir: Path) -> List[Dict[str, Any]]:
        """blocking_v1: REVERSE_PLATE_MIRROR for every reverse plate that is a horizontal flip of its master. Such a
        plate is never used (blocking picks master / side / detail); the warning makes the bad file visible."""
        from muse_studio.core import plate_gate

        out: List[Dict[str, Any]] = []
        for loc in bible.get("locations", []) or []:
            loc_id = loc.get("id") if isinstance(loc, dict) else None
            master = Path(setups_dir) / f"{loc_id}__master_plate.png"
            reverse = Path(setups_dir) / f"{loc_id}__reverse_plate.png"
            if not loc_id or not master.is_file() or not reverse.is_file():
                continue
            try:
                res = plate_gate.mirror_check(master, reverse)
            except Exception as e:  # an unreadable plate must not stop planning; v1 never draws on the reverse
                logger.warning("REVERSE_PLATE_UNREADABLE %s: %s", reverse.name, e)
                continue
            if not res["ok"]:
                w = {"code": "REVERSE_PLATE_MIRROR", "location": loc_id, "plate": reverse.name, **res}
                out.append(w)
                logger.warning("REVERSE_PLATE_MIRROR %s", json.dumps(w, ensure_ascii=False))
        return out

    @staticmethod
    def _group_subject(blk: Dict[str, Any], char_map: Dict[str, Any], primary_cid: Optional[str], primary_look: str,
                       chapter_id: str, shot: Dict[str, Any], max_refs: int,
                       loc_info: Optional[Dict[str, Any]] = None) -> str:
        """blocking_v1 wide shot: everyone present at their mark; the first ``max_refs`` match their identity refs,
        the rest are drawn from their description (smaller in frame, further back)."""
        from muse_studio.core.blocking import position_text
        from muse_studio.core.screenplay_compiler import ScreenplayCompiler

        z_locks = (
            loc_info.get("bank_zone_locks")
            if isinstance((loc_info or {}).get("bank_zone_locks"), dict)
            else {}
        )
        parts = []
        in_frame = list(dict.fromkeys(blk.get("in_frame") or []))
        people = any(not is_extra(char_map.get(c) or {}) for c in in_frame)
        slot = 0   # identity slots go to people in order; a crowd beside them is drawn from its description
        for cid in in_frame:
            c = char_map.get(cid, {})
            crowd = people and is_extra(c)
            i = max_refs if crowd else slot
            slot += 0 if crowd else 1
            if cid == primary_cid and primary_look:
                look = primary_look
            else:
                look = c.get("look_verbatim", "")
                w = ScreenplayCompiler._resolve_chapter_wardrobe(c, chapter_id, shot.get("beat_id")) or ""
                look = f"{look.rstrip('.')}. {ScreenplayCompiler.wardrobe_sentence(w)}" if w else look
            mark = (blk.get("marks") or {}).get(cid)
            where = position_text(mark) if mark else "in frame"
            postures_map = blk.get("postures") if isinstance(blk.get("postures"), dict) else {}
            post_lbl = str(postures_map.get(cid) or "").strip()
            if post_lbl == "seated":
                where = f"{where}, strictly seated upright in the chair/armchair (never standing)"
            elif post_lbl:
                where = f"{where}, {post_lbl} posture"
            m_side = str((mark or {}).get("side") or "").lower() if isinstance(mark, dict) else ""
            if m_side in ("left", "right") and z_locks.get(m_side):
                where = f"{where} ({z_locks[m_side]})"
            if m_side == "left":
                char_gaze = "looking screen-right"
            elif m_side == "right":
                char_gaze = "looking screen-left"
            else:
                char_gaze = str(c.get("axis_gaze") or "")
            ident = "matches their identity reference" if i < max_refs else "drawn from this description only"
            parts.append(f"{look.rstrip('.')} ({char_gaze}), {where}, {ident}")
        shared_sides = {
            str(((blk.get("marks") or {}).get(cid_s) or {}).get("side") or "").lower()
            for cid_s in in_frame
        } - {""}
        empty_side_note = ""
        if len(in_frame) >= 2 and len(shared_sides) == 1:
            only_side = next(iter(shared_sides))
            if only_side in ("left", "right"):
                opp_empty = "right" if only_side == "left" else "left"
                empty_side_note = (
                    f" Spatial aftermath lock: all {len(in_frame)} characters remain together on the screen-{only_side} "
                    f"zone while the screen-{opp_empty} half of the room stands completely unoccupied and empty of people."
                )
        opening = shot.get("opening_state")
        return (f"Group shot, {len(parts)} people, each on their own mark, nobody else in frame: "
                + "; ".join(parts) + "." + empty_side_note
                + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                + (f" {shot['eyeline']}" if shot.get("eyeline") else ""))   # addressee_v1: who looks at whom

    @staticmethod
    def _blocking_plate(setups_dir: Path, loc_id: Optional[str], plate: Optional[str],
                        fallback: Optional[str] = None,
                        warnings: Optional[List[Dict[str, Any]]] = None) -> Optional[Path]:
        """blocking_v1: the location plate file for ``shot.blocking.plate`` (side crops made on demand), else master.
        v2: "reverse" = the reverse plate; missing / mirrored -> ``fallback`` + a warning appended to ``warnings``."""
        from muse_studio.core.plate_gate import blocking_plate

        got, warning = blocking_plate(Path(setups_dir), loc_id, plate, fallback=fallback)
        if warning is not None and warnings is not None:
            warnings.append(warning)
        return got

    @staticmethod
    def _note_stale_reverse(kf_dir: Path, setups_dir: Path, shot: Dict[str, Any], key_still: Optional[str],
                            index: Dict[str, str], plan_warnings: List[Dict[str, Any]]) -> None:
        """blocking v2: an existing still of a reverse single drawn on the fallback plate while the reverse plate now
        exists -> BLOCKING_REVERSE_STILL_STALE (the still is kept, not overwritten). Checks the keyframe_key still and
        an older still bound by shot id (that binding wins in the compiler)."""
        from muse_studio.core.plate_gate import reverse_still_stale

        cands = [(key_still, "key")] if key_still else []
        bound = index.get(shot.get("shot_id") or "")
        if bound and bound != key_still:
            cands.append((bound, "shot_id"))
        for still, by in cands:
            w = reverse_still_stale(kf_dir, setups_dir, shot, still, bound_by=by)
            if w is not None:
                plan_warnings.append(w)
                logger.warning("%s %s", w["code"], json.dumps(w, ensure_ascii=False))

    # framing -> view keys, closest first. Legacy keys first (byte-identical for a legacy-only project), then the
    # ref_pack v2 names. "profile" is a v2 view too (before S2b nothing generated it).
    _VIEW_PREFS = {
        "profile": ("profile",),
        "three_quarter": ("three_quarter", "three_quarter_left", "three_quarter_right"),
        "full_body": ("full_body", "full_body_standing"),
    }
    # the view names tools/codex_stills.py writes (assets/anchors/views/<char id>__<name>.png)
    _CODEX_VIEW_NAMES = {"front_neutral": "front", "back_ots": "back"}

    @staticmethod
    def stamp_shot_bindings(project_dir: Path, manifest: Dict[str, Any], kf_id: str, dest: Path,
                            kf_index: Dict[str, str]) -> List[str]:
        """L71: after a still ``dest`` was drawn under ``kf_id`` and indexed, record that key for every shot id the index
        binds to this still (the shot id is ``kf_id`` itself, or its index entry is ``dest``), so the compiler can tell
        a current shot-id still from a stale one. Returns the stamped shot ids."""
        from muse_studio.core import keyframe_bindings
        stamped: List[str] = []
        for shot in (manifest or {}).get("shots", []):
            sid, key = shot.get("shot_id"), shot.get("keyframe_key")
            if not sid or not key or key != kf_id:
                continue
            bound = kf_index.get(sid)
            if sid == kf_id or (bound and Path(str(bound)) == Path(str(dest))):
                keyframe_bindings.stamp(project_dir, sid, kf_id, str(bound or dest))
                stamped.append(sid)
        return stamped

    @classmethod
    def _find_view_file(cls, char_info: Dict[str, Any], key: str, anchors_dir: Path,
                        view_gate: bool = False) -> Optional[Path]:
        """One view file of a character: the bible's configured name, then the ref_pack naming convention, then the
        codex_stills folder. ``None`` when none of them exists. ``view_gate`` (view_gate_v1): a codex_stills view is
        used only when it is approved, checked and unchanged (``studio_face.view_gate``)."""
        views_dir = (Path(anchors_dir) / "views").resolve() if view_gate else None

        def _gated(path: Path) -> bool:   # view_gate_v1: a file in the codex_stills folder, however named, must pass the gate
            if views_dir is None or path.resolve().parent != views_dir:
                return True
            from studio_face import view_gate as _view_gate
            return _view_gate.is_ref_ok(path)

        turnaround = char_info.get("turnaround_images")
        if isinstance(turnaround, dict) and turnaround.get(key):
            tp = cls._anchor_path(turnaround[key], anchors_dir)
            if tp.is_file() and _gated(tp):
                return tp
        anchor_raw = char_info.get("anchor_image")
        if anchor_raw:
            anchor = cls._anchor_path(anchor_raw, anchors_dir)
            if anchor.is_file():
                tp = ref_pack._view_target(anchors_dir, anchor, key)
                if tp.is_file() and _gated(tp):
                    return tp
        cid = str(char_info.get("id") or "")
        if cid:
            tp = Path(anchors_dir) / "views" / f"{cid}__{cls._CODEX_VIEW_NAMES.get(key, key)}.png"
            if tp.is_file() and _gated(tp):
                return tp
        return None

    @staticmethod
    def _resolve_character_ref(
        char_info: Optional[Dict[str, Any]],
        framing: str,
        anchors_dir: Path,
        view_gate: bool = False,
        cinema_v2: bool = False,
        posture: str = "",
    ) -> Optional[Path]:
        if not char_info:
            return None
        f_low = (framing or "").lower()
        p_low = str(posture or "").strip().lower()
        group: Optional[str] = None
        if "profile" in f_low:
            group = "profile"
        elif p_low == "seated":
            # Never pass a standing full_body turnaround for a seated character (causes standing posture hallucination)
            group = "three_quarter"
        elif "ots" in f_low or "over-the-shoulder" in f_low or "over the shoulder" in f_low:
            group = "three_quarter"
        elif "wide" in f_low or (cinema_v2 and any(k in f_low for k in ("two-shot", "two shot", "cowboy", "establishing"))):
            group = "full_body"
        elif "three-quarter" in f_low or "three quarter" in f_low or (cinema_v2 and "medium" in f_low and "close" not in f_low):
            group = "three_quarter"
        if group:
            for key in KeyframeComposer._VIEW_PREFS[group]:
                tp = KeyframeComposer._find_view_file(char_info, key, anchors_dir, view_gate)
                if tp is not None:
                    return tp

        anchor_raw = char_info.get("anchor_image")
        if anchor_raw:
            ap = KeyframeComposer._anchor_path(anchor_raw, anchors_dir)
            if ap.is_file():
                return ap
        return None

    @classmethod
    def plan_missing_scene_keyframes(
        cls,
        bible: Dict[str, Any],
        manifest: Dict[str, Any],
        project_dir: Path
    ) -> List[KeyframeItem]:
        """
        Gom các shot theo `keyframe_key` (bối cảnh + cỡ cảnh + nhân vật + trạng thái đạo cụ)
        để sinh các Keyframe `00.png` đúng bối cảnh còn thiếu.
        """
        dirs = cls.ensure_asset_dirs(project_dir)
        anchors_dir = dirs["anchors"]
        setups_dir = dirs["setups"]
        kf_dir = dirs["keyframes"]

        char_map = {c["id"]: c for c in bible.get("characters", [])}
        loc_map = {loc["id"]: loc for loc in bible.get("locations", [])}
        blocking_on = ((bible.get("world_rules") or {}).get("blocking_v1")) is True
        from muse_studio.core.blocking import edge_enabled as _edge_enabled
        from muse_studio.core.kf_staging import is_insert_item as _is_insert_item
        from studio_face import kf_text as _kf_text
        edge_on = blocking_on and _edge_enabled(bible)   # presence_edge_v1: the CURRENT flag, not a stale manifest key
        causal_on = ((bible.get("world_rules") or {}).get("causal_state_v1")) is True
        still_scope_on = still_scope.enabled(bible)
        cinema_staging_v2_kf = ((bible.get("world_rules") or {}).get("cinema_staging_v2")) is True
        from muse_studio.core import cinema_grammar_v3 as _cg3_kf

        v3_craft_on = _cg3_kf.enabled(bible)
        insert_on = ((bible.get("world_rules") or {}).get("insert_still_v1")) is True or cinema_staging_v2_kf
        blank_sign_on = ((bible.get("world_rules") or {}).get("blank_sign_v1")) is True  # default OFF: no blank-sign clause
        view_gate_on = ((bible.get("world_rules") or {}).get("view_gate_v1")) is True  # default OFF: any codex view is a ref
        cinema_v2_on = ((bible.get("world_rules") or {}).get("cinematic_camera_v2")) is True
        sc_locks = None   # still_continuity_v1 (WP-C, default OFF): scene time of day, wardrobe, prop holder in every KF
        if ((bible.get("world_rules") or {}).get("still_continuity_v1")) is True:
            from muse_studio.core import still_continuity as _sc
            sc_locks = _sc.time_locks(manifest, bible)
            sc_beats = _sc.row_beats(manifest, bible)
        visual_style = bible.get("world_rules", {}).get(
            "visual_style",
            "cinematic photorealistic 35mm film, realistic lighting"
        )

        kf_index_path = kf_dir / "keyframes_index.json"
        existing_index: Dict[str, str] = {}
        if kf_index_path.exists():
            for _att_idx in range(3):
                try:
                    existing_index = json.loads(kf_index_path.read_text(encoding="utf-8"))
                    break
                except (OSError, ValueError):
                    if _att_idx == 2:
                        raise
                    import time as _t_idx
                    _t_idx.sleep(0.04)

        require_current_staging(manifest)
        from muse_studio.core.preprod_axis import pair_placement
        from muse_studio.core.screenplay_compiler import ScreenplayCompiler

        planned: Dict[str, KeyframeItem] = {}
        plan_warnings: List[Dict[str, Any]] = []
        cls.last_plan_warnings = plan_warnings
        pack_on = ref_pack.enabled(bible)
        pack_resolve, pack_match = cls._pack_callables(bible) if pack_on else (None, None)

        def _note_dropped(shot: Dict[str, Any], kf_key: str, kept_ids: List[str], dropped_ids: List[str],
                          limit: int = MAX_STILL_CHARACTERS) -> None:
            if not dropped_ids:
                return
            warning = {
                "code": REF_CHARACTER_DROPPED,
                "shot_id": shot.get("shot_id"),
                "kf_id": kf_key,
                "kept": kept_ids,
                "dropped": dropped_ids,
                "limit": limit,
            }
            plan_warnings.append(warning)
            logger.warning("%s %s", REF_CHARACTER_DROPPED, json.dumps(warning, ensure_ascii=False))

        bound_keys = {
            s.get("keyframe_key")
            for s in manifest.get("shots", [])
            if s.get("keyframe_key") and existing_index.get(s.get("shot_id") or "")
        }

        from muse_studio.core import plate_gate as _pg_kf
        from muse_studio.core import sequence_continuity as _seq_kf

        seq_cont_on = _seq_kf.enabled(bible)
        scene_master_info: Dict[str, Dict[str, Any]] = {}
        if seq_cont_on:
            sc_runs_kf: List[Tuple[str, List[Dict[str, Any]]]] = []
            for sh_m in manifest.get("shots", []):
                if not isinstance(sh_m, dict):
                    continue
                sk_m = _seq_kf._shot_scene_key(sh_m)
                if not sc_runs_kf or sc_runs_kf[-1][0] != sk_m:
                    sc_runs_kf.append((sk_m, []))
                sc_runs_kf[-1][1].append(sh_m)
            for sk_m, sc_list_m in sc_runs_kf:
                m_shot = next(
                    (s for s in sc_list_m if str(s.get("continuity_role") or "") == "scene_establish"),
                    None,
                )
                if m_shot is None and sc_list_m and str((sc_list_m[0].get("blocking") or {}).get("tier") or "") == "wide":
                    m_shot = sc_list_m[0]
                if m_shot is None:
                    continue
                m_sid = str(m_shot.get("shot_id") or "")
                m_key = str(m_shot.get("keyframe_key") or "")
                m_blk = m_shot.get("blocking") if isinstance(m_shot.get("blocking"), dict) else {}
                m_marks = m_blk.get("marks") if isinstance(m_blk.get("marks"), dict) else {}
                m_in = [str(c) for c in (m_blk.get("in_frame") or m_shot.get("characters_present") or []) if c]
                m_banks = {
                    "left": [c for c in m_in if str((m_marks.get(c) or {}).get("side") or "") == "left"],
                    "right": [c for c in m_in if str((m_marks.get(c) or {}).get("side") or "") == "right"],
                }
                # L097: Only slice `ensure_scene_master_crop` from a true 2-bank `master` wide establishing shot;
                # slicing the right half of a 1-bank `side_left` nursing-counter shot leaks the inner counter onto visitor shots!
                if not (m_banks["left"] and m_banks["right"] and str(m_blk.get("plate") or "master") == "master"):
                    continue
                m_file: Optional[Path] = None
                for cand_raw in (
                    existing_index.get(m_sid),
                    setups_dir / f"KF_{m_sid}.png" if m_sid else None,
                    existing_index.get(m_key),
                    kf_dir / f"{m_key}.png" if m_key else None,
                ):
                    if not cand_raw:
                        continue
                    cp_m = Path(cand_raw)
                    if cp_m.is_file() and cp_m.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                        m_file = cp_m
                        break
                scene_master_info[sk_m] = {
                    "shot_id": m_sid,
                    "kf_key": m_key,
                    "banks": m_banks,
                    "file": m_file,
                }

        for shot in manifest.get("shots", []):
            kf_key = shot.get("keyframe_key")
            if not kf_key:
                continue
            target_file = kf_dir / f"{kf_key}.png"
            if target_file.exists() and target_file.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                existing_index[kf_key] = str(target_file)
                if blocking_on:
                    cls._note_stale_reverse(kf_dir, setups_dir, shot, str(target_file), existing_index,
                                            plan_warnings)
                continue
            mapped = existing_index.get(kf_key)
            if mapped and Path(mapped).exists() and Path(mapped).stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                if blocking_on:
                    cls._note_stale_reverse(kf_dir, setups_dir, shot, str(mapped), existing_index,
                                            plan_warnings)
                continue
            if kf_key in planned:
                if blocking_on and existing_index.get(shot.get("shot_id") or ""):
                    cls._note_stale_reverse(kf_dir, setups_dir, shot, None, existing_index, plan_warnings)
                continue

            loc_id = shot.get("location")
            loc_info = loc_map.get(loc_id, {})
            loc_desc = loc_info.get("look_verbatim", "realistic airport interior")
            if seq_cont_on and blank_sign_on:
                loc_desc = _seq_kf.scrub_named_set_signage(loc_desc)
            set_facts = loc_info.get("set_facts", [])
            set_str = ("Layout: " + "; ".join(set_facts) + ".") if set_facts else ""
            blk = (shot.get("blocking") if blocking_on and isinstance(shot.get("blocking"), dict)
                   else None)  # blocking_v1 only: the CURRENT flag, not a stale manifest key
            blk_plate = None
            if blk is not None:
                set_str = ("Layout: " + "; ".join(blk.get("set_facts") or []) + ".") if blk.get("set_facts") else ""
                rev_w: List[Dict[str, Any]] = []
                if seq_cont_on and blk.get("plate") in ("side_left", "side_right"):
                    blk_plate = _pg_kf.ensure_bank_side_plate(setups_dir, loc_id, str(blk["plate"]).split("_", 1)[1])
                else:
                    blk_plate = cls._blocking_plate(setups_dir, loc_id, blk.get("plate"), blk.get("fallback_plate"), rev_w)
                for w_ in rev_w:  # blocking v2: no usable reverse plate -> the still is drawn on the fallback plate
                    from muse_studio.core.blocking import facts_for_plate

                    fb_facts = facts_for_plate(loc_info, w_["fallback"])
                    set_str = ("Layout: " + "; ".join(fb_facts) + ".") if fb_facts else ""
                    w_.update(shot_id=shot.get("shot_id"), kf_id=kf_key)
                    plan_warnings.append(w_)
                    logger.warning("%s %s", w_["code"], json.dumps(w_, ensure_ascii=False))
                if blk.get("plate") == "reverse":  # provenance: the key does not say which plate the still used
                    from muse_studio.core.plate_gate import note_reverse_fallback

                    shot_bound = bool(existing_index.get(shot.get("shot_id") or ""))
                    note_reverse_fallback(kf_dir, kf_key, shot.get("shot_id"), rev_w[0] if rev_w else None,
                                          bound_by_shot_id=(kf_key in bound_keys))
                    if shot_bound and not rev_w:   # the old still still wins by shot id: say so
                        cls._note_stale_reverse(kf_dir, setups_dir, shot, None, existing_index, plan_warnings)
            tod_plate = _lgraph.plate_for(bible, shot, setups_dir, cls._pack_ok) if loc_id else None
            if tod_plate is not None and blk_plate is not None:
                blk_plate = tod_plate  # location_graph_v1: the drawn time-of-day plate beats a day blocking plate

            chars_present = extras_last(shot.get("characters_present"), char_map)
            raw_shot_blk = shot.get("blocking") if isinstance(shot.get("blocking"), dict) else None
            ots_shd_cid = str(shot.get("ots_shoulder_cid") or "").strip()
            lip_vis_kf = str(shot.get("lip_visibility") or "").strip().lower()
            if (
                (cinema_v2_on or lip_vis_kf == "offscreen_speaker")
                and raw_shot_blk is not None
                and isinstance(raw_shot_blk.get("in_frame"), list)
            ):
                chars_for_still = extras_last(raw_shot_blk["in_frame"], char_map)
            else:
                chars_for_still = chars_present
            # For Over-the-Shoulder stills, never pass a frontal portrait of the back-turned shoulder character unless back_ots exists
            if ots_shd_cid and shot.get("primary_character_id") and ots_shd_cid != shot.get("primary_character_id"):
                chars_for_still = [c for c in chars_for_still if c != ots_shd_cid]
                if not chars_for_still and shot.get("primary_character_id"):
                    chars_for_still = [str(shot["primary_character_id"])]
            rc_kf = _cg3_kf.get_resolved_craft(shot) if v3_craft_on else None
            v3_tech_kf = str(rc_kf.get("technique") or "") if rc_kf else ""
            v3_env_kf = v3_tech_kf in ("environment_static", "environment_lateral_slider")
            v3_env_slider_kf = v3_tech_kf == "environment_lateral_slider"
            v3_fw_kf = v3_tech_kf == "footwear_detail_static"
            v3_arr_tilt_kf = v3_tech_kf == "arrival_tilt_feet_to_hand"
            v3_face_free_detail_kf = v3_fw_kf or v3_arr_tilt_kf
            v3_high_diag_kf = v3_tech_kf == "high_diagonal_35_static"
            v3_auth_low_kf = v3_tech_kf == "authority_low_static"

            role_kf_now = str(shot.get("continuity_role") or "")
            is_tight_closeup_role = role_kf_now == "tight_closeup"
            scene_anchored_plate: Optional[Path] = None
            if is_tight_closeup_role:
                blk_plate = None
            elif v3_high_diag_kf:
                elev_p = (setups_dir / f"{loc_id}__elev_diag_35.png") if loc_id else None
                if not (elev_p and elev_p.is_file() and elev_p.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES):
                    raise ValueError(
                        f"CGV3_MISSING_ELEVATED_PLATE ({shot.get('shot_id') or kf_key}): "
                        f"high_diagonal_35_static requires approved elevated view plate {elev_p}; refusing eye-level fallback."
                    )
                blk_plate = elev_p
                scene_anchored_plate = elev_p
            elif seq_cont_on and blk is not None and blk.get("plate") in ("side_left", "side_right"):
                sk_now = _seq_kf._shot_scene_key(shot)
                minfo = scene_master_info.get(sk_now)
                b_side_now = str(blk["plate"]).split("_", 1)[1]
                if (
                    minfo
                    and minfo.get("file") is not None
                    and str(shot.get("shot_id") or "") != minfo["shot_id"]
                    and kf_key != minfo["kf_key"]
                ):
                    m_cids_side = minfo["banks"].get(b_side_now) or []
                    sh_marks = blk.get("marks") if isinstance(blk.get("marks"), dict) else {}
                    vis_on_bank = [
                        c
                        for c in chars_for_still
                        if str((sh_marks.get(c) or {}).get("side") or blk.get("bank_side") or "") == b_side_now
                    ]
                    if m_cids_side and set(m_cids_side).issubset(set(vis_on_bank)):
                        mcrop = _pg_kf.ensure_scene_master_crop(setups_dir, minfo["file"], sk_now, b_side_now)
                        if mcrop is not None:
                            blk_plate = mcrop
                            scene_anchored_plate = mcrop
                # If an earlier 35mm same_bank_cluster setup of the EXACT same co-bank pair is already available in
                # this scene (even when no scene-master image exists yet), condition 50mm/intra-bank variants on that
                # verified pair setup so counter/furniture geometry stays locked across the cut.
                if (
                    cinema_staging_v2_kf
                    and blk.get("same_bank_cluster") is True
                    and len(chars_for_still) == 2
                    and str(shot.get("continuity_role") or "") in ("same_bank_cluster", "intra_bank_dialogue", "reverse_reaction_cut")
                ):
                    for sh_prev in manifest.get("shots", []):
                        if not isinstance(sh_prev, dict) or sh_prev.get("shot_id") == shot.get("shot_id"):
                            if isinstance(sh_prev, dict) and sh_prev.get("shot_id") == shot.get("shot_id"):
                                break
                            continue
                        if _seq_kf._shot_scene_key(sh_prev) != sk_now:
                            continue
                        p_blk = sh_prev.get("blocking") if isinstance(sh_prev.get("blocking"), dict) else {}
                        if (
                            p_blk.get("same_bank_cluster") is True
                            and p_blk.get("plate") == blk.get("plate")
                            and set(p_blk.get("in_frame") or []) == set(chars_for_still)
                            and str(sh_prev.get("continuity_role") or "") == "same_bank_cluster"
                            and sh_prev.get("keyframe_key") != kf_key
                        ):
                            cand_prev_paths = [setups_dir / f"KF_{sh_prev.get('shot_id')}.png"]
                            if sh_prev.get("keyframe_key"):
                                cand_prev_paths.append(kf_dir / f"{sh_prev.get('keyframe_key')}.png")
                            for cand_prev_kf in cand_prev_paths:
                                if cand_prev_kf.is_file() and cand_prev_kf.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                                    blk_plate = cand_prev_kf
                                    scene_anchored_plate = cand_prev_kf
                                    break
                            if scene_anchored_plate in cand_prev_paths:
                                break
            if blk is not None:  # blocking v2: a wide group shot with 3+ in frame gets 3 identity refs
                ots_filtered_shot = (
                    {**shot, "blocking": {**blk, "in_frame": chars_for_still}}
                    if (ots_shd_cid and ots_shd_cid != shot.get("primary_character_id"))
                    else shot
                )
                still_kept, still_dropped, still_cap = ref_pack.still_ref_ids(bible, ots_filtered_shot, chars_for_still)
            else:
                (still_kept, still_dropped), still_cap = (
                    dropped_still_characters(identity_cast(chars_for_still, char_map)), MAX_STILL_CHARACTERS)
            primary_cid = shot.get("primary_character_id")
            primary_char = char_map.get(primary_cid, {})
            framing = shot.get("framing", "Medium Shot")
            framing_p = ScreenplayCompiler.group_framing_label(framing, blk.get("in_frame") or []) if blk is not None else framing
            gaze = shot.get("gaze", "looking screen-right")
            chapter_id = str(shot.get("chapter_id") or "CH01")
            wardrobe = (shot.get("wardrobe_resolved") or shot.get("wardrobe_override") or "").strip()
            if (
                cinema_staging_v2_kf
                and chars_for_still
                and primary_cid not in chars_for_still
                and not (is_prop_insert or state_insert or rest_insert or authored_insert)
            ):
                primary_cid = chars_for_still[0]
                primary_char = char_map.get(primary_cid, {})
                wardrobe = (shot.get("wardrobe_override") or "").strip() or (
                    ScreenplayCompiler._resolve_chapter_wardrobe(primary_char, chapter_id, shot.get("beat_id")) or ""
                )
            if not wardrobe and isinstance(primary_char.get("wardrobe_by_chapter"), dict):
                wardrobe = str(primary_char["wardrobe_by_chapter"].get(chapter_id) or "").strip()

            is_prop_insert = shot.get("cutaway_type") == "prop_insert"
            stage = shot.get("staging") or {}
            state_insert = stage.get("kind") == "state_insert"
            source_action = stage.get("kind") == "source_action"
            rest_insert = bool(blk is not None and shot.get("prop_at_rest") and is_prop_insert
                               and not state_insert and not source_action)   # WP-O: no hand in this still
            # insert_still_v1 (D22, KF_S002): an authored insert (framing "Insert", no cutaway_type / staging kind) is drawn on
            # the insert path: detail plate, no layout, no face / gaze cue; a hand only when its own text shows one.
            authored_insert = bool(insert_on and not (is_prop_insert or state_insert or source_action)
                                   and _is_insert_item(shot))
            scope_this_still = still_scope_on and not (still_scope.exempt(shot) or authored_insert)
            if scope_this_still:
                set_str = still_scope.layout(set_str, bible)
            insert_text = _NO_HAND_RE.sub(" ", f"{shot.get('opening_state') or ''} {shot.get('action_summary') or ''}")
            insert_hand = bool(authored_insert and primary_cid and _HAND_RE.search(insert_text))
            # The compiler leaves primary_character_id empty when nobody is present in the beat.
            empty_scene = v3_env_kf or (not chars_present and not primary_cid and not state_insert and not is_prop_insert
                           and not authored_insert)
            if v3_env_kf:
                chars_for_still = []
                chars_present = []
                primary_cid = None
                primary_char = {}
            blk_pair_sides: Optional[Tuple[str, str]] = None
            if blk is not None and len(chars_present) >= 2:
                m_ = blk.get("marks") or {}
                c0, c1 = chars_present[0], chars_present[1]
                s0, s1 = (m_.get(c0) or {}).get("side"), (m_.get(c1) or {}).get("side")
                if {s0, s1} == {"left", "right"}:
                    blk_pair_sides = (c0, c1) if s0 == "left" else (c1, c0)

            edge_side: Dict[str, str] = {}
            if edge_on and blk is not None and blk.get("edge") and not (is_prop_insert or state_insert or empty_scene or authored_insert):
                edge_side = {str(c): str((blk.get("edge_side") or {}).get(c) or "") for c in blk["edge"]}
                edge_side = {c: sd for c, sd in edge_side.items() if sd in ("left", "right") and c in char_map}
            hand_appearance_ref = None
            refs: List[Path] = []
            packed: List[ref_pack.Ref] = []
            if pack_on:
                kept_ids, dropped_ids = still_kept, still_dropped
                if not (is_prop_insert or state_insert or authored_insert):
                    _note_dropped(shot, kf_key, kept_ids, dropped_ids, still_cap)
                placement: Dict[str, str] = {}
                if len(kept_ids) == 2:  # 3 kept only in a blocking wide: its marks set the sides below
                    if blk_pair_sides is not None and set(kept_ids) == set(blk_pair_sides):
                        placement = {blk_pair_sides[0]: "screen-left", blk_pair_sides[1]: "screen-right"}
                    else:
                        pair_ = [(cid, char_map.get(cid, {})) for cid in kept_ids]
                        left_, right_ = pair_ if pair_placement(pair_[0][1], pair_[1][1])[0] is pair_[0][1] else pair_[::-1]
                        placement = {left_[0]: "screen-left", right_[0]: "screen-right"}
                if blk is not None and blk.get("tier") == "wide":  # blocking_v1: the marks decide the sides
                    marks_ = blk.get("marks") or {}
                    placement = {cid: f"screen-{marks_[cid]['side']} {marks_[cid].get('depth', 'front')}" for cid in kept_ids
                                 if cid in marks_}
                if rest_insert or v3_env_kf or v3_face_free_detail_kf:
                    pack_ids = []
                elif is_prop_insert or state_insert:
                    pack_ids = [primary_cid] if primary_cid else []
                elif authored_insert:
                    pack_ids = [primary_cid] if insert_hand else []   # a face-free insert takes no portrait
                else:
                    pack_ids = kept_ids or ([primary_cid] if primary_cid and not empty_scene else [])
                packed = ref_pack.select_refs(
                    bible, shot, anchors_dir, setups_dir, ok=cls._pack_ok, resolve=pack_resolve, match=pack_match,
                    placement=placement, char_ids=pack_ids,
                    prop_insert=(is_prop_insert and not state_insert) or insert_hand,
                    state_insert=state_insert or rest_insert or (authored_insert and not insert_hand), empty_scene=empty_scene,
                    **({"location_plate": blk_plate} if blk_plate is not None else {}),
                    **({"edge": {c: sd for c, sd in edge_side.items() if not is_extra(char_map.get(c) or {})}}
                       if edge_side else {}),   # a crowd keeps its edge clause but takes no reference slot
                )
                if v3_arr_tilt_kf:
                    ext_thr_p = setups_dir / f"{loc_id}__ext_door_threshold.png"
                    if ext_thr_p.exists() and ext_thr_p.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                        packed = [r for r in packed if r.kind != "location"] + [ref_pack.Ref("location", ext_thr_p, "exterior doorway threshold")]
                    elif "corridor" in str(loc_id or "").lower() or "hall" in str(loc_id or "").lower():
                        packed = [r for r in packed if r.kind != "location" or r.path.name.endswith("__detail_plate.png")]
                    else:
                        packed = [r for r in packed if r.kind != "location"]
                elif authored_insert or is_tight_closeup_role:   # no detail plate drawn: select_refs falls back to the master (the wide); never pass that
                    packed = [r for r in packed if r.kind != "location" or r.path.name.endswith("__detail_plate.png")]
                refs = [r.path for r in packed]
                if (((is_prop_insert and not state_insert and not rest_insert) or insert_hand)
                        and packed and packed[0].kind in ("character", "wardrobe")):
                    hand_appearance_ref = packed[0].path
            elif authored_insert:   # insert_still_v1 without ref_pack: the hand ref only when a hand is shown
                if insert_hand:
                    hand_appearance_ref = cls._resolve_character_ref(primary_char, "", anchors_dir, view_gate_on)
                    if hand_appearance_ref:
                        refs.append(hand_appearance_ref)
            elif is_prop_insert and not state_insert and not rest_insert:
                hand_appearance_ref = cls._resolve_character_ref(primary_char, "", anchors_dir, view_gate_on)
                if hand_appearance_ref:
                    refs.append(hand_appearance_ref)
            elif rest_insert or v3_env_kf or v3_face_free_detail_kf:
                pass   # WP-O & v3 face-free profiles take no character portrait reference
            else:
                kept_ids, dropped_ids = still_kept, still_dropped
                _note_dropped(shot, kf_key, kept_ids, dropped_ids, still_cap)
                post_by_cid = (raw_shot_blk.get("postures") or {}) if isinstance(raw_shot_blk, dict) else {}
                for cid in kept_ids:
                    c_info = char_map.get(cid)
                    cp = cls._resolve_character_ref(
                        c_info, framing, anchors_dir, view_gate_on, cinema_v2_on, posture=str(post_by_cid.get(cid) or "")
                    )
                    if cp and cp not in refs:
                        refs.append(cp)
                if not refs and not empty_scene:
                    cp = cls._resolve_character_ref(
                        primary_char,
                        framing,
                        anchors_dir,
                        view_gate_on,
                        cinema_v2_on,
                        posture=str(post_by_cid.get(primary_cid or "") or ""),
                    )
                    if cp:
                        refs.append(cp)
                for cid in (edge_side if refs else {}):   # presence_edge_v1: secondary, only after the subject's ref
                    if is_extra(char_map.get(cid) or {}):
                        continue   # a crowd keeps its edge clause but never takes a person's reference slot
                    cp = cls._resolve_character_ref(
                        char_map.get(cid), framing, anchors_dir, view_gate_on, cinema_v2_on, posture=str(post_by_cid.get(cid) or "")
                    )
                    if cp and cp not in refs:
                        refs.append(cp)

            is_threshold_role = str(shot.get("continuity_role") or "") in ("character_entrance", "character_exit")
            is_exit_role = str(shot.get("continuity_role") or "") == "character_exit"
            open_plan_corr = bool((raw_shot_blk or {}).get("open_plan_corridor"))
            z_locks_kf = (
                loc_info.get("bank_zone_locks")
                if isinstance(loc_info.get("bank_zone_locks"), dict)
                else {}
            )
            ots_view_kf: Dict[str, Any] = {}
            if cinema_staging_v2_kf and ots_shd_cid and primary_cid and ots_shd_cid != primary_cid:
                from muse_studio.core import production_design as _pd_ots

                marks_ots = (raw_shot_blk.get("marks") or {}) if isinstance(raw_shot_blk, dict) else {}
                b_left_ots = [c for c, m in marks_ots.items() if isinstance(m, dict) and str(m.get("side") or "") == "left"]
                b_right_ots = [c for c, m in marks_ots.items() if isinstance(m, dict) and str(m.get("side") or "") == "right"]
                for _oc in (primary_cid, ots_shd_cid):
                    if _oc not in b_left_ots and _oc not in b_right_ots:
                        _g_oc = str((char_map.get(_oc) or {}).get("axis_gaze") or "").lower()
                        if "screen-left" in _g_oc:
                            b_right_ots.append(_oc)
                        else:
                            b_left_ots.append(_oc)
                post_ots_map = (raw_shot_blk.get("postures") or {}) if isinstance(raw_shot_blk, dict) else {}
                slots_ots = _pd_ots.build_scene_3d_slots(
                    loc_info,
                    b_left_ots,
                    b_right_ots,
                    post_ots_map,
                    char_map,
                    bible.get("props_ledger") or [],
                    shot,
                )
                ots_view_kf = _pd_ots.resolve_ots_camera_view(loc_info, primary_cid, ots_shd_cid, slots_ots)
                if ots_view_kf.get("suppress_lateral_master_plate"):
                    refs = [
                        r
                        for r in refs
                        if not (
                            r.name.endswith("__master_plate.png")
                            or "__master_anchor_" in r.name
                            or "__side_left_" in r.name
                            or "__side_right_" in r.name
                        )
                    ]
            if loc_id and not pack_on and not ots_view_kf.get("suppress_lateral_master_plate"):
                if v3_high_diag_kf:
                    plate_path = scene_anchored_plate  # never fall back to eye-level master plate for 35-deg elevated view
                else:
                    plate_path = scene_anchored_plate or tod_plate or blk_plate or (
                        setups_dir / f"{loc_id}__master_plate.png")  # scene-anchored bank/master crop beats generic plate
                    if v3_arr_tilt_kf:
                        ext_thr = setups_dir / f"{loc_id}__ext_door_threshold.png"
                        if ext_thr.exists() and ext_thr.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                            plate_path = ext_thr
                        elif "corridor" in loc_id.lower() or "hall" in loc_id.lower():
                            plate_path = setups_dir / f"{loc_id}__detail_plate.png"
                        else:
                            plate_path = None  # never anchor exterior hallway door threshold to an interior bedroom/room plate
                    elif authored_insert or is_threshold_role or is_tight_closeup_role or v3_env_kf or v3_fw_kf:   # D22 + threshold/closeup/v3 detail isolation
                        plate_path = setups_dir / f"{loc_id}__detail_plate.png"
                if plate_path is not None and plate_path.exists() and plate_path.stat().st_size >= BatchPackager.MIN_IMAGE_BYTES:
                    if plate_path not in refs:
                        refs.append(plate_path)

            def _strip_front_chest_badges_for_rear(desc_txt: str) -> str:
                cleaned = re.sub(
                    r",?\s*(?:and\s+)?(?:a\s+|an\s+|her\s+|his\s+)?(?:[\w-]+\s+){0,3}"
                    r"(?:lanyard(?:\s+keycard)?|keycard|id\s+badge(?:\s+reel)?|badge(?:\s+reel)?)\b",
                    "",
                    desc_txt,
                    flags=re.I,
                )
                return re.sub(r"\s{2,}", " ", cleaned).replace(" ,", ",").replace("..", ".").strip()

            def _strip_hidden_footwear(desc_txt: str) -> str:
                cleaned = re.sub(
                    r"(?:,\s*(?:and\s+|with\s+)?|\s+(?:and|with)\s+)"
                    r"(?:a\s+pair\s+of\s+|her\s+|his\s+|their\s+)?"
                    r"(?:(?!and\b|with\b|over\b|under\b|wearing\b|scrubs?\b|shirts?\b|tees?\b|trousers\b|slacks\b|pants\b|coats?\b|blazers?\b|jackets?\b|cardigans?\b|sweaters?\b|turtlenecks?\b|skirts?\b|dresses\b)[\w-]+\s+){0,5}"
                    r"(?:sneakers|clogs|loafers|oxfords|boots|pumps|heels|slippers|sandals|shoes|footwear|grip\s+socks|socks)\b",
                    "",
                    desc_txt,
                    flags=re.I,
                )
                return re.sub(r"\s{2,}", " ", cleaned).replace(" ,", ",").replace(",.", ".").replace("..", ".").strip(" ,")

            hide_footwear_kf = (
                cinema_staging_v2_kf
                and str((raw_shot_blk or {}).get("tier") or "") != "wide"
                and not v3_face_free_detail_kf
            )

            char_look = primary_char.get("look_verbatim", "")
            if wardrobe:
                w_eff = wardrobe
                if is_threshold_role and "stethoscope" in char_look.lower() and "stethoscope" not in w_eff.lower():
                    w_eff = f"{w_eff.rstrip('.')}, black stethoscope draped at coat collar"
                char_look = f"{char_look.rstrip('.')}. {ScreenplayCompiler.wardrobe_sentence(w_eff)}"
            if is_exit_role:
                char_look = _strip_front_chest_badges_for_rear(char_look)
            if hide_footwear_kf:
                char_look = _strip_hidden_footwear(char_look)

            scene_context = f"Scene context: {shot.get('action_summary', '')}"
            # causal_state_v1: the still is the frame before the action (state_in), never the action's result
            causal_context = shot.get("kf_context") if causal_on and "kf_context" in shot else None
            if causal_context is not None:
                causal_context = (
                    still_scope.context(causal_context, bible, shot)
                    if scope_this_still
                    else still_scope.strip_absent_cast_garments(causal_context, bible, shot)
                )
            if causal_context is not None:
                scene_context = causal_context
                # an opening state that names the prop replaces its starting state; the insert must still name it
                insert_context = " ".join(x for x in (causal_context, (
                    f"Opening state: {shot.get('opening_state')}." if shot.get("opening_state") else "")) if x)
            if state_insert:
                subject_desc = f"Macro detail of {stage['prop_description']}. Keep all people, hands and faces out of frame."
                scene_context = f"Show the established state: {stage['state']}."
            elif rest_insert:   # WP-O (H21): a director insert at rest shows the prop alone, no hand, no sleeve
                subject_desc = "Table-level macro of only the prop. No hands, no people, no faces in frame."
                scene_context = (
                    f"{(shot.get('prop_continuity', '') if causal_context is None else insert_context) or scene_context} "
                    "The prop is fully visible and untouched; no hand touches it."
                )
            elif is_prop_insert:
                hand_reference_note = (
                    "Use Image 1 only to match the hand's skin tone and the sleeve. "
                    if hand_appearance_ref else ""
                )
                subject_desc = (
                    "Table-level macro of only the prop, a single hand and its sleeve. All faces stay out of frame. "
                    f"{hand_reference_note}"
                    f"Match only the hand's skin tone and the sleeve from this cast description: {char_look} "
                )
                if source_action:
                    scene_context = (
                        f"{shot.get('prop_continuity', '')} Opening state: {stage['before_state']}. "
                        "Show the instant before the scripted action starts."
                    )
                else:
                    scene_context = (
                        f"{shot.get('prop_continuity', '') if causal_context is None else insert_context} "
                        "Opening frame, before any contact. The prop lies flat and fully visible on the tabletop. "
                        "The fingertips hover at least 5 cm above it. Show a clear, unbroken air gap between "
                        "every fingertip and the prop, visible from the side. The hand touches neither the prop nor the table."
                    )
            elif authored_insert:
                opening = shot.get("opening_state")
                if not opening and cinema_staging_v2_kf:
                    opening = shot.get("action_summary")
                opening_s = f" Opening state: {str(opening).rstrip('.')}." if opening else ""
                if insert_hand:
                    hand_reference_note = (
                        "Use Image 1 only to match the hand's skin tone and the sleeve. " if hand_appearance_ref else "")
                    subject_desc = (
                        "Extreme close-up insert: the subject fills the frame, no wide view of the set. Only the object, "
                        "a single hand and its sleeve are in frame; all faces, heads and eyes stay out of frame. "
                        f"{hand_reference_note}Match only the hand's skin tone and the sleeve from this cast description: "
                        f"{char_look}{opening_s}"
                    )
                else:
                    subject_desc = (
                        "Extreme close-up insert: the subject fills the whole frame, no wide view of the set. Only the "
                        "object and the surface it rests on are in frame: no people, no figures, no hands, no faces, no "
                        f"heads, no eyes and no gaze.{opening_s}"
                    )
                    if cinema_staging_v2_kf:
                        scene_context = (
                            "Macro tabletop prop isolation: show ONLY the stationary object resting flat on the counter "
                            "or tabletop surface filling the frame; strictly zero people, hands, bodies, chairs, or wider room view."
                        )
            elif ots_shd_cid and primary_cid and ots_shd_cid != primary_cid:
                shd_info = char_map.get(ots_shd_cid, {})
                shd_w = ScreenplayCompiler._resolve_chapter_wardrobe(shd_info, chapter_id, shot.get("beat_id")) or ""
                if ((bible.get("world_rules") or {}).get("cinema_staging_v2")) is True:
                    from muse_studio.core import cinema_staging_v2 as _cs2_ots

                    shd_desc = _cs2_ots.extract_ots_back_signature(shd_info, shd_w)
                else:
                    shd_desc = ScreenplayCompiler.wardrobe_sentence(shd_w) if shd_w else "matching current scene coat/shirt fabric"
                scr_pos = (raw_shot_blk.get("screen_positions") or {}) if raw_shot_blk else {}
                tgt_side = str(scr_pos.get(primary_cid) or "screen-left")
                if ((bible.get("world_rules") or {}).get("cinema_staging_v2")) is True:
                    shd_side = "screen-right" if tgt_side == "screen-left" else "screen-left"
                else:
                    shd_side = str(scr_pos.get(ots_shd_cid) or ("screen-right" if tgt_side == "screen-left" else "screen-left"))
                back_view = cls._find_view_file(shd_info, "back_ots", anchors_dir, view_gate_on)
                if back_view is not None and back_view not in refs and len(refs) < 3:
                    refs.append(back_view)
                opening = shot.get("opening_state")
                postures_ots = (raw_shot_blk.get("postures") or {}) if raw_shot_blk else {}
                b_slots_ots = (raw_shot_blk.get("barrier_slots") or {}) if raw_shot_blk else {}
                raw_tgt_post = str(postures_ots.get(primary_cid) or "").strip()
                if raw_tgt_post == "seated":
                    slot_t_info = b_slots_ots.get(primary_cid) if isinstance(b_slots_ots, dict) else None
                    slot_t_lm = str((slot_t_info or {}).get("landmark_phrase") or "").strip() if isinstance(slot_t_info, dict) else ""
                    if slot_t_lm:
                        tgt_post_ots = f", strictly {slot_t_lm} (never standing)"
                    else:
                        tgt_post_ots = ", strictly seated upright in the chair/armchair (never standing)"
                elif raw_tgt_post:
                    tgt_post_ots = f", {raw_tgt_post} posture"
                else:
                    tgt_post_ots = ""
                tgt_side_key = tgt_side.replace("screen-", "").strip()
                shd_side_key = shd_side.replace("screen-", "").strip()
                if ots_view_kf:
                    t_zl = str(ots_view_kf.get("target_world_zone_lock") or "").strip()
                    s_zl = str(ots_view_kf.get("shoulder_world_zone_lock") or "").strip()
                    tgt_zone_ots = f", {t_zl}" if t_zl else ""
                    shd_zone_ots = f"; spatial zone: {s_zl}" if s_zl else ""
                    cam_ots_lead = (
                        f"{ots_view_kf['camera_clause']}; {ots_view_kf['z1_barrier_clause']}. "
                        if ots_view_kf.get("camera_clause")
                        else ""
                    )
                else:
                    tgt_zone_ots = f", {z_locks_kf[tgt_side_key]}" if z_locks_kf.get(tgt_side_key) else ""
                    shd_zone_ots = f"; spatial zone: {z_locks_kf[shd_side_key]}" if z_locks_kf.get(shd_side_key) else ""
                    cam_ots_lead = ""
                subject_desc = (
                    f"Over-the-shoulder cinema composition: {cam_ots_lead}Sharp midground focus on {tgt_side} (`Z2`) showing ONLY one visible face "
                    f"matching the primary reference portrait: {char_look} ({gaze}{tgt_post_ots}{tgt_zone_ots}, mouth naturally closed). "
                    f"Extreme foreground {shd_side} (`Z0`): soft-focus upper back of head and shoulder ONLY at frame edge, seen strictly from behind "
                    f"with face, lips, hands, lower body, and footwear completely outside the frame ({shd_desc}{shd_zone_ots})."
                    + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                )
            elif blk is not None and blk.get("same_bank_cluster") is True and len(chars_for_still) >= 2:
                def _bank_look(cid_b: str) -> str:
                    c_b = char_map.get(cid_b, {})
                    if cid_b == primary_cid and wardrobe:
                        out_lk = char_look
                    else:
                        lk_b = str(c_b.get("look_verbatim") or "")
                        w_b = ScreenplayCompiler._resolve_chapter_wardrobe(c_b, chapter_id, shot.get("beat_id")) or ""
                        out_lk = f"{lk_b.rstrip('.')}. {ScreenplayCompiler.wardrobe_sentence(w_b)}" if w_b else lk_b
                    if is_exit_role:
                        out_lk = _strip_front_chest_badges_for_rear(out_lk)
                    if hide_footwear_kf:
                        out_lk = _strip_hidden_footwear(out_lk)
                    return out_lk

                b_side = str(blk.get("bank_side") or "left")
                opp_gaze = "looking screen-right" if b_side == "left" else "looking screen-left"
                postures_sb = (raw_shot_blk.get("postures") or {}) if raw_shot_blk else {}
                m_bank_ord = (
                    (scene_master_info.get(_seq_kf._shot_scene_key(shot)) or {}).get("banks", {}).get(b_side) or []
                )
                pair_ord = sorted(
                    chars_for_still[:2],
                    key=lambda c: (m_bank_ord.index(c) if c in m_bank_ord else (0 if postures_sb.get(c) != "seated" else 1)),
                )
                c_a, c_b = pair_ord[0], pair_ord[1]
                b_slots_sb = (raw_shot_blk.get("barrier_slots") or {}) if raw_shot_blk else {}
                armchair_claimed_kf = False

                def _bank_posture_desc(cid_p: str) -> str:
                    nonlocal armchair_claimed_kf
                    post_p = str(postures_sb.get(cid_p) or "standing")
                    if post_p != "seated":
                        return f"{post_p} beside on mark"
                    s_info = b_slots_sb.get(cid_p) if isinstance(b_slots_sb, dict) else None
                    if isinstance(s_info, dict):
                        s_rel = str(s_info.get("barrier_relation") or "")
                        s_lm = str(s_info.get("landmark_phrase") or "").strip()
                        uses_armchair = (s_rel == "seated_armchair") or ("armchair" in s_lm.lower() and "never sharing" not in s_lm.lower())
                        if s_lm and (not uses_armchair or not armchair_claimed_kf):
                            if uses_armchair:
                                armchair_claimed_kf = True
                            return f"strictly {s_lm} (never standing)"
                    if not armchair_claimed_kf:
                        armchair_claimed_kf = True
                        return "strictly seated upright in the padded armchair (never standing)"
                    return "strictly seated upright on a straight visitor chair beside on mark (never standing, never in a second armchair)"

                p_a = _bank_posture_desc(c_a)
                p_b = _bank_posture_desc(c_b)
                opening = shot.get("opening_state")
                if str(shot.get("continuity_role") or "") == "character_exit":
                    corr_phr_2 = (
                        "walking outward side-by-side away down the wood-trimmed hospital wing corridor (strictly NO stainless-steel elevators and NO industrial metal bars)"
                        if open_plan_corr
                        else "stepping outward side-by-side away from the wooden doorway down the wood-trimmed interior hallway corridor (strictly NO stainless-steel elevators)"
                    )
                    subject_desc = (
                        f"Corridor departure two-shot (ONLY these exact two characters in frame — strictly NO foreground shoulder, "
                        f"NO third person, NO room chairs/beds, NO exterior rainy windows, and clean smooth garment backs with zero lanyards, straps, or ID badges on their backs): "
                        f"both seen in three-quarter rear-side departure profile {corr_phr_2} toward screen-{b_side} "
                        f"(turned away from the room behind them, looking screen-{b_side} down the corridor): "
                        f"Figure 1: {_bank_look(c_a)} ({p_a}). "
                        f"Figure 2: {_bank_look(c_b)} ({p_b})."
                        + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                    )
                elif str(shot.get("continuity_role") or "") == "character_cross":
                    door_sd = str((raw_shot_blk or {}).get("door_side") or ("left" if b_side == "right" else "right"))
                    end_side_of_ally = str((raw_shot_blk or {}).get("cross_end_side_of_ally") or "").strip().lower()
                    walker_cid = primary_cid if primary_cid in chars_for_still else c_a
                    ally_cid = c_b if walker_cid == c_a else c_a
                    p_ally = (
                        "strictly seated upright in the padded armchair (never standing)"
                        if postures_sb.get(ally_cid) == "seated"
                        else f"{postures_sb.get(ally_cid, 'standing')} on mark"
                    )
                    bank_zone_note = f" ({z_locks_kf[b_side]})" if z_locks_kf.get(b_side) else ""
                    if end_side_of_ally == "screen-right" and door_sd == "left":
                        subject_desc = (
                            f"Room-floor approach two-person cinema composition{bank_zone_note} — START OF WALK across open floor "
                            f"preserving Bank-Right end-mark geometry: "
                            f"Far screen-left background edge (leftmost 8%-22% of frame, stepping across open polished hospital floor behind/past the chair toward the empty right side of frame): "
                            f"{_bank_look(walker_cid)} caught in active mid-stride walking profile heading toward screen-right "
                            f"(NOT yet halted on screen-right, mouth closed). "
                            f"Center-left of frame (30%-54% of frame, leaving wide open empty standing floor space across rightmost 64%-92% on their screen-right): "
                            f"{_bank_look(ally_cid)} ({p_ally}, looking screen-left toward the approaching figure, mouth closed)."
                            + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                        )
                    elif end_side_of_ally == "screen-left" and door_sd == "right":
                        subject_desc = (
                            f"Room-floor approach two-person cinema composition{bank_zone_note} — START OF WALK across open floor "
                            f"preserving Bank-Left end-mark geometry: "
                            f"Far screen-right background edge (rightmost 78%-92% of frame, stepping across open floor toward the empty left side of frame): "
                            f"{_bank_look(walker_cid)} caught in active mid-stride walking profile heading toward screen-left (mouth closed). "
                            f"Center-right of frame (46%-70% of frame, leaving wide open empty standing floor space across leftmost 8%-36% on their screen-left): "
                            f"{_bank_look(ally_cid)} ({p_ally}, looking screen-right toward the approaching figure, mouth closed)."
                            + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                        )
                    else:
                        subject_desc = (
                            f"Room-floor approach two-person cinema composition{bank_zone_note} — START OF WALK across open floor: "
                            f"Far screen-{door_sd} floor edge (leftmost 10%-24% of frame, well separated by ~2 meters of open polished hospital floor "
                            f"from the chair and rolling tray): {_bank_look(walker_cid)} caught in active mid-stride walking profile facing screen-{b_side} "
                            f"(one leg stepping forward across the open floor toward screen-{b_side}, NOT yet standing beside the chair or behind the tray, mouth closed). "
                            f"Far screen-{b_side} (rightmost 68%-88% of frame): {_bank_look(ally_cid)} ({p_ally}, looking screen-{door_sd} toward the approaching figure, mouth closed)."
                            + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                        )
                elif str(shot.get("continuity_role") or "") == "intra_bank_dialogue":
                    bank_zone_note = f" ({z_locks_kf[b_side]})" if z_locks_kf.get(b_side) else ""
                    subject_desc = (
                        f"Intra-bank two-person ally exchange on the screen-{b_side} half of the room{bank_zone_note} — two co-bank allies "
                        f"standing/seated side-by-side on their established marks BOTH turning their heads in 3/4 profile to look directly "
                        f"AT EACH OTHER in mutual eye contact (strictly facing each other, NOT staring forward or off-screen; mouths closed): "
                        f"Left figure (screen-left of pair): {_bank_look(c_a)} ({p_a}, head turned right looking directly at right partner). "
                        f"Right figure (screen-right of pair): {_bank_look(c_b)} ({p_b}, head turned left looking directly back at left partner)."
                        + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                    )
                else:
                    bank_zone_note = f" ({z_locks_kf[b_side]})" if z_locks_kf.get(b_side) else ""
                    subject_desc = (
                        f"Same-bank two-person cinema composition on the screen-{b_side} half of the room{bank_zone_note} — two allies "
                        f"positioned side-by-side preserving the EXACT left-to-right person order of the attached setup reference, "
                        f"BOTH {opp_gaze} across the room toward their off-screen interlocutor (do NOT face each other, do NOT swap left/right positions; mouth naturally closed): "
                        f"Left figure (strictly on the LEFT side of the pair): {_bank_look(c_a)} ({opp_gaze}, {p_a}). "
                        f"Right figure (strictly on the RIGHT side of the pair): {_bank_look(c_b)} ({opp_gaze}, {p_b})."
                        + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                    )
            elif blk is not None and (
                (blk.get("tier") == "wide" and len(blk.get("in_frame") or []) >= 2)
                or ScreenplayCompiler.inframe_group_keyframe(blk, primary_cid, bool(shot.get("is_multi_person")), chars_present)
            ):
                subject_desc = cls._group_subject(blk, char_map, primary_cid, char_look, chapter_id, shot,
                                                  still_cap, loc_info=loc_info)
            elif shot.get("is_multi_person") and len(chars_present) >= 2:
                def _look_with_wardrobe(cid: str, c: Dict[str, Any]) -> str:
                    # Each character keeps its own chapter wardrobe, not only the primary one (barefoot, towel...).
                    if cid == primary_cid and wardrobe:
                        return char_look
                    look = c.get("look_verbatim", "")
                    w = ScreenplayCompiler._resolve_chapter_wardrobe(c, chapter_id, shot.get("beat_id")) or ""
                    out_w = f"{look.rstrip('.')}. {ScreenplayCompiler.wardrobe_sentence(w)}" if w else look
                    return _strip_hidden_footwear(out_w) if hide_footwear_kf else out_w

                if blk_pair_sides is not None:
                    left_id, right_id = blk_pair_sides
                    left, right = char_map.get(left_id, {}), char_map.get(right_id, {})
                    left_gaze, right_gaze = "looking screen-right", "looking screen-left"
                else:
                    # Each one stands on the side its axis_gaze implies (eyes point screen-left -> stands screen-right),
                    # so the pair faces each other whatever the order of characters_present (L58).
                    pair = [(cid, char_map.get(cid, {})) for cid in chars_present[:MAX_STILL_CHARACTERS]]
                    (left_id, left), (right_id, right) = (
                        pair if pair_placement(pair[0][1], pair[1][1])[0] is pair[0][1] else pair[::-1]
                    )
                    left_gaze = left.get("axis_gaze", "looking screen-right")
                    right_gaze = right.get("axis_gaze", "looking screen-left")
                left_look = _look_with_wardrobe(left_id, left)
                right_look = _look_with_wardrobe(right_id, right)
                postures_two = (raw_shot_blk.get("postures") or {}) if raw_shot_blk else {}
                l_post_s = f", {postures_two[left_id]} posture" if postures_two.get(left_id) else ""
                r_post_s = f", {postures_two[right_id]} posture" if postures_two.get(right_id) else ""
                subject_desc = (
                    f"Two characters in frame facing each other across the space: "
                    f"Screen-left: {left_look} ({left_gaze}{l_post_s}). "
                    f"Screen-right: {right_look} ({right_gaze}{r_post_s})."
                )
                # The video prompt holds the authored opening state, so the first frame must show it too.
                opening = shot.get("opening_state")
                if opening:
                    subject_desc += f" Opening state: {opening.rstrip('.')}."
            elif v3_arr_tilt_kf:
                opening = shot.get("opening_state")
                at_wardrobe = wardrobe or str(primary_char.get("look_verbatim") or "")
                at_lower = ScreenplayCompiler.strip_face_traits(at_wardrobe) if at_wardrobe else "established lower trousers and footwear"
                at_dir_kf = str((rc_kf or {}).get("direction") or "left").strip().lower()
                door_edge_side = "screen-right" if at_dir_kf == "left" else "screen-left"
                subject_desc = (
                    f"Three-quarter rear-side exterior doorway low-angle opening frame (0.25m camera height, 50mm level pitch, "
                    f"roll 0 degrees): frame ONLY the arriving subject's shoes, ankles, and lower trouser/scrub hems planted "
                    f"at a calm stop immediately outside the oak wooden room door panel visible along {door_edge_side} — "
                    f"strictly NO face, NO head, NO upper chest, NO eyes, NO dangling lanyards or ID badges. "
                    f"Match exact footwear and lower hem continuity: {at_lower}."
                    + (f" Opening state: {str(opening).rstrip('.')}." if opening else "")
                )
                scene_context = (
                    "Arrival tilt-up start frame lock: 3/4 rear-side alignment with clear vertical wooden door panel ahead "
                    "for upward vertical tilt to waist-level hand push, grounded floor contact, strictly zero face visibility."
                )
            elif v3_fw_kf:
                opening = shot.get("opening_state")
                fw_wardrobe = wardrobe or str(primary_char.get("look_verbatim") or "")
                fw_lower = ScreenplayCompiler.strip_face_traits(fw_wardrobe) if fw_wardrobe else "established lower trousers and footwear"
                subject_desc = (
                    f"Low floor-level footwear detail (0.20m camera height, 50mm level pitch, roll 0 degrees): "
                    f"frame ONLY shoes, ankles, and lower trouser/coat hem over the floor surface — strictly NO face, "
                    f"NO head, NO upper torso, NO eyes, NO hands. Match exact footwear and lower hem continuity: {fw_lower}."
                    + (f" Opening state: {str(opening).rstrip('.')}." if opening else "")
                )
                scene_context = "Footwear detail lock: static camera, grounded floor contact, one clear weight-bearing stance/step, zero face visibility."
            elif empty_scene:
                # Nobody is present in this beat: draw the setting alone.
                opening = shot.get("opening_state")
                if v3_env_kf and rc_kf:
                    env_set_note = str(rc_kf.get("setting_clause") or "").strip()
                    if v3_env_slider_kf:
                        subject_desc = (
                            "Unoccupied architectural two-layer parallax opening frame for a slow horizontal slider: "
                            "place a clean vertical foreground architectural edge (doorframe jamb or window casing) along one outer margin "
                            "with clear receding room/window depth behind; strictly ZERO people, ZERO silhouettes, ZERO distant figures, "
                            "and ZERO reflections of people in glass or mirrors."
                            + (f" {env_set_note}" if env_set_note else "")
                            + (f" Opening state: {str(opening).rstrip('.')}." if opening else "")
                        )
                        scene_context = "Architectural parallax lock: crisp foreground edge separation, steady practical lighting matching scene time of day, fixed furniture, strictly unoccupied space."
                    else:
                        subject_desc = (
                            "Static atmospheric architectural cutaway: strictly empty frame with ZERO people, ZERO silhouettes, "
                            "ZERO distant figures, and ZERO reflections of people in glass or mirrors."
                            + (f" {env_set_note}" if env_set_note else "")
                            + (f" Opening state: {str(opening).rstrip('.')}." if opening else "")
                        )
                        scene_context = "Environmental stillness: steady practical lighting matching scene time of day, fixed furniture, zero unattended motion."
                else:
                    subject_desc = "An empty scene: no people, no figures and no silhouettes anywhere in frame." + (
                        f" Opening state: {opening.rstrip('.')}." if opening else ""
                    )
            else:
                # The authored opening state of the beat wins over the generic neutral pose.
                opening = shot.get("opening_state")
                postures_one = (raw_shot_blk.get("postures") or {}) if raw_shot_blk else {}
                one_post_s = f" ({postures_one[primary_cid]} posture)" if (primary_cid and postures_one.get(primary_cid)) else ""
                if is_exit_role:
                    ex_side_1 = str((raw_shot_blk or {}).get("bank_side") or "right")
                    corr_phr_1 = (
                        "walking outward down the warm maple-trimmed hospital wing corridor (strictly NO stainless-steel elevators and NO metal bar counters)"
                        if open_plan_corr
                        else "stepping outward through the open wooden doorway and walking away down the wood-trimmed interior hallway corridor (strictly NO stainless-steel elevators)"
                    )
                    subject_desc = (
                        f"Corridor departure single (ONLY this single character in frame — strictly NO foreground shoulder, "
                        f"NO OTS partner, NO other people or silhouettes anywhere in frame, NO exterior rainy windows, and clean smooth garment back with zero "
                        f"lanyards, straps, or ID badges on the back): {char_look}. "
                        f"Pose & direction: seen waist-up in three-quarter rear-side departure profile (looking screen-{ex_side_1}) "
                        f"{corr_phr_1}."
                        + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                    )
                elif str(shot.get("continuity_role") or "") == "character_entrance":
                    ent_corr_phr = (
                        "at the windowless cream interior corridor threshold"
                        if open_plan_corr
                        else "inside the open wood-trimmed doorway threshold with a windowless cream interior hallway corridor wall directly behind"
                    )
                    subject_desc = (
                        f"Doorway threshold arrival single (ONLY this single character in frame — strictly NO interior room armchairs, "
                        f"beds, exterior rainy windows, or other people in frame): {char_look}. "
                        f"Pose & gaze: framed waist-up {ent_corr_phr}, {gaze}{one_post_s}."
                        + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                    )
                elif is_tight_closeup_role:
                    from muse_studio.core import production_design as _pd_cu

                    asym_cu = _pd_cu.infer_wearer_asymmetry_lock(primary_char) if cinema_staging_v2_kf else ""
                    asym_cu_s = f" {asym_cu.capitalize()}." if asym_cu else ""
                    raw_cu_post = str(postures_one.get(primary_cid or "") or "standing").strip().lower()
                    cu_post_lock = (
                        "seated upright in the armchair"
                        if raw_cu_post == "seated"
                        else "standing upright on both feet (strictly upright standing shoulders and collar; NO seated posture, NO chair back, and NO table or desk surface under elbows)"
                    )
                    subject_desc = (
                        f"Tight 85mm f/1.8 cinema close-up portrait (ONLY this single character's face and upper collar in frame — "
                        f"head and upper collar fill 68% of vertical frame height against an out-of-focus matte indoor room wall; "
                        f"strictly NO horizontal table/desk surface, NO chair back, NO circular outdoor street-light bokeh orbs, NO surrounding beds, armchairs, counters, windows, or other people visible): "
                        f"{char_look}. Pose, posture & gaze: {cu_post_lock}, {gaze}, eyes open, mouth naturally closed.{asym_cu_s}"
                        + (f" Opening state: {opening.rstrip('.')}." if opening else "")
                    )
                else:
                    from muse_studio.core import production_design as _pd_single

                    asym_1 = _pd_single.infer_wearer_asymmetry_lock(primary_char) if cinema_staging_v2_kf else ""
                    asym_1_s = f" {asym_1.capitalize()}." if asym_1 else ""
                    raw_1_post = str(postures_one.get(primary_cid or "") or "").strip().lower()
                    if raw_1_post and raw_1_post != "seated":
                        one_post_s = f" (standing upright on both feet — strictly NO seated chair or table under elbows)"
                    pose = f"{gaze}{one_post_s}. Opening state: {opening.rstrip('.')}." if opening else (
                        f"{gaze}{one_post_s}, eyes open, mouth closed, natural expressive composure."
                    )
                    c_side_1 = str(
                        (((raw_shot_blk or {}).get("marks") or {}).get(primary_cid or "") or {}).get("side")
                        or (raw_shot_blk or {}).get("bank_side")
                        or ""
                    ).lower()
                    zone_1_note = f" Spatial mark lock: {z_locks_kf[c_side_1]}." if z_locks_kf.get(c_side_1) else ""
                    if str(shot.get("continuity_role") or "") == "scene_aftermath_wide":
                        zone_1_note += " All other areas of the room stand completely empty and unoccupied."
                    subject_desc = (
                        f"{'Main character' if edge_side else 'Single character'} matching the reference image exactly: "
                        f"{char_look}. Pose & gaze: {pose}{zone_1_note}{asym_1_s}"
                    )
                    if edge_side and blk.get("edge_clause"):   # presence_edge_v1: the neighbour stays partly in frame
                        subject_desc += f" {blk['edge_clause']}"

            kf_cinema_notes: List[str] = []
            if shot.get("lens_mm"):
                kf_cinema_notes.append(f"Shot on {shot['lens_mm']}mm cinema lens.")
            if shot.get("camera_angle"):
                kf_cinema_notes.append(f"Camera angle: {shot['camera_angle']}.")
            if shot.get("foreground_element"):
                kf_cinema_notes.append(f"Foreground depth: {shot['foreground_element']}.")
            if str(shot.get("look_room_grammar") or "").strip() == "short_sided_tension":
                kf_cinema_notes.append(
                    "Short-sided tension composition: position subject near the looked-at frame edge with wide negative shadow space behind, angling torso and shoulders 3/4 toward the looked-at edge in natural alignment with head gaze (never square frontal shoulders with a twisted neck)."
                )
            loc_obj = (loc_map.get(loc_id) or {}) if loc_id else {}
            from muse_studio.core.cinematic_camera_v2 import is_exterior_setting

            is_ext_kf = is_exterior_setting(
                loc_id or "",
                loc_name=f"{shot.get('location_name') or ''} {loc_obj.get('name') or ''}".strip(),
                loc_desc=" ".join(
                    str(loc_obj.get(k) or "") for k in ("description", "look_verbatim", "visual_dna")
                ).strip(),
                env_type=f"{loc_obj.get('environment_type') or ''} {loc_obj.get('setting_type') or ''}".strip(),
            )
            if cinema_v2_on and raw_shot_blk is not None and isinstance(raw_shot_blk.get("enter_side"), dict) and raw_shot_blk["enter_side"]:
                if is_ext_kf:
                    ent_clauses = [
                        f"{(char_map.get(str(ecid)) or {}).get('name') or str(ecid)} positioned at the screen-{eside} frame edge stepping forward across open exterior depth ahead (no indoor doorway or wooden doorjamb)"
                        for ecid, eside in raw_shot_blk["enter_side"].items()
                        if str(ecid) in chars_for_still
                    ]
                    if ent_clauses:
                        kf_cinema_notes.append("Exterior approach T0 staging: " + "; ".join(ent_clauses) + ".")
                else:
                    ent_clauses = [
                        f"{(char_map.get(str(ecid)) or {}).get('name') or str(ecid)} positioned at the screen-{eside} entry threshold stepping inward with open room depth ahead"
                        for ecid, eside in raw_shot_blk["enter_side"].items()
                        if str(ecid) in chars_for_still
                    ]
                    if ent_clauses:
                        kf_cinema_notes.append("Threshold entrance T0 staging: " + "; ".join(ent_clauses) + ".")
            s_light_mood = str(shot.get("lighting_mood") or "").strip()
            s_light_dir = str(shot.get("lighting_directive") or "").strip()
            if state_insert or is_prop_insert or empty_scene or authored_insert:
                s_light_dir = ""
            combined_light = (
                f"{s_light_mood.rstrip('.')}; {s_light_dir.rstrip('.')}"
                if (s_light_mood and s_light_dir and s_light_dir.lower() not in s_light_mood.lower())
                else (s_light_mood or s_light_dir)
            )
            if combined_light:
                kf_cinema_notes.append(f"Lighting: {combined_light.rstrip('.')}.")
                if (
                    _DIM_LIGHT_RE.search(combined_light)
                    and not state_insert
                    and not is_prop_insert
                    and not empty_scene
                    and not authored_insert
                    and not v3_face_free_detail_kf
                    and not v3_env_kf
                ):
                    # L68d: night/dim keyframes came out under-exposed (master mean Y 67); keep faces readable
                    kf_cinema_notes.append("Readable exposure on faces, motivated key light.")
            elif shot.get("is_flashback"):
                kf_cinema_notes.append("Lighting: warm nostalgic golden-hour flashback tones.")
            if cinema_staging_v2_kf and loc_obj:
                from muse_studio.core import cinema_staging_v2 as _cs2_kf_tod
                from muse_studio.core import production_design as _pd_kf_tod

                _resolved_kf_tod = _cs2_kf_tod.resolve_shot_time_of_day(shot, manifest)
                loc_desc = _pd_kf_tod.adapt_prose_to_time_of_day(loc_desc, _resolved_kf_tod)
                set_str = _pd_kf_tod.adapt_prose_to_time_of_day(set_str, _resolved_kf_tod)
                if authored_insert or is_tight_closeup_role:
                    kf_tod_lock = ""
                elif (is_threshold_role or v3_arr_tilt_kf) and not is_ext_kf:
                    kf_tod_lock = _pd_kf_tod.adapt_prose_to_time_of_day(
                        "Indoor night corridor lighting lock: warm low-key recessed ceiling fixtures and hallway sconces "
                        "on solid windowless cream interior walls (strictly zero exterior windows, zero outdoor pine trees, and zero daylight).",
                        _resolved_kf_tod,
                    )
                    if _resolved_kf_tod in ("DAWN", "EARLY_MORNING", "SUNRISE", "DAY", "DAYTIME", "MORNING", "AFTERNOON", "NOON"):
                        kf_tod_lock = (
                            "Indoor hospital corridor lighting lock: clean recessed ceiling fixtures on solid windowless "
                            "cream interior corridor walls (strictly zero exterior windows and zero outdoor trees)."
                        )
                else:
                    kf_tod_lock = _cs2_kf_tod.infer_shot_time_of_day_lock(shot, loc_obj, bible, manifest)
                if kf_tod_lock:
                    kf_cinema_notes.append(kf_tod_lock)
                if any(r.name.endswith("__master_plate.png") for r in refs):
                    _win_light_phrase = (
                        "natural time-of-day window lighting"
                        if _resolved_kf_tod in ("DAWN", "EARLY_MORNING", "SUNRISE", "DAY", "DAYTIME", "MORNING", "AFTERNOON", "NOON")
                        else "dark nighttime window lighting"
                    )
                    kf_cinema_notes.append(
                        f"Set continuity lock: match the exact room architecture, wall/counter materials, furniture style, "
                        f"and {_win_light_phrase} of the attached master location plate reference."
                    )
                elif any("__master_anchor_" in r.name for r in refs):
                    kf_cinema_notes.append(
                        "Master-shot spatial & wardrobe lock: match the exact room architecture, counter/furniture side, "
                        "floor coordinates, and exact garment state (coat open vs buttoned, skirt vs trousers) visible in "
                        "the attached half-scene crop from this scene's establishing master shot; keep opposite-bank furniture "
                        "completely outside the camera frame."
                    )
                elif any("__side_left_" in r.name or "__side_right_" in r.name for r in refs):
                    kf_cinema_notes.append(
                        "Bank-zone spatial lock: match the wall/counter materials and lighting of the attached half-room "
                        "side plate; frame ONLY this side zone of the room and keep furniture or chairs belonging to the "
                        "opposite side of the room completely outside the camera frame."
                    )
                if str(shot.get("continuity_role") or "") in ("character_entrance", "character_exit") and not is_ext_kf:
                    if open_plan_corr:
                        kf_cinema_notes.append(
                            "Interior hospital wing corridor framing: frame a smooth matte-cream interior hospital corridor wall "
                            "with warm maple handrail trim under recessed ceiling fixtures (strictly NO stainless-steel elevators, "
                            "NO metal bar counters, NO wooden bedroom doorframes, and NO exterior rainy windows)."
                        )
                    else:
                        kf_cinema_notes.append(
                            "Threshold doorway framing: clearly show the open wood-trimmed interior doorway frame leading "
                            "to a windowless cream interior hallway corridor with strictly NO exterior rainy windows."
                        )
            if rc_kf and v3_high_diag_kf:
                if rc_kf.get("camera_clause"):
                    kf_cinema_notes.append(f"Elevated diagonal camera lock: {rc_kf['camera_clause']}.")
                if rc_kf.get("topology_lock"):
                    kf_cinema_notes.append(f"Elevated topology lock: {rc_kf['topology_lock']}")
            elif rc_kf and v3_auth_low_kf and rc_kf.get("camera_clause"):
                kf_cinema_notes.append(f"Restrained low authority camera lock: {rc_kf['camera_clause']}.")
            if shot.get("prop_state_carried"):  # D2: a prop already gone must not be drawn again
                kf_cinema_notes.append(f"Continuity: {str(shot['prop_state_carried']).rstrip('.')}; do not draw it.")
            if cinema_v2_on and not (state_insert or is_prop_insert or rest_insert or empty_scene or authored_insert or v3_face_free_detail_kf or v3_env_kf):
                f_low_v2 = (framing or "").lower()
                if "wide" in f_low_v2 and "medium" not in f_low_v2:
                    if is_ext_kf:
                        kf_cinema_notes.append(
                            "Wide spatial distance: pull the camera well back to reveal open outdoor terrain, full sky-to-ground environmental depth, "
                            "and characters at full-body scale (25-40% of frame height), never a medium or close-up crop."
                        )
                    else:
                        kf_cinema_notes.append(
                            "Wide spatial distance: pull the camera well back to reveal full room architecture, floor-to-ceiling depth, "
                            "and characters at full-body scale (25-40% of frame height), never a medium or close-up crop."
                        )
                elif any(k in f_low_v2 for k in ("two-shot", "two shot", "medium wide", "cowboy")):
                    if is_ext_kf:
                        kf_cinema_notes.append(
                            "Medium-wide spatial distance: frame characters from waist or knees up with generous surrounding outdoor environment "
                            "and exterior landmarks visible (figures <= 55% of frame height), never a tight head-and-shoulders crop."
                        )
                    elif is_threshold_role:
                        kf_cinema_notes.append(
                            "Threshold corridor framing: frame waist-up in the windowless interior corridor "
                            "with zero interior room chairs, beds, exterior rainy windows, or station counters visible."
                        )
                    else:
                        kf_cinema_notes.append(
                            "Medium-wide spatial distance: frame characters from waist or knees up with generous surrounding room geography "
                            "and furniture visible (figures <= 55% of frame height), never a tight head-and-shoulders crop."
                        )
                elif is_tight_closeup_role:
                    kf_cinema_notes.append(
                        "Tight 85mm close-up lens isolation: frame from upper collar to crown of head (head fills 70% of frame height) "
                        "with shallow f/1.8 depth of field blurring the indoor room wall behind; "
                        "strictly NO waist-up crop, NO background furniture, and NO circular outdoor street-light bokeh orbs."
                    )
                elif "close" not in f_low_v2:
                    kf_cinema_notes.append(
                        "Balanced 35mm-50mm waist-to-chest distance with clear environmental background depth and natural headroom, "
                        "never a tight face close-up."
                    )
                if not ots_shd_cid and not is_exit_role and not v3_high_diag_kf and "profile" not in f_low_v2 and ("wide" in f_low_v2 or "two-shot" in f_low_v2 or "two shot" in f_low_v2):
                    kf_cinema_notes.append(
                        "Open three-quarter facial clarity: angle visible characters in an open 3/4 turn toward the camera side "
                        "of the 180-degree axis with upright head posture, unobstructed faces, and clear key light across eyes and cheekbones."
                    )
            kf_cinema_str = " ".join(kf_cinema_notes)
            anatomy_note = "" if (state_insert or empty_scene or rest_insert or v3_face_free_detail_kf or v3_env_kf or (authored_insert and not insert_hand)) else "Five distinct fingers on visible hands, no extra fingers. "

            ref_label = ref_pack.label_sentence(packed) if pack_on else ""
            if authored_insert:   # the layout facts and the full set description describe the wide, not the detail
                set_str = ""
                if cinema_staging_v2_kf:
                    surf_ov = str(loc_info.get("insert_surface_override") or "").strip()
                    setting_clause = (
                        f"Setting: {surf_ov.rstrip('.')}."
                        if surf_ov
                        else (
                            f"Setting: Tight macro tabletop surface only under {s_light_mood or 'soft interior lighting'} "
                            "(close surface material and practical light only; strictly NO wide room architecture, NO racks, "
                            "NO cabinets, NO chairs, and NO windows in frame)."
                        )
                    )
                else:
                    setting_clause = f"Surface, material and light only, never the wider set: {loc_desc}."
            elif is_tight_closeup_role:
                set_str = ""
                cu_wall_ov = str(loc_info.get("interior_closeup_backdrop") or "").strip()
                setting_clause = (
                    f"Setting: {cu_wall_ov.rstrip('.')}."
                    if cu_wall_ov
                    else (
                        "Setting: Out-of-focus matte indoor room wall under soft practical interior lamp light "
                        "(strictly flat indoor wall blur; NO circular outdoor street-light bokeh orbs, NO city traffic lights, "
                        "NO hospital beds, NO armchairs, NO desks or counters, NO windows, and NO other people in frame)."
                    )
                )
            elif v3_arr_tilt_kf and not is_ext_kf:
                set_str = ""
                setting_clause = (
                    "Setting: Exterior matte-cream interior hallway corridor outside the closed wooden room door with "
                    "polished vinyl/tile floor, maple baseboard trim, and the lower oak wooden door panel and doorframe "
                    "under soft warm recessed hallway lighting (strictly NO interior bedroom/patient room furniture, "
                    "NO hospital bed, NO padded armchair, NO desks, and NO exterior windows in frame)."
                )
            elif is_threshold_role and not is_ext_kf:
                set_str = ""
                if open_plan_corr:
                    setting_clause = (
                        "Setting: Warm maple-trimmed interior hospital wing corridor with smooth matte-cream architectural walls, "
                        "wooden handrail trim, and warm recessed ceiling fixtures (strictly NO stainless-steel elevators, NO metal "
                        "bar counters, NO wooden bedroom doorframes, NO exterior rainy windows, NO beds, NO armchairs, and NO nursing counters in frame)."
                    )
                else:
                    setting_clause = (
                        "Setting: Open wood-trimmed interior doorway threshold and windowless cream interior hallway corridor wall "
                        "(warm low-key practical hallway sconces, strictly NO exterior rainy windows, NO outdoor pine trees, "
                        "NO hospital beds, NO padded armchairs, and NO desks or nursing counters in frame)."
                    )
            elif ots_view_kf.get("z3_backdrop"):
                z3_ov = str(ots_view_kf["z3_backdrop"]).strip()
                if seq_cont_on and blank_sign_on:
                    z3_ov = _seq_kf.scrub_named_set_signage(z3_ov)
                set_str = ""
                setting_clause = f"Setting: {z3_ov.rstrip('.')}."
            elif (
                cinema_staging_v2_kf
                and blk is not None
                and blk.get("plate") in ("side_left", "side_right")
                and isinstance(loc_info.get("bank_setting_overrides"), dict)
                and loc_info["bank_setting_overrides"].get(str(blk["plate"]).split("_", 1)[1])
            ):
                b_ov = str(loc_info["bank_setting_overrides"][str(blk["plate"]).split("_", 1)[1]]).strip()
                if seq_cont_on and blank_sign_on:
                    b_ov = _seq_kf.scrub_named_set_signage(b_ov)
                set_str = ""
                setting_clause = f"Setting: {b_ov.rstrip('.')}."
            else:
                setting_clause = f"Setting: {loc_desc}."
            if cinema_staging_v2_kf:
                from muse_studio.core import cinema_staging_v2 as _cs2_set_tod
                from muse_studio.core import production_design as _pd_set_tod

                setting_clause = _pd_set_tod.adapt_prose_to_time_of_day(
                    setting_clause, _cs2_set_tod.resolve_shot_time_of_day(shot, manifest)
                )
            # blank_sign_v1 (AP1 S501): a sign / screen / paper without a story text stays free of gibberish letters
            blank_sign = (
                (_kf_text.DRESSING_CLAUSE if cinema_staging_v2_kf else _kf_text.CLAUSE)
                if blank_sign_on and _kf_text.needs_clause(shot, loc_desc, set_str)
                else ""
            )
            sc_clause = ""
            if sc_locks is not None and not (
                cinema_staging_v2_kf and not (is_prop_insert or state_insert or authored_insert)
            ):   # one "Continuity lock" sentence; suppressed on cinema_staging_v2 character KFs so off-screen props never glue onto backs/laps
                sc_clause = _sc.still_clause(shot, bible, sc_locks.get(str(shot.get("shot_id"))), people=not (
                    state_insert or rest_insert or empty_scene or (authored_insert and not insert_hand)),
                    beats=sc_beats.get(str(shot.get("shot_id"))))
            if cinema_staging_v2_kf and not (is_prop_insert or state_insert or authored_insert or v3_env_kf or v3_face_free_detail_kf):
                scene_context = str(
                    shot.get("anchored_prop_context")
                    or "Posture & hands: natural grounded occupational poise with calm hands settled at rest."
                )
            no_lens_tail = "" if (v3_env_kf or v3_face_free_detail_kf) else ", nobody looks into the lens"
            prompt = (
                f"16:9 widescreen cinematic film still, {framing_p}, {visual_style}. {kf_cinema_str} {ref_label} "
                f"{setting_clause} {set_str} "
                f"{subject_desc} "
                f"{scene_context} {sc_clause} "
                f"{anatomy_note}Realistic lighting matching the environment. "
                f"Strictly NO text, NO subtitles, NO captions, NO watermarks, NO logos{no_lens_tail}. {blank_sign}"
            )
            prompt = re.sub(r"\s+", " ", prompt).strip()

            planned[kf_key] = KeyframeItem(
                kf_id=kf_key,
                prompt=prompt,
                reference_images=refs,
                aspect_ratio="16:9",
                output_format="png",
            )

        if pack_on:
            lacking = ref_pack.missing_pack(
                bible, manifest, anchors_dir, setups_dir, ok=cls._pack_ok, resolve=pack_resolve, match=pack_match)
            if lacking:
                plan_warnings.append({"code": REF_PACK_INCOMPLETE, "count": len(lacking), "missing": lacking[:40]})

        if existing_index:
            kf_index_path.write_text(json.dumps(existing_index, indent=2, ensure_ascii=False), encoding="utf-8")

        return list(planned.values())

    @staticmethod
    def build_contact_sheet(
        image_paths: List[Path],
        output_path: Path,
        cols: int = 4,
        thumb_size: Tuple[int, int] = (480, 270),
        max_side: Optional[int] = None,
    ) -> Optional[Path]:
        """Ghép lưới ảnh Contact Sheet kèm nhãn để Agent duyệt trực quan bằng `read_file`."""
        valid = [Path(p) for p in image_paths if Path(p).exists()]
        if not valid:
            return None

        rows = (len(valid) + cols - 1) // cols
        tw, th = thumb_size
        label_h = 34
        sheet = Image.new("RGB", (cols * tw, rows * (th + label_h)), (18, 22, 30))
        draw = ImageDraw.Draw(sheet)
        try:
            font = ImageFont.truetype("arial.ttf", 14)
        except Exception:
            font = ImageFont.load_default()

        for idx, img_p in enumerate(valid):
            r = idx // cols
            c = idx % cols
            x = c * tw
            y = r * (th + label_h)
            try:
                with Image.open(img_p) as im:
                    thumb = im.convert("RGB").resize((tw, th), Image.Resampling.LANCZOS)
                sheet.paste(thumb, (x, y))
            except Exception:
                draw.rectangle([x, y, x + tw, y + th], fill=(80, 20, 20))

            draw.rectangle([x, y + th, x + tw, y + th + label_h], fill=(28, 34, 48))
            label = img_p.stem[:52]
            draw.text((x + 8, y + th + 8), label, fill=(235, 240, 248), font=font)

        if max_side is not None and max_side > 0 and max(sheet.size) > max_side:
            sheet.thumbnail((int(max_side), int(max_side)), Image.Resampling.LANCZOS)

        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(output_path, quality=92, optimize=True)
        return output_path

    @staticmethod
    async def _dispatch_kf_batch_with_failover(
        client: HeadlessMuseClient,
        account_ids: List[str],
        start_offset: int,
        chunk: List[KeyframeItem],
        batch_id: str,
        out_dir: Path,
        simulate: bool,
    ) -> Dict[str, Any]:
        """Sắp xếp tài khoản theo hạn mức còn lại và tự failover sang acc kế nếu gặp lỗi/cạn quota."""
        def _rem_pct(aid: str) -> float:
            from .account_manager import AccountManager
            return AccountManager.get_effective_quota_pct(client.account_manager.get_account(aid))

        ordered = sorted(account_ids, key=_rem_pct, reverse=True)
        if ordered and start_offset:
            rot = start_offset % len(ordered)
            ordered = ordered[rot:] + ordered[:rot]

        last_err: Optional[Exception] = None
        for aid in ordered:
            try:
                return await client.generate_keyframes_batch(
                    account_id=aid,
                    keyframes=chunk,
                    batch_id=batch_id,
                    output_dir=out_dir,
                    simulate=simulate,
                )
            except BlockedException as e:
                # CAPTCHA / verification: stop all sending, never fail over. The caller records the halt.
                e.account_id, e.batch_id = aid, batch_id
                raise
            except (QuotaExceededException, SessionInvalidException, GenerationFailedException) as e:
                if getattr(e, "submitted", False):
                    raise  # reached Muse: never resend it on another account
                last_err = e
                continue
        if last_err is not None:
            raise last_err
        raise ValueError("Không còn tài khoản READY để sinh Keyframe")

    @classmethod
    async def generate_and_verify_keyframes(
        cls,
        project_dir: Path,
        account_ids: List[str],
        client: HeadlessMuseClient,
        simulate: bool = False,
        include_setups: bool = False,
        include_turnarounds: bool = False,
    ) -> Dict[str, Any]:
        """Sinh toàn bộ Character Anchors, Master Location Plates & Scene Keyframes còn thiếu theo batch <= 4."""
        project_dir = Path(project_dir)
        dirs = cls.ensure_asset_dirs(project_dir)
        bible_path = project_dir / "story_bible.json"
        bible = json.loads(bible_path.read_text(encoding="utf-8"))
        manifest_path = project_dir / "shots_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {"shots": []}
        require_current_staging(manifest)
        run_token = secrets.token_hex(3)  # unique batch ids per run (L38): a reused zip name matches an old result card

        if not account_ids:
            raise ValueError("Cần ít nhất 1 tài khoản READY để sinh Keyframe")

        report: Dict[str, Any] = {
            "anchors_generated": [],
            "turnarounds_generated": [],
            "setups_generated": [],
            "keyframes_generated": [],
            "rejected": [],
            "contact_sheets": [],
        }

        # 1. Sinh Anchor nhân vật còn thiếu
        missing_anchors = cls.plan_missing_character_anchors(bible, dirs["anchors"])
        if missing_anchors:
            for b_idx in range(0, len(missing_anchors), 4):
                chunk = missing_anchors[b_idx : b_idx + 4]
                batch_id = f"KF_ANCHOR_{(b_idx // 4) + 1:02d}_{run_token}"
                res = await cls._dispatch_kf_batch_with_failover(
                    client=client,
                    account_ids=account_ids,
                    start_offset=b_idx // 4,
                    chunk=chunk,
                    batch_id=batch_id,
                    out_dir=dirs["anchors"] / "_batches" / batch_id,
                    simulate=simulate,
                )
                for kf_id, kinfo in res.get("keyframes", {}).items():
                    src_p = Path(kinfo["path"])
                    ok, errs, _ = cls.verify_keyframe_image(src_p)
                    if ok:
                        dest_p = dirs["anchors"] / f"{kf_id}.png"
                        write_design_bytes(project_dir, dest_p, src_p.read_bytes())
                        report["anchors_generated"].append(str(dest_p))
                    else:
                        report["rejected"].append({"id": kf_id, "errors": errs})

        # v2 pack: later slots draw from earlier ones (anchor -> front_neutral -> views, master -> reverse/detail), so the
        # setup + turnaround planners repeat (bounded) until nothing new is drawn. One round when the flag is off.
        pack_rounds = 3 if ref_pack.enabled(bible) else 1
        for pack_round in range(pack_rounds):
            round_token = run_token if pack_round == 0 else f"{run_token}r{pack_round}"
            drawn_before = len(report["setups_generated"]) + len(report["turnarounds_generated"])
            # 1.5. Sinh Master Location Plates còn thiếu (nếu bật include_setups hoặc bible.generate_location_plates)
            should_gen_setups = bool(include_setups) or bool(bible.get("generate_location_plates"))
            if should_gen_setups:
                missing_plates = cls.plan_missing_location_plates(bible, dirs["setups"], manifest=manifest)
                if missing_plates:
                    for b_idx in range(0, len(missing_plates), 4):
                        chunk = missing_plates[b_idx : b_idx + 4]
                        batch_id = f"KF_SETUP_{(b_idx // 4) + 1:02d}_{round_token}"
                        res = await cls._dispatch_kf_batch_with_failover(
                            client=client,
                            account_ids=account_ids,
                            start_offset=b_idx // 4,
                            chunk=chunk,
                            batch_id=batch_id,
                            out_dir=dirs["setups"] / "_batches" / batch_id,
                            simulate=simulate,
                        )
                        for kf_id, kinfo in res.get("keyframes", {}).items():
                            src_p = Path(kinfo["path"])
                            ok, errs, _ = cls.verify_keyframe_image(src_p)
                            if ok and kf_id.endswith("__sheet") and ref_pack.gap_g3_enabled(bible):   # gap_g3_v1 (N13)
                                ok_g, g_metrics = ref_pack.prop_ground_check(src_p)
                                if not ok_g:
                                    ok, errs = False, [f"PROP_SHEET_BACKGROUND: the sheet edge is not a plain grey ground {g_metrics}"]
                            if ok:
                                dest_p = dirs["setups"] / f"{kf_id}.png"
                                write_design_bytes(project_dir, dest_p, src_p.read_bytes())
                                report["setups_generated"].append(str(dest_p))
                            else:
                                report["rejected"].append({"id": kf_id, "errors": errs})

            if include_turnarounds:
                turnarounds = cls.plan_missing_character_turnarounds(bible, dirs["anchors"], manifest=manifest)
                results = []
                for offset in range(0, len(turnarounds), 4):
                    batch_id = f"KF_TURN_{offset // 4 + 1:02d}_{round_token}"
                    results.append(await cls._dispatch_kf_batch_with_failover(
                        client=client,
                        account_ids=account_ids,
                        start_offset=offset // 4,
                        chunk=turnarounds[offset : offset + 4],
                        batch_id=batch_id,
                        out_dir=dirs["anchors"] / "_batches" / batch_id,
                        simulate=simulate,
                    ))
                cls.save_character_turnarounds(bible_path, bible, dirs["anchors"], turnarounds, results, report)
            if len(report["setups_generated"]) + len(report["turnarounds_generated"]) == drawn_before:
                break

        # 2. Sinh Scene Keyframes còn thiếu (tự động gắn master_plate vào reference_images nếu có)
        missing_kfs = cls.plan_missing_scene_keyframes(bible, manifest, project_dir)
        kf_index_path = dirs["keyframes"] / "keyframes_index.json"
        kf_index: Dict[str, str] = (
            json.loads(kf_index_path.read_text(encoding="utf-8")) if kf_index_path.exists() else {}
        )

        if missing_kfs:
            for b_idx in range(0, len(missing_kfs), 4):
                chunk = missing_kfs[b_idx : b_idx + 4]
                batch_id = f"KF_SCENE_{(b_idx // 4) + 1:02d}_{run_token}"
                res = await cls._dispatch_kf_batch_with_failover(
                    client=client,
                    account_ids=account_ids,
                    start_offset=b_idx // 4,
                    chunk=chunk,
                    batch_id=batch_id,
                    out_dir=dirs["keyframes"] / "_batches" / batch_id,
                    simulate=simulate,
                )
                for kf_id, kinfo in res.get("keyframes", {}).items():
                    src_p = Path(kinfo["path"])
                    ok, errs, kfm = cls.verify_keyframe_image(src_p)
                    if ok:
                        dest_p = dirs["keyframes"] / f"{kf_id}.png"
                        write_design_bytes(project_dir, dest_p, src_p.read_bytes())
                        kf_index[kf_id] = str(dest_p)
                        cls.stamp_shot_bindings(project_dir, manifest, kf_id, dest_p, kf_index)
                        report["keyframes_generated"].append(str(dest_p))
                        for w in kfm.get("warnings", []):    # KF_EXPOSURE_LOW: a warning, the still is kept
                            report.setdefault("warnings", []).append({**w, "id": kf_id})
                    else:
                        report["rejected"].append({"id": kf_id, "errors": errs})

            kf_index_path.write_text(json.dumps(kf_index, indent=2, ensure_ascii=False), encoding="utf-8")

        # 3. Xuất Contact Sheet duyệt thị giác
        all_anchors = sorted(p for p in dirs["anchors"].glob("*.png"))
        all_setups = sorted(p for p in dirs["setups"].glob("*.png"))
        all_kfs = sorted(p for p in dirs["keyframes"].glob("*.png"))
        if all_anchors:
            cs_a = cls.build_contact_sheet(all_anchors, dirs["anchors"] / "anchors_contact_sheet.jpg")
            if cs_a:
                report["contact_sheets"].append(str(cs_a))
        if should_gen_setups and all_setups:
            cs_s = cls.build_contact_sheet(all_setups, dirs["setups"] / "setups_contact_sheet.jpg")
            if cs_s:
                report["contact_sheets"].append(str(cs_s))
        if all_kfs:
            cs_k = cls.build_contact_sheet(all_kfs, dirs["keyframes"] / "keyframes_contact_sheet.jpg")
            if cs_k:
                report["contact_sheets"].append(str(cs_k))

        return report
