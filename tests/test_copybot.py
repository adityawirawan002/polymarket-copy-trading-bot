"""Unit and live read-only smoke tests for sharp_copybot."""

from __future__ import annotations

import contextlib
import io
import json
import os
import unittest
from urllib.parse import urlparse

from sharp_copybot.cli import main as cli_main
from sharp_copybot.client import (
    EIP712_CLOB_V2_TYPES,
    SharpClient,
    build_clob_v2_order_payload,
    compute_clob_v2_amounts,
)
from sharp_copybot.risk import (
    PositionChange,
    PositionDiffTracker,
    RiskConfig,
    evaluate_copy_trade,
    quarter_kelly_usd,
    simulate_orderbook_slippage_bps,
)

MOCK_BUILDER_CODE = "0xa5fb30003b1d2a747f6bfe19a75976b0ef9641641d351e20ee205c81adad1a88"
SAMPLE_WALLET = "0x4bff30af91642dc7d2b19a8664378fe55c45fc26"
SAMPLE_TOKEN = "599257905316686548856041213470926576543065548187271367843426084703348719616"


def make_mock_client(routes: dict[str, dict]) -> SharpClient:
    def fake_get(url: str, timeout: float, headers: dict[str, str]) -> tuple[int, str]:
        parsed = urlparse(url)
        payload = routes.get(parsed.path)
        if payload is None:
            return 404, json.dumps({"ok": False, "error": f"Unknown route {parsed.path}"})
        return 200, json.dumps(payload)

    return SharpClient(base_url="https://mock.sharp.test", http_get=fake_get)


class TestRiskEngine(unittest.TestCase):
    def test_quarter_kelly_sizing_and_cap(self) -> None:
        # p = 0.50, win_prob = 0.60 => full Kelly = (0.60 - 0.50)/(1 - 0.50) = 0.20
        # Quarter-Kelly = 0.05 * $1000 = $50 -> capped to max_usd_per_trade=25.0
        capped = quarter_kelly_usd(
            bankroll_usd=1000.0,
            market_price=0.50,
            win_prob=0.60,
            kelly_fraction=0.25,
            max_usd_per_trade=25.0,
        )
        self.assertEqual(capped, 25.0)

        # Smaller bankroll ($200) -> 0.05 * 200 = $10.00
        uncapped = quarter_kelly_usd(
            bankroll_usd=200.0,
            market_price=0.50,
            win_prob=0.60,
            kelly_fraction=0.25,
            max_usd_per_trade=25.0,
        )
        self.assertEqual(uncapped, 10.0)

        # Zero/negative edge returns 0
        self.assertEqual(
            quarter_kelly_usd(bankroll_usd=500.0, market_price=0.65, win_prob=0.60),
            0.0,
        )

    def test_orderbook_slippage_simulation(self) -> None:
        asks = [
            {"price": 0.50, "size": 20.0},  # $10 notional
            {"price": 0.52, "size": 100.0},  # $52 notional
        ]
        vwap, slip_bps, filled = simulate_orderbook_slippage_bps(asks, size_usd=20.0, reference_price=0.50, side="BUY")
        self.assertTrue(filled)
        self.assertGreater(vwap, 0.50)
        self.assertGreater(slip_bps, 150.0)

    def test_risk_guardrails_block_and_approve(self) -> None:
        cfg = RiskConfig(
            max_usd_per_trade=20.0,
            max_total_exposure_usd=50.0,
            max_slippage_bps=120,
            min_whale_pnl_usd=25_000.0,
        )
        change = PositionChange(
            event_type="NEW_OPEN",
            token_id=SAMPLE_TOKEN,
            outcome="Yes",
            title="Will BTC exceed $150k?",
            slug="btc-150k",
            prev_size=0.0,
            new_size=500.0,
            delta_shares=500.0,
            cur_price=0.50,
            avg_price=0.50,
            delta_usd=250.0,
            current_value_usd=250.0,
        )

        # Approved case
        ok = evaluate_copy_trade(
            change=change,
            config=cfg,
            current_exposure_usd=10.0,
            bankroll_usd=500.0,
            whale_pnl_usd=100_000.0,
            slippage_bps=40.0,
            win_prob=0.58,
        )
        self.assertTrue(ok.approved)
        self.assertEqual(ok.recommended_usd, 20.0)
        self.assertEqual(ok.recommended_shares, 40.0)

        # Blocked by low whale PnL + high slippage + exposure cap
        blocked = evaluate_copy_trade(
            change=change,
            config=cfg,
            current_exposure_usd=50.0,
            bankroll_usd=500.0,
            whale_pnl_usd=5_000.0,
            slippage_bps=250.0,
        )
        self.assertFalse(blocked.approved)
        joined = " ".join(blocked.reasons)
        self.assertIn("whale_pnl_below_min", joined)
        self.assertIn("slippage_exceeds_max", joined)
        self.assertIn("total_exposure_cap_reached", joined)

    def test_position_diff_tracker_no_duplicate_firing(self) -> None:
        tracker = PositionDiffTracker(min_delta_shares=2.0, min_delta_usd=5.0)
        snap1 = [
            {
                "tokenId": SAMPLE_TOKEN,
                "outcome": "Yes",
                "title": "Market A",
                "slug": "market-a",
                "size": 100.0,
                "curPrice": 0.50,
                "avgPrice": 0.48,
                "currentValueUsd": 50.0,
            }
        ]
        # First poll detects NEW_OPEN
        ev1 = tracker.update(snap1)
        self.assertEqual(len(ev1), 1)
        self.assertEqual(ev1[0].event_type, "NEW_OPEN")
        self.assertEqual(ev1[0].delta_shares, 100.0)

        # Identical second poll must NOT re-fire
        ev2 = tracker.update(snap1)
        self.assertEqual(ev2, [])

        # Size increase emits SIZE_INCREASE with exact delta
        snap3 = [dict(snap1[0], size=160.0, currentValueUsd=80.0)]
        ev3 = tracker.update(snap3)
        self.assertEqual(len(ev3), 1)
        self.assertEqual(ev3[0].event_type, "SIZE_INCREASE")
        self.assertEqual(ev3[0].prev_size, 100.0)
        self.assertEqual(ev3[0].delta_shares, 60.0)

        # Repeating snap3 must NOT re-fire
        self.assertEqual(tracker.update(snap3), [])

        # Closing and reopening emits a clean NEW_OPEN again
        self.assertEqual(tracker.update([]), [])
        ev5 = tracker.update(snap1)
        self.assertEqual(len(ev5), 1)
        self.assertEqual(ev5[0].event_type, "NEW_OPEN")


class TestClobV2OrderBuilder(unittest.TestCase):
    def test_compute_clob_v2_amounts_buy_and_sell(self) -> None:
        buy = compute_clob_v2_amounts(side="BUY", price=0.40, usd=20.0, tick_size="0.01")
        self.assertEqual(buy["shares"], 50.0)
        self.assertEqual(buy["makerAmount"], 20_000_000)
        self.assertEqual(buy["takerAmount"], 50_000_000)
        self.assertEqual(buy["sideInt"], 0)

        sell = compute_clob_v2_amounts(side="SELL", price=0.60, shares=25.0, tick_size="0.01")
        self.assertEqual(sell["notionalUsd"], 15.0)
        self.assertEqual(sell["makerAmount"], 25_000_000)
        self.assertEqual(sell["takerAmount"], 15_000_000)
        self.assertEqual(sell["sideInt"], 1)

    def test_build_order_uses_dynamic_builder_code_and_eip712_schema(self) -> None:
        client = make_mock_client(
            {
                "/api/builder/config": {
                    "ok": True,
                    "chainId": 137,
                    "builderCode": MOCK_BUILDER_CODE,
                    "builderCodeActive": True,
                    "takerFeeBps": 15,
                    "makerFeeBps": 5,
                    "disclosure": "Non-custodial CLOB V2. 15 bps taker / 5 bps maker.",
                },
                "/api/trade/context": {
                    "ok": True,
                    "assetId": SAMPLE_TOKEN,
                    "tickSize": "0.01",
                    "minOrderSize": "5",
                    "bestBid": 0.54,
                    "bestAsk": 0.55,
                    "midpoint": 0.545,
                    "spread": 0.01,
                    "domain": {
                        "name": "Polymarket CTF Exchange",
                        "version": "3",
                        "chainId": 137,
                        "verifyingContract": "0xe3333700cA9d93003F00f0F71f8515005F6c00Aa",
                    },
                },
            }
        )
        built = build_clob_v2_order_payload(
            client,
            token_id=SAMPLE_TOKEN,
            side="BUY",
            price=0.55,
            usd=27.5,
            order_type="FAK",
            salt=123456,
            timestamp_ms=1798222780000,
        )
        self.assertTrue(built["nonCustodial"])
        self.assertTrue(built["unsigned"])
        self.assertEqual(built["builder"]["builderCode"], MOCK_BUILDER_CODE)
        self.assertEqual(built["builder"]["takerFeeBps"], 15)
        self.assertEqual(built["builder"]["makerFeeBps"], 5)
        self.assertEqual(built["builder"]["appliedFeeBps"], 15)
        td = built["typedData"]
        self.assertEqual(td["primaryType"], "Order")
        self.assertEqual(td["types"], EIP712_CLOB_V2_TYPES)
        self.assertEqual(td["domain"]["chainId"], 137)
        self.assertEqual(td["message"]["builder"], MOCK_BUILDER_CODE)
        self.assertEqual(td["message"]["tokenId"], int(SAMPLE_TOKEN))
        self.assertEqual(td["message"]["salt"], 123456)
        self.assertEqual(td["message"]["makerAmount"], 27_500_000)
        self.assertEqual(td["message"]["takerAmount"], 50_000_000)


class TestOfflineCli(unittest.TestCase):
    def setUp(self) -> None:
        self.client = make_mock_client(
            {
                "/api/builder/config": {
                    "ok": True,
                    "chainId": 137,
                    "builderCode": MOCK_BUILDER_CODE,
                    "builderCodeActive": True,
                    "takerFeeBps": 15,
                    "makerFeeBps": 5,
                    "disclosure": "Non-custodial CLOB V2 · 15 bps taker / 5 bps maker.",
                },
                "/api/leaderboard/whales": {
                    "ok": True,
                    "timePeriod": "week",
                    "sortBy": "PNL",
                    "whales": [
                        {
                            "rank": 1,
                            "name": "Sassy-Bucket",
                            "address": SAMPLE_WALLET,
                            "pnlUsd": 2063635.99,
                            "volumeUsd": 14178183.25,
                        }
                    ],
                },
                "/api/wallet/mirror": {
                    "ok": True,
                    "address": SAMPLE_WALLET,
                    "name": "Sassy-Bucket",
                    "summary": {"openPositions": 1, "totalValueUsd": 5000.0, "totalUnrealizedPnlUsd": 420.5},
                    "positions": [
                        {
                            "tokenId": SAMPLE_TOKEN,
                            "outcome": "Yes",
                            "title": "Spurs vs. Knicks",
                            "slug": "nba-sas-nyk",
                            "size": 1000.0,
                            "avgPrice": 0.50,
                            "curPrice": 0.55,
                            "currentValueUsd": 550.0,
                            "cashPnl": 50.0,
                        }
                    ],
                },
                "/api/disputes": {
                    "ok": True,
                    "summary": {"disputedCount": 2, "proposedCount": 5},
                    "opportunities": [
                        {
                            "question": "Will Satoshi move any Bitcoin in 2026?",
                            "slug": "satoshi-2026",
                            "status": "disputed",
                            "disputeRounds": 15,
                            "yesPrice": 0.0125,
                            "noPrice": 0.9875,
                            "challengeSpreadPct": 1.25,
                            "disputeScore": 85,
                        }
                    ],
                },
                "/api/trade/context": {
                    "ok": True,
                    "assetId": SAMPLE_TOKEN,
                    "tickSize": "0.01",
                    "minOrderSize": "5",
                    "bestBid": 0.54,
                    "bestAsk": 0.55,
                    "midpoint": 0.545,
                    "asks": [{"price": 0.55, "size": 5000.0}],
                    "domain": {
                        "name": "Polymarket CTF Exchange",
                        "version": "3",
                        "chainId": 137,
                        "verifyingContract": "0xe3333700cA9d93003F00f0F71f8515005F6c00Aa",
                    },
                },
            }
        )

    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_main(argv, client=self.client)
        return code, out.getvalue(), err.getvalue()

    def test_cli_commands_offline(self) -> None:
        code, out, _ = self._run(["whales", "--limit", "1"])
        self.assertEqual(code, 0)
        self.assertIn("Sassy-Bucket", out)

        code, out, _ = self._run(["mirror", SAMPLE_WALLET])
        self.assertEqual(code, 0)
        self.assertIn("Spurs vs. Knicks", out)

        code, out, _ = self._run(["uma", "--limit", "1"])
        self.assertEqual(code, 0)
        self.assertIn("UMA ORACLEWATCH RADAR", out)

        code, out, _ = self._run(
            ["watch", "--wallet", SAMPLE_WALLET, "--budget", "50", "--dry-run", "--json"]
        )
        self.assertEqual(code, 0)
        parsed = json.loads(out)
        self.assertTrue(parsed["dryRun"])
        self.assertEqual(parsed["builderCode"], MOCK_BUILDER_CODE)
        self.assertEqual(len(parsed["cycles"][0]["events"]), 1)
        self.assertTrue(parsed["cycles"][0]["events"][0]["approved"])
        self.assertTrue(parsed["cycles"][0]["events"][0]["orderPayload"]["unsigned"])

        code, out, _ = self._run(
            ["build-order", "--token-id", SAMPLE_TOKEN, "--side", "BUY", "--price", "0.55", "--usd", "20", "--json"]
        )
        self.assertEqual(code, 0)
        order = json.loads(out)
        self.assertEqual(order["typedData"]["message"]["builder"], MOCK_BUILDER_CODE)
        self.assertTrue(order["nonCustodial"])

        # --execute without POLY_PRIVATE_KEY must safely fail
        saved = os.environ.pop("POLY_PRIVATE_KEY", None)
        try:
            code, _, err = self._run(
                ["build-order", "--token-id", SAMPLE_TOKEN, "--side", "BUY", "--price", "0.55", "--usd", "20", "--execute"]
            )
            self.assertEqual(code, 1)
            self.assertIn("POLY_PRIVATE_KEY", err)
        finally:
            if saved is not None:
                os.environ["POLY_PRIVATE_KEY"] = saved


@unittest.skipIf(os.environ.get("SHARP_SKIP_LIVE") == "1", "Live smoke tests skipped via SHARP_SKIP_LIVE=1")
class TestLiveSharpSmoke(unittest.TestCase):
    def test_live_readonly_endpoints_and_build_order(self) -> None:
        client = SharpClient()
        cfg = client.get_builder_config()
        self.assertTrue(cfg.get("ok"))
        self.assertTrue(cfg.get("builderCodeActive"))
        self.assertEqual(cfg.get("takerFeeBps"), 15)
        self.assertEqual(cfg.get("makerFeeBps"), 5)
        self.assertTrue(str(cfg.get("builderCode", "")).startswith("0x"))

        whales = client.get_whales(limit=3)
        self.assertTrue(whales.get("ok"))
        self.assertGreaterEqual(len(whales.get("whales") or []), 1)

        disputes = client.get_disputes(limit=2)
        self.assertTrue(disputes.get("ok"))
        opps = disputes.get("opportunities") or []
        self.assertGreaterEqual(len(opps), 1)

        # Build an unsigned CLOB V2 EIP-712 payload against a real live market tokenId
        token_ids = opps[0].get("clobTokenIds") or []
        if token_ids:
            built = build_clob_v2_order_payload(
                client,
                token_id=str(token_ids[0]),
                side="BUY",
                price=0.50,
                usd=10.0,
            )
            self.assertTrue(built["unsigned"])
            self.assertTrue(built["nonCustodial"])
            self.assertEqual(built["typedData"]["message"]["builder"], cfg["builderCode"].lower())
            self.assertEqual(built["typedData"]["domain"]["chainId"], 137)


if __name__ == "__main__":
    unittest.main()
