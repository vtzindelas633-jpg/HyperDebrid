import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from test_engine import local

from hyper.api import create
from hyper.catalog import aliases, identity
from hyper.matching import episode_match
from hyper.search import parse


@pytest.mark.parametrize(
    ("title", "season", "episode", "matches"),
    [
        ("Show.S02E01.1080p.mkv", 2, 1, True),
        ("Show.2x03.FHD.mkv", 2, 3, True),
        ("Show.T03E05.mp4", 3, 5, True),
        ("Show/Temporada 2/Episódio 03.mkv", 2, 3, True),
        ("Show/Season 02/04 - Final.mkv", 2, 4, True),
        ("Show/Season 02/04 - Final.mkv", 1, 4, False),
        ("Show.1920x1080.2024.mkv", 20, 1080, False),
        ("Show.S02.Complete.mp4", 2, 3, False),
    ],
)
def test_episode(title, season, episode, matches):
    assert episode_match(title, [season, episode]) == matches


def test_incomplete():
    h = "a" * 40
    row = parse(
        {
            "url": "magnet:?xt=urn:btih:" + h,
            "name": "FHD",
            "title": "Curta.2010.Dual.PT-BR.HEVC.mkv",
        },
        [],
    )
    assert row["hash"] == h and row["language"] == "Dual Áudio • PT-BR"
    assert parse({"infoHash": h, "title": "Curta.1920x818.H264.mp4"}, [])["res"] == 1080
    assert (
        parse({"infoHash": h, "name": "1080p", "title": "Curta.720p.mkv"}, []) is None
    )
    assert (
        parse({"infoHash": h, "title": "Curta.1080p.mp4", "_pixels": (864, 360)}, [])
        is None
    )
    assert parse({"infoHash": h, "title": "Show.S03.1080p"}, [1, 1]) is None
    assert parse({"infoHash": h, "title": "Show.S03.1080p"}, [3, 1])
    assert (
        parse({"infoHash": h, "title": "Film.1080p.Legendas.PT-BR"}, [])["language"]
        == ""
    )
    assert (
        parse({"infoHash": h, "description": "Curta\n1080p PT-BR"}, [])["language"]
        == "PT-BR"
    )


def test_identity():
    names = aliases(
        dict(
            name="Luz",
            originalTitle="Light",
            translations={"br": "Uma Luz"},
            aliases=["Lumière"],
        )
    )
    assert identity(dict(title="Lumiere.2019.1080p"), "tt1234567", names, "2019")
    assert not identity(dict(title="Light.2022.1080p"), "tt1234567", names, "2019")
    assert not identity(dict(title="Light Two.2019.1080p"), "tt1234567", names, "2019")
    assert not identity(
        dict(title="Light.2019.1080p", imdbId="7654321"), "tt1234567", names, "2019"
    )


def test_wizard(tmp_path, monkeypatch):
    queries = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            u = urlsplit(self.path)
            query = parse_qs(u.query)
            if u.path.endswith("/torznab/api"):
                data = b'<indexers><indexer id="permitted"/></indexers>'
            elif u.path == "/api/v1/indexer":
                data = [dict(id=4, name="Teste", enable=True, protocol="torrent")]
            elif u.path.startswith("/meta/"):
                data = dict(
                    meta=dict(
                        id="tt9000001",
                        name="Original",
                        year=2018,
                        translations={"br": "Um Filme"},
                        aliases=["Outro Nome"],
                    )
                )
            elif u.path.endswith("/all/results"):
                assert query["Tracker[]"] == ["permitted"]
                q = query["Query"][0]
                queries.append(q)
                data = dict(
                    Results=[
                        dict(
                            InfoHash="a" * 40,
                            Title="Um.Filme.2018.1080p.PT-BR.mp4",
                            Seeders=2,
                        ),
                        dict(Title="Um.Filme.2018.1080p"),
                        dict(InfoHash="c" * 40, Title="Um.Filme.2011.1080p"),
                    ]
                    if q == "Um Filme"
                    else []
                )
            elif u.path == "/api/v1/search":
                assert self.headers["X-Api-Key"] == "test-private" and query[
                    "indexerIds"
                ] == ["4"]
                data = (
                    [
                        dict(infoHash="a" * 40, title="Original.2018.FHD.mp4"),
                        dict(
                            infoHash="b" * 40,
                            title="Original.2018.1080p.mp4",
                            seeders=0,
                        ),
                    ]
                    if query["query"] == ["Original"]
                    else []
                )
            else:
                self.send_error(503)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                data if isinstance(data, bytes) else json.dumps(data).encode()
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    for k in ("COMET_URLS", "JACKETT_URL", "PROWLARR_URL", "TITLE_URLS"):
        monkeypatch.setenv(k, base)
    for k in ("JACKETT_API_KEY", "PROWLARR_API_KEY"):
        monkeypatch.setenv(k, "test-private")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    try:
        with TestClient(create(local)) as c:
            auth = {"Authorization": "Bearer " + (tmp_path / "ADMIN_KEY").read_text()}
            assert c.get("/admin/providers").status_code == 401
            inventory = c.get("/admin/providers", headers=auth)
            assert "test-private" not in inventory.text
            assert inventory.json()["inventory"]["JACKETT"]["ids"] == {
                "permitted": "permitted"
            }
            path = "/admin/providers"
            assert (
                c.put(
                    path, headers=auth, json=dict(selected={"JACKETT": ["all"]})
                ).status_code
                == 400
            )
            selected = {"JACKETT": ["permitted"], "PROWLARR": ["4"]}
            assert (
                c.put(
                    path,
                    headers=auth,
                    json=dict(selected=selected, archive="tt9000001=http://localhost"),
                ).status_code
                == 400
            )
            assert c.put(path, headers=auth, json=dict(selected=selected)).is_success
            gate = threading.Barrier(4)

            def concurrent_search(_):
                gate.wait(timeout=5)
                return c.post("/admin/search/tt9000001", headers=auth).json()

            with ThreadPoolExecutor(max_workers=4) as pool:
                reports = list(pool.map(concurrent_search, range(4)))
            report = reports[0]
            assert all(r["accepted"] == 1 for r in reports)
            assert len(queries) == 4
            assert set(queries) == {"tt9000001", "Original", "Um Filme", "Outro Nome"}
            assert report["accepted"] == 1 and report["errors"]["Comet 1"] == "HTTP 503"
            assert sum(report["counts"].values()) == 5 and len(report["drops"]) == 4
            assert "test-private" not in json.dumps(report)
            assert "Hash repetido" in str(report)
            assert (
                c.get("/admin/status", headers=auth).json()["last_search"]["shown"] == 1
            )
            assert c.get("/admin/search").status_code == 401
            key = c.post("/admin/keys", headers=auth, json={"name": "TV"}).json()["key"]
            assert (
                len(
                    c.get(f"/addon/{key}/stream/movie/tt9000001.json").json()["streams"]
                )
                == 1
            )
        with TestClient(create(local)) as c:
            assert c.get(path, headers=auth).json()["selected"] == selected
    finally:
        server.shutdown()
        server.server_close()
