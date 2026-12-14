-- Read-only acceptance checks for migration 005.
-- Run only on the disposable restored database after 20261214_005.
-- Never selects subscription references, tokens, message bodies, or personal secrets.
BEGIN TRANSACTION READ ONLY;

WITH expected_workspaces(id, slug) AS (
    VALUES
      ('be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID, 'pmw-consultoria-98fdcf3f'),
      ('746181b5-a798-4f0e-805e-b379d713ca9c'::UUID, 'pmw-consult-02778e56'),
      ('9e28c16c-63af-458b-b403-4f09d34df8d9'::UUID, 'pmw-default')
),
target_org AS (
    SELECT id, name, slug, status, subscription_status, subscription_plan,
           payment_provider, (subscription_id IS NOT NULL) AS has_subscription_reference
    FROM public.organizations
    WHERE slug = 'pmw-consultoria'
),
workspace_check AS (
    SELECT
        COUNT(*) = 3
        AND BOOL_AND(w.id IS NOT NULL)
        AND BOOL_AND(w.slug = e.slug)
        AND BOOL_AND(w.organization_id = o.id) AS passed
    FROM expected_workspaces e
    CROSS JOIN target_org o
    LEFT JOIN public.workspaces w ON w.id = e.id
),
role_check AS (
    SELECT
        COUNT(*) = 5
        AND COUNT(*) FILTER (WHERE is_system IS TRUE) = 5
        AND COUNT(*) FILTER (
            WHERE role_key IN ('owner','admin','billing_manager','manager','member')
        ) = 5 AS passed
    FROM public.organization_roles r
    JOIN target_org o ON o.id = r.organization_id
),
owner_check AS (
    SELECT
        COUNT(*) = 2
        AND COUNT(*) FILTER (WHERE is_primary_owner IS TRUE) = 1
        AND COUNT(*) FILTER (
            WHERE user_id = '96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID
              AND is_primary_owner IS TRUE
              AND r.role_key = 'owner'
        ) = 1
        AND COUNT(*) FILTER (
            WHERE user_id = '531620c9-05ea-4546-83bd-f174420ea871'::UUID
              AND is_primary_owner IS FALSE
              AND r.role_key = 'owner'
        ) = 1 AS passed
    FROM public.organization_memberships m
    JOIN public.organization_roles r ON r.id = m.role_id
    JOIN target_org o ON o.id = m.organization_id
),
workspace_membership_check AS (
    SELECT
        COUNT(*) = 2
        AND COUNT(*) FILTER (
            WHERE user_id IN (
                '96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID,
                '531620c9-05ea-4546-83bd-f174420ea871'::UUID
            )
        ) = 2
        AND BOOL_AND(workspace_id = 'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::UUID)
        AND BOOL_AND(role_key = 'owner' AND is_active IS TRUE) AS passed
    FROM public.workspace_memberships wm
    JOIN target_org o ON o.id = wm.organization_id
),
billing_check AS (
    SELECT
        COUNT(*) = 1
        AND BOOL_AND(status = 'active')
        AND BOOL_AND(subscription_status = 'active')
        AND BOOL_AND(subscription_plan = 'starter')
        AND BOOL_AND(payment_provider = 'paypal')
        AND BOOL_AND(has_subscription_reference) AS passed
    FROM target_org
)
SELECT 'organization_exists' AS check_name, EXISTS (SELECT 1 FROM target_org) AS passed
UNION ALL SELECT 'three_original_workspaces_assigned', COALESCE((SELECT passed FROM workspace_check), FALSE)
UNION ALL SELECT 'five_protected_system_roles', COALESCE((SELECT passed FROM role_check), FALSE)
UNION ALL SELECT 'two_owners_one_primary', COALESCE((SELECT passed FROM owner_check), FALSE)
UNION ALL SELECT 'two_verified_workspace_memberships', COALESCE((SELECT passed FROM workspace_membership_check), FALSE)
UNION ALL SELECT 'organization_starter_billing_mirror', COALESCE((SELECT passed FROM billing_check), FALSE);

-- Reconfirm legacy user roles, active state, workspace association, and
-- original workspace-level subscription metadata remain unchanged.
SELECT
    u.id,
    u.created_at::DATE AS created_date,
    u.role AS legacy_role,
    u.is_active,
    w.slug AS workspace_slug,
    (w.subscription_status = 'active') AS workspace_subscription_active,
    (w.subscription_plan = 'starter') AS workspace_plan_starter,
    (w.payment_provider = 'paypal') AS workspace_provider_paypal,
    (w.subscription_id IS NOT NULL) AS workspace_subscription_reference_present
FROM public.users u
JOIN public.workspaces w ON w.id = u.workspace_id
WHERE u.id IN (
    '96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::UUID,
    '531620c9-05ea-4546-83bd-f174420ea871'::UUID
)
ORDER BY u.created_at;

COMMIT;
