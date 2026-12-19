import os
import re

import pytest
from mutagen.flac import FLAC

from qobuz_dl.downloader import (
    Download,
    _fit_component,
    _fit_filename,
    _fit_relpath,
    _fs_limits,
    _truncate_name,
)

# 255 characters but 257 UTF-8 bytes: the name that triggered ENAMETOOLONG.
LONG_NAME = (
    "Grupo Fundo De Quintal - (2004) Nosso Fogo (Ao Vivo) [feat. Analimar "
    "Ventapane, Gordinho, Rixxa, Carlinhos 7 Cordas, Dirceu Leite, Henrique "
    "Cazes, Fernando Merlino, Jussara Lourenço, Pirulito, Marcos Esguleba, "
    "Patrícia Hora, Paulinho Barriga & Rildo Hora]"
)


def test_truncate_name_counts_bytes_not_characters():
    assert len(LONG_NAME) == 255
    assert len(os.fsencode(LONG_NAME)) > 255

    truncated = _truncate_name(LONG_NAME, 255)

    assert len(os.fsencode(truncated)) <= 255
    assert truncated.encode("utf-8")  # still valid UTF-8


def test_truncate_name_never_splits_multibyte_character():
    truncated = _truncate_name("á" * 200, 255)

    assert truncated == "á" * 127
    assert len(os.fsencode(truncated)) == 254


def test_truncate_name_strips_trailing_spaces_and_dots():
    assert _truncate_name("abc   ...", 6) == "abc"


def test_fit_component_leaves_short_names_alone(tmp_path):
    assert _fit_component(str(tmp_path), "short name") == "short name"


def test_fit_component_fits_name_max(tmp_path):
    name_max, _ = _fs_limits(str(tmp_path))

    fitted = _fit_component(str(tmp_path), LONG_NAME)

    assert len(os.fsencode(fitted)) <= name_max
    assert fitted.startswith("Grupo Fundo De Quintal")
    assert re.search(r"~[0-9a-f]{8}$", fitted)


def test_fit_component_disambiguates_long_names_sharing_a_prefix(tmp_path):
    a = _fit_component(str(tmp_path), "x" * 300 + "A")
    b = _fit_component(str(tmp_path), "x" * 300 + "B")

    assert a != b


def test_fit_filename_preserves_extension(tmp_path):
    name_max, _ = _fs_limits(str(tmp_path))

    filename = _fit_filename(str(tmp_path), "y" * 400, ".flac")

    assert filename.endswith(".flac")
    assert len(os.fsencode(filename)) <= name_max
    assert re.search(r"~[0-9a-f]{8}\.flac$", filename)


def test_fit_relpath_fits_each_component(tmp_path):
    root = str(tmp_path)
    full = _fit_relpath(root, os.path.join("artist", "z" * 400))

    components = os.path.relpath(full, root).split(os.sep)
    assert len(components) == 2
    assert all(len(os.fsencode(c)) <= 255 for c in components)


def test_fit_relpath_respects_path_max(tmp_path, monkeypatch):
    root = str(tmp_path)
    path_max = len(os.fsencode(root)) + 30
    monkeypatch.setattr(
        "qobuz_dl.downloader._fs_limits", lambda path: (255, path_max)
    )

    full = _fit_relpath(root, "a" * 400)

    assert len(os.fsencode(full)) <= path_max - 1


def test_fit_component_raises_when_no_path_budget_remains(tmp_path, monkeypatch):
    root = str(tmp_path)
    monkeypatch.setattr(
        "qobuz_dl.downloader._fs_limits",
        lambda path: (255, len(os.fsencode(root))),
    )

    with pytest.raises(OSError):
        _fit_component(root, "name")


def test_fitted_directory_and_filename_are_creatable(tmp_path):
    dirn = _fit_relpath(str(tmp_path), LONG_NAME)
    os.makedirs(dirn)

    filename = _fit_filename(dirn, LONG_NAME, ".flac")

    assert os.path.isdir(dirn)
    assert len(os.fsencode(filename)) <= 255


def test_download_release_from_fixture_without_network(
    tmp_path, album_meta, fake_client, flac_bytes, monkeypatch
):
    def fake_download(url, fname, desc):
        with open(fname, "wb") as audio_file:
            audio_file.write(flac_bytes)

    monkeypatch.setattr("qobuz_dl.downloader.tqdm_download", fake_download)
    download = Download(
        fake_client,
        "fixturealbum1",
        str(tmp_path),
        6,
        no_cover=True,
    )

    download.download_release()

    dirn = tmp_path / (
        "Grupo Fundo De Quintal - Nosso Fogo (Ao Vivo) (2004) [24B-96kHz]"
    )
    assert dirn.is_dir()
    assert sorted(path.name for path in dirn.iterdir()) == [
        "01. Nosso Fogo.flac",
        "02. O Samba Continua.flac",
        "03. Casa de Samba.flac",
    ]
    audio = FLAC(str(dirn / "01. Nosso Fogo.flac"))
    assert audio["ARTIST"][0] == "Grupo Fundo De Quintal, João Gilberto"
    assert audio["ALBUMARTIST"][0] == (
        "Grupo Fundo De Quintal, Arlindo Cruz, Patrícia Hora"
    )
