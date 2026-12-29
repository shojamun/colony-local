"""Opening the dashboard from a phone or another computer.

`colony serve --remote` listens on every network interface instead of only this PC. Anyone
who can reach the port could pause Colony or queue jobs, so every request from another
device needs the access token: open the link `serve` prints once, the token is kept in a
cookie, and after that the plain address works on that device. Requests from this PC itself
need no token, unless a proxy such as `tailscale serve` forwarded them. The token lives in
`COLONY_HOME/remote_token`; delete the file to change it.

A browser on this PC also sends what other websites tell it to. So a request without a token must
come from our own page, under an address that no website can have.
"""

from __future__ import annotations

import hmac
import ipaddress
import secrets
import socket
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

COOKIE = "colony_token"
_LOCAL = {"127.0.0.1", "::1", "localhost", "testclient"}
_NAMES = {"localhost", "testserver"}
_FORWARDED = ("x-forwarded-for", "forwarded", "tailscale-user-login")
_SIGN_IN = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Colony: sign in</title>
<style>body{font:17px/1.5 system-ui;background:#0b0a12;color:#eee;max-width:24rem;
margin:15vh auto;padding:0 20px}input,button{font:inherit;width:100%;box-sizing:border-box;
padding:12px;margin-top:10px;border-radius:6px;border:1px solid #777}</style></head><body>
<h1>Colony</h1><p>This device isn't signed in yet. Paste the access token: the part after
<b>token=</b> in the link Colony printed on the PC.</p>
<form action="/" method="get"><input name="token" aria-label="Access token" required
autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false">
<button>Open Colony</button></form></body></html>"""


def load_token(home: Path) -> str:
    """The access token, made on first use."""
    path = home / "remote_token"
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    token = secrets.token_urlsafe(18)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    return token


def addresses() -> list[str]:
    """This PC's addresses on its networks (home Wi-Fi, Tailscale), for the printed links."""
    try:
        found = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        return []
    return sorted({a for a in found if not a.startswith("127.")})


def _ours(request: Request) -> bool:
    """Whether our own page asked, or a program, but not another website: it could press Pause,
    and with a name of its own pointed at 127.0.0.1 it could read the chats."""
    host = request.headers.get("host", "")
    name = urlsplit(f"//{host}").hostname or ""
    if name not in _NAMES:
        try:
            ipaddress.ip_address(name)
        except ValueError:
            return False
    origin = request.headers.get("origin")
    if origin is not None:
        return urlsplit(origin).netloc == host
    # a link or an image elsewhere has no origin, and only ever reads
    return request.method in ("GET", "HEAD") or (
        request.headers.get("sec-fetch-site", "none") in ("same-origin", "none")
    )


def guard(app: FastAPI, token: str | None, local: set[str] | None = None) -> None:
    """Let requests from this PC through; others need the token (cookie, header or link). With no
    token there are no others."""
    trusted = _LOCAL if local is None else local

    def ok(given: str | None) -> bool:
        return bool(given and token) and hmac.compare_digest(str(given), str(token))

    @app.middleware("http")
    async def check(request: Request, call_next: Callable[[Request], Awaitable[Response]]):  # type: ignore[no-untyped-def]
        host = request.client.host if request.client else ""
        # a proxy on this PC (`tailscale serve`) connects from localhost on someone else's
        # behalf: only a request with no forwarding headers is really from this PC
        forwarded = any(h in request.headers for h in _FORWARDED)
        if host in trusted and not forwarded:
            if _ours(request):
                return await call_next(request)
            return Response("Only Colony's own page may ask for this.", status_code=403)
        link = request.query_params.get("token")
        if ok(link):  # first visit from the printed link: remember it, drop it from the URL
            rest = request.url.remove_query_params("token")
            back = RedirectResponse(rest.path + (f"?{rest.query}" if rest.query else ""))
            # lax, not strict: browsers drop a strict cookie on this redirect when the link was
            # tapped in another app or site. Lax still keeps it off other sites' POSTs.
            back.set_cookie(COOKIE, str(token), max_age=400 * 86400, httponly=True, samesite="lax")
            return back
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if ok(request.cookies.get(COOKIE)) or ok(bearer):
            return await call_next(request)
        return HTMLResponse(_SIGN_IN, status_code=401, headers={"Cache-Control": "no-store"})
