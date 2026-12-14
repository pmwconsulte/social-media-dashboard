"""Shared fixtures for isolated PostgreSQL integration tests."""
from __future__ import annotations

import os
from pathlib import Path

import psycopg2
import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = (
    ROOT / "migrations" / "20261126_001_organization_foundation.sql",
    ROOT / "migrations" / "20261126_002_organization_memberships.sql",
    ROOT / "migrations" / "20261126_003_primary_organization_owner.sql",
    ROOT / "migrations" / "20261211_004_organization_lifecycle.sql",
)
DATABASE_ENV = "ORGANIZATION_TEST_DATABASE_URL"
EXPECTED_DATABASE = "organization_test"

LEGACY_USER_ID = "00000000-0000-4000-8000-000000000101"
LEGACY_WORKSPACE_ID = "00000000-0000-4000-8000-000000000102"


@pytest.fixture(scope="session")
def organization_schema():
    """Prepare a minimal legacy schema and apply all migrations in isolation."""
    dsn = os.getenv(DATABASE_ENV)
    if not dsn:
        pytest.skip(f"{DATABASE_ENV} is not configured; PostgreSQL integration tests skipped")

    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            database_name = cur.fetchone()[0]
        if database_name != EXPECTED_DATABASE:
            raise RuntimeError(
                f"Refusing to run organization migrations in database "
                f"{database_name!r}; expected {EXPECTED_DATABASE!r}"
            )

        # The SELECT above opened an implicit transaction. End it before
        # changing connection-level autocommit mode in psycopg2.
        conn.rollback()
        conn.autocommit = True
        with conn.cursor() as cur:
            # Minimal representation of the existing application tables.
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id UUID PRIMARY KEY
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS workspaces (
                    id UUID PRIMARY KEY
                )
                """
            )
            cur.execute(
                """
                INSERT INTO users (id)
                VALUES (%s)
                ON CONFLICT (id) DO NOTHING
                """,
                (LEGACY_USER_ID,),
            )
            cur.execute(
                """
                INSERT INTO workspaces (id)
                VALUES (%s)
                ON CONFLICT (id) DO NOTHING
                """,
                (LEGACY_WORKSPACE_ID,),
            )
            # Keep the sentinel workspace unassigned if this dedicated test DB
            # is reused after a previous local test run.
            cur.execute(
                """
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND table_name = 'workspaces'
                          AND column_name = 'organization_id'
                    ) THEN
                        UPDATE public.workspaces
                        SET organization_id = NULL
                        WHERE id = '00000000-0000-4000-8000-000000000102';
                    END IF;
                END
                $$;
                """
            )

            for migration_path in MIGRATIONS:
                cur.execute(migration_path.read_text(encoding="utf-8"))

            # Reapplying the current structural migrations must be safe on an
            # already-migrated, otherwise unchanged test database.
            for migration_path in MIGRATIONS:
                cur.execute(migration_path.read_text(encoding="utf-8"))
    finally:
        conn.close()
