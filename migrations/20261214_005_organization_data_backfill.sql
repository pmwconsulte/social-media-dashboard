-- PMW organization data seeding / backfill
-- Version: 20261214_005
-- Production recovery migration. Requires the 001-004 schema and the exact audited baseline.
-- Creates PMW Consultoria, attaches the three existing workspaces, provisions
-- protected organization roles, and mirrors only the approved owner access.
-- Does not alter users, legacy roles, workspace billing, social data, or PayPal.
--
-- Expected primary owner: 96a8116f-2ebc-4aa9-b253-cc5a1fb49428 (created 2026-10-08)
-- Secondary owner:       531620c9-05ea-4546-83bd-f174420ea871 (created 2026-10-13)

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

DO $migration$
DECLARE
    v_org_id UUID;
    v_rows INTEGER;
    v_count INTEGER;
BEGIN
    -- Fail closed if this migration has already run or the target slug is occupied.
    IF EXISTS (
        SELECT 1 FROM public.organizations WHERE slug = 'pmw-consultoria'
    ) THEN
        RAISE EXCEPTION
            'Target organization slug already exists; manual reconciliation required.';
    END IF;

    -- The approved restore contains exactly these three workspaces.
    SELECT COUNT(*) INTO v_count FROM public.workspaces;
    IF v_count <> 3 THEN
        RAISE EXCEPTION
            'Expected exactly 3 workspaces; found %. Backfill blocked.', v_count;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM (VALUES
            ('be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID, 'pmw-consultoria-98fdcf3f'),
            ('746181b5-a798-4f0e-805e-b379d713ca9c'::UUID, 'pmw-consult-02778e56'),
            ('9e28c16c-63af-458b-b403-4f09d34df8d9'::UUID, 'pmw-default')
        ) AS expected(id, slug)
        LEFT JOIN public.workspaces w ON w.id = expected.id
        WHERE w.id IS NULL
           OR w.slug IS DISTINCT FROM expected.slug
           OR w.organization_id IS NOT NULL
    ) THEN
        RAISE EXCEPTION
            'Workspace identity, slug, or unassigned-state check failed.';
    END IF;

    -- No pre-existing organization RBAC data may be overwritten or merged.
    IF EXISTS (SELECT 1 FROM public.organization_roles)
       OR EXISTS (SELECT 1 FROM public.organization_role_permissions)
       OR EXISTS (SELECT 1 FROM public.organization_memberships)
       OR EXISTS (SELECT 1 FROM public.workspace_memberships) THEN
        RAISE EXCEPTION
            'Organization RBAC tables are not empty; manual reconciliation required.';
    END IF;

    -- The two approved active legacy Owners must still match their audited identities.
    SELECT COUNT(*) INTO v_count FROM public.users;
    IF v_count <> 2 THEN
        RAISE EXCEPTION
            'Expected exactly 2 users in the approved restore; found %.', v_count;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM (VALUES
            ('96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID,
             DATE '2026-10-08',
             'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID),
            ('531620c9-05ea-4546-83bd-f174420ea871'::UUID,
             DATE '2026-10-13',
             'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID)
        ) AS expected(user_id, created_date, workspace_id)
        LEFT JOIN public.users u ON u.id = expected.user_id
        WHERE u.id IS NULL
           OR u.created_at::DATE IS DISTINCT FROM expected.created_date
           OR u.role IS DISTINCT FROM 'owner'
           OR u.is_active IS DISTINCT FROM TRUE
           OR u.workspace_id IS DISTINCT FROM expected.workspace_id
    ) THEN
        RAISE EXCEPTION
            'Approved owner identity, creation date, active state, role, or workspace check failed.';
    END IF;

    -- The paid Starter PayPal subscription must exist exactly once on its original workspace.
    SELECT COUNT(*) INTO v_count
    FROM public.workspaces
    WHERE subscription_status = 'active'
      AND subscription_plan = 'starter'
      AND payment_provider = 'paypal'
      AND subscription_id IS NOT NULL;

    IF v_count <> 1 OR NOT EXISTS (
        SELECT 1
        FROM public.workspaces
        WHERE id = 'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID
          AND slug = 'pmw-consultoria-98fdcf3f'
          AND subscription_status = 'active'
          AND subscription_plan = 'starter'
          AND payment_provider = 'paypal'
          AND subscription_id IS NOT NULL
    ) THEN
        RAISE EXCEPTION
            'Expected exactly one active Starter PayPal subscription on the approved workspace.';
    END IF;

    -- Create the organization by copying billing metadata from the approved
    -- Starter workspace. The subscription reference is never emitted in output.
    INSERT INTO public.organizations (
        name,
        slug,
        subscription_status,
        subscription_plan,
        payment_provider,
        subscription_id,
        trial_started_at,
        trial_ends_at,
        status
    )
    SELECT
        'PMW Consultoria',
        'pmw-consultoria',
        w.subscription_status,
        w.subscription_plan,
        w.payment_provider,
        w.subscription_id,
        w.trial_started_at,
        w.trial_ends_at,
        'active'
    FROM public.workspaces w
    WHERE w.id = 'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID
      AND w.slug = 'pmw-consultoria-98fdcf3f'
    RETURNING id INTO v_org_id;

    IF v_org_id IS NULL THEN
        RAISE EXCEPTION 'Organization creation did not return an ID.';
    END IF;

    -- Provision exactly the five protected system roles. Permissions for
    -- these roles remain defined in organization_access.py, not in the DB.
    INSERT INTO public.organization_roles (
        organization_id, role_key, display_name, is_system
    )
    VALUES
        (v_org_id, 'owner', 'Owner', TRUE),
        (v_org_id, 'admin', 'Admin', TRUE),
        (v_org_id, 'billing_manager', 'Billing Manager', TRUE),
        (v_org_id, 'manager', 'Manager', TRUE),
        (v_org_id, 'member', 'Member', TRUE);

    -- Assign the three original workspaces without changing IDs or slugs.
    UPDATE public.workspaces
       SET organization_id = v_org_id
     WHERE id IN (
        'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID,
        '746181b5-a798-4f0e-805e-b379d713ca9c'::UUID,
        '9e28c16c-63af-458b-b403-4f09d34df8d9'::UUID
     )
       AND organization_id IS NULL;

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    IF v_rows <> 3 THEN
        RAISE EXCEPTION
            'Expected to assign 3 workspaces; assigned %.', v_rows;
    END IF;

    -- Both existing Owners retain the organization owner role.
    -- Only Account 1 is marked as the primary owner.
    INSERT INTO public.organization_memberships (
        organization_id, user_id, role_id, is_active, is_primary_owner
    )
    SELECT
        v_org_id,
        expected.user_id,
        r.id,
        TRUE,
        expected.is_primary_owner
    FROM (VALUES
        ('96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID, TRUE),
        ('531620c9-05ea-4546-83bd-f174420ea871'::UUID, FALSE)
    ) AS expected(user_id, is_primary_owner)
    JOIN public.organization_roles r
      ON r.organization_id = v_org_id
     AND r.role_key = 'owner';

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    IF v_rows <> 2 THEN
        RAISE EXCEPTION
            'Expected to create 2 organization memberships; created %.', v_rows;
    END IF;

    -- Reproduce only the two users' verified existing workspace access.
    -- Their legacy users.role values and users.workspace_id values are untouched.
    INSERT INTO public.workspace_memberships (
        organization_id, workspace_id, user_id, role_key, is_active
    )
    SELECT
        v_org_id,
        u.workspace_id,
        u.id,
        u.role,
        TRUE
    FROM public.users u
    WHERE u.id IN (
        '96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID,
        '531620c9-05ea-4546-83bd-f174420ea871'::UUID
    )
      AND u.workspace_id = 'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID
      AND u.role = 'owner'
      AND u.is_active IS TRUE;

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    IF v_rows <> 2 THEN
        RAISE EXCEPTION
            'Expected to create 2 workspace memberships; created %.', v_rows;
    END IF;

    -- Postconditions: exactly one primary Owner, two Owners, three workspaces,
    -- and two workspace memberships. Workspace billing mirrors remain unchanged.
    IF (SELECT COUNT(*) FROM public.workspaces WHERE organization_id = v_org_id) <> 3
       OR (SELECT COUNT(*) FROM public.organization_roles WHERE organization_id = v_org_id) <> 5
       OR (SELECT COUNT(*) FROM public.organization_memberships WHERE organization_id = v_org_id) <> 2
       OR (SELECT COUNT(*) FROM public.organization_memberships
            WHERE organization_id = v_org_id AND is_primary_owner IS TRUE) <> 1
       OR NOT EXISTS (
            SELECT 1 FROM public.organization_memberships
            WHERE organization_id = v_org_id
              AND user_id = '96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID
              AND is_primary_owner IS TRUE
       )
       OR NOT EXISTS (
            SELECT 1 FROM public.organization_memberships
            WHERE organization_id = v_org_id
              AND user_id = '531620c9-05ea-4546-83bd-f174420ea871'::UUID
              AND is_primary_owner IS FALSE
       )
       OR (SELECT COUNT(*) FROM public.workspace_memberships
            WHERE organization_id = v_org_id) <> 2 THEN
        RAISE EXCEPTION
            'Organization backfill postcondition failed; transaction will be rolled back.';
    END IF;

    RAISE NOTICE
        'Organization data backfill validated: 1 organization, 3 workspaces, 5 system roles, 2 organization owners, 1 primary owner, 2 workspace memberships.';
END
$migration$;

COMMIT;
