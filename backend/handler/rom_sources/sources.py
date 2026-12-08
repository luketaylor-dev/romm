"""ROM sources: archive.org items an admin ties to a platform, kept in their own YAML file."""

import os
import re
import threading
from dataclasses import asdict, dataclass
from urllib.parse import unquote
from uuid import uuid4

import yaml

from config.config_manager import ROMM_USER_CONFIG_PATH
from logger.logger import log

ROM_SOURCES_FILE = f"{ROMM_USER_CONFIG_PATH}/rom_sources.yml"

# archive.org identifiers: letters, digits, '.', '-', '_' (no slashes).
IA_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
IA_URL_PATTERN = re.compile(
    r"^https?://(?:www\.)?archive\.org/(?:details|download|metadata)/([^/?#]+)",
    re.IGNORECASE,
)
# A download link into one archive of an item: .../download/<item>/<path>.zip
IA_ARCHIVE_URL_PATTERN = re.compile(
    r"^https?://(?:www\.)?archive\.org/download/([^/?#]+)/([^?#]+?\.(?:zip|7z|rar))/?(?:[?#].*)?$",
    re.IGNORECASE,
)

_lock = threading.Lock()


class InvalidSourceException(ValueError):
    pass


@dataclass(frozen=True)
class RomSource:
    id: str
    platform_fs_slug: str
    item_id: str
    file_filter: str = ""
    """A glob on file names (case-insensitive), empty for every file."""
    archive: str = ""
    """Path of a zip/7z/rar in the item whose members are the games (a whole
    set packed in one file); empty when the item's own files are the games."""


def parse_item_id(link_or_id: str) -> str:
    """The archive.org identifier in a details/download link or a bare identifier.

    Raises:
        InvalidSourceException: when no identifier can be read from it.
    """
    value = link_or_id.strip()
    match = IA_URL_PATTERN.match(value)
    if match:
        value = match.group(1)
    if not IA_IDENTIFIER_PATTERN.match(value):
        raise InvalidSourceException(
            f"Not an archive.org item link or identifier: {link_or_id!r}"
        )
    return value


def parse_source_link(link_or_id: str) -> tuple[str, str]:
    """The item identifier and, for a link to one archive in it, that archive's path.

    Raises:
        InvalidSourceException: when no identifier can be read from it.
    """
    match = IA_ARCHIVE_URL_PATTERN.match(link_or_id.strip())
    if match:
        return parse_item_id(match.group(1)), unquote(match.group(2)).strip("/")
    return parse_item_id(link_or_id), ""


def _read() -> list[RomSource]:
    if not os.path.exists(ROM_SOURCES_FILE):
        return []
    try:
        with open(ROM_SOURCES_FILE, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError):
        log.error(f"Could not read {ROM_SOURCES_FILE}", exc_info=True)
        return []

    sources: list[RomSource] = []
    for entry in raw.get("internet_archive") or []:
        try:
            sources.append(
                RomSource(
                    id=str(entry["id"]),
                    platform_fs_slug=str(entry["platform"]),
                    item_id=parse_item_id(str(entry["item"])),
                    file_filter=str(entry.get("filter") or ""),
                    archive=str(entry.get("archive") or ""),
                )
            )
        except (KeyError, TypeError, InvalidSourceException):
            log.warning(f"Skipping invalid entry in {ROM_SOURCES_FILE}: {entry!r}")
    return sources


def _write(sources: list[RomSource]) -> None:
    data = {
        "internet_archive": [
            {
                "id": s.id,
                "platform": s.platform_fs_slug,
                "item": s.item_id,
                **({"archive": s.archive} if s.archive else {}),
                **({"filter": s.file_filter} if s.file_filter else {}),
            }
            for s in sources
        ]
    }
    os.makedirs(ROMM_USER_CONFIG_PATH, exist_ok=True)
    tmp = f"{ROM_SOURCES_FILE}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)
    os.replace(tmp, ROM_SOURCES_FILE)


def list_sources() -> list[RomSource]:
    with _lock:
        return _read()


def get_source(source_id: str) -> RomSource | None:
    return next((s for s in list_sources() if s.id == source_id), None)


def add_source(
    platform_fs_slug: str, link_or_id: str, file_filter: str = ""
) -> RomSource:
    """Add a source, or return the existing one with the same platform, item, archive and filter."""
    item_id, archive = parse_source_link(link_or_id)
    file_filter = file_filter.strip()
    with _lock:
        sources = _read()
        for s in sources:
            if (s.platform_fs_slug, s.item_id, s.archive, s.file_filter) == (
                platform_fs_slug,
                item_id,
                archive,
                file_filter,
            ):
                return s
        source = RomSource(
            id=uuid4().hex[:12],
            platform_fs_slug=platform_fs_slug,
            item_id=item_id,
            file_filter=file_filter,
            archive=archive,
        )
        _write([*sources, source])
        return source


def remove_source(source_id: str) -> bool:
    with _lock:
        sources = _read()
        kept = [s for s in sources if s.id != source_id]
        if len(kept) == len(sources):
            return False
        _write(kept)
        return True


def source_as_dict(source: RomSource) -> dict[str, str]:
    return asdict(source)
