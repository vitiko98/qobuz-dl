import threading

import pytest

from qobuz_dl import core
from qobuz_dl.cli import qobuz_dl_args
from qobuz_dl.core import QobuzDL


def test_extract_qobuz_urls_finds_handled_links():
    text = (
        "Check https://play.qobuz.com/album/abc123 and "
        "https://www.qobuz.com/us-en/artist/2038380 plus "
        "https://open.qobuz.com/track/track99 "
        "https://play.qobuz.com/user/not-handled"
    )

    found = core._extract_qobuz_urls(text)

    assert [url for url, _ in found] == [
        "https://play.qobuz.com/album/abc123",
        "https://www.qobuz.com/us-en/artist/2038380",
        "https://open.qobuz.com/track/track99",
    ]


def test_extract_qobuz_urls_dedupes_and_trims_punctuation():
    text = (
        "(https://play.qobuz.com/album/abc123). "
        "https://www.qobuz.com/us-en/album/some-name/abc123 "
        "https://example.com/album/abc123"
    )

    found = core._extract_qobuz_urls(text)

    assert len(found) == 1
    assert found[0] == (
        "https://play.qobuz.com/album/abc123",
        ("album", "abc123"),
    )


def test_extract_qobuz_urls_without_text():
    assert core._extract_qobuz_urls("") == []
    assert core._extract_qobuz_urls(None) == []


def test_clip_mode_queues_links_during_download(tmp_path):
    first_url = "https://play.qobuz.com/album/first"
    queued_urls = [f"https://play.qobuz.com/album/item{i}" for i in range(5)]
    urls = [first_url] + queued_urls

    first_started = threading.Event()
    all_queued = threading.Event()
    release_first = threading.Event()
    finished = threading.Event()
    handled = []
    read_index = 0

    def fake_read():
        nonlocal read_index
        if read_index < len(urls):
            url = urls[read_index]
            read_index += 1
            if read_index == len(urls):
                all_queued.set()
            return url
        return urls[-1]

    def fake_handle(url):
        handled.append(url)
        if url == first_url:
            first_started.set()
            if not release_first.wait(timeout=5):
                raise RuntimeError("first download was not released")
        if len(handled) == len(urls):
            finished.set()

    qobuz = QobuzDL(directory=str(tmp_path))
    qobuz.handle_url = fake_handle
    stop_event = threading.Event()
    thread = threading.Thread(
        target=qobuz.clip_mode,
        kwargs={
            "read_clipboard": fake_read,
            "interval": 0.001,
            "stop_event": stop_event,
        },
        daemon=True,
    )
    thread.start()
    try:
        assert first_started.wait(timeout=2)
        assert all_queued.wait(timeout=2)
        assert handled == [first_url]
        release_first.set()
        assert finished.wait(timeout=5)
    finally:
        release_first.set()
        stop_event.set()
        thread.join(timeout=2)

    assert not thread.is_alive()
    assert handled == urls


def test_clip_mode_downloads_new_handled_links_once(tmp_path):
    album_url = "https://play.qobuz.com/album/abc123"
    playlist_url = "https://play.qobuz.com/playlist/list42"
    readings = [
        "",
        "just some text",
        f"Listen: {album_url}",
        f"Listen: {album_url}",
        "https://example.com/album/ignored",
        album_url,
        f"{playlist_url} and {album_url}",
    ]
    read_index = 0
    second_done = threading.Event()
    handled = []

    def fake_read():
        nonlocal read_index
        if read_index < len(readings):
            text = readings[read_index]
            read_index += 1
            return text
        return readings[-1]

    def fake_handle(url):
        handled.append(url)
        if len(handled) == 2:
            second_done.set()

    qobuz = QobuzDL(directory=str(tmp_path))
    qobuz.handle_url = fake_handle
    stop_event = threading.Event()
    thread = threading.Thread(
        target=qobuz.clip_mode,
        kwargs={
            "read_clipboard": fake_read,
            "interval": 0.001,
            "stop_event": stop_event,
        },
        daemon=True,
    )
    thread.start()
    try:
        assert second_done.wait(timeout=2)
    finally:
        stop_event.set()
        thread.join(timeout=2)

    assert not thread.is_alive()
    assert handled == [album_url, playlist_url]


def test_clip_mode_exits_on_keyboard_interrupt(tmp_path):
    album_url = "https://play.qobuz.com/album/interrupt"
    qobuz = QobuzDL(directory=str(tmp_path))

    def fake_handle(url):
        raise KeyboardInterrupt

    qobuz.handle_url = fake_handle

    with pytest.raises(KeyboardInterrupt):
        qobuz.clip_mode(
            read_clipboard=lambda: album_url,
            interval=0.001,
        )


def test_clip_command_arguments():
    args = qobuz_dl_args().parse_args(["clip"])

    assert args.command == "clip"
    assert args.directory == "Qobuz Downloads"
    assert args.quality == 6
    assert args.embed_art is False
