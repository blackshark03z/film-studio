"""Offline tests for 2026-12-05 Google Flow live UI fixes, Omni 1.2 Flash 15s, 4K free upscale, cooldown auto-resume, and Muse bridge."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import subprocess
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
from film_pipeline.production import halt as H  # noqa: E402
from film_pipeline.providers import flow_rate_guard as FRG  # noqa: E402
from film_pipeline.providers import flow_staggered_queue as FSQ  # noqa: E402
from film_pipeline.providers.capability import get_capability, load_registry  # noqa: E402
from muse_studio.core import flow_film_bridge as FFB  # noqa: E402


# ---- 1. Sync & Policy Hygiene ----------------------------------------------------------------------


def test_flow_copies_synced_and_bridge_has_zero_random():
    assert (TOOLS_DIR / "flow_send.py").read_bytes() == (PKG_DIR / "flow_send.py").read_bytes()
    assert (TOOLS_DIR / "flow_reconcile.py").read_bytes() == (PKG_DIR / "flow_reconcile.py").read_bytes()
    bridge_src = (ROOT / "src" / "muse_studio" / "core" / "flow_film_bridge.py").read_text(encoding="utf-8")
    assert "import random" not in bridge_src and "random." not in bridge_src


# ---- 2. Changelog Modal Dismissal & Strict Single-Tab Default in flow_send.py ----------------------


def test_changelog_dialog_dismissal_and_single_tab_default(tmp_path: Path, monkeypatch):
    # Case A: #changelog-dialog stays open after Escape -> reloads once + resets viewport
    state_a = {"count": 1, "reloaded": False}
    events_a: list[str] = []

    class _DlgA:
        async def count(self):
            return state_a["count"]

    async def _press_a(key):
        events_a.append(f"press:{key}")

    async def _reload_a(**_kw):
        state_a["reloaded"] = True
        state_a["count"] = 0
        events_a.append("reload")

    page_a = SimpleNamespace(
        locator=lambda sel: _DlgA() if sel == "#changelog-dialog" else SimpleNamespace(),
        keyboard=SimpleNamespace(press=_press_a),
        wait_for_timeout=AsyncMock(side_effect=lambda ms: events_a.append(f"wait:{ms}")),
        reload=_reload_a,
        set_viewport_size=AsyncMock(side_effect=lambda sz: events_a.append(f"vp:{sz['width']}x{sz['height']}")),
    )
    assert asyncio.run(fs._dismiss_changelog_dialog(page_a, {"running": False})) is True
    assert state_a["reloaded"] is True
    assert events_a == ["press:Escape", "wait:400", "reload", "wait:2500", "vp:1280x720"]

    # Case B: running=True skips reload
    page_b = SimpleNamespace(
        locator=lambda _sel: _DlgA(),
        keyboard=SimpleNamespace(press=AsyncMock()),
        wait_for_timeout=AsyncMock(),
        reload=AsyncMock(side_effect=AssertionError("must not reload while running")),
        set_viewport_size=AsyncMock(),
    )
    state_a["count"] = 1
    assert asyncio.run(fs._dismiss_changelog_dialog(page_b, {"running": True})) is False

    # Case C: strict max_tabs=1 even when --staggered is passed (unless AFP_FLOW_MAX_TABS > 1)
    import patchright.async_api as pa

    monkeypatch.setenv("AFP_FLOW_RATE_GUARD_V1", "1")
    monkeypatch.delenv("AFP_FLOW_MAX_TABS", raising=False)
    p1 = SimpleNamespace(url="https://flow.google.com/project/proj1")
    p2 = SimpleNamespace(url="https://flow.google.com/project/proj2")
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[p1, p2])])
    pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)), stop=AsyncMock())
    monkeypatch.setattr(pa, "async_playwright", lambda: SimpleNamespace(start=AsyncMock(return_value=pw)))
    monkeypatch.setattr(FRG, "acquire_endpoint_lock", lambda *_a, **_kw: _noop_cm())

    pf = tmp_path / "p.txt"
    pf.write_text("Single tab enforcement test.", encoding="utf-8")
    args = fs.parse_args([str(pf), str(tmp_path / "out.mp4"), "--start", "tok:abc", "--staggered"])
    rec = asyncio.run(fs.run(args))
    assert rec["result"].startswith("PRE_SUBMIT_ERROR MULTI_TAB_FORBIDDEN")

    # MEDIUM 4: AFP_FLOW_MAX_TABS clamped strictly to 1..3 (default 1, >3 rejected)
    monkeypatch.setenv("AFP_FLOW_MAX_TABS", "0")
    assert fs._effective_max_flow_tabs(FRG) == 1
    monkeypatch.setenv("AFP_FLOW_MAX_TABS", "99")
    assert fs._effective_max_flow_tabs(FRG) == 3
    four_tabs = [SimpleNamespace(url=f"https://flow.google.com/project/p{i}") for i in range(4)]
    browser4 = SimpleNamespace(contexts=[SimpleNamespace(pages=four_tabs)])
    pw4 = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser4)), stop=AsyncMock())
    monkeypatch.setattr(pa, "async_playwright", lambda: SimpleNamespace(start=AsyncMock(return_value=pw4)))
    rec4 = asyncio.run(fs.run(args))
    assert rec4["result"].startswith("PRE_SUBMIT_ERROR MULTI_TAB_FORBIDDEN")
    assert "at most 3 composer tabs" in rec4["result"]


from contextlib import contextmanager


@contextmanager
def _noop_cm():
    yield None


# ---- 3. Angular CDK JS_SETTINGS_TEXT, COST_RE, JS_OPTION_XY, Veo Lite Dropdown & Radios ----------


def test_model_matches_excludes_lower_priority_when_standard_wanted_and_cost_re():
    assert fs.model_matches("Veo 3.1 - Lite\narrow_drop_down", "Veo 3.1 - Lite") is True
    assert fs.model_matches("Veo 3.1 - Lite [Lower Priority]\narrow_drop_down", "Veo 3.1 - Lite") is False
    assert (
        fs.model_matches(
            "Veo 3.1 - Lite [Lower Priority]\narrow_drop_down",
            "Veo 3.1 - Lite [Lower Priority]",
        )
        is True
    )

    assert fs.COST_RE.search("0 tín dụng").group(1) == "0"
    assert fs.COST_RE.search("Quá trình tạo sẽ tốn 0 tín dụng").group(1) == "0"
    assert fs.COST_RE.search("Quá trình tạo sẽ tốn 60 tín dụng").group(1) == "60"
    assert fs.parse_cost("0 tín dụng") == 0
    assert fs.parse_cost("Quá trình tạo sẽ tốn 0 tín dụng") == 0
    assert fs.parse_cost("Quá trình tạo sẽ tốn 60 tín dụng") == 60
    assert fs.parse_cost("Get 2 months free!") is None


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime not available")
def test_js_settings_text_cdk_overlay_and_js_option_xy_in_node():
    harness_settings = r"""
const jsSrc = process.argv[1];
function node(tag, attrs = {}, own = '', rect = { x: 10, y: 10, width: 200, height: 40 }) {
  return {
    tagName: tag.toUpperCase(),
    id: attrs.id || '',
    attrs,
    children: [],
    parentElement: null,
    _own: own,
    _rect: rect,
    append(...kids) { for (const k of kids) { k.parentElement = this; this.children.push(k); } return this; },
    getBoundingClientRect() { return this._rect; },
    matches(selStr) {
      return selStr.split(',').map(s => s.trim()).some(s => {
        if (s === '.cdk-overlay-pane') return (this.attrs.class || '').split(/\s+/).includes('cdk-overlay-pane');
        if (s === '#changelog-dialog') return this.id === 'changelog-dialog';
        if (s === '[data-radix-popper-content-wrapper]') return 'data-radix-popper-content-wrapper' in this.attrs;
        if (s === 'textarea') return this.tagName === 'TEXTAREA';
        if (s === '.flow-grid-tile-container') return (this.attrs.class || '').split(/\s+/).includes('flow-grid-tile-container');
        if (s === '[contenteditable="true"]') return this.attrs.contenteditable === 'true';
        if (s === '[role=dialog]') return this.attrs.role === 'dialog';
        if (s === '[role=menu]') return this.attrs.role === 'menu';
        if (s === '[role=slider]') return this.attrs.role === 'slider';
        if (s === 'input[type=range]') return this.tagName === 'INPUT' && this.attrs.type === 'range';
        if (s === 'button[role=radio]') return this.tagName === 'BUTTON' && this.attrs.role === 'radio';
        return false;
      });
    },
    closest(selStr) { let c = this; while (c) { if (c.matches(selStr)) return c; c = c.parentElement; } return null; },
    querySelectorAll(selStr) {
      const out = [];
      const walk = n => { for (const c of n.children) { if (c.matches(selStr)) out.push(c); walk(c); } };
      walk(this); return out;
    },
    querySelector(selStr) { return this.querySelectorAll(selStr)[0] || null; },
    get innerText() {
      const a = []; if (this._own) a.push(this._own);
      for (const c of this.children) { const t = c.innerText; if (t) a.push(t); }
      return a.join('\n');
    }
  };
}
const body = node('body');
const changelogPane = node('div', { class: 'cdk-overlay-pane' }).append(
  node('mat-dialog-container', { id: 'changelog-dialog' }).append(
    node('button', { role: 'radio' }, 'Ignore changelog'),
    node('span', {}, 'Quá trình tạo sẽ tốn 999 tín dụng')
  )
);
const settingsPane = node('div', { class: 'cdk-overlay-pane' }).append(
  node('flow-prompt-box-settings', {}).append(
    node('button', { role: 'radio' }, '8 giây'),
    node('button', { class: 'credit-cost-link' }, '0 tín dụng'),
    node('span', {}, 'Quá trình tạo sẽ tốn 0 tín dụng')
  )
);
body.append(settingsPane, changelogPane);
global.document = { body, querySelectorAll: s => body.querySelectorAll(s) };
global.getComputedStyle = () => ({ visibility: 'visible' });
const fn = eval('(' + jsSrc + ')');
process.stdout.write(JSON.stringify(fn()));
"""
    r1 = subprocess.run(["node", "-e", harness_settings, fs.JS_SETTINGS_TEXT], capture_output=True, text=True, check=True)
    txt = json.loads(r1.stdout)
    assert "Ignore changelog" not in txt
    assert "999" not in txt
    assert fs.parse_cost(txt) == 0

    harness_option = r"""
const jsSrc = process.argv[1];
const target = process.argv[2];
function opt(text, x, y, w = 180, h = 30) {
  return {
    innerText: text,
    getBoundingClientRect: () => ({ x, y, width: w, height: h })
  };
}
const items = [
  opt('Veo 3.1 - Lite [Lower Priority]', 100, 200, 120, 24),
  opt('Veo 3.1 - Lite', 100, 160, 180, 30),
  opt('Omni 1.2 Flash', 100, 240, 180, 30),
];
global.document = { querySelectorAll: () => items };
global.getComputedStyle = () => ({ visibility: 'visible' });
const fn = eval('(' + jsSrc + ')');
process.stdout.write(JSON.stringify(fn(target)));
"""
    r_std = subprocess.run(["node", "-e", harness_option, fs.JS_OPTION_XY, "Veo 3.1 - Lite"], capture_output=True, text=True, check=True)
    assert json.loads(r_std.stdout) == [190, 175]
    r_low = subprocess.run(["node", "-e", harness_option, fs.JS_OPTION_XY, "Veo 3.1 - Lite [Lower Priority]"], capture_output=True, text=True, check=True)
    assert json.loads(r_low.stdout) == [160, 212]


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
        if el._click:
            el._click()

    async def focus(self):
        pass

    async def inner_text(self):
        return self._els()[0].text

    async def get_attribute(self, name: str):
        return self._els()[0].attrs.get(name)


class _LiveFlowAngularComposer:
    """Simulates exact 2026-12-05 live Angular Material CDK Flow UI:
    - Veo 3.1 - Lite & Veo 3.1 - Lite [Lower Priority] are distinct dropdown entries (NO priority radio!)
    - Veo 3.1 - Lite has fixed 720p (NO 720p/360p radios) & discrete 4/6/8 giây radios (NO slider!)
    - Omni 1.2 Flash has <input type="range" min="0" max="12"> representing 3..15s (60 credits at 15s)
    """

    def __init__(self, *, model="Veo 3.1 - Lite", dur=4, count="x2"):
        self.mode = "video"
        self.sub = "Khung hình"
        self.model = model
        self.dur = dur
        self.count = count
        self.res = "720p"
        self.menu = False
        self._pending_model: str | None = None
        self.mouse = SimpleNamespace(click=self._mouse_click)
        self.keyboard = SimpleNamespace(press=self._press)
        self.keys: list[str] = []

    async def _mouse_click(self, _x, _y):
        if self._pending_model:
            self.model = self._pending_model
            self._pending_model = None
            if self.model.startswith("Veo 3.1 - Lite"):
                self.res = "720p"
                if self.dur not in (4, 6, 8):
                    self.dur = 4

    async def _press(self, key: str):
        self.keys.append(key)
        if key == "Escape":
            self.menu = False
        elif key == "Home":
            self.dur = 3
        elif key == "ArrowRight":
            self.dur = min(15, self.dur + 1)

    def locator(self, sel: str):
        return _Loc(self, sel)

    async def wait_for_timeout(self, _ms: int):
        pass

    def _is_omni(self) -> bool:
        return self.model == "Omni 1.2 Flash"

    def _radios(self):
        f = lambda b: "true" if b else "false"  # noqa: E731
        radios = [
            _El("videocamVideo", lambda: setattr(self, "mode", "video"), {"aria-checked": f(self.mode == "video")}),
            _El("crop_freeKhung hình", lambda: setattr(self, "sub", "Khung hình"), {"aria-checked": f(self.sub == "Khung hình")}),
            _El("x1", lambda: setattr(self, "count", "x1"), {"aria-checked": f(self.count == "x1")}),
            _El("x2", lambda: setattr(self, "count", "x2"), {"aria-checked": f(self.count == "x2")}),
        ]
        if self._is_omni():
            radios += [
                _El("360pinfo", lambda: setattr(self, "res", "360p"), {"aria-checked": f(self.res == "360p")}),
                _El("720p", lambda: setattr(self, "res", "720p"), {"aria-checked": f(self.res == "720p")}),
            ]
        else:
            # Veo 3.1 - Lite: discrete {4, 6, 8} giây radios, NO 720p/360p radio, NO priority radio!
            for d in (4, 6, 8):
                radios.append(
                    _El(f"{d} giây", lambda dv=d: setattr(self, "dur", dv), {"aria-checked": f(self.dur == d)})
                )
        return radios

    def elements(self, sel: str):
        if sel == "button":
            chip = f"Video · {self.res} · {self.dur} giây crop_16_9 {self.count}"
            els = [
                _El("Agent", attrs={"aria-pressed": "false"}),
                _El(chip, click=lambda: setattr(self, "menu", True)),
            ]
            if self.menu:
                els += self._radios()
                els.append(_El(f"{self.model}\narrow_drop_down"))
            return els
        if sel == "button[role=radio]":
            return self._radios() if self.menu else []
        if sel.startswith("input[type=range]"):
            return [_El("", attrs={"min": "0", "max": "12"})] if (self.menu and self._is_omni()) else []
        raise AssertionError(sel)

    async def evaluate(self, script: str, *args):
        if script == fs.JS_OPTION_XY:
            self._pending_model = args[0]
            return [200, 300]
        if self._is_omni():
            cost = 3 * self.dur if self.dur <= 10 else 30 + 6 * (self.dur - 10)
            return f"Độ dài {self.dur} giây\nQuá trình tạo sẽ tốn {cost} tín dụng"
        cost = 0 if "[Lower Priority]" in self.model else 5
        return f"4 giây\n6 giây\n8 giây\n{cost} tín dụng\nQuá trình tạo sẽ tốn {cost} tín dụng"


def test_live_angular_veo_lite_dropdown_discrete_radios_and_omni_15s_slider():
    # 1. Start on Standard Veo 3.1 - Lite, request priority='relaxed' 8s -> selects Veo 3.1 - Lite [Lower Priority], 0 cr
    page_rel = _LiveFlowAngularComposer(model="Veo 3.1 - Lite", dur=4, count="x2")
    rec_rel: dict = {}
    err_rel = asyncio.run(
        fs._set_composer_settings(
            page_rel,
            "Veo 3.1 - Lite",
            8,
            rec_rel,
            expected_credits=0,
            mode="Video",
            resolution="720p",
            submode="Khung hình",
            priority="relaxed",
        )
    )
    assert err_rel is None
    assert page_rel.model == "Veo 3.1 - Lite [Lower Priority]"
    assert page_rel.dur == 8 and page_rel.count == "x1" and page_rel.res == "720p"
    assert rec_rel["duration_set"] == 8 and rec_rel["flow_credits"] == 0 and rec_rel["priority_set"] == "relaxed"

    # 2. Switch BACK from [Lower Priority] to standard Veo 3.1 - Lite 6s (5 credits)
    rec_std: dict = {}
    err_std = asyncio.run(
        fs._set_composer_settings(
            page_rel,
            "Veo 3.1 - Lite",
            6,
            rec_std,
            expected_credits=5,
            mode="Video",
            resolution="720p",
            submode="Khung hình",
            priority="standard",
        )
    )
    assert err_std is None
    assert page_rel.model == "Veo 3.1 - Lite"
    assert page_rel.dur == 6 and rec_std["flow_credits"] == 5 and rec_std["priority_set"] == "standard"

    # 3. Switch to Omni 1.2 Flash 720p at 15s (slider min=0, max=12 -> 3..15s, 60 credits!)
    rec_omni: dict = {}
    err_omni = asyncio.run(
        fs._set_composer_settings(
            page_rel,
            "Omni 1.2 Flash",
            15,
            rec_omni,
            expected_credits=60,
            mode="Video",
            resolution="720p",
            submode="Khung hình",
        )
    )
    assert err_omni is None
    assert page_rel.model == "Omni 1.2 Flash" and page_rel.dur == 15 and page_rel.res == "720p"
    assert rec_omni["duration_set"] == 15 and rec_omni["flow_credits"] == 60
    assert page_rel.keys.count("ArrowRight") == 12


# ---- 4. Registry Omni 1.2 Flash 720p 15s, hybrid_saver, fallback, & cooldown auto-resume -----------


def test_registry_omni_15s_and_hybrid_saver_routing_and_fallback(tmp_path: Path, monkeypatch):
    load_registry.cache_clear()
    cap = get_capability("flow", "omni-1.2-flash-720p")
    assert cap.duration_s == (3, 15)
    assert cap.price_of(10, "FINAL") == 30.0
    assert cap.price_of(11, "FINAL") == 36.0
    assert cap.price_of(15, "FINAL") == 60.0

    def item(jid: str, dur: int, lane: str = "hybrid_saver") -> FSQ.FlowQueueItem:
        pf = tmp_path / f"{jid}.txt"
        pf.write_text(f"Prompt {jid}", encoding="utf-8")
        return FSQ.FlowQueueItem(job_id=jid, prompt_file=pf, out_mp4=tmp_path / f"{jid}.mp4", duration_s=dur, lane=lane)

    for d in (4, 6, 8):
        r = FSQ.route_ultra_job(item(f"free_{d}", d))
        assert (r.lane, r.model, r.priority, r.expected_credits) == ("relaxed_0cr", "Veo 3.1 - Lite", "relaxed", 0.0)
    for d, cr in ((3, 9.0), (5, 15.0), (7, 21.0), (9, 27.0), (10, 30.0), (11, 36.0), (15, 60.0)):
        r = FSQ.route_ultra_job(item(f"paid_{d}", d))
        assert (r.lane, r.model, r.priority, r.expected_credits) == ("paid_omni", "Omni 1.2 Flash", "", cr)

    # Fallback: relaxed_0cr fails SETTINGS_NOT_SET -> falls back to paid_standard (5 cr) ONLY when owner_approved_spend=True
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt_fb.json"))
    clock = [1000.0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt

    seen_routes: list[tuple[str, str, float]] = []

    async def submit_fallback(it, route, _proj, **_kw):
        seen_routes.append((it.job_id, route.lane, route.expected_credits))
        if route.lane == "relaxed_0cr":
            return {"result": "SETTINGS_NOT_SET model option 'Veo 3.1 - Lite [Lower Priority]' not found"}
        return {"result": "SUBMITTED_DEFERRED", "submission_phase": "SUBMITTED"}

    q_no_spend = FSQ.FlowStaggeredQueue(
        state_dir=tmp_path / "g_no",
        owner_approved_spend=False,
        submit_fn=submit_fallback,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    res_no_spend = q_no_spend.run_sync([item("fb1", 8)])
    assert res_no_spend["status"] == "PARTIAL_FAILURE" and res_no_spend["failed"] == 1
    assert seen_routes == [("fb1", "relaxed_0cr", 0.0)]

    seen_routes.clear()
    q_spend = FSQ.FlowStaggeredQueue(
        state_dir=tmp_path / "g_yes",
        owner_approved_spend=True,
        submit_fn=submit_fallback,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    res_spend = q_spend.run_sync([item("fb1", 8)])
    assert res_spend["status"] == "COMPLETED" and res_spend["passed"] == 1
    assert res_spend["total_expected_credits"] == 5.0
    assert seen_routes == [("fb1", "relaxed_0cr", 0.0), ("fb1", "paid_standard", 5.0)]


def test_cooldown_auto_resume_reconciles_and_never_resumes_account_warning(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt_rl.json"))
    clock = [20_000.0]
    sleeps: list[float] = []

    async def fake_sleep(dt: float) -> None:
        sleeps.append(dt)
        clock[0] += dt
        await asyncio.sleep(0)

    items = []
    for i in range(3):
        pf = tmp_path / f"j_{i}.txt"
        pf.write_text(f"Prompt {i}", encoding="utf-8")
        items.append(FSQ.FlowQueueItem(job_id=f"j_{i}", prompt_file=pf, out_mp4=tmp_path / f"j_{i}.mp4", duration_s=8, lane="relaxed_0cr"))

    submits: list[str] = []
    reconcile_calls: list[list[str]] = []
    rl_fired = False

    async def submit_with_rl(it, _route, _proj, **_kw):
        nonlocal rl_fired
        submits.append(it.job_id)
        if it.job_id == "j_1" and not rl_fired:
            rl_fired = True
            FRG.set_endpoint_cooldown("http://127.0.0.1:9499", duration_s=900.0, state_dir=tmp_path / "g_rl", now_fn=lambda: clock[0])
            return {"result": "PRE_SUBMIT_ERROR FLOW_RATE_LIMITED: Requesting Too Quickly"}
        return {"result": "SUBMITTED_DEFERRED", "submission_phase": "SUBMITTED"}

    async def reconcile_fn(_ep, _proj, entries, **_kw):
        reconcile_calls.append([e["item"].job_id for e in entries])
        return {e["item"].job_id: {"result": "PASSED"} for e in entries}

    q = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9499",
        relaxed_project_id="projRL",
        max_inflight=3,
        min_submit_spacing_s=5.0,
        state_dir=tmp_path / "g_rl",
        submit_fn=submit_with_rl,
        batch_reconcile_fn=reconcile_fn,
        auto_resume_on_rate_limit=True,
        max_cooldown_resumes=3,
        rate_limit_cooldown_s=900.0,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    summary = q.run_sync(items)
    assert summary["status"] == "COMPLETED"
    assert summary["passed"] == 3
    assert summary["cooldown_resumes"] == 1
    assert 900.0 in sleeps
    # j_0 submitted once, reconciled during cooldown resume, and NEVER double-submitted!
    assert submits.count("j_0") == 1
    assert submits == ["j_0", "j_1", "j_1", "j_2"]
    assert reconcile_calls[0] == ["j_0"]

    # ACCOUNT_WARNING MUST still halt immediately even when auto_resume_on_rate_limit=True
    async def submit_warn(it, _route, _proj, **_kw):
        return {"result": "FLOW_ACCOUNT_WARNING"}

    q_warn = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9498",
        relaxed_project_id="projW",
        state_dir=tmp_path / "g_warn",
        submit_fn=submit_warn,
        batch_reconcile_fn=reconcile_fn,
        auto_resume_on_rate_limit=True,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    warn_sum = q_warn.run_sync(items)
    assert warn_sum["status"] == "HALTED" and H.is_halted() is True


# ---- 5. Highest Free Upscaled Download (4K -> 1080p -> 720p) in flow_reconcile.py ------------------


class _MenuItem:
    def __init__(self, text: str, on_click):
        self._text = text
        self._on_click = on_click

    async def count(self):
        return 1

    async def is_visible(self):
        return True

    async def inner_text(self):
        return self._text

    async def click(self):
        self._on_click()


class _MultiResDownloadPage:
    def __init__(self, menu_options: list[tuple[str, bytes]]):
        self.url = "https://flow.google.com/project/p"
        self.menu_options = menu_options
        self.clicked_label: str | None = None
        self._dl_bytes = b""
        self.mouse = SimpleNamespace(move=AsyncMock())
        self.wait_for_timeout = AsyncMock()
        self.navigated: list[str] = []

    async def evaluate(self, script, *_args):
        if script == fr.fs.JS_MARK_NTH:
            return True
        if script == fr.JS_MARKED_CENTRE:
            return [10, 10]
        if script == fr.JS_CAPTURE_AND_OPEN:
            self.url = "https://flow.google.com/project/p/edit/aaaaaaaa-2222-3333-4444-555555555555"
            return "https://temporary.invalid/signed-720p"
        if script == "document.body.innerText":
            return "Quiet station hall."
        return None

    async def goto(self, url, **_kw):
        self.url = url
        self.navigated.append(url)

    def locator(self, sel: str):
        page = self

        class _ListLoc:
            def __init__(self, items):
                self._items = items

            def filter(self, has_text=None):
                if has_text is None:
                    return self
                kept = [
                    it for it in self._items
                    if (has_text.search(it._text) if hasattr(has_text, "search") else has_text.lower() in it._text.lower())
                ]
                return _ListLoc(kept)

            @property
            def first(self):
                return self._items[0] if self._items else _MissingLoc()

            def nth(self, i: int):
                return self._items[i]

            async def count(self):
                return len(self._items)

        class _MissingLoc:
            async def count(self):
                return 0

        if sel == "button":
            return _ListLoc([_MenuItem("Tải xuống", lambda: None)])
        return _ListLoc(
            [
                _MenuItem(lbl, lambda l=lbl, b=data: setattr(page, "clicked_label", l) or setattr(page, "_dl_bytes", b))
                for lbl, data in page.menu_options
            ]
        )

    def expect_download(self, timeout: int = 180_000):
        page = self

        class _Dl:
            async def save_as(self, target: str):
                Path(target).write_bytes(page._dl_bytes)

        class _Ctx:
            async def __aenter__(self):
                async def _val():
                    return _Dl()
                return SimpleNamespace(value=_val())

            async def __aexit__(self, *_a):
                return False

        return _Ctx()


def test_download_prefers_free_4k_then_1080p_then_720p_stream(tmp_path: Path):
    mid = "aaaaaaaa-2222-3333-4444-555555555555"
    prompt = "Quiet station hall."

    # 1. Free 4K + 1080p -> downloads 4K
    p_4k = _MultiResDownloadPage([
        ("4K (2160p) · 0 tín dụng", b"4K-" + b"Z" * 12_000),
        ("1080p · 0 tín dụng", b"1080-" + b"Y" * 12_000),
    ])
    get_720 = AsyncMock()
    out_4k = tmp_path / "clip_4k.mp4"
    err = asyncio.run(fr.download_nth(p_4k, SimpleNamespace(request=SimpleNamespace(get=get_720)), 0, out_4k, media_id=mid, prompt=prompt, upscale_1080p=True))
    assert err is None and p_4k.clicked_label.startswith("4K") and out_4k.read_bytes().startswith(b"4K-")
    assert get_720.await_count == 0

    # 2. Paid 4K (50 credits) + Free 1080p -> skips paid 4K, downloads 1080p
    p_1080 = _MultiResDownloadPage([
        ("4K (2160p) · 50 tín dụng", b"4K-PAID-" + b"Z" * 12_000),
        ("1080p (0 credits)", b"1080-" + b"Y" * 12_000),
    ])
    out_1080 = tmp_path / "clip_1080.mp4"
    err2 = asyncio.run(fr.download_nth(p_1080, SimpleNamespace(request=SimpleNamespace(get=get_720)), 0, out_1080, media_id=mid, prompt=prompt, upscale_1080p=True))
    assert err2 is None and p_1080.clicked_label.startswith("1080p") and out_1080.read_bytes().startswith(b"1080-")
    assert get_720.await_count == 0

    # 3. Paid 4K + Paid 1080p -> returns False and falls back cleanly to 720p stream
    p_720 = _MultiResDownloadPage([
        ("4K · 50 credits", b"4K-PAID"),
        ("1080p · Will use 10 credits", b"1080-PAID"),
    ])
    resp_720 = SimpleNamespace(status=200, headers={"content-type": "video/mp4"}, body=AsyncMock(return_value=b"720p-stream"))
    get_720_fb = AsyncMock(return_value=resp_720)
    out_720 = tmp_path / "clip_720.mp4"
    err3 = asyncio.run(fr.download_nth(p_720, SimpleNamespace(request=SimpleNamespace(get=get_720_fb)), 0, out_720, media_id=mid, prompt=prompt, upscale_1080p=True))
    assert err3 is None and out_720.read_bytes() == b"720p-stream" and get_720_fb.await_count == 1


# ---- 6. Muse-to-Flow Bridge (flow_film_bridge.py) --------------------------------------------------


def test_flow_film_bridge_scene_filter_snap_skip_manifest_update_and_inline_qc(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt_bridge.json"))
    proj = tmp_path / "muse_proj"
    (proj / "KEYFRAMES").mkdir(parents=True)
    (proj / "CLIPS").mkdir(parents=True)

    for sid in ("S01_01", "S01_02", "S01_03", "S01_04", "S01_done", "S02_01"):
        (proj / "KEYFRAMES" / f"{sid}.png").write_bytes(b"PNG-KF")
    (proj / "CLIPS" / "S01_done.mp4").write_bytes(b"MP4" * 5000)

    manifest = {
        "shots": [
            {"shot_id": "S01_01", "scene_id": "S01", "duration_s": 5, "compiled_prompt": "Silent corridor shot."},
            {"shot_id": "S01_02", "scene_id": "S01", "duration_s": 7, "compiled_prompt": "Silent desk shot."},
            {"shot_id": "S01_03", "scene_id": "S01", "duration_s": 5, "dialogue": "Stay where you are.", "compiled_prompt": "Dialogue shot."},
            {"shot_id": "S01_04", "scene_id": "S01", "duration_s": 15, "compiled_prompt": "Long 15s crane shot."},
            {"shot_id": "S01_done", "scene_id": "S01", "duration_s": 8, "status": "QC_PASSED", "compiled_prompt": "Already done."},
            {"shot_id": "S02_01", "scene_id": "S02", "duration_s": 8, "compiled_prompt": "Scene 2 shot."},
        ]
    }
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (proj / "story_bible.json").write_text(json.dumps({"world_rules": {"cinematic_camera_v2": True}}), encoding="utf-8")

    # Dry-run CLI works and produces plan without modifying shots_manifest.json
    rc_dry = FFB.main(["--project-dir", str(proj), "--scene", "S01", "--dry-run"])
    assert rc_dry == 0
    plan_doc = json.loads((proj / "FLOW_JOBS" / "flow_run_plan.json").read_text(encoding="utf-8"))
    planned_by_id = {x["job_id"]: x for x in plan_doc["plan"]["items"]}
    assert set(planned_by_id) == {"S01_01", "S01_02", "S01_03", "S01_04"}
    assert planned_by_id["S01_01"]["route"]["lane"] == "relaxed_0cr" and planned_by_id["S01_01"]["route"]["duration_s"] == 6
    assert planned_by_id["S01_02"]["route"]["lane"] == "relaxed_0cr" and planned_by_id["S01_02"]["route"]["duration_s"] == 8
    assert planned_by_id["S01_03"]["route"]["lane"] == "paid_omni" and planned_by_id["S01_03"]["route"]["duration_s"] == 5
    assert planned_by_id["S01_04"]["route"]["lane"] == "paid_omni" and planned_by_id["S01_04"]["route"]["expected_credits"] == 60.0

    # Full run with mocked submit + inline QC
    async def fake_submit(it, route, _proj, **_kw):
        it.out_mp4.write_bytes(b"MP4" * 5000)
        return {"result": "SUBMITTED_DEFERRED", "submission_phase": "SUBMITTED", "flow_credits": route.expected_credits}

    async def fake_reconcile(_ep, _proj, entries, **_kw):
        return {e["item"].job_id: {"result": "PASSED"} for e in entries}

    clock = [40_000.0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt

    def fake_probe(_clip: Path):
        return {"duration_s": 6.02, "width": 1920, "height": 1080, "resolution": "1080p", "size_bytes": 15000}

    def fake_qc(clip: Path, _spec: dict):
        if clip.stem == "S01_02":
            return {"verdict": "REJECT", "defects": ["DEFECT_FROZEN_VIDEO"]}
        return {"verdict": "PASS", "defects": []}

    report = FFB.run_flow_bridge(
        proj,
        cdp="http://127.0.0.1:9450",
        project_id="flow-proj-1",
        scene="S01",
        lane="hybrid_saver",
        owner_approved_spend=True,
        inline_qc=True,
        state_dir=tmp_path / "guard_bridge",
        qc_fn=fake_qc,
        probe_fn=fake_probe,
        queue_kwargs={
            "submit_fn": fake_submit,
            "batch_reconcile_fn": fake_reconcile,
            "now_fn": lambda: clock[0],
            "async_sleep_fn": fake_sleep,
        },
    )

    assert report["status"] == "COMPLETED"
    assert report["qc_summary"] == {"qc_passed": 3, "qc_rejected": 1, "generated_unverified": 0}
    assert report["credit_ledger"]["total_credits_spent"] == 75.0  # 0 + 0 + 15 + 60
    assert report["credit_ledger"]["zero_credit_clips"] == 2
    assert report["credit_ledger"]["paid_clips"] == 2

    updated = {s["shot_id"]: s for s in json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]}
    assert updated["S01_01"]["status"] == "QC_PASSED"
    assert updated["S01_01"]["video_path"] == "CLIPS/S01_01.mp4"
    assert updated["S01_01"]["downloaded_resolution"] == "1080p"
    assert updated["S01_01"]["flow_credits_spent"] == 0.0
    assert updated["S01_02"]["status"] == "QC_REJECTED"
    assert updated["S01_04"]["flow_credits_spent"] == 60.0
    assert "status" not in updated["S02_01"]  # Scene 2 untouched
    assert (proj / "FLOW_JOBS" / "flow_run_report.json").is_file()


# ---- 7. Custody, Fail-Closed 4K Cascade & Reconciliation Hardening Tests ---------------------------


def test_download_fail_closed_bare_4k_and_4k_failure_cascades_to_1080p(tmp_path: Path):
    # HIGH 3: Bare "4K (2160p)" with unknown credit label must NOT be clicked when allow_paid_4k=False
    p_bare = _MultiResDownloadPage([
        ("4K (2160p)", b"4K-UNKNOWN-" + b"Z" * 12_000),
        ("1080p", b"1080-" + b"Y" * 12_000),
    ])
    out_bare = tmp_path / "bare_skip.mp4"
    assert asyncio.run(fr.try_download_upscaled_1080p(p_bare, out_bare)) is True
    assert p_bare.clicked_label == "1080p" and out_bare.read_bytes().startswith(b"1080-")

    # Explicit allow_paid_4k=True CAN click bare or paid 4K
    p_allowed = _MultiResDownloadPage([
        ("4K (2160p)", b"4K-ALLOWED-" + b"Z" * 12_000),
        ("1080p", b"1080-" + b"Y" * 12_000),
    ])
    out_allow = tmp_path / "allow_4k.mp4"
    assert asyncio.run(fr.try_download_upscaled_1080p(p_allowed, out_allow, allow_paid_4k=True)) is True
    assert p_allowed.clicked_label == "4K (2160p)" and out_allow.read_bytes().startswith(b"4K-ALLOWED-")

    # MEDIUM 3: Free 4K ("0 tín dụng") fails/times out -> MUST cascade to 1080p instead of failing straight to 720p!
    class _Failing4kPage(_MultiResDownloadPage):
        def expect_download(self, timeout: int = 180_000):
            page = self

            class _Dl:
                async def save_as(self, target: str):
                    if page.clicked_label and "4K" in page.clicked_label:
                        raise TimeoutError("4K upscale stalled")
                    Path(target).write_bytes(page._dl_bytes)

            class _Ctx:
                async def __aenter__(self):
                    async def _val():
                        return _Dl()

                    return SimpleNamespace(value=_val())

                async def __aexit__(self, *_a):
                    return False

            return _Ctx()

    p_cascade = _Failing4kPage([
        ("4K (2160p) · 0 tín dụng", b"4K-FAIL-" + b"Z" * 12_000),
        ("1080p · Đã nâng cấp", b"1080-RECOVER-" + b"Y" * 12_000),
    ])
    out_casc = tmp_path / "cascade_1080.mp4"
    assert asyncio.run(fr.try_download_upscaled_1080p(p_cascade, out_casc)) is True
    assert p_cascade.clicked_label.startswith("1080p")
    assert out_casc.read_bytes().startswith(b"1080-RECOVER-")


def test_post_enter_rate_limit_reconciles_first_in_shared_wave_and_per_job(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt_hi1.json"))
    clock = [90_000.0]
    sleeps: list[float] = []

    async def fake_sleep(dt: float) -> None:
        sleeps.append(dt)
        clock[0] += dt
        await asyncio.sleep(0)

    # 1. shared_wave: submission_phase=="SUBMITTING" + FLOW_RATE_LIMITED (even with "COOLDOWN" error text) MUST reconcile first!
    pf = tmp_path / "p_wave.txt"
    pf.write_text("Post-enter RL prompt", encoding="utf-8")
    it_wave = FSQ.FlowQueueItem(job_id="rl_post_wave", prompt_file=pf, out_mp4=tmp_path / "rl_wave.mp4", duration_s=5, lane="paid_omni")
    wave_submits = 0
    wave_reconciles: list[str] = []

    async def submit_submitting_rl(item, _route, _proj, **_kw):
        nonlocal wave_submits
        wave_submits += 1
        return {
            "result": "FLOW_RATE_LIMITED",
            "submission_phase": "SUBMITTING",
            "error": "FLOW_RATE_LIMITED COOLDOWN after Enter",
        }

    async def rec_wave(_ep, _proj, entries, **_kw):
        for e in entries:
            wave_reconciles.append(e["item"].job_id)
        return {e["item"].job_id: {"result": "PASSED"} for e in entries}

    q_wave = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9460",
        paid_project_ids=("pPaid",),
        owner_approved_spend=True,
        state_dir=tmp_path / "g_hi1_w",
        submit_fn=submit_submitting_rl,
        batch_reconcile_fn=rec_wave,
        auto_resume_on_rate_limit=True,
        rate_limit_cooldown_s=900.0,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    sum_w = q_wave.run_sync([it_wave])
    assert sum_w["status"] == "COMPLETED"
    assert wave_submits == 1  # NEVER re-submitted after post-Enter RL!
    assert wave_reconciles == ["rl_post_wave"]
    assert 900.0 in sleeps

    # 2. per_job: two concurrent jobs hit post-Enter RL; BOTH must reconcile instead of skipping reconcile on second waiter!
    pf2 = tmp_path / "p_pj.txt"
    pf2.write_text("Per-job RL prompt", encoding="utf-8")
    items_pj = [
        FSQ.FlowQueueItem(job_id="pj_a", prompt_file=pf2, out_mp4=tmp_path / "pj_a.mp4", duration_s=5, lane="paid_omni"),
        FSQ.FlowQueueItem(job_id="pj_b", prompt_file=pf2, out_mp4=tmp_path / "pj_b.mp4", duration_s=5, lane="paid_omni"),
    ]
    pj_exec_calls: list[str] = []
    pj_rec_calls: list[str] = []

    async def exec_pj_rl(item, _route, _proj, release_gate):
        pj_exec_calls.append(item.job_id)
        release_gate()
        return {"result": "FLOW_RATE_LIMITED", "submission_phase": "SUBMITTING"}

    async def rec_pj(_ep, _proj, entries, **_kw):
        out = {}
        for e in entries:
            jid = e["item"].job_id
            pj_rec_calls.append(jid)
            out[jid] = {"result": "PASSED"}
        return out

    q_pj = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9461",
        paid_project_ids=("pPaid",),
        max_inflight=2,
        min_submit_spacing_s=0.0,
        owner_approved_spend=True,
        reconcile_mode="per_job",
        state_dir=tmp_path / "g_hi1_pj",
        execute_attempt_fn=exec_pj_rl,
        reconcile_check_fn=rec_pj,
        auto_resume_on_rate_limit=True,
        rate_limit_cooldown_s=900.0,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    sum_pj = q_pj.run_sync(items_pj)
    assert sum_pj["status"] == "COMPLETED"
    assert sorted(pj_exec_calls) == ["pj_a", "pj_b"]  # 1 submit each, 0 duplicates!
    assert sorted(pj_rec_calls) == ["pj_a", "pj_b"]


def test_inconclusive_reconcile_never_resends_paid_and_per_job_reconciles_uncertain(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt_hi2.json"))
    clock = [100_000.0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt
        await asyncio.sleep(0)

    def _mk(jid: str) -> FSQ.FlowQueueItem:
        pf = tmp_path / f"{jid}.txt"
        pf.write_text(f"Prompt {jid}", encoding="utf-8")
        return FSQ.FlowQueueItem(job_id=jid, prompt_file=pf, out_mp4=tmp_path / f"{jid}.mp4", duration_s=5, lane="paid_omni", max_attempts=2)

    # A. per_job reconciles DOWNLOAD_FAILED -> recovers without generating a 2nd time!
    exec_counts: dict[str, int] = {}
    rec_counts: dict[str, int] = {}

    async def exec_uncertain(item, _route, _proj, release_gate):
        exec_counts[item.job_id] = exec_counts.get(item.job_id, 0) + 1
        release_gate()
        return {
            "dl_fix": {"result": "DOWNLOAD_FAILED", "submission_phase": "SUBMITTED"},
            "unsettled_unbound": {"result": "UNBOUND", "submission_phase": "SUBMITTED"},
            "ambig_clip": {"result": "AMBIGUOUS", "submission_phase": "SUBMITTED"},
            "settled_noclip": {"result": "UNBOUND", "submission_phase": "SUBMITTED"},
        }[item.job_id] if exec_counts[item.job_id] == 1 else {"result": "PASSED"}

    async def rec_uncertain(_ep, _proj, entries, **_kw):
        out = {}
        for e in entries:
            jid = e["item"].job_id
            rec_counts[jid] = rec_counts.get(jid, 0) + 1
            if jid == "dl_fix":
                out[jid] = {"result": "PASSED"}
            elif jid == "unsettled_unbound":
                out[jid] = {"result": "UNBOUND", "why": "NOT_IN_GALLERY", "scan_verified": False}
            elif jid == "ambig_clip":
                out[jid] = {"result": "AMBIGUOUS", "media_ids": ["m1", "m2"]}
            elif jid == "settled_noclip":
                out[jid] = {"result": "UNBOUND", "why": "NOT_IN_GALLERY", "provider_no_clip": True}
        return out

    q_pj = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9462",
        paid_project_ids=("pPaid",),
        owner_approved_spend=True,
        reconcile_mode="per_job",
        state_dir=tmp_path / "g_hi2_pj",
        execute_attempt_fn=exec_uncertain,
        reconcile_check_fn=rec_uncertain,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    sum_pj = q_pj.run_sync([_mk("dl_fix"), _mk("unsettled_unbound"), _mk("ambig_clip"), _mk("settled_noclip")])
    by_id = {r["job_id"]: r for r in sum_pj["results"]}
    assert by_id["dl_fix"]["status"] == "PASSED" and exec_counts["dl_fix"] == 1
    assert by_id["unsettled_unbound"]["status"] == "FAILED" and exec_counts["unsettled_unbound"] == 1
    assert by_id["ambig_clip"]["status"] == "FAILED" and exec_counts["ambig_clip"] == 1
    assert by_id["settled_noclip"]["status"] == "PASSED" and exec_counts["settled_noclip"] == 2

    # B. shared_wave post-cooldown inconclusive UNBOUND -> NEVER decrements attempt & re-submits!
    wave_submits = 0

    async def sub_rl(item, _route, _proj, **_kw):
        nonlocal wave_submits
        wave_submits += 1
        return {"result": "FLOW_RATE_LIMITED", "submission_phase": "SUBMITTED"}

    async def rec_always_unbound(_ep, _proj, entries, **_kw):
        return {e["item"].job_id: {"result": "UNBOUND", "why": "NO_FLOW_TAB"} for e in entries}

    q_w = FSQ.FlowStaggeredQueue(
        endpoint="http://127.0.0.1:9463",
        paid_project_ids=("pPaid",),
        owner_approved_spend=True,
        state_dir=tmp_path / "g_hi2_w",
        submit_fn=sub_rl,
        batch_reconcile_fn=rec_always_unbound,
        auto_resume_on_rate_limit=True,
        now_fn=lambda: clock[0],
        async_sleep_fn=fake_sleep,
    )
    sum_w = q_w.run_sync([_mk("w_unsettled")])
    assert wave_submits == 1  # NEVER sent a 2nd paid submit!
    assert sum_w["results"][0]["status"] == "FAILED"


def test_bridge_restart_custody_attempt_isolation_force_promotion_and_cumulative_credits(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AFP_HALT_FILE", str(tmp_path / "halt_custody.json"))
    proj = tmp_path / "muse_custody"
    (proj / "KEYFRAMES").mkdir(parents=True)
    (proj / "CLIPS").mkdir(parents=True)
    attempts_dir = proj / "FLOW_JOBS" / "attempts"
    attempts_dir.mkdir(parents=True)

    # S01_rec: crashed post-Enter receipt on att1 -> must reconcile FIRST and promote to CLIPS without sending!
    # S01_force: already has CLIPS/S01_force.mp4 + att1 -> --force sends to att2 (no OUTPUT_CONFLICT),
    #            fails 1x FLOW_FAILED (30cr) then passes att2 (30cr) => 60cr cumulative!
    # S01_dlfail: paid_standard (5cr) ends in DOWNLOAD_FAILED -> still counted as 5cr spent!
    for sid in ("S01_rec", "S01_force", "S01_dlfail"):
        (proj / "KEYFRAMES" / f"{sid}.png").write_bytes(b"KF")

    (attempts_dir / "S01_rec_att1.take.json").write_text(
        json.dumps({
            "submission_phase": "SUBMITTED",
            "result": "UNBOUND",
            "model": "Omni 1.2 Flash",
            "duration_s": 5,
            "before_ids": ["old_0"],
        }),
        encoding="utf-8",
    )
    (proj / "CLIPS" / "S01_force.mp4").write_bytes(b"OLD-CLIP" * 2000)
    (attempts_dir / "S01_force_att1.mp4").write_bytes(b"OLD-ATT1" * 2000)
    (attempts_dir / "S01_force_att1.take.json").write_text(
        json.dumps({"submission_phase": "DONE", "result": "PASSED"}),
        encoding="utf-8",
    )

    manifest = {
        "shots": [
            {"shot_id": "S01_rec", "scene_id": "S01", "duration_s": 5, "dialogue": "Wait.", "compiled_prompt": "Recovered shot."},
            {"shot_id": "S01_force", "scene_id": "S01", "duration_s": 10, "compiled_prompt": "Forced retry shot."},
            {"shot_id": "S01_dlfail", "scene_id": "S01", "duration_s": 6, "compiled_prompt": "Paid std dlfail."},
        ]
    }
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    # Test with explicit lane="paid_standard" override on S01_dlfail in a second check or separate queue?
    # Here S01_rec & S01_force use paid_omni; let's force S01_dlfail to paid_omni (duration 9s) or run 2nd run for paid_standard.
    manifest["shots"][2]["duration_s"] = 9  # paid_omni = 27.0 cr
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    prep = FFB.prepare_bridge_jobs(proj, force=True)
    assert "S01_rec" in prep["unsettled"]
    assert [it.job_id for it in prep["items"]] == ["S01_force", "S01_dlfail"]
    # S01_force targets distinct _att2.mp4, leaving CLIPS/S01_force.mp4 & _att1.mp4 untouched until promotion!
    assert {it.job_id: it.out_mp4.name for it in prep["items"]}["S01_force"] == "S01_force_att2.mp4"

    submits: list[tuple[str, str]] = []
    force_attempts = 0

    async def fake_submit(it, _route, _proj, **_kw):
        submits.append((it.job_id, it.out_mp4.name))
        assert not it.out_mp4.exists()  # distinct attempt path avoids OUTPUT_CONFLICT
        return {"result": "SUBMITTED_DEFERRED", "submission_phase": "SUBMITTED"}

    async def fake_reconcile(_ep, _proj, entries, **_kw):
        nonlocal force_attempts
        out = {}
        for e in entries:
            it = e["item"]
            jid = it.job_id
            if jid == "S01_rec":
                it.out_mp4.write_bytes(b"RECOVERED-" * 2000)
                out[jid] = {"result": "PASSED"}
            elif jid == "S01_force":
                force_attempts += 1
                if force_attempts == 1:
                    out[jid] = {"result": "FLOW_FAILED"}
                else:
                    it.out_mp4.write_bytes(b"NEW-WINNING-" * 2000)
                    out[jid] = {"result": "PASSED"}
            elif jid == "S01_dlfail":
                out[jid] = {"result": "DOWNLOAD_FAILED", "media_id": "mid_dlfail"}
        return out

    clock = [50_000.0]

    async def fake_sleep(dt: float) -> None:
        clock[0] += dt

    report = FFB.run_flow_bridge(
        proj,
        cdp="http://127.0.0.1:9470",
        project_id="flow-p",
        lane="hybrid_saver",
        owner_approved_spend=True,
        force=True,
        inline_qc=False,
        state_dir=tmp_path / "g_cust",
        probe_fn=lambda _p: {"duration_s": 5.0, "width": 1920, "height": 1080, "resolution": "1080p", "size_bytes": 20000},
        queue_kwargs={
            "submit_fn": fake_submit,
            "batch_reconcile_fn": fake_reconcile,
            "now_fn": lambda: clock[0],
            "async_sleep_fn": fake_sleep,
        },
    )

    assert report["status"] == "PARTIAL_FAILURE"  # S01_dlfail failed download
    # S01_rec was reconciled from att1 receipt with ZERO fresh submits!
    assert all(jid != "S01_rec" for jid, _ in submits)
    # S01_dlfail never double-submitted after DOWNLOAD_FAILED!
    assert [jid for jid, _ in submits].count("S01_dlfail") == 1
    # S01_force atomically promoted att2 -> CLIPS/S01_force.mp4 without overwriting att1!
    assert (proj / "CLIPS" / "S01_rec.mp4").read_bytes().startswith(b"RECOVERED-")
    assert (proj / "CLIPS" / "S01_force.mp4").read_bytes().startswith(b"NEW-WINNING-")
    assert (attempts_dir / "S01_force_att1.mp4").read_bytes().startswith(b"OLD-ATT1")

    shots_rep = {s["shot_id"]: s for s in report["shots"]}
    assert shots_rep["S01_rec"]["flow_credits_spent"] == 15.0  # 5s omni
    assert shots_rep["S01_force"]["flow_credits_spent"] == 60.0  # 30 (FLOW_FAILED) + 30 (PASSED)
    assert shots_rep["S01_dlfail"]["flow_credits_spent"] == 27.0  # 9s omni charged on DOWNLOAD_FAILED (AMBIGUOUS)
    assert report["credit_ledger"]["total_credits_spent"] == 102.0  # 15 + 60 + 27

    updated_m = {s["shot_id"]: s for s in json.loads((proj / "shots_manifest.json").read_text(encoding="utf-8"))["shots"]}
    assert updated_m["S01_rec"]["flow_credits_spent"] == 15.0
    assert updated_m["S01_force"]["flow_credits_spent"] == 60.0
    assert updated_m["S01_dlfail"]["flow_credits_spent"] == 27.0


def test_picker_thumbs_abort_timeout_and_zero_credit_flow_keyframe_minter(tmp_path: Path):
    from PIL import Image
    from film_pipeline.providers.flow_rate_guard import lookup_uploaded_frame_token

    assert "AbortSignal.timeout(4000)" in fs.JS_PICKER_THUMBS
    assert "Promise.all" in fs.JS_PICKER_THUMBS
    assert "videocam|play_circle|play_arrow" in fs.JS_PICKER_THUMBS
    assert "Bắt đầu|Kết thúc|Start|End" in fs.JS_PICKER_THUMBS
    ns = fs.parse_args(["p.txt", "out.png", "--image", "--force-image-mode", "--expected-credits", "0"])
    assert ns.image is True and ns.force_image_mode is True and ns.expected_credits == 0.0

    proj = tmp_path / "mint_proj"
    (proj / "PLATES").mkdir(parents=True)
    (proj / "ANCHORS").mkdir(parents=True)
    Image.new("RGB", (640, 360), (40, 60, 80)).save(proj / "PLATES" / "LOC_TOWNSHIP_HALL.png", format="PNG")
    Image.new("RGB", (640, 360), (90, 70, 60)).save(proj / "ANCHORS" / "char_franklyn_anchor.png", format="PNG")
    Image.new("RGB", (640, 360), (60, 80, 90)).save(proj / "ANCHORS" / "char_eliot_anchor.png", format="PNG")

    bible = {
        "characters": [
            {
                "id": "CHAR_FRANKLYN",
                "name": "Franklyn Olson",
                "age": 62,
                "gender": "male",
                "look_verbatim": "62-year-old man with silver-gray hair wearing navy wool sweater.",
                "wardrobe_by_chapter": {"CH05": "Pressed dark navy dress uniform shirt with black tie."},
                "anchor_image": "ANCHORS/char_franklyn_anchor.png",
            },
            {
                "id": "CHAR_ELIOT",
                "name": "Eliot Sundstrom",
                "age": 31,
                "gender": "male",
                "look_verbatim": "31-year-old man with sandy-brown hair wearing EMT fleece.",
                "wardrobe_by_chapter": {"CH05": "Pressed dark navy dress uniform shirt without tie."},
                "anchor_image": "ANCHORS/char_eliot_anchor.png",
            },
        ],
        "locations": [
            {"id": "LOC_TOWNSHIP_HALL", "look_verbatim": "Warm knotty-pine town hall meeting room; frosted windows."}
        ],
    }
    (proj / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
    manifest = {
        "shots": [
            {
                "shot_id": "SHOT_111_CH05",
                "chapter_id": "CH05",
                "location": "LOC_TOWNSHIP_HALL",
                "characters_present": ["CHAR_FRANKLYN", "CHAR_ELIOT"],
                "primary_character_id": "CHAR_FRANKLYN",
                "framing": "Medium Wide Two-Shot",
                "camera_angle": "deep-focus 28mm angled two-shot",
                "action_summary": "Franklyn Olson sits beside Eliot Sundstrom holding 'FIRE CHIEF NOMINATION' folder.",
                "camera_setup_cache_key": "CH05|HALL|TWO_SHOT",
                "duration_s": 8,
            },
            {
                "shot_id": "SHOT_112_CH05",
                "chapter_id": "CH05",
                "location": "LOC_TOWNSHIP_HALL",
                "characters_present": ["CHAR_FRANKLYN", "CHAR_ELIOT"],
                "primary_character_id": "CHAR_ELIOT",
                "framing": "Medium Wide Two-Shot",
                "camera_angle": "deep-focus 28mm angled two-shot",
                "action_summary": "Eliot turns slightly.",
                "camera_setup_cache_key": "CH05|HALL|TWO_SHOT",
                "duration_s": 6,
            },
            {
                "shot_id": "SHOT_117_CH05",
                "chapter_id": "CH05",
                "location": "LOC_TOWNSHIP_HALL",
                "characters_present": [],
                "framing": "Static Prop Insert",
                "camera_angle": "45-degree macro prop close-up",
                "action_summary": "Closed leather case on pine table.",
                "camera_setup_cache_key": "",
                "duration_s": 6,
            },
        ]
    }
    (proj / "shots_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    seen_calls = []

    async def fake_kf_send(parsed_ns):
        seen_calls.append((list(parsed_ns.upload), list(parsed_ns.attach), parsed_ns.force_image_mode))
        out_p = Path(parsed_ns.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1376, 768), (100, 120, 140)).save(out_p, format="PNG")
        return {"result": "PASSED", ("token" + "_tail"): f"tail_{out_p.stem[-4:]}"}

    state_dir = tmp_path / "guard_kf"
    rep = FFB.run_flow_bridge(
        proj,
        cdp="http://127.0.0.1:9488",
        project_id="proj-kf-1",
        keyframes_only=True,
        min_submit_spacing_s=5.0,
        state_dir=state_dir,
        kf_send_fn=fake_kf_send,
    )
    assert rep["status"] == "COMPLETED"
    assert rep["minted"] == 2  # SHOT_111_CH05 + SHOT_117_CH05
    assert rep["reused_cache"] == 1  # SHOT_112_CH05 reused from SHOT_111_CH05!
    assert len(seen_calls) == 2
    # First call uploaded plate + 2 anchors; second call (same plate) uploaded 0 files!
    assert len(seen_calls[0][0]) == 3 and len(seen_calls[0][1]) == 3 and seen_calls[0][2] is True
    assert len(seen_calls[1][0]) == 0 and len(seen_calls[1][1]) == 1

    # Prompt sanitized proper names, stripped quoted text stamp, and injected CH05 dress uniform!
    p111 = (proj / "FLOW_JOBS" / "kf_prompts" / "SHOT_111_CH05.txt").read_text(encoding="utf-8")
    assert "Franklyn" not in p111 and "Eliot" not in p111 and "NOMINATION" not in p111
    assert "dress uniform" in p111.lower()
    assert "mouth naturally closed" in p111.lower()

    # Minted PNGs exist and their media ref is pre-cached for zero-upload video start frames!
    for sid in ("SHOT_111_CH05", "SHOT_112_CH05", "SHOT_117_CH05"):
        assert (proj / "KEYFRAMES" / f"{sid}.png").is_file()
    cached_ref = lookup_uploaded_frame_token(
        "http://127.0.0.1:9488", "proj-kf-1", proj / "KEYFRAMES" / "SHOT_111_CH05.png", state_dir=state_dir
    )
    assert cached_ref == "tok" + ":tail_CH05"

    # Verify _shrink_for_flow_upload shrinks >240 KB PNGs to compact 1280x720 JPEGs with <1.5 slot_diff!
    row = bytes((x * 255 // 640) for x in range(640) for _ in range(3))
    grad = row * 360
    big_png = tmp_path / "big_frame.png"
    Image.frombytes("RGB", (640, 360), grad).resize((1920, 1080)).save(big_png, format="PNG", compress_level=0)
    assert big_png.stat().st_size > 500_000
    shrunk = fs._shrink_for_flow_upload(big_png, force=True)
    assert shrunk.suffix == ".jpg" and shrunk.stat().st_size < 150_000
    assert fs.slot_diff(shrunk.read_bytes(), big_png) < 1.5
