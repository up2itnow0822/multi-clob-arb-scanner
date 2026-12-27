#!/usr/bin/env python3
"""
Red-Team Security & Reliability Regression Suite for multi-clob-arb-scanner
---------------------------------------------------------------------------
Tests all 8 findings discovered during the 2026-12-04 adversarial audit:
  1. ReadOnlySession blocks POST/PUT/DELETE/PATCH and non-HTTPS schemes
  2. Secret-redaction sink strips API keys, Bearer tokens, and PEM keys
  3. ZeroDivisionError & NaN/Inf/out-of-bounds price corruption rejected cleanly
  4. Real two-leg YES+NO cost math (rejects fantasy 1-YES fake arbs!)
  5. load_config deep-copies DEFAULT_CONFIG (no cross-call credential leak)
  6. ANSI escape / control-char injection sanitized on untrusted titles
  7. Pure JSON stdout in --output json mode (no banner pollution)
  8. Punctuation-normalized matching + cross-keyword deduplication + Kalshi v2 client
"""
from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import arb_scanner as scanner  # noqa: E402


class TestMultiClobRedTeam(unittest.TestCase):
    def test_01_readonly_session_blocks_write_methods_and_http(self) -> None:
        sess = scanner.ReadOnlySession()
        for bad_method in ("POST", "PUT", "DELETE", "PATCH"):
            with self.assertRaises(PermissionError):
                sess.request(bad_method, "https://api.elections.kalshi.com/trade-api/v2/orders")
        with self.assertRaises(PermissionError):
            sess.request("GET", "http://insecure.example.com/markets")

    def test_02_secret_redaction_strips_keys_headers_and_pem(self) -> None:
        raw = (
            "Failed KALSHI-ACCESS-KEY=my_super_secret_12345 Bearer eyJhbGciOi.secret.token "
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----"
        )
        red = scanner.redact_secrets(raw, extra_secrets=["my_super_secret_12345"])
        self.assertNotIn("my_super_secret_12345", red)
        self.assertNotIn("eyJhbGciOi.secret.token", red)
        self.assertNotIn("MIIEowIBAAKCAQEA", red)
        self.assertIn("<REDACTED>", red)

    def test_03_nan_inf_zero_division_and_bounds_rejected(self) -> None:
        bad_poly = [
            scanner.MarketPrice("polymarket", "s1", "Will Bitcoin reach 150k December?", 0.0, 1.0, 1000.0),
            scanner.MarketPrice("polymarket", "s2", "Will Bitcoin reach 150k December?", float("nan"), 0.5, 1000.0),
            scanner.MarketPrice("polymarket", "s3", "Will Bitcoin reach 150k December?", float("inf"), 0.5, 1000.0),
            scanner.MarketPrice("polymarket", "s4", "Will Bitcoin reach 150k December?", -0.2, 1.2, 1000.0),
        ]
        kalshi = [
            scanner.MarketPrice("kalshi", "K1", "Will Bitcoin reach 150k December", 0.5, 0.5, 1000.0),
        ]
        # Must NOT raise ZeroDivisionError and must return 0 bogus opportunities
        opps = scanner.find_arb_opportunities(bad_poly, kalshi, min_spread_pct=1.0, min_word_overlap=3)
        self.assertEqual(opps, [])

    def test_04_honest_two_leg_cost_rejects_fake_spread_arb(self) -> None:
        # Old code assumed NO = 1 - YES -> thought 0.40 + (1 - 0.55) = 0.85 was an arb!
        # Real wide-spread orderbook: PM YES=0.40, PM NO=0.65; KL YES=0.55, KL NO=0.62
        # Leg A: 0.40 + 0.62 = 1.02 (>= 1.0, NO arb!); Leg B: 0.55 + 0.65 = 1.20 (NO arb!)
        pm = [scanner.MarketPrice("polymarket", "p1", "Bitcoin above 100k end December", 0.40, 0.65, 5000.0)]
        kl = [scanner.MarketPrice("kalshi", "K1", "Bitcoin above 100k end December", 0.55, 0.62, 5000.0)]
        self.assertEqual(scanner.find_arb_opportunities(pm, kl, min_spread_pct=3.0), [])

        # Real arb: PM YES=0.40, PM NO=0.62; KL YES=0.55, KL NO=0.48 -> Leg A = 0.88 (< 1.0!)
        kl_real = [scanner.MarketPrice("kalshi", "K2", "Bitcoin above 100k end December?", 0.55, 0.48, 5000.0)]
        opps = scanner.find_arb_opportunities(pm, kl_real, min_spread_pct=3.0)
        self.assertEqual(len(opps), 1)
        self.assertAlmostEqual(opps[0].cost_per_unit, 0.88, places=4)
        self.assertEqual(opps[0].strategy, "BUY PM YES + KL NO")
        self.assertGreater(opps[0].net_profit_pct, 10.0)
        self.assertLess(opps[0].net_profit_pct, opps[0].implied_profit_pct)  # fees applied

    def test_05_load_config_does_not_mutate_global_defaults(self) -> None:
        with patch.dict(os.environ, {"KALSHI_API_KEY_ID": "temp_secret_id", "KALSHI_PRIVATE_KEY_PATH": "/tmp/k.pem"}):
            c1 = scanner.load_config(None)
            self.assertEqual(c1["kalshi"]["api_key_id"], "temp_secret_id")
        # Global DEFAULT_CONFIG must remain completely unmutated!
        self.assertIsNone(scanner.DEFAULT_CONFIG["kalshi"]["api_key_id"])
        self.assertIsNone(scanner.DEFAULT_CONFIG["kalshi"]["private_key_path"])

    def test_06_ansi_escape_injection_sanitized(self) -> None:
        dirty = "\x1b[31mFAKE ALERT\x1b[0m\n\rBitcoin above 100k"
        clean = scanner.sanitize_text(dirty)
        self.assertNotIn("\x1b", clean)
        self.assertNotIn("\n", clean)
        self.assertIn("Bitcoin above 100k", clean)

    def test_07_kalshi_v2_public_fetch_and_pure_json_stdout(self) -> None:
        mock_poly_resp = MagicMock()
        mock_poly_resp.json.return_value = [
            {"slug": "btc-100k", "question": "Will Bitcoin exceed 100k in December?", "outcomePrices": '["0.40", "0.62"]', "volume": "50000"}
        ]
        mock_kalshi_resp = MagicMock()
        mock_kalshi_resp.json.return_value = {
            "markets": [
                {"ticker": "KXBTC-100K", "title": "Will Bitcoin exceed 100k in December", "yes_ask": 55, "no_ask": 48, "volume": 12000}
            ]
        }

        cfg = scanner.load_config(None)
        cfg["keywords"] = ["bitcoin", "december"]  # overlapping keywords must dedupe!
        cfg["output_format"] = "json"

        with patch.object(scanner.ReadOnlySession, "get", side_effect=[mock_poly_resp, mock_kalshi_resp, mock_poly_resp, mock_kalshi_resp]):
            buf = io.StringIO()
            with redirect_stdout(buf):
                opps = scanner.run_scan(cfg, quiet=True)
                scanner.print_json(opps)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(len(parsed), 1)  # deduplicated across both keywords!
            self.assertEqual(parsed[0]["kalshi_ticker"], "KXBTC-100K")


def _kalshi_page(markets, cursor=""):
    response = MagicMock()
    response.json.return_value = {"markets": markets, "cursor": cursor}
    return response


def _kalshi_market(ticker, title="Bitcoin above 100k December", **quotes):
    return {"ticker": ticker, "title": title, **quotes}


@pytest.mark.parametrize("quotes, expected", [
    ({"yes_ask": 1, "no_ask": "99"}, (0.01, 0.99)),
    ({"yes_ask_dollars": "0.0125", "yes_ask": 50, "no_ask_dollars": "0.9875"}, (0.0125, 0.9875)),
    ({"yes_ask": "1", "no_ask_dollars": "0.9900"}, (0.01, 0.99)),
    ({"yes_ask_dollars": "1.00", "no_ask": 1}, (None, 0.01)),
])
def test_kalshi_uses_units_declared_by_ask_field(quotes, expected):
    client = scanner.KalshiClient()
    with patch.object(client.session, "get", return_value=_kalshi_page([_kalshi_market("K1", **quotes)])):
        [market] = client.fetch_markets("bitcoin")
    assert (market.yes_price, market.no_price) == expected


def test_kalshi_paginates_to_match_limit():
    client = scanner.KalshiClient()
    pages = [
        _kalshi_page([_kalshi_market("ETH", "Ethereum by December", yes_ask=30, no_ask=70)], "page-2"),
        _kalshi_page([_kalshi_market("BTC1", yes_ask=30, no_ask=70)], "page-3"),
        _kalshi_page([_kalshi_market("BTC2", yes_ask=40, no_ask=60)], "unused"),
    ]
    with patch.object(client.session, "get", side_effect=pages) as get:
        markets = client.fetch_markets("bitcoin", limit=2)
    assert [market.event_slug for market in markets] == ["BTC1", "BTC2"]
    assert [call.kwargs["params"].get("cursor") for call in get.call_args_list] == [None, "page-2", "page-3"]
    assert all(call.kwargs["params"]["status"] == "open" for call in get.call_args_list)


@pytest.mark.parametrize("last_cursor", ["", "page-2"])
def test_kalshi_pagination_stops_at_exhaustion_or_repeated_cursor(last_cursor):
    client = scanner.KalshiClient()
    pages = [
        _kalshi_page([_kalshi_market("BTC", yes_ask=25, no_ask=75)], "page-2"),
        _kalshi_page([], last_cursor),
    ]
    with patch.object(client.session, "get", side_effect=pages) as get:
        markets = client.fetch_markets("bitcoin", limit=3)
    assert [market.event_slug for market in markets] == ["BTC"]
    assert get.call_count == 2


@pytest.mark.parametrize("no_quote", [{}, {"no_ask": 0}, {"no_ask_dollars": "0.0000", "no_ask": 30}])
def test_kalshi_missing_no_ask_cannot_be_purchased_at_its_bid(no_quote):
    client = scanner.KalshiClient()
    page = _kalshi_page([_kalshi_market("BTC", yes_ask=60, no_bid=30, **no_quote)])
    with patch.object(client.session, "get", return_value=page):
        [market] = client.fetch_markets("bitcoin")
    assert market.no_price is None
    poly = scanner.MarketPrice("polymarket", "btc", market.event_title, 0.40, 0.65, 0)
    assert scanner.find_arb_opportunities([poly], [market]) == []


def test_scanner_uses_available_no_ask_when_kalshi_yes_is_missing(capsys):
    title = "Bitcoin above 100k December"
    poly = scanner.MarketPrice("polymarket", "btc", title, 0.40, 0.65, 0)
    kalshi = scanner.MarketPrice("kalshi", "BTC", title, None, 0.50, 0)
    [opp] = scanner.find_arb_opportunities([poly], [kalshi])
    assert opp.strategy == "BUY PM YES + KL NO"
    assert opp.kalshi_yes is None
    assert opp.spread_pct == 15.0
    scanner.print_table([opp])
    assert "N/A" in capsys.readouterr().out
    scanner.print_json([opp])
    assert json.loads(capsys.readouterr().out)[0]["kalshi_yes"] is None


def test_scanner_excludes_positive_gross_spread_when_fees_exceed_it():
    title = "Bitcoin above 100k December"
    poly = scanner.MarketPrice("polymarket", "btc", title, 0.49, 0.52, 0)
    kalshi = scanner.MarketPrice("kalshi", "BTC", title, 0.53, 0.50, 0)
    assert len(scanner.find_arb_opportunities([poly], [kalshi], poly_fee_pct=0, kalshi_fee_pct=0)) == 1
    assert scanner.find_arb_opportunities([poly], [kalshi], poly_fee_pct=2, kalshi_fee_pct=2) == []


def test_scanner_prefers_lower_fee_inclusive_cost_with_asymmetric_rates():
    title = "Bitcoin above 100k December"
    poly = scanner.MarketPrice("polymarket", "btc", title, 0.65, 0.20, 0)
    kalshi = scanner.MarketPrice("kalshi", "BTC", title, 0.70, 0.24, 0)
    [opp] = scanner.find_arb_opportunities([poly], [kalshi], poly_fee_pct=10, kalshi_fee_pct=0)
    assert opp.strategy == "BUY KL YES + PM NO"
    assert opp.cost_per_unit == 0.90
    assert opp.net_profit_pct == 8.70  # (1 - (0.70 + 0.20 + 0.02)) / 0.92


if __name__ == "__main__":
    unittest.main(verbosity=2)
