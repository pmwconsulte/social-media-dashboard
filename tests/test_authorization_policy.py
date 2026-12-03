import pytest

from authorization_policy import authorize_permission


def tenant(**overrides):
    values = {
        "principal_type": "tenant",
        "authenticated": True,
        "permission": "analytics.read",
        "scope": "workspace",
        "organization_membership_active": True,
        "workspace_membership_active": True,
        "organization_role": "member",
        "workspace_role": "viewer",
    }
    values.update(overrides)
    return authorize_permission(**values)


def platform(**overrides):
    values = {
        "principal_type": "platform",
        "authenticated": True,
        "permission": "platform.health.read",
        "scope": "platform",
        "platform_role": "platform_admin",
    }
    values.update(overrides)
    return authorize_permission(**values)


@pytest.mark.parametrize("permission", [
    "platform.health.read", "platform.config.manage", "platform.audit",
])
def test_platform_admin_has_only_explicit_control_plane_permissions(permission):
    assert platform(permission=permission)


@pytest.mark.parametrize("permission", [
    "workspace.read", "accounts.read", "analytics.read", "reports.read",
    "messaging.read", "messaging.reply", "billing.manage", "integrations.manage",
    "security.audit", "organization.read",
])
def test_platform_admin_cannot_access_tenant_or_organization_data(permission):
    assert not platform(permission=permission)


@pytest.mark.parametrize("permission", [
    "platform.health.read", "platform.config.manage", "platform.audit",
    "platform.superuser",
])
def test_tenant_cannot_access_platform_control_plane(permission):
    assert not tenant(permission=permission)


def test_tenant_workspace_access_requires_all_membership_gates():
    assert tenant()
    assert not tenant(organization_membership_active=False)
    assert not tenant(workspace_membership_active=False)
    assert not tenant(organization_membership_active=None)
    assert not tenant(workspace_membership_active=None)


def test_organization_owner_does_not_automatically_get_workspace_access():
    assert not tenant(
        organization_role="owner",
        workspace_membership_active=False,
        workspace_role="owner",
        permission="workspace.manage",
    )


def test_organization_role_does_not_replace_workspace_permission():
    assert not tenant(
        organization_role="owner",
        workspace_role="viewer",
        permission="accounts.manage",
    )


def test_workspace_role_does_not_replace_organization_visibility_gate():
    assert not tenant(
        organization_role="custom_no_workspace_list",
        organization_permissions={"organization.read"},
        workspace_role="owner",
        permission="accounts.manage",
    )


@pytest.mark.parametrize("role", ["owner", "admin", "editor", "analyst", "viewer"])
def test_only_five_fixed_workspace_roles_are_accepted(role):
    assert tenant(workspace_role=role, permission="workspace.read")


def test_custom_workspace_permissions_cannot_grant_access():
    assert not tenant(
        workspace_role="custom_analyst",
        workspace_permissions={"analytics.read", "reports.read"},
    )
    assert not tenant(
        workspace_role="viewer",
        workspace_permissions={"accounts.manage"},
        permission="accounts.manage",
    )


def test_unknown_workspace_role_cannot_be_rescued_by_custom_permissions():
    assert not tenant(
        workspace_role="custom_owner",
        workspace_permissions={"workspace.manage", "billing.manage"},
        permission="billing.manage",
    )


@pytest.mark.parametrize("role", ["platform_admin", "unknown", None, ""])
def test_invalid_workspace_roles_fail_closed(role):
    assert not tenant(workspace_role=role)


@pytest.mark.parametrize("scope", ["platform", "unknown", None])
def test_tenant_workspace_operation_rejects_wrong_scope(scope):
    assert not tenant(scope=scope)


def test_incomplete_or_unauthenticated_context_fails_closed():
    assert not tenant(authenticated=False)
    assert not tenant(authenticated=None)
    assert not tenant(permission=None)
    assert not tenant(permission="")
    assert not platform(platform_role="owner")
    assert not platform(scope="workspace")
    assert not platform(principal_type="tenant")
