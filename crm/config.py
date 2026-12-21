"""Runtime configuration, read once from the environment."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field


def _bool(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    database_url: str = field(
        default_factory=lambda: os.environ.get("DATABASE_URL", "postgresql://postgres@/tripdesk?host=/tmp&port=5433")
    )
    schema: str = field(default_factory=lambda: os.environ.get("CRM_SCHEMA", "crm"))
    # shared secret between the CRM and n8n (both directions)
    automation_key: str = field(default_factory=lambda: os.environ.get("AUTOMATION_KEY") or secrets.token_urlsafe(24))
    session_secret: str = field(default_factory=lambda: os.environ.get("SESSION_SECRET") or secrets.token_urlsafe(32))
    # where the CRM reaches n8n (its own service in production)
    n8n_url: str = field(default_factory=lambda: os.environ.get("N8N_URL", "http://127.0.0.1:5678").rstrip("/"))
    n8n_editor_url: str = field(
        default_factory=lambda: (
            os.environ.get("N8N_EDITOR_URL", os.environ.get("N8N_URL", "http://127.0.0.1:5678")).rstrip("/") + "/"
        )
    )
    public_url: str = field(default_factory=lambda: os.environ.get("PUBLIC_URL", "http://localhost:8000").rstrip("/"))
    admin_email: str = field(default_factory=lambda: os.environ.get("ADMIN_EMAIL", "admin@tripdesk.demo"))
    admin_password: str | None = field(default_factory=lambda: os.environ.get("ADMIN_PASSWORD"))
    demo_login: bool = field(default_factory=lambda: _bool("DEMO_LOGIN", True))
    # channels: demo mode logs to the outbox; live mode sends through the n8n WhatsApp / Gmail nodes
    whatsapp_live: bool = field(default_factory=lambda: _bool("WHATSAPP_LIVE"))
    gmail_live: bool = field(default_factory=lambda: _bool("GMAIL_LIVE"))
    manager_email: str = field(default_factory=lambda: os.environ.get("MANAGER_EMAIL", "sales.manager@tripdesk.demo"))
    manager_phone: str = field(default_factory=lambda: os.environ.get("MANAGER_PHONE", "+919810000001"))
    seed: bool = field(default_factory=lambda: _bool("CRM_SEED", True))
    sla_minutes: int = field(default_factory=lambda: int(os.environ.get("SLA_MINUTES", "15")))
    escalate_minutes: int = field(default_factory=lambda: int(os.environ.get("ESCALATE_MINUTES", "30")))
    quiet_hours: bool = field(default_factory=lambda: _bool("QUIET_HOURS", True))
    customer_tz: str = field(default_factory=lambda: os.environ.get("CUSTOMER_TZ", "America/New_York"))
    review_url: str = field(
        default_factory=lambda: os.environ.get("REVIEW_URL", "https://www.google.com/search?q=TripDesk+reviews")
    )


settings = Settings()
