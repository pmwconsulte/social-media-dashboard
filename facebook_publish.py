"""Workspace-scoped Facebook Page publishing through the Meta Graph API."""
import html
import os
import requests
from flask import redirect, request, session, url_for
from security_rbac import issue_csrf_token, require_permission, valid_csrf_token


MAX_IMAGE_BYTES = 10 * 1024 * 1024
# Allow multipart boundaries, the maximum caption, and ordinary form headers.
MAX_UPLOAD_REQUEST_BYTES = MAX_IMAGE_BYTES + 256 * 1024


def register_facebook_publish_route(server, get_connection, token_cipher):
    @server.get("/facebook/publish")
    @require_permission("publishing.read")
    def facebook_publish_page():
        if not session.get("authenticated"):
            return redirect(url_for("login"))
        english = request.args.get("lang", "pt").lower() == "en"
        tr = lambda pt, en: en if english else pt
        conn = None
        try:
            conn = get_connection()
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT sa.id, sa.username, sa.display_name
                       FROM social_accounts sa
                       JOIN workspaces w ON w.id=sa.workspace_id
                       WHERE w.slug=%s AND sa.platform='Facebook'
                         AND COALESCE(sa.is_active, TRUE)=TRUE
                         AND LOWER(COALESCE(sa.connection_status,''))='connected'
                       ORDER BY sa.display_name""",
                    (session.get("workspace_slug"),),
                )
                pages = cur.fetchall()
        except Exception as exc:
            print(f"[FACEBOOK PUBLISH] pages_load_error={type(exc).__name__}")
            return tr("Não foi possível carregar as Páginas ligadas.", "Could not load the connected Pages."), 500
        finally:
            if conn:
                conn.close()

        language_switch = (
            '<nav aria-label="Language" style="display:flex;gap:12px;justify-content:flex-end">'
            '<a href="?lang=en" lang="en">English</a><a href="?lang=pt" lang="pt">Português</a></nav>'
        )
        selected_id = request.args.get("page", "")
        selected = next((p for p in pages if str(p[0]) == selected_id), pages[0] if pages else None)
        options = "".join(
            '<option value="' + html.escape(str(p[0]), quote=True) + '"' +
            (' selected' if selected and str(p[0]) == str(selected[0]) else '') + '>' +
            html.escape(str(p[2] or p[1])) +
            '</option>' for p in pages
        )
        notice = ""
        if request.args.get("published") == "1":
            post_id = html.escape(str(request.args.get("post_id", "")))
            notice = '<p class="notice" role="status">' + tr("A Meta confirmou a publicação. ID: ", "Meta confirmed the post. ID: ") + post_id + tr(". Confirme também a publicação na Página Facebook.", ". Please verify the same post on the connected Facebook Page.") + '</p>'
        csrf = issue_csrf_token(session)
        form = ""
        if selected:
            form = (
                '<form method="post" action="/facebook/publish" enctype="multipart/form-data">'
                '<input type="hidden" name="csrf_token" value="' + html.escape(csrf, quote=True) + '">'
                '<input type="hidden" name="page" value="' + html.escape(str(selected[0]), quote=True) + '">'
                '<input type="hidden" name="lang" value="' + ("en" if english else "pt") + '">'
                '<label for="message" title="' + tr("Texto que será publicado na Página seleccionada.", "The caption that will be published on the selected Page.") + '">' + tr("Texto da publicação", "Post caption") + '</label>'
                '<textarea id="message" name="message" maxlength="63206" rows="5"></textarea>'
                '<label for="image" title="' + tr("Imagem opcional que será publicada com a legenda.", "Optional image to publish with the caption.") + '">' + tr("Imagem opcional (JPEG, PNG ou GIF; máximo 10 MB)", "Optional image (JPEG, PNG or GIF; 10 MB maximum)") + '</label>'
                '<input id="image" name="image" type="file" accept="image/jpeg,image/png,image/gif">'
                '<button type="submit" title="' + tr("Envia a publicação à Página seleccionada através da API oficial da Meta.", "Publishes this post to the selected Page through the official Meta API.") + '">' + tr("Publicar na Página", "Publish to Page") + '</button></form>'
                '<p>' + tr("Em caso de timeout, confirme primeiro a Página antes de tentar novamente.", "If a timeout occurs, check the Page before trying again to avoid duplicate posts.") + '</p>'
            )
        return (
            '<!doctype html><html lang="' + ("en" if english else "pt") + '"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>' + tr("Publicar no Facebook | PMW", "Publish to Facebook | PMW") + '</title><style>'
            'body{font-family:Arial;background:#020617;color:#f8fafc;padding:24px}main{max-width:850px;margin:auto}'
            'section{background:#111827;border:1px solid #334155;border-radius:12px;padding:20px}'
            'label{display:block;margin:14px 0 6px}textarea{width:100%;box-sizing:border-box;min-height:130px}'
            'textarea,input,select,button{padding:11px;border-radius:8px;border:1px solid #475569;background:#0f172a;color:#fff}'
            'button{display:block;margin-top:16px;background:#0284c7;border:0;font-weight:bold;cursor:pointer}'
            '.notice{padding:12px;background:#064e3b;border-radius:8px;color:#d1fae5}a{color:#7dd3fc}'
            '</style><main>' + language_switch + '<p><a href="/facebook/posts" title="' + tr("Ver as publicações devolvidas pela Meta.", "View posts returned by Meta.") + '">' + tr("Voltar às publicações", "Back to posts") + '</a></p><h1>' + tr("Publicar no Facebook", "Publish to Facebook") + '</h1>'
            '<p>' + tr("Seleccione uma Página ligada a este workspace. A publicação será enviada à API oficial da Meta.", "Select a Facebook Page connected to this workspace. The post will be sent through the official Meta API.") + '</p>'
            '<section><form method="get"><input type="hidden" name="lang" value="' + ("en" if english else "pt") + '"><label for="page-select" title="' + tr("Identidade da Página empresarial que receberá a publicação.", "Business Page identity that will receive the post.") + '">' + tr("Página", "Facebook Page") + '</label><select id="page-select" name="page" title="' + tr("Escolha a Página de destino.", "Choose the destination Page.") + '">' +
            options + '</select><button type="submit">' + tr("Seleccionar Página", "Select Page") + '</button></form>' +
            notice + form + ('<p>' + tr("Não existem Páginas Facebook ligadas neste workspace.", "No Facebook Pages are connected to this workspace.") + '</p>' if not pages else '') +
            '</section></main></html>'
        )

    @server.post("/facebook/publish")
    @require_permission("publishing.create")
    def facebook_publish_submit():
        language = "en" if request.values.get("lang", "pt").lower() == "en" else "pt"
        english = language == "en"
        tr = lambda pt, en: en if english else pt
        # Flask enforces this while parsing multipart data, including streamed bodies.
        request.max_content_length = MAX_UPLOAD_REQUEST_BYTES
        # Reject oversized multipart bodies before Flask parses form fields/files.
        content_length = request.content_length
        if content_length is not None and content_length > MAX_UPLOAD_REQUEST_BYTES:
            return tr("O pedido excede o limite permitido para publicação de imagem.", "The request exceeds the allowed image upload size."), 413

        if not valid_csrf_token(session, request.form.get("csrf_token", "")):
            return tr("Pedido inválido ou expirado. Actualize a página.", "The request is invalid or has expired. Refresh the page."), 400

        page_row_id = (request.form.get("page") or "").strip()
        language = "en" if request.form.get("lang", "pt").lower() == "en" else "pt"
        english = language == "en"
        tr = lambda pt, en: en if english else pt
        message = (request.form.get("message") or "").strip()
        upload = request.files.get("image")
        if not page_row_id:
            return tr("Seleccione uma Página Facebook.", "Select a Facebook Page."), 400
        if not message and (not upload or not upload.filename):
            return tr("Escreva uma mensagem ou seleccione uma imagem.", "Enter a message or choose an image."), 400
        if len(message) > 63206:
            return tr("A mensagem excede o limite permitido pelo Facebook.", "The message exceeds Facebook's allowed length."), 400

        image_bytes = None
        image_mime = ""
        image_name = "upload"
        if upload and upload.filename:
            image_mime = (upload.mimetype or "").lower()
            allowed_signatures = {
                "image/jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
                "image/png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
                "image/gif": lambda data: data.startswith((b"GIF87a", b"GIF89a")),
            }
            if image_mime not in allowed_signatures:
                return tr("Formato não suportado. Utilize JPEG, PNG or GIF.", "Unsupported format. Use JPEG, PNG or GIF."), 400
            image_bytes = upload.read(MAX_IMAGE_BYTES + 1)
            if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
                return tr("A imagem deve ter conteúdo e não pode exceder 10 MB.", "The image must not be empty and cannot exceed 10 MB."), 400
            if not allowed_signatures[image_mime](image_bytes):
                return tr("O conteúdo da imagem não corresponde ao formato declarado.", "The image content does not match its declared format."), 400
            image_name = os.path.basename(upload.filename.replace("\\", "/"))[:120] or "upload"

        conn = None
        try:
            conn = get_connection()
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT sa.id, sa.username, sa.access_token
                       FROM social_accounts sa
                       JOIN workspaces w ON w.id=sa.workspace_id
                       WHERE sa.id=%s AND w.slug=%s AND sa.platform='Facebook'
                         AND COALESCE(sa.is_active, TRUE)=TRUE
                         AND LOWER(COALESCE(sa.connection_status,''))='connected'
                       LIMIT 1""",
                    (page_row_id, session.get("workspace_slug")),
                )
                page = cur.fetchone()
            if not page:
                return tr("A Página não pertence a este workspace ou não está ligada.", "This Page does not belong to this workspace or is not connected."), 404

            token = token_cipher().decrypt(page[2].encode("utf-8")).decode("utf-8")
            version = os.getenv("FACEBOOK_GRAPH_API_VERSION", "v25.0").strip()
            endpoint = f"https://graph.facebook.com/{version}/{page[1]}/" + ("photos" if image_bytes else "feed")
            headers = {"Authorization": f"Bearer {token}"}
            try:
                if image_bytes:
                    response = requests.post(
                        endpoint, headers=headers,
                        data={"caption": message} if message else {},
                        files={"source": (image_name, image_bytes, image_mime)},
                        timeout=45,
                    )
                else:
                    response = requests.post(
                        endpoint, headers=headers, data={"message": message}, timeout=30
                    )
                try:
                    payload = response.json()
                except ValueError:
                    payload = {}
            except requests.Timeout:
                print(f"[FACEBOOK PUBLISH] timeout page_row={page_row_id}; result_requires_manual_check=true")
                return tr("A Meta não confirmou a resposta. Verifique a Página antes de repetir para evitar duplicações.", "Meta did not confirm the result. Check the Page before retrying to avoid duplicate posts."), 504
            except requests.RequestException as exc:
                print(f"[FACEBOOK PUBLISH] network_error={type(exc).__name__} page_row={page_row_id}")
                return tr("Não foi possível confirmar o resultado. Verifique a Página antes de repetir.", "Could not confirm the result. Check the Page before retrying."), 502

            if not response.ok or not isinstance(payload, dict) or not (payload.get("id") or payload.get("post_id")):
                error = payload.get("error", {}) if isinstance(payload, dict) else {}
                print(f"[FACEBOOK PUBLISH] rejected http={response.status_code} code={error.get('code')} subcode={error.get('error_subcode')} page_row={page_row_id}")
                return tr("A Meta não confirmou a publicação. Verifique as permissões e confirme que não foi criada antes de tentar novamente.", "Meta did not confirm the post. Check permissions and verify that it was not created before trying again."), 502

            post_id = str(payload.get("post_id") or payload.get("id"))
            print(f"[FACEBOOK PUBLISH] success=true page_row={page_row_id} post_id={post_id}")
            return redirect(url_for("facebook_publish_page", page=page_row_id, published="1", post_id=post_id, lang=language), code=303)
        except Exception as exc:
            print(f"[FACEBOOK PUBLISH] error={type(exc).__name__} page_row={page_row_id}")
            return tr("Não foi possível concluir a publicação. Verifique a ligação da Página.", "Could not complete the post. Check the Page connection."), 500
        finally:
            if conn:
                conn.close()

    return facebook_publish_page
