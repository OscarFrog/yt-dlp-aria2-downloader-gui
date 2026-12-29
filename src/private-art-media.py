# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: src/private-art-media.py.

Validate the selected ARTE streams before and after a lossless local remux.
Probe children inherit the engine's supervised process group. Private JSON
files contain the provenance contract; only controlled diagnostics are public.
This module is deliberately non-executable and is invoked with python3.
"""

from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import deque
from contextlib import contextmanager, redirect_stderr, suppress
from decimal import Decimal, InvalidOperation
import errno
from functools import cache, partial
import hashlib
from heapq import merge
import importlib.util
import io
import json
from operator import itemgetter
import os
from pathlib import Path
import re
import resource
import selectors
import stat
import subprocess
import sys
import tempfile
import time
from types import ModuleType


MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_PROBE_BYTES = 2 * 1024 * 1024
MAX_SUBTITLE_BYTES = 8 * 1024 * 1024
MAX_STREAMS = 48
MAX_ABS_SECONDS = Decimal("9000000000")
# FFprobe 9.0 leaves part of an open-ended interval uninitialized and can then
# return no packet. This last representable second always reads to the end.
PROBE_INTERVAL_END = 9223372036854
# ISO 639-1 and bibliographic ISO 639-2 codes to the three-letter
# terminology codes used for comparison and remux (iso-codes 4.20.1).
LANGUAGES = {
    "aa": "aar", "ab": "abk", "ae": "ave", "af": "afr", "ak": "aka", "alb": "sqi",
    "am": "amh", "an": "arg", "ar": "ara", "arm": "hye", "as": "asm", "av": "ava",
    "ay": "aym", "az": "aze", "ba": "bak", "baq": "eus", "be": "bel", "bg": "bul",
    "bi": "bis", "bm": "bam", "bn": "ben", "bo": "bod", "br": "bre", "bs": "bos",
    "bur": "mya", "ca": "cat", "ce": "che", "ch": "cha", "chi": "zho", "co": "cos",
    "cr": "cre", "cs": "ces", "cu": "chu", "cv": "chv", "cy": "cym", "cze": "ces",
    "da": "dan", "de": "deu", "dut": "nld", "dv": "div", "dz": "dzo", "ee": "ewe",
    "el": "ell", "en": "eng", "eo": "epo", "es": "spa", "et": "est", "eu": "eus",
    "fa": "fas", "ff": "ful", "fi": "fin", "fj": "fij", "fo": "fao", "fr": "fra",
    "fre": "fra", "fy": "fry", "ga": "gle", "gd": "gla", "geo": "kat", "ger": "deu",
    "gl": "glg", "gn": "grn", "gre": "ell", "gu": "guj", "gv": "glv", "ha": "hau",
    "he": "heb", "hi": "hin", "ho": "hmo", "hr": "hrv", "ht": "hat", "hu": "hun",
    "hy": "hye", "hz": "her", "ia": "ina", "ice": "isl", "id": "ind", "ie": "ile",
    "ig": "ibo", "ii": "iii", "ik": "ipk", "io": "ido", "is": "isl", "it": "ita",
    "iu": "iku", "ja": "jpn", "jv": "jav", "ka": "kat", "kg": "kon", "ki": "kik",
    "kj": "kua", "kk": "kaz", "kl": "kal", "km": "khm", "kn": "kan", "ko": "kor",
    "kr": "kau", "ks": "kas", "ku": "kur", "kv": "kom", "kw": "cor", "ky": "kir",
    "la": "lat", "lb": "ltz", "lg": "lug", "li": "lim", "ln": "lin", "lo": "lao",
    "lt": "lit", "lu": "lub", "lv": "lav", "mac": "mkd", "mao": "mri", "may": "msa",
    "mg": "mlg", "mh": "mah", "mi": "mri", "mk": "mkd", "ml": "mal", "mn": "mon",
    "mr": "mar", "ms": "msa", "mt": "mlt", "my": "mya", "na": "nau", "nb": "nob",
    "nd": "nde", "ne": "nep", "ng": "ndo", "nl": "nld", "nn": "nno", "no": "nor",
    "nr": "nbl", "nv": "nav", "ny": "nya", "oc": "oci", "oj": "oji", "om": "orm",
    "or": "ori", "os": "oss", "pa": "pan", "per": "fas", "pi": "pli", "pl": "pol",
    "ps": "pus", "pt": "por", "qu": "que", "rm": "roh", "rn": "run", "ro": "ron",
    "ru": "rus", "rum": "ron", "rw": "kin", "sa": "san", "sc": "srd", "sd": "snd",
    "se": "sme", "sg": "sag", "si": "sin", "sk": "slk", "sl": "slv", "slo": "slk",
    "sm": "smo", "sn": "sna", "so": "som", "sq": "sqi", "sr": "srp", "ss": "ssw",
    "st": "sot", "su": "sun", "sv": "swe", "sw": "swa", "ta": "tam", "te": "tel",
    "tg": "tgk", "th": "tha", "ti": "tir", "tib": "bod", "tk": "tuk", "tl": "tgl",
    "tn": "tsn", "to": "ton", "tr": "tur", "ts": "tso", "tt": "tat", "tw": "twi",
    "ty": "tah", "ug": "uig", "uk": "ukr", "ur": "urd", "uz": "uzb", "ve": "ven",
    "vi": "vie", "vo": "vol", "wa": "wln", "wel": "cym", "wo": "wol", "xh": "xho",
    "yi": "yid", "yo": "yor", "za": "zha", "zh": "zho", "zu": "zul",
}


class MediaError(Exception):
    """A public, controlled validation reason without media URLs or paths."""


@contextmanager
def release_media_resource(release, phase: str):
    """Release once, preserving any earlier error and its cleanup diagnostic."""
    try:
        yield
    except BaseException as primary:
        try:
            release()
        except OSError as secondary:
            number = secondary.errno
            if type(number) is not int or not 1 <= number <= 4095:
                number = "unknown"
            primary.add_note(f"{phase} also failed (errno {number}).")
        raise
    else:
        release()


@contextmanager
def private_media_stream(path: Path | str, flags: int, mode: str):
    """Keep ownership of the descriptor across stream admission and final flush."""
    if flags & os.O_CREAT:
        descriptor = os.open(path, flags, 0o600)
    else:
        descriptor = os.open(path, flags)
    with release_media_resource(partial(os.close, descriptor), "Media descriptor close"):
        handle = os.fdopen(descriptor, mode, closefd=False)
        with release_media_resource(handle.close, "Media stream close"):
            yield handle


def media_object(pairs: list[tuple[str, object]]) -> dict:
    """Reject duplicate keys before decoding can hide a tag or its entire parent."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise MediaError("Media metadata contains duplicate JSON keys")
    return fields


def read_private_payload(handle, limit: int, refusal: str) -> bytes:
    """Read one extra byte. The caller must reject any excess after closing."""
    metadata = os.fstat(handle.fileno())
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_size > limit):
        raise MediaError(refusal)
    return handle.read(limit + 1)


def read_private_json(path: Path) -> dict:
    with private_media_stream(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, "rb") as handle:
        raw = read_private_payload(handle, MAX_JSON_BYTES, "Validation input is not a bounded private regular file")
    if len(raw) > MAX_JSON_BYTES:
        raise MediaError("Validation input exceeds the size limit")
    value = json.loads(raw, object_pairs_hook=media_object)
    if not isinstance(value, dict):
        raise MediaError("Validation input must be a JSON object")
    return value


def write_private_json(path: Path, value: dict) -> None:
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > MAX_JSON_BYTES:
        raise MediaError("Probe result exceeds the size limit")
    with private_media_stream(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, "wb") as handle:
        handle.write(data)


def decimal_value(value: object, *, positive: bool = False) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not parsed.is_finite() or parsed.copy_abs() > MAX_ABS_SECONDS:
        return None
    if positive and parsed <= 0:
        return None
    return parsed


def probe_count(value: object) -> int | None:
    """Read an unsigned count emitted from an FFprobe signed int field."""
    if isinstance(value, str) and 1 <= len(value) <= 10 and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is int and 0 <= value <= 2_147_483_647:
        return value
    return None


def packet_bytes(packet: object) -> int:
    size = probe_count(packet.get("size")) if isinstance(packet, dict) else None
    if size is None:
        raise MediaError("Packet probe returned an invalid byte count")
    return size


def language(value: object) -> str:
    if not isinstance(value, str) or not 2 <= len(value) <= 32:
        raise MediaError("Track language is missing or invalid")
    # Match the complete discovery tag before reducing it to a Matroska language.
    if not track_validator().LANGUAGE_TAG.fullmatch(value):
        raise MediaError("Track language is invalid")
    # Keep an unrecognized language literal. Never silently label it undetermined.
    base = value.lower().replace("_", "-").partition("-")[0]
    return LANGUAGES.get(base, base)


def version_one(document: dict) -> bool:
    version = document.get("version")
    return type(version) is int and version == 1


def check_subtitle_identifiers(tracks: list) -> None:
    """Reject ambiguous output keys before probing or opening subtitle references."""
    seen: set[str] = set()
    for track in tracks:
        key = track.get("id") if isinstance(track, dict) else None
        if not isinstance(key, str) or not track_validator().KEY_RE.fullmatch(key) or key in seen:
            raise MediaError("Selection contains an invalid or repeated subtitle identifier")
        seen.add(key)


def check_expected_tracks(tracks: list, kind: str) -> None:
    """Check each track before validating subtitle identifiers and default counts."""
    allowed_roles = {"main"} if kind == "audio" else {"full", "forced"}
    for track in tracks:
        if not isinstance(track, dict):
            raise MediaError("Expected track is invalid")
        language(track.get("language"))
        title = track.get("title")
        if (not isinstance(title, str) or not 1 <= len(title) <= 256
                or re.search(r"[\x00-\x1f\x7f]", title)):
            raise MediaError("Track title is invalid")
        if type(track.get("default")) is not bool:
            raise MediaError("Default disposition is invalid")
        role = track.get("role")
        if not isinstance(role, str) or role not in allowed_roles or excluded_track(track, kind):
            raise MediaError("Selection contains an excluded or unknown track role; select the tracks again")
        if kind == "audio" and track.get("forced", False) is not False:
            raise MediaError("Forced audio disposition is invalid")
        if kind == "subtitle" and (type(track.get("forced")) is not bool
                                   or track["forced"] != (role == "forced")):
            raise MediaError("Forced subtitle disposition is invalid")


def checked_expected(expected: dict) -> None:
    if not version_one(expected) or expected.get("policy") != track_validator().POLICY:
        raise MediaError("Selection policy changed; select the tracks again")
    video = expected.get("video")
    audio = expected.get("audio")
    subtitles = expected.get("subtitles")
    if (not isinstance(video, dict) or not isinstance(audio, list)
            or not 1 <= len(audio) <= 15 or not isinstance(subtitles, list)
            or len(subtitles) > 32):
        raise MediaError("Expected track inventory is invalid")
    check_expected_tracks(audio, "audio")
    check_expected_tracks(subtitles, "subtitle")
    check_subtitle_identifiers(subtitles)
    if sum(track["default"] for track in audio) != 1:
        raise MediaError("Selection requires exactly one default audio")
    if sum(track["default"] for track in subtitles) > 1:
        raise MediaError("Selection contains several default subtitles")


def load_media_helper(module_name: str, filename: str, unavailable: str, *,
                      disable_bytecode_writes: bool) -> ModuleType:
    """Load a sibling module without caching it or exposing its path in diagnostics."""
    source = Path(__file__).with_name(filename)
    spec = importlib.util.spec_from_file_location(module_name, source)
    if source.is_symlink() or spec is None or spec.loader is None:
        raise MediaError(unavailable)
    if disable_bytecode_writes:
        sys.dont_write_bytecode = True
    try:
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except (ImportError, OSError, SyntaxError, ValueError) as exc:
        raise MediaError(unavailable) from exc
    return module


@cache
def track_validator():
    unavailable = "Provenance validator is unavailable"
    module = load_media_helper("art_tracks_validation", "private-art-tracks.py", unavailable,
                               disable_bytecode_writes=True)
    if (not isinstance(getattr(module, "POLICY", None), str) or not module.POLICY
            or not isinstance(getattr(module, "KEY_RE", None), re.Pattern)
            or not isinstance(getattr(module, "LANGUAGE_TAG", None), re.Pattern)):
        raise MediaError(unavailable)
    return module


def excluded_track(track: dict, kind: str) -> bool:
    """Keep the classifier's private exception inside the media error boundary."""
    module = track_validator()
    try:
        return module.accessibility_role(track, kind) is not None
    except module.ArteError as exc:
        raise MediaError("Track accessibility metadata is invalid") from exc


def validate_provenance(plan: dict, expected: dict) -> None:
    checked_expected(expected)
    module = track_validator()
    try:
        module.validate_plan_provenance(plan, expected)
    except module.ArteError as exc:
        raise MediaError("Executed plan no longer matches the admissible selection") from exc


def subtitle_parser():
    unavailable = "Subtitle reference parser is unavailable"
    module = load_media_helper("art_subtitle_validation", "private-art-subtitle.py", unavailable,
                               disable_bytecode_writes=True)
    error = getattr(module, "SubtitleError", None)
    if (not callable(getattr(module, "parse_srt", None))
            or not isinstance(error, type) or not issubclass(error, Exception)):
        raise MediaError(unavailable)
    return module


def parse_subtitle_cues(parser, payload: bytes) -> list[dict]:
    try:
        return parser.parse_srt(payload)
    except parser.SubtitleError as exc:
        raise MediaError(str(exc)) from exc


def has_integer_cue_times(cues: object) -> bool:
    """Enforce the SRT parser's millisecond types before comparing saved JSON values."""
    return (isinstance(cues, list) and bool(cues)
            and all(isinstance(cue, dict) and type(cue.get("start_ms")) is int
                    and type(cue.get("end_ms")) is int for cue in cues))


def matches_subtitle_digest(actual: object, expected: object) -> bool:
    """Two missing values cannot bind a prepared subtitle to its selection."""
    return isinstance(actual, str) and re.fullmatch(r"[a-f0-9]{64}", actual) is not None and actual == expected


def read_subtitle_reference(path: Path | None, expected: dict) -> dict:
    if path is None:
        if expected["subtitles"]:
            raise MediaError("Selected subtitles have no independent source reference")
        return {"tracks": []}
    check_subtitle_identifiers(expected["subtitles"])
    reference = read_private_json(path)
    tracks = reference.get("tracks")
    if (not version_one(reference)
            or not matches_subtitle_digest(reference.get("selection_digest"), expected.get("selection_digest"))
            or not matches_subtitle_digest(reference.get("plan_digest"), expected.get("plan_digest"))
            or not isinstance(tracks, list) or len(tracks) != len(expected["subtitles"])
            or any(not isinstance(entry, dict) or entry.get("id") != selected["id"]
                   or not matches_subtitle_digest(entry.get("source_identity"), selected.get("source_identity"))
                   for entry, selected in zip(tracks, expected["subtitles"]))):
        raise MediaError("Subtitle reference does not match the executed selection")
    parser = subtitle_parser()
    for entry, selected in zip(tracks, expected["subtitles"]):
        subtitle_path = entry.get("path")
        if (not isinstance(subtitle_path, str) or not Path(subtitle_path).is_absolute()
                or Path(subtitle_path) != path.parent / f"prepared.{selected['id']}.srt"):
            raise MediaError("Prepared subtitle path is invalid")
        with private_media_stream(subtitle_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, "rb") as handle:
            payload = read_private_payload(handle, MAX_JSON_BYTES, "Prepared subtitle is not a bounded private file")
        if (len(payload) > MAX_JSON_BYTES or hashlib.sha256(payload).hexdigest() != entry.get("sha256")
                or not has_integer_cue_times(entry.get("cues"))
                or parse_subtitle_cues(parser, payload) != entry["cues"]):
            raise MediaError("Prepared subtitle differs from its independent source reference")
    return reference


def remux_arguments(expected: dict, plan: dict, reference: Path | None = None) -> list[str]:
    validate_provenance(plan, expected)
    prepared = read_subtitle_reference(reference, expected)
    # Map every source stream so an unexpected stream cannot disappear before
    # validation. Strip extraction metadata and chapters, retain encoded media.
    result = ["-copyts"]
    for track in prepared["tracks"]:
        result.extend(["-i", track["path"]])
    result.extend(["-map", "0"])
    for index in range(len(prepared["tracks"])):
        result.extend(["-map", f"{index + 1}:0"])
    result.extend(["-c", "copy", "-avoid_negative_ts", "disabled", "-map_metadata", "-1",
                   "-map_metadata:s", "-1", "-map_chapters", "-1", "-disposition:v:0", "default"])
    for kind, tracks in (("a", expected["audio"]), ("s", expected["subtitles"])):
        for index, track in enumerate(tracks):
            disposition = []
            if track["default"]:
                disposition.append("default")
            if track["role"] == "forced":
                disposition.append("forced")
            result.extend([
                f"-metadata:s:{kind}:{index}", f"language={language(track['language'])}",
                f"-metadata:s:{kind}:{index}", f"title={track['title']}",
                f"-disposition:{kind}:{index}", "+".join(disposition) or "0",
            ])
    return result


def finish_media_probe(process, selector, primary: BaseException | None) -> None:
    failure = primary

    def attempt(phase, operation):
        nonlocal failure
        try:
            operation()
            return True
        except BaseException as error:
            if failure is None:
                failure = error
            else:
                number = getattr(error, 'errno', None) if isinstance(error, OSError) else None
                if type(number) is not int:
                    number = 'unknown'
                failure.add_note(f'Media probe cleanup also failed during {phase} (errno {number}).')
            return False

    if selector is not None:
        attempt('selector-close', selector.close)
    if process.returncode is None:
        attempt('kill', process.kill)
    # The owned Popen may have reported a transient wait or failed first
    # termination. Keep both reap attempts bounded even if signaling failed.
    wait = partial(process.wait, timeout=3)
    if not attempt('wait', wait):
        if process.returncode is None:
            attempt('rescue-kill', process.kill)
        attempt('rescue-wait', wait)
    if process.stdout is not None:
        attempt('stdout-close', process.stdout.close)
    if primary is None and failure is not None:
        raise failure


def run_media_tool(executable: str, arguments: list[str], *, limit: int = MAX_PROBE_BYTES,
                   timeout: int = 15, output_file_limit: int | None = None,
                   watched_outputs: list[Path] | None = None,
                   output_owners: list[subprocess.Popen[bytes] | None] | None = None) -> bytes:
    """Bound both output memory and child lifetime without creating a new group."""
    # Restrict only the child's regular-file writes. This helper has no threads.
    child_limit = (partial(resource.setrlimit, resource.RLIMIT_FSIZE, (output_file_limit, output_file_limit))
                   if output_file_limit is not None else None)
    def check_output_files() -> None:
        if watched_outputs is not None:
            total = 0
            for output in watched_outputs:
                metadata = output.lstat()
                if not stat.S_ISREG(metadata.st_mode):
                    raise MediaError("Subtitle extraction output changed unexpectedly")
                total += metadata.st_size
            if total > 64 * 1024 * 1024:
                raise MediaError("Extracted subtitles exceed the total size limit")

    selector = None
    primary = None
    if output_owners is not None:
        # A signal may interrupt construction after fork but before Popen
        # returns a handle. Treat that interval as possible ownership.
        output_owners.append(None)
    try:
        process = subprocess.Popen([executable, "-v", "error", *arguments],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   preexec_fn=child_limit)
    except subprocess.SubprocessError as exc:
        # A refused child resource limit fails before Popen transfers ownership.
        if output_owners is not None:
            output_owners.pop()
        raise MediaError("Media probe could not be opened") from exc
    try:
        if output_owners is not None:
            output_owners[-1] = process
        data = bytearray()
        deadline = time.monotonic() + timeout
        if process.stdout is None:
            raise MediaError("Media probe could not be opened")
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        while selector.get_map():
            check_output_files()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MediaError("Media probe timed out")
            events = selector.select(min(remaining, 0.5))
            for key, _ in events:
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                data.extend(chunk)
                if len(data) > limit:
                    raise MediaError("Media probe exceeds the size limit")
        try:
            status = process.wait(timeout=max(0.01, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise MediaError("Media probe timed out") from exc
        if status != 0:
            raise MediaError("Media probe failed")
        check_output_files()
    except BaseException as error:
        primary = error
        raise
    finally:
        finish_media_probe(process, selector, primary)
    return bytes(data)


def run_probe(arguments: list[str], *, timeout: int = 15) -> dict:
    value = json.loads(run_media_tool("ffprobe", [*arguments, "-of", "json"], timeout=timeout),
                       object_pairs_hook=media_object)
    if not isinstance(value, dict):
        raise MediaError("Media probe returned an invalid object")
    if "packets" in value and not isinstance(value["packets"], list):
        raise MediaError("Media probe returned an invalid packet array")
    return value


def stream_start(stream: dict) -> Decimal:
    """Keep signed seconds. Only an omitted or unavailable FFprobe start defaults to zero."""
    value = stream.get("start_time", "N/A")
    if value == "N/A":
        return Decimal(0)
    start = decimal_value(value)
    if start is None:
        raise MediaError("Stream start time is invalid")
    return start


def duration_from_stream(stream: dict) -> Decimal | None:
    direct = decimal_value(stream.get("duration"), positive=True)
    if direct is not None:
        return direct
    tags = stream.get("tags") or {}
    duration = tags.get("DURATION", tags.get("duration")) if isinstance(tags, dict) else None
    if isinstance(duration, str) and len(duration) <= 32:
        fields = duration.split(":")
        if len(fields) == 3 and fields[0].isdecimal() and fields[1].isdecimal():
            seconds = decimal_value(fields[2])
            if seconds is not None and 0 <= seconds < 60 and int(fields[1]) < 60:
                end = Decimal(fields[0]) * 3600 + Decimal(fields[1]) * 60 + seconds
                start = stream_start(stream)
                return decimal_value(end - start, positive=True)
    return None


def tolerance(duration: Decimal) -> Decimal:
    # Per-stream packet evidence remains strict even for feature-length films.
    return min(Decimal(5), max(Decimal(1), duration / 50))


def is_zero_disposition(value: object) -> bool:
    return type(value) is int and value == 0


def check_stream_role(stream: dict, kind: str) -> None:
    """Check incoming metadata before remux strips it and again after remux."""
    disposition = stream.get("disposition", {})
    if not isinstance(disposition, dict) or any(
            not is_zero_disposition(disposition.get(key, 0))
            for key in ("hearing_impaired", "visual_impaired", "descriptions", "captions")):
        raise MediaError("Output contains an excluded accessibility disposition")
    if excluded_track(stream, kind):
        raise MediaError("Output contains excluded accessibility metadata")


def check_audio_only(probe: dict) -> None:
    streams = probe.get("streams")
    if (not isinstance(streams, list) or len(streams) != 1 or not isinstance(streams[0], dict)
            or streams[0].get("codec_type") != "audio" or not isinstance(streams[0].get("disposition"), dict)):
        raise MediaError("Expected one independently identified audio stream")
    check_stream_role(streams[0], "audio")


def content_streams(probe: dict) -> tuple[list[dict], list[dict], list[dict]]:
    streams = probe.get("streams")
    if not isinstance(streams, list) or not 2 <= len(streams) <= MAX_STREAMS:
        raise MediaError("Output has an invalid stream inventory")
    categories: dict[str, list[dict]] = {"video": [], "audio": [], "subtitle": []}
    indices = set()
    for stream in streams:
        if not isinstance(stream, dict) or type(stream.get("index")) is not int:
            raise MediaError("Output contains an invalid stream")
        index = stream["index"]
        if not 0 <= index < MAX_STREAMS or index in indices:
            raise MediaError("Output contains duplicate or invalid stream indices")
        indices.add(index)
        kind = stream.get("codec_type")
        disposition = stream.get("disposition", {})
        if not isinstance(disposition, dict):
            raise MediaError("Output contains an invalid disposition")
        attached = disposition.get("attached_pic", 0)
        if not isinstance(kind, str) or kind not in categories or not is_zero_disposition(attached):
            raise MediaError("Output contains an unexpected stream or attachment")
        if kind in ("audio", "subtitle"):
            check_stream_role(stream, kind)
        categories[kind].append(stream)
    return categories["video"], categories["audio"], categories["subtitle"]


def checked_track_tags(stream: dict, selected: str, *, source: bool) -> dict:
    """Use the same language key rules for source evidence and the final mux."""
    tags = stream.get("tags", {})
    if not isinstance(tags, dict):
        raise MediaError("Output contains invalid track metadata")
    reported = [value for key, value in tags.items() if key.lower() == "language"]
    if len(reported) > 1:
        raise MediaError("Media metadata contains duplicate language tags")
    actual = reported[0] if reported else None
    missing_or_und = not reported or (isinstance(actual, str) and len(actual) == 3 and actual.lower() == "und")
    if source and missing_or_und:
        return tags
    if not source and stream["codec_type"] == "audio" and selected == "und":
        # Matroska can omit this tag for authenticated undetermined audio.
        if not missing_or_und:
            raise MediaError("Output audio language differs from the selected undetermined language")
    elif language(actual) != language(selected):
        raise MediaError("Output language differs from the selected source")
    return tags


def check_counts(probe: dict, expected: dict, *, source: bool = False) -> tuple[list[dict], list[dict], list[dict]]:
    video, audio, subtitles = content_streams(probe)
    if len(video) != 1 or len(audio) != len(expected["audio"]) or len(subtitles) != (0 if source else len(expected["subtitles"])):
        raise MediaError("Output track count differs from the selected tracks")
    if source:
        # Retained components and the pre-remux baseline also pass here.
        for stream, track in zip(audio, expected["audio"], strict=True):
            checked_track_tags(stream, track["language"], source=True)
    return video, audio, subtitles


def packet_dts(packet: dict) -> Decimal | None:
    """Only an omitted or explicitly unavailable decode clock is optional."""
    raw = packet.get("dts_time", "N/A")
    if raw == "N/A":
        return None
    result = decimal_value(raw)
    if result is None or isinstance(raw, str) and not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", raw):
        raise MediaError("Invalid packet decode timestamp")
    return result


def tail_evidence(path: Path, stream: dict, selected: dict, video_duration: Decimal, *,
                  tail_timeout: int) -> dict:
    duration = duration_from_stream(stream) or video_duration
    requested = decimal_value(selected.get("duration"), positive=True)
    # Match validate_media when the selected audio has no declared length.
    target_duration = max(duration, requested or video_duration)
    start = stream_start(stream)
    threshold = start + target_duration - tolerance(target_duration)
    seek = max(Decimal(0), start + target_duration - 10)
    # FFprobe's seek can land on an earlier keyframe. A relative read duration
    # starts there, so a bounded media-time window need not reach the real end.
    # Read from the seek result through EOF; process/output limits still bound
    # the probe, and an interrupted or oversized observation produces no proof.
    packets = run_probe([
        "-select_streams", str(stream["index"]), "-read_intervals", f"{seek}%{PROBE_INTERVAL_END}",
        "-show_packets", "-show_data_hash", "sha256", "-show_entries",
        "packet=pts_time,dts_time,duration_time,size,data_hash", str(path),
    ], timeout=tail_timeout).get("packets", [])
    end = None
    terminal = None
    last_pts = None
    unranked = None
    packet_durations = []
    count = 0
    for packet in packets:
        if not isinstance(packet, dict):
            raise MediaError("Packet probe returned an invalid packet")
        size = packet_bytes(packet)
        if size == 0:
            continue
        pts = decimal_value(packet.get("pts_time"))
        dts = packet_dts(packet)
        packet_duration = decimal_value(packet.get("duration_time"), positive=True) or Decimal(0)
        if pts is None or last_pts is None or pts > last_pts:
            observed = {"pts": str(pts) if pts is not None else None, "dts": str(dts) if dts is not None else None,
                        "duration": str(packet_duration), "size": str(size), "data_hash": packet.get("data_hash")}
            if pts is None:
                # A payload without presentation time cannot be ranked against
                # the others, even when its decode time is smaller.
                unranked = observed
            else:
                terminal, last_pts = observed, pts
        elif pts == last_pts and terminal is not None:
            # Keep the clock for ordinary comparisons. A tie cannot prove
            # one specific final frame for the partial AAC exception.
            terminal["tied_pts"] = True
        timestamp = pts if pts is not None else dts
        if timestamp is None:
            continue
        if packet_duration > 0:
            packet_durations.append(packet_duration)
        packet_end = timestamp + packet_duration
        end = packet_end if end is None else max(end, packet_end)
        count += 1
    evidence = {
        "duration": str(duration), "start": str(start), "target": str(threshold),
        "end": str(end) if end is not None else None, "count": count,
        "tail_complete": True, "tail_seek": str(seek),
        "terminal_packet": terminal if unranked is None else None, "declared_end": str(start + duration),
        "nominal_packet_duration": str(sorted(packet_durations)[len(packet_durations) // 2]) if packet_durations else None,
        "duration_packet_count": len(packet_durations),
    }
    if unranked is not None:
        evidence["unranked_packet"] = unranked
    return evidence


def stream_evidence(path: Path, stream: dict, selected: dict, video_duration: Decimal, *,
                    tail_timeout: int = 15) -> dict:
    evidence = tail_evidence(path, stream, selected, video_duration, tail_timeout=tail_timeout)
    head = run_probe([
        "-select_streams", str(stream["index"]), "-read_intervals", "%+5",
        "-show_packets", "-show_entries", "packet=pts_time,dts_time,size", str(path),
    ]).get("packets", [])
    first_pts = first_dts = None
    clocks = []
    for packet in head:
        if not packet_bytes(packet):
            continue
        pts = decimal_value(packet.get("pts_time"))
        dts = packet_dts(packet)
        if dts is not None and (first_dts is None or dts < first_dts):
            first_dts = dts
        if pts is None:
            continue
        if first_pts is None or pts < first_pts:
            first_pts = pts
        clocks.append({"pts": str(pts), "dts": str(dts) if dts is not None else None})
    if first_pts is None:
        raise MediaError("Stream has no initial packet timestamp")
    evidence["first_pts_time"] = str(first_pts)
    evidence["first_dts_time"] = str(first_dts) if first_dts is not None else None
    evidence["head_timestamps"] = clocks
    return evidence


def component_paths(plan: dict, expected: dict) -> list[Path]:
    validate_provenance(plan, expected)
    helper = load_media_helper(
        "arte_component_paths", "private-aria2-plan.py",
        "Component path validator is unavailable", disable_bytecode_writes=False,
    )
    try:
        selected = helper.selected_download(plan)
        destination = Path(selected.get("filename") or selected.get("_filename"))
        if not destination.is_absolute() or destination.parent.resolve(strict=True) != destination.parent:
            raise MediaError("Component directory is not canonical")
        paths = [helper.component_destination(destination, item) for item in selected["requested_formats"]]
        if len(paths) != len(expected["audio"]) + 1 or any(path.parent != destination.parent for path in paths):
            raise MediaError("Component paths do not match the executed plan")
        return paths
    except helper.PlanError as exc:
        raise MediaError("Component paths failed the engine ownership contract") from exc


def file_identity(metadata: os.stat_result) -> list[int]:
    return [metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns]


def probe_component_stream(path: Path, kind: str) -> dict:
    """Require one stream at physical index zero before choosing an FFprobe selector."""
    probe = run_probe(["-show_streams", "-show_entries",
                       "stream=index,codec_type,codec_name,start_time,duration,time_base,sample_rate,initial_padding:"
                       "stream_tags:stream_disposition", str(path)])
    streams = probe.get("streams")
    stream = streams[0] if isinstance(streams, list) and len(streams) == 1 else None
    if (not isinstance(stream, dict) or stream.get("codec_type") != kind
            or type(stream.get("index")) is not int or stream["index"] != 0):
        raise MediaError("Source component contains unexpected streams")
    if kind == "audio":
        check_stream_role(stream, kind)
    return stream


def probe_components(plan: dict, expected: dict) -> dict:
    """Measure each source before assigning its output index and recording its identity."""
    paths = component_paths(plan, expected)
    result = {"version": 1, "plan_digest": expected["plan_digest"],
              "selection_digest": expected["selection_digest"], "streams": [], "packet_evidence": {}, "files": []}
    for index, (path, selected) in enumerate(zip(paths, [expected["video"], *expected["audio"]])):
        metadata = path.lstat()
        parent = path.parent.stat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_size <= 0:
            raise MediaError("Retained source component is missing or unsafe")
        identity = file_identity(metadata)
        stream = probe_component_stream(path, "video" if index == 0 else "audio")
        duration = duration_from_stream(stream) or decimal_value(selected.get("duration"), positive=True)
        if duration is None:
            raise MediaError("Source component duration is unavailable")
        evidence = stream_evidence(path, stream, selected, duration)
        stream["index"] = index
        result["streams"].append(stream)
        result["packet_evidence"][str(index)] = evidence
        if file_identity(path.lstat()) != identity:
            raise MediaError("Source component changed during the timing probe")
        result["files"].append({"path": str(path), "identity": identity,
                                "parent_identity": [parent.st_dev, parent.st_ino],
                                "source_identity": selected["source_identity"]})
    return result


def validate_component_records(records: dict, expected: dict, plan: dict) -> tuple[list[Path], list[dict]]:
    """Return the checked paths and streams in video-then-audio order."""
    paths = component_paths(plan, expected)
    if (not version_one(records) or records.get("plan_digest") != expected["plan_digest"]
            or records.get("selection_digest") != expected["selection_digest"]
            or not isinstance(records.get("files"), list) or len(records["files"]) != len(paths)):
        raise MediaError("Source timing evidence does not match the executed plan")
    for path, entry, selected in zip(paths, records["files"], [expected["video"], *expected["audio"]]):
        if entry.get("path") != str(path) or entry.get("source_identity") != selected["source_identity"]:
            raise MediaError("Source timing provenance changed")
    video, audio, _ = check_counts(records, expected, source=True)
    return paths, [*video, *audio]


def matches_component_identity(saved: object, observed: list[int]) -> bool:
    """Numeric equality alone would let JSON booleans and floats authorize removal."""
    return isinstance(saved, list) and saved == observed and all(type(value) is int for value in saved)


def cleanup_components(records: dict, expected: dict, plan: dict) -> None:
    paths, _ = validate_component_records(records, expected, plan)
    parent = paths[0].parent
    descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with release_media_resource(partial(os.close, descriptor), "Component directory cleanup"):
        metadata = os.fstat(descriptor)
        parent_identity = [metadata.st_dev, metadata.st_ino]
        for path, entry in zip(paths, records["files"]):
            current = os.stat(path.name, dir_fd=descriptor, follow_symlinks=False)
            if (path.parent != parent or not matches_component_identity(entry.get("parent_identity"), parent_identity)
                    or not stat.S_ISREG(current.st_mode) or current.st_uid != os.geteuid()
                    or not matches_component_identity(entry.get("identity"), file_identity(current))):
                raise MediaError("Source component identity changed; retained for inspection")
        for path, entry in zip(paths, records["files"]):
            current = os.stat(path.name, dir_fd=descriptor, follow_symlinks=False)
            if not stat.S_ISREG(current.st_mode) or not matches_component_identity(entry["identity"], file_identity(current)):
                raise MediaError("Source component changed during cleanup; retained for inspection")
            os.unlink(path.name, dir_fd=descriptor)


def extract_subtitle_cues(path: Path, subtitles: list[dict], expected: dict,
                          reference: Path | None, *, timeout: int) -> dict[str, list[dict]]:
    prepared = read_subtitle_reference(reference, expected)
    if not subtitles:
        return {}
    parser = subtitle_parser()
    # check_counts in probe_media and the reference read established this for selected subtitles.
    assert reference is not None
    if any(stream.get("codec_name") != "subrip" for stream in subtitles):
        raise MediaError("Final subtitle is not the verified SubRip stream")
    # Read a feature-length container once for all subtitles. The input
    # size budgets a conservative local scan without a short-clip-only
    # deadline; output files remain bounded by the kernel and parser.
    # Only explicit cleanup may retire these paths. A finalizer must
    # not unlink a live extractor's outputs after both waits failed.
    cues: dict[str, list[dict]] = {}
    owners: list[subprocess.Popen[bytes] | None] = []
    workspace = tempfile.TemporaryDirectory(prefix=".arte-cues-", dir=reference.parent, delete=False)

    def cleanup_extraction() -> None:
        if any(child is None or child.returncode is None for child in owners):
            # The engine retains the enclosing private directory until
            # the session supervisor confirms there are no consumers.
            raise OSError(errno.EBUSY, "Subtitle extractor exit is unconfirmed")
        workspace.cleanup()

    with release_media_resource(cleanup_extraction, "Media subtitle workspace cleanup"):
        outputs = [Path(workspace.name) / f"{index}.srt" for index in range(len(subtitles))]
        arguments = ["-nostdin", "-y", "-copyts", "-i", str(path)]
        for index, output in enumerate(outputs):
            descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
            arguments.extend(["-map", f"0:s:{index}", "-c:s", "copy", "-f", "srt", str(output)])
        run_media_tool("ffmpeg", arguments, timeout=timeout, output_file_limit=MAX_SUBTITLE_BYTES,
                       watched_outputs=outputs, output_owners=owners)
        total = 0
        for output, track in zip(outputs, prepared["tracks"]):
            with private_media_stream(output, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, "rb") as handle:
                payload = read_private_payload(handle, MAX_SUBTITLE_BYTES, "Extracted subtitle is not a bounded private file")
            total += len(payload)
            if len(payload) > MAX_SUBTITLE_BYTES or total > 64 * 1024 * 1024:
                raise MediaError("Extracted subtitles exceed the size limit")
            cues[track["id"]] = parse_subtitle_cues(parser, payload)
    return cues


def probe_media(path: Path, expected: dict, *, source: bool = False, reference: Path | None = None) -> dict:
    checked_expected(expected)
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size <= 0:
        raise MediaError("Output must be a nonempty regular media file")
    identity = file_identity(metadata)
    fields = ("stream=index,codec_type,codec_name,start_time,duration,time_base,sample_rate,initial_padding:"
              "stream_tags:stream_disposition:format=start_time,duration:format_tags")
    if not source:
        # The final remux drops all chapters. Only ask for their IDs in the same bounded probe.
        fields += ":chapter=id"
    result = run_probe(["-show_streams", "-show_format", "-show_entries", fields, str(path)])
    video, audio, subtitles = check_counts(result, expected, source=source)
    video_duration = duration_from_stream(video[0])
    if video_duration is None:
        video_duration = decimal_value(expected["video"].get("duration"), positive=True)
    if video_duration is None:
        raise MediaError("Video duration is unavailable for per-stream validation")
    result["packet_evidence"] = {}
    # In a multiplexed MKV, seeking an unindexed audio stream or finding a
    # sparse subtitle packet can require a scan of the entire container.
    scan_timeout = min(1800, 60 + metadata.st_size // (4 * 1024 * 1024))
    for stream, selected in zip([*video, *audio], [expected["video"], *expected["audio"]]):
        tail_timeout = scan_timeout if stream["codec_type"] == "audio" else 15
        result["packet_evidence"][str(stream["index"])] = stream_evidence(
            path, stream, selected, video_duration, tail_timeout=tail_timeout)
    for stream in subtitles:
        packets = run_probe([
            "-select_streams", str(stream["index"]), "-read_intervals", "%+#1",
            "-show_packets", "-show_entries", "packet=pts_time,size", str(path),
        ], timeout=scan_timeout).get("packets", [])
        present = any(packet_bytes(packet) > 0 for packet in packets)
        result["packet_evidence"][str(stream["index"])] = {"count": int(present)}
    if not source:
        result["subtitle_cues"] = extract_subtitle_cues(path, subtitles, expected, reference, timeout=scan_timeout)
    if identity != file_identity(path.lstat()):
        raise MediaError("Output changed during validation")
    result["media_identity"] = identity
    return result


def checked_packet_evidence(probe: dict) -> dict:
    """Match one object to every distinct index already verified by check_counts."""
    evidence = probe.get("packet_evidence")
    streams = probe["streams"]
    if (not isinstance(evidence, dict) or len(evidence) != len(streams)
            or any(not isinstance(evidence.get(str(stream["index"])), dict) for stream in streams)):
        raise MediaError("Packet evidence does not match the stream inventory")
    return evidence


def valid_output_tags(tags: object, allowed: set[str]) -> bool:
    """FFprobe tags are text. Case variants must not hide a second value."""
    if not isinstance(tags, dict) or len(tags) > len(allowed):
        return False
    seen: set[str] = set()
    for key, value in tags.items():
        if not isinstance(key, str) or not isinstance(value, str):
            return False
        name = key.lower()
        if name not in allowed or name in seen:
            return False
        seen.add(name)
    return True


def check_final_tracks(audio: list[dict], subtitles: list[dict], expected: dict, evidence: dict) -> None:
    """Check selected tracks after validating counts, dispositions and packet inventory."""
    for kind, streams, selected in (("audio", audio, expected["audio"]),
                                    ("subtitle", subtitles, expected["subtitles"])):
        for stream, track in zip(streams, selected):
            disposition = stream.get("disposition", {})
            tags = checked_track_tags(stream, track["language"], source=False)
            if kind == "subtitle":
                # The single-packet probe stores int(present), not an arbitrary count.
                count = evidence[str(stream["index"])].get("count", 0)
                if type(count) is not int or count not in (0, 1):
                    raise MediaError("Selected subtitle packet evidence is invalid")
                if count == 0:
                    raise MediaError("Selected subtitle contains no packets")
            if tags.get("title") != track["title"]:
                raise MediaError("Output track title differs from the selection")
            default = disposition.get("default", 0)
            if type(default) is not int or default != int(track["default"]):
                raise MediaError("Output default track disposition differs from the selection")
            forced = disposition.get("forced", 0)
            if type(forced) is not int or forced != int(track["role"] == "forced"):
                raise MediaError(f"Output forced {kind} disposition differs from the selection")


def check_final_subtitle_cues(cues: object, prepared: dict) -> None:
    """Match all track IDs before checking dialogue and exact cue times."""
    if not isinstance(cues, dict) or cues.keys() != {track["id"] for track in prepared["tracks"]}:
        raise MediaError("Final subtitle reference inventory changed")
    for track in prepared["tracks"]:
        actual = cues.get(track["id"])
        if not has_integer_cue_times(actual) or actual != track["cues"]:
            raise MediaError("Final subtitle cues differ in count, text or exact millisecond timing")


def check_final_metadata(probe: dict, video: list[dict], audio: list[dict], subtitles: list[dict]) -> None:
    """Check the final container and streams after check_final_tracks and any baseline comparison."""
    video_default = video[0].get("disposition", {}).get("default", 0)
    if type(video_default) is not int or video_default != 1:
        raise MediaError("Output video default disposition is invalid")
    container = probe.get("format", {})
    format_tags = container.get("tags", {}) if isinstance(container, dict) else None
    if not valid_output_tags(format_tags, {"encoder"}):
        raise MediaError("Output retains unexpected extraction metadata")
    if probe.get("chapters", []) != []:
        raise MediaError("Output retains chapters or has an invalid chapter inventory")
    video_tags = {"duration", "encoder"}
    track_tags = video_tags.union(("language", "title"))
    for stream in [*video, *audio, *subtitles]:
        allowed = video_tags if stream["codec_type"] == "video" else track_tags
        if not valid_output_tags(stream.get("tags", {}), allowed):
            raise MediaError("Output retains unexpected stream metadata")
        # check_final_tracks matched the non-video default and forced bits.
        for flag, value in stream.get("disposition", {}).items():
            if flag == "default" or (flag == "forced" and stream["codec_type"] != "video"):
                continue
            if not is_zero_disposition(value):
                raise MediaError("Output retains an unexpected stream disposition")


def validate_media(probe: dict, expected: dict, plan: dict, *, source: bool = False,
                   baseline: dict | None = None, reference: Path | None = None,
                   components: dict | None = None) -> None:
    validate_provenance(plan, expected)
    video, audio, subtitles = check_counts(probe, expected, source=source)
    evidence = checked_packet_evidence(probe)
    if components is not None:
        _, original_streams = validate_component_records(components, expected, plan)
        compare_clocks([*video, *audio], evidence, original_streams, checked_packet_evidence(components))
    video_duration = decimal_value(evidence[str(video[0]["index"])].get("duration"), positive=True)
    if video_duration is None:
        raise MediaError("Output has no usable video duration")
    for stream, selected in zip([*video, *audio], [expected["video"], *expected["audio"]]):
        packet = evidence[str(stream["index"])]
        if packet.get("tail_complete") is not True:
            raise MediaError("Stream has no complete end-of-stream packet evidence")
        actual = decimal_value(packet.get("duration"), positive=True)
        requested = decimal_value(selected.get("duration"), positive=True) or video_duration
        if actual is None or abs(actual - requested) > tolerance(requested):
            raise MediaError("Video or audio duration differs from its selected source")
        if abs(actual - video_duration) > tolerance(video_duration):
            raise MediaError("Audio and video durations are inconsistent")
        end = decimal_value(packet.get("end"))
        target = decimal_value(packet.get("target"))
        start = stream_start(stream)
        target_duration = max(actual, requested)
        required_target = start + target_duration - tolerance(target_duration)
        if target != required_target:
            raise MediaError("Packet evidence does not match the requested stream duration")
        if type(packet.get("count")) is not int or packet["count"] <= 0 or end is None or target is None or end < target:
            raise MediaError("Video or audio packets end before the required duration")
    if not source:
        check_final_tracks(audio, subtitles, expected, evidence)
        prepared = read_subtitle_reference(reference, expected)
        check_final_subtitle_cues(probe.get("subtitle_cues", {}), prepared)
        if baseline is not None:
            source_video, source_audio, _ = check_counts(baseline, expected, source=True)
            compare_clocks([*video, *audio], evidence, [*source_video, *source_audio], checked_packet_evidence(baseline))
        check_final_metadata(probe, video, audio, subtitles)


def initial_packet_clocks(evidence: dict) -> list[tuple[Decimal, Decimal | None]]:
    packets = evidence.get("head_timestamps")
    if not isinstance(packets, list) or not packets:
        raise MediaError("Initial packet clock evidence is unavailable")
    clocks = []
    for packet in packets:
        if not isinstance(packet, dict):
            raise MediaError("Invalid initial packet clock")
        pts = decimal_value(packet.get("pts"))
        dts = decimal_value(packet.get("dts"))
        if pts is None or (packet.get("dts") is not None and dts is None):
            raise MediaError("Invalid initial packet clock")
        clocks.append((pts, dts))
    return sorted(clocks, key=lambda clock: clock[0])


def pair_initial_packet_clocks(old, new, allowance):
    """Pair sorted packet occurrences; only the two edges can differ in count."""
    low = max(old[0][0], new[0][0]) + allowance
    high = min(old[-1][0], new[-1][0]) - allowance

    def ordered_pairs(left, right, width, *, inner=False, anchors=()):
        # The earliest eligible point leaves the largest remaining suffix.
        position = 0
        pairs = []
        for index, (pts, _) in enumerate(left):
            if inner and not low < pts < high:
                continue
            lower, upper = pts - width, pts + width
            if anchors:
                # A non-exact pair may touch an exact timestamp but cannot
                # straddle it. Both endpoints still move monotonically.
                first = bisect_left(anchors, pts)
                last = bisect_right(anchors, pts)
                if first:
                    lower = max(lower, anchors[first - 1])
                if last < len(anchors):
                    upper = min(upper, anchors[last])
            while position < len(right) and right[position][0] < lower:
                position += 1
            if position < len(right) and right[position][0] <= upper:
                pairs.append((index, position))
                position += 1
            elif inner:
                return None
        return pairs

    def cover(left_pairs, right_pairs):
        # Retain every left endpoint of the first matching and every right
        # endpoint of the second. Each alternating path starts at a missing
        # right endpoint. The paths are disjoint and visited once.
        partners = dict(left_pairs)
        from_right = {j: i for i, j in right_pairs}
        for target in from_right.keys() - set(partners.values()):
            while target in from_right:
                i = from_right[target]
                displaced = partners.get(i)
                partners[i] = target
                if displaced is None:
                    break
                target = displaced
        return partners.items()

    def window(left, right, anchors=()):
        maximum = ordered_pairs(left, right, allowance, anchors=anchors)
        if len(maximum) == len(left) == len(right):
            return maximum
        source_required = ordered_pairs(left, right, allowance, inner=True, anchors=anchors)
        if source_required is None:
            raise MediaError("Source packet timestamps have no complete corresponding window")
        output_required = ordered_pairs(right, left, allowance, inner=True, anchors=anchors)
        if output_required is None:
            raise MediaError("Presentation timestamps changed within the initial packet window")
        with_output = cover(maximum, ((i, j) for j, i in output_required))
        chosen = dict(cover(source_required, with_output))
        # Sorted matching keeps each selected endpoint. Uncrossing two
        # admissible PTS pairs preserves the bound on both differences.
        return list(zip(sorted(chosen), sorted(chosen.values())))

    def choose(old, new):
        selected = window(old, new)
        if not selected:
            return ()
        if len(selected) == len(old) == len(new):
            return zip(old, new)
        exact = ordered_pairs(old, new, Decimal(0))
        if not exact:
            return ((old[i], new[j]) for i, j in selected)

        # Reserve the common multiplicity at each PTS, not a particular
        # occurrence. Equal timestamps can supply neighbours on either side.
        anchors = [old[i][0] for i, _ in exact]
        left = {i for i, _ in exact}
        right = {j for _, j in exact}
        rows = [i for i in range(len(old)) if i not in left]
        cols = [j for j in range(len(new)) if j not in right]
        try:
            extra = window([old[i] for i in rows], [new[j] for j in cols], anchors)
        except MediaError:
            pass
        else:
            if len(exact) + len(extra) == len(selected):
                left.update(rows[i] for i, _ in extra)
                right.update(cols[j] for _, j in extra)
                # Reinsert common packets in presentation order, keeping the
                # original order of the decode clocks for tied timestamps.
                selected = list(zip(sorted(left), sorted(right)))
                if set(exact).issubset(selected):
                    return ((old[i], new[j]) for i, j in selected)

        # Moving an exact match to another occurrence also needs the
        # ambiguity check, even if the common multiplicities all fit.
        # A neighbouring PTS must not certify a known DTS that another nearby
        # presentation timestamp could contradict. Track the range of known decode clocks in
        # the moving one-tick PTS window; each index enters and leaves once.
        smallest, largest = deque(), deque()
        position = 0
        for pts, right_dts in new:
            while position < len(old) and old[position][0] <= pts + allowance:
                left_dts = old[position][1]
                if left_dts is not None:
                    while smallest and old[smallest[-1]][1] >= left_dts:
                        smallest.pop()
                    while largest and old[largest[-1]][1] <= left_dts:
                        largest.pop()
                    smallest.append(position)
                    largest.append(position)
                position += 1
            for queue in (smallest, largest):
                while queue and old[queue[0]][0] < pts - allowance:
                    queue.popleft()
            if right_dts is not None and smallest and (old[smallest[0]][1] < right_dts - allowance
                                                       or old[largest[0]][1] > right_dts + allowance):
                raise MediaError("Packet decode timestamps cannot be attributed within the initial packet window")
        return ((old[i], new[j]) for i, j in selected)

    if len(old) == len(new) and all(abs(a[0] - b[0]) <= allowance for a, b in zip(old, new)):
        # Every position must be paired at maximal cardinality, in order.
        return zip(old, new)

    # A gap wider than one tick disconnects the data on its two sides. An
    # ambiguous edge in one part cannot invalidate known DTS in another.
    result = []
    old_start = new_start = 0
    previous = None
    for pts in merge((row[0] for row in old), (row[0] for row in new)):
        if previous is not None and pts - previous > allowance:
            i = bisect_left(old, pts, lo=old_start, key=itemgetter(0))
            j = bisect_left(new, pts, lo=new_start, key=itemgetter(0))
            result.extend(choose(old[old_start:i], new[new_start:j]))
            old_start, new_start = i, j
        previous = pts
    result.extend(choose(old[old_start:], new[new_start:]))
    if not result:
        raise MediaError("Source packet timestamps have no complete corresponding window")
    return result


def check_initial_window_end(before, after, old, new, allowance) -> None:
    """A lost suffix must not shrink the entire region required to match."""
    limit = min(old[0][0], new[0][0]) + 5 - 2 * allowance
    if abs(old[-1][0] - new[-1][0]) <= allowance:
        return
    covered_until = min(old[-1][0], new[-1][0]) + allowance
    longer = before if old[-1][0] > new[-1][0] else after
    # The five-second FFprobe read can stop on the first packet at its
    # boundary. Inspect validated PTS in read order: reordered video may
    # still contain lower timestamps after that packet in the other read.
    for packet in longer["head_timestamps"]:
        pts = Decimal(str(packet["pts"]))
        if pts > covered_until:
            if pts < limit:
                raise MediaError("The initial packet window ends early")
            break


def check_terminal_clocks(before: dict, after: dict, allowance: Decimal) -> None:
    """Verify terminal PTS and any available DTS before considering end-time exceptions."""
    old_terminal = before.get("terminal_packet")
    new_terminal = after.get("terminal_packet")
    if not isinstance(old_terminal, dict) or not isinstance(new_terminal, dict):
        raise MediaError("The terminal packet presentation timestamps changed or are unavailable")
    old_pts, new_pts = decimal_value(old_terminal.get("pts")), decimal_value(new_terminal.get("pts"))
    if old_pts is None or new_pts is None or abs(old_pts - new_pts) > allowance:
        raise MediaError("The terminal packet presentation timestamps changed or are unavailable")
    old_dts, new_dts = decimal_value(old_terminal.get("dts")), decimal_value(new_terminal.get("dts"))
    if ((old_terminal.get("dts") is not None and old_dts is None)
            or (new_terminal.get("dts") is not None and new_dts is None)):
        raise MediaError("Invalid terminal packet decode timestamp")
    if old_dts is not None and new_dts is not None and abs(old_dts - new_dts) > allowance:
        raise MediaError("The terminal packet decode timestamps changed")


def check_stream_boundaries(previous: dict, stream: dict, before: dict, after: dict, allowance: Decimal) -> None:
    """Compare stream endpoints, allowing only verified final-packet rounding or padding."""
    kind = stream.get("codec_type")
    if kind not in ("video", "audio"):
        kind = "media"
    for key, boundary in (("first_pts_time", "beginning"), ("end", "end")):
        left, right = decimal_value(before.get(key)), decimal_value(after.get(key))
        if left is None or right is None:
            raise MediaError(f"Output {kind} {boundary} timestamp is unavailable")
        drift = abs(left - right)
        if drift > allowance:
            if key == "end" and rounded_video_end(previous, stream, before, after):
                continue
            if key == "end" and aac_partial_terminal_frame(previous, stream, before, after, allowance):
                continue
            delta_ms = drift * 1000
            difference = f"{delta_ms:.3f}" if delta_ms <= 1000000 else "more than 1000000"
            raise MediaError(f"Output {kind} timestamps changed at the {boundary} ({difference} ms difference from the source clock)")


def check_initial_clocks(before: dict, after: dict, allowance: Decimal) -> None:
    """Compare known decode times and check that the initial window is complete."""
    old = initial_packet_clocks(before)
    new = initial_packet_clocks(after)
    compared_dts = False
    for (_, left), (_, right) in pair_initial_packet_clocks(old, new, allowance):
        # Matroska may omit DTS for reordered B-frames.
        if left is not None and right is not None:
            compared_dts = True
            if abs(left - right) > allowance:
                raise MediaError("Packet decode timestamps changed for corresponding packets")
    if (not compared_dts and any(dts is not None for _, dts in old)
            and any(dts is not None for _, dts in new)):
        raise MediaError("Known decode timestamps could not be compared")
    check_initial_window_end(before, after, old, new, allowance)


def compare_clocks(streams: list[dict], evidence: dict, originals: list[dict], source_evidence: dict) -> None:
    """Check each track in order, preserving the first failed timing check."""
    for stream, previous in zip(streams, originals):
        codec = previous.get("codec_name")
        if (not isinstance(codec, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", codec)
                or codec.lower() in {"unknown", "none"}):
            raise MediaError("Source codec identity is unavailable for copy-only assembly")
        if stream.get("codec_name") != codec:
            raise MediaError("Codec changed during the copy-only assembly")
        before = source_evidence.get(str(previous["index"]), {})
        after = evidence.get(str(stream["index"]), {})
        if before.get("tail_complete") is not True or after.get("tail_complete") is not True:
            raise MediaError("Source or output has no complete end-of-stream packet evidence")
        allowance = clock_tolerance(stream, previous)
        check_terminal_clocks(before, after, allowance)
        check_stream_boundaries(previous, stream, before, after, allowance)
        check_initial_clocks(before, after, allowance)


def same_terminal_payload(old: dict, new: dict) -> bool:
    """Require a unique last PTS and matching nonempty packet identity."""
    if old.get("tied_pts", False) is not False or new.get("tied_pts", False) is not False:
        return False
    digest = old.get("data_hash")
    size = probe_count(old.get("size"))
    return (isinstance(digest, str) and re.fullmatch(r"SHA256:[0-9a-fA-F]{64}", digest) is not None
            and digest == new.get("data_hash") and bool(size) and size == probe_count(new.get("size")))


def rounded_video_end(original: dict, current: dict, before: dict, after: dict) -> bool:
    """Recognize the combined rounding of the PTS and duration of one copied video packet."""
    if (original.get("codec_type") != "video" or current.get("codec_type") != "video"
            or current.get("time_base") != "1/1000"):
        return False
    old, new = before["terminal_packet"], after["terminal_packet"]
    if not same_terminal_payload(old, new) or old.get("dts") is None or new.get("dts") is None:
        return False
    # check_terminal_clocks already verified both decode clocks and terminal PTS.
    old_pts, new_pts = decimal_value(old.get("pts")), decimal_value(new.get("pts"))
    old_duration = decimal_value(old.get("duration"), positive=True)
    new_duration = decimal_value(new.get("duration"), positive=True)
    old_end, new_end = decimal_value(before.get("end")), decimal_value(after.get("end"))
    old_declared = decimal_value(before.get("declared_end"))
    new_declared = decimal_value(after.get("declared_end"))
    if (old_pts is None or new_pts is None or old_duration is None or new_duration is None
            or old_end is None or new_end is None or old_declared is None or new_declared is None):
        return False
    tick = Decimal("0.001")
    return (
        new_pts % tick == 0 and 0 < old_pts - new_pts <= tick / 2
        and new_duration % tick == 0 and 0 < old_duration - new_duration < tick
        and old_end == old_pts + old_duration and new_end == new_pts + new_duration
        and abs(old_declared - old_end) <= tick and abs(new_declared - new_end) <= tick
        and abs(old_declared - new_declared) <= tick
    )


def aac_partial_terminal_frame(original: dict, current: dict, before: dict, after: dict, allowance: Decimal) -> bool:
    """Recognize an unchanged AAC frame whose final MP4 duration was partial.

    Matroska can infer a full nominal duration for this same encoded frame. A
    second copy can regenerate its DURATION tag from that nominal value. This
    does not prove identical decoder padding/trimming, and is never authority
    to change presentation/decode timestamps or accept a missing final packet.
    """
    frequency = probe_count(original.get("sample_rate"))
    if (original.get("codec_name") != "aac" or current.get("codec_name") != "aac"
            or not frequency or frequency != probe_count(current.get("sample_rate"))):
        return False
    old = before.get("terminal_packet") or {}
    new = after.get("terminal_packet") or {}
    if not same_terminal_payload(old, new):
        return False
    old_duration = decimal_value(old.get("duration"), positive=True)
    new_duration = decimal_value(new.get("duration"), positive=True)
    nominal = decimal_value(before.get("nominal_packet_duration"), positive=True)
    new_nominal = decimal_value(after.get("nominal_packet_duration"), positive=True)
    old_end, new_end = decimal_value(before.get("end")), decimal_value(after.get("end"))
    old_declared, new_declared = decimal_value(before.get("declared_end")), decimal_value(after.get("declared_end"))
    old_pts, new_pts = decimal_value(old.get("pts")), decimal_value(new.get("pts"))
    old_dts, new_dts = decimal_value(old.get("dts")), decimal_value(new.get("dts"))
    if (old_duration is None or new_duration is None or nominal is None or new_nominal is None
            or old_end is None or new_end is None or old_declared is None or new_declared is None
            or old_pts is None or new_pts is None or old_dts is None or new_dts is None):
        return False
    for evidence in (before, after):
        count = evidence.get("duration_packet_count")
        if type(count) is not int or count < 3:
            return False
    # For a sub-tick final frame the muxer can include one frame of
    # codec delay in DURATION. An initial PTS is not evidence of padding.
    samples = probe_count(current.get("initial_padding"))
    declared = (old_declared, new_end)
    if (samples and samples == probe_count(original.get("initial_padding"))
            and old_duration <= allowance / 2 and current.get("time_base") == "1/1000"):
        padding = Decimal(samples) / frequency
        if abs(padding - nominal) <= allowance:
            declared = (*declared, new_end + padding)
    return (
        old_duration < nominal - allowance
        and abs(old_pts - new_pts) <= allowance
        and abs(old_dts - new_dts) <= allowance
        and abs(nominal - new_nominal) <= allowance
        and abs(new_duration - nominal) <= allowance
        and abs(old_end - (old_pts + old_duration)) <= allowance
        and abs(new_end - (new_pts + new_duration)) <= allowance
        and abs(old_declared - old_end) <= allowance
        and new_pts - allowance <= old_declared <= new_end + allowance
        and any(abs(new_declared - endpoint) <= allowance for endpoint in declared)
    )


def clock_tolerance(current: dict, original: dict) -> Decimal:
    ticks = []
    for stream in (current, original):
        value = stream.get("time_base")
        fields = value.split("/") if isinstance(value, str) else []
        if len(fields) != 2 or any(len(part) > 12 or not part.isdecimal() for part in fields):
            raise MediaError("Stream time base is unavailable")
        numerator, denominator = map(Decimal, fields)
        if (numerator <= 0 or denominator <= 0
                or (tick := numerator / denominator) > Decimal("0.001")):
            raise MediaError("Stream time base is too coarse for millisecond verification")
        ticks.append(tick)
    # Endpoint calculation can quantize PTS and packet duration separately.
    # Separate evidence is required for a combined change beyond this bound.
    return max(ticks)


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate private media assembly")
    commands = parser.add_subparsers(dest="command", required=True)
    audio = commands.add_parser("check-audio")
    audio.add_argument("--probe", type=Path, required=True)
    options = commands.add_parser("remux-arguments")
    options.add_argument("--expected", type=Path, required=True)
    options.add_argument("--plan", type=Path, required=True)
    options.add_argument("--reference", type=Path)
    probe = commands.add_parser("probe")
    probe.add_argument("--expected", type=Path, required=True)
    probe.add_argument("--input", type=Path, required=True)
    probe.add_argument("--output", type=Path, required=True)
    probe.add_argument("--source", action="store_true")
    probe.add_argument("--reference", type=Path)
    validate = commands.add_parser("validate")
    validate.add_argument("--expected", type=Path, required=True)
    validate.add_argument("--plan", type=Path, required=True)
    validate.add_argument("--probe", type=Path, required=True)
    validate.add_argument("--source", action="store_true")
    validate.add_argument("--baseline", type=Path)
    validate.add_argument("--reference", type=Path)
    validate.add_argument("--components", type=Path)
    components = commands.add_parser("probe-components")
    components.add_argument("--expected", type=Path, required=True)
    components.add_argument("--plan", type=Path, required=True)
    components.add_argument("--output", type=Path, required=True)
    cleanup = commands.add_parser("cleanup-components")
    cleanup.add_argument("--expected", type=Path, required=True)
    cleanup.add_argument("--plan", type=Path, required=True)
    cleanup.add_argument("--records", type=Path, required=True)
    return parser


def main() -> int:
    stream = sys.stderr
    if stream is None or getattr(stream, "closed", False) is True:
        # argparse interprets a missing diagnostic stream as stdout.
        with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stderr(sink):
            return run_cli()
    if stream is sys.__stderr__:
        # A failed buffered flush at interpreter shutdown can replace the CLI status.
        with io.FileIO(stream.fileno(), "w", closefd=False) as raw:
            with io.TextIOWrapper(raw, encoding=stream.encoding, errors=stream.errors,
                                  write_through=True) as sink, redirect_stderr(sink):
                return run_cli()
    return run_cli()


def run_cli() -> int:
    os.umask(0o077)
    args = create_parser().parse_args()
    try:
        if args.command == "check-audio":
            check_audio_only(read_private_json(args.probe))
            return 0
        expected = read_private_json(args.expected)
        if args.command == "probe-components":
            write_private_json(args.output, probe_components(read_private_json(args.plan), expected))
        elif args.command == "cleanup-components":
            cleanup_components(read_private_json(args.records), expected, read_private_json(args.plan))
        elif args.command == "probe":
            write_private_json(args.output, probe_media(args.input, expected, source=args.source, reference=args.reference))
        elif args.command == "remux-arguments":
            arguments = remux_arguments(expected, read_private_json(args.plan), args.reference)
            # Only a complete record can authorize the caller's FFmpeg invocation.
            # A complete prefix also ends in NUL. Bind the count to the same write.
            header = f"argc={len(arguments)}\0".encode("ascii")
            payload = header + b"".join(argument.encode("utf-8") + b"\0" for argument in arguments)
            if sys.stdout is None or os.write(sys.stdout.fileno(), payload) != len(payload):
                raise OSError(errno.EIO, "Incomplete remux arguments")
        else:
            validate_media(read_private_json(args.probe), expected, read_private_json(args.plan), source=args.source,
                           baseline=read_private_json(args.baseline) if args.baseline else None, reference=args.reference,
                           components=read_private_json(args.components) if args.components else None)
    except (MediaError, OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError, IndexError) as exc:
        message = str(exc) if isinstance(exc, MediaError) else "Media validation could not read valid private data"
        with suppress(OSError):
            print(f"Error [MEDIA_VALIDATION]: {message}.", file=sys.stderr)
        return 65
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
