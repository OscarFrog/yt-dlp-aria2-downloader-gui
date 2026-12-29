# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui scripts/review/review-rust.py validates Rust syntax reports."""

from array import array
from bisect import bisect_right
import fcntl
import os
import re
import secrets
import subprocess


MAX_SOURCE = 16 * 1024 * 1024
MAX_REPORT = 32 * 1024 * 1024 + 512
MAX_RECORDS = 200_000
KINDS = {
    "D": {
        "Function",
        "Method",
        "TraitMethod",
        "ForeignFunction",
        "Trait",
        "Impl",
        "Module",
        "MacroDefinition",
        "Closure",
        "AsyncBlock",
    },
    "C": {"Call", "MethodCall", "Macro"},
    "X": {"Return", "Try", "Yield", "Break", "Continue"},
    "B": {
        "ExternalImplementation",
        "ExternalModule",
        "Use",
        "ExternCrate",
        "UnexpandedMacro",
        "Attribute",
        "TryBlock",
        "Verbatim",
    },
}


def number(field: str) -> int:
    """Accept only the bounded canonical decimal fields emitted by the collector."""
    if not re.fullmatch(r"0|[1-9][0-9]{0,8}", field):
        raise ValueError("invalid Rust syntax report integer")
    return int(field)


def read_report(source: bytes, parser_fd: int) -> list[str]:
    """Bind the receipt to this invocation and immutable input, then admit its envelope."""
    if len(source) > MAX_SOURCE:
        raise ValueError("Rust source exceeds its limit")
    nonce = secrets.token_hex(16)
    flags = os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING
    with os.fdopen(os.memfd_create("rust-source", flags), "w+b") as image:
        if image.write(source) != len(source):
            raise OSError("incomplete Rust source write")
        image.flush()
        seals = fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
        fcntl.fcntl(image, fcntl.F_ADD_SEALS, seals | fcntl.F_SEAL_WRITE)
        info = os.fstat(image.fileno())
        image.seek(0)
        # Sparse reserved extent bounds the worker's stdout, including a faulty writer.
        with os.fdopen(
            os.memfd_create("rust-syntax", flags), "w+b", buffering=0
        ) as report:
            os.ftruncate(report.fileno(), MAX_REPORT + 1)
            fcntl.fcntl(report, fcntl.F_ADD_SEALS, seals)
            try:
                result = subprocess.run(
                    [f"/proc/self/fd/{parser_fd}", nonce],
                    stdin=image,
                    stdout=report,
                    stderr=subprocess.DEVNULL,
                    env={"LC_ALL": "C"},
                    pass_fds=(parser_fd,),
                    timeout=60,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                raise ValueError("Rust syntax collection timed out") from None
            size = report.tell()
            if result.returncode or not 0 < size <= MAX_REPORT:
                raise ValueError(
                    "Rust parser failed or produced an invalid report size"
                )
            report.seek(0)
            data = report.read(size)
    if (
        len(data) != size
        or not data.endswith(b"\n")
        or data.count(b"\n") > MAX_RECORDS + 2
    ):
        raise ValueError("incomplete or oversized Rust syntax report")
    try:
        lines = data[:-1].decode("ascii").split("\n")
    except UnicodeDecodeError:
        raise ValueError("invalid Rust syntax report encoding") from None
    header = f"YT-RUST-SYNTAX\t1\t{nonce}\t{info.st_dev}\t{info.st_ino}\t{len(source)}"
    if len(lines) < 2 or lines[0] != header:
        raise ValueError("Rust syntax report source or request mismatch")
    footer = lines[-1].split("\t")
    if len(footer) != 6 or footer[:2] != ["END", nonce]:
        raise ValueError("incomplete Rust syntax report trailer")
    # Each category count is independent; a stale or dropped suffix is never a success.
    expected = [number(value) for value in footer[2:]]
    counts = dict.fromkeys("DCXB", 0)
    for line in lines[1:-1]:
        tag = line.partition("\t")[0]
        if tag not in counts:
            raise ValueError("unknown Rust syntax report tag")
        counts[tag] += 1
    if list(counts.values()) != expected:
        raise ValueError("Rust syntax report count mismatch")
    return lines[1:-1]


class Coordinates:
    """Translate absolute source octets to end-exclusive line and byte columns."""

    def __init__(self, source: bytes):
        self.source = source
        self.starts = array("I", [0])
        self.starts.extend(match.end() for match in re.finditer(b"\n", source))

    def offsets(self, raw: str, within: tuple[int, int]) -> tuple[int, int]:
        fields = raw.split(":")
        if len(fields) != 2:
            raise ValueError("invalid Rust syntax range")
        a, b = map(number, fields)
        if not within[0] <= a < b <= within[1] or any(
            pos < len(self.source) and self.source[pos] & 0xC0 == 0x80 for pos in (a, b)
        ):
            raise ValueError("invalid Rust source byte boundary")
        return a, b

    def span(self, pair: tuple[int, int]) -> list[int]:
        a, b = pair
        la, lb = bisect_right(self.starts, a), bisect_right(self.starts, b)
        return [la, a - self.starts[la - 1], lb, b - self.starts[lb - 1]]

    def text(self, pair: tuple[int, int]) -> str:
        return self.source[pair[0] : pair[1]].decode("utf-8")


def scan_rust(source: bytes, parser_fd: int) -> dict:
    """Index lexical Rust facts only; aliases, macro expansion and dispatch remain open."""
    lines = read_report(source, parser_fd)
    coords = Coordinates(source)
    declarations: list[dict] = []
    owners: list[tuple[int, int]] = []
    names: set[str] = set()
    sites: list[dict] = []
    call_ranges: set[tuple[int, int]] = set()
    exits: list[dict] = []
    boundaries: list[dict] = []
    for line in lines:
        fields = line.split("\t")
        if len(fields) < 4:
            raise ValueError("incomplete Rust syntax record")
        tag, owner_field, kind, raw_range, *extra = fields
        if (
            kind not in KINDS[tag]
            or len(extra) != {"D": 2, "C": 3, "X": 0, "B": 0}[tag]
        ):
            raise ValueError("invalid Rust syntax record")
        parent = None if owner_field == "-" else number(owner_field)
        if parent is not None and parent >= len(owners):
            raise ValueError("invalid Rust syntax owner")
        extent = coords.offsets(
            raw_range, (0, len(source)) if parent is None else owners[parent]
        )
        owner = None if parent is None else declarations[parent]["id"]
        location = coords.span(extent)
        if tag == "D":
            name_range, params = extra
            anonymous = {"Closure": "<closure>", "AsyncBlock": "<async>"}.get(kind)
            if (name_range == "-") != (anonymous is not None):
                raise ValueError("invalid Rust declaration name")
            name_end = extent[0]
            if anonymous is None:
                name_bounds = coords.offsets(name_range, extent)
                name = coords.text(name_bounds)
                name_end = name_bounds[1]
            else:
                name = anonymous
            identifier = f"{name}@{location[0]}:{location[1]}"
            if identifier in names:
                raise ValueError("duplicate Rust declaration identity")
            names.add(identifier)
            entry = {
                "id": identifier,
                "parent": owner,
                "kind": kind,
                "name": name,
                "span": location,
            }
            has_params = kind in {
                "Function",
                "Method",
                "TraitMethod",
                "ForeignFunction",
                "Closure",
            }
            if has_params != (params != "-"):
                raise ValueError("invalid Rust parameters")
            if has_params:
                position = coords.offsets(params, extent)
                if position[0] < name_end:
                    raise ValueError("invalid Rust parameter order")
                entry.update(
                    parameters=coords.text(position),
                    parameter_span=coords.span(position),
                )
            declarations.append(entry)
            owners.append(extent)
        elif tag == "C":
            # Nested calls can share a start, but never their entire span.
            if extent in call_ranges:
                raise ValueError("duplicate Rust call span")
            call_ranges.add(extent)
            raw_callee, raw_receiver, raw_args = extra
            callee = coords.offsets(raw_callee, extent)
            if (kind == "MethodCall") != (raw_receiver != "-") or (
                kind == "Macro" and raw_args
            ):
                raise ValueError("invalid Rust receiver or macro operands")
            receiver = None
            if raw_receiver != "-":
                position = coords.offsets(raw_receiver, extent)
                if position[1] > callee[0]:
                    raise ValueError("invalid Rust receiver order")
                receiver = coords.span(position)
            operands = []
            previous = callee[1]
            for arg in raw_args.split(",") if raw_args else ():
                position = coords.offsets(arg, extent)
                if position[0] < previous:
                    raise ValueError("invalid Rust argument order")
                operands.append({"kind": "positional", "span": coords.span(position)})
                previous = position[1]
            sites.append(
                {
                    "kind": kind,
                    "owner": owner,
                    "span": location,
                    "callee": coords.span(callee),
                    "receiver": receiver,
                    "operands": operands,
                }
            )
        else:
            (exits if tag == "X" else boundaries).append(
                {"owner": owner, "kind": kind, "span": location}
            )
    # Rust use trees, extern crates and out-of-line modules remain indexed boundaries.
    # No package graph, ABI, cfg, expanded macro or resolved import is inferred here.
    return {
        "declarations": declarations,
        "sites": sites,
        "exits": exits,
        "boundaries": boundaries,
        "imports": [],
    }
