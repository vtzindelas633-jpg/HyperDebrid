"""HyperRecovery and HyperDNS. Only local operator configuration controls processes."""

import asyncio
import ipaddress
import json
import re
import ssl
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psutil

NETWORKS = tuple(
    map(ipaddress.ip_network, ("192.168.0.0/16", "172.16.0.0/12", "10.0.0.0/8"))
)
DOMAIN = re.compile(r"([a-z0-9][a-z0-9-]{0,62})\.duckdns\.org")


def private(ip):
    try:
        return any(ipaddress.ip_address(ip) in net for net in NETWORKS)
    except ValueError:
        return False


def address(cfg, detected):
    fixed = cfg.get("LAN_IP")
    auto = (
        cfg.get(
            "AUTO_LAN",
            "true" if ".duckdns.org" in cfg.get("PUBLIC_URL", "") else "false",
        )
        == "true"
    )
    candidate = detected if auto or not fixed else fixed
    if not private(candidate):
        return None
    subnet = cfg.get("HOME_CIDR")
    if subnet and ipaddress.ip_address(candidate) not in ipaddress.ip_network(
        subnet, strict=False
    ):
        return None
    return candidate


async def update_dns(client, host, ip, path):
    domain = DOMAIN.fullmatch(host)
    if not domain or not private(ip):
        return "Bloqueado"
    try:
        if path.is_symlink() or path.stat().st_mode & 0o077:
            return "Proteja o token com chmod 600"
        token = path.read_text().strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", token):
            return "Token inválido"
        response = await client.get(
            "https://www.duckdns.org/update",
            params={"domains": domain[1], "ip": ip, "token": token},
            follow_redirects=False,
            timeout=8,
        )
        if response.status_code == 200 and response.text.strip() == "OK":
            return "Confirmado • " + ip
    except FileNotFoundError:
        return "Token ausente"
    except (OSError, httpx.HTTPError, ValueError):
        pass
    return "Falha na atualização"


def certificate(cert, key):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    info = ssl._ssl._test_decode_cert(str(cert))
    return (
        int(ssl.cert_time_to_seconds(info["notAfter"])),
        Path(cert).stat().st_mtime_ns,
        Path(key).stat().st_mtime_ns,
    )


def publish(root, info):
    tmp = root / "recovery.tmp"
    tmp.write_text(json.dumps(dict(info, ts=int(time.time())), ensure_ascii=False))
    tmp.replace(root / "recovery.json")
    ready = root / "ready"
    if (
        info["services"]
        and "HyperDebrid" in info["services"]
        and all(
            v["status"] == "Online"
            for k, v in info["services"].items()
            if k in ("HyperDebrid", "Comet")
        )
    ):
        marker = root / "ready.tmp"
        marker.write_text(str(int(time.time())) + "\n")
        marker.replace(ready)
    else:
        ready.unlink(missing_ok=True)


async def healthy(client, url, host=None, service=None):
    try:
        opts = {"sni_hostname": host} if host else {}
        async with asyncio.timeout(5):
            async with client.stream(
                "GET", url, extensions=opts, headers={"Host": host} if host else {}
            ) as response:
                if service in ("HyperDebrid", "Comet") and url.endswith("/health"):
                    if response.status_code != 200:
                        return False
                    body = bytearray()
                    async for part in response.aiter_bytes(4096):
                        body.extend(part)
                        if len(body) > 16384:
                            return False
                    report = json.loads(body)
                    if service == "HyperDebrid":
                        report = report.get("data", {})
                    return report.get("status") == "ok"
                return response.status_code in (
                    200,
                    204,
                    301,
                    302,
                    303,
                    307,
                    308,
                    401,
                    403,
                )
    except (httpx.HTTPError, TimeoutError, ValueError, OSError, AttributeError):
        return False


async def terminate(process):
    if process.returncode is None:
        try:
            process.terminate()
            await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:
            process.kill()
            await process.wait()
        except ProcessLookupError:
            pass


async def listening(url):
    # Never start a duplicate just because the existing listener has bad HTTP/TLS.
    target = urlsplit(url)
    try:
        async with asyncio.timeout(2):
            _, writer = await asyncio.open_connection(
                target.hostname,
                target.port or (443 if target.scheme == "https" else 80),
            )
            writer.close()
            return True
    except (OSError, TimeoutError):
        return False


async def monitor(
    client,
    info,
    name,
    url,
    cmd=None,
    env=None,
    cwd=None,
    host=None,
    interval=15,
    bridge=None,
):
    data = info["services"].setdefault(name, {"recoveries": 0})
    data.update(status="Iniciando", rss=None)
    delay = 2
    failures = 0
    recovered = False
    consecutive = 0
    if bridge and not await listening(url):
        data["managed"] = True
        bridge.touch()
    while True:
        process = None
        start = time.monotonic()
        try:
            if cmd and not await listening(url):
                process = await asyncio.create_subprocess_exec(
                    *cmd,
                    env=env,
                    cwd=cwd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
            while True:
                ok = await healthy(client, url, host, name)
                if ok and recovered:
                    data["recoveries"] += 1
                    recovered = False
                failures = 0 if ok else failures + 1
                data["status"] = (
                    "Online" if ok else "Iniciando" if failures < 4 else "Sem resposta"
                )
                if process:
                    data["pid"] = process.pid
                    try:
                        data["rss"] = psutil.Process(process.pid).memory_info().rss
                    except (psutil.Error, OSError):
                        data["rss"] = None
                    if failures >= 4:
                        break
                    try:
                        await asyncio.wait_for(process.wait(), interval)
                        break
                    except TimeoutError:
                        continue
                if failures >= 4 and (cmd or bridge):
                    if bridge and (data.get("managed") or not await listening(url)):
                        data["managed"] = True
                        bridge.touch()
                    break
                await asyncio.sleep(interval)
        except OSError:
            data["status"] = "Falha ao iniciar"
        finally:
            if process:
                await terminate(process)
        failures = 0
        data.update(status="Recuperando", rss=None, pid=None)
        consecutive += 1
        if time.monotonic() - start > 120:
            delay = 2
            consecutive = 0
        elif consecutive >= 6:
            data["status"] = "Pausa após falhas repetidas"
            await asyncio.sleep(300)
            consecutive = 0
        await asyncio.sleep(delay)
        recovered = True
        delay = min(60, delay * 2)
