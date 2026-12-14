"""Contract tests for organization membership and RBAC schema."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "20261126_002_organization_memberships.sql"
ROLLBACK = (
    ROOT / "migrations" / "rollback"
    / "20261126_002_organization_memberships.rollback.sql"
)


class OrganizationMembershipMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = MIGRATION.read_text(encoding="utf-8").lower()
        cls.rollback_sql = ROLLBACK.read_text(encoding="utf-8").lower()

    def test_migration_is_transactional_and_does_not_assign_existing_users(self):
        self.assertIn("begin;", self.sql)
        self.assertIn("commit;", self.sql)
        self.assertNotIn("insert into organization_memberships", self.sql)
        self.assertNotIn("update users", self.sql)
        self.assertNotIn("update workspaces", self.sql)

    def test_roles_and_permissions_are_organization_scoped(self):
        self.assertIn("create table if not exists public.organization_roles", self.sql)
        self.assertIn("unique (organization_id, role_key)", self.sql)
        self.assertIn("create table if not exists public.organization_role_permissions", self.sql)
        self.assertIn("unique (role_id, permission_key)", self.sql)

    def test_organization_membership_is_unique_per_user_and_org(self):
        self.assertIn("create table if not exists public.organization_memberships", self.sql)
        self.assertIn("unique (organization_id, user_id)", self.sql)
        self.assertIn("foreign key (role_id, organization_id)", self.sql)

    def test_workspace_membership_requires_same_organization(self):
        self.assertIn("create table if not exists public.workspace_memberships", self.sql)
        self.assertIn("foreign key (workspace_id, organization_id)", self.sql)
        self.assertIn("references public.workspaces(id, organization_id)", self.sql)
        self.assertIn("foreign key (organization_id, user_id)", self.sql)
        self.assertIn("references public.organization_memberships(organization_id, user_id)", self.sql)

    def test_permission_keys_have_a_database_format_constraint(self):
        self.assertIn(
            "constraint ck_organization_role_permissions_key",
            self.sql,
        )
        self.assertIn(
            "check (permission_key ~ '^[a-z][a-z0-9_.:-]{0,119}
        self.assertIn(
            "check (role_key in ('owner', 'admin', 'editor', 'analyst', 'viewer'))",
            self.sql,
        )
        self.assertIn(
            "constraint ck_organization_roles_not_platform_admin",
            self.sql,
        )
        self.assertIn(
            "check (role_key <> 'platform_admin')",
            self.sql,
        )

    def test_system_organization_roles_are_protected(self):
        self.assertIn(
            "create or replace function public.guard_system_organization_roles()",
            self.sql,
        )
        self.assertIn("if old.is_system or new.is_system then", self.sql)
        self.assertIn("if old.is_system then", self.sql)
        self.assertIn(
            "create trigger trg_guard_system_organization_roles",
            self.sql,
        )
        self.assertIn(
            "before update or delete on public.organization_roles",
            self.sql,
        )
        self.assertIn("using errcode = '42501'", self.sql)

    def test_system_role_permissions_are_protected(self):
        self.assertIn(
            "create or replace function public.guard_system_organization_role_permissions()",
            self.sql,
        )
        self.assertIn("if tg_op = 'insert' then", self.sql)
        self.assertIn("elsif tg_op = 'update' then", self.sql)
        self.assertIn("elsif tg_op = 'delete' then", self.sql)
        self.assertIn(
            "create trigger trg_guard_system_organization_role_permissions",
            self.sql,
        )
        self.assertIn(
            "before insert or update or delete",
            self.sql,
        )
        self.assertIn(
            "on public.organization_role_permissions",
            self.sql,
        )

    def test_system_role_protection_does_not_depend_on_trigger_depth(self):
        self.assertNotIn("pg_trigger_depth()", self.sql)

    def test_legacy_user_roles_are_not_modified(self):
        self.assertNotIn("alter table users", self.sql)
        self.assertNotIn("update users", self.sql)

    def test_rollback_refuses_to_remove_populated_membership_schema(self):
        self.assertIn("if exists (select 1 from public.workspace_memberships)", self.rollback_sql)
        self.assertIn("rollback blocked", self.rollback_sql)
        self.assertIn("drop index if exists public.uq_workspaces_id_organization", self.rollback_sql)

    def test_organization_deletion_is_restricted(self):
        self.assertEqual(
            self.sql.count(
                "references public.organizations(id) on delete restrict"
            ),
            2,
        )

    def test_rollback_removes_guard_functions(self):
        self.assertIn(
            "drop function if exists public.guard_system_organization_role_permissions();",
            self.rollback_sql,
        )
        self.assertIn(
            "drop function if exists public.guard_system_organization_roles();",
            self.rollback_sql,
        )

    def test_rollback_uses_public_schema_for_safety_checks(self):
        self.assertIn("from public.workspace_memberships)", self.rollback_sql)
        self.assertIn("from public.organization_memberships)", self.rollback_sql)
        self.assertIn("from public.organization_role_permissions)", self.rollback_sql)
        self.assertIn("from public.organization_roles)", self.rollback_sql)

if __name__ == "__main__":
    unittest.main()
)",
            self.sql,
        )

    def test_existing_schema_columns_are_validated_after_creation(self):
        self.assertIn("do $schema_validation$", self.sql)
        self.assertIn("information_schema.columns", self.sql)
        self.assertIn("v_actual.udt_name is distinct from v_expected.udt_name", self.sql)
        self.assertIn("v_actual.is_nullable is distinct from v_expected.is_nullable", self.sql)
        self.assertIn(
            "v_actual.character_maximum_length is distinct from v_expected.max_length",
            self.sql,
        )
        self.assertIn("incompatible schema", self.sql)

    def test_existing_workspace_composite_index_is_validated(self):
        self.assertIn("pg_catalog.pg_index", self.sql)
        self.assertIn("i.indisunique", self.sql)
        self.assertIn("i.indisvalid", self.sql)
        self.assertIn("i.indisready", self.sql)
        self.assertIn("incompatible or invalid index", self.sql)

    def test_platform_admin_is_not_a_tenant_workspace_role(self):
        self.assertIn(
            "check (role_key in ('owner', 'admin', 'editor', 'analyst', 'viewer'))",
            self.sql,
        )
        self.assertIn(
            "constraint ck_organization_roles_not_platform_admin",
            self.sql,
        )
        self.assertIn(
            "check (role_key <> 'platform_admin')",
            self.sql,
        )

    def test_system_organization_roles_are_protected(self):
        self.assertIn(
            "create or replace function public.guard_system_organization_roles()",
            self.sql,
        )
        self.assertIn("if old.is_system or new.is_system then", self.sql)
        self.assertIn("if old.is_system then", self.sql)
        self.assertIn(
            "create trigger trg_guard_system_organization_roles",
            self.sql,
        )
        self.assertIn(
            "before update or delete on public.organization_roles",
            self.sql,
        )
        self.assertIn("using errcode = '42501'", self.sql)

    def test_system_role_permissions_are_protected(self):
        self.assertIn(
            "create or replace function public.guard_system_organization_role_permissions()",
            self.sql,
        )
        self.assertIn("if tg_op = 'insert' then", self.sql)
        self.assertIn("elsif tg_op = 'update' then", self.sql)
        self.assertIn("elsif tg_op = 'delete' then", self.sql)
        self.assertIn(
            "create trigger trg_guard_system_organization_role_permissions",
            self.sql,
        )
        self.assertIn(
            "before insert or update or delete",
            self.sql,
        )
        self.assertIn(
            "on public.organization_role_permissions",
            self.sql,
        )

    def test_system_role_protection_does_not_depend_on_trigger_depth(self):
        self.assertNotIn("pg_trigger_depth()", self.sql)

    def test_legacy_user_roles_are_not_modified(self):
        self.assertNotIn("alter table users", self.sql)
        self.assertNotIn("update users", self.sql)

    def test_rollback_refuses_to_remove_populated_membership_schema(self):
        self.assertIn("if exists (select 1 from public.workspace_memberships)", self.rollback_sql)
        self.assertIn("rollback blocked", self.rollback_sql)
        self.assertIn("drop index if exists public.uq_workspaces_id_organization", self.rollback_sql)

    def test_organization_deletion_is_restricted(self):
        self.assertEqual(
            self.sql.count(
                "references public.organizations(id) on delete restrict"
            ),
            2,
        )

    def test_rollback_removes_guard_functions(self):
        self.assertIn(
            "drop function if exists public.guard_system_organization_role_permissions();",
            self.rollback_sql,
        )
        self.assertIn(
            "drop function if exists public.guard_system_organization_roles();",
            self.rollback_sql,
        )

    def test_rollback_uses_public_schema_for_safety_checks(self):
        self.assertIn("from public.workspace_memberships)", self.rollback_sql)
        self.assertIn("from public.organization_memberships)", self.rollback_sql)
        self.assertIn("from public.organization_role_permissions)", self.rollback_sql)
        self.assertIn("from public.organization_roles)", self.rollback_sql)

if __name__ == "__main__":
    unittest.main()
