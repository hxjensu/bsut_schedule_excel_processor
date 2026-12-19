#!/usr/bin/env python3
"""Simple migration runner for excel_processor.

Scans SQL files in this directory and applies them in order, recording
applied filenames in `excel_processor_migrations` table in Postgres.

Usage: set `DATABASE_URL` env var or ensure `.env.local` at project root
contains `DATABASE_URL=...`, then run this script. Production deployments may
provide `DATABASE_URL_FILE` instead of placing the database URL in the process
environment.
"""
import os
import sys
from pathlib import Path
import psycopg2
from sqlalchemy.engine import make_url
from src.secret_env import load_secret_environment


def load_database_url() -> str | None:
    # Resolve mounted secrets before consulting the environment. This keeps the
    # migration runner consistent with the application configuration and makes
    # a configured but unreadable secret fail closed.
    try:
        load_secret_environment()
    except (OSError, ValueError) as exc:
        print(f"Could not load configured secret files: {type(exc).__name__}", file=sys.stderr)
        return None

    if os.environ.get("DISCOVERY_ENABLED") == "1":
        import discovery
        discovery.wait_for("postgres")
        return discovery.database_url()
    env = os.environ.get("DATABASE_URL")
    if env:
        return env
    # Find a local development .env.local without assuming a fixed directory
    # depth; the Docker image copies this file to /app/migrations.
    here = Path(__file__).resolve()
    env_path = next((parent / ".env.local" for parent in here.parents
                     if (parent / ".env.local").is_file()), None)
    if env_path is None:
        return None
    with env_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == "DATABASE_URL":
                return v.strip().strip('"').strip("'")
    return None


def main() -> int:
    db_url = load_database_url()
    if not db_url:
        print("DATABASE_URL is not set and .env.local not found or missing DATABASE_URL", file=sys.stderr)
        return 2

    migrations_dir = Path(__file__).resolve().parent
    sql_files = sorted([p for p in migrations_dir.glob("*.sql")])
    if not sql_files:
        print("No SQL migration files found.")
        return 0

    # psycopg2 accepts PostgreSQL URLs but not SQLAlchemy's driver suffix.
    if db_url.startswith(("postgresql+", "postgres+")):
        db_url = make_url(db_url).set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        conn = psycopg2.connect(db_url)
    except Exception as exc:
        print(f"Database connection failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    try:
        conn.autocommit = False
        with conn.cursor() as cur:
            # All replicas must serialize both creation of the tracking table
            # and migration checks. The session lock survives per-file commits
            # and PostgreSQL releases it automatically when this connection closes.
            cur.execute("SELECT pg_advisory_lock(%s)", (5571877710887501901,))
            # Ensure tracking table exists
            cur.execute("CREATE TABLE IF NOT EXISTS excel_processor_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
            conn.commit()

            cur.execute("SELECT name FROM excel_processor_migrations")
            applied = {row[0] for row in cur.fetchall()}

            for sql_file in sql_files:
                name = sql_file.name
                if name in applied:
                    print(f"Skipping already applied: {name}")
                    continue

                print(f"Applying: {name}")
                sql_text = sql_file.read_text(encoding="utf-8")
                try:
                    cur.execute(sql_text)
                    cur.execute("INSERT INTO excel_processor_migrations (name) VALUES (%s)", (name,))
                    conn.commit()
                except Exception as e:
                    conn.rollback()
                    print(f"Failed to apply {name}: {e}", file=sys.stderr)
                    return 1

    finally:
        conn.close()

    print("All migrations applied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
