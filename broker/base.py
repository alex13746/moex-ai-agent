from abc import ABC, abstractmethod


class BaseBroker(ABC):
    initial_equity: float

    @abstractmethod
    async def initialize(self, watchlist: list[str]) -> None:
        ...

    @abstractmethod
    async def ensure_instrument(self, ticker: str) -> None:
        ...

    @abstractmethod
    async def get_portfolio_summary(
        self, prices: dict[str, float] | None = None
    ) -> tuple[float, dict[str, int]]:
        ...

    @abstractmethod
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
        ...
