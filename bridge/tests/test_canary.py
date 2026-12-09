"""Canary acceptance tests: auth, health/ready, notify, bots, session, prompt, sales."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.sales import empty_summary
from tests.conftest import INTERNAL, SALES
from tests.fakes import FakeStore, demo_bot, upstream_down


# --------------------------------------------------------------------------- #
# health / ready
# --------------------------------------------------------------------------- #
def test_health_is_open_and_exact(client):
    response = client.get("/health", headers={"Authorization": ""})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "opencode-thin-api"}


def test_ready_ok_when_pg_and_opencode_are_up(client):
    response = client.get("/ready", headers={"Authorization": ""})
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["checks"] == {"pg": "ok", "opencode": "ok", "telegram": "skipped"}


def test_ready_503_when_pg_down(client, store):
    store.pg_ok = False
    response = client.get("/ready", headers={"Authorization": ""})
    assert response.status_code == 503
    assert response.json()["checks"]["pg"] == "error"
    assert response.json()["ready"] is False


def test_ready_503_when_opencode_down(client, opencode):
    opencode.fail = upstream_down()
    response = client.get("/ready", headers={"Authorization": ""})
    assert response.status_code == 503
    assert response.json()["checks"]["opencode"] == "error"


# --------------------------------------------------------------------------- #
# auth
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "path,method",
    [
        ("/v1/bots", "get"),
        ("/v1/bots/demo", "get"),
        ("/v1/bots/demo/session/resolve", "post"),
        ("/v1/bots/demo/prompt", "post"),
        ("/v1/notify", "post"),
    ],
)
def test_internal_routes_require_bearer(client, path, method):
    client.headers.pop("Authorization")
    kwargs = {}
    if path.endswith("prompt") or path.endswith("notify"):
        kwargs["json"] = {"text": "x"} if path.endswith("prompt") else {
            "source": "s", "severity": "info", "title": "t", "dedupe_key": "k"
        }
    response = getattr(client, method)(path, **kwargs)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert response.headers.get("www-authenticate") == "Bearer"


def test_internal_route_rejects_wrong_token(client):
    response = client.get(
        "/v1/bots/demo", headers={"Authorization": "Bearer " + "x" * 40}
    )
    assert response.status_code == 401


def test_query_token_is_rejected(client):
    response = client.get("/v1/bots/demo?token=" + INTERNAL)
    assert response.status_code == 401
    assert "Authorization header" in response.json()["error"]["message"]


def test_sales_accepts_sales_token_and_internal_token(client, sales_auth):
    assert client.get("/api/sales/summary", headers=sales_auth).status_code == 200
    assert client.get(
        "/api/sales/summary", headers={"Authorization": "Bearer " + INTERNAL}
    ).status_code == 200


def test_sales_requires_token(client):
    response = client.get("/api/sales/summary", headers={"Authorization": ""})
    assert response.status_code == 401


# --------------------------------------------------------------------------- #
# notify
# --------------------------------------------------------------------------- #
def _notify_body(**over):
    body = {
        "source": "test",
        "severity": "warn",
        "title": "disk",
        "body": "usage high",
        "dedupe_key": "disk:hour:1",
        "bot_slug": "demo",
        "payload": {"pct": 91},
    }
    body.update(over)
    return body


def test_notify_writes_alert_and_outbox(client, store):
    response = client.post("/v1/notify", json=_notify_body())
    assert response.status_code == 202
    body = response.json()
    assert body["deduped"] is False
    assert body["alert_id"] == 1
    assert len(store.alert_rows) == 1
    assert list(store.outbox) == ["alert:disk:hour:1"]


def test_notify_is_idempotent_on_dedupe_key(client, store):
    first = client.post("/v1/notify", json=_notify_body()).json()
    second = client.post("/v1/notify", json=_notify_body()).json()
    assert first["alert_id"] == second["alert_id"]
    assert second["deduped"] is True
    assert len(store.alert_rows) == 1
    assert len(store.outbox) == 1


def test_notify_merges_target_into_payload(client, store):
    client.post("/v1/notify", json=_notify_body(target="telegram:ops"))
    assert store.alert_rows[0]["payload"]["target"] == "telegram:ops"


def test_notify_unknown_bot_is_404(client, store):
    response = client.post("/v1/notify", json=_notify_body(bot_slug="ghost"))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "bot_not_found"
    assert store.alert_rows == []


def test_notify_validation_error_shape(client):
    response = client.post("/v1/notify", json=_notify_body(severity="loud"))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


# --------------------------------------------------------------------------- #
# bots
# --------------------------------------------------------------------------- #
def test_list_bots_returns_registry(client, store):
    store.bots["alpha"] = demo_bot("alpha")
    response = client.get("/v1/bots")
    assert response.status_code == 200
    bots = response.json()["bots"]
    assert [b["slug"] for b in bots] == ["alpha", "demo"]
    assert bots[1]["default_model"] == "opencode-go/deepseek-v4.1-flash"
    assert bots[1]["current_session_id"] is None
    # no token leakage in public bot shape
    assert all("token" not in b for b in bots)


def test_get_bot_returns_registry(client):
    response = client.get("/v1/bots/demo")
    assert response.status_code == 200
    bot = response.json()["bot"]
    assert bot["slug"] == "demo"
    assert bot["default_model"] == "opencode-go/deepseek-v4.1-flash"
    assert bot["directory"] == "/root/agents/demo"
    assert bot["current_session_id"] is None


def test_get_unknown_bot_is_404(client):
    response = client.get("/v1/bots/ghost")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "bot_not_found"


def test_get_disabled_bot_still_returns_registry(client, store):
    store.bots["demo"] = demo_bot(enabled=False)
    response = client.get("/v1/bots/demo")
    assert response.status_code == 200
    assert response.json()["bot"]["enabled"] is False


# --------------------------------------------------------------------------- #
# session resolve
# --------------------------------------------------------------------------- #
def test_resolve_creates_session_once(client, store, opencode):
    response = client.post("/v1/bots/demo/session/resolve", json={})
    assert response.status_code == 200
    body = response.json()
    assert body["created"] is True
    assert body["session_id"].startswith("ses_")
    assert body["directory"] == "/root/agents/demo"
    assert len(opencode.created) == 1
    assert len(store.sessions["demo"]) == 1

    again = client.post("/v1/bots/demo/session/resolve", json={}).json()
    assert again["created"] is False
    assert again["session_id"] == body["session_id"]
    assert len(opencode.created) == 1


def test_resolve_recycle_retires_old_session(client, store, opencode):
    first = client.post("/v1/bots/demo/session/resolve", json={}).json()
    second = client.post(
        "/v1/bots/demo/session/resolve", json={"recycle": True}
    ).json()
    assert second["created"] is True
    assert second["session_id"] != first["session_id"]
    assert len(opencode.created) == 2
    rows = store.sessions["demo"]
    assert [r["is_current"] for r in rows] == [False, True]
    assert rows[0]["status"] == "recycled"


def test_resolve_honours_model_agent_directory(client, opencode):
    body = client.post(
        "/v1/bots/demo/session/resolve",
        json={"model": "m/x", "agent": "build", "directory": "/root/agents/other"},
    ).json()
    assert body["model"] == "m/x"
    assert body["agent"] == "build"
    assert body["directory"] == "/root/agents/other"
    assert opencode.created[0]["metadata"] == {"bot_slug": "demo", "epoch": 1}


def test_resolve_rejects_unsafe_directory(client):
    response = client.post(
        "/v1/bots/demo/session/resolve", json={"directory": "/root/../etc"}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_directory"


def test_resolve_unknown_bot_is_404(client):
    assert client.post("/v1/bots/ghost/session/resolve", json={}).status_code == 404


def test_resolve_disabled_bot_is_409(client, store):
    store.bots["demo"] = demo_bot(enabled=False)
    response = client.post("/v1/bots/demo/session/resolve", json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "bot_disabled"


def test_resolve_opencode_down_is_503(client, opencode, store):
    opencode.fail = upstream_down()
    response = client.post("/v1/bots/demo/session/resolve", json={})
    assert response.status_code == 503
    assert response.json()["error"]["retryable"] is True
    assert store.sessions == {}


# --------------------------------------------------------------------------- #
# prompt
# --------------------------------------------------------------------------- #
def _prompt(client, **body):
    return client.post("/v1/bots/demo/prompt", json={"text": "hello", **body})


def test_prompt_without_session_is_409(client):
    response = _prompt(client)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_session"


def test_prompt_proxies_with_generated_message_id(client, store, opencode):
    client.post("/v1/bots/demo/session/resolve", json={})
    response = _prompt(client, delivery="queue", metadata={"chat": 1})
    assert response.status_code == 200
    body = response.json()
    assert body["queued"] is True
    assert body["message_id"].startswith("msg_")
    assert opencode.prompts[0]["session_id"] == store.sessions["demo"][0][
        "opencode_session_id"
    ]
    assert opencode.prompts[0]["delivery"] == "queue"


def test_prompt_same_message_id_is_idempotent(client, opencode):
    client.post("/v1/bots/demo/session/resolve", json={})
    first = _prompt(client, message_id="msg_abc123").json()
    second = _prompt(client, message_id="msg_abc123").json()
    assert first["queued"] is True
    assert second["deduped"] is True
    assert second["message_id"] == "msg_abc123"
    assert len(opencode.prompts) == 1


def test_prompt_same_id_different_payload_is_409(client, opencode):
    client.post("/v1/bots/demo/session/resolve", json={})
    _prompt(client, message_id="msg_same", text="one")
    response = _prompt(client, message_id="msg_same", text="two")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "idempotency_conflict"
    assert len(opencode.prompts) == 1


def test_prompt_rejects_non_msg_id(client):
    client.post("/v1/bots/demo/session/resolve", json={})
    response = _prompt(client, message_id="1234")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_message_id"


def test_prompt_upstream_409_is_deduped_not_retried(client, opencode):
    client.post("/v1/bots/demo/session/resolve", json={})
    from app.opencode import UpstreamError

    opencode.fail = UpstreamError(409, "conflict")
    response = _prompt(client, message_id="msg_conflict")
    assert response.status_code == 200
    body = response.json()
    assert body["queued"] is False
    assert body["deduped"] is True


def test_prompt_opencode_down_is_503(client, opencode):
    client.post("/v1/bots/demo/session/resolve", json={})
    opencode.fail = upstream_down()
    response = _prompt(client, message_id="msg_down")
    assert response.status_code == 503
    assert response.json()["error"]["retryable"] is True


def test_prompt_unknown_bot_is_404(client):
    response = client.post("/v1/bots/ghost/prompt", json={"text": "hi"})
    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# sales
# --------------------------------------------------------------------------- #
def _seed_sales() -> list[tuple[str, str, int, datetime]]:
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=2)
    return [
        ("cakto", "approved", 1990, now),
        ("kiwify", "refunded", 4970, now),
        ("cakto", "approved", 1000, old),
    ]


def test_sales_summary_matches_panel_shape(client, store, sales_auth):
    store.sales = _seed_sales()
    response = client.get("/api/sales/summary", headers=sales_auth)
    assert response.status_code == 200
    data = response.json()

    today = data["today"]
    assert today["count"] == 2
    assert today["revenue_cents"] == 1990
    assert today["amount_cents"] == 1990
    assert today["by_platform"]["cakto"] == {
        "count": 1,
        "revenue_cents": 1990,
        "amount_cents": 1990,
    }
    assert today["by_status"]["refunded"] == {
        "count": 1,
        "revenue_cents": 0,
        "amount_cents": 0,
    }

    total = data["total"]
    assert total["count"] == 3
    assert total["revenue_cents"] == 2990
    assert total["by_platform"]["cakto"]["count"] == 2
    assert total["by_platform"]["cakto"]["revenue_cents"] == 2990

    top_platforms = {row["platform"]: row for row in data["by_platform"]}
    assert top_platforms["cakto"]["count"] == 2
    assert top_platforms["kiwify"]["revenue_cents"] == 0
    top_statuses = {row["status"]: row for row in data["by_status"]}
    assert top_statuses["approved"]["count"] == 2


def test_sales_summary_key_set_is_exact(client, store, sales_auth):
    store.sales = _seed_sales()
    data = client.get("/api/sales/summary", headers=sales_auth).json()
    assert set(data) == {"today", "total", "by_platform", "by_status"}
    assert set(data["today"]) == {
        "count",
        "revenue_cents",
        "amount_cents",
        "by_platform",
        "by_status",
        "platforms",
        "statuses",
    }
    assert set(data["by_platform"][0]) == {
        "platform",
        "count",
        "revenue_cents",
        "amount_cents",
    }
    # panel adds `reachable`; the upstream must not.
    assert "reachable" not in data


def test_sales_summary_empty_matches_panel_zero_shape(client, store, sales_auth):
    store.sales = []
    data = client.get("/api/sales/summary", headers=sales_auth).json()
    assert data == empty_summary()


def test_sales_summary_db_error_returns_zeros_not_5xx(client, sales_auth):
    class Broken(FakeStore):
        async def sales_summary(self):
            raise RuntimeError("pg down")

    # rebuild the app with a broken store
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app
    from tests.fakes import FakeOpenCode

    settings = Settings(
        internal_token="i" * 40,
        database_url="postgresql://fake/fake",
        sales_tokens=(INTERNAL, SALES),
    )
    app = create_app(settings=settings, store=Broken(), opencode=FakeOpenCode())
    with TestClient(app) as broken_client:
        response = broken_client.get("/api/sales/summary", headers=sales_auth)
    assert response.status_code == 200
    assert response.json() == empty_summary()


# --------------------------------------------------------------------------- #
# OpenCode auth (Basic password + Bearer option)
# --------------------------------------------------------------------------- #
def test_opencode_client_uses_basic_auth_when_password_set():
    import asyncio

    from app.opencode import OpenCodeClient

    c = OpenCodeClient("http://opencode.invalid", password="pw-test", token="t" * 40)
    try:
        import base64

        async def _applied() -> str:
            req = c._client.build_request("GET", "/api/info")
            async for r in c._client.auth.async_auth_flow(req):
                req = r
            return req.headers.get("Authorization", "")

        header = asyncio.run(_applied())
        assert header.startswith("Basic ")
        assert base64.b64decode(header[6:]).decode() == "opencode:pw-test"
    finally:
        asyncio.run(c.aclose())


def test_opencode_client_keeps_bearer_when_no_password():
    import asyncio

    from app.opencode import OpenCodeClient

    c = OpenCodeClient("http://opencode.invalid", token="t" * 40)
    try:
        assert c._client.headers["Authorization"] == "Bearer " + "t" * 40
        assert c._client.auth is None
    finally:
        asyncio.run(c.aclose())


def test_settings_reads_opencode_password():
    from app.config import Settings

    s = Settings.from_env(
        {
            "INTERNAL_TOKEN": "i" * 40,
            "OPENCODE_PASSWORD": "pw-test",
            "OPENCODE_TIMEOUT_S": "3",
        }
    )
    assert s.opencode_password == "pw-test"
    assert s.opencode_timeout_s == 3.0


# --------------------------------------------------------------------------- #
# poller API surface (BRIDGE-POLLER)
# --------------------------------------------------------------------------- #
def _app(store, opencode, *, admin_token=None):
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    settings = Settings(
        internal_token=INTERNAL,
        database_url="postgresql://fake/fake",
        sales_tokens=(INTERNAL, SALES),
        admin_token=admin_token,
    )
    return TestClient(create_app(settings=settings, store=store, opencode=opencode))


class PollerStore(FakeStore):
    def __init__(self):
        super().__init__()
        self.pollers: list[dict] = []
        self.history: list[dict] = []

    async def list_pollers(self):
        return list(self.pollers)

    async def messages(self, slug, *, chat_key=None, limit=20):
        return list(self.history)[-limit:]


class WaitOpenCode:
    def __init__(self, reply="resposta"):
        self.reply = reply
        self.waits: list[dict] = []

    async def info(self):
        return {"version": "2.4.6-test"}

    async def create_session(self, **kwargs):
        return {"id": kwargs["session_id"]}

    async def prompt(self, **kwargs):
        return {"id": kwargs["message_id"]}

    async def wait_for_reply(self, **kwargs):
        self.waits.append(kwargs)
        return self.reply

    async def aclose(self):
        return None


def test_admin_status_lists_pollers_without_secrets():
    store = PollerStore()
    store.pollers = [
        {
            "slug": "demo",
            "offset": 7,
            "updated_at": datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc),
            "conflict": False,
        }
    ]
    with _app(store, WaitOpenCode()) as client:
        client.headers.update({"Authorization": "Bearer %s" % INTERNAL})
        response = client.get("/v1/admin/status")
    assert response.status_code == 200
    assert response.json() == {
        "pollers": [
            {
                "slug": "demo",
                "last_poll_ok_at": "2026-12-09T12:00:00+00:00",
                "offset": 7,
                "conflict": False,
            }
        ]
    }
    body = response.text.lower()
    assert "token" not in body
    assert "chat" not in body


def test_admin_status_uses_admin_token_when_configured():
    admin = "a" * 40
    with _app(PollerStore(), WaitOpenCode(), admin_token=admin) as client:
        internal = client.get(
            "/v1/admin/status", headers={"Authorization": "Bearer %s" % INTERNAL}
        )
        granted = client.get(
            "/v1/admin/status", headers={"Authorization": "Bearer %s" % admin}
        )
    assert internal.status_code == 401
    assert granted.status_code == 200


def test_messages_returns_history_without_chat_id():
    store = PollerStore()
    store.history = [
        {
            "role": "user",
            "content": "oi",
            "created_at": datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc),
        },
        {
            "role": "assistant",
            "content": "olá",
            "created_at": datetime(2026, 12, 9, 12, 1, tzinfo=timezone.utc),
        },
    ]
    with _app(store, WaitOpenCode()) as client:
        client.headers.update({"Authorization": "Bearer %s" % INTERNAL})
        response = client.get("/v1/bots/demo/messages")
        bad = client.get("/v1/bots/demo/messages?chat_key=not-hex")
    assert response.status_code == 200
    assert [row["role"] for row in response.json()["messages"]] == [
        "user",
        "assistant",
    ]
    assert "chat_id" not in response.text
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "invalid_chat_key"


def test_prompt_wait_returns_assistant_text():
    opencode = WaitOpenCode("tudo certo")
    with _app(PollerStore(), opencode) as client:
        client.headers.update({"Authorization": "Bearer %s" % INTERNAL})
        client.post("/v1/bots/demo/session/resolve", json={})
        response = client.get(
            "/v1/bots/demo/prompt/wait",
            params={"message_id": "msg_77", "timeout_s": 5},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["replied"] is True
    assert body["timed_out"] is False
    assert body["text"] == "tudo certo"
    assert opencode.waits[0]["after_message_id"] == "msg_77"


def test_prompt_wait_requires_session_and_valid_message_id():
    opencode = WaitOpenCode()
    with _app(PollerStore(), opencode) as client:
        client.headers.update({"Authorization": "Bearer %s" % INTERNAL})
        no_session = client.get("/v1/bots/demo/prompt/wait")
        client.post("/v1/bots/demo/session/resolve", json={})
        bad_id = client.get(
            "/v1/bots/demo/prompt/wait", params={"message_id": "bad"}
        )
    assert no_session.status_code == 409
    assert no_session.json()["error"]["code"] == "no_session"
    assert bad_id.status_code == 400
    assert bad_id.json()["error"]["code"] == "invalid_message_id"


# --------------------------------------------------------------------------- #
# today predicate: future-dated rows stay out of today, remain in total
# --------------------------------------------------------------------------- #
def test_today_sql_has_an_exclusive_upper_bound():
    from app.db import TODAY

    assert "created_at <" in TODAY
    assert "interval '1 day'" in TODAY


def test_future_sale_is_excluded_from_today_but_kept_in_total(
    client, store, sales_auth
):
    now = datetime.now(timezone.utc)
    future = now + timedelta(days=2)
    store.sales = [
        ("cakto", "approved", 1000, now),
        ("kiwify", "approved", 2000, future),
    ]
    data = client.get("/api/sales/summary", headers=sales_auth).json()
    assert data["today"]["count"] == 1
    assert data["today"]["revenue_cents"] == 1000
    assert data["total"]["count"] == 2
    assert data["total"]["revenue_cents"] == 3000


def test_create_session_omits_blank_agent_and_model():
    import asyncio

    from app.opencode import OpenCodeClient

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {"id": "ses_created"}

    class HTTP:
        def __init__(self):
            self.calls = []

        async def request(self, method, path, **kwargs):
            self.calls.append((method, path, kwargs))
            return Response()

    client = OpenCodeClient("http://opencode.invalid")
    original = client._client
    http = HTTP()
    client._client = http
    try:
        asyncio.run(
            client.create_session(
                session_id="ses_1",
                directory="/tmp/demo",
                model="",
                agent="",
            )
        )
        blank = http.calls[-1][2]["json"]
        assert "agent" not in blank
        assert "model" not in blank

        asyncio.run(
            client.create_session(
                session_id="ses_2",
                directory="/tmp/demo",
                model="opencode-go/deepseek-v4.1-flash",
                agent="plan",
            )
        )
        filled = http.calls[-1][2]["json"]
        assert filled["agent"] == "plan"
        assert filled["model"] == {
            "providerID": "opencode-go",
            "id": "deepseek-v4.1-flash",
        }
    finally:
        client._client = original
        asyncio.run(original.aclose())


# --------------------------------------------------------------------------- #
# panel sales token (BRIDGE-SALES-AUTH)
# --------------------------------------------------------------------------- #
def test_settings_includes_panel_sales_token():
    from app.config import Settings

    panel = "p" * 40
    s = Settings.from_env(
        {"INTERNAL_TOKEN": INTERNAL, "PANEL_SALES_TOKEN": " %s " % panel}
    )
    assert s.sales_tokens == (INTERNAL, panel)
    dup = Settings.from_env(
        {"INTERNAL_TOKEN": INTERNAL, "PANEL_SALES_TOKEN": INTERNAL}
    )
    assert dup.sales_tokens == (INTERNAL,)


def test_sales_accepts_panel_sales_token():
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app
    from tests.fakes import FakeOpenCode

    panel = "p" * 40
    settings = Settings.from_env(
        {"INTERNAL_TOKEN": INTERNAL, "PANEL_SALES_TOKEN": panel}
    )
    app = create_app(settings=settings, store=FakeStore(), opencode=FakeOpenCode())
    with TestClient(app) as panel_client:
        assert (
            panel_client.get(
                "/api/sales/summary",
                headers={"Authorization": "Bearer %s" % panel},
            ).status_code
            == 200
        )
        assert (
            panel_client.get(
                "/api/sales/summary",
                headers={"Authorization": "Bearer %s" % INTERNAL},
            ).status_code
            == 200
        )
