import re
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
import yaml
from config import settings
from core.storage import AgentStorage
from models import TickerProfile


def _compile_keyword_pattern(keywords: list[str]) -> re.Pattern | None:
    cleaned = [k.strip().lower() for k in keywords if k and k.strip()]
    if not cleaned:
        return None
    parts = []
    for kw in cleaned:
        escaped = re.escape(kw)
        if len(kw) <= 3:
            parts.append(rf"(?<!\w){escaped}(?!\w)")
        else:
            parts.append(rf"(?<!\w){escaped}")
    return re.compile("|".join(parts), flags=re.IGNORECASE)


class StreamRouter:
    """Умная маршрутизация и 3-ступенчатая фильтрация новостных потоков по бумагам."""

    def __init__(self, storage: AgentStorage, config_path: str | None = None):
        self.storage = storage
        self.config_path = Path(config_path or settings.sources_config_path)
        self.raw_yaml: dict = {}
        self.profiles: dict[str, TickerProfile] = {}

        self._global_exclude_re: re.Pattern | None = None
        self._macro_re: re.Pattern | None = None
        self._ticker_include_re: dict[str, re.Pattern | None] = {}
        self._ticker_exclude_re: dict[str, re.Pattern | None] = {}
        self._sector_re: dict[str, re.Pattern | None] = {}
        self._recent_fingerprints: deque[tuple[datetime, set[str]]] = deque(maxlen=600)

    def _load_yaml(self) -> None:
        if self.config_path.exists():
            self.raw_yaml = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
        else:
            self.raw_yaml = {}

    async def initialize(self) -> None:
        self._load_yaml()
        existing = await self.storage.list_profiles()
        if not existing:
            for ticker, cfg in self.raw_yaml.get("tickers", {}).items():
                await self.storage.upsert_profile(
                    TickerProfile(
                        ticker=ticker.upper(),
                        enabled=bool(cfg.get("enabled", True)),
                        sector=cfg.get("sector", "general"),
                        include_keywords=list(cfg.get("include_keywords", [])),
                        exclude_keywords=list(cfg.get("exclude_keywords", [])),
                        direct_tg=list(cfg.get("direct_tg", [])),
                        direct_rss=list(cfg.get("direct_rss", [])),
                    )
                )
        await self.reload_from_db()

    async def reload_from_db(self) -> None:
        profiles = await self.storage.list_profiles()
        self.profiles = {p.ticker: p for p in profiles}

        self._global_exclude_re = _compile_keyword_pattern(
            self.raw_yaml.get("global_exclude_keywords", [])
        )
        self._macro_re = _compile_keyword_pattern(self.raw_yaml.get("macro_keywords", []))

        self._ticker_include_re = {}
        self._ticker_exclude_re = {}
        for t, p in self.profiles.items():
            if not p.enabled:
                continue
            self._ticker_include_re[t] = _compile_keyword_pattern(p.include_keywords or [t])
            self._ticker_exclude_re[t] = _compile_keyword_pattern(p.exclude_keywords)

        self._sector_re = {}
        active_sectors = self.get_active_sectors()
        for sec, cfg in self.raw_yaml.get("sectors", {}).items():
            if sec in active_sectors:
                self._sector_re[sec] = _compile_keyword_pattern(cfg.get("keywords", []))

    def get_active_tickers(self) -> list[str]:
        return sorted(t for t, p in self.profiles.items() if p.enabled)

    def get_sector(self, ticker: str) -> str:
        p = self.profiles.get(ticker)
        return p.sector if p else "general"

    def get_active_sectors(self) -> set[str]:
        return {p.sector for p in self.profiles.values() if p.enabled}

    def get_active_rss_feeds(self) -> list[dict]:
        feeds = list(self.raw_yaml.get("global_feeds", {}).get("rss", []))
        seen_urls = {f["url"] for f in feeds}
        for p in self.profiles.values():
            if not p.enabled:
                continue
            for idx, url in enumerate(p.direct_rss):
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    feeds.append(
                        {
                            "name": f"{p.ticker.lower()}_{idx}",
                            "url": url,
                            "trust_tier": "official_issuer",
                        }
                    )
        return feeds

    def get_active_tg_channels(self) -> list[str]:
        channels: set[str] = set(self.raw_yaml.get("global_feeds", {}).get("tg_channels", []))
        active_sectors = self.get_active_sectors()
        for sec, cfg in self.raw_yaml.get("sectors", {}).items():
            if sec in active_sectors:
                channels.update(cfg.get("tg_channels", []))
        for p in self.profiles.values():
            if p.enabled:
                channels.update(p.direct_tg)
        return sorted(c.lstrip("@") for c in channels if c)

    def get_trust_tier(self, source: str) -> str:
        s = source.lower()
        if s == "rss:cbr":
            return "official_disclosure"
        if s in ("rss:rbc", "rss:interfax", "rss:prime"):
            return "tier1_media"
        if s.startswith("tg:@"):
            chan = s.replace("tg:@", "")
            for p in self.profiles.values():
                if chan in [c.lower().lstrip("@") for c in p.direct_tg]:
                    return "official_issuer"
            return "telegram_aggregator"
        return "community_media"

    def is_near_duplicate(self, text: str, threshold: float = 0.50) -> bool:
        tokens = set(re.findall(r"[а-яёa-z0-9]{4,}", text.lower()))
        if len(tokens) < 3:
            return False

        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(hours=3)
        for ts, prev_tokens in self._recent_fingerprints:
            if ts < cutoff:
                continue
            union_len = len(tokens | prev_tokens)
            if union_len > 0 and (len(tokens & prev_tokens) / union_len) >= threshold:
                return True

        self._recent_fingerprints.append((now, tokens))
        return False

    def route_text(self, text: str, source: str) -> tuple[list[str], bool, bool]:
        if not text or len(text.strip()) < 20:
            return [], False, False

        if self._global_exclude_re and self._global_exclude_re.search(text):
            return [], False, False

        matched_tickers: list[str] = []
        for ticker, inc_re in self._ticker_include_re.items():
            if not inc_re or not inc_re.search(text):
                continue
            exc_re = self._ticker_exclude_re.get(ticker)
            if exc_re and exc_re.search(text):
                continue
            matched_tickers.append(ticker)

        for sec, sec_re in self._sector_re.items():
            if sec_re and sec_re.search(text):
                for t, p in self.profiles.items():
                    if p.enabled and p.sector == sec and t not in matched_tickers:
                        matched_tickers.append(t)

        is_macro = bool(self._macro_re and self._macro_re.search(text)) or source == "rss:cbr"
        if not matched_tickers and not is_macro:
            return [], False, False

        if self.is_near_duplicate(text):
            return [], False, False

        return matched_tickers, is_macro, True
