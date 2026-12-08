import pytest

from handler.rom_sources import sources
from handler.rom_sources.sources import InvalidSourceException, parse_item_id


@pytest.mark.parametrize(
    "link",
    [
        "some-item_1.0",
        "https://archive.org/details/some-item_1.0",
        "https://archive.org/details/some-item_1.0/",
        "https://archive.org/download/some-item_1.0",
        "https://archive.org/download/some-item_1.0/Game%20(USA).zip",
        "http://www.archive.org/metadata/some-item_1.0",
        "  https://archive.org/details/some-item_1.0?tab=collection  ",
    ],
)
def test_parse_item_id(link):
    assert parse_item_id(link) == "some-item_1.0"


@pytest.mark.parametrize(
    "link", ["", "https://example.com/details/x", "has space", "../escape"]
)
def test_parse_item_id_rejects(link):
    with pytest.raises(InvalidSourceException):
        parse_item_id(link)


def test_add_list_remove(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "ROM_SOURCES_FILE", str(tmp_path / "rom_sources.yml"))
    assert sources.list_sources() == []

    first = sources.add_source("ps2", "https://archive.org/details/pack", "*.iso")
    again = sources.add_source("ps2", "pack", "*.iso")
    other = sources.add_source("ps2", "pack")
    assert again.id == first.id
    assert other.id != first.id
    assert [s.id for s in sources.list_sources()] == [first.id, other.id]
    assert sources.get_source(first.id).file_filter == "*.iso"

    assert sources.remove_source(first.id)
    assert not sources.remove_source(first.id)
    assert [s.id for s in sources.list_sources()] == [other.id]


async def test_session_cookies_without_password(monkeypatch):
    from handler.rom_sources import internet_archive as ia

    session = {"logged-in-user": "me%40example.com", "logged-in-sig": "sig"}
    monkeypatch.setattr(ia, "IA_EMAIL", None)
    monkeypatch.setattr(ia, "IA_PASSWORD", None)
    monkeypatch.setattr(ia, "IA_SESSION_COOKIES", session)

    async def no_cache(_key):
        return None

    monkeypatch.setattr(ia.async_cache, "get", no_cache)
    assert ia.has_login()
    assert await ia.get_auth_cookies(None) == session
    assert await ia.get_auth_cookies(None, renew=True) == session


@pytest.mark.parametrize(
    "link,expected",
    [
        ("some-item", ("some-item", "")),
        ("https://archive.org/details/some-item", ("some-item", "")),
        (
            "https://archive.org/download/some-item/mnt/ROMS/GBA_2/GBA.zip",
            ("some-item", "mnt/ROMS/GBA_2/GBA.zip"),
        ),
        (
            "https://archive.org/download/some-item/No%20Intro%20Set.7z/",
            ("some-item", "No Intro Set.7z"),
        ),
        ("https://archive.org/download/some-item/Game.iso", ("some-item", "")),
    ],
)
def test_parse_source_link(link, expected):
    assert sources.parse_source_link(link) == expected


def test_archive_source_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "ROM_SOURCES_FILE", str(tmp_path / "s.yml"))
    monkeypatch.setattr(sources, "ROMM_USER_CONFIG_PATH", str(tmp_path))
    link = "https://archive.org/download/set-item/GBA.zip"
    whole = sources.add_source("gba", "set-item")
    inner = sources.add_source("gba", link)
    assert inner.id != whole.id
    assert inner.archive == "GBA.zip" and whole.archive == ""
    assert sources.add_source("gba", link).id == inner.id
    assert sources.get_source(inner.id).archive == "GBA.zip"
