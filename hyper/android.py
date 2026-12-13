"""Foreground supervisor for the Termux PRoot guest."""

import asyncio
import fcntl
import os
import signal
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .cloud import lan_address
from .recovery import DOMAIN, address, certificate, monitor, publish, update_dns
from .state import credential

ROOT = Path("/srv/data")


def settings():
    cfg = {}
    for line in (ROOT / "android.env").read_text().splitlines():
        k, sep, v = line.partition("=")
        if sep and not k.startswith("#"):
            cfg[k.strip()] = v.strip()
    return cfg


def commands(cfg, ip):
    tls = cfg.get("TLS_CERT") and cfg.get("TLS_KEY")
    if bool(cfg.get("TLS_CERT")) != bool(cfg.get("TLS_KEY")):
        raise ValueError("Configuração TLS incompleta")
    url = cfg.get("PUBLIC_URL") or f"{'https' if tls else 'http'}://{ip}:3000"
    if "localhost" in url or "127.0.0.1" in url:
        raise SystemExit("Use o endereço da rede Wi-Fi.")
    common = dict(
        os.environ,
        MALLOC_ARENA_MAX="2",
        NUMEXPR_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
    )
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
        STREMTHRU_URL=url,
    )
    comet.update(
        {
            k: v
            for k, v in cfg.items()
            if k.startswith(("SCRAPE_", "JACKETT_", "PROWLARR_"))
            and k != "JACKETT_EXEC"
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
    for provider in ("JACKETT", "PROWLARR"):
        for key in (
            "SCRAPE_" + provider,
            provider + "_INDEXERS",
            provider + "_API_KEY",
            provider + "_URL",
        ):
            if key in cfg:
                hd[key] = cfg[key]
    for name in (
        "SILO_ENABLED",
        "TITLE_URLS",
        "WIKIDATA_TITLES",
        "TRACKERS",
        "ARCHIVE_ITEMS",
        "START_TIMEOUT",
        "METADATA_TIMEOUT",
        "READ_TIMEOUT",
        "STALL_SECONDS",
        "PREPARE_TIMEOUT",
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
    return url, cmd, hd, comet


async def main():
    lock = (ROOT / "supervisor.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    cfg = settings()
    credential(ROOT, "ADMIN_KEY")
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    info = {"services": {}, "dns": "Desativado", "expiry": None}
    tasks = {}
    last = None
    comet_url = None
    next_dns = 0
    renew = 0
    flag = ROOT / "stop"
    async with httpx.AsyncClient(
        trust_env=False, timeout=4, limits=httpx.Limits(max_keepalive_connections=0)
    ) as client:
        try:
            if cfg.get("COMET_URLS"):
                for i, provider in enumerate(cfg["COMET_URLS"].split(",")):
                    tasks[f"comet{i}"] = asyncio.create_task(
                        monitor(
                            client,
                            info,
                            f"Comet {i + 1}",
                            provider.strip().rstrip("/") + "/health",
                        )
                    )
            jack = cfg.get("JACKETT_URL", "").rstrip("/")
            if jack and cfg.get("SCRAPE_JACKETT", "false").lower() not in (
                "false",
                "off",
                "none",
                "",
            ):
                exe = cfg.get("JACKETT_EXEC")
                local = urlsplit(jack).hostname in ("127.0.0.1", "localhost")
                cmd = [exe, "--NoRestart", "--NoUpdates"] if local and exe else None
                env = dict(
                    os.environ,
                    DOTNET_gcServer="0",
                    DOTNET_PROCESSOR_COUNT="2",
                    DOTNET_GCConserveMemory="7",
                )
                bridge = (
                    ROOT / "restart-jackett"
                    if local and not cmd and (ROOT / "host-jackett").exists()
                    else None
                )
                tasks["jackett"] = asyncio.create_task(
                    monitor(
                        client,
                        info,
                        "Jackett",
                        jack + "/UI/Dashboard",
                        cmd,
                        env,
                        bridge=bridge,
                    )
                )
            while not stop.is_set() and not flag.exists():
                ip = address(cfg, lan_address())
                if not ip:
                    if "hd" in tasks:
                        old = tasks.pop("hd")
                        old.cancel()
                        await asyncio.gather(old, return_exceptions=True)
                        last = None
                        info["services"]["HyperDebrid"]["status"] = "Aguardando Wi-Fi"
                else:
                    url, cmd, hd, env = commands(cfg, ip)
                    if not cfg.get("COMET_URLS") and url != comet_url:
                        if "comet" in tasks:
                            tasks["comet"].cancel()
                            await asyncio.gather(tasks["comet"], return_exceptions=True)
                        comet_url = url
                        tasks["comet"] = asyncio.create_task(
                            monitor(
                                client,
                                info,
                                "Comet",
                                "http://127.0.0.1:18080/health",
                                ["/app/.venv/bin/python", "-m", "comet.main"],
                                env,
                                "/app",
                            )
                        )

                    host = urlsplit(url).hostname or ""
                    now = time.monotonic()
                    tls = cfg.get("TLS_CERT")
                    stamp = None
                    if tls:
                        try:
                            stamp = certificate(tls, cfg["TLS_KEY"])
                            info["expiry"] = stamp[0]
                            info["tls"] = "Certificado carregável"
                            if (
                                DOMAIN.fullmatch(host)
                                and stamp[0] - time.time() < 30 * 86400
                                and now >= renew
                            ):
                                (ROOT / "renew").touch()
                                renew = now + 43200
                        except (OSError, ValueError, ssl.SSLError):
                            info["tls"] = "Par inválido • recarga suspensa"
                            stamp = last[1] if last else None
                    if (ip, stamp) != last and (stamp or not tls):
                        if "hd" in tasks:
                            tasks["hd"].cancel()
                            await asyncio.gather(tasks["hd"], return_exceptions=True)
                        next_dns = 0
                        last = (ip, stamp)
                        print(
                            f"HyperCloud • {url} • chave em data/ADMIN_KEY", flush=True
                        )
                        probe = f"{'https' if tls else 'http'}://{ip}:3000/health"
                        tasks["hd"] = asyncio.create_task(
                            monitor(
                                client,
                                info,
                                "HyperDebrid",
                                probe,
                                cmd,
                                hd,
                                "/srv",
                                host if tls else None,
                            )
                        )
                    if (
                        DOMAIN.fullmatch(host)
                        and now >= next_dns
                        and cfg.get("HYPERDNS", "true") == "true"
                    ):
                        info["dns"] = await update_dns(
                            client, host, ip, ROOT / "DUCKDNS_TOKEN"
                        )
                        next_dns = now + (
                            900 if info["dns"].startswith("Confirmado") else 120
                        )
                info["renewal"] = (
                    (ROOT / "renew.status").read_text().strip()
                    if (ROOT / "renew.status").exists()
                    else None
                )
                publish(ROOT, info)
                if any(t.done() for t in tasks.values()):
                    raise RuntimeError("Monitor encerrado")
                try:
                    await asyncio.wait_for(stop.wait(), 5)
                except TimeoutError:
                    pass
        finally:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            (ROOT / "ready").unlink(missing_ok=True)
            flag.unlink(missing_ok=True)
            (ROOT / "recovery.json").unlink(missing_ok=True)


if __name__ == "__main__":
    asyncio.run(main())
