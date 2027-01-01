# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: tests/art-media-integration.py.

Exercise ARTE stream validation and opt-in real native HLS assembly through the
production engine. All network media are synthetic and served on loopback.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import copy
from decimal import Decimal, FloatOperation, localcontext
import errno
import functools
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock


PROJECT = Path(__file__).resolve().parents[1] / "src"
spec = importlib.util.spec_from_file_location("art_media", PROJECT / "private-art-media.py")
MEDIA = importlib.util.module_from_spec(spec)
spec.loader.exec_module(MEDIA)
track_spec = importlib.util.spec_from_file_location("art_tracks_media_test", PROJECT / "private-art-tracks.py")
TRACKS = importlib.util.module_from_spec(track_spec)
track_spec.loader.exec_module(TRACKS)
REAL_TOOLS = "--real-tools" in sys.argv
if REAL_TOOLS:
    sys.argv.remove("--real-tools")


def fixture_probe_options(arguments: list[str], path: Path) -> dict[str, list[str]]:
    """Parse only the FFprobe options used by these packet and stream fixtures."""
    options: dict[str, list[str]] = {}
    inputs: list[str] = []
    words = iter(arguments)
    for word in words:
        if word in ("-show_streams", "-show_format", "-show_packets"):
            options.setdefault(word, [])
        elif word in ("-i", "-select_streams", "-read_intervals", "-show_entries", "-show_data_hash"):
            value = next(words, None)
            if value is None:
                raise AssertionError("FFprobe fixture received an option without a value")
            if word == "-i":
                inputs.append(value)
            else:
                options.setdefault(word, []).append(value)
        elif word.startswith("-"):
            raise AssertionError("Unsupported option in FFprobe fixture request")
        else:
            inputs.append(word)
    if inputs != [str(path)]:
        raise AssertionError("FFprobe fixture received a different input")
    return options


def check_fixture_probe_fields(options: dict[str, list[str]], section: str, rows: list[dict]) -> None:
    """Check that the requested section can supply this fixture's flat fields."""
    selections = [selection.partition("=") for expression in options.get("-show_entries", [])
                  for selection in expression.split(":") if selection.partition("=")[0] == section]
    if not selections and "-show_" + section + "s" not in options:
        raise AssertionError("FFprobe fixture received a different query")
    if selections and all(separator for _, separator, _ in selections):
        keys = {key for _, _, fields in selections for key in fields.split(",")}
        if any(row.keys() - keys for row in rows):
            raise AssertionError("FFprobe fixture would supply an unselected field")
    if any("data_hash" in row for row in rows):
        if [value.lower() for value in options.get("-show_data_hash", [])] != ["sha256"]:
            raise AssertionError("FFprobe fixture would supply an unrequested SHA-256")


@contextmanager
def fixture_probe(path: Path, *replies: tuple[int | None, str | None, dict]) -> Iterator[None]:
    """Supply each synthetic response for its declared query and require all expected reads."""
    pending = list(replies)

    def answer(arguments: list[str], *, timeout: int = 15) -> dict:
        if not pending:
            raise AssertionError("Unexpected additional FFprobe fixture request")
        index, interval, payload = pending[0]
        options = fixture_probe_options(arguments, path)
        if options.get("-select_streams", []) != ([] if index is None else [str(index)]):
            raise AssertionError("FFprobe fixture received a different stream")
        windows = options.get("-read_intervals", [])
        if interval is None:
            valid_window = not windows
        else:
            valid_window = len(windows) == 1 and re.fullmatch(interval, windows[0]) is not None
        if not valid_window:
            raise AssertionError("FFprobe fixture received a different time window")
        first_packet = windows and re.fullmatch(r"%\+#0*1", windows[0])
        expected_timeout = min(1800, 60 + path.stat().st_size // (4 * 1024 * 1024)) if first_packet else 15
        if timeout != expected_timeout:
            raise AssertionError("FFprobe fixture received a different deadline")
        section = "stream" if index is None else "packet"
        check_fixture_probe_fields(options, section, payload[section + "s"])
        pending.pop(0)
        return payload

    with mock.patch.object(MEDIA, "run_probe", side_effect=answer):
        yield
    if pending:
        raise AssertionError("Expected FFprobe fixture request was never reached")


def expected_fixture() -> dict:
    return {
        "version": 1, "policy": TRACKS.POLICY,
        "video": {"format_id": "video", "duration": 20},
        "audio": [{"id": "ja", "format_id": "audio-日本語", "language": "ja", "role": "main",
                   "title": "Japanese original", "default": True, "duration": 20}],
        "subtitles": [{"id": "fr", "language": "fr", "role": "full",
                       "title": "French full", "default": True, "forced": False}],
    }


def probe_fixture() -> dict:
    return {
        "streams": [
            {"index": 0, "codec_type": "video", "disposition": {"default": 1}},
            {"index": 1, "codec_type": "audio", "tags": {"language": "jpn", "title": "Japanese original"},
             "disposition": {"default": 1}},
            {"index": 2, "codec_type": "subtitle", "tags": {"language": "fra", "title": "French full"},
             "disposition": {"default": 1, "forced": 0}},
        ],
        "format": {"duration": "200", "tags": {"ENCODER": "Lavf"}},
        "packet_evidence": {
            "0": {"duration": "20", "start": "0", "target": "19", "end": "20", "count": 10, "tail_complete": True},
            "1": {"duration": "20", "start": "0", "target": "19", "end": "20", "count": 10, "tail_complete": True},
            "2": {"count": 1},
        },
        "subtitle_cues": {"fr": [{"start_ms": 1080, "end_ms": 2000, "text": "Complete dialogue"}]},
    }


def aac_declared_end_matches_packets(before: dict, after: dict, packet_pts: list[MEDIA.Decimal], allowance: MEDIA.Decimal) -> bool:
    end = MEDIA.Decimal(after["end"])
    candidates = [MEDIA.Decimal(before["declared_end"]), end]
    # With preserved partial frames, a muxer may describe the packet span,
    # including negative AAC priming, instead of the final presentation time.
    # This interpretation requires observed packets and never widens the clock
    # allowance or the separate nominal-duration exception.
    if packet_pts and min(packet_pts) < 0 and abs(end - MEDIA.Decimal(before["end"])) <= allowance:
        candidates.append(end - min(packet_pts))
    declared = MEDIA.Decimal(after["declared_end"])
    return any(abs(declared - candidate) <= allowance for candidate in candidates)


def close_test_media_residue(descriptor: int, acquired: os.stat_result) -> bool:
    """Only reclaim this fixture's recorded object when it still occupies the slot."""
    try:
        current = os.fstat(descriptor)
    except OSError as error:
        if error.errno == errno.EBADF:
            return False
        raise
    if not os.path.samestat(acquired, current):
        return False
    os.close(descriptor)
    return True


class DecimalValueTests(unittest.TestCase):
    def test_duration_tag_decimal_fields_and_fallback(self) -> None:
        for value in ("00:01:02", "٠٠:٠١:٠٢", "００:０１:０２"):
            with self.subTest(value=value):
                self.assertEqual(MEDIA.duration_from_stream({"tags": {"DURATION": value}}), Decimal(62))
        for value in ("²:01:02", "00:²:02", "00:60:02", "00:01:60", "00::02",
                      "99999999999:00:00", "", None, 123, []):
            with self.subTest(value=value):
                self.assertIsNone(MEDIA.duration_from_stream({"tags": {"DURATION": value}}))
                self.assertEqual(MEDIA.duration_from_stream({"duration": "3", "tags": {"DURATION": value}}),
                                 Decimal(3))

    def test_duration_tag_precedence_and_start_validation(self) -> None:
        duration = MEDIA.duration_from_stream
        self.assertEqual(duration({"tags": {"duration": "00:01:00"}}), Decimal(60))
        self.assertEqual(duration({"tags": {"DURATION": "00:00:02", "duration": "00:00:03"}}), Decimal(2))
        for value in (None, "00::02"):
            stream = {"tags": {"DURATION": value, "duration": "00:01:02"}, "start_time": "invalid"}
            with self.subTest(value=value):
                self.assertIsNone(duration(stream))
                self.assertEqual(duration(dict(stream, duration="3")), Decimal(3))
        # A well-formed endpoint needs a start before the duration limit can be checked.
        with self.assertRaisesRegex(MEDIA.MediaError, r"^Stream start time is invalid\Z"):
            duration({"tags": {"DURATION": "99999999999:00:00"}, "start_time": "invalid"})
        self.assertIsNone(duration({"tags": {"DURATION": "00:00:20"}, "start_time": "21"}))
        limit = "00:00:02".zfill(32)
        self.assertEqual(duration({"tags": {"DURATION": limit}}), Decimal(2))
        self.assertIsNone(duration({"tags": {"DURATION": "0" + limit}}))

    def test_time_base_decimal_fields_and_controlled_errors(self) -> None:
        ordinary = {"time_base": "1/1000"}
        for value in ("1/1000", "١/١٠٠٠", "１/１０００"):
            self.assertEqual(MEDIA.clock_tolerance({"time_base": value}, ordinary), Decimal("0.001"))
        for value in ("²/1000", "1/²", "", "/1000", "1/", "0/1000", "1/0", "1/999",
                      "1/1000000000000", "1/1000/private-marker", None, 42, []):
            for first, second in (({"time_base": value}, ordinary), (ordinary, {"time_base": value})):
                with self.subTest(value=value, first=first):
                    with self.assertRaisesRegex(MEDIA.MediaError, r"^Stream time base is (?:unavailable|too coarse for millisecond verification)$"):
                        MEDIA.clock_tolerance(first, second)
        self.assertEqual(MEDIA.clock_tolerance({"time_base": "1/90000"}, {"time_base": "1/000000002000"}),
                         Decimal("0.0005"))
        with self.assertRaisesRegex(MEDIA.MediaError, r"^Stream time base is too coarse for millisecond verification\Z"):
            MEDIA.clock_tolerance({"time_base": "1/0"}, {})
        with self.assertRaisesRegex(MEDIA.MediaError, r"^Stream time base is unavailable\Z"):
            MEDIA.clock_tolerance({}, {"time_base": "1/0"})

    def test_extreme_exponents_are_controlled_refusals(self) -> None:
        for value in ("1e999999999", "-1e999999999", "NaN", "sNaN", "Infinity", "-Infinity"):
            with self.subTest(value=value):
                self.assertIsNone(MEDIA.decimal_value(value))
                self.assertIsNone(MEDIA.decimal_value(value, positive=True))

    def test_bound_is_exact_without_context_rounding(self) -> None:
        for value in ("9000000000.00000000000000000001", "-9000000000.00000000000000000001"):
            with self.subTest(value=value):
                self.assertIsNone(MEDIA.decimal_value(value))
        for value in ("9000000000", "-9000000000", "0", "1e-999999999", "-1e-999999999"):
            with self.subTest(value=value):
                self.assertEqual(MEDIA.decimal_value(value), Decimal(value))
                expected = Decimal(value) if Decimal(value) > 0 else None
                self.assertEqual(MEDIA.decimal_value(value, positive=True), expected)
        for value in (None, True, False, "", "not-a-number"):
            with self.subTest(value=value):
                self.assertIsNone(MEDIA.decimal_value(value))

    def test_bound_check_does_not_round_or_change_decimal_flags(self) -> None:
        with localcontext() as context:
            context.prec = 6
            context.clear_flags()
            value = "1.234567890123456789"
            self.assertEqual(MEDIA.decimal_value(value), Decimal(value))
            context.prec = 1
            context.traps[FloatOperation] = True
            limit = Decimal("9000000000")
            for clock in ("9000000000", 9000000000, 9000000000.0, limit):
                self.assertEqual(MEDIA.packet_dts({"dts_time": clock}), limit)
            for clock in ("9000000000.5", 9000000001, 9000000000.5, Decimal("9000000000.5")):
                with self.assertRaisesRegex(MEDIA.MediaError, r"^Invalid packet decode timestamp\Z"):
                    MEDIA.packet_dts({"dts_time": clock})
            self.assertFalse(any(context.flags.values()))

    def test_long_numeric_inputs_remain_bounded_or_refused(self) -> None:
        for value in ("9" * 10000, "-" + "9" * 10000, "1e" + "9" * 10000,
                      "1." + "0" * 10000 + "invalid"):
            with self.subTest(length=len(value)):
                self.assertIsNone(MEDIA.decimal_value(value))
        self.assertEqual(MEDIA.decimal_value("0" * 10000), Decimal(0))


class SubtitleReferenceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="art-reference-contract-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "reference.json"
        self.expected = expected_fixture()
        self.expected.update(selection_digest="a" * 64, plan_digest="b" * 64)
        self.expected["subtitles"][0]["source_identity"] = "c" * 64
        payload = b"1\n00:00:01,000 --> 00:00:02,000\nSynthetic dialogue\n\n"
        subtitle = self.root / "prepared.fr.srt"
        subtitle.write_bytes(payload)
        subtitle.chmod(0o600)
        self.entry = {"id": "fr", "source_identity": "c" * 64, "path": str(subtitle),
                      "sha256": hashlib.sha256(payload).hexdigest(),
                      "cues": MEDIA.subtitle_parser().parse_srt(payload)}

    def write_reference(self, tracks: list, *, version: object = 1) -> None:
        self.path.write_text(json.dumps({"version": version, "selection_digest": "a" * 64,
                                         "plan_digest": "b" * 64, "tracks": tracks}))
        self.path.chmod(0o600)

    def test_only_integer_versions_authorize_media_state(self) -> None:
        for version in (True, 1.0):
            with self.subTest(document="expected", version=version), self.assertRaises(MEDIA.MediaError):
                MEDIA.checked_expected(dict(self.expected, version=version))
            self.write_reference([self.entry], version=version)
            with self.subTest(document="reference", version=version), self.assertRaises(MEDIA.MediaError):
                MEDIA.read_subtitle_reference(self.path, self.expected)

        parent = self.root.stat()
        for index, (version, allowed) in enumerate(((True, False), (1.0, False), (1, True))):
            paths = [self.root / f"video-{index}", self.root / f"audio-{index}"]
            files = []
            for path, track in zip(paths, [self.expected["video"], self.expected["audio"][0]], strict=True):
                path.write_bytes(b"retained")
                track["source_identity"] = path.name
                files.append({"path": str(path), "source_identity": path.name,
                              "identity": MEDIA.file_identity(path.stat()), "parent_identity": [parent.st_dev, parent.st_ino]})
            records = {"version": version, "selection_digest": "a" * 64, "plan_digest": "b" * 64,
                       "files": files, "streams": probe_fixture()["streams"][:2]}
            # Supply two disposable component paths; the admission and cleanup are real.
            with self.subTest(document="components", version=version), mock.patch.object(MEDIA, "component_paths", return_value=paths):
                if allowed:
                    tags = records["streams"][1]["tags"]
                    tags["LANGUAGE"] = "deu"
                    with self.assertRaisesRegex(MEDIA.MediaError, "duplicate language"):
                        MEDIA.cleanup_components(records, self.expected, {})
                    self.assertTrue(all(path.read_bytes() == b"retained" for path in paths))
                    del tags["LANGUAGE"]
                    MEDIA.cleanup_components(records, self.expected, {})
                    self.assertTrue(all(not path.exists() for path in paths))
                else:
                    with self.assertRaises(MEDIA.MediaError):
                        MEDIA.cleanup_components(records, self.expected, {})
                    self.assertTrue(all(path.read_bytes() == b"retained" for path in paths))

    def test_valid_reference_and_absent_unselected_reference(self) -> None:
        self.write_reference([self.entry])
        self.assertEqual(MEDIA.read_subtitle_reference(self.path, self.expected)["tracks"],
                         [self.entry])
        payload = b"1\n00:00:00,000 --> 00:00:00,001\nSynthetic dialogue\n\n"
        Path(self.entry["path"]).write_bytes(payload)
        cue = {"start_ms": 0, "end_ms": 1, "text": "Synthetic dialogue"}
        entry = dict(self.entry, sha256=hashlib.sha256(payload).hexdigest(), cues=[cue])
        self.write_reference([entry])
        self.assertEqual(MEDIA.read_subtitle_reference(self.path, self.expected)["tracks"], [entry])
        for field, value in (("start_ms", False), ("start_ms", 0.0), ("end_ms", True), ("end_ms", 1.0)):
            with self.subTest(reference_field=field, value=value):
                self.write_reference([dict(entry, cues=[{**cue, field: value}])])
                reason = r"^Prepared subtitle differs from its independent source reference\Z"
                with self.assertRaisesRegex(MEDIA.MediaError, reason):
                    MEDIA.read_subtitle_reference(self.path, self.expected)
        self.expected["subtitles"] = []
        self.assertEqual(MEDIA.read_subtitle_reference(None, self.expected), {"tracks": []})
        self.write_reference([])
        self.assertEqual(MEDIA.read_subtitle_reference(self.path, self.expected)["tracks"], [])

    def test_subtitle_keys_are_distinct_text_before_probe_and_reference_reads(self) -> None:
        self.write_reference(self.two_subtitle_tracks())
        MEDIA.checked_expected(self.expected)
        original = json.loads(self.path.read_bytes())
        self.assertEqual(MEDIA.read_subtitle_reference(self.path, self.expected), original)
        absent = object()
        reason = "Selection contains an invalid or repeated subtitle identifier"
        for pair in ((absent, absent), (None, None), ("fr", None), (1, 0), (True, False),
                     ("fr", "fr"), ("fr", []), ("fr", "bad/id"), ("fr", "en\n"), ("fr", "e" * 97)):
            expected = copy.deepcopy(self.expected)
            reference = copy.deepcopy(original)
            for track, entry, key in zip(expected["subtitles"], reference["tracks"], pair, strict=True):
                if key is absent:
                    del track["id"], entry["id"]
                else:
                    track["id"] = entry["id"] = key
            self.path.write_text(json.dumps(reference), encoding="utf-8")
            with (self.subTest(pair=pair, stage="probe"),
                  mock.patch.object(MEDIA, "run_probe", side_effect=AssertionError("unexpected probe")) as probe):
                with self.assertRaises(MEDIA.MediaError) as caught:
                    MEDIA.probe_media(self.path, expected, reference=self.path)
                self.assertEqual(str(caught.exception), reason)
                probe.assert_not_called()
            with (self.subTest(pair=pair, stage="reader"),
                  mock.patch.object(MEDIA, "private_media_stream", wraps=MEDIA.private_media_stream) as opened):
                with self.assertRaises(MEDIA.MediaError) as caught:
                    MEDIA.read_subtitle_reference(self.path, expected)
                self.assertEqual(str(caught.exception), reason)
                opened.assert_not_called()

    def test_reference_requires_present_matching_digests_before_reading_any_srt(self) -> None:
        self.write_reference(self.two_subtitle_tracks())
        original = json.loads(self.path.read_bytes())
        self.assertEqual(MEDIA.read_subtitle_reference(self.path, self.expected), original)
        reason = "Subtitle reference does not match the executed selection"
        for field in ("selection_digest", "plan_digest", "source_identity"):
            for value in (None, False, [], "", "a" * 63, "A" * 64, "g" * 64, "absent", "mismatch"):
                with self.subTest(field=field, value=value):
                    expected = copy.deepcopy(self.expected)
                    reference = copy.deepcopy(original)
                    left, right = expected, reference
                    if field == "source_identity":
                        left, right = expected["subtitles"][1], reference["tracks"][1]
                    if value == "absent":
                        del left[field], right[field]
                    elif value == "mismatch":
                        right[field] = "f" * 64
                    else:
                        left[field] = right[field] = value
                    self.path.write_text(json.dumps(reference), encoding="utf-8")
                    with mock.patch.object(MEDIA, "private_media_stream", wraps=MEDIA.private_media_stream) as opened:
                        with self.assertRaises(MEDIA.MediaError) as caught:
                            MEDIA.read_subtitle_reference(self.path, expected)
                    self.assertEqual(str(caught.exception), reason)
                    self.assertEqual([Path(call.args[0]) for call in opened.call_args_list], [self.path])

    def test_subtitle_parser_failure_stays_inside_media_boundary(self) -> None:
        self.write_reference([self.entry])
        source = self.root / "private-art-subtitle.py"
        failure = r"^Subtitle reference parser is unavailable\Z"
        # Only the parser lives in the fixture, even with a cold track validator cache.
        with (mock.patch.object(MEDIA, "track_validator", return_value=TRACKS),
              mock.patch.object(MEDIA, "__file__", str(self.root / "private-art-media.py"))):
            for content, cause in (("def parse_srt(:\n", SyntaxError),
                                   ("raise ImportError('private parser path')\n", ImportError),
                                   ("parse_srt = None\nSubtitleError = Exception\n", None),
                                   ("def parse_srt(payload): return []\nSubtitleError = 'invalid'\n", None),
                                   ("def parse_srt(payload): return []\nSubtitleError = str\n", None)):
                with self.subTest(content=content):
                    source.write_text(content, encoding="utf-8")
                    with self.assertRaisesRegex(MEDIA.MediaError, failure) as result:
                        MEDIA.read_subtitle_reference(self.path, self.expected)
                    if cause is not None:
                        self.assertIsInstance(result.exception.__cause__, cause)
                    else:
                        self.assertIsNone(result.exception.__cause__)
            source.unlink()
            target = self.root / "other.py"
            target.write_text("raise AssertionError('unexpected parser import')\n", encoding="utf-8")
            source.symlink_to(target)
            with self.assertRaisesRegex(MEDIA.MediaError, failure) as result:
                MEDIA.read_subtitle_reference(self.path, self.expected)
            self.assertIsNone(result.exception.__cause__)

    def test_multiplexed_audio_tail_and_sparse_subtitle_deadlines(self) -> None:
        self.write_reference([self.entry])
        media = self.root / "fixture.mkv"
        media.write_bytes(b"synthetic")
        payload = Path(self.entry["path"]).read_bytes()
        streams = probe_fixture()["streams"]
        streams[2]["codec_name"] = "subrip"
        metadata = mock.Mock(wraps=media)
        metadata.lstat.return_value = mock.Mock(st_mode=media.stat().st_mode, st_dev=1, st_ino=2, st_mtime_ns=3)
        packet = {"pts_time": "19.9", "dts_time": "19.9", "duration_time": "0.1", "size": "10"}
        for source, size_mib, seconds in ((False, 1, 60), (False, 1149, 347), (False, 8192, 1800), (True, 1149, 347)):
            metadata.lstat.return_value.st_size = size_mib * 1024 * 1024
            deadlines = []

            def tool(binary, arguments, *, timeout=15, **options):
                if binary == "ffmpeg":
                    deadlines.append(("extract", timeout))
                    options["watched_outputs"][0].write_bytes(payload)
                    return b""
                self.assertEqual(binary, "ffprobe")
                if "-show_streams" in arguments:
                    fields = arguments[arguments.index("-show_entries") + 1].split(":")
                    self.assertEqual("chapter=id" in fields, not source)
                    self.assertIn("initial_padding", fields[0].removeprefix("stream=").split(","))
                    deadlines.append(("streams", timeout))
                    return json.dumps({"streams": streams[:2] if source else streams}).encode()
                index = arguments[arguments.index("-select_streams") + 1]
                interval = arguments[arguments.index("-read_intervals") + 1]
                if index == "2":
                    self.assertRegex(interval, r"^%\+#0*1\Z")
                    deadlines.append(("subtitle", timeout))
                else:
                    deadlines.append((index, "head" if interval.startswith("%+") else "tail", timeout))
                return json.dumps({"packets": [packet]}).encode()

            with self.subTest(source=source, size_mib=size_mib), mock.patch.object(MEDIA, "run_media_tool", side_effect=tool):
                result = MEDIA.probe_media(metadata, self.expected, source=source, reference=None if source else self.path)
                self.assertEqual(result["media_identity"], [1, 2, size_mib * 1024 * 1024, 3])
                expected = [("streams", 15), ("0", "tail", 15), ("0", "head", 15),
                            ("1", "tail", seconds), ("1", "head", 15)]
                if not source:
                    expected.extend([("subtitle", seconds), ("extract", seconds)])
                    count = result["packet_evidence"]["2"]["count"]
                    self.assertIs(type(count), int)
                    self.assertEqual(count, 1)
                    self.assertEqual(result["subtitle_cues"]["fr"], self.entry["cues"])
                self.assertEqual(deadlines, expected)

    def test_final_probe_checks_reference_even_without_subtitles(self) -> None:
        media = self.root / "fixture.mkv"
        media.write_bytes(b"synthetic")
        self.expected["subtitles"] = []
        streams = [{"index": 0, "codec_type": "video"}, {"index": 1, "codec_type": "audio"}]
        with (mock.patch.object(MEDIA, "stream_evidence", return_value={}),
              mock.patch.object(MEDIA, "run_media_tool") as extractor):
            for tracks in (None, [], [7]):
                if tracks is not None:
                    self.write_reference(tracks)
                with self.subTest(tracks=tracks), fixture_probe(media, (None, None, {"streams": streams})):
                    if tracks:
                        with self.assertRaisesRegex(MEDIA.MediaError, r"^Subtitle reference does not match the executed selection\Z"):
                            MEDIA.probe_media(media, self.expected, reference=self.path)
                    else:
                        reference = None if tracks is None else self.path
                        result = MEDIA.probe_media(media, self.expected, reference=reference)
                        self.assertEqual(result["subtitle_cues"], {})
            extractor.assert_not_called()

    def test_final_probe_keeps_subtitle_order_and_first_refusal(self) -> None:
        media = self.root / "fixture.mkv"
        media.write_bytes(b"synthetic")
        entries = self.two_subtitle_tracks()
        payload = Path(entries[0]["path"]).read_bytes()
        second = payload.replace(b"Synthetic dialogue", b"Another line")
        Path(entries[1]["path"]).write_bytes(second)
        entries[1].update(sha256=hashlib.sha256(second).hexdigest(), cues=MEDIA.subtitle_parser().parse_srt(second))
        streams = [{"index": 0, "codec_type": "video"}, {"index": 1, "codec_type": "audio"},
                   {"index": 2, "codec_type": "subtitle", "codec_name": "subrip"},
                   {"index": 3, "codec_type": "subtitle", "codec_name": "subrip"}]
        invalid = b"1\ninvalid timing\nText\n"
        for tracks, codec, output, reason in (
            (entries[::-1], "webvtt", invalid, "Subtitle reference does not match the executed selection"),
            (entries, "webvtt", invalid, "Final subtitle is not the verified SubRip stream"),
            (entries, "subrip", invalid, "SRT cue timing is malformed"),
            (entries, "subrip", second, None),
        ):
            self.write_reference(tracks)
            streams[3]["codec_name"] = codec

            def extract(binary, arguments, *, watched_outputs, **options):
                self.assertEqual(binary, "ffmpeg")
                self.assertEqual([arguments[i + 1] for i, a in enumerate(arguments) if a == "-map"], ["0:s:0", "0:s:1"])
                first_path, second_path = watched_outputs
                first_path.write_bytes(payload)
                second_path.write_bytes(output)
                return b""

            with (self.subTest(reason=reason),
                  fixture_probe(media, (None, None, {"streams": streams}),
                                (2, r"%\+#0*1", {"packets": [{"size": 1}]}),
                                (3, r"%\+#0*1", {"packets": [{"size": 1}]})),
                  mock.patch.object(MEDIA, "stream_evidence", return_value={}),
                  mock.patch.object(MEDIA, "run_media_tool", side_effect=extract) as extractor):
                if reason:
                    with self.assertRaisesRegex(MEDIA.MediaError, "^" + reason + r"\Z"):
                        MEDIA.probe_media(media, self.expected, reference=self.path)
                else:
                    result = MEDIA.probe_media(media, self.expected, reference=self.path)
                    self.assertEqual(list(result["subtitle_cues"].items()), [(e["id"], e["cues"]) for e in entries])
                self.assertEqual(extractor.call_count, int(codec == "subrip"))

    def test_media_identity_is_rechecked_after_subtitle_extraction(self) -> None:
        self.write_reference([self.entry])
        media = self.root / "fixture.mkv"
        media.write_bytes(b"synthetic")
        payload = Path(self.entry["path"]).read_bytes()
        streams = [{"index": 0, "codec_type": "video"},
                   {"index": 1, "codec_type": "audio"},
                   {"index": 2, "codec_type": "subtitle", "codec_name": "subrip"}]
        for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns", None):
            path = mock.Mock(wraps=media)
            path.lstat.return_value = mock.Mock(st_mode=media.stat().st_mode, st_dev=1, st_ino=2,
                                                st_size=9, st_mtime_ns=3)

            def extract(binary, arguments, **options):
                self.assertEqual(binary, "ffmpeg")
                path.lstat.assert_called_once_with()
                output = options["watched_outputs"][0]
                output.write_bytes(payload)
                final = copy.copy(path.lstat.return_value)
                if field:
                    setattr(final, field, getattr(final, field) + 1)

                def observed():
                    self.assertFalse(output.parent.exists())
                    return final

                path.lstat.side_effect = observed
                return b""

            with (self.subTest(field=field),
                  fixture_probe(path, (None, None, {"streams": streams}), (2, r"%\+#0*1", {"packets": [{"size": 1}]})),
                  mock.patch.object(MEDIA, "stream_evidence", return_value={}),
                  mock.patch.object(MEDIA, "run_media_tool", side_effect=extract) as extraction):
                if field is None:
                    MEDIA.probe_media(path, self.expected, reference=self.path)
                else:
                    with self.assertRaisesRegex(MEDIA.MediaError, r"^Output changed during validation\Z"):
                        MEDIA.probe_media(path, self.expected, reference=self.path)
                extraction.assert_called_once()
                self.assertEqual(path.lstat.call_count, 2)

    @contextmanager
    def media_replies(self, chunks: list[bytes]) -> Iterator[tuple[mock.Mock, mock.Mock, mock.Mock]]:
        child = mock.Mock(returncode=0)
        child.wait.return_value = 0
        selector = mock.Mock()
        selector.get_map.side_effect = lambda: bool(chunks)
        selector.select.return_value = [(mock.Mock(fd=7), MEDIA.selectors.EVENT_READ)]
        with (mock.patch.object(MEDIA, "time") as clock,
              mock.patch.object(MEDIA.subprocess, "Popen", return_value=child),
              mock.patch.object(MEDIA.selectors, "DefaultSelector", return_value=selector),
              mock.patch.object(MEDIA, "os") as system):
            clock.monotonic.return_value = 0
            system.read.side_effect = lambda fd, size: chunks.pop(0)
            yield clock, selector, child
        child.stdout.close.assert_called_once_with()

    def test_media_tool_output_does_not_restart_the_deadline(self) -> None:
        for seconds in (1, 15):
            chunks = [b"x", b"y", b"z", b""]
            # Every response arrives in less than a second. Only the total exceeds one second.
            with self.subTest(seconds=seconds), self.media_replies(chunks) as (clock, _, _):
                clock.monotonic.side_effect = lambda: (4 - len(chunks)) * 0.4
                if seconds == 1:
                    with self.assertRaisesRegex(MEDIA.MediaError, r"^Media probe timed out\Z"):
                        MEDIA.run_media_tool("ffprobe", [], timeout=seconds)
                else:
                    self.assertEqual(MEDIA.run_media_tool("ffprobe", [], timeout=seconds), b"xyz")

    def test_media_tool_limits_precede_more_reads(self) -> None:
        with self.media_replies([b"x", b"y", b""]):
            self.assertEqual(MEDIA.run_media_tool("ffprobe", [], limit=2), b"xy")
        chunks = [b"x", b"yz", b""]
        with self.media_replies(chunks), self.assertRaisesRegex(MEDIA.MediaError, r"^Media probe exceeds the size limit\Z"):
            MEDIA.run_media_tool("ffprobe", [], limit=2)
        self.assertEqual(chunks, [b""])

        for early in (True, False):
            chunks = [b"x", b""]
            with self.subTest(early=early), self.media_replies(chunks) as (clock, selector, child):
                # Eight full files fit. One byte in a ninth file crosses the budget at the deadline or after collection.
                def metadata(index):
                    size = 8 * 1024 * 1024 if index < 8 else int(early or child.wait.called)
                    return mock.Mock(st_mode=MEDIA.stat.S_IFREG, st_size=0 if early and len(chunks) == 2 else size)

                outputs = [mock.Mock(lstat=functools.partial(metadata, i)) for i in range(9)]
                clock.monotonic.side_effect = lambda: int(early and len(chunks) < 2)
                if early:
                    selector.close.side_effect = OSError(errno.EIO, "fixture")
                refusal = r"^Extracted subtitles exceed the total size limit\Z"
                with self.assertRaisesRegex(MEDIA.MediaError, refusal) as caught:
                    MEDIA.run_media_tool("ffmpeg", [], timeout=1, watched_outputs=outputs)
                self.assertEqual(chunks, [b""] if early else [])
                note = f"Media probe cleanup also failed during selector-close (errno {errno.EIO})."
                self.assertEqual(getattr(caught.exception, "__notes__", []), [note] if early else [])

    def test_extraction_workspace_follows_launch_ownership(self) -> None:
        self.write_reference([self.entry])
        media = self.root / "source.mkv"
        media.write_bytes(b"synthetic")
        streams = [{"index": 0, "codec_type": "video"},
                   {"index": 1, "codec_type": "audio"},
                   {"index": 2, "codec_type": "subtitle", "codec_name": "subrip"}]
        for fault, error, retain in ((KeyboardInterrupt(), KeyboardInterrupt, True),
                                     (subprocess.SubprocessError("preexec_fn"), MEDIA.MediaError, False)):
            with (self.subTest(fault=type(fault).__name__),
                  fixture_probe(media, (None, None, {"streams": streams}),
                                (2, r"%\+#0*1", {"packets": [{"size": 1}]})),
                  mock.patch.object(MEDIA, "stream_evidence", return_value={}),
                  mock.patch.object(MEDIA.subprocess, "Popen", side_effect=fault) as spawn):
                with self.assertRaises(error) as failure:
                    MEDIA.probe_media(media, self.expected, reference=self.path)
                self.assertIs(failure.exception if retain else failure.exception.__cause__, fault)
                notes = [f"Media subtitle workspace cleanup also failed (errno {errno.EBUSY})."] if retain else []
                self.assertEqual(getattr(failure.exception, "__notes__", []), notes)
                spawn.assert_called_once()
                command = spawn.call_args.args[0]
                self.assertEqual(command[0], "ffmpeg")
                output = Path(command[-1])
                self.assertEqual(output.parent.parent, self.root)
                self.assertEqual(output.parent.exists(), retain)
                self.assertEqual(output.is_file(), retain)

    def test_subtitle_extraction_preserves_primary_when_workspace_cleanup_fails(self) -> None:
        self.write_reference([self.entry])
        source = self.root / "fixture.mkv"
        source.write_bytes(b"synthetic")
        valid = Path(self.entry["path"]).read_bytes()
        real_rmdir = os.rmdir
        streams = [
            {"index": 0, "codec_type": "video"},
            {"index": 1, "codec_type": "audio"},
            {"index": 2, "codec_type": "subtitle", "codec_name": "subrip"},
        ]
        for collected in (True, False):
            with self.subTest(collected=collected):
                first = OSError(errno.ENOSPC, "private selector failure")
                selector = mock.Mock()
                selector.register.side_effect = first
                child = mock.Mock(returncode=None)
                child.kill.side_effect = PermissionError(errno.EPERM, "private signal failure")

                def wait(*, timeout):
                    if not collected:
                        raise subprocess.TimeoutExpired("synthetic extractor", timeout)
                    child.returncode = 17
                    return child.returncode

                child.wait.side_effect = wait
                with (fixture_probe(source, (None, None, {"streams": streams}),
                                   (2, r"%\+#0*1", {"packets": [{"size": 1}]})),
                      mock.patch.object(MEDIA, "stream_evidence", return_value={}),
                      mock.patch.object(MEDIA.selectors, "DefaultSelector", return_value=selector),
                      mock.patch.object(MEDIA.subprocess, "Popen", return_value=child) as started):
                    with self.assertRaises(OSError) as failure:
                        MEDIA.probe_media(source, self.expected, reference=self.path)
                self.assertIs(failure.exception, first)
                started.assert_called_once()
                command = started.call_args.args[0]
                self.assertEqual(command[0], "ffmpeg")
                output = Path(command[-1])
                self.assertEqual(output.parent.parent, self.root)
                selector.register.assert_called_once_with(child.stdout, MEDIA.selectors.EVENT_READ)
                selector.close.assert_called_once_with()
                child.stdout.close.assert_called_once_with()
                self.assertEqual(child.kill.call_count, 1 if collected else 2)
                self.assertEqual(child.wait.call_count, 1 if collected else 2)
                self.assertEqual(output.parent.exists(), not collected)
                self.assertEqual(output.is_file(), not collected)
                notes = getattr(first, "__notes__", [])
                self.assertIn(f"Media probe cleanup also failed during kill (errno {errno.EPERM}).", notes)
                self.assertEqual(f"Media subtitle workspace cleanup also failed (errno {errno.EBUSY})."
                                 in notes, not collected)

        for corrupt, cleanup_error in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(corrupt=corrupt, cleanup_error=cleanup_error):
                outputs = []
                refusals = []

                def extract(executable, arguments, *, timeout, output_file_limit, watched_outputs, output_owners):
                    self.assertEqual(output_owners, [])
                    self.assertEqual(executable, "ffmpeg")
                    self.assertEqual(arguments[-6:-1], ["0:s:0", "-c:s", "copy", "-f", "srt"])
                    self.assertEqual(output_file_limit, MEDIA.MAX_SUBTITLE_BYTES)
                    self.assertGreaterEqual(timeout, 60)
                    output = Path(arguments[-1])
                    self.assertEqual(watched_outputs, [output])
                    self.assertEqual(output.parent.parent, self.root)
                    self.assertTrue(output.is_file())
                    if cleanup_error and not corrupt:
                        source.write_bytes(b"size changed during extraction")
                    outputs.append(output)
                    output.write_bytes(b"1\ninvalid timing\nText\n" if corrupt else valid)
                    return b""

                def rmdir(path, *args, **kwargs):
                    if cleanup_error and outputs and Path(path) == outputs[0].parent:
                        refusals.append(path)
                        raise OSError(errno.EIO, "private fixture marker")
                    return real_rmdir(path, *args, **kwargs)

                with (fixture_probe(source,
                          (None, None, {"streams": streams}),
                          (streams[2]["index"], r"%\+#0*1", {"packets": [{"size": 1}]})),
                      mock.patch.object(MEDIA, "stream_evidence", return_value={}),
                      mock.patch.object(MEDIA, "run_media_tool", side_effect=extract),
                      mock.patch.object(os, "rmdir", side_effect=rmdir)):
                    if corrupt:
                        with self.assertRaisesRegex(MEDIA.MediaError, "^SRT cue timing is malformed$") as failure:
                            MEDIA.probe_media(source, self.expected, reference=self.path)
                        expected_notes = ["Media subtitle workspace cleanup also failed (errno 5)."] if cleanup_error else []
                        self.assertEqual(getattr(failure.exception, "__notes__", []), expected_notes)
                    elif cleanup_error:
                        with self.assertRaises(OSError) as failure:
                            MEDIA.probe_media(source, self.expected, reference=self.path)
                        self.assertEqual(failure.exception.errno, errno.EIO)
                    else:
                        observed = MEDIA.probe_media(source, self.expected, reference=self.path)
                        self.assertEqual(observed["subtitle_cues"], {"fr": self.entry["cues"]})
                self.assertEqual(len(outputs), 1)
                self.assertEqual(len(refusals), int(cleanup_error))
                self.assertEqual(outputs[0].parent.exists(), cleanup_error)


    def two_subtitle_tracks(self) -> list[dict]:
        second_path = self.root / "prepared.en.srt"
        second_path.write_bytes(Path(self.entry["path"]).read_bytes())
        second_path.chmod(0o600)
        second = dict(self.entry, id="en", source_identity="d" * 64, path=str(second_path))
        self.expected["subtitles"].append(dict(self.expected["subtitles"][0], id="en", language="en",
                                               default=False, source_identity="d" * 64))
        return [self.entry, second]

    def test_non_object_tracks_are_refused_before_reading_subtitles(self) -> None:
        valid_tracks = self.two_subtitle_tracks()
        self.write_reference(valid_tracks)
        self.assertEqual(MEDIA.read_subtitle_reference(self.path, self.expected)["tracks"], valid_tracks)
        for invalid in (None, 7, "track", [], True):
            for position in (0, 1):
                with self.subTest(invalid=invalid, position=position):
                    tracks = valid_tracks.copy()
                    tracks[position] = invalid
                    self.write_reference(tracks)
                    with mock.patch.object(MEDIA, "private_media_stream", wraps=MEDIA.private_media_stream) as streams:
                        with self.assertRaisesRegex(MEDIA.MediaError, "^Subtitle reference does not match the executed selection$"):
                            MEDIA.read_subtitle_reference(self.path, self.expected)
                    self.assertEqual([Path(call.args[0]) for call in streams.call_args_list], [self.path])
        self.expected["subtitles"] = []
        self.write_reference([7])
        with self.assertRaisesRegex(MEDIA.MediaError, "does not match"):
            MEDIA.read_subtitle_reference(self.path, self.expected)

    def test_missing_and_surplus_tracks_are_refused(self) -> None:
        for tracks in ([], [self.entry, self.entry], [{"id": "other"}]):
            with self.subTest(count=len(tracks)):
                self.write_reference(tracks)
                with self.assertRaisesRegex(MEDIA.MediaError, "does not match"):
                    MEDIA.read_subtitle_reference(self.path, self.expected)


class MediaValidationTests(unittest.TestCase):
    def test_extraction_setup_failure_precedes_child_ownership(self) -> None:
        fault = subprocess.SubprocessError("Exception occurred in preexec_fn.")
        owners = []
        with mock.patch.object(MEDIA.subprocess, "Popen", side_effect=fault) as spawn, \
                mock.patch.object(MEDIA, "finish_media_probe") as finish:
            with self.assertRaisesRegex(MEDIA.MediaError, r"^Media probe could not be opened\Z") as result:
                MEDIA.run_media_tool("ffmpeg", ["-nostdin"], output_file_limit=8 * 1024 * 1024,
                                     output_owners=owners)
        self.assertIs(result.exception.__cause__, fault)
        self.assertEqual(owners, [])
        spawn.assert_called_once_with(["ffmpeg", "-v", "error", "-nostdin"],
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, preexec_fn=mock.ANY)
        limit = spawn.call_args.kwargs["preexec_fn"]
        self.assertIsInstance(limit, functools.partial)
        self.assertIs(limit.func, MEDIA.resource.setrlimit)
        self.assertEqual(limit.args, (MEDIA.resource.RLIMIT_FSIZE, (8 * 1024 * 1024,) * 2))
        self.assertEqual(limit.keywords, {})
        finish.assert_not_called()

        interrupted = KeyboardInterrupt()
        with mock.patch.object(MEDIA.subprocess, "Popen", side_effect=interrupted) as launch, \
                mock.patch.object(MEDIA, "finish_media_probe") as finish:
            with self.assertRaises(KeyboardInterrupt) as pending:
                MEDIA.run_media_tool("ffmpeg", ["-nostdin"], output_owners=owners)
            self.assertIs(pending.exception, interrupted)
            launch.assert_called_once()
            finish.assert_not_called()
            self.assertEqual(owners, [None])

    def test_media_tool_preserves_primary_and_reaps_owned_resources(self):
        for stage in ('selector-close', 'kill', 'wait', 'stdout-close', 'cleanup-only', 'unconfirmed-wait', 'unconfirmed-live'):
            with self.subTest(stage=stage), tempfile.TemporaryFile() as owned:
                first = OSError(errno.ENOSPC, 'private probe input')
                cleanup_error = OSError(errno.EIO, 'private cleanup input')
                process = mock.Mock(stdout=mock.Mock(), returncode=None)
                selector = mock.MagicMock()
                selector.__enter__.return_value = selector
                selector.__exit__.side_effect = lambda *_: selector.close()
                selector.get_map.return_value = {}
                calls = []
                waits = []
                resource = {'alive': True, 'reaped': False, 'selector_closed': False}

                def register(actual, operation):
                    self.assertIs(actual, process.stdout)
                    self.assertEqual(operation, MEDIA.selectors.EVENT_READ)
                    calls.append('register')
                    if stage != 'cleanup-only':
                        raise first

                def close_selector():
                    resource['selector_closed'] = True
                    calls.append('selector-close')
                    if stage == 'selector-close':
                        raise cleanup_error

                def kill():
                    calls.append('kill')
                    if stage == 'unconfirmed-live' or (stage == 'kill' and calls.count('kill') == 1):
                        raise cleanup_error
                    resource['alive'] = False

                def wait(timeout=None):
                    calls.append('wait')
                    waits.append(timeout)
                    if stage == 'cleanup-only':
                        resource['alive'] = False
                    if stage == 'unconfirmed-wait' or (stage == 'wait' and calls.count('wait') == 1):
                        raise cleanup_error
                    if resource['alive']:
                        raise subprocess.TimeoutExpired('owned fixture', timeout)
                    process.returncode = 0
                    resource['reaped'] = True
                    return 0

                def close_stdout():
                    calls.append('stdout-close')
                    owned.close()
                    if stage in ('stdout-close', 'cleanup-only'):
                        raise cleanup_error

                selector.register.side_effect = register
                selector.close.side_effect = close_selector
                process.poll.side_effect = lambda: process.returncode
                process.kill.side_effect = kill
                process.wait.side_effect = wait
                process.stdout.close.side_effect = close_stdout
                descriptor = owned.fileno()
                with mock.patch.object(MEDIA.subprocess, 'Popen', return_value=process) as spawn, \
                        mock.patch.object(MEDIA.selectors, 'DefaultSelector', return_value=selector):
                    with self.assertRaises(OSError) as result:
                        MEDIA.run_media_tool('ffprobe', ['-show_streams'])
                spawn.assert_called_once_with(['ffprobe', '-v', 'error', '-show_streams'],
                                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, preexec_fn=None)
                self.assertEqual(calls.count('register'), 1)
                observed = dict(primary=result.exception is (cleanup_error if stage == 'cleanup-only' else first),
                                selector_closed=resource['selector_closed'], pipe_closed=owned.closed,
                                child_alive=resource['alive'], reaped=resource['reaped'])
                self.assertEqual(observed, dict(primary=True, selector_closed=True, pipe_closed=True,
                                                child_alive=stage == 'unconfirmed-live',
                                                reaped=stage not in ('unconfirmed-wait', 'unconfirmed-live')))
                self.assertEqual(calls.count('selector-close'), 1)
                self.assertEqual(calls.count('stdout-close'), 1)
                self.assertTrue(owned.closed)
                with self.assertRaises(OSError) as closed:
                    os.fstat(descriptor)
                self.assertEqual(closed.exception.errno, errno.EBADF)
                cleanup_waits = waits[1:] if stage == 'cleanup-only' else waits
                self.assertTrue(cleanup_waits)
                self.assertTrue(all(type(value) in (int, float) and math.isfinite(value) and value > 0
                                    for value in cleanup_waits), 'An owned-child collection attempt lacks a finite positive deadline')
                self.assertLessEqual(sum(cleanup_waits), 6, 'Owned-child collection exceeds the total cleanup budget')
                if stage == 'cleanup-only':
                    self.assertEqual(calls.count('kill'), 0)
                    self.assertEqual(len(waits), 2)
                    self.assertGreater(waits[0], 0)
                    self.assertLessEqual(waits[0], 15)
                else:
                    notes = result.exception.__notes__
                    phase = {'unconfirmed-wait': 'wait', 'unconfirmed-live': 'kill'}.get(stage, stage)
                    self.assertIn(f'Media probe cleanup also failed during {phase} (errno {errno.EIO}).', notes)
                    self.assertNotIn('private', ' '.join(notes))
                    if stage == 'unconfirmed-live':
                        self.assertEqual(notes, [f'Media probe cleanup also failed during {p} (errno {e}).'
                                                 for p, e in [('kill', errno.EIO), ('wait', 'unknown'),
                                                              ('rescue-kill', errno.EIO), ('rescue-wait', 'unknown')]])
                if stage in ('kill', 'wait', 'unconfirmed-wait', 'unconfirmed-live'):
                    self.assertEqual(calls.count('wait'), 2)
                    self.assertEqual(calls.count('kill'), 2)

    def setUp(self) -> None:
        # Provenance is exercised through the real catalogue in the end-to-end
        # qualification. These controls isolate final media validation decisions.
        self.patch = mock.patch.object(MEDIA, "validate_provenance", lambda plan, expected: MEDIA.checked_expected(expected))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.reference_patch = mock.patch.object(MEDIA, "read_subtitle_reference", lambda path, expected: {
            "tracks": [{"id": track["id"], "path": "/private/" + track["id"] + ".srt",
                        "cues": [{"start_ms": 1080, "end_ms": 2000, "text": "Complete dialogue"}]}
                       for track in expected["subtitles"]]})
        self.reference_patch.start()
        self.addCleanup(self.reference_patch.stop)
        self.expected = expected_fixture()
        self.probe = probe_fixture()

    def remove_fixture_subtitle(self, probe: dict) -> None:
        removed = probe["streams"].pop()
        self.assertEqual(removed["codec_type"], "subtitle")
        del probe["packet_evidence"][str(removed["index"])], probe["subtitle_cues"]

    @staticmethod
    def add_fixture_clocks(*probes: dict) -> None:
        for probe in probes:
            for index in (0, 1):
                probe["streams"][index].update(time_base="1/1000", codec_name=("h264", "aac")[index])
                probe["packet_evidence"][str(index)].update(
                    first_pts_time="0", terminal_packet={"pts": "19.98", "dts": "19.98"},
                    head_timestamps=[{"pts": "0", "dts": "0"}])

    def test_complete_selected_streams_accept_long_subtitle_container(self) -> None:
        MEDIA.validate_media(self.probe, self.expected, {})
        for field in ("format", "format tags", "video tags"):
            for value in (None, False, [], ["title"]):
                with self.subTest(field=field, value=value):
                    probe = copy.deepcopy(self.probe)
                    if field == "format":
                        probe["format"] = value
                    elif field == "format tags":
                        probe["format"]["tags"] = value
                    else:
                        probe["streams"][0]["tags"] = value
                    category = "stream" if field == "video tags" else "extraction"
                    with self.assertRaisesRegex(MEDIA.MediaError, f"^Output retains unexpected {category} metadata$"):
                        MEDIA.validate_media(probe, self.expected, {})
        self.expected["subtitles"] = []
        self.remove_fixture_subtitle(self.probe)
        MEDIA.validate_media(self.probe, self.expected, {})
        for value in (None, False, []):
            with self.subTest(empty_cues=value):
                self.probe["subtitle_cues"] = value
                with self.assertRaisesRegex(MEDIA.MediaError, "^Final subtitle reference inventory changed$"):
                    MEDIA.validate_media(self.probe, self.expected, {})

    def test_final_tags_are_unique_text_even_across_key_variants(self) -> None:
        self.probe["streams"][0]["tags"] = {"DURATION": "00:00:20.000"}
        MEDIA.validate_media(self.probe, self.expected, {})
        for index, key in ((None, "ENCODER"), (0, "DURATION"), (1, "title"), (2, "title")):
            category = "extraction" if index is None else "stream"
            for variant in ("same", "other", "object", "null"):
                probe = copy.deepcopy(self.probe)
                tags = (probe["format"] if index is None else probe["streams"][index])["tags"]
                if variant in ("same", "other"):
                    tags[key.swapcase()] = tags[key] if variant == "same" else "different"
                else:
                    # An optional field must still be text if present.
                    tags["encoder"] = {} if variant == "object" else None
                    tags.pop("ENCODER", None)
                with self.subTest(index=index, variant=variant):
                    with self.assertRaisesRegex(MEDIA.MediaError, f"^Output retains unexpected {category} metadata$"):
                        MEDIA.validate_media(probe, self.expected, {})

    def test_primary_language_aliases_match_selected_tracks_and_remux(self) -> None:
        for selected, reported, primary in (
                ("bg-BG", "bul", "bul"), ("sk", "slo", "slk"), ("SLK", "sk-SK", "slk"),
                ("hr", "hrv", "hrv"), ("et", "est", "est"), ("ca", "cat", "cat"),
                ("sr-Latn", "srp", "srp"), ("vi", "vie", "vie"), ("cym", "wel", "cym"),
                ("ast", "ast", "ast"), ("qaa", "qaa", "qaa")):
            with self.subTest(selected=selected, reported=reported):
                for kind, index in (("audio", 1), ("subtitles", 2)):
                    self.expected[kind][0]["language"] = TRACKS.language(selected)
                    self.probe["streams"][index]["tags"]["language"] = reported
                source = copy.deepcopy(self.probe)
                self.remove_fixture_subtitle(source)
                MEDIA.validate_media(source, self.expected, {}, source=True)
                MEDIA.validate_media(self.probe, self.expected, {})
                arguments = MEDIA.remux_arguments(self.expected, {})
                self.assertEqual(arguments.count(f"language={primary}"), 2)
                self.probe["streams"][1]["tags"]["language"] = "fra"
                with self.assertRaisesRegex(MEDIA.MediaError, "language differs"):
                    MEDIA.validate_media(self.probe, self.expected, {})

    def test_final_inventory_matches_remux_metadata_and_dispositions(self) -> None:
        self.probe["chapters"] = []
        for stream in self.probe["streams"]:
            stream.setdefault("tags", {}).update({"DURATION": "00:00:20.000", "ENCODER": "Lavc"})
            stream["disposition"]["comment"] = 0
        MEDIA.validate_media(self.probe, self.expected, {})
        for key in ("title", "LANGUAGE"):
            probe = copy.deepcopy(self.probe)
            probe["streams"][0]["tags"] = {key: "eng"}
            with self.subTest(key=key), self.assertRaisesRegex(MEDIA.MediaError, "unexpected stream metadata"):
                MEDIA.validate_media(probe, self.expected, {})
        for index, key in ((0, "forced"), (0, "comment"), (1, "original"), (2, "comment")):
            for value in (1, False, 0.0, None):
                probe = copy.deepcopy(self.probe)
                probe["streams"][index]["disposition"][key] = value
                with (self.subTest(index=index, key=key, value=value),
                      self.assertRaisesRegex(MEDIA.MediaError, "unexpected stream disposition")):
                    MEDIA.validate_media(probe, self.expected, {})
        for chapters in ([{"id": 1}], None, {}, False):
            with self.subTest(chapters=chapters), self.assertRaisesRegex(MEDIA.MediaError, "chapters"):
                MEDIA.validate_media(dict(self.probe, chapters=chapters), self.expected, {})
        # Source streams can carry metadata that the remux explicitly removes.
        self.remove_fixture_subtitle(self.probe)
        self.probe["chapters"] = [{"id": 1}]
        self.probe["streams"][0]["tags"]["title"] = "Source"
        self.probe["streams"][1]["disposition"]["original"] = 1
        MEDIA.validate_media(self.probe, self.expected, {}, source=True)

    def test_identified_languages_validate_the_complete_tag_before_normalization(self) -> None:
        for kind, index in (("audio", 1), ("subtitles", 2)):
            track = self.expected[kind][0]
            tags = self.probe["streams"][index]["tags"]
            for selected, reported in (("fr", "fr"), ("fra", "FRA"), ("fre", "fre"),
                                       ("fr_CA", "FRE-ca"), ("fr-CA", "fr_CA"),
                                       ("zh-Hant", "chi-Hant"), ("es-419", "spa-419"),
                                       ("zh-Hans-CN", "zho"), ("ZHO_Hant_419", "chi-Hant-419"),
                                       ("ast", "ast")):
                with self.subTest(kind=kind, selected=selected, reported=reported):
                    track["language"] = TRACKS.language(selected)
                    tags["language"] = reported
                    MEDIA.validate_media(self.probe, self.expected, {})
            track["language"] = "fr"
            for other in ("deu", "fra"):
                tags.update(language="fra", LANGUAGE=other)
                with self.subTest(kind=kind, duplicate=other), self.assertRaisesRegex(MEDIA.MediaError, "duplicate language"):
                    MEDIA.validate_media(self.probe, self.expected, {})
                del tags["LANGUAGE"]
            tags["Language"] = tags.pop("language")
            with self.subTest(kind=kind, key="Language"):
                MEDIA.validate_media(self.probe, self.expected, {})
            del tags["Language"]
            for invalid in ("fra-!", "fr-", "fr--CA", "fr-C", "fr-abcdefghi", "fr-CA!",
                            "fr-CA-fr", "zh-Han1-CN", "zh-Hans-CHN", "zh-Hans-CN-extra",
                            "fr-éé", "fr-CA\n", "f", "fren", "", None):
                with self.subTest(kind=kind, invalid=invalid):
                    tags["language"] = invalid
                    with self.assertRaisesRegex(MEDIA.MediaError, "Track language is"):
                        MEDIA.validate_media(self.probe, self.expected, {})
            tags["language"] = "de-AT"
            with self.subTest(kind=kind), self.assertRaisesRegex(MEDIA.MediaError, "language differs"):
                MEDIA.validate_media(self.probe, self.expected, {})
            self.expected = expected_fixture()
            self.probe = probe_fixture()

    def test_final_und_audio_accepts_only_absence_or_an_und_tag(self) -> None:
        self.expected["audio"][0]["language"] = "und"
        tags = self.probe["streams"][1]["tags"]
        del tags["language"]
        MEDIA.validate_media(self.probe, self.expected, {})
        tags["LANGUAGE"] = "UND"
        MEDIA.validate_media(self.probe, self.expected, {})
        tags["language"] = "und"
        with self.assertRaisesRegex(MEDIA.MediaError, "duplicate language"):
            MEDIA.validate_media(self.probe, self.expected, {})
        del tags["LANGUAGE"]
        MEDIA.validate_media(self.probe, self.expected, {})
        for value in ("fra", "", None, "und-!", False, []):
            tags["language"] = value
            with self.subTest(value=value), self.assertRaisesRegex(MEDIA.MediaError, "audio language"):
                MEDIA.validate_media(self.probe, self.expected, {})

    def test_helper_errors_report_the_failure_without_provider_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            invalid = str(Path(directory) / "invalid.json")
            write_json(Path(invalid), {})
            commands = (
                ("private-art-tracks.py", ["catalogue", "--plan", invalid, "--output", invalid],
                 "[TRACK_SELECTION]", "extractor"),
                ("private-art-media.py", ["validate", "--expected", invalid, "--plan", invalid, "--probe", invalid],
                 "Error [MEDIA_VALIDATION]", "Selection policy changed"),
                ("private-art-subtitle.py", ["build", "--expected", invalid, "--plan", invalid,
                                             "--directory", directory, "--output", invalid],
                 "[SUBTITLE_VALIDATION]", "executed plan does not match"),
            )
            for helper, arguments, prefix, cause in commands:
                with self.subTest(helper=helper):
                    failed = subprocess.run([sys.executable, "-B", str(PROJECT / helper), *arguments],
                                            capture_output=True, text=True, check=False)
                    self.assertEqual(failed.returncode, 65)
                    self.assertIn(prefix, failed.stderr)
                    self.assertIn(cause.casefold(), failed.stderr.casefold())
                    self.assertNotIn("arte", failed.stderr.casefold())

    def test_missing_language_requires_exact_und_audio_selection(self) -> None:
        for index, kind, expected_language in ((1, "audio", "fra"), (2, "subtitles", "und")):
            probe = copy.deepcopy(self.probe)
            del probe["streams"][index]["tags"]["language"]
            self.expected[kind][0]["language"] = expected_language
            with self.subTest(kind=kind), self.assertRaisesRegex(MEDIA.MediaError, "Track language is missing"):
                MEDIA.validate_media(probe, self.expected, {})
            self.expected = expected_fixture()

    def test_und_audio_still_requires_title_dispositions_duration_and_packets(self) -> None:
        self.expected["audio"][0]["language"] = "und"
        del self.probe["streams"][1]["tags"]["language"]
        for field, value, reason in (("title", "other", "title"), ("default", 0, "default"),
                                     ("visual_impaired", 1, "disposition"), ("duration", "4", "duration"),
                                     ("end", "2", "packets end"), ("tail_complete", False, "packet evidence")):
            probe = copy.deepcopy(self.probe)
            audio = probe["streams"][1]
            if field == "title":
                audio["tags"][field] = value
            elif field in ("default", "visual_impaired"):
                audio["disposition"][field] = value
            else:
                probe["packet_evidence"]["1"][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(MEDIA.MediaError, reason):
                MEDIA.validate_media(probe, self.expected, {})

    def test_copyts_progress_offset_cannot_hide_a_truncated_packet_tail(self) -> None:
        duration = Decimal("4881.527")
        last_report = Decimal("4721.727")
        # FFmpeg -copyts makes out_time relative to the first report. The
        # verifier uses the independently observed media clock through EOF.
        for i, selected in enumerate((self.expected["video"], self.expected["audio"][0])):
            selected["duration"] = str(duration)
            self.probe["packet_evidence"][str(i)].update(
                duration=str(duration), end=str(duration), target=str(duration - MEDIA.tolerance(duration)))
        MEDIA.validate_media(self.probe, self.expected, {})
        self.probe["packet_evidence"]["1"]["end"] = str(last_report)
        with self.assertRaisesRegex(MEDIA.MediaError, "packets end"):
            MEDIA.validate_media(self.probe, self.expected, {})

    def test_each_audio_tail_is_required(self) -> None:
        self.expected["audio"].append(dict(self.expected["audio"][0], id="fr", default=False, language="fr"))
        self.probe["streams"].insert(2, {"index": 3, "codec_type": "audio", "tags": {"language": "fra"}})
        self.remove_fixture_subtitle(self.probe)
        self.probe["packet_evidence"]["3"] = dict(self.probe["packet_evidence"]["1"], end="2")
        with self.assertRaisesRegex(MEDIA.MediaError, "packets end"):
            MEDIA.validate_media(self.probe, self.expected, {}, source=True)

    def component_fixture(self, source: dict) -> list[Path]:
        self.expected.update(plan_digest="1" * 64, selection_digest="2" * 64)
        source.update(version=1, plan_digest=self.expected["plan_digest"],
                      selection_digest=self.expected["selection_digest"], files=[])
        paths = [Path("/private/video"), Path("/private/audio")]
        tracks = [self.expected["video"], *self.expected["audio"]]
        for index, (path, track) in enumerate(zip(paths, tracks, strict=True), 3):
            track["source_identity"] = str(index) * 64
            source["files"].append({"path": str(path), "source_identity": track["source_identity"]})
        return paths

    def test_retained_streams_are_checked_once_before_clock_comparison(self) -> None:
        source = copy.deepcopy(self.probe)
        self.remove_fixture_subtitle(source)
        self.add_fixture_clocks(source, self.probe)
        paths = self.component_fixture(source)
        with (mock.patch.object(MEDIA, "component_paths", return_value=paths),
              mock.patch.object(MEDIA, "check_counts", wraps=MEDIA.check_counts) as counts):
            MEDIA.validate_media(self.probe, self.expected, {}, components=source)
            self.assertEqual(sum(call.args[0] is source for call in counts.call_args_list), 1)
            source["streams"][1]["tags"]["language"] = "deu"
            with mock.patch.object(MEDIA, "compare_clocks") as compare:
                with self.assertRaisesRegex(MEDIA.MediaError, "language differs"):
                    MEDIA.validate_media(self.probe, self.expected, {}, components=source)
                # A mismatched audio record takes precedence over its invalid language.
                video, audio = source["files"]
                for field in ("path", "source_identity"):
                    with (self.subTest(field=field), mock.patch.dict(audio, {field: video[field]}),
                          self.assertRaisesRegex(MEDIA.MediaError, r"^Source timing provenance changed\Z")):
                        MEDIA.validate_media(self.probe, self.expected, {}, components=source)
                compare.assert_not_called()

    def test_packet_inventory_matches_every_stream_before_comparing_clocks(self) -> None:
        source = copy.deepcopy(self.probe)
        self.remove_fixture_subtitle(source)
        self.add_fixture_clocks(source, self.probe)
        MEDIA.validate_media(self.probe, self.expected, {}, baseline=source)
        duplicate = copy.deepcopy(self.probe)
        duplicate["streams"][1]["index"] = 0
        del duplicate["packet_evidence"]["1"]
        with self.assertRaisesRegex(MEDIA.MediaError, r"^Output contains duplicate or invalid stream indices\Z"):
            MEDIA.validate_media(duplicate, self.expected, {})
        paths = self.component_fixture(source)
        for phase in ("output", "source", "baseline", "components"):
            original = self.probe if phase == "output" else source
            for index in original["packet_evidence"]:
                for fault in ("missing", "extra", "renamed", None, [], False, "text"):
                    probe = copy.deepcopy(original)
                    evidence = probe["packet_evidence"]
                    if fault == "missing":
                        del evidence[index]
                    elif fault == "extra":
                        evidence["9"] = evidence[index]
                    elif fault == "renamed":
                        evidence["9"] = evidence.pop(index)
                    else:
                        evidence[index] = fault
                    with (self.subTest(phase=phase, index=index, fault=fault),
                          self.assertRaisesRegex(MEDIA.MediaError, "^Packet evidence does not match the stream inventory$")):
                        if phase == "components":
                            with mock.patch.object(MEDIA, "component_paths", return_value=paths):
                                MEDIA.validate_media(self.probe, self.expected, {}, components=probe)
                        elif phase == "baseline":
                            MEDIA.validate_media(self.probe, self.expected, {}, baseline=probe)
                        else:
                            MEDIA.validate_media(probe, self.expected, {}, source=phase == "source")

    def test_video_truncation_is_not_masked_by_subtitle_duration(self) -> None:
        self.probe["packet_evidence"]["0"]["end"] = "2"
        with self.assertRaisesRegex(MEDIA.MediaError, "packets end"):
            MEDIA.validate_media(self.probe, self.expected, {})

    def test_audio_duration_must_match_selected_source(self) -> None:
        for duration in ("4", "18.999"):
            self.probe["packet_evidence"]["1"]["duration"] = duration
            with self.subTest(duration=duration), self.assertRaisesRegex(
                    MEDIA.MediaError, r"^Video or audio duration differs from its selected source\Z"):
                MEDIA.validate_media(self.probe, self.expected, {})

        # Exactly 1 s from the selected audio, but 1.5 s from the video.
        self.expected["audio"][0]["duration"] = 20.5
        self.probe["packet_evidence"]["1"].update(duration="21.5", target="20.5", end="21.5")
        with self.assertRaisesRegex(MEDIA.MediaError, r"^Audio and video durations are inconsistent\Z"):
            MEDIA.validate_media(self.probe, self.expected, {})

        # A missing requested duration falls back to the measured video.
        # Both sub-ten-second streams have a one-second tail allowance.
        self.expected["video"]["duration"] = 9
        self.probe["packet_evidence"]["0"].update(duration="9", end="9", target="8")
        stream = self.probe["streams"][1]
        stream["duration"] = "8.5"
        head = [{"pts_time": "0", "dts_time": "0", "size": "40"}]
        for selected, threshold in ((None, "8"), (8.5, "7.5")):
            with self.subTest(requested=selected):
                track = self.expected["audio"][0]
                track["duration"] = selected
                tail = [{"pts_time": "8.48", "dts_time": "8.48", "duration_time": "0.02", "size": "40"}]
                with fixture_probe(Path("fixture"), (1, r"0(?:\.0+)?%9223372036854", {"packets": tail}),
                                   (1, r"%\+5", {"packets": head})):
                    packet = MEDIA.stream_evidence(Path("fixture"), stream, track, Decimal(9))
                self.probe["packet_evidence"]["1"] = packet
                self.assertEqual(Decimal(packet["end"]), Decimal("8.5"))
                MEDIA.validate_media(self.probe, self.expected, {})
                self.assertEqual(Decimal(packet["target"]), Decimal(threshold))
                packet["end"] = str(Decimal(threshold) - Decimal("0.001"))
                with self.assertRaisesRegex(MEDIA.MediaError, "^Video or audio packets end before the required duration$"):
                    MEDIA.validate_media(self.probe, self.expected, {})

    def test_packet_tail_uses_the_longer_duration_and_caps_the_allowance(self) -> None:
        path = Path("fixture")
        stream = self.probe["streams"][1]
        track = self.expected["audio"][0]
        # Independent literal thresholds for a 2% allowance and the five-second cap.
        for duration, requested, video_target, seek, target, wrong in (
                (100, 99, "98", "95", "103", "102.02"),
                (99, 100, "97.02", "95", "103", "103.001"),
                (98, 100, "96.04", "95", "103", "103.001"),
                (400, 400, "395", "395", "400", "397")):
            with self.subTest(duration=duration):
                self.expected["video"]["duration"] = duration
                self.probe["packet_evidence"]["0"].update(duration=str(duration), target=video_target, end=str(duration))
                stream.update(start_time="5", duration=str(duration))
                track["duration"] = requested
                with fixture_probe(path, (1, seek + r"(?:\.0+)?%9223372036854", {"packets": [{"pts_time": target, "size": "40"}]}),
                                   (1, r"%\+5", {"packets": [{"pts_time": "5", "size": "40"}]})):
                    packet = MEDIA.stream_evidence(path, stream, track, Decimal(duration))
                self.assertEqual(Decimal(packet["target"]), Decimal(target))
                self.probe["packet_evidence"]["1"] = packet
                MEDIA.validate_media(self.probe, self.expected, {})
                packet["end"] = str(Decimal(target) - Decimal("0.001"))
                with self.assertRaisesRegex(MEDIA.MediaError, r"^Video or audio packets end before the required duration\Z"):
                    MEDIA.validate_media(self.probe, self.expected, {})
                packet["target"] = wrong
                with self.assertRaisesRegex(MEDIA.MediaError, r"^Packet evidence does not match the requested stream duration\Z"):
                    MEDIA.validate_media(self.probe, self.expected, {})

    def test_track_count_prevents_silent_loss_and_extra_streams(self) -> None:
        for change in ("missing", "extra"):
            with self.subTest(change=change):
                probe = copy.deepcopy(self.probe)
                if change == "missing":
                    probe["streams"].pop()
                else:
                    probe["streams"].append(dict(probe["streams"][-1], index=3))
                with self.assertRaisesRegex(MEDIA.MediaError, "Output track count differs"):
                    MEDIA.validate_media(probe, self.expected, {})

    def test_final_track_failures_preserve_order_before_reference_and_clocks(self) -> None:
        source = copy.deepcopy(self.probe)
        self.remove_fixture_subtitle(source)
        self.add_fixture_clocks(source, self.probe)
        video, audio, subtitle = self.probe["streams"]
        # Deliberately store streams out of validation order.
        self.probe["streams"].reverse()
        # Start with every fault present and repair the first one after each refusal.
        missing = object()
        repairs = []
        for record, key, value, reason in (
            (audio["tags"], "title", "wrong", "Output track title differs from the selection"),
            (subtitle["tags"], "language", "deu", "Output language differs from the selected source"),
            (self.probe["packet_evidence"]["2"], "count", 0, "Selected subtitle contains no packets"),
            (subtitle["tags"], "title", "wrong", "Output track title differs from the selection"),
            (subtitle["disposition"], "default", 0, "Output default track disposition differs from the selection"),
            (subtitle["disposition"], "forced", 1, "Output forced subtitle disposition differs from the selection"),
            (self.probe, "subtitle_cues", {}, "Final subtitle reference inventory changed"),
            (video["disposition"], "default", 0, "Output video default disposition is invalid"),
            (self.probe["format"]["tags"], "comment", "wrong", "Output retains unexpected extraction metadata"),
            (self.probe, "chapters", [{"id": 1}], "Output retains chapters or has an invalid chapter inventory"),
            (video, "tags", {"title": "wrong"}, "Output retains unexpected stream metadata"),
            (video["disposition"], "comment", 1, "Output retains an unexpected stream disposition"),
            (audio["tags"], "comment", "wrong", "Output retains unexpected stream metadata"),
            (subtitle["disposition"], "comment", 1, "Output retains an unexpected stream disposition"),
        ):
            repairs.append((record, key, record.get(key, missing), reason))
            record[key] = value
        for index, (record, key, original, reason) in enumerate(repairs, 1):
            with (self.subTest(index=index, reason=reason),
                  mock.patch.object(MEDIA, "read_subtitle_reference", wraps=MEDIA.read_subtitle_reference) as reference,
                  mock.patch.object(MEDIA, "compare_clocks", wraps=MEDIA.compare_clocks) as clocks):
                with self.assertRaises(MEDIA.MediaError) as failure:
                    MEDIA.validate_media(self.probe, self.expected, {}, baseline=source)
                self.assertEqual(str(failure.exception), reason)
                # Step 7 reaches the subtitle reference and step 8 reaches the baseline clocks.
                self.assertEqual(reference.call_count, int(index >= 7))
                self.assertEqual(clocks.call_count, int(index >= 8))
            if original is missing:
                del record[key]
            else:
                record[key] = original
        MEDIA.validate_media(self.probe, self.expected, {}, baseline=source)

    def test_language_default_forced_and_title_are_checked(self) -> None:
        for field, value, reason in (("language", "deu", "language differs from the selected source"), ("title", "wrong", "track title differs")):
            with self.subTest(field=field):
                candidate = copy.deepcopy(self.probe)
                candidate["streams"][2]["tags"][field] = value
                with self.assertRaisesRegex(MEDIA.MediaError, reason):
                    MEDIA.validate_media(candidate, self.expected, {})
        for field, reason in (("default", "default track disposition"), ("forced", "forced subtitle disposition")):
            with self.subTest(field=field):
                candidate = copy.deepcopy(self.probe)
                candidate["streams"][2]["disposition"][field] ^= 1
                with self.assertRaisesRegex(MEDIA.MediaError, reason):
                    MEDIA.validate_media(candidate, self.expected, {})
        for index, field, bit, reason in (
                (0, "default", 1, "Output video default disposition is invalid"),
                (1, "default", 1, "Output default track disposition differs from the selection"),
                (1, "forced", 0, "Output forced audio disposition differs from the selection"),
                (2, "forced", 0, "Output forced subtitle disposition differs from the selection")):
            for value in (bool(bit), float(bit)):
                with self.subTest(index=index, field=field, value=value):
                    candidate = copy.deepcopy(self.probe)
                    candidate["streams"][index]["disposition"][field] = value
                    with self.assertRaisesRegex(MEDIA.MediaError, f"^{reason}$"):
                        MEDIA.validate_media(candidate, self.expected, {})

        # Only subtitle roles can authorize a forced track in the remux.
        self.expected["audio"][0]["forced"] = False
        self.expected["subtitles"][0].update(role="forced", forced=True)
        self.probe["streams"][2]["disposition"]["forced"] = 1
        MEDIA.validate_media(self.probe, self.expected, {})
        self.probe["streams"][1]["disposition"]["forced"] = 1
        with self.assertRaisesRegex(MEDIA.MediaError, r"^Output forced audio disposition differs from the selection\Z"):
            MEDIA.validate_media(self.probe, self.expected, {})
        for value in (True, "1"):
            self.expected["audio"][0]["forced"] = value
            with self.subTest(audio_forced=value), self.assertRaisesRegex(MEDIA.MediaError, "^Forced audio disposition is invalid$"):
                MEDIA.validate_media(self.probe, self.expected, {})

    def test_attachment_disposition_requires_integer_zero_when_present(self) -> None:
        MEDIA.validate_media(self.probe, self.expected, {})
        for stream in self.probe["streams"]:
            stream["disposition"]["attached_pic"] = 0
        MEDIA.validate_media(self.probe, self.expected, {})
        for stream in self.probe["streams"]:
            for value in (1, -1, False, 0.0, None, "", [], {}):
                with self.subTest(index=stream["index"], value=value):
                    stream["disposition"]["attached_pic"] = value
                    with self.assertRaisesRegex(MEDIA.MediaError, "^Output contains an unexpected stream or attachment$"):
                        MEDIA.validate_media(self.probe, self.expected, {})
            stream["disposition"]["attached_pic"] = 0

    def test_unexpected_stream_types_use_the_same_media_refusal(self) -> None:
        reason = "Output contains an unexpected stream or attachment"
        for index in range(len(self.probe["streams"])):
            for kind in ("data", None, True, 1, [], {"type": "audio"}):
                probe = copy.deepcopy(self.probe)
                probe["streams"][index]["codec_type"] = kind
                with self.subTest(index=index, kind=kind):
                    with self.assertRaises(MEDIA.MediaError) as caught:
                        MEDIA.content_streams(probe)
                    self.assertEqual(str(caught.exception), reason)

    def test_source_disposition_can_be_absent_but_must_be_an_object_if_present(self) -> None:
        self.remove_fixture_subtitle(self.probe)
        video = self.probe["streams"][0]
        del video["disposition"]
        MEDIA.validate_media(self.probe, self.expected, {}, source=True)
        for value in (None, False, [], ""):
            video["disposition"] = value
            with self.subTest(value=value), self.assertRaisesRegex(MEDIA.MediaError, r"^Output contains an invalid disposition\Z"):
                MEDIA.validate_media(self.probe, self.expected, {}, source=True)

    def test_source_language_mismatch_cannot_be_relabelled(self) -> None:
        self.remove_fixture_subtitle(self.probe)
        audio = self.probe["streams"][1]
        for tags in ({}, {"language": "und"}, {"LANGUAGE": "UND"}, {"Language": "Und"},
                     {"LANGUAGE": "jpn"}, {"Language": "ja-JP"}):
            with self.subTest(accepted=tags):
                audio["tags"] = tags
                MEDIA.validate_media(self.probe, self.expected, {}, source=True)
        for tags, reason in (({"language": "deu"}, "language differs"),
                             ({"LANGUAGE": "deu"}, "language differs"),
                             ({"language": "und-Latn"}, "language differs"),
                             ({"language": "UND-!"}, "Track language is invalid"),
                             ({"language": "und", "Language": "UND"}, "duplicate language"),
                             ({"language": "jpn", "Language": "deu"}, "duplicate language"),
                             ({"language": None}, "Track language is missing"),
                             ([], "invalid track metadata")):
            with self.subTest(rejected=tags), self.assertRaisesRegex(MEDIA.MediaError, reason):
                audio["tags"] = tags
                MEDIA.validate_media(self.probe, self.expected, {}, source=True)
        final = probe_fixture()
        self.add_fixture_clocks(self.probe, final)
        audio["tags"] = {"LANGUAGE": "jpn"}
        MEDIA.validate_media(final, self.expected, {}, baseline=self.probe)
        audio["tags"] = {"LANGUAGE": "deu"}
        with self.assertRaisesRegex(MEDIA.MediaError, "language differs"):
            MEDIA.validate_media(final, self.expected, {}, baseline=self.probe)
        audio["tags"] = {"LANGUAGE": "UND"}
        MEDIA.validate_media(final, self.expected, {}, baseline=self.probe)
        final["streams"][1]["tags"]["language"] = "UND"
        with self.assertRaisesRegex(MEDIA.MediaError, "language differs"):
            MEDIA.validate_media(final, self.expected, {}, baseline=self.probe)

    def test_expected_track_errors_precede_identifiers_and_default_counts(self) -> None:
        audio = self.expected["audio"][0]
        subtitles = self.expected["subtitles"]
        second = subtitles[0].copy()
        audio.update(language=None, title="", default=1, role="full", forced=0)
        subtitles[0].update(role="main", forced=True)
        subtitles.append(None)
        role_error = "Selection contains an excluded or unknown track role; select the tracks again"
        # Repair only the first fault after each refusal.
        for record, key, value, reason in (
                (audio, "language", "ja", "Track language is missing or invalid"),
                (audio, "title", "Japanese", "Track title is invalid"),
                (audio, "default", False, "Default disposition is invalid"),
                (audio, "role", "main", role_error),
                (audio, "forced", False, "Forced audio disposition is invalid"),
                (subtitles[0], "role", "full", role_error),
                (subtitles[0], "forced", 0, "Forced subtitle disposition is invalid"),
                (subtitles[0], "forced", False, "Forced subtitle disposition is invalid"),
                (subtitles, 1, second, "Expected track is invalid"),
                (second, "id", "fr-alt", "Selection contains an invalid or repeated subtitle identifier"),
                (audio, "default", True, "Selection requires exactly one default audio"),
                (second, "default", False, "Selection contains several default subtitles")):
            with self.subTest(key=key, repair=value, reason=reason):
                with self.assertRaises(MEDIA.MediaError) as caught:
                    MEDIA.checked_expected(self.expected)
                self.assertEqual(str(caught.exception), reason)
            record[key] = value
        MEDIA.checked_expected(self.expected)

    def test_expected_titles_exclude_ascii_controls(self) -> None:
        audio = self.expected["audio"][0]
        for title in (..., None, "x\x00", "x\x1f", "x\x7f", "x" * 257):
            with self.subTest(title=title), self.assertRaisesRegex(MEDIA.MediaError, "^Track title is invalid$"):
                if title is ...:
                    del audio["title"]
                else:
                    audio["title"] = title
                MEDIA.checked_expected(self.expected)
        audio["title"] = "é" * 254 + " \x80"
        MEDIA.checked_expected(self.expected)

    def test_track_role_containers_receive_the_standard_refusal(self) -> None:
        reason = "Selection contains an excluded or unknown track role; select the tracks again"
        for kind in ("audio", "subtitles"):
            for role in (["main"], {"private-sentinel": "full"}):
                expected = expected_fixture()
                expected[kind][0]["role"] = role
                with self.subTest(kind=kind, role=role, level="helper"):
                    with self.assertRaises(MEDIA.MediaError) as caught:
                        MEDIA.checked_expected(expected)
                    self.assertEqual(str(caught.exception), reason)
                with self.subTest(kind=kind, role=role, level="command"), tempfile.TemporaryDirectory() as directory:
                    plan, tracks = Path(directory) / "plan.json", Path(directory) / "tracks.json"
                    write_json(plan, {})
                    write_json(tracks, expected)
                    result = subprocess.run([sys.executable, "-IB", PROJECT / "private-art-media.py",
                                             "remux-arguments", "--expected", tracks, "--plan", plan],
                                            capture_output=True, timeout=10)
                    self.assertEqual((result.returncode, result.stdout), (65, b""))
                    self.assertEqual(result.stderr, f"Error [MEDIA_VALIDATION]: {reason}.\n".encode())

    def test_excluded_role_and_hearing_disposition_are_rejected(self) -> None:
        self.expected["audio"][0]["role"] = "hearing_impaired"
        with self.assertRaisesRegex(MEDIA.MediaError, "excluded"):
            MEDIA.validate_media(self.probe, self.expected, {})
        self.expected["audio"][0]["role"] = "main"
        self.probe["streams"][2]["disposition"]["hearing_impaired"] = 1
        with self.assertRaisesRegex(MEDIA.MediaError, "excluded"):
            MEDIA.validate_media(self.probe, self.expected, {})

    def test_adjacent_track_policy_change(self) -> None:
        video = {"format_id": "video", "vcodec": "avc1", "acodec": "none", "protocol": "https",
                 "ext": "mp4", "url": "https://example.invalid/video.mp4"}
        audio = {"format_id": "audio", "vcodec": "none", "acodec": "aac", "protocol": "https",
                 "ext": "m4a", "url": "https://example.invalid/audio.m4a", "language": "fr"}
        raw = {"extractor_key": "ArteTV", "id": "fixture", "duration": 20, "formats": [video, audio],
               "requested_downloads": [{"requested_formats": [video, audio]}]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("private-aria2-plan.py", "private-art-media.py"):
                shutil.copyfile(PROJECT / name, root / name)
            tracks = root / "private-art-tracks.py"
            source = (PROJECT / tracks.name).read_text(encoding="utf-8")
            original = f'POLICY = "{TRACKS.POLICY}"'
            changed = TRACKS.POLICY + "-fixture"
            self.assertEqual(source.count(original), 1)
            tracks.write_text(source.replace(original, f'POLICY = "{changed}"'), encoding="utf-8")
            copied_spec = importlib.util.spec_from_file_location("changed_art_tracks", tracks)
            producer = importlib.util.module_from_spec(copied_spec)
            copied_spec.loader.exec_module(producer)
            self.assertEqual(producer.POLICY, changed)
            plan_path, expected_path = root / "plan.json", root / "expected.json"
            classify = [sys.executable, "-I", "-B", root / "private-aria2-plan.py", "classify", "--plan", plan_path]
            remux = [sys.executable, "-I", "-B", root / "private-art-media.py", "remux-arguments",
                     "--plan", plan_path, "--expected", expected_path]
            for module in (TRACKS, producer):
                catalogue = module.build_catalogue(raw, fetch=self.fail)
                selection = module.choose(catalogue, audio_mode="auto", subtitle_mode="none")
                plan, expected, _ = module.apply_selection(raw, catalogue, selection, fetch=self.fail)
                self.assertEqual(plan["arte_selection"]["policy"], module.POLICY)
                self.assertEqual(expected["policy"], module.POLICY)
                write_json(plan_path, plan)
                write_json(expected_path, expected)
                route = subprocess.run(classify, capture_output=True, timeout=10)
                options = subprocess.run(remux, capture_output=True, timeout=10)
                if module is TRACKS:
                    for result, reason in ((route, b"track filtering is required"), (options, b"Selection policy changed")):
                        self.assertEqual((result.returncode, result.stdout), (65, b""), result.stderr)
                        self.assertIn(reason, result.stderr)
                else:
                    for result in (route, options):
                        self.assertEqual((result.returncode, result.stderr), (0, b""))
                    self.assertEqual(route.stdout, b"transport=native\ntransfer_count=2\n")
                    self.assertIn(b"language=fra", options.stdout.split(b"\0"))
            tracks.unlink()
            for command, reason in ((classify, b"track filtering policy is unavailable"),
                                    (remux, b"Provenance validator is unavailable")):
                result = subprocess.run(command, capture_output=True, timeout=10)
                self.assertEqual((result.returncode, result.stdout), (65, b""), result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertNotIn(os.fsencode(directory), result.stderr)
            write_json(plan_path, {"requested_downloads": [video]})
            route = subprocess.run(classify, capture_output=True, timeout=10)
            self.assertEqual((route.returncode, route.stderr), (0, b""))
            self.assertEqual(route.stdout, b"transport=native\ntransfer_count=1\n")

    def test_excluded_tracks_cannot_be_authorized_by_remux_metadata(self) -> None:
        for role in ("description", "audio_description", "audio_comfort"):
            expected = copy.deepcopy(self.expected)
            expected["audio"][0]["role"] = role
            with self.subTest(role=role), self.assertRaisesRegex(MEDIA.MediaError, "excluded"):
                MEDIA.remux_arguments(expected, {})
        for index, field, value in ((1, "disposition", {"visual_impaired": 1}),
                                    (1, "disposition", {"descriptions": 1}),
                                    (2, "disposition", {"hearing_impaired": 1}),
                                    (1, "tags", {"title": "Hörfilm"}),
                                    (1, "tags", {"title": "Klare Sprache"}),
                                    (2, "tags", {"title": "Dla osób niesłyszących"})):
            probe = copy.deepcopy(self.probe)
            probe["streams"][index][field].update(value)
            with self.subTest(value=value), self.assertRaisesRegex(MEDIA.MediaError, "excluded"):
                MEDIA.validate_media(probe, self.expected, {})

    def test_audio_only_dispositions_and_titles_are_checked_before_publication(self) -> None:
        ordinary = {"codec_type": "audio", "disposition": {"visual_impaired": 0}, "tags": {"language": "fr-CA"}}
        MEDIA.check_audio_only({"streams": [ordinary]})
        for flag in ("hearing_impaired", "visual_impaired", "descriptions", "captions"):
            for value in (1, False, 0.0, None):
                with (self.subTest(flag=flag, value=value),
                      self.assertRaisesRegex(MEDIA.MediaError, r"^Output contains an excluded accessibility disposition\Z")):
                    MEDIA.check_audio_only({"streams": [dict(ordinary, disposition={flag: value})]})
        for tags in ({"title": "Audiodescripción"}, {"handler_name": "Klare Sprache"}):
            with (self.subTest(tags=tags),
                  self.assertRaisesRegex(MEDIA.MediaError, r"^Output contains excluded accessibility metadata\Z")):
                MEDIA.check_audio_only({"streams": [dict(ordinary, tags=tags)]})
        for streams in ([], [ordinary, ordinary], [{"codec_type": "audio"}]):
            with self.assertRaisesRegex(MEDIA.MediaError, "one independently identified audio"):
                MEDIA.check_audio_only({"streams": streams})

    def test_nested_accessibility_error_remains_a_private_media_refusal(self) -> None:
        nested: dict = {"title": "private-sentinel"}
        for _ in range(15):
            nested = {"metadata": nested}
        self.expected["audio"][0]["metadata"] = nested
        with self.assertRaisesRegex(MEDIA.MediaError, "^Track accessibility metadata is invalid$") as caught:
            MEDIA.checked_expected(self.expected)
        self.assertIsInstance(caught.exception.__cause__, MEDIA.track_validator().ArteError)
        self.assertEqual(str(caught.exception.__cause__), "Track metadata nesting exceeds its limit")
        with tempfile.TemporaryDirectory() as directory:
            probe = Path(directory) / "probe.json"
            write_json(probe, {"streams": [{"codec_type": "audio", "disposition": {}, "tags": nested}]})
            result = subprocess.run([sys.executable, "-IB", str(PROJECT / "private-art-media.py"),
                                     "check-audio", "--probe", str(probe)], capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 65)
            self.assertEqual(result.stdout, b"")
            self.assertEqual(result.stderr, b"Error [MEDIA_VALIDATION]: Track accessibility metadata is invalid.\n")

    def test_empty_subtitle_and_extraction_metadata_are_rejected(self) -> None:
        self.probe["packet_evidence"]["2"]["count"] = 0
        with self.assertRaisesRegex(MEDIA.MediaError, "no packets"):
            MEDIA.validate_media(self.probe, self.expected, {})
        # The subtitle probe records presence from a single packet, unlike audio/video counts.
        for value in (True, 1.0, 1.5, 2):
            self.probe["packet_evidence"]["2"]["count"] = value
            with self.subTest(count=value), self.assertRaisesRegex(MEDIA.MediaError, "^Selected subtitle packet evidence is invalid$"):
                MEDIA.validate_media(self.probe, self.expected, {})
        self.probe["packet_evidence"]["2"]["count"] = 1
        self.probe["format"]["tags"]["comment"] = "private metadata must disappear"
        with self.assertRaisesRegex(MEDIA.MediaError, "extraction metadata"):
            MEDIA.validate_media(self.probe, self.expected, {})

    def test_remux_copies_every_stream_and_strips_metadata(self) -> None:
        self.expected["subtitles"].append(dict(self.expected["subtitles"][0], id="es", language="es",
                                               title="Spanish full", default=False))
        arguments = MEDIA.remux_arguments(self.expected, {})
        self.assertEqual(arguments[:5], ["-copyts", "-i", "/private/fr.srt", "-i", "/private/es.srt"])
        maps = [arguments[index:index + 2] for index, option in enumerate(arguments) if option == "-map"]
        self.assertEqual(maps, [["-map", "0"], ["-map", "1:0"], ["-map", "2:0"]])
        codecs = [arguments[index:index + 2] for index, option in enumerate(arguments)
                  if option.split(":", 1)[0] in {"-c", "-codec", "-vcodec", "-acodec", "-scodec", "-dcodec"}]
        self.assertEqual(codecs, [["-c", "copy"]])
        metadata = [arguments[index:index + 2] for index, option in enumerate(arguments)
                    if option.split(":", 1)[0] == "-map_metadata"]
        self.assertCountEqual(metadata, [["-map_metadata", "-1"], ["-map_metadata:s", "-1"]])
        chapters = [arguments[index:index + 2] for index, option in enumerate(arguments) if option == "-map_chapters"]
        self.assertEqual(chapters, [["-map_chapters", "-1"]])
        self.assertIn("language=jpn", arguments)
        self.assertIn("language=fra", arguments)
        self.assertNotIn("-vf", arguments)

        self.expected["audio"].append(dict(self.expected["audio"][0], id="de", language="de",
                                           format_id="audio-de", title="German audio", default=False))
        full, forced = self.expected["subtitles"]
        forced.update(id="es-forced", title="Spanish forced", role="forced", forced=True)
        for full_default, first, second in ((True, "default", "forced"), (False, "0", "default+forced")):
            full["default"], forced["default"] = full_default, not full_default
            arguments = MEDIA.remux_arguments(self.expected, {})
            dispositions = [arguments[index:index + 2] for index, option in enumerate(arguments)
                            if option.split(":", 1)[0] == "-disposition"]
            self.assertCountEqual(dispositions, [
                ["-disposition:v:0", "default"], ["-disposition:a:0", "default"], ["-disposition:a:1", "0"],
                ["-disposition:s:0", first], ["-disposition:s:1", second],
            ])

    def test_final_subtitle_inventory_requires_exact_track_ids(self) -> None:
        """Check the complete inventory before comparing any individual cue."""
        good = self.probe["subtitle_cues"]["fr"]
        reason = r"^Final subtitle reference inventory changed\Z"
        for cues in ({"fr": good, "de": good}, {"de": good}, {"fr": [], "de": good}):
            with self.subTest(cues=cues), self.assertRaisesRegex(MEDIA.MediaError, reason):
                MEDIA.validate_media(dict(self.probe, subtitle_cues=cues), self.expected, {})

    def test_subtitle_final_cues_require_exact_count_text_and_milliseconds(self) -> None:
        cue = {"start_ms": 0, "end_ms": 1, "text": "Complete dialogue"}
        prepared = {"tracks": [{"id": "fr", "cues": [cue]}]}
        probe = copy.deepcopy(self.probe)
        with mock.patch.object(MEDIA, "read_subtitle_reference", return_value=prepared):
            probe["subtitle_cues"]["fr"] = [dict(cue)]
            MEDIA.validate_media(probe, self.expected, {})
            for field, value in (("start_ms", False), ("start_ms", 0.0), ("end_ms", True), ("end_ms", 1.0)):
                with self.subTest(probe_field=field, value=value):
                    probe["subtitle_cues"]["fr"] = [{**cue, field: value}]
                    reason = r"^Final subtitle cues differ in count, text or exact millisecond timing\Z"
                    with self.assertRaisesRegex(MEDIA.MediaError, reason):
                        MEDIA.validate_media(probe, self.expected, {})
        for change in ("missing", "empty", "text", "start", "end"):
            with self.subTest(change=change):
                probe = copy.deepcopy(self.probe)
                cue = probe["subtitle_cues"]["fr"][0]
                if change == "missing":
                    del probe["subtitle_cues"]["fr"]
                elif change == "empty":
                    probe["subtitle_cues"]["fr"] = []
                elif change == "text":
                    cue["text"] = "wrong dialogue"
                else:
                    cue[change + "_ms"] += 1
                reason = "subtitle reference inventory" if change == "missing" else "subtitle cues"
                with self.assertRaisesRegex(MEDIA.MediaError, reason):
                    MEDIA.validate_media(probe, self.expected, {})

    def test_nonzero_matroska_duration_tag_is_an_endpoint(self) -> None:
        stream = {"start_time": "5.020", "tags": {"DURATION": "00:00:09.052000000"}}
        self.assertEqual(MEDIA.duration_from_stream(stream), MEDIA.Decimal("4.032"))

    def test_stream_start_time_is_not_silently_reset(self) -> None:
        # A 20 s stream allows a 1 s tail margin. Retain the signed clock when
        # decoding Matroska endpoints, positioning FFprobe and checking its proof.
        path = Path("fixture")
        for fields, start, end, seek, target in (
                ({}, "0", "20", r"10(?:\.0+)?%9223372036854", "19"),
                ({"start_time": "N/A"}, "0", "20", r"10(?:\.0+)?%9223372036854", "19"),
                ({"start_time": 0}, "0", "20", r"10(?:\.0+)?%9223372036854", "19"),
                ({"start_time": "-0.000"}, "0", "20", r"10(?:\.0+)?%9223372036854", "19"),
                ({"start_time": "-0.125"}, "-0.125", "19.875", r"9\.875%9223372036854", "18.875"),
                ({"start_time": "5"}, "5", "25", r"15(?:\.0+)?%9223372036854", "24")):
            with self.subTest(fields=fields):
                tagged = {**fields, "tags": {"DURATION": "00:00:" + end}}
                self.assertEqual(MEDIA.duration_from_stream(tagged), Decimal(20))
                probe = probe_fixture()
                audio = probe["streams"][1]
                audio.update(fields, duration="20")
                with fixture_probe(path, (1, seek, {"packets": [{"pts_time": end, "size": "40"}]}),
                                   (1, r"%\+5", {"packets": [{"pts_time": start, "size": "40"}]})):
                    packet = MEDIA.stream_evidence(path, audio, self.expected["audio"][0], Decimal(20))
                self.assertEqual(Decimal(packet["target"]), Decimal(target))
                probe["packet_evidence"]["1"] = packet
                MEDIA.validate_media(probe, self.expected, {})

        reason = "^Stream start time is invalid$"
        for value in (None, True, "", [], "invalid", "NaN", "Infinity", "9000000001", "-9000000001"):
            with self.subTest(stage="tag", value=value), self.assertRaisesRegex(MEDIA.MediaError, reason):
                MEDIA.duration_from_stream({"start_time": value, "tags": {"DURATION": "00:00:20"}})
            audio = self.probe["streams"][1]
            audio.update(start_time=value, duration="20")
            with self.subTest(stage="probe", value=value):
                reply = {"packets": [{"pts_time": "20", "size": "40"}]}
                with mock.patch.object(MEDIA, "run_probe", return_value=reply) as read:
                    with self.assertRaisesRegex(MEDIA.MediaError, reason):
                        MEDIA.stream_evidence(path, audio, self.expected["audio"][0], Decimal(20))
                    read.assert_not_called()
            with self.subTest(stage="validate", value=value), self.assertRaisesRegex(MEDIA.MediaError, reason):
                MEDIA.validate_media(self.probe, self.expected, {})

    def test_original_packet_clock_cannot_be_rebased_or_stretched(self) -> None:
        stream = {"index": 0, "codec_name": "aac", "time_base": "1/1000"}
        evidence = {"0": {"first_pts_time": "5.020", "first_dts_time": "5.020", "end": "9.052", "tail_complete": True,
                           "terminal_packet": {"pts": "9.031", "dts": "9.031"},
                           "head_timestamps": [{"pts": "5.020", "dts": "5.020"}]}}
        MEDIA.compare_clocks([stream], evidence, [stream], copy.deepcopy(evidence))
        for codec in (..., None, "", " ", "unknown", "NONE", True, 1, []):
            with self.subTest(codec=codec):
                incomplete = stream.copy()
                if codec is ...:
                    del incomplete["codec_name"]
                else:
                    incomplete["codec_name"] = codec
                with self.assertRaisesRegex(MEDIA.MediaError, "Source codec identity is unavailable"):
                    MEDIA.compare_clocks([incomplete], evidence, [incomplete.copy()], copy.deepcopy(evidence))
        with self.assertRaisesRegex(MEDIA.MediaError, "Codec changed"):
            MEDIA.compare_clocks([dict(stream, codec_name="opus")], evidence, [stream], copy.deepcopy(evidence))
        for key in ("first_pts_time", "end"):
            altered = copy.deepcopy(evidence)
            altered["0"][key] = str(MEDIA.Decimal(altered["0"][key]) - MEDIA.Decimal("0.020"))
            with self.assertRaisesRegex(MEDIA.MediaError, "timestamps changed"):
                MEDIA.compare_clocks([stream], altered, [stream], evidence)
        altered = copy.deepcopy(evidence)
        altered["0"]["head_timestamps"][0]["dts"] = "5.000"
        with self.assertRaisesRegex(MEDIA.MediaError, "decode timestamps"):
            MEDIA.compare_clocks([stream], altered, [stream], evidence)

    def test_b_frames_compare_dts_for_corresponding_pts(self) -> None:
        current = {"index": 0, "codec_name": "h264", "time_base": "1/1000"}
        original = dict(current, time_base="1/90000")
        before = {"0": {"first_pts_time": "5", "first_dts_time": "4.92", "end": "9", "tail_complete": True,
                        "terminal_packet": {"pts": "8.96", "dts": "8.88"},
                        "head_timestamps": [{"pts": "5.00", "dts": "4.92"},
                                            {"pts": "5.04", "dts": "4.96"},
                                            {"pts": "5.08", "dts": "5.00"}]}}
        after = copy.deepcopy(before)
        after["0"]["first_dts_time"] = "5"
        after["0"]["head_timestamps"][0]["dts"] = None
        after["0"]["head_timestamps"][1]["dts"] = None
        MEDIA.compare_clocks([current], after, [original], before)
        after["0"]["head_timestamps"][2]["dts"] = "5.08"
        with self.assertRaisesRegex(MEDIA.MediaError, "decode timestamps"):
            MEDIA.compare_clocks([current], after, [original], before)

    def test_initial_packet_windows_pair_each_corresponding_occurrence_once(self) -> None:
        stream = {"index": 0, "codec_type": "video", "codec_name": "h264", "time_base": "1/1000"}
        common = [(0, 0), (1000, 1000), (1001, 1001), (2000, 2000)]
        repeated = [(0, 0), (1000, 950), (1000, 975), (2000, 2000)]
        border = [(0, 0), (2, 2), (10, 10)]
        extra = [(0, 0), (1, 1), (2, 2), (10, 10)]
        # No exact PTS in the first segment. Matching inner packets displaces two pairs.
        shifted = [(0, 0), (2, 5), (3, 6), (10, 10)]
        surplus = [(0.5, 0), (1.25, 20), (2.5, 5), (3.5, 6), (10, 10)]
        cases = (
            ("adjacent ticks", common, common, None),
            ("ordered equal PTS with distinct DTS", repeated, repeated, None),
            ("swapped decode clocks at equal PTS", repeated,
             [repeated[0], repeated[2], repeated[1], repeated[3]], "Packet decode timestamps"),
            ("same packets in a different read order", [(0, 0), (120, 40), (40, 80), (80, 120)],
             [(0, 0), (40, 80), (80, 120), (120, 40)], None),
            ("missing source occurrence", repeated, [repeated[0], repeated[1], repeated[-1]], "Source packet timestamps"),
            ("unmatched output occurrence", [repeated[0], repeated[1], repeated[-1]], repeated, "Presentation timestamps"),
            ("changed comparable DTS", common, [*common[:2], (1001, 1100), common[3]], "Packet decode timestamps"),
            ("missing MKV DTS", repeated, [repeated[0], (1000, None), repeated[2], repeated[3]], None),
            ("known DTS on different packets", [(0, 0), (10, None)], [(0, None), (10, 10)],
             "Known decode timestamps could not be compared"),
            ("known DTS only outside the matched window", [(0, 0)], [(0, None), (40, 40)],
             "Known decode timestamps could not be compared"),
            ("last DTS unavailable", [(0, 0), (40, 40)], [(0, 0), (40, None)], None),
            ("no output DTS", [(0, 0), (40, 40)], [(0, None), (40, None)], None),
            ("no source DTS", [(0, None), (40, None)], [(0, 0), (40, 40)], None),
            ("optional leading output", border, extra, None),
            ("complete shifted group before a distant surplus", [(0, -4), (1, 0), (10, 10)],
             [(1, -4), (2, 0), (10, 10), (10, 10)], None),
            ("displaced output pairs", shifted, surplus, None),
            ("displaced source pairs", surplus, shifted, None),
            ("optional leading source", extra, border, None),
            ("optional trailing output", [(0, 0), (8, 8), (10, 10)], [(0, 0), (8, 8), (9, 9), (10, 10)], None),
            ("optional pair needed for inner coverage", [(0, 0), (2, 2), (3, 3), (10, 10)],
             [(0, 0), (1, 1), (2, 2), (10, 10)], None),
            ("changed unique exact edge DTS", [(0, 0), (3, 3), (7, 8), (8, 0)],
             [(0, 0), (3, 3), (8, 8)], "Packet decode timestamps"),
            ("unchanged unique exact edge DTS", [(0, 0), (3, 3), (7, 0), (8, 8)],
             [(0, 0), (3, 3), (8, 8)], None),
            ("mixed exact PTS and shifted edge DTS", [(0, 0), (2, 2), (3, 3), (5, 5)],
             [(0, 0), (1, 1), (2, 2), (4, 8), (5, 5)], "Packet decode timestamps"),
            ("mixed exact PTS and matching edge DTS", [(0, 0), (2, 2), (3, 3), (5, 5)],
             [(0, 0), (1, 1), (2, 2), (4, 4), (5, 5)], None),
            ("ambiguous edge with conflicting decode clocks", [(0, 0), (1, 1), (5, 5)],
             [(0, 0), (1, 5), (2, 2), (5, 5)], "cannot be attributed"),
            ("distant forced DTS independent of the edge", [(0, 0), (1, 1), (5, 5), (10, 5), (11, 9), (20, 20)],
             [(0, 0), (1, 1), (2, 2), (5, 5), (10, 5), (11, 9), (20, 20)], None),
            ("upper ambiguity boundary", [(0, 0), (1, 2), (5, 5)],
             [(0, 0), (1, 1), (2, 2), (5, 5)], "cannot be attributed"),
            ("lower ambiguity boundary", [(0, 0), (1, 1), (5, 5)],
             [(0, 0), (1, 2), (2, 2), (5, 5)], "cannot be attributed"),
            ("expired maximum decode timestamp", [(0, 2), (1, 1), (5, 5)],
             [(0, 1), (1, 1), (2, 0), (5, 5)], None),
            ("no shared packet", [(0, 0)], [(3, 3)], "Source packet timestamps"),
        )

        def evidence(clocks):
            rows = [{"pts": str(Decimal(pts) / 1000), "dts": None if dts is None else str(Decimal(dts) / 1000)}
                    for pts, dts in clocks]
            return {"0": {"tail_complete": True, "first_pts_time": "0", "end": "3",
                          "terminal_packet": {"pts": "3", "dts": "3"}, "head_timestamps": rows}}

        for title, original, final, refusal in cases:
            with self.subTest(case=title):
                if refusal is None:
                    MEDIA.compare_clocks([stream], evidence(final), [stream], evidence(original))
                else:
                    with self.assertRaisesRegex(MEDIA.MediaError, refusal):
                        MEDIA.compare_clocks([stream], evidence(final), [stream], evidence(original))


    def test_exact_pts_with_a_surplus_on_either_edge(self) -> None:
        # An exact match can use the second occurrence. Choosing the first
        # would strand the preceding, shifted packet on the other side.
        stream = {"index": 0, "codec_name": "h264", "time_base": "1/1000"}

        def evidence(rows):
            return {"0": {"first_pts_time": rows[0][0], "end": "9", "tail_complete": True,
                          "terminal_packet": {"pts": "9", "dts": "9"},
                          "head_timestamps": [{"pts": p, "dts": d} for p, d in rows]}}

        short = [("0.001", "0"), ("0.001", "0")]
        long = [("0", "-0.001"), ("0", "0"), ("0.001", "0")]
        missing = [("0", None), ("0", None), ("0.001", "0")]
        for left, right in ((short, long), (long, short), (short, missing), (missing, short)):
            for changed in (False, True):
                with self.subTest(first=left, changed=changed):
                    before, after = evidence(left), evidence(right)
                    if changed:
                        after["0"]["head_timestamps"][-1]["dts"] = "-0.003"
                        with self.assertRaisesRegex(MEDIA.MediaError, "Packet decode timestamps"):
                            MEDIA.compare_clocks([stream], after, [stream], before)
                    else:
                        MEDIA.compare_clocks([stream], after, [stream], before)

        # Both 0 ms packets are eligible for the shifted pair. Choosing the
        # first would hide the conflicting second decode timestamp.
        conflict = [("0", "-0.003"), ("0", "-0.001"), ("0.001", "0")]
        tied = [("0.001", "-0.003"), ("0.001", "0")]
        for left, right in ((conflict, tied), (tied, conflict)):
            with self.subTest(first=left), self.assertRaisesRegex(MEDIA.MediaError, "cannot be attributed"):
                MEDIA.compare_clocks([stream], evidence(right), [stream], evidence(left))

    def test_shorter_initial_packet_read_cannot_hide_a_lost_suffix(self) -> None:
        stream = {"index": 0, "codec_name": "aac", "codec_type": "audio", "time_base": "1/1000"}

        def evidence(points):
            return {"0": {"first_pts_time": points[0], "end": "20", "tail_complete": True,
                          "terminal_packet": {"pts": "19.98", "dts": "19.98"},
                          "head_timestamps": [{"pts": p, "dts": p} for p in points]}}

        for shorter, longer, valid in (
                (["0"], ["0", "2", "4"], False),
                (["0", "0.02", "0.04"], ["0", "0.02", "0.04", "0.06", "4.999"], False),
                (["1", "3"], ["1", "3", "5.997"], False),
                (["1", "3"], ["1", "3", "5.998"], True),
                (["0", "4.98"], ["0", "4.98", "4.999"], True),
                (["0", "4.9"], ["0", "4.9", "4.999", "4.95"], True),
                (["0.001", "3"], ["0", "3", "4.998"], True),
                (["0", "2.5"], ["0", "2.5", "2.501", "4.999"], True),
                (["0", "2.5"], ["0", "2.5", "2.502", "4.999"], False),
                (["0", "2.5"], ["0", "2.5", "2.501"], True)):
            for before, after in ((shorter, longer), (longer, shorter)):
                with self.subTest(before=before, after=after):
                    if valid:
                        MEDIA.compare_clocks([stream], evidence(after), [stream], evidence(before))
                    else:
                        with self.assertRaisesRegex(MEDIA.MediaError, "initial packet window ends early"):
                            MEDIA.compare_clocks([stream], evidence(after), [stream], evidence(before))

    def test_saved_packet_window_rejects_invalid_pts_and_present_dts(self) -> None:
        stream = {"index": 0, "codec_name": "aac", "time_base": "1/1000"}
        good = {"0": {"first_pts_time": "5", "end": "9", "tail_complete": True,
                      "terminal_packet": {"pts": "9"}, "head_timestamps": [{"pts": "5", "dts": None}]}}
        for field in ("pts", "dts"):
            for value in ("invalid", "NaN", "1e999999", True, "", False):
                for side in (0, 1):
                    with self.subTest(field=field, value=value, side=side):
                        samples = [copy.deepcopy(good), copy.deepcopy(good)]
                        samples[side]["0"]["head_timestamps"][0][field] = value
                        with self.assertRaisesRegex(MEDIA.MediaError, "initial packet clock"):
                            MEDIA.compare_clocks([stream], samples[0], [stream], samples[1])

    def test_terminal_clock_failures_precede_boundary_exceptions(self) -> None:
        source = {"index": 0, "codec_type": "video", "codec_name": "h264", "time_base": "1/1000"}
        output = dict(source, codec_name="hevc", time_base="1/500")
        before = {"first_pts_time": "0", "end": "10", "tail_complete": True,
                  "terminal_packet": {"pts": "9", "dts": "NaN"}, "head_timestamps": [{"pts": "0"}]}
        after = dict(before, first_pts_time=None, end=None, tail_complete=False,
                     terminal_packet={"pts": "9.002", "dts": "9.002"})
        # Repair one fault at a time. Fixing the invalid source DTS exposes the output DTS shift.
        for record, key, value, reason in (
                (output, "codec_name", "h264", "Codec changed during the copy-only assembly"),
                (after, "tail_complete", True, "Source or output has no complete end-of-stream packet evidence"),
                (output, "time_base", "1/1000", "Stream time base is too coarse for millisecond verification"),
                (after["terminal_packet"], "pts", "9", "The terminal packet presentation timestamps changed or are unavailable"),
                (before["terminal_packet"], "dts", "9", "Invalid terminal packet decode timestamp"),
                (after["terminal_packet"], "dts", "9", "The terminal packet decode timestamps changed"),
                (after, "first_pts_time", "0.002", "Output video beginning timestamp is unavailable"),
                (after, "first_pts_time", "0", "Output video timestamps changed at the beginning (2.000 ms difference from the source clock)"),
                (after, "end", "10.003", "Output video end timestamp is unavailable"),
                (after, "end", "10", "Output video timestamps changed at the end (3.000 ms difference from the source clock)")):
            with (self.subTest(reason=reason),
                  mock.patch.object(MEDIA, "rounded_video_end", wraps=MEDIA.rounded_video_end) as video,
                  mock.patch.object(MEDIA, "aac_partial_terminal_frame", wraps=MEDIA.aac_partial_terminal_frame) as aac):
                variants = [after]
                if key != "end":
                    start = after[key] if key == "first_pts_time" else "0.002"
                    variants.append(dict(after, first_pts_time=start, end="10.003"))
                for candidate in variants:
                    with self.assertRaises(MEDIA.MediaError) as failure:
                        MEDIA.compare_clocks([output], {"0": candidate}, [source], {"0": before})
                    self.assertEqual(str(failure.exception), reason)
                expected_calls = int(key == "end" and after["end"] is not None)
                self.assertEqual((video.call_count, aac.call_count), (expected_calls, expected_calls))
            record[key] = value
        MEDIA.compare_clocks([output], {"0": after}, [source], {"0": before})

    def test_terminal_packet_must_be_an_object_on_both_sides(self) -> None:
        stream = {"index": 0, "codec_name": "aac", "time_base": "1/1000"}
        good = {"0": {"first_pts_time": "5", "end": "9", "tail_complete": True,
                      "terminal_packet": {"pts": "9"}, "head_timestamps": [{"pts": "5"}]}}
        MEDIA.compare_clocks([stream], good, [stream], good)
        for side in (0, 1):
            for value in (None, {}, [], [{}], "packet", True, 1):
                with self.subTest(side=side, packet=value):
                    samples = [copy.deepcopy(good), copy.deepcopy(good)]
                    samples[side]["0"]["terminal_packet"] = value
                    with self.assertRaisesRegex(MEDIA.MediaError, "terminal packet presentation timestamps"):
                        MEDIA.compare_clocks([stream], samples[0], [stream], samples[1])

    def test_terminal_dts_may_be_absent_but_must_be_valid_when_present(self) -> None:
        stream = {"index": 0, "codec_name": "aac", "time_base": "1/1000"}
        good = {"0": {"first_pts_time": "5", "end": "9", "tail_complete": True,
                      "terminal_packet": {"pts": "9", "dts": "9"}, "head_timestamps": [{"pts": "5"}]}}
        for side in (0, 1):
            samples = [copy.deepcopy(good), copy.deepcopy(good)]
            terminal = samples[side]["0"]["terminal_packet"]
            del terminal["dts"]
            MEDIA.compare_clocks([stream], samples[0], [stream], samples[1])
            terminal["dts"] = None
            MEDIA.compare_clocks([stream], samples[0], [stream], samples[1])
            for value in ("NaN", True, "1e999999", "", False):
                with self.subTest(side=side, value=value):
                    terminal["dts"] = value
                    with self.assertRaisesRegex(MEDIA.MediaError, "terminal packet decode timestamp"):
                        MEDIA.compare_clocks([stream], samples[0], [stream], samples[1])

    def test_fractional_video_end_needs_the_same_packet_and_exact_tick_rounding(self) -> None:
        source = {"index": 0, "codec_type": "video", "codec_name": "h264", "time_base": "1/24000"}
        output = dict(source, time_base="1/1000")
        before = {"first_pts_time": "0", "head_timestamps": [{"pts": "0", "dts": "0"}],
                  "tail_complete": True, "end": "2.711041", "declared_end": "2.711042",
                  "terminal_packet": {"pts": "2.669333", "dts": "2.544208", "duration": "0.041708",
                                      "size": "591", "data_hash": "SHA256:" + "b" * 64}}
        after = copy.deepcopy(before)
        after.update(end="2.710000", declared_end="2.711000")
        after["terminal_packet"].update(pts="2.669000", dts="2.544000", duration="0.041000")
        with self.subTest(case="rounded PTS and truncated duration"):
            MEDIA.compare_clocks([output], {"0": after}, [source], {"0": before})
        with (mock.patch.dict(before["terminal_packet"], tied_pts=False),
              mock.patch.dict(after["terminal_packet"], tied_pts=False)):
            MEDIA.compare_clocks([output], {"0": after}, [source], {"0": before})
        for side in (0, 1):
            for field, value in (("tied_pts", True), ("tied_pts", None), ("tied_pts", 0), ("size", 7),
                                 ("data_hash", "SHA256:" + "c" * 64), ("duration", None), ("dts", None)):
                with self.subTest(side=side, field=field, value=value):
                    old, new = copy.deepcopy(before), copy.deepcopy(after)
                    (old, new)[side]["terminal_packet"][field] = value
                    with self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
                        MEDIA.compare_clocks([output], {"0": new}, [source], {"0": old})
        # Missing packet durations are recorded as zero, not a measured truncation.
        old = dict(before, end="2.670233", declared_end="2.670",
                   terminal_packet=dict(before["terminal_packet"], duration="0.0009"))
        new = dict(after, end="2.669", declared_end="2.6695",
                   terminal_packet=dict(after["terminal_packet"], duration="0"))
        with self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
            MEDIA.compare_clocks([output], {"0": new}, [source], {"0": old})
        for field, value in (("end", "2.709041"), ("declared_end", "2.714"), ("declared_end", None)):
            with self.subTest(field=field, value=value), self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
                MEDIA.compare_clocks([output], {"0": dict(after, **{field: value})}, [source], {"0": before})
        for pts, duration in (("2.6688", "0.041"), ("2.669", "0.0407"), ("2.669", "0.04099"),
                              ("2.66898", "0.041")):
            new = copy.deepcopy(after)
            new["terminal_packet"].update(pts=pts, duration=duration)
            new["end"] = str(Decimal(pts) + Decimal(duration))
            with self.subTest(pts=pts, duration=duration), self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
                MEDIA.compare_clocks([output], {"0": new}, [source], {"0": before})
        for kind in ("audio", "video"):
            stream = dict(output, codec_type=kind, time_base="1/2000" if kind == "video" else "1/1000")
            with self.subTest(kind=kind), self.assertRaises(MEDIA.MediaError):
                MEDIA.compare_clocks([stream], {"0": after}, [dict(source, codec_type=kind)], {"0": before})

    def test_incomplete_tail_observation_cannot_prove_eof(self) -> None:
        self.probe["packet_evidence"]["0"]["tail_complete"] = False
        with self.assertRaisesRegex(MEDIA.MediaError, "end-of-stream"):
            MEDIA.validate_media(self.probe, self.expected, {})

    def test_clock_error_identifies_stream_boundary_without_private_data(self) -> None:
        stream = {"index": 0, "codec_type": "audio", "codec_name": "aac", "time_base": "1/1000"}
        before = {"0": {"first_pts_time": "5", "end": "96", "tail_complete": True,
                        "terminal_packet": {"pts": "95.98", "dts": "95.98"}}}
        for kind, end, label, difference in (
                ("audio", "84.7", "audio", "11300.000"),
                (None, "1096", "media", "1000000.000"),
                ([], "1096.0000001", "media", "more than 1000000")):
            after = {"0": dict(before["0"], end=end)}
            with self.subTest(end=end), self.assertRaises(MEDIA.MediaError) as failure:
                MEDIA.compare_clocks([dict(stream, codec_type=kind)], after, [stream], before)
            self.assertEqual(str(failure.exception),
                             f"Output {label} timestamps changed at the end ({difference} ms difference from the source clock)")

    def test_terminal_presentation_clock_requires_measured_pts(self) -> None:
        original = dict(index=0, codec_type="audio", codec_name="aac", sample_rate="48000", time_base="1/48000")
        current = dict(original, time_base="1/1000")
        tick = MEDIA.clock_tolerance(current, original)
        digest = "SHA256:" + "a" * 64
        tail = [dict(pts_time=pts, dts_time=pts, duration_time="0.020", size="40", data_hash=digest)
                for pts in ("4.96", "4.98", "5")]
        head = [dict(pts_time="0", dts_time="0", size="40")]

        def observe(stream, packets, duration):
            with fixture_probe(Path("fixture"),
                    (stream["index"], r"(?:0+(?:\.0+)?)?%9223372036854", {"packets": packets}),
                    (stream["index"], r"%\+0*5(?:\.0+)?", {"packets": head})):
                return MEDIA.stream_evidence(Path("fixture"), dict(stream, duration=duration), {}, Decimal(duration))

        old = copy.deepcopy(tail)
        old[-1]["duration_time"] = "0.005"
        for position, packet in (("initial", head[0]), ("terminal", old[-1])):
            for value in (True, None, "malformed", "1_2", "N/A"):
                with self.subTest(clock=position, dts=value), mock.patch.dict(packet, dts_time=value):
                    if value == "N/A":
                        evidence = observe(original, old, "5.005")
                        clock = evidence["head_timestamps"][0] if position == "initial" else evidence["terminal_packet"]
                        self.assertIsNone(clock["dts"])
                    else:
                        with self.assertRaisesRegex(MEDIA.MediaError, r"^Invalid packet decode timestamp\Z"):
                            observe(original, old, "5.005")
        reference = observe(original, old, "5.005")
        remux = observe(current, tail, "5.020")
        self.assertEqual(reference["terminal_packet"]["pts"], "5")
        self.assertTrue(MEDIA.aac_partial_terminal_frame(original, current, reference, remux, tick))
        MEDIA.compare_clocks([current], {"0": remux}, [original], {"0": reference})

        for side, sample in (("source", reference), ("output", remux)):
            for count in (2, "3", 3.0):
                with self.subTest(side=side, count=count), mock.patch.dict(sample, duration_packet_count=count):
                    with self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
                        MEDIA.compare_clocks([current], {"0": remux}, [original], {"0": reference})

        # A preceding packet can end later than the packet with the last PTS.
        for previous, pts, duration, boundary, outside in (
                ("4.978", "4.999", "0.0005", "4.999", "4.998999"),
                ("5.0005", "5.001", "0.0195", "5.021", "5.021001")):
            with self.subTest(declared_end=boundary):
                packets = [dict(tail[0], pts_time=t, dts_time=t, duration_time="0.021") for t in ("4.96", previous)]
                packets.append(dict(tail[-1], pts_time=pts, dts_time=pts, duration_time=duration))
                source = observe(original, packets, boundary)
                MEDIA.compare_clocks([current], {"0": remux}, [original], {"0": source})
                source["declared_end"] = outside
                with self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
                    MEDIA.compare_clocks([current], {"0": remux}, [original], {"0": source})

        # A partial frame must be uniquely identifiable. An earlier tie
        # disappears when a later maximum arrives, even in decode order.
        earlier = observe(original, [old[0], old[0], old[2], old[1]], "5.005")
        self.assertNotIn("tied_pts", earlier["terminal_packet"])
        self.assertTrue(MEDIA.aac_partial_terminal_frame(original, current, earlier, remux, tick))
        for side, stream, packets, duration in (("source", original, old, "5.005"),
                                                ("output", current, tail, "5.020")):
            for other_hash in (digest, "SHA256:" + "b" * 64):
                extra = dict(packets[-1], data_hash=other_hash, pts_time="5.000")
                for first in (False, True):
                    with self.subTest(side=side, identical=other_hash == digest, first=first):
                        sample = [extra, *packets] if first else [*packets, extra]
                        tied = observe(stream, sample, duration)
                        peak = tied["terminal_packet"]
                        self.assertEqual((peak["pts"], peak["data_hash"]),
                                         ("5.000", other_hash) if first else ("5", digest))
                        before = tied if side == "source" else reference
                        after = tied if side == "output" else remux
                        self.assertFalse(MEDIA.aac_partial_terminal_frame(original, current, before, after, tick))
                        with self.assertRaisesRegex(MEDIA.MediaError, "audio timestamps changed at the end"):
                            MEDIA.compare_clocks([current], {"0": after}, [original], {"0": before})
                        MEDIA.compare_clocks([stream], {"0": tied}, [stream], {"0": tied})
        for position in (0, -1):
            for missing in (None, "N/A"):
                with self.subTest(position=position, missing=missing):
                    packets = copy.deepcopy(old)
                    if missing is None:
                        del packets[position]["pts_time"]
                    else:
                        packets[position]["pts_time"] = missing
                    ambiguous = observe(original, packets, "5.005")
                    self.assertIsNone(ambiguous["terminal_packet"])
                    self.assertEqual((ambiguous["count"], ambiguous["end"]), (3, "5.005"))
                    observed = ambiguous["unranked_packet"]
                    self.assertIsNone(observed["pts"])
                    self.assertEqual((observed["dts"], observed["size"], observed["data_hash"]),
                                     (packets[position]["dts_time"], "40", digest))
                    self.assertFalse(MEDIA.aac_partial_terminal_frame(original, current, ambiguous, remux, tick))
                    for after in (reference, remux):
                        with self.assertRaisesRegex(MEDIA.MediaError, "presentation timestamps"):
                            MEDIA.compare_clocks([current], {"0": after}, [original], {"0": ambiguous})
        # A missing PTS prevents ranking. Later packets still contribute to
        # the end time, and an invalid DTS must still stop the observation.
        mixed = [tail[0], dict(tail[1], pts_time="N/A"), tail[2],
                 dict(tail[2], pts_time="N/A", dts_time="5.02")]
        observed = observe(original, mixed, "5.04")
        self.assertIsNone(observed["terminal_packet"])
        self.assertEqual(observed["unranked_packet"]["dts"], "5.02")
        self.assertEqual((observed["count"], observed["end"]), (4, "5.040"))
        with self.assertRaisesRegex(MEDIA.MediaError, r"^Invalid packet decode timestamp\Z"):
            observe(original, [*mixed[:2], dict(tail[2], dts_time="invalid"), mixed[3]], "5.04")

        video = dict(index=0, codec_type="video", codec_name="h264", time_base="1/1000")
        reordering = copy.deepcopy(tail)
        del reordering[0]["pts_time"]
        good_video = observe(video, tail, "5.020")
        uncertain_video = observe(video, reordering, "5.020")
        self.assertEqual(uncertain_video["unranked_packet"]["dts"], "4.96")
        with self.assertRaisesRegex(MEDIA.MediaError, "presentation timestamps"):
            MEDIA.compare_clocks([video], {"0": good_video}, [video], {"0": uncertain_video})

    def test_aac_short_last_frame_can_include_matching_codec_padding(self) -> None:
        source = {"index": 0, "codec_type": "audio", "codec_name": "aac", "sample_rate": "48000",
                  "initial_padding": 1024, "time_base": "1/48000"}
        output = dict(source, time_base="1/1000")
        before = {"first_pts_time": "-0.021333", "tail_complete": True,
                  "head_timestamps": [{"pts": "-0.021333", "dts": "-0.021333"}],
                  "end": "2.005375", "declared_end": "2.005375", "duration_packet_count": 95,
                  "nominal_packet_duration": "0.021333", "terminal_packet": {
                      "pts": "2.005333", "dts": "2.005333", "duration": "0.000042",
                      "size": 4, "data_hash": "SHA256:" + "f" * 64}}
        after = copy.deepcopy(before)
        after.update(first_pts_time="-0.021", end="2.026", declared_end="2.047",
                     nominal_packet_duration="0.021", head_timestamps=[{"pts": "-0.021", "dts": "-0.021"}])
        after["terminal_packet"].update(pts="2.005", dts="2.005", duration="0.021")
        for start in (None, "-0.513", "0.979"):
            with self.subTest(start=start):
                left, right = copy.deepcopy(before), copy.deepcopy(after)
                if start is not None:
                    for side in (left, right):
                        side.update(first_pts_time=start, head_timestamps=[{"pts": start, "dts": start}])
                MEDIA.compare_clocks([output], {"0": right}, [source], {"0": left})

        # At 48 kHz, 24 samples are half a Matroska tick. A 25th precludes the extra delay.
        def frame(duration, end):
            packet = dict(before["terminal_packet"], duration=duration)
            return {"0": dict(before, terminal_packet=packet, end=end, declared_end=end)}

        MEDIA.compare_clocks([output], {"0": after}, [source], frame("0.000500", "2.005833"))
        with self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
            MEDIA.compare_clocks([output], {"0": after}, [source], frame("0.000521", "2.005854"))

        for padding in (None, 0, 1023, 43200, True, 1024.0, "N/A"):
            with self.subTest(padding=padding), self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
                MEDIA.compare_clocks([dict(output, initial_padding=padding)], {"0": after}, [source], {"0": before})
        for padding, end in ((1024, "2.050"), (43200, "2.926"), (0, "2.047")):
            with self.subTest(padding=padding, end=end), self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
                MEDIA.compare_clocks([dict(output, initial_padding=padding)], {"0": dict(after, declared_end=end)},
                                     [dict(source, initial_padding=padding)], {"0": before})

    def test_aac_partial_terminal_frame_requires_identity_and_bounded_duration(self) -> None:
        original = {"index": 0, "codec_type": "audio", "codec_name": "aac", "sample_rate": "44100", "time_base": "1/44100"}
        current = dict(original, time_base="1/1000")
        digest = "SHA256:" + "a" * 64
        before = {"0": {"first_pts_time": "0", "end": "1", "tail_complete": True,
                        "declared_end": "1", "nominal_packet_duration": "0.023220", "duration_packet_count": 40,
                        "head_timestamps": [{"pts": "0", "dts": "0"}],
                        "terminal_packet": {"pts": "0.998458", "dts": "0.998458", "duration": "0.001542",
                                            "size": "50", "data_hash": digest}}}
        after = copy.deepcopy(before)
        after["0"].update(end="1.021", nominal_packet_duration="0.023")
        after["0"]["terminal_packet"].update(pts="0.998", dts="0.998", duration="0.023")
        for declared_end in ("1", "1.021"):
            after["0"]["declared_end"] = declared_end
            self.assertTrue(MEDIA.aac_partial_terminal_frame(original, current, before["0"], after["0"],
                                                            MEDIA.clock_tolerance(current, original)))
            MEDIA.compare_clocks([current], after, [original], before)
        unknown = dict(before["0"], end="0.998458", declared_end="0.999",
                       terminal_packet=dict(before["0"]["terminal_packet"], duration="0"))
        with self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
            MEDIA.compare_clocks([current], after, [original], {"0": unknown})
        old = dict(before["0"], end="0.002", declared_end="0.002",
                   terminal_packet=dict(before["0"]["terminal_packet"], pts="0.000458", dts="0.000458"))
        new = dict(after["0"], end="0.023", declared_end="0.023",
                   terminal_packet=dict(after["0"]["terminal_packet"], pts="0", dts="0"))
        MEDIA.compare_clocks([current], {"0": new}, [original], {"0": old})
        for field, value in (("pts", "1.000458"), ("pts", "0.997"), ("dts", "1.000458"), ("dts", None), ("size", "49"),
                             ("data_hash", "SHA256:" + "b" * 64), ("duration", "1")):
            candidate = copy.deepcopy(after)
            candidate["0"]["terminal_packet"][field] = value
            with self.subTest(field=field, value=value):
                self.assertFalse(MEDIA.aac_partial_terminal_frame(original, current, before["0"], candidate["0"],
                                                                  MEDIA.clock_tolerance(current, original)))
                with self.assertRaises(MEDIA.MediaError):
                    MEDIA.compare_clocks([current], candidate, [original], before)
        candidate = copy.deepcopy(after)
        candidate["0"]["declared_end"] = "1.010"
        with self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
            MEDIA.compare_clocks([current], candidate, [original], before)
        with self.assertRaises(MEDIA.MediaError):
            MEDIA.compare_clocks([dict(current, sample_rate="48000")], after, [original], before)
        for value in (True, 1.5, "0", "-1", "N/A", "0.5", "2147483648"):
            with self.subTest(sample_rate=value), self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
                MEDIA.compare_clocks([dict(current, sample_rate=value)], after,
                                     [dict(original, sample_rate=value)], before)
            for source, result in ((value, value), ("50", value)):
                left, right = copy.deepcopy(before), copy.deepcopy(after)
                left["0"]["terminal_packet"]["size"] = source
                right["0"]["terminal_packet"]["size"] = result
                with self.subTest(source=source, result=result), self.assertRaisesRegex(MEDIA.MediaError, "at the end"):
                    MEDIA.compare_clocks([current], right, [original], left)

    def test_packet_sections_are_optional_arrays_in_both_windows(self) -> None:
        packet = {"pts_time": "1", "dts_time": "1", "size": "40"}
        valid = json.dumps({"packets": [packet]}).encode()
        stream = {"index": 7, "duration": "1"}

        def observe():
            return MEDIA.stream_evidence(Path("fixture"), stream, {}, Decimal("1"))

        for value in (None, 1, False, "", {}, {"size": "40"}):
            malformed = json.dumps({"packets": value}).encode()
            for window, replies in (("tail", [malformed, valid]), ("head", [valid, malformed])):
                with (self.subTest(value=value, window=window),
                      mock.patch.object(MEDIA, "run_media_tool", side_effect=replies) as tool):
                    with self.assertRaisesRegex(MEDIA.MediaError, "^Media probe returned an invalid packet array$"):
                        observe()
                    self.assertEqual(tool.call_count, 1 if window == "tail" else 2)
        with mock.patch.object(MEDIA, "run_media_tool", return_value=b"[]"):
            with self.assertRaisesRegex(MEDIA.MediaError, r"^Media probe returned an invalid object\Z"):
                observe()
        for empty in (b"{}", b"\xef\xbb\xbf{}", b'{"packets":[]}'):
            with self.subTest(empty=empty), mock.patch.object(MEDIA, "run_media_tool", side_effect=[empty, valid]):
                evidence = observe()
                self.assertEqual(evidence["count"], 0)
                self.assertIsNone(evidence["terminal_packet"])

    def test_packet_clock_evidence_requires_whole_bytes(self) -> None:
        valid = {"pts_time": "1", "dts_time": "1", "size": "40"}
        empty = dict(valid, pts_time="0", size="0")
        stream = {"index": 7, "duration": "1"}

        def samples(tail, head):
            replies = [(stream["index"], r"(?:0+(?:\.0+)?)?%9223372036854", {"packets": tail})]
            if head is not None:
                replies.append((stream["index"], r"%\+0*5(?:\.0+)?", {"packets": head}))
            return fixture_probe(Path("fixture"), *replies)

        dts_only = {"dts_time": "0.00", "size": "40"}
        head = [empty, valid, dts_only, dict(valid, pts_time="0.0", dts_time="0"), dict(valid, pts_time="0")]
        with samples([empty, valid], head):
            evidence = MEDIA.stream_evidence(Path("fixture"), stream, {}, Decimal("1"))
        self.assertEqual(evidence["count"], 1)
        self.assertEqual((evidence["first_pts_time"], evidence["first_dts_time"]), ("0.0", "0.00"))
        self.assertEqual(evidence["head_timestamps"], [{"pts": "1", "dts": "1"}, {"pts": "0.0", "dts": "0"},
                                                       {"pts": "0", "dts": "1"}])
        self.assertEqual(evidence["terminal_packet"]["size"], "40")
        self.assertEqual((evidence["nominal_packet_duration"], evidence["duration_packet_count"]), (None, 0))

        for dts, refusal in (("0", "no initial packet timestamp"), ("invalid", "Invalid packet decode timestamp")):
            with (self.subTest(dts=dts), samples([valid], [dict(dts_only, dts_time=dts)]),
                  self.assertRaisesRegex(MEDIA.MediaError, refusal)):
                MEDIA.stream_evidence(Path("fixture"), stream, {}, Decimal("1"))

        zero = dict(valid, pts_time="0", dts_time="-0.04", duration_time="0.04")
        with samples([zero], [empty, valid]):
            packet = MEDIA.stream_evidence(Path("fixture"), stream, {}, Decimal("1"))
        self.assertEqual((packet["end"], packet["count"], packet["duration_packet_count"]), ("0.04", 1, 1))
        self.assertEqual(packet["first_pts_time"], "1")
        self.assertEqual(packet["head_timestamps"], [{"pts": "1", "dts": "1"}])

        # Only timed payloads with positive durations contribute to the upper median.
        tail = [dict(valid, duration_time="0.020"), dict(empty, duration_time="5"),
                dict(valid, duration_time="0.01"), dict(valid, duration_time="0"),
                dict(valid, duration_time="0.005"), valid,
                dict(valid, duration_time="0.02"), {"size": "40", "duration_time": "5"}]
        with samples(tail, [valid]):
            packet = MEDIA.stream_evidence(Path("fixture"), stream, {}, Decimal("1"))
        self.assertEqual((packet["nominal_packet_duration"], packet["duration_packet_count"]), ("0.020", 4))
        self.assertEqual(packet["count"], 6)
        self.assertIsNone(packet["terminal_packet"])

        # Reject a malformed nonterminal decode time before reading the initial window.
        malformed = dict(valid, pts_time="0", dts_time="invalid")
        with samples([malformed, valid], None):
            with self.assertRaisesRegex(MEDIA.MediaError, r"^Invalid packet decode timestamp\Z"):
                MEDIA.stream_evidence(Path("fixture"), stream, {}, Decimal("1"))
        for size in ("0000000040", 2147483647, "2147483647"):
            self.assertEqual(MEDIA.packet_bytes({"size": size}), int(size))
        for invalid in (True, "0.5", None, "2147483648", -1, 1.0, "", "４０", "4_0", "00000000040", "40\n", "+40"):
            malformed = dict(valid, size=invalid)
            for tail, head in (([valid, malformed], None), ([valid], [valid, malformed])):
                with (self.subTest(value=invalid, bad_tail=head is None), samples(tail, head),
                      self.assertRaisesRegex(MEDIA.MediaError, "byte count")):
                    MEDIA.stream_evidence(Path("fixture"), stream, {}, Decimal("1"))

    def test_aac_partial_terminal_duration_can_remain_unchanged(self) -> None:
        original = {"index": 0, "codec_type": "audio", "codec_name": "aac", "sample_rate": "44100", "time_base": "1/44100"}
        current = dict(original, time_base="1/1000")
        before = {"0": {"first_pts_time": "0", "end": "1", "tail_complete": True,
                        "declared_end": "1", "nominal_packet_duration": "0.023220", "duration_packet_count": 40,
                        "head_timestamps": [{"pts": "0", "dts": "0"}],
                        "terminal_packet": {"pts": "0.998458", "dts": "0.998458", "duration": "0.001542",
                                            "size": "50", "data_hash": "SHA256:" + "a" * 64}}}
        after = copy.deepcopy(before)
        after["0"].update(nominal_packet_duration="0.023")
        after["0"]["terminal_packet"].update(pts="0.998", dts="0.998", duration="0.002")
        self.assertFalse(MEDIA.aac_partial_terminal_frame(original, current, before["0"], after["0"],
                                                         MEDIA.clock_tolerance(current, original)))
        # Exact preservation already satisfies the clock contract; recognizing
        # a nominal-duration replacement must not be a prerequisite for it.
        with mock.patch.object(MEDIA, "aac_partial_terminal_frame", side_effect=AssertionError("Unexpected AAC exception")):
            MEDIA.compare_clocks([current], after, [original], before)
        for field, value in (("pts", "1.000458"), ("dts", "1.000458")):
            candidate = copy.deepcopy(after)
            candidate["0"]["terminal_packet"][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(MEDIA.MediaError, "terminal packet"):
                MEDIA.compare_clocks([current], candidate, [original], before)

    def test_aac_duration_tag_can_describe_the_preserved_packet_span(self) -> None:
        before = {"end": "1", "declared_end": "1"}
        after = {"end": "1", "declared_end": "1.023"}
        timestamps = [MEDIA.Decimal("-0.023"), MEDIA.Decimal("0.998")]
        allowance = MEDIA.Decimal("0.001")
        for declared_end in ("1", "1.023"):
            self.assertTrue(aac_declared_end_matches_packets(before, dict(after, declared_end=declared_end), timestamps, allowance))
        for declared_end in ("1.010", "1.025", "2"):
            self.assertFalse(aac_declared_end_matches_packets(before, dict(after, declared_end=declared_end), timestamps, allowance))
        self.assertFalse(aac_declared_end_matches_packets(before, after, [], allowance))
        self.assertFalse(aac_declared_end_matches_packets(before, after, [MEDIA.Decimal("0"), timestamps[1]], allowance))
        # Without measured codec padding a changed packet end cannot
        # borrow the preserved-frame span rule.
        normalized = dict(after, end="1.021", declared_end="1.044")
        self.assertFalse(aac_declared_end_matches_packets(before, normalized, timestamps, allowance))
        for declared_end in ("1", "1.021"):
            self.assertTrue(aac_declared_end_matches_packets(before, dict(normalized, declared_end=declared_end), timestamps, allowance))

    def test_directory_refusal_releases_the_media_input_descriptor(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real_open = os.open
            claimed = []

            def owned_open(path, flags, *args):
                self.assertEqual(Path(path), root)
                descriptor = real_open(path, flags, *args)
                claimed.append((descriptor, os.fstat(descriptor)))
                return descriptor

            try:
                with mock.patch.object(MEDIA.os, "open", side_effect=owned_open):
                    with self.assertRaises(IsADirectoryError) as caught:
                        MEDIA.read_private_json(root)
                self.assertEqual(caught.exception.errno, errno.EISDIR)
                self.assertEqual(len(claimed), 1)
                with self.assertRaises(OSError) as released:
                    os.fstat(claimed[0][0])
                self.assertEqual(released.exception.errno, errno.EBADF)
            finally:
                for descriptor, acquired in claimed:
                    close_test_media_residue(descriptor, acquired)

    def test_media_fixture_preserves_a_reused_descriptor(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            other = root / "other"
            other.write_bytes(b"fixture")
            with other.open("rb") as replacement:
                descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
                original = os.fstat(descriptor)
                cleanup_identity = original
                try:
                    updated = os.fstat(replacement.fileno())
                    os.dup2(replacement.fileno(), descriptor)
                    cleanup_identity = updated
                    self.assertFalse(close_test_media_residue(descriptor, original))
                    self.assertTrue(os.path.samestat(os.fstat(descriptor), os.fstat(replacement.fileno())))
                finally:
                    close_test_media_residue(descriptor, cleanup_identity)

    def test_media_stream_preserves_io_and_close_failures(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            for operation, faults in (("read", {"io", "stream", "descriptor"}),
                                      ("write", {"io", "stream", "descriptor"}),
                                      ("write", {"stream", "descriptor"}),
                                      ("read", {"descriptor"}),
                                      ("write", {"io", "stream"})):
                with self.subTest(operation=operation, faults=sorted(faults)):
                    path = Path(directory) / f"{operation}-{'-'.join(sorted(faults))}"
                    if operation == "read":
                        path.write_bytes(b"{}")
                        path.chmod(0o600)
                    real_fdopen, real_close = os.fdopen, os.close
                    claimed, observed = [], []
                    errors = {"io": OSError(errno.ENOSPC, "fixture"),
                              "stream": OSError(errno.EIO, "fixture"),
                              "descriptor": OSError(errno.EBUSY, "fixture")}

                    if faults == {"io", "stream"}:
                        errors["stream"] = OSError("untrusted fixture", "must stay private")

                    def stream(fd, mode, **kwargs):
                        claimed.append((fd, os.fstat(fd)))
                        self.assertEqual(mode, "rb" if operation == "read" else "wb")
                        handle = real_fdopen(fd, mode, **kwargs)
                        owner = mock.MagicMock(wraps=handle)
                        owner.__enter__.return_value = owner

                        def close_stream():
                            observed.append("stream")
                            handle.close()
                            if "stream" in faults:
                                raise errors["stream"]

                        def do_io(*args):
                            observed.append("io")
                            if "io" in faults:
                                raise errors["io"]
                            return getattr(handle, operation)(*args)

                        owner.close.side_effect = close_stream
                        owner.__exit__.side_effect = lambda *_exc: close_stream()
                        getattr(owner, operation).side_effect = do_io
                        return owner

                    def close_descriptor(fd):
                        self.assertEqual([entry[0] for entry in claimed], [fd])
                        observed.append("descriptor")
                        real_close(fd)
                        if "descriptor" in faults:
                            raise errors["descriptor"]

                    try:
                        with mock.patch.object(MEDIA.os, "fdopen", side_effect=stream), \
                                mock.patch.object(MEDIA.os, "close", side_effect=close_descriptor):
                            with self.assertRaises(OSError) as caught:
                                if operation == "read":
                                    MEDIA.read_private_json(path)
                                else:
                                    MEDIA.write_private_json(path, {})
                        phases = [phase for phase in ("io", "stream", "descriptor") if phase in faults]
                        self.assertIs(caught.exception, errors[phases[0]])
                        self.assertEqual(observed, ["io", "stream", "descriptor"])
                        notes = {"stream": "unknown" if faults == {"io", "stream"} else errno.EIO,
                                 "descriptor": errno.EBUSY}
                        self.assertEqual(getattr(caught.exception, "__notes__", []), [
                            f"Media {phase} close also failed (errno {notes[phase]})." for phase in phases[1:]
                        ])
                        with self.assertRaises(OSError) as released:
                            os.fstat(claimed[0][0])
                        self.assertEqual(released.exception.errno, errno.EBADF)
                    finally:
                        for descriptor, acquired in claimed:
                            close_test_media_residue(descriptor, acquired)

    def test_private_json_checks_growth_after_close(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.json"
            path.write_bytes(b"{}")
            path.chmod(0o600)
            real_fstat, real_close = os.fstat, os.close
            failure = OSError(errno.EIO, "fixture")

            def grow_after_stat(fd):
                metadata = real_fstat(fd)
                with path.open("ab") as extra:
                    extra.write(b" ")
                return metadata

            def fail_close(fd):
                real_close(fd)
                raise failure

            with mock.patch.object(MEDIA, "MAX_JSON_BYTES", 2), \
                    mock.patch.object(MEDIA.os, "fstat", side_effect=grow_after_stat):
                with self.assertRaisesRegex(MEDIA.MediaError, r"^Validation input exceeds the size limit\Z"):
                    MEDIA.read_private_json(path)
                path.write_bytes(b"{}")
                with mock.patch.object(MEDIA.os, "close", side_effect=fail_close), self.assertRaises(OSError) as caught:
                    MEDIA.read_private_json(path)
                self.assertIs(caught.exception, failure)

    def test_private_json_refuses_symlinks_and_public_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data.json"
            data.write_text("{}")
            data.chmod(0o644)
            with self.assertRaises(MEDIA.MediaError):
                MEDIA.read_private_json(data)
            data.chmod(0o600)
            self.assertEqual(MEDIA.read_private_json(data), {})
            for payload in (b"[]", b"null"):
                data.write_bytes(payload)
                with self.subTest(payload=payload), self.assertRaisesRegex(
                    MEDIA.MediaError, r"^Validation input must be a JSON object\Z"
                ):
                    MEDIA.read_private_json(data)
            arguments = ["-show_streams", "fixture.mkv"]
            for key, duplicated in (
                ("array", b'[{"a":1,"a":2}]'),
                ("language", b'{"streams":[{"tags":{"language":"deu","language":"jpn"}}]}'),
                ("truncated", b'{"streams":[{"a":1,"a":2}'),
                ("tags", b'{"streams":[{"tags":{"language":"deu"},"tags":{"language":"jpn"}}]}'),
            ):
                data.write_bytes(duplicated)
                with self.subTest(origin="record", key=key), self.assertRaisesRegex(MEDIA.MediaError, "duplicate JSON"):
                    MEDIA.read_private_json(data)
                with mock.patch.object(MEDIA, "run_media_tool", return_value=duplicated) as tool:
                    with self.subTest(origin="probe", key=key), self.assertRaisesRegex(MEDIA.MediaError, "duplicate JSON"):
                        MEDIA.run_probe(arguments)
                    tool.assert_called_once_with("ffprobe", [*arguments, "-of", "json"], timeout=15)
            alias = root / "alias.json"
            alias.symlink_to(data)
            with self.assertRaises(OSError) as caught:
                MEDIA.read_private_json(alias)
            self.assertEqual(caught.exception.errno, errno.ELOOP)
            fifo = root / "fifo"
            os.mkfifo(fifo, 0o600)
            with self.assertRaises(MEDIA.MediaError):
                MEDIA.read_private_json(fifo)

    def test_component_validator_must_load_before_probing(self) -> None:
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(MEDIA, "validate_provenance") as gate, \
                mock.patch.object(MEDIA, "__file__", str(Path(directory) / "private-art-media.py")):
            source = Path(directory) / "private-aria2-plan.py"
            failure = r"^Component path validator is unavailable\Z"
            for content, cause in (("def bad(:\n", SyntaxError), ("raise ImportError('injected')\n", ImportError)):
                with self.subTest(cause=cause):
                    source.write_text(content, encoding="utf-8")
                    with self.assertRaisesRegex(MEDIA.MediaError, failure) as result:
                        MEDIA.component_paths({}, self.expected)
                    self.assertIsInstance(result.exception.__cause__, cause)
            source.unlink()
            target = Path(directory) / "other.py"
            target.write_text("raise AssertionError('unexpected import')\n", encoding="utf-8")
            source.symlink_to(target)
            with self.assertRaisesRegex(MEDIA.MediaError, failure) as result:
                MEDIA.component_paths({}, self.expected)
            self.assertIsNone(result.exception.__cause__)
            self.assertEqual(gate.call_count, 3)

    def test_component_stream_index_is_checked_before_packet_selection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "video.mp4"
            source.write_bytes(b"fixture")
            expected = dict(self.expected, plan_digest="plan", selection_digest="selection")
            expected["video"]["source_identity"] = "bound"
            for index in ("v", False, 0.0, 1, -1, 0):
                stream = {"index": index, "codec_type": "video", "duration": "1"}
                with self.subTest(index=index), mock.patch.object(MEDIA, "component_paths", return_value=[source]), \
                        mock.patch.object(MEDIA, "run_probe", return_value={"streams": [stream]}) as probe, \
                        mock.patch.object(MEDIA, "stream_evidence") as packets:
                    if type(index) is int and index == 0:
                        # The component must be measured before it is renumbered.
                        result = MEDIA.probe_components({}, expected)
                        packets.assert_called_once_with(source, stream, expected["video"], Decimal(1))
                        self.assertEqual(result["streams"], [stream])
                    else:
                        with self.assertRaisesRegex(MEDIA.MediaError, r"^Source component contains unexpected streams\Z"):
                            MEDIA.probe_components({}, expected)
                        packets.assert_not_called()
                    probe.assert_called_once()

    def retained_component_files(self, directory: str) -> list[Path]:
        """Bind both retained streams to disposable files in the same directory."""
        root = Path(directory)
        parent = root.stat()
        paths = [root / "video.mp4", root / "audio-日本語.mp4"]
        self.remove_fixture_subtitle(self.probe)
        self.component_fixture(self.probe)
        for path, entry in zip(paths, self.probe["files"], strict=True):
            path.write_bytes(b"owned component")
            entry.update(path=str(path), identity=MEDIA.file_identity(path.stat()),
                         parent_identity=[parent.st_dev, parent.st_ino])
        return paths

    def test_component_measurement_precedes_renumbering(self) -> None:
        """Observe physical stream indices while the two probes are running."""
        with tempfile.TemporaryDirectory() as directory:
            paths = self.retained_component_files(directory)
            probes = [{"streams": [dict(s, index=0)]} for s in self.probe["streams"]]
            measured = []

            def measure(path, stream, selected, duration):
                self.assertEqual(duration, Decimal(20))
                measured.append((path, stream["index"]))
                return {"track": selected["format_id"]}

            with (mock.patch.object(MEDIA, "component_paths", return_value=paths),
                  mock.patch.object(MEDIA, "run_probe", side_effect=probes),
                  mock.patch.object(MEDIA, "stream_evidence", side_effect=measure)):
                result = MEDIA.probe_components({}, self.expected)
            self.assertEqual(measured, [(paths[0], 0), (paths[1], 0)])
            self.assertEqual([s["index"] for s in result["streams"]], [0, 1])
            self.assertEqual(result["files"], self.probe["files"])
            self.assertEqual(result["packet_evidence"]["1"],
                             {"track": self.expected["audio"][0]["format_id"]})

    def test_component_change_during_measurement_stops_before_audio(self) -> None:
        """Refuse the changed video before opening the next stream."""
        with tempfile.TemporaryDirectory() as directory:
            paths = self.retained_component_files(directory)
            video = self.probe["streams"][0]

            def change(path, stream, *_):
                self.assertEqual((path, stream["index"]), (paths[0], 0))
                path.write_bytes(b"changed video fixture")
                return {}

            reason = r"^Source component changed during the timing probe\Z"
            with (mock.patch.object(MEDIA, "component_paths", return_value=paths),
                  mock.patch.object(MEDIA, "run_probe", return_value={"streams": [video]}) as probe,
                  mock.patch.object(MEDIA, "stream_evidence", side_effect=change) as measure,
                  self.assertRaisesRegex(MEDIA.MediaError, reason)):
                MEDIA.probe_components({}, self.expected)
            probe.assert_called_once()
            measure.assert_called_once()

    def test_component_cleanup_preserves_replaced_or_symbolic_sources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = self.retained_component_files(directory)
            paths[1].unlink()
            paths[1].symlink_to(paths[0])
            with mock.patch.object(MEDIA, "component_paths", return_value=paths):
                with self.assertRaisesRegex(MEDIA.MediaError, "identity changed"):
                    MEDIA.cleanup_components(self.probe, self.expected, {})
            self.assertEqual(paths[0].read_bytes(), b"owned component")
            self.assertTrue(paths[1].is_symlink())

    def test_component_cleanup_rechecks_each_file_before_removal(self) -> None:
        """A change after the first removal must preserve the remaining file."""
        with tempfile.TemporaryDirectory() as directory:
            paths = self.retained_component_files(directory)
            video, audio = paths
            remove = os.unlink

            def remove_then_change(name, *, dir_fd):
                remove(name, dir_fd=dir_fd)
                if name == video.name:
                    audio.write_bytes(b"changed component")

            reason = r"^Source component changed during cleanup; retained for inspection\Z"
            with (mock.patch.object(MEDIA, "component_paths", return_value=paths),
                  mock.patch.object(os, "unlink", side_effect=remove_then_change) as unlink,
                  self.assertRaisesRegex(MEDIA.MediaError, reason)):
                MEDIA.cleanup_components(self.probe, self.expected, {})
            unlink.assert_called_once_with(video.name, dir_fd=mock.ANY)
            self.assertFalse(os.path.lexists(video))
            self.assertEqual(audio.read_bytes(), b"changed component")

    def test_component_cleanup_removes_only_the_bound_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected = root / "video.mp4"
            external = root / "unrelated.txt"
            selected.write_bytes(b"x")
            external.write_text("preserve")
            parent = root.stat()
            records = {"files": [{"identity": MEDIA.file_identity(selected.stat()),
                                    "parent_identity": [parent.st_dev, parent.st_ino]}]}
            with mock.patch.object(MEDIA, "validate_component_records", return_value=([selected], [])):
                for key, index, changed in (("identity", 2, True), ("identity", 2, 1.0),
                                            ("parent_identity", 0, float(parent.st_dev))):
                    with self.subTest(key=key, index=index, changed=changed):
                        malformed = copy.deepcopy(records)
                        self.assertEqual(malformed["files"][0][key][index], changed)
                        malformed["files"][0][key][index] = changed
                        with self.assertRaisesRegex(MEDIA.MediaError, "^Source component identity changed;"):
                            MEDIA.cleanup_components(malformed, self.expected, {})
                        self.assertEqual(selected.read_bytes(), b"x")
                MEDIA.cleanup_components(records, self.expected, {})
            self.assertFalse(selected.exists())
            self.assertEqual(external.read_text(), "preserve")

    def test_component_directory_close_preserves_prior_refusal(self) -> None:
        real_close = os.close
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = root.stat()
            for fault, number, expected in (
                    ("identity", errno.EIO, errno.EIO), ("unlink", errno.EIO, errno.EIO),
                    ("unlink", "private-errno", "unknown"), ("unlink", 4096, "unknown"),
                    ("none", errno.EIO, None)):
                with self.subTest(fault=fault, number=number):
                    path = root / fault
                    path.write_bytes(b"component")
                    records = {"files": [{"identity": MEDIA.file_identity(path.stat()),
                                          "parent_identity": [parent.st_dev, parent.st_ino]}]}
                    if fault == "identity":
                        path.write_bytes(b"changed component")
                    primary = PermissionError(errno.EACCES, "private-unlink-sentinel")
                    secondary = OSError(number, "private-close-sentinel")
                    def late_close(fd):
                        real_close(fd)
                        raise secondary
                    with (mock.patch.object(MEDIA, "validate_component_records", return_value=([path], [])),
                          mock.patch.object(os, "close", side_effect=late_close) as closed,
                          mock.patch.object(os, "unlink", side_effect=primary if fault == "unlink" else os.unlink),
                          self.assertRaises((MEDIA.MediaError, OSError)) as caught):
                        MEDIA.cleanup_components(records, self.expected, {})
                    closed.assert_called_once()
                    if fault == "none":
                        self.assertIs(caught.exception, secondary)
                        self.assertFalse(getattr(caught.exception, "__notes__", ()))
                        self.assertFalse(path.exists())
                    else:
                        if fault == "identity":
                            self.assertIsInstance(caught.exception, MEDIA.MediaError)
                            self.assertIn("identity changed", str(caught.exception))
                        else:
                            self.assertIs(caught.exception, primary)
                        self.assertTrue(path.exists())
                        self.assertEqual(caught.exception.__notes__, [
                            f"Component directory cleanup also failed (errno {expected})."
                        ])

    def subtitle_engine(self) -> str:
        source = (PROJECT / "download-video.sh").read_text(encoding="utf-8")
        self.assertTrue(source.endswith('\nmain "$@"\n'))
        return source.removesuffix('\nmain "$@"\n') + r'''
PRIVATE_ARIA2_METADATA=$1/metadata
PRIVATE_ARIA2_PLAN=plan
OUTPUT_DIR=$1/output
FINAL_OUTPUT_DIR=$1/output
FINAL_OUTPUT_IDENTITY=identity
RESOURCE_STATE_FILE=ownership
MODE=video
ARTE_EXPECTATION=$1/expected
ARTE_TRACKS_HELPER=tracks
PRIVATE_ARIA2_HELPER=resource
MACHINE_PROGRESS=true
qualification_calls=$1/helper-calls
tracks_path=$2
python3() {
    printf '%s\0' "$#" "$@" >> "${qualification_calls}"
    [[ $1 == -I && $2 == -B ]] || return 99
    case "$3 $4" in
        'tracks check-replay' | 'resource check-native-final') return 0 ;;
        'tracks subtitle-languages')
            if [[ -n ${reply_status} ]]; then
                cat -- "${reply_file}" || return 99
                return "${reply_status}"
            fi
            command python3 "$1" "$2" "$tracks_path" "${@:4}"
            ;;
        *) return 99 ;;
    esac
}
ARTE_SUBTITLE_REFERENCE=stale
reply_status=${3-}
reply_file=$1/reply
'''

    def test_no_subtitles_skips_workspace_acquisition_and_reference_builder(self) -> None:
        source = self.subtitle_engine()
        program = r'''
mkdir() { printf '%s\n' "${subtitle_languages}"; exit 98; }
run_supervised_ytdlp() { exit 97; }
run_supervised_command() { exit 96; }
prepare_arte_subtitles
[[ -z ${ARTE_SUBTITLE_REFERENCE} && ! -e ${PRIVATE_ARIA2_METADATA} ]]
'''
        with tempfile.TemporaryDirectory() as directory:
            calls = Path(directory) / "helper-calls"
            calls.touch(mode=0o600)
            expectation = Path(directory) / "expected"
            expectation.touch(mode=0o600)
            expectation.write_text(json.dumps({"version": 1, "policy": TRACKS.POLICY,
                                                "subtitles": []}), encoding="utf-8")
            result = subprocess.run(["bash", "-s", "--", directory, PROJECT / "private-art-tracks.py"],
                                    input=source + program, env=dict(os.environ, PYTHONIOENCODING="cp037"),
                                    text=True, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, "")
            expected_calls = [
                ["-I", "-B", "tracks", "check-replay", "--plan", "plan",
                 "--replay", f"{directory}/metadata/transfer-plan.json", "--expectation", str(expectation)],
                ["-I", "-B", "resource", "check-native-final", "--plan", "plan", "--output-dir", f"{directory}/output",
                 "--final-output-dir", f"{directory}/output", "--final-output-identity", "identity",
                 "--mode", "video", "--ownership", "ownership"],
                ["-I", "-B", "tracks", "subtitle-languages", "--expected", str(expectation)],
            ]
            expected = b"".join(os.fsencode(argument) + b"\0" for call in expected_calls
                                for argument in [str(len(call)), *call])
            self.assertEqual(calls.read_bytes(), expected)

            maximum = b",".join(b"x" * 94 + f"{index:02}".encode("ascii") for index in range(32))
            for record, status, code in (
                (b"", 0, 65), (b"\n\n", 0, 65), (b"fr", 0, 65), (b"f\0r\n", 0, 65),
                (b"fr\n\0", 0, 65),
                (b"fr\nen\n", 0, 65), (b"fr,\n", 0, 65), (b"fr,,es\n", 0, 65),
                (b"FR\n", 0, 65), (b"x" * 97 + b"\n", 0, 65), (b"x," * 32 + b"x\n", 0, 65),
                (b"", 73, 73), (b"fr\n", 73, 73), (b"fr,es-2\n", 0, 98), (maximum + b"\n", 0, 98),
            ):
                with self.subTest(length=len(record), prefix=record[:10], status=status):
                    calls.write_bytes(b"")
                    (Path(directory) / "reply").write_bytes(record)
                    reply = subprocess.run(
                        ["bash", "-O", "nocasematch", "-s", "--", directory, "-", str(status)],
                        input=(source + program).encode("utf-8"), capture_output=True, timeout=5)
                    self.assertEqual(calls.read_bytes(), expected)
                    self.assertEqual(reply.returncode, code)
                    self.assertEqual(reply.stdout, b"YTDLP_PREPARE|subtitles\n" + record if code == 98 else b"")
                    self.assertEqual(reply.stderr, b"Error: invalid subtitle language selection.\n" if code == 65 else b"")
                    self.assertFalse((Path(directory) / "metadata").exists())

    def test_subtitle_acquisition_failure_stops_before_build(self) -> None:
        program = r'''
YT_DLP_OPTIONS=() YTDLP_BIN=acquire PROCESS_SUPERVISOR=unused ARTE_SUBTITLES_HELPER=subtitles
run_supervised_ytdlp() { printf '%s\0' "$@"; DOWNLOAD_STATUS=23; }
run_supervised_command() { printf 'build\0'; DOWNLOAD_STATUS=0; }
prepare_arte_subtitles
exit 99
'''
        with tempfile.TemporaryDirectory() as directory:
            metadata = Path(directory) / "metadata"
            metadata.mkdir(mode=0o700)
            (Path(directory) / "reply").write_bytes(b"fr\n")
            result = subprocess.run(["bash", "-s", "--", directory, "-", "0"],
                                    input=(self.subtitle_engine() + program).encode("utf-8"),
                                    capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 23, result)
            self.assertIn(b"Error: subtitle source acquisition failed; no video or audio was downloaded.\n", result.stderr)
            arguments = result.stdout.removeprefix(b"YTDLP_PREPARE|subtitles\n").split(b"\0")
            self.assertEqual([arg for arg in arguments if arg in (b"acquire", b"build")], [b"acquire"])
            self.assertEqual([arguments[i + 1] for i, arg in enumerate(arguments) if arg == b"--ffmpeg-location"],
                             [os.fsencode(metadata)])
            self.assertNotIn(b"--no-warnings", arguments)

    def test_track_cli_modes_are_independent_and_reject_conflicting_intent(self) -> None:
        source = (PROJECT / "download-video.sh").read_text().rsplit('\nmain "$@"', 1)[0]
        program = r'''
parse_arguments "$@"
URL_HOST=arte.tv
validate_mode_selection
printf '%s|%s|%s\n' "${ARTE_PRESET}" "${ARTE_NO_SUBTITLES}" "${ARTE_ENABLED}"
if [[ ${MODE} == audio ]]; then [[ ${ARTE_AUDIO_ONLY} == true ]]; fi
if [[ ${ARTE_ENABLED} == true ]]; then
    PRIVATE_ARIA2_METADATA='test metadata' PROCESS_SUPERVISOR=supervisor ARTE_TRACKS_HELPER=tracks
    print_human_line() { :; }
    run_supervised_command() { [[ ${14} == catalogue ]] || exit 99; DOWNLOAD_STATUS=0; }
    python3() { printf '%s\0' "$@"; exit 0; }
    prepare_arte_selection
fi
'''
        cases = [
            (["--tracks-auto"], 0, "auto|false|true"),
            (["--no-subtitles"], 0, "auto|true|true"),
            (["--all-tracks", "--no-subtitles"], 0, "all|true|true"),
            (["--no-subtitles", "--all-tracks"], 0, "all|true|true"),
            (["--arte-all"], 0, "all|false|true"),
            (["--arte-original-fr"], 0, "original-fr|false|true"),
            (["--no-subtitles", "--arte-original-fr"], 64, ""),
            (["--tracks-auto", "--all-tracks"], 64, ""),
            (["--no-subtitles", "--track-selection", "selection.json"], 64, ""),
            (["--mode", "audio", "--no-subtitles"], 64, ""),
            (["--mode", "audio"], 0, "|false|false"),
            ([], 0, "auto|true|true"),
        ]
        selections = {
            "auto|false|true": ["--audio-mode", "auto", "--subtitle-mode", "auto"],
            "auto|true|true": ["--audio-mode", "auto", "--subtitle-mode", "none"],
            "all|true|true": ["--audio-mode", "all", "--subtitle-mode", "none"],
            "all|false|true": ["--audio-mode", "all", "--subtitle-mode", "all"],
            "original-fr|false|true": ["--preset", "original-fr"],
        }
        for arguments, status, output in cases:
            with self.subTest(arguments=arguments):
                result = subprocess.run(["bash", "-s", "--", *arguments, "https://www.arte.tv/video"],
                                        input=source + program, text=True, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, status, result.stderr)
                expected = output + "\n" if output else ""
                if output in selections:
                    expected += "\0".join(["-I", "-B", "tracks", "select", "--catalogue",
                                          "test metadata/arte-catalogue.json", *selections[output],
                                          "--output", "test metadata/arte-selection.json", ""])
                self.assertEqual(result.stdout, expected)


def command(arguments: list[str], *, timeout: int = 30, **kwargs) -> subprocess.CompletedProcess:
    completed = subprocess.run(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=timeout, **kwargs)
    if completed.returncode:
        raise AssertionError(f"Local media tool failed ({completed.returncode}): "
                             + completed.stderr.decode(errors="replace")[-4000:])
    return completed


class RequestHandler(SimpleHTTPRequestHandler):
    requests: list[str] = []
    request_hosts: list[str] = []

    def log_message(self, _format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self.requests.append(self.path)
        self.request_hosts.append(self.headers.get("Host", ""))
        super().do_GET()


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)


def create_hls_fixture(web: Path, base: str, *, duration: int = 4, gop: int = 10) -> dict:
    video = web / "video"
    video.mkdir()
    command(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi",
             "-i", f"testsrc=size=160x90:rate=10:duration={duration}", "-an", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-g", str(gop), "-bf", "3", "-sc_threshold", "0",
             "-output_ts_offset", "5", "-muxdelay", "0", "-f", "hls",
             "-hls_time", "1", "-hls_playlist_type", "vod", str(video / "index.m3u8")])
    formats = []
    renditions = []
    for number, (lang, name, role) in enumerate((
            ("ja", "japonais (VO)", "main"), ("fr", "français", "main"),
            ("de", "allemand", "main"), ("de", "Deutsch confort audio", "comfort"),
            ("fr", "Französisch (Audiodeskription)", "description"))):
        stem = role if role != "main" else lang
        audio = web / stem
        audio.mkdir()
        command(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi",
                 "-i", f"sine=frequency={440 + 110 * number}:sample_rate=48000:duration={duration}",
                 "-vn", "-c:a", "aac", "-b:a", "64k", "-output_ts_offset",
                 f"{5 + 0.02 * (number + 1) + 1024 / 48000:.9f}", "-muxdelay", "0",
                 "-f", "hls", "-hls_time", "1",
                 "-hls_playlist_type", "vod", str(audio / "index.m3u8")])
        characteristics = {"comfort": "enhances-speech-intelligibility", "description": "describes-video"}
        attributes = f',CHARACTERISTICS="public.accessibility.{characteristics[role]}"' if role != "main" else ""
        renditions.append(f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="{name}",LANGUAGE="{lang}",'
                          f'AUTOSELECT=YES,DEFAULT={"YES" if lang == "ja" else "NO"},URI="{stem}/index.m3u8"{attributes}')
        formats.append({
            "format_id": "VF-STF-audio_0-japonais__VO_" if lang == "ja" else f"VF-STF-audio_{number}-{name.replace(' ', '_')}",
            "url": base + f"/{stem}/index.m3u8", "manifest_url": base + "/master.m3u8",
            "protocol": "m3u8_native", "ext": "mp4", "vcodec": "none", "acodec": "mp4a.40.2",
            "language": lang, "format_note": "Français [VF]", "abr": 64,
            "audio_channels": 1, "duration": duration,
        })
    subtitles: dict[str, list[dict]] = {}
    for stem, lang, name, forced, raw_key, text in (
            ("fr", "fr", "Français", False, "fr", "FRENCH COMPLETE DIALOGUE"),
            ("fr-forced", "fr", "Français forcés", True, "fr-forced", "FRENCH FORCED SIGN"),
            ("de", "de", "Deutsch", False, "de", "GERMAN COMPLETE DIALOGUE"),
            ("de-forced", "de", "Deutsch erzwungen", True, "de-forced", "GERMAN FORCED SIGN"),
            ("program_st_VA-MAL_fixture", "de", "Deutsch Hoerbehinderte", False, "de-forced", "EXCLUDED SDH SOUNDS"),
            ("ja-alias", "ja", "VO (Forced)", True, "ja-forced", "FRENCH COMPLETE DIALOGUE")):
        (web / f"{stem}.vtt").write_text(
            "WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:450000\n\n"
            "STYLE\n::cue(.unused) { color: #ffffff; }\n\n"
            "first-cue\n00:01.080 --> 00:02.000\n<i>" + text + " &amp; café</i>\nSecond line\n\n"
            "last-cue\n00:03.000 --> 00:03.800\n" + text + " END\n",
            encoding="utf-8")
        (web / f"{stem}.m3u8").write_text(
            "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n"
            "# Editorial note about #EXT-X-KEY\n"
            f"#EXTINF:4.0,\n{stem}.vtt\n#EXT-X-ENDLIST\n", encoding="utf-8")
        characteristics = "public.accessibility.describes-music-and-sound" if "MAL" in stem else "public.accessibility.transcribes-spoken-dialog"
        if stem in ("fr", "ja-alias"):
            # The raw alias contradicts its LANGUAGE attribute. Discovery must
            # withhold it without acquiring its payload, including for None.
            characteristics += ",tv.arte.subtitle.version.vo-fra"
        # Match the observed ambiguity: the same resource path on a second
        # origin is only a candidate until both complete VTT contents agree.
        resource = base.replace("127.0.0.1", "localhost") + "/fr.m3u8" if stem == "ja-alias" else base + f"/{stem}.m3u8"
        renditions.append(f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="{name}",LANGUAGE="{lang}",'
                          f'FORCED={"YES" if forced else "NO"},AUTOSELECT=YES,CHARACTERISTICS="{characteristics}",URI="{resource}"')
        subtitles.setdefault(raw_key, []).append({"url": resource, "ext": "vtt",
                                                 "protocol": "m3u8_native", "name": name})
    (web / "master.m3u8").write_text("#EXTM3U\n" + "\n".join(renditions)
                                    + '\n#EXT-X-STREAM-INF:BANDWIDTH=250000,RESOLUTION=160x90,CODECS="avc1.42c00b,mp4a.40.2",AUDIO="audio",SUBTITLES="subs"\nvideo/index.m3u8\n', encoding="utf-8")
    formats.append({"format_id": "VF-STF-vidéo", "url": base + "/video/index.m3u8",
                    "manifest_url": base + "/master.m3u8", "protocol": "m3u8_native", "ext": "mp4",
                    "vcodec": "avc1.42c00b", "acodec": "none", "height": 90, "width": 160,
                    "tbr": 250, "duration": duration})
    return {"id": "133131-synthetic", "title": "ARTE synthétique 日本語", "extractor": "ArteTV",
            "extractor_key": "ArteTV", "webpage_url": "https://www.arte.tv/fr/videos/133131-synthetic/",
            "duration": duration, "formats": formats, "subtitles": subtitles,
            "description": "PRIVATE EXTRACTION METADATA MUST NOT REACH MKV"}


class EngineCancelled(SystemExit):
    """A managed signal recorded by capture_engine, after its cleanup."""


_media_result: ContextVar[MediaResult | None] = ContextVar("media_result", default=None)


class MediaResult(unittest.TextTestResult):
    cancellation: EngineCancelled | None = None
    requested: int | None = None

    def startTestRun(self):
        self.token = _media_result.set(self)

    def stopTestRun(self):
        _media_result.reset(self.token)
        # An expected error can consume the primary exception during rescue.
        # Never let the shortened suite print OK in that case.
        if self.requested and self.wasSuccessful():
            raise EngineCancelled(128 + self.requested)

    def addError(self, test, err):
        if isinstance(err[1], EngineCancelled):
            # Stop scheduling, but let unittest run case and class cleanups.
            if self.wasSuccessful():
                self.cancellation = err[1]
            self.stop()
        super().addError(test, err)


class MediaRunner(unittest.TextTestRunner):
    resultclass = MediaResult

    def run(self, test):
        result = super().run(test)
        if result.cancellation is not None:
            raise result.cancellation
        return result


def capture_engine(arguments: list[str], environment: dict[str, str], root: Path,
                   on_tick=None) -> subprocess.CompletedProcess:
    """Let the engine retire its separately supervised workers before cleanup."""
    preservation = root / "preserve-active-engine"
    process = None
    requested = None
    previous = {}
    primary: BaseException | None = None
    completed = None
    collected = False

    def record_cleanup_failure(phase: str, error: BaseException) -> None:
        nonlocal primary
        if primary is None:
            if not requested:
                primary = error
                return
            primary = EngineCancelled(128 + requested)
        detail = f" (errno {error.errno})" if isinstance(error, OSError) else ""
        primary.add_note(f"ARTE engine cleanup failed during {phase}{detail}")

    def interrupted(number: int, _frame: object) -> None:
        nonlocal requested
        requested = requested or number

    try:
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            previous[number] = signal.signal(number, interrupted)
        # One fixture can belong to only one engine until its shutdown is confirmed.
        marker_fd = os.open(preservation, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        launch_attempted = False
        try:
            os.close(marker_fd)
            launch_attempted = True
            process = subprocess.Popen(arguments, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as launch_error:
            # An exec refusal names the requested program. An unattributed
            # failure may follow child creation, so leave its evidence intact.
            if not launch_attempted or launch_error.filename == arguments[0]:
                try:
                    preservation.unlink()
                except OSError as cleanup_error:
                    launch_error.add_note(f"Removing the media fixture preservation marker failed (errno {cleanup_error.errno})")
            raise
        deadline = time.monotonic() + 90
        while True:
            if requested:
                raise EngineCancelled(128 + requested)
            if on_tick is not None:
                on_tick()
            try:
                stdout, stderr = process.communicate(timeout=0.2)
            except subprocess.TimeoutExpired:
                if requested:
                    raise EngineCancelled(128 + requested) from None
                if time.monotonic() >= deadline:
                    raise AssertionError("ARTE engine qualification exceeded its deadline")
                continue
            collected = True
            completed = subprocess.CompletedProcess(arguments, process.returncode, stdout, stderr)
            break
    except BaseException as error:
        if requested and not isinstance(error, EngineCancelled):
            primary = EngineCancelled(128 + requested)
            detail = f" (errno {error.errno})" if isinstance(error, OSError) else ""
            primary.add_note(f"ARTE engine capture failed after cancellation{detail}")
        else:
            primary = error
        if process is not None and not collected:
            try:
                for _ in range(2):
                    if process.poll() is None:
                        try:
                            process.send_signal(requested or signal.SIGTERM)
                        except OSError as delivery_error:
                            record_cleanup_failure("signal delivery", delivery_error)
                    try:
                        process.communicate(timeout=20)
                    except subprocess.TimeoutExpired:
                        continue
                    collected = process.returncode is not None
                    break
            except BaseException as rescue_error:
                record_cleanup_failure("child collection", rescue_error)
    finally:
        if collected:
            try:
                preservation.unlink()
            except OSError as marker_error:
                record_cleanup_failure("marker release", marker_error)
        # Our handlers only record intent; keep them active until each previous
        # disposition is restored, including across the final communicate().
        for number, handler in previous.items():
            try:
                signal.signal(number, handler)
            except BaseException as restore_error:
                record_cleanup_failure(f"{number.name} restoration", restore_error)
    if requested:
        # Cancel this run even if a callback failed first or its error is expected.
        result = _media_result.get()
        if result is not None:
            result.requested = result.requested or requested
            result.stop()
    if primary is not None:
        raise primary
    if requested:
        raise EngineCancelled(128 + requested)
    assert completed is not None
    return completed


class EngineCaptureTests(unittest.TestCase):
    def test_rejected_executable_releases_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            missing = str(root / "missing-engine")
            with self.assertRaises(FileNotFoundError) as refused:
                capture_engine([missing], {}, root)
            self.assertEqual((refused.exception.errno, refused.exception.filename), (errno.ENOENT, missing))
            self.assertFalse((root / "preserve-active-engine").exists())

    def test_failed_marker_close_releases_preservation_before_launch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker = root / "preserve-active-engine"
            close = os.close
            failure = OSError(errno.EIO, "injected marker close failure")

            def fail_close(fd: int) -> None:
                self.assertTrue(os.path.samestat(os.fstat(fd), marker.stat()))
                close(fd)
                raise failure

            with mock.patch.object(os, "close", side_effect=fail_close) as closing, mock.patch.object(subprocess, "Popen") as spawn:
                with self.assertRaises(OSError) as refused:
                    capture_engine(["engine"], {}, root)
            self.assertIs(refused.exception, failure)
            closing.assert_called_once()
            spawn.assert_not_called()
            self.assertFalse(marker.exists())

    def test_unconfirmed_child_keeps_exclusive_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(subprocess, "Popen") as spawn:
            root = Path(temporary)
            marker = root / "preserve-active-engine"
            child = spawn.return_value
            child.poll.return_value = None
            child.communicate.side_effect = subprocess.TimeoutExpired("unresponsive engine", 20)
            primary = AssertionError("injected qualification failure")
            fail = mock.Mock(side_effect=primary)
            with self.assertRaises(AssertionError) as first:
                capture_engine(["first-engine"], {}, root, fail)
            self.assertIs(first.exception, primary)
            fail.assert_called_once_with()
            self.assertEqual(child.send_signal.call_args_list, [mock.call(signal.SIGTERM)] * 2)
            self.assertEqual(child.communicate.call_args_list, [mock.call(timeout=20)] * 2)
            held = marker.stat()
            spawn.side_effect = AssertionError("second engine launched before confirmed shutdown")
            with self.assertRaises(FileExistsError) as blocked:
                capture_engine(["second-engine"], {}, root)
            self.assertEqual((blocked.exception.errno, blocked.exception.filename), (errno.EEXIST, str(marker)))
            spawn.assert_called_once()
            kept = marker.stat()
            self.assertEqual((kept.st_dev, kept.st_ino, kept.st_mtime_ns),
                             (held.st_dev, held.st_ino, held.st_mtime_ns))

    def test_signal_during_terminal_collection_cancels_after_reaping(self) -> None:
        communicate = subprocess.Popen.communicate
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=number), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                natural = []

                def finish(process, timeout):
                    streams = communicate(process, timeout=timeout)
                    natural.append(process.returncode)
                    signal.raise_signal(number)
                    return streams

                events = []

                class Scenario(unittest.TestCase):
                    def capture(self):
                        self.addClassCleanup(events.append, "class")
                        self.addCleanup(events.append, "case")
                        capture_engine([sys.executable, "-I", "-c", "raise SystemExit(7)"], {}, root)

                    def later(self):
                        events.append("next")

                cases = unittest.TestSuite([Scenario("capture"), Scenario("later")])
                with mock.patch.object(subprocess.Popen, "communicate", finish), self.assertRaises(SystemExit) as stopped:
                    MediaRunner(stream=io.StringIO()).run(cases)
                self.assertEqual(natural, [7])
                self.assertEqual(events, ["case", "class"])
                self.assertEqual(stopped.exception.code, 128 + number)
                self.assertFalse((root / "preserve-active-engine").exists())

    def test_signal_and_callback_failure_stop_in_first_fault_order(self) -> None:
        for signal_first, expected_fault in ((True, False), (False, False), (False, True)):
            with self.subTest(signal_first=signal_first, expected=expected_fault), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                events = []
                fault = OSError(errno.ENOSPC, "injected callback failure")

                def tick():
                    events.append("callback")
                    if signal_first:
                        signal.raise_signal(signal.SIGTERM)
                    raise fault

                def collect(timeout):
                    events.append(("collect", timeout))
                    if not signal_first:
                        signal.raise_signal(signal.SIGTERM)
                    child.returncode = 7
                    return b"", b""

                def capture():
                    try:
                        capture_engine(["engine"], {}, root, tick)
                    except BaseException as first:
                        events.append(first)
                        if expected_fault and first is fault:
                            return
                        raise

                cases = unittest.TestSuite([unittest.FunctionTestCase(capture),
                                            unittest.FunctionTestCase(lambda: events.append("next"))])
                with mock.patch.object(subprocess, "Popen") as spawn:
                    child = spawn.return_value
                    child.returncode = None
                    child.poll.return_value = None
                    child.communicate.side_effect = collect
                    runner = MediaRunner(stream=io.StringIO())
                    if signal_first or expected_fault:
                        with self.assertRaises(SystemExit) as stopped:
                            runner.run(cases)
                        self.assertEqual(stopped.exception.code, 143)
                        first = fault if expected_fault else stopped.exception
                        if signal_first:
                            self.assertEqual(getattr(first, "__notes__", ()),
                                             ["ARTE engine capture failed after cancellation (errno 28)"])
                    else:
                        result = runner.run(cases)
                        self.assertEqual(len(result.errors), 1)
                        first = fault
                    child.send_signal.assert_called_once_with(signal.SIGTERM)
                self.assertEqual(events, ["callback", ("collect", 20), first])
                self.assertFalse((root / "preserve-active-engine").exists())

    def test_unrelated_exit_remains_the_first_error(self) -> None:
        events = []

        def unrelated():
            raise SystemExit(143)

        def cancel():
            events.append("cancel")
            raise EngineCancelled(143)

        cases = unittest.TestSuite(unittest.FunctionTestCase(action)
                                   for action in (unrelated, cancel, lambda: events.append("next")))
        result = MediaRunner(stream=io.StringIO()).run(cases)
        self.assertEqual(events, ["cancel"])
        self.assertEqual((result.testsRun, len(result.errors)), (2, 2))
        self.assertFalse(result.wasSuccessful())

    def test_failed_rescue_keeps_primary_and_restores_handlers(self) -> None:
        managed = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
        previous = {number: signal.getsignal(number) for number in managed}
        primary = OSError(errno.ENOSPC, "injected callback failure")
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(subprocess, "Popen") as spawn:
            root = Path(temporary)
            child = spawn.return_value
            child.poll.return_value = None
            child.send_signal.side_effect = PermissionError(errno.EACCES, "private rescue failure")
            child.communicate.side_effect = subprocess.TimeoutExpired("unresponsive engine", 20)
            callback = mock.Mock(side_effect=primary)
            try:
                with self.assertRaises(OSError) as stopped:
                    capture_engine(["engine"], {}, root, callback)
                restored = {number: signal.getsignal(number) for number in managed}
            finally:
                for number, handler in previous.items():
                    signal.signal(number, handler)
            self.assertIs(stopped.exception, primary)
            callback.assert_called_once_with()
            self.assertEqual(child.send_signal.call_args_list, [mock.call(signal.SIGTERM)] * 2)
            self.assertEqual(child.communicate.call_args_list, [mock.call(timeout=20)] * 2)
            self.assertEqual(getattr(primary, "__notes__", ()),
                             ["ARTE engine cleanup failed during signal delivery (errno 13)"] * 2)
            self.assertEqual(restored, previous)
            self.assertTrue((root / "preserve-active-engine").is_file())


if REAL_TOOLS:
    class RealHlsEngineTests(unittest.TestCase):
        @classmethod
        def setUpClass(cls) -> None:
            for name in ("ffmpeg", "ffprobe", "yt-dlp", "aria2c"):
                if shutil.which(name) is None:
                    raise RuntimeError(f"Required ARTE real-media qualification tool is unavailable: {name}")
            cls.root = Path(tempfile.mkdtemp(prefix="media-qualification-"))
            cls.addClassCleanup(cls.cleanup_fixture)
            cls.web = cls.root / "web"
            cls.web.mkdir(mode=0o700)
            cls.server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(RequestHandler, directory=str(cls.web)))
            cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
            cls.thread.start()
            cls.base = f"http://127.0.0.1:{cls.server.server_port}"
            cls.seed = cls.root / "seed.json"
            write_json(cls.seed, create_hls_fixture(cls.web, cls.base))
            shim = cls.root / "yt-dlp-adapter"
            shim.write_text(
                "#!/usr/bin/python3\nimport os, sys\nargs = sys.argv[1:]\n"
                "if '--batch-file' in args:\n"
                "    index = args.index('--batch-file'); del args[index:index + 2]\n"
                "    args += ['--load-info-json', os.environ['ARTE_FIXTURE_SEED']]\n"
                "if '--load-info-json' in args and args.count('--abort-on-unavailable-fragments') != 1:\n"
                "    sys.exit('Expected one shared fragment failure policy')\n"
                "os.execv(os.environ['ARTE_FIXTURE_REAL_YTDLP'], [os.environ['ARTE_FIXTURE_REAL_YTDLP'], *args])\n", encoding="utf-8")
            shim.chmod(0o700)
            home = cls.root / "home"
            home.mkdir(mode=0o700)
            cls.environment = dict(os.environ, HOME=str(home), XDG_CACHE_HOME=str(home / "cache"),
                                   XDG_CONFIG_HOME=str(home / "config"), XDG_STATE_HOME=str(home / "state"),
                                   YTDLP_ARIA2_SKIP_RUNTIME_UPDATE="1", YTDLP_ARIA2_YTDLP_BIN=str(shim),
                                   ARTE_FIXTURE_SEED=str(cls.seed), ARTE_FIXTURE_REAL_YTDLP=shutil.which("yt-dlp"))

        @classmethod
        def cleanup_fixture(cls) -> None:
            if hasattr(cls, "server"):
                if hasattr(cls, "thread") and cls.thread.is_alive():
                    cls.server.shutdown()
                    cls.thread.join(timeout=5)
                cls.server.server_close()
            if (cls.root / "preserve-active-engine").exists():
                print("ARTE qualification fixtures retained after unconfirmed shutdown: " + str(cls.root), file=sys.stderr)
            else:
                shutil.rmtree(cls.root)

        def run_scenario(self, preset: str, audio_languages: tuple[str, ...], texts: list[str]) -> Path:
            directory = self.root / preset
            directory.mkdir(mode=0o700)
            result = self.root / f"{preset}.result"
            start_requests = len(RequestHandler.requests)
            selection_arguments = ["--all-tracks" if preset == "all" else "--tracks-auto"]
            on_tick = None
            if preset == "implicit":
                selection_arguments = []
            elif preset == "all-none":
                selection_arguments = ["--all-tracks", "--no-subtitles"]
            elif preset == "auto-none":
                selection_arguments = ["--no-subtitles"]
            if preset == "custom-none":
                catalogue = self.root / "custom-none.catalogue.json"
                selection = self.root / "custom-none.selection.json"
                selection_arguments = ["--track-catalog", str(catalogue), "--track-selection", str(selection)]

                def select_without_subtitles() -> None:
                    if not catalogue.exists() or selection.exists():
                        return
                    choices = json.loads(catalogue.read_text())
                    original = next(track["id"] for track in choices["audio"] if track["language"] == "ja")
                    pending = selection.with_suffix(".tmp")
                    write_json(pending, TRACKS.choose(choices, audio_mode="custom", subtitle_mode="none",
                                                     audios=[original]))
                    pending.replace(selection)

                on_tick = select_without_subtitles
            completed = capture_engine([
                "bash", str(PROJECT / "download-video.sh"), "--mode", "video", "--output-dir", str(directory),
                "--result-file", str(result), "--machine-progress", *selection_arguments,
                "https://www.arte.tv/fr/videos/133131-synthetic/"], self.environment, self.root, on_tick)
            self.assertEqual(completed.returncode, 0, (completed.stdout + completed.stderr).decode(errors="replace")[-10000:])
            final = Path(result.read_text().strip())
            self.assertEqual(final.parent, directory)
            self.assertTrue(final.is_file())
            self.assertEqual(list(directory.iterdir()), [final], "Successful assembly left source components in the destination")
            probe = json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(final)]).stdout)
            videos, audios, subtitles = MEDIA.content_streams(probe)
            self.assertEqual((len(videos), len(audios), len(subtitles)), (1, len(audio_languages), len(texts)))
            self.assertTrue(sorted(stream["tags"]["language"] for stream in audios) == sorted(audio_languages),
                            "Published audio languages differ from the selected tracks")
            self.assertEqual(videos[0]["codec_name"], "h264")
            self.assertEqual(MEDIA.Decimal(videos[0]["start_time"]), MEDIA.Decimal("5.000"))
            self.assertTrue(all(stream["codec_name"] == "aac" for stream in audios))
            def encoded_hash(path: Path, mapping: str, *, video: bool = False) -> bytes:
                bitstream = ["-bsf:v", "h264_mp4toannexb"] if video else []
                if not video:
                    payload = command(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", mapping,
                                       "-c", "copy", "-f", "adts", "-"]).stdout
                    frames = []
                    position = 0
                    while position < len(payload):
                        header = payload[position:position + 7]
                        self.assertEqual((header[0], header[1] & 0xF0), (0xFF, 0xF0))
                        length = ((header[3] & 3) << 11) | (header[4] << 3) | (header[5] >> 5)
                        header_length = 7 if header[1] & 1 else 9
                        self.assertGreater(length, header_length)
                        self.assertLessEqual(position + length, len(payload))
                        frames.append(payload[position + header_length:position + length])
                        position += length
                    self.assertTrue(frames, "The AAC probe returned no encoded frames")
                    return hashlib.sha256(b"".join(len(frame).to_bytes(4, "big") + frame for frame in frames)).digest()
                payload = command(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", mapping,
                                   "-c", "copy", *bitstream, "-f", "h264", "-"]).stdout
                # Annex-B/AVC remuxes change separators and repeat parameter
                # sets; compare the encoded slices and distinct parameters.
                units = [unit for unit in re.split(b"\x00\x00\x00?\x01", payload) if unit]
                slices = [unit for unit in units if unit[0] & 31 in (1, 5)]
                parameters = sorted(set(unit for unit in units if unit[0] & 31 in (7, 8)))
                self.assertTrue(slices and parameters)
                return hashlib.sha256(b"".join(len(unit).to_bytes(4, "big") + unit
                                               for unit in [*parameters, *slices])).digest()

            self.assertEqual(encoded_hash(final, "0:v:0", video=True),
                             encoded_hash(self.web / "video" / "index.m3u8", "0:v:0", video=True),
                             "The video encoded packets changed during assembly")
            frequencies = {"jpn": 440, "fra": 550, "deu": 660}
            for index, stream in enumerate(audios):
                source_language = {"jpn": "ja", "fra": "fr", "deu": "de"}[stream["tags"]["language"]]
                source_probe = json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-show_entries",
                                                   "stream=start_time", "-of", "json",
                                                   str(self.web / source_language / "index.m3u8")]).stdout)
                source_start = MEDIA.Decimal(source_probe["streams"][0]["start_time"])
                self.assertLessEqual(abs(MEDIA.Decimal(stream["start_time"]) - source_start), MEDIA.Decimal("0.001"))
                self.assertGreater(MEDIA.Decimal(stream["start_time"]), MEDIA.Decimal("5.0"))
                self.assertEqual(encoded_hash(final, f"0:a:{index}"),
                                 encoded_hash(self.web / source_language / "index.m3u8", "0:a:0"),
                                 "The audio encoded packets changed during assembly")
                raw = command(["ffmpeg", "-v", "error", "-nostdin", "-ss", "1", "-i", str(final),
                               "-map", f"0:a:{index}", "-t", "0.25", "-ar", "4800", "-ac", "1",
                               "-f", "s16le", "-"]).stdout
                samples = struct.unpack("<" + "h" * (len(raw) // 2), raw)
                powers = {}
                for frequency in (440, 550, 660, 770):
                    real = sum(value * math.cos(2 * math.pi * frequency * i / 4800)
                               for i, value in enumerate(samples))
                    imaginary = sum(value * math.sin(2 * math.pi * frequency * i / 4800)
                                    for i, value in enumerate(samples))
                    powers[frequency] = real * real + imaginary * imaginary
                expected_frequency = frequencies[stream["tags"]["language"]]
                self.assertGreater(powers[expected_frequency],
                                   max(power for frequency, power in powers.items() if frequency != expected_frequency),
                                   "The expected audio tone was not uniquely strongest")
            observed_texts = []
            for index, stream in enumerate(subtitles):
                text = command(["ffmpeg", "-v", "error", "-nostdin", "-copyts", "-i", str(final), "-map", f"0:s:{index}",
                                "-c:s", "copy", "-f", "srt", "-"]).stdout.decode()
                observed_texts.append(text)
                self.assertNotIn("EXCLUDED", text)
                self.assertNotIn("&amp;", text)
                self.assertIn(" & café", text)
                self.assertEqual(stream["disposition"].get("hearing_impaired", 0), 0)
                label = next(value for value in texts if value in text)
                self.assertEqual(MEDIA.subtitle_parser().parse_srt(text), [
                    {"start_ms": 6080, "end_ms": 7000, "text": label + " & café\nSecond line"},
                    {"start_ms": 8000, "end_ms": 8800, "text": label + " END"},
                ])
            for text in texts:
                self.assertEqual(sum(text in value for value in observed_texts), 1, (text, observed_texts))
            self.assertEqual(sum(stream["disposition"].get("default", 0) for stream in audios), 1)
            self.assertTrue(any(stream["tags"]["language"] == "jpn" and stream["disposition"].get("default") == 1
                                for stream in audios), "The original Japanese audio must be the default")
            self.assertNotIn("PRIVATE EXTRACTION", json.dumps(probe))
            requests = RequestHandler.requests[start_requests:]
            self.assertFalse(any(host.startswith("localhost:")
                                 for host in RequestHandler.request_hosts[start_requests:]),
                             "An unresolved subtitle alias was acquired")
            if not texts:
                self.assertFalse(any(path.endswith(".vtt") or path in {
                    "/fr.m3u8", "/fr-forced.m3u8", "/de.m3u8", "/de-forced.m3u8",
                    "/program_st_VA-MAL_fixture.m3u8", "/ja-alias.m3u8"} for path in requests), requests)
                output = completed.stdout + completed.stderr
                for forbidden in (b"YTDLP_PREPARE|subtitles", b"Downloading subtitles:",
                                  b"[SUBTITLE_VALIDATION]", b"selected-subtitles/", b"SubtitleConvertor"):
                    self.assertNotIn(forbidden, output)
            prefix = getattr(self, "source_prefix", "")
            self.assertFalse(any(path.startswith((prefix + "/comfort/", prefix + "/description/"))
                                 for path in requests), requests)
            for stream in audios + subtitles:
                for flag in ("hearing_impaired", "visual_impaired", "descriptions", "captions"):
                    self.assertEqual(stream["disposition"].get(flag, 0), 0)
            self.assertFalse(any("VA-MAL" in path for path in requests), requests)
            self.assertTrue(any(path.startswith(prefix + "/video/") and path.endswith(".ts") for path in requests))
            self.assertTrue(any(path.startswith(prefix + "/ja/") and path.endswith(".ts") for path in requests))
            return final

        def video_observation(self, path: Path, duration: int) -> tuple[dict, dict]:
            probe = json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)]).stdout)
            stream = next(item for item in probe["streams"] if item["codec_type"] == "video")
            evidence = MEDIA.stream_evidence(path, stream, {"duration": duration}, MEDIA.Decimal(duration))
            self.assertTrue(evidence["tail_complete"])
            return stream, evidence

        def full_video_end(self, path: Path) -> MEDIA.Decimal:
            packets = json.loads(command(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
                                          "-show_entries", "packet=pts_time,duration_time", "-of", "json", str(path)]).stdout)["packets"]
            return max(MEDIA.Decimal(packet["pts_time"]) + MEDIA.Decimal(packet.get("duration_time", "0"))
                       for packet in packets)

        def test_und_original_audio_published_without_subtitles(self) -> None:
            seed = json.loads(self.seed.read_bytes())
            master = self.web / "flow.m3u8"
            master.write_text(
                '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="vo",NAME="muet (VO)",'
                'LANGUAGE="und",DEFAULT=YES,AUTOSELECT=YES,URI="ja/index.m3u8"\n'
                '#EXT-X-STREAM-INF:BANDWIDTH=250000,RESOLUTION=160x90,AUDIO="vo"\nvideo/index.m3u8\n',
                encoding="utf-8")
            audio, video = seed["formats"][0], seed["formats"][-1]
            audio.update(format_id="VO-audio_0-muet__VO_", language="und", format_note="VO")
            video["format_id"] = "VO-2887"
            for stream in (audio, video):
                stream["manifest_url"] = self.base + "/flow.m3u8"
            seed.update(title="Flow", formats=[audio, video], subtitles={})
            flow_seed = self.root / "flow.json"
            write_json(flow_seed, seed)
            output = self.root / "flow-output"
            output.mkdir(mode=0o700)
            result = self.root / "flow.result"
            completed = capture_engine([
                "bash", str(PROJECT / "download-video.sh"), "--mode", "video", "--tracks-auto",
                "--output-dir", str(output), "--result-file", str(result), "--machine-progress",
                seed["webpage_url"]], dict(self.environment, ARTE_FIXTURE_SEED=str(flow_seed)), self.root)
            messages = (completed.stdout + completed.stderr).decode(errors="replace")
            self.assertEqual(completed.returncode, 0, messages[-10000:])
            self.assertIn("YTDLP_PLAN_V2|2|VO-2887|VO-audio_0-muet__VO_", messages)
            self.assertNotRegex(messages, r"(?i)(?<![a-z])arte(?:tv)?(?![a-z])")
            final = Path(result.read_text().strip())
            self.assertEqual(list(output.iterdir()), [final])
            self.assertEqual(final.suffix, ".mkv")
            self.assertIn("Flow", final.name)
            probe = json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(final)]).stdout)
            videos, audios, subs = MEDIA.content_streams(probe)
            self.assertEqual((len(videos), len(audios), len(subs)), (1, 1, 0))
            self.assertNotIn("language", audios[0]["tags"])
            self.assertEqual(audios[0]["tags"]["title"], "Undetermined language — original audio")
            self.assertEqual(audios[0]["disposition"]["default"], 1)
            self.assertEqual(self.full_video_end(final), self.full_video_end(self.web / "video" / "index.m3u8"))

        def test_long_gop_native_engine_reaches_the_real_end(self) -> None:
            long_web = self.web / "long-gop"
            long_web.mkdir(mode=0o700)
            metadata = create_hls_fixture(long_web, self.base + "/long-gop", duration=91, gop=300)
            self.web = long_web
            self.source_prefix = "/long-gop"
            # Keep the class fixture intact even if this case is interrupted.
            long_seed = self.root / "long-gop.json"
            write_json(long_seed, metadata)
            self.environment = dict(self.environment, ARTE_FIXTURE_SEED=str(long_seed))
            final = self.run_scenario("long-gop", ("jpn",), ["FRENCH COMPLETE DIALOGUE"])
            source = long_web / "video" / "index.m3u8"
            source_stream, source_evidence = self.video_observation(source, 91)
            final_stream, final_evidence = self.video_observation(final, 91)
            actual_end = self.full_video_end(final)
            self.assertEqual(actual_end, MEDIA.Decimal("96"))
            self.assertEqual(self.full_video_end(source), actual_end)
            self.assertEqual(MEDIA.Decimal(source_evidence["end"]), actual_end)
            self.assertEqual(MEDIA.Decimal(final_evidence["end"]), actual_end)
            MEDIA.compare_clocks([final_stream], {str(final_stream["index"]): final_evidence},
                                 [source_stream], {str(source_stream["index"]): source_evidence})
            # Negative control for the former probe: its 20 s duration begins
            # at the earlier keyframe returned by seek, not the requested time.
            old_seek = MEDIA.Decimal(final_evidence["target"]) - 10
            old_packets = json.loads(command(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                               "-read_intervals", f"{old_seek}%+20", "-show_packets",
                                               "-show_entries", "packet=pts_time,duration_time", "-of", "json", str(final)]).stdout)["packets"]
            old_end = max(MEDIA.Decimal(packet["pts_time"]) + MEDIA.Decimal(packet.get("duration_time", "0"))
                          for packet in old_packets)
            self.assertLess(old_end, actual_end - 5, "The long-GOP fixture must expose the former incomplete window")
            shifted = self.root / "shifted-clock.mkv"
            command(["ffmpeg", "-v", "error", "-nostdin", "-copyts", "-itsoffset", "0.25", "-i", str(final),
                     "-map", "0:v:0", "-c", "copy", "-avoid_negative_ts", "disabled", str(shifted)])
            shifted_stream, shifted_evidence = self.video_observation(shifted, 91)
            with self.assertRaisesRegex(MEDIA.MediaError, "terminal packet presentation timestamps changed"):
                MEDIA.compare_clocks([shifted_stream], {str(shifted_stream["index"]): shifted_evidence},
                                     [source_stream], {str(source_stream["index"]): source_evidence})
            truncated = self.root / "truncated-clock.mkv"
            command(["ffmpeg", "-v", "error", "-nostdin", "-copyts", "-i", str(final), "-t", "50",
                     "-map", "0:v:0", "-c", "copy", "-avoid_negative_ts", "disabled", str(truncated)])
            truncated_end = self.full_video_end(truncated)
            self.assertLess(truncated_end, actual_end - 20)
            truncated_stream, truncated_evidence = self.video_observation(truncated, 91)
            self.assertEqual(MEDIA.Decimal(truncated_evidence["end"]), truncated_end)
            self.assertLess(MEDIA.Decimal(truncated_evidence["terminal_packet"]["pts"]),
                            MEDIA.Decimal(source_evidence["terminal_packet"]["pts"]) - 20)
            with self.assertRaisesRegex(MEDIA.MediaError, "terminal packet presentation timestamps changed"):
                MEDIA.compare_clocks([truncated_stream], {str(truncated_stream["index"]): truncated_evidence},
                                     [source_stream], {str(source_stream["index"]): source_evidence})

        def test_longer_duration_capped_tolerance_still_observes_eof(self) -> None:
            source = self.root / "longer-source.ts"
            final = self.root / "longer-copy.mkv"
            command(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=size=64x36:rate=10:duration=301",
                     "-an", "-c:v", "libx264", "-preset", "ultrafast", "-g", "300", "-bf", "3", "-sc_threshold", "0",
                     "-output_ts_offset", "5", "-muxdelay", "0", "-f", "mpegts", str(source)])
            command(["ffmpeg", "-v", "error", "-nostdin", "-copyts", "-i", str(source), "-map", "0",
                     "-c", "copy", "-avoid_negative_ts", "disabled", str(final)])
            original, before = self.video_observation(source, 301)
            current, after = self.video_observation(final, 301)
            self.assertEqual(MEDIA.Decimal(before["end"]), self.full_video_end(source))
            self.assertEqual(MEDIA.Decimal(after["end"]), self.full_video_end(final))
            self.assertEqual(MEDIA.Decimal(after["target"]), MEDIA.Decimal("301"))
            self.assertEqual(MEDIA.Decimal(after["tail_seek"]), MEDIA.Decimal("296"))
            MEDIA.compare_clocks([current], {str(current["index"]): after}, [original], {str(original["index"]): before})

        def test_fractional_frame_rates_survive_a_copy_remux(self) -> None:
            for rate, frames, seconds in (("24000/1001", 65, 3), ("60000/1001", 63, 1)):
                with self.subTest(rate=rate):
                    source = self.root / f"fractional-{frames}.mp4"
                    final = source.with_suffix(".mkv")
                    command(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                             f"testsrc2=size=128x72:rate={rate}", "-frames:v", str(frames), "-an",
                             "-c:v", "libx264", "-threads", "1", "-bf", "2", str(source)])
                    command(["ffmpeg", "-v", "error", "-nostdin", "-copyts", "-i", str(source),
                             "-map", "0", "-c", "copy", "-avoid_negative_ts", "disabled", str(final)])
                    original, before = self.video_observation(source, seconds)
                    current, after = self.video_observation(final, seconds)
                    self.assertEqual(MEDIA.Decimal(before["end"]), self.full_video_end(source))
                    self.assertEqual(MEDIA.Decimal(after["end"]), self.full_video_end(final))
                    self.assertEqual(before["count"], frames)
                    self.assertEqual(after["count"], frames)
                    for key in ("size", "data_hash"):
                        self.assertEqual(before["terminal_packet"][key], after["terminal_packet"][key])
                    MEDIA.compare_clocks([current], {"0": after}, [original], {"0": before})

        def test_aac_final_two_samples_survive_a_copy_remux(self) -> None:
            source = self.root / "last-two.m4a"
            final = self.root / "last-two.mkv"
            command(["ffmpeg", "-v", "error", "-nostdin", "-f", "s16le", "-ar", "48000", "-ac", "1",
                     "-i", "pipe:0", "-c:a", "aac", "-b:a", "64k", "-movie_timescale", "48000", str(source)],
                    input=bytes(2 * (94 * 1024 + 2)))
            command(["ffmpeg", "-v", "error", "-nostdin", "-copyts", "-i", str(source), "-map", "0",
                     "-c", "copy", "-avoid_negative_ts", "disabled", "-map_metadata", "-1", str(final)])

            def read(path):
                probe = command(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)])
                stream, = json.loads(probe.stdout)["streams"]
                return stream, MEDIA.stream_evidence(path, stream, {"duration": 2}, Decimal(2))

            original, before = read(source)
            current, after = read(final)
            self.assertLess(Decimal(before["terminal_packet"]["duration"]), Decimal("0.0005"))
            self.assertEqual(before["count"], after["count"])
            self.assertEqual(before["terminal_packet"]["data_hash"], after["terminal_packet"]["data_hash"])
            MEDIA.compare_clocks([current], {"0": after}, [original], {"0": before})

        def test_partial_terminal_aac_frame_survives_two_copy_remuxes(self) -> None:
            source = self.root / "partial-frame.m4a"
            first = self.root / "partial-first.mkv"
            second = self.root / "partial-second.mkv"
            command(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
                     "-c:a", "aac", "-b:a", "128k", str(source)])

            def observation(path: Path) -> tuple[dict, dict]:
                probe = json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)]).stdout)
                stream = probe["streams"][0]
                return stream, MEDIA.stream_evidence(path, stream, {"duration": 1}, MEDIA.Decimal(1))

            def packets(path: Path) -> list[dict]:
                return json.loads(command(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_packets",
                                           "-show_data_hash", "sha256", "-show_entries", "packet=pts_time,dts_time,size,data_hash",
                                           "-of", "json", str(path)]).stdout)["packets"]

            original, before = observation(source)
            source_packets = packets(source)
            self.assertGreater(len(source_packets), 3)
            self.assertLess(MEDIA.Decimal(before["terminal_packet"]["duration"]),
                            MEDIA.Decimal(before["nominal_packet_duration"]) - MEDIA.Decimal("0.001"))
            previous_stream, previous_evidence = original, before
            for previous, output in ((source, first), (first, second)):
                command(["ffmpeg", "-v", "error", "-nostdin", "-copyts", "-i", str(previous), "-map", "0",
                         "-c", "copy", "-map_metadata", "-1", "-map_metadata:s", "-1", "-avoid_negative_ts", "disabled", str(output)])
                current, after = observation(output)
                output_packets = packets(output)
                allowance = MEDIA.clock_tolerance(current, original)
                self.assertEqual(len(output_packets), len(source_packets))
                for index, (old, new) in enumerate(zip(source_packets, output_packets)):
                    with self.subTest(copy=output.name, packet=index):
                        self.assertRegex(old["data_hash"], r"^SHA256:[0-9a-fA-F]{64}$")
                        self.assertGreater(int(old["size"]), 0)
                        self.assertEqual(new["data_hash"], old["data_hash"])
                        self.assertEqual(new["size"], old["size"])
                        for field in ("pts_time", "dts_time"):
                            self.assertLessEqual(abs(MEDIA.Decimal(new[field]) - MEDIA.Decimal(old[field])), allowance)
                self.assertEqual(after["terminal_packet"]["data_hash"], before["terminal_packet"]["data_hash"])
                self.assertEqual(after["terminal_packet"]["size"], before["terminal_packet"]["size"])
                # Either retain the partial duration or prove the bounded AAC
                # nominal-duration representation. Both preserve the packets;
                # neither requires a remuxer to change the end or DURATION tag.
                end_preserved = abs(MEDIA.Decimal(after["end"]) - MEDIA.Decimal(before["end"])) <= allowance
                self.assertTrue(end_preserved or MEDIA.aac_partial_terminal_frame(original, current, before, after, allowance))
                self.assertTrue(aac_declared_end_matches_packets(
                    before, after, [MEDIA.Decimal(packet["pts_time"]) for packet in output_packets], allowance))
                MEDIA.compare_clocks([current], {str(current["index"]): after}, [original], {str(original["index"]): before})
                MEDIA.compare_clocks([current], {str(current["index"]): after},
                                     [previous_stream], {str(previous_stream["index"]): previous_evidence})
                previous_stream, previous_evidence = current, after
            for label, options in (("missing-terminal", ["-t", "0.98"]), ("shifted-terminal", ["-itsoffset", "0.002"]),
                                   ("truncated", ["-t", "0.5"])):
                output = self.root / f"aac-{label}.mkv"
                before_input = options if label == "shifted-terminal" else []
                after_input = options if label != "shifted-terminal" else []
                command(["ffmpeg", "-v", "error", "-nostdin", "-copyts", *before_input, "-i", str(source), *after_input,
                         "-map", "0", "-c", "copy", "-avoid_negative_ts", "disabled", str(output)])
                current, invalid = observation(output)
                invalid_packets = packets(output)
                if label == "shifted-terminal":
                    self.assertEqual([(item["size"], item["data_hash"]) for item in invalid_packets],
                                     [(item["size"], item["data_hash"]) for item in source_packets])
                else:
                    self.assertLess(len(invalid_packets), len(source_packets))
                if label == "truncated":
                    self.assertLess(MEDIA.Decimal(invalid["end"]), MEDIA.Decimal(before["end"]) - MEDIA.Decimal("0.25"))
                self.assertGreater(abs(MEDIA.Decimal(invalid["terminal_packet"]["pts"])
                                       - MEDIA.Decimal(before["terminal_packet"]["pts"])), MEDIA.Decimal("0.001"))
                with self.assertRaisesRegex(MEDIA.MediaError, "terminal packet presentation timestamps changed"):
                    MEDIA.compare_clocks([current], {str(current["index"]): invalid}, [original], {str(original["index"]): before})

        def test_original_with_complete_french(self) -> None:
            final = self.run_scenario("original-fr", ("jpn",), ["FRENCH COMPLETE DIALOGUE"])
            probe = json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(final)]).stdout)
            _, audio, subtitles = MEDIA.content_streams(probe)
            self.assertEqual(audio[0]["tags"]["language"], "jpn")
            self.assertEqual(subtitles[0]["tags"]["language"], "fra")
            self.assertEqual(subtitles[0]["disposition"]["default"], 1)
            self.assertEqual(subtitles[0]["disposition"]["forced"], 0)

        def test_all_admissible_tracks(self) -> None:
            final = self.run_scenario("all", ("jpn", "fra", "deu"), ["FRENCH COMPLETE DIALOGUE", "FRENCH FORCED SIGN",
                                                   "GERMAN COMPLETE DIALOGUE", "GERMAN FORCED SIGN"])
            probe = json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(final)]).stdout)
            _, audio, subtitles = MEDIA.content_streams(probe)
            self.assertEqual({stream["tags"]["language"] for stream in audio}, {"jpn", "fra", "deu"})
            self.assertEqual(sum(stream["disposition"]["forced"] for stream in subtitles), 2)
            digest = hashlib.sha256(final.read_bytes()).hexdigest()
            result = self.root / "collision.result"
            completed = capture_engine([
                "bash", str(PROJECT / "download-video.sh"), "--mode", "video", "--output-dir", str(final.parent),
                "--result-file", str(result), "--arte-original-fr",
                "https://www.arte.tv/fr/videos/133131-synthetic/"], self.environment, self.root)
            self.assertEqual(completed.returncode, 1)
            self.assertTrue(b"Error: media destination already exists or contains an ambiguous input; preserving it."
                            in completed.stderr.splitlines(), "The engine did not report the destination reservation refusal")
            self.assertFalse(result.exists())
            self.assertEqual(hashlib.sha256(final.read_bytes()).hexdigest(), digest)

        def test_audio_without_subtitles(self) -> None:
            self.run_scenario("custom-none", ("jpn",), [])

        def test_all_audio_without_subtitle_requests(self) -> None:
            self.run_scenario("all-none", ("jpn", "fra", "deu"), [])

        def test_automatic_audio_without_subtitle_requests(self) -> None:
            self.run_scenario("auto-none", ("jpn",), [])
            self.run_scenario("implicit", ("jpn",), [])
            # Rank a described mix first in the unfiltered ba/b plan. The
            # second invocation must see only one ordinary frozen format.
            plan = json.loads(self.seed.read_bytes())
            for item in plan["formats"]:
                if "/description/" in item["url"]:
                    item["preference"] = 100
            seed = self.root / "audio-only.json"
            write_json(seed, plan)
            directory = self.root / "audio-only"
            directory.mkdir(mode=0o700)
            result = self.root / "audio-only.result"
            first = len(RequestHandler.requests)
            completed = capture_engine([
                "bash", str(PROJECT / "download-video.sh"), "--mode", "audio", "--output-dir", str(directory),
                "--result-file", str(result), "--machine-progress", "https://www.arte.tv/fr/videos/133131-synthetic/"],
                dict(self.environment, ARTE_FIXTURE_SEED=str(seed)), self.root)
            self.assertEqual(completed.returncode, 0, (completed.stdout + completed.stderr).decode(errors="replace")[-4000:])
            final = Path(result.read_text().strip())
            self.assertEqual(list(directory.iterdir()), [final])
            streams = json.loads(command(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(final)]).stdout)["streams"]
            self.assertEqual([item["codec_type"] for item in streams], ["audio"])
            requests = RequestHandler.requests[first:]
            self.assertTrue(any(path.startswith("/ja/") and path.endswith(".ts") for path in requests), requests)
            self.assertFalse(any(path.startswith(("/comfort/", "/description/", "/video/")) or "MAL" in path
                                 or path.endswith(".vtt") for path in requests), requests)

        def test_selected_audio_unavailable_never_falls_back_to_excluded(self) -> None:
            directory = self.root / "unavailable"
            directory.mkdir(mode=0o700)
            catalogue = self.root / "unavailable.catalogue.json"
            selection = self.root / "unavailable.selection.json"
            result = self.root / "unavailable.result"
            manifest = self.web / "ja" / "index.m3u8"
            retained = manifest.with_suffix(".retained")
            start_requests = len(RequestHandler.requests)
            withdrawn = []
            playlist_withdrawn = False
            missing_response = threading.Event()
            serve_get = RequestHandler.do_GET

            def observe_get(handler: RequestHandler) -> None:
                if handler.path != "/ja/index.m3u8" or not selection.is_file() or not retained.is_file():
                    serve_get(handler)
                    return
                # Only a new GET for the selected, withdrawn playlist can
                # attest unavailability. Record the real server's completed reply.
                with mock.patch.object(handler, "send_error", wraps=handler.send_error) as sent:
                    serve_get(handler)
                reply = sent.call_args
                if sent.call_count == 1 and reply is not None and reply.args[0] == 404:
                    missing_response.set()

            def select_and_withdraw() -> None:
                nonlocal playlist_withdrawn
                if not catalogue.exists() or selection.exists():
                    return
                choices = json.loads(catalogue.read_text())
                original = next(track["id"] for track in choices["audio"] if track["language"] == "ja")
                manifest.rename(retained)
                playlist_withdrawn = True
                pending = selection.with_suffix(".tmp")
                write_json(pending, TRACKS.choose(choices, audio_mode="custom", subtitle_mode="none",
                                                 audios=[original]))
                pending.replace(selection)
                withdrawn.append(original)

            primary: BaseException | None = None
            try:
                with mock.patch.object(RequestHandler, "do_GET", observe_get):
                    completed = capture_engine([
                        "bash", str(PROJECT / "download-video.sh"), "--mode", "video", "--output-dir", str(directory),
                        "--result-file", str(result), "--arte-catalog", str(catalogue), "--arte-selection", str(selection),
                        "https://www.arte.tv/fr/videos/133131-synthetic/"], self.environment, self.root, select_and_withdraw)
                    self.assertEqual(len(withdrawn), 1, "The selected audio was never withdrawn")
                    chosen = json.loads(selection.read_bytes())
                    self.assertEqual(chosen["audio"], withdrawn)
                    self.assertEqual(chosen["subtitles"], [])
                    self.assertTrue(retained.is_file())
                    self.assertFalse(manifest.exists())
                    self.assertTrue(missing_response.wait(2), "The selected playlist did not return HTTP 404 after withdrawal")
                self.assertEqual(completed.returncode, 1, "Expected yt-dlp's transfer failure for a missing playlist")
                lines = completed.stderr.splitlines()
                self.assertTrue(b"[YTDLP_HTTP_ERROR] yt-dlp reported an HTTP error (code 404)." in lines,
                                "The downloader did not report the expected HTTP 404")
                self.assertTrue(any(line.startswith(b"[ENGINE_DOWNLOAD] ") for line in lines),
                                "The engine did not report a media transfer failure")
                self.assertFalse(result.exists())
                requests = RequestHandler.requests[start_requests:]
                self.assertIn("/ja/index.m3u8", requests)
                self.assertFalse(any(path.startswith(("/fr/", "/de/", "/comfort/", "/description/")) for path in requests))
            except BaseException as error:
                primary = error
                raise
            finally:
                if playlist_withdrawn:
                    try:
                        retained.rename(manifest)
                    except OSError as cleanup_error:
                        if primary is None:
                            raise
                        primary.add_note(f"Restoring the HLS audio playlist failed (errno {cleanup_error.errno})")


if __name__ == "__main__":
    unittest.main(testRunner=MediaRunner)
