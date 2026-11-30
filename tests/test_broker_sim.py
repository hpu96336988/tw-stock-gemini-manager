from __future__ import annotations

import unittest

from config import AppConfig
from scripts.broker_sim import simulate_trading_day


class TestBrokerSim(unittest.TestCase):
    def setUp(self) -> None:
        self.config = AppConfig(
            initial_capital=1_000_000.0,
            max_position_pct=20.0,
            max_holdings=8,
            max_0050_pct=100.0,
            buy_cost_rate=0.0015,
            sell_cost_rate=0.0045,
            lot_size=1,
        )

    def test_buy_then_flat_sell_deducts_0_6_percent_cost(self) -> None:
        portfolio = {
            "cash": 1_000_000.0,
            "total_equity": 1_000_000.0,
            "holdings": [],
            "pending_orders": [
                {
                    "action": "BUY",
                    "ticker": "3017",
                    "name": "奇鋐",
                    "allocation_pct": 20.0,
                    "trigger_price_max": 100.0,
                    "target_price": 120.0,
                    "stop_loss": 92.0,
                    "catalyst_2_4w": "下週公告月營收預期創高且投信連買",
                    "invalidation_short_term": "跌破 92 或投信連賣 3 日",
                }
            ],
        }
        trades_doc = {"trades": []}

        # Day 1: Buy fills at 100.0
        snap_d1 = {
            "date": "2026-11-10",
            "stocks": {
                "3017": {"ticker": "3017", "name": "奇鋐", "open": 100.0, "high": 102.0, "low": 99.0, "close": 100.0}
            },
        }
        ev1 = simulate_trading_day(portfolio=portfolio, trades_doc=trades_doc, snapshot=snap_d1, config=self.config)
        self.assertEqual(ev1[0]["type"], "BUY")
        self.assertEqual(len(portfolio["holdings"]), 1)
        shares = portfolio["holdings"][0]["shares"]
        self.assertEqual(shares, 2000)  # 20% of 1,000,000 / 100 = 2000 shares
        self.assertAlmostEqual(portfolio["holdings"][0]["buy_fee"], 300.0, places=2)  # 200,000 * 0.0015

        # Day 2: Explicit SELL at same price 100.0 -> total fee must be 0.6% = 1,200 NTD
        portfolio["pending_orders"] = [
            {
                "action": "SELL",
                "ticker": "3017",
                "name": "奇鋐",
                "allocation_pct": 0,
                "catalyst_2_4w": "籌碼轉弱主動換股",
                "invalidation_short_term": "投信轉賣",
            }
        ]
        snap_d2 = {
            "date": "2026-11-11",
            "stocks": {
                "3017": {"ticker": "3017", "name": "奇鋐", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}
            },
        }
        ev2 = simulate_trading_day(portfolio=portfolio, trades_doc=trades_doc, snapshot=snap_d2, config=self.config)
        self.assertEqual(ev2[0]["type"], "SELL")
        self.assertEqual(len(portfolio["holdings"]), 0)
        self.assertAlmostEqual(portfolio["cash"], 998_800.0, places=2)  # 1,000,000 - 1,200
        tr = trades_doc["trades"][0]
        self.assertEqual(tr["status"], "CLOSED")
        self.assertAlmostEqual(tr["total_cost"], 1200.0, places=2)
        self.assertAlmostEqual(tr["realized_pnl"], -1200.0, places=2)
        self.assertAlmostEqual(tr["net_return_pct"], -0.60, places=2)

    def test_gap_down_stop_loss_and_0050_cap(self) -> None:
        cfg_capped = AppConfig(max_0050_pct=10.0, max_position_pct=20.0)
        portfolio = {
            "cash": 800_000.0,
            "total_equity": 1_000_000.0,
            "holdings": [
                {
                    "trade_id": "T20261101-01",
                    "ticker": "3163",
                    "name": "波若威",
                    "shares": 2000,
                    "avg_cost": 100.0,
                    "buy_fee": 300.0,
                    "current_price": 100.0,
                    "stop_loss": 95.0,
                    "target_price": 120.0,
                    "holding_days": 2,
                    "is_0050": False,
                }
            ],
            "pending_orders": [
                {
                    "action": "BUY",
                    "ticker": "2330",
                    "name": "台積電",
                    "allocation_pct": 20.0,
                    "trigger_price_max": 1000.0,
                    "target_price": 1150.0,
                    "stop_loss": 950.0,
                    "catalyst_2_4w": "法說會前夕先進製程產能滿載催化",
                    "invalidation_short_term": "跌破 950 支撐",
                }
            ],
        }
        trades_doc = {
            "trades": [
                {
                    "trade_id": "T20261101-01",
                    "ticker": "3163",
                    "name": "波若威",
                    "status": "OPEN",
                    "entry_date": "2026-11-01",
                    "entry_price": 100.0,
                    "shares": 2000,
                    "buy_fee": 300.0,
                    "sell_fee": 0.0,
                    "total_cost": 300.0,
                }
            ]
        }

        # 3163 gaps down to 90 (< stop 95) -> fills honestly at 90; 2330 capped at 10% of equity
        snap = {
            "date": "2026-11-05",
            "stocks": {
                "3163": {"ticker": "3163", "name": "波若威", "open": 90.0, "high": 94.0, "low": 89.0, "close": 91.0, "is_0050": False},
                "2330": {"ticker": "2330", "name": "台積電", "open": 990.0, "high": 1010.0, "low": 985.0, "close": 1000.0, "is_0050": True},
            },
        }
        events = simulate_trading_day(portfolio=portfolio, trades_doc=trades_doc, snapshot=snap, config=cfg_capped)
        sell_ev = next(e for e in events if e["type"] == "SELL")
        self.assertEqual(sell_ev["price"], 90.0)
        buy_ev = next(e for e in events if e["type"] == "BUY")
        # Equity after stop-loss ~979k -> 10% cap ~97.9k -> ~98 shares at 990
        self.assertLessEqual(buy_ev["shares"] * buy_ev["price"], 100_000.0)


if __name__ == "__main__":
    unittest.main()
