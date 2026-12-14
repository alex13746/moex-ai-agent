import ssl
import uuid
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import aiohttp
from broker.base import BaseBroker
from config import settings


@dataclass
class InstrumentMeta:
    ticker: str
    uid: str
    lot: int
    min_price_increment: Decimal


class TInvestBroker(BaseBroker):
    PROD_BASE = "https://invest-public-api.tbank.ru/rest"
    SANDBOX_BASE = "https://sandbox-invest-public-api.tbank.ru/rest"
    PREFIX = "tinkoff.public.invest.api.contract.v1"

    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self.sandbox = settings.tinvest_sandbox
        self.base_url = self.SANDBOX_BASE if self.sandbox else self.PROD_BASE
        self.account_id: str = settings.tinvest_account_id
        self.initial_equity: float = float(settings.tinvest_sandbox_initial_rub)
        self._instruments: dict[str, InstrumentMeta] = {}

        ca_path = Path(settings.tinvest_ca_bundle)
        if ca_path.exists():
            self.ssl_ctx = ssl.create_default_context(cafile=str(ca_path))
        else:
            self.ssl_ctx = ssl.create_default_context()

        self.headers = {
            "Authorization": f"Bearer {settings.tinvest_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    @staticmethod
    def _from_quotation(q: dict | None) -> Decimal:
        if not q:
            return Decimal("0")
        units = Decimal(str(q.get("units", 0)))
        nano = Decimal(str(q.get("nano", 0))) / Decimal("1000000000")
        return units + nano

    @staticmethod
    def _to_quotation(value: Decimal, step: Decimal) -> dict:
        quantized = (value / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step
        units = int(quantized)
        nano = int((quantized - Decimal(units)) * Decimal("1000000000"))
        return {"units": str(units), "nano": nano}

    async def _post(self, service: str, method: str, payload: dict) -> dict:
        url = f"{self.base_url}/{self.PREFIX}.{service}/{method}"
        async with self.session.post(
            url,
            headers=self.headers,
            json=payload,
            ssl=self.ssl_ctx,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            data = await resp.json()
            if resp.status != 200:
                raise RuntimeError(f"T-Invest API {resp.status} ({service}/{method}): {data}")
            return data

    async def ensure_instrument(self, ticker: str) -> None:
        if ticker in self._instruments:
            return
        try:
            res = await self._post(
                "InstrumentsService",
                "ShareBy",
                {"idType": "INSTRUMENT_ID_TYPE_TICKER", "classCode": "TQBR", "id": ticker},
            )
            inst = res["instrument"]
            self._instruments[ticker] = InstrumentMeta(
                ticker=ticker,
                uid=inst["uid"],
                lot=int(inst["lot"]),
                min_price_increment=self._from_quotation(inst.get("minPriceIncrement"))
                or Decimal("0.01"),
            )
        except Exception as e:
            print(f"[T-INVEST] Не удалось загрузить метаданные для {ticker}: {e}")

    async def initialize(self, watchlist: list[str]) -> None:
        if not settings.tinvest_token:
            raise RuntimeError("Не задан TINVEST_TOKEN в .env")

        if not self.account_id:
            accounts = (await self._post("UsersService", "GetAccounts", {})).get("accounts", [])
            if accounts:
                self.account_id = accounts[0]["id"]
            elif self.sandbox:
                res = await self._post(
                    "SandboxService", "OpenSandboxAccount", {"name": "AI_MOEX_Agent"}
                )
                self.account_id = res["accountId"]
                await self._post(
                    "SandboxService",
                    "SandboxPayIn",
                    {
                        "accountId": self.account_id,
                        "amount": {
                            "currency": "rub",
                            "units": str(settings.tinvest_sandbox_initial_rub),
                            "nano": 0,
                        },
                    },
                )
                print(f"[T-INVEST] Создан и пополнен Sandbox-счёт: {self.account_id}")
            else:
                raise RuntimeError("Не найдено брокерских счетов. Укажите TINVEST_ACCOUNT_ID в .env")

        for ticker in watchlist:
            await self.ensure_instrument(ticker)

        equity, _ = await self.get_portfolio_summary()
        if equity > 0:
            self.initial_equity = equity
        mode = "SANDBOX" if self.sandbox else "PROD"
        print(f"[T-INVEST] Готов ({mode}) | Счёт: {self.account_id} | Капитал: {equity:,.2f} ₽")

    async def get_portfolio_summary(
        self, prices: dict[str, float] | None = None
    ) -> tuple[float, dict[str, int]]:
        data = await self._post(
            "OperationsService",
            "GetPortfolio",
            {"accountId": self.account_id, "currency": "RUB"},
        )
        total_equity = float(self._from_quotation(data.get("totalAmountPortfolio")))
        uid_to_ticker = {m.uid: m.ticker for m in self._instruments.values()}

        positions: dict[str, int] = {}
        for pos in data.get("positions", []):
            ticker = uid_to_ticker.get(pos.get("instrumentUid"))
            if ticker:
                qty = int(self._from_quotation(pos.get("quantity")))
                if qty != 0:
                    positions[ticker] = qty
        return total_equity, positions

    async def place_stop_protection(
        self,
        meta: InstrumentMeta,
        lots: int,
        entry_price: float,
        stop_loss_pct: float,
        take_profit_pct: float,
    ) -> None:
        entry = Decimal(str(entry_price))
        sl_price = entry * (Decimal("1") - Decimal(str(stop_loss_pct)))
        tp_price = entry * (Decimal("1") + Decimal(str(take_profit_pct)))

        for stop_type, trigger_price in [
            ("STOP_ORDER_TYPE_STOP_LOSS", sl_price),
            ("STOP_ORDER_TYPE_TAKE_PROFIT", tp_price),
        ]:
            try:
                await self._post(
                    "StopOrdersService",
                    "PostStopOrder",
                    {
                        "quantity": str(lots),
                        "stopPrice": self._to_quotation(trigger_price, meta.min_price_increment),
                        "direction": "STOP_ORDER_DIRECTION_SELL",
                        "accountId": self.account_id,
                        "expirationType": "STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_CANCEL",
                        "stopOrderType": stop_type,
                        "exchangeOrderType": "EXCHANGE_ORDER_TYPE_MARKET",
                        "instrumentId": meta.uid,
                        "orderId": str(uuid.uuid4()),
                    },
                )
            except Exception as e:
                print(f"[T-INVEST] Предупреждение: не выставлен {stop_type} для {meta.ticker}: {e}")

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
        await self.ensure_instrument(ticker)
        meta = self._instruments.get(ticker)
        if not meta:
            return f"Метаданные по {ticker} не загружены"

        total_equity, positions = await self.get_portfolio_summary()
        current_shares = positions.get(ticker, 0)
        lot_cost = price * meta.lot

        if action == "BUY":
            target_value = total_equity * target_pct
            current_value = current_shares * price
            budget_to_add = max(0.0, target_value - current_value)
            lots_to_buy = int(budget_to_add // lot_cost)
            if lots_to_buy <= 0:
                return f"Позиция по {ticker} уже набрана или не хватает бюджета на 1 лот ({lot_cost:.0f} ₽)"

            res = await self._post(
                "OrdersService",
                "PostOrder",
                {
                    "instrumentId": meta.uid,
                    "quantity": str(lots_to_buy),
                    "direction": "ORDER_DIRECTION_BUY",
                    "accountId": self.account_id,
                    "orderType": "ORDER_TYPE_MARKET",
                    "orderId": str(uuid.uuid4()),
                },
            )
            exec_price = float(self._from_quotation(res.get("executedOrderPrice"))) or price
            await self.place_stop_protection(
                meta, lots_to_buy, exec_price, stop_loss_pct, take_profit_pct
            )
            return (
                f"T-INVEST BUY {ticker}: {lots_to_buy} лот. "
                f"({lots_to_buy * meta.lot} шт.) по ~{exec_price:.2f} ₽ + SL/TP"
            )

        if action == "SELL" and current_shares >= meta.lot:
            lots_to_sell = current_shares // meta.lot
            res = await self._post(
                "OrdersService",
                "PostOrder",
                {
                    "instrumentId": meta.uid,
                    "quantity": str(lots_to_sell),
                    "direction": "ORDER_DIRECTION_SELL",
                    "accountId": self.account_id,
                    "orderType": "ORDER_TYPE_MARKET",
                    "orderId": str(uuid.uuid4()),
                },
            )
            exec_price = float(self._from_quotation(res.get("executedOrderPrice"))) or price
            return (
                f"T-INVEST SELL {ticker}: {lots_to_sell} лот. "
                f"({lots_to_sell * meta.lot} шт.) по ~{exec_price:.2f} ₽"
            )

        return f"Нет позиции в лотах для продажи {ticker}"
