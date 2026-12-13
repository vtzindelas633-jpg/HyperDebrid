import os
import subprocess
import threading
from pathlib import Path

import httpx
import pytest
import uvicorn
from indexers import serve_indexers
from test_engine import local, movie, seed, wait_for

from hyper.api import create


@pytest.mark.skipif(not os.getenv("COMET_DIR"), reason="Requer Comet e SDK originais")
def test_upstream(tmp_path, monkeypatch):
    root = Path(os.environ["COMET_DIR"]).resolve()
    exe = root / ".venv/bin/python"
    host = os.getenv("TEST_LAN_IP", "127.0.0.1")
    base = f"http://{host}:18328"
    comet = "http://127.0.0.1:18329"
    mid = "tt9999999"
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "hyper"))
    monkeypatch.setenv("RESERVE_MB", "1")
    monkeypatch.setenv("PUBLIC_URL", base)
    monkeypatch.setenv("COMET_URLS", comet)
    app = create(local)
    server = uvicorn.Server(
        uvicorn.Config(app, host=host, port=18328, access_log=False)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_for(lambda: server.started)
    file = movie(tmp_path, "Teste.2025.1080p.WEB-DL.H264.PT-BR.mp4")
    seeder = local()
    btih = seed(seeder, file)
    service, calls = serve_indexers(file, btih)
    provider = f"http://127.0.0.1:{service.server_port}"
    env = dict(
        os.environ,
        DATABASE_TYPE="sqlite",
        DATABASE_PATH=str(tmp_path / "comet.db"),
        ANIME_MAPPING_ENABLED="False",
        FASTAPI_HOST="127.0.0.1",
        FASTAPI_PORT="18329",
        USE_GUNICORN="False",
        SCRAPE_JACKETT="live",
        JACKETT_URL=provider,
        JACKETT_API_KEY=os.urandom(16).hex(),
        JACKETT_INDEXERS='["authorized"]',
        JACKETT_GRAB_KNOWN_HASHES="false",
        SCRAPE_PROWLARR="live",
        PROWLARR_URL=provider,
        PROWLARR_API_KEY=os.urandom(16).hex(),
        PROWLARR_INDEXERS='["1"]',
        STREMTHRU_URL=base,
        PYTHONPATH=str(root),
    )
    child = subprocess.Popen(
        [exe, "-m", "comet.main"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:

        def healthy():
            try:
                return httpx.get(comet + "/health", trust_env=False).is_success
            except httpx.HTTPError:
                return False

        wait_for(healthy, 45)
        with httpx.Client(base_url=base, trust_env=False, timeout=40) as c:
            admin = {
                "Authorization": "Bearer " + (tmp_path / "hyper/ADMIN_KEY").read_text()
            }
            res = c.post("/admin/keys", headers=admin, json={"name": "Contrato"}).json()
            env["TEST_KEY"] = res["key"]
            args = [
                exe,
                Path(__file__).with_name("upstream.py"),
                mid,
                btih,
                file.name,
                str(file.stat().st_size),
            ]
            subprocess.run(
                args, cwd=tmp_path, env=dict(env, PREPARE="1"), check=True, timeout=45
            )
            assert c.get(res["manifest"]).json()["name"] == "HyperDebrid"
            endpoint = res["manifest"].replace(
                "manifest.json", f"stream/movie/{mid}.json"
            )
            streams = c.get(endpoint).json()["streams"]
            assert calls == {"jackett", "prowlarr"}
            assert len(streams) == 1 and "PT-BR" in streams[0]["description"]

            def connect():
                wait_for(
                    lambda: (
                        btih in app.state.engine.jobs
                        and app.state.engine.jobs[btih].state == "processing"
                    )
                )
                app.state.engine.jobs[btih].handle.connect_peer(
                    ("127.0.0.1", seeder.listen_port())
                )

            peer = threading.Thread(target=connect)
            peer.start()
            r = c.get(streams[0]["url"], headers={"Range": "bytes=5-150"})
            peer.join()
            assert streams[0]["url"].startswith(base + "/play/")
            # Close a real socket in mid-response, then resume at the first missing byte.
            with c.stream("GET", streams[0]["url"]) as response:
                first = next(response.iter_bytes(chunk_size=65536))
            resumed = c.get(
                streams[0]["url"], headers={"Range": f"bytes={len(first)}-"}
            )
            assert (
                resumed.status_code == 206
                and first + resumed.content == file.read_bytes()
            )
            assert (
                c.get(streams[0]["url"], headers={"Range": "bytes=-512"}).content
                == file.read_bytes()[-512:]
            )
            assert (
                c.get(streams[0]["url"], headers={"Range": "bytes=0-511"}).content
                == first[:512]
            )
            assert r.status_code == 206 and r.content == file.read_bytes()[5:151]
            wait_for(lambda: app.state.engine.jobs[btih].state == "cached")
            assert (
                "Cache disponível"
                in c.get(endpoint).json()["streams"][0]["description"]
            )
            subprocess.run(args, cwd=tmp_path, env=env, check=True, timeout=45)
    finally:
        service.shutdown()
        service.server_close()
        child.terminate()
        child.wait(timeout=25)
        server.should_exit = True
        thread.join(10)
