# Runbook — PMW Consultoria organization migration preparation

Status: PREPARATION ONLY. Production was inspected using read-only queries; no production schema or data has been changed.
Target branch: `chore/complete-organization-migration-preflight`.

## Objective

Group the three existing workspaces under one organization named **PMW Consultoria**, while retaining each workspace as a separate data and access boundary. Preserve all existing users, workspace UUIDs, social accounts, tokens, messages, metrics, reports, snapshots, OAuth state, WhatsApp mappings/events, PayPal history, and subscription reference.

## Explicit safety boundaries

- Do not apply organization migrations or data backfill against production during this preparation.
- Do not modify Render environment variables, production tokens, Meta permissions, PayPal subscriptions, or user credentials.
- Do not delete, merge, rename, or recreate existing workspaces or users.
- Do not move social accounts or historical records between workspaces.
- Do not clear workspace-level billing fields during the compatibility period.
- Do not grant users membership in workspaces they did not previously belong to.
- Do not automatically change legacy `users.role` values.
- Do not display or log access tokens, message bodies, phone numbers, OAuth page tokens, PayPal subscription references, or webhook payloads in audit output.

## Migration order

1. Review and apply migrations 001–004 only in a disposable/development PostgreSQL database.
2. Run `migrations/preflight/20261126_organization_migration_preflight.sql` in that development database and save the complete result sets.
3. Reconcile every preflight result against the expected identities and production baseline below.
4. Prepare a separate, explicit, transactional data migration only after a clean preflight.
5. Test the data migration and its rollback in a disposable database restored from a verified backup.
6. Do not improvise UPDATE statements interactively and do not run this preparation workflow against production.

## Expected organization

- Name: `PMW Consultoria`
- Slug: `pmw-consultoria`
- One organization subscription, copied from the existing paid Starter workspace as a compatibility-preserving migration.
- The workspace-level billing fields remain unchanged until organization billing is implemented, tested, and deliberately switched over. The subscription is not recreated, cancelled, or modified at the payment provider.

## Existing workspaces — preserve exact identities

| Workspace | UUID | Existing slug |
|---|---|---|
| PMW Consultoria Workspace | `be43b2c9-4bbc-40a8-8f46-c67b53e2ace7` | `pmw-consultoria-98fdcf3f` |
| PMW Consult Workspace | `746181b5-a798-4f0e-805e-b379d713ca9c` | `pmw-consult-02778e56` |
| PMW Default Workspace | `9e28c16c-63af-458b-b403-4f09d34df8d9` | `pmw-default` |

All three should receive the same `organization_id`, but must remain separate workspaces with their original IDs and slugs.

## Organization owners and workspace access

| User | UUID | Intended organization role | Primary |
|---|---|---|---|
| PMW Consultoria & Tecnologia | `96a8116f-2ebc-4aa9-b253-cc5a1fb49428` | `owner` | Yes |
| PMW Consultoria | `531620c9-05ea-4546-83bd-f174420ea871` | `owner` | No |

Both existing Owners retain the Owner-level organization access. The primary-owner flag distinguishes the designated primary Owner; it does not demote the second Owner.

For workspace membership, only create membership rows that reproduce each user's verified existing workspace access. The production read-only audit confirmed both users currently belong to PMW Consultoria Workspace. Do not grant either user membership in the other two workspaces unless a fresh, approved access review establishes that they already had such access.

Legacy `users.role` values remain unchanged. Workspace roles remain separate from organization roles.

## Production read-only baseline — 2026-12-14

The following counts were observed in read-only queries. They are a preservation baseline, not a migration instruction. The migration must preserve original workspace ownership and associations; never move records merely to make counts match.

| Record category | `pmw-consult-02778e56` | `pmw-consultoria-98fdcf3f` | `pmw-default` |
|---|---:|---:|---:|
| Users | 0 | 2 | 0 |
| Social accounts | 1 | 5 | 0 |
| Daily metrics | 8 | 140 | 0 |
| AI reports | 0 | 0 | 0 |
| WhatsApp messages | 0 | 24 | 0 |
| Facebook Messenger messages | 0 | 0 | 0 |
| Facebook period snapshots | 0 | 12 | 0 |
| Instagram period snapshots | 0 | 216 | 0 |
| Instagram Reels snapshots | 0 | 188 | 0 |
| Instagram 28-day insights | 2 | 61 | 0 |
| Facebook/Instagram links | 0 | 1 | 0 |
| WhatsApp status events | 0 | 4 | 0 |
| WhatsApp phone mappings | 0 | 1 | 0 |
| Pending Facebook OAuth pages | 0 | 2 | 0 |

Additional global baseline: 12 PayPal webhook event records. These records have no workspace ownership established by this audit and must remain untouched.

Important observations:
- `pmw-consult-02778e56` has one social account and historical metric/insight records despite having no users. Preserve that account and all records linked to it in this workspace.
- Both active legacy Owner users belong to `pmw-consultoria-98fdcf3f`; the other two workspaces currently have no users.
- The paid Starter PayPal subscription is attached to `pmw-consultoria-98fdcf3f`. Its reference must never be printed in audit output or committed to source control.
- Metrics and snapshots are attributed through `social_accounts` using `social_account_id`; do not assume those tables have `workspace_id`.
- Pending Facebook OAuth pages are associated by `workspace_slug`; preserve their existing association.
- These counts should be re-collected in the restored development clone immediately before and after a test migration. Investigate any difference before proceeding.

## Subscription preservation

The current paid Starter subscription is attached to PMW Consultoria Workspace, with PayPal as provider. The data migration must:

1. Read the existing billing fields from that exact workspace row.
2. Assert exactly one matching active Starter PayPal subscription is present.
3. Copy its status, plan, provider, subscription reference, and trial dates to the organization.
4. Leave the original workspace billing fields untouched as a compatibility mirror.
5. Never call PayPal APIs or create, cancel, activate, or update a subscription.

The actual subscription reference must not be printed in preflight output, logs, screenshots, or committed to source control.

## Required preflight acceptance checks

- All three expected workspace UUIDs exist and their slugs match.
- Both expected user UUIDs exist, remain active, and still have legacy role `owner`.
- The two users' current workspace associations match the approved access baseline.
- The full record inventory matches the approved baseline, including all snapshot types, insights, OAuth state, WhatsApp events/mappings, and global PayPal webhook event count.
- The existing Starter PayPal subscription is attached to exactly one workspace.
- No unexpected organization with slug `pmw-consultoria` exists.
- No workspace is already assigned to a different organization.
- Migrations 001–004 are present and schema constraints are valid in the development database.
- No secrets or message contents are selected or printed.

Any failed or ambiguous check blocks the data migration. Resolve the discrepancy and rerun preflight; do not force the migration.

## Rollback strategy

- Before data seeding: migrations 004, 003, 002, then 001 can be rolled back in reverse order, subject to their guards.
- After organization/workspace/user membership data exists: use a separately reviewed data rollback plan. Do not use structural rollback scripts to delete populated organization records.
- Do not drop workspaces, users, social accounts, messages, metrics, reports, snapshots, OAuth state, WhatsApp events/mappings, or payment history.

## Current state

This remains preparation only. Production was queried read-only to establish the baseline above; no production migration, schema change, data write, or deployment has been performed. The organization has not been created, no workspace has been assigned, and no organization or workspace membership has been inserted.
