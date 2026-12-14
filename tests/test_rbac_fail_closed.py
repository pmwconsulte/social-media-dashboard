"""Fail-closed RBAC contract tests.

Unknown legacy/workspace roles retain the established least-privilege viewer
fallback; they must never gain write, management, or administrative rights.
Organization roles use a separate policy and unknown roles receive no
organization permissions.
"""
import pytest

from organization_access import (
    can_access_workspace_membership,
    has_organization_permission,
    normalize_organization_role,
    workspace_role_allows,
)
from security_rbac import has_permission, normalize_role


def test_valid_viewer_keeps_only_explicit_read_permissions():
    assert normalize_role("viewer") == "viewer"
    assert has_permission("viewer", "workspace.read")
    assert has_permission("viewer", "analytics.read")
    assert not has_permission("viewer", "messaging.reply")
    assert not has_permission("viewer", "accounts.manage")


@pytest.mark.parametrize("unknown_role", ["unexpected", "owner_typo", "", None])
def test_unknown_legacy_roles_fall_back_only_to_viewer_permissions(unknown_role):
    assert normalize_role(unknown_role) == "viewer"
    assert has_permission(unknown_role, "analytics.read")
    assert has_permission(unknown_role, "workspace.read")
    assert has_permission(unknown_role, "messaging.reply") is False
    assert has_permission(unknown_role, "accounts.manage") is False
    assert has_permission(unknown_role, "integrations.manage") is False


def test_unknown_workspace_role_never_inherits_elevated_permissions():
    assert workspace_role_allows("workspace_role_typo", "analytics.read")
    assert workspace_role_allows("workspace_role_typo", "workspace.read")
    assert workspace_role_allows("workspace_role_typo", "workspace.manage") is False
    assert workspace_role_allows("workspace_role_typo", "accounts.manage") is False


def test_unknown_organization_role_has_no_implicit_permissions():
    assert normalize_organization_role("owner_typo") is None
    assert has_organization_permission("owner_typo", "organization.read") is False
    assert has_organization_permission("owner_typo", "workspace.list") is False


def test_custom_organization_role_requires_explicit_permission_set():
    assert has_organization_permission(
        "custom_auditor", "security.audit", custom_permissions={"security.audit"}
    )
    assert not has_organization_permission(
        "custom_auditor", "organization.billing.manage",
        custom_permissions={"security.audit"},
    )
    assert not has_organization_permission(
        "custom_auditor", "security.audit"
    )


def test_workspace_permission_requires_both_active_memberships():
    assert can_access_workspace_membership(
        organization_membership_active=True,
        workspace_membership_active=True,
        workspace_role="viewer",
        permission="analytics.read",
    )
    assert not can_access_workspace_membership(
        organization_membership_active=False,
        workspace_membership_active=True,
        workspace_role="owner",
        permission="workspace.manage",
    )
    assert not can_access_workspace_membership(
        organization_membership_active=True,
        workspace_membership_active=False,
        workspace_role="owner",
        permission="workspace.manage",
    )


def test_organization_membership_does_not_grant_workspace_permissions_by_itself():
    assert not can_access_workspace_membership(
        organization_membership_active=True,
        workspace_membership_active=False,
        workspace_role="owner",
        permission="workspace.manage",
    )


def test_unknown_workspace_permission_is_denied_even_for_valid_role():
    assert has_permission("viewer", "organization.manage") is False
    assert has_permission("viewer", "platform.superuser") is False
