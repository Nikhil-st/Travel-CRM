"""Demo data: a Noida sales team selling trips to US customers over the last 30 days.

All customer contact details are fictional (555-01xx numbers, example.com emails). The data is shaped so
that every scheduled workflow has real work on day one: due follow-ups, departures tomorrow, trips that
ended yesterday, balances due, and a few leads waiting past the call SLA.
"""

from __future__ import annotations

import random
import secrets
from datetime import date, datetime, timedelta

from .core import FOLLOWUP_STEPS, UTC, score_lead
from .db import Database, Jsonb

AGENTS = [
    ("Aarav Mehta", "agent"),
    ("Priya Sharma", "agent"),
    ("Rohan Verma", "agent"),
    ("Neha Kapoor", "agent"),
    ("Karan Singh", "agent"),
    ("Sana Qureshi", "manager"),
]
FIRST = [
    "James",
    "Emily",
    "Michael",
    "Sarah",
    "David",
    "Jessica",
    "Daniel",
    "Ashley",
    "Ryan",
    "Megan",
    "Kevin",
    "Lauren",
    "Brian",
    "Rachel",
    "Jason",
    "Nicole",
    "Anil",
    "Priyanka",
    "Raj",
    "Meera",
    "Carlos",
    "Sofia",
    "Ahmed",
    "Fatima",
    "Chris",
    "Amanda",
    "Tyler",
    "Olivia",
    "Ethan",
    "Grace",
]
LAST = [
    "Johnson",
    "Williams",
    "Brown",
    "Miller",
    "Davis",
    "Garcia",
    "Wilson",
    "Anderson",
    "Taylor",
    "Thomas",
    "Moore",
    "Martin",
    "Patel",
    "Shah",
    "Reddy",
    "Iyer",
    "Lopez",
    "Clark",
    "Lewis",
    "Walker",
    "Hall",
    "Young",
]
TRIPS = [
    ("Cancun", "holiday", 1800),
    ("Paris", "holiday", 2600),
    ("Rome & Florence", "holiday", 2900),
    ("Bali", "holiday", 2400),
    ("Dubai", "holiday", 2100),
    ("London", "flight", 950),
    ("Maldives", "holiday", 4200),
    ("Hawaii", "holiday", 2300),
    ("Las Vegas", "hotel", 700),
    ("Alaska", "cruise", 3100),
    ("Caribbean", "cruise", 1900),
    ("Tokyo", "holiday", 3000),
    ("New Delhi", "flight", 1250),
    ("Swiss Alps", "holiday", 3600),
    ("Goa", "holiday", 1500),
]
SOURCES = (
    ["website"] * 5 + ["google_ads"] * 4 + ["facebook"] * 2 + ["instagram", "referral", "referral", "phone", "partner"]
)


def seed(db: Database, rng: random.Random | None = None) -> bool:
    if db.scalar("SELECT count(*) FROM leads"):
        return False
    rng = rng or random.Random(26)
    now = datetime.now(UTC)
    today = now.date()
    with db.tx() as c:
        agent_ids = []
        for i, (name, role) in enumerate(AGENTS):
            first = name.split()[0].lower()
            aid = c.execute(
                "INSERT INTO agents (name, email, phone, role) VALUES (%s,%s,%s,%s) RETURNING id",
                (name, f"{first}@tripdesk.demo", f"+9198100000{i + 10}", role),
            ).fetchone()["id"]
            if role == "agent":
                agent_ids.append(aid)

        def lead(i: int, created: datetime, stage: str, **kw) -> int:
            dest, ttype, base = rng.choice(TRIPS)
            pax = rng.choice([1, 2, 2, 2, 3, 4, 4, 5, 6])
            budget = round(base * pax * rng.uniform(0.7, 1.4), -1)
            travel = created.date() + timedelta(days=rng.randint(12, 120))
            name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
            src = rng.choice(SOURCES)
            # 555-0100..0199 numbers are reserved for fiction
            area = ["212", "312", "415", "646", "713", "917", "305", "617"][i % 8]
            phone = f"+1{area}5550{100 + i % 100}" if rng.random() > 0.08 else None
            email = f"{name.lower().replace(' ', '.')}{i}@example.com"
            notes = rng.choice(
                [
                    "",
                    "Anniversary trip, prefers beach-front hotel",
                    "Need vegetarian meals",
                    "Flexible on dates, looking for best price",
                    "Travelling with two kids under 10",
                    "Business class if within budget",
                    "First time abroad, need visa help",
                ]
            )
            data = {
                "source": src,
                "pax": pax,
                "budget": budget,
                "travel_date": travel,
                "phone": phone,
                "email": email,
                "notes": notes,
            }
            sc, temp, why = score_lead(data, created.date())
            fields = {
                "name": name,
                "email": email,
                "phone": phone,
                "source": src,
                "destination": dest,
                "trip_type": ttype,
                "travel_date": travel,
                "return_date": travel + timedelta(days=rng.randint(4, 12)),
                "pax": pax,
                "budget": budget,
                "notes": notes or None,
                "stage": stage,
                "score": sc,
                "temperature": temp,
                "agent_id": rng.choice(agent_ids),
                "created_at": created,
                "updated_at": created,
                "last_activity_at": created,
            }
            fields.update(kw)
            cols = ", ".join(fields)
            lid = c.execute(
                f"INSERT INTO leads ({cols}) VALUES ({', '.join(['%s'] * len(fields))}) RETURNING id",
                tuple(fields.values()),
            ).fetchone()["id"]
            c.execute("UPDATE leads SET ref=%s WHERE id=%s", (f"LD-{lid:06d}", lid))
            c.execute(
                "INSERT INTO activities (lead_id, ts, type, actor, text, meta) VALUES (%s,%s,'created','automation',%s,%s)",
                (
                    lid,
                    created,
                    f"Enquiry received via {src}. Score {sc} ({temp}): " + "; ".join(why),
                    Jsonb({"score_reasons": why}),
                ),
            )
            c.execute(
                "INSERT INTO messages (lead_id, ts, direction, channel, template, to_addr, body, status, mode, workflow)"
                " VALUES (%s,%s,'out','whatsapp','welcome',%s,%s,'simulated','demo','01 · Lead capture & qualification')",
                (lid, created + timedelta(seconds=8), phone, f"Hi {name.split()[0]}, thanks for contacting TripDesk!"),
            )
            return lid

        n = 0
        for day in range(30, 0, -1):
            per_day = rng.randint(3, 7) if day > 3 else rng.randint(4, 8)
            for _ in range(per_day):
                n += 1
                created = now - timedelta(days=day, hours=rng.uniform(0, 20))
                contact = created + timedelta(minutes=max(1, rng.gauss(11, 8)))
                age = (now - created).days
                r = rng.random()
                if age > 20:
                    stage = rng.choices(["completed", "travelling", "booked", "lost", "negotiation"], [3, 1, 3, 5, 1])[
                        0
                    ]
                elif age > 8:
                    stage = rng.choices(["booked", "lost", "quote_sent", "negotiation", "qualified"], [4, 3, 4, 2, 2])[
                        0
                    ]
                else:
                    stage = rng.choices(
                        ["contacted", "qualified", "quote_sent", "negotiation", "booked", "lost"], [4, 3, 4, 2, 2, 1]
                    )[0]
                kw = {"first_contact_at": contact}
                if stage in ("quote_sent", "negotiation", "booked", "travelling", "completed") or (
                    stage == "lost" and r < 0.6
                ):
                    q_at = contact + timedelta(hours=rng.uniform(2, 30))
                    kw.update(quote_sent_at=q_at, quote_package="", quote_amount=None)
                if stage == "quote_sent":
                    step = min(len(FOLLOWUP_STEPS), max(0, (now - kw["quote_sent_at"]).days // 2))
                    kw.update(followup_step=step)
                    kw["next_followup_at"] = (
                        now - timedelta(minutes=rng.randint(5, 90))
                        if rng.random() < 0.35
                        else now + timedelta(hours=rng.randint(2, 40))
                    )
                if stage == "lost":
                    kw["lost_reason"] = rng.choice(
                        [
                            "price",
                            "booked elsewhere",
                            "no response to 3 follow-ups",
                            "dates not available",
                            "trip postponed",
                        ]
                    )
                lid = lead(n, created, stage, **kw)
                if "quote_sent_at" in kw:
                    row = c.execute("SELECT destination, pax, budget FROM leads WHERE id=%s", (lid,)).fetchone()
                    amount = round(float(row["budget"]) * rng.uniform(0.85, 1.05), -1)
                    pkg = f"{row['destination']} · {rng.randint(5, 10)} nights · {row['pax']} pax"
                    c.execute("UPDATE leads SET quote_amount=%s, quote_package=%s WHERE id=%s", (amount, pkg, lid))
                    if stage in ("booked", "travelling", "completed"):
                        booked_at = kw["quote_sent_at"] + timedelta(days=rng.uniform(0.5, 4))
                        if stage == "completed":
                            start = today - timedelta(days=rng.randint(6, 14))
                        elif stage == "travelling":
                            start = today - timedelta(days=rng.randint(1, 3))
                        else:
                            start = today + timedelta(days=rng.randint(9, 60))
                        end = start + timedelta(days=rng.randint(4, 9))
                        if stage == "travelling" and end < today:
                            end = today + timedelta(days=2)
                        paid = amount if stage != "booked" or rng.random() < 0.4 else round(amount * 0.3, 2)
                        notices = {"t7": "seed", "t1": "seed", "departed": "seed"} if stage != "booked" else {}
                        nps = None
                        if stage == "completed":
                            notices["feedback"] = "seed"
                            nps = (
                                rng.choices([10, 9, 8, 7, 6, 4], [5, 4, 3, 2, 1, 1])[0] if rng.random() < 0.7 else None
                            )
                        _booking(c, lid, pkg, amount, paid, start, end, booked_at, stage, notices, nps)

        # ---- shaped so each scheduled workflow has work right after deploy
        specials = [
            ("new", now - timedelta(minutes=19), None),  # SLA nudge
            ("new", now - timedelta(minutes=36), None),  # SLA escalation
            ("new", now - timedelta(minutes=4), None),  # fresh, inside SLA
        ]
        for stage, created, _ in specials:
            n += 1
            lead(n, created, stage)
        # departs tomorrow (T-1 and T-7), ended yesterday (feedback), balance due in 2 days, overdue
        shapes = [
            (today + timedelta(days=1), today + timedelta(days=7), 1.0, {"t7": "seed"}),
            (today + timedelta(days=5), today + timedelta(days=12), 0.3, {}),
            (
                today - timedelta(days=8),
                today - timedelta(days=1),
                1.0,
                {"t7": "seed", "t1": "seed", "departed": "seed"},
            ),
            (today + timedelta(days=20), today + timedelta(days=27), 0.3, {}),
            (today + timedelta(days=12), today + timedelta(days=18), 0.3, {}),
        ]
        for i, (start, end, paid_ratio, notices) in enumerate(shapes):
            n += 1
            created = now - timedelta(days=12 + i)
            stage = "completed" if end < today else "booked"
            lid = lead(
                n,
                created,
                "booked",
                first_contact_at=created + timedelta(minutes=7),
                quote_sent_at=created + timedelta(hours=5),
                quote_package="",
                quote_amount=None,
            )
            row = c.execute("SELECT destination, pax, budget FROM leads WHERE id=%s", (lid,)).fetchone()
            amount = round(float(row["budget"]), -1)
            pkg = f"{row['destination']} · {(end - start).days} nights · {row['pax']} pax"
            c.execute(
                "UPDATE leads SET quote_amount=%s, quote_package=%s, stage=%s WHERE id=%s",
                (amount, pkg, "travelling" if stage == "completed" else "booked", lid),
            )
            bid = _booking(
                c,
                lid,
                pkg,
                amount,
                round(amount * paid_ratio, 2),
                start,
                end,
                created + timedelta(days=1),
                "travelling" if stage == "completed" else "booked",
                notices,
                None,
            )
            if i == 3:
                c.execute("UPDATE bookings SET balance_due_date=%s WHERE id=%s", (today + timedelta(days=2), bid))
            if i == 4:
                c.execute("UPDATE bookings SET balance_due_date=%s WHERE id=%s", (today - timedelta(days=1), bid))
        for aid in agent_ids:
            c.execute(
                "UPDATE agents SET last_assigned_at=%s WHERE id=%s", (now - timedelta(minutes=rng.randint(5, 300)), aid)
            )
    return True


def _booking(
    c,
    lead_id: int,
    pkg: str,
    amount: float,
    paid: float,
    start: date,
    end: date,
    booked_at: datetime,
    stage: str,
    notices: dict,
    nps: int | None,
) -> int:
    status = {"completed": "completed", "travelling": "travelling"}.get(stage, "confirmed")
    due = start - timedelta(days=21)
    bid = c.execute(
        "INSERT INTO bookings (lead_id, package, amount, paid, travel_start, travel_end, balance_due_date, status, notices,"
        " feedback_token, nps, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (
            lead_id,
            pkg,
            amount,
            paid,
            start,
            end,
            due,
            status,
            Jsonb(notices),
            secrets.token_urlsafe(16),
            nps,
            booked_at,
        ),
    ).fetchone()["id"]
    c.execute("UPDATE bookings SET ref=%s WHERE id=%s", (f"BK-{bid:06d}", bid))
    c.execute(
        "INSERT INTO activities (lead_id, ts, type, actor, text) VALUES (%s,%s,'booking','agent',%s)",
        (lead_id, booked_at, f"Booked {start:%d %b}–{end:%d %b %Y} for ${amount:,.0f}"),
    )
    return bid
