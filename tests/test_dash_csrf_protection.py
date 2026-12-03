import re

from flask import Flask, session

import auth


class FakeDashApp:
    def __init__(self):
        self.index_string = (
            "<!doctype html><html><head></head><body>"
            "{%renderer%}</body></html>"
        )

    def interpolate_index(self, *args, **kwargs):
        return self.index_string


def make_flask_app():
    app = Flask(__name__)
    app.secret_key = "test-dash-csrf-secret"
    app.config.update(TESTING=True)
    return app


def test_dash_index_exposes_a_session_bound_csrf_token_and_request_hook():
    app = make_flask_app()
    dash_app = FakeDashApp()

    with app.test_request_context("/"):
        auth._install_dash_csrf_support(dash_app)
        rendered = dash_app.interpolate_index()

    match = re.search(
        r'<meta name="pmw-csrf-token" content="([^"]+)">',
        rendered,
    )
    assert match
    assert len(match.group(1)) >= 32
    assert "X-CSRF-Token" in rendered
    assert "window.fetch" in rendered
    assert "XMLHttpRequest.prototype.send" in rendered


def test_dash_mutation_rejects_missing_csrf_token():
    app = make_flask_app()
    with app.test_request_context(
        "/_dash-update-component",
        method="POST",
        json={"output": "graph.figure"},
    ):
        session["csrf_token"] = "a" * 43
        response = auth._validate_dash_csrf_request()

    assert response[1] == 400


def test_dash_mutation_rejects_invalid_csrf_token():
    app = make_flask_app()
    with app.test_request_context(
        "/_dash-update-component",
        method="POST",
        headers={"X-CSRF-Token": "wrong-token"},
    ):
        session["csrf_token"] = "a" * 43
        response = auth._validate_dash_csrf_request()

    assert response[1] == 400


def test_dash_mutation_accepts_valid_session_csrf_token():
    app = make_flask_app()
    token = "b" * 43
    with app.test_request_context(
        "/_dash-update-component",
        method="POST",
        headers={"X-CSRF-Token": token},
    ):
        session["csrf_token"] = token
        response = auth._validate_dash_csrf_request()

    assert response is None


def test_dash_component_assets_are_not_treated_as_state_changes():
    app = make_flask_app()
    with app.test_request_context(
        "/_dash-component-suites/dash/dash-renderer/build/dash_renderer.v1.js",
        method="POST",
    ):
        response = auth._validate_dash_csrf_request()

    assert response is None


def test_non_dash_requests_are_not_changed_by_dash_csrf_validation():
    app = make_flask_app()
    with app.test_request_context("/account", method="POST"):
        response = auth._validate_dash_csrf_request()

    assert response is None
