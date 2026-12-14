from broker.base import BaseBroker


class PaperBroker(BaseBroker):
    def __init__(self, initial_cash: float = 1_000_000.0, commission_rate: float = 0.0005):
        self.initial_equity = initial_cash
        self.cash = initial_cash
        self.commission_rate = commission_rate
        self.positions: dict[str, int] = {}

    async def initialize(self, watchlist: list[str]) -> None:
        print(f"[PAPER] Виртуальный брокер готов | Капитал: {self.cash:,.2f} ₽ | Тикеры: {watchlist}")

    async def ensure_instrument(self, ticker: str) -> None:
        return None

    async def get_portfolio_summary(
        self, prices: dict[str, float] | None = None
    ) -> tuple[float, dict[str, int]]:
        price_map = prices or {}
        pos_val = sum(qty * price_map.get(t, 0.0) for t, qty in self.positions.items())
        return self.cash + pos_val, dict(self.positions)

    async def execute(
        self,
        ticker: str,
        action: str,
        price: float,
        target_pct: float,
        stop_loss_pct: float = 0.03,
        take_profit_pct: float = 0.06,
        prices: dict[str, float] | None = None,
    ) -> str:
        total_eq, _ = await self.get_portfolio_summary(prices)
        current_qty = self.positions.get(ticker, 0)

        if action == "BUY":
            target_val = total_eq * target_pct
            budget = max(0.0, target_val - current_qty * price)
            qty_to_buy = int(budget // (price * (1 + self.commission_rate)))
            if qty_to_buy <= 0:
                return f"Позиция по {ticker} уже набрана или недостаточно средств"
            cost = qty_to_buy * price * (1 + self.commission_rate)
            self.cash -= cost
            self.positions[ticker] = current_qty + qty_to_buy
            return (
                f"PAPER BUY {ticker}: {qty_to_buy} шт. по {price:.2f} ₽ "
                f"(SL -{stop_loss_pct*100:.1f}% / TP +{take_profit_pct*100:.1f}%)"
            )

        if action == "SELL" and current_qty > 0:
            proceeds = current_qty * price * (1 - self.commission_rate)
            self.cash += proceeds
            self.positions[ticker] = 0
            return f"PAPER SELL {ticker}: {current_qty} шт. по {price:.2f} ₽"

        return f"Нет позиции для продажи {ticker}"
