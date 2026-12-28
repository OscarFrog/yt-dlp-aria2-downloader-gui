# SPDX-License-Identifier: MIT
"""
Manage local private state, direct-transfer plans and safe media publication.

Project: yt-dlp-aria2-downloader-gui
Repository path: private-aria2-plan.py

The helper selects and validates local private storage before secret writes,
keeps media URLs and headers in owner-only plans, and publishes completed media
without replacing existing names. Shared destinations receive an exclusive
media-only copy; sensitive transport and browser state remains local.

This file is intentionally non-executable. Invoke it explicitly with python3.
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import secrets
import signal
import stat
import sys
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from pathlib import Path
from contextlib import contextmanager, redirect_stderr
from typing import Literal, TypeGuard, TypedDict
from urllib.parse import urlsplit


EXIT_VALIDATION = 65
EXIT_IO = 70

HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
DIRECT_REPLAY_SAFE_HEADERS = frozenset(
    {
        "accept",
        "accept-language",
        "sec-fetch-mode",
        "user-agent",
    }
)
# yt-dlp retains Unicode letters/numbers and colons in format identifiers.
# They are literal component-name data, never selectors or shell arguments.
# Keep path separators, whitespace and control characters outside this set.
FORMAT_ID_RE = re.compile(r"^[\w.:-]+$")
EXTENSION_RE = re.compile(r"^[A-Za-z0-9]+$")
STAGING_NAME_RE = re.compile(r"^item-[0-9]{3}\.download$")
RESOURCE_BUSY_MESSAGE = 'media resources remain reserved after an unconfirmed shutdown; inspect the preserved session'
LOCAL_DISK_FILESYSTEMS = frozenset({0xEF53, 0x58465342, 0x9123683E, 0x2FC12FC1})
LOCAL_MEMORY_FILESYSTEMS = frozenset({0x01021994})
# yt-dlp implements these transfers itself with --downloader dash:native.
# Every other protocol may hand the media URL to FFmpeg, sometimes only after
# reading a manifest, so its transfer must run while FFmpeg is unavailable.
SELF_CONTAINED_PROTOCOLS = frozenset({
    "http", "https", "ftp", "ftps", "http_dash_segments", "http_dash_segments_generator",
    "f4m", "ism", "mhtml",
})
NO_REPLACE_UNSUPPORTED = frozenset(
    {errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP, errno.ENOTSUP}
)


class MachineOutputError(OSError):
    """The helper could not deliver its reply to the calling process."""


class PlanError(Exception):
    """Expected failure whose message contains only controlled diagnostic data."""

    diagnostic_id = "PLAN_INVALID"

    def __init__(self, message: str, *, diagnostic_id: str | None = None,
                 errno_number: object = None) -> None:
        super().__init__(message)
        if diagnostic_id is not None:
            self.diagnostic_id = diagnostic_id
        self.errno_number = errno_number


class LocalStorageRefused(PlanError):
    """The inspected location is unsuitable for local processing."""


class PublicationInterrupted(PlanError):
    """A catchable signal interrupted publication."""

    diagnostic_id = "PUB_INTERRUPTED"

    def __init__(self, signal_number: int) -> None:
        super().__init__("component publication was interrupted")
        self.signal_number = signal_number


class DestinationExistsError(PlanError):
    """A final destination already exists and must not be overwritten."""

    diagnostic_id = "DESTINATION_EXISTS"


class ResourceBusyError(PlanError):
    """A resource remains protected until its owner's cleanup is confirmed."""

    diagnostic_id = "RESOURCE_BUSY"


DIAGNOSTIC_ACTIONS = {
    "PLAN_INVALID": "Check the reported validation reason and the selected download settings.",
    "HLS_LIVE_UNSAFE": "Use a non-live HLS recording with unambiguous metadata; do not bypass the private transport check.",
    "TRANSPORT_UNSAFE": "Choose the complete media or another source or format; do not bypass the private transport check.",
    "IO_ERROR": "Check the affected storage and its permissions before starting another download.",
    "PRIVATE_STORAGE": "Check that a writable private local storage location is available.",
    "SPACE": "Check free space and quotas on the private local media disk.",
    "SPACE_UNKNOWN": "Check available local space; the required capacity could not be established.",
    "FORMAT_UNSAFE": "Check the selected formats or update the extractor; keep format identifiers unchanged.",
    "NAME_TOO_LONG": "Use a shorter media name; component and fragment suffixes also need space.",
    "DESTINATION_EXISTS": "Inspect the existing media or choose a different destination; do not overwrite it.",
    "RESOURCE_BUSY": "Wait for a confirmed shutdown or inspect the preserved session; do not remove its locks or checkpoints.",
    "CLEANUP_PRESERVED": "Inspect the preserved entries after consumers have stopped; do not remove ambiguous data automatically.",
    "PUB_REFUSED": "Check the source and destination identities; keep any recovery files for inspection.",
    "PUB_IO": "Check the storage involved in the reported publication step.",
    "MEDIA_READ_ACCESS": "Check directory traversal, access controls and the share's server-side permissions.",
    "PUB_UNCERTAIN": "Inspect the destination and local recovery files before starting another download; do not delete uncertain files.",
    "PUB_INTERRUPTED": "Inspect any remaining media before deciding whether to start another download.",
    "PUB_UNSUPPORTED": "Choose a destination that supports atomic no-overwrite publication.",
    "TEMPORARY_PRESERVED": "After consumers stop, inspect .yt-dlp-publish.*.partial in the destination before retrying.",
}
PUBLICATION_OPERATIONS = {
    "source-directory": "opening the local source directory",
    "destination-directory": "opening the destination directory",
    "collision-check": "checking the destination for existing media",
    "source-open": "opening the local source",
    "source-validation": "checking the source identity",
    "temporary-create": "creating the destination copy",
    "temporary-validation": "checking the destination temporary",
    "copy-read": "reading the local source",
    "copy-write": "copying media to the destination",
    "sync": "synchronizing the destination copy (fsync)",
    "copy-validation": "checking the completed copy",
    "identity-validation": "rechecking the destination identity",
    "rename": "publishing the final name atomically",
    "link": "publishing the final name with an atomic hard link",
    "temporary-cleanup": "removing the temporary link to the published media",
    "confirmation": "confirming the published result",
    "result-record": "reporting the published path",
    "close-temporary": "closing the destination copy",
    "close-source": "closing the local source",
    "directory-sync": "saving the published name in the destination directory",
    "directory-close": "closing the publication directories",
    "handler-restoration": "restoring publication signal handlers",
}


def diagnostic_errno(number: object) -> int | str:
    """Never stringify an exception-owned value or confuse bool with errno."""
    return number if type(number) is int and 1 <= number <= 4095 else "none"


def render_diagnostic(identifier: str, message: str, *, severity: str = "Error",
                      errno_number: object = None, io_failure: bool = False,
                      publication: tuple | None = None, output_failure: bool = False) -> None:
    """Render controlled stderr data only; never select status or perform recovery."""
    if sys.stderr is None or getattr(sys.stderr, "closed", False) is True:
        return
    identifier = identifier if identifier in DIAGNOSTIC_ACTIONS else "PLAN_INVALID"
    fields = []
    source_state, attempted, published = "unverified", False, False
    if publication is not None:
        stage, source_state, attempted, published = publication
        stage = stage if stage in PUBLICATION_OPERATIONS else "unknown"
        fields.append(f"stage={stage}")
        message += " while " + PUBLICATION_OPERATIONS.get(stage, "performing an unknown publication operation")
    number = diagnostic_errno(errno_number)
    if io_failure or errno_number is not None:
        fields.append(f"errno={number}")
        fields.append("code=" + errno.errorcode.get(number, "UNKNOWN"))
    details = " (" + ", ".join(fields) + ")" if fields else ""
    print(f"{severity}: [{identifier}] {message}{details}", file=sys.stderr)
    if output_failure:
        print("Cause: The helper could not write the result to standard output.", file=sys.stderr)
    elif io_failure or errno_number is not None:
        causes = {
            errno.EIO: "The storage operation reported an input/output error.",
            errno.ESTALE: "The filesystem reported a stale handle; its visible state needs rechecking.",
            errno.ENOTCONN: "The filesystem connection is unavailable.",
            errno.EACCES: "Access was denied by the filesystem or its permissions.",
            errno.EPERM: "The filesystem did not permit the operation.",
            errno.EROFS: "The filesystem is read-only.",
            errno.ENOSPC: "The filesystem reported insufficient free space.",
            errno.EDQUOT: "The filesystem reported that a storage quota was exceeded.",
            errno.EOPNOTSUPP: "The filesystem does not support the requested operation.",
        }
        print("Cause: " + causes.get(number, "The cause of the operating-system failure is unknown."), file=sys.stderr)
    action = DIAGNOSTIC_ACTIONS[identifier]
    if output_failure:
        action = "Check the result channel and inspect existing files before retrying."
    elif identifier in {"IO_ERROR", "PUB_IO"}:
        action = {
            errno.ENOSPC: "Check available space and quotas on the storage involved; use a location with sufficient capacity.",
            errno.EDQUOT: "Check the storage quota with its owner or choose another authorized location.",
            errno.EACCES: "Check access permissions with the storage owner and use an authorized writable location.",
            errno.EPERM: "Check access permissions with the storage owner and use an authorized writable location.",
            errno.EROFS: "Check whether the mount is read-only or choose an authorized writable location.",
            errno.ENOTCONN: "Check the network mount connection and its state before making another request.",
            errno.ESTALE: "Recheck the mount and directory identity before making another request.",
            errno.EIO: "Inspect the storage or connection involved and keep any recovery files.",
            errno.EOPNOTSUPP: "Check that the filesystem supports the reported operation.",
        }.get(number, action)
    print("Action: " + action, file=sys.stderr)
    if publication is not None:
        source_messages = {
            "unverified": "The source has not been verified by this publication attempt.",
            "identity-checked": "Publication did not delete the local source; verify it before recovery.",
            "copy-checked": "The local source passed the copy checks and was not deleted by this operation; inspect it before recovery.",
            "changed": "The source or copy changed; keep the remaining files for inspection.",
        }
        outcome = ("A destination result may already exist; success was not acknowledged."
                   if attempted or published else "No new final name was published by this attempt.")
        print("Recovery: " + source_messages.get(source_state, source_messages["unverified"]) + " " + outcome, file=sys.stderr)


def report_error(error: PlanError | OSError, command: str) -> None:
    """Keep useful controlled validation reasons, never raw OS exception data."""
    publication = getattr(error, "publication_diagnostic", None)
    uncertain = publication is not None and (publication[2] or publication[3])
    output_failure = isinstance(error, MachineOutputError) and publication is None
    if isinstance(error, OSError):
        identifier = "PUB_UNCERTAIN" if uncertain else "PUB_IO" if publication is not None else "IO_ERROR"
        if output_failure:
            message = ("components already published, result delivery failed"
                       if command == "commit" else "result delivery failed")
        else:
            message = "media publication failed" if publication is not None else "operating-system failure"
        number = error.errno
    else:
        identifier = error.diagnostic_id
        if uncertain and identifier not in {"PUB_INTERRUPTED", "DESTINATION_EXISTS"}:
            identifier = "PUB_UNCERTAIN"
        if identifier == "PLAN_INVALID":
            identifier = {"private-root": "PRIVATE_STORAGE", "coordination-roots": "PRIVATE_STORAGE",
                          "cleanup-workspace": "CLEANUP_PRESERVED", "publish-media": "PUB_REFUSED"}.get(command, identifier)
        message = str(error)
        number = error.errno_number
    try:
        render_diagnostic(identifier, message, errno_number=number, io_failure=isinstance(error, OSError),
                          severity="Interrupted" if isinstance(error, PublicationInterrupted) else "Error",
                          publication=publication, output_failure=output_failure)
    except OSError as secondary:
        error.add_note(f"Reporting this failure also failed (errno {diagnostic_errno(secondary.errno)}).")


def filesystem_type(descriptor: int) -> int:
    """Read the filesystem containing an opened inode, not a pathname guess."""
    libc = ctypes.CDLL(None, use_errno=True)
    result = ctypes.create_string_buffer(256)
    fstatfs = libc.fstatfs
    fstatfs.argtypes = [ctypes.c_int, ctypes.c_void_p]
    fstatfs.restype = ctypes.c_int
    if fstatfs(descriptor, ctypes.byref(result)) != 0:
        raise OSError(ctypes.get_errno(), "unable to inspect filesystem")
    return ctypes.c_ulong.from_buffer(result).value


def require_local_filesystem(descriptor: int, *, disk: bool = False) -> None:
    allowed = LOCAL_DISK_FILESYSTEMS
    if not disk:
        allowed = allowed | LOCAL_MEMORY_FILESYSTEMS
    if filesystem_type(descriptor) not in allowed:
        raise LocalStorageRefused("directory is not on a supported local filesystem")


def descriptor_mount_id(descriptor: int) -> int:
    """Read the opened mount identity; st_dev cannot distinguish bind mounts."""
    try:
        # Preserve CR and read through EOF before trusting the single mount ID.
        mount_id = None
        with open(f"/proc/self/fdinfo/{descriptor}", encoding="ascii", newline="\n") as descriptor_info:
            for line in descriptor_info:
                if not line.endswith("\n") or "\r" in line:
                    raise ValueError("incomplete or malformed descriptor information")
                if line.startswith("mnt_id:"):
                    field = re.fullmatch(r"mnt_id:[ \t]*([0-9]+)\n", line)
                    if field is None or mount_id is not None:
                        raise ValueError("invalid or duplicate mount identity")
                    mount_id = int(field[1])
        if mount_id is None:
            raise ValueError("missing mount identity")
        return mount_id
    except (OSError, ValueError) as exc:
        raise PlanError("unable to authenticate mount identity; preserving workspace") from exc


@contextmanager
def directory_descriptor(path: Path, *, trusted_chain: bool = False):
    """Anchor each physical path component without following symlinks."""
    if not path.is_absolute() or ".." in path.parts:
        raise PlanError("directory must use an absolute physical path")
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for component in path.parts[1:]:
            parent = descriptor
            descriptor = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=parent,
            )
            # Linux may release the parent descriptor even when close reports an error.
            os.close(parent)
            if trusted_chain:
                metadata = os.fstat(descriptor)
                if metadata.st_uid not in {0, os.geteuid()}:
                    raise LocalStorageRefused("directory chain has an untrusted owner")
                if metadata.st_mode & 0o022 and not metadata.st_mode & stat.S_ISVTX:
                    raise LocalStorageRefused("directory chain is writable without sticky protection")
        yield descriptor
    except BaseException as primary:
        try:
            os.close(descriptor)
        except OSError as cleanup:
            primary.add_note(f"Directory cleanup also failed (errno {cleanup.errno}).")
        raise
    else:
        os.close(descriptor)


def require_private_directory_descriptor(descriptor: int) -> None:
    metadata = os.fstat(descriptor)
    if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
        raise PlanError("private directory must belong to the current user with mode 0700")


def private_root_candidates(*, disk: bool, no_runtime: bool) -> list[tuple[Path, bool]]:
    candidates: list[tuple[Path, bool]] = []
    if disk:
        cache = os.environ.get("XDG_CACHE_HOME", "")
        home = os.environ.get("HOME", "")
        if cache:
            candidates.append((Path(cache), False))
        if home:
            candidates.append((Path(home) / ".cache", False))
        candidates.append((Path("/var/tmp"), False))
    else:
        runtime = os.environ.get("XDG_RUNTIME_DIR", "")
        if runtime and not no_runtime:
            candidates.append((Path(runtime), True))
        candidates.extend(((Path("/tmp"), False), (Path("/var/tmp"), False)))
    return candidates


@contextmanager
def release_private_resource(operation: str, release: Callable[[], None]) -> Iterator[None]:
    """Release the resource once and preserve an earlier failure."""
    try:
        yield
    except BaseException as primary:
        try:
            release()
        except OSError as secondary:
            primary.add_note(f"{operation} also failed (errno {diagnostic_errno(secondary.errno)}).")
        raise
    else:
        release()


def prepare_private_root(parent: Path, *, runtime: bool, disk: bool) -> Path:
    """Create only our own leaf, then prove its privacy before any secret write."""
    leaf = f"yt-dlp-aria2-downloader-{os.geteuid()}"
    reject_controls(str(parent), "private root", reject_whitespace=False)
    with directory_descriptor(parent, trusted_chain=True) as parent_fd:
        require_local_filesystem(parent_fd, disk=disk)
        if runtime:
            require_private_directory_descriptor(parent_fd)
        try:
            os.mkdir(leaf, mode=0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
        root_fd = os.open(
            leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=parent_fd,
        )
        with release_private_resource("Private-root directory close", partial(os.close, root_fd)):
            require_private_directory_descriptor(root_fd)
            require_local_filesystem(root_fd, disk=disk)
            probe_name = f".probe-{secrets.token_hex(16)}"
            probe_fd = os.open(
                probe_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600, dir_fd=root_fd,
            )
            with (
                release_private_resource("Private-root probe unlink", partial(os.unlink, probe_name, dir_fd=root_fd)),
                release_private_resource("Private-root probe close", partial(os.close, probe_fd)),
            ):
                probe_stat = os.fstat(probe_fd)
                if (
                    not stat.S_ISREG(probe_stat.st_mode)
                    or probe_stat.st_uid != os.geteuid()
                    or stat.S_IMODE(probe_stat.st_mode) != 0o600
                ):
                    raise PlanError("filesystem does not enforce private file permissions")
                remaining = memoryview(b"private storage probe\n")
                while remaining:
                    written = os.write(probe_fd, remaining)
                    if written <= 0:
                        raise OSError(errno.EIO, "private storage probe made no write progress")
                    remaining = remaining[written:]
                os.fsync(probe_fd)
            root_stat = os.fstat(root_fd)
            visible = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
            if (visible.st_dev, visible.st_ino) != (root_stat.st_dev, root_stat.st_ino):
                raise PlanError("private directory changed during validation")
            if directory_identity(parent / leaf) != (root_stat.st_dev, root_stat.st_ino):
                raise PlanError("private directory path changed during validation")
            return parent / leaf


def select_private_root(*, disk: bool = False, no_runtime: bool = False) -> Path:
    """Temporary storage may fall back; coordination must use every old root."""
    for parent, runtime in private_root_candidates(disk=disk, no_runtime=no_runtime):
        try:
            return prepare_private_root(parent, runtime=runtime, disk=disk)
        except (OSError, PlanError):
            # No candidate receives secrets until every privacy check passes.
            # Existing user directories are never chmod'ed to make them usable.
            continue
    kind = "local disk workspace" if disk else "local private temporary directory"
    raise PlanError(f"no safe writable {kind} is available; check local storage and permissions")


def write_machine_output(payload: bytes) -> None:
    """Deliver the complete byte protocol or fail before reporting success."""
    if sys.stdout is None or sys.stdout.closed:
        raise MachineOutputError(errno.EBADF, "machine output is unavailable")
    remaining = memoryview(payload)
    try:
        descriptor = sys.stdout.fileno()
        while remaining:
            written = os.write(descriptor, remaining)
            if written <= 0:
                raise OSError(errno.EIO, "machine output made no write progress")
            remaining = remaining[written:]
    except OSError as exc:
        raise MachineOutputError(exc.errno, "result delivery failed") from exc


def write_path_records(paths: Sequence[Path | str]) -> None:
    """Keep filesystem bytes, including names outside the text encoding."""
    write_machine_output(b"".join(os.fsencode(path) + b"\n" for path in paths))


def private_root(args: argparse.Namespace) -> int:
    write_path_records([select_private_root(disk=args.disk, no_runtime=args.no_runtime)])
    return 0


def coordination_roots(_args: argparse.Namespace) -> int:
    """Require every historical lock namespace, even after a transient failure."""
    roots = []
    identities = set()
    for parent, runtime in private_root_candidates(disk=False, no_runtime=True):
        root = prepare_private_root(parent, runtime=runtime, disk=False)
        identity = directory_identity(root)
        # Authenticate each path before deduplicating aliases of the same root.
        if identity not in identities:
            roots.append(root)
            identities.add(identity)
    if not roots:
        raise PlanError('no coordination directory is available')
    write_path_records(roots)
    return 0


def media_local_safe(args: argparse.Namespace) -> int:
    explicit = getattr(args, "print_verdict", False)
    try:
        with directory_descriptor(Path(args.output_dir), trusted_chain=True) as descriptor:
            require_local_filesystem(descriptor)
    except (OSError, PlanError) as exc:
        if not explicit:
            return 1
        # Invalid paths and failed inspections give no storage verdict.
        if not isinstance(exc, LocalStorageRefused):
            raise
        verdict = b"workspace\n"
    else:
        if not explicit:
            return 0
        verdict = b"local\n"
    write_machine_output(verdict)
    return 0


def reject_controls(value: str, label: str, *, reject_whitespace: bool) -> None:
    for character in value:
        codepoint = ord(character)

        if (
            codepoint < 0x20
            or codepoint == 0x7F
            or 0xD800 <= codepoint <= 0xDFFF
            or (reject_whitespace and character.isspace())
        ):
            raise PlanError(f"{label} contains an unsafe control/whitespace character")


def require_private_regular_file(path: Path, label: str) -> None:
    try:
        file_stat = path.lstat()
    except FileNotFoundError as exc:
        raise PlanError(f"{label} does not exist") from exc

    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise PlanError(f"{label} must be a regular non-symlink file")

    if file_stat.st_uid != os.geteuid():
        raise PlanError(f"{label} must be owned by the current user")

    if stat.S_IMODE(file_stat.st_mode) & 0o077:
        raise PlanError(f"{label} must not be accessible by group or other users")


def resolve_output_directory(raw_path: str) -> Path:
    path = Path(raw_path)

    if not path.is_absolute():
        raise PlanError("output directory must be absolute")

    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise PlanError("unable to resolve output directory") from exc

    if not resolved.is_dir():
        raise PlanError("output directory is not a directory")

    return resolved


def resolve_staging_directory(raw_path: str, output_dir: Path) -> Path:
    path = Path(raw_path)

    if not path.is_absolute():
        raise PlanError("staging directory must be absolute")

    try:
        staging_stat = path.lstat()
    except FileNotFoundError as exc:
        raise PlanError("staging directory does not exist") from exc

    if stat.S_ISLNK(staging_stat.st_mode) or not stat.S_ISDIR(staging_stat.st_mode):
        raise PlanError("staging directory must be a non-symlink directory")

    if staging_stat.st_uid != os.geteuid():
        raise PlanError("staging directory must be owned by the current user")

    if stat.S_IMODE(staging_stat.st_mode) != 0o700:
        raise PlanError("staging directory must have mode 0700")

    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise PlanError("unable to resolve staging directory") from exc

    if resolved.parent != output_dir:
        raise PlanError("staging directory must be a direct child of output directory")

    with directory_descriptor(resolved, trusted_chain=True) as descriptor:
        require_local_filesystem(descriptor)
        if os.fstat(descriptor).st_dev != output_dir.stat().st_dev:
            raise PlanError("staging directory must share the output filesystem")

    return resolved


def entry_present(path: Path) -> bool:
    """Treat dangling links as present and propagate inconclusive lookups."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def resolve_private_output_path(raw_path: str, staging_dir: Path, label: str) -> Path:
    path = Path(raw_path)

    if not path.is_absolute():
        raise PlanError(f"{label} must be absolute")

    if path.name in {"", ".", ".."}:
        raise PlanError(f"{label} has an invalid basename")

    try:
        resolved_parent = path.parent.resolve(strict=True)
    except OSError as exc:
        raise PlanError(f"unable to resolve parent directory for {label}") from exc

    if resolved_parent != staging_dir:
        raise PlanError(f"{label} must be created inside the staging directory")

    resolved = resolved_parent / path.name

    if entry_present(resolved):
        raise PlanError(f"{label} already exists")

    return resolved


def read_json(path: Path, label: str) -> object:
    require_private_regular_file(path, label)

    try:
        with directory_descriptor(path.parent, trusted_chain=True) as parent_fd:
            require_local_filesystem(parent_fd)
            descriptor = os.open(
                path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=parent_fd
            )
            with release_private_resource("Private JSON descriptor close", partial(os.close, descriptor)):
                # The descriptor remains owned even if stream construction fails.
                handle = os.fdopen(descriptor, "r", encoding="utf-8", closefd=False)
                with release_private_resource("Private JSON stream close", handle.close):
                    metadata = os.fstat(descriptor)
                    if (
                        not stat.S_ISREG(metadata.st_mode)
                        or metadata.st_uid != os.geteuid()
                        or stat.S_IMODE(metadata.st_mode) & 0o077
                    ):
                        raise PlanError(f"{label} changed or is not private")
                    try:
                        return json.load(handle)
                    except (UnicodeError, json.JSONDecodeError):
                        # Keep existing decode failures primary throughout resource cleanup.
                        raise
                    except (ValueError, RecursionError) as exc:
                        raise PlanError(f"unable to read valid JSON from {label}") from exc
    except OSError as exc:
        raise PlanError(
            f"unable to read {label}", diagnostic_id="PRIVATE_STORAGE", errno_number=exc.errno
        ) from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise PlanError(f"unable to read valid JSON from {label}") from exc


def resolve_destination(
    filename: object,
    output_dir: Path,
    label: str,
) -> Path:
    if not isinstance(filename, str) or not filename:
        raise PlanError(f"{label} is absent")

    reject_controls(filename, label, reject_whitespace=False)

    candidate = Path(filename)

    if not candidate.is_absolute():
        candidate = output_dir / candidate

    if candidate.name in {"", ".", ".."}:
        raise PlanError(f"{label} has an invalid basename")

    reject_controls(candidate.name, f"{label} basename", reject_whitespace=False)

    try:
        resolved_parent = candidate.parent.resolve(strict=True)
    except OSError as exc:
        raise PlanError(f"unable to resolve parent directory for {label}") from exc

    if resolved_parent != output_dir:
        raise PlanError(f"{label} escapes the output directory")

    # Preserve the final path component verbatim. Resolving the complete path
    # here would follow a pre-existing final symlink and could silently change
    # the filename that yt-dlp selected.
    return resolved_parent / candidate.name


def validate_url(value: object) -> tuple[str, str, bool]:
    if not isinstance(value, str) or not value:
        raise PlanError("requested format has no URL")

    reject_controls(value, "URL", reject_whitespace=True)

    try:
        parsed = urlsplit(value)
        # urlsplit defers validation of explicit port numbers until access.
        _ = parsed.port
    except ValueError as exc:
        raise PlanError("requested format has an invalid URL") from exc

    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise PlanError("only absolute HTTP(S) format URLs are accepted")

    has_userinfo = parsed.username is not None or parsed.password is not None
    return value, parsed.scheme, has_userinfo


def validate_headers(value: object) -> dict[str, str]:
    if value is None:
        return {}

    if not isinstance(value, dict):
        raise PlanError("http_headers must be a JSON object")

    headers: dict[str, str] = {}

    for raw_name, raw_value in value.items():
        if not isinstance(raw_name, str) or not HEADER_NAME_RE.fullmatch(raw_name):
            raise PlanError("unsafe HTTP header name in yt-dlp plan")

        if not isinstance(raw_value, str):
            raise PlanError("HTTP header value must be a string")

        header_value = raw_value
        reject_controls(
            header_value,
            "HTTP header value",
            reject_whitespace=False,
        )
        headers[raw_name] = header_value

    return headers


def direct_headers_are_replay_safe(headers: dict[str, str]) -> bool:
    normalized_names = [header_name.lower() for header_name in headers]
    return len(normalized_names) == len(set(normalized_names)) and all(
        header_name in DIRECT_REPLAY_SAFE_HEADERS
        for header_name in normalized_names
    )


def format_id_is_representable(value: object) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and FORMAT_ID_RE.fullmatch(value) is not None
    )


def extension_is_representable(value: object) -> bool:
    return (
        isinstance(value, str)
        and EXTENSION_RE.fullmatch(value) is not None
    )


def component_destination(
    root_destination: Path,
    format_info: dict[str, object],
) -> Path:
    format_id = format_info.get("format_id")
    extension = format_info.get("ext")

    if not format_id_is_representable(format_id):
        raise PlanError("requested format has an unsafe format_id", diagnostic_id="FORMAT_UNSAFE")

    if not extension_is_representable(extension):
        raise PlanError("requested format has an unsafe extension")

    base = root_destination.with_suffix(f".{extension}")
    component = base.with_name(
        f"{base.stem}.f{format_id}{base.suffix}"
    )

    if component.parent != root_destination.parent:
        raise PlanError("calculated component path escapes output directory")

    return component


@contextmanager
def private_output(path: Path, payload: str, *, hold_identity: bool):
    """Undo this exclusive creation if writing it or the dependent action fails."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = None
    pin = None
    created = None
    try:
        try:
            with directory_descriptor(path.parent, trusted_chain=True) as parent_fd:
                require_private_directory_descriptor(parent_fd)
                require_local_filesystem(parent_fd)
                parent = os.fstat(parent_fd)
                descriptor = os.open(path.name, flags, 0o600, dir_fd=parent_fd)
                created = os.fstat(descriptor)
        except OSError as exc:
            message = "unable to create private file"
            if descriptor is not None and created is None:
                # The name alone cannot authorize rollback of this empty file.
                message = "private file created but its identity could not be confirmed"
            raise PlanError(message, diagnostic_id="PRIVATE_STORAGE", errno_number=exc.errno) from exc

        if (not stat.S_ISREG(created.st_mode) or created.st_uid != os.geteuid()
                or stat.S_IMODE(created.st_mode) != 0o600):
            raise PlanError("new private file does not enforce owner-only permissions")
        try:
            handle = os.fdopen(descriptor, "w", encoding="utf-8", newline="\n", closefd=False)
            try:
                handle.write(payload)
                handle.flush()
                os.fsync(descriptor)
            except BaseException as first:
                # TextIOWrapper.close may retry a failed buffered write.
                try:
                    handle.close()
                except OSError as secondary:
                    first.add_note(f"Private stream cleanup also failed (errno {secondary.errno}).")
                raise
            else:
                handle.close()
        except UnicodeError as exc:
            raise PlanError("unable to write private file", diagnostic_id="PRIVATE_STORAGE") from exc
        if hold_identity:
            # Pin the inode while the dependent output is created. The data
            # descriptor must report writeback errors before control is yielded.
            pin = os.open(f"/proc/self/fd/{descriptor}", os.O_PATH | os.O_CLOEXEC)
        # close consumes the descriptor number, including on a late Linux error.
        closing, descriptor = descriptor, None
        os.close(closing)
        yield created
        if pin is not None:
            # A late close failure must still run the identity-checked rollback.
            closing, pin = pin, None
            os.close(closing)
    except BaseException as primary:
        if created is not None:
            try:
                with directory_descriptor(path.parent, trusted_chain=True) as parent_fd:
                    if os.path.samestat(parent, os.fstat(parent_fd)) and os.path.samestat(
                        created, os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
                    ):
                        os.unlink(path.name, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
            except (OSError, PlanError):
                primary.add_note("Could not confirm removal of the private output.")
        for owned in (descriptor, pin):
            if owned is not None:
                try:
                    os.close(owned)
                except OSError as cleanup:
                    primary.add_note(f"Private file cleanup also failed (errno {cleanup.errno}).")
        raise


def write_private_new(path: Path, payload: str) -> None:
    with private_output(path, payload, hold_identity=False):
        pass


def require_available_final_destination(
    final_output: Path, final_name: str, expected_identity: tuple[int, int],
) -> None:
    """Check the final name in the recorded directory without reserving it."""
    with directory_descriptor(final_output) as final_fd:
        metadata = os.fstat(final_fd)
        if (metadata.st_dev, metadata.st_ino) != expected_identity:
            raise PlanError("final media destination changed before transfer")
        try:
            os.stat(final_name, dir_fd=final_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise DestinationExistsError("final media destination already exists")
        if directory_identity(final_output) != expected_identity:
            raise PlanError("final media destination changed during preflight")


def build_plan(args: argparse.Namespace) -> int:
    output_dir = resolve_output_directory(args.output_dir)
    staging_dir = resolve_staging_directory(args.staging_dir, output_dir)
    private_dir = Path(args.private_dir)
    with directory_descriptor(private_dir, trusted_chain=True) as private_fd:
        require_private_directory_descriptor(private_fd)
        require_local_filesystem(private_fd)

    plan_path = Path(args.plan)
    plan = read_json(plan_path, "yt-dlp plan")

    root = selected_download(plan)
    root_destination = resolve_destination(
        root.get("filename") or root.get("_filename"),
        output_dir,
        "yt-dlp requested filename",
    )

    final_output_dir = getattr(args, "final_output_dir", None)
    final_output_identity = getattr(args, "final_output_identity", None)
    final_extension = getattr(args, "final_extension", None)
    if any(value is not None for value in (final_output_dir, final_output_identity, final_extension)):
        if not final_output_dir or not final_output_identity or not final_extension:
            raise PlanError("final media preflight requires a directory, identity and extension")
        expected_identity = parse_identity(final_output_identity)
        if not extension_is_representable(final_extension):
            raise PlanError("final media extension is unsafe")
        # The caller supplies only a known postprocessor result extension. Its
        # destination may differ from this plan's private processing workspace.
        final_name = root_destination.with_suffix(f".{final_extension}").name
        final_output = Path(final_output_dir)
        require_available_final_destination(final_output, final_name, expected_identity)

    requested_formats = root.get("requested_formats")

    if requested_formats is None:
        transfers: list[dict[str, object]] = [root]
        destinations = [root_destination]
    else:
        if not isinstance(requested_formats, list) or not requested_formats:
            raise PlanError("requested_formats must be a non-empty JSON array")

        if len(requested_formats) > 16:
            raise PlanError("too many requested formats")

        transfers = []
        destinations = []

        for raw_format in requested_formats:
            if not isinstance(raw_format, dict):
                raise PlanError("requested format is not a JSON object")

            transfers.append(raw_format)
            destinations.append(
                component_destination(root_destination, raw_format)
            )

    if len(set(destinations)) != len(destinations):
        raise PlanError("multiple requested formats resolve to the same destination")

    # Reject known collisions before downloading. Commit must still enforce
    # no-overwrite publication against destinations created after this check.
    for destination in dict.fromkeys([root_destination, *destinations]):
        if entry_present(destination):
            raise DestinationExistsError(
                "destination already exists"
            )

    aria2_input_path = resolve_private_output_path(
        args.aria2_input,
        private_dir,
        "aria2 input file",
    )
    manifest_path = resolve_private_output_path(
        args.manifest,
        private_dir,
        "transfer manifest",
    )

    input_lines: list[str] = []
    manifest_items: list[dict[str, str]] = []

    for index, (transfer, destination) in enumerate(
        zip(transfers, destinations, strict=True)
    ):
        url, url_scheme, has_userinfo = validate_url(transfer.get("url"))
        if has_userinfo:
            raise PlanError("URL user information requires native yt-dlp transport")
        if url_scheme == "https" and not args.allow_https_direct:
            raise PlanError("HTTPS requires native yt-dlp transport on this aria2 build")

        protocol = transfer.get("protocol")
        if not isinstance(protocol, str) or protocol not in {"http", "https"}:
            raise PlanError(
                "unsupported direct-transfer protocol"
            )

        headers = validate_headers(transfer.get("http_headers"))
        if not direct_headers_are_replay_safe(headers):
            raise PlanError(
                "HTTP headers require native yt-dlp transport"
            )

        staging_name = f"item-{index:03d}.download"

        input_lines.append(url)
        input_lines.append(f"  out={staging_name}")

        for header_name in sorted(headers):
            input_lines.append(
                f"  header={header_name}: {headers[header_name]}"
            )

        manifest_items.append(
            {
                "staging_name": staging_name,
                "destination": str(destination),
            }
        )

    manifest = {
        "version": 2,
        "output_dir": str(output_dir),
        "staging_dir": str(staging_dir),
        "output_identity": list(directory_identity(output_dir)),
        "staging_identity": list(directory_identity(staging_dir)),
        "items": manifest_items,
    }

    payload = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")) + "\n"
    with private_output(aria2_input_path, "\n".join(input_lines) + "\n", hold_identity=True) as owned_input:
        if getattr(args, 'with_identities', False):
            with private_output(manifest_path, payload, hold_identity=True) as owned_manifest:
                write_machine_output(ownership_header(owned_input, owned_manifest) + b".")
            return 0
        write_private_new(manifest_path, payload)

    write_machine_output(f"transfer_count={len(manifest_items)}\n".encode("ascii"))
    return 0


def ownership_header(first: os.stat_result, second: os.stat_result) -> bytes:
    """Report the creator's two descriptor identities in the caller's order."""
    return (f"owned {first.st_dev}:{first.st_ino} "
            f"{second.st_dev}:{second.st_ino}\n").encode("ascii")


def normalized_resource_name(name: str) -> str:
    # A conservative alias class also coordinates casefolded/normalizing local
    # filesystems. Names from yt-dlp have already undergone its byte truncation.
    return unicodedata.normalize('NFKC', name).casefold()


class DirectoryIncarnation(TypedDict):
    provider: Literal["linux-file-handle"]
    schema: Literal[1]
    type: int
    handle: str


def valid_directory_incarnation(value: object) -> TypeGuard[DirectoryIncarnation]:
    return (isinstance(value, dict) and
            set(value) == {'provider', 'schema', 'type', 'handle'} and
            value['provider'] == 'linux-file-handle' and
            type(value['schema']) is int and value['schema'] == 1 and
            type(value['type']) is int and 0 <= value['type'] < 2 ** 31 and
            isinstance(value['handle'], str) and
            re.fullmatch(r'(?:[a-f0-9]{2}){1,128}', value['handle']) is not None)


def directory_incarnation(path: Path, expected: tuple[int, int]) -> DirectoryIncarnation | None:
    """Observe an optional opaque kernel handle without reopening it by handle."""
    class FileHandle(ctypes.Structure):
        _fields_ = [('handle_bytes', ctypes.c_uint32), ('handle_type', ctypes.c_int32),
                    ('payload', ctypes.c_ubyte * 128)]

    with directory_descriptor(path) as descriptor:
        before = os.fstat(descriptor)
        if (before.st_dev, before.st_ino) != expected or not stat.S_ISDIR(before.st_mode):
            raise PlanError('destination changed before incarnation observation')
        token = None
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            provider = libc.name_to_handle_at
            provider.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p,
                                 ctypes.POINTER(ctypes.c_int), ctypes.c_int]
            provider.restype = ctypes.c_int
            handle = FileHandle()
            handle.handle_bytes = 128
            mount_id = ctypes.c_int()
            # Linux UAPI: the eight-byte header precedes at most MAX_HANDLE_SZ
            # opaque bytes. AT_EMPTY_PATH inspects this already-open directory.
            # The returned mount ID intentionally does not separate bind aliases.
            if (ctypes.sizeof(FileHandle) == 136 and FileHandle.payload.offset == 8 and
                    provider(descriptor, b'', ctypes.byref(handle), ctypes.byref(mount_id), 0x1000) == 0 and
                    0 < handle.handle_bytes <= 128):
                candidate = {'provider': 'linux-file-handle', 'schema': 1,
                             'type': handle.handle_type,
                             'handle': bytes(handle.payload[:handle.handle_bytes]).hex()}
                if valid_directory_incarnation(candidate):
                    token = candidate
        except (AttributeError, OSError):
            # Missing libc/kernel/filesystem support or permissions cannot
            # turn uncertainty into authority to bypass an active checkpoint.
            pass
        after = os.fstat(descriptor)
        if ((after.st_dev, after.st_ino) != expected or
                not stat.S_ISDIR(after.st_mode)):
            raise PlanError('destination changed during incarnation observation')
    return token


def different_directory_incarnations(left: object, right: object) -> bool:
    # A changed provider, schema, handle type or representation length is not
    # proof of a new inode generation. Unknown identities remain conservative.
    return (valid_directory_incarnation(left) and valid_directory_incarnation(right) and
            left['type'] == right['type'] and len(left['handle']) == len(right['handle']) and
            left['handle'] != right['handle'])


def resource_record_name(state: dict) -> str:
    key = state['key']
    if not isinstance(key, str) or not re.fullmatch(r'[a-f0-9]{64}', key):
        raise PlanError('invalid resource checkpoint key')
    incarnation = state.get('incarnation')
    if incarnation is not None:
        if not valid_directory_incarnation(incarnation):
            raise PlanError('invalid directory incarnation in resource plan')
        key += '-' + hashlib.sha256(json.dumps(incarnation, sort_keys=True).encode()).hexdigest()
    return key + '.resume.json'


def require_private_hls_transport(plan: dict, selected: dict) -> None:
    """Refuse live HLS before yt-dlp can delegate its private URLs to FFmpeg."""
    requested_formats = selected.get('requested_formats')
    formats = requested_formats or [selected]
    if not isinstance(formats, list) or not 1 <= len(formats) <= 16:
        raise PlanError('resource planning requires bounded formats')
    if any(not isinstance(item, dict) for item in formats):
        raise PlanError('invalid planned component')
    if any(item.get('_type', 'video') != 'video' for item in (plan, selected, *formats)):
        raise PlanError('selected replay must contain video metadata, not extraction indirection')
    if selected.get('requested_downloads') is not None or any(
            item is not selected and (item.get('requested_formats') is not None or
                                     item.get('requested_downloads') is not None)
            for item in formats):
        raise PlanError('selected components must not contain nested downloads or formats')
    # The replay keeps the original root and copies selected format fields.
    # Inspect both representations: an override in requested_downloads must not
    # hide live state that yt-dlp restores from the root or a selected component.
    for item in formats:
        unsafe_live = False
        non_live = False
        for metadata in (plan, selected, item):
            live = metadata.get('is_live')
            status = metadata.get('live_status')
            if live is not None and type(live) is not bool:
                unsafe_live = True
            if live is True or (status is not None and status not in
                                ('not_live', 'was_live', 'post_live')):
                unsafe_live = True
            if live is False or status in ('not_live', 'was_live', 'post_live'):
                non_live = True
        protocol = item.get('protocol')
        unknown_protocol = not isinstance(protocol, str) or not protocol
        hls = (not unknown_protocol and
               bool({'m3u8', 'm3u8_native'} & set(protocol.split('+'))))
        if unknown_protocol:
            url = item.get('url')
            if isinstance(url, str):
                try:
                    hls = urlsplit(url).path.lower().endswith('.m3u8')
                except ValueError:
                    pass
        # Generic VOD extraction can omit both live flags but supply its finite
        # duration. This compatibility case never overrides a live/invalid flag,
        # and a sibling format's non-live flag cannot authorize this component.
        duration = item.get('duration', selected.get('duration', plan.get('duration')))
        finite_vod = (type(duration) in (int, float) and 0 < duration < math.inf)
        if (unsafe_live and (hls or unknown_protocol)) or (hls and not (non_live or finite_vod)):
            raise PlanError(
                'Live or uncertain HLS cannot be transferred privately; '
                'FFmpeg may expose URLs or authentication in process arguments. '
                'No media transfer was started.', diagnostic_id='HLS_LIVE_UNSAFE')
    # Check unsafe HLS first, even when a malformed empty selection falls back
    # to the root for that check. Only omission or null means one transfer.
    if requested_formats is not None and not requested_formats:
        raise PlanError('requested_formats must be a non-empty JSON array')


def require_private_transfer_tools(plan: dict, selected: dict) -> None:
    """Refuse transfers that need an external tool to receive the media URL."""
    formats = selected.get('requested_formats') or [selected]
    for item in formats:
        protocols = item.get('protocol')
        names = protocols.split('+') if isinstance(protocols, str) and protocols else []
        url = item.get('url')
        # An empty protocol, like a missing one, leaves the URL scheme to check.
        if any(name.startswith('rtmp') for name in names) or (
                not names and isinstance(url, str) and url.lower().startswith('rtmp')):
            raise PlanError(
                'RTMP cannot be transferred privately; rtmpdump may expose URLs in '
                'process arguments. No media transfer was started.',
                diagnostic_id='TRANSPORT_UNSAFE')
        # A clip or a start offset makes yt-dlp cut the remote media with
        # FFmpeg, even when its protocol is otherwise transferred directly.
        if any(metadata.get(key) for metadata in (plan, selected, item)
               for key in ('section_start', 'section_end')):
            raise PlanError(
                'A clip or partial media cannot be transferred privately; '
                'FFmpeg may expose URLs or authentication in process arguments. '
                'No media transfer was started.', diagnostic_id='TRANSPORT_UNSAFE')


def selected_download(plan: object) -> dict:
    """Restore inherited fields omitted from yt-dlp's selected download delta."""
    if (not isinstance(plan, dict) or not isinstance(downloads := plan.get('requested_downloads'), list)
            or len(downloads) != 1 or not isinstance(downloads[0], dict)):
        raise PlanError('resource planning requires exactly one download')
    # yt-dlp removes fields equal to its root result from requested_downloads.
    # Preserve explicit overrides, including null, but not the unselected
    # formats or a recursively nested requested_downloads list in the replay.
    result = {key: value for key, value in plan.items()
              if key not in ('formats', 'requested_downloads')}
    result.update(downloads[0])
    require_private_hls_transport(plan, result)
    require_private_transfer_tools(plan, result)
    return result


def planned_final_name(destination: Path, root: dict, mode: str, hls: bool) -> str:
    """Derive the same basename at reservation and again at native preflight."""
    if root.get('arte_selection') is not None:
        return destination.stem + '.tracks.mkv'
    if hls and destination.suffix == '.mkv':
        return destination.stem + '.remuxed.mkv'
    return destination.with_suffix('.mkv').name if mode == 'video' else destination.name


def resource_plan(args: argparse.Namespace) -> int:
    output = resolve_output_directory(args.output_dir)
    final = resolve_output_directory(args.final_output_dir)
    expected = parse_identity(args.final_output_identity)
    if directory_identity(final) != expected:
        raise PlanError('destination changed before resource planning')
    incarnation = directory_incarnation(final, expected)
    plan = read_json(Path(args.plan), 'yt-dlp plan')
    root = selected_download(plan)
    # selected_download validated the original object as well as its selected delta.
    assert isinstance(plan, dict)
    destination = resolve_destination(root.get('filename') or root.get('_filename'), output, 'planned filename')
    formats = root.get('requested_formats') or [root]
    if not isinstance(formats, list) or not 1 <= len(formats) <= 16:
        raise PlanError('resource planning requires bounded formats')
    names = [destination.name]
    if root.get('requested_formats'):
        for item in formats:
            if not isinstance(item, dict):
                raise PlanError('invalid planned component')
            names.append(component_destination(destination, item).name)
    # yt-dlp sanitizes the planned basename before this boundary. Reject a
    # component whose derived fragment/metadata suffix could force a further
    # filesystem truncation; it must never escape the reserved family.
    name_limit = min(os.pathconf(output, 'PC_NAME_MAX'), os.pathconf(final, 'PC_NAME_MAX'))
    if any(len(os.fsencode(name)) + 24 > name_limit for name in names):
        raise PlanError('planned component filename is too long for safe resource reservation', diagnostic_id="NAME_TOO_LONG")
    # The alias is comparison data, never a path. NFKC can turn a literal
    # ellipsis into leading dots or a fullwidth solidus into a slash.
    family = normalized_resource_name(destination.stem)
    if not family:
        raise PlanError('invalid resource family')
    # Hierarchical intention locks: foo is exclusive, ancestors shared. Thus
    # foo and foo.f137 conflict even with different final extensions, while
    # foo.a and foo.b can overlap. All acquisitions are nonblocking and sorted.
    families = ['.'.join(family.split('.')[:i]) for i in range(1, len(family.split('.')) + 1)]
    keys = []
    for prefix in families:
        if not prefix:
            continue  # A leading dot has no empty parent family.
        key = hashlib.sha256((str(expected) + '\0' + prefix).encode()).hexdigest()
        keys.append(('exclusive' if prefix == family else 'shared', key))
    request = Path(args.url_file)
    require_private_regular_file(request, 'private request')
    # A sanitized/truncated filename cannot identify the extracted media.
    # Requested downloads may inherit these fields from the plan root; explicit
    # per-download values take precedence, including explicit null values.
    # Signed transfer URLs can refresh without changing this stable identity.
    media_identity = {key: root.get(key)
                      for key in ('id', 'extractor', 'extractor_key')}
    has_media_identity = (
        isinstance(media_identity['id'], str) and bool(media_identity['id'])
        and all(value is None or isinstance(value, str) for value in media_identity.values())
        and bool(media_identity['extractor'] or media_identity['extractor_key']))
    # Incomplete identity still permits a fresh transfer, but cannot authorize
    # a later resume even if another incomplete checkpoint has the same shape.
    binding = None
    if has_media_identity:
        binding_fields = {
            'request': hashlib.sha256(request.read_bytes()).hexdigest(),
            'media': media_identity,
            'identity': expected, 'family': family, 'mode': args.mode, 'hls': args.hls,
            'formats': [(item.get('format_id'), item.get('ext'), item.get('protocol')) for item in formats],
        }
        if root.get('arte_selection') is not None:
            # The policy and exact source identities are part of the output,
            # including subtitle roles and default dispositions. Old records
            # without this binding cannot admit an ARTE multitrack resume.
            binding_fields['arte_selection'] = root['arte_selection']
        if root.get('arte_audio_selection') is not None:
            binding_fields['arte_audio_selection'] = root['arte_audio_selection']
        binding = hashlib.sha256(json.dumps(binding_fields, sort_keys=True).encode()).hexdigest()
    legacy_binding = binding
    if binding is not None and incarnation is not None:
        binding = hashlib.sha256(json.dumps({'legacy_binding': binding,
                                            'incarnation': incarnation}, sort_keys=True).encode()).hexdigest()
    final_name = planned_final_name(destination, root, args.mode, args.hls)
    state = {'version': 2, 'family': family, 'binding': binding,
             'legacy_binding': legacy_binding, 'incarnation': incarnation,
             'transaction': secrets.token_hex(32),
             'output': str(output), 'final': str(final), 'identity': expected,
             'final_name': final_name, 'key': keys[-1][1], 'owned': {}}
    # load-info-json can retry a failed plan by extracting webpage_url again.
    # Remove that fallback from the replay only, preserving the original plan
    # for classification and ownership. Names and selected formats stay frozen.
    replay = dict(plan)
    replay.pop('webpage_url', None)
    replay.pop('original_url', None)
    replay['formats'] = [{key: value for key, value in item.items()
                          if key not in ('webpage_url', 'original_url')}
                         for item in formats]
    # Keep both exclusive creations reversible until the reservation records
    # are delivered. The engine must not adopt a later occupant of either name.
    state_path = Path(args.state)
    replay_path = state_path.with_name('transfer-plan.json')
    # The track reader enforces a byte limit. Keep the compact UTF-8 form
    # used by the selection writer, including for the audio-only replay.
    if root.get('arte_selection') is not None or root.get('arte_audio_selection') is not None:
        replay_payload = json.dumps(replay, ensure_ascii=False, separators=(",", ":"))
    else:
        replay_payload = json.dumps(replay)
    # Release the signed replay last so a late state close failure unwinds it.
    with (
        private_output(replay_path, replay_payload, hold_identity=True) as owned_replay,
        private_output(state_path, json.dumps(state), hold_identity=True) as owned_state,
    ):
        records = sorted(keys, key=lambda item: item[1])
        payload = b"".join(f"{mode} {key}\n".encode("ascii") for mode, key in records)
        if getattr(args, 'with_identities', False):
            payload = ownership_header(owned_state, owned_replay) + payload + b"."
        write_machine_output(payload)
    return 0


def progress_plan(args: argparse.Namespace) -> int:
    """Emit every frozen media component without leaking extraction metadata."""
    root = selected_download(read_json(Path(args.plan), 'yt-dlp plan'))
    formats = root.get('requested_formats') or [root]
    if not isinstance(formats, list) or not 1 <= len(formats) <= 16:
        raise PlanError('progress planning requires bounded formats')
    identifiers = []
    for item in formats:
        identifier = item.get('format_id') if isinstance(item, dict) else None
        if (not format_id_is_representable(identifier)
                or len(identifier) > 128):
            raise PlanError('progress format identifier is unsafe')
        identifiers.append(identifier)
    if len(set(identifiers)) != len(identifiers):
        raise PlanError('duplicate progress format identifier')
    # This is the UTF-8 machine protocol consumed by the Bash progress parser.
    payload = 'YTDLP_PLAN_V2|' + str(len(identifiers)) + '|' + '|'.join(identifiers) + '\n'
    write_machine_output(payload.encode('utf-8'))
    return 0


def in_resource_family(name: str, family: str) -> bool:
    """Match a basename against the reserved, already normalized family."""
    alias = normalized_resource_name(name)
    return alias == family or alias.startswith(family + '.')


def resource_snapshot(state: dict, *, published_name: str | None = None) -> dict:
    """List a family, allowing a published name only for a veto-only save."""
    final = Path(state['final'])
    expected = tuple(state['identity'])
    result = {}
    with directory_descriptor(final) as descriptor:
        # Authenticate the descriptor used for every lookup. Keep it pinned
        # through the final path check so a rename cannot mix generations.
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != expected:
            raise PlanError('resource destination identity changed')
        for name in os.listdir(descriptor):
            if not in_resource_family(name, state['family']):
                continue
            info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            # A separate destination can map the UID of a published file.
            # Only the exact receipt name may be observed solely as a veto.
            if not stat.S_ISREG(info.st_mode) or (info.st_uid != os.geteuid() and name != published_name):
                raise DestinationExistsError('ambiguous pre-existing resource; preserved for inspection')
            result[name] = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
        if directory_identity(final) != expected:
            raise PlanError('resource destination identity changed')
    return result


def replace_private_json(path: Path, payload: dict) -> None:
    with directory_descriptor(path.parent, trusted_chain=True) as descriptor:
        require_private_directory_descriptor(descriptor)
        if entry_present(path):
            require_private_regular_file(path, 'resource ownership record')
        temporary = path.with_name('.ownership-' + secrets.token_hex(16))
        with private_output(temporary, json.dumps(payload, sort_keys=True), hold_identity=True):
            os.replace(temporary.name, path.name, src_dir_fd=descriptor, dst_dir_fd=descriptor)


def resource_registry(registry: Path, state: dict) -> Path:
    """Authenticate the destination bucket without changing existing entries."""
    with directory_descriptor(registry, trusted_chain=True) as descriptor:
        require_private_directory_descriptor(descriptor)
        bucket = 'resources-' + hashlib.sha256(str(tuple(state['identity'])).encode()).hexdigest()
        try:
            os.mkdir(bucket, 0o700, dir_fd=descriptor)
        except FileExistsError:
            pass
    registry = registry / bucket
    with directory_descriptor(registry, trusted_chain=True) as descriptor:
        require_private_directory_descriptor(descriptor)
    return registry


def valid_resource_identity(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(type(part) is int and part >= 0 for part in value))


def valid_resource_inventory(value: object) -> bool:
    # JSON booleans and floats may compare equal to integer stat fields.
    # Timestamps can predate the epoch. Compare their exact values separately.
    return isinstance(value, dict) and all(
        isinstance(entry, list) and len(entry) == 5 and all(type(field) is int for field in entry)
        for entry in value.values()
    )


def checked_resource_location(state: object) -> dict:
    """Validate the fields shared by reservation and native preflight."""
    if not isinstance(state, dict) or not valid_resource_identity(state.get('identity')):
        raise PlanError('invalid resource plan identity')
    if not valid_resource_inventory(state.get('owned')):
        raise PlanError('invalid resource ownership inventory')
    for name in ('final', 'output'):
        raw = state.get(name)
        if not isinstance(raw, str) or not Path(raw).is_absolute() or '..' in Path(raw).parts or '\x00' in raw:
            raise PlanError('invalid resource plan directory')
        try:
            os.fsencode(raw)
        except UnicodeError as exc:
            raise PlanError('invalid resource plan directory encoding') from exc
    family = state.get('family')
    if not isinstance(family, str) or not family:
        raise PlanError('invalid resource family')
    name = state.get('final_name')
    if not isinstance(name, str) or not name or name in ('.', '..') or '/' in name:
        raise PlanError('invalid resource final basename')
    reject_controls(name, 'resource final basename', reject_whitespace=False)
    if not in_resource_family(name, family):
        raise PlanError('final basename is outside the resource family')
    return state


def read_resource_record(path: Path, *, missing_ok: bool = True) -> dict:
    """Only a confirmed missing name is an absent checkpoint."""
    try:
        path.lstat()
    except FileNotFoundError:
        if not missing_ok:
            raise PlanError('resource ownership inventory changed during admission')
        return {}
    record = read_json(path, 'resource ownership')
    if (not isinstance(record, dict) or type(record.get('active')) is not bool
            or not isinstance(record.get('family'), str) or not record['family']
            or not valid_resource_identity(record.get('identity'))):
        raise PlanError('invalid resource ownership checkpoint')
    # Older records may omit this field. A malformed completion marker
    # cannot be treated as permission to resume an unchanged file.
    completed = record.get('completed', '')
    if not isinstance(completed, str) or completed in ('.', '..') or '/' in completed:
        raise PlanError('invalid resource ownership checkpoint')
    reject_controls(completed, 'resource ownership checkpoint', reject_whitespace=False)
    return record


def resource_state(args: argparse.Namespace) -> int:
    state_path = Path(args.state)
    state = checked_resource_location(read_json(state_path, 'resource plan'))
    transaction = state.get('transaction')
    if (not isinstance(transaction, str) or not re.fullmatch(r'[a-f0-9]{64}', transaction)
            or 'binding' not in state or 'key' not in state):
        raise PlanError('invalid resource plan')
    for binding in (state['binding'], state.get('legacy_binding')):
        if binding is not None and (not isinstance(binding, str) or not re.fullmatch(r'[a-f0-9]{64}', binding)):
            raise PlanError('invalid resource plan binding')
    record_name = resource_record_name(state)
    roots = [args.registry] if isinstance(args.registry, str) else args.registry
    registries = []
    failure = None
    identities = set()
    for root in roots:
        try:
            registry = resource_registry(Path(root), state)
            identity = directory_identity(registry)
            if identity in identities:
                continue
            identities.add(identity)
            record = registry / record_name
            if args.action == 'save':
                previous = read_resource_record(record)
                # Partial activation is possible. Only this exact active nonce
                # grants cleanup authority, separately in every old registry.
                if (not state.get('transaction') or not previous.get('active') or
                        previous.get('transaction') != state['transaction']):
                    continue
            registries.append((registry, record))
        except (OSError, PlanError) as exc:
            if args.action == 'admit':
                raise
            # A failed registry must not prevent checkpointing our other copies;
            # it still makes the overall save fail, never an apparent success.
            if failure is None:
                failure = exc
    if registries:
        try:
            checkpoint_resources(args, state_path, state, registries)
        except (OSError, PlanError) as later:
            if failure is None:
                raise
            # Do not replace the first failure's original cause or context.
            # Record only a controlled identifier, never the path or payload.
            reason = (f'errno {diagnostic_errno(later.errno)}' if isinstance(later, OSError)
                      else later.diagnostic_id)
            failure.add_note(f'Further checkpoint failure ({reason}).')
    if failure is not None:
        raise failure
    return 0


def checkpoint_resources(
    args: argparse.Namespace, state_path: Path, state: dict,
    registries: list[tuple[Path, Path]],
) -> None:
    """Make one decision for all admitted roots, retaining the first failed write."""
    failure = None
    # Keep this authenticated inode alive until checkpoint publication. Closing
    # the observation FD before the decision would permit inode recycling
    # between the generation proof and the pathname-based resource snapshot.
    with directory_descriptor(Path(state['final'])) as destination_descriptor:
        pinned = os.fstat(destination_descriptor)
        if ((pinned.st_dev, pinned.st_ino) != tuple(state['identity']) or
                not stat.S_ISDIR(pinned.st_mode)):
            raise PlanError('resource destination changed before checkpoint decision')
        incarnation = directory_incarnation(Path(state['final']), tuple(state['identity']))
        completed_names: set[str] = set()
        if args.action == 'admit':
            # A failed/uncertain stop must retain protection even if a consumer
            # closed inherited lock descriptors. These are per-resource ownership
            # checkpoints, never a PID registry or an authority to signal anyone.
            checkpoints = []
            for registry, _ in registries:
                with directory_descriptor(registry, trusted_chain=True) as descriptor:
                    require_private_directory_descriptor(descriptor)
                    names = os.listdir(descriptor)
                # Unlike glob's best-effort iteration, an unreadable inventory
                # must fail before any activation can replace an old checkpoint.
                checkpoints.extend(read_resource_record(registry / name, missing_ok=False)
                                   for name in names if name.endswith('.resume.json'))
            for other in checkpoints:
                if other.get('identity') != state['identity']:
                    continue
                if (incarnation == state.get('incarnation') and
                        different_directory_incarnations(other.get('incarnation'), incarnation)):
                    continue
                # All applicable histories can veto, even if a different
                # record takes precedence for positive resume evidence.
                if isinstance(other.get('completed'), str):
                    completed_names.add(other['completed'])
                if other.get('active'):
                    family = other.get('family', '')
                    if (family == state['family'] or family.startswith(state['family'] + '.')
                            or state['family'].startswith(family + '.')):
                        raise ResourceBusyError(RESOURCE_BUSY_MESSAGE)
        if state.get('incarnation') is not None and incarnation != state['incarnation']:
            raise PlanError('destination incarnation could not be revalidated; preserving its checkpoint')
        completed = getattr(args, 'completed_path', '')
        workspace_save = args.action == 'save' and state['output'] != state['final']
        if workspace_save and completed:
            # Observe this name only to veto it. Validate the full path after
            # the inventory, before writing either record, as for local media.
            snapshot = resource_snapshot(state, published_name=Path(completed).name)
        else:
            snapshot = resource_snapshot(state)
        # A later local run must not adopt a workspace publication, even
        # when shutdown interrupted receipt processing after the copy.
        binding = None if workspace_save else state['binding']
        # A failed preflight may not even have written its revocation.
        # Only the inventory already accepted at admission can still resume.
        if args.action == 'save' and getattr(args, 'preflight_pending', False) and snapshot != state['owned']:
            binding = None
        if completed:
            completed = resolve_destination(completed, Path(state['final']), 'completed media').name
        if completed and completed not in snapshot:
            if args.action != 'save' or not in_resource_family(completed, state['family']):
                raise PlanError('completed media escaped its reserved family')
            # Only a successfully listed, revalidated destination proves absence.
            binding = None
            failure = PlanError('completed media disappeared before checkpoint')
        checkpoint = {'version': 2, 'binding': binding, 'owned': {} if workspace_save else snapshot,
                      'completed': completed,
                      'incarnation': state.get('incarnation'),
                      'transaction': state['transaction'],
                      'identity': state['identity'], 'family': state['family'], 'active': False}
        if args.action == 'admit':
            previous_records = []
            for registry, record in registries:
                previous = read_resource_record(record)
                # The inventory can legitimately exclude independent families
                # and older generations at other names. None of those claims
                # authorizes overwriting an active record at this exact path.
                if previous.get('active'):
                    raise ResourceBusyError(RESOURCE_BUSY_MESSAGE)
                legacy_record = registry / (state['key'] + '.resume.json')
                if not previous and legacy_record != record:
                    previous = read_resource_record(legacy_record)
                previous_records.append(previous)
            # A legacy passive checkpoint still proves ownership only through its
            # complete original request/media/format binding and unchanged files.
            # Migration writes a separate current record; it never deletes the old
            # record or uses legacy metadata to dismiss an uncertain active owner.
            resumable = False
            for previous in previous_records:
                version = previous.get('version')
                if type(version) is not int or version not in (1, 2):
                    continue
                if (previous.get('active') is not False or
                        previous.get('identity') != state['identity'] or
                        previous.get('family') != state['family']):
                    continue
                recorded = previous.get('incarnation')
                if recorded is None:
                    # Only a plan without an incarnation already has the
                    # original binding in its current binding field.
                    expected_binding = (state.get('legacy_binding') if state.get('incarnation') is not None
                                        else state['binding'])
                elif version == 2 and valid_directory_incarnation(recorded) and recorded == state.get('incarnation'):
                    expected_binding = state['binding']
                else:
                    continue
                if (expected_binding is not None and previous.get('binding') == expected_binding and
                        valid_resource_inventory(previous.get('owned')) and
                        previous.get('owned') == snapshot):
                    resumable = True
            # A .part name is no proof. Only this protocol's previous quiescent
            # checkpoint, media/request/format binding and unchanged file identities can
            # authorize a local native resumption. Network workspaces still restart.
            final_alias = normalized_resource_name(state['final_name'])
            completed_names.update(item['completed'] for item in previous_records
                                   if isinstance(item.get('completed'), str))
            for name in snapshot:
                if (normalized_resource_name(name) == final_alias or
                        name in completed_names):
                    raise DestinationExistsError('final media destination already exists; refusing to overwrite it')
            if snapshot and (not state['binding'] or state['output'] != state['final'] or
                             not resumable):
                raise DestinationExistsError('pre-existing or ambiguous media resources; preserved, not an authorized resume')
            state['owned'] = snapshot
            replace_private_json(state_path, state)
            # Invalidate the previous checkpoint before tools run. A crash cannot
            # turn an unobserved write into a new ownership proof.
            checkpoint.update(active=True, owned={})
        for _, record in registries:
            try:
                replace_private_json(record, checkpoint)
            except (OSError, PlanError) as exc:
                if args.action == 'admit':
                    raise
                if failure is None:
                    failure = exc
        if failure is not None:
            raise failure


def owned_native_input(path: Path, ownership: str | None) -> bool:
    if not ownership:
        return False
    state = read_json(Path(ownership), 'resource admission')
    if (not isinstance(state, dict) or not valid_resource_inventory(state.get('owned'))
            or not isinstance(state.get('output'), str) or not isinstance(state.get('final'), str)):
        raise PlanError('resource admission contains invalid native ownership evidence')
    info = path.stat(follow_symlinks=False)
    observed = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    return (str(path.parent) == state['output'] == state['final'] and
            state['owned'].get(path.name) == observed and stat.S_ISREG(info.st_mode))


def check_native_final(args: argparse.Namespace) -> int:
    """Refuse a known existing native media path and bind retries to its basename."""
    ownership = getattr(args, 'ownership', None)
    if not ownership:
        write_path_records([native_final_template(args)])
        return 0
    ownership_path = Path(ownership)
    original = read_json(ownership_path, 'resource admission')
    if not isinstance(original, dict):
        raise PlanError('resource admission must be a JSON object')
    # A signal can interrupt preflight before it reports a foreign collision.
    # Invalidate first so cleanup cannot checkpoint an unexamined resource; only
    # a fully successful preflight restores this transaction's resume binding.
    invalidated = {**original, 'binding': None, 'legacy_binding': None}
    replace_private_json(ownership_path, invalidated)
    template = native_final_template(args)
    replace_private_json(ownership_path, original)
    write_path_records([template])
    return 0


def native_final_template(args: argparse.Namespace) -> str:
    output_dir = resolve_output_directory(args.output_dir)
    plan = read_json(Path(args.plan), "yt-dlp plan")
    root = selected_download(plan)
    state = None
    if getattr(args, 'ownership', None):
        state = checked_resource_location(read_json(Path(args.ownership), 'resource admission'))
    destination = resolve_destination(
        root.get("filename") or root.get("_filename"),
        output_dir,
        "yt-dlp requested filename",
    )
    expected_identity = parse_identity(args.final_output_identity)
    final_output = Path(args.final_output_dir)
    final_name = planned_final_name(destination, root, args.mode, getattr(args, 'hls', False))
    if state is not None and (
        Path(state['output']) != output_dir or Path(state['final']) != final_output
        or state['identity'] != list(expected_identity)
        or state['family'] != normalized_resource_name(destination.stem)
        or state['final_name'] != final_name
    ):
        raise PlanError('resource admission does not match the native destination')
    if state is not None:
        # A partial or sidecar can appear after admission without changing
        # any of the input or final names inspected below.
        if resource_snapshot(state) != state.get('owned'):
            raise DestinationExistsError('Resource family changed after admission; preserved')
        if state['output'] != state['final']:
            local_state = {**state, 'final': state['output'],
                           'identity': list(directory_identity(Path(state['output'])))}
            if resource_snapshot(local_state):
                raise DestinationExistsError('Local workspace contains an unowned resource; preserved')
    extension = destination.suffix[1:]
    if args.mode == "audio" and not extension_is_representable(extension):
        raise PlanError("native audio filename has an unsupported extension")
    inputs = [destination]
    if root.get('requested_formats'):
        inputs.extend(component_destination(destination, item) for item in root['requested_formats'])
    for candidate in inputs:
        if entry_present(candidate) and not owned_native_input(candidate, getattr(args, 'ownership', None)):
            raise DestinationExistsError('native input already exists without authorized ownership; preserved')
    require_available_final_destination(final_output, final_name, expected_identity)

    # Native extraction can refresh titles/IDs, including a live title's time.
    # Keep its basename bound to the checked plan. Video may choose component
    # extensions; audio also binds its selection to this literal extension so
    # refreshed metadata cannot select another pre-existing input filename.
    # Output templates expand environment variables before metadata fields:
    # emit literal dollars through a constant replacement/default, not $NAME.
    stem = str(destination.with_suffix(""))
    template = stem.replace("%", "%%").replace("$", "%(id&$|$)s")
    return template + ("." + extension if args.mode == "audio" else ".%(ext)s")


def native_transport(transfers: list[dict[str, object]]) -> str:
    """Isolate yt-dlp from FFmpeg unless every protocol is self-contained."""
    if all(isinstance(transfer.get("protocol"), str)
           and transfer["protocol"] in SELF_CONTAINED_PROTOCOLS for transfer in transfers):
        return "native"
    return "isolated"


def write_classification(transport: str, count: int) -> int:
    write_machine_output(f"transport={transport}\ntransfer_count={count}\n".encode("ascii"))
    return 0


def arte_track_policy() -> str:
    """Load the adjacent producer only for plans requiring track selection."""
    source = Path(__file__).with_name("private-art-tracks.py")
    spec = importlib.util.spec_from_file_location("arte_track_policy", source)
    if source.is_symlink() or spec is None or spec.loader is None:
        raise PlanError("track filtering policy is unavailable")
    try:
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except (ImportError, OSError, SyntaxError, ValueError) as exc:
        raise PlanError("track filtering policy is unavailable") from exc
    policy = getattr(module, "POLICY", None)
    if not isinstance(policy, str) or not policy:
        raise PlanError("track filtering policy is unavailable")
    return policy


def classify_plan(args: argparse.Namespace) -> int:
    plan = read_json(Path(args.plan), "yt-dlp plan")
    root = selected_download(plan)
    assert isinstance(plan, dict)  # Already required by selected_download.
    # An indirect URL can resolve to the provider without the engine having
    # selected a track route. Never download the extractor's unchecked default.
    if any(item.get("extractor_key") in ("ArteTV", "ArteTVEmbed")
           or item.get("extractor") in ("ArteTV", "arte:tv", "arte") for item in (plan, root)):
        binding = root.get("arte_selection") or root.get("arte_audio_selection")
        if not isinstance(binding, dict) or binding.get("policy") != arte_track_policy():
            raise PlanError("track filtering is required; analyse the programme using its direct page")

    requested_formats = root.get("requested_formats")

    if requested_formats is None:
        transfers: list[dict[str, object]] = [root]
    else:
        if not isinstance(requested_formats, list) or not requested_formats:
            raise PlanError(
                "requested_formats must be a non-empty JSON array"
            )

        if len(requested_formats) > 16:
            raise PlanError("too many requested formats")

        transfers = []

        for raw_format in requested_formats:
            if not isinstance(raw_format, dict):
                raise PlanError(
                    "requested format is not a JSON object"
                )

            if (
                not format_id_is_representable(raw_format.get("format_id"))
                or not extension_is_representable(raw_format.get("ext"))
            ):
                return write_classification(native_transport(requested_formats), len(requested_formats))

            transfers.append(raw_format)

    for transfer in transfers:
        protocol = transfer.get("protocol")

        if not isinstance(protocol, str) or protocol not in {"http", "https"}:
            return write_classification(native_transport(transfers), len(transfers))

        _url, url_scheme, has_userinfo = validate_url(transfer.get("url"))
        if has_userinfo:
            return write_classification(native_transport(transfers), len(transfers))
        if url_scheme == "https" and not args.allow_https_direct:
            return write_classification(native_transport(transfers), len(transfers))
        headers = validate_headers(transfer.get("http_headers"))
        if not direct_headers_are_replay_safe(headers):
            return write_classification(native_transport(transfers), len(transfers))

    return write_classification("direct", len(transfers))


def load_manifest(path: Path) -> dict[str, object]:
    manifest = read_json(path, "transfer manifest")

    if not isinstance(manifest, dict):
        raise PlanError("transfer manifest root must be a JSON object")

    version = manifest.get("version")
    if type(version) is not int or version != 2:
        raise PlanError("unsupported transfer manifest version")

    return manifest


def path_matches_identity(path: Path, identity: tuple[int, int]) -> bool:
    try:
        path_stat = path.lstat()
    except FileNotFoundError:
        return False
    return same_inode(path_stat, identity)


def directory_identity(path: Path) -> tuple[int, int]:
    with directory_descriptor(path) as descriptor:
        metadata = os.fstat(descriptor)
        return metadata.st_dev, metadata.st_ino


def rename_without_overwrite(
    source: Path, destination: Path, *, source_fd: int = -100, destination_fd: int = -100
) -> None:
    """Require the kernel/filesystem no-replace operation; never emulate it."""
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise OSError(errno.ENOSYS, "rename without replacement is unavailable")
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    if renameat2(source_fd, os.fsencode(source), destination_fd, os.fsencode(destination), 1):
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number))


def same_inode(metadata: os.stat_result, identity: tuple[int, int]) -> bool:
    return stat.S_ISREG(metadata.st_mode) and (metadata.st_dev, metadata.st_ino) == identity


def anchored_file_matches(descriptor: int, name: str, identity: tuple[int, int]) -> bool:
    try:
        metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return same_inode(metadata, identity)


def parse_identity(value: str) -> tuple[int, int]:
    if not re.fullmatch(r"[0-9]+:[0-9]+", value):
        raise PlanError("invalid recorded filesystem identity")
    device, inode = value.split(":")
    try:
        return int(device), int(inode)
    except ValueError as exc:
        raise PlanError("invalid recorded filesystem identity") from exc


def grant_media_read_access(
    parent: int, path: Path, expected: tuple[int, int], *, local: bool,
) -> None:
    """Grant read access only to the validated final inode, never a partial alias."""
    directory = os.fstat(parent)
    descriptor = os.open(
        path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOCTTY,
        dir_fd=parent,
    )
    with release_private_resource("Completed media descriptor close", partial(os.close, descriptor)):
        info = os.fstat(descriptor)
        if (not same_inode(info, expected) or info.st_size <= 0
                or (local and info.st_uid != os.geteuid())
                or not anchored_file_matches(parent, path.name, expected)):
            raise PlanError("completed media changed before granting read access")
        mode = stat.S_IMODE(info.st_mode)
        readable = mode & 0o444 == 0o444
        if not readable and info.st_nlink == 1 and not mode & 0o7000:
            try:
                os.fchmod(descriptor, mode | 0o444)
                readable = os.fstat(descriptor).st_mode & 0o444 == 0o444
            except OSError:
                # A share can reject chmod or acknowledge it without applying it.
                # Never retry by pathname or copy the completed download again.
                pass
    if (not anchored_file_matches(parent, path.name, expected)
            or directory_identity(path.parent) != (directory.st_dev, directory.st_ino)):
        raise PlanError("completed media changed while granting read access")
    if not readable:
        try:
            render_diagnostic("MEDIA_READ_ACCESS", "could not confirm read access for all users to the completed media",
                              severity="Warning")
        except OSError:
            pass


def share_media(args: argparse.Namespace) -> int:
    """Local downloads keep their private creation mask through FFprobe validation."""
    source = Path(args.source)
    expected = parse_identity(args.source_identity)
    state = checked_resource_location(read_json(Path(args.state), "resource plan"))
    final = Path(state["final_name"])
    if (str(source.parent) != state["final"] or state["final"] != state["output"]
            or (source.name != final.name and not (
                source.stem == final.stem and normalized_resource_name(source.stem) == state["family"]
                and source.suffix.lower() in {
                    ".mp4", ".webm", ".mov", ".flv", ".m4a", ".aac", ".opus", ".ogg", ".mp3", ".flac", ".wav", ".mka",
                }))):
        raise PlanError("completed media is outside the reserved destination")
    with directory_descriptor(source.parent) as parent:
        info = os.fstat(parent)
        if [info.st_dev, info.st_ino] != state["identity"] or not anchored_file_matches(parent, source.name, expected):
            raise PlanError("local media changed during validation")
        previous = state["owned"].get(source.name)
        if previous is not None and tuple(previous[:2]) == expected:
            raise PlanError("refusing to share an existing resource")
        grant_media_read_access(parent, source, expected, local=True)
    return 0


def restore_publication_handlers(
    handlers: dict, checkpoint: Callable[[], None], primary: BaseException | None,
) -> None:
    """Attempt each restoration once, preserving the first failure or recorded signal."""
    failure = primary
    for number, previous in handlers.items():
        try:
            signal.signal(number, previous)
        except OSError as secondary:
            if failure is None:
                # A deferred signal can precede the failed restoration itself.
                try:
                    checkpoint()
                except PublicationInterrupted as interrupted:
                    failure = interrupted
                else:
                    failure = OSError(secondary.errno, "publication handler restoration failed")
                    continue
            failure.add_note(f"Signal restoration also failed (errno {diagnostic_errno(secondary.errno)}).")
    if primary is None and failure is not None:
        raise failure


def sync_directory(descriptor: int) -> None:
    """Save a published name before the caller can remove the local copy."""
    try:
        os.fsync(descriptor)
    except OSError as error:
        # Some network filesystems cannot flush a directory. The media itself
        # is already synchronized, so keep the confirmed publication.
        if error.errno not in NO_REPLACE_UNSUPPORTED:
            raise


def publish_media(args: argparse.Namespace) -> int:
    """Copy local validated media to one exclusively staged destination inode."""
    source = Path(args.source)
    output = Path(args.output_dir)
    reject_controls(source.name, "media filename", reject_whitespace=False)
    expected_output = parse_identity(args.output_identity)
    expected_source = parse_identity(args.source_identity)
    requested_signal = 0
    stage = "source-directory"
    source_state = "unverified"
    publication_attempted = False
    published = False
    directory_sync_returned = False

    def publication_error(error):
        # Diagnostic observations never authorize publication, retry or cleanup.
        error.publication_diagnostic = (stage, source_state, publication_attempted, published)
        return error

    def remember_signal(number: int, _frame: object) -> None:
        nonlocal requested_signal
        if not requested_signal:
            requested_signal = number

    def checkpoint() -> None:
        if requested_signal:
            raise publication_error(PublicationInterrupted(requested_signal))

    def close_media_descriptor(descriptor: int, operation: str, primary: BaseException | None) -> bool:
        nonlocal stage
        try:
            os.close(descriptor)
        except OSError as secondary:
            if primary is None:
                stage = operation
                raise
            primary.add_note(f"Media publication {operation} also failed (errno {diagnostic_errno(secondary.errno)}).")
            return False
        return True

    def warn_temporary(primary: BaseException | None) -> None:
        # A failed operation may have consumed the name before reporting
        # an error. Only confirmed absence rules out a leftover alias.
        try:
            os.stat(temporary_name, dir_fd=output_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError:
            pass
        try:
            render_diagnostic("TEMPORARY_PRESERVED", "a media publication temporary file may remain", severity="Warning")
        except OSError as report_error:
            if primary is None:
                raise
            primary.add_note(f"Temporary preservation warning also failed (errno {diagnostic_errno(report_error.errno)}).")

    previous_handlers = {}
    publication_failure: BaseException | None = None
    try:
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            previous_handlers[number] = signal.signal(number, remember_signal)
        with directory_descriptor(source.parent, trusted_chain=True) as source_dir_fd:
            require_local_filesystem(source_dir_fd)
            stage = "destination-directory"
            with directory_descriptor(output) as output_fd:
                output_stat = os.fstat(output_fd)
                if (output_stat.st_dev, output_stat.st_ino) != expected_output:
                    raise PlanError("media destination changed before publication")
                stage = "collision-check"
                try:
                    os.stat(source.name, dir_fd=output_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise DestinationExistsError("final media destination already exists")
                stage = "source-open"
                source_fd = os.open(
                    source.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                    dir_fd=source_dir_fd,
                )
                source_error = None
                try:
                    stage = "source-validation"
                    original = os.fstat(source_fd)
                    if (
                        not stat.S_ISREG(original.st_mode) or original.st_size <= 0
                        or original.st_uid != os.geteuid()
                        or (original.st_dev, original.st_ino) != expected_source
                    ):
                        raise PlanError("publication source must be nonempty media owned by the current user")
                    source_state = "identity-checked"
                    temporary_name = f".yt-dlp-publish.{secrets.token_hex(16)}.partial"
                    stage = "temporary-create"
                    temporary_fd = os.open(
                        temporary_name,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                        0o600, dir_fd=output_fd,
                    )
                    temporary_identity = None
                    temporary_error = None
                    linked = False
                    try:
                        stage = "temporary-validation"
                        temporary_stat = os.fstat(temporary_fd)
                        temporary_identity = temporary_stat.st_dev, temporary_stat.st_ino
                        while True:
                            checkpoint()
                            stage = "copy-read"
                            block = os.read(source_fd, 1024 * 1024)
                            if not block:
                                break
                            remainder = memoryview(block)
                            while remainder:
                                checkpoint()
                                stage = "copy-write"
                                written = os.write(temporary_fd, remainder)
                                if written <= 0:
                                    raise OSError(errno.EIO, "media copy made no progress")
                                remainder = remainder[written:]
                        stage = "sync"
                        os.fsync(temporary_fd)
                        stage = "copy-validation"
                        current = os.fstat(source_fd)
                        if (
                            (current.st_dev, current.st_ino, current.st_size,
                             current.st_mtime_ns, current.st_ctime_ns)
                            != (original.st_dev, original.st_ino, original.st_size,
                                original.st_mtime_ns, original.st_ctime_ns)
                        ):
                            source_state = "changed"
                            raise PlanError("local media changed during publication")
                        if os.fstat(temporary_fd).st_size != original.st_size:
                            raise PlanError("destination copy size differs from the local media")
                        source_state = "copy-checked"
                        stage = "identity-validation"
                        if (
                            directory_identity(output) != expected_output
                            or not anchored_file_matches(output_fd, temporary_name, temporary_identity)
                        ):
                            raise PlanError("media publication directory or temporary file changed")
                        checkpoint()
                        publication_attempted = True
                        stage = "rename"
                        try:
                            rename_without_overwrite(
                                Path(temporary_name), Path(source.name),
                                source_fd=output_fd, destination_fd=output_fd,
                            )
                        except OSError as exc:
                            if exc.errno == errno.EEXIST:
                                publication_attempted = False
                                raise DestinationExistsError("final media destination already exists") from exc
                            if exc.errno not in NO_REPLACE_UNSUPPORTED:
                                raise
                            publication_attempted = False
                            # The refused rename had no effect. A pending
                            # cancellation must preclude a new publication.
                            checkpoint()
                            # A hard link is also atomic and cannot replace an
                            # existing leaf. This fallback is never check+rename.
                            try:
                                publication_attempted = True
                                stage = "link"
                                os.link(
                                    temporary_name, source.name,
                                    src_dir_fd=output_fd, dst_dir_fd=output_fd,
                                    follow_symlinks=False,
                                )
                                linked = True
                            except FileExistsError as collision:
                                publication_attempted = False
                                raise DestinationExistsError("final media destination already exists") from collision
                            except OSError as link_error:
                                if link_error.errno in NO_REPLACE_UNSUPPORTED | {errno.EPERM, errno.EXDEV}:
                                    publication_attempted = False
                                    raise PlanError(
                                        "destination supports neither atomic no-replace rename nor hard links",
                                        diagnostic_id="PUB_UNSUPPORTED", errno_number=link_error.errno,
                                    ) from link_error
                                raise
                        published = True
                        # A signal delivered by the atomic syscall cannot undo
                        # its server-side effect. Preserve that name and source,
                        # but never acknowledge the interrupted request as success.
                        checkpoint()
                        stage = "confirmation"
                        if (
                            not anchored_file_matches(output_fd, source.name, temporary_identity)
                            or directory_identity(output) != expected_output
                        ):
                            raise PlanError("media publication outcome is uncertain")
                    except BaseException as error:
                        temporary_error = error
                        raise
                    finally:
                        try:
                            closed = close_media_descriptor(temporary_fd, "close-temporary", temporary_error)
                        except OSError as close_error:
                            if linked:
                                warn_temporary(close_error)
                            raise
                        # An ambiguous network publication may have completed.
                        # An uncertain close also precludes removal of the temporary.
                        if not closed or temporary_identity is None:
                            warn_temporary(temporary_error)
                        elif not publication_attempted or linked:
                            # A successful rename consumed the temporary name.
                            # A hard link still requires removal of our alias.
                            try:
                                if anchored_file_matches(output_fd, temporary_name, temporary_identity):
                                    os.unlink(temporary_name, dir_fd=output_fd)
                            except OSError as cleanup_error:
                                if temporary_error is None:
                                    stage = "temporary-cleanup"
                                    warn_temporary(cleanup_error)
                                    raise
                                warn_temporary(temporary_error)
                        elif not published and temporary_error is not None:
                            warn_temporary(temporary_error)
                except BaseException as error:
                    source_error = error
                    raise
                finally:
                    close_media_descriptor(source_fd, "close-source", source_error)
                # Only a confirmed publication with both copy descriptors
                # closed can request access. Never expose a temporary alias.
                checkpoint()
                stage = "confirmation"
                if (not anchored_file_matches(output_fd, source.name, temporary_identity)
                        or directory_identity(output) != expected_output):
                    raise PlanError("media publication outcome is uncertain")
                grant_media_read_access(output_fd, output / source.name, temporary_identity, local=False)
                stage = "directory-sync"
                sync_directory(output_fd)
                directory_sync_returned = True
    except OSError as exc:
        # Exception text and filenames may contain private upstream data.
        # Preserve the errno/status contract while emitting only our stage.
        # Only the two directory closes remain after sync. A deferred
        # interruption alone does not mean that either close failed.
        if directory_sync_returned:
            stage = "directory-close"
        publication_failure = OSError(exc.errno, "media publication failed")
        raise publication_error(publication_failure) from exc
    except BaseException as exc:
        publication_failure = exc
        if isinstance(exc, PlanError):
            raise publication_error(exc)
        raise
    finally:
        try:
            restore_publication_handlers(previous_handlers, checkpoint, publication_failure)
        except OSError as exc:
            stage = "handler-restoration"
            raise publication_error(exc)
    checkpoint()
    # The final name already exists. Never report a different path after
    # lossy stdout conversion, or acknowledge a failed result record.
    stage = "result-record"
    try:
        write_path_records([output / source.name])
    except OSError as exc:
        raise publication_error(exc)
    return 0


def check_space(args: argparse.Namespace) -> int:
    plan = read_json(Path(args.plan), "yt-dlp plan")
    if not isinstance(plan, dict):
        raise PlanError("yt-dlp plan root must be a JSON object")
    downloads = plan.get("requested_downloads")
    if not isinstance(downloads, list) or len(downloads) != 1 or not isinstance(downloads[0], dict):
        raise PlanError("yt-dlp plan must contain exactly one requested download")
    download = selected_download(plan)
    selected = download.get("requested_formats") or [download]
    if not isinstance(selected, list):
        raise PlanError("requested_formats must be an array")
    estimate = 0
    complete = True
    for item in selected:
        if not isinstance(item, dict):
            raise PlanError("requested format is not a JSON object")
        size = item.get("filesize") or item.get("filesize_approx")
        if isinstance(size, (int, float)) and not isinstance(size, bool) and 0 < size < 2**63:
            estimate += int(size)
        else:
            complete = False
    with directory_descriptor(Path(args.output_dir), trusted_chain=True) as descriptor:
        require_local_filesystem(descriptor, disk=True)
        filesystem = os.fstatvfs(descriptor)
    available = filesystem.f_bavail * filesystem.f_frsize
    # Selected components, an assembled file and the HLS repair can coexist.
    required = estimate * 3 + 64 * 1024 * 1024
    if available < required:
        raise PlanError("insufficient local disk space for downloaded media and post-processing", diagnostic_id="SPACE")
    if not complete:
        # A warning about an estimate cannot change the measured admission.
        try:
            render_diagnostic("SPACE_UNKNOWN", "media size is unknown; local disk space cannot be guaranteed", severity="Warning")
        except OSError:
            pass
    return 0


def cleanup_workspace(args: argparse.Namespace) -> int:
    """Remove only a live caller-authenticated private local workspace tree."""
    path = Path(args.path)
    # directory_descriptor validates the parent only. The final open must
    # select a child of that descriptor before any tree can be inspected.
    if not path.name or path.name == "..":
        raise PlanError("workspace must name a child directory")
    expected = parse_identity(args.identity)
    if len(args.keep) != len(args.keep_identity):
        raise PlanError("every retained media file requires its identity")
    kept = {
        Path(filename): parse_identity(identity)
        for filename, identity in zip(args.keep, args.keep_identity, strict=True)
    }
    if len(kept) != len(args.keep):
        raise PlanError("retained media paths must be unique")
    if any(filename.parent != path for filename in kept):
        raise PlanError("retained media must be an identified direct workspace child")

    with directory_descriptor(path.parent, trusted_chain=True) as parent_fd:
        workspace_fd = os.open(
            path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=parent_fd,
        )
        with release_private_resource("workspace directory close", partial(os.close, workspace_fd)):
            root_stat = os.fstat(workspace_fd)
            if (root_stat.st_dev, root_stat.st_ino) != expected:
                raise PlanError("workspace identity changed; preserving its contents")
            require_private_directory_descriptor(workspace_fd)
            require_local_filesystem(workspace_fd)
            root_mount = descriptor_mount_id(workspace_fd)
            if root_mount != descriptor_mount_id(parent_fd):
                raise PlanError("workspace is a mount boundary; preserving contents")
            def check_retained() -> None:
                for filename, identity in kept.items():
                    if not anchored_file_matches(workspace_fd, filename.name, identity):
                        raise PlanError("retained media identity changed; preserving workspace")

            check_retained()
            entries = 0
            snapshot: dict[tuple[str, ...], tuple[int, int, int, int, int, int]] = {}

            def walk(descriptor: int, parts: tuple[str, ...], *, remove: bool) -> None:
                nonlocal entries
                if len(parts) > 64:
                    raise PlanError("workspace nesting is excessive; preserving contents")
                names = os.listdir(descriptor)
                if not parts:
                    check_retained()
                for name in names:
                    entries += 1
                    if entries > 100000:
                        raise PlanError("workspace contains too many entries")
                    metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                    relative = parts + (name,)
                    identity = (
                        metadata.st_dev, metadata.st_ino, metadata.st_mode,
                        metadata.st_uid, metadata.st_ctime_ns, metadata.st_size,
                    )
                    if remove:
                        if snapshot.get(relative) != identity:
                            raise PlanError("workspace entry changed after inspection; preserving it")
                    else:
                        snapshot[relative] = identity
                    if metadata.st_uid != os.geteuid() or metadata.st_dev != root_stat.st_dev:
                        raise PlanError("workspace contains foreign data; preserving contents")
                    if not parts and path / name in kept:
                        if not same_inode(metadata, kept[path / name]):
                            raise PlanError("retained media identity changed")
                        continue
                    if stat.S_ISDIR(metadata.st_mode):
                        child_fd = os.open(
                            name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                            dir_fd=descriptor,
                        )
                        with release_private_resource("workspace child close", partial(os.close, child_fd)):
                            child_stat = os.fstat(child_fd)
                            if (child_stat.st_dev, child_stat.st_ino) != (metadata.st_dev, metadata.st_ino):
                                raise PlanError("workspace directory changed; preserving contents")
                            require_private_directory_descriptor(child_fd)
                            require_local_filesystem(child_fd)
                            # Check both passes before descending. Open FDs pin
                            # their mount even if its pathname is later covered.
                            if descriptor_mount_id(child_fd) != root_mount:
                                raise PlanError("workspace contains a mount boundary; preserving contents")
                            walk(child_fd, relative, remove=remove)
                            if remove:
                                visible = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                                if (visible.st_dev, visible.st_ino) != (metadata.st_dev, metadata.st_ino):
                                    raise PlanError("workspace directory changed during cleanup")
                                os.rmdir(name, dir_fd=descriptor)
                    elif stat.S_ISREG(metadata.st_mode):
                        if remove:
                            if not anchored_file_matches(descriptor, name, (metadata.st_dev, metadata.st_ino)):
                                raise PlanError("workspace file changed during cleanup")
                            os.unlink(name, dir_fd=descriptor)
                    else:
                        raise PlanError("workspace contains an unknown file type; preserving contents")

            walk(workspace_fd, (), remove=False)
            entries = 0
            walk(workspace_fd, (), remove=True)
            check_retained()
            visible = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
            if (visible.st_dev, visible.st_ino) != expected:
                raise PlanError("workspace changed during cleanup")
            if not kept:
                os.rmdir(path.name, dir_fd=parent_fd)
    return 0


def publish_without_overwrite(
    source: Path,
    destination: Path,
    moved: list[tuple[Path, Path, tuple[int, int]]],
) -> tuple[int, int]:
    try:
        source_stat = source.lstat()
    except OSError as exc:
        raise PlanError(
            "unable to inspect downloaded component", errno_number=exc.errno
        ) from exc

    source_identity = (source_stat.st_dev, source_stat.st_ino)
    renamed = False

    try:
        os.link(source, destination, follow_symlinks=False)
    except FileExistsError as exc:
        raise DestinationExistsError(
            "destination already exists"
        ) from exc
    except OSError as exc:
        if exc.errno not in NO_REPLACE_UNSUPPORTED | {errno.EPERM}:
            raise PlanError(
                "unable to publish downloaded component", errno_number=exc.errno
            ) from exc
        # A private local staging parent protects this pathname. Verify its
        # identity again before the filesystem's atomic no-replace operation.
        if not path_matches_identity(source, source_identity):
            raise PlanError("downloaded component changed before publication") from exc
        try:
            rename_without_overwrite(source, destination)
            renamed = True
        except FileExistsError as collision:
            raise DestinationExistsError(
                "destination already exists"
            ) from collision
        except OSError as rename_error:
            reason = (
                "component filesystem does not support safe no-overwrite publication"
                if rename_error.errno in (errno.EOPNOTSUPP, errno.ENOTSUP)
                else "unable to publish downloaded component"
            )
            raise PlanError(reason, errno_number=rename_error.errno) from rename_error

    # From this point the helper has created a final-directory name. Record it
    # before verification so every later exception participates in rollback.
    moved.append((source, destination, source_identity))

    if not path_matches_identity(destination, source_identity):
        raise PlanError(
            "published destination changed unexpectedly"
        )

    try:
        if not renamed:
            if not path_matches_identity(source, source_identity):
                raise PlanError("staging source changed after publication")
            source.unlink()
    except OSError as primary:
        # A failed unlink may already have removed the staging name.
        # Keep the published copy for rollback unless both names still match.
        try:
            if (path_matches_identity(source, source_identity)
                    and path_matches_identity(destination, source_identity)):
                destination.unlink(missing_ok=True)
        except OSError as cleanup:
            primary.add_note(f"Component cleanup also failed (errno {diagnostic_errno(cleanup.errno)}).")
        raise

    return source_identity


def rollback_publication(
    moved: list[tuple[Path, Path, tuple[int, int]]],
) -> list[str]:
    failures: list[str] = []

    for source, destination, identity in reversed(moved):
        try:
            destination_is_ours = path_matches_identity(destination, identity)
            source_is_ours = path_matches_identity(source, identity)
        except OSError:
            failures.append(destination.name)
            continue

        if not destination_is_ours:
            if not source_is_ours:
                failures.append(destination.name)
            continue

        try:
            if source_is_ours:
                # A post-link step failed before source unlink. Removing only our
                # matching destination restores the original staging-only state.
                destination.unlink()
                continue

            if os.path.lexists(source):
                # Never overwrite a path another process created in staging.
                failures.append(destination.name)
                continue

            try:
                os.link(destination, source, follow_symlinks=False)
            except OSError as exc:
                if exc.errno not in NO_REPLACE_UNSUPPORTED | {errno.EPERM}:
                    raise
                rename_without_overwrite(destination, source)
                continue
            if path_matches_identity(destination, identity):
                destination.unlink()
            else:
                failures.append(destination.name)
        except OSError:
            failures.append(destination.name)

    return failures


def commit_plan(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest)
    manifest = load_manifest(manifest_path)

    raw_output_dir = manifest.get("output_dir")
    raw_staging_dir = manifest.get("staging_dir")
    raw_items = manifest.get("items")

    if not isinstance(raw_output_dir, str):
        raise PlanError("manifest output_dir is invalid")

    if not isinstance(raw_staging_dir, str):
        raise PlanError("manifest staging_dir is invalid")

    # JSON escapes can represent NUL or unencodable surrogates. Preserve
    # filesystem bytes accepted by surrogateescape when checking the paths.
    try:
        if b"\x00" in os.fsencode(raw_output_dir) or b"\x00" in os.fsencode(raw_staging_dir):
            raise PlanError("invalid transfer manifest directory")
    except UnicodeEncodeError as exc:
        raise PlanError("invalid transfer manifest directory") from exc

    output_dir = resolve_output_directory(raw_output_dir)
    staging_dir = resolve_staging_directory(raw_staging_dir, output_dir)
    if (
        not valid_resource_identity(manifest.get("output_identity"))
        or not valid_resource_identity(manifest.get("staging_identity"))
        or manifest["output_identity"] != list(directory_identity(output_dir))
        or manifest.get("staging_identity") != list(directory_identity(staging_dir))
    ):
        raise PlanError("download output or staging directory identity changed")

    if not isinstance(raw_items, list) or not raw_items:
        raise PlanError("manifest contains no transfer items")

    if len(raw_items) > 16:
        raise PlanError("manifest contains too many transfer items")

    publications: list[tuple[Path, Path]] = []
    seen_destinations: set[Path] = set()
    seen_staging_names: set[str] = set()

    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            raise PlanError("manifest transfer item is invalid")

        staging_name = raw_item.get("staging_name")
        raw_destination = raw_item.get("destination")

        if (
            not isinstance(staging_name, str)
            or not STAGING_NAME_RE.fullmatch(staging_name)
        ):
            raise PlanError("manifest staging filename is invalid")

        if staging_name in seen_staging_names:
            raise PlanError("manifest contains duplicate staging filenames")
        seen_staging_names.add(staging_name)

        destination = resolve_destination(
            raw_destination,
            output_dir,
            "manifest destination",
        )

        if destination in seen_destinations:
            raise PlanError("manifest contains duplicate destinations")
        seen_destinations.add(destination)

        source = staging_dir / staging_name

        try:
            source_stat = source.lstat()
        except FileNotFoundError as exc:
            raise PlanError(
                f"downloaded staging file is missing: {staging_name}"
            ) from exc

        if stat.S_ISLNK(source_stat.st_mode) or not stat.S_ISREG(source_stat.st_mode):
            raise PlanError(
                f"downloaded staging entry is unsafe: {staging_name}"
            )

        if source_stat.st_size <= 0:
            raise PlanError(
                f"downloaded staging file is empty: {staging_name}"
            )

        aria2_control = Path(f"{source}.aria2")
        if entry_present(aria2_control):
            raise PlanError(
                f"aria2 transfer is incomplete: {staging_name}"
            )

        if entry_present(destination):
            raise DestinationExistsError(
                "destination already exists"
            )

        publications.append((source, destination))

    moved: list[tuple[Path, Path, tuple[int, int]]] = []
    requested_signal = 0

    def remember_signal(signal_number: int, _frame: object) -> None:
        nonlocal requested_signal
        if requested_signal == 0:
            requested_signal = signal_number

    def check_interruption() -> None:
        if requested_signal:
            raise PublicationInterrupted(requested_signal)

    # A handler must not raise between os.link() and rollback registration.
    # Record requests until an entire component is registered; keep recording
    # later signals while rollback restores the transaction's original state.
    previous_handlers = {}
    publication_failure: BaseException | None = None
    try:
        for signal_number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            previous_handlers[signal_number] = signal.signal(
                signal_number, remember_signal
            )
        try:
            for source, destination in publications:
                check_interruption()
                publish_without_overwrite(source, destination, moved)
            check_interruption()
        except BaseException as exc:
            rollback_failures = rollback_publication(moved)
            if rollback_failures:
                raise PlanError(
                    "publication failed and rollback could not restore "
                    f"{len(rollback_failures)} component(s)"
                ) from exc
            raise
    except BaseException as exc:
        publication_failure = exc
        raise
    finally:
        restore_publication_handlers(previous_handlers, check_interruption, publication_failure)

    # A request recorded while handlers were restored must not report success.
    # The transaction is already committed here; preserve its published files.
    check_interruption()
    write_machine_output(f"published_count={len(moved)}\n".encode("ascii"))
    return 0


class PlanArgumentParser(argparse.ArgumentParser):
    """Report a failed CLI help write before argparse can return success."""

    def print_help(self, file=None) -> None:
        stream = sys.stdout
        if file is not None or (stream is not None and stream is not sys.__stdout__):
            super().print_help(file)
            return
        # argparse can silently discard write errors or send help to stderr
        # when stdout is absent. A buffered failure can also surface at exit.
        try:
            if stream is None or stream.closed:
                raise OSError(errno.EBADF, "standard output is unavailable")
            write_machine_output(self.format_help().encode(stream.encoding, stream.errors or "strict"))
        except OSError:
            self.exit(EXIT_IO, "Error: cannot write help to standard output.\n")


def create_parser() -> argparse.ArgumentParser:
    parser = PlanArgumentParser(
        description="Build or publish a private aria2 direct-transfer plan."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    root = subparsers.add_parser("private-root", help="select a validated local private application root")
    root.add_argument("--disk", action="store_true")
    root.add_argument("--no-runtime", action="store_true")
    root.set_defaults(handler=private_root)

    coordination = subparsers.add_parser('coordination-roots', help='require every historical coordination root')
    coordination.set_defaults(handler=coordination_roots)

    local = subparsers.add_parser("media-local-safe", help="check whether media may stay in the selected directory")
    local.add_argument("--output-dir", required=True)
    local.add_argument("--print-verdict", action="store_true", help="write local or workspace on successful inspection")
    local.set_defaults(handler=media_local_safe)

    publish = subparsers.add_parser("publish-media", help="copy and atomically publish one completed local media file")
    publish.add_argument("--source", required=True)
    publish.add_argument("--source-identity", required=True)
    publish.add_argument("--output-dir", required=True)
    publish.add_argument("--output-identity", required=True)
    publish.set_defaults(handler=publish_media)

    share = subparsers.add_parser("share-media", help="grant read access to a validated local media file")
    share.add_argument("--source", required=True)
    share.add_argument("--source-identity", required=True)
    share.add_argument("--state", required=True)
    share.set_defaults(handler=share_media)

    space = subparsers.add_parser("check-space", help="check known media size against available local disk space")
    space.add_argument("--plan", required=True)
    space.add_argument("--output-dir", required=True)
    space.set_defaults(handler=check_space)

    cleanup = subparsers.add_parser("cleanup-workspace", help="remove a caller-authenticated private local workspace")
    cleanup.add_argument("--path", required=True)
    cleanup.add_argument("--identity", required=True)
    cleanup.add_argument("--keep", action="append", default=[])
    cleanup.add_argument("--keep-identity", action="append", default=[])
    cleanup.set_defaults(handler=cleanup_workspace)

    resources = subparsers.add_parser('resource-plan', help='plan destination resource reservations')
    for option in ('plan', 'state', 'url-file', 'output-dir', 'final-output-dir', 'final-output-identity'):
        resources.add_argument('--' + option, required=True)
    resources.add_argument('--mode', choices=('video', 'audio'), required=True)
    resources.add_argument('--hls', action='store_true')
    resources.add_argument('--with-identities', action='store_true', help='frame engine records with file identities')
    resources.set_defaults(handler=resource_plan)
    progress = subparsers.add_parser('progress-plan', help='emit the bounded frozen component progress plan')
    progress.add_argument('--plan', required=True)
    progress.set_defaults(handler=progress_plan)
    ownership = subparsers.add_parser('resource-state', help='admit or checkpoint owned local media')
    ownership.add_argument('--action', choices=('admit', 'save'), required=True)
    ownership.add_argument('--state', required=True)
    ownership.add_argument('--registry', required=True, action='append')
    ownership.add_argument('--completed-path', default='')
    ownership.add_argument('--preflight-pending', action='store_true',
                           help='do not grant resume rights to changes observed during preflight')
    ownership.set_defaults(handler=resource_state)

    classify = subparsers.add_parser(
        "classify",
        help="classify the selected yt-dlp transport as direct or native",
    )
    classify.add_argument("--plan", required=True)
    classify.add_argument("--allow-https-direct", action="store_true")
    classify.set_defaults(handler=classify_plan)

    native = subparsers.add_parser(
        "check-native-final", help="refuse an existing native media path and return its fixed output template"
    )
    native.add_argument("--plan", required=True)
    native.add_argument("--output-dir", required=True)
    native.add_argument("--final-output-dir", required=True)
    native.add_argument("--final-output-identity", required=True)
    native.add_argument("--mode", choices=("video", "audio"), default="video")
    native.add_argument("--hls", action="store_true")
    native.add_argument("--ownership")
    native.set_defaults(handler=check_native_final)

    build = subparsers.add_parser(
        "build",
        help="convert a private yt-dlp plan into a private aria2 input file",
    )
    build.add_argument("--plan", required=True)
    build.add_argument("--output-dir", required=True)
    build.add_argument("--staging-dir", required=True)
    build.add_argument("--private-dir", required=True)
    build.add_argument("--aria2-input", required=True)
    build.add_argument("--manifest", required=True)
    build.add_argument('--with-identities', action='store_true', help='return engine input and manifest identities')
    build.add_argument("--allow-https-direct", action="store_true")
    build.add_argument("--final-output-dir")
    build.add_argument("--final-output-identity")
    build.add_argument("--final-extension")
    build.set_defaults(handler=build_plan)

    commit = subparsers.add_parser(
        "commit",
        help="publish completed staging files under yt-dlp's expected names",
    )
    commit.add_argument("--manifest", required=True)
    commit.set_defaults(handler=commit_plan)

    return parser


def main() -> int:
    stream = sys.stderr
    if stream is None or getattr(stream, "closed", False) is True:
        # argparse uses stdout for usage when it receives a missing file.
        with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stderr(sink):
            return run_cli()
    if stream is sys.__stderr__:
        # A failed buffered write is retried at shutdown and can replace the
        # application status with 120. Borrow fd 2 without owning its lifetime.
        with io.FileIO(stream.fileno(), "w", closefd=False) as raw:
            with io.TextIOWrapper(raw, encoding=stream.encoding, errors=stream.errors,
                                  write_through=True) as sink, redirect_stderr(sink):
                return run_cli()
    return run_cli()


def run_cli() -> int:
    if sys.version_info < (3, 15):
        try:
            print("Error: private aria2 planning requires Python 3.15 or newer", file=sys.stderr)
        except OSError:
            pass
        return EXIT_VALIDATION

    parser = create_parser()
    args = parser.parse_args()

    try:
        return int(args.handler(args))
    except PublicationInterrupted as exc:
        report_error(exc, args.command)
        return 128 + exc.signal_number
    except KeyboardInterrupt:
        return 130
    except DestinationExistsError as exc:
        report_error(exc, args.command)
        return 1
    except ResourceBusyError as exc:
        report_error(exc, args.command)
        return 75
    except PlanError as exc:
        report_error(exc, args.command)
        return EXIT_VALIDATION
    except OSError as exc:
        report_error(exc, args.command)
        return EXIT_IO


if __name__ == "__main__":
    sys.exit(main())
