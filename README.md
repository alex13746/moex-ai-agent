# MOEX AI Trading Agent

Асинхронный ИИ-агент для мониторинга российского фондового рынка (Мосбиржа / MOEX), построения динамической картины рынка и автоматизированной торговли через **Т-Инвестиции API** (песочница и боевой контур) или встроенный **Paper Broker**.

> **Дисклеймер:** Проект предназначен для исследовательских и образовательных целей. Всегда тестируйте стратегию в режиме `paper` или `TINVEST_SANDBOX=true` перед использованием реальных средств.

## Архитектура

```text
[RSS (РБК, Интерфакс, Прайм, Smart-Lab, ЦБ РФ)] ──┐
[Telegram (Telethon real-time)]                  ──┼──► raw_news_queue ──► Tier-1 LLM (Оценка) ──┐
[X.com (API v2 / RSSHub fallback)]               ──┘                                             ▼
                                                                                     DynamicStateEngine
[MOEX ISS (Котировки + 10m свечи/RSI/Объёмы)]    ──► Market & Tech Metrics ──────────────────────┤
[MOEX Macro (IMOEX, CNY/RUB, RVI)]               ──► Macro Context ──────────────────────────────┘
                                                                                                 │
                           Broker (T-Invest / Paper) ◄── RiskManager ◄── Tier-2 LLM (Стратег) ◄──┘
```

### Ключевые особенности
- **Двухконтурная LLM-архитектура:** быстрая модель (`deepseek-chat` / `gemini-2.5-flash`) фильтрует новостной поток и оценивает `sentiment`, `impact` и период полураспада (`half_life_minutes`), а думающая модель (`deepseek-reasoner` / `gemini-2.5-pro`) принимает торговые решения только при значимых сдвигах.
- **Динамическая картина (DynamicStateEngine):** новости и макросигналы затухают экспоненциально по времени и агрегируются вместе с техническими метриками (10m RSI, аномалия объёма, спред).
- **Детерминированный риск-менеджмент:** жёсткие лимиты на размер позиции, спред, уверенность и дневной убыток (`kill-switch`) исполняются в Python-коде поверх решений LLM.
- **Т-Инвестиции REST API:** автоматический учёт лотности, минимального шага цены, создание/пополнение песочницы и выставление защитных `Stop-Loss` и `Take-Profit`.

## Быстрый старт

### 1. Клонирование и виртуальное окружение

```bash
git clone https://github.com/<your-username>/moex-ai-agent.git
cd moex-ai-agent

python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows (PowerShell):
.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

### 2. Настройка `.env`

```bash
cp .env.example .env
```

Откройте `.env` и укажите минимум `LLM_API_KEY`. По умолчанию агент стартует с `BROKER_TYPE=paper` (виртуальный счёт на 1 000 000 ₽).

### 3. Подключение Т-Инвестиции API (опционально)

1. В личном кабинете Т-Инвестиций перейдите в **Настройки → Токены T-Invest API**, отключите «Подтверждение сделок кодом» и выпустите токен **для песочницы (Sandbox)**.
2. Скачайте корневой сертификат Минцифры РФ (`russian_trusted_root_ca.cer`) и сохраните его в `certs/russian_trusted_root_ca.cer`.
3. В `.env` задайте `BROKER_TYPE=tinvest`, `TINVEST_SANDBOX=true` и вставьте `TINVEST_TOKEN`.
4. Проверьте подключение тестовым скриптом:

```bash
python -m scripts.test_tinvest
```

### 4. Запуск агента

```bash
python main.py
```

## Структура проекта

```text
moex-ai-agent/
├── broker/
│   ├── base.py            # Общий интерфейс брокера
│   ├── paper_broker.py    # Локальный виртуальный брокер
│   └── tinvest_broker.py  # Адаптер Т-Инвестиции REST API (Sandbox + Prod + SL/TP)
├── certs/                 # Папка для сертификата Минцифры РФ (не коммитится)
├── collectors/
│   ├── moex.py            # MOEX ISS: котировки, свечи, RSI, аномалии объёма, макро
│   ├── news_rss.py        # RSS-ленты (РБК, Интерфакс, Прайм, Smart-Lab, ЦБ РФ)
│   ├── telegram.py        # Real-time мониторинг Telegram-каналов (Telethon)
│   └── x_com.py           # Мониторинг X.com (API v2 + RSS-мосты)
├── core/
│   ├── analyzer.py        # Двухконтурный LLM-анализатор (Tier-1 + Tier-2)
│   ├── risk_manager.py    # Детерминированные правила риск-менеджмента
│   └── state_engine.py    # Движок динамической картины с временным затуханием
├── scripts/
│   └── test_tinvest.py    # Smoke-тест песочницы Т-Инвестиций
├── config.py              # Конфигурация и словари тегов/тикеров
├── models.py              # Pydantic-модели данных
├── main.py                # Главный асинхронный цикл агента
├── .env.example           # Шаблон переменных окружения
└── requirements.txt       # Зависимости Python
```
