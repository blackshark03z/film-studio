"""Google AI Ultra (25k credits & 2026-12-05 model lineup) upgrade tests for Flow."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools" / "drama_flow_ui"
PKG_DIR = ROOT / "src" / "film_pipeline" / "providers" / "_flow_ui"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import flow_reconcile as fr  # noqa: E402
import flow_send as fs  # noqa: E402
from film_pipeline.providers.capability import get_capability, load_registry  # noqa: E402
from film_pipeline.providers.flow_ui_adapter import FlowUiAdapter  # noqa: E402
from film_pipeline.providers.request import FrameRef, GenerationRequest  # noqa: E402


# ---- 1. Byte-for-byte sync between tools/drama_flow_ui and src/film_pipeline/providers/_flow_ui ----

def test_flow_ui_scripts_are_byte_for_byte_identical():
    assert (TOOLS_DIR / "flow_send.py").read_bytes() == (PKG_DIR / "flow_send.py").read_bytes()
    assert (TOOLS_DIR / "flow_reconcile.py").read_bytes() == (PKG_DIR / "flow_reconcile.py").read_bytes()


# ---- 2. Registry models, aliases, pricing, and error mapping ---------------------------------------

def test_flow_registry_models_and_ultra_pricing():
    load_registry.cache_clear()

    legacy = get_capability("flow", "omni-1.2-flash")
    assert legacy is get_capability("flow", "Omni Flash 1.2")
    assert legacy.tiers == {"TEST": "360p"}
    assert legacy.price_of(8, "TEST") == 8.0
    assert legacy.price_of(12, "TEST") == 14.0
    assert legacy.normalize("FLOW_RATE_LIMITED") == "NOT_SUBMITTED"
    assert legacy.charged("PASSED") is True

    omni_720 = get_capability("flow", "omni-1.2-flash-720p")
    assert omni_720 is get_capability("flow", "Omni Flash 1.2 720p")
    assert omni_720.api_model == "Omni 1.2 Flash"
    assert omni_720.duration_s == (3, 15)
    assert omni_720.tiers == {"TEST": "720p", "FINAL": "720p"}
    assert omni_720.request_fields == {"upscale": "1080p"}
    assert omni_720.price_of(8, "TEST") == 24.0
    assert omni_720.price_of(10, "FINAL") == 30.0
    assert omni_720.price_of(11, "FINAL") == 36.0
    assert omni_720.price_of(15, "FINAL") == 60.0
    assert omni_720.normalize("FLOW_RATE_LIMITED") == "NOT_SUBMITTED"
    assert omni_720.charged("PASSED") is True

    veo_std = get_capability("flow", "veo-3.1-lite")
    for alias in ("Veo 3.1 - Lite", "Veo 3.1 Lite", "Veo 3.1 Lite Standard"):
        assert get_capability("flow", alias) is veo_std
    assert veo_std.api_model == "Veo 3.1 - Lite"
    assert veo_std.duration_s == (4, 8)
    assert veo_std.tiers == {"TEST": "720p", "FINAL": "720p"}
    assert veo_std.request_fields == {"priority": "standard", "upscale": "1080p"}
    assert veo_std.price_of(4, "TEST") == 5.0
    assert veo_std.price_of(8, "FINAL") == 5.0
    assert veo_std.normalize("FLOW_RATE_LIMITED") == "NOT_SUBMITTED"
    assert veo_std.charged("PASSED") is True

    veo_rel = get_capability("flow", "veo-3.1-lite-relaxed")
    for alias in ("Veo 3.1 Lite Lower Priority", "Veo 3.1 - Lite Relaxed", "Veo 3.1 Lite (Lower Priority)"):
        assert get_capability("flow", alias) is veo_rel
    assert veo_rel.api_model == "Veo 3.1 - Lite"
    assert veo_rel.duration_s == (4, 8)
    assert veo_rel.tiers == {"TEST": "720p", "FINAL": "720p"}
    assert veo_rel.request_fields == {"priority": "relaxed", "upscale": "1080p"}
    assert veo_rel.price_of(8, "TEST") == 0.0
    assert veo_rel.price_of(8, "FINAL") == 0.0
    assert veo_rel.charged_on == []
    assert veo_rel.charged("PASSED") is False
    assert veo_rel.charged("PROVIDER_FAILED") is False
    assert veo_rel.normalize("FLOW_RATE_LIMITED") == "NOT_SUBMITTED"


# ---- 3. FlowUiAdapter.build_argv for legacy and Ultra models ---------------------------------------

def _req(tmp_path: Path, *, duration_s: int = 8, tier: str = "TEST", with_end: bool = False) -> GenerationRequest:
    return GenerationRequest(
        film_id="f01",
        generation_id="SC01_g1",
        take_id="SC01_g1_t1",
        prompt="Two characters stand quietly by the window.",
        prompt_sha256="a" * 64,
        duration_s=duration_s,
        tier=tier,  # type: ignore[arg-type]
        first_frame=FrameRef(path=str(tmp_path / "start.png")),
        last_frame=FrameRef(path=str(tmp_path / "end.png")) if with_end else None,
        output=str(tmp_path / "out.mp4"),
    )


def test_flow_ui_adapter_build_argv_legacy_and_ultra_routes(tmp_path):
    pfile = tmp_path / "prompt.txt"
    py, send_py = "python", tmp_path / "flow_send.py"

    # Legacy omni-1.2-flash TEST keeps exact pre-upgrade argv and preconditions
    legacy_adapter = FlowUiAdapter(get_capability("flow", "omni-1.2-flash"), flow_send=send_py, python=py)
    argv_leg, pre_leg = legacy_adapter.build_argv(_req(tmp_path, duration_s=8, tier="TEST"), prompt_file=pfile)
    assert argv_leg == [
        py, str(send_py), str(pfile), str(tmp_path / "out.mp4"),
        "--upload-frames", "--start-file", str(tmp_path / "start.png"),
        "--expected-credits", "8.0", "--model", "Omni 1.2 Flash", "--duration", "8",
    ]
    assert pre_leg[0] == "Flow composer is on Omni 1.2 Flash, 360p, video mode (flow_send sets model and duration)"

    # omni-1.2-flash-720p adds --resolution 720p and --upscale-1080p, without --priority
    omni_720 = FlowUiAdapter(get_capability("flow", "omni-1.2-flash-720p"), flow_send=send_py, python=py)
    argv_720, pre_720 = omni_720.build_argv(_req(tmp_path, duration_s=8, tier="FINAL"), prompt_file=pfile)
    assert argv_720[-9:] == [
        "--expected-credits", "24.0", "--model", "Omni 1.2 Flash", "--duration", "8",
        "--resolution", "720p", "--upscale-1080p",
    ]
    assert "--priority" not in argv_720
    assert "Omni 1.2 Flash, 720p" in pre_720[0]

    # veo-3.1-lite adds --resolution 720p --priority standard --upscale-1080p (5 credits)
    veo_std = FlowUiAdapter(get_capability("flow", "veo-3.1-lite"), flow_send=send_py, python=py)
    argv_std, pre_std = veo_std.build_argv(_req(tmp_path, duration_s=8, tier="FINAL"), prompt_file=pfile)
    assert argv_std[-11:] == [
        "--expected-credits", "5.0", "--model", "Veo 3.1 - Lite", "--duration", "8",
        "--resolution", "720p", "--priority", "standard", "--upscale-1080p",
    ]
    assert "Veo 3.1 - Lite, 720p" in pre_std[0]

    # veo-3.1-lite-relaxed adds --resolution 720p --priority relaxed --upscale-1080p (0 credits)
    veo_rel = FlowUiAdapter(get_capability("flow", "veo-3.1-lite-relaxed"), flow_send=send_py, python=py)
    argv_rel, _ = veo_rel.build_argv(_req(tmp_path, duration_s=6, tier="TEST"), prompt_file=pfile)
    assert argv_rel[-11:] == [
        "--expected-credits", "0.0", "--model", "Veo 3.1 - Lite", "--duration", "6",
        "--resolution", "720p", "--priority", "relaxed", "--upscale-1080p",
    ]
    # CLI parser accepts all generated flags cleanly
    parsed = fs.parse_args(argv_rel[2:])
    assert (parsed.model, parsed.resolution, parsed.priority, parsed.upscale_1080p, parsed.expected_credits) == (
        "Veo 3.1 - Lite", "720p", "relaxed", True, 0.0
    )


# ---- 4. Sunset model auto-upgrade (2026-12-05) -----------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("Veo 3.1 Fast", ("Veo 3.1 - Lite", "Veo 3.1 Fast")),
    ("Veo 3.1 - Fast", ("Veo 3.1 - Lite", "Veo 3.1 - Fast")),
    ("Veo 3.1 Quality", ("Veo 3.1 - Lite", "Veo 3.1 Quality")),
    ("Veo 3.1 - Quality", ("Veo 3.1 - Lite", "Veo 3.1 - Quality")),
    ("Omni 1.1 Flash", ("Omni 1.2 Flash", "Omni 1.1 Flash")),
    ("Omni Flash 1.1", ("Omni 1.2 Flash", "Omni Flash 1.1")),
    ("Veo 3.1 Lite", ("Veo 3.1 - Lite", None)),
    ("Veo 3.1 - Lite", ("Veo 3.1 - Lite", None)),
    ("Omni Flash 1.2", ("Omni 1.2 Flash", None)),
    ("Omni 1.2 Flash", ("Omni 1.2 Flash", None)),
    ("Nano Banana 2.1", ("Nano Banana 2.1", None)),
    ("", ("", None)),
])
def test_normalize_flow_model_sunset_upgrade_and_aliases(raw, expected):
    assert fs.normalize_flow_model(raw) == expected


# ---- 5. Composer priority mode (Standard 5cr vs Lower Priority / Relaxed 0cr) ----------------------

class _El:
    def __init__(self, text: str, click=None, attrs: dict | None = None):
        self.text = text
        self._click = click
        self.attrs = attrs or {}


class _Loc:
    def __init__(self, page, sel: str, filters=()):
        self.page, self.sel, self.filters = page, sel, tuple(filters)

    def filter(self, has_text=None):
        return _Loc(self.page, self.sel, self.filters + (has_text,))

    @property
    def first(self):
        return self

    def _els(self):
        out = self.page.elements(self.sel)
        for f in self.filters:
            out = [e for e in out if (f.search(e.text) if hasattr(f, "search") else f.lower() in e.text.lower())]
        return out

    async def count(self):
        return len(self._els())

    async def click(self):
        el = self._els()[0]
        self.page.clicks.append(el.text)
        if el._click:
            el._click()

    async def focus(self):
        pass

    async def inner_text(self):
        return self._els()[0].text

    async def get_attribute(self, name: str):
        return self._els()[0].attrs.get(name)


class _UltraComposer:
    def __init__(self, *, model="Omni 1.2 Flash", res="360p", count="x2", priority="standard", lang="vi"):
        self.mode = "video"
        self.sub = "Khung hình"
        self.model = model
        self.res = res
        self.count = count
        self.priority = priority
        self.dur = 3
        self.lang = lang
        self.menu = False
        self.clicks: list[str] = []
        self.mouse = SimpleNamespace(click=self._mouse_click)
        self.keyboard = SimpleNamespace(press=self._press)
        self._pending_model: str | None = None

    async def _mouse_click(self, _x, _y):
        if self._pending_model:
            self.model = self._pending_model
            self._pending_model = None

    async def _press(self, key: str):
        if key == "Escape":
            self.menu = False
        elif key == "Home":
            self.dur = 3
        elif key == "ArrowRight":
            self.dur += 1

    def locator(self, sel: str):
        return _Loc(self, sel)

    async def wait_for_timeout(self, _ms: int):
        pass

    def elements(self, sel: str):
        if sel == "button":
            unit = f"{self.dur}s" if self.lang == "en" else f"{self.dur} giây"
            chip = f"Video · {self.res} · {unit} crop_16_9 {self.count}"
            els = [
                _El("Agent", attrs={"aria-pressed": "false"}),
                _El(chip, click=lambda: setattr(self, "menu", True)),
            ]
            if self.menu:
                els += self._radios()
                els.append(_El(f"{self.model} arrow_drop_down"))
            return els
        if sel == "button[role=radio]":
            return self._radios() if self.menu else []
        if sel.startswith("input[type=range]"):
            return [_El("")] if self.menu else []
        raise AssertionError(sel)

    def _radios(self):
        en = self.lang == "en"
        f = lambda b: "true" if b else "false"  # noqa: E731
        return [
            _El("videocamVideo", lambda: setattr(self, "mode", "video"), {"aria-checked": f(self.mode == "video")}),
            _El("crop_freeFrames" if en else "crop_freeKhung hình",
                lambda: setattr(self, "sub", "Khung hình"), {"aria-checked": f(self.sub == "Khung hình")}),
            _El("360pinfo", lambda: setattr(self, "res", "360p"), {"aria-checked": f(self.res == "360p")}),
            _El("720p", lambda: setattr(self, "res", "720p"), {"aria-checked": f(self.res == "720p")}),
            _El("x1", lambda: setattr(self, "count", "x1"), {"aria-checked": f(self.count == "x1")}),
            _El("x2", lambda: setattr(self, "count", "x2"), {"aria-checked": f(self.count == "x2")}),
            _El("Standard" if en else "Tiêu chuẩn",
                lambda: setattr(self, "priority", "standard"), {"aria-checked": f(self.priority == "standard")}),
            _El("Lower priority" if en else "Ưu tiên thấp",
                lambda: setattr(self, "priority", "relaxed"), {"aria-checked": f(self.priority == "relaxed")}),
        ]

    async def evaluate(self, script: str, *args):
        if script == fs.JS_OPTION_XY:
            self._pending_model = args[0]
            return [200, 300]
        if self.priority == "relaxed":
            return f"Length\n{self.dur} Sec\nGenerating is free" if self.lang == "en" else f"Độ dài {self.dur} giây\nMiễn phí"
        return (f"Length\n{self.dur} Sec\nGenerating will use 5 credits"
                if self.lang == "en" else f"Độ dài {self.dur} giây\nSẽ tốn 5 tín dụng")


@pytest.mark.parametrize("lang", ["vi", "en"])
def test_composer_settings_relaxed_zero_credits_and_standard_five_credits(lang):
    # Relaxed (Lower Priority) -> 0 credits / Miễn phí / Free + sunset auto-upgrade from Veo 3.1 Fast
    page_rel = _UltraComposer(priority="standard", res="360p", count="x2", lang=lang)
    rec_rel: dict = {}
    err_rel = asyncio.run(
        fs._set_composer_settings(
            page_rel, "Veo 3.1 Fast", 8, rec_rel,
            expected_credits=0, mode="Video", resolution="720p", submode="Khung hình", priority="relaxed",
        )
    )
    assert err_rel is None
    assert page_rel.model == "Veo 3.1 - Lite"
    assert page_rel.res == "720p" and page_rel.count == "x1" and page_rel.priority == "relaxed" and page_rel.dur == 8
    assert rec_rel["deprecated_model_upgraded_from"] == "Veo 3.1 Fast"
    assert rec_rel["priority_set"] == "relaxed" and rec_rel["flow_credits"] == 0

    # Standard -> 5 credits, 720p, x1
    page_std = _UltraComposer(priority="relaxed", res="360p", count="x2", lang=lang)
    rec_std: dict = {}
    err_std = asyncio.run(
        fs._set_composer_settings(
            page_std, "Veo 3.1 - Lite", 6, rec_std,
            expected_credits=5, mode="Video", resolution="720p", submode="Khung hình", priority="standard",
        )
    )
    assert err_std is None
    assert page_std.priority == "standard" and page_std.res == "720p" and page_std.count == "x1" and page_std.dur == 6
    assert rec_std["priority_set"] == "standard" and rec_std["flow_credits"] == 5

    # Quote mismatch protects credits if 0 credits expected while panel shows 5 credits
    mismatch = asyncio.run(
        fs._set_composer_settings(page_std, "", None, {}, expected_credits=0)
    )
    assert mismatch == "PRE_SUBMIT_ERROR CREDIT_QUOTE_MISMATCH shown=5 reserved=0"


def test_parse_cost_handles_free_and_mien_phi():
    assert fs.parse_cost("Độ dài 8 giây\nMiễn phí") == 0
    assert fs.parse_cost("Length 8 Sec\nGenerating is free") == 0
    assert fs.parse_cost("Sẽ tốn 0 tín dụng") == 0
    assert fs.parse_cost("Sẽ tốn 5 tín dụng") == 5
    assert fs.parse_cost("freedom of movement") is None


# ---- 6. Rate-limit toast detection & staggered lock lifecycle --------------------------------------

def test_rate_limit_toast_detection_before_submit_and_in_wait(tmp_path, monkeypatch):
    assert fs.has_rate_limit_toast("You are requesting too quickly. Please wait.")
    assert fs.has_rate_limit_toast("Bạn đang gửi yêu cầu quá nhanh")
    assert fs.has_rate_limit_toast("Sending requests too fast")
    assert not fs.has_rate_limit_toast("0% rendering")

    import patchright.async_api as pa
    page = SimpleNamespace(
        url="https://flow.google.com/project/proj1",
        set_viewport_size=AsyncMock(),
        keyboard=SimpleNamespace(press=AsyncMock()),
        wait_for_timeout=AsyncMock(),
        on=Mock(),
        evaluate=AsyncMock(return_value={"running": False, "failed": 0, "account_warning": False, "rate_limited": True}),
    )
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])
    pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)), stop=AsyncMock())
    monkeypatch.setattr(pa, "async_playwright", lambda: SimpleNamespace(start=AsyncMock(return_value=pw)))

    pfile = tmp_path / "p.txt"
    pfile.write_text("Quiet room dialogue.", encoding="utf-8")
    args = fs.parse_args([str(pfile), str(tmp_path / "out.mp4"), "--start", "tok:abc"])
    rec = asyncio.run(fs.run(args))
    assert rec["result"] == "PRE_SUBMIT_ERROR FLOW_RATE_LIMITED"


def test_staggered_mode_releases_lock_during_render_and_reacquires_for_bind(tmp_path, monkeypatch):
    import patchright.async_api as pa
    import film_pipeline.providers.flow_rate_guard as frg

    monkeypatch.setenv("AFP_FLOW_RATE_GUARD_V1", "1")
    monkeypatch.setenv("AFP_FLOW_MAX_TABS", "3")
    events: list[str] = []
    lock_state = {"held": False}

    @contextmanager
    def fake_lock(_endpoint, **_kw):
        assert not lock_state["held"]
        lock_state["held"] = True
        events.append("LOCK_ACQUIRE")
        try:
            yield tmp_path / "ep.lock"
        finally:
            lock_state["held"] = False
            events.append("LOCK_RELEASE")

    monkeypatch.setattr(frg, "acquire_endpoint_lock", fake_lock)
    monkeypatch.setattr(frg, "verify_flow_tab_budget",
                        lambda urls, max_tabs=3: events.append(f"TAB_BUDGET:{len(urls)}/{max_tabs}"), raising=False)
    monkeypatch.setattr(frg, "check_warning_text_and_halt", lambda *_a, **_kw: None)
    monkeypatch.setattr(frg, "reserve_inflight_slot",
                        lambda ep, *, job_id, project_id="": events.append(f"RESERVE:{job_id}:{project_id}") or {"slot": 1},
                        raising=False)
    monkeypatch.setattr(frg, "release_inflight_slot",
                        lambda ep, *, job_id, project_id="": events.append(f"RELEASE:{job_id}:{project_id}"),
                        raising=False)
    monkeypatch.setattr(frg, "enforce_staggered_submit_spacing",
                        lambda ep: events.append("SPACING") or {"allowed": True, "waited_s": 0.0},
                        raising=False)
    monkeypatch.setattr(frg, "record_completed_send_for_refresh",
                        lambda ep, *, project_id="": {"needs_reload": True},
                        raising=False)
    monkeypatch.setattr(frg, "mark_tab_refreshed",
                        lambda ep, *, project_id="": events.append("MARK_REFRESHED"),
                        raising=False)

    box = SimpleNamespace(click=AsyncMock(), fill=AsyncMock(), evaluate=AsyncMock(return_value=""))
    page = SimpleNamespace(
        url="https://flow.google.com/project/projA",
        set_viewport_size=AsyncMock(),
        keyboard=SimpleNamespace(press=AsyncMock()),
        wait_for_timeout=AsyncMock(),
        on=Mock(),
        reload=AsyncMock(side_effect=lambda **_kw: events.append("PAGE_RELOAD")),
        locator=lambda _sel: SimpleNamespace(first=box),
    )

    async def fake_eval(js, *_a):
        if js == fs.JS_JOB_STATE:
            return {"running": False, "failed": 0, "account_warning": False, "rate_limited": False}
        if js == fs.JS_TOKENS:
            return []
        return ""

    page.evaluate = fake_eval
    sibling = SimpleNamespace(url="https://flow.google.com/project/projB")
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page, sibling])])
    pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)), stop=AsyncMock())
    monkeypatch.setattr(pa, "async_playwright", lambda: SimpleNamespace(start=AsyncMock(return_value=pw)))
    monkeypatch.setattr(fs, "front_snapshot", AsyncMock(return_value={"before_ids": []}))
    monkeypatch.setattr(fs, "_fill_frame_slot", AsyncMock(return_value=None))
    monkeypatch.setattr(fs, "submit_tile", AsyncMock(return_value={"media_id": "11111111-2222-3333-4444-555566667777"}))

    async def fake_wait(_page, _args, _pre, _t0, _fb, wait):
        assert not lock_state["held"], "endpoint lock MUST be released while waiting for render verdict"
        events.append("WAIT_CONCURRENT")
        wait["polls"] = 1
        return "BIND"

    async def fake_reconcile(_page, _ctx, _prompt, out, rec, *_a, **kw):
        assert lock_state["held"], "endpoint lock MUST be re-acquired before reconcile_bind/download"
        assert kw.get("upscale_1080p") is True
        events.append("RECONCILE_BOUND")
        out.write_bytes(b"1080p-mp4")
        rec["result"] = "PASSED"
        return True

    monkeypatch.setattr(fs, "_wait_for_verdict", fake_wait)
    monkeypatch.setattr(fs, "reconcile_bind", fake_reconcile)

    pfile = tmp_path / "p.txt"
    pfile.write_text("Staggered clip prompt text.", encoding="utf-8")
    out_mp4 = tmp_path / "SC01_g1_t1.mp4"
    args = fs.parse_args([str(pfile), str(out_mp4), "--start", "tok:abc", "--staggered", "--upscale-1080p"])
    rec = asyncio.run(fs.run(args, before_submit=lambda _r: events.append("CHECKPOINT")))

    assert rec["result"] == "PASSED" and rec.get("tab_refreshed") is True
    assert events == [
        "LOCK_ACQUIRE",
        "TAB_BUDGET:2/3",
        "RESERVE:SC01_g1_t1:projA",
        "SPACING",
        "CHECKPOINT",
        "LOCK_RELEASE",
        "WAIT_CONCURRENT",
        "LOCK_ACQUIRE",
        "RECONCILE_BOUND",
        "RELEASE:SC01_g1_t1:projA",
        "PAGE_RELOAD",
        "MARK_REFRESHED",
        "LOCK_RELEASE",
    ]


def test_staggered_mode_integrates_with_real_flow_rate_guard_and_60th_send_reload(tmp_path, monkeypatch):
    import patchright.async_api as pa
    import film_pipeline.providers.flow_rate_guard as frg

    guard_dir = tmp_path / "guard_state"
    monkeypatch.setenv("AFP_FLOW_RATE_GUARD_V1", "1")
    monkeypatch.setenv("AFP_FLOW_GUARD_DIR", str(guard_dir))
    monkeypatch.setenv("AFP_FLOW_CDP", "http://127.0.0.1:9455")

    # Pre-seed 59 completed sends so the 60th completed send triggers an idle tab reload once its slot releases
    for _ in range(59):
        frg.record_completed_send_for_refresh("http://127.0.0.1:9455", "projReal")

    reloaded: list[bool] = []
    box = SimpleNamespace(click=AsyncMock(), fill=AsyncMock(), evaluate=AsyncMock(return_value=""))
    page = SimpleNamespace(
        url="https://flow.google.com/project/projReal",
        set_viewport_size=AsyncMock(),
        keyboard=SimpleNamespace(press=AsyncMock()),
        wait_for_timeout=AsyncMock(),
        on=Mock(),
        reload=AsyncMock(side_effect=lambda **_kw: reloaded.append(True)),
        locator=lambda _sel: SimpleNamespace(first=box),
    )

    async def fake_eval(js, *_a):
        if js == fs.JS_JOB_STATE:
            return {"running": False, "failed": 0, "account_warning": False, "rate_limited": False}
        if js == fs.JS_TOKENS:
            return []
        return ""

    page.evaluate = fake_eval
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])
    pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)), stop=AsyncMock())
    monkeypatch.setattr(pa, "async_playwright", lambda: SimpleNamespace(start=AsyncMock(return_value=pw)))
    monkeypatch.setattr(fs, "front_snapshot", AsyncMock(return_value={"before_ids": []}))
    monkeypatch.setattr(fs, "_fill_frame_slot", AsyncMock(return_value=None))
    monkeypatch.setattr(fs, "submit_tile", AsyncMock(return_value={"media_id": "22222222-3333-4444-5555-666677778888"}))

    async def fake_wait(_page, _args, _pre, _t0, _fb, wait):
        assert frg.active_inflight_count("http://127.0.0.1:9455", project_id="projReal") == 1
        wait["polls"] = 1
        return "BIND"

    async def fake_reconcile(_page, _ctx, _prompt, out, rec, *_a, **_kw):
        out.write_bytes(b"mp4-bytes")
        rec["result"] = "PASSED"
        return True

    monkeypatch.setattr(fs, "_wait_for_verdict", fake_wait)
    monkeypatch.setattr(fs, "reconcile_bind", fake_reconcile)

    pfile = tmp_path / "p.txt"
    pfile.write_text("Real guard integration prompt.", encoding="utf-8")
    out_mp4 = tmp_path / "SC02_g1_t1.mp4"
    args = fs.parse_args([str(pfile), str(out_mp4), "--start", "tok:abc", "--staggered"])
    rec = asyncio.run(fs.run(args, before_submit=lambda _r: None))

    assert rec["result"] == "PASSED"
    assert rec.get("tab_refreshed") is True and reloaded == [True]
    assert frg.active_inflight_count("http://127.0.0.1:9455") == 0


# ---- 7. Native 1080p upscale download & clean 720p fallback in flow_reconcile.py -------------------

MID = "aaaaaaaa-2222-3333-4444-555555555555"
HOME = "https://flow.google.com/project/owned"
PROMPT_DL = "Two fictional people speak quietly in the empty diner."


class _DownloadPage:
    def __init__(self, *, has_trigger=True, has_1080p=True, upscale_bytes=b"U" * 15_000, raise_on_dl=False):
        self.url = HOME
        self.has_trigger = has_trigger
        self.has_1080p = has_1080p
        self.upscale_bytes = upscale_bytes
        self.raise_on_dl = raise_on_dl
        self.mouse = SimpleNamespace(move=AsyncMock())
        self.wait_for_timeout = AsyncMock()
        self.navigated: list[str] = []

    async def evaluate(self, script, *_args):
        if script == fr.fs.JS_MARK_NTH:
            return True
        if script == fr.JS_MARKED_CENTRE:
            return [10, 10]
        if script == fr.JS_CAPTURE_AND_OPEN:
            self.url = f"{HOME}/edit/{MID}"
            return "https://temporary.invalid/signed-720p-stream"
        if script == "document.body.innerText":
            return PROMPT_DL
        return None

    async def goto(self, url, **_kw):
        self.url = url
        self.navigated.append(url)

    def locator(self, sel: str):
        page = self

        class _BtnLoc:
            def filter(self, has_text=None):
                return self

            @property
            def first(self):
                return self

            async def count(self):
                if "menuitem" in sel:
                    return 1 if page.has_1080p else 0
                return 1 if page.has_trigger else 0

            async def click(self):
                return None

        return _BtnLoc()

    @contextmanager
    def _not_used(self):
        yield None

    def expect_download(self, timeout: int = 180_000):
        page = self

        class _Dl:
            async def save_as(self, target: str):
                if page.raise_on_dl:
                    raise TimeoutError("1080p upscale timed out")
                Path(target).write_bytes(page.upscale_bytes)

        class _DlCtx:
            async def __aenter__(self):
                async def _val():
                    return _Dl()
                return SimpleNamespace(value=_val())

            async def __aexit__(self, exc_type, exc, tb):
                return False

        return _DlCtx()


def test_download_nth_1080p_upscale_success_skips_720p_get_and_returns_home(tmp_path):
    page = _DownloadPage(upscale_bytes=b"X" * 20_000)
    get_720p = AsyncMock()
    ctx = SimpleNamespace(request=SimpleNamespace(get=get_720p))
    out = tmp_path / "take_1080p.mp4"

    err = asyncio.run(fr.download_nth(page, ctx, 0, out, media_id=MID, prompt=PROMPT_DL, upscale_1080p=True))
    assert err is None
    assert out.read_bytes() == b"X" * 20_000
    assert get_720p.await_count == 0
    assert page.navigated == [HOME]


@pytest.mark.parametrize("kwargs", [
    {"has_trigger": False},
    {"has_1080p": False},
    {"upscale_bytes": b"tiny"},
    {"raise_on_dl": True},
])
def test_download_nth_1080p_upscale_falls_back_cleanly_to_720p_stream(tmp_path, kwargs):
    page = _DownloadPage(**kwargs)
    resp_720p = SimpleNamespace(status=200, headers={"content-type": "video/mp4"}, body=AsyncMock(return_value=b"720p-fallback"))
    get_720p = AsyncMock(return_value=resp_720p)
    ctx = SimpleNamespace(request=SimpleNamespace(get=get_720p))
    out = tmp_path / "take_fallback.mp4"

    err = asyncio.run(fr.download_nth(page, ctx, 0, out, media_id=MID, prompt=PROMPT_DL, upscale_1080p=True))
    assert err is None
    assert out.read_bytes() == b"720p-fallback"
    assert not out.with_suffix(".upscale1080p.tmp").exists()
    assert get_720p.await_count == 1
    assert page.navigated == [HOME]


# ---- 8. Zero-reload --submit-only, AFP_FLOW_QUEUE_MANAGED dedup, SHA-256 frame cache & policy ----


def test_flow_send_submit_only_skips_snapshots_and_captures_uploaded_token(tmp_path, monkeypatch):
    import json
    import patchright.async_api as pa

    waits: list[int] = []
    gotos: list[str] = []
    box = SimpleNamespace(click=AsyncMock(), fill=AsyncMock(), evaluate=AsyncMock(return_value=""))
    page = SimpleNamespace(
        url="https://flow.google.com/project/projWave",
        set_viewport_size=AsyncMock(),
        keyboard=SimpleNamespace(press=AsyncMock()),
        wait_for_timeout=AsyncMock(side_effect=lambda ms: waits.append(ms)),
        goto=AsyncMock(side_effect=lambda u, **_kw: gotos.append(u)),
        on=Mock(),
        locator=lambda _sel: SimpleNamespace(first=box),
    )

    async def fake_eval(js, *_a):
        if js == fs.JS_JOB_STATE:
            return {"running": False, "failed": 0, "account_warning": False, "rate_limited": False}
        if js == fs.JS_TOKENS:
            return []
        return ""

    page.evaluate = fake_eval
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])
    pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)), stop=AsyncMock())
    monkeypatch.setattr(pa, "async_playwright", lambda: SimpleNamespace(start=AsyncMock(return_value=pw)))

    front_snap = AsyncMock(side_effect=AssertionError("front_snapshot must NOT run in --submit-only"))
    reconcile_mock = AsyncMock(side_effect=AssertionError("reconcile_bind must NOT run in --submit-only"))
    submit_tile_mock = AsyncMock(side_effect=AssertionError("submit_tile must NOT run in --submit-only"))
    monkeypatch.setattr(fs, "front_snapshot", front_snap)
    monkeypatch.setattr(fs, "reconcile_bind", reconcile_mock)
    monkeypatch.setattr(fs, "submit_tile", submit_tile_mock)

    async def fake_fill(_page, which, _tok, _still, rec, **_kw):
        if which == "start":
            rec["uploaded_start_token"] = "tok:abcdefghij"
        return None

    monkeypatch.setattr(fs, "_fill_frame_slot", fake_fill)

    before_file = tmp_path / "before_ids.json"
    before_file.write_text(json.dumps({"before_ids": ["pre-id-1", "pre-id-2"]}), encoding="utf-8")
    pfile = tmp_path / "prompt.txt"
    pfile.write_text("Zero-reload submit-only scene prompt.", encoding="utf-8")
    still = tmp_path / "start.png"
    still.write_bytes(b"png")
    out_mp4 = tmp_path / "clip_01.mp4"

    args = fs.parse_args([
        str(pfile),
        str(out_mp4),
        "--upload-frames",
        "--start-file",
        str(still),
        "--staggered",
        "--submit-only",
        "--before-ids-json",
        str(before_file),
    ])
    rec = asyncio.run(fs.run(args, before_submit=lambda _r: None))

    assert rec["result"] == "SUBMITTED_DEFERRED"
    assert rec["submission_phase"] == "SUBMITTED"
    assert rec["submitted_at"]
    assert rec["before_ids"] == ["pre-id-1", "pre-id-2"]
    assert rec["uploaded_start_token"] == "tok:abcdefghij"
    assert front_snap.await_count == 0
    assert reconcile_mock.await_count == 0
    assert submit_tile_mock.await_count == 0
    assert gotos == []
    assert 5000 in waits and 8000 not in waits

    take_doc = json.loads(out_mp4.with_suffix(".take.json").read_text(encoding="utf-8"))
    assert take_doc["result"] == "SUBMITTED_DEFERRED"
    assert take_doc["uploaded_start_token"] == "tok:abcdefghij"


def test_fill_frame_slot_captures_uploaded_picker_token_only_after_slot_verification(tmp_path, monkeypatch):
    still = tmp_path / "start.png"
    still.write_bytes(b"still-bytes")

    class _AddLoc:
        async def count(self):
            return 0

    class _PickerPage:
        def __init__(self):
            self.mouse = SimpleNamespace(click=AsyncMock(), move=AsyncMock(), wheel=AsyncMock())

        async def wait_for_timeout(self, _ms):
            return None

        def get_by_text(self, *_a, **_k):
            return _AddLoc()

        async def evaluate(self, js, *_a):
            if js == fs.JS_FRAME_SLOT:
                return [330, 520]
            if js == fs.JS_PICKER_CENTRES:
                return [[142, 100]]
            if js == fs.JS_PICKER_TOKEN_AT:
                return "AAAAABBBBBCCCCCDDDDDEEEEE1234567890"
            if js == fs.JS_SLOT_BYTES:
                return list(b"slot-ok")
            return None

    monkeypatch.setattr(fs, "_upload_in_picker", AsyncMock(return_value=True))
    monkeypatch.setattr(fs, "_picker_newest", AsyncMock(return_value=(142, 100)))
    monkeypatch.setattr(fs, "slot_diff", lambda _data, _still: 0.2)

    rec_ok: dict = {}
    err_ok = asyncio.run(fs._fill_frame_slot(_PickerPage(), "start", "", still, rec_ok, newest_k=1))
    assert err_ok is None
    assert rec_ok["uploaded_start_token"] == "tok:1234567890"

    # If slot verification fails, uploaded_start_token MUST NOT be recorded
    monkeypatch.setattr(fs, "slot_diff", lambda _data, _still: 42.0)
    rec_fail: dict = {}
    err_fail = asyncio.run(fs._fill_frame_slot(_PickerPage(), "start", "", still, rec_fail, newest_k=1))
    assert err_fail == "START_NOT_SET "
    assert "uploaded_start_token" not in rec_fail


def test_afp_flow_queue_managed_deduplicates_guards_and_uses_90s_lock_timeout(tmp_path, monkeypatch):
    import json
    import patchright.async_api as pa
    import film_pipeline.providers.flow_rate_guard as frg

    guard_dir = tmp_path / "guard_dedup"
    ep = "http://127.0.0.1:9477"
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt.json"))
    monkeypatch.setenv("AFP_FLOW_RATE_GUARD_V1", "1")
    monkeypatch.setenv("AFP_FLOW_GUARD_DIR", str(guard_dir))
    monkeypatch.setenv("AFP_FLOW_CDP", ep)
    monkeypatch.setenv("AFP_FLOW_QUEUE_MANAGED", "1")

    # Parent queue already reserved slot and recorded 1 spacing send
    frg.reserve_inflight_slot(ep, "parent_job#a1", project_id="projDedup", max_inflight=6)
    frg.enforce_staggered_submit_spacing(ep, min_spacing_s=5.0, now_fn=lambda: 100_000.0)

    seen_timeouts: list[float] = []
    orig_lock = frg.acquire_endpoint_lock

    @contextmanager
    def spy_lock(endpoint, **kw):
        seen_timeouts.append(kw.get("timeout_s"))
        with orig_lock(endpoint, **kw) as path:
            yield path

    monkeypatch.setattr(frg, "acquire_endpoint_lock", spy_lock)

    box = SimpleNamespace(click=AsyncMock(), fill=AsyncMock(), evaluate=AsyncMock(return_value=""))
    page = SimpleNamespace(
        url="https://flow.google.com/project/projDedup",
        set_viewport_size=AsyncMock(),
        keyboard=SimpleNamespace(press=AsyncMock()),
        wait_for_timeout=AsyncMock(),
        on=Mock(),
        locator=lambda _sel: SimpleNamespace(first=box),
    )

    async def fake_eval(js, *_a):
        if js == fs.JS_JOB_STATE:
            return {"running": False, "failed": 0, "account_warning": False, "rate_limited": False}
        if js == fs.JS_TOKENS:
            return []
        return ""

    page.evaluate = fake_eval
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])
    pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)), stop=AsyncMock())
    monkeypatch.setattr(pa, "async_playwright", lambda: SimpleNamespace(start=AsyncMock(return_value=pw)))
    monkeypatch.setattr(fs, "_fill_frame_slot", AsyncMock(return_value=None))

    pfile = tmp_path / "p.txt"
    pfile.write_text("Queue-managed dedup prompt.", encoding="utf-8")
    args = fs.parse_args([str(pfile), str(tmp_path / "clip.mp4"), "--start", "tok:abc", "--staggered", "--submit-only"])

    # In queue-managed mode, before_submit=None succeeds (checking halt) instead of NOT_CHECKPOINTED
    rec = asyncio.run(fs.run(args))
    assert rec["result"] == "SUBMITTED_DEFERRED"
    assert seen_timeouts == [90.0]

    # No duplicate inflight slot, ledger timestamp, or refresh count!
    assert frg.active_inflight_count(ep, project_id="projDedup") == 1
    ledger_doc = json.loads(frg._ledger_path(ep).read_text(encoding="utf-8"))
    assert len(ledger_doc["sends"]) == 1
    assert not frg._refresh_path(ep).exists()


def test_flow_rate_guard_sha256_frame_cache_and_zero_random_evasion(tmp_path):
    import film_pipeline.providers.flow_rate_guard as frg

    ep1 = "http://127.0.0.1:9401"
    ep2 = "http://127.0.0.1:9402"
    img_a = tmp_path / "frame_a.png"
    img_a_dup = tmp_path / "frame_a_copy.png"
    img_a.write_bytes(b"PNG-DATA-IDENTICAL-001")
    img_a_dup.write_bytes(b"PNG-DATA-IDENTICAL-001")

    assert frg.lookup_uploaded_frame_token(ep1, "proj1", img_a, state_dir=tmp_path) == ""
    assert frg.record_uploaded_frame_token(ep1, "proj1", img_a, "tok:<PLACEHOLDER>", state_dir=tmp_path) == ""

    recorded = frg.record_uploaded_frame_token(ep1, "proj1", img_a, "tok:abcd1234ef", state_dir=tmp_path)
    assert recorded == "tok:abcd1234ef"
    # Content-addressed by SHA-256: duplicate file path with identical bytes hits cache on same (ep, proj)
    assert frg.lookup_uploaded_frame_token(ep1, "proj1", img_a_dup, state_dir=tmp_path) == "tok:abcd1234ef"
    # Isolated per project and per endpoint
    assert frg.lookup_uploaded_frame_token(ep1, "proj2", img_a, state_dir=tmp_path) == ""
    assert frg.lookup_uploaded_frame_token(ep2, "proj1", img_a, state_dir=tmp_path) == ""

    assert frg.evict_uploaded_frame_token(ep1, "proj1", img_a, state_dir=tmp_path) is True
    assert frg.lookup_uploaded_frame_token(ep1, "proj1", img_a_dup, state_dir=tmp_path) == ""
    assert frg.evict_uploaded_frame_token(ep1, "proj1", img_a, state_dir=tmp_path) is False

    # Policy check: zero random.* usage across all Flow automation modules
    for rel in (
        "src/film_pipeline/providers/flow_rate_guard.py",
        "src/film_pipeline/providers/flow_staggered_queue.py",
        "src/film_pipeline/providers/_flow_ui/flow_send.py",
        "tools/drama_flow_ui/flow_send.py",
        "src/film_pipeline/providers/_flow_ui/flow_reconcile.py",
        "tools/drama_flow_ui/flow_reconcile.py",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "import random" not in text and "random." not in text, rel


def test_parse_cost_rejects_prompt_banners_and_slider_reads_dom_bounds():
    # Banners or prompts containing "free" must NEVER falsely quote 0 credits!
    assert fs.parse_cost("Get 2 months free!\nUpgrade today") is None
    assert fs.parse_cost("This shot is free of camera shake") is None
    assert fs.parse_cost("Free-range chicken runs across field") is None
    assert fs.parse_cost("Click here | Get it free") is None
    assert fs.parse_cost("Scene: free bird") is None
    assert fs.parse_cost("Độ dài 6 giây\nFree (0 credits)") == 0
    assert fs.parse_cost("Độ dài 8 giây · Miễn phí") == 0
    assert fs.parse_cost("Veo 3.1 - Lite • Free (0 credits)") == 0
    assert fs.parse_cost("Thao tác tạo miễn phí") == 0
    assert fs.parse_cost("Việc tạo miễn phí.") == 0
    assert fs.parse_cost("Tạo video miễn phí!") == 0
    assert fs.parse_cost("Video generation is free.") == 0
    assert fs.parse_cost("Tạo miễn phí!") == 0
    assert fs.parse_cost("Generating is free") == 0

    class _BoundedSliderPage(_UltraComposer):
        def __init__(self):
            super().__init__(priority="relaxed", res="720p", count="x1", lang="en")
            self.dur = 4
            self.keys: list[str] = []
            self.seen_scripts: list[str] = []

        async def _press(self, key: str):
            self.keys.append(key)
            if key == "Escape":
                self.menu = False
            elif key == "ArrowRight":
                self.dur = min(8, self.dur + 1)
            elif key == "Home":
                self.dur = 4

        def elements(self, sel: str):
            if sel.startswith("input[type=range]"):
                return [_El("", attrs={"min": "4", "max": "8"})] if self.menu else []
            return super().elements(sel)

        async def evaluate(self, script: str, *args):
            self.seen_scripts.append(script)
            return await super().evaluate(script, *args)

    p = _BoundedSliderPage()
    rec: dict = {}
    err = asyncio.run(
        fs._set_composer_settings(
            p, "Veo 3.1 - Lite", 6, rec,
            expected_credits=0, mode="Video", resolution="720p", submode="Khung hình", priority="relaxed",
        )
    )
    assert err is None
    assert p.dur == 6
    assert p.keys.count("ArrowRight") == 2  # 6 - min(4) = 2, NOT 6 - 3 = 3!
    assert fs.JS_SETTINGS_TEXT in p.seen_scripts
    assert all("document.body.innerText" not in s for s in p.seen_scripts)

    err_oob = asyncio.run(
        fs._set_composer_settings(p, "Veo 3.1 - Lite", 3, {}, expected_credits=0)
    )
    assert err_oob == "SETTINGS_NOT_SET duration 3 s outside 4-8"


def _has_node() -> bool:
    import shutil
    return shutil.which("node") is not None


@pytest.mark.skipif(not _has_node(), reason="node runtime not available")
def test_js_settings_text_runs_in_node_against_realistic_doms():
    """Execute actual JS_SETTINGS_TEXT in Node against stub DOMs (Radix portal + inline + banners)."""
    import json
    import subprocess

    harness = r"""
const jsSrc = process.argv[1];
const mode = process.argv[2];
function makeNode(tag, attrs = {}, ownText = '', visible = true) {
  const node = {
    tagName: tag.toUpperCase(),
    attrs,
    children: [],
    parentElement: null,
    _ownText: ownText,
    _visible: visible,
    append(...kids) {
      for (const k of kids) { k.parentElement = this; this.children.push(k); }
      return this;
    },
    getBoundingClientRect() {
      return this._visible ? { x: 10, y: 10, width: 120, height: 32 } : { x: 0, y: 0, width: 0, height: 0 };
    },
    matches(selStr) {
      return selStr.split(',').map(s => s.trim()).some(s => {
        if (s === 'textarea') return this.tagName === 'TEXTAREA';
        if (s === '.flow-grid-tile-container') return (this.attrs.class || '').split(/\s+/).includes('flow-grid-tile-container');
        if (s === '[contenteditable="true"]') return this.attrs.contenteditable === 'true';
        if (s === '[data-radix-popper-content-wrapper]') return 'data-radix-popper-content-wrapper' in this.attrs;
        if (s === '[role=dialog]') return this.attrs.role === 'dialog';
        if (s === '[role=menu]') return this.attrs.role === 'menu';
        if (s === '[role=slider]') return this.attrs.role === 'slider';
        if (s === 'input[type=range]') return this.tagName === 'INPUT' && this.attrs.type === 'range';
        if (s === 'button[role=radio]') return this.tagName === 'BUTTON' && this.attrs.role === 'radio';
        return false;
      });
    },
    closest(selStr) {
      let cur = this;
      while (cur) { if (cur.matches(selStr)) return cur; cur = cur.parentElement; }
      return null;
    },
    querySelectorAll(selStr) {
      const out = [];
      const walk = (n) => {
        for (const c of n.children) { if (c.matches(selStr)) out.push(c); walk(c); }
      };
      walk(this);
      return out;
    },
    querySelector(selStr) { return this.querySelectorAll(selStr)[0] || null; },
    get innerText() {
      const chunks = [];
      if (this._ownText) chunks.push(this._ownText);
      for (const c of this.children) { const t = c.innerText; if (t) chunks.push(t); }
      return chunks.join('\n');
    }
  };
  return node;
}

const body = makeNode('body');
if (mode === 'radix_portal') {
  const header = makeNode('header').append(
    makeNode('div', { role: 'menu' }, 'Nav Home\nGet it free'),
    makeNode('button', { role: 'radio' }, 'Dark Mode')
  );
  const composer = makeNode('div', { class: 'composer' }).append(
    makeNode('div', { contenteditable: 'true' }, 'A free dog runs'),
    makeNode('div', { class: 'flow-grid-tile-container' }, 'Get 2 months free!')
  );
  const popper = makeNode('div', { 'data-radix-popper-content-wrapper': '' }).append(
    makeNode('div', { role: 'dialog' }).append(
      makeNode('button', { role: 'radio' }, 'Veo 3.1 - Lite'),
      makeNode('input', { type: 'range', min: '4', max: '8' }),
      makeNode('span', {}, 'Độ dài 6 giây · Miễn phí')
    )
  );
  body.append(header, composer, popper);
} else {
  const shared = makeNode('div', { class: 'composer-bar' }).append(
    makeNode('div', { contenteditable: 'true' }, 'This shot is free of camera shake'),
    makeNode('div', { class: 'settings-row' }).append(
      makeNode('input', { type: 'range', min: '4', max: '8' }),
      makeNode('span', {}, 'Độ dài 8 giây · Miễn phí')
    )
  );
  body.append(shared);
}
global.document = { body, querySelectorAll: s => body.querySelectorAll(s) };
global.getComputedStyle = () => ({ visibility: 'visible' });
const fn = eval('(' + jsSrc + ')');
process.stdout.write(JSON.stringify(fn()));
"""
    r_portal = subprocess.run(
        ["node", "-e", harness, fs.JS_SETTINGS_TEXT, "radix_portal"],
        capture_output=True, text=True, check=True,
    )
    txt_portal = json.loads(r_portal.stdout)
    assert "Nav Home" not in txt_portal
    assert "Dark Mode" not in txt_portal
    assert "A free dog runs" not in txt_portal
    assert "Get 2 months free" not in txt_portal
    assert fs.parse_duration_s(txt_portal) == 6
    assert fs.parse_cost(txt_portal) == 0

    r_inline = subprocess.run(
        ["node", "-e", harness, fs.JS_SETTINGS_TEXT, "inline"],
        capture_output=True, text=True, check=True,
    )
    txt_inline = json.loads(r_inline.stdout)
    assert "camera shake" not in txt_inline
    assert fs.parse_duration_s(txt_inline) == 8
    assert fs.parse_cost(txt_inline) == 0


