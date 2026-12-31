"""Database lifecycle.  python manage.py [start|stop|reset|ensure]
Runs a private PostgreSQL cluster in ./.pgdata on 127.0.0.1:5433, so nothing else on the computer is touched."""
import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

import psycopg

from app import db

ROOT = Path(__file__).resolve().parent
PGDATA = ROOT / ".pgdata"
SUPER = "ic_owner"


def tool(name):
    for folder in ["/opt/homebrew/opt/postgresql@16/bin", "/usr/local/opt/postgresql@16/bin", "/usr/lib/postgresql/16/bin",
                   *glob.glob("C:/Program Files/PostgreSQL/16/bin")]:
        found = shutil.which(name, path=folder)
        if found:
            return found
    found = shutil.which(name)
    if not found:
        sys.exit(f"PostgreSQL tool '{name}' not found. Install PostgreSQL 16.")
    return found


def running():
    return subprocess.run([tool("pg_ctl"), "-D", str(PGDATA), "status"], capture_output=True).returncode == 0


def clear_stale_lock():
    """After a crash or restart the lock file can name a process id that now belongs to another program."""
    lock = PGDATA / "postmaster.pid"
    if os.name == "posix" and lock.exists():
        pid = lock.read_text().split()[0]
        owner = subprocess.run(["ps", "-p", pid, "-o", "command="], capture_output=True, text=True).stdout
        if "postgres" not in owner:
            lock.unlink()


def start():
    clear_stale_lock()
    if not (PGDATA / "PG_VERSION").exists():
        subprocess.run([tool("initdb"), "-D", str(PGDATA), "-U", SUPER, "--auth=trust", "-E", "UTF8"], check=True,
                       capture_output=True)
    if not running():
        options = f"-p {db.PORT} -c listen_addresses=127.0.0.1 -c unix_socket_directories=''"
        env = {**os.environ, "LC_ALL": "en_US.UTF-8"}
        subprocess.run([tool("pg_ctl"), "-D", str(PGDATA), "-l", str(ROOT / "postgres.log"), "-o", options, "-w", "start"],
                       check=True, env=env, stdout=subprocess.DEVNULL)


def exists():
    with psycopg.connect(db.dsn(SUPER, "postgres")) as conn:
        return conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db.DBNAME,)).fetchone() is not None


def reset():
    """Drop and rebuild the database from the SQL files, then load the demo data."""
    start()
    with psycopg.connect(db.dsn(SUPER, "postgres"), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{db.DBNAME}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{db.DBNAME}"')
        for role in ("ic_app", "ic_readonly"):
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                conn.execute(f"CREATE ROLE {role} LOGIN")
        conn.execute("ALTER ROLE ic_readonly SET default_transaction_read_only = on")
    with psycopg.connect(db.dsn(SUPER)) as conn:          # whole schema in one transaction
        for path in sorted((ROOT / "db").glob("*.sql")):
            conn.execute(path.read_text())
    shutil.rmtree(ROOT / "uploads", ignore_errors=True)
    import seed
    seed.seed()
    print("Database rebuilt and demo data loaded.")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "ensure"
    if command == "start":
        start()
    elif command == "stop":
        if running():
            subprocess.run([tool("pg_ctl"), "-D", str(PGDATA), "-m", "fast", "stop"], check=True)
    elif command == "reset":
        reset()
    elif command == "ensure":
        start()
        if not exists():
            reset()
    else:
        sys.exit(__doc__)
