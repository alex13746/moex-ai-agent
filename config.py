from typing import Any, Literal
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM через AITUNNEL (РФ без VPN)
    llm_base_url: str = "https://api.aitunnel.ru/v1/"
    llm_api_key: str = ""
    fast_model: str = "deepseek-v4-flash"
    smart_model: str = "deepseek-v4-pro"

    # Брокер и стартовый режим
    broker_type: Literal["paper", "tinvest"] = "paper"
    initial_mode: Literal["PAUSED", "PAPER", "SANDBOX", "LIVE"] = "PAUSED"

    # Т-Инвестиции API
    tinvest_token: str = ""
    tinvest_sandbox: bool = True
    tinvest_account_id: str = ""
    tinvest_ca_bundle: str = "certs/russian_trusted_root_ca.cer"
    tinvest_sandbox_initial_rub: int = 1_000_000

    # Веб-дашборд
    dashboard_enabled: bool = True
    dashboard_host: str = "0.0.0.0"
    dashboard_port: int = 8000
    dashboard_user: str = "admin"
    dashboard_password: str = "change_me_strong_password"

    # База данных и профили потоков
    db_path: str = "data/agent.db"
    sources_config_path: str = "sources.yaml"

    # Telegram (публичные каналы работают через t.me/s/ без ключей)
    tg_api_id: int | None = None
    tg_api_hash: str | None = None
    tg_session_name: str = "data/moex_agent_session"

    # X.com отключён по умолчанию
    x_enabled: bool = False
    x_bearer_token: str | None = None
    x_rss_bridge_urls: list[str] = []

    # Риск-менеджмент (дефолтные значения при первом запуске)
    max_position_pct: float = 0.15
    max_spread_pct: float = 0.5
    min_confidence: float = 0.65
    max_daily_loss_pct: float = 0.03

    # Жёсткий бюджет токенов LLM (экономия ~100x)
    max_tokens_per_hour: int = 1500
    max_tokens_per_day: int = 15000
    decision_cooldown_sec: int = 1800
    tier1_batch_max_items: int = 10
    tier1_batch_wait_sec: int = 20
    tier2_min_impact: float = 0.65
    tier2_macro_min_impact: float = 0.85

    # Интервалы опроса (сек)
    market_poll_sec: int = 300
    rss_poll_sec: int = 600
    tg_poll_sec: int = 300
    x_poll_sec: int = 600

    @field_validator("tg_api_id", "tg_api_hash", "x_bearer_token", mode="before")
    @classmethod
    def _empty_str_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("x_rss_bridge_urls", mode="before")
    @classmethod
    def _empty_str_to_list(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return []
        return v


settings = Settings()
