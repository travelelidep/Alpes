"""Vercel serverless entrypoint: exposes the FastAPI app as an ASGI handler."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpez_app_system_v4_connector_api_gateway import app  # noqa: E402,F401
