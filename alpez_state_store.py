"""Persistencia del estado de Alpes entre invocaciones.

En un proceso vivo el estado cabe en memoria. En serverless cada petición puede
caer en una instancia nueva, así que el snapshot se guarda en una sola fila JSON
y se recarga al inicio de cada petición. Postgres (Neon/Render) en producción,
SQLite para pruebas locales: ambos cumplen el mismo contrato.

Las operaciones son bloqueantes a propósito: quien las llama las ejecuta en un
hilo aparte. Esperar un lock desde el event loop congela el servicio entero.
"""

import json
import sqlite3
from typing import Any, Dict, Optional

LOCK_ID = 918273
_PG_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS alpez_state ("
    "id integer PRIMARY KEY, "
    "payload jsonb NOT NULL, "
    "updated_at timestamptz NOT NULL DEFAULT now())"
)
_SQLITE_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS alpez_state ("
    "id integer PRIMARY KEY, "
    "payload text NOT NULL, "
    "updated_at text NOT NULL DEFAULT (datetime('now')))"
)


def dsn_from_env(environ: Dict[str, str]) -> Optional[str]:
    return environ.get("ALPEZ_DATABASE_URL") or environ.get("DATABASE_URL") or None


class StateStore:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.postgres = dsn.startswith(("postgres://", "postgresql://"))
        self._ensure_schema()

    def _connect(self):
        if self.postgres:
            import psycopg

            return psycopg.connect(self.dsn)
        path = self.dsn[len("sqlite:///"):] if self.dsn.startswith("sqlite:///") else self.dsn
        return sqlite3.connect(path, timeout=30, isolation_level=None)

    def _ensure_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute(_PG_SCHEMA if self.postgres else _SQLITE_SCHEMA)
            if self.postgres:
                conn.commit()
        finally:
            conn.close()

    def load(self) -> Dict[str, Any]:
        """Snapshot guardado, o vacío en la primera ejecución."""
        conn = self._connect()
        try:
            if self.postgres:
                cur = conn.cursor()
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
                cur.execute("SELECT payload::text FROM alpez_state WHERE id = 1")
                row = cur.fetchone()
                conn.commit()
                return json.loads(row[0]) if row else {}
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT payload FROM alpez_state WHERE id = 1").fetchone()
            conn.execute("COMMIT")
            return json.loads(row[0]) if row else {}
        finally:
            conn.close()

    def save(self, snapshot: Dict[str, Any]) -> None:
        payload = json.dumps(snapshot, ensure_ascii=False)
        conn = self._connect()
        try:
            if self.postgres:
                cur = conn.cursor()
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
                cur.execute(
                    "INSERT INTO alpez_state (id, payload) VALUES (1, %s::jsonb) "
                    "ON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload, updated_at = now()",
                    (payload,),
                )
                conn.commit()
            else:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO alpez_state (id, payload) VALUES (1, ?) "
                    "ON CONFLICT (id) DO UPDATE SET payload = excluded.payload, updated_at = datetime('now')",
                    (payload,),
                )
                conn.execute("COMMIT")
        except BaseException:
            try:
                if self.postgres:
                    conn.rollback()
                else:
                    conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()
