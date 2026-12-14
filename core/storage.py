import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import aiosqlite
from config import settings
from models import (
    AgentControlState,
    MacroSnapshot,
    NewsSignal,
    TickerDynamicState,
    TickerProfile,
    TradeDecision,
)


class AgentStorage:
    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or settings.db_path
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn: aiosqlite.Connection | None = None

    async def init(self) -> None:
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")

        await self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS agent_control (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                mode TEXT NOT NULL,
                kill_switch INTEGER NOT NULL DEFAULT 0,
                max_position_pct REAL NOT NULL,
                max_spread_pct REAL NOT NULL,
                min_confidence REAL NOT NULL,
                max_daily_loss_pct REAL NOT NULL,
                fast_model TEXT NOT NULL DEFAULT 'deepseek-v4-flash',
                smart_model TEXT NOT NULL DEFAULT 'deepseek-v4-pro',
                max_tokens_per_hour INTEGER NOT NULL DEFAULT 1500,
                max_tokens_per_day INTEGER NOT NULL DEFAULT 15000,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ticker_profiles (
                ticker TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                sector TEXT NOT NULL DEFAULT 'general',
                include_keywords TEXT NOT NULL DEFAULT '[]',
                exclude_keywords TEXT NOT NULL DEFAULT '[]',
                direct_tg TEXT NOT NULL DEFAULT '[]',
                direct_rss TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ticker_radar (
                ticker TEXT PRIMARY KEY,
                sector TEXT NOT NULL DEFAULT 'general',
                price REAL,
                change_pct REAL,
                rsi_14 REAL,
                volume_anomaly REAL,
                spread_pct REAL,
                news_score REAL,
                macro_score REAL,
                position_qty INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS macro_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                imoex_value REAL,
                imoex_change_pct REAL,
                cny_rub REAL,
                cny_change_pct REAL,
                rvi_index REAL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS signals (
                uid TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                trust_tier TEXT NOT NULL,
                summary TEXT NOT NULL,
                tickers TEXT NOT NULL,
                is_macro INTEGER NOT NULL,
                sentiment REAL NOT NULL,
                impact REAL NOT NULL,
                half_life_minutes INTEGER NOT NULL,
                published_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                action TEXT NOT NULL,
                confidence REAL NOT NULL,
                target_position_pct REAL NOT NULL,
                stop_loss_pct REAL NOT NULL,
                take_profit_pct REAL NOT NULL,
                reasoning TEXT NOT NULL,
                status TEXT NOT NULL,
                status_reason TEXT NOT NULL,
                execution_log TEXT NOT NULL DEFAULT '',
                price REAL NOT NULL DEFAULT 0.0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS equity_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                equity REAL NOT NULL,
                daily_pnl_pct REAL NOT NULL,
                mode TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS llm_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tier TEXT NOT NULL,
                model TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )

        # Мягкая миграция колонок при обновлении со старой БД v2
        await self._ensure_column("agent_control", "fast_model", f"TEXT NOT NULL DEFAULT '{settings.fast_model}'")
        await self._ensure_column("agent_control", "smart_model", f"TEXT NOT NULL DEFAULT '{settings.smart_model}'")
        await self._ensure_column("ticker_radar", "sector", "TEXT NOT NULL DEFAULT 'general'")
        await self._ensure_column("agent_control", "max_tokens_per_hour", f"INTEGER NOT NULL DEFAULT {settings.max_tokens_per_hour}")
        await self._ensure_column("agent_control", "max_tokens_per_day", f"INTEGER NOT NULL DEFAULT {settings.max_tokens_per_day}")

        cur = await self._conn.execute("SELECT id FROM agent_control WHERE id = 1")
        if not await cur.fetchone():
            now = datetime.now(timezone.utc).isoformat()
            await self._conn.execute(
                """
                INSERT INTO agent_control (
                    id, mode, kill_switch, max_position_pct, max_spread_pct,
                    min_confidence, max_daily_loss_pct, fast_model, smart_model, updated_at
                ) VALUES (1, ?, 0, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    settings.initial_mode,
                    settings.max_position_pct,
                    settings.max_spread_pct,
                    settings.min_confidence,
                    settings.max_daily_loss_pct,
                    settings.fast_model,
                    settings.smart_model,
                    settings.max_tokens_per_hour,
                    settings.max_tokens_per_day,
                    now,
                ),
            )
        await self._conn.commit()

    async def _ensure_column(self, table: str, column: str, ddl: str) -> None:
        cur = await self._conn.execute(f"PRAGMA table_info({table})")
        cols = {row["name"] for row in await cur.fetchall()}
        if column not in cols:
            await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    # ---------- Control State ----------
    async def get_control(self) -> AgentControlState:
        cur = await self._conn.execute("SELECT * FROM agent_control WHERE id = 1")
        row = await cur.fetchone()
        return AgentControlState(
            mode=row["mode"],
            kill_switch=bool(row["kill_switch"]),
            max_position_pct=row["max_position_pct"],
            max_spread_pct=row["max_spread_pct"],
            min_confidence=row["min_confidence"],
            max_daily_loss_pct=row["max_daily_loss_pct"],
            fast_model=row["fast_model"],
            smart_model=row["smart_model"],
            max_tokens_per_hour=int(row["max_tokens_per_hour"]),
            max_tokens_per_day=int(row["max_tokens_per_day"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    async def update_control(self, state: AgentControlState) -> AgentControlState:
        now = datetime.now(timezone.utc)
        await self._conn.execute(
            """
            UPDATE agent_control
            SET mode = ?, kill_switch = ?, max_position_pct = ?,
                max_spread_pct = ?, min_confidence = ?, max_daily_loss_pct = ?,
                fast_model = ?, smart_model = ?, max_tokens_per_hour = ?, max_tokens_per_day = ?, updated_at = ?
            WHERE id = 1
            """,
            (
                state.mode,
                int(state.kill_switch),
                state.max_position_pct,
                state.max_spread_pct,
                state.min_confidence,
                state.max_daily_loss_pct,
                state.fast_model.strip() or settings.fast_model,
                state.smart_model.strip() or settings.smart_model,
                max(100, int(state.max_tokens_per_hour)),
                max(500, int(state.max_tokens_per_day)),
                now.isoformat(),
            ),
        )
        await self._conn.commit()
        state.updated_at = now
        return state

    # ---------- Ticker Profiles ----------
    async def list_profiles(self) -> list[TickerProfile]:
        cur = await self._conn.execute("SELECT * FROM ticker_profiles ORDER BY ticker")
        rows = await cur.fetchall()
        return [
            TickerProfile(
                ticker=r["ticker"],
                enabled=bool(r["enabled"]),
                sector=r["sector"],
                include_keywords=json.loads(r["include_keywords"]),
                exclude_keywords=json.loads(r["exclude_keywords"]),
                direct_tg=json.loads(r["direct_tg"]),
                direct_rss=json.loads(r["direct_rss"]),
            )
            for r in rows
        ]

    async def upsert_profile(self, profile: TickerProfile) -> None:
        now = datetime.now(timezone.utc).isoformat()
        await self._conn.execute(
            """
            INSERT INTO ticker_profiles (
                ticker, enabled, sector, include_keywords,
                exclude_keywords, direct_tg, direct_rss, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                enabled = excluded.enabled,
                sector = excluded.sector,
                include_keywords = excluded.include_keywords,
                exclude_keywords = excluded.exclude_keywords,
                direct_tg = excluded.direct_tg,
                direct_rss = excluded.direct_rss,
                updated_at = excluded.updated_at
            """,
            (
                profile.ticker.upper().strip(),
                int(profile.enabled),
                profile.sector.strip() or "general",
                json.dumps(profile.include_keywords, ensure_ascii=False),
                json.dumps(profile.exclude_keywords, ensure_ascii=False),
                json.dumps(profile.direct_tg, ensure_ascii=False),
                json.dumps(profile.direct_rss, ensure_ascii=False),
                now,
            ),
        )
        await self._conn.commit()

    async def toggle_profile(self, ticker: str, enabled: bool) -> None:
        now = datetime.now(timezone.utc).isoformat()
        await self._conn.execute(
            "UPDATE ticker_profiles SET enabled = ?, updated_at = ? WHERE ticker = ?",
            (int(enabled), now, ticker.upper().strip()),
        )
        await self._conn.commit()

    async def delete_profile(self, ticker: str) -> None:
        t = ticker.upper().strip()
        await self._conn.execute("DELETE FROM ticker_profiles WHERE ticker = ?", (t,))
        await self._conn.execute("DELETE FROM ticker_radar WHERE ticker = ?", (t,))
        await self._conn.commit()

    # ---------- Radar & Macro ----------
    async def save_macro(self, macro: MacroSnapshot) -> None:
        await self._conn.execute(
            """
            INSERT INTO macro_state (
                id, imoex_value, imoex_change_pct, cny_rub, cny_change_pct, rvi_index, updated_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                imoex_value = excluded.imoex_value,
                imoex_change_pct = excluded.imoex_change_pct,
                cny_rub = excluded.cny_rub,
                cny_change_pct = excluded.cny_change_pct,
                rvi_index = excluded.rvi_index,
                updated_at = excluded.updated_at
            """,
            (
                macro.imoex_value,
                macro.imoex_change_pct,
                macro.cny_rub,
                macro.cny_change_pct,
                macro.rvi_index,
                macro.updated_at.isoformat(),
            ),
        )
        await self._conn.commit()

    async def get_macro(self) -> dict | None:
        cur = await self._conn.execute("SELECT * FROM macro_state WHERE id = 1")
        row = await cur.fetchone()
        return dict(row) if row else None

    async def save_radar_state(
        self, state: TickerDynamicState, position_qty: int, sector: str = "general"
    ) -> None:
        snap = state.last_snapshot
        if not snap:
            return
        await self._conn.execute(
            """
            INSERT INTO ticker_radar (
                ticker, sector, price, change_pct, rsi_14, volume_anomaly, spread_pct,
                news_score, macro_score, position_qty, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                sector = excluded.sector,
                price = excluded.price,
                change_pct = excluded.change_pct,
                rsi_14 = excluded.rsi_14,
                volume_anomaly = excluded.volume_anomaly,
                spread_pct = excluded.spread_pct,
                news_score = excluded.news_score,
                macro_score = excluded.macro_score,
                position_qty = excluded.position_qty,
                updated_at = excluded.updated_at
            """,
            (
                state.ticker,
                sector,
                snap.price,
                snap.change_pct,
                snap.rsi_14,
                snap.volume_anomaly,
                round(snap.spread_pct, 4),
                state.news_score,
                state.macro_score,
                position_qty,
                state.updated_at.isoformat(),
            ),
        )
        await self._conn.commit()

    async def get_radar(self) -> list[dict]:
        cur = await self._conn.execute("SELECT * FROM ticker_radar ORDER BY ticker")
        return [dict(r) for r in await cur.fetchall()]

    # ---------- Signals, Decisions, Equity & LLM Usage ----------
    async def save_signal(self, sig: NewsSignal) -> None:
        await self._conn.execute(
            """
            INSERT OR IGNORE INTO signals (
                uid, source, trust_tier, summary, tickers, is_macro,
                sentiment, impact, half_life_minutes, published_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sig.uid,
                sig.source,
                sig.trust_tier,
                sig.summary,
                json.dumps(sig.tickers, ensure_ascii=False),
                int(sig.is_macro),
                sig.sentiment,
                sig.impact,
                sig.half_life_minutes,
                sig.published_at.isoformat(),
            ),
        )
        await self._conn.commit()

    async def get_recent_signals(self, limit: int = 80) -> list[dict]:
        cur = await self._conn.execute(
            "SELECT * FROM signals ORDER BY published_at DESC LIMIT ?", (limit,)
        )
        rows = [dict(r) for r in await cur.fetchall()]
        for r in rows:
            r["tickers"] = json.loads(r["tickers"])
            r["is_macro"] = bool(r["is_macro"])
        return rows

    async def save_decision(
        self,
        decision: TradeDecision,
        status: str,
        status_reason: str,
        execution_log: str,
        price: float,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        await self._conn.execute(
            """
            INSERT INTO decisions (
                ticker, action, confidence, target_position_pct, stop_loss_pct,
                take_profit_pct, reasoning, status, status_reason, execution_log, price, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision.ticker,
                decision.action,
                decision.confidence,
                decision.target_position_pct,
                decision.stop_loss_pct,
                decision.take_profit_pct,
                decision.reasoning,
                status,
                status_reason,
                execution_log,
                price,
                now,
            ),
        )
        await self._conn.commit()

    async def get_recent_decisions(self, limit: int = 80) -> list[dict]:
        cur = await self._conn.execute(
            "SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [dict(r) for r in await cur.fetchall()]

    async def record_equity(self, equity: float, daily_pnl_pct: float, mode: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        await self._conn.execute(
            "INSERT INTO equity_history (equity, daily_pnl_pct, mode, recorded_at) VALUES (?, ?, ?, ?)",
            (round(equity, 2), round(daily_pnl_pct, 5), mode, now),
        )
        await self._conn.commit()

    async def get_equity_history(self, limit: int = 120) -> list[dict]:
        cur = await self._conn.execute(
            "SELECT * FROM equity_history ORDER BY id DESC LIMIT ?", (limit,)
        )
        rows = [dict(r) for r in await cur.fetchall()]
        rows.reverse()
        return rows

    async def record_llm_usage(
        self, tier: str, model: str, prompt_tokens: int, completion_tokens: int, latency_ms: int
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        await self._conn.execute(
            """
            INSERT INTO llm_usage (tier, model, prompt_tokens, completion_tokens, latency_ms, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (tier, model, prompt_tokens, completion_tokens, latency_ms, now),
        )
        await self._conn.commit()

    async def get_llm_usage_last_hour(self) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        cur = await self._conn.execute(
            """
            SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tok
            FROM llm_usage
            WHERE created_at >= ? AND tier != 'health'
            """,
            (cutoff,),
        )
        row = await cur.fetchone()
        return int(row["tok"] or 0)

    async def get_llm_usage_today(self) -> dict:
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cur = await self._conn.execute(
            """
            SELECT
                COUNT(*) AS calls,
                SUM(CASE WHEN tier = 'tier1' THEN 1 ELSE 0 END) AS tier1_calls,
                SUM(CASE WHEN tier = 'tier2' THEN 1 ELSE 0 END) AS tier2_calls,
                COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS total_tokens
            FROM llm_usage
            WHERE created_at LIKE ? AND tier != 'health'
            """,
            (f"{today_prefix}%",),
        )
        row = await cur.fetchone()
        tokens_hour = await self.get_llm_usage_last_hour()
        control = await self.get_control()
        return {
            "calls": int(row["calls"] or 0),
            "tier1_calls": int(row["tier1_calls"] or 0),
            "tier2_calls": int(row["tier2_calls"] or 0),
            "total_tokens": int(row["total_tokens"] or 0),
            "tokens_last_hour": tokens_hour,
            "max_tokens_per_hour": control.max_tokens_per_hour,
            "max_tokens_per_day": control.max_tokens_per_day,
        }
