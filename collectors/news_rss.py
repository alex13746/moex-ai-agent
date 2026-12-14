import asyncio
import hashlib
from collections.abc import Awaitable, Callable
import aiohttp
import feedparser
from collectors.moex import BROWSER_HEADERS
from config import settings
from core.stream_router import StreamRouter
from models import RawEvent


class RssNewsCollector:
    def __init__(
        self,
        router: StreamRouter,
        is_paused: Callable[[], Awaitable[bool]] | None = None,
    ):
        self.router = router
        self.is_paused = is_paused
        self._seen: set[str] = set()
        self._initialized_feeds: set[str] = set()

    async def run(self, session: aiohttp.ClientSession, queue: asyncio.Queue[RawEvent]) -> None:
        while True:
            if self.is_paused and await self.is_paused():
                await asyncio.sleep(5)
                continue

            for feed in self.router.get_active_rss_feeds():
                if self.is_paused and await self.is_paused():
                    break

                source_name = f"rss:{feed['name']}"
                url = feed["url"]
                trust_tier = feed.get("trust_tier") or self.router.get_trust_tier(source_name)
                try:
                    async with session.get(
                        url, headers=BROWSER_HEADERS, timeout=aiohttp.ClientTimeout(total=12)
                    ) as resp:
                        if resp.status != 200:
                            continue
                        raw = await resp.text()
                except Exception:
                    continue

                parsed = feedparser.parse(raw)
                entries = parsed.entries[:20]

                # При первом проходе запоминаем архив ленты, чтобы не сжигать токены на старых новостях
                if source_name not in self._initialized_feeds:
                    for entry in entries:
                        title = entry.get("title", "").strip()
                        uid = hashlib.sha256(f"{source_name}:{title}".encode()).hexdigest()[:16]
                        self._seen.add(uid)
                    self._initialized_feeds.add(source_name)
                    continue

                for entry in entries:
                    title = entry.get("title", "").strip()
                    summary = entry.get("summary", "").strip()
                    uid = hashlib.sha256(f"{source_name}:{title}".encode()).hexdigest()[:16]
                    if uid in self._seen:
                        continue
                    self._seen.add(uid)

                    tickers, is_macro, accepted = self.router.route_text(
                        f"{title} {summary[:300]}", source_name
                    )
                    if not accepted:
                        continue

                    await queue.put(
                        RawEvent(
                            uid=uid,
                            source=source_name,
                            trust_tier=trust_tier,
                            title=title[:140],
                            text=summary[:250],
                            candidate_tickers=tickers,
                            is_macro_candidate=is_macro,
                        )
                    )
            await asyncio.sleep(settings.rss_poll_sec)
