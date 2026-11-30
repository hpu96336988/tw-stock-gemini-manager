from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from config import AppConfig

logger = logging.getLogger(__name__)

# Industry codes to exclude by default
CONSTRUCTION_INDUSTRY_CODES = {"14"}
BIOTECH_INDUSTRY_CODES = {"22"}
CYCLICAL_INDUSTRY_CODES = {"03", "10", "15", "26"}  # 塑膠、鋼鐵、航運、光電(面板)

# Additional cyclical / mature hardware keyword hints for Iron Law #3 warnings
CYCLICAL_NAME_HINTS = (
    "南亞科", "華邦電", "旺宏", "群聯", "威剛", "十詮", "創見",  # 記憶體
    "友達", "群創", "彩晶",  # 面板
    "國巨", "華新科", "禾伸堂", "凱美",  # 被動元件
    "長榮", "陽明", "萬海", "慧洋", "裕民", "新興",  # 航運
    "聯電", "世界", "力積電", "日月光", "力成", "京元電",  # 成熟製程/封測
)


def _is_cyclical_stock(ticker_rec: Dict[str, Any]) -> bool:
    ind_code = str(ticker_rec.get("industry_code", "")).zfill(2)
    name = str(ticker_rec.get("name", ""))
    if ind_code in CYCLICAL_INDUSTRY_CODES:
        return True
    return any(hint in name for hint in CYCLICAL_NAME_HINTS)


def _detect_trust_signal(recent_bars: List[Dict[str, Any]]) -> Tuple[bool, str, int]:
    """
    Detect investment trust (投信) chip anomaly over recent trading days:
    1) Flip from net sell to net buy in the last 2-3 days (由賣轉買)
    2) Consecutive net buy >= 2 days (連續買超)
    Returns (triggered, signal_label, consecutive_buy_days).
    """
    if len(recent_bars) < 3:
        return False, "", 0

    trust_flows = [int(b.get("trust_net", 0)) for b in recent_bars]
    today_trust = trust_flows[-1]
    if today_trust <= 0:
        return False, "", 0

    # Count trailing consecutive net-buy days
    consec_buy = 0
    for flow in reversed(trust_flows):
        if flow > 0:
            consec_buy += 1
        else:
            break

    # Check "flip from sell to buy": recent 1-3 days buying, immediately preceded by net selling in prior 3 days
    if 1 <= consec_buy <= 3:
        prior_window = trust_flows[-(consec_buy + 3) : -consec_buy]
        if prior_window and (sum(prior_window) < 0 or any(x < 0 for x in prior_window)):
            return True, f"投信由賣轉買(連買{consec_buy}日)", consec_buy

    if consec_buy >= 2:
        return True, f"投信連買{consec_buy}日", consec_buy

    return False, "", consec_buy


def run_screener(
    snapshot: Dict[str, Any],
    rolling_history: Dict[str, List[Dict[str, Any]]],
    config: AppConfig,
    biotech_revenue_checker: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    max_candidates: int = 25,
) -> Dict[str, Any]:
    """
    Execute hard negative screening + chip anomaly trigger before handing candidates to Gemini.
    """
    stocks = snapshot.get("stocks", {})
    as_of_date = snapshot.get("date")

    excluded_summary = {
        "low_liquidity": 0,
        "excluded_industry": 0,
        "overextended_bias": 0,
        "insufficient_history": 0,
    }
    passed_filter_count = 0
    candidates: List[Dict[str, Any]] = []

    for ticker, rec in stocks.items():
        if ticker == "0050":
            continue

        ind_code = str(rec.get("industry_code", "")).zfill(2)
        ind_name = str(rec.get("industry_name", ""))

        # 1) Hard Negative Screening: Excluded Industries
        if ind_code in CONSTRUCTION_INDUSTRY_CODES or "營建" in ind_name:
            excluded_summary["excluded_industry"] += 1
            continue

        revenue_info: Optional[Dict[str, Any]] = None
        if ind_code in BIOTECH_INDUSTRY_CODES or "生技" in ind_name:
            # Exclude unstable-revenue biotech; only allow if FinMind explicitly confirms stable positive monthly revenue
            if biotech_revenue_checker is not None:
                revenue_info = biotech_revenue_checker(ticker)
            if not revenue_info or not revenue_info.get("stable_positive"):
                excluded_summary["excluded_industry"] += 1
                continue

        # Build historical series up to as_of_date
        hist = [b for b in rolling_history.get(ticker, []) if b.get("date", "") <= str(as_of_date)]
        if len(hist) < 5:
            excluded_summary["insufficient_history"] += 1
            continue

        window_20 = hist[-20:]
        avg_turnover_20d = sum(float(b.get("turnover", 0.0)) for b in window_20) / len(window_20)
        avg_volume_20d = sum(float(b.get("volume", 0.0)) for b in window_20) / len(window_20)
        ma20 = sum(float(b.get("close", 0.0)) for b in window_20) / len(window_20)

        # 2) Hard Negative Screening: Liquidity (20d avg turnover >= 50M NTD)
        if avg_turnover_20d < config.min_avg_turnover_20d:
            excluded_summary["low_liquidity"] += 1
            continue

        close = float(rec["close"])
        if ma20 <= 0:
            excluded_summary["insufficient_history"] += 1
            continue
        bias_20d_pct = (close - ma20) / ma20 * 100.0

        # 3) Hard Negative Screening: Overextended chase filter (bias > 20%)
        if bias_20d_pct > config.max_bias_20d_pct:
            excluded_summary["overextended_bias"] += 1
            continue

        passed_filter_count += 1

        # 4) Early Opportunity Trigger (籌碼異動觸發器)
        # Condition A: Investment trust flip (sell->buy) or consecutive net buy
        trust_triggered, trust_signal, consec_buy_days = _detect_trust_signal(hist[-6:])
        if not trust_triggered:
            continue

        # Condition B: Volume expansion >= 1.5x 20-day average volume
        volume_today = float(rec.get("volume", 0))
        volume_ratio = (volume_today / avg_volume_20d) if avg_volume_20d > 0 else 0.0
        if volume_ratio < config.min_volume_ratio:
            continue

        # Condition C: Price above 20-day MA and not yet surged excessively
        if close < ma20:
            continue

        # Compute ranking score prioritizing fresh breakouts with strong trust conviction
        trust_buy_value_ntd = float(rec.get("trust_net", 0)) * close
        trust_buy_pct_of_turnover = (
            (trust_buy_value_ntd / float(rec["turnover"]) * 100.0) if float(rec.get("turnover", 0)) > 0 else 0.0
        )
        foreign_aligned = int(rec.get("foreign_net", 0)) > 0
        proximity_bonus = max(0.0, 10.0 - abs(bias_20d_pct - 4.0))
        score = (
            min(volume_ratio, 5.0) * 15.0
            + min(trust_buy_pct_of_turnover, 25.0) * 2.0
            + (12.0 if "由賣轉買" in trust_signal else 6.0)
            + (8.0 if foreign_aligned else 0.0)
            + proximity_bonus
        )

        candidates.append(
            {
                "ticker": ticker,
                "name": rec["name"],
                "market": rec.get("market", "TWSE"),
                "industry_name": ind_name,
                "is_0050": bool(rec.get("is_0050", False)),
                "cyclical_warning": _is_cyclical_stock(rec),
                "close": round(close, 2),
                "pct_change": round(float(rec.get("pct_change", 0.0)), 2),
                "ma20": round(ma20, 2),
                "bias_20d_pct": round(bias_20d_pct, 2),
                "volume_ratio_20d": round(volume_ratio, 2),
                "avg_turnover_20d_m": round(avg_turnover_20d / 1_000_000.0, 1),
                "today_turnover_m": round(float(rec.get("turnover", 0.0)) / 1_000_000.0, 1),
                "trust_signal": trust_signal,
                "trust_net_shares": int(rec.get("trust_net", 0)),
                "trust_net_3d_shares": sum(int(b.get("trust_net", 0)) for b in hist[-3:]),
                "foreign_net_shares": int(rec.get("foreign_net", 0)),
                "inst_total_net_shares": int(rec.get("inst_total_net", 0)),
                "margin_balance": rec.get("margin_balance"),
                "short_balance": rec.get("short_balance"),
                "consec_trust_buy_days": consec_buy_days,
                "score": round(score, 2),
            }
        )

    candidates.sort(key=lambda c: c["score"], reverse=True)
    top_candidates = candidates[:max_candidates]

    logger.info(
        "Screener (%s): universe=%d, passed_hard_filters=%d, triggered_candidates=%d (showing top %d)",
        as_of_date,
        len(stocks),
        passed_filter_count,
        len(candidates),
        len(top_candidates),
    )

    return {
        "as_of_date": as_of_date,
        "universe_count": len(stocks),
        "passed_filter_count": passed_filter_count,
        "excluded_summary": excluded_summary,
        "candidates": top_candidates,
    }
