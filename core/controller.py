import json
import time
from pathlib import Path
import aiohttp
import feedparser
from broker.base import BaseBroker
from broker.tinvest_broker import TInvestBroker
from collectors.moex import BROWSER_HEADERS, MoexCollector
from collectors.telegram import TelegramCollector
from config import settings
from core.analyzer import LLMAnalyzer
from core.risk_manager import RiskManager
from core.state_engine import DynamicStateEngine
from core.storage import AgentStorage
from core.stream_router import StreamRouter
from models import MacroSnapshot, TradeDecision


class AgentController:
    """Связывает торговый движок с веб-дашбордом для ручных команд, синхронизации и диагностики."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        moex: MoexCollector,
        engine: DynamicStateEngine,
        router: StreamRouter,
        analyzer: LLMAnalyzer,
        risk: RiskManager,
        broker: BaseBroker,
        storage: AgentStorage,
    ):
        self.session = session
        self.moex = moex
        self.engine = engine
        self.router = router
        self.analyzer = analyzer
        self.risk = risk
        self.broker = broker
        self.storage = storage
        self.last_macro: MacroSnapshot = MacroSnapshot()
        self.last_prices: dict[str, float] = {}
        self._last_decision_ts: dict[str, float] = {}

    async def sync_market_once(self) -> tuple[float, float, dict[str, int]]:
        control = await self.storage.get_control()
        active_tickers = self.router.get_active_tickers()

        self.last_macro = await self.moex.fetch_macro(self.session)
        await self.storage.save_macro(self.last_macro)

        prices: dict[str, float] = {}
        for ticker in active_tickers:
            snap = await self.moex.fetch_snapshot(self.session, ticker)
            if snap:
                self.engine.update_market(snap)
                prices[ticker] = snap.price
        self.last_prices = prices

        equity, positions = await self.broker.get_portfolio_summary(prices)
        daily_pnl_pct = (
            (equity - self.broker.initial_equity) / self.broker.initial_equity
            if self.broker.initial_equity > 0
            else 0.0
        )
        await self.storage.record_equity(equity, daily_pnl_pct, control.mode)

        for ticker in active_tickers:
            state = self.engine.recompute(ticker)
            if state.last_snapshot:
                await self.storage.save_radar_state(
                    state, positions.get(ticker, 0), sector=self.router.get_sector(ticker)
                )
        return equity, daily_pnl_pct, positions

    async def evaluate_ticker(self, ticker: str, force: bool = False) -> dict:
        ticker = ticker.upper().strip()
        control = await self.storage.get_control()

        # В режиме PAUSED или KILL-SWITCH полностью отключаем LLM
        if control.kill_switch or control.mode == "PAUSED":
            return {
                "status": "PAUSED",
                "message": "Агент на паузе (PAUSED / KILL-SWITCH): запросы к LLM отключены",
            }

        now_mono = time.monotonic()
        if not force:
            last_ts = self._last_decision_ts.get(ticker, 0.0)
            if (now_mono - last_ts) < settings.decision_cooldown_sec:
                return {"status": "COOLDOWN", "message": f"Кулдаун Tier-2 для {ticker}"}

        snap = await self.moex.fetch_snapshot(self.session, ticker)
        if snap:
            self.engine.update_market(snap)
            self.last_prices[ticker] = snap.price

        state = self.engine.recompute(ticker)
        if not state.last_snapshot:
            return {"status": "ERROR", "message": f"Нет рыночных данных MOEX по {ticker}"}

        equity, positions = await self.broker.get_portfolio_summary(self.last_prices)
        daily_pnl_pct = (
            (equity - self.broker.initial_equity) / self.broker.initial_equity
            if self.broker.initial_equity > 0
            else 0.0
        )

        self._last_decision_ts[ticker] = now_mono
        decision = await self.analyzer.decide_trade(
            state, self.last_macro, positions.get(ticker, 0), model=control.smart_model
        )
        allowed, reason = self.risk.validate(decision, state.last_snapshot, daily_pnl_pct, control)

        if allowed:
            exec_log = await self.broker.execute(
                ticker=ticker,
                action=decision.action,
                price=state.last_snapshot.price,
                target_pct=decision.target_position_pct,
                stop_loss_pct=decision.stop_loss_pct,
                take_profit_pct=decision.take_profit_pct,
                prices=self.last_prices,
            )
            await self.storage.save_decision(
                decision, "EXEC", reason, exec_log, state.last_snapshot.price
            )
            await self.sync_market_once()
            return {"status": "EXEC", "decision": decision.model_dump(), "log": exec_log}

        await self.storage.save_decision(decision, "SKIP", reason, "", state.last_snapshot.price)
        return {"status": "SKIP", "decision": decision.model_dump(), "reason": reason}

    async def manual_trade(self, ticker: str, action: str, target_pct: float) -> dict:
        ticker = ticker.upper().strip()
        control = await self.storage.get_control()
        if control.kill_switch:
            return {"status": "BLOCKED", "message": "Сначала снимите KILL-SWITCH"}

        snap = await self.moex.fetch_snapshot(self.session, ticker)
        if not snap:
            return {"status": "ERROR", "message": f"Не удалось получить цену MOEX для {ticker}"}
        self.last_prices[ticker] = snap.price

        exec_log = await self.broker.execute(
            ticker=ticker,
            action=action,
            price=snap.price,
            target_pct=min(target_pct, control.max_position_pct),
            prices=self.last_prices,
        )
        decision = TradeDecision(
            ticker=ticker,
            action=action,
            confidence=1.0,
            target_position_pct=min(target_pct, control.max_position_pct),
            reasoning="Ручная заявка из веб-дашборда",
        )
        await self.storage.save_decision(decision, "EXEC", "Manual override", exec_log, snap.price)
        await self.sync_market_once()
        return {"status": "EXEC", "log": exec_log}

    async def run_health_check(self) -> list[dict]:
        results: list[dict] = []
        control = await self.storage.get_control()

        # 1. MOEX ISS
        t0 = time.perf_counter()
        snap = await self.moex.fetch_snapshot(self.session, "SBER")
        macro = await self.moex.fetch_macro(self.session)
        ms = int((time.perf_counter() - t0) * 1000)
        if snap and macro.imoex_value:
            results.append({
                "service": "MOEX ISS API",
                "status": "OK",
                "latency_ms": ms,
                "details": f"SBER {snap.price:.2f} ₽ | IMOEX {macro.imoex_value:.1f} | CNY {macro.cny_rub}",
            })
        else:
            results.append({
                "service": "MOEX ISS API",
                "status": "FAIL",
                "latency_ms": ms,
                "details": "Нет ответа от iss.moex.com",
            })

        # 2. Broker / T-Invest
        if settings.broker_type == "tinvest":
            t0 = time.perf_counter()
            try:
                equity, pos = await self.broker.get_portfolio_summary(self.last_prices)
                ms = int((time.perf_counter() - t0) * 1000)
                mode = "SANDBOX" if settings.tinvest_sandbox else "PROD"
                results.append({
                    "service": "Т-Инвестиции API",
                    "status": "OK",
                    "latency_ms": ms,
                    "details": f"{mode} | баланс {equity:,.0f} ₽ | позиций: {len(pos)}",
                })
            except Exception as e:
                results.append({
                    "service": "Т-Инвестиции API",
                    "status": "FAIL",
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "details": str(e)[:140],
                })
        else:
            equity, _ = await self.broker.get_portfolio_summary(self.last_prices)
            results.append({
                "service": "Брокер (Paper)",
                "status": "OK",
                "latency_ms": 0,
                "details": f"Виртуальный счёт: {equity:,.0f} ₽",
            })

        # 3. AITunnel LLM (Fast + Smart)
        if not settings.llm_api_key:
            results.append({
                "service": "AITunnel LLM",
                "status": "FAIL",
                "latency_ms": 0,
                "details": "Не задан LLM_API_KEY в .env",
            })
        else:
            for label, model in [
                ("AITunnel Tier-1 (Fast)", control.fast_model),
                ("AITunnel Tier-2 (Smart)", control.smart_model),
            ]:
                t0 = time.perf_counter()
                try:
                    raw = await self.analyzer._complete_json(
                        model, 'Верни строго JSON: {"ok": true}', temperature=0.0, tier="health"
                    )
                    ok = json.loads(raw).get("ok") is True
                    results.append({
                        "service": label,
                        "status": "OK" if ok else "WARN",
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                        "details": f"Модель: {model}",
                    })
                except Exception as e:
                    results.append({
                        "service": label,
                        "status": "FAIL",
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                        "details": f"{model}: {str(e)[:120]}",
                    })

        # 4. RSS Feeds
        feeds = self.router.get_active_rss_feeds()
        ok_cnt = 0
        t0 = time.perf_counter()
        for f in feeds:
            try:
                async with self.session.get(
                    f["url"], headers=BROWSER_HEADERS, timeout=aiohttp.ClientTimeout(total=8)
                ) as resp:
                    if resp.status == 200 and feedparser.parse(await resp.text()).entries:
                        ok_cnt += 1
            except Exception:
                pass
        results.append({
            "service": "Российские RSS",
            "status": "OK" if ok_cnt == len(feeds) else ("WARN" if ok_cnt > 0 else "FAIL"),
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "details": f"Доступно лент: {ok_cnt} из {len(feeds)}",
        })

        # 5. Telegram (публичные каналы t.me/s/ или Telethon)
        tg_channels = self.router.get_active_tg_channels()
        sess = Path(f"{settings.tg_session_name}.session")
        if settings.tg_api_id and settings.tg_api_hash and sess.exists():
            results.append({
                "service": "Telegram (Telethon)",
                "status": "OK",
                "latency_ms": 0,
                "details": f"Сессия активна | каналов: {len(tg_channels)}",
            })
        elif not tg_channels:
            results.append({
                "service": "Telegram (Web t.me/s)",
                "status": "SKIP",
                "latency_ms": 0,
                "details": "Нет активных каналов в профилях",
            })
        else:
            sample_ch = tg_channels[0]
            t0 = time.perf_counter()
            try:
                posts = await TelegramCollector.fetch_channel_posts(self.session, sample_ch)
                ms = int((time.perf_counter() - t0) * 1000)
                if posts:
                    results.append({
                        "service": "Telegram (Web t.me/s)",
                        "status": "OK",
                        "latency_ms": ms,
                        "details": f"Публичный режим (без API) | @{sample_ch}: {len(posts)} постов | всего каналов: {len(tg_channels)}",
                    })
                else:
                    results.append({
                        "service": "Telegram (Web t.me/s)",
                        "status": "WARN",
                        "latency_ms": ms,
                        "details": f"Страница @{sample_ch} открылась, но посты не распознаны",
                    })
            except Exception as e:
                results.append({
                    "service": "Telegram (Web t.me/s)",
                    "status": "FAIL",
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "details": f"Не удалось открыть t.me/s/{sample_ch}: {str(e)[:100]}",
                })

        # 6. X.com (отключён)
        results.append({
            "service": "X.com",
            "status": "SKIP",
            "latency_ms": 0,
            "details": "Отключён в конфигурации (X_ENABLED=false)",
        })

        return results
