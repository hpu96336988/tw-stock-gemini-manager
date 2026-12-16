from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DOCS_DIR = BASE_DIR / "docs"
DOCS_DATA_DIR = DOCS_DIR / "data"
PROMPTS_DIR = BASE_DIR / "prompts"
CACHE_DIR = DATA_DIR / "market_cache"
LOGS_DIR = BASE_DIR / "logs"


def _load_dotenv_file(env_path: Path) -> None:
    """Load .env via python-dotenv if available, otherwise use a simple fallback parser."""
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(env_path, override=False)
        return
    except ImportError:
        pass

    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv_file(BASE_DIR / ".env")


def _get_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _get_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class AppConfig:
    # Paths
    base_dir: Path = BASE_DIR
    data_dir: Path = DATA_DIR
    docs_data_dir: Path = DOCS_DATA_DIR
    prompts_dir: Path = PROMPTS_DIR
    cache_dir: Path = CACHE_DIR
    logs_dir: Path = LOGS_DIR

    # Optional external APIs
    finmind_token: str = os.getenv("FINMIND_TOKEN", "").strip()
    webhook_url: str = os.getenv("WEBHOOK_URL", "").strip()
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    # Antigravity / Gemini CLI（預設使用新版 agy，向下相容 gemini）
    gemini_cli_cmd: str = os.getenv("GEMINI_CLI_CMD", "agy").strip() or "agy"
    gemini_model: str = os.getenv("GEMINI_MODEL", "").strip()
    gemini_timeout_seconds: int = _get_int("GEMINI_TIMEOUT_SECONDS", 300)
    gemini_max_retries: int = _get_int("GEMINI_MAX_RETRIES", 3)

    # Portfolio & risk management
    initial_capital: float = _get_float("INITIAL_CAPITAL", 1_000_000.0)
    max_position_pct: float = _get_float("MAX_POSITION_PCT", 20.0)
    max_holdings: int = _get_int("MAX_HOLDINGS", 8)
    max_0050_pct: float = _get_float("MAX_0050_PCT", 100.0)
    buy_cost_rate: float = _get_float("BUY_COST_RATE", 0.0015)
    sell_cost_rate: float = _get_float("SELL_COST_RATE", 0.0045)
    lot_size: int = _get_int("LOT_SIZE", 1)

    # Screener parameters
    min_avg_turnover_20d: float = _get_float("MIN_AVG_TURNOVER_20D", 20_000_000.0)
    max_bias_20d_pct: float = _get_float("MAX_BIAS_20D_PCT", 20.0)
    min_volume_ratio: float = _get_float("MIN_VOLUME_RATIO", 1.5)

    # Network & scraping etiquette
    http_sleep_seconds: float = _get_float("HTTP_SLEEP_SECONDS", 3.0)
    http_timeout_seconds: int = _get_int("HTTP_TIMEOUT_SECONDS", 25)
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    )

    # Git sync & Antigravity conversation cleanup
    auto_git_push: bool = _get_bool("AUTO_GIT_PUSH", True)
    git_remote: str = os.getenv("GIT_REMOTE", "origin").strip() or "origin"
    git_branch: str = os.getenv("GIT_BRANCH", "main").strip() or "main"
    auto_cleanup_conversation: bool = _get_bool("AUTO_CLEANUP_CONVERSATION", True)

    @property
    def round_trip_cost_rate(self) -> float:
        return round(self.buy_cost_rate + self.sell_cost_rate, 6)


def load_config() -> AppConfig:
    return AppConfig()
