"""Real PostgreSQL integration tests for the organization foundation migrations.

These tests run only against the dedicated ORGANIZATION_TEST_DATABASE_URL database.
They never fall back to DATABASE_URL or TEST_DATABASE_URL.
"""
from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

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

# Stable legacy records prove that the structural migrations leave existing
# users and workspaces untouched. They live only in the dedicated test DB.
LEGACY_USER_ID = "00000000-0000-4000-8000-000000000101"
LEGACY_WORKSPACE_ID = "00000000-0000-4000-8000-000000000102"


@pytest.fixture(scope="session", autouse=True)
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


@pytest.fixture
def db(organization_schema):
    """A transaction per test; rollback removes every test-created record."""
    dsn = os.environ[DATABASE_ENV]
    conn = psycopg2.connect(dsn)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def create_organization(conn, label: str):
    organization_id = str(uuid4())
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO organizations (id, name, slug)
            VALUES (%s, %s, %s)
            """,
            (organization_id, f"Integration {label}", f"integration-{label}-{uuid4().hex[:8]}"),
        )
    return organization_id


def create_user(conn):
    user_id = str(uuid4())
    with conn.cursor() as cur:
        cur.execute("INSERT INTO users (id) VALUES (%s)", (user_id,))
    return user_id


def create_workspace(conn, organization_id: str):
    workspace_id = str(uuid4())
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO workspaces (id, organization_id) VALUES (%s, %s)",
            (workspace_id, organization_id),
        )
    return workspace_id


def create_role(conn, organization_id: str, role_key: str = "owner"):
    role_id = str(uuid4())
    system_roles = {
        "owner",
        "admin",
        "billing_manager",
        "manager",
        "member",
    }
    is_system = role_key in system_roles

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO organization_roles
                (id, organization_id, role_key, display_name, is_system)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (role_id, organization_id, role_key, role_key.title(), is_system),
        )
    return role_id


def create_org_membership(conn, organization_id: str, user_id: str, role_id: str,
                          *, primary_owner: bool = False):
    membership_id = str(uuid4())
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO organization_memberships
                (id, organization_id, user_id, role_id, is_primary_owner)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (membership_id, organization_id, user_id, role_id, primary_owner),
        )
    return membership_id


def test_migrations_create_expected_tables_columns_and_indexes(db):
    with db.cursor() as cur:
        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public'
              AND table_name IN (
                  'organizations', 'organization_roles',
                  'organization_role_permissions', 'organization_memberships',
                  'workspace_memberships'
              )
            """
        )
        tables = {row[0] for row in cur.fetchall()}
        assert tables == {
            "organizations",
            "organization_roles",
            "organization_role_permissions",
            "organization_memberships",
            "workspace_memberships",
        }

        cur.execute(
            """
            SELECT column_name, is_nullable
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'workspaces'
              AND column_name = 'organization_id'
            """
        )
        assert cur.fetchone() == ("organization_id", "YES")

        cur.execute(
            """
            SELECT column_name, is_nullable
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'organization_memberships'
              AND column_name = 'is_primary_owner'
            """
        )
        assert cur.fetchone() == ("is_primary_owner", "NO")

        cur.execute(
            """
            SELECT indexname
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND indexname IN (
                  'uq_organizations_payment_subscription',
                  'uq_workspaces_id_organization',
                  'uq_organization_single_primary_owner'
              )
            """
        )
        indexes = {row[0] for row in cur.fetchall()}
        assert indexes == {
            "uq_organizations_payment_subscription",
            "uq_workspaces_id_organization",
            "uq_organization_single_primary_owner",
        }


def test_migrations_preserve_preexisting_users_and_workspaces(db):
    with db.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE id = %s", (LEGACY_USER_ID,))
        assert cur.fetchone() == (LEGACY_USER_ID,)

        cur.execute(
            "SELECT id, organization_id FROM workspaces WHERE id = %s",
            (LEGACY_WORKSPACE_ID,),
        )
        assert cur.fetchone() == (LEGACY_WORKSPACE_ID, None)


def test_workspace_cannot_reference_a_missing_organization(db):
    with pytest.raises(psycopg2.IntegrityError):
        create_workspace(db, str(uuid4()))
    db.rollback()


def test_organization_slug_and_membership_scope_are_enforced(db):
    org_a = create_organization(db, "scope-a")
    org_b = create_organization(db, "scope-b")
    user_id = create_user(db)
    role_a = create_role(db, org_a, "owner")

    with pytest.raises(psycopg2.IntegrityError):
        create_org_membership(db, org_b, user_id, role_a)
    db.rollback()


def test_workspace_membership_requires_matching_workspace_and_org_membership(db):
    org_a = create_organization(db, "workspace-a")
    org_b = create_organization(db, "workspace-b")
    user_id = create_user(db)
    role_b = create_role(db, org_b, "member")
    create_org_membership(db, org_b, user_id, role_b)
    workspace_a = create_workspace(db, org_a)

    with pytest.raises(psycopg2.IntegrityError):
        with db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO workspace_memberships
                    (organization_id, workspace_id, user_id, role_key)
                VALUES (%s, %s, %s, 'viewer')
                """,
                (org_b, workspace_a, user_id),
            )
    db.rollback()


def test_duplicate_organization_membership_is_rejected(db):
    org_id = create_organization(db, "duplicate-org-member")
    user_id = create_user(db)
    role_id = create_role(db, org_id)
    create_org_membership(db, org_id, user_id, role_id)

    with pytest.raises(psycopg2.IntegrityError):
        create_org_membership(db, org_id, user_id, role_id)
    db.rollback()


def test_duplicate_workspace_membership_is_rejected(db):
    org_id = create_organization(db, "duplicate-workspace-member")
    user_id = create_user(db)
    role_id = create_role(db, org_id, "member")
    create_org_membership(db, org_id, user_id, role_id)
    workspace_id = create_workspace(db, org_id)

    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO workspace_memberships
                (organization_id, workspace_id, user_id, role_key)
            VALUES (%s, %s, %s, 'viewer')
            """,
            (org_id, workspace_id, user_id),
        )

    with pytest.raises(psycopg2.IntegrityError):
        with db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO workspace_memberships
                    (organization_id, workspace_id, user_id, role_key)
                VALUES (%s, %s, %s, 'analyst')
                """,
                (org_id, workspace_id, user_id),
            )
    db.rollback()


def test_primary_owner_is_unique_per_organization(db):
    org_id = create_organization(db, "primary-owner")
    role_id = create_role(db, org_id, "owner")
    first_user = create_user(db)
    second_user = create_user(db)
    create_org_membership(db, org_id, first_user, role_id, primary_owner=True)

    with pytest.raises(psycopg2.IntegrityError):
        create_org_membership(db, org_id, second_user, role_id, primary_owner=True)
    db.rollback()


def test_organization_deletion_is_restricted_while_workspace_exists(db):
    org_id = create_organization(db, "delete-restricted")
    create_workspace(db, org_id)

    with pytest.raises(psycopg2.IntegrityError):
        with db.cursor() as cur:
            cur.execute("DELETE FROM organizations WHERE id = %s", (org_id,))
    db.rollback()


def test_organization_role_key_and_permission_duplicates_are_rejected(db):
    org_id = create_organization(db, "role-constraints")
    role_id = create_role(db, org_id, "auditor")

    with db.cursor() as cur:
        cur.execute("SAVEPOINT duplicate_role_check")
    with pytest.raises(psycopg2.IntegrityError):
        create_role(db, org_id, "auditor")
    with db.cursor() as cur:
        cur.execute("ROLLBACK TO SAVEPOINT duplicate_role_check")
        cur.execute("RELEASE SAVEPOINT duplicate_role_check")

    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO organization_role_permissions (role_id, permission_key)
            VALUES (%s, 'analytics.read')
            """,
            (role_id,),
        )

    with pytest.raises(psycopg2.IntegrityError):
        with db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO organization_role_permissions (role_id, permission_key)
                VALUES (%s, 'analytics.read')
                """,
                (role_id,),
            )
    db.rollback()


def test_invalid_workspace_role_is_rejected_by_postgresql(db):
    org_id = create_organization(db, "invalid-workspace-role")
    user_id = create_user(db)
    role_id = create_role(db, org_id, "member")
    create_org_membership(db, org_id, user_id, role_id)
    workspace_id = create_workspace(db, org_id)

    with pytest.raises(psycopg2.IntegrityError):
        with db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO workspace_memberships
                    (organization_id, workspace_id, user_id, role_key)
                VALUES (%s, %s, %s, 'platform_admin')
                """,
                (org_id, workspace_id, user_id),
            )
    db.rollback()


def test_transaction_rollback_removes_uncommitted_organization(db):
    org_id = create_organization(db, "rollback")
    db.rollback()

    with db.cursor() as cur:
        cur.execute("SELECT 1 FROM organizations WHERE id = %s", (org_id,))
        assert cur.fetchone() is None
