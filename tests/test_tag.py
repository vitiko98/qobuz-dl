import copy
import logging
import os

import mutagen.id3 as id3
from mutagen.flac import FLAC

from qobuz_dl import downloader
from qobuz_dl.cli import qobuz_dl_args
from qobuz_dl.core import QobuzDL

ALBUM_URL = "https://play.qobuz.com/album/fixturealbum1"
EXPECTED_ALBUMARTIST = "Grupo Fundo De Quintal, Arlindo Cruz, Patrícia Hora"
EXPECTED_ARTISTS = [
    "Grupo Fundo De Quintal, João Gilberto",
    "Arlindo Cruz, Grupo Fundo de Quintal, Zeca Pagodinho",
    "Patrícia Hora, Ana Carolina",
]


def _track_filename(track, extension=".flac"):
    return f"{track['track_number']:02}. {track['title']}{extension}"


def _create_album_dir(
    tmp_path, album_meta, make_audio_file, extension=".flac"
):
    dirn = downloader.album_directory(album_meta, str(tmp_path))
    os.makedirs(dirn, exist_ok=True)
    for track in album_meta["tracks"]["items"]:
        make_audio_file(os.path.join(dirn, _track_filename(track, extension)))
    return dirn


def test_album_directory_matches_download_format(tmp_path, album_meta):
    derived = downloader.album_directory(album_meta, str(tmp_path))

    assert os.path.basename(derived) == (
        "Grupo Fundo De Quintal - Nosso Fogo (Ao Vivo) (2004) [24B-96kHz]"
    )


def test_album_directory_mp3_format(tmp_path, album_meta):
    derived = downloader.album_directory(album_meta, str(tmp_path), quality=5)

    assert os.path.basename(derived) == (
        "Grupo Fundo De Quintal - Nosso Fogo (Ao Vivo) (2004) [MP3]"
    )


def test_retag_album_tags_flac_files_in_place(
    tmp_path, album_meta, make_audio_file
):
    dirn = _create_album_dir(tmp_path, album_meta, make_audio_file)

    tagged, skipped = downloader.retag_album(album_meta, dirn)

    assert (tagged, skipped) == (3, 0)
    for track, expected_artist in zip(
        album_meta["tracks"]["items"], EXPECTED_ARTISTS, strict=True
    ):
        path = os.path.join(dirn, _track_filename(track))
        audio = FLAC(path)
        assert audio["TITLE"][0] == track["title"]
        assert audio["ARTIST"][0] == expected_artist
        assert audio["ALBUMARTIST"][0] == EXPECTED_ALBUMARTIST
        assert audio["ALBUM"][0] == "Nosso Fogo (Ao Vivo)"


def test_retag_album_tags_mp3_files_in_place(
    tmp_path, album_meta, make_audio_file
):
    dirn = _create_album_dir(
        tmp_path, album_meta, make_audio_file, extension=".mp3"
    )

    tagged, skipped = downloader.retag_album(album_meta, dirn)

    assert (tagged, skipped) == (3, 0)
    path = os.path.join(dirn, _track_filename(album_meta["tracks"]["items"][0], ".mp3"))
    audio = id3.ID3(path)
    assert audio["TPE1"].text[0] == EXPECTED_ARTISTS[0]
    assert audio["TPE2"].text[0] == EXPECTED_ALBUMARTIST


def test_retag_album_falls_back_to_track_number_prefix(
    tmp_path, album_meta, make_audio_file
):
    dirn = downloader.album_directory(album_meta, str(tmp_path))
    os.makedirs(dirn)
    make_audio_file(os.path.join(dirn, "01. Completely Different.flac"))
    make_audio_file(os.path.join(dirn, "02 Another Name.flac"))
    make_audio_file(os.path.join(dirn, "03 - Third.flac"))

    tagged, skipped = downloader.retag_album(album_meta, dirn)

    assert (tagged, skipped) == (3, 0)
    audio = FLAC(os.path.join(dirn, "02 Another Name.flac"))
    assert audio["TITLE"][0] == "O Samba Continua"


def test_retag_album_skips_missing_tracks(tmp_path, album_meta, make_audio_file):
    dirn = downloader.album_directory(album_meta, str(tmp_path))
    os.makedirs(dirn)
    track = album_meta["tracks"]["items"][0]
    make_audio_file(os.path.join(dirn, _track_filename(track)))

    tagged, skipped = downloader.retag_album(album_meta, dirn)

    assert (tagged, skipped) == (1, 2)


def test_retag_album_multi_disc(tmp_path, album_meta, make_audio_file):
    meta = copy.deepcopy(album_meta)
    meta["media_count"] = 2
    meta["tracks"]["items"][2]["media_number"] = 2
    dirn = downloader.album_directory(meta, str(tmp_path))
    for track in meta["tracks"]["items"]:
        disc_dir = os.path.join(dirn, f"Disc {track['media_number']}")
        make_audio_file(os.path.join(disc_dir, _track_filename(track)))

    tagged, skipped = downloader.retag_album(meta, dirn)

    assert (tagged, skipped) == (3, 0)
    audio = FLAC(
        os.path.join(dirn, "Disc 2", _track_filename(meta["tracks"]["items"][2]))
    )
    assert audio["DISCNUMBER"][0] == "2"
    assert audio["ALBUMARTIST"][0] == EXPECTED_ALBUMARTIST


def test_qobuzdl_tag_album_derives_directory(
    tmp_path, album_meta, fake_client, make_audio_file, caplog
):
    dirn = _create_album_dir(tmp_path, album_meta, make_audio_file)
    qobuz = QobuzDL(
        directory=str(tmp_path),
        quality=6,
        folder_format=downloader.DEFAULT_FOLDER,
        track_format=downloader.DEFAULT_TRACK,
    )
    qobuz.client = fake_client

    with caplog.at_level(logging.INFO):
        qobuz.tag_album(ALBUM_URL)

    assert "Re-tagged 3 track(s)" in caplog.text
    audio = FLAC(
        os.path.join(dirn, _track_filename(album_meta["tracks"]["items"][0]))
    )
    assert audio["ARTIST"][0] == EXPECTED_ARTISTS[0]


def test_qobuzdl_tag_album_uses_explicit_directory(
    tmp_path, album_meta, fake_client, make_audio_file, caplog
):
    custom = tmp_path / "moved folder"
    custom.mkdir()
    for track in album_meta["tracks"]["items"]:
        make_audio_file(custom / _track_filename(track))
    qobuz = QobuzDL(directory=str(tmp_path))
    qobuz.client = fake_client

    with caplog.at_level(logging.INFO):
        qobuz.tag_album(ALBUM_URL, str(custom))

    assert "Re-tagged 3 track(s)" in caplog.text
    audio = FLAC(custom / _track_filename(album_meta["tracks"]["items"][0]))
    assert audio["ALBUMARTIST"][0] == EXPECTED_ALBUMARTIST


def test_qobuzdl_tag_album_rejects_non_album_urls(tmp_path, fake_client, caplog):
    qobuz = QobuzDL(directory=str(tmp_path))
    qobuz.client = fake_client

    with caplog.at_level(logging.INFO):
        qobuz.tag_album("https://play.qobuz.com/track/12345")
        qobuz.tag_album("not a url")

    assert "Invalid album url" in caplog.text
    assert "Invalid url" in caplog.text


def test_tag_command_arguments():
    args = qobuz_dl_args().parse_args(["tag", ALBUM_URL])

    assert args.command == "tag"
    assert args.URL == ALBUM_URL
    assert args.ALBUM_DIRECTORY is None
    assert args.directory == "Qobuz Downloads"
    assert args.quality == 6
    assert args.embed_art is False
    assert args.folder_format is None
    assert args.track_format is None


def test_tag_command_arguments_with_override_and_options():
    args = qobuz_dl_args().parse_args(
        [
            "tag",
            ALBUM_URL,
            "/some/album dir",
            "-e",
            "-ff",
            "{artist} - {album}",
            "-tf",
            "{tracknumber}",
        ]
    )

    assert args.ALBUM_DIRECTORY == "/some/album dir"
    assert args.embed_art is True
    assert args.folder_format == "{artist} - {album}"
    assert args.track_format == "{tracknumber}"
