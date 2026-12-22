"""Telegram notifications (optional). Needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env."""
import logging
import os

import requests

from app.config import NOTIFY

logger = logging.getLogger("notify")


def send(text: str) -> bool:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not NOTIFY.get("telegram") or not token or not chat:
        return False
    try:
        for i in range(0, len(text), 4000):   # Telegram message limit is 4096 chars
            requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text[i:i + 4000], "disable_web_page_preview": True},
                          timeout=15).raise_for_status()
        return True
    except requests.RequestException as e:
        # str(e) contains the request URL, i.e. the bot token: log only the error type/status
        status = getattr(e.response, "status_code", None)
        logger.warning("telegram send failed: %s%s", type(e).__name__, f" (HTTP {status})" if status else "")
        return False
