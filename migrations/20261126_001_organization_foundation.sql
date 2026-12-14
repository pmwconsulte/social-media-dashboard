-- PMW multi-organization foundation
-- Version: 20261126_001
-- Apply manually in a reviewed maintenance window; never run automatically at app startup.
-- This migration is intentionally structural: it does not create organizations,
-- assign existing workspaces, or move any subscription/payment data.

BEGIN;

CREATE TABLE IF NOT EXISTS public.organizations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(255) NOT NULL UNIQUE,
    subscription_status VARCHAR(30) NOT NULL DEFAULT 'trialing',
    subscription_plan VARCHAR(50) NOT NULL DEFAULT 'trial',
    payment_provider VARCHAR(50),
    subscription_id VARCHAR(255),
    trial_started_at TIMESTAMP,
    trial_ends_at TIMESTAMP,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.workspaces
    ADD COLUMN IF NOT EXISTS organization_id UUID;


DO $$
DECLARE
    v_constraint_oid OID;
    v_workspace_column SMALLINT;
    v_organization_column SMALLINT;
BEGIN
    SELECT attnum
      INTO v_workspace_column
      FROM pg_attribute
     WHERE attrelid = 'public.workspaces'::regclass
       AND attname = 'organization_id'
       AND NOT attisdropped;

    SELECT attnum
      INTO v_organization_column
      FROM pg_attribute
     WHERE attrelid = 'public.organizations'::regclass
       AND attname = 'id'
       AND NOT attisdropped;

    IF v_workspace_column IS NULL
       OR v_organization_column IS NULL THEN
        RAISE EXCEPTION
            'Required columns for organization foreign key were not found';
    END IF;

    SELECT oid
      INTO v_constraint_oid
      FROM pg_constraint
     WHERE conrelid = 'public.workspaces'::regclass
       AND conname = 'workspaces_organization_id_fkey';

    IF v_constraint_oid IS NOT NULL THEN
        IF NOT EXISTS (
            SELECT 1
              FROM pg_constraint c
             WHERE c.oid = v_constraint_oid
               AND c.contype = 'f'
               AND c.confrelid = 'public.organizations'::regclass
               AND c.conkey = ARRAY[v_workspace_column]::SMALLINT[]
               AND c.confkey = ARRAY[v_organization_column]::SMALLINT[]
               AND c.confdeltype = 'r'
               AND c.confupdtype = 'a'
               AND c.confmatchtype = 's'
               AND c.condeferrable = FALSE
               AND c.condeferred = FALSE
        ) THEN
            RAISE EXCEPTION
                'Existing workspaces_organization_id_fkey has an unexpected definition';
        END IF;
    ELSE
        ALTER TABLE public.workspaces
            ADD CONSTRAINT workspaces_organization_id_fkey
            FOREIGN KEY (organization_id)
            REFERENCES public.organizations(id)
            ON DELETE RESTRICT
            NOT VALID;
    END IF;
END
$$;


CREATE INDEX IF NOT EXISTS idx_workspaces_organization_id
    ON public.workspaces(organization_id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_organizations_payment_subscription
    ON public.organizations(payment_provider, subscription_id)
    WHERE payment_provider IS NOT NULL
      AND subscription_id IS NOT NULL;

COMMIT;
