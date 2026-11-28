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
- `alpez_app_system_v4_schema.sql` — PostgreSQL DDL. Not wired to the app: state lives in memory or in the `alpez_state` snapshot row.
- `alpez_state_store.py` — snapshot persistence (Postgres/SQLite) used to survive restarts and serverless cold starts.
- `api/index.py` + `vercel.json` — Vercel entrypoint: the same FastAPI app as a serverless function.

## Persistence

Without `DATABASE_URL` or `ALPEZ_DATABASE_URL` the state lives only in memory: fine
for local development and for a single-process demo. In serverless every request may
land on a fresh instance, so the state is stored as one JSON row (`alpez_state`) and
reloaded at the start of each request.

- Postgres (Neon, Supabase): `postgres://...` DSN, needs `psycopg`.
- SQLite: `sqlite:///path/file.db`, handy for testing the restart path locally.

Access is serialized with `pg_advisory_xact_lock` (Postgres) or `BEGIN IMMEDIATE`
(SQLite), so two concurrent requests cannot overwrite each other's writes.

## Production

- URL: https://alpez-app-v4.onrender.com — Render web service `alpez-app-v4`
  (`srv-dc5knd17lnhs73cbg2bg`), free plan, region oregon, repo `travelelidep/Alpez`, branch `main`.
- Database: Render Postgres `alpez-db` (`dpg-dc5knt97lnhs73cbi5og-a`), injected as `DATABASE_URL`.
- Free plan sleeps after ~15 min idle; the first request then takes 30-50 s. That is not a bug.
- The free Postgres expires 30 days after creation; upgrade it or point `DATABASE_URL` at another
  Postgres before then.
- `vercel.json` + `api/index.py` are kept as an alternative serverless target; nothing deploys with them today.

## PWA y avisos al despacho

- `manifest.json`, `sw.js`, `icon-192.png`, `icon-512.png` los sirve el gateway; la app se instala
  desde el navegador del teléfono en modo standalone.
- El service worker nunca cachea `/api/*`: un precio o stock viejo en caja es peor que un error.
- `ALPEZ_WHATSAPP_DESPACHO` (solo dígitos, con código de país) habilita el botón de WhatsApp en el
  resumen del pedido. Sin esa variable el panel muestra la instrucción en vez del botón.

## Invariants

- Price tiers are computed from cost in `AgentePosteo.generar_catalogo_alpez`: 1.24 retail,
  1.17 wholesale, 1.14 VIP. The VIP factor must stay above 1.1364, otherwise
  `AgenteAdministracion.MIN_MARGIN_PCT` (12%) rejects every 15+ unit order.
- Never hardcode prices in the frontend; it renders whatever `/api/v1/alpez/catalog` returns.
- Without a database DSN, cash state, the dispatch queue and the ledger live in process
  memory: a restart resets the demo and multiple workers would not share state. Either
  set `DATABASE_URL` or run a single worker.

## Notes

- `Alpez_App_v4_Sistema_Completo_NOB.zip` is corrupt (binary bytes were replaced by UTF-8
  replacement characters). Use the four extracted source files instead.
- The container has no emoji font, so emoji render as empty boxes in this environment only.
