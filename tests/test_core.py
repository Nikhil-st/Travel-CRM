from datetime import UTC, date, datetime, timedelta

import pytest

from crm.automation import Automation
from crm.core import CRMError, in_quiet_hours, normalize_email, normalize_phone, score_lead
from crm.messaging import Messenger


def test_phone_normalisation():
    assert normalize_phone("(212) 555-0123") == "+12125550123"
    assert normalize_phone("1-212-555-0123") == "+12125550123"
    assert normalize_phone("+91 98100 00010") == "+919810000010"
    assert normalize_phone("0091 9810000010") == "+919810000010"
    assert normalize_phone("9810000010", "91") == "+919810000010"
    assert normalize_phone("12") is None
    assert normalize_email(" Jane@Example.COM ") == "jane@example.com"
    assert normalize_email("not-an-email") is None


def test_score_is_explainable():
    s, t, why = score_lead(
        {
            "source": "referral",
            "pax": 2,
            "budget": 7000,
            "phone": "+1",
            "email": "a@b.co",
            "travel_date": date.today() + timedelta(days=20),
            "notes": "Honeymoon, ocean view please",
        }
    )
    assert (s, t) == (85, "hot")
    assert any("referral" in w for w in why) and any("30 days" in w for w in why)
    s, t, _ = score_lead({"source": "facebook", "pax": 1})
    assert t == "cold" and s == 8


def test_quiet_hours_window(monkeypatch):
    from crm.config import settings

    monkeypatch.setattr(settings, "quiet_hours", True)
    ny_noon = datetime(2026, 12, 21, 17, 0, tzinfo=UTC)  # 12:00 New York
    ny_night = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)  # 23:00 New York
    assert not in_quiet_hours(ny_noon)
    assert in_quiet_hours(ny_night)


def test_upsert_dedupes_open_leads_and_merges_contact(crm):
    a = crm.upsert_lead({"name": "Jane Roe", "phone": "212 555 0101", "destination": "Bali"})
    assert a["created"] and a["lead"]["ref"].startswith("LD-")
    b = crm.upsert_lead({"name": "Jane Roe", "phone": "+12125550101", "email": "jane@example.com"})
    assert b["duplicate"] and b["lead"]["id"] == a["lead"]["id"]
    assert b["lead"]["email"] == "jane@example.com"  # filled in from the repeat enquiry
    crm.change_stage(a["lead"]["id"], "lost", "test", "price")
    c = crm.upsert_lead({"name": "Jane Roe", "phone": "+12125550101"})
    assert c["created"]  # a lost lead doesn't swallow a new enquiry
    with pytest.raises(CRMError):
        crm.upsert_lead({"name": "No Contact"})


def test_round_robin_balances_load(crm):
    agents = []
    for i in range(6):
        lead = crm.upsert_lead({"name": f"L{i}", "phone": f"+1212555{1000 + i}"})["lead"]
        agents.append(crm.assign(lead["id"])["agent"]["name"])
    assert sorted(agents) == ["Agent A", "Agent A", "Agent B", "Agent B", "Agent C", "Agent C"]
    assert "Boss" not in agents
    # assigning twice keeps the same agent
    assert crm.assign(lead["id"])["agent"]["name"] == agents[-1]


def test_sales_flow_emits_events_and_stops_sla(crm, db):
    lead = crm.upsert_lead({"name": "Sam", "phone": "+12125550111", "email": "sam@example.com"})["lead"]
    crm.assign(lead["id"])
    crm.add_task(lead["id"], "Call new lead within 15 min", 15)
    crm.record_contact(lead["id"], "call", "spoke", "agent")
    l2 = crm.get_lead(lead["id"])
    assert l2["stage"] == "contacted" and l2["first_contact_at"]
    assert db.scalar("SELECT status FROM tasks WHERE lead_id=%s", (lead["id"],)) == "done"
    crm.send_quote(lead["id"], "Bali 7n", 4200, "agent")
    assert crm.get_lead(lead["id"])["stage"] == "quote_sent"
    b = crm.book(lead["id"], {"amount": 4200, "travel_start": str(date.today() + timedelta(days=40))}, "agent")
    assert b["paid"] == 1260 and b["balance"] == 2940
    assert b["balance_due_date"] == str(date.today() + timedelta(days=19))
    with pytest.raises(CRMError):
        crm.book(lead["id"], {"amount": 1}, "agent")
    events = [r["event"] for r in db.all("SELECT event FROM events ORDER BY id")]
    assert events == ["quote.sent", "booking.confirmed"]


def test_sla_levels_fire_once(crm, db):
    a = Automation(crm)
    lead = crm.upsert_lead({"name": "Late", "phone": "+12125550112"})["lead"]
    crm.assign(lead["id"])
    db.execute("UPDATE leads SET created_at=now() - interval '20 minutes' WHERE id=%s", (lead["id"],))
    assert [x["action"] for x in a.sla_breaches()] == ["nudge"]
    a.sla_mark(lead["id"], "nudge")
    assert a.sla_breaches() == []
    db.execute("UPDATE leads SET created_at=now() - interval '40 minutes' WHERE id=%s", (lead["id"],))
    assert [x["action"] for x in a.sla_breaches()] == ["escalate"]
    r = a.sla_mark(lead["id"], "escalate")
    assert r["new_agent"] != r["previous_agent"]
    assert a.sla_breaches() == []


def test_followup_sequence_then_lost(crm, db):
    a = Automation(crm)
    lead = crm.upsert_lead({"name": "Q", "phone": "+12125550113"})["lead"]
    crm.send_quote(lead["id"], "Paris", 3000, "agent")
    templates = []
    for _ in range(4):
        db.execute("UPDATE leads SET next_followup_at=now() - interval '1 minute' WHERE id=%s", (lead["id"],))
        due = a.followups_due()
        assert len(due) == 1
        templates.append(due[0]["template"] or due[0]["action"])
        a.followup_advance(lead["id"])
    assert templates == ["followup_1", "followup_2", "followup_3", "close"]
    assert crm.get_lead(lead["id"])["stage"] == "lost"


def test_inbound_reply_pauses_sequence_and_stop_opts_out(crm, db):
    a = Automation(crm)
    lead = crm.upsert_lead({"name": "R", "phone": "+12125550114", "email": "r@example.com"})["lead"]
    crm.send_quote(lead["id"], "Rome", 2500, "agent")
    r = a.inbound("whatsapp", "12125550114", "Can you do better?", "wamid.1")
    assert r["action"] == "notify_agent"
    assert crm.get_lead(lead["id"])["stage"] == "negotiation"
    assert a.inbound("whatsapp", "12125550114", "Can you do better?", "wamid.1")["duplicate"]
    assert a.inbound("email", "R <r@example.com>", "STOP")["action"] == "opt_out"
    assert crm.get_lead(lead["id"])["opted_out"]
    assert a.inbound("whatsapp", "+13055550199", "hello")["action"] == "new_lead"


def test_booking_notices_are_idempotent(crm, db):
    a = Automation(crm)
    lead = crm.upsert_lead({"name": "T", "phone": "+12125550115"})["lead"]
    b = crm.book(
        lead["id"],
        {
            "amount": 2000,
            "travel_start": str(date.today() + timedelta(days=1)),
            "travel_end": str(date.today() + timedelta(days=5)),
        },
        "agent",
    )
    due = {x["notice"] for x in a.pretravel_due()}
    assert due == {"t7", "t1"}
    a.mark_notice(b["id"], "t7")
    a.mark_notice(b["id"], "t1")
    assert a.pretravel_due() == []
    db.execute("UPDATE bookings SET travel_start=current_date - 6, travel_end=current_date - 1 WHERE id=%s", (b["id"],))
    assert [x["notice"] for x in a.pretravel_due()] == []  # trip already over: no departure notice
    assert [x["notice"] for x in a.posttrip_due()] == ["feedback"]
    a.mark_notice(b["id"], "feedback")
    assert crm.get_lead(lead["id"])["stage"] == "completed"
    assert a.posttrip_due() == []


def test_nps_routing(crm, db):
    a = Automation(crm)
    lead = crm.upsert_lead({"name": "N", "phone": "+12125550116"})["lead"]
    b = crm.book(lead["id"], {"amount": 2000}, "agent")
    token = db.scalar("SELECT feedback_token FROM bookings WHERE id=%s", (b["id"],))
    crm.submit_feedback(token, 3, "late transfer")
    with pytest.raises(CRMError):
        crm.submit_feedback(token, 10, "")
    r = a.nps_route(b["id"])
    assert r["group"] == "detractor"
    assert db.scalar("SELECT count(*) FROM tasks t JOIN agents g ON g.id=t.agent_id WHERE g.role='manager'") == 1


def test_message_rules(crm, db, monkeypatch):
    from crm.config import settings

    m = Messenger(crm)
    lead = crm.upsert_lead({"name": "Mia Lane", "phone": "+12125550117"})["lead"]
    crm.assign(lead["id"])
    w = m.prepare("welcome", lead["id"])
    assert {x["channel"] for x in w} == {"whatsapp", "email"}
    wa = next(x for x in w if x["channel"] == "whatsapp")
    em = next(x for x in w if x["channel"] == "email")
    assert not wa["skip"] and wa["wa_to"] == "12125550117" and "Mia" in wa["body"]
    assert em["skip"] and em["skip_reason"] == "no email on file"
    m.log({**wa, "status": "simulated"})
    assert m.prepare("welcome", lead["id"], channels=["whatsapp"])[0]["skip_reason"] == "already sent in the last 24 h"
    agent = m.prepare("agent_new_lead", lead["id"])[0]
    assert agent["to"].startswith("+9198") and lead["ref"] in agent["body"]
    db.execute("UPDATE leads SET opted_out=true WHERE id=%s", (lead["id"],))
    assert m.prepare("winback", lead["id"])[0]["skip_reason"] == "customer opted out"
    monkeypatch.setattr(settings, "quiet_hours", True)
    monkeypatch.setattr("crm.messaging.in_quiet_hours", lambda: True)
    db.execute("UPDATE leads SET opted_out=false WHERE id=%s", (lead["id"],))
    assert "quiet hours" in m.prepare("followup_1", lead["id"])[0]["skip_reason"]
    with pytest.raises(CRMError):
        m.prepare("nope", lead["id"])


def test_error_queue_retry_backoff_and_dead_letter(crm, db):
    a = Automation(crm)
    e = a.record_error({"workflow": "02 · Speed-to-lead SLA monitor", "node": "Get due work", "message": "ECONNRESET"})
    assert e["retry_target"] == "run:sla-monitor"
    dup = a.record_error({"workflow": "02 · Speed-to-lead SLA monitor", "message": "ECONNRESET"})
    assert dup["duplicate"]
    plan = a.retry_plan()
    assert plan == [
        {
            "error_id": e["id"],
            "workflow": "02 · Speed-to-lead SLA monitor",
            "kind": "run",
            "attempt": 1,
            "path": "run-sla-monitor",
        }
    ]
    assert a.retry_result(e["id"], False)["status"] == "retrying"
    assert a.retry_plan() == []  # backoff
    db.execute("UPDATE automation_errors SET last_retry_at=now() - interval '1 hour' WHERE id=%s", (e["id"],))
    a.retry_result(e["id"], False)
    assert a.retry_result(e["id"], False) == {"id": e["id"], "status": "dead", "alert": True}
    assert a.requeue_error(e["id"])["status"] == "retrying"
    assert a.retry_result(e["id"], True)["status"] == "resolved"
    manual = a.record_error({"workflow": "unknown wf", "message": "x"})
    assert not manual["retryable"]
