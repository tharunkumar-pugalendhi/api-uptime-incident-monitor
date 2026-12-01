
import asyncio
import logging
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
    return r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">

<title>API Pulse — Monitoring Dashboard</title>

<meta name="theme-color" content="#0b1020">

<style>

/* =========================================
   THEME VARIABLES
========================================= */

:root {
    color-scheme: dark;

    --bg: #0b1020;
    --sidebar: #0e1528;
    --surface: #131c30;
    --surface-hover: #19243a;
    --surface-soft: #10192c;

    --border: #25314a;

    --text: #edf2ff;
    --muted: #8491aa;

    --accent: #8b9cff;
    --accent-strong: #7185ff;
    --accent-soft: rgba(139, 156, 255, 0.13);

    --green: #39d6a0;
    --green-soft: rgba(57, 214, 160, 0.12);

    --yellow: #f4bd62;
    --yellow-soft: rgba(244, 189, 98, 0.12);

    --red: #ff7185;
    --red-soft: rgba(255, 113, 133, 0.12);

    --shadow: 0 12px 35px rgba(0,0,0,0.12);
}

[data-theme="light"] {
    color-scheme: light;

    --bg: #f5f7fc;
    --sidebar: #ffffff;
    --surface: #ffffff;
    --surface-hover: #f3f5fc;
    --surface-soft: #f8f9fd;

    --border: #e6e9f1;

    --text: #1b2440;
    --muted: #7b849b;

    --accent: #6578ed;
    --accent-strong: #5368df;
    --accent-soft: rgba(101, 120, 237, 0.10);

    --green: #159b70;
    --green-soft: rgba(21, 155, 112, 0.10);

    --yellow: #bd821f;
    --yellow-soft: rgba(189, 130, 31, 0.10);

    --red: #db5368;
    --red-soft: rgba(219, 83, 104, 0.10);

    --shadow: 0 10px 30px rgba(35,45,75,0.045);
}


/* =========================================
   GLOBAL
========================================= */

* {
    box-sizing: border-box;
}

body {
    margin: 0;
    min-height: 100vh;
    background: var(--bg);
    color: var(--text);

    font-family:
        Inter,
        ui-sans-serif,
        system-ui,
        -apple-system,
        BlinkMacSystemFont,
        "Segoe UI",
        sans-serif;

    font-size: 14px;
    transition: background .2s, color .2s;
}

button,
input {
    font: inherit;
}

button {
    cursor: pointer;
}

button:disabled {
    opacity: .55;
    cursor: not-allowed;
}

a {
    color: inherit;
    text-decoration: none;
}

.app {
    min-height: 100vh;
    display: flex;
}


/* =========================================
   SIDEBAR
========================================= */

.sidebar {
    width: 245px;
    flex-shrink: 0;

    background: var(--sidebar);
    border-right: 1px solid var(--border);

    padding: 27px 18px;

    display: flex;
    flex-direction: column;

    position: fixed;
    inset: 0 auto 0 0;
    z-index: 20;
}

.brand {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 0 9px;
    margin-bottom: 43px;
}

.brand-icon {
    width: 39px;
    height: 39px;

    display: grid;
    place-items: center;

    border-radius: 12px;

    color: white;
    font-size: 19px;
    font-weight: 800;

    background: linear-gradient(135deg, #8497ff, #5969df);

    box-shadow: 0 6px 20px rgba(101,120,237,.25);
}

.brand-name {
    font-size: 19px;
    font-weight: 750;
    letter-spacing: -.7px;
}

.brand-name span {
    color: var(--accent);
}

.brand-caption {
    color: var(--muted);
    font-size: 10px;
    margin-top: 3px;
}

.nav-label {
    color: var(--muted);
    font-size: 10px;
    font-weight: 750;
    letter-spacing: 1.4px;
    padding: 0 12px;
    margin-bottom: 13px;
}

.nav {
    display: flex;
    flex-direction: column;
    gap: 6px;
}

.nav-link {
    display: flex;
    align-items: center;
    gap: 12px;

    padding: 12px 13px;
    border-radius: 9px;

    color: var(--muted);
    font-weight: 550;

    transition: .2s;
}

.nav-link:hover {
    background: var(--surface-hover);
    color: var(--text);
}

.nav-link.active {
    color: var(--accent);
    background: var(--accent-soft);
}

.nav-icon {
    width: 20px;
    text-align: center;
    font-size: 17px;
}

.sidebar-bottom {
    margin-top: auto;
}

.sidebar-note {
    background: var(--surface-soft);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 14px;
}

.sidebar-note strong {
    display: block;
    font-size: 12px;
    margin-bottom: 6px;
}

.sidebar-note p {
    color: var(--muted);
    font-size: 11px;
    line-height: 1.6;
    margin: 0;
}


/* =========================================
   MAIN CONTENT
========================================= */

.main {
    flex: 1;
    min-width: 0;
    margin-left: 245px;
}

.topbar {
    height: 77px;

    display: flex;
    align-items: center;
    justify-content: space-between;

    padding: 0 38px;

    background: var(--sidebar);
    border-bottom: 1px solid var(--border);
}

.breadcrumb {
    color: var(--muted);
    font-size: 12px;
}

.breadcrumb strong {
    color: var(--text);
    font-weight: 650;
}

.top-actions {
    display: flex;
    align-items: center;
    gap: 12px;
}

.icon-button {
    width: 37px;
    height: 37px;

    display: grid;
    place-items: center;

    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 9px;

    color: var(--text);
    font-size: 17px;
}

.icon-button:hover {
    background: var(--surface-hover);
}

.profile {
    width: 36px;
    height: 36px;

    display: grid;
    place-items: center;

    border-radius: 50%;

    color: white;
    font-weight: 750;

    background: linear-gradient(135deg, #8295ff, #5666d7);
}

.content {
    max-width: 1550px;
    margin: auto;
    padding: 35px 38px 60px;
}

.page-heading {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 20px;
    margin-bottom: 27px;
}

.page-heading h1 {
    font-size: 27px;
    letter-spacing: -.9px;
    margin: 0;
}

.page-heading p {
    color: var(--muted);
    margin: 8px 0 0;
    font-size: 13px;
}


/* =========================================
   BUTTONS
========================================= */

.btn {
    border: 1px solid transparent;
    border-radius: 9px;

    padding: 10px 15px;

    font-weight: 650;
    font-size: 12px;

    transition: .2s;
}

.btn-primary {
    color: white;
    background: var(--accent-strong);
}

.btn-primary:hover {
    filter: brightness(1.1);
    transform: translateY(-1px);
}

.btn-secondary {
    background: var(--surface);
    color: var(--text);
    border-color: var(--border);
}

.btn-secondary:hover {
    background: var(--surface-hover);
}

.btn-danger {
    background: var(--red-soft);
    color: var(--red);
    border-color: transparent;
    padding: 7px 10px;
}

.btn-danger:hover {
    filter: brightness(1.15);
}


/* =========================================
   SUMMARY CARDS
========================================= */

.stats-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 16px;
    margin-bottom: 23px;
}

.stat-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 13px;
    padding: 19px;

    box-shadow: var(--shadow);
}

.stat-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
}

.stat-label {
    color: var(--muted);
    font-size: 12px;
    font-weight: 550;
}

.stat-icon {
    width: 33px;
    height: 33px;
    display: grid;
    place-items: center;

    border-radius: 9px;
    background: var(--accent-soft);
    color: var(--accent);
    font-size: 15px;
}

.stat-number {
    font-size: 29px;
    font-weight: 750;
    letter-spacing: -1px;
    margin-top: 15px;
}

.stat-description {
    font-size: 11px;
    color: var(--muted);
    margin-top: 6px;
}

.stat-number.green {
    color: var(--green);
}

.stat-number.red {
    color: var(--red);
}

.stat-number.yellow {
    color: var(--yellow);
}


/* =========================================
   CONTENT PANELS
========================================= */

.panel {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 13px;

    box-shadow: var(--shadow);
    overflow: hidden;
    margin-bottom: 22px;
}

.panel-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 15px;

    padding: 19px 21px;
    border-bottom: 1px solid var(--border);
}

.panel-title {
    font-size: 14px;
    font-weight: 700;
}

.panel-subtitle {
    color: var(--muted);
    font-size: 11px;
    margin-top: 5px;
}


/* =========================================
   MONITOR TABLE
========================================= */

.table-wrapper {
    overflow-x: auto;
}

table {
    width: 100%;
    border-collapse: collapse;
    white-space: nowrap;
}

th {
    color: var(--muted);
    background: var(--surface-soft);

    font-size: 10px;
    text-transform: uppercase;
    letter-spacing: .7px;
    font-weight: 750;

    text-align: left;
    padding: 13px 19px;
}

td {
    padding: 16px 19px;
    border-bottom: 1px solid var(--border);
    font-size: 12px;
}

tbody tr:last-child td {
    border-bottom: none;
}

tbody tr:hover {
    background: var(--surface-hover);
}

.service-name {
    font-weight: 650;
    font-size: 12px;
}

.service-url {
    display: block;
    color: var(--muted);
    font-size: 10px;
    margin-top: 5px;
    max-width: 200px;
    overflow: hidden;
    text-overflow: ellipsis;
}

.status {
    display: inline-flex;
    align-items: center;
    gap: 6px;

    padding: 6px 9px;
    border-radius: 30px;

    font-size: 10px;
    font-weight: 750;
}

.status-dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: currentColor;
}

.status.HEALTHY,
.status.RESOLVED {
    color: var(--green);
    background: var(--green-soft);
}

.status.DOWN,
.status.OPEN {
    color: var(--red);
    background: var(--red-soft);
}

.status.DEGRADED {
    color: var(--yellow);
    background: var(--yellow-soft);
}

.status.PENDING {
    color: var(--muted);
    background: var(--surface-hover);
}

.uptime-value {
    font-weight: 700;
}

.latency-value {
    font-weight: 650;
}


/* =========================================
   UPTIME VISUALIZATION
========================================= */

.uptime-list {
    padding: 7px 21px 19px;
}

.uptime-item {
    padding: 13px 0;
    border-bottom: 1px solid var(--border);
}

.uptime-item:last-child {
    border-bottom: none;
}

.uptime-info {
    display: flex;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 9px;
    font-size: 11px;
}

.uptime-info strong {
    font-weight: 650;
}

.uptime-info span {
    color: var(--muted);
}

.progress-track {
    width: 100%;
    height: 6px;
    background: var(--surface-hover);
    border-radius: 10px;
    overflow: hidden;
}

.progress-fill {
    height: 100%;
    border-radius: 10px;
    background: var(--green);
}

.progress-fill.warning {
    background: var(--yellow);
}

.progress-fill.danger {
    background: var(--red);
}


/* =========================================
   ADD ENDPOINT FORM
========================================= */

.form-grid {
    display: grid;
    grid-template-columns: 1fr 1.5fr .65fr auto;
    gap: 12px;
    padding: 20px;
    align-items: end;
}

.form-field label {
    display: block;
    font-size: 11px;
    font-weight: 650;
    margin-bottom: 8px;
    color: var(--muted);
}

.form-field input {
    width: 100%;
    height: 39px;

    padding: 0 11px;

    background: var(--surface-soft);
    border: 1px solid var(--border);
    border-radius: 8px;

    color: var(--text);
    outline: none;
    font-size: 12px;
}

.form-field input:focus {
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
}

.form-field input::placeholder {
    color: var(--muted);
}


/* =========================================
   INCIDENTS
========================================= */

.incident-reason {
    max-width: 240px;
    white-space: normal;
    line-height: 1.5;
}


/* =========================================
   EMPTY / ERROR / LOADING
========================================= */

.empty-state {
    text-align: center;
    color: var(--muted);
    padding: 35px 15px;
    font-size: 12px;
}

.message {
    display: none;
    padding: 12px 15px;
    border-radius: 9px;
    margin-bottom: 17px;
    font-size: 12px;
}

.message.error {
    display: block;
    color: var(--red);
    background: var(--red-soft);
}

.message.success {
    display: block;
    color: var(--green);
    background: var(--green-soft);
}

.last-updated {
    color: var(--muted);
    font-size: 10px;
}


/* =========================================
   FOOTER
========================================= */

.footer {
    text-align: center;
    color: var(--muted);
    font-size: 10px;
    padding: 12px;
}


/* =========================================
   RESPONSIVE DESIGN
========================================= */

@media(max-width: 1100px) {
    .stats-grid {
        grid-template-columns: repeat(2, 1fr);
    }

    .content {
        padding: 27px 23px;
    }

    .topbar {
        padding: 0 23px;
    }

    .form-grid {
        grid-template-columns: 1fr 1fr;
    }
}

@media(max-width: 700px) {
    .sidebar {
        width: 65px;
        padding: 20px 9px;
    }

    .brand {
        justify-content: center;
        padding: 0;
        margin-bottom: 35px;
    }

    .brand-text,
    .nav-label,
    .nav-text,
    .sidebar-note {
        display: none;
    }

    .nav-link {
        justify-content: center;
        padding: 12px 5px;
    }

    .nav-icon {
        font-size: 19px;
    }

    .main {
        margin-left: 65px;
    }

    .topbar {
        height: 65px;
        padding: 0 13px;
    }

    .content {
        padding: 23px 13px;
    }

    .page-heading {
        align-items: flex-start;
        flex-direction: column;
    }

    .page-heading h1 {
        font-size: 23px;
    }

    .stats-grid {
        gap: 10px;
    }

    .stat-card {
        padding: 13px;
    }

    .stat-number {
        font-size: 24px;
    }

    .form-grid {
        grid-template-columns: 1fr;
    }

    .panel-header {
        padding: 15px;
    }
}

</style>
</head>


<body>

<div class="app">

    <!-- SIDEBAR -->

    <aside class="sidebar">

        <div class="brand">
            <div class="brand-icon">P</div>

            <div class="brand-text">
                <div class="brand-name">
                    API <span>Pulse</span>
                </div>

                <div class="brand-caption">
                    MONITORING PLATFORM
                </div>
            </div>
        </div>


        <div class="nav-label">WORKSPACE</div>

        <nav class="nav">

            <a href="#overview" class="nav-link active">
                <span class="nav-icon">◫</span>
                <span class="nav-text">Overview</span>
            </a>

            <a href="#monitors" class="nav-link">
                <span class="nav-icon">◎</span>
                <span class="nav-text">Monitors</span>
            </a>

            <a href="#incidents" class="nav-link">
                <span class="nav-icon">◷</span>
                <span class="nav-text">Incidents</span>
            </a>

        </nav>


        <div class="sidebar-bottom">
            <div class="sidebar-note">
                <strong>API Pulse Monitor</strong>
                <p>
                    Keep your APIs healthy.
                    Monitor uptime, performance
                    and incidents in one place.
                </p>
            </div>
        </div>

    </aside>



    <!-- MAIN -->

    <main class="main">

        <header class="topbar">

            <div class="breadcrumb">
                Workspace / <strong>Overview</strong>
            </div>

            <div class="top-actions">

                <button
                    class="icon-button"
                    id="theme-toggle"
                    title="Switch theme"
                    aria-label="Switch theme"
                >
                    ☀
                </button>

                <div class="profile">P</div>

            </div>

        </header>



        <div class="content">


            <!-- PAGE HEADING -->

            <section id="overview">

                <div class="page-heading">

                    <div>
                        <h1>Good to see you 👋</h1>

                        <p>
                            Here's what's happening with your APIs today.
                        </p>
                    </div>

                    <button
                        class="btn btn-secondary"
                        id="refresh-button"
                        onclick="loadData()"
                    >
                        ↻ Refresh
                    </button>

                </div>


                <div id="message" class="message"></div>


                <!-- SUMMARY CARDS -->

                <div class="stats-grid">

                    <div class="stat-card">

                        <div class="stat-top">
                            <span class="stat-label">
                                Total Monitors
                            </span>

                            <span class="stat-icon">◎</span>
                        </div>

                        <div class="stat-number" id="c-total">—</div>

                        <div class="stat-description">
                            APIs currently monitored
                        </div>

                    </div>


                    <div class="stat-card">

                        <div class="stat-top">
                            <span class="stat-label">
                                Healthy APIs
                            </span>

                            <span class="stat-icon">✓</span>
                        </div>

                        <div class="stat-number green" id="c-healthy">—</div>

                        <div class="stat-description">
                            Responding within SLA
                        </div>

                    </div>


                    <div class="stat-card">

                        <div class="stat-top">
                            <span class="stat-label">
                                Degraded / Down
                            </span>

                            <span class="stat-icon">⚠</span>
                        </div>

                        <div class="stat-number red" id="c-down">—</div>

                        <div class="stat-description">
                            APIs needing attention
                        </div>

                    </div>


                    <div class="stat-card">

                        <div class="stat-top">
                            <span class="stat-label">
                                Open Incidents
                            </span>

                            <span class="stat-icon">◷</span>
                        </div>

                        <div class="stat-number yellow" id="c-inc">—</div>

                        <div class="stat-description">
                            Issues requiring attention
                        </div>

                    </div>

                </div>

            </section>



            <!-- MONITOR SECTION -->

            <section id="monitors" class="panel">

                <div class="panel-header">

                    <div>
                        <div class="panel-title">
                            Your API Monitors
                        </div>

                        <div class="panel-subtitle">
                            Real-time health and performance overview
                        </div>
                    </div>

                    <button
                        class="btn btn-primary"
                        id="run-button"
                        onclick="runChecks()"
                    >
                        ▶ Run Checks
                    </button>

                </div>


                <div class="table-wrapper">

                    <table>

                        <thead>
                            <tr>
                                <th>Service</th>
                                <th>Status</th>
                                <th>HTTP</th>
                                <th>Latency</th>
                                <th>Uptime</th>
                                <th>Last Checked</th>
                                <th>Action</th>
                            </tr>
                        </thead>

                        <tbody id="ep-body">
                            <tr>
                                <td colspan="7" class="empty-state">
                                    Loading monitors...
                                </td>
                            </tr>
                        </tbody>

                    </table>

                </div>

            </section>



            <!-- PERFORMANCE SECTION -->

            <section class="panel">

                <div class="panel-header">

                    <div>
                        <div class="panel-title">
                            Uptime Overview
                        </div>

                        <div class="panel-subtitle">
                            Recorded uptime for each monitored API
                        </div>
                    </div>

                    <span class="last-updated" id="last-updated">
                        Waiting for data...
                    </span>

                </div>

                <div class="uptime-list" id="uptime-list">

                    <div class="empty-state">
                        Waiting for monitoring data...
                    </div>

                </div>

            </section>



            <!-- ADD MONITOR -->

            <section class="panel">

                <div class="panel-header">

                    <div>
                        <div class="panel-title">
                            Add New Monitor
                        </div>

                        <div class="panel-subtitle">
                            Start monitoring another API endpoint
                        </div>
                    </div>

                    <span class="stat-icon">+</span>

                </div>


                <form id="add-form" class="form-grid">

                    <div class="form-field">

                        <label for="ep-name">
                            SERVICE NAME
                        </label>

                        <input
                            id="ep-name"
                            type="text"
                            maxlength="60"
                            minlength="2"
                            placeholder="My Payment API"
                            required
                        >

                    </div>


                    <div class="form-field">

                        <label for="ep-url">
                            API URL
                        </label>

                        <input
                            id="ep-url"
                            type="url"
                            placeholder="https://api.example.com"
                            required
                        >

                    </div>


                    <div class="form-field">

                        <label for="ep-sla">
                            SLA (MS)
                        </label>

                        <input
                            id="ep-sla"
                            type="number"
                            value="800"
                            min="50"
                            max="10000"
                            required
                        >

                    </div>


                    <div>
                        <button
                            type="submit"
                            class="btn btn-primary"
                            id="add-button"
                        >
                            + Add Monitor
                        </button>
                    </div>

                </form>

            </section>



            <!-- INCIDENTS -->

            <section id="incidents" class="panel">

                <div class="panel-header">

                    <div>
                        <div class="panel-title">
                            Incident History
                        </div>

                        <div class="panel-subtitle">
                            Automated Incident Log · Track outages and recovery events
                        </div>

                        <div class="panel-subtitle">
                            Track outages and recovery events
                        </div>
                    </div>

                    <span class="stat-icon">◷</span>

                </div>


                <div class="table-wrapper">

                    <table>

                        <thead>
                            <tr>
                                <th>Incident</th>
                                <th>Service</th>
                                <th>Reason</th>
                                <th>Status</th>
                                <th>Opened At</th>
                                <th>Resolved At</th>
                            </tr>
                        </thead>

                        <tbody id="inc-body">

                            <tr>
                                <td colspan="6" class="empty-state">
                                    Loading incidents...
                                </td>
                            </tr>

                        </tbody>

                    </table>

                </div>

            </section>


            <footer class="footer">
                API Pulse · Real-Time API Monitoring Platform
            </footer>

        </div>

    </main>

</div>



<script>

/* =========================================
   THEME MANAGEMENT
========================================= */

const root = document.documentElement;
const themeButton = document.getElementById("theme-toggle");

function applyTheme(theme) {
    const selected = theme === "light" ? "light" : "dark";

    root.setAttribute("data-theme", selected);

    themeButton.textContent =
        selected === "dark" ? "☀" : "☾";

    themeButton.title =
        selected === "dark"
            ? "Switch to light mode"
            : "Switch to dark mode";

    try {
        localStorage.setItem("api-pulse-theme", selected);
    } catch (error) {
        console.warn("Theme preference could not be saved.");
    }
}

let savedTheme = "dark";

try {
    savedTheme = localStorage.getItem("api-pulse-theme") || "dark";
} catch (error) {
    console.warn("Theme preference could not be loaded.");
}

applyTheme(savedTheme);

themeButton.addEventListener("click", () => {
    const current = root.getAttribute("data-theme");

    applyTheme(
        current === "dark" ? "light" : "dark"
    );
});


/* =========================================
   HELPERS
========================================= */

// Escape API-provided text before inserting it
// into HTML. This prevents HTML injection.

function escapeHTML(value) {
    return String(value ?? "").replace(
        /[&<>"']/g,
        character => ({
            "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            '"': "&quot;",
            "'": "&#39;"
        })[character]
    );
}


function showMessage(message, type = "success") {
    const element = document.getElementById("message");

    element.textContent = message;
    element.className = "message " + type;

    window.clearTimeout(showMessage.timer);

    showMessage.timer = window.setTimeout(() => {
        element.className = "message";
    }, 5000);
}


function formatDate(value) {
    if (!value) return "Pending";

    return escapeHTML(value);
}


function formatLatency(value) {
    if (value === null || value === undefined) {
        return "—";
    }

    return Number(value).toFixed(1) + " ms";
}


function statusBadge(status) {
    const safeStatus = escapeHTML(status || "PENDING");

    return `
        <span class="status ${safeStatus}">
            <span class="status-dot"></span>
            ${safeStatus}
        </span>
    `;
}


/* =========================================
   LOAD DASHBOARD
========================================= */

async function loadData() {

    const refreshButton =
        document.getElementById("refresh-button");

    refreshButton.disabled = true;

    try {

        const response = await fetch("/api/status", {
            cache: "no-store"
        });

        if (!response.ok) {
            throw new Error(
                "Unable to load dashboard. HTTP " +
                response.status
            );
        }

        const data = await response.json();

        const endpoints = data.endpoints || [];
        const incidents = data.incidents || [];

        updateStats(endpoints, incidents);
        updateEndpoints(endpoints);
        updateUptime(endpoints);
        updateIncidents(incidents);

        document.getElementById("last-updated").textContent =
            "Updated " + new Date().toLocaleTimeString();

    } catch (error) {

        console.error(error);

        showMessage(
            error.message || "Unable to connect to the server.",
            "error"
        );

    } finally {

        refreshButton.disabled = false;

    }
}


/* =========================================
   SUMMARY CARDS
========================================= */

function updateStats(endpoints, incidents) {

    const healthy = endpoints.filter(
        endpoint => endpoint.current_status === "HEALTHY"
    ).length;

    const unhealthy = endpoints.filter(
        endpoint => ["DOWN", "DEGRADED"].includes(
            endpoint.current_status
        )
    ).length;

    const openIncidents = incidents.filter(
        incident => incident.status === "OPEN"
    ).length;

    document.getElementById("c-total").textContent =
        endpoints.length;

    document.getElementById("c-healthy").textContent =
        healthy;

    document.getElementById("c-down").textContent =
        unhealthy;

    document.getElementById("c-inc").textContent =
        openIncidents;
}


/* =========================================
   ENDPOINT TABLE
========================================= */

function updateEndpoints(endpoints) {

    const body = document.getElementById("ep-body");

    if (!endpoints.length) {

        body.innerHTML = `
            <tr>
                <td colspan="7" class="empty-state">
                    No monitors yet. Add your first API below.
                </td>
            </tr>
        `;

        return;
    }


    body.innerHTML = endpoints.map(endpoint => {

        const id = Number(endpoint.id);

        const uptime = Number(endpoint.uptime_pct || 0);

        const safeUptime = Number.isFinite(uptime)
            ? uptime.toFixed(1)
            : "0.0";

        return `
            <tr>

                <td>
                    <div class="service-name">
                        ${escapeHTML(endpoint.name)}
                    </div>

                    <div class="service-url">
                        ${escapeHTML(endpoint.url)}
                    </div>
                </td>

                <td>
                    ${statusBadge(endpoint.current_status)}
                </td>

                <td>
                    ${escapeHTML(endpoint.last_status_code ?? "—")}
                </td>

                <td>
                    <span class="latency-value">
                        ${formatLatency(endpoint.last_latency_ms)}
                    </span>
                </td>

                <td>
                    <span class="uptime-value">
                        ${safeUptime}%
                    </span>
                </td>

                <td>
                    ${formatDate(endpoint.last_checked_at)}
                </td>

                <td>
                    <button
                        class="btn btn-danger"
                        onclick="deleteEndpoint(${id})"
                    >
                        Delete
                    </button>
                </td>

            </tr>
        `;

    }).join("");

}


/* =========================================
   UPTIME OVERVIEW
========================================= */

function updateUptime(endpoints) {

    const container =
        document.getElementById("uptime-list");

    if (!endpoints.length) {

        container.innerHTML = `
            <div class="empty-state">
                No uptime information available.
            </div>
        `;

        return;
    }


    container.innerHTML = endpoints.map(endpoint => {

        const raw = Number(endpoint.uptime_pct || 0);

        const uptime = Math.min(
            100,
            Math.max(0, Number.isFinite(raw) ? raw : 0)
        );

        let barClass = "";

        if (endpoint.current_status === "DOWN") {
            barClass = "danger";
        } else if (endpoint.current_status === "DEGRADED") {
            barClass = "warning";
        }

        return `
            <div class="uptime-item">

                <div class="uptime-info">

                    <strong>
                        ${escapeHTML(endpoint.name)}
                    </strong>

                    <span>${uptime.toFixed(1)}%</span>

                </div>

                <div class="progress-track">

                    <div
                        class="progress-fill ${barClass}"
                        style="width: ${uptime}%"
                    ></div>

                </div>

            </div>
        `;

    }).join("");

}


/* =========================================
   INCIDENT HISTORY
========================================= */

function updateIncidents(incidents) {

    const body = document.getElementById("inc-body");

    if (!incidents.length) {

        body.innerHTML = `
            <tr>
                <td colspan="6" class="empty-state">
                    No incidents recorded. Your APIs are being monitored.
                </td>
            </tr>
        `;

        return;
    }


    body.innerHTML = incidents.map(incident => {

        return `
            <tr>

                <td>
                    <strong>#${Number(incident.id)}</strong>
                </td>

                <td>
                    ${escapeHTML(incident.endpoint_name)}
                </td>

                <td>
                    <div class="incident-reason">
                        ${escapeHTML(incident.reason)}
                    </div>
                </td>

                <td>
                    ${statusBadge(incident.status)}
                </td>

                <td>
                    ${formatDate(incident.opened_at)}
                </td>

                <td>
                    ${formatDate(incident.resolved_at || "Active")}
                </td>

            </tr>
        `;

    }).join("");

}


/* =========================================
   ADD ENDPOINT
========================================= */

document.getElementById("add-form").addEventListener(
    "submit",
    async function(event) {

        event.preventDefault();

        const name =
            document.getElementById("ep-name").value.trim();

        const url =
            document.getElementById("ep-url").value.trim();

        const sla = Number(
            document.getElementById("ep-sla").value
        );

        if (name.length < 2 || name.length > 60) {
            showMessage(
                "Service name must contain 2 to 60 characters.",
                "error"
            );
            return;
        }

        if (!Number.isInteger(sla) || sla < 50 || sla > 10000) {
            showMessage(
                "SLA must be between 50 and 10000 milliseconds.",
                "error"
            );
            return;
        }

        const button = document.getElementById("add-button");

        button.disabled = true;
        button.textContent = "Adding...";

        try {

            const response = await fetch("/api/endpoints", {
                method: "POST",

                headers: {
                    "Content-Type": "application/json"
                },

                body: JSON.stringify({
                    name,
                    url,
                    sla_ms: sla
                })
            });

            const result = await response.json();

            if (!response.ok) {

                throw new Error(
                    result.detail || "Unable to add API."
                );

            }

            document.getElementById("add-form").reset();

            document.getElementById("ep-sla").value = 800;

            showMessage(
                "Monitor added successfully!",
                "success"
            );

            await loadData();

        } catch (error) {

            showMessage(
                error.message || "Something went wrong.",
                "error"
            );

        } finally {

            button.disabled = false;
            button.textContent = "+ Add Monitor";

        }

    }
);


/* =========================================
   DELETE ENDPOINT
========================================= */

async function deleteEndpoint(id) {

    if (!Number.isInteger(id) || id <= 0) {
        showMessage("Invalid endpoint ID.", "error");
        return;
    }

    const confirmed = window.confirm(
        "Are you sure you want to delete this monitor?"
    );

    if (!confirmed) return;

    try {

        const response = await fetch(
            "/api/endpoints/" + id,
            {
                method: "DELETE"
            }
        );

        const result = await response.json();

        if (!response.ok) {

            throw new Error(
                result.detail || "Unable to delete monitor."
            );

        }

        showMessage(
            "Monitor deleted successfully.",
            "success"
        );

        await loadData();

    } catch (error) {

        showMessage(
            error.message || "Delete failed.",
            "error"
        );

    }

}


/* =========================================
   MANUAL HEALTH CHECK
========================================= */

async function runChecks() {

    const button = document.getElementById("run-button");

    button.disabled = true;
    button.textContent = "Checking...";

    try {

        const response = await fetch("/api/checks/run", {
            method: "POST"
        });

        const result = await response.json();

        if (!response.ok) {

            throw new Error(
                result.detail || "Unable to run checks."
            );

        }

        showMessage(
            "Health checks completed. " +
            result.checked + " endpoints checked.",
            "success"
        );

        await loadData();

    } catch (error) {

        showMessage(
            error.message || "Health check failed.",
            "error"
        );

    } finally {

        button.disabled = false;
        button.textContent = "▶ Run Checks";

    }

}


/* =========================================
   NAVIGATION HIGHLIGHT
========================================= */

document.querySelectorAll(".nav-link").forEach(link => {

    link.addEventListener("click", function() {

        document.querySelectorAll(".nav-link").forEach(item => {
            item.classList.remove("active");
        });

        this.classList.add("active");

    });

});


/* =========================================
   AUTOMATIC REFRESH
========================================= */

loadData();

setInterval(loadData, 15000);

</script>

</body>
</html>
"""
