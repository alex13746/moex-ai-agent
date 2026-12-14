import asyncio
import aiohttp
import uvicorn
from broker.base import BaseBroker
from broker.paper_broker import PaperBroker
from broker.tinvest_broker import TInvestBroker
from collectors.moex import MoexCollector
from collectors.news_rss import RssNewsCollector
from collectors.telegram import TelegramCollector
from config import settings
from core.analyzer import LLMAnalyzer
from core.controller import AgentController
from core.risk_manager import RiskManager
from core.state_engine import DynamicStateEngine
from core.storage import AgentStorage
from core.stream_router import StreamRouter
from models import RawEvent
from web.app import create_app


def build_broker(session: aiohttp.ClientSession) -> BaseBroker:
    if settings.broker_type == "tinvest":
        return TInvestBroker(session)
    return PaperBroker(initial_cash=float(settings.tinvest_sandbox_initial_rub))


async def news_worker(
    queue: asyncio.Queue[RawEvent],
    analyzer: LLMAnalyzer,
    engine: DynamicStateEngine,
    router: StreamRouter,
    storage: AgentStorage,
    dirty_tickers: set[str],
) -> None:
    while True:
        event = await queue.get()
        try:
            control = await storage.get_control()
            active_tickers = router.get_active_tickers()
            signal = await analyzer.score_event(event, active_tickers, model=control.fast_model)
            if signal:
                affected = engine.add_signal(signal)
                dirty_tickers.update(affected)
                await storage.save_signal(signal)
                print(
                    f"[SIGNAL] {signal.source} ({signal.trust_tier}) | "
                    f"{signal.tickers or ['MACRO']} | sent={signal.sentiment:+.2f} "
                    f"imp={signal.impact:.2f} | {signal.summary}"
                )
        finally:
            queue.task_done()


async def market_and_decision_loop(
    controller: AgentController,
    dirty_tickers: set[str],
) -> None:
    while True:
        await controller.sync_market_once()

        for ticker in controller.router.get_active_tickers():
            st = controller.engine.states.get(ticker)
            if st and st.last_snapshot and st.last_snapshot.volume_anomaly >= 2.5:
                dirty_tickers.add(ticker)

        to_evaluate = [
            t for t in list(dirty_tickers) if t in controller.router.get_active_tickers()
        ]
        dirty_tickers.clear()

        for ticker in to_evaluate:
            res = await controller.evaluate_ticker(ticker, force=False)
            if res.get("status") == "EXEC":
                print(f"[EXEC] {res['log']}")
            elif res.get("status") == "SKIP":
                print(f"[SKIP] {ticker}: {res.get('reason')}")

        await asyncio.sleep(settings.market_poll_sec)


async def run_web_server(controller: AgentController) -> None:
    if not settings.dashboard_enabled:
        return
    app = create_app(controller)
    config = uvicorn.Config(
        app,
        host=settings.dashboard_host,
        port=settings.dashboard_port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    print(f"[WEB] Дашборд запущен: http://{settings.dashboard_host}:{settings.dashboard_port}")
    await server.serve()


async def main() -> None:
    storage = AgentStorage()
    await storage.init()

    router = StreamRouter(storage)
    await router.initialize()
    active_tickers = router.get_active_tickers()

    raw_queue: asyncio.Queue[RawEvent] = asyncio.Queue(maxsize=500)
    dirty_tickers: set[str] = set()

    moex = MoexCollector()
    rss = RssNewsCollector(router)
    tg = TelegramCollector(router)

    engine = DynamicStateEngine(active_tickers)
    analyzer = LLMAnalyzer(storage)
    risk = RiskManager()

    try:
        async with aiohttp.ClientSession() as session:
            broker = build_broker(session)
            await broker.initialize(active_tickers)

            controller = AgentController(
                session=session,
                moex=moex,
                engine=engine,
                router=router,
                analyzer=analyzer,
                risk=risk,
                broker=broker,
                storage=storage,
            )

            await asyncio.gather(
                run_web_server(controller),
                rss.run(session, raw_queue),
                tg.run(session, raw_queue),
                news_worker(raw_queue, analyzer, engine, router, storage, dirty_tickers),
                market_and_decision_loop(controller, dirty_tickers),
            )
    finally:
        await storage.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[AGENT] Остановлен пользователем.")
