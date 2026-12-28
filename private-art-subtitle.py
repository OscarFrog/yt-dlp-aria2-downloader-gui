# SPDX-License-Identifier: MIT
"""Verify and prepare ARTE subtitles for yt-dlp-aria2-downloader-gui.

Repository path: private-art-subtitle.py

Preserved native HLS fragments are parsed independently of FFmpeg. Their
absolute media-clock cues form the reference for conversion and final MKV
verification. Unsupported presentation or clock changes fail explicitly.
This module is deliberately non-executable; invoke it with python3.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
import hashlib
import html
import importlib.util
from itertools import pairwise
import json
from operator import itemgetter
import os
import re
import stat
import subprocess
import sys
from pathlib import Path


SPEC = importlib.util.spec_from_file_location("art_tracks", Path(__file__).with_name("private-art-tracks.py"))
if SPEC is None or SPEC.loader is None:
    raise ImportError("Cannot load the ARTE track helper")
TRACKS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TRACKS)
MAX_BYTES = 8 * 1024 * 1024
MAX_LINE_CHARS = 65536
MAX_CUES = 100000
MAX_FRAGMENTS = TRACKS.MAX_SUBTITLE_FRAGMENTS
MAX_TOTAL = 64 * 1024 * 1024
MPEGTS_WRAP = 1 << 33
# Require an empty line before consuming any extra separator lines.
# A space-only line inside a cue belongs to its text. Stop before the
# next nonblank line so indentation and cue identifiers stay intact.
BLOCK_SEPARATOR = re.compile(r"\n\n(?:[ \t\n]*\n)?")
TIMESTAMP = re.compile(r"(?:(\d{2,4}):)?([0-5]\d):([0-5]\d)([.,])(\d{3})\Z", re.ASCII)
CUE_TIMING = re.compile(r"([^ \t]+)[ \t]+-->[ \t]+([^ \t]+)(?:[ \t]+(.*))?\Z")
TAG = re.compile(r"<([^<>]*)>")
CLASS_STYLE = re.compile(r"::cue\(\.(?P<class>[A-Za-z_][A-Za-z0-9_-]*)\)\s*\{[^{}]*\}\s*", re.S)
SETTINGS = frozenset(("vertical", "line", "position", "size", "align", "region"))
BUILTIN_COLOR_CLASSES = frozenset((
    "white", "lime", "cyan", "red", "yellow", "magenta", "blue", "black",
    "bg_white", "bg_lime", "bg_cyan", "bg_red", "bg_yellow", "bg_magenta", "bg_blue", "bg_black",
))
CUE_ORDER = itemgetter("start_ms", "end_ms", "text")


class SubtitleError(Exception):
    """A controlled subtitle diagnostic without source contents or URLs."""


class JoinedTimingError(SubtitleError):
    """Two cue timings occur in the same WebVTT block."""


def timestamp_ms(value: str, *, srt: bool = False) -> int:
    match = TIMESTAMP.fullmatch(value)
    if match is None or (not srt and match[4] != "."):
        raise SubtitleError("Subtitle timestamp is invalid")
    return ((int(match[1] or 0) * 60 + int(match[2])) * 60 + int(match[3])) * 1000 + int(match[5])


def timestamp_string(value: int) -> str:
    if not isinstance(value, int) or not 0 <= value <= 9999 * 3600 * 1000:
        raise SubtitleError("Subtitle time is outside the supported range")
    hours, remaining = divmod(value, 3600000)
    minutes, remaining = divmod(remaining, 60000)
    seconds, milliseconds = divmod(remaining, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


def normalized_input(payload: bytes | str) -> str:
    if isinstance(payload, bytes):
        if len(payload) > MAX_BYTES:
            raise SubtitleError("Subtitle exceeds the size limit")
        try:
            payload = payload.decode("utf-8-sig")
        except UnicodeError as error:
            raise SubtitleError("Subtitle is not UTF-8") from error
    elif not isinstance(payload, str) or len(payload.encode("utf-8")) > MAX_BYTES:
        raise SubtitleError("Subtitle exceeds the size limit")
    payload = payload.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if "\0" in payload:
        raise SubtitleError("Subtitle contains an invalid zero byte")
    # Start on a line boundary. The last LF in the window proves all skipped lines fit.
    start = 0
    while start + MAX_LINE_CHARS < len(payload):
        end = payload.rfind("\n", start, start + MAX_LINE_CHARS + 1)
        if end < 0:
            raise SubtitleError("Subtitle line exceeds the size limit")
        start = end + 1
    return payload


def cue_text(value: str, *, srt: bool = False) -> tuple[str, str, set[str]]:
    """Return display text, SRT-safe useful markup and referenced CSS classes."""
    plain, styled, classes, stack = [], [], set(), []
    position = 0
    if srt:
        # SubRip can carry an alignment override emitted by FFmpeg. Position
        # is outside the standard-text contract; the actual words remain.
        value = re.sub(r"\{\\an[1-9]\}", "", value)
    def literal(piece):
        # WebVTT character references are decoded once. SubRip players do not
        # consistently decode HTML entities: '&amp;' can literally display as
        # six characters, so SRT comparison and emission preserve literal '&'.
        decoded = piece if srt else html.unescape(piece)
        if "<" in decoded or ">" in decoded:
            raise SubtitleError("Subtitle contains literal angle brackets that standard SRT cannot preserve consistently; this text presentation is unsupported")
        return decoded
    for match in TAG.finditer(value):
        piece = literal(value[position:match.start()])
        plain.append(piece)
        styled.append(piece)
        token = match[1]
        closing = token.startswith("/")
        token = token[1:] if closing else token
        if token in ("b", "i", "u"):
            kind = token
            if closing:
                if not stack or stack.pop() != kind:
                    raise SubtitleError("Subtitle has unbalanced text markup")
            else:
                stack.append(kind)
            styled.append("<" + ("/" if closing else "") + kind + ">")
        elif token == "c" or token.startswith("c.") or token == "v" or token.startswith("v ") or token == "lang" or token.startswith("lang "):
            kind = token.split(" ", 1)[0].split(".", 1)[0]
            if closing:
                if not stack or stack.pop() != kind:
                    raise SubtitleError("Subtitle has unbalanced annotation markup")
            else:
                stack.append(kind)
                if kind == "c":
                    found = token.split(".")[1:]
                    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", item) for item in found):
                        raise SubtitleError("Subtitle class annotation is invalid")
                    classes.update(found)
        elif srt and (token.startswith("font ") or token == "font"):
            # FFmpeg may use font tags for ordinary text styling. Comparison
            # concerns displayed text; source active CSS is rejected earlier.
            pass
        else:
            raise SubtitleError("Subtitle uses unsupported active markup (ruby, karaoke or another tag); select a standard text track")
        position = match.end()
    piece = literal(value[position:])
    plain.append(piece)
    styled.append(piece)
    if stack:
        raise SubtitleError("Subtitle has unclosed text markup")
    return "".join(plain), "".join(styled), classes


def parse_settings(value: str) -> dict:
    result = {}
    for item in value.split():
        key, _, content = item.partition(":")
        if not 1 <= len(content) <= 128 or key not in SETTINGS or key in result:
            raise SubtitleError("Subtitle cue settings are invalid or unsupported")
        result[key] = content
    return result


def parse_webvtt(payload: bytes | str, *, track_styles: set[str] | None = None,
                 track_uses: set[str] | None = None) -> dict:
    value = normalized_input(payload)
    blocks = BLOCK_SEPARATOR.split(value.rstrip("\n"))
    if not TRACKS.WEBVTT_HEADER.match(value):
        raise SubtitleError("Source is not a WebVTT file")
    mapping = None
    for line in blocks[0].split("\n")[1:]:
        if line.startswith("X-TIMESTAMP-MAP="):
            if mapping is not None:
                raise SubtitleError("Subtitle repeats its timestamp map")
            fields = line.partition("=")[2].split(",")
            entries = {}
            for field in fields:
                key, separator, data = field.strip().partition(":")
                if not separator or key in entries:
                    raise SubtitleError("Subtitle timestamp map is invalid")
                entries[key] = data
            if set(entries) != {"LOCAL", "MPEGTS"} or not re.fullmatch(r"[0-9]{1,10}", entries["MPEGTS"]):
                raise SubtitleError("Subtitle timestamp map is invalid")
            ticks = int(entries["MPEGTS"])
            if ticks >= MPEGTS_WRAP:
                raise SubtitleError("Subtitle MPEGTS exceeds its 33-bit range")
            mapping = {"local_ms": timestamp_ms(entries["LOCAL"]), "mpegts": ticks}
        elif "-->" in line or ":" not in line:
            raise SubtitleError("WebVTT header is malformed")
    cues, styles, regions, used_classes = [], [], [], set()
    for block in blocks[1:]:
        if not block.strip():
            continue
        lines = block.split("\n")
        # A timing line can follow an identifier such as NOTE or REGION.
        # Never discard a block containing a timing arrow as metadata.
        first = lines[0].strip() if "-->" not in block else ""
        if first == "NOTE" or first.startswith("NOTE ") or first.startswith("NOTE\t"):
            continue
        if first in ("STYLE", "REGION"):
            if cues:
                raise SubtitleError("WebVTT presentation block appears after a cue")
            (styles if first == "STYLE" else regions).append("\n".join(lines[1:]))
            continue
        cue_id = None
        if "-->" not in lines[0]:
            cue_id = lines.pop(0)
        if not lines:
            raise SubtitleError("WebVTT cue has no timing line")
        match = CUE_TIMING.fullmatch(lines.pop(0))
        if match is None:
            raise SubtitleError("WebVTT cue timing is malformed")
        start, end = timestamp_ms(match[1]), timestamp_ms(match[2])
        if end <= start:
            raise SubtitleError("WebVTT cue duration is invalid")
        settings = parse_settings(match[3] or "")
        if "region" in settings:
            raise SubtitleError("Subtitle uses an active REGION; standard SRT cannot preserve it")
        if any("-->" in line and CUE_TIMING.fullmatch(line) for line in lines):
            raise JoinedTimingError("WebVTT cue timings lack an empty separator line")
        text, styled, classes = cue_text("\n".join(lines))
        used_classes.update(classes)
        cues.append({"start_ms": start, "end_ms": end, "text": text, "markup": styled,
                     "id": cue_id, "settings": settings})
        if len(cues) > MAX_CUES:
            raise SubtitleError("Subtitle has too many cues")
    for style in styles:
        # CLASS_STYLE consumes trailing whitespace after each rule.
        # Only a wholly blank block needs a separate check.
        if style.isspace():
            continue
        position = 0
        while position < len(style):
            match = CLASS_STYLE.match(style, position)
            if match is None:
                raise SubtitleError("Subtitle uses active or unsupported CSS; standard SRT cannot preserve it")
            if match["class"] in used_classes:
                raise SubtitleError("Subtitle references an active STYLE class; standard SRT cannot preserve it")
            if track_styles is not None:
                track_styles.add(match["class"])
            position = match.end()
    # WebVTT also defines built-in color classes without an explicit STYLE.
    if not used_classes.isdisjoint(BUILTIN_COLOR_CLASSES):
        raise SubtitleError("Subtitle uses an active color class; standard SRT cannot preserve it")
    if track_uses is not None:
        track_uses.update(used_classes)
    return {"cues": cues, "timestamp_map": mapping, "styles": styles, "regions": regions,
            "positioning_dropped": any(cue["settings"] for cue in cues)}


def normalized_cues(cues: list[dict], *, offset_ms: int = 0) -> list[dict]:
    result: list[dict] = []
    for cue in cues:
        start_ms, end_ms = cue["start_ms"], cue["end_ms"]
        if offset_ms:
            start_ms += offset_ms
            end_ms += offset_ms
        result.append({"start_ms": start_ms, "end_ms": end_ms, "text": cue["text"]})
    result.sort(key=CUE_ORDER)
    return result


def parse_srt(payload: bytes | str) -> list[dict]:
    value = normalized_input(payload)
    if not value.strip():
        return []
    result: list[dict[str, int | str]] = []
    for block in BLOCK_SEPARATOR.split(value.rstrip("\n")):
        if not block.strip():
            continue
        lines = block.split("\n", 2)
        if re.fullmatch(r"\d{1,9}", lines[0].strip()):
            lines.pop(0)
        if not lines:
            raise SubtitleError("SRT cue has no timing")
        match = CUE_TIMING.fullmatch(lines.pop(0))
        if match is None:
            raise SubtitleError("SRT cue timing is malformed")
        start, end = timestamp_ms(match[1], srt=True), timestamp_ms(match[2], srt=True)
        if end <= start:
            raise SubtitleError("SRT cue duration is invalid")
        text, _markup, _classes = cue_text("\n".join(lines), srt=True)
        result.append({"start_ms": start, "end_ms": end, "text": text})
        if len(result) > MAX_CUES:
            raise SubtitleError("SRT exceeds the cue limit")
    result.sort(key=CUE_ORDER)
    return result


def serialize_srt(cues: list[dict]) -> bytes:
    blocks = []
    for index, cue in enumerate(sorted(cues, key=CUE_ORDER), 1):
        blocks.append(f'{index}\n{timestamp_string(cue["start_ms"])} --> {timestamp_string(cue["end_ms"])}\n{cue.get("markup", cue["text"])}')
    return ("\n\n".join(blocks) + ("\n\n" if blocks else "")).encode()


def playlist_structure(manifest: str) -> dict:
    try:
        segments = TRACKS.subtitle_segments(manifest)
    except TRACKS.ArteError as error:
        raise SubtitleError(str(error)) from error
    return {"count": len(segments), "discontinuities": [flag for _, flag in segments]}


def normalize_fragments(fragments: list[dict], discontinuities=None) -> tuple[list[dict], dict]:
    """Map raw local cues to the common 90 kHz media clock exactly once."""
    if not fragments or len(fragments) > MAX_FRAGMENTS:
        raise SubtitleError("Subtitle raw fragments are missing or excessive")
    discontinuities = discontinuities or [False] * len(fragments)
    if len(discontinuities) != len(fragments):
        raise SubtitleError("Subtitle discontinuity inventory is inconsistent")
    result, previous_keys, previous_mpegts, wrap, first_offset = [], Counter(), None, 0, None
    previous_mapped = pending_discontinuity = False
    for index, fragment in enumerate(fragments):
        if index and discontinuities[index]:
            pending_discontinuity = True
        mapped = fragment["timestamp_map"] is not None
        if not mapped and not fragment["cues"]:
            # An empty segment breaks adjacency, but supplies no clock sample.
            previous_keys.clear()
            continue
        mapping = fragment["timestamp_map"] or {"local_ms": 0, "mpegts": 0}
        mpegts = mapping["mpegts"]
        if previous_mpegts is not None:
            # Only a short forward step on the 33-bit clock is unambiguous.
            # A large apparent advance can be a small backward step across zero.
            delta = mpegts - previous_mpegts
            if delta < -(MPEGTS_WRAP // 2) and mapped and previous_mapped:
                wrap += MPEGTS_WRAP
            elif delta < 0 or delta >= MPEGTS_WRAP // 2:
                raise SubtitleError("Subtitle clock resets or jumps without a common anchor; this discontinuity is unsupported")
        if pending_discontinuity and not (mapped and previous_mapped):
            raise SubtitleError("Subtitle discontinuity lacks an explicit shared timestamp map")
        previous_mpegts, previous_mapped = mpegts, mapped
        pending_discontinuity = False
        offset = mpegts + wrap - mapping["local_ms"] * 90
        if first_offset is None:
            first_offset = offset
        current_keys = Counter()
        for original in fragment["cues"]:
            start_ticks, end_ticks = original["start_ms"] * 90 + offset, original["end_ms"] * 90 + offset
            if start_ticks < 0 or end_ticks <= start_ticks:
                raise SubtitleError("Subtitle maps outside the supported common media clock")
            if len(fragments) > 1:
                # Compare neighbouring fragments on the source clock. Rounding
                # to SRT milliseconds can collapse two distinct intervals.
                key = (original["id"], start_ticks, end_ticks, original["text"], original["markup"],
                       json.dumps(original["settings"], sort_keys=True))
                current_keys[key] += 1
                if current_keys[key] <= previous_keys[key]:
                    continue
            cue = dict(original)
            cue["start_ms"], cue["end_ms"] = (start_ticks + 45) // 90, (end_ticks + 45) // 90
            result.append(cue)
        previous_keys = current_keys
        if len(result) > MAX_CUES:
            raise SubtitleError("Subtitle assembled cue count exceeds the limit")
    return result, {"clock": "mpegts-90000", "first_offset_ticks": first_offset or 0,
                    "wrap_ticks": wrap, "fragments": len(fragments),
                    "mapping_applied": "raw-fragment-once", "discontinuities": sum(bool(item) for item in discontinuities)}


@contextmanager
def owned_descriptor(descriptor: int) -> Iterator[int]:
    """Close once, propagating a close error only when processing succeeded."""
    try:
        yield descriptor
    except BaseException as primary:
        TRACKS.close_after_error(descriptor, primary)
        raise
    else:
        os.close(descriptor)


def read_private_bytes(path: Path) -> bytes:
    parent = TRACKS.private_parent(path)
    try:
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=parent)
    except BaseException:
        with suppress(OSError):
            os.close(parent)
        raise
    with owned_descriptor(descriptor):
        os.close(parent)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077 or metadata.st_nlink != 1 or metadata.st_size > MAX_BYTES:
            raise SubtitleError("Subtitle source must be a bounded private regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            payload = source.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            raise SubtitleError("Subtitle source exceeds the byte limit")
        return payload


def write_private_bytes(path: Path, payload: bytes) -> None:
    if len(payload) > MAX_BYTES:
        raise SubtitleError("Prepared subtitle exceeds the byte limit")
    with owned_descriptor(TRACKS.private_parent(path)) as parent:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        with owned_descriptor(os.open(path.name, flags, 0o600, dir_fd=parent)) as descriptor:
            remaining = memoryview(payload)
            while remaining:
                count = os.write(descriptor, remaining)
                if not count:
                    raise SubtitleError("Prepared subtitle write made no progress")
                remaining = remaining[count:]


def ffmpeg_convert(binary: str, source: Path, destination: Path, *, copy_srt: bool = False) -> bool:
    """Convert WebVTT or check the remuxer's SRT input path under the same limits."""
    with owned_descriptor(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)) as source_fd:
        metadata = os.fstat(source_fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077 or metadata.st_size > MAX_BYTES:
            raise SubtitleError("Conversion source is no longer a private regular file")
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        with owned_descriptor(os.open(destination, flags, 0o600)) as output_fd:
            if copy_srt:
                input_options, codec = ["-copyts", "-f", "srt"], "copy"
            else:
                input_options, codec = ["-f", "webvtt"], "srt"
            try:
                result = subprocess.run([binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
                                         *input_options, "-i", f"/proc/self/fd/{source_fd}", "-map", "0:s:0", "-c:s", codec,
                                         "-f", "srt", "-y", f"/proc/self/fd/{output_fd}"],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        pass_fds=(source_fd, output_fd), timeout=30, check=False)
            except subprocess.TimeoutExpired:
                raise SubtitleError("Subtitle conversion exceeded its deadline") from None
            return result.returncode == 0


def ffmpeg_capability(binary: str, directory: Path) -> bool:
    # Test the installed binary's behavior; version strings cannot establish
    # whether its WebVTT decoder stops at STYLE and returns a zero-byte SRT.
    # Some builds drop cues whose ID starts with NOTE or emit a literal
    # \h for a non-breaking space. Check both before converting any track.
    fixture = (b"WEBVTT\n\nSTYLE\n::cue(.unused) { color: red; }\n\nREGION\nid:unused\nwidth:40%\n\n"
               b"NOTE capability probe\n\nprobe-one\n00:00:46.080 --> 00:00:47.125\n"
               b"Hello &amp; <i>world</i>\nsecond line\n\nNOTE probe-two\n00:00:47.000 --> 00:00:48.001\n"
               b"Overlap&nbsp;? L&#39;&eacute;t&eacute; &quot;A&#160;B&#xA0;C&quot;\n")
    source, output = directory / "capability.vtt", directory / "capability.srt"
    write_private_bytes(source, fixture)
    expected = normalized_cues(parse_webvtt(fixture)["cues"])
    try:
        if not ffmpeg_convert(binary, source, output):
            return False
        return parse_srt(read_private_bytes(output)) == expected
    except SubtitleError:
        return False


def verify_native_join(payload: bytes, fragments: list[dict], boundaries: set[int]) -> None:
    """Prove that inserting missing block separators alone restores the raw cues."""
    expected = []
    joins = set()
    for index, fragment in enumerate(fragments):
        # Empty fragments contribute no cue to the native merge. The missing
        # separator belongs before the next cue, even several fragments later.
        if index in boundaries:
            joins.add(len(expected))
        expected.extend(fragment["cues"])
        if len(expected) > MAX_CUES:
            raise SubtitleError("Subtitle joined cue inventory exceeds the limit")
    # No join is possible if all remaining fragments were empty.
    joins.discard(len(expected))
    lines = normalized_input(payload).split("\n")
    seen = 0
    for index, line in enumerate(lines):
        if "-->" not in line or not CUE_TIMING.fullmatch(line):
            continue
        if seen in joins:
            start = index - int(expected[seen]["id"] is not None)
            if start > 0 and lines[start - 1]:
                lines[start] = "\n" + lines[start]
        seen += 1
    # Reject any unrelated syntax error, clock, identity or text difference.
    repaired = parse_webvtt("\n".join(lines))
    if repaired["cues"] != expected or repaired["timestamp_map"] != fragments[0]["timestamp_map"]:
        raise SubtitleError("Subtitle joined timings differ from the preserved fragments")


def build_reference(plan: dict, expected: dict, directory: Path, *, ffmpeg: str = "ffmpeg") -> dict:
    TRACKS.validate_plan_provenance(plan, expected)
    descriptor = TRACKS.private_parent(directory / "reference.json")
    os.close(descriptor)
    reference = {"version": 1, "selection_digest": expected["selection_digest"], "plan_digest": expected["plan_digest"],
                 "tracks": [], "mode": "standard-srt-display-text", "positioning": "not-preserved"}
    if not expected["subtitles"]:
        return reference
    capable = ffmpeg_capability(ffmpeg, directory)
    reference["ffmpeg_webvtt_capable"] = capable
    total_bytes = 0
    for target in expected["subtitles"]:
        key = target["id"]
        if not TRACKS.KEY_RE.fullmatch(key):
            raise SubtitleError("Subtitle identifier is invalid")
        source = plan["requested_subtitles"][key]
        source_path = directory / f"source.{key}.vtt"
        native_bytes = read_private_bytes(source_path)
        total_bytes += len(native_bytes)
        if total_bytes > MAX_TOTAL:
            raise SubtitleError("Original subtitle evidence exceeds the total byte limit")
        native_sha256 = hashlib.sha256(native_bytes).hexdigest()
        raw_hashes = []
        if source.get("protocol") in ("m3u8", "m3u8_native"):
            structure = playlist_structure(source.get("hls_media_playlist_data", ""))
            fragment_count = structure["count"]
            fragments = []
            track_styles, track_uses = set(), set()
            missing_lf = set()
            for index in range(1, fragment_count + 1):
                raw = read_private_bytes(directory / f"source.{key}.vtt.part-Frag{index}")
                total_bytes += len(raw)
                if total_bytes > MAX_TOTAL:
                    raise SubtitleError("Original subtitle evidence exceeds the total byte limit")
                raw_hashes.append(hashlib.sha256(raw).hexdigest())
                fragments.append(parse_webvtt(raw, track_styles=track_styles, track_uses=track_uses))
                if index < fragment_count and fragments[-1]["cues"] and not raw.endswith(b"\n"):
                    missing_lf.add(index)
            # Native assembly can drop a STYLE block in a later fragment of this track.
            if not track_styles.isdisjoint(track_uses):
                raise SubtitleError("Subtitle references an active STYLE class across fragments; standard SRT cannot preserve it")
            # Unplanned fragment files could otherwise hide an incomplete or
            # different native transfer under a superficially valid filename.
            present = list(directory.glob(f"source.{key}.vtt.part-Frag*"))
            if len(present) != fragment_count:
                raise SubtitleError("Preserved subtitle fragments differ from the frozen playlist")
            cues, timeline = normalize_fragments(fragments, structure["discontinuities"])
            # HlsFD can join two cues when a fragment lacks a final LF.
            # Only the derived merge may fail here. Every raw fragment and
            # its clock have already passed independent validation.
            try:
                native_cues = parse_webvtt(native_bytes)["cues"]
            except JoinedTimingError:
                if not missing_lf:
                    raise
                verify_native_join(native_bytes, fragments, missing_lf)
                native_cues = []
        else:
            native = parse_webvtt(native_bytes)
            native_cues = native["cues"]
            raw_hashes.append(native_sha256)
            cues, timeline = normalize_fragments([native])
        if not cues:
            raise SubtitleError("Selected subtitle source is genuinely empty; select another track or disable subtitles")
        expected_cues = normalized_cues(cues)
        # Native HlsFD expresses merged cues relative to its first map. Apply
        # that first offset once for comparison, while the raw reference uses
        # each segment's original map independently. A native dedup/hinge
        # transformation never becomes the independent source reference.
        offset_ms = (timeline["first_offset_ticks"] + 45) // 90
        native_exact = normalized_cues(native_cues, offset_ms=offset_ms) == expected_cues
        if not native_exact:
            with TRACKS.diagnostic_output(), suppress(OSError):
                print("[SUBTITLE_VALIDATION] Native WebVTT transformed source cues; preserving every independently parsed raw cue in controlled SRT.", file=sys.stderr)
        candidate = directory / f"candidate.{key}.srt"
        prepared = directory / f"prepared.{key}.srt"
        conversion = "controlled-srt"
        # WebVTT conversion can collapse identical packets or ignore the
        # HLS offset. Use the independent writer for both cases and keep the
        # stream-copy check below. Equal normalized cues are adjacent.
        repeated = any(left == right for left, right in pairwise(expected_cues))
        if capable and native_exact and not repeated and timeline["first_offset_ticks"] == 0:
            if not ffmpeg_convert(ffmpeg, source_path, candidate):
                raise SubtitleError("FFmpeg subtitle conversion failed; no final media was published")
            candidate_bytes = read_private_bytes(candidate)
            if parse_srt(candidate_bytes) != expected_cues:
                raise SubtitleError("FFmpeg subtitle conversion is empty, partial or changed source text/timing despite its exit status")
            write_private_bytes(prepared, candidate_bytes)
            conversion = "ffmpeg-validated"
        else:
            controlled = serialize_srt(cues)
            if parse_srt(controlled) != expected_cues:
                raise SubtitleError("Controlled SRT conversion changed a source cue")
            write_private_bytes(prepared, controlled)
        payload = read_private_bytes(prepared)
        # The SRT demuxer can also drop repeated packets during stream copy.
        if repeated:
            copied = directory / f"copy.{key}.srt"
            if (not ffmpeg_convert(ffmpeg, prepared, copied, copy_srt=True)
                    or parse_srt(read_private_bytes(copied)) != expected_cues):
                raise SubtitleError("FFmpeg cannot preserve repeated subtitle cues; select another track or disable subtitles")
        reference["tracks"].append({"id": key, "path": str(prepared), "sha256": hashlib.sha256(payload).hexdigest(),
                                    "source_sha256": native_sha256, "raw_fragment_sha256": raw_hashes,
                                    "source_identity": target["source_identity"], "cues": expected_cues,
                                    "source_cues": cues, "timeline": timeline, "native_cues_exact": native_exact,
                                    "conversion": conversion})
    return reference


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Private independent subtitle reference and conversion")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    for name in ("expected", "plan", "directory", "output"):
        build.add_argument("--" + name, required=True)
    build.add_argument("--ffmpeg", default="ffmpeg")
    return parser


def main() -> int:
    with TRACKS.diagnostic_output():
        return run_cli()


def run_cli() -> int:
    os.umask(0o077)
    args = create_parser().parse_args()
    try:
        reference = build_reference(TRACKS.read_json(args.plan), TRACKS.read_json(args.expected), Path(args.directory), ffmpeg=args.ffmpeg)
        TRACKS.write_json(args.output, reference)
    except (SubtitleError, TRACKS.ArteError) as error:
        with suppress(OSError):
            print(f"[SUBTITLE_VALIDATION] {error}", file=sys.stderr)
        return 65
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        with suppress(OSError):
            print("[SUBTITLE_VALIDATION] Unable to complete subtitle verification.", file=sys.stderr)
        return 65

    # The reference has already been published. A buffered write could fail
    # only at interpreter shutdown, replacing the selected status with 120.
    message = (f'[SUBTITLE_VALIDATION] Verified {len(reference["tracks"])} source subtitle track(s); '
               'original WebVTT retained privately.')
    if sys.stdout is None:
        return 0
    with suppress(OSError, ValueError):
        if sys.stdout is not sys.__stdout__:
            print(message)
            return 0
        payload = (message + "\n").encode("ascii")
        if os.write(sys.stdout.fileno(), payload) == len(payload):
            return 0
    with suppress(OSError):
        print("[SUBTITLE_VALIDATION] Subtitle reference saved, but its summary could not be written.", file=sys.stderr)
    return 65


if __name__ == "__main__":
    raise SystemExit(main())
