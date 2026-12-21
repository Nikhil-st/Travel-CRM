"""HTTP API: dashboard (session auth), public pages, and the automation API used by n8n (shared key)."""

from __future__ import annotations

import contextlib
import logging
import time
from collections import defaultdict, deque
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field

from . import __version__
from .auth import COOKIE, SESSION_TTL, automation_auth, current_user, ensure_users, make_session, verify_password
from .automation import RUNNABLE, WORKFLOWS, Automation, EventDispatcher, trigger_workflow
from .config import settings
from .core import CRM, OPEN_STAGES, SOURCES, STAGE_LABELS, STAGES, TRIP_TYPES, CRMError, serialize
from .db import Database
from .messaging import TEMPLATES, Messenger
from .metrics import Metrics
from .seed import seed

log = logging.getLogger("crm")
WEB = Path(__file__).parent / "web"


# ---------------------------------------------------------------------------- models
class LoginIn(BaseModel):
    email: str = Field(..., max_length=200)
    password: str = Field(..., max_length=200)


class EnquiryIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    email: EmailStr | None = None
    phone: str | None = Field(None, max_length=30)
    destination: str | None = Field(None, max_length=120)
    trip_type: Literal["flight", "holiday", "hotel", "cruise"] | None = None
    travel_date: date | None = None
    return_date: date | None = None
    pax: int = Field(2, ge=1, le=50)
    budget: float | None = Field(None, ge=0, le=1_000_000)
    notes: str | None = Field(None, max_length=2000)
    source: str = Field("website", max_length=30)
    website: str | None = Field(None, max_length=200)  # honeypot


class LeadPatch(BaseModel):
    stage: str | None = None
    lost_reason: str | None = Field(None, max_length=200)
    agent_id: int | None = None


class ActivityIn(BaseModel):
    type: Literal["call", "note", "whatsapp", "email"] = "note"
    text: str = Field(..., min_length=1, max_length=2000)


class QuoteIn(BaseModel):
    package: str = Field(..., min_length=3, max_length=200)
    amount: float = Field(..., gt=0, le=1_000_000)


class BookIn(BaseModel):
    package: str | None = Field(None, max_length=200)
    amount: float | None = Field(None, gt=0, le=1_000_000)
    paid: float | None = Field(None, ge=0, le=1_000_000)
    travel_start: date | None = None
    travel_end: date | None = None


class PaymentIn(BaseModel):
    amount: float = Field(..., gt=0, le=1_000_000)


class FeedbackIn(BaseModel):
    nps: int = Field(..., ge=0, le=10)
    comment: str = Field("", max_length=2000)


class PrepareIn(BaseModel):
    template: str
    lead_id: int | None = None
    booking_id: int | None = None
    channels: list[Literal["whatsapp", "email"]] | None = None
    vars: dict | None = None
    workflow: str | None = None


class MessageLogIn(BaseModel):
    lead_id: int | None = None
    channel: Literal["whatsapp", "email"]
    template: str | None = None
    to: str | None = None
    subject: str | None = None
    body: str = ""
    status: Literal["sent", "simulated", "failed", "skipped"]
    live: bool = False
    provider_id: str | None = None
    error: str | None = None
    skip_reason: str | None = None
    workflow: str | None = None
    audience: str = "customer"


class InboundIn(BaseModel):
    channel: Literal["whatsapp", "email"]
    sender: str = Field(..., max_length=300)
    text: str = Field("", max_length=8000)
    subject: str | None = Field(None, max_length=500)
    provider_id: str | None = Field(None, max_length=200)


class RunIn(BaseModel):
    workflow: str = Field(..., max_length=80)
    status: Literal["success", "error", "partial"] = "success"
    items: int = 0
    execution_id: str | None = None
    note: str | None = Field(None, max_length=500)


class ErrorIn(BaseModel):
    workflow: str = Field(..., max_length=120)
    node: str | None = Field(None, max_length=200)
    message: str = Field(..., max_length=4000)
    execution_id: str | None = None
    execution_url: str | None = None
    retry_target: str | None = None
    payload: dict | None = None


class TaskIn(BaseModel):
    lead_id: int | None = None
    title: str = Field(..., max_length=200)
    due_in_minutes: int = Field(60, ge=0, le=60 * 24 * 30)
    assignee: Literal["agent", "manager"] = "agent"
    priority: Literal["low", "normal", "high"] = "normal"


# ---------------------------------------------------------------------------- helpers
class RateLimiter:
    def __init__(self, limit: int, window: float):
        self.limit, self.window, self.hits = limit, window, defaultdict(deque)

    def check(self, key: str) -> None:
        t = time.monotonic()
        q = self.hits[key]
        while q and t - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            raise HTTPException(429, "Too many requests, please try again shortly")
        q.append(t)


def ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")


def actor(user: dict) -> str:
    return user["name"]


# ---------------------------------------------------------------------------- app
def create_app(db: Database | None = None, start_worker: bool = True) -> FastAPI:
    limits = {
        "login": RateLimiter(10, 300),
        "enquiry": RateLimiter(6, 600),
        "feedback": RateLimiter(10, 600),
        "write": RateLimiter(240, 600),
    }

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        database = db or Database(settings.database_url, settings.schema)
        if db is None:
            database.open()
        app.state.db = database
        app.state.crm = CRM(database)
        ensure_users(database)
        if settings.seed and seed(database):
            log.info("demo data seeded")
        dispatcher = EventDispatcher(app.state.crm) if start_worker else None
        if start_worker:
            # on free hosting n8n sleeps too: knock once so it is warm by the time it is needed
            import threading

            from .automation import wait_for_n8n

            threading.Thread(target=wait_for_n8n, args=(5,), daemon=True).start()
        if dispatcher:
            dispatcher.start()
        app.state.dispatcher = dispatcher
        yield
        if dispatcher:
            dispatcher.stop()
        if db is None:
            database.close()

    app = FastAPI(
        title="TripDesk CRM",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        description="Travel sales CRM. Dashboard API (session) and automation API for n8n (X-Automation-Key).",
    )

    @app.exception_handler(CRMError)
    async def crm_error(_: Request, exc: CRMError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        return resp

    def crm(request: Request) -> CRM:
        return request.app.state.crm

    # ------------------------------------------------------------------ pages
    app.mount("/static", StaticFiles(directory=WEB), name="static")

    def page(name: str) -> FileResponse:
        return FileResponse(WEB / name, headers={"Cache-Control": "no-cache"})

    @app.get("/", include_in_schema=False)
    def home(request: Request):
        from .auth import read_session

        return page("app.html") if read_session(request.cookies.get(COOKIE)) else RedirectResponse("/login")

    @app.get("/login", include_in_schema=False)
    def login_page():
        return page("login.html")

    @app.get("/enquire", include_in_schema=False)
    def enquire_page():
        return page("enquire.html")

    @app.get("/feedback/{token}", include_in_schema=False)
    def feedback_page(token: str):
        return page("feedback.html")

    @app.get("/health", tags=["ops"])
    def health(request: Request):
        d: Database = request.app.state.db
        d.scalar("SELECT 1")
        pending = d.scalar("SELECT count(*) FROM events WHERE status IN ('pending','failed','delivering')")
        return {"status": "ok", "version": __version__, "pending_events": pending}

    # ------------------------------------------------------------------ auth
    @app.post("/api/auth/login", tags=["auth"])
    def login(body: LoginIn, request: Request, response: Response):
        limits["login"].check(ip(request))
        user = request.app.state.db.one("SELECT * FROM users WHERE email=%s", (body.email.strip().lower(),))
        if not user or not verify_password(body.password, user["password_hash"]):
            raise HTTPException(401, "Wrong email or password")
        response.set_cookie(
            COOKIE,
            make_session(user),
            max_age=SESSION_TTL,
            httponly=True,
            samesite="lax",
            secure=settings.public_url.startswith("https"),
        )
        return {"name": user["name"], "role": user["role"]}

    @app.post("/api/auth/logout", tags=["auth"])
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/auth/demo", tags=["auth"])
    def demo_info():
        from .auth import DEMO_EMAIL, DEMO_PASSWORD

        return {
            "enabled": settings.demo_login,
            "email": DEMO_EMAIL if settings.demo_login else None,
            "password": DEMO_PASSWORD if settings.demo_login else None,
        }

    # ------------------------------------------------------------------ public
    @app.post("/api/public/enquiry", tags=["public"], status_code=202)
    def public_enquiry(body: EnquiryIn, request: Request, c: CRM = Depends(crm)):
        limits["enquiry"].check(ip(request))
        if body.website:  # bots fill hidden fields
            return {"accepted": True}
        if not (body.email or body.phone):
            raise HTTPException(422, "Please give a phone number or email")
        payload = body.model_dump(mode="json", exclude={"website"})
        payload["source"] = body.source if body.source in SOURCES else "website"
        ev = c.emit("lead.intake", payload)
        return {
            "accepted": True,
            "reference": f"EV-{ev}",
            "message": "Thank you! A travel expert will contact you within 15 minutes.",
        }

    @app.post("/api/public/feedback/{token}", tags=["public"])
    def public_feedback(token: str, body: FeedbackIn, request: Request, c: CRM = Depends(crm)):
        limits["feedback"].check(ip(request))
        return c.submit_feedback(token, body.nps, body.comment.strip())

    @app.get("/api/public/feedback/{token}", tags=["public"])
    def public_feedback_info(token: str, request: Request):
        b = request.app.state.db.one(
            "SELECT b.package, b.travel_start, b.travel_end, b.nps, l.name FROM bookings b JOIN leads l ON l.id=b.lead_id "
            "WHERE b.feedback_token=%s",
            (token,),
        )
        if not b:
            raise HTTPException(404, "Feedback link not valid")
        return {"first_name": b["name"].split()[0], "package": b["package"], "done": b["nps"] is not None}

    # ------------------------------------------------------------------ dashboard API
    ui = APIRouter(prefix="/api", dependencies=[Depends(current_user)])

    @ui.get("/me", tags=["dashboard"])
    def me(user: dict = Depends(current_user)):
        return {**user, "n8n_url": settings.n8n_editor_url, "public_url": settings.public_url}

    @ui.get("/meta", tags=["dashboard"])
    def meta(request: Request):
        agents = request.app.state.db.all("SELECT id, name, role, active FROM agents ORDER BY role DESC, name")
        return {
            "stages": [{"key": s, "label": STAGE_LABELS[s]} for s in STAGES],
            "open_stages": OPEN_STAGES,
            "sources": SOURCES,
            "trip_types": TRIP_TYPES,
            "agents": agents,
            "channels": {
                "whatsapp": "live" if settings.whatsapp_live else "demo",
                "gmail": "live" if settings.gmail_live else "demo",
            },
            "sla_minutes": settings.sla_minutes,
        }

    @ui.get("/dashboard", tags=["dashboard"])
    def dashboard(request: Request, days: int = Query(7, ge=1, le=90)):
        return Metrics(request.app.state.db).dashboard(days)

    @ui.get("/leads", tags=["leads"])
    def leads(
        request: Request,
        stage: str | None = None,
        q: str | None = Query(None, max_length=100),
        agent_id: int | None = None,
        temperature: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ):
        where, params = ["true"], []
        if stage == "open":
            where.append("l.stage = ANY(%s)")
            params.append(OPEN_STAGES)
        elif stage:
            where.append("l.stage=%s")
            params.append(stage)
        if agent_id:
            where.append("l.agent_id=%s")
            params.append(agent_id)
        if temperature:
            where.append("l.temperature=%s")
            params.append(temperature)
        if q:
            where.append(
                "(l.name ILIKE %s OR l.email ILIKE %s OR l.phone ILIKE %s OR l.ref ILIKE %s OR l.destination ILIKE %s)"
            )
            params += [f"%{q}%"] * 5
        rows = request.app.state.db.all(
            "SELECT l.id, l.ref, l.name, l.email, l.phone, l.source, l.destination, l.trip_type, l.travel_date, l.pax,"
            " l.budget, l.stage, l.score, l.temperature, l.agent_id, a.name AS agent_name, l.created_at,"
            " l.first_contact_at, l.quote_amount, l.next_followup_at, l.last_activity_at, l.opted_out "
            f"FROM leads l LEFT JOIN agents a ON a.id=l.agent_id WHERE {' AND '.join(where)} "
            "ORDER BY l.created_at DESC LIMIT %s",
            (*params, limit),
        )
        return [serialize(r) for r in rows]

    @ui.get("/leads/{lead_id}", tags=["leads"])
    def lead_detail(lead_id: int, request: Request, c: CRM = Depends(crm)):
        d = request.app.state.db
        lead = c.get_lead(lead_id)
        lead["activities"] = [
            serialize(r)
            for r in d.all(
                "SELECT id, ts, type, actor, text FROM activities WHERE lead_id=%s ORDER BY ts DESC, id DESC LIMIT 200",
                (lead_id,),
            )
        ]
        lead["messages"] = [
            serialize(r)
            for r in d.all(
                "SELECT id, ts, direction, channel, template, to_addr, subject, body, status, mode, error FROM messages "
                "WHERE lead_id=%s ORDER BY ts DESC LIMIT 100",
                (lead_id,),
            )
        ]
        lead["tasks"] = [
            serialize(r)
            for r in d.all(
                "SELECT t.*, a.name AS agent_name FROM tasks t LEFT JOIN agents a ON a.id=t.agent_id WHERE lead_id=%s "
                "ORDER BY status, due_at",
                (lead_id,),
            )
        ]
        lead["bookings"] = [
            c.get_booking(r["id"]) for r in d.all("SELECT id FROM bookings WHERE lead_id=%s", (lead_id,))
        ]
        return lead

    @ui.post("/leads", tags=["leads"], status_code=202)
    def create_lead(body: EnquiryIn, c: CRM = Depends(crm)):
        """Manual entry goes through the same n8n intake as the website, so the rules are identical."""
        payload = body.model_dump(mode="json", exclude={"website"})
        payload["source"] = body.source if body.source in SOURCES else "phone"
        return {"accepted": True, "event_id": c.emit("lead.intake", payload)}

    @ui.patch("/leads/{lead_id}", tags=["leads"])
    def patch_lead(
        lead_id: int, body: LeadPatch, request: Request, user: dict = Depends(current_user), c: CRM = Depends(crm)
    ):
        limits["write"].check(ip(request))
        lead = c.get_lead(lead_id)
        if body.agent_id and body.agent_id != lead["agent_id"]:
            a = request.app.state.db.one("SELECT name FROM agents WHERE id=%s AND active", (body.agent_id,))
            if not a:
                raise HTTPException(422, "Unknown agent")
            request.app.state.db.execute("UPDATE leads SET agent_id=%s WHERE id=%s", (body.agent_id, lead_id))
            c.log(lead_id, "assigned", f"Reassigned to {a['name']}", actor(user))
        if body.stage:
            if body.stage in ("booked", "quote_sent"):
                raise HTTPException(422, "Use the Quote or Book action for this stage")
            c.change_stage(lead_id, body.stage, actor(user), body.lost_reason)
        return c.get_lead(lead_id)

    @ui.post("/leads/{lead_id}/activities", tags=["leads"])
    def add_activity(
        lead_id: int, body: ActivityIn, request: Request, user: dict = Depends(current_user), c: CRM = Depends(crm)
    ):
        limits["write"].check(ip(request))
        return c.record_contact(lead_id, body.type, body.text.strip(), actor(user))

    @ui.post("/leads/{lead_id}/quote", tags=["leads"])
    def quote(lead_id: int, body: QuoteIn, user: dict = Depends(current_user), c: CRM = Depends(crm)):
        return c.send_quote(lead_id, body.package.strip(), body.amount, actor(user))

    @ui.post("/leads/{lead_id}/book", tags=["leads"])
    def book(lead_id: int, body: BookIn, user: dict = Depends(current_user), c: CRM = Depends(crm)):
        return c.book(lead_id, body.model_dump(mode="json"), actor(user))

    @ui.get("/bookings", tags=["bookings"])
    def bookings(request: Request, status: str | None = None):
        rows = request.app.state.db.all(
            "SELECT b.*, l.name, l.ref AS lead_ref, a.name AS agent_name, b.amount - b.paid AS balance FROM bookings b "
            "JOIN leads l ON l.id=b.lead_id LEFT JOIN agents a ON a.id=l.agent_id "
            + ("WHERE b.status=%s " if status else "")
            + "ORDER BY b.travel_start DESC LIMIT 300",
            (status,) if status else (),
        )
        return [serialize({k: v for k, v in r.items() if k != "feedback_token"}) for r in rows]

    @ui.post("/bookings/{booking_id}/payments", tags=["bookings"])
    def payment(booking_id: int, body: PaymentIn, user: dict = Depends(current_user), c: CRM = Depends(crm)):
        return c.record_payment(booking_id, body.amount, actor(user))

    @ui.get("/messages", tags=["messages"])
    def messages(
        request: Request,
        direction: str | None = None,
        channel: str | None = None,
        limit: int = Query(200, ge=1, le=500),
    ):
        where, params = ["true"], []
        if direction in ("in", "out"):
            where.append("m.direction=%s")
            params.append(direction)
        if channel in ("whatsapp", "email"):
            where.append("m.channel=%s")
            params.append(channel)
        rows = request.app.state.db.all(
            "SELECT m.*, l.name AS lead_name, l.ref AS lead_ref FROM messages m LEFT JOIN leads l ON l.id=m.lead_id "
            f"WHERE {' AND '.join(where)} ORDER BY m.ts DESC LIMIT %s",
            (*params, limit),
        )
        return [serialize(r) for r in rows]

    @ui.get("/tasks", tags=["tasks"])
    def tasks(request: Request, status: str = "open"):
        rows = request.app.state.db.all(
            "SELECT t.*, l.name AS lead_name, l.ref AS lead_ref, a.name AS agent_name FROM tasks t "
            "LEFT JOIN leads l ON l.id=t.lead_id LEFT JOIN agents a ON a.id=t.agent_id WHERE t.status=%s "
            "ORDER BY CASE t.priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END, t.due_at LIMIT 300",
            (status,),
        )
        return [serialize(r) for r in rows]

    @ui.post("/tasks/{task_id}/done", tags=["tasks"])
    def task_done(task_id: int, user: dict = Depends(current_user), c: CRM = Depends(crm)):
        return c.complete_task(task_id, actor(user))

    @ui.get("/automations", tags=["automation"])
    def automations(request: Request):
        d = request.app.state.db
        stats = {
            r["workflow"]: r
            for r in d.all(
                "SELECT workflow, count(*) AS runs, count(*) FILTER (WHERE status='success') AS ok, max(ts) AS last_run,"
                " sum(items) AS items FROM automation_runs WHERE ts > now() - interval '7 days' GROUP BY workflow"
            )
        }
        out = []
        for w in WORKFLOWS:
            s = stats.get(w["key"])
            out.append(
                {
                    **w,
                    "runs_7d": s["runs"] if s else 0,
                    "ok_7d": s["ok"] if s else 0,
                    "items_7d": int(s["items"] or 0) if s else 0,
                    "last_run": s["last_run"].isoformat() if s else None,
                    "runnable": w["key"] in RUNNABLE,
                }
            )
        events = d.one(
            "SELECT count(*) FILTER (WHERE status IN ('pending','delivering')) AS pending,"
            " count(*) FILTER (WHERE status='failed') AS failed, count(*) FILTER (WHERE status='dead') AS dead,"
            " count(*) FILTER (WHERE status='delivered' AND ts > now() - interval '24 hours') AS delivered_24h "
            "FROM events"
        )
        recent = [serialize(r) for r in d.all("SELECT * FROM automation_runs ORDER BY ts DESC LIMIT 40")]
        return {
            "workflows": out,
            "events": events,
            "recent": recent,
            "heartbeat": d.kv_get("n8n_heartbeat"),
            "channels": {
                "whatsapp": "live" if settings.whatsapp_live else "demo",
                "gmail": "live" if settings.gmail_live else "demo",
            },
        }

    @ui.post("/automations/{key}/run", tags=["automation"])
    def run_workflow(key: str, request: Request):
        limits["write"].check(ip(request))
        return trigger_workflow(key)

    @ui.get("/errors", tags=["automation"])
    def errors(request: Request, status: str | None = None):
        rows = request.app.state.db.all(
            "SELECT * FROM automation_errors " + ("WHERE status=%s " if status else "") + "ORDER BY ts DESC LIMIT 200",
            (status,) if status else (),
        )
        return [serialize(r) for r in rows]

    @ui.post("/errors/{error_id}/retry", tags=["automation"])
    def retry_error(error_id: int, c: CRM = Depends(crm)):
        return Automation(c).requeue_error(error_id)

    @ui.post("/errors/{error_id}/resolve", tags=["automation"])
    def resolve_error(error_id: int, user: dict = Depends(current_user), c: CRM = Depends(crm)):
        return Automation(c).resolve_error(error_id, actor(user))

    @ui.get("/templates", tags=["messages"])
    def templates():
        return {
            k: {"audience": a, "channels": {ch: {"subject": s, "body": b} for ch, (s, b) in v.items()}}
            for k, (a, v) in TEMPLATES.items()
        }

    @ui.post("/demo/enquiry", tags=["demo"], status_code=202)
    def demo_enquiry(request: Request, c: CRM = Depends(crm)):
        """Generate a realistic enquiry and push it through the full n8n intake."""
        import random

        from .seed import FIRST, LAST, TRIPS

        limits["write"].check(ip(request))
        rng = random.Random()
        dest, ttype, base = rng.choice(TRIPS)
        pax = rng.choice([2, 2, 3, 4])
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        payload = {
            "name": name,
            "email": f"{name.lower().replace(' ', '.')}.{rng.randint(100, 999)}@example.com",
            "phone": f"+1{rng.choice(['212', '415', '646', '305'])}5550{rng.randint(100, 199)}",
            "destination": dest,
            "trip_type": ttype,
            "pax": pax,
            "budget": round(base * pax * rng.uniform(0.9, 1.5), -1),
            "travel_date": (date.today().toordinal() + rng.randint(10, 60)),
            "notes": rng.choice(
                ["Honeymoon, ocean view please", "Family trip, kids 6 and 9", "Need flexible cancellation", ""]
            ),
            "source": rng.choice(["website", "google_ads", "facebook", "referral"]),
        }
        payload["travel_date"] = date.fromordinal(payload["travel_date"]).isoformat()
        return {"accepted": True, "event_id": c.emit("lead.intake", payload), "name": name, "email": payload["email"]}

    app.include_router(ui)

    # ------------------------------------------------------------------ automation API (n8n)
    auto = APIRouter(prefix="/api/automation", dependencies=[Depends(automation_auth)], tags=["automation-api"])

    def A(request: Request) -> Automation:
        return Automation(request.app.state.crm)

    def M(request: Request) -> Messenger:
        return Messenger(request.app.state.crm)

    @auto.post("/leads/upsert")
    def a_upsert(body: dict, c: CRM = Depends(crm)):
        return c.upsert_lead(body, actor="automation")

    @auto.post("/leads/{lead_id}/assign")
    def a_assign(lead_id: int, c: CRM = Depends(crm)):
        return c.assign(lead_id)

    @auto.get("/leads/{lead_id}")
    def a_lead(lead_id: int, c: CRM = Depends(crm)):
        return c.get_lead(lead_id)

    @auto.post("/leads/{lead_id}/stage")
    def a_stage(lead_id: int, body: dict, c: CRM = Depends(crm)):
        return c.change_stage(lead_id, body.get("stage", ""), "automation", body.get("reason"))

    @auto.post("/activities")
    def a_activity(body: dict, c: CRM = Depends(crm)):
        c.log(int(body["lead_id"]), body.get("type", "automation"), str(body.get("text", ""))[:2000], "automation")
        return {"ok": True}

    @auto.post("/tasks")
    def a_task(body: TaskIn, c: CRM = Depends(crm)):
        return c.add_task(body.lead_id, body.title, body.due_in_minutes, body.assignee, body.priority)

    @auto.post("/messages/prepare")
    def a_prepare(body: PrepareIn, m: Messenger = Depends(M)):
        return {
            "messages": m.prepare(body.template, body.lead_id, body.booking_id, body.channels, body.vars, body.workflow)
        }

    @auto.post("/messages/log")
    def a_msglog(body: MessageLogIn, m: Messenger = Depends(M)):
        return m.log(body.model_dump())

    @auto.post("/inbound")
    def a_inbound(body: InboundIn, a: Automation = Depends(A)):
        return a.inbound(body.channel, body.sender, body.text, body.provider_id, body.subject)

    @auto.get("/sla-breaches")
    def a_sla(a: Automation = Depends(A)):
        return {"items": a.sla_breaches()}

    @auto.post("/sla/{lead_id}")
    def a_sla_mark(lead_id: int, body: dict, a: Automation = Depends(A)):
        return a.sla_mark(lead_id, body.get("action", "nudge"))

    @auto.get("/followups-due")
    def a_followups(a: Automation = Depends(A)):
        return {"items": a.followups_due()}

    @auto.post("/followups/{lead_id}/advance")
    def a_follow_adv(lead_id: int, a: Automation = Depends(A)):
        return a.followup_advance(lead_id)

    @auto.get("/payments-due")
    def a_payments(a: Automation = Depends(A)):
        return {"items": a.payments_due()}

    @auto.get("/pretravel-due")
    def a_pretravel(a: Automation = Depends(A)):
        return {"items": a.pretravel_due()}

    @auto.get("/posttrip-due")
    def a_posttrip(a: Automation = Depends(A)):
        return {"items": a.posttrip_due()}

    @auto.post("/bookings/{booking_id}/notice")
    def a_notice(booking_id: int, body: dict, a: Automation = Depends(A)):
        return a.mark_notice(booking_id, body.get("notice", ""))

    @auto.get("/bookings/{booking_id}")
    def a_booking(booking_id: int, c: CRM = Depends(crm)):
        b = c.get_booking(booking_id)
        b.pop("feedback_token", None)
        return b

    @auto.post("/nps/{booking_id}/route")
    def a_nps(booking_id: int, a: Automation = Depends(A)):
        return a.nps_route(booking_id)

    @auto.get("/winback-candidates")
    def a_winback(a: Automation = Depends(A)):
        return {"items": a.winback_candidates()}

    @auto.post("/winback/{lead_id}")
    def a_winback_mark(lead_id: int, a: Automation = Depends(A)):
        return a.winback_mark(lead_id)

    @auto.get("/report/daily")
    def a_report(a: Automation = Depends(A)):
        return a.daily_report()

    @auto.post("/runs")
    def a_run(body: RunIn, a: Automation = Depends(A)):
        return a.record_run(body.workflow, body.status, body.items, body.execution_id, body.note)

    @auto.post("/heartbeat")
    def a_heartbeat(body: dict, a: Automation = Depends(A)):
        return a.heartbeat(body)

    @auto.post("/errors")
    def a_error(body: ErrorIn, a: Automation = Depends(A)):
        return a.record_error(body.model_dump())

    @auto.get("/retry-plan")
    def a_retry_plan(a: Automation = Depends(A)):
        return {"items": a.retry_plan()}

    @auto.post("/errors/{error_id}/result")
    def a_retry_result(error_id: int, body: dict, a: Automation = Depends(A)):
        return a.retry_result(error_id, bool(body.get("ok")), body.get("note"))

    @auto.post("/events/{event_id}/redeliver")
    def a_redeliver(event_id: int, a: Automation = Depends(A)):
        return a.redeliver_event(event_id)

    app.include_router(auto)

    @app.get("/n8n", include_in_schema=False)
    def n8n_redirect():
        return RedirectResponse(settings.n8n_editor_url)

    @app.exception_handler(404)
    async def not_found(request: Request, exc):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": getattr(exc, "detail", "Not found")}, status_code=404)
        return HTMLResponse((WEB / "404.html").read_text(), status_code=404)

    return app
