import os
import secrets

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("QUIET_HOURS", "false")
os.environ.setdefault("AUTOMATION_KEY", "test-key")

from crm.api import create_app  # noqa: E402
from crm.config import settings  # noqa: E402
from crm.core import CRM  # noqa: E402
from crm.db import Database  # noqa: E402

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres@/tripdesk?host=/tmp&port=5433")


@pytest.fixture
def db():
    schema = f"t_{secrets.token_hex(4)}"
    d = Database(DB_URL, schema)
    d.open()
    yield d
    d.execute(f"DROP SCHEMA {schema} CASCADE")
    d.close()


@pytest.fixture
def crm(db):
    c = CRM(db)
    for i, (name, role) in enumerate(
        [("Agent A", "agent"), ("Agent B", "agent"), ("Agent C", "agent"), ("Boss", "manager")]
    ):
        db.execute(
            "INSERT INTO agents (name, email, phone, role) VALUES (%s,%s,%s,%s)",
            (name, f"a{i}@t.test", f"+9198000000{i:02d}", role),
        )
    return c


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(settings, "seed", False)
    monkeypatch.setattr(settings, "automation_key", "test-key")
    app = create_app(db, start_worker=False)
    with TestClient(app) as c:
        yield c


def login(client, email="demo@tripdesk.demo", password="demo1234"):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return client


AUTO = {"X-Automation-Key": "test-key"}
