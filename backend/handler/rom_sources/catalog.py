"""Search the files of the configured ROM sources by game title."""

import asyncio
from dataclasses import dataclass, field
from typing import Final

from handler.filesystem import fs_rom_handler
from handler.metadata.base_handler import _normalize_search_term, jarowinkler
from handler.rom_sources.internet_archive import (
    IAFile,
    InternetArchiveError,
    get_item_files,
)
from handler.rom_sources.sources import RomSource
from logger.logger import log

MIN_SCORE = 0.82
MAX_RESULTS = 60
LISTING_CONCURRENCY = 16


@dataclass
class SourceResult:
    source_id: str
    platform_fs_slug: str
    item_id: str
    path: str
    file_name: str
    title: str
    size: int
    restricted: bool
    regions: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    score: float = 0.0


@dataclass
class CatalogSearch:
    results: list[SourceResult]
    failed_sources: list[str]
    """Ids of sources archive.org did not answer for."""


# Redump and No-Intro leave out the language tag when a release is only in its
# region's own language, so "(USA)" alone means English.
REGION_LANGUAGES: Final[dict[str, str]] = {
    "Australia": "English",
    "England": "English",
    "Europe": "English",
    "USA": "English",
    "World": "English",
    "Japan": "Japanese",
    "Korea": "Korean",
    "China": "Chinese",
    "Taiwan": "Chinese",
    "Hong Kong": "Chinese",
    "Germany": "German",
    "France": "French",
    "Spain": "Spanish",
    "Italy": "Italian",
    "Netherlands": "Dutch",
    "Holland": "Dutch",
    "Sweden": "Swedish",
    "Norway": "Norwegian",
    "Finland": "Finnish",
    "Greece": "Greek",
    "Russia": "Russian",
    "Brazil": "Portuguese",
}


def languages_of(regions: list[str], languages: list[str]) -> list[str]:
    """The tagged languages, or those implied by the regions when untagged."""
    if languages:
        return languages
    implied = (REGION_LANGUAGES.get(r) for r in regions)
    return list(dict.fromkeys(lang for lang in implied if lang))


def _title_of(file_name: str) -> str:
    return fs_rom_handler.get_file_name_with_no_tags(file_name).strip() or file_name


def score_title(query_norm: str, title: str) -> float:
    """How well a title answers a normalized query, from 0 to 1."""
    title_norm = _normalize_search_term(title)
    if not query_norm or not title_norm:
        return 0.0
    if query_norm == title_norm:
        return 1.0
    query_words = query_norm.split()
    title_words = title_norm.split()
    # Every query word starting a title word, in order or not, is a strong hit
    # ("zelda" -> "Legend of Zelda, The - Ocarina of Time").
    query_compact = query_norm.replace(" ", "")
    title_compact = title_norm.replace(" ", "")
    coverage = min(len(query_compact) / max(len(title_compact), 1), 1.0)
    if all(any(t.startswith(q) for t in title_words) for q in query_words):
        return 0.9 + 0.09 * coverage
    # Names written without spaces ("PingPongDiplomacy").
    if len(query_compact) >= 4 and query_compact in title_compact:
        return 0.85 + 0.09 * coverage
    return jarowinkler.similarity(query_norm, title_norm)


def _to_result(source: RomSource, f: IAFile, score: float) -> SourceResult:
    tags = fs_rom_handler.parse_tags(f.name)
    return SourceResult(
        source_id=source.id,
        platform_fs_slug=source.platform_fs_slug,
        item_id=source.item_id,
        path=f.path,
        file_name=f.name,
        title=_title_of(f.name),
        size=f.size,
        restricted=f.restricted,
        regions=tags.regions,
        languages=languages_of(tags.regions, tags.languages),
        tags=tags.other_tags,
        score=round(score, 4),
    )


async def search_sources(query: str, sources: list[RomSource]) -> CatalogSearch:
    """The best-matching files across `sources`, best first."""
    query_norm = _normalize_search_term(query)
    if not query_norm or not sources:
        return CatalogSearch(results=[], failed_sources=[])

    # Bounded so hundreds of sources don't exhaust the Redis connection pool.
    slots = asyncio.Semaphore(LISTING_CONCURRENCY)

    async def listing(source: RomSource) -> list[IAFile]:
        async with slots:
            return await get_item_files(
                source.item_id, source.file_filter, source.archive
            )

    listings = await asyncio.gather(
        *(listing(s) for s in sources), return_exceptions=True
    )

    results: list[SourceResult] = []
    failed: list[str] = []
    for source, listing in zip(sources, listings, strict=True):
        if isinstance(listing, BaseException):
            if not isinstance(listing, InternetArchiveError):
                log.error(f"ROM source {source.id} failed", exc_info=listing)
            failed.append(source.id)
            continue
        for f in listing:
            score = score_title(query_norm, _title_of(f.name))
            if score >= MIN_SCORE:
                results.append(_to_result(source, f, score))

    results.sort(key=lambda r: (-r.score, r.title.lower(), r.file_name))
    return CatalogSearch(results=results[:MAX_RESULTS], failed_sources=failed)


async def find_file(source: RomSource, path: str) -> IAFile | None:
    """The source's file at `path`, if the source still lists it."""
    for f in await get_item_files(source.item_id, source.file_filter, source.archive):
        if f.path == path:
            return f
    return None
