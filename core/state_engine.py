import math
from datetime import datetime, timezone
from models import MarketSnapshot, NewsSignal, TickerDynamicState


class DynamicStateEngine:
    def __init__(self, tickers: list[str]):
        self.states: dict[str, TickerDynamicState] = {
            t: TickerDynamicState(ticker=t) for t in tickers
        }
        self.macro_signals: list[NewsSignal] = []

    def ensure_ticker(self, ticker: str) -> TickerDynamicState:
        if ticker not in self.states:
            self.states[ticker] = TickerDynamicState(ticker=ticker)
        return self.states[ticker]

    def update_market(self, snapshot: MarketSnapshot) -> None:
        state = self.ensure_ticker(snapshot.ticker)
        state.last_snapshot = snapshot
        state.price_momentum = snapshot.change_pct
        state.updated_at = datetime.now(timezone.utc)

    def add_signal(self, signal: NewsSignal) -> set[str]:
        affected: set[str] = set()
        if signal.is_macro:
            self.macro_signals.append(signal)
            affected.update(self.states.keys())
        for ticker in signal.tickers:
            state = self.ensure_ticker(ticker)
            state.active_signals.append(signal)
            affected.add(ticker)
        return affected

    @staticmethod
    def _calc_decayed_score(
        signals: list[NewsSignal], now: datetime
    ) -> tuple[float, list[NewsSignal]]:
        weighted_sum = 0.0
        total_weight = 0.0
        fresh_signals: list[NewsSignal] = []

        for sig in signals:
            age_minutes = max(0.0, (now - sig.published_at).total_seconds() / 60.0)
            decay = math.pow(0.5, age_minutes / sig.half_life_minutes)
            if decay >= 0.05:
                fresh_signals.append(sig)
                weight = sig.impact * decay
                weighted_sum += sig.sentiment * weight
                total_weight += weight

        score = round(weighted_sum / total_weight, 4) if total_weight > 0 else 0.0
        return score, fresh_signals

    def recompute(self, ticker: str) -> TickerDynamicState:
        now = datetime.now(timezone.utc)
        macro_score, self.macro_signals = self._calc_decayed_score(self.macro_signals, now)
        state = self.ensure_ticker(ticker)
        state.news_score, state.active_signals = self._calc_decayed_score(state.active_signals, now)
        state.macro_score = macro_score
        state.updated_at = now
        return state
