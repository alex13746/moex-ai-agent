import secrets
from pathlib import Path
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from config import settings
from core.controller import AgentController
from models import AgentControlState, ManualTradeRequest, TickerProfile

security = HTTPBasic()
TEMPLATE_PATH = Path(__file__).parent / "templates" / "dashboard.html"


def verify_auth(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    user_ok = secrets.compare_digest(credentials.username, settings.dashboard_user)
    pass_ok = secrets.compare_digest(credentials.password, settings.dashboard_password)
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Неверный логин или пароль",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def create_app(controller: AgentController) -> FastAPI:
    app = FastAPI(title="MOEX AI Terminal", version="3.0")
    storage = controller.storage
    router = controller.router

    @app.get("/", response_class=HTMLResponse)
    async def index(_: str = Depends(verify_auth)):
        return TEMPLATE_PATH.read_text(encoding="utf-8")

    @app.get("/api/overview")
    async def get_overview(_: str = Depends(verify_auth)):
        control = await storage.get_control()
        macro = await storage.get_macro()
        radar = await storage.get_radar()
        equity = await storage.get_equity_history(limit=120)
        llm_stats = await storage.get_llm_usage_today()
        return {
            "control": control.model_dump(mode="json"),
            "macro": macro,
            "radar": radar,
            "equity_history": equity,
            "llm_stats": llm_stats,
            "broker_type": settings.broker_type,
            "tinvest_sandbox": settings.tinvest_sandbox,
            "llm_base_url": settings.llm_base_url,
            "active_streams": {
                "tickers": router.get_active_tickers(),
                "sectors": sorted(router.get_active_sectors()),
                "rss_feeds": router.get_active_rss_feeds(),
                "tg_channels": router.get_active_tg_channels(),
                "x_enabled": settings.x_enabled,
            },
        }

    @app.post("/api/control")
    async def update_control(payload: AgentControlState, _: str = Depends(verify_auth)):
        if payload.mode == "LIVE" and (settings.broker_type != "tinvest" or settings.tinvest_sandbox):
            raise HTTPException(
                status_code=400,
                detail="Режим LIVE доступен только при BROKER_TYPE=tinvest и TINVEST_SANDBOX=false в .env",
            )
        updated = await storage.update_control(payload)
        return updated.model_dump(mode="json")

    @app.post("/api/kill-switch")
    async def toggle_kill_switch(_: str = Depends(verify_auth)):
        ctrl = await storage.get_control()
        ctrl.kill_switch = not ctrl.kill_switch
        updated = await storage.update_control(ctrl)
        return updated.model_dump(mode="json")

    @app.post("/api/toggle-pause")
    async def toggle_pause(_: str = Depends(verify_auth)):
        ctrl = await storage.get_control()
        if ctrl.mode == "PAUSED":
            ctrl.mode = "SANDBOX" if (settings.broker_type == "tinvest" and settings.tinvest_sandbox) else "PAPER"
        else:
            ctrl.mode = "PAUSED"
        updated = await storage.update_control(ctrl)
        return updated.model_dump(mode="json")

    @app.post("/api/sync-now")
    async def sync_now(_: str = Depends(verify_auth)):
        equity, pnl, positions = await controller.sync_market_once()
        return {"status": "ok", "equity": equity, "daily_pnl_pct": pnl, "positions": positions}

    @app.post("/api/analyze/{ticker}")
    async def force_analyze(ticker: str, _: str = Depends(verify_auth)):
        return await controller.evaluate_ticker(ticker, force=True)

    @app.post("/api/trade/manual")
    async def manual_trade(req: ManualTradeRequest, _: str = Depends(verify_auth)):
        return await controller.manual_trade(req.ticker, req.action, req.target_position_pct)

    @app.get("/api/audit")
    async def get_audit(_: str = Depends(verify_auth)):
        signals = await storage.get_recent_signals(limit=80)
        decisions = await storage.get_recent_decisions(limit=80)
        return {"signals": signals, "decisions": decisions}

    @app.get("/api/profiles")
    async def list_profiles(_: str = Depends(verify_auth)):
        profiles = await storage.list_profiles()
        return {"profiles": [p.model_dump() for p in profiles]}

    @app.post("/api/profiles")
    async def save_profile(profile: TickerProfile, _: str = Depends(verify_auth)):
        await storage.upsert_profile(profile)
        await router.reload_from_db()
        return {"status": "ok", "active_tickers": router.get_active_tickers()}

    @app.post("/api/profiles/{ticker}/toggle")
    async def toggle_profile(ticker: str, enabled: bool, _: str = Depends(verify_auth)):
        await storage.toggle_profile(ticker, enabled)
        await router.reload_from_db()
        return {"status": "ok", "active_tickers": router.get_active_tickers()}

    @app.delete("/api/profiles/{ticker}")
    async def delete_profile(ticker: str, _: str = Depends(verify_auth)):
        await storage.delete_profile(ticker)
        await router.reload_from_db()
        return {"status": "deleted", "active_tickers": router.get_active_tickers()}

    @app.get("/api/health-check")
    async def health_check(_: str = Depends(verify_auth)):
        return {"checks": await controller.run_health_check()}

    @app.get("/api/llm-models")
    async def llm_models(_: str = Depends(verify_auth)):
        return {"models": await controller.analyzer.list_available_models()}

    return app
