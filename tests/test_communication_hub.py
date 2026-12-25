from flask import Flask

import communication_hub
import security_rbac


def _client(monkeypatch):
    app = Flask(__name__)
    app.secret_key = "communication-hub-test-secret"
    app.config.update(TESTING=True)

    @app.get("/login")
    def login():
        return "login", 200

    monkeypatch.setattr(communication_hub, "refresh_session_identity", lambda current_session: True)
    monkeypatch.setattr(communication_hub, "_load_platform_metrics", lambda workspace_slug: {
        "Facebook": {"views": None, "reach": None, "interactions": None, "snapshot_date": None},
        "Instagram": {"views": None, "reach": None, "interactions": None, "snapshot_date": None},
    })
    communication_hub.register_communication_hub(app)
    return app.test_client()


def test_communication_hub_requires_login(monkeypatch):
    client = _client(monkeypatch)

    response = client.get("/comunicacao")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")


def test_communication_hub_shows_existing_channels(monkeypatch):
    client = _client(monkeypatch)
    with client.session_transaction() as current_session:
        current_session["authenticated"] = True
        current_session["role"] = "owner"
        current_session["workspace_slug"] = "pmw-consultoria"

    response = client.get("/comunicacao")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "Centro de Comunicação" in page
    assert "Workspace: pmw-consultoria" in page
    assert "/whatsapp/inbox" in page
    assert "/facebook/messenger/inbox" in page
    assert "/instagram/inbox" in page
    assert "/whatsapp/analytics" in page
    assert "Publicações do Facebook" in page
    assert "/facebook/posts" in page
    assert "/facebook/publish" in page
    assert "Nova publicação" in page
    assert page.index("<section class='publishing'>") < page.index("<section class='metrics-section'>")


def test_communication_hub_escapes_workspace_label(monkeypatch):
    client = _client(monkeypatch)
    with client.session_transaction() as current_session:
        current_session["authenticated"] = True
        current_session["role"] = "owner"
        current_session["workspace_slug"] = "<script>alert(1)</script>"

    response = client.get("/comunicacao")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>alert(1)</script>" not in page


def test_communication_hub_hides_analytics_and_publications_without_permission(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(
        communication_hub, "has_permission",
        lambda role, permission: permission == "messaging.read",
    )
    with client.session_transaction() as current_session:
        current_session["authenticated"] = True
        current_session["role"] = "owner"
        current_session["workspace_slug"] = "pmw-consultoria"

    response = client.get("/comunicacao")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "/whatsapp/analytics" not in page
    assert "/facebook/posts" not in page
    assert "Publicações do Facebook" not in page


def test_communication_hub_allows_analyst_without_messaging_access(monkeypatch):
    client = _client(monkeypatch)
    with client.session_transaction() as current_session:
        current_session["authenticated"] = True
        current_session["role"] = "analyst"
        current_session["workspace_slug"] = "pmw-consultoria"

    response = client.get("/comunicacao")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "Centro de Comunicação" in page
    assert "/whatsapp/analytics" in page
    assert "DESEMPENHO E MÉTRICAS" in page
    assert "Insights das redes sociais" in page
    assert "Facebook" in page and "Instagram" in page
    assert "pessoas únicas" in page.lower() and "alcance único" in page.lower()
    assert "/facebook/posts" in page
    assert "/facebook/publish" not in page
    assert "Nova publicação" not in page
    assert "/whatsapp/inbox" not in page
    assert "/facebook/messenger/inbox" not in page
    assert "/instagram/inbox" not in page


def test_communication_hub_denies_user_without_any_section_permission(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(communication_hub, "has_permission", lambda role, permission: False)
    with client.session_transaction() as current_session:
        current_session["authenticated"] = True
        current_session["role"] = "analyst"
        current_session["workspace_slug"] = "pmw-consultoria"

    response = client.get("/comunicacao")

    assert response.status_code == 403


def test_communication_hub_displays_existing_platform_snapshots(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(
        communication_hub,
        "_load_platform_metrics",
        lambda workspace_slug: {
            "Facebook": {
                "views": 12500,
                "reach": 3400,
                "interactions": 215,
                "snapshot_date": "2026-12-05",
            },
            "Instagram": {
                "views": 18700,
                "reach": 9200,
                "interactions": 640,
                "snapshot_date": "2026-12-05",
            },
        },
    )
    with client.session_transaction() as current_session:
        current_session["authenticated"] = True
        current_session["role"] = "analyst"
        current_session["workspace_slug"] = "pmw-consultoria"

    response = client.get("/comunicacao")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "12 500" in page
    assert "3 400" in page
    assert "18 700" in page
    assert "9 200" in page
    assert "Facebook: 2026-12-05" in page
    assert "Instagram: 2026-12-05" in page
    assert "Visão consolidada — últimos 28 dias" in page
    assert "sem comparação directa" in page
    assert "não somar nem criar rankings" in page
    assert "Sem snapshot recente disponível" not in page


def test_communication_hub_hides_social_metrics_without_analytics_permission(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(
        communication_hub,
        "has_permission",
        lambda role, permission: permission == "messaging.read",
    )
    with client.session_transaction() as current_session:
        current_session["authenticated"] = True
        current_session["role"] = "owner"
        current_session["workspace_slug"] = "pmw-consultoria"

    response = client.get("/comunicacao")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "DESEMPENHO E MÉTRICAS" not in page
    assert "Insights das redes sociais" not in page


def test_communication_hub_shows_publish_action_only_with_create_permission(monkeypatch):
    client = _client(monkeypatch)
    with client.session_transaction() as current_session:
        current_session["authenticated"] = True
        current_session["role"] = "editor"
        current_session["workspace_slug"] = "pmw-consultoria"

    response = client.get("/comunicacao")
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "/facebook/posts" in page
    assert "/facebook/publish" in page
    assert "Nova publicação" in page
