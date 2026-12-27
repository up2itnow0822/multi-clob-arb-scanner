"""ArbPulse read-only spread feed formatters (CSV & Discord/Telegram/Webhook alerts).

Strictly informational / read-only data formatting — zero trade execution, zero custody.
"""
from __future__ import annotations

import csv
import io
import math
from typing import Any, Iterable

DISCLAIMER = (
    "Informational software / paper-simulation tool only — "
    "not investment, trading, legal, or tax advice; no guaranteed profits."
)

CSV_COLUMNS = [
    "event",
    "pm_yes",
    "kl_yes",
    "gross_spread_pct",
    "net_spread_pct",
    "two_leg_cost",
    "strategy",
]


_MISSING = object()


def _field(item: Any, *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = item.get(key, _MISSING) if isinstance(item, dict) else getattr(item, key, _MISSING)
        if value is not _MISSING:
            return value
    return default


def _feed_row(item: Any, *, default_event: str | None = None) -> dict[str, Any]:
    return {
        "event": _field(item, "event", "title", "event_title", default=default_event),
        "pm_yes": _field(item, "pm_yes", "polymarket_yes", "poly_yes"),
        "kl_yes": _field(item, "kl_yes", "kalshi_yes"),
        "gross_spread_pct": _field(item, "gross_spread_pct", "spread_pct"),
        "net_spread_pct": _field(item, "net_spread_pct", "profit_pct", "net_profit_pct"),
        "two_leg_cost": _field(item, "two_leg_cost", "cost", "cost_per_unit"),
        "strategy": _field(item, "strategy", default="read-only-snapshot"),
    }


def _csv_cell(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip(" ").startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value


def format_opportunities_csv(opportunities: Iterable[Any]) -> str:
    """Serialize read-only spread opportunities to RFC 4180 CSV with formula escaping."""
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for opp in opportunities:
        writer.writerow({key: _csv_cell(value) for key, value in _feed_row(opp).items()})
    return buf.getvalue()


def format_webhook_payload(
    opportunities: Iterable[Any],
    *,
    min_net_spread_pct: float = 0.0,
    max_items: int = 10,
) -> dict[str, Any]:
    """Build a strictly read-only JSON payload suitable for Discord/Telegram/Slack webhooks."""
    filtered: list[dict[str, Any]] = []
    payload = {
        "service": "arbpulse",
        "mode": "read-only-informational",
        "disclaimer": DISCLAIMER,
        "count": 0,
        "opportunities": filtered,
    }
    if max_items <= 0:
        return payload

    for opp in opportunities:
        row = _feed_row(opp, default_event="Unknown")
        net = float(row["net_spread_pct"] or 0.0)
        if not math.isfinite(net) or net < min_net_spread_pct:
            continue
        filtered.append(
            {
                "event": str(row["event"])[:120],
                "pm_yes": row["pm_yes"],
                "kl_yes": row["kl_yes"],
                "net_spread_pct": round(net, 4),
                "two_leg_cost": row["two_leg_cost"],
            }
        )
        if len(filtered) >= max_items:
            break

    payload["count"] = len(filtered)
    return payload
