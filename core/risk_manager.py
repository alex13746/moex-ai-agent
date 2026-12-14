from models import AgentControlState, MarketSnapshot, TradeDecision


class RiskManager:
    def validate(
        self,
        decision: TradeDecision,
        snapshot: MarketSnapshot,
        daily_pnl_pct: float,
        control: AgentControlState,
    ) -> tuple[bool, str]:
        if control.kill_switch:
            return False, "KILL-SWITCH активирован вручную из дашборда"
        if control.mode == "PAUSED":
            return False, "Агент в режиме PAUSED (только мониторинг)"
        if decision.action == "HOLD":
            return False, "No trade action"
        if daily_pnl_pct <= -control.max_daily_loss_pct:
            return False, f"KILL-SWITCH: дневной убыток ({daily_pnl_pct*100:.2f}%) превысил лимит"
        if decision.confidence < control.min_confidence:
            return False, f"Низкая уверенность ({decision.confidence:.2f} < {control.min_confidence:.2f})"
        if snapshot.spread_pct > control.max_spread_pct:
            return False, f"Слишком широкий спред ({snapshot.spread_pct:.2f}%)"
        if decision.target_position_pct > control.max_position_pct:
            decision.target_position_pct = control.max_position_pct
        return True, "OK"
