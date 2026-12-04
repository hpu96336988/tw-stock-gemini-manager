from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional

FORBIDDEN_INVALIDATION_PATTERNS = [
    r"下一?季財報",
    r"下一?季毛利率",
    r"下一?季\s*EPS",
    r"下季獲利",
    r"全年\s*EPS",
    r"明年財報",
    r"next\s+quarter\s+earnings",
]


def _check_short_term_invalidation(text: str) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) < 4:
        raise ValueError("invalidation_short_term 不可為空，必須寫明短期可驗證之看錯條件。")
    for pattern in FORBIDDEN_INVALIDATION_PATTERNS:
        if re.search(pattern, cleaned, flags=re.IGNORECASE):
            raise ValueError(
                f"違反鐵律 2：invalidation_short_term 不可綁定長期季報條件（命中：{pattern}），"
                "請改用關鍵價位支撐、量能萎縮、投信法人連賣或近期月營收。"
            )
    return cleaned


try:
    from pydantic import BaseModel, Field, field_validator, model_validator

    PYDANTIC_AVAILABLE = True

    class OrderInstruction(BaseModel):
        action: Literal["BUY", "SELL", "UPDATE_STOP"]
        ticker: str = Field(..., min_length=4, max_length=8)
        name: str = Field(..., min_length=1, max_length=40)
        allocation_pct: Optional[float] = Field(default=0.0, ge=0.0, le=100.0)
        trigger_price_max: Optional[float] = Field(default=None, gt=0)
        target_price: Optional[float] = Field(default=None, gt=0)
        stop_loss: Optional[float] = Field(default=None, gt=0)
        catalyst_2_4w: str = Field(..., min_length=5)
        invalidation_short_term: str = Field(..., min_length=4)

        @field_validator("ticker")
        @classmethod
        def normalize_ticker(cls, v: str) -> str:
            t = v.strip().upper().replace(".TW", "").replace(".TWO", "")
            if not re.match(r"^[0-9A-Z]{4,6}$", t):
                raise ValueError(f"無效的台股代碼格式: {v}")
            return t

        @field_validator("invalidation_short_term")
        @classmethod
        def validate_invalidation(cls, v: str) -> str:
            return _check_short_term_invalidation(v)

        @model_validator(mode="after")
        def validate_order_consistency(self) -> "OrderInstruction":
            if self.action == "BUY":
                if self.allocation_pct is None or self.allocation_pct <= 0:
                    raise ValueError("BUY 委託必須提供大於 0 的 allocation_pct。")
                if self.trigger_price_max is None or self.target_price is None or self.stop_loss is None:
                    raise ValueError("BUY 委託必須同時提供 trigger_price_max、target_price 與 stop_loss。")
                if not (self.stop_loss < self.trigger_price_max < self.target_price):
                    raise ValueError(
                        f"BUY 價位邏輯錯誤：必須滿足 stop_loss ({self.stop_loss}) < "
                        f"trigger_price_max ({self.trigger_price_max}) < target_price ({self.target_price})。"
                    )
                if len(self.catalyst_2_4w.strip()) < 10:
                    raise ValueError("BUY 委託的 catalyst_2_4w 過短，必須明確描述 2~4 週內具體催化劑。")
            elif self.action == "UPDATE_STOP":
                if self.stop_loss is None:
                    raise ValueError("UPDATE_STOP 委託必須提供新的 stop_loss。")
            return self

    class DailyDecision(BaseModel):
        market_view: str = Field(..., min_length=5)
        orders: List[OrderInstruction] = Field(default_factory=list)

        def to_dict(self) -> Dict[str, Any]:
            return self.model_dump()

    class PerformanceReview(BaseModel):
        selection_quality_diagnosis: str = Field(..., min_length=5)
        execution_diagnosis: str = Field(..., min_length=5)
        key_lessons: List[str] = Field(default_factory=list)

    class SectorTheme(BaseModel):
        theme: str = Field(..., min_length=2)
        catalyst_window: str = Field(..., min_length=4)
        key_tickers: List[str] = Field(default_factory=list)
        risk_factors: str = Field(..., min_length=4)

    class WeeklyReport(BaseModel):
        week_ending: str = Field(..., min_length=8)
        headline: str = Field(..., min_length=5)
        market_regime: Literal["BULLISH", "NEUTRAL", "DEFENSIVE"]
        performance_review: PerformanceReview
        sector_themes: List[SectorTheme] = Field(default_factory=list)
        next_week_action_plan: str = Field(..., min_length=5)

        def to_dict(self) -> Dict[str, Any]:
            return self.model_dump()

    class HoldingCheck(BaseModel):
        ticker: str = Field(..., min_length=4, max_length=8)
        name: str = Field(..., min_length=1, max_length=40)
        role: Literal["HOLDING", "PENDING_BUY"] = "HOLDING"
        status: Literal["OK", "WATCH", "ALERT"] = "OK"
        note: str = Field(..., min_length=4)
        action_recommendation: Literal["NONE", "TIGHTEN_STOP", "CANCEL_BUY", "SELL"] = "NONE"

        @field_validator("ticker")
        @classmethod
        def normalize_ticker(cls, v: str) -> str:
            t = v.strip().upper().replace(".TW", "").replace(".TWO", "")
            if not re.match(r"^[0-9A-Z]{4,6}$", t):
                raise ValueError(f"無效的台股代碼格式: {v}")
            return t

    class SessionOrderAdjustment(BaseModel):
        action: Literal["CANCEL_BUY", "UPDATE_STOP", "SELL"]
        ticker: str = Field(..., min_length=4, max_length=8)
        name: str = Field(..., min_length=1, max_length=40)
        stop_loss: Optional[float] = Field(default=None, gt=0)
        target_price: Optional[float] = Field(default=None, gt=0)
        reason: str = Field(..., min_length=4)

        @field_validator("ticker")
        @classmethod
        def normalize_ticker(cls, v: str) -> str:
            t = v.strip().upper().replace(".TW", "").replace(".TWO", "")
            if not re.match(r"^[0-9A-Z]{4,6}$", t):
                raise ValueError(f"無效的台股代碼格式: {v}")
            return t

        @model_validator(mode="after")
        def validate_adjustment(self) -> "SessionOrderAdjustment":
            if self.action == "UPDATE_STOP" and self.stop_loss is None:
                raise ValueError("UPDATE_STOP 調整必須提供新的 stop_loss。")
            return self

    class SessionResearchReport(BaseModel):
        date: str = Field(..., min_length=8)
        session: Literal["PREMARKET", "MIDDAY"]
        headline: str = Field(..., min_length=5)
        summary: str = Field(..., min_length=5)
        risk_alert_level: Literal["LOW", "MEDIUM", "HIGH"] = "LOW"
        holding_checks: List[HoldingCheck] = Field(default_factory=list)
        order_adjustments: List[SessionOrderAdjustment] = Field(default_factory=list)
        handoff_to_postmarket: str = Field(..., min_length=4)

        def to_dict(self) -> Dict[str, Any]:
            return self.model_dump()

except ImportError:
    # Lightweight strict fallback when pydantic is not yet installed in the environment.
    # Installing requirements.txt enables full Pydantic v2 validation automatically.
    PYDANTIC_AVAILABLE = False

    class ValidationError(ValueError):
        pass

    class OrderInstruction:  # type: ignore[no-redef]
        def __init__(
            self,
            *,
            action: str,
            ticker: str,
            name: str,
            allocation_pct: Optional[float] = 0.0,
            trigger_price_max: Optional[float] = None,
            target_price: Optional[float] = None,
            stop_loss: Optional[float] = None,
            catalyst_2_4w: str = "",
            invalidation_short_term: str = "",
        ) -> None:
            if action not in ("BUY", "SELL", "UPDATE_STOP"):
                raise ValidationError(f"不支援的 action: {action}")
            norm_ticker = str(ticker).strip().upper().replace(".TW", "").replace(".TWO", "")
            if not re.match(r"^[0-9A-Z]{4,6}$", norm_ticker):
                raise ValidationError(f"無效的台股代碼格式: {ticker}")
            name_str = str(name).strip()
            if not name_str:
                raise ValidationError("name 不可為空")

            alloc = 0.0 if allocation_pct is None else float(allocation_pct)
            if alloc < 0 or alloc > 100:
                raise ValidationError("allocation_pct 必須介於 0 與 100 之間")

            trig = None if trigger_price_max is None else float(trigger_price_max)
            tgt = None if target_price is None else float(target_price)
            stp = None if stop_loss is None else float(stop_loss)
            for label, val in (("trigger_price_max", trig), ("target_price", tgt), ("stop_loss", stp)):
                if val is not None and val <= 0:
                    raise ValidationError(f"{label} 必須大於 0")

            cat = str(catalyst_2_4w or "").strip()
            if len(cat) < 5:
                raise ValidationError("catalyst_2_4w 不可為空")
            inv = _check_short_term_invalidation(str(invalidation_short_term or ""))

            if action == "BUY":
                if alloc <= 0:
                    raise ValidationError("BUY 委託必須提供大於 0 的 allocation_pct。")
                if trig is None or tgt is None or stp is None:
                    raise ValidationError("BUY 委託必須同時提供 trigger_price_max、target_price 與 stop_loss。")
                if not (stp < trig < tgt):
                    raise ValidationError(
                        f"BUY 價位邏輯錯誤：必須滿足 stop_loss ({stp}) < "
                        f"trigger_price_max ({trig}) < target_price ({tgt})。"
                    )
                if len(cat) < 10:
                    raise ValidationError("BUY 委託的 catalyst_2_4w 過短，必須明確描述 2~4 週內具體催化劑。")
            elif action == "UPDATE_STOP":
                if stp is None:
                    raise ValidationError("UPDATE_STOP 委託必須提供新的 stop_loss。")

            self.action = action
            self.ticker = norm_ticker
            self.name = name_str
            self.allocation_pct = alloc
            self.trigger_price_max = trig
            self.target_price = tgt
            self.stop_loss = stp
            self.catalyst_2_4w = cat
            self.invalidation_short_term = inv

        def model_dump(self) -> Dict[str, Any]:
            return {
                "action": self.action,
                "ticker": self.ticker,
                "name": self.name,
                "allocation_pct": self.allocation_pct,
                "trigger_price_max": self.trigger_price_max,
                "target_price": self.target_price,
                "stop_loss": self.stop_loss,
                "catalyst_2_4w": self.catalyst_2_4w,
                "invalidation_short_term": self.invalidation_short_term,
            }

    class DailyDecision:  # type: ignore[no-redef]
        def __init__(self, *, market_view: str, orders: Optional[List[Any]] = None) -> None:
            mv = str(market_view or "").strip()
            if len(mv) < 5:
                raise ValidationError("market_view 過短或為空")
            parsed_orders: List[OrderInstruction] = []
            for item in orders or []:
                if isinstance(item, OrderInstruction):
                    parsed_orders.append(item)
                elif isinstance(item, dict):
                    parsed_orders.append(OrderInstruction(**item))
                else:
                    raise ValidationError("orders 元素必須為物件")
            self.market_view = mv
            self.orders = parsed_orders

        @classmethod
        def model_validate(cls, data: Dict[str, Any]) -> "DailyDecision":
            if not isinstance(data, dict):
                raise ValidationError("根節點必須為 JSON Object")
            return cls(market_view=data.get("market_view", ""), orders=data.get("orders", []))

        def model_dump(self) -> Dict[str, Any]:
            return {
                "market_view": self.market_view,
                "orders": [o.model_dump() for o in self.orders],
            }

        def to_dict(self) -> Dict[str, Any]:
            return self.model_dump()

    class WeeklyReport:  # type: ignore[no-redef]
        def __init__(self, data: Dict[str, Any]) -> None:
            if not isinstance(data, dict):
                raise ValidationError("週報根節點必須為 JSON Object")
            regime = data.get("market_regime")
            if regime not in ("BULLISH", "NEUTRAL", "DEFENSIVE"):
                raise ValidationError(f"無效的 market_regime: {regime}")
            for field in ("week_ending", "headline", "next_week_action_plan"):
                if len(str(data.get(field, "")).strip()) < 5:
                    raise ValidationError(f"缺少或過短欄位: {field}")
            pr = data.get("performance_review")
            if not isinstance(pr, dict) or len(str(pr.get("selection_quality_diagnosis", ""))) < 5:
                raise ValidationError("performance_review 格式錯誤")
            self._data = data

        @classmethod
        def model_validate(cls, data: Dict[str, Any]) -> "WeeklyReport":
            return cls(data)

        def to_dict(self) -> Dict[str, Any]:
            return self._data

    class SessionResearchReport:  # type: ignore[no-redef]
        def __init__(self, data: Dict[str, Any]) -> None:
            if not isinstance(data, dict):
                raise ValidationError("盤前/午盤研究根節點必須為 JSON Object")
            session = data.get("session")
            if session not in ("PREMARKET", "MIDDAY"):
                raise ValidationError(f"無效的 session: {session}")
            if data.get("risk_alert_level", "LOW") not in ("LOW", "MEDIUM", "HIGH"):
                raise ValidationError(f"無效的 risk_alert_level: {data.get('risk_alert_level')}")
            for field in ("date", "headline", "summary", "handoff_to_postmarket"):
                if len(str(data.get(field, "")).strip()) < 4:
                    raise ValidationError(f"缺少或過短欄位: {field}")
            for adj in data.get("order_adjustments") or []:
                act = adj.get("action")
                if act not in ("CANCEL_BUY", "UPDATE_STOP", "SELL"):
                    raise ValidationError(f"盤前/午盤僅允許防禦性調整，不支援 action: {act}")
                if act == "UPDATE_STOP" and not adj.get("stop_loss"):
                    raise ValidationError("UPDATE_STOP 調整必須提供新的 stop_loss。")
            self._data = data

        @classmethod
        def model_validate(cls, data: Dict[str, Any]) -> "SessionResearchReport":
            return cls(data)

        def to_dict(self) -> Dict[str, Any]:
            return self._data


def validate_daily_decision(payload: Dict[str, Any], max_position_pct: float = 20.0) -> DailyDecision:
    """Validate Gemini daily JSON output against schema and portfolio risk bounds."""
    decision = DailyDecision.model_validate(payload)
    for order in decision.orders:
        if order.action == "BUY" and (order.allocation_pct or 0.0) > max_position_pct:
            raise ValueError(
                f"標的 {order.ticker} allocation_pct ({order.allocation_pct}%) "
                f"超過單檔上限 ({max_position_pct}%)。"
            )
    return decision


def validate_weekly_report(payload: Dict[str, Any]) -> WeeklyReport:
    return WeeklyReport.model_validate(payload)


def validate_session_research(
    payload: Dict[str, Any],
    expected_session: Optional[str] = None,
) -> SessionResearchReport:
    report = SessionResearchReport.model_validate(payload)
    if expected_session and report.to_dict().get("session") != expected_session:
        raise ValueError(f"預期 session={expected_session}，實際回傳 {report.to_dict().get('session')}")
    return report
