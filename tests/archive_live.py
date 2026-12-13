"""Live integration transfer using only the Blender Foundation's CC BY films."""

import hashlib
import os
import subprocess
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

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
    )
    app = create()
    with TestClient(app) as client:
        admin = {"Authorization": "Bearer " + (root / "ADMIN_KEY").read_text()}
        key = client.post(
            "/admin/keys", json={"name": "Archive"}, headers=admin
        ).json()["key"]
        rows = client.get(f"/addon/{key}/stream/movie/{mid}.json").json()["streams"]
        assert rows, "Metadados do Archive indisponíveis"
        url = rows[0]["url"]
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
        again = client.get(url, headers={"Range": "bytes=0-65535"})
        assert again.status_code == 206 and again.content == result.content[:65536]
        print(
            mid, dimensions[mid], "24 quadros Full HD decodificados e seeks verificados"
        )
        if mid == "tt1254207" and os.getenv("FULL_MOVIE") == "1":
            digest = hashlib.sha1(usedforsecurity=False)
            for pos in range(0, size, 4194304):
                part = client.get(
                    url,
                    headers={"Range": f"bytes={pos}-{min(size, pos + 4194304) - 1}"},
                )
                assert part.status_code == 206
                digest.update(part.content)
            print("SHA-1", digest.hexdigest())
            assert digest.hexdigest() == "98156e3c26459d43779d4f030921ff5e81f876c8"
        time.sleep(10)
        print(client.get("/admin/status", headers=admin).json()["network"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
