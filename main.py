
import asyncio
import logging
import csv
import io
from typing import Optional
from pathlib import Path
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, HttpUrl, Field

from database import init_db, get_conn, fetch_dashboard_data
from monitor import check_all_endpoints, check_single_endpoint
from config import MONITOR_INTERVAL_SECONDS
from rate_limiter import check_rate_limit
from intelligence import (
    get_endpoint_intelligence,
    get_endpoint_history,
    get_filtered_history,
    get_filtered_incidents,
    get_analytics,
    get_endpoint_daily_uptime,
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
    title="Pingably — Real-Time API Uptime & Incident Monitor",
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


@app.get("/api/endpoints/{endpoint_id}/uptime-calendar")
async def get_endpoint_uptime_calendar(
    endpoint_id: int,
    request: Request,
    days: int = Query(365, ge=1, le=730),
):
    await check_rate_limit(request, "status")
    rows = get_endpoint_daily_uptime(endpoint_id, days=days)
    if rows is None:
        raise HTTPException(status_code=404, detail="Endpoint not found")
    return {"endpoint_id": endpoint_id, "days": rows}


@app.get("/api/endpoints/{endpoint_id}/history")
async def get_endpoint_check_history(
    endpoint_id: int,
    request: Request,
    limit: int = Query(25, ge=1, le=500),
    offset: int = Query(0, ge=0),
    status: Optional[str] = None,
    date_from: Optional[str] = Query(None, alias="from"),
    date_to: Optional[str] = Query(None, alias="to"),
    min_latency_ms: Optional[float] = Query(None, ge=0),
    max_latency_ms: Optional[float] = Query(None, ge=0),
    status_code: Optional[int] = Query(None, ge=100, le=599),
):
    await check_rate_limit(request, "status")
    if status and status.upper() not in {"HEALTHY", "DEGRADED", "DOWN"}:
        raise HTTPException(status_code=400, detail="Invalid status filter")
    if min_latency_ms is not None and max_latency_ms is not None and min_latency_ms > max_latency_ms:
        raise HTTPException(status_code=400, detail="Minimum latency cannot exceed maximum latency")
    try:
        result = get_filtered_history(endpoint_id, limit, offset, status, date_from, date_to,
                                      min_latency_ms, max_latency_ms, status_code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if result is None:
        raise HTTPException(status_code=404, detail="Endpoint not found")
    # Preserve the original history key while adding pagination metadata.
    return {"endpoint_id": endpoint_id, **result}


@app.get("/api/incidents")
async def list_incidents(
    request: Request,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    status: Optional[str] = None,
    incident_type: Optional[str] = Query(None, alias="type"),
    date_from: Optional[str] = Query(None, alias="from"),
    date_to: Optional[str] = Query(None, alias="to"),
    endpoint_id: Optional[int] = Query(None, ge=1),
    search: Optional[str] = Query(None, max_length=120),
    min_duration_minutes: Optional[float] = Query(None, ge=0),
    max_duration_minutes: Optional[float] = Query(None, ge=0),
):
    await check_rate_limit(request, "status")
    if status and status.upper() not in {"OPEN", "RESOLVED"}:
        raise HTTPException(status_code=400, detail="Invalid incident status")
    if incident_type and incident_type.upper() not in {"DOWN", "DEGRADED", "RECOVERED"}:
        raise HTTPException(status_code=400, detail="Invalid incident type")
    if min_duration_minutes is not None and max_duration_minutes is not None and min_duration_minutes > max_duration_minutes:
        raise HTTPException(status_code=400, detail="Minimum duration cannot exceed maximum duration")
    try:
        return get_filtered_incidents(limit, offset, status, incident_type, date_from, date_to,
                                      endpoint_id, search, min_duration_minutes, max_duration_minutes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/incidents/export.csv")
async def export_incidents_csv(
    request: Request,
    status: Optional[str] = None,
    incident_type: Optional[str] = Query(None, alias="type"),
    date_from: Optional[str] = Query(None, alias="from"),
    date_to: Optional[str] = Query(None, alias="to"),
    endpoint_id: Optional[int] = Query(None, ge=1),
    search: Optional[str] = Query(None, max_length=120),
    min_duration_minutes: Optional[float] = Query(None, ge=0),
    max_duration_minutes: Optional[float] = Query(None, ge=0),
):
    await check_rate_limit(request, "status")
    try:
        rows = []
        export_offset = 0
        while True:
            result = get_filtered_incidents(100, export_offset, status, incident_type, date_from, date_to,
                                            endpoint_id, search, min_duration_minutes, max_duration_minutes)
            batch = result["incidents"]
            rows.extend(batch)
            export_offset += len(batch)
            if not batch or export_offset >= result["total"]:
                break
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Incident ID", "Endpoint", "Reason", "Status", "Type", "Detected at", "Recovered at", "Duration minutes"])
        def safe_cell(value):
            if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
                return "'" + value
            return value
        for item in rows:
            writer.writerow([safe_cell(item.get("id")), safe_cell(item.get("endpoint_name")), safe_cell(item.get("reason")), safe_cell(item.get("status")),
                             safe_cell(item.get("type")), safe_cell(item.get("opened_at")), safe_cell(item.get("resolved_at")), safe_cell(item.get("duration_minutes"))])
        return Response(output.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=pingably-incidents.csv"})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/analytics")
async def analytics(request: Request, days: int = Query(30, ge=1, le=365)):
    await check_rate_limit(request, "status")
    return get_analytics(days)


# --------------------------------------------------
# PREMIUM DASHBOARD
# --------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def dashboard():
    """Serve the standalone responsive Pingably dashboard."""
    dashboard_file = Path(__file__).with_name("dashboard.html")
    return HTMLResponse(
        content=dashboard_file.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )
