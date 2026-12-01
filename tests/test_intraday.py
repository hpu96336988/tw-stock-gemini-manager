from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import AppConfig
from run_intraday import run_intraday_pipeline
from scripts.broker_sim import simulate_trading_day


class _FakeIntradayFetcher:
    def __init__(self, stocks: Dict[str, Dict[str, Any]]) -> None:
        self.stocks = stocks

    def build_intraday_snapshot(
        self,
        ticker_markets: List[Tuple[str, Optional[str]]],
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        dt = now or datetime(2026, 12, 2, 9, 35)
        return {
            "date": dt.strftime("%Y-%m-%d"),
            "timestamp": dt.strftime("%Y-%m-%d %H:%M:%S"),
            "is_intraday": True,
            "stocks": self.stocks,
        }


class TestIntradayExecution(unittest.TestCase):
    def test_three_passes_0935_1250_1630_no_duplicate_fills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig(
                base_dir=root,
                data_dir=root / "data",
                docs_data_dir=root / "docs" / "data",
                cache_dir=root / "data" / "market_cache",
                logs_dir=root / "logs",
                auto_git_push=False,
            )
            cfg.data_dir.mkdir(parents=True, exist_ok=True)

            # Seed portfolio with 1 existing holding (6285) + 1 UPDATE_STOP + 2 pending BUYs (2455, 6670)
            portfolio_init = {
                "as_of_date": "2026-12-01",
                "initial_capital": 1_000_000.0,
                "cash": 800_000.0,
                "total_equity": 1_000_000.0,
                "market_view": "test",
                "holdings": [
                    {
                        "trade_id": "T20261130-01",
                        "ticker": "6285",
                        "name": "啟碁",
                        "market": "TWSE",
                        "entry_date": "2026-11-30",
                        "shares": 1000,
                        "avg_cost": 200.0,
                        "buy_fee": 300.0,
                        "current_price": 200.0,
                        "stop_loss": 187.0,
                        "target_price": 242.0,
                        "catalyst_2_4w": "低軌衛星",
                        "invalidation_short_term": "跌破 187",
                        "holding_days": 2,
                    }
                ],
                "pending_orders": [
                    {
                        "action": "UPDATE_STOP",
                        "ticker": "6285",
                        "name": "啟碁",
                        "stop_loss": 192.0,
                        "target_price": 242.0,
                        "catalyst_2_4w": "上移保護",
                        "invalidation_short_term": "跌破 192",
                    },
                    {
                        "action": "BUY",
                        "ticker": "2455",
                        "name": "全新",
                        "allocation_pct": 15.0,
                        "trigger_price_max": 350.0,
                        "target_price": 415.0,
                        "stop_loss": 320.0,
                        "catalyst_2_4w": "800G 光通訊營收催化",
                        "invalidation_short_term": "跌破 320",
                    },
                    {
                        "action": "BUY",
                        "ticker": "6670",
                        "name": "復盛應用",
                        "allocation_pct": 14.0,
                        "trigger_price_max": 278.0,
                        "target_price": 318.0,
                        "stop_loss": 260.0,
                        "catalyst_2_4w": "Q4 旺季營收催化",
                        "invalidation_short_term": "跌破 260",
                    },
                ],
                "summary": {},
            }
            (cfg.data_dir / "portfolio.json").write_text(json.dumps(portfolio_init, ensure_ascii=False), encoding="utf-8")
            (cfg.data_dir / "trades.json").write_text(json.dumps({"trades": []}, ensure_ascii=False), encoding="utf-8")

            # --- Pass 1: 09:35 ---
            # 2455 dips to 348 (FILLS!), 6670 stays at 285 (KEPT in pending_orders!), 6285 stop updated to 192
            fetcher_0935 = _FakeIntradayFetcher(
                {
                    "6285": {"ticker": "6285", "name": "啟碁", "open": 214.0, "high": 218.0, "low": 212.0, "close": 215.0},
                    "2455": {"ticker": "2455", "name": "全新", "open": 351.0, "high": 353.0, "low": 347.0, "close": 348.0},
                    "6670": {"ticker": "6670", "name": "復盛應用", "open": 285.0, "high": 287.0, "low": 284.0, "close": 285.0},
                }
            )
            res1 = run_intraday_pipeline(
                config=cfg,
                no_push=True,
                fetcher=fetcher_0935,
                now=datetime(2026, 12, 2, 9, 35),
            )
            self.assertEqual(res1["status"], "OK")
            p1 = json.loads((cfg.data_dir / "portfolio.json").read_text(encoding="utf-8"))
            self.assertEqual({h["ticker"] for h in p1["holdings"]}, {"6285", "2455"})
            h6285 = next(h for h in p1["holdings"] if h["ticker"] == "6285")
            self.assertEqual(h6285["stop_loss"], 192.0)
            self.assertEqual(h6285["holding_days"], 2)  # NOT incremented intraday
            # Only 6670 should remain in pending_orders
            self.assertEqual([o["ticker"] for o in p1["pending_orders"]], ["6670"])

            # --- Pass 2: 12:50 ---
            # 6670 now dips to 277 (FILLS!), 2455 is NOT bought again
            fetcher_1250 = _FakeIntradayFetcher(
                {
                    "6285": {"ticker": "6285", "name": "啟碁", "open": 214.0, "high": 218.0, "low": 212.0, "close": 216.0},
                    "2455": {"ticker": "2455", "name": "全新", "open": 351.0, "high": 355.0, "low": 347.0, "close": 352.0},
                    "6670": {"ticker": "6670", "name": "復盛應用", "open": 285.0, "high": 287.0, "low": 276.0, "close": 277.0},
                }
            )
            res2 = run_intraday_pipeline(
                config=cfg,
                no_push=True,
                fetcher=fetcher_1250,
                now=datetime(2026, 12, 2, 12, 50),
            )
            self.assertEqual(res2["status"], "OK")
            p2 = json.loads((cfg.data_dir / "portfolio.json").read_text(encoding="utf-8"))
            self.assertEqual({h["ticker"] for h in p2["holdings"]}, {"6285", "2455", "6670"})
            self.assertEqual(p2["pending_orders"], [])

            # --- Pass 3: 16:30 Post-Market Settlement ---
            trades_doc = json.loads((cfg.data_dir / "trades.json").read_text(encoding="utf-8"))
            snap_close = {
                "date": "2026-12-02",
                "stocks": {
                    "6285": {"ticker": "6285", "name": "啟碁", "open": 214.0, "high": 218.0, "low": 212.0, "close": 217.0},
                    "2455": {"ticker": "2455", "name": "全新", "open": 351.0, "high": 355.0, "low": 347.0, "close": 354.0},
                    "6670": {"ticker": "6670", "name": "復盛應用", "open": 285.0, "high": 287.0, "low": 276.0, "close": 280.0},
                },
            }
            simulate_trading_day(portfolio=p2, trades_doc=trades_doc, snapshot=snap_close, config=cfg, intraday=False)
            days_map = {h["ticker"]: h["holding_days"] for h in p2["holdings"]}
            self.assertEqual(days_map["6285"], 3)  # prior-day holding increments once at close
            self.assertEqual(days_map["2455"], 1)  # entered today intraday -> stays 1
            self.assertEqual(days_map["6670"], 1)  # entered today intraday -> stays 1
            self.assertEqual(len(trades_doc["trades"]), 2)  # exact 2 new trades, zero duplicates


if __name__ == "__main__":
    unittest.main()
