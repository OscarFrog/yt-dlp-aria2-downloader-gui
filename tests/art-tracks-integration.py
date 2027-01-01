# SPDX-License-Identifier: MIT
"""Test ARTE catalogue policy for yt-dlp-aria2-downloader-gui.

Repository path: tests/art-tracks-integration.py

Raw synthetic manifests preserve the observed extractor ambiguities: Japanese
audio under a French global label, mixed de-forced subtitles, and a Japanese
alias on a second origin. No external network or media tools are needed.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import http.client
import errno
import fcntl
import contextlib
import importlib.util
import io
import itertools
import json
import os
import runpy
import stat
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock
import urllib.request
import urllib.response
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "src"
SPEC = importlib.util.spec_from_file_location("art_tracks", ROOT / "private-art-tracks.py")
ARTE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ARTE)
MASTER = "https://first.example.invalid/program/master.m3u8"
BASE = "https://first.example.invalid/program/"
OTHER = "https://second.example.invalid/program/"


def raw_fixture():
    """Return extractor data and unnormalized HLS evidence, including exclusions."""
    video = {"format_id": "VF-STF-1080", "vcodec": "avc1.640028", "acodec": "none",
             "height": 1080, "width": 1920, "ext": "mp4", "protocol": "m3u8_native",
             "url": BASE + "video.m3u8", "manifest_url": MASTER}
    low_video = dict(video, format_id="VF-STF-720", height=720, url=BASE + "video720.m3u8")
    alternative_video = dict(video, format_id="VF-STF-1080-hevc", vcodec="hvc1", url=BASE + "video-hevc.m3u8")
    formats = [low_video, alternative_video, video]
    lines = ["#EXTM3U"]
    for lang, name, code in (("de", "allemand", "va-deu"), ("ja", "japonais (VO)", "vo-jpn"), ("fr", "français", "vf-fra")):
        identifier = "VF-STF-audio_0-" + name.replace(" ", "_").replace("(", "_").replace(")", "_")
        formats.append({"format_id": identifier, "format_note": "Français [VF]", "language": lang,
                        "vcodec": "none", "acodec": "aac", "ext": "mp4", "protocol": "m3u8_native",
                        "url": BASE + "audio-" + lang + ".m3u8", "manifest_url": MASTER})
        lines.append(f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio_0",LANGUAGE="{lang}",NAME="{name}",CHARACTERISTICS="tv.arte.audio.version.{code}",URI="audio-{lang}.m3u8"')
    subtitles = {}
    definitions = [
        ("fr-forced", "fr", "français (forcé)", "YES", "tv.arte.subtitle.version.vf-fra,tv.arte.subtitle.mandatory", "film_st_VF-FRA_id.m3u8"),
        ("fr", "fr", "français", "NO", "tv.arte.subtitle.version.vo-fra,public.accessibility.transcribes-spoken-dialog", "film_st_VO-FRA_id.m3u8"),
        ("de-forced", "de", "allemand (forcé)", "YES", "tv.arte.subtitle.version.va-all,tv.arte.subtitle.mandatory", "film_st_VA-ALL_id.m3u8"),
        ("de", "de", "allemand", "NO", "tv.arte.subtitle.version.vo-all,public.accessibility.transcribes-spoken-dialog", "film_st_VO-ALL_id.m3u8"),
        ("de-forced", "de", "allemand (sourds et malentendants)", "NO", "tv.arte.subtitle.version.va-mal,public.accessibility.transcribes-spoken-dialog,public.accessibility.describes-music-and-sound", "film_st_VA-MAL_id.m3u8"),
        ("ja", "ja", "VO (Forced)", "YES", "tv.arte.subtitle.version.vo-fra,tv.arte.subtitle.mandatory", OTHER + "film_st_VO-FRA_id.m3u8"),
    ]
    resources = {}
    for key, lang, name, forced, characteristics, uri in definitions:
        url = uri if uri.startswith("https:") else BASE + uri
        subtitles.setdefault(key, []).append({"url": url, "ext": "vtt", "protocol": "m3u8_native"})
        lines.append(f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subtitle_0",LANGUAGE="{lang}",NAME="{name}",FORCED={forced},CHARACTERISTICS="{characteristics}",URI="{uri}"')
        resources[url] = b"#EXTM3U\n#EXT-X-TARGETDURATION:18\n#EXTINF:18,\ntext.vtt\n#EXT-X-ENDLIST\n"
    resources[BASE + "text.vtt"] = resources[OTHER + "text.vtt"] = b"WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nOrdinary French dialogue\n"
    resources[MASTER] = ("\n".join(lines) + "\n").encode()
    plan = {"id": "synthetic-ring", "extractor_key": "ArteTV", "extractor": "arte:tv", "title": "Synthetic Ring",
            "duration": 18, "mainQuality": "720p", "formats": formats, "subtitles": subtitles,
            "requested_downloads": [{"requested_formats": [video, formats[-1]], "format_id": video["format_id"] + "+" + formats[-1]["format_id"],
                                     "filename": "/tmp/synthetic-ring.mkv", "ext": "mkv"}]}
    return plan, resources


class FakeFetch:
    def __init__(self, resources):
        self.resources = resources
        self.calls = []

    def __call__(self, url, _headers, limit):
        self.calls.append(url)
        if url not in self.resources:
            raise ARTE.ArteError("ARTE rendition is unavailable during analysis; retry or select again")
        value = self.resources[url]
        if len(value) > limit:
            raise ARTE.ArteError("ARTE metadata is too large")
        return value


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.plan, self.resources = raw_fixture()
        self.fetch = FakeFetch(self.resources)

    def catalogue(self):
        return ARTE.build_catalogue(self.plan, self.fetch)

    def apply(self, catalogue, selection):
        return ARTE.apply_selection(self.plan, catalogue, selection, fetch=self.fetch)

    def test_master_header_must_be_a_complete_first_line(self):
        self.plan["formats"][1]["manifest_url"] = MASTER + "?unavailable"
        master = self.resources[MASTER]
        for header, first_separator in ((b"#EXTM3U-suffix", b"\n"), (b"#EXTM3U:x", b"\n"),
                                        (b"#EXTM3U ", b"\n"), (b"#EXTM3U", b"\r")):
            with self.subTest(header=header, first_separator=first_separator):
                self.resources[MASTER] = header + first_separator + master.split(b"\n", 1)[1]
                fetch = FakeFetch(self.resources)
                with self.assertRaisesRegex(ARTE.ArteError, "^Source is not a bounded HLS manifest$"):
                    ARTE.build_catalogue(self.plan, fetch)
                self.assertEqual(fetch.calls, [MASTER])

    def test_master_rejects_malformed_quoted_uris(self):
        master = self.resources[MASTER]
        self.assertEqual(ARTE.attributes('URI="a,b",TYPE=AUDIO'), {"URI": "a,b", "TYPE": "AUDIO"})
        ordinary = b'URI="audio-fr.m3u8"'
        self.assertEqual(master.count(ordinary), 1)
        for malformed in (b'""audio-fr.m3u8""', b'"audio-fr.m3u8', b'audio-fr.m3u8"', b'"a"b"'):
            with self.subTest(malformed=malformed):
                self.resources[MASTER] = master.replace(ordinary, b'URI=' + malformed)
                fetch = FakeFetch(self.resources)
                with self.assertRaisesRegex(ARTE.ArteError, "^Rendition attributes are malformed$"):
                    ARTE.build_catalogue(self.plan, fetch)
                self.assertEqual(fetch.calls, [MASTER])

    def test_master_comments_remain_on_their_hls_line(self):
        master = self.resources[MASTER]
        for terminator in (b"\n", b"\r\n"):
            for separator in ("\u2028", "\u2029"):
                with self.subTest(terminator=terminator, separator=separator):
                    comment = f"# commentaire{separator}#EXT-X-MEDIA:ordinary prose".encode("utf-8")
                    self.resources[MASTER] = master.replace(b"\n", terminator) + comment + terminator
                    fetch = FakeFetch(self.resources)
                    catalogue = ARTE.build_catalogue(self.plan, fetch)
                    selection = ARTE.choose(catalogue, "original-fr")
                    self.assertEqual((selection["audio"], selection["subtitles"]), (["ja"], ["fr"]))
                    self.assertEqual(fetch.calls, [MASTER])

    def test_hls_text_counts_only_physical_hls_lines(self):
        with self.assertRaisesRegex(ARTE.ArteError, "^Source is not a bounded HLS manifest$"):
            ARTE.hls_text(b"#EXTM3U\n# one\r# two")
        for end in ("", "\n"):
            with self.subTest(end=end):
                last = "# commentaire\u2028suite"
                limit = "#EXTM3U\n" + "#\r\n" * 32766 + last
                self.assertEqual(ARTE.hls_text((limit + end).encode("utf-8")), limit + end)
                with self.assertRaisesRegex(ARTE.ArteError, "^Source is not a bounded HLS manifest$"):
                    ARTE.hls_text((limit + "\n#" + end).encode("utf-8"))

    def test_nontext_video_format_id_is_refused_before_assembly(self):
        video = self.plan["requested_downloads"][0]["requested_formats"][0]
        for value in (17, True, None):
            with self.subTest(value=value):
                video["format_id"] = value
                catalogue = self.catalogue()
                with self.assertRaisesRegex(ARTE.ArteError, "Video format identifier"):
                    self.apply(catalogue, ARTE.choose(catalogue))

    def test_selected_format_ids_must_differ_even_with_distinct_extensions(self):
        """The selection uses identifiers alone, regardless of component file names."""
        video = self.plan["requested_downloads"][0]["requested_formats"][0]
        audio = next(item for item in self.plan["formats"] if item.get("language") == "ja")
        audio.update(format_id=video["format_id"], ext="m4a")
        catalogue = self.catalogue()
        choice = ARTE.choose(catalogue, audio_mode="custom", audios=["ja"], subtitle_mode="none")
        reason = r"^Selected formats do not have distinct identifiers\Z"
        with self.assertRaisesRegex(ARTE.ArteError, reason):
            self.apply(catalogue, choice)

    def coherent_alias_catalogue(self):
        # This separate synthetic case has reliable Japanese metadata. A
        # shared path on another host must still be proved by content.
        lines = self.resources[MASTER].decode().splitlines()
        lines = [line.replace("subtitle.version.vo-fra", "subtitle.version.vo-jpn") if OTHER in line else line for line in lines]
        self.resources[MASTER] = ("\n".join(lines) + "\n").encode()
        return self.catalogue()

    def test_raw_fixture_retains_extractor_ambiguities(self):
        self.assertEqual(len(self.plan["subtitles"]["de-forced"]), 2)
        self.assertIn("ja", self.plan["subtitles"])
        japanese = next(item for item in self.plan["formats"] if item.get("language") == "ja")
        self.assertEqual(japanese["format_note"], "Français [VF]")

    def test_ring_original_french_full(self):
        catalogue = self.catalogue()
        choice = ARTE.choose(catalogue, "original-fr")
        self.assertEqual(choice["audio"], ["ja"])
        self.assertEqual(choice["subtitles"], ["fr"])
        self.assertEqual(choice["default_audio"], "ja")
        self.assertEqual(choice["default_subtitle"], "fr")

    def test_automatic_original_audio_and_french_full(self):
        choice = ARTE.choose(self.catalogue())
        self.assertEqual(choice["version"], 2)
        self.assertEqual((choice["audio_mode"], choice["subtitle_mode"]), ("auto", "auto"))
        self.assertEqual((choice["audio"], choice["subtitles"]), (["ja"], ["fr"]))
        self.assertEqual(choice["messages"], [])

    def test_regional_full_french_is_shared_by_preset_and_automatic_selection(self):
        catalogue = self.catalogue()
        full = next(item for item in catalogue["subtitles"] if item["id"] == "fr")
        full.update(language="fr-ca", id="regional")
        for preset in (None, "original-fr"):
            with self.subTest(preset=preset):
                choice = ARTE.choose(catalogue, preset)
                self.assertEqual(choice["subtitles"], ["regional"])
                self.assertEqual(choice["default_subtitle"], "regional")
        catalogue["subtitles"].append(dict(full, language="fr", id="other"))
        choice = ARTE.choose(catalogue)
        self.assertEqual(choice["subtitles"], [])
        self.assertIn("french_full_ambiguous", choice["messages"])
        with self.assertRaisesRegex(ARTE.ArteError, "^Original audio and full French subtitles are unavailable or ambiguous"):
            ARTE.choose(catalogue, "original-fr")

    def test_automatic_french_original_needs_no_subtitles(self):
        catalogue = self.catalogue()
        for item in catalogue["audio"]:
            item["original"] = item["language"] == "fr"
        choice = ARTE.choose(catalogue)
        self.assertEqual((choice["audio"], choice["subtitles"]), (["fr"], []))
        self.assertIsNone(choice["default_subtitle"])

    def test_regional_french_original_also_needs_no_subtitles(self):
        catalogue = self.catalogue()
        for item in catalogue["audio"]:
            item["original"] = item["language"] == "fr"
            if item["original"]:
                item["language"] = "fr-ca"
        choice = ARTE.choose(catalogue)
        self.assertEqual((choice["audio"], choice["subtitles"]), (["fr"], []))

    def choose_audio_with_language_evidence(self, extracted, declared):
        plan, resources = raw_fixture()
        source = next(item for item in plan["formats"] if item.get("language") == "fr")
        source["language"] = extracted
        marker = ('TYPE=AUDIO,GROUP-ID="audio_0",LANGUAGE="fr",NAME="français",'
                  'CHARACTERISTICS="tv.arte.audio.version.vf-fra"').encode()
        self.assertEqual(resources[MASTER].count(marker), 1)
        resources[MASTER] = resources[MASTER].replace(
            marker, b'TYPE=AUDIO,GROUP-ID="audio_0",LANGUAGE="' + declared.encode() + b'",NAME="Fixture language"')
        fetch = FakeFetch(resources)
        catalogue = ARTE.build_catalogue(plan, fetch)
        selected = next(item for item in catalogue["_private"]["audio"].values()
                        if item["source"]["format_id"] == source["format_id"])
        choice = ARTE.choose(ARTE.public_catalogue(catalogue), audio_mode="custom",
                             audios=[selected["id"]], subtitle_mode="auto")
        self.assertEqual(choice["default_audio"], selected["id"])
        self.assertEqual(fetch.calls, [MASTER])
        return selected, choice

    def test_regional_aliases_agree_on_the_primary_language(self):
        for raw, canonical in (("FRA_ca", "fr-ca"), ("fre-CA", "fr-ca"), ("fra", "fr"),
                               ("deu-AT", "de-at"), ("spa-419", "es-419"), ("ast-ES", "ast-es")):
            with self.subTest(raw=raw):
                self.assertEqual(ARTE.language(raw), canonical)
                self.assertEqual(ARTE.language(canonical), canonical)
        for raw in ("fra-", "fra--CA", "fra-C", "fra-CA-part", "zh-Han1-CN",
                    "zh-Hans-C", "zh-Hans-CHN", "zh-Hans-CN-extra", "fr-CA-fr"):
            with self.subTest(raw=raw), self.assertRaisesRegex(ARTE.ArteError, "^Track language is invalid$"):
                ARTE.language(raw)

        for extracted, declared, language, subtitles in (
                ("FRA_ca", "fre-CA", "fr-ca", []), ("fra-CA", "fr-CA", "fr-ca", []),
                ("ZHO_Hans_CN", "chi-Hans-CN", "zh-hans-cn", ["fr"]),
                ("chi-Hant-419", "zh-Hant-419", "zh-hant-419", ["fr"]),
                ("deu-AT", "de-AT", "de-at", ["fr"])):
            with self.subTest(extracted=extracted, declared=declared):
                selected, choice = self.choose_audio_with_language_evidence(extracted, declared)
                self.assertEqual(selected["language"], language)
                self.assertIs(selected["language_reliable"], True)
                self.assertEqual(choice["subtitles"], subtitles)
                self.assertEqual(choice["messages"], [])

    def test_script_and_region_are_independent_of_subtitle_roles(self):
        for index, key in enumerate(("zh-Hans-CN", "zh-Hans-CN-forced", "zh-Hant-TW", "zh-Hant-TW-acc")):
            self.plan["subtitles"][key] = [{"url": BASE + f"local-{index}.vtt", "ext": "vtt"}]
        catalogue = self.catalogue()
        selected = ARTE.choose(ARTE.public_catalogue(catalogue), "all")
        self.assertEqual(set(selected["subtitles"]), {
            "fr", "fr-forced", "de", "de-forced", "zh-hans-cn", "zh-hans-cn-forced", "zh-hant-tw"})
        self.assertIn({"kind": "subtitle", "id": "zh-hant-tw-acc", "role": "hearing_impaired"},
                      catalogue["_private"]["excluded"])
        self.assertEqual(self.fetch.calls, [MASTER])

    def test_script_only_keys_and_adapted_siblings_stay_distinct(self):
        for evidence in ({"url": BASE + "zh-Hans-acc.vtt"},
                         {"url": BASE + "zh_Hant_MAL.vtt"},
                         {"url": BASE + "alternate.vtt", "name": "zh-Hans-acc"}):
            with self.subTest(evidence=evidence):
                plan, resources = raw_fixture()
                plan["subtitles"].update({
                    "zh-Hans": [{"url": BASE + "zh-Hans.vtt", "ext": "vtt"}],
                    "zh_Hant_FORCED": [{"url": BASE + "ordinary.vtt", "ext": "vtt"}],
                    "zh": [{"ext": "vtt", **evidence}, {"url": BASE + "translation.vtt", "ext": "vtt"}],
                })
                catalogue = ARTE.build_catalogue(plan, FakeFetch(resources))
                selected = ARTE.choose(ARTE.public_catalogue(catalogue), "all")
                self.assertEqual({k for k in selected["subtitles"] if k.startswith("zh")},
                                 {"zh", "zh-hans", "zh-hant-forced"})
                entries = catalogue["_private"]["subtitles"]
                self.assertEqual(entries["zh"]["source"]["url"], BASE + "translation.vtt")
                self.assertEqual(entries["zh-hant-forced"]["role"], "forced")
                self.assertIn({"kind": "subtitle", "id": "zh-acc", "role": "hearing_impaired"},
                              catalogue["_private"]["excluded"])
                self.assertNotIn(evidence["url"], json.dumps(entries))

        self.assertEqual(ARTE.key_language("fr-full"), "fr")
        self.assertEqual(ARTE.key_language("sr-Latn"), "sr-Latn")
        for path in ("/le-film-mal.vtt", "/en-full-acc.vtt", "/zh-Hans.vtt", "/sr-Latn.vtt"):
            with self.subTest(path=path):
                self.assertEqual(ARTE.role_of({"resource_path": path}, "subtitle"), ("full", False))

    def test_subtitle_language_checks_the_complete_code_before_comparing_bases(self):
        with self.assertRaisesRegex(ARTE.ArteError, r"^Track language is invalid\Z"):
            ARTE.subtitle_language_issue({"language": "fra-C"})
        for raw, declared, issue in (("FRA_ca", "fre-CA", None), ("fr-CA", "de-CA", "conflicting_language"),
                                     ("fr-CA", "und", None), ("und-latn", "fr", "unidentified_language")):
            with self.subTest(raw=raw, declared=declared):
                entry = {"language": raw, "evidence": {"language": declared}}
                self.assertEqual(ARTE.subtitle_language_issue(entry), issue)

    def test_spoken_language_aliases_preserve_automatic_subtitle_choice(self):
        families = (("nl", ("nld", "dut")), ("ru", ("rus",)), ("zh", ("chi",)),
                    ("tr", ("tur",)), ("uk", ("ukr",)), ("sv", ("swe",)),
                    ("da", ("dan",)), ("no", ("nor",)), ("fi", ("fin",)),
                    ("el", ("ell", "gre")), ("cs", ("ces", "cze")), ("hu", ("hun",)),
                    ("ro", ("ron", "rum")), ("he", ("heb",)), ("hi", ("hin",)),
                    ("fa", ("fas", "per")))
        for primary, aliases in families:
            for alias in aliases:
                with self.subTest(primary=primary, alias=alias):
                    self.assertEqual(ARTE.language(alias), primary)
                    for source, declared in ((primary, alias), (alias, primary)):
                        self.assertTrue(ARTE.audio_language_reliable(source, {"hls": {"LANGUAGE": declared}}))
                    self.assertIsNone(ARTE.subtitle_language_issue({"language": primary, "evidence": {"language": alias}}))
        for source_language, declared, reliable in (("nl", "nld", True), ("dut", "nl", True), ("nl", "de", False)):
            with self.subTest(source=source_language, declared=declared):
                selected, choice = self.choose_audio_with_language_evidence(source_language, declared)
                self.assertIs(selected["language_reliable"], reliable)
                self.assertEqual(choice["subtitles"], ["fr"] if reliable else [])
                self.assertEqual(choice["messages"], [] if reliable else ["audio_language_unknown"])

    def test_unknown_original_prefers_french_without_claiming_original(self):
        catalogue = self.catalogue()
        for item in catalogue["audio"]:
            item["original"] = False
            item["default"] = item["language"] == "de"
        choice = ARTE.choose(catalogue)
        self.assertEqual((choice["audio"], choice["subtitles"]), (["fr"], []))
        self.assertIn("original_audio_unknown", choice["messages"])
        self.assertFalse(next(item for item in catalogue["audio"] if item["id"] == "fr")["original"])

    def test_unknown_original_uses_explicit_default_without_french(self):
        catalogue = self.catalogue()
        catalogue["audio"] = [item for item in catalogue["audio"] if item["language"] != "fr"]
        for item in catalogue["audio"]:
            item["original"] = False
            item["default"] = item["language"] == "ja"
        self.assertEqual(ARTE.choose(catalogue)["audio"], ["ja"])
        catalogue["audio"].reverse()
        self.assertEqual(ARTE.choose(catalogue)["audio"], ["ja"])

    def test_hls_default_is_preserved_as_track_local_evidence(self):
        self.resources[MASTER] = self.resources[MASTER].replace(b'NAME="allemand",', b'NAME="allemand",DEFAULT=YES,')
        catalogue = self.catalogue()
        self.assertTrue(next(item for item in catalogue["audio"] if item["language"] == "de")["default"])
        self.assertFalse(next(item for item in catalogue["audio"] if item["language"] == "ja")["default"])

    def test_global_original_label_cannot_establish_track_origin(self):
        self.resources[MASTER] = self.resources[MASTER].replace(b'japonais (VO)', b'japonais').replace(b'audio.version.vo-jpn', b'audio.version.other-jpn')
        for item in self.plan["formats"]:
            item["format_note"] = "Version originale japonaise [VO]"
        choice = ARTE.choose(self.catalogue())
        self.assertEqual(choice["audio"], ["fr"])
        self.assertIn("original_audio_unknown", choice["messages"])

    def test_ambiguous_original_is_reported_and_deterministic(self):
        catalogue = self.catalogue()
        for item in catalogue["audio"]:
            item["original"] = item["language"] in ("ja", "de")
        first = ARTE.choose(catalogue)
        catalogue["audio"].reverse()
        second = ARTE.choose(catalogue)
        self.assertEqual(first, second)
        self.assertEqual(first["audio"], ["fr"])
        self.assertIn("original_audio_ambiguous", first["messages"])

    def test_only_selected_originals_can_override_the_requested_default(self):
        catalogue = self.catalogue()
        for item in catalogue["audio"]:
            item["original"] = item["language"] in ("ja", "de")
        for tracks, requested, expected in ((["de", "fr"], "fr", "de"),
                                            (["ja", "de", "fr"], "fr", "fr"),
                                            (["ja", "de", "fr"], "de", "de")):
            with self.subTest(tracks=tracks, requested=requested):
                choice = ARTE.choose(catalogue, audio_mode="custom", audios=tracks, default_audio=requested)
                self.assertEqual(choice["default_audio"], expected)

    def test_original_french_preset_refuses_ambiguous_audio(self):
        catalogue = self.catalogue()
        self.assertEqual(ARTE.choose(catalogue, "original-fr")["audio"], ["ja"])
        for item in catalogue["audio"]:
            item["original"] = item["language"] in ("ja", "de")
        with self.assertRaisesRegex(ARTE.ArteError, "^Original audio and full French subtitles are unavailable or ambiguous"):
            ARTE.choose(catalogue, "original-fr")

    def test_ambiguous_original_tie_break_ignores_display_order(self):
        formats = [
            {"format_id": lang, "vcodec": "none", "url": BASE + lang, "language": lang,
             "role": "main" if lang == "de" else "original", "default": False}
            for lang in ("de", "ja", "nl")
        ]
        for order in (formats, formats[::-1]):
            with self.subTest(first=order[0]["language"]):
                plan = {"extractor_key": "ArteTV", "formats": order}
                catalogue = ARTE.public_catalogue(ARTE.build_catalogue(plan, self.fetch))
                self.assertEqual([row["id"] for row in catalogue["audio"]], ["ja", "nl", "de"])
                proposal = ARTE.choose(catalogue)
                self.assertEqual(proposal["audio"], ["de"])
                self.assertIn("original_audio_ambiguous", proposal["messages"])
                ARTE.validate_selection(catalogue, proposal)
        self.assertEqual(self.fetch.calls, [])

    def test_automatic_translation_missing_never_uses_forced(self):
        catalogue = self.catalogue()
        catalogue["subtitles"] = [item for item in catalogue["subtitles"] if item["id"] != "fr"]
        choice = ARTE.choose(catalogue)
        self.assertEqual(choice["subtitles"], [])
        self.assertIn("french_full_unavailable", choice["messages"])

    def test_automatic_translation_ambiguity_is_reported(self):
        catalogue = self.catalogue()
        catalogue["subtitles"].append(dict(next(item for item in catalogue["subtitles"] if item["id"] == "fr"), id="fr-alt"))
        choice = ARTE.choose(catalogue)
        self.assertEqual(choice["subtitles"], [])
        self.assertIn("french_full_ambiguous", choice["messages"])

    def test_unknown_spoken_language_does_not_imply_foreign_translation(self):
        catalogue = self.catalogue()
        japanese = next(item for item in catalogue["audio"] if item["id"] == "ja")
        for lang, reliable in (("und", True), ("und-latn", True), ("fr", False)):
            with self.subTest(language=lang, reliable=reliable):
                japanese.update(language=lang, language_reliable=reliable)
                choice = ARTE.choose(catalogue)
                self.assertEqual(choice["audio"], ["ja"])
                self.assertEqual(choice["subtitles"], [])
                self.assertEqual(choice["messages"], ["audio_language_unknown"])

    def test_multiple_spoken_languages_do_not_imply_foreign_translation(self):
        catalogue = self.catalogue()
        next(item for item in catalogue["audio"] if item["id"] == "ja")["language"] = "mul"
        choice = ARTE.choose(catalogue)
        self.assertEqual(choice["audio"], ["ja"])
        self.assertEqual(choice["subtitles"], [])
        self.assertIn("audio_language_unknown", choice["messages"])

    def test_conflicting_spoken_language_metadata_disables_automatic_translation(self):
        self.resources[MASTER] = self.resources[MASTER].replace(b'LANGUAGE="ja",NAME="japonais (VO)"', b'LANGUAGE="en",NAME="japonais (VO)"')
        catalogue = self.catalogue()
        japanese = next(item for item in catalogue["audio"] if item["id"] == "ja")
        self.assertFalse(japanese["language_reliable"])
        self.assertEqual(ARTE.choose(catalogue)["subtitles"], [])
        self.assertIn("audio_language_unknown", ARTE.choose(catalogue)["messages"])

    def test_audio_change_keeps_retained_default_then_uses_stable_fallback(self):
        catalogue = self.catalogue()
        retained = ARTE.choose(catalogue, audio_mode="custom", audios=["fr", "de"], subtitle_mode="auto", default_audio="de")
        self.assertEqual(retained["default_audio"], "de")
        self.assertEqual(retained["subtitles"], ["fr"])
        removed = ARTE.choose(catalogue, audio_mode="custom", audios=["fr"], subtitle_mode="auto", default_audio="de")
        self.assertEqual(removed["default_audio"], "fr")
        self.assertEqual(removed["subtitles"], [])
        original = ARTE.choose(catalogue, audio_mode="custom", audios=["fr", "de", "ja"], subtitle_mode="auto", default_audio="de")
        self.assertEqual(original["default_audio"], "ja")
        self.assertEqual(original["subtitles"], ["fr"])

    def test_unknown_explicit_default_audio_is_not_replaced_by_original(self):
        catalogue = self.catalogue()
        for key in ("missing", "fr-comfort", "de-acc"):
            with self.subTest(key=key), self.assertRaisesRegex(ARTE.ArteError, "default audio is unavailable or excluded"):
                ARTE.choose(catalogue, audio_mode="custom", audios=["ja", "fr"], subtitle_mode="auto", default_audio=key)

    def test_audio_and_subtitle_modes_are_independent(self):
        catalogue = self.catalogue()
        all_audio = ARTE.choose(catalogue, audio_mode="all", subtitle_mode="none")
        self.assertEqual(set(all_audio["audio"]), {"ja", "fr", "de"})
        self.assertEqual(all_audio["default_audio"], "ja")
        self.assertEqual(all_audio["subtitles"], [])
        all_subtitles = ARTE.choose(catalogue, audio_mode="custom", audios=["fr"], subtitle_mode="all")
        self.assertEqual(all_subtitles["audio"], ["fr"])
        self.assertEqual(len(all_subtitles["subtitles"]), 4)
        _plan, expected, _options = self.apply(catalogue, all_subtitles)
        self.assertEqual(len(expected["subtitles"]), 4)

    def test_custom_choices_and_explicit_subtitle_default_are_preserved(self):
        catalogue = self.catalogue()
        choice = ARTE.choose(catalogue, audio_mode="custom", audios=["fr", "ja"], subtitle_mode="custom",
                             subtitles=["de-forced", "fr"], default_audio="fr", default_subtitle="de-forced")
        self.assertEqual(choice["audio"], ["fr", "ja"])
        self.assertEqual(choice["subtitles"], ["de-forced", "fr"])
        self.assertEqual(choice["default_audio"], "ja")
        self.assertEqual(choice["default_subtitle"], "de-forced")
        ARTE.validate_selection(catalogue, choice)

    def test_implicit_subtitle_default_uses_catalogue_then_request_order(self):
        catalogue = self.catalogue()
        for requested, default in ((["fr", "de"], "de"), (["fr-forced", "de-forced"], "fr-forced")):
            with self.subTest(requested=requested):
                choice = ARTE.choose(catalogue, subtitle_mode="custom", subtitles=requested)
                self.assertEqual(choice["default_subtitle"], default)

    def test_multiple_custom_audio_defaults_to_original_not_first_item(self):
        choice = ARTE.choose(self.catalogue(), audio_mode="custom", audios=["fr", "ja"], subtitle_mode="auto")
        self.assertEqual(choice["default_audio"], "ja")
        self.assertEqual(choice["subtitles"], ["fr"])

    def test_automatic_subtitles_follow_selected_audio_default(self):
        choice = ARTE.choose(self.catalogue(), audio_mode="custom", audios=["fr", "ja"], subtitle_mode="auto", default_audio="fr")
        self.assertEqual(choice["default_audio"], "ja")
        self.assertEqual(choice["subtitles"], ["fr"])

    def test_explicit_choices_cannot_be_discarded_by_independent_modes(self):
        with self.assertRaisesRegex(ARTE.ArteError, "require custom"):
            ARTE.choose(self.catalogue(), audio_mode="all", audios=["ja"], subtitle_mode="none")
        with self.assertRaisesRegex(ARTE.ArteError, "require custom"):
            ARTE.choose(self.catalogue(), subtitle_mode="none", subtitles=["de-acc"])

    def test_selection_v1_and_disabled_nonempty_selection_fail_closed(self):
        catalogue = self.catalogue()
        choice = ARTE.choose(catalogue)
        old = {key: value for key, value in choice.items() if key not in ("audio_mode", "subtitle_mode", "messages")}
        old["version"] = 1
        with self.assertRaisesRegex(ARTE.ArteError, "obsolete"):
            ARTE.validate_selection(catalogue, old)
        choice["subtitle_mode"] = "none"
        with self.assertRaisesRegex(ARTE.ArteError, "disabled subtitles"):
            ARTE.validate_selection(catalogue, choice)

    def test_inconsistent_intent_stops_before_subtitle_resolution(self):
        catalogue = self.catalogue()
        initial = ARTE.choose(catalogue)
        for changes in (
            {"audio_mode": "all"},
            {"subtitle_mode": "all"},
            {"audio": ["ja", "de"]},
            {"audio": ["de"], "default_audio": "de"},
            {"subtitles": ["fr-forced"], "default_subtitle": "fr-forced"},
            {"messages": ["original_audio_unknown"]},
        ):
            with self.subTest(changes=changes):
                fetch = FakeFetch(self.resources)
                with self.assertRaisesRegex(ARTE.ArteError, "selection modes"):
                    ARTE.apply_selection(self.plan, catalogue, dict(initial, **changes), fetch=fetch)
                self.assertEqual(fetch.calls, [])

    def test_ring_all_exact_admissible_inventory(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, "all")
        self.assertEqual(set(selection["audio"]), {"ja", "fr", "de"})
        self.assertEqual(set(selection["subtitles"]), {"fr", "fr-forced", "de", "de-forced"})
        self.assertNotIn("subtitle_aliases_pending", selection["messages"])
        selected, expected, _options = self.apply(catalogue, selection)
        self.assertEqual({item["id"] for item in expected["subtitles"]}, {"fr", "fr-forced", "de", "de-forced"})
        self.assertEqual(selected["arte_selection"]["requested_selection"], selection)
        self.assertEqual(selected["arte_selection"]["subtitle_aliases"], {})
        self.assertEqual(len(catalogue["_private"]["quarantined"]), 1)
        self.assertEqual(catalogue["_private"]["quarantined"][0]["quarantine_reason"], "conflicting_language")
        self.assertFalse(any(url.startswith(OTHER) for url in self.fetch.calls))
        ARTE.validate_plan_provenance(selected, expected)
        self.assertEqual(catalogue["_private"]["excluded"], [{"kind": "subtitle", "id": "de-acc", "role": "hearing_impaired"}])
        self.assertFalse(any("VA-MAL" in url for url in self.fetch.calls))

    def test_generic_dialogue_accessibility_is_not_sdh(self):
        catalogue = self.catalogue()
        self.assertIn("fr", [item["id"] for item in catalogue["subtitles"]])

    def test_full_and_forced_are_distinct(self):
        catalogue = self.catalogue()
        self.assertEqual({item["role"] for item in catalogue["subtitles"] if item["language"] == "fr"}, {"full", "forced"})

    def test_forced_metadata_without_an_hls_rendition(self):
        source = {"url": BASE + "translation.vtt", "ext": "vtt", "protocol": "https"}
        self.resources[MASTER] = b"\n".join(line for line in self.resources[MASTER].split(b"\n")
                                             if b"TYPE=SUBTITLES" not in line)
        for key, flag, role in (("fr-forced", None, "forced"), ("fr_forced", 1, "forced"),
                                ("fr", 1.0, "forced"), ("fr", "true", "forced"),
                                ("fr-forced", False, "full"), ("fr", "false", "full")):
            with self.subTest(key=key, flag=flag):
                self.plan["subtitles"] = {key: [dict(source, forced=flag)]}
                catalogue = self.catalogue()
                self.assertEqual([row["role"] for row in catalogue["subtitles"]], [role])
                selection = ARTE.choose(catalogue)
                self.assertEqual(selection["subtitles"], ["fr"] if role == "full" else [])
                selected, expected, _options = self.apply(catalogue, selection)
                ARTE.validate_plan_provenance(selected, expected)
        self.plan["subtitles"] = {"fr-forced": [dict(source, forced=None)],
                                  "fr": [dict(source, url=BASE + "full.vtt")]}
        self.assertEqual(ARTE.choose(self.catalogue())["subtitles"], ["fr"])

        # The full language tag and the forced suffix can generate the same key.
        self.plan["subtitles"] = {"fr": [dict(source, forced=True),
                                         dict(source, url=BASE + "full.vtt", language="fr-forced", forced=False)]}
        tracks = self.catalogue()["_private"]["subtitles"]
        self.assertEqual(len(tracks), 2)
        for key, item in tracks.items():
            self.assertEqual(key, "fr-forced-" + item["source_identity"][:10])
            self.assertNotIn("base", item)

    def test_numeric_accessibility_flags_exclude_only_the_marked_resources(self):
        original = next(row for row in self.plan["formats"] if row.get("language") == "ja")
        translation = self.plan["subtitles"]["fr"][0]
        for flag, exclude in ((0.0, False), (0.5, False), (1, True), (1.0, True)):
            with self.subTest(flag=flag):
                original["isAudioDescription"] = flag
                translation["metadata"] = {"hearing_impaired": flag}
                catalogue = self.catalogue()
                self.assertEqual({row["id"] for row in catalogue["audio"]},
                                 {"fr", "de"} if exclude else {"ja", "fr", "de"})
                ordinary = {"fr-forced", "de", "de-forced"}
                self.assertEqual({row["id"] for row in catalogue["subtitles"]},
                                 ordinary if exclude else ordinary | {"fr"})

    def test_missing_audio_fails_without_fallback(self):
        with self.assertRaisesRegex(ARTE.ArteError, "unavailable or excluded"):
            ARTE.choose(self.catalogue(), "custom", ["en"], ["fr"])

    def test_full_missing_does_not_use_forced(self):
        catalogue = self.catalogue()
        catalogue["subtitles"] = [item for item in catalogue["subtitles"] if item["id"] != "fr"]
        with self.assertRaisesRegex(ARTE.ArteError, "forced subtitles are not a replacement"):
            ARTE.choose(catalogue, "original-fr")

    def test_no_subtitles(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, "custom", ["ja"], [])
        selected, expected, options = self.apply(catalogue, selection)
        self.assertEqual(expected["subtitles"], [])
        self.assertEqual(selected["subtitles"], {})
        self.assertIn("--no-embed-subs", options["argv"])
        # Both argument streams must reach their consumer before CLI success.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, value in (("plan", selected), ("expected", expected), ("options", options)):
                ARTE.write_json(root / name, value)
            remux = [
                "-copyts", "-map", "0", "-c", "copy", "-avoid_negative_ts", "disabled",
                "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
                "-disposition:v:0", "default", "-metadata:s:a:0", "language=jpn",
                "-metadata:s:a:0", "title=" + expected["audio"][0]["title"], "-disposition:a:0", "default",
            ]
            cases = (
                ("private-art-tracks.py", ["options", "--options", root / "options"], options["argv"],
                 b"[TRACK_SELECTION] Unable to read or create private track state; analyse and select again.\n"),
                ("private-art-media.py", ["remux-arguments", "--expected", root / "expected", "--plan", root / "plan"],
                 ["argc=21", *remux], b"Error [MEDIA_VALIDATION]: Media validation could not read valid private data.\n"),
            )
            for helper, arguments, records, diagnostic in cases:
                cmd = [sys.executable, "-B", ROOT / helper, *arguments]
                env = dict(os.environ, PYTHONUNBUFFERED="0", PYTHONIOENCODING="utf-8")
                healthy = subprocess.run(cmd, capture_output=True, env=env, timeout=5)
                self.assertEqual((healthy.returncode, healthy.stderr), (0, b""))
                payload = ("\0".join(records) + "\0").encode("utf-8")
                self.assertEqual(healthy.stdout, payload)
                self.assertGreater(len(payload), 1)
                main = runpy.run_path(str(ROOT / helper))["main"]
                output = mock.Mock(spec=io.TextIOWrapper)
                output.fileno.return_value = 1
                prefix = payload.rindex(b"\0", 0, -1) + 1
                for stream, written in ((output, 1), (output, prefix), (None, None)):
                    errors = io.StringIO()
                    with (self.subTest(helper=helper, written=written),
                          mock.patch.object(sys, "argv", list(map(os.fspath, cmd[2:]))),
                          contextlib.redirect_stdout(stream), contextlib.redirect_stderr(errors),
                          mock.patch.object(os, "write", return_value=written) as writer):
                        previous = os.umask(0o077)
                        try:
                            self.assertEqual(main(), 65)
                        finally:
                            os.umask(previous)
                        if stream is None:
                            writer.assert_not_called()
                        else:
                            writer.assert_called_once_with(1, payload)
                        self.assertEqual(errors.getvalue().encode("utf-8"), diagnostic)
                with self.subTest(helper=helper, sink="full"), open("/dev/full", "wb", buffering=0) as sink:
                    failed = subprocess.run(cmd, stdout=sink, stderr=subprocess.PIPE, env=env, timeout=5)
                    self.assertEqual((failed.returncode, failed.stderr), (65, diagnostic))
                with self.subTest(helper=helper, sink="pipe"), contextlib.ExitStack() as stack:
                    reader, writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
                    stack.callback(os.close, reader)
                    stack.callback(os.close, writer)
                    capacity = fcntl.fcntl(writer, fcntl.F_GETPIPE_SZ)
                    filler = b"x" * capacity
                    self.assertGreater(capacity, 0)
                    self.assertEqual(os.write(writer, filler), capacity)
                    failed = subprocess.run(cmd, stdout=writer, stderr=subprocess.PIPE, timeout=5,
                                            env=dict(env, PYTHONUNBUFFERED="1"))
                    self.assertEqual(os.read(reader, capacity), filler)
                    self.assertEqual((failed.returncode, failed.stderr), (65, diagnostic))

    def test_explicit_excluded_selection_fails(self):
        with self.assertRaisesRegex(ARTE.ArteError, "excluded"):
            ARTE.choose(self.catalogue(), "custom", ["ja"], ["de-acc"])

    def test_preset_does_not_ignore_explicit_excluded_request(self):
        with self.assertRaisesRegex(ARTE.ArteError, "cannot be combined"):
            ARTE.choose(self.catalogue(), "all", [], ["de-acc"])

    def test_mal_fallback_also_applies_to_generic_hls_metadata(self):
        self.resources[MASTER] = self.resources[MASTER].replace(
            b'NAME="allemand (sourds et malentendants)"', b'NAME="allemand"').replace(
            b'CHARACTERISTICS="tv.arte.subtitle.version.va-mal,public.accessibility.transcribes-spoken-dialog,public.accessibility.describes-music-and-sound"',
            b'CHARACTERISTICS="public.accessibility.transcribes-spoken-dialog"')
        catalogue = self.catalogue()
        self.assertNotIn("de-acc", [item["id"] for item in catalogue["subtitles"]])
        _plan, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        self.assertEqual(len(expected["subtitles"]), 4)

    def test_subtitle_language_characteristic_edges(self):
        ordinary = b"public.accessibility.transcribes-spoken-dialog"
        french = b"tv.arte.subtitle.version.vo-fra"
        german = b"tv.arte.subtitle.version.vo-all"
        marker = french + b"," + ordinary
        cases = (
            (ordinary + b", " + german, []),
            (german + b" ," + ordinary, []),
            (b"  " + german + b"  ", []),
            (ordinary + b", " + french, ["fr"]),
            (b"x" + german, ["fr"]),
            (german + b"x", ["fr"]),
            (b"tv.arte.subtitle.version.vo -all", ["fr"]),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                plan, resources = raw_fixture()
                self.assertEqual(resources[MASTER].count(marker), 1)
                resources[MASTER] = resources[MASTER].replace(marker, value)
                fetch = FakeFetch(resources)
                catalogue = ARTE.build_catalogue(plan, fetch)
                choice = ARTE.choose(ARTE.public_catalogue(catalogue))
                selected, target, _ = ARTE.apply_selection(plan, catalogue, choice, fetch=fetch)
                ARTE.validate_plan_provenance(selected, target)
                self.assertEqual(choice["subtitles"], expected)
                self.assertEqual([row["id"] for row in target["subtitles"]], expected)
                self.assertEqual(BASE + "film_st_VO-FRA_id.m3u8" in fetch.calls, bool(expected))

    def test_alias_requires_content_proof(self):
        self.resources[OTHER + "text.vtt"] = b"WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nDifferent Japanese text\n"
        catalogue = self.coherent_alias_catalogue()
        self.assertIn("ja-forced", [item["id"] for item in catalogue["subtitles"]])
        self.assertEqual(len(catalogue["subtitles"]), 5)
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        self.assertEqual(len(expected["subtitles"]), 5)
        self.assertEqual(selected["arte_selection"]["subtitle_aliases"], {})
        self.assertEqual(next(item for item in expected["subtitles"] if item["id"] == "ja-forced")["language"], "ja")
        ARTE.validate_plan_provenance(selected, expected)

    def test_alias_order_does_not_replace_full_translation(self):
        manifest = self.resources[MASTER].decode().splitlines()
        alias = manifest.pop()
        manifest.insert(1, alias)
        self.resources[MASTER] = ("\n".join(manifest) + "\n").encode()
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        self.assertEqual({item["id"] for item in expected["subtitles"]}, {"fr", "fr-forced", "de", "de-forced"})
        self.assertEqual(selected["arte_selection"]["subtitle_aliases"], {})

    def test_exact_uri_alias_needs_no_subtitle_download(self):
        self.resources[MASTER] = self.resources[MASTER].replace(OTHER.encode(), BASE.encode())
        for suffix in ("", "#alias"):
            with self.subTest(suffix=suffix):
                self.plan["subtitles"]["ja"][0]["url"] = BASE + "film_st_VO-FRA_id.m3u8" + suffix
                self.fetch.calls.clear()
                catalogue = self.catalogue()
                expected = ["fr", "fr-forced", "de", "de-forced"]
                self.assertCountEqual([item["id"] for item in catalogue["subtitles"]], expected)
                self.assertCountEqual(ARTE.choose(catalogue, "all")["subtitles"], expected)
                self.assertEqual(ARTE.choose(catalogue)["subtitles"], ["fr"])
                self.assertEqual(self.fetch.calls, [MASTER])

    def test_catalogue_public_choices_have_reliable_languages_and_no_pending_notes(self):
        catalogue = self.catalogue()
        public = ARTE.public_catalogue(catalogue)
        payload = json.dumps(public)
        for forbidden in ("language_uncertain", "quarantined", "quarantine_reason", "possible_alias", "alias_group",
                          "conflicting language", "possible duplicate", "verification pending", "https:"):
            self.assertNotIn(forbidden, payload)
        self.assertEqual({item["id"] for item in public["subtitles"]}, {"fr", "fr-forced", "de", "de-forced"})
        self.assertEqual(self.fetch.calls, [MASTER])
        quarantined = catalogue["_private"]["quarantined"][0]
        self.assertEqual(quarantined["source"]["url"], self.plan["subtitles"]["ja"][0]["url"])
        self.assertNotIn("content_identity", quarantined)

    def test_unknown_subtitle_language_is_private_and_never_selected(self):
        self.plan["subtitles"]["und"] = [{"url": BASE + "unknown-language.m3u8", "ext": "vtt", "protocol": "m3u8_native"}]
        catalogue = self.catalogue()
        self.assertNotIn("und", [item["id"] for item in catalogue["subtitles"]])
        self.assertIn("unidentified_language", [item["quarantine_reason"] for item in catalogue["_private"]["quarantined"]])
        self.assertEqual(len(ARTE.choose(catalogue, "all")["subtitles"]), 4)
        self.assertEqual(self.fetch.calls, [MASTER])

    def test_unknown_subtitle_key_can_use_reliable_manifest_language(self):
        self.plan["subtitles"]["und"] = self.plan["subtitles"].pop("fr")
        catalogue = self.catalogue()
        self.assertIn("fr", [item["id"] for item in catalogue["subtitles"]])
        self.assertEqual(ARTE.choose(catalogue)["subtitles"], ["fr"])

        # A rendition can supply a source absent from the extractor inventory.
        original = self.plan["subtitles"].pop("und")[0]
        sources = self.catalogue()["_private"]["subtitles"]
        self.assertIn("fr", sources)
        source = sources["fr"]["source"]
        self.assertEqual((source["url"], source["protocol"]), (original["url"], "m3u8_native"))

    def test_subtitle_matching_preserves_the_first_refusal(self):
        first = {"url": BASE + "one.vtt"}
        invalid = dict(first, http_headers=[])
        other = {"url": BASE + "two.vtt", "http_headers": {"bad key": "x"}}
        self.plan["subtitles"] = {"fr": [first, other, invalid]}
        with self.assertRaisesRegex(ARTE.ArteError, "^Request header name is invalid$"):
            self.catalogue()

        self.plan["subtitles"] = {"fr": [invalid], "de": [{"url": "ftp://example.invalid/bad"}]}
        with self.assertRaisesRegex(ARTE.ArteError, r"^Source requires an HTTP\(S\) URL"):
            self.catalogue()
        self.resources[MASTER] = b"#EXTM3U\n"
        with self.assertRaisesRegex(ARTE.ArteError, "^Request headers are invalid$"):
            self.catalogue()

        # Do not consume a later exclusion before checking the first admitted language.
        excluded = {"url": BASE + "two.vtt", "hearing_impaired": True, "language": "x" * 33}
        admitted = dict(first, language="?")
        for entries, error in (([admitted, excluded], "Track language is invalid"),
                               ([excluded, admitted], "Track metadata contains invalid text")):
            with self.subTest(error=error):
                self.plan["subtitles"] = {"fr": entries}
                with self.assertRaisesRegex(ARTE.ArteError, f"^{error}$"):
                    self.catalogue()

    def test_subtitle_matching_counts_only_rendition_matches(self):
        self.resources[MASTER] = b"#EXTM3U\n" + b"".join(
            f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="{n}",URI="one.vtt"\n'.encode() for n in range(127))
        self.resources[MASTER] += b'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="last",URI="two.vtt"\n'
        one = [{"url": BASE + "one.vtt"} for _ in range(16)]
        two = [{"url": BASE + "two.vtt"} for _ in range(16)]
        one[0]["http_headers"] = []
        # 127 x 16 + 16 matches and one extra source without a rendition.
        self.plan["subtitles"] = {"fr": one, "de": two, "it": [{"url": BASE + "other.vtt"}]}
        with self.assertRaisesRegex(ARTE.ArteError, "^Request headers are invalid$"):
            self.catalogue()
        two.append(two[0].copy())
        with self.assertRaisesRegex(ARTE.ArteError, "^Subtitle matching exceeds its limit$"):
            self.catalogue()
        two.append({"url": "ftp://example.invalid/bad"})
        with self.assertRaisesRegex(ARTE.ArteError, r"^Source requires an HTTP\(S\) URL"):
            self.catalogue()

    def test_exact_subtitle_keys_are_resolved_before_deduplication(self):
        self.resources[MASTER] = b"\n".join(line for line in self.resources[MASTER].split(b"\n")
                                             if b"TYPE=SUBTITLES" not in line)
        shared = {"url": BASE + "ordinary.vtt", "ext": "vtt"}
        for other, expected in (("und", ["fr"]), ("fr-CA", ["fr"]), ("de", []), ("de-sdh", [])):
            for keys in ((other, "fr"), ("fr", other)):
                with self.subTest(keys=keys):
                    self.plan["subtitles"] = {key: [shared.copy()] for key in keys}
                    self.fetch.calls.clear()
                    catalogue = self.catalogue()
                    self.assertEqual(self.fetch.calls, [MASTER])
                    self.assertEqual([entry["id"] for entry in catalogue["subtitles"]], expected)
                    for preset in (None, "all"):
                        self.assertEqual(ARTE.choose(catalogue, preset)["subtitles"], expected)
                    self.assertEqual([item["quarantine_reason"] for item in catalogue["_private"]["quarantined"]],
                                     ["conflicting_language"] if other == "de" else [])
                    self.assertEqual([item["role"] for item in catalogue["_private"]["excluded"]
                                      if item["kind"] == "subtitle"],
                                     ["hearing_impaired"] if other == "de-sdh" else [])

    def test_exact_uri_with_different_headers_does_not_prove_alias(self):
        item = copy.deepcopy(self.plan["subtitles"]["fr"][0])
        item.update(language="fr", http_headers={"X-Test-Scope": "other"})
        expected_url = item["url"]
        # The raw-only branch preserves both requests and their credentials.
        for source in self.plan["formats"]:
            source.pop("manifest_url", None)
        self.plan["subtitles"] = {"fr": [self.plan["subtitles"]["fr"][0], item]}
        catalogue = self.catalogue()
        sources = [catalogue["_private"]["subtitles"][row["id"]]["source"] for row in catalogue["subtitles"]]
        requests = [(source["url"], source["http_headers"]) for source in sources]
        self.assertEqual(len(requests), 2)
        self.assertTrue((expected_url, {}) in requests and (expected_url, {"X-Test-Scope": "other"}) in requests,
                        "Expected both subtitle requests with their original header scopes")
        query = expected_url + "?edition=2#marker"
        self.plan["subtitles"]["fr"].append(dict(item, url=query))
        rows = self.catalogue()["_private"]["subtitles"].values()
        self.assertCountEqual([(row["source"]["url"], row["source"]["http_headers"]) for row in rows],
                              [*requests, (query, {"X-Test-Scope": "other"})])
        self.assertEqual(self.fetch.calls, [])

    def test_quarantine_cli_diagnostic_is_bounded_and_does_not_expose_sources(self):
        self.plan["subtitles"]["und"] = [{"url": BASE + "private-unknown.m3u8?token=private-token",
                                          "name": "private-title", "http_headers": {"X-Secret": "private-header"},
                                          "ext": "vtt", "protocol": "m3u8_native"}]
        with tempfile.TemporaryDirectory(prefix="arte-quarantine-test.") as directory:
            plan_path, output_path = Path(directory) / "plan.json", Path(directory) / "catalogue.json"
            ARTE.write_json(plan_path, self.plan)
            diagnostic = io.StringIO()
            previous_umask = os.umask(0o077)
            try:
                with mock.patch.object(ARTE, "Fetcher", return_value=self.fetch), mock.patch.object(sys, "argv", [
                        "private-art-tracks.py", "catalogue", "--plan", str(plan_path), "--output", str(output_path)
                ]), contextlib.redirect_stderr(diagnostic):
                    self.assertEqual(ARTE.main(), 0)
            finally:
                os.umask(previous_umask)
            self.assertEqual(len(ARTE.read_json(output_path)["_private"]["quarantined"]), 2)
        self.assertEqual(diagnostic.getvalue(),
                         "[TRACK_FILTER] Excluded resources: hearing_impaired=1, audio_comfort=0, audio_description=0\n"
                         "[TRACK_CATALOGUE] Withheld 2 subtitle source(s): conflicting_language=1; "
                         "unidentified_language=1; details retained in private session state.\n")
        self.assertLess(len(diagnostic.getvalue()), 256)
        self.assertNotIn("https:", diagnostic.getvalue())
        self.assertNotIn("film_st", diagnostic.getvalue())
        for secret in ("private-unknown", "private-token", "private-title", "private-header", "X-Secret"):
            self.assertNotIn(secret, diagnostic.getvalue())
        self.assertEqual(self.fetch.calls, [MASTER])

    def test_quarantine_diagnostic_accepts_only_bounded_reason_counts(self):
        entries = [{"quarantine_reason": reason, "source": {"url": "private-source"}}
                   for reason in reversed(ARTE.QUARANTINE_REASONS)]
        diagnostic = ARTE.quarantine_diagnostic(entries)
        self.assertEqual(diagnostic,
                         "[TRACK_CATALOGUE] Withheld 3 subtitle source(s): conflicting_language=1; "
                         "unidentified_language=1; unreliable_language=1; details retained in private session state.")
        self.assertNotIn("private-source", diagnostic)
        self.assertLess(len(diagnostic), 256)
        with self.assertRaisesRegex(ARTE.ArteError, "invalid reason") as failure:
            ARTE.quarantine_diagnostic([{"quarantine_reason": "private-injected-reason"}])
        self.assertNotIn("private-injected-reason", str(failure.exception))
        with self.assertRaisesRegex(ARTE.ArteError, "bounded source count"):
            ARTE.quarantine_diagnostic(entries[:1] * (ARTE.MAX_TRACKS * (ARTE.MAX_TRACKS + 4) + 1))

    def test_alias_unavailable_is_clear_failure(self):
        del self.resources[OTHER + "text.vtt"]
        catalogue = self.coherent_alias_catalogue()
        with self.assertRaisesRegex(ARTE.ArteError, "unavailable"):
            self.apply(catalogue, ARTE.choose(catalogue, "all"))

    def test_discovery_and_changing_auto_to_none_never_fetch_subtitle_payload(self):
        catalogue = self.catalogue()
        initial = ARTE.choose(catalogue)
        self.assertEqual(initial["subtitles"], ["fr"])
        all_tracks = ARTE.choose(catalogue, audio_mode="all", subtitle_mode="all")
        self.assertEqual(len(all_tracks["subtitles"]), 4)
        none = ARTE.choose(catalogue, audio_mode="all", subtitle_mode="none")
        selected, expected, _options = self.apply(catalogue, none)
        self.assertEqual(self.fetch.calls, [MASTER])
        self.assertEqual(selected["subtitles"], {})
        self.assertEqual(selected["requested_subtitles"], {})
        self.assertEqual(selected["_arte_sources"]["subtitle_aliases"], [])
        self.assertEqual(expected["subtitles"], [])
        ARTE.validate_plan_provenance(selected, expected)

    def test_none_also_skips_possible_aliases_with_reliable_language(self):
        catalogue = self.coherent_alias_catalogue()
        self.assertEqual(len(ARTE.choose(catalogue, "all")["subtitles"]), 5)
        selection = ARTE.choose(catalogue, audio_mode="all", subtitle_mode="none")
        self.apply(catalogue, selection)
        self.assertEqual(self.fetch.calls, [MASTER])

    def test_selected_full_french_never_fetches_unselected_alias_or_forced(self):
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue))
        self.assertEqual(self.fetch.calls, [MASTER, BASE + "film_st_VO-FRA_id.m3u8"])
        self.assertEqual([item["id"] for item in expected["subtitles"]], ["fr"])
        self.assertIn("hls_media_playlist_data", selected["requested_subtitles"]["fr"])
        self.assertNotIn("hls_media_playlist_data", catalogue["_private"]["subtitles"]["fr"]["source"])

    def test_explicit_uncertain_alias_selection_is_refused(self):
        catalogue = self.catalogue()
        for key in ("und-forced", "ja-forced"):
            with self.subTest(key=key), self.assertRaisesRegex(ARTE.ArteError, "reliably identified"):
                ARTE.choose(catalogue, "custom", ["ja"], [key])
        self.assertEqual(self.fetch.calls, [MASTER])

    def test_alias_default_moves_only_after_proven_identity(self):
        catalogue = self.coherent_alias_catalogue()
        selection = ARTE.choose(catalogue, audio_mode="auto", subtitle_mode="custom",
                                subtitles=["ja-forced", "fr"], default_subtitle="ja-forced")
        selected, expected, _options = self.apply(catalogue, selection)
        self.assertEqual(selected["arte_selection"]["selection"]["default_subtitle"], "fr")
        self.assertEqual(expected["subtitles"][0]["id"], "fr")
        self.assertTrue(expected["subtitles"][0]["default"])
        ARTE.validate_plan_provenance(selected, expected)

    def test_alias_requires_compatible_segment_timeline(self):
        playlist = self.plan["subtitles"]["ja"][0]["url"]
        original = self.resources[playlist]
        self.assertEqual(original.count(b"text.vtt\n"), 1)
        catalogue = self.coherent_alias_catalogue()
        selection = ARTE.choose(catalogue, "all")
        for directive in (b"#EXT-X-GAP", b"#EXT-X-BYTERANGE:1@0", b'#EXT-X-MAP:URI="init.vtt"'):
            with self.subTest(directive=directive):
                self.resources[playlist] = original.replace(b"text.vtt\n", directive + b"\ntext.vtt\n")
                self.fetch.calls.clear()
                with self.assertRaisesRegex(ARTE.ArteError, "^Subtitle playlist uses an unsupported"):
                    self.apply(catalogue, selection)
                self.assertIn(playlist, self.fetch.calls)
                self.assertNotIn(OTHER + "text.vtt", self.fetch.calls)
        self.resources[playlist] = original.replace(b"text.vtt\n", b"#EXT-X-DISCONTINUITY\ntext.vtt\n")
        self.fetch.calls.clear()
        selected, expected, _options = self.apply(catalogue, selection)
        self.assertIn(OTHER + "text.vtt", self.fetch.calls)
        self.assertEqual(selected["arte_selection"]["subtitle_aliases"], {})
        self.assertCountEqual([row["id"] for row in expected["subtitles"]], selection["subtitles"])
        ARTE.validate_plan_provenance(selected, expected)

    def test_apply_freezes_selected_tracks_before_fetch(self):
        catalogue = self.coherent_alias_catalogue()
        request = ARTE.choose(catalogue, "all")
        before = copy.deepcopy((self.plan, catalogue, request))
        expected = self.apply(catalogue, request)
        self.assertEqual((self.plan, catalogue, request), before)
        self.fetch.calls.clear()

        def fetch(*args):
            if not self.fetch.calls:
                audio = catalogue["_private"]["audio"]
                for key in ("source", "evidence", "source_identity"):
                    audio["ja"][key], audio["de"][key] = audio["de"][key], audio["ja"][key]
                catalogue["_private"]["subtitles"]["fr"]["label"] = "Changed"
            return self.fetch(*args)

        self.assertEqual(ARTE.apply_selection(self.plan, catalogue, request, fetch), expected)
        self.assertTrue(self.fetch.calls)

    def test_apply_freezes_requested_audio_before_fetch(self):
        catalogue = self.catalogue()
        request = ARTE.choose(catalogue, "original-fr")

        def fetch(*args):
            request["audio"].append("de")
            return self.fetch(*args)

        selected, expected, _options = ARTE.apply_selection(self.plan, catalogue, request, fetch)
        self.assertEqual(request["audio"], ["ja", "de"])
        self.assertEqual([row["id"] for row in expected["audio"]], ["ja"])
        ARTE.validate_plan_provenance(selected, expected)

    def test_alias_proof_preserves_the_first_refusal(self):
        catalogue = self.coherent_alias_catalogue()
        selected, expected, _ = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        # Replay reads independent objects even when the producer shared a track.
        plan = json.loads(json.dumps(selected))
        selection = plan["arte_selection"]["selection"]
        removed, = plan["_arte_sources"]["subtitle_aliases"]
        retained = plan["_arte_sources"]["subtitles"][0]
        other = next(key for key in selection["subtitles"] if key != selection["default_subtitle"])
        changes = (
            (removed["source"], "http_headers", {"X-Test-Scope": "fixture"},
             "Native subtitle transfer cannot confine private request headers; select another track"),
            (selection, "audio_mode", "auto", "Resolved selection changed the requested audio or intent"),
            (selection, "default_subtitle", other, "The resolved subtitles differ from the requested selection"),
            (removed, "id", "other", "Subtitle aliases lack exact removed-source evidence"),
            (removed, "language", "und", "Subtitle alias language is not reliably identified; analyse and select again"),
            (removed["evidence"], "hearing_impaired", True, "An accessibility track is forbidden by engine policy"),
            (removed, "content_identity", "0" * 64, "Subtitle alias identity proof changed"),
            (retained, "quarantine_reason", "conflicting_language",
             "Catalogue contains obsolete or unreliable subtitle choices; analyse again"),
        )
        absent = object()
        originals = [row.get(key, absent) for row, key, _, _ in changes]
        for row, key, value, _ in changes:
            row[key] = value
        for (row, key, _, message), original in zip(changes, originals, strict=True):
            with self.subTest(message=message):
                changed = dict(expected, selection_digest=ARTE.canonical_digest(selection),
                               plan_digest=ARTE.canonical_digest(plan))
                with self.assertRaises(ARTE.ArteError) as caught:
                    ARTE.validate_plan_provenance(plan, changed)
                self.assertEqual(str(caught.exception), message)
            if original is absent:
                del row[key]
            else:
                row[key] = original
        self.assertEqual(plan, selected)
        ARTE.validate_plan_provenance(plan, expected)

    def test_alias_proof_and_original_intent_are_bound(self):
        catalogue = self.coherent_alias_catalogue()
        request = ARTE.choose(catalogue, "all")
        selected, expected, _options = self.apply(catalogue, request)
        self.assertEqual(len(request["subtitles"]), 5)
        self.assertEqual(len(expected["subtitles"]), 4)
        ARTE.validate_plan_provenance(selected, expected)
        aliases = selected["arte_selection"]["subtitle_aliases"]
        removed_id, = aliases
        with mock.patch.dict(aliases, {removed_id: removed_id}):
            updated = dict(expected, plan_digest=ARTE.canonical_digest(selected))
            with self.assertRaisesRegex(ARTE.ArteError, "^Subtitle alias identity proof changed$"):
                ARTE.validate_plan_provenance(selected, updated)
        selected["_arte_sources"]["subtitle_aliases"][0]["content_identity"] = "0" * 64
        expected["plan_digest"] = ARTE.canonical_digest(selected)
        with self.assertRaisesRegex(ARTE.ArteError, "identity proof changed"):
            ARTE.validate_plan_provenance(selected, expected)

    def test_subtitle_alias_requires_a_webvtt_signature(self):
        catalogue = self.coherent_alias_catalogue()
        selection = ARTE.choose(catalogue, "all")
        for payload, valid in ((b"WEBVTT\n\n", True), (b"\xef\xbb\xbfWEBVTT\tcomment\r\n", True),
                               (b"\xefWEBVTT\n", False), (b"WEBVTTBAD\n", False),
                               (b"WEBVTT\n\n\xff", False), (b"WEBVTT\n\0", False)):
            with self.subTest(payload=payload):
                self.resources[BASE + "text.vtt"] = self.resources[OTHER + "text.vtt"] = payload
                direct = {"url": BASE + "text.vtt"}
                if valid:
                    self.assertEqual(ARTE.subtitle_content(direct, self.fetch), hashlib.sha256(payload).hexdigest())
                    selected, expected, _options = self.apply(catalogue, selection)
                    self.assertEqual(selected["arte_selection"]["subtitle_aliases"], {"ja-forced": "fr"})
                    ARTE.validate_plan_provenance(selected, expected)
                else:
                    with self.assertRaisesRegex(ARTE.ArteError, "WebVTT"):
                        ARTE.subtitle_content(direct, self.fetch)
                    with self.assertRaisesRegex(ARTE.ArteError, "identity cannot be established"):
                        self.apply(catalogue, selection)

    def test_resume_refuses_aliases_proved_with_an_obsolete_header_check(self):
        catalogue = self.coherent_alias_catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        self.assertEqual(len(selected["_arte_sources"]["subtitle_aliases"]), 1)
        entries = selected["_arte_sources"]
        alias = entries["subtitle_aliases"][0]
        self.assertRegex(alias["content_identity"], "^webvtt-v2:[0-9a-f]{64}$")
        self.assertEqual([row["id"] for row in entries["subtitles"]
                          if row.get("content_identity") == alias["content_identity"]], ["fr"])
        for prefix in ("", "webvtt-v1:"):
            with self.subTest(prefix=prefix):
                for row in [*entries["subtitles"], *entries["subtitle_aliases"]]:
                    if "content_identity" in row:
                        row["content_identity"] = prefix + row["content_identity"].rsplit(":", 1)[-1]
                expected["plan_digest"] = ARTE.canonical_digest(selected)
                with self.assertRaisesRegex(ARTE.ArteError, "identity proof changed"):
                    ARTE.validate_plan_provenance(selected, expected)

    def test_requested_subtitle_cannot_be_removed_without_alias_proof(self):
        catalogue = self.coherent_alias_catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        selected["arte_selection"]["subtitle_aliases"] = {}
        selected["_arte_sources"]["subtitle_aliases"] = []
        expected["plan_digest"] = ARTE.canonical_digest(selected)
        with self.assertRaisesRegex(ARTE.ArteError, "resolved subtitles differ"):
            ARTE.validate_plan_provenance(selected, expected)

    def test_excluded_source_cannot_be_admitted_as_removed_alias(self):
        catalogue = self.coherent_alias_catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        selected["_arte_sources"]["subtitle_aliases"][0]["evidence"]["hearing_impaired"] = True
        expected["plan_digest"] = ARTE.canonical_digest(selected)
        with self.assertRaisesRegex(ARTE.ArteError, "accessibility track is forbidden"):
            ARTE.validate_plan_provenance(selected, expected)

    def test_obsolete_catalogue_policy_cannot_authorize_apply_or_resume(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue)
        selected, expected, _options = self.apply(catalogue, selection)
        for previous in (None, "track-local-accessibility-v3", "track-local-accessibility-v4",
                         "track-local-accessibility-v5", "track-local-accessibility-v6",
                         "track-local-accessibility-v7", "track-local-accessibility-v8",
                         "track-local-accessibility-v9"):
            with self.subTest(previous=previous):
                for record in (catalogue["_private"], selected["arte_selection"]):
                    if previous is None:
                        record.pop("catalogue_policy")
                    else:
                        record["catalogue_policy"] = previous
                with self.assertRaisesRegex(ARTE.ArteError, "admission policy is obsolete"):
                    self.apply(catalogue, selection)
                expected["plan_digest"] = ARTE.canonical_digest(selected)
                with self.assertRaisesRegex(ARTE.ArteError, "admission policy is obsolete"):
                    ARTE.validate_plan_provenance(selected, expected)

    def test_ambiguous_removed_alias_cannot_reenter_with_consistent_digests(self):
        catalogue = self.coherent_alias_catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        for mutation in ("language_uncertain", "quarantined", "und", "contradiction"):
            with self.subTest(mutation=mutation):
                changed, target = copy.deepcopy(selected), copy.deepcopy(expected)
                entry = changed["_arte_sources"]["subtitle_aliases"][0]
                if mutation == "und":
                    entry["language"] = "und"
                elif mutation == "contradiction":
                    entry["evidence"]["hls"]["LANGUAGE"] = "de"
                    entry["source_identity"] = ARTE.source_identity(entry["source"], entry["evidence"])
                else:
                    entry[mutation] = True
                target["plan_digest"] = ARTE.canonical_digest(changed)
                with self.assertRaisesRegex(ARTE.ArteError, "language is not reliably identified"):
                    ARTE.validate_plan_provenance(changed, target)

    def test_quarantined_track_cannot_reenter_active_selection(self):
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue))
        selected["_arte_sources"]["subtitles"][0]["quarantine_reason"] = "conflicting_language"
        expected["plan_digest"] = ARTE.canonical_digest(selected)
        with self.assertRaisesRegex(ARTE.ArteError, "unreliable subtitle choices"):
            ARTE.validate_plan_provenance(selected, expected)

    def test_old_public_ambiguous_catalogue_is_refused_before_selection(self):
        public = ARTE.public_catalogue(self.catalogue())
        public["subtitles"][0]["language_uncertain"] = True
        with self.assertRaisesRegex(ARTE.ArteError, "unreliable subtitle choices"):
            ARTE.choose(public, "all")

    def test_consistent_checkpoint_digests_cannot_revive_disabled_subtitles(self):
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue))
        for field, digest in (("selection", "selection_digest"), ("requested_selection", "requested_selection_digest")):
            selected["arte_selection"][field]["subtitle_mode"] = "none"
            expected[digest] = ARTE.canonical_digest(selected["arte_selection"][field])
        expected["plan_digest"] = ARTE.canonical_digest(selected)
        with self.assertRaisesRegex(ARTE.ArteError, "disabled subtitles"):
            ARTE.validate_plan_provenance(selected, expected)

    def test_consistent_checkpoint_digests_cannot_revive_selection_v1(self):
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue))
        for field, digest in (("selection", "selection_digest"), ("requested_selection", "requested_selection_digest")):
            selected["arte_selection"][field]["version"] = 1
            expected[digest] = ARTE.canonical_digest(selected["arte_selection"][field])
        expected["plan_digest"] = ARTE.canonical_digest(selected)
        with self.assertRaisesRegex(ARTE.ArteError, "schema is invalid or obsolete"):
            ARTE.validate_plan_provenance(selected, expected)

    def test_private_checkpoint_receivers_require_their_produced_shapes(self):
        catalogue = self.coherent_alias_catalogue()
        initial, expectation, _ = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        ARTE.validate_plan_provenance(initial, expectation)
        binding = "arte_selection"
        src = "_arte_sources"
        download = ("requested_downloads", 0)
        alias = next(iter(initial[binding]["subtitle_aliases"]))
        subtitle = next(iter(initial["requested_subtitles"]))
        paths = (
            (binding,), (src,), (binding, "selection"), (binding, "requested_selection"),
            (binding, "requested_selection", "default_subtitle"), (binding, "requested_selection", "subtitles", 0),
            (binding, "subtitle_aliases"), (binding, "subtitle_aliases", alias),
            (src, "subtitle_aliases"), (src, "subtitle_aliases", 0), (src, "subtitle_aliases", 0, "id"),
            (src, "subtitle_aliases", 0, "source"), (src, "subtitle_aliases", 0, "evidence"),
            (src, "subtitle_aliases", 0, "evidence", "hls"), (src, "audio"), (src, "audio", 0),
            (src, "audio", 0, "evidence"), (src, "subtitles"), (src, "subtitles", 0),
            (src, "subtitles", 0, "id"), (src, "subtitles", 0, "evidence"),
            (src, "subtitles", 0, "evidence", "hls"), (src, "video"), (src, "video", "evidence"),
            (*download, "requested_formats"), (*download, "requested_formats", 0),
            (*download, "requested_formats", 1), (*download, "requested_subtitles"),
            (*download, "requested_subtitles", subtitle),
        )
        for path in paths:
            with self.subTest(path=path):
                plan, expected = copy.deepcopy(initial), copy.deepcopy(expectation)
                parent = plan
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = [1]
                if isinstance(plan[binding], dict):
                    for field in ("selection", "requested_selection"):
                        expected[field + "_digest"] = ARTE.canonical_digest(plan[binding].get(field))
                expected["plan_digest"] = ARTE.canonical_digest(plan)
                with self.assertRaises(ARTE.ArteError):
                    ARTE.validate_plan_provenance(plan, expected)
        invalid_origin = copy.deepcopy(initial)
        invalid_origin["requested_downloads"][0]["requested_formats"][0]["url"] = "https://[invalid"
        with self.assertRaises(ARTE.ArteError):
            ARTE.validate_plan_provenance(invalid_origin, dict(expectation, plan_digest=ARTE.canonical_digest(invalid_origin)))
        with tempfile.TemporaryDirectory() as temporary:
            plan = copy.deepcopy(initial)
            plan[binding] = [1]
            plan_path, expected_path = Path(temporary) / "plan", Path(temporary) / "expectation"
            ARTE.write_json(plan_path, plan)
            ARTE.write_json(expected_path, dict(expectation, plan_digest=ARTE.canonical_digest(plan)))
            result = subprocess.run([sys.executable, "-IB", str(ROOT / "private-art-tracks.py"), "verified-summary",
                                     "--plan", plan_path, "--expectation", expected_path], capture_output=True)
            self.assertEqual(result.returncode, 65)
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"[TRACK_SELECTION] Selection provenance is obsolete or invalid", result.stderr)
            self.assertNotIn(b"Traceback", result.stderr)

    def test_request_header_scope_and_explicit_empty_table(self):
        scoped = {"X-Test-Scope": "fixture"}
        safe = {"Accept": "text/vtt"}
        for inherited, target, own_headers, expected in (
            (scoped, BASE + "track.vtt", None, scoped),
            (scoped, OTHER + "track.vtt", {}, {}),
            (scoped, OTHER + "track.vtt", safe, safe),
            (safe, OTHER + "track.vtt", None, safe),
        ):
            with self.subTest(target=target, own=own_headers):
                item = {"url": target}
                if own_headers is not None:
                    item["http_headers"] = own_headers
                self.assertEqual(ARTE.resource_headers(item, MASTER, inherited), expected)
        for parent in (None, MASTER):
            with self.subTest(parent=parent), self.assertRaisesRegex(ARTE.ArteError, "change of origin"):
                ARTE.resource_headers({"url": OTHER + "track.vtt"}, parent, scoped)
        # A public header set may cross origins but never waives URL admission.
        for authority, reason in (("@example.invalid", "without user information"),
                                  (":@example.invalid", "without user information"),
                                  ("example.invalid:abc", "valid HTTP(S) URL"),
                                  ("example.invalid:65536", "valid HTTP(S) URL")):
            with self.subTest(authority=authority):
                target = f"https://{authority}/master.m3u8?private=fixture"
                fetch = ARTE.Fetcher()
                with (io.BytesIO(b"ok") as body, mock.patch.object(fetch.opener, "open", return_value=body) as opened,
                      self.assertRaises(ARTE.ArteError) as failed):
                    fetch(target, safe, 2)
                self.assertIn(reason, str(failed.exception))
                self.assertNotIn("fixture", str(failed.exception))
                opened.assert_not_called()
                self.assertEqual((fetch.total, fetch.cache), (0, {}))

    def test_private_subtitle_headers_are_refused_before_native_handoff(self):
        catalogue = self.catalogue()
        fr = catalogue["_private"]["subtitles"]["fr"]
        for table, reason in ((None, "origin is unavailable"),
                              ({"X-Test-Scope": "fixture"}, "cannot confine private request headers")):
            for protocol in ("https", "m3u8_native"):
                with self.subTest(table=table, protocol=protocol):
                    fr["source"]["protocol"] = protocol
                    if table is None:
                        fr["source"].pop("http_headers", None)
                    else:
                        fr["source"]["http_headers"] = table
                    fr["source_identity"] = ARTE.source_identity(fr["source"], fr["evidence"])
                    catalogue["id"] = ARTE.catalogue_identity(self.plan, catalogue, catalogue["_private"])
                    selection = ARTE.choose(catalogue, audio_mode="auto", subtitle_mode="custom", subtitles=["fr"])
                    with self.assertRaisesRegex(ARTE.ArteError, reason):
                        self.apply(catalogue, selection)
                    self.assertEqual(self.fetch.calls, [MASTER])
        fr["source"]["http_headers"] = {"Accept": "text/vtt"}
        fr["source_identity"] = ARTE.source_identity(fr["source"], fr["evidence"])
        catalogue["id"] = ARTE.catalogue_identity(self.plan, catalogue, catalogue["_private"])
        selection = ARTE.choose(catalogue, audio_mode="auto", subtitle_mode="custom", subtitles=["fr"])
        plan, expected, _ = self.apply(catalogue, selection)
        self.assertEqual(plan["requested_subtitles"]["fr"]["http_headers"], {"Accept": "text/vtt"})
        ARTE.validate_plan_provenance(plan, expected)
        for field, changed, error in (
                ("requested_subtitles", {}, "Requested subtitle provenance is invalid"),
                ("both", None, "origin is unavailable"),
                ("both", {"X-Test-Scope": "fixture"}, "cannot confine private request headers")):
            with self.subTest(field=field, changed=changed):
                checkpoint = json.loads(json.dumps(plan))
                request = copy.deepcopy(checkpoint["requested_subtitles"]["fr"])
                if changed is None:
                    del request["http_headers"]
                else:
                    request["http_headers"] = changed
                checkpoint["requested_subtitles"]["fr"] = request
                checkpoint["requested_downloads"][0]["requested_subtitles"]["fr"] = copy.deepcopy(request)
                if field == "both":
                    checkpoint["subtitles"]["fr"] = [copy.deepcopy(request)]
                updated = dict(expected, plan_digest=ARTE.canonical_digest(checkpoint))
                with self.assertRaisesRegex(ARTE.ArteError, error):
                    ARTE.validate_plan_provenance(checkpoint, updated)
        for level in ("root", "download"):
            for field in ("subtitles", "requested_subtitles"):
                with self.subTest(level=level, field=field):
                    checkpoint = json.loads(json.dumps(plan))
                    owner = checkpoint if level == "root" else checkpoint["requested_downloads"][0]
                    if field == "subtitles" and level == "root":
                        checkpoint["requested_downloads"][0][field] = copy.deepcopy(checkpoint[field])
                    owner[field] = {}
                    updated = dict(expected, plan_digest=ARTE.canonical_digest(checkpoint))
                    with self.assertRaisesRegex(ARTE.ArteError, "Root and selected subtitle tables disagree"):
                        ARTE.validate_plan_provenance(checkpoint, updated)
        # A checkpoint is a separate admission even if its plan digest agrees.
        plan["_arte_sources"]["subtitles"][0]["source"]["http_headers"] = {"X-Test-Scope": "fixture"}
        expected["plan_digest"] = ARTE.canonical_digest(plan)
        with self.assertRaisesRegex(ARTE.ArteError, "cannot confine private request headers"):
            ARTE.validate_plan_provenance(plan, expected)

    def test_master_admission_finishes_before_the_first_fetch(self):
        formats = [{"manifest_url": f"{MASTER}?{n}#first"} for n in range(17)]
        self.plan["formats"] = formats
        invalid = {"manifest_url": "ftp://example.invalid/bad", "http_headers": {"bad key": "x"}}
        self.plan["subtitles"] = {"fr": [invalid]}
        duplicate = {"manifest_url": MASTER + "?0", "url": OTHER + "clip"}
        formats.append(duplicate)
        for header, reason in (("bad key", "Request header name is invalid"),
                               ("X-Test-Scope", "Refused a change of origin"),
                               ("Accept", "Master manifest has conflicting request header scopes")):
            duplicate["http_headers"] = {header: "text/vtt"}
            with self.subTest(header=header), self.assertRaisesRegex(ARTE.ArteError, "^" + reason):
                self.catalogue()
        formats.pop()
        with self.assertRaisesRegex(ARTE.ArteError, r"^Source requires an HTTP\(S\) URL"):
            self.catalogue()
        self.plan["subtitles"] = {}
        with self.assertRaisesRegex(ARTE.ArteError, "^The track inventory contains too many master manifests$"):
            self.catalogue()
        self.assertEqual(self.fetch.calls, [])
        formats[-1] = {"manifest_url": MASTER + "?0"}
        with self.assertRaises(ARTE.ArteError):
            self.catalogue()
        self.assertEqual(self.fetch.calls, [MASTER + "?0#first"])

    def test_master_request_uses_agreed_resource_scopes(self):
        self.plan["formats"][0]["http_headers"] = {"X-Test-Scope": "fixture"}
        upper = MASTER.replace("https:", "HTTPS:")
        for alias in (MASTER, MASTER + "#variant", upper, upper + "#variant"):
            with self.subTest(alias=alias):
                fetch = mock.Mock(side_effect=AssertionError("admission must precede network access"))
                self.plan["formats"][0]["manifest_url"] = alias
                with self.assertRaisesRegex(ARTE.ArteError, "^Master manifest has conflicting request header scopes$"):
                    ARTE.build_catalogue(self.plan, fetch)
                fetch.assert_not_called()
        self.plan["formats"][0]["manifest_url"] = MASTER
        self.plan["formats"][1]["manifest_url"] = MASTER + "#second"
        for fmt in self.plan["formats"]:
            fmt["http_headers"] = {}
        self.plan["http_headers"] = {"X-Test-Scope": "fixture"}
        self.plan["webpage_url"] = BASE + "page"
        # The empty format tables override the global table at the master.
        calls = mock.Mock(wraps=self.fetch)
        catalogue = ARTE.build_catalogue(self.plan, calls)
        calls.assert_called_once_with(MASTER, {}, ARTE.MAX_MANIFEST)
        self.assertEqual(
            {key: entry["source"]["http_headers"]
             for key, entry in catalogue["_private"]["subtitles"].items()},
            {"fr": {}, "fr-forced": {}, "de": {}, "de-forced": {}},
        )
        for suffix in ("?", "?other=1", "?b=2&a=%23"):
            with self.subTest(query=suffix):
                query = MASTER + suffix
                self.plan["formats"][1]["manifest_url"] = query
                self.plan["formats"][2]["manifest_url"] = query + "#alias"
                fetch = FakeFetch({MASTER: self.resources[MASTER], query: self.resources[MASTER]})
                ARTE.build_catalogue(self.plan, fetch)
                self.assertEqual(fetch.calls, [MASTER, query])

    def test_fetch_caches_only_a_complete_bounded_response(self):
        class Segments(io.BytesIO):
            def __init__(self, data, fetcher):
                super().__init__(data)
                self.reads = []
                self.closes = 0
                self.fetcher = fetcher
                self.cached_on_close = None

            def read1(self, limit):
                if limit <= 0:
                    raise AssertionError("The response read must be bounded")
                chunk = super().read1(min(2, limit))
                self.reads.append((limit, len(chunk)))
                return chunk

            def close(self):
                self.cached_on_close = bool(self.fetcher.cache)
                self.closes += 1
                super().close()

        for name, size, available in (("below", 5, 6), ("exact", 6, 6), ("over-request", 7, 6),
                                      ("over-total", 7, 8)):
            with self.subTest(name=name):
                body = b"abcdefg"[:size]
                fetch = ARTE.Fetcher()
                response = Segments(body, fetch)
                initial = ARTE.MAX_NETWORK - 6 if name == "over-total" else 0
                fetch.total = initial
                with mock.patch.object(fetch.opener, "open", return_value=response) as opened:
                    if name.startswith("over"):
                        with self.assertRaisesRegex(ARTE.ArteError, "^Manifest or subtitle identity proof exceeds the size limit$"):
                            fetch(MASTER, {}, available)
                        self.assertFalse(fetch.cache)
                    else:
                        payload = fetch(MASTER, {}, available)
                        self.assertIsInstance(payload, bytes)
                        self.assertEqual(payload, body)
                        cached = fetch(MASTER, {}, available)
                        self.assertIsInstance(cached, bytes)
                        self.assertEqual(cached, body)
                        self.assertEqual(response.reads[-1][1], 0)
                opened.assert_called_once()
                self.assertTrue(response.closed)
                self.assertEqual(response.closes, 1)
                self.assertIs(response.cached_on_close, False, "response was cached before its stream closed")
                self.assertEqual(fetch.total - initial, size)
                delivered = 0
                for requested, count in response.reads:
                    self.assertGreater(requested, 0)
                    self.assertLessEqual(requested, min(available, ARTE.MAX_NETWORK - initial) - delivered + 1)
                    delivered += count
                self.assertEqual(delivered, size)

    def test_fetch_refusals_preserve_first_error_and_close_each_response(self):
        for name in ("would-block", "no-data", "read-close", "first-read-close", "close", "incomplete"):
            with self.subTest(name=name):
                fetch = ARTE.Fetcher()
                response = io.BytesIO()
                self.addCleanup(io.BytesIO.close, response)
                first = BlockingIOError(errno.EAGAIN, "read fixture")
                close_error = OSError(errno.EIO, "close fixture")
                incomplete = http.client.IncompleteRead(b"b", 1)
                reads = {"would-block": [b"a", first], "no-data": [b"a", None], "read-close": [b"a", first],
                         "first-read-close": [first],
                         "close": [b"a", b""], "incomplete": [b"a", incomplete]}[name]
                def close():
                    io.BytesIO.close(response)
                    if name in ("close", "read-close", "first-read-close"):
                        raise close_error
                with (mock.patch.object(fetch.opener, "open", return_value=response),
                      mock.patch.object(response, "read1", side_effect=reads) as read,
                      mock.patch.object(response, "close", side_effect=close) as closed):
                    with self.assertRaisesRegex(ARTE.ArteError, "^Rendition is unavailable during analysis; retry or select again$") as raised:
                        fetch(MASTER, {}, 6)
                    self.assertTrue(response.closed)
                    closed.assert_called_once_with()
                self.assertEqual(read.call_count, len(reads))
                self.assertFalse(fetch.cache)
                self.assertEqual(fetch.total, {"incomplete": 2, "first-read-close": 0}.get(name, 1))
                cause = {"would-block": first, "read-close": first, "first-read-close": first, "no-data": None, "close": close_error,
                         "incomplete": incomplete}[name]
                self.assertIs(raised.exception.__cause__, cause)
                if name in ("read-close", "first-read-close"):
                    self.assertEqual(getattr(first, "__notes__", None), ["Could not close the private track response"])

    def test_fetch_closes_http_error_responses_without_losing_the_http_failure(self):
        for close_fails in (False, True):
            with self.subTest(close_fails=close_fails):
                fetch = ARTE.Fetcher()
                body = io.BytesIO(b"fixture")
                self.addCleanup(io.BytesIO.close, body)
                first = urllib.error.HTTPError(MASTER, 404, "fixture", {}, body)
                secondary = OSError(errno.EIO, "fixture")
                def close():
                    io.BytesIO.close(body)
                    if close_fails:
                        raise secondary
                with (mock.patch.object(fetch.opener, "open", side_effect=first) as opened,
                      mock.patch.object(body, "close", side_effect=close) as closed,
                      mock.patch.object(body, "read", side_effect=AssertionError("HTTP error body must not be consumed")) as reader):
                    with self.assertRaisesRegex(ARTE.ArteError, "^Rendition is unavailable during analysis; retry or select again$") as raised:
                        fetch(MASTER, {}, 8)
                    opened.assert_called_once()
                    closed.assert_called_once_with()
                    reader.assert_not_called()
                    self.assertTrue(body.closed)
                self.assertIs(raised.exception.__cause__, first)
                self.assertEqual(getattr(first, "__notes__", []),
                                 ["Could not close the private track response"] if close_fails else [])
                self.assertFalse(fetch.cache)
                self.assertEqual(fetch.total, 0)

    def test_metadata_redirect_uses_the_destination_host(self):
        # Keep urllib preprocessing and redirect handling. Only the two
        # transport responses are synthetic, so no network is involved.
        remote = OTHER + "master.m3u8"
        local = MASTER + "?version=2"
        host = "first.example.invalid"
        for target, supplied, allowed in (
            (remote, {}, True),
            (remote, {"Accept": "text/plain"}, True),
            (remote, {"Host": host}, False),
            (remote, {"X-Track": "fixture"}, False),
            (local, {"X-Track": "fixture"}, True),
            (local, {"Host": host}, True),
        ):
            with self.subTest(target=target, fields=sorted(supplied)):
                seen = []
                bodies = []

                def respond(_handler, request):
                    url = request.full_url
                    seen.append((url, request.get_header("Host"), request.get_header("Accept")))
                    self.assertEqual(request.get_header("X-track"), supplied.get("X-Track"))
                    self.assertLessEqual(len(seen), 2)
                    self.assertIn(url, (MASTER, target))
                    body = io.BytesIO(b"" if url == MASTER else b"ok")
                    bodies.append(body)
                    reply = urllib.response.addinfourl(
                        body, {"location": target} if url == MASTER else {},
                        url, 302 if url == MASTER else 200,
                    )
                    reply.msg = "Found" if url == MASTER else "OK"
                    return reply

                with (mock.patch("urllib.request.getproxies", return_value={}),
                      mock.patch.object(urllib.request.HTTPSHandler, "https_open", respond)):
                    fetch = ARTE.Fetcher()
                    expected = [(MASTER, host, supplied.get("Accept"))]
                    if allowed:
                        self.assertEqual(fetch(MASTER, supplied, 32), b"ok")
                        self.assertEqual(fetch(MASTER, supplied, 32), b"ok")
                        destination = host if target == local else "second.example.invalid"
                        expected.append((target, destination, supplied.get("Accept")))
                    else:
                        with self.assertRaisesRegex(ARTE.ArteError, "private headers"):
                            fetch(MASTER, supplied, 32)
                        self.assertEqual(fetch.cache, {})
                    self.assertEqual(seen, expected)
                    self.assertTrue(all(body.closed for body in bodies))

    def test_redirect_admission_releases_only_the_response_it_refuses(self):
        for mode in ("reject", "reject-close", "accept", "stdlib-http-error"):
            with self.subTest(mode=mode), io.BytesIO(b"fixture") as body:
                handler = ARTE.SafeRedirect()
                request = urllib.request.Request(MASTER, method="PUT" if mode == "stdlib-http-error" else "GET")
                request.timeout = 3
                handler.parent = mock.Mock()
                first = ARTE.ArteError("fixture refusal")
                secondary = OSError(errno.EIO, "fixture")
                def close():
                    io.BytesIO.close(body)
                    if mode == "reject-close":
                        raise secondary
                with (mock.patch.object(ARTE, "check_header_origin",
                                        side_effect=first if mode.startswith("reject") else None) as admission,
                      mock.patch.object(body, "read", wraps=body.read) as read,
                      mock.patch.object(body, "close", side_effect=close) as closed):
                    if mode.startswith("reject"):
                        with self.assertRaises(ARTE.ArteError) as refused:
                            handler.http_error_302(request, body, 302, "Found", {"location": "/next"})
                        admission.assert_called_once()
                        read.assert_not_called()
                        handler.parent.open.assert_not_called()
                        closed.assert_called_once_with()
                        self.assertTrue(body.closed)
                        self.assertIs(refused.exception, first)
                        self.assertEqual(getattr(first, "__notes__", []),
                                         ["Could not close the private track response"] if mode == "reject-close" else [])
                    elif mode == "accept":
                        result = handler.http_error_302(request, body, 302, "Found", {"location": "/next"})
                        admission.assert_called_once()
                        self.assertIs(result, handler.parent.open.return_value)
                        handler.parent.open.assert_called_once()
                        read.assert_called_once_with()
                        closed.assert_called_once_with()
                        self.assertTrue(body.closed)
                    else:
                        with self.assertRaises(urllib.error.HTTPError) as http_refused:
                            handler.http_error_302(request, body, 302, "Found", {"location": "/next"})
                        with http_refused.exception:
                            admission.assert_called_once()
                            self.assertIs(http_refused.exception.fp, body)
                            self.assertEqual(http_refused.exception.code, 302)
                            read.assert_not_called()
                            closed.assert_not_called()
                            handler.parent.open.assert_not_called()
                        closed.assert_called_once_with()
                        self.assertTrue(body.closed)

    def test_fetch_deadline_rejects_late_data_or_eof_before_caching(self):
        for chunk in (b"x", b""):
            with self.subTest(chunk=chunk):
                fetch = ARTE.Fetcher()
                fetch.deadline = 12
                now = 10
                response = io.BytesIO()
                self.addCleanup(io.BytesIO.close, response)
                def read(limit):
                    nonlocal now
                    self.assertGreater(limit, 0)
                    now = 13
                    return chunk
                with (mock.patch.object(ARTE.time, "monotonic", side_effect=lambda: now),
                      mock.patch.object(fetch.opener, "open", return_value=response) as opened,
                      mock.patch.object(response, "read1", side_effect=read) as reader):
                    with self.assertRaisesRegex(ARTE.ArteError, "^Manifest analysis exceeded its deadline; retry the analysis$"):
                        fetch(MASTER, {}, 6)
                opened.assert_called_once()
                reader.assert_called_once()
                self.assertTrue(response.closed)
                self.assertFalse(fetch.cache)
                self.assertEqual(fetch.total, len(chunk))

    def test_fetch_checks_the_deadline_between_the_bytes_of_a_slow_response(self):
        for encoding in ("Content-Length: 1000", "Transfer-Encoding: chunked"):
            with self.subTest(encoding=encoding):
                now = 0
                arrivals = 0

                class Drip(io.RawIOBase):
                    """Deliver the headers at once, then one byte every five seconds."""

                    def __init__(self):
                        self.pending = f"HTTP/1.1 200 OK\r\n{encoding}\r\n\r\n".encode("ascii")
                        if "chunked" in encoding:
                            self.pending += b"3e8\r\n"

                    def readable(self):
                        return True

                    def readinto(self, buffer):
                        nonlocal now, arrivals
                        if self.pending:
                            count = min(len(buffer), len(self.pending))
                            buffer[:count], self.pending = self.pending[:count], self.pending[count:]
                            return count
                        arrivals += 1
                        now += 5
                        if arrivals > 3:
                            raise AssertionError("the deadline did not stop a slow response")
                        buffer[:1] = b"x"
                        return 1

                sock = mock.Mock()
                sock.makefile.return_value = io.BufferedReader(Drip())
                response = http.client.HTTPResponse(sock)
                response.begin()
                fetch = ARTE.Fetcher()
                fetch.deadline = 12
                with (mock.patch.object(ARTE.time, "monotonic", side_effect=lambda: now),
                      mock.patch.object(fetch.opener, "open", return_value=response)):
                    with self.assertRaisesRegex(ARTE.ArteError, "^Manifest analysis exceeded its deadline; retry the analysis$"):
                        fetch(MASTER, {}, 4096)
                self.assertEqual((arrivals, fetch.total), (3, 3))
                self.assertFalse(fetch.cache)
                self.assertTrue(response.isclosed())

    def test_fetch_refuses_http_eof_before_the_declared_length(self):
        for size in (4, 6):
            with self.subTest(declared=size):
                stream = io.BytesIO(f"HTTP/1.1 200 OK\r\nContent-Length: {size}\r\n\r\n".encode() + b"abcd")
                with stream:
                    sock = mock.Mock()
                    sock.makefile.return_value = stream
                    response = http.client.HTTPResponse(sock)
                    response.begin()
                    fetch = ARTE.Fetcher()
                    with mock.patch.object(fetch.opener, "open", return_value=response):
                        if size == 4:
                            self.assertEqual(fetch(MASTER, {}, 8), b"abcd")
                            self.assertEqual(len(fetch.cache), 1)
                        else:
                            with self.assertRaisesRegex(ARTE.ArteError, "^Rendition is unavailable during analysis; retry or select again$"):
                                fetch(MASTER, {}, 8)
                            self.assertFalse(fetch.cache)
                    self.assertTrue(response.isclosed())
                    self.assertTrue(response.closed)
                    self.assertEqual(fetch.total, 4)

    def test_cached_payload_respects_each_requests_byte_limit(self):
        fetch = ARTE.Fetcher()
        with mock.patch.object(fetch.opener, "open", return_value=io.BytesIO(b"abc")) as opened:
            self.assertEqual(fetch(MASTER, {}, 4), b"abc")
            with self.assertRaisesRegex(ARTE.ArteError, "size limit"):
                fetch(MASTER, {}, 2)
            self.assertEqual(fetch(MASTER, {}, 3), b"abc")
        self.assertEqual(fetch.total, 3)
        opened.assert_called_once()

    def test_verified_summary_diagnostic_failure_keeps_the_native_handoff(self):
        catalogue = self.catalogue()
        selected, expected, options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        payload = ("\0".join(options["argv"]) + "\0").encode("utf-8")
        with tempfile.TemporaryDirectory() as work, open("/dev/full", "wb", buffering=0) as full:
            root = Path(work)
            ARTE.write_json(root / "plan", selected)
            ARTE.write_json(root / "expected", expected)
            command = [sys.executable, "-IB", ROOT / "private-art-tracks.py", "verified-summary",
                       "--plan", root / "plan", "--expectation", root / "expected", "--options"]
            changed = dict(options, argv=["--format", "video+unselected", *options["argv"][2:]])
            for name, vector, status, output in (("matching", options, 0, payload), ("changed", changed, 65, b"")):
                with self.subTest(selector=name):
                    ARTE.write_json(root / name, vector)
                    result = subprocess.run([*command, root / name], stdout=subprocess.PIPE, stderr=full, timeout=5)
                    self.assertEqual((result.returncode, result.stdout), (status, output))

    def test_verified_summary_reports_resolved_counts_without_private_sources(self):
        catalogue = self.catalogue()
        selected, expected, options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        with tempfile.TemporaryDirectory(prefix="arte-summary-test.") as directory:
            plan_path, expected_path = Path(directory) / "plan.json", Path(directory) / "expected.json"
            ARTE.write_json(plan_path, selected)
            ARTE.write_json(expected_path, expected)
            result = subprocess.run([sys.executable, "-B", str(ROOT / "private-art-tracks.py"), "verified-summary",
                                     "--plan", str(plan_path), "--expectation", str(expected_path)], capture_output=True, text=True)
            command = [sys.executable, "-IB", str(ROOT / "private-art-tracks.py"), "verified-summary",
                       "--plan", plan_path, "--expectation", expected_path, "--options"]
            options_path = Path(directory) / "media.json"
            ARTE.write_json(options_path, options)
            media = subprocess.run([*command, options_path], capture_output=True)
            self.assertEqual(media.returncode, 0, media.stderr)
            self.assertEqual(media.stderr, result.stdout.encode("utf-8"))
            ids = [item["format_id"] for item in selected["requested_formats"]]
            self.assertEqual(media.stdout, b"--format\0" + "+".join(ids).encode("utf-8") +
                             b"\0--audio-multistreams\0--no-write-auto-subs\0--no-write-subs\0--no-embed-subs\0")
            for name, selector in (("substitute", "video+unselected"), ("reordered", "+".join(reversed(ids)))):
                with self.subTest(name=name):
                    changed = Path(directory) / name
                    ARTE.write_json(changed, dict(options, argv=["--format", selector, *options["argv"][2:]]))
                    refused = subprocess.run([*command, changed], capture_output=True)
                    self.assertEqual((refused.returncode, refused.stdout), (65, b""))
                    self.assertEqual(refused.stderr, media.stderr +
                                     b"[TRACK_SELECTION] Native format options differ from the selected tracks\n")
                    self.assertNotIn(b"https:", refused.stderr)
            reordered = dict(selected, requested_formats=selected["requested_formats"][::-1])
            with mock.patch.object(ARTE.os, "write") as writer:
                with self.assertRaisesRegex(ARTE.ArteError, "^Native format options differ from the selected tracks$"):
                    ARTE.emit_native_options(options, reordered)
                writer.assert_not_called()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("3 audio(s); 4 subtitle(s)", result.stdout)
        self.assertNotIn("https:", result.stdout + result.stderr)
        self.assertNotIn("verification pending", result.stdout)

    def test_apply_refuses_malformed_private_tracks_before_fetch(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, "all")
        cases = ("null", "missing-id", "swap", "relabel", "source", "both-labels")
        for kind, case in itertools.product(("audio", "subtitles"), cases):
            first, last = selection[kind][0], selection[kind][-1]
            self.assertNotEqual(first, last)
            with self.subTest(kind=kind, case=case), tempfile.TemporaryDirectory() as work:
                self.fetch.calls.clear()
                root = Path(work)
                changed = copy.deepcopy(catalogue)
                entries = changed["_private"][kind]
                message = "Selected private track is invalid"
                if case == "null":
                    entries[last] = None
                elif case == "missing-id":
                    del entries[last]["id"]
                elif case == "swap":
                    entries[first], entries[last] = entries[last], entries[first]
                elif case == "source":
                    for field in ("source", "source_identity", "evidence"):
                        entries[last][field] = entries[first][field]
                    message = "Track inventory changed; analyse and select the tracks again"
                else:
                    entries[last]["label"] = "Changed label"
                    if case == "both-labels":
                        next(item for item in changed[kind] if item["id"] == last)["label"] = "Changed label"
                        message = "Track inventory changed; analyse and select the tracks again"
                for key, document in (("plan", self.plan), ("catalogue", changed), ("selection", selection)):
                    ARTE.write_json(root / key, document)
                argv = ["private-art-tracks.py", "apply"]
                for key in ("plan", "catalogue", "selection", "output", "expectation", "options"):
                    argv.extend(["--" + key, str(root / key)])
                diagnostic = io.StringIO()
                previous = os.umask(0o077)
                try:
                    with mock.patch.object(ARTE, "Fetcher", return_value=self.fetch), mock.patch.object(sys, "argv", argv), \
                            contextlib.redirect_stderr(diagnostic), contextlib.redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(ARTE.main(), 65)
                finally:
                    os.umask(previous)
                self.assertEqual(output.getvalue(), "")
                self.assertEqual(diagnostic.getvalue(), f"[TRACK_SELECTION] {message}\n")
                self.assertEqual(self.fetch.calls, [])
                self.assertEqual({p.name for p in root.iterdir()}, {"plan", "catalogue", "selection"})

    def test_audio_change_blocks_every_subtitle_manifest(self):
        for field, value, diagnostic in (
            ("protocol", "https", "^Selected source is excluded or changed;"),
            ("visual_impaired", True, "^An accessibility track is forbidden by engine policy$"),
        ):
            with self.subTest(field=field):
                catalogue = self.catalogue()
                selection = ARTE.choose(catalogue, "all")
                catalogue["_private"]["audio"]["ja"]["source"][field] = value
                self.fetch.calls.clear()
                with self.assertRaisesRegex(ARTE.ArteError, diagnostic):
                    self.apply(catalogue, selection)
                self.assertEqual(self.fetch.calls, [])

    def test_each_subtitle_is_checked_before_its_manifest(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, "all")
        first, second = selection["subtitles"][:2]
        private = catalogue["_private"]
        private["subtitles"][second]["source"]["protocol"] = "m3u8"
        self.fetch.calls.clear()
        with self.assertRaisesRegex(ARTE.ArteError, "^Selected source is excluded or changed;"):
            ARTE.resolve_subtitles(private, selection, self.fetch)
        self.assertEqual(self.fetch.calls, [private["subtitles"][first]["source"]["url"]])

    def test_apply_rechecks_sources_after_resolving_subtitles(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, "all")
        received = []

        def fetch(url, headers, limit):
            if len(received) == 1:
                received[0]["Accept"] = "text/vtt"
            received.append(headers)
            return self.fetch(url, headers, limit)

        self.fetch.calls.clear()
        with self.assertRaisesRegex(ARTE.ArteError, "^Selected source is excluded or changed;"):
            ARTE.apply_selection(self.plan, catalogue, selection, fetch=fetch)
        subtitles = catalogue["_private"]["subtitles"]
        self.assertEqual(self.fetch.calls, [subtitles[key]["source"]["url"] for key in selection["subtitles"]])

    def test_matching_source_identity_does_not_override_role(self):
        catalogue = self.catalogue()
        private = catalogue["_private"]
        entry = private["subtitles"]["fr"]
        entry["evidence"]["forced"] = True
        entry["source_identity"] = ARTE.source_identity(entry["source"], entry["evidence"])
        catalogue["id"] = ARTE.catalogue_identity(self.plan, catalogue, private)
        selection = ARTE.choose(catalogue, "original-fr")
        self.fetch.calls.clear()
        with self.assertRaisesRegex(ARTE.ArteError, "^Selected source is excluded or changed;"):
            self.apply(catalogue, selection)
        self.assertEqual(self.fetch.calls, [])

    def test_subtitle_language_refusal_precedes_changed_source(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, "original-fr")
        entry = catalogue["_private"]["subtitles"]["fr"]
        entry["language_uncertain"] = True
        entry["source"]["protocol"] = "https"
        self.fetch.calls.clear()
        with self.assertRaisesRegex(ARTE.ArteError, "^Subtitle language is not reliably identified;"):
            self.apply(catalogue, selection)
        self.assertEqual(self.fetch.calls, [])

    def test_apply_binds_the_subtitle_protocol_before_fetch(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, audio_mode="auto", subtitle_mode="custom", subtitles=["fr"])
        for protocol in (None, "https", "m3u8"):
            with self.subTest(protocol=protocol):
                self.fetch.calls.clear()
                changed = copy.deepcopy(catalogue)
                source = changed["_private"]["subtitles"]["fr"]["source"]
                self.assertEqual(source.pop("protocol"), "m3u8_native")
                if protocol is not None:
                    source["protocol"] = protocol
                with self.assertRaisesRegex(ARTE.ArteError, "^Selected source is excluded or changed;"):
                    self.apply(changed, selection)
                self.assertEqual(self.fetch.calls, [])

    def test_single_native_playlist_checked_before_handoff_and_replay(self):
        catalogue = self.catalogue()
        choice = ARTE.choose(catalogue)
        url = BASE + "film_st_VO-FRA_id.m3u8"
        for count in (1, 129, 4096):
            with self.subTest(count=count):
                self.resources[url] = b"#EXTM3U\n" + b"text.vtt\n" * count + b"#EXT-X-ENDLIST\n"
                self.fetch.calls.clear()
                plan, expected, _ = self.apply(catalogue, choice)
                ARTE.validate_plan_provenance(plan, expected)
                self.assertEqual(self.fetch.calls, [url])

        for fragment in (b"#EXT-X-GAP\ntext.vtt\n", b"#EXT-X-KEY:METHOD=NONE\ntext.vtt\n",
                         b"#EXT-X-MAP:URI=init\ntext.vtt\n", b"#EXT-X-BYTERANGE:1\ntext.vtt\n",
                         b"", b"text.vtt\n" * 4097):
            with self.subTest(tag=fragment[:20], length=len(fragment)):
                self.resources[url] = b"#EXTM3U\n" + fragment + b"#EXT-X-ENDLIST\n"
                self.fetch.calls.clear()
                with self.assertRaisesRegex(ARTE.ArteError, "unsupported"):
                    self.apply(catalogue, choice)
                self.assertEqual(self.fetch.calls, [url])

        # Reproduce an older, internally consistent checkpoint written before
        # single-playlist handoff used the shared segment parser.
        self.resources[url] = b"#EXTM3U\n#EXT-X-GAP\ntext.vtt\n#EXT-X-ENDLIST\n"
        with mock.patch.object(ARTE, "subtitle_segments", return_value=[("text.vtt", False)]):
            checkpoint, expected, _ = self.apply(catalogue, choice)
        with self.assertRaisesRegex(ARTE.ArteError, "^Subtitle playlist uses an unsupported"):
            ARTE.validate_plan_provenance(checkpoint, expected)

    def test_resume_binds_the_delivered_subtitle_protocol(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, audio_mode="auto", subtitle_mode="custom", subtitles=["fr"])
        plan, expected, _ = self.apply(catalogue, selection)
        ARTE.validate_plan_provenance(plan, expected)
        self.assertEqual(plan["requested_subtitles"]["fr"]["protocol"], "m3u8_native")
        for protocol, original, error in (
                (None, False, "Subtitle transfer protocol changed"),
                ("https", False, "Subtitle transfer protocol changed"),
                (None, True, "Requested track provenance changed"),
                ("https", True, "Requested track provenance changed"),
                ("m3u8", True, "Requested track provenance changed")):
            with self.subTest(protocol=protocol, original=original):
                checkpoint = json.loads(json.dumps(plan))
                source = checkpoint["requested_subtitles"]["fr"]
                if protocol is None:
                    del source["protocol"]
                else:
                    source["protocol"] = protocol
                checkpoint["requested_downloads"][0]["requested_subtitles"]["fr"] = copy.deepcopy(source)
                checkpoint["subtitles"]["fr"] = [copy.deepcopy(source)]
                if original:
                    checkpoint["_arte_sources"]["subtitles"][0]["source"] = copy.deepcopy(source)
                updated = dict(expected, plan_digest=ARTE.canonical_digest(checkpoint))
                with self.assertRaisesRegex(ARTE.ArteError, f"^{error}$"):
                    ARTE.validate_plan_provenance(checkpoint, updated)

    def test_invalid_expected_track_records_return_a_controlled_refusal(self):
        catalogue = self.catalogue()
        plan, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        with tempfile.TemporaryDirectory(prefix="arte-expectation-test.") as directory:
            plan_path = Path(directory) / "plan.json"
            ARTE.write_json(plan_path, plan)
            for kind in ("video", "audio", "subtitles"):
                with self.subTest(kind=kind):
                    changed = copy.deepcopy(expected)
                    if kind == "video":
                        changed[kind] = None
                    else:
                        changed[kind][0] = None
                    path = Path(directory) / kind
                    ARTE.write_json(path, changed)
                    result = subprocess.run([sys.executable, "-B", str(ROOT / "private-art-tracks.py"),
                                             "verified-summary", "--plan", str(plan_path),
                                             "--expectation", str(path)], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 65)
                    self.assertEqual(result.stdout, "")
                    cause = "Expected video provenance" if kind == "video" else "Expected tracks differ"
                    self.assertIn("[TRACK_SELECTION] " + cause, result.stderr)
                    self.assertNotIn("Traceback", result.stderr)

    def test_different_modes_and_defaults_bind_resume_even_with_same_tracks(self):
        catalogue = self.catalogue()
        automatic = ARTE.choose(catalogue)
        custom = ARTE.choose(catalogue, "custom", ["ja"], ["fr"])
        one, _expected, _opts = self.apply(catalogue, automatic)
        two, _expected, _opts = self.apply(catalogue, custom)
        self.assertNotEqual(ARTE.canonical_digest(one["arte_selection"]), ARTE.canonical_digest(two["arte_selection"]))

    def test_track_language_wins_over_global_version_label(self):
        catalogue = self.catalogue()
        japanese = next(item for item in catalogue["audio"] if item["id"] == "ja")
        self.assertEqual(japanese["language"], "ja")
        self.assertTrue(japanese["original"])

    def test_unicode_ids_are_preserved_in_exact_selector(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, audios=["fr", "ja", "de"], audio_mode="custom", subtitle_mode="all")
        expected_ids = ["VF-STF-1080", "VF-STF-audio_0-français", "VF-STF-audio_0-japonais__VO_",
                        "VF-STF-audio_0-allemand"]
        selected, expected, options = self.apply(catalogue, selection)
        self.assertEqual(selected["format_id"].split("+"), expected_ids)
        self.assertEqual([item["format_id"] for item in selected["requested_formats"]], expected_ids)
        self.assertEqual(options["argv"][1], selected["format_id"])
        self.assertEqual([item["format_id"] for item in expected["audio"]], expected_ids[1:])

    def test_existing_video_quality_and_codec_are_preserved(self):
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        self.assertEqual(selected["formats"][0]["height"], 1080)
        self.assertEqual(selected["formats"][0]["vcodec"], "avc1.640028")
        self.assertEqual(expected["video"]["format_id"], "VF-STF-1080")

    def test_technical_audio_variants_collapse_by_own_track_identity(self):
        original = next(item for item in self.plan["formats"] if item.get("language") == "ja")
        self.plan["formats"].append(dict(original, format_id="VO-japonais-haut", abr=256))
        for url in (original["url"], original["url"] + "#alternate", original["url"].replace("https:", "HTTPS:") + "#alt"):
            with self.subTest(url=url):
                self.plan["formats"][-1]["url"] = url
                catalogue = self.catalogue()
                self.assertEqual(len(catalogue["audio"]), 3)
                self.assertEqual(ARTE.choose(catalogue, "all")["audio"], ["ja", "de", "fr"])
                chosen = catalogue["_private"]["audio"]["ja"]["source"]
                self.assertEqual(chosen["format_id"], "VO-japonais-haut")
                self.assertEqual(chosen["url"], url)
        # A query selects a different request, even with identical labels.
        original["name"] = self.plan["formats"][-1]["name"] = "japonais (VO)"
        for suffix in ("?edition=2#alternate", "?"):
            with self.subTest(suffix=suffix):
                url = original["url"] + suffix
                self.plan["formats"][-1]["url"] = url
                catalogue = self.catalogue()
                japanese = [(row["source"]["format_id"], row["source"]["url"])
                            for row in catalogue["_private"]["audio"].values() if row["language"] == "ja"]
                self.assertCountEqual(japanese, [(original["format_id"], original["url"]), ("VO-japonais-haut", url)])

    def test_audio_groups_retain_the_first_position_and_last_variant(self):
        plan = {"extractor_key": "ArteTV", "formats": [
            {"format_id": key, "url": BASE + "mix", "vcodec": "none", "language": "fr",
             "http_headers": {"Accept": value}} for key, value in (("one", "a"), ("two", "b"), ("three", "a"))]}
        for track_id, expected in ((None, ["three", "two"]), (1, ["three"])):
            with self.subTest(track_id=track_id):
                if track_id is not None:
                    for item in plan["formats"]:
                        item["audio_track"] = {"id": track_id}
                rows = ARTE.build_catalogue(plan, FakeFetch({}), audio_only=True)["audio"]
                self.assertEqual([row["source"]["format_id"] for row in rows], expected)

    def test_dash_audio_groups_keep_format_ids_on_a_shared_media_url(self):
        manifest = BASE + "movie.mpd"
        plan = {"extractor_key": "ArteTV", "formats": [
            {"format_id": key, "manifest_url": manifest, "url": BASE + "mix", "vcodec": "none",
             "language": "fr"} for key in ("a", "b")]}
        body = (b'<MPD><Period><AdaptationSet><Representation id="a"/><Representation id="b"/>'
                b'</AdaptationSet></Period></MPD>')
        rows = ARTE.build_catalogue(plan, FakeFetch({manifest: body}), audio_only=True)["audio"]
        self.assertEqual([row["source"]["format_id"] for row in rows], ["a", "b"])

    def test_audio_preparation_precedes_grouping_in_source_order(self):
        first, second, third = ({"format_id": key, "url": BASE + key, "vcodec": "none", "language": "fr"}
                                for key in ("one", "a+b", "three"))
        first["audio_track"] = {"id": True}
        third["http_headers"] = []
        plan = {"extractor_key": "ArteTV", "formats": [first, second, third]}
        for item, key, message in ((third, "http_headers", "Request headers are invalid"),
                                   (first, "audio_track", "Audio track grouping metadata is invalid"),
                                   (second, "format_id", "Audio format identifier is not representable")):
            with self.subTest(message=message), self.assertRaisesRegex(ARTE.ArteError, "^" + message + "$"):
                ARTE.build_catalogue(plan, FakeFetch({}), audio_only=True)
            del item[key]

    def test_audio_exclusion_checks_every_rendition_for_one_uri(self):
        manifest = self.resources[MASTER]
        extra = (b'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="other",LANGUAGE="fr",'
                 b'CHARACTERISTICS="public.accessibility.describes-video",URI="audio-fr.m3u8"\n')
        for first in (False, True):
            with self.subTest(first=first):
                self.resources[MASTER] = (manifest.replace(b"#EXTM3U\n", b"#EXTM3U\n" + extra)
                                          if first else manifest + extra)
                catalogue = self.catalogue()
                self.assertEqual(ARTE.choose(catalogue, "all")["audio"], ["ja", "de"])
                self.assertIn("audio_description", {row["role"] for row in catalogue["_private"]["excluded"]})

    def test_audio_matching_limit_precedes_the_next_format(self):
        source = next(item for item in self.plan["formats"] if item.get("language") == "fr")
        self.resources[MASTER] = b"#EXTM3U\n" + b"".join(
            f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="{n}",URI="audio-fr.m3u8"\n'.encode() for n in range(128))
        self.plan["formats"] = [dict(source, format_id=str(i)) for i in range(16)]
        self.plan["formats"].append({"vcodec": "none", "url": "ftp://example.invalid/bad"})
        with self.assertRaisesRegex(ARTE.ArteError, r"^Source requires an HTTP\(S\) URL"):
            self.catalogue()
        # One unmatched format adds exactly one entry after the 16 x 128 matches.
        self.plan["formats"].insert(-1, dict(source, url=BASE + "extra.m3u8"))
        with self.assertRaisesRegex(ARTE.ArteError, "^Audio matching exceeds its limit$"):
            self.catalogue()

    def add_audio(self, name, characteristic, suffix):
        item = dict(next(item for item in self.plan["formats"] if item.get("language") == "fr"),
                    format_id="VF-audio-" + suffix, url=BASE + suffix + ".m3u8")
        self.plan["formats"].append(item)
        self.resources[MASTER] += (f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio_0",LANGUAGE="fr",NAME="{name}",CHARACTERISTICS="{characteristic}",URI="{suffix}.m3u8"\n').encode()

    def test_all_excludes_comfort_and_description(self):
        self.add_audio("français (confort audio)", "public.accessibility.enhances-speech-intelligibility", "comfort")
        self.add_audio("français (audiodescription)", "public.accessibility.describes-video", "description")
        catalogue = self.catalogue()
        self.assertEqual(ARTE.choose(catalogue, "all")["audio"], ["ja", "de", "fr"])
        self.assertIn({"kind": "audio", "id": "VF-audio-description", "role": "audio_description"},
                      catalogue["_private"]["excluded"])
        self.assertIn({"kind": "audio", "id": "VF-audio-comfort", "role": "audio_comfort"},
                      catalogue["_private"]["excluded"])
        self.assertEqual(len(catalogue["_private"]["excluded"]), 3)

    def test_multilingual_accessibility_evidence_is_track_local(self):
        names = {
            "fr": ("Sourds et malentendants", "confort audio", "Audio-description"),
            "de": ("Für Gehörlose und Schwerhörige", "Klare Sprache", "Hörfilm"),
            "en": ("Deaf and hard of hearing", "Enhanced dialogue", "Audio description"),
            "es": ("Para personas con discapacidad auditiva", "Voz clara", "Audiodescripción"),
            "it": ("Per sordi e ipo udenti", "Dialoghi chiari", "Audiodescrizione"),
            "pl": ("Dla osób niesłyszących", "Wyraźna mowa", "Audiodeskrypcja"),
        }
        markers = (
            ("subtitle", "hearing_impaired", "hearing_impaired", "describes-music-and-sound", "x_st_VA-MAL_7.m3u8"),
            ("audio", "audio_comfort", "audio_comfort", "enhances-speech-intelligibility", "p_aud_VOF-FRA_2_37_CA.m3u8"),
            ("audio", "audio_description", "visual_impaired", "describes-video", "p_aud_VAAUD-AUD_3_44.m3u8"),
        )
        for locale, labels in names.items():
            spoken = "de" if locale == "fr" else "fr"
            for label, (kind, expected, flag, characteristic, filename) in zip(labels, markers, strict=True):
                crossed = unicodedata.normalize("NFD", label.upper().replace(" ", " –_ "))
                for evidence in ({"name": label}, {"audio_track": {"displayName": f"({crossed})"}},
                                 {"roles": ["main", {"value": flag}]}, {"metadata": {flag: True}},
                                 {"resource_path": "/" + filename}, {"format_id": "VF-STF-audio_0-" + crossed},
                                 {"hls": {"ROLE": "main", "NAME": label, "LANGUAGE": spoken,
                                          "CHARACTERISTICS": "public.accessibility." + characteristic}},
                                 {"hls": {"CHARACTERISTICS": "public.accessibility." + characteristic}}):
                    with self.subTest(locale=locale, kind=kind, evidence=evidence):
                        self.assertEqual(ARTE.role_of({"language": spoken, "default": True, "forced": True,
                                                      **evidence}, kind), (expected, False))

    def test_adapted_track_labels_and_ordinary_language_homonyms(self):
        for kind, role, labels in (
            ("subtitle", "hearing_impaired", ("Sottotitoli accessibili", "Persone sorde", "Difficoltà uditive",
                                               "Accessible subtitles", "Dificultades auditivas",
                                               "Sous-titres adaptés", "Napisy dla słabosłyszących")),
            ("audio", "audio_comfort", ("Klare Sprache", "Enhanced audio intelligibility", "Intelligibilité renforcée",
                                          "Diálogo mejorado", "Audio chiaro", "Wzmocnione dialogi")),
            ("audio", "audio_description", ("Hörfilm", "Avec audiodescription", "Audio-described",
                                              "AD – Deutsch", "Audiodescrizione", "Z audiodeskrypcją"))):
            for label in labels:
                with self.subTest(label=label):
                    self.assertEqual(ARTE.role_of({"name": label}, kind)[0], role)
        for lang in ("fr-CA", "sme", "mal", "sdh"):
            for kind, role in (("audio", "main"), ("subtitle", "full")):
                with self.subTest(lang=lang, kind=kind):
                    self.assertEqual(ARTE.role_of({"language": lang, "name": lang}, kind)[0], role)
        for marker in ("fr-SME", "de-SDH", "es_acc", "fr-CA-acc", "en-MAL"):
            for evidence in ({"language": marker.lower(), "name": marker},
                             {"hls": {"LANGUAGE": marker, "NAME": marker}},
                             {"resource_path": "/vod/track_" + marker + ".vtt"},
                             {"format_id": marker}):
                with self.subTest(marker=marker, evidence=evidence):
                    self.assertEqual(ARTE.role_of(evidence, "subtitle"), ("hearing_impaired", False))
        for lang in ("sme-NO", "sdh-IQ", "mal-IN", "ca", "fr-CA", "fr-AD", "en-CC"):
            with self.subTest(regional=lang):
                self.assertEqual(ARTE.role_of({"language": lang, "name": lang}, "subtitle"), ("full", False))
                code_only = {"language": lang, "format_id": lang, "resource_path": "/vod/" + lang + ".vtt"}
                self.assertEqual(ARTE.role_of(code_only, "subtitle"), ("full", False))
                self.assertEqual(ARTE.role_of(dict(code_only, role="SDH"), "subtitle")[0], "hearing_impaired")
        for code in ("VF-STMF", "VA-STMA"):
            self.assertEqual(ARTE.role_of({"format_id": code + "-audio_0-Français"}, "audio")[0], "main")

    def test_role_markers_and_rendered_sdh_titles(self):
        self.assertEqual(ARTE.role_of({"title": "« AD »"}, "audio"), ("audio_description", False))
        self.assertEqual(ARTE.role_of({"roles": "main, original"}, "audio"), ("main", True))
        for suffix, role in (("", "full"), (" (variant 0123456789)", "full"), (" SDH", "hearing_impaired")):
            with self.subTest(suffix=suffix):
                track = {"language": "sdh", "title": "sdh — full subtitles" + suffix}
                self.assertEqual(ARTE.role_of(track, "subtitle"), (role, False))
        for key, role in (("sdhé", "hearing_impaired"), ("ſDH", "hearing_impaired"), ("sdhx", "full")):
            with self.subTest(key=key):
                evidence = ARTE.own_evidence({"url": BASE + "document.vtt", key: True})
                self.assertEqual(ARTE.role_of(evidence, "subtitle"), (role, False))

    def test_markers_are_scoped_to_their_technical_context(self):
        for marker in ("VF-STMF", "VA-STMA", "STSM", "STMF", "STMA", "SDH", "SME", "MAL", "VF-MAL", "VA-MAL"):
            with self.subTest(marker=marker):
                self.assertEqual(ARTE.role_of({"role": marker}, "subtitle")[0], "hearing_impaired")
        for marker in ("VFAUD", "VAAUD", "AD", "description", "audio_description", "audio-description"):
            self.assertEqual(ARTE.role_of({"roles": ["original", marker]}, "audio"), ("audio_description", False))
        for marker in ("audio_comfort", "comfort", "enhanced-audio-intelligibility", "clear speech", "Hörkomfort"):
            self.assertEqual(ARTE.role_of({"roles": ["default", marker]}, "audio"), ("audio_comfort", False))
        for code, role in (("1", "audio_description"), ("2", "audio_comfort"), ("8", "audio_comfort")):
            descriptor = {"schemeIdUri": "urn:tva:metadata:cs:AudioPurposeCS:2007", "value": code}
            self.assertEqual(ARTE.role_of({"accessibility": [descriptor]}, "audio")[0], role)
            self.assertEqual(ARTE.role_of({"accessibility": [{"value": code}]}, "audio")[0], "main")
        for lang in ("fr-CA", "fr-AD", "mal", "sme", "ca", "cc", "en", "en-CC", "de-AT", "es-419"):
            with self.subTest(language=lang):
                source = {"url": BASE + "movie_CA.m3u8?version=VFAUD", "language": lang,
                          "format_note": "audiodescription [VFAUD]", "format_id": "VF-STMF-audio_0-VO",
                          "audio_description": False, "hearing_impaired": 0}
                self.assertEqual(ARTE.role_of(ARTE.own_evidence(source), "audio")[0], "main")
                self.assertEqual(ARTE.role_of({"language": lang, "role": "forced",
                                              "hls": {"CHARACTERISTICS": "public.accessibility.transcribes-spoken-dialog"}},
                                             "subtitle"), ("forced", False))

    def test_exclusion_precedes_alias_collapse_and_reaches_every_choice(self):
        for key in ("de-forced", "de-acc"):
            with self.subTest(key=key):
                self.plan, self.resources = raw_fixture()
                self.fetch = FakeFetch(self.resources)
                resource = self.plan["subtitles"]["de-forced"][1]
                self.plan["subtitles"].setdefault(key, []).append(dict(resource, roles=["forced"]))
                self.plan["subtitles"]["de-forced"].append(dict(resource, hearing_impaired=True))
                self.add_audio("Französisch (Audiodeskription)", "public.accessibility.describes-video", "ad")
                self.add_audio("Französisch (Klare Sprache)", "public.accessibility.enhances-speech-intelligibility", "ca")
                catalogue = self.catalogue()
                visible = ARTE.public_catalogue(catalogue)
                self.assertEqual({row["id"] for row in visible["audio"]}, {"ja", "de", "fr"})
                self.assertEqual({row["id"] for row in visible["subtitles"]}, {"de", "de-forced", "fr", "fr-forced"})
                for choice in (ARTE.choose(visible), ARTE.choose(visible, "all"),
                               ARTE.choose(visible, "custom", ["fr"], ["de-forced"])):
                    selected, expected, _ = self.apply(catalogue, choice)
                    ARTE.validate_plan_provenance(selected, expected)
                    self.assertTrue(all(track["role"] == "main" for track in expected["audio"]))
                    self.assertNotIn("VA-MAL", json.dumps(selected["subtitles"]))
                self.assertFalse(any("VA-MAL" in url for url in self.fetch.calls))
                for identifier in ("fr-description", "fr-comfort"):
                    with self.assertRaisesRegex(ARTE.ArteError, "unavailable or excluded"):
                        ARTE.choose(visible, "custom", [identifier], [])
                ordinary = ARTE.choose(visible, "custom", ["fr"], [])
                selected, expected, _ = self.apply(catalogue, ordinary)
                selected["requested_formats"][1]["visual_impaired"] = True
                expected["plan_digest"] = ARTE.canonical_digest(selected)
                with self.assertRaisesRegex(ARTE.ArteError, "forbidden"):
                    ARTE.validate_plan_provenance(selected, expected)
                for document in (catalogue, expected):
                    document["policy"] = "arte-no-hearing-impaired-v1"
                with self.assertRaisesRegex(ARTE.ArteError, "obsolete"):
                    ARTE.choose(catalogue, "all")
                with self.assertRaisesRegex(ARTE.ArteError, "does not match"):
                    ARTE.validate_plan_provenance(selected, expected)

    def test_dash_shared_descriptors_are_read_once_and_copied_per_representation(self):
        manifest = b"""<MPD><Period><AdaptationSet>
          <Role value="main"/><Representation id="first"><Label>Local</Label></Representation>
          <Label>Shared</Label><Representation id="second"/>
        </AdaptationSet></Period></MPD>"""
        with mock.patch.object(ARTE, "text_value", wraps=ARTE.text_value) as checked:
            roles = ARTE.dash_roles(manifest)
        self.assertEqual(checked.call_args_list.count(mock.call("Shared")), 1)
        self.assertEqual(roles["first"], roles["second"] + [{"label": "Local"}])
        roles["first"][0]["Role"]["value"] = "description"
        self.assertEqual(roles["second"], [{"Role": {"schemeIdUri": "", "value": "main"}},
                                           {"label": "Shared"}])

    def test_dash_descriptor_limit_combines_both_scopes(self):
        prefix = b"<MPD><Period><AdaptationSet>" + b"<Label>A</Label>" * ARTE.MAX_TRACKS
        suffix = b"</AdaptationSet></Period></MPD>"
        first = b'<Representation id="first"/>'
        second = b'<Representation id="second"><Role value="main"/></Representation>'
        self.assertEqual(len(ARTE.dash_roles(prefix + first + suffix)["first"]), ARTE.MAX_TRACKS)
        with self.assertRaisesRegex(ARTE.ArteError, "Too many DASH descriptors"):
            ARTE.dash_roles(prefix + first + second + suffix)
        # Preserve identity checks before processing unused group descriptors.
        excess = prefix + b"<Label>Too many</Label>"
        self.assertEqual(ARTE.dash_roles(excess + suffix), {})
        with self.assertRaisesRegex(ARTE.ArteError, "identity is ambiguous"):
            ARTE.dash_roles(excess + b'<Representation id=""/>' + suffix)
        with self.assertRaisesRegex(ARTE.ArteError, "invalid text"):
            ARTE.dash_roles(excess + b"<Representation/>" + suffix)

    def test_dash_descriptors_inherit_only_within_their_adaptation_set(self):
        manifest = BASE + "movie.mpd"
        self.plan["formats"] = [
            {"url": manifest, "manifest_url": manifest, "vcodec": "none", "language": "fr",
             "format_id": key} for key in ("ordinary", "described", "comfort", "original")]
        self.plan["subtitles"] = {"fr": [
            {"url": manifest, "manifest_url": manifest, "format_id": key, "ext": "vtt"}
            for key in ("ordinary_sub", "sdh")]}
        self.resources[manifest] = b"""<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period>
          <AdaptationSet><Role value="main"/>
            <Representation id="ordinary"/>
            <Representation id="described"><Role value="description"/></Representation>
            <Representation id="original"><Label>Version originale</Label></Representation>
          </AdaptationSet>
          <AdaptationSet><Accessibility schemeIdUri="urn:tva:metadata:cs:AudioPurposeCS:2007" value="8"/>
            <Representation id="comfort"/>
          </AdaptationSet>
          <AdaptationSet><Representation id="ordinary_sub"/><Representation id="sdh">
            <Role schemeIdUri="urn:mpeg:dash:role:2011" value="caption"/>
          </Representation></AdaptationSet>
        </Period></MPD>"""
        catalogue = self.catalogue()
        self.assertEqual({row["role"] for row in catalogue["_private"]["excluded"]},
                         {"hearing_impaired", "audio_comfort", "audio_description"})
        for kind, allowed in (("audio", {"ordinary", "original"}), ("subtitles", {"ordinary_sub"})):
            self.assertEqual({i["source"]["format_id"] for i in catalogue["_private"][kind].values()}, allowed)
        self.assertEqual(self.fetch.calls, [manifest])
        ordinary = self.plan["subtitles"]["fr"][0]
        second = dict(ordinary, format_id="other_sub")
        for keys in (("und", "fr"), ("fr", "und")):
            with self.subTest(dash_aliases=keys):
                plan = dict(self.plan, subtitles={key: [ordinary.copy()] for key in keys})
                plan["subtitles"]["de"] = [second]
                fetch = FakeFetch({manifest: self.resources[manifest].replace(
                    b'<Representation id="ordinary_sub"/>',
                    b'<Representation id="ordinary_sub"/><Representation id="other_sub"/>')})
                result = ARTE.build_catalogue(plan, fetch)
                self.assertEqual(fetch.calls, [manifest])
                self.assertCountEqual([row["id"] for row in result["subtitles"]], ["fr", "de"])
                self.assertEqual(result["_private"]["quarantined"], [])
        # A fragment on the master must not spread a rejected role to
        # unrelated representations served by the same HTTP request.
        marked = manifest + "#period"
        plan = copy.deepcopy(self.plan)
        for entry in [*plan["formats"], *plan["subtitles"]["fr"]]:
            entry["manifest_url"] = marked
            entry["url"] = marked
        fetch = FakeFetch({marked: self.resources[manifest]})
        with self.subTest(master="fragment"):
            visible = ARTE.build_catalogue(plan, fetch)
            self.assertEqual(fetch.calls, [marked])
            self.assertCountEqual([row["source"]["format_id"] for row in visible["_private"]["audio"].values()],
                                  ["ordinary", "original"])
            self.assertEqual([row["source"]["format_id"] for row in visible["_private"]["subtitles"].values()],
                             ["ordinary_sub"])
        # A second spelling must share the same evidence, including the
        # rejected roles. Retain the selected source's exact replay URL.
        for entry in [*plan["formats"][1:], *plan["subtitles"]["fr"]]:
            entry["manifest_url"] = manifest
        fetch = FakeFetch({marked: self.resources[manifest]})
        visible = ARTE.build_catalogue(plan, fetch)
        self.assertEqual(fetch.calls, [marked])
        audio = {row["source"]["format_id"]: row["source"]["manifest_url"]
                 for row in visible["_private"]["audio"].values()}
        self.assertEqual(audio, {"ordinary": marked, "original": manifest})
        self.assertEqual([row["source"]["format_id"] for row in visible["_private"]["subtitles"].values()],
                         ["ordinary_sub"])
        self.plan["formats"][0]["format_id"] = "unattributed"
        with self.assertRaisesRegex(ARTE.ArteError, "bind the track"):
            self.catalogue()
        self.resources[manifest] = b'<!DOCTYPE MPD [<!ENTITY x "x">]><MPD/>'
        with self.assertRaisesRegex(ARTE.ArteError, "Unsafe DASH"):
            self.catalogue()

    def test_audio_fragment_alias_keeps_master_role(self):
        self.add_audio("Französisch", "public.accessibility.describes-video", "neutral")
        self.plan["formats"][-1]["url"] += "#other-name"
        catalog = self.catalogue()
        self.assertEqual(ARTE.choose(catalog, "all")["audio"], ["ja", "de", "fr"])
        self.assertIn({"kind": "audio", "id": "VF-audio-neutral", "role": "audio_description"},
                      catalog["_private"]["excluded"])

    def test_short_titles_are_not_language_codes(self):
        for lang in ("sme", "mal", "sdh", "fr-CA"):
            self.plan["subtitles"][lang] = [{"url": BASE + "document-" + str(len(self.plan["subtitles"])) + ".vtt"}]
        chosen = ARTE.choose(self.catalogue(), "all")
        self.assertTrue({"sme", "mal", "sdh", "fr-ca"}.issubset(chosen["subtitles"]))
        for label in ("SME – Français", "Deutsch [SME] 2", "Polski SME"):
            self.assertEqual(ARTE.role_of({"NAME": label}, "subtitle"), ("hearing_impaired", False))
        for kind, token, role in (("subtitle", "SME", "hearing_impaired"),
                                  ("audio", "AD", "audio_description")):
            for field in ("NAME", "title"):
                self.assertEqual(ARTE.role_of({field: token}, kind), (role, False))
                self.assertEqual(ARTE.role_of({"LANGUAGE": token}, kind),
                                 ("main" if kind == "audio" else "full", False))

    def test_mixed_accessibility_key_and_fragment_alias(self):
        for suffix in ("acc", "SDH", "sme"):
            with self.subTest(suffix=suffix):
                plan, resources = raw_fixture()
                ordinary, adapted = plan["subtitles"].pop("de-forced")
                plan["subtitles"]["de-" + suffix] = [ordinary, adapted]
                plan["subtitles"]["de"].append(dict(adapted, url=adapted["url"] + "#alias"))
                catalogue = ARTE.build_catalogue(plan, FakeFetch(resources))
                sources = catalogue["_private"]["subtitles"]
                self.assertEqual(sources["de-forced"]["source"]["url"], ordinary["url"])
                self.assertNotIn(adapted["url"], json.dumps(sources))

    def test_audio_plan_requires_an_audio_codec_on_the_chosen_track(self):
        """A format with no video can explicitly lack audio too."""
        audio = next(item for item in self.plan["formats"] if item.get("language") == "ja")
        audio["acodec"] = "none"
        self.plan["requested_downloads"] = [dict(audio, filename="/private/example.mp4")]
        reason = r"^Audio selection lacks a usable local format\Z"
        with self.assertRaisesRegex(ARTE.ArteError, reason):
            ARTE.audio_plan(self.plan, self.fetch)

    def test_audio_replay_rechecks_the_role_of_the_bound_track(self):
        """A matching replay must independently satisfy the audio policy."""
        plan = ARTE.audio_plan(self.plan, self.fetch)
        track = plan["formats"][0]
        track["visual_impaired"] = plan["visual_impaired"] = True
        binding = plan["arte_audio_selection"]
        binding["source_identity"] = ARTE.source_identity(track, binding["evidence"])
        root = {k: v for k, v in plan.items()
                if k not in ("webpage_url", "original_url", "formats", "requested_downloads")}
        replay = dict(root, formats=[root], requested_downloads=[{}])
        reason = r"^An accessibility track is forbidden by engine policy\Z"
        with self.assertRaisesRegex(ARTE.ArteError, reason):
            ARTE.check_audio_replay(plan, replay)

    def test_no_accessibility_fallback_in_audio_only_or_video(self):
        self.add_audio("Commentaire", "public.accessibility.describes-video", "described")
        excluded = self.plan["formats"][-1]
        self.plan["requested_downloads"] = [{**excluded, "filename": "/private/example.mp4"}]
        self.plan["title"] = "Audiodescription – Klare Sprache"
        selected = ARTE.audio_plan(self.plan, self.fetch)
        self.assertEqual(len(selected["formats"]), 1)
        self.assertEqual(selected["formats"][0]["language"], "ja")
        self.assertNotIn(excluded["url"], json.dumps(selected))
        replay = {k: v for k, v in selected.items() if k not in ("webpage_url", "original_url")}
        replay["formats"] = [{k: v for k, v in replay.items() if k not in ("formats", "requested_downloads")}]
        ARTE.check_audio_replay(selected, replay)
        for previous in ("track-local-accessibility-v4", "track-local-accessibility-v5",
                         "track-local-accessibility-v6", "track-local-accessibility-v7",
                         "track-local-accessibility-v8", "track-local-accessibility-v9"):
            with self.subTest(previous=previous):
                outdated, old_replay = copy.deepcopy((selected, replay))
                # Both views agree. Only the admission policy is obsolete.
                outdated["arte_audio_selection"]["catalogue_policy"] = previous
                self.assertEqual(old_replay["formats"][0]["arte_audio_selection"], outdated["arte_audio_selection"])
                with self.assertRaisesRegex(ARTE.ArteError, "Audio replay is obsolete"):
                    ARTE.check_audio_replay(outdated, old_replay)
        for change in ({"visual_impaired": True}, {"url": excluded["url"]}):
            altered = copy.deepcopy(selected)
            altered["formats"][0].update(change)
            with self.assertRaisesRegex(ARTE.ArteError, "obsolete or differs|forbidden"):
                ARTE.check_audio_replay(altered, replay)
        replay["formats"].append(excluded)
        with self.assertRaisesRegex(ARTE.ArteError, "obsolete or differs"):
            ARTE.check_audio_replay(selected, replay)
        self.plan["formats"] = [excluded]
        for action in (ARTE.build_catalogue, ARTE.audio_plan):
            with self.assertRaisesRegex(ARTE.ArteError, "No admissible audio"):
                action(self.plan, self.fetch)

    def test_ambiguous_ordinary_audio_mixes_remain_distinct(self):
        original = next(item["format_id"] for item in self.plan["formats"] if item.get("language") == "fr")
        self.add_audio("français (mix cinéma)", "tv.arte.audio.version.vf-fra", "cinema")
        catalogue = self.catalogue()
        french = [item for item in catalogue["audio"] if item["language"] == "fr"]
        self.assertEqual(len(french), 2)
        formats = {catalogue["_private"]["audio"][row["id"]]["source"]["format_id"] for row in french}
        self.assertTrue(formats == {original, "VF-audio-cinema"}, "Expected a distinct choice for each French mix")
        self.assertEqual(len({item["label"] for item in french}), 2, "French mixes need distinct visible labels")
        self.assertTrue(all("variant" in item["label"] for item in french))

        # Without a master, the extractor alone supplies the grouping keys.
        # Distinct requests must not collapse because True == 1 == 1.0.
        first, second = [dict(item) for item in self.plan["formats"] if item.get("language") == "fr"]
        for item in (first, second):
            del item["manifest_url"]
        plan = {"extractor_key": "ArteTV", "formats": [first, second]}
        fetch = FakeFetch({})
        for left, right, expected in ((1, 1, ["VF-audio-cinema"]), (1, "1", [original, "VF-audio-cinema"]),
                                      (None, None, [original, "VF-audio-cinema"]), ("", "", [original, "VF-audio-cinema"]),
                                      (0, 0, [original, "VF-audio-cinema"])):
            with self.subTest(left=left, right=right):
                first["audio_track"] = {"id": left}
                second["audio_track"] = {"id": right}
                rows = ARTE.build_catalogue(plan, fetch, audio_only=True)["audio"]
                self.assertEqual([row["source"]["format_id"] for row in rows], expected)
        first["audio_track"] = {"id": 1}
        for field in ("id", "track-name", "source-name"):
            for value in (True, False, 1.0, [], {}, ["mix"], {"text": "mix"}):
                with self.subTest(field=field, value=value):
                    second["audio_track"] = {"id": 1}
                    second.pop("name", None)
                    if field == "source-name":
                        second["name"] = value
                    else:
                        second["audio_track"]["name" if field == "track-name" else "id"] = value
                    with self.assertRaisesRegex(ARTE.ArteError, r"^Audio track grouping metadata is invalid\Z"):
                        ARTE.build_catalogue(plan, fetch, audio_only=True)
        self.assertEqual(fetch.calls, [])

    def test_explicit_hearing_role_metadata(self):
        item = next(item for item in self.plan["formats"] if item.get("language") == "de")
        item["roles"] = ["hearing_impaired"]
        self.assertNotIn("de", [item["id"] for item in self.catalogue()["audio"]])

    def test_legacy_raw_subtitle_names_and_mal_path_fallback(self):
        for item in self.plan["formats"]:
            item.pop("manifest_url", None)
        self.plan["subtitles"]["en-SDH"] = [{"url": BASE + "english.vtt", "ext": "vtt"}]
        catalogue = self.catalogue()
        self.assertIn("de-forced", [item["id"] for item in catalogue["subtitles"]])
        self.assertNotIn("en", [item["id"] for item in catalogue["subtitles"]])
        self.assertEqual({item["id"] for item in catalogue["_private"]["excluded"]}, {"de-acc", "en-acc"})

    def test_raw_subtitle_key_keeps_its_region_separate_from_its_role(self):
        for item in self.plan["formats"]:
            item.pop("manifest_url", None)
        for key, declared, expected, excluded in (
                ("pt-BR", None, ("pt-br", "full", "pt-br"), []),
                ("fr-CA-forced", None, ("fr-ca", "forced", "fr-ca-forced"), []),
                ("spa-419", None, ("es-419", "full", "es-419"), []),
                ("pt_BR-forced", None, ("pt-br", "forced", "pt-br-forced"), []),
                ("de-forced", None, ("de", "forced", "de-forced"), []),
                ("fr-CA-acc", None, None, ["fr-ca-acc"]),
                ("fr-CA-SDH", None, None, ["fr-ca-acc"]),
                ("fr-commentary", None, ("fr", "full", "fr"), []),
                ("pt-BR", "pt-PT", ("pt-pt", "full", "pt-pt"), [])):
            with self.subTest(key=key, declared=declared):
                source = {"url": BASE + "caption.vtt", "ext": "vtt"}
                if declared is not None:
                    source["language"] = declared
                self.plan["subtitles"] = {key: [source]}
                catalogue = self.catalogue()
                visible = ARTE.public_catalogue(catalogue)["subtitles"]
                self.assertEqual([(item["language"], item["role"], item["id"]) for item in visible],
                                 [] if expected is None else [expected])
                self.assertEqual([item["id"] for item in catalogue["_private"]["excluded"]
                                  if item["kind"] == "subtitle"], excluded)
                self.assertEqual(self.fetch.calls, [])

    def test_public_catalogue_contains_no_sources(self):
        catalogue = self.catalogue()
        for kind in ("audio", "subtitles"):
            catalogue[kind][0]["source"] = {"private_fixture": "sentinel-private-catalogue"}
        public = ARTE.public_catalogue(catalogue)
        self.assertNotIn("https:", json.dumps(public))
        self.assertNotIn("sentinel-private-catalogue", json.dumps(public))
        self.assertNotIn("_private", public)
        self.assertEqual(ARTE.choose(public, "original-fr")["audio"], ["ja"])

    def test_serialized_catalogue_requires_canonical_fields(self):
        catalogue = ARTE.public_catalogue(self.catalogue())
        for field, value in (("version", True), ("version", 1.0), ("id", int("7" * 64))):
            with self.subTest(field=field, value=value), self.assertRaises(ARTE.ArteError):
                ARTE.validate_catalogue(dict(catalogue, **{field: value}))
        for kind in ("audio", "subtitles"):
            for value in (None, False, "", "FRA", "fr_CA"):
                with self.subTest(kind=kind, value=value):
                    changed = copy.deepcopy(catalogue)
                    changed[kind][0]["language"] = value
                    with self.assertRaises(ARTE.ArteError):
                        ARTE.validate_catalogue(changed)
            changed = copy.deepcopy(catalogue)
            del changed[kind][0]["language"]
            with self.subTest(kind=kind, missing=True), self.assertRaises(ARTE.ArteError):
                ARTE.validate_catalogue(changed)
            with self.subTest(kind=kind, label="empty"):
                changed = copy.deepcopy(catalogue)
                changed[kind][0]["label"] = ""
                with self.assertRaisesRegex(ARTE.ArteError, "^Catalogue track label is empty$"):
                    ARTE.choose(changed, "all")

    def test_cli_refuses_null_audio_language_before_publication(self):
        catalogue = ARTE.public_catalogue(self.catalogue())
        catalogue["audio"][0]["language"] = None
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / "catalogue.json", Path(directory) / "selection.json"
            ARTE.write_json(source, catalogue)
            result = subprocess.run([sys.executable, "-IB", str(ROOT / "private-art-tracks.py"), "select",
                                     "--catalogue", source, "--output", output], capture_output=True)
            self.assertEqual(result.returncode, 65)
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"[TRACK_SELECTION] Catalogue track language", result.stderr)
            self.assertNotIn(b"Traceback", result.stderr)
            self.assertRaises(FileNotFoundError, output.lstat)

    def test_gui_requires_complete_choice_records(self):
        source = (ROOT / "download-video-gui.sh").read_text(encoding="utf-8")
        entrypoint = 'main "$@"\n'
        self.assertTrue(source.endswith(entrypoint))
        self.assertEqual(source.count("arte_gui_catalogue() {"), 1)
        # Keep the actual validator, selection updates and final handoff.
        # Truncate a successful response at a valid ID or a plausible row count.
        script = source[:-len(entrypoint)].replace("arte_gui_catalogue() {", "emit_catalogue() {") + r'''
SCRIPT_DIR=$1
TEMP_DIR=$2
FAULT=$3
ARTE_CATALOG_FILE="$TEMP_DIR/catalogue.json"
ARTE_SELECTION_FILE="$TEMP_DIR/selection.json"
LOG_FILE="$TEMP_DIR/live.log"
wait_for_arte_catalogue() { :; }
show_error() { printf '%s\n' "$1" >&2; }
show_error_with_log() { exit 71; }
run_zenity_capture() {
    case $1 in
        selected_audio) printf -v "$1" '%s' 'ja|fr' ;;
        selected_subtitles) printf -v "$1" '%s' 'fr|de-forced' ;;
        *) exit 72 ;;
    esac
    ZENITY_STATUS=0
}
arte_gui_catalogue() {
    local rows_fault=rows
    [[ -z $selected_audio ]] || rows_fault=second-rows
    if [[ $1 == rows && $FAULT == "$rows_fault" && ! -e $TEMP_DIR/sent ]]; then
        emit_catalogue "$@" >"$TEMP_DIR/complete" || exit 73
        head -z -n 10 -- "$TEMP_DIR/complete" | tee -- "$TEMP_DIR/sent" || exit 74
    elif [[ $1 == choice && $3 == "$FAULT" ]]; then
        emit_catalogue "$@" >"$TEMP_DIR/complete" || exit 73
        head -c 9 -- "$TEMP_DIR/complete" | tee -- "$TEMP_DIR/sent" || exit 74
    else
        emit_catalogue "$@"
    fi
}
select_arte_tracks
'''
        catalogue = ARTE.public_catalogue(self.catalogue())
        for fault, answer, label in (("none", b"", b""), ("rows", b"ja", b"catalogue"),
                                     ("second-rows", b"ja|fr", b"selection"),
                                     ("audio", b"ja|fr", b"audio"),
                                     ("subtitles", b"fr|de-forced", b"subtitle")):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                ARTE.write_json(work / "catalogue.json", catalogue)
                result = subprocess.run(["bash", "-s", "--", ROOT, work, fault], input=script.encode("utf-8"),
                                        capture_output=True, timeout=10)
                handoff = work / "selection.json"
                if fault == "none":
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                    self.assertRaises(FileNotFoundError, (work / "sent").lstat)
                    selected = json.loads(handoff.read_bytes())
                    self.assertEqual((selected["audio"], selected["subtitles"]), (["ja", "fr"], ["fr", "de-forced"]))
                    self.assertEqual((selected["audio_mode"], selected["subtitle_mode"]), ("custom", "custom"))
                elif fault in ("rows", "second-rows"):
                    fields = (work / "complete").read_bytes().split(b"\0")
                    # Without the marker check the second kind would be dropped, leaving 5 + 4 fields.
                    self.assertEqual((fields[0], fields[9], fields[-1]), (answer, b"audio", b"\xff"))
                    self.assertEqual((work / "sent").read_bytes(), b"\0".join(fields[:10]) + b"\0")
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (65, b"", b"The track " + label + b" is invalid. Analyze the programme again.\n"))
                    self.assertRaises(FileNotFoundError, handoff.lstat)
                else:
                    self.assertEqual((work / "complete").read_bytes(), b"custom\0" + answer + b"\0\xff")
                    self.assertEqual((work / "sent").read_bytes(), b"custom\0" + answer.split(b"|")[0])
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (65, b"", b"Choose available " + label + b" tracks without duplicate entries.\n"))
                    self.assertRaises(FileNotFoundError, handoff.lstat)

    def test_gui_rejects_inconsistent_track_state_before_rows_and_choice(self):
        source = (ROOT / "download-video-gui.sh").read_text(encoding="utf-8")
        start = "<<'PY_ARTE_GUI'\n"
        self.assertEqual(source.count(start), 1)
        program, end, _ = source.split(start, 1)[1].partition("\nPY_ARTE_GUI\n")
        self.assertTrue(end)
        labels, = [ast.literal_eval(node.value) for node in ast.parse(program).body
                   if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                   and node.targets[0].id == "messages"]
        self.assertEqual(labels.keys(), ARTE.MESSAGE_TEXT.keys())
        catalogue = ARTE.public_catalogue(self.catalogue())
        selection = ARTE.choose(catalogue)
        self.assertEqual((selection["audio"], selection["subtitles"]), (["ja"], ["fr"]))
        public = json.dumps(catalogue)
        initial = json.dumps(selection)
        notice = "original_audio_unknown"
        cases = {
            "valid": (public, initial),
            "fractional-version": (public, json.dumps(dict(selection, version=2.0))),
            "extra-field": (public, json.dumps(dict(selection, obsolete=True))),
            "unknown-message": (public, json.dumps(dict(selection, messages=["private-sentinel"]))),
            "misleading-message": (public, json.dumps(dict(selection, messages=[notice]))),
            "partial-all-audio": (public, json.dumps(dict(selection, audio_mode="all"))),
            "forced-automatic": (public, json.dumps(dict(selection, subtitles=["fr-forced"],
                                                        default_subtitle="fr-forced"))),
            "repeated-message": (public, json.dumps(dict(selection, messages=[notice, notice]))),
            "disabled-with-tracks": (public, json.dumps(dict(selection, subtitle_mode="none"))),
            "duplicate-mode": (public, '{"subtitle_mode":"none",' + initial[1:]),
            "duplicate-policy": ('{"policy":"obsolete",' + public[1:], initial),
            "overflow": ('{"extra":1e999,' + public[1:], initial),
            "too-deep": (public, "[" * 2000 + "]" * 2000),
        }
        with tempfile.TemporaryDirectory() as directory:
            inventory, state, answer = (Path(directory) / x for x in ("catalogue", "state", "answer"))
            for path in (inventory, state, answer):
                path.touch(mode=0o600)
            answer.write_bytes(b"ja")
            for case, (catalogue_text, state_text) in cases.items():
                inventory.write_text(catalogue_text, encoding="utf-8")
                state.write_text(state_text, encoding="utf-8")
                for mode, tail in (("rows", []), ("choice", ["audio", str(answer)])):
                    with self.subTest(case=case, mode=mode):
                        result = subprocess.run(
                            [sys.executable, "-I", "-B", "-", str(ROOT / "private-art-tracks.py"),
                             str(inventory), mode, str(state), *tail],
                            input=program.encode("utf-8"), capture_output=True, timeout=5)
                        if case == "valid":
                            self.assertEqual((result.returncode, result.stderr), (0, b""))
                            if mode == "rows":
                                self.assertEqual(result.stdout.split(b"\0")[:5], [b"ja", b"fr", b"ja", b"fr", b""])
                                self.assertTrue(result.stdout.endswith(b"\0\xff"))
                            else:
                                self.assertEqual(result.stdout, b"custom\0ja\0\xff")
                        else:
                            self.assertEqual(result.returncode, 65)
                            self.assertEqual(result.stdout, b"")
                            self.assertEqual(result.stderr, b"Error: invalid track catalogue or selection; "
                                             b"analyze the programme again.\n")

    def test_serialized_versions_require_json_integers(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue)
        plan, expected, options = self.apply(catalogue, selection)
        with self.assertRaises(ARTE.ArteError) as refused:
            ARTE.validate_selection(catalogue, dict(selection, version=2.0))
        self.assertTrue(str(refused.exception) == "Selection schema is invalid or obsolete; select the tracks again",
                        "Unexpected rejection of the selection version")
        with self.assertRaises(ARTE.ArteError) as refused:
            ARTE.validate_plan_provenance(plan, dict(expected, version=True))
        self.assertTrue(str(refused.exception) == "Executed plan does not match the validation expectation",
                        "Unexpected rejection of the expectation version")
        plan["arte_selection"]["version"] = 2.0
        with self.assertRaises(ARTE.ArteError) as refused:
            ARTE.validate_plan_provenance(plan, dict(expected, plan_digest=ARTE.canonical_digest(plan)))
        self.assertTrue(str(refused.exception) == "Selection provenance is obsolete or invalid",
                        "Unexpected rejection of the plan binding version")
        options_output = "\0".join([*options["argv"], ""]).encode("utf-8")
        commands = (
            ("options", "--options", options, options_output, b"[TRACK_SELECTION] Native transfer options are invalid\n"),
            ("subtitle-languages", "--expected", expected, b"fr\n", b"[TRACK_SELECTION] Subtitle expectation is invalid\n"),
        )
        with tempfile.TemporaryDirectory() as directory:
            for name, flag, document, valid_output, refusal in commands:
                cases = ((1, 0, valid_output, b""), (True, 65, b"", refusal), (1.0, 65, b"", refusal))
                for index, (version, status, stdout, stderr) in enumerate(cases):
                    with self.subTest(command=name, version_type=type(version).__name__):
                        path = Path(directory) / f"{name}-{index}.json"
                        ARTE.write_json(path, dict(document, version=version))
                        result = subprocess.run([sys.executable, "-IB", str(ROOT / "private-art-tracks.py"),
                                                 name, flag, path], capture_output=True)
                        self.assertEqual(result.returncode, status)
                        self.assertTrue(result.stdout == stdout, "Unexpected ARTE version command output")
                        self.assertTrue(result.stderr == stderr, "Unexpected ARTE version command diagnostic")
                        if name == "subtitle-languages" and status == 0:
                            for encoding in ("utf-16", "cp037"):
                                with self.subTest(encoding=encoding):
                                    emitted = subprocess.run(
                                        [sys.executable, "-B", str(ROOT / "private-art-tracks.py"), name, flag, path],
                                        env=dict(os.environ, PYTHONIOENCODING=encoding), capture_output=True, timeout=5)
                                    self.assertEqual((emitted.returncode, emitted.stdout, emitted.stderr), (0, b"fr\n", b""))
            empty = Path(directory) / "none.json"
            ARTE.write_json(empty, dict(expected, subtitles=[]))
            args = [str(ROOT / "private-art-tracks.py"), "subtitle-languages", "--expected", str(empty)]
            emitted = subprocess.run([sys.executable, "-B", *args], env=dict(os.environ, PYTHONIOENCODING="cp037"),
                                     capture_output=True, timeout=5)
            self.assertEqual((emitted.returncode, emitted.stdout, emitted.stderr), (0, b"\n", b""))
            output = mock.Mock(spec=io.TextIOWrapper)
            output.fileno.return_value = 1
            selected = Path(directory) / "selected.json"
            ARTE.write_json(selected, expected)
            args[-1] = str(selected)
            for stream in (output, None):
                diagnostic = io.StringIO()
                previous = os.umask(0o077)
                try:
                    with (self.subTest(available=stream is not None), mock.patch.object(sys, "argv", args),
                          contextlib.redirect_stdout(stream), contextlib.redirect_stderr(diagnostic),
                          mock.patch.object(os, "write", return_value=1) as writer):
                        self.assertEqual(ARTE.main(), 65)
                        if stream is None:
                            writer.assert_not_called()
                        else:
                            writer.assert_called_once_with(1, b"fr\n")
                        self.assertEqual(diagnostic.getvalue(), "[TRACK_SELECTION] Unable to read or create private "
                                         "track state; analyse and select again.\n")
                finally:
                    os.umask(previous)

    def test_subtitle_languages_rejects_a_missing_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            expected = Path(directory) / "expected.json"
            ARTE.write_json(expected, {"version": 1, "policy": ARTE.POLICY,
                                       "subtitles": [{"id": "fr"}, None, {"id": "de"}]})
            result = subprocess.run([sys.executable, "-IB", str(ROOT / "private-art-tracks.py"),
                                     "subtitle-languages", "--expected", expected], capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (65, b"", b"[TRACK_SELECTION] Subtitle identifiers are invalid\n"))

    def test_unmatched_extra_subtitle_is_not_silently_dropped(self):
        self.plan["subtitles"]["en"] = [{"url": BASE + "english.vtt", "ext": "vtt"}]
        self.assertIn("en", [item["id"] for item in self.catalogue()["subtitles"]])

    def test_old_selection_rejected_after_inventory_change(self):
        catalogue = self.catalogue()
        selection = ARTE.choose(catalogue, "all")
        selection["catalogue_id"] = "0" * 64
        with self.assertRaisesRegex(ARTE.ArteError, "inventory changed"):
            self.apply(catalogue, selection)

    def test_unavailable_format_between_catalogue_and_execution(self):
        catalogue = self.catalogue()
        self.plan["formats"].pop()
        with self.assertRaisesRegex(ARTE.ArteError, "source plan changed"):
            self.apply(catalogue, ARTE.choose(catalogue, "all"))

    def test_replay_checks_video_source_and_expected_format_ids(self):
        catalogue = self.catalogue()
        selected, expected, _ = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        for case in ("missing", "exchanged", "format-id"):
            with self.subTest(case=case):
                saved = json.loads(json.dumps(selected))
                updated = copy.deepcopy(expected)
                sources = saved["_arte_sources"]
                if case == "missing":
                    del sources["video"]["source"]
                elif case == "exchanged":
                    sources["video"]["source"] = sources["audio"][0]["source"]
                else:
                    updated["video"]["format_id"] = "another-video"
                updated["plan_digest"] = ARTE.canonical_digest(saved)
                with self.assertRaisesRegex(ARTE.ArteError, "^Video provenance changed$"):
                    ARTE.validate_plan_provenance(saved, updated)

        self.assertGreater(len(expected["audio"]), 1)
        for index in range(len(expected["audio"])):
            with self.subTest(audio=index):
                altered = copy.deepcopy(expected)
                altered["audio"][index]["format_id"] = "another-audio"
                with self.assertRaisesRegex(ARTE.ArteError, "^Requested track provenance changed$"):
                    ARTE.validate_plan_provenance(selected, altered)

    def test_replay_checks_executed_audio_before_subtitles(self):
        catalogue = self.catalogue()
        plan, expected, _ = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        expected["subtitles"][0]["title"] = "Changed subtitle"
        for change, error in (({"visual_impaired": True}, "An accessibility track is forbidden"),
                              ({"url": BASE + "changed.m3u8"}, "Requested track provenance changed"),
                              ({"duration": 20}, "Expected component duration changed")):
            with self.subTest(change=change):
                frozen = json.loads(json.dumps(plan))
                for table in (frozen["formats"], frozen["requested_formats"],
                              frozen["requested_downloads"][0]["requested_formats"]):
                    table[-1].update(change)
                updated = dict(expected, plan_digest=ARTE.canonical_digest(frozen))
                with self.assertRaisesRegex(ARTE.ArteError, "^" + error):
                    ARTE.validate_plan_provenance(frozen, updated)

    def test_selected_durations_and_replay_use_the_same_source(self):
        for label, delta, seconds in (("inherit", {}, 18), ("override", {"duration": 12}, 12),
                                      ("unknown", {"duration": None}, None),
                                      ("limit", {"duration": 9_000_000_000}, 9_000_000_000)):
            with self.subTest(case=label):
                plan, resources = raw_fixture()
                plan["requested_downloads"][0].update(delta)
                fetch = FakeFetch(resources)
                catalogue = ARTE.build_catalogue(plan, fetch)
                selected, expected, _ = ARTE.apply_selection(plan, catalogue, ARTE.choose(catalogue, "all"), fetch)
                self.assertEqual(selected["duration"], seconds)
                self.assertEqual(expected["video"]["duration"], seconds)
                self.assertEqual([row["duration"] for row in expected["audio"]], [seconds] * 3)
                ARTE.validate_plan_provenance(selected, expected)
                if seconds is None:
                    del expected["video"]["duration"]
                    with self.assertRaisesRegex(ARTE.ArteError, "^Expected component duration changed;"):
                        ARTE.validate_plan_provenance(selected, expected)

        for seconds in (9_000_000_001, 9_000_000_000.5):
            with self.subTest(download=seconds):
                plan, resources = raw_fixture()
                plan["requested_downloads"][0]["duration"] = seconds
                fetch = FakeFetch(resources)
                catalogue = ARTE.build_catalogue(plan, fetch)
                choice = ARTE.choose(catalogue, audio_mode="auto", subtitle_mode="none")
                with self.assertRaisesRegex(ARTE.ArteError, "^Component duration is outside the supported range$"):
                    ARTE.apply_selection(plan, catalogue, choice, fetch)

        # A true Boolean compares equal to a one-second float in Python.
        self.plan["requested_downloads"][0]["requested_formats"][0]["duration"] = 1
        for item in self.plan["formats"]:
            if item.get("vcodec") == "none":
                item["duration"] = 1
        catalogue = self.catalogue()
        selected, expected, _ = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        self.assertEqual(expected["video"]["duration"], 1)
        self.assertEqual([row["duration"] for row in expected["audio"]], [1] * 3)
        ARTE.validate_plan_provenance(selected, expected)
        for index in range(4):
            for change in ("missing", None, True, 2):
                with self.subTest(index=index, change=change):
                    altered = copy.deepcopy(expected)
                    target = altered["video"] if index == 0 else altered["audio"][index - 1]
                    if change == "missing":
                        del target["duration"]
                    else:
                        target["duration"] = change
                    with self.assertRaisesRegex(ARTE.ArteError, "^Expected component duration changed;"):
                        ARTE.validate_plan_provenance(selected, altered)

        for seconds in (9_000_000_001, 9_000_000_000.5, 10**400):
            with self.subTest(stored=seconds):
                oversized = json.loads(json.dumps(selected))
                oversized["_arte_sources"]["video"]["source"]["duration"] = seconds
                updated = dict(expected, plan_digest=ARTE.canonical_digest(oversized))
                with self.assertRaisesRegex(ARTE.ArteError, "^Component duration is outside the supported range$"):
                    ARTE.validate_plan_provenance(oversized, updated)

        for origin in ("stored", "executed"):
            for kind in ("audio", "video"):
                with self.subTest(origin=origin, kind=kind):
                    frozen = json.loads(json.dumps(selected))
                    held = frozen["_arte_sources"]
                    if origin == "stored":
                        row = held["video"] if kind == "video" else held["audio"][-1]
                        row["source"]["duration"] = 2
                    else:
                        for table in (frozen["formats"], frozen["requested_formats"],
                                      frozen["requested_downloads"][0]["requested_formats"]):
                            table[0 if kind == "video" else -1]["duration"] = 2
                    updated = dict(expected, plan_digest=ARTE.canonical_digest(frozen))
                    with self.assertRaisesRegex(ARTE.ArteError, "^Expected component duration changed;"):
                        ARTE.validate_plan_provenance(frozen, updated)

    def test_final_provenance_is_bound_to_exact_plan(self):
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        ARTE.validate_plan_provenance(selected, expected)
        selected["requested_formats"][1]["url"] += "?different-source=1"
        with self.assertRaisesRegex(ARTE.ArteError, "does not match"):
            ARTE.validate_plan_provenance(selected, expected)

    def test_selection_errors_precede_executed_component_errors(self):
        catalogue = self.catalogue()
        plan, expected, _ = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        for bad_message, missing_audio in ((True, False), (False, True), (True, True)):
            with self.subTest(bad_message=bad_message, missing_audio=missing_audio):
                changed = copy.deepcopy(plan)
                selection = changed["arte_selection"]["selection"]
                if bad_message:
                    selection["messages"] = ["unknown"]
                if missing_audio:
                    changed["requested_downloads"][0]["requested_formats"].pop()
                updated = dict(expected, selection_digest=ARTE.canonical_digest(selection),
                               plan_digest=ARTE.canonical_digest(changed))
                message = "Selection messages are invalid" if bad_message else "Executed component count changed"
                with self.assertRaisesRegex(ARTE.ArteError, f"^{message}$"):
                    ARTE.validate_plan_provenance(changed, updated)

    def test_expected_labels_cannot_relabel_frozen_sources(self):
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        for kind in ("audio", "subtitles"):
            for field, replacement in (("language", "it"), ("title", "Unrelated track")):
                with self.subTest(kind=kind, field=field):
                    altered = copy.deepcopy(expected)
                    altered[kind][0][field] = replacement
                    self.assertEqual(altered["plan_digest"], expected["plan_digest"])
                    with self.assertRaisesRegex(ARTE.ArteError, "labels differ from frozen source"):
                        ARTE.validate_plan_provenance(selected, altered)

    def test_replay_binds_frozen_rows_to_ordered_track_ids(self):
        catalogue = self.catalogue()
        selected, expected, _ = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        ARTE.validate_plan_provenance(selected, expected)
        for kind, field in itertools.product(("audio", "subtitles"), ("id", "source", "source_identity")):
            with self.subTest(kind=kind, field=field):
                changed = copy.deepcopy(selected)
                rows = changed["_arte_sources"][kind]
                self.assertNotEqual(rows[0][field], rows[-1][field])
                rows[0][field], rows[-1][field] = rows[-1][field], rows[0][field]
                updated = dict(expected, plan_digest=ARTE.canonical_digest(changed))
                with self.assertRaisesRegex(ARTE.ArteError, "^Requested track provenance changed$"):
                    ARTE.validate_plan_provenance(changed, updated)

        one, reference, _ = self.apply(catalogue, ARTE.choose(catalogue, "custom", ["ja"], []))
        one["_arte_sources"]["audio"].append(selected["_arte_sources"]["audio"][1])
        reference["plan_digest"] = ARTE.canonical_digest(one)
        with self.assertRaisesRegex(ARTE.ArteError, "^Track provenance count changed$"):
            ARTE.validate_plan_provenance(one, reference)

    def test_consistent_digest_cannot_hide_missing_selected_subtitle(self):
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "original-fr"))
        selected["_arte_sources"]["subtitles"] = []
        selected["requested_subtitles"] = {}
        selected["requested_downloads"][0]["requested_subtitles"] = {}
        expected["subtitles"] = []
        expected["plan_digest"] = ARTE.canonical_digest(selected)
        with self.assertRaisesRegex(ARTE.ArteError, "differ from the explicit selection"):
            ARTE.validate_plan_provenance(selected, expected)

    def test_old_resume_cannot_reintroduce_excluded_source(self):
        catalogue = self.catalogue()
        selected, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        selected["_arte_sources"]["subtitles"][0]["evidence"]["hearing_impaired"] = True
        expected["plan_digest"] = ARTE.canonical_digest(selected)
        with self.assertRaisesRegex(ARTE.ArteError, "forbidden"):
            ARTE.validate_plan_provenance(selected, expected)

    def test_selection_changes_resume_binding(self):
        catalogue = self.catalogue()
        one, _expected, _opts = self.apply(catalogue, ARTE.choose(catalogue, "original-fr"))
        all_tracks, _expected, _opts = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        none, _expected, _opts = self.apply(catalogue, ARTE.choose(catalogue, "custom", ["ja"], []))
        self.assertEqual(len({ARTE.canonical_digest(item["arte_selection"]) for item in (one, all_tracks, none)}), 3)

    def test_selector_metacharacters_rejected_without_rewriting(self):
        self.plan["formats"][-1]["format_id"] = "français+all"
        with self.assertRaisesRegex(ARTE.ArteError, "identifier"):
            self.catalogue()

    def test_resource_replay_has_exact_selected_sources(self):
        self.plan["requested_downloads"][0]["requested_formats"][0].update(
            webpage_url=BASE + "page", original_url=BASE + "original")
        catalogue = self.catalogue()
        plan, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        replay = copy.deepcopy(plan)
        replay.pop("webpage_url", None)
        replay.pop("original_url", None)
        replay["formats"] = [{key: value for key, value in item.items() if key not in ("webpage_url", "original_url")}
                             for item in plan["requested_formats"]]
        ARTE.check_replay(plan, replay, expected)
        for location in ("root", "download"):
            with self.subTest(location=location):
                changed = copy.deepcopy(replay)
                # Keep the effective duration unchanged when testing the root alone.
                changed["requested_downloads"][0]["duration"] = plan["duration"]
                row = changed if location == "root" else changed["requested_downloads"][0]
                row["duration"] = 2
                with self.assertRaisesRegex(ARTE.ArteError, "^Native replay duration differs from the selected plan$"):
                    ARTE.check_replay(plan, changed, expected)
        replay["formats"][1]["url"] = BASE + "forbidden-comfort-audio.m3u8"
        with self.assertRaisesRegex(ARTE.ArteError, "inventory differs"):
            ARTE.check_replay(plan, replay, expected)

    def test_native_replay_preserves_json_types(self):
        self.plan.update(duration=1, is_live=False)
        for row in self.plan["formats"]:
            row.update(duration=1, is_live=False)
        catalogue = self.catalogue()
        video, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        audio = ARTE.audio_plan(self.plan, self.fetch)
        for mode, plan in (("video", video), ("audio", audio)):
            replay = {k: v for k, v in plan.items() if k not in ("webpage_url", "original_url")}
            root = ARTE.selected_root(plan)
            replay["formats"] = [{k: v for k, v in row.items() if k not in ("webpage_url", "original_url")}
                                 for row in root.get("requested_formats", [root])]
            replay = json.loads(json.dumps(replay))
            if mode == "video":
                ARTE.check_replay(plan, replay, expected)
                paths = [("requested_formats", 0), ("formats", 0), ("requested_downloads", 0, "requested_formats", 0),
                         ("_arte_sources", "video", "source"), ()]
            else:
                ARTE.check_audio_replay(plan, replay)
                paths = [(), ("formats", 0)]
            for path in paths:
                for key, replacement in (("duration", True), ("duration", 1.0), ("is_live", 0)):
                    with self.subTest(mode=mode, path=path, key=key, replacement=replacement):
                        changed = copy.deepcopy(replay)
                        target = changed
                        for part in path:
                            target = target[part]
                        self.assertIs(type(target[key]), int if key == "duration" else bool)
                        self.assertEqual(target[key], replacement)
                        target[key] = replacement
                        if mode == "video":
                            with self.assertRaisesRegex(ARTE.ArteError, "Native replay"):
                                ARTE.check_replay(plan, changed, expected)
                        else:
                            with self.assertRaisesRegex(ARTE.ArteError, "Audio replay"):
                                ARTE.check_audio_replay(plan, changed)
            if mode == "video":
                for path in ((), ("requested_downloads", 0)):
                    with self.subTest(live_flag=path):
                        changed = copy.deepcopy(replay)
                        target = changed if not path else changed["requested_downloads"][0]
                        target["is_live"] = True
                        with self.assertRaisesRegex(ARTE.ArteError, "Native replay"):
                            ARTE.check_replay(plan, changed, expected)

    def test_resource_replay_preserves_bounded_unicode(self):
        # Exercise the actual resource writer with a scaled byte budget.
        # A compact selection fits. Escaping every supplementary character
        # can overflow the reader before provenance checks even start.
        for mode in ("video", "audio"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(ARTE, "MAX_JSON", 64 * 1024):
                root = Path(tmp)
                original, resources = raw_fixture()
                fetch = FakeFetch(resources)
                original["title"] = "\U0001F3AC" * 5200
                original["requested_downloads"][0]["filename"] = str(root / "media.mkv")
                if mode == "audio":
                    selected = ARTE.audio_plan(original, fetch)
                else:
                    inventory = ARTE.build_catalogue(original, fetch)
                    selected, wanted, _ = ARTE.apply_selection(original, inventory, ARTE.choose(inventory, "all"), fetch=fetch)
                ARTE.write_json(root / "plan", selected)
                request = root / "request"
                request.touch(mode=0o600)
                request.write_bytes(b"https://example.invalid/fixture")
                info = root.stat()
                result = subprocess.run(
                    [sys.executable, "-IB", str(ROOT / "private-aria2-plan.py"), "resource-plan",
                     "--plan", root / "plan", "--state", root / "state", "--url-file", request,
                     "--output-dir", root, "--final-output-dir", root,
                     "--final-output-identity", f"{info.st_dev}:{info.st_ino}", "--mode", mode],
                    capture_output=True, timeout=10)
                self.assertEqual((result.returncode, result.stderr), (0, b""))
                self.assertIn(b"exclusive ", result.stdout)
                frozen = root / "transfer-plan.json"
                self.assertLessEqual(frozen.stat().st_size, ARTE.MAX_JSON)
                replay = ARTE.read_json(frozen)
                self.assertEqual(replay["title"], original["title"])
                if mode == "audio":
                    ARTE.check_audio_replay(selected, replay)
                else:
                    ARTE.check_replay(selected, replay, wanted)

    def test_replay_rejects_malformed_selected_components(self):
        catalogue = self.catalogue()
        plan, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        replay = copy.deepcopy(plan)
        replay.pop("webpage_url", None)
        replay.pop("original_url", None)
        for malformed in (None, {}, [None]):
            with self.subTest(components=malformed):
                replay["requested_downloads"][0]["requested_formats"] = malformed
                with self.assertRaisesRegex(ARTE.ArteError, "components"):
                    ARTE.check_replay(plan, replay, expected)

    def test_replay_cannot_restore_subtitle_or_extraction_fallback(self):
        catalogue = self.catalogue()
        plan, expected, _options = self.apply(catalogue, ARTE.choose(catalogue, "all"))
        replay = copy.deepcopy(plan)
        replay["webpage_url"] = "https://www.arte.tv/fr/videos/synthetic"
        with self.assertRaisesRegex(ARTE.ArteError, "must not re-extract"):
            ARTE.check_replay(plan, replay, expected)
        replay.pop("webpage_url")
        for field in ("requested_subtitles", "subtitles"):
            with self.subTest(root_field=field):
                changed = json.loads(json.dumps(replay))
                changed["requested_downloads"][0][field] = copy.deepcopy(changed[field])
                changed[field] = {}
                with self.assertRaisesRegex(ARTE.ArteError, "subtitle or selection provenance changed"):
                    ARTE.check_replay(plan, changed, expected)
        replay["requested_downloads"][0]["requested_subtitles"]["de-acc"] = {"url": BASE + "film_st_VA-MAL_id.m3u8"}
        with self.assertRaisesRegex(ARTE.ArteError, "provenance changed"):
            ARTE.check_replay(plan, replay, expected)


class PrivateHandoffTests(unittest.TestCase):

    def test_gui_private_track_state_reads_to_eof_and_preserves_read_error(self):
        source = (ROOT / "download-video-gui.sh").read_text()
        start = "<<'PY_ARTE_GUI'\n"
        self.assertEqual(source.count(start), 1)
        fragment = source.split(start, 1)[1].split("\nPY_ARTE_GUI\n", 1)[0]
        declaration, = [node for node in ast.parse(fragment).body
                        if isinstance(node, ast.FunctionDef) and node.name == "read_private"]
        namespace = {"os": os, "stat": stat}
        exec(compile(ast.Module(body=[declaration], type_ignores=[]), "PY_ARTE_GUI", "exec"), namespace)
        read_private = namespace["read_private"]
        real_read, real_close = os.read, os.close
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "selection"
            text = '{"langue":"français","choix":["fr"]}'
            path.write_text(text, encoding="utf-8")
            path.chmod(0o600)
            alias = path.with_name("alias")
            alias.hardlink_to(path)
            with self.subTest(case="shared-inode"), self.assertRaisesRegex(ValueError, "^unsafe private track state$"):
                read_private(path)
            alias.unlink()
            for failure in ("none", "read", "close", "both"):
                with self.subTest(failure=failure):
                    calls, closes = [], []
                    first = OSError(errno.EIO, "controlled read error")
                    last = OSError(errno.EBADF, "controlled close error")
                    def reading(fd, count):
                        calls.append(fd)
                        if failure in ("read", "both"):
                            raise first
                        return real_read(fd, min(count, 5))
                    def closing(fd):
                        closes.append(fd)
                        real_close(fd)
                        if failure in ("close", "both"):
                            raise last
                    with (mock.patch.object(os, "read", side_effect=reading),
                          mock.patch.object(os, "close", side_effect=closing)):
                        if failure == "none":
                            self.assertEqual(read_private(path), text)
                        else:
                            with self.assertRaises(OSError) as caught:
                                read_private(path)
                            self.assertIs(caught.exception, last if failure == "close" else first)
                            self.assertEqual(getattr(caught.exception, "__notes__", []),
                                             [f"Private track close also failed (errno {errno.EBADF})."]
                                             if failure == "both" else [])
                    self.assertTrue(calls)
                    self.assertEqual(set(calls), set(closes))
                    self.assertEqual(len(closes), 1)
                    with self.assertRaises(OSError) as closed:
                        os.fstat(closes[0])
                    self.assertEqual(closed.exception.errno, errno.EBADF)

            pending = ValueError("already handled by the caller")
            close_error = OSError(errno.EIO, "controlled close in existing handler")
            def close_after_success(fd):
                real_close(fd)
                raise close_error
            try:
                raise pending
            except ValueError:
                with (mock.patch.object(os, "close", side_effect=close_after_success),
                      self.assertRaises(OSError) as caught):
                    read_private(path)
                self.assertIs(caught.exception, close_error)
                self.assertFalse(hasattr(pending, "__notes__"))

            for size in (65536, 65537):
                with self.subTest(growing_to=size):
                    path.write_bytes(b"")
                    reads = []
                    def growing(fd, requested):
                        if not reads:
                            path.write_bytes(b"x" * size)
                        chunk = real_read(fd, min(4096, requested))
                        reads.append((requested, len(chunk)))
                        return chunk
                    with mock.patch.object(os, "read", side_effect=growing):
                        if size == 65536:
                            self.assertEqual(read_private(path), "x" * size)
                            self.assertEqual(reads[-1], (1, 0))
                        else:
                            with self.assertRaisesRegex(ValueError, "^oversized private track state$"):
                                read_private(path)
                            self.assertEqual(reads[-1], (1, 1))

    def test_json_nonce_and_collision_cleanup_keep_the_primary_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "existing"
            path.write_bytes(b"initial")
            primary = OSError(errno.EIO, "controlled nonce failure")
            with (mock.patch.object(ARTE.secrets, "token_hex", side_effect=primary),
                  mock.patch.object(ARTE, "private_parent") as parent,
                  self.assertRaises(OSError) as caught):
                ARTE.write_json(path, {})
            self.assertIs(caught.exception, primary)
            parent.assert_not_called()

            parent_fd = os.open(directory, os.O_DIRECTORY)
            actual_open, actual_close = os.open, os.close
            opened, closed = [parent_fd], []
            def opening(*args, **kwargs):
                fd = actual_open(*args, **kwargs)
                opened.append(fd)
                return fd
            def closing(fd):
                actual_close(fd)
                closed.append(fd)
                if fd == parent_fd:
                    raise OSError(errno.EIO, "controlled late close")
            try:
                with (mock.patch.object(ARTE, "private_parent", return_value=parent_fd),
                      mock.patch.object(os, "open", side_effect=opening),
                      mock.patch.object(os, "close", side_effect=closing),
                      mock.patch.object(os, "unlink", side_effect=OSError(errno.EACCES, "controlled unlink")) as unlink_stage,
                      self.assertRaises(OSError) as caught):
                    ARTE.write_json(path, {})
                self.assertEqual(caught.exception.errno, errno.EEXIST)
                self.assertCountEqual(opened, closed)
                self.assertEqual(caught.exception.__notes__, [
                    f"Private staging cleanup also failed (errno {errno.EACCES}).",
                    f"Private state descriptor cleanup also failed (errno {errno.EIO}).",
                ])
                self.assertEqual(path.read_bytes(), b"initial")
                remaining = list(path.parent.glob(".arte-state-*"))
                self.assertEqual(len(remaining), 1)
                unlink_stage.assert_called_once_with(remaining[0].name, dir_fd=parent_fd)
            finally:
                for fd in set(opened) - set(closed):
                    actual_close(fd)

    def test_json_short_writes_and_a_replaced_staging_leaf(self):
        real_write = os.write
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "complete"
            with mock.patch.object(os, "write", side_effect=lambda fd, data: real_write(fd, data[:2])) as write:
                ARTE.write_json(path, {"x": "value"})
            self.assertGreater(write.call_count, 1)
            self.assertEqual(json.loads(path.read_bytes()), {"x": "value"})
            path.unlink()
            with (mock.patch.object(os, "write", return_value=0) as write,
                  self.assertRaises(ARTE.ArteError) as caught):
                ARTE.write_json(path, {})
            write.assert_called_once()
            self.assertEqual(str(caught.exception), "Private state write made no progress")
            self.assertRaises(FileNotFoundError, path.lstat)
            self.assertEqual(list(path.parent.glob(".arte-state-*")), [])

            primary = OSError(errno.ENOSPC, "controlled writeback failure")
            def replace_stage(_fd):
                stage, = path.parent.glob(".arte-state-*")
                stage.rename(path.parent / "moved")
                stage.write_bytes(b"replacement")
                raise primary
            with mock.patch.object(os, "fsync", side_effect=replace_stage), self.assertRaises(OSError) as caught:
                ARTE.write_json(path, {})
            self.assertIs(caught.exception, primary)
            self.assertRaises(FileNotFoundError, path.lstat)
            stage, = path.parent.glob(".arte-state-*")
            self.assertEqual(stage.read_bytes(), b"replacement")

    def test_json_late_data_close_does_not_consume_a_reused_fd(self):
        actual_open, actual_close = os.open, os.close
        staging_fd = reused_fd = None
        def opening(name, *args, **kwargs):
            nonlocal staging_fd
            fd = actual_open(name, *args, **kwargs)
            if isinstance(name, str) and name.startswith(".arte-state-"):
                staging_fd = fd
            return fd
        primary = OSError(errno.EIO, "controlled late close")
        def closing(fd):
            nonlocal reused_fd
            actual_close(fd)
            if fd == staging_fd and reused_fd is None:
                reused_fd = actual_open(os.devnull, os.O_RDONLY)
                raise primary
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state"
            try:
                with (mock.patch.object(os, "open", side_effect=opening),
                      mock.patch.object(os, "close", side_effect=closing), self.assertRaises(OSError) as caught):
                    ARTE.write_json(path, {})
                self.assertIs(caught.exception, primary)
                self.assertIsNotNone(reused_fd)
                self.assertEqual(reused_fd, staging_fd)
                os.fstat(reused_fd)
                self.assertRaises(FileNotFoundError, path.lstat)
                self.assertEqual(list(path.parent.glob(".arte-state-*")), [])
            finally:
                if reused_fd is not None:
                    actual_close(reused_fd)

    def test_close_faults_release_owned_directory_and_json_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input"
            path.write_bytes(b"{}")
            path.chmod(0o600)
            real_open, real_close = os.open, os.close
            for operation in ("directory", "file", "missing"):
                with self.subTest(operation=operation), contextlib.ExitStack() as cleanup:
                    owned, attempts = [], []
                    primary = OSError(errno.EIO, "post-close failure")

                    def opening(*args, **kwargs):
                        fd = real_open(*args, **kwargs)
                        owned.append(fd)
                        return fd

                    def closing(fd):
                        attempts.append(fd)
                        real_close(fd)
                        if len(attempts) == 1:
                            raise primary

                    def release():
                        for fd in set(owned) - set(attempts):
                            real_close(fd)

                    cleanup.callback(release)
                    with (mock.patch.object(os, "open", side_effect=opening),
                          mock.patch.object(os, "close", side_effect=closing), self.assertRaises(OSError) as caught):
                        if operation == "directory":
                            ARTE.private_parent(path)
                        else:
                            with mock.patch.object(ARTE, "private_parent",
                                                   side_effect=lambda _: opening(temporary, os.O_DIRECTORY)):
                                ARTE.read_json(path if operation == "file" else path.with_name("absent"))
                    if operation == "missing":
                        self.assertEqual(caught.exception.errno, errno.ENOENT)
                    else:
                        self.assertIs(caught.exception, primary)
                    self.assertCountEqual(owned, attempts)

    def test_private_json_atomic_no_overwrite_and_symlink_refusal(self):
        with tempfile.TemporaryDirectory(prefix="arte-tracks-test.") as directory:
            path = Path(directory) / "state.json"
            ARTE.write_json(path, {"version": 1})
            self.assertEqual(ARTE.read_json(path), {"version": 1})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError) as collision:
                ARTE.write_json(path, {"version": 2})
            self.assertEqual(collision.exception.errno, errno.EEXIST)
            self.assertEqual(ARTE.read_json(path), {"version": 1})
            alias = Path(directory) / "alias.json"
            alias.symlink_to(path)
            with self.assertRaises(OSError) as nofollow:
                ARTE.read_json(alias)
            self.assertEqual(nofollow.exception.errno, errno.ELOOP)
            self.assertFalse(list(Path(directory).glob(".arte-state-*")))

    def test_apply_validates_selected_format_objects_before_video_filter(self):
        plan, _ = raw_fixture()
        video, audio = plan["requested_downloads"][0]["requested_formats"]
        for source in (video, audio):
            source.pop("manifest_url")
        plan["formats"] = [video, audio]
        plan["subtitles"] = {}
        cases = [
            ("objects", {"requested_formats": [video, audio]}, True),
            ("omitted", {}, True),
            ("null", {"requested_formats": None}, True),
            ("empty-list", {"requested_formats": []}, True),
            ("first-integer", {"requested_formats": [1]}, False),
            ("last-integer", {"requested_formats": [video, 1]}, False),
            ("object", {"requested_formats": {"bad": 1}}, False),
            ("empty-text", {"requested_formats": ""}, False),
        ]
        for label, selected, valid in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory(prefix="arte-delta.") as directory:
                root = Path(directory)
                plan["requested_downloads"] = [{**video, **selected}]
                ARTE.write_json(root / "plan", plan)
                command = [sys.executable, "-IB", str(ROOT / "private-art-tracks.py")]
                for step in (["catalogue", "--plan", "plan", "--output", "catalogue"],
                             ["select", "--catalogue", "catalogue", "--audio-mode", "auto",
                              "--subtitle-mode", "none", "--output", "selection"]):
                    prepared = subprocess.run(command + step, cwd=root, capture_output=True)
                    self.assertEqual(prepared.returncode, 0, prepared.stderr)
                apply = command + [
                    "apply", "--plan", "plan", "--catalogue", "catalogue", "--selection", "selection",
                    "--output", "applied", "--expectation", "expected", "--options", "options",
                ]
                if label == "objects":
                    for collision in ("expected", "options"):
                        with self.subTest(collision=collision):
                            folder = root / ("collision-" + collision)
                            folder.mkdir(mode=0o700)
                            occupied = folder / collision
                            occupied.write_bytes(b"other")
                            args = [str(folder / arg) if arg in ("applied", "expected", "options") else arg
                                    for arg in apply]
                            with occupied.open("rb") as held:
                                refused = subprocess.run(args, cwd=root, capture_output=True)
                                self.assertEqual((refused.returncode, refused.stdout), (65, b""))
                                self.assertEqual(refused.stderr, b"[TRACK_SELECTION] Unable to read or create private "
                                                                 b"track state; analyse and select again.\n")
                                self.assertTrue(os.path.samestat(os.fstat(held.fileno()), occupied.lstat()))
                                self.assertEqual(occupied.read_bytes(), b"other")
                                self.assertRaises(FileNotFoundError, (folder / "applied").lstat)
                                if collision == "options":
                                    prior = ARTE.read_json(folder / "expected")
                                    self.assertEqual(prior["video"]["format_id"], video["format_id"])
                                else:
                                    self.assertRaises(FileNotFoundError, (folder / "options").lstat)
                result = subprocess.run(apply, cwd=root, capture_output=True)
                outputs = [root / name for name in ("applied", "expected", "options")]
                if valid:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(all(path.is_file() for path in outputs))
                    self.assertEqual(ARTE.read_json(outputs[1])["video"]["format_id"], video["format_id"])
                else:
                    self.assertEqual(result.returncode, 65, result.stderr)
                    self.assertEqual(result.stdout, b"")
                    self.assertEqual(result.stderr, b"[TRACK_SELECTION] Selected formats must be an array of objects.\n")
                    for path in outputs:
                        self.assertRaises(FileNotFoundError, path.lstat)

    def test_duplicate_json_fields_rejected(self):
        with tempfile.TemporaryDirectory(prefix="arte-tracks-test.") as directory:
            path = Path(directory) / "state.json"
            path.write_text('{"version":1,"version":2}')
            path.chmod(0o600)
            with self.assertRaisesRegex(ARTE.ArteError, "duplicate"):
                ARTE.read_json(path)

    def test_private_json_requires_finite_decimals_at_every_depth(self):
        with tempfile.TemporaryDirectory(prefix="arte-tracks-test.") as directory:
            path = Path(directory) / "state.json"
            ARTE.write_json(path, {"values": [sys.float_info.max, -1.25, 2**60 + 1]})
            expected = [sys.float_info.max, -1.25, 2**60 + 1]
            values = ARTE.read_json(path)["values"]
            self.assertEqual(values, expected)
            self.assertIs(type(values[2]), int)
            for literal in ("1e400", "-1e400", "Infinity", "-Infinity", "NaN"):
                with self.subTest(literal=literal):
                    path.write_text('{"values":[{"value":' + literal + '}]}')
                    with self.assertRaises(ARTE.ArteError) as caught:
                        ARTE.read_json(path)
                    self.assertEqual(str(caught.exception), "Input contains a nonfinite number")

    def test_options_reject_free_shell_or_yt_dlp_commands(self):
        with tempfile.TemporaryDirectory(prefix="arte-tracks-test.") as directory:
            root = Path(directory)
            allowed = ["--format", "video+audio", "--audio-multistreams", "--no-write-auto-subs",
                       "--no-write-subs", "--no-embed-subs"]
            command = [sys.executable, "-B", str(ROOT / "private-art-tracks.py"), "options", "--options"]
            for name, first, selector in (("option", "--exec", "video+audio"), ("selector", "--format", "video+bad value")):
                with self.subTest(name=name):
                    path = root / name
                    ARTE.write_json(path, {"version": 1, "argv": [first, selector, *allowed[2:]]})
                    refused = subprocess.run([*command, str(path)], capture_output=True)
                    self.assertEqual(refused.returncode, 65)
                    self.assertEqual(refused.stdout, b"")
                    self.assertEqual(refused.stderr, b"[TRACK_SELECTION] Native format options are invalid\n")
            for name, tail, reason in (
                    ("legacy", ["--write-subs", "--embed-subs", "--convert-subs", "srt", "--sub-langs", "fr-sdh"], "transfer"),
                    ("embed", ["--no-write-subs", "--embed-subs"], "subtitle"),
                    ("write", ["--write-subs", "--no-embed-subs"], "subtitle")):
                with self.subTest(name=name):
                    path = root / name
                    ARTE.write_json(path, {"version": 1, "argv": [*allowed[:4], *tail]})
                    refused = subprocess.run([*command, str(path)], capture_output=True)
                    self.assertEqual((refused.returncode, refused.stdout), (65, b""))
                    self.assertEqual(refused.stderr, f"[TRACK_SELECTION] Native {reason} options are invalid\n".encode("ascii"))
            path = root / "valid"
            ARTE.write_json(path, {"version": 1, "argv": allowed})
            accepted = subprocess.run([*command, str(path)], capture_output=True)
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            self.assertEqual(accepted.stdout, b"--format\0video+audio\0--audio-multistreams\0--no-write-auto-subs\0"
                                             b"--no-write-subs\0--no-embed-subs\0")

    def test_cross_origin_redirect_does_not_forward_private_headers(self):
        handler = ARTE.SafeRedirect()
        request = urllib.request.Request(BASE + "master.m3u8", headers={"Authorization": "private-value"})
        with self.assertRaisesRegex(ARTE.ArteError, "private headers"):
            handler.redirect_request(request, None, 302, "Found", {}, OTHER + "master.m3u8")
        public = urllib.request.Request(BASE + "master.m3u8", headers={"User-Agent": "test"})
        redirected = handler.redirect_request(req=public, fp=None, code=302, msg="Found",
                                              headers={}, newurl=OTHER + "master.m3u8")
        self.assertEqual(redirected.full_url, OTHER + "master.m3u8")
        for authority in ("@example.invalid", "example.invalid:65536"):
            with self.subTest(authority=authority), io.BytesIO() as intermediate:
                with self.assertRaises(ARTE.ArteError):
                    handler.redirect_request(public, intermediate, 302, "Found", {},
                                             f"https://{authority}/master.m3u8")
                self.assertTrue(intermediate.closed)
        for authority in ("example.invalid:443", "[::1]:65535"):
            with self.subTest(authority=authority):
                target = f"https://{authority}/master.m3u8"
                self.assertEqual(handler.redirect_request(public, None, 302, "Found", {}, target).full_url, target)


if __name__ == "__main__":
    unittest.main()
