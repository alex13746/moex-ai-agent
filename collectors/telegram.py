import asyncio
import hashlib
from telethon import TelegramClient, events
from collectors.news_rss import match_tags
from config import settings
from models import RawEvent


class TelegramCollector:
    def __init__(self):
        self.enabled = bool(settings.tg_api_id and settings.tg_api_hash)
        self.client = (
            TelegramClient(settings.tg_session_name, settings.tg_api_id, settings.tg_api_hash)
            if self.enabled
            else None
        )

    async def run(self, queue: asyncio.Queue[RawEvent]) -> None:
        if not self.enabled or not self.client:
            print("[TG] Пропущен: не заданы TG_API_ID / TG_API_HASH в .env")
            return

        @self.client.on(events.NewMessage(chats=settings.tg_channels))
        async def handler(event):
            text = (event.raw_text or "").strip()
            if len(text) < 25:
                return

            tickers, is_macro = match_tags(text)
            if not tickers and not is_macro:
                return

            chat = await event.get_chat()
            channel_name = getattr(chat, "username", None) or str(event.chat_id)
            uid = hashlib.sha256(f"tg:{channel_name}:{event.id}".encode()).hexdigest()[:16]

            await queue.put(
                RawEvent(
                    uid=uid,
                    source=f"tg:@{channel_name}",
                    title=text.splitlines()[0][:140],
                    text=text[:2000],
                    candidate_tickers=tickers,
                    is_macro_candidate=is_macro,
                )
            )

        await self.client.start()
        print(f"[TG] Подключён к {len(settings.tg_channels)} каналам")
        await self.client.run_until_disconnected()
