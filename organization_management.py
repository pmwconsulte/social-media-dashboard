"""Read-only organization and workspace management pages.

This first UI phase deliberately exposes no create/update/delete operations.
All data is scoped to the organization rebuilt into the authenticated session.
"""
from flask import abort, render_template_string, session

from security_rbac import require_permission
from organization_access import user_has_organization_permission


_PAGE = """
<!doctype html>
<html lang="pt">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Gestão da Organização | PMW Dashboard</title>
<style>
:root{color-scheme:dark;--bg:#0b1220;--card:#111c2e;--line:#263449;--text:#e5edf8;--muted:#9aa9bd;--accent:#38bdf8}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 Arial,sans-serif}
main{max-width:1120px;margin:0 auto;padding:28px 18px 48px}
header{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:24px}
h1{font-size:26px;margin:0}h2{font-size:18px;margin:0 0 14px}
p{margin:5px 0;color:var(--muted)}a{color:var(--accent);text-decoration:none}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin-bottom:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;min-width:0}
.value{font-size:19px;font-weight:700;overflow-wrap:anywhere}
.meta{font-size:12px;color:var(--muted);overflow-wrap:anywhere}
table{width:100%;border-collapse:collapse;min-width:620px}
th,td{text-align:left;padding:11px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--muted);font-weight:700}
.table-wrap{overflow-x:auto}
.pill{display:inline-block;padding:3px 9px;border-radius:99px;background:#173047;color:#bae6fd;font-size:12px}
.back{display:inline-block;padding:9px 13px;border:1px solid var(--line);border-radius:9px}
.note{font-size:12px;margin-top:18px}
</style>
</head>
<body><main>
<header>
  <div><h1>Gestão da Organização</h1><p>Consulta de organização, workspaces e membros.</p></div>
  <a class="back" href="/">Voltar ao Dashboard</a>
</header>
<section class="grid">
  <article class="card"><p>Organização</p><div class="value">{{ organization.name }}</div><div class="meta">{{ organization.slug }}</div></article>
  <article class="card"><p>Estado</p><div class="value"><span class="pill">{{ organization.status }}</span></div><div class="meta">Plano: {{ organization.subscription_plan }}</div></article>
  <article class="card"><p>Workspaces</p><div class="value">{{ workspaces|length }}</div><div class="meta">Workspaces associados à organização</div></article>
  <article class="card"><p>Membros</p><div class="value">{{ members|length }}</div><div class="meta">Membros registados na organização</div></article>
</section>
<section class="card" style="margin-bottom:18px">
  <h2>Workspaces</h2>
  <div class="table-wrap"><table>
  <thead><tr><th>Nome</th><th>Identificador</th><th>Plano</th><th>Membros activos</th><th>Criado em</th></tr></thead>
  <tbody>{% for item in workspaces %}
  <tr><td>{{ item.name }}</td><td>{{ item.slug }}</td><td>{{ item.plan }}</td><td>{{ item.active_members }}</td><td>{{ item.created_at or "—" }}</td></tr>
  {% else %}<tr><td colspan="5">Não existem workspaces associados.</td></tr>{% endfor %}</tbody>
  </table></div>
</section>
{% if can_view_members %}
<section class="card">
  <h2>Membros da organização</h2>
  <div class="table-wrap"><table>
  <thead><tr><th>Nome</th><th>Email</th><th>Função</th><th>Estado</th><th>Workspaces activos</th></tr></thead>
  <tbody>{% for item in members %}
  <tr><td>{{ item.name or "—" }}</td><td>{{ item.email }}</td><td>{{ item.role }}{% if item.is_primary_owner %} · Proprietário principal{% endif %}</td><td>{{ "Activo" if item.is_active else "Inactivo" }}</td><td>{{ item.active_workspaces }}</td></tr>
  {% else %}<tr><td colspan="5">Não existem membros associados.</td></tr>{% endfor %}</tbody>
  </table></div>
</section>
{% endif %}
<p class="note">Esta página é apenas de consulta nesta fase. As alterações de membros, funções e workspaces serão disponibilizadas após validação dos controlos de acesso.</p>
</main></body></html>
"""


def register_organization_management_routes(server, connection_factory):
    """Register read-only organization management routes."""

    @server.get("/organization")
    @require_permission("organization.read")
    @require_permission("workspace.list")
    def organization_management():
        organization_id = session.get("organization_id")
        user_id = session.get("user_id")
        if not organization_id or not user_id:
            abort(403)

        conn = connection_factory()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT o.id, o.name, o.slug, o.status,
                              o.subscription_plan, o.subscription_status
                       FROM public.organizations o
                       JOIN public.organization_memberships om
                         ON om.organization_id = o.id
                       WHERE o.id = %s AND om.user_id = %s
                         AND om.is_active IS TRUE AND o.status = 'active'
                       LIMIT 1""",
                    (organization_id, user_id),
                )
                org_row = cur.fetchone()
                if not org_row:
                    abort(404)

                cur.execute(
                    """SELECT w.id, w.name, w.slug, w.subscription_plan,
                              w.created_at,
                              COUNT(wm.id) FILTER (
                                  WHERE wm.is_active IS TRUE
                              ) AS active_members
                       FROM public.workspaces w
                       LEFT JOIN public.workspace_memberships wm
                         ON wm.workspace_id = w.id
                        AND wm.organization_id = w.organization_id
                       WHERE w.organization_id = %s
                       GROUP BY w.id, w.name, w.slug,
                                w.subscription_plan, w.created_at
                       ORDER BY w.created_at, w.name""",
                    (organization_id,),
                )
                workspace_rows = cur.fetchall()

                can_view_members = user_has_organization_permission(
                    conn, user_id, organization_id, "organization.members.read"
                )
                member_rows = []
                if can_view_members:
                    cur.execute(
                        """SELECT u.name, u.email, r.role_key,
                              om.is_primary_owner, om.is_active,
                              COUNT(wm.id) FILTER (
                                  WHERE wm.is_active IS TRUE
                              ) AS active_workspaces
                       FROM public.organization_memberships om
                       JOIN public.users u ON u.id = om.user_id
                       JOIN public.organization_roles r
                         ON r.id = om.role_id
                        AND r.organization_id = om.organization_id
                       LEFT JOIN public.workspace_memberships wm
                         ON wm.organization_id = om.organization_id
                        AND wm.user_id = om.user_id
                       WHERE om.organization_id = %s
                       GROUP BY u.name, u.email, r.role_key,
                                om.is_primary_owner, om.is_active
                       ORDER BY om.is_primary_owner DESC, u.email""",
                        (organization_id,),
                    )
                    member_rows = cur.fetchall()
        finally:
            conn.close()

        organization = {
            "id": org_row[0],
            "name": org_row[1],
            "slug": org_row[2],
            "status": org_row[3],
            "subscription_plan": org_row[4],
            "subscription_status": org_row[5],
        }
        workspaces = [
            {
                "id": row[0],
                "name": row[1],
                "slug": row[2],
                "plan": row[3] or "trial",
                "created_at": row[4],
                "active_members": row[5] or 0,
            }
            for row in workspace_rows
        ]
        members = [
            {
                "name": row[0],
                "email": row[1],
                "role": row[2],
                "is_primary_owner": row[3],
                "is_active": row[4],
                "active_workspaces": row[5] or 0,
            }
            for row in member_rows
        ]
        return render_template_string(
            _PAGE,
            organization=organization,
            workspaces=workspaces,
            members=members,
            can_view_members=can_view_members,
        )
