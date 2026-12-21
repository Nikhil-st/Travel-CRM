"""Everything n8n needs from the CRM, plus the outbox worker that delivers CRM events to n8n.

Design: n8n workflows are thin and readable (trigger -> ask CRM for due work -> loop -> send -> record).
Every "due work" query is idempotent: running a workflow twice never sends a message twice, because the
CRM records what was sent (followup_step, sla_level, booking.notices, last_winback_at).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta
from typing import Any

import httpx

from .config import settings
from .core import CRM, FOLLOWUP_STEPS, OPEN_STAGES, STAGE_LABELS, CRMError, in_quiet_hours, now, serialize
from .db import Jsonb

log = logging.getLogger("crm.automation")

# workflow catalogue shown on the Automations page. key -> metadata
WORKFLOWS: list[dict[str, Any]] = [
    {
        "key": "lead-intake",
        "name": "01 · Lead capture & qualification",
        "phase": "Pre-sales",
        "trigger": "Webhook (CRM event)",
        "summary": "Validates the enquiry, scores it, de-duplicates, assigns an agent by load-balanced round robin, "
        "sends WhatsApp + email welcome, alerts the agent and opens a 15-minute call task.",
    },
    {
        "key": "sla-monitor",
        "name": "02 · Speed-to-lead SLA monitor",
        "phase": "Pre-sales",
        "trigger": "Every 5 min",
        "run": True,
        "summary": "Nudges the agent on WhatsApp after 15 min without a call; after 30 min escalates to the "
        "manager and reassigns the lead.",
    },
    {
        "key": "quote-sent",
        "name": "03 · Quote delivery",
        "phase": "Sales",
        "trigger": "Webhook (CRM event)",
        "summary": "Emails the quote with package and price and sends a WhatsApp heads-up from the assigned agent.",
    },
    {
        "key": "quote-followup",
        "name": "04 · Quote follow-up sequence",
        "phase": "Sales",
        "trigger": "Every 15 min",
        "run": True,
        "summary": "24 h WhatsApp nudge, 72 h email, 7-day last call; stops on reply, booking or opt-out; "
        "respects quiet hours; marks the lead lost after the last step.",
    },
    {
        "key": "inbound-whatsapp",
        "name": "05 · Inbound WhatsApp",
        "phase": "Sales",
        "trigger": "Webhook (Meta)",
        "summary": "Verifies the Meta webhook, logs replies on the lead timeline, pauses follow-ups, alerts the agent, "
        "handles STOP opt-outs.",
    },
    {
        "key": "inbound-email",
        "name": "06 · Inbound email (Gmail)",
        "phase": "Sales",
        "trigger": "Gmail poll / webhook",
        "summary": "Matches customer emails to leads, logs them and alerts the agent. Gmail trigger activates once Gmail "
        "is connected.",
    },
    {
        "key": "booking-confirmed",
        "name": "07 · Booking confirmation",
        "phase": "Booking",
        "trigger": "Webhook (CRM event)",
        "summary": "Sends the confirmation email + WhatsApp and opens document and balance tasks.",
    },
    {
        "key": "payment-reminders",
        "name": "08 · Balance reminders",
        "phase": "Booking",
        "trigger": "Daily 10:00",
        "run": True,
        "summary": "Reminds customers 3 days before the balance is due and flags overdue balances to the agent.",
    },
    {
        "key": "pre-travel",
        "name": "09 · Pre-travel concierge",
        "phase": "Post-sales",
        "trigger": "Daily 08:00",
        "run": True,
        "summary": "T-7 documents checklist, T-1 check-in reminder, moves trips to Travelling on departure.",
    },
    {
        "key": "post-trip",
        "name": "10 · Post-trip feedback",
        "phase": "Post-sales",
        "trigger": "Daily 11:00",
        "run": True,
        "summary": "Welcome-home message with the NPS link the day after return; moves trips to Completed.",
    },
    {
        "key": "nps-submitted",
        "name": "11 · NPS router",
        "phase": "Post-sales",
        "trigger": "Webhook (CRM event)",
        "summary": "9-10: review request · 7-8: thank-you · 0-6: apology, manager alert and service-recovery task.",
    },
    {
        "key": "winback",
        "name": "12 · Win-back campaign",
        "phase": "Retention",
        "trigger": "Mondays 11:00",
        "run": True,
        "summary": "Re-engages lost leads after 30 days and past customers after 90 days (opt-outs excluded).",
    },
    {
        "key": "daily-report",
        "name": "13 · Daily sales report",
        "phase": "Management",
        "trigger": "Daily 09:00",
        "run": True,
        "summary": "Emails yesterday's leads, speed-to-lead, quotes, bookings, revenue, SLA breaches and "
        "automation health to the manager.",
    },
    {
        "key": "send-message",
        "name": "90 · Send message (shared)",
        "phase": "Platform",
        "trigger": "Called by workflows",
        "summary": "One delivery path for every message: WhatsApp Cloud API or Gmail when live, outbox in demo mode, "
        "with retries and a log entry for every attempt.",
    },
    {
        "key": "retry-failed",
        "name": "98 · Retry failed jobs",
        "phase": "Platform",
        "trigger": "Every 10 min",
        "run": True,
        "summary": "Re-runs failed scheduled workflows and re-delivers failed events with backoff; gives up "
        "after 3 attempts and alerts.",
    },
    {
        "key": "error-handler",
        "name": "99 · Error handler",
        "phase": "Platform",
        "trigger": "n8n Error Trigger",
        "summary": "Catches any failed execution, records it in the CRM error queue with a link to the execution and "
        "alerts the admin.",
    },
    {
        "key": "heartbeat",
        "name": "00 · Heartbeat",
        "phase": "Platform",
        "trigger": "Every 5 min",
        "summary": "Proves the automation engine is alive; the dashboard shows it as online/offline.",
    },
]
WORKFLOW_KEYS = {w["key"] for w in WORKFLOWS}
RUNNABLE = {w["key"] for w in WORKFLOWS if w.get("run")}
EVENT_WORKFLOWS = {
    "lead.intake": "lead-intake",
    "quote.sent": "quote-sent",
    "booking.confirmed": "booking-confirmed",
    "nps.submitted": "nps-submitted",
}


class Automation:
    def __init__(self, crm: CRM):
        self.crm = crm
        self.db = crm.db

    # ------------------------------------------------------------------ pre-sales
    def sla_breaches(self) -> list[dict]:
        """Level 1: agent nudge at SLA; level 2: manager escalation + reassignment."""
        rows = self.db.all(
            "SELECT l.id, l.ref, l.name, l.phone, l.temperature, l.score, l.sla_level, l.agent_id,"
            " extract(epoch FROM now()-l.created_at)/60 AS waited FROM leads l "
            "WHERE l.stage='new' AND l.first_contact_at IS NULL AND l.agent_id IS NOT NULL "
            "AND ((l.sla_level=0 AND l.created_at < now() - make_interval(mins => %s)) "
            "  OR (l.sla_level=1 AND l.created_at < now() - make_interval(mins => %s))) "
            "ORDER BY l.created_at LIMIT 50",
            (settings.sla_minutes, settings.escalate_minutes),
        )
        out = []
        for r in rows:
            out.append(
                {
                    "lead_id": r["id"],
                    "ref": r["ref"],
                    "name": r["name"],
                    "waited": int(r["waited"]),
                    "action": "nudge" if r["sla_level"] == 0 else "escalate",
                }
            )
        return out

    def sla_mark(self, lead_id: int, action: str) -> dict:
        lead = self.crm.get_lead(lead_id)
        if action == "nudge":
            self.db.execute("UPDATE leads SET sla_level=GREATEST(sla_level,1) WHERE id=%s", (lead_id,))
            self.crm.log(
                lead_id, "sla", f"SLA {settings.sla_minutes} min missed — agent nudged on WhatsApp", "automation"
            )
            return {"lead_id": lead_id, "level": 1}
        old = lead.get("agent_name")
        new = self.db.one(
            "SELECT a.id, a.name FROM agents a WHERE a.active AND a.role='agent' AND a.id <> %s ORDER BY "
            "(SELECT count(*) FROM leads l WHERE l.agent_id=a.id AND l.stage = ANY(%s)), a.last_assigned_at NULLS FIRST "
            "LIMIT 1",
            (lead["agent_id"] or 0, OPEN_STAGES),
        )
        self.db.execute(
            "UPDATE leads SET sla_level=2, agent_id=COALESCE(%s, agent_id) WHERE id=%s", (new and new["id"], lead_id)
        )
        self.crm.log(
            lead_id,
            "sla",
            f"Escalated to manager after {settings.escalate_minutes} min; reassigned "
            f"{old} → {new['name'] if new else old}",
            "automation",
        )
        self.crm.add_task(lead_id, "Call new lead (escalated)", 10, "agent", "high")
        return {"lead_id": lead_id, "level": 2, "previous_agent": old, "new_agent": new["name"] if new else old}

    # ------------------------------------------------------------------ sales
    def followups_due(self) -> list[dict]:
        rows = self.db.all(
            "SELECT id, ref, name, followup_step FROM leads WHERE stage='quote_sent' AND next_followup_at <= now() "
            "AND NOT opted_out ORDER BY next_followup_at LIMIT 50"
        )
        out = []
        quiet = in_quiet_hours()
        for r in rows:
            step = r["followup_step"]
            if quiet:
                out.append({"lead_id": r["id"], "ref": r["ref"], "step": step, "template": None, "action": "defer"})
                continue
            if step >= len(FOLLOWUP_STEPS):
                out.append({"lead_id": r["id"], "ref": r["ref"], "step": step, "template": None, "action": "close"})
            else:
                _, tpl, ch = FOLLOWUP_STEPS[step]
                out.append(
                    {
                        "lead_id": r["id"],
                        "ref": r["ref"],
                        "step": step + 1,
                        "template": tpl,
                        "channel": ch,
                        "action": "send",
                    }
                )
        return out

    def followup_advance(self, lead_id: int) -> dict:
        lead = self.crm.get_lead(lead_id)
        step = lead["followup_step"]
        if step >= len(FOLLOWUP_STEPS):
            self.crm.change_stage(lead_id, "lost", "automation", "no response to 3 follow-ups")
            return {"lead_id": lead_id, "closed": True}
        nxt = FOLLOWUP_STEPS[step + 1][0] if step + 1 < len(FOLLOWUP_STEPS) else 72
        self.db.execute(
            "UPDATE leads SET followup_step=followup_step+1, "
            "next_followup_at=now() + make_interval(hours => %s) WHERE id=%s",
            (nxt, lead_id),
        )
        return {"lead_id": lead_id, "step": step + 1}

    def inbound(
        self, channel: str, sender: str, text: str, provider_id: str | None = None, subject: str | None = None
    ) -> dict:
        """A customer wrote to us. Match them, log it, pause the sequence, decide what n8n should do next."""
        from .core import normalize_email, normalize_phone

        sender = (sender or "").strip()
        if channel == "whatsapp":
            phone = normalize_phone(sender if sender.startswith("+") else f"+{sender}")
            lead = (
                self.db.one("SELECT id FROM leads WHERE phone=%s ORDER BY id DESC LIMIT 1", (phone,)) if phone else None
            )
            addr = phone
        else:
            email = normalize_email(sender.split("<")[-1].rstrip(">"))
            lead = (
                self.db.one("SELECT id FROM leads WHERE lower(email)=%s ORDER BY id DESC LIMIT 1", (email,))
                if email
                else None
            )
            addr = email
        if provider_id and self.db.scalar(
            "SELECT 1 FROM messages WHERE provider_id=%s AND direction='in'", (provider_id,)
        ):
            return {"matched": bool(lead), "duplicate": True, "action": "ignore"}
        lead_id = lead["id"] if lead else None
        self.db.execute(
            "INSERT INTO messages (lead_id, direction, channel, to_addr, subject, body, status, mode, provider_id) "
            "VALUES (%s,'in',%s,%s,%s,%s,'received','live',%s)",
            (lead_id, channel, addr, subject, text[:4000], provider_id),
        )
        if not lead_id:
            return {"matched": False, "action": "new_lead", "sender": addr}
        word = text.strip().upper()
        if word in ("STOP", "UNSUBSCRIBE", "STOP ALL"):
            self.db.execute("UPDATE leads SET opted_out=true, next_followup_at=NULL WHERE id=%s", (lead_id,))
            self.crm.log(lead_id, "optout", f"Customer opted out via {channel}", "customer")
            return {"matched": True, "lead_id": lead_id, "action": "opt_out"}
        label = "WhatsApp" if channel == "whatsapp" else "email"
        self.crm.log(lead_id, f"{channel}_in", f"Customer replied on {label}: {text[:500]}", "customer")
        # a reply means the conversation is live: pause automated follow-ups, move to negotiation
        lead_row = self.crm.get_lead(lead_id)
        if lead_row["stage"] == "quote_sent":
            self.crm.change_stage(lead_id, "negotiation", "automation", "customer replied")
        self.crm.add_task(lead_id, f"Reply to customer {label}", 30, "agent", "high")
        return {"matched": True, "lead_id": lead_id, "action": "notify_agent", "stage": lead_row["stage"]}

    # ------------------------------------------------------------------ booking & post-sales
    def _notice_due(self, where: str, notice: str, extra: str = "") -> list[dict]:
        rows = self.db.all(
            f"SELECT b.id AS booking_id, b.lead_id, b.ref, l.name {extra} FROM bookings b JOIN leads l ON l.id=b.lead_id "
            f"WHERE b.status <> 'cancelled' AND NOT (b.notices ? %s) AND {where} ORDER BY b.travel_start LIMIT 50",
            (notice,),
        )
        return [serialize(r) | {"notice": notice} for r in rows]

    def payments_due(self) -> list[dict]:
        soon = self._notice_due(
            "b.paid < b.amount AND b.balance_due_date <= current_date + 3 AND b.balance_due_date >= current_date",
            "balance_reminder",
        )
        overdue = self._notice_due("b.paid < b.amount AND b.balance_due_date < current_date", "balance_overdue")
        return soon + overdue

    def pretravel_due(self) -> list[dict]:
        t7 = self._notice_due("b.travel_start BETWEEN current_date + 1 AND current_date + 7", "t7")
        t1 = self._notice_due("b.travel_start = current_date + 1", "t1")
        start = self._notice_due("b.travel_start <= current_date AND b.travel_end >= current_date", "departed")
        return t7 + t1 + start

    def posttrip_due(self) -> list[dict]:
        return self._notice_due("b.travel_end < current_date AND b.travel_end >= current_date - 14", "feedback")

    def mark_notice(self, booking_id: int, notice: str) -> dict:
        b = self.crm.get_booking(booking_id)
        self.db.execute(
            "UPDATE bookings SET notices = notices || jsonb_build_object(%s::text, now()::text) WHERE id=%s",
            (notice, booking_id),
        )
        if notice == "departed":
            self.db.execute("UPDATE bookings SET status='travelling' WHERE id=%s", (booking_id,))
            self.crm.change_stage(b["lead_id"], "travelling", "automation", "departure date reached")
        elif notice == "feedback":
            self.db.execute("UPDATE bookings SET status='completed' WHERE id=%s", (booking_id,))
            self.crm.change_stage(b["lead_id"], "completed", "automation", "trip finished")
        elif notice == "balance_overdue":
            self.crm.add_task(b["lead_id"], f"Chase overdue balance on {b['ref']}", 60, "agent", "high")
        return {"booking_id": booking_id, "notice": notice}

    def nps_route(self, booking_id: int) -> dict:
        b = self.crm.get_booking(booking_id)
        nps = b.get("nps")
        if nps is None:
            raise CRMError("No NPS on this booking", 409)
        group = "promoter" if nps >= 9 else "passive" if nps >= 7 else "detractor"
        if group == "detractor":
            self.crm.add_task(b["lead_id"], f"Service recovery call (NPS {nps})", 24 * 60, "manager", "high")
        self.crm.log(b["lead_id"], "nps", f"NPS {nps} → {group}", "automation")
        return {"booking_id": booking_id, "lead_id": b["lead_id"], "nps": nps, "group": group}

    def winback_candidates(self) -> list[dict]:
        rows = self.db.all(
            "SELECT id AS lead_id, ref, name, stage FROM leads WHERE NOT opted_out AND phone IS NOT NULL AND "
            "(last_winback_at IS NULL OR last_winback_at < now() - interval '90 days') AND ("
            " (stage='lost' AND updated_at < now() - interval '30 days') OR"
            " (stage='completed' AND updated_at < now() - interval '90 days')) ORDER BY updated_at LIMIT 25"
        )
        quiet = in_quiet_hours()
        return [serialize(r) | {"action": "defer" if quiet else "send"} for r in rows]

    def winback_mark(self, lead_id: int) -> dict:
        self.db.execute("UPDATE leads SET last_winback_at=now() WHERE id=%s", (lead_id,))
        self.crm.log(lead_id, "winback", "Win-back message sent", "automation")
        return {"lead_id": lead_id}

    # ------------------------------------------------------------------ reporting
    def daily_report(self) -> dict:
        from .metrics import Metrics

        m = Metrics(self.db).dashboard(days=1)
        k = m["kpis"]
        y = (now() - timedelta(days=1)).astimezone().strftime("%d %b %Y")
        lines = [
            f"Daily sales report — {y}",
            "",
            f"New leads (24 h): {k['leads_period']}",
            f"Median speed-to-lead: {k['speed_to_lead_median_min'] if k['speed_to_lead_median_min'] is not None else '—'} min"
            f" · within SLA: {k['within_sla_pct'] if k['within_sla_pct'] is not None else '—'}%",
            f"Quotes sent: {k['quotes_period']} · Bookings: {k['bookings_period']} · Revenue: ${k['revenue_period']:,.0f}",
            f"Open pipeline: ${k['pipeline_value']:,.0f} across {k['open_leads']} open leads",
            f"Uncontacted past SLA right now: {k['sla_breaches']}",
            f"Automation: {m['automation']['runs_24h']} runs, {m['automation']['success_pct']}% successful, "
            f"{m['automation']['open_errors']} open errors",
            "",
            "Pipeline: " + ", ".join(f"{STAGE_LABELS[s['stage']]} {s['count']}" for s in m["funnel"]),
            "",
            "Top agents (30 days): "
            + "; ".join(f"{a['name']} — {a['bookings']} bookings, ${a['revenue']:,.0f}" for a in m["agents"][:3]),
            "",
            f"Dashboard: {settings.public_url}",
        ]
        return {"report_date": y, "report_text": "\n".join(lines), "kpis": k}

    # ------------------------------------------------------------------ runs, heartbeat, errors
    def record_run(
        self, workflow: str, status: str, items: int = 0, execution_id: str | None = None, note: str | None = None
    ) -> dict:
        self.db.execute(
            "INSERT INTO automation_runs (workflow, status, items, execution_id, note) VALUES (%s,%s,%s,%s,%s)",
            (workflow[:60], status[:20], int(items or 0), execution_id, (note or "")[:500] or None),
        )
        return {"ok": True}

    def heartbeat(self, info: dict | None = None) -> dict:
        self.db.kv_set("n8n_heartbeat", {"at": now().isoformat(), **(info or {})})
        return {"ok": True}

    def record_error(self, data: dict) -> dict:
        wf = (data.get("workflow") or "unknown")[:120]
        key = next((w["key"] for w in WORKFLOWS if w["name"] == wf or w["key"] == wf), None)
        target = data.get("retry_target")
        if not target and key in RUNNABLE:
            target = f"run:{key}"
        elif not target and key in EVENT_WORKFLOWS.values():
            # the event n8n was processing when it failed is still 'delivering' while the error workflow runs
            ev = self.db.one(
                "SELECT id FROM events WHERE event = ANY(%s) AND status IN ('delivering','failed')"
                " ORDER BY id DESC LIMIT 1",
                ([e for e, w in EVENT_WORKFLOWS.items() if w == key],),
            )
            target = f"event:{ev['id']}" if ev else None
        # same failure repeating within 10 minutes: one queue entry, bump the counter
        dup = self.db.one(
            "SELECT id FROM automation_errors WHERE workflow=%s AND message=%s AND status IN ('open','retrying')"
            " AND retry_target IS NOT DISTINCT FROM %s AND ts > now() - interval '10 minutes' LIMIT 1",
            (wf, (data.get("message") or "")[:1000], target),
        )
        if dup:
            self.db.execute("UPDATE automation_errors SET ts=now() WHERE id=%s", (dup["id"],))
            return {"id": dup["id"], "duplicate": True, "retry_target": target}
        row = self.db.one(
            "INSERT INTO automation_errors (workflow, node, message, execution_id, execution_url, retry_target, payload)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (
                wf,
                data.get("node"),
                (data.get("message") or "Unknown error")[:1000],
                data.get("execution_id"),
                data.get("execution_url"),
                target,
                Jsonb(data.get("payload") or {}),
            ),
        )
        return {"id": row["id"], "retry_target": target, "retryable": bool(target)}

    def retry_plan(self) -> list[dict]:
        """Errors due for a retry, with backoff: 2, 4, 8 minutes. Three attempts, then dead-letter."""
        rows = self.db.all(
            "SELECT * FROM automation_errors WHERE status IN ('open','retrying') AND retry_target IS NOT NULL "
            "AND retries < 3 AND (last_retry_at IS NULL OR last_retry_at < now() - make_interval(mins => (2 ^ (retries+1))::int)) "
            "ORDER BY id LIMIT 20"
        )
        plan = []
        for r in rows:
            kind, _, ref = r["retry_target"].partition(":")
            item = {"error_id": r["id"], "workflow": r["workflow"], "kind": kind, "attempt": r["retries"] + 1}
            if kind == "run":
                item["path"] = f"run-{ref}"
            elif kind == "event":
                item["event_id"] = int(ref)
                st = self.db.scalar("SELECT status FROM events WHERE id=%s", (int(ref),))
                if st == "delivered":
                    self.db.execute(
                        "UPDATE automation_errors SET status='resolved', resolved_at=now(), "
                        "resolution='event already delivered' WHERE id=%s",
                        (r["id"],),
                    )
                    continue
            plan.append(item)
        return plan

    def retry_result(self, error_id: int, ok: bool, note: str | None = None) -> dict:
        err = self.db.one("SELECT * FROM automation_errors WHERE id=%s", (error_id,))
        if not err:
            raise CRMError("Error not found", 404)
        if ok and (err["retry_target"] or "").startswith("event:"):
            # re-queued, not yet proven: the dispatcher resolves it when the event is delivered
            self.db.execute(
                "UPDATE automation_errors SET status='retrying', retries=retries+1, last_retry_at=now(),"
                " resolution=%s WHERE id=%s",
                (note or "event re-queued", error_id),
            )
            return {"id": error_id, "status": "retrying"}
        if ok:
            self.db.execute(
                "UPDATE automation_errors SET status='resolved', retries=retries+1, last_retry_at=now(),"
                " resolved_at=now(), resolution=%s WHERE id=%s",
                (note or "retried successfully", error_id),
            )
            return {"id": error_id, "status": "resolved"}
        retries = err["retries"] + 1
        status = "dead" if retries >= 3 else "retrying"
        self.db.execute(
            "UPDATE automation_errors SET status=%s, retries=%s, last_retry_at=now(), resolution=%s WHERE id=%s",
            (status, retries, (note or "retry failed")[:500], error_id),
        )
        return {"id": error_id, "status": status, "alert": status == "dead"}

    def resolve_error(self, error_id: int, actor: str, note: str = "resolved manually") -> dict:
        n = self.db.one(
            "UPDATE automation_errors SET status='resolved', resolved_at=now(), resolution=%s "
            "WHERE id=%s AND status <> 'resolved' RETURNING id",
            (f"{note} ({actor})", error_id),
        )
        if not n:
            raise CRMError("Error not found or already resolved", 404)
        return {"id": error_id, "status": "resolved"}

    def requeue_error(self, error_id: int) -> dict:
        """Operator pressed Retry: make it due now (and give it a fresh set of attempts if it was dead)."""
        n = self.db.one(
            "UPDATE automation_errors SET status='retrying', last_retry_at=NULL, "
            "retries=CASE WHEN status='dead' THEN 0 ELSE retries END WHERE id=%s AND status <> 'resolved' "
            "AND retry_target IS NOT NULL RETURNING id",
            (error_id,),
        )
        if not n:
            raise CRMError("This error can't be retried", 409)
        return {"id": error_id, "status": "retrying"}

    def redeliver_event(self, event_id: int) -> dict:
        n = self.db.one(
            "UPDATE events SET status='pending', next_attempt_at=now(), attempts=LEAST(attempts, 2) "
            "WHERE id=%s RETURNING id",
            (event_id,),
        )
        if not n:
            raise CRMError("Event not found", 404)
        return {"event_id": event_id, "status": "pending"}


# ---------------------------------------------------------------------------- outbox worker
class EventDispatcher:
    """Delivers CRM events to n8n webhooks. Survives n8n restarts: undelivered events are retried with
    exponential backoff; after 6 attempts the event is dead-lettered into the error queue, and a dead
    lead.intake still creates the lead so no enquiry is ever lost."""

    MAX_ATTEMPTS = 6

    def __init__(self, crm: CRM, interval: float = 2.0):
        self.crm = crm
        self.db = crm.db
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.client = httpx.Client(timeout=httpx.Timeout(45.0, connect=5.0))

    def start(self) -> None:
        self.db.execute("UPDATE events SET status='pending' WHERE status='delivering'")
        self._thread = threading.Thread(target=self._loop, name="event-dispatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                while self.dispatch_once():
                    pass
            except Exception:
                log.exception("dispatcher loop error")
            self._stop.wait(self.interval)

    def dispatch_once(self) -> bool:
        with self.db.tx() as conn:
            ev = conn.execute(
                "SELECT * FROM events WHERE status IN ('pending','failed') AND next_attempt_at <= now() "
                "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED"
            ).fetchone()
            if not ev:
                return False
            conn.execute("UPDATE events SET status='delivering', attempts=attempts+1 WHERE id=%s", (ev["id"],))
        path = EVENT_WORKFLOWS[ev["event"]]
        url = f"{settings.n8n_url}/webhook/{path}"
        payload = {"event_id": ev["id"], "event": ev["event"], **ev["payload"]}
        try:
            r = self.client.post(url, json=payload, headers={"X-Automation-Key": settings.automation_key})
            ok = 200 <= r.status_code < 300
            err = None if ok else f"HTTP {r.status_code}: {r.text[:300]}"
        except httpx.HTTPError as e:
            ok, err = False, f"{type(e).__name__}: {e}"
        attempts = ev["attempts"] + 1
        if ok:
            self.db.execute(
                "UPDATE events SET status='delivered', delivered_at=now(), last_error=NULL WHERE id=%s", (ev["id"],)
            )
            self.db.execute(
                "UPDATE automation_errors SET status='resolved', resolved_at=now(), "
                "resolution='event delivered on retry (attempt ' || %s || ')' "
                "WHERE retry_target=%s AND status <> 'resolved'",
                (attempts, f"event:{ev['id']}"),
            )
        elif attempts >= self.MAX_ATTEMPTS:
            self.db.execute("UPDATE events SET status='dead', last_error=%s WHERE id=%s", (err, ev["id"]))
            self.db.execute(
                "UPDATE automation_errors SET status='dead', resolution='gave up after event retries' "
                "WHERE retry_target=%s AND status <> 'resolved'",
                (f"event:{ev['id']}",),
            )
            self._dead_letter(ev, err or "")
        else:
            backoff = min(600, 15 * 2 ** (attempts - 1))
            self.db.execute(
                "UPDATE events SET status='failed', last_error=%s, "
                "next_attempt_at=now() + make_interval(secs => %s) WHERE id=%s",
                (err, backoff, ev["id"]),
            )
        return True

    def _dead_letter(self, ev: dict, err: str) -> None:
        Automation(self.crm).record_error(
            {
                "workflow": EVENT_WORKFLOWS[ev["event"]],
                "node": "CRM → n8n delivery",
                "message": f"Event {ev['event']} #{ev['id']} could not be delivered after {self.MAX_ATTEMPTS} attempts: {err[:300]}",
                "retry_target": f"event:{ev['id']}",
                "payload": ev["payload"],
            }
        )
        if ev["event"] == "lead.intake":
            # fallback: never lose an enquiry
            try:
                res = self.crm.upsert_lead(
                    {**ev["payload"], "source": ev["payload"].get("source") or "website"}, actor="fallback"
                )
                self.crm.assign(res["lead"]["id"], actor="fallback")
                self.crm.add_task(res["lead"]["id"], "Call new lead (automation was unavailable)", 15, "agent", "high")
            except CRMError as e:
                log.warning("fallback lead creation failed: %s", e)


def trigger_workflow(key: str) -> dict:
    """Run a scheduled workflow now, through its 'run-<key>' webhook."""
    if key not in RUNNABLE:
        raise CRMError("This workflow can't be started manually", 422)
    try:
        r = httpx.post(
            f"{settings.n8n_url}/webhook/run-{key}",
            json={"trigger": "dashboard"},
            headers={"X-Automation-Key": settings.automation_key},
            timeout=60,
        )
    except httpx.HTTPError as e:
        raise CRMError(f"Automation engine unreachable: {e}", 503) from None
    if r.status_code >= 300:
        raise CRMError(f"Workflow failed (HTTP {r.status_code}). It is in the error queue.", 502)
    try:
        return r.json()
    except ValueError:
        return {"ok": True}


def wait_for_n8n(timeout: float = 0) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if httpx.get(f"{settings.n8n_url}/healthz", timeout=3).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)
