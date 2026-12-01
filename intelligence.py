
from statistics import median

from database import get_conn


def get_endpoint_intelligence(endpoint_id: int):
    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            SELECT
                e.id,
                e.name,
                e.sla_ms,
                e.current_status,
                e.last_latency_ms,
                e.last_status_code,
                e.last_checked_at
            FROM endpoints e
            WHERE e.id = ?
        """, (endpoint_id,))

        endpoint = cur.fetchone()

        if not endpoint:
            return None

        cur.execute("""
            SELECT
                status,
                status_code,
                latency_ms,
                checked_at
            FROM check_logs
            WHERE endpoint_id = ?
            ORDER BY id DESC
            LIMIT 101
        """, (endpoint_id,))

        logs = [
            dict(row)
            for row in cur.fetchall()
        ]

        # The newest check is the current observation.
        latest = logs[0] if logs else None

        # Earlier successful observations establish the baseline.
        previous_successes = [
            row["latency_ms"]
            for row in logs[1:]
            if row["status"] in ("HEALTHY", "DEGRADED")
            and row["latency_ms"] is not None
            and row["latency_ms"] > 0
        ][:30]

        current_latency = (
            latest["latency_ms"]
            if latest
            else None
        )

        baseline = None
        deviation_pct = None
        anomaly = False

        if len(previous_successes) >= 5:
            baseline = median(previous_successes)

            if current_latency is not None and baseline > 0:
                deviation_pct = round(
                    ((current_latency - baseline) / baseline) * 100,
                    1
                )

                deviations = [
                    abs(value - baseline)
                    for value in previous_successes
                ]

                mad = median(deviations)

                # Require a meaningful increase, not tiny fluctuations.
                threshold = max(
                    baseline * 0.5,
                    mad * 3
                )

                anomaly = (
                    latest["status"] in ("HEALTHY", "DEGRADED")
                    and current_latency > baseline + threshold
                )

        # Reliability is calculated from the latest 100 checks.
        reliability_logs = logs[:100]

        if reliability_logs:
            successful = sum(
                1
                for row in reliability_logs
                if row["status"] in ("HEALTHY", "DEGRADED")
            )

            uptime_score = (
                successful / len(reliability_logs)
            ) * 100

            sla_ms = endpoint["sla_ms"]

            latency_score = 100.0

            if current_latency is not None and sla_ms > 0:
                latency_score = min(
                    100.0,
                    (sla_ms / max(current_latency, 1)) * 100
                )

            reliability_score = round(
                (uptime_score * 0.7) +
                (latency_score * 0.3),
                1
            )

        else:
            reliability_score = None

        if reliability_score is None:
            reliability_label = "INSUFFICIENT DATA"
        elif reliability_score >= 95:
            reliability_label = "EXCELLENT"
        elif reliability_score >= 85:
            reliability_label = "GOOD"
        elif reliability_score >= 70:
            reliability_label = "FAIR"
        else:
            reliability_label = "POOR"

        if anomaly:
            insight = (
                "Response time is unusually high compared "
                "with this endpoint's previous successful checks."
            )
        elif len(previous_successes) < 5:
            insight = (
                "Collecting baseline data. At least five "
                "previous successful checks are needed."
            )
        elif latest and latest["status"] == "DOWN":
            insight = (
                "The latest health check failed. "
                "Investigate the HTTP status or connection error."
            )
        else:
            insight = (
                "No significant latency anomaly was detected "
                "in the latest check."
            )

        return {
            "endpoint_id": endpoint["id"],
            "endpoint_name": endpoint["name"],
            "current_status": endpoint["current_status"],
            "current_latency_ms": current_latency,
            "baseline_latency_ms": (
                round(baseline, 1)
                if baseline is not None
                else None
            ),
            "latency_deviation_pct": deviation_pct,
            "anomaly_detected": anomaly,
            "baseline_sample_count": len(previous_successes),
            "reliability_score": reliability_score,
            "reliability_label": reliability_label,
            "insight": insight,
            "last_checked_at": endpoint["last_checked_at"],
        }

    finally:
        conn.close()


def get_endpoint_history(endpoint_id: int, limit: int = 100):
    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            SELECT id
            FROM endpoints
            WHERE id = ?
        """, (endpoint_id,))

        if not cur.fetchone():
            return None

        cur.execute("""
            SELECT
                status,
                status_code,
                latency_ms,
                checked_at
            FROM check_logs
            WHERE endpoint_id = ?
            ORDER BY id DESC
            LIMIT ?
        """, (endpoint_id, limit))

        rows = [
            dict(row)
            for row in cur.fetchall()
        ]

        # Return oldest-to-newest for chart rendering.
        rows.reverse()

        return rows

    finally:
        conn.close()
