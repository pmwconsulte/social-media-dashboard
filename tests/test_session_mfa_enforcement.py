"""Regression tests for MFA enforcement on previously signed Flask sessions."""
from contextlib import contextmanager
from unittest.mock import patch

from flask import Flask, session

import security_rbac


class IdentityCursor:
    def __init__(self, identity):
        self.identity = identity
        self.sql = ""

    def execute(self, sql, params=None):
        self.sql = " ".join(sql.split())

    def fetchone(self):
        return self.identity

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class IdentityConnection:
    def __init__(self, identity):
        self.cursor_instance = IdentityCursor(identity)
        self.closed = False

    def cursor(self):
        return self.cursor_instance

    def close(self):
        self.closed = True


def make_identity(role="owner", totp_enabled=False):
    return (
        role, "workspace-id", True, "workspace-slug", "password-hash",
        None, None, totp_enabled,
    )


def run_refresh(monkeypatch, identity, session_values):
    connection = IdentityConnection(identity)
    monkeypatch.setattr("database.get_connection", lambda: connection)
    app = Flask(__name__)
    app.secret_key = "test-secret"
    with app.test_request_context("/"):
        session.update(session_values)
        result = security_rbac.refresh_session_identity(session)
        resulting_session = dict(session)
    assert connection.closed
    return result, resulting_session


def base_session(role="owner", **extra):
    values = {
        "authenticated": True,
        "user_id": "user-id",
        "workspace_id": "workspace-id",
        "workspace_slug": "workspace-slug",
        "credential_fingerprint": security_rbac.credential_fingerprint(
            "password-hash", "test-secret"
        ),
        "role": role,
    }
    values.update(extra)
    return values


def test_legacy_privileged_session_without_mfa_is_revoked(monkeypatch):
    result, current = run_refresh(
        monkeypatch, make_identity("owner"), base_session()
    )
    assert result is False
    assert current == {}


def test_privileged_session_with_verified_mfa_is_accepted(monkeypatch):
    result, current = run_refresh(
        monkeypatch,
        make_identity("owner"),
        base_session(mfa_verified=True),
    )
    assert result is True
    assert current["mfa_verified"] is True
    assert current["role"] == "owner"


def test_member_with_totp_enabled_must_have_verified_mfa(monkeypatch):
    result, current = run_refresh(
        monkeypatch,
        make_identity("member", totp_enabled=True),
        base_session("member"),
    )
    assert result is False
    assert current == {}


def test_member_with_totp_enabled_and_verified_mfa_is_accepted(monkeypatch):
    result, current = run_refresh(
        monkeypatch,
        make_identity("member", totp_enabled=True),
        base_session("member", mfa_verified=True),
    )
    assert result is True
    assert current["mfa_verified"] is True


def test_platform_admin_session_without_mfa_is_revoked(monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", "platform-admin")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", "admin-password-hash")
    connection = IdentityConnection(None)
    monkeypatch.setattr("database.get_connection", lambda: connection)
    app = Flask(__name__)
    app.secret_key = "test-secret"
    values = {
        "authenticated": True,
        "username": "platform-admin",
        "role": "platform_admin",
        "workspace_id": "workspace-id",
        "workspace_slug": "workspace-slug",
        "credential_fingerprint": security_rbac.credential_fingerprint(
            "admin-password-hash", "test-secret"
        ),
    }
    with app.test_request_context("/"):
        session.update(values)
        with patch("database.get_connection", lambda: connection):
            result = security_rbac.refresh_session_identity(session)
        assert result is False
        assert dict(session) == {}
    assert connection.closed
