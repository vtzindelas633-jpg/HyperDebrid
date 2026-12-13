"""Season/episode matching shared by discovery and the actual torrent selector."""

import re

PAIR = re.compile(
    r"(?i)(?<!\d)(?:(?:s|t)(\d{1,3})[ ._-]*e(?:p)?[ ._-]*(\d{1,4})|(\d{1,2})x(\d{1,4}))(?!\d)"
)
SEASON = re.compile(
    r"(?i)\b(?:s|t|season|temporada)\s*(\d{1,3})(?!\d)|\b(\d{1,3})[aªº° ]*temporada\b"
)
EP = re.compile(r"(?i)\b(?:e|ep|episode|epis[oó]dio)\s*(\d{1,4})\b")


def episode_match(name, episode, strict=True):
    if not episode:
        return True
    season, num = episode
    text = re.sub(r"[._/-]+", " ", name)
    pairs = list(PAIR.finditer(name))
    if pairs:
        return any(
            (int(a or c), int(b or d)) == (season, num)
            for a, b, c, d in (p.groups() for p in pairs)
        )
    seasons = {int(a or b) for a, b in SEASON.findall(text)}
    if seasons and season not in seasons:
        return False
    episodes = {int(x) for x in EP.findall(text)}
    if seasons and not episodes:
        bare = re.match(r"^(\d{1,3})(?:\s|[-._])", name.rsplit("/", 1)[-1])
        if bare:
            episodes.add(int(bare[1]))
    if episodes and num not in episodes:
        return False
    return not strict or bool(seasons and episodes)


def select(files, choice):
    videos = [
        f
        for f in files
        if f["name"].lower().endswith((".mkv", ".mp4"))
        and f["size"]
        and not re.search(r"(?i)\bsample\b", f["name"])
        and episode_match(f["path"], choice.get("episode"))
    ]
    if choice.get("idx") is not None:
        videos = [f for f in videos if f["index"] == choice["idx"]]
    if not videos:
        raise ValueError("Nenhum arquivo compatível para o episódio")
    return max(videos, key=lambda f: f["size"])
