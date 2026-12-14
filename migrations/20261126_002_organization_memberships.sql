
-- PMW organization memberships and organization-scoped RBAC
-- Version: 20261126_002
-- Structural only: no users/workspaces are assigned and no existing roles are changed.
-- Requires migration 20261126_001.
-- Apply manually; never run automatically at app startup.

BEGIN;

-- Composite key: workspace ID + organization ID.
CREATE UNIQUE INDEX IF NOT EXISTS uq_workspaces_id_organization
    ON public.workspaces(id, organization_id);

-- Organization-scoped roles.
CREATE TABLE IF NOT EXISTS public.organization_roles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL
    REFERENCES public.organizations(id) ON DELETE RESTRICT,
    role_key VARCHAR(80) NOT NULL,
    display_name VARCHAR(120) NOT NULL,
    is_system BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_organization_roles_org_key
        UNIQUE (organization_id, role_key),
    CONSTRAINT uq_organization_roles_id_org
        UNIQUE (id, organization_id),
    CONSTRAINT ck_organization_roles_key
        CHECK (role_key ~ '^[a-z][a-z0-9_:-]{1,79}$'),
    CONSTRAINT ck_organization_roles_not_platform_admin
        CHECK (role_key <> 'platform_admin'),
    CONSTRAINT ck_organization_roles_system_classification
        CHECK (
            (
                role_key IN (
                    'owner',
                    'admin',
                    'billing_manager',
                    'manager',
                    'member'
                )
                AND is_system = TRUE
            )
            OR
            (
                role_key NOT IN (
                    'owner',
                    'admin',
                    'billing_manager',
                    'manager',
                    'member'
                )
                AND is_system = FALSE
            )
        )
);

-- Permissions associated with organization roles.
CREATE TABLE IF NOT EXISTS public.organization_role_permissions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    role_id UUID NOT NULL
        REFERENCES public.organization_roles(id) ON DELETE CASCADE,
    permission_key VARCHAR(120) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_organization_role_permission
        UNIQUE (role_id, permission_key),
    CONSTRAINT ck_organization_role_permissions_key
        CHECK (permission_key ~ '^[a-z][a-z0-9_.:-]{0,119}: user + organization + organization role.
CREATE TABLE IF NOT EXISTS public.organization_memberships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL
    REFERENCES public.organizations(id) ON DELETE RESTRICT,
    user_id UUID NOT NULL
        REFERENCES public.users(id) ON DELETE CASCADE,
    role_id UUID NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_organization_membership_org_user
        UNIQUE (organization_id, user_id),
    CONSTRAINT fk_organization_membership_role_scope
        FOREIGN KEY (role_id, organization_id)
        REFERENCES public.organization_roles(id, organization_id)
        ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_organization_memberships_user_active
    ON public.organization_memberships(user_id, is_active);

CREATE INDEX IF NOT EXISTS idx_organization_memberships_org_active
    ON public.organization_memberships(organization_id, is_active);

-- Workspace membership: preserves the existing workspace-level RBAC roles.
CREATE TABLE IF NOT EXISTS public.workspace_memberships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    role_key VARCHAR(40) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_workspace_membership_user
        UNIQUE (workspace_id, user_id),
    CONSTRAINT ck_workspace_membership_role
        CHECK (role_key IN ('owner', 'admin', 'editor', 'analyst', 'viewer')),
    CONSTRAINT fk_workspace_membership_workspace_org
        FOREIGN KEY (workspace_id, organization_id)
        REFERENCES public.workspaces(id, organization_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_workspace_membership_org_user
        FOREIGN KEY (organization_id, user_id)
        REFERENCES public.organization_memberships(organization_id, user_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_workspace_memberships_user_active
    ON public.workspace_memberships(user_id, is_active);

CREATE INDEX IF NOT EXISTS idx_workspace_memberships_workspace_active
    ON public.workspace_memberships(workspace_id, is_active);

-- Fail closed when an object with an expected name already exists but has
-- an incompatible definition. IF NOT EXISTS alone does not validate drift.
DO $schema_validation$
DECLARE
    v_expected RECORD;
    v_actual RECORD;
    v_index_ok BOOLEAN;
    v_permission_check TEXT;
BEGIN
    FOR v_expected IN
        SELECT *
        FROM (VALUES
            ('organization_roles', 'id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_roles', 'organization_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_roles', 'role_key', 'varchar', 'NO', 80),
            ('organization_roles', 'display_name', 'varchar', 'NO', 120),
            ('organization_roles', 'is_system', 'bool', 'NO', NULL::INTEGER),
            ('organization_roles', 'created_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('organization_role_permissions', 'id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_role_permissions', 'role_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_role_permissions', 'permission_key', 'varchar', 'NO', 120),
            ('organization_role_permissions', 'created_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('organization_memberships', 'id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_memberships', 'organization_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_memberships', 'user_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_memberships', 'role_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_memberships', 'is_active', 'bool', 'NO', NULL::INTEGER),
            ('organization_memberships', 'created_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('organization_memberships', 'updated_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'id', 'uuid', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'organization_id', 'uuid', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'workspace_id', 'uuid', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'user_id', 'uuid', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'role_key', 'varchar', 'NO', 40),
            ('workspace_memberships', 'is_active', 'bool', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'created_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'updated_at', 'timestamptz', 'NO', NULL::INTEGER)
        ) AS expected(table_name, column_name, udt_name, is_nullable, max_length)
    LOOP
        SELECT c.udt_name, c.is_nullable, c.character_maximum_length
          INTO v_actual
          FROM information_schema.columns AS c
         WHERE c.table_schema = 'public'
           AND c.table_name = v_expected.table_name
           AND c.column_name = v_expected.column_name;

        IF NOT FOUND
           OR v_actual.udt_name IS DISTINCT FROM v_expected.udt_name
           OR v_actual.is_nullable IS DISTINCT FROM v_expected.is_nullable
           OR v_actual.character_maximum_length IS DISTINCT FROM v_expected.max_length THEN
            RAISE EXCEPTION
                'Incompatible schema: public.%.% does not match migration 002 contract',
                v_expected.table_name, v_expected.column_name;
        END IF;
    END LOOP;

    SELECT
        i.indisunique
        AND i.indisvalid
        AND i.indisready
        AND i.indnkeyatts = 2
        AND i.indnatts = 2
        AND pg_catalog.pg_get_expr(i.indpred, i.indrelid) IS NULL
        AND am.amname = 'btree'
        AND a1.attname = 'id'
        AND a2.attname = 'organization_id'
      INTO v_index_ok
      FROM pg_catalog.pg_class AS idx
      JOIN pg_catalog.pg_index AS i ON i.indexrelid = idx.oid
      JOIN pg_catalog.pg_class AS tbl ON tbl.oid = i.indrelid
      JOIN pg_catalog.pg_am AS am ON am.oid = idx.relam
      JOIN pg_catalog.pg_attribute AS a1
        ON a1.attrelid = tbl.oid AND a1.attnum = i.indkey[0]
      JOIN pg_catalog.pg_attribute AS a2
        ON a2.attrelid = tbl.oid AND a2.attnum = i.indkey[1]
     WHERE idx.relnamespace = 'public'::regnamespace
       AND idx.relname = 'uq_workspaces_id_organization'
       AND tbl.oid = 'public.workspaces'::regclass;

    IF v_index_ok IS DISTINCT FROM TRUE THEN
        RAISE EXCEPTION
            'Incompatible or invalid index: public.uq_workspaces_id_organization';
    END IF;

    SELECT pg_catalog.pg_get_constraintdef(c.oid)
      INTO v_permission_check
      FROM pg_catalog.pg_constraint AS c
     WHERE c.conrelid = 'public.organization_role_permissions'::regclass
       AND c.conname = 'ck_organization_role_permissions_key'
       AND c.contype = 'c';

    IF v_permission_check IS NULL
       OR position('permission_key' IN v_permission_check) = 0
       OR position('~' IN v_permission_check) = 0 THEN
        RAISE EXCEPTION
            'Missing or incompatible permission-key constraint on organization_role_permissions';
    END IF;
END;
$schema_validation$;


-- Protect system organization roles from direct modification or deletion.
-- Organization deletion is restricted; use the approved logical closure process.
CREATE OR REPLACE FUNCTION public.guard_system_organization_roles()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $function$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.is_system OR NEW.is_system THEN
            RAISE EXCEPTION
                'System organization roles cannot be modified.'
                USING ERRCODE = '42501';
        END IF;

        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF OLD.is_system THEN
            RAISE EXCEPTION
                'System organization roles cannot be deleted.'
                USING ERRCODE = '42501';
        END IF;

        RETURN OLD;
    END IF;

    RETURN NULL;
END;
$function$;

DO $trigger$
DECLARE
    v_valid_trigger BOOLEAN;
    v_existing_trigger BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_guard_system_organization_roles'
          AND tgrelid = 'public.organization_roles'::regclass
          AND NOT tgisinternal
          AND tgfoid = 'public.guard_system_organization_roles()'::regprocedure
          AND tgtype = 27
          AND tgenabled = 'O'
    )
    INTO v_valid_trigger;

    IF v_valid_trigger THEN
        NULL;
    ELSE
        SELECT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_trigger
            WHERE tgname = 'trg_guard_system_organization_roles'
              AND tgrelid = 'public.organization_roles'::regclass
              AND NOT tgisinternal
        )
        INTO v_existing_trigger;

        IF v_existing_trigger THEN
            RAISE EXCEPTION
                'Incompatible existing trigger: trg_guard_system_organization_roles. Manual review required.';
        END IF;

        CREATE TRIGGER trg_guard_system_organization_roles
        BEFORE UPDATE OR DELETE ON public.organization_roles
        FOR EACH ROW
        EXECUTE FUNCTION public.guard_system_organization_roles();
    END IF;
END;
$trigger$;


-- Protect permissions assigned to system organization roles.
CREATE OR REPLACE FUNCTION public.guard_system_organization_role_permissions()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $function$
DECLARE
    v_is_system BOOLEAN;
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT is_system
          INTO v_is_system
          FROM public.organization_roles
         WHERE id = NEW.role_id;

        IF COALESCE(v_is_system, FALSE) THEN
            RAISE EXCEPTION
                'Permissions of system organization roles cannot be modified.'
                USING ERRCODE = '42501';
        END IF;

        RETURN NEW;

    ELSIF TG_OP = 'UPDATE' THEN
        SELECT
            EXISTS (
                SELECT 1
                  FROM public.organization_roles
                 WHERE id = OLD.role_id
                   AND is_system = TRUE
            )
            OR
            EXISTS (
                SELECT 1
                  FROM public.organization_roles
                 WHERE id = NEW.role_id
                   AND is_system = TRUE
            )
          INTO v_is_system;

        IF v_is_system THEN
            RAISE EXCEPTION
                'Permissions of system organization roles cannot be modified.'
                USING ERRCODE = '42501';
        END IF;

        RETURN NEW;

    ELSIF TG_OP = 'DELETE' THEN
        SELECT is_system
          INTO v_is_system
          FROM public.organization_roles
         WHERE id = OLD.role_id;

        IF COALESCE(v_is_system, FALSE) THEN
            RAISE EXCEPTION
                'Permissions of system organization roles cannot be deleted.'
                USING ERRCODE = '42501';
        END IF;

        RETURN OLD;
    END IF;

    RETURN NULL;
END;
$function$;

DO $trigger$
DECLARE
    v_valid_trigger BOOLEAN;
    v_existing_trigger BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_guard_system_organization_role_permissions'
          AND tgrelid = 'public.organization_role_permissions'::regclass
          AND NOT tgisinternal
          AND tgfoid = 'public.guard_system_organization_role_permissions()'::regprocedure
          AND tgtype = 31
          AND tgenabled = 'O'
    )
    INTO v_valid_trigger;

    IF v_valid_trigger THEN
        NULL;
    ELSE
        SELECT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_trigger
            WHERE tgname = 'trg_guard_system_organization_role_permissions'
              AND tgrelid = 'public.organization_role_permissions'::regclass
              AND NOT tgisinternal
        )
        INTO v_existing_trigger;

        IF v_existing_trigger THEN
            RAISE EXCEPTION
                'Incompatible existing trigger: trg_guard_system_organization_role_permissions. Manual review required.';
        END IF;

        CREATE TRIGGER trg_guard_system_organization_role_permissions
        BEFORE INSERT OR UPDATE OR DELETE
        ON public.organization_role_permissions
        FOR EACH ROW
        EXECUTE FUNCTION public.guard_system_organization_role_permissions();
    END IF;
END;
$trigger$;

COMMIT;
),
);

-- Organization membership: user + organization + organization role.
CREATE TABLE IF NOT EXISTS public.organization_memberships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL
    REFERENCES public.organizations(id) ON DELETE RESTRICT,
    user_id UUID NOT NULL
        REFERENCES public.users(id) ON DELETE CASCADE,
    role_id UUID NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_organization_membership_org_user
        UNIQUE (organization_id, user_id),
    CONSTRAINT fk_organization_membership_role_scope
        FOREIGN KEY (role_id, organization_id)
        REFERENCES public.organization_roles(id, organization_id)
        ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_organization_memberships_user_active
    ON public.organization_memberships(user_id, is_active);

CREATE INDEX IF NOT EXISTS idx_organization_memberships_org_active
    ON public.organization_memberships(organization_id, is_active);

-- Workspace membership: preserves the existing workspace-level RBAC roles.
CREATE TABLE IF NOT EXISTS public.workspace_memberships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL,
    workspace_id UUID NOT NULL,
    user_id UUID NOT NULL,
    role_key VARCHAR(40) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_workspace_membership_user
        UNIQUE (workspace_id, user_id),
    CONSTRAINT ck_workspace_membership_role
        CHECK (role_key IN ('owner', 'admin', 'editor', 'analyst', 'viewer')),
    CONSTRAINT fk_workspace_membership_workspace_org
        FOREIGN KEY (workspace_id, organization_id)
        REFERENCES public.workspaces(id, organization_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_workspace_membership_org_user
        FOREIGN KEY (organization_id, user_id)
        REFERENCES public.organization_memberships(organization_id, user_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_workspace_memberships_user_active
    ON public.workspace_memberships(user_id, is_active);

CREATE INDEX IF NOT EXISTS idx_workspace_memberships_workspace_active
    ON public.workspace_memberships(workspace_id, is_active);

-- Fail closed when an object with an expected name already exists but has
-- an incompatible definition. IF NOT EXISTS alone does not validate drift.
DO $schema_validation$
DECLARE
    v_expected RECORD;
    v_actual RECORD;
    v_index_ok BOOLEAN;
    v_permission_check TEXT;
BEGIN
    FOR v_expected IN
        SELECT *
        FROM (VALUES
            ('organization_roles', 'id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_roles', 'organization_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_roles', 'role_key', 'varchar', 'NO', 80),
            ('organization_roles', 'display_name', 'varchar', 'NO', 120),
            ('organization_roles', 'is_system', 'bool', 'NO', NULL::INTEGER),
            ('organization_roles', 'created_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('organization_role_permissions', 'id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_role_permissions', 'role_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_role_permissions', 'permission_key', 'varchar', 'NO', 120),
            ('organization_role_permissions', 'created_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('organization_memberships', 'id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_memberships', 'organization_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_memberships', 'user_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_memberships', 'role_id', 'uuid', 'NO', NULL::INTEGER),
            ('organization_memberships', 'is_active', 'bool', 'NO', NULL::INTEGER),
            ('organization_memberships', 'created_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('organization_memberships', 'updated_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'id', 'uuid', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'organization_id', 'uuid', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'workspace_id', 'uuid', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'user_id', 'uuid', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'role_key', 'varchar', 'NO', 40),
            ('workspace_memberships', 'is_active', 'bool', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'created_at', 'timestamptz', 'NO', NULL::INTEGER),
            ('workspace_memberships', 'updated_at', 'timestamptz', 'NO', NULL::INTEGER)
        ) AS expected(table_name, column_name, udt_name, is_nullable, max_length)
    LOOP
        SELECT c.udt_name, c.is_nullable, c.character_maximum_length
          INTO v_actual
          FROM information_schema.columns AS c
         WHERE c.table_schema = 'public'
           AND c.table_name = v_expected.table_name
           AND c.column_name = v_expected.column_name;

        IF NOT FOUND
           OR v_actual.udt_name IS DISTINCT FROM v_expected.udt_name
           OR v_actual.is_nullable IS DISTINCT FROM v_expected.is_nullable
           OR v_actual.character_maximum_length IS DISTINCT FROM v_expected.max_length THEN
            RAISE EXCEPTION
                'Incompatible schema: public.%.% does not match migration 002 contract',
                v_expected.table_name, v_expected.column_name;
        END IF;
    END LOOP;

    SELECT
        i.indisunique
        AND i.indisvalid
        AND i.indisready
        AND i.indnkeyatts = 2
        AND i.indnatts = 2
        AND pg_catalog.pg_get_expr(i.indpred, i.indrelid) IS NULL
        AND am.amname = 'btree'
        AND a1.attname = 'id'
        AND a2.attname = 'organization_id'
      INTO v_index_ok
      FROM pg_catalog.pg_class AS idx
      JOIN pg_catalog.pg_index AS i ON i.indexrelid = idx.oid
      JOIN pg_catalog.pg_class AS tbl ON tbl.oid = i.indrelid
      JOIN pg_catalog.pg_am AS am ON am.oid = idx.relam
      JOIN pg_catalog.pg_attribute AS a1
        ON a1.attrelid = tbl.oid AND a1.attnum = i.indkey[0]
      JOIN pg_catalog.pg_attribute AS a2
        ON a2.attrelid = tbl.oid AND a2.attnum = i.indkey[1]
     WHERE idx.relnamespace = 'public'::regnamespace
       AND idx.relname = 'uq_workspaces_id_organization'
       AND tbl.oid = 'public.workspaces'::regclass;

    IF v_index_ok IS DISTINCT FROM TRUE THEN
        RAISE EXCEPTION
            'Incompatible or invalid index: public.uq_workspaces_id_organization';
    END IF;

    SELECT pg_catalog.pg_get_constraintdef(c.oid)
      INTO v_permission_check
      FROM pg_catalog.pg_constraint AS c
     WHERE c.conrelid = 'public.organization_role_permissions'::regclass
       AND c.conname = 'ck_organization_role_permissions_key'
       AND c.contype = 'c';

    IF v_permission_check IS NULL
       OR position('permission_key' IN v_permission_check) = 0
       OR position('~' IN v_permission_check) = 0 THEN
        RAISE EXCEPTION
            'Missing or incompatible permission-key constraint on organization_role_permissions';
    END IF;
END;
$schema_validation$;


-- Protect system organization roles from direct modification or deletion.
-- Organization deletion is restricted; use the approved logical closure process.
CREATE OR REPLACE FUNCTION public.guard_system_organization_roles()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $function$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.is_system OR NEW.is_system THEN
            RAISE EXCEPTION
                'System organization roles cannot be modified.'
                USING ERRCODE = '42501';
        END IF;

        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF OLD.is_system THEN
            RAISE EXCEPTION
                'System organization roles cannot be deleted.'
                USING ERRCODE = '42501';
        END IF;

        RETURN OLD;
    END IF;

    RETURN NULL;
END;
$function$;

DO $trigger$
DECLARE
    v_valid_trigger BOOLEAN;
    v_existing_trigger BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_guard_system_organization_roles'
          AND tgrelid = 'public.organization_roles'::regclass
          AND NOT tgisinternal
          AND tgfoid = 'public.guard_system_organization_roles()'::regprocedure
          AND tgtype = 27
          AND tgenabled = 'O'
    )
    INTO v_valid_trigger;

    IF v_valid_trigger THEN
        NULL;
    ELSE
        SELECT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_trigger
            WHERE tgname = 'trg_guard_system_organization_roles'
              AND tgrelid = 'public.organization_roles'::regclass
              AND NOT tgisinternal
        )
        INTO v_existing_trigger;

        IF v_existing_trigger THEN
            RAISE EXCEPTION
                'Incompatible existing trigger: trg_guard_system_organization_roles. Manual review required.';
        END IF;

        CREATE TRIGGER trg_guard_system_organization_roles
        BEFORE UPDATE OR DELETE ON public.organization_roles
        FOR EACH ROW
        EXECUTE FUNCTION public.guard_system_organization_roles();
    END IF;
END;
$trigger$;


-- Protect permissions assigned to system organization roles.
CREATE OR REPLACE FUNCTION public.guard_system_organization_role_permissions()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $function$
DECLARE
    v_is_system BOOLEAN;
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT is_system
          INTO v_is_system
          FROM public.organization_roles
         WHERE id = NEW.role_id;

        IF COALESCE(v_is_system, FALSE) THEN
            RAISE EXCEPTION
                'Permissions of system organization roles cannot be modified.'
                USING ERRCODE = '42501';
        END IF;

        RETURN NEW;

    ELSIF TG_OP = 'UPDATE' THEN
        SELECT
            EXISTS (
                SELECT 1
                  FROM public.organization_roles
                 WHERE id = OLD.role_id
                   AND is_system = TRUE
            )
            OR
            EXISTS (
                SELECT 1
                  FROM public.organization_roles
                 WHERE id = NEW.role_id
                   AND is_system = TRUE
            )
          INTO v_is_system;

        IF v_is_system THEN
            RAISE EXCEPTION
                'Permissions of system organization roles cannot be modified.'
                USING ERRCODE = '42501';
        END IF;

        RETURN NEW;

    ELSIF TG_OP = 'DELETE' THEN
        SELECT is_system
          INTO v_is_system
          FROM public.organization_roles
         WHERE id = OLD.role_id;

        IF COALESCE(v_is_system, FALSE) THEN
            RAISE EXCEPTION
                'Permissions of system organization roles cannot be deleted.'
                USING ERRCODE = '42501';
        END IF;

        RETURN OLD;
    END IF;

    RETURN NULL;
END;
$function$;

DO $trigger$
DECLARE
    v_valid_trigger BOOLEAN;
    v_existing_trigger BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_guard_system_organization_role_permissions'
          AND tgrelid = 'public.organization_role_permissions'::regclass
          AND NOT tgisinternal
          AND tgfoid = 'public.guard_system_organization_role_permissions()'::regprocedure
          AND tgtype = 31
          AND tgenabled = 'O'
    )
    INTO v_valid_trigger;

    IF v_valid_trigger THEN
        NULL;
    ELSE
        SELECT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_trigger
            WHERE tgname = 'trg_guard_system_organization_role_permissions'
              AND tgrelid = 'public.organization_role_permissions'::regclass
              AND NOT tgisinternal
        )
        INTO v_existing_trigger;

        IF v_existing_trigger THEN
            RAISE EXCEPTION
                'Incompatible existing trigger: trg_guard_system_organization_role_permissions. Manual review required.';
        END IF;

        CREATE TRIGGER trg_guard_system_organization_role_permissions
        BEFORE INSERT OR UPDATE OR DELETE
        ON public.organization_role_permissions
        FOR EACH ROW
        EXECUTE FUNCTION public.guard_system_organization_role_permissions();
    END IF;
END;
$trigger$;

COMMIT;
