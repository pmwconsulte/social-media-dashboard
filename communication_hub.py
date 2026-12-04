"""Central entry point for existing PMW messaging inboxes.

This page deliberately does not merge message stores or integration credentials.
Each channel continues to use its existing workspace-scoped route and permission checks.
"""
from html import escape

from flask import Response, session
from security_rbac import has_permission, require_permission


def _channel_card(title, subtitle, href, accent, description):
    return (
        "<article class='channel' style='--accent:" + accent + "'>"
        "<div class='channel-head'><span class='channel-mark'>" + title[0] + "</span>"
        "<div><h2>" + title + "</h2><p>" + subtitle + "</p></div></div>"
        "<p class='description'>" + description + "</p>"
        "<a class='open' href='" + href + "'>Abrir caixa de entrada <span aria-hidden='true'>→</span></a>"
        "</article>"
    )


def register_communication_hub(server):
    @server.get("/comunicacao")
    @require_permission("messaging.read")
    def communication_hub():
        if not session.get("authenticated"):
            return Response("", status=302, headers={"Location": "/login"})

        workspace = escape(str(session.get("workspace_slug") or "Workspace"))
        cards = "".join([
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
        ])

        analytics_link = ""
        if has_permission(session.get("role"), "analytics.read"):
            analytics_link = (
                "<a class='secondary' href='/whatsapp/analytics'>"
                "📊 Consultar métricas de atendimento WhatsApp</a>"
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
h2{font-size:18px;margin:0 0 5px}
.channel-head p{color:#94a3b8;font-size:12px;margin:0}
.description{color:#cbd5e1;font-size:14px;line-height:1.55;margin:20px 0}
.open{display:flex;justify-content:space-between;align-items:center;margin-top:auto;background:#1e293b;border-radius:9px;padding:11px 13px}
.footer{margin-top:22px;padding:15px 17px;border:1px solid #263449;border-radius:12px;color:#94a3b8;font-size:13px;line-height:1.55}
.secondary{display:inline-block;margin-top:17px;padding:10px 13px;background:#172554;border-radius:9px}
</style></head><body><main>
<header><div><p class="eyebrow">PMW · Serviços integrados</p><h1>Centro de Comunicação</h1>
<p class="intro">Aceda às conversas dos seus canais num único ponto. Cada caixa de entrada mantém a sua integração, permissões e protecção de dados.</p>
<span class="workspace">Workspace: """ + workspace + """</span></div>
<a class="back" href="/">← Voltar ao Dashboard</a></header>
<section class="grid">""" + cards + """</section>
""" + analytics_link + """
<p class="footer">A disponibilidade e a ligação de cada canal são confirmadas na respectiva caixa de entrada. Esta área centraliza a navegação; não mistura conversas nem credenciais entre plataformas.</p>
</main></body></html>"""
        return Response(page, status=200, mimetype="text/html")
