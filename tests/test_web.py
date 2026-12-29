"""The web reader, on a site served from this PC: everything but the public web is real."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from colony import web
from colony.logs import EventLog
from colony.policy import PolicyViolation
from colony.schemas import Role
from colony.ui_team import find_browser
from colony.web import Page, Reader, Reading, check_public, needs_browser, to_page

WORDS = "<p>" + "The quick brown fox jumps over the lazy dog, again and again. " * 12 + "</p>"
JS = """<html><body><div id=a></div><script>
document.getElementById('a').textContent = 'written by a script, ' + navigator.userAgent;
for (const u of ['OTHER/secret', '/hop']) fetch(u, {mode: 'no-cors'}).catch(() => 0);
fetch('/form', {method: 'POST', body: 'x'}).catch(() => 0);
</script></body></html>"""


class Site:
    def __init__(self) -> None:
        self.pages: dict[str, tuple[int, str, dict[str, str]]] = {}
        self.asked: list[tuple[float, str, str, str]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                agent = self.headers.get("User-Agent") or ""
                site.asked.append((time.monotonic(), self.command, self.path, agent))
                code, body, more = site.pages.get(self.path, (404, "no", {}))
                self.send_response(code)
                for k, v in ({"Content-Type": "text/html; charset=utf-8"} | more).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body.encode())))
                self.end_headers()
                self.wfile.write(body.encode())

            do_POST = do_GET

            def log_message(self, format: str, *args: object) -> None: ...

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def put(self, path: str, body: str, code: int = 200, **more: str) -> str:
        self.pages[path] = (code, body, {k.replace("_", "-"): v for k, v in more.items()})
        return self.url + path

    def paths(self) -> list[str]:
        return [p for _, _, p, _ in self.asked if p not in ("/robots.txt", "/favicon.ico")]


@pytest.fixture
def site() -> Iterator[Site]:
    s = Site()
    yield s
    s.server.shutdown()


@pytest.fixture
def other() -> Iterator[Site]:
    s = Site()
    yield s
    s.server.shutdown()


def reader(site: Site, tmp_path: Path, delay_s: float = 0.0) -> Reader:
    def only_here(url: str) -> None:
        if not url.startswith(site.url + "/"):
            raise PolicyViolation(f"not this site: {url}")

    log = EventLog(tmp_path / "log.jsonl")
    return Reader(tmp_path / "web", log, delay_s=delay_s, may_open=only_here, may_load=only_here)


def test_it_reads_a_page_says_who_it_is_and_keeps_a_copy(site: Site, tmp_path: Path) -> None:
    url = site.put("/a", f"<title>Foxes</title><nav>menu</nav><h1>Foxes</h1>{WORDS}")
    r = reader(site, tmp_path)
    page = r.read([url]).pages[0]
    assert (page.title, page.how) == ("Foxes", "fetch") and "lazy dog" in page.text
    assert {a for *_, a in site.asked} == {web.AGENT}
    assert r.read([url]).pages == [page]  # the copy
    assert site.paths() == ["/a"]
    r.read([url], fresh=True)
    assert site.paths() == ["/a", "/a"]
    assert '"web.read"' in (tmp_path / "log.jsonl").read_text("utf-8")


def test_robots_txt_decides(site: Site, tmp_path: Path) -> None:
    site.put("/robots.txt", "User-agent: *\nDisallow: /private")
    urls = [site.put("/private/a", WORDS), site.put("/open", WORDS)]
    got = reader(site, tmp_path).read(urls)
    assert [p.url for p in got.pages] == [urls[1]] and "robots.txt" in got.refused[urls[0]]
    assert site.paths() == ["/open"]


@pytest.mark.parametrize("how", ["error", "elsewhere"])
def test_an_unreadable_robots_txt_means_stay_away(site: Site, tmp_path: Path, how: str) -> None:
    if how == "error":
        site.put("/robots.txt", "", code=500)
    else:  # Crawlee itself takes a failure to fetch it as leave to go on
        site.put("/robots.txt", "", code=302, Location="http://127.0.0.1:1/robots.txt")
    url = site.put("/a", WORDS)
    assert url in reader(site, tmp_path).read([url]).refused
    assert site.paths() == []


def test_every_step_of_a_redirect_is_checked(site: Site, other: Site, tmp_path: Path) -> None:
    fine = site.put("/old", "", code=301, Location="/new")
    new = site.put("/new", WORDS)
    away = site.put("/away", "", code=302, Location=other.put("/secret", WORDS))
    round_ = site.put("/round", "", code=302, Location="/round")
    got = reader(site, tmp_path).read([fine, away, round_])
    assert [p.url for p in got.pages] == [new]
    assert "not this site" in got.refused[away] and "too many" in got.refused[round_]
    assert other.asked == []


def test_a_refusal_is_taken_as_one(site: Site, tmp_path: Path) -> None:
    urls = [site.put(f"/{c}", "<script></script>no", code=c) for c in (403, 404)]
    got = reader(site, tmp_path).read(urls)
    assert got.refused == {urls[0]: "HTTP 403", urls[1]: "HTTP 404"}
    assert sorted(site.paths()) == ["/403", "/404"]  # once each, and not again in a browser


def test_it_follows_links_on_the_site_and_waits_in_between(
    site: Site, other: Site, tmp_path: Path
) -> None:
    links = "".join(f'<a href="/p{i}">x</a>' for i in range(5))
    start = site.put("/", f'{WORDS}<a href="{other.url}/x">x</a>{links}')
    for i in range(5):
        site.put(f"/p{i}", WORDS)
    got = reader(site, tmp_path, delay_s=0.3).read([start], follow=2)
    assert sorted(site.paths()) == ["/", "/p0", "/p1"] and len(got.pages) == 3
    assert other.asked == []
    times = [t for t, _, p, _ in site.asked if p != "/robots.txt"]
    assert all(b - a > 0.25 for a, b in pairwise(times))


def test_a_site_that_asks_for_a_longer_wait_gets_it(site: Site, tmp_path: Path) -> None:
    site.put("/robots.txt", "User-agent: *\nCrawl-delay: 1")
    reader(site, tmp_path, delay_s=0.1).read([site.put("/a", WORDS), site.put("/b", WORDS)])
    a, b = [t for t, _, p, _ in site.asked if p != "/robots.txt"]
    assert b - a > 0.9


def test_bare_and_plain_pages_are_read_too(site: Site, tmp_path: Path) -> None:
    urls = [site.put("/bare", "<p>Hello there"), site.put("/empty", "")]
    urls.append(site.put("/plain", "a <b> c", Content_Type="text/plain"))
    got = reader(site, tmp_path).read(urls)
    assert {p.url: p.text for p in got.pages} == {urls[0]: "Hello there", urls[2]: "a <b> c"}
    assert got.refused == {urls[1]: "nothing to read on it"}


def test_not_a_page_is_refused(site: Site, tmp_path: Path) -> None:
    url = site.put("/f", "x" * 900, Content_Type="application/zip")
    assert "not a page" in reader(site, tmp_path).read([url]).refused[url]


def test_only_allowed_public_sites_are_opened(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "log.jsonl")
    allowed = frozenset({"localhost", "127.0.0.1", "example.com"})
    urls = ["https://localhost/", "https://127.0.0.1/", "http://example.com/", "https://a.b/"]
    got = Reader(tmp_path, log, allowed=allowed).read(urls)
    assert set(got.refused) == set(urls) and not got.pages
    got = Reader(tmp_path, log, allowed=allowed, role=Role.EXECUTOR).read(["https://example.com/"])
    assert got.refused


@pytest.mark.parametrize(
    "ip", ["127.0.0.1", "10.1.2.3", "192.168.1.1", "100.100.1.1", "[::1]", "[::ffff:127.0.0.1]"]
)
def test_this_pc_and_its_network_are_not_public(ip: str) -> None:
    with pytest.raises(PolicyViolation):
        check_public(f"https://{ip}/")


def test_a_list_of_products_is_not_cut_down_to_an_article() -> None:
    items = "".join(f"<li><a href='/{i}'>Book {i}</a> <b>£{i}.99</b></li>" for i in range(40))
    page = to_page(f"<html><body><p>Our books.</p><ul>{items}</ul></body></html>", "https://a.b/")
    assert "£39.99" in page.text and "https://a.b/39" in page.links


def test_a_browser_is_for_pages_their_scripts_write() -> None:
    shell, article = "<div id=a></div><script src=x></script>", WORDS + "<script></script>"
    assert needs_browser(to_page(shell, "https://a.b/"), shell)
    assert not needs_browser(to_page(article, "https://a.b/"), article)
    assert not needs_browser(to_page("<p>short</p>", "https://a.b/"), "<p>short</p>")


@pytest.mark.skipif(
    find_browser() is None or sys.platform != "win32",
    reason="needs Microsoft Edge in its sandbox: on GitHub's Linux it read nothing",
)
def test_the_browser_reads_what_scripts_write_and_reaches_nothing_else(
    site: Site, other: Site, tmp_path: Path
) -> None:
    url = site.put("/js", JS.replace("OTHER", other.url))
    page = reader(site, tmp_path).read([url]).pages[0]
    assert page.how == "browser" and f"written by a script, {web.AGENT}" in page.text
    assert other.asked == []
    assert {m for _, m, _, _ in site.asked} == {"GET"}  # it read; it sent nothing


@pytest.mark.skipif(find_browser() is None, reason="needs Microsoft Edge")
def test_the_browser_cannot_reach_this_pc_whatever_the_page_does(site: Site) -> None:
    """A redirect inside a page passes our check by, so its way out has to refuse."""
    from playwright.async_api import Error, async_playwright

    site.put("/", WORDS)
    port = urlsplit(site.url).port

    async def visit() -> None:
        async with web.gate() as args, async_playwright() as p:
            edge = await p.chromium.launch(channel="msedge", args=args)
            for host in ("127.0.0.1", "localhost", "2130706433", "[::ffff:127.0.0.1]"):
                for scheme in ("http", "https"):
                    tab = await edge.new_page()
                    with suppress(Error):
                        await tab.goto(f"{scheme}://{host}:{port}/", timeout=5000)
            await edge.close()

    asyncio.run(visit())
    assert site.asked == []


@pytest.mark.parametrize(
    "ask",
    ["CONNECT 127.0.0.1:443", "CONNECT looks.public:443", "CONNECT a.b:80", "GET http://a.b/"],
)
def test_the_gate_refuses(ask: str, monkeypatch: pytest.MonkeyPatch) -> None:
    look_up = web.socket.getaddrinfo

    def names(host: str, *a: Any, **k: Any) -> Any:  # a public name that leads here
        return look_up("127.0.0.1" if host == "looks.public" else host, *a, **k)

    monkeypatch.setattr(web.socket, "getaddrinfo", names)

    async def knock() -> bytes:
        async with web.gate() as args:
            port = int(args[0].rsplit(":", 1)[1])
            near, out = await asyncio.open_connection("127.0.0.1", port)
            out.write(f"{ask} HTTP/1.1\r\n\r\n".encode())
            answer = await near.read(100)
            out.close()
            return answer

    assert asyncio.run(knock()).startswith(b"HTTP/1.1 403")


def test_copies_are_dated_and_complete(site: Site, tmp_path: Path) -> None:
    url = site.put("/a", WORDS)
    reader(site, tmp_path).read([url])
    (kept,) = (tmp_path / "web").rglob("*.json")
    saved = json.loads(kept.read_text("utf-8"))
    assert saved["url"] == url and "lazy dog" in saved["text"]
    assert kept.stem.startswith(time.strftime("%Y"))


def test_a_robot_check_is_a_refusal_not_a_page(tmp_path: Path) -> None:
    reader, out = Reader(tmp_path, EventLog(tmp_path / "log.jsonl")), Reading()
    shown = "JavaScript is disabled. Please enable it to proceed."
    reader._keep(Page("https://a.b/", "Client Challenge", shown, "browser", 0.0), out)
    assert not out.pages and "robots" in out.refused["https://a.b/"]
