import asyncio
import hashlib
import re
from html.parser import HTMLParser
from collections.abc import Awaitable, Callable
from pathlib import Path
import aiohttp
from collectors.moex import BROWSER_HEADERS
from config import settings
from core.stream_router import StreamRouter
from models import RawEvent


class _TgWebParser(HTMLParser):
    """Извлекает пары (post_id, text) из публичной веб-страницы канала https://t.me/s/<channel>."""

    def __init__(self):
        super().__init__()
        self.posts: list[tuple[str, str]] = []
        self._current_post_id: str | None = None
        self._in_text_div: bool = False
        self._text_div_depth: int = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""

        if tag == "div" and "tgme_widget_message" in cls and attr_map.get("data-post"):
            self._current_post_id = attr_map["data-post"]

        if tag == "div" and "tgme_widget_message_text" in cls:
            self._in_text_div = True
            self._text_div_depth = 1
            self._buf = []
            return

        if self._in_text_div:
            if tag == "div":
                self._text_div_depth += 1
            elif tag == "br":
                self._buf.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._in_text_div and tag == "div":
            self._text_div_depth -= 1
            if self._text_div_depth <= 0:
                self._in_text_div = False
                text = re.sub(r"\n{3,}", "\n\n", "".join(self._buf)).strip()
                if self._current_post_id and text:
                    self.posts.append((self._current_post_id, text))
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_text_div:
            self._buf.append(data)


class TelegramCollector:
    """
    Мониторинг Telegram-каналов в двух режимах:
    1. Публичный веб-режим (t.me/s/<channel>) — работает по умолчанию БЕЗ TG_API_ID,
       TG_API_HASH и авторизации аккаунта. Новые каналы из дашборда подхватываются на лету.
    2. Telethon real-time режим — включается автоматически, если заданы TG_API_ID/TG_API_HASH
       и создан файл .session.
    """

    WEB_URL = "https://t.me/s/{channel}"

    def __init__(
        self,
        router: StreamRouter,
        is_paused: Callable[[], Awaitable[bool]] | None = None,
    ):
        self.router = router
        self.is_paused = is_paused
        self._seen: set[str] = set()
        self._initialized_channels: set[str] = set()

        session_file = Path(f"{settings.tg_session_name}.session")
        self.use_telethon = bool(
            settings.tg_api_id and settings.tg_api_hash and session_file.exists()
        )

    @classmethod
    async def fetch_channel_posts(
        cls, session: aiohttp.ClientSession, channel: str
    ) -> list[tuple[str, str]]:
        clean = channel.strip().lstrip("@")
        url = cls.WEB_URL.format(channel=clean)
        async with session.get(
            url, headers=BROWSER_HEADERS, timeout=aiohttp.ClientTimeout(total=12)
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status} при запросе {url}")
            html = await resp.text()

        parser = _TgWebParser()
        parser.feed(html)
        return parser.posts

    async def _run_web_polling(
        self, session: aiohttp.ClientSession, queue: asyncio.Queue[RawEvent]
    ) -> None:
        print("[TG-WEB] Запущен сбор публичных каналов через t.me/s/ (без TG_API_ID)")
        while True:
            if self.is_paused and await self.is_paused():
                await asyncio.sleep(5)
                continue
            channels = self.router.get_active_tg_channels()
            for channel in channels:
                if self.is_paused and await self.is_paused():
                    break
                try:
                    posts = await self.fetch_channel_posts(session, channel)
                except Exception:
                    continue

                if not posts:
                    continue

                # При первом опросе запоминаем архив канала, чтобы не сжигать токены на старых постах
                if channel not in self._initialized_channels:
                    for old_id, _ in posts:
                        self._seen.add(old_id)
                    self._initialized_channels.add(channel)
                    continue

                source = f"tg:@{channel}"
                trust_tier = self.router.get_trust_tier(source)

                for post_id, text in posts:
                    if post_id in self._seen:
                        continue
                    self._seen.add(post_id)

                    tickers, is_macro, accepted = self.router.route_text(text, source)
                    if not accepted:
                        continue

                    uid = hashlib.sha256(f"tgweb:{post_id}".encode()).hexdigest()[:16]
                    await queue.put(
                        RawEvent(
                            uid=uid,
                            source=source,
                            trust_tier=trust_tier,
                            title=text.splitlines()[0][:140],
                            text=text[:250],
                            candidate_tickers=tickers,
                            is_macro_candidate=is_macro,
                        )
                    )

            await asyncio.sleep(settings.tg_poll_sec)

    async def _run_telethon(self, queue: asyncio.Queue[RawEvent]) -> None:
        from telethon import TelegramClient, events

        client = TelegramClient(
            settings.tg_session_name, settings.tg_api_id, settings.tg_api_hash
        )
        channels = self.router.get_active_tg_channels()
        if not channels:
            print("[TG] Пропущен: нет активных Telegram-каналов в профилях")
            return

        @client.on(events.NewMessage(chats=channels))
        async def handler(event):
            if self.is_paused and await self.is_paused():
                return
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
                    text=text[:250],
                    candidate_tickers=tickers,
                    is_macro_candidate=is_macro,
                )
            )

        await client.start()
        print(f"[TG] Подключён (Telethon) к {len(channels)} каналам: {channels}")
        await client.run_until_disconnected()

    async def run(
        self, session: aiohttp.ClientSession, queue: asyncio.Queue[RawEvent]
    ) -> None:
        if self.use_telethon:
            await self._run_telethon(queue)
        else:
            await self._run_web_polling(session, queue)
