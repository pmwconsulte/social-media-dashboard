-- PMW multi-organization migration preflight
-- READ-ONLY: run only in a DEVELOPMENT database after migrations 001-004.
-- This script performs no INSERT, UPDATE, DELETE, or DDL.
-- It inventories workspace-scoped records through their original workspace
-- ownership paths. Never run this preparation script against production.

BEGIN TRANSACTION READ ONLY;

-- 1. Confirm the complete organization schema required by the backfill.
SELECT
    to_regclass('public.organizations') AS organizations_table,
    to_regclass('public.organization_roles') AS organization_roles_table,
    to_regclass('public.organization_role_permissions') AS role_permissions_table,
    to_regclass('public.organization_memberships') AS organization_memberships_table,
    to_regclass('public.workspace_memberships') AS workspace_memberships_table,
    EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'workspaces'
          AND column_name = 'organization_id'
    ) AS workspaces_has_organization_id,
    EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'organizations'
          AND column_name = 'status'
    ) AS organizations_has_lifecycle_status;

-- 2. Inventory all workspaces. Subscription references are never displayed.
SELECT
    id, name, slug, subscription_status, subscription_plan, payment_provider,
    (subscription_id IS NOT NULL) AS has_subscription_reference,
    organization_id
FROM public.workspaces
ORDER BY created_at, slug;

-- 3. Verify the exact three workspace identities.
WITH expected_workspaces(id, expected_slug) AS (
    VALUES
      ('be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::uuid, 'pmw-consultoria-98fdcf3f'),
      ('746181b5-a798-4f0e-805e-b379d713ca9c'::uuid, 'pmw-consult-02778e56'),
      ('9e28c16c-63af-458b-b403-4f09d34df8d9'::uuid, 'pmw-default')
)
SELECT e.expected_slug, e.id AS expected_workspace_id, w.slug AS actual_slug,
       (w.id IS NOT NULL) AS found,
       CASE WHEN w.id IS NULL THEN 'MISSING'
            WHEN w.slug <> e.expected_slug THEN 'SLUG_MISMATCH'
            ELSE 'OK' END AS result
FROM expected_workspaces e
LEFT JOIN public.workspaces w ON w.id = e.id
ORDER BY e.expected_slug;

-- 4. Verify expected Owners without displaying email addresses or credentials.
WITH expected_owners(id) AS (
    VALUES
      ('96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::uuid),
      ('531620c9-05ea-4546-83bd-f174420ea871'::uuid)
)
SELECT e.id AS expected_user_id, (u.id IS NOT NULL) AS found,
       u.role AS current_legacy_role, u.is_active, u.workspace_id,
       w.slug AS current_workspace_slug,
       CASE WHEN u.id IS NULL THEN 'MISSING'
            WHEN u.role <> 'owner' THEN 'ROLE_REVIEW_REQUIRED'
            WHEN u.is_active IS NOT TRUE THEN 'INACTIVE_REVIEW_REQUIRED'
            ELSE 'OK' END AS result
FROM expected_owners e
LEFT JOIN public.users u ON u.id = e.id
LEFT JOIN public.workspaces w ON w.id = u.workspace_id
ORDER BY e.id;

-- 5. Complete workspace data inventory. Metrics, reports and snapshots are
-- attributed through social_accounts because those tables have no workspace_id.
-- No tokens, message bodies, phone numbers, OAuth tokens or billing references
-- are selected.
SELECT
    w.slug,
    (SELECT COUNT(*) FROM public.users u
      WHERE u.workspace_id = w.id) AS users_count,
    (SELECT COUNT(*) FROM public.social_accounts s
      WHERE s.workspace_id = w.id) AS social_accounts_count,
    (SELECT COUNT(*) FROM public.daily_metrics d
      JOIN public.social_accounts s ON s.id = d.social_account_id
      WHERE s.workspace_id = w.id) AS daily_metrics_count,
    (SELECT COUNT(*) FROM public.ai_reports a
      JOIN public.social_accounts s ON s.id = a.social_account_id
      WHERE s.workspace_id = w.id) AS ai_reports_count,
    (SELECT COUNT(*) FROM public.whatsapp_messages m
      WHERE m.workspace_id = w.id) AS whatsapp_messages_count,
    (SELECT COUNT(*) FROM public.facebook_messenger_messages f
      WHERE f.workspace_id = w.id) AS messenger_messages_count,
    (SELECT COUNT(*) FROM public.facebook_period_snapshots p
      JOIN public.social_accounts s ON s.id = p.social_account_id
      WHERE s.workspace_id = w.id) AS facebook_snapshots_count,
    (SELECT COUNT(*) FROM public.instagram_period_snapshots p
      JOIN public.social_accounts s ON s.id = p.social_account_id
      WHERE s.workspace_id = w.id) AS instagram_snapshots_count,
    (SELECT COUNT(*) FROM public.instagram_reels_period_snapshots p
      JOIN public.social_accounts s ON s.id = p.social_account_id
      WHERE s.workspace_id = w.id) AS instagram_reels_snapshots_count,
    (SELECT COUNT(*) FROM public.instagram_insights_28d p
      JOIN public.social_accounts s ON s.id = p.social_account_id
      WHERE s.workspace_id = w.id) AS instagram_insights_28d_count,
    (SELECT COUNT(*) FROM public.facebook_instagram_links f
      WHERE EXISTS (
        SELECT 1 FROM public.social_accounts s
        WHERE s.workspace_id = w.id
          AND (s.id::text = f.social_account_id
               OR s.id = f.instagram_social_account_id)
      )) AS facebook_instagram_links_count,
    (SELECT COUNT(*) FROM public.whatsapp_message_status_events e
      WHERE e.workspace_id = w.id) AS whatsapp_status_events_count,
    (SELECT COUNT(*) FROM public.whatsapp_phone_number_workspaces p
      WHERE p.workspace_id = w.id) AS whatsapp_phone_mappings_count,
    (SELECT COUNT(*) FROM public.facebook_oauth_pending_pages p
      WHERE p.workspace_slug = w.slug) AS pending_facebook_oauth_pages_count
FROM public.workspaces w
ORDER BY w.slug;

-- 6. Global records not owned by a workspace. Preserve them unchanged.
-- PayPal webhook event IDs and payloads are deliberately not displayed.
SELECT COUNT(*) AS paypal_webhook_events_count
FROM public.paypal_webhook_events;

-- 7. Ensure the expected organization slug is not already occupied.
SELECT COUNT(*) AS existing_target_organization_count
FROM public.organizations
WHERE slug = 'pmw-consultoria';

-- 8. Ensure workspaces have not been assigned unexpectedly.
SELECT COUNT(*) AS total_workspaces,
       COUNT(*) FILTER (WHERE organization_id IS NULL) AS unassigned_workspaces,
       COUNT(*) FILTER (WHERE organization_id IS NOT NULL) AS already_assigned_workspaces
FROM public.workspaces;

-- 9. Confirm the paid Starter PayPal subscription remains on exactly one
-- workspace. Never return the subscription reference itself.
SELECT
    COUNT(*) FILTER (
        WHERE subscription_status = 'active'
          AND subscription_plan = 'starter'
          AND payment_provider = 'paypal'
          AND subscription_id IS NOT NULL
    ) AS active_paypal_starter_workspace_count,
    COUNT(DISTINCT subscription_id) FILTER (
        WHERE payment_provider = 'paypal' AND subscription_id IS NOT NULL
    ) AS distinct_paypal_subscription_count
FROM public.workspaces;



-- 10. Strictly validate the approved owner-to-workspace mapping.
-- Account 1 remains the primary owner; Account 2 remains an owner.
-- Both currently belong only to the paid Starter workspace.
WITH expected_owners(user_id, expected_workspace_id, expected_created_at) AS (
    VALUES
      (
        '96a8116f-2ebc-4aa9-b253-cc5a1fb49428'::uuid,
        'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::uuid,
        TIMESTAMPTZ '2026-10-08 17:02:46.292782'
      ),
      (
        '531620c9-05ea-4546-83bd-f174420ea871'::uuid,
        'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::uuid,
        TIMESTAMPTZ '2026-10-13 14:19:02.408711'
      )
)
SELECT e.user_id,
       (u.id IS NOT NULL) AS found,
       (u.created_at = e.expected_created_at) AS creation_timestamp_matches,
       (u.role = 'owner') AS legacy_owner_role_matches,
       (u.is_active IS TRUE) AS user_is_active,
       (u.workspace_id = e.expected_workspace_id) AS workspace_association_matches,
       (w.slug = 'pmw-consultoria-98fdcf3f') AS expected_workspace_slug_matches,
       CASE
         WHEN u.id IS NULL THEN 'BLOCK_MISSING_USER'
         WHEN u.created_at IS DISTINCT FROM e.expected_created_at THEN 'BLOCK_CREATION_TIMESTAMP_MISMATCH'
         WHEN u.role IS DISTINCT FROM 'owner' THEN 'BLOCK_LEGACY_ROLE_MISMATCH'
         WHEN u.is_active IS DISTINCT FROM TRUE THEN 'BLOCK_INACTIVE_USER'
         WHEN u.workspace_id IS DISTINCT FROM e.expected_workspace_id THEN 'BLOCK_WORKSPACE_ASSOCIATION_MISMATCH'
         WHEN w.slug IS DISTINCT FROM 'pmw-consultoria-98fdcf3f' THEN 'BLOCK_WORKSPACE_SLUG_MISMATCH'
         ELSE 'OK'
       END AS result
FROM expected_owners e
LEFT JOIN public.users u ON u.id = e.user_id
LEFT JOIN public.workspaces w ON w.id = u.workspace_id
ORDER BY e.user_id;

-- 11. Confirm the exact paid Starter subscription is attached to the approved
-- workspace. Only booleans are returned; the provider reference is never shown.
SELECT
    (subscription_status = 'active') AS starter_status_is_active,
    (subscription_plan = 'starter') AS starter_plan_matches,
    (payment_provider = 'paypal') AS payment_provider_matches,
    (subscription_id IS NOT NULL) AS subscription_reference_present,
    (trial_started_at IS NOT NULL OR trial_ends_at IS NOT NULL) AS trial_dates_present
FROM public.workspaces
WHERE id = 'be43b2c9-4bbc-40a8-8f46-c67b53e2ace7'::uuid
  AND slug = 'pmw-consultoria-98fdcf3f';

-- 12. Before the data-seeding migration, no organization or workspace
-- memberships or organization roles should have been created.
SELECT
    (SELECT COUNT(*) FROM public.organization_memberships) AS organization_memberships_before_seed,
    (SELECT COUNT(*) FROM public.workspace_memberships) AS workspace_memberships_before_seed,
    (SELECT COUNT(*) FROM public.organization_roles) AS organization_roles_before_seed,
    (SELECT COUNT(*) FROM public.organization_role_permissions) AS organization_role_permissions_before_seed;

-- 13. Verify lifecycle and primary-owner schema contracts required by seeding.
SELECT
    EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'organization_memberships'
          AND column_name = 'is_primary_owner'
          AND data_type = 'boolean'
          AND is_nullable = 'NO'
    ) AS primary_owner_column_ready,
    EXISTS (
        SELECT 1 FROM pg_catalog.pg_indexes
        WHERE schemaname = 'public'
          AND tablename = 'organization_memberships'
          AND indexname = 'uq_organization_single_primary_owner'
          AND indexdef ILIKE '%UNIQUE%'
          AND indexdef ILIKE '%WHERE (is_primary_owner = true)%'
    ) AS unique_primary_owner_index_ready,
    EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'organizations'
          AND column_name = 'status'
          AND data_type = 'character varying'
          AND character_maximum_length = 20
          AND is_nullable = 'NO'
    ) AS organization_lifecycle_column_ready;

ROLLBACK;
