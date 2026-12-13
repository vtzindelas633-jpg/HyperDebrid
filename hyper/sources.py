"""Operator-authorized metainfo and HTTPS Archive.org web seeds (BEP 19)."""

import asyncio
import hashlib
import ipaddress
import os
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import httpx
import libtorrent as lt

MIB = 1024**2
ITEM = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,160}")
DEFAULT_ARCHIVE = "tt1254207=big_buck_bunny_1080p_stereo"
# Only exact endpoints from this list may be learned from an untrusted release.
PUBLIC_TRACKERS = frozenset(
    (
        "udp://tracker.opentrackr.org:1337/announce",
        "udp://open.stealth.si:80/announce",
        "udp://tracker.torrent.eu.org:451/announce",
        "http://bt1.archive.org:6969/announce",
        "http://bt2.archive.org:6969/announce",
    )
)


def tracker_hints(sources):
    if not isinstance(sources, list):
        return []
    return sorted(
        {s.removeprefix("tracker:") for s in sources[:128] if isinstance(s, str)}
        & PUBLIC_TRACKERS
    )


def valid_url(url, relative):
    if not isinstance(url, str) or any(
        p in ("", ".", "..") or "\\" in p or "%" in p for p in relative.split("/")
    ):
        return False
    u = urlsplit(url)
    if u.scheme != "https" or u.netloc != u.hostname or u.query or u.fragment:
        return False
    if u.hostname == "archive.org":
        return unquote(u.path) == "/download/" + relative
    return bool(
        re.fullmatch(r"(?:ia|dn)\d+\.[a-z]{2}\.archive\.org", u.hostname or "")
        and re.fullmatch(r"/\d+/items/" + re.escape(relative), unquote(u.path))
    )


class PublicTransport(httpx.AsyncHTTPTransport):
    """Connect to the checked IP without a second DNS lookup, preserving TLS SNI."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.hosts = {}

    async def aclose(self):
        await asyncio.gather(
            super().aclose(), *(p.aclose() for p in self.hosts.values())
        )

    async def handle_async_request(self, request):
        host = request.url.host
        answers = await asyncio.get_running_loop().getaddrinfo(
            host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM
        )
        ips = [ipaddress.ip_address(a[4][0]) for a in answers]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise ValueError("DNS não público")
        request.url = request.url.copy_with(host=str(ips[0]))
        request.headers["host"] = host
        request.extensions["sni_hostname"] = host
        # Pinned requests have IP origins. Never reuse another hostname's TLS session.
        if host not in self.hosts and len(self.hosts) < 6:
            self.hosts[host] = httpx.AsyncHTTPTransport(
                limits=httpx.Limits(
                    max_connections=3, max_keepalive_connections=1, keepalive_expiry=25
                )
            )
        if host in self.hosts:
            return await self.hosts[host].handle_async_request(request)
        return await super().handle_async_request(request)


@dataclass
class Source:
    info: bytes
    item: str
    trackers: list
    videos: list


def metainfo(data, item=""):
    if not 0 < len(data) <= 4 * MIB:
        raise ValueError("Tamanho de metadados inválido")
    ti = lt.torrent_info(data)
    fs = ti.layout()
    if (
        ti.priv()
        or not ti.info_hashes().has_v1()
        or not 0 < fs.num_files() <= 5000
        or ti.piece_length() > 32 * MIB
    ):
        raise ValueError("Torrent incompatível")
    if item and (ti.name() != item or not ITEM.fullmatch(item)):
        raise ValueError("Item divergente")
    videos = []
    for i in range(fs.num_files()):
        path = Path(fs.file_path(i))
        if (
            path.is_absolute()
            or ".." in path.parts
            or fs.file_flags(i) & lt.file_storage.flag_symlink
            or (item and path.parts[0] != item)
        ):
            raise ValueError("Caminho inválido")
        if path.suffix.lower() in (".mp4", ".mkv"):
            videos.append((i, path.name, fs.file_size(i)))
    # Drop all network fields. Never import nodes, url-list, httpseeds, xs or peers.
    raw = lt.bdecode(data)
    hints = [raw.get(b"announce", b"")]
    for tier in raw.get(b"announce-list", [])[:32]:
        if isinstance(tier, list):
            hints.extend(tier[:8])
    trackers = tracker_hints(
        [v.decode("ascii", "ignore") for v in hints if isinstance(v, bytes)]
    )
    return str(ti.info_hashes().v1), Source(ti.info_section(), item, trackers, videos)


class Sources:
    def __init__(self, state):
        self.s = state
        self.client = httpx.AsyncClient(
            transport=PublicTransport(
                limits=httpx.Limits(max_connections=4, max_keepalive_connections=0)
            ),
            trust_env=False,
            timeout=20,
        )
        self.entries = {}
        self.local = {}
        self.archives = {}
        self.loaded = set()
        self.limit = asyncio.Semaphore(3)
        folder = state.root / "torrents"
        folder.mkdir(exist_ok=True)
        budget = 32 * MIB
        for path in sorted(folder.glob("*.torrent"))[:128]:
            try:
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.stat().st_size > 4 * MIB
                ):
                    continue
                if path.stat().st_size > budget:
                    state.event("Limite de metadados locais atingido")
                    break
                key, entry = metainfo(path.read_bytes())
                budget -= len(entry.info)
                self.entries[key] = entry
                mid = path.name.split(".")[0]
                self.local.setdefault(mid, []).append(key)
            except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                state.event("Arquivo .torrent inválido")
        for pair in os.getenv("ARCHIVE_ITEMS", DEFAULT_ARCHIVE).split():
            mid, _, item = pair.partition("=")
            if re.fullmatch(r"tt\d{7,10}(:\d+:\d+)?", mid) and ITEM.fullmatch(item):
                self.archives.setdefault(mid, []).append(item)

    async def get(self, relative, start=None, end=None, total=None):
        if any(
            p in ("", ".", "..") or "\\" in p or "%" in p for p in relative.split("/")
        ):
            raise ValueError("Caminho inválido")
        url = "https://archive.org/download/" + quote(relative, safe="/")
        headers = {"Accept-Encoding": "identity"}
        size = 4 * MIB
        if start is not None:
            headers["Range"] = f"bytes={start}-{end}"
            size = end - start + 1
        async with self.limit, asyncio.timeout(35):
            for _ in range(4):
                if not valid_url(url, relative):
                    raise ValueError("Redirecionamento recusado")
                async with self.client.stream(
                    "GET", url, headers=headers, follow_redirects=False
                ) as r:
                    if r.is_redirect:
                        url = r.headers["location"]
                        continue
                    r.raise_for_status()
                    if start is not None:
                        partial = (
                            r.status_code == 206
                            and r.headers.get("content-range")
                            == f"bytes {start}-{end}/{total}"
                        )
                        if not partial and not (
                            r.status_code == 200 and start == 0 and size == total
                        ):
                            raise ValueError("Intervalo divergente")
                    data = bytearray()
                    async for block in r.aiter_raw(65536):
                        if len(data) + len(block) > size:
                            raise ValueError("Resposta excessiva")
                        data.extend(block)
                    if start is not None and len(data) != size:
                        raise ValueError("Resposta incompleta")
                    return bytes(data)
        raise ValueError("Excesso de redirecionamentos")

    async def catalog(self, mid):
        keys = list(self.local.get(mid, []))
        for item in self.archives.get(mid, [])[:8]:
            if item not in self.loaded:
                try:
                    async with asyncio.timeout(12):
                        data = await self.get(f"{item}/{item}_archive.torrent")
                    key, entry = metainfo(data, item)
                    self.entries[key] = entry
                    self.loaded.add(item)
                except (
                    OSError,
                    RuntimeError,
                    ValueError,
                    TypeError,
                    KeyError,
                    httpx.HTTPError,
                ) as exc:
                    self.s.event(
                        "Archive • metadados indisponíveis • " + type(exc).__name__
                    )
                    continue
            keys.extend(k for k, v in self.entries.items() if v.item == item)
        return [
            dict(
                infoHash=k, fileIdx=i, behaviorHints=dict(filename=name, videoSize=size)
            )
            for k in keys
            for i, name, size in self.entries[k].videos
        ]

    async def pieces(self, j, first, last):
        # A piece can straddle multiple files. Always hash the entire piece.
        a = first * j.piece
        b = min((last + 1) * j.piece, j.size)
        data = bytearray()
        for f in j.files:
            start = max(a, f["offset"]) - f["offset"]
            end = min(b, f["offset"] + f["size"]) - f["offset"]
            if start < end:
                data.extend(await self.get(f["path"], start, end - 1, f["size"]))
        if len(data) != b - a:
            raise ValueError("Peça incompleta")
        ti = j.handle.torrent_file()
        for i in range(first, last + 1):
            pos = (i - first) * j.piece
            piece = bytes(data[pos : pos + j.piece])
            if hashlib.sha1(piece, usedforsecurity=False).digest() != ti.hash_for_piece(
                i
            ):
                raise ValueError("Hash da peça divergente")
            if not j.handle.have_piece(i):
                j.handle.add_piece(i, piece, 0)
                j.web_bytes += len(piece)
