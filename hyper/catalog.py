"""HyperSearch. Only operator-configured endpoints, never URLs from releases."""

import asyncio
import json
import os
import re
import time
import unicodedata

import httpx

from .state import endpoint


def normalized(text):
    return " ".join(
        re.findall(
            r"[a-z0-9]+",
            unicodedata.normalize("NFKD", text.casefold())
            .encode("ascii", "ignore")
            .decode(),
        )
    )


def identity(item, mid, titles, year):
    raw = str(item.get("imdbId") or item.get("Imdb") or item.get("imdb") or "").strip()
    if raw and raw != "0":
        return raw.removeprefix("tt").lstrip("0") == mid.split(":")[0][2:].lstrip("0")
    name = normalized(str(item.get("Title") or item.get("title") or "")[:512])
    for title in titles:
        alias = normalized(title)
        if not alias or not (name + " ").startswith(alias + " "):
            continue
        rest = name[len(alias) :].strip()
        if rest and not re.match(
            r"^(?:19\d{2}|20\d{2}|s\d+|\d+x\d+|temporada|season|t\d+|1080p|1920x|full hd|web|bluray|dual|pt br|complete|completa|extended|h264|hevc|x264|x265|remux|dublado|legendado)",
            rest,
        ):
            continue
        found = re.match(r"(?:19|20)\d\d\b", rest)
        if year and found and found[0] != year:
            continue
        if len(alias) < 4 and not found and ":" not in mid:
            continue
        return True
    return False


def aliases(data):
    values = []
    for field in (
        "name",
        "originalTitle",
        "original_name",
        "original_title",
        "title",
        "aliases",
        "alternativeTitles",
        "translations",
        "aka",
    ):
        raw = data.get(field, [])
        if isinstance(raw, dict):
            raw = list(raw.values())
        for x in (raw if isinstance(raw, list) else [raw])[:40]:
            if isinstance(x, dict):
                x = x.get("name") or x.get("title")
            if (
                isinstance(x, str)
                and 0 < len(x.strip()) <= 150
                and x.strip() not in values
            ):
                values.append(x.strip())
    return values[:8]


def failure(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "Tempo esgotado"
    if isinstance(exc, httpx.HTTPError):
        return "Falha de conexão • " + type(exc).__name__
    return "Resposta inválida"


ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    TimeoutError,
    httpx.HTTPError,
    OSError,
)


class Catalog:
    def __init__(self, state, client):
        self.s = state
        self.client = client
        self.gate = asyncio.Semaphore(3)
        self.links = {}
        self.defaults = {}
        self.inventory = {}
        self.cooldown = {}
        self.urls = [
            endpoint(x.strip())
            for x in os.getenv("TITLE_URLS", "https://v3-cinemeta.strem.io").split(",")
            if x.strip()
        ][:3]
        for name in ("JACKETT", "PROWLARR"):
            base = os.getenv(name + "_URL")
            key = os.getenv(name + "_API_KEY")
            if base and key:
                self.links[name] = (endpoint(base), key)
                try:
                    ids = json.loads(os.getenv(name + "_INDEXERS", "[]"))
                except ValueError:
                    ids = []
                if isinstance(ids, list) and os.getenv(
                    "SCRAPE_" + name, "false"
                ).lower() in ("true", "live", "both"):
                    self.defaults[name] = [
                        str(x)
                        for x in ids
                        if str(x).strip().lower() not in ("all", "*", "")
                    ][:16]
        state.sql(
            "CREATE TABLE IF NOT EXISTS hyper_titles(id TEXT PRIMARY KEY,stamp INTEGER,body TEXT)"
        )
        row = state.sql("SELECT value FROM provider_settings WHERE id=2").fetchone()
        self.selected = json.loads(row[0]) if row else self.defaults

    async def read(self, url, params=None, headers=None, xml=False):
        async with (
            self.gate,
            asyncio.timeout(5),
            self.client.stream(
                "GET", url, params=params, headers=headers, follow_redirects=False
            ) as r,
        ):
            r.raise_for_status()
            data = bytearray()
            async for part in r.aiter_bytes(65536):
                if len(data) + len(part) > 3 * 1024**2:
                    raise ValueError
                data.extend(part)
            if xml:
                return data.decode()
            return json.loads(data)

    async def discover(self, name):
        url, key = self.links[name]
        try:
            if name == "JACKETT":
                xml = await self.read(
                    url + "/api/v2.0/indexers/!status:failing/results/torznab/api",
                    {"apikey": key, "t": "indexers", "configured": "true"},
                    xml=True,
                )
                if "<indexers" not in xml:
                    raise ValueError
                ids = {
                    x: x
                    for x in re.findall(
                        r"""<indexer\b[^>]*?\bid=["']([\w.-]+)["']""", xml
                    )
                    if x != "all"
                }
            else:
                rows = await self.read(
                    url + "/api/v1/indexer", headers={"X-Api-Key": key}
                )
                ids = {
                    str(x["id"]): str(x["name"])[:100]
                    for x in rows
                    if x.get("enable") and x.get("protocol") == "torrent"
                }
            self.inventory[name] = dict(ids=ids, ok=True)
        except ERRORS as exc:
            self.inventory[name] = dict(ids={}, ok=False, error=failure(exc))

    async def titles(self, kind, mid, errors):
        base = mid.split(":")[0]
        saved = self.s.sql(
            "SELECT stamp,body FROM hyper_titles WHERE id=?", (base,)
        ).fetchone()
        if saved and time.time() - saved[0] < 86400:
            return json.loads(saved[1])

        async def get(i, url):
            try:
                meta = (await self.read(f"{url}/meta/{kind}/{base}.json"))["meta"]
                if (meta.get("imdb_id") or meta.get("id")) != base:
                    raise ValueError
                return aliases(meta), str(
                    meta.get("year") or meta.get("releaseInfo") or ""
                )[:4]
            except ERRORS as exc:
                errors[f"Títulos {i + 1}"] = failure(exc)
                return [], ""

        async def translated():
            if (
                os.getenv("WIKIDATA_TITLES", "true").lower() != "true"
                or "https://v3-cinemeta.strem.io" not in self.urls
            ):
                return [], ""
            # base has already passed the add-on/admin IMDb numeric validation.
            query = (
                'SELECT DISTINCT ?name WHERE { ?film wdt:P345 "'
                + base
                + '" . { ?film wdt:P1476 ?name } UNION { VALUES ?property { rdfs:label skos:altLabel } ?film ?property ?name . FILTER(LANG(?name) IN ("pt-br","pt","en")) } } LIMIT 12'
            )
            try:
                async with asyncio.timeout(4):
                    data = await self.read(
                        "https://query.wikidata.org/sparql",
                        {"query": query, "format": "json"},
                        {
                            "User-Agent": "HyperDebrid/2.2.1 (https://github.com/vtzindelas633-jpg/HyperDebrid)"
                        },
                    )
                    bindings = data["results"]["bindings"]
                    names = [b["name"] for b in bindings]
                    names.sort(
                        key=lambda n: (
                            n.get("xml:lang", "").lower() not in ("pt-br", "pt")
                        )
                    )
                    return aliases({"aliases": [n["value"] for n in names]}), ""
            except ERRORS as exc:
                errors["Títulos alternativos"] = failure(exc)
                return [], ""

        results = await asyncio.gather(
            *(get(i, url) for i, url in enumerate(self.urls)), translated()
        )
        names = list(dict.fromkeys(n for group, _ in results for n in group))[:8]
        year = next((y for _, y in results if y.isdigit()), "")
        if names and "Títulos alternativos" not in errors:
            self.s.sql(
                "INSERT OR REPLACE INTO hyper_titles VALUES(?,?,?)",
                (base, int(time.time()), json.dumps([names, year])),
            )
            self.s.sql(
                "DELETE FROM hyper_titles WHERE id IN (SELECT id FROM hyper_titles ORDER BY stamp DESC LIMIT -1 OFFSET 500)"
            )
        elif saved:
            return json.loads(saved[1])
        return names, year

    async def direct(self, name, query, ids):
        url, key = self.links[name]
        if name == "JACKETT":
            obj = await self.read(
                url + "/api/v2.0/indexers/all/results",
                {"apikey": key, "Query": query, "Tracker[]": ids},
            )
            rows = obj["Results"]
        else:
            rows = await self.read(
                url + "/api/v1/search",
                {"query": query, "indexerIds": ids, "type": "search"},
                {"X-Api-Key": key},
            )
        if not isinstance(rows, list):
            raise ValueError
        return rows

    async def supplement(self, kind, mid, sources, errors, publish=None):
        providers = {k: v for k, v in self.selected.items() if v and k in self.links}
        if not providers and not sources.unmapped:
            return {}
        groups = {}

        async def lookup(name, query, index):
            label = f"{name} • consulta {index}"
            try:
                count, until = self.cooldown.get(name, (0, 0))
                if time.monotonic() < until:
                    errors[label] = "Em pausa após falhas"
                    return
                groups[label] = await self.direct(name, query, providers[name])
                self.cooldown.pop(name, None)
                if publish:
                    matched = [
                        dict(x, _match=True)
                        for x in groups[label][:500]
                        if isinstance(x, dict) and identity(x, mid, names, year)
                    ]
                    if matched:
                        publish({label: matched})
            except ERRORS as exc:
                count = self.cooldown.get(name, (0, 0))[0] + 1
                self.cooldown[name] = (
                    count,
                    time.monotonic()
                    + (min(120, 5 * 2 ** min(count, 4)) if count >= 3 else 0),
                )
                errors[label] = failure(exc)

        names, year = [], ""
        try:
            async with asyncio.timeout(min(9, self.s.options["timeout"])):
                async with asyncio.TaskGroup() as workers:
                    for name in providers:
                        workers.create_task(lookup(name, mid.split(":")[0], 1))
                    names, year = await self.titles(kind, mid, errors)
                    queries = names[:4]
                    if names and kind == "series":
                        _, season, episode = mid.split(":")
                        queries = [
                            f"{names[0]} S{int(season):02}E{int(episode):02}",
                            *queries,
                        ]
                    for name in providers:
                        for i, title in enumerate(queries, 2):
                            workers.create_task(lookup(name, title, i))
        except TimeoutError:
            errors["Busca complementar"] = "Tempo esgotado"
        for label, items in groups.items():
            groups[label] = [
                dict(x, _match=identity(x, mid, names, year))
                if isinstance(x, dict)
                else {}
                for x in items[:500]
            ]
            if len(items) > 500:
                errors[label] = f"Limite de 500 • {len(items) - 500} excedentes"
        if sources.unmapped:
            groups["Biblioteca por título"] = [
                dict(
                    infoHash=k,
                    fileIdx=i,
                    behaviorHints=dict(filename=name, videoSize=size),
                )
                for k in sources.unmapped
                for i, name, size in sources.entries[k].videos
                if identity({"title": name}, mid, names, year)
            ]
        return groups
