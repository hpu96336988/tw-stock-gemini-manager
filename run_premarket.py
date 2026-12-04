from __future__ import annotations

import argparse
import logging
import sys
import traceback
from datetime import datetime
from typing import Any, Callable, Dict, Optional

from config import AppConfig, load_config
from run_daily import load_json, save_json_atomic
from scripts.gemini_cli_runner import run_session_research_via_gemini
from scripts.git_sync import git_commit_and_push, git_pull_rebase, mirror_data_for_github_pages
from scripts.notify import send_notification
from scripts.session_research import apply_defensive_adjustments, upsert_research_note


def setup_logging(config: AppConfig) -> None:
    config.logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = config.logs_dir / f"premarket_{datetime.now().strftime('%Y%m%d')}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


def run_premarket_pipeline(
    *,
    config: AppConfig,
    force: bool = False,
    dry_run: bool = False,
    no_push: bool = False,
    cli_invoker: Optional[Callable[[str, str], str]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    08:30 Premarket Research & Risk Check:
    - Reviews overnight US markets + morning Taiwan stock news for current holdings & pending orders.
    - Applies defensive-only adjustments (CANCEL_BUY / UPDATE_STOP / SELL) before 09:35 execution.
    - Stores structured note into data/research_notes.json for 12:30 midday & 16:30 post-market handoff.
    """
    logger = logging.getLogger("run_premarket")
    dt = now or datetime.now()
    if not force and dt.weekday() >= 5:
        logger.info("週末休市，跳過盤前研究。")
        return {"status": "SKIPPED_WEEKEND"}

    if not dry_run and not no_push and config.auto_git_push:
        git_pull_rebase(config)

    iso_date = dt.strftime("%Y-%m-%d")
    data_dir = config.data_dir
    portfolio_path = data_dir / "portfolio.json"
    notes_path = data_dir / "research_notes.json"

    portfolio = load_json(
        portfolio_path,
        {
            "as_of_date": None,
            "initial_capital": config.initial_capital,
            "cash": config.initial_capital,
            "total_equity": config.initial_capital,
            "market_view": "",
            "holdings": [],
            "pending_orders": [],
            "summary": {},
        },
    )
    notes_doc = load_json(notes_path, {"notes": []})

    context_packet = {
        "today_date": iso_date,
        "timestamp": dt.strftime("%Y-%m-%d %H:%M:%S"),
        "portfolio_summary": {
            "as_of_date": portfolio.get("as_of_date"),
            "cash": portfolio.get("cash"),
            "total_equity": portfolio.get("total_equity"),
            "market_view": portfolio.get("market_view"),
            "summary": portfolio.get("summary", {}),
        },
        "holdings": portfolio.get("holdings", []),
        "pending_orders": portfolio.get("pending_orders", []),
    }

    report = run_session_research_via_gemini(
        session="PREMARKET",
        context_packet=context_packet,
        config=config,
        cli_invoker=cli_invoker,
    )

    applied = apply_defensive_adjustments(
        portfolio=portfolio,
        adjustments=report.get("order_adjustments", []),
        iso_date=iso_date,
        session="PREMARKET",
    )

    note_entry = {
        "date": iso_date,
        "session": "PREMARKET",
        "timestamp": dt.strftime("%Y-%m-%d %H:%M:%S"),
        "headline": report["headline"],
        "summary": report["summary"],
        "risk_alert_level": report.get("risk_alert_level", "LOW"),
        "holding_checks": report.get("holding_checks", []),
        "adjustments_applied": applied,
        "handoff_to_postmarket": report.get("handoff_to_postmarket", ""),
    }

    if dry_run:
        logger.info("[DRY-RUN] 盤前研究完成（未寫入檔案與 Git）。")
        return {"status": "DRY_RUN_OK", "report": note_entry, "applied": applied}

    upsert_research_note(notes_doc=notes_doc, note_entry=note_entry)
    save_json_atomic(notes_path, notes_doc)
    if applied:
        save_json_atomic(portfolio_path, portfolio)

    mirror_data_for_github_pages(config)
    if not no_push:
        git_commit_and_push(
            config=config,
            commit_message=f"chore(premarket): morning US/news brief for {iso_date}",
            push=True,
        )

    if applied or note_entry["risk_alert_level"] == "HIGH":
        send_notification(
            config,
            f"Gemini 盤前風控快訊 ({iso_date}) [{note_entry['risk_alert_level']}]",
            f"{note_entry['headline']}\n{note_entry['summary']}",
        )

    return {"status": "OK", "report": note_entry, "applied": applied}


def main() -> int:
    parser = argparse.ArgumentParser(description="Gemini 台股模擬經理人 - 08:30 盤前美股與新聞情報")
    parser.add_argument("--force", action="store_true", help="忽略週末檢查強制執行")
    parser.add_argument("--dry-run", action="store_true", help="試跑但不寫入 data/ 與 Git")
    parser.add_argument("--no-push", action="store_true", help="只更新本機 JSON，不執行 git commit/push")
    args = parser.parse_args()

    config = load_config()
    setup_logging(config)

    try:
        res = run_premarket_pipeline(
            config=config,
            force=args.force,
            dry_run=args.dry_run,
            no_push=args.no_push,
        )
        logging.getLogger("run_premarket").info("盤前研究流程結束：%s", res.get("status"))
        return 0
    except Exception as exc:
        logging.getLogger("run_premarket").error("盤前研究流程發生異常：%s\n%s", exc, traceback.format_exc())
        send_notification(config, "Gemini 盤前研究異常警報", f"執行失敗：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
