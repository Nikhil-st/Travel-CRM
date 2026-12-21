"""Dashboard numbers. Every figure is a single SQL aggregate so it stays fast as data grows."""

from __future__ import annotations

from datetime import UTC, datetime

from .config import settings
from .core import OPEN_STAGES, STAGES
from .db import Database


class Metrics:
    def __init__(self, db: Database):
        self.db = db

    def dashboard(self, days: int = 7) -> dict:
        d = self.db
        p = {"days": days, "sla": settings.sla_minutes}
        k = d.one(
            """
            SELECT
              (SELECT count(*) FROM leads WHERE created_at > now() - make_interval(days => %(days)s)) AS leads_period,
              (SELECT count(*) FROM leads WHERE created_at <= now() - make_interval(days => %(days)s)
                 AND created_at > now() - make_interval(days => 2 * %(days)s)) AS leads_prev,
              (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM first_contact_at - created_at)/60)
                 FROM leads WHERE first_contact_at IS NOT NULL
                 AND created_at > now() - make_interval(days => greatest(%(days)s, 7))) AS speed_med,
              (SELECT round(100.0 * count(*) FILTER (WHERE first_contact_at - created_at <= make_interval(mins => %(sla)s))
                 / nullif(count(*) FILTER (WHERE first_contact_at IS NOT NULL), 0), 1)
                 FROM leads WHERE created_at > now() - make_interval(days => greatest(%(days)s, 7))) AS within_sla,
              (SELECT count(*) FROM leads WHERE quote_sent_at > now() - make_interval(days => %(days)s)) AS quotes_period,
              (SELECT count(*) FROM bookings WHERE created_at > now() - make_interval(days => %(days)s)) AS bookings_period,
              (SELECT coalesce(sum(amount),0) FROM bookings WHERE created_at > now() - make_interval(days => %(days)s)
                 AND status <> 'cancelled') AS revenue_period,
              (SELECT coalesce(sum(amount),0) FROM bookings WHERE date_trunc('month', created_at) = date_trunc('month', now())
                 AND status <> 'cancelled') AS revenue_month,
              (SELECT coalesce(sum(paid),0) FROM bookings WHERE date_trunc('month', created_at) = date_trunc('month', now())
                 AND status <> 'cancelled') AS collected_month,
              (SELECT coalesce(sum(quote_amount),0) FROM leads WHERE stage IN ('quote_sent','negotiation')) AS pipeline_value,
              (SELECT count(*) FROM leads WHERE stage = ANY(%(open)s)) AS open_leads,
              (SELECT count(*) FROM leads WHERE stage='new' AND first_contact_at IS NULL
                 AND created_at < now() - make_interval(mins => %(sla)s)) AS sla_breaches,
              (SELECT round(100.0 * count(*) FILTER (WHERE stage IN ('booked','travelling','completed')) / nullif(count(*),0), 1)
                 FROM leads WHERE created_at > now() - interval '30 days') AS conversion_30d,
              (SELECT round(100.0 * (count(*) FILTER (WHERE nps >= 9) - count(*) FILTER (WHERE nps <= 6)) / nullif(count(*),0))
                 FROM bookings WHERE nps IS NOT NULL) AS nps,
              (SELECT count(*) FROM bookings WHERE nps IS NOT NULL) AS nps_responses,
              (SELECT count(*) FROM tasks WHERE status='open' AND due_at < now()) AS overdue_tasks
            """,
            p | {"open": OPEN_STAGES},
        )
        funnel = {r["stage"]: r["n"] for r in d.all("SELECT stage, count(*) AS n FROM leads GROUP BY stage")}
        sources = d.all(
            "SELECT source, count(*) AS leads, count(*) FILTER (WHERE stage IN ('booked','travelling','completed')) AS won "
            "FROM leads WHERE created_at > now() - interval '30 days' GROUP BY source ORDER BY leads DESC"
        )
        trend = d.all(
            "SELECT to_char(day, 'YYYY-MM-DD') AS day, "
            " (SELECT count(*) FROM leads WHERE created_at >= day AND created_at < day + interval '1 day') AS leads,"
            " (SELECT count(*) FROM bookings WHERE created_at >= day AND created_at < day + interval '1 day') AS bookings "
            "FROM generate_series(date_trunc('day', now()) - interval '13 days', date_trunc('day', now()), "
            "interval '1 day') AS day"
        )
        agents = d.all(
            "SELECT a.id, a.name, "
            " count(l.*) FILTER (WHERE l.created_at > now() - interval '30 days') AS leads,"
            " count(l.*) FILTER (WHERE l.stage = ANY(%s)) AS open,"
            " round(percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM l.first_contact_at - l.created_at)/60)"
            "   FILTER (WHERE l.first_contact_at IS NOT NULL AND l.created_at > now() - interval '30 days')::numeric, 1)"
            "   AS speed_med,"
            " (SELECT count(*) FROM bookings b JOIN leads x ON x.id=b.lead_id WHERE x.agent_id=a.id"
            "   AND b.created_at > now() - interval '30 days') AS bookings,"
            " (SELECT coalesce(sum(b.amount),0) FROM bookings b JOIN leads x ON x.id=b.lead_id WHERE x.agent_id=a.id"
            "   AND b.created_at > now() - interval '30 days') AS revenue "
            "FROM agents a LEFT JOIN leads l ON l.agent_id=a.id WHERE a.role='agent' GROUP BY a.id ORDER BY revenue DESC",
            (OPEN_STAGES,),
        )
        auto = d.one(
            "SELECT count(*) AS runs_24h, count(*) FILTER (WHERE status='success') AS ok_24h FROM automation_runs "
            "WHERE ts > now() - interval '24 hours'"
        )
        open_errors = d.scalar("SELECT count(*) FROM automation_errors WHERE status IN ('open','retrying','dead')")
        hb = d.kv_get("n8n_heartbeat")
        online = False
        if hb and hb.get("at"):
            age = (datetime.now(UTC) - datetime.fromisoformat(hb["at"])).total_seconds()
            online = age < 11 * 60
        msgs = d.one(
            "SELECT count(*) FILTER (WHERE direction='out' AND ts > now() - interval '24 hours') AS sent_24h,"
            " count(*) FILTER (WHERE direction='in' AND ts > now() - interval '24 hours') AS received_24h FROM messages"
        )
        return {
            "kpis": {
                "leads_period": k["leads_period"],
                "leads_prev": k["leads_prev"],
                "speed_to_lead_median_min": None if k["speed_med"] is None else round(float(k["speed_med"]), 1),
                "within_sla_pct": None if k["within_sla"] is None else float(k["within_sla"]),
                "quotes_period": k["quotes_period"],
                "bookings_period": k["bookings_period"],
                "revenue_period": float(k["revenue_period"]),
                "revenue_month": float(k["revenue_month"]),
                "collected_month": float(k["collected_month"]),
                "pipeline_value": float(k["pipeline_value"]),
                "open_leads": k["open_leads"],
                "sla_breaches": k["sla_breaches"],
                "conversion_30d": None if k["conversion_30d"] is None else float(k["conversion_30d"]),
                "nps": None if k["nps"] is None else int(k["nps"]),
                "nps_responses": k["nps_responses"],
                "overdue_tasks": k["overdue_tasks"],
            },
            "funnel": [{"stage": s, "count": funnel.get(s, 0)} for s in STAGES],
            "sources": [dict(r) for r in sources],
            "trend": [dict(r) for r in trend],
            "agents": [
                {
                    **r,
                    "revenue": float(r["revenue"]),
                    "speed_med": None if r["speed_med"] is None else float(r["speed_med"]),
                }
                for r in agents
            ],
            "automation": {
                "runs_24h": auto["runs_24h"],
                "success_pct": round(100 * auto["ok_24h"] / auto["runs_24h"], 1) if auto["runs_24h"] else 100.0,
                "open_errors": open_errors,
                "online": online,
                "heartbeat": hb,
                "messages_24h": msgs["sent_24h"],
                "inbound_24h": msgs["received_24h"],
                "whatsapp_mode": "live" if settings.whatsapp_live else "demo",
                "gmail_mode": "live" if settings.gmail_live else "demo",
            },
        }
