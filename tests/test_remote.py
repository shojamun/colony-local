"""The dashboard from another device: this PC is trusted, everyone else needs the token."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from colony import remote
from colony.__main__ import main
from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.logs import EventLog
from colony.store import Store

TOKEN = "s3cret-token"


def _app(local: set[str] | None = None) -> FastAPI:
    app = FastAPI()

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/pause")
    def pause() -> dict[str, bool]:
        return {"paused": True}

    remote.guard(app, TOKEN, local=local)
    return app


def test_another_device_needs_the_token() -> None:
    c = TestClient(_app(local=set()))  # nothing is local: every request is "another device"
    assert c.get("/health").status_code == 401
    assert c.post("/pause").status_code == 401
    c.cookies.set(remote.COOKIE, "wrong")
    assert c.get("/health").status_code == 401
    assert c.get("/health?token=wrong").status_code == 401


def test_the_link_is_opened_once_then_the_cookie_does() -> None:
    c = TestClient(_app(local=set()), follow_redirects=False)
    first = c.get(f"/?token={TOKEN}&view=history")
    assert first.status_code == 307
    assert first.headers["location"] == "/?view=history"  # the token leaves the address bar
    cookie = first.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie  # strict is dropped when the link is tapped in another app
    assert c.get("/health").json() == {"ok": True}  # the client kept the cookie
    assert c.post("/pause").json() == {"paused": True}


def test_a_device_that_is_not_signed_in_can_paste_the_token() -> None:
    c = TestClient(_app(local=set()))
    page = c.get("/")
    assert page.status_code == 401 and 'name="token"' in page.text
    assert TOKEN not in page.text
    assert page.headers["cache-control"] == "no-store"  # never shown again once signed in


def test_scripts_can_send_the_token_as_a_header() -> None:
    c = TestClient(_app(local=set()))
    assert c.get("/health", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_this_pc_needs_no_token() -> None:
    assert TestClient(_app()).get("/health").json() == {"ok": True}


def test_requests_forwarded_by_a_proxy_on_this_pc_still_need_the_token() -> None:
    c = TestClient(_app())  # the proxy connects from this PC (trusted)...
    for header in ("X-Forwarded-For", "Forwarded", "Tailscale-User-Login"):
        assert c.get("/health", headers={header: "phone"}).status_code == 401
    ok = c.get(
        "/health", headers={"X-Forwarded-For": "100.1.2.3", "Authorization": f"Bearer {TOKEN}"}
    )
    assert ok.status_code == 200


def test_the_token_is_made_once_and_kept(tmp_path: Path) -> None:
    first = remote.load_token(tmp_path)
    assert len(first) >= 20 and remote.load_token(tmp_path) == first
    (tmp_path / "remote_token").write_text("", encoding="utf-8")  # emptied: a new one
    assert remote.load_token(tmp_path) not in ("", first)


def test_the_control_plane_is_guarded_when_given_a_token(tmp_path: Path) -> None:
    store = Store(tmp_path / "c.db")
    app = create_app(
        store, ClaudeBudget(store), EventLog(tmp_path / "logs" / "e.jsonl"), token=TOKEN
    )
    with TestClient(app, client=("192.168.1.20", 50000)) as c:
        assert c.get("/health").status_code == 401
        assert c.get("/health", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


@pytest.mark.parametrize("token", [TOKEN, None])
def test_other_websites_cannot_use_this_browser(tmp_path: Path, token: str | None) -> None:
    """Any page open in a browser here could pause Colony, and one that pointed its own name at
    this PC could read the chats."""
    store, log = Store(tmp_path / "c.db"), EventLog(tmp_path / "logs" / "e.jsonl")
    c = TestClient(create_app(store, ClaudeBudget(store), log, token=token))
    evil = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
    assert c.post("/pause", headers=evil).status_code == 403
    assert c.post("/pause", headers={"Origin": "null"}).status_code == 403
    assert c.post("/pause", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.get("/chats", headers={"Host": "evil.example:8765"}).status_code == 403
    assert c.get("/health").json()["paused"] is None
    for host in ("127.0.0.1:8765", "localhost:8765", "[::1]:8765"):
        ours = {"Host": host, "Origin": f"http://{host}", "Sec-Fetch-Site": "same-origin"}
        assert c.post("/resume", headers=ours).status_code == 200
        assert c.get("/chats", headers={"Host": host}).status_code == 200
    assert c.post("/resume").status_code == 200  # a program, such as curl


def test_the_token_is_not_printed_into_a_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The scheduled start sends what is printed to a file. The token was in it 72 times."""
    monkeypatch.setenv("COLONY_HOME", str(tmp_path))
    monkeypatch.setattr(remote, "addresses", lambda: ["192.0.2.1"])
    monkeypatch.setattr("uvicorn.run", lambda *_, **__: None)
    main(["serve", "--remote"])
    said = capsys.readouterr().out
    assert "192.0.2.1" in said and remote.load_token(tmp_path) not in said
