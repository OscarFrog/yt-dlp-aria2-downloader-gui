# SPDX-License-Identifier: MIT
"""Discover and freeze admissible ARTE tracks for yt-dlp-aria2-downloader-gui.

Repository path: src/private-art-tracks.py

The managed extractor remains responsible for video quality and transfer. This
helper reads rendition metadata, excludes accessibility renditions before
selection, and binds one immutable selection to the native transfer plan.
It is deliberately non-executable; invoke it with python3.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping
from contextlib import contextmanager, redirect_stderr, suppress
import copy
import ctypes
import errno
import hashlib
import http.client
import io
import json
import math
import os
import re
import secrets
import stat
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from xml.etree import ElementTree
from pathlib import Path
from typing import NotRequired, TypedDict


POLICY = "ordinary-tracks-v2"
CATALOGUE_POLICY = "track-local-accessibility-v10"
MAX_JSON = 16 * 1024 * 1024
MAX_MANIFEST = 2 * 1024 * 1024
MAX_SUBTITLE_FRAGMENTS = 4096
MAX_SUBTITLE = 8 * 1024 * 1024
MAX_NETWORK = 32 * 1024 * 1024
MAX_TRACKS = 32
KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,95}$")
FORMAT_RE = re.compile(r"^[\w.:-]{1,128}$")
NATIVE_MEDIA_FLAGS = ("--audio-multistreams", "--no-write-auto-subs", "--no-write-subs", "--no-embed-subs")
WEBVTT_HEADER = re.compile(r"WEBVTT(?:[ \t][^\r\n]*)?(?=[\r\n]|\Z)")
WEBVTT_PROOF_PREFIX = "webvtt-v2:"
ATTR_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,"]*)(?:,|$)')
# Keep existing single subtags. Two subtags must be a four-letter script
# followed by an alphabetic or numeric region, never two regions or a role.
REGIONAL_TAG = r"[a-z]{2,3}(?:[-_][a-z]{4})?[-_](?:[a-z]{2}|[0-9]{3})"
LANGUAGE_TAG = re.compile(r"(?:[a-z]{2,3}(?:[-_][a-z0-9]{2,8})?|" + REGIONAL_TAG + r")", re.ASCII | re.I)
# A four-letter word alone is ambiguous in a key, label or filename.
# IANA Language Subtag Registry, Type: script (2026-11-30), excluding
# private use. This only disambiguates script-only prefixes. It does not
# restrict a track's declared language or infer a role from that language.
SCRIPT_SUBTAGS = (
    "adlm|afak|aghb|ahom|arab|aran|armi|armn|avst|bali|bamu|bass|batk|beng|berf|bhks|blis|bopo"
    "|brah|brai|bugi|buhd|cakm|cans|cari|cham|cher|chis|chrs|cirt|copt|cpmn|cprt|cyrl|cyrs|deva"
    "|diak|dogr|dsrt|dupl|egyd|egyh|egyp|elba|elym|ethi|gara|geok|geor|glag|gong|gonm|goth|gran"
    "|grek|gujr|gukh|guru|hanb|hang|hani|hano|hans|hant|hatr|hebr|hira|hluw|hmng|hmnp|hntl|hrkt"
    "|hung|inds|ital|jamo|java|jpan|jurc|kali|kana|kawi|khar|khmr|khoj|kitl|kits|knda|kore|kpel"
    "|krai|kthi|lana|laoo|latf|latg|latn|leke|lepc|limb|lina|linb|lisu|loma|lyci|lydi|mahj|maka"
    "|mand|mani|marc|maya|medf|mend|merc|mero|mlym|modi|mong|moon|mroo|mtei|mult|mymr|nagm|nand"
    "|narb|nbat|newa|nkdb|nkgb|nkoo|nshu|ogam|olck|onao|orkh|orya|osge|osma|ougr|palm|pauc|pcun"
    "|pelm|perm|phag|phli|phlp|phlv|phnx|piqd|plrd|prti|psin|ranj|rjng|rohg|roro|runr|samr|sara"
    "|sarb|saur|seal|sgnw|shaw|shrd|shui|sidd|sidt|sind|sinh|sogd|sogo|sora|soyo|sund|sunu|sylo"
    "|syrc|syre|syrj|syrn|tagb|takr|tale|talu|taml|tang|tavt|tayo|telu|teng|tfng|tglg|thaa|thai"
    "|tibt|tirh|tnsa|todr|tols|toto|tutg|ugar|vaii|visp|vith|wara|wcho|wole|xpeo|xsux|yezi|yiii"
    "|zanb|zinh|zmth|zsye|zsym|zxxx|zyyy|zzzz"
)
KEY_LANGUAGE = r"(?:" + REGIONAL_TAG + r"|[a-z]{2,3}(?:[-_](?:" + SCRIPT_SUBTAGS + r"))?)"
LANGUAGES = {"fr": "French", "de": "German", "ja": "Japanese", "en": "English",
             "es": "Spanish", "it": "Italian", "pl": "Polish", "pt": "Portuguese",
             "ar": "Arabic", "ru": "Russian", "zh": "Chinese", "ko": "Korean",
             "und": "Undetermined language", "mul": "Multiple languages"}
LANG_CODES = {"fra": "fr", "fre": "fr", "deu": "de", "ger": "de", "all": "de",
              "jpn": "ja", "jap": "ja", "eng": "en", "spa": "es", "ita": "it",
              "pol": "pl", "por": "pt", "ara": "ar", "zho": "zh", "chi": "zh", "kor": "ko",
             "nld": "nl", "dut": "nl", "rus": "ru", "tur": "tr", "ukr": "uk", "swe": "sv",
             "dan": "da", "nor": "no", "fin": "fi", "ell": "el", "gre": "el", "ces": "cs",
             "cze": "cs", "hun": "hu", "ron": "ro", "rum": "ro", "heb": "he", "hin": "hi",
             "fas": "fa", "per": "fa"}
EXCLUDED_ROLES = ("hearing_impaired", "audio_comfort", "audio_description")
# Only fields attributable to one track are projected. In particular the
# extractor copies the same version label and format_note to every rendition.
FIELD_FLAGS = {
    "hearingimpaired": "hearing_impaired", "isvisuallyimpaired": "audio_description",
    "ishearingimpaired": "hearing_impaired", "hardofhearing": "hearing_impaired",
    "sdh": "hearing_impaired", "sme": "hearing_impaired", "describesmusicandsound": "hearing_impaired",
    "audiocomfort": "audio_comfort", "comfort": "audio_comfort", "clearspeech": "audio_comfort",
    "enhancedaudiointelligibility": "audio_comfort", "enhancesspeechintelligibility": "audio_comfort",
    "audiodescription": "audio_description", "isaudiodescription": "audio_description",
    "visualimpaired": "audio_description", "visuallyimpaired": "audio_description",
    "describesvideo": "audio_description", "descriptions": "audio_description",
}
TITLE_FIELDS = frozenset(("name", "label", "title", "displayname", "trackname", "shortlabel", "handlername"))
TRACK_FIELDS = frozenset(FIELD_FLAGS) | TITLE_FIELDS | {
    "language",
    "role", "roles", "characteristics", "default", "forced", "original", "formatid",
    "audiotrack", "subtitletrack", "accessibility", "disposition", "tags", "metadata",
    "dash", "hls", "representationid", "kind", "versioncode", "audiopurpose", "accessibilityrole", "track", "rendition",
}
# Compare folded *tokens* only. Never transliterate the language, URL, display
# name or identifier used by the downloader.
HEARING_LABEL = re.compile(
    r"\b(?:sdh|stsm|stm[fa]|sourd(?:e?s?)|mal ?entendant(?:e?s?)|sous titres adaptes?|"
    r"geh(?:o|oe)rlose\w*|schwerh(?:o|oe)rige?\w*|h(?:o|oe)rgesch(?:a|ae)digte\w*|"
    r"h(?:o|oe)rbehinderte\w*|deaf|hard of hearing|hearing impaired|closed captions?|"
    r"sord[oa]s?|discapacidad auditiva|dificultades auditivas|subtitulado accesible|hipoacusicos?|"
    r"non udenti|sord[ie]|ipo ?udenti|disabilita uditiva|difficolta uditive|sottotitoli accessibili|accessible subtitles?|"
    r"nieslyszac\w*|slaboslyszac\w*|gluchych|surdos?|deficiencia auditiva|slechthorenden)\b")
COMFORT_LABEL = re.compile(
    r"\b(?:confort (?:audio|auditif|d ecoute)|audio (?:confort|comfort|chiaro)|intelligibilite renforcee|voix renforcees?|"
    r"klare sprache|h(?:o|oe)rkomfort|sprachverstandlichkeit|"
    r"clear (?:speech|dialogue?)|clean audio|enhanced (?:dialogue?|speech|audio intelligibility)|"
    r"enhances speech intelligibility|dialogue? enhancement|"
    r"voz clara|dialogos? (?:claros?|mejorados?)|audio mejorado|"
    r"voce chiara|dialoghi (?:chiari|migliorati)|ascolto facilitato|"
    r"wyrazn[ay] (?:mowa|dialog)|wzmocnione dialogi|lepsza zrozumialosc mowy)\b")
DESCRIPTION_LABEL = re.compile(
    r"\b(?:audio ?(?:descriptions?|described|deskription|descripcion|descrizione|deskrypcj[aei]|descricao|descriptie)|"
    r"h(?:o|oe)rfilm|described (?:video|audio)|describes video|visual(?:ly)? impaired|"
    r"blind and (?:partially sighted|low vision)|aveugles et malvoyants|"
    r"fur blinde|para (?:personas )?ciegas|per non vedenti|dla niewidomych)\b")
SDH_SUFFIX = re.compile(r"[-_. ](?:acc|sdh|sme|stsm|stm[af]|mal)(?:[-_. ]forced)?$", re.I)
VERSION_DESCRIPTION = re.compile(r"\bv(?:o?[fa]|o|oeu)aud\b")
VERSION_SDH = re.compile(r"\bv(?:o?[fa]|o|oeu)? (?:mal|stm[fa]|stsm)\b")
COMFORT_RESOURCE = re.compile(r"(?:^|_)aud_v[a-z]+-[a-z]+(?:_[a-z0-9-]+)*_ca(?:\.|$)", re.I)
PURPOSE = {"1": "audio_description", "2": "audio_comfort", "8": "audio_comfort"}
QUARANTINE_REASONS = ("conflicting_language", "unidentified_language", "unreliable_language")
MESSAGE_TEXT = {
    "original_audio_unknown": "Original audio could not be identified; a deterministic available audio was selected.",
    "original_audio_ambiguous": "Original audio metadata is ambiguous; a deterministic available audio was selected.",
    "audio_language_unknown": "The selected audio language is undetermined; automatic subtitles are disabled.",
    "french_full_unavailable": "Full French subtitles are unavailable; automatic subtitles are disabled. Forced subtitles are not a replacement.",
    "french_full_ambiguous": "Full French subtitle metadata is ambiguous; automatic subtitles are disabled.",
}


class ArteError(Exception):
    """A controlled diagnostic, never containing a private source URL."""


class DiscoveredTrack(TypedDict):
    language: str
    role: str
    source: dict[str, object]
    evidence: dict[str, object]
    source_identity: str
    language_reliable: NotRequired[bool]
    original: NotRequired[bool]
    forced: NotRequired[bool]
    default: NotRequired[bool]
    quarantine_reason: NotRequired[str]
    id: NotRequired[str]
    label: NotRequired[str]


def canonical_digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def has_schema_version(document: dict, expected: int) -> bool:
    version = document.get("version")
    return type(version) is int and version == expected


def private_parent(path: Path) -> int:
    """Return an anchored private parent; callers own the returned descriptor."""
    parent = path.absolute().parent
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for index, component in enumerate((None, *parent.parts[1:])):
            if component is not None:
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=descriptor)
                previous, descriptor = descriptor, child
                os.close(previous)
            metadata = os.fstat(descriptor)
            if metadata.st_uid not in (0, os.getuid()):
                raise ArteError("Private file directory is unsafe")
            if metadata.st_mode & 0o022 and not metadata.st_mode & stat.S_ISVTX:
                raise ArteError("Private file directory is writable by another user")
            if index == len(parent.parts) - 1 and (metadata.st_uid != os.getuid() or metadata.st_mode & 0o077):
                raise ArteError("Files require an owner-only directory")
        return descriptor
    except BaseException:
        with suppress(OSError):
            os.close(descriptor)
        raise


def read_json(path: str | Path) -> dict:
    path = Path(path)
    parent = private_parent(path)
    try:
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=parent)
    except BaseException:
        with suppress(OSError):
            os.close(parent)
        raise
    try:
        os.close(parent)
        metadata = os.fstat(descriptor)
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077 or metadata.st_nlink != 1
                or metadata.st_size > MAX_JSON):
            raise ArteError("Input must be a bounded private regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            payload = source.read(MAX_JSON + 1)
        if len(payload) > MAX_JSON:
            raise ArteError("Input exceeds the size limit")
    except BaseException:
        with suppress(OSError):
            os.close(descriptor)
        raise
    os.close(descriptor)
    return decode_json_object(payload)


def decode_json_object(payload: bytes | str) -> dict:
    """Decode an already bounded document under the same rules in the engine and GUI."""
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ArteError("Input contains duplicate object keys")
            result[key] = value
        return result
    def finite_number(literal: str) -> float:
        number = float(literal)
        if not math.isfinite(number):
            raise ArteError("Input contains a nonfinite number")
        return number
    try:
        value = json.loads(payload, object_pairs_hook=pairs, parse_float=finite_number, parse_constant=finite_number)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ArteError("Input is not valid bounded JSON") from error
    if not isinstance(value, dict):
        raise ArteError("Input must be a JSON object")
    return value


def close_after_error(descriptor: int, primary: BaseException) -> None:
    try:
        os.close(descriptor)
    except OSError as cleanup:
        primary.add_note(f"Private state descriptor cleanup also failed (errno {cleanup.errno}).")


def write_json(path: str | Path, value: dict | list) -> None:
    path = Path(path)
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if len(payload) > MAX_JSON:
        raise ArteError("Output exceeds the size limit")
    stage = ".arte-state-" + secrets.token_hex(16)
    descriptor = pin = None
    parent = private_parent(path)
    try:
        try:
            descriptor = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
            # The data fd must report writeback errors before publication. Keep
            # the inode alive across close and any subsequent rollback.
            pin = os.open(f"/proc/self/fd/{descriptor}", os.O_PATH | os.O_CLOEXEC)
            remaining = memoryview(payload)
            while remaining:
                count = os.write(descriptor, remaining)
                if count == 0:
                    raise ArteError("Private state write made no progress")
                remaining = remaining[count:]
            os.fsync(descriptor)
            closing, descriptor = descriptor, None
            os.close(closing)
            if not os.path.samestat(os.fstat(pin), os.stat(stage, dir_fd=parent, follow_symlinks=False)):
                raise ArteError("Private staging file changed before publication")
            # The GUI waits for this pathname. No-replace rename publishes one
            # complete inode within the invocation's owner-only directory.
            rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
            if rename is None:
                raise ArteError("Private state requires atomic no-overwrite publication")
            rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            rename.restype = ctypes.c_int
            if rename(parent, os.fsencode(stage), parent, os.fsencode(path.name), 1) != 0:
                raise OSError(ctypes.get_errno(), "Private state publication failed")
        except BaseException as primary:
            owner = pin if pin is not None else descriptor
            if owner is not None:
                try:
                    if os.path.samestat(os.fstat(owner), os.stat(stage, dir_fd=parent, follow_symlinks=False)):
                        os.unlink(stage, dir_fd=parent)
                except FileNotFoundError:
                    pass
                except OSError as cleanup:
                    primary.add_note(f"Private staging cleanup also failed (errno {cleanup.errno}).")
            for owned in (descriptor, pin):
                if owned is not None:
                    close_after_error(owned, primary)
            raise
        os.close(pin)
    except BaseException as primary:
        close_after_error(parent, primary)
        raise
    os.close(parent)


def text_value(value: object, *, limit: int = 512) -> str:
    if not isinstance(value, str) or len(value) > limit or any(unicodedata.category(c).startswith("C") for c in value):
        raise ArteError("Track metadata contains invalid text")
    return value


def source_url(value: object) -> str:
    value = text_value(value, limit=8192)
    try:
        parsed = urllib.parse.urlsplit(value)
        # urlsplit defers port validation until the parsed port is read.
        _ = parsed.port
    except ValueError:
        raise ArteError("Source requires a valid HTTP(S) URL") from None
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        raise ArteError("Source requires an HTTP(S) URL without user information")
    return value


def request_url(value: object) -> str:
    """Compare HTTP requests without the client-side fragment. Retain the query."""
    # Normalize the scheme even when there is no fragment. Preserve all
    # other request bytes, including an explicit empty query delimiter.
    scheme, _, resource = source_url(value).partition("#")[0].partition(":")
    return scheme.lower() + ":" + resource


def headers(value: object) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 64:
        raise ArteError("Request headers are invalid")
    result = {}
    for key, item in value.items():
        key = text_value(key, limit=128)
        if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key):
            raise ArteError("Request header name is invalid")
        result[key] = text_value(item, limit=8192)
    return result


PUBLIC_REQUEST_HEADERS = frozenset(("user-agent", "accept", "accept-language", "sec-fetch-mode"))


def check_header_origin(parent: str | None, target: str, request_headers) -> None:
    """A private header belongs to the resource that supplied it."""
    if all(name.lower() in PUBLIC_REQUEST_HEADERS for name in request_headers):
        return
    if parent is not None:
        previous = urllib.parse.urlsplit(source_url(parent))
        current = urllib.parse.urlsplit(source_url(target))
        if (previous.scheme, previous.netloc) == (current.scheme, current.netloc):
            return
    raise ArteError("Refused a change of origin carrying private headers")


def resource_headers(source: dict, parent_url: str | None, parent_headers: dict) -> dict:
    if source.get("http_headers") is not None:
        # An empty explicit table has meaning. The extractor supplied this
        # mapping for this resource and it must not inherit unrelated headers.
        return headers(source["http_headers"])
    check_header_origin(parent_url, source_url(source["url"]), parent_headers)
    return dict(parent_headers)


def close_failed_response(response, primary: BaseException) -> None:
    if response is not None:
        try:
            response.close()
        except BaseException:
            primary.add_note("Could not close the private track response")


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            source_url(newurl)
            # urllib creates a non-forwarded Host for each request. Keep
            # checking any explicit Host and every other header as before.
            authority = urllib.parse.urlsplit(req.full_url).netloc
            names = (key for key, value in req.header_items()
                     if key != "Host" or key in req.headers or value != authority)
            check_header_origin(req.full_url, newurl, names)
        except BaseException as primary:
            # urllib only releases this intermediate response after our admission.
            close_failed_response(fp, primary)
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Fetcher:
    """Bounded metadata requests in the engine's supervised process group."""

    def __init__(self):
        self.total = 0
        self.deadline = time.monotonic() + 120
        self.cache = {}
        self.opener = urllib.request.build_opener(SafeRedirect())

    def _read_body(self, response, limit: int) -> bytes:
        data = bytearray()
        while True:
            capacity = min(limit - len(data), MAX_NETWORK - self.total)
            if capacity < 0:
                raise ArteError("Manifest or subtitle identity proof exceeds the size limit")
            if time.monotonic() >= self.deadline:
                raise ArteError("Manifest analysis exceeded its deadline; retry the analysis")
            try:
                # read() waits for the whole block. A server that sends one byte
                # at a time would then postpone the deadline check indefinitely.
                chunk = response.read1(min(65536, capacity + 1))
            except http.client.IncompleteRead as error:
                self.total += len(error.partial)
                raise
            if not isinstance(chunk, bytes):
                raise ArteError("Rendition is unavailable during analysis; retry or select again")
            self.total += len(chunk)
            if len(chunk) > capacity:
                raise ArteError("Manifest or subtitle identity proof exceeds the size limit")
            if not chunk:
                # HTTPResponse.read1(n) can return EOF with an unmet Content-Length.
                if isinstance(response, http.client.HTTPResponse) and response.length not in (None, 0):
                    raise ArteError("Rendition is unavailable during analysis; retry or select again")
                if time.monotonic() >= self.deadline:
                    raise ArteError("Manifest analysis exceeded its deadline; retry the analysis")
                return bytes(data)
            data.extend(chunk)

    def __call__(self, url: str, request_headers: dict, limit: int) -> bytes:
        key = (source_url(url), tuple(sorted(headers(request_headers).items())))
        if key in self.cache:
            payload = self.cache[key]
            if len(payload) > limit:
                raise ArteError("Manifest or subtitle identity proof exceeds the size limit")
            return payload
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ArteError("Manifest analysis exceeded its deadline; retry the analysis")
        try:
            request = urllib.request.Request(url, headers=request_headers)
            response = None
            try:
                response = self.opener.open(request, timeout=min(20, remaining))
                payload = self._read_body(response, limit)
            except BaseException as primary:
                if response is None and isinstance(primary, urllib.error.HTTPError):
                    # The opener transfers ownership of the error response too.
                    response = primary
                close_failed_response(response, primary)
                raise
            response.close()
        except (OSError, ValueError, http.client.HTTPException, urllib.error.URLError) as error:
            raise ArteError("Rendition is unavailable during analysis; retry or select again") from error
        self.cache[key] = payload
        return payload


def hls_text(payload: bytes) -> str:
    try:
        value = payload.decode("utf-8-sig")
    except UnicodeError as error:
        raise ArteError("Manifest is not UTF-8") from error
    # HLS uses LF or CRLF. Unicode separators in metadata are ordinary text.
    line_count = value.count("\n") + (not value.endswith("\n"))
    if (not re.match(r"#EXTM3U(?:\r?\n|\Z)", value) or re.search(r"\r(?!\n)", value)
            or line_count > 32768):
        raise ArteError("Source is not a bounded HLS manifest")
    return value


def append_dash_descriptors(scope: ElementTree.Element, fields: list) -> None:
    """Append direct descriptors, counting inherited fields toward the same limit."""
    for node in scope:
        tag = node.tag.rsplit("}", 1)[-1]
        if tag == "Label":
            fields.append({"label": text_value(node.text or "")})
        elif tag in ("Role", "Accessibility"):
            fields.append({tag: {"schemeIdUri": text_value(node.get("schemeIdUri", "")),
                                 "value": text_value(node.get("value", ""))}})
        if len(fields) > MAX_TRACKS:
            raise ArteError("Too many DASH descriptors")


def dash_roles(payload: bytes) -> dict[str, list]:
    """Project DASH labels and roles by representation. Never follow XML links."""
    try:
        text = payload.decode("utf-8-sig")
        if len(payload) > MAX_MANIFEST or re.search(r"<!\s*(?:DOCTYPE|ENTITY)|\x00", text, re.I):
            raise ArteError("Unsafe DASH manifest")
        root = ElementTree.fromstring(text)
    except (UnicodeError, ElementTree.ParseError) as error:
        raise ArteError("Invalid DASH manifest") from error
    if root.tag not in ("MPD", "{urn:mpeg:dash:schema:mpd:2011}MPD"):
        raise ArteError("Expected a DASH manifest")
    result: dict[str, list] = {}
    for group in root.findall("./{*}Period/{*}AdaptationSet"):
        inherited = None
        for rep in group.findall("{*}Representation"):
            key = text_value(rep.get("id"), limit=128)
            if not key or key in result or len(result) >= 512:
                raise ArteError("DASH representation identity is ambiguous")
            # Read the group only after the first valid identity. Give each
            # representation independent copies, including nested role data.
            if inherited is None:
                inherited = []
                append_dash_descriptors(group, inherited)
            fields = copy.deepcopy(inherited) if inherited else []
            append_dash_descriptors(rep, fields)
            result[key] = fields
    return result


def attributes(line: str) -> dict:
    result = {}
    position = 0
    if len(line) > 16384:
        raise ArteError("Rendition metadata exceeds the line limit")
    while position < len(line):
        match = ATTR_RE.match(line, position)
        if match is None or match[1] in result:
            raise ArteError("Rendition attributes are malformed")
        value = match[2]
        result[match[1]] = value[1:-1] if value.startswith('"') else value
        position = match.end()
    return result


def language(value: object) -> str:
    value = text_value(value or "und", limit=32)
    if not LANGUAGE_TAG.fullmatch(value):
        raise ArteError("Track language is invalid")
    base, separator, suffix = value.lower().replace("_", "-").partition("-")
    return LANG_CODES.get(base, base) + separator + suffix


def field_key(value: str) -> str:
    return re.sub("[^a-z0-9]", "", value.casefold())


def own_evidence(source: dict, rendition: dict | None = None) -> dict:
    result = {key: value for key, value in source.items() if field_key(key) in TRACK_FIELDS}
    if rendition:
        if "hls" in result:
            result["metadata"] = [result.get("metadata", {}), result["hls"]]
        result["hls"] = {key: value for key, value in rendition.items() if key != "URI"}
    result["resource_path"] = urllib.parse.urlsplit(source_url(source["url"])).path
    return result


def folded(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold().replace("ł", "l"))
    text = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", text).strip(" ")


def label_role(value: str, kind: str, field: str, lang: str = "") -> str | None:
    if field == "resourcepath":
        # Query strings, hosts and programme directory names are not track
        # attributes. CA denotes comfort only in a provider audio filename.
        value = urllib.parse.unquote(value.rsplit("/", 1)[-1])
        if kind == "audio" and COMFORT_RESOURCE.search(value):
            return "audio_comfort"
        value = re.split(r"_(?:aud|st)_", value, flags=re.I)[-1]
    elif field == "formatid":
        # The prefix before the rendition group describes a global version.
        value = re.split(r"-(?:audio|subtitles?)_\d+-", value, maxsplit=1, flags=re.I)[-1]
    title = field in TITLE_FIELDS
    technical = field in ("role", "roles", "kind", "accessibility", "accessibilityrole", "characteristics", "audiopurpose")
    # Rendered titles can begin with a raw language code, including sdh.
    # Do not reinterpret that language as a role during replay or probing.
    if title and re.fullmatch(LANGUAGE_TAG.pattern + r" — (?:original audio|audio|(?:full|forced) subtitles)"
                              r"(?: \(variant [0-9a-f]{10}\))?", value):
        return None
    if title or field in ("formatid", "resourcepath"):
        # A key may also be copied into NAME or the language field. Only a
        # track-specific title, format ID or filename can confirm the suffix.
        stem = re.sub(r"\.(?:m3u8|vtt|webvtt|srt|ttml|xml)$", "", value, flags=re.I) if field == "resourcepath" else value
        suffix = SDH_SUFFIX.search(stem)
        if (not suffix and LANGUAGE_TAG.fullmatch(lang)
                and stem.strip().casefold().replace("_", "-") == lang):
            return None
        if kind == "subtitle" and suffix:
            prefix = stem[:suffix.start()]
            pattern = KEY_LANGUAGE + r"$"
            if re.search((r"^" if title else r"(?:^|[-_. ])") + pattern, prefix, re.ASCII | re.I):
                return "hearing_impaired"
    text = folded(value)
    if kind == "audio":
        if (DESCRIPTION_LABEL.search(text) or VERSION_DESCRIPTION.search(text)
                or (title and (text == "ad" or re.match(r"^\s*ad\s*[-–—:|/]", value, re.I)))
                or (technical and text in ("ad", "description", "descriptions", "descriptive audio", "visually impaired"))
                or re.search(r"\(\s*ad\s*\)", value, re.I)):
            return "audio_description"
        if COMFORT_LABEL.search(text) or ((technical or title) and text in ("comfort", "confort")) or (technical and text == "ca"):
            return "audio_comfort"
    if (HEARING_LABEL.search(text) or (kind == "subtitle" and title and text in ("cc", "sme", "mal"))
            or (technical and text in ("sme", "mal", "cc", "caption", "captions"))
            or re.search(r"\(\s*(?:sme|cc|mal)\s*\)", value, re.I)
            or (kind == "subtitle" and (VERSION_SDH.search(text) or "describes music and sound" in text
                                        or bool(re.search(r"\bsme\b", text))))):
        return "hearing_impaired"
    return None


def positive_track_flag(value: object) -> bool:
    """Read an affirmative metadata flag without treating other non-empty values as true."""
    return (value is True or (type(value) in (int, float) and value == 1)
            or (isinstance(value, str) and value.strip().casefold() in ("true", "yes", "on", "1")))


def accessibility_role(evidence: dict, kind: str) -> str | None:
    """A positive on one rendition overrides default, original and forced hints."""
    def inspect(value, field, depth, lang=""):
        if depth > 12:
            raise ArteError("Track metadata nesting exceeds its limit")
        if isinstance(value, list):
            for entry in value:
                if role := inspect(entry, field, depth + 1, lang):
                    return role
        elif isinstance(value, dict):
            declared = value.get("language") or value.get("LANGUAGE")
            if isinstance(declared, str):
                lang = declared.casefold().replace("_", "-")
            scheme = value.get("schemeIdUri", value.get("@schemeIdUri", ""))
            if isinstance(scheme, str) and scheme.casefold() == "urn:tva:metadata:cs:audiopurposecs:2007":
                purpose = str(value.get("value", value.get("@value")))
                if purpose in PURPOSE:
                    return PURPOSE[purpose]
            for key, child in value.items():
                tag = field_key(key)
                if tag in FIELD_FLAGS:
                    if positive_track_flag(child):
                        return FIELD_FLAGS[tag]
                    continue
                if tag in ("value", "id", "code", "text") and field in (
                        "roles", "role", "accessibility", "accessibilityrole", "audiotrack",
                        "subtitletrack", "label", "name", "characteristics"):
                    tag = field
                if tag in TRACK_FIELDS or tag == "resourcepath":
                    if role := inspect(child, tag, depth + 1, lang):
                        return role
        elif isinstance(value, str) and field not in ("language", "default", "forced", "original"):
            if field in ("role", "roles", "accessibility", "accessibilityrole", "characteristics"):
                for token in re.split(r"[,;|+/]", value):
                    if role := label_role(token, kind, field):
                        return role
            else:
                return label_role(value, kind, field, lang)
        return None

    return inspect(evidence, "", 0)


def role_of(evidence: dict, kind: str) -> tuple[str, bool]:
    hls = evidence.get("hls") or {}
    own = evidence.get("audio_track") or {}
    if not isinstance(hls, dict) or not isinstance(own, dict):
        raise ArteError("Track role metadata is invalid")
    excluded = accessibility_role(evidence, kind)
    if excluded:
        return excluded, False
    roles = set()
    for entry in (hls, evidence, own):
        for key in ("role", "roles", "ROLE"):
            values = entry.get(key, [])
            for item in values if isinstance(values, list) else [values]:
                if isinstance(item, str):
                    roles.update(folded(part) for part in re.split(r"[,;|]", item))
    characteristics = str(hls.get("CHARACTERISTICS", "")).lower()
    if kind == "subtitle":
        # Transcribed dialogue alone is common on ordinary translations.
        forced = (hls.get("FORCED") == "YES" or "tv.arte.subtitle.mandatory" in characteristics
                  or positive_track_flag(evidence.get("forced")) or bool(roles & {"forced", "forced subtitle"}))
        return ("forced" if forced else "full"), False
    name = " ".join(str(item) for item in (hls.get("NAME", ""), evidence.get("name", ""), own.get("name", "")))
    original = bool(re.search(r"tv\.arte\.audio\.version\.vo(?:[fa]|eu)?(?:-|,|$)", characteristics)
                    or own.get("original") is True or "original" in roles or re.search(r"\bVO\b", name))
    return "main", original


def source_identity(source: dict, evidence: dict) -> str:
    # Retain the complete origin and query: different CDNs or authorization
    # scopes are never assumed to identify the same bytes. Signed-URL renewal
    # can conservatively refuse a resume, but cannot adopt unrelated media.
    if not isinstance(source, dict) or not isinstance(evidence, dict):
        raise ArteError("Source identity metadata is invalid")
    return canonical_digest({"url": source_url(source.get("url")), "headers": headers(source.get("http_headers")),
                             "protocol": source.get("protocol"), "format_id": source.get("format_id"),
                             "evidence": evidence,
                             "hls_manifest": canonical_digest(source["hls_media_playlist_data"]) if source.get("hls_media_playlist_data") else None})


def track_title(lang: str, role: str, original: bool = False) -> str:
    suffix = {"main": "original audio" if original else "audio",
              "full": "full subtitles", "forced": "forced subtitles"}[role]
    return f"{LANGUAGES.get(lang, lang)} — {suffix}"


def subtitle_language_issue(entry: Mapping[str, object]) -> str | None:
    """Reject unknown or contradictory track-local language evidence."""
    if entry.get("language_uncertain") or entry.get("quarantined") or entry.get("quarantine_reason"):
        return "unreliable_language"
    base = language(entry.get("language")).partition("-")[0]
    if base in ("und", "mul", "zxx"):
        return "unidentified_language"
    evidence = entry.get("evidence", {})
    if not isinstance(evidence, dict) or not isinstance(evidence.get("hls", {}), dict):
        raise ArteError("Subtitle language evidence is invalid")
    hls = evidence.get("hls", {})
    languages = {base}
    for declared in (evidence.get("language"), hls.get("LANGUAGE")):
        if declared:
            normalized = language(declared).partition("-")[0]
            if normalized != "und":
                languages.add(normalized)
    characteristics = str(hls.get("CHARACTERISTICS", ""))
    # Ignore ASCII spaces at comma-separated field edges, never inside a version identifier.
    for declared in re.findall(r"(?:^|,) *tv\.arte\.subtitle\.version\.[a-z]+-([a-z]{3}) *(?=,|$)", characteristics, re.I):
        if declared.lower() in LANG_CODES:
            languages.add(language(declared))
    return "conflicting_language" if len(languages) != 1 else None


def audio_language_reliable(lang: str, evidence: dict) -> bool:
    """Unknown and contradictory spoken languages cannot trigger translation."""
    base = language(lang).partition("-")[0]
    if base in ("und", "mul", "zxx"):
        return False
    hls = evidence.get("hls") or {}
    own = evidence.get("audio_track") or {}
    return all(not declared or language(declared).partition("-")[0] == base
               for declared in (evidence.get("language"), hls.get("LANGUAGE"), own.get("language")))


def quarantine_diagnostic(entries: list) -> str:
    """Expose only bounded counts and fixed reason codes, never source data."""
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_TRACKS * (MAX_TRACKS + 4):
        raise ArteError("Quarantine diagnostic requires a bounded source count")
    counts = {reason: 0 for reason in QUARANTINE_REASONS}
    for entry in entries:
        reason = entry.get("quarantine_reason") if isinstance(entry, dict) else None
        if not isinstance(reason, str) or reason not in counts:
            raise ArteError("Quarantine diagnostic contains an invalid reason")
        counts[reason] += 1
    reasons = "; ".join(f"{reason}={count}" for reason, count in counts.items() if count)
    return (f"[TRACK_CATALOGUE] Withheld {len(entries)} subtitle source(s): {reasons}; "
            "details retained in private session state.")


def subtitle_playlist_lines(manifest: str) -> list[str]:
    """Recognize subtitle playlist lines at RFC 8216 LF/CRLF boundaries."""
    text = manifest.replace("\r\n", "\n")
    if re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", text):
        raise ArteError("Subtitle playlist contains an invalid control character")
    lines = text.split("\n")
    if lines[0] != "#EXTM3U" or "#EXT-X-ENDLIST" not in lines:
        raise ArteError("Subtitle playlist requires an HLS header and a finite endpoint")
    for line in lines:
        if line.startswith("#EXT"):
            name, separator, _ = line.partition(":")
            if (not re.fullmatch(r"#EXT[A-Za-z0-9-]*", name) or
                    (separator and name in ("#EXTM3U", "#EXT-X-ENDLIST", "#EXT-X-DISCONTINUITY"))):
                raise ArteError("Subtitle playlist contains a malformed directive")
        elif not line.startswith("#") and line != line.strip():
            raise ArteError("Subtitle playlist contains whitespace around a segment URI")
    return lines


def subtitle_segments(manifest: str) -> list[tuple[str, bool]]:
    """Apply the same finite playlist contract at selection, replay and conversion."""
    if len(manifest.encode()) > MAX_MANIFEST:
        raise ArteError("Subtitle requires a frozen finite HLS playlist")
    unsupported = ("#EXT-X-KEY", "#EXT-X-MAP", "#EXT-X-BYTERANGE", "#EXT-X-GAP")
    segments = []
    discontinuity = False
    for line in subtitle_playlist_lines(manifest):
        if line.partition(":")[0] in unsupported:
            raise ArteError("Subtitle playlist uses an unsupported encrypted, mapped, ranged or missing segment")
        if line == "#EXT-X-DISCONTINUITY":
            discontinuity = True
        elif line and not line.startswith("#"):
            segments.append((line, discontinuity))
            discontinuity = False
    if not 1 <= len(segments) <= MAX_SUBTITLE_FRAGMENTS:
        raise ArteError("Subtitle fragment count is unsupported")
    return segments


def check_native_subtitle_headers(source: dict) -> None:
    """Native backends may redirect; admit only the explicitly replayable header names."""
    table = source.get("http_headers")
    if not isinstance(table, dict):
        raise ArteError("Subtitle request header origin is unavailable")
    if any(key.lower() not in PUBLIC_REQUEST_HEADERS for key in headers(table)):
        raise ArteError("Native subtitle transfer cannot confine private request headers; select another track")


def webvtt_resource(payload: bytes) -> bool:
    """Admit UTF-8 text with a WebVTT signature for bytewise alias comparison."""
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return "\0" not in text and WEBVTT_HEADER.match(text) is not None


def subtitle_content(source: dict, fetch) -> str:
    url = source_url(source["url"])
    request_headers = headers(source.get("http_headers"))
    frozen = source.get("hls_media_playlist_data")
    payload = frozen.encode() if isinstance(frozen, str) else fetch(url, request_headers, MAX_SUBTITLE)
    if not payload.startswith(b"#EXTM3U"):
        if not webvtt_resource(payload):
            raise ArteError("Subtitle alias identity is not a WebVTT resource")
        return hashlib.sha256(payload).hexdigest()
    manifest = hls_text(payload)
    segments = subtitle_segments(manifest)
    if len(segments) > 128:
        raise ArteError("Subtitle alias has an unsupported segment count")
    digest = hashlib.sha256()
    size = 0
    for segment, discontinuity in segments:
        target = source_url(urllib.parse.urljoin(url, segment))
        check_header_origin(url, target, request_headers)
        payload = fetch(target, request_headers, MAX_SUBTITLE)
        size += len(payload)
        if size > MAX_SUBTITLE or not webvtt_resource(payload):
            raise ArteError("Subtitle alias identity cannot be established")
        digest.update(b"\x01" if discontinuity else b"\x00")
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def selected_root(plan: dict) -> dict:
    downloads = plan.get("requested_downloads")
    if not isinstance(downloads, list) or len(downloads) != 1 or not isinstance(downloads[0], dict):
        raise ArteError("Planning requires exactly one selected download")
    root = {key: value for key, value in plan.items() if key not in ("formats", "requested_downloads")}
    root.update(downloads[0])
    return root


def key_language(raw_key: str) -> str:
    """Keep the script and region separate from extractor role suffixes."""
    base = SDH_SUFFIX.sub("", raw_key)
    base = re.sub(r"[-_]forced$", "", base, flags=re.I)
    return base if re.fullmatch(KEY_LANGUAGE, base, re.ASCII | re.I) else re.split("[-_]", base)[0]


def exclusion_diagnostic(entries: list) -> str:
    counts = [f"{role}={sum(item['role'] == role for item in entries)}" for role in EXCLUDED_ROLES]
    return "[TRACK_FILTER] Excluded resources: " + ", ".join(counts)


def master_requests(items: list[dict], plan_origin: str | None, request_headers: dict) -> dict:
    """Validate all master scopes before reading the first manifest."""
    masters = {}
    for item in items:
        if not item.get("manifest_url"):
            continue
        url = item["manifest_url"]
        request = request_url(url)
        if item.get("http_headers") is not None:
            candidate_headers = headers(item["http_headers"])
            header_source = item.get("url")
        else:
            candidate_headers = request_headers
            header_source = plan_origin
        check_header_origin(header_source, url, candidate_headers)
        # Fragments distinguish source records, not HTTP requests. Check all
        # scopes before fetching and retain every spelling for DASH lookup.
        if request not in masters:
            masters[request] = (url, candidate_headers, set())
        _, agreed, aliases = masters[request]
        if agreed != candidate_headers:
            raise ArteError("Master manifest has conflicting request header scopes")
        aliases.add(url)
    if len(masters) > 16:
        raise ArteError("The track inventory contains too many master manifests")
    return masters


def read_master_manifests(masters: dict, fetch) -> tuple[dict, dict, dict]:
    """Parse each manifest before requesting the next one."""
    renditions = {"audio": [], "subtitle": []}
    origins = {}
    dash = {}
    for url, master_headers, aliases in masters.values():
        payload = fetch(url, master_headers, MAX_MANIFEST)
        if payload.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
            dash.update(dict.fromkeys(aliases, dash_roles(payload)))
            continue
        manifest = hls_text(payload)
        for line in manifest.replace("\r\n", "\n").split("\n"):
            if not line.startswith("#EXT-X-MEDIA:"):
                continue
            attrs = attributes(line.partition(":")[2])
            kind = {"AUDIO": "audio", "SUBTITLES": "subtitle"}.get(attrs.get("TYPE"))
            if kind and attrs.get("URI"):
                attrs["URI"] = request_url(urllib.parse.urljoin(url, attrs["URI"]))
                entry_origins = origins.setdefault(attrs["URI"], [])
                if (url, master_headers) not in entry_origins:
                    entry_origins.append((url, master_headers))
                if attrs not in renditions[kind]:
                    renditions[kind].append(attrs)
                    if len(renditions[kind]) > MAX_TRACKS * 4:
                        raise ArteError("Rendition inventory exceeds its limit")
    return renditions, origins, dash


def group_audio_tracks(entries, dash: dict) -> list[DiscoveredTrack]:
    """Keep the last variant in each group's first position."""
    groups: dict[tuple[object, ...], DiscoveredTrack] = {}
    metadata = {}
    for _, source, rendition, evidence, role, original, (audio_url, headers_id, _) in entries:
        fmt_id = source.get("format_id")
        if not isinstance(fmt_id, str) or not FORMAT_RE.fullmatch(fmt_id):
            raise ArteError("Audio format identifier is not representable")
        # Compare the request used for role admission. Keep the original URL
        # on the selected source for execution and exact replay checks.
        if rendition:
            attributes_id = canonical_digest({k: v for k, v in rendition.items() if k != "GROUP-ID"})
            if metadata.setdefault(audio_url, attributes_id) != attributes_id:
                raise ArteError("Audio has conflicting rendition metadata")
        lang = language(source.get("language") or (rendition or {}).get("LANGUAGE"))
        # Explicit track IDs can identify alternate encodings. Identical
        # labels and languages alone cannot identify two different mixes.
        own = source.get("audio_track") or {}
        name = (rendition or {}).get("NAME") or own.get("name")
        if name is None or name == "":
            name = source.get("name")
        track_id = own.get("id")
        # A Boolean or float can compare equal to a different mix's integer ID.
        if ((name is not None and not isinstance(name, str))
                or (track_id is not None and type(track_id) not in (str, int))):
            raise ArteError("Audio track grouping metadata is invalid")
        semantic = track_id or (audio_url, headers_id, fmt_id if source.get("manifest_url") in dash else None)
        group = (lang, role, original, semantic, name)
        explicit_default = ((rendition or {}).get("DEFAULT") == "YES" or own.get("default") is True
                            or source.get("default") is True)
        value: DiscoveredTrack = {
            "language": lang, "language_reliable": audio_language_reliable(lang, evidence),
            "role": role, "original": original, "default": explicit_default, "source": source,
            "evidence": evidence, "source_identity": source_identity(source, evidence),
        }
        # yt-dlp's sorted inventory is authoritative for technical quality.
        groups[group] = value
    return list(groups.values())


def match_subtitle_sources(raw_sources: list, renditions: list) -> list:
    """Match HLS renditions first and preserve extractor order for other sources."""
    if not renditions:
        # Without HLS matches, keep URL and header checks in per-source order.
        return [(key, source, None) for key, source in raw_sources]

    indexed = {rendition["URI"]: [] for rendition in renditions}
    unmatched = []
    for key, source in raw_sources:
        matches = indexed.get(request_url(source.get("url")))
        if matches is None:
            unmatched.append((key, source, None))
        else:
            matches.append((key, source))

    subtitle_entries = []
    for rendition in renditions:
        matches = indexed[rendition["URI"]]
        if not matches:
            matches = [(rendition.get("LANGUAGE", "und"),
                        {"url": rendition["URI"], "ext": "vtt", "protocol": "m3u8_native"})]
        for raw_key, raw_source in matches:
            subtitle_entries.append((raw_key, raw_source, rendition))
            if len(subtitle_entries) > 2048:
                raise ArteError("Subtitle matching exceeds its limit")
    subtitle_entries.extend(unmatched)
    return subtitle_entries


def group_subtitle_tracks(entries) -> tuple[list[DiscoveredTrack], list[DiscoveredTrack]]:
    """Resolve subtitle aliases by request and keep uncertain tracks out of the public choices."""
    # The extractor key can be the only language evidence. Keep every key
    # until the same request and DASH representation have been compared.
    exact_sources: dict[tuple, list[DiscoveredTrack]] = {}
    for raw_key, source, rendition, evidence, role, _, request in entries:
        declared_language = (rendition or {}).get("LANGUAGE") or source.get("language")
        lang = language(declared_language or key_language(raw_key))
        exact_sources.setdefault(request, []).append({
            "language": lang, "role": role, "forced": role == "forced", "source": source,
            "evidence": evidence, "source_identity": source_identity(source, evidence),
        })
    subtitles: list[DiscoveredTrack] = []
    quarantined = []
    for aliases in exact_sources.values():
        reliable = [alias for alias in aliases if not subtitle_language_issue(alias)]
        # A full translation wins over a misleading forced alias. A sort
        # order alone cannot settle contradictory primary languages.
        item = min(reliable or aliases, key=lambda alias: (alias["role"] != "full", alias["language"]))
        if len({alias["language"].partition("-")[0] for alias in reliable}) > 1:
            issue = "conflicting_language"
        else:
            issue = None if reliable else subtitle_language_issue(item)
        if issue:
            item["quarantine_reason"] = issue
            quarantined.append(item)
        else:
            subtitles.append(item)
    return subtitles, quarantined


def build_catalogue(plan: dict, fetch=None, *, audio_only: bool = False) -> dict:
    if plan.get("extractor_key") not in ("ArteTV", "ArteTVEmbed") and plan.get("extractor") not in ("ArteTV", "arte:tv", "arte"):
        raise ArteError("Track selection requires a supported video extractor")
    formats = plan.get("formats")
    if not isinstance(formats, list) or not 1 <= len(formats) <= 512 or any(not isinstance(item, dict) for item in formats):
        raise ArteError("Format inventory is invalid")
    fetch = fetch or Fetcher()
    request_headers = headers(plan.get("http_headers"))
    plan_origin = plan.get("url") or plan.get("webpage_url") or plan.get("original_url")
    raw_subtitles = {} if audio_only else plan.get("subtitles") or {}
    if not isinstance(raw_subtitles, dict) or len(raw_subtitles) > MAX_TRACKS:
        raise ArteError("Subtitle inventory is invalid")
    raw_sources = []
    for raw_key, entries in raw_subtitles.items():
        text_value(raw_key, limit=96)
        if not isinstance(entries, list) or len(entries) > MAX_TRACKS:
            raise ArteError("Subtitle variants are invalid")
        for entry in entries:
            if not isinstance(entry, dict):
                raise ArteError("Subtitle variant is invalid")
            raw_sources.append((raw_key, entry))
    masters = master_requests([*formats, *(value for _, value in raw_sources)], plan_origin, request_headers)
    renditions, origins, dash = read_master_manifests(masters, fetch)

    def bind_headers(source, url):
        parents = origins.get(url) or [(plan_origin, request_headers)]
        selected = resource_headers(source, *parents[0])
        if any(resource_headers(source, *parent) != selected for parent in parents[1:]):
            raise ArteError("Rendition has conflicting request header scopes")
        source["http_headers"] = selected

    excluded = []

    def eligible(candidates, kind):
        # One resource may have several names, groups or extractor keys.
        # Collect every positive before ranking, deduplicating or fetching it.
        rejected = {}
        prepared = []
        scoped_keys = set()
        for raw_key, item, rendition in candidates:
            source = dict(item)
            url = request_url(source["url"])
            bind_headers(source, url)
            evidence = own_evidence(source, rendition)
            representation = None
            if (master := source.get("manifest_url")) in dash:
                representation = source.get("representation_id") or source.get("format_id")
                if not isinstance(representation, str) or representation not in dash[master]:
                    raise ArteError("Unable to bind the track to a DASH representation")
                evidence["dash"] = [evidence.get("dash", {}), *dash[master][representation]]
                # Different representations can share the manifest URL.
                if url != request_url(master) and not source.get("fragments"):
                    representation = None
            identity = (url, canonical_digest(source["http_headers"]), representation)
            if (kind == "subtitle" and not rendition and evidence.get("forced") is None
                    and raw_key.casefold().endswith(("-forced", "_forced"))):
                evidence["forced"] = True
            role, original = role_of(evidence, kind)
            if role in EXCLUDED_ROLES:
                rejected.setdefault(identity, role)
                scoped_keys.add(raw_key)
            prepared.append((identity, raw_key, source, rendition, evidence, role, original))
        # A labelled key is weaker than track-local evidence. Once the
        # adapted resource in a mixed bucket is identified, do not spread
        # its role to the other resources. Apply key-only evidence before
        # emitting anything, including aliases under unmarked keys.
        if kind == "subtitle":
            for identity, raw_key, *_ in prepared:
                if raw_key not in scoped_keys and SDH_SUFFIX.search(raw_key):
                    rejected.setdefault(identity, "hearing_impaired")
        recorded = set()
        for identity, raw_key, source, rendition, evidence, role, original in prepared:
            if identity in rejected:
                if identity not in recorded:
                    tag = source.get("format_id")
                    if kind == "subtitle":
                        declared = (rendition or {}).get("LANGUAGE") or source.get("language")
                        tag = language(declared or key_language(raw_key)) + "-acc"
                    excluded.append({"kind": kind, "id": tag, "role": rejected[identity]})
                    recorded.add(identity)
                continue
            yield raw_key, source, rendition, evidence, role, original, identity

    audio_entries = []
    for item in formats:
        if item.get("vcodec") != "none":
            continue
        url = request_url(item.get("url"))
        matches = [entry for entry in renditions["audio"] if entry["URI"] == url]
        for entry in matches or [None]:
            audio_entries.append(("", item, entry))
            if len(audio_entries) > 2048:
                raise ArteError("Audio matching exceeds its limit")
    # Iterating eligible also records exclusions for the catalogue.
    audio = group_audio_tracks(eligible(audio_entries, "audio"), dash)
    if not audio:
        raise ArteError("No admissible audio track remains after accessibility filtering. No media downloaded.")
    if audio_only:
        return {"audio": audio, "excluded": excluded}

    subtitle_entries = match_subtitle_sources(raw_sources, renditions["subtitle"])
    subtitles, quarantined = group_subtitle_tracks(eligible(subtitle_entries, "subtitle"))
    if not 1 <= len(audio) <= 15 or len(subtitles) > MAX_TRACKS:
        raise ArteError("Track selection requires between one and fifteen admissible audios and bounded subtitles")
    private_tracks: dict[str, dict[str, DiscoveredTrack]] = {"audio": {}, "subtitles": {}}
    public_tracks = {}
    for kind, items in (("audio", audio), ("subtitles", subtitles)):
        bases = [item["language"] + ("-forced" if item["role"] == "forced" else "") for item in items]
        counts = Counter(bases)
        for item, key in zip(items, bases, strict=True):
            title = track_title(item["language"], item["role"], item.get("original", False))
            if counts[key] > 1:
                suffix = item["source_identity"][:10]
                key += "-" + suffix
                title += f" (variant {suffix})"
            if not KEY_RE.fullmatch(key):
                raise ArteError("Normalized track identifier is invalid")
            item["id"] = key
            item["label"] = title
            private_tracks[kind][key] = item
        ordered = sorted(items, key=lambda item: (not item.get("original", False), item["language"], item["role"], item["id"]))
        public_tracks[kind] = [public_track(item) for item in ordered]
    public = {"version": 1, "policy": POLICY, **public_tracks}
    public["id"] = catalogue_identity(plan, public, private_tracks)
    public["_private"] = {**private_tracks, "excluded": excluded, "quarantined": quarantined,
                          "catalogue_policy": CATALOGUE_POLICY, "raw_plan_digest": canonical_digest(plan)}
    return public


def public_track(item: Mapping[str, object]) -> dict[str, object]:
    return {field: item[field] for field in ("id", "label", "language", "language_reliable",
            "role", "original", "forced", "default") if field in item}


def catalogue_identity(plan: dict, catalogue: dict, private: dict) -> str:
    """Bind each displayed choice to its private row before resolving aliases."""
    public = {key: catalogue[key] for key in ("version", "policy", "audio", "subtitles")}
    sources = {}
    for kind in ("audio", "subtitles"):
        entries = private.get(kind)
        if not isinstance(entries, dict) or len(entries) != len(public[kind]):
            raise ArteError("Selected private track is invalid")
        identities = {}
        for item in public[kind]:
            key = item["id"]
            entry = entries.get(key)
            if (not isinstance(entry, dict) or not isinstance(entry.get("source_identity"), str)
                    or canonical_digest(public_track(entry)) != canonical_digest(item)):
                raise ArteError("Selected private track is invalid")
            identities[key] = entry["source_identity"]
        sources[kind] = identities
    return canonical_digest({"catalogue_policy": CATALOGUE_POLICY,
                             "media": {key: plan.get(key) for key in ("id", "extractor", "extractor_key")},
                             "tracks": public, "sources": sources})


def public_catalogue(catalogue: dict) -> dict:
    validate_catalogue(catalogue)
    public = {key: catalogue[key] for key in ("version", "policy", "id")}
    for kind in ("audio", "subtitles"):
        public[kind] = [public_track(item) for item in catalogue[kind]]
    return public


def validate_catalogue(catalogue: dict) -> None:
    identity = catalogue.get("id")
    if (not has_schema_version(catalogue, 1) or catalogue.get("policy") != POLICY
            or not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity)):
        raise ArteError("Catalogue is obsolete or invalid; analyse the URL again")
    for kind in ("audio", "subtitles"):
        entries = catalogue.get(kind)
        if not isinstance(entries, list) or len(entries) > MAX_TRACKS:
            raise ArteError("Catalogue has invalid track arrays")
        seen = set()
        for item in entries:
            if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                    or not KEY_RE.fullmatch(item["id"]) or item["id"] in seen):
                raise ArteError("Catalogue has invalid track identifiers")
            seen.add(item["id"])
            track_kind = "audio" if kind == "audio" else "subtitle"
            if (item.get("role") not in (("main",) if kind == "audio" else ("full", "forced"))
                    or accessibility_role(item, track_kind)):
                raise ArteError("An accessibility track is forbidden by engine policy; analyse and select again")
            lang = item.get("language")
            if lang != language(lang):
                raise ArteError("Catalogue track language is missing or not normalized")
            if not text_value(item.get("label"), limit=256):
                raise ArteError("Catalogue track label is empty")
            if any(field in item for field in ("language_uncertain", "possible_alias", "alias_group", "quarantined", "quarantine_reason")):
                raise ArteError("Catalogue contains obsolete or unreliable subtitle choices; analyse again")
            if kind == "subtitles" and subtitle_language_issue(item):
                raise ArteError("Subtitle language is not reliably identified; analyse and select again")
            if any(field in item and not isinstance(item[field], bool) for field in ("original", "forced", "default", "language_reliable")):
                raise ArteError("Catalogue track flags are invalid")
    if not catalogue["audio"]:
        raise ArteError("Has no admissible audio")


def original_ids(entries: list[dict]) -> list[str]:
    """Return original main audio IDs in the order of the supplied tracks."""
    return [item["id"] for item in entries if item["role"] == "main" and item.get("original") is True]


def full_french_ids(entries: list[dict]) -> list[str]:
    """Return full French subtitle IDs, including regional language variants."""
    return [item["id"] for item in entries if item["language"].partition("-")[0] == "fr" and item["role"] == "full"]


def preferred_audio(entries: list[dict]) -> dict:
    """Choose deterministically using track-local original/default evidence."""
    originals = original_ids(entries)
    original = originals[0] if len(originals) == 1 else None
    return min(entries, key=lambda item: (item["role"] != "main", item["id"] != original,
                                          item["language"].partition("-")[0] != "fr", not item.get("default", False),
                                          item["language"], item["id"]))


def choose(catalogue: dict, preset: str | None = None, audios=None, subtitles=None, *,
           audio_mode: str | None = None, subtitle_mode: str | None = None,
           default_audio: str | None = None, default_subtitle: str | None = None) -> dict:
    validate_catalogue(catalogue)
    if default_audio is not None and (not isinstance(default_audio, str)
                                      or default_audio not in {item["id"] for item in catalogue["audio"]}):
        raise ArteError("Requested default audio is unavailable or excluded; select again")
    if preset is not None and (audio_mode is not None or subtitle_mode is not None):
        raise ArteError("Presets and independent selection modes cannot be combined")
    if preset is not None and preset != "custom" and (audios or subtitles):
        raise ArteError("Explicit track choices cannot be combined with a preset")
    messages = []
    if preset == "all":
        audio_mode, subtitle_mode = "all", "all"
    elif preset == "original-fr":
        audio_mode, subtitle_mode = "custom", "custom"
        audios = original_ids(catalogue["audio"])
        subtitles = full_french_ids(catalogue["subtitles"])
        if len(audios) != 1 or len(subtitles) != 1:
            raise ArteError("Original audio and full French subtitles are unavailable or ambiguous; forced subtitles are not a replacement")
    elif preset == "custom":
        audio_mode, subtitle_mode = "custom", "custom"
    elif preset is not None:
        raise ArteError("Selection preset is invalid")
    audio_mode, subtitle_mode = audio_mode or "auto", subtitle_mode or "auto"
    if audio_mode not in ("auto", "all", "custom") or subtitle_mode not in ("auto", "none", "all", "custom"):
        raise ArteError("Independent selection mode is invalid")
    if (audio_mode != "custom" and audios) or (subtitle_mode != "custom" and subtitles):
        raise ArteError("Explicit track choices require custom selection mode")
    if audio_mode == "all":
        audios = [item["id"] for item in catalogue["audio"]]
    elif audio_mode == "auto":
        originals = original_ids(catalogue["audio"])
        if len(originals) != 1:
            messages.append("original_audio_ambiguous" if originals else "original_audio_unknown")
        audios = [preferred_audio(catalogue["audio"])["id"]]
    audios = list(audios or [])
    selected_audio = [item for item in catalogue["audio"] if item["id"] in audios]
    originals = original_ids(selected_audio)
    if len(originals) == 1:
        default_audio = originals[0]
    elif selected_audio and default_audio not in audios:
        default_audio = preferred_audio(selected_audio)["id"]
    if subtitle_mode == "all":
        subtitles = [item["id"] for item in catalogue["subtitles"]]
    elif subtitle_mode == "none":
        subtitles = []
    elif subtitle_mode == "auto":
        subtitles = []
        primary = next((item for item in selected_audio if item["id"] == default_audio), {})
        base = primary.get("language", "und").partition("-")[0]
        if base in ("und", "mul", "zxx") or primary.get("language_reliable") is False:
            messages.append("audio_language_unknown")
        elif base != "fr":
            full_french = full_french_ids(catalogue["subtitles"])
            if len(full_french) == 1:
                subtitles = full_french
            else:
                messages.append("french_full_ambiguous" if full_french else "french_full_unavailable")
    subtitles = list(subtitles or [])
    if default_subtitle is None and subtitles:
        selected_full_ids = (item["id"] for item in catalogue["subtitles"]
                             if item["id"] in subtitles and item["role"] == "full")
        default_subtitle = next(selected_full_ids, subtitles[0])
    result = {"version": 2, "catalogue_id": catalogue["id"], "audio_mode": audio_mode, "subtitle_mode": subtitle_mode,
              "audio": audios, "subtitles": subtitles, "default_audio": default_audio,
              "default_subtitle": default_subtitle, "messages": messages}
    _validate_selection_fields(catalogue, result)
    return result


def validate_selection(catalogue: dict, selection: dict) -> None:
    """Check a new request against the complete catalogue used to make it."""
    validate_catalogue(catalogue)
    _validate_selection_fields(catalogue, selection)
    expected = choose(
        catalogue, audio_mode=selection["audio_mode"], subtitle_mode=selection["subtitle_mode"],
        audios=selection["audio"] if selection["audio_mode"] == "custom" else None,
        subtitles=selection["subtitles"] if selection["subtitle_mode"] == "custom" else None,
        default_audio=selection["default_audio"] if selection["audio_mode"] != "auto" else None,
        default_subtitle=selection["default_subtitle"] if selection["subtitle_mode"] != "auto" else None,
    )
    if expected != selection:
        raise ArteError("Track choices or messages disagree with the selection modes; select again")


def _validate_selection_fields(catalogue: dict, selection: dict) -> None:
    """Check fields and membership in an already validated inventory."""
    if set(selection) != {"version", "catalogue_id", "audio_mode", "subtitle_mode", "audio", "subtitles", "default_audio", "default_subtitle", "messages"} or not has_schema_version(selection, 2):
        raise ArteError("Selection schema is invalid or obsolete; select the tracks again")
    if selection["audio_mode"] not in ("auto", "all", "custom") or selection["subtitle_mode"] not in ("auto", "none", "all", "custom"):
        raise ArteError("Independent selection mode is invalid")
    messages = selection["messages"]
    if (not isinstance(messages, list) or len(messages) > len(MESSAGE_TEXT)
            or any(not isinstance(item, str) or item not in MESSAGE_TEXT for item in messages)
            or len(messages) != len(set(messages))):
        raise ArteError("Selection messages are invalid")
    if selection.get("catalogue_id") != catalogue["id"]:
        raise ArteError("Track inventory changed; analyse and select the tracks again")
    for kind in ("audio", "subtitles"):
        choices = selection.get(kind)
        available = {item["id"] for item in catalogue[kind]}
        if not isinstance(choices, list) or len(choices) > MAX_TRACKS or any(not isinstance(item, str) for item in choices) or len(choices) != len(set(choices)):
            raise ArteError("Selection must contain distinct track identifiers")
        if any(item not in available for item in choices):
            raise ArteError("Requested track is unavailable or excluded, or its language could not be reliably identified; select again")
    if not 1 <= len(selection["audio"]) <= 15 or selection["default_audio"] not in selection["audio"]:
        raise ArteError("Track selection requires an admissible audio and a selected default audio")
    default = selection["default_subtitle"]
    if default is not None and default not in selection["subtitles"]:
        raise ArteError("Default subtitle must belong to the selection")
    if selection["subtitle_mode"] == "none" and (selection["subtitles"] or default is not None):
        raise ArteError("The selection must be empty for disabled subtitles")


def duration(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    # Match the media clock domain before conversion. An out-of-range request
    # must not turn into a missing duration and fall back to the measured video.
    if abs(value) > 9_000_000_000:
        raise ArteError("Component duration is outside the supported range")
    return float(value) if value > 0 else None


def component_duration(component: dict, selected: dict) -> float | None:
    """Use seconds from the component, then the effective download, including explicit null overrides."""
    return duration(component.get("duration")) or duration(selected.get("duration"))


def check_component_duration(target: dict, original: dict, executed: dict, selected: dict) -> None:
    """Keep the independent validation file bound to both copies of the source."""
    value = target.get("duration")
    if ("duration" not in target or (value is not None and type(value) not in (int, float))
            or value != component_duration(original, selected)
            or value != component_duration(executed, selected)):
        raise ArteError("Expected component duration changed; analyse and select again")


def checked_role(entry: dict, kind: str) -> tuple[str, bool]:
    """Check both frozen evidence and the actual source before any transfer."""
    source = entry.get("source")
    if not isinstance(source, dict) or not isinstance(entry.get("evidence"), dict):
        raise ArteError("Track provenance is unavailable")
    role, original = role_of(entry["evidence"], kind)
    if role in EXCLUDED_ROLES or accessibility_role(own_evidence(source), kind):
        raise ArteError("An accessibility track is forbidden by engine policy")
    return role, original


def checked_source(entry: dict, kind: str) -> tuple[str, bool]:
    """Check at admission, before each manifest and again after resolving aliases."""
    role, original = checked_role(entry, kind)
    if role != entry["role"] or source_identity(entry["source"], entry["evidence"]) != entry["source_identity"]:
        raise ArteError("Selected source is excluded or changed; analyse and select again")
    return role, original


def resolve_subtitles(private: dict, selection: dict, fetch) -> tuple[dict, dict, list, dict]:
    """Freeze and compare only finally selected, admissible subtitle sources."""
    # Admit the complete selection before any subtitle body is requested.
    for key in selection["subtitles"]:
        check_native_subtitle_headers(private["subtitles"][key]["source"])
    resolved = {}
    for key in selection["subtitles"]:
        entry = copy.deepcopy(private["subtitles"][key])
        if subtitle_language_issue(entry):
            raise ArteError("Subtitle language is not reliably identified; analyse and select again")
        source = entry["source"]
        checked_source(entry, "subtitle")
        if source.get("protocol") in ("m3u8", "m3u8_native"):
            # Native HlsFD later consumes this frozen playlist. In particular,
            # none/empty selections never enter this branch or fetch a body.
            manifest = hls_text(fetch(source["url"], source["http_headers"], MAX_MANIFEST))
            subtitle_segments(manifest)
            source["hls_media_playlist_data"] = manifest
            entry["source_identity"] = source_identity(source, entry["evidence"])
        resolved[key] = entry
    groups = {}
    for entry in resolved.values():
        groups.setdefault(entry["evidence"]["resource_path"], []).append(entry)
    aliases = {}
    removed = []
    for candidates in groups.values():
        if len(candidates) < 2:
            continue
        contents = {}
        for entry in candidates:
            entry["content_identity"] = WEBVTT_PROOF_PREFIX + subtitle_content(entry["source"], fetch)
            contents.setdefault(entry["content_identity"], []).append(entry)
        for identical in contents.values():
            canonical = min(identical, key=lambda item: (item["role"] != "full", item["language"], item["id"]))
            for entry in identical:
                if entry is not canonical:
                    aliases[entry["id"]] = canonical["id"]
                    removed.append(entry)
                    del resolved[entry["id"]]
    effective = copy.deepcopy(selection)
    effective["subtitles"] = [key for key in selection["subtitles"] if key not in aliases]
    effective["default_subtitle"] = aliases.get(selection["default_subtitle"], selection["default_subtitle"])
    return resolved, effective, removed, aliases


def apply_selection(plan: dict, catalogue: dict, selection: dict, fetch=None) -> tuple[dict, dict, dict]:
    validate_selection(catalogue, selection)
    private = catalogue.get("_private")
    if not isinstance(private, dict) or private.get("raw_plan_digest") != canonical_digest(plan):
        raise ArteError("The source plan changed after discovery; analyse and select again")
    if private.get("catalogue_policy") != CATALOGUE_POLICY:
        raise ArteError("Catalogue admission policy is obsolete; analyse and select again")
    if catalogue_identity(plan, catalogue, private) != catalogue["id"]:
        raise ArteError("Track inventory changed; analyse and select the tracks again")
    requested_selection = copy.deepcopy(selection)
    private = copy.deepcopy(private)
    for kind in ("audio", "subtitles"):
        for key in selection[kind]:
            entry = private[kind][key]
            if kind == "subtitles" and subtitle_language_issue(entry):
                raise ArteError("Subtitle language is not reliably identified; analyse and select again")
            checked_source(entry, "audio" if kind == "audio" else "subtitle")
    resolved, selection, removed, aliases = resolve_subtitles(private, requested_selection, fetch or Fetcher())
    private["subtitles"] = resolved
    root = selected_root(plan)
    original_formats = root.get("requested_formats")
    if original_formats is not None and (
            not isinstance(original_formats, list) or any(not isinstance(item, dict) for item in original_formats)):
        raise ArteError("Selected formats must be an array of objects.")
    original_formats = original_formats or [root]
    videos = [item for item in original_formats if item.get("vcodec") not in (None, "none")]
    if len(videos) != 1 or videos[0].get("acodec") not in (None, "none"):
        raise ArteError("Selection requires one separately selectable main video")
    video = copy.deepcopy(videos[0])
    video_id = video.get("format_id")
    if not isinstance(video_id, str) or not FORMAT_RE.fullmatch(video_id):
        raise ArteError("Video format identifier is not representable")
    video_evidence = own_evidence(video)
    selected_formats = [video]
    selected_subs = {}
    source_tracks: dict[str, list[dict[str, object]]] = {"audio": [], "subtitles": []}
    expected_tracks: dict[str, list[dict[str, object]]] = {"audio": [], "subtitles": []}
    sources = {"video": {"source": video, "evidence": video_evidence}, **source_tracks, "subtitle_aliases": removed}
    expected = {"version": 1, "policy": POLICY, "video": {"format_id": video["format_id"], "source_identity": source_identity(video, video_evidence),
                "duration": component_duration(video, root)}, **expected_tracks,
                "selection_digest": canonical_digest(selection), "requested_selection_digest": canonical_digest(requested_selection)}
    for kind in ("audio", "subtitles"):
        for key in selection[kind]:
            entry = copy.deepcopy(private[kind][key])
            source = entry["source"]
            role, original = checked_source(entry, "audio" if kind == "audio" else "subtitle")
            target = {"id": key, "language": entry["language"], "role": role, "title": entry["label"],
                      "default": selection["default_audio" if kind == "audio" else "default_subtitle"] == key,
                      "source_identity": entry["source_identity"]}
            if kind == "audio":
                target.update(format_id=source["format_id"], original=original,
                              duration=component_duration(source, root))
                selected_formats.append(source)
            else:
                target["forced"] = role == "forced"
                source["name"] = entry["label"]
                selected_subs[key] = [source]
            expected_tracks[kind].append(target)
            source_tracks[kind].append(entry)
    if len({item["format_id"] for item in selected_formats}) != len(selected_formats):
        raise ArteError("Selected formats do not have distinct identifiers")
    # Build one complete root: stale selected-download delta fields must not
    # override this selection during replay. The video remains exactly the
    # extractor's original best-video choice, without a codec/resolution cap.
    result = copy.deepcopy(plan)
    result.update(root)
    result["formats"] = selected_formats
    result["requested_formats"] = selected_formats
    result["format_id"] = "+".join(item["format_id"] for item in selected_formats)
    result["ext"] = "mkv"
    result["protocol"] = "+".join(str(item.get("protocol", "")) for item in selected_formats)
    result["subtitles"] = selected_subs
    result["requested_subtitles"] = {key: values[0] for key, values in selected_subs.items()}
    result["automatic_captions"] = {}
    result["_arte_sources"] = sources
    result["arte_selection"] = {"version": 2, "policy": POLICY, "selection": selection,
                                "catalogue_policy": CATALOGUE_POLICY,
                                "requested_selection": requested_selection, "subtitle_aliases": aliases,
                                "sources": {"video": expected["video"]["source_identity"],
                                            "audio": [item["source_identity"] for item in expected_tracks["audio"]],
                                            "subtitles": [item["source_identity"] for item in expected_tracks["subtitles"]]},
                                "postprocess": "srt-reference-copyts-mkv-v2",
                                "subtitle_policy": "webvtt-source-cues-mpegts-v1"}
    result["requested_downloads"] = [{"format_id": result["format_id"], "requested_formats": selected_formats,
                                     "ext": "mkv", "protocol": result["protocol"],
                                     "requested_subtitles": result["requested_subtitles"]}]
    expected["plan_digest"] = canonical_digest(result)
    # mergeall reverses the sorted format order in yt-dlp. Exact discovered
    # identifiers preserve the selected audio order, which the media validator
    # binds to stream order. FORMAT_RE excludes every selector metacharacter.
    # Native subtitles are acquired and verified in a separate private stage
    # under the same engine supervision. The media pass must never redownload
    # or convert them through yt-dlp's unchecked FFmpeg subtitle processor.
    args = ["--format", result["format_id"], *NATIVE_MEDIA_FLAGS]
    return result, expected, {"version": 1, "argv": args}


def validate_resolved_selection(selection: dict, requested: dict, aliases: dict,
                                selected_subtitles: list, removed: list) -> None:
    """Check intent and alias proofs after validating source shapes, headers and playlists."""
    preserved = ("version", "catalogue_id", "audio_mode", "subtitle_mode", "audio", "default_audio")
    if any(selection.get(key) != requested.get(key) for key in preserved):
        raise ArteError("Resolved selection changed the requested audio or intent")
    requested_subtitles = requested.get("subtitles")
    requested_default = requested.get("default_subtitle")
    if (not isinstance(requested_subtitles, list) or len(requested_subtitles) > MAX_TRACKS
            or any(not isinstance(key, str) for key in requested_subtitles)
            or (requested_default is not None and not isinstance(requested_default, str))
            or any(key not in requested_subtitles for key in aliases)
            or selection.get("subtitles") != [key for key in requested_subtitles if key not in aliases]
            or selection.get("default_subtitle") != aliases.get(requested_default, requested_default)):
        raise ArteError("The resolved subtitles differ from the requested selection")
    if not aliases and not removed:
        return
    retained = {item["id"]: item for item in selected_subtitles}
    if {item["id"] for item in removed} != set(aliases):
        raise ArteError("Subtitle aliases lack exact removed-source evidence")
    for entry in removed:
        if subtitle_language_issue(entry):
            raise ArteError("Subtitle alias language is not reliably identified; analyse and select again")
        target = retained.get(aliases.get(entry.get("id")))
        checked_role(entry, "subtitle")
        if (not target or not re.fullmatch(WEBVTT_PROOF_PREFIX + r"[0-9a-f]{64}", str(entry.get("content_identity", "")))
                or entry["content_identity"] != target.get("content_identity")
                or source_identity(entry.get("source"), entry["evidence"]) != entry.get("source_identity")):
            raise ArteError("Subtitle alias identity proof changed")


def validate_plan_provenance(plan: dict, expected: dict) -> None:
    clean = {key: value for key, value in plan.items() if key != "_arte_expected"}
    if (not has_schema_version(expected, 1) or expected.get("policy") != POLICY
            or expected.get("plan_digest") != canonical_digest(clean)):
        raise ArteError("Executed plan does not match the validation expectation")
    binding = plan.get("arte_selection")
    sources = plan.get("_arte_sources")
    if not isinstance(binding, dict) or not isinstance(sources, dict):
        raise ArteError("Selection provenance is obsolete or invalid")
    if (not has_schema_version(binding, 2) or binding.get("policy") != POLICY
            or canonical_digest(binding.get("selection")) != expected.get("selection_digest")
            or canonical_digest(binding.get("requested_selection")) != expected.get("requested_selection_digest")):
        raise ArteError("Selection provenance is obsolete or invalid")
    if binding.get("catalogue_policy") != CATALOGUE_POLICY:
        raise ArteError("Catalogue admission policy is obsolete; analyse and select again")
    if binding.get("postprocess") != "srt-reference-copyts-mkv-v2" or binding.get("subtitle_policy") != "webvtt-source-cues-mpegts-v1":
        raise ArteError("Postprocessing provenance is obsolete; analyse and select again")
    selection = binding.get("selection")
    requested = binding.get("requested_selection")
    if not isinstance(selection, dict) or not isinstance(requested, dict):
        raise ArteError("Selection provenance is invalid")
    aliases = binding.get("subtitle_aliases")
    removed = sources.get("subtitle_aliases")
    if (not isinstance(aliases, dict) or not isinstance(removed, list)
            or len(aliases) != len(removed) or len(aliases) > MAX_TRACKS
            or any(not isinstance(target, str) for target in aliases.values())):
        raise ArteError("Subtitle alias proof is invalid")
    selected_audio = sources.get("audio")
    selected_subtitles = sources.get("subtitles")
    for entries in (selected_audio, selected_subtitles, removed):
        if (not isinstance(entries, list) or len(entries) > MAX_TRACKS or
                any(not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or
                    not isinstance(entry.get("evidence"), dict) for entry in entries)):
            raise ArteError("Selected track provenance is invalid")
    for entry in [*selected_subtitles, *removed]:
        source = entry.get("source")
        if not isinstance(source, dict):
            raise ArteError("Subtitle request header origin is unavailable")
        check_native_subtitle_headers(source)
        if source.get("protocol") in ("m3u8", "m3u8_native"):
            manifest = source.get("hls_media_playlist_data")
            if not isinstance(manifest, str):
                raise ArteError("Native subtitle replay requires a frozen playlist")
            subtitle_segments(manifest)
    validate_resolved_selection(selection, requested, aliases, selected_subtitles, removed)
    # Revalidate both intent and resolved data even when a checkpoint has
    # internally consistent digests. In particular, none must never acquire a
    # nonempty track list, and an obsolete selection schema cannot be revived.
    projection = {"version": 1, "policy": POLICY, "id": selection.get("catalogue_id"),
                  "audio": selected_audio, "subtitles": selected_subtitles + removed}
    video = _validate_expected_tracks(binding, selection, expected)
    # Replay retains the chosen tracks and merged aliases, not the original
    # inventory. Recomputing automatic choices here could change a confirmed plan.
    validate_catalogue(projection)
    _validate_selection_fields(projection, requested)
    _validate_selection_fields(projection, selection)
    _validate_executed_components(plan, expected, sources, selection, video)


def _validate_expected_tracks(binding: dict, selection: dict, expected: dict) -> dict:
    """Match expected tracks and defaults to the selection and return the bound video."""
    video = expected.get("video")
    if not isinstance(video, dict):
        raise ArteError("Expected video provenance is invalid")
    identities = {"video": video.get("source_identity")}
    for kind in ("audio", "subtitles"):
        targets = expected.get(kind)
        if (not isinstance(targets, list) or any(not isinstance(item, dict) for item in targets)
                or [item.get("id") for item in targets] != selection.get(kind)):
            raise ArteError("Expected tracks differ from the explicit selection")
        default = selection.get("default_audio" if kind == "audio" else "default_subtitle")
        if any(item.get("default") is not (item.get("id") == default) for item in targets):
            raise ArteError("Expected defaults differ from the explicit selection")
        identities[kind] = [item.get("source_identity") for item in targets]
    if binding.get("sources") != identities:
        raise ArteError("Source identity binding differs from the expected tracks")
    return video


def _validate_executed_components(plan: dict, expected: dict, sources: dict, selection: dict, video: dict) -> None:
    """Compare frozen components only after validating both selections against the catalogue."""
    selected = selected_root(plan)
    formats = selected.get("requested_formats")
    if not isinstance(formats, list) or len(formats) != len(expected["audio"]) + 1:
        raise ArteError("Executed component count changed")
    if (plan.get("formats") != formats or plan.get("requested_formats") != formats
            or selected.get("automatic_captions") != {} or plan.get("automatic_captions") != {}):
        raise ArteError("The frozen component inventory changed")
    video_source = sources.get("video")
    if (not isinstance(video_source, dict) or not isinstance(video_source.get("source"), dict)
            or not isinstance(formats[0], dict) or video.get("format_id") != formats[0].get("format_id")
            or source_identity(video_source["source"], video_source.get("evidence")) != video.get("source_identity")
            or source_identity(formats[0], video_source.get("evidence")) != video.get("source_identity")):
        raise ArteError("Video provenance changed")
    check_component_duration(video, video_source["source"], formats[0], selected)
    subtitles = selected.get("requested_subtitles", {})
    catalogue_subtitles = selected.get("subtitles", {})
    if subtitles != plan.get("requested_subtitles") or catalogue_subtitles != plan.get("subtitles"):
        raise ArteError("Root and selected subtitle tables disagree")
    required_subtitles = set(selection["subtitles"])
    if (not isinstance(subtitles, dict) or set(subtitles) != required_subtitles
            or not isinstance(catalogue_subtitles, dict) or set(catalogue_subtitles) != required_subtitles):
        raise ArteError("Requested subtitle provenance is invalid")
    for key, source in subtitles.items():
        if not isinstance(source, dict) or catalogue_subtitles[key] != [source]:
            raise ArteError("Requested subtitle provenance is invalid")
        # The native entry may rebuild its choices from the variant list.
        # Check the actual handed-off table, including presence of an empty
        # mapping that prevents inheritance from the top-level replay.
        check_native_subtitle_headers(source)
    validate_track_provenance(sources, expected, selected)


def validate_track_provenance(sources: dict, expected: dict, selected: dict) -> None:
    """Compare frozen audio and subtitle tracks with the expected and executed tracks."""
    formats = selected["requested_formats"]
    subtitles = selected.get("requested_subtitles", {})
    for kind in ("audio", "subtitles"):
        originals = sources.get(kind)
        targets = expected.get(kind)
        if not isinstance(originals, list) or not isinstance(targets, list) or len(originals) != len(targets):
            raise ArteError("Track provenance count changed")
        track_kind = "audio" if kind == "audio" else "subtitle"
        for index, (entry, target) in enumerate(zip(originals, targets)):
            if kind == "subtitles" and subtitle_language_issue(entry):
                raise ArteError("Subtitle language is not reliably identified; analyse and select again")
            role, _original = checked_role(entry, track_kind)
            if role != target.get("role") or accessibility_role(target, track_kind):
                raise ArteError("An accessibility track is forbidden by engine policy")
            # Expectations are a separate private file. Their source digest
            # alone cannot authorize changing a frozen track's public labels.
            if target.get("language") != entry.get("language") or target.get("title") != entry.get("label"):
                raise ArteError("Expected track labels differ from frozen source metadata")
            source = formats[index + 1] if kind == "audio" else subtitles.get(target["id"])
            if (not isinstance(source, dict)
                    or accessibility_role(own_evidence(source), track_kind)):
                raise ArteError("An accessibility track is forbidden by engine policy")
            # The subtitle reader uses the protocol to choose fragment or direct validation.
            if kind == "subtitles" and source.get("protocol") != entry["source"].get("protocol"):
                raise ArteError("Subtitle transfer protocol changed")
            if (entry["id"] != target["id"] or entry.get("source_identity") != target.get("source_identity")
                    or (kind == "audio" and target.get("format_id") != source.get("format_id"))
                    or source_identity(entry["source"], entry["evidence"]) != target.get("source_identity")
                    or source_identity(source, entry["evidence"]) != target.get("source_identity")):
                raise ArteError("Requested track provenance changed")
            if kind == "audio":
                check_component_duration(target, entry["source"], source, selected)


def check_replay(plan: dict, replay: dict, expected: dict) -> None:
    """Bind the resource helper's frozen native replay to validated provenance."""
    validate_plan_provenance(plan, expected)
    original = selected_root(plan)
    executed = selected_root(replay)
    forbidden = ("webpage_url", "original_url")

    def without_extraction_urls(record: dict) -> dict:
        return {key: value for key, value in record.items() if key not in forbidden}

    if any(key in replay for key in forbidden):
        raise ArteError("Native replay must not re-extract an unavailable source")
    clean_formats = [without_extraction_urls(item) for item in original.get("requested_formats", [])]
    if (canonical_digest(replay.get("duration")) != canonical_digest(plan.get("duration"))
            or canonical_digest(executed.get("duration")) != canonical_digest(original.get("duration"))):
        raise ArteError("Native replay duration differs from the selected plan")
    if replay.get("requested_formats") != plan.get("requested_formats"):
        raise ArteError("Native replay components differ from the selected plan")
    if replay.get("formats") != clean_formats:
        raise ArteError("Native replay format inventory differs from the selected plan")
    components = executed.get("requested_formats")
    if not isinstance(components, list) or any(not isinstance(item, dict) for item in components):
        raise ArteError("Native replay components are invalid")
    executed_formats = [without_extraction_urls(item) for item in components]
    if executed_formats != clean_formats:
        raise ArteError("Native replay components differ from the selected plan")
    for key in ("subtitles", "requested_subtitles", "automatic_captions", "arte_selection", "_arte_sources"):
        if executed.get(key) != original.get(key) or replay.get(key) != plan.get(key):
            raise ArteError("Native replay subtitle or selection provenance changed")
    # Match the resource writer's complete projection. Python equality
    # alone conflates JSON booleans, integers and floating-point values.
    projected = without_extraction_urls(plan)
    projected["formats"] = clean_formats
    if canonical_digest(replay) != canonical_digest(projected):
        raise ArteError("Native replay differs from the selected plan")


def audio_plan(plan: dict, fetch=None) -> dict:
    """Freeze exactly one eligible audio for the ordinary audio-only route."""
    root = selected_root(plan)
    inventory = build_catalogue(plan, fetch, audio_only=True)
    candidates = inventory["audio"]
    # Preserve the extractor's choice when eligible, otherwise use the same
    # preference order as video. Never let ba/b choose again from raw formats.
    selected = next((entry for entry in candidates if entry["source"]["format_id"] == root.get("format_id")
                     and entry["source"]["url"] == root.get("url")), None)
    if selected is None:
        selected = preferred_audio([{**entry, "id": entry["source"]["format_id"]} for entry in candidates])
    checked_role(selected, "audio")
    source = selected["source"]
    filename = root.get("filename") or root.get("_filename")
    ext = source.get("ext")
    if (not isinstance(ext, str) or not re.fullmatch("[a-zA-Z0-9]+", ext)
            or not isinstance(filename, str) or not Path(filename).suffix
            or source.get("acodec") == "none"):
        raise ArteError("Audio selection lacks a usable local format")
    # Retain media identity and live-state evidence, never fields inherited
    # from the discarded format (URL, fragments, cookies or manifest).
    result = {key: root[key] for key in ("id", "extractor", "extractor_key", "title", "duration",
                                         "is_live", "live_status", "_type") if key in root}
    if any((item.get("is_live") is not False and item.get("is_live") is not None) or item.get("live_status") not in
           (None, "not_live", "was_live", "post_live") for item in (plan, root, source)):
        raise ArteError("Audio selection requires a non-live programme")
    if any(key in source for key in ("formats", "requested_formats", "requested_downloads", "entries",
                                      "subtitles", "requested_subtitles", "automatic_captions",
                                      "arte_audio_selection", "arte_selection", "_type")):
        raise ArteError("Audio source contains an unexpected selection")
    result.update({k: v for k, v in source.items() if k not in ("webpage_url", "original_url")})
    result["filename"] = result["_filename"] = str(Path(filename).with_suffix("." + ext))
    result.update(formats=[source], requested_downloads=[{}], subtitles={}, requested_subtitles={},
                  automatic_captions={}, arte_audio_selection={"policy": POLICY, "catalogue_policy": CATALOGUE_POLICY,
                                                               "evidence": selected["evidence"],
                                                               "source_identity": selected["source_identity"]})
    if inventory["excluded"]:
        with suppress(OSError):
            print(exclusion_diagnostic(inventory["excluded"]), file=sys.stderr)
    return result


def check_audio_replay(plan: dict, replay: dict) -> None:
    binding = plan.get("arte_audio_selection")
    cleaned = {key: value for key, value in plan.items() if key not in ("webpage_url", "original_url", "formats", "requested_downloads")}
    formats = plan.get("formats")
    if (not isinstance(formats, list) or len(formats) != 1 or not isinstance(formats[0], dict)
            or not isinstance(binding, dict) or binding.get("policy") != POLICY
            or not isinstance(binding.get("evidence"), dict)
            or binding.get("catalogue_policy") != CATALOGUE_POLICY or selected_root(plan) != cleaned
            or canonical_digest(replay) != canonical_digest({**cleaned, "formats": [cleaned], "requested_downloads": [{}]})
            or cleaned.get("vcodec") != "none" or cleaned.get("requested_formats") is not None
            or binding.get("source_identity") != source_identity(formats[0], binding["evidence"])
            or any(cleaned.get(k) != v for k, v in formats[0].items() if k not in ("webpage_url", "original_url"))):
        raise ArteError("Audio replay is obsolete or differs from the admitted track")
    # The replay root also carries the programme title, which is not an
    # attribute of the format. Only reclassify the bound source and rendition.
    checked_role({"source": formats[0], "evidence": binding["evidence"]}, "audio")


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Private track discovery and selection")
    commands = parser.add_subparsers(dest="command", required=True)

    def required_command(name: str, *options: str) -> None:
        command = commands.add_parser(name)
        for option in options:
            command.add_argument(option, required=True)

    required_command("audio-plan", "--plan", "--output")
    required_command("check-audio-replay", "--plan", "--replay")
    required_command("catalogue", "--plan", "--output")
    required_command("public", "--catalogue", "--output")
    select = commands.add_parser("select")
    select.add_argument("--catalogue", required=True)
    select.add_argument("--preset", choices=("all", "original-fr", "custom"))
    select.add_argument("--audio-mode", choices=("auto", "all", "custom"))
    select.add_argument("--subtitle-mode", choices=("auto", "none", "all", "custom"))
    select.add_argument("--audio", action="append", default=[])
    select.add_argument("--subtitle", action="append", default=[])
    select.add_argument("--default-audio")
    select.add_argument("--default-subtitle")
    select.add_argument("--output", required=True)
    required_command("apply", "--plan", "--catalogue", "--selection", "--output", "--expectation", "--options")
    required_command("options", "--options")
    required_command("subtitle-languages", "--expected")
    required_command("check-replay", "--plan", "--replay", "--expectation")
    required_command("summary", "--catalogue", "--selection")
    verified = commands.add_parser("verified-summary")
    verified.add_argument("--plan", required=True)
    verified.add_argument("--expectation", required=True)
    verified.add_argument("--options")
    return parser


@contextmanager
def diagnostic_output():
    """Keep diagnostics separate from result bytes and leave the caller's stream open."""
    stream = sys.stderr
    if stream is None or getattr(stream, "closed", False) is True:
        # argparse interprets a missing diagnostic stream as stdout.
        with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stderr(sink):
            yield
    elif stream is sys.__stderr__:
        # A failed buffered flush at interpreter shutdown can replace the CLI status.
        with io.FileIO(stream.fileno(), "w", closefd=False) as raw:
            with io.TextIOWrapper(raw, encoding=stream.encoding, errors=stream.errors,
                                  write_through=True) as sink, redirect_stderr(sink):
                yield
    else:
        yield


def verified_summary(plan: dict, expected: dict) -> str:
    """Check all display fields before writing the summary or native arguments."""
    validate_plan_provenance(plan, expected)
    lines = [f"MKV selected: one video; {len(expected['audio'])} audio(s); {len(expected['subtitles'])} subtitle(s)"]
    for kind in ("audio", "subtitles"):
        lines.extend(text_value(item["title"], limit=256) for item in expected[kind])
    lines.extend(MESSAGE_TEXT[message] for message in plan["arte_selection"]["selection"]["messages"])
    return "\n".join(lines)


def emit_native_options(options: dict, plan: dict | None = None) -> None:
    """Write only the media pass, bound to verified component order when supplied."""
    argv = options.get("argv")
    if not has_schema_version(options, 1) or not isinstance(argv, list) or len(argv) != 2 + len(NATIVE_MEDIA_FLAGS):
        raise ArteError("Native transfer options are invalid")
    if argv[0] != "--format" or not isinstance(argv[1], str):
        raise ArteError("Native format options are invalid")
    identifiers = argv[1].split("+")
    if not 2 <= len(identifiers) <= 16 or any(not FORMAT_RE.fullmatch(item) for item in identifiers):
        raise ArteError("Native format options are invalid")
    if tuple(argv[2:]) != NATIVE_MEDIA_FLAGS:
        raise ArteError("Native subtitle options are invalid")
    if plan is not None and (argv[1] != plan["format_id"]
                             or identifiers != [item["format_id"] for item in plan["requested_formats"]]):
        raise ArteError("Native format options differ from the selected tracks")
    # Validate the whole array before exposing any prefix to Bash.
    payload = b"".join(text_value(argument, limit=8192).encode("utf-8") + b"\0" for argument in argv)
    if sys.stdout is None or os.write(sys.stdout.fileno(), payload) != len(payload):
        raise OSError(errno.EIO, "Incomplete native arguments")


def main() -> int:
    with diagnostic_output():
        return run_cli()


def run_cli() -> int:
    os.umask(0o077)
    args = create_parser().parse_args()
    try:
        if args.command == "audio-plan":
            write_json(args.output, audio_plan(read_json(args.plan)))
        elif args.command == "check-audio-replay":
            check_audio_replay(read_json(args.plan), read_json(args.replay))
        elif args.command == "catalogue":
            catalogue = build_catalogue(read_json(args.plan))
            write_json(args.output, catalogue)
            if catalogue["_private"]["excluded"]:
                with suppress(OSError):
                    print(exclusion_diagnostic(catalogue["_private"]["excluded"]), file=sys.stderr)
            if catalogue["_private"]["quarantined"]:
                message = quarantine_diagnostic(catalogue["_private"]["quarantined"])
                with suppress(OSError):
                    print(message, file=sys.stderr)
        elif args.command == "public":
            write_json(args.output, public_catalogue(read_json(args.catalogue)))
        elif args.command == "select":
            write_json(args.output, choose(read_json(args.catalogue), args.preset, args.audio, args.subtitle,
                                          audio_mode=args.audio_mode, subtitle_mode=args.subtitle_mode,
                                          default_audio=args.default_audio, default_subtitle=args.default_subtitle))
        elif args.command == "apply":
            plan, expected, options = apply_selection(read_json(args.plan), read_json(args.catalogue), read_json(args.selection))
            # The engine only registers the selected plan after apply succeeds.
            # Keep its private URLs out of a failed prerequisite handoff.
            write_json(args.expectation, expected)
            write_json(args.options, options)
            write_json(args.output, plan)
        elif args.command == "check-replay":
            check_replay(read_json(args.plan), read_json(args.replay), read_json(args.expectation))
        elif args.command == "subtitle-languages":
            expected = read_json(args.expected)
            subtitles = expected.get("subtitles")
            if (not has_schema_version(expected, 1) or expected.get("policy") != POLICY
                    or not isinstance(subtitles, list) or len(subtitles) > MAX_TRACKS):
                raise ArteError("Subtitle expectation is invalid")
            identifiers: list[str] = []
            for item in subtitles:
                identifier = item.get("id") if isinstance(item, dict) else None
                if not isinstance(identifier, str) or not KEY_RE.fullmatch(identifier):
                    raise ArteError("Subtitle identifiers are invalid")
                identifiers.append(identifier)
            # One bounded ASCII record for Bash. Even an empty choice needs
            # an exact LF, independent of the inherited text stream encoding.
            record = ",".join(identifiers).encode("ascii") + b"\n"
            if sys.stdout is None or os.write(sys.stdout.fileno(), record) != len(record):
                raise OSError(errno.EIO, "Incomplete subtitle language record")
        elif args.command == "options":
            emit_native_options(read_json(args.options))
        elif args.command == "summary":
            catalogue, selection = read_json(args.catalogue), read_json(args.selection)
            validate_selection(catalogue, selection)
            print("MKV: one video; " + str(len(selection["audio"])) + " audio(s); " + str(len(selection["subtitles"])) + " subtitle(s)")
            for kind in ("audio", "subtitles"):
                print("\n".join(item["label"] for item in catalogue[kind] if item["id"] in selection[kind]))
            for message in selection["messages"]:
                print(MESSAGE_TEXT[message])
        elif args.command == "verified-summary":
            plan, expected = read_json(args.plan), read_json(args.expectation)
            summary = verified_summary(plan, expected)
            if args.options is None:
                print(summary)
            else:
                # The engine needs the argument vector even if stderr is full.
                with suppress(OSError):
                    print(summary, file=sys.stderr)
                emit_native_options(read_json(args.options), plan)
        return 0
    except ArteError as error:
        with suppress(OSError):
            print(f"[TRACK_SELECTION] {error}", file=sys.stderr)
        return 65
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        with suppress(OSError):
            print("[TRACK_SELECTION] Unable to read or create private track state; analyse and select again.", file=sys.stderr)
        return 65


if __name__ == "__main__":
    raise SystemExit(main())
