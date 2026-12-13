"""Operator-authorized metainfo and HTTPS Archive.org web seeds (BEP 19)."""

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx
import libtorrent as lt

MIB = 1024**2
ITEM = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,160}")
DEFAULT_ARCHIVE = "tt1254207=big_buck_bunny_1080p_stereo tt1727587=sintel_202604 tt2285752=tears-of-steel_202610 tt0807840=elephants_dream.2006en1920x1080.10bit.flac.5.1"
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
        transport = self.hosts.get(host, super())
        try:
            return await transport.handle_async_request(request)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if len(ips) < 2:
                raise
            request.url = request.url.copy_with(host=str(ips[1]))
            return await transport.handle_async_request(request)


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
            videos.append((i, str(path) if not item else path.name, fs.file_size(i)))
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
        self.redirects = {}
        self.entries = {}
        self.local = {}
        self.unmapped = []
        self.errors = {}
        self.dimensions = {}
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
                if re.fullmatch(r"tt[0-9]{7,10}(:[0-9]+){0,2}", mid):
                    self.local.setdefault(mid, []).append(key)
                else:
                    self.unmapped.append(key)
            except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                state.event("Arquivo .torrent inválido")
        row = state.sql("SELECT value FROM provider_settings WHERE id=3").fetchone()
        self.configure(row[0] if row else "")

    def configure(self, custom):
        self.custom = custom
        self.archives.clear()
        for pair in (
            os.getenv("ARCHIVE_ITEMS", DEFAULT_ARCHIVE) + " " + custom
        ).split():
            mid, _, item = pair.partition("=")
            if re.fullmatch(r"tt\d{7,10}(:\d+){0,2}", mid) and ITEM.fullmatch(item):
                self.archives.setdefault(mid, []).append(item)

    async def get(self, relative, start=None, end=None, total=None, consume=None):
        if any(
            p in ("", ".", "..") or "\\" in p or "%" in p for p in relative.split("/")
        ):
            raise ValueError("Caminho inválido")
        url = "https://archive.org/download/" + quote(relative, safe="/")
        if start is not None:
            url = self.redirects.pop(relative, url)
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
                        url = urljoin(url, r.headers["location"])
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
                    received = 0
                    async for block in r.aiter_raw(65536):
                        received += len(block)
                        if received > size:
                            raise ValueError("Resposta excessiva")
                        if consume is None:
                            data.extend(block)
                        else:
                            consume(block)
                    if start is not None and received != size:
                        raise ValueError("Resposta incompleta")
                    if start is not None and len(self.redirects) < 32:
                        self.redirects[relative] = url
                    return bytes(data)
        raise ValueError("Excesso de redirecionamentos")

    async def dimensions_for(self, key, entry):
        # Archive derivatives can retain 1080p in the filename despite downscaling.
        if entry.item == "big_buck_bunny_1080p_stereo":
            return
        async with (
            self.limit,
            asyncio.timeout(5),
            self.client.stream(
                "GET",
                f"https://archive.org/metadata/{entry.item}",
                follow_redirects=False,
            ) as response,
        ):
            response.raise_for_status()
            body = bytearray()
            async for block in response.aiter_bytes(65536):
                if len(body) + len(block) > 2 * MIB:
                    raise ValueError
                body.extend(block)
            files = json.loads(body)["files"]
        sizes = {
            (x.get("name"), str(x.get("size"))): x
            for x in files
            if isinstance(x, dict) and isinstance(x.get("name"), str)
        }
        for i, name, size in entry.videos:
            record = sizes.get((name, str(size)), {})
            if (
                str(record.get("width", "")).isdigit()
                and str(record.get("height", "")).isdigit()
            ):
                self.dimensions[key, i] = (int(record["width"]), int(record["height"]))

    async def catalog(self, mid):
        parts = mid.split(":")
        aliases = [":".join(parts[:i]) for i in range(len(parts), 0, -1)]
        keys = [key for name in aliases for key in self.local.get(name, [])]
        self.errors.pop(mid, None)
        items = list(
            dict.fromkeys(v for name in aliases for v in self.archives.get(name, []))
        )[:8]

        async def load(item):
            if item not in self.loaded:
                try:
                    async with asyncio.timeout(12):
                        data = await self.get(f"{item}/{item}_archive.torrent")
                    key, entry = metainfo(data, item)
                    self.entries[key] = entry
                    try:
                        await self.dimensions_for(key, entry)
                        self.loaded.add(item)
                    except (
                        OSError,
                        ValueError,
                        TypeError,
                        KeyError,
                        httpx.HTTPError,
                    ) as exc:
                        self.errors[mid] = "Dimensões • " + type(exc).__name__
                except (
                    OSError,
                    RuntimeError,
                    ValueError,
                    TypeError,
                    KeyError,
                    httpx.HTTPError,
                ) as exc:
                    self.errors[mid] = type(exc).__name__
                    self.s.event(
                        "Archive • metadados indisponíveis • " + type(exc).__name__
                    )
                    return

        await asyncio.gather(*(load(item) for item in items))
        keys.extend(k for k, v in self.entries.items() if v.item in items)
        return [
            dict(
                infoHash=k,
                fileIdx=i,
                _pixels=self.dimensions.get((k, i)),
                behaviorHints=dict(filename=name, videoSize=size),
            )
            for k in keys
            for i, name, size in self.entries[k].videos
        ]

    async def pieces(self, j, first, last, reader=None):
        # A piece can straddle multiple files. Always hash the entire piece.
        a = first * j.piece
        b = min((last + 1) * j.piece, getattr(j, "total", 0) or j.size)
        data = bytearray()
        ti = j.handle.torrent_file()
        index = first

        def consume(block):
            # Publish each hash-checked piece immediately, even for a slow
            # multi-piece Range or a piece spanning multiple files.
            nonlocal index
            data.extend(block)
            while index <= last:
                size = min(j.piece, b - index * j.piece)
                if len(data) < size:
                    return
                piece = bytes(data[:size])
                del data[:size]
                if hashlib.sha1(
                    piece, usedforsecurity=False
                ).digest() != ti.hash_for_piece(index):
                    raise ValueError("Hash da peça divergente")
                if not j.handle.have_piece(index):
                    j.handle.add_piece(index, piece, 0)
                    j.web_bytes += size
                index += 1

        for f in j.files:
            start = max(a, f["offset"]) - f["offset"]
            end = min(b, f["offset"] + f["size"]) - f["offset"]
            if start < end:
                if reader:
                    await reader(f, start, end - 1, consume)
                else:
                    await self.get(f["path"], start, end - 1, f["size"], consume)
        if data or index != last + 1:
            raise ValueError("Peça incompleta")
