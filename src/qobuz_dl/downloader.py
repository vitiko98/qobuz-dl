import hashlib
import logging
import os
import sys
from typing import Tuple
import json

import requests
from pathvalidate import sanitize_filename, sanitize_filepath
from tqdm import tqdm

import qobuz_dl.metadata as metadata
from qobuz_dl.color import OFF, GREEN, RED, YELLOW, CYAN
from qobuz_dl.exceptions import NonStreamable

QL_DOWNGRADE = "FormatRestrictedByFormatAvailability"
# used in case of error
DEFAULT_FORMATS = {
    "MP3": [
        "{artist} - {album} ({year}) [MP3]",
        "{tracknumber}. {tracktitle}",
    ],
    "Unknown": [
        "{artist} - {album}",
        "{tracknumber}. {tracktitle}",
    ],
}

DEFAULT_FOLDER = "{artist} - {album} ({year}) [{bit_depth}B-{sampling_rate}kHz]"
DEFAULT_TRACK = "{tracknumber}. {tracktitle}"

# Fallback filesystem limits for platforms where os.pathconf is unavailable.
DEFAULT_NAME_MAX = 255
DEFAULT_PATH_MAX = 4096
# Bytes spent on the "~" + hex digest suffix appended to truncated names.
TRUNCATION_MARKER = "~"
TRUNCATION_HASH_LENGTH = 8
# When reserving room for filenames, don't squeeze the directory name below this.
MIN_COMPONENT_BUDGET = 32

logger = logging.getLogger(__name__)


class Download:
    def __init__(
        self,
        client,
        item_id: str,
        path: str,
        quality: int,
        embed_art: bool = False,
        albums_only: bool = False,
        downgrade_quality: bool = False,
        cover_og_quality: bool = False,
        no_cover: bool = False,
        folder_format = None,
        track_format = None,
        booklet_only: bool = False
    ):
        self.client = client
        self.item_id = item_id
        self.path = path
        self.quality = quality
        self.albums_only = albums_only
        self.embed_art = embed_art
        self.downgrade_quality = downgrade_quality
        self.cover_og_quality = cover_og_quality
        self.no_cover = no_cover
        self.folder_format = folder_format or DEFAULT_FOLDER
        self.track_format = track_format or DEFAULT_TRACK
        self.booklet_only = booklet_only

    def download_id_by_type(self, track=True):
        if not track:
            self.download_release()
        else:
            self.download_track()

    def download_release(self):
        count = 0
        meta = self.client.get_album_meta(self.item_id)

        if not meta.get("streamable"):
            raise NonStreamable("This release is not streamable")

        if self.albums_only and (
            meta.get("release_type") != "album"
            or meta.get("artist").get("name") == "Various Artists"
        ):
            logger.info(f'{OFF}Ignoring Single/EP/VA: {meta.get("title", "n/a")}')
            return

        album_title = _get_title(meta)

        format_info = self._get_format(meta)
        file_format, quality_met, bit_depth, sampling_rate = format_info

        if not self.downgrade_quality and not quality_met:
            logger.info(
                f"{OFF}Skipping {album_title} as it doesn't meet quality requirement"
            )
            return

        logger.info(
            f"\n{YELLOW}Downloading: {album_title}\nQuality: {file_format}"
            f" ({bit_depth}/{sampling_rate})\n"
        )
        album_attr = self._get_album_attr(
            meta, album_title, file_format, bit_depth, sampling_rate
        )
        folder_format, track_format = _clean_format_str(
            self.folder_format, self.track_format, file_format
        )
        sanitized_title = sanitize_filepath(folder_format.format(**album_attr))
        dirn = _fit_relpath(self.path, sanitized_title)
        os.makedirs(dirn, exist_ok=True)

        if self.no_cover or self.booklet_only:
            logger.info(f"{OFF}Skipping cover")
        else:
            _get_extra(meta["image"]["large"], dirn, og_quality=self.cover_og_quality)

        if "goodies" in meta:
            try:
                _get_extra(meta["goodies"][0]["url"], dirn, "booklet.pdf")
            except:  # noqa
                pass

        if self.booklet_only:
            return

        media_numbers = [track["media_number"] for track in meta["tracks"]["items"]]
        is_multiple = True if len([*{*media_numbers}]) > 1 else False
        for track in meta["tracks"]["items"]:
            parse = self.client.get_track_url(track["id"], fmt_id=self.quality)
            if "sample" not in parse and parse["sampling_rate"]:
                is_mp3 = True if int(self.quality) == 5 else False
                self._download_and_tag(
                    dirn,
                    count,
                    parse,
                    track,
                    meta,
                    False,
                    is_mp3,
                    track["media_number"] if is_multiple else None,
                )
            else:
                logger.info(f"{OFF}Demo. Skipping")
            count = count + 1
        logger.info(f"{GREEN}Completed")

    def download_track(self):
        if self.booklet_only:
            return

        parse = self.client.get_track_url(self.item_id, self.quality)

        if "sample" not in parse and parse["sampling_rate"]:
            meta = self.client.get_track_meta(self.item_id)
            track_title = _get_title(meta)
            artist = _safe_get(meta, "performer", "name")
            logger.info(f"\n{YELLOW}Downloading: {artist} - {track_title}")
            format_info = self._get_format(meta, is_track_id=True, track_url_dict=parse)
            file_format, quality_met, bit_depth, sampling_rate = format_info

            folder_format, track_format = _clean_format_str(
                self.folder_format, self.track_format, str(bit_depth)
            )

            if not self.downgrade_quality and not quality_met:
                logger.info(
                    f"{OFF}Skipping {track_title} as it doesn't "
                    "meet quality requirement"
                )
                return
            track_attr = self._get_track_attr(
                meta, track_title, bit_depth, sampling_rate
            )
            sanitized_title = sanitize_filepath(folder_format.format(**track_attr))

            dirn = _fit_relpath(self.path, sanitized_title)
            os.makedirs(dirn, exist_ok=True)
            if self.no_cover:
                logger.info(f"{OFF}Skipping cover")
            else:
                _get_extra(
                    meta["album"]["image"]["large"],
                    dirn,
                    og_quality=self.cover_og_quality,
                )
            is_mp3 = True if int(self.quality) == 5 else False
            self._download_and_tag(
                dirn,
                1,
                parse,
                meta,
                meta,
                True,
                is_mp3,
                False,
            )
        else:
            logger.info(f"{OFF}Demo. Skipping")
        logger.info(f"{GREEN}Completed")

    def _download_and_tag(
        self,
        root_dir,
        tmp_count,
        track_url_dict,
        track_metadata,
        album_or_track_metadata,
        is_track,
        is_mp3,
        multiple=None,
    ):
        extension = ".mp3" if is_mp3 else ".flac"

        try:
            url = track_url_dict["url"]
        except KeyError:
            logger.info(f"{OFF}Track not available for download")
            return

        if multiple:
            root_dir = _fit_relpath(root_dir, f"Disc {multiple}")
            os.makedirs(root_dir, exist_ok=True)

        filename = os.path.join(root_dir, f".{tmp_count:02}.tmp")

        # Determine the filename
        track_title = track_metadata.get("title")
        artist = _safe_get(track_metadata, "performer", "name")
        filename_attr = self._get_filename_attr(artist, track_metadata, track_title)

        # track_format is a format string
        # e.g. '{tracknumber}. {artist} - {tracktitle}'
        formatted_path = sanitize_filename(self.track_format.format(**filename_attr))
        fitted_name = _fit_filename(root_dir, formatted_path, extension)
        final_file = os.path.join(root_dir, fitted_name)

        if os.path.isfile(final_file):
            logger.info(f"{OFF}{track_title} was already downloaded")
            return

        tqdm_download(url, filename, filename)
        tag_function = metadata.tag_mp3 if is_mp3 else metadata.tag_flac
        try:
            tag_function(
                filename,
                root_dir,
                final_file,
                track_metadata,
                album_or_track_metadata,
                is_track,
                self.embed_art,
            )
        except Exception as e:
            logger.error(f"{RED}Error tagging the file: {e}", exc_info=True)

    @staticmethod
    def _get_filename_attr(artist, track_metadata, track_title):
        return {
            "artist": artist,
            "albumartist": _safe_get(
                track_metadata, "album", "artist", "name", default=artist
            ),
            "bit_depth": track_metadata["maximum_bit_depth"],
            "sampling_rate": track_metadata["maximum_sampling_rate"],
            "tracktitle": track_title,
            "version": track_metadata.get("version"),
            "tracknumber": f"{track_metadata['track_number']:02}",
        }

    @staticmethod
    def _get_track_attr(meta, track_title, bit_depth, sampling_rate):
        return {
            "album": sanitize_filename(meta["album"]["title"]),
            "artist": sanitize_filename(meta["album"]["artist"]["name"]),
            "tracktitle": track_title,
            "year": meta["album"]["release_date_original"].split("-")[0],
            "bit_depth": bit_depth,
            "sampling_rate": sampling_rate,
        }

    @staticmethod
    def _get_album_attr(meta, album_title, file_format, bit_depth, sampling_rate):
        return {
            "artist": sanitize_filename(meta["artist"]["name"]),
            "album": sanitize_filename(album_title),
            "year": meta["release_date_original"].split("-")[0],
            "format": file_format,
            "bit_depth": bit_depth,
            "sampling_rate": sampling_rate,
        }

    def _get_format(self, item_dict, is_track_id=False, track_url_dict=None):
        quality_met = True
        if int(self.quality) == 5:
            return ("MP3", quality_met, None, None)
        track_dict = item_dict
        if not is_track_id:
            track_dict = item_dict["tracks"]["items"][0]

        try:
            new_track_dict = (
                self.client.get_track_url(track_dict["id"], fmt_id=self.quality)
                if not track_url_dict
                else track_url_dict
            )
            restrictions = new_track_dict.get("restrictions")
            if isinstance(restrictions, list):
                if any(
                    restriction.get("code") == QL_DOWNGRADE
                    for restriction in restrictions
                ):
                    quality_met = False

            return (
                "FLAC",
                quality_met,
                new_track_dict["bit_depth"],
                new_track_dict["sampling_rate"],
            )
        except (KeyError, requests.exceptions.HTTPError):
            return ("Unknown", quality_met, None, None)


def tqdm_download(url, fname, desc):
    r = requests.get(url, allow_redirects=True, stream=True)
    total = int(r.headers.get("content-length", 0))
    download_size = 0
    with open(fname, "wb") as file, tqdm(
        total=total,
        unit="iB",
        unit_scale=True,
        unit_divisor=1024,
        desc=desc,
        bar_format=CYAN + "{n_fmt}/{total_fmt} /// {desc}",
    ) as bar:
        for data in r.iter_content(chunk_size=1024):
            size = file.write(data)
            bar.update(size)
            download_size += size

    if total != download_size:
        # https://stackoverflow.com/questions/69919912/requests-iter-content-thinks-file-is-complete-but-its-not
        raise ConnectionError("File download was interrupted for " + fname)


def _get_description(item: dict, track_title, multiple=None):
    downloading_title = f"{track_title} "
    f'[{item["bit_depth"]}/{item["sampling_rate"]}]'
    if multiple:
        downloading_title = f"[Disc {multiple}] {downloading_title}"
    return downloading_title


def _get_title(item_dict):
    album_title = item_dict["title"]
    version = item_dict.get("version")
    if version:
        album_title = (
            f"{album_title} ({version})"
            if version.lower() not in album_title.lower()
            else album_title
        )
    return album_title


def _get_extra(item, dirn, extra="cover.jpg", og_quality=False):
    extra_file = os.path.join(dirn, extra)
    if os.path.isfile(extra_file):
        logger.info(f"{OFF}{extra} was already downloaded")
        return
    tqdm_download(
        item.replace("_600.", "_org.") if og_quality else item,
        extra_file,
        extra,
    )


def _clean_format_str(folder: str, track: str, file_format: str) -> Tuple[str, str]:
    """Cleans up the format strings, avoids errors
    with MP3 files.
    """
    final = []
    for i, fs in enumerate((folder, track)):
        if fs.endswith(".mp3"):
            fs = fs[:-4]
        elif fs.endswith(".flac"):
            fs = fs[:-5]
        fs = fs.strip()

        # default to pre-chosen string if format is invalid
        if file_format in ("MP3", "Unknown") and (
            "bit_depth" in fs or "sampling_rate" in fs
        ):
            default = DEFAULT_FORMATS[file_format][i]
            logger.error(
                f"{RED}invalid format string for format {file_format}"
                f". defaulting to {default}"
            )
            fs = default
        final.append(fs)

    return tuple(final)


def _safe_get(d: dict, *keys, default=None):
    """A replacement for chained `get()` statements on dicts:
    >>> d = {'foo': {'bar': 'baz'}}
    >>> _safe_get(d, 'baz')
    None
    >>> _safe_get(d, 'foo', 'bar')
    'baz'
    """
    curr = d
    res = default
    for key in keys:
        res = curr.get(key, default)
        if res == default or not hasattr(res, "__getitem__"):
            return res
        else:
            curr = res
    return res


def _fs_limits(path):
    """Return ``(NAME_MAX, PATH_MAX)`` in bytes for the filesystem at *path*."""
    name_max, path_max = DEFAULT_NAME_MAX, DEFAULT_PATH_MAX
    if not hasattr(os, "pathconf"):
        return name_max, path_max

    # os.pathconf() needs an existing path, so probe the nearest ancestor.
    probe = path
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent

    try:
        name_max = os.pathconf(probe, "PC_NAME_MAX") or name_max
        path_max = os.pathconf(probe, "PC_PATH_MAX") or path_max
    except (OSError, ValueError):
        pass
    return name_max, path_max


def _available_bytes(parent, reserve=0):
    """Bytes available for a new component under *parent*.

    Bounded both by the per-component limit and by the remaining full-path
    budget. ``PATH_MAX`` counts the terminating NUL, and the joined path adds
    one separator byte. *reserve* leaves room for content appended later
    (e.g. a file extension).
    """
    name_max, path_max = _fs_limits(parent)
    path_budget = path_max - 1 - len(os.fsencode(parent)) - 1 - reserve
    return min(name_max, path_budget)


def _truncate_name(name, budget):
    """Truncate *name* to at most *budget* filesystem-encoded bytes.

    Filesystem limits are counted in bytes, while Python strings are Unicode.
    Truncating by characters can still overflow (e.g. 255 accented characters
    are 257 UTF-8 bytes), and slicing bytes can split a multi-byte character,
    so decode while ignoring a partial trailing sequence.
    """
    if budget <= 0:
        return ""
    raw = os.fsencode(name)
    if len(raw) <= budget:
        return name
    encoding = sys.getfilesystemencoding() or "utf-8"
    truncated = raw[:budget].decode(encoding, errors="ignore")
    # Trailing spaces/dots are invalid or troublesome on some filesystems.
    return truncated.rstrip(" .")


def _fit_component(parent, name, reserve=0, fallback="untitled", limit=None):
    """Return *name* shortened until it fits under *parent*.

    When truncation is needed, a short hash of the full original name is
    appended so that two long names sharing a prefix don't collide. *limit*
    caps the component itself (e.g. leaving room for a file extension), while
    *reserve* only reserves path budget for later components.
    """
    available = _available_bytes(parent, reserve)
    if limit is not None:
        available = min(available, limit)
    if available <= 0:
        raise OSError(
            f"Cannot create a file or directory under {parent!r}: "
            "the path already uses the filesystem's maximum length"
        )

    original_size = len(os.fsencode(name))
    if original_size <= available:
        return name

    marker = ""
    marker_size = len(TRUNCATION_MARKER) + TRUNCATION_HASH_LENGTH
    if available > marker_size:
        digest = hashlib.sha1(os.fsencode(name)).hexdigest()
        marker = TRUNCATION_MARKER + digest[:TRUNCATION_HASH_LENGTH]

    fitted = _truncate_name(name, available - len(marker))
    if not fitted:
        fitted = _truncate_name(fallback, available - len(marker))
    if not fitted:
        marker = ""
        fitted = _truncate_name(fallback, available)

    fitted += marker
    logger.warning(
        f"{YELLOW}Name too long ({original_size} bytes, max {available}): "
        f"{name!r} -> {fitted!r}"
    )
    return fitted


def _fit_relpath(root, relpath):
    """Fit every component of *relpath* under *root*, returning a full path.

    Custom folder formats may contain path separators, so each new component
    is fitted individually. The last component keeps room for a filename.
    """
    components = []
    for part in relpath.split(os.sep):
        # On Windows both "\" and "/" may appear as separators.
        components.extend(part.split(os.altsep) if os.altsep else [part])
    components = [c for c in components if c not in ("", ".")]
    current = root
    name_max = _fs_limits(root)[0]
    for index, component in enumerate(components):
        reserve = 0
        if index == len(components) - 1:
            reserve = name_max
            if _available_bytes(current, reserve) < MIN_COMPONENT_BUDGET:
                reserve = 0
        fitted = _fit_component(current, component, reserve=reserve, fallback="album")
        current = os.path.join(current, fitted)
    return current


def _fit_filename(root_dir, stem, extension):
    """Fit a track filename (stem + extension) inside *root_dir*."""
    extension_size = len(os.fsencode(extension))
    fitted_stem = _fit_component(
        root_dir,
        stem,
        fallback="track",
        # The extension is part of the same path component, so it counts
        # against NAME_MAX as well as against the remaining path budget.
        limit=_available_bytes(root_dir) - extension_size,
    )
    return fitted_stem + extension
