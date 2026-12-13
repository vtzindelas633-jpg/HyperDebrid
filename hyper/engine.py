"""Single event-loop owner for libtorrent and its persistent job queue."""

import asyncio
import ipaddress
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
import libtorrent as lt
from fastapi import HTTPException

from .cloud import capacity, connection_budget, lan_address, resources, temperature
from .matching import select
from .silo import Silo
from .sources import MIB, Sources, tracker_hints
from .state import GiB

HASH = re.compile("[a-fA-F0-9]{40}")


def infohash(value):
    if HASH.fullmatch(value):
        return value.lower()
    if value.startswith("magnet:?") and len(value) <= 16384:
        try:
            hashes = lt.parse_magnet_uri(value).info_hashes
            if hashes.has_v1():
                return str(hashes.v1)
        except (RuntimeError, ValueError):
            pass
    raise HTTPException(400, "Informe um magnet BTIH válido")


DENIED = (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.0.2.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "198.51.100.0/24",
    "203.0.113.0/24",
    "224.0.0.0/3",
    "::/0",
)


def interface():
    return f"{lan_address() or '127.0.0.1'}:6882"


def public_session():
    session = lt.session(
        dict(
            listen_interfaces=interface(),
            enable_lsd=False,
            enable_upnp=False,
            enable_natpmp=False,
            ssrf_mitigation=True,
            apply_filter_to_dht=True,
            apply_ip_filter_to_trackers=True,
            no_connect_privileged_ports=True,
            connections_limit=int(os.getenv("CONNECTIONS", "160")),
            upload_rate_limit=int(os.getenv("UPLOAD_KB", "1024")) * 1024,
            enable_dht=True,
            dht_bootstrap_nodes="dht.libtorrent.org:25401,router.bittorrent.com:6881,router.utorrent.com:6881",
            announce_to_all_trackers=True,
            announce_to_all_tiers=True,
            alert_mask=int(
                lt.alert.category_t.error_notification
                | lt.alert.category_t.tracker_notification
                | lt.alert.category_t.dht_notification
                | lt.alert.category_t.status_notification
            ),
        )
    )
    deny = lt.ip_filter()
    for block in DENIED:
        net = ipaddress.ip_network(block)
        deny.add_rule(str(net.network_address), str(net.broadcast_address), 1)
    session.set_ip_filter(deny)
    return session


@dataclass
class Job:
    key: str
    handle: lt.torrent_handle
    added: int
    last: int
    files: list = field(default_factory=list)
    state: str = "queued"
    size: int = 0
    total: int = 0
    choices: list = field(default_factory=list)
    targets: set = field(default_factory=set)
    complete: set = field(default_factory=set)
    failures: dict = field(default_factory=dict)
    piece: int = 0
    readers: int = 0
    playing: int = 0
    scouting: bool = False
    warm_until: float = 0
    transient: bool = False
    attempts: int = 0
    retry: float = 0
    changed: float = field(default_factory=time.monotonic)
    done: int = 0
    speed: int = 0
    upload: int = 0
    peers: int = 0
    reason: str = ""
    probes: dict = field(default_factory=dict)
    invalid: dict = field(default_factory=dict)

    persisted: int = 0
    web_bytes: int = 0
    web_rate: int = 0
    web_last: float = 0
    web_retry: float = 0
    web_task: asyncio.Task | None = None
    flushed: asyncio.Event = field(default_factory=asyncio.Event)
    probes_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    web_cursor: int = 0
    web_span: tuple = (0, -1)
    last_seek: float = 0
    requested: int | None = None
    archive: str = ""
    silo: bool = False
    idle_since: float = 0
    announced: float = 0
    diag: dict = field(
        default_factory=lambda: dict(
            tracker_peers=0, dht_peers=0, tracker_errors=0, announces=0
        )
    )

    def public(self):
        return dict(
            id=self.key,
            hash=self.key,
            name=self.files[0]["path"].split("/")[0] if self.files else self.key,
            added_at=datetime.fromtimestamp(self.added, UTC).isoformat(),
            magnet="magnet:?xt=urn:btih:" + self.key,
            files=self.files,
            private=False,
            status="queued" if self.state == "standby" else self.state,
            standby=self.state == "standby",
            verified_files=sorted(self.complete),
            bytes=self.done,
            size=self.size,
            speed=self.speed + self.web_rate,
            diagnostics=dict(
                self.diag,
                archive=self.archive,
                web_bytes=self.web_bytes,
                web_rate=self.web_rate,
            ),
            upload=self.upload,
            peers=self.peers,
            reason=self.reason,
        )

    def fail(self, message):
        if self.web_task:
            self.web_task.cancel()
        self.handle.pause()
        self.state = "failed"
        self.reason = message


class Engine:
    def __init__(self, state, session=None):
        self.s = state
        self.managed = session is None
        self.session = session or public_session()
        self.binding = self.session.get_settings()["listen_interfaces"]
        self.rebinds = 0
        self.next_rebind = time.monotonic() + 90
        self.scout_limit = 2
        self.next_warm = 0
        self.s.sql("CREATE TABLE IF NOT EXISTS speculative(hash TEXT PRIMARY KEY)")
        self.s.sql(
            "CREATE TABLE IF NOT EXISTS media_probe(hash TEXT,idx INTEGER,codec TEXT,height INTEGER,PRIMARY KEY(hash,idx))"
        )
        self.s.sql(
            "CREATE TABLE IF NOT EXISTS response_time(hash TEXT PRIMARY KEY, ms REAL)"
        )
        self.session.apply_settings(
            {"min_reconnect_time": 5, "close_redundant_connections": False}
        )
        mask = self.session.get_settings()["alert_mask"]
        self.session.apply_settings(
            {"alert_mask": mask | int(lt.alert.category_t.storage_notification)}
        )
        self.jobs = {}
        self.sources = Sources(state)
        self.silo = Silo(state, DENIED)
        self.dht_nodes = None
        self.dht_sample = 0
        self.wake = asyncio.Event()
        self.temp = None
        self.max_connections = int(os.getenv("CONNECTIONS", "160"))
        self.connections = self.max_connections
        self.tasks = set()
        self.reads = {}
        self.readers = {}
        state.sql(
            "CREATE TABLE IF NOT EXISTS archive_sources(hash TEXT PRIMARY KEY,item TEXT)"
        )
        state.sql(
            "CREATE TABLE IF NOT EXISTS selections(hash TEXT PRIMARY KEY,choices TEXT)"
        )
        self.limit = int(os.getenv("MAX_DOWNLOADS", "3"))
        self.enabled = True
        self.slots = self.limit
        self.sampled = 0
        self.cpu = self.ram = None
        self.reserve = int(os.getenv("RESERVE_MB", "1024")) * 1024**2
        self.storage = state.root / "files"
        self.storage.mkdir(exist_ok=True)
        for row in state.sql("SELECT * FROM jobs ORDER BY added").fetchall():
            if not HASH.fullmatch(str(row["hash"])):
                self.s.event("Registro ignorado • BTIH inválido")
                continue
            self.restore(row)
            if self.s.sql(
                "SELECT 1 FROM speculative WHERE hash=?", (row["hash"],)
            ).fetchone():
                job = self.jobs[row["hash"]]
                job.transient = True
                self.abandon(job)

    def restore(self, row):
        key = row["hash"]
        if not HASH.fullmatch(key):
            raise ValueError("Hash inválido no banco")
        # Rebuild from the BTIH alone. Never trust tr, ws, xs, x.pe or paths in a URL.
        p = lt.parse_magnet_uri("magnet:?xt=urn:btih:" + key)
        entry = self.sources.entries.get(key)
        if row["info"]:
            try:
                ti = lt.torrent_info(b"d4:info" + row["info"] + b"e")
                if str(ti.info_hashes().v1) != key:
                    raise ValueError
                p.ti = ti
            except (RuntimeError, ValueError, TypeError):
                self.s.sql("UPDATE jobs SET info=NULL WHERE hash=?", (key,))
                self.s.event("Metadados inválidos • nova obtenção • " + key[:10])
        if not p.ti and entry:
            p.ti = lt.torrent_info(b"d4:info" + entry.info + b"e")
        p.save_path = str(self.storage / key)
        p.trackers = list(
            dict.fromkeys(
                os.getenv("TRACKERS", "").split() + (entry.trackers if entry else [])
            )
        )
        p.flags &= ~lt.torrent_flags.auto_managed
        p.flags |= (
            lt.torrent_flags.paused
            | lt.torrent_flags.upload_mode
            | lt.torrent_flags.sequential_download
            | lt.torrent_flags.override_web_seeds
            | lt.torrent_flags.override_trackers
        )
        handle = self.session.add_torrent(p)
        self.jobs[key] = Job(key, handle, row["added"], row["last"])

        selection = self.s.sql(
            "SELECT choices FROM selections WHERE hash=?", (key,)
        ).fetchone()
        if selection:
            try:
                choices = json.loads(selection[0])
                if isinstance(choices, list):
                    self.jobs[key].choices = [
                        c
                        for c in choices
                        if isinstance(c, dict)
                        and (c.get("idx") is None or type(c["idx"]) is int)
                        and (
                            not c.get("episode")
                            or (
                                isinstance(c["episode"], list)
                                and len(c["episode"]) == 2
                                and all(type(x) is int for x in c["episode"])
                            )
                        )
                    ]
            except (ValueError, TypeError):
                self.s.event("Seleção inválida ignorada")
        saved = self.s.sql(
            "SELECT item FROM archive_sources WHERE hash=?", (key,)
        ).fetchone()
        if saved and saved[0] in sum(self.sources.archives.values(), []):
            self.jobs[key].archive = saved[0]

    def warm(self, row, uid):
        # At most one metadata-only announcement, never admit payload here.
        now = time.monotonic()
        if (
            not self.enabled
            or now < self.next_warm
            or self.scout_limit < 2
            or row.get("metadata")
            or row["hash"] in self.jobs
            or len(self.jobs) >= int(os.getenv("MAX_JOBS", "128"))
            or any(
                j.readers or j.warm_until or j.state in ("processing", "downloading")
                for j in self.jobs.values()
            )
        ):
            return
        self.next_warm = now + 20
        try:
            j = self.add(row["hash"], uid, row.get("trackers"), row)
            j.warm_until = now + 6
            j.scouting = True
            j.state = "processing"
            j.handle.resume()
        except (HTTPException, RuntimeError):
            self.s.event("Pré-busca de metadados indisponível")

    def commit_download(self, j):
        if j.transient:
            self.s.sql("DELETE FROM speculative WHERE hash=?", (j.key,))
            j.transient = False

    def add(self, key, uid, trackers=None, choice=None):
        now = int(time.time())
        self.wake.set()
        if key not in self.jobs:
            limit = int(os.getenv("MAX_JOBS", "128"))
            if len(self.jobs) >= limit:
                # Reclaim only abandoned empty records, never evict active media.
                for old in sorted(self.jobs.values(), key=lambda x: x.last):
                    if (
                        old.readers
                        or old.done
                        or old.peers
                        or old.web_task
                        or old.web_bytes
                    ):
                        continue
                    if (
                        old.state != "failed"
                        and not old.transient
                        and not old.attempts
                        and old.last > now - 90
                    ):
                        continue
                    if old.handle.status(0).total_done or old.state in (
                        "cached",
                        "partial",
                    ):
                        continue
                    self.remove(old.key, keep_files=True)
                    if len(self.jobs) < limit:
                        break
                if len(self.jobs) >= limit and (
                    not choice or len(self.jobs) >= limit + 1
                ):
                    raise HTTPException(503, "Fila cheia", headers={"Retry-After": "3"})
            row = dict(hash=key, added=now, last=now, info=None)
            self.restore(row)
            self.jobs[key].transient = bool(choice)
            if choice:
                self.s.sql("INSERT OR IGNORE INTO speculative VALUES(?)", (key,))
            self.s.sql("INSERT INTO jobs VALUES(:hash,:added,:last,:info)", row)
        job = self.jobs[key]
        job.warm_until = 0
        if job.state == "standby":
            job.state = "queued"
        if not choice:
            self.commit_download(job)
        if (
            choice
            and (choice.get("episode") or choice.get("idx") is not None)
            and not job.files
        ):
            wanted = dict(episode=choice.get("episode"), idx=choice.get("idx"))
            if wanted not in job.choices:
                job.choices.append(wanted)
        self.s.sql("INSERT OR IGNORE INTO owners VALUES(?,?)", (key, uid))
        if now - job.persisted >= 30:
            self.s.sql("UPDATE jobs SET last=? WHERE hash=?", (now, key))
            job.persisted = now
        entry = self.sources.entries.get(key)
        if entry:
            if entry.item and job.archive != entry.item:
                job.archive = entry.item
                self.s.sql(
                    "INSERT OR REPLACE INTO archive_sources VALUES(?,?)",
                    (key, entry.item),
                )
            if not job.handle.status(0).has_metadata:
                job.handle.set_metadata(entry.info)
        for url in tracker_hints((trackers or []) + (entry.trackers if entry else [])):
            job.handle.add_tracker({"url": url})
        job.last = now
        if choice:
            job.web_retry = 0
            if not job.peers and time.monotonic() - job.announced > 15:
                job.announced = 0
        job.retry = 0
        if job.state == "failed" and not job.reason.startswith("Metadados"):
            job.handle.clear_error()
            job.state = "queued"
            job.reason = ""
        return job

    def remove(self, key, uid=None, keep_files=False):
        job = self.jobs.get(key)
        if not job:
            raise HTTPException(404, "Magnet inexistente")
        if (
            uid
            and not self.s.sql(
                "SELECT 1 FROM owners WHERE hash=? AND uid=?", (key, uid)
            ).fetchone()
        ):
            raise HTTPException(404, "Magnet inexistente")
        if job.readers:
            raise HTTPException(409, "Em reprodução")
        if uid:
            self.s.sql("DELETE FROM owners WHERE hash=? AND uid=?", (key, uid))
            if self.s.sql("SELECT 1 FROM owners WHERE hash=?", (key,)).fetchone():
                return
        if job.web_task:
            job.web_task.cancel()
        self.s.sql("DELETE FROM archive_sources WHERE hash=?", (key,))
        self.s.sql("DELETE FROM speculative WHERE hash=?", (key,))
        self.s.sql("DELETE FROM response_time WHERE hash=?", (key,))
        self.s.sql("DELETE FROM media_probe WHERE hash=?", (key,))
        self.s.sql("DELETE FROM selections WHERE hash=?", (key,))
        self.silo.release(job)
        self.session.remove_torrent(
            job.handle, 0 if keep_files else lt.options_t.delete_files
        )
        self.s.sql("DELETE FROM jobs WHERE hash=?", (key,))
        self.s.sql("DELETE FROM owners WHERE hash=?", (key,))
        del self.jobs[key]

    def quota(self):
        used = sum(j.done for j in self.jobs.values())
        free = max(0, shutil.disk_usage(self.storage).free - self.reserve)
        return min(self.s.options["quota"] * GiB, used + int(free * 0.90))

    def allocation(self, j, files, targets):
        if not targets:
            return j.total
        return min(
            j.total,
            sum(f["size"] + 2 * (j.piece - 1) for f in files if f["index"] in targets),
        )

    def priorities(self, j):
        weights = [0] * j.handle.torrent_file().num_files()
        for index in j.targets:
            weights[index] = 7
        j.handle.prioritize_files(weights)
        self.s.sql(
            "INSERT OR REPLACE INTO selections VALUES(?,?)",
            (j.key, json.dumps(j.choices)),
        )

    def focus(self, j, f):
        index = f["index"]
        if not j.targets or index in j.targets or j.state == "cached":
            return
        new = j.targets | {index}
        size = self.allocation(j, j.files, new)
        if self.reserved(j) + size > self.quota():
            raise ValueError("Espaço insuficiente para este episódio")
        j.size = size
        j.targets = new
        j.choices.append(dict(idx=index))
        self.priorities(j)
        if j.state == "partial":
            j.announced = 0
            j.handle.force_reannounce()
            j.state = "queued"
            j.changed = time.monotonic()
            self.wake.set()

    def reserved(self, exclude=None):
        return sum(
            x.done
            if x.state in ("failed", "queued", "standby")
            else max(x.done, x.size)
            for x in self.jobs.values()
            if x is not exclude
        )

    def admit(self, j):
        ti = j.handle.torrent_file()
        fs = ti.layout()
        if (
            ti.priv()
            or not 0 < fs.num_files() <= 5000
            or ti.piece_length() > 32 * 1024**2
        ):
            return j.fail("Metadados não suportados")
        files = []
        for i in range(fs.num_files()):
            path = Path(fs.file_path(i))
            if (
                path.is_absolute()
                or ".." in path.parts
                or fs.file_flags(i) & lt.file_storage.flag_symlink
            ):
                return j.fail("Metadados inseguros")
            if fs.file_flags(i) & lt.file_storage.flag_pad_file:
                continue
            files.append(
                dict(
                    index=i,
                    name=path.name,
                    path=str(path),
                    size=fs.file_size(i),
                    link=f"hyper://{j.key}/{i}",
                    offset=fs.file_offset(i),
                )
            )
        if not files:
            return j.fail("Metadados sem arquivos")
        j.total = ti.total_size()
        j.piece = ti.piece_length()
        if j.choices and len(files) > 1:
            for choice in j.choices:
                try:
                    j.targets.add(select(files, choice)["index"])
                except ValueError:
                    continue
            if not j.targets:
                j.choices.clear()
                return j.fail("Episódio ausente nos metadados")
        size = self.allocation(j, files, j.targets)
        quota = self.quota()
        for old in sorted(list(self.jobs.values()), key=lambda x: x.last):
            if size + self.reserved(j) <= quota or size > quota:
                break
            if (
                old.state in ("cached", "partial")
                and not old.readers
                and old.last < time.time() - 60
            ):
                self.remove(old.key)
        pending = sum(
            max(0, x.size - x.done)
            for x in self.jobs.values()
            if x is not j and x.state in ("processing", "downloading")
        )
        if (
            size + self.reserved(j) > quota
            or pending + max(0, size - j.done)
            > shutil.disk_usage(self.storage).free - self.reserve
        ):
            j.retry = time.monotonic() + 30
            return j.fail("Espaço ou cota insuficiente")
        j.piece = ti.piece_length()
        j.files = files
        j.size = size
        self.s.sql("UPDATE jobs SET info=? WHERE hash=?", (ti.info_section(), j.key))
        if j.targets:
            self.priorities(j)
        j.silo = self.scout_limit > 1 and self.silo.claim(j)
        if j.silo:
            j.diag["engine"] = "Silo.3"
        else:
            j.handle.unset_flags(lt.torrent_flags.upload_mode)

    async def fetch_web(self, j, first, last):
        start = time.monotonic()
        try:
            if j.silo:
                try:
                    await self.silo.pieces(self.sources, j, first, last)
                except (
                    OSError,
                    RuntimeError,
                    ValueError,
                    KeyError,
                    TypeError,
                    httpx.HTTPError,
                    AttributeError,
                ) as exc:
                    self.silo.release(j, True)
                    j.diag.update(engine="libtorrent", silo_error=type(exc).__name__)
                    self.s.event("Silo • contingência • " + type(exc).__name__)
                    j.handle.unset_flags(lt.torrent_flags.upload_mode)
                    j.handle.force_reannounce()
                    return
            else:
                await self.sources.pieces(j, first, last)
            j.web_last = time.monotonic()
            j.web_rate = int(
                (min(j.total, (last + 1) * j.piece) - first * j.piece)
                / max(0.01, j.web_last - start)
            )
            j.web_cursor = last + 1
            j.diag["web"] = "Peças verificadas"
            j.diag["failures"] = 0
        except (ValueError, RuntimeError, KeyError, OSError, httpx.HTTPError) as exc:
            count = j.diag.get("failures", 0) + 1
            j.diag["failures"] = count
            j.diag["web"] = (
                f"HTTP {exc.response.status_code}"
                if isinstance(exc, httpx.HTTPStatusError)
                else type(exc).__name__
            )
            j.web_retry = time.monotonic() + min(
                8 if j.readers else 60, 2 ** min(count, 6)
            )
            self.s.event("Web seed • " + j.diag["web"])

    def pump(self, j, now):
        if not (j.archive or j.silo) or now < j.web_retry or j.piece > 8 * MIB:
            return
        if j.web_task:
            if (
                j.readers == 1
                and j.requested is not None
                and now - j.last_seek > 1
                and not j.web_span[0] <= j.requested <= j.web_span[1]
                and not j.handle.have_piece(j.requested)
            ):
                j.last_seek = now
                j.web_task.cancel()
            return
        total = (j.total + j.piece - 1) // j.piece
        first = j.requested if j.requested is not None else j.web_cursor
        j.requested = None
        if first < total and j.handle.have_piece(first):
            first = j.web_cursor
        if j.targets:
            spans = [
                (f["offset"] // j.piece, (f["offset"] + f["size"] - 1) // j.piece)
                for f in j.files
                if f["index"] in j.targets and f["index"] not in j.complete
            ]
            if not spans:
                return
            if not any(a <= first <= b for a, b in spans) or j.handle.have_piece(first):
                bits = j.handle.status(lt.torrent_handle.query_pieces).pieces
                first = next(
                    (
                        i
                        for a, b in spans
                        for i in range(a, b + 1)
                        if i < len(bits) and not bits[i]
                    ),
                    None,
                )
                if first is None:
                    return
            total = next(b + 1 for a, b in spans if a <= first <= b)
        if first >= total or j.handle.have_piece(first):
            bits = j.handle.status(lt.torrent_handle.query_pieces).pieces
            first = next((i for i, b in enumerate(bits) if not b), None)
            if first is None:
                return
        batch = MIB if j.readers and not j.web_bytes and not j.done else 4 * MIB
        last = min(total - 1, first + max(1, batch // j.piece) - 1)
        if j.diag.get("failures"):
            last = first
        for i in range(first + 1, last + 1):
            if j.handle.have_piece(i):
                last = i - 1
                break
        j.web_span = (first, last)
        j.web_task = asyncio.create_task(self.fetch_web(j, first, last))
        self.tasks.add(j.web_task)

        def finished(task):
            self.tasks.discard(task)
            if task is j.web_task:
                j.web_task = None
                self.wake.set()
            if not task.cancelled() and task.exception():
                j.diag["web"] = type(task.exception()).__name__
                j.web_retry = time.monotonic() + 3

        j.web_task.add_done_callback(finished)

    async def read_verified(self, j, index):
        # have_piece can precede disk writeback. Read via libtorrent's disk queue.
        key = (j.key, index)
        future = self.reads.get(key)
        if not future:
            future = asyncio.get_running_loop().create_future()
            j.handle.read_piece(index)
            self.reads[key] = future
        self.readers[key] = self.readers.get(key, 0) + 1
        try:
            while not future.done():
                await asyncio.sleep(0.004)
                self.alerts()
            data = future.result()
            if not data:
                raise OSError("Peça indisponível")
            return data
        finally:
            self.readers[key] -= 1
            if not self.readers[key]:
                self.readers.pop(key)
                self.reads.pop(key, None)

    def alerts(self):
        for alert in self.session.pop_alerts():
            if isinstance(alert, lt.dht_stats_alert):
                self.dht_nodes = sum(b["num_nodes"] for b in alert.routing_table)
                continue
            if isinstance(alert, lt.listen_failed_alert):
                self.s.event("libtorrent • falha ao abrir porta")
            if not hasattr(alert, "handle") or not alert.handle.is_valid():
                continue
            j = self.jobs.get(str(alert.handle.info_hashes().v1))
            if not j:
                continue
            if isinstance(alert, lt.cache_flushed_alert):
                j.flushed.set()
            elif isinstance(alert, lt.read_piece_alert):
                future = self.reads.get((j.key, alert.piece))
                if future and not future.done():
                    future.set_result(
                        bytes(alert.buffer) if not alert.ec.value() else None
                    )
            elif isinstance(alert, lt.dht_reply_alert):
                j.diag["dht_peers"] += alert.num_peers
            elif isinstance(alert, lt.tracker_reply_alert):
                j.diag["tracker_peers"] += alert.num_peers
            elif isinstance(alert, lt.tracker_error_alert):
                j.diag["tracker_errors"] += 1
                j.diag["tracker_error"] = alert.error.value()
                j.diag["tracker_message"] = alert.error.message()[:100]
            elif isinstance(alert, lt.tracker_announce_alert):
                j.diag["announces"] += 1
            elif isinstance(
                alert,
                (
                    lt.metadata_failed_alert,
                    lt.file_error_alert,
                    lt.hash_failed_alert,
                    lt.torrent_error_alert,
                ),
            ):
                j.diag["last_error"] = alert.what()
                self.s.event("libtorrent • " + alert.what())

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.silo.close()
        await self.sources.client.aclose()

    def reconnect(self, now):
        binding = interface()
        changed = binding != self.binding
        if self.dht_nodes:
            self.rebinds = 0
            self.next_rebind = now + 90
        if not changed and (
            self.dht_nodes != 0 or now < self.next_rebind or self.rebinds >= 3
        ):
            return
        if changed:
            self.rebinds = 0
            self.session.apply_settings({"listen_interfaces": binding})
            self.binding = binding
        else:
            self.session.reopen_network_sockets(0)
            if not self.session.is_dht_running():
                self.session.apply_settings({"enable_dht": True})
            self.rebinds += 1
        self.dht_nodes = None
        self.next_rebind = now + 90 * 2**self.rebinds
        for j in self.jobs.values():
            if j.state in ("processing", "downloading"):
                j.announced = 0
                j.web_retry = 0
                j.handle.force_reannounce()
                j.handle.force_dht_announce()
        self.s.event("Rede • " + binding + " • reconexão DHT")

    def abandon(self, j):
        # Stop speculative work only. Explicit downloads and shared readers survive.
        if j.readers or not j.transient or j.state in ("cached", "partial", "failed"):
            return
        if j.web_task:
            j.web_task.cancel()
        if j.silo:
            self.silo.release(j)
            j.handle.unset_flags(lt.torrent_flags.upload_mode)
        j.handle.pause()
        j.scouting = False
        j.state = "standby"
        j.speed = j.upload = j.web_rate = j.peers = 0

    def tick(self):
        now = time.monotonic()
        if not self.enabled:
            for j in self.jobs.values():
                if j.web_task:
                    j.web_task.cancel()
                j.speed = j.upload = j.web_rate = j.peers = 0
            return
        if now - self.dht_sample > 10:
            if self.managed:
                self.reconnect(now)
            self.session.post_dht_stats()
            self.dht_sample = now
        if now - self.sampled >= 5:
            self.cpu, self.ram, available = resources()
            self.temp = temperature()
            self.slots = capacity(self.limit, available, self.cpu)
            active = any(
                j.readers or j.state in ("processing", "downloading")
                for j in self.jobs.values()
            )
            budget = connection_budget(
                self.max_connections, available, self.cpu, self.temp, active
            )
            self.scout_limit = (
                1 if budget <= 16 or (self.temp is not None and self.temp >= 45) else 2
            )
            if budget != self.connections:
                self.session.apply_settings({"connections_limit": budget})
                self.connections = budget
            self.sampled = now
        slots = self.slots
        scouting = 0
        for j in list(self.jobs.values()):
            if j.key not in self.jobs or (j.state == "standby" and not j.readers):
                continue
            h = j.handle
            st = h.status(0)
            j.speed, j.upload, j.peers = (
                st.download_payload_rate,
                st.upload_payload_rate,
                st.num_peers,
            )
            if now - j.web_last > 5:
                j.web_rate = 0
            j.diag.update(
                seeds=st.num_seeds,
                candidates=st.connect_candidates,
                known=st.list_peers,
                metadata=st.has_metadata,
                trackers=len(h.trackers())
                if now - j.announced >= 30
                else j.diag.get("trackers", 0),
            )
            if j.silo and not j.readers and not j.idle_since:
                j.idle_since = now
            if j.readers:
                j.idle_since = 0
            if j.silo and (
                (not j.readers and now - j.idle_since > 4)
                or j.state == "failed"
                or st.is_finished
                or self.scout_limit < 2
            ):
                if j.web_task:
                    j.web_task.cancel()
                self.silo.release(j)
                h.unset_flags(lt.torrent_flags.upload_mode)
            if j.done != st.total_done:
                j.done = st.total_done
                j.changed = now
                j.attempts = 0
            if j.warm_until:
                if (
                    st.has_metadata
                    or now >= j.warm_until
                    or st.errc.value()
                    or any(x.readers for x in self.jobs.values())
                ):
                    j.warm_until = 0
                    if st.has_metadata:
                        self.s.sql(
                            "UPDATE jobs SET info=? WHERE hash=?",
                            (h.torrent_file().info_section(), j.key),
                        )
                    self.abandon(j)
                else:
                    scouting += 1
                continue
            if j.scouting:
                if st.has_metadata or not j.readers or st.errc.value():
                    j.scouting = False
                    j.state = "queued"
                else:
                    scouting += 1
                    continue
            if j.state in ("failed", "queued"):
                if not st.paused and not j.readers:
                    h.pause()
                continue
            if (
                j.state in ("cached", "partial")
                and not j.readers
                and time.time() - j.last > 90
                and not st.paused
            ):
                h.pause()
            if (
                j.state != "partial"
                and not st.is_seeding
                and not st.num_peers
                and now - j.announced >= 30
            ):
                j.announced = now
                h.force_reannounce()
                if self.session.is_dht_running():
                    h.force_dht_announce()
            if st.errc.value():
                j.fail("Erro de armazenamento")
                j.retry = now + 60
                continue
            if (
                st.has_metadata
                and not j.files
                and st.state
                not in (
                    lt.torrent_status.checking_files,
                    lt.torrent_status.checking_resume_data,
                )
            ):
                self.admit(j)
                if j.state == "failed":
                    continue
            if j.targets and j.files and not st.is_seeding and st.is_finished:
                progress = h.file_progress(1)
                j.complete = {
                    f["index"]
                    for f in j.files
                    if f["index"] in j.targets and progress[f["index"]] == f["size"]
                }
                if j.complete == j.targets:
                    j.state = "partial"
                    continue
            if j.files and st.is_seeding:
                j.state = "cached"
                continue
            if (
                now - j.changed
                > min(
                    float(os.getenv("STALL_SECONDS", "90")),
                    12
                    if not j.peers
                    and not j.web_task
                    and any(
                        x.state == "queued" and x.retry <= now
                        for x in self.jobs.values()
                    )
                    else float("inf"),
                )
                and not j.readers
            ):
                if j.web_task:
                    j.web_task.cancel()
                h.pause()
                j.state = "queued"
                j.attempts += 1
                j.retry = now + min(900, 5 * 2 ** min(j.attempts, 8))
                continue
            j.state = "downloading" if j.files else "processing"
            if j.files and (not j.silo or j.readers):
                self.pump(j, now)
            slots -= 1
        # A waiting reader can replace an idle preparation without waiting for its full timeout.
        for old in self.jobs.values():
            if slots > 0 or not any(
                x.state == "queued" and x.readers and x.retry <= now
                for x in self.jobs.values()
            ):
                break
            if (
                old.readers
                and old.state in ("processing", "downloading")
                and not old.playing
                and not old.scouting
                and not old.speed
                and not old.web_task
                and now - old.changed > 3
            ):
                old.handle.pause()
                old.state = "queued"
                old.retry = now + 3
                slots += 1
        # upload_mode blocks payload until metadata is validated in admit().
        # Metadata-only readers use a separate bounded budget.
        for j in self.jobs.values():
            if scouting >= self.scout_limit:
                break
            if (
                j.readers
                and j.state == "queued"
                and j.retry <= now
                and not j.files
                and not j.handle.status(0).has_metadata
            ):
                j.scouting = True
                j.state = "processing"
                j.handle.resume()
                j.changed = now
                scouting += 1
        # Active readers preempt background transfers.
        waiting = sum(
            1
            for j in self.jobs.values()
            if j.state == "queued" and j.readers and j.retry <= now
        )
        for old in sorted(self.jobs.values(), key=lambda x: x.changed):
            if slots >= waiting:
                break
            if (
                not old.readers
                and not old.scouting
                and old.state in ("processing", "downloading")
            ):
                if old.web_task:
                    old.web_task.cancel()
                old.handle.pause()
                old.state = "queued"
                old.changed = now
                slots += 1
        for j in sorted(
            self.jobs.values(),
            key=lambda x: (
                -x.playing,
                -x.readers,
                not x.diag.get("metadata"),
                x.changed,
            ),
        ):
            if slots <= 0:
                break
            if j.state == "failed" and j.retry and now >= j.retry:
                j.handle.clear_error()
                j.state = "queued"
                j.reason = ""
            if j.state == "queued" and j.retry <= now:
                if j.readers and not j.files and not j.handle.status(0).has_metadata:
                    continue
                if j.files and self.reserved() + max(0, j.size - j.done) > self.quota():
                    j.retry = now + 5
                    continue
                j.handle.resume()
                j.state = "processing"
                j.changed = now
                slots -= 1

    def clean(self):
        self.s.prune()
        used = sum(j.done for j in self.jobs.values())
        for j in sorted(list(self.jobs.values()), key=lambda x: x.last):
            if j.readers:
                continue
            if time.time() - j.last > 86400 * self.s.options["days"] or (
                used > self.quota() and j.state in ("cached", "partial")
            ):
                used -= j.done
                self.remove(j.key)
        if shutil.disk_usage(self.storage).free < self.reserve:
            for j in self.jobs.values():
                if j.state == "downloading":
                    j.retry = time.monotonic() + 30
                    j.fail("Reserva de disco atingida")

    async def run(self):
        cleanup = 0
        while True:
            try:
                self.tick()
                self.alerts()
                if time.monotonic() >= cleanup:
                    self.clean()
                    cleanup = time.monotonic() + 10
            except Exception as e:
                self.s.event("Erro no motor • " + type(e).__name__)
            busy = self.enabled and any(
                j.state in ("processing", "downloading")
                or (j.state == "queued" and j.retry <= time.monotonic())
                for j in self.jobs.values()
            )
            delay = (
                0.04
                if any(j.readers and not j.playing for j in self.jobs.values())
                else 0.25
                if busy
                else 1.5
            )
            try:
                await asyncio.wait_for(self.wake.wait(), delay)
            except TimeoutError:
                pass
            self.wake.clear()
