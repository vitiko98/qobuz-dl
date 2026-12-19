import hashlib
import logging
import os
import re
import sys
import unicodedata
from typing import Tuple

import mutagen.id3 as id3
import requests
from mutagen.flac import FLAC, Picture
from mutagen.id3 import ID3NoHeaderError
from pathvalidate import sanitize_filename, sanitize_filepath
from tqdm import tqdm

from qobuz_dl import CYAN, GREEN, OFF, RED, YELLOW, NonStreamable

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

# unicode symbols
COPYRIGHT, PHON_COPYRIGHT = "\u2117", "\u00a9"
# if a metadata block exceeds this, mutagen will raise error
# and the file won't be tagged
FLAC_MAX_BLOCKSIZE = 16777215

ID3_LEGEND = {
    "album": id3.TALB,
    "albumartist": id3.TPE2,
    "artist": id3.TPE1,
    "comment": id3.COMM,
    "composer": id3.TCOM,
    "copyright": id3.TCOP,
    "date": id3.TDAT,
    "genre": id3.TCON,
    "isrc": id3.TSRC,
    "label": id3.TPUB,
    "performer": id3.TOPE,
    "title": id3.TIT2,
    "year": id3.TYER,
}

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
        tag_function = tag_mp3 if is_mp3 else tag_flac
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


def _get_title(item_dict, include_work=False):
    title = item_dict["title"]
    version = item_dict.get("version")
    if version and version.lower() not in title.lower():
        title = f"{title} ({version})"
    # for classical works
    if include_work and item_dict.get("work"):
        title = f"{item_dict['work']}: {title}"
    return title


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


def album_directory(meta, base_path, folder_format=DEFAULT_FOLDER, quality=6):
    """Return the album directory for *meta* under *base_path*.

    Mirrors the naming used by ``Download.download_release``.
    """
    album_title = _get_title(meta)
    try:
        quality = int(quality)
    except (TypeError, ValueError):
        quality = 6

    if quality == 5:
        file_format, bit_depth, sampling_rate = "MP3", None, None
    elif meta.get("maximum_bit_depth") and meta.get("maximum_sampling_rate"):
        file_format = "FLAC"
        bit_depth = meta["maximum_bit_depth"]
        sampling_rate = meta["maximum_sampling_rate"]
    else:
        file_format, bit_depth, sampling_rate = "Unknown", None, None

    album_attr = Download._get_album_attr(
        meta, album_title, file_format, bit_depth, sampling_rate
    )
    folder_format = _clean_format_str(folder_format, DEFAULT_TRACK, file_format)[0]
    sanitized_title = sanitize_filepath(folder_format.format(**album_attr))
    return _fit_relpath(base_path, sanitized_title)


def _detect_file_format(directory):
    extensions = set()
    for _, _, filenames in os.walk(directory):
        for name in filenames:
            extensions.add(os.path.splitext(name)[1].lower())
    if ".flac" in extensions:
        return "FLAC"
    if ".mp3" in extensions:
        return "MP3"
    return "Unknown"


def _find_track_file(directory, track, track_format, used):
    """Find the audio file for *track* in *directory*.

    Prefers the exact filename implied by *track_format* (with the same
    truncation fitting as downloads), then falls back to the single audio
    file whose name starts with the track number.
    """
    track_title = track.get("title")
    artist = _safe_get(track, "performer", "name")
    filename_attr = Download._get_filename_attr(artist, track, track_title)
    formatted_path = sanitize_filename(track_format.format(**filename_attr))

    for extension in (".flac", ".mp3"):
        candidate = os.path.join(
            directory, _fit_filename(directory, formatted_path, extension)
        )
        if os.path.isfile(candidate) and candidate not in used:
            return candidate

    number = track.get("track_number")
    if number is None:
        return None
    pattern = re.compile(rf"^0?{number}(?!\d)")
    matches = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        names = []
    for name in names:
        if os.path.splitext(name)[1].lower() not in (".flac", ".mp3"):
            continue
        path = os.path.join(directory, name)
        if path in used or not os.path.isfile(path):
            continue
        if pattern.match(name):
            matches.append(path)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        logger.warning(
            f"{YELLOW}Ambiguous files for track {number} in {directory}: {matches}"
        )
    return None


def retag_album(meta, dirn, track_format=DEFAULT_TRACK, embed_art=False):
    """Re-tag existing audio files in *dirn* from album metadata *meta*.

    Files are matched by their expected name, then by track-number prefix.
    Tags are written in place; files and folders are never renamed.
    Returns ``(tagged_count, skipped_count)``.
    """
    if not os.path.isdir(dirn):
        logger.warning(f"{YELLOW}Album directory not found: {dirn}")
        return 0, 0

    tracks = (meta.get("tracks") or {}).get("items") or []
    if not tracks:
        logger.warning(f"{YELLOW}No tracks found in album metadata")
        return 0, 0

    file_format = _detect_file_format(dirn)
    track_format = _clean_format_str(DEFAULT_FOLDER, track_format, file_format)[1]
    media_numbers = {track.get("media_number", 1) for track in tracks}
    multiple_discs = len(media_numbers) > 1

    tagged = 0
    skipped = 0
    used_by_dir = {}
    for track in tracks:
        if multiple_discs:
            disc_dir = _fit_relpath(dirn, f"Disc {track.get('media_number', 1)}")
        else:
            disc_dir = dirn
        if not os.path.isdir(disc_dir):
            logger.warning(f"{YELLOW}Track directory not found: {disc_dir}")
            skipped += 1
            continue

        used = used_by_dir.setdefault(disc_dir, set())
        track_file = _find_track_file(disc_dir, track, track_format, used)
        if not track_file:
            logger.warning(
                f"{YELLOW}No file found for track {track.get('track_number')} "
                f"in {disc_dir}"
            )
            skipped += 1
            continue
        used.add(track_file)

        extension = os.path.splitext(track_file)[1].lower()
        tag_function = tag_mp3 if extension == ".mp3" else tag_flac
        try:
            tag_function(track_file, disc_dir, track_file, track, meta, False, embed_art)
        except Exception as error:
            logger.error(
                f"{RED}Error tagging {track_file}: {error}", exc_info=True
            )
            skipped += 1
            continue
        tagged += 1

    return tagged, skipped


def _format_copyright(s: str) -> str:
    if s:
        s = s.replace("(P)", PHON_COPYRIGHT)
        s = s.replace("(C)", COPYRIGHT)
    return s


def _format_genres(genres: list) -> str:
    """Fixes the weirdly formatted genre lists returned by the API.
    >>> g = ['Pop/Rock', 'Pop/Rock→Rock', 'Pop/Rock→Rock→Alternatif et Indé']
    >>> _format_genres(g)
    'Pop, Rock, Alternatif et Indé'
    """
    genres = re.findall(r"([^\u2192\/]+)", "/".join(genres))
    no_repeats = []
    for genre in genres:
        if genre not in no_repeats:
            no_repeats.append(genre)
    return ", ".join(no_repeats)


def _embed_flac_img(root_dir, audio: FLAC):
    emb_image = os.path.join(root_dir, "cover.jpg")
    multi_emb_image = os.path.join(
        os.path.abspath(os.path.join(root_dir, os.pardir)), "cover.jpg"
    )
    if os.path.isfile(emb_image):
        cover_image = emb_image
    else:
        cover_image = multi_emb_image

    try:
        # rest of the metadata still gets embedded
        # when the image size is too big
        if os.path.getsize(cover_image) > FLAC_MAX_BLOCKSIZE:
            raise Exception(
                "downloaded cover size too large to embed. "
                "turn off `og_cover` to avoid error"
            )

        image = Picture()
        image.type = 3
        image.mime = "image/jpeg"
        image.desc = "cover"
        with open(cover_image, "rb") as img:
            image.data = img.read()
        audio.add_picture(image)
    except Exception as e:
        logger.error(f"Error embedding image: {e}", exc_info=True)


def _embed_id3_img(root_dir, audio: id3.ID3):
    emb_image = os.path.join(root_dir, "cover.jpg")
    multi_emb_image = os.path.join(
        os.path.abspath(os.path.join(root_dir, os.pardir)), "cover.jpg"
    )
    if os.path.isfile(emb_image):
        cover_image = emb_image
    else:
        cover_image = multi_emb_image

    with open(cover_image, "rb") as cover:
        audio.add(id3.APIC(3, "image/jpeg", 3, "", cover.read()))


def _credit_key(name):
    """Normalize a credit name for duplicate detection.

    Accents are folded to base letters, case is folded and whitespace is
    collapsed, so "João", "Joao" and "JOAO" compare equal.
    """
    decomposed = unicodedata.normalize("NFKD", name)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().split())


def _parse_performers(item):
    """Parse Qobuz's ``performers`` string into ``(name, roles)`` pairs.

    Entries look like ``"Name, MainArtist, Role"`` and are separated by
    ``" - "``. Missing or empty data yields an empty list.
    """
    performers = (item or {}).get("performers") or ""
    parsed = []
    for entry in performers.split(" - "):
        tokens = [token.strip() for token in entry.split(",") if token.strip()]
        if tokens:
            parsed.append((tokens[0], tokens[1:]))
    return parsed


def _dedupe_credits(names):
    """Drop duplicate credits, comparing normalized names; keep first spelling."""
    result = []
    seen = set()
    for name in names:
        if not name:
            continue
        key = _credit_key(name)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(name)
    return result


def _get_artists(track, album, is_track):
    artist = (track.get("performer") or {}).get("name", "")  # TRACK ARTIST
    if not artist:
        if is_track:
            artist = ((track.get("album") or {}).get("artist") or {}).get(
                "name", ""
            )  # ALBUM ARTIST
        else:
            artist = (album.get("artist") or {}).get("name", "")

    extras = [
        name
        for name, roles in _parse_performers(track)
        if "MainArtist" in roles or "FeaturedArtist" in roles
    ]
    return ", ".join(_dedupe_credits([artist] + extras))


def _get_composers(track, album, is_track):
    composer = (track.get("composer") or {}).get("name", "")  # TRACK COMPOSER
    if not composer:
        if is_track:
            composer = ((track.get("album") or {}).get("composer") or {}).get(
                "name", ""
            )  # ALBUM COMPOSER
        else:
            composer = (album.get("composer") or {}).get("name", "")

    extras = [
        name
        for name, roles in _parse_performers(track)
        if "Composer" in roles or "ComposerLyricist" in roles
    ]
    return ", ".join(_dedupe_credits([composer] + extras))


def _get_album_artists(track, album, is_track):
    """Album artist credit plus all MainArtist credits across the release."""
    if is_track:
        album_summary = track.get("album") or {}
        album_artist = (album_summary.get("artist") or {}).get("name", "")
        sources = [track, album_summary]
        sources.extend((album_summary.get("tracks") or {}).get("items") or [])
    else:
        album_artist = (album.get("artist") or {}).get("name", "")
        sources = [album]
        sources.extend((album.get("tracks") or {}).get("items") or [])

    main_artists = [
        name
        for source in sources
        for name, roles in _parse_performers(source)
        if "MainArtist" in roles
    ]
    return ", ".join(_dedupe_credits([album_artist] + main_artists))


def _build_tags(track, album, is_track):
    """Build the metadata values shared by the FLAC and MP3 tag writers."""
    if is_track:
        album_section = track["album"]
        genres = album_section["genres_list"]
        album_title = album_section["title"]
        date = album_section["release_date_original"]
        copyright_ = track.get("copyright", "") or ""
        track_total = str(album_section["tracks_count"])
    else:
        genres = album["genres_list"]
        album_title = album["title"]
        date = album["release_date_original"]
        copyright_ = album.get("copyright", "") or ""
        track_total = str(album["tracks_count"])

    return {
        "title": _get_title(track, include_work=True),
        "artist": _get_artists(track, album, is_track),
        "albumartist": _get_album_artists(track, album, is_track),
        "composer": _get_composers(track, album, is_track),
        "label": (album.get("label") or {}).get("name", ""),
        "genre": _format_genres(genres),
        "album": album_title,
        "date": date,
        "copyright": _format_copyright(copyright_),
        "tracktotal": track_total,
        "tracknumber": str(track["track_number"]),
        "discnumber": str(track.get("media_number", 1)),
    }


def tag_flac(
    filename, root_dir, final_name, track: dict, album, is_track=True, embed_art=False
):
    """Tag a FLAC file.

    :param str filename: FLAC file path
    :param str root_dir: Root dir used to get the cover art
    :param str final_name: Final name of the FLAC file (complete path)
    :param dict track: Track dictionary from Qobuz_client
    :param dict album: Album (or track) dictionary from Qobuz_client
    :param bool is_track
    :param bool embed_art: Embed cover art into file
    """
    audio = FLAC(filename)
    tags = _build_tags(track, album, is_track)

    audio["TITLE"] = tags["title"]
    audio["TRACKNUMBER"] = tags["tracknumber"]
    if "Disc " in final_name:
        audio["DISCNUMBER"] = tags["discnumber"]
    audio["COMPOSER"] = tags["composer"]
    audio["ARTIST"] = tags["artist"]
    audio["ALBUMARTIST"] = tags["albumartist"]
    audio["LABEL"] = tags["label"]
    audio["GENRE"] = tags["genre"]
    audio["TRACKTOTAL"] = tags["tracktotal"]
    audio["ALBUM"] = tags["album"]
    audio["DATE"] = tags["date"].split("-")[0]
    audio["COPYRIGHT"] = tags["copyright"]

    if embed_art:
        _embed_flac_img(root_dir, audio)

    audio.save()
    if filename != final_name:
        os.rename(filename, final_name)


def tag_mp3(filename, root_dir, final_name, track, album, is_track=True, embed_art=False):
    """Tag an mp3 file.

    :param str filename: mp3 temporary file path
    :param str root_dir: Root dir used to get the cover art
    :param str final_name: Final name of the mp3 file (complete path)
    :param dict track: Track dictionary from Qobuz_client
    :param dict album: Album (or track) dictionary from Qobuz_client
    :param bool is_track
    :param bool embed_art: Embed cover art into file
    """
    try:
        audio = id3.ID3(filename)
    except ID3NoHeaderError:
        audio = id3.ID3()

    tags = _build_tags(track, album, is_track)
    tags["year"] = tags["date"][:4]

    audio["TRCK"] = id3.TRCK(
        encoding=3, text=f'{tags["tracknumber"]}/{tags["tracktotal"]}'
    )
    audio["TPOS"] = id3.TPOS(encoding=3, text=tags["discnumber"])

    for key, value in tags.items():
        id3tag = ID3_LEGEND.get(key)
        if id3tag is None:
            continue
        audio[id3tag.__name__] = id3tag(encoding=3, text=value)

    if embed_art:
        _embed_id3_img(root_dir, audio)

    audio.save(filename, "v2_version=3")
    if filename != final_name:
        os.rename(filename, final_name)
