from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, Field


class TickerProfile(BaseModel):
    ticker: str
    enabled: bool = True
    sector: str = "general"
    include_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    direct_tg: list[str] = Field(default_factory=list)
    direct_rss: list[str] = Field(default_factory=list)


class AgentControlState(BaseModel):
    mode: Literal["PAUSED", "PAPER", "SANDBOX", "LIVE"] = "PAUSED"
    kill_switch: bool = False
    max_position_pct: float = 0.15
    max_spread_pct: float = 0.5
    min_confidence: float = 0.65
    max_daily_loss_pct: float = 0.03
    fast_model: str = "deepseek-v4-flash"
    smart_model: str = "deepseek-v4-pro"
    max_tokens_per_hour: int = 1500
    max_tokens_per_day: int = 15000
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ManualTradeRequest(BaseModel):
    ticker: str
    action: Literal["BUY", "SELL"]
    target_position_pct: float = Field(default=0.05, ge=0.01, le=0.25)


class RawEvent(BaseModel):
    uid: str
    source: str
    trust_tier: str = "community_media"
    title: str
    text: str
    candidate_tickers: list[str] = Field(default_factory=list)
    is_macro_candidate: bool = False
    published_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class MarketSnapshot(BaseModel):
    ticker: str
    price: float
    change_pct: float
    volume_today: int
    bid: float | None = None
    offer: float | None = None
    rsi_14: float | None = None
    volume_anomaly: float = 1.0
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def spread_pct(self) -> float:
        if self.bid and self.offer and self.bid > 0:
            return ((self.offer - self.bid) / self.bid) * 100
        return 0.0


class MacroSnapshot(BaseModel):
    imoex_value: float | None = None
    imoex_change_pct: float = 0.0
    cny_rub: float | None = None
    cny_change_pct: float = 0.0
    rvi_index: float | None = None
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class NewsSignal(BaseModel):
    uid: str
    source: str
    trust_tier: str = "community_media"
    summary: str
    tickers: list[str] = Field(default_factory=list)
    is_macro: bool = False
    sentiment: float = Field(ge=-1.0, le=1.0)
    impact: float = Field(ge=0.0, le=1.0)
    half_life_minutes: int = Field(default=120, ge=15, le=10080)
    published_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TickerDynamicState(BaseModel):
    ticker: str
    last_snapshot: MarketSnapshot | None = None
    news_score: float = 0.0
    macro_score: float = 0.0
    price_momentum: float = 0.0
    active_signals: list[NewsSignal] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TradeDecision(BaseModel):
    ticker: str
    action: Literal["BUY", "SELL", "HOLD"]
    confidence: float = Field(ge=0.0, le=1.0)
    target_position_pct: float = Field(ge=0.0, le=0.25)
    stop_loss_pct: float = 0.03
    take_profit_pct: float = 0.06
    reasoning: str
