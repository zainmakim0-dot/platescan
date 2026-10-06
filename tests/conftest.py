"""Shared test helpers: accounts and signed-in clients (everyone signs in, on this Mac too)."""
from __future__ import annotations

import socket

import pytest
from fastapi.testclient import TestClient

from platescan.accounts import COOKIE

PASSWORD = "correct horse battery"  # 21 characters: passes the 12-character rule


def make_user(svc, username: str, role: str = "admin", password: str = PASSWORD) -> dict:
    """The user with this name, made with `role` if it doesn't exist yet."""
    return svc.store.get_user(username=username) or svc.accounts.add_user(username, password, role)


def signed_in(app, role: str = "admin", username: str | None = None, purpose: str = "Testing", **client_kw) -> TestClient:
    """A TestClient holding a session for a user with `role` (named after the role unless
    `username` is given). The session is made directly; tests/test_accounts.py covers the
    sign-in page itself."""
    svc = app.state.services
    user = make_user(svc, username or role, role)
    token = svc.accounts.start_session(user, purpose=purpose)
    client = TestClient(app, **client_kw)
    client.cookies.set(COOKIE, token)
    return client


@pytest.fixture(autouse=True)
def no_camera_dns(monkeypatch):
    """Camera hosts added in tests are not looked up on the real network (a name that doesn't
    resolve is allowed); tests of the lookup patch getaddrinfo themselves."""
    def unresolved(*a, **kw):
        raise socket.gaierror(socket.EAI_NONAME, "not looked up in tests")
    monkeypatch.setattr("platescan.api.cameras.getaddrinfo", unresolved)
