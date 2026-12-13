-- Rollback organization lifecycle migration.
-- Refuse rollback if lifecycle information would be lost.

BEGIN;

DO $$
DECLARE
    status_column_exists BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'organizations'
          AND column_name = 'status'
    )
    INTO status_column_exists;

    IF status_column_exists THEN
        IF EXISTS (
            SELECT 1
            FROM public.organizations
            WHERE status IS DISTINCT FROM 'active'
        ) THEN
            RAISE EXCEPTION
                'Rollback blocked: organizations have non-active lifecycle states.';
        END IF;
    END IF;
END
$$;

ALTER TABLE public.organizations
    DROP CONSTRAINT IF EXISTS organizations_status_check;

ALTER TABLE public.organizations
    DROP COLUMN IF EXISTS status;

COMMIT;
