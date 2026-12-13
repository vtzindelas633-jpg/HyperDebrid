"""MatriX.152 loopback API adapter, isolated until native validation.

Callers must supply sanitized, verified v1 torrent metadata and verify every
piece before publishing it. This module does not register an engine or change
the default playback path.
"""

import asyncio
import re

import httpx


class MatrixClient:
    def __init__(self, username, password, *, transport=None):
        self.http = httpx.AsyncClient(
            base_url="http://127.0.0.1:18092",
            auth=(username, password),
            trust_env=False,
            follow_redirects=False,
            timeout=5,
            limits=httpx.Limits(max_connections=2),
            transport=transport,
        )

    @staticmethod
    def check_hash(key):
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{40}", key):
            raise ValueError("BTIH inválido")

    async def upload(self, key, torrent, expected_files):
        """Upload only a caller-sanitized torrent; never accept remote URLs."""
        self.check_hash(key)
        if not isinstance(torrent, bytes) or not 0 < len(torrent) <= 8 * 1024**2:
            raise ValueError("Metadados inválidos")
        # MatriX uses one-based file IDs. The existing engine uses zero-based.
        expected = {f["index"] + 1: f["size"] for f in expected_files}
        if not expected:
            raise ValueError("Arquivos ausentes")
        async with asyncio.timeout(10):
            response = await self.http.post(
                "/torrent/upload", files={"file": ("media.torrent", torrent)}
            )
            item = response.raise_for_status().json()
            while True:
                if not isinstance(item, dict) or item.get("hash") != key:
                    raise ValueError("BTIH divergente")
                stats = item.get("file_stats")
                if stats:
                    actual = {f["id"]: f["length"] for f in stats}
                    if actual != expected or len(stats) != len(expected):
                        raise ValueError("Arquivos divergentes")
                    return item
                await asyncio.sleep(0.1)
                response = await self.http.post(
                    "/torrents", json={"action": "get", "hash": key}
                )
                item = response.raise_for_status().json()

    async def read_range(self, key, file, start, end, consume):
        """Pass bytes to the caller's piece verifier, not directly to Stremio."""
        self.check_hash(key)
        size = file["size"]
        if not 0 <= start <= end < size or not 0 <= file["index"]:
            raise ValueError("Range inválido")
        async with asyncio.timeout(12):
            async with self.http.stream(
                "GET",
                "/stream/media",
                params={"link": key, "index": file["index"] + 1, "play": ""},
                headers={
                    "Range": f"bytes={start}-{end}",
                    "Accept-Encoding": "identity",
                },
            ) as response:
                if (
                    response.status_code != 206
                    or response.headers.get("content-range")
                    != f"bytes {start}-{end}/{size}"
                    or response.headers.get("content-encoding", "identity")
                    != "identity"
                ):
                    raise ValueError("Range inválido no MatriX")
                remaining = end - start + 1
                async for chunk in response.aiter_raw(65536):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError("Resposta excessiva")
                    consume(chunk)
                if remaining:
                    raise ValueError("Resposta truncada")

    async def remove(self, key):
        self.check_hash(key)
        response = await self.http.post(
            "/torrents", json={"action": "rem", "hash": key}
        )
        response.raise_for_status()

    async def close(self):
        await self.http.aclose()
