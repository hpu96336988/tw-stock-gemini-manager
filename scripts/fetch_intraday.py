from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import requests

from config import AppConfig
from scripts.fetch_market import DEFAULT_0050_TICKERS

logger = logging.getLogger(__name__)

# Official TWSE/TPEx MIS real-time quote endpoint
TWSE_MIS_URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"


def _parse_float(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if not text or text in {"-", "--", "N/A"}:
        return None
    try:
        val = float(text)
        return val if val > 0 else None
    except ValueError:
        return None


def _parse_first_book_price(book_str: Any) -> Optional[float]:
    """Parse best bid/ask from MIS underscore-separated depth string like '213.5000_213.0000_...'."""
    if not book_str:
        return None
    for part in str(book_str).split("_"):
        val = _parse_float(part)
        if val is not None:
            return val
    return None


class IntradayQuoteFetcher:
    """Fetches live intraday quotes for targeted tickers via official TWSE/TPEx MIS API."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": config.user_agent,
                "Referer": "https://mis.twse.com.tw/stock/fibest.jsp",
                "Accept": "application/json, text/plain, */*",
            }
        )

    def fetch_quotes(
        self,
        ticker_markets: List[Tuple[str, Optional[str]]],
    ) -> Dict[str, Dict[str, Any]]:
        """
        Query real-time quotes for a list of (ticker, market) pairs.
        market can be 'TWSE', 'TPEx', or None (queries both tse & otc prefixes if unknown).
        Returns {ticker: {open, high, low, close(live price), volume, name, market, is_0050, ...}}.
        """
        if not ticker_markets:
            return {}

        channels: List[str] = []
        seen = set()
        for ticker, market in ticker_markets:
            t = str(ticker).strip()
            if not t:
                continue
            if market == "TWSE":
                cand = [f"tse_{t}.tw"]
            elif market == "TPEx":
                cand = [f"otc_{t}.tw"]
            else:
                cand = [f"tse_{t}.tw", f"otc_{t}.tw"]
            for ch in cand:
                if ch not in seen:
                    seen.add(ch)
                    channels.append(ch)

        if not channels:
            return {}

        # Batch up to 30 channels per request
        result: Dict[str, Dict[str, Any]] = {}
        batch_size = 30
        for start in range(0, len(channels), batch_size):
            batch = channels[start : start + batch_size]
            ex_ch = "|".join(batch)
            if start > 0:
                time.sleep(1.5)

            try:
                resp = self.session.get(
                    TWSE_MIS_URL,
                    params={
                        "ex_ch": ex_ch,
                        "json": "1",
                        "delay": "0",
                        "_": str(int(time.time() * 1000)),
                    },
                    timeout=self.config.http_timeout_seconds,
                )
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                logger.warning("MIS intraday quote request failed: %s", exc)
                continue

            for row in payload.get("msgArray", []):
                ticker = str(row.get("c", "")).strip()
                if not ticker:
                    continue

                # Last traded price 'z', fallback to best bid/ask or open/prev close
                last_p = _parse_float(row.get("z"))
                if last_p is None:
                    last_p = (
                        _parse_first_book_price(row.get("b"))
                        or _parse_first_book_price(row.get("a"))
                        or _parse_float(row.get("o"))
                        or _parse_float(row.get("y"))
                    )
                if last_p is None:
                    continue

                open_p = _parse_float(row.get("o")) or last_p
                high_p = _parse_float(row.get("h")) or max(open_p, last_p)
                low_p = _parse_float(row.get("l")) or min(open_p, last_p)
                prev_close = _parse_float(row.get("y")) or open_p
                vol_lots = _parse_float(row.get("v")) or 0.0
                pct_change = round((last_p - prev_close) / prev_close * 100.0, 2) if prev_close > 0 else 0.0
                ex = str(row.get("ex", "")).lower()
                market = "TPEx" if ex == "otc" else "TWSE"

                result[ticker] = {
                    "ticker": ticker,
                    "name": str(row.get("n", ticker)).strip(),
                    "market": market,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": last_p,  # current live price
                    "prev_close": prev_close,
                    "volume": int(vol_lots * 1000),
                    "pct_change": pct_change,
                    "is_0050": ticker in DEFAULT_0050_TICKERS,
                    "quote_time": str(row.get("t", "")).strip(),
                }

        logger.info("Fetched intraday quotes for %d/%d requested tickers.", len(result), len(ticker_markets))
        return result

    def build_intraday_snapshot(
        self,
        ticker_markets: List[Tuple[str, Optional[str]]],
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        dt = now or datetime.now()
        stocks = self.fetch_quotes(ticker_markets)
        return {
            "date": dt.strftime("%Y-%m-%d"),
            "timestamp": dt.strftime("%Y-%m-%d %H:%M:%S"),
            "is_intraday": True,
            "stocks": stocks,
        }
