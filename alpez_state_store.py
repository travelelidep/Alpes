"""Persistencia del estado de Alpez entre invocaciones.

En un proceso vivo el estado cabe en memoria. En serverless cada petición puede
caer en una instancia nueva, así que el snapshot se guarda en una sola fila JSON
y se recarga al inicio de cada petición. Postgres (Neon/Supabase) en producción,
SQLite para pruebas locales: ambos cumplen el mismo contrato.
"""

import json
import sqlite3
from contextlib import contextmanager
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

    @contextmanager
    def locked_session(self, save: bool = True):
        """Serializa el acceso con un lock y entrega el snapshot a mutar in situ."""
        conn = self._connect()
        try:
            if self.postgres:
                cur = conn.cursor()
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
                cur.execute("SELECT payload::text FROM alpez_state WHERE id = 1")
                row = cur.fetchone()
                snapshot: Dict[str, Any] = json.loads(row[0]) if row else {}
                yield snapshot
                if save:
                    cur.execute(
                        "INSERT INTO alpez_state (id, payload) VALUES (1, %s::jsonb) "
                        "ON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload, updated_at = now()",
                        (json.dumps(snapshot, ensure_ascii=False),),
                    )
                conn.commit()
            else:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT payload FROM alpez_state WHERE id = 1").fetchone()
                snapshot = json.loads(row[0]) if row else {}
                yield snapshot
                if save:
                    conn.execute(
                        "INSERT INTO alpez_state (id, payload) VALUES (1, ?) "
                        "ON CONFLICT (id) DO UPDATE SET payload = excluded.payload, updated_at = datetime('now')",
                        (json.dumps(snapshot, ensure_ascii=False),),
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
