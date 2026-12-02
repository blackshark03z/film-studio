"""WP ship2-readiness W4: the login check behind ``lane accounts onboard`` uses stored cookies only (never a mail code)
and never reports READY while a Muse onboarding question is unanswered. A fake browser: no Playwright, no network."""
import json
from pathlib import Path

import pytest

from muse_studio.tests import _halt_env  # noqa: F401  (scratch MUSE_HALT_FILE / AFP_STATE_DIR even without the conftest)

import muse_studio.cli as cli
from muse_studio.core import account_manager as am
from muse_studio.tests.test_lane_review_r2 import _make_accounts

PENDING = "chat\n" * 60 + "What would you like to call me?\n"
ANSWERED = PENDING + "you:\nMuse\n"


class _Loc:
    def __init__(self, text=""):
        self.text = text

    first = property(lambda self: self)

    def count(self):
        return 0

    def is_visible(self):
        return False

    def inner_text(self, timeout=None):
        return self.text


class _Page:
    def __init__(self, body):
        self.body = body

    def goto(self, *a, **k):
        pass

    def locator(self, sel):
        return _Loc(self.body if sel == "body" else "")


class _Playwright:
    def __init__(self, page):
        context = type("C", (), {"pages": [page], "close": lambda s: None, "cookies": lambda s: [],
                                 "add_cookies": lambda s, c: None})()
        self.chromium = type("B", (), {"launch_persistent_context": lambda s, **k: context})()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _login(tmp_path: Path, monkeypatch, body: str, ready: bool):
    mgr, ids = _make_accounts(tmp_path, 1)
    mgr.update_account(ids[0], email="someone@example.invalid", raw_cookie="")
    page = _Page(body)
    sync_api = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: _Playwright(page))
    monkeypatch.setattr(am.time, "sleep", lambda s: None)
    monkeypatch.setattr(am.AccountManager, "_detect_captcha_or_block", staticmethod(lambda p: None))
    monkeypatch.setattr(am.AccountManager, "_is_muse_chat_ready", staticmethod(lambda p: ready))
    monkeypatch.setattr(am.AccountManager, "_complete_onboarding_sync", staticmethod(lambda p: None))
    monkeypatch.setattr(am.AccountManager, "_extract_usage_info_sync", lambda self, p: None)
    monkeypatch.setattr(am.TempMailClient, "snapshot_seen_ids", lambda *a, **k: pytest.fail("a mail box was read"))
    return mgr, ids[0]


@pytest.mark.parametrize("body, ready, status, onboarding", [
    (ANSWERED, True, "READY", "answered"),
    (PENDING, True, "ERROR", "pending"),       # the question rendered after the readiness look
    (PENDING, False, "ERROR", "pending"),
    ("chat\n" * 60, False, "ERROR", None),
    ("", True, "READY", "unknown"),            # a thread that never loaded is not "no question": never made ACTIVE
])
def test_cookie_only_login_never_reads_mail_and_never_passes_a_pending_onboarding(tmp_path, monkeypatch, body, ready,
                                                                                 status, onboarding):
    mgr, aid = _login(tmp_path, monkeypatch, body, ready)
    res = mgr.auto_login_and_verify(aid, cookies_only=True)
    assert res["status"] == status and res.get("onboarding") == onboarding, res
    assert (mgr.get_account(aid)["status"] == "READY") == (status == "READY")


@pytest.mark.parametrize("result, rc", [
    ({"status": "READY", "onboarding": "none"}, 0),
    ({"status": "ERROR", "onboarding": "pending", "code": "ONBOARDING_PENDING"}, 1),
    ({"status": "BLOCKED", "message": "BLOCKED: CAPTCHA"}, 4),
])
def test_accounts_onboard_prints_one_json_line_without_personal_fields(tmp_path, monkeypatch, capsys, result, rc):
    mgr, ids = _make_accounts(tmp_path, 1)
    mgr.update_account(ids[0], email="someone@example.invalid")
    seen = {}

    def login(aid, *a, **k):
        seen.update(k)
        return result

    mgr.auto_login_and_verify = login
    monkeypatch.setattr(cli, "AccountManager", lambda: mgr)
    monkeypatch.setenv("MUSE_LEASES_FILE", str(tmp_path / "lane_leases.json"))
    assert cli.main(["accounts-onboard", "--account-id", ids[0]]) == rc
    out = capsys.readouterr().out
    doc = json.loads([line for line in out.splitlines() if line.startswith("{")][-1])
    assert doc["account_id"] == ids[0] and doc["status"] == result["status"]
    assert "example.invalid" not in out and seen == {"cookies_only": True}
