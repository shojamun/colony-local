"""Free pixel art made by people, for the find tool: a checked catalogue and a small download.

`library.json` lists the sprites worth having, each under a name a model can choose by. All
are CC0 (public domain), from packs whose makers released them that way, at one fixed commit of
one GitHub repository, so what a name stands for can't change without a PR here. A licence label
alone isn't enough to add a source: the first search on GitHub also found Minecraft's own
textures labelled CC0. OpenGameArt and Kenney's site ask AI agents to stay away, so we do.

Only the researcher may read the web, so every download goes through the ground rules as the
researcher. Pictures are kept on disk and fetched once.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from colony.logs import EventLog
from colony.policy import check_url
from colony.schemas import Role
from colony.studio import pixels

KINDS = ("tile", "object")
MAX_BYTES = 64 * 1024

CATALOGUE: dict[str, Any] = json.loads(
    Path(__file__).with_name("library.json").read_text(encoding="utf-8")
)


def names(kind: str) -> list[str]:
    return sorted(CATALOGUE[kind])


def credit(kind: str, name: str) -> dict[str, str]:
    """Where a sprite came from. CC0 asks for no credit; we keep it anyway."""
    path = CATALOGUE[kind][name]
    return {
        "name": name,
        "by": CATALOGUE["packs"][path.split("/")[0]]["by"],
        "licence": CATALOGUE["licence"],
        "url": _url(path),
    }


def _url(path: str) -> str:
    base = f"https://raw.githubusercontent.com/{CATALOGUE['repo']}/{CATALOGUE['commit']}"
    return f"{base}/packs/{quote(path)}"


def kept_as(path: str) -> str:
    """A short file name: Windows refuses paths over 260 characters."""
    return hashlib.sha256(f"{CATALOGUE['commit']}/{path}".encode()).hexdigest()[:16] + ".png"


@dataclass
class Library:
    """The catalogue with its pictures, fetched when first needed and kept in `folder`."""

    folder: Path
    log: EventLog
    transport: httpx.BaseTransport | None = None  # tests pass a fake web
    _seen: dict[str, pixels.Pixels] = field(default_factory=dict)
    # two helpers may want the same picture: one fetches it, the other waits
    _one: threading.Lock = field(default_factory=threading.Lock)

    def pictures(self, kind: str, wanted: list[str]) -> dict[str, pixels.Pixels]:
        """The pictures that could be had, by name: one that can't be read is left out."""
        out = {}
        with (
            httpx.Client(timeout=10, transport=self.transport, follow_redirects=False) as web,
            self._one,
        ):
            for name in wanted:
                path = CATALOGUE[kind][name]
                try:
                    if path not in self._seen:
                        px = pixels.read_png(self._bytes(path, web))
                        back = CATALOGUE["packs"][path.split("/")[0]].get("backdrop")
                        self._seen[path] = pixels.cut_out(px, back) if back else px
                    out[name] = self._seen[path]
                except (httpx.HTTPError, OSError, ValueError) as e:
                    self.log.emit(
                        "art.unavailable", level="warn", agent="researcher", name=name, error=str(e)
                    )
        return out

    def _bytes(self, path: str, web: httpx.Client) -> bytes:
        kept = self.folder / kept_as(path)
        if kept.exists():
            return kept.read_bytes()
        url = _url(path)
        check_url(Role.RESEARCHER, url)
        data = bytearray()
        with web.stream("GET", url) as reply:
            if reply.status_code != 200:
                raise ValueError(f"HTTP {reply.status_code}")
            for part in reply.iter_bytes():
                data += part
                if len(data) > MAX_BYTES:
                    raise ValueError(f"over {MAX_BYTES} bytes")
        pixels.read_png(bytes(data))  # only pictures are kept
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(data)
        self.log.emit("art.fetched", agent="researcher", url=url, bytes=len(data))
        return bytes(data)


# --- from a picture to a sprite ---------------------------------------------------------------


def fit(px: pixels.Pixels, width: int, height: int, fill: bool = False) -> pixels.Pixels:
    """The picture in the space there is: a tile fills it, an object is trimmed and only ever
    made smaller."""
    if fill:
        return pixels.resize(px, width, height)
    px = pixels.trim(px)
    w, h = len(px[0]), len(px)
    k = min(1.0, width / w, height / h)
    return pixels.resize(px, max(1, round(w * k)), max(1, round(h * k)))


def as_found(px: pixels.Pixels) -> pixels.Sprite:
    ramp, rows = pixels.fewer_colours(px, pixels.MOST_COLOURS)
    return pixels.Sprite([pixels.to_hex(c) for c in ramp], rows)


def redrawn(px: pixels.Pixels, names: list[str], palette: dict[str, str]) -> pixels.Sprite:
    """In these palette colours only, from dark to light. For materials: on an object it mixes
    up the parts (a brass machine came out purple and orange)."""
    ours = sorted(dict.fromkeys(names), key=lambda c: pixels.luminance(palette[c]))
    ramp, rows = pixels.fewer_colours(px, len(ours))
    by_light = sorted(range(len(ramp)), key=lambda i: pixels.luminance(pixels.to_hex(ramp[i])))
    most = max(1, len(ramp) - 1)
    swap = {str(i): str(n * (len(ours) - 1) // most) for n, i in enumerate(by_light)}
    return pixels.Sprite(ours, ["".join(swap.get(c, c) for c in r) for r in rows])
