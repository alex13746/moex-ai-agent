import json
import re
import time
from openai import AsyncOpenAI
from config import settings
from core.storage import AgentStorage
from models import MacroSnapshot, NewsSignal, RawEvent, TickerDynamicState, TradeDecision


class LLMAnalyzer:
    """Двухконтурный LLM-анализатор, подключённый через AITUNNEL (https://api.aitunnel.ru/v1/)."""

    def __init__(self, storage: AgentStorage | None = None):
        self.storage = storage
        self.client = AsyncOpenAI(
            api_key=settings.llm_api_key or "not-set",
            base_url=settings.llm_base_url,
        )

    @staticmethod
    def _extract_json(raw: str) -> str:
        text = (raw or "").strip()
        fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
        if fenced:
            return fenced.group(1)
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            return text[start : end + 1]
        return text

    async def _complete_json(
        self, model: str, prompt: str, temperature: float, tier: str = "tier1"
    ) -> str:
        kwargs = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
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

    async def score_event(
        self, event: RawEvent, active_tickers: list[str], model: str | None = None
    ) -> NewsSignal | None:
        if not settings.llm_api_key:
            return None

        chosen_model = model or settings.fast_model
        prompt = f"""Ты аналитик российского фондового рынка (Мосбиржа / MOEX).
Оцени новость.
Источник: {event.source} (уровень доверия: {event.trust_tier})
Предполагаемые тикеры: {event.candidate_tickers}
Заголовок: {event.title}
Текст: {event.text}
Активные тикеры в портфеле: {active_tickers}

Учитывай уровень доверия: official_disclosure и official_issuer имеют максимальный вес;
telegram_aggregator без подтверждения оценивай осторожнее (меньше impact).

Верни СТРОГО JSON (без пояснений вокруг):
{{
  "summary": "краткая суть в 1 предложении на русском",
  "tickers": ["список реально затронутых тикеров из активных, или []"],
  "is_macro": true/false,
  "sentiment": float от -1.0 (сильный негатив) до 1.0 (сильный позитив),
  "impact": float от 0.0 (шум/кликбейт) до 1.0 (критически важно: дивиденды, отчёт, санкции, M&A),
  "half_life_minutes": int (15-60 для слухов, 180-720 для отчётов, 1440-4320 для ставки ЦБ/санкций)
}}"""

        try:
            raw_json = await self._complete_json(chosen_model, prompt, temperature=0.1, tier="tier1")
            data = json.loads(raw_json)
            if float(data.get("impact", 0.0)) < 0.15:
                return None

            valid_tickers = [t for t in data.get("tickers", []) if t in active_tickers]
            return NewsSignal(
                uid=event.uid,
                source=event.source,
                trust_tier=event.trust_tier,
                summary=data["summary"],
                tickers=valid_tickers,
                is_macro=bool(data.get("is_macro", False)),
                sentiment=max(-1.0, min(1.0, float(data["sentiment"]))),
                impact=max(0.0, min(1.0, float(data["impact"]))),
                half_life_minutes=max(15, min(10080, int(data.get("half_life_minutes", 120)))),
                published_at=event.published_at,
            )
        except Exception as e:
            print(f"[LLM Tier-1 Error] {e}")
            return None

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
            f"- [{s.source} | {s.trust_tier}] (sent={s.sentiment:+.2f}, imp={s.impact:.2f}): {s.summary}"
            for s in state.active_signals[-8:]
        ]

        prompt = f"""Ты риск-ориентированный портфельный управляющий на Мосбирже (MOEX).
Проанализируй динамическую картину по бумаге {state.ticker} и прими решение.

1. Рыночные данные по {state.ticker}:
- Цена: {snap.price:.2f} ₽ (изменение за день: {snap.change_pct:+.2f}%)
- Спред bid/offer: {snap.spread_pct:.3f}%
- 10m RSI(14): {snap.rsi_14} (выше 70 — перекупленность, ниже 30 — перепроданность)
- Аномалия объёма свечи: x{snap.volume_anomaly} от среднего
- Текущая позиция в портфеле: {current_qty} шт.

2. Макрофон рынка РФ:
- Индекс IMOEX: {macro.imoex_value} ({macro.imoex_change_pct:+.2f}%)
- CNY/RUB: {macro.cny_rub} ({macro.cny_change_pct:+.2f}%)
- Волатильность RVI: {macro.rvi_index}
- Интегральный макро-сентимент: {state.macro_score:+.3f}

3. Новостной фон по тикеру (интегральный скор с затуханием: {state.news_score:+.3f}):
{chr(10).join(recent_news) if recent_news else "Нет активных свежих новостей"}

Правила:
- Не покупай на перегретом RSI > 75 без экстремального фундаментального катализатора.
- Если есть позиция и вышел сильный негатив — фиксируй/продавай (SELL).
- При противоречивых сигналах выбирай HOLD.

Верни СТРОГО JSON (без пояснений вокруг):
{{
  "ticker": "{state.ticker}",
  "action": "BUY" | "SELL" | "HOLD",
  "confidence": float 0.0..1.0,
  "target_position_pct": float 0.0..0.15,
  "stop_loss_pct": float,
  "take_profit_pct": float,
  "reasoning": "чёткое обоснование в 2-3 предложениях"
}}"""

        try:
            raw_json = await self._complete_json(chosen_model, prompt, temperature=0.2, tier="tier2")
            return TradeDecision.model_validate_json(raw_json)
        except Exception as e:
            return TradeDecision(
                ticker=state.ticker,
                action="HOLD",
                confidence=0.0,
                target_position_pct=0.0,
                reasoning=f"Ошибка LLM Tier-2 ({chosen_model}): {e}",
            )
