"""ROM sources: archive.org items per platform, searched by title and downloaded into the library."""

from collections import defaultdict
from typing import Annotated

from fastapi import HTTPException, Query, Request, status

from decorators.auth import protected_route
from endpoints.responses.base import BaseModel
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions
from handler.database import db_platform_handler, db_rom_handler
from handler.rom_sources import catalog, downloads
from handler.rom_sources import internet_archive as ia
from handler.rom_sources import sources as rom_sources
from models.platform import Platform
from utils.router import APIRouter

router = APIRouter(prefix="/rom-sources", tags=["rom-sources"])


class RomSourceSchema(BaseModel):
    id: str
    platform_fs_slug: str
    platform_id: int | None
    platform_name: str | None
    item_id: str
    file_filter: str
    archive: str
    url: str


class RomSourcesSchema(BaseModel):
    sources: list[RomSourceSchema]
    ia_login_configured: bool


class AddRomSourcePayload(BaseModel):
    platform_id: int
    link: str
    """An archive.org details or download link, or a bare item identifier.

    A download link to one zip in the item (`.../download/<item>/<set>.zip`)
    makes that zip's members the source's files."""
    file_filter: str = ""
    """Only files whose name matches this glob, e.g. `PLAYSTATION 2*`."""


class AddRomSourceResponse(BaseModel):
    source: RomSourceSchema
    file_count: int


class SourceResultSchema(BaseModel):
    source_id: str
    platform_id: int
    platform_name: str
    item_id: str
    path: str
    file_name: str
    title: str
    size: int
    restricted: bool
    regions: list[str]
    languages: list[str]
    tags: list[str]
    score: float
    in_library: bool


class SourceSearchSchema(BaseModel):
    results: list[SourceResultSchema]
    failed_sources: list[str]
    has_sources: bool


class StartDownloadPayload(BaseModel):
    source_id: str
    path: str


class DownloadSchema(BaseModel):
    id: str
    platform_id: int
    source_id: str
    item_id: str
    path: str
    file_name: str
    title: str
    size: int
    downloaded: int
    speed: int
    status: str
    error: str | None
    scan_queued: bool
    created_at: str


def _require_admin(request: Request) -> None:
    if not get_permissions(request).is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can manage ROM sources",
        )


def _platforms_by_slug() -> dict[str, Platform]:
    return {p.fs_slug: p for p in db_platform_handler.get_platforms()}


def _source_schema(
    source: rom_sources.RomSource, platforms: dict[str, Platform]
) -> RomSourceSchema:
    platform = platforms.get(source.platform_fs_slug)
    return RomSourceSchema(
        id=source.id,
        platform_fs_slug=source.platform_fs_slug,
        platform_id=platform.id if platform else None,
        platform_name=platform.name if platform else None,
        item_id=source.item_id,
        file_filter=source.file_filter,
        archive=source.archive,
        url=(
            ia.download_url(source.item_id, source.archive) + "/"
            if source.archive
            else f"https://archive.org/details/{source.item_id}"
        ),
    )


def _download_schema(state: downloads.DownloadState) -> DownloadSchema:
    return DownloadSchema(
        **{k: v for k, v in state.as_dict().items() if k in DownloadSchema.model_fields}
    )


@protected_route(router.get, "", [Scope.PLATFORMS_WRITE])
def get_rom_sources(request: Request) -> RomSourcesSchema:
    """List the configured ROM sources. Admins only."""
    _require_admin(request)
    platforms = _platforms_by_slug()
    return RomSourcesSchema(
        sources=[_source_schema(s, platforms) for s in rom_sources.list_sources()],
        ia_login_configured=ia.has_login(),
    )


@protected_route(
    router.post,
    "",
    [Scope.PLATFORMS_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The link names no archive.org item, archive.org has no such item, or no file in it matches the filter."
        },
        status.HTTP_404_NOT_FOUND: {"description": "No platform has this ID."},
    },
)
async def add_rom_source(
    request: Request, payload: AddRomSourcePayload
) -> AddRomSourceResponse:
    """Tie an archive.org item to a platform. Admins only."""
    _require_admin(request)
    platform = db_platform_handler.get_platform(payload.platform_id)
    if platform is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Platform not found"
        )
    try:
        item_id, archive = rom_sources.parse_source_link(payload.link)
        files = await ia.get_item_files(
            item_id, payload.file_filter.strip(), archive, refresh=True
        )
    except (rom_sources.InvalidSourceException, ia.InternetArchiveError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No game files in this item match the filter",
        )
    source = rom_sources.add_source(platform.fs_slug, payload.link, payload.file_filter)
    return AddRomSourceResponse(
        source=_source_schema(source, {platform.fs_slug: platform}),
        file_count=len(files),
    )


@protected_route(
    router.delete,
    "/{source_id}",
    [Scope.PLATFORMS_WRITE],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={status.HTTP_404_NOT_FOUND: {"description": "No source has this ID."}},
)
def delete_rom_source(request: Request, source_id: str) -> None:
    """Remove a ROM source. Admins only."""
    _require_admin(request)
    if not rom_sources.remove_source(source_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Source not found"
        )


@protected_route(router.get, "/available", [Scope.ROMS_WRITE])
def get_available_platforms(request: Request) -> list[int]:
    """The IDs of the platforms the caller can see that have at least one source."""
    permissions = get_permissions(request)
    slugs = {s.platform_fs_slug for s in rom_sources.list_sources()}
    return [
        p.id
        for slug, p in _platforms_by_slug().items()
        if slug in slugs and permissions.can_see_platform(p.id)
    ]


@protected_route(router.get, "/search", [Scope.ROMS_WRITE])
async def search_rom_sources(
    request: Request,
    q: Annotated[
        str,
        Query(min_length=2, max_length=200, description="The game title to look for."),
    ],
    platform_id: Annotated[
        int | None, Query(description="Only sources of this platform.")
    ] = None,
) -> SourceSearchSchema:
    """Search the ROM sources of the platforms the caller can see."""
    permissions = get_permissions(request)
    platforms = {
        slug: p
        for slug, p in _platforms_by_slug().items()
        if permissions.can_see_platform(p.id)
        and (platform_id is None or p.id == platform_id)
    }
    sources = [s for s in rom_sources.list_sources() if s.platform_fs_slug in platforms]
    found = await catalog.search_sources(q, sources)

    names_by_platform: dict[int, set[str]] = defaultdict(set)
    for r in found.results:
        names_by_platform[platforms[r.platform_fs_slug].id].add(r.file_name)
    in_library: set[tuple[int, str]] = set()
    for pid, names in names_by_platform.items():
        for rom in db_rom_handler.get_roms_by_fs_name(pid, names).values():
            in_library.add((pid, rom.fs_name))

    results = []
    for r in found.results:
        platform = platforms[r.platform_fs_slug]
        results.append(
            SourceResultSchema(
                source_id=r.source_id,
                platform_id=platform.id,
                platform_name=platform.name,
                item_id=r.item_id,
                path=r.path,
                file_name=r.file_name,
                title=r.title,
                size=r.size,
                restricted=r.restricted,
                regions=r.regions,
                languages=r.languages,
                tags=r.tags,
                score=r.score,
                in_library=(platform.id, r.file_name) in in_library,
            )
        )
    return SourceSearchSchema(
        results=results, failed_sources=found.failed_sources, has_sources=bool(sources)
    )


@protected_route(
    router.post,
    "/downloads",
    [Scope.ROMS_WRITE],
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The source no longer lists this file."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No source the caller can see has this ID."
        },
    },
)
async def start_rom_source_download(
    request: Request, payload: StartDownloadPayload
) -> DownloadSchema:
    """Queue a download of a source file into its platform's folder."""
    source = rom_sources.get_source(payload.source_id)
    platform = (
        db_platform_handler.get_platform_by_fs_slug(source.platform_fs_slug)
        if source
        else None
    )
    if (
        source is None
        or platform is None
        or not get_permissions(request).can_see_platform(platform.id)
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Source not found"
        )

    existing = await downloads.find_active_download(
        request.user.id, source.id, payload.path
    )
    if existing:
        return _download_schema(existing)
    try:
        file = await catalog.find_file(source, payload.path)
    except ia.InternetArchiveError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
        ) from exc
    if file is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The source no longer lists this file",
        )
    state = await downloads.start_download(
        user_id=request.user.id,
        platform_id=platform.id,
        source_id=source.id,
        item_id=source.item_id,
        file=file,
        title=catalog._title_of(file.name),
    )
    return _download_schema(state)


@protected_route(router.get, "/downloads", [Scope.ROMS_WRITE])
async def list_rom_source_downloads(request: Request) -> list[DownloadSchema]:
    """The caller's downloads from the last week, newest first."""
    return [
        _download_schema(s)
        for s in await downloads.list_user_downloads(request.user.id)
    ]


@protected_route(
    router.delete,
    "/downloads/{download_id}",
    [Scope.ROMS_WRITE],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "The caller has no download with this ID."
        }
    },
)
async def cancel_rom_source_download(request: Request, download_id: str) -> None:
    """Cancel one of the caller's queued or running downloads."""
    state = await downloads.get_state(download_id)
    if state is None or state.user_id != request.user.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Download not found"
        )
    if state.status in downloads.ACTIVE_STATUSES:
        await downloads.request_cancel(state)
