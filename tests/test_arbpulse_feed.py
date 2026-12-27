import csv
import io
from dataclasses import asdict

import pytest

from arb_scanner import ArbOpportunity, MarketPrice, find_arb_opportunities
from arbpulse_feed import DISCLAIMER, format_opportunities_csv, format_webhook_payload


def test_csv_export_header_and_rows():
    opps = [
        {
            "event": "BTC above 100k",
            "pm_yes": 0.43,
            "kl_yes": 0.55,
            "gross_spread_pct": 12.0,
            "net_spread_pct": 5.2,
            "two_leg_cost": 0.90,
            "strategy": "read-only-snapshot",
        }
    ]
    out = format_opportunities_csv(opps)
    lines = out.strip().splitlines()
    assert lines[0] == "event,pm_yes,kl_yes,gross_spread_pct,net_spread_pct,two_leg_cost,strategy"
    assert "BTC above 100k,0.43,0.55,12.0,5.2,0.9,read-only-snapshot" in lines[1]


def test_webhook_payload_filters_and_includes_disclaimer():
    opps = [
        {"event": "Low spread", "pm_yes": 0.5, "kl_yes": 0.51, "net_spread_pct": 0.5, "two_leg_cost": 0.99},
        {"event": "High spread", "pm_yes": 0.4, "kl_yes": 0.54, "net_spread_pct": 6.1, "two_leg_cost": 0.89},
    ]
    payload = format_webhook_payload(opps, min_net_spread_pct=2.0)
    assert payload["mode"] == "read-only-informational"
    assert payload["disclaimer"] == DISCLAIMER
    assert payload["count"] == 1
    assert payload["opportunities"][0]["event"] == "High spread"


@pytest.mark.parametrize("max_items", [0, -1])
def test_webhook_nonpositive_limit_does_not_consume_opportunities(max_items):
    def opportunities():
        pytest.fail("No opportunities should be read for a nonpositive limit")
        yield

    payload = format_webhook_payload(opportunities(), max_items=max_items)
    assert payload["count"] == 0
    assert payload["opportunities"] == []


@pytest.mark.parametrize("net", [float("nan"), float("inf"), float("-inf")])
def test_webhook_skips_nonfinite_net_spreads_before_counting_toward_limit(net):
    payload = format_webhook_payload([
        {"event": "Nonfinite spread", "net_spread_pct": net},
        {"event": "First eligible spread", "net_spread_pct": 2.0},
        {"event": "Above item limit", "net_spread_pct": 3.0},
    ], max_items=1)
    assert payload["count"] == 1
    assert [row["event"] for row in payload["opportunities"]] == ["First eligible spread"]


def test_scanner_opportunities_flow_into_csv_and_webhook():
    title = "Bitcoin above 100k in December?"
    poly = MarketPrice("polymarket", "btc-dec", title, 0.40, 0.62, 5000.0)
    kalshi = MarketPrice("kalshi", "KXBTC-DEC", title, 0.55, 0.48, 5000.0)
    [opportunity] = find_arb_opportunities([poly], [kalshi])
    assert isinstance(opportunity, ArbOpportunity)

    expected_csv = {
        "event": title,
        "pm_yes": "0.4",
        "kl_yes": "0.55",
        "gross_spread_pct": "15.0",
        "net_spread_pct": "11.41",  # (1 - (0.88 + 0.0176)) / 0.8976 * 100
        "two_leg_cost": "0.88",
        "strategy": "BUY PM YES + KL NO",
    }
    # The scanner's JSON output uses the same fields as the dataclass.
    for item in (opportunity, asdict(opportunity)):
        exported = format_opportunities_csv([item])
        assert list(csv.DictReader(io.StringIO(exported, newline=""))) == [expected_csv]

        payload = format_webhook_payload([item], min_net_spread_pct=11.0)
        assert payload["count"] == 1
        assert payload["opportunities"] == [{
            "event": title,
            "pm_yes": 0.4,
            "kl_yes": 0.55,
            "net_spread_pct": 11.41,
            "two_leg_cost": 0.88,
        }]
        assert format_webhook_payload([item], min_net_spread_pct=12.0)["count"] == 0


@pytest.mark.parametrize("title", [
    '=HYPERLINK("https://example.invalid","example")',
    "+text",
    "-text",
    "@text",
    "\ttext",
    "\rtext",
    "\ntext",
    "  =text",
])
def test_csv_neutralizes_formula_prefixes_in_text_cells(title):
    [row] = csv.DictReader(io.StringIO(format_opportunities_csv([
        {"title": title, "profit_pct": -2.5, "strategy": title}
    ]), newline=""))
    assert row["event"] == "'" + title
    assert row["strategy"] == "'" + title
    assert row["net_spread_pct"] == "-2.5"


def test_csv_preserves_embedded_carriage_return_in_one_cell():
    exported = format_opportunities_csv([{"event": "First line\rSecond line"}])
    [row] = csv.DictReader(io.StringIO(exported, newline=""))
    assert row["event"] == "First line\rSecond line"
