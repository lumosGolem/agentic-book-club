import pytest
from fastapi.testclient import TestClient

import gradio_themes.app_generic_theme as hub_app
from irc_server.session import SessionManager


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(hub_app, "SESSION", SessionManager())
    return TestClient(hub_app.app)


WRITES = [
    ("post", "/agent_post_message", {"json": {"agent_id": "X", "text": "hi"}}),
    ("post", "/agent_join_channel", {"params": {"agent_id": "X"}}),
    ("post", "/session/begin", {}),
    ("post", "/session/finish", {}),
]


@pytest.mark.parametrize("method, path, kwargs", WRITES)
def test_writes_require_the_token_when_it_is_set(client, monkeypatch, method, path, kwargs):
    monkeypatch.setenv("HUB_TOKEN", "s3cret")
    assert getattr(client, method)(path, **kwargs).status_code == 401
    bad = {"Authorization": "Bearer wrong"}
    assert getattr(client, method)(path, headers=bad, **kwargs).status_code == 401


def test_right_token_is_accepted(client, monkeypatch):
    monkeypatch.setenv("HUB_TOKEN", "s3cret")
    ok = {"Authorization": "Bearer s3cret"}
    r = client.post("/agent_post_message", json={"agent_id": "X", "text": "hi"}, headers=ok)
    assert r.status_code == 200
    assert client.post("/session/finish", headers=ok).status_code == 200


def test_reads_stay_public(client, monkeypatch):
    monkeypatch.setenv("HUB_TOKEN", "s3cret")
    assert client.get("/refresh_irc_feed").status_code == 200
    assert client.get("/session/status").status_code == 200
    assert client.get("/").status_code == 200


def test_auth_is_off_when_no_token_is_configured(client, monkeypatch):
    monkeypatch.delenv("HUB_TOKEN", raising=False)
    r = client.post("/agent_post_message", json={"agent_id": "X", "text": "hi"})
    assert r.status_code == 200
