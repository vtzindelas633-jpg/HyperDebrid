"""Measure the addon and verified disk cache with an authorized local 1080p MP4."""

import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

import libtorrent as lt
from fastapi.testclient import TestClient
from test_engine import local

from hyper.api import create


def measure(video, root):
    os.environ.update(
        DATA_DIR=str(root),
        PUBLIC_URL="http://testserver",
        COMET_URLS="",
        ARCHIVE_ITEMS="",
        RESERVE_MB="1",
    )
    fs = lt.file_storage()
    fs.add_file(video.name, video.stat().st_size)
    torrent = lt.create_torrent(fs, 256 * 1024, lt.create_torrent.v1_only)
    lt.set_piece_hashes(torrent, str(video.parent))
    data = torrent.generate()
    key = str(lt.torrent_info(data).info_hashes().v1)
    folder = root / "files" / key
    folder.mkdir(parents=True)
    shutil.copyfile(video, folder / video.name)
    (root / "torrents").mkdir()
    (root / "torrents/tt1254207.torrent").write_bytes(lt.bencode(data))
    with TestClient(create(local)) as client:
        admin = {"Authorization": "Bearer " + (root / "ADMIN_KEY").read_text()}
        uid = client.post(
            "/admin/keys", headers=admin, json={"name": "Benchmark"}
        ).json()["key"]
        endpoint = f"/addon/{uid}/stream/movie/tt1254207.json"
        start = time.perf_counter()
        url = client.get(endpoint).json()["streams"][0]["url"]

        def read(offset):
            res = client.get(url, headers={"Range": f"bytes={offset}-{offset + 65535}"})
            with video.open("rb") as f:
                f.seek(offset)
                assert res.status_code == 206 and res.content == f.read(65536)

        read(0)
        first = time.perf_counter() - start
        searches = []
        seeks = []
        for i in range(80):
            t = time.perf_counter()
            assert "Cache" in client.get(endpoint).json()["streams"][0]["description"]
            searches.append(time.perf_counter() - t)
            t = time.perf_counter()
            read((i * 1537091) % (video.stat().st_size - 65536))
            seeks.append(time.perf_counter() - t)
        print(
            "ms (first, median search, median seek)",
            [
                round(1000 * x, 3)
                for x in (first, statistics.median(searches), statistics.median(seeks))
            ],
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        measure(Path(sys.argv[1]).resolve(), Path(d))
