import asyncio
import json
import math
import re
import time
from collections import OrderedDict

import httpx

from .engine import HASH
from .sources import tracker_hints
from .state import GiB


def labels(title):
    title = re.sub(r"[._-]+", " ", title.lower())

    def has(pattern):
        return bool(re.search(r"\b(?:" + pattern + r")\b", title))

    resolutions = [
        p
        for p, pattern in [
            (1080, "1080p|full hd|1920x1080"),
        ]
        if has(pattern)
    ]
    if len(resolutions) != 1 or has(
        "720p|480p|1080i|4320p|8k|2160p?|4k|uhd|3840x2160|4096x2160"
    ):
        return None
    brazil = has(
        r"pt ?br|por ?br|pt brazil|portugu[eê]s (?:brasileiro|brasil)|brazilian portuguese"
    )
    portugal = has("pt ?pt|portugu[eê]s de portugal")
    dual = has("dual(?: [aá]udio)?")
    language = (
        ("Dual Áudio • PT-BR" if dual else "PT-BR")
        if brazil
        else "PT-PT"
        if portugal
        else "Dual Áudio"
        if dual
        else ""
    )
    tags = [
        label
        for pattern, label in [
            (r"x ?265|h ?265|hevc", "HEVC"),
            (r"x ?264|h ?264|avc", "H.264"),
            ("av1", "AV1"),
            ("dv|dovi|dolby vision", "Dolby Vision"),
            ("e ?ac ?3|ddp", "E-AC3"),
            ("aac", "AAC"),
        ]
        if has(pattern)
    ]
    if "E-AC3" not in tags and has("ac ?3"):
        tags.append("AC3")
    if has("hdr10|hdr"):
        tags.append(
            "HDR10+" if "hdr10+" in title else "HDR10" if has("hdr10") else "HDR"
        )
    return dict(res=resolutions[0], language=language, tags=tags)


def episode_match(name, episode, strict=True):
    if not episode:
        return True
    pairs = re.findall(
        r"(?i)(?:s(\d{1,3})[ ._-]*e(\d{1,4})|(?<!\d)(\d{1,3})x(\d{1,4})(?!\d))", name
    )
    pairs = [
        (int(a or c), int(b or d)) for a, b, c, d in pairs if not (c and len(c) > 2)
    ]
    return tuple(episode) in pairs if pairs else not strict


def parse(item, episode):
    if not isinstance(item, dict):
        return
    key = str(item.get("infoHash", "")).lower()
    hints = item.get("behaviorHints")
    if not HASH.fullmatch(key) or not isinstance(hints, dict):
        return
    title = hints.get("filename")
    if (
        not isinstance(title, str)
        or len(title) > 512
        or not episode_match(title, episode, False)
    ):
        return
    metadata = labels(title + " " + str(item.get("name", "")))
    if not metadata:
        return
    seeds = re.search(r"👤\s*(\d{1,9})", str(item.get("description", "")))
    size = hints.get("videoSize")
    idx = item.get("fileIdx")
    return dict(
        hash=key,
        trackers=tracker_hints(item.get("sources", [])),
        title=title,
        episode=episode,
        idx=idx if type(idx) is int and idx >= 0 else None,
        seeds=int(seeds[1]) if seeds else None,
        size=size if type(size) is int and 0 < size < 2**60 else 0,
        **metadata,
    )


def score(row, profile, job, history):
    cached = job and job.state == "cached"
    seeds = row["seeds"] or 0
    size = row["size"] / GiB
    # Throughput relative to size, using a seed-count heuristic only without measurements.
    rate = job.speed + job.web_rate if job else 0
    supply = rate / 1024**2 if rate else math.log2(1 + seeds)
    reliability = history.get(row["hash"], 0.5)
    compatible = "H.264" in row["tags"] and row["res"] == 1080
    return (
        (2000 if cached else 0)
        + (
            420
            if row.get("archive") and not (job and job.diag.get("failures", 0) >= 2)
            else 0
        )
        + (300 if job and job.done and rate else 0)
        + (80 if seeds or (job and job.peers) else 0)
        + min(60, 10 * supply / max(1, size / 4))
        + reliability * 60
        + (95 if "PT-BR" in row["language"] else 0)
        + ((65 if profile == "h264" else 40) if compatible else 0)
        + (6 if "HEVC" in row["tags"] else 0)
        - (min(40, size * 3) if size else 14)
        - (150 if job and job.state == "failed" else 0)
    )


class Search:
    def __init__(self, state, engine):
        self.s = state
        self.engine = engine
        self.client = httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            limits=httpx.Limits(
                max_connections=12, max_keepalive_connections=6, keepalive_expiry=30
            ),
        )
        self.limit = asyncio.Semaphore(6)
        self.cache = OrderedDict()
        self.pending = {}
        self.status = {}

    async def query(self, index, kind, mid):
        start = time.monotonic()
        url = self.s.providers[index]
        async with self.limit:
            for attempt in range(3):
                try:
                    async with asyncio.timeout(
                        self.s.options["timeout"] * (0.75 if attempt == 0 else 0.125)
                    ):
                        async with self.client.stream(
                            "GET",
                            f"{url}/stream/{kind}/{mid}.json",
                            timeout=self.s.options["timeout"],
                        ) as response:
                            response.raise_for_status()
                            body = bytearray()
                            async for chunk in response.aiter_bytes():
                                body.extend(chunk)
                                if len(body) > 4 * 1024**2:
                                    raise ValueError

                            rows = json.loads(body)["streams"]
                            if not isinstance(rows, list):
                                raise ValueError
                    self.status[index] = dict(
                        ok=True,
                        ms=round((time.monotonic() - start) * 1000),
                        count=len(rows),
                        ts=int(time.time()),
                    )
                    return rows[:500]
                except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
                    if attempt < 2:
                        await asyncio.sleep(0.15 * 2**attempt)
        self.status[index] = dict(ok=False, ts=int(time.time()))
        self.s.event(f"Comet {index + 1} indisponível")
        return []

    async def fetch(self, kind, mid):
        episode = [int(x) for x in mid.split(":")[1:]]
        groups = await asyncio.gather(
            self.engine.sources.catalog(mid),
            *(
                self.query(i, kind, mid)
                for i in self.s.options["enabled"]
                if i < len(self.s.providers)
            ),
        )
        unique = {}
        for group in groups:
            for item in group:
                row = parse(item, episode)
                if not row:
                    continue
                source = self.engine.sources.entries.get(row["hash"])
                row["archive"] = bool(source and source.item)
                if row["hash"] in unique:
                    prev = unique[row["hash"]]
                    prev["trackers"] = row["trackers"] = sorted(
                        set(row["trackers"] + prev["trackers"])
                    )
                    if source:
                        if row["seeds"] is not None:
                            prev["seeds"] = max(row["seeds"], prev["seeds"] or 0)
                        continue
                if row["hash"] not in unique or (row["seeds"] or 0) > (
                    unique[row["hash"]]["seeds"] or 0
                ):
                    unique[row["hash"]] = row
        ttl = self.s.options["ttl"] if unique else 10
        if (
            not unique
            and mid in self.cache
            and self.cache[mid][0] + 30 > time.monotonic()
        ):
            return
        self.cache[mid] = (time.monotonic() + ttl, list(unique.values())[:150])
        if len(self.cache) > 64:
            self.cache.popitem(last=False)

    async def streams(self, kind, mid, user):
        now = time.monotonic()
        existing = self.cache.get(mid)
        if not existing or existing[0] < now:
            if mid not in self.pending:
                self.pending[mid] = asyncio.create_task(self.fetch(kind, mid))
                self.pending[mid].add_done_callback(
                    lambda _: self.pending.pop(mid, None)
                )
            if not existing or not existing[1] or existing[0] + 30 < now:
                await asyncio.shield(self.pending[mid])
            elif mid in self.cache:
                self.cache.move_to_end(mid)
        history = dict(
            self.s.sql(
                "SELECT hash,(1.0+sum(1-failed))/(2+count(*)) FROM history GROUP BY hash"
            )
        )
        jobs = self.engine.jobs
        ranked = sorted(
            self.cache.get(mid, (0, []))[1],
            key=lambda row: score(row, user["profile"], jobs.get(row["hash"]), history),
            reverse=True,
        )[:24]
        streams = []
        self.s.sql("BEGIN")
        try:
            for row in ranked:
                choices = [row] + [
                    other
                    for other in ranked
                    if other != row
                    and all(other[k] == row[k] for k in ("res", "language", "tags"))
                ][:2]
                j = jobs.get(row["hash"])
                cached = j and j.state == "cached"
                detail = " | ".join(filter(None, [row["language"], *row["tags"]]))
                if "PT-BR" in detail:
                    detail = "🇧🇷 " + detail
                entry = self.engine.sources.entries.get(row["hash"])
                status = (
                    "💾 Cache disponível"
                    if cached
                    else (
                        "Internet Archive • Sob demanda"
                        if entry and entry.item
                        else "🧲 Sob demanda"
                    )
                )
                if row["seeds"] is not None and not cached:
                    status += f" • {row['seeds']} seeders"
                desc = "\n".join(filter(None, [detail, status, row["title"]]))
                streams.append(
                    dict(
                        name=f"⚡ HyperDebrid | {row['res']}p",
                        description=desc,
                        url=self.s.ticket(user["uid"], choices),
                        behaviorHints=dict(notWebReady=True, filename=row["title"]),
                    )
                )
        except Exception:
            self.s.sql("ROLLBACK")
            raise
        else:
            self.s.sql("COMMIT")
        return dict(streams=streams, cacheMaxAge=0)
