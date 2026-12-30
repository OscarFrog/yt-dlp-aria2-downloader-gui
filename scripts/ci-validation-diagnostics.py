# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: scripts/ci-validation-diagnostics.py.

Read bounded aggregate CI counters and selected runner log events. This optional
source-only observer never controls, enumerates or inspects workload processes.
"""

import argparse
from contextlib import ExitStack, contextmanager
import errno
import json
import os
import re
import stat
import sys
import time
from typing import TypedDict


LOG_NAMES = ("mock-gui-state.log", "packaging.log")
# Exact fixture vocabulary: a plausible-looking alphanumeric token is not a
# scenario name and must not become public diagnostic data.
SCENARIOS = frozenset("""
config-byte-limit config-crlf config-device-symlink-fallback config-fifo-fallback
config-line-limit config-overlong-fallback config-oversized-fallback
config-without-final-newline failed-download-close failed-download-silent-filter
failed-download-view file-selection-fallback
file-selection-oversized-diagnostic gui-final-probe-diagnostic
gui-directory-download-video.sh gui-directory-progress-monitor.sh
gui-independent-inside-result gui-independent-outside-result
gui-missing-final-result-validation gui-runtime-preparation-diagnostic
gui-sanitization-failure hostile-state-directory inconsistent-result
invalid-url-without-diagnostic legacy-profile malformed-config
missing-home-default-output-directory missing-home-startup relative-home-startup
relative-tmpdir-fallback relative-xdg-home-fallback result-outside-output-dir
retained-log-boundary-redaction retained-log-bounded-whitespace-only
retained-log-oversized-single-line retained-log-whitespace-only
state-directory-error sticky-tmpdir-accepted unsafe-home-fallback-refused
unsafe-tmpdir-fallback unsafe-xdg-home-fallback
""".split())
PAYLOAD_NAMES = frozenset(("private-process-supervisor.py", "private-aria2-plan.py",
                           "private-process-signals.sh", "download-video.sh", "runtime-manager.sh"))
# FULL, termination grace, then a bounded final drain. Sample zero is immediate.
MAX_SECONDS = 10 * 60 + 10 + 20
MAX_SAMPLES = MAX_SECONDS + 1
MAX_READ = 8192
MAX_LOG_BYTES = 1024 * 1024
MAX_LINE = 512
COUNTERS = (
    "/proc/stat", "/proc/loadavg",
    *(f"/proc/pressure/{kind}" for kind in ("cpu", "memory", "io")),
    *(f"/sys/fs/cgroup/{name}" for name in (
        "cpu.max", "cpu.stat", "cpu.pressure", "cpuset.cpus.effective",
        "memory.current", "memory.events", "io.stat")),
)
OPEN_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def close_descriptor(descriptor, primary=None):
    try:
        os.close(descriptor)
    except BaseException as cleanup:
        if primary is None:
            raise
        number = cleanup.errno if isinstance(cleanup, OSError) else None
        primary.add_note(f"Descriptor cleanup also failed (errno {number}).")


@contextmanager
def owned_descriptor(descriptor):
    """Consume a Linux descriptor once, preserving an active operation failure."""
    try:
        yield descriptor
    except BaseException as primary:
        close_descriptor(descriptor, primary)
        raise
    else:
        os.close(descriptor)


def private_directory(path):
    """Open an absolute private directory without following any path symlink."""
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
        raise ValueError("invalid private directory")
    parts = path.split("/")[1:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid private directory components")
    descriptor = os.open("/", OPEN_READ | os.O_DIRECTORY)
    try:
        for part in parts:
            parent = descriptor
            descriptor = os.open(part, OPEN_READ | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
        metadata = os.fstat(descriptor)
        if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
            raise ValueError("directory is not private and owned")
        return descriptor
    except BaseException as primary:
        close_descriptor(descriptor, primary)
        raise


def private_file(directory, name, *, missing_ok=False):
    try:
        descriptor = os.open(name, OPEN_READ, dir_fd=directory)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    try:
        metadata = os.fstat(descriptor)
        # Atomic publication links logs.pending to logs.json before removing
        # logs.pending. Only that rendezvous may temporarily have two links.
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                or stat.S_IMODE(metadata.st_mode) != 0o600
                or metadata.st_nlink not in ((1, 2) if name == "logs.json" else (1,))):
            raise ValueError("file is not private, regular and owned")
        return descriptor
    except BaseException as primary:
        close_descriptor(descriptor, primary)
        raise


def publish(directory, logs):
    """Publish the runner's directory identity once, before starting children."""
    with (owned_descriptor(private_directory(directory)) as target,
          owned_descriptor(private_directory(logs)) as source):
        metadata = os.fstat(source)
        # Early empty files let the observer retain their inodes across normal
        # runner cleanup. Later log redirections reuse these same regular files.
        for name in LOG_NAMES:
            descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=source)
            os.close(descriptor)
        payload = json.dumps({"directory": logs, "device": metadata.st_dev,
                              "inode": metadata.st_ino}).encode()
        if len(payload) > MAX_READ:
            raise ValueError("rendezvous exceeds bound")
        descriptor = os.open("logs.pending", os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=target)
        with owned_descriptor(descriptor):
            while payload:
                written = os.write(descriptor, payload)
                if written <= 0:
                    raise OSError(errno.EIO, "rendezvous write made no progress")
                payload = payload[written:]
        os.link("logs.pending", "logs.json", src_dir_fd=target,
                dst_dir_fd=target, follow_symlinks=False)
        os.unlink("logs.pending", dir_fd=target)


def counter(path):
    """Retain aggregate fields only, including explicit unavailable readings."""
    try:
        with owned_descriptor(os.open(path, OPEN_READ)) as descriptor:
            data = os.read(descriptor, MAX_READ + 1)
        # /proc/stat contains per-CPU rows too: only the aggregate first row is
        # needed. loadavg's last field is a PID, so never retain that field.
        if path == "/proc/stat":
            data = data.split(b"\n", 1)[0]
        elif path == "/proc/loadavg":
            data = b" ".join(data.split()[:3])
        if len(data) > MAX_READ:
            return {"error": "size_bound"}
        return {"value": data.decode("ascii", errors="strict").strip()}
    except (OSError, UnicodeError) as error:
        return {"error": type(error).__name__, "errno": getattr(error, "errno", None)}


def selected_line(line):
    """Output fixed vocabulary or a constrained fixture name, never raw errors."""
    if line.startswith(b"Mock scenario: "):
        name = line[len(b"Mock scenario: "):].decode("ascii", errors="replace")
        return "Mock scenario: " + name if name in SCENARIOS else None
    if line == b"Packaging integration tests passed.":
        return "packaging-passed"
    payload = re.fullmatch(rb"Payload ([a-z0-9.-]+): [0-9a-f]{64}", line)
    if payload and payload[1].decode("ascii") in PAYLOAD_NAMES:
        return "installed-payload-checked"
    if line.startswith(b"Installed helper contract passed: "):
        return "installed-helper-contract-passed"
    if line.startswith(b"FAIL:"):
        return "failure-diagnostic-present"
    return None


class LogState(TypedDict):
    fd: int
    pending: bytes
    discard: bool
    last_event: str | None
    bytes: int


class LogReader:
    """Keep exactly two read descriptors; never reopen a replaced log inode."""

    def __init__(self, directory):
        self.directory = directory
        self.logs: dict[str, LogState] = {}
        self.attached = False
        self.resources = ExitStack()

    def __enter__(self):
        return self

    def __exit__(self, *details):
        self.logs.clear()
        return self.resources.__exit__(*details)

    def close(self):
        self.__exit__(None, None, None)

    def attach(self):
        if self.attached:
            return
        descriptor = private_file(self.directory, "logs.json", missing_ok=True)
        if descriptor is None:
            return
        payload = bytearray()
        with owned_descriptor(descriptor):
            while len(payload) <= MAX_READ:
                chunk = os.read(descriptor, MAX_READ + 1 - len(payload))
                if not chunk:
                    break
                payload.extend(chunk)
        if len(payload) > MAX_READ:
            raise ValueError("rendezvous exceeds bound")
        record = json.loads(payload)
        if (not isinstance(record, dict) or set(record) != {"directory", "device", "inode"}
                or type(record["device"]) is not int or type(record["inode"]) is not int):
            raise ValueError("invalid rendezvous")
        logs: dict[str, LogState] = {}
        with ExitStack() as pending:
            with owned_descriptor(private_directory(record["directory"])) as source:
                metadata = os.fstat(source)
                if (metadata.st_dev, metadata.st_ino) != (record["device"], record["inode"]):
                    raise ValueError("runner directory identity changed")
                for name in LOG_NAMES:
                    descriptor = pending.enter_context(owned_descriptor(private_file(source, name)))
                    logs[name] = {"fd": descriptor, "bytes": 0, "pending": b"",
                                  "discard": False, "last_event": None}
            self.resources = pending.pop_all()
        self.logs = logs
        self.attached = True

    def sample(self, final=False):
        self.attach()
        result = {}
        for name, record in self.logs.items():
            events = []
            # One chunk per ordinary tick; after command completion, drain to
            # EOF or the total byte bound, including already unlinked inodes.
            # Neither EOF nor a quiet log is proof that a process has stopped.
            while True:
                payload = os.read(record["fd"], min(MAX_READ, MAX_LOG_BYTES - record["bytes"]))
                record["bytes"] += len(payload)
                for piece in payload.splitlines(keepends=True):
                    record["pending"] += piece
                    if len(record["pending"]) > MAX_LINE:
                        record["pending"] = b""
                        record["discard"] = True
                    if piece.endswith(b"\n"):
                        if not record["discard"]:
                            event = selected_line(record["pending"].rstrip(b"\r\n"))
                            if event is not None:
                                events.append(event)
                                record["last_event"] = event
                        record["pending"] = b""
                        record["discard"] = False
                if not final or not payload or record["bytes"] == MAX_LOG_BYTES:
                    break
            result[name] = {"bytes_read": record["bytes"], "events": events,
                            "last_event": record["last_event"],
                            "size_bound": record["bytes"] == MAX_LOG_BYTES}
        return result


def observe(directory):
    with owned_descriptor(private_directory(directory)) as descriptor, LogReader(descriptor) as reader:
        started = time.monotonic()
        for sample in range(MAX_SAMPLES):
            now = time.monotonic()
            finished = private_file(descriptor, "done", missing_ok=True)
            done = finished is not None
            if done:
                os.close(finished)
            logs = reader.sample(final=done)
            limited = any(record["size_bound"] for record in logs.values())
            complete = done and reader.attached and not limited
            expired = now - started >= MAX_SECONDS or sample == MAX_SAMPLES - 1
            row = {"sample": sample, "monotonic_ns": time.monotonic_ns(),
                   "elapsed_seconds": now - started, "observer_cpu_seconds": time.process_time(),
                   "affinity": sorted(os.sched_getaffinity(0)), "cpu_count": os.cpu_count(),
                   "counter_scope": "host aggregates and visible cgroup mount root; not task CPU",
                   "counters": {path: counter(path) for path in COUNTERS},
                   "logs_attached": reader.attached, "logs": logs,
                   "done": done, "expired": expired, "complete": complete}
            print(json.dumps(row, separators=(",", ":")), flush=True)
            if done:
                return 0 if complete else 65
            if limited:
                return 65
            if expired:
                return 70
            time.sleep(max(0, min(1, started + sample + 1 - time.monotonic())))
        return 70


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("publish", "observe"))
    parser.add_argument("directory")
    parser.add_argument("logs", nargs="?")
    args = parser.parse_args()
    if (args.operation == "publish") != (args.logs is not None):
        parser.error("publish requires logs; observe accepts only directory")
    try:
        if args.operation == "publish":
            publish(args.directory, args.logs)
            return 0
        return observe(args.directory)
    except (OSError, ValueError, RecursionError) as error:
        # Do not leak filenames, fixture text or arbitrary exception messages.
        print(json.dumps({"diagnostic_error": type(error).__name__,
                          "errno": getattr(error, "errno", None)}), flush=True)
        return 65


if __name__ == "__main__":
    sys.exit(main())
