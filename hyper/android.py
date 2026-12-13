"""Foreground supervisor for the Termux PRoot guest."""

import asyncio
import ipaddress
import os
import signal
import sys
import time
from pathlib import Path

from .cloud import lan_address
from .state import credential

ROOT = Path("/srv/data")


async def supervise(name, cmd, env, cwd):
    delay = 2
    while True:
        start = time.monotonic()
        process = await asyncio.create_subprocess_exec(
            *cmd,
            env=env,
            cwd=cwd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            code = await process.wait()
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 10)
                except TimeoutError:
                    process.kill()
                    await process.wait()
        if time.monotonic() - start > 60:
            delay = 2
        print(
            f"{name} encerrou com código {code}. Nova tentativa em {delay}s.",
            flush=True,
        )
        await asyncio.sleep(delay)
        delay = min(60, delay * 2)


async def main():
    cfg = {}
    for line in (ROOT / "android.env").read_text().splitlines():
        k, sep, v = line.partition("=")
        if sep and not k.startswith("#"):
            cfg[k.strip()] = v.strip()
    ip = cfg.get("LAN_IP") or lan_address()
    if not ip or not any(
        ipaddress.ip_address(ip) in ipaddress.ip_network(n)
        for n in ("192.168.0.0/16", "172.16.0.0/12", "10.0.0.0/8")
    ):
        raise SystemExit("Conecte o Wi-Fi e defina LAN_IP em data/android.env")
    tls = cfg.get("TLS_CERT") and cfg.get("TLS_KEY")
    url = cfg.get("PUBLIC_URL") or f"{'https' if tls else 'http'}://{ip}:3000"
    if "localhost" in url or "127.0.0.1" in url:
        raise SystemExit("Use o endereço da rede Wi-Fi.")
    common = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
    comet = dict(
        common,
        DATABASE_TYPE="sqlite",
        ANIME_MAPPING_ENABLED="false",
        FASTAPI_HOST="127.0.0.1",
        FASTAPI_PORT="18080",
        USE_GUNICORN="false",
        EXECUTOR_MAX_WORKERS="1",
        FASTAPI_WORKERS="1",
        LIVE_SCRAPE_TIMEOUT="8",
        STREMTHRU_URL=f"http://{ip}:3000",
    )
    comet.update(
        {
            k: v
            for k, v in cfg.items()
            if k.startswith(("SCRAPE_", "JACKETT_", "PROWLARR_"))
        }
    )
    hd = dict(
        common,
        DATA_DIR=str(ROOT),
        PUBLIC_URL=url,
        HYPERCLOUD_MODE="Android • Termux",
        CACHE_GB="6",
        MAX_STREAMS="2",
        MAX_DOWNLOADS="1",
        MAX_JOBS="12",
        CONNECTIONS="48",
        UPLOAD_KB="256",
        COMET_URLS=cfg.get("COMET_URLS", "http://127.0.0.1:18080"),
    )
    for name in (
        "TRACKERS",
        "ARCHIVE_ITEMS",
        "START_TIMEOUT",
        "METADATA_TIMEOUT",
        "READ_TIMEOUT",
        "STALL_SECONDS",
        "CONNECTIONS",
        "UPLOAD_KB",
    ):
        if name in cfg:
            hd[name] = cfg[name]
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "hyper.api:app",
        "--host",
        ip,
        "--port",
        "3000",
        "--no-access-log",
        "--no-proxy-headers",
        "--limit-concurrency",
        "32",
        "--h11-max-incomplete-event-size",
        "65536",
    ]
    if tls:
        cmd.extend(["--ssl-certfile", cfg["TLS_CERT"], "--ssl-keyfile", cfg["TLS_KEY"]])
    credential(ROOT, "ADMIN_KEY")
    print(
        f"HyperCloud • {url} • chave em data/ADMIN_KEY • Ctrl+C para parar", flush=True
    )
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    tasks = [asyncio.create_task(supervise("HyperDebrid", cmd, hd, "/srv"))]
    if not cfg.get("COMET_URLS"):
        tasks.append(
            asyncio.create_task(
                supervise(
                    "Comet",
                    ["/app/.venv/bin/python", "-m", "comet.main"],
                    comet,
                    "/app",
                )
            )
        )
    try:
        await stop.wait()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
