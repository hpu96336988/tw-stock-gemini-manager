from __future__ import annotations

import unittest
from typing import Any, Dict, List

from config import AppConfig
from scripts.screener import run_screener


def _make_history(
    closes: List[float],
    volumes: List[int],
    turnovers: List[float],
    trust_nets: List[int],
) -> List[Dict[str, Any]]:
    bars = []
    for i, (c, v, t, tr) in enumerate(zip(closes, volumes, turnovers, trust_nets), start=1):
        bars.append(
            {
                "date": f"2026-11-{i:02d}",
                "open": c,
                "high": c * 1.01,
                "low": c * 0.99,
                "close": c,
                "volume": v,
                "turnover": t,
                "trust_net": tr,
                "foreign_net": 100_000,
            }
        )
    return bars


class TestScreener(unittest.TestCase):
    def setUp(self) -> None:
        self.config = AppConfig()

    def test_negative_screening_and_chip_trigger(self) -> None:
        days = 20
        base_closes = [100.0] * 19 + [104.0]
        base_vols = [1_000_000] * 19 + [2_000_000]  # 2x volume ratio
        base_turnovers = [100_000_000.0] * 19 + [208_000_000.0]
        trust_flip = [-50_000] * 18 + [80_000, 150_000]

        snapshot = {
            "date": "2026-11-20",
            "stocks": {
                # 1) Ideal candidate: passes all filters & trust flips sell -> buy + 2x volume + above MA20
                "3017": {
                    "ticker": "3017", "name": "奇鋐", "market": "TWSE",
                    "industry_code": "25", "industry_name": "電腦及週邊設備業", "is_0050": True,
                    "close": 104.0, "pct_change": 4.0, "volume": 2_000_000, "turnover": 208_000_000.0,
                    "trust_net": 150_000, "foreign_net": 300_000, "inst_total_net": 450_000,
                },
                # 2) Excluded: low liquidity (< 50M avg turnover)
                "9991": {
                    "ticker": "9991", "name": "冷門股", "market": "TPEx",
                    "industry_code": "28", "industry_name": "電子零組件業", "is_0050": False,
                    "close": 104.0, "pct_change": 4.0, "volume": 200_000, "turnover": 20_000_000.0,
                    "trust_net": 50_000, "foreign_net": 10_000, "inst_total_net": 60_000,
                },
                # 3) Excluded: construction industry (14)
                "2542": {
                    "ticker": "2542", "name": "興富發", "market": "TWSE",
                    "industry_code": "14", "industry_name": "建材營造業", "is_0050": False,
                    "close": 104.0, "pct_change": 4.0, "volume": 2_000_000, "turnover": 208_000_000.0,
                    "trust_net": 150_000, "foreign_net": 100_000, "inst_total_net": 250_000,
                },
                # 4) Excluded: biotech without verified stable revenue (22)
                "4743": {
                    "ticker": "4743", "name": "合一", "market": "TPEx",
                    "industry_code": "22", "industry_name": "生技醫療業", "is_0050": False,
                    "close": 104.0, "pct_change": 4.0, "volume": 2_000_000, "turnover": 208_000_000.0,
                    "trust_net": 150_000, "foreign_net": 100_000, "inst_total_net": 250_000,
                },
                # 5) Excluded: overextended (>20% positive bias above 20MA)
                "8888": {
                    "ticker": "8888", "name": "急漲股", "market": "TWSE",
                    "industry_code": "24", "industry_name": "半導體業", "is_0050": False,
                    "close": 130.0, "pct_change": 9.9, "volume": 3_000_000, "turnover": 390_000_000.0,
                    "trust_net": 200_000, "foreign_net": 100_000, "inst_total_net": 300_000,
                },
                # 6) Cyclical candidate: passes filters, must carry cyclical_warning=True
                "2603": {
                    "ticker": "2603", "name": "長榮", "market": "TWSE",
                    "industry_code": "15", "industry_name": "航運業", "is_0050": True,
                    "close": 104.0, "pct_change": 3.5, "volume": 2_000_000, "turnover": 208_000_000.0,
                    "trust_net": 120_000, "foreign_net": 100_000, "inst_total_net": 220_000,
                },
                # 7) Independent pure price-volume breakout with ZERO investment trust & foreign buying
                "5555": {
                    "ticker": "5555", "name": "獨立起漲股", "market": "TPEx",
                    "industry_code": "27", "industry_name": "通信網路業", "is_0050": False,
                    "close": 35.0, "pct_change": 4.2, "volume": 1_200_000, "turnover": 42_000_000.0,
                    "trust_net": 0, "foreign_net": 0, "inst_total_net": 0,
                },
            },
        }

        history = {
            "3017": _make_history(base_closes, base_vols, base_turnovers, trust_flip),
            "9991": _make_history(base_closes, [100_000] * 19 + [200_000], [10_000_000.0] * 20, trust_flip),
            "2542": _make_history(base_closes, base_vols, base_turnovers, trust_flip),
            "4743": _make_history(base_closes, base_vols, base_turnovers, trust_flip),
            "8888": _make_history([100.0] * 19 + [130.0], base_vols, base_turnovers, trust_flip),
            "2603": _make_history(base_closes, base_vols, base_turnovers, trust_flip),
            "5555": _make_history([33.5] * 19 + [35.0], [500_000] * 19 + [1_200_000], [22_000_000.0] * 19 + [42_000_000.0], [0] * 20),
        }

        result = run_screener(snapshot, history, self.config)
        tickers = [c["ticker"] for c in result["candidates"]]
        self.assertEqual(set(tickers), {"3017", "2603", "5555"})
        self.assertEqual(result["excluded_summary"]["low_liquidity"], 1)
        self.assertEqual(result["excluded_summary"]["excluded_industry"], 2)
        self.assertEqual(result["excluded_summary"]["overextended_bias"], 1)

        by_ticker = {c["ticker"]: c for c in result["candidates"]}
        self.assertFalse(by_ticker["3017"]["cyclical_warning"])
        self.assertTrue(by_ticker["2603"]["cyclical_warning"])
        self.assertIn("量價突破20日高", by_ticker["5555"]["signals"])
        self.assertEqual(by_ticker["5555"]["trust_net_shares"], 0)


if __name__ == "__main__":
    unittest.main()
