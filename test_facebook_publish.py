from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet
from flask import Flask

import facebook_publish
import security_rbac
from security_rbac import credential_fingerprint


class PageCursor:
    def __init__(self, page):
        self.page = page

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params):
        self.query, self.params = query, params

    def fetchone(self):
        if self.params == ("page-own", "workspace-test"):
            return self.page
        return None

    def fetchall(self):
        return [self.page]


class PageConnection:
    def __init__(self, page):
        self.page = page
        self.closed = False

    def cursor(self):
        return PageCursor(self.page)

    def close(self):
        self.closed = True


@pytest.fixture
def publish_client(monkeypatch):
    cipher = Fernet(Fernet.generate_key())
    encrypted = cipher.encrypt(b"page-token").decode()
    page = ("page-own", "123456", encrypted)
    connection = PageConnection(page)

    import database

    class IdentityCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            self.query, self.params = query, params

        def fetchone(self):
            return ("owner", "workspace-test-id", True, "workspace-test", "test-password-hash", None, None)

    class IdentityConnection:
        def cursor(self):
            return IdentityCursor()

        def close(self):
            pass

    monkeypatch.setattr(database, "get_connection", lambda: IdentityConnection())
    monkeypatch.setenv("ADMIN_USERNAME", "test-admin")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", "admin-hash-test")
    app = Flask(__name__)
    app.secret_key = "test-only-secret"
    app.add_url_rule("/login", "login", lambda: "login")
    facebook_publish.register_facebook_publish_route(app, lambda: connection, lambda: cipher)
    app.config.update(TESTING=True)
    with app.test_client() as client:
        yield client, connection


def login(client, role="owner"):
    with client.session_transaction() as sess:
        sess.update({
            "authenticated": True,
            "username": "test-admin",
            "user_id": "user-test-id",
            "workspace_id": "workspace-test-id",
            "workspace_slug": "workspace-test",
            "role": role,
            "credential_fingerprint": credential_fingerprint("test-password-hash", "test-only-secret"),
        })


def meta_response(payload, status=200):
    response = Mock()
    response.ok = 200 <= status < 400
    response.status_code = status
    response.json.return_value = payload
    return response


def csrf(client):
    response = client.get("/facebook/publish")
    assert response.status_code == 200
    with client.session_transaction() as sess:
        return sess.get("csrf_token")


def test_publish_page_is_reachable_and_identifies_workspace_page(publish_client):
    client, _ = publish_client
    login(client)
    response = client.get("/facebook/publish")
    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Publicar no Facebook" in page
    assert "PMW" in page


def test_publish_page_supports_english_review_language(publish_client):
    client, _ = publish_client
    login(client)
    response = client.get("/facebook/publish?lang=en")
    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert '<html lang="en">' in page
    assert "Publish to Facebook" in page
    assert "Post caption" in page
    assert "Publish to Page" in page
    assert "Facebook Page" in page


def test_user_without_publishing_create_is_forbidden(publish_client, monkeypatch):
    client, _ = publish_client
    login(client)
    monkeypatch.setattr(
        security_rbac,
        "refresh_session_identity",
        lambda current_session: (current_session.update({"role": "viewer"}) is None),
    )
    calls = []
    monkeypatch.setattr(facebook_publish.requests, "post", lambda *a, **k: calls.append(a))
    response = client.post("/facebook/publish", data={
        "csrf_token": "not-needed-before-authorization", "page": "page-own", "message": "Test"
    })
    assert response.status_code == 403
    assert not calls


def test_text_publication_uses_selected_workspace_page_and_bearer_token(publish_client, monkeypatch):
    client, connection = publish_client
    login(client)
    token = csrf(client)
    calls = {}

    def fake_post(url, **kwargs):
        calls.update(url=url, **kwargs)
        return meta_response({"id": "123456_789"})

    monkeypatch.setattr(facebook_publish.requests, "post", fake_post)
    response = client.post("/facebook/publish", data={
        "csrf_token": token, "page": "page-own", "message": "Publicação de teste"
    })
    assert response.status_code == 303
    assert "/facebook/publish" in response.headers["Location"]
    assert calls["url"].endswith("/123456/feed")
    assert calls["headers"]["Authorization"] == "Bearer page-token"
    assert calls["data"] == {"message": "Publicação de teste"}
    assert connection.closed


def test_invalid_csrf_is_rejected_without_calling_meta(publish_client, monkeypatch):
    client, _ = publish_client
    login(client)
    calls = []
    monkeypatch.setattr(facebook_publish.requests, "post", lambda *a, **k: calls.append(a))
    response = client.post("/facebook/publish", data={
        "csrf_token": "invalid", "page": "page-own", "message": "Test"
    })
    assert response.status_code == 400
    assert not calls


def test_page_from_another_workspace_is_rejected(publish_client, monkeypatch):
    client, _ = publish_client
    login(client)
    token = csrf(client)
    calls = []
    monkeypatch.setattr(facebook_publish.requests, "post", lambda *a, **k: calls.append(a))
    response = client.post("/facebook/publish", data={
        "csrf_token": token, "page": "page-foreign", "message": "Test"
    })
    assert response.status_code == 404
    assert not calls


@pytest.mark.parametrize("mime,body", [
    ("image/jpeg", b"not-a-jpeg"),
    ("image/png", b"not-a-png"),
    ("image/gif", b"not-a-gif"),
])
def test_image_signature_must_match_declared_mime(publish_client, monkeypatch, mime, body):
    from io import BytesIO
    client, _ = publish_client
    login(client)
    token = csrf(client)
    calls = []
    monkeypatch.setattr(facebook_publish.requests, "post", lambda *a, **k: calls.append(a))
    response = client.post("/facebook/publish", data={
        "csrf_token": token, "page": "page-own", "message": "Test",
        "image": (BytesIO(body), "image.bin", mime)
    }, content_type="multipart/form-data")
    assert response.status_code == 400
    assert not calls


def test_valid_image_publication_uses_photos_endpoint(publish_client, monkeypatch):
    from io import BytesIO

    client, _ = publish_client
    login(client)
    token = csrf(client)
    calls = {}

    def fake_post(url, **kwargs):
        calls.update(url=url, **kwargs)
        return meta_response({"id": "123456_987"})

    monkeypatch.setattr(facebook_publish.requests, "post", fake_post)
    png = b"\x89PNG\r\n\x1a\n" + b"valid-test-image-data"
    response = client.post("/facebook/publish", data={
        "csrf_token": token,
        "page": "page-own",
        "message": "Imagem de teste",
        "image": (BytesIO(png), "test.png", "image/png"),
    }, content_type="multipart/form-data")

    assert response.status_code == 303
    assert calls["url"].endswith("/123456/photos")
    assert calls["headers"]["Authorization"] == "Bearer page-token"
    assert calls["data"] == {"caption": "Imagem de teste"}
    assert calls["files"]["source"][0] == "test.png"
    assert calls["files"]["source"][2] == "image/png"
    assert calls["files"]["source"][1] == png


def test_image_over_10mb_is_rejected(publish_client, monkeypatch):
    from io import BytesIO

    client, _ = publish_client
    login(client)
    token = csrf(client)
    calls = []
    monkeypatch.setattr(facebook_publish.requests, "post", lambda *a, **k: calls.append(a))
    png = b"\x89PNG\r\n\x1a\n" + (b"x" * (facebook_publish.MAX_IMAGE_BYTES))
    response = client.post("/facebook/publish", data={
        "csrf_token": token,
        "page": "page-own",
        "message": "Imagem grande",
        "image": (BytesIO(png), "large.png", "image/png"),
    }, content_type="multipart/form-data")

    assert response.status_code == 400
    assert "10 MB" in response.get_data(as_text=True)
    assert not calls


def test_meta_rejection_is_not_reported_as_success(publish_client, monkeypatch):
    client, _ = publish_client
    login(client)
    token = csrf(client)
    monkeypatch.setattr(facebook_publish.requests, "post", lambda *a, **k: meta_response(
        {"error": {"code": 200}}, 403
    ))
    response = client.post("/facebook/publish", data={
        "csrf_token": token, "page": "page-own", "message": "Test"
    })
    assert response.status_code == 502
    assert "não confirmou" in response.get_data(as_text=True)


def test_meta_timeout_warns_against_blind_retry(publish_client, monkeypatch):
    client, _ = publish_client
    login(client)
    token = csrf(client)

    def timeout(*args, **kwargs):
        raise facebook_publish.requests.Timeout()

    monkeypatch.setattr(facebook_publish.requests, "post", timeout)
    response = client.post("/facebook/publish", data={
        "csrf_token": token, "page": "page-own", "message": "Test"
    })
    assert response.status_code == 504
    assert "antes de repetir" in response.get_data(as_text=True)



def test_publish_validation_errors_are_english_when_requested(publish_client):
    client, _ = publish_client
    login(client)
    token = csrf(client)
    response = client.post("/facebook/publish", data={
        "csrf_token": token,
        "page": "page-own",
        "lang": "en",
        "message": "",
    })
    assert response.status_code == 400
    assert response.get_data(as_text=True) == "Enter a message or choose an image."


def test_publish_validation_errors_are_english_when_requested(publish_client):
    client, _ = publish_client
    login(client)
    token = csrf(client)
    response = client.post("/facebook/publish", data={
        "csrf_token": token,
        "page": "page-own",
        "lang": "en",
        "message": "",
    })
    assert response.status_code == 400
    assert response.get_data(as_text=True) == "Enter a message or choose an image."
