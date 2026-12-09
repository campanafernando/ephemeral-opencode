"""Characterization tests for the panel auth/session surface.

These tests pin the panel's current behavior as implemented in
panel/app.py. They are not assertions about desired behavior: surprising
outcomes are recorded here verbatim so future changes can be reviewed
against them deliberately.
"""

import time

PAIRING_URL = "https://helper.test/auth/connect/CODE123"
BASE_URL = "https://helper.test"


def test_session_roundtrip(panel):
    token = panel.sign_session(panel._session_cpf())
    assert panel.verify_session(token) is True


def test_session_tampered_signature_and_body_rejected(panel):
    body, signature = panel.sign_session(panel._session_cpf()).rsplit(".", 1)
    flipped_signature = ("A" if signature[0] != "A" else "B") + signature[1:]
    flipped_body = ("A" if body[0] != "A" else "B") + body[1:]
    assert panel.verify_session(f"{body}.{flipped_signature}") is False
    assert panel.verify_session(f"{flipped_body}.{signature}") is False


def test_session_time_window(panel):
    now = int(time.time())
    expired = panel.sign_session(panel._session_cpf(), issued_at=now - panel.SESSION_TTL - 1)
    future = panel.sign_session(panel._session_cpf(), issued_at=now + 301)
    within_skew = panel.sign_session(panel._session_cpf(), issued_at=now + 120)
    assert panel.verify_session(expired) is False
    assert panel.verify_session(future) is False
    assert panel.verify_session(within_skew) is True


def test_session_missing_and_garbage_rejected(panel):
    for token in (None, "", "garbage", "abc.def", "no-dot-at-all"):
        assert panel.verify_session(token) is False


def test_credentials_ok_accepts_formatted_and_digits(panel):
    assert panel.credentials_ok(panel.PANEL_CPF, panel.PANEL_PASSWORD) is True
    assert panel.credentials_ok(panel.PANEL_CPF_DIGITS, panel.PANEL_PASSWORD) is True


def test_credentials_ok_rejections(panel, monkeypatch):
    assert panel.credentials_ok(panel.PANEL_CPF, "wrong-password") is False
    assert panel.credentials_ok("000.000.000-00", panel.PANEL_PASSWORD) is False
    monkeypatch.setattr(panel, "CONFIGURED", False)
    assert panel.credentials_ok(panel.PANEL_CPF, panel.PANEL_PASSWORD) is False


def test_login_success_redirects_and_sets_cookie_flags(panel, client):
    response = client.post(
        "/login",
        data={"cpf": panel.PANEL_CPF, "password": panel.PANEL_PASSWORD},
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    set_cookie = response.headers["set-cookie"]
    lowered = set_cookie.lower()
    assert set_cookie.startswith(f"{panel.SESSION_COOKIE}=")
    assert "httponly" in lowered
    assert "samesite=lax" in lowered
    assert "secure" in lowered
    assert "max-age=604800" in lowered
    assert "path=/" in lowered


def test_login_wrong_password_rejected(panel, client):
    response = client.post(
        "/login",
        data={"cpf": panel.PANEL_CPF, "password": "wrong-password"},
    )
    assert response.status_code == 401
    assert f"{panel.SESSION_COOKIE}=" not in response.headers.get("set-cookie", "")


def test_login_wrong_cpf_rejected(panel, client):
    response = client.post(
        "/login",
        data={"cpf": "000.000.000-00", "password": panel.PANEL_PASSWORD},
    )
    assert response.status_code == 401
    assert f"{panel.SESSION_COOKIE}=" not in response.headers.get("set-cookie", "")


def test_login_unconfigured_returns_503(panel, client, monkeypatch):
    monkeypatch.setattr(panel, "CONFIGURED", False)
    response = client.post(
        "/login",
        data={"cpf": panel.PANEL_CPF, "password": panel.PANEL_PASSWORD},
    )
    assert response.status_code == 503


def test_logout_redirects_and_clears_cookie(panel, auth_client):
    response = auth_client.get("/logout")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    set_cookie = response.headers.get("set-cookie", "")
    assert set_cookie.startswith(f"{panel.SESSION_COOKIE}=")
    lowered = set_cookie.lower()
    assert "max-age=0" in lowered or "1970" in set_cookie


def test_dashboard_redirects_when_unauthenticated(client):
    response = client.get("/")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_page_redirects_when_authenticated(auth_client):
    response = auth_client.get("/login")
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_api_current_requires_valid_session(panel, client):
    assert client.get("/api/current").status_code == 401
    client.headers["Cookie"] = f"{panel.SESSION_COOKIE}=tampered.token"
    assert client.get("/api/current").status_code == 401


def test_new_link_requires_auth_before_header_check(client):
    assert client.post("/api/new-link").status_code == 401
    assert client.post(
        "/api/new-link", headers={"X-Requested-With": "panel"}
    ).status_code == 401


def test_new_link_requires_panel_header(auth_client):
    assert auth_client.post("/api/new-link").status_code == 403
    assert auth_client.post(
        "/api/new-link", headers={"X-Requested-With": "other"}
    ).status_code == 403


def test_new_link_happy_path(panel, auth_client, monkeypatch):
    async def fake_helper():
        return {
            "url": PAIRING_URL,
            "base_url": BASE_URL,
            "kind": "pairing",
            "one_time": True,
            "expires_in": 300,
            "expires_at": "2026-12-06T12:00:00+00:00",
            "created_at": "2026-12-06T11:55:00+00:00",
        }

    monkeypatch.setattr(panel, "request_helper_new_link", fake_helper)
    monkeypatch.setattr(panel, "qr_png_bytes", lambda url: b"fake-png")
    response = auth_client.post(
        "/api/new-link", headers={"X-Requested-With": "panel"}
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["url"] == PAIRING_URL
    assert payload["base_url"] == BASE_URL
    assert payload["kind"] == "pairing"
    assert payload["one_time"] is True
    assert payload["expires_in"] == 300
    assert payload["expires_at"] == "2026-12-06T12:00:00+00:00"
    assert payload["qr"].startswith("data:image/png;base64,")


def test_new_link_expires_in_clamped_to_300(panel, auth_client, monkeypatch):
    state = {"expires_in": 9999}

    async def fake_helper():
        return {
            "url": PAIRING_URL,
            "base_url": BASE_URL,
            "kind": "pairing",
            "one_time": True,
            "expires_in": state["expires_in"],
            "created_at": "2026-12-06T11:55:00+00:00",
        }

    monkeypatch.setattr(panel, "request_helper_new_link", fake_helper)
    monkeypatch.setattr(panel, "qr_png_bytes", lambda url: b"fake-png")
    for value in (9999, 5):
        state["expires_in"] = value
        response = auth_client.post(
            "/api/new-link", headers={"X-Requested-With": "panel"}
        )
        assert response.status_code == 200
        assert response.json()["expires_in"] == 300


def test_new_link_invalid_base_returns_502(panel, auth_client, monkeypatch):
    async def fake_helper():
        return {
            "url": "https://helper.test/some-path",
            "base_url": "not-a-url",
            "kind": "pairing",
            "one_time": True,
            "expires_in": 300,
        }

    monkeypatch.setattr(panel, "request_helper_new_link", fake_helper)
    response = auth_client.post(
        "/api/new-link", headers={"X-Requested-With": "panel"}
    )
    assert response.status_code == 502


def test_new_link_upstream_error_returns_502(panel, auth_client, monkeypatch):
    async def failing_helper():
        raise panel.UpstreamError("upstream unavailable")

    monkeypatch.setattr(panel, "request_helper_new_link", failing_helper)
    response = auth_client.post(
        "/api/new-link", headers={"X-Requested-With": "panel"}
    )
    assert response.status_code == 502


def test_api_current_success(panel, auth_client, monkeypatch):
    async def fake_current():
        return {
            "url": BASE_URL,
            "base_url": BASE_URL,
            "kind": "server",
            "one_time": False,
        }

    monkeypatch.setattr(panel, "fetch_current", fake_current)
    response = auth_client.get("/api/current")
    assert response.status_code == 200
    assert response.json()["url"] == BASE_URL


def test_api_current_errors_return_502(panel, auth_client, monkeypatch):
    async def no_url_current():
        return {"url": None, "kind": "server", "one_time": False}

    monkeypatch.setattr(panel, "fetch_current", no_url_current)
    assert auth_client.get("/api/current").status_code == 502

    async def failing_current():
        raise panel.UpstreamError("upstream unavailable")

    monkeypatch.setattr(panel, "fetch_current", failing_current)
    assert auth_client.get("/api/current").status_code == 502


def test_api_qr_rejects_invalid_url(auth_client):
    assert auth_client.get("/api/qr", params={"url": "ftp://example.test/x"}).status_code == 400
    assert auth_client.get("/api/qr", params={"url": ""}).status_code == 400


def test_api_qr_returns_png(panel, auth_client, monkeypatch):
    monkeypatch.setattr(panel, "qr_png_bytes", lambda url: b"fake-png")
    response = auth_client.get("/api/qr", params={"url": PAIRING_URL})
    assert response.status_code == 200
    assert response.content == b"fake-png"
    assert response.headers["content-type"].startswith("image/png")
    assert response.headers["cache-control"] == "no-store"


def test_health_endpoint_and_security_headers(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "opencode-panel"}
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert "max-age=31536000" in response.headers["strict-transport-security"]


def test_parse_link_payload_pairing_and_server(panel):
    pairing = panel.parse_link_payload({"url": PAIRING_URL, "expires_in": "300"})
    assert pairing["url"] == PAIRING_URL
    assert pairing["kind"] == "pairing"
    assert pairing["one_time"] is True
    assert pairing["base_url"] == BASE_URL
    assert pairing["expires_in"] == 300

    server = panel.parse_link_payload(
        {"url": BASE_URL, "kind": "server", "one_time": False}
    )
    assert server["kind"] == "server"
    assert server["one_time"] is False
    assert server["base_url"] == BASE_URL


def test_normalize_current_promotes_pairing_to_durable(panel):
    normalized = panel.normalize_current(
        {
            "url": PAIRING_URL,
            "base_url": BASE_URL,
            "kind": "pairing",
            "one_time": True,
            "expires_in": 300,
            "expires_at": "2026-12-06T12:00:00+00:00",
        }
    )
    assert normalized["url"] == BASE_URL
    assert normalized["base_url"] == BASE_URL
    assert normalized["kind"] == "server"
    assert normalized["one_time"] is False
    assert normalized["derived_from_pairing"] is True
    assert normalized["expires_in"] is None
    assert normalized["expires_at"] is None


def test_normalize_current_durable_url_clears_pairing_metadata(panel):
    normalized = panel.normalize_current(
        {
            "url": BASE_URL,
            "kind": "pairing",
            "one_time": True,
            "expires_in": 300,
            "expires_at": "2026-12-06T12:00:00+00:00",
        }
    )
    assert normalized["url"] == BASE_URL
    assert normalized["kind"] == "server"
    assert normalized["one_time"] is False
    assert normalized["expires_in"] is None
    assert normalized["expires_at"] is None
    assert "derived_from_pairing" not in normalized
