"""Central entry point for existing PMW messaging inboxes.

This page deliberately does not merge message stores or integration credentials.
Each channel continues to use its existing workspace-scoped route and permission checks.
"""
from functools import wraps
from html import escape

from flask import Response, abort, redirect, session, url_for
from werkzeug.exceptions import HTTPException
from security_rbac import has_permission, refresh_session_identity


def _require_any_permission(*permissions):
    """Allow entry when the authenticated user has at least one section permission."""
    def decorate(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("authenticated"):
                return redirect(url_for("login"))

            try:
                if not refresh_session_identity(session):
                    abort(401)
            except HTTPException:
                raise
            except Exception:
                session.clear()
                abort(503)

            role = session.get("role")
            if not any(has_permission(role, permission) for permission in permissions):
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorate


def _channel_icon(title):
    icons = {
        "WhatsApp": """<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.5 11.8a8.5 8.5 0 0 1-12.6 7.4L3 20.5l1.4-4.7a8.5 8.5 0 1 1 16.1-4Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M8.2 7.8c-.3-.4-.6-.4-.9-.4-.3 0-.6 0-.8.3-.3.3-1 1-1 2.4s1 2.8 1.2 3c.2.2 2 3.2 4.9 4.3 2.4 1 2.9.8 3.4.7.5-.1 1.7-.7 1.9-1.4.2-.7.2-1.3.1-1.4-.1-.2-.3-.3-.6-.4l-2-.9c-.3-.1-.5-.2-.7.2l-.9 1.1c-.2.2-.3.3-.6.1-.3-.2-1.3-.5-2.5-1.6-.9-.8-1.5-1.8-1.7-2.1-.2-.3 0-.5.2-.7l.5-.5c.2-.2.3-.3.4-.5.1-.2 0-.4 0-.6Z" fill="currentColor"/></svg>""",
        "Facebook Messenger": """<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2.5c-5.4 0-9.5 3.9-9.5 9.1 0 2.8 1.3 5.2 3.5 6.8v3.1l3.2-1.8c.9.3 1.8.4 2.8.4 5.4 0 9.5-3.9 9.5-9.1S17.4 2.5 12 2.5Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="m6.8 14.5 4-4.2 2.7 2.1 3.7-2.1-4 4.3-2.7-2.1-3.7 2Z" fill="currentColor"/></svg>""",
        "Instagram Direct": """<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="5" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="12" cy="12" r="4" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="17.5" cy="6.8" r="1.2" fill="currentColor"/></svg>""",
    }
    return icons.get(title, "")


def _channel_card(title, subtitle, href, accent, description):
    return (
        "<article class='channel' style='--accent:" + accent + "'>"
        "<div class='channel-head'><span class='channel-mark'>" + _channel_icon(title) + "</span>"
        "<div><h2>" + title + "</h2><p>" + subtitle + "</p></div></div>"
        "<p class='description'>" + description + "</p>"
        "<a class='open' href='" + href + "'>Abrir caixa de entrada <span aria-hidden='true'>→</span></a>"
        "</article>"
    )


def register_communication_hub(server):
    @server.get("/comunicacao")
    @_require_any_permission("messaging.read", "publishing.read", "analytics.read")
    def communication_hub():
        if not session.get("authenticated"):
            return Response("", status=302, headers={"Location": "/login"})

        workspace = escape(str(session.get("workspace_slug") or "Workspace"))
        cards = ""
        if has_permission(session.get("role"), "messaging.read"):
            cards = "<section class='grid'>" + "".join([
                _channel_card(
                    "WhatsApp", "WhatsApp Business Platform", "/whatsapp/inbox",
                    "#22c55e",
                    "Consulte conversas e responda através da integração WhatsApp já configurada para o seu workspace.",
                ),
                _channel_card(
                    "Facebook Messenger", "Mensagens das Páginas Facebook",
                    "/facebook/messenger/inbox", "#3b82f6",
                    "Aceda às conversas recebidas pelas Páginas Facebook ligadas a este workspace.",
                ),
                _channel_card(
                    "Instagram Direct", "Mensagens da conta Instagram",
                    "/instagram/inbox", "#a855f7",
                    "Consulte e responda às mensagens Direct através da caixa de entrada Instagram existente.",
                ),
            ]) + "</section>"

        analytics_link = ""
        if has_permission(session.get("role"), "analytics.read"):
            analytics_link = (
                "<a class='secondary' href='/whatsapp/analytics'>"
                "📊 Consultar métricas de atendimento WhatsApp</a>"
            )

        publishing_section = ""
        if has_permission(session.get("role"), "publishing.read"):
            publishing_section = (
                "<section class='publishing'>"
                "<div><p class='section-label'>PUBLICAÇÃO E GESTÃO DE CONTEÚDOS</p>"
                "<h2>Publicações do Facebook</h2>"
                "<p>Consulte as publicações já partilhadas nas Páginas Facebook "
                "ligadas a este workspace. Esta área é apenas de consulta.</p></div>"
                "<a href='/facebook/posts'>Consultar publicações <span aria-hidden='true'>→</span></a>"
                "</section>"
            )

        page = """<!doctype html>
<html lang="pt"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Comunicação | PMW Social Media Dashboard AI</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#020617;color:#f8fafc;font-family:Arial,sans-serif}
main{max-width:1180px;margin:0 auto;padding:clamp(18px,3vw,34px)}
header{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:28px}
h1{font-size:clamp(25px,4vw,34px);margin:0}
a{color:#38bdf8;text-decoration:none;font-weight:700}
.back{padding:10px 14px;border:1px solid #334155;border-radius:9px}
.eyebrow{color:#38bdf8;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;margin:0 0 8px}
.intro{color:#94a3b8;line-height:1.6;margin:9px 0 0;max-width:760px}
.workspace{display:inline-block;color:#cbd5e1;background:#111827;border:1px solid #263449;border-radius:999px;padding:7px 11px;font-size:12px;margin-top:15px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,290px),1fr));gap:16px}
.channel{background:#111827;border:1px solid #263449;border-top:3px solid var(--accent);border-radius:15px;padding:21px;min-height:225px;display:flex;flex-direction:column}
.channel-head{display:flex;align-items:center;gap:13px}
.channel-mark{width:42px;height:42px;border-radius:12px;background:#1e293b;color:var(--accent);display:grid;place-items:center;font-size:20px;font-weight:800}
.channel-mark svg{width:25px;height:25px;display:block}
h2{font-size:18px;margin:0 0 5px}
.channel-head p{color:#94a3b8;font-size:12px;margin:0}
.description{color:#cbd5e1;font-size:14px;line-height:1.55;margin:20px 0}
.open{display:flex;justify-content:space-between;align-items:center;margin-top:auto;background:#1e293b;border-radius:9px;padding:11px 13px}
.footer{margin-top:22px;padding:15px 17px;border:1px solid #263449;border-radius:12px;color:#94a3b8;font-size:13px;line-height:1.55}
.secondary{display:inline-block;margin-top:17px;padding:10px 13px;background:#172554;border-radius:9px}
.publishing{display:flex;align-items:center;justify-content:space-between;gap:20px;flex-wrap:wrap;margin-top:22px;padding:20px;background:#111827;border:1px solid #263449;border-left:3px solid #1877f2;border-radius:15px}
.section-label{color:#60a5fa;font-size:11px;font-weight:700;letter-spacing:.08em;margin:0 0 8px}
.publishing h2{font-size:18px;margin:0 0 7px}
.publishing p:not(.section-label){color:#94a3b8;font-size:14px;line-height:1.5;margin:0;max-width:700px}
.publishing>a{display:inline-flex;align-items:center;gap:12px;padding:11px 14px;background:#1e293b;border-radius:9px;white-space:nowrap}
</style></head><body><main>
<header><div><p class="eyebrow">PMW · Serviços integrados</p><h1>Centro de Comunicação</h1>
<p class="intro">Aceda às conversas dos seus canais num único ponto. Cada caixa de entrada mantém a sua integração, permissões e protecção de dados.</p>
<span class="workspace">Workspace: """ + workspace + """</span></div>
<a class="back" href="/">← Voltar ao Dashboard</a></header>
""" + cards + """
""" + analytics_link + publishing_section + """
<p class="footer">A disponibilidade e a ligação de cada canal são confirmadas na respectiva caixa de entrada. Esta área centraliza a navegação; não mistura conversas nem credenciais entre plataformas.</p>
</main></body></html>"""
        return Response(page, status=200, mimetype="text/html")
