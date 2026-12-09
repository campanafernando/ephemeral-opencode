from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.fakes import FakeOpenCode, FakeStore

INTERNAL = "i" * 40
SALES = "s" * 40


@pytest.fixture
def settings() -> Settings:
    return Settings(
        internal_token=INTERNAL,
        database_url="postgresql://fake/fake",
        sales_tokens=(INTERNAL, SALES),
        opencode_url="http://opencode.invalid",
        opencode_timeout_s=1.0,
    )


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def opencode() -> FakeOpenCode:
    return FakeOpenCode()


@pytest.fixture
def client(settings, store, opencode):
    app = create_app(settings=settings, store=store, opencode=opencode)
    with TestClient(app) as test_client:
        test_client.headers.update({"Authorization": "Bearer %s" % INTERNAL})
        yield test_client


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": "Bearer %s" % INTERNAL}


@pytest.fixture
def sales_auth() -> dict[str, str]:
    return {"Authorization": "Bearer %s" % SALES}
