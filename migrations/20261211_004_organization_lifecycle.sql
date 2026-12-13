-- Organization lifecycle state.
-- Operational status is independent from subscription_status.
-- This migration does not change billing, workspaces, users or memberships.

BEGIN;

ALTER TABLE public.organizations
    ADD COLUMN IF NOT EXISTS status VARCHAR(20)
    NOT NULL DEFAULT 'active';

DO $$
DECLARE
    status_type TEXT;
    status_not_null BOOLEAN;
    status_default TEXT;
    constraint_exists BOOLEAN;
BEGIN
    SELECT
        format_type(a.atttypid, a.atttypmod),
        a.attnotnull,
        pg_get_expr(d.adbin, d.adrelid)
    INTO
        status_type,
        status_not_null,
        status_default
    FROM pg_attribute a
    LEFT JOIN pg_attrdef d
        ON d.adrelid = a.attrelid
       AND d.adnum = a.attnum
    WHERE a.attrelid = 'public.organizations'::regclass
      AND a.attname = 'status'
      AND NOT a.attisdropped;

    IF status_type IS DISTINCT FROM 'character varying(20)' THEN
        RAISE EXCEPTION
            'Incompatible organizations.status type: %', status_type;
    END IF;

    IF status_not_null IS DISTINCT FROM TRUE THEN
        RAISE EXCEPTION
            'organizations.status must be NOT NULL.';
    END IF;

    IF status_default IS NULL THEN
        ALTER TABLE public.organizations
            ALTER COLUMN status SET DEFAULT 'active';
    ELSIF regexp_replace(
        lower(status_default),
        '::character varying(\([0-9]+\))?|::text|[[:space:]()]',
        '',
        'g'
    ) <> '''active''' THEN
        RAISE EXCEPTION
            'Incompatible default for organizations.status: %',
            status_default;
    END IF;

    SELECT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'organizations_status_check'
          AND conrelid = 'public.organizations'::regclass
    )
    INTO constraint_exists;

    IF constraint_exists THEN
        RAISE EXCEPTION
            'organizations_status_check already exists. Manual definition review required.';
    END IF;
END
$$;

ALTER TABLE public.organizations
    ADD CONSTRAINT organizations_status_check
    CHECK (
        status IN ('active', 'suspended', 'closing', 'closed')
    )
    NOT VALID;

ALTER TABLE public.organizations
    VALIDATE CONSTRAINT organizations_status_check;

COMMIT;
