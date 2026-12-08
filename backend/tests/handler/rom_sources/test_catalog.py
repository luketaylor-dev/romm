import pytest

from handler.metadata.base_handler import _normalize_search_term
from handler.rom_sources.catalog import MIN_SCORE, _title_of, languages_of, score_title
from handler.rom_sources.internet_archive import _is_game_file, _matches_filter


def score(query: str, file_name: str) -> float:
    return score_title(_normalize_search_term(query), _title_of(file_name))


def test_exact_title_scores_highest():
    exact = score("tetris", "Tetris (World) (Rev 1).zip")
    partial = score("tetris", "Tetris Attack (USA, Europe).zip")
    assert exact == 1.0
    assert MIN_SCORE <= partial < exact


@pytest.mark.parametrize(
    "query,file_name",
    [
        ("ping pong", "PingPongDiplomacy-gb-rom-v1.rar"),
        ("gran tur", "Gran Turismo 4 (USA).iso"),
        ("final fantasy x", "Final Fantasy X (USA).iso"),
    ],
)
def test_matches(query, file_name):
    assert score(query, file_name) >= MIN_SCORE


def test_unrelated_title_does_not_match():
    assert score("tetris", "Gran Turismo 4 (USA).iso") < MIN_SCORE


@pytest.mark.parametrize(
    "entry,expected",
    [
        ({"name": "Game (USA).zip", "source": "original"}, True),
        ({"name": "Game (USA).zip", "source": "derivative"}, False),
        ({"name": "history/files/Game.zip.~1~", "source": "original"}, False),
        ({"name": "item_meta.xml", "source": "original"}, False),
        ({"name": "cover.jpg", "source": "original"}, False),
    ],
)
def test_is_game_file(entry, expected):
    assert _is_game_file(entry) is expected


def test_matches_filter():
    assert _matches_filter("Sony - PlayStation 2/Game.iso", "")
    assert _matches_filter("Sony - PlayStation 2/Game.iso", "*.ISO")
    assert _matches_filter("Sony - PlayStation 2/Game.iso", "sony - playstation 2/*")
    assert not _matches_filter("Atari - 2600.zip", "Sony*")


@pytest.mark.parametrize(
    "regions,languages,expected",
    [
        (["Europe"], ["German", "Spanish"], ["German", "Spanish"]),
        (["USA"], [], ["English"]),
        (["USA", "Europe"], [], ["English"]),
        (["Japan", "USA"], [], ["Japanese", "English"]),
        (["Unknown"], [], []),
    ],
)
def test_languages_of(regions, languages, expected):
    assert languages_of(regions, languages) == expected


def test_parse_archive_listing():
    from handler.rom_sources.internet_archive import _parse_archive_listing

    page = (
        '<tr><td><a href="//archive.org/download/x/GBA.zip/GBA%2FA.zip">GBA/Pok&eacute;mon (USA).zip</a>'
        '<td><td>2024-03-18 05:05<td id="size">6976143</tr>\n'
        '<tr><td><a href="//archive.org/download/x/GBA.zip/GBA%2F">GBA/</a><td><td><td id="size">0</tr>\n'
        '<tr><td><a href="//archive.org/download/x/GBA.zip/readme.txt">readme.txt</a><td><td><td id="size">12</tr>\n'
    )
    assert _parse_archive_listing(page) == [
        {"member": "GBA/Pokémon (USA).zip", "size": 6976143}
    ]
