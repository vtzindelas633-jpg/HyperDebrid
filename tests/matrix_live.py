"""Live MatriX test using a generated video and an isolated loopback seeder."""

import asyncio
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from test_engine import local, movie, seed

from hyper.matrix import MatrixClient


async def measure(binary, root):
    config = root / "config"
    config.mkdir(mode=0o700)
    password = secrets.token_hex(24)
    (config / "accs.db").write_text(json.dumps({"probe": password}))
    (config / "settings.json").write_text(
        json.dumps(
            {
                "BitTorr": {
                    "StoreSettingsInJson": True,
                    "CacheSize": 32 * 1024**2,
                    "ReaderReadAHead": 10,
                    "PreloadCache": 0,
                    "ConnectionsLimit": 8,
                    "TorrentDisconnectTimeout": 30,
                    "PeersListenPort": 16883,
                    "DisableUPNP": True,
                    "DisableDHT": True,
                    "DisablePEX": True,
                    "RetrackersMode": 0,
                    "EnableLPD": False,
                    "EnableBonjour": False,
                    "EnableIPv6": False,
                    "ResponsiveMode": False,
                }
            }
        )
    )
    video = movie(root)
    expected = video.read_bytes()
    seeder = local()
    key = seed(seeder, video)
    handle = seeder.get_torrents()[0]
    metadata = b"d4:info" + handle.torrent_file().info_section() + b"e"
    client = MatrixClient("probe", password)
    with (root / "matrix.log").open("wb") as log:
        process = subprocess.Popen(
            [
                str(binary),
                "--ip",
                "127.0.0.1",
                "--port",
                "18092",
                "--path",
                str(config),
                "--httpauth",
                "--torrentaddr",
                "127.0.0.1:16883",
            ],
            stdout=log,
            stderr=log,
            env=dict(os.environ, GOMAXPROCS="2", GOMEMLIMIT="96MiB"),
        )
        try:
            started = time.perf_counter()
            async with asyncio.timeout(15):
                while True:
                    if process.poll() is not None:
                        raise RuntimeError("MatriX encerrou antes da inicialização")
                    try:
                        (await client.http.get("/echo")).raise_for_status()
                        break
                    except httpx.HTTPError:
                        await asyncio.sleep(0.1)
            startup = time.perf_counter() - started
            settings = (
                (await client.http.post("/settings", json={"action": "get"}))
                .raise_for_status()
                .json()
            )
            assert settings["DisableDHT"] and settings["DisablePEX"]
            assert not settings["RetrackersMode"] and not settings["EnableLPD"]
            item = {"index": 0, "size": len(expected)}
            started = time.perf_counter()
            await client.upload(key, metadata, [item])
            metadata_time = time.perf_counter() - started

            async def feed():
                while True:
                    handle.connect_peer(("127.0.0.1", 16883))
                    await asyncio.sleep(0.2)

            feeder = asyncio.create_task(feed())
            try:
                digest = hashlib.sha256()
                first = None

                def consume(chunk):
                    nonlocal first
                    if first is None:
                        first = time.perf_counter()
                    digest.update(chunk)

                started = time.perf_counter()
                await client.read_range(key, item, 0, len(expected) - 1, consume)
                elapsed = time.perf_counter() - started
                assert first is not None
                assert digest.digest() == hashlib.sha256(expected).digest()
                parts = []
                await client.read_range(key, item, 4096, 8191, parts.append)
                assert b"".join(parts) == expected[4096:8192]
                print(
                    "MATRIX_LIVE",
                    {
                        "startup_s": round(startup, 3),
                        "metadata_s": round(metadata_time, 3),
                        "first_byte_s": round(first - started, 3),
                        "MiB_s": round(len(expected) / 2**20 / elapsed, 3),
                        "sha256": "verified",
                        "seek": "verified",
                    },
                )
                await client.remove(key)
            finally:
                feeder.cancel()
                try:
                    await feeder
                except asyncio.CancelledError:
                    pass
        finally:
            await client.close()
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        try:
            asyncio.run(measure(Path(sys.argv[1]).resolve(), root))
        except Exception:
            log = root / "matrix.log"
            if log.exists():
                print(log.read_text(errors="replace")[-8000:])
            raise
