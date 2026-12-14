-- Rollback for 20261214_005_organization_data_backfill.sql
-- PREPARATION ONLY: disposable restored database, after explicit review.
-- Removes only the exact, untouched PMW Consultoria seed created by migration 005.
-- Does not delete workspaces, users, social data, billing, PayPal history, or tokens.

BEGIN;

LOCK TABLE
    public.organizations,
    public.organization_roles,
    public.organization_role_permissions,
    public.organization_memberships,
    public.workspace_memberships,
    public.workspaces,
    public.users
IN SHARE ROW EXCLUSIVE MODE;

DO $rollback$
DECLARE
    v_org_id UUID;
    v_rows INTEGER;
BEGIN
    SELECT id INTO v_org_id
    FROM public.organizations
    WHERE slug = 'pmw-consultoria'
      AND name = 'PMW Consultoria'
      AND status = 'active'
      AND subscription_status = 'active'
      AND subscription_plan = 'starter'
      AND payment_provider = 'paypal'
      AND subscription_id IS NOT NULL;

    IF v_org_id IS NULL THEN
        RAISE EXCEPTION
            'Expected PMW Consultoria seed not found or billing/lifecycle differs; rollback blocked.';
    END IF;

    IF (SELECT COUNT(*) FROM public.organizations WHERE slug = 'pmw-consultoria') <> 1
       OR (SELECT COUNT(*) FROM public.workspaces WHERE organization_id = v_org_id) <> 3
       OR (SELECT COUNT(*) FROM public.organization_roles WHERE organization_id = v_org_id) <> 5
       OR (SELECT COUNT(*) FROM public.organization_role_permissions p
            JOIN public.organization_roles r ON r.id = p.role_id
            WHERE r.organization_id = v_org_id) <> 0
       OR (SELECT COUNT(*) FROM public.organization_memberships WHERE organization_id = v_org_id) <> 2
       OR (SELECT COUNT(*) FROM public.workspace_memberships WHERE organization_id = v_org_id) <> 2 THEN
        RAISE EXCEPTION
            'Seed has changed or contains additional data; rollback blocked for manual review.';
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.organization_roles
        WHERE organization_id = v_org_id
          AND (is_system IS DISTINCT FROM TRUE
               OR role_key NOT IN ('owner','admin','billing_manager','manager','member'))
    ) THEN
        RAISE EXCEPTION
            'Unexpected or custom organization roles found; rollback blocked.';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM public.organization_memberships m
        JOIN public.organization_roles r ON r.id = m.role_id
        WHERE m.organization_id = v_org_id
          AND (
            r.role_key <> 'owner'
            OR m.is_active IS DISTINCT FROM TRUE
            OR (m.user_id = '96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID
                AND m.is_primary_owner IS DISTINCT FROM TRUE)
            OR (m.user_id = '531620c9-05ea-4546-83bd-f174420ea871'::UUID
                AND m.is_primary_owner IS DISTINCT FROM FALSE)
            OR m.user_id NOT IN (
                '96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID,
                '531620c9-05ea-4546-83bd-f174420ea871'::UUID
            )
          )
    ) THEN
        RAISE EXCEPTION
            'Organization owner memberships have changed; rollback blocked.';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM public.workspace_memberships wm
        WHERE wm.organization_id = v_org_id
          AND (
            wm.workspace_id <> 'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID
            OR wm.role_key <> 'owner'
            OR wm.is_active IS DISTINCT FROM TRUE
            OR wm.user_id NOT IN (
                '96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID,
                '531620c9-05ea-4546-83bd-f174420ea871'::UUID
            )
          )
    ) THEN
        RAISE EXCEPTION
            'Workspace memberships have changed; rollback blocked.';
    END IF;

    -- Ensure the original workspaces still carry the untouched Starter billing mirror.
    IF NOT EXISTS (
        SELECT 1 FROM public.workspaces
        WHERE id = 'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID
          AND slug = 'pmw-consultoria-98fdcf3f'
          AND subscription_status = 'active'
          AND subscription_plan = 'starter'
          AND payment_provider = 'paypal'
          AND subscription_id IS NOT NULL
    ) THEN
        RAISE EXCEPTION
            'Original workspace billing mirror is not intact; rollback blocked.';
    END IF;

    DELETE FROM public.workspace_memberships
    WHERE organization_id = v_org_id;

    DELETE FROM public.organization_memberships
    WHERE organization_id = v_org_id;

    -- The migration-002 guards intentionally protect system roles. Temporarily
    -- remove only their exact known triggers inside this transaction, remove the
    -- exact seed roles, then restore the original triggers before commit.
    DROP TRIGGER IF EXISTS trg_guard_system_organization_roles
        ON public.organization_roles;
    DROP TRIGGER IF EXISTS trg_guard_system_organization_role_permissions
        ON public.organization_role_permissions;

    DELETE FROM public.organization_roles
    WHERE organization_id = v_org_id;

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    IF v_rows <> 5 THEN
        RAISE EXCEPTION 'Expected to remove 5 seed roles; removed %.', v_rows;
    END IF;

    UPDATE public.workspaces
       SET organization_id = NULL
     WHERE organization_id = v_org_id;

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    IF v_rows <> 3 THEN
        RAISE EXCEPTION 'Expected to unassign 3 seed workspaces; changed %.', v_rows;
    END IF;

    DELETE FROM public.organizations
    WHERE id = v_org_id;

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    IF v_rows <> 1 THEN
        RAISE EXCEPTION 'Expected to remove 1 seed organization; removed %.', v_rows;
    END IF;

    -- Restore the exact migration-002 protections.
    CREATE TRIGGER trg_guard_system_organization_roles
    BEFORE UPDATE OR DELETE ON public.organization_roles
    FOR EACH ROW
    EXECUTE FUNCTION public.guard_system_organization_roles();

    CREATE TRIGGER trg_guard_system_organization_role_permissions
    BEFORE INSERT OR UPDATE OR DELETE
    ON public.organization_role_permissions
    FOR EACH ROW
    EXECUTE FUNCTION public.guard_system_organization_role_permissions();

    RAISE NOTICE
        'Migration 005 seed rolled back. Original workspaces, users, billing, and business data were retained.';
END
$rollback$;

COMMIT;
