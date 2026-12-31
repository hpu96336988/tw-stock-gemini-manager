from __future__ import annotations

import argparse
import logging
import sys
import traceback
from datetime import datetime
from typing import Any, Dict, Optional

from config import AppConfig, load_config
from run_daily import run_daily_pipeline
from run_intraday import run_intraday_pipeline
from run_midday import run_midday_pipeline
from run_premarket import run_premarket_pipeline
from run_weekly import run_weekly_pipeline


def setup_logging(config: AppConfig) -> None:
    config.logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = config.logs_dir / f"scheduler_{datetime.now().strftime('%Y%m%d')}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


def detect_slot(dt: datetime) -> str:
    """
    Determine which trading workflow slot matches the current Taipei wall-clock time:
    - 08:00 ~ 08:59 -> 'premarket'  (08:30 US market & morning news research)
    - 09:00 ~ 10:59 -> 'morning'    (09:30 morning intraday order execution)
    - 11:00 ~ 13:59 -> 'midday'     (12:30 midday anomaly research -> immediate noon execution)
    - 14:00 ~ 23:59 -> 'postmarket' (16:30 daily settlement + decision; Fridays also chain weekly report)
    """
    hour = dt.hour
    if 7 <= hour < 9:
        return "premarket"
    if 9 <= hour < 11:
        return "morning"
    if 11 <= hour < 14:
        return "midday"
    if hour >= 14:
        return "postmarket"
    return "idle"


def dispatch_scheduled_run(
    *,
    config: AppConfig,
    slot: Optional[str] = None,
    force: bool = False,
    dry_run: bool = False,
    no_push: bool = False,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Unified All-in-One dispatcher for tw-stock-gemini-manager.
    Replaces 6 separate Automations with 1 single Automation (`30 8,9,12,16 * * 1-5`):
      - 08:30 -> Premarket US/news brief + defensive risk check
      - 09:30 -> Morning intraday execution (Option B defers morning panic stop-loss)
      - 12:30 -> Midday anomaly research -> immediate pre-close execution & stop-loss confirmation
      - 16:30 -> Post-market settlement & independent manager decision (+ weekly report on Fridays)
    """
    logger = logging.getLogger("run_scheduler")
    dt = now or datetime.now()

    if not force and dt.weekday() >= 5 and slot != "weekly":
        logger.info("週末休市，跳過平日排程。")
        return {"status": "SKIPPED_WEEKEND", "slot": "weekend"}

    active_slot = (slot or detect_slot(dt)).strip().lower()
    logger.info("===== 統一排程入口啟動：slot=%s (%s) =====", active_slot, dt.strftime("%Y-%m-%d %H:%M:%S"))

    if active_slot == "premarket":
        res = run_premarket_pipeline(config=config, force=force, dry_run=dry_run, no_push=no_push, now=dt)
        return {"slot": "premarket", "status": res.get("status"), "premarket": res}

    if active_slot == "morning":
        res = run_intraday_pipeline(config=config, force=force, dry_run=dry_run, no_push=no_push, now=dt)
        return {"slot": "morning", "status": res.get("status"), "intraday": res}

    if active_slot == "midday":
        midday_res = run_midday_pipeline(config=config, force=force, dry_run=dry_run, no_push=no_push, now=dt)
        # Immediately run noon intraday execution so any defensive adjustment + Option B stop confirmation applies
        noon_dt = dt.replace(hour=max(dt.hour, 12))
        intraday_res = run_intraday_pipeline(
            config=config,
            force=force,
            dry_run=dry_run,
            no_push=no_push,
            now=noon_dt,
        )
        return {
            "slot": "midday",
            "status": "OK",
            "midday": midday_res,
            "intraday": intraday_res,
        }

    if active_slot == "postmarket":
        daily_res = run_daily_pipeline(config=config, force=force, dry_run=dry_run, no_push=no_push)
        out: Dict[str, Any] = {"slot": "postmarket", "status": daily_res.get("status"), "daily": daily_res}
        # On Friday post-market, chain weekly attribution & sector research right after settlement completes
        if dt.weekday() == 4 and daily_res.get("status") in ("OK", "UP_TO_DATE", "DRY_RUN_OK"):
            logger.info("週五盤後結算完成，緊接著執行每週績效拆帳與產業研究（run_weekly）...")
            weekly_res = run_weekly_pipeline(config=config, force=force, dry_run=dry_run, no_push=no_push)
            out["weekly"] = weekly_res
        return out

    if active_slot == "weekly":
        weekly_res = run_weekly_pipeline(config=config, force=force, dry_run=dry_run, no_push=no_push)
        return {"slot": "weekly", "status": weekly_res.get("status"), "weekly": weekly_res}

    logger.info("目前時段（%s）不在交易排程視窗內，略過執行。", dt.strftime("%H:%M"))
    return {"slot": active_slot, "status": "SKIPPED_IDLE"}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Gemini 台股模擬經理人 - All-in-One 統一排程分流入口（08:30 / 09:30 / 12:30 / 16:30）"
    )
    parser.add_argument(
        "--slot",
        choices=["premarket", "morning", "midday", "postmarket", "weekly"],
        default=None,
        help="手動指定時段（預設依台北時間自動判斷）",
    )
    parser.add_argument("--force", action="store_true", help="忽略週末與防重複檢查強制執行")
    parser.add_argument("--dry-run", action="store_true", help="試跑但不寫入 data/ 與 Git")
    parser.add_argument("--no-push", action="store_true", help="只更新本機 JSON，不推送 GitHub")
    args = parser.parse_args()

    config = load_config()
    setup_logging(config)

    try:
        res = dispatch_scheduled_run(
            config=config,
            slot=args.slot,
            force=args.force,
            dry_run=args.dry_run,
            no_push=args.no_push,
        )
        logging.getLogger("run_scheduler").info("統一排程流程結束：slot=%s status=%s", res.get("slot"), res.get("status"))
        return 0
    except Exception as exc:
        logging.getLogger("run_scheduler").error("統一排程流程發生異常：%s\n%s", exc, traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
