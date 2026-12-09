"""Shared fixtures for panel characterization tests.

Environment variables are set before importing the app module because
panel/app.py reads configuration at import time. All values are
placeholders; the tests never contact the configured upstream URLs.
"""

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PANEL_DIR = Path(__file__).resolve().parent.parent
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))

os.environ.update(
    {
        "PANEL_CPF": "111.111.111-11",
        "PANEL_PASSWORD": "test-panel-password",
        "PANEL_SECRET": "test-panel-secret-for-characterization-only",
        "BACKUP_TOKEN": "test-backup-token",
        "BACKUP_URL": "http://backup.test:8080",
        "HELPER_URL": "http://helper.test:8787",
        "HELPER_PUBLIC_URL": "",
    }
)

import app as panel_app


@pytest.fixture()
def panel():
    return panel_app


@pytest.fixture()
def client(panel):
    with TestClient(panel.app, base_url="https://testserver", follow_redirects=False) as test_client:
        yield test_client


@pytest.fixture()
def auth_client(panel, client):
    token = panel.sign_session(panel._session_cpf())
    client.headers["Cookie"] = f"{panel.SESSION_COOKIE}={token}"
    yield client
