"""TorrServer Silo.3. Only verified v1 metadata crosses the loopback boundary."""

import asyncio
import ipaddress
import json
import os
import secrets
import time

import httpx
import libtorrent as lt

from .sources import MIB, tracker_hints


class Silo:
    def __init__(self, state, networks):
        self.s = state
        self.root = state.root / "silo"
        self.enabled = (
            os.getenv("SILO_ENABLED", "").lower() == "true"
            and (self.root / "server").is_file()
            and (self.root / "verified").is_file()
        )
        self.client = None
        self.pid = None
        self.loaded = None
        self.key = None
        self.until = 0
        self.lock = asyncio.Lock()
        self.failures = 0
        self.blocklist = "\n".join(
            f"reserved:{net.network_address}-{net.broadcast_address}"
            for net in map(ipaddress.ip_network, networks)
            if net.version == 4
        )

    def claim(self, j):
        if (
            not self.enabled
            or self.key
            or time.monotonic() < self.until
            or j.archive
            or j.done
            or not j.readers
            or j.piece > 4 * MIB
            or not j.files
            or sum(f["size"] for f in j.files) != j.total
        ):
            return False
        self.key = j.key
        return True

    async def start(self, previous=None):
        config = self.root / "config.yaml"
        if not config.exists():
            password = secrets.token_hex(32)
            tmp = self.root / "config.new"
            tmp.write_text(
                json.dumps(
                    dict(
                        server=dict(host="127.0.0.1", port=18091),
                        auth=dict(owner_password=password),
                        logging=dict(level="error"),
                    )
                )
            )
            tmp.chmod(0o600)
            tmp.replace(config)
        else:
            password = json.loads(config.read_text())["auth"]["owner_password"]
        settings = json.loads(config.read_text())
        if (
            settings.get("server") != {"host": "127.0.0.1", "port": 18091}
            or config.is_symlink()
        ):
            raise ValueError("Configuração inválida")
        if not password or config.stat().st_mode & 0o077:
            raise ValueError("Configuração local insegura")
        if not self.client:
            self.client = httpx.AsyncClient(
                base_url="http://127.0.0.1:18091/api/",
                trust_env=False,
                follow_redirects=False,
                timeout=5,
                limits=httpx.Limits(max_connections=3),
            )
        c = self.client
        (self.root / "request").touch()
        while True:
            try:
                pid = (self.root / "running").read_text().strip()
                if (
                    pid
                    and pid != previous
                    and (await c.get("system/ping")).json().get("status") == "ok"
                ):
                    break
            except (OSError, httpx.HTTPError):
                pass
            await asyncio.sleep(0.1)
        if pid == self.pid:
            return
        c.cookies.clear()
        reply = await c.post(
            "auth/login", json={"username": "owner", "password": password}
        )
        c.headers["Authorization"] = (
            "Bearer " + reply.raise_for_status().json()["token"]
        )
        if (await c.get("system/version")).raise_for_status().json()[
            "version"
        ] != "Silo.3":
            raise ValueError("Versão do Silo divergente")
        cfg = (await c.get("system/torrent-config")).raise_for_status().json()
        desired = dict(
            listen_port=6883,
            upload_rate_kb=192,
            disable_upnp=True,
            enable_ipv6=False,
            preload_size=MIB,
        )
        storage = dict(
            capacity=32 * MIB,
            next_ahead_mb=2,
            readahead_mb=6,
            connections_limit=16,
            use_disk=False,
        )
        if not (
            desired.items() <= cfg.items() and storage.items() <= cfg["storage"].items()
        ):
            cfg.update(desired)
            cfg["storage"].update(storage)
            (await c.post("system/torrent-config", json=cfg)).raise_for_status()
            (self.root / "restart").touch()
            if previous:
                raise ValueError("Configuração não aplicada")
            return await self.start(pid)
        (
            await c.post("system/blocklist", json={"text": self.blocklist})
        ).raise_for_status()
        self.pid = pid
        self.loaded = None

    def torrent(self, j):
        # Never forward magnet URLs, arbitrary tracker URLs, nodes or web seeds.
        info = j.handle.torrent_file().info_section()
        trackers = tracker_hints([r["url"] for r in j.handle.trackers()])
        return lt.bencode(
            {
                b"info": lt.bdecode(info),
                b"announce-list": [
                    [t.encode()] for t in trackers if t.startswith("udp://")
                ],
            }
        )

    async def pieces(self, sources, j, first, last):
        async with self.lock, asyncio.timeout(12 if not j.web_bytes else 9):
            active = self.root / "running"
            if self.pid and active.exists() and active.read_text().strip() == self.pid:
                (self.root / "request").touch()
            else:
                await self.start()
            c = self.client
            if self.loaded != j.key:
                result = await c.post(
                    "torrents",
                    files={"file": ("media.torrent", self.torrent(j))},
                    data={"save_to_db": "false"},
                )
                item = result.raise_for_status().json()
                if item["hash"] != j.key:
                    raise ValueError("BTIH divergente")
                while not item.get("file_stats"):
                    await asyncio.sleep(0.05)
                    item = (await c.get("torrents/" + j.key)).raise_for_status().json()
                layout = {x["id"]: x["length"] for x in item["file_stats"]}
                if layout != {f["index"]: f["size"] for f in j.files}:
                    raise ValueError("Arquivos divergentes")
                self.loaded = j.key

            async def read(f, start, end, consume):
                headers = {
                    "Range": f"bytes={start}-{end}",
                    "Accept-Encoding": "identity",
                }
                async with c.stream(
                    "GET", f"stream/{j.key}/{f['index']}", headers=headers
                ) as response:
                    if (
                        response.status_code != 206
                        or response.headers.get("content-range")
                        != f"bytes {start}-{end}/{f['size']}"
                    ):
                        raise ValueError("Range inválido no Silo")
                    left = end - start + 1
                    async for part in response.aiter_raw(65536):
                        left -= len(part)
                        if left < 0:
                            raise ValueError("Resposta excessiva")
                        consume(part)
                    if left:
                        raise ValueError("Resposta truncada")

            await sources.pieces(j, first, last, read)
            self.failures = 0
            j.diag["silo_bytes"] = j.web_bytes

    def release(self, j, failed=False):
        if self.key != j.key:
            return
        self.key = None
        self.loaded = None
        j.silo = False
        self.pid = None
        if failed:
            self.failures += 1
            self.until = time.monotonic() + min(300, 15 * 2 ** min(self.failures, 4))
        (self.root / "request").unlink(missing_ok=True)

    async def close(self):
        if self.client:
            if self.key and self.pid:
                try:
                    await self.client.delete("torrents/" + self.key, timeout=1)
                except httpx.HTTPError:
                    pass
            await self.client.aclose()
            (self.root / "request").unlink(missing_ok=True)
