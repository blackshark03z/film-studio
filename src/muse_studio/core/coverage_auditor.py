"""DOP camera-coverage, dialogue axis/addressee, shot-scale pyramid, and `must_show` auditor.

Extracted from `ScreenplayCompiler.audit_coverage` to keep shot prompt compilation separated
from sequence-level editorial & coverage diagnostics.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Collection, Dict, List, Mapping, Optional, Tuple


def audit_coverage(
    shots: List[Dict[str, Any]],
    bible: Optional[Dict[str, Any]] = None,
    *,
    match_window_key: Optional[Callable[..., Tuple[bool, bool]]] = None,
    must_show_stopwords: Collection[str] = (),
) -> List[str]:
    """Audit per-chapter establishing shots, dialogue ping-pong (D2), addressee_v1, 30-deg jump cuts,
    shot-scale pyramid budgets, and `must_show` plant/payoff coverage (D6).
    """
    warnings: List[str] = []
    addressee_on = isinstance(bible, Mapping) and (bible.get("world_rules") or {}).get("addressee_v1") is True
    by_ch: Dict[str, List[Dict[str, Any]]] = {}
    for s in shots:
        by_ch.setdefault(s.get("chapter_id") or "CH01", []).append(s)

    for ch, ch_shots in by_ch.items():
        has_establishing = any(
            "wide" in (s.get("framing") or "").lower() or s.get("is_multi_person") for s in ch_shots
        )
        if not has_establishing:
            warnings.append(f"{ch}: Thiếu Wide Shot hoặc Two-Shot thiết lập không gian.")

        dlg_shots = [s for s in ch_shots if (s.get("dialogue") or "").strip()]
        dlg_speakers = {
            (s.get("speaker") or s.get("primary_character_id") or "").strip().lower()
            for s in dlg_shots
            if (s.get("speaker") or s.get("primary_character_id") or "").strip()
        }
        has_multi_shot = any(bool(s.get("is_multi_person")) for s in ch_shots)
        if len(dlg_shots) >= 3 and len(dlg_speakers) >= 2 and not has_multi_shot:
            warnings.append(
                f"{ch}: Cảnh hội thoại đa nhân vật thiếu góc chung (Two-Shot/OTS) để neo trục không gian."
            )

        consec_cu = 0
        prev_ch_shot: Optional[Dict[str, Any]] = None
        for s in ch_shots:
            if addressee_on and not s.get("empty_scene"):
                has_dialogue = bool(str(s.get("dialogue") or "").strip())
                amode = str(s.get("audio_mode") or "").strip().upper()
                if has_dialogue and amode not in ("HYBRID_VO", "NATIVE_OFFSCREEN_VO"):
                    if isinstance(s.get("in_frame_cast"), (list, tuple)):
                        in_frame_cast = list(s["in_frame_cast"])
                    elif isinstance(s.get("blocking"), Mapping) and isinstance(s["blocking"].get("in_frame"), (list, tuple)):
                        in_frame_cast = list(s["blocking"]["in_frame"])
                    else:
                        in_frame_cast = list(s.get("characters_present") or [])
                    if (bool(s.get("is_multi_person")) or len(in_frame_cast) >= 2) and not str(s.get("addressee") or "").strip():
                        sid = s.get("shot_id") or s.get("beat_id") or "UNKNOWN"
                        warnings.append(
                            f"DIALOGUE_MISSING_ADDRESSEE ({sid}): spoken multi-person dialogue shot lacks a resolved addressee."
                        )
            f_low = (s.get("framing") or "").lower()
            is_tight_cu = ("close-up" in f_low or "closeup" in f_low) and ("medium" not in f_low)
            if is_tight_cu:
                consec_cu += 1
                if consec_cu > 2:
                    warnings.append(
                        f"{ch} ({s['shot_id']}): Quá 2 shot cận cảnh đặc tả (Close-up) liên tiếp ({consec_cu}) — gây ngộp thị giác."
                    )
            elif "close" in f_low:
                consec_cu += 1
                if consec_cu > 3:
                    warnings.append(
                        f"{ch} ({s['shot_id']}): Quá 3 shot cận/cận vừa liên tiếp ({consec_cu}) — cần chèn Medium/OTS/Wide giải phóng không gian."
                    )
            else:
                consec_cu = 0

            if prev_ch_shot is not None:
                same_loc = (s.get("location") or "") == (prev_ch_shot.get("location") or "")
                same_char = (
                    bool(s.get("primary_character_id"))
                    and s.get("primary_character_id") == prev_ch_shot.get("primary_character_id")
                    and not s.get("is_multi_person")
                    and not prev_ch_shot.get("is_multi_person")
                )
                same_scale = (s.get("framing") or "").strip().lower() == (prev_ch_shot.get("framing") or "").strip().lower()
                same_angle = (s.get("camera_angle") or "eye-level").strip().lower() == (prev_ch_shot.get("camera_angle") or "eye-level").strip().lower()
                if same_loc and same_char and same_scale and same_angle:
                    warnings.append(
                        f"JUMP_CUT_30_DEG_WARNING ({ch}, {prev_ch_shot['shot_id']} -> {s['shot_id']}): "
                        f"Cùng nhân vật {s.get('primary_character_id')} giữ nguyên '{s.get('framing')}' liên tiếp — cần đổi cỡ cảnh hoặc góc máy >= 30°."
                    )
            prev_ch_shot = s

    if len(shots) >= 6:
        tight_cu_cnt = sum(
            1 for s in shots
            if ("close" in (s.get("framing") or "").lower()) and ("medium" not in (s.get("framing") or "").lower())
        )
        all_cu_cnt = sum(1 for s in shots if "close" in (s.get("framing") or "").lower())
        if tight_cu_cnt / len(shots) > 0.30:
            warnings.append(
                f"CLOSEUP_BUDGET_EXCEEDED: Tỷ lệ Close-up đặc tả chiếm {tight_cu_cnt}/{len(shots)} ({tight_cu_cnt * 100 // len(shots)}% > 30%)."
            )
        if all_cu_cnt / len(shots) > 0.50:
            warnings.append(
                f"MCU_CU_OVERLOAD: Tổng MCU + Close-up chiếm {all_cu_cnt}/{len(shots)} ({all_cu_cnt * 100 // len(shots)}% > 50%) — thiếu trung cảnh/OTS/toàn cảnh."
            )

    for item in (bible or {}).get("must_show", []) or []:
        if isinstance(item, str):
            item = {"what": item}
        if not isinstance(item, dict):
            continue
        what = str(item.get("what") or item.get("description") or "").strip()
        if not what:
            continue
        ch_scope = str(item.get("chapter_id") or "").strip() or None
        if ch_scope:
            scope_shots = [
                s for s in shots
                if s.get("chapter_id") == ch_scope
                or (match_window_key is not None and match_window_key(ch_scope, chapter_id=s.get("chapter_id"), beat_id=None)[1])
            ]
        else:
            scope_shots = shots

        explicit_kws = [str(k).strip().lower() for k in (item.get("keywords") or []) if str(k).strip()]
        if explicit_kws:
            terms = explicit_kws
        else:
            terms = [
                tok
                for tok in re.findall(r"[\w]+", what.lower())
                if len(tok) >= 3 and tok not in must_show_stopwords
            ] or [what.lower()]

        covered = False
        for s in scope_shots:
            haystack = f"{s.get('action_summary') or ''} {s.get('compiled_prompt') or ''}".lower()
            if any(
                (t in haystack) if (" " in t) else bool(re.search(rf"\b{re.escape(t)}(?:es|s)?\b", haystack))
                for t in terms
            ):
                covered = True
                break

        if not covered:
            warnings.append(
                f"MUST_SHOW_UNCOVERED ({ch_scope or 'GLOBAL'}): Chưa có shot hiển thị chi tiết '{what}'."
            )

    if isinstance(bible, Mapping) and (bible.get("world_rules") or {}).get("spatial_continuity_v1") is True:
        from muse_studio.core import spatial_continuity as _sc_aud

        for sf in _sc_aud.audit_spatial_continuity(shots, bible):
            warnings.append(f"{sf['class']} ({sf['shot_id']}): {sf['finding']}")

    from muse_studio.core import sequence_continuity as _seq_aud

    if _seq_aud.enabled(bible):
        for qf in _seq_aud.audit_sequence_continuity(shots, bible):
            warnings.append(f"{qf['code']} ({qf['shot_id']}): {qf['detail']}")

    return warnings
