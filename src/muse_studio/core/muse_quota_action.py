"""Quota fast path: read the subscription through Muse's Next.js server action instead of the Settings dialog.

The muse.ai web app exposes a server action ``fetchSubscriptionAction``. Its id is embedded in a loaded JS chunk; the
page-side script below discovers it (same-origin chunks only), caches it on ``window``, and POSTs the one read-only
action. The result is mapped to the SAME dict schema as ``AccountManager.parse_usage_from_settings_text`` so every
consumer keeps working. A quota read never gates a send: ``is_exhausted`` follows the regex path's rule exactly and
``quotaStatus`` is only copied into ``quota_status``.

Any failure, or a payload without a usable ``percentUsed``, returns None so the caller falls back to the Settings
dialog.
"""
import math
from datetime import datetime, timezone
from typing import Any, Dict, Optional

# Async arrow function for ``page.evaluate``. Never throws: every failure resolves to null.
QUOTA_ACTION_JS = r"""
async () => {
  const ACTION_NAME = "fetchSubscriptionAction";
  const MAX_URLS = 60;
  const FETCH_TIMEOUT_MS = 5000;
  const DISCOVERY_BUDGET_MS = 20000;
  const ID_RE = /createServerReference\)?\(\s*["']([0-9a-f]{20,})["'][^)]{0,300}?["']fetchSubscriptionAction["']/;
  try {
    // Fetch AND read the body under one timeout: a stalled body must not hang page.evaluate.
    const timedFetchText = async (url, init) => {
      const ctl = new AbortController();
      let timer;
      const expired = new Promise((_, reject) => {
        timer = setTimeout(() => {
          ctl.abort();
          reject(new Error("timeout"));
        }, FETCH_TIMEOUT_MS);
      });
      const work = (async () => {
        const resp = await fetch(url, Object.assign({}, init, { signal: ctl.signal }));
        return { ok: resp.ok, text: resp.ok ? await resp.text() : "" };
      })();
      work.catch(() => {});
      try {
        return await Promise.race([work, expired]);
      } finally {
        clearTimeout(timer);
      }
    };

    const discoverId = async () => {
      const deadline = Date.now() + DISCOVERY_BUDGET_MS;
      const seen = new Set();
      const urls = [];
      for (const entry of performance.getEntriesByType("resource")) {
        let u;
        try {
          u = new URL(entry.name);
        } catch (e) {
          continue;
        }
        if (u.origin !== location.origin) continue;
        if (!u.pathname.endsWith(".js")) continue;
        if (seen.has(u.href)) continue;
        seen.add(u.href);
        urls.push(u.href);
        if (urls.length >= MAX_URLS) break;
      }
      for (const href of urls) {
        if (Date.now() > deadline) break;
        try {
          const resp = await timedFetchText(href, { credentials: "include" });
          if (!resp.ok) continue;
          const m = ID_RE.exec(resp.text);
          if (m) return m[1];
        } catch (e) {
          continue;
        }
      }
      return null;
    };

    let id = window.__afpQuotaActionId || null;
    if (!id) {
      id = await discoverId();
      if (!id) return null;
      window.__afpQuotaActionId = id;
    }

    const resp = await timedFetchText("/", {
      method: "POST",
      credentials: "include",
      headers: {
        "Next-Action": id,
        "Accept": "text/x-component",
        "Content-Type": "text/plain;charset=UTF-8",
      },
      body: JSON.stringify([{}]),
    });
    if (!resp.ok) {
      window.__afpQuotaActionId = null;
      return null;
    }
    const text = resp.text;
    for (const line of text.split("\n")) {
      const idx = line.indexOf(":");
      if (idx < 0) continue;
      let parsed;
      try {
        parsed = JSON.parse(line.slice(idx + 1));
      } catch (e) {
        continue;
      }
      if (parsed && parsed.success && parsed.subscription && typeof parsed.subscription === "object") {
        return parsed.subscription;
      }
    }
    return null;
  } catch (e) {
    return null;
  }
}
"""


def _num(value: Any) -> Optional[float]:
    """A finite non-bool number, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _pick(sub: Dict[str, Any], key: str) -> Any:
    """Field lookup: nested ``subscription.usage`` first, then flat on ``subscription``."""
    usage = sub.get("usage")
    if isinstance(usage, dict) and usage.get(key) is not None:
        return usage[key]
    return sub.get(key)


def _resets_at_ms(value: Any) -> Optional[int]:
    """Epoch seconds, epoch milliseconds or an ISO string -> epoch ms (None when unusable)."""
    n = _num(value)
    if n is not None:
        if n <= 0:
            return None
        return int(round(n if n >= 1e11 else n * 1000.0))
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1000.0))
    return None


def _clamp_pct(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 1)


def subscription_to_usage_info(sub: Any) -> Optional[Dict[str, Any]]:
    """Map a ``fetchSubscriptionAction`` subscription object to the dialog-parser schema (plus source keys)."""
    if not isinstance(sub, dict) or not sub:
        return None

    percent_used = _num(_pick(sub, "percentUsed"))
    topup_total = _num(_pick(sub, "topupTotal"))
    topup_balance = _num(_pick(sub, "topupBalance"))
    if percent_used is None:
        # Without the weekly % the dialog reading is more complete (check-status derives exhaustion from it).
        return None

    weekly_used_pct: Optional[float] = None
    weekly_remaining_pct: Optional[float] = None
    if percent_used is not None:
        weekly_used_pct = _clamp_pct(percent_used)
        weekly_remaining_pct = round(100.0 - weekly_used_pct, 1)

    bonus_tokens_left: Optional[int] = None
    bonus_remaining_pct: Optional[float] = None
    bonus_used_pct: Optional[float] = None
    bonus_tokens_detail: Optional[str] = None
    if topup_balance is not None:
        bonus_tokens_left = int(round(topup_balance))
        bonus_tokens_detail = f"{bonus_tokens_left:,} tokens left"
        if topup_total is not None and topup_total > 0:
            bonus_remaining_pct = _clamp_pct(topup_balance / topup_total * 100.0)
        elif topup_balance > 0:
            bonus_remaining_pct = 100.0
        if bonus_remaining_pct is not None:
            bonus_used_pct = round(100.0 - bonus_remaining_pct, 1)

    has_bonus = bool(
        (bonus_tokens_left is not None and bonus_tokens_left > 0)
        or (bonus_remaining_pct is not None and bonus_remaining_pct > 0.0)
    )
    # Exhaustion uses the unrounded value: 99.99 must not round up to 100 and read as exhausted.
    is_exhausted = bool(percent_used >= 100.0 and not has_bonus)

    resets_ms = _resets_at_ms(_pick(sub, "resetsAt"))
    reset_text: Optional[str] = None
    for key in ("usageRowValueLabel", "statusSubtitle"):
        label = _pick(sub, key)
        if isinstance(label, str) and label.strip():
            reset_text = label.strip()
            break
    if reset_text is None and resets_ms is not None:
        try:
            reset_text = "Resets at " + datetime.fromtimestamp(resets_ms / 1000.0).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            resets_ms = None

    name = sub.get("name")
    is_paid = sub.get("isPaid")
    if isinstance(name, str) and name.strip():
        plan = name.strip()
    elif is_paid is True:
        plan = "Paid plan"
    elif is_paid is False:
        plan = "Free plan"
    else:
        plan = "Muse Account"

    quota_status = _pick(sub, "quotaStatus")
    if not isinstance(quota_status, str):
        quota_status = None

    rem_part = (
        f"Còn {weekly_remaining_pct:g}% (đã dùng {weekly_used_pct:g}%)"
        if weekly_used_pct is not None
        else "Chưa rõ %"
    )
    bonus_str = f" • Bonus: {bonus_tokens_left} tokens" if bonus_tokens_left is not None else ""
    reset_str = f" • {reset_text}" if reset_text else ""

    return {
        "plan": plan,
        "weekly_used_pct": weekly_used_pct,
        "weekly_remaining_pct": weekly_remaining_pct,
        "reset_text": reset_text,
        "bonus_used_pct": bonus_used_pct,
        "bonus_remaining_pct": bonus_remaining_pct,
        "bonus_tokens_left": bonus_tokens_left,
        "bonus_tokens_detail": bonus_tokens_detail,
        "is_exhausted": is_exhausted,
        "summary": f"{plan}: {rem_part}{bonus_str}{reset_str}",
        "checked_at": datetime.now().isoformat(),
        "source": "server_action",
        "resets_at_ms": resets_ms,
        "quota_status": quota_status,
    }


def fetch_usage_via_server_action(page: Any) -> Optional[Dict[str, Any]]:
    """Sync fast path: run the page-side script and map the subscription. None means 'use the dialog instead'."""
    try:
        sub = page.evaluate(QUOTA_ACTION_JS)
    except Exception:
        return None
    if not isinstance(sub, dict):
        return None
    try:
        return subscription_to_usage_info(sub)
    except Exception:
        return None
