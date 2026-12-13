from fastapi.testclient import TestClient
from test_engine import local

from hyper.api import create
from hyper.cloud import capacity


def test_resource_budget():
    assert capacity(4, 256 * 1024**2, 10) == 1
    assert capacity(4, 1024**3, 20) == 2
    assert capacity(3, 4096 * 1024**2, 95) == 1


def test_cloud(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COMET_URLS", "http://127.0.0.1:1")
    monkeypatch.setenv("PUBLIC_URL", "http://192.168.1.100:3000")
    app = create(local)
    with TestClient(app) as c:
        auth = {"Authorization": "Bearer " + (tmp_path / "ADMIN_KEY").read_text()}
        out = c.post("/admin/keys", headers=auth, json=dict(name="Crystal UHD")).json()
        assert out["manifest"].startswith("http://192.168.1.100:3000/")
        assert c.post("/admin/power/off").status_code == 401
        assert c.post("/admin/power/off", headers=auth).json() == {"enabled": False}
        assert app.state.engine.session.is_paused()
        assert (
            c.get("/addon/" + out["key"] + "/stream/movie/tt9999999.json").status_code
            == 503
        )
    with TestClient(create(local)) as c:
        cloud = c.get("/admin/status", headers=auth).json()["cloud"]
        assert not cloud["enabled"] and not cloud["checks"][0]["ok"]
        assert c.post("/admin/power/on", headers=auth).json()["enabled"]
        assert c.delete("/admin/cache", headers=auth).json()["removed"] == 0
