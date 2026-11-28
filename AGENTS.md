# AGENTS.md — Alpez App v4 (Sistema NOB)

## Run

```bash
pip install -r requirements.txt
python -m uvicorn alpez_app_system_v4_connector_api_gateway:app --host 0.0.0.0 --port 12000
```

UI and API are served by the same process: `http://localhost:12000/`.
Interactive API docs: `http://localhost:12000/docs`.

## Layout

Files are flat and module names carry the `alpez_app_system_v4_` prefix, so the
gateway imports the orchestrator by its full filename:

- `alpez_app_system_v4_agents_orchestrator.py` — domain agents, NOB adapter, SHA-256 ledger.
- `alpez_app_system_v4_connector_api_gateway.py` — FastAPI app, REST endpoints, serves the UI at `/`.
- `alpez_app_system_v4_frontend_index.html` — single-page UI; all data comes from the API, no mock arrays.
- `alpez_app_system_v4_schema.sql` — PostgreSQL DDL. Not wired to the app: state is in memory.

## Invariants

- Price tiers are computed from cost in `AgentePosteo.generar_catalogo_alpez`: 1.24 retail,
  1.17 wholesale, 1.14 VIP. The VIP factor must stay above 1.1364, otherwise
  `AgenteAdministracion.MIN_MARGIN_PCT` (12%) rejects every 15+ unit order.
- Never hardcode prices in the frontend; it renders whatever `/api/v1/alpez/catalog` returns.
- Cash state, the approved dispatch queue and the ledger live in process memory, so a
  restart resets the demo and multiple workers would not share state. Run a single worker.

## Notes

- `Alpez_App_v4_Sistema_Completo_NOB.zip` is corrupt (binary bytes were replaced by UTF-8
  replacement characters). Use the four extracted source files instead.
- The container has no emoji font, so emoji render as empty boxes in this environment only.
