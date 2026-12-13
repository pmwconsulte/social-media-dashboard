"""Trusted authorization-context resolution for platform and tenant principals.

The caller must first revalidate the authentication session. Tenant roles and
memberships are never accepted from the browser session: they are loaded from
the database on every resolution. This module performs no writes.
"""
from dataclasses import dataclass
from typing import FrozenSet, Optional

from authorization_policy import authorize_permission


class AuthorizationResolutionError(RuntimeError):
    """Authorization context could not be safely resolved."""


@dataclass(frozen=True)
class AuthorizationContext:
    principal_type: str
    authenticated: bool
    platform_role: Optional[str] = None
    organization_id: Optional[str] = None
    organization_membership_active: Optional[bool] = None
    organization_role: Optional[str] = None
    organization_permissions: FrozenSet[str] = frozenset()
    workspace_id: Optional[str] = None
    workspace_membership_active: Optional[bool] = None
    workspace_role: Optional[str] = None
    workspace_permissions: FrozenSet[str] = frozenset()

    def allows(self, permission, scope):
        """Evaluate this trusted snapshot through the central policy."""
        return authorize_permission(
            principal_type=self.principal_type,
            authenticated=self.authenticated,
            permission=permission,
            scope=scope,
            platform_role=self.platform_role,
            organization_membership_active=self.organization_membership_active,
            workspace_membership_active=self.workspace_membership_active,
            organization_role=self.organization_role,
            organization_permissions=self.organization_permissions,
            workspace_role=self.workspace_role,
            workspace_permissions=self.workspace_permissions,
        )


def _as_frozen_permissions(values):
    if values is None:
        return frozenset()
    if not isinstance(values, (list, tuple, set, frozenset)):
        raise AuthorizationResolutionError("Invalid permission data returned by database.")
    if any(not isinstance(value, str) or not value for value in values):
        raise AuthorizationResolutionError("Invalid permission key returned by database.")
    return frozenset(values)


def resolve_authorization_context(
    conn,
    *,
    principal_type,
    authenticated,
    user_id=None,
    workspace_id=None,
    organization_id=None,
    platform_role=None,
):
    """Resolve a fail-closed authorization snapshot using a caller-owned DB connection.

    The caller is responsible for revalidating the session before calling this
    function. For platform principals, platform_role must come from that
    revalidated environment-admin identity, never from a tenant user row.
    Tenant roles, memberships, and permission grants are always database-backed.
    """
    if authenticated is not True:
        return None

    if principal_type == "platform":
        if str(platform_role or "").strip().lower() != "platform_admin":
            return None
        # Platform identity is deliberately independent of tenant/workspace data.
        return AuthorizationContext(
            principal_type="platform",
            authenticated=True,
            platform_role="platform_admin",
        )

    if principal_type != "tenant" or not user_id:
        return None

    # A tenant principal must never carry a platform-role claim. Reject the
    # mixed identity before touching tenant data, rather than silently ignoring
    # a platform privilege claim supplied with the wrong principal type.
    if platform_role is not None:
        return None

    try:
        with conn.cursor() as cur:
            if organization_id is not None and workspace_id is None:
                cur.execute(
                    """SELECT u.id,
                              om.organization_id,
                              om.is_active,
                              r.role_key,
                              COALESCE(
                                  ARRAY_AGG(p.permission_key)
                                      FILTER (WHERE p.permission_key IS NOT NULL),
                                  ARRAY[]::VARCHAR[]
                              )
                       FROM users u
                       JOIN organization_memberships om
                         ON om.user_id = u.id
                        AND om.organization_id = %s
                       JOIN public.organizations o
                         ON o.id = om.organization_id
                        AND o.status = 'active'
                       JOIN organization_roles r
                         ON r.id = om.role_id
                        AND r.organization_id = om.organization_id
                       LEFT JOIN organization_role_permissions p
                         ON p.role_id = r.id
                       WHERE u.id = %s
                         AND COALESCE(u.is_active, TRUE) = TRUE
                       GROUP BY u.id, om.organization_id, om.is_active, r.role_key
                       LIMIT 1""",
                    (str(organization_id), str(user_id)),
                )
                row = cur.fetchone()
                if not row:
                    return None
                _db_user_id, db_org_id, org_active, org_role, org_permissions = row
                return AuthorizationContext(
                    principal_type="tenant",
                    authenticated=True,
                    organization_id=str(db_org_id),
                    organization_membership_active=org_active,
                    organization_role=org_role,
                    organization_permissions=_as_frozen_permissions(org_permissions),
                )

            if not workspace_id:
                return None

            cur.execute(
                """SELECT u.id,
                          w.id,
                          w.organization_id,
                          om.is_active,
                          org_role.role_key,
                          COALESCE(
                              ARRAY_AGG(DISTINCT org_perm.permission_key)
                                  FILTER (WHERE org_perm.permission_key IS NOT NULL),
                              ARRAY[]::VARCHAR[]
                          ),
                          wm.is_active,
                          wm.role_key
                   FROM users u
                   JOIN workspaces w
                     ON w.id = %s
                   JOIN public.organizations o
                     ON o.id = w.organization_id
                    AND o.status = 'active'
                   LEFT JOIN organization_memberships om
                     ON om.user_id = u.id
                    AND om.organization_id = w.organization_id
                   LEFT JOIN organization_roles org_role
                     ON org_role.id = om.role_id
                    AND org_role.organization_id = om.organization_id
                   LEFT JOIN organization_role_permissions org_perm
                     ON org_perm.role_id = org_role.id
                   LEFT JOIN workspace_memberships wm
                     ON wm.user_id = u.id
                    AND wm.workspace_id = w.id
                    AND wm.organization_id = w.organization_id
                   WHERE u.id = %s
                     AND w.organization_id IS NOT NULL
                     AND (%s IS NULL OR w.organization_id = %s)
                     AND COALESCE(u.is_active, TRUE) = TRUE
                   GROUP BY u.id, w.id, w.organization_id, om.is_active,
                            org_role.role_key, wm.is_active, wm.role_key
                   LIMIT 1""",
                (str(workspace_id), str(user_id), str(organization_id) if organization_id is not None else None, str(organization_id) if organization_id is not None else None),
            )
            row = cur.fetchone()

        if not row:
            return None

        (
            _db_user_id,
            db_workspace_id,
            db_org_id,
            org_active,
            org_role,
            org_permissions,
            workspace_active,
            workspace_role,
        ) = row

        return AuthorizationContext(
            principal_type="tenant",
            authenticated=True,
            organization_id=str(db_org_id),
            organization_membership_active=org_active,
            organization_role=org_role,
            organization_permissions=_as_frozen_permissions(org_permissions),
            workspace_id=str(db_workspace_id),
            workspace_membership_active=workspace_active,
            workspace_role=workspace_role,
        )
    except AuthorizationResolutionError:
        raise
    except Exception as exc:
        # A DB outage or malformed query must never become an authorization grant.
        raise AuthorizationResolutionError(
            "Unable to resolve authorization context."
        ) from exc
