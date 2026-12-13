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
    constraint_definition TEXT;
    normalized_constraint_definition TEXT;
    constraint_validated BOOLEAN;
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
    SELECT
        pg_get_constraintdef(oid),
        convalidated
    INTO
        constraint_definition,
        constraint_validated
    FROM pg_constraint
    WHERE conname = 'organizations_status_check'
      AND conrelid = 'public.organizations'::regclass;
    constraint_exists := constraint_definition IS NOT NULL;
    IF constraint_exists THEN
        normalized_constraint_definition := regexp_replace(
            lower(constraint_definition),
            '::character varying(\([0-9]+\))?|::text(\[\])?|[[:space:]()\[\]]|any|array|check',
            '',
            'g'
        );
        IF normalized_constraint_definition
            <> 'status=''active'',''suspended'',''closing'',''closed''' THEN
            RAISE EXCEPTION
                'Incompatible organizations_status_check definition: %',
                constraint_definition;
        END IF;
        IF constraint_validated IS DISTINCT FROM TRUE THEN
            ALTER TABLE public.organizations
                VALIDATE CONSTRAINT organizations_status_check;
        END IF;
    ELSE
        ALTER TABLE public.organizations
            ADD CONSTRAINT organizations_status_check
            CHECK (
                status IN ('active', 'suspended', 'closing', 'closed')
            )
            NOT VALID;
        ALTER TABLE public.organizations
            VALIDATE CONSTRAINT organizations_status_check;
    END IF;
END
$$;
COMMIT;
