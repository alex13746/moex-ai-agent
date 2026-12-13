from typing import Literal
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM (совместимо с DeepSeek, OpenRouter, Gemini OpenAI-endpoint, Ollama)
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    fast_model: str = "deepseek-chat"
    smart_model: str = "deepseek-reasoner"

    # Выбор брокера
    broker_type: Literal["paper", "tinvest"] = "paper"

    # Т-Инвестиции API
    tinvest_token: str = ""
    tinvest_sandbox: bool = True
    tinvest_account_id: str = ""
    tinvest_ca_bundle: str = "certs/russian_trusted_root_ca.cer"
    tinvest_sandbox_initial_rub: int = 1_000_000

    # Telegram (получить на https://my.telegram.org)
    tg_api_id: int | None = None
    tg_api_hash: str | None = None
    tg_session_name: str = "moex_agent_session"
    tg_channels: list[str] = [
        "markettwits",
        "smartlabnews",
        "cbrstocks",
        "banksta",
        "if_market_news",
        "rbc_news",
    ]

    # X.com (официальный Bearer Token ИЛИ RSSHub/Nitter-мосты)
    x_bearer_token: str | None = None
    x_rss_bridge_urls: list[str] = []
    x_queries: list[str] = [
        '(MOEX OR Gazprom OR Lukoil OR Sberbank OR "Russian ruble") lang:en -is:retweet',
        '(OFAC OR "oil price" OR Brent OR "Russia sanctions") lang:en -is:retweet',
    ]

    # Отслеживаемые тикеры MOEX (TQBR)
    watchlist: list[str] = ["SBER", "GAZP", "LKOH", "YDEX", "T", "ROSN", "NVTK"]

    # Риск-менеджмент
    max_position_pct: float = 0.15
    max_spread_pct: float = 0.5
    min_confidence: float = 0.65
    max_daily_loss_pct: float = 0.03

    # Интервалы опроса (сек)
    market_poll_sec: int = 60
    rss_poll_sec: int = 90
    x_poll_sec: int = 180


TICKER_KEYWORDS: dict[str, list[str]] = {
    "SBER": ["сбер", "sber", "греф"],
    "GAZP": ["газпром", "gazp", "gazprom", "сила сибири", "миллер"],
    "LKOH": ["лукойл", "lkoh", "lukoil"],
    "YDEX": ["яндекс", "ydex", "yandex"],
    "T": ["т-технологии", "т-банк", "тинькофф", "tcsg"],
    "ROSN": ["роснефть", "rosn", "rosneft", "сечин"],
    "NVTK": ["новатэк", "nvtk", "novatek", "арктик спг"],
}

# Ключевые слова макроуровня — влияют на весь рынок РФ
MACRO_KEYWORDS: list[str] = [
    "ключевая ставка",
    "цб рф",
    "набиуллина",
    "инфляция",
    "санкции",
    "ofac",
    "ндпи",
    "налог на прибыль",
    "brent",
    "urals",
    "опек",
    "opec",
    "рубль",
    "девальвация",
]

settings = Settings()
