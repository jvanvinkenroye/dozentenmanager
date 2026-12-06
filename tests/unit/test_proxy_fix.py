"""ProxyFix: rate limiting must see the real client address behind a proxy."""

import pytest

from app import create_app


@pytest.fixture
def make_app(monkeypatch):
    def _make(hops: str | None):
        if hops is None:
            monkeypatch.delenv("PROXY_FIX_HOPS", raising=False)
        else:
            monkeypatch.setenv("PROXY_FIX_HOPS", hops)
        app = create_app("testing")

        @app.route("/_remote")
        def _remote():
            from flask import request

            return request.remote_addr or ""

        return app

    return _make


def _get(app):
    return app.test_client().get(
        "/_remote",
        headers={"X-Forwarded-For": "203.0.113.7"},
        environ_base={"REMOTE_ADDR": "100.64.0.1"},
    )


def test_headers_ignored_by_default(make_app):
    assert _get(make_app(None)).get_data(as_text=True) == "100.64.0.1"


def test_forwarded_for_trusted_with_one_hop(make_app):
    assert _get(make_app("1")).get_data(as_text=True) == "203.0.113.7"
