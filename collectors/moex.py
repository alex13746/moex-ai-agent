from datetime import datetime, timedelta, timezone
import aiohttp
from models import MacroSnapshot, MarketSnapshot

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
}


class MoexCollector:
    SHARES_URL = "https://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/securities"
    INDEX_URL = "https://iss.moex.com/iss/engines/stock/markets/index/boards/{board}/securities/{sec}.json"
    CURR_URL = "https://iss.moex.com/iss/engines/currency/markets/selt/boards/CETS/securities/{sec}.json"

    @staticmethod
    def _calc_rsi(closes: list[float], period: int = 14) -> float | None:
        if len(closes) < period + 1:
            return None
        deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        gains = [max(d, 0.0) for d in deltas[-period:]]
        losses = [abs(min(d, 0.0)) for d in deltas[-period:]]
        avg_gain = sum(gains) / period
        avg_loss = sum(losses) / period
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return round(100.0 - (100.0 / (1.0 + rs)), 2)

    async def _fetch_candles_metrics(
        self, session: aiohttp.ClientSession, ticker: str
    ) -> tuple[float | None, float]:
        from_date = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%d")
        url = f"{self.SHARES_URL}/{ticker}/candles.json?interval=10&from={from_date}&iss.meta=off"
        try:
            async with session.get(
                url, headers=BROWSER_HEADERS, timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                if resp.status != 200:
                    return None, 1.0
                payload = await resp.json()
        except Exception:
            return None, 1.0

        cols = payload["candles"]["columns"]
        rows = payload["candles"]["data"]
        if len(rows) < 20:
            return None, 1.0

        close_idx = cols.index("close")
        vol_idx = cols.index("volume")
        closes = [float(r[close_idx]) for r in rows]
        vols = [float(r[vol_idx]) for r in rows]

        rsi = self._calc_rsi(closes, 14)
        avg_vol = sum(vols[-21:-1]) / 20.0
        vol_anomaly = round(vols[-1] / avg_vol, 2) if avg_vol > 0 else 1.0
        return rsi, vol_anomaly

    async def fetch_snapshot(
        self, session: aiohttp.ClientSession, ticker: str
    ) -> MarketSnapshot | None:
        url = f"{self.SHARES_URL}/{ticker}.json?iss.meta=off&iss.only=marketdata"
        try:
            async with session.get(
                url, headers=BROWSER_HEADERS, timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                if resp.status != 200:
                    return None
                payload = await resp.json()
        except Exception:
            return None

        cols = payload["marketdata"]["columns"]
        rows = payload["marketdata"]["data"]
        if not rows:
            return None

        data = dict(zip(cols, rows[0]))
        price = data.get("LAST") or data.get("LCURRENTPRICE") or data.get("MARKETPRICE")
        if price is None:
            return None

        rsi, vol_anomaly = await self._fetch_candles_metrics(session, ticker)
        return MarketSnapshot(
            ticker=ticker,
            price=float(price),
            change_pct=float(data.get("LASTTOPREVPRICE") or 0.0),
            volume_today=int(data.get("VOLTODAY") or 0),
            bid=float(data["BID"]) if data.get("BID") else None,
            offer=float(data["OFFER"]) if data.get("OFFER") else None,
            rsi_14=rsi,
            volume_anomaly=vol_anomaly,
        )

    async def fetch_macro(self, session: aiohttp.ClientSession) -> MacroSnapshot:
        macro = MacroSnapshot()

        async def _get_marketdata(url: str) -> dict:
            try:
                async with session.get(
                    f"{url}?iss.meta=off&iss.only=marketdata",
                    headers=BROWSER_HEADERS,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if resp.status != 200:
                        return {}
                    payload = await resp.json()
                    rows = payload["marketdata"]["data"]
                    return dict(zip(payload["marketdata"]["columns"], rows[0])) if rows else {}
            except Exception:
                return {}

        imoex = await _get_marketdata(self.INDEX_URL.format(board="SNDX", sec="IMOEX"))
        if imoex.get("CURRENTVALUE"):
            macro.imoex_value = float(imoex["CURRENTVALUE"])
            macro.imoex_change_pct = float(imoex.get("LASTCHANGEPRC") or 0.0)

        rvi = await _get_marketdata(self.INDEX_URL.format(board="RTSI", sec="RVI"))
        if rvi.get("CURRENTVALUE") or rvi.get("LAST"):
            macro.rvi_index = float(rvi.get("CURRENTVALUE") or rvi["LAST"])

        cny = await _get_marketdata(self.CURR_URL.format(sec="CNYRUB_TOM"))
        if cny.get("LAST"):
            macro.cny_rub = float(cny["LAST"])
            macro.cny_change_pct = float(cny.get("LASTTOPREVPRICE") or 0.0)

        return macro
