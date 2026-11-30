from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import AppConfig
from run_daily import run_daily_pipeline
from run_weekly import run_weekly_pipeline


class _FakeFetcher:
    """Offline deterministic fetcher simulating 23 trading days of official TWSE/TPEx data."""

    def __init__(self, snapshots: Dict[date, Dict[str, Any]], history: Dict[str, List[Dict[str, Any]]]) -> None:
        self.snapshots = snapshots
        self.history = history

    def fetch_daily_snapshot(self, target_date: date, use_cache: bool = True) -> Optional[Dict[str, Any]]:
        return self.snapshots.get(target_date)

    def find_latest_available_trading_date(self) -> Optional[date]:
        return max(self.snapshots.keys()) if self.snapshots else None

    def warmup_history_if_needed(self, end_date: date, min_days: int = 20) -> None:
        return None

    def load_rolling_history(self) -> Dict[str, List[Dict[str, Any]]]:
        return self.history


def _build_synthetic_snapshots() -> tuple[Dict[date, Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    d1, d2, d3 = date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20)
    history_3017: List[Dict[str, Any]] = []
    for i in range(1, 18):
        history_3017.append(
            {
                "date": f"2026-10-{i:02d}",
                "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                "volume": 1_000_000, "turnover": 100_000_000.0, "trust_net": -40_000, "foreign_net": 0,
            }
        )
    # Append 3 recent days with trust turning net buy + volume expansion
    history_3017.extend(
        [
            {"date": "2026-11-18", "open": 102.0, "high": 105.0, "low": 101.5, "close": 104.0, "volume": 2_000_000, "turnover": 208_000_000.0, "trust_net": 150_000, "foreign_net": 200_000},
            {"date": "2026-11-19", "open": 104.5, "high": 110.0, "low": 103.5, "close": 109.0, "volume": 2_200_000, "turnover": 239_800_000.0, "trust_net": 180_000, "foreign_net": 250_000},
            {"date": "2026-11-20", "open": 110.0, "high": 120.0, "low": 109.0, "close": 118.0, "volume": 2_500_000, "turnover": 295_000_000.0, "trust_net": 210_000, "foreign_net": 300_000},
        ]
    )

    def _snap(iso: str, o: float, h: float, l: float, c: float, p50: float, otc: float) -> Dict[str, Any]:
        return {
            "date": iso,
            "benchmarks": {
                "taiex_close": 23000.0, "otc_close": otc, "0050_close": p50,
                "0050_adj_close": None, "0050_dividend_adjusted": False, "exm_daily_return_pct": 0.3,
            },
            "stocks": {
                "3017": {
                    "ticker": "3017", "name": "奇鋐", "market": "TWSE",
                    "industry_code": "25", "industry_name": "電腦及週邊設備業", "is_0050": True,
                    "open": o, "high": h, "low": l, "close": c,
                    "volume": 2_200_000, "turnover": c * 2_200_000, "pct_change": 3.5,
                    "trust_net": 180_000, "foreign_net": 250_000, "inst_total_net": 430_000,
                }
            },
        }

    snapshots = {
        d1: _snap("2026-11-18", 102.0, 105.0, 101.5, 104.0, 190.0, 260.0),
        d2: _snap("2026-11-19", 104.5, 110.0, 103.5, 109.0, 191.0, 262.0),
        d3: _snap("2026-11-20", 110.0, 120.0, 109.0, 118.0, 192.0, 265.0),
    }
    return snapshots, {"3017": history_3017}


class TestPipelineE2E(unittest.TestCase):
    def test_multi_day_catchup_idempotency_and_weekly(self) -> None:
        snapshots, history = _build_synthetic_snapshots()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig(
                base_dir=root,
                data_dir=root / "data",
                docs_data_dir=root / "docs" / "data",
                prompts_dir=Path(__file__).resolve().parent.parent / "prompts",
                cache_dir=root / "data" / "market_cache",
                logs_dir=root / "logs",
                auto_git_push=False,
            )

            # Day 1 run: screens 3017 and places BUY order (trigger_max ~105.04, target ~118.56)
            fetcher_d1 = _FakeFetcher({date(2026, 11, 18): snapshots[date(2026, 11, 18)]}, history)
            res1 = run_daily_pipeline(config=cfg, mock_gemini=True, no_push=True, fetcher=fetcher_d1)
            self.assertEqual(res1["status"], "OK")
            self.assertEqual(res1["date"], "2026-11-18")

            # Re-running same day without --force must skip cleanly
            res1_dup = run_daily_pipeline(config=cfg, mock_gemini=True, no_push=True, fetcher=fetcher_d1)
            self.assertEqual(res1_dup["status"], "UP_TO_DATE")

            # Simulate PC off on Day 2, booted on Day 3 -> automatic catch-up runs Day 2 (fills BUY) & Day 3 (hits take-profit!)
            fetcher_d3 = _FakeFetcher(snapshots, history)
            res_catchup = run_daily_pipeline(config=cfg, mock_gemini=True, no_push=True, fetcher=fetcher_d3)
            self.assertEqual(res_catchup["status"], "OK")
            self.assertEqual(res_catchup["date"], "2026-11-20")

            nav = json.loads((cfg.data_dir / "nav_history.json").read_text(encoding="utf-8"))
            self.assertEqual(len(nav["records"]), 3)

            trades = json.loads((cfg.data_dir / "trades.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(trades["trades"]), 1)
            first_trade = trades["trades"][0]
            self.assertEqual(first_trade["ticker"], "3017")
            self.assertEqual(first_trade["status"], "CLOSED")  # hit target on Day 3
            self.assertGreater(first_trade["net_return_pct"], 10.0)
            self.assertIsNotNone(first_trade["attribution"]["mfe_5d_pct"])

            # Docs mirror must exist for GitHub Pages
            self.assertTrue((cfg.docs_data_dir / "portfolio.json").exists())
            self.assertTrue((cfg.docs_data_dir / "nav_history.json").exists())

            # Weekly report run
            wres = run_weekly_pipeline(config=cfg, mock_gemini=True, no_push=True)
            self.assertEqual(wres["status"], "OK")
            wdoc = json.loads((cfg.data_dir / "weekly_reports.json").read_text(encoding="utf-8"))
            self.assertEqual(len(wdoc["reports"]), 1)


if __name__ == "__main__":
    unittest.main()
