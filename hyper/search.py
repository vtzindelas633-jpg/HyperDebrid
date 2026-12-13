import asyncio
import hashlib
import json
import math
import os
import re
import time
from collections import OrderedDict

import httpx
from fastapi import HTTPException

from .catalog import Catalog, failure
from .engine import HASH, infohash
from .matching import episode_match, select
from .sources import tracker_hints
from .state import GiB


def labels(title):
    title = re.sub(r"[._-]+", " ", title.lower())

    def has(pattern):
        return bool(re.search(r"\b(?:" + pattern + r")\b", title))

    resolutions = [
        p
        for p, pattern in [
            (
                1080,
                "1080p|full ?hd|fhd|1920 ?[x×] ?(?:1080|10[0-7][0-9]|[89][0-9]{2}|7[3-9][0-9])",
            ),
        ]
        if has(pattern)
    ]
    if len(resolutions) != 1 or has(
        "720p|480p|1080i|4320p|8k|2160p?|4k|uhd|3840x2160|4096x2160"
    ):
        return None
    title = re.sub(
        r"\b(?:legendas?|subs?|subtitles?)[: ]+(?:pt|por) ?br\b|\b(?:pt|por) ?br (?:subs?|subtitles?|legendas?)\b",
        "",
        title,
    )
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


def parse(item, episode, reasons=None):
    def reject(reason):
        if reasons is not None:
            reasons.append(reason)

    if not isinstance(item, dict):
        return reject("Registro inválido")
    if item.get("_match") is False:
        return reject("Título, ano ou IMDb divergente")
    hints = item.get("behaviorHints")
    if not isinstance(hints, dict):
        hints = {}
    key = str(item.get("infoHash") or item.get("InfoHash") or "").strip().lower()
    if not HASH.fullmatch(key):
        try:
            key = infohash(
                str(
                    item.get("magnetUrl")
                    or item.get("MagnetUri")
                    or item.get("url")
                    or ""
                )
            )
        except HTTPException:
            return reject("Sem hash BTIH ou magnet válido")
    desc = str(item.get("description") or "")[:1024]
    fields = [
        hints.get("filename"),
        item.get("Title"),
        item.get("title"),
        item.get("filename"),
        desc.split("\n")[0],
        item.get("name"),
    ]
    title = next(
        (
            v.strip()
            for v in fields
            if isinstance(v, str)
            and v.strip()
            and "://" not in v
            and "magnet:?" not in v
        ),
        "",
    )
    if not title or len(title) > 512:
        return reject("Nome ausente ou excessivo")
    if not episode_match(title, episode, False):
        return reject("Temporada ou episódio divergente")
    if re.search(r"(?i)\bsample\b", title):
        return reject("Amostra")
    context = " ".join(
        str(v)[:512] for v in fields + [item.get("resolution"), desc] if v
    )
    if episode and not episode_match(context, episode, False):
        return reject("Temporada ou episódio divergente")
    pixels = item.get("_pixels")
    if isinstance(pixels, tuple):
        w, h = pixels
        if w != 1920 or not 720 < h <= 1080:
            return reject(f"Dimensões do catálogo {w}×{h}")
        context += " 1080p"
    metadata = labels(context)
    if not metadata:
        if re.search(
            r"(?i)\b(?:480p|720p|1080i|2160p?|4320p|4k|8k|uhd|3840x2160|4096x2160)\b",
            context,
        ):
            return reject("Resolução incompatível")
        return reject("Sem indicação de Full HD")
    seeds = re.search(r"👤\s*(\d{1,9})", desc)
    number = item.get("Seeders", item.get("seeders"))
    size = hints.get("videoSize") or item.get("size") or item.get("Size")
    idx = item.get("fileIdx")
    return dict(
        hash=key,
        trackers=tracker_hints(item.get("sources", [])),
        title=title,
        episode=episode,
        idx=idx if type(idx) is int and idx >= 0 else None,
        seeds=number
        if type(number) is int and number >= 0
        else int(seeds[1])
        if seeds
        else None,
        size=size if type(size) is int and 0 < size < 2**60 else 0,
        **metadata,
    )


def cached_file(job, row):
    return bool(
        job
        and (
            job.state == "cached"
            or (row.get("idx") is not None and row["idx"] in job.complete)
        )
    )


def tier(row, job):
    if cached_file(job, row):
        return 4
    if (
        job
        and job.archive
        and job.web_bytes
        and job.web_last
        and time.monotonic() - job.web_last < 90
        and not job.diag.get("failures")
    ):
        return 3
    if job and job.done and (job.speed or job.web_rate):
        return 2
    if row.get("metadata") or row.get("archive") or (job and job.files):
        return 1
    return 0


def score(row, profile, job, history, latency=None, perf=None):
    seeds = row["seeds"] or 0
    size = row["size"] / GiB
    # Throughput relative to size, using a seed-count heuristic only without measurements.
    rate = job.speed + job.web_rate if job else 0
    supply = rate / 1024**2 if rate else math.log2(1 + seeds)
    reliability = history.get(row["hash"], 0.5)
    compatible = "H.264" in row["tags"] and row["res"] == 1080
    return (
        1000 * tier(row, job)
        + (min(40, perf[0] / 131072) + 25 / (1 + perf[1] / 1000) if perf else 0)
        + min(90, 12 * (job.peers if job else 0))
        + (40 / (1 + latency / 1000) if latency is not None else 0)
        + (12 if row.get("archive") else 0)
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
        self.ready = {}
        self.cooldown = {}
        state.sql(
            "CREATE TABLE IF NOT EXISTS search_scope(mid TEXT PRIMARY KEY, fingerprint TEXT)"
        )
        state.sql(
            "CREATE TABLE IF NOT EXISTS source_perf(hash TEXT PRIMARY KEY, rate REAL, meta_ms REAL, stamp INTEGER)"
        )
        self.status = {}
        self.catalog = Catalog(state, self.client)
        self.reports = OrderedDict()
        self.capacity = 16 if os.getenv("HYPERCLOUD_MODE") else 64
        self.latest = None
        state.sql(
            "CREATE TABLE IF NOT EXISTS hyper_cache(mid TEXT PRIMARY KEY,created INTEGER,rows TEXT)"
        )

    async def query(self, index, kind, mid):
        start = time.monotonic()
        url = self.s.providers[index]
        count, until = self.cooldown.get(index, (0, 0))
        if until > start:
            self.status[index] = dict(
                ok=False, error="Em pausa após falhas", ts=int(time.time())
            )
            return []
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
                    self.cooldown.pop(index, None)
                    self.status[index] = dict(
                        ok=True,
                        ms=round((time.monotonic() - start) * 1000),
                        count=len(rows),
                        ts=int(time.time()),
                    )
                    return rows[:500]
                except (
                    httpx.HTTPError,
                    TimeoutError,
                    ValueError,
                    KeyError,
                    TypeError,
                ) as exc:
                    problem = failure(exc)
                    if isinstance(
                        exc, httpx.HTTPStatusError
                    ) and exc.response.status_code in (401, 403, 404, 429, 503):
                        break
                    if attempt < 2:
                        await asyncio.sleep(0.15 * 2**attempt)
        self.cooldown[index] = (
            count + 1,
            time.monotonic() + (min(120, 10 * 2 ** min(count, 4)) if count else 0),
        )
        self.status[index] = dict(ok=False, error=problem, ts=int(time.time()))
        self.s.event(f"Comet {index + 1} indisponível")
        return []

    def scope(self):
        src = self.engine.sources
        params = [
            self.s.providers,
            self.s.options["enabled"],
            self.catalog.selected,
            self.catalog.links,
            self.catalog.urls,
            src.archives,
            src.local,
            src.unmapped,
            os.getenv("WIKIDATA_TITLES"),
        ]
        return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()

    async def fetch(self, kind, mid):
        errors = {}
        src = self.engine.sources
        groups = {}
        ready = self.ready[mid]

        def publish(data):
            groups.update(data)
            if ready.is_set() or not any(data.values()):
                return
            self.merge(mid, groups, errors, False)
            if self.evaluate(mid):
                ready.set()

        async def run(label, work, index=None):
            try:
                rows = await work
                if index is not None:
                    status = self.status[index]
                    if not status["ok"]:
                        errors[label] = status["error"]
                    elif status.get("count", 0) > 500:
                        errors[label] = "Limite de 500"
                if label == "Catálogo autorizado" and mid in src.errors:
                    errors["Archive"] = src.errors.pop(mid)
                publish({label: rows} if label else rows)
            except Exception as exc:
                errors[label or "Busca complementar"] = type(exc).__name__

        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(run("Catálogo autorizado", src.catalog(mid)))
                tasks.create_task(
                    run("", self.catalog.supplement(kind, mid, src, errors, publish))
                )
                for i in self.s.options["enabled"]:
                    if i < len(self.s.providers):
                        tasks.create_task(
                            run(f"Comet {i + 1}", self.query(i, kind, mid), i)
                        )
            self.merge(mid, groups, errors, True)
        finally:
            ready.set()

    def merge(self, mid, groups, errors, final):
        episode = [int(x) for x in mid.split(":")[1:]]
        sources = self.engine.sources
        unique = {}
        drops = []
        resolved = {}
        for provider, group in groups.items():
            for n, item in enumerate(group, 1):
                reasons = []
                row = parse(item, episode, reasons)
                if not row and reasons[0] in (
                    "Sem indicação de Full HD",
                    "Nome ausente ou excessivo",
                ):
                    k = str(item.get("infoHash") or item.get("InfoHash") or "").lower()
                    j = self.engine.jobs.get(k)
                    entry = sources.entries.get(k)
                    files = (
                        j.files
                        if j and j.files
                        else [
                            dict(index=i, name=name, path=name, size=size)
                            for i, name, size in entry.videos
                        ]
                        if entry
                        else []
                    )
                    try:
                        f = select(
                            files, dict(episode=episode, idx=item.get("fileIdx"))
                        )
                    except ValueError:
                        pass
                    else:
                        hints = dict(filename=f["name"], videoSize=f["size"])
                        resolution = (
                            "1080p"
                            if j and f["index"] in j.probes
                            else item.get("resolution")
                        )
                        row = parse(
                            dict(
                                item,
                                behaviorHints=hints,
                                resolution=resolution,
                                fileIdx=f["index"],
                            ),
                            episode,
                        )
                if not row:
                    drops.append([provider, n, reasons[0]])
                    continue
                key = row["hash"]
                source = sources.entries.get(key)
                row["archive"] = bool(source and source.item)
                row["metadata"] = bool(source)
                row["provider"] = provider
                row["number"] = n
                if source and episode and key not in resolved:
                    try:
                        f = select(
                            [
                                dict(index=i, path=name, name=name, size=size)
                                for i, name, size in source.videos
                            ],
                            dict(episode=episode),
                        )
                    except ValueError:
                        drops.append([provider, n, "Episódio ausente nos metadados"])
                        continue
                    resolved[key] = f
                if key in resolved:
                    f = resolved[key]
                    row.update(idx=f["index"], size=f["size"], title=f["name"])
                if key in unique:
                    prev = unique[key]
                    prev["trackers"] = sorted(set(row["trackers"] + prev["trackers"]))
                    if not prev["language"] and row["language"]:
                        prev["language"] = row["language"]
                    if not prev["tags"]:
                        prev["tags"] = row["tags"]
                    if row["seeds"] is not None:
                        prev["seeds"] = max(row["seeds"], prev["seeds"] or 0)
                    drops.append([provider, n, "Hash repetido"])
                    continue
                unique[key] = row
        saved = self.s.sql(
            "SELECT created,rows FROM hyper_cache WHERE mid=?", (mid,)
        ).fetchone()
        if saved:
            for row in json.loads(saved["rows"]):
                key = row["hash"]
                if key not in unique and cached_file(self.engine.jobs.get(key), row):
                    row["provider"] = "Cache local"
                    unique[key] = row
        ordered = sorted(
            unique.values(),
            key=lambda r: score(r, "h264", self.engine.jobs.get(r["hash"]), {}),
            reverse=True,
        )
        for row in ordered[150:]:
            drops.append([row["provider"], row["number"], "Limite de 150 candidatos"])
        rows = ordered[:150]
        if rows and final:
            self.s.sql(
                "INSERT OR REPLACE INTO search_scope VALUES(?,?)", (mid, self.scope())
            )
            self.s.sql(
                "INSERT OR REPLACE INTO hyper_cache VALUES(?,?,?)",
                (mid, int(time.time()), json.dumps(rows)),
            )
            self.s.sql(
                "DELETE FROM hyper_cache WHERE mid IN (SELECT mid FROM hyper_cache ORDER BY created DESC LIMIT -1 OFFSET 128)"
            )
        if final:
            self.s.sql(
                "DELETE FROM source_perf WHERE stamp<?", (int(time.time()) - 7 * 86400,)
            )
            self.s.sql(
                "DELETE FROM search_scope WHERE mid NOT IN (SELECT mid FROM hyper_cache)"
            )
            if not rows and not errors:
                self.s.sql("DELETE FROM hyper_cache WHERE mid=?", (mid,))
        self.reports[mid] = dict(
            id=mid,
            ts=int(time.time()),
            counts={k: len(v) for k, v in groups.items()},
            errors=dict(errors),
            drops=drops,
        )
        self.reports.move_to_end(mid)
        ttl = self.s.options["ttl"] if rows else 10
        self.cache[mid] = (time.monotonic() + ttl, rows)
        self.cache.move_to_end(mid)
        if len(self.cache) > self.capacity:
            expired, _ = self.cache.popitem(last=False)
            self.reports.pop(expired, None)

    def evaluate(self, mid):
        report = self.reports.get(
            mid,
            dict(
                id=mid,
                counts={},
                errors={"Busca": "Resultado expirado"},
                ts=int(time.time()),
            ),
        )
        drops = list(report.get("drops", []))
        viable = []
        availability = []
        for row in self.cache.get(mid, (0, []))[1]:
            j = self.engine.jobs.get(row["hash"])
            reason = None
            if j and j.files:
                try:
                    file = select(j.files, row)
                    row["idx"] = file["index"]
                    reason = j.invalid.get(file["index"])
                except ValueError:
                    reason = "Arquivo ou episódio ausente no torrent"
            cached = cached_file(j, row)
            if (
                j
                and not cached
                and (
                    j.state == "failed"
                    or time.time() - j.failures.get(tuple(row.get("episode") or []), 0)
                    < 45
                )
            ):
                reason = reason or j.reason or j.diag.get("playback") or "Falha recente"
            if (
                not cached
                and row["seeds"] == 0
                and not row.get("archive")
                and not (j and (j.peers or j.done))
            ):
                reason = "Zero seeders informados e sem dados locais"
            if j and not cached and not (j.peers or j.speed or j.web_rate):
                if (
                    j.archive
                    and j.diag.get("failures", 0) >= 2
                    and j.web_retry > time.monotonic()
                ):
                    reason = reason or "HTTPS sem transferência • " + j.diag.get(
                        "web", "Falha"
                    )
                elif j.attempts and j.retry > time.monotonic() and not j.archive:
                    reason = reason or "Sem peers • aguardando nova tentativa"
            if reason:
                drops.append([row["provider"], row["number"], reason])
                continue
            viable.append(row)
            availability.append(
                dict(
                    hash=row["hash"][:12],
                    provider=row["provider"],
                    status="Cache"
                    if cached
                    else "Transferindo"
                    if j and (j.speed or j.web_rate)
                    else "Metadados • não verificada"
                    if tier(row, j) == 1
                    else "Não verificada",
                    metadata=bool(
                        (j and j.files) or row["hash"] in self.engine.sources.entries
                    ),
                    peers=j.peers if j else None,
                    seeds=row["seeds"],
                )
            )
        self.latest = dict(
            report,
            drops=drops,
            available=availability,
            accepted=len(viable),
            shown=min(24, len(viable)),
        )
        return viable

    def summary(self):
        if not self.latest:
            return None
        r = self.latest
        return dict(
            id=r["id"],
            raw=sum(r["counts"].values()),
            shown=r["shown"],
            dropped=len(r["drops"]),
            errors=len(r["errors"]),
        )

    async def load(self, kind, mid, force=False):
        now = time.monotonic()
        existing = self.cache.get(mid)
        if not force and not existing:
            saved = self.s.sql(
                "SELECT created,rows FROM hyper_cache JOIN search_scope USING(mid) WHERE mid=? AND fingerprint=?",
                (mid, self.scope()),
            ).fetchone()
            if saved:
                remaining = self.s.options["ttl"] - (time.time() - saved[0])
                if remaining >= -30:
                    stored = json.loads(saved[1])
                    rows = [
                        r
                        for r in stored
                        if not r.get("archive")
                        or r["hash"] in self.engine.sources.entries
                        or cached_file(self.engine.jobs.get(r["hash"]), r)
                    ]
                    if rows:
                        if len(rows) < len(stored):
                            remaining = (
                                0  # Refresh missing Archive metadata in background.
                            )
                        existing = (now + remaining, rows)
                        self.cache[mid] = existing
                        self.reports[mid] = dict(
                            id=mid,
                            counts={"Cache persistente": len(rows)},
                            drops=[],
                            errors={},
                            ts=saved[0],
                        )
                        if len(self.cache) > self.capacity:
                            expired, _ = self.cache.popitem(last=False)
                            self.reports.pop(expired, None)
        if not force and existing and existing[0] > now:
            self.cache.move_to_end(mid)
            return
        if mid not in self.pending:
            if len(self.pending) >= (4 if self.engine.scout_limit == 1 else 12):
                if existing:
                    return
                raise HTTPException(
                    503, "Buscas simultâneas em excesso", headers={"Retry-After": "2"}
                )
            self.ready[mid] = asyncio.Event()
            self.pending[mid] = asyncio.create_task(self.fetch(kind, mid))

            def done(task):
                self.pending.pop(mid, None)
                self.ready.pop(mid, None)
                if not task.cancelled() and task.exception():
                    self.s.event("Busca • " + type(task.exception()).__name__)

            self.pending[mid].add_done_callback(done)
        if force:
            await asyncio.shield(self.pending[mid])
        elif not existing or not existing[1] or existing[0] + 30 < now:
            # Wait for usable results only. The shared task incorporates late replies.
            try:
                async with asyncio.timeout(min(5, self.s.options["timeout"])):
                    await self.ready[mid].wait()
            except TimeoutError:
                self.s.event("Busca continua em segundo plano")
            if mid in self.pending and mid in self.cache:
                await asyncio.wait(
                    [self.pending[mid]],
                    timeout=0.05 if len(self.cache[mid][1]) >= 3 else 0.18,
                )

    async def streams(self, kind, mid, user):
        await self.load(kind, mid)
        history = dict(
            self.s.sql(
                "SELECT hash,(1.0+sum(1-failed))/(2+count(*)) FROM history GROUP BY hash"
            )
        )
        jobs = self.engine.jobs
        perf = {
            h: (r, m)
            for h, r, m in self.s.sql(
                "SELECT hash,rate,meta_ms FROM source_perf WHERE stamp>?",
                (int(time.time()) - 7 * 86400,),
            )
        }
        latency = dict(self.s.sql("SELECT hash,ms FROM response_time"))
        codecs = {
            (key, idx): codec
            for key, idx, codec in self.s.sql("SELECT hash,idx,codec FROM media_probe")
        }
        candidates = self.evaluate(mid)
        for row in candidates:
            codec = codecs.get((row["hash"], row.get("idx")))
            if codec in ("h264", "hevc", "av1"):
                row["tags"] = [
                    {"h264": "H.264", "hevc": "HEVC", "av1": "AV1"}[codec]
                ] + [tag for tag in row["tags"] if tag not in ("H.264", "HEVC", "AV1")]
        ranked = sorted(
            candidates,
            key=lambda row: score(
                row,
                user["profile"],
                jobs.get(row["hash"]),
                history,
                latency.get(row["hash"]),
                perf.get(row["hash"]),
            ),
            reverse=True,
        )[:24]
        if ranked:
            self.engine.warm(ranked[0], user["uid"])
        self.latest["shown"] = len(ranked)
        streams = []
        self.s.sql("BEGIN")
        try:
            for row in ranked:
                choices = [row] + [
                    other
                    for other in ranked
                    if other != row
                    and all(other[k] == row[k] for k in ("res", "language"))
                    and set(row["tags"]) <= set(other["tags"])
                ][:2]
                j = jobs.get(row["hash"])
                cached = cached_file(j, row)
                detail = " | ".join(filter(None, [row["language"], *row["tags"]]))
                if "PT-BR" in detail:
                    detail = "🇧🇷 " + detail
                entry = self.engine.sources.entries.get(row["hash"])
                status = (
                    "💾 Cache disponível"
                    if cached
                    else "HTTPS verificado • sob demanda"
                    if tier(row, j) == 3
                    else "Transferindo • sob demanda"
                    if j and (j.speed or j.web_rate)
                    else (
                        "Internet Archive • Sob demanda • não verificada"
                        if entry and entry.item
                        else "🧲 Sob demanda • não verificada"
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
