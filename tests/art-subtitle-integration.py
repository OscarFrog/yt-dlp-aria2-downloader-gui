# SPDX-License-Identifier: MIT
"""Verify ARTE subtitle fidelity for yt-dlp-aria2-downloader-gui.

Repository path: tests/art-subtitle-integration.py

Independent cue parsing, HLS mapping, conversion refusal/fallback and actual
local FFmpeg round trips protect the source-to-MKV text and timestamp contract.
"""

from __future__ import annotations

import copy
import errno
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "src"
SPEC = importlib.util.spec_from_file_location("art_subtitle", ROOT / "private-art-subtitle.py")
SUBS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SUBS)
TRACKS = SUBS.TRACKS
VTT = ("\ufeffWEBVTT\r\n\r\nSTYLE\r\n::cue(.unused) { color: red; }\r\n\r\n"
       "REGION\r\nid:unused\r\nwidth:40%\r\n\r\nNOTE ordinary metadata\r\nnot a cue\r\n\r\n"
       "id-é-一\r\n00:00:46.080 --> 00:00:47.125 align:start position:10%\r\n"
       "Bonjour &amp; <i>日本語</i>\r\nune deuxième ligne\r\n\r\n"
       "second\r\n00:00:47.000 --> 00:00:48.001\r\nChevauchement\r\n").encode()


def sample_plan(*, with_subtitles=True, extra_subtitle=False):
    video = {"format_id": "video", "url": "https://example.invalid/video.m3u8", "ext": "mp4",
             "vcodec": "avc1", "acodec": "none", "protocol": "m3u8_native"}
    audio = {"format_id": "日本語", "url": "https://example.invalid/audio.m3u8", "ext": "mp4",
             "vcodec": "none", "acodec": "aac", "language": "ja", "role": "original", "protocol": "m3u8_native"}
    raw = {"id": "subtitles-test", "extractor_key": "ArteTV", "duration": 60,
           "formats": [video, audio], "subtitles": {"fr": [{"url": "https://example.invalid/full.vtt", "ext": "vtt", "protocol": "https"}]},
           "requested_downloads": [{"requested_formats": [video, audio], "filename": "/tmp/subtitles-test.mkv"}]}
    if extra_subtitle:
        raw["subtitles"]["de"] = [dict(raw["subtitles"]["fr"][0], url="https://example.invalid/de.vtt")]
    catalogue = TRACKS.build_catalogue(raw, lambda *_args: (_ for _ in ()).throw(AssertionError("unexpected network")))
    selection = TRACKS.choose(catalogue, "all") if with_subtitles else TRACKS.choose(catalogue, "custom", ["ja"], [])
    plan, expected, _options = TRACKS.apply_selection(raw, catalogue, selection)
    return plan, expected


def rewrite_expected(plan, expected):
    expected["plan_digest"] = TRACKS.canonical_digest(plan)


def mapped_vtt(local: str, ticks: int, cue_start: str, cue_end: str, text="mapped") -> bytes:
    return (f"WEBVTT\nX-TIMESTAMP-MAP=LOCAL:{local},MPEGTS:{ticks}\n\n"
            f"{cue_start} --> {cue_end}\n{text}\n").encode()


class ParserTests(unittest.TestCase):
    def test_hls_directives_are_complete_case_sensitive_lines(self):
        base = "https://example.invalid/"
        segments = ["first.vtt?label=#EXT-X-KEY", "second.vtt"]
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                payloads = {base + uri: b"WEBVTT\n\n00:00.000 --> 00:01.000\n" + bytes([65 + index])
                            for index, uri in enumerate(segments)}
                calls = []

                def fetch(url, _headers, _limit):
                    self.assertTrue(url in payloads, "Unexpected subtitle segment request")
                    calls.append(url)
                    return payloads[url]

                lines = ["#EXTM3U", "# a comment about #EXT-X-KEY", "#EXT-X-KEYFRAME:1",
                         "#ext-x-key:lowercase", "#EXTINF:1,title #EXT-X-MAP", segments[0],
                         "#EXT-X-DISCONTINUITY", "#EXTINF:1,title #EXT-X-ENDLIST", segments[1],
                         "#EXT-X-ENDLIST"]
                manifest = newline.join(lines) + newline
                self.assertEqual(SUBS.playlist_structure(manifest),
                                 {"count": 2, "discontinuities": [False, True]})
                source = {"url": base + "list.m3u8", "hls_media_playlist_data": manifest}
                digest = TRACKS.subtitle_content(source, fetch)
                self.assertTrue(calls == list(payloads), "Unexpected annotated subtitle segment order")
                source["hls_media_playlist_data"] = newline.join(
                    ["#EXTM3U", segments[0], "#EXT-X-DISCONTINUITY", segments[1], "#EXT-X-ENDLIST"])
                self.assertEqual(digest, TRACKS.subtitle_content(source, fetch))
                self.assertEqual(calls, list(payloads) * 2)
                source["hls_media_playlist_data"] = newline.join(
                    ["#EXTM3U", "#EXT-X-DISCONTINUITY", *segments, "#EXT-X-ENDLIST"])
                shifted = TRACKS.subtitle_content(source, fetch)
                self.assertEqual(calls, list(payloads) * 3)
                calls.clear()
                source["hls_media_playlist_data"] = newline.join(
                    ["#EXTM3U", *segments, "#EXT-X-ENDLIST"])
                plain = TRACKS.subtitle_content(source, fetch)
                self.assertTrue(calls == list(payloads), "Unexpected plain subtitle segment order")
                # Exchange the bytes under the same ordered URIs to exercise content identity.
                first, second = payloads
                payloads[first], payloads[second] = payloads[second], payloads[first]
                reordered = TRACKS.subtitle_content(source, fetch)
                self.assertTrue(calls == list(payloads) * 2, "Unexpected subtitle segment order")
                self.assertTrue(all(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
                                    for value in (digest, shifted, plain, reordered)),
                                "Expected a SHA-256 subtitle content identity")
                self.assertEqual(len({digest, shifted, plain, reordered}), 4,
                                 "Subtitle identity must preserve clock changes and segment order")

    def test_hls_readers_retain_distinct_segment_limits(self):
        def manifest(count, trailer=""):
            segments = (f"part-{index}.vtt\n" for index in range(count))
            return "#EXTM3U\n" + "".join(segments) + trailer + "#EXT-X-ENDLIST\n"

        seen = set()

        def fetch_segment(url, _headers, _limit):
            seen.add(url)
            return b"WEBVTT\n\n"

        source = {"url": "https://example.invalid/list", "hls_media_playlist_data": manifest(128)}
        identity = TRACKS.subtitle_content(source, fetch_segment)
        expected = {f"https://example.invalid/part-{index}.vtt" for index in range(128)}
        self.assertTrue(seen == expected, "Expected every segment at the 128-segment limit")
        self.assertTrue(isinstance(identity, str) and re.fullmatch(r"[0-9a-f]{64}", identity),
                        "Expected a SHA-256 subtitle content identity")
        alias_error = r"^Subtitle alias has an unsupported segment count\Z"
        count_error = r"^Subtitle fragment count is unsupported\Z"
        fetch = mock.Mock(side_effect=AssertionError("unexpected segment request"))
        for count, reason in ((129, alias_error), (4096, alias_error), (4097, count_error)):
            source["hls_media_playlist_data"] = manifest(count)
            with self.subTest(count=count), self.assertRaisesRegex(TRACKS.ArteError, reason):
                TRACKS.subtitle_content(source, fetch)
        self.assertFalse(fetch.called, "unexpected segment request")

        limit = manifest(4095, "#EXT-X-DISCONTINUITY\nlast.vtt\n")
        structure = SUBS.playlist_structure(limit)
        self.assertEqual(structure["count"], 4096)
        self.assertEqual(structure["discontinuities"], [False] * 4095 + [True])
        self.assertEqual(TRACKS.subtitle_segments(limit)[-1], ("last.vtt", True))
        with self.assertRaisesRegex(SUBS.SubtitleError, count_error):
            SUBS.playlist_structure(manifest(4097))
        directive = r"^Subtitle playlist uses an unsupported encrypted, mapped, ranged or missing segment\Z"
        with self.assertRaisesRegex(SUBS.SubtitleError, directive):
            SUBS.playlist_structure(manifest(4097, "#EXT-X-GAP\nextra.vtt\n"))

    def test_hls_finiteness_and_refusals_precede_segment_reads(self):
        base = "https://example.invalid/private-marker/"
        for line in ("# comment #EXT-X-ENDLIST", "#EXT-X-ENDLIST-EXTRA", "#ext-x-endlist",
                     "#EXTINF:1,title #EXT-X-ENDLIST", "uri.vtt?x=#EXT-X-ENDLIST",
                     "#EXT-X-ENDLIST:1", " #EXT-X-ENDLIST", "#EXT-X-ENDLIST "):
            with self.subTest(line=line):
                manifest = "\n".join(("#EXTM3U", "part.vtt", line))
                with self.assertRaises(SUBS.SubtitleError):
                    SUBS.playlist_structure(manifest)
                fetch = mock.Mock(side_effect=AssertionError("unexpected segment request"))
                with self.assertRaises(TRACKS.ArteError):
                    TRACKS.subtitle_content({"url": base, "hls_media_playlist_data": manifest}, fetch)
                self.assertFalse(fetch.called, "unexpected segment request")
        for tag in ('#EXT-X-KEY:METHOD=NONE', "#EXT-X-KEY", "#EXT-X-KEY :METHOD=NONE",
                    "#EXT-X-MAP:URI=init", "#EXT-X-BYTERANGE:1", "#EXT-X-GAP"):
            with self.subTest(tag=tag):
                manifest = f"#EXTM3U\n{tag}\npart.vtt\n#EXT-X-ENDLIST\n"
                with self.assertRaises(SUBS.SubtitleError) as refusal:
                    SUBS.playlist_structure(manifest)
                self.assertNotIn(tag, str(refusal.exception))
                fetch = mock.Mock(side_effect=AssertionError("unexpected segment request"))
                with self.assertRaises(TRACKS.ArteError) as alias:
                    TRACKS.subtitle_content({"url": base, "hls_media_playlist_data": manifest}, fetch)
                self.assertEqual(str(alias.exception), str(refusal.exception))
                fetch.assert_not_called()

    def test_bom_crlf_ids_unicode_entities_markup_lines_and_settings(self):
        parsed = SUBS.parse_webvtt(VTT)
        for separator in (b"\r\n" * 3, b"\r\n" * 5, b"\r\n\r\n \t\r\n"):
            with self.subTest(separator=separator):
                variant = VTT.replace(b"\r\n\r\n", separator)
                self.assertNotEqual(variant, VTT)
                self.assertEqual(SUBS.parse_webvtt(variant), parsed)
        self.assertEqual(len(parsed["cues"]), 2)
        first = parsed["cues"][0]
        self.assertEqual(first["id"], "id-é-一")
        self.assertEqual(first["start_ms"], 46080)
        self.assertEqual(first["end_ms"], 47125)
        self.assertEqual(first["text"], "Bonjour & 日本語\nune deuxième ligne")
        self.assertIn("<i>日本語</i>", first["markup"])
        self.assertEqual(first["settings"], {"align": "start", "position": "10%"})
        self.assertTrue(parsed["positioning_dropped"])

    def test_webvtt_setting_preserves_the_full_value_and_limits_characters(self):
        def parse(settings):
            return SUBS.parse_webvtt(f"WEBVTT\n\n00:01.000 --> 00:02.000 {settings}\nX\n")["cues"][0]["settings"]

        value = "1:" + "é" * 126
        self.assertEqual(parse("line:" + value), {"line": value})
        for invalid in ("line:1 line:2", "line", "line:", "line:" + value + "2"):
            with self.subTest(settings=invalid), self.assertRaisesRegex(SUBS.SubtitleError, "cue settings are invalid"):
                parse(invalid)

    def test_legal_overlapping_cues_are_preserved(self):
        cues = SUBS.parse_webvtt(VTT)["cues"]
        self.assertLess(cues[1]["start_ms"], cues[0]["end_ms"])
        extra = "1\n00:00:46,080 --> 00:00:47,125\n  A\n B\n\n\n2\n00:00:47,000 --> 00:00:48,001\n  C"
        self.assertEqual(SUBS.parse_srt(extra), [
            {"start_ms": 46080, "end_ms": 47125, "text": "  A\n B"},
            {"start_ms": 47000, "end_ms": 48001, "text": "  C"},
        ])
        self.assertEqual(SUBS.parse_srt(SUBS.serialize_srt(cues)), [
            {"start_ms": 46080, "end_ms": 47125, "text": "Bonjour & 日本語\nune deuxième ligne"},
            {"start_ms": 47000, "end_ms": 48001, "text": "Chevauchement"},
        ])

    def test_srt_number_and_timing_leave_the_remaining_text_intact(self):
        timing = "00:00:01,000 --> 00:00:02,000"
        raw = f"٢\n{timing}\n42\nA\u2028B\n\n00:00:03,000 --> 00:00:04,000"
        self.assertEqual(SUBS.parse_srt(raw), [
            {"start_ms": 1000, "end_ms": 2000, "text": "42\nA\u2028B"},
            {"start_ms": 3000, "end_ms": 4000, "text": ""},
        ])
        with self.assertRaisesRegex(SUBS.SubtitleError, r"^SRT cue has no timing\Z"):
            SUBS.parse_srt("1")
        for block in ("1\n ", f"1\n2\n{timing}"):
            with self.subTest(block=block), self.assertRaisesRegex(SUBS.SubtitleError, r"^SRT cue timing is malformed\Z"):
                SUBS.parse_srt(block)

    def test_srt_order_keeps_equal_cues_and_their_markup(self):
        same = "00:00:02,000 --> 00:00:03,000"
        raw = ("00:00:02,000 --> 00:00:04,000\n0\n\n"
               f"{same}\nb\n\n{same}\n<i>B</i>\n\n{same}\n<b>B</b>\n\n"
               "00:00:01,000 --> 00:00:05,000\nZ")
        expected = [{"start_ms": 1000, "end_ms": 5000, "text": "Z"},
                    {"start_ms": 2000, "end_ms": 3000, "text": "B"},
                    {"start_ms": 2000, "end_ms": 3000, "text": "B"},
                    {"start_ms": 2000, "end_ms": 3000, "text": "b"},
                    {"start_ms": 2000, "end_ms": 4000, "text": "0"}]
        parsed = SUBS.parse_srt(raw)
        self.assertEqual(parsed, expected)
        self.assertEqual(list(parsed[0]), ["start_ms", "end_ms", "text"])

        cues = SUBS.parse_webvtt("WEBVTT\n\n" + raw.replace(",", "."))["cues"]
        original = copy.deepcopy(cues)
        self.assertEqual(SUBS.normalized_cues(cues), expected)
        payload = SUBS.serialize_srt(cues)
        self.assertRegex(payload, rb"[^\n]\n\n\Z")
        blocks = payload.decode().rstrip("\n").split("\n\n")
        self.assertEqual([block.splitlines()[-1] for block in blocks], ["Z", "<i>B</i>", "<b>B</b>", "b", "0"])
        self.assertEqual(cues, original)

    def test_unused_style_and_region_are_understood_not_cues(self):
        parsed = SUBS.parse_webvtt(VTT)
        self.assertEqual(len(parsed["styles"]), 1)
        self.assertEqual(len(parsed["regions"]), 1)
        self.assertEqual(len(parsed["cues"]), 2)

    def test_timing_takes_precedence_over_a_metadata_like_cue_id(self):
        timing = "00:00.001 --> 00:01.000\nA"
        for identifier in ("NOTE", "NOTE x", "NOTE\tx", "REGION", "STYLE"):
            with self.subTest(identifier=identifier):
                parsed = SUBS.parse_webvtt(f"WEBVTT\n\n{identifier}\n{timing}\n\n")
                self.assertEqual([(c["id"], c["text"]) for c in parsed["cues"]], [(identifier, "A")])
                self.assertEqual(parsed["regions"], [])
                self.assertEqual(parsed["styles"], [])
                actual = SUBS.parse_srt(SUBS.serialize_srt(parsed["cues"]))
                self.assertEqual(actual, [{"start_ms": 1, "end_ms": 1000, "text": "A"}])

    def test_whitespace_inside_a_cue_preserves_the_next_line(self):
        for space in (" ", "\t", " \t "):
            with self.subTest(space=space):
                text = f"A\n{space}\nNOTE B"
                source = f"WEBVTT\n\n00:00.001 --> 00:01.000\n{text}\n\n00:02.000 --> 00:03.000\nC"
                parsed = SUBS.parse_webvtt(source)
                self.assertEqual([c["text"] for c in parsed["cues"]], [text, "C"])
                actual = SUBS.parse_srt(SUBS.serialize_srt(parsed["cues"]))
                self.assertEqual([c["text"] for c in actual], [text, "C"])
        # An ambiguous second timing line must not silently turn B into its ID.
        with self.assertRaises(SUBS.SubtitleError):
            SUBS.parse_webvtt("WEBVTT\n\n00:00.000 --> 00:01.000\nA\n \nB\n00:02.000 --> 00:03.000\nC")

    def test_active_css_is_explicitly_refused(self):
        active = VTT.replace(b"Bonjour &amp;", b"<c.unused>Bonjour</c> &amp;")
        with self.assertRaisesRegex(SUBS.SubtitleError, "active STYLE"):
            SUBS.parse_webvtt(active)

    def test_global_css_is_not_silently_removed(self):
        active = VTT.replace(b"::cue(.unused)", b"::cue")
        with self.assertRaisesRegex(SUBS.SubtitleError, "unsupported CSS"):
            SUBS.parse_webvtt(active)

    def test_style_whitespace_and_last_rule(self):
        header = "WEBVTT\n\nSTYLE\n"
        cue = "\n\n00:01.000 --> 00:02.000\n<c.last>text</c>\n"
        spaces = "\u00a0\u2003\u3000"
        self.assertEqual(SUBS.parse_webvtt(header + spaces)["styles"], [spaces])
        style = ("::cue(.unused){}" + spaces + "\n") * 1024 + "::cue(.other){}" + spaces
        self.assertEqual(SUBS.parse_webvtt(header + style + cue)["styles"], [style])
        with self.assertRaisesRegex(SUBS.SubtitleError, "active STYLE"):
            SUBS.parse_webvtt(header + style + "::cue(.last){}" + cue)
        for malformed in (spaces + style, style + "\u200b", style + "::cue{}"):
            with self.subTest(prefix=malformed[:4]), self.assertRaisesRegex(SUBS.SubtitleError, "unsupported CSS"):
                SUBS.parse_webvtt(header + malformed + cue)

    def test_active_region_is_explicitly_refused(self):
        active = VTT.replace(b"align:start position:10%", b"region:unused")
        with self.assertRaisesRegex(SUBS.SubtitleError, "active REGION"):
            SUBS.parse_webvtt(active)
        with self.assertRaisesRegex(SUBS.SubtitleError, "^Subtitle cue settings are invalid or unsupported$"):
            SUBS.parse_webvtt(active.replace(b"region:unused", b"region:unused line:"))

    def test_annotation_wrappers_preserve_display_text(self):
        parsed = SUBS.parse_webvtt(b"WEBVTT\n\n00:01.000 --> 00:02.000\n<v Speaker><lang ja><c.annotation>one &amp; two</c></lang></v>\n")
        self.assertEqual(parsed["cues"][0]["text"], "one & two")

    def test_srt_emits_literal_ampersand_without_masking_encoded_entities(self):
        source = SUBS.parse_webvtt(b"WEBVTT\n\n00:01.000 --> 00:02.000\nA &amp; B\n")
        serialized = SUBS.serialize_srt(source["cues"])
        self.assertEqual(serialized, b"1\n00:00:01,000 --> 00:00:02,000\nA & B\n\n")
        self.assertEqual(SUBS.serialize_srt(SUBS.parse_srt(serialized)), serialized)
        wrong = serialized.replace(b"A & B", b"A &amp; B")
        self.assertEqual(SUBS.parse_srt(wrong), [{"start_ms": 1000, "end_ms": 2000, "text": "A &amp; B"}])

    def test_cue_entities_alignment_and_literal_angles(self):
        self.assertEqual(SUBS.cue_text("A &amp;lt; B"), ("A &lt; B", "A &lt; B", set()))
        self.assertEqual(SUBS.cue_text(r"{\an8}A &lt; B", srt=True), ("A &lt; B", "A &lt; B", set()))
        self.assertEqual(SUBS.cue_text("<c.x>A</c>"), ("A", "A", {"x"}))
        for value, srt in (("A > B", False), ("A > B", True), ("A &gt; B", False)):
            with self.subTest(value=value, srt=srt), self.assertRaisesRegex(SUBS.SubtitleError, "literal angle brackets"):
                SUBS.cue_text(value, srt=srt)

    def test_ambiguous_literal_angle_brackets_are_explicitly_refused(self):
        for text in ("A &lt; B", "&lt;b&gt;literal&lt;/b&gt;"):
            with self.subTest(text=text), self.assertRaisesRegex(SUBS.SubtitleError, "literal angle brackets"):
                SUBS.parse_webvtt(("WEBVTT\n\n00:01.000 --> 00:02.000\n" + text + "\n").encode())

    def test_builtin_color_is_active_even_without_style(self):
        with self.assertRaisesRegex(SUBS.SubtitleError, "active color"):
            SUBS.parse_webvtt(b"WEBVTT\n\n00:01.000 --> 00:02.000\n<c.red>red</c>\n")
        timing = "00:01.000 --> 00:02.000\n"
        for color in ("white", "lime", "cyan", "red", "yellow", "magenta", "blue", "black"):
            for name in (color, "bg_" + color):
                with self.subTest(name=name):
                    uses = {"previous"}
                    with self.assertRaisesRegex(SUBS.SubtitleError, "active color"):
                        SUBS.parse_webvtt(f"WEBVTT\n\n{timing}<c.{name}>text</c>\n", track_uses=uses)
                    self.assertEqual(uses, {"previous"})
        with self.assertRaisesRegex(SUBS.SubtitleError, "active STYLE"):
            SUBS.parse_webvtt(f"WEBVTT\n\nSTYLE\n::cue(.red){{}}\n\n{timing}<c.red>red</c>\n")

    def test_karaoke_ruby_and_unknown_markup_refuse_loss(self):
        for text in ("word<00:01.500>more", "<ruby>字<rt>じ</rt></ruby>", "<unknown>text</unknown>"):
            with self.subTest(text=text), self.assertRaisesRegex(SUBS.SubtitleError, "unsupported active markup"):
                SUBS.parse_webvtt(("WEBVTT\n\n00:01.000 --> 00:02.000\n" + text + "\n").encode())

    def test_malformed_timing_or_unbalanced_markup_is_rejected(self):
        cases = (("00:01.000 --> 00:00.000\ntext", "WebVTT cue duration"),
                 ("00:99.000 --> 01:00.000\ntext", "timestamp is invalid"),
                 ("00:01.000 --> 00:02.000\n<i>open", "unclosed.*markup"))
        for cue, cause in cases:
            with self.subTest(cue=cue), self.assertRaisesRegex(SUBS.SubtitleError, cause):
                SUBS.parse_webvtt(("WEBVTT\n\n" + cue + "\n").encode())
        srt = "1\n00:00:01,000 --> 00:00:02.000\nÉpisode ٢\n"
        self.assertEqual(SUBS.parse_srt(srt), [{"start_ms": 1000, "end_ms": 2000, "text": "Épisode ٢"}])
        for token, invalid in (("01,000", "0١,000"), ("02.000", "02.00０")):
            with self.subTest(token=token), self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle timestamp is invalid\Z"):
                SUBS.parse_srt(srt.replace(token, invalid))

    def test_srt_hour_boundaries(self):
        for ms, text in ((359_999_999, "99:59:59,999"), (360_000_000, "100:00:00,000"),
                         (3_599_999_999, "999:59:59,999"), (3_600_000_000, "1000:00:00,000"),
                         (35_996_400_000, "9999:00:00,000")):
            with self.subTest(ms=ms):
                self.assertEqual(SUBS.timestamp_string(ms), text)
                self.assertEqual(SUBS.timestamp_ms(text, srt=True), ms)
        self.assertEqual(SUBS.timestamp_ms("9999:59:59,999", srt=True), 35_999_999_999)
        for ms in (-1, 35_996_400_001):
            with self.subTest(ms=ms), self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle time is outside the supported range\Z"):
                SUBS.timestamp_string(ms)

    def test_controlled_srt_limit_applies_after_mapping(self):
        def serialize(ticks):
            source = mapped_vtt("00:00:00.000", ticks, "9998:59:59.999", "9999:00:00.000")
            cues, _ = SUBS.normalize_fragments([SUBS.parse_webvtt(source)])
            return SUBS.serialize_srt(cues)

        self.assertIn(b"9998:59:59,999 --> 9999:00:00,000", serialize(44))
        with self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle time is outside the supported range\Z"):
            serialize(45)

    def test_webvtt_requires_ascii_digits_only_in_timestamps(self):
        def parse(start):
            return SUBS.parse_webvtt(f"WEBVTT\n\n{start} --> 00:02.000\nÉpisode ٢\n")["cues"]

        cue, = parse("00:01.000")
        self.assertEqual((cue["start_ms"], cue["end_ms"], cue["text"]), (1000, 2000, "Épisode ٢"))
        for start in ("00:01,000", "００:00:01.000", "0０:01.000", "00:0１.000", "00:01.٠٠٠"):
            with self.subTest(start=start), self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle timestamp is invalid\Z"):
                parse(start)
        mapped = mapped_vtt("00:00.000", 90000, "00:01.000", "00:02.000", "Épisode ٢").decode()
        self.assertEqual(SUBS.parse_webvtt(mapped)["timestamp_map"], {"local_ms": 0, "mpegts": 90000})
        for ticks in ("９0000", "9000٠"):
            with self.subTest(ticks=ticks), self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle timestamp map is invalid\Z"):
                SUBS.parse_webvtt(mapped.replace("90000", ticks))

    def test_genuinely_empty_webvtt_has_zero_cues(self):
        self.assertEqual(SUBS.parse_webvtt(b"WEBVTT\n\nNOTE no dialogue\n")["cues"], [])
        self.assertEqual(SUBS.parse_srt(b""), [])
        self.assertEqual(SUBS.serialize_srt([]), b"")

    def test_webvtt_input_encoding_and_raw_byte_limit(self):
        bom = b"\xef\xbb\xbf"
        data = "WEBVTT\n\nNOTE é".encode()
        with mock.patch.object(SUBS, "MAX_BYTES", len(bom + data)):
            self.assertEqual(SUBS.parse_webvtt(bom + data)["cues"], [])
            with self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle exceeds the size limit\Z"):
                SUBS.parse_webvtt(bom + data + b"x")
        self.assertEqual(SUBS.parse_webvtt(bom * 2 + data)["cues"], [])
        with self.assertRaisesRegex(SUBS.SubtitleError, r"^Source is not a WebVTT file\Z"):
            SUBS.parse_webvtt(bom * 3 + data)
        with self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle is not UTF-8\Z"):
            SUBS.parse_webvtt(b"\xff")
        with self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle exceeds the size limit\Z"):
            SUBS.parse_webvtt(bytearray(data))
        self.assertEqual(SUBS.parse_webvtt(VTT.replace(b"\r\n", b"\r")), SUBS.parse_webvtt(VTT))

    def test_line_length_counts_characters_after_newline_conversion(self):
        full = "y" * 65536
        last = "x\n" + full + "\n" + full
        for text in (last, "é" * 65536, full + "\r\nz", full + "\rz", "\n" * 200000):
            for value in (text, text.encode()):
                with self.subTest(kind=type(value).__name__, length=len(value)):
                    self.assertEqual(SUBS.normalized_input(value), text.replace("\r\n", "\n").replace("\r", "\n"))
        for text in (last + "z", full + "y\nx", "x\n" + full + "y\nz", "z" * 40000 + "\u2028" + "z" * 40000):
            for value in (text, text.encode()):
                with self.subTest(kind=type(value).__name__, length=len(value)):
                    with self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle line exceeds the size limit\Z"):
                        SUBS.normalized_input(value)
        with self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle contains an invalid zero byte\Z"):
            SUBS.normalized_input(last + "z\0")

    def test_byte_and_cue_bounds(self):
        text = "WEBVTT\n\nNOTE é"
        encoded = text.encode("utf-8")
        with mock.patch.object(SUBS, "MAX_BYTES", len(encoded)):
            for boundary, over in ((text, text + "x"), (encoded, encoded + b"x")):
                with self.subTest(payload_type=type(boundary).__name__):
                    self.assertEqual(SUBS.parse_webvtt(boundary)["cues"], [])
                    with self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle exceeds the size limit\Z"):
                        SUBS.parse_webvtt(over)
        with self.assertRaisesRegex(SUBS.SubtitleError, r"^Subtitle exceeds the size limit\Z"):
            SUBS.parse_webvtt(b"x" * (SUBS.MAX_BYTES + 1))
        with self.assertRaisesRegex(SUBS.SubtitleError, "zero byte"):
            SUBS.parse_webvtt(b"WEBVTT\n\n\0")

        first = b"00:00.000 --> 00:01.000\nfirst"
        second = b"00:01.000 --> 00:02.000\nsecond"
        vtt = b"WEBVTT\n\n"
        srt = b"1\n00:00:00,000 --> 00:00:01,000\nfirst"
        with mock.patch.object(SUBS, "MAX_CUES", 1):
            one = SUBS.parse_webvtt(vtt + first)
            two = SUBS.parse_webvtt(vtt + second)
            self.assertEqual([cue["text"] for cue in one["cues"]], ["first"])
            self.assertEqual([cue["text"] for cue in SUBS.parse_srt(srt)], ["first"])
            assembled, _timeline = SUBS.normalize_fragments([one])
            self.assertEqual([cue["text"] for cue in assembled], ["first"])

            with self.assertRaisesRegex(SUBS.SubtitleError, "^Subtitle has too many cues$"):
                SUBS.parse_webvtt(vtt + first + b"\n\n" + second)
            with self.assertRaisesRegex(SUBS.SubtitleError, "^SRT exceeds the cue limit$"):
                SUBS.parse_srt(srt + b"\n\n2\n00:00:01,000 --> 00:00:02,000\nsecond")
            with self.assertRaisesRegex(SUBS.SubtitleError, "^Subtitle assembled cue count exceeds the limit$"):
                SUBS.normalize_fragments([one, two])

    def test_no_map_and_late_first_cue_are_not_shifted(self):
        cues, timeline = SUBS.normalize_fragments([SUBS.parse_webvtt(VTT)])
        self.assertEqual(cues[0]["start_ms"], 46080)
        self.assertEqual(timeline["first_offset_ticks"], 0)

    def test_nonzero_map_uses_common_clock_once(self):
        source = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 450000, "00:00:01.080", "00:00:02.001"))
        cues, timeline = SUBS.normalize_fragments([source])
        self.assertEqual(cues[0]["start_ms"], 6080)
        self.assertEqual(cues[0]["end_ms"], 7001)
        self.assertEqual(timeline["first_offset_ticks"], 450000)

    def test_nonzero_local_map_is_respected(self):
        source = SUBS.parse_webvtt(mapped_vtt("00:00:10.000", 450000, "00:00:11.080", "00:00:12.001"))
        self.assertEqual(SUBS.normalize_fragments([source])[0][0]["start_ms"], 6080)

    def test_multifragment_each_map_applies_once(self):
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 450000, "00:00:01.080", "00:00:02.001", "first"))
        second = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 1350000, "00:00:01.080", "00:00:02.001", "second"))
        cues, _timeline = SUBS.normalize_fragments([first, second])
        self.assertEqual([cue["start_ms"] for cue in cues], [6080, 16080])

    def test_identical_boundary_repeat_is_deduplicated(self):
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 0, "00:00:09.000", "00:00:11.000", "boundary"))
        second = copy.deepcopy(first)
        cues, _timeline = SUBS.normalize_fragments([first, second])
        self.assertEqual(len(cues), 1)

        # A longer separator is not an empty cue identifier.
        spaced = SUBS.parse_webvtt("WEBVTT\n\n\n00:00:09.000 --> 00:00:11.000\nboundary\n")
        repeated, _timeline = SUBS.normalize_fragments([first, spaced])
        self.assertEqual([cue["text"] for cue in repeated], ["boundary"])
        self.assertIsNone(spaced["cues"][0]["id"])
        named = SUBS.parse_webvtt("WEBVTT\n\n \t\n  A\n00:00:09.000 --> 00:00:11.000\nboundary\n")
        distinct, _timeline = SUBS.normalize_fragments([first, named])
        self.assertEqual([cue["id"] for cue in distinct], [None, "  A"])

        # A new local origin at 10 s still maps the same interval at 900000 ticks.
        # Distinct source intervals can share both displayed millisecond values.
        interval = (9000, 11000)
        for ticks, expected in ((900000, [interval]), (900001, [interval, interval]),
                                (900044, [interval, interval]), (900045, [interval, (9001, 11001)])):
            with self.subTest(ticks=ticks):
                second = SUBS.parse_webvtt(mapped_vtt("00:00:10.000", ticks, "00:00:09.000", "00:00:11.000", "boundary"))
                cues, _timeline = SUBS.normalize_fragments([first, second])
                self.assertEqual([(cue["start_ms"], cue["end_ms"]) for cue in cues], expected)
        for start, end, changed in (("00:00:09.001", "00:00:11.000", (9001, 11000)),
                                    ("00:00:09.000", "00:00:11.001", (9000, 11001))):
            with self.subTest(changed=changed):
                second = SUBS.parse_webvtt(mapped_vtt("00:00:10.000", 900000, start, end, "boundary"))
                cues, _timeline = SUBS.normalize_fragments([first, second])
                self.assertEqual([(cue["start_ms"], cue["end_ms"]) for cue in cues], [interval, changed])

    def test_equal_text_at_different_times_is_not_deduplicated_or_hinged(self):
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 0, "00:00:01.000", "00:00:02.000", "repeat"))
        second = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 0, "00:00:02.000", "00:00:03.000", "repeat"))
        cues, _timeline = SUBS.normalize_fragments([first, second])
        self.assertEqual(len(cues), 2)
        self.assertEqual([cue["start_ms"] for cue in cues], [1000, 2000])

    def test_duplicates_in_same_fragment_are_not_assumed_boundary_repetition(self):
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 0, "00:00:01.000", "00:00:02.000"))
        first["cues"].append(dict(first["cues"][0]))
        self.assertEqual(len(SUBS.normalize_fragments([first])[0]), 2)

    def test_distinct_cue_ids_are_not_assumed_boundary_repetition(self):
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 0, "00:00:01.000", "00:00:02.000"))
        second = copy.deepcopy(first)
        first["cues"][0]["id"] = "speaker-one"
        second["cues"][0]["id"] = "speaker-two"
        cues, _timeline = SUBS.normalize_fragments([first, second])
        self.assertCountEqual([cue["id"] for cue in cues], ["speaker-one", "speaker-two"])

    def test_boundary_dedup_preserves_occurrence_multiplicity(self):
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 0, "00:00:01.000", "00:00:02.000"))
        second = copy.deepcopy(first)
        second["cues"].append(dict(second["cues"][0]))
        self.assertEqual(len(SUBS.normalize_fragments([first, second])[0]), 2)
        self.assertEqual(len(SUBS.normalize_fragments([second, first])[0]), 2)

    def test_boundary_dedup_matches_settings_as_pairs(self):
        def fragment(settings, copies=1):
            cue = f"00:01.000 --> 00:02.000{settings}\nX\n\n"
            return SUBS.parse_webvtt("WEBVTT\n\n" + cue * copies)

        first = fragment(" line:5 size:10")
        for settings, copies, count in ((" size:10 line:5", 1, 1), (" line:10 size:5", 1, 2),
                                        (" line:5 size:11", 1, 2), ("", 1, 2), (" size:10 line:5", 2, 2)):
            with self.subTest(settings=settings, copies=copies):
                second = fragment(settings, copies)
                cues, _ = SUBS.normalize_fragments([first, second])
                self.assertEqual(len(cues), count)
                self.assertEqual(cues[-1]["settings"], second["cues"][-1]["settings"])

    def test_single_fragment_preserves_source_fields_and_order(self):
        cue = "00:01.000 --> 00:02.000"
        raw = f"{cue}\nX\n\n" * 2 + f"other\n{cue}\nX\n\n{cue} line:5\nX\n\n"
        fragment = SUBS.parse_webvtt("WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:450000\n\n" + raw)
        original = copy.deepcopy(fragment)
        expected = [dict(item, start_ms=6000, end_ms=7000) for item in original["cues"]]
        for count in (1, 2):
            with self.subTest(count=count):
                cues, _ = SUBS.normalize_fragments([fragment] * count)
                self.assertEqual(cues, expected)
                self.assertEqual(fragment, original)
        negative = SUBS.parse_webvtt(mapped_vtt("00:00:02.000", 0, "00:00:01.000", "00:00:02.000"))
        with self.assertRaisesRegex(SUBS.SubtitleError, "^Subtitle maps outside the supported common media clock$"):
            SUBS.normalize_fragments([negative])

    def test_shared_clock_discontinuity_is_supported(self):
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 450000, "00:00:01.000", "00:00:02.000", "first"))
        second = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 1350000, "00:00:01.000", "00:00:02.000", "second"))
        cues, timeline = SUBS.normalize_fragments([first, second], [False, True])
        self.assertEqual([cue["start_ms"] for cue in cues], [6000, 16000])
        self.assertEqual(timeline["discontinuities"], 1)

    def test_reset_discontinuity_without_common_anchor_is_refused(self):
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 450000, "00:00:01.000", "00:00:02.000"))
        second = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 0, "00:00:01.000", "00:00:02.000"))
        with self.assertRaisesRegex(SUBS.SubtitleError, "clock resets"):
            SUBS.normalize_fragments([first, second], [False, True])

    def test_missing_discontinuity_map_is_refused(self):
        first = SUBS.parse_webvtt(VTT)
        with self.assertRaisesRegex(SUBS.SubtitleError, "lacks an explicit"):
            SUBS.normalize_fragments([first, first], [False, True])

    def test_unmapped_empty_fragment_has_no_clock_or_boundary_repeat(self):
        empty = SUBS.parse_webvtt("WEBVTT\n\n")
        mapped = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 900000, "00:00:01.000", "00:00:02.000"))
        for flags in ([False] * 4, [False, True, False, False], [False, False, True, True]):
            with self.subTest(flags=flags):
                cues, timeline = SUBS.normalize_fragments([mapped, empty, empty, mapped], flags)
                self.assertEqual([cue["start_ms"] for cue in cues], [11000, 11000])
                self.assertEqual(timeline["discontinuities"], sum(flags))
                self.assertEqual(timeline["fragments"], 4)
                self.assertEqual(timeline["first_offset_ticks"], 900000)
        cues, timeline = SUBS.normalize_fragments([empty, mapped, empty])
        self.assertEqual([cue["start_ms"] for cue in cues], [11000])
        self.assertEqual(timeline["first_offset_ticks"], 900000)
        cues, timeline = SUBS.normalize_fragments([empty])
        self.assertEqual(cues, [])
        self.assertEqual(timeline["first_offset_ticks"], 0)

    def test_empty_fragment_cannot_hide_a_discontinuity_or_reset(self):
        empty = SUBS.parse_webvtt("WEBVTT\n\n")
        mapped = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 900000, "00:00:01.000", "00:00:02.000"))
        unmapped = SUBS.parse_webvtt(VTT)
        with self.assertRaisesRegex(SUBS.SubtitleError, "lacks an explicit"):
            SUBS.normalize_fragments([empty, unmapped], [False, True])
        for flags in ([False, True, False], [False, False, True]):
            with self.assertRaisesRegex(SUBS.SubtitleError, "lacks an explicit"):
                SUBS.normalize_fragments([unmapped, empty, mapped], flags)
        earlier = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 450000, "00:00:01.000", "00:00:02.000"))
        with self.assertRaisesRegex(SUBS.SubtitleError, "clock resets"):
            SUBS.normalize_fragments([mapped, empty, earlier])

    def test_reversed_wrap_and_half_cycle_are_ambiguous(self):
        def at(ticks):
            return SUBS.parse_webvtt(mapped_vtt("00:00:00.000", ticks, "00:00:01.000", "00:00:02.000"))

        wrap = 1 << 33
        for start, end in [(45000, wrap - 45000), (0, wrap // 2), (wrap // 2, 0)]:
            with self.subTest(start=start, end=end), self.assertRaisesRegex(SUBS.SubtitleError, "clock"):
                SUBS.normalize_fragments([at(start), at(end)])
        self.assertEqual(len(SUBS.normalize_fragments([at(0), at(wrap // 2 - 1)])[0]), 2)
        before = at(wrap - 45000)
        empty = SUBS.parse_webvtt("WEBVTT\n\n")
        cues, timeline = SUBS.normalize_fragments([before, empty, at(45000)])
        self.assertEqual(timeline["wrap_ticks"], wrap)
        self.assertEqual(cues[1]["start_ms"] - cues[0]["start_ms"], 1000)
        with self.assertRaisesRegex(SUBS.SubtitleError, "clock"):
            SUBS.normalize_fragments([before, SUBS.parse_webvtt(VTT)])

    def test_proven_33_bit_wrap(self):
        wrap_ticks = 1 << 33
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", wrap_ticks - 90000, "00:00:00.000", "00:00:00.500", "before"))
        second = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 90000, "00:00:00.000", "00:00:00.500", "after"))
        cues, timeline = SUBS.normalize_fragments([first, second])
        self.assertEqual(cues[1]["start_ms"] - cues[0]["start_ms"], 2000)
        self.assertEqual(timeline["wrap_ticks"], wrap_ticks)

    def test_extinf_durations_do_not_shift_cues(self):
        manifest = "#EXTM3U\n#EXTINF:1.222,\na.vtt\n#EXTINF:1,\nb.vtt\n#EXT-X-ENDLIST\n"
        structure = SUBS.playlist_structure(manifest)
        first = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 0, "00:00:00.100", "00:00:00.900", "first"))
        second = SUBS.parse_webvtt(mapped_vtt("00:00:00.000", 90000, "00:00:00.100", "00:00:00.900", "second"))
        cues, _timeline = SUBS.normalize_fragments([first, second], structure["discontinuities"])
        self.assertEqual(cues[1]["start_ms"], 1100)


class ConversionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="arte-subtitles-test.")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.plan, self.expected = sample_plan()
        SUBS.write_private_bytes(self.directory / "source.fr.vtt", VTT)

    def fake_ffmpeg(self, mode):
        path = self.directory / "ffmpeg-fixture"
        script = '''#!/usr/bin/env python3
import pathlib,sys
output=pathlib.Path(sys.argv[-1])
source=pathlib.Path(sys.argv[sys.argv.index('-i')+1]).read_bytes()
capability=b'NOTE capability probe' in source
mode=MODE
if mode=='empty':
    output.write_bytes(b'')
elif mode=='empty-after-probe' and not capability:
    output.write_bytes(b'')
elif mode=='partial' or not capability:
    output.write_bytes(b'1\\n00:00:46,080 --> 00:00:47,125\\npartial\\n\\n')
else:
    output.write_bytes(('1\\n00:00:46,080 --> 00:00:47,125\\nHello & world\\nsecond line\\n\\n'
                        '2\\n00:00:47,000 --> 00:00:48,001\\nOverlap\\xa0? L\\x27été "A\\xa0B\\xa0C"\\n\\n').encode())
'''.replace("MODE", repr(mode))
        path.write_text(script)
        path.chmod(0o700)
        return str(path)

    def test_private_read_and_conversion_retain_primary_close_fault(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "input"
            source.write_bytes(b"WEBVTT")
            source.chmod(0o600)
            real_open, real_close = os.open, os.close
            for operation in ("read", "conversion-close", "open-error", "conversion-error", "timeout", "copy-timeout"):
                with self.subTest(operation=operation):
                    destination = source.with_name(operation)
                    if operation == "open-error":
                        destination.touch()
                    owned, attempts = [], []
                    first = OSError(errno.EIO, "post-close failure")
                    timeout_run = mock.Mock(side_effect=subprocess.TimeoutExpired("ffmpeg", 30))

                    def opening(path, *args, **kwargs):
                        fd = real_open(path, *args, **kwargs)
                        if path in (source, source.name, destination, temporary):
                            owned.append(fd)
                        return fd

                    def closing(fd):
                        if fd not in owned:
                            return real_close(fd)
                        attempts.append(fd)
                        real_close(fd)
                        raise first if len(attempts) == 1 else OSError(errno.EBADF, "secondary close failure")

                    try:
                        with (mock.patch.object(os, "open", side_effect=opening),
                              mock.patch.object(os, "close", side_effect=closing),
                              self.assertRaises((OSError, SUBS.SubtitleError)) as caught):
                            if operation == "read":
                                with mock.patch.object(TRACKS, "private_parent",
                                                       side_effect=lambda _: opening(temporary, os.O_DIRECTORY)):
                                    SUBS.read_private_bytes(source)
                            elif operation in ("timeout", "copy-timeout"):
                                with mock.patch.object(subprocess, "run", timeout_run):
                                    SUBS.ffmpeg_convert("/usr/bin/true", source, destination, copy_srt=operation == "copy-timeout")
                            else:
                                binary = str(source.with_name("absent")) if operation == "conversion-error" else "/usr/bin/true"
                                SUBS.ffmpeg_convert(binary, source, destination)
                        if operation in ("timeout", "copy-timeout"):
                            self.assertIsInstance(caught.exception, SUBS.SubtitleError)
                            self.assertEqual(str(caught.exception), "Subtitle conversion exceeded its deadline")
                            timeout_run.assert_called_once()
                            source_fd, output_fd = owned
                            mode = (["-copyts", "-f", "srt"] if operation == "copy-timeout" else ["-f", "webvtt"])
                            codec = "copy" if operation == "copy-timeout" else "srt"
                            self.assertEqual(timeout_run.call_args.args[0], [
                                "/usr/bin/true", "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
                                *mode, "-i", f"/proc/self/fd/{source_fd}", "-map", "0:s:0", "-c:s", codec,
                                "-f", "srt", "-y", f"/proc/self/fd/{output_fd}",
                            ])
                            self.assertEqual(timeout_run.call_args.kwargs["timeout"], 30)
                            self.assertEqual(timeout_run.call_args.kwargs["pass_fds"], tuple(owned))
                        elif operation in ("open-error", "conversion-error"):
                            self.assertEqual(caught.exception.errno, errno.EEXIST if operation == "open-error" else errno.ENOENT)
                        else:
                            self.assertIs(caught.exception, first)
                        self.assertCountEqual(attempts, owned)
                    finally:
                        for fd in set(owned) - set(attempts):
                            real_close(fd)

    def test_controlled_preparation_refuses_an_existing_output(self):
        target = self.directory / "prepared.fr.srt"
        stale = b"1\n00:00:00,000 --> 00:00:01,000\nold text\n\n"
        SUBS.write_private_bytes(target, stale)
        before = target.stat()
        actual_cues = SUBS.normalized_cues(SUBS.parse_webvtt(VTT)["cues"])
        self.assertNotEqual(SUBS.parse_srt(stale), actual_cues)
        with mock.patch.object(SUBS, "ffmpeg_capability", wraps=SUBS.ffmpeg_capability) as capability:
            with self.assertRaises(FileExistsError) as refused:
                SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("empty"))
        capability.assert_called_once()
        self.assertEqual((refused.exception.errno, refused.exception.filename), (errno.EEXIST, target.name))
        self.assertEqual(target.read_bytes(), stale)
        after = target.stat()
        self.assertEqual((after.st_dev, after.st_ino, after.st_mtime_ns),
                         (before.st_dev, before.st_ino, before.st_mtime_ns))


    @staticmethod
    def close_test_fds(owned, close):
        while owned:
            close(owned.pop())

    def test_private_write_keeps_create_refusal_on_parent_close_error(self):
        target = self.directory / "existing"
        target.write_bytes(b"untouched")
        parent = os.open(self.directory, os.O_DIRECTORY)
        real_open, real_close = os.open, os.close
        owned = {parent}
        self.addCleanup(self.close_test_fds, owned, real_close)
        refusals = []
        attempts = []

        def opening(*args, **kwargs):
            try:
                return real_open(*args, **kwargs)
            except FileExistsError as error:
                refusals.append(error)
                raise

        def closing(fd):
            attempts.append(fd)
            real_close(fd)
            owned.remove(fd)
            raise OSError(errno.EIO, "secondary")

        with (mock.patch.object(TRACKS, "private_parent", return_value=parent),
              mock.patch.object(os, "open", side_effect=opening),
              mock.patch.object(os, "close", side_effect=closing),
              self.assertRaises(OSError) as caught):
            SUBS.write_private_bytes(target, b"new")
        self.assertEqual(len(refusals), 1)
        self.assertIs(caught.exception, refusals[0])
        self.assertEqual((caught.exception.errno, caught.exception.filename), (errno.EEXIST, target.name))
        self.assertEqual(attempts, [parent])
        self.assertTrue(any(f"errno {errno.EIO}" in note for note in getattr(caught.exception, "__notes__", ())))
        with self.assertRaises(OSError) as closed:
            os.fstat(parent)
        self.assertEqual(closed.exception.errno, errno.EBADF)
        self.assertEqual(target.read_bytes(), b"untouched")

    def test_private_write_observes_short_zero_and_failed_progress(self):
        for mode in ("short", "zero", "error"):
            with self.subTest(mode=mode):
                target = self.directory / mode
                source = b"abcdef"
                first = OSError(errno.ENOSPC, "write refused")
                real_write, real_close = os.write, os.close
                parent = os.open(self.directory, os.O_DIRECTORY)
                owned = {parent}
                self.addCleanup(self.close_test_fds, owned, real_close)
                writes, attempts = [], []

                def write(fd, data):
                    owned.add(fd)
                    writes.append((fd, bytes(data)))
                    if len(writes) == 1:
                        return real_write(fd, data[:2])
                    if mode == "zero":
                        return 0
                    if mode == "error":
                        raise first
                    return real_write(fd, data)

                def close(fd):
                    real_close(fd)
                    owned.remove(fd)
                    attempts.append(fd)
                    if fd != parent:
                        if mode == "error":
                            raise OSError(errno.EIO, "secondary")

                with (mock.patch.object(TRACKS, "private_parent", return_value=parent),
                      mock.patch.object(os, "write", side_effect=write),
                      mock.patch.object(os, "close", side_effect=close)):
                    if mode == "short":
                        SUBS.write_private_bytes(target, source)
                    elif mode == "zero":
                        with self.assertRaisesRegex(SUBS.SubtitleError, "^Prepared subtitle write made no progress$"):
                            SUBS.write_private_bytes(target, source)
                    else:
                        with self.assertRaises(OSError) as caught:
                            SUBS.write_private_bytes(target, source)
                        self.assertIs(caught.exception, first)
                        self.assertTrue(any(f"errno {errno.EIO}" in note for note in getattr(first, "__notes__", ())))
                self.assertEqual([data for _, data in writes], [source, source[2:]])
                fd = writes[0][0]
                self.assertEqual([number for number, _ in writes], [fd, fd])
                self.assertNotEqual(fd, parent)
                self.assertEqual(attempts, [fd, parent])
                for number in (fd, parent):
                    with self.assertRaises(OSError) as closed:
                        os.fstat(number)
                    self.assertEqual(closed.exception.errno, errno.EBADF)
                self.assertEqual(target.read_bytes(), source if mode == "short" else source[:2])

    def test_zero_exit_empty_srt_is_not_success(self):
        reference = SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("empty"))
        self.assertFalse(reference["ffmpeg_webvtt_capable"])
        self.assertEqual(reference["tracks"][0]["conversion"], "controlled-srt")
        self.assertEqual(len(reference["tracks"][0]["cues"]), 2)

    def test_zero_exit_partial_srt_is_not_success(self):
        reference = SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("partial"))
        self.assertFalse(reference["ffmpeg_webvtt_capable"])
        self.assertEqual(len(reference["tracks"][0]["cues"]), 2)

    def test_nonzero_conversion_rejects_candidate_before_preparation(self):
        with mock.patch.object(SUBS, "ffmpeg_capability", return_value=True), \
                self.assertRaisesRegex(SUBS.SubtitleError, "^FFmpeg subtitle conversion failed; no final media was published$"):
            SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg="/usr/bin/false")
        self.assertTrue((self.directory / "candidate.fr.srt").exists())
        self.assertFalse((self.directory / "prepared.fr.srt").exists())

    def test_equal_display_intervals_require_lossless_srt_input(self):
        cue = b"00:01.500 --> 00:02.500\nRepeat\n\n"
        expected = {"start_ms": 1500, "end_ms": 2500, "text": "Repeat"}
        second = cue.replace(b"Repeat", b"Second")
        ordinary = cue + second + b"00:03.000 --> 00:04.000\nRepeat\n\n"
        separated = b"first\n" + cue + second + b"last\n" + cue
        modes = ("ordinary", "preserved", "collapsed", "preserved-capable", "collapsed-capable",
                 "preserved-error", "preserved-separated-capable")
        for mode in modes:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=self.directory) as tmp:
                root = Path(tmp)
                if mode == "ordinary":
                    payload = ordinary
                    wanted = [expected, dict(expected, text="Second"), dict(expected, start_ms=3000, end_ms=4000)]
                elif mode == "preserved-separated-capable":
                    payload = separated
                    wanted = [expected, expected, dict(expected, text="Second")]
                else:
                    payload = cue * 2
                    wanted = [expected, expected]
                SUBS.write_private_bytes(root / "source.fr.vtt", b"WEBVTT\n\n" + payload)

                def copy_srt(argv, *, preserve=mode.startswith("preserved"), status=int(mode == "preserved-error"),
                             cues=wanted, **kwargs):
                    source, destination = kwargs["pass_fds"]
                    self.assertIn("-copyts", argv)
                    self.assertEqual(argv[argv.index("-i") - 2:argv.index("-i") + 2],
                                     ["-f", "srt", "-i", f"/proc/self/fd/{source}"])
                    self.assertEqual(argv[argv.index("-c:s") + 1], "copy")
                    self.assertEqual(argv[-1], f"/proc/self/fd/{destination}")
                    data = Path(argv[argv.index("-i") + 1]).read_bytes()
                    self.assertEqual(SUBS.parse_srt(data), cues)
                    result = data if preserve else data.split(b"\n\n", 1)[0] + b"\n\n"
                    Path(argv[-1]).write_bytes(result)
                    return subprocess.CompletedProcess(argv, status)

                with mock.patch.object(SUBS, "ffmpeg_capability", return_value=mode.endswith("-capable")), \
                        mock.patch.object(SUBS.subprocess, "run", side_effect=copy_srt) as run:
                    if mode.startswith("collapsed") or mode == "preserved-error":
                        with self.assertRaisesRegex(SUBS.SubtitleError, "^FFmpeg cannot preserve repeated subtitle cues"):
                            SUBS.build_reference(self.plan, self.expected, root)
                    else:
                        reference = SUBS.build_reference(self.plan, self.expected, root)
                        self.assertEqual(reference["tracks"][0]["cues"], wanted)
                        self.assertEqual(reference["tracks"][0]["conversion"], "controlled-srt")
                    self.assertEqual(run.call_count, int(mode != "ordinary"))

    def test_capability_probe_checks_metadata_like_identifiers(self):
        def drops_note_id(_binary, origin, destination):
            cues = SUBS.parse_webvtt(origin.read_bytes())["cues"]
            kept = [cue for cue in cues if not (cue["id"] or "").startswith("NOTE ")]
            destination.write_bytes(SUBS.serialize_srt(kept))
            return True

        with mock.patch.object(SUBS, "ffmpeg_convert", side_effect=drops_note_id):
            self.assertFalse(SUBS.ffmpeg_capability("ffmpeg", self.directory))

    def test_capability_probe_checks_decoding_character_references(self):
        source = self.directory / "source.fr.vtt"
        source.write_bytes(b"WEBVTT\n\n00:01.000 --> 00:02.000\nQuoi&nbsp;? L&#39;&eacute;t&eacute; &quot;A&#160;B&#xA0;C&quot;\n")

        def partial_decoder(_binary, origin, destination):
            # Preserve the structure and timing but mishandle just one entity.
            raw = origin.read_bytes().replace(b"&nbsp;", b"\\h")
            destination.write_bytes(SUBS.serialize_srt(SUBS.parse_webvtt(raw)["cues"]))
            return True

        with mock.patch.object(SUBS, "ffmpeg_convert", side_effect=partial_decoder) as convert:
            reference = SUBS.build_reference(self.plan, self.expected, self.directory)
        self.assertEqual(convert.call_count, 1)
        self.assertFalse(reference["ffmpeg_webvtt_capable"])
        track = reference["tracks"][0]
        self.assertEqual(track["conversion"], "controlled-srt")
        self.assertEqual(SUBS.parse_srt(Path(track["path"]).read_bytes()), [
            {"start_ms": 1000, "end_ms": 2000, "text": "Quoi\xa0? L'été \"A\xa0B\xa0C\""}])

    def test_real_source_comparison_is_required_even_after_capability_pass(self):
        with self.assertRaisesRegex(SUBS.SubtitleError, "empty, partial or changed"):
            SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("capable-probe-only"))
        self.assertFalse((self.directory / "prepared.fr.srt").exists())

    def test_capable_ffmpeg_returning_empty_real_conversion_is_fatal(self):
        with self.assertRaisesRegex(SUBS.SubtitleError, "empty, partial or changed"):
            SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("empty-after-probe"))
        self.assertFalse((self.directory / "prepared.fr.srt").exists())

    def test_changed_controlled_srt_is_rejected_before_preparation(self):
        with (mock.patch.object(SUBS, "ffmpeg_capability", return_value=False),
              mock.patch.object(SUBS, "serialize_srt", return_value=b""),
              self.assertRaisesRegex(SUBS.SubtitleError, "^Controlled SRT conversion changed a source cue$")):
            SUBS.build_reference(self.plan, self.expected, self.directory)
        self.assertFalse((self.directory / "prepared.fr.srt").exists())

    def test_original_vtt_is_retained_unchanged(self):
        reference = SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("empty"))
        self.assertEqual((self.directory / "source.fr.vtt").read_bytes(), VTT)
        digest = hashlib.sha256(VTT).hexdigest()
        self.assertEqual(reference["tracks"][0]["source_sha256"], digest)
        self.assertEqual(reference["tracks"][0]["raw_fragment_sha256"], [digest])

    def test_fifo_source_fails_without_blocking(self):
        path = self.directory / "fifo.vtt"
        os.mkfifo(path, 0o600)
        with self.assertRaisesRegex(SUBS.SubtitleError, "regular file"):
            SUBS.read_private_bytes(path)

    def test_genuinely_empty_source_is_reported_explicitly(self):
        path = self.directory / "source.fr.vtt"
        path.write_bytes(b"WEBVTT\n\n")
        with self.assertRaisesRegex(SUBS.SubtitleError, "genuinely empty"):
            SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("empty"))

    def test_build_reports_tool_and_output_errors_without_blaming_the_selection(self):
        plan = self.directory / "plan.json"
        expected = self.directory / "expected.json"
        TRACKS.write_json(plan, self.plan)
        TRACKS.write_json(expected, self.expected)
        for cause in ("missing-ffmpeg", "existing-reference"):
            with self.subTest(cause=cause):
                workspace = self.directory / cause
                workspace.mkdir(mode=0o700)
                SUBS.write_private_bytes(workspace / "source.fr.vtt", VTT)
                output = workspace / "reference.json"
                binary = workspace / "missing-ffmpeg"
                if cause == "existing-reference":
                    SUBS.write_private_bytes(output, b"unchanged\n")
                    binary = self.fake_ffmpeg("empty")
                result = subprocess.run(
                    [sys.executable, "-IB", str(ROOT / "private-art-subtitle.py"), "build",
                     "--plan", plan, "--expected", expected, "--directory", workspace,
                     "--output", output, "--ffmpeg", binary],
                    capture_output=True, timeout=10, check=False,
                )
                self.assertEqual(result.returncode, 65)
                self.assertEqual(result.stdout, b"")
                if cause == "existing-reference":
                    self.assertTrue((workspace / "prepared.fr.srt").is_file())
                    self.assertEqual(output.read_bytes(), b"unchanged\n")
                else:
                    self.assertTrue((workspace / "capability.vtt").is_file())
                    self.assertFalse(output.exists())
                self.assertEqual(result.stderr, b"[SUBTITLE_VALIDATION] Unable to complete subtitle verification.\n")

    def test_build_distinguishes_summary_failure_after_publication(self):
        plan, expected = sample_plan(with_subtitles=False)
        TRACKS.write_json(self.directory / "plan.json", plan)
        TRACKS.write_json(self.directory / "expected.json", expected)
        for option in ("-IB", "-IBu"):
            for sink in ("normal", "full", "closed"):
                with self.subTest(option=option, sink=sink), open("/dev/full", "wb", buffering=0) as full:
                    output = self.directory / f"reference-{option}-{sink}.json"
                    command = [sys.executable, option, str(ROOT / "private-art-subtitle.py"), "build",
                               "--plan", self.directory / "plan.json", "--expected", self.directory / "expected.json",
                               "--directory", self.directory, "--output", output]
                    if sink == "closed":
                        command = ["bash", "-c", 'exec "$@" >&-', "bash", *command]
                    result = subprocess.run(command, stdout=full if sink == "full" else subprocess.PIPE,
                                            stderr=subprocess.PIPE, timeout=10, check=False)
                    reference = TRACKS.read_json(output)
                    self.assertEqual(reference["tracks"], [])
                    self.assertEqual(reference["plan_digest"], expected["plan_digest"])
                    if sink == "full":
                        self.assertEqual(result.returncode, 65)
                        self.assertEqual(result.stderr, b"[SUBTITLE_VALIDATION] Subtitle reference saved, "
                                         b"but its summary could not be written.\n")
                    elif sink == "closed":
                        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                    else:
                        self.assertEqual((result.returncode, result.stderr), (0, b""))
                        self.assertEqual(result.stdout, b"[SUBTITLE_VALIDATION] Verified 0 source subtitle track(s); "
                                         b"original WebVTT retained privately.\n")

    def test_no_subtitle_selection_needs_no_ffmpeg(self):
        self.plan, self.expected = sample_plan(with_subtitles=False)
        unavailable = FileNotFoundError(errno.ENOENT, "fixture executable is unavailable")
        with (mock.patch.object(SUBS, "ffmpeg_capability", wraps=SUBS.ffmpeg_capability) as capability,
              mock.patch.object(subprocess, "Popen", side_effect=unavailable) as launch):
            reference = SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg="/nonexistent/ffmpeg")
        self.assertFalse(capability.called, "empty subtitle selection ran a capability probe")
        self.assertFalse(launch.called, "empty subtitle selection attempted a subprocess")
        tracks = reference["tracks"]
        self.assertTrue(isinstance(tracks, list) and not tracks, "empty subtitle selection returned an invalid track list")

    def prepare_hls(self, fragment_payloads, native_payload, manifest):
        source = self.plan["requested_subtitles"]["fr"]
        source["protocol"] = "m3u8_native"
        source["hls_media_playlist_data"] = manifest
        evidence = self.plan["_arte_sources"]["subtitles"][0]
        evidence["source"].update(source)
        identity = TRACKS.source_identity(source, evidence["evidence"])
        evidence["source_identity"] = identity
        self.expected["subtitles"][0]["source_identity"] = identity
        self.plan["arte_selection"]["sources"]["subtitles"] = [identity]
        (self.directory / "source.fr.vtt").write_bytes(native_payload)
        for index, payload in enumerate(fragment_payloads, 1):
            SUBS.write_private_bytes(self.directory / f"source.fr.vtt.part-Frag{index}", payload)
        rewrite_expected(self.plan, self.expected)

    def test_native_join_without_trailing_lf_uses_complete_raw_fragments(self):
        first = b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nA"
        second = b"WEBVTT\n\nID\n00:00:06.000 --> 00:00:07.000\nB\n\n"
        native = first + b"\n" + second.split(b"\n\n", 1)[1]
        manifest = "#EXTM3U\n#EXTINF:5,\na.vtt\n#EXTINF:5,\nb.vtt\n#EXT-X-ENDLIST\n"
        self.prepare_hls([first, second], native, manifest)
        with mock.patch.object(SUBS, "ffmpeg_capability", return_value=True), \
                mock.patch.object(SUBS, "ffmpeg_convert") as convert:
            track = SUBS.build_reference(self.plan, self.expected, self.directory)["tracks"][0]
        convert.assert_not_called()
        self.assertFalse(track["native_cues_exact"])
        self.assertEqual(track["conversion"], "controlled-srt")
        self.assertEqual(track["source_sha256"], hashlib.sha256(native).hexdigest())
        self.assertEqual(track["raw_fragment_sha256"], [hashlib.sha256(part).hexdigest() for part in (first, second)])
        self.assertEqual(SUBS.parse_srt(Path(track["path"]).read_bytes()), [
            {"start_ms": 1000, "end_ms": 2000, "text": "A"},
            {"start_ms": 6000, "end_ms": 7000, "text": "B"}])

    def test_native_join_across_empty_fragments_requires_matching_raw_cues(self):
        first = b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nA"
        last = b"WEBVTT\n\n00:00:16.000 --> 00:00:17.000\nB\n\n"
        native = first + b"\n" + last.split(b"\n\n", 1)[1]
        manifest = ("#EXTM3U\n#EXTINF:5,\na.vtt\n#EXTINF:5,\nb.vtt\n"
                    "#EXTINF:5,\nc.vtt\n#EXTINF:5,\nd.vtt\n#EXT-X-ENDLIST\n")
        self.prepare_hls([first, b"WEBVTT\n\n", b"WEBVTT\n\n", last], native, manifest)
        merged = self.directory / "source.fr.vtt"
        with mock.patch.object(SUBS, "ffmpeg_capability", return_value=True), \
                mock.patch.object(SUBS, "ffmpeg_convert") as convert:
            for changed in (native.replace(b"\nB", b"\nC"), native.replace(b"17.000", b"18.000")):
                with self.subTest(changed=changed):
                    merged.write_bytes(changed)
                    with self.assertRaises(SUBS.SubtitleError):
                        SUBS.build_reference(self.plan, self.expected, self.directory)
                    self.assertFalse((self.directory / "prepared.fr.srt").exists())
            merged.write_bytes(native)
            track = SUBS.build_reference(self.plan, self.expected, self.directory)["tracks"][0]
        convert.assert_not_called()
        self.assertEqual(track["conversion"], "controlled-srt")
        self.assertEqual(track["timeline"]["fragments"], 4)
        self.assertEqual(SUBS.parse_srt(Path(track["path"]).read_bytes()), [
            {"start_ms": 1000, "end_ms": 2000, "text": "A"},
            {"start_ms": 16000, "end_ms": 17000, "text": "B"}])

    def test_join_recovery_requires_valid_raw_cues_and_evidence_of_a_missing_lf(self):
        first = b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nA"
        second = b"WEBVTT\n\n00:00:06.000 --> 00:00:07.000\nB\n\n"
        native = first + b"\n" + second.split(b"\n\n", 1)[1]
        manifest = "#EXTM3U\n#EXTINF:5,\na.vtt\n#EXTINF:5,\nb.vtt\n#EXT-X-ENDLIST\n"
        self.prepare_hls([first, second], native, manifest)
        for left, right, merged in [(first + b"\n", second, native), (first, native, native),
                                    (first, b"WEBVTT\n\n", native),
                                    (first, second, b"garbage"), (first, second, first + b" &lt;"),
                                    (first, second, native + b"BAD\n"), (first, second, first + b"\nX --> Y\nB"),
                                    (first, second, first + b"\n00:81.000 --> 00:88.000\nB"),
                                    (first, second, native.replace(b"07.000", b"08.000")),
                                    (first, second, native.replace(b"\nB", b"\nC"))]:
            with self.subTest(left=left, right=right, merged=merged):
                for name, content in [("", merged), (".part-Frag1", left), (".part-Frag2", right)]:
                    (self.directory / ("source.fr.vtt" + name)).write_bytes(content)
                with mock.patch.object(SUBS, "ffmpeg_capability", return_value=False), \
                        self.assertRaises(SUBS.SubtitleError):
                    SUBS.build_reference(self.plan, self.expected, self.directory)
                self.assertFalse((self.directory / "prepared.fr.srt").exists())

    def test_native_merge_cannot_hide_a_later_style_declaration(self):
        first = b"WEBVTT\n\n00:01.000 --> 00:02.000\n<c.other.speaker>A</c>\n\n"
        cue = b"00:06.000 --> 00:07.000\nB\n\n"
        second = b"WEBVTT\n\nSTYLE\n::cue(.speaker) { color: lime; }\n\n" + cue
        self.prepare_hls([first, second], first + cue, "#EXTM3U\n#EXTINF:5,\na.vtt\n#EXTINF:5,\nb.vtt\n#EXT-X-ENDLIST\n")
        with self.assertRaisesRegex(SUBS.SubtitleError, "active STYLE"):
            SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("empty"))
        self.assertFalse((self.directory / "prepared.fr.srt").exists())

    def test_native_order_clock_and_multiplicity(self):
        x = b"00:00:01.000 --> 00:00:02.000\nX\n\n"
        y = b"00:00:03.000 --> 00:00:04.000\nY\n\n"
        ordinary = [{"start_ms": 1000, "end_ms": 2000, "text": "X"},
                    {"start_ms": 3000, "end_ms": 4000, "text": "Y"}]
        repeated = [{"start_ms": 1001, "end_ms": 2001, "text": "X"},
                    {"start_ms": 1001, "end_ms": 2001, "text": "X"},
                    {"start_ms": 3001, "end_ms": 4001, "text": "Y"}]

        def convert(_binary, source, output, *, copy_srt=False):
            SUBS.write_private_bytes(output, source.read_bytes() if copy_srt else (x + y).replace(b".", b","))
            return True

        for ticks, native, exact in (
            (45, y + x + x, True), (68, y + x + x, True),
            (45, x + y, False), (45, x * 3 + y, False),
            (45, x * 2 + y.replace(b"03.000", b"03.001"), False),
            (0, x + y, True), (0, x, False),
        ):
            with (self.subTest(ticks=ticks, native=native), tempfile.TemporaryDirectory(dir=self.directory) as tmp,
                  mock.patch.object(self, "directory", Path(tmp)),
                  mock.patch.object(SUBS, "ffmpeg_capability", return_value=True),
                  mock.patch.object(SUBS, "ffmpeg_convert", side_effect=convert) as run):
                header = f"WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:{ticks}\n\n".encode()
                SUBS.write_private_bytes(self.directory / "source.fr.vtt", b"")
                self.prepare_hls([header + (x * 2 if ticks else x) + y], header + native,
                                 "#EXTM3U\n#EXTINF:5,\na.vtt\n#EXT-X-ENDLIST\n")
                track = SUBS.build_reference(self.plan, self.expected, self.directory)["tracks"][0]
                self.assertIs(track["native_cues_exact"], exact)
                self.assertEqual(track["conversion"], "ffmpeg-validated" if exact and not ticks else "controlled-srt")
                self.assertEqual(track["cues"], repeated if ticks else ordinary)
                prepared = Path(track["path"]).read_bytes()
                self.assertEqual(SUBS.parse_srt(prepared), track["cues"])
                if exact and not ticks:
                    self.assertEqual(prepared, (self.directory / "candidate.fr.srt").read_bytes())
                if ticks or exact:
                    run.assert_called_once()
                    self.assertIs(run.call_args.kwargs.get("copy_srt", False), bool(ticks))
                else:
                    run.assert_not_called()

    def test_native_first_map_is_applied_exactly_once(self):
        first = mapped_vtt("00:00:00.000", 450000, "00:00:01.080", "00:00:02.001", "first")
        second = mapped_vtt("00:00:00.000", 1350000, "00:00:01.080", "00:00:02.001", "second")
        native = first + b"\n00:00:11.080 --> 00:00:12.001\nsecond\n"
        self.prepare_hls([first, second], native, "#EXTM3U\n#EXTINF:10,\na.vtt\n#EXTINF:10,\nb.vtt\n#EXT-X-ENDLIST\n")
        reference = SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("empty"))
        track = reference["tracks"][0]
        self.assertTrue(track["native_cues_exact"])
        self.assertEqual([cue["start_ms"] for cue in track["cues"]], [6080, 16080])

    def test_native_hinge_does_not_destroy_distinct_raw_cues(self):
        first = mapped_vtt("00:00:00.000", 0, "00:00:01.000", "00:00:02.000", "repeat")
        second = mapped_vtt("00:00:00.000", 0, "00:00:02.000", "00:00:03.000", "repeat")
        native = mapped_vtt("00:00:00.000", 0, "00:00:01.000", "00:00:03.000", "repeat")
        self.prepare_hls([first, second], native, "#EXTM3U\n#EXTINF:2,\na.vtt\n#EXTINF:2,\nb.vtt\n#EXT-X-ENDLIST\n")
        reference = SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=self.fake_ffmpeg("empty"))
        track = reference["tracks"][0]
        self.assertFalse(track["native_cues_exact"])
        expected = [
            {"start_ms": 1000, "end_ms": 2000, "text": "repeat"},
            {"start_ms": 2000, "end_ms": 3000, "text": "repeat"},
        ]
        self.assertTrue(track["cues"] == expected, "The raw reference lost a subtitle interval")
        prepared = SUBS.parse_srt(Path(track["path"]).read_bytes())
        self.assertTrue(prepared == expected, "The prepared SRT lost a subtitle interval")

    def test_extra_fragment_is_rejected_before_parsing_the_native_merge(self):
        cue = b"WEBVTT\n\n00:01.000 --> 00:02.000\nA\n"
        self.prepare_hls([cue, cue], b"invalid", "#EXTM3U\n#EXTINF:2,\na.vtt\n#EXT-X-ENDLIST\n")
        with mock.patch.object(SUBS, "ffmpeg_capability", return_value=False), \
                self.assertRaisesRegex(SUBS.SubtitleError, "Preserved subtitle fragments differ from the frozen playlist"):
            SUBS.build_reference(self.plan, self.expected, self.directory)
        self.assertFalse((self.directory / "prepared.fr.srt").exists())

    def test_fragment_inventory_requires_a_complete_count(self):
        cue = b"WEBVTT\n\n00:01.000 --> 00:02.000\nA\n"
        self.prepare_hls([cue], cue, "#EXTM3U\n#EXTINF:2,\na.vtt\n#EXT-X-ENDLIST\n")
        fragment = self.directory / "source.fr.vtt.part-Frag1"
        extra = fragment.with_name(fragment.name + ".part")
        SUBS.write_private_bytes(extra, cue)

        def interrupted():
            yield fragment
            yield extra
            raise OSError(errno.EIO, "inventory interrupted")

        mismatch = "Preserved subtitle fragments differ from the frozen playlist"
        with mock.patch.object(SUBS, "ffmpeg_capability", return_value=False):
            with self.assertRaisesRegex(SUBS.SubtitleError, mismatch):
                SUBS.build_reference(self.plan, self.expected, self.directory)
            with mock.patch.object(Path, "glob", return_value=iter(())), self.assertRaisesRegex(SUBS.SubtitleError, mismatch):
                SUBS.build_reference(self.plan, self.expected, self.directory)
            with mock.patch.object(Path, "glob", return_value=interrupted()), self.assertRaises(OSError) as caught:
                SUBS.build_reference(self.plan, self.expected, self.directory)
            self.assertEqual(caught.exception.errno, errno.EIO)
        self.assertFalse((self.directory / "prepared.fr.srt").exists())

    def test_missing_raw_fragment_rejects_partial_source(self):
        first = mapped_vtt("00:00:00.000", 0, "00:00:01.000", "00:00:02.000")
        self.prepare_hls([first], first, "#EXTM3U\n#EXTINF:2,\na.vtt\n#EXTINF:2,\nb.vtt\n#EXT-X-ENDLIST\n")
        missing = self.directory / "source.fr.vtt.part-Frag2"
        ffmpeg = self.fake_ffmpeg("empty")
        fixture = self.directory.stat()
        failed_parents = set()
        parent_errors = []
        original_open = os.open

        def observe_open(path, flags, *args, dir_fd=None):
            try:
                return original_open(path, flags, *args, dir_fd=dir_fd)
            except FileNotFoundError as error:
                target = Path(os.fsdecode(path))
                if target.name == missing.name and error.errno == errno.ENOENT:
                    try:
                        parent = os.stat(target.parent, dir_fd=dir_fd)
                    except OSError as inspection:
                        parent_errors.append(inspection.errno)
                    else:
                        failed_parents.add((parent.st_dev, parent.st_ino))
                raise

        with (mock.patch.object(SUBS, "read_private_bytes", wraps=SUBS.read_private_bytes) as reader,
              mock.patch.object(os, "open", observe_open)):
            with self.assertRaises(FileNotFoundError) as refused:
                SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=ffmpeg)
        reader.assert_any_call(missing)
        self.assertEqual(refused.exception.errno, errno.ENOENT)
        reported = Path(os.fsdecode(refused.exception.filename))
        self.assertEqual(reported.name, missing.name)
        if reported != Path(missing.name):
            self.assertTrue(reported.is_absolute() and os.path.samestat(fixture, reported.parent.stat()))
        self.assertEqual(parent_errors, [], "Could not identify the missing fragment's directory")
        self.assertEqual(failed_parents, {(fixture.st_dev, fixture.st_ino)})
        self.assertTrue(os.path.samestat(fixture, self.directory.stat(follow_symlinks=False)))
        self.assertNotIn("prepared.fr.srt", os.listdir(self.directory))

    @mock.patch.object(SUBS, "ffmpeg_capability", return_value=False)
    def test_total_limit_precedes_invalid_webvtt(self, _capability):
        def check(total):
            for limit, error in ((total - 1, "Original subtitle evidence exceeds the total byte limit"),
                                 (total, "Source is not a WebVTT file")):
                with self.subTest(total=total, limit=limit), mock.patch.object(SUBS, "MAX_TOTAL", limit):
                    with self.assertRaisesRegex(SUBS.SubtitleError, f"^{error}$"):
                        SUBS.build_reference(self.plan, self.expected, self.directory)

        invalid = b"garbage"
        (self.directory / "source.fr.vtt").write_bytes(invalid)
        check(len(invalid))
        self.prepare_hls([VTT, invalid], VTT, "#EXTM3U\n#EXTINF:5,\na.vtt\n#EXTINF:5,\nb.vtt\n#EXT-X-ENDLIST\n")
        check(2 * len(VTT) + len(invalid))

    def test_total_limit_carries_between_tracks(self):
        plan, expected = sample_plan(extra_subtitle=True)
        first, second = (track["id"] for track in expected["subtitles"])
        pair = self.directory / "pair"
        pair.mkdir(mode=0o700)
        invalid = b"garbage"
        SUBS.write_private_bytes(pair / f"source.{first}.vtt", VTT)
        SUBS.write_private_bytes(pair / f"source.{second}.vtt", invalid)
        with (mock.patch.object(SUBS, "ffmpeg_capability", return_value=False),
              mock.patch.object(SUBS, "MAX_TOTAL", len(VTT) + len(invalid) - 1),
              self.assertRaisesRegex(SUBS.SubtitleError, "^Original subtitle evidence exceeds the total byte limit$")):
            SUBS.build_reference(plan, expected, pair)
        self.assertTrue((pair / f"prepared.{first}.srt").is_file())
        self.assertFalse((pair / f"prepared.{second}.srt").exists())

    def test_aggregate_byte_limit_is_checked_before_parsing_next_fragment(self):
        first = mapped_vtt("00:00:00.000", 0, "00:00:01.000", "00:00:02.000")
        self.prepare_hls([first, first], first, "#EXTM3U\n#EXTINF:2,\na.vtt\n#EXTINF:2,\nb.vtt\n#EXT-X-ENDLIST\n")
        fake = self.fake_ffmpeg("empty")
        real_reader = SUBS.read_private_bytes
        with mock.patch.object(SUBS, "MAX_TOTAL", len(first) + 1), mock.patch.object(SUBS, "read_private_bytes", wraps=real_reader) as reader:
            with self.assertRaisesRegex(SUBS.SubtitleError, "total byte limit"):
                SUBS.build_reference(self.plan, self.expected, self.directory, ffmpeg=fake)
            self.assertFalse(any(str(call.args[0]).endswith("Frag2") for call in reader.call_args_list))

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is unavailable; synthetic parser/fallback tests remain active")
    def test_actual_ffmpeg_capability_and_srt_mkv_roundtrip(self):
        reference = SUBS.build_reference(self.plan, self.expected, self.directory)
        track = reference["tracks"][0]
        mkv, extracted = self.directory / "subtitles.mkv", self.directory / "extracted.srt"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=16x16:r=1:d=1", "-i", track["path"],
                        "-map", "0:v:0", "-map", "1:s:0", "-c:v", "ffv1", "-c:s", "srt", "-copyts", "-avoid_negative_ts", "disabled", str(mkv)], check=True, timeout=30)
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(mkv), "-map", "0:s:0", "-c:s", "srt", str(extracted)], check=True, timeout=30)
        self.assertEqual(SUBS.parse_srt(extracted.read_bytes()), track["cues"])
        self.assertEqual(track["cues"][0]["start_ms"], 46080)


if __name__ == "__main__":
    unittest.main()
