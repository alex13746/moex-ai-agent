import asyncio
import hashlib
import aiohttp
import feedparser
from collectors.news_rss import match_tags
from config import settings
from models import RawEvent


class XComCollector:
    SEARCH_URL = "https://api.x.com/2/tweets/search/recent"

    def __init__(self, min_engagement: int = 5):
        self.min_engagement = min_engagement
        self._since_ids: dict[str, str] = {}
        self._seen: set[str] = set()

    async def _poll_api_v2(
        self, session: aiohttp.ClientSession, queue: asyncio.Queue[RawEvent]
    ) -> None:
        headers = {"Authorization": f"Bearer {settings.x_bearer_token}"}
        for query in settings.x_queries:
            params = {
                "query": query,
                "max_results": 20,
                "tweet.fields": "created_at,public_metrics,author_id",
            }
            if query in self._since_ids:
                params["since_id"] = self._since_ids[query]

            try:
                async with session.get(
                    self.SEARCH_URL,
                    headers=headers,
                    params=params,
                    timeout=aiohttp.ClientTimeout(total=12),
                ) as resp:
                    if resp.status != 200:
                        continue
                    payload = await resp.json()
            except Exception:
                continue

            meta = payload.get("meta", {})
            if meta.get("newest_id"):
                self._since_ids[query] = meta["newest_id"]

            for tweet in payload.get("data", []):
                metrics = tweet.get("public_metrics", {})
                engagement = metrics.get("like_count", 0) + metrics.get("retweet_count", 0) * 2
                if engagement < self.min_engagement:
                    continue

                text = tweet.get("text", "").strip()
                tickers, is_macro = match_tags(text)
                uid = f"x_{tweet['id']}"
                if uid in self._seen:
                    continue
                self._seen.add(uid)

                await queue.put(
                    RawEvent(
                        uid=uid,
                        source="x.com:api",
                        title=text[:120],
                        text=text,
                        candidate_tickers=tickers,
                        is_macro_candidate=is_macro or not tickers,
                    )
                )

    async def _poll_rss_bridges(
        self, session: aiohttp.ClientSession, queue: asyncio.Queue[RawEvent]
    ) -> None:
        for url in settings.x_rss_bridge_urls:
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=12)) as resp:
                    if resp.status != 200:
                        continue
                    raw = await resp.text()
            except Exception:
                continue

            parsed = feedparser.parse(raw)
            for entry in parsed.entries[:20]:
                text = f"{entry.get('title', '')} {entry.get('summary', '')}".strip()
                uid = hashlib.sha256(f"xrss:{text[:120]}".encode()).hexdigest()[:16]
                if uid in self._seen:
                    continue

                tickers, is_macro = match_tags(text)
                if not tickers and not is_macro:
                    continue

                self._seen.add(uid)
                await queue.put(
                    RawEvent(
                        uid=uid,
                        source="x.com:rss_bridge",
                        title=entry.get("title", "")[:120],
                        text=text[:1500],
                        candidate_tickers=tickers,
                        is_macro_candidate=is_macro,
                    )
                )

    async def run(self, session: aiohttp.ClientSession, queue: asyncio.Queue[RawEvent]) -> None:
        if not settings.x_bearer_token and not settings.x_rss_bridge_urls:
            print("[X.com] Пропущен: не заданы X_BEARER_TOKEN или X_RSS_BRIDGE_URLS")
            return

        while True:
            if settings.x_bearer_token:
                await self._poll_api_v2(session, queue)
            if settings.x_rss_bridge_urls:
                await self._poll_rss_bridges(session, queue)
            await asyncio.sleep(settings.x_poll_sec)
