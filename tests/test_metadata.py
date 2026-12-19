import mutagen.id3 as id3
from mutagen.flac import FLAC

from qobuz_dl import downloader


def test_credit_key_folds_accents_case_and_whitespace():
    assert downloader._credit_key("João Gilberto") == "joao gilberto"
    assert downloader._credit_key("JOAO GILBERTO") == downloader._credit_key(
        "João  Gilberto"
    )
    assert downloader._credit_key("Patrícia Hora") == downloader._credit_key(
        "PATRICIA HORA"
    )


def test_parse_performers_handles_missing_or_empty_data():
    assert downloader._parse_performers({}) == []
    assert downloader._parse_performers({"performers": None}) == []
    assert downloader._parse_performers({"performers": ""}) == []
    assert downloader._parse_performers(
        {"performers": "A, MainArtist - B, FeaturedArtist, Composer"}
    ) == [("A", ["MainArtist"]), ("B", ["FeaturedArtist", "Composer"])]


def test_dedupe_credits_keeps_first_spelling():
    assert downloader._dedupe_credits(
        ["João Gilberto", "Joao Gilberto", "JOAO GILBERTO", "Ana Carolina"]
    ) == ["João Gilberto", "Ana Carolina"]


def test_get_artists_dedupes_normalized_credits(album_meta):
    items = album_meta["tracks"]["items"]
    assert downloader._get_artists(items[0], album_meta, False) == (
        "Grupo Fundo De Quintal, João Gilberto"
    )
    assert downloader._get_artists(items[1], album_meta, False) == (
        "Arlindo Cruz, Grupo Fundo de Quintal, Zeca Pagodinho"
    )
    assert downloader._get_artists(items[2], album_meta, False) == (
        "Patrícia Hora, Ana Carolina"
    )


def test_get_artists_falls_back_to_album_artist(track_meta):
    track = dict(track_meta)
    track["performer"] = None
    track["performers"] = ""
    assert downloader._get_artists(track, track, True) == "Grupo Fundo De Quintal"


def test_get_composers_dedupes_normalized_credits(album_meta):
    items = album_meta["tracks"]["items"]
    assert downloader._get_composers(items[0], album_meta, False) == (
        "Antônio Carlos Jobim, Tom Jobim"
    )
    assert downloader._get_composers(items[1], album_meta, False) == "Arlindo Cruz"
    assert downloader._get_composers(items[2], album_meta, False) == (
        "Antônio Carlos Jobim"
    )


def test_get_album_artists_includes_all_main_artists(album_meta, track_meta):
    expected = "Grupo Fundo De Quintal, Arlindo Cruz, Patrícia Hora"
    for track in album_meta["tracks"]["items"]:
        assert downloader._get_album_artists(track, album_meta, False) == expected
    assert downloader._get_album_artists(track_meta, track_meta, True) == (
        "Grupo Fundo De Quintal"
    )


def test_tag_flac_album_metadata(tmp_path, album_meta, make_audio_file):
    track = album_meta["tracks"]["items"][0]
    path = make_audio_file(tmp_path / "01. Nosso Fogo.flac")

    downloader.tag_flac(
        str(path), str(tmp_path), str(path), track, album_meta, is_track=False
    )

    audio = FLAC(str(path))
    assert audio["TITLE"][0] == "Nosso Fogo"
    assert audio["ARTIST"][0] == "Grupo Fundo De Quintal, João Gilberto"
    assert audio["ALBUMARTIST"][0] == (
        "Grupo Fundo De Quintal, Arlindo Cruz, Patrícia Hora"
    )
    assert audio["COMPOSER"][0] == "Antônio Carlos Jobim, Tom Jobim"
    assert audio["ALBUM"][0] == "Nosso Fogo (Ao Vivo)"
    assert audio["DATE"][0] == "2004"
    assert audio["TRACKNUMBER"][0] == "1"
    assert audio["TRACKTOTAL"][0] == "3"
    assert audio["GENRE"][0] == "Samba, Pagode"
    assert audio["LABEL"][0] == "Fixtures Records"


def test_tag_flac_track_metadata(tmp_path, track_meta, make_audio_file):
    path = make_audio_file(tmp_path / "Nosso Fogo.flac")

    downloader.tag_flac(
        str(path), str(tmp_path), str(path), track_meta, track_meta, is_track=True
    )

    audio = FLAC(str(path))
    assert audio["ARTIST"][0] == "Grupo Fundo De Quintal, João Gilberto"
    assert audio["ALBUMARTIST"][0] == "Grupo Fundo De Quintal"
    assert audio["COMPOSER"][0] == "Antônio Carlos Jobim, Tom Jobim"
    assert audio["ALBUM"][0] == "Nosso Fogo (Ao Vivo)"
    assert audio["TRACKTOTAL"][0] == "3"


def test_tag_mp3_album_metadata(tmp_path, album_meta, make_audio_file):
    track = album_meta["tracks"]["items"][1]
    path = make_audio_file(tmp_path / "02. O Samba Continua.mp3")

    downloader.tag_mp3(
        str(path), str(tmp_path), str(path), track, album_meta, is_track=False
    )

    audio = id3.ID3(str(path))
    assert audio["TIT2"].text[0] == "O Samba Continua"
    assert audio["TPE1"].text[0] == (
        "Arlindo Cruz, Grupo Fundo de Quintal, Zeca Pagodinho"
    )
    assert audio["TPE2"].text[0] == (
        "Grupo Fundo De Quintal, Arlindo Cruz, Patrícia Hora"
    )
    assert audio["TCOM"].text[0] == "Arlindo Cruz"
    assert audio["TALB"].text[0] == "Nosso Fogo (Ao Vivo)"
    assert str(audio["TDRC"].text[0]) == "2004"
