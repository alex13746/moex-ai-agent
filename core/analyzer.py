import json
import re
from openai import AsyncOpenAI
from config import settings
from models import MacroSnapshot, NewsSignal, RawEvent, TickerDynamicState, TradeDecision


class LLMAnalyzer:
    def __init__(self):
        self.client = AsyncOpenAI(
            api_key=settings.llm_api_key,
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

    async def _complete_json(self, model: str, prompt: str, temperature: float) -> str:
        kwargs = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
        }
        # Reasoning-модели (например deepseek-reasoner) могут не поддерживать temperature/response_format
        if "reasoner" not in model.lower():
            kwargs["temperature"] = temperature
            kwargs["response_format"] = {"type": "json_object"}

        resp = await self.client.chat.completions.create(**kwargs)
        content = resp.choices[0].message.content or ""
        return self._extract_json(content)

    async def score_event(self, event: RawEvent) -> NewsSignal | None:
        """Контур 1 (быстрая модель): превращает сырое событие в структурированный сигнал."""
        if not settings.llm_api_key:
            return None

        prompt = f"""Ты аналитик российского фондового рынка (Мосбиржа / MOEX).
Оцени новость из источника {event.source}.
Заголовок: {event.title}
Текст: {event.text}
Доступные тикеры для отслеживания: {settings.watchlist}

Верни СТРОГО JSON следующей структуры (без пояснений вокруг):
{{
  "summary": "краткая суть в 1 предложении на русском",
  "tickers": ["список реально затронутых тикеров из доступных, или []"],
  "is_macro": true/false,
  "sentiment": float от -1.0 (сильный негатив) до 1.0 (сильный позитив),
  "impact": float от 0.0 (шум/кликбейт) до 1.0 (критически важно: дивиденды, отчёт, санкции, M&A),
  "half_life_minutes": int (15-60 для слухов/интрадей, 180-720 для отчётов, 1440-4320 для ставки ЦБ и санкций)
}}"""

        try:
            raw_json = await self._complete_json(settings.fast_model, prompt, temperature=0.1)
            data = json.loads(raw_json)
            if float(data.get("impact", 0.0)) < 0.15:
                return None

            valid_tickers = [t for t in data.get("tickers", []) if t in settings.watchlist]
            return NewsSignal(
                uid=event.uid,
                source=event.source,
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
    ) -> TradeDecision:
        """Контур 2 (думающая модель): анализирует динамическую картину и принимает решение."""
        if not settings.llm_api_key:
            return TradeDecision(
                ticker=state.ticker,
                action="HOLD",
                confidence=0.0,
                target_position_pct=0.0,
                reasoning="Не задан LLM_API_KEY в .env",
            )

        snap = state.last_snapshot
        recent_news = [
            f"- [{s.source}] (sent={s.sentiment:+.2f}, imp={s.impact:.2f}): {s.summary}"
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
            raw_json = await self._complete_json(settings.smart_model, prompt, temperature=0.2)
            return TradeDecision.model_validate_json(raw_json)
        except Exception as e:
            return TradeDecision(
                ticker=state.ticker,
                action="HOLD",
                confidence=0.0,
                target_position_pct=0.0,
                reasoning=f"Ошибка LLM Tier-2: {e}",
            )
