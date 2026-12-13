"""Single event-loop owner for libtorrent and its persistent job queue."""

import asyncio
import ipaddress
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import libtorrent as lt
from fastapi import HTTPException

from .cloud import capacity, resources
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


def public_session():
    session = lt.session(
        dict(
            listen_interfaces="0.0.0.0:6881",
            enable_lsd=False,
            enable_upnp=False,
            enable_natpmp=False,
            ssrf_mitigation=True,
            apply_filter_to_dht=True,
            apply_ip_filter_to_trackers=True,
            no_connect_privileged_ports=True,
            connections_limit=int(os.getenv("CONNECTIONS", "160")),
            upload_rate_limit=int(os.getenv("UPLOAD_KB", "1024")) * 1024,
            alert_mask=0,
        )
    )
    deny = lt.ip_filter()
    for block in (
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
    ):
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
    piece: int = 0
    readers: int = 0
    attempts: int = 0
    retry: float = 0
    changed: float = field(default_factory=time.monotonic)
    done: int = 0
    speed: int = 0
    upload: int = 0
    peers: int = 0
    reason: str = ""
    probes: dict = field(default_factory=dict)

    def public(self):
        return dict(
            id=self.key,
            hash=self.key,
            name=self.files[0]["path"].split("/")[0] if self.files else self.key,
            added_at=datetime.fromtimestamp(self.added, UTC).isoformat(),
            magnet="magnet:?xt=urn:btih:" + self.key,
            files=self.files,
            private=False,
            status=self.state,
            bytes=self.done,
            size=self.size,
            speed=self.speed,
            upload=self.upload,
            peers=self.peers,
            reason=self.reason,
        )

    def fail(self, message):
        self.handle.pause()
        self.state = "failed"
        self.reason = message


class Engine:
    def __init__(self, state, session=None):
        self.s = state
        self.session = session or public_session()
        self.jobs = {}
        self.limit = int(os.getenv("MAX_DOWNLOADS", "3"))
        self.enabled = True
        self.slots = self.limit
        self.sampled = 0
        self.cpu = self.ram = None
        self.reserve = int(os.getenv("RESERVE_MB", "1024")) * 1024**2
        self.storage = state.root / "files"
        self.storage.mkdir(exist_ok=True)
        for row in state.sql("SELECT * FROM jobs ORDER BY added").fetchall():
            self.restore(row)

    def restore(self, row):
        key = row["hash"]
        if not HASH.fullmatch(key):
            raise ValueError("Hash inválido no banco")
        # Rebuild from the BTIH alone. Never trust tr, ws, xs, x.pe or paths in a URL.
        p = lt.parse_magnet_uri("magnet:?xt=urn:btih:" + key)
        if row["info"]:
            p.ti = lt.torrent_info(b"d4:info" + row["info"] + b"e")
            if str(p.ti.info_hashes().v1) != key:
                raise ValueError("Hash divergente")
        p.save_path = str(self.storage / key)
        p.trackers = os.getenv("TRACKERS", "").split()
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

    def add(self, key, uid):
        now = int(time.time())
        if key not in self.jobs:
            if len(self.jobs) >= int(os.getenv("MAX_JOBS", "128")):
                raise HTTPException(503, "Fila cheia")
            row = dict(hash=key, added=now, last=now, info=None)
            self.restore(row)
            self.s.sql("INSERT INTO jobs VALUES(:hash,:added,:last,:info)", row)
        job = self.jobs[key]
        self.s.sql("INSERT OR IGNORE INTO owners VALUES(?,?)", (key, uid))
        self.s.sql("UPDATE jobs SET last=? WHERE hash=?", (now, key))
        job.last = now
        job.retry = 0
        if job.state == "failed" and not job.reason.startswith("Metadados"):
            job.handle.clear_error()
            job.state = "queued"
            job.reason = ""
        return job

    def remove(self, key, uid=None):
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
        self.session.remove_torrent(job.handle, lt.options_t.delete_files)
        self.s.sql("DELETE FROM jobs WHERE hash=?", (key,))
        self.s.sql("DELETE FROM owners WHERE hash=?", (key,))
        del self.jobs[key]

    def quota(self):
        used = sum(j.done for j in self.jobs.values())
        free = max(0, shutil.disk_usage(self.storage).free - self.reserve)
        return min(self.s.options["quota"] * GiB, used + int(free * 0.90))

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
        size = ti.total_size()
        quota = self.quota()
        for old in sorted(list(self.jobs.values()), key=lambda x: x.last):
            if size + sum(x.size for x in self.jobs.values()) <= quota or size > quota:
                break
            if (
                old.state == "cached"
                and not old.readers
                and old.last < time.time() - 60
            ):
                self.remove(old.key)
        pending = sum(max(0, x.size - x.done) for x in self.jobs.values())
        if (
            size + sum(x.size for x in self.jobs.values()) > quota
            or pending + size - j.done
            > shutil.disk_usage(self.storage).free - self.reserve
        ):
            return j.fail("Espaço ou cota insuficiente")
        j.piece = ti.piece_length()
        j.files = files
        j.size = size
        self.s.sql("UPDATE jobs SET info=? WHERE hash=?", (ti.info_section(), j.key))
        j.handle.unset_flags(lt.torrent_flags.upload_mode)

    def tick(self):
        now = time.monotonic()
        if not self.enabled:
            return
        if now - self.sampled >= 5:
            self.cpu, self.ram, available = resources()
            self.slots = capacity(self.limit, available, self.cpu)
            self.sampled = now
        slots = self.slots
        for j in list(self.jobs.values()):
            if j.key not in self.jobs:
                continue
            h = j.handle
            st = h.status(0)
            j.speed, j.upload, j.peers = (
                st.download_payload_rate,
                st.upload_payload_rate,
                st.num_peers,
            )
            if j.done != st.total_done:
                j.done = st.total_done
                j.changed = now
                j.attempts = 0
            if j.state in ("failed", "queued"):
                continue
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
            if j.files and st.is_seeding:
                j.state = "cached"
                continue
            if (
                now - j.changed > float(os.getenv("STALL_SECONDS", "90"))
                and not j.readers
            ):
                h.pause()
                j.state = "queued"
                j.attempts += 1
                j.retry = now + min(900, 5 * 2 ** min(j.attempts, 8))
                continue
            j.state = "downloading" if j.files else "processing"
            slots -= 1
        # A waiting player may preempt a background transfer, never another reader.
        waiting = sum(
            1
            for j in self.jobs.values()
            if j.state == "queued" and j.readers and j.retry <= now
        )
        for old in sorted(self.jobs.values(), key=lambda x: x.changed):
            if slots >= waiting:
                break
            if not old.readers and old.state in ("processing", "downloading"):
                old.handle.pause()
                old.state = "queued"
                slots += 1
        for j in sorted(self.jobs.values(), key=lambda x: (-x.readers, x.changed)):
            if slots <= 0:
                break
            if j.state == "failed" and j.retry and now >= j.retry:
                j.handle.clear_error()
                j.state = "queued"
                j.reason = ""
            if j.state == "queued" and j.retry <= now:
                j.handle.resume()
                j.state = "processing"
                j.changed = now
                slots -= 1

    def clean(self):
        self.s.prune()
        used = sum(j.size for j in self.jobs.values())
        for j in sorted(list(self.jobs.values()), key=lambda x: x.last):
            if j.readers:
                continue
            if time.time() - j.last > 86400 * self.s.options["days"] or (
                used > self.quota() and j.state == "cached"
            ):
                used -= j.size
                self.remove(j.key)
        if shutil.disk_usage(self.storage).free < self.reserve:
            for j in self.jobs.values():
                if j.state == "downloading":
                    j.fail("Reserva de disco atingida")

    async def run(self):
        cleanup = 0
        while True:
            try:
                self.tick()
                self.session.pop_alerts()
                if time.monotonic() >= cleanup:
                    self.clean()
                    cleanup = time.monotonic() + 10
            except Exception as e:
                self.s.event("Erro no motor • " + type(e).__name__)
            await asyncio.sleep(0.2 if self.enabled and self.jobs else 0.75)
