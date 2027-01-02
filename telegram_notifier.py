from __future__ import annotations

import asyncio
import html
import json
import logging
import urllib.request

from config import settings

logger = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(self) -> None:
        self.enabled = settings.telegram_enabled
        self.token = settings.telegram_bot_token
        self.chat_id = settings.telegram_chat_id
        if self.enabled and (not self.token or not self.chat_id):
            logger.warning("[TG] enabled, but token/chat_id is missing")

    def _send_sync(self, text: str, table: str = "") -> None:
        if not self.enabled or not self.token or not self.chat_id:
            return
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        message = {"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True}
        if table:       # таблица моноширинным шрифтом; лимит Telegram 4096 символов
            table = table if len(table) <= 3000 else table[:3000].rsplit("\n", 1)[0] + "\n..."
            message |= {"text": f"{html.escape(text[:900])}\n<pre>{html.escape(table)}</pre>", "parse_mode": "HTML"}
        body = json.dumps(message).encode("utf-8")
        request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
                if response.status != 200:
                    logger.warning("[TG] HTTP %s", response.status)
        except Exception:
            logger.exception("[TG] failed to send notification")

    async def send(self, text: str, table: str = "") -> None:
        await asyncio.to_thread(self._send_sync, text, table)

    async def startup(self, mode: str) -> None:
        await self.send(f"BOT STARTED\nMode: {mode}\nSymbols: {', '.join(settings.symbols)}")

    async def shutdown(self) -> None:
        await self.send("BOT STOPPED")

    async def error(self, context: str, error: Exception | str) -> None:
        await self.send(f"ERROR\n{context}\n{error}")
