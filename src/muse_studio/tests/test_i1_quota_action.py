"""Quota fast path (server action) mapping, fallback wiring and the 'a quota read never gates a send' guard."""
import inspect
from datetime import datetime

import pytest

from core import headless_muse_client, parallel_pool_engine
from core.account_manager import AccountManager
from core.muse_quota_action import (
    QUOTA_ACTION_JS,
    fetch_usage_via_server_action,
    subscription_to_usage_info,
)

DIALOG_TEXT = "Settings\nUsage\nFree plan\n40% used\nWeekly limit resets in 2 days\nLanguage\nEnglish"


def test_nested_payload_mapping():
    info = subscription_to_usage_info({
        "name": "Pro plan",
        "isPaid": True,
        "usage": {"percentUsed": 42.34, "topupTotal": 1000, "topupBalance": 250, "usageRowValueLabel": "Resets in 3d"},
        "quotaStatus": "OK",
    })
    assert info["plan"] == "Pro plan"
    assert info["weekly_used_pct"] == 42.3
    assert info["weekly_remaining_pct"] == 57.7
    assert info["bonus_tokens_left"] == 250
    assert info["bonus_remaining_pct"] == 25.0
    assert info["bonus_used_pct"] == 75.0
    assert info["reset_text"] == "Resets in 3d"
    assert info["is_exhausted"] is False
    assert info["source"] == "server_action"
    assert info["quota_status"] == "OK"
    assert info["summary"] == "Pro plan: Còn 57.7% (đã dùng 42.3%) • Bonus: 250 tokens • Resets in 3d"


def test_flat_payload_and_plan_fallbacks():
    info = subscription_to_usage_info({"percentUsed": 10, "isPaid": False, "statusSubtitle": "Weekly reset Monday"})
    assert info["plan"] == "Free plan"
    assert info["reset_text"] == "Weekly reset Monday"
    assert info["bonus_tokens_left"] is None
    assert info["bonus_remaining_pct"] is None
    assert info["summary"] == "Free plan: Còn 90% (đã dùng 10%) • Weekly reset Monday"
    assert subscription_to_usage_info({"percentUsed": 10, "isPaid": True})["plan"] == "Paid plan"
    assert subscription_to_usage_info({"percentUsed": 10})["plan"] == "Muse Account"


def test_percent_is_clamped():
    assert subscription_to_usage_info({"percentUsed": 250})["weekly_used_pct"] == 100.0
    low = subscription_to_usage_info({"percentUsed": -5})
    assert low["weekly_used_pct"] == 0.0 and low["weekly_remaining_pct"] == 100.0


def test_resets_at_seconds_ms_and_iso():
    sec = subscription_to_usage_info({"percentUsed": 1, "resetsAt": 1_800_000_000})
    ms = subscription_to_usage_info({"percentUsed": 1, "resetsAt": 1_800_000_000_000})
    iso = subscription_to_usage_info({"percentUsed": 1, "resetsAt": "2027-01-15T08:00:00Z"})
    assert sec["resets_at_ms"] == 1_800_000_000_000
    assert ms["resets_at_ms"] == 1_800_000_000_000
    assert iso["resets_at_ms"] == int(datetime.fromisoformat("2027-01-15T08:00:00+00:00").timestamp() * 1000)
    expected = datetime.fromtimestamp(1_800_000_000).strftime("Resets at %Y-%m-%d %H:%M")
    assert sec["reset_text"] == expected
    assert ms["reset_text"] == expected
    bad = subscription_to_usage_info({"percentUsed": 1, "resetsAt": "not a date"})
    assert bad["resets_at_ms"] is None and bad["reset_text"] is None


def test_missing_nan_and_bool_fields_are_missing():
    assert subscription_to_usage_info({"percentUsed": float("nan")}) is None
    assert subscription_to_usage_info({"percentUsed": float("inf"), "topupBalance": True}) is None
    assert subscription_to_usage_info({"percentUsed": True}) is None
    # Bonus data alone is not enough: the dialog fallback carries the weekly % that exhaustion depends on.
    assert subscription_to_usage_info({"percentUsed": float("nan"), "topupBalance": 5}) is None
    info = subscription_to_usage_info({"percentUsed": 3, "topupBalance": 5})
    assert info["bonus_tokens_left"] == 5
    assert info["bonus_remaining_pct"] == 100.0 and info["bonus_used_pct"] == 0.0
    assert info["is_exhausted"] is False


def test_bonus_without_total_or_balance():
    zero = subscription_to_usage_info({"percentUsed": 5, "topupBalance": 0})
    assert zero["bonus_tokens_left"] == 0
    assert zero["bonus_remaining_pct"] is None and zero["bonus_used_pct"] is None
    only_total = subscription_to_usage_info({"percentUsed": 5, "topupTotal": 500})
    assert only_total["bonus_tokens_left"] is None and only_total["bonus_remaining_pct"] is None


def test_exhausted_with_and_without_bonus():
    dry = subscription_to_usage_info({"percentUsed": 100, "topupBalance": 0, "topupTotal": 100})
    assert dry["is_exhausted"] is True
    none = subscription_to_usage_info({"percentUsed": 100})
    assert none["is_exhausted"] is True
    with_bonus = subscription_to_usage_info({"percentUsed": 100, "topupBalance": 40, "topupTotal": 100})
    assert with_bonus["is_exhausted"] is False
    under = subscription_to_usage_info({"percentUsed": 99.9})
    assert under["is_exhausted"] is False
    # Display rounds 99.99 to 100.0, but exhaustion uses the raw value (parity with the dialog parser).
    edge = subscription_to_usage_info({"percentUsed": 99.99})
    assert edge["weekly_used_pct"] == 100.0 and edge["is_exhausted"] is False


def test_quota_status_never_drives_is_exhausted():
    info = subscription_to_usage_info({"percentUsed": 40, "quotaStatus": "EXHAUSTED"})
    assert info["is_exhausted"] is False
    assert info["quota_status"] == "EXHAUSTED"


@pytest.mark.parametrize("sub", [None, [], {}, "x", 5, {"name": "Pro", "isPaid": True}, {"topupTotal": 100}])
def test_unusable_input_returns_none(sub):
    assert subscription_to_usage_info(sub) is None


def test_schema_is_superset_of_regex_path():
    regex = AccountManager.parse_usage_from_settings_text(DIALOG_TEXT)
    fast = subscription_to_usage_info({"percentUsed": 40})
    assert regex is not None
    assert set(regex) <= set(fast)
    assert {"source", "resets_at_ms", "quota_status"} <= set(fast)


def test_js_constants_present():
    for needle in ("__afpQuotaActionId", "fetchSubscriptionAction", "Next-Action", "AbortController",
                   "location.origin", "text/x-component"):
        assert needle in QUOTA_ACTION_JS


class FakeKeyboard:
    def __init__(self):
        self.calls = []

    def press(self, key):
        self.calls.append(key)

    def type(self, *a, **k):
        self.calls.append(("type", a))


class FakeLocator:
    def __init__(self, text=None):
        self._text = text

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self._text is not None else 0

    def is_visible(self):
        return self._text is not None

    def inner_text(self, timeout=None):
        return self._text

    def click(self):
        pass


class FakePage:
    def __init__(self, evaluate_result=None, evaluate_raises=False, dialog_text=None):
        self.keyboard = FakeKeyboard()
        self._result = evaluate_result
        self._raises = evaluate_raises
        self._dialog_text = dialog_text
        self.evaluate_calls = 0

    def evaluate(self, script, *a):
        self.evaluate_calls += 1
        if self._raises:
            raise RuntimeError("boom")
        return self._result

    def locator(self, selector):
        if selector == '[role="dialog"]':
            return FakeLocator(self._dialog_text)
        return FakeLocator(None)


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr("core.account_manager.time.sleep", lambda *_a, **_k: None)


def test_fast_path_used_and_no_keys_pressed(no_sleep):
    page = FakePage(evaluate_result={"percentUsed": 25, "name": "Pro plan"}, dialog_text=DIALOG_TEXT)
    info = AccountManager._extract_usage_info_sync(page)
    assert info["source"] == "server_action"
    assert info["weekly_used_pct"] == 25.0
    assert page.keyboard.calls == []


@pytest.mark.parametrize("count,visible,after,expected_clicks,remaining", [
    (1, True, DIALOG_TEXT, 1, 60),
    (1, True, "Wallet\nCredits 400\nTop up\n100% used", 1, None),
    (2, True, DIALOG_TEXT, 0, None),
    (1, False, DIALOG_TEXT, 0, None),
])
def test_settings_wallet_navigation(no_sleep, monkeypatch, capsys, count, visible, after,
                                    expected_clicks, remaining):
    from unittest.mock import Mock

    dialog = FakeLocator("Settings\nGeneral\nWallet\nprivate-detail")
    wallet = Mock()
    wallet.count.return_value = count
    wallet.is_visible.return_value = visible
    wallet.click.side_effect = lambda **kwargs: setattr(dialog, "_text", after)
    dialog.get_by_text = Mock(return_value=wallet)
    page = FakePage()
    monkeypatch.setattr(AccountManager, "_open_settings_dialog_sync", lambda p: dialog)
    clock = iter([0, 100, 200])
    monkeypatch.setattr("core.account_manager.time.time", lambda: next(clock, 300))
    info = AccountManager._extract_usage_info_sync(page)
    dialog.get_by_text.assert_called_once_with("Wallet", exact=True)
    assert wallet.click.call_count == expected_clicks
    assert "private-detail" not in capsys.readouterr().out
    assert (info["weekly_remaining_pct"] if info else None) == remaining


def test_existing_usage_stays_on_general(no_sleep, monkeypatch):
    dialog = FakeLocator("Settings\nGeneral\nWallet\n" + DIALOG_TEXT)
    monkeypatch.setattr(AccountManager, "_open_settings_dialog_sync", lambda p: dialog)
    assert AccountManager._extract_usage_info_sync(FakePage())["weekly_remaining_pct"] == 60


def test_settings_navigation_may_render_after_dialog(no_sleep, monkeypatch):
    from unittest.mock import Mock

    dialog = FakeLocator("Settings")
    dialog.inner_text = Mock(side_effect=["Settings", "Settings\nGeneral\nWallet", DIALOG_TEXT])
    wallet = Mock()
    wallet.count.return_value = 1
    dialog.get_by_text = Mock(return_value=wallet)
    monkeypatch.setattr(AccountManager, "_open_settings_dialog_sync", lambda p: dialog)
    assert AccountManager._extract_usage_info_sync(FakePage())["weekly_remaining_pct"] == 60
    wallet.click.assert_called_once()


def test_settings_error_does_not_log_private_content(no_sleep, monkeypatch, capsys):
    def fail(page):
        raise RuntimeError("private-detail")
    monkeypatch.setattr(AccountManager, "_open_settings_dialog_sync", fail)
    assert AccountManager._extract_usage_info_sync(FakePage()) is None
    log = capsys.readouterr().out
    assert "stage=settings" in log and "private-detail" not in log


@pytest.mark.parametrize("kwargs", [
    {"evaluate_raises": True},
    {"evaluate_result": None},
    {"evaluate_result": {"irrelevant": 1}},
])
def test_fallback_to_dialog(no_sleep, kwargs):
    page = FakePage(dialog_text=DIALOG_TEXT, **kwargs)
    info = AccountManager._extract_usage_info_sync(page)
    assert page.evaluate_calls == 1
    assert info is not None
    assert info["source"] == "settings_dialog"
    assert info["weekly_used_pct"] == 40.0
    assert "Control+," in page.keyboard.calls


class LateUsageLocator(FakeLocator):
    """2026-12 Settings dialog: only the "Usage" heading renders at first, the figures arrive a moment later."""

    def __init__(self, texts):
        super().__init__(texts[0])
        self._texts = list(texts)
        self.reads = 0

    def inner_text(self, timeout=None):
        self.reads += 1
        return self._texts[min(self.reads, len(self._texts)) - 1]


def test_dialog_fallback_waits_for_late_usage_block(no_sleep):
    heading_only = "Settings\nGeneral\nPassword, security, personal details\nUsage\nLanguage\nAppearance"
    loc = LateUsageLocator([heading_only, heading_only, DIALOG_TEXT])
    page = FakePage(evaluate_result=None, dialog_text=DIALOG_TEXT)
    page.locator = lambda selector: loc if selector == '[role="dialog"]' else FakeLocator(None)
    info = AccountManager._extract_usage_info_sync(page)
    assert loc.reads == 3
    assert info is not None and info["source"] == "settings_dialog"
    assert info["weekly_used_pct"] == 40.0


def test_parse_function_return_unchanged():
    assert "source" not in AccountManager.parse_usage_from_settings_text(DIALOG_TEXT)


def test_fetch_wrapper_never_raises():
    assert fetch_usage_via_server_action(FakePage(evaluate_raises=True)) is None
    assert fetch_usage_via_server_action(FakePage(evaluate_result="text")) is None
    assert fetch_usage_via_server_action(FakePage(evaluate_result=None)) is None


def test_quota_read_never_gates_a_send():
    sources = [
        inspect.getsource(headless_muse_client.pre_submit_gate),
        inspect.getsource(parallel_pool_engine.ParallelPoolEngine._send_allowed),
        inspect.getsource(parallel_pool_engine.ParallelPoolEngine._account_allowed),
    ]
    for src in sources:
        low = src.lower()
        assert "usage_info" not in low
        assert "quota" not in low


# ---- QUOTA_ACTION_JS run offline in node with stubbed fetch (no browser, no network) ------------------------------

_NODE_HARNESS = r"""
const mode = process.argv[2];
globalThis.window = { __afpQuotaActionId: "abcdef0123456789abcdef" };
globalThis.location = { origin: "https://muse.example" };
globalThis.performance = { getEntriesByType: () => [] };
const never = new Promise(() => {});
globalThis.fetch = async (url, init) => {
  const body = mode === "stall"
    ? () => never
    : async () => '0:["$@1"]\n1:{"success":true,"subscription":{"percentUsed":42}}\n';
  return { ok: true, text: body };
};
const fn = eval(require("fs").readFileSync(process.argv[3], "utf8"));
const t0 = Date.now();
fn().then((r) => {
  console.log(JSON.stringify({ result: r, ms: Date.now() - t0 }));
  process.exit(0);
});
"""


def _run_js(tmp_path, mode):
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    js = QUOTA_ACTION_JS.replace("FETCH_TIMEOUT_MS = 5000", "FETCH_TIMEOUT_MS = 300")
    assert js != QUOTA_ACTION_JS
    (tmp_path / "action.js").write_text(js, encoding="utf-8")
    (tmp_path / "harness.js").write_text(_NODE_HARNESS, encoding="utf-8")
    out = subprocess.run([node, str(tmp_path / "harness.js"), mode, str(tmp_path / "action.js")],
                         capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr[-500:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_js_stalled_body_times_out_to_null(tmp_path):
    res = _run_js(tmp_path, "stall")
    assert res["result"] is None and res["ms"] < 5000


def test_js_reads_subscription(tmp_path):
    res = _run_js(tmp_path, "ok")
    assert res["result"] == {"percentUsed": 42}
