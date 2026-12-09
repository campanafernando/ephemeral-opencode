"""SEC1 P0 hardening: login limiter, uniform 401, no browser password in HTML,
audit log without secrets, session nonce rotation/revocation."""

import logging

import pytest

FAKE_BROWSER_PASSWORD = "fake-browser-secret-must-not-leak"


@pytest.fixture(autouse=True)
def _clean_limiter(panel, monkeypatch):
    panel.login_limiter.reset()
    with panel._REVOKED_LOCK:
        panel._REVOKED_NONCES.clear()
    monkeypatch.setattr(panel, "LOGIN_DELAY_BASE_SECONDS", 0.0)
    yield
    panel.login_limiter.reset()
    with panel._REVOKED_LOCK:
        panel._REVOKED_NONCES.clear()


def _fail(client, panel):
    return client.post("/login", data={"cpf": panel.PANEL_CPF, "password": "wrong-password"})


# ----- limiter unit behavior -------------------------------------------------

def test_lockout_after_5_consecutive_and_expiry(panel):
    limiter = panel.LoginLimiter()
    for _ in range(5):
        limiter.record_failure("203.0.113.1", now=1000.0)
    blocked, retry = limiter.check("203.0.113.1", now=1000.0)
    assert blocked is True
    assert 0 < retry <= 900
    blocked, retry = limiter.check("203.0.113.1", now=1000.0 + 901)
    assert blocked is False and retry == 0


def test_global_limit_blocks_other_ips(panel):
    limiter = panel.LoginLimiter()
    for i in range(5):
        limiter.record_failure(f"203.0.113.{i + 1}", now=2000.0)
    blocked, retry = limiter.check("198.51.100.9", now=2000.0)
    assert blocked is True and retry > 0


def test_hour_limit_blocks(panel):
    limiter = panel.LoginLimiter()
    stamp = 3000.0
    for _ in range(20):
        limiter.record_failure("203.0.113.7", now=stamp)
        stamp += 61.0  # stay under 5/min, accumulate 20/h
    blocked, _ = limiter.check("203.0.113.7", now=stamp)
    assert blocked is True


def test_success_resets_per_ip_but_not_global(panel):
    limiter = panel.LoginLimiter()
    for _ in range(4):
        limiter.record_failure("203.0.113.1", now=4000.0)
    limiter.record_success("203.0.113.1")
    blocked, _ = limiter.check("203.0.113.1", now=4000.0)
    assert blocked is False
    # Global bucket kept the 4 failures: one more from another IP locks all.
    limiter.record_failure("203.0.113.2", now=4000.0)
    blocked, _ = limiter.check("203.0.113.3", now=4000.0)
    assert blocked is True


def test_progressive_delay(panel, monkeypatch):
    monkeypatch.setattr(panel, "LOGIN_DELAY_BASE_SECONDS", 0.5)
    monkeypatch.setattr(panel, "LOGIN_DELAY_MAX_SECONDS", 4.0)
    limiter = panel.LoginLimiter()
    delays = [limiter.record_failure("203.0.113.1", now=5000.0 + i)[1] for i in range(6)]
    assert delays == [0.5, 1.0, 2.0, 4.0, 4.0, 4.0]


# ----- HTTP behavior ----------------------------------------------------------

def test_uniform_401_wrong_password_wrong_cpf_and_locked(panel, client):
    wrong_password = client.post(
        "/login", data={"cpf": panel.PANEL_CPF, "password": "wrong-password"}
    )
    wrong_cpf = client.post(
        "/login", data={"cpf": "000.000.000-00", "password": panel.PANEL_PASSWORD}
    )
    for resp in (wrong_password, wrong_cpf):
        assert resp.status_code == 401
        assert "CPF ou senha inválidos." in resp.text
        assert "set-cookie" not in resp.headers or "panel_session=" not in resp.headers.get("set-cookie", "")
    # Drive to lockout (2 failures above + 3 = 5 consecutive), then even the
    # correct password gets the same uniform 401 body plus Retry-After.
    for _ in range(3):
        _fail(client, panel)
    locked = client.post(
        "/login", data={"cpf": panel.PANEL_CPF, "password": panel.PANEL_PASSWORD}
    )
    assert locked.status_code == 401
    assert "CPF ou senha inválidos." in locked.text
    assert 0 < int(locked.headers["retry-after"]) <= 900


def test_normal_login_with_fake_config(panel, client):
    response = client.post(
        "/login", data={"cpf": panel.PANEL_CPF, "password": panel.PANEL_PASSWORD}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_no_browser_password_in_dashboard(panel, auth_client, monkeypatch):
    monkeypatch.setattr(panel, "BROWSER_PASSWORD", FAKE_BROWSER_PASSWORD)

    async def current():
        return {"url": "https://helper.test", "kind": "server", "one_time": False}

    async def health():
        return {"reachable": True, "status": "ok"}

    async def browser():
        return {"ok": True, "browser": "Chromium"}

    monkeypatch.setattr(panel, "_safe_current", current)
    monkeypatch.setattr(panel, "_safe_health", health)
    monkeypatch.setattr(panel, "_safe_browser", browser)
    response = auth_client.get("/")
    assert response.status_code == 200
    assert FAKE_BROWSER_PASSWORD not in response.text
    assert "browserPassword" not in response.text
    assert "copyBrowserPassword" not in response.text
    assert "configurada no Railway" in response.text
    assert "Browser" in response.text  # browser card still rendered


def test_session_nonce_rotation_and_revocation(panel):
    token1 = panel.sign_session(panel._session_cpf())
    token2 = panel.sign_session(panel._session_cpf())
    assert token1 != token2  # nonce rotates per login
    assert panel.verify_session(token1) is True
    assert panel.verify_session(token2) is True
    assert panel.revoke_session(token1) is True
    assert panel.verify_session(token1) is False
    assert panel.verify_session(token2) is True  # other session unaffected
    assert panel.revoke_session("garbage.token") is False


def test_logout_revokes_session(panel, auth_client):
    token = auth_client.cookies.get(panel.SESSION_COOKIE) or auth_client.headers["Cookie"].split("=", 1)[1]
    assert panel.verify_session(token) is True
    response = auth_client.get("/logout")
    assert response.status_code == 303
    assert panel.verify_session(token) is False


def test_audit_log_has_no_password_or_cpf(panel, client, caplog):
    with caplog.at_level(logging.INFO, logger="panel"):
        _fail(client, panel)
        client.post("/login", data={"cpf": panel.PANEL_CPF, "password": panel.PANEL_PASSWORD})
    audit = [r.getMessage() for r in caplog.records if "login_audit" in r.getMessage()]
    assert any("result=failure" in line for line in audit)
    assert any("result=success" in line for line in audit)
    assert all("ip_hash=" in line for line in audit)
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert panel.PANEL_PASSWORD not in everything
    assert "wrong-password" not in everything
    assert panel.PANEL_CPF not in everything
    assert panel.PANEL_CPF_DIGITS not in everything
