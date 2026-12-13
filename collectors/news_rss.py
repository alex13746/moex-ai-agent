import asyncio
import hashlib
import aiohttp
import feedparser
from config import MACRO_KEYWORDS, TICKER_KEYWORDS, settings
from models import RawEvent

RSS_FEEDS: list[tuple[str, str]] = [
    ("rbc", "https://rssexport.rbc.ru/rbcnews/news/30/full.rss"),
    ("interfax", "https://www.interfax.ru/rss.asp"),
    ("prime", "https://1prime.ru/export/rss2/index.xml"),
    ("smartlab", "https://smart-lab.ru/news/rss/"),
    ("cbr", "https://www.cbr.ru/rss/RssPress"),
]


def match_tags(text: str) -> tuple[list[str], bool]:
    lowered = text.lower()
    tickers = [t for t, words in TICKER_KEYWORDS.items() if any(w in lowered for w in words)]
    is_macro = any(kw in lowered for kw in MACRO_KEYWORDS)
    return tickers, is_macro


class RssNewsCollector:
    def __init__(self, feeds: list[tuple[str, str]] | None = None):
        self.feeds = feeds or RSS_FEEDS
        self._seen: set[str] = set()

    async def run(self, session: aiohttp.ClientSession, queue: asyncio.Queue[RawEvent]) -> None:
        while True:
            for source, url in self.feeds:
                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=12)) as resp:
                        if resp.status != 200:
                            continue
                        raw = await resp.text()
                except Exception:
                    continue

                parsed = feedparser.parse(raw)
                for entry in parsed.entries[:25]:
                    title = entry.get("title", "").strip()
                    summary = entry.get("summary", "").strip()
                    uid = hashlib.sha256(f"{source}:{title}".encode()).hexdigest()[:16]
                    if uid in self._seen:
                        continue

                    tickers, is_macro = match_tags(f"{title} {summary}")
                    if not tickers and not is_macro and source != "cbr":
                        continue

                    self._seen.add(uid)
                    await queue.put(
                        RawEvent(
                            uid=uid,
                            source=f"rss:{source}",
                            title=title,
                            text=summary[:1500],
                            candidate_tickers=tickers,
                            is_macro_candidate=is_macro or source == "cbr",
                        )
                    )
            await asyncio.sleep(settings.rss_poll_sec)
