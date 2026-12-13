import asyncio
import aiohttp
from broker.base import BaseBroker
from broker.paper_broker import PaperBroker
from broker.tinvest_broker import TInvestBroker
from collectors.moex import MoexCollector
from collectors.news_rss import RssNewsCollector
from collectors.telegram import TelegramCollector
from collectors.x_com import XComCollector
from config import settings
from core.analyzer import LLMAnalyzer
from core.risk_manager import RiskManager
from core.state_engine import DynamicStateEngine
from models import MacroSnapshot, RawEvent


def build_broker(session: aiohttp.ClientSession) -> BaseBroker:
    if settings.broker_type == "tinvest":
        return TInvestBroker(session)
    return PaperBroker(initial_cash=float(settings.tinvest_sandbox_initial_rub))


async def news_worker(
    queue: asyncio.Queue[RawEvent],
    analyzer: LLMAnalyzer,
    engine: DynamicStateEngine,
    dirty_tickers: set[str],
) -> None:
    """Обрабатывает поток событий от RSS, Telegram и X.com через Tier-1 LLM."""
    while True:
        event = await queue.get()
        try:
            signal = await analyzer.score_event(event)
            if signal:
                affected = engine.add_signal(signal)
                dirty_tickers.update(affected)
                print(
                    f"[SIGNAL] {signal.source} | {signal.tickers or ['MACRO']} | "
                    f"sent={signal.sentiment:+.2f} imp={signal.impact:.2f} | {signal.summary}"
                )
        finally:
            queue.task_done()


async def market_and_decision_loop(
    session: aiohttp.ClientSession,
    moex: MoexCollector,
    engine: DynamicStateEngine,
    analyzer: LLMAnalyzer,
    risk: RiskManager,
    broker: BaseBroker,
    dirty_tickers: set[str],
) -> None:
    """Обновляет котировки/макро и вызывает Tier-2 LLM только при значимых изменениях."""
    macro = MacroSnapshot()
    while True:
        macro = await moex.fetch_macro(session)
        prices: dict[str, float] = {}

        for ticker in settings.watchlist:
            snap = await moex.fetch_snapshot(session, ticker)
            if snap:
                engine.update_market(snap)
                prices[ticker] = snap.price
                if snap.volume_anomaly >= 2.5:
                    dirty_tickers.add(ticker)

        equity, positions = await broker.get_portfolio_summary(prices)
        daily_pnl_pct = (
            (equity - broker.initial_equity) / broker.initial_equity
            if broker.initial_equity > 0
            else 0.0
        )

        to_evaluate = list(dirty_tickers)
        dirty_tickers.clear()

        for ticker in to_evaluate:
            state = engine.recompute(ticker)
            if not state.last_snapshot:
                continue

            current_qty = positions.get(ticker, 0)
            decision = await analyzer.decide_trade(state, macro, current_qty)
            allowed, reason = risk.validate(decision, state.last_snapshot, daily_pnl_pct)

            if allowed:
                log = await broker.execute(
                    ticker=ticker,
                    action=decision.action,
                    price=state.last_snapshot.price,
                    target_pct=decision.target_position_pct,
                    stop_loss_pct=decision.stop_loss_pct,
                    take_profit_pct=decision.take_profit_pct,
                    prices=prices,
                )
                print(f"[EXEC] {log} | conf={decision.confidence:.2f} | {decision.reasoning}")
            else:
                print(
                    f"[SKIP] {ticker}: action={decision.action} ({reason}) | "
                    f"news={state.news_score:+.2f} macro={state.macro_score:+.2f}"
                )

        await asyncio.sleep(settings.market_poll_sec)


async def main() -> None:
    raw_queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=500)
    dirty_tickers: set[str] = set()

    moex = MoexCollector()
    rss = RssNewsCollector()
    tg = TelegramCollector()
    xcom = XComCollector()

    engine = DynamicStateEngine(settings.watchlist)
    analyzer = LLMAnalyzer()
    risk = RiskManager()

    async with aiohttp.ClientSession() as session:
        broker = build_broker(session)
        await broker.initialize(settings.watchlist)

        await asyncio.gather(
            rss.run(session, raw_queue),
            xcom.run(session, raw_queue),
            tg.run(raw_queue),
            news_worker(raw_queue, analyzer, engine, dirty_tickers),
            market_and_decision_loop(
                session, moex, engine, analyzer, risk, broker, dirty_tickers
            ),
        )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[AGENT] Остановлен пользователем.")
