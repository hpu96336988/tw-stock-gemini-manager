from __future__ import annotations

import argparse
import logging
import sys
import traceback
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List

from config import AppConfig, load_config
from run_daily import load_json, save_json_atomic
from scripts.gemini_cli_runner import run_weekly_research_via_gemini
from scripts.git_sync import git_commit_and_push, git_pull_rebase, mirror_data_for_github_pages
from scripts.notify import send_notification


def setup_logging(config: AppConfig) -> None:
    config.logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = config.logs_dir / f"weekly_{datetime.now().strftime('%Y%m%d')}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


def build_weekly_packet(
    *,
    week_ending: str,
    portfolio: Dict[str, Any],
    trades_doc: Dict[str, Any],
    nav_doc: Dict[str, Any],
    watchlist: Dict[str, Any],
) -> Dict[str, Any]:
    recent_nav = nav_doc.get("records", [])[-10:]
    trades = trades_doc.get("trades", [])

    # Summarize selection attribution (MFE/MAE) across recent trades
    trade_summaries: List[Dict[str, Any]] = []
    for tr in trades[-20:]:
        attr = tr.get("attribution", {})
        trade_summaries.append(
            {
                "trade_id": tr.get("trade_id"),
                "ticker": tr.get("ticker"),
                "name": tr.get("name"),
                "industry_name": tr.get("industry_name"),
                "status": tr.get("status"),
                "entry_date": tr.get("entry_date"),
                "exit_date": tr.get("exit_date"),
                "net_return_pct": tr.get("net_return_pct"),
                "exit_reason": tr.get("exit_reason"),
                "mfe_5d_pct": attr.get("mfe_5d_pct"),
                "mae_5d_pct": attr.get("mae_5d_pct"),
                "mfe_10d_pct": attr.get("mfe_10d_pct"),
                "mae_10d_pct": attr.get("mae_10d_pct"),
                "mfe_20d_pct": attr.get("mfe_20d_pct"),
                "mae_20d_pct": attr.get("mae_20d_pct"),
                "catalyst_2_4w": tr.get("catalyst_2_4w"),
            }
        )

    sector_counts = Counter(
        c.get("industry_name", "未分類") for c in watchlist.get("candidates", [])
    )

    return {
        "week_ending": week_ending,
        "portfolio_summary": portfolio.get("summary", {}),
        "cash": portfolio.get("cash"),
        "total_equity": portfolio.get("total_equity"),
        "current_holdings": portfolio.get("holdings", []),
        "recent_nav_records": recent_nav,
        "recent_trades_attribution": trade_summaries,
        "recent_trust_chip_sectors": sector_counts.most_common(8),
        "latest_watchlist_top10": watchlist.get("candidates", [])[:10],
    }


def build_mock_weekly_report(week_ending: str) -> Dict[str, Any]:
    return {
        "week_ending": week_ending,
        "headline": "【模擬週報】持續嚴守 2~4 週催化劑與短期停損紀律，聚焦投信新佈局主線。",
        "market_regime": "NEUTRAL",
        "performance_review": {
            "selection_quality_diagnosis": "初期樣本累積階段，優先驗證 5/10/20 日 MFE 是否顯著大於 MAE。",
            "execution_diagnosis": "維持單檔不超過 20% 與 0.6% 交易成本意識，避免追高正乖離過大標的。",
            "key_lessons": [
                "只在投信由賣轉買且量增突破 20MA 初期進場，嚴禁追高。",
                "若 5 日 MFE 已達 +8% 以上，應主動使用 UPDATE_STOP 上移停損鎖住獲利。",
            ],
        },
        "sector_themes": [
            {
                "theme": "AI 伺服器電源與散熱供應鏈",
                "catalyst_window": "未來 2~4 週單月營收與客戶新平台出貨放量",
                "key_tickers": ["2308", "3017"],
                "risk_factors": "若美股 AI 權值股回檔且投信連續 3 日轉賣須立即減碼",
            }
        ],
        "next_week_action_plan": "維持 40%~70% 彈性持股水位，保留現金等待財報空窗與月營收驚喜標的。",
    }


def run_weekly_pipeline(
    *,
    config: AppConfig,
    force: bool = False,
    dry_run: bool = False,
    mock_gemini: bool = False,
    no_push: bool = False,
) -> Dict[str, Any]:
    logger = logging.getLogger("run_weekly")
    if not dry_run and not no_push and config.auto_git_push:
        git_pull_rebase(config)

    data_dir = config.data_dir

    state_path = data_dir / "state.json"
    portfolio_path = data_dir / "portfolio.json"
    trades_path = data_dir / "trades.json"
    nav_path = data_dir / "nav_history.json"
    watchlist_path = data_dir / "watchlist.json"
    weekly_path = data_dir / "weekly_reports.json"

    state = load_json(state_path, {})
    portfolio = load_json(portfolio_path, {})
    trades_doc = load_json(trades_path, {"trades": []})
    nav_doc = load_json(nav_path, {"records": []})
    watchlist = load_json(watchlist_path, {"candidates": []})
    weekly_doc = load_json(weekly_path, {"reports": []})

    week_ending = state.get("last_completed_date") or datetime.now().strftime("%Y-%m-%d")
    if not force and state.get("last_weekly_report_date") == week_ending:
        logger.info("本週（截至 %s）週報已產生，跳過重複執行。", week_ending)
        return {"status": "SKIPPED_ALREADY_DONE", "week_ending": week_ending}

    packet = build_weekly_packet(
        week_ending=week_ending,
        portfolio=portfolio,
        trades_doc=trades_doc,
        nav_doc=nav_doc,
        watchlist=watchlist,
    )

    if mock_gemini:
        report = build_mock_weekly_report(week_ending)
    else:
        report = run_weekly_research_via_gemini(weekly_packet=packet, config=config)

    report["generated_at"] = datetime.now().isoformat(timespec="seconds")

    if dry_run:
        logger.info("[DRY-RUN] 每週研究試跑完成（未寫入檔案）。")
        return {"status": "DRY_RUN_OK", "report": report}

    reports: List[Dict[str, Any]] = weekly_doc.setdefault("reports", [])
    reports = [r for r in reports if r.get("week_ending") != week_ending]
    reports.append(report)
    weekly_doc["reports"] = reports

    state["last_weekly_report_date"] = week_ending
    state["last_run_at"] = datetime.now().isoformat(timespec="seconds")

    save_json_atomic(weekly_path, weekly_doc)
    save_json_atomic(state_path, state)

    mirror_data_for_github_pages(config)
    if not no_push:
        git_commit_and_push(
            config=config,
            commit_message=f"chore(weekly): publish weekly research report ({week_ending})",
            push=True,
        )

    send_notification(
        config,
        f"Gemini 台股經理人週報 ({week_ending})",
        f"{report['headline']}\n風向：{report['market_regime']}\n下週行動：{report['next_week_action_plan']}",
    )
    return {"status": "OK", "report": report}


def main() -> int:
    parser = argparse.ArgumentParser(description="Gemini 台股模擬經理人 - 每週六產業研究與績效檢討")
    parser.add_argument("--force", action="store_true", help="忽略防重複檢查，強制重跑本週報告")
    parser.add_argument("--dry-run", action="store_true", help="試跑但不寫入 data/ 與 Git")
    parser.add_argument("--mock-gemini", action="store_true", help="使用模擬週報取代呼叫本機 Gemini CLI")
    parser.add_argument("--no-push", action="store_true", help="只更新本機 JSON，不執行 git commit/push")
    args = parser.parse_args()

    config = load_config()
    setup_logging(config)

    try:
        res = run_weekly_pipeline(
            config=config,
            force=args.force,
            dry_run=args.dry_run,
            mock_gemini=args.mock_gemini,
            no_push=args.no_push,
        )
        logging.getLogger("run_weekly").info("每週研究流程結束：%s", res.get("status"))
        return 0
    except Exception as exc:
        logging.getLogger("run_weekly").error("每週研究流程失敗：%s\n%s", exc, traceback.format_exc())
        send_notification(config, "Gemini 週報排程異常警報", f"執行失敗：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
