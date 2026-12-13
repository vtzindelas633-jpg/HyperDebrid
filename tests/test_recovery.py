import asyncio
import os
import socket
import ssl
import subprocess
import sys
import time

import httpx
import pytest

from hyper.android import commands
from hyper.cloud import connection_budget
from hyper.recovery import address, certificate, healthy, monitor, publish, update_dns
from hyper.stream import window


def test_budget():
    assert connection_budget(48, 600 * 1024**2, 15, 48, True) == 48
    assert connection_budget(48, 600 * 1024**2, 15, 80, True) == 16
    assert connection_budget(48, None, 15, None, False) == 24
    assert window(500000, 500000, 300000) > window(500000, 500000, 0)
    assert window(1000000000, 0, 10) <= 12 * 1024**2


def test_network_change(tmp_path):
    cfg = {
        "LAN_IP": "192.168.1.10",
        "HOME_CIDR": "192.168.1.0/24",
        "PUBLIC_URL": "https://example.duckdns.org:3000",
        "TLS_CERT": "cert",
        "TLS_KEY": "key",
    }
    assert address(cfg, "10.1.1.1") is None
    assert address(cfg, "1.1.1.1") is None
    ips = ["192.168.1.10", "192.168.1.11"]
    for ip in ips:
        url, cmd, env, _ = commands(cfg, address(cfg, ip))
        assert ip in cmd and url == env["PUBLIC_URL"] == cfg["PUBLIC_URL"]
    token = tmp_path / "token"
    token.write_text("a" * 32)
    token.chmod(0o600)
    received = []

    def check(request):
        assert request.url.host == "www.duckdns.org"
        received.append(request.url.params["ip"])
        return httpx.Response(200, text="OK")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(check)) as client:
            for ip in [*ips, "8.8.8.8", "127.0.0.1", "", None]:
                status = await update_dns(client, "example.duckdns.org", ip, token)
                assert ("Confirmado" in status) == (ip in ips)

    asyncio.run(exercise())
    assert received == ips


def test_certificate_and_sni(tmp_path):
    def issue(days):
        key = tmp_path / f"{days}.key"
        cert = tmp_path / f"{days}.crt"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key),
                "-out",
                str(cert),
                "-days",
                str(days),
                "-subj",
                "/CN=example.duckdns.org",
                "-addext",
                "subjectAltName=DNS:example.duckdns.org",
            ],
            check=True,
            capture_output=True,
        )
        return cert, key

    old = issue(1)
    new = issue(90)
    assert certificate(*old)[0] < time.time() + 2 * 86400 < certificate(*new)[0]
    with pytest.raises(ssl.SSLError):
        certificate(old[0], new[1])

    async def check():
        async def serve(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            writer.close()

        for cert, key in (old, new):
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=context)
            port = server.sockets[0].getsockname()[1]
            async with (
                server,
                httpx.AsyncClient(
                    verify=ssl.create_default_context(cafile=str(cert)), trust_env=False
                ) as client,
            ):
                assert await healthy(
                    client, f"https://127.0.0.1:{port}/health", "example.duckdns.org"
                )

    asyncio.run(check())


def test_process_recovery(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    path = tmp_path / "pid"
    program = f"""import http.server,os,pathlib
server=http.server.HTTPServer(("127.0.0.1",{port}),http.server.SimpleHTTPRequestHandler)
pathlib.Path("pid").write_text(str(os.getpid()))
server.serve_forever()
"""

    async def check():
        info = {"services": {}}
        async with httpx.AsyncClient(trust_env=False) as client:
            task = asyncio.create_task(
                monitor(
                    client,
                    info,
                    "HyperDebrid",
                    f"http://127.0.0.1:{port}/",
                    [sys.executable, "-c", program],
                    cwd=tmp_path,
                    interval=0.3,
                )
            )
            try:
                for step in range(2):
                    async with asyncio.timeout(12):
                        while True:
                            await asyncio.sleep(0.1)
                            status = info["services"]["HyperDebrid"]
                            if (
                                status["status"] == "Online"
                                and status["recoveries"] == step
                            ):
                                break
                    publish(tmp_path, info)
                    assert int((tmp_path / "ready").read_text()) > 0
                    if step == 0:
                        first = int(path.read_text())
                        os.kill(first, 15)
                    else:
                        assert int(path.read_text()) != first
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(check())


def test_ready_handshake(tmp_path):
    import shutil
    from pathlib import Path

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(Path("scripts/cloud.sh"), scripts / "cloud.sh")
    data = tmp_path / "data"
    data.mkdir()
    (data / "host.pid").write_text(str(os.getpid()))
    info = {
        "services": {"Comet": {"status": "Online"}, "HyperDebrid": {"status": "Online"}}
    }
    (data / "ready").touch()
    publish(data, info)
    result = subprocess.run(
        ["bash", scripts / "cloud.sh", "start"],
        capture_output=True,
        timeout=4,
        check=True,
    )
    assert b"online" in result.stdout
    info["services"]["Comet"]["status"] = "Sem resposta"
    publish(data, info)
    assert not (data / "ready").exists()
