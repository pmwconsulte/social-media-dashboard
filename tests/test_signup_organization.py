import re
from unittest.mock import patch

from cryptography.fernet import Fernet

from flask import Flask

import auth


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.row = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, sql, params=None):
        params = params or ()
        normalized = " ".join(sql.split())
        self.connection.calls.append((normalized, params))
        self.row = None

        if self.connection.fail_on and (
            f"INSERT INTO {self.connection.fail_on}" in normalized
        ):
            raise RuntimeError("Simulated database failure")

        if "SELECT 1 FROM users" in normalized:
            self.row = (1,) if self.connection.duplicate_email else None

        elif "INSERT INTO organizations" in normalized:
            self.row = ("org-1", "pmw-consultoria")

        elif "INSERT INTO organization_roles" in normalized:
            role_key = params[1]
            self.row = (f"role-{role_key}", True)

        elif "SELECT id, is_system FROM organization_roles" in normalized:
            role_key = params[1]
            self.row = (f"role-{role_key}", True)

        elif "INSERT INTO workspaces" in normalized:
            self.row = ("workspace-1", "pmw-consultoria-workspace")

        elif "INSERT INTO users" in normalized:
            self.row = ("user-1",)

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, duplicate_email=False, fail_on=None):
        self.duplicate_email = duplicate_email
        self.fail_on = fail_on
        self.calls = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def make_client(monkeypatch, connection):
    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("TOTP_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("TOTP_RECOVERY_HMAC_KEY", "test-recovery-hmac-key-at-least-32-bytes")

    app = Flask(__name__)
    app.config.update(TESTING=True)

    monkeypatch.setattr(
        "security_rbac.refresh_session_identity",
        lambda current_session: True,
    )
    monkeypatch.setattr(
        auth,
        "refresh_session_identity",
        lambda current_session: True,
    )

    with (
        patch("auth.register_facebook_posts_route"),
        patch("payments.register_paypal_routes"),
    ):
        auth.setup_auth(app)

    monkeypatch.setattr(auth, "get_connection", lambda: connection)

    return app.test_client()


def submit_signup(client, email="new@example.com"):
    page = client.get("/signup")
    assert page.status_code == 200

    match = re.search(
        rb'name="csrf_token"\s+value="([^"]+)"',
        page.data,
    )
    assert match, "CSRF token was not found in signup page"

    return client.post(
        "/signup",
        data={
            "csrf_token": match.group(1).decode(),
            "name": "PMW Consultoria",
            "email": email,
            "password": "StrongPassword123!",
            "confirm_password": "StrongPassword123!",
        },
    )


def insert_calls(connection, table):
    return [
        (sql, params)
        for sql, params in connection.calls
        if f"INSERT INTO {table}" in sql
    ]


def test_signup_creates_organization_and_memberships_atomically(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)

    response = submit_signup(client)

    assert response.status_code == 302
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True

    assert len(insert_calls(connection, "organizations")) == 1
    assert len(insert_calls(connection, "organization_roles")) == 5
    assert len(insert_calls(connection, "workspaces")) == 1
    assert len(insert_calls(connection, "users")) == 1
    assert len(insert_calls(connection, "organization_memberships")) == 1
    assert len(insert_calls(connection, "workspace_memberships")) == 1

    organization_sql, organization_params = insert_calls(
        connection, "organizations"
    )[0]
    assert "'active'" in organization_sql
    assert "'trial'" in organization_sql
    assert "'trialing'" in organization_sql

    role_calls = insert_calls(connection, "organization_roles")
    assert all(
        "TRUE" in sql.upper() and params[0] == "org-1"
        for sql, params in role_calls
    )

    workspace_sql, workspace_params = insert_calls(
        connection, "workspaces"
    )[0]
    assert "organization_id" in workspace_sql
    assert "org-1" in workspace_params

    organization_membership_sql, organization_membership_params = (
        insert_calls(connection, "organization_memberships")[0]
    )
    assert "is_primary_owner" in organization_membership_sql
    assert "org-1" in organization_membership_params
    assert "user-1" in organization_membership_params
    assert "role-owner" in organization_membership_params
    assert True in organization_membership_params

    workspace_membership_sql, workspace_membership_params = (
        insert_calls(connection, "workspace_memberships")[0]
    )
    assert "org-1" in workspace_membership_params
    assert "workspace-1" in workspace_membership_params
    assert "user-1" in workspace_membership_params
    assert "owner" in workspace_membership_params


def test_signup_duplicate_email_does_not_create_records(monkeypatch):
    connection = FakeConnection(duplicate_email=True)
    client = make_client(monkeypatch, connection)

    response = submit_signup(client, email="existing@example.com")

    assert response.status_code == 200
    assert connection.commits == 0
    assert connection.rollbacks == 0
    assert connection.closed is True

    assert not insert_calls(connection, "organizations")
    assert not insert_calls(connection, "organization_roles")
    assert not insert_calls(connection, "workspaces")
    assert not insert_calls(connection, "users")
    assert not insert_calls(connection, "organization_memberships")
    assert not insert_calls(connection, "workspace_memberships")


def test_signup_rolls_back_all_records_when_membership_creation_fails(
    monkeypatch,
):
    connection = FakeConnection(fail_on="workspace_memberships")
    client = make_client(monkeypatch, connection)

    response = submit_signup(client)

    assert response.status_code == 200
    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert connection.closed is True

    assert len(insert_calls(connection, "organizations")) == 1
    assert len(insert_calls(connection, "organization_roles")) == 5
    assert len(insert_calls(connection, "workspaces")) == 1
    assert len(insert_calls(connection, "users")) == 1
    assert len(insert_calls(connection, "organization_memberships")) == 1

def test_signup_rolls_back_at_every_creation_stage(monkeypatch):
    failure_stages = (
        "organizations",
        "organization_roles",
        "workspaces",
        "users",
        "organization_memberships",
        "workspace_memberships",
    )

    for stage in failure_stages:
        connection = FakeConnection(fail_on=stage)
        client = make_client(monkeypatch, connection)

        response = submit_signup(
            client,
            email=f"failure-{stage}@example.com",
        )

        assert response.status_code == 200, stage
        assert connection.commits == 0, stage
        assert connection.rollbacks == 1, stage
        assert connection.closed is True, stage

        with client.session_transaction() as current_session:
            assert not current_session.get("authenticated"), stage


def test_signup_requires_totp_enrollment_before_authenticated_session(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)

    response = submit_signup(client, email="owner@example.com")

    assert response.status_code == 302
    assert connection.commits == 1

    with client.session_transaction() as current_session:
        assert current_session.get("authenticated") is not True
        pending = current_session.get("mfa_pending")
        assert pending is not None
        assert pending.get("user_id") == "user-1"
        assert pending.get("workspace_id") == "workspace-1"
        assert pending.get("workspace_slug") == (
            "pmw-consultoria-workspace"
        )
        assert pending.get("role") == "owner"
        assert pending.get("enroll") is True

def test_signup_rejects_invalid_input_without_database_writes(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)

    page = client.get("/signup")
    assert page.status_code == 200

    match = re.search(
        rb'name="csrf_token"\s+value="([^"]+)"',
        page.data,
    )
    assert match

    csrf_token = match.group(1).decode()

    invalid_payloads = (
        {
            "name": "",
            "email": "missing@example.com",
            "password": "StrongPassword123!",
            "confirm_password": "StrongPassword123!",
        },
        {
            "name": "PMW Consultoria",
            "email": "short@example.com",
            "password": "short",
            "confirm_password": "short",
        },
        {
            "name": "PMW Consultoria",
            "email": "mismatch@example.com",
            "password": "StrongPassword123!",
            "confirm_password": "DifferentPassword123!",
        },
    )

    for payload in invalid_payloads:
        payload["csrf_token"] = csrf_token
        response = client.post("/signup", data=payload)

        assert response.status_code == 200

    assert connection.calls == []
    assert connection.commits == 0
    assert connection.rollbacks == 0
    assert connection.closed is False


def test_signup_rejects_missing_recovery_hmac_before_database_writes(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    monkeypatch.delenv("TOTP_RECOVERY_HMAC_KEY")

    response = submit_signup(client, email="missing-hmac@example.com")

    assert response.status_code == 200
    assert connection.calls == []
    assert connection.commits == 0
    assert connection.closed is True


def test_signup_rejects_invalid_fernet_key_before_database_writes(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    monkeypatch.setenv("TOTP_ENCRYPTION_KEY", "not-a-fernet-key")

    response = submit_signup(client, email="invalid-fernet@example.com")

    assert response.status_code == 200
    assert connection.calls == []
    assert connection.commits == 0
    assert connection.closed is True
