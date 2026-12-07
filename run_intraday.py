from __future__ import annotations

import argparse
import logging
import sys
import traceback
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from config import AppConfig, load_config
from run_daily import load_json, save_json_atomic
from scripts.broker_sim import simulate_trading_day
from scripts.fetch_intraday import IntradayQuoteFetcher
from scripts.git_sync import git_commit_and_push, git_pull_rebase, mirror_data_for_github_pages
from scripts.notify import send_notification


def setup_logging(config: AppConfig) -> None:
    config.logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = config.logs_dir / f"intraday_{datetime.now().strftime('%Y%m%d')}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


def _refresh_intraday_summary(portfolio: Dict[str, Any], trades_doc: Dict[str, Any], config: AppConfig) -> None:
    """Update portfolio summary KPIs with latest intraday mark-to-market equity and cash ratio."""
    summary = portfolio.setdefault("summary", {})
    initial_capital = float(portfolio.get("initial_capital", config.initial_capital))
    equity = float(portfolio.get("total_equity", initial_capital))
    cash = float(portfolio.get("cash", equity))

    all_trades = trades_doc.get("trades", [])
    closed_trades = [t for t in all_trades if t.get("status") == "CLOSED"]
    wins = [t for t in closed_trades if float(t.get("realized_pnl") or 0.0) > 0]

    summary["total_return_pct"] = round((equity / initial_capital - 1.0) * 100.0, 2) if initial_capital > 0 else 0.0
    summary["cash_ratio_pct"] = round((cash / equity) * 100.0, 2) if equity > 0 else 100.0
    summary["realized_pnl"] = round(sum(float(t.get("realized_pnl") or 0.0) for t in closed_trades), 2)
    summary["unrealized_pnl"] = round(
        sum(float(h.get("unrealized_pnl") or 0.0) for h in portfolio.get("holdings", [])), 2
    )
    summary["closed_trades"] = len(closed_trades)
    summary["open_positions"] = len(portfolio.get("holdings", []))
    summary["total_fees_paid"] = round(sum(float(t.get("total_cost") or 0.0) for t in all_trades), 2)
    if closed_trades:
        summary["win_rate_pct"] = round((len(wins) / len(closed_trades)) * 100.0, 2)


def run_intraday_pipeline(
    *,
    config: AppConfig,
    force: bool = False,
    dry_run: bool = False,
    no_push: bool = False,
    fetcher: Optional[IntradayQuoteFetcher] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Intraday pure-execution pass (09:35 & 12:50 on weekdays, zero AI quota used):
    1) Fetch live TWSE/TPEx MIS quotes for all current holdings & pending conditional orders.
    2) Execute triggered BUY / SELL / UPDATE_STOP / stop-loss / take-profit orders immediately.
    3) Keep unfilled BUY orders in pending_orders for later sessions today.
    4) Update portfolio.json & trades.json and push to GitHub Pages.
    """
    logger = logging.getLogger("run_intraday")
    dt = now or datetime.now()
    if not force and dt.weekday() >= 5:
        logger.info("週末休市，跳過盤中撮合。")
        return {"status": "SKIPPED_WEEKEND"}

    if not dry_run and not no_push and config.auto_git_push:
        git_pull_rebase(config)

    data_dir = config.data_dir
    portfolio_path = data_dir / "portfolio.json"
    trades_path = data_dir / "trades.json"
    watchlist_path = data_dir / "watchlist.json"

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
    watchlist = load_json(watchlist_path, {"candidates": []})

    holdings = portfolio.get("holdings", [])
    pending_orders = portfolio.get("pending_orders", [])
    if not holdings and not pending_orders:
        logger.info("目前無持倉亦無待觸發條件單，跳過本次盤中撮合。")
        return {"status": "NO_ACTIVE_ORDERS", "events": []}

    # Collect (ticker, market_hint) pairs
    market_hints: Dict[str, Optional[str]] = {}
    for c in watchlist.get("candidates", []):
        market_hints[c["ticker"]] = c.get("market")
    for h in holdings:
        market_hints[h["ticker"]] = h.get("market")

    targets: List[Tuple[str, Optional[str]]] = []
    seen = set()
    for item in [*holdings, *pending_orders]:
        t = item.get("ticker")
        if t and t not in seen:
            seen.add(t)
            targets.append((t, market_hints.get(t)))

    quote_fetcher = fetcher or IntradayQuoteFetcher(config)
    snapshot = quote_fetcher.build_intraday_snapshot(targets, now=dt)
    if not snapshot.get("stocks"):
        logger.warning("盤中即時報價為空（可能為國定假日休市或網路異常），跳過本次撮合。")
        return {"status": "NO_LIVE_QUOTES", "events": []}

    intraday_phase = "MORNING" if dt.hour < 12 else "NOON"
    events = simulate_trading_day(
        portfolio=portfolio,
        trades_doc=trades_doc,
        snapshot=snapshot,
        config=config,
        intraday=True,
        intraday_phase=intraday_phase,
    )
    _refresh_intraday_summary(portfolio, trades_doc, config)
    portfolio["last_intraday_sync"] = snapshot["timestamp"]

    executed_events = [e for e in events if e.get("type") in ("BUY", "SELL", "UPDATE_STOP")]
    logger.info(
        "盤中撮合完成 (%s)：實際成交/異動 %d 筆，總事件 %d 筆，總資產 NT$%.0f。",
        snapshot["timestamp"],
        len(executed_events),
        len(events),
        portfolio["total_equity"],
    )

    if dry_run:
        logger.info("[DRY-RUN] 盤中試跑完成（未寫入檔案與 Git）。")
        return {"status": "DRY_RUN_OK", "events": events, "executed": executed_events}

    save_json_atomic(portfolio_path, portfolio)
    save_json_atomic(trades_path, trades_doc)
    mirror_data_for_github_pages(config)

    if not no_push:
        time_tag = dt.strftime("%Y-%m-%d %H:%M")
        git_commit_and_push(
            config=config,
            commit_message=f"chore(intraday): execute orders & sync quotes ({time_tag})",
            push=True,
        )

    if executed_events:
        lines = [
            f"盤中時間：{snapshot['timestamp']}",
            f"即時總資產：NT${portfolio['total_equity']:,.0f}（現金水位 {portfolio['summary'].get('cash_ratio_pct', 0):.1f}%）",
        ]
        for ev in executed_events:
            if ev["type"] == "BUY":
                lines.append(f"  • [買進成交] {ev['ticker']} {ev['name']} {ev['shares']}股 @ {ev['price']} (停損:{ev['stop_loss']})")
            elif ev["type"] == "SELL":
                lines.append(f"  • [賣出成交] {ev['ticker']} {ev['name']} @ {ev['price']} ({ev['net_return_pct']:+.2f}%) - {ev['reason']}")
            elif ev["type"] == "UPDATE_STOP":
                lines.append(f"  • [更新停損] {ev['ticker']} {ev['name']} {ev['old_stop']} -> {ev['new_stop']}")
        send_notification(config, f"Gemini 台股經理人盤中成交快訊 ({dt.strftime('%H:%M')})", "\n".join(lines))

    return {
        "status": "OK",
        "timestamp": snapshot["timestamp"],
        "events": events,
        "executed": executed_events,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Gemini 台股模擬經理人 - 盤中即時撮合入口（09:35 / 12:50）")
    parser.add_argument("--force", action="store_true", help="忽略週末檢查強制執行")
    parser.add_argument("--dry-run", action="store_true", help="試跑但不寫入 data/ 與 Git")
    parser.add_argument("--no-push", action="store_true", help="只更新本機 JSON，不執行 git commit/push")
    args = parser.parse_args()

    config = load_config()
    setup_logging(config)

    try:
        res = run_intraday_pipeline(
            config=config,
            force=args.force,
            dry_run=args.dry_run,
            no_push=args.no_push,
        )
        logging.getLogger("run_intraday").info("盤中流程結束：%s", res.get("status"))
        return 0
    except Exception as exc:
        logging.getLogger("run_intraday").error("盤中流程發生異常：%s\n%s", exc, traceback.format_exc())
        send_notification(config, "Gemini 盤中撮合異常警報", f"執行失敗：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
