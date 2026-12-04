from __future__ import annotations

import argparse
import json
import logging
import sys
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import AppConfig, load_config
from scripts.broker_sim import simulate_trading_day
from scripts.fetch_market import MarketDataFetcher
from scripts.gemini_cli_runner import (
    build_mock_daily_decision,
    run_daily_decision_via_gemini,
)
from scripts.git_sync import git_commit_and_push, git_pull_rebase, mirror_data_for_github_pages
from scripts.notify import send_notification
from scripts.screener import run_screener
from scripts.session_research import get_notes_for_date
from scripts.update_metrics import update_daily_metrics


def setup_logging(config: AppConfig) -> None:
    config.logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = config.logs_dir / f"daily_{datetime.now().strftime('%Y%m%d')}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


def load_json(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def build_daily_context_packet(
    *,
    snapshot: Dict[str, Any],
    portfolio: Dict[str, Any],
    watchlist: Dict[str, Any],
    rolling_history: Dict[str, List[Dict[str, Any]]],
    weekly_reports_doc: Dict[str, Any],
    config: AppConfig,
    today_research_notes: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Assemble compact, high-signal post-market briefing JSON for Gemini CLI."""
    stocks = snapshot.get("stocks", {})
    enriched_holdings: List[Dict[str, Any]] = []

    for h in portfolio.get("holdings", []):
        ticker = h["ticker"]
        quote = stocks.get(ticker, {})
        hist_3d = rolling_history.get(ticker, [])[-3:]
        enriched_holdings.append(
            {
                "ticker": ticker,
                "name": h["name"],
                "shares": h["shares"],
                "avg_cost": h["avg_cost"],
                "current_price": h.get("current_price"),
                "weight_pct": h.get("weight_pct"),
                "unrealized_return_pct": h.get("unrealized_return_pct"),
                "holding_days": h.get("holding_days", 1),
                "stop_loss": h.get("stop_loss"),
                "target_price": h.get("target_price"),
                "catalyst_2_4w": h.get("catalyst_2_4w"),
                "invalidation_short_term": h.get("invalidation_short_term"),
                "today_pct_change": quote.get("pct_change"),
                "today_trust_net": quote.get("trust_net", 0),
                "trust_net_3d": sum(int(b.get("trust_net", 0)) for b in hist_3d),
                "today_foreign_net": quote.get("foreign_net", 0),
                "foreign_net_3d": sum(int(b.get("foreign_net", 0)) for b in hist_3d),
            }
        )

    latest_weekly = None
    reports = weekly_reports_doc.get("reports", [])
    if reports:
        r = reports[-1]
        latest_weekly = {
            "week_ending": r.get("week_ending"),
            "headline": r.get("headline"),
            "market_regime": r.get("market_regime"),
            "sector_themes": r.get("sector_themes", []),
            "next_week_action_plan": r.get("next_week_action_plan"),
        }

    return {
        "as_of_date": snapshot["date"],
        "market_benchmarks": snapshot.get("benchmarks", {}),
        "risk_rules": {
            "max_position_pct": config.max_position_pct,
            "max_holdings": config.max_holdings,
            "max_0050_pct": config.max_0050_pct,
            "round_trip_cost_pct": round(config.round_trip_cost_rate * 100.0, 2),
        },
        "account": {
            "total_equity": portfolio.get("total_equity"),
            "cash": portfolio.get("cash"),
            "cash_ratio_pct": portfolio.get("summary", {}).get("cash_ratio_pct", 100.0),
            "open_positions": len(enriched_holdings),
            "remaining_slots": max(0, config.max_holdings - len(enriched_holdings)),
            "summary": portfolio.get("summary", {}),
        },
        "current_holdings": enriched_holdings,
        "screener_summary": {
            "universe_count": watchlist.get("universe_count", 0),
            "passed_filter_count": watchlist.get("passed_filter_count", 0),
            "excluded_summary": watchlist.get("excluded_summary", {}),
        },
        "sector_breadth": watchlist.get("sector_breadth", []),
        "candidates": watchlist.get("candidates", [])[:35],
        "today_intraday_research": today_research_notes or [],
        "latest_weekly_research": latest_weekly,
    }


def _collect_pending_trading_dates(
    *,
    last_completed_iso: Optional[str],
    latest_date: date,
    fetcher: MarketDataFetcher,
) -> List[date]:
    """
    Build chronological list of unexecuted trading dates between last_completed_date and latest_date.
    Supports automatic boot catch-up if PC was turned off during 16:30 scheduled window.
    """
    if not last_completed_iso:
        return [latest_date]

    last_dt = date.fromisoformat(last_completed_iso)
    if last_dt >= latest_date:
        return []

    pending: List[date] = []
    cursor = last_dt + timedelta(days=1)
    while cursor <= latest_date:
        if cursor.weekday() < 5:
            snap = fetcher.fetch_daily_snapshot(cursor, use_cache=True)
            if snap is not None:
                pending.append(cursor)
        cursor += timedelta(days=1)
    return pending


def run_daily_pipeline(
    *,
    config: AppConfig,
    target_date_str: Optional[str] = None,
    force: bool = False,
    dry_run: bool = False,
    mock_gemini: bool = False,
    no_push: bool = False,
    fetcher: Optional[MarketDataFetcher] = None,
) -> Dict[str, Any]:
    logger = logging.getLogger("run_daily")
    if not dry_run and not no_push and config.auto_git_push:
        git_pull_rebase(config)

    data_dir = config.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)

    state_path = data_dir / "state.json"
    portfolio_path = data_dir / "portfolio.json"
    trades_path = data_dir / "trades.json"
    nav_path = data_dir / "nav_history.json"
    watchlist_path = data_dir / "watchlist.json"
    weekly_path = data_dir / "weekly_reports.json"
    research_notes_path = data_dir / "research_notes.json"

    state = load_json(state_path, {"last_completed_date": None, "trading_days_completed": 0})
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
    trades_doc = load_json(trades_path, {"trades": []})
    nav_doc = load_json(nav_path, {"records": []})
    weekly_reports_doc = load_json(weekly_path, {"reports": []})
    research_notes_doc = load_json(research_notes_path, {"notes": []})

    market_fetcher = fetcher or MarketDataFetcher(config)

    if target_date_str:
        target_dt = date.fromisoformat(target_date_str)
        if not force and state.get("last_completed_date") == target_date_str:
            logger.info("交易日 %s 已完成過排程，跳過重複執行（加 --force 可強制重跑）。", target_date_str)
            return {"status": "SKIPPED_ALREADY_DONE", "date": target_date_str}
        snap_check = market_fetcher.fetch_daily_snapshot(target_dt, use_cache=True)
        if snap_check is None:
            logger.info("%s 非交易日或官方盤後資料尚未公布。", target_date_str)
            return {"status": "NO_MARKET_DATA", "date": target_date_str}
        dates_to_run = [target_dt]
    else:
        latest_dt = market_fetcher.find_latest_available_trading_date()
        if latest_dt is None:
            logger.warning("近期查無可用之台股官方盤後資料。")
            return {"status": "NO_MARKET_DATA", "date": None}

        latest_iso = latest_dt.strftime("%Y-%m-%d")
        if not force and state.get("last_completed_date") and state["last_completed_date"] >= latest_iso:
            logger.info("最新交易日 %s 已執行完畢，無需補跑。", latest_iso)
            return {"status": "UP_TO_DATE", "date": latest_iso}

        dates_to_run = _collect_pending_trading_dates(
            last_completed_iso=None if force else state.get("last_completed_date"),
            latest_date=latest_dt,
            fetcher=market_fetcher,
        )
        if not dates_to_run:
            logger.info("沒有待補跑的交易日。")
            return {"status": "UP_TO_DATE", "date": latest_iso}

    # Ensure at least ~20 trading days of local rolling history exist for MA20 / 20d turnover
    market_fetcher.warmup_history_if_needed(dates_to_run[0], min_days=20)

    all_events: List[Dict[str, Any]] = []
    latest_watchlist: Dict[str, Any] = {}
    latest_decision: Dict[str, Any] = {}

    for idx, run_dt in enumerate(dates_to_run):
        iso_date = run_dt.strftime("%Y-%m-%d")
        is_final_day = idx == len(dates_to_run) - 1
        logger.info("===== 開始處理交易日 %s (%d/%d) =====", iso_date, idx + 1, len(dates_to_run))

        snapshot = market_fetcher.fetch_daily_snapshot(run_dt, use_cache=True)
        if snapshot is None:
            logger.warning("交易日 %s 資料抓取失敗，中止本輪。", iso_date)
            continue

        # 1) Simulate execution of yesterday's pending orders & stop-loss/take-profit on today's OHLC
        day_events = simulate_trading_day(
            portfolio=portfolio,
            trades_doc=trades_doc,
            snapshot=snapshot,
            config=config,
        )
        all_events.extend(day_events)

        # 2) Update daily NAV, benchmarks (0050 / OTC / exm), MDD, Win Rate, and 5/10/20d MFE/MAE
        update_daily_metrics(
            state=state,
            portfolio=portfolio,
            trades_doc=trades_doc,
            nav_doc=nav_doc,
            snapshot=snapshot,
            config=config,
        )

        # 3) Run hard negative screening & chip anomaly trigger
        rolling_history = market_fetcher.load_rolling_history()
        biotech_checker = (
            market_fetcher.fetch_finmind_monthly_revenue if config.finmind_token else None
        )
        watchlist = run_screener(
            snapshot=snapshot,
            rolling_history=rolling_history,
            config=config,
            biotech_revenue_checker=biotech_checker,
        )
        latest_watchlist = watchlist

        # 4) Call Gemini CLI on the latest trading day to generate tomorrow's conditional order script
        if is_final_day:
            context_packet = build_daily_context_packet(
                snapshot=snapshot,
                portfolio=portfolio,
                watchlist=watchlist,
                rolling_history=rolling_history,
                weekly_reports_doc=weekly_reports_doc,
                config=config,
                today_research_notes=get_notes_for_date(research_notes_doc, iso_date),
            )
            if mock_gemini:
                decision = build_mock_daily_decision(
                    watchlist=watchlist, portfolio=portfolio, config=config
                )
            else:
                decision = run_daily_decision_via_gemini(
                    context_packet=context_packet,
                    config=config,
                )

            latest_decision = decision
            portfolio["market_view"] = decision["market_view"]
            portfolio["pending_orders"] = [
                {**order, "created_date": iso_date} for order in decision.get("orders", [])
            ]

        state["last_completed_date"] = iso_date
        state["last_run_at"] = datetime.now().isoformat(timespec="seconds")
        state["last_status"] = "OK"
        state["trading_days_completed"] = len(nav_doc.get("records", []))

    last_iso = dates_to_run[-1].strftime("%Y-%m-%d")

    if dry_run:
        logger.info("[DRY-RUN] 模擬流程完成（未寫入 data/ 也未推送 Git）。")
        return {
            "status": "DRY_RUN_OK",
            "date": last_iso,
            "events": all_events,
            "decision": latest_decision,
            "summary": portfolio.get("summary", {}),
        }

    # 5) Persist canonical JSON files atomically
    save_json_atomic(state_path, state)
    save_json_atomic(portfolio_path, portfolio)
    save_json_atomic(trades_path, trades_doc)
    save_json_atomic(nav_path, nav_doc)
    save_json_atomic(watchlist_path, latest_watchlist)

    # 6) Mirror to docs/data/ and commit/push to GitHub Pages
    mirror_data_for_github_pages(config)
    if not no_push:
        git_commit_and_push(
            config=config,
            commit_message=f"chore(daily): update simulated portfolio for {last_iso}",
            push=True,
        )

    # 7) Optional webhook summary notification
    summary = portfolio.get("summary", {})
    notif_lines = [
        f"交易日：{last_iso}",
        f"總資產：NT${portfolio['total_equity']:,.0f}（總報酬 {summary.get('total_return_pct', 0):+.2f}%）",
        f"對比 0050：{summary.get('excess_vs_0050_pct', 0):+.2f}% ｜ 對比 OTC：{summary.get('excess_vs_otc_pct', 0):+.2f}%",
        f"大盤風向：{portfolio.get('market_view', '')}",
        f"今日成交/觸發事件：{len(all_events)} 筆 ｜ 明日條件單：{len(portfolio.get('pending_orders', []))} 筆",
    ]
    for o in portfolio.get("pending_orders", []):
        notif_lines.append(
            f"  • [{o['action']}] {o['ticker']} {o['name']} "
            f"(上限:{o.get('trigger_price_max')} / 停損:{o.get('stop_loss')} / 目標:{o.get('target_price')})"
        )
    send_notification(config, f"Gemini 台股模擬經理人日報 ({last_iso})", "\n".join(notif_lines))

    return {
        "status": "OK",
        "date": last_iso,
        "events": all_events,
        "decision": latest_decision,
        "summary": summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Gemini 台股模擬經理人 - 每日盤後總入口")
    parser.add_argument("--date", type=str, default=None, help="指定執行交易日 (YYYY-MM-DD)")
    parser.add_argument("--force", action="store_true", help="忽略防重複檢查，強制重跑指定日期")
    parser.add_argument("--dry-run", action="store_true", help="試跑但不寫入 data/ 與 Git")
    parser.add_argument("--mock-gemini", action="store_true", help="使用模擬決策取代呼叫本機 Gemini CLI")
    parser.add_argument("--no-push", action="store_true", help="只更新本機 JSON，不執行 git commit/push")
    args = parser.parse_args()

    config = load_config()
    setup_logging(config)

    try:
        result = run_daily_pipeline(
            config=config,
            target_date_str=args.date,
            force=args.force,
            dry_run=args.dry_run,
            mock_gemini=args.mock_gemini,
            no_push=args.no_push,
        )
        logging.getLogger("run_daily").info("每日流程結束：%s", result.get("status"))
        return 0
    except Exception as exc:
        logging.getLogger("run_daily").error("每日流程發生異常：%s\n%s", exc, traceback.format_exc())
        send_notification(
            config,
            "Gemini 台股模擬經理人 - 每日腳本異常警報",
            f"執行失敗：{exc}\n請檢查 logs/ 資料夾內今日 log。",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
