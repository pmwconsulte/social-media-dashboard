import unittest
from unittest.mock import patch

from flask import Flask

from organization_management import register_organization_management_routes


class FakeCursor:
    def __init__(self, member_permission=True):
        self.member_permission = member_permission
        self.calls = []
        self.result = None
        self.workspace_rows = [
            ("ws-1", "Workspace Principal", "pmw-main", "starter", None, 2),
            ("ws-2", "Workspace Secundário", "pmw-secondary", "trial", None, 0),
            ("ws-3", "Workspace Terciário", "pmw-third", "trial", None, 0),
        ]
        self.member_rows = [
            ("Pedro", "owner@example.test", "owner", True, True, 2),
            ("Membro", "member@example.test", "member", False, True, 1),
        ]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=None):
        self.calls.append((query, params))
        normalized = " ".join(query.lower().split())
        if "from public.organizations o" in normalized:
            self.result = ("org-1", "PMW Consultoria", "pmw-consultoria", "active", "starter", "active")
        elif "from public.workspaces w" in normalized:
            self.result = self.workspace_rows
        elif "from public.organization_memberships om" in normalized:
            self.result = self.member_rows
        else:
            raise AssertionError("Unexpected query in organization management route")

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.result


class FakeConnection:
    def __init__(self, member_permission=True):
        self.fake_cursor = FakeCursor(member_permission)
        self.closed = False

    def cursor(self):
        return self.fake_cursor

    def close(self):
        self.closed = True


class OrganizationManagementRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = "test-secret"
        self.connection = FakeConnection()
        register_organization_management_routes(
            self.app, lambda: self.connection
        )
        self.client = self.app.test_client()

    def _authenticate(self):
        with self.client.session_transaction() as state:
            state["authenticated"] = True
            state["user_id"] = "user-1"
            state["workspace_id"] = "ws-1"
            state["workspace_slug"] = "pmw-main"
            state["organization_id"] = "org-1"

    def test_authorized_member_sees_only_organization_scoped_data(self):
        self._authenticate()
        with patch("security_rbac.refresh_session_identity", return_value=True), patch(
            "security_rbac._session_permission_allowed", return_value=True
        ), patch(
            "organization_management.user_has_organization_permission",
            return_value=True,
        ):
            response = self.client.get("/organization")

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("PMW Consultoria", body)
        self.assertIn("Workspace Principal", body)
        self.assertIn("Workspace Secundário", body)
        self.assertIn("Workspace Terciário", body)
        self.assertIn("owner@example.test", body)
        self.assertTrue(self.connection.closed)
        self.assertEqual(len(self.connection.fake_cursor.calls), 3)
        self.assertTrue(all("org-1" in params for _, params in self.connection.fake_cursor.calls))

    def test_member_without_member_read_permission_does_not_query_or_show_directory(self):
        self._authenticate()
        with patch("security_rbac.refresh_session_identity", return_value=True), patch(
            "security_rbac._session_permission_allowed", return_value=True
        ), patch(
            "organization_management.user_has_organization_permission",
            return_value=False,
        ):
            response = self.client.get("/organization")

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Workspace Principal", body)
        self.assertNotIn("owner@example.test", body)
        self.assertNotIn("Membros da organização", body)
        self.assertEqual(len(self.connection.fake_cursor.calls), 2)

    def test_legacy_session_without_organization_is_denied(self):
        with self.client.session_transaction() as state:
            state["authenticated"] = True
            state["user_id"] = "legacy-user"
        with patch("security_rbac.refresh_session_identity", return_value=True), patch(
            "security_rbac._session_permission_allowed", return_value=True
        ):
            response = self.client.get("/organization")
        self.assertEqual(response.status_code, 403)

    def test_page_uses_only_read_queries(self):
        self._authenticate()
        with patch("security_rbac.refresh_session_identity", return_value=True), patch(
            "security_rbac._session_permission_allowed", return_value=True
        ), patch(
            "organization_management.user_has_organization_permission",
            return_value=True,
        ):
            self.client.get("/organization")

        for query, _params in self.connection.fake_cursor.calls:
            normalized = " ".join(query.lower().split())
            self.assertTrue(normalized.startswith("select "))
            self.assertNotRegex(normalized, r"\b(insert|update|delete|alter|drop)\b")


if __name__ == "__main__":
    unittest.main()
