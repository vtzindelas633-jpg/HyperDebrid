import asyncio
import hmac
import json
import os
import re
import secrets
import shutil
import time
from collections import Counter
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware

from .cloud import HyperCloud
from .engine import Engine, infohash
from .recovery import private
from .search import Search
from .state import State, digest
from .stream import HyperStream

STATIC = Path(__file__).parent / "static"


class Magnet(BaseModel):
    magnet: str = Field(max_length=16384)


class Link(BaseModel):
    link: str = Field(max_length=100)


class Account(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    profile: Literal["universal", "h264"] = "universal"


class Providers(BaseModel):
    selected: dict[str, list[str]] = Field(max_length=2)
    archive: str = Field(default="", max_length=4096)


class Options(BaseModel):
    quota: int = Field(ge=1, le=100000)
    days: int = Field(ge=1, le=365)
    timeout: int = Field(ge=3, le=90)
    ttl: int = Field(ge=5, le=3600)
    enabled: list[int] = Field(max_length=32)


def error(code, message, headers=None):
    return JSONResponse(
        dict(error=dict(code=HTTPStatus(code).name, type="api_error", message=message)),
        code,
        headers=headers,
    )


class Guard:
    def __init__(self, app):
        self.app = app
        self.compressed = GZipMiddleware(app, minimum_size=800)
        self.bucket = Counter()
        self.window = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        if self.window != int(time.monotonic() / 60):
            self.bucket.clear()
            self.window = int(time.monotonic() / 60)
        peer = scope["client"][0] if scope.get("client") else "-"
        if (
            os.getenv("HYPERCLOUD_MODE")
            and path.startswith("/admin/")
            and peer != "127.0.0.1"
            and not private(peer)
        ):
            return await error(403, "Somente rede doméstica")(scope, receive, send)
        self.bucket[peer] += 1
        if self.bucket[peer] > 600:
            return await error(429, "Limite de solicitações excedido")(
                scope, receive, send
            )
        if scope["method"] in ("POST", "PUT"):
            size = dict(scope["headers"]).get(b"content-length", b"")
            if not size.isdigit() or len(size) > 6 or int(size) > 65536:
                return await error(413, "Corpo inválido")(scope, receive, send)

        async def secure(message):
            if message["type"] == "http.response.start":
                message["headers"].extend(
                    [
                        (b"referrer-policy", b"no-referrer"),
                        (b"x-content-type-options", b"nosniff"),
                        (
                            b"content-security-policy",
                            b"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
                        ),
                    ]
                )
                if not path.startswith("/play/"):
                    message["headers"].append((b"cache-control", b"private, no-store"))
            await send(message)

        handler = self.app if path.startswith("/play/") else self.compressed
        await handler(scope, receive, secure)


def create(session_factory=None):
    @asynccontextmanager
    async def lifespan(app):
        nonlocal s, e, search, stream, cloud
        s = State()
        e = Engine(s, session_factory() if session_factory else None)
        app.state.engine = e
        search = Search(s, e)
        stream = HyperStream(s, e)
        cloud = HyperCloud(s, e, search)
        runner = asyncio.create_task(e.run())
        s.event("HyperDebrid iniciado")
        try:
            yield
        finally:
            runner.cancel()
            for pending in search.pending.values():
                pending.cancel()
            await asyncio.gather(
                runner, *search.pending.values(), return_exceptions=True
            )
            await search.client.aclose()
            await e.close()
            e.session.pause()
            e.jobs.clear()
            e.session = None
            s.db.close()

    s = e = search = stream = cloud = None
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Guard)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "HEAD"],
        allow_headers=["Range"],
        expose_headers=["Content-Range", "Accept-Ranges", "Content-Length"],
    )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        return error(exc.status_code, exc.detail, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error(422, "Parâmetros inválidos")

    def token(request):
        header = request.headers.get(
            "x-stremthru-store-authorization"
        ) or request.headers.get("authorization", "")
        return header[7:] if header.startswith("Bearer ") else ""

    def online():
        if not cloud.enabled:
            raise HTTPException(503, "HyperDebrid desligado no HyperCloud")

    async def user(request: Request):
        online()
        if (
            request.headers.get("x-stremthru-store-name", "hyperdebrid").lower()
            != "hyperdebrid"
        ):
            raise HTTPException(400, "Provedor inválido")
        return s.user(token(request))["uid"]

    async def admin(request: Request):
        if not hmac.compare_digest(s.admin, digest(token(request))):
            raise HTTPException(401, "Credencial administrativa inválida")

    @app.get("/v0/health")
    @app.get("/health")
    async def health():
        s.sql("SELECT 1")
        return {"data": {"status": "ok"}}

    @app.get("/v0/store/user")
    async def account(uid=Depends(user)):
        return dict(
            data=dict(
                id=uid,
                email=uid + "@hyperdebrid.invalid",
                subscription_status="premium",
            )
        )

    @app.post("/v0/store/magnets")
    async def add(body: Magnet, uid=Depends(user)):
        key = infohash(body.magnet)
        hints = parse_qs(urlsplit(body.magnet).query).get("tr", [])
        return dict(data=e.add(key, uid, hints).public())

    @app.get("/v0/store/magnets/check")
    async def check(magnet: list[str] = Query(), uid=Depends(user)):
        keys = [infohash(v) for part in magnet for v in part.split(",")]
        if len(keys) > 500:
            raise HTTPException(400, "Lote excede 500 itens")
        items = []
        for key in keys:
            j = e.jobs.get(key)
            if j and j.state == "cached":
                items.append(j.public())
            else:
                items.append(
                    dict(
                        hash=key,
                        magnet="magnet:?xt=urn:btih:" + key,
                        status="unknown",
                        files=[],
                    )
                )
        return dict(data=dict(items=items))

    @app.get("/v0/store/magnets")
    async def listing(
        limit: int = Query(500, ge=1, le=500),
        offset: int = Query(0, ge=0),
        uid=Depends(user),
    ):
        keys = [
            r[0]
            for r in s.sql(
                "SELECT hash FROM owners WHERE uid=? ORDER BY rowid DESC", (uid,)
            )
        ]
        return dict(
            data=dict(
                items=[e.jobs[k].public() for k in keys[offset : offset + limit]],
                total_items=len(keys),
                limit=limit,
                offset=offset,
            )
        )

    def owned(key, uid):
        if (
            key not in e.jobs
            or not s.sql(
                "SELECT 1 FROM owners WHERE uid=? AND hash=?", (uid, key)
            ).fetchone()
        ):
            raise HTTPException(404, "Magnet inexistente")
        return e.jobs[key]

    @app.get("/v0/store/magnets/{key}")
    async def get_job(key: str, uid=Depends(user)):
        return dict(data=owned(key, uid).public())

    @app.delete("/v0/store/magnets/{key}")
    async def cancel(key: str, uid=Depends(user)):
        e.remove(key, uid)
        return dict(data=None)

    @app.post("/v0/store/link/generate")
    async def generate(body: Link, uid=Depends(user)):
        m = re.fullmatch(r"hyper://([0-9a-f]{40})/(\d{1,6})", body.link)
        if not m:
            raise HTTPException(400, "Link inválido")
        j = owned(m[1], uid)
        if not any(f["link"] == body.link for f in j.files):
            raise HTTPException(404, "Arquivo inexistente")
        return dict(data=dict(link=s.ticket(uid, [dict(hash=j.key, idx=int(m[2]))])))

    @app.api_route("/play/{tid}/{sig}", methods=["GET", "HEAD"])
    async def play(tid: str, sig: str, request: Request):
        online()
        return await stream.play(request, tid, sig)

    @app.get("/manifest.json")
    @app.get("/addon/{key}/manifest.json")
    async def manifest(key: str = ""):
        if key:
            s.user(key)
        return dict(
            id="org.hyperdebrid.personal",
            name="HyperDebrid",
            version="2.2.1",
            description="Filmes e séries de fontes autorizadas • 1080p",
            resources=["stream"],
            types=["movie", "series"],
            idPrefixes=["tt"],
            catalogs=[],
            behaviorHints=dict(configurable=True, configurationRequired=not key),
        )

    @app.get("/addon/{key}/stream/{kind}/{mid}.json")
    async def results(key: str, kind: str, mid: str):
        online()
        u = s.user(key)
        if not (
            (kind == "movie" and re.fullmatch(r"tt[0-9]{7,10}", mid))
            or (
                kind == "series"
                and re.fullmatch(r"tt[0-9]{7,10}:[0-9]{1,3}:[0-9]{1,4}", mid)
            )
        ):
            return dict(streams=[])
        return await search.streams(kind, mid, u)

    @app.post("/admin/power/{mode}", dependencies=[Depends(admin)])
    async def power(mode: Literal["on", "off"]):
        if mode == "off" and any(j.readers for j in e.jobs.values()):
            raise HTTPException(409, "Encerre as reproduções antes de desligar")
        cloud.power(mode == "on")
        return {"enabled": cloud.enabled}

    @app.delete("/admin/cache", dependencies=[Depends(admin)])
    async def purge():
        keys = [j.key for j in e.jobs.values() if j.state == "cached" and not j.readers]
        for k in keys:
            e.remove(k)
        search.cache.clear()
        s.sql("DELETE FROM search_scope")
        s.event(f"Cache limpo • {len(keys)} torrents removidos")
        return {"removed": len(keys)}

    @app.get("/admin/status", dependencies=[Depends(admin)])
    async def status():
        jobs = [j.public() for j in e.jobs.values()]
        return dict(
            network=dict(
                dht=e.session.is_dht_running(),
                nodes=e.dht_nodes,
                interface=e.binding,
                reconnects=e.rebinds,
                listening=e.session.is_listening(),
                port=e.session.listen_port(),
            ),
            silo=dict(
                enabled=e.silo.enabled,
                active=bool(e.silo.key),
                failures=e.silo.failures,
            ),
            cpu=e.cpu,
            cloud=await cloud.status(),
            ram=e.ram,
            free=shutil.disk_usage(s.root).free,
            jobs=jobs,
            streams=list(stream.active.values()),
            start_ms=stream.start_ms,
            history=[
                dict(r)
                for r in s.sql("SELECT * FROM history ORDER BY rowid DESC LIMIT 40")
            ],
            users=[dict(r) for r in s.sql("SELECT uid,name,profile FROM users")],
            events=s.events,
            last_search=search.summary(),
            providers=[search.status.get(i, {}) for i in range(len(s.providers))],
            options=s.options,
            base=s.url,
        )

    @app.post("/admin/keys", dependencies=[Depends(admin)])
    async def new(body: Account):
        key = secrets.token_urlsafe(32)
        uid = secrets.token_hex(8)
        s.sql(
            "INSERT INTO users VALUES(?,?,?,?)",
            (uid, body.name, digest(key), body.profile),
        )
        s.event("Chave individual criada")
        return dict(key=key, manifest=f"{s.url}/addon/{key}/manifest.json")

    @app.delete("/admin/keys/{uid}", dependencies=[Depends(admin)])
    async def revoke(uid: str):
        s.sql("DELETE FROM users WHERE uid=?", (uid,))
        s.sql("DELETE FROM owners WHERE uid=?", (uid,))
        s.sql("DELETE FROM tickets WHERE uid=?", (uid,))
        s.event("Chave revogada")
        return dict(ok=True)

    @app.delete("/admin/jobs/{key}", dependencies=[Depends(admin)])
    async def delete(key: str):
        e.remove(key)
        return dict(ok=True)

    @app.get("/admin/providers", dependencies=[Depends(admin)])
    async def providers():
        cat = search.catalog
        await asyncio.gather(*(cat.discover(name) for name in cat.links))
        return dict(
            inventory=cat.inventory,
            selected=cat.selected,
            archive=e.sources.custom,
            local=len(e.sources.unmapped) + sum(map(len, e.sources.local.values())),
        )

    @app.put("/admin/providers", dependencies=[Depends(admin)])
    async def configure(body: Providers):
        cat = search.catalog
        for name, ids in body.selected.items():
            allowed = set(cat.inventory.get(name, {}).get("ids", {})) | set(
                cat.selected.get(name, [])
            )
            if (
                name not in cat.links
                or len(ids) > 16
                or not set(ids) <= allowed
                or any(x.lower() in ("all", "*", "") for x in ids)
            ):
                raise HTTPException(400, "Seleção inválida • confira os indexadores")
        if len(body.archive.split()) > 16 or any(
            not re.fullmatch(
                r"tt[0-9]{7,10}(?::[0-9]{1,4}){0,2}=[a-zA-Z0-9][a-zA-Z0-9_.-]{0,160}",
                pair,
            )
            for pair in body.archive.split()
        ):
            raise HTTPException(400, "Use IMDb=identificador do Archive")
        if search.pending:
            raise HTTPException(409, "Aguarde a busca em andamento")
        s.sql(
            "INSERT OR REPLACE INTO provider_settings VALUES(2,?)",
            (json.dumps(body.selected),),
        )
        s.sql("INSERT OR REPLACE INTO provider_settings VALUES(3,?)", (body.archive,))
        cat.selected = body.selected
        cat.cooldown.clear()
        e.sources.configure(body.archive)
        search.cache.clear()
        s.sql("DELETE FROM search_scope")
        return dict(ok=True)

    @app.get("/admin/search", dependencies=[Depends(admin)])
    async def diagnostics():
        return search.latest or {}

    @app.post("/admin/search/{mid}", dependencies=[Depends(admin)])
    async def diagnose(mid: str):
        online()
        if not re.fullmatch(r"tt[0-9]{7,10}(?::[0-9]{1,3}:[0-9]{1,4})?", mid):
            raise HTTPException(400, "Use tt1234567 ou tt1234567:1:2")
        await search.load("series" if ":" in mid else "movie", mid, True)
        search.evaluate(mid)
        return search.latest

    @app.put("/admin/settings", dependencies=[Depends(admin)])
    async def settings(body: Options):
        if any(i < 0 or i >= len(s.providers) for i in body.enabled):
            raise HTTPException(400, "Comet desconhecido")
        if search.pending and sorted(set(body.enabled)) != s.options["enabled"]:
            raise HTTPException(409, "Aguarde a busca em andamento")
        body.enabled = sorted(set(body.enabled))
        s.options = body.model_dump()
        s.sql("INSERT OR REPLACE INTO settings VALUES(1,?)", (json.dumps(s.options),))
        search.cache.clear()
        s.sql("DELETE FROM search_scope")
        s.event("Configuração atualizada")
        return dict(ok=True)

    @app.get("/")
    @app.get("/configure")
    @app.get("/addon/{key}/configure")
    async def panel():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC))
    return app


app = create()
