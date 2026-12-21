"""Postgres access: a small connection pool pinned to the CRM schema, plus migrations."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")

MIGRATIONS: list[str] = [
    # 1: core model
    """
    CREATE TABLE IF NOT EXISTS users (
        id SERIAL PRIMARY KEY,
        email TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('admin','demo')),
        password_hash TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE TABLE IF NOT EXISTS agents (
        id SERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        email TEXT NOT NULL,
        phone TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'agent' CHECK (role IN ('agent','manager')),
        active BOOLEAN NOT NULL DEFAULT true,
        last_assigned_at TIMESTAMPTZ
    );
    CREATE TABLE IF NOT EXISTS leads (
        id SERIAL PRIMARY KEY,
        ref TEXT UNIQUE,
        name TEXT NOT NULL,
        email TEXT,
        phone TEXT,
        source TEXT NOT NULL DEFAULT 'website',
        destination TEXT,
        trip_type TEXT,
        travel_date DATE,
        return_date DATE,
        pax INT NOT NULL DEFAULT 1,
        budget NUMERIC(12,2),
        notes TEXT,
        stage TEXT NOT NULL DEFAULT 'new',
        score INT NOT NULL DEFAULT 0,
        temperature TEXT NOT NULL DEFAULT 'cold',
        agent_id INT REFERENCES agents(id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        first_contact_at TIMESTAMPTZ,
        last_activity_at TIMESTAMPTZ,
        quote_amount NUMERIC(12,2),
        quote_package TEXT,
        quote_sent_at TIMESTAMPTZ,
        followup_step INT NOT NULL DEFAULT 0,
        next_followup_at TIMESTAMPTZ,
        lost_reason TEXT,
        opted_out BOOLEAN NOT NULL DEFAULT false,
        sla_level INT NOT NULL DEFAULT 0,
        last_winback_at TIMESTAMPTZ
    );
    CREATE INDEX IF NOT EXISTS leads_stage_idx ON leads(stage);
    CREATE INDEX IF NOT EXISTS leads_phone_idx ON leads(phone);
    CREATE INDEX IF NOT EXISTS leads_email_idx ON leads(lower(email));
    CREATE INDEX IF NOT EXISTS leads_created_idx ON leads(created_at);
    CREATE TABLE IF NOT EXISTS bookings (
        id SERIAL PRIMARY KEY,
        ref TEXT UNIQUE,
        lead_id INT NOT NULL REFERENCES leads(id),
        package TEXT NOT NULL,
        amount NUMERIC(12,2) NOT NULL,
        paid NUMERIC(12,2) NOT NULL DEFAULT 0,
        currency TEXT NOT NULL DEFAULT 'USD',
        travel_start DATE NOT NULL,
        travel_end DATE NOT NULL,
        balance_due_date DATE,
        status TEXT NOT NULL DEFAULT 'confirmed',
        notices JSONB NOT NULL DEFAULT '{}'::jsonb,
        feedback_token TEXT UNIQUE,
        nps INT,
        feedback TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE TABLE IF NOT EXISTS activities (
        id BIGSERIAL PRIMARY KEY,
        lead_id INT NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
        ts TIMESTAMPTZ NOT NULL DEFAULT now(),
        type TEXT NOT NULL,
        actor TEXT NOT NULL,
        text TEXT NOT NULL,
        meta JSONB NOT NULL DEFAULT '{}'::jsonb
    );
    CREATE INDEX IF NOT EXISTS activities_lead_idx ON activities(lead_id, ts DESC);
    CREATE TABLE IF NOT EXISTS messages (
        id BIGSERIAL PRIMARY KEY,
        lead_id INT REFERENCES leads(id) ON DELETE CASCADE,
        ts TIMESTAMPTZ NOT NULL DEFAULT now(),
        direction TEXT NOT NULL CHECK (direction IN ('out','in')),
        channel TEXT NOT NULL CHECK (channel IN ('whatsapp','email')),
        template TEXT,
        to_addr TEXT,
        subject TEXT,
        body TEXT NOT NULL,
        status TEXT NOT NULL,
        mode TEXT NOT NULL DEFAULT 'demo',
        provider_id TEXT,
        error TEXT,
        workflow TEXT
    );
    CREATE INDEX IF NOT EXISTS messages_ts_idx ON messages(ts DESC);
    CREATE TABLE IF NOT EXISTS tasks (
        id SERIAL PRIMARY KEY,
        lead_id INT REFERENCES leads(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        due_at TIMESTAMPTZ NOT NULL,
        agent_id INT REFERENCES agents(id),
        priority TEXT NOT NULL DEFAULT 'normal',
        status TEXT NOT NULL DEFAULT 'open',
        created_by TEXT NOT NULL DEFAULT 'automation',
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        done_at TIMESTAMPTZ
    );
    CREATE TABLE IF NOT EXISTS automation_runs (
        id BIGSERIAL PRIMARY KEY,
        ts TIMESTAMPTZ NOT NULL DEFAULT now(),
        workflow TEXT NOT NULL,
        status TEXT NOT NULL,
        execution_id TEXT,
        items INT NOT NULL DEFAULT 0,
        note TEXT
    );
    CREATE INDEX IF NOT EXISTS runs_wf_idx ON automation_runs(workflow, ts DESC);
    CREATE TABLE IF NOT EXISTS automation_errors (
        id SERIAL PRIMARY KEY,
        ts TIMESTAMPTZ NOT NULL DEFAULT now(),
        workflow TEXT NOT NULL,
        node TEXT,
        message TEXT NOT NULL,
        execution_id TEXT,
        execution_url TEXT,
        retry_target TEXT,
        payload JSONB NOT NULL DEFAULT '{}'::jsonb,
        status TEXT NOT NULL DEFAULT 'open',
        retries INT NOT NULL DEFAULT 0,
        last_retry_at TIMESTAMPTZ,
        resolved_at TIMESTAMPTZ,
        resolution TEXT
    );
    CREATE TABLE IF NOT EXISTS events (
        id BIGSERIAL PRIMARY KEY,
        ts TIMESTAMPTZ NOT NULL DEFAULT now(),
        event TEXT NOT NULL,
        payload JSONB NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','delivering','delivered','failed','dead')),
        attempts INT NOT NULL DEFAULT 0,
        last_error TEXT,
        next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        delivered_at TIMESTAMPTZ
    );
    CREATE INDEX IF NOT EXISTS events_due_idx ON events(status, next_attempt_at);
    CREATE TABLE IF NOT EXISTS kv (
        key TEXT PRIMARY KEY,
        value JSONB NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    """,
]


class Database:
    def __init__(self, url: str, schema: str):
        if not _SCHEMA_RE.match(schema):
            raise ValueError("invalid schema name")
        self.schema = schema
        self.pool = ConnectionPool(
            url,
            min_size=1,
            max_size=6,
            open=False,
            timeout=15,
            kwargs={
                "row_factory": dict_row,
                "autocommit": True,
                "options": f"-c search_path={schema},public -c timezone=UTC",
            },
        )

    def open(self) -> None:
        self.pool.open(wait=True)
        self.pool.wait()
        with self.pool.connection() as conn:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema}")
        self.migrate()

    def close(self) -> None:
        self.pool.close()

    @contextmanager
    def tx(self) -> Iterator[Any]:
        """A transaction; yields the connection."""
        with self.pool.connection() as conn, conn.transaction():
            yield conn

    def all(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | dict = ()) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute(sql, params).fetchone()

    def scalar(self, sql: str, params: tuple | dict = ()) -> Any:
        row = self.one(sql, params)
        return None if row is None else next(iter(row.values()))

    def execute(self, sql: str, params: tuple | dict = ()) -> None:
        with self.pool.connection() as conn:
            conn.execute(sql, params)

    def migrate(self) -> None:
        with self.tx() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INT NOT NULL)")
            # one migrator at a time even if two processes boot together
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (self.schema,))
            current = conn.execute("SELECT max(version) AS v FROM schema_version").fetchone()["v"] or 0
            for i, sql in enumerate(MIGRATIONS[current:], start=current + 1):
                conn.execute(sql)
                conn.execute("INSERT INTO schema_version (version) VALUES (%s)", (i,))

    def kv_get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM kv WHERE key=%s", (key,))
        return default if row is None else row["value"]

    def kv_set(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO kv (key, value, updated_at) VALUES (%s, %s, now()) "
            "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()",
            (key, Jsonb(value)),
        )


__all__ = ["Database", "Jsonb"]
