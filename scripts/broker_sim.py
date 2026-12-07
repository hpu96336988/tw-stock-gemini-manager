from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional, Tuple

from config import AppConfig

logger = logging.getLogger(__name__)


def _is_limit_down_locked(quote: Dict[str, Any]) -> bool:
    """
    Detect Taiwan stock limit-down lock (跌停鎖死、無買盤承接 -> 真實市場賣不掉).
    - Intraday MIS provides explicit `is_limit_down_locked` based on bid book == empty at limit-down price.
    - Post-market OHLC fallback: flat single-price bar (O==H==L==C) with pct_change <= -9.5%.
    """
    if quote.get("is_limit_down_locked"):
        return True
    open_p = float(quote.get("open") or 0.0)
    high_p = float(quote.get("high") or 0.0)
    low_p = float(quote.get("low") or 0.0)
    close_p = float(quote.get("close") or 0.0)
    pct = quote.get("pct_change")
    if pct is not None and open_p > 0 and open_p == high_p == low_p == close_p and float(pct) <= -9.5:
        return True
    return False


def _is_limit_up_locked(quote: Dict[str, Any]) -> bool:
    """
    Detect Taiwan stock limit-up lock (漲停鎖死、無賣盤 -> 真實市場買不到).
    - Intraday MIS provides explicit `is_limit_up_locked` based on ask book == empty at limit-up price.
    - Post-market OHLC fallback: flat single-price bar (O==H==L==C) with pct_change >= 9.5%.
    """
    if quote.get("is_limit_up_locked"):
        return True
    open_p = float(quote.get("open") or 0.0)
    high_p = float(quote.get("high") or 0.0)
    low_p = float(quote.get("low") or 0.0)
    close_p = float(quote.get("close") or 0.0)
    pct = quote.get("pct_change")
    if pct is not None and open_p > 0 and open_p == high_p == low_p == close_p and float(pct) >= 9.5:
        return True
    return False


def _next_trade_id(trades: List[Dict[str, Any]], iso_date: str) -> str:
    prefix = f"T{iso_date.replace('-', '')}"
    existing = [t for t in trades if str(t.get("trade_id", "")).startswith(prefix)]
    return f"{prefix}-{len(existing) + 1:02d}"


def _calc_equity(cash: float, holdings: List[Dict[str, Any]], stocks: Dict[str, Dict[str, Any]]) -> float:
    equity = float(cash)
    for h in holdings:
        quote = stocks.get(h["ticker"])
        price = float(quote["close"]) if quote else float(h.get("current_price", h["avg_cost"]))
        equity += int(h["shares"]) * price
    return equity


def _calc_0050_exposure(holdings: List[Dict[str, Any]], stocks: Dict[str, Dict[str, Any]]) -> float:
    exposure = 0.0
    for h in holdings:
        quote = stocks.get(h["ticker"])
        is_0050 = bool(h.get("is_0050")) or bool(quote.get("is_0050") if quote else False)
        if is_0050:
            price = float(quote["close"]) if quote else float(h.get("current_price", h["avg_cost"]))
            exposure += int(h["shares"]) * price
    return exposure


def _close_holding(
    *,
    holding: Dict[str, Any],
    exit_price: float,
    exit_date: str,
    exit_reason: str,
    trades: List[Dict[str, Any]],
    config: AppConfig,
) -> Tuple[float, Dict[str, Any]]:
    """Close a position, deduct sell cost (0.45%), and update the append-only trades ledger."""
    shares = int(holding["shares"])
    gross_proceeds = shares * exit_price
    sell_fee = round(gross_proceeds * config.sell_cost_rate, 2)
    net_proceeds = round(gross_proceeds - sell_fee, 2)

    entry_gross = shares * float(holding["avg_cost"])
    buy_fee = float(holding.get("buy_fee", round(entry_gross * config.buy_cost_rate, 2)))
    total_cost = round(buy_fee + sell_fee, 2)
    total_invested = entry_gross + buy_fee
    realized_pnl = round(net_proceeds - total_invested, 2)
    net_return_pct = round((realized_pnl / total_invested) * 100.0, 2) if total_invested > 0 else 0.0

    # Update matching trade record (append-only ledger: never delete)
    matched = None
    for tr in reversed(trades):
        if tr.get("trade_id") == holding.get("trade_id") or (
            tr.get("ticker") == holding["ticker"] and tr.get("status") == "OPEN"
        ):
            matched = tr
            break

    if matched is not None:
        matched["status"] = "CLOSED"
        matched["exit_date"] = exit_date
        matched["exit_price"] = round(exit_price, 2)
        matched["exit_reason"] = exit_reason
        matched["sell_fee"] = sell_fee
        matched["total_cost"] = total_cost
        matched["realized_pnl"] = realized_pnl
        matched["net_return_pct"] = net_return_pct

    event = {
        "type": "SELL",
        "date": exit_date,
        "ticker": holding["ticker"],
        "name": holding["name"],
        "shares": shares,
        "price": round(exit_price, 2),
        "reason": exit_reason,
        "realized_pnl": realized_pnl,
        "net_return_pct": net_return_pct,
        "fee": sell_fee,
    }
    return net_proceeds, event


def simulate_trading_day(
    *,
    portfolio: Dict[str, Any],
    trades_doc: Dict[str, Any],
    snapshot: Dict[str, Any],
    config: AppConfig,
    intraday: bool = False,
    intraday_phase: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Simulate execution on today's OHLC (post-market) or live intraday quotes for:
    1) Pending UPDATE_STOP orders
    2) Existing holdings: explicit SELL, automatic stop-loss (Option B: deferred during 09:35 morning panic,
       confirmed at 12:50 pre-close or 16:30 close), and automatic take-profit
    3) Pending conditional BUY orders (enforcing 0.6% round-trip cost split, risk limits, and limit-up lock)

    Realism guards:
    - Limit-down locked (跌停鎖死無買盤): SELL / stop-loss cannot fill; holding stays open.
    - Limit-up locked (漲停鎖死無賣盤): BUY cannot fill; kept in pending_orders intraday.
    """
    iso_date = snapshot["date"]
    stocks = snapshot.get("stocks", {})
    trades: List[Dict[str, Any]] = trades_doc.setdefault("trades", [])
    holdings: List[Dict[str, Any]] = portfolio.setdefault("holdings", [])
    pending_orders: List[Dict[str, Any]] = portfolio.get("pending_orders", [])
    cash = float(portfolio.get("cash", config.initial_capital))
    events: List[Dict[str, Any]] = []
    remaining_pending_orders: List[Dict[str, Any]] = []

    sell_orders_by_ticker: Dict[str, Dict[str, Any]] = {}
    buy_orders: List[Dict[str, Any]] = []

    # Step 1: Apply UPDATE_STOP orders and partition pending SELL/BUY orders
    for order in pending_orders:
        action = order.get("action")
        ticker = order.get("ticker")
        if action == "UPDATE_STOP":
            for h in holdings:
                if h["ticker"] == ticker:
                    old_stop = h.get("stop_loss")
                    if order.get("stop_loss") is not None:
                        h["stop_loss"] = round(float(order["stop_loss"]), 2)
                    if order.get("target_price") is not None:
                        h["target_price"] = round(float(order["target_price"]), 2)
                    if order.get("invalidation_short_term"):
                        h["invalidation_short_term"] = order["invalidation_short_term"]
                    events.append(
                        {
                            "type": "UPDATE_STOP",
                            "date": iso_date,
                            "ticker": ticker,
                            "name": h["name"],
                            "old_stop": old_stop,
                            "new_stop": h.get("stop_loss"),
                            "reason": order.get("catalyst_2_4w", "上移保護停損"),
                        }
                    )
                    break
        elif action == "SELL":
            sell_orders_by_ticker[ticker] = order
        elif action == "BUY":
            buy_orders.append(order)

    # Step 2: Check exits on existing holdings (explicit SELL -> stop_loss -> target_price)
    surviving_holdings: List[Dict[str, Any]] = []
    for h in holdings:
        ticker = h["ticker"]
        quote = stocks.get(ticker)
        if not quote:
            surviving_holdings.append(h)
            if intraday and ticker in sell_orders_by_ticker:
                remaining_pending_orders.append(sell_orders_by_ticker[ticker])
            continue

        open_p = float(quote["open"])
        high_p = float(quote["high"])
        low_p = float(quote["low"])
        close_p = float(quote["close"])

        # Explicit manager SELL: executes at live price (intraday) or open (post-market)
        if ticker in sell_orders_by_ticker:
            sell_order = sell_orders_by_ticker[ticker]
            if _is_limit_down_locked(quote):
                events.append(
                    {
                        "type": "SELL_BLOCKED_LIMIT_DOWN",
                        "date": iso_date,
                        "ticker": ticker,
                        "name": h["name"],
                        "price": round(close_p, 2),
                        "reason": "跌停鎖死無買盤承接，主動賣出無法成交（留倉待打開）",
                    }
                )
                if intraday:
                    remaining_pending_orders.append(sell_order)
                h["current_price"] = round(close_p, 2)
                surviving_holdings.append(h)
                continue
            exec_price = close_p if intraday else open_p
            reason = f"經理人主動賣出：{sell_order.get('catalyst_2_4w', '條件出場')}"
            proceeds, ev = _close_holding(
                holding=h,
                exit_price=exec_price,
                exit_date=iso_date,
                exit_reason=reason,
                trades=trades,
                config=config,
            )
            cash = round(cash + proceeds, 2)
            events.append(ev)
            continue

        stop_loss = h.get("stop_loss")
        target_price = h.get("target_price")

        # Option B closing/pre-close confirmation rule:
        # - 09:35 MORNING: defer automatic stop-loss to avoid morning panic shakeouts
        # - 12:50 NOON / 16:30 POSTMARKET: confirm via current/closing price <= stop_loss
        phase = (intraday_phase or ("NOON" if intraday else "POSTMARKET")).upper()
        stop_breached_now = stop_loss is not None and close_p <= float(stop_loss)
        stop_touched_intraday = stop_loss is not None and (low_p <= float(stop_loss) or close_p <= float(stop_loss))
        target_hit = target_price is not None and (high_p >= float(target_price) or close_p >= float(target_price))

        # Conservative intrabar rule: if open already gaps above target, take-profit wins;
        # otherwise if both stop and target hit same bar (when stop is active), stop-loss wins.
        if target_hit and (not stop_breached_now or open_p >= float(target_price)):
            fill_price = max(open_p, float(target_price)) if open_p >= float(target_price) else float(target_price)
            proceeds, ev = _close_holding(
                holding=h,
                exit_price=fill_price,
                exit_date=iso_date,
                exit_reason=f"觸及目標價 {target_price} 停利出場",
                trades=trades,
                config=config,
            )
            cash = round(cash + proceeds, 2)
            events.append(ev)
            continue

        if intraday and phase == "MORNING":
            if stop_touched_intraday:
                events.append(
                    {
                        "type": "STOP_DEFERRED",
                        "date": iso_date,
                        "ticker": ticker,
                        "name": h["name"],
                        "price": round(close_p, 2),
                        "stop_loss": float(stop_loss),
                        "reason": f"早盤觸及/跌破停損 {stop_loss}（現價 {close_p}），避開早盤恐慌洗盤，延至 12:50 尾盤確認",
                    }
                )
        elif stop_breached_now:
            if _is_limit_down_locked(quote):
                events.append(
                    {
                        "type": "SELL_BLOCKED_LIMIT_DOWN",
                        "date": iso_date,
                        "ticker": ticker,
                        "name": h["name"],
                        "price": round(close_p, 2),
                        "reason": f"觸及停損 {stop_loss} 但跌停鎖死無買盤承接，無法賣出（留倉待打開）",
                    }
                )
            else:
                if intraday:
                    fill_price = close_p
                else:
                    fill_price = min(open_p, float(stop_loss)) if open_p <= float(stop_loss) else close_p
                proceeds, ev = _close_holding(
                    holding=h,
                    exit_price=fill_price,
                    exit_date=iso_date,
                    exit_reason=f"尾盤/收盤確認跌破停損線 {stop_loss} 紀律停損",
                    trades=trades,
                    config=config,
                )
                cash = round(cash + proceeds, 2)
                events.append(ev)
                continue

        # Still holding: increment holding days only once at post-market for positions held before today
        if not intraday and h.get("entry_date") != iso_date:
            h["holding_days"] = int(h.get("holding_days", 0)) + 1
        h["current_price"] = round(close_p, 2)
        surviving_holdings.append(h)

    holdings[:] = surviving_holdings

    # Step 3: Process pending conditional BUY orders
    held_tickers = {h["ticker"] for h in holdings}
    for order in buy_orders:
        ticker = order["ticker"]
        quote = stocks.get(ticker)
        if not quote:
            if intraday:
                remaining_pending_orders.append(order)
            events.append(
                {
                    "type": "BUY_SKIPPED",
                    "date": iso_date,
                    "ticker": ticker,
                    "name": order.get("name", ticker),
                    "reason": "當日無官方報價資料",
                }
            )
            continue

        if ticker in held_tickers:
            events.append(
                {
                    "type": "BUY_SKIPPED",
                    "date": iso_date,
                    "ticker": ticker,
                    "name": quote["name"],
                    "reason": "已持有該標的，避免重複建倉",
                }
            )
            continue

        if len(holdings) >= config.max_holdings:
            events.append(
                {
                    "type": "BUY_SKIPPED",
                    "date": iso_date,
                    "ticker": ticker,
                    "name": quote["name"],
                    "reason": f"已達最大持股檔數上限 ({config.max_holdings})",
                }
            )
            continue

        trigger_max = float(order["trigger_price_max"])
        open_p = float(quote["open"])
        low_p = float(quote["low"])
        close_p = float(quote["close"])

        if _is_limit_up_locked(quote):
            if intraday:
                remaining_pending_orders.append(order)
            events.append(
                {
                    "type": "BUY_SKIPPED",
                    "date": iso_date,
                    "ticker": ticker,
                    "name": quote["name"],
                    "reason": "漲停鎖死無賣盤，無法買進",
                }
            )
            continue

        # Conditional buy triggers if open, intraday low, or live price reaches <= trigger_price_max
        if low_p > trigger_max and open_p > trigger_max and close_p > trigger_max:
            if intraday:
                # Keep unfilled conditional buy order alive for 12:50 / 16:30 checks
                remaining_pending_orders.append(order)
            events.append(
                {
                    "type": "BUY_MISSED",
                    "date": iso_date,
                    "ticker": ticker,
                    "name": quote["name"],
                    "reason": f"未觸價（最低 {low_p} > 買進上限 {trigger_max}）",
                }
            )
            continue

        fill_price = min(close_p if intraday else open_p, trigger_max)

        total_equity = _calc_equity(cash, holdings, stocks)
        alloc_pct = min(float(order.get("allocation_pct", 10.0)), config.max_position_pct)
        target_budget = total_equity * (alloc_pct / 100.0)

        # Enforce optional 0050 constituent cap
        is_0050 = bool(quote.get("is_0050", False))
        if is_0050 and config.max_0050_pct < 100.0:
            current_0050_val = _calc_0050_exposure(holdings, stocks)
            max_0050_val = total_equity * (config.max_0050_pct / 100.0)
            remaining_0050_room = max(0.0, max_0050_val - current_0050_val)
            if remaining_0050_room < fill_price * config.lot_size:
                events.append(
                    {
                        "type": "BUY_SKIPPED",
                        "date": iso_date,
                        "ticker": ticker,
                        "name": quote["name"],
                        "reason": f"超過 0050 成分股比例上限 ({config.max_0050_pct}%)",
                    }
                )
                continue
            target_budget = min(target_budget, remaining_0050_room)

        # Ensure budget fits inside available cash (including buy fee)
        max_affordable_gross = cash / (1.0 + config.buy_cost_rate)
        gross_budget = min(target_budget, max_affordable_gross)

        lot = max(1, int(config.lot_size))
        shares = int(math.floor(gross_budget / fill_price / lot) * lot)
        if shares <= 0:
            events.append(
                {
                    "type": "BUY_SKIPPED",
                    "date": iso_date,
                    "ticker": ticker,
                    "name": quote["name"],
                    "reason": "可用現金不足以買入最小交易單位",
                }
            )
            continue

        gross_cost = shares * fill_price
        buy_fee = round(gross_cost * config.buy_cost_rate, 2)
        total_outflow = round(gross_cost + buy_fee, 2)
        cash = round(cash - total_outflow, 2)

        trade_id = _next_trade_id(trades, iso_date)
        holding_obj = {
            "trade_id": trade_id,
            "ticker": ticker,
            "name": quote["name"],
            "market": quote.get("market", "TWSE"),
            "industry_name": quote.get("industry_name", ""),
            "is_0050": is_0050,
            "entry_date": iso_date,
            "shares": shares,
            "avg_cost": round(fill_price, 2),
            "buy_fee": buy_fee,
            "current_price": round(close_p, 2),
            "target_price": round(float(order["target_price"]), 2),
            "stop_loss": round(float(order["stop_loss"]), 2),
            "catalyst_2_4w": order["catalyst_2_4w"],
            "invalidation_short_term": order["invalidation_short_term"],
            "holding_days": 1,
        }
        holdings.append(holding_obj)
        held_tickers.add(ticker)

        # Append to append-only trades ledger with 5/10/20d MFE/MAE attribution slots
        trades.append(
            {
                "trade_id": trade_id,
                "ticker": ticker,
                "name": quote["name"],
                "market": quote.get("market", "TWSE"),
                "industry_name": quote.get("industry_name", ""),
                "is_0050": is_0050,
                "status": "OPEN",
                "entry_date": iso_date,
                "entry_price": round(fill_price, 2),
                "shares": shares,
                "buy_fee": buy_fee,
                "sell_fee": 0.0,
                "total_cost": buy_fee,
                "target_price": round(float(order["target_price"]), 2),
                "stop_loss": round(float(order["stop_loss"]), 2),
                "catalyst_2_4w": order["catalyst_2_4w"],
                "invalidation_short_term": order["invalidation_short_term"],
                "exit_date": None,
                "exit_price": None,
                "exit_reason": None,
                "realized_pnl": None,
                "net_return_pct": None,
                "attribution": {
                    "trading_days_tracked": 0,
                    "mfe_5d_pct": None,
                    "mae_5d_pct": None,
                    "mfe_10d_pct": None,
                    "mae_10d_pct": None,
                    "mfe_20d_pct": None,
                    "mae_20d_pct": None,
                    "daily_highs": [],
                    "daily_lows": [],
                },
            }
        )

        events.append(
            {
                "type": "BUY",
                "date": iso_date,
                "ticker": ticker,
                "name": quote["name"],
                "shares": shares,
                "price": round(fill_price, 2),
                "fee": buy_fee,
                "stop_loss": holding_obj["stop_loss"],
                "target_price": holding_obj["target_price"],
            }
        )

    # Step 4: Mark-to-market all holdings with current price and compute unrealized PnL
    total_market_value = 0.0
    total_unrealized_pnl = 0.0
    for h in holdings:
        quote = stocks.get(h["ticker"])
        close_p = float(quote["close"]) if quote else float(h.get("current_price", h["avg_cost"]))
        shares = int(h["shares"])
        market_value = round(shares * close_p, 2)
        est_exit_fee = round(market_value * config.sell_cost_rate, 2)
        invested = shares * float(h["avg_cost"]) + float(h.get("buy_fee", 0.0))
        unrealized_pnl = round(market_value - est_exit_fee - invested, 2)
        unrealized_pct = round((unrealized_pnl / invested) * 100.0, 2) if invested > 0 else 0.0

        h["current_price"] = round(close_p, 2)
        h["market_value"] = market_value
        h["unrealized_pnl"] = unrealized_pnl
        h["unrealized_return_pct"] = unrealized_pct

        total_market_value += market_value
        total_unrealized_pnl += unrealized_pnl

    portfolio["cash"] = round(cash, 2)
    portfolio["total_equity"] = round(cash + total_market_value, 2)
    portfolio["as_of_date"] = iso_date
    portfolio["pending_orders"] = remaining_pending_orders if intraday else []

    # Attach holding weights
    eq = portfolio["total_equity"]
    for h in holdings:
        h["weight_pct"] = round((h["market_value"] / eq) * 100.0, 2) if eq > 0 else 0.0

    logger.info(
        "Broker sim (%s, intraday=%s): cash=%.0f, equity=%.0f, holdings=%d, events=%d, pending_left=%d",
        iso_date,
        intraday,
        portfolio["cash"],
        portfolio["total_equity"],
        len(holdings),
        len(events),
        len(portfolio["pending_orders"]),
    )
    return events
