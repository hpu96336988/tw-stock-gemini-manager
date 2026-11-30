from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from config import AppConfig

logger = logging.getLogger(__name__)


def update_mfe_mae_for_trades(
    *,
    trades_doc: Dict[str, Any],
    snapshot: Dict[str, Any],
) -> None:
    """
    Update 5 / 10 / 20 trading-day MFE (Maximum Favorable Excursion) and
    MAE (Maximum Adverse Excursion) for every trade strictly after entry_date.
    Continues tracking up to 20 trading days even after position exit to separate
    stock selection quality from trade execution quality.
    """
    iso_date = snapshot["date"]
    stocks = snapshot.get("stocks", {})

    for tr in trades_doc.get("trades", []):
        entry_date = tr.get("entry_date")
        entry_price = float(tr.get("entry_price") or 0.0)
        if not entry_date or entry_price <= 0 or iso_date <= entry_date:
            continue

        attr = tr.setdefault(
            "attribution",
            {
                "trading_days_tracked": 0,
                "mfe_5d_pct": None,
                "mae_5d_pct": None,
                "mfe_10d_pct": None,
                "mae_10d_pct": None,
                "mfe_20d_pct": None,
                "mae_20d_pct": None,
                "daily_highs": [],
                "daily_lows": [],
                "tracked_dates": [],
            },
        )
        tracked_dates: List[str] = attr.setdefault("tracked_dates", [])
        if iso_date in tracked_dates or len(tracked_dates) >= 20:
            continue

        quote = stocks.get(tr["ticker"])
        if not quote:
            continue

        high_p = float(quote["high"])
        low_p = float(quote["low"])
        daily_highs: List[float] = attr.setdefault("daily_highs", [])
        daily_lows: List[float] = attr.setdefault("daily_lows", [])

        tracked_dates.append(iso_date)
        daily_highs.append(high_p)
        daily_lows.append(low_p)
        days = len(tracked_dates)
        attr["trading_days_tracked"] = days

        def _window_stats(n: int) -> tuple[float, float]:
            sub_h = daily_highs[:n]
            sub_l = daily_lows[:n]
            mfe = (max(sub_h) - entry_price) / entry_price * 100.0
            mae = (min(sub_l) - entry_price) / entry_price * 100.0
            return round(mfe, 2), round(mae, 2)

        # Populate live rolling values once at least 1 day is tracked, locking each window at 5 / 10 / 20 days
        if days >= 1:
            mfe5, mae5 = _window_stats(min(days, 5))
            attr["mfe_5d_pct"] = mfe5
            attr["mae_5d_pct"] = mae5
        if days >= 6:
            mfe10, mae10 = _window_stats(min(days, 10))
            attr["mfe_10d_pct"] = mfe10
            attr["mae_10d_pct"] = mae10
        if days >= 11:
            mfe20, mae20 = _window_stats(min(days, 20))
            attr["mfe_20d_pct"] = mfe20
            attr["mae_20d_pct"] = mae20


def compute_mdd_pct(equity_series: List[float]) -> float:
    """Calculate Maximum Drawdown percentage (returned as <= 0.0, e.g. -8.45)."""
    if not equity_series:
        return 0.0
    peak = equity_series[0]
    mdd = 0.0
    for val in equity_series:
        if val > peak:
            peak = val
        if peak > 0:
            dd = (val - peak) / peak * 100.0
            if dd < mdd:
                mdd = dd
    return round(mdd, 2)


def update_daily_metrics(
    *,
    state: Dict[str, Any],
    portfolio: Dict[str, Any],
    trades_doc: Dict[str, Any],
    nav_doc: Dict[str, Any],
    snapshot: Dict[str, Any],
    config: AppConfig,
) -> Dict[str, Any]:
    """
    Update:
    1) 5/10/20-day MFE/MAE across trades
    2) Daily NAV vs 0050 (dividend-adjusted if FinMind token set) vs OTC vs all-market random median (exm)
    3) Portfolio summary KPIs: Total Return, Excess Returns, MDD, Win Rate, Avg Win/Loss Ratio, Cash Ratio
    """
    iso_date = snapshot["date"]
    benchmarks = snapshot.get("benchmarks", {})

    # 1) Update Selection Attribution (5/10/20d MFE/MAE)
    update_mfe_mae_for_trades(trades_doc=trades_doc, snapshot=snapshot)

    # 2) Establish / update benchmark baselines
    baselines = state.setdefault(
        "benchmark_baselines",
        {
            "0050_base_price": None,
            "0050_dividend_adjusted": False,
            "otc_base_index": None,
            "taiex_base_index": None,
            "exm_cumulative_factor": 1.0,
        },
    )

    p0050: Optional[float] = benchmarks.get("0050_adj_close") or benchmarks.get("0050_close")
    otc_idx: Optional[float] = benchmarks.get("otc_close")
    taiex_idx: Optional[float] = benchmarks.get("taiex_close")
    exm_daily_pct: float = float(benchmarks.get("exm_daily_return_pct") or 0.0)

    is_first_day = state.get("inception_date") is None
    if is_first_day:
        state["inception_date"] = iso_date

    if baselines.get("0050_base_price") is None and p0050:
        baselines["0050_base_price"] = p0050
        baselines["0050_dividend_adjusted"] = bool(benchmarks.get("0050_dividend_adjusted"))
    if baselines.get("otc_base_index") is None and otc_idx:
        baselines["otc_base_index"] = otc_idx
    if baselines.get("taiex_base_index") is None and taiex_idx:
        baselines["taiex_base_index"] = taiex_idx

    # Update exm cumulative factor only once per date
    records: List[Dict[str, Any]] = nav_doc.setdefault("records", [])
    existing_idx = next((i for i, r in enumerate(records) if r.get("date") == iso_date), None)

    if existing_idx is None:
        if len(records) == 0:
            # Inception day: baseline 0.0% for all benchmarks so comparison starts cleanly on equal footing
            baselines["exm_cumulative_factor"] = 1.0
        else:
            prev_factor = float(baselines.get("exm_cumulative_factor", 1.0))
            baselines["exm_cumulative_factor"] = round(prev_factor * (1.0 + exm_daily_pct / 100.0), 6)

    def _pct_since_base(curr: Optional[float], base: Optional[float]) -> float:
        if curr is None or base is None or base <= 0:
            return 0.0
        return round((curr / base - 1.0) * 100.0, 2)

    bench_0050_pct = _pct_since_base(p0050, baselines.get("0050_base_price"))
    bench_otc_pct = _pct_since_base(otc_idx, baselines.get("otc_base_index"))
    bench_taiex_pct = _pct_since_base(taiex_idx, baselines.get("taiex_base_index"))
    bench_exm_pct = round((float(baselines.get("exm_cumulative_factor", 1.0)) - 1.0) * 100.0, 2)

    initial_capital = float(portfolio.get("initial_capital", config.initial_capital))
    equity = float(portfolio.get("total_equity", initial_capital))
    cash = float(portfolio.get("cash", equity))
    nav_return_pct = round((equity / initial_capital - 1.0) * 100.0, 2) if initial_capital > 0 else 0.0
    cash_ratio_pct = round((cash / equity) * 100.0, 2) if equity > 0 else 100.0

    nav_row = {
        "date": iso_date,
        "equity": round(equity, 2),
        "cash": round(cash, 2),
        "cash_ratio_pct": cash_ratio_pct,
        "holdings_count": len(portfolio.get("holdings", [])),
        "nav_return_pct": nav_return_pct,
        "benchmark_0050_pct": bench_0050_pct,
        "benchmark_0050_dividend_adjusted": bool(baselines.get("0050_dividend_adjusted")),
        "benchmark_otc_pct": bench_otc_pct,
        "benchmark_taiex_pct": bench_taiex_pct,
        "benchmark_exm_pct": bench_exm_pct,
        "excess_vs_0050_pct": round(nav_return_pct - bench_0050_pct, 2),
        "excess_vs_otc_pct": round(nav_return_pct - bench_otc_pct, 2),
        "excess_vs_exm_pct": round(nav_return_pct - bench_exm_pct, 2),
    }

    if existing_idx is not None:
        records[existing_idx] = nav_row
    else:
        records.append(nav_row)
    records.sort(key=lambda r: r["date"])

    # 3) Portfolio-level trading metrics (MDD, Win Rate, Avg Win/Loss Ratio, PnL, Fees)
    equity_curve = [initial_capital] + [float(r["equity"]) for r in records]
    mdd_pct = compute_mdd_pct(equity_curve)

    all_trades = trades_doc.get("trades", [])
    closed_trades = [t for t in all_trades if t.get("status") == "CLOSED"]
    wins = [t for t in closed_trades if float(t.get("realized_pnl") or 0.0) > 0]
    losses = [t for t in closed_trades if float(t.get("realized_pnl") or 0.0) <= 0]

    win_rate_pct = round((len(wins) / len(closed_trades)) * 100.0, 2) if closed_trades else 0.0
    avg_win_pct = (
        sum(float(t.get("net_return_pct") or 0.0) for t in wins) / len(wins) if wins else 0.0
    )
    avg_loss_pct = (
        abs(sum(float(t.get("net_return_pct") or 0.0) for t in losses) / len(losses)) if losses else 0.0
    )
    if avg_loss_pct > 0:
        avg_win_loss_ratio = round(avg_win_pct / avg_loss_pct, 2)
    elif avg_win_pct > 0:
        avg_win_loss_ratio = 9.99
    else:
        avg_win_loss_ratio = 0.0

    realized_pnl = round(sum(float(t.get("realized_pnl") or 0.0) for t in closed_trades), 2)
    unrealized_pnl = round(
        sum(float(h.get("unrealized_pnl") or 0.0) for h in portfolio.get("holdings", [])), 2
    )
    total_fees_paid = round(sum(float(t.get("total_cost") or 0.0) for t in all_trades), 2)

    summary = {
        "total_return_pct": nav_return_pct,
        "benchmark_0050_pct": bench_0050_pct,
        "benchmark_otc_pct": bench_otc_pct,
        "benchmark_exm_pct": bench_exm_pct,
        "excess_vs_0050_pct": nav_row["excess_vs_0050_pct"],
        "excess_vs_otc_pct": nav_row["excess_vs_otc_pct"],
        "excess_vs_exm_pct": nav_row["excess_vs_exm_pct"],
        "mdd_pct": mdd_pct,
        "win_rate_pct": win_rate_pct,
        "avg_win_loss_ratio": avg_win_loss_ratio,
        "cash_ratio_pct": cash_ratio_pct,
        "realized_pnl": realized_pnl,
        "unrealized_pnl": unrealized_pnl,
        "closed_trades": len(closed_trades),
        "open_positions": len(portfolio.get("holdings", [])),
        "total_fees_paid": total_fees_paid,
    }
    portfolio["summary"] = summary

    logger.info(
        "Metrics (%s): equity=%.0f (%.2f%%), vs0050=%.2f%%, vsOTC=%.2f%%, MDD=%.2f%%, winRate=%.1f%%",
        iso_date,
        equity,
        nav_return_pct,
        summary["excess_vs_0050_pct"],
        summary["excess_vs_otc_pct"],
        mdd_pct,
        win_rate_pct,
    )
    return summary
