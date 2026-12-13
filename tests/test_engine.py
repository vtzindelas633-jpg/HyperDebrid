import subprocess
import time
from urllib.parse import urlsplit

import libtorrent as lt
import pytest
from fastapi.testclient import TestClient

from hyper.api import create


def local():
    return lt.session(
        dict(
            listen_interfaces="127.0.0.1:0",
            enable_dht=False,
            enable_lsd=False,
            enable_natpmp=False,
            enable_upnp=False,
        )
    )


def movie(root, name="Teste.1080p.PT-BR.mp4"):
    path = root / name
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1920x1080:rate=24",
            "-t",
            "5",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "ultrafast",
            "-movflags",
            "+faststart",
            str(path),
        ],
        check=True,
    )
    return path


def seed(session, path):
    fs = lt.file_storage()
    fs.add_file(path.name, path.stat().st_size)
    torrent = lt.create_torrent(fs, 256 * 1024, lt.create_torrent.v1_only)
    lt.set_piece_hashes(torrent, str(path.parent))
    info = lt.torrent_info(torrent.generate())
    p = lt.add_torrent_params()
    p.ti = info
    p.save_path = str(path.parent)
    p.flags |= lt.torrent_flags.seed_mode
    p.flags &= ~(lt.torrent_flags.paused | lt.torrent_flags.auto_managed)
    session.add_torrent(p)
    return str(info.info_hashes().v1)


def wait_for(fn, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(0.15)
    pytest.fail("Tempo excedido")


def test_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("START_TIMEOUT", "12")
    monkeypatch.setenv("RESERVE_MB", "1")
    server = local()
    video = movie(tmp_path)
    copy = tmp_path / "Segundo.1080p.mp4"
    copy.write_bytes(video.read_bytes())
    hashes = [seed(server, path) for path in (video, copy)]
    expected = video.read_bytes()
    print("Tamanho", len(expected))
    app = create(local)
    with TestClient(app) as client:
        admin = {"Authorization": "Bearer " + (tmp_path / "data/ADMIN_KEY").read_text()}
        key = client.post(
            "/admin/keys", headers=admin, json={"name": "Celular"}
        ).json()["key"]
        headers = {
            "X-StremThru-Store-Name": "hyperdebrid",
            "X-StremThru-Store-Authorization": "Bearer " + key,
        }
        base = "/v0/store/magnets"
        assert client.get(base).status_code == 401
        for k in hashes:
            r = client.post(
                base,
                headers=headers,
                json={
                    "magnet": "magnet:?xt=urn:btih:"
                    + k
                    + "&ws=http://127.0.0.1/private"
                },
            )
            assert r.json()["data"]["status"] == "queued"
        engine = app.state.engine
        wait_for(lambda: all(j.state == "processing" for j in engine.jobs.values()))
        for j in engine.jobs.values():
            assert not j.handle.url_seeds()
            j.handle.set_download_limit(1024 * 1024)
            j.handle.connect_peer(("127.0.0.1", server.listen_port()))
        job = engine.jobs[hashes[0]]
        try:
            wait_for(lambda: all(j.files for j in engine.jobs.values()), 8)
        finally:
            print(
                [(j.state, j.peers, j.reason, j.done) for j in engine.jobs.values()],
                engine.s.events,
            )
        check = base + "/check?magnet=" + ",".join(hashes)
        assert (
            client.get(check, headers=headers).json()["data"]["items"][0]["status"]
            == "unknown"
        )
        data = client.get(base + "/" + job.key, headers=headers).json()["data"]
        link = client.post(
            "/v0/store/link/generate",
            headers=headers,
            json={"link": data["files"][0]["link"]},
        ).json()["data"]["link"]
        url = urlsplit(link).path
        assert client.get(url + "a").status_code == 403
        response = client.get(url, headers={"Range": "bytes=0-65535"})
        print("Primeiro trecho", response.status_code, job.done, engine.s.events)
        assert response.status_code == 206 and response.content == expected[:65536]
        assert job.done < len(expected) and not job.handle.status().is_seeding
        assert response.headers["content-range"] == f"bytes 0-65535/{len(expected)}"
        assert "content-encoding" not in response.headers
        assert (
            client.get(url, headers={"Range": "bytes=-1024"}).content
            == expected[-1024:]
        )
        assert (
            client.get(url, headers={"Range": "bytes=1024-2047"}).content
            == expected[1024:2048]
        )
        assert client.get(url, headers={"Range": "bytes=999999999-"}).status_code == 416
        assert client.head(url).headers["content-length"] == str(len(expected))
        multi = client.get(url, headers={"Range": "bytes=0-25, 10000-10099"})
        assert multi.status_code == 206 and multi.headers["content-type"].startswith(
            "multipart/byteranges"
        )
        assert expected[:26] in multi.content and expected[10000:10100] in multi.content
        assert int(multi.headers["content-length"]) == len(multi.content)
        wait_for(lambda: all(j.state == "cached" for j in engine.jobs.values()), 35)
        assert (
            client.get(check, headers=headers).json()["data"]["items"][0]["status"]
            == "cached"
        )
        assert client.delete(base + "/" + hashes[1], headers=headers).status_code == 200
        assert client.get(base, headers=headers).json()["data"]["total_items"] == 1
    server.pause()
    with TestClient(create(local)) as client:
        wait_for(
            lambda: (
                client.get(base + "/" + hashes[0], headers=headers).json()["data"][
                    "status"
                ]
                == "cached"
            )
        )
        assert client.get(url).content == expected
        uid = client.get("/v0/store/user", headers=headers).json()["data"]["id"]
        client.delete("/admin/keys/" + uid, headers=admin)
        assert client.get(url).status_code == 403
        assert client.get(base, headers=headers).status_code == 401


def test_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MAX_DOWNLOADS", "1")
    monkeypatch.setenv("START_TIMEOUT", "5")
    monkeypatch.setenv("RESERVE_MB", "1")
    video = movie(tmp_path)
    seeder = local()
    key = seed(seeder, video)
    app = create(local)
    with TestClient(app) as c:
        admin = {"Authorization": "Bearer " + (tmp_path / "data/ADMIN_KEY").read_text()}
        token = c.post("/admin/keys", headers=admin, json={"name": "Smart TV"}).json()[
            "key"
        ]
        headers = {"Authorization": "Bearer " + token}
        uid = c.get("/v0/store/user", headers=headers).json()["data"]["id"]
        engine = app.state.engine
        choices = [dict(hash="c" * 40, res=1080), dict(hash=key, res=1080)]
        link = c.portal.call(engine.s.ticket, uid, choices)
        task = c.portal.start_task_soon(_connect, engine, key, seeder.listen_port())
        response = c.get(urlsplit(link).path, headers={"Range": "bytes=8192-8321"})
        task.result()
        assert (
            response.status_code == 206
            and response.content == video.read_bytes()[8192:8322]
        )
        # Cancelling a losing probe is not a playback failure.
        assert not any(
            h["failed"] for h in c.get("/admin/status", headers=admin).json()["history"]
        )
        loser = engine.jobs["c" * 40]
        assert not loser.readers and loser.handle.status().paused
        assert (
            c.get(urlsplit(link).path, headers={"Range": "bytes=0-7"}).content
            == video.read_bytes()[:8]
        )
        wrong = c.portal.call(engine.s.ticket, uid, [dict(hash=key, res=2160)])
        assert c.get(urlsplit(wrong).path).status_code == 503


async def _connect(engine, key, port):
    import asyncio

    async with asyncio.timeout(14):
        while key not in engine.jobs or engine.jobs[key].state != "processing":  # noqa: ASYNC110
            await asyncio.sleep(0.1)
        engine.jobs[key].handle.connect_peer(("127.0.0.1", port))


@pytest.mark.parametrize(("height", "status"), [(1080, 206), (2160, 503), (720, 503)])
def test_mkv(tmp_path, monkeypatch, height, status):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RESERVE_MB", "1")
    monkeypatch.setenv("START_TIMEOUT", "6")
    path = tmp_path / (
        "Teste.S02E03.2160p.mkv" if height == 2160 else "Teste.S02E03.1080p.mkv"
    )
    width = height * 16 // 9
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=blue:size={width}x{height}",
            "-frames:v",
            "3",
            "-c:v",
            "libx265" if height == 1080 else "libx264",
            *(
                ["-x265-params", "pools=1:frame-threads=1:log-level=error"]
                if height == 1080
                else []
            ),
            "-preset",
            "ultrafast",
            "-threads",
            "2",
            str(path),
        ],
        check=True,
    )
    server = local()
    key = seed(server, path)
    app = create(local)
    with TestClient(app) as client:
        admin = {"Authorization": "Bearer " + (tmp_path / "data/ADMIN_KEY").read_text()}
        token = client.post("/admin/keys", headers=admin, json={"name": "TV"}).json()[
            "key"
        ]
        uid = client.get(
            "/v0/store/user", headers={"Authorization": "Bearer " + token}
        ).json()["data"]["id"]
        engine = app.state.engine
        link = client.portal.call(
            engine.s.ticket,
            uid,
            [dict(hash=key, episode=[2, 3], res=1080)],
        )
        task = client.portal.start_task_soon(
            _connect, engine, key, server.listen_port()
        )
        response = client.get(urlsplit(link).path, headers={"Range": "bytes=0-99"})
        task.result()
        assert response.status_code == status
        if status == 206:
            assert response.content == path.read_bytes()[:100]
            assert response.headers["content-type"] == "video/x-matroska"
        else:
            assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_recovery_busy_queue(tmp_path, monkeypatch):
    import asyncio

    from fastapi import HTTPException
    from starlette.requests import Request

    from hyper.engine import Engine
    from hyper.state import State
    from hyper.stream import HyperStream

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MAX_JOBS", "2")
    monkeypatch.setenv("MAX_DOWNLOADS", "1")
    monkeypatch.setenv("MAX_STREAMS", "1")
    monkeypatch.setenv("RESERVE_MB", "1")
    state = State()
    old = int(time.time()) - 300
    for key in ("a" * 40, "b" * 40):
        state.sql(
            "INSERT INTO jobs VALUES(?,?,?,?)",
            (key, old, old, b"bad" if key.startswith("b") else None),
        )
    state.sql("INSERT INTO users VALUES('u','TV','unused','default')")
    state.db.close()

    async def exercise():
        state = State()
        e = Engine(state, local())
        stream = HyperStream(state, e)
        try:
            assert state.sql("SELECT count(info) FROM jobs").fetchone()[0] == 0
            e.tick()
            assert sum(j.state == "processing" for j in e.jobs.values()) == 1
            target = "c" * 40
            link = state.ticket("u", [dict(hash=target, res=1080)])
            tid, sig = link.split("/")[-2:]

            async def abort():
                await e.wake.wait()
                assert e.jobs[target].readers
                e.tick()
                assert e.jobs[target].state == "processing"
                return {"type": "http.disconnect"}

            request = Request(
                {"type": "http", "method": "GET", "headers": []}, receive=abort
            )
            with pytest.raises(HTTPException) as error:
                await asyncio.wait_for(stream.play(request, tid, sig), 2)
            assert error.value.status_code == 408
            j = e.jobs[target]
            assert not j.readers and not stream.slots.locked()
            j.archive = "sintel_202604"
            j.piece = j.total = 524288
            for _ in range(2):
                e.pump(j, time.monotonic())
                j.web_task.cancel()
                await asyncio.sleep(0.02)
                assert j.web_task is None and not e.tasks
            e.remove(target)
            assert target not in e.jobs
        finally:
            await e.close()
            state.db.close()

    asyncio.run(exercise())


def test_metadata_budget_and_disconnect(tmp_path, monkeypatch):
    import asyncio

    from hyper.engine import Engine
    from hyper.state import State

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MAX_DOWNLOADS", "1")
    state = State()
    e = Engine(state, local())
    try:
        choice = {"hash": "d" * 40, "res": 1080}
        e.warm(choice, "test")
        warm = e.jobs[choice["hash"]]
        assert warm.scouting and warm.handle.status().upload_mode
        warm.warm_until = time.monotonic() - 1
        e.tick()
        assert warm.handle.status().paused and not warm.scouting
        e.scout_limit = 2
        for key in "abc":
            job = e.add(key * 40, "test", [], dict(hash=key * 40, res=1080))
            job.readers += 1
        e.tick()
        assert sum(j.scouting for j in e.jobs.values()) == 2
        assert all(j.handle.status().upload_mode for j in e.jobs.values())
    finally:
        asyncio.run(e.close())
        state.db.close()


def test_global_deadline(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PREPARE_TIMEOUT", "0.9")
    monkeypatch.setenv("MAX_DOWNLOADS", "1")
    app = create(local)
    with TestClient(app) as c:
        admin = {"Authorization": "Bearer " + (tmp_path / "ADMIN_KEY").read_text()}
        token = c.post("/admin/keys", headers=admin, json={"name": "TV"}).json()["key"]
        uid = c.get(
            "/v0/store/user", headers={"Authorization": "Bearer " + token}
        ).json()["data"]["id"]
        e = app.state.engine
        link = c.portal.call(
            e.s.ticket, uid, [dict(hash=k * 40, res=1080) for k in "abc"]
        )
        start = time.monotonic()
        assert c.get(link).status_code == 503
        assert time.monotonic() - start < 2
        assert len(e.jobs) == 2
        assert all(not j.readers and j.handle.status().paused for j in e.jobs.values())


def test_network_rebind(tmp_path, monkeypatch):
    import asyncio

    from hyper.engine import Engine
    from hyper.state import State

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    s = State()
    engine = Engine(s, local())
    try:
        j = engine.add("a" * 40, "u")
        engine.tick()
        for ip in ["127.0.0.2", "127.0.0.1"]:
            monkeypatch.setattr("hyper.engine.lan_address", lambda ip=ip: ip)
            engine.reconnect(time.monotonic())
            wait_for(
                lambda ip=ip: (
                    engine.session.get_settings()["listen_interfaces"] == ip + ":6882"
                    and engine.session.listen_port() == 6882
                )
            )
            assert j.handle.is_valid()
        for _ in range(5):
            engine.dht_nodes = 0
            engine.reconnect(engine.next_rebind + 1)
        assert engine.rebinds == 3
    finally:
        asyncio.run(engine.close())
        s.db.close()
