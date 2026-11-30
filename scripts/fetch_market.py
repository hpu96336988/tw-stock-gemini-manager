from __future__ import annotations

import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from config import AppConfig

logger = logging.getLogger(__name__)

# Official TWSE / TPEx endpoints
TWSE_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
TWSE_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86"
TWSE_MI_MARGN_URL = "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
TWSE_COMPANY_INFO_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"

TPEX_QUOTES_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/otc"
TPEX_INSTI_URL = "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade"
TPEX_MARGIN_URL = "https://www.tpex.org.tw/www/zh-tw/margin/balance"
TPEX_COMPANY_INFO_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
TPEX_OPENAPI_QUOTES_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"
TPEX_OPENAPI_INDEX_URL = "https://www.tpex.org.tw/openapi/v1/tpex_index"
TPEX_OPENAPI_INSTI_URL = "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading"

FINMIND_API_URL = "https://api.finmindtrade.com/api/v4/data"

# TWSE / TPEx industry code mapping (official MOPS codes)
INDUSTRY_CODE_MAP = {
    "01": "水泥工業",
    "02": "食品工業",
    "03": "塑膠工業",
    "04": "紡織纖維",
    "05": "電機機械",
    "06": "電器電纜",
    "08": "玻璃陶瓷",
    "09": "造紙工業",
    "10": "鋼鐵工業",
    "11": "橡膠工業",
    "12": "汽車工業",
    "14": "建材營造業",
    "15": "航運業",
    "16": "觀光餐旅",
    "17": "金融保險業",
    "18": "貿易百貨",
    "20": "其他業",
    "21": "化學工業",
    "22": "生技醫療業",
    "23": "油電燃氣業",
    "24": "半導體業",
    "25": "電腦及週邊設備業",
    "26": "光電業",
    "27": "通信網路業",
    "28": "電子零組件業",
    "29": "電子通路業",
    "30": "資訊服務業",
    "31": "其他電子業",
    "32": "文化創意業",
    "33": "農業科技業",
    "34": "電子商務",
    "35": "綠能環保",
    "36": "數位雲端",
    "37": "運動休閒",
    "38": "居家生活",
}

# Common 0050 core constituents (fallback reference if FinMind/ETF list isn't queried)
DEFAULT_0050_TICKERS = {
    "2330", "2317", "2454", "2308", "2382", "2881", "2882", "2891", "2412", "3711",
    "2303", "2886", "2884", "2885", "1216", "2357", "3231", "2345", "3034", "2892",
    "2880", "2887", "5880", "2890", "3008", "2379", "2327", "6669", "2002", "2301",
    "2395", "3017", "3045", "4904", "2883", "5871", "2603", "2207", "2360", "2383",
    "3661", "2912", "6505", "1301", "1303", "1101", "5876", "2408", "4938", "3037",
}


def _parse_number(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip().replace(",", "").replace("+", "")
    if not text or text in {"--", "---", "N/A", "除息", "除權", "X"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _is_normal_stock_ticker(ticker: str) -> bool:
    """Keep 4-digit Taiwan common stocks and 0050 benchmark ETF; exclude warrants/CBs."""
    t = ticker.strip()
    if t == "0050":
        return True
    return bool(re.match(r"^[1-9][0-9]{3}$", t))


class MarketDataFetcher:
    """Fetches daily Taiwan stock market data from official TWSE & TPEx APIs with polite rate limiting."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": config.user_agent,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
            }
        )
        self._last_request_ts = 0.0
        self.config.cache_dir.mkdir(parents=True, exist_ok=True)

    def _polite_get_json(self, url: str, params: Optional[Dict[str, Any]] = None, retries: int = 3) -> Optional[Any]:
        """Enforce mandatory sleep between official API calls and retry transient errors/307."""
        for attempt in range(1, retries + 1):
            elapsed = time.time() - self._last_request_ts
            sleep_needed = self.config.http_sleep_seconds - elapsed
            if sleep_needed > 0 and self._last_request_ts > 0:
                time.sleep(sleep_needed)

            try:
                self._last_request_ts = time.time()
                resp = self.session.get(
                    url,
                    params=params,
                    timeout=self.config.http_timeout_seconds,
                    allow_redirects=True,
                )
                if resp.status_code in (307, 429, 500, 502, 503, 504):
                    wait = self.config.http_sleep_seconds * attempt * 1.5
                    logger.warning("HTTP %s from %s (attempt %d/%d), waiting %.1fs", resp.status_code, url, attempt, retries, wait)
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                logger.warning("Request failed for %s (attempt %d/%d): %s", url, attempt, retries, exc)
                if attempt < retries:
                    time.sleep(self.config.http_sleep_seconds * attempt)
        return None

    # ------------------------------------------------------------------
    # Industry metadata (cached for 7 days)
    # ------------------------------------------------------------------
    def get_industry_map(self) -> Dict[str, Dict[str, str]]:
        cache_path = self.config.cache_dir / "industry_map.json"
        if cache_path.exists():
            age_days = (time.time() - cache_path.stat().st_mtime) / 86400.0
            if age_days < 7:
                try:
                    return json.loads(cache_path.read_text(encoding="utf-8"))
                except Exception:
                    pass

        mapping: Dict[str, Dict[str, str]] = {}

        # TWSE listed companies
        twse_info = self._polite_get_json(TWSE_COMPANY_INFO_URL)
        if isinstance(twse_info, list):
            for row in twse_info:
                code = str(row.get("公司代號", "")).strip()
                ind_code = str(row.get("產業別", "")).strip().zfill(2)
                if code:
                    mapping[code] = {
                        "name": str(row.get("公司簡稱", "")).strip(),
                        "industry_code": ind_code,
                        "industry_name": INDUSTRY_CODE_MAP.get(ind_code, f"其他({ind_code})"),
                        "market": "TWSE",
                    }

        # TPEx OTC companies
        tpex_info = self._polite_get_json(TPEX_COMPANY_INFO_URL)
        if isinstance(tpex_info, list):
            for row in tpex_info:
                code = str(row.get("SecuritiesCompanyCode", row.get("公司代號", ""))).strip()
                ind_code = str(row.get("IndustryCode", row.get("產業別", ""))).strip().zfill(2)
                if code:
                    mapping[code] = {
                        "name": str(row.get("CompanyName", row.get("公司簡稱", ""))).strip(),
                        "industry_code": ind_code,
                        "industry_name": INDUSTRY_CODE_MAP.get(ind_code, f"其他({ind_code})"),
                        "market": "TPEx",
                    }

        if mapping:
            cache_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
        return mapping

    # ------------------------------------------------------------------
    # TWSE Daily Data (MI_INDEX, T86, MI_MARGN)
    # ------------------------------------------------------------------
    def _fetch_twse_quotes(self, target_date: date) -> Tuple[Dict[str, Dict[str, Any]], Optional[float]]:
        date_str = target_date.strftime("%Y%m%d")
        payload = self._polite_get_json(
            TWSE_MI_INDEX_URL,
            params={"date": date_str, "type": "ALLBUT0999", "response": "json"},
        )
        if not isinstance(payload, dict) or payload.get("stat") != "OK":
            return {}, None

        stocks: Dict[str, Dict[str, Any]] = {}
        taiex_close: Optional[float] = None

        tables = payload.get("tables", [])
        for table in tables:
            title = str(table.get("title", ""))
            fields = table.get("fields", [])
            rows = table.get("data", [])

            if "大盤統計資訊" in title or ("指數" in title and "收盤指數" in fields):
                for r in rows:
                    if r and "發行量加權股價指數" in str(r[0]):
                        taiex_close = _parse_number(r[1])
                        break

            if "每日收盤行情" in title and "證券代號" in fields:
                idx = {name: i for i, name in enumerate(fields)}
                for r in rows:
                    ticker = str(r[idx["證券代號"]]).strip()
                    if not _is_normal_stock_ticker(ticker):
                        continue
                    close = _parse_number(r[idx["收盤價"]])
                    if close is None or close <= 0:
                        continue
                    open_p = _parse_number(r[idx["開盤價"]]) or close
                    high_p = _parse_number(r[idx["最高價"]]) or max(open_p, close)
                    low_p = _parse_number(r[idx["最低價"]]) or min(open_p, close)
                    volume = _parse_number(r[idx["成交股數"]]) or 0.0
                    turnover = _parse_number(r[idx["成交金額"]]) or (volume * close)

                    # Change sign column often contains HTML span like "<p style= color:red>+</p>"
                    sign_raw = str(r[idx.get("漲跌(+/-)", -1)]) if "漲跌(+/-)" in idx else ""
                    diff_val = _parse_number(r[idx.get("漲跌價差", -1)]) if "漲跌價差" in idx else 0.0
                    diff_val = diff_val or 0.0
                    if "-" in sign_raw:
                        diff_val = -abs(diff_val)
                    prev_close = close - diff_val
                    pct_change = (diff_val / prev_close * 100.0) if prev_close > 0 else 0.0

                    stocks[ticker] = {
                        "ticker": ticker,
                        "name": str(r[idx["證券名稱"]]).strip(),
                        "market": "TWSE",
                        "open": open_p,
                        "high": high_p,
                        "low": low_p,
                        "close": close,
                        "volume": int(volume),
                        "turnover": float(turnover),
                        "pct_change": round(pct_change, 2),
                        "foreign_net": 0,
                        "trust_net": 0,
                        "dealer_net": 0,
                        "inst_total_net": 0,
                        "margin_balance": None,
                        "short_balance": None,
                    }

        return stocks, taiex_close

    def _fetch_twse_institutional(self, target_date: date) -> Dict[str, Dict[str, int]]:
        date_str = target_date.strftime("%Y%m%d")
        payload = self._polite_get_json(
            TWSE_T86_URL,
            params={"date": date_str, "selectType": "ALLBUT0999", "response": "json"},
        )
        if not isinstance(payload, dict) or payload.get("stat") != "OK":
            return {}

        fields = payload.get("fields", [])
        rows = payload.get("data", [])
        if not fields or not rows:
            return {}

        def _find_col(keywords: List[str]) -> Optional[int]:
            for i, f in enumerate(fields):
                if all(k in str(f) for k in keywords):
                    return i
            return None

        col_ticker = _find_col(["證券代號"])
        col_foreign = _find_col(["外陸資買賣超股數"])
        col_trust = _find_col(["投信買賣超股數"])
        col_dealer = _find_col(["自營商買賣超股數"])
        col_total = _find_col(["三大法人買賣超股數"])

        result: Dict[str, Dict[str, int]] = {}
        if col_ticker is None:
            return result

        for r in rows:
            ticker = str(r[col_ticker]).strip()
            if not _is_normal_stock_ticker(ticker):
                continue
            foreign_net = int(_parse_number(r[col_foreign]) or 0) if col_foreign is not None else 0
            trust_net = int(_parse_number(r[col_trust]) or 0) if col_trust is not None else 0
            dealer_net = int(_parse_number(r[col_dealer]) or 0) if col_dealer is not None else 0
            total_net = (
                int(_parse_number(r[col_total]) or 0)
                if col_total is not None
                else foreign_net + trust_net + dealer_net
            )
            result[ticker] = {
                "foreign_net": foreign_net,
                "trust_net": trust_net,
                "dealer_net": dealer_net,
                "inst_total_net": total_net,
            }
        return result

    def _fetch_twse_margin(self, target_date: date) -> Dict[str, Dict[str, int]]:
        date_str = target_date.strftime("%Y%m%d")
        payload = self._polite_get_json(
            TWSE_MI_MARGN_URL,
            params={"date": date_str, "selectType": "ALL", "response": "json"},
        )
        if not isinstance(payload, dict) or payload.get("stat") != "OK":
            return {}

        result: Dict[str, Dict[str, int]] = {}
        for table in payload.get("tables", []):
            fields = table.get("fields", [])
            rows = table.get("data", [])
            if "股票代號" not in fields and "代號" not in fields:
                continue
            # Typically: [code, name, margin_buy, margin_sell, margin_cash, prev_margin, today_margin, ...]
            for r in rows:
                if len(r) < 13:
                    continue
                ticker = str(r[0]).strip()
                if not _is_normal_stock_ticker(ticker):
                    continue
                margin_bal = int(_parse_number(r[6]) or 0)
                short_bal = int(_parse_number(r[12]) or 0)
                result[ticker] = {
                    "margin_balance": margin_bal,
                    "short_balance": short_bal,
                }
        return result

    # ------------------------------------------------------------------
    # TPEx (OTC) Daily Data
    # ------------------------------------------------------------------
    def _fetch_tpex_quotes(self, target_date: date) -> Tuple[Dict[str, Dict[str, Any]], Optional[float]]:
        date_str = target_date.strftime("%Y/%m/%d")
        payload = self._polite_get_json(
            TPEX_QUOTES_URL,
            params={"date": date_str, "type": "EW", "response": "json"},
        )
        if not isinstance(payload, dict) or payload.get("stat") not in ("ok", "OK"):
            payload = {}

        stocks: Dict[str, Dict[str, Any]] = {}
        otc_close: Optional[float] = None

        # Check summary / tables for OTC close index & quotes
        tables = payload.get("tables", [])
        for table in tables:
            title = str(table.get("title", ""))
            fields = table.get("fields", [])
            rows = table.get("data", [])
            if "櫃買指數" in title or "收盤指數" in fields:
                for r in rows:
                    if r and ("櫃買指數" in str(r[0]) or "發行量加權" in str(r[0])):
                        val = _parse_number(r[1])
                        if val:
                            otc_close = val
                            break

            if "代號" in fields and "收盤" in fields:
                idx = {name: i for i, name in enumerate(fields)}
                for r in rows:
                    ticker = str(r[idx["代號"]]).strip()
                    if not _is_normal_stock_ticker(ticker):
                        continue
                    close = _parse_number(r[idx["收盤"]])
                    if close is None or close <= 0:
                        continue
                    open_p = _parse_number(r[idx.get("開盤", -1)]) or close
                    high_p = _parse_number(r[idx.get("最高", -1)]) or max(open_p, close)
                    low_p = _parse_number(r[idx.get("最低", -1)]) or min(open_p, close)
                    vol_col = idx.get("成交股數", idx.get("成交張數", -1))
                    volume = _parse_number(r[vol_col]) if vol_col >= 0 else 0.0
                    volume = volume or 0.0
                    if "成交張數" in fields and "成交股數" not in fields:
                        volume *= 1000.0
                    amt_col = idx.get("成交金額(元)", idx.get("成交金額", -1))
                    turnover = _parse_number(r[amt_col]) if amt_col >= 0 else None
                    if turnover is None:
                        turnover = volume * close
                    diff_val = _parse_number(r[idx.get("漲跌", -1)]) if "漲跌" in idx else 0.0
                    diff_val = diff_val or 0.0
                    prev_close = close - diff_val
                    pct_change = (diff_val / prev_close * 100.0) if prev_close > 0 else 0.0

                    stocks[ticker] = {
                        "ticker": ticker,
                        "name": str(r[idx.get("名稱", 1)]).strip(),
                        "market": "TPEx",
                        "open": open_p,
                        "high": high_p,
                        "low": low_p,
                        "close": close,
                        "volume": int(volume),
                        "turnover": float(turnover),
                        "pct_change": round(pct_change, 2),
                        "foreign_net": 0,
                        "trust_net": 0,
                        "dealer_net": 0,
                        "inst_total_net": 0,
                        "margin_balance": None,
                        "short_balance": None,
                    }

        # Fallback: parse OTC index from payload metadata if present
        if otc_close is None and isinstance(payload, dict):
            for key in ("otcIndex", "index", "closeIndex"):
                if key in payload:
                    otc_close = _parse_number(payload[key])
                    if otc_close:
                        break

        # OpenAPI fallback (matches ROC date e.g. 1151130 for 2026-11-30)
        roc_compact = f"{target_date.year - 1911}{target_date.strftime('%m%d')}"
        roc_slash = f"{target_date.year - 1911}/{target_date.strftime('%m/%d')}"

        if not stocks:
            oa_quotes = self._polite_get_json(TPEX_OPENAPI_QUOTES_URL)
            if isinstance(oa_quotes, list):
                for row in oa_quotes:
                    row_date = str(row.get("Date", "")).strip()
                    if row_date and row_date not in (roc_compact, roc_slash):
                        continue
                    ticker = str(row.get("SecuritiesCompanyCode", "")).strip()
                    if not _is_normal_stock_ticker(ticker):
                        continue
                    close = _parse_number(row.get("Close"))
                    if close is None or close <= 0:
                        continue
                    open_p = _parse_number(row.get("Open")) or close
                    high_p = _parse_number(row.get("High")) or max(open_p, close)
                    low_p = _parse_number(row.get("Low")) or min(open_p, close)
                    volume = _parse_number(row.get("TradingShares")) or 0.0
                    turnover = _parse_number(row.get("TransactionAmount")) or (volume * close)
                    diff_val = _parse_number(row.get("Change")) or 0.0
                    prev_close = close - diff_val
                    pct_change = (diff_val / prev_close * 100.0) if prev_close > 0 else 0.0
                    stocks[ticker] = {
                        "ticker": ticker,
                        "name": str(row.get("CompanyName", "")).strip(),
                        "market": "TPEx",
                        "open": open_p,
                        "high": high_p,
                        "low": low_p,
                        "close": close,
                        "volume": int(volume),
                        "turnover": float(turnover),
                        "pct_change": round(pct_change, 2),
                        "foreign_net": 0,
                        "trust_net": 0,
                        "dealer_net": 0,
                        "inst_total_net": 0,
                        "margin_balance": None,
                        "short_balance": None,
                    }

        if otc_close is None:
            oa_idx = self._polite_get_json(TPEX_OPENAPI_INDEX_URL)
            if isinstance(oa_idx, list):
                for row in reversed(oa_idx):
                    row_date = str(row.get("Date", "")).strip()
                    if row_date in (roc_compact, roc_slash):
                        otc_close = _parse_number(row.get("Close"))
                        if otc_close:
                            break

        return stocks, otc_close

    def _fetch_tpex_institutional(self, target_date: date) -> Dict[str, Dict[str, int]]:
        date_str = target_date.strftime("%Y/%m/%d")
        payload = self._polite_get_json(
            TPEX_INSTI_URL,
            params={"type": "Daily", "sect": "EW", "date": date_str, "response": "json"},
        )
        if not isinstance(payload, dict) or payload.get("stat") not in ("ok", "OK"):
            payload = {}

        result: Dict[str, Dict[str, int]] = {}
        for table in payload.get("tables", []):
            fields = table.get("fields", [])
            rows = table.get("data", [])
            if not fields or not rows or "代號" not in fields:
                continue

            def _find(keys: List[str]) -> Optional[int]:
                for i, f in enumerate(fields):
                    if all(k in str(f) for k in keys):
                        return i
                return None

            col_ticker = _find(["代號"])
            col_foreign = _find(["外資及陸資", "買賣超"]) or _find(["外資", "淨買"])
            col_trust = _find(["投信", "買賣超"]) or _find(["投信", "淨買"])
            col_dealer = _find(["自營商", "買賣超"]) or _find(["自營商", "淨買"])
            col_total = _find(["三大法人", "買賣超"])
            if col_ticker is None:
                continue

            for r in rows:
                ticker = str(r[col_ticker]).strip()
                if not _is_normal_stock_ticker(ticker):
                    continue
                f_net = int(_parse_number(r[col_foreign]) or 0) if col_foreign is not None else 0
                t_net = int(_parse_number(r[col_trust]) or 0) if col_trust is not None else 0
                d_net = int(_parse_number(r[col_dealer]) or 0) if col_dealer is not None else 0
                tot_net = int(_parse_number(r[col_total]) or 0) if col_total is not None else (f_net + t_net + d_net)
                result[ticker] = {
                    "foreign_net": f_net,
                    "trust_net": t_net,
                    "dealer_net": d_net,
                    "inst_total_net": tot_net,
                }

        # OpenAPI fallback for latest trading day OTC 3-institutional investors
        if not result:
            roc_compact = f"{target_date.year - 1911}{target_date.strftime('%m%d')}"
            roc_slash = f"{target_date.year - 1911}/{target_date.strftime('%m/%d')}"
            oa_inst = self._polite_get_json(TPEX_OPENAPI_INSTI_URL)
            if isinstance(oa_inst, list):
                for row in oa_inst:
                    row_date = str(row.get("Date", "")).strip()
                    if row_date and row_date not in (roc_compact, roc_slash):
                        continue
                    ticker = str(row.get("SecuritiesCompanyCode", "")).strip()
                    if not _is_normal_stock_ticker(ticker):
                        continue
                    f_net = int(_parse_number(row.get("ForeignInvestorsIncludeMainlandAreaBuySell")) or 0)
                    t_net = int(_parse_number(row.get("SecuritiesInvestmentTrustCompaniesBuySell")) or 0)
                    d_net = int(_parse_number(row.get("DealersBuySell")) or 0)
                    tot_net = int(_parse_number(row.get("TotalBuySell")) or (f_net + t_net + d_net))
                    result[ticker] = {
                        "foreign_net": f_net,
                        "trust_net": t_net,
                        "dealer_net": d_net,
                        "inst_total_net": tot_net,
                    }

        return result

    def _fetch_tpex_margin(self, target_date: date) -> Dict[str, Dict[str, int]]:
        date_str = target_date.strftime("%Y/%m/%d")
        payload = self._polite_get_json(
            TPEX_MARGIN_URL,
            params={"date": date_str, "response": "json"},
        )
        if not isinstance(payload, dict) or payload.get("stat") not in ("ok", "OK"):
            payload = {}

        result: Dict[str, Dict[str, int]] = {}
        for table in payload.get("tables", []):
            rows = table.get("data", [])
            for r in rows:
                if len(r) < 15:
                    continue
                ticker = str(r[0]).strip()
                if not _is_normal_stock_ticker(ticker):
                    continue
                result[ticker] = {
                    "margin_balance": int(_parse_number(r[6]) or 0),
                    "short_balance": int(_parse_number(r[14]) or 0),
                }
        return result

    # ------------------------------------------------------------------
    # Optional FinMind enrichment (dividend-adjusted 0050 & monthly revenue)
    # ------------------------------------------------------------------
    def fetch_finmind_0050_adjusted_price(self, target_date: date) -> Optional[float]:
        """Use FinMind TaiwanStockPriceAdj when FINMIND_TOKEN is provided."""
        if not self.config.finmind_token:
            return None
        start_str = (target_date - timedelta(days=7)).strftime("%Y-%m-%d")
        end_str = target_date.strftime("%Y-%m-%d")
        payload = self._polite_get_json(
            FINMIND_API_URL,
            params={
                "dataset": "TaiwanStockPriceAdj",
                "data_id": "0050",
                "start_date": start_str,
                "end_date": end_str,
                "token": self.config.finmind_token,
            },
        )
        if not isinstance(payload, dict) or payload.get("status") != 200:
            return None
        rows = payload.get("data", [])
        for row in reversed(rows):
            if row.get("date") == end_str:
                return _parse_number(row.get("close"))
        if rows:
            return _parse_number(rows[-1].get("close"))
        return None

    def fetch_finmind_monthly_revenue(self, ticker: str, lookback_months: int = 4) -> Optional[Dict[str, Any]]:
        """Fetch recent monthly revenue via FinMind (used for biotech revenue check & manager briefing)."""
        if not self.config.finmind_token:
            return None
        start_str = (date.today() - timedelta(days=32 * lookback_months)).strftime("%Y-%m-%d")
        payload = self._polite_get_json(
            FINMIND_API_URL,
            params={
                "dataset": "TaiwanStockMonthRevenue",
                "data_id": ticker,
                "start_date": start_str,
                "token": self.config.finmind_token,
            },
        )
        if not isinstance(payload, dict) or payload.get("status") != 200:
            return None
        rows = payload.get("data", [])
        if not rows:
            return None
        latest = rows[-1]
        revenues = [float(r.get("revenue", 0) or 0) for r in rows]
        return {
            "latest_month": f"{latest.get('revenue_year')}-{str(latest.get('revenue_month')).zfill(2)}",
            "latest_revenue": float(latest.get("revenue", 0) or 0),
            "stable_positive": len(revenues) >= 3 and all(v > 10_000_000 for v in revenues[-3:]),
            "recent_months": revenues[-3:],
        }

    # ------------------------------------------------------------------
    # Unified Daily Snapshot + Local Rolling History Cache
    # ------------------------------------------------------------------
    def fetch_daily_snapshot(self, target_date: date, use_cache: bool = True) -> Optional[Dict[str, Any]]:
        """Fetch full TWSE + TPEx daily market snapshot. Returns None if non-trading day."""
        iso_date = target_date.strftime("%Y-%m-%d")
        cache_file = self.config.cache_dir / f"daily_{target_date.strftime('%Y%m%d')}.json"
        if use_cache and cache_file.exists():
            try:
                return json.loads(cache_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        if target_date.weekday() >= 5:
            return None

        logger.info("Fetching TWSE/TPEx market data for %s ...", iso_date)
        twse_stocks, taiex_close = self._fetch_twse_quotes(target_date)
        if not twse_stocks:
            logger.info("%s has no TWSE trading data (holiday or not yet published).", iso_date)
            return None

        twse_inst = self._fetch_twse_institutional(target_date)
        twse_margin = self._fetch_twse_margin(target_date)
        for t, inst in twse_inst.items():
            if t in twse_stocks:
                twse_stocks[t].update(inst)
        for t, marg in twse_margin.items():
            if t in twse_stocks:
                twse_stocks[t].update(marg)

        tpex_stocks, otc_close = self._fetch_tpex_quotes(target_date)
        if tpex_stocks:
            tpex_inst = self._fetch_tpex_institutional(target_date)
            tpex_margin = self._fetch_tpex_margin(target_date)
            for t, inst in tpex_inst.items():
                if t in tpex_stocks:
                    tpex_stocks[t].update(inst)
            for t, marg in tpex_margin.items():
                if t in tpex_stocks:
                    tpex_stocks[t].update(marg)

        industry_map = self.get_industry_map()
        merged_stocks: Dict[str, Dict[str, Any]] = {}
        merged_stocks.update(twse_stocks)
        merged_stocks.update(tpex_stocks)

        for ticker, rec in merged_stocks.items():
            info = industry_map.get(ticker, {})
            rec["industry_code"] = info.get("industry_code", "")
            rec["industry_name"] = info.get("industry_name", "未分類")
            rec["is_0050"] = ticker in DEFAULT_0050_TICKERS

        etf_0050 = merged_stocks.get("0050")
        etf_0050_close = etf_0050["close"] if etf_0050 else None
        etf_0050_adj = self.fetch_finmind_0050_adjusted_price(target_date)

        # Compute all-market median daily return (exm) across liquid normal stocks
        pct_changes = sorted(
            rec["pct_change"]
            for t, rec in merged_stocks.items()
            if t != "0050" and rec.get("turnover", 0) >= 10_000_000
        )
        exm_daily_pct = 0.0
        if pct_changes:
            mid = len(pct_changes) // 2
            exm_daily_pct = (
                pct_changes[mid]
                if len(pct_changes) % 2 == 1
                else round((pct_changes[mid - 1] + pct_changes[mid]) / 2.0, 4)
            )

        snapshot = {
            "date": iso_date,
            "benchmarks": {
                "taiex_close": taiex_close,
                "otc_close": otc_close,
                "0050_close": etf_0050_close,
                "0050_adj_close": etf_0050_adj,
                "0050_dividend_adjusted": etf_0050_adj is not None,
                "exm_daily_return_pct": exm_daily_pct,
            },
            "stocks": merged_stocks,
        }

        cache_file.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        self.update_rolling_history(snapshot)
        return snapshot

    def load_rolling_history(self) -> Dict[str, List[Dict[str, Any]]]:
        path = self.config.cache_dir / "rolling_history.json"
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def update_rolling_history(self, snapshot: Dict[str, Any], keep_days: int = 35) -> Dict[str, List[Dict[str, Any]]]:
        """Keep a compact rolling 35-trading-day history per ticker for 20MA / turnover / trust flow / MFE."""
        history = self.load_rolling_history()
        iso_date = snapshot["date"]

        for ticker, rec in snapshot.get("stocks", {}).items():
            series = history.setdefault(ticker, [])
            # Replace existing entry for same date to guarantee idempotency
            series = [bar for bar in series if bar.get("date") != iso_date]
            series.append(
                {
                    "date": iso_date,
                    "open": rec["open"],
                    "high": rec["high"],
                    "low": rec["low"],
                    "close": rec["close"],
                    "volume": rec["volume"],
                    "turnover": rec["turnover"],
                    "trust_net": rec.get("trust_net", 0),
                    "foreign_net": rec.get("foreign_net", 0),
                }
            )
            series.sort(key=lambda b: b["date"])
            history[ticker] = series[-keep_days:]

        path = self.config.cache_dir / "rolling_history.json"
        path.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
        return history

    def warmup_history_if_needed(self, end_date: date, min_days: int = 22) -> None:
        """On first-ever run, backfill recent trading days so 20-day MA & turnover filters have data."""
        history = self.load_rolling_history()
        sample_len = max((len(v) for v in history.values()), default=0)
        if sample_len >= min_days:
            return

        logger.info("Rolling history only has %d days (< %d); warming up recent official trading days...", sample_len, min_days)
        collected = sample_len
        cursor = end_date - timedelta(days=1)
        attempts = 0
        while collected < min_days and attempts < 45:
            attempts += 1
            if cursor.weekday() < 5:
                snap = self.fetch_daily_snapshot(cursor, use_cache=True)
                if snap is not None:
                    collected += 1
            cursor -= timedelta(days=1)

    def find_latest_available_trading_date(self, ref_datetime: Optional[datetime] = None) -> Optional[date]:
        """Determine the latest trading day whose official post-market data is published."""
        now = ref_datetime or datetime.now()
        cursor = now.date()
        # Official TWSE/TPEx institutional T86 data is typically settled after ~15:30-16:00 TW time
        if now.weekday() < 5 and (now.hour < 15 or (now.hour == 15 and now.minute < 45)):
            cursor = cursor - timedelta(days=1)

        for _ in range(12):
            if cursor.weekday() < 5:
                snap = self.fetch_daily_snapshot(cursor, use_cache=True)
                if snap is not None:
                    return cursor
            cursor -= timedelta(days=1)
        return None
