from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from config import AppConfig
from scripts.models import (
    validate_daily_decision,
    validate_session_research,
    validate_weekly_report,
)

logger = logging.getLogger(__name__)


def extract_json_object(raw_text: str) -> Dict[str, Any]:
    """
    Robustly extract the primary JSON object from Gemini CLI output.
    Handles markdown code fences, leading/trailing chatter, and CLI JSON wrappers.
    """
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Gemini CLI 回傳空白內容。")

    # Direct parse attempt
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            # Unwrap if Gemini CLI returned {"response": "..."} wrapper
            if (
                "response" in parsed
                and "market_view" not in parsed
                and "week_ending" not in parsed
                and "session" not in parsed
            ):
                inner = parsed["response"]
                if isinstance(inner, str):
                    return extract_json_object(inner)
                if isinstance(inner, dict):
                    return inner
            return parsed
    except json.JSONDecodeError:
        pass

    # Look for ```json ... ``` fenced block
    fenced_matches = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    for block in fenced_matches:
        try:
            parsed = json.loads(block)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    # Fallback: scan balanced braces for the first valid JSON object
    start_idx = text.find("{")
    while start_idx != -1:
        depth = 0
        in_str = False
        escaped = False
        for i in range(start_idx, len(text)):
            ch = text[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        candidate = text[start_idx : i + 1]
                        try:
                            parsed = json.loads(candidate)
                            if isinstance(parsed, dict):
                                return parsed
                        except json.JSONDecodeError:
                            break
        start_idx = text.find("{", start_idx + 1)

    raise ValueError(f"無法從 Gemini 輸出中解析合法 JSON 物件。輸出前 300 字：{text[:300]}")


def _resolve_gemini_executable(cmd_name: str) -> str:
    candidates = [cmd_name]
    if cmd_name in ("agy", "gemini"):
        candidates.extend([f"{cmd_name}.exe", f"{cmd_name}.cmd"])
        # Fallback between agy <-> gemini if only one is installed
        other = "gemini" if cmd_name == "agy" else "agy"
        candidates.extend([other, f"{other}.exe", f"{other}.cmd"])

    for cand in candidates:
        resolved = shutil.which(cand)
        if resolved:
            return resolved

    raise FileNotFoundError(
        f"找不到 Antigravity CLI（{cmd_name}）。請先在 PowerShell 執行 "
        "`irm https://antigravity.google/cli/install.ps1 | iex` 安裝 agy，並以 Google AI Pro 帳號登入。"
    )


def _invoke_gemini_cli_raw(
    *,
    prompt_body: str,
    short_directive: str,
    config: AppConfig,
) -> str:
    exe = _resolve_gemini_executable(config.gemini_cli_cmd)
    cmd: List[str] = [exe]
    if config.gemini_model:
        cmd.extend(["-m", config.gemini_model])
    cmd.extend(["-p", short_directive])

    logger.info("Calling Antigravity/Gemini CLI (%s) in headless mode...", exe)
    proc = subprocess.run(
        cmd,
        cwd=str(config.base_dir),
        input=prompt_body,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=config.gemini_timeout_seconds,
        check=False,
    )
    if proc.returncode != 0:
        err_snippet = (proc.stderr or proc.stdout or "").strip()[:500]
        raise RuntimeError(f"CLI 執行失敗 (exit={proc.returncode}): {err_snippet}")
    return proc.stdout


def render_prompt_template(template_path: Path, replacements: Dict[str, Any]) -> str:
    text = template_path.read_text(encoding="utf-8")
    for key, value in replacements.items():
        text = text.replace(f"{{{{{key}}}}}", str(value))
    return text


def run_daily_decision_via_gemini(
    *,
    context_packet: Dict[str, Any],
    config: AppConfig,
    cli_invoker: Optional[Callable[[str, str], str]] = None,
) -> Dict[str, Any]:
    """
    Invoke Gemini CLI headless mode with manager_daily.md + post-market data packet,
    extract JSON, validate via Pydantic (and ironclad rules), retrying with error feedback on failure.
    """
    system_prompt = render_prompt_template(
        config.prompts_dir / "manager_daily.md",
        {
            "MAX_POSITION_PCT": int(config.max_position_pct),
            "MAX_HOLDINGS": int(config.max_holdings),
            "MAX_0050_PCT": int(config.max_0050_pct),
        },
    )

    base_input = (
        f"{system_prompt}\n\n"
        "============================================================\n"
        "以下為今日盤後官方資料、帳戶現況與籌碼異動候選股（JSON）：\n"
        "============================================================\n"
        f"{json.dumps(context_packet, ensure_ascii=False, indent=2)}\n"
    )

    short_directive = (
        "請依據輸入中的系統鐵律與台股盤後資料進行深度分析（必要時可查證未來2~4週催化劑新聞），"
        "並只輸出嚴格符合 Schema 的單一 JSON 物件，不要輸出任何額外解說。"
    )

    last_error: Optional[Exception] = None
    feedback_section = ""

    for attempt in range(1, max(1, config.gemini_max_retries) + 1):
        full_prompt = base_input + feedback_section
        try:
            if cli_invoker is not None:
                raw_output = cli_invoker(full_prompt, short_directive)
            else:
                raw_output = _invoke_gemini_cli_raw(
                    prompt_body=full_prompt,
                    short_directive=short_directive,
                    config=config,
                )
            parsed_json = extract_json_object(raw_output)
            validated = validate_daily_decision(parsed_json, max_position_pct=config.max_position_pct)
            logger.info(
                "Gemini daily decision validated on attempt %d: %d orders.",
                attempt,
                len(validated.orders),
            )
            return validated.to_dict()
        except Exception as exc:
            last_error = exc
            logger.warning("Gemini daily decision attempt %d/%d failed validation: %s", attempt, config.gemini_max_retries, exc)
            feedback_section = (
                "\n============================================================\n"
                f"【上一次輸出驗證失敗（第 {attempt} 次），請修正後重新輸出合法 JSON】\n"
                f"錯誤原因：{exc}\n"
                "請務必確認：1) 只輸出純 JSON；2) BUY 滿足 stop_loss < trigger_price_max < target_price；"
                "3) allocation_pct 不超過單檔上限；4) invalidation_short_term 不得提及下一季財報。\n"
                "============================================================\n"
            )

    raise RuntimeError(f"Gemini 每日決策重試 {config.gemini_max_retries} 次後仍失敗：{last_error}")


def run_weekly_research_via_gemini(
    *,
    weekly_packet: Dict[str, Any],
    config: AppConfig,
    cli_invoker: Optional[Callable[[str, str], str]] = None,
) -> Dict[str, Any]:
    """Invoke Gemini CLI headless mode for Saturday industry research & performance review."""
    system_prompt = (config.prompts_dir / "research_weekly.md").read_text(encoding="utf-8")
    base_input = (
        f"{system_prompt}\n\n"
        "============================================================\n"
        "以下為本週績效拆帳與籌碼族群摘要資料（JSON）：\n"
        "============================================================\n"
        f"{json.dumps(weekly_packet, ensure_ascii=False, indent=2)}\n"
    )
    short_directive = (
        "請依據輸入中的每週研究規則與本週帳戶績效資料，產出本週檢討與下週產業先機報告，"
        "只輸出嚴格符合 Schema 的單一 JSON 物件。"
    )

    last_error: Optional[Exception] = None
    feedback_section = ""

    for attempt in range(1, max(1, config.gemini_max_retries) + 1):
        full_prompt = base_input + feedback_section
        try:
            if cli_invoker is not None:
                raw_output = cli_invoker(full_prompt, short_directive)
            else:
                raw_output = _invoke_gemini_cli_raw(
                    prompt_body=full_prompt,
                    short_directive=short_directive,
                    config=config,
                )
            parsed_json = extract_json_object(raw_output)
            validated = validate_weekly_report(parsed_json)
            logger.info("Gemini weekly report validated on attempt %d.", attempt)
            return validated.to_dict()
        except Exception as exc:
            last_error = exc
            logger.warning("Gemini weekly report attempt %d/%d failed: %s", attempt, config.gemini_max_retries, exc)
            feedback_section = (
                "\n============================================================\n"
                f"【上一次週報驗證失敗（第 {attempt} 次），請修正後重新輸出合法 JSON】\n"
                f"錯誤原因：{exc}\n"
                "============================================================\n"
            )

    raise RuntimeError(f"Gemini 每週研究重試 {config.gemini_max_retries} 次後仍失敗：{last_error}")


def run_session_research_via_gemini(
    *,
    session: str,
    context_packet: Dict[str, Any],
    config: AppConfig,
    cli_invoker: Optional[Callable[[str, str], str]] = None,
) -> Dict[str, Any]:
    """
    Invoke Gemini CLI headless mode for PREMARKET (08:30) or MIDDAY (12:30) research & risk checks.
    Defensive-only: validates schema and blocks any new BUY orders outside 16:30 post-market pass.
    """
    session_upper = session.strip().upper()
    if session_upper == "PREMARKET":
        prompt_file = config.prompts_dir / "research_premarket.md"
        header = "以下為今日盤前帳戶持股、待掛條件單與前日市場摘要（JSON）："
        short_directive = (
            "請上網查證昨晚美股收盤（那指/費半/NVDA/TSM ADR）與今早台股持股及待掛單相關最新新聞/月營收，"
            "產出盤前早報與防禦性風險把關，只輸出嚴格符合 Schema 的單一 JSON 物件。"
        )
    elif session_upper == "MIDDAY":
        prompt_file = config.prompts_dir / "research_midday.md"
        header = "以下為今日午盤即時報價、帳戶持股現況、待掛條件單與盤前摘要（JSON）："
        short_directive = (
            "請檢視今日午盤各檔持股與待掛單的即時價量異動，對顯著波動個股上網查證盤中新聞與族群動向，"
            "判斷屬於洗盤或利空並產出午盤巡檢報告，只輸出嚴格符合 Schema 的單一 JSON 物件。"
        )
    else:
        raise ValueError(f"不支援的研究時段: {session}")

    system_prompt = prompt_file.read_text(encoding="utf-8")
    base_input = (
        f"{system_prompt}\n\n"
        "============================================================\n"
        f"{header}\n"
        "============================================================\n"
        f"{json.dumps(context_packet, ensure_ascii=False, indent=2)}\n"
    )

    last_error: Optional[Exception] = None
    feedback_section = ""

    for attempt in range(1, max(1, config.gemini_max_retries) + 1):
        full_prompt = base_input + feedback_section
        try:
            if cli_invoker is not None:
                raw_output = cli_invoker(full_prompt, short_directive)
            else:
                raw_output = _invoke_gemini_cli_raw(
                    prompt_body=full_prompt,
                    short_directive=short_directive,
                    config=config,
                )
            parsed_json = extract_json_object(raw_output)
            validated = validate_session_research(parsed_json, expected_session=session_upper)
            logger.info("Gemini %s research validated on attempt %d.", session_upper, attempt)
            return validated.to_dict()
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Gemini %s research attempt %d/%d failed: %s",
                session_upper,
                attempt,
                config.gemini_max_retries,
                exc,
            )
            feedback_section = (
                "\n============================================================\n"
                f"【上一次 {session_upper} 輸出驗證失敗（第 {attempt} 次），請修正後重新輸出合法 JSON】\n"
                f"錯誤原因：{exc}\n"
                "請確認：1) 只輸出純 JSON；2) session 必須為 "
                f"\"{session_upper}\"；3) order_adjustments 僅允許 CANCEL_BUY / UPDATE_STOP / SELL。\n"
                "============================================================\n"
            )

    raise RuntimeError(f"Gemini {session_upper} 研究重試 {config.gemini_max_retries} 次後仍失敗：{last_error}")


def build_mock_daily_decision(
    *,
    watchlist: Dict[str, Any],
    portfolio: Dict[str, Any],
    config: AppConfig,
) -> Dict[str, Any]:
    """Deterministic mock decision for --mock-gemini / offline verification."""
    candidates = watchlist.get("candidates", [])
    held = {h["ticker"] for h in portfolio.get("holdings", [])}
    orders: List[Dict[str, Any]] = []

    for c in candidates:
        if c["ticker"] in held:
            continue
        if len(held) + len(orders) >= min(2, config.max_holdings):
            break
        close = float(c["close"])
        orders.append(
            {
                "action": "BUY",
                "ticker": c["ticker"],
                "name": c["name"],
                "allocation_pct": min(15.0, config.max_position_pct),
                "trigger_price_max": round(close * 1.01, 2),
                "target_price": round(close * 1.14, 2),
                "stop_loss": round(close * 0.94, 2),
                "catalyst_2_4w": f"【模擬測試】{c['trust_signal']}且量增 {c['volume_ratio_20d']}x，觀察未來兩週月營收與法人買盤延續。",
                "invalidation_short_term": f"收盤跌破 {round(close * 0.94, 2)} 或投信連續 3 日轉賣",
            }
        )

    payload = {
        "market_view": "【模擬測試模式】大盤結構中性偏多，聚焦投信剛轉買且量能放大的波段起漲股。",
        "orders": orders,
    }
    return validate_daily_decision(payload, max_position_pct=config.max_position_pct).to_dict()
