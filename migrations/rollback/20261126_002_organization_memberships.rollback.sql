-- Rollback for 20261126_002_organization_memberships.sql
-- Refuses rollback if membership/role data has been created.

BEGIN;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.workspace_memberships)
       OR EXISTS (SELECT 1 FROM public.organization_memberships)
       OR EXISTS (SELECT 1 FROM public.organization_role_permissions)
       OR EXISTS (SELECT 1 FROM public.organization_roles) THEN
        RAISE EXCEPTION
            'Rollback blocked: membership or role data exists. Export/reconcile data and use a dedicated rollback plan.';
    END IF;
END
$$;

DROP INDEX IF EXISTS public.idx_workspace_memberships_workspace_active;
DROP INDEX IF EXISTS public.idx_workspace_memberships_user_active;
DROP INDEX IF EXISTS public.idx_organization_memberships_org_active;
DROP INDEX IF EXISTS public.idx_organization_memberships_user_active;

DROP TABLE IF EXISTS public.workspace_memberships;
DROP TABLE IF EXISTS public.organization_memberships;
DROP TABLE IF EXISTS public.organization_role_permissions;
DROP TABLE IF EXISTS public.organization_roles;

DROP INDEX IF EXISTS public.uq_workspaces_id_organization;
DROP FUNCTION IF EXISTS public.guard_system_organization_role_permissions();
DROP FUNCTION IF EXISTS public.guard_system_organization_roles();

COMMIT;
