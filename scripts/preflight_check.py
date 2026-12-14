import asyncio
import aiohttp
from broker.paper_broker import PaperBroker
from broker.tinvest_broker import TInvestBroker
from collectors.moex import MoexCollector
from config import settings
from core.analyzer import LLMAnalyzer
from core.controller import AgentController
from core.risk_manager import RiskManager
from core.state_engine import DynamicStateEngine
from core.storage import AgentStorage
from core.stream_router import StreamRouter


async def run_all() -> None:
    print("=== MOEX AI Terminal — Pre-flight Check (РФ-хостинг + AITunnel) ===")
    storage = AgentStorage()
    await storage.init()
    router = StreamRouter(storage)
    await router.initialize()
    active = router.get_active_tickers()

    try:
        async with aiohttp.ClientSession() as session:
            broker = TInvestBroker(session) if settings.broker_type == "tinvest" else PaperBroker()
            if settings.broker_type == "tinvest" and settings.tinvest_token:
                try:
                    await broker.initialize(active[:2])
                except Exception as e:
                    print(f"[FAIL] T-Invest Init          | {e}")
            controller = AgentController(
                session=session,
                moex=MoexCollector(),
                engine=DynamicStateEngine(active),
                router=router,
                analyzer=LLMAnalyzer(storage),
                risk=RiskManager(),
                broker=broker,
                storage=storage,
            )
            checks = await controller.run_health_check()
            for c in checks:
                lat = f" ({c['latency_ms']} мс)" if c["latency_ms"] else ""
                print(f"[{c['status']:^4}] {c['service']:<24} | {c['details']}{lat}")
    finally:
        await storage.close()


if __name__ == "__main__":
    asyncio.run(run_all())
