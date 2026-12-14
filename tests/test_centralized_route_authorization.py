from unittest.mock import Mock, patch

from security_rbac import _session_permission_allowed


class FakeCursor:
    def __init__(self, row):
        self.row = row
        self.query = None
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params):
        self.query = query
        self.params = params

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, row):
        self.cursor_instance = FakeCursor(row)
        self.closed = False

    def cursor(self):
        return self.cursor_instance

    def close(self):
        self.closed = True


def test_legacy_workspace_uses_refreshed_workspace_role_permissions():
    conn = FakeConnection((None,))
    session = {
        "role": "editor",
        "user_id": "user-1",
        "workspace_id": "workspace-1",
    }

    with patch("database.get_connection", return_value=conn):
        assert _session_permission_allowed(session, "messaging.reply")
        assert not _session_permission_allowed(session, "billing.manage")

    assert conn.closed


def test_legacy_workspace_cannot_claim_organization_or_platform_scope():
    conn = FakeConnection((None,))
    session = {"role": "owner", "user_id": "user-1", "workspace_id": "workspace-1"}

    with patch("database.get_connection", return_value=conn):
        assert not _session_permission_allowed(session, "organization.read")
        assert not _session_permission_allowed(session, "platform.audit")
        assert not _session_permission_allowed(session, "workspace.list")


def test_organization_workspace_uses_database_resolved_central_policy():
    conn = FakeConnection(("org-1",))
    context = Mock()
    context.allows.return_value = True
    session = {
        "role": "editor",
        "user_id": "user-1",
        "workspace_id": "workspace-1",
    }

    with patch("database.get_connection", return_value=conn), patch(
        "authorization_context.resolve_authorization_context",
        return_value=context,
    ) as resolve:
        assert _session_permission_allowed(session, "analytics.read")

    resolve.assert_called_once_with(
        conn,
        principal_type="tenant",
        authenticated=True,
        user_id="user-1",
        workspace_id="workspace-1",
        organization_id="org-1",
    )
    context.allows.assert_called_once_with("analytics.read", "workspace")
    assert conn.closed


def test_organization_workspace_denial_never_falls_back_to_session_role():
    conn = FakeConnection(("org-1",))
    context = Mock()
    context.allows.return_value = False
    session = {
        "role": "owner",
        "user_id": "user-1",
        "workspace_id": "workspace-1",
    }

    with patch("database.get_connection", return_value=conn), patch(
        "authorization_context.resolve_authorization_context",
        return_value=context,
    ):
        assert not _session_permission_allowed(session, "billing.manage")

    assert conn.closed


def test_platform_admin_uses_only_platform_policy_without_tenant_database_lookup():
    context = Mock()
    context.allows.return_value = True
    session = {"role": "platform_admin"}

    with patch(
        "authorization_context.resolve_authorization_context",
        return_value=context,
    ) as resolve, patch("database.get_connection") as get_connection:
        assert _session_permission_allowed(session, "platform.audit")

    resolve.assert_called_once_with(
        None,
        principal_type="platform",
        authenticated=True,
        platform_role="platform_admin",
    )
    context.allows.assert_called_once_with("platform.audit", "platform")
    get_connection.assert_not_called()
