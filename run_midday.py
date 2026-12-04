from __future__ import annotations

import argparse
import logging
import sys
import traceback
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from config import AppConfig, load_config
from run_daily import load_json, save_json_atomic
from scripts.fetch_intraday import IntradayQuoteFetcher
from scripts.gemini_cli_runner import run_session_research_via_gemini
from scripts.git_sync import git_commit_and_push, git_pull_rebase, mirror_data_for_github_pages
from scripts.notify import send_notification
from scripts.session_research import (
    apply_defensive_adjustments,
    get_notes_for_date,
    upsert_research_note,
)


def setup_logging(config: AppConfig) -> None:
    config.logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = config.logs_dir / f"midday_{datetime.now().strftime('%Y%m%d')}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


def _enrich_live_quotes(
    *,
    holdings: List[Dict[str, Any]],
    pending_orders: List[Dict[str, Any]],
    quotes: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    holding_live: List[Dict[str, Any]] = []
    for h in holdings:
        t = h["ticker"]
        q = quotes.get(t)
        cost = float(h.get("avg_cost", 0.0))
        stop = float(h.get("stop_loss", 0.0))
        target = float(h.get("target_price", 0.0))
        if q:
            price = float(q["close"])
            high = float(q["high"])
            low = float(q["low"])
            prev = float(q.get("prev_close") or price)
            intraday_swing_pct = round(((high - low) / prev) * 100.0, 2) if prev > 0 else 0.0
            unrealized_pct = round(((price / cost) - 1.0) * 100.0, 2) if cost > 0 else 0.0
            dist_to_stop_pct = round(((price / stop) - 1.0) * 100.0, 2) if stop > 0 else None
            dist_to_target_pct = round(((target / price) - 1.0) * 100.0, 2) if target > 0 and price > 0 else None
            holding_live.append(
                {
                    "ticker": t,
                    "name": h.get("name"),
                    "avg_cost": cost,
                    "stop_loss": stop,
                    "target_price": target,
                    "open": q.get("open"),
                    "high": high,
                    "low": low,
                    "live_price": price,
                    "pct_change": q.get("pct_change"),
                    "intraday_swing_pct": intraday_swing_pct,
                    "volume_shares": q.get("volume"),
                    "unrealized_pct": unrealized_pct,
                    "dist_to_stop_pct": dist_to_stop_pct,
                    "dist_to_target_pct": dist_to_target_pct,
                    "invalidation_short_term": h.get("invalidation_short_term"),
                }
            )
        else:
            holding_live.append(
                {
                    "ticker": t,
                    "name": h.get("name"),
                    "avg_cost": cost,
                    "stop_loss": stop,
                    "target_price": target,
                    "live_price": None,
                    "note": "未取得盤中即時報價",
                }
            )

    pending_live: List[Dict[str, Any]] = []
    for o in pending_orders:
        t = o.get("ticker")
        q = quotes.get(t) if t else None
        pending_live.append(
            {
                "action": o.get("action"),
                "ticker": t,
                "name": o.get("name"),
                "trigger_price_max": o.get("trigger_price_max"),
                "stop_loss": o.get("stop_loss"),
                "target_price": o.get("target_price"),
                "live_price": q.get("close") if q else None,
                "pct_change": q.get("pct_change") if q else None,
                "high": q.get("high") if q else None,
                "low": q.get("low") if q else None,
            }
        )

    return {
        "benchmark_0050": quotes.get("0050"),
        "holdings_live": holding_live,
        "pending_orders_live": pending_live,
    }


def run_midday_pipeline(
    *,
    config: AppConfig,
    force: bool = False,
    dry_run: bool = False,
    no_push: bool = False,
    fetcher: Optional[IntradayQuoteFetcher] = None,
    cli_invoker: Optional[Callable[[str, str], str]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    12:30 Midday Intraday Anomaly Research & Risk Check:
    - Fetches live TWSE/TPEx MIS quotes for 0050, holdings, and pending orders.
    - Investigates significant intraday moves (>=2.5% or wide swing) via web news search.
    - Applies defensive-only adjustments before 12:50 intraday broker execution.
    - Persists note to data/research_notes.json for 16:30 post-market manager handoff.
    """
    logger = logging.getLogger("run_midday")
    dt = now or datetime.now()
    if not force and dt.weekday() >= 5:
        logger.info("週末休市，跳過午盤巡檢。")
        return {"status": "SKIPPED_WEEKEND"}

    if not dry_run and not no_push and config.auto_git_push:
        git_pull_rebase(config)

    iso_date = dt.strftime("%Y-%m-%d")
    data_dir = config.data_dir
    portfolio_path = data_dir / "portfolio.json"
    watchlist_path = data_dir / "watchlist.json"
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
    watchlist = load_json(watchlist_path, {"candidates": []})
    notes_doc = load_json(notes_path, {"notes": []})

    holdings = portfolio.get("holdings", [])
    pending_orders = portfolio.get("pending_orders", [])

    market_hints: Dict[str, Optional[str]] = {"0050": "TWSE"}
    for c in watchlist.get("candidates", []):
        market_hints[c["ticker"]] = c.get("market")
    for h in holdings:
        market_hints[h["ticker"]] = h.get("market")

    targets: List[Tuple[str, Optional[str]]] = [("0050", "TWSE")]
    seen = {"0050"}
    for item in [*holdings, *pending_orders]:
        t = item.get("ticker")
        if t and t not in seen:
            seen.add(t)
            targets.append((t, market_hints.get(t)))

    quote_fetcher = fetcher or IntradayQuoteFetcher(config)
    quotes = quote_fetcher.fetch_quotes(targets)
    if not quotes:
        logger.warning("未取得任何午盤即時報價（可能為國定假日或網路異常），跳過午盤巡檢。")
        return {"status": "NO_LIVE_QUOTES"}

    today_premarket = [n for n in get_notes_for_date(notes_doc, iso_date) if n.get("session") == "PREMARKET"]
    live_board = _enrich_live_quotes(
        holdings=holdings,
        pending_orders=pending_orders,
        quotes=quotes,
    )

    context_packet = {
        "today_date": iso_date,
        "timestamp": dt.strftime("%Y-%m-%d %H:%M:%S"),
        "today_premarket_brief": today_premarket[0] if today_premarket else None,
        "portfolio_summary": {
            "cash": portfolio.get("cash"),
            "total_equity": portfolio.get("total_equity"),
            "market_view": portfolio.get("market_view"),
        },
        **live_board,
    }

    report = run_session_research_via_gemini(
        session="MIDDAY",
        context_packet=context_packet,
        config=config,
        cli_invoker=cli_invoker,
    )

    applied = apply_defensive_adjustments(
        portfolio=portfolio,
        adjustments=report.get("order_adjustments", []),
        iso_date=iso_date,
        session="MIDDAY",
    )

    note_entry = {
        "date": iso_date,
        "session": "MIDDAY",
        "timestamp": dt.strftime("%Y-%m-%d %H:%M:%S"),
        "headline": report["headline"],
        "summary": report["summary"],
        "risk_alert_level": report.get("risk_alert_level", "LOW"),
        "holding_checks": report.get("holding_checks", []),
        "adjustments_applied": applied,
        "handoff_to_postmarket": report.get("handoff_to_postmarket", ""),
    }

    if dry_run:
        logger.info("[DRY-RUN] 午盤巡檢完成（未寫入檔案與 Git）。")
        return {"status": "DRY_RUN_OK", "report": note_entry, "applied": applied}

    upsert_research_note(notes_doc=notes_doc, note_entry=note_entry)
    save_json_atomic(notes_path, notes_doc)
    if applied:
        save_json_atomic(portfolio_path, portfolio)

    mirror_data_for_github_pages(config)
    if not no_push:
        git_commit_and_push(
            config=config,
            commit_message=f"chore(midday): intraday anomaly check for {iso_date}",
            push=True,
        )

    if applied or note_entry["risk_alert_level"] == "HIGH":
        send_notification(
            config,
            f"Gemini 午盤風控快訊 ({iso_date}) [{note_entry['risk_alert_level']}]",
            f"{note_entry['headline']}\n{note_entry['summary']}",
        )

    return {"status": "OK", "report": note_entry, "applied": applied}


def main() -> int:
    parser = argparse.ArgumentParser(description="Gemini 台股模擬經理人 - 12:30 午盤盤中異動巡檢")
    parser.add_argument("--force", action="store_true", help="忽略週末檢查強制執行")
    parser.add_argument("--dry-run", action="store_true", help="試跑但不寫入 data/ 與 Git")
    parser.add_argument("--no-push", action="store_true", help="只更新本機 JSON，不執行 git commit/push")
    args = parser.parse_args()

    config = load_config()
    setup_logging(config)

    try:
        res = run_midday_pipeline(
            config=config,
            force=args.force,
            dry_run=args.dry_run,
            no_push=args.no_push,
        )
        logging.getLogger("run_midday").info("午盤巡檢流程結束：%s", res.get("status"))
        return 0
    except Exception as exc:
        logging.getLogger("run_midday").error("午盤巡檢流程發生異常：%s\n%s", exc, traceback.format_exc())
        send_notification(config, "Gemini 午盤巡檢異常警報", f"執行失敗：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
