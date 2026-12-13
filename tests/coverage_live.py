"""Cross-version local swarm benchmark using operator-supplied authorized clips."""

import hashlib
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import libtorrent as lt
from fastapi.testclient import TestClient
from test_engine import local

from hyper.api import create


def publish(server, root, torrent, paths):
    fs = lt.file_storage()
    for path in paths:
        fs.add_file(str(path.relative_to(root)), path.stat().st_size)
    t = lt.create_torrent(fs, 128 * 1024, lt.create_torrent.v1_only)
    lt.set_piece_hashes(t, str(root))
    data = t.generate()
    torrent.write_bytes(lt.bencode(data))
    p = lt.add_torrent_params()
    p.ti = lt.torrent_info(data)
    p.save_path = str(root)
    p.flags |= lt.torrent_flags.seed_mode
    p.flags &= ~(lt.torrent_flags.paused | lt.torrent_flags.auto_managed)
    server.add_torrent(p)
    return str(p.ti.info_hashes().v1)


def run(root, first, second):
    data = root / "data"
    folder = data / "torrents"
    folder.mkdir(parents=True)
    os.environ.update(
        DATA_DIR=str(data),
        COMET_URLS="",
        ARCHIVE_ITEMS="",
        TITLE_URLS="",
        RESERVE_MB="1",
        START_TIMEOUT="16",
        PUBLIC_URL="http://testserver",
    )
    server = local()
    cases = []
    for mid, clip, name in [
        ("tt1254207", first, "Big.Buck.Bunny.2008.1080p.mp4"),
        ("tt1727587", second, "Sintel.2010.1080p.mp4"),
        ("tt9000010:1:1", first, "Piloto.S01E01.1080p.mp4"),
    ]:
        file = root / name
        shutil.copyfile(clip, file)
        key = publish(server, root, folder / (mid + ".torrent"), [file])
        cases.append((mid, file, key))
    pack = root / "Laboratorio.FullHD"
    pack.mkdir()
    episodes = []
    for season, ep, name, clip in [
        (1, 1, "S01E01.mp4", first),
        (1, 2, "S01E02.mp4", second),
        (2, 1, "Temporada 2/Episódio 1.mkv", first),
        (2, 2, "Temporada 2/02.mp4", second),
    ]:
        file = pack / name
        file.parent.mkdir(exist_ok=True)
        if file.suffix == ".mkv":
            import subprocess

            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    clip,
                    "-map",
                    "0:v:0",
                    "-c",
                    "copy",
                    "-fflags",
                    "+bitexact",
                    file,
                ],
                check=True,
            )
        else:
            shutil.copyfile(clip, file)
        episodes.append((f"tt9000011:{season}:{ep}", file))
    key = publish(server, root, folder / "tt9000011.torrent", [p for _, p in episodes])
    print("BTIH do pacote", key)
    cases.extend((mid, p, key) for mid, p in episodes)
    hits = verified = 0
    app = create(local)
    with TestClient(app) as c:
        admin = {"Authorization": "Bearer " + (data / "ADMIN_KEY").read_text()}
        token = c.post("/admin/keys", headers=admin, json={"name": "Coverage"}).json()[
            "key"
        ]
        engine = app.state.engine
        stop = threading.Event()

        def feed():
            while not stop.wait(0.1):
                for job in list(engine.jobs.values()):
                    if job.state in ("processing", "downloading") and not job.peers:
                        job.handle.connect_peer(("127.0.0.1", server.listen_port()))

        worker = threading.Thread(target=feed, daemon=True)
        worker.start()
        try:
            for mid, path, btih in cases:
                kind = "series" if ":" in mid else "movie"
                rows = c.get(f"/addon/{token}/stream/{kind}/{mid}.json").json()[
                    "streams"
                ]
                if not rows:
                    print(mid, "sem resultado")
                    continue
                hits += 1
                url = rows[0]["url"]
                r = c.get(url, headers={"Range": "bytes=0-65535"})
                if r.status_code != 206:
                    print(
                        mid,
                        r.status_code,
                        engine.jobs[btih].reason,
                        engine.jobs[btih].state,
                        engine.jobs[btih].peers,
                        engine.jobs[btih].handle.get_file_priorities(),
                        engine.jobs[btih].handle.file_progress(),
                        engine.s.events[:2],
                        engine.jobs[btih].diag.get("playback"),
                    )
                    continue
                expected = path.read_bytes()
                assert r.content == expected[:65536]
                for start in [len(expected) - 12000, 4096]:
                    part = c.get(
                        url, headers={"Range": f"bytes={start}-{start + 4095}"}
                    )
                    assert (
                        part.status_code == 206
                        and part.content == expected[start : start + 4096]
                    )
                full = c.get(url)
                assert full.content == expected
                verified += 1
                print(
                    mid,
                    path.suffix,
                    hashlib.sha256(full.content).hexdigest()[:10],
                    "OK",
                )
                if mid == "tt9000011:1:1":
                    time.sleep(0.5)
                    job = engine.jobs[key]
                    print(
                        "Prioridades",
                        job.handle.get_file_priorities(),
                        "progresso",
                        job.handle.file_progress(),
                    )
                    assert sum(bool(x) for x in job.handle.get_file_priorities()) == 1
                    assert job.done < job.total
        finally:
            stop.set()
            worker.join()
    server.pause()
    if verified == len(cases):
        with TestClient(create(local)) as c:
            for _ in range(80):
                rows = c.get(f"/addon/{token}/stream/series/tt9000011:2:2.json").json()[
                    "streams"
                ]
                if rows and "Cache" in rows[0]["description"]:
                    break
                time.sleep(0.1)
            assert "Cache" in rows[0]["description"]
            assert c.get(rows[0]["url"]).content == cases[-1][1].read_bytes()
            print("Reabertura sem seeder OK")
    print("total", len(cases), "listados", hits, "verificados", verified)
    return verified


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder), *map(Path, sys.argv[1:]))
