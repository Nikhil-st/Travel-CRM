import json
from pathlib import Path

import httpx

from crm.automation import EventDispatcher
from crm.config import settings
from crm.seed import seed
from tests.conftest import AUTO, login


def test_pages_and_auth(client):
    assert client.get("/login").status_code == 200
    assert client.get("/enquire").status_code == 200
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/login"
    assert client.get("/api/dashboard").status_code == 401
    assert client.post("/api/auth/login", json={"email": "demo@tripdesk.demo", "password": "wrong"}).status_code == 401
    login(client)
    assert client.get("/").status_code == 200
    assert client.get("/api/me").json()["role"] == "demo"
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/api/nope").status_code == 404


def test_automation_api_requires_key(client):
    assert client.get("/api/automation/sla-breaches").status_code == 401
    assert client.get("/api/automation/sla-breaches", headers={"X-Automation-Key": "x"}).status_code == 401
    assert client.get("/api/automation/sla-breaches", headers=AUTO).json() == {"items": []}


def test_public_enquiry_goes_to_outbox(client, db):
    r = client.post("/api/public/enquiry", json={"name": "Ann Lee", "phone": "+1 212 555 0131", "pax": 2})
    assert r.status_code == 202
    ev = db.one("SELECT event, payload, status FROM events")
    assert ev["event"] == "lead.intake" and ev["payload"]["name"] == "Ann Lee" and ev["status"] == "pending"
    assert client.post("/api/public/enquiry", json={"name": "No Contact"}).status_code == 422
    # honeypot: accepted, silently dropped
    client.post("/api/public/enquiry", json={"name": "Bot", "email": "b@x.io", "website": "spam"})
    assert db.scalar("SELECT count(*) FROM events") == 1


def test_enquiry_rate_limit(client):
    codes = [
        client.post("/api/public/enquiry", json={"name": f"P{i}", "email": f"p{i}@example.com"}).status_code
        for i in range(8)
    ]
    assert codes[:6] == [202] * 6 and codes[6] == 429


def test_dashboard_flow_over_http(client, db):
    seed(db)
    login(client)
    d = client.get("/api/dashboard").json()
    assert d["kpis"]["leads_period"] > 10 and len(d["funnel"]) == 9 and d["agents"]
    lead = client.get("/api/leads?stage=new").json()[0]
    lid = lead["id"]
    assert (
        client.post(f"/api/leads/{lid}/activities", json={"type": "call", "text": "spoke"}).json()["stage"]
        == "contacted"
    )
    assert client.patch(f"/api/leads/{lid}", json={"stage": "booked"}).status_code == 422
    q = client.post(f"/api/leads/{lid}/quote", json={"package": "Bali 7n", "amount": 3000}).json()
    assert q["stage"] == "quote_sent"
    b = client.post(f"/api/leads/{lid}/book", json={"amount": 3000}).json()
    assert b["ref"].startswith("BK-")
    assert client.post(f"/api/bookings/{b['id']}/payments", json={"amount": 999999}).status_code == 422
    assert client.post(f"/api/bookings/{b['id']}/payments", json={"amount": b["balance"]}).json()["balance"] == 0
    detail = client.get(f"/api/leads/{lid}").json()
    assert {a["type"] for a in detail["activities"]} >= {"call", "quote", "booking", "payment"}
    assert "feedback_token" not in client.get("/api/bookings").json()[0]
    autos = client.get("/api/automations").json()
    assert len(autos["workflows"]) >= 15 and autos["events"]["pending"] >= 2


def test_feedback_page_and_submit(client, db):
    seed(db)
    token = db.scalar("SELECT feedback_token FROM bookings WHERE nps IS NULL LIMIT 1")
    assert client.get(f"/api/public/feedback/{token}").json()["done"] is False
    assert client.post(f"/api/public/feedback/{token}", json={"nps": 11}).status_code == 422
    assert client.post(f"/api/public/feedback/{token}", json={"nps": 10, "comment": "great"}).json()["ok"]
    assert client.get("/api/public/feedback/bad-token").status_code == 404
    assert db.scalar("SELECT count(*) FROM events WHERE event='nps.submitted'") == 1


def test_dispatcher_delivers_retries_and_never_loses_a_lead(crm, db, monkeypatch):
    calls = []

    def handler(request: httpx.Request):
        calls.append(json.loads(request.content))
        assert request.headers["x-automation-key"] == settings.automation_key
        return httpx.Response(500 if len(calls) == 1 else 200, json={"ok": True})

    d = EventDispatcher(crm)
    d.client = httpx.Client(transport=httpx.MockTransport(handler))
    crm.emit("lead.intake", {"name": "Zed", "phone": "+12125550140"})
    assert d.dispatch_once()
    ev = db.one("SELECT * FROM events")
    assert ev["status"] == "failed" and "HTTP 500" in ev["last_error"]
    db.execute("UPDATE events SET next_attempt_at=now()")
    assert d.dispatch_once()
    assert db.one("SELECT status FROM events")["status"] == "delivered"
    assert calls[-1]["event"] == "lead.intake" and calls[-1]["name"] == "Zed"

    # n8n down for good: after the last attempt the lead is still created and an error is queued
    d.client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    crm.emit("lead.intake", {"name": "Yan", "phone": "+12125550141"})
    for _ in range(EventDispatcher.MAX_ATTEMPTS):
        db.execute("UPDATE events SET next_attempt_at=now() WHERE status IN ('pending','failed')")
        d.dispatch_once()
    assert db.scalar("SELECT status FROM events WHERE payload->>'name'='Yan'") == "dead"
    assert db.scalar("SELECT count(*) FROM leads WHERE name='Yan' AND agent_id IS NOT NULL") == 1
    assert db.scalar("SELECT count(*) FROM automation_errors WHERE retry_target LIKE 'event:%%'") == 1


def test_workflow_bundle_is_consistent():
    wf_dir = Path(__file__).parent.parent / "n8n" / "workflows"
    files = sorted(wf_dir.glob("*.json"))
    assert len(files) == 18
    ids, paths = set(), set()
    creds = {c["id"] for c in json.loads((wf_dir.parent / "credentials.json").read_text())}
    for f in files:
        w = json.loads(f.read_text())
        assert w["id"] not in ids
        ids.add(w["id"])
        if w["id"] not in ("td99ErrorHandler", "td90SendMessage0"):
            assert w["settings"].get("errorWorkflow") == "td99ErrorHandler", w["name"]
        for n in w["nodes"]:
            for c in (n.get("credentials") or {}).values():
                assert c["id"] in creds, (w["name"], n["name"])
            if n["type"] == "n8n-nodes-base.webhook":
                key = (n["parameters"]["httpMethod"], n["parameters"]["path"])
                assert key not in paths, key
                paths.add(key)
                if n["parameters"]["path"] != "whatsapp":
                    assert n["parameters"].get("authentication") == "headerAuth", (w["name"], n["name"])
    assert "td90SendMessage0" in ids and "td99ErrorHandler" in ids
