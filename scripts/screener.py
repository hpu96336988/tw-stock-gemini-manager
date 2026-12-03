from __future__ import annotations

import logging
from collections import defaultdict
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


def _detect_inst_note(recent_bars: List[Dict[str, Any]]) -> Tuple[bool, str, int]:
    """
    Neutral institutional positioning label (for reference only, NOT a mandatory gate).
    Checks both investment trust and foreign investor recent flows.
    """
    if len(recent_bars) < 3:
        return False, "無明顯法人訊號", 0

    trust_flows = [int(b.get("trust_net", 0)) for b in recent_bars]
    foreign_flows = [int(b.get("foreign_net", 0)) for b in recent_bars]

    consec_trust = 0
    for flow in reversed(trust_flows):
        if flow > 0:
            consec_trust += 1
        else:
            break

    consec_foreign = 0
    for flow in reversed(foreign_flows):
        if flow > 0:
            consec_foreign += 1
        else:
            break

    notes: List[str] = []
    triggered = False
    if 1 <= consec_trust <= 3:
        prior = trust_flows[-(consec_trust + 3) : -consec_trust]
        if prior and (sum(prior) < 0 or any(x < 0 for x in prior)):
            notes.append(f"投信轉買({consec_trust}日)")
            triggered = True
    if not notes and consec_trust >= 2:
        notes.append(f"投信連買{consec_trust}日")
        triggered = True

    if consec_foreign >= 2:
        notes.append(f"外資連買{consec_foreign}日")
        triggered = True
    elif foreign_flows[-1] > 0 and sum(foreign_flows[-4:-1]) < 0:
        notes.append("外資轉買")
        triggered = True

    return triggered, ("＋".join(notes) if notes else "無明顯法人訊號"), consec_trust


def run_screener(
    snapshot: Dict[str, Any],
    rolling_history: Dict[str, List[Dict[str, Any]]],
    config: AppConfig,
    biotech_revenue_checker: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    max_candidates: int = 35,
) -> Dict[str, Any]:
    """
    Independent, data-driven market scanner (no mandatory investment-trust gate):
    1) Hard safety screening: minimum liquidity, excluded distorted industries, anti-chasing bias.
    2) Objective sector breadth summary (so the AI manager can read market money flow itself).
    3) Multi-signal objective price/volume/relative-strength candidate pool (OR logic):
       - 量價突破: volume >= 1.8x 20d avg, close >= 20MA, near/at 20d high, bias <= 15%
       - 低乖離放量起漲: close >= 20MA, 0% <= bias <= 8%, volume >= 1.5x 20d avg, pct_change > 0
       - 強勢回測月線: 20d return >= +5%, 0% <= bias <= 5%, volume contraction <= 0.85x
       - 法人籌碼異動: foreign or trust shift + volume >= 1.5x + close >= 20MA (optional reference channel)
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

    # Track objective industry breadth across all liquid stocks
    sector_stats: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "above_ma20": 0, "pct_sum": 0.0, "turnover_sum": 0.0, "vol_ratio_sum": 0.0}
    )
    total_liquid_turnover = 0.0

    for ticker, rec in stocks.items():
        if ticker == "0050":
            continue

        ind_code = str(rec.get("industry_code", "")).zfill(2)
        ind_name = str(rec.get("industry_name", "未分類"))

        # 1) Hard Negative Screening: Excluded Industries
        if ind_code in CONSTRUCTION_INDUSTRY_CODES or "營建" in ind_name:
            excluded_summary["excluded_industry"] += 1
            continue

        revenue_info: Optional[Dict[str, Any]] = None
        if ind_code in BIOTECH_INDUSTRY_CODES or "生技" in ind_name:
            if biotech_revenue_checker is not None:
                revenue_info = biotech_revenue_checker(ticker)
            if not revenue_info or not revenue_info.get("stable_positive"):
                excluded_summary["excluded_industry"] += 1
                continue

        hist = [b for b in rolling_history.get(ticker, []) if b.get("date", "") <= str(as_of_date)]
        if len(hist) < 5:
            excluded_summary["insufficient_history"] += 1
            continue

        window_20 = hist[-20:]
        avg_turnover_20d = sum(float(b.get("turnover", 0.0)) for b in window_20) / len(window_20)
        avg_volume_20d = sum(float(b.get("volume", 0.0)) for b in window_20) / len(window_20)
        ma20 = sum(float(b.get("close", 0.0)) for b in window_20) / len(window_20)
        ma5 = sum(float(b.get("close", 0.0)) for b in hist[-5:]) / min(5, len(hist))

        # 2) Hard Negative Screening: Liquidity (default 20M NTD, configurable in .env)
        if avg_turnover_20d < config.min_avg_turnover_20d:
            excluded_summary["low_liquidity"] += 1
            continue

        close = float(rec["close"])
        if ma20 <= 0:
            excluded_summary["insufficient_history"] += 1
            continue
        bias_20d_pct = (close - ma20) / ma20 * 100.0
        volume_today = float(rec.get("volume", 0))
        volume_ratio = (volume_today / avg_volume_20d) if avg_volume_20d > 0 else 0.0
        pct_change = float(rec.get("pct_change", 0.0))
        turnover_today = float(rec.get("turnover", 0.0))

        # Record industry breadth for all liquid non-excluded stocks
        sec = sector_stats[ind_name]
        sec["count"] += 1
        sec["above_ma20"] += 1 if close >= ma20 else 0
        sec["pct_sum"] += pct_change
        sec["turnover_sum"] += turnover_today
        sec["vol_ratio_sum"] += min(volume_ratio, 5.0)
        total_liquid_turnover += turnover_today

        # 3) Hard Negative Screening: Overextended chase filter (bias > max_bias_20d_pct)
        if bias_20d_pct > config.max_bias_20d_pct:
            excluded_summary["overextended_bias"] += 1
            continue

        passed_filter_count += 1

        # Compute objective price/momentum features
        prior_closes = [float(b.get("close", 0.0)) for b in window_20[:-1]] or [close]
        high_20d_prior = max(prior_closes)
        close_5d_ago = float(hist[-6]["close"]) if len(hist) >= 6 else float(hist[0]["close"])
        close_20d_ago = float(window_20[0]["close"])
        return_5d_pct = ((close - close_5d_ago) / close_5d_ago * 100.0) if close_5d_ago > 0 else 0.0
        return_20d_pct = ((close - close_20d_ago) / close_20d_ago * 100.0) if close_20d_ago > 0 else 0.0

        inst_triggered, inst_note, consec_trust_days = _detect_inst_note(hist[-6:])

        # 4) Independent Multi-Signal Opportunity Radar (OR logic — NO mandatory trust gate)
        signals: List[str] = []

        # Signal A: Objective Price-Volume Breakout (pure price + volume, zero institutional dependency)
        if (
            close >= ma20
            and close >= high_20d_prior * 0.99
            and volume_ratio >= max(1.8, config.min_volume_ratio)
            and bias_20d_pct <= min(15.0, config.max_bias_20d_pct)
            and pct_change > 0
        ):
            signals.append("量價突破20日高")

        # Signal B: Early-Stage Low-Bias Volume Expansion (catches fresh moves before crowds)
        if (
            close >= ma20
            and close >= ma5
            and 0.0 <= bias_20d_pct <= 8.0
            and volume_ratio >= config.min_volume_ratio
            and pct_change > 0.5
        ):
            signals.append("低乖離放量起漲")

        # Signal C: Relative-Strength Pullback to 20MA Support (volume-dry dip buy setup)
        if (
            return_20d_pct >= 5.0
            and 0.0 <= bias_20d_pct <= 5.0
            and 0.3 <= volume_ratio <= 0.85
            and close >= ma20
        ):
            signals.append("強勢量縮回測月線")

        # Signal D: Institutional Flow Shift (optional reference channel, includes foreign OR trust)
        if (
            inst_triggered
            and close >= ma20
            and volume_ratio >= config.min_volume_ratio
        ):
            signals.append(f"籌碼:{inst_note}")

        if not signals:
            continue

        # Balanced objective ranking score (rewards clean setups & momentum without forcing trust buys)
        proximity_bonus = max(0.0, 10.0 - abs(bias_20d_pct - 4.0))
        score = (
            len(signals) * 14.0
            + min(volume_ratio, 4.0) * 10.0
            + max(-5.0, min(return_20d_pct, 25.0)) * 0.8
            + proximity_bonus
            + (6.0 if "量價突破20日高" in signals else 0.0)
            + (5.0 if "強勢量縮回測月線" in signals else 0.0)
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
                "pct_change": round(pct_change, 2),
                "ma5": round(ma5, 2),
                "ma20": round(ma20, 2),
                "bias_20d_pct": round(bias_20d_pct, 2),
                "return_5d_pct": round(return_5d_pct, 2),
                "return_20d_pct": round(return_20d_pct, 2),
                "volume_ratio_20d": round(volume_ratio, 2),
                "avg_turnover_20d_m": round(avg_turnover_20d / 1_000_000.0, 1),
                "today_turnover_m": round(turnover_today / 1_000_000.0, 1),
                "signals": signals,
                "signal_summary": " / ".join(signals),
                # Kept for dashboard backward compatibility & neutral reference
                "trust_signal": " / ".join(signals),
                "inst_note": inst_note,
                "trust_net_shares": int(rec.get("trust_net", 0)),
                "trust_net_3d_shares": sum(int(b.get("trust_net", 0)) for b in hist[-3:]),
                "foreign_net_shares": int(rec.get("foreign_net", 0)),
                "inst_total_net_shares": int(rec.get("inst_total_net", 0)),
                "margin_balance": rec.get("margin_balance"),
                "short_balance": rec.get("short_balance"),
                "consec_trust_buy_days": consec_trust_days,
                "score": round(score, 2),
            }
        )

    candidates.sort(key=lambda c: c["score"], reverse=True)
    top_candidates = candidates[:max_candidates]

    # Build objective sector breadth table sorted by avg daily return & turnover share
    sector_breadth: List[Dict[str, Any]] = []
    for ind_name, st in sector_stats.items():
        cnt = st["count"]
        if cnt < 2:
            continue
        sector_breadth.append(
            {
                "industry_name": ind_name,
                "stock_count": cnt,
                "avg_pct_change": round(st["pct_sum"] / cnt, 2),
                "above_ma20_pct": round(st["above_ma20"] / cnt * 100.0, 1),
                "turnover_share_pct": round(
                    (st["turnover_sum"] / total_liquid_turnover * 100.0) if total_liquid_turnover > 0 else 0.0, 2
                ),
                "avg_volume_ratio": round(st["vol_ratio_sum"] / cnt, 2),
            }
        )
    sector_breadth.sort(key=lambda s: (s["avg_pct_change"], s["turnover_share_pct"]), reverse=True)

    logger.info(
        "Screener (%s): universe=%d, passed_hard_filters=%d, independent_candidates=%d (showing top %d), sectors=%d",
        as_of_date,
        len(stocks),
        passed_filter_count,
        len(candidates),
        len(top_candidates),
        len(sector_breadth),
    )

    return {
        "as_of_date": as_of_date,
        "universe_count": len(stocks),
        "passed_filter_count": passed_filter_count,
        "excluded_summary": excluded_summary,
        "sector_breadth": sector_breadth[:15],
        "candidates": top_candidates,
    }
