from __future__ import annotations

import logging
from typing import Optional

import requests

from config import AppConfig

logger = logging.getLogger(__name__)


def send_notification(config: AppConfig, title: str, message: str) -> bool:
    """
    Send optional webhook notification to Discord, Telegram, or generic JSON webhook.
    Silently no-ops if no webhook credentials are configured in .env.
    """
    sent = False
    full_text = f"**{title}**\n{message}"

    if config.webhook_url:
        try:
            url = config.webhook_url
            if "discord.com/api/webhooks" in url or "discordapp.com/api/webhooks" in url:
                payload = {"content": full_text[:1950]}
            else:
                payload = {"title": title, "text": message, "content": full_text}
            resp = requests.post(url, json=payload, timeout=15)
            resp.raise_for_status()
            sent = True
        except Exception as exc:
            logger.warning("Webhook notification failed: %s", exc)

    if config.telegram_bot_token and config.telegram_chat_id:
        try:
            tg_url = f"https://api.telegram.org/bot{config.telegram_bot_token}/sendMessage"
            resp = requests.post(
                tg_url,
                json={
                    "chat_id": config.telegram_chat_id,
                    "text": f"{title}\n\n{message}"[:4000],
                },
                timeout=15,
            )
            resp.raise_for_status()
            sent = True
        except Exception as exc:
            logger.warning("Telegram notification failed: %s", exc)

    return sent
