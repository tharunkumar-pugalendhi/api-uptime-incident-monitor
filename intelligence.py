from datetime import datetime, timedelta, timezone
from statistics import median
from database import get_conn

SUCCESS_STATUSES = ("HEALTHY", "DEGRADED")


def _date_bound(value, end=False):
    if not value:
        return None
    value = str(value).strip()
    try:
        if len(value) == 10:
            parsed = datetime.strptime(value, "%Y-%m-%d")
            if end:
                parsed += timedelta(days=1)
            return parsed.strftime("%Y-%m-%d %H:%M:%S UTC")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except ValueError:
        raise ValueError("Dates must use YYYY-MM-DD or ISO-8601 format")


def get_filtered_history(endpoint_id, limit=25, offset=0, status=None,
                         date_from=None, date_to=None, min_latency_ms=None,
                         max_latency_ms=None, status_code=None):
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id FROM endpoints WHERE id = ?", (endpoint_id,))
        if not cur.fetchone():
            return None
        clauses, params = ["endpoint_id = ?"], [endpoint_id]
        if status:
            clauses.append("status = ?"); params.append(status.upper())
        lower, upper = _date_bound(date_from), _date_bound(date_to, True)
        if lower:
            clauses.append("checked_at >= ?"); params.append(lower)
        if upper:
            clauses.append("checked_at < ?"); params.append(upper)
        if min_latency_ms is not None:
            clauses.append("latency_ms >= ?"); params.append(min_latency_ms)
        if max_latency_ms is not None:
            clauses.append("latency_ms <= ?"); params.append(max_latency_ms)
        if status_code is not None:
            clauses.append("status_code = ?"); params.append(status_code)
        where = " AND ".join(clauses)
        cur.execute(f"SELECT COUNT(*) FROM check_logs WHERE {where}", params)
        total = cur.fetchone()[0]
        cur.execute(f"""SELECT id, status, status_code, latency_ms, checked_at
                       FROM check_logs WHERE {where}
                       ORDER BY id DESC LIMIT ? OFFSET ?""", params + [limit, offset])
        rows = [dict(r) for r in cur.fetchall()]
        rows.reverse()
        return {"history": rows, "total": total, "limit": limit, "offset": offset}
    finally:
        conn.close()


def _incident_type(reason, status):
    text = (reason or "").lower()
    if status == "RESOLVED":
        return "RECOVERED"
    if "degrad" in text or "sla" in text or "latency" in text:
        return "DEGRADED"
    return "DOWN"


def get_filtered_incidents(limit=25, offset=0, status=None, incident_type=None,
                            date_from=None, date_to=None, endpoint_id=None,
                            search=None, min_duration_minutes=None,
                            max_duration_minutes=None):
    conn = get_conn()
    try:
        cur = conn.cursor()
        clauses, params = ["1=1"], []
        if status:
            clauses.append("i.status = ?"); params.append(status.upper())
        if endpoint_id is not None:
            clauses.append("i.endpoint_id = ?"); params.append(endpoint_id)
        lower, upper = _date_bound(date_from), _date_bound(date_to, True)
        if lower:
            clauses.append("i.opened_at >= ?"); params.append(lower)
        if upper:
            clauses.append("i.opened_at < ?"); params.append(upper)
        if search:
            clauses.append("(i.endpoint_name LIKE ? OR i.reason LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])
        if incident_type:
            kind = incident_type.upper()
            if kind == "RECOVERED":
                clauses.append("i.status = 'RESOLVED'")
            elif kind == "DEGRADED":
                clauses.append("i.status != 'RESOLVED' AND (LOWER(i.reason) LIKE '%degrad%' OR LOWER(i.reason) LIKE '%sla%' OR LOWER(i.reason) LIKE '%latency%')")
            elif kind == "DOWN":
                clauses.append("i.status != 'RESOLVED' AND NOT (LOWER(i.reason) LIKE '%degrad%' OR LOWER(i.reason) LIKE '%sla%' OR LOWER(i.reason) LIKE '%latency%')")
        if min_duration_minutes is not None:
            clauses.append("i.resolved_at IS NOT NULL AND (julianday(replace(i.resolved_at, ' UTC', ''))-julianday(replace(i.opened_at, ' UTC', '')))*1440 >= ?")
            params.append(min_duration_minutes)
        if max_duration_minutes is not None:
            clauses.append("i.resolved_at IS NOT NULL AND (julianday(replace(i.resolved_at, ' UTC', ''))-julianday(replace(i.opened_at, ' UTC', '')))*1440 <= ?")
            params.append(max_duration_minutes)
        where = " AND ".join(clauses)
        cur.execute(f"SELECT COUNT(*) FROM incidents i WHERE {where}", params)
        total = cur.fetchone()[0]
        cur.execute(f"""SELECT AVG((julianday(replace(i.resolved_at, ' UTC', ''))-julianday(replace(i.opened_at, ' UTC', '')))*1440)
                       FROM incidents i WHERE {where} AND i.resolved_at IS NOT NULL""", params)
        mttr_row = cur.fetchone()
        mttr_minutes = round(mttr_row[0], 1) if mttr_row and mttr_row[0] is not None else None
        cur.execute(f"""SELECT i.*, CASE WHEN i.resolved_at IS NOT NULL
                       THEN ROUND((julianday(replace(i.resolved_at, ' UTC', ''))-julianday(replace(i.opened_at, ' UTC', '')))*1440, 1)
                       ELSE NULL END AS duration_minutes
                       FROM incidents i WHERE {where}
                       ORDER BY i.id DESC LIMIT ? OFFSET ?""", params + [limit, offset])
        rows = [dict(r) for r in cur.fetchall()]
        for row in rows:
            row["type"] = _incident_type(row.get("reason"), row.get("status"))
            row["severity"] = "HIGH" if row["type"] == "DOWN" else "MEDIUM"
        return {"incidents": rows, "total": total, "limit": limit, "offset": offset,
                "mttr_minutes": mttr_minutes}
    finally:
        conn.close()


def get_analytics(days=30):
    conn = get_conn()
    try:
        cur = conn.cursor()
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S UTC")
        cur.execute("""SELECT e.id, e.name, e.sla_ms, c.status, c.latency_ms, c.checked_at
                       FROM endpoints e LEFT JOIN check_logs c
                       ON c.endpoint_id=e.id AND c.checked_at >= ?
                       ORDER BY e.id, c.id""", (since,))
        grouped = {}
        daily = {}
        for row in cur.fetchall():
            d = dict(row); eid = d["id"]
            grouped.setdefault(eid, {"endpoint_id": eid, "name": d["name"], "sla_ms": d["sla_ms"], "latencies": [], "checks": 0, "reachable": 0, "sla_met": 0})
            g = grouped[eid]
            if d["status"] is None:
                continue
            g["checks"] += 1
            if d["status"] in SUCCESS_STATUSES:
                g["reachable"] += 1
                if d["latency_ms"] is not None:
                    g["latencies"].append(float(d["latency_ms"]))
                    if float(d["latency_ms"]) <= g["sla_ms"]:
                        g["sla_met"] += 1
            day = (d["checked_at"] or "")[:10]
            if day:
                bucket = daily.setdefault((eid, day), {"endpoint_id": eid, "endpoint_name": d["name"], "date": day, "healthy": 0, "degraded": 0, "down": 0, "total": 0})
                bucket["total"] += 1
                key = (d["status"] or "").lower()
                if key in ("healthy", "degraded", "down"):
                    bucket[key] += 1
        endpoints = []
        for g in grouped.values():
            values = sorted(g.pop("latencies"))
            def percentile(p):
                if not values: return None
                index = max(0, min(len(values)-1, int(round((len(values)-1)*p))))
                return round(values[index], 1)
            total = g["checks"]
            g.update({"uptime_pct": round(g["reachable"] / total * 100, 2) if total else None,
                      "sla_compliance_pct": round(g["sla_met"] / total * 100, 2) if total else None,
                      "p50_ms": percentile(.50), "p95_ms": percentile(.95), "p99_ms": percentile(.99),
                      "latency_sample_count": len(values)})
            endpoints.append(g)
        return {"days": days, "endpoints": endpoints,
                "uptime_calendar": list(daily.values()),
                "definitions": {"uptime": "HEALTHY and DEGRADED checks divided by all checks.",
                                "sla_compliance": "Successful checks within the configured latency SLA divided by all checks.",
                                "percentiles": "Nearest-rank response-time percentiles from successful checks only."}}
    finally:
        conn.close()


def get_endpoint_intelligence(endpoint_id: int):
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id,name,sla_ms,current_status,last_latency_ms,last_status_code,last_checked_at FROM endpoints WHERE id=?", (endpoint_id,))
        endpoint = cur.fetchone()
        if not endpoint: return None
        cur.execute("SELECT status,status_code,latency_ms,checked_at FROM check_logs WHERE endpoint_id=? ORDER BY id DESC LIMIT 101", (endpoint_id,))
        logs = [dict(r) for r in cur.fetchall()]
        latest = logs[0] if logs else None
        previous = [r["latency_ms"] for r in logs[1:] if r["status"] in SUCCESS_STATUSES and r["latency_ms"] is not None and r["latency_ms"] > 0][:30]
        current = latest["latency_ms"] if latest else None
        baseline = median(previous) if len(previous) >= 5 else None
        deviation = round((current-baseline)/baseline*100, 1) if baseline and current is not None else None
        mad = median([abs(v-baseline) for v in previous]) if baseline is not None else None
        anomaly = bool(baseline is not None and current is not None and latest["status"] in SUCCESS_STATUSES and current > baseline + max(baseline*.5, mad*3))
        recent = logs[:100]
        availability = sum(r["status"] in SUCCESS_STATUSES for r in recent)/len(recent)*100 if recent else None
        latency_score = min(100.0, endpoint["sla_ms"]/max(current,1)*100) if current is not None else None
        score = round(availability*.7 + latency_score*.3, 1) if availability is not None and latency_score is not None else None
        label = "INSUFFICIENT DATA" if score is None else "EXCELLENT" if score>=95 else "GOOD" if score>=85 else "FAIR" if score>=70 else "POOR"
        if endpoint["current_status"] == "DOWN": recommendation = "The endpoint is currently down. Check reachability, DNS, TLS and the returned HTTP status."
        elif endpoint["current_status"] == "DEGRADED": recommendation = "The endpoint is reachable but exceeding its latency SLA. Review slow dependencies and server load."
        elif anomaly: recommendation = "Response time is unusually high versus its baseline. Inspect recent deployments and dependency latency."
        elif baseline is None: recommendation = "Collect at least five previous successful checks to establish a useful latency baseline."
        else: recommendation = "No unusual latency increase detected. Continue monitoring and review SLA compliance separately."
        insight = ("Latest response time is unusually high compared with this endpoint's baseline." if anomaly else
                   "The latest health check failed; investigate its HTTP status or connection error." if latest and latest["status"] == "DOWN" else
                   "Collecting baseline data; at least five previous successful checks are required." if baseline is None else
                   "No significant latency anomaly was detected in the latest check.")
        return {"endpoint_id": endpoint["id"], "endpoint_name": endpoint["name"], "current_status": endpoint["current_status"],
                "current_latency_ms": current, "baseline_latency_ms": round(baseline,1) if baseline is not None else None,
                "latency_deviation_pct": deviation, "anomaly_detected": anomaly, "baseline_sample_count": len(previous),
                "reliability_score": score, "reliability_label": label, "availability_pct": round(availability,1) if availability is not None else None,
                "latency_score": round(latency_score,1) if latency_score is not None else None,
                "score_explanation": "70% recent availability + 30% current latency score relative to the configured SLA; based on up to 100 checks.",
                "recommendation": recommendation, "insight": insight,
                "no_anomaly_explanation": "No anomaly means no unusual latency deviation was detected; it does not mean the endpoint is healthy.",
                "last_checked_at": endpoint["last_checked_at"]}
    finally:
        conn.close()



def get_endpoint_daily_uptime(endpoint_id, days=365):
    """Return daily status counts for one endpoint, newest day first."""
    days = max(1, min(int(days), 730))
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id FROM endpoints WHERE id = ?", (endpoint_id,))
        if not cur.fetchone():
            return None
        cur.execute("""
            SELECT substr(checked_at, 1, 10) AS date,
                   SUM(CASE WHEN status = 'HEALTHY' THEN 1 ELSE 0 END) AS healthy,
                   SUM(CASE WHEN status = 'DEGRADED' THEN 1 ELSE 0 END) AS degraded,
                   SUM(CASE WHEN status = 'DOWN' THEN 1 ELSE 0 END) AS down,
                   COUNT(*) AS total
            FROM check_logs
            WHERE endpoint_id = ?
              AND checked_at >= datetime('now', ?) || ' UTC'
            GROUP BY substr(checked_at, 1, 10)
            ORDER BY date DESC
        """, (endpoint_id, f"-{days} days"))
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()

def get_endpoint_history(endpoint_id: int, limit: int = 100):
    result = get_filtered_history(endpoint_id, limit=limit, offset=0)
    return None if result is None else result["history"]
