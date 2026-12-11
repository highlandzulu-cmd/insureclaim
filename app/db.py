"""Database access. Every unit of work is one transaction that declares who it acts for (used by RLS and audit)."""
import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

PORT = int(os.environ.get("IC_PG_PORT", "5433"))
DBNAME = os.environ.get("IC_PG_DB", "insureclaim")


def dsn(user="ic_app", dbname=DBNAME):
    return f"host=127.0.0.1 port={PORT} dbname={dbname} user={user}"


@contextmanager
def tx(role="", user_id=None, customer_id=None):
    """COMMIT when the block succeeds, ROLLBACK on any exception (psycopg's connection context)."""
    with psycopg.connect(dsn(), row_factory=dict_row) as conn:
        conn.execute(
            "SELECT set_config('app.role', %s, true), set_config('app.user_id', %s, true),"
            " set_config('app.customer_id', %s, true)",
            (role, str(user_id or ""), str(customer_id or "")),
        )
        yield conn


def message(error):
    """Readable text for a PostgreSQL error."""
    diag = getattr(error, "diag", None)
    return (diag.message_primary if diag else None) or str(error).splitlines()[0]


def vector(values):
    return "[" + ",".join(f"{v:.6f}" for v in values) + "]"
