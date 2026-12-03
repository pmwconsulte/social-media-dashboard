"""Central, fail-closed authorization policy for platform and tenant scopes.

This module is pure policy: it performs no I/O and is not wired into routes.
Callers must supply identity and membership facts obtained from trusted sources.
"""
from organization_access import has_organization_permission
from security_rbac import ROLE_PERMISSIONS, has_permission


PLATFORM_PERMISSIONS = frozenset({
    "platform.health.read",
    "platform.config.manage",
    "platform.audit",
})


def _workspace_permission_allows(role, permission):
    """Resolve permissions only from the five fixed workspace roles."""
    normalized = str(role or "").strip().lower()
    if normalized not in {"owner", "admin", "editor", "analyst", "viewer"}:
        return False
    return has_permission(normalized, permission)


def authorize_permission(
    *,
    principal_type,
    authenticated,
    permission,
    scope,
    platform_role=None,
    organization_membership_active=None,
    workspace_membership_active=None,
    organization_role=None,
    organization_permissions=None,
    workspace_role=None,
    workspace_permissions=None,
):
    """Authorize a platform, organization, or workspace operation.

    Platform principals are confined to the explicit control-plane allowlist.
    Tenant workspace access requires active organization and workspace
    memberships, organization visibility permission, and a workspace grant.
    Organization roles never grant operational workspace permissions.
    Unknown or incomplete context always denies.
    """
    if authenticated is not True or not isinstance(permission, str) or not permission:
        return False

    if principal_type == "platform":
        return (
            scope == "platform"
            and str(platform_role or "").strip().lower() == "platform_admin"
            and permission in PLATFORM_PERMISSIONS
        )

    if principal_type != "tenant":
        return False

    # Tenant identities can never invoke platform control-plane permissions.
    if permission in PLATFORM_PERMISSIONS or permission.startswith("platform."):
        return False

    if scope == "organization":
        if organization_membership_active is not True:
            return False
        return has_organization_permission(
            organization_role,
            permission,
            custom_permissions=organization_permissions,
        )

    if scope != "workspace":
        return False

    if organization_membership_active is not True:
        return False
    if workspace_membership_active is not True:
        return False

    # Organization scope is a necessary visibility gate, not an operational grant.
    if not has_organization_permission(
        organization_role,
        "workspace.list",
        custom_permissions=organization_permissions,
    ):
        return False

    # workspace_permissions is retained as an ignored compatibility argument.
    # No caller-supplied permission set may grant workspace access.
    return _workspace_permission_allows(workspace_role, permission)
