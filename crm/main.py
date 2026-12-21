"""Entry point: `tripdesk-crm`."""

from __future__ import annotations

import logging
import os

import uvicorn

from .api import create_app

app = create_app()


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(
        app,
        host=os.environ.get("CRM_HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT") or os.environ.get("CRM_PORT", "8000")),
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    run()
