
import unittest
from unittest.mock import patch

from flask import Flask

from security_rbac import (
    credential_fingerprint,
    refresh_session_identity,
)


class FakeCursor:
    def __init__(self, row=None, error=None):
        self.row = row
        self.error = error
        self.query = None
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params):
        self.query = query
        self.params = params
        if self.error:
            raise self.error

    def fetchone(self):
        # Existing five-field fixtures represent an active organization.
        if isinstance(self.row, tuple):
            row = self.row
            if len(row) == 5:
                row = (*row, "organization-id", "active")
            if len(row) == 7:
                role = str(row[0]).strip().lower()
                row = (*row, False, role in {"owner", "admin", "billing_manager"})
            return row
        return self.row


class FakeConnection:
    def __init__(self, row=None, error=None):
        self.fake_cursor = FakeCursor(row, error)
        self.closed = False

    def cursor(self):
        return self.fake_cursor

    def close(self):
        self.closed = True


def make_tenant_session(secret_key="test-session-secret"):
    password_hash = "stored-password-hash"
    return {
        "authenticated": True,
        "user_id": "user-id",
        "workspace_id": "workspace-id",
        "workspace_slug": "workspace-slug",
        "role": "viewer",
        "credential_fingerprint": credential_fingerprint(
            password_hash, secret_key
        ),
    }


class CredentialFingerprintTests(unittest.TestCase):
    def test_fingerprint_is_stable_for_same_credentials(self):
        first = credential_fingerprint("password-hash", "secret")
        second = credential_fingerprint("password-hash", "secret")

        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

    def test_fingerprint_changes_when_credentials_change(self):
        original = credential_fingerprint("old-hash", "secret")
        changed_password = credential_fingerprint("new-hash", "secret")
        changed_secret = credential_fingerprint("old-hash", "new-secret")

        self.assertNotEqual(original, changed_password)
        self.assertNotEqual(original, changed_secret)

    def test_fingerprint_rejects_missing_inputs(self):
        self.assertIsNone(credential_fingerprint("", "secret"))
        self.assertIsNone(credential_fingerprint("password-hash", ""))
        self.assertIsNone(credential_fingerprint(None, "secret"))


class RefreshSessionIdentityTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = "test-session-secret"
        self.app.config["TESTING"] = True
        self.app_context = self.app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()

    def test_unauthenticated_session_is_rejected_without_database_access(self):
        session = {"authenticated": False}

        with patch("database.get_connection") as get_connection:
            self.assertFalse(refresh_session_identity(session))

        get_connection.assert_not_called()

    def test_valid_tenant_session_refreshes_role_from_database(self):
        session = make_tenant_session()
        session["mfa_verified"] = True
        conn = FakeConnection((
            "admin",
            "workspace-id",
            True,
            "workspace-slug",
            "stored-password-hash",
        ))

        with patch("database.get_connection", return_value=conn), patch(
            "organization_access.get_workspace_membership_role",
            return_value="editor",
        ) as get_membership_role:
            self.assertTrue(refresh_session_identity(session))

        get_membership_role.assert_called_once_with(
            conn, "user-id", "workspace-id"
        )
        self.assertEqual(session["role"], "editor")
        self.assertTrue(session["authenticated"])
        self.assertTrue(conn.closed)

    def test_inactive_or_missing_workspace_membership_clears_tenant_session(self):
        session = make_tenant_session()
        conn = FakeConnection((
            "admin", "workspace-id", True, "workspace-slug",
            "stored-password-hash",
        ))

        with patch("database.get_connection", return_value=conn), patch(
            "organization_access.get_workspace_membership_role",
            return_value=None,
        ) as get_membership_role:
            self.assertFalse(refresh_session_identity(session))

        get_membership_role.assert_called_once_with(
            conn, "user-id", "workspace-id"
        )
        self.assertEqual(session, {})
        self.assertTrue(conn.closed)

    def test_invalid_tenant_identity_clears_session(self):
        cases = [
            ("missing user", None),
            ("inactive user", (
                "owner", "workspace-id", False,
                "workspace-slug", "stored-password-hash",
            )),
            ("changed workspace id", (
                "owner", "different-workspace", True,
                "workspace-slug", "stored-password-hash",
            )),
            ("changed workspace slug", (
                "owner", "workspace-id", True,
                "different-slug", "stored-password-hash",
            )),
            ("changed password", (
                "owner", "workspace-id", True,
                "workspace-slug", "new-password-hash",
            )),
        ]

        for description, row in cases:
            with self.subTest(case=description):
                session = make_tenant_session()
                conn = FakeConnection(row)

                with patch("database.get_connection", return_value=conn):
                    self.assertFalse(refresh_session_identity(session))

                self.assertEqual(session, {})
                self.assertTrue(conn.closed)

    def test_missing_fingerprint_clears_tenant_session(self):
        session = make_tenant_session()
        session.pop("credential_fingerprint")
        conn = FakeConnection((
            "owner",
            "workspace-id",
            True,
            "workspace-slug",
            "stored-password-hash",
        ))

        with patch("database.get_connection", return_value=conn):
            self.assertFalse(refresh_session_identity(session))

        self.assertEqual(session, {})
        self.assertTrue(conn.closed)

    def test_database_user_cannot_be_platform_admin(self):
        session = make_tenant_session()
        conn = FakeConnection((
            "platform_admin",
            "workspace-id",
            True,
            "workspace-slug",
            "stored-password-hash",
        ))

        with patch("database.get_connection", return_value=conn):
            self.assertFalse(refresh_session_identity(session))

        self.assertEqual(session, {})
        self.assertTrue(conn.closed)

    def test_non_active_organization_clears_tenant_session(self):
        blocked_statuses = (
            "suspended",
            "closing",
            "closed",
            None,
            "unknown",
        )

        for status in blocked_statuses:
            with self.subTest(organization_status=status):
                session = make_tenant_session()
                conn = FakeConnection((
                    "owner",
                    "workspace-id",
                    True,
                    "workspace-slug",
                    "stored-password-hash",
                    "organization-id",
                    status,
                ))

                with patch("database.get_connection", return_value=conn):
                    self.assertFalse(refresh_session_identity(session))

                self.assertEqual(session, {})
                self.assertTrue(conn.closed)

    def test_legacy_workspace_without_organization_remains_valid(self):
        session = make_tenant_session()
        conn = FakeConnection((
            "viewer",
            "workspace-id",
            True,
            "workspace-slug",
            "stored-password-hash",
            None,
            None,
        ))

        with patch("database.get_connection", return_value=conn), patch(
            "organization_access.get_workspace_membership_role"
        ) as get_membership_role:
            self.assertTrue(refresh_session_identity(session))

        get_membership_role.assert_not_called()
        self.assertEqual(session["role"], "viewer")
        self.assertTrue(session["authenticated"])
        self.assertTrue(conn.closed)

    def test_database_error_propagates_and_connection_closes(self):
        session = make_tenant_session()
        conn = FakeConnection(error=RuntimeError("simulated database error"))

        with patch("database.get_connection", return_value=conn):
            with self.assertRaises(RuntimeError):
                refresh_session_identity(session)

        self.assertTrue(conn.closed)

    def test_valid_environment_admin_session_is_accepted(self):
        admin_hash = "environment-admin-hash"
        session = {
            "authenticated": True,
            "username": "environment-admin",
            "role": "platform_admin",
            "workspace_id": "workspace-id",
            "workspace_slug": "workspace-slug",
            "credential_fingerprint": credential_fingerprint(
                admin_hash, self.app.secret_key
            ),
            "mfa_verified": True,
        }
        conn = FakeConnection(("workspace-id",))

        with patch.dict("os.environ", {
            "ADMIN_USERNAME": "environment-admin",
            "ADMIN_PASSWORD_HASH": admin_hash,
        }), patch("database.get_connection", return_value=conn):
            self.assertTrue(refresh_session_identity(session))

        self.assertEqual(session["role"], "platform_admin")
        self.assertTrue(conn.closed)

    def test_invalid_environment_admin_fingerprint_is_rejected(self):
        session = {
            "authenticated": True,
            "username": "environment-admin",
            "role": "platform_admin",
            "workspace_id": "workspace-id",
            "workspace_slug": "workspace-slug",
            "credential_fingerprint": "invalid-fingerprint",
        }

        with patch.dict("os.environ", {
            "ADMIN_USERNAME": "environment-admin",
            "ADMIN_PASSWORD_HASH": "environment-admin-hash",
        }), patch("database.get_connection") as get_connection:
            self.assertFalse(refresh_session_identity(session))

        self.assertEqual(session, {})
        get_connection.assert_not_called()

    def test_environment_admin_requires_existing_workspace(self):
        admin_hash = "environment-admin-hash"
        session = {
            "authenticated": True,
            "username": "environment-admin",
            "role": "platform_admin",
            "workspace_id": "workspace-id",
            "workspace_slug": "workspace-slug",
            "credential_fingerprint": credential_fingerprint(
                admin_hash, self.app.secret_key
            ),
            "mfa_verified": True,
        }
        conn = FakeConnection(None)

        with patch.dict("os.environ", {
            "ADMIN_USERNAME": "environment-admin",
            "ADMIN_PASSWORD_HASH": admin_hash,
        }), patch("database.get_connection", return_value=conn):
            self.assertFalse(refresh_session_identity(session))

        self.assertEqual(session, {})
        self.assertTrue(conn.closed)


if __name__ == "__main__":
    unittest.main()
