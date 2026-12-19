import copy
import json
from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load_fixture(name):
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


class FakeClient:
    """Offline stand-in for ``qobuz_dl.qopy.Client`` backed by fixtures."""

    def __init__(self, album_meta=None, track_meta=None):
        self.album_meta = album_meta
        self.track_meta = track_meta
        self.track_url = {
            "url": "https://example.invalid/audio",
            "sampling_rate": 96,
            "bit_depth": 24,
        }

    def get_album_meta(self, album_id):
        return copy.deepcopy(self.album_meta)

    def get_track_meta(self, track_id):
        return copy.deepcopy(self.track_meta)

    def get_track_url(self, track_id, fmt_id):
        return copy.deepcopy(self.track_url)


def _minimal_flac_bytes():
    """Return bytes for a minimal valid FLAC file (STREAMINFO only)."""
    packed = (44100 << 44) | ((2 - 1) << 41) | ((16 - 1) << 36) | 0
    streaminfo = b"".join(
        [
            (4096).to_bytes(2, "big"),
            (4096).to_bytes(2, "big"),
            (0).to_bytes(3, "big"),
            (0).to_bytes(3, "big"),
            packed.to_bytes(8, "big"),
            b"\x00" * 16,
        ]
    )
    block = bytes([0x80]) + (34).to_bytes(3, "big") + streaminfo
    return b"fLaC" + block


def _write_minimal_flac(path):
    path.write_bytes(_minimal_flac_bytes())
    return path


@pytest.fixture
def album_meta():
    return _load_fixture("album_meta.json")


@pytest.fixture
def track_meta():
    return _load_fixture("track_meta.json")


@pytest.fixture
def flac_bytes():
    return _minimal_flac_bytes()


@pytest.fixture
def fake_client(album_meta, track_meta):
    return FakeClient(album_meta, track_meta)


@pytest.fixture
def make_audio_file():
    """Return a factory that creates minimal FLAC or MP3 files for testing."""

    def _make(path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() == ".flac":
            return _write_minimal_flac(path)
        path.write_bytes(b"")
        return path

    return _make
