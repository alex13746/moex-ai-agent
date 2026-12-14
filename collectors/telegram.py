import asyncio
import hashlib
from telethon import TelegramClient, events
from config import settings
from core.stream_router import StreamRouter
from models import RawEvent


class TelegramCollector:
    def __init__(self, router: StreamRouter):
        self.router = router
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

        channels = self.router.get_active_tg_channels()
        if not channels:
            print("[TG] Пропущен: нет активных Telegram-каналов в профилях")
            return

        @self.client.on(events.NewMessage(chats=channels))
        async def handler(event):
            text = (event.raw_text or "").strip()
            chat = await event.get_chat()
            channel_name = getattr(chat, "username", None) or str(event.chat_id)
            source = f"tg:@{channel_name}"

            tickers, is_macro, accepted = self.router.route_text(text, source)
            if not accepted:
                return

            uid = hashlib.sha256(f"{source}:{event.id}".encode()).hexdigest()[:16]
            await queue.put(
                RawEvent(
                    uid=uid,
                    source=source,
                    trust_tier=self.router.get_trust_tier(source),
                    title=text.splitlines()[0][:140],
                    text=text[:2000],
                    candidate_tickers=tickers,
                    is_macro_candidate=is_macro,
                )
            )

        await self.client.start()
        print(f"[TG] Подключён к {len(channels)} каналам: {channels}")
        await self.client.run_until_disconnected()
