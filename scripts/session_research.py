from __future__ import annotations

import logging
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

MAX_STORED_NOTES = 60


def apply_defensive_adjustments(
    *,
    portfolio: Dict[str, Any],
    adjustments: List[Dict[str, Any]],
    iso_date: str,
    session: str,
) -> List[Dict[str, Any]]:
    """
    Apply defensive-only order_adjustments from PREMARKET or MIDDAY research to portfolio['pending_orders'].
    - CANCEL_BUY: removes matching BUY order from pending_orders.
    - UPDATE_STOP: updates stop_loss (and optional target_price) on an existing holding by queueing
      an UPDATE_STOP order (deduplicating any prior UPDATE_STOP for the same ticker).
    - SELL: queues a SELL order for an existing holding (deduplicating prior SELL for the same ticker).
    Returns list of actually applied adjustment summaries.
    """
    applied: List[Dict[str, Any]] = []
    if not adjustments:
        return applied

    holdings_by_ticker = {h["ticker"]: h for h in portfolio.get("holdings", [])}
    pending = list(portfolio.get("pending_orders", []))

    for adj in adjustments:
        action = str(adj.get("action", "")).upper()
        ticker = str(adj.get("ticker", "")).strip().upper()
        name = str(adj.get("name", ticker))
        reason = str(adj.get("reason", "")).strip()

        if action == "CANCEL_BUY":
            before_len = len(pending)
            pending = [
                o for o in pending if not (o.get("ticker") == ticker and str(o.get("action")).upper() == "BUY")
            ]
            if len(pending) < before_len:
                detail = f"已撤銷 {ticker} {name} 待買掛單：{reason}"
                applied.append({"action": action, "ticker": ticker, "name": name, "detail": detail})
                logger.info("[%s] %s", session, detail)

        elif action == "UPDATE_STOP":
            holding = holdings_by_ticker.get(ticker)
            new_stop = adj.get("stop_loss")
            if not holding or new_stop is None:
                logger.warning("[%s] 忽略無效 UPDATE_STOP（非持倉或缺少停損價）: %s", session, ticker)
                continue
            new_stop_f = float(new_stop)
            new_target = adj.get("target_price")
            pending = [
                o
                for o in pending
                if not (o.get("ticker") == ticker and str(o.get("action")).upper() == "UPDATE_STOP")
            ]
            pending.append(
                {
                    "action": "UPDATE_STOP",
                    "ticker": ticker,
                    "name": holding.get("name", name),
                    "allocation_pct": 0.0,
                    "trigger_price_max": None,
                    "target_price": float(new_target) if new_target is not None else None,
                    "stop_loss": new_stop_f,
                    "catalyst_2_4w": f"[{session}風控調整] {reason}",
                    "invalidation_short_term": f"收盤跌破 {new_stop_f}（由 {session} 巡檢調整）",
                    "created_date": iso_date,
                }
            )
            detail = f"已排入 {ticker} {name} 停損調整至 {new_stop_f}：{reason}"
            applied.append({"action": action, "ticker": ticker, "name": name, "detail": detail})
            logger.info("[%s] %s", session, detail)

        elif action == "SELL":
            holding = holdings_by_ticker.get(ticker)
            if not holding:
                logger.warning("[%s] 忽略無效 SELL（非現有持倉）: %s", session, ticker)
                continue
            pending = [
                o for o in pending if not (o.get("ticker") == ticker and str(o.get("action")).upper() == "SELL")
            ]
            pending.append(
                {
                    "action": "SELL",
                    "ticker": ticker,
                    "name": holding.get("name", name),
                    "allocation_pct": 0.0,
                    "trigger_price_max": None,
                    "target_price": None,
                    "stop_loss": None,
                    "catalyst_2_4w": f"[{session}緊急出場] {reason}",
                    "invalidation_short_term": reason,
                    "created_date": iso_date,
                }
            )
            detail = f"已排入 {ticker} {name} 賣出單：{reason}"
            applied.append({"action": action, "ticker": ticker, "name": name, "detail": detail})
            logger.info("[%s] %s", session, detail)

    portfolio["pending_orders"] = pending
    return applied


def upsert_research_note(
    *,
    notes_doc: Dict[str, Any],
    note_entry: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Insert or replace the note for the same (date, session), keeping notes sorted newest-first
    and capped at MAX_STORED_NOTES.
    """
    existing = list(notes_doc.get("notes", []))
    target_date = note_entry.get("date")
    target_session = note_entry.get("session")

    filtered = [
        n
        for n in existing
        if not (n.get("date") == target_date and n.get("session") == target_session)
    ]
    filtered.insert(0, note_entry)
    filtered.sort(key=lambda n: (n.get("date", ""), n.get("timestamp", "")), reverse=True)
    notes_doc["notes"] = filtered[:MAX_STORED_NOTES]
    return notes_doc


def get_notes_for_date(notes_doc: Dict[str, Any], iso_date: str) -> List[Dict[str, Any]]:
    """Return PREMARKET / MIDDAY research notes matching iso_date in chronological order."""
    session_rank = {"PREMARKET": 0, "MIDDAY": 1}
    matched = [n for n in notes_doc.get("notes", []) if n.get("date") == iso_date]
    matched.sort(key=lambda n: session_rank.get(str(n.get("session", "")).upper(), 9))
    return matched
