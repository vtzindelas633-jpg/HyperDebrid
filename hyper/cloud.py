"""HyperCloud resource sampling and trusted LAN address discovery."""

import asyncio
import ipaddress
import json
import os
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psutil


def lan_address():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            # Route lookup only. UDP connect sends no payload.
            sock.connect(("192.0.2.1", 9))
            ip = ipaddress.ip_address(sock.getsockname()[0])
            if ip.is_private and not ip.is_loopback and not ip.is_link_local:
                return str(ip)
    except OSError:
        pass
    return None


def resources():
    cpu = ram = available = None
    try:
        cpu = psutil.cpu_percent()
    except (OSError, ValueError, IndexError):
        pass
    try:
        m = psutil.virtual_memory()
        ram, available = m.percent, m.available
    except (OSError, ValueError, IndexError, ZeroDivisionError):
        pass
    try:
        cap = int(Path("/sys/fs/cgroup/memory.max").read_text())
        left = max(0, cap - int(Path("/sys/fs/cgroup/memory.current").read_text()))
        available = min(available, left) if available is not None else left
    except (OSError, ValueError):
        pass
    return cpu, ram, available


def capacity(maximum, available, cpu):
    memory_limit = 1 if available is None else max(1, available // (512 * 1024**2))
    return max(
        1, min(maximum, memory_limit, 1 if cpu is not None and cpu >= 90 else maximum)
    )


class HyperCloud:
    def __init__(self, state, engine, search):
        self.s = state
        self.engine = engine
        self.search = search
        self.checks = {}
        self.last = 0
        self.host = urlsplit(state.url).hostname
        self.enabled = not (state.root / "offline").exists()
        if not self.enabled:
            engine.session.pause()
        engine.enabled = self.enabled

    def power(self, enabled):
        flag = self.s.root / "offline"
        if enabled:
            flag.unlink(missing_ok=True)
            self.engine.session.resume()
        else:
            flag.touch()
            self.engine.session.pause()
        self.engine.enabled = self.enabled = enabled
        self.s.event("HyperDebrid ligado" if enabled else "HyperDebrid desligado")

    async def check(self, i):
        url = self.s.providers[i]
        start = time.monotonic()
        try:
            async with asyncio.timeout(2):
                res = await self.search.client.get(url + "/health")
                ok = res.is_success and res.json().get("status") == "ok"
        except (httpx.HTTPError, TimeoutError, ValueError, AttributeError):
            ok = False
        self.checks[i] = dict(
            ok=ok, ms=round((time.monotonic() - start) * 1000), ts=int(time.time())
        )

    async def status(self):
        if time.monotonic() - self.last > 20 or not self.last:
            self.last = time.monotonic()
            await asyncio.gather(
                *(
                    self.check(i)
                    for i in self.s.options["enabled"]
                    if i < len(self.s.providers)
                )
            )
        recovery = {}
        if os.getenv("HYPERCLOUD_MODE"):
            try:
                sample = json.loads((self.s.root / "recovery.json").read_text())
                if time.time() - sample["ts"] < 45:
                    recovery = sample
            except (ValueError, OSError, KeyError, TypeError):
                pass
        host = self.host
        return dict(
            enabled=self.enabled,
            recovery=recovery,
            temperature=self.engine.temp,
            connections=self.engine.connections,
            host=host,
            local=host in ("localhost", "127.0.0.1", "::1"),
            limit=self.engine.slots,
            peers=sum(j.peers for j in self.engine.jobs.values()),
            capacity=self.engine.quota(),
            checks=[
                self.checks.get(i) if i in self.s.options["enabled"] else None
                for i in range(len(self.s.providers))
            ],
            platform=os.getenv("HYPERCLOUD_MODE", "Linux"),
        )


def temperature():
    """Only use identified CPU/SoC sensors, never infer battery temperature."""
    try:
        for zone in Path("/sys/class/thermal").glob("thermal_zone*"):
            try:
                name = (zone / "type").read_text().lower()
                if "cpu" in name or "soc" in name:
                    raw = float((zone / "temp").read_text())
                    value = raw / 1000 if raw > 200 else raw
                    if 0 < value < 130:
                        return round(value, 1)
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return None


def connection_budget(limit, available, cpu, temp, active):
    pressure = (
        (available is not None and available < 384 * 1024**2)
        or (cpu or 0) >= 90
        or (temp or 0) >= 75
    )
    return min(limit, max(8, limit // (3 if pressure else 1 if active else 2)))
