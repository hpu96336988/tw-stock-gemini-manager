from __future__ import annotations

import json
import unittest

from config import AppConfig
from scripts.gemini_cli_runner import extract_json_object, run_daily_decision_via_gemini


class TestGeminiRunner(unittest.TestCase):
    def setUp(self) -> None:
        self.config = AppConfig(gemini_max_retries=3, max_position_pct=20.0)

    def test_extract_json_from_fenced_and_wrapper(self) -> None:
        fenced = '分析完成如下：\n```json\n{"market_view": "偏多震盪操作", "orders": []}\n```'
        parsed = extract_json_object(fenced)
        self.assertEqual(parsed["market_view"], "偏多震盪操作")

        wrapped = json.dumps({"response": fenced}, ensure_ascii=False)
        parsed2 = extract_json_object(wrapped)
        self.assertEqual(parsed2["market_view"], "偏多震盪操作")

    def test_retries_on_iron_law_violation_then_succeeds(self) -> None:
        attempts = {"count": 0}

        def fake_cli(prompt: str, directive: str) -> str:
            attempts["count"] += 1
            if attempts["count"] == 1:
                # Violates Iron Law #2: mentions 下一季財報 in invalidation_short_term
                return json.dumps(
                    {
                        "market_view": "資金聚焦中小型電子",
                        "orders": [
                            {
                                "action": "BUY",
                                "ticker": "3017",
                                "name": "奇鋐",
                                "allocation_pct": 15,
                                "trigger_price_max": 680.0,
                                "target_price": 760.0,
                                "stop_loss": 640.0,
                                "catalyst_2_4w": "月初單月營收預期創高且水冷板出貨放量",
                                "invalidation_short_term": "下一季財報毛利率低於 22%",
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
            # Second attempt must see the error feedback and output compliant JSON
            self.assertIn("違反鐵律 2", prompt)
            return json.dumps(
                {
                    "market_view": "資金聚焦中小型電子",
                    "orders": [
                        {
                            "action": "BUY",
                            "ticker": "3017",
                            "name": "奇鋐",
                            "allocation_pct": 15,
                            "trigger_price_max": 680.0,
                            "target_price": 760.0,
                            "stop_loss": 640.0,
                            "catalyst_2_4w": "月初單月營收預期創高且水冷板出貨放量",
                            "invalidation_short_term": "收盤跌破 640 或投信連賣 3 日",
                        }
                    ],
                },
                ensure_ascii=False,
            )

        decision = run_daily_decision_via_gemini(
            context_packet={"as_of_date": "2026-11-20"},
            config=self.config,
            cli_invoker=fake_cli,
        )
        self.assertEqual(attempts["count"], 2)
        self.assertEqual(len(decision["orders"]), 1)
        self.assertEqual(decision["orders"][0]["ticker"], "3017")


if __name__ == "__main__":
    unittest.main()
