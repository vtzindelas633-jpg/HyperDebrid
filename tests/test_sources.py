import asyncio
import socket
from unittest.mock import patch

import httpx
import libtorrent as lt
import pytest
from fastapi.testclient import TestClient
from test_engine import local, wait_for

from hyper.api import create
from hyper.sources import PublicTransport, metainfo, tracker_hints, valid_url


def test_restrict_redirects():
    assert valid_url("https://dn710900.ca.archive.org/0/items/a/a.mp4", "a/a.mp4")
    for url in (
        "https://archive.org.evil.com/download/a/a.mp4",
        "https://archive.org@127.0.0.1/download/a/a.mp4",
        "http://archive.org/download/a/a.mp4",
        "https://archive.org/download/a/%2e%2e/a.mp4",
        "https://archive.org:8443/download/a/a.mp4",
        "https://archive.org/download/other/a.mp4",
    ):
        assert not valid_url(url, "a/a.mp4")
    assert tracker_hints(
        [
            "tracker:http://127.0.0.1/announce",
            "tracker:udp://tracker.opentrackr.org:1337/announce",
        ]
    ) == ["udp://tracker.opentrackr.org:1337/announce"]


def test_private_dns():
    async def test():
        loop = asyncio.get_running_loop()
        with patch.object(
            loop,
            "getaddrinfo",
            return_value=[(socket.AF_INET, 1, 6, "", ("169.254.169.254", 443))],
        ):
            async with httpx.AsyncClient(transport=PublicTransport()) as c:
                with pytest.raises(ValueError, match="DNS"):
                    await c.get("https://archive.org/download/a/a.mp4")

    asyncio.run(test())


def test_local_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RESERVE_MB", "1")
    monkeypatch.setenv("COMET_URLS", "")
    info = {
        b"name": b"Local.1080p.mp4",
        b"length": 12345,
        b"piece length": 16384,
        b"pieces": b"a" * 20,
    }
    data = lt.bencode(
        {
            b"info": info,
            b"url-list": [b"http://127.0.0.1/internal"],
            b"announce": b"http://localhost:9999",
        }
    )
    folder = tmp_path / "torrents"
    folder.mkdir()
    (folder / "tt1234567.torrent").write_bytes(data)
    key, entry = metainfo(data)
    assert not entry.trackers
    app = create(local)
    with TestClient(app) as client:
        admin = {"Authorization": "Bearer " + (tmp_path / "ADMIN_KEY").read_text()}
        token = client.post(
            "/admin/keys", json={"name": "Local"}, headers=admin
        ).json()["key"]
        assert (
            len(
                client.get(f"/addon/{token}/stream/movie/tt1234567.json").json()[
                    "streams"
                ]
            )
            == 1
        )
        client.post(
            "/v0/store/magnets",
            json={"magnet": key},
            headers={"Authorization": "Bearer " + token},
        )
        job = app.state.engine.jobs[key]
        wait_for(lambda: job.files and job.state == "downloading")
        assert (
            job.peers == 0 and not job.handle.url_seeds() and not job.handle.trackers()
        )
        assert job.state == "downloading" and not job.archive


def test_archive_survives_result_limit():
    from hyper.search import parse, score

    common = dict(
        behaviorHints=dict(filename="Bunny.1080p.H264.PT-BR.mp4"), description="👤 120"
    )
    results = [parse(dict(common, infoHash=f"{n:040x}"), []) for n in range(47)]
    archive = parse(
        dict(
            infoHash="f" * 40,
            behaviorHints=dict(filename="big_buck_bunny_1080p_stereo.ia.mp4"),
        ),
        [],
    )
    archive["archive"] = True
    ranked = sorted(
        results + [archive], key=lambda row: score(row, "h264", None, {}), reverse=True
    )
    assert ranked[0] == archive


def test_slow_piece_boundary_and_interruption(tmp_path):
    import hashlib
    from types import SimpleNamespace

    from hyper.sources import Sources

    block = 16384
    payload = b"v" * (2 * block)
    info = {
        b"name": b"test.1080p.mp4",
        b"length": len(payload),
        b"piece length": block,
        b"pieces": hashlib.sha1(payload[:block], usedforsecurity=False).digest() * 2,
    }
    params = lt.add_torrent_params()
    params.ti = lt.torrent_info({b"info": info})
    params.save_path = str(tmp_path)
    session = local()
    handle = session.add_torrent(params)
    # Mirror Engine.admit: add_piece during the initial disk check may be dropped.
    wait_for(lambda: handle.status().state == lt.torrent_status.downloading)
    job = SimpleNamespace(
        piece=block,
        total=len(payload),
        handle=handle,
        web_bytes=0,
        files=[
            dict(offset=0, size=100, path="a"),
            dict(offset=100, size=len(payload) - 100, path="b"),
        ],
    )

    async def run():
        source = Sources.__new__(Sources)

        async def interrupted(path, start, end, total, consume):
            if path == "a":
                consume(payload[:100])
                return
            consume(payload[100:block])
            assert job.web_bytes == block
            await asyncio.sleep(0.05)
            consume(b"wrong")
            raise TimeoutError

        source.get = interrupted
        with pytest.raises(TimeoutError):
            await source.pieces(job, 0, 1)
        assert job.web_bytes == block

        async def resume(path, start, end, total, consume):
            assert start == block - 100
            consume(payload[block:])

        source.get = resume
        await source.pieces(job, 1, 1)
        assert job.web_bytes == len(payload)

    asyncio.run(run())
    wait_for(lambda: handle.status().is_seeding)


def test_tiers():
    from types import SimpleNamespace

    from hyper.search import tier

    job = SimpleNamespace(
        state="downloading",
        complete=set(),
        archive="item",
        web_bytes=0,
        web_rate=0,
        web_last=0,
        diag={},
        done=0,
        speed=0,
        files=[],
    )
    assert tier({}, job) == 0
    assert tier({"archive": True}, job) == 1
    job.done = job.speed = 100
    assert tier({}, job) == 2
    import time

    job.web_last = time.monotonic()
    job.web_bytes = 100
    assert tier({}, job) == 3
    job.state = "cached"
    assert tier({}, job) == 4
