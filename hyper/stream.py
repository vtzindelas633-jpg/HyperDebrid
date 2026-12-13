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
        if not job.silo and not job.handle.have_piece(index):
            job.handle.set_piece_deadline(index, 100 * (index - first))
    for index in range(first, last + 1):
        while not job.handle.have_piece(index):
            if job.archive or job.silo:
                job.requested = index
            if job.state == "failed":
                raise ValueError
            await asyncio.sleep(0.04)


async def flush(job):
    if job.state != "cached":
        job.flushed.clear()
        job.handle.flush_cache()
        await asyncio.wait_for(job.flushed.wait(), 4)


async def probe(job, file, path, state, slots):
    idx = file["index"]
    if idx in job.probes:
        return job.probes[idx]
    saved = state.sql(
        "SELECT height FROM media_probe WHERE hash=? AND idx=?", (job.key, idx)
    ).fetchone()
    if saved and path.is_file() and 720 < saved[0] <= 1080:
        job.probes[idx] = 1080
        return 1080
    mp4 = path.suffix.lower() == ".mp4"
    await buffer(job, file, 0, min(MB, max(256 * 1024, job.piece)), 2 * MB)
    await flush(job)
    if mp4:
        with path.open("rb") as source:
            header = await asyncio.to_thread(
                source.read, min(MB, max(256 * 1024, job.piece), file["size"])
            )
        if b"moov" not in header:
            await buffer(job, file, max(0, file["size"] - 2 * MB), 2 * MB, 0)
            await flush(job)
    for extra in (0, 2 * MB, 6 * MB):
        if extra:
            await buffer(job, file, 0, extra, extra)
            if mp4:
                await buffer(job, file, max(0, file["size"] - extra), extra, 0)
            await flush(job)
        try:
            async with slots:
                return await inspect_video(job, idx, path, mp4, state)
        except (ValueError, TimeoutError, FileNotFoundError):
            # Sparse files may expose the container before its track descriptors.
            # Only definitive format mismatches should exclude the source.
            if (
                idx in job.invalid
                or job.state == "cached"
                or extra >= file["size"]
                or extra == 6 * MB
            ):
                raise
            job.diag["probe_retry"] = job.diag.get("probe_retry", 0) + 1


async def inspect_video(job, idx, path, mp4, state):
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-threads",
        "1",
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
    if not videos or not all(
        videos[0].get(k) for k in ("width", "height", "codec_name")
    ):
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
    state.sql(
        "INSERT OR REPLACE INTO media_probe VALUES(?,?,?,?)",
        (job.key, idx, videos[0]["codec_name"], videos[0]["height"]),
    )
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
        self.probe_slots = asyncio.Semaphore(1)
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

    async def candidate(self, choice, uid, value, held, limit):
        try:
            j = self.engine.add(choice["hash"], uid, choice.get("trackers"), choice)
        except HTTPException as exc:
            if exc.status_code == 503:
                return None
            raise
        held.append(j)
        j.readers += 1
        phase = "metadados"
        started = time.monotonic()
        cold = not j.files
        try:
            async with asyncio.timeout(
                min(
                    limit,
                    float(
                        os.getenv("METADATA_TIMEOUT", os.getenv("START_TIMEOUT", "60"))
                    ),
                )
            ):
                while not j.files:
                    if j.state == "failed":
                        raise ValueError
                    await asyncio.sleep(0.035)
            if cold:
                j.diag["metadata_ms"] = round(1000 * (time.monotonic() - started), 1)
            phase = "buffer"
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
            spans = ranges(value, f["size"])
            a, b = spans[0]
            async with j.probes_lock:
                height = await probe(j, f, path, self.s, self.probe_slots)
            if choice.get("res", height) != height:
                raise ValueError
            rate = j.speed + j.web_rate
            initial = max(256 * 1024, min(MB, rate // 2 if rate else 512 * 1024))
            await buffer(j, f, a, min(b - a + 1, initial), window(rate, initial, 0))
            return choice, j, f, path, spans
        except (TimeoutError, OSError, ValueError, RuntimeError) as exc:
            j.diag["playback"] = phase + " • " + type(exc).__name__
            if isinstance(exc, ValueError) and str(exc).startswith(
                ("Cabeçalho insuficiente", "Vídeo incompatível")
            ):
                j.diag["playback"] = str(exc)
            self.s.event(f"Falha em {phase} • {j.key[:10]} • {type(exc).__name__}")
            j.failures[tuple(choice.get("episode") or [])] = int(time.time())
            self.record(uid, choice.get("title", "Magnet"), j, 0, True)
            held.remove(j)
            j.readers -= 1
            self.engine.abandon(j)
            return None

    async def choose(self, choices, uid, value, held):
        # Two bounded preparations share one payload budget. No bytes leave
        # the server until the winning file is validated and pinned.
        tasks = []

        async def run(choice, delay):
            if delay:
                await asyncio.sleep(delay)
            # Reserve time for a third equivalent source if the first stalls.
            limit = (
                9
                if len(choices) > 2 and choice is choices[0]
                else float(os.getenv("START_TIMEOUT", "75"))
            )
            try:
                async with asyncio.timeout(limit):
                    return await self.candidate(choice, uid, value, held, limit)
            except TimeoutError:
                j = self.engine.jobs.get(choice["hash"])
                if j and j in held:
                    held.remove(j)
                    j.readers -= 1
                    self.engine.abandon(j)
                    j.diag["playback"] = "Preparação sem resposta"
                    j.failures[tuple(choice.get("episode") or [])] = int(time.time())
                    self.record(uid, choice.get("title", "Magnet"), j, 0, True)
                return None

        try:
            for n, choice in enumerate(choices[:2]):
                tasks.append(asyncio.create_task(run(choice, 0.35 if n else 0)))
            pending = list(tasks)
            while pending:
                done, _ = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                for task in list(pending):
                    if task in done:
                        pending.remove(task)
                        result = task.result()
                        if result:
                            return result
                        if len(tasks) < min(3, len(choices)):
                            tasks.append(
                                asyncio.create_task(run(choices[len(tasks)], 0))
                            )
                            pending.append(tasks[-1])
            raise HTTPException(
                503,
                "Sem dados suficientes para reprodução",
                headers={"Retry-After": "5"},
            )
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def prepare(self, request, tid, sig):
        requested = time.monotonic()
        self.s.verify(tid, sig)
        budget = float(os.getenv("PREPARE_TIMEOUT", "30"))
        acquired = False
        handed_off = False
        held = []
        try:
            async with (
                asyncio.timeout(budget),
                self.locks.setdefault(tid, asyncio.Lock()),
            ):
                await self.slots.acquire()
                acquired = True
                ticket = self.s.verify(tid, sig)
                uid = ticket["uid"]
                choices = (
                    [json.loads(ticket["selected"])]
                    if ticket["selected"]
                    else json.loads(ticket["choices"])
                )
                choice, j, f, path, spans = await self.choose(
                    choices, uid, request.headers.get("range"), held
                )
                j.diag.pop("playback", None)
                j.failures.pop(tuple(choice.get("episode") or []), None)
                self.s.verify(tid, sig)
                if not ticket["selected"]:
                    self.s.sql(
                        "UPDATE tickets SET selected=? WHERE id=?",
                        (json.dumps(choice), tid),
                    )
                value = request.headers.get("range")
                a, b = spans[0]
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
                            for frame, (start, end) in zip(frames, spans, strict=True)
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
        except TimeoutError:
            for job in held:
                job.diag["playback"] = "Limite global de preparação"
                for row in choices:
                    if row["hash"] == job.key:
                        job.failures[tuple(row.get("episode") or [])] = int(time.time())
                        self.record(uid, row.get("title", "Magnet"), job, 0, True)
            raise HTTPException(
                503, "Tempo de preparação esgotado", headers={"Retry-After": "5"}
            ) from None
        finally:
            for job in held:
                if handed_off and job is j:
                    job.playing += 1
                    self.engine.commit_download(job)
                    continue
                job.readers -= 1
                self.engine.abandon(job)
            self.engine.wake.set()
            if acquired and not handed_off:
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
                                    self.s.sql(
                                        "INSERT INTO response_time VALUES(?,?) ON CONFLICT(hash) DO UPDATE SET ms=0.7*ms+0.3*excluded.ms",
                                        (j.key, self.start_ms),
                                    )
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
            j.playing -= 1
            self.engine.wake.set()
            self.slots.release()
            if (
                not stats["failed"]
                and stats["bytes"]
                and j.diag.get("metadata_ms") is not None
                and (j.web_rate or j.speed)
            ):
                self.s.sql(
                    "INSERT INTO source_perf VALUES(?,?,?,?) ON CONFLICT(hash) DO UPDATE SET rate=0.7*rate+0.3*excluded.rate,meta_ms=0.7*meta_ms+0.3*excluded.meta_ms,stamp=excluded.stamp",
                    (
                        j.key,
                        j.web_rate + j.speed,
                        j.diag["metadata_ms"],
                        int(time.time()),
                    ),
                )
            self.record(uid, f["name"], j, stats["bytes"], stats["failed"])

        response = MediaResponse(chunks(), status_code=status, headers=headers)
        response.release = release
        return response
