import database
from intelligence import get_filtered_history, get_filtered_incidents, get_analytics, get_endpoint_daily_uptime


def _seed(tmp_path, monkeypatch):
    db = tmp_path / "advanced.db"
    monkeypatch.setattr(database, "DB_PATH", str(db))
    database.init_db()
    conn = database.get_conn()
    endpoint = conn.execute("SELECT id, name FROM endpoints ORDER BY id LIMIT 1").fetchone()
    endpoint_id = endpoint["id"]
    conn.executemany(
        """INSERT INTO check_logs(endpoint_id,status,status_code,latency_ms,checked_at)
           VALUES(?,?,?,?,?)""",
        [
            (endpoint_id, "HEALTHY", 200, 100, "2026-12-01 10:00:00 UTC"),
            (endpoint_id, "HEALTHY", 200, 120, "2026-12-01 10:01:00 UTC"),
            (endpoint_id, "DEGRADED", 200, 950, "2026-12-01 10:02:00 UTC"),
            (endpoint_id, "DOWN", 503, None, "2026-12-01 10:03:00 UTC"),
        ],
    )
    conn.execute(
        """INSERT INTO incidents(endpoint_id,endpoint_name,reason,status,opened_at,resolved_at)
           VALUES(?,?,?,?,?,?)""",
        (endpoint_id, endpoint["name"], "Unexpected HTTP 503", "RESOLVED",
         "2026-12-01 10:03:00 UTC", "2026-12-01 10:08:00 UTC"),
    )
    conn.commit()
    conn.close()
    return endpoint_id


def test_history_filters_and_pagination(tmp_path, monkeypatch):
    endpoint_id = _seed(tmp_path, monkeypatch)
    result = get_filtered_history(endpoint_id, limit=2, offset=0, status="HEALTHY")
    assert result["total"] == 2
    assert len(result["history"]) == 2
    assert all(row["status"] == "HEALTHY" for row in result["history"])
    second = get_filtered_history(endpoint_id, limit=1, offset=1)
    assert second["total"] == 4
    assert len(second["history"]) == 1


def test_incident_filter_and_mttr(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    result = get_filtered_incidents(limit=10, incident_type="RECOVERED")
    assert result["total"] == 1
    incident = result["incidents"][0]
    assert incident["type"] == "RECOVERED"
    assert incident["duration_minutes"] == 5.0


def test_analytics_separates_availability_and_sla(tmp_path, monkeypatch):
    endpoint_id = _seed(tmp_path, monkeypatch)
    result = get_analytics(days=365)
    endpoint = next(row for row in result["endpoints"] if row["endpoint_id"] == endpoint_id)
    assert endpoint["checks"] == 4
    assert endpoint["uptime_pct"] == 75.0
    assert endpoint["sla_compliance_pct"] == 50.0
    assert endpoint["p50_ms"] == 120.0
    assert endpoint["p95_ms"] == 950.0
    assert len(result["uptime_calendar"]) == 1


def test_history_date_latency_and_status_code_filters(tmp_path, monkeypatch):
    endpoint_id = _seed(tmp_path, monkeypatch)
    result = get_filtered_history(endpoint_id, limit=20, date_from="2026-12-01",
                                  date_to="2026-12-01", min_latency_ms=110,
                                  max_latency_ms=1000, status_code=200)
    assert result["total"] == 2
    assert {row["latency_ms"] for row in result["history"]} == {120.0, 950.0}


def test_incident_duration_and_search_filters(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    result = get_filtered_incidents(limit=10, search="HTTP 503",
                                    min_duration_minutes=4,
                                    max_duration_minutes=6)
    assert result["total"] == 1
    assert result["mttr_minutes"] == 5.0


def test_missing_endpoint_history_returns_none(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    assert get_filtered_history(99999) is None


def test_advanced_api_routes_and_filter_validation(tmp_path, monkeypatch):
    import main
    from fastapi.testclient import TestClient

    _seed(tmp_path, monkeypatch)
    async def no_limit(request, name):
        return None
    monkeypatch.setattr(main, "check_rate_limit", no_limit)
    client = TestClient(main.app)
    assert client.get("/api/analytics?days=30").status_code == 200
    assert client.get("/api/incidents?type=RECOVERED").json()["total"] == 1
    assert client.get("/api/incidents/export.csv").headers["content-type"].startswith("text/csv")
    assert client.get("/api/endpoints/1/history?status=UNKNOWN").status_code == 400
    assert client.get("/api/endpoints/99999/history").status_code == 404


def test_endpoint_daily_uptime_calendar_aggregates_statuses(tmp_path, monkeypatch):
    endpoint_id = _seed(tmp_path, monkeypatch)
    rows = get_endpoint_daily_uptime(endpoint_id, days=30)
    assert len(rows) == 1
    assert rows[0]["date"] == "2026-12-01"
    assert rows[0]["healthy"] == 2
    assert rows[0]["degraded"] == 1
    assert rows[0]["down"] == 1
    assert rows[0]["total"] == 4


def test_endpoint_uptime_calendar_api(tmp_path, monkeypatch):
    import main
    from fastapi.testclient import TestClient

    endpoint_id = _seed(tmp_path, monkeypatch)
    async def no_limit(request, name):
        return None
    monkeypatch.setattr(main, "check_rate_limit", no_limit)
    client = TestClient(main.app)
    response = client.get(f"/api/endpoints/{endpoint_id}/uptime-calendar?days=30")
    assert response.status_code == 200
    assert response.json()["days"][0]["total"] == 4
