from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import requests

from config import AppConfig
from scripts.fetch_market import DEFAULT_0050_TICKERS

logger = logging.getLogger(__name__)

# Official TWSE/TPEx MIS real-time quote endpoint + Yahoo Finance fallback
TWSE_MIS_URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"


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

            payload = None
            for attempt in range(2):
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
                    break
                except Exception as exc:
                    logger.warning("MIS intraday quote request failed (attempt %d/2): %s", attempt + 1, exc)
                    if attempt == 0:
                        time.sleep(1.0)
            if payload is None:
                continue

            for row in payload.get("msgArray", []):
                ticker = str(row.get("c", "")).strip()
                if not ticker:
                    continue

                best_bid = _parse_first_book_price(row.get("b"))
                best_ask = _parse_first_book_price(row.get("a"))
                limit_up = _parse_float(row.get("u"))
                limit_down = _parse_float(row.get("w"))

                # Last traded price 'z', fallback to best bid/ask or open/prev close
                last_p = _parse_float(row.get("z"))
                if last_p is None:
                    last_p = (
                        best_bid
                        or best_ask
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

                is_limit_down_locked = bool(
                    limit_down is not None and last_p <= limit_down + 1e-6 and best_bid is None
                )
                is_limit_up_locked = bool(
                    limit_up is not None and last_p >= limit_up - 1e-6 and best_ask is None
                )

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
                    "is_limit_down_locked": is_limit_down_locked,
                    "is_limit_up_locked": is_limit_up_locked,
                    "quote_time": str(row.get("t", "")).strip(),
                    "source": "MIS",
                }

        # Automatic fallback to Yahoo Finance chart API for any missing tickers (e.g., MIS overload)
        missing = [(t, m) for t, m in ticker_markets if str(t).strip() and str(t).strip() not in result]
        if missing:
            logger.info("Falling back to Yahoo Finance for %d missing intraday ticker(s)...", len(missing))
            for ticker, market in missing:
                q = self._fetch_yahoo_quote(str(ticker).strip(), market)
                if q:
                    result[q["ticker"]] = q

        logger.info("Fetched intraday quotes for %d/%d requested tickers.", len(result), len(ticker_markets))
        return result

    def _fetch_yahoo_quote(self, ticker: str, market: Optional[str]) -> Optional[Dict[str, Any]]:
        suffixes = [".TW"] if market == "TWSE" else ([".TWO"] if market == "TPEx" else [".TW", ".TWO"])
        for suffix in suffixes:
            symbol = f"{ticker}{suffix}"
            try:
                resp = requests.get(
                    YAHOO_CHART_URL.format(symbol=symbol),
                    headers={"User-Agent": self.config.user_agent},
                    timeout=10,
                )
                if resp.status_code != 200:
                    continue
                data = resp.json()
                results = data.get("chart", {}).get("result") or []
                if not results:
                    continue
                meta = results[0].get("meta", {})
                last_p = _parse_float(meta.get("regularMarketPrice"))
                if last_p is None:
                    continue
                prev_close = _parse_float(meta.get("chartPreviousClose")) or _parse_float(meta.get("previousClose")) or last_p
                open_p = _parse_float(meta.get("regularMarketOpen")) or last_p
                high_p = _parse_float(meta.get("regularMarketDayHigh")) or max(open_p, last_p)
                low_p = _parse_float(meta.get("regularMarketDayLow")) or min(open_p, last_p)
                volume = int(meta.get("regularMarketVolume") or 0)
                pct_change = round((last_p - prev_close) / prev_close * 100.0, 2) if prev_close > 0 else 0.0
                mkt = "TPEx" if suffix == ".TWO" else "TWSE"
                return {
                    "ticker": ticker,
                    "name": str(meta.get("shortName") or ticker),
                    "market": mkt,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": last_p,
                    "prev_close": prev_close,
                    "volume": volume,
                    "pct_change": pct_change,
                    "is_0050": ticker in DEFAULT_0050_TICKERS,
                    "is_limit_down_locked": bool(open_p == high_p == low_p == last_p and pct_change <= -9.5),
                    "is_limit_up_locked": bool(open_p == high_p == low_p == last_p and pct_change >= 9.5),
                    "quote_time": datetime.now().strftime("%H:%M:%S"),
                    "source": "YAHOO_FALLBACK",
                }
            except Exception as exc:
                logger.warning("Yahoo Finance fallback failed for %s: %s", symbol, exc)
        return None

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
