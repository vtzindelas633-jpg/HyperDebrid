"""Live integration transfer using only the Blender Foundation's CC BY films."""

import hashlib
import os
import resource
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import libtorrent as lt
import uvicorn
from fastapi.testclient import TestClient
from speed_live import Timing
from test_engine import wait_for

from hyper.api import create


def verify(root):
    from hyper.sources import DEFAULT_ARCHIVE

    mid = os.getenv("MOVIE_ID", "tt1254207")
    dimensions = {
        "tt1254207": "1920x1080",
        "tt1727587": "1920x818",
        "tt2285752": "1920x800",
        "tt0807840": "1920x1080",
    }
    os.environ.update(
        DATA_DIR=str(root),
        PUBLIC_URL="http://testserver",
        COMET_URLS="",
        ARCHIVE_ITEMS=DEFAULT_ARCHIVE,
        MAX_DOWNLOADS="1",
        MAX_JOBS="12",
        MAX_STREAMS="2",
    )

    def isolated():
        return lt.session(
            dict(
                listen_interfaces="127.0.0.1:0",
                enable_dht=False,
                enable_lsd=False,
                enable_upnp=False,
                enable_natpmp=False,
                enable_outgoing_tcp=False,
                enable_outgoing_utp=False,
            )
        )

    app = create(isolated if mid == "tt1727587" else None)
    with TestClient(app) as client:
        admin = {"Authorization": "Bearer " + (root / "ADMIN_KEY").read_text()}
        key = client.post(
            "/admin/keys", json={"name": "Archive"}, headers=admin
        ).json()["key"]
        search = time.perf_counter()
        rows = client.get(f"/addon/{key}/stream/movie/{mid}.json").json()["streams"]
        cold = time.perf_counter() - search
        assert rows, "Metadados do Archive indisponíveis"
        url = rows[0]["url"]
        elapsed = cold
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            timer = Timing(app)
            server = uvicorn.Server(
                uvicorn.Config(
                    timer, lifespan="off", access_log=False, log_level="critical"
                )
            )
            task = client.portal.start_task_soon(server.serve, [sock])
            try:
                wait_for(lambda: server.started, 5)
                cpu = time.process_time()
                start = time.perf_counter()
                first = subprocess.check_output(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-loglevel",
                        "error",
                        "-threads",
                        "2",
                        "-i",
                        f"http://127.0.0.1:{port}" + urlsplit(url).path,
                        "-frames:v",
                        "1",
                        "-f",
                        "framemd5",
                        "-",
                    ],
                    timeout=100,
                    stderr=subprocess.PIPE,
                )
                assert first.count(b"\n0,") == 1
                print(
                    "START",
                    mid,
                    "search",
                    round(elapsed, 3),
                    "TTFB",
                    round(timer.first - start, 3),
                    "frame",
                    round(time.perf_counter() - start, 3),
                    "CPU_s",
                    round(time.process_time() - cpu, 3),
                    "RSS_KiB",
                    resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                report = client.get("/admin/status", headers=admin).json()
                for job in report["jobs"]:
                    print(job["status"], job["bytes"], job["diagnostics"])
                raise RuntimeError(
                    "FFmpeg interrompido: " + type(exc).__name__
                ) from None
            finally:
                server.should_exit = True
                task.result(10)
        hot = time.perf_counter()
        assert client.get(f"/addon/{key}/stream/movie/{mid}.json").json()["streams"]
        print("HOT", mid, round(time.perf_counter() - hot, 4))
        video = root / "first.mp4"
        result = client.get(url, headers={"Range": "bytes=0-4194303"})
        status = client.get("/admin/status", headers=admin).json()
        print(status["network"], status["jobs"][0]["diagnostics"])
        assert result.status_code == 206
        size = int(result.headers["content-range"].split("/")[-1])
        with video.open("wb") as out:
            out.write(result.content)
            for start, end in [
                (size - 2097152, size - 1),
                (size // 2, size // 2 + 65535),
                (1048576, 1114111),
            ]:
                r = client.get(url, headers={"Range": f"bytes={start}-{end}"})
                assert r.status_code == 206 and len(r.content) == end - start + 1
                out.seek(start)
                out.write(r.content)
        frames = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                video,
                "-map",
                "0:v:0",
                "-frames:v",
                "24",
                "-f",
                "framemd5",
                "-",
            ]
        )
        assert dimensions[mid].encode() in frames and frames.count(b"\n0,") == 24
        assert status["jobs"][0]["diagnostics"]["metadata"]
        again = client.get(url, headers={"Range": "bytes=0-65535"})
        assert again.status_code == 206 and again.content == result.content[:65536]
        print(
            mid, dimensions[mid], "24 quadros Full HD decodificados e seeks verificados"
        )
        if mid == "tt1727587":
            assert status["jobs"][0]["diagnostics"]["web_bytes"] > 0
            assert status["jobs"][0]["peers"] == 0
        if mid in ("tt1254207", "tt1727587") and os.getenv("FULL_MOVIE") == "1":
            start = time.perf_counter()
            entire = client.get(url)
            print("MiB/s", round(size / 2**20 / (time.perf_counter() - start), 2))
            assert entire.status_code == 200 and len(entire.content) == size
            digest = hashlib.sha1(entire.content, usedforsecurity=False).hexdigest()
            print("SHA-1", digest)
            assert digest in (
                {"98156e3c26459d43779d4f030921ff5e81f876c8"}
                if mid == "tt1254207"
                else {
                    "84709384d6019f43b4bfe95983272cbab294b64d",
                    "77854c921b8bc452c602296db3a29ba986c7c7ca",
                }
            )
            video.write_bytes(entire.content)
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-xerror",
                    "-threads",
                    "2",
                    "-i",
                    video,
                    "-f",
                    "null",
                    "-",
                ],
                check=True,
            )
            print(mid, size, "bytes decodificados")
        time.sleep(10)
        print(client.get("/admin/status", headers=admin).json()["network"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
