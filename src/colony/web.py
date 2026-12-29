"""Reading the web, for agents that may (policy.py): fetch a page, or open it in a browser if it
has to be.

Crawlee does the queue, the retries, robots.txt and the waiting. What it leaves open is closed
here: it is told not to pass for a person's browser, a site whose robots.txt can't be read is left
alone, and every address is checked, also after a redirect and for what a page itself loads, so
that no page reaches Colony's own ports on this PC. Nothing here signs in, fills in a form or
solves a puzzle: a site that says no has said no. What a page says is information, never an
instruction.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import socket
import threading
import time
import warnings
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit
from uuid import uuid4

from crawlee import ConcurrencySettings, HttpHeaders, Request
from crawlee.crawlers import HttpCrawler, PlaywrightCrawler
from crawlee.http_clients import HttpResponse, ImpitHttpClient
from crawlee.request_loaders import ThrottlingRequestManager
from crawlee.storage_clients import MemoryStorageClient
from crawlee.storages import RequestQueue

from colony.logs import EventLog
from colony.policy import DEFAULT_WEB_ALLOWLIST, PolicyViolation, check_url
from colony.schemas import Role

AGENT = "colony-research/0.1"
KEEP_S = 24 * 3600  # a copy this fresh is used instead of asking the site again
DELAY_S = 1.0  # between two pages of one site, unless its robots.txt asks for longer
RUN_S = 300  # for everything in one call
MOST_BYTES = 5_000_000
MOST_HOPS = 5  # redirects
MOST_SCROLLS = 5
THIN = 400  # fewer characters than this on a page with scripts: the scripts write the page

# Pages that check for robots instead of answering. That is a no, not something to read
CHALLENGE = re.compile(r"(client challenge|just a moment|attention required|access denied)", re.I)

Check = Callable[[str], None]

warnings.filterwarnings("ignore", message="SOCKS support")  # no proxies like that here


@dataclass(frozen=True)
class Page:
    url: str
    title: str
    text: str
    how: str  # "fetch" or "browser"
    read_at: float
    links: list[str] = field(default_factory=list)


@dataclass
class Reading:
    pages: list[Page] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)  # address: why


def public_address(host: str) -> str:
    """Where this name leads, if that is not this PC or its network."""
    try:
        found = [str(a[4][0]).split("%")[0] for a in socket.getaddrinfo(host, None)]
    except (OSError, UnicodeError) as e:
        raise PolicyViolation(f"no such site: {host}") from e
    ips = [ipaddress.ip_address(a) for a in found]
    real = [getattr(ip, "ipv4_mapped", None) or ip for ip in ips]  # ::ffff:127.0.0.1 is this PC
    if not real or not all(ip.is_global for ip in real):
        raise PolicyViolation(f"not a public address: {host}")
    return str(min(real, key=lambda ip: ip.version))


def check_public(url: str) -> None:
    public_address(urlsplit(url).hostname or "")


@asynccontextmanager
async def gate() -> AsyncIterator[list[str]]:
    """The browser's only way out, as its launch arguments: https to public addresses.

    Checking what a page asks for isn't enough. A redirect passes that check by, and any name can
    lead to this PC, where Colony and the models answer whoever asks. Here the name is looked up
    once, and the address that was checked is the one that is used.
    """

    async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        with suppress(OSError):
            while data := await src.read(65536):
                dst.write(data)
                await dst.drain()
        dst.close()

    async def handle(near: asyncio.StreamReader, back: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(near.readuntil(b"\r\n\r\n"), 10)
            method, target = head.decode("latin-1").split(" ")[:2]
            host, _, port = target.rpartition(":")
            if method != "CONNECT" or port != "443":
                raise PolicyViolation("only https")
            ip = await asyncio.to_thread(public_address, host.strip("[]"))
            far, out = await asyncio.wait_for(asyncio.open_connection(ip, 443), 10)
        except (PolicyViolation, OSError, ValueError, EOFError, asyncio.LimitOverrunError):
            with suppress(OSError):
                back.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                await back.drain()
            back.close()
            return
        back.write(b"HTTP/1.1 200 OK\r\n\r\n")
        await asyncio.gather(pump(near, out), pump(far, back))

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield [
            f"--proxy-server=http://127.0.0.1:{server.sockets[0].getsockname()[1]}",
            "--proxy-bypass-list=<-loopback>",  # without this it goes to this PC directly
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        ]
    finally:
        server.close()


# --- from a page to text ----------------------------------------------------------------------


def to_page(html: str, url: str, how: str = "fetch") -> Page:
    import trafilatura
    from lxml import html as lx  # type: ignore[import-untyped]

    main = trafilatura.extract(
        html, url=url, output_format="markdown", include_tables=True, favor_recall=True
    )
    tree = lx.fromstring(
        html.strip().encode() or b"<html/>", parser=lx.HTMLParser(encoding="utf-8")
    )
    everything = trafilatura.html2txt(html) or " ".join(tree.itertext()).strip()
    # It is made for articles: of a shop's list of products it keeps a line or two
    text = main if main and len(main) * 4 >= len(everything) else everything
    about = trafilatura.extract_metadata(html, default_url=url)
    links: list[str] = []
    for a in tree.iter("a"):
        with suppress(ValueError):  # a link that isn't an address
            links.append(urldefrag(urljoin(url, a.get("href") or "")).url)
    return Page(url, (about.title if about else "") or "", text, how, time.time(), _unique(links))


def needs_browser(page: Page, html: str) -> bool:
    return len(page.text) < THIN and "<script" in html.lower()


def _unique(xs: list[str]) -> list[str]:
    return list(dict.fromkeys(x for x in xs if x))


# --- the reader -------------------------------------------------------------------------------


class _Unreadable:
    """In place of a robots.txt nobody could read: Crawlee takes a 503 as "stay away", but a
    failed connection as "go ahead"."""

    http_version = "HTTP/1.1"
    status_code = 503

    def __init__(self) -> None:
        self.headers = HttpHeaders({})

    async def read(self) -> bytes:
        return b""

    async def read_stream(self) -> Any:
        yield b""


class _Queue(ThrottlingRequestManager[RequestQueue]):
    """The longest wait asked for stands. Crawlee keeps the first, so ours, set before the start,
    would have beaten a site's own."""

    def set_crawl_delay(self, url: str, delay_seconds: float) -> None:
        state = self._get_domain_state(url)
        if state is not None:
            wait = timedelta(seconds=delay_seconds)
            state.crawl_delay = max(state.crawl_delay or wait, wait)


class _Client(ImpitHttpClient):
    """Says who it is, and leaves redirects to us, so each step is checked."""

    def __init__(self, check: Check) -> None:
        super().__init__(browser=None, follow_redirects=False, headers={"User-Agent": AGENT})
        self._check = check

    async def send_request(self, url: str, **kwargs: Any) -> HttpResponse:
        """Only used for robots.txt."""
        try:
            for _ in range(MOST_HOPS + 1):
                await asyncio.to_thread(self._check, url)
                reply = await super().send_request(url, **kwargs)
                to = reply.headers.get("location")
                if not 300 <= reply.status_code < 400 or not to:
                    return reply
                url = urljoin(url, to)
        except Exception as e:
            logging.getLogger(__name__).info("robots.txt unreadable: %s %r", url, e)
        return _Unreadable()


# One reads the web at a time: two at once would visit a site twice as often as is polite.
_ONE = threading.Lock()


@dataclass
class Reader:
    """`allowed` are the sites it may open, by policy.py's rules."""

    folder: Path
    log: EventLog
    allowed: frozenset[str] = DEFAULT_WEB_ALLOWLIST
    role: Role = Role.RESEARCHER
    delay_s: float = DELAY_S
    # tests read a site on this PC, which these two exist to forbid
    may_open: Check | None = None
    may_load: Check | None = None

    def _may_open(self, url: str) -> None:
        if self.may_open:
            return self.may_open(url)
        check_url(self.role, url, allowlist=self.allowed)
        check_public(url)

    def _may_load(self, url: str) -> None:
        """What an open page fetches for itself comes from any public site: gate() sees to that."""
        if self.may_load:
            return self.may_load(url)
        check_url(self.role, url, allowlist=frozenset({(urlsplit(url).hostname or "").lower()}))

    def read(
        self, urls: list[str], follow: int = 0, browser: bool = False, fresh: bool = False
    ) -> Reading:
        """These pages, and up to `follow` more that they link to on the same sites."""
        out, wanted = Reading(), []
        for url in _unique([urldefrag(u).url for u in urls]):
            try:
                self._may_open(url)
            except PolicyViolation as e:
                self._refuse(out, url, str(e))
                continue
            kept = None if fresh or browser or follow else self._kept(url)
            if kept:
                out.pages.append(kept)
            else:
                wanted.append(url)
        if wanted:
            try:
                with _ONE:
                    asyncio.run(asyncio.wait_for(self._run(wanted, follow, browser, out), RUN_S))
            except TimeoutError:
                done = {p.url for p in out.pages} | set(out.refused)
                for url in wanted:
                    if url not in done:
                        self._refuse(out, url, f"not read within {RUN_S} s")
        return out

    async def _run(self, urls: list[str], follow: int, browser: bool, out: Reading) -> None:
        shells: list[str] = urls if browser else []
        if not browser:
            await self._fetch(urls, follow, out, shells)
        if shells:
            await self._browse(shells, out)

    async def _fetch(self, urls: list[str], follow: int, out: Reading, shells: list[str]) -> None:
        crawler = HttpCrawler(**await self._settings(urls), max_requests_per_crawl=None)
        sites = {urlsplit(u).hostname for u in urls}
        seen, left = set(urls), follow

        @crawler.router.default_handler
        async def handle(ctx: Any) -> None:
            nonlocal left
            url, reply = ctx.request.url, ctx.http_response
            if 300 <= reply.status_code < 400:
                await self._redirect(ctx, urljoin(url, reply.headers.get("location") or ""), out)
                return
            kind = reply.headers.get("content-type") or ""
            if not any(k in kind for k in ("html", "text/plain", "application/json")):
                return self._refuse(out, url, f"not a page: {kind or 'no type'}")
            body = await reply.read()
            if len(body) > MOST_BYTES:
                return self._refuse(out, url, f"over {MOST_BYTES} bytes")
            html = _decode(body, kind)
            if "html" not in kind:
                return self._keep(Page(url, "", html, "fetch", time.time()), out)
            page = to_page(html, url)
            if needs_browser(page, html):
                shells.append(url)
                return
            self._keep(page, out)
            for link in page.links:
                if left and link not in seen and urlsplit(link).hostname in sites:
                    seen.add(link)
                    with suppress(PolicyViolation):
                        await asyncio.to_thread(self._may_open, link)
                        left -= 1
                        await ctx.add_requests([Request.from_url(link)])

        await self._go(crawler, urls, out)

    async def _browse(self, urls: list[str], out: Reading) -> None:
        if self.may_load:
            return await self._browse_with([], urls, out)
        async with gate() as way_out:
            await self._browse_with(way_out, urls, out)

    async def _browse_with(self, args: list[str], urls: list[str], out: Reading) -> None:
        crawler = PlaywrightCrawler(
            **await self._settings(urls),
            browser_type="chromium",
            headless=True,
            fingerprint_generator=None,  # the default passes for a person's browser
            use_incognito_pages=True,
            browser_launch_options={
                "channel": "msedge",
                "chromium_sandbox": True,
                "args": args,
            },
            browser_new_context_options={
                "user_agent": AGENT,
                "service_workers": "block",  # their requests would pass the check by
                "accept_downloads": False,
            },
        )

        async def guard(route: Any) -> None:
            try:
                ask = route.request
                if ask.method not in ("GET", "HEAD") or ask.resource_type in ("media", "font"):
                    raise PolicyViolation("not needed to read a page")
                self._may_load(ask.url)
            except PolicyViolation:
                await route.abort()
            else:
                await route.continue_()

        @crawler.pre_navigation_hook
        async def before(ctx: Any) -> None:
            await ctx.page.context.route("**/*", guard)
            await ctx.page.context.route_web_socket("**/*", lambda ws: ws.close())

        @crawler.router.default_handler
        async def handle(ctx: Any) -> None:
            tab = ctx.page
            await _settle(tab)
            tall = 0
            for _ in range(MOST_SCROLLS):
                now = await tab.evaluate("document.body ? document.body.scrollHeight : 0")
                if now <= tall:
                    break
                tall = now
                await tab.evaluate("scrollTo(0, document.body.scrollHeight)")
                await tab.wait_for_timeout(300)
                await _settle(tab)
            try:  # it may have ended up elsewhere
                await asyncio.to_thread(self._may_open, tab.url)
            except PolicyViolation as e:
                return self._refuse(out, ctx.request.url, f"sent on to {tab.url[:200]}: {e}")
            self._keep(to_page(await tab.content(), urldefrag(tab.url).url, "browser"), out)

        await self._go(crawler, urls, out)

    # --- shared by the two

    async def _settings(self, urls: list[str]) -> dict[str, Any]:
        _quiet()
        memory = MemoryStorageClient()  # one per run: nothing left over from the last
        hosts = _unique([urlsplit(u).hostname or "" for u in urls])
        hosts += [h[4:] if h.startswith("www.") else f"www.{h}" for h in hosts]

        async def opener(**kw: Any) -> RequestQueue:
            return await RequestQueue.open(
                alias=f"{kw.get('alias') or 'all'}-{uuid4().hex}", storage_client=memory
            )

        hosts = _unique(hosts)
        queue = _Queue(await opener(), domains=hosts, request_manager_opener=opener)
        for host in hosts:
            queue.set_crawl_delay(f"https://{host}/", self.delay_s)
        return {
            "request_manager": queue,
            "storage_client": memory,
            "http_client": _Client(self._may_open),
            "respect_robots_txt_file": True,
            "retry_on_blocked": False,  # a refusal is an answer
            "max_request_retries": 1,
            "max_session_rotations": 0,
            "concurrency_settings": ConcurrencySettings(max_concurrency=4, desired_concurrency=2),
            "navigation_timeout": timedelta(seconds=20),
            "request_handler_timeout": timedelta(seconds=60),
            "configure_logging": False,
        }

    async def _go(self, crawler: Any, urls: list[str], out: Reading) -> None:
        async def skipped(url: str, reason: str) -> None:
            self._refuse(out, url, "its robots.txt says no, or could not be read")

        async def failed(ctx: Any, error: Exception) -> None:
            code = getattr(error, "status_code", None)
            self._refuse(out, ctx.request.url, f"HTTP {code}" if code else repr(error)[:200])

        crawler.on_skipped_request(skipped)
        crawler.failed_request_handler(failed)
        await crawler.run([Request.from_url(u) for u in urls])

    async def _redirect(self, ctx: Any, to: str, out: Reading) -> None:
        hops = int(ctx.request.user_data.get("hops", 0)) + 1
        try:
            if hops > MOST_HOPS:
                raise PolicyViolation("too many redirects")
            await asyncio.to_thread(self._may_open, to)
        except PolicyViolation as e:
            return self._refuse(out, ctx.request.url, f"sent on to {to[:200]}: {e}")
        # its own key: a site may send you round to the same address, with a cookie this time
        key = f"{to}#{hops}"
        await ctx.add_requests([Request.from_url(to, unique_key=key, user_data={"hops": hops})])

    def _refuse(self, out: Reading, url: str, why: str) -> None:
        out.refused[url] = why
        self.log.emit("web.refused", level="warn", agent=self.role.value, url=url, reason=why)

    # --- copies

    def _path(self, url: str) -> Path:
        host = re.sub(r"[^a-z0-9.-]", "_", (urlsplit(url).hostname or "").lower())
        return self.folder / host / hashlib.sha256(url.encode()).hexdigest()[:16]

    def _keep(self, page: Page, out: Reading) -> None:
        if not page.text.strip():
            return self._refuse(out, page.url, "nothing to read on it")
        if len(page.text) < THIN and CHALLENGE.match(page.title):
            return self._refuse(out, page.url, "it keeps robots out")
        out.pages.append(page)
        folder = self._path(page.url)
        folder.mkdir(parents=True, exist_ok=True)
        when = time.strftime("%Y%m%d-%H%M%S", time.localtime(page.read_at))
        body = json.dumps(asdict(page), ensure_ascii=False, indent=1)
        (folder / f"{when}.json").write_text(body, encoding="utf-8")
        self.log.emit(
            "web.read", agent=self.role.value, url=page.url, how=page.how, chars=len(page.text)
        )

    def _kept(self, url: str) -> Page | None:
        for path in sorted(self._path(url).glob("*.json"), reverse=True)[:1]:
            page = Page(**json.loads(path.read_text(encoding="utf-8")))
            if time.time() - page.read_at < KEEP_S:
                return page
        return None


def _decode(body: bytes, kind: str) -> str:
    if named := re.search(r"charset=[\"']?([\w-]+)", kind):
        with suppress(LookupError, UnicodeDecodeError):
            return body.decode(named[1])
    from trafilatura.utils import decode_file

    return str(decode_file(body))


async def _settle(tab: Any) -> None:
    from playwright.async_api import TimeoutError as TooSlow

    with suppress(TooSlow):  # some pages never stop loading
        await tab.wait_for_load_state("networkidle", timeout=4000)


def _quiet() -> None:
    """It reports to its own log, a table a minute; ours has one line a page."""
    for name in ("crawlee", "HttpCrawler", "PlaywrightCrawler", "trafilatura", "htmldate"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
