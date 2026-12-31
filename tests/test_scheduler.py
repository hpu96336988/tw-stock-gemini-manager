from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

from config import AppConfig
from run_scheduler import detect_slot, dispatch_scheduled_run


class TestUnifiedScheduler(unittest.TestCase):
    def test_detect_slot_by_hour(self) -> None:
        self.assertEqual(detect_slot(datetime(2026, 12, 31, 8, 30)), "premarket")
        self.assertEqual(detect_slot(datetime(2026, 12, 31, 9, 30)), "morning")
        self.assertEqual(detect_slot(datetime(2026, 12, 31, 12, 30)), "midday")
        self.assertEqual(detect_slot(datetime(2026, 12, 31, 16, 30)), "postmarket")
        self.assertEqual(detect_slot(datetime(2026, 12, 31, 3, 0)), "idle")

    @patch("run_scheduler.run_weekly_pipeline", return_value={"status": "OK"})
    @patch("run_scheduler.run_daily_pipeline", return_value={"status": "OK"})
    @patch("run_scheduler.run_intraday_pipeline", return_value={"status": "OK"})
    @patch("run_scheduler.run_midday_pipeline", return_value={"status": "OK"})
    @patch("run_scheduler.run_premarket_pipeline", return_value={"status": "OK"})
    def test_dispatch_routes_all_slots_and_friday_weekly(
        self,
        mock_pre,
        mock_mid,
        mock_intra,
        mock_daily,
        mock_weekly,
    ) -> None:
        cfg = AppConfig(auto_git_push=False)

        # 08:30 Thursday -> premarket
        r_pre = dispatch_scheduled_run(config=cfg, now=datetime(2026, 12, 31, 8, 30))
        self.assertEqual(r_pre["slot"], "premarket")
        self.assertEqual(mock_pre.call_count, 1)

        # 09:30 Thursday -> morning intraday
        r_am = dispatch_scheduled_run(config=cfg, now=datetime(2026, 12, 31, 9, 30))
        self.assertEqual(r_am["slot"], "morning")
        self.assertEqual(mock_intra.call_count, 1)

        # 12:30 Thursday -> midday research + immediate noon intraday execution
        r_mid = dispatch_scheduled_run(config=cfg, now=datetime(2026, 12, 31, 12, 30))
        self.assertEqual(r_mid["slot"], "midday")
        self.assertEqual(mock_mid.call_count, 1)
        self.assertEqual(mock_intra.call_count, 2)

        # 16:30 Thursday -> daily only (not Friday)
        r_thu = dispatch_scheduled_run(config=cfg, now=datetime(2026, 12, 31, 16, 30))
        self.assertEqual(r_thu["slot"], "postmarket")
        self.assertEqual(mock_daily.call_count, 1)
        self.assertEqual(mock_weekly.call_count, 0)

        # 16:30 Friday (2027-01-01 is Friday) -> daily + chains weekly automatically
        r_fri = dispatch_scheduled_run(config=cfg, now=datetime(2027, 1, 1, 16, 30))
        self.assertEqual(r_fri["slot"], "postmarket")
        self.assertIn("weekly", r_fri)
        self.assertEqual(mock_daily.call_count, 2)
        self.assertEqual(mock_weekly.call_count, 1)

        # Saturday -> skipped
        r_sat = dispatch_scheduled_run(config=cfg, now=datetime(2027, 1, 2, 10, 0))
        self.assertEqual(r_sat["status"], "SKIPPED_WEEKEND")


if __name__ == "__main__":
    unittest.main()
