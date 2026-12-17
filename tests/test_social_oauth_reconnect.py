import pytest
from flask import Flask

import auth
import database
from security_rbac import credential_fingerprint


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.ok = True

    def json(self):
        return self.payload

    def raise_for_status(self):
        pass


class FakeCursor:
    def __init__(self):
        self.query = ""
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.query = query
        self.params = params

    def fetchone(self):
        if "SELECT id, subscription_plan FROM workspaces" in self.query:
            return ("workspace-test-id", "trial")
        return None


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self.fake_cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


@pytest.fixture
def oauth_client(monkeypatch):
    connection = FakeConnection()

    class AdminCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            self.query = query

        def fetchone(self):
            if "FROM users u" in self.query:
                return (
                    "owner",
                    "workspace-test-id",
                    True,
                    "workspace-test",
                    "owner-hash-test",
                    None,
                    None,
                    False,
                    True,
                )
            if "SELECT id FROM workspaces" in self.query:
                return ("workspace-test-id",)
            return None

    class AdminConnection:
        def cursor(self):
            return AdminCursor()

        def close(self):
            pass

    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("ADMIN_USERNAME", "test-admin")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", "admin-hash-test")

    monkeypatch.setattr(auth, "get_connection", lambda: connection)
    monkeypatch.setattr(database, "get_connection", lambda: AdminConnection())

    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test-secret-key")
    auth.setup_auth(app)

    client = app.test_client()

    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["username"] = "test-owner"
        sess["user_id"] = "user-test-id"
        sess["workspace_id"] = "workspace-test-id"
        sess["workspace_slug"] = "workspace-test"
        sess["role"] = "owner"
        sess["credential_fingerprint"] = credential_fingerprint(
            "owner-hash-test", "test-secret-key"
        )
        sess["mfa_verified"] = True
        sess["instagram_oauth_state"] = "state-test"
        sess["instagram_oauth_workspace"] = "workspace-test"

    return client, connection


def test_instagram_callback_reconnects_existing_identity(oauth_client, monkeypatch):
    client, connection = oauth_client

    responses = iter([
        FakeResponse({"access_token": "short-token"}),
        FakeResponse({"access_token": "long-token"}),
        FakeResponse({
            "id": "ig-123",
            "username": "pmw_test",
            "account_type": "BUSINESS",
        }),
    ])

    monkeypatch.setattr(auth.requests, "post", lambda *a, **k: next(responses))
    monkeypatch.setattr(auth.requests, "get", lambda *a, **k: next(responses))
    monkeypatch.setattr(auth, "_encrypt_token", lambda token: f"encrypted:{token}")
    monkeypatch.setattr(auth, "has_social_account_slot", lambda *a, **k: True)

    reconnect_calls = []

    def fake_reconnect(cur, **kwargs):
        reconnect_calls.append(kwargs)
        return "existing-social-id"

    monkeypatch.setattr(auth, "reconnect_social_account", fake_reconnect)

    def unexpected_upsert(*args, **kwargs):
        pytest.fail("Não deveria criar uma nova identidade durante a reconexão.")

    monkeypatch.setattr(auth, "upsert_social_account", unexpected_upsert)
    monkeypatch.setattr(auth, "_sync_instagram_metrics", lambda *a, **k: False)

    response = client.get(
        "/oauth/instagram/callback?code=oauth-code&state=state-test"
    )

    assert response.status_code == 302
    assert len(reconnect_calls) == 1
    assert reconnect_calls[0]["workspace_id"] == "workspace-test-id"
    assert reconnect_calls[0]["platform"] == "Instagram"
    assert reconnect_calls[0]["external_account_id"] == "ig-123"
    assert reconnect_calls[0]["username"] == "pmw_test"
    assert reconnect_calls[0]["encrypted_token"] == "encrypted:long-token"
    assert connection.committed is True
    assert connection.rolled_back is False
    assert connection.closed is True

    with client.session_transaction() as sess:
        assert "instagram_oauth_state" not in sess
        assert "instagram_oauth_workspace" not in sess

def test_facebook_page_selection_reconnects_existing_identity(oauth_client, monkeypatch):
    client, connection = oauth_client
    cursor = connection.fake_cursor

    cursor.fetchall = lambda: [
        ("page-123", "PMW Facebook Page", "encrypted-page-token")
    ]
    cursor.fetchone = lambda: (
        ("workspace-test-id", "trial")
        if "SELECT id, subscription_plan FROM workspaces" in cursor.query
        else None
    )

    class FakeCipher:
        def decrypt(self, value):
            assert value == b"encrypted-page-token"
            return b"mock-page-token"

    monkeypatch.setattr(auth, "_token_cipher", lambda: FakeCipher())
    monkeypatch.setattr(auth, "has_social_account_slot", lambda *a, **k: True)
    monkeypatch.setattr(auth.requests, "get", lambda *a, **k: FakeResponse({}))
    monkeypatch.setattr(auth, "_sync_facebook_metrics", lambda *a, **k: False)

    reconnect_calls = []

    def fake_reconnect(cur, **kwargs):
        reconnect_calls.append(kwargs)
        return "existing-facebook-social-id"

    monkeypatch.setattr(auth, "reconnect_social_account", fake_reconnect)

    def unexpected_upsert(*args, **kwargs):
        pytest.fail("Não deveria criar uma nova identidade Facebook.")

    monkeypatch.setattr(auth, "upsert_social_account", unexpected_upsert)

    selector = "facebook-selector-test"
    csrf = "csrf-token-for-facebook-test"

    with client.session_transaction() as sess:
        sess["facebook_oauth_selector"] = selector
        sess["csrf_token"] = csrf

    response = client.post(
        "/oauth/facebook/select",
        data={
            "selector": selector,
            "page_id": "page-123",
            "csrf_token": csrf,
        },
    )

    assert response.status_code == 302
    assert len(reconnect_calls) == 1
    assert reconnect_calls[0]["workspace_id"] == "workspace-test-id"
    assert reconnect_calls[0]["platform"] == "Facebook"
    assert reconnect_calls[0]["external_account_id"] == "page-123"
    assert reconnect_calls[0]["username"] == "page-123"
    assert reconnect_calls[0]["display_name"] == "PMW Facebook Page"
    assert reconnect_calls[0]["encrypted_token"] == "encrypted-page-token"
    assert connection.committed is True
    assert connection.rolled_back is False
    assert connection.closed is True

    with client.session_transaction() as sess:
        assert "facebook_oauth_selector" not in sess
