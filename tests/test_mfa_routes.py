import time
from unittest.mock import patch

from flask import Flask
from cryptography.fernet import Fernet

import auth
import mfa_routes
from security_rbac import credential_fingerprint, issue_csrf_token


class FakeCursor:
    def __init__(self):
        self.row = None
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((" ".join(sql.split()), params))
        self.row = params[1] if "INSERT INTO mfa_totp_replay_guard" in sql and params else None

    def fetchone(self):
        return self.row

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return self.fake_cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def make_client(monkeypatch, connection):
    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("ADMIN_USERNAME", "Admin")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", "test-admin-password-hash")
    monkeypatch.setenv("ADMIN_TOTP_ENROLLED", "")
    monkeypatch.setenv("ADMIN_TOTP_SECRET", "JBSWY3DPEHPK3PXP" * 2)
    monkeypatch.setenv("TOTP_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("TOTP_RECOVERY_HMAC_KEY", "test-recovery-hmac-key-at-least-32-bytes")

    app = Flask(__name__)
    app.config.update(TESTING=True)
    monkeypatch.setattr(
        "security_rbac.refresh_session_identity",
        lambda current_session: True,
    )
    monkeypatch.setattr(
        mfa_routes,
        "refresh_session_identity",
        lambda current_session: True,
    )
    monkeypatch.setattr(
        auth,
        "refresh_session_identity",
        lambda current_session: True,
    )
    with (
        patch("auth.register_facebook_posts_route"),
        patch("payments.register_paypal_routes"),
    ):
        auth.setup_auth(app)

    monkeypatch.setattr(mfa_routes, "get_connection", lambda: connection)
    return app.test_client()


def prepare_admin_pending(client):
    with client.session_transaction() as current_session:
        current_session["mfa_pending"] = {
            "username": "Admin",
            "admin": True,
            "workspace_id": "workspace-1",
            "workspace_slug": "pmw-default",
            "role": "platform_admin",
            "credential_fingerprint": credential_fingerprint(
                "test-admin-password-hash", "test-secret-key"
            ),
            "issued_at": int(time.time()),
        }
        token = issue_csrf_token(current_session)
    return token


def test_platform_admin_gets_no_authenticated_session_before_totp(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    prepare_admin_pending(client)

    response = client.get("/login/totp")

    assert response.status_code == 200
    with client.session_transaction() as current_session:
        assert current_session.get("authenticated") is not True
        assert current_session.get("mfa_pending", {}).get("admin") is True


def test_platform_admin_invalid_secret_never_verifies_or_authenticates(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    csrf_token = prepare_admin_pending(client)
    monkeypatch.setenv("ADMIN_TOTP_SECRET", "not-a-valid-base32-secret")

    with patch("mfa_routes._verify_totp_once") as verify:
        response = client.post(
            "/login/totp",
            data={"csrf_token": csrf_token, "code": "123456"},
        )

    assert response.status_code == 200
    verify.assert_not_called()
    with client.session_transaction() as current_session:
        assert current_session.get("authenticated") is not True
        assert current_session.get("mfa_pending", {}).get("admin") is True


def test_platform_admin_valid_totp_completes_login(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    csrf_token = prepare_admin_pending(client)

    with patch("mfa_routes._verify_totp_once", return_value=True):
        response = client.post(
            "/login/totp",
            data={"csrf_token": csrf_token, "code": "123456"},
        )

    assert response.status_code == 302
    assert response.headers["Location"] == "/"
    with client.session_transaction() as current_session:
        assert current_session.get("authenticated") is True
        assert current_session.get("role") == "platform_admin"
        assert "mfa_pending" not in current_session
    assert connection.commits == 1
    assert connection.closed is True


def test_platform_admin_invalid_totp_does_not_authenticate(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    csrf_token = prepare_admin_pending(client)

    with patch("mfa_routes._verify_totp_once", return_value=False):
        response = client.post(
            "/login/totp",
            data={"csrf_token": csrf_token, "code": "000000"},
        )

    assert response.status_code == 200
    with client.session_transaction() as current_session:
        assert current_session.get("authenticated") is not True
        assert current_session.get("mfa_pending", {}).get("admin") is True
    assert any("INSERT INTO mfa_login_attempts" in sql for sql, _ in connection.fake_cursor.calls)


def test_expired_pending_mfa_session_is_cleared(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    with client.session_transaction() as current_session:
        current_session["mfa_pending"] = {
            "username": "platform-admin",
            "admin": True,
            "issued_at": int(time.time()) - 601,
        }

    response = client.get("/login/totp")

    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login")
    with client.session_transaction() as current_session:
        assert "mfa_pending" not in current_session
        assert current_session.get("authenticated") is not True



def test_totp_replay_guard_consumes_time_step_once(monkeypatch):
    import pyotp

    class ReplayCursor(FakeCursor):
        def __init__(self, connection):
            super().__init__()
            self.connection = connection

        def execute(self, sql, params=None):
            normalized = " ".join(sql.split())
            self.calls.append((normalized, params))
            if "INSERT INTO mfa_totp_replay_guard" in normalized:
                counter = params[1]
                if self.connection.last_counter is None or counter > self.connection.last_counter:
                    self.connection.last_counter = counter
                    self.row = (counter,)
                else:
                    self.row = None
            else:
                self.row = None

    class ReplayConnection(FakeConnection):
        def __init__(self):
            super().__init__()
            self.last_counter = None
            self.fake_cursor = ReplayCursor(self)

    connection = ReplayConnection()
    monkeypatch.setattr(mfa_routes, "get_connection", lambda: connection)
    secret = pyotp.random_base32()
    code = pyotp.TOTP(secret).now()

    assert mfa_routes._verify_totp_once("subject-hash", secret, code) is True
    assert mfa_routes._verify_totp_once("subject-hash", secret, code) is False
    assert connection.commits == 2
    assert connection.closed is True


def test_recovery_code_is_consumed_only_once(monkeypatch):
    class RecoveryCursor(FakeCursor):
        def __init__(self):
            super().__init__()
            self.used = False

        def execute(self, sql, params=None):
            normalized = " ".join(sql.split())
            self.calls.append((normalized, params))
            if "UPDATE user_totp_recovery_codes" in normalized and not self.used:
                self.used = True
                self.row = ("recovery-row",)
            else:
                self.row = None

    class RecoveryConnection(FakeConnection):
        def __init__(self):
            super().__init__()
            self.fake_cursor = RecoveryCursor()

    connection = RecoveryConnection()
    monkeypatch.setenv("TOTP_RECOVERY_HMAC_KEY", "test-recovery-hmac-key-at-least-32-bytes")
    monkeypatch.setattr(mfa_routes, "get_connection", lambda: connection)

    assert mfa_routes._consume_recovery_code("user-1", "ABCD-EFGH-JKLM-NPQR") is True
    assert mfa_routes._consume_recovery_code("user-1", "ABCD-EFGH-JKLM-NPQR") is False
    statement, params = connection.fake_cursor.calls[0]
    assert "used_at IS NULL" in statement
    assert params[0] == "user-1"
    assert connection.commits == 2
    assert connection.closed is True


def test_mfa_reconfiguration_requires_current_password(monkeypatch):
    import bcrypt

    class AccountCursor(FakeCursor):
        def execute(self, sql, params=None):
            self.calls.append((" ".join(sql.split()), params))
            if "SELECT locked_until > NOW()" in sql:
                self.row = None
                return
            self.row = (bcrypt.hashpw(b"correct-password", bcrypt.gensalt()).decode(), False, None)

    class AccountConnection(FakeConnection):
        def __init__(self):
            super().__init__()
            self.fake_cursor = AccountCursor()

    connection = AccountConnection()
    client = make_client(monkeypatch, connection)
    monkeypatch.setenv("TOTP_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("TOTP_RECOVERY_HMAC_KEY", "test-recovery-hmac-key-at-least-32-bytes")
    with client.session_transaction() as current_session:
        current_session.update({
            "authenticated": True, "username": "owner", "user_id": "user-1",
            "workspace_id": "workspace-1", "workspace_slug": "pmw-default",
            "role": "owner", "credential_fingerprint": "fingerprint",
        })
        csrf = issue_csrf_token(current_session)

    response = client.post("/account/security/enable", data={
        "csrf_token": csrf, "current_password": "wrong-password",
    })
    assert response.status_code == 403
    with client.session_transaction() as current_session:
        assert current_session.get("authenticated") is True
        assert "mfa_pending" not in current_session


def test_mfa_reconfiguration_requires_existing_second_factor(monkeypatch):
    import bcrypt

    class AccountCursor(FakeCursor):
        def execute(self, sql, params=None):
            self.calls.append((" ".join(sql.split()), params))
            if "SELECT locked_until > NOW()" in sql:
                self.row = None
                return
            self.row = (bcrypt.hashpw(b"correct-password", bcrypt.gensalt()).decode(), True, "encrypted-totp")

    class AccountConnection(FakeConnection):
        def __init__(self):
            super().__init__()
            self.fake_cursor = AccountCursor()

    connection = AccountConnection()
    client = make_client(monkeypatch, connection)
    monkeypatch.setenv("TOTP_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("TOTP_RECOVERY_HMAC_KEY", "test-recovery-hmac-key-at-least-32-bytes")
    with client.session_transaction() as current_session:
        current_session.update({
            "authenticated": True, "username": "owner", "user_id": "user-1",
            "workspace_id": "workspace-1", "workspace_slug": "pmw-default",
            "role": "owner", "credential_fingerprint": "fingerprint",
        })
        csrf = issue_csrf_token(current_session)

    with patch("mfa_routes.decrypt_totp_secret", return_value="JBSWY3DPEHPK3PXP"), patch(
        "mfa_routes._verify_totp_once", return_value=False
    ), patch("mfa_routes._consume_recovery_code", return_value=False):
        response = client.post("/account/security/enable", data={
            "csrf_token": csrf, "current_password": "correct-password",
            "current_code": "000000",
        })
    assert response.status_code == 403
    with client.session_transaction() as current_session:
        assert current_session.get("authenticated") is True
        assert "mfa_pending" not in current_session



def test_mfa_reconfiguration_revalidates_database_identity(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    monkeypatch.setattr(mfa_routes, "refresh_session_identity", lambda current_session: False)
    with client.session_transaction() as current_session:
        current_session.update({
            "authenticated": True, "username": "owner", "user_id": "user-1",
            "workspace_id": "workspace-1", "workspace_slug": "pmw-default",
            "role": "owner",
        })
        csrf = issue_csrf_token(current_session)

    response = client.post("/account/security/enable", data={
        "csrf_token": csrf, "current_password": "correct-password",
    })
    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login")
    assert connection.fake_cursor.calls == []


def test_mfa_reconfiguration_blocks_when_rate_limited(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    monkeypatch.setattr(mfa_routes, "_mfa_is_locked", lambda subject: True)
    with client.session_transaction() as current_session:
        current_session.update({
            "authenticated": True, "username": "owner", "user_id": "user-1",
            "workspace_id": "workspace-1", "workspace_slug": "pmw-default",
            "role": "owner",
        })
        csrf = issue_csrf_token(current_session)

    response = client.post("/account/security/enable", data={
        "csrf_token": csrf, "current_password": "wrong-password",
    })
    assert response.status_code == 429
    assert connection.fake_cursor.calls == []


def test_mfa_reconfiguration_records_invalid_password_attempt(monkeypatch):
    import bcrypt

    class AccountCursor(FakeCursor):
        def execute(self, sql, params=None):
            self.calls.append((" ".join(sql.split()), params))
            if "SELECT locked_until > NOW()" in sql:
                self.row = None
                return
            if "SELECT password_hash" in sql:
                self.row = (bcrypt.hashpw(b"correct-password", bcrypt.gensalt()).decode(), False, None)
            else:
                self.row = None

    class AccountConnection(FakeConnection):
        def __init__(self):
            super().__init__()
            self.fake_cursor = AccountCursor()

    connection = AccountConnection()
    client = make_client(monkeypatch, connection)
    with client.session_transaction() as current_session:
        current_session.update({
            "authenticated": True, "username": "owner", "user_id": "user-1",
            "workspace_id": "workspace-1", "workspace_slug": "pmw-default",
            "role": "owner",
        })
        csrf = issue_csrf_token(current_session)

    response = client.post("/account/security/enable", data={
        "csrf_token": csrf, "current_password": "wrong-password",
    })
    assert response.status_code == 403
    assert any("INSERT INTO mfa_login_attempts" in sql for sql, _ in connection.fake_cursor.calls)

def test_admin_setup_requires_pending_platform_admin_session(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)

    response = client.get("/admin/mfa/setup")

    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login")


def test_admin_setup_renders_private_qr_without_plaintext_secret(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    with client.session_transaction() as current_session:
        current_session["mfa_pending"] = {
            "username": "Admin",
            "admin": True,
            "admin_setup": True,
            "role": "platform_admin",
            "credential_fingerprint": credential_fingerprint(
                "test-admin-password-hash", "test-secret-key"
            ),
            "issued_at": int(time.time()),
        }

    response = client.get("/admin/mfa/setup")

    assert response.status_code == 200
    assert b"data:image/svg+xml;base64," in response.data
    assert b"ADMIN_TOTP_SECRET" not in response.data
    assert b"JBSWY3DPEHPK3PXP" not in response.data
    assert response.headers["Cache-Control"].startswith("no-store")
    assert response.headers["Pragma"] == "no-cache"


def test_admin_setup_valid_code_confirms_enrollment_without_authenticating(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    with client.session_transaction() as current_session:
        current_session["mfa_pending"] = {
            "username": "Admin",
            "admin": True,
            "admin_setup": True,
            "role": "platform_admin",
            "credential_fingerprint": credential_fingerprint(
                "test-admin-password-hash", "test-secret-key"
            ),
            "issued_at": int(time.time()),
        }
        csrf = issue_csrf_token(current_session)

    with patch("mfa_routes._mfa_is_locked", return_value=False), patch(
        "mfa_routes._verify_totp_once", return_value=True
    ), patch("mfa_routes._clear_mfa_failures"):
        response = client.post(
            "/admin/mfa/setup",
            data={"csrf_token": csrf, "code": "123456"},
        )

    assert response.status_code == 200
    assert b"Aplicacao autenticadora confirmada" in response.data or b"Aplica" in response.data
    with client.session_transaction() as current_session:
        assert current_session.get("authenticated") is not True
        assert "mfa_pending" not in current_session

def test_admin_setup_rejects_changed_environment_credentials(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    with client.session_transaction() as current_session:
        current_session["mfa_pending"] = {
            "username": "Admin",
            "admin": True,
            "admin_setup": True,
            "role": "platform_admin",
            "credential_fingerprint": credential_fingerprint(
                "old-password-hash", "test-secret-key"
            ),
            "issued_at": int(time.time()),
        }

    response = client.get("/admin/mfa/setup")

    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login")


def test_admin_setup_rejects_already_enrolled_admin(monkeypatch):
    connection = FakeConnection()
    client = make_client(monkeypatch, connection)
    monkeypatch.setenv("ADMIN_TOTP_ENROLLED", "true")
    with client.session_transaction() as current_session:
        current_session["mfa_pending"] = {
            "username": "Admin",
            "admin": True,
            "admin_setup": True,
            "role": "platform_admin",
            "credential_fingerprint": credential_fingerprint(
                "test-admin-password-hash", "test-secret-key"
            ),
            "issued_at": int(time.time()),
        }

    response = client.get("/admin/mfa/setup")

    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login")

