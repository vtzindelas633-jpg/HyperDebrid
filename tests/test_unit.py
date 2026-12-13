import pytest
from fastapi import HTTPException

from hyper.engine import infohash, public_session
from hyper.search import episode_match, labels, parse, score
from hyper.state import State, digest
from hyper.stream import byte_range, select


@pytest.mark.parametrize(
    "title",
    [
        "1080i",
        "720p",
        "4K",
        "2160p",
        "1080p.UHD",
        "4K.720p",
        "8K.4320p",
        "1080p.2160p",
        "480p",
        "unknown",
    ],
)
def test_reject(title):
    assert labels(title) is None


def test_tags():
    assert labels("Filme.1080p.DUAL.PT-BR.HEVC.HDR10+.DV.EAC3") == dict(
        res=1080,
        language="Dual Áudio • PT-BR",
        tags=["HEVC", "Dolby Vision", "E-AC3", "HDR10+"],
    )
    assert labels("1080p.Dual.Áudio.PT-PT.AAC")["language"] == "PT-PT"
    assert labels("1080p.Dual.Audio.AV1")["language"] == "Dual Áudio"
    assert labels("1080p.h.264.AC-3")["tags"] == ["H.264", "AC3"]
    assert labels("1080p.Português")["language"] == ""


def test_series():
    assert episode_match("S01E03.mkv", [1, 3])
    assert not episode_match("S02E03.mkv", [1, 3])
    assert not episode_match("S01E030.mkv", [1, 3])
    files = [
        dict(name=name, path=name, size=100, index=i)
        for i, name in enumerate(("S01E02.mkv", "S01E03.mp4", "S01E03.sample.mkv"))
    ]
    assert select(files, dict(episode=[1, 3]))["index"] == 1
    with pytest.raises(ValueError):
        select(files, dict(episode=[1, 3], idx=0))


def test_rank():
    row = parse(
        dict(
            infoHash="a" * 40,
            description="👤 8",
            behaviorHints=dict(filename="Teste.1080p.PT-BR.AVC"),
        ),
        [],
    )
    assert row["seeds"] == 8
    assert score(row, "h264", None, {}) > score(
        dict(row, language="PT-PT"), "h264", None, {}
    )
    assert score(row, "h264", None, {}) > score(dict(row, seeds=0), "h264", None, {})
    assert score(row, "h264", None, {}) > score(row, "h264", None, {row["hash"]: 0.1})


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("bytes=0-0", (0, 0)),
        ("bytes=5-", (5, 9)),
        ("bytes=-2", (8, 9)),
        ("bytes=5-99", (5, 9)),
        ("bytes=-99", (0, 9)),
        (None, (0, 9)),
    ],
)
def test_ranges(header, expected):
    assert byte_range(header, 10) == expected


@pytest.mark.parametrize(
    "header", ["bytes=-0", "bytes=12-", "bytes=5-3", "bytes=1-2,4-5", "bytes=-", "abc"]
)
def test_invalid_range(header):
    with pytest.raises(HTTPException) as error:
        byte_range(header, 10)
    assert error.value.status_code == 416
    assert error.value.headers["Content-Range"] == "bytes */10"


def test_access(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LINK_TTL", "-1")
    state = State()
    state.sql(
        "INSERT INTO users VALUES(?,?,?,?)", ("1", "PC", digest("secret"), "universal")
    )
    tid, sig = state.ticket("1", []).split("/")[-2:]
    with pytest.raises(HTTPException) as error:
        state.verify(tid, sig)
    assert error.value.status_code == 403
    state.db.close()


def test_ssrf():
    with pytest.raises(HTTPException):
        infohash("http://127.0.0.1/../../etc/passwd")
    with pytest.raises(HTTPException):
        infohash("../" * 50)
    ip_filter = public_session().get_ip_filter()
    for addr in ["127.0.0.1", "10.12.0.1", "169.254.169.254", "192.168.10.3", "::1"]:
        assert ip_filter.access(addr)
