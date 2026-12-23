"""Flask routes for TOTP enrollment and pending-login verification."""
import os
import secrets
import hashlib
import time
import base64
import io

import qrcode
from qrcode.image.svg import SvgPathImage

import pyotp

import bcrypt
from flask import current_app, redirect, render_template_string, request, session, url_for

from database import get_connection
from security_rbac import (
    credential_fingerprint, issue_csrf_token, valid_csrf_token,
    refresh_session_identity,
)
from two_factor_auth import (
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_recovery_codes,
    generate_totp_secret,
    hash_recovery_code,
    legacy_hash_recovery_code,
    provisioning_uri,
    validate_mfa_configuration,
    validate_admin_totp_secret,
    verify_totp,
    totp_replay_subject_key,
)

_MFA_PAGE = """<!doctype html><html lang="pt"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Verificação de segurança | PMW</title>
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#07111f;color:#f4f8ff;font:15px Arial}
main{width:min(92%,440px);padding:30px;border:1px solid #263b54;border-radius:16px;background:#101d30}
label{display:block;margin:18px 0 7px;font-weight:bold}input{box-sizing:border-box;width:100%;padding:13px;border-radius:9px;border:1px solid #354960;background:#081423;color:white;font-size:18px;letter-spacing:3px}
button{width:100%;padding:13px;margin-top:20px;border:0;border-radius:9px;background:#38bdf8;font-weight:bold}
code{overflow-wrap:anywhere;color:#7dd3fc}.error{color:#fecaca}
</style><main><h1>{{ title }}</h1><p>{{ description }}</p>
{% if secret %}<p>Adicione esta conta manualmente na aplicação autenticadora:</p><p><code>{{ secret }}</code></p><p>Ou introduza o URI de configuração:</p><p><code>{{ uri }}</code></p>{% endif %}
<form method="post"><input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<label for="code">{{ label }}</label><input id="code" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="32" required autofocus>
<button type="submit">Confirmar</button></form>
{% if error %}<p class="error">{{ error }}</p>{% endif %}
{% if recovery_codes %}<h2>Códigos de recuperação</h2><p>Guarde estes códigos num local seguro. Cada código só pode ser usado uma vez.</p><ul>{% for code in recovery_codes %}<li><code>{{ code }}</code></li>{% endfor %}</ul>{% endif %}
</main></html>"""


def register_two_factor_routes(server):
    @server.route("/admin/mfa/setup", methods=["GET", "POST"])
    def admin_totp_setup():
        pending = session.get("mfa_pending")
        if (
            not isinstance(pending, dict)
            or not pending.get("admin")
            or pending.get("role") != "platform_admin"
            or not pending.get("admin_setup")
            or not pending.get("username")
        ):
            return redirect(url_for("login"))

        # The QR setup window is only valid while the environment administrator
        # identity and password hash still match the credentials that opened it.
        configured_username = os.getenv("ADMIN_USERNAME", "")
        configured_password_hash = os.getenv("ADMIN_PASSWORD_HASH", "")
        expected_fingerprint = credential_fingerprint(
            configured_password_hash, current_app.secret_key
        )
        supplied_fingerprint = pending.get("credential_fingerprint", "")
        if (
            os.getenv("ADMIN_TOTP_ENROLLED", "").strip().lower() in {"1", "true", "yes"}
            or not configured_username
            or pending.get("username") != configured_username
            or not expected_fingerprint
            or not supplied_fingerprint
            or not secrets.compare_digest(supplied_fingerprint, expected_fingerprint)
        ):
            session.clear()
            return redirect(url_for("login"))

        issued_at = pending.setdefault("issued_at", int(time.time()))
        session["mfa_pending"] = pending
        session.modified = True
        now = int(time.time())
        if (
            not isinstance(issued_at, int)
            or isinstance(issued_at, bool)
            or issued_at > now + 30
            or now - issued_at > 600
        ):
            session.clear()
            return redirect(url_for("login"))

        try:
            admin_secret = os.getenv("ADMIN_TOTP_SECRET", "")
            validate_admin_totp_secret(admin_secret)
            uri = provisioning_uri(admin_secret, pending["username"])
            qr = qrcode.QRCode(
                version=None,
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=6,
                border=4,
            )
            qr.add_data(uri)
            qr.make(fit=True)
            image = qr.make_image(image_factory=SvgPathImage)
            buffer = io.BytesIO()
            image.save(buffer)
            qr_svg = base64.b64encode(buffer.getvalue()).decode("ascii")
        except (ValueError, RuntimeError, TypeError):
            session.clear()
            return "A configuração segura do autenticador não está disponível.", 503

        subject_key = totp_replay_subject_key(
            username=pending.get("username"), admin=True
        )
        try:
            if _mfa_is_locked(subject_key):
                session.clear()
                return "Demasiadas tentativas. Aguarde 15 minutos e inicie sessão novamente.", 429
        except Exception:
            session.clear()
            return "Não foi possível validar o estado de segurança. Tente novamente.", 503

        error = None
        if request.method == "POST":
            if not valid_csrf_token(session, request.form.get("csrf_token", "")):
                return "Pedido inválido ou expirado.", 400
            code = request.form.get("code", "").strip()
            try:
                valid = _verify_totp_once(subject_key, admin_secret, code)
                if valid:
                    _clear_mfa_failures(subject_key)
                else:
                    _record_mfa_failure(subject_key)
                    if _mfa_is_locked(subject_key):
                        session.clear()
                        return "Demasiadas tentativas. Aguarde 15 minutos e inicie sessão novamente.", 429
            except Exception:
                session.clear()
                return "Não foi possível validar o código de segurança. Tente novamente.", 503
            if not valid:
                error = "Código inválido ou já utilizado. Confirme o código actual na aplicação autenticadora."
            else:
                # Confirmation is deliberately separate from authentication/activation.
                session.clear()
                response = server.make_response(render_template_string(
                    """<!doctype html><html lang="pt"><meta charset="utf-8">
                    <meta name="viewport" content="width=device-width,initial-scale=1">
                    <title>Registo confirmado | PMW</title>
                    <main style="font-family:Arial;max-width:520px;margin:48px auto;padding:24px">
                    <h1>Aplicação autenticadora confirmada</h1>
                    <p>O código TOTP foi validado. O MFA ainda não foi activado em produção.
                    Aguarde a activação técnica controlada antes de iniciar uma nova sessão.</p>
                    </main></html>"""
                ))
                response.headers["Cache-Control"] = "no-store, max-age=0"
                response.headers["Pragma"] = "no-cache"
                return response

        response = server.make_response(render_template_string(
            """<!doctype html><html lang="pt"><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1">
            <title>Configurar autenticador | PMW</title>
            <style>
            body{margin:0;min-height:100vh;display:grid;place-items:center;background:#07111f;color:#f4f8ff;font:15px Arial}
            main{width:min(92%,460px);padding:28px;border:1px solid #263b54;border-radius:16px;background:#101d30;text-align:center}
            img{width:220px;height:220px;background:#fff;padding:10px;border-radius:8px}
            input{box-sizing:border-box;width:100%;padding:13px;margin-top:10px;border-radius:8px;font-size:20px;letter-spacing:4px;text-align:center}
            button{width:100%;padding:13px;margin-top:16px;border:0;border-radius:8px;background:#38bdf8;font-weight:bold}
            .error{color:#fecaca}
            </style><main><h1>Configurar autenticação de dois factores</h1>
            <p>Abra a aplicação autenticadora e leia este QR Code.</p>
            <img alt="QR Code de configuração TOTP" src="data:image/svg+xml;base64,{{ qr_svg }}">
            <p>Depois introduza o código de seis dígitos apresentado pela aplicação.</p>
            <form method="post" autocomplete="off">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
            <label for="code">Código de verificação</label>
            <input id="code" name="code" inputmode="numeric" autocomplete="one-time-code"
                   pattern="[0-9]{6}" maxlength="6" minlength="6" required autofocus>
            <button type="submit">Confirmar registo</button></form>
            {% if error %}<p class="error">{{ error }}</p>{% endif %}
            </main></html>""",
            qr_svg=qr_svg,
            csrf_token=issue_csrf_token(session),
            error=error,
        ))
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @server.route("/login/totp", methods=["GET", "POST"])
    def login_totp():
        pending = session.get("mfa_pending")
        if not isinstance(pending, dict) or not pending.get("username"):
            return redirect(url_for("login"))
        if pending.get("admin_setup") and os.getenv("ADMIN_TOTP_ENROLLED", "").strip().lower() not in {"1", "true", "yes"}:
            return redirect(url_for("admin_totp_setup"))

        error = None
        recovery_codes = None
        secret = None
        uri = None
        issued_at = pending.setdefault("issued_at", int(time.time()))
        session["mfa_pending"] = pending
        session.modified = True
        if not isinstance(issued_at, int) or int(time.time()) - issued_at > 600:
            session.clear()
            return redirect(url_for("login"))
        subject_key = totp_replay_subject_key(
            user_id=pending.get("user_id"),
            username=pending.get("username"),
            admin=bool(pending.get("admin")),
        )
        if _mfa_is_locked(subject_key):
            session.clear()
            return render_template_string(
                _MFA_PAGE, title="Verificação temporariamente bloqueada",
                description="Demasiadas tentativas. Aguarde 15 minutos e inicie sessão novamente.",
                label="Código", csrf_token=issue_csrf_token(session),
                secret=None, uri=None, error=None, recovery_codes=None,
            ), 429
        enrolling = bool(pending.get("enroll"))
        if enrolling:
            if not pending.get("pending_secret"):
                raw_secret = generate_totp_secret()
                pending["pending_secret"] = encrypt_totp_secret(raw_secret)
                session["mfa_pending"] = pending
                session.modified = True
            secret = decrypt_totp_secret(pending["pending_secret"])
            uri = provisioning_uri(secret, pending["username"])

        if request.method == "POST":
            supplied_csrf = request.form.get("csrf_token", "")
            if not valid_csrf_token(session, supplied_csrf):
                return "Pedido inválido ou expirado.", 400
            code = request.form.get("code", "").strip()
            valid = False
            if pending.get("admin"):
                admin_secret = os.getenv("ADMIN_TOTP_SECRET", "")
                try:
                    validate_admin_totp_secret(admin_secret)
                except ValueError:
                    valid = False
                else:
                    valid = _verify_totp_once(subject_key, admin_secret, code)
            elif enrolling:
                valid = _verify_totp_once(subject_key, secret, code)
            else:
                stored = pending.get("totp_secret_encrypted")
                if stored:
                    valid = _verify_totp_once(subject_key, decrypt_totp_secret(stored), code)
                if not valid and pending.get("user_id"):
                    valid = _consume_recovery_code(pending["user_id"], code)

            if valid:
                _clear_mfa_failures(subject_key)
            else:
                _record_mfa_failure(subject_key)
                if _mfa_is_locked(subject_key):
                    session.clear()
                    return "Demasiadas tentativas. Aguarde 15 minutos e inicie sessão novamente.", 429

            if valid and enrolling and not pending.get("admin"):
                recovery_codes = _enable_totp(pending["user_id"], pending["pending_secret"])
                pending["enroll"] = False
                pending["totp_secret_encrypted"] = pending["pending_secret"]
                pending.pop("pending_secret", None)
                session["mfa_pending"] = pending
                session.modified = True
                # Show recovery codes only after successful enrollment, then
                # require a fresh one-time code before issuing the session.
                return render_template_string(
                    _MFA_PAGE, title="2FA activado", description="Guarde os códigos e confirme um código actual para concluir o login.",
                    label="Código de 6 dígitos", csrf_token=issue_csrf_token(session),
                    secret=None, uri=None, error=None, recovery_codes=recovery_codes,
                )
            if valid:
                return _complete_login(pending)
            error = "Código inválido ou já utilizado. Tente novamente."

        return render_template_string(
            _MFA_PAGE,
            title="Configurar autenticação de dois factores" if enrolling else "Verificação em dois factores",
            description="Use Google Authenticator, Microsoft Authenticator ou outra aplicação TOTP." if enrolling else "Introduza o código de seis dígitos da sua aplicação autenticadora ou um código de recuperação.",
            label="Código de 6 dígitos ou código de recuperação",
            csrf_token=issue_csrf_token(session), secret=secret, uri=uri,
            error=error, recovery_codes=recovery_codes,
        )

    @server.get("/account/security")
    def account_security():
        if not session.get("authenticated"):
            return redirect(url_for("login"))
        if session.get("role") == "platform_admin":
            return "A autenticação do administrador de plataforma é configurada por variável de ambiente.", 200
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT totp_enabled FROM users WHERE id=%s", (session.get("user_id"),))
                row = cur.fetchone()
        finally:
            conn.close()
        return render_template_string(
            """<main style="font-family:Arial;max-width:560px;margin:40px auto"><h1>Segurança da conta</h1>
            <p>Autenticação de dois factores: <strong>{{ 'Activada' if enabled else 'Não activada' }}</strong></p>
            <form method="post" action="/account/security/enable">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
            <label for="current_password">Palavra-passe actual</label>
            <input id="current_password" name="current_password" type="password" autocomplete="current-password" required>
            {% if enabled %}<label for="current_code">Código TOTP ou de recuperação actual</label>
            <input id="current_code" name="current_code" autocomplete="one-time-code" required>{% endif %}
            <button>{{ 'Reconfigurar 2FA' if enabled else 'Configurar 2FA' }}</button></form>
            </main>""",
            enabled=bool(row and row[0]), csrf_token=issue_csrf_token(session),
        )

    @server.post("/account/security/enable")
    def enable_account_totp():
        if not session.get("authenticated") or session.get("role") == "platform_admin":
            return redirect(url_for("login"))
        # Rebuild identity, workspace, organization membership and role from
        # the database before allowing any security-factor change.
        try:
            if not refresh_session_identity(session):
                return redirect(url_for("login"))
        except Exception:
            session.clear()
            return "Não foi possível validar a sessão. Inicie sessão novamente.", 503
        if not valid_csrf_token(session, request.form.get("csrf_token", "")):
            return "Pedido inválido ou expirado.", 400
        try:
            validate_mfa_configuration()
        except (RuntimeError, ValueError):
            return "A configuração segura do 2FA está indisponível. Contacte a equipa técnica.", 503

        user_id = session.get("user_id")
        current_password = request.form.get("current_password", "")
        current_code = request.form.get("current_code", "").strip()
        if not user_id or not current_password:
            return "Confirme a palavra-passe actual para continuar.", 400

        attempt_key = hashlib.sha256(
            ("totp-reconfigure:user:" + str(user_id)).encode("utf-8")
        ).hexdigest()
        if _mfa_is_locked(attempt_key):
            return "Demasiadas tentativas. Aguarde 15 minutos antes de tentar novamente.", 429

        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT password_hash, totp_enabled, totp_secret_encrypted FROM users WHERE id=%s",
                    (user_id,),
                )
                account = cur.fetchone()
        finally:
            conn.close()

        if not account or not account[0]:
            _record_mfa_failure(attempt_key)
            return "Não foi possível validar a identidade da conta.", 403
        try:
            password_ok = bcrypt.checkpw(current_password.encode("utf-8"), account[0].encode("utf-8"))
        except (ValueError, TypeError, UnicodeError):
            password_ok = False
        if not password_ok:
            _record_mfa_failure(attempt_key)
            return "Palavra-passe actual inválida.", 403

        if bool(account[1]):
            encrypted_secret = account[2]
            if not encrypted_secret or not current_code:
                return "Confirme o segundo factor actual para reconfigurar o 2FA.", 403
            subject_key = totp_replay_subject_key(user_id=user_id)
            factor_ok = False
            try:
                factor_ok = _verify_totp_once(
                    subject_key, decrypt_totp_secret(encrypted_secret), current_code
                )
            except (ValueError, RuntimeError):
                factor_ok = False
            if not factor_ok:
                factor_ok = _consume_recovery_code(user_id, current_code)
            if not factor_ok:
                _record_mfa_failure(attempt_key)
                if _mfa_is_locked(attempt_key):
                    return "Demasiadas tentativas. Aguarde 15 minutos antes de tentar novamente.", 429
                return "Código TOTP ou de recuperação inválido ou já utilizado.", 403

        _clear_mfa_failures(attempt_key)
        pending = {
            "username": session.get("username"),
            "user_id": user_id,
            "workspace_id": session.get("workspace_id"),
            "workspace_slug": session.get("workspace_slug"),
            "role": session.get("role"),
            "credential_fingerprint": session.get("credential_fingerprint"),
            "enroll": True,
            "authenticated_after_mfa": True,
        }
        session.clear()
        session["mfa_pending"] = pending
        session.permanent = True
        return redirect(url_for("login_totp"))


def _verify_totp_once(subject_key, secret, code):
    """Verify a TOTP and atomically reject a time-step already used by this account."""
    normalized = (code or "").strip().replace(" ", "")
    if len(normalized) != 6 or not normalized.isdigit():
        return False
    totp = pyotp.TOTP(secret)
    current_counter = totp.timecode(time.time())
    matching_counter = None
    for counter in range(max(0, current_counter - 1), current_counter + 2):
        if secrets.compare_digest(totp.generate_otp(counter), normalized):
            matching_counter = counter
            break
    if matching_counter is None:
        return False

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO mfa_totp_replay_guard (subject_key, last_counter, updated_at)
                   VALUES (%s, %s, NOW())
                   ON CONFLICT (subject_key) DO UPDATE SET
                       last_counter = EXCLUDED.last_counter,
                       updated_at = NOW()
                   WHERE mfa_totp_replay_guard.last_counter < EXCLUDED.last_counter
                   RETURNING last_counter""",
                (subject_key, matching_counter),
            )
            accepted = cur.fetchone() is not None
        conn.commit()
        return accepted
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _mfa_is_locked(subject_key):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT locked_until > NOW() FROM mfa_login_attempts WHERE subject_key=%s",
                (subject_key,),
            )
            row = cur.fetchone()
            return bool(row and row[0])
    finally:
        conn.close()


def _record_mfa_failure(subject_key):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO mfa_login_attempts
                       (subject_key, failed_attempts, locked_until, updated_at)
                   VALUES (%s, 1, NULL, NOW())
                   ON CONFLICT (subject_key) DO UPDATE SET
                       failed_attempts = CASE
                           WHEN mfa_login_attempts.locked_until IS NOT NULL
                                AND mfa_login_attempts.locked_until <= NOW()
                           THEN 1 ELSE mfa_login_attempts.failed_attempts + 1 END,
                       locked_until = CASE
                           WHEN (CASE
                               WHEN mfa_login_attempts.locked_until IS NOT NULL
                                    AND mfa_login_attempts.locked_until <= NOW()
                               THEN 1 ELSE mfa_login_attempts.failed_attempts + 1
                           END) >= 5
                           THEN NOW() + INTERVAL '15 minutes'
                           ELSE NULL END,
                       updated_at = NOW()""",
                (subject_key,),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _clear_mfa_failures(subject_key):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM mfa_login_attempts WHERE subject_key=%s", (subject_key,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _enable_totp(user_id, encrypted_secret):
    codes = generate_recovery_codes()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """UPDATE users SET totp_secret_encrypted=%s,
                   totp_pending_secret_encrypted=NULL, totp_enabled=TRUE,
                   totp_enabled_at=NOW(), totp_failed_attempts=0,
                   totp_locked_until=NULL WHERE id=%s""",
                (encrypted_secret, user_id),
            )
            cur.execute("DELETE FROM user_totp_recovery_codes WHERE user_id=%s", (user_id,))
            for code in codes:
                cur.execute(
                    "INSERT INTO user_totp_recovery_codes (user_id, code_hash) VALUES (%s,%s)",
                    (user_id, hash_recovery_code(code)),
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return codes


def _consume_recovery_code(user_id, code):
    digest = hash_recovery_code(code)
    legacy_digest = legacy_hash_recovery_code(code)
    candidate_hashes = [value for value in (digest, legacy_digest) if value]
    if not candidate_hashes:
        return False
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """UPDATE user_totp_recovery_codes SET used_at=NOW()
                   WHERE user_id=%s AND code_hash=ANY(%s) AND used_at IS NULL
                   RETURNING id""",
                (user_id, candidate_hashes),
            )
            consumed = cur.fetchone() is not None
        conn.commit()
        return consumed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _complete_login(pending):
    # Rebuild the authenticated session only after the second factor succeeds.
    # Immediately revalidate the identity and current organization/workspace
    # memberships so changes during the pending-MFA window cannot grant stale access.
    session.clear()
    session["authenticated"] = True
    for key in (
        "username", "user_id", "workspace_id", "workspace_slug", "role",
        "credential_fingerprint",
    ):
        if pending.get(key) is not None:
            session[key] = pending[key]
    session["mfa_verified"] = True
    session.permanent = True
    try:
        if not refresh_session_identity(session):
            session.clear()
            return redirect(url_for("login"))
    except Exception as erro:
        print(f"[MFA SESSION REVALIDATION ERROR] {type(erro).__name__}")
        session.clear()
        return redirect(url_for("login"))
    return redirect("/")
