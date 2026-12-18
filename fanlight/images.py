"""Story images: a caching proxy for publisher images, and drawn covers for
synthetic stories.

The phone deck loads every image through the server rather than straight from
the publisher. That keeps referrers and the reader's address away from the
publisher, lets the server cache an image once for every reader, and gives the
deck one URL scheme whatever the source.
"""

from __future__ import annotations

import hashlib
import ipaddress
import math
import os
import threading
from collections import OrderedDict
from html import escape
from urllib.parse import urlsplit

import httpx

from . import __version__

#: Largest image the proxy will pass on.
MAX_IMAGE_BYTES = 6_000_000
#: Memory the cache may hold (FANLIGHT_IMAGE_CACHE_MB; small hosts set it lower).
CACHE_BYTES = int(float(os.environ.get("FANLIGHT_IMAGE_CACHE_MB", "96")) * 1_000_000)
#: Set in tests so the proxy can reach a local server.
ALLOW_PRIVATE_HOSTS = False


def sniff(body: bytes) -> str | None:
    """Image type from the first bytes, for servers that send the wrong content type."""
    if body.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if body[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    if body[4:8] == b"ftyp" and body[8:12] in (b"avif", b"avis"):
        return "image/avif"
    return None


class ImageError(Exception):
    """The image could not be fetched or is not an image."""


def _private(host: str) -> bool:
    if host in ("localhost", "") or host.endswith(".local") or host.endswith(".internal"):
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local or address.is_reserved


class ImageProxy:
    """Fetches images by URL with a byte-bounded LRU cache. Thread-safe."""

    def __init__(self, client: httpx.Client | None = None, cache_bytes: int = CACHE_BYTES):
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(10.0, connect=6.0),
            follow_redirects=True,
            headers={
                "User-Agent": f"Mozilla/5.0 (compatible; Fanlight/{__version__}; +https://github.com/AdityaT26/fanlight)",
                "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8",
            },
        )
        self.cache_bytes = cache_bytes
        self._cache: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._size = 0
        self._failed: dict[str, int] = {}
        self._lock = threading.Lock()

    def get(self, url: str) -> tuple[bytes, str]:
        with self._lock:
            if url in self._cache:
                self._cache.move_to_end(url)
                return self._cache[url]
            if self._failed.get(url, 0) >= 2:
                raise ImageError("image failed twice")
        try:
            body, kind = self._fetch(url)
        except ImageError:
            with self._lock:
                self._failed[url] = self._failed.get(url, 0) + 1
            raise
        with self._lock:
            self._cache[url] = (body, kind)
            self._size += len(body)
            while self._size > self.cache_bytes and len(self._cache) > 1:
                _, (old, _) = self._cache.popitem(last=False)
                self._size -= len(old)
        return body, kind

    def _fetch(self, url: str) -> tuple[bytes, str]:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise ImageError("not an http(s) URL")
        if not ALLOW_PRIVATE_HOSTS and _private(parts.hostname or ""):
            raise ImageError("private address")
        try:
            with self.client.stream("GET", url) as response:
                if response.status_code >= 400:
                    raise ImageError(f"HTTP {response.status_code}")
                declared = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if declared == "image/svg+xml" or declared.startswith(("text/", "application/json")):
                    raise ImageError(f"not an image ({declared})")
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_IMAGE_BYTES:
                        raise ImageError("image too large")
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise ImageError(f"{type(exc).__name__}") from exc
        body = b"".join(chunks)
        kind = sniff(body)  # trust the bytes over the header, which is sometimes wrong
        if kind is None:
            raise ImageError(f"not an image ({declared or 'no type'})")
        return body, kind

    def close(self) -> None:
        self.client.close()


# --------------------------------------------------------------------------- #
# Drawn covers
# --------------------------------------------------------------------------- #

#: Background and ray colours, picked per category so a topic keeps its look.
_PALETTES = (
    ("#2A1840", "#D9B46A"),
    ("#221335", "#C58BEA"),
    ("#1C1029", "#E3CFA1"),
    ("#2E1B47", "#F0B5D0"),
    ("#1F1433", "#8FD3C8"),
    ("#2A1840", "#F2A65A"),
    ("#241338", "#9DB7F5"),
    ("#1C1029", "#B9E07A"),
)


def cover_svg(seed: str, category: str) -> str:
    """An art deco sunburst cover for a synthetic story: the colours follow the
    category, the ray count and arch follow the story."""
    digest = hashlib.sha1(seed.encode()).digest()
    background, accent = _PALETTES[int(hashlib.sha1(category.encode()).hexdigest(), 16) % len(_PALETTES)]
    rays = 9 + digest[0] % 8
    spread = 150 + digest[1] % 30
    lines = []
    for r in range(rays):
        angle = math.radians(180 + (180 - spread) / 2 + spread * (r + 0.5) / rays)
        x, y = 400 + 640 * math.cos(angle), 520 + 640 * math.sin(angle)
        width = 1.2 + (r % 3) * 1.1
        lines.append(
            f'<line x1="400" y1="520" x2="{x:.1f}" y2="{y:.1f}" stroke="{accent}" '
            f'stroke-width="{width:.1f}" opacity="{0.35 + 0.1 * (r % 3):.2f}"/>'
        )
    arches = "".join(
        f'<path d="M{400 - s} 520 A{s} {s} 0 0 1 {400 + s} 520" fill="none" stroke="{accent}" '
        f'stroke-width="2" opacity="{0.8 - i * 0.18:.2f}"/>'
        for i, s in enumerate((110 + digest[2] % 30, 170 + digest[2] % 30, 230 + digest[2] % 30))
    )
    label = escape(category.upper())
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 520" preserveAspectRatio="xMidYMid slice">'
        f'<defs><radialGradient id="g" cx="50%" cy="100%" r="90%"><stop offset="0" stop-color="{accent}" '
        f'stop-opacity="0.35"/><stop offset="1" stop-color="{background}" stop-opacity="0"/></radialGradient></defs>'
        f'<rect width="800" height="520" fill="{background}"/><rect width="800" height="520" fill="url(#g)"/>'
        f"{''.join(lines)}{arches}"
        f'<circle cx="400" cy="520" r="60" fill="{accent}"/>'
        f'<text x="400" y="96" text-anchor="middle" font-family="Georgia, serif" font-size="34" '
        f'letter-spacing="8" fill="{accent}">{label}</text></svg>'
    )
