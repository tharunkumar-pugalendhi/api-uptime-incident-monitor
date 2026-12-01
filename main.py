
import asyncio
import logging
from pathlib import Path
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, HttpUrl, Field

from database import init_db, get_conn, fetch_dashboard_data
from monitor import check_all_endpoints, check_single_endpoint
from config import MONITOR_INTERVAL_SECONDS
from rate_limiter import check_rate_limit
from intelligence import (
    get_endpoint_intelligence,
    get_endpoint_history,
)

logger = logging.getLogger(__name__)


async def background_monitor_loop():
    while True:
        try:
            await check_all_endpoints()
        except asyncio.CancelledError:
            logger.info("Background monitoring task cancelled")
            raise
        except Exception:
            logger.exception("Background monitoring cycle failed")

        await asyncio.sleep(MONITOR_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info("Database initialized")

    task = asyncio.create_task(background_monitor_loop())

    try:
        yield
    finally:
        logger.info("Stopping background monitoring task")
        task.cancel()

        with suppress(asyncio.CancelledError):
            await task

        logger.info("Background monitoring task stopped")


app = FastAPI(
    title="API Pulse — Real-Time Uptime & Incident Monitor",
    lifespan=lifespan,
)


class EndpointCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=60)
    url: HttpUrl
    sla_ms: int = Field(default=800, ge=50, le=10000)


# --------------------------------------------------
# API ROUTES
# --------------------------------------------------

@app.get("/api/status")
async def get_status(request: Request):
    await check_rate_limit(request, "status")
    endpoints, incidents = fetch_dashboard_data()

    return {
        "endpoints": endpoints,
        "incidents": incidents,
    }


@app.post("/api/endpoints", status_code=201)
async def create_endpoint(
    payload: EndpointCreate,
    request: Request,
):
    await check_rate_limit(request, "create")

    conn = get_conn()
    cur = conn.cursor()

    cur.execute(
        "INSERT INTO endpoints (name, url, sla_ms) VALUES (?, ?, ?)",
        (payload.name.strip(), str(payload.url), payload.sla_ms),
    )

    new_id = cur.lastrowid
    conn.commit()
    conn.close()

    await check_single_endpoint(new_id)

    return {
        "id": new_id,
        "message": "Endpoint added and checked",
    }


@app.delete("/api/endpoints/{endpoint_id}")
async def delete_endpoint(
    endpoint_id: int,
    request: Request,
):
    await check_rate_limit(request, "delete")

    conn = get_conn()
    cur = conn.cursor()

    cur.execute(
        "DELETE FROM endpoints WHERE id = ?",
        (endpoint_id,),
    )

    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(
            status_code=404,
            detail="Endpoint not found",
        )

    conn.commit()
    conn.close()

    return {"deleted": endpoint_id}



@app.post("/api/checks/run")
async def trigger_checks(request: Request):
    await check_rate_limit(request, "checks")

    results = await check_all_endpoints()

    return {
        "checked": len(results),
        "results": results
    }



@app.get("/api/intelligence")
async def get_all_intelligence(request: Request):
    await check_rate_limit(request, "status")

    endpoints, _ = fetch_dashboard_data()

    results = []

    for endpoint in endpoints:
        intelligence = get_endpoint_intelligence(
            endpoint["id"]
        )

        if intelligence:
            results.append(intelligence)

    return {"insights": results}


@app.get("/api/endpoints/{endpoint_id}/history")
async def get_endpoint_check_history(
    endpoint_id: int,
    request: Request,
    limit: int = 100,
):
    await check_rate_limit(request, "status")

    if limit < 1 or limit > 500:
        raise HTTPException(
            status_code=400,
            detail="Limit must be between 1 and 500",
        )

    history = get_endpoint_history(endpoint_id, limit)

    if history is None:
        raise HTTPException(
            status_code=404,
            detail="Endpoint not found",
        )

    return {
        "endpoint_id": endpoint_id,
        "history": history,
    }


# --------------------------------------------------
# PREMIUM DASHBOARD
# --------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def dashboard():
    """Serve the standalone responsive API Pulse dashboard."""
    dashboard_file = Path(__file__).with_name("dashboard.html")
    return HTMLResponse(
        content=dashboard_file.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )
