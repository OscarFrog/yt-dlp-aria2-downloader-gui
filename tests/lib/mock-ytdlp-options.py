# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui tests/lib/mock-ytdlp-options.py.

Check effective options in the project's offline PLAN and POST test captures.
The caller supplies NUL-framed argv on stdin. Only the fixture dialect is
admitted, so an unrecognized option cannot lend its operand to an assertion.
"""

import os
import re
import sys
from collections.abc import Iterator


SCALAR = set(b"""
--format --audio-format --audio-quality --merge-output-format --remux-video
--cookies-from-browser --fixup
""".split())
REPEATED = {b"--print", b"--parse-metadata"}
KEYED = {b"--downloader", b"--output", b"--extractor-args", b"--js-runtimes"}
FLAGS = set(b"""
--ignore-config --no-plugin-dirs --no-update --no-playlist --no-overwrites
--no-post-overwrites --embed-metadata --abort-on-unavailable-fragments --continue
--extract-audio --newline --progress --keep-video --skip-download --no-clean-info-json
--dump-single-json --all-formats --no-cookies-from-browser --no-js-runtimes
--no-warnings
""".split())
ONE_VALUE = SCALAR | REPEATED | KEYED | set(b"""
--break-match-filters --cookies --socket-timeout --retries --fragment-retries
--extractor-retries --retry-sleep --progress-delta --concurrent-fragments --color
--progress-template --load-info-json --batch-file --ffmpeg-location
""".split())
ARITIES = dict.fromkeys(FLAGS, 0) | dict.fromkeys(ONE_VALUE, 1)
ARITIES.update({b"--print-to-file": 2, b"--replace-in-metadata": 3})
ALIASES = {b"-f": b"--format", b"-o": b"--output", b"-O": b"--print",
           b"-a": b"--batch-file", b"-x": b"--extract-audio", b"-c": b"--continue",
           b"-J": b"--dump-single-json", b"-R": b"--retries",
           b"-N": b"--concurrent-fragments", b"--external-downloader": b"--downloader"}
RESETS = {b"--no-js-runtimes": b"--js-runtimes", b"--no-cookies-from-browser": b"--cookies-from-browser"}
PHASES = b"pre_process after_filter video before_dl post_process after_move after_video playlist".split()
PROTOCOLS = b"http ftp m3u8 dash rtmp".split()
OUTPUT_TYPES = b"chapter subtitle thumbnail description annotation infojson link pl_video pl_thumbnail pl_description pl_infojson".split()


def option_records(args: list[bytes]) -> Iterator[tuple[bytes, list[bytes]]]:
    index = 0
    while index < len(args):
        word = args[index]
        index += 1
        if word == b"--":
            break
        if word == b"-" or not word.startswith(b"-"):
            continue
        if word.startswith(b"--"):
            name, marker, value = word.partition(b"=")
            attached = [value] if marker else []
        else:
            name = word[:2]
            attached = [word[2:]] if len(word) > 2 else []
        name = ALIASES.get(name, name)
        arity = ARITIES.get(name)
        if arity is None:
            raise ValueError
        end = index + arity - len(attached)
        if end < index or end > len(args):
            raise ValueError
        yield name, attached + args[index:end]
        index = end


def phased(option: bytes, entry: bytes) -> tuple[bytes, bytes]:
    phase, marker, payload = entry.partition(b":")
    if marker and phase.lower() in PHASES:
        return phase.lower(), payload
    return (b"video" if option == b"--print" else b"pre_process"), entry


def scoped(option: bytes, entry: bytes) -> tuple[list[bytes], bytes]:
    keys, marker, payload = entry.partition(b":")
    names = keys.lower().split(b",")
    allowed = PROTOCOLS if option == b"--downloader" else OUTPUT_TYPES
    if not marker or any(key not in allowed for key in names):
        names, payload = [b"default"], entry
    return names, payload.strip() if option == b"--downloader" else payload


def metadata_stays_empty(expected: bytes, rank: int, argv: list[bytes]) -> bool:
    # Certify only the two explicit anonymization rules emitted by these fixtures.
    fields = {b":(?P<meta_purl>)": b"meta_purl", b":(?P<meta_comment>)": b"meta_comment"}
    wanted = fields.get(expected)
    if wanted is None:
        raise ValueError
    actions = []
    positions = []
    for order, (name, operands) in enumerate(option_records(argv)):
        if name not in (b"--parse-metadata", b"--replace-in-metadata"):
            continue
        phase, payload = phased(b"--parse-metadata", operands[0])
        position = (PHASES.index(phase), order)
        if name == b"--parse-metadata":
            positions.append((position, payload))
        actions.append((position, name, payload, operands[1:]))
    if len(positions) < rank:
        return False
    start, required = positions[rank - 1]
    if start[0] != PHASES.index(b"pre_process") or required != expected:
        return False
    for position, name, payload, rest in actions:
        # A malformed earlier operation can abort before the required clearing action.
        if name == b"--replace-in-metadata":
            keys = payload.split(b",")
            if not all(re.fullmatch(rb"[A-Za-z_][A-Za-z0-9_]*", key) for key in keys):
                raise ValueError
            # At this boundary the protected value is known to be empty.
            try:
                after = re.sub(os.fsdecode(rest[0]), os.fsdecode(rest[1]), "")
            except (re.PatternError, IndexError) as error:
                raise ValueError from error
            if position > start and wanted in keys and after:
                return False
        else:
            # One plain FROM field and one named output are sufficient for our
            # fixtures. More complex mappings need separate evidence of effects.
            target = re.fullmatch(
                rb"(?:[A-Za-z_][A-Za-z0-9_]*)?:"
                rb"(?:\(\?P<([A-Za-z_][A-Za-z0-9_]*)>(?:\.\+|\.\*)?\)"
                rb"|%\(([A-Za-z_][A-Za-z0-9_]*)\)s|([A-Za-z_][A-Za-z0-9_]*))", payload)
            if target is None:
                raise ValueError
            if position > start and wanted in target.groups() and payload != expected:
                return False
    return True


def matches(option: bytes, expected: bytes, rank: int, argv: list[bytes]) -> bool:
    if option == b"--load-info-json":
        # This receipt must identify exactly one private transaction before cleanup.
        plans = [values for name, values in option_records(argv) if name == option]
        if rank != 1 or len(plans) != 1:
            raise ValueError
        return plans[0] == [expected]
    if option not in SCALAR | REPEATED | KEYED or rank < 1:
        raise ValueError
    if option == b"--parse-metadata":
        return metadata_stays_empty(expected, rank, argv)
    entries = []
    for name, operands in option_records(argv):
        if name == option:
            entries.append(operands[0])
        elif RESETS.get(name) == option:
            entries.clear()
        elif name == b"--all-formats" and option == b"--format":
            entries.append(b"all")
    if option in REPEATED:
        return len(entries) >= rank and phased(option, entries[rank - 1]) == phased(option, expected)
    if option in (b"--downloader", b"--output"):
        settings = {}
        for entry in entries:
            keys, value = scoped(option, entry)
            settings.update(dict.fromkeys(keys, value))
        keys, value = scoped(option, expected)
        return all(settings.get(key, settings.get(b"default")) == value for key in keys)
    if option == b"--extractor-args":
        host, _, field = expected.partition(b":")
        target, _, wanted = field.partition(b"=")
        selected = None
        for entry in entries:
            key, marker, fields = entry.partition(b":")
            if not marker:
                raise ValueError
            if key.lower() == host:
                # A new record replaces all settings for this extractor.
                selected = None
                for field in fields.split(b";"):
                    key, _, content = field.partition(b"=")
                    if key.strip().lower().replace(b"-", b"_") == target:
                        selected = content.strip()
        return selected == wanted
    if option == b"--js-runtimes":
        runtime, _, path = expected.partition(b":")
        selected = None
        for entry in entries:
            key, _, content = entry.strip().partition(b":")
            if key.lower() == runtime:
                selected = content
        return selected == path
    return bool(entries) and entries[-1] == expected


def isolated_reporting(argv: list[bytes], isolated: int, media: int) -> bool:
    """Check all print phases on both sides of the isolated transfer boundary."""
    if isolated < 1 or media < 1 or isolated + media != len(argv):
        raise ValueError
    phases = []
    for args in (argv[:isolated], argv[isolated:]):
        phases.append([phased(name, values[0])[0] for name, values in option_records(args) if name == b"--print"])
    return phases == [[b"before_dl"], [b"post_process"]]


def main() -> int:
    try:
        option, first, second = map(os.fsencode, sys.argv[1:])
        capture = sys.stdin.buffer.read()
        if not capture.endswith(b"\0"):
            return 2
        argv = capture[:-1].split(b"\0")
        if option == b"--isolated-reporting":
            if not isolated_reporting(argv, int(first), int(second)):
                print("FAIL: unexpected yt-dlp print phases across isolated and media passes", file=sys.stderr)
                return 1
            return 0
        return 0 if matches(option, first, int(second), argv) else 1
    except (OSError, ValueError):
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
