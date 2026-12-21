"""Message templates and preparation for the n8n "Send Message" workflow.

The CRM owns the wording and the rules (opt-out, missing contact details, quiet hours, live vs demo);
n8n owns the delivery (WhatsApp Cloud API node, Gmail node) and the retries.
"""

from __future__ import annotations

import html
from datetime import date
from string import Formatter
from typing import Any

from .config import settings
from .core import CRM, CRMError, in_quiet_hours

BRAND = "TripDesk"
MARKETING = {"followup_1", "followup_2", "followup_3", "winback"}
# templates that may legitimately go out more than once a day to the same lead
REPEATABLE = {"daily_report", "error_alert", "agent_inbound_reply", "sla_agent_nudge"}

# key: (audience, {channel: (subject, body)})
TEMPLATES: dict[str, tuple[str, dict[str, tuple[str | None, str]]]] = {
    "welcome": (
        "customer",
        {
            "whatsapp": (
                None,
                "Hi {first_name}, thanks for contacting {brand}! ✈️ {agent_first} from our travel team will call "
                "you shortly about your {trip_label}. Reply here anytime — reference {ref}.",
            ),
            "email": (
                "We've received your enquiry ({ref})",
                "Hi {first_name},\n\nThank you for your enquiry about {trip_label}. Your dedicated travel expert, "
                "{agent_name}, will contact you within 15 minutes during business hours.\n\n"
                "Your reference: {ref}\nTravellers: {pax}\nPreferred dates: {travel_dates}\n\n"
                "Talk soon,\nThe {brand} team",
            ),
        },
    ),
    "agent_new_lead": (
        "agent",
        {
            "whatsapp": (
                None,
                "🔔 New {temperature} lead {ref}: {name}, {trip_label}, {pax} pax, budget {budget_fmt}. "
                "Score {score}. Call within {sla} min: {phone}",
            ),
        },
    ),
    "quote": (
        "customer",
        {
            "email": (
                "Your {destination_or_trip} quote from {brand} ({ref})",
                "Hi {first_name},\n\nAs promised, here is your personalised quote:\n\n"
                "Package: {quote_package}\nTotal: {quote_fmt} for {pax} traveller(s)\nDates: {travel_dates}\n\n"
                "This price is held for 48 hours. Reply to this email or WhatsApp {agent_first} to confirm, "
                "or ask for changes — we're happy to tailor it.\n\nBest regards,\n{agent_name}\n{brand}",
            ),
            "whatsapp": (
                None,
                "Hi {first_name}, {agent_first} here from {brand}. I've emailed your quote for {quote_package} "
                "({quote_fmt}). Happy to walk you through it — when is a good time to talk?",
            ),
        },
    ),
    "followup_1": (
        "customer",
        {
            "whatsapp": (
                None,
                "Hi {first_name}, just checking you received your {destination_or_trip} quote ({quote_fmt}). "
                "Any questions I can answer? — {agent_first}, {brand}",
            ),
        },
    ),
    "followup_2": (
        "customer",
        {
            "email": (
                "Still thinking about {destination_or_trip}?",
                "Hi {first_name},\n\nPrices for your dates move quickly, so I wanted to check in on your quote for "
                "{quote_package} ({quote_fmt}).\n\nIf the budget or dates need adjusting, just reply and I'll send "
                "options. Flexible payment: confirm with a 30% deposit.\n\n{agent_name}\n{brand}",
            ),
        },
    ),
    "followup_3": (
        "customer",
        {
            "whatsapp": (
                None,
                "Hi {first_name}, last check-in from me about your {destination_or_trip} trip. Shall I keep "
                "the quote open, or would you like a different option? Reply STOP to opt out. — {agent_first}",
            ),
        },
    ),
    "booking_confirmed": (
        "customer",
        {
            "email": (
                "Booking confirmed: {package} ({booking_ref})",
                "Hi {first_name},\n\nGreat news — your trip is confirmed! 🎉\n\nBooking: {booking_ref}\n"
                "Package: {package}\nDates: {trip_dates}\nTotal: {amount_fmt}\nPaid: {paid_fmt}\n"
                "Balance: {balance_fmt} due by {balance_due}\n\nYour travel expert {agent_name} stays your single "
                "point of contact until you are back home.\n\nHappy travels,\nThe {brand} team",
            ),
            "whatsapp": (
                None,
                "🎉 Confirmed! {first_name}, your {package} ({trip_dates}) is booked. Booking {booking_ref}. "
                "Full details are in your email. — {brand}",
            ),
        },
    ),
    "payment_reminder": (
        "customer",
        {
            "email": (
                "Balance reminder for {booking_ref}",
                "Hi {first_name},\n\nA friendly reminder that the balance of {balance_fmt} for {package} is due on "
                "{balance_due}. Reply to this email or call {agent_first} to pay by card or bank transfer.\n\n{brand}",
            ),
            "whatsapp": (
                None,
                "Hi {first_name}, reminder: balance {balance_fmt} for booking {booking_ref} is due "
                "{balance_due}. Need a payment link? Just reply here.",
            ),
        },
    ),
    "pretravel_t7": (
        "customer",
        {
            "email": (
                "One week to go: your {package} checklist",
                "Hi {first_name},\n\nYour trip starts on {start_date}. Please check:\n"
                "• Passport valid 6+ months after return\n• Visa / ESTA / e-visa approved\n• Travel insurance\n"
                "• Airline check-in opens 24–48 h before departure\n\nAny questions, {agent_first} is one message "
                "away.\n\n{brand}",
            ),
        },
    ),
    "pretravel_t1": (
        "customer",
        {
            "whatsapp": (
                None,
                "✈️ {first_name}, you travel tomorrow! Online check-in should be open now. Keep passport and "
                "booking {booking_ref} handy. Have a wonderful trip! — {agent_first}, {brand}",
            ),
        },
    ),
    "posttrip_feedback": (
        "customer",
        {
            "email": (
                "Welcome back, {first_name}! How was {package}?",
                "Hi {first_name},\n\nWelcome home! We'd love to know how your trip went. It takes 20 seconds:\n\n"
                "{feedback_url}\n\nThank you for travelling with {brand}.",
            ),
            "whatsapp": (None, "Welcome back {first_name}! How was your trip? Rate us 0-10 here: {feedback_url} 🙏"),
        },
    ),
    "nps_promoter": (
        "customer",
        {
            "email": (
                "Thank you! Would you share your experience?",
                "Hi {first_name},\n\nThank you for the {nps}/10 — that made our day! Would you share a short review? "
                "It helps other travellers find us:\n\n{review_url}\n\nAs a thank-you, your next booking gets "
                "priority upgrades.\n\n{brand}",
            ),
        },
    ),
    "nps_detractor": (
        "customer",
        {
            "email": (
                "We're sorry — our manager will call you",
                "Hi {first_name},\n\nThank you for your honest feedback. We're sorry the trip did not meet "
                "expectations. Our sales manager will call you within one business day to make it right.\n\n{brand}",
            ),
        },
    ),
    "nps_passive": (
        "customer",
        {
            "email": (
                "Thanks for your feedback",
                "Hi {first_name},\n\nThank you for rating us {nps}/10. If there is one thing we could have done "
                "better, just reply — we read every message.\n\n{brand}",
            ),
        },
    ),
    "manager_detractor": (
        "manager",
        {
            "email": (
                "⚠️ Detractor feedback {booking_ref}: NPS {nps}",
                "Customer {name} ({phone}, {email}) rated {nps}/10 for {package}.\nComment: {feedback}\n\n"
                "A service recovery task has been created. Call within 24 hours.\n{lead_url}",
            ),
        },
    ),
    "winback": (
        "customer",
        {
            "whatsapp": (
                None,
                "Hi {first_name}, it's {brand}! Planning your next getaway? Our travel experts have new "
                "deals this month. Reply YES for a call, or STOP to opt out.",
            ),
        },
    ),
    "sla_agent_nudge": (
        "agent",
        {
            "whatsapp": (
                None,
                "⏰ SLA alert: lead {ref} ({name}, {temperature}) has waited {waited} min without a call. "
                "Please call now: {phone}",
            ),
        },
    ),
    "sla_manager_escalation": (
        "manager",
        {
            "email": (
                "Escalation: {ref} uncontacted for {waited} min",
                "Lead {ref} — {name} ({trip_label}, score {score}) was assigned to {agent_name} and has not been "
                "contacted for {waited} minutes. It has been reassigned to {new_agent}.\n{lead_url}",
            ),
            "whatsapp": (None, "🚨 {ref} uncontacted {waited} min. Reassigned from {agent_name} to {new_agent}."),
        },
    ),
    "agent_inbound_reply": (
        "agent",
        {
            "whatsapp": (None, '💬 {name} ({ref}) replied on {channel_label}: "{inbound_text}"'),
        },
    ),
    "optout_confirm": (
        "customer",
        {
            "whatsapp": (
                None,
                "You're unsubscribed from {brand} marketing messages. You'll still receive updates about "
                "active bookings.",
            ),
        },
    ),
    "daily_report": (
        "manager",
        {
            "email": ("{brand} daily sales report — {report_date}", "{report_text}"),
        },
    ),
    "error_alert": (
        "admin",
        {
            "email": (
                "[Automation] {workflow} failed",
                "Workflow: {workflow}\nNode: {node}\nError: {error}\n"
                "Execution: {execution_url}\nRetry: {retry_note}\n\nOpen the error queue: {errors_url}",
            ),
        },
    ),
}


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return ""


def render(text: str, ctx: dict[str, Any]) -> str:
    keys = {f for _, f, _, _ in Formatter().parse(text) if f}
    return text.format_map(_SafeDict({k: ("" if ctx.get(k) is None else ctx[k]) for k in keys}))


def _fmt_money(v: Any) -> str:
    return "—" if v in (None, "") else f"${float(v):,.0f}"


def _fmt_date(v: Any) -> str:
    if not v:
        return "flexible"
    d = v if isinstance(v, date) else date.fromisoformat(str(v)[:10])
    return d.strftime("%d %b %Y")


def email_html(subject: str, body: str) -> str:
    paras = "".join(
        f'<p style="margin:0 0 14px">{html.escape(p).replace(chr(10), "<br>")}</p>' for p in body.split("\n\n")
    )
    return (
        '<div style="background:#f4f6fb;padding:24px 0;font-family:Segoe UI,Arial,sans-serif">'
        '<div style="max-width:560px;margin:0 auto;background:#fff;border-radius:12px;overflow:hidden;'
        'border:1px solid #e3e8f0">'
        '<div style="background:#0f3d5e;color:#fff;padding:16px 24px;font-weight:700;font-size:18px">'
        f"✈ {BRAND}</div>"
        f'<div style="padding:24px;color:#1f2a37;font-size:15px;line-height:1.55">{paras}</div>'
        '<div style="padding:12px 24px;color:#7a8699;font-size:12px;border-top:1px solid #eef1f6">'
        f"{BRAND} · You are receiving this because you contacted us about a trip.</div></div></div>"
    )


class Messenger:
    def __init__(self, crm: CRM):
        self.crm = crm
        self.db = crm.db

    def context(self, lead_id: int | None, booking_id: int | None, extra: dict[str, Any]) -> dict[str, Any]:
        ctx: dict[str, Any] = {
            "brand": BRAND,
            "sla": settings.sla_minutes,
            "review_url": settings.review_url,
            "errors_url": f"{settings.public_url}/#/automations",
        }
        if lead_id:
            lead = self.crm.get_lead(lead_id)
            first = (lead["name"] or "there").split()[0]
            agent_name = lead.get("agent_name") or "our travel expert"
            trip = lead.get("destination") or (lead.get("trip_type") or "trip")
            ctx.update(lead)
            ctx.update(
                {
                    "first_name": first,
                    "agent_name": agent_name,
                    "agent_first": agent_name.split()[0],
                    "trip_label": f"{lead.get('trip_type') or 'trip'} to {lead['destination']}"
                    if lead.get("destination")
                    else (lead.get("trip_type") or "trip"),
                    "destination_or_trip": trip,
                    "budget_fmt": _fmt_money(lead.get("budget")),
                    "quote_fmt": _fmt_money(lead.get("quote_amount")),
                    "travel_dates": f"{_fmt_date(lead.get('travel_date'))}"
                    + (f" – {_fmt_date(lead.get('return_date'))}" if lead.get("return_date") else ""),
                    "lead_url": f"{settings.public_url}/#/leads/{lead_id}",
                }
            )
        if booking_id:
            b = self.crm.get_booking(booking_id)
            ctx.update(
                {
                    "booking_ref": b["ref"],
                    "package": b["package"],
                    "amount_fmt": _fmt_money(b["amount"]),
                    "paid_fmt": _fmt_money(b["paid"]),
                    "balance_fmt": _fmt_money(b["balance"]),
                    "balance_due": _fmt_date(b["balance_due_date"]),
                    "start_date": _fmt_date(b["travel_start"]),
                    "trip_dates": f"{_fmt_date(b['travel_start'])} – {_fmt_date(b['travel_end'])}",
                    "feedback_url": f"{settings.public_url}/feedback/{b['feedback_token']}",
                    "nps": b.get("nps"),
                    "feedback": b.get("feedback") or "(no comment)",
                }
            )
        ctx.update({k: v for k, v in extra.items() if v is not None})
        return ctx

    def prepare(
        self,
        template: str,
        lead_id: int | None = None,
        booking_id: int | None = None,
        channels: list[str] | None = None,
        vars: dict[str, Any] | None = None,
        workflow: str | None = None,
    ) -> list[dict[str, Any]]:
        if template not in TEMPLATES:
            raise CRMError(f"Unknown template '{template}'", 422)
        audience, variants = TEMPLATES[template]
        ctx = self.context(lead_id, booking_id, vars or {})
        lead = ctx if lead_id else {}
        out = []
        for channel in channels or list(variants):
            if channel not in variants:
                continue
            subject_t, body_t = variants[channel]
            to, skip = self._recipient(audience, channel, lead)
            if (
                not skip
                and lead_id
                and template not in REPEATABLE
                and self.db.scalar(
                    "SELECT 1 FROM messages WHERE lead_id=%s AND template=%s AND channel=%s AND direction='out' "
                    "AND status IN ('sent','simulated') AND ts > now() - interval '24 hours'",
                    (lead_id, template, channel),
                )
            ):
                # idempotency: a retried workflow must not message the customer twice
                skip = "already sent in the last 24 h"
            if not skip and audience == "customer":
                if lead.get("opted_out") and template in MARKETING:
                    skip = "customer opted out"
                elif template in MARKETING and in_quiet_hours():
                    skip = "quiet hours (21:00–09:00 customer time)"
            subject = render(subject_t, ctx) if subject_t else None
            body = render(body_t, ctx)
            out.append(
                {
                    "lead_id": lead_id,
                    "booking_id": booking_id,
                    "template": template,
                    "audience": audience,
                    "channel": channel,
                    "to": to,
                    "subject": subject,
                    "body": body,
                    "html": email_html(subject or "", body) if channel == "email" else None,
                    "live": settings.whatsapp_live if channel == "whatsapp" else settings.gmail_live,
                    "skip": bool(skip),
                    "skip_reason": skip,
                    "workflow": workflow,
                    # WhatsApp Cloud API wants the number without '+'
                    "wa_to": (to or "").lstrip("+") if channel == "whatsapp" else None,
                }
            )
        return out

    def _recipient(self, audience: str, channel: str, lead: dict) -> tuple[str | None, str | None]:
        if audience == "customer":
            to = lead.get("phone") if channel == "whatsapp" else lead.get("email")
        elif audience == "agent":
            to = lead.get("agent_phone") if channel == "whatsapp" else lead.get("agent_email")
        elif audience == "manager":
            to = settings.manager_phone if channel == "whatsapp" else settings.manager_email
        else:
            to = settings.manager_email
        return to, (None if to else f"no {'phone' if channel == 'whatsapp' else 'email'} on file")

    def log(self, item: dict[str, Any]) -> dict:
        status = item.get("status") or ("skipped" if item.get("skip") else "sent")
        row = self.db.one(
            "INSERT INTO messages (lead_id, direction, channel, template, to_addr, subject, body, status, mode,"
            " provider_id, error, workflow) VALUES (%s,'out',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id, ts",
            (
                item.get("lead_id"),
                item["channel"],
                item.get("template"),
                item.get("to"),
                item.get("subject"),
                item.get("body") or "",
                status,
                "live" if item.get("live") else "demo",
                item.get("provider_id"),
                (item.get("error") or item.get("skip_reason") or None),
                item.get("workflow"),
            ),
        )
        if item.get("lead_id") and status in ("sent", "simulated") and item.get("audience", "customer") == "customer":
            label = "WhatsApp" if item["channel"] == "whatsapp" else "Email"
            self.crm.log(
                item["lead_id"],
                item["channel"],
                f"{label} sent ({item.get('template')})" + (" [demo mode]" if not item.get("live") else ""),
                "automation",
                {"message_id": row["id"]},
            )
        return {"id": row["id"], "status": status}
