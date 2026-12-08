"""archive.org access: item file lists and an optional login for logged-in-only items."""

import asyncio
import fnmatch
import html
import json
import os
import re
import weakref
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote

import httpx2

from handler.redis_handler import async_cache
from logger.logger import log

IA_EMAIL: Final[str | None] = os.environ.get("ROM_SOURCES_IA_EMAIL") or None
IA_PASSWORD: Final[str | None] = os.environ.get("ROM_SOURCES_IA_PASSWORD") or None
# Session cookies from an existing login (the `ia` CLI keeps them in ia.ini),
# for when the password isn't to be stored.
IA_SESSION_COOKIES: Final[dict[str, str]] = {
    name: value
    for name, value in (
        ("logged-in-user", os.environ.get("ROM_SOURCES_IA_LOGGED_IN_USER", "")),
        ("logged-in-sig", os.environ.get("ROM_SOURCES_IA_LOGGED_IN_SIG", "")),
    )
    if value
}

IA_METADATA_URL: Final = "https://archive.org/metadata/{item_id}"
IA_DOWNLOAD_URL: Final = "https://archive.org/download/{item_id}/{path}"
IA_LOGIN_URL: Final = "https://archive.org/services/xauthn/?op=login"

COOKIE_CACHE_KEY: Final = "rom_sources:ia:cookies"
COOKIE_CACHE_TTL: Final = 7 * 24 * 3600
METADATA_CACHE_KEY: Final = "rom_sources:ia:files:{item_id}"
ARCHIVE_CACHE_KEY: Final = "rom_sources:ia:archive:{item_id}:{archive}"
# Item file lists rarely change, and a search reads every source's list.
METADATA_CACHE_TTL: Final = 7 * 24 * 3600
# Caps the requests one search makes to archive.org when many lists are cold.
# One per event loop: RQ jobs each run their own loop.
_metadata_fetches: (
    "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]"
) = weakref.WeakKeyDictionary()


def _fetch_slot() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    return _metadata_fetches.setdefault(loop, asyncio.Semaphore(6))


HTTP_TIMEOUT: Final = httpx2.Timeout(30.0, connect=15.0)
USER_AGENT: Final = "RomM-ROM-sources"

# Files archive.org adds to every item, never games.
_IA_HOUSEKEEPING_SUFFIXES: Final = (
    "_meta.xml",
    "_files.xml",
    "_meta.sqlite",
    "_reviews.xml",
    "_archive.torrent",
    ".torrent",
    "__ia_thumb.jpg",
)
_NON_GAME_EXTENSIONS: Final = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".txt",
    ".nfo",
    ".xml",
    ".json",
    ".dat",
)


class InternetArchiveError(Exception):
    pass


@dataclass(frozen=True)
class IAFile:
    path: str
    """The file's path inside the item, as archive.org names it."""
    size: int
    md5: str | None
    restricted: bool
    """Only a logged-in archive.org account can download it."""

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


def _has_password() -> bool:
    return bool(IA_EMAIL and IA_PASSWORD)


def has_login() -> bool:
    return _has_password() or len(IA_SESSION_COOKIES) == 2


def new_client() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        timeout=HTTP_TIMEOUT,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    )


def download_url(item_id: str, path: str) -> str:
    return IA_DOWNLOAD_URL.format(item_id=item_id, path=quote(path))


# One row of archive.org's listing of a zip's members (download/<item>/<zip>/).
_ARCHIVE_ROW: Final = re.compile(
    r'<tr><td><a href="[^"]*">([^<]+)</a>.*?<td id="size">(\d+)</tr>'
)


def _parse_archive_listing(page: str) -> list[dict[str, Any]]:
    files = []
    for name, size in _ARCHIVE_ROW.findall(page):
        member = html.unescape(name)
        if member.endswith("/") or member.lower().endswith(_NON_GAME_EXTENSIONS):
            continue
        files.append({"member": member, "size": int(size)})
    return files


def _is_game_file(entry: dict[str, Any]) -> bool:
    name = str(entry.get("name", ""))
    lower = name.lower()
    if entry.get("source") != "original" or not name:
        return False
    # Earlier versions of replaced files.
    if lower.startswith("history/"):
        return False
    if lower.endswith(_IA_HOUSEKEEPING_SUFFIXES) or lower.endswith(
        _NON_GAME_EXTENSIONS
    ):
        return False
    return True


def _matches_filter(path: str, file_filter: str) -> bool:
    if not file_filter:
        return True
    name = path.rsplit("/", 1)[-1].lower()
    return fnmatch.fnmatch(name, file_filter.lower()) or fnmatch.fnmatch(
        path.lower(), file_filter.lower()
    )


async def _get_archive_members(
    item_id: str, archive: str, *, refresh: bool
) -> list[dict[str, Any]]:
    """The members of one zip/7z/rar in the item, as IAFile fields."""
    key = ARCHIVE_CACHE_KEY.format(item_id=item_id, archive=archive)
    cached = None if refresh else await async_cache.get(key)
    if cached:
        return json.loads(cached)
    async with _fetch_slot(), new_client() as client:
        try:
            response = await client.get(download_url(item_id, archive) + "/")
            response.raise_for_status()
        except httpx2.HTTPError as exc:
            raise InternetArchiveError(
                f"archive.org did not list {archive} in item {item_id}: {exc}"
            ) from exc
    members = _parse_archive_listing(response.text)
    if not members:
        raise InternetArchiveError(
            f"archive.org lists no files in {archive} of item {item_id}"
        )
    # archive.org serves a member at <archive>/<member>; it publishes no MD5 for it.
    raw_files = [
        {
            "path": f"{archive}/{m['member']}",
            "size": m["size"],
            "md5": None,
            "restricted": False,
        }
        for m in members
    ]
    await async_cache.set(key, json.dumps(raw_files), ex=METADATA_CACHE_TTL)
    return raw_files


async def get_item_files(
    item_id: str,
    file_filter: str = "",
    archive: str = "",
    *,
    refresh: bool = False,
) -> list[IAFile]:
    """The item's game files that match the filter, from a 7 day cache.

    With `archive`, the game files are the members of that zip in the item.

    Raises:
        InternetArchiveError: archive.org did not return the item.
    """
    if archive:
        raw = await _get_archive_members(item_id, archive, refresh=refresh)
        return [IAFile(**f) for f in raw if _matches_filter(f["path"], file_filter)]

    key = METADATA_CACHE_KEY.format(item_id=item_id)
    cached = None if refresh else await async_cache.get(key)
    if cached:
        raw_files = json.loads(cached)
    else:
        async with _fetch_slot(), new_client() as client:
            try:
                response = await client.get(IA_METADATA_URL.format(item_id=item_id))
                response.raise_for_status()
                data = response.json()
            except (httpx2.HTTPError, ValueError) as exc:
                raise InternetArchiveError(
                    f"archive.org did not return item {item_id}: {exc}"
                ) from exc
        if not data or "files" not in data:
            raise InternetArchiveError(f"archive.org has no item named {item_id}")
        metadata = data.get("metadata") or {}
        item_restricted = (
            str(metadata.get("access-restricted-item", "")).lower() == "true"
        )
        raw_files = [
            {
                "path": f["name"],
                "size": int(f.get("size") or 0),
                "md5": f.get("md5"),
                "restricted": item_restricted
                or str(f.get("private", "")).lower() == "true",
            }
            for f in data["files"]
            if _is_game_file(f)
        ]
        await async_cache.set(key, json.dumps(raw_files), ex=METADATA_CACHE_TTL)

    return [IAFile(**f) for f in raw_files if _matches_filter(f["path"], file_filter)]


async def _login(client: httpx2.AsyncClient) -> dict[str, str]:
    response = await client.post(
        IA_LOGIN_URL, data={"email": IA_EMAIL, "password": IA_PASSWORD}
    )
    try:
        body = response.json()
    except ValueError:
        body = {}
    cookies = (body.get("values") or {}).get("cookies") or {}
    if not body.get("success") or not cookies.get("logged-in-user"):
        raise InternetArchiveError(
            "archive.org rejected the login in ROM_SOURCES_IA_EMAIL / ROM_SOURCES_IA_PASSWORD"
        )
    # The values come URL-encoded with cookie attributes appended.
    return {
        k: str(v).split(";", 1)[0]
        for k, v in cookies.items()
        if k in ("logged-in-user", "logged-in-sig")
    }


async def get_auth_cookies(
    client: httpx2.AsyncClient, *, renew: bool = False
) -> dict[str, str]:
    """Session cookies for the configured account, empty when none is set."""
    if not has_login():
        return {}
    if not renew:
        cached = await async_cache.get(COOKIE_CACHE_KEY)
        if cached:
            return json.loads(cached)
    if not _has_password():
        return dict(IA_SESSION_COOKIES)
    if IA_SESSION_COOKIES and not renew:
        return dict(IA_SESSION_COOKIES)
    cookies = await _login(client)
    await async_cache.set(COOKIE_CACHE_KEY, json.dumps(cookies), ex=COOKIE_CACHE_TTL)
    log.info("Logged in to archive.org for ROM sources")
    return cookies


def apply_cookies(client: httpx2.AsyncClient, cookies: dict[str, str]) -> None:
    """Scope the cookies to every archive.org host: downloads redirect to
    storage nodes (dnXXXX.*.archive.org), and a Cookie header set by hand is
    dropped on redirect."""
    for name, value in cookies.items():
        client.cookies.set(name, value, domain=".archive.org")
