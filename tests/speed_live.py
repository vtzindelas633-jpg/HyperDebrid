"""Measure ASGI body delivery with an authorized MP4 and a loopback swarm."""

import asyncio
import hashlib
import os
import resource
import sys
import tempfile
import time
from pathlib import Path
from time import perf_counter

from fastapi.testclient import TestClient
from test_engine import _connect, local, seed, wait_for

from hyper.api import create


class Timing:
    def __init__(self, app):
        self.app = app
        self.first = None

    async def __call__(self, scope, receive, send):
        async def timed(message):
            if message.get("body") and self.first is None:
                self.first = perf_counter()
            await send(message)

        await self.app(scope, receive, timed)


def measure(video, root, miss):
    os.environ.update(
        DATA_DIR=str(root),
        MAX_DOWNLOADS="1",
        COMET_URLS="",
        ARCHIVE_ITEMS="",
        RESERVE_MB="1",
        PUBLIC_URL="http://testserver",
    )
    seeder = local()
    key = seed(seeder, video)
    app = create(local)
    timer = Timing(app)
    with TestClient(timer) as c:
        admin = {"Authorization": "Bearer " + (root / "ADMIN_KEY").read_text()}
        token = c.post("/admin/keys", headers=admin, json={"name": "Bench"}).json()[
            "key"
        ]
        uid = c.get(
            "/v0/store/user", headers={"Authorization": "Bearer " + token}
        ).json()["data"]["id"]
        e = app.state.engine
        choices = [dict(hash=key, res=1080)]
        if miss:
            choices.insert(0, dict(hash="c" * 40, res=1080))
        link = c.portal.call(e.s.ticket, uid, choices)
        connection = c.portal.start_task_soon(_connect, e, key, seeder.listen_port())

        def metadata():
            wait_for(lambda: key in e.jobs and e.jobs[key].files, 25)
            return perf_counter()

        meta = c.portal.start_task_soon(asyncio.to_thread, metadata)
        cpu = time.process_time()
        timer.first = None
        start = perf_counter()
        r = c.get(link)
        elapsed = perf_counter() - start
        first = timer.first - start
        connection.result()
        assert (
            r.status_code == 200
            and hashlib.sha256(r.content).digest()
            == hashlib.sha256(video.read_bytes()).digest()
        )
        print(
            "fallback",
            miss,
            "metadata_s",
            round(meta.result() - start, 3),
            "TTFB_s",
            round(first, 3),
            "MiB/s",
            round(len(r.content) / elapsed / 2**20, 2),
            "CPU_s",
            round(time.process_time() - cpu, 3),
            "rss_KiB",
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        )
        wait_for(lambda: e.jobs[key].state == "cached")
        timer.first = None
        start = perf_counter()
        assert (
            c.get(link, headers={"Range": "bytes=0-65535"}).content == r.content[:65536]
        )
        print("cache_TTFB_s", round(timer.first - start, 4))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        measure(Path(sys.argv[1]), Path(tmp), len(sys.argv) > 2)
