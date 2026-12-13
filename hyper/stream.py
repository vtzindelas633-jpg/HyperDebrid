"""HyperStream Engine. Serve only verified pieces, pin a source before headers."""

import asyncio
import json
import os
import re
import secrets
import time
import weakref

from fastapi import HTTPException, Response
from starlette.responses import StreamingResponse

from .matching import select

MB = 1024**2


def byte_range(value, size):
    error = HTTPException(
        416,
        "Intervalo inválido",
        headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"},
    )
    if not value:
        return 0, size - 1
    m = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", value.strip(), re.I)
    if not m or not any(m.groups()):
        raise error
    start, end = m.groups()
    if not start:
        if not int(end):
            raise error
        return max(0, size - int(end)), size - 1
    a = int(start)
    b = min(int(end), size - 1) if end else size - 1
    if a > b:
        raise error
    return a, b


def ranges(value, size):
    if not value or "," not in value:
        return [byte_range(value, size)]
    unit, _, spec = value.partition("=")
    parts = spec.split(",")
    if unit.lower() != "bytes" or len(parts) > 8:
        return [byte_range(value, size)]
    valid = []
    for part in parts:
        try:
            span = byte_range("bytes=" + part.strip(), size)
        except HTTPException:
            if not re.fullmatch(r"[0-9]{1,19}-[0-9]{0,19}", part.strip()):
                raise
            continue
        if span not in valid:
            valid.append(span)
    return valid or [byte_range(value, size)]


def window(rate, demand, jitter):
    # Give unstable or slow connections a longer lead. Never allocate the window.
    seconds = 3 + min(6, (jitter + max(0, demand - rate)) * 4 / max(1, rate))
    return max(MB, min(12 * MB, int(max(rate, demand) * seconds)))


def contiguous(job, file, pos):
    left = file["size"] - pos
    if job.state == "cached":
        return left
    index, offset = divmod(file["offset"] + pos, job.piece)
    size = 0
    while size < min(left, 16 * MB) and job.handle.have_piece(index):
        size += job.piece - offset
        offset = 0
        index += 1
    return min(size, left)


async def buffer(job, file, pos, count, lookahead):
    start = file["offset"] + pos
    stop = file["offset"] + file["size"]
    first = start // job.piece
    last = (min(stop, start + count) - 1) // job.piece
    ahead = (min(stop, start + max(count, lookahead)) - 1) // job.piece
    if job.state == "cached":
        return
    for index in range(first, min(ahead + 1, first + 128)):
        if not job.handle.have_piece(index):
            job.handle.set_piece_deadline(index, 100 * (index - first))
    for index in range(first, last + 1):
        while not job.handle.have_piece(index):
            if job.archive:
                job.requested = index
            if job.state == "failed":
                raise ValueError
            await asyncio.sleep(0.04)


async def flush(job):
    if job.state != "cached":
        job.flushed.clear()
        job.handle.flush_cache()
        await asyncio.wait_for(job.flushed.wait(), 4)


async def probe(job, file, path):
    idx = file["index"]
    if idx in job.probes:
        return job.probes[idx]
    mp4 = path.suffix.lower() == ".mp4"
    await buffer(job, file, 0, MB, 3 * MB)
    await flush(job)
    if mp4:
        with path.open("rb") as source:
            header = await asyncio.to_thread(source.read, min(MB, file["size"]))
        if b"moov" not in header:
            await buffer(job, file, max(0, file["size"] - 2 * MB), 2 * MB, 0)
            await flush(job)
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        "mov" if mp4 else "matroska",
        "-probesize",
        "2097152",
        "-analyzeduration",
        "2000000",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=height,width,codec_name,field_order",
        "-of",
        "json",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), 5)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    videos = json.loads(stdout).get("streams", [])
    if not videos:
        raise ValueError("Cabeçalho insuficiente")
    if (
        videos[0].get("field_order") in ("tt", "bb", "tb", "bt")
        or not 720 < videos[0].get("height", 0) <= 1080
        or videos[0].get("width") != 1920
        or videos[0].get("codec_name") not in ("h264", "hevc", "av1")
    ):
        v = videos[0]
        job.invalid[idx] = (
            f"Vídeo incompatível • {v.get('width')}×{v.get('height')} • {v.get('codec_name')} • {v.get('field_order', '')}"
        )
        raise ValueError(job.invalid[idx])
    job.probes[idx] = 1080
    return job.probes[idx]


class MediaResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await self.body_iterator.aclose()
            finally:
                self.release()


class HyperStream:
    def __init__(self, state, engine):
        self.s = state
        self.engine = engine
        self.locks = weakref.WeakValueDictionary()
        self.active = {}
        self.start_ms = None
        self.slots = asyncio.Semaphore(int(os.getenv("MAX_STREAMS", "8")))

    def record(self, uid, name, j, n, failed):
        self.s.sql(
            "INSERT INTO history VALUES(?,?,?,?,?,?)",
            (int(time.time()), uid, name, j.key, n, int(failed)),
        )

    async def play(self, request, tid, sig):
        # Stop waiting for metadata, FFprobe or a slot when the player abandons a seek.
        async def disconnected():
            while (await request.receive())["type"] != "http.disconnect":
                pass

        watcher = asyncio.create_task(disconnected())
        preparing = asyncio.create_task(self.prepare(request, tid, sig))
        response = None
        try:
            await asyncio.wait(
                (watcher, preparing), return_when=asyncio.FIRST_COMPLETED
            )
            if watcher.done():
                raise HTTPException(408, "Requisição interrompida")
            response = preparing.result()
        finally:
            watcher.cancel()
            preparing.cancel()
            try:
                results = await asyncio.gather(
                    preparing, watcher, return_exceptions=True
                )
            except asyncio.CancelledError:
                if isinstance(response, MediaResponse):
                    response.release()
                raise
            if response is None and isinstance(results[0], MediaResponse):
                results[0].release()
        return response

    async def prepare(self, request, tid, sig):
        requested = time.monotonic()
        self.s.verify(tid, sig)
        try:
            await asyncio.wait_for(self.slots.acquire(), 3)
        except TimeoutError:
            raise HTTPException(
                503, "Limite de streams atingido", headers={"Retry-After": "5"}
            ) from None
        handed_off = False
        try:
            async with self.locks.setdefault(tid, asyncio.Lock()):
                ticket = self.s.verify(tid, sig)
                uid = ticket["uid"]
                choices = (
                    [json.loads(ticket["selected"])]
                    if ticket["selected"]
                    else json.loads(ticket["choices"])
                )
                for n, choice in enumerate(choices):
                    j = self.engine.jobs.get(choice["hash"])
                    if (
                        not ticket["selected"]
                        or not j
                        or j.state != "cached"
                        or time.time() - j.last >= 30
                    ):
                        try:
                            j = self.engine.add(
                                choice["hash"], uid, choice.get("trackers"), choice
                            )
                        except HTTPException as exc:
                            if exc.status_code != 503 or n + 1 == len(choices):
                                raise
                            continue
                    j.readers += 1
                    try:
                        attempt = time.monotonic()
                        phase = "metadados"
                        async with asyncio.timeout(
                            float(
                                os.getenv(
                                    "METADATA_TIMEOUT", os.getenv("START_TIMEOUT", "60")
                                )
                            )
                        ):
                            while not j.files:
                                if (
                                    n + 1 < len(choices)
                                    and not j.peers
                                    and time.monotonic() - attempt > 10
                                ):
                                    raise TimeoutError
                                if j.state == "failed":
                                    raise ValueError
                                await asyncio.sleep(0.04)
                        phase = "buffer"
                        async with asyncio.timeout(
                            float(os.getenv("START_TIMEOUT", "75"))
                        ):
                            f = select(j.files, choice)
                            self.engine.focus(j, f)
                            if j.state != "cached" and len(j.files) > 1:
                                j.handle.file_priority(f["index"], 7)
                            root = (self.engine.storage / j.key).resolve()
                            path = (root / f["path"]).resolve()
                            if not path.is_relative_to(root) or not root.is_relative_to(
                                self.engine.storage
                            ):
                                raise ValueError
                            if n + 1 < len(choices) and not j.archive and not j.done:
                                # Give a peerless swarm a bounded head start before fallback.
                                while (
                                    not j.peers
                                    and not j.done
                                    and j.state not in ("failed", "cached", "partial")
                                ):
                                    if time.monotonic() - attempt > 10:
                                        raise TimeoutError
                                    await asyncio.sleep(0.1)
                            async with j.probes_lock:
                                height = await probe(j, f, path)
                            if choice.get("res", height) != height:
                                raise ValueError
                            value = request.headers.get("range")
                            spans = ranges(value, f["size"])
                            a, b = spans[0]
                            await buffer(j, f, a, min(b - a + 1, MB), 4 * MB)
                        j.diag.pop("playback", None)
                        j.failures.pop(tuple(choice.get("episode") or []), None)
                        self.s.verify(tid, sig)
                        if not ticket["selected"]:
                            self.s.sql(
                                "UPDATE tickets SET selected=? WHERE id=?",
                                (json.dumps(choice), tid),
                            )
                        headers = {
                            "Accept-Ranges": "bytes",
                            "Content-Length": str(b - a + 1),
                            "Cache-Control": "private, no-store",
                            "Content-Type": "video/mp4"
                            if path.suffix.lower() == ".mp4"
                            else "video/x-matroska",
                        }
                        frames = []
                        tail = b""
                        if len(spans) > 1:
                            boundary = secrets.token_hex(16)
                            for first, last in spans:
                                frames.append(
                                    f"--{boundary}\r\nContent-Type: {headers['Content-Type']}\r\nContent-Range: bytes {first}-{last}/{f['size']}\r\n\r\n".encode()
                                )
                            tail = f"--{boundary}--\r\n".encode()
                            headers["Content-Type"] = (
                                "multipart/byteranges; boundary=" + boundary
                            )
                            headers["Content-Length"] = str(
                                len(tail)
                                + sum(
                                    len(frame) + end - start + 3
                                    for frame, (start, end) in zip(
                                        frames, spans, strict=True
                                    )
                                )
                            )
                        elif value:
                            headers["Content-Range"] = f"bytes {a}-{b}/{f['size']}"
                        status = 206 if value else 200
                        if request.method == "HEAD":
                            return Response(headers=headers, status_code=status)
                        response = self.transfer(
                            uid,
                            j,
                            f,
                            path,
                            spans,
                            frames,
                            tail,
                            headers,
                            status,
                            requested,
                        )
                        handed_off = True
                        return response
                    except (TimeoutError, OSError, ValueError, RuntimeError) as exc:
                        j.diag["playback"] = phase + " • " + type(exc).__name__
                        self.s.event(
                            f"Falha em {phase} • {j.key[:10]} • {type(exc).__name__}"
                        )
                        j.failures[tuple(choice.get("episode") or [])] = int(
                            time.time()
                        )
                        self.record(uid, choice.get("title", "Magnet"), j, 0, True)
                    finally:
                        if not handed_off:
                            j.readers -= 1
                            self.engine.wake.set()
                raise HTTPException(
                    503,
                    "Sem dados suficientes para reprodução",
                    headers={"Retry-After": "5"},
                )
        finally:
            if not handed_off:
                self.slots.release()

    def transfer(
        self, uid, j, f, path, spans, frames, tail, headers, status, requested
    ):
        start = time.monotonic()
        stats = {"name": f["name"], "bytes": 0, "speed": 0, "failed": False}
        self.active[id(stats)] = stats

        async def chunks():
            for i, (start, end) in enumerate(spans):
                if frames:
                    yield frames[i]
                async for data in segment(start, end):
                    yield data
                if frames:
                    yield b"\r\n"
            if tail:
                yield tail

        async def segment(a, b):
            pos = a
            recent = 0
            jitter = 0
            last_rate = j.speed + j.web_rate
            try:
                cached = j.state == "cached"
                piece_index = -1
                sampled = 0
                delivered = stats["bytes"]
                with path.open("rb", buffering=0) as source:
                    source.seek(a)
                    while pos <= b:
                        count = min(256 * 1024, b - pos + 1)
                        index, offset = divmod(f["offset"] + pos, j.piece)
                        if not cached:
                            count = min(count, j.piece - offset)
                        jitter = 0.85 * jitter + 0.15 * abs(
                            j.speed + j.web_rate - last_rate
                        )
                        last_rate = j.speed + j.web_rate
                        ahead = window(last_rate, recent, jitter)
                        before = time.monotonic()
                        async with asyncio.timeout(
                            float(os.getenv("READ_TIMEOUT", "60"))
                        ):
                            if not cached and index != piece_index:
                                await buffer(j, f, pos, count, ahead)
                            if cached:
                                data = await asyncio.to_thread(source.read, count)
                            else:
                                if index != piece_index:
                                    for attempt in range(3):
                                        try:
                                            piece_data = (
                                                await self.engine.read_verified(
                                                    j, index
                                                )
                                            )
                                            break
                                        except OSError:
                                            if attempt == 2:
                                                raise
                                            await asyncio.sleep(0.1 * 2**attempt)
                                    piece_index = index
                                data = piece_data[offset : offset + count]
                            if len(data) != count:
                                raise OSError("Leitura incompleta")
                        pos += count
                        stats["bytes"] += count
                        now = time.monotonic()
                        if not sampled or now - sampled >= 0.5:
                            if not sampled:
                                stats["start_ms"] = round((now - requested) * 1000, 1)
                                if a == 0:
                                    self.start_ms = stats["start_ms"]
                            stats["buffer"] = contiguous(j, f, pos)
                            stats["speed"] = int(
                                (stats["bytes"] - delivered)
                                / max(0.05, now - (sampled or start))
                            )
                            delivered = stats["bytes"]
                            sampled = now
                        yield data
                        recent = 0.8 * recent + 0.2 * count / max(
                            0.02, time.monotonic() - before
                        )
            except (TimeoutError, ValueError, OSError, RuntimeError):
                stats["failed"] = True
                self.s.event("Transferência interrompida, retome com Range")
                raise ConnectionError("Transferência interrompida") from None

        def release():
            self.active.pop(id(stats), None)
            j.readers -= 1
            self.engine.wake.set()
            self.slots.release()
            self.record(uid, f["name"], j, stats["bytes"], stats["failed"])

        response = MediaResponse(chunks(), status_code=status, headers=headers)
        response.release = release
        return response
