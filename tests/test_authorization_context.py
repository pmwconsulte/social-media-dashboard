import unittest

from authorization_context import (
    AuthorizationResolutionError,
    resolve_authorization_context,
)


class FakeCursor:
    def __init__(self, row=None, error=None):
        self.row = row
        self.error = error
        self.calls = []
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return False
    def execute(self, query, params):
        self.calls.append((query, params))
        if self.error:
            raise self.error
    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, row=None, error=None):
        self.cur = FakeCursor(row, error)
    def cursor(self):
        return self.cur


class AuthorizationContextResolverTests(unittest.TestCase):
    def test_unauthenticated_identity_is_rejected_without_database_access(self):
        conn = FakeConnection()
        self.assertIsNone(resolve_authorization_context(
            conn, principal_type="tenant", authenticated=False,
            user_id="user-1", workspace_id="workspace-1",
        ))
        self.assertEqual(conn.cur.calls, [])

    def test_platform_identity_is_separate_from_tenant_and_database(self):
        conn = FakeConnection()
        context = resolve_authorization_context(
            conn, principal_type="platform", authenticated=True,
            platform_role="platform_admin", workspace_id="workspace-1",
        )
        self.assertIsNotNone(context)
        self.assertTrue(context.allows("platform.health.read", "platform"))
        self.assertFalse(context.allows("analytics.read", "workspace"))
        self.assertEqual(conn.cur.calls, [])

    def test_platform_role_cannot_be_claimed_by_tenant(self):
        conn = FakeConnection()
        self.assertIsNone(resolve_authorization_context(
            conn, principal_type="tenant", authenticated=True,
            platform_role="platform_admin", user_id="user-1",
            workspace_id="workspace-1",
        ))
        self.assertEqual(conn.cur.calls, [])

    def test_workspace_context_loads_memberships_from_database(self):
        conn = FakeConnection((
            "user-1", "workspace-1", "org-1", True, "member",
            ["workspace.list"], True, "viewer",
        ))
        context = resolve_authorization_context(
            conn, principal_type="tenant", authenticated=True,
            user_id="user-1", workspace_id="workspace-1",
            organization_id="org-1",
        )
        self.assertIsNotNone(context)
        self.assertTrue(context.allows("analytics.read", "workspace"))
        self.assertFalse(context.allows("accounts.manage", "workspace"))
        query, params = conn.cur.calls[0]
        self.assertIn("ON w.id = %s", query)
        self.assertIn("JOIN public.organizations o", query)
        self.assertIn("AND o.status = 'active'", query)
        self.assertEqual(query.count("%s"), 4)
        self.assertEqual(
            params,
            ("workspace-1", "user-1", "org-1", "org-1"),
        )

    def test_inactive_or_missing_membership_fails_closed(self):
        for row in (
            ("user-1", "workspace-1", "org-1", False, "member",
             ["workspace.list"], True, "owner"),
            ("user-1", "workspace-1", "org-1", True, "member",
             ["workspace.list"], False, "owner"),
            ("user-1", "workspace-1", "org-1", None, None,
             [], None, None),
            None,
        ):
            with self.subTest(row=row):
                context = resolve_authorization_context(
                    FakeConnection(row), principal_type="tenant",
                    authenticated=True, user_id="user-1",
                    workspace_id="workspace-1",
                )
                self.assertTrue(
                    context is None
                    or not context.allows("accounts.manage", "workspace")
                )

    def test_organization_context_uses_database_permissions(self):
        conn = FakeConnection((
            "user-1", "org-1", True, "billing_manager",
            ["organization.billing.read", "workspace.list"],
        ))
        context = resolve_authorization_context(
            conn, principal_type="tenant", authenticated=True,
            user_id="user-1", organization_id="org-1",
        )
        self.assertTrue(context.allows("organization.billing.read", "organization"))
        self.assertFalse(context.allows("organization.members.manage", "organization"))
        query, params = conn.cur.calls[0]
        self.assertIn("JOIN public.organizations o", query)
        self.assertIn("AND o.status = 'active'", query)
        self.assertEqual(params, ("org-1", "user-1"))

    def test_database_failure_raises_closed_resolution_error(self):
        with self.assertRaises(AuthorizationResolutionError):
            resolve_authorization_context(
                FakeConnection(error=RuntimeError("database unavailable")),
                principal_type="tenant", authenticated=True,
                user_id="user-1", workspace_id="workspace-1",
            )

    def test_invalid_permission_payload_fails_closed(self):
        with self.assertRaises(AuthorizationResolutionError):
            resolve_authorization_context(
                FakeConnection((
                    "user-1", "workspace-1", "org-1", True, "custom",
                    [None], True, "viewer",
                )),
                principal_type="tenant", authenticated=True,
                user_id="user-1", workspace_id="workspace-1",
            )


    def test_workspace_query_without_organization_filter_has_matching_parameters(self):
        conn = FakeConnection((
            "user-1", "workspace-1", "org-1", True, "member",
            ["workspace.list"], True, "viewer",
        ))
        context = resolve_authorization_context(
            conn, principal_type="tenant", authenticated=True,
            user_id="user-1", workspace_id="workspace-1",
        )
        self.assertIsNotNone(context)
        query, params = conn.cur.calls[0]
        self.assertEqual(query.count("%s"), len(params))
        self.assertEqual(params, ("workspace-1", "user-1", None, None))

    def test_workspace_membership_without_organization_visibility_is_denied(self):
        conn = FakeConnection((
            "user-1", "workspace-1", "org-1", True, "custom_role",
            ["organization.read"], True, "owner",
        ))
        context = resolve_authorization_context(
            conn, principal_type="tenant", authenticated=True,
            user_id="user-1", workspace_id="workspace-1",
        )
        self.assertFalse(context.allows("accounts.manage", "workspace"))

    def test_workspace_membership_with_inactive_organization_is_denied(self):
        conn = FakeConnection((
            "user-1", "workspace-1", "org-1", False, "owner",
            ["workspace.list"], True, "owner",
        ))
        context = resolve_authorization_context(
            conn, principal_type="tenant", authenticated=True,
            user_id="user-1", workspace_id="workspace-1",
        )
        self.assertFalse(context.allows("accounts.manage", "workspace"))

    def test_workspace_membership_with_inactive_workspace_is_denied(self):
        conn = FakeConnection((
            "user-1", "workspace-1", "org-1", True, "owner",
            ["workspace.list"], False, "owner",
        ))
        context = resolve_authorization_context(
            conn, principal_type="tenant", authenticated=True,
            user_id="user-1", workspace_id="workspace-1",
        )
        self.assertFalse(context.allows("accounts.manage", "workspace"))

    def test_workspace_organization_mismatch_returns_no_context(self):
        conn = FakeConnection(None)
        context = resolve_authorization_context(
            conn, principal_type="tenant", authenticated=True,
            user_id="user-1", workspace_id="workspace-1",
            organization_id="different-org",
        )
        self.assertIsNone(context)
        self.assertEqual(
            conn.cur.calls[0][1],
            ("workspace-1", "user-1", "different-org", "different-org"),
        )

    def test_non_platform_role_cannot_create_platform_context(self):
        conn = FakeConnection()
        for role in ("owner", "admin", "member", None, ""):
            with self.subTest(role=role):
                self.assertIsNone(resolve_authorization_context(
                    conn, principal_type="platform", authenticated=True,
                    platform_role=role,
                ))
        self.assertEqual(conn.cur.calls, [])

    def test_unknown_principal_and_missing_workspace_do_not_query_database(self):
        conn = FakeConnection()
        self.assertIsNone(resolve_authorization_context(
            conn, principal_type="service", authenticated=True,
            user_id="user-1", workspace_id="workspace-1",
        ))
        self.assertIsNone(resolve_authorization_context(
            conn, principal_type="tenant", authenticated=True,
            user_id="user-1",
        ))
        self.assertEqual(conn.cur.calls, [])


if __name__ == "__main__":
    unittest.main()
