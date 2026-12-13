from config import settings
from models import MarketSnapshot, TradeDecision


class RiskManager:
    def __init__(
        self,
        max_position_pct: float | None = None,
        max_spread_pct: float | None = None,
        min_confidence: float | None = None,
        max_daily_loss_pct: float | None = None,
    ):
        self.max_position_pct = max_position_pct or settings.max_position_pct
        self.max_spread_pct = max_spread_pct or settings.max_spread_pct
        self.min_confidence = min_confidence or settings.min_confidence
        self.max_daily_loss_pct = max_daily_loss_pct or settings.max_daily_loss_pct

    def validate(
        self,
        decision: TradeDecision,
        snapshot: MarketSnapshot,
        daily_pnl_pct: float,
    ) -> tuple[bool, str]:
        if decision.action == "HOLD":
            return False, "No trade action"
        if daily_pnl_pct <= -self.max_daily_loss_pct:
            return False, "KILL-SWITCH: превышен дневной лимит убытка"
        if decision.confidence < self.min_confidence:
            return False, f"Низкая уверенность ({decision.confidence:.2f})"
        if snapshot.spread_pct > self.max_spread_pct:
            return False, f"Слишком широкий спред ({snapshot.spread_pct:.2f}%)"
        if decision.target_position_pct > self.max_position_pct:
            decision.target_position_pct = self.max_position_pct
        return True, "OK"
