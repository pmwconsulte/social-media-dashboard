"""Organization-scoped access policy for PMW Dashboard.

This module is deliberately side-effect free: it performs no database writes,
does not alter legacy users.role values, and never grants workspace access
solely because a user belongs to an organization.
"""
import re


SYSTEM_ORGANIZATION_ROLES = frozenset({
    "owner",
    "admin",
    "billing_manager",
    "manager",
    "member",
})

ORGANIZATION_ROLE_PERMISSIONS = {
    "owner": frozenset({
        "organization.read", "organization.manage",
        "organization.members.read", "organization.members.manage",
        "organization.roles.read", "organization.roles.manage",
        "organization.billing.read", "organization.billing.manage",
        "workspace.list", "workspace.create", "workspace.manage",
        "security.audit",
    }),
    "admin": frozenset({
        "organization.read",
        "organization.members.read", "organization.members.manage",
        "organization.roles.read", "organization.roles.manage",
        "workspace.list", "workspace.create", "workspace.manage",
        "security.audit",
    }),
    "billing_manager": frozenset({
        "organization.read",
        "organization.billing.read", "organization.billing.manage",
        "workspace.list",
    }),
    "manager": frozenset({
        "organization.read", "organization.members.read",
        "organization.roles.read", "workspace.list",
        "workspace.create", "workspace.manage",
    }),
    "member": frozenset({
        "organization.read", "workspace.list",
    }),
}

RESERVED_ORGANIZATION_ROLE_KEYS = SYSTEM_ORGANIZATION_ROLES
_CUSTOM_ROLE_KEY = re.compile(r"^[a-z][a-z0-9_:-]{1,79}$")


def normalize_organization_role(role):
    """Normalize a protected organization role; unknown values fail closed."""
    value = str(role or "").strip().lower()
    return value if value in SYSTEM_ORGANIZATION_ROLES else None


def permissions_for_system_role(role):
    """Return immutable permissions for a protected role, or an empty set."""
    normalized = normalize_organization_role(role)
    if normalized is None:
        return frozenset()
    return ORGANIZATION_ROLE_PERMISSIONS[normalized]


def has_organization_permission(role, permission, custom_permissions=None):
    """Check a permission for a system role or an explicitly loaded custom role."""
    normalized = normalize_organization_role(role)
    if normalized is not None:
        return permission in ORGANIZATION_ROLE_PERMISSIONS[normalized]
    if not isinstance(custom_permissions, (set, frozenset, tuple, list)):
        return False
    return permission in custom_permissions


def validate_custom_role_key(role_key):
    """Validate a custom role key while reserving all protected role names."""
    if not isinstance(role_key, str):
        return False
    value = role_key.strip().lower()
    return bool(
        _CUSTOM_ROLE_KEY.fullmatch(value)
        and value not in RESERVED_ORGANIZATION_ROLE_KEYS
    )


def workspace_role_allows(role, permission):
    """Delegate workspace permissions to existing RBAC without changing it."""
    from security_rbac import has_permission
    return has_permission(role, permission)


def can_access_workspace_membership(
    *,
    organization_membership_active,
    workspace_membership_active,
    workspace_role,
    permission,
):
    """Require both active memberships; org membership alone never grants access."""
    if organization_membership_active is not True:
        return False
    if workspace_membership_active is not True:
        return False
    return workspace_role_allows(workspace_role, permission)


def get_workspace_membership_role(conn, user_id, workspace_id):
    """Return the effective workspace role only when both memberships are active.

    The organization must also be active and its membership role must grant
    workspace.list. Missing, inactive, unknown or inconsistent membership
    data fails closed. The caller owns transaction and connection lifecycle.
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT o.status,
                      om.is_active,
                      r.role_key,
                      COALESCE(
                          ARRAY_AGG(p.permission_key)
                              FILTER (WHERE p.permission_key IS NOT NULL),
                          ARRAY[]::VARCHAR[]
                      ),
                      wm.is_active,
                      wm.role_key
               FROM workspaces w
               JOIN public.organizations o
                 ON o.id = w.organization_id
               JOIN organization_memberships om
                 ON om.organization_id = w.organization_id
                AND om.user_id = %s
               JOIN organization_roles r
                 ON r.id = om.role_id
                AND r.organization_id = om.organization_id
               LEFT JOIN organization_role_permissions p
                 ON p.role_id = r.id
               JOIN workspace_memberships wm
                 ON wm.workspace_id = w.id
                AND wm.organization_id = w.organization_id
                AND wm.user_id = om.user_id
               WHERE w.id = %s
               GROUP BY o.status, om.is_active, r.role_key,
                        wm.is_active, wm.role_key
               LIMIT 1""",
            (str(user_id), str(workspace_id)),
        )
        row = cur.fetchone()

    if not row:
        return None

    (
        organization_status,
        organization_active,
        organization_role,
        organization_permissions,
        workspace_active,
        workspace_role,
    ) = row

    if organization_status != "active":
        return None
    if organization_active is not True or workspace_active is not True:
        return None
    if not has_organization_permission(
        organization_role,
        "workspace.list",
        custom_permissions=frozenset(organization_permissions or ()),
    ):
        return None

    from security_rbac import VALID_ROLES
    if not isinstance(workspace_role, str):
        return None
    normalized_role = workspace_role.strip().lower()
    return normalized_role if normalized_role in VALID_ROLES - {"platform_admin"} else None


def ensure_system_organization_roles(conn, organization_id):
    """Create protected preset roles without storing mutable permissions.

    System-role permissions are defined exclusively in
    ORGANIZATION_ROLE_PERMISSIONS. This function is explicit and
    caller-invoked; it is never run at import or application startup.
    The caller owns commit/rollback and connection scope.
    """
    role_ids = {}
    with conn.cursor() as cur:
        for role_key in sorted(SYSTEM_ORGANIZATION_ROLES):
            cur.execute(
                """INSERT INTO organization_roles
                       (organization_id, role_key, display_name, is_system)
                   VALUES (%s, %s, %s, TRUE)
                   ON CONFLICT (organization_id, role_key) DO NOTHING
                   RETURNING id, is_system""",
                (str(organization_id), role_key, role_key.replace("_", " ").title()),
            )
            row = cur.fetchone()
            if row is None:
                cur.execute(
                    """SELECT id, is_system
                       FROM organization_roles
                       WHERE organization_id = %s AND role_key = %s
                       LIMIT 1""",
                    (str(organization_id), role_key),
                )
                row = cur.fetchone()

            if not row or row[1] is not True:
                raise RuntimeError(
                    "Protected organization role is missing or marked as custom."
                )

            role_ids[role_key] = row[0]

    return role_ids


def user_has_organization_permission(conn, user_id, organization_id, permission):
    """Check an active organization membership using a caller-owned connection.

    The caller owns transaction and connection lifecycle. Unknown roles and
    missing memberships fail closed. Custom role permissions are read from DB.
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT r.role_key,
                      COALESCE(
                          ARRAY_AGG(p.permission_key)
                              FILTER (WHERE p.permission_key IS NOT NULL),
                          ARRAY[]::VARCHAR[]
                      )
               FROM organization_memberships m
               JOIN public.organizations o
                 ON o.id = m.organization_id
                AND o.status = 'active'
               JOIN organization_roles r
                 ON r.id = m.role_id
                AND r.organization_id = m.organization_id
               LEFT JOIN organization_role_permissions p
                 ON p.role_id = r.id
               WHERE m.user_id = %s
                 AND m.organization_id = %s
                 AND m.is_active = TRUE
               GROUP BY r.role_key
               LIMIT 1""",
            (str(user_id), str(organization_id)),
        )
        row = cur.fetchone()

    if not row:
        return False
    role_key, permission_rows = row
    custom_permissions = frozenset(permission_rows or ())
    return has_organization_permission(
        role_key, permission, custom_permissions=custom_permissions
    )


def user_has_workspace_permission(conn, user_id, workspace_id, permission):
    """Require an active organization and both active memberships.

    Organization lifecycle status is checked before workspace RBAC.
    Unknown, missing or non-active organization states fail closed.
    The caller owns transaction and connection lifecycle.
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT w.organization_id,
                      o.status,
                      om.is_active,
                      wm.is_active,
                      wm.role_key,
                      r.role_key,
                      COALESCE(
                          ARRAY_AGG(p.permission_key)
                              FILTER (WHERE p.permission_key IS NOT NULL),
                          ARRAY[]::VARCHAR[]
                      )
               FROM workspaces w
               JOIN public.organizations o
                 ON o.id = w.organization_id
               JOIN organization_memberships om
                 ON om.organization_id = w.organization_id
                AND om.user_id = %s
               JOIN organization_roles r
                 ON r.id = om.role_id
                AND r.organization_id = om.organization_id
               LEFT JOIN organization_role_permissions p
                 ON p.role_id = r.id
               JOIN workspace_memberships wm
                 ON wm.workspace_id = w.id
                AND wm.organization_id = w.organization_id
                AND wm.user_id = om.user_id
               WHERE w.id = %s
               GROUP BY w.organization_id, o.status,
                        om.is_active, wm.is_active,
                        wm.role_key, r.role_key
               LIMIT 1""",
            (str(user_id), str(workspace_id)),
        )
        row = cur.fetchone()

    if not row:
        return False

    (
        _organization_id,
        organization_status,
        organization_active,
        workspace_active,
        workspace_role,
        organization_role,
        organization_permissions,
    ) = row

    if organization_status != "active":
        return False

    if not has_organization_permission(
        organization_role,
        "workspace.list",
        custom_permissions=frozenset(organization_permissions or ()),
    ):
        return False

    return can_access_workspace_membership(
        organization_membership_active=organization_active,
        workspace_membership_active=workspace_active,
        workspace_role=workspace_role,
        permission=permission,
    )
