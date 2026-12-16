"""Optional zero-dependency Telegram notifier for operational alerts."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request

LOGGER = logging.getLogger(__name__)


class TelegramNotifier:
    """Sends non-blocking best-effort alerts to Telegram when configured."""

    def __init__(self, bot_token: str = "", chat_id: str = "", timeout_sec: int = 8) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self.timeout_sec = timeout_sec

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send(self, text: str) -> bool:
        if not self.enabled:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = json.dumps(
            {
                "chat_id": self.chat_id,
                "text": text[:3800],
                "disable_web_page_preview": True,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                return 200 <= resp.status < 300
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            LOGGER.warning("Telegram alert failed (non-fatal): %s", exc)
            return False
