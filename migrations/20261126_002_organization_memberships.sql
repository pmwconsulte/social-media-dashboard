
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
        UNIQUE (role_id, permission_key)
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
