"""Platform administrator isolation contract.

The platform administrator is a control-plane identity, not a tenant role.
It must not inherit customer workspace capabilities.
"""
from security_rbac import has_permission


def test_platform_admin_has_only_explicit_platform_capabilities():
    assert has_permission("platform_admin", "platform.health.read")
    assert has_permission("platform_admin", "platform.config.manage")
    assert has_permission("platform_admin", "platform.audit")


def test_platform_admin_cannot_use_customer_workspace_capabilities():
    for permission in (
        "workspace.read",
        "workspace.manage",
        "users.read",
        "users.manage",
        "billing.read",
        "billing.manage",
        "accounts.read",
        "accounts.manage",
        "analytics.read",
        "reports.read",
        "messaging.read",
        "messaging.reply",
        "publishing.read",
        "publishing.create",
        "integrations.manage",
    ):
        assert not has_permission("platform_admin", permission), permission


def test_tenant_roles_cannot_use_platform_control_plane_capabilities():
    for role in ("owner", "admin", "editor", "analyst", "viewer"):
        for permission in (
            "platform.health.read",
            "platform.config.manage",
            "platform.audit",
        ):
            assert not has_permission(role, permission), (role, permission)


def test_unknown_platform_capabilities_fail_closed():
    assert not has_permission("platform_admin", "platform.superuser")
    assert not has_permission("owner", "platform.superuser")
