"""Cold pipeline benchmark. Uses only the supplied local video and loopback peers."""

import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import psutil
import uvicorn
from fastapi.testclient import TestClient
from speed_live import Timing
from test_engine import local, seed, wait_for

from hyper.api import create


def measure(root, video, mode):
    sd = root / "silo"
    sd.mkdir()
    if mode != "lt":
        try:
            os.link(os.environ["TEST_SILO"], sd / "server")
        except OSError:
            shutil.copy(os.environ["TEST_SILO"], sd / "server")
        (sd / "verified").touch()
    os.environ.update(
        DATA_DIR=str(root),
        SILO_ENABLED=str(mode != "lt").lower(),
        COMET_URLS="",
        ARCHIVE_ITEMS="",
        PUBLIC_URL="http://testserver",
        MAX_DOWNLOADS="1",
        RESERVE_MB="1",
    )
    seeder = local()
    key = seed(seeder, video)
    h = seeder.get_torrents()[0]
    torrents = root / "torrents"
    torrents.mkdir()
    (torrents / "tt1254207.torrent").write_bytes(
        b"d4:info" + h.torrent_file().info_section() + b"e"
    )
    stop = threading.Event()

    def launch():
        while not stop.wait(0.1):
            if (sd / "request").exists():
                subprocess.run(
                    ["bash", "scripts/silo.sh", "serve", str(sd)], check=False
                )

    watcher = threading.Thread(target=launch, daemon=True)
    if mode != "lt":
        watcher.start()
    app = create(local)
    proc = psutil.Process()
    cpu = {}
    metrics = {"rss": 0}
    with TestClient(app) as c, socket.socket() as sock:
        admin = {"Authorization": "Bearer " + (root / "ADMIN_KEY").read_text()}
        token = c.post("/admin/keys", headers=admin, json={"name": "Benchmark"}).json()[
            "key"
        ]
        e = app.state.engine
        if mode != "lt":
            # Test-only loopback swarm. The production client blocks 127/8.
            e.silo.blocklist = "test:10.0.0.0-10.255.255.255"

        def feed():
            sent = 0
            killed = False
            while not stop.wait(0.025):
                now = time.perf_counter()
                processes = [proc]
                try:
                    if (sd / "running").exists():
                        processes.append(
                            psutil.Process(int((sd / "running").read_text()))
                        )
                    rss = 0
                    for p in processes:
                        rss += p.memory_info().rss
                        t = p.cpu_times()
                        cpu[p.pid] = t.user + t.system
                    metrics["rss"] = max(metrics["rss"], rss)
                except (OSError, ValueError, psutil.Error):
                    pass
                j = e.jobs.get(key)
                if not j or not j.files:
                    continue
                metrics.setdefault("meta", now)
                if mode != "lt" and e.silo.loaded == key and not killed:
                    if mode == "kill":
                        os.kill(int(e.silo.pid), 15)
                        killed = True
                    elif now - sent > 0.4:
                        h.connect_peer(("127.0.0.1", 6883))
                        sent = now
                elif (mode == "lt" or killed) and not j.peers and now - sent > 0.4:
                    j.handle.connect_peer(("127.0.0.1", seeder.listen_port()))
                    sent = now

        sock.bind(("127.0.0.1", 0))
        timer = Timing(app)
        server = uvicorn.Server(
            uvicorn.Config(
                timer, lifespan="off", access_log=False, log_level="critical"
            )
        )
        task = c.portal.start_task_soon(server.serve, [sock])
        try:
            wait_for(lambda: server.started)
            endpoint = f"/addon/{token}/stream/movie/tt1254207.json"
            times = []
            for _ in range(2):
                t = time.perf_counter()
                url = c.get(endpoint).json()["streams"][0]["url"]
                times.append(round(time.perf_counter() - t, 4))
            link = f"http://127.0.0.1:{sock.getsockname()[1]}" + urlsplit(url).path
            t = proc.cpu_times()
            initial = t.user + t.system
            feeder = threading.Thread(target=feed, daemon=True)
            feeder.start()
            start = time.perf_counter()
            first = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-threads",
                    "2",
                    "-i",
                    link,
                    "-frames:v",
                    "1",
                    "-f",
                    "framemd5",
                    "-",
                ],
                capture_output=True,
                timeout=45,
            )
            frame = time.perf_counter() - start
            job = e.jobs[key]
            print("diagnostics", job.diag, flush=True)
            assert first.stdout.count(b"\n0,") == 1
            # Optional paced playback. Fail on decoding errors or a stuck reader.
            if seconds := int(os.getenv("PACED_SECONDS", "0")):
                began = time.perf_counter()
                decoded = subprocess.run(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-xerror",
                        "-loglevel",
                        "error",
                        "-threads",
                        "2",
                        "-re",
                        "-i",
                        link,
                        "-t",
                        str(seconds),
                        "-map",
                        "0:v:0",
                        "-progress",
                        "pipe:1",
                        "-f",
                        "null",
                        "-",
                    ],
                    capture_output=True,
                    timeout=seconds + 30,
                )
                stamps = [
                    int(row.split(b"=")[1])
                    for row in decoded.stdout.splitlines()
                    if row.startswith(b"out_time_us=")
                ]
                assert decoded.returncode == 0 and stamps[-1] >= (seconds - 0.2) * 1e6
                print(
                    "PACED",
                    mode,
                    seconds,
                    round(time.perf_counter() - began, 3),
                    stamps[-1],
                )
            digest = hashlib.sha256()
            gaps = []
            before = time.perf_counter()
            import httpx

            with httpx.stream("GET", link, timeout=70, trust_env=False) as r:
                assert r.status_code == 200
                for block in r.iter_bytes(65536):
                    now = time.perf_counter()
                    gaps.append(now - before)
                    before = now
                    digest.update(block)
            elapsed = time.perf_counter() - start
            with video.open("rb") as source:
                assert digest.digest() == hashlib.file_digest(source, "sha256").digest()
            if mode == "silo":
                assert job.diag.get("silo_bytes") and not job.diag.get("silo_error"), (
                    job.diag
                )
            if mode == "kill":
                assert job.diag.get("silo_error")
            assert c.head(url).status_code == 200
            for span in ["bytes=-4096", "bytes=8192-16383", "bytes=0-4095"]:
                r = c.get(url, headers={"Range": span})
                with video.open("rb") as f:
                    f.seek(int(r.headers["content-range"].split()[1].split("-")[0]))
                    assert r.status_code == 206 and r.content == f.read(len(r.content))
            print(
                "RESULT",
                mode,
                video.name,
                times,
                dict(
                    metadata=round(metrics["meta"] - start, 3),
                    first=round(timer.first - start, 3),
                    frame=round(frame, 3),
                    total=round(elapsed, 3),
                    MiBs=round(video.stat().st_size / 2**20 / elapsed, 2),
                    gap_gt_1s=sum(g > 1 for g in gaps),
                    max_gap=round(max(gaps), 3),
                    cpu_s=round(sum(cpu.values()) - initial, 3),
                    rss_mb=round(metrics["rss"] / 2**20, 1),
                ),
                flush=True,
            )
        finally:
            stop.set()
            server.should_exit = True
            task.result(10)
    if watcher.is_alive():
        watcher.join(6)
        assert not watcher.is_alive()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        measure(Path(tmp), Path(sys.argv[1]).resolve(), sys.argv[2])
