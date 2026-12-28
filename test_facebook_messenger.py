from datetime import datetime, timezone
from flask import Flask

import facebook_messenger


class InboxCursor:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.query = query
        self.params = params

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return ()


class InboxConnection:
    def __init__(self, rows):
        self.rows = rows
        self.closed = False

    def cursor(self):
        return InboxCursor(self.rows)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        self.closed = True


def inbox_client(monkeypatch, rows=None):
    rows = rows if rows is not None else [
        (
            "987654321",
            "Hello, I need help with my order.",
            "text",
            datetime(2026, 12, 28, 9, 30, tzinfo=timezone.utc),
            "inbound",
            "received",
        )
    ]
    connection = InboxConnection(rows)
    account = ("account-row-id", "123456789", "PMW Business Page",
               "encrypted-token", "workspace-id")

    monkeypatch.setattr(facebook_messenger, "require_permission",
                        lambda permission: lambda view: view)
    monkeypatch.setattr(facebook_messenger, "_workspace_account",
                        lambda workspace_slug, account_id=None: account)
    monkeypatch.setattr(facebook_messenger, "get_connection", lambda: connection)
    monkeypatch.setattr(
        facebook_messenger,
        "_load_sender_profiles",
        lambda account, workspace_id, account_id, rows: {
            "987654321": {
                "name": "Alex Customer",
                "picture": "https://example.com/profile.jpg",
            }
        },
    )

    app = Flask(__name__)
    app.secret_key = "test-only-secret"
    app.add_url_rule("/login", "login", lambda: "login")
    facebook_messenger.register_facebook_messenger(app)
    app.config.update(TESTING=True)
    client = app.test_client()
    with client.session_transaction() as session:
        session.update({
            "authenticated": True,
            "workspace_slug": "workspace-test",
            "workspace_id": "workspace-id",
            "role": "owner",
        })
    return client, connection


def test_messenger_inbox_renders_english_page_identity_and_live_contact_profile(monkeypatch):
    client, connection = inbox_client(monkeypatch)

    response = client.get("/facebook/messenger/inbox?account=account-row-id&lang=en")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert '<html lang="en">' in page
    assert "Facebook Messenger — Inbox" in page
    assert "PMW Business Page" in page
    assert "Alex Customer" in page
    assert "https://example.com/profile.jpg" in page
    assert "Hello, I need help with my order." in page
    assert "Received" in page
    assert "Search by PSID or message" in page
    assert "Enable this Page webhook" in page
    assert "Back to Communication Centre" in page
    assert "Caixa de Entrada" not in page
    assert "Pesquisar por PSID" not in page
    assert connection.closed


def test_messenger_inbox_keeps_english_after_enabling_page_webhook(monkeypatch):
    client, _ = inbox_client(monkeypatch)
    monkeypatch.setattr(
        facebook_messenger, "_subscribe_page",
        lambda account: {"success": True},
    )

    client.get("/facebook/messenger/inbox?account=account-row-id&lang=en")
    with client.session_transaction() as session:
        csrf = session["facebook_messenger_csrf"]

    response = client.post(
        "/facebook/messenger/inbox?lang=en",
        data={
            "csrf_token": csrf,
            "account": "account-row-id",
            "action": "subscribe",
            "lang": "en",
        },
    )

    assert response.status_code == 302
    assert "lang=en" in response.headers["Location"]
    assert "Webhook" in response.headers["Location"]



def test_messenger_missing_page_state_is_english(monkeypatch):
    client, _ = inbox_client(monkeypatch)
    monkeypatch.setattr(facebook_messenger, "_workspace_account", lambda workspace_slug, account_id=None: None)

    response = client.get("/facebook/messenger/inbox?lang=en")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "<html lang='en'>" in page
    assert "No Facebook Page is connected to this workspace." in page
    assert "Back" in page
    assert "Não existe uma Página" not in page


def test_messenger_csrf_error_is_english_when_requested(monkeypatch):
    client, _ = inbox_client(monkeypatch)

    response = client.post(
        "/facebook/messenger/inbox?lang=en",
        data={"account": "account-row-id", "lang": "en", "csrf_token": "invalid"},
    )

    assert response.status_code == 400
    assert response.get_data(as_text=True) == "The request is invalid or has expired. Refresh the page."


def test_messenger_missing_page_state_is_english(monkeypatch):
    client, _ = inbox_client(monkeypatch)
    monkeypatch.setattr(
        facebook_messenger, "_workspace_account",
        lambda workspace_slug, account_id=None: None,
    )

    response = client.get("/facebook/messenger/inbox?lang=en")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "<html lang='en'>" in page
    assert "No Facebook Page is connected to this workspace." in page
    assert "Back" in page
    assert "Não existe uma Página" not in page


def test_messenger_csrf_error_is_english_when_requested(monkeypatch):
    client, _ = inbox_client(monkeypatch)
    response = client.post(
        "/facebook/messenger/inbox?lang=en",
        data={"account": "account-row-id", "lang": "en", "csrf_token": "invalid"},
    )
    assert response.status_code == 400
    assert response.get_data(as_text=True) == "The request is invalid or has expired. Refresh the page."
