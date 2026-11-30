from __future__ import annotations

import unittest

from config import AppConfig
from scripts.update_metrics import compute_mdd_pct, update_daily_metrics


class TestMetrics(unittest.TestCase):
    def test_mdd_calculation(self) -> None:
        self.assertEqual(compute_mdd_pct([100, 110, 99, 105, 88, 120]), -20.0)

    def test_mfe_mae_continues_tracking_after_close(self) -> None:
        config = AppConfig()
        state = {}
        portfolio = {"initial_capital": 1_000_000.0, "cash": 1_000_000.0, "total_equity": 1_000_000.0, "holdings": []}
        # Trade entered on day 0 at 100.0 and already CLOSED on day 2
        trades_doc = {
            "trades": [
                {
                    "trade_id": "T20261101-01",
                    "ticker": "3017",
                    "name": "奇鋐",
                    "status": "CLOSED",
                    "entry_date": "2026-11-01",
                    "entry_price": 100.0,
                    "exit_date": "2026-11-03",
                    "exit_price": 103.0,
                    "realized_pnl": 4800.0,
                    "net_return_pct": 2.4,
                    "total_cost": 1200.0,
                    "attribution": {
                        "trading_days_tracked": 0,
                        "mfe_5d_pct": None,
                        "mae_5d_pct": None,
                        "mfe_10d_pct": None,
                        "mae_10d_pct": None,
                        "mfe_20d_pct": None,
                        "mae_20d_pct": None,
                        "daily_highs": [],
                        "daily_lows": [],
                    },
                }
            ]
        }
        nav_doc = {"records": []}

        # Feed 12 trading days after entry_date
        for day in range(2, 14):
            high = 100.0 + day  # reaches 106 by day 6 (5th tracked day), 113 by day 13
            low = 98.0 if day <= 5 else 95.0
            snap = {
                "date": f"2026-11-{day:02d}",
                "benchmarks": {
                    "0050_close": 180.0 + day,
                    "0050_adj_close": None,
                    "0050_dividend_adjusted": False,
                    "otc_close": 250.0 + day,
                    "taiex_close": 23000.0 + day * 10,
                    "exm_daily_return_pct": 0.2,
                },
                "stocks": {
                    "3017": {"open": 101.0, "high": high, "low": low, "close": 102.0}
                },
            }
            update_daily_metrics(
                state=state,
                portfolio=portfolio,
                trades_doc=trades_doc,
                nav_doc=nav_doc,
                snapshot=snap,
                config=config,
            )

        attr = trades_doc["trades"][0]["attribution"]
        self.assertEqual(attr["trading_days_tracked"], 12)
        # Days 2..6 (5 tracked days): highs = 102..106 -> mfe_5d = +6.0%, lows = 98,98,98,98,95 -> mae_5d = -5.0%
        self.assertEqual(attr["mfe_5d_pct"], 6.0)
        self.assertEqual(attr["mae_5d_pct"], -5.0)
        # Days 2..11 (10 tracked days): highs up to 111 -> mfe_10d = +11.0%
        self.assertEqual(attr["mfe_10d_pct"], 11.0)
        # Day 12 tracked -> mfe_20d rolling = +13.0%
        self.assertEqual(attr["mfe_20d_pct"], 13.0)
        self.assertEqual(portfolio["summary"]["win_rate_pct"], 100.0)
        self.assertGreater(nav_doc["records"][-1]["benchmark_exm_pct"], 0.0)


if __name__ == "__main__":
    unittest.main()
