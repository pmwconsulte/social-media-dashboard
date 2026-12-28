import os
import traceback
import io
import secrets
from xml.sax.saxutils import escape

import pandas as pd
import plotly.express as px
import dash

from dash import html, dcc
from security_rbac import require_permission
from flask import Response, has_request_context, request, session, send_from_directory
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from dash.dependencies import Input, Output, State
from dotenv import load_dotenv

# Carregar o .env antes de importar database.py, cuja inicialização é automática.
load_dotenv()

from database import get_connection, initialize_database
from auth import setup_auth
from waitlist import register_waitlist

from ai_engine import (
    prever_crescimento,
    gerar_alerta,
    gerar_recomendacao,
    calcular_score,
    gerar_relatorio_executivo,
)

APP_TITLE = "PMW Social Media Dashboard AI"

COLORS = {
    "background": "#020617",
    "card": "#111827",
    "card_kpi": "#172554",
    "primary": "#38bdf8",
    "success": "#22c55e",
    "warning": "#f59e0b",
    "purple": "#a855f7",
    "danger": "#ef4444",
    "text": "#f8fafc",
    "muted": "#94a3b8",
    "border": "#1e293b",
}

app = dash.Dash(
    __name__,
    title=APP_TITLE,
    suppress_callback_exceptions=True,
)

server = app.server

# WhatsApp Cloud API webhook verification and event acknowledgement.
from whatsapp_webhook import (
    register_whatsapp_webhooks,
    send_whatsapp_text,
    send_whatsapp_template,
    get_whatsapp_template_status,
)
from whatsapp_tenant import (
    WhatsAppTenantConfigurationError,
    resolve_workspace_phone_number,
)
register_whatsapp_webhooks(server)

# Instagram Platform webhook verification, isolated from OAuth and WhatsApp.
from instagram_webhook import register_instagram_webhooks
register_instagram_webhooks(server)

# Facebook Messenger webhook and authenticated inbox.
from facebook_messenger import register_facebook_messenger
register_facebook_messenger(server)

# Unified communication entry point (reuses existing inboxes and permissions).
from communication_hub import register_communication_hub
register_communication_hub(server)


@server.post("/whatsapp/send")
@require_permission("messaging.reply")
def whatsapp_send():
    if not session.get("authenticated"):
        return Response("", status=302, headers={"Location": "/login"})
    expected_csrf = session.get("whatsapp_csrf", "")
    received_csrf = request.form.get("csrf_token", "")
    if not expected_csrf or not received_csrf or not secrets.compare_digest(expected_csrf, received_csrf):
        return Response("Pedido inválido. Atualize a página e tente novamente.", status=400)
    workspace_slug = (session.get("workspace_slug") or "").strip()
    recipient = "".join(ch for ch in (request.form.get("recipient") or "") if ch.isdigit())
    message_text = (request.form.get("message") or "").strip()
    conn = None
    try:
        if not message_text or len(message_text) > 4096:
            return Response("A mensagem deve ter entre 1 e 4096 caracteres.", status=400)
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM workspaces WHERE slug=%s LIMIT 1", (workspace_slug,))
            workspace = cur.fetchone()
            if not workspace:
                return Response("Workspace não encontrado.", status=404)
            cur.execute("""
                SELECT phone_number_id, message_timestamp
                FROM whatsapp_messages
                WHERE workspace_id=%s AND sender_phone=%s
                  AND COALESCE(direction, 'inbound')='inbound'
                ORDER BY COALESCE(message_timestamp, created_at) DESC LIMIT 1
            """, (workspace[0], recipient))
            inbound = cur.fetchone()
            if not inbound:
                return Response("Não existe uma mensagem recebida deste contacto.", status=400)
            inbound_phone_id, last_received = inbound
            if not last_received or last_received < datetime.now(timezone.utc) - timedelta(hours=24):
                return Response("A janela de atendimento de 24 horas terminou. É necessário usar um modelo aprovado pela Meta.", status=400)

            # Fail closed: the configured Cloud API number must be explicitly
            # mapped to this workspace and match the number that received the message.
            configured_phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
            cur.execute(
                """
                SELECT phone_number_id, workspace_id
                FROM whatsapp_phone_number_workspaces
                WHERE phone_number_id=%s
                """,
                (configured_phone_id,),
            )
            phone_mapping = cur.fetchone()
            mapped_phone_id, mapped_workspace_id = phone_mapping if phone_mapping else (None, None)
            phone_id = resolve_workspace_phone_number(
                configured_phone_id=configured_phone_id,
                mapped_phone_id=mapped_phone_id,
                mapped_workspace_id=mapped_workspace_id,
                workspace_id=workspace[0],
                inbound_phone_id=inbound_phone_id,
                configured_workspace_slug=os.getenv("WHATSAPP_WORKSPACE_SLUG", "pmw-consultoria-98fdcf3f").strip(),
                requested_workspace_slug=workspace_slug,
            )
            api_message_id = send_whatsapp_text(phone_id, recipient, message_text)
            cur.execute("""
                INSERT INTO whatsapp_messages
                    (workspace_id, message_id, phone_number_id, sender_phone,
                     sender_name, message_type, message_text, message_timestamp,
                     direction, status)
                VALUES (%s,%s,%s,%s,%s,'text',%s,NOW(),'outbound','sent')
                ON CONFLICT (message_id) DO NOTHING
            """, (workspace[0], api_message_id, phone_id, recipient, "PMW Dashboard", message_text))
        conn.commit()
        return Response("", status=303, headers={"Location": "/whatsapp/inbox?q=" + quote(recipient)})
    except WhatsAppTenantConfigurationError as exc:
        if conn:
            conn.rollback()
        print(f"[WHATSAPP SEND BLOCKED] {type(exc).__name__}: {str(exc)[:300]}")
        return Response(str(exc), status=403, mimetype="text/plain")
    except Exception as exc:
        if conn:
            conn.rollback()
        # Log the actionable error returned by configuration checks or Meta Graph API.
        # Never log request headers, access tokens, or the full HTTP request.
        detail = str(exc).replace("\\n", " ")[:600]
        print(f"[WHATSAPP SEND] {type(exc).__name__}: {detail}")
        safe_detail = escape(detail) if detail else "Erro sem detalhe fornecido."
        return Response(
            "Falha no envio: " + safe_detail + " — confirme a configuração da Cloud API.",
            status=502, mimetype="text/plain",
        )
    finally:
        if conn:
            conn.close()


@server.post("/whatsapp/send-template")
@require_permission("messaging.reply")
def whatsapp_send_template():
    """Start a new WhatsApp conversation using a Meta-approved template only."""
    if not session.get("authenticated"):
        return Response("", status=302, headers={"Location": "/login"})
    expected_csrf = session.get("whatsapp_csrf", "")
    received_csrf = request.form.get("csrf_token", "")
    if not expected_csrf or not received_csrf or not secrets.compare_digest(expected_csrf, received_csrf):
        return Response("Pedido inválido. Atualize a página e tente novamente.", status=400)

    workspace_slug = (session.get("workspace_slug") or "").strip()
    recipient = "".join(ch for ch in (request.form.get("recipient") or "") if ch.isdigit())
    if not recipient or len(recipient) < 8 or len(recipient) > 15:
        return Response("Introduza um número WhatsApp válido, com indicativo do país.", status=400)
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM workspaces WHERE slug=%s LIMIT 1", (workspace_slug,))
            workspace = cur.fetchone()
            if not workspace:
                return Response("Workspace não encontrado.", status=404)
            configured_phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
            cur.execute(
                """
                SELECT phone_number_id, workspace_id
                FROM whatsapp_phone_number_workspaces
                WHERE phone_number_id=%s
                """,
                (configured_phone_id,),
            )
            phone_mapping = cur.fetchone()
            mapped_phone_id, mapped_workspace_id = phone_mapping if phone_mapping else (None, None)
            phone_id = resolve_workspace_phone_number(
                configured_phone_id=configured_phone_id,
                mapped_phone_id=mapped_phone_id,
                mapped_workspace_id=mapped_workspace_id,
                workspace_id=workspace[0],
                configured_workspace_slug=os.getenv("WHATSAPP_WORKSPACE_SLUG", "pmw-consultoria-98fdcf3f").strip(),
                requested_workspace_slug=workspace_slug,
            )

            # Confirm template approval only after the workspace owns this number.
            template_name = os.getenv("WHATSAPP_TEMPLATE_NAME", "pmw_primeiro_contacto").strip()
            language_code = os.getenv("WHATSAPP_TEMPLATE_LANGUAGE", "pt_PT").strip()
            template_info = get_whatsapp_template_status(template_name, language_code)
            if template_info.get("status") != "APPROVED":
                state = template_info.get("status", "UNKNOWN")
                if state == "PENDING":
                    detail = "A Meta ainda está a analisar o modelo."
                elif state == "REJECTED":
                    detail = "A Meta rejeitou o modelo. Consulte o motivo no WhatsApp Manager."
                elif state == "PAUSED":
                    detail = "A Meta pausou o modelo."
                elif state == "DISABLED":
                    detail = "A Meta desactivou o modelo."
                else:
                    detail = "Não foi possível confirmar a aprovação do modelo directamente na Meta."
                conn.rollback()
                return Response(
                    detail + " Estado consultado: " + state + ". O envio permanece bloqueado por segurança.",
                    status=409, mimetype="text/plain",
                )
            api_message_id = send_whatsapp_template(phone_id, recipient, template_name, language_code)
            cur.execute("""
                INSERT INTO whatsapp_messages
                    (workspace_id, message_id, phone_number_id, sender_phone,
                     sender_name, message_type, message_text, message_timestamp, direction, status)
                VALUES (%s,%s,%s,%s,%s,'template',%s,NOW(),'outbound','sent')
                ON CONFLICT (message_id) DO NOTHING
            """, (workspace[0], api_message_id, phone_id, recipient, "PMW Dashboard", "[Modelo: " + template_name + "]"))
        conn.commit()
        return Response("", status=303, headers={"Location": "/whatsapp/inbox?q=" + quote(recipient)})
    except WhatsAppTenantConfigurationError as exc:
        if conn:
            conn.rollback()
        print(f"[WHATSAPP TEMPLATE BLOCKED] {type(exc).__name__}: {str(exc)[:300]}")
        return Response(str(exc), status=403, mimetype="text/plain")
    except Exception as exc:
        if conn:
            conn.rollback()
        detail = str(exc).replace("\\n", " ")[:500]
        print(f"[WHATSAPP TEMPLATE SEND] {type(exc).__name__}: {detail}")
        return Response("Falha no envio do modelo: " + escape(detail), status=502, mimetype="text/plain")
    finally:
        if conn:
            conn.close()


@server.get("/whatsapp/analytics")
@require_permission("analytics.read")
def whatsapp_analytics():
    """Resumo de atendimento WhatsApp baseado exclusivamente em mensagens guardadas."""
    if not session.get("authenticated"):
        return Response("", status=302, headers={"Location": "/login"})
    workspace_slug = (session.get("workspace_slug") or "").strip()
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT id, name FROM workspaces WHERE slug=%s LIMIT 1", (workspace_slug,))
            workspace = cur.fetchone()
            if not workspace:
                return Response("Workspace não encontrado.", status=404, mimetype="text/plain")
            cur.execute("""
                SELECT
                    COUNT(*) FILTER (WHERE COALESCE(direction,'inbound')='inbound'
                        AND COALESCE(message_timestamp,created_at) >= NOW() - INTERVAL '30 days') AS received,
                    COUNT(*) FILTER (WHERE COALESCE(direction,'inbound')='outbound'
                        AND COALESCE(message_timestamp,created_at) >= NOW() - INTERVAL '30 days') AS sent,
                    COUNT(*) FILTER (WHERE COALESCE(direction,'inbound')='outbound'
                        AND (status IN ('delivered','read') OR delivered_at IS NOT NULL)
                        AND COALESCE(message_timestamp,created_at) >= NOW() - INTERVAL '30 days') AS delivered,
                    COUNT(*) FILTER (WHERE COALESCE(direction,'inbound')='outbound'
                        AND status='read'
                        AND COALESCE(message_timestamp,created_at) >= NOW() - INTERVAL '30 days') AS read,
                    COUNT(*) FILTER (WHERE COALESCE(direction,'inbound')='outbound'
                        AND status='failed'
                        AND COALESCE(message_timestamp,created_at) >= NOW() - INTERVAL '30 days') AS failed,
                    COUNT(DISTINCT sender_phone) FILTER (
                        WHERE COALESCE(direction,'inbound')='inbound'
                        AND COALESCE(message_timestamp,created_at) >= NOW() - INTERVAL '30 days') AS contacts
                FROM whatsapp_messages
                WHERE workspace_id=%s
            """, (workspace[0],))
            row = cur.fetchone() or (0, 0, 0, 0, 0, 0)
        values = [int(v or 0) for v in row]
        labels = ["Mensagens recebidas", "Mensagens enviadas", "Entregues", "Lidas", "Falhadas", "Contactos"]
        cards = "".join(
            "<article class='metric'><span>" + label + "</span><strong>" + format(value, ",").replace(",", " ") + "</strong></article>"
            for label, value in zip(labels, values)
        )
        page = """<!doctype html><html lang="pt"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>WhatsApp Analytics | PMW</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#020617;color:#f8fafc;font-family:Arial,sans-serif}
main{max-width:1100px;margin:0 auto;padding:28px 18px}header{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center}
a{color:#38bdf8;text-decoration:none;font-weight:700}.muted{color:#94a3b8;margin:8px 0 22px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px}
.metric{background:#111827;border:1px solid #1e293b;border-radius:14px;padding:20px;min-height:112px}
.metric span{display:block;color:#94a3b8;font-size:13px}.metric strong{display:block;font-size:30px;margin-top:12px}
.note{margin-top:18px;padding:14px;background:#172554;border-radius:10px;color:#bfdbfe;font-size:13px;line-height:1.5}
</style></head><body><main>
<header><h1>WhatsApp · Analytics</h1><a href="/whatsapp/inbox">← Caixa de Entrada</a></header>
<p class="muted">""" + escape(str(workspace[1] or workspace_slug)) + """ · Últimos 30 dias</p>
<section class="grid">""" + cards + """</section>
<p class="note">Fonte: mensagens registadas no PMW Dashboard e estados recebidos através dos webhooks da Meta. Os indicadores sem confirmação permanecem a zero; não são estimados. As métricas oficiais de utilização, categorias e custos da Meta serão acrescentadas numa fase seguinte.</p>
</main></body></html>"""
        return Response(page, status=200, mimetype="text/html")
    except Exception as exc:
        print(f"[WHATSAPP ANALYTICS] Falha ao carregar métricas: {type(exc).__name__}.")
        return Response("Não foi possível carregar as métricas WhatsApp.", status=503, mimetype="text/plain")
    finally:
        if conn:
            conn.close()


@server.get("/whatsapp/inbox")
@require_permission("messaging.read")
def whatsapp_inbox():
    """Caixa de entrada WhatsApp isolada por workspace autenticado."""
    if not session.get("authenticated"):
        return Response("", status=302, headers={"Location": "/login"})

    workspace_slug = (session.get("workspace_slug") or "").strip()
    term = (request.args.get("q") or "").strip()[:120]
    csrf_token = session.setdefault("whatsapp_csrf", secrets.token_urlsafe(32))
    template_name = os.getenv("WHATSAPP_TEMPLATE_NAME", "pmw_primeiro_contacto").strip()
    language_code = os.getenv("WHATSAPP_TEMPLATE_LANGUAGE", "pt_PT").strip()
    configured_workspace_slug = os.getenv(
        "WHATSAPP_WORKSPACE_SLUG", "pmw-consultoria-98fdcf3f"
    ).strip()
    if workspace_slug and workspace_slug == configured_workspace_slug:
        template_info = get_whatsapp_template_status(template_name, language_code)
    else:
        # Do not query the global Cloud API credential for another tenant.
        template_info = {
            "status": "UNKNOWN",
            "quality_score": None,
            "error": "WhatsApp ainda não está provisionado para este workspace.",
        }
    template_approved = template_info.get("status") == "APPROVED"
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT id, name FROM workspaces WHERE slug=%s LIMIT 1", (workspace_slug,))
            workspace = cur.fetchone()
            if not workspace:
                return Response("Workspace não encontrado.", status=404, mimetype="text/plain")

            cur.execute(
                """
                SELECT sender_name, sender_phone, message_type, message_text,
                       message_timestamp, created_at,
                       COALESCE(direction, 'inbound'), COALESCE(status, 'received')
                FROM whatsapp_messages
                WHERE workspace_id=%s
                  AND (%s = '' OR sender_phone ILIKE %s OR COALESCE(sender_name, '') ILIKE %s
                       OR COALESCE(message_text, '') ILIKE %s)
                ORDER BY COALESCE(message_timestamp, created_at) DESC
                LIMIT 100
                """,
                (workspace[0], term, f"%{term}%", f"%{term}%", f"%{term}%"),
            )
            rows = cur.fetchall()

        def safe(value):
            return escape("" if value is None else str(value))

        message_rows = []
        for sender_name, sender_phone, message_type, message_text, message_timestamp, created_at, direction, status in rows:
            sender = safe(sender_name or sender_phone or "Contacto desconhecido")
            direction_label = "Enviada" if direction == "outbound" else "Recebida"
            status_label = safe(status)
            phone = safe(sender_phone or "")
            kind = safe((message_type or "unknown").replace("_", " ").title())
            body = safe(message_text or ("Mensagem do tipo: " + (message_type or "não textual")))
            stamp = message_timestamp or created_at
            date_label = safe(stamp.strftime("%d/%m/%Y %H:%M") if stamp else "Data indisponível")
            reply_form = ""
            within_window = (
                direction != "outbound" and message_timestamp is not None
                and message_timestamp >= datetime.now(timezone.utc) - timedelta(hours=24)
                and bool(sender_phone)
            )
            if within_window:
                reply_form = (
                    "<form class='reply' method='post' action='/whatsapp/send'>"
                    f"<input type='hidden' name='csrf_token' value='{safe(csrf_token)}'>"
                    f"<input type='hidden' name='recipient' value='{phone}'>"
                    "<textarea name='message' maxlength='4096' required placeholder='Escreva uma resposta...'></textarea>"
                    "<button type='submit'>Enviar resposta</button></form>"
                    "<div class='reply-note'>Disponível dentro da janela de atendimento de 24 horas.</div>"
                )
            message_rows.append(
                "<article class='message'><div class='message-top'>"
                f"<strong>{sender}</strong><span>{date_label}</span></div>"
                f"<div class='phone'>{phone}</div><div class='message-body'>{body}</div>"
                f"<span class='type'>{direction_label} · {kind} · {status_label}</span>{reply_form}</article>"
            )
        listing = "".join(message_rows) or (
            "<div class='empty'><strong>Ainda não existem mensagens.</strong>"
            "<p>Quando o WhatsApp receber uma mensagem, ela aparecerá aqui.</p></div>"
        )
        if template_approved:
            new_conversation = (
                "<div class='new-conversation'><h2>Nova conversa</h2>"
                "<form method='post' action='/whatsapp/send-template' class='new-message'>"
                f"<input type='hidden' name='csrf_token' value='{safe(csrf_token)}'>"
                "<input name='recipient' inputmode='tel' autocomplete='tel' required maxlength='15' "
                "placeholder='Número com indicativo, ex.: 25884...'>"
                "<button type='submit'>Enviar primeiro contacto</button></form>"
                "<p class='reply-note'>Será utilizado o modelo aprovado pmw_primeiro_contacto.</p></div>"
            )
        else:
            new_conversation = (
                "<div class='new-conversation'><h2>Nova conversa</h2>"
                "<p class='template-pending'>"
                + ("Modelo pmw_primeiro_contacto: " +
                   ("Em revisão na Meta." if template_info.get("status") == "PENDING" else
                    "Rejeitado pela Meta." if template_info.get("status") == "REJECTED" else
                    "Pausado pela Meta." if template_info.get("status") == "PAUSED" else
                    "Estado não confirmado junto da Meta."))
                + " O envio de novas conversas permanece bloqueado até a API confirmar o estado APPROVED."
                + (" Qualidade: " + escape(str(template_info.get("quality_score")))
                   if template_info.get("quality_score") else "")
                + "</p></div>"
            )

        page = f"""<!doctype html><html lang="pt"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WhatsApp | PMW Dashboard</title>
<style>
*{{box-sizing:border-box}} body{{margin:0;background:#020617;color:#f8fafc;font-family:Arial,sans-serif}}
main{{max-width:1050px;margin:0 auto;padding:28px 18px}}
header{{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:24px}}
h1{{font-size:26px;margin:0}} .muted{{color:#94a3b8;margin-top:7px}}
a{{color:#38bdf8;text-decoration:none;font-weight:700}}
.panel{{background:#111827;border:1px solid #1e293b;border-radius:16px;padding:20px}}
.message{{padding:16px 2px;border-bottom:1px solid #263449;overflow-wrap:anywhere}}
.message:last-child{{border-bottom:0}} .message-top{{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}}
.message-top span,.phone{{font-size:12px;color:#94a3b8}} .phone{{margin-top:5px}}
.message-body{{white-space:pre-wrap;line-height:1.55;margin:10px 0;color:#e2e8f0}}
.type{{display:inline-block;font-size:11px;color:#7dd3fc;background:#082f49;padding:4px 8px;border-radius:20px}}
.empty{{text-align:center;padding:42px 12px;color:#cbd5e1}} .empty p{{color:#94a3b8}} .new-conversation{{padding:4px 0 18px;margin-bottom:16px;border-bottom:1px solid #263449}} .new-conversation h2{{font-size:18px;margin:0 0 12px}} .new-message{{display:flex;gap:9px;flex-wrap:wrap}} .new-message input{{flex:1;min-width:220px;padding:11px;border:1px solid #334155;border-radius:8px;background:#081426;color:#f8fafc}} .new-message button{{border:0;border-radius:8px;padding:0 18px;background:#0369a1;color:white;font-weight:700;cursor:pointer;min-height:42px}} .template-pending{{color:#fbbf24;background:#422006;padding:12px;border-radius:8px}} .reply{{display:flex;gap:9px;margin:12px 0 4px}} .reply textarea{{flex:1;min-width:0;min-height:46px;padding:10px;border:1px solid #334155;border-radius:8px;background:#081426;color:#f8fafc;font:inherit}} .reply button{{border:0;border-radius:8px;padding:0 18px;background:#15803d;color:white;font-weight:700;cursor:pointer}} .reply-note{{font-size:11px;color:#94a3b8;margin-top:5px}}
</style></head><body><main>
<header><div><h1>💬 WhatsApp — Caixa de Entrada</h1>
<div class="muted">{safe(workspace[1] or workspace_slug)} · Últimas 100 mensagens</div></div>
<a href="/comunicacao">← Voltar ao Centro de Comunicação</a></header>
<section class="panel">
{new_conversation}
<form method="get">
<input name="q" value="{safe(term)}" placeholder="Pesquisar por contacto, número ou mensagem">
<button type="submit">Pesquisar</button></form>{listing}</section>
</main></body></html>"""
        return Response(page, status=200, mimetype="text/html")
    except Exception as erro:
        print(f"[WHATSAPP INBOX] Falha ao carregar mensagens: {type(erro).__name__}.")
        return Response(
            "Não foi possível carregar a caixa de entrada. Confirme se já foi recebida uma mensagem WhatsApp.",
            status=503, mimetype="text/plain",
        )
    finally:
        if conn:
            conn.close()


# Serve the existing PMW brand asset from the repository root.
@server.get("/logo.png")
def pmw_logo():
    return send_from_directory(os.path.dirname(os.path.abspath(__file__)), "logo.png", mimetype="image/png")

# Google Search Console HTML verification
@server.route("/google70d27d788b9e13bf.html")
def google_site_verification():
    return Response(
        "google-site-verification: google70d27d788b9e13bf.html",
        mimetype="text/html",
    )

# SEO endpoints: expose only public entry pages to search engines.
PUBLIC_BASE_URL = "https://social-media-dashboard-s0i4.onrender.com"

@server.get("/robots.txt")
def robots_txt():
    body = "\n".join([
        "User-agent: *",
        # Leave /login and /signup crawlable so search engines can process noindex.
        "Disallow: /account",
        "Disallow: /billing",
        "Disallow: /logout",
        "Disallow: /oauth/",
        "Disallow: /social-accounts/",
        "Disallow: /_dash-",
        "Disallow: /health",
        f"Sitemap: {PUBLIC_BASE_URL}/sitemap.xml",
    ]) + "\n"
    return Response(body, mimetype="text/plain")

# Página pública de apresentação do produto (o dashboard principal continua protegido).
PUBLIC_HOME_PAGE = """<!doctype html>
<html lang="pt">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>PMW Social Media Dashboard AI | Comunicação e Inteligência Social</title>
  <meta name="description" content="Centralize conversas do WhatsApp, Facebook Messenger e Instagram; acompanhe métricas, desempenho e recomendações com inteligência artificial.">
  <meta name="robots" content="index, follow">
  <link rel="canonical" href="https://social-media-dashboard-s0i4.onrender.com/home">
  <meta property="og:type" content="website">
  <meta property="og:title" content="PMW Social Media Dashboard AI">
  <meta property="og:description" content="Comunicação centralizada, métricas e inteligência para gerir as suas redes sociais num único ambiente.">
  <meta property="og:url" content="https://social-media-dashboard-s0i4.onrender.com/home">
  <meta name="theme-color" content="#020617">
  <style>
    :root{color-scheme:dark;--bg:#020617;--panel:#111827;--line:#263449;--text:#f8fafc;--muted:#a7b4c7;--blue:#38bdf8;--green:#22c55e}
    *{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at top,#0c2344 0,var(--bg) 55%);color:var(--text);font-family:Inter,Arial,sans-serif;line-height:1.6}
    a{color:inherit}.wrap{width:min(1120px,92%);margin:auto}.nav{display:flex;justify-content:space-between;align-items:center;gap:18px;padding:22px 0}.brand{display:flex;align-items:center;gap:12px;font-weight:800;font-size:18px}.brand img{width:64px;height:64px;object-fit:cover;object-position:center;border-radius:12px;background:#fff;padding:0;flex:0 0 64px}.brand-copy{display:flex;flex-direction:column;gap:3px}.brand-slogan{display:block;max-width:270px;color:var(--muted);font-size:13px;line-height:1.35;font-weight:700}.navlinks{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.btn{display:inline-block;text-decoration:none;font-weight:700;padding:11px 17px;border-radius:10px;background:var(--blue);color:#06111f}.btn.secondary{background:transparent;border:1px solid #456078;color:var(--text)}.btn:hover{filter:brightness(1.08);transform:translateY(-1px)}.btn:focus-visible,a:focus-visible{outline:3px solid #7dd3fc;outline-offset:3px}.trust-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:8px 0 24px}.trust-item{display:flex;gap:10px;align-items:flex-start;padding:15px;border:1px solid var(--line);border-radius:12px;background:rgba(15,23,42,.72)}.trust-item strong{display:block;font-size:14px}.trust-item span{display:block;color:var(--muted);font-size:13px;line-height:1.45}.microcopy{color:var(--muted);font-size:13px;max-width:680px;margin-top:14px}.step-number{display:inline-grid;place-items:center;width:32px;height:32px;border-radius:9px;background:#0b2b45;color:var(--blue);font-weight:800}
    .home-search-wrap{position:relative;z-index:5;margin-top:4px}.home-search{max-width:820px;margin:0 auto;padding:18px 20px;border:1px solid #31506f;border-radius:16px;background:linear-gradient(135deg,rgba(15,35,60,.96),rgba(17,24,39,.96));box-shadow:0 14px 38px rgba(0,0,0,.22)}.home-search-heading{display:flex;align-items:center;gap:12px;margin-bottom:13px}.home-search-icon{display:grid;place-items:center;width:38px;height:38px;flex:0 0 38px;border-radius:11px;background:#0b2b45;color:var(--blue);font-size:27px}.home-search-heading strong{display:block;font-size:15px}.home-search-heading small{display:block;color:var(--muted);font-size:12px}.home-search-form{display:flex;gap:10px;align-items:stretch}.home-search-form input{min-width:0;flex:1;padding:13px 15px;border:1px solid #456078;border-radius:10px;background:#081426;color:var(--text);font:inherit;outline:none}.home-search-form input:focus{border-color:var(--blue);box-shadow:0 0 0 3px rgba(56,189,248,.16)}.home-search-form button{border:0;border-radius:10px;padding:0 20px;background:var(--blue);color:#06111f;font:inherit;font-weight:800;cursor:pointer}.home-search-results{margin-top:12px;padding-top:10px;border-top:1px solid var(--line);display:grid;gap:7px}.home-search-results[hidden]{display:none}.home-search-result{display:block;padding:10px 12px;border-radius:9px;background:rgba(2,6,23,.55);text-decoration:none}.home-search-result:hover{background:#17304d}.home-search-result strong{display:block;font-size:13px}.home-search-result span{display:block;color:var(--muted);font-size:12px}.home-search-empty{color:var(--muted);font-size:13px;padding:8px 2px}
    .hero{padding:64px 0 48px;max-width:none}.hero-layout{display:grid;grid-template-columns:minmax(0,1.12fr) minmax(300px,.88fr);gap:44px;align-items:center}.hero-copy{min-width:0}.hero-visual{position:relative;overflow:hidden;padding:26px;border:1px solid #244565;border-radius:24px;background:linear-gradient(145deg,rgba(14,42,72,.96),rgba(9,17,34,.96));box-shadow:0 24px 70px rgba(0,0,0,.24)}.hero-visual:before{content:"";position:absolute;width:220px;height:220px;border-radius:50%;background:rgba(56,189,248,.12);filter:blur(8px);right:-75px;top:-90px}.visual-kicker{position:relative;color:var(--blue);font-size:11px;font-weight:800;letter-spacing:.14em;text-transform:uppercase}.visual-title{position:relative;font-size:23px;line-height:1.25;font-weight:800;margin:10px 0 20px}.visual-row{position:relative;display:flex;align-items:center;gap:12px;padding:14px;margin-top:10px;border:1px solid rgba(148,163,184,.2);border-radius:13px;background:rgba(2,6,23,.42)}.visual-icon{display:grid;place-items:center;width:40px;height:40px;flex:0 0 40px;border-radius:11px;background:#0b2b45;color:var(--blue);font-size:19px}.visual-row strong{display:block;font-size:14px}.visual-row small{display:block;color:var(--muted);font-size:12px;line-height:1.4}.hero h1{font-size:clamp(36px,4.6vw,58px);line-height:1.08;letter-spacing:-.045em;margin:18px 0}.hero p{font-size:18px;color:var(--muted);max-width:680px}.actions{display:flex;gap:12px;flex-wrap:wrap;margin-top:28px}
    .section{padding:42px 0}.section h2{font-size:clamp(26px,4vw,36px);margin:0 0 12px}.intro{color:var(--muted);max-width:760px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px;margin-top:24px}.card{background:rgba(17,24,39,.86);border:1px solid var(--line);border-radius:16px;padding:22px}.card h3{margin:8px 0}.card p{color:var(--muted);margin-bottom:0}.symbol{font-size:25px}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-top:30px}.metric{padding:18px;border-radius:14px;background:#0b1730;border:1px solid #1d3554}.metric strong{display:block;color:var(--blue);font-size:21px}.metric span{color:var(--muted);font-size:13px}.cta{margin:45px 0;padding:30px;border-radius:18px;border:1px solid #1d4562;background:linear-gradient(120deg,#0c2440,#111827)}footer{border-top:1px solid var(--line);padding:24px 0;color:var(--muted);font-size:13px}
    @media(max-width:820px){.hero-layout{grid-template-columns:1fr;gap:28px}.hero-visual{max-width:640px}.hero{padding-top:44px}}@media(max-width:600px){.home-search{padding:15px}.home-search-form{flex-direction:column}.home-search-form button{min-height:44px}.nav{align-items:flex-start;flex-direction:column}.hero{padding:38px 0 30px}.hero p{font-size:16px}.hero-visual{padding:20px}.navlinks{gap:8px}.btn{padding:10px 13px}.cta{padding:22px}}
  </style>
</head>
<body>
<header class="wrap nav">
  <div class="brand"><img src="/logo.png" alt="Símbolo PMW Consultoria"><span class="brand-copy"><span>PMW Dashboard AI</span><span class="brand-slogan">Transforme os Seus Dados em Oportunidades de Negócio</span></span></div>
  <nav class="navlinks" aria-label="Navegação principal">
    <label for="home-language" style="color:var(--muted);font-size:13px">Idioma / Language</label>
    <select id="home-language" aria-label="Language / Idioma" style="padding:10px;border-radius:9px;background:#111827;color:#f8fafc;border:1px solid #456078">
      <option value="pt">Português</option><option value="en">English</option>
    </select>
    <a class="btn secondary" href="/login">Entrar</a>
    <a class="btn" href="/signup">Criar conta</a>
    <a class="btn secondary" href="#contacto">Contacto</a>
  </nav>
</header>
<div class="wrap home-search-wrap">
  <section class="home-search" role="search" aria-label="Pesquisar na página inicial">
    <div class="home-search-heading"><span class="home-search-icon" aria-hidden="true">⌕</span><div><strong>O que procura?</strong><small>Pesquise funcionalidades, métricas, privacidade ou contactos da PMW.</small></div></div>
    <form id="home-search-form" class="home-search-form" role="search">
      <input id="home-search-input" type="search" autocomplete="off" placeholder="Pesquisar na página Home..." aria-label="Pesquisar conteúdos da página Home">
      <button type="submit">Pesquisar</button>
    </form>
    <div id="home-search-results" class="home-search-results" aria-live="polite" hidden></div>
  </section>
</div>
<main class="wrap">
  <section class="hero">
    <div class="hero-layout">
      <div class="hero-copy">
        <div class="eyebrow">Comunicação • Métricas • Inteligência Artificial</div>
        <h1>Comunicação centralizada. Inteligência para decidir.</h1>
        <p>Centralize as conversas do WhatsApp, Facebook Messenger e Instagram num único Centro de Comunicação. Acompanhe o desempenho das suas redes sociais, analise métricas e descubra oportunidades com apoio de inteligência artificial.</p>
        <div class="actions">
          <a class="btn" href="/signup">Começar o trial de 30 dias</a>
          <a class="btn secondary" href="/login">Já tenho uma conta</a>
        </div>
        <p class="microcopy">Crie a sua conta e explore as funcionalidades disponíveis durante o período de experiência de 30 dias.</p>
      </div>
      <aside class="hero-visual" aria-label="Funcionalidades da plataforma">
        <div class="visual-kicker">PMW Social Media Intelligence</div>
        <div class="visual-title">Converse, acompanhe e decida num só lugar.</div>
        <div class="visual-row"><span class="visual-icon">☏</span><div><strong>Centro de Comunicação</strong><small>Consulte conversas do WhatsApp, Facebook Messenger e Instagram num único ambiente.</small></div></div>
        <div class="visual-row"><span class="visual-icon">↗</span><div><strong>Métricas oficiais</strong><small>Acompanhe alcance, seguidores e envolvimento com base nos dados disponíveis.</small></div></div>
        <div class="visual-row"><span class="visual-icon">✦</span><div><strong>Análise com IA</strong><small>Alertas e recomendações para apoiar a leitura do desempenho.</small></div></div>
        <div class="visual-row"><span class="visual-icon">▤</span><div><strong>Relatórios executivos</strong><small>Consulte o relatório no dashboard e exporte-o em PDF.</small></div></div>
      </aside>
    </div>
    <div class="trust-strip" aria-label="Benefícios e confiança">
      <div class="trust-item"><span aria-hidden="true">🔎</span><div><strong>Visão clara</strong><span>Métricas organizadas para compreender o desempenho.</span></div></div>
      <div class="trust-item"><span aria-hidden="true">🔐</span><div><strong>Acesso protegido</strong><span>As áreas privadas exigem autenticação.</span></div></div>
      <div class="trust-item"><span aria-hidden="true">🔗</span><div><strong>Ligação autorizada</strong><span>Conecte contas através do fluxo oficial de autorização disponível.</span></div></div>
    </div>
    <div class="metrics" aria-label="Indicadores disponíveis">
      <div class="metric"><strong>Seguidores</strong><span>Evolução da audiência</span></div>
      <div class="metric"><strong>Alcance</strong><span>Distribuição do conteúdo</span></div>
      <div class="metric"><strong>Engajamento</strong><span>Interação com o público</span></div>
      <div class="metric"><strong>Score IA</strong><span>Indicador de apoio à análise</span></div>
    </div>
  </section>
  <section class="section">
    <h2>Comunicação e desempenho numa única plataforma</h2>
    <p class="intro">Centralize o relacionamento com o público e acompanhe os resultados das suas redes sociais, mantendo cada canal e as suas métricas identificados.</p>
    <div class="grid">
      <article class="card"><div class="symbol">💬</div><h3>Centro de Comunicação</h3><p>Centralize as conversas do WhatsApp, Facebook Messenger e Instagram Direct num único ponto de acesso, respeitando as permissões e integrações de cada canal.</p></article>
      <article class="card"><div class="symbol">📈</div><h3>Métricas num só lugar</h3><p>Visualize seguidores, alcance, impressões, visualizações do perfil, cliques e taxa de envolvimento quando esses dados estiverem disponíveis.</p></article>
      <article class="card"><div class="symbol">🤖</div><h3>Apoio de inteligência artificial</h3><p>Consulte alertas, recomendações e um relatório executivo gerados a partir dos dados disponíveis no dashboard.</p></article>
      <article class="card"><div class="symbol">🔐</div><h3>Privacidade e controlo</h3><p>O acesso ao dashboard exige autenticação. A ligação ao Instagram é feita através do processo oficial de autorização; a PMW não precisa de receber a palavra-passe do Instagram. Os indicadores apresentados dependem das permissões concedidas e da disponibilidade da API.</p></article>
    </div>
  </section>
  <section class="cta">
    <h2>Centralize a comunicação. Compreenda o desempenho. Decida melhor.</h2>
    <p class="intro">Comece com o período de experiência de 30 dias e explore o Centro de Comunicação, as métricas e as recomendações com IA. A disponibilidade de cada canal e indicador depende das integrações, permissões e dados recebidos.</p>
    <div class="actions"><a class="btn" href="/signup">Experimentar gratuitamente por 30 dias</a><a class="btn secondary" href="/login">Já tenho uma conta</a></div>
    <p class="microcopy">Sem promessas de resultados automáticos: a plataforma ajuda a interpretar dados para apoiar decisões mais informadas. Consulte os detalhes do plano antes de subscrever.</p>
  </section>
  <section class="section">
    <h2>Como começar</h2>
    <p class="intro">São três passos simples para começar a explorar a plataforma.</p>
    <div class="grid">
      <article class="card"><span class="step-number">1</span><h3>Crie a sua conta</h3><p>Registe-se para iniciar o período de experiência de 30 dias.</p></article>
      <article class="card"><span class="step-number">2</span><h3>Ligue uma rede social</h3><p>Autorize a ligação através do fluxo oficial e conceda apenas as permissões solicitadas.</p></article>
      <article class="card"><span class="step-number">3</span><h3>Explore os indicadores</h3><p>Consulte os dados disponíveis, acompanhe tendências e reveja as recomendações.</p></article>
    </div>
  </section>
  <section class="section" id="regras-meta">
    <h2>Privacidade, regras e procedimentos para ligações Meta</h2>
    <p class="intro">A PMW Social Media Dashboard AI utiliza as integrações oficiais disponibilizadas pela Meta, respeitando as permissões autorizadas pelo titular da conta e a finalidade apresentada durante a ligação.</p>
    <div class="grid">
      <article class="card"><div class="symbol">🔑</div><h3>1. Autorização e permissões</h3><p>A ligação ao Facebook e Instagram é iniciada através do fluxo oficial de autenticação da Meta. Nunca solicitamos nem pedimos que envie a sua palavra-passe da Meta à PMW. Reveja o ecrã de autorização e conceda apenas as permissões apresentadas e necessárias para as funcionalidades que pretende utilizar.</p></article>
      <article class="card"><div class="symbol">📊</div><h3>2. Utilização dos dados</h3><p>Os dados disponibilizados pelas APIs são utilizados para identificar a conta ligada, apresentar métricas e gerar análises e relatórios no dashboard. A informação é utilizada para prestar estas funcionalidades, não para vender dados pessoais ou criar perfis independentes para publicidade.</p></article>
      <article class="card"><div class="symbol">🛡️</div><h3>3. Segurança e confidencialidade</h3><p>A PMW aplica controlos de acesso e medidas técnicas e organizacionais para proteger os dados e limitar o acesso a pessoas autorizadas. Não partilhe códigos de autenticação, palavras-passe ou tokens. Suspeitas de acesso indevido ou vulnerabilidades devem ser comunicadas à nossa equipa.</p></article>
      <article class="card"><div class="symbol">🔌</div><h3>4. Desligar ou revogar o acesso</h3><p>Pode remover a ligação à plataforma e também revogar as permissões da aplicação nas definições de segurança e integrações da sua conta Meta. A revogação impede novos acessos através das permissões retiradas, mas não substitui um pedido de eliminação dos dados anteriormente guardados.</p></article>
      <article class="card"><div class="symbol">🗑️</div><h3>5. Acesso, correcção e eliminação de dados</h3><p>O titular da conta ou o cliente pode solicitar acesso, correcção ou eliminação dos dados associados à integração. Envie o pedido para <a href="mailto:info@pmwconsultoria.com?subject=Pedido%20de%20privacidade%20e%20eliminacao%20de%20dados">info@pmwconsultoria.com</a>, indicando a conta ou organização a que respeita. A equipa confirmará o pedido e tratará os dados de acordo com as obrigações legais aplicáveis.</p></article>
      <article class="card"><div class="symbol">⚠️</div><h3>6. Incidentes e apoio</h3><p>Comunique imediatamente qualquer suspeita de acesso não autorizado, exposição de dados ou falha de segurança através de <a href="mailto:info@pmwconsultoria.com?subject=Comunicacao%20de%20incidente%20de%20seguranca">info@pmwconsultoria.com</a>. Inclua uma descrição do ocorrido e os elementos necessários para investigarmos, sem enviar palavras-passe ou tokens.</p></article>
    </div>
    <p class="microcopy">A disponibilidade das integrações e dos indicadores depende das permissões aprovadas pela Meta, do tipo de conta e da disponibilidade das APIs. A aprovação da aplicação pela Meta não é garantida por esta informação. Para conhecer os dados tratados, os prazos de conservação, os destinatários e os direitos dos titulares, consulte a Política de Privacidade da PMW ou contacte-nos.</p>
  </section>
  <section class="section" id="contacto">
    <h2>Contacte a PMW Consultoria</h2>
    <p class="intro">Tem dúvidas ou precisa de apoio? Entre em contacto connosco através do email ou telefone.</p>
    <div class="grid">
      <article class="card">
        <div class="symbol">✉️</div>
        <h3>Email</h3>
        <p><a href="mailto:info@pmwconsultoria.com">info@pmwconsultoria.com</a></p>
      </article>
      <article class="card">
        <div class="symbol">☎️</div>
        <h3>Telefone / WhatsApp</h3>
        <p><a href="tel:+258849550202">+258 84 955 0202</a></p>
        <div class="actions"><a class="btn" href="https://wa.me/258823002555" target="_blank" rel="noopener noreferrer">Contactar pelo WhatsApp</a></div>
      </article>
      <article class="card">
        <div class="symbol">📍</div>
        <h3>Morada</h3>
        <p>Avenida Patrice Lumumba, n.º 1125, R/C</p>
      </article>
    </div>
    <div class="actions">
      <a class="btn" href="mailto:info@pmwconsultoria.com?subject=Contacto%20PMW%20Consultoria">Enviar email</a>
      <a class="btn secondary" href="tel:+258849550202">Ligar para +258 84 955 0202</a>
    </div>
  </section>
</main>
<footer><div class="wrap">© 2026 PMW Consultoria &amp; Tecnologia · PMW Social Media Dashboard AI · <a href="#contacto">Contacto</a> · <a href="mailto:info@pmwconsultoria.com">info@pmwconsultoria.com</a> · <a href="tel:+258849550202">+258 84 955 0202</a> · Avenida Patrice Lumumba, n.º 1125, R/C</div></footer>

<script>
(function () {
  const translations = {
    "PMW Social Media Dashboard AI | Comunicação e Inteligência Social": "PMW Social Media Dashboard AI | Social Media Communication and Intelligence",
    "O titular da conta ou o cliente pode solicitar acesso, correcção ou eliminação dos dados associados à integração. Envie o pedido para": "The account holder or customer may request access to, correction or deletion of data associated with the integration. Send the request to",
    "Não foram encontrados resultados. Experimente outra palavra-chave.": "No results found. Try another keyword.",
    "Conteúdo da página": "Page content",
    "PMW Social Media Dashboard AI | Análise de Redes Sociais": "PMW Social Media Dashboard AI | Social Media Analytics",
    "Acompanhe métricas de redes sociais, crescimento, alcance e envolvimento num dashboard com indicadores e apoio de inteligência artificial.": "Track social media metrics, growth, reach and engagement in a dashboard with indicators and AI-powered insights.",
    "Dados organizados. Decisões mais informadas.": "Organised data. Better-informed decisions.",
    "Métricas oficiais": "Official metrics",
    "Acompanhe alcance, seguidores e envolvimento com base nos dados disponíveis.": "Track reach, followers and engagement based on available data.",
    "Análise com IA": "AI-powered analysis",
    "Alertas e recomendações para apoiar a leitura do desempenho.": "Alerts and recommendations to help interpret performance.",
    "Relatórios executivos": "Executive reports",
    "Consulte o relatório no dashboard e exporte-o em PDF.": "View the report in the dashboard and export it as a PDF.",
    "Símbolo PMW Consultoria": "PMW Consultoria logo",
    "Transforme os Seus Dados em Oportunidades de Negócio": "Turn Your Data into Business Opportunities",
    "Entrar": "Log in", "Criar conta": "Create account", "Acesso antecipado": "Early access", "Contacto": "Contact",
    "Analytics • Métricas • Inteligência Artificial": "Analytics • Metrics • Artificial Intelligence",
    "Acompanhe as suas redes sociais. Decida com inteligência.": "Track your social media. Make smarter decisions.",
    "Transforme métricas em decisões estratégicas. Analise o desempenho, acompanhe tendências e descubra oportunidades para impulsionar os resultados do seu negócio — com indicadores claros e apoio de inteligência artificial.": "Turn metrics into strategic decisions. Analyse performance, track trends and discover opportunities to grow your business—with clear indicators and AI-powered insights.",
    "Começar o trial de 30 dias": "Start your 30-day trial", "Entrar na lista de espera": "Join the waitlist", "Já tenho uma conta": "I already have an account",
    "Comece com uma visão mais clara do desempenho das suas redes sociais. Crie a sua conta e explore as funcionalidades disponíveis durante o período de experiência de 30 dias.": "Get a clearer view of your social media performance. Create an account and explore the available features during your 30-day trial.",
    "Benefícios e confiança": "Benefits and trust",
    "Visão clara": "Clear insights", "Métricas organizadas para compreender o desempenho.": "Organised metrics to understand performance.",
    "Acesso protegido": "Protected access", "As áreas privadas exigem autenticação.": "Private areas require authentication.",
    "Ligação autorizada": "Authorised connection", "Conecte contas através do fluxo oficial de autorização disponível.": "Connect accounts through the available official authorisation flow.",
    "Indicadores disponíveis": "Available metrics", "Seguidores": "Followers", "Evolução da audiência": "Audience growth",
    "Alcance": "Reach", "Distribuição do conteúdo": "Content distribution", "Engajamento": "Engagement", "Interação com o público": "Audience interaction", "Score IA": "AI Score", "Indicador de apoio à análise": "An indicator to support analysis",
    "O que pode acompanhar": "What you can track",
    "Uma visão organizada para ajudar a compreender o desempenho, identificar alterações e orientar os próximos passos.": "An organised view to help understand performance, identify changes and guide next steps.",
    "Métricas num só lugar": "Metrics in one place",
    "Visualize seguidores, alcance, impressões, visualizações do perfil, cliques e taxa de envolvimento quando esses dados estiverem disponíveis.": "View followers, reach, impressions, profile views, clicks and engagement rate when this data is available.",
    "Apoio de inteligência artificial": "AI-powered assistance",
    "Consulte alertas, recomendações e um relatório executivo gerados a partir dos dados disponíveis no dashboard.": "Review alerts, recommendations and an executive report generated from the data available in the dashboard.",
    "Privacidade e controlo": "Privacy and control",
    "O acesso ao dashboard exige autenticação. A ligação ao Instagram é feita através do processo oficial de autorização; a PMW não precisa de receber a palavra-passe do Instagram. Os indicadores apresentados dependem das permissões concedidas e da disponibilidade da API.": "Dashboard access requires authentication. Instagram is connected through the official authorisation process; PMW does not need your Instagram password. Displayed metrics depend on granted permissions and API availability.",
    "Experimente uma forma mais inteligente de acompanhar as suas redes sociais.": "Try a smarter way to track your social media.",
    "Comece com o período de experiência de 30 dias e descubra como os indicadores, alertas e recomendações podem apoiar a sua análise. A disponibilidade de cada métrica depende da rede social, das permissões e dos dados recebidos.": "Start your 30-day trial and discover how metrics, alerts and recommendations can support your analysis. Metric availability depends on the social network, permissions and data received.",
    "Experimentar gratuitamente por 30 dias": "Try it free for 30 days",
    "Sem promessas de resultados automáticos: a plataforma ajuda a interpretar dados para apoiar decisões mais informadas. Consulte os detalhes do plano antes de subscrever.": "No promises of automatic results: the platform helps interpret data to support better-informed decisions. Review plan details before subscribing.",
    "Como começar": "How to get started", "São três passos simples para começar a explorar a plataforma.": "Three simple steps to start exploring the platform.",
    "Crie a sua conta": "Create your account", "Registe-se para iniciar o período de experiência de 30 dias.": "Sign up to start your 30-day trial.",
    "Ligue uma rede social": "Connect a social network", "Autorize a ligação através do fluxo oficial e conceda apenas as permissões solicitadas.": "Authorise the connection through the official flow and grant only the requested permissions.",
    "Explore os indicadores": "Explore the metrics", "Consulte os dados disponíveis, acompanhe tendências e reveja as recomendações.": "Review available data, track trends and revisit recommendations.",
    "Contacte a PMW Consultoria": "Contact PMW Consultoria",
    "Tem dúvidas ou precisa de apoio? Entre em contacto connosco através do email ou telefone.": "Have questions or need support? Contact us by email or phone.",
    "Telefone / WhatsApp": "Phone / WhatsApp", "Contactar pelo WhatsApp": "Contact us on WhatsApp",
    "Morada": "Address", "Enviar email": "Send email", "Ligar para +258 84 955 0202": "Call +258 84 955 0202",

    "Idioma / Language": "Language",
    "Português": "Portuguese",
    "Pesquisar na página Home...": "Search the homepage...",
    "Pesquisar conteúdos da página Home": "Search homepage content",
    "Pesquisar": "Search",
    "O que procura?": "What are you looking for?",
    "Pesquise funcionalidades, métricas, privacidade ou contactos da PMW.": "Search for PMW features, metrics, privacy information or contact details.",
    "Comunicação • Métricas • Inteligência Artificial": "Communication • Metrics • Artificial Intelligence",
    "Comunicação centralizada. Inteligência para decidir.": "Centralised communication. Intelligence to make decisions.",
    "Centralize as conversas do WhatsApp, Facebook Messenger e Instagram num único Centro de Comunicação. Acompanhe o desempenho das suas redes sociais, analise métricas e descubra oportunidades com apoio de inteligência artificial.": "Bring WhatsApp, Facebook Messenger and Instagram conversations together in one Communication Centre. Track your social media performance, analyse metrics and discover opportunities with the support of artificial intelligence.",
    "Crie a sua conta e explore as funcionalidades disponíveis durante o período de experiência de 30 dias.": "Create your account and explore the available features during your 30-day trial.",
    "Converse, acompanhe e decida num só lugar.": "Connect, monitor and make decisions in one place.",
    "Centro de Comunicação": "Communication Centre",
    "Consulte conversas do WhatsApp, Facebook Messenger e Instagram num único ambiente.": "View WhatsApp, Facebook Messenger and Instagram conversations in one place.",
    "Centralize o relacionamento com o público e acompanhe os resultados das suas redes sociais, mantendo cada canal e as suas métricas identificados.": "Centralise audience interactions and track your social media results, keeping each channel and its metrics clearly identified.",
    "Comunicação e desempenho numa única plataforma": "Communication and performance in one platform",
    "Centralize as conversas do WhatsApp, Facebook Messenger e Instagram Direct num único ponto de acesso, respeitando as permissões e integrações de cada canal.": "Bring WhatsApp, Facebook Messenger and Instagram Direct conversations together in one place, respecting each channel's permissions and integrations.",
    "Visualize seguidores, alcance, impressões, visualizações do perfil, cliques e taxa de envolvimento quando esses dados estiverem disponíveis.": "View followers, reach, impressions, profile views, clicks and engagement rate whenever this data is available.",
    "Apoio de inteligência artificial": "AI-powered assistance",
    "Consulte alertas, recomendações e um relatório executivo gerados a partir dos dados disponíveis no dashboard.": "Review alerts, recommendations and an executive report generated from the data available in the dashboard.",
    "O acesso ao dashboard exige autenticação. A ligação ao Instagram é feita através do processo oficial de autorização; a PMW não precisa de receber a palavra-passe do Instagram. Os indicadores apresentados dependem das permissões concedidas e da disponibilidade da API.": "Dashboard access requires authentication. Instagram is connected through the official authorisation process; PMW does not need your Instagram password. Displayed metrics depend on granted permissions and API availability.",
    "Centralize a comunicação. Compreenda o desempenho. Decida melhor.": "Centralise communication. Understand performance. Make better decisions.",
    "Comece com o período de experiência de 30 dias e explore o Centro de Comunicação, as métricas e as recomendações com IA. A disponibilidade de cada canal e indicador depende das integrações, permissões e dados recebidos.": "Start your 30-day trial and explore the Communication Centre, metrics and AI-powered recommendations. The availability of each channel and metric depends on integrations, permissions and the data received.",
    "Sem promessas de resultados automáticos: a plataforma ajuda a interpretar dados para apoiar decisões mais informadas. Consulte os detalhes do plano antes de subscrever.": "No automatic results are promised: the platform helps interpret data to support better-informed decisions. Review the plan details before subscribing.",
    "São três passos simples para começar a explorar a plataforma.": "Three simple steps to start exploring the platform.",
    "Registe-se para iniciar o período de experiência de 30 dias.": "Sign up to start your 30-day trial.",
    "Autorize a ligação através do fluxo oficial e conceda apenas as permissões solicitadas.": "Authorise the connection through the official flow and grant only the requested permissions.",
    "Consulte os dados disponíveis, acompanhe tendências e reveja as recomendações.": "Review available data, track trends and revisit recommendations.",
    "Privacidade, regras e procedimentos para ligações Meta": "Privacy, rules and procedures for Meta integrations",
    "A PMW Social Media Dashboard AI utiliza as integrações oficiais disponibilizadas pela Meta, respeitando as permissões autorizadas pelo titular da conta e a finalidade apresentada durante a ligação.": "PMW Social Media Dashboard AI uses the official integrations provided by Meta, respecting the permissions authorised by the account holder and the purposes presented during connection.",
    "1. Autorização e permissões": "1. Authorisation and permissions",
    "A ligação ao Facebook e Instagram é iniciada através do fluxo oficial de autenticação da Meta. Nunca solicitamos nem pedimos que envie a sua palavra-passe da Meta à PMW. Reveja o ecrã de autorização e conceda apenas as permissões apresentadas e necessárias para as funcionalidades que pretende utilizar.": "Facebook and Instagram connections are initiated through Meta's official authorisation flow. We never ask you to provide your Meta password to PMW. Review the authorisation screen and grant only the permissions presented and required for the features you intend to use.",
    "2. Utilização dos dados": "2. Data use",
    "Os dados disponibilizados pelas APIs são utilizados para identificar a conta ligada, apresentar métricas e gerar análises e relatórios no dashboard. A informação é utilizada para prestar estas funcionalidades, não para vender dados pessoais ou criar perfis independentes para publicidade.": "Data made available through the APIs is used to identify the connected account, display metrics and generate analyses and reports in the dashboard. This information is used to provide these features, not to sell personal data or create independent advertising profiles.",
    "3. Segurança e confidencialidade": "3. Security and confidentiality",
    "A PMW aplica controlos de acesso e medidas técnicas e organizacionais para proteger os dados e limitar o acesso a pessoas autorizadas. Não partilhe códigos de autenticação, palavras-passe ou tokens. Suspeitas de acesso indevido ou vulnerabilidades devem ser comunicadas à nossa equipa.": "PMW applies access controls and technical and organisational measures to protect data and restrict access to authorised personnel. Do not share authentication codes, passwords or tokens. Suspected unauthorised access or vulnerabilities should be reported to our team.",
    "Pode remover a ligação à plataforma e também revogar as permissões da aplicação nas definições de segurança e integrações da sua conta Meta. A revogação impede novos acessos através das permissões retiradas, mas não substitui um pedido de eliminação dos dados anteriormente guardados.": "You can disconnect the platform and revoke the application's permissions in your Meta account's security and integrations settings. Revocation prevents further access through the permissions withdrawn, but does not replace a request to delete data previously stored.",
    "5. Acesso, correcção e eliminação de dados": "5. Data access, correction and deletion",
    ", indicando a conta ou organização a que respeita. A equipa confirmará o pedido e tratará os dados de acordo com as obrigações legais aplicáveis.": ", identifying the relevant account or organisation. The team will confirm the request and process the data in accordance with applicable legal obligations.",
    "Comunique imediatamente qualquer suspeita de acesso não autorizado, exposição de dados ou falha de segurança através de": "Immediately report any suspected unauthorised access, data exposure or security incident through",
    ". Inclua uma descrição do ocorrido e os elementos necessários para investigarmos, sem enviar palavras-passe ou tokens.": ". Include a description of the incident and the information needed for investigation, without sending passwords or tokens.",
    "A disponibilidade das integrações e dos indicadores depende das permissões aprovadas pela Meta, do tipo de conta e da disponibilidade das APIs. A aprovação da aplicação pela Meta não é garantida por esta informação. Para conhecer os dados tratados, os prazos de conservação, os destinatários e os direitos dos titulares, consulte a Política de Privacidade da PMW ou contacte-nos.": "The availability of integrations and metrics depends on Meta-approved permissions, account type and API availability. This information does not guarantee Meta app approval. For details about processed data, retention periods, recipients and data subject rights, consult PMW's Privacy Policy or contact us.",
    "Tem dúvidas ou precisa de apoio? Entre em contacto connosco através do email ou telefone.": "Have questions or need support? Contact us by email or phone.",
    "Avenida Patrice Lumumba, n.º 1125, R/C": "Avenida Patrice Lumumba, No. 1125, Ground Floor",
    "Navegação principal": "Main navigation",
    "Pesquisar na página inicial": "Search the homepage",
    "Benefícios e confiança": "Benefits and trust",
    "Métricas oficiais": "Official metrics",
    "Acompanhe alcance, seguidores e envolvimento com base nos dados disponíveis.": "Track reach, followers and engagement based on available data.",
    "Análise com IA": "AI-powered analysis",
    "Alertas e recomendações para apoiar a leitura do desempenho.": "Alerts and recommendations to help interpret performance.",
    "Relatórios executivos": "Executive reports",
    "Consulte o relatório no dashboard e exporte-o em PDF.": "View the report in the dashboard and export it as a PDF.",
    "Contacte a PMW Consultoria": "Contact PMW Consultoria",
    "Telefone / WhatsApp": "Phone / WhatsApp",
    "Contactar pelo WhatsApp": "Contact us on WhatsApp",
    "Morada": "Address",
    "Enviar email": "Send email",
    "Ligar para +258 84 955 0202": "Call +258 84 955 0202"
  };
  const select = document.getElementById("home-language");
  if (!select) return;
  const originalText = new WeakMap();
  const originalAttributes = new WeakMap();
  const translatableAttributes = ["placeholder", "aria-label", "title", "alt"];
  function applyLanguage(language) {
    const english = language === "en";
    document.documentElement.lang = english ? "en" : "pt";
    const pageTitle = "PMW Social Media Dashboard AI | Comunicação e Inteligência Social";
    document.title = english ? translations[pageTitle] : pageTitle;
    const ogTitle = document.querySelector('meta[property="og:title"]');
    if (ogTitle) ogTitle.content = "PMW Social Media Dashboard AI";
    const ogDescription = document.querySelector('meta[property="og:description"]');
    if (ogDescription) ogDescription.content = english
      ? "Centralised communication, metrics and intelligence to manage your social networks in one place."
      : "Comunicação centralizada, métricas e inteligência para gerir as suas redes sociais num único ambiente.";
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      if (!originalText.has(node)) originalText.set(node, node.nodeValue);
      const original = originalText.get(node);
      const trimmed = original.trim();
      if (!trimmed) continue;
      const translated = translations[trimmed];
      if (translated) {
        const leading = original.match(/^\\s*/)[0];
        const trailing = original.match(/\\s*$/)[0];
        node.nodeValue = leading + (english ? translated : trimmed) + trailing;
      }
    }
    document.querySelectorAll("*").forEach((element) => {
      translatableAttributes.forEach((attribute) => {
        if (!element.hasAttribute(attribute)) return;
        let originals = originalAttributes.get(element);
        if (!originals) {
          originals = {};
          originalAttributes.set(element, originals);
        }
        if (!(attribute in originals)) originals[attribute] = element.getAttribute(attribute);
        const original = originals[attribute];
        if (translations[original]) {
          element.setAttribute(attribute, english ? translations[original] : original);
        }
      });
    });
    const desc = document.querySelector('meta[name="description"]');
    if (desc) desc.content = english
      ? "Track social media metrics, growth, reach and engagement in a dashboard with indicators and AI-powered insights."
      : "Acompanhe métricas de redes sociais, crescimento, alcance e envolvimento num dashboard com indicadores e apoio de inteligência artificial.";
  }
  const stored = localStorage.getItem("pmw-home-language") || "pt";
  select.value = stored;
  applyLanguage(stored);
  select.addEventListener("change", function () {
    localStorage.setItem("pmw-home-language", select.value);
    applyLanguage(select.value);
  });
})();
</script>
<script>
(function(){
  const form=document.getElementById("home-search-form");
  const input=document.getElementById("home-search-input");
  const results=document.getElementById("home-search-results");
  if(!form||!input||!results)return;
  const sections=Array.from(document.querySelectorAll("main.wrap > section"));
  function clean(value){return (value||"").normalize("NFD").replace(/[\\u0300-\\u036f]/g,"").toLocaleLowerCase("pt");}
  function search(event){
    if(event)event.preventDefault();
    const term=clean(input.value.trim());
    results.replaceChildren();
    if(!term){results.hidden=true;return;}
    const matches=[];
    sections.forEach((section,index)=>{
      const heading=section.querySelector("h1,h2,h3");
      const title=heading?heading.textContent.trim():(document.documentElement.lang==="en"?"Page content":"Conteúdo da página");
      const text=clean(section.innerText);
      if(text.includes(term)){
        const excerpt=section.innerText.replace(/\\s+/g," ").trim();
        matches.push({section,title,excerpt:excerpt.slice(0,150)+(excerpt.length>150?"…":"") ,index});
      }
    });
    results.hidden=false;
    const english=document.documentElement.lang==="en";
    if(!matches.length){const empty=document.createElement("div");empty.className="home-search-empty";empty.textContent=english?"No results found. Try another keyword.":"Não foram encontrados resultados. Experimente outra palavra-chave.";results.appendChild(empty);return;}
    const count=document.createElement("div");count.className="home-search-empty";count.textContent=matches.length+(english?" section(s) found":" secção(ões) encontrada(s)");results.appendChild(count);
    matches.slice(0,6).forEach(match=>{
      const link=document.createElement("a");link.className="home-search-result";link.href="#"+(match.section.id||"");
      if(!match.section.id)link.addEventListener("click",e=>{e.preventDefault();match.section.scrollIntoView({behavior:"smooth",block:"start"});});
      const title=document.createElement("strong");title.textContent=match.title;
      const excerpt=document.createElement("span");excerpt.textContent=match.excerpt;
      link.append(title,excerpt);link.addEventListener("click",()=>{setTimeout(()=>match.section.scrollIntoView({behavior:"smooth",block:"start"}),0);results.hidden=true;});results.appendChild(link);
    });
  }
  form.addEventListener("submit",search);
  input.addEventListener("input",()=>{if(!input.value.trim()){results.hidden=true;results.replaceChildren();}});
})();
</script>
</body>
</html>"""

@server.get("/home")
def public_home():
    return Response(PUBLIC_HOME_PAGE, mimetype="text/html")

@server.get("/sitemap.xml")
def sitemap_xml():
    # Inclui apenas a página pública de apresentação; não indexa áreas privadas.
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f'  <url><loc>{PUBLIC_BASE_URL}/home</loc></url>\n'
        '</urlset>\n'
    )
    return Response(body, mimetype="application/xml")

setup_auth(server)
register_waitlist(server)


@server.before_request
def reject_unknown_dash_paths():
    """Return HTTP 404 instead of the Dash HTML shell for unknown URLs.

    Dash uses an index route with a path converter as a fallback. Only intercept
    requests matched to that fallback endpoint; explicit Flask routes and Dash
    API/component/static endpoints continue through their normal handlers.
    The root path remains available for the authenticated dashboard.
    """
    rule = request.url_rule
    if (
        rule is not None
        and rule.rule == "/<path:path>"
        and request.path != "/"
    ):
        return Response("Not Found\n", status=404, mimetype="text/plain")


def testar_database():
    try:
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            resultado = cursor.fetchone()
            cursor.close()
            return resultado is not None
        finally:
            conn.close()
    except Exception as erro:
        print(f"[DATABASE ERROR] {type(erro).__name__}.")
        return False


def inicializar_database():
    try:
        resultado = initialize_database()
        if resultado:
            print("[DATABASE] Inicialização confirmada.")
        return resultado
    except Exception as erro:
        print(f"[DATABASE WARNING] {type(erro).__name__}.")
        return False


def carregar_dados():
    conn = None
    try:
        conn = get_connection()
        query = """
            SELECT
                dm.report_date AS data,
                sa.platform AS plataforma,
                sa.username AS username,
                dm.followers AS seguidores,
                dm.reach AS alcance,
                dm.impressions AS impressoes,
                dm.engagement_rate AS engajamento,
                dm.interactions_count AS interacoes,
                dm.profile_views AS visualizacoes_perfil,
                dm.website_clicks AS cliques_site
            FROM daily_metrics dm
            INNER JOIN social_accounts sa
                ON sa.id = dm.social_account_id
            INNER JOIN workspaces w
                ON w.id = sa.workspace_id
            WHERE w.slug = %s
              AND COALESCE(sa.is_active, TRUE) = TRUE
            ORDER BY dm.report_date ASC
        """
        workspace_slug = (session.get("workspace_slug") if has_request_context() else None) or os.getenv("DEFAULT_WORKSPACE_SLUG", "pmw-default")
        dados = pd.read_sql_query(query, conn, params=(workspace_slug,))
        print(f"[DATABASE] {len(dados)} registos carregados.")
        return dados
    except Exception as erro:
        print(f"[DATABASE ERROR] Erro ao carregar dados: {type(erro).__name__}.")
        return pd.DataFrame()
    finally:
        if conn:
            conn.close()


def carregar_insights_periodo(periodo_dias):
    """Carrega o último total oficial do período por conta Instagram no workspace."""
    conn = None
    try:
        conn = get_connection()
        workspace_slug = (
            session.get("workspace_slug") if has_request_context() else None
        ) or os.getenv("DEFAULT_WORKSPACE_SLUG", "pmw-default")
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT SUM(reach), SUM(views), SUM(interactions), MAX(snapshot_date)
                FROM (
                    SELECT DISTINCT ON (m.social_account_id)
                        m.social_account_id, m.reach, m.views, m.interactions, m.snapshot_date
                    FROM instagram_period_snapshots m
                    INNER JOIN social_accounts sa ON sa.id = m.social_account_id
                    INNER JOIN workspaces w ON w.id = sa.workspace_id
                    WHERE w.slug = %s
                      AND POSITION('instagram' IN LOWER(sa.platform)) > 0
                      AND COALESCE(sa.is_active, TRUE) = TRUE
                      AND m.snapshot_date >= CURRENT_DATE - INTERVAL '2 days'
                      AND m.period_days = %s
                    ORDER BY m.social_account_id, m.snapshot_date DESC, m.created_at DESC
                ) latest
                """,
                (workspace_slug, int(periodo_dias or 7)),
            )
            row = cur.fetchone()
        return {
            "reach": int(row[0]) if row and row[0] is not None else None,
            "views": int(row[1]) if row and row[1] is not None else None,
            "interactions": int(row[2]) if row and row[2] is not None else None,
            "snapshot_date": row[3].isoformat() if row and row[3] else None,
        }
    except Exception as erro:
        print(f"[DATABASE] Totais oficiais do período indisponíveis: {type(erro).__name__}.")
        return {"reach": None, "views": None, "interactions": None, "snapshot_date": None}
    finally:
        if conn:
            conn.close()




def grafico_periodos_instagram(historico, metrica, titulo, eixo_y, taxa=False):
    """Compara snapshots oficiais de janelas distintas; não os trata como série diária."""
    linhas = []
    for dias in (7, 14, 30, 60):
        snapshot = historico.get(dias, {})
        valor = snapshot.get(metrica)
        if taxa:
            alcance = snapshot.get("reach")
            interacoes = snapshot.get("interactions")
            valor = (
                round(interacoes / alcance * 100, 2)
                if alcance is not None and alcance > 0 and interacoes is not None
                else None
            )
        if valor is not None:
            linhas.append({
                "periodo": f"Últimos {dias} dias",
                "valor": float(valor),
            })

    if not linhas:
        return grafico_sem_dados(titulo)

    figura = px.bar(
        pd.DataFrame(linhas),
        x="periodo",
        y="valor",
        title=titulo,
        labels={"periodo": "Período", "valor": eixo_y},
        text_auto=".2f" if taxa else True,
    )
    figura.update_traces(textposition="outside")
    configurar_grafico(figura)
    figura.update_layout(uniformtext_minsize=8, uniformtext_mode="hide")
    return figura

def carregar_insights_facebook(periodo_dias=28):
    """Carrega totais Facebook reais: snapshot agregado de 28 dias ou agregação diária identificada."""
    conn = None
    try:
        conn = get_connection()
        workspace_slug = (
            session.get("workspace_slug") if has_request_context() else None
        ) or os.getenv("DEFAULT_WORKSPACE_SLUG", "pmw-default")
        with conn.cursor() as cur:
            if int(periodo_dias or 7) == 28:
                cur.execute(
                    """
                    SELECT SUM(views), SUM(unique_viewers), SUM(interactions), MAX(snapshot_date)
                    FROM (
                        SELECT DISTINCT ON (m.social_account_id)
                            m.social_account_id, m.views, m.unique_viewers, m.interactions, m.snapshot_date
                        FROM facebook_period_snapshots m
                        INNER JOIN social_accounts sa ON sa.id=m.social_account_id
                        INNER JOIN workspaces w ON w.id=sa.workspace_id
                        WHERE w.slug=%s AND sa.platform='Facebook'
                          AND COALESCE(sa.is_active, TRUE)=TRUE
                          AND m.snapshot_date >= CURRENT_DATE - INTERVAL '2 days'
                          AND m.period_days=28
                        ORDER BY m.social_account_id, m.snapshot_date DESC, m.created_at DESC
                    ) latest
                    """,
                    (workspace_slug,),
                )
                row = cur.fetchone()
                return {
                    "views": int(row[0]) if row and row[0] is not None else None,
                    "reach": int(row[1]) if row and row[1] is not None else None,
                    "interactions": int(row[2]) if row and row[2] is not None else None,
                    "snapshot_date": row[3].isoformat() if row and row[3] else None,
                    "reach_label": "Pessoas únicas",
                }
            cur.execute(
                """
                SELECT SUM(dm.impressions), SUM(dm.reach), SUM(dm.interactions_count), MAX(dm.report_date)
                FROM daily_metrics dm
                INNER JOIN social_accounts sa ON sa.id=dm.social_account_id
                INNER JOIN workspaces w ON w.id=sa.workspace_id
                WHERE w.slug=%s AND sa.platform='Facebook'
                  AND COALESCE(sa.is_active, TRUE)=TRUE
                  AND dm.report_date >= CURRENT_DATE - (%s * INTERVAL '1 day')
                """,
                (workspace_slug, int(periodo_dias or 7)),
            )
            row = cur.fetchone()
        return {
            "views": int(row[0]) if row and row[0] is not None else None,
            "reach": int(row[1]) if row and row[1] is not None else None,
            "interactions": int(row[2]) if row and row[2] is not None else None,
            "snapshot_date": row[3].isoformat() if row and row[3] else None,
            "reach_label": "Soma do alcance diário",
        }
    except Exception as erro:
        print(f"[DATABASE] Insights Facebook indisponíveis: {type(erro).__name__}.")
        return {"views": None, "reach": None, "interactions": None, "snapshot_date": None,
                "reach_label": "Alcance"}
    finally:
        if conn:
            conn.close()


def carregar_insights_reels(periodo_dias):
    """Carrega o snapshot mais recente de Reels no workspace e janela selecionados."""
    conn = None
    try:
        conn = get_connection()
        workspace_slug = (
            session.get("workspace_slug") if has_request_context() else None
        ) or os.getenv("DEFAULT_WORKSPACE_SLUG", "pmw-default")
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT SUM(views), SUM(reach), SUM(interactions), MAX(snapshot_date)
                FROM (
                    SELECT DISTINCT ON (m.social_account_id)
                        m.social_account_id, m.views, m.reach, m.interactions, m.snapshot_date
                    FROM instagram_reels_period_snapshots m
                    INNER JOIN social_accounts sa ON sa.id = m.social_account_id
                    INNER JOIN workspaces w ON w.id = sa.workspace_id
                    WHERE w.slug = %s AND sa.platform = 'Instagram'
                      AND COALESCE(sa.is_active, TRUE) = TRUE
                      AND m.snapshot_date >= CURRENT_DATE - INTERVAL '2 days'
                      AND m.period_days = %s
                    ORDER BY m.social_account_id, m.snapshot_date DESC, m.created_at DESC
                ) latest
                """,
                (workspace_slug, int(periodo_dias or 7)),
            )
            row = cur.fetchone()
        return {
            "views": int(row[0]) if row and row[0] is not None else None,
            "reach": int(row[1]) if row and row[1] is not None else None,
            "interactions": int(row[2]) if row and row[2] is not None else None,
            "snapshot_date": row[3].isoformat() if row and row[3] else None,
        }
    except Exception as erro:
        print(f"[DATABASE] Insights de Reels indisponíveis: {type(erro).__name__}.")
        return {"views": None, "reach": None, "interactions": None, "snapshot_date": None}
    finally:
        if conn:
            conn.close()


def carregar_insights_28d():
    """Carrega o snapshot mais recente de 28 dias por conta do workspace."""
    conn = None
    try:
        conn = get_connection()
        workspace_slug = (
            session.get("workspace_slug") if has_request_context() else None
        ) or os.getenv("DEFAULT_WORKSPACE_SLUG", "pmw-default")
        query = """
            SELECT SUM(reach), SUM(views), SUM(interactions), MAX(snapshot_date)
            FROM (
                SELECT DISTINCT ON (m.social_account_id)
                    m.social_account_id, m.reach, m.views, m.interactions, m.snapshot_date
                FROM instagram_insights_28d m
                INNER JOIN social_accounts sa ON sa.id = m.social_account_id
                INNER JOIN workspaces w ON w.id = sa.workspace_id
                WHERE w.slug = %s
                  AND COALESCE(sa.is_active, TRUE) = TRUE
                  AND m.snapshot_date >= CURRENT_DATE - INTERVAL '2 days'
                ORDER BY m.social_account_id, m.snapshot_date DESC, m.created_at DESC
            ) latest
        """
        with conn.cursor() as cur:
            cur.execute(query, (workspace_slug,))
            row = cur.fetchone()
        valores = {
            "reach": int(row[0]) if row and row[0] is not None else None,
            "views": int(row[1]) if row and row[1] is not None else None,
            "interactions": int(row[2]) if row and row[2] is not None else None,
            "snapshot_date": row[3].isoformat() if row and row[3] else None,
        }
        print(
            "[INSIGHTS 28D DEBUG] "
            f"workspace={workspace_slug!r} valores={valores!r}"
        )
        return valores
    except Exception as erro:
        print(
            "[DATABASE] Não foi possível carregar Insights de 28 dias: "
            f"{type(erro).__name__}."
        )
        return {"reach": None, "views": None, "interactions": None, "snapshot_date": None}
    finally:
        if conn:
            conn.close()


def preparar_dados(dados):
    if dados.empty:
        return dados

    dados = dados.copy()
    dados["data"] = pd.to_datetime(dados["data"], errors="coerce")
    dados["plataforma"] = dados["plataforma"].astype(str).str.strip()

    colunas_numericas = [
        "seguidores",
        "alcance",
        "impressoes",
        "engajamento",
        "interacoes",
        "visualizacoes_perfil",
        "cliques_site",
    ]

    for coluna in colunas_numericas:
        if coluna in dados.columns:
            dados[coluna] = pd.to_numeric(
                dados[coluna], errors="coerce"
            )

    dados = dados.dropna(subset=["data", "plataforma"])
    return dados.sort_values("data").reset_index(drop=True)


def dados_demonstrativos():
    """Retorna dados de demonstração somente quando explicitamente habilitados."""
    return pd.DataFrame({
        "data": pd.date_range(start="2026-01-01", periods=7, freq="D"),
        "plataforma": ["Instagram"] * 7,
        "username": ["@demo"] * 7,
        "seguidores": [1200, 1400, 1650, 1900, 2150, 2500, 2900],
        "alcance": [10000, 12500, 14500, 18000, 23000, 28000, 35000],
        "impressoes": [15000, 18000, 22000, 27000, 33000, 40000, 50000],
        "engajamento": [3.5, 4.2, 4.8, 5.2, 5.9, 6.4, 8.1],
        "visualizacoes_perfil": [150, 180, 210, 250, 300, 350, 430],
        "cliques_site": [20, 25, 30, 38, 45, 52, 65],
    })


def calcular_kpis(dados):
    """Calcula KPIs sem apresentar zeros como métricas válidas quando faltam dados da API."""
    if dados.empty:
        return {"seguidores": None, "alcance": None, "engajamento": None,
                "crescimento": None, "score": None}

    dados = dados.copy()
    dados["data"] = pd.to_datetime(dados["data"], errors="coerce")
    dados = dados.sort_values("data")

    for coluna in ("seguidores", "alcance", "engajamento"):
        dados[coluna] = pd.to_numeric(dados[coluna], errors="coerce")

    seguidores = dados["seguidores"].dropna()
    seguidores_atual = float(seguidores.iloc[-1]) if not seguidores.empty else None

    # Alcance zero com histórico de seguidores, mas sem insights disponíveis,
    # não permite distinguir ausência de dados de um zero real. Não o usamos
    # como prova de que a conta não alcançou ninguém.
    alcance_valido = dados.loc[dados["alcance"] > 0, "alcance"]
    alcance_atual = (
        float(dados.iloc[-1]["alcance"])
        if pd.notna(dados.iloc[-1]["alcance"]) and dados.iloc[-1]["alcance"] > 0
        else None
    )

    # Só interpretar engajamento em linhas com alcance positivo; uma taxa
    # sem denominador válido pode inflacionar o KPI e o Score IA.
    dados_validos = dados.loc[
        (dados["alcance"] > 0) & dados["engajamento"].notna()
    ].copy()
    engajamento = dados_validos["engajamento"]
    engajamento_medio = (
        round(float(engajamento.mean()), 2) if not engajamento.empty else None
    )

    crescimento = None
    historico_seguidores = dados[["data", "seguidores"]].dropna(
        subset=["data", "seguidores"]
    ).drop_duplicates(subset=["data"], keep="last").sort_values("data")

    # O KPI de crescimento deve usar o mesmo horizonte temporal de 28 dias
    # dos Insights. A janela é relativa à data mais recente disponível no
    # histórico, não à data do servidor, para evitar comparar períodos sem dados.
    if not historico_seguidores.empty:
        data_fim = historico_seguidores["data"].max()
        data_inicio = data_fim - pd.Timedelta(days=27)
        historico_seguidores = historico_seguidores.loc[
            historico_seguidores["data"].between(data_inicio, data_fim)
        ].sort_values("data")

    # Exigir cobertura real de 28 dias antes de publicar o KPI de crescimento.
    # Dois ou oito dias de dados não representam uma janela completa de 28 dias.
    cobertura_dias = (
        (historico_seguidores["data"].max() - historico_seguidores["data"].min()).days
        if not historico_seguidores.empty else 0
    )
    if (
        historico_seguidores["data"].nunique() >= 2
        and cobertura_dias >= 27
        and float(historico_seguidores["seguidores"].iloc[0]) > 0
    ):
        inicial = float(historico_seguidores["seguidores"].iloc[0])
        final = float(historico_seguidores["seguidores"].iloc[-1])
        crescimento = round(((final - inicial) / inicial) * 100, 2)

    score = None
    if (
        not dados_validos.empty
        and not seguidores.empty
        and not alcance_valido.empty
    ):
        try:
            score = calcular_score(dados_validos)
            if dados_validos["data"].nunique() < 2:
                print("[AI SCORE] Score preliminar: poucos dias com métricas de alcance válidas.")
        except Exception as erro:
            print(f"[AI SCORE ERROR] {type(erro).__name__}")

    return {
        "seguidores": int(seguidores_atual) if seguidores_atual is not None else None,
        "alcance": int(alcance_atual) if alcance_atual is not None else None,
        "engajamento": engajamento_medio,
        "crescimento": crescimento,
        "score": score,
    }


EN_TRANSLATIONS = {
    "Analytics • Métricas • IA": "Analytics • Metrics • AI",
    "Transforme os Seus Dados em Oportunidades de Negócio": "Turn Your Data into Business Opportunities",
    "🔗 Conectar Redes": "🔗 Connect Social Accounts", "💬 Mensagens": "💬 Messages", "💳 Plano": "💳 Plan", "🚪 Logout": "🚪 Log out",
    "Seguidores": "Followers", "Alcance": "Reach", "Alcance diário mais recente": "Most recent daily reach", "Taxa de interação": "Engagement rate",
    "Crescimento": "Growth", "Score IA": "AI Score",
    "📆 Instagram — resumo oficial dos últimos 28 dias": "📆 Instagram — official summary for the last 28 days",
    "📆 Facebook — resumo oficial dos últimos 28 dias": "📆 Facebook — official summary for the last 28 days",
    "Totais agregados oficiais do Instagram. O alcance é único para o período.": "Official aggregated Instagram totals. Reach is unique for the period.",
    "Totais agregados consultados na API oficial da Página do Facebook. Métricas não disponibilizadas pela API permanecem N/D.": "Aggregated totals retrieved from the official Facebook Page API. Metrics unavailable from the API remain N/A.",
    "📊 Instagram — totais oficiais por período": "📊 Instagram — official totals by period",
    "📊 Facebook — métricas por período": "📊 Facebook — metrics by period",
    "Período de análise": "Analysis period", "Últimos 7 dias": "Last 7 days", "Últimos 14 dias": "Last 14 days",
    "Últimos 30 dias": "Last 30 days", "Últimos 60 dias": "Last 60 days",
    "🔎 Selecionar plataforma": "🔎 Select platform", "🤖 Assistente IA": "🤖 AI Assistant",
    "📋 Relatório Executivo IA": "📋 AI Executive Report",
    "Visualizações (28 dias)": "Views (28 days)", "Interações (28 dias)": "Interactions (28 days)",
    "Alcance único (28 dias)": "Unique reach (28 days)", "Views registadas": "Recorded views",
    "Alcance diário acumulado": "Cumulative daily reach", "Interações registadas": "Recorded interactions",
    "Visualizações de Reels": "Reels views", "Alcance de Reels": "Reels reach", "Interações de Reels": "Reels interactions",
    "Sem dados disponíveis": "No data available", "Sem dados": "No data",
    "Visualizações oficiais": "Official views", "Alcance único oficial": "Official unique reach",
    "Interações oficiais": "Official interactions", "Última sincronização:": "Last synced:",
    "Os valores são totais agregados oficiais do Instagram.": "These are official aggregated Instagram totals.",
    "No Facebook, o alcance acumulado de dias não equivale a pessoas únicas no período.": "For Facebook, cumulative daily reach is not the same as unique people for the period.",
    "Selecione Instagram para consultar métricas de Reels.": "Select Instagram to view Reels metrics.",
    "A API pode ter atraso de até 48 horas.": "The API may be delayed by up to 48 hours.",
    "Ainda não existem snapshots oficiais de Reels para este período.": "There are no official Reels snapshots for this period yet.",
    "Aguarde a próxima sincronização automática; os valores não são estimados.": "Wait for the next automatic sync; values are not estimated.",
    "A aguardar dados oficiais da API.": "Waiting for official API data.",
    "Evolução de Seguidores": "Follower Growth", "Data": "Date", "Engajamento": "Engagement",
    "Engajamento (%)": "Engagement (%)", "Previsão de Seguidores": "Follower Forecast",
    "Seguidores previstos": "Predicted followers", "Previsão IA": "AI Forecast",
    "Relatório executivo indisponível.": "Executive report unavailable.",
    "⚠️ Não foi possível gerar o alerta.": "⚠️ Unable to generate the alert.",
    "💡 Não foi possível gerar a recomendação.": "💡 Unable to generate a recommendation.",
    "QUALIDADE E CONFIANÇA": "DATA QUALITY AND CONFIDENCE",
    "A taxa de interação apresentada é agregada para os últimos 28 dias.": "The displayed engagement rate is aggregated for the last 28 days.",
    "Histórico insuficiente: existe apenas um dia de dados.": "Insufficient history: data is available for only one day.",
    "O crescimento histórico não pode ser determinado e a previsão repete o valor mais recente; não deve ser interpretada como tendência.": "Historical growth cannot be determined and the forecast repeats the latest value; it should not be interpreted as a trend.",
    "Amostra reduzida (alcance inferior a 30): interpretar os indicadores como preliminares.": "Small sample (reach below 30): treat the indicators as preliminary.",
    "© 2026 PMW Consultoria & Tecnologia": "© 2026 PMW Consultoria & Tecnologia",
    # Tradução das saídas dinâmicas do motor de IA (alertas, recomendações e relatório).
    "RELATÓRIO EXECUTIVO IA": "AI EXECUTIVE REPORT",
    "Seguidores atuais:": "Current followers:",
    "Alcance mais recente registado:": "Most recently recorded reach:",
    "Maior alcance diário no histórico:": "Highest daily reach in history:",
    "Engajamento médio registado:": "Average recorded engagement:",
    "Crescimento histórico:": "Historical growth:",
    "Score IA:": "AI Score:",
    "Classificação:": "Rating:",
    "Histórico insuficiente": "Insufficient history",
    "histórico diário insuficiente": "insufficient daily history",
    "PREVISÃO IA — 30 DIAS": "AI FORECAST — 30 DAYS",
    "Seguidores estimados:": "Estimated followers:",
    "RECOMENDAÇÃO": "RECOMMENDATION",
    "Engajamento": "Engagement",
    "engajamento": "engagement",
    "Seguidores": "Followers",
    "seguidores": "followers",
    "Alcance": "Reach",
    "alcance": "reach",
    "abaixo da média.": "below average.",
    "acima da média.": "above average.",
    "Crescimento negativo:": "Negative growth:",
    "Crescimento forte:": "Strong growth:",
    "Indicadores estáveis.": "Stable indicators.",
    "Dados insuficientes para análise.": "Insufficient data for analysis.",
    "Ainda não há pelo menos 14 dias distintos com alcance e ": "There are not yet at least 14 distinct days with reach and ",
    "engajamento válidos. Continue a sincronização diária para obter ": "valid engagement. Continue daily syncing to obtain ",
    "um Score IA mais estável antes de ajustar a estratégia.": "a more stable AI Score before adjusting the strategy.",
    "Adicione mais dados históricos ": "Add more historical data ",
    "para gerar recomendações.": "to generate recommendations.",
    "Escalar os conteúdos de melhor desempenho.": "Scale the best-performing content.",
    "Manter a estratégia atual e testar ": "Maintain the current strategy and test ",
    "novos formatos de conteúdo.": "new content formats.",
    "Melhorar engagement através de vídeos, ": "Improve engagement through videos, ",
    "CTAs e conteúdos interativos.": "CTAs, and interactive content.",
    "Rever estratégia, frequência, horários ": "Review strategy, posting frequency, timing ",
    "e segmentação.": "and targeting.",
    "Investigar a queda de seguidores e ": "Investigate the drop in followers and ",
    "identificar conteúdos com baixo desempenho.": "identify underperforming content.",
    "Aumentar CTAs direcionando o público ": "Increase CTAs directing the audience ",
    "para o website.": "to the website.",
    "Score IA não apresentado: existem ": "AI Score not shown: there are ",
    "dias distintos com alcance positivo e taxa válida; são necessários pelo menos 14. ": "distinct days with positive reach and a valid rate; at least 14 are required. ",
    "A taxa de interação apresentada é agregada para os últimos 28 dias.": "The displayed engagement rate is aggregated for the last 28 days.",
    "Histórico insuficiente: existe apenas um dia de dados. ": "Insufficient history: data is available for only one day. ",
    "O crescimento histórico não pode ser determinado e a previsão ": "Historical growth cannot be determined and the forecast ",
    "repete o valor mais recente; não deve ser interpretada como tendência.": "repeats the latest value; it should not be interpreted as a trend.",
    "Amostra reduzida (alcance inferior a 30): interpretar os ": "Small sample (reach below 30): treat the ",
    "indicadores como preliminares.": "indicators as preliminary.",
    "Validação recomendada: engajamento superior a 100%; confirmar ": "Validation recommended: engagement above 100%; confirm ",
    "que interações e alcance usam o mesmo período de referência.": "that interactions and reach use the same reference period.",
    # Complete executive-report vocabulary and labels. Keep these mappings here
    # because the report is assembled from deterministic Portuguese templates.
    "RELATÓRIO EXECUTIVO": "AI EXECUTIVE REPORT",
    "Período analisado:": "Analysis period:",
    "Dias com registos disponíveis:": "Days with available records:",
    "DESEMPENHO DA CONTA": "ACCOUNT PERFORMANCE",
    "Seguidores atuais:": "Current followers:",
    "Alcance do último dia com dados consolidados:": "Reach on the latest day with consolidated data:",
    "Alcance: dados consolidados ainda indisponíveis": "Reach: consolidated data is not yet available",
    "Maior alcance diário no período:": "Highest daily reach in the period:",
    "Maior alcance diário: Dados indisponíveis": "Highest daily reach: Data unavailable",
    "Taxa média de interação:": "Average engagement rate:",
    "Crescimento de seguidores no período:": "Follower growth during the period:",
    "Crescimento de seguidores: A reunir histórico": "Follower growth: Historical data is being collected",
    "ANÁLISE INTELIGENTE": "INTELLIGENT ANALYSIS",
    "Dias válidos para o Score IA:": "Valid days for the AI Score:",
    "mínimo para cálculo:": "minimum required:",
    "referência de estabilidade:": "stability reference:",
    "Score IA indisponível: são necessários pelo menos ": "AI Score unavailable: at least ",
    " dias válidos (actualmente ": " valid days are required (currently ",
    "Nota de maturidade: o Score será apresentado quando existirem pelo menos ": "Maturity note: the Score will be displayed when there are at least ",
    "Nota do Score: são considerados apenas indicadores oficiais disponíveis; métricas ausentes não são pontuadas nem estimadas.": "Score note: only available official indicators are considered; missing metrics are neither scored nor estimated.",
    "Projeção indicativa de seguidores em 30 dias:": "Indicative 30-day follower projection:",
    "Projeção de seguidores: indisponível": "Follower projection: unavailable",
    "RECOMENDAÇÕES PARA A SUA ESTRATÉGIA": "STRATEGIC RECOMMENDATIONS",
    "Análise baseada nos indicadores oficiais disponíveis.": "Analysis based on the available official metrics.",
    "• Alcance: ainda não há valores diários positivos consolidados suficientes para identificar qual conteúdo chegou a mais pessoas.": "• Reach: there are not yet enough consolidated positive daily values to identify which content reached the most people.",
    "• Crescimento: a audiência variou ": "• Growth: the audience changed by ",
    " no período. Reforce conteúdos de descoberta e acompanhe quais publicações atraem novos seguidores.": " during the period. Strengthen discovery content and track which posts attract new followers.",
    "• Crescimento: a audiência variou ": "• Growth: the audience changed by ",
    "Nota: as conclusões refletem apenas os dados oficiais disponíveis para o período indicado. Projeções são estimativas, não garantias.": "Note: conclusions reflect only the official data available for the stated period. Projections are estimates, not guarantees.",
    "Score IA ainda indisponível: existem ": "AI Score is not yet available: there are ",
    " dias distintos com seguidores e taxa de interação válidos; são necessários pelo menos 7.": " distinct days with valid follower and engagement-rate data; at least 7 are required.",
    "A taxa de interação apresentada é agregada para os últimos 28 dias.": "The displayed engagement rate is aggregated for the last 28 days.",
    "Histórico insuficiente: existe apenas um dia de dados.": "Insufficient history: data is available for only one day.",
    "O crescimento histórico não pode ser determinado e a previsão ": "Historical growth cannot be determined and the forecast ",
    "repete o valor mais recente; não deve ser interpretada como tendência.": "repeats the latest value; it should not be interpreted as a trend.",
    "Amostra reduzida (alcance inferior a 30): interpretar os ": "Small sample (reach below 30): treat the ",
    "indicadores como preliminares.": "indicators as preliminary.",
    "actualmente ": "currently ",
    " (mínimo para cálculo:": " (minimum required:",
    "; referência de estabilidade:": "; stability reference:",
    "Nota de maturidade: a pontuação já é calculável; a referência de 14 dias melhora a estabilidade da análise.": "Maturity note: the score is now calculable; the 14-day reference improves the stability of the analysis.",
    "Nota de maturidade: análise baseada em 14 ou mais dias válidos.": "Maturity note: analysis is based on 14 or more valid days.",
    "Score IA indisponível: são necessários pelo menos ": "AI Score unavailable: at least ",
    "Projeção indicativa de seguidores em 30 dias:": "Indicative 30-day follower projection:",
    "Potencial de estabilização em ": "Stabilisation potential at ",
    " seguidores. Recomenda-se reforçar estratégias de aquisição para retomar o crescimento.": " followers. Strengthen acquisition strategies to resume growth.",
    "• Ponto forte: a taxa média de interação é de ": "• Strength: the average engagement rate is ",
    "%, um sinal muito positivo de resposta do público. Preserve os temas e a abordagem que estão a gerar participação; teste variações sem abandonar o que já funciona.": "%, a very positive sign of audience response. Preserve the topics and approach generating participation; test variations without abandoning what already works.",
    "• Envolvimento: a taxa média de interação é de ": "• Engagement: the average engagement rate is ",
    "%. Experimente chamadas à ação claras, perguntas e conteúdos úteis que incentivem comentários, partilhas e guardados.": "%. Try clear calls to action, questions and useful content that encourages comments, shares and saves.",
    "• Alcance: o maior alcance diário observado foi de ": "• Reach: the highest observed daily reach was ",
    ". Identifique a publicação correspondente no Instagram e confirme se foi Reel, carrossel ou imagem antes de repetir o formato.": ". Identify the corresponding Instagram post and confirm whether it was a Reel, carousel or image before repeating the format.",
    "• Conversão em seguidores: a audiência cresceu ": "• Follower conversion: the audience grew by ",
    "%. Mantenha uma frequência consistente e inclua convites relevantes para novos visitantes seguirem a conta.": "%. Maintain a consistent posting frequency and include relevant prompts for new visitors to follow the account.",
    "• Crescimento: não foi registada variação líquida de seguidores no período.": "• Growth: no net change in followers was recorded during the period.",
    " A conta mantém ": " The account currently has ",
    " seguidores.": " followers.",
    " Aproveite o bom envolvimento para incluir convites explícitos para seguir a página e acompanhar a conversão nos próximos dias.": " Use the positive engagement to include explicit prompts to follow the page and monitor conversion over the coming days.",
    "Score IA atual: ": "Current AI Score: ",
    "Ainda estamos a reunir dados para identificar oportunidades para a sua conta.": "We are still collecting data to identify opportunities for your account.",
    "Dados indisponíveis": "Data unavailable",
    "dados indisponíveis": "data unavailable",
    "calculado com ": "calculated with ",
    " dias válidos)": " valid days)",
    "Período disponível na base de dados": "Period available in the database",
    "actualmente": "currently",
    "A reunir histórico": "Collecting historical data",
    "Projeção de seguidores: indisponível": "Follower projection: unavailable",
    "Relatório executivo indisponível.": "Executive report unavailable.",
    "Ainda não existem dados oficiais suficientes para gerar este relatório.": "There is not yet enough official data to generate this report.",
    "Dados insuficientes para análise.": "Insufficient data for analysis.",
    "⚠️ Não foi possível gerar o alerta.": "⚠️ Unable to generate the alert.",
    "💡 Não foi possível gerar a recomendação.": "💡 Unable to generate a recommendation.",
    "O Score será apresentado quando existirem pelo menos ": "The Score will be displayed when there are at least ",
    "dias válidos.": "valid days.",
    "PMW Social Media Dashboard AI - Relatório Executivo": "PMW Social Media Dashboard AI - Executive Report",
    "Maior alcance diário: Dados indisponíveis": "Highest daily reach: Data unavailable",
    "Excelente": "Excellent",
    "Muito Bom": "Very Good",
    "Regular": "Fair",
    "Necessita Atenção": "Needs Attention",
    "Crítico": "Critical",
    "⚪ Histórico insuficiente": "⚪ Insufficient history",
    "A taxa média de interação": "The average engagement rate",
    "A audiência": "The audience",
    "A conta mantém": "The account currently has",
    # Mixed-language fragments already emitted by the previous partial translator.
    "Reach: dados consolidados ainda indisponíveis": "Reach: consolidated data is not yet available",
    "Maior reach diário: Dados indisponíveis": "Highest daily reach: Data unavailable",
    "Growth de followers no período:": "Follower growth during the period:",
    "Taxa média de interação: Dados indisponíveis": "Average engagement rate: Data unavailable",
    "Growth de followers": "Follower growth",
    "Maior reach diário": "Highest daily reach"
}
def traduzir_texto(valor):
    if not isinstance(valor, str):
        return valor
    for origem, destino in sorted(EN_TRANSLATIONS.items(), key=lambda item: len(item[0]), reverse=True):
        valor = valor.replace(origem, destino)
    # "Data" is a Portuguese chart label (date), but "Data unavailable" is
    # already valid English. Restore this phrase after generic substitutions.
    valor = valor.replace("Date unavailable", "Data unavailable")
    return valor

def traduzir_saida(valor, idioma):
    if idioma != "en":
        return valor
    if isinstance(valor, str):
        return traduzir_texto(valor)
    if isinstance(valor, (list, tuple)):
        convertido = [traduzir_saida(item, idioma) for item in valor]
        return tuple(convertido) if isinstance(valor, tuple) else convertido
    if isinstance(valor, dict):
        return {chave: traduzir_saida(item, idioma) for chave, item in valor.items()}
    if hasattr(valor, "children"):
        try:
            valor.children = traduzir_saida(valor.children, idioma)
            if hasattr(valor, "options") and valor.options:
                valor.options = traduzir_saida(valor.options, idioma)
        except Exception:
            pass
        return valor
    if hasattr(valor, "update_layout") and hasattr(valor, "layout"):
        try:
            if getattr(valor.layout.title, "text", None):
                valor.update_layout(title=traduzir_texto(valor.layout.title.text))
            for eixo in ("xaxis", "yaxis"):
                eixo_titulo = getattr(getattr(valor.layout, eixo), "title", None)
                if eixo_titulo and getattr(eixo_titulo, "text", None):
                    valor.update_layout(**{f"{eixo}.title.text": traduzir_texto(eixo_titulo.text)})
            for anotacao in getattr(valor.layout, "annotations", []) or []:
                if getattr(anotacao, "text", None):
                    anotacao.text = traduzir_texto(anotacao.text)
        except Exception:
            pass
        return valor
    return valor


def numero(valor):
    if valor is None or pd.isna(valor):
        return "N/D"
    try:
        return f"{float(valor):,.0f}"
    except (TypeError, ValueError):
        return "N/D"


def percentual(valor):
    if valor is None or pd.isna(valor):
        return "N/D"
    try:
        return f"{float(valor):.2f}%"
    except (TypeError, ValueError):
        return "N/D"


def criar_kpi(valor, titulo, cor, identificador, label_id=None):
    return html.Div(
        [
            html.H2(
                str(valor),
                id=identificador,
                style={
                    "color": cor,
                    "fontSize": "clamp(22px, 3vw, 30px)",
                    "fontWeight": "700",
                    "margin": "0 0 8px 0",
                    "overflowWrap": "anywhere",
                },
            ),
            html.P(
                titulo,
                **({"id": label_id} if label_id is not None else {}),
                style={
                    "color": COLORS["text"],
                    "fontSize": "14px",
                    "margin": "0",
                },
            ),
        ],
        style={
            "background": COLORS["card_kpi"],
            "padding": "22px 12px",
            "borderRadius": "16px",
            "width": "100%",
            "minWidth": "0",
            "boxSizing": "border-box",
            "textAlign": "center",
            "border": "1px solid rgba(148,163,184,0.10)",
            "boxShadow": "0 5px 18px rgba(0,0,0,0.22)",
        },
    )


def configurar_grafico(fig):
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=COLORS["card"],
        plot_bgcolor=COLORS["card"],
        font={"family": "Arial", "color": COLORS["text"]},
        margin={"l": 45, "r": 20, "t": 70, "b": 45},
        hovermode="x unified",
    )
    fig.update_xaxes(showgrid=False, automargin=True)
    fig.update_yaxes(gridcolor="rgba(148,163,184,0.12)", automargin=True)
    return fig


def grafico_sem_dados(titulo):
    fig = px.scatter(title=titulo)
    fig.add_annotation(
        text="Sem dados disponíveis",
        x=0.5,
        y=0.5,
        xref="paper",
        yref="paper",
        showarrow=False,
        font={"color": COLORS["muted"], "size": 16},
    )
    return configurar_grafico(fig)


plataformas = ["Instagram"]
kpis_iniciais = calcular_kpis(pd.DataFrame())

app.layout = html.Div(
    [
        html.Div(
            [
                # Marca compacta à esquerda: logótipo, nome e slogan legíveis.
                html.Div(
                    [
                        html.Img(
                            src="/logo.png",
                            alt="Logótipo PMW Consultoria",
                            style={
                                "width": "58px", "height": "58px",
                                "objectFit": "cover", "objectPosition": "center",
                                "borderRadius": "10px", "background": "white",
                                "padding": "0", "flex": "0 0 58px",
                            },
                        ),
                        html.Div(
                            [
                                html.Div(
                                    "PMW Dashboard AI",
                                    style={
                                        "fontSize": "15px", "fontWeight": "700",
                                        "color": "white", "lineHeight": "1.25",
                                    },
                                ),
                                html.Div(
                                    "Analytics • Métricas • IA",
                                    id="marca-subtitulo",
                                    style={
                                        "fontSize": "11px", "fontWeight": "600",
                                        "color": COLORS["muted"], "marginTop": "3px",
                                    },
                                ),
                                html.Div(
                                    "Transforme os Seus Dados em Oportunidades de Negócio",
                                    id="marca-slogan",
                                    style={
                                        "fontSize": "11px", "lineHeight": "1.35",
                                        "fontWeight": "600", "color": COLORS["primary"],
                                        "maxWidth": "250px", "marginTop": "4px",
                                    },
                                ),
                            ],
                            style={"display": "flex", "flexDirection": "column", "minWidth": "0"},
                        ),
                    ],
                    style={
                        "display": "flex", "alignItems": "center", "gap": "12px",
                        "flex": "1 1 250px", "minWidth": "220px",
                    },
                ),
                # Título principal à direita da marca.
                html.H1(
                    "PMW Dashboard",
                    id="titulo-dashboard",
                    style={
                        "fontSize": "clamp(21px, 2.5vw, 30px)",
                        "textAlign": "right", "margin": "0",
                        "color": "white", "flex": "0 1 auto",
                    },
                ),
                html.Div(
                    [
                        html.Div(
                            [
                                html.Small("COMUNICAÇÃO", style={"color": COLORS["muted"], "fontSize": "10px", "fontWeight": "800", "letterSpacing": "0.08em"}),
                                html.Div(
                                    [
                                        html.A(
                                            "💬 Centro de Comunicação", id="botao-comunicacao", href="/comunicacao",
                                            title="Abrir a área central de comunicação",
                                            style={"display": "inline-block", "padding": "9px 14px", "borderRadius": "9px", "background": "#0f766e", "color": "white", "textDecoration": "none", "fontWeight": "700", "fontSize": "13px"},
                                        ),
                                    ],
                                    style={"display": "flex", "alignItems": "stretch", "gap": "8px", "flexWrap": "wrap"},
                                ),
                            ],
                            style={"display": "flex", "flexDirection": "column", "gap": "7px", "padding": "10px", "border": "1px solid #263449", "borderRadius": "12px", "background": "#0b1425", "minWidth": "0"},
                        ),
                        html.Div(
                            [
                                html.Small("GESTÃO E ANÁLISE", style={"color": COLORS["muted"], "fontSize": "10px", "fontWeight": "800", "letterSpacing": "0.08em"}),
                                html.Div(
                                    [
                                        html.A(
                                            "📊 WhatsApp Analytics", id="botao-whatsapp-analytics", href="/whatsapp/analytics",
                                            title="Consultar métricas reais de atendimento WhatsApp",
                                            style={"display": "inline-block", "padding": "9px 14px", "borderRadius": "9px", "background": "#1d4ed8", "color": "white", "textDecoration": "none", "fontWeight": "700", "fontSize": "13px"},
                                        ),
                                        html.A(
                                            "🔗 Conectar Redes", id="botao-conectar", href="/account#social-connections",
                                            style={"display": "inline-block", "padding": "9px 14px", "borderRadius": "9px", "background": "#a855f7", "color": "white", "textDecoration": "none", "fontWeight": "700", "fontSize": "13px"},
                                        ),
                                    ],
                                    style={"display": "flex", "alignItems": "center", "gap": "8px", "flexWrap": "wrap"},
                                ),
                            ],
                            style={"display": "flex", "flexDirection": "column", "gap": "7px", "padding": "10px", "border": "1px solid #263449", "borderRadius": "12px", "background": "#0b1425", "minWidth": "0"},
                        ),
                        html.Div(
                            [
                                html.Small("GESTÃO DA CONTA", style={"color": COLORS["muted"], "fontSize": "10px", "fontWeight": "800", "letterSpacing": "0.08em"}),
                                html.Div(
                                    [
                                        html.A(
                                            "💳 Plano", id="botao-plano", href="/billing",
                                            style={"display": "inline-block", "padding": "9px 14px", "borderRadius": "9px", "background": COLORS["primary"], "color": COLORS["background"], "textDecoration": "none", "fontWeight": "700", "fontSize": "13px"},
                                        ),
                                        html.A(
                                            "🏢 Gestão da Organização", id="botao-organizacao", href="/organization",
                                            title="Consultar organização, workspaces e membros conforme as permissões",
                                            style={"display": "inline-block", "padding": "9px 14px", "borderRadius": "9px", "background": "#334155", "color": "white", "textDecoration": "none", "fontWeight": "700", "fontSize": "13px"},
                                        ),
                                        html.Div(
                                            [
                                                html.Label("Idioma / Language", htmlFor="idioma", style={"color": COLORS["muted"], "fontSize": "11px", "display": "block", "marginBottom": "3px"}),
                                                dcc.Dropdown(
                                                    id="idioma",
                                                    options=[{"label": "Português", "value": "pt"}, {"label": "English", "value": "en"}],
                                                    value="pt", clearable=False, searchable=False,
                                                    persistence=True, persistence_type="session",
                                                    style={"color": "#111827", "minWidth": "125px"},
                                                ),
                                            ],
                                            style={"minWidth": "125px"},
                                        ),
                                        html.A(
                                            "🚪 Logout", id="botao-logout", href="/logout",
                                            style={"display": "inline-block", "padding": "9px 14px", "borderRadius": "9px", "background": COLORS["danger"], "color": "white", "textDecoration": "none", "fontWeight": "700", "fontSize": "13px"},
                                        ),
                                    ],
                                    style={"display": "flex", "alignItems": "flex-end", "gap": "8px", "flexWrap": "wrap"},
                                ),
                            ],
                            style={"display": "flex", "flexDirection": "column", "gap": "7px", "padding": "10px", "border": "1px solid #263449", "borderRadius": "12px", "background": "#0b1425", "minWidth": "0"},
                        ),
                    ],
                    style={
                        "display": "grid",
                        "gridTemplateColumns": "repeat(auto-fit, minmax(min(100%, 320px), 1fr))",
                        "alignItems": "stretch", "gap": "10px",
                        "width": "100%", "minWidth": "0",
                    },
                ),
            ],
            style={
                "display": "flex", "alignItems": "center",
                "justifyContent": "space-between", "gap": "18px",
                "flexWrap": "wrap", "marginBottom": "25px",
                "width": "100%",
            },
        ),

        html.Div(
            [
                criar_kpi(numero(kpis_iniciais["seguidores"]), "Seguidores", COLORS["primary"], "kpi-seguidores", "label-seguidores"),
                criar_kpi(numero(kpis_iniciais["alcance"]), "Alcance diário mais recente", COLORS["success"], "kpi-alcance", "label-alcance"),
                criar_kpi(percentual(kpis_iniciais["engajamento"]), "Taxa de interação (28 dias)", COLORS["warning"], "kpi-engajamento", "label-engajamento"),
                criar_kpi(percentual(kpis_iniciais["crescimento"]), "Crescimento", COLORS["purple"], "kpi-crescimento", "label-crescimento"),
                criar_kpi(f'{kpis_iniciais["score"]}/100' if kpis_iniciais["score"] is not None else "N/D", "Score IA*", COLORS["danger"], "kpi-score", "label-score"),
            ],
            style={
                "display": "grid",
                "gridTemplateColumns": "repeat(auto-fit, minmax(180px, 1fr))",
                "gap": "15px",
                "width": "100%",
                "marginBottom": "8px",
            },
        ),
        html.P(
            id="nota-referencia-kpis",
            children="As datas de referência dos indicadores serão apresentadas após a sincronização.",
            style={"color": COLORS["muted"], "fontSize": "12px", "margin": "0 0 20px"},
        ),

        html.Div(
            [
                html.H3("📆 Instagram — resumo oficial dos últimos 28 dias", id="titulo-28d",
                        style={"color": "white", "margin": "0 0 12px"}),
                html.P(
                    "Totais agregados devolvidos pela API. O alcance deste bloco é único para o período e não deve ser substituído pela soma do alcance diário.",
                    id="descricao-28d", style={"color": COLORS["muted"], "margin": "0 0 16px"},
                ),
                html.Div(
                    id="kpis-28d",
                    children=[
                        criar_kpi("N/D", "Alcance único (28 dias)", COLORS["success"], "kpi-alcance-28d"),
                        criar_kpi("N/D", "Visualizações (28 dias)", COLORS["primary"], "kpi-views-28d"),
                        criar_kpi("N/D", "Interações (28 dias)", COLORS["warning"], "kpi-interacoes-28d"),
                    ],
                    style={"display": "grid", "gridTemplateColumns": "repeat(auto-fit, minmax(180px, 1fr))",
                           "gap": "15px", "width": "100%"},
                ),
            ],
            style={"background": COLORS["card"], "padding": "20px", "borderRadius": "16px",
                   "marginBottom": "20px", "border": "1px solid rgba(148,163,184,0.10)"},
        ),

        html.Div(
            [
                html.H3("📊 Instagram — totais oficiais por período", id="titulo-periodo", style={"color": "white", "margin": "0 0 12px"}),
                html.P(
                    "Valores agregados consultados na API oficial para a janela selecionada. Não são somas de snapshots diários; se a API não devolver um total válido, o cartão mostra N/D.",
                    id="descricao-periodo", style={"color": COLORS["muted"], "margin": "0 0 14px"},
                ),
                html.Label("Período de análise", id="label-periodo", style={"color": COLORS["text"], "fontWeight": "600", "display": "block", "marginBottom": "8px"}),
                dcc.Dropdown(
                    id="periodo-insights",
                    options=[
                        {"label": "Últimos 7 dias", "value": 7},
                        {"label": "Últimos 14 dias", "value": 14},
                        {"label": "Últimos 30 dias", "value": 30},
                        {"label": "Últimos 60 dias", "value": 60},
                    ],
                    value=7,
                    clearable=False,
                    searchable=False,
                    style={"color": "#111827", "maxWidth": "320px", "marginBottom": "16px"},
                ),
                html.Div(
                    id="kpis-periodo",
                    children=[
                        criar_kpi("N/D", "Views registadas", COLORS["primary"], "periodo-views"),
                        criar_kpi("N/D", "Alcance diário acumulado", COLORS["success"], "periodo-reach"),
                        criar_kpi("N/D", "Interações registadas", COLORS["warning"], "periodo-interacoes"),
                    ],
                    style={"display": "grid", "gridTemplateColumns": "repeat(auto-fit, minmax(180px, 1fr))", "gap": "15px", "width": "100%"},
                ),
                html.P(id="nota-periodo", children="Selecione um período para consultar o histórico disponível.", style={"color": COLORS["muted"], "margin": "12px 0 0"}),
            ],
            style={"background": COLORS["card"], "padding": "20px", "borderRadius": "16px", "marginBottom": "20px", "border": "1px solid rgba(148,163,184,0.10)"},
        ),

        html.Div(
            [
                html.H3("🎬 Instagram Reels — métricas específicas", id="titulo-reels", style={"color": "white", "margin": "0 0 12px"}),
                html.P(
                    "Este bloco fica separado das métricas gerais da conta e consulta o breakdown oficial da API por tipo de conteúdo (REELS). Se a API ou as permissões não disponibilizarem esse breakdown, os valores permanecem N/D; não são copiados nem inferidos a partir dos totais gerais.",
                    id="descricao-reels", style={"color": COLORS["muted"], "margin": "0 0 16px"},
                ),
                html.Div(id="kpis-reels", children=[
                    criar_kpi("N/D", "Visualizações de Reels", COLORS["primary"], "reels-views"),
                    criar_kpi("N/D", "Alcance de Reels", COLORS["success"], "reels-reach"),
                    criar_kpi("N/D", "Interações de Reels", COLORS["warning"], "reels-interactions"),
                ], style={"display": "grid", "gridTemplateColumns": "repeat(auto-fit, minmax(180px, 1fr))", "gap": "15px", "width": "100%"}),
                html.P(id="nota-reels", children="A aguardar dados oficiais da API.", style={"color": COLORS["muted"], "margin": "12px 0 0"}),
                html.P("Os valores abaixo são totais oficiais de Reels para a janela selecionada; não são a soma dos valores vitalícios de cada vídeo.", id="nota-explicativa-reels", style={"color": COLORS["muted"], "margin": "12px 0 0"}),
            ],
            id="secao-reels",
            style={"background": COLORS["card"], "padding": "20px", "borderRadius": "16px", "marginBottom": "20px", "border": "1px solid rgba(148,163,184,0.10)"},
        ),

        html.Div(
            [
                html.Label(
                    "🔎 Selecionar plataforma",
                    id="label-plataforma",
                    style={
                        "color": COLORS["text"],
                        "fontWeight": "600",
                        "display": "block",
                        "marginBottom": "8px",
                    },
                ),
                dcc.Dropdown(
                    id="plataforma",
                    options=[{"label": p, "value": p} for p in plataformas],
                    value=plataformas[0],
                    clearable=False,
                    searchable=True,
                ),
            ],
            style={
                "background": COLORS["card"],
                "padding": "20px",
                "borderRadius": "16px",
                "marginBottom": "20px",
                "border": "1px solid rgba(148,163,184,0.10)",
            },
        ),

        html.Div(
            [
                html.H2("🤖 Assistente IA", id="titulo-assistente", style={"color": COLORS["primary"], "marginTop": "0"}),
                html.Div(id="alerta-ia", style={"color": "#facc15", "whiteSpace": "pre-wrap", "lineHeight": "1.7"}),
                html.Div(id="recomendacao-ia", style={"color": COLORS["success"], "whiteSpace": "pre-wrap", "lineHeight": "1.7", "marginTop": "10px"}),
            ],
            style={
                "background": "#172554",
                "padding": "22px",
                "borderRadius": "16px",
                "marginBottom": "20px",
                "border": "1px solid rgba(56,189,248,0.15)",
            },
        ),

        html.Div(
            [
                html.H2("📋 Relatório Executivo IA", id="titulo-relatorio", style={"marginTop": "0", "color": "white"}),
                html.Pre(
                    id="relatorio-ia",
                    style={
                        "whiteSpace": "pre-wrap",
                        "overflowWrap": "anywhere",
                        "color": "#e2e8f0",
                        "fontFamily": "Arial, sans-serif",
                        "fontSize": "14px",
                        "lineHeight": "1.6",
                        "margin": "0",
                    },
                ),
                html.Div(
                    [
                        html.Button(
                            "⬇️ Descarregar relatório PDF / Download PDF",
                            id="botao-download-relatorio",
                            n_clicks=0,
                            style={
                                "background": COLORS["primary"], "color": "#06111f",
                                "border": "0", "borderRadius": "9px", "padding": "11px 16px",
                                "fontWeight": "700", "cursor": "pointer", "marginTop": "18px",
                            },
                        ),
                        dcc.Download(id="download-relatorio"),
                    ],
                    style={"display": "flex", "justifyContent": "flex-start"},
                ),
            ],
            style={
                "background": COLORS["card"],
                "padding": "22px",
                "borderRadius": "16px",
                "marginBottom": "20px",
            },
        ),

        html.Div(
            [
                html.Div(dcc.Graph(id="grafico_seguidores", config={"responsive": True, "displaylogo": False}, style={"height": "380px"})),
                html.Div(dcc.Graph(id="grafico_alcance", config={"responsive": True, "displaylogo": False}, style={"height": "380px"})),
                html.Div(dcc.Graph(id="grafico_engajamento", config={"responsive": True, "displaylogo": False}, style={"height": "380px"})),
                html.Div(dcc.Graph(id="grafico_previsao", config={"responsive": True, "displaylogo": False}, style={"height": "380px"})),
            ],
            style={
                "display": "grid",
                "gridTemplateColumns": "repeat(auto-fit, minmax(400px, 1fr))",
                "gap": "20px",
                "width": "100%",
            },
        ),

        html.Hr(style={"borderColor": COLORS["border"], "marginTop": "35px"}),
        html.P(
            "© 2026 PMW Consultoria & Tecnologia",
            id="rodape-dashboard",
            style={"textAlign": "center", "color": COLORS["muted"], "fontSize": "13px", "padding": "15px"},
        ),
    ],
    style={
        "backgroundColor": COLORS["background"],
        "minHeight": "100vh",
        "width": "100%",
        "boxSizing": "border-box",
        "padding": "clamp(12px, 2vw, 28px)",
        "fontFamily": "Arial, sans-serif",
        "overflowX": "hidden",
    },
)


@app.callback(
    Output("download-relatorio", "data"),
    Input("botao-download-relatorio", "n_clicks"),
    State("relatorio-ia", "children"),
    State("idioma", "value"),
    State("plataforma", "value"),
    prevent_initial_call=True,
)
def descarregar_relatorio_pdf(n_clicks, relatorio, idioma="pt", plataforma="Instagram"):
    if not n_clicks or not relatorio:
        return None

    from datetime import datetime
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, HRFlowable, KeepTogether
    )

    memoria = io.BytesIO()
    documento = SimpleDocTemplate(
        memoria, pagesize=A4, rightMargin=20 * mm, leftMargin=20 * mm,
        topMargin=18 * mm, bottomMargin=18 * mm,
        title=(
            "PMW Social Media Dashboard AI - Executive Report"
            if idioma == "en"
            else "PMW Social Media Dashboard AI - Relatório Executivo"
        ),
        author="PMW Consultoria & Tecnologia",
    )
    estilos = getSampleStyleSheet()
    azul = colors.HexColor("#123B5D")
    azul_claro = colors.HexColor("#EAF3F8")
    verde = colors.HexColor("#16794B")
    cinza = colors.HexColor("#64748B")
    titulo = ParagraphStyle(
        "PMWTitle", parent=estilos["Title"], fontName="Helvetica-Bold",
        fontSize=20, leading=24, textColor=azul,
        alignment=TA_LEFT, spaceAfter=4,
    )
    subtitulo = ParagraphStyle(
        "PMWSubtitle", parent=estilos["Normal"], fontName="Helvetica",
        fontSize=10, leading=14, textColor=cinza, spaceAfter=12,
    )
    secao = ParagraphStyle(
        "PMWSection", parent=estilos["Heading2"], fontName="Helvetica-Bold",
        fontSize=11, leading=15, textColor=azul, spaceBefore=10, spaceAfter=5,
    )
    corpo = ParagraphStyle(
        "PMWBody", parent=estilos["BodyText"], fontName="Helvetica",
        fontSize=9, leading=13, textColor=colors.HexColor("#172033"),
        spaceAfter=5, wordWrap="LTR",
    )
    destaque = ParagraphStyle(
        "PMWHighlight", parent=corpo, fontName="Helvetica-Bold",
        fontSize=10, leading=14, textColor=verde, backColor=azul_claro,
        borderPadding=6, spaceBefore=2, spaceAfter=7,
    )
    nota = ParagraphStyle(
        "PMWNote", parent=corpo, fontSize=8, leading=11,
        textColor=cinza, spaceBefore=6,
    )

    data_emissao = datetime.now().strftime("%d/%m/%Y")
    nome_plataforma = str(plataforma or "Redes sociais")
    elementos = [
        Paragraph("PMW SOCIAL MEDIA DASHBOARD AI", titulo),
        Paragraph(
            ("Relatório executivo" if idioma != "en" else "Executive report")
            + f" · {escape(nome_plataforma)} · "
            + (f"Emitido em {data_emissao}" if idioma != "en" else f"Issued {data_emissao}"),
            subtitulo,
        ),
        HRFlowable(width="100%", thickness=1, color=colors.HexColor("#CBD5E1"), spaceAfter=10),
    ]

    secoes = {
        "DESEMPENHO DA CONTA",
        "ANÁLISE INTELIGENTE",
        "RECOMENDAÇÕES PARA A SUA ESTRATÉGIA",
        "PREVISÃO IA — 30 DIAS",
        "RECOMENDAÇÃO",
        "ACCOUNT PERFORMANCE",
        "INTELLIGENT ANALYSIS",
        "STRATEGIC RECOMMENDATIONS",
        "AI FORECAST — 30 DAYS",
        "RECOMMENDATION",
        "DATA QUALITY AND CONFIDENCE",
    }
    linhas = str(relatorio).splitlines()
    for linha in linhas:
        texto = linha.strip()
        if not texto or texto in {"RELATÓRIO EXECUTIVO", "RELATÓRIO EXECUTIVO IA", "AI EXECUTIVE REPORT"}:
            continue
        if set(texto) == {"="}:
            continue
        if texto in secoes:
            elementos.append(Spacer(1, 5))
            elementos.append(KeepTogether([
                Paragraph(escape(texto), secao),
                HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#D7E0E8"), spaceAfter=7),
            ]))
            continue
        if texto.startswith(("Nota:", "Note:")):
            elementos.append(Paragraph(escape(texto), nota))
        elif texto.startswith(("• ", "- ")):
            elementos.append(Paragraph("&#8226;&nbsp;" + escape(texto[2:]), corpo))
        elif any(texto.startswith(prefixo) for prefixo in (
            "Seguidores atuais:", "Alcance do último dia com dados consolidados:",
            "Maior alcance diário no período:", "Taxa média de interação:",
            "Score IA:", "Score IA preliminar:", "Crescimento de seguidores no período:",
            "Current followers:", "Reach on the latest day with consolidated data:",
            "Highest daily reach in the period:", "Average engagement rate:",
            "AI Score:", "Follower growth during the period:",
        )):
            if ":" in texto:
                rotulo, valor = texto.split(":", 1)
                conteudo = f"<b>{escape(rotulo)}:</b>{escape(valor)}"
            else:
                conteudo = escape(texto)
            elementos.append(Paragraph(conteudo, destaque))
        else:
            elementos.append(Paragraph(escape(texto), corpo))

    elementos.append(Spacer(1, 12))
    elementos.append(HRFlowable(width="100%", thickness=0.7, color=colors.HexColor("#CBD5E1")))
    elementos.append(Spacer(1, 6))
    elementos.append(Paragraph("PMW Consultoria &amp; Tecnologia", nota))
    documento.build(elementos)
    memoria.seek(0)
    nome_ficheiro = "".join(
        ch.lower() if ch.isalnum() else "-" for ch in nome_plataforma
    ).strip("-") or "redes-sociais"
    prefixo_ficheiro = "pmw-ai-executive-report" if idioma == "en" else "pmw-relatorio-executivo"
    return dcc.send_bytes(
        memoria.getvalue(),
        filename=f"{prefixo_ficheiro}-{nome_ficheiro}.pdf",
        type="application/pdf",
    )


@app.callback(
    [
        Output("marca-subtitulo", "children"),
        Output("marca-slogan", "children"),
        Output("titulo-dashboard", "children"),
        Output("botao-conectar", "children"),
        Output("botao-plano", "children"),
        Output("botao-logout", "children"),
        Output("label-seguidores", "children"),
        Output("label-alcance", "children"),
        Output("label-engajamento", "children"),
        Output("label-crescimento", "children"),
        Output("label-score", "children"),
        Output("label-periodo", "children"),
        Output("label-plataforma", "children"),
        Output("titulo-assistente", "children"),
        Output("titulo-relatorio", "children"),
        Output("nota-explicativa-reels", "children"),
        Output("rodape-dashboard", "children"),
        Output("periodo-insights", "options"),
        Output("kpis-28d", "children"),
        Output("titulo-28d", "children"),
        Output("descricao-28d", "children"),
        Output("titulo-periodo", "children"),
        Output("descricao-periodo", "children"),
        Output("titulo-reels", "children"),
        Output("descricao-reels", "children"),
        Output("secao-reels", "style"),
        Output("kpis-periodo", "children"),
        Output("nota-periodo", "children"),
        Output("kpis-reels", "children"),
        Output("nota-reels", "children"),
        Output("plataforma", "options"),
        Output("plataforma", "value"),
        Output("kpi-seguidores", "children"),
        Output("kpi-alcance", "children"),
        Output("kpi-engajamento", "children"),
        Output("kpi-crescimento", "children"),
        Output("kpi-score", "children"),
        Output("nota-referencia-kpis", "children"),
        Output("alerta-ia", "children"),
        Output("recomendacao-ia", "children"),
        Output("relatorio-ia", "children"),
        Output("grafico_seguidores", "figure"),
        Output("grafico_alcance", "figure"),
        Output("grafico_engajamento", "figure"),
        Output("grafico_previsao", "figure"),
    ],
    [Input("plataforma", "value"), Input("periodo-insights", "value"), Input("idioma", "value")],
)
def atualizar(plataforma, periodo_insights, idioma="pt"):
    workspace_dados = preparar_dados(carregar_dados())

    if workspace_dados.empty and os.getenv("ALLOW_DEMO_DATA", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }:
        print("[INFO] Nenhum dado encontrado no workspace atual. A utilizar dados demonstrativos.")
        workspace_dados = dados_demonstrativos()

    plataformas_atuais = sorted(
        workspace_dados["plataforma"].dropna().astype(str).unique().tolist()
    ) if "plataforma" in workspace_dados.columns else []

    if not plataformas_atuais:
        plataformas_atuais = ["Instagram"]

    plataforma_atual = str(plataforma) if plataforma in plataformas_atuais else plataformas_atuais[0]
    dados = workspace_dados[workspace_dados["plataforma"].astype(str) == plataforma_atual].copy()
    dados = dados.sort_values("data")

    # Totais oficiais agregados por janela, separados dos registos diários.
    dias_periodo = int(periodo_insights or 7)
    is_instagram = plataforma_atual.lower().startswith("instagram")
    is_facebook = plataforma_atual.lower().startswith("facebook")
    historico_periodos_instagram = (
        {dias: carregar_insights_periodo(dias) for dias in (7, 14, 30, 60)}
        if is_instagram else {}
    )
    snapshot_periodo = (
        historico_periodos_instagram.get(dias_periodo, {"reach": None, "views": None, "interactions": None, "snapshot_date": None})
        if is_instagram
        else carregar_insights_facebook(dias_periodo) if is_facebook
        else {"reach": None, "views": None, "interactions": None, "snapshot_date": None, "reach_label": "Alcance"}
    )
    graficos_periodo_instagram = (
        (
            grafico_periodos_instagram(
                historico_periodos_instagram, "reach",
                "📊 Alcance oficial por período — Instagram", "Contas alcançadas",
            ),
            grafico_periodos_instagram(
                historico_periodos_instagram, "interactions",
                "💬 Taxa de interação oficial por período — Instagram", "Taxa de interação (%)",
                taxa=True,
            ),
        )
        if is_instagram else (None, None)
    )
    titulo_28d = "📆 Instagram — resumo oficial dos últimos 28 dias" if is_instagram else "📆 Facebook — resumo oficial dos últimos 28 dias"
    descricao_28d = "Totais agregados oficiais do Instagram. O alcance é único para o período." if is_instagram else "Totais agregados consultados na API oficial da Página do Facebook. Métricas não disponibilizadas pela API permanecem N/D."
    titulo_periodo = "📊 Instagram — totais oficiais por período" if is_instagram else "📊 Facebook — métricas por período"
    descricao_periodo = "Valores agregados consultados na API oficial; não são somas de snapshots diários." if is_instagram else "Valores reais da API do Facebook. Para janelas diferentes de 28 dias, os valores disponíveis são agregados dos registos diários; o alcance acumulado não representa pessoas únicas no período."
    titulo_reels = "🎬 Instagram Reels — métricas específicas"
    descricao_reels = "Este bloco consulta métricas oficiais de Reels do Instagram. Valores indisponíveis na API permanecem N/D."
    estilo_reels = {
        "display": "block" if is_instagram else "none",
        "background": COLORS["card"],
        "padding": "20px",
        "borderRadius": "16px",
        "marginBottom": "20px",
        "border": "1px solid rgba(148,163,184,0.10)",
    }
    def fmt_periodo(value):
        return numero(value) if value is not None else "N/D"
    cards_historico = [
        criar_kpi(fmt_periodo(snapshot_periodo["views"]), f"Visualizações oficiais ({dias_periodo} dias)", COLORS["primary"], "periodo-views"),
        criar_kpi(fmt_periodo(snapshot_periodo["reach"]), f"{snapshot_periodo.get('reach_label', 'Alcance único oficial')} ({dias_periodo} dias)", COLORS["success"], "periodo-reach"),
        criar_kpi(fmt_periodo(snapshot_periodo["interactions"]), f"Interações oficiais ({dias_periodo} dias)", COLORS["warning"], "periodo-interacoes"),
    ]
    if snapshot_periodo["snapshot_date"]:
        nota_historico = (
            f"Totais agregados da API oficial para a janela de {dias_periodo} dias. "
            f"Última sincronização: {snapshot_periodo['snapshot_date']}. "
            + ("Os valores são totais agregados oficiais do Instagram." if is_instagram else "No Facebook, o alcance acumulado de dias não equivale a pessoas únicas no período.")
        )
    else:
        nota_historico = (
            f"A API ainda não devolveu totais válidos para a janela de {dias_periodo} dias. "
            + ("Confirme a permissão read_insights da aplicação Meta e consulte os logs de sincronização." if is_facebook else "Os valores permanecem N/D até à próxima sincronização; não são estimados.")
        )

    reels = carregar_insights_reels(dias_periodo) if plataforma_atual == "Instagram" else {
        "views": None, "reach": None, "interactions": None, "snapshot_date": None
    }
    reels_cards = [
        criar_kpi(numero(reels["views"]), f"Visualizações de Reels ({dias_periodo} dias)", COLORS["primary"], "reels-views"),
        criar_kpi(numero(reels["reach"]), f"Alcance de Reels ({dias_periodo} dias)", COLORS["success"], "reels-reach"),
        criar_kpi(numero(reels["interactions"]), f"Interações de Reels ({dias_periodo} dias)", COLORS["warning"], "reels-interactions"),
    ]
    if plataforma_atual != "Instagram":
        reels_note = "Selecione Instagram para consultar métricas de Reels."
    elif reels["snapshot_date"]:
        reels_note = (
            f"Dados oficiais da API por tipo de conteúdo (REELS), janela de {dias_periodo} dias. "
            f"Última sincronização: {reels['snapshot_date']}. A API pode ter atraso de até 48 horas."
        )
    else:
        reels_note = (
            "Ainda não existem snapshots oficiais de Reels para este período. "
            "Aguarde a próxima sincronização automática; os valores não são estimados."
        )

    # Consolidar várias contas da mesma plataforma por dia evita comparar
    # contas diferentes como se fossem dias consecutivos de uma única conta.
    if not dados.empty:
        colunas_soma = [
            coluna for coluna in (
                "seguidores", "alcance", "impressoes", "interacoes",
                "visualizacoes_perfil", "cliques_site"
            ) if coluna in dados.columns
        ]
        diario = dados.groupby("data", as_index=False)[colunas_soma].sum(min_count=1)
        taxa_calculada = pd.Series(index=diario.index, dtype="float64")
        if "interacoes" in diario.columns and "alcance" in diario.columns:
            taxa_calculada = (
                diario["interacoes"] / diario["alcance"] * 100
            ).where(diario["alcance"] > 0)

        if "engajamento" in dados.columns:
            # Se interações e alcance existem, usar apenas a taxa recalculada
            # a partir dos totais do mesmo dia. Não preencher taxas inválidas
            # com valores antigos potencialmente calculados noutro período.
            tem_interacoes_e_alcance = (
                "interacoes" in dados.columns
                and "alcance" in dados.columns
                and pd.to_numeric(dados["interacoes"], errors="coerce").notna().any()
                and pd.to_numeric(dados["alcance"], errors="coerce").notna().any()
            )
            if tem_interacoes_e_alcance:
                diario["engajamento"] = taxa_calculada
            else:
                ponderados = dados.copy()
                ponderados["peso_engajamento"] = pd.to_numeric(
                    ponderados["alcance"], errors="coerce"
                ).clip(lower=0)
                taxa = pd.to_numeric(ponderados["engajamento"], errors="coerce")
                ponderados["_num"] = taxa * ponderados["peso_engajamento"]
                ponderados["_den"] = ponderados["peso_engajamento"].where(taxa.notna())
                pesos = ponderados.groupby("data")[["_num", "_den"]].sum(min_count=1)
                taxa_ponderada = (
                    pesos["_num"] / pesos["_den"].where(pesos["_den"] > 0)
                ).reindex(diario["data"])
                diario["engajamento"] = taxa_ponderada.to_numpy()
        dados = diario.sort_values("data").reset_index(drop=True)

    if dados.empty:
        vazio = grafico_sem_dados("Sem dados")
        insights_28d = carregar_insights_28d() if is_instagram else carregar_insights_facebook(28) if is_facebook else {"reach": None, "views": None, "interactions": None, "snapshot_date": None}
        if insights_28d.get("snapshot_date"):
            descricao_28d += f" Última sincronização: {insights_28d['snapshot_date']}."
        cards_28d = [
            criar_kpi(numero(insights_28d["reach"]), "Alcance (28 dias)" if is_instagram else "Pessoas únicas (28 dias)", COLORS["success"], "kpi-alcance-28d"),
            criar_kpi(numero(insights_28d["views"]), "Visualizações (28 dias)", COLORS["primary"], "kpi-views-28d"),
            criar_kpi(numero(insights_28d["interactions"]), "Interações (28 dias)", COLORS["warning"], "kpi-interacoes-28d"),
        ]
        alcance_28d = insights_28d.get("reach") if (is_instagram or is_facebook) else None
        interacoes_28d = insights_28d.get("interactions") if (is_instagram or is_facebook) else None
        engajamento_28d = (
            round(interacoes_28d / alcance_28d * 100, 2)
            if alcance_28d is not None and alcance_28d > 0 and interacoes_28d is not None
            else None
        )
        # Sem registos diários, usar o snapshot de 28 dias para os KPIs que
        # têm correspondência directa. Crescimento continua N/D sem histórico.
        return traduzir_saida((
            "Analytics • Métricas • IA",
            "Transforme os Seus Dados em Oportunidades de Negócio",
            "PMW Dashboard",
            "🔗 Conectar Redes",
            "💳 Plano",
            "🚪 Logout",
            "Seguidores",
            "Alcance diário mais recente",
            "Taxa de interação (28 dias)",
            "Crescimento",
            "Score IA*",
            "Período de análise",
            "🔎 Selecionar plataforma",
            "🤖 Assistente IA",
            "📋 Relatório Executivo IA",
            "Os valores abaixo são totais oficiais de Reels para a janela selecionada; não são a soma dos valores vitalícios de cada vídeo.",
            "© 2026 PMW Consultoria & Tecnologia",
            [{"label": traduzir_texto(item["label"]) if idioma == "en" else item["label"], "value": item["value"]} for item in [
                {"label": "Últimos 7 dias", "value": 7}, {"label": "Últimos 14 dias", "value": 14},
                {"label": "Últimos 30 dias", "value": 30}, {"label": "Últimos 60 dias", "value": 60}
            ]],
            cards_28d,
            titulo_28d,
            descricao_28d,
            titulo_periodo,
            descricao_periodo,
            titulo_reels,
            descricao_reels,
            estilo_reels,
            cards_historico,
            nota_historico,
            reels_cards,
            reels_note,
            [{"label": p, "value": p} for p in plataformas_atuais],
            plataforma_atual,
            "N/D",
            numero(alcance_28d),
            percentual(engajamento_28d),
            "N/D",
            "N/D",
            "Seguidores e alcance diário: sem histórico diário disponível. A taxa de interação usa o snapshot oficial de 28 dias.",
            "⚠️ Existem Insights agregados, mas ainda não há histórico diário suficiente para avaliar tendências.",
            "💡 Continue a sincronizar diariamente para calcular crescimento e um Score IA fiável.",
            "Relatório indisponível: existem métricas agregadas dos últimos 28 dias, mas não há histórico diário suficiente para análise temporal.",
            vazio,
            graficos_periodo_instagram[0] if is_instagram else vazio,
            graficos_periodo_instagram[1] if is_instagram else vazio,
            vazio,
        ), idioma)

    kpis = calcular_kpis(dados)
    data_seguidores = dados.loc[
        pd.to_numeric(dados["seguidores"], errors="coerce").notna(), "data"
    ].max()
    data_alcance_diario = dados.loc[
        pd.to_numeric(dados["alcance"], errors="coerce") > 0, "data"
    ].max()
    fmt_data_ref = lambda value: value.strftime("%d/%m/%Y") if pd.notna(value) else "N/D"
    nota_referencia_kpis = (
        f"Seguidores: último registo em {fmt_data_ref(data_seguidores)}. "
        f"Alcance diário mais recente: {fmt_data_ref(data_alcance_diario)}. "
        "A taxa de interação usa o total oficial dos últimos 28 dias."
    )
    insights_28d = carregar_insights_28d() if is_instagram else carregar_insights_facebook(28) if is_facebook else {"reach": None, "views": None, "interactions": None, "snapshot_date": None}
    if insights_28d.get("snapshot_date"):
        descricao_28d += f" Última sincronização: {insights_28d['snapshot_date']}."

    # Os cards principais de alcance e taxa de interação usam o snapshot da
    # API dos últimos 28 dias. A taxa é interações/alcance agregados, não a
    # média aritmética das percentagens diárias.
    alcance_28d = insights_28d.get("reach") if (is_instagram or is_facebook) else None
    interacoes_28d = insights_28d.get("interactions") if (is_instagram or is_facebook) else None
    engajamento_28d = (
        round(interacoes_28d / alcance_28d * 100, 2)
        if alcance_28d is not None and alcance_28d > 0 and interacoes_28d is not None
        else None
    )
    # O alcance principal permanece diário; a taxa de interação usa os totais oficiais de 28 dias.
    kpis["engajamento"] = engajamento_28d

    # O Score IA segue exatamente o critério de calcular_score():
    # pelo menos 7 datas distintas com seguidores e taxa de interação válidos.
    # O alcance pode estar indisponível sem invalidar os restantes componentes.
    dias_com_metricas_validas = dados.loc[
        pd.to_numeric(dados["seguidores"], errors="coerce").notna()
        & pd.to_numeric(dados["engajamento"], errors="coerce").notna(),
        "data",
    ].nunique()
    if dias_com_metricas_validas < 7:
        kpis["score"] = None

    try:
        alerta = gerar_alerta(dados)
        alcance_atual = kpis.get("alcance")
        engajamento_atual = kpis.get("engajamento")
        avisos_qualidade = []
        if alcance_atual is not None and alcance_atual < 30:
            avisos_qualidade.append(
                "⚠️ Amostra reduzida: o alcance diário é inferior a 30; "
                "interprete a taxa de engajamento e o Score IA com cautela."
            )
        if engajamento_atual is not None and engajamento_atual > 100:
            avisos_qualidade.append(
                "🔎 A taxa de engajamento ultrapassa 100%. Isto pode ocorrer "
                "quando há mais interações do que contas alcançadas, mas confirme "
                "se alcance e interações correspondem ao mesmo período."
            )
        if avisos_qualidade:
            alerta = "\n".join(avisos_qualidade + [str(alerta)])
    except Exception as erro:
        print(f"[AI ALERT ERROR] {type(erro).__name__}.")
        alerta = "⚠️ Não foi possível gerar o alerta."

    try:
        recomendacao = gerar_recomendacao(dados)
    except Exception as erro:
        print(f"[AI RECOMMENDATION ERROR] {type(erro).__name__}.")
        recomendacao = "💡 Não foi possível gerar a recomendação."

    try:
        relatorio = gerar_relatorio_executivo(dados)
        if dias_com_metricas_validas < 7:
            relatorio += (
                "\n\nQUALIDADE E CONFIANÇA\n"
                f"Score IA ainda indisponível: existem {dias_com_metricas_validas} dias distintos "
                "com seguidores e taxa de interação válidos; são necessários pelo menos 7. "
                "A taxa de interação apresentada é agregada para os últimos 28 dias.\n"
            )
        if dados["data"].nunique() < 2:
            relatorio += (
                "\n\nQUALIDADE E CONFIANÇA\n"
                "Histórico insuficiente: existe apenas um dia de dados. "
                "O crescimento histórico não pode ser determinado e a previsão "
                "repete o valor mais recente; não deve ser interpretada como tendência.\n"
            )
        if kpis.get("alcance") is not None and kpis["alcance"] < 30:
            relatorio += (
                "Amostra reduzida (alcance inferior a 30): interpretar os "
                "indicadores como preliminares.\n"
            )
        if kpis.get("engajamento") is not None and kpis["engajamento"] > 100:
            relatorio += (
                "Validação recomendada: engajamento superior a 100%; confirmar "
                "que interações e alcance usam o mesmo período de referência.\n"
            )
    except Exception as erro:
        print(f"[AI REPORT ERROR] {type(erro).__name__}.")
        relatorio = "Relatório executivo indisponível."

    fig1 = px.line(
        dados,
        x="data",
        y="seguidores",
        markers=True,
        title=f"📈 Evolução de Seguidores — {plataforma}",
        labels={"data": "Data", "seguidores": "Seguidores"},
    )
    fig1.update_traces(line={"width": 3}, marker={"size": 7})
    configurar_grafico(fig1)

    if is_instagram:
        fig2, fig3 = graficos_periodo_instagram
    else:
        fig2 = px.bar(
            dados,
            x="data",
            y="alcance",
            title=f"📊 Alcance — {plataforma}",
            labels={"data": "Data", "alcance": "Alcance"},
        )
        configurar_grafico(fig2)

        fig3 = px.area(
            dados,
            x="data",
            y="engajamento",
            markers=True,
            title=f"💬 Engajamento — {plataforma}",
            labels={"data": "Data", "engajamento": "Engajamento (%)"},
        )
        configurar_grafico(fig3)

    try:
        previsao = prever_crescimento(dados, dias=7)
        datas = pd.date_range(
            start=dados["data"].max() + pd.Timedelta(days=1),
            periods=len(previsao),
            freq="D",
        )
        fig4 = px.line(
            x=datas,
            y=previsao,
            markers=True,
            title=f"🤖 Previsão de Seguidores — {plataforma}",
            labels={"x": "Data", "y": "Seguidores previstos"},
        )
        fig4.update_traces(
            line={"width": 3, "dash": "dash"},
            marker={"size": 8},
        )
        configurar_grafico(fig4)
    except Exception as erro:
        print(f"[AI FORECAST ERROR] {type(erro).__name__}.")
        fig4 = grafico_sem_dados("🤖 Previsão IA")

    cards_28d = [
        criar_kpi(numero(insights_28d["reach"]), "Alcance (28 dias)" if is_instagram else "Pessoas únicas (28 dias)", COLORS["success"], "kpi-alcance-28d"),
        criar_kpi(numero(insights_28d["views"]), "Visualizações (28 dias)", COLORS["primary"], "kpi-views-28d"),
        criar_kpi(numero(insights_28d["interactions"]), "Interações (28 dias)", COLORS["warning"], "kpi-interacoes-28d"),
    ]

    return traduzir_saida((
        "Analytics • Métricas • IA",
        "Transforme os Seus Dados em Oportunidades de Negócio",
        "PMW Dashboard",
        "🔗 Conectar Redes",
        "💳 Plano",
        "🚪 Logout",
        "Seguidores",
        "Alcance diário mais recente",
        "Taxa de interação (28 dias)",
        "Crescimento",
        "Score IA*",
        "Período de análise",
        "🔎 Selecionar plataforma",
        "🤖 Assistente IA",
        "📋 Relatório Executivo IA",
        "Os valores abaixo são totais oficiais de Reels para a janela selecionada; não são a soma dos valores vitalícios de cada vídeo.",
        "© 2026 PMW Consultoria & Tecnologia",
        [{"label": traduzir_texto(item["label"]) if idioma == "en" else item["label"], "value": item["value"]} for item in [
            {"label": "Últimos 7 dias", "value": 7}, {"label": "Últimos 14 dias", "value": 14},
            {"label": "Últimos 30 dias", "value": 30}, {"label": "Últimos 60 dias", "value": 60}
        ]],
        cards_28d,
        titulo_28d,
        descricao_28d,
        titulo_periodo,
        descricao_periodo,
        titulo_reels,
        descricao_reels,
        estilo_reels,
        cards_historico,
        nota_historico,
        reels_cards,
        reels_note,
        [{"label": p, "value": p} for p in plataformas_atuais],
        plataforma_atual,
        numero(kpis["seguidores"]),
        numero(kpis["alcance"]),
        percentual(kpis["engajamento"]),
        percentual(kpis["crescimento"]),
        f'{kpis["score"]}/100*' if kpis["score"] is not None and dados["data"].nunique() < 2 else (f'{kpis["score"]}/100' if kpis["score"] is not None else "N/D"),
        nota_referencia_kpis,
        str(alerta),
        str(recomendacao),
        str(relatorio),
        fig1, fig2, fig3, fig4,
    ), idioma)


if __name__ == "__main__":
    inicializar_database()
    port = int(os.environ.get("PORT", 8050))
    app.run(host="0.0.0.0", port=port, debug=False)
