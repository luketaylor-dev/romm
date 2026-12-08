"""Download a ROM source file into a platform folder, as a background job.

The file is fetched over several ranged connections into a temporary folder,
checked against archive.org's MD5, then moved into the platform folder in one
sequential write: ranged writes straight into the library are slow or stall on
filesystems that zero-fill skipped ranges (NTFS, some FUSE mounts).
"""

import asyncio
import hashlib
import json
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Final
from uuid import uuid4

import httpx2

from config import ROMM_TMP_PATH
from handler.database import db_platform_handler
from handler.filesystem import fs_rom_handler
from handler.redis_handler import async_cache, default_queue
from handler.rom_sources import internet_archive as ia
from handler.rom_upload import (
    UploadConflictException,
    UploadDestination,
    UploadRejectedException,
    commit_upload,
    sanitize_upload_filename,
    staging_path,
)
from handler.socket_handler import socket_handler
from logger.logger import log

DOWNLOAD_KEY: Final = "rom_sources:download:{id}"
USER_DOWNLOADS_KEY: Final = "rom_sources:downloads:user:{user_id}"
CANCEL_KEY: Final = "rom_sources:cancel:{id}"
STATE_TTL: Final = 7 * 24 * 3600
USER_HISTORY: Final = 50

DOWNLOAD_JOB_TIMEOUT: Final = 12 * 3600
CONNECTIONS: Final = int(os.environ.get("ROM_SOURCES_CONNECTIONS") or 8)
CHUNK_SIZE: Final = 16 * 1024 * 1024
CHUNK_RETRIES: Final = 6
PROGRESS_INTERVAL: Final = 1.0
DOWNLOADS_TMP: Final = (
    Path(ROMM_TMP_PATH or "/tmp/romm") / "rom_sources"
)  # trunk-ignore(bandit/B108)

SOCKET_EVENT: Final = "rom_sources:download"


class DownloadStatus(StrEnum):
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    VERIFYING = "verifying"
    MOVING = "moving"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE_STATUSES: Final = {
    DownloadStatus.QUEUED,
    DownloadStatus.DOWNLOADING,
    DownloadStatus.VERIFYING,
    DownloadStatus.MOVING,
}


class DownloadCancelled(Exception):
    pass


class DownloadFailed(Exception):
    pass


@dataclass
class DownloadState:
    id: str
    user_id: int
    platform_id: int
    source_id: str
    item_id: str
    path: str
    file_name: str
    title: str
    size: int
    md5: str | None
    restricted: bool
    status: DownloadStatus = DownloadStatus.QUEUED
    downloaded: int = 0
    speed: int = 0
    """Bytes per second over the last progress interval."""
    error: str | None = None
    scan_queued: bool = False
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


async def save_state(state: DownloadState, *, emit: bool = True) -> None:
    await async_cache.set(
        DOWNLOAD_KEY.format(id=state.id), json.dumps(state.as_dict()), ex=STATE_TTL
    )
    if emit:
        await socket_handler.emit_to_user(state.user_id, SOCKET_EVENT, state.as_dict())


async def get_state(download_id: str) -> DownloadState | None:
    raw = await async_cache.get(DOWNLOAD_KEY.format(id=download_id))
    if not raw:
        return None
    data = json.loads(raw)
    data["status"] = DownloadStatus(data["status"])
    return DownloadState(**data)


async def list_user_downloads(user_id: int) -> list[DownloadState]:
    ids = await async_cache.lrange(USER_DOWNLOADS_KEY.format(user_id=user_id), 0, -1)
    states = [await get_state(i.decode() if isinstance(i, bytes) else i) for i in ids]
    return [s for s in states if s is not None]


async def find_active_download(
    user_id: int, source_id: str, path: str
) -> DownloadState | None:
    for state in await list_user_downloads(user_id):
        if (
            state.source_id == source_id
            and state.path == path
            and state.status in ACTIVE_STATUSES
        ):
            return state
    return None


async def start_download(
    *,
    user_id: int,
    platform_id: int,
    source_id: str,
    item_id: str,
    file: ia.IAFile,
    title: str,
) -> DownloadState:
    """Record a download and queue its job."""
    state = DownloadState(
        id=uuid4().hex,
        user_id=user_id,
        platform_id=platform_id,
        source_id=source_id,
        item_id=item_id,
        path=file.path,
        file_name=file.name,
        title=title,
        size=file.size,
        md5=file.md5,
        restricted=file.restricted,
    )
    await save_state(state)
    key = USER_DOWNLOADS_KEY.format(user_id=user_id)
    await async_cache.lpush(key, state.id)
    await async_cache.ltrim(key, 0, USER_HISTORY - 1)
    await async_cache.expire(key, STATE_TTL)

    await asyncio.to_thread(
        default_queue.enqueue,
        run_download,
        state.id,
        job_timeout=DOWNLOAD_JOB_TIMEOUT,
        result_ttl=0,
    )
    return state


async def request_cancel(state: DownloadState) -> None:
    await async_cache.set(CANCEL_KEY.format(id=state.id), "1", ex=STATE_TTL)
    if state.status == DownloadStatus.QUEUED:
        state.status = DownloadStatus.CANCELLED
        await save_state(state)


async def _cancelled(download_id: str) -> bool:
    return bool(await async_cache.get(CANCEL_KEY.format(id=download_id)))


async def _probe(
    client: httpx2.AsyncClient, url: str, headers: dict[str, str]
) -> tuple[str, int, bool]:
    """The final URL after redirects, the file size, and whether ranges work."""
    async with client.stream(
        "GET", url, headers={**headers, "Range": "bytes=0-0"}
    ) as r:
        if r.status_code in (401, 403):
            raise PermissionError(r.status_code)
        r.raise_for_status()
        final_url = str(r.url)
        if r.status_code == 206 and "/" in r.headers.get("content-range", ""):
            return final_url, int(r.headers["content-range"].rsplit("/", 1)[1]), True
        return final_url, int(r.headers.get("content-length") or 0), False


class _Progress:
    def __init__(self, state: DownloadState) -> None:
        self.state = state
        self.last_emit = time.monotonic()
        self.last_bytes = state.downloaded

    def add(self, n: int) -> None:
        self.state.downloaded += n

    async def maybe_emit(self, *, force: bool = False) -> None:
        now = time.monotonic()
        elapsed = now - self.last_emit
        if not force and elapsed < PROGRESS_INTERVAL:
            return
        self.state.speed = int(
            (self.state.downloaded - self.last_bytes) / max(elapsed, 1e-3)
        )
        self.last_emit, self.last_bytes = now, self.state.downloaded
        await save_state(self.state)


async def _fetch_ranged(
    client: httpx2.AsyncClient,
    url: str,
    headers: dict[str, str],
    target: Path,
    size: int,
    progress: _Progress,
) -> None:
    offsets = asyncio.Queue[int]()
    for offset in range(0, size, CHUNK_SIZE):
        offsets.put_nowait(offset)

    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        os.ftruncate(fd, size)

        async def worker() -> None:
            while True:
                try:
                    offset = offsets.get_nowait()
                except asyncio.QueueEmpty:
                    return
                end = min(offset + CHUNK_SIZE, size) - 1
                for attempt in range(CHUNK_RETRIES):
                    if await _cancelled(progress.state.id):
                        raise DownloadCancelled()
                    written = 0
                    try:
                        async with client.stream(
                            "GET",
                            url,
                            headers={**headers, "Range": f"bytes={offset}-{end}"},
                        ) as r:
                            if r.status_code != 206:
                                raise DownloadFailed(
                                    f"archive.org answered {r.status_code} to a ranged request"
                                )
                            async for data in r.aiter_bytes(1024 * 1024):
                                await asyncio.to_thread(
                                    os.pwrite, fd, data, offset + written
                                )
                                written += len(data)
                                progress.add(len(data))
                                await progress.maybe_emit()
                        if written != end - offset + 1:
                            raise httpx2.ReadError("short read")
                        break
                    except (httpx2.HTTPError, DownloadFailed) as exc:
                        progress.add(-written)
                        if attempt == CHUNK_RETRIES - 1:
                            raise DownloadFailed(
                                f"Download kept failing: {exc}"
                            ) from exc
                        await asyncio.sleep(2**attempt)

        await asyncio.gather(*(worker() for _ in range(max(CONNECTIONS, 1))))
    finally:
        os.close(fd)


async def _fetch_single(
    client: httpx2.AsyncClient,
    url: str,
    headers: dict[str, str],
    target: Path,
    progress: _Progress,
) -> None:
    async with client.stream("GET", url, headers=headers) as r:
        r.raise_for_status()
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            async for data in r.aiter_bytes(1024 * 1024):
                if await _cancelled(progress.state.id):
                    raise DownloadCancelled()
                await asyncio.to_thread(os.write, fd, data)
                progress.add(len(data))
                await progress.maybe_emit()
        finally:
            os.close(fd)


def _md5(path: Path) -> str:
    digest = hashlib.md5()  # noqa: S324  archive.org publishes MD5s
    with open(path, "rb") as f:
        while chunk := f.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _move_to_staging(src: Path, staged: Path) -> None:
    try:
        os.replace(src, staged)
    except OSError:
        shutil.copyfile(src, staged)
        src.unlink(missing_ok=True)


async def _place_in_library(state: DownloadState, downloaded: Path) -> str:
    """Move the file into the platform folder; returns its library-relative folder."""
    platform = db_platform_handler.get_platform(state.platform_id)
    if platform is None:
        raise DownloadFailed("The platform no longer exists")
    try:
        file_name = sanitize_upload_filename(state.file_name)
    except UploadRejectedException:
        file_name = fs_rom_handler._sanitize_filename(state.file_name)
    try:
        roms_path = fs_rom_handler.get_roms_upload_path(platform.fs_slug)
        location = fs_rom_handler.validate_path(f"{roms_path}/{file_name}")
    except ValueError as exc:
        raise DownloadFailed(str(exc)) from exc
    await fs_rom_handler.make_directory(roms_path)
    if location.exists():
        # Removed from RomM but not from disk: the scan brings the same file back.
        if location.stat().st_size == downloaded.stat().st_size:
            downloaded.unlink(missing_ok=True)
            return roms_path
        raise DownloadFailed(f"{file_name} is already in the library")

    staged = staging_path(location)
    await asyncio.to_thread(_move_to_staging, downloaded, staged)
    try:
        await commit_upload(
            UploadDestination(rom=None, rel_dir=roms_path, location=location), staged
        )
    except UploadConflictException as exc:
        raise DownloadFailed(str(exc)) from exc
    return roms_path


async def _queue_platform_scan(state: DownloadState) -> bool:
    from endpoints.sockets.scan import ScanPayload, queue_scan
    from handler.scan.sources import ScanType

    try:
        await queue_scan(
            ScanPayload(type=ScanType.QUICK, platforms=[state.platform_id]),
            started_by_user_id=state.user_id,
        )
        return True
    except Exception as exc:  # noqa: BLE001  a busy scanner must not fail the download
        log.warning(
            f"Could not queue a scan after downloading {state.file_name}: {exc}"
        )
        return False


async def _notify(state: DownloadState) -> None:
    from handler.notification_handler import notify
    from models.notification import NotificationLevel

    if state.status == DownloadStatus.DONE:
        body = (
            "Added to the library and a quick scan was queued."
            if state.scan_queued
            else "Added to the library. Run a quick scan to see it."
        )
        await notify(
            state.user_id,
            "rom_sources.download_done",
            NotificationLevel.SUCCESS,
            title=f"Downloaded {state.title}",
            body=body,
            link=f"/platform/{state.platform_id}",
            icon="mdi-download",
        )
    elif state.status == DownloadStatus.FAILED:
        await notify(
            state.user_id,
            "rom_sources.download_failed",
            NotificationLevel.ERROR,
            title=f"Download failed: {state.title}",
            body=state.error,
            icon="mdi-download-off",
        )


async def _download(state: DownloadState, target: Path) -> None:
    url = ia.download_url(state.item_id, state.path)
    async with ia.new_client() as client:
        if state.restricted:
            ia.apply_cookies(client, await ia.get_auth_cookies(client))
        headers: dict[str, str] = {}
        try:
            final_url, size, ranged = await _probe(client, url, headers)
        except PermissionError as exc:
            if not ia.has_login():
                raise DownloadFailed(
                    "archive.org only serves this file to logged-in accounts. Set"
                    " ROM_SOURCES_IA_EMAIL and ROM_SOURCES_IA_PASSWORD, or the"
                    " ROM_SOURCES_IA_LOGGED_IN_USER and _SIG session cookies."
                ) from exc
            ia.apply_cookies(client, await ia.get_auth_cookies(client, renew=True))
            try:
                final_url, size, ranged = await _probe(client, url, headers)
            except PermissionError as exc2:
                raise DownloadFailed(
                    "archive.org refused the download for this account"
                ) from exc2

        if size and state.size and size != state.size:
            log.warning(
                f"{state.file_name}: archive.org lists {state.size} bytes, serves {size}"
            )
        state.size = size or state.size
        progress = _Progress(state)
        if ranged and size > CHUNK_SIZE:
            await _fetch_ranged(client, final_url, headers, target, size, progress)
        else:
            await _fetch_single(client, final_url, headers, target, progress)
        await progress.maybe_emit(force=True)


async def run_download(download_id: str) -> None:
    """The RQ job: fetch, verify, place, scan and notify."""
    state = await get_state(download_id)
    if state is None or state.status != DownloadStatus.QUEUED:
        return
    work_dir = DOWNLOADS_TMP / state.id
    target = work_dir / "download.part"
    try:
        if await _cancelled(state.id):
            raise DownloadCancelled()
        work_dir.mkdir(parents=True, exist_ok=True)
        state.status = DownloadStatus.DOWNLOADING
        await save_state(state)
        await _download(state, target)

        if state.md5:
            state.status = DownloadStatus.VERIFYING
            await save_state(state)
            actual = await asyncio.to_thread(_md5, target)
            if actual.lower() != state.md5.lower():
                raise DownloadFailed("The file failed its MD5 check, please try again")

        state.status = DownloadStatus.MOVING
        await save_state(state)
        await _place_in_library(state, target)

        state.scan_queued = await _queue_platform_scan(state)
        state.status = DownloadStatus.DONE
    except DownloadCancelled:
        state.status = DownloadStatus.CANCELLED
    except DownloadFailed as exc:
        state.status, state.error = DownloadStatus.FAILED, str(exc)
    except Exception as exc:  # noqa: BLE001  any failure is reported to the user
        log.error(f"ROM source download {state.id} failed", exc_info=exc)
        state.status, state.error = DownloadStatus.FAILED, str(exc) or repr(exc)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        state.speed = 0
        await save_state(state)
        await _notify(state)
        log.info(f"ROM source download {state.file_name}: {state.status}")
