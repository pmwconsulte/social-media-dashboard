"""PostgreSQL integration tests for organization-scoped access decisions.

Uses only ORGANIZATION_TEST_DATABASE_URL and the dedicated organization_test DB.
The tests exercise the real SQL queries in organization_access.py.
"""
from __future__ import annotations

import os
from uuid import uuid4

import psycopg2
import pytest

from organization_access import (
    ensure_system_organization_roles,
    user_has_organization_permission,
    user_has_workspace_permission,
)


DATABASE_ENV = "ORGANIZATION_TEST_DATABASE_URL"
EXPECTED_DATABASE = "organization_test"


@pytest.fixture(scope="session", autouse=True)
def require_dedicated_organization_database():
    dsn = os.getenv(DATABASE_ENV)
    if not dsn:
        pytest.skip(f"{DATABASE_ENV} is not configured")
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            actual = cur.fetchone()[0]
        if actual != EXPECTED_DATABASE:
            raise RuntimeError(
                f"Refusing RBAC integration tests in {actual!r}; "
                f"expected {EXPECTED_DATABASE!r}"
            )
    finally:
        conn.close()


@pytest.fixture
def db(require_dedicated_organization_database):
    conn = psycopg2.connect(os.environ[DATABASE_ENV])
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _organization(conn, label):
    organization_id = str(uuid4())
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)",
            (organization_id, label, f"{label.lower().replace(' ', '-')}-{uuid4().hex[:8]}"),
        )
    return organization_id


def _user(conn):
    user_id = str(uuid4())
    with conn.cursor() as cur:
        cur.execute("INSERT INTO users (id) VALUES (%s)", (user_id,))
    return user_id


def _workspace(conn, organization_id):
    workspace_id = str(uuid4())
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO workspaces (id, organization_id) VALUES (%s, %s)",
            (workspace_id, organization_id),
        )
    return workspace_id


def _system_roles(conn, organization_id):
    return ensure_system_organization_roles(conn, organization_id)


def _org_membership(conn, organization_id, user_id, role_id, active=True):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO organization_memberships
                (organization_id, user_id, role_id, is_active)
            VALUES (%s, %s, %s, %s)
            """,
            (organization_id, user_id, role_id, active),
        )


def _workspace_membership(conn, organization_id, workspace_id, user_id,
                           role="viewer", active=True):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO workspace_memberships
                (organization_id, workspace_id, user_id, role_key, is_active)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (organization_id, workspace_id, user_id, role, active),
        )


def test_system_role_provisioning_is_idempotent(db):
    organization_id = _organization(db, "Role Provisioning")
    first = _system_roles(db, organization_id)
    second = _system_roles(db, organization_id)

    assert set(first) == {"owner", "admin", "billing_manager", "manager", "member"}
    assert second == first

    with db.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM organization_roles WHERE organization_id = %s",
            (organization_id,),
        )
        assert cur.fetchone()[0] == 5


def test_active_organization_membership_grants_only_role_permissions(db):
    organization_id = _organization(db, "Active Organization Membership")
    user_id = _user(db)
    roles = _system_roles(db, organization_id)
    _org_membership(db, organization_id, user_id, roles["billing_manager"])

    assert user_has_organization_permission(
        db, user_id, organization_id, "organization.billing.manage"
    )
    assert not user_has_organization_permission(
        db, user_id, organization_id, "organization.members.manage"
    )


def test_inactive_organization_membership_denies_permission(db):
    organization_id = _organization(db, "Inactive Organization Membership")
    user_id = _user(db)
    roles = _system_roles(db, organization_id)
    _org_membership(db, organization_id, user_id, roles["owner"], active=False)

    assert not user_has_organization_permission(
        db, user_id, organization_id, "organization.read"
    )


def test_user_without_organization_membership_is_denied(db):
    organization_id = _organization(db, "No Organization Membership")
    user_id = _user(db)

    assert not user_has_organization_permission(
        db, user_id, organization_id, "organization.read"
    )


def test_custom_role_reads_only_explicit_database_permissions(db):
    organization_id = _organization(db, "Custom Role")
    user_id = _user(db)
    role_id = str(uuid4())
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO organization_roles
                (id, organization_id, role_key, display_name, is_system)
            VALUES (%s, %s, 'custom_auditor', 'Custom Auditor', FALSE)
            """,
            (role_id, organization_id),
        )
        cur.execute(
            """
            INSERT INTO organization_role_permissions (role_id, permission_key)
            VALUES (%s, 'security.audit')
            """,
            (role_id,),
        )
    _org_membership(db, organization_id, user_id, role_id)

    assert user_has_organization_permission(
        db, user_id, organization_id, "security.audit"
    )
    assert not user_has_organization_permission(
        db, user_id, organization_id, "organization.billing.manage"
    )


def test_custom_role_without_permission_is_denied(db):
    organization_id = _organization(db, "Custom Role Without Permission")
    user_id = _user(db)
    role_id = str(uuid4())
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO organization_roles
                (id, organization_id, role_key, display_name, is_system)
            VALUES (%s, %s, 'custom_empty', 'Custom Empty', FALSE)
            """,
            (role_id, organization_id),
        )
    _org_membership(db, organization_id, user_id, role_id)

    assert not user_has_organization_permission(
        db, user_id, organization_id, "organization.read"
    )


def test_custom_permissions_do_not_leak_between_organizations(db):
    organization_a = _organization(db, "Custom Scope A")
    organization_b = _organization(db, "Custom Scope B")
    user_id = _user(db)
    role_id = str(uuid4())
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO organization_roles
                (id, organization_id, role_key, display_name, is_system)
            VALUES (%s, %s, 'custom_auditor', 'Custom Auditor', FALSE)
            """,
            (role_id, organization_a),
        )
        cur.execute(
            """
            INSERT INTO organization_role_permissions (role_id, permission_key)
            VALUES (%s, 'security.audit')
            """,
            (role_id,),
        )
    _org_membership(db, organization_a, user_id, role_id)

    assert user_has_organization_permission(
        db, user_id, organization_a, "security.audit"
    )
    assert not user_has_organization_permission(
        db, user_id, organization_b, "security.audit"
    )


def test_workspace_access_requires_both_active_memberships(db):
    organization_id = _organization(db, "Dual Membership")
    user_id = _user(db)
    workspace_id = _workspace(db, organization_id)
    roles = _system_roles(db, organization_id)
    _org_membership(db, organization_id, user_id, roles["member"])
    _workspace_membership(db, organization_id, workspace_id, user_id)

    assert user_has_workspace_permission(
        db, user_id, workspace_id, "analytics.read"
    )


def test_inactive_organization_membership_denies_workspace_access(db):
    organization_id = _organization(db, "Inactive Org Workspace")
    user_id = _user(db)
    workspace_id = _workspace(db, organization_id)
    roles = _system_roles(db, organization_id)
    _org_membership(db, organization_id, user_id, roles["member"], active=False)
    _workspace_membership(db, organization_id, workspace_id, user_id)

    assert not user_has_workspace_permission(
        db, user_id, workspace_id, "analytics.read"
    )


def test_inactive_workspace_membership_denies_workspace_access(db):
    organization_id = _organization(db, "Inactive Workspace Membership")
    user_id = _user(db)
    workspace_id = _workspace(db, organization_id)
    roles = _system_roles(db, organization_id)
    _org_membership(db, organization_id, user_id, roles["member"])
    _workspace_membership(
        db, organization_id, workspace_id, user_id, active=False
    )

    assert not user_has_workspace_permission(
        db, user_id, workspace_id, "analytics.read"
    )


def test_organization_membership_without_workspace_membership_denies_access(db):
    organization_id = _organization(db, "Org Only Membership")
    user_id = _user(db)
    workspace_id = _workspace(db, organization_id)
    roles = _system_roles(db, organization_id)
    _org_membership(db, organization_id, user_id, roles["member"])

    assert not user_has_workspace_permission(
        db, user_id, workspace_id, "analytics.read"
    )


def test_workspace_access_is_scoped_to_the_target_organization(db):
    organization_a = _organization(db, "Workspace Scope A")
    organization_b = _organization(db, "Workspace Scope B")
    user_id = _user(db)
    workspace_b = _workspace(db, organization_b)
    roles_a = _system_roles(db, organization_a)
    _system_roles(db, organization_b)
    _org_membership(db, organization_a, user_id, roles_a["member"])

    assert not user_has_workspace_permission(
        db, user_id, workspace_b, "analytics.read"
    )


def test_organization_role_without_workspace_list_cannot_access_workspace(db):
    organization_id = _organization(db, "No Workspace List")
    user_id = _user(db)
    workspace_id = _workspace(db, organization_id)
    role_id = str(uuid4())
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO organization_roles
                (id, organization_id, role_key, display_name, is_system)
            VALUES (%s, %s, 'custom_no_list', 'No Workspace List', FALSE)
            """,
            (role_id, organization_id),
        )
        cur.execute(
            """
            INSERT INTO organization_role_permissions (role_id, permission_key)
            VALUES (%s, 'organization.read')
            """,
            (role_id,),
        )
    _org_membership(db, organization_id, user_id, role_id)
    _workspace_membership(db, organization_id, workspace_id, user_id)

    assert not user_has_workspace_permission(
        db, user_id, workspace_id, "analytics.read"
    )
