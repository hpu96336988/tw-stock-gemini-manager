from __future__ import annotations

import unittest

from scripts.models import validate_session_research
from scripts.session_research import (
    apply_defensive_adjustments,
    get_notes_for_date,
    upsert_research_note,
)


class TestSessionResearch(unittest.TestCase):
    def test_validate_session_research_blocks_buy_and_accepts_defensive(self) -> None:
        valid_payload = {
            "date": "2026-12-04",
            "session": "MIDDAY",
            "headline": "午盤高價 AI 股震盪換手，持股均守住關鍵支撐",
            "summary": "0050 小幅震盪，富世達盤中回測 1835 後收腳拉回，屬高檔換手。",
            "risk_alert_level": "MEDIUM",
            "holding_checks": [
                {
                    "ticker": "6805",
                    "name": "富世達",
                    "role": "HOLDING",
                    "status": "WATCH",
                    "note": "盤中急殺 1835 後留長下影線，未見重大利空。",
                    "action_recommendation": "NONE",
                }
            ],
            "order_adjustments": [
                {
                    "action": "UPDATE_STOP",
                    "ticker": "2383",
                    "name": "台光電",
                    "stop_loss": 4250.0,
                    "target_price": None,
                    "reason": "盤中續強拉開獲利空間，上移保護性停損鎖利。",
                }
            ],
            "handoff_to_postmarket": "盤後重點確認富世達投信籌碼是否延續買超。",
        }
        report = validate_session_research(valid_payload, expected_session="MIDDAY")
        self.assertEqual(report.to_dict()["session"], "MIDDAY")

        # Must reject BUY action during premarket/midday
        bad_payload = dict(valid_payload)
        bad_payload["order_adjustments"] = [
            {
                "action": "BUY",
                "ticker": "2330",
                "name": "台積電",
                "reason": "盤中追高買進",
            }
        ]
        with self.assertRaises(Exception):
            validate_session_research(bad_payload, expected_session="MIDDAY")

        # Must reject session mismatch
        with self.assertRaises(ValueError):
            validate_session_research(valid_payload, expected_session="PREMARKET")

    def test_apply_defensive_adjustments_and_note_upsert(self) -> None:
        portfolio = {
            "holdings": [
                {"ticker": "6805", "name": "富世達", "shares": 84, "stop_loss": 1755.0},
                {"ticker": "2383", "name": "台光電", "shares": 43, "stop_loss": 4180.0},
            ],
            "pending_orders": [
                {"action": "BUY", "ticker": "3665", "name": "貿聯-KY", "trigger_price_max": 1775.0},
            ],
        }
        applied = apply_defensive_adjustments(
            portfolio=portfolio,
            adjustments=[
                {
                    "action": "CANCEL_BUY",
                    "ticker": "3665",
                    "name": "貿聯-KY",
                    "reason": "隔夜美股供應鏈利空，取消掛單",
                },
                {
                    "action": "UPDATE_STOP",
                    "ticker": "2383",
                    "name": "台光電",
                    "stop_loss": 4300.0,
                    "reason": "盤中大漲上移停損鎖利",
                },
            ],
            iso_date="2026-12-04",
            session="PREMARKET",
        )
        self.assertEqual(len(applied), 2)
        tickers_buy = [o["ticker"] for o in portfolio["pending_orders"] if o["action"] == "BUY"]
        self.assertEqual(tickers_buy, [])
        stops = [o for o in portfolio["pending_orders"] if o["action"] == "UPDATE_STOP"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["stop_loss"], 4300.0)

        notes_doc = {"notes": []}
        upsert_research_note(
            notes_doc=notes_doc,
            note_entry={"date": "2026-12-04", "session": "MIDDAY", "timestamp": "2026-12-04 12:30:00"},
        )
        upsert_research_note(
            notes_doc=notes_doc,
            note_entry={"date": "2026-12-04", "session": "PREMARKET", "timestamp": "2026-12-04 08:30:00"},
        )
        # Re-upsert MIDDAY should replace, not duplicate
        upsert_research_note(
            notes_doc=notes_doc,
            note_entry={"date": "2026-12-04", "session": "MIDDAY", "timestamp": "2026-12-04 12:35:00"},
        )
        day_notes = get_notes_for_date(notes_doc, "2026-12-04")
        self.assertEqual([n["session"] for n in day_notes], ["PREMARKET", "MIDDAY"])
        self.assertEqual(day_notes[1]["timestamp"], "2026-12-04 12:35:00")


if __name__ == "__main__":
    unittest.main()
