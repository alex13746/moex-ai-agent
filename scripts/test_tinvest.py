import asyncio
import aiohttp
from broker.tinvest_broker import TInvestBroker


async def smoke_test() -> None:
    async with aiohttp.ClientSession() as session:
        broker = TInvestBroker(session)
        await broker.initialize(["SBER", "GAZP"])

        equity, positions = await broker.get_portfolio_summary()
        print(f"Портфель до сделки: {equity:,.2f} ₽ | Позиции: {positions}")

        result = await broker.execute("SBER", "BUY", price=300.0, target_pct=0.05)
        print("Результат:", result)

        equity_after, positions_after = await broker.get_portfolio_summary()
        print(f"Портфель после сделки: {equity_after:,.2f} ₽ | Позиции: {positions_after}")


if __name__ == "__main__":
    asyncio.run(smoke_test())
