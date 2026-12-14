import json
import re
import time
from openai import AsyncOpenAI
from config import settings
from core.storage import AgentStorage
from models import MacroSnapshot, NewsSignal, RawEvent, TickerDynamicState, TradeDecision


class LLMPausedError(RuntimeError):
    pass


class LLMBudgetExceededError(RuntimeError):
    pass


class LLMAnalyzer:
    """Двухконтурный LLM-анализатор (AITUNNEL) с жёсткой паузой, батчингом и лимитом токенов."""

    def __init__(self, storage: AgentStorage | None = None):
        self.storage = storage
        self.client = AsyncOpenAI(
            api_key=settings.llm_api_key or "not-set",
            base_url=settings.llm_base_url,
        )
        self._last_budget_log: float = 0.0

    @staticmethod
    def _extract_json(raw: str) -> str:
        text = (raw or "").strip()
        fenced = re.search(r"```(?:json)?\s*([\{\[].*?[\}\]])\s*```", text, flags=re.DOTALL)
        if fenced:
            return fenced.group(1)
        obj_start, obj_end = text.find("{"), text.rfind("}")
        arr_start, arr_end = text.find("["), text.rfind("]")
        if arr_start != -1 and (obj_start == -1 or arr_start < obj_start) and arr_end > arr_start:
            return text[arr_start : arr_end + 1]
        if obj_start != -1 and obj_end > obj_start:
            return text[obj_start : obj_end + 1]
        return text

    async def _check_guard(self, tier: str) -> None:
        if tier == "health" or not self.storage:
            return
        control = await self.storage.get_control()
        if control.kill_switch or control.mode == "PAUSED":
            raise LLMPausedError("Агент на паузе или включён KILL-SWITCH: запросы к LLM остановлены")

        usage = await self.storage.get_llm_usage_today()
        if usage["tokens_last_hour"] >= control.max_tokens_per_hour:
            now = time.monotonic()
            if now - self._last_budget_log > 300:
                print(
                    f"[LLM BUDGET] Часовой лимит токенов исчерпан "
                    f"({usage['tokens_last_hour']}/{control.max_tokens_per_hour})"
                )
                self._last_budget_log = now
            raise LLMBudgetExceededError(
                f"Исчерпан часовой лимит токенов ({usage['tokens_last_hour']}/{control.max_tokens_per_hour})"
            )
        if usage["total_tokens"] >= control.max_tokens_per_day:
            now = time.monotonic()
            if now - self._last_budget_log > 300:
                print(
                    f"[LLM BUDGET] Дневной лимит токенов исчерпан "
                    f"({usage['total_tokens']}/{control.max_tokens_per_day})"
                )
                self._last_budget_log = now
            raise LLMBudgetExceededError(
                f"Исчерпан дневной лимит токенов ({usage['total_tokens']}/{control.max_tokens_per_day})"
            )

    async def _complete_json(
        self,
        model: str,
        prompt: str,
        temperature: float,
        tier: str = "tier1",
        max_tokens: int = 260,
    ) -> str:
        await self._check_guard(tier)

        kwargs = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
        }
        lowered = model.lower()
        if "reasoner" not in lowered and "o1" not in lowered and "o3" not in lowered:
            kwargs["temperature"] = temperature

        t0 = time.perf_counter()
        resp = await self.client.chat.completions.create(**kwargs)
        latency_ms = int((time.perf_counter() - t0) * 1000)

        usage = getattr(resp, "usage", None)
        if self.storage:
            await self.storage.record_llm_usage(
                tier=tier,
                model=model,
                prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                latency_ms=latency_ms,
            )

        content = resp.choices[0].message.content or ""
        return self._extract_json(content)

    async def list_available_models(self) -> list[str]:
        if not settings.llm_api_key:
            return []
        try:
            res = await self.client.models.list()
            return sorted(m.id for m in res.data if getattr(m, "id", None))
        except Exception:
            return []

    async def score_events_batch(
        self,
        events: list[RawEvent],
        active_tickers: list[str],
        model: str | None = None,
    ) -> list[NewsSignal]:
        """Оценивает пачку до 10 новостей ОДНИМ компактным запросом к Tier-1 LLM."""
        if not settings.llm_api_key or not events:
            return []

        chosen_model = model or settings.fast_model
        lines = []
        for idx, ev in enumerate(events):
            title = (ev.title or "").replace("\n", " ").strip()[:110]
            snippet = (ev.text or "").replace("\n", " ").strip()[:130]
            if snippet.startswith(title[:40]):
                body = snippet
            else:
                body = f"{title}. {snippet}" if snippet else title
            cand = ",".join(ev.candidate_tickers) if ev.candidate_tickers else "MACRO"
            lines.append(f"{idx}|[{ev.source}|{cand}] {body[:170]}")

        prompt = (
            f"Аналитик MOEX. Активные тикеры: {','.join(active_tickers)}.\n"
            "Оцени новости. Пропусти шум/бытовые/слабые (imp<0.35).\n"
            "Новости:\n" + "\n".join(lines) + "\n"
            'Верни СТРОГО JSON-массив только значимых: '
            '[{"i":int,"s":"суть <=12 слов","t":["SBER"],"m":false,"sent":-1..1,"imp":0.35..1,"hl":120}] '
            "или [] если всё шум."
        )

        try:
            raw_json = await self._complete_json(
                chosen_model, prompt, temperature=0.1, tier="tier1", max_tokens=280
            )
            items = json.loads(raw_json)
            if isinstance(items, dict):
                items = items.get("items") or items.get("signals") or [items]
            if not isinstance(items, list):
                return []

            signals: list[NewsSignal] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                idx = int(item.get("i", -1))
                if idx < 0 or idx >= len(events):
                    continue
                imp = float(item.get("imp", item.get("impact", 0.0)))
                if imp < 0.35:
                    continue
                ev = events[idx]
                raw_tickers = item.get("t", item.get("tickers", [])) or []
                valid_tickers = [t for t in raw_tickers if t in active_tickers]
                is_macro = bool(item.get("m", item.get("is_macro", False)))
                if not valid_tickers and not is_macro:
                    continue
                signals.append(
                    NewsSignal(
                        uid=ev.uid,
                        source=ev.source,
                        trust_tier=ev.trust_tier,
                        summary=str(item.get("s", item.get("summary", ev.title[:100]))),
                        tickers=valid_tickers,
                        is_macro=is_macro,
                        sentiment=max(-1.0, min(1.0, float(item.get("sent", item.get("sentiment", 0.0))))),
                        impact=max(0.0, min(1.0, imp)),
                        half_life_minutes=max(15, min(10080, int(item.get("hl", item.get("half_life_minutes", 120))))),
                        published_at=ev.published_at,
                    )
                )
            return signals
        except (LLMPausedError, LLMBudgetExceededError):
            return []
        except Exception as e:
            print(f"[LLM Tier-1 Batch Error] {e}")
            return []

    async def score_event(
        self, event: RawEvent, active_tickers: list[str], model: str | None = None
    ) -> NewsSignal | None:
        res = await self.score_events_batch([event], active_tickers, model=model)
        return res[0] if res else None

    async def decide_trade(
        self,
        state: TickerDynamicState,
        macro: MacroSnapshot,
        current_qty: int,
        model: str | None = None,
    ) -> TradeDecision:
        if not settings.llm_api_key:
            return TradeDecision(
                ticker=state.ticker,
                action="HOLD",
                confidence=0.0,
                target_position_pct=0.0,
                reasoning="Не задан LLM_API_KEY (AITunnel) в .env",
            )

        chosen_model = model or settings.smart_model
        snap = state.last_snapshot
        recent_news = [
            f"- ({s.sentiment:+.1f}/{s.impact:.1f}) {s.summary[:90]}"
            for s in state.active_signals[-4:]
        ]

        prompt = (
            f"Управляющий MOEX. Тикер {state.ticker}: цена {snap.price:.2f} ({snap.change_pct:+.1f}%), "
            f"спред {snap.spread_pct:.2f}%, RSI {snap.rsi_14}, об. x{snap.volume_anomaly}, поз. {current_qty} шт.\n"
            f"Макро: IMOEX {macro.imoex_value} ({macro.imoex_change_pct:+.1f}%), "
            f"CNY {macro.cny_rub}, RVI {macro.rvi_index}, mScore {state.macro_score:+.2f}, nScore {state.news_score:+.2f}.\n"
            f"Новости:\n" + ("\n".join(recent_news) if recent_news else "нет") + "\n"
            "Не покупай при RSI>75. При сомнениях HOLD.\n"
            f'СТРОГО JSON: {{"ticker":"{state.ticker}","action":"BUY|SELL|HOLD","confidence":0..1,'
            '"target_position_pct":0..0.15,"stop_loss_pct":0.03,"take_profit_pct":0.06,"reasoning":"<=20 слов"}'
        )

        try:
            raw_json = await self._complete_json(
                chosen_model, prompt, temperature=0.2, tier="tier2", max_tokens=220
            )
            return TradeDecision.model_validate_json(raw_json)
        except (LLMPausedError, LLMBudgetExceededError) as e:
            return TradeDecision(
                ticker=state.ticker,
                action="HOLD",
                confidence=0.0,
                target_position_pct=0.0,
                reasoning=str(e),
            )
        except Exception as e:
            return TradeDecision(
                ticker=state.ticker,
                action="HOLD",
                confidence=0.0,
                target_position_pct=0.0,
                reasoning=f"Ошибка LLM Tier-2 ({chosen_model}): {e}",
            )
