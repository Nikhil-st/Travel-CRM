"""CRM domain logic: leads, pipeline, assignment, quotes, bookings, tasks and the event outbox.

The CRM is the system of record. n8n is the automation engine: the CRM hands it events through a
durable outbox (so an enquiry is never lost if n8n is busy or restarting), and n8n calls back into
the CRM's automation API to read due work and record what it did.
"""

from __future__ import annotations

import re
import secrets
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from .config import settings
from .db import Database, Jsonb

UTC = UTC

STAGES = ["new", "contacted", "qualified", "quote_sent", "negotiation", "booked", "travelling", "completed", "lost"]
OPEN_STAGES = ["new", "contacted", "qualified", "quote_sent", "negotiation"]
STAGE_LABELS = {
    "new": "New",
    "contacted": "Contacted",
    "qualified": "Qualified",
    "quote_sent": "Quote sent",
    "negotiation": "Negotiation",
    "booked": "Booked",
    "travelling": "Travelling",
    "completed": "Completed",
    "lost": "Lost",
}
SOURCES = ["website", "google_ads", "facebook", "instagram", "referral", "phone", "whatsapp", "partner"]
TRIP_TYPES = ["flight", "holiday", "hotel", "cruise"]
# follow-up sequence after a quote: (hours after previous touch, template, channel)
FOLLOWUP_STEPS = [
    (24, "followup_1", "whatsapp"),
    (48, "followup_2", "email"),
    (96, "followup_3", "whatsapp"),
]

# which n8n webhook handles each CRM event
EVENT_ROUTES = {
    "lead.intake": "lead-intake",
    "quote.sent": "quote-sent",
    "booking.confirmed": "booking-confirmed",
    "nps.submitted": "nps-submitted",
}


class CRMError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------- normalisation
def normalize_phone(raw: str | None, default_cc: str = "1") -> str | None:
    """E.164. US/Canada numbers without a country code get +1; Indian 10-digit mobiles starting 6-9 get +91."""
    if not raw:
        return None
    s = raw.strip()
    digits = re.sub(r"\D", "", s)
    if s.startswith("+"):
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    if s.startswith("00"):
        digits = digits[2:]
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    if len(digits) == 10 and digits[0] in "6789" and default_cc == "91":
        return f"+91{digits}"
    if len(digits) == 10:
        return f"+{default_cc}{digits}"
    if len(digits) == 11 and digits[0] == "1":
        return f"+{digits}"
    if len(digits) == 12 and digits.startswith("91"):
        return f"+{digits}"
    return None


def normalize_email(raw: str | None) -> str | None:
    if not raw:
        return None
    e = raw.strip().lower()
    return e if re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", e) else None


def score_lead(lead: dict[str, Any], today: date | None = None) -> tuple[int, str, list[str]]:
    """Transparent rule-based score (0-100). Returned reasons are shown to the agent."""
    today = today or now().date()
    score, why = 0, []
    src = {
        "referral": 25,
        "phone": 20,
        "whatsapp": 18,
        "website": 15,
        "partner": 15,
        "google_ads": 12,
        "facebook": 8,
        "instagram": 8,
    }
    s = src.get(lead.get("source") or "website", 5)
    score += s
    why.append(f"source {lead.get('source')} +{s}")
    pax = max(1, int(lead.get("pax") or 1))
    budget = float(lead.get("budget") or 0)
    per = budget / pax if budget else 0
    if per >= 3000:
        score += 25
        why.append("budget ≥ $3,000 pp +25")
    elif per >= 1500:
        score += 15
        why.append("budget ≥ $1,500 pp +15")
    elif per >= 700:
        score += 8
        why.append("budget ≥ $700 pp +8")
    td = lead.get("travel_date")
    if isinstance(td, str) and td:
        td = date.fromisoformat(td[:10])
    if isinstance(td, date):
        days = (td - today).days
        if 0 <= days <= 30:
            score += 20
            why.append("travelling within 30 days +20")
        elif 30 < days <= 90:
            score += 10
            why.append("travelling within 90 days +10")
    if pax >= 4:
        score += 10
        why.append("group of 4+ +10")
    if lead.get("phone") and lead.get("email"):
        score += 10
        why.append("phone and email given +10")
    if lead.get("notes") and len(str(lead["notes"])) > 25:
        score += 5
        why.append("detailed request +5")
    score = min(100, score)
    temp = "hot" if score >= 70 else "warm" if score >= 45 else "cold"
    return score, temp, why


def in_quiet_hours(at: datetime | None = None) -> bool:
    """No marketing messages to customers between 21:00 and 09:00 in their time zone."""
    if not settings.quiet_hours:
        return False
    local = (at or now()).astimezone(ZoneInfo(settings.customer_tz))
    return local.hour >= 21 or local.hour < 9


def _money(v: Any) -> float | None:
    return None if v is None else float(v)


def serialize(row: dict | None) -> dict | None:
    if row is None:
        return None
    out = {}
    for k, v in row.items():
        if isinstance(v, Decimal):
            out[k] = float(v)
        elif isinstance(v, datetime | date):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------------------- service
class CRM:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------ activity & tasks
    def log(
        self, lead_id: int, type_: str, text: str, actor: str = "system", meta: dict | None = None, conn=None
    ) -> None:
        sql = "INSERT INTO activities (lead_id, type, actor, text, meta) VALUES (%s,%s,%s,%s,%s)"
        params = (lead_id, type_, actor, text[:2000], Jsonb(meta or {}))
        if conn is not None:
            conn.execute(sql, params)
            conn.execute("UPDATE leads SET last_activity_at=now() WHERE id=%s", (lead_id,))
        else:
            with self.db.tx() as c:
                c.execute(sql, params)
                c.execute("UPDATE leads SET last_activity_at=now() WHERE id=%s", (lead_id,))

    def add_task(
        self,
        lead_id: int | None,
        title: str,
        due_in_minutes: int = 60,
        assignee: str = "agent",
        priority: str = "normal",
        created_by: str = "automation",
    ) -> dict:
        agent_id = None
        if assignee == "manager":
            agent_id = self.db.scalar("SELECT id FROM agents WHERE role='manager' AND active ORDER BY id LIMIT 1")
        elif lead_id:
            agent_id = self.db.scalar("SELECT agent_id FROM leads WHERE id=%s", (lead_id,))
        # one open task with the same title per lead is enough
        existing = self.db.one(
            "SELECT * FROM tasks WHERE lead_id IS NOT DISTINCT FROM %s AND title=%s AND status='open'", (lead_id, title)
        )
        if existing:
            return serialize(existing)
        return serialize(
            self.db.one(
                "INSERT INTO tasks (lead_id, title, due_at, agent_id, priority, created_by) "
                "VALUES (%s,%s, now() + make_interval(mins => %s), %s,%s,%s) RETURNING *",
                (lead_id, title, int(due_in_minutes), agent_id, priority, created_by),
            )
        )

    def complete_task(self, task_id: int, actor: str) -> dict:
        t = self.db.one(
            "UPDATE tasks SET status='done', done_at=now() WHERE id=%s AND status='open' RETURNING *", (task_id,)
        )
        if not t:
            raise CRMError("Task not found or already done", 404)
        if t["lead_id"]:
            self.log(t["lead_id"], "task", f"Task done: {t['title']}", actor)
        return serialize(t)

    # ------------------------------------------------------------------ leads
    def get_lead(self, lead_id: int) -> dict:
        row = self.db.one(
            "SELECT l.*, a.name AS agent_name, a.phone AS agent_phone, a.email AS agent_email "
            "FROM leads l LEFT JOIN agents a ON a.id=l.agent_id WHERE l.id=%s",
            (lead_id,),
        )
        if not row:
            raise CRMError("Lead not found", 404)
        return serialize(row)

    def upsert_lead(self, data: dict[str, Any], actor: str = "automation") -> dict:
        """Create a lead, or attach a repeat enquiry to the open lead for the same person."""
        name = (data.get("name") or "").strip()
        phone = normalize_phone(data.get("phone"), data.get("country_code") or "1")
        email = normalize_email(data.get("email"))
        if not name or not (phone or email):
            raise CRMError("A name and a valid phone or email are required", 422)
        score, temp, why = (
            (int(data["score"]), data.get("temperature") or "warm", data.get("score_reasons") or [])
            if data.get("score") is not None
            else score_lead({**data, "phone": phone, "email": email})
        )
        with self.db.tx() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('lead-upsert'))")
            dup = conn.execute(
                "SELECT * FROM leads WHERE stage = ANY(%s) AND created_at > now() - interval '90 days' "
                "AND ((%s::text IS NOT NULL AND phone=%s) OR (%s::text IS NOT NULL AND lower(email)=%s)) "
                "ORDER BY id DESC LIMIT 1",
                (OPEN_STAGES, phone, phone, email, email),
            ).fetchone()
            if dup:
                fill = {k: v for k, v in (("email", email), ("phone", phone)) if v and not dup[k]}
                if fill:
                    sets = ", ".join(f"{k}=%s" for k in fill)
                    conn.execute(f"UPDATE leads SET {sets}, updated_at=now() WHERE id=%s", (*fill.values(), dup["id"]))
                conn.execute(
                    "UPDATE leads SET score=GREATEST(score, %s), updated_at=now() WHERE id=%s", (score, dup["id"])
                )
                self.log(
                    dup["id"],
                    "enquiry",
                    f"Repeat enquiry via {data.get('source') or 'website'}: "
                    f"{data.get('destination') or ''} {data.get('notes') or ''}".strip(),
                    actor,
                    {"payload": {k: str(v) for k, v in data.items()}},
                    conn,
                )
                lead_id, created = dup["id"], False
            else:
                row = conn.execute(
                    "INSERT INTO leads (name, email, phone, source, destination, trip_type, travel_date, return_date,"
                    " pax, budget, notes, score, temperature) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                    (
                        name[:120],
                        email,
                        phone,
                        data.get("source") or "website",
                        (data.get("destination") or "")[:120] or None,
                        data.get("trip_type") if data.get("trip_type") in TRIP_TYPES else None,
                        data.get("travel_date") or None,
                        data.get("return_date") or None,
                        max(1, min(50, int(data.get("pax") or 1))),
                        data.get("budget") or None,
                        (data.get("notes") or "")[:2000] or None,
                        score,
                        temp,
                    ),
                ).fetchone()
                lead_id, created = row["id"], True
                conn.execute("UPDATE leads SET ref=%s WHERE id=%s", (f"LD-{lead_id:06d}", lead_id))
                self.log(
                    lead_id,
                    "created",
                    f"Enquiry received via {data.get('source') or 'website'}. "
                    f"Score {score} ({temp}): " + "; ".join(why),
                    actor,
                    {"score_reasons": why},
                    conn,
                )
        lead = self.get_lead(lead_id)
        return {"lead": lead, "created": created, "duplicate": not created}

    def assign(self, lead_id: int, actor: str = "automation") -> dict:
        """Load-balanced round robin: fewest open leads, then longest since last assignment."""
        with self.db.tx() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('assign'))")
            lead = conn.execute("SELECT id, agent_id FROM leads WHERE id=%s FOR UPDATE", (lead_id,)).fetchone()
            if not lead:
                raise CRMError("Lead not found", 404)
            if lead["agent_id"]:
                agent = conn.execute("SELECT * FROM agents WHERE id=%s", (lead["agent_id"],)).fetchone()
            else:
                agent = conn.execute(
                    "SELECT a.*, (SELECT count(*) FROM leads l WHERE l.agent_id=a.id AND l.stage = ANY(%s)) AS load "
                    "FROM agents a WHERE a.active AND a.role='agent' "
                    "ORDER BY load ASC, a.last_assigned_at ASC NULLS FIRST, a.id LIMIT 1",
                    (OPEN_STAGES,),
                ).fetchone()
                if not agent:
                    raise CRMError("No active agents", 409)
                conn.execute("UPDATE leads SET agent_id=%s, updated_at=now() WHERE id=%s", (agent["id"], lead_id))
                conn.execute("UPDATE agents SET last_assigned_at=now() WHERE id=%s", (agent["id"],))
                self.log(
                    lead_id, "assigned", f"Assigned to {agent['name']} (load-balanced round robin)", actor, conn=conn
                )
        return {"agent": serialize({k: agent[k] for k in ("id", "name", "email", "phone")}), "lead_id": lead_id}

    def change_stage(self, lead_id: int, stage: str, actor: str, reason: str | None = None) -> dict:
        if stage not in STAGES:
            raise CRMError(f"Unknown stage '{stage}'", 422)
        lead = self.get_lead(lead_id)
        if lead["stage"] == stage:
            return lead
        sets = ["stage=%s", "updated_at=now()"]
        params: list[Any] = [stage]
        if stage == "lost":
            sets.append("lost_reason=%s")
            params.append(reason or "not specified")
        if stage in ("contacted", "qualified") and not lead["first_contact_at"]:
            sets.append("first_contact_at=now()")
        if stage in ("negotiation", "booked", "lost"):
            sets.append("next_followup_at=NULL")
        self.db.execute(f"UPDATE leads SET {', '.join(sets)} WHERE id=%s", (*params, lead_id))
        self.log(
            lead_id,
            "stage",
            f"Stage {STAGE_LABELS[lead['stage']]} → {STAGE_LABELS[stage]}" + (f" ({reason})" if reason else ""),
            actor,
            {"from": lead["stage"], "to": stage},
        )
        return self.get_lead(lead_id)

    def record_contact(self, lead_id: int, kind: str, text: str, actor: str) -> dict:
        """An agent logged a call / note. First human contact stops the SLA clock."""
        lead = self.get_lead(lead_id)
        self.log(lead_id, kind, text, actor)
        if kind in ("call", "whatsapp", "email") and not lead["first_contact_at"]:
            self.db.execute("UPDATE leads SET first_contact_at=now() WHERE id=%s", (lead_id,))
            if lead["stage"] == "new":
                self.change_stage(lead_id, "contacted", actor)
            self.db.execute(
                "UPDATE tasks SET status='done', done_at=now() WHERE lead_id=%s AND status='open' "
                "AND title LIKE 'Call new lead%%'",
                (lead_id,),
            )
        return self.get_lead(lead_id)

    def send_quote(self, lead_id: int, package: str, amount: float, actor: str) -> dict:
        if amount <= 0:
            raise CRMError("Quote amount must be positive", 422)
        lead = self.get_lead(lead_id)
        if lead["stage"] in ("booked", "travelling", "completed"):
            raise CRMError("Lead is already booked", 409)
        first = FOLLOWUP_STEPS[0][0]
        self.db.execute(
            "UPDATE leads SET stage='quote_sent', quote_package=%s, quote_amount=%s, quote_sent_at=now(), followup_step=0,"
            " next_followup_at=now() + make_interval(hours => %s), first_contact_at=COALESCE(first_contact_at, now()),"
            " updated_at=now() WHERE id=%s",
            (package[:200], amount, first, lead_id),
        )
        self.log(
            lead_id, "quote", f"Quote sent: {package} · ${amount:,.0f}", actor, {"package": package, "amount": amount}
        )
        self.emit("quote.sent", {"lead_id": lead_id})
        return self.get_lead(lead_id)

    def book(self, lead_id: int, data: dict[str, Any], actor: str) -> dict:
        lead = self.get_lead(lead_id)
        if lead["stage"] in ("booked", "travelling", "completed"):
            raise CRMError("Lead is already booked", 409)
        amount = float(data.get("amount") or lead.get("quote_amount") or 0)
        if amount <= 0:
            raise CRMError("Booking amount is required", 422)
        start = date.fromisoformat(
            str(data.get("travel_start") or lead.get("travel_date") or (now().date() + timedelta(days=30)))
        )
        end = date.fromisoformat(str(data.get("travel_end") or lead.get("return_date") or (start + timedelta(days=6))))
        if end < start:
            raise CRMError("Return date is before departure", 422)
        paid = float(data.get("paid") or round(amount * 0.3, 2))
        due = start - timedelta(days=21) if (start - now().date()).days > 25 else now().date() + timedelta(days=2)
        with self.db.tx() as conn:
            row = conn.execute(
                "INSERT INTO bookings (lead_id, package, amount, paid, travel_start, travel_end, balance_due_date,"
                " feedback_token) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                (
                    lead_id,
                    data.get("package") or lead.get("quote_package") or f"{lead.get('destination') or 'Trip'} package",
                    amount,
                    min(paid, amount),
                    start,
                    end,
                    due,
                    secrets.token_urlsafe(16),
                ),
            ).fetchone()
            conn.execute("UPDATE bookings SET ref=%s WHERE id=%s", (f"BK-{row['id']:06d}", row["id"]))
            conn.execute(
                "UPDATE leads SET stage='booked', next_followup_at=NULL, updated_at=now() WHERE id=%s", (lead_id,)
            )
            self.log(
                lead_id,
                "booking",
                f"Booked {start:%d %b}–{end:%d %b %Y} for ${amount:,.0f} (${paid:,.0f} deposit)",
                actor,
                conn=conn,
            )
        self.emit("booking.confirmed", {"lead_id": lead_id, "booking_id": row["id"]})
        return self.get_booking(row["id"])

    def get_booking(self, booking_id: int) -> dict:
        b = self.db.one(
            "SELECT b.*, l.name, l.email, l.phone, l.ref AS lead_ref FROM bookings b JOIN leads l "
            "ON l.id=b.lead_id WHERE b.id=%s",
            (booking_id,),
        )
        if not b:
            raise CRMError("Booking not found", 404)
        out = serialize(b)
        out["balance"] = round(out["amount"] - out["paid"], 2)
        return out

    def record_payment(self, booking_id: int, amount: float, actor: str) -> dict:
        b = self.get_booking(booking_id)
        if amount <= 0 or amount > b["balance"] + 0.01:
            raise CRMError("Payment must be between 0 and the balance due", 422)
        self.db.execute("UPDATE bookings SET paid=paid+%s WHERE id=%s", (amount, booking_id))
        self.log(b["lead_id"], "payment", f"Payment received ${amount:,.0f} on {b['ref']}", actor)
        return self.get_booking(booking_id)

    def submit_feedback(self, token: str, nps: int, comment: str) -> dict:
        if not 0 <= nps <= 10:
            raise CRMError("Score must be 0-10", 422)
        b = self.db.one("SELECT * FROM bookings WHERE feedback_token=%s", (token,))
        if not b:
            raise CRMError("Feedback link not valid", 404)
        if b["nps"] is not None:
            raise CRMError("Feedback already received, thank you!", 409)
        self.db.execute("UPDATE bookings SET nps=%s, feedback=%s WHERE id=%s", (nps, comment[:2000] or None, b["id"]))
        self.log(b["lead_id"], "feedback", f"NPS {nps}/10" + (f": {comment[:300]}" if comment else ""), "customer")
        self.emit("nps.submitted", {"lead_id": b["lead_id"], "booking_id": b["id"], "nps": nps})
        return {"ok": True}

    # ------------------------------------------------------------------ event outbox (CRM -> n8n)
    def emit(self, event: str, payload: dict) -> int:
        if event not in EVENT_ROUTES:
            raise ValueError(event)
        return self.db.scalar(
            "INSERT INTO events (event, payload) VALUES (%s,%s) RETURNING id", (event, Jsonb(payload))
        )
