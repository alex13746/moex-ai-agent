import asyncio
import hashlib
import aiohttp
import feedparser
from collectors.moex import BROWSER_HEADERS
from config import settings
from core.stream_router import StreamRouter
from models import RawEvent


class RssNewsCollector:
    def __init__(self, router: StreamRouter):
        self.router = router
        self._seen: set[str] = set()

    async def run(self, session: aiohttp.ClientSession, queue: asyncio.Queue[RawEvent]) -> None:
        while True:
            for feed in self.router.get_active_rss_feeds():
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
                for entry in parsed.entries[:25]:
                    title = entry.get("title", "").strip()
                    summary = entry.get("summary", "").strip()
                    uid = hashlib.sha256(f"{source_name}:{title}".encode()).hexdigest()[:16]
                    if uid in self._seen:
                        continue

                    tickers, is_macro, accepted = self.router.route_text(
                        f"{title} {summary}", source_name
                    )
                    self._seen.add(uid)
                    if not accepted:
                        continue

                    await queue.put(
                        RawEvent(
                            uid=uid,
                            source=source_name,
                            trust_tier=trust_tier,
                            title=title,
                            text=summary[:1500],
                            candidate_tickers=tickers,
                            is_macro_candidate=is_macro,
                        )
                    )
            await asyncio.sleep(settings.rss_poll_sec)
