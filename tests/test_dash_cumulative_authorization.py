import unittest
from unittest.mock import patch

from flask import Flask

import auth


class FakeConnection:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, allowed=True, allowed_permissions=None):
        self.allowed = allowed
        self.allowed_permissions = (
            None if allowed_permissions is None else set(allowed_permissions)
        )
        self.checked = []

    def allows(self, permission, scope):
        self.checked.append((permission, scope))
        if not self.allowed:
            return False
        if self.allowed_permissions is not None:
            return permission in self.allowed_permissions
        return True


class DashRequestAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.server = Flask(__name__)
        self.server.secret_key = "test-secret"
        self.dash_app = type("DashRegistry", (), {
            "callback_map": {
                "graph.figure": {"callback": self.atualizar},
                "download.data": {"callback": self.descarregar_relatorio_pdf},
            }
        })()
        self.connection = FakeConnection()
        self.context = FakeContext()

    @staticmethod
    def atualizar():
        pass

    @staticmethod
    def descarregar_relatorio_pdf():
        pass

    def _authenticated_session(self, client):
        with client.session_transaction() as browser_session:
            browser_session["authenticated"] = True
            browser_session["user_id"] = "user-1"
            browser_session["workspace_id"] = "workspace-1"
            browser_session["workspace_slug"] = "workspace"
            browser_session["role"] = "viewer"

    def test_unauthenticated_dash_request_is_rejected(self):
        with self.server.test_request_context("/_dash-layout"):
            response = auth.authorize_dash_request(self.dash_app)
        self.assertEqual(response[1], 401)

    def test_layout_requires_analytics_permission_from_database_context(self):
        with self.server.test_request_context("/_dash-layout"):
            from flask import session
            session.update({
                "authenticated": True, "user_id": "user-1",
                "workspace_id": "workspace-1", "workspace_slug": "workspace",
            })
            with patch.object(auth, "refresh_session_identity", return_value=True), \
                 patch.object(auth, "get_connection", return_value=self.connection), \
                 patch.object(auth, "resolve_authorization_context", return_value=self.context):
                response = auth.authorize_dash_request(self.dash_app)
        self.assertIsNone(response)
        self.assertEqual(self.context.checked, [("analytics.read", "workspace")])
        self.assertTrue(self.connection.closed)

    def test_registered_callback_is_mapped_to_server_side_permissions(self):
        with self.server.test_request_context(
            "/_dash-update-component",
            method="POST",
            json={"output": "download.data"},
        ):
            from flask import session
            session.update({
                "authenticated": True, "user_id": "user-1",
                "workspace_id": "workspace-1", "workspace_slug": "workspace",
            })
            with patch.object(auth, "refresh_session_identity", return_value=True), \
                 patch.object(auth, "get_connection", return_value=self.connection), \
                 patch.object(auth, "resolve_authorization_context", return_value=self.context):
                response = auth.authorize_dash_request(self.dash_app)
        self.assertIsNone(response)
        self.assertEqual(self.context.checked, [("reports.read", "workspace")])

    def test_atualizar_requires_both_analytics_and_reports_permissions(self):
        with self.server.test_request_context(
            "/_dash-update-component",
            method="POST",
            json={"output": "graph.figure"},
        ):
            from flask import session
            session.update({
                "authenticated": True, "user_id": "user-1",
                "workspace_id": "workspace-1", "workspace_slug": "workspace",
            })
            with patch.object(auth, "refresh_session_identity", return_value=True), \
                 patch.object(auth, "get_connection", return_value=self.connection), \
                 patch.object(auth, "resolve_authorization_context", return_value=self.context):
                response = auth.authorize_dash_request(self.dash_app)

        self.assertIsNone(response)
        self.assertEqual(
            self.context.checked,
            [
                ("analytics.read", "workspace"),
                ("reports.read", "workspace"),
            ],
        )
        self.assertTrue(self.connection.closed)

    def test_atualizar_is_denied_when_either_required_permission_is_missing(self):
        for missing_permission in ("analytics.read", "reports.read"):
            with self.subTest(missing_permission=missing_permission):
                self.context = FakeContext(
                    allowed_permissions={
                        "analytics.read", "reports.read"
                    } - {missing_permission}
                )
                self.connection = FakeConnection()
                with self.server.test_request_context(
                    "/_dash-update-component",
                    method="POST",
                    json={"output": "graph.figure"},
                ):
                    from flask import session
                    session.update({
                        "authenticated": True, "user_id": "user-1",
                        "workspace_id": "workspace-1", "workspace_slug": "workspace",
                    })
                    with patch.object(auth, "refresh_session_identity", return_value=True), \
                         patch.object(auth, "get_connection", return_value=self.connection), \
                         patch.object(auth, "resolve_authorization_context", return_value=self.context):
                        response = auth.authorize_dash_request(self.dash_app)

                self.assertEqual(response[1], 403)
                expected_checks = [("analytics.read", "workspace")]
                if missing_permission != "analytics.read":
                    expected_checks.append(("reports.read", "workspace"))
                self.assertEqual(self.context.checked, expected_checks)
                self.assertTrue(self.connection.closed)

    def test_unknown_callback_is_denied_without_database_lookup(self):
        with self.server.test_request_context(
            "/_dash-update-component",
            method="POST",
            json={"output": "unregistered.output"},
        ):
            from flask import session
            session.update({
                "authenticated": True, "user_id": "user-1",
                "workspace_id": "workspace-1", "workspace_slug": "workspace",
            })
            with patch.object(auth, "refresh_session_identity", return_value=True), \
                 patch.object(auth, "get_connection") as connection:
                response = auth.authorize_dash_request(self.dash_app)
        self.assertEqual(response[1], 403)
        connection.assert_not_called()

    def test_insufficient_permission_is_denied(self):
        self.context.allowed = False
        with self.server.test_request_context("/_dash-layout"):
            from flask import session
            session.update({
                "authenticated": True, "user_id": "user-1",
                "workspace_id": "workspace-1", "workspace_slug": "workspace",
            })
            with patch.object(auth, "refresh_session_identity", return_value=True), \
                 patch.object(auth, "get_connection", return_value=self.connection), \
                 patch.object(auth, "resolve_authorization_context", return_value=self.context):
                response = auth.authorize_dash_request(self.dash_app)
        self.assertEqual(response[1], 403)


    def test_refreshed_environment_admin_does_not_depend_on_session_role(self):
        with self.server.test_request_context("/_dash-layout"):
            from flask import session
            session.update({
                "authenticated": True,
                "workspace_id": "workspace-1",
                "workspace_slug": "workspace",
                "username": "environment-admin",
            })
            with patch.object(auth, "refresh_session_identity", return_value=True), \
                 patch.object(auth, "resolve_authorization_context", return_value=self.context) as resolver:
                response = auth.authorize_dash_request(self.dash_app)
        self.assertIsNone(response)
        resolver.assert_called_once_with(
            None,
            principal_type="platform",
            authenticated=True,
            platform_role="platform_admin",
        )
        self.assertEqual(self.context.checked, [("analytics.read", "workspace")])

    def test_tenant_user_id_takes_precedence_over_session_platform_role(self):
        with self.server.test_request_context("/_dash-layout"):
            from flask import session
            session.update({
                "authenticated": True,
                "user_id": "user-1",
                "workspace_id": "workspace-1",
                "workspace_slug": "workspace",
                "role": "platform_admin",
            })
            with patch.object(auth, "refresh_session_identity", return_value=True), \
                 patch.object(auth, "get_connection", return_value=self.connection), \
                 patch.object(auth, "resolve_authorization_context", return_value=self.context) as resolver:
                response = auth.authorize_dash_request(self.dash_app)
        self.assertIsNone(response)
        resolver.assert_called_once_with(
            self.connection,
            principal_type="tenant",
            authenticated=True,
            user_id="user-1",
            workspace_id="workspace-1",
        )
        self.assertTrue(self.connection.closed)

    def test_authorization_database_failure_returns_service_unavailable(self):
        with self.server.test_request_context("/_dash-layout"):
            from flask import session
            session.update({
                "authenticated": True, "user_id": "user-1",
                "workspace_id": "workspace-1", "workspace_slug": "workspace",
            })
            with patch.object(auth, "refresh_session_identity", return_value=True), \
                 patch.object(auth, "get_connection", return_value=self.connection), \
                 patch.object(
                     auth, "resolve_authorization_context",
                     side_effect=auth.AuthorizationResolutionError("database unavailable"),
                 ):
                response = auth.authorize_dash_request(self.dash_app)
        self.assertEqual(response[1], 503)
        self.assertTrue(self.connection.closed)


if __name__ == "__main__":
    unittest.main()
