# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: tests/shfmt-bootstrap-integration.py.

Qualify the formatter bootstrap with private pinned assets and controlled cold
cache interleavings. No upstream network or user formatter cache is modified.
"""

from contextlib import suppress
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


class BootstrapInterrupted(KeyboardInterrupt):
    """Unwind active test operations before draining fixture cleanups."""

    cleaned = None


class ShfmtBootstrapTests(unittest.TestCase):
    def run(self, result=None):
        try:
            return super().run(result)
        except BootstrapInterrupted as interruption:
            # KeyboardInterrupt escapes unittest before its regular cleanups.
            # Unwind any active Popen operation before touching that child again.
            # CPython returns the outcome's success despite the None stub.
            if interruption.cleaned is None:
                interruption.cleaned = super().doCleanups() is True
            raise

    def doCleanups(self):
        # unittest pops each callback before invoking it. A second pass
        # cannot recover a partially stopped child from the cleanup stack.
        self.deferring_signal = True
        try:
            outcome = super().doCleanups()
        finally:
            self.deferring_signal = False
        if self.pending_signal and not self.interrupted:
            interruption = BootstrapInterrupted(128 + self.pending_signal)
            interruption.cleaned = outcome is True
            raise interruption
        return outcome

    def setUp(self):
        self.deferring_signal = False
        self.pending_signal = 0
        self.interrupted = False
        self.previous_handlers = {}
        self.addCleanup(self.restore_signal_handlers)
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            self.previous_handlers[number] = signal.signal(number, self.interrupt)
        self.temporary = tempfile.TemporaryDirectory(prefix="shfmt-bootstrap-test-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.script = self.base / "ensure-shfmt.sh"
        shutil.copyfile(ROOT / "scripts/dev-tools/ensure-shfmt.sh", self.script)
        self.asset = self.base / "asset"
        self.asset.write_text("#!/usr/bin/env bash\nprintf 'v9.8.7\\n'\n", encoding="utf-8")
        digest = hashlib.sha256(self.asset.read_bytes()).hexdigest()
        (self.base / "shfmt-pin.env").write_text(
            "SHFMT_VERSION=9.8.7\n" +
            f"SHFMT_LINUX_AMD64_SHA256={digest}\n",
            encoding="utf-8",
        )
        self.cache = self.base / "cache"
        self.version_dir = self.cache / "v9.8.7"
        self.binary = self.version_dir / "shfmt"
        self.calls = self.base / "downloads"
        self.bin = self.base / "bin"
        self.bin.mkdir()
        mkdir, flock = shutil.which("mkdir"), shutil.which("flock")
        if mkdir is None or flock is None:
            self.fail("shfmt fixtures require mkdir and flock")
        self.env = dict(os.environ, SHFMT_TOOL_ROOT=str(self.cache),
                        PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        BOOTSTRAP_TEST_ASSET=str(self.asset), BOOTSTRAP_TEST_CALLS=str(self.calls),
                        BOOTSTRAP_TEST_MKDIR=mkdir, BOOTSTRAP_TEST_FLOCK=flock)
        stub = "#!" + sys.executable + "\n" + textwrap.dedent('''
            import os
            from pathlib import Path
            import shutil
            import sys
            args = sys.argv[1:]
            if Path(sys.argv[0]).name == "flock":
                if "BOOTSTRAP_TEST_LOCK_READY_FD" in os.environ:
                    os.write(int(os.environ["BOOTSTRAP_TEST_LOCK_READY_FD"]), b"R")
                if "BOOTSTRAP_TEST_LOCK_PID_FD" in os.environ:
                    os.write(int(os.environ["BOOTSTRAP_TEST_LOCK_PID_FD"]), str(os.getpid()).encode("ascii"))
                os.execv(os.environ["BOOTSTRAP_TEST_FLOCK"], ["flock", *args])
            if Path(sys.argv[0]).name == "mkdir":
                if "BOOTSTRAP_TEST_READY_FD" in os.environ:
                    os.write(int(os.environ["BOOTSTRAP_TEST_READY_FD"]), b"R")
                    if os.read(int(os.environ["BOOTSTRAP_TEST_RELEASE_FD"]), 1) != b"G":
                        raise SystemExit(70)
                os.execv(os.environ["BOOTSTRAP_TEST_MKDIR"], ["mkdir", *args])
            with open(os.environ["BOOTSTRAP_TEST_CALLS"], "ab") as output:
                output.write(b"download\\n")
            if os.environ.get("BOOTSTRAP_TEST_RECORD_ARGV") == "1":
                receipt = Path(os.environ["BOOTSTRAP_TEST_CALLS"]).with_name("curl-argv")
                receipt.write_bytes(b"\\0".join(map(os.fsencode, args)))
            if "BOOTSTRAP_TEST_DOWNLOAD_READY_FD" in os.environ:
                os.write(int(os.environ["BOOTSTRAP_TEST_DOWNLOAD_READY_FD"]), b"R")
                if os.read(int(os.environ["BOOTSTRAP_TEST_DOWNLOAD_RELEASE_FD"]), 1) != b"G":
                    raise SystemExit(70)
            if os.environ.get("BOOTSTRAP_TEST_FAIL"):
                raise SystemExit(22)
            shutil.copyfile(os.environ["BOOTSTRAP_TEST_ASSET"], args[args.index("--output") + 1])
        ''')
        for name in ("curl", "mkdir", "flock"):
            path = self.bin / name
            path.write_text(stub, encoding="utf-8")
            path.chmod(0o755)

    def restore_signal_handlers(self):
        if not self.interrupted:
            for number, handler in self.previous_handlers.items():
                signal.signal(number, handler)

    def interrupt(self, number, _frame=None):
        # A new session must be registered for cleanup before interruption can
        # escape Popen. The enclosing runner cannot signal these fixture groups.
        if self.deferring_signal:
            self.pending_signal = self.pending_signal or number
            return
        self.interrupted = True
        for fatal in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            signal.signal(fatal, signal.SIG_IGN)
        raise BootstrapInterrupted(128 + number)

    def start_process(self, arguments, *, env, pass_fds=()):
        self.deferring_signal = True
        try:
            child = subprocess.Popen(arguments, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, pass_fds=pass_fds,
                                     start_new_session=True)
            self.addCleanup(self.stop, child)
            return child
        finally:
            self.deferring_signal = False
            if self.pending_signal:
                self.interrupt(self.pending_signal)

    def start(self, extra=None, pass_fds=()):
        return self.start_process(["bash", str(self.script)],
                                  env=dict(self.env, **(extra or {})), pass_fds=pass_fds)

    @staticmethod
    def drain_interrupted(child, timeout):
        """Collect the child only after both descriptor streams reach EOF."""
        # A signal can interrupt communicate() before it has initialized its
        # buffers. Require EOF from both pipes, including inherited writers.
        deadline = time.monotonic() + timeout
        streams = [stream for stream in (child.stdout, child.stderr)
                   if stream is not None and not stream.closed]
        while streams:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(child.args, timeout)
            ready, _, _ = select.select(streams, [], [], remaining)
            if not ready:
                raise subprocess.TimeoutExpired(child.args, timeout)
            for stream in ready:
                if not os.read(stream.fileno(), 65536):
                    streams.remove(stream)
        child.wait(timeout=max(0, deadline - time.monotonic()))

    def stop(self, child):
        # Nested test drivers own further sessions. Give their handlers a
        # bounded chance to clean those up before using a forcible fallback.
        if child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

        def collect(timeout):
            if self.interrupted:
                self.drain_interrupted(child, timeout)
            else:
                child.communicate(timeout=timeout)

        try:
            try:
                collect(timeout=2)
                return
            except subprocess.TimeoutExpired:
                # Only an unreaped direct child authorizes this numeric group.
                if child.poll() is None:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            collect(timeout=10)
        finally:
            if self.interrupted:
                for stream in (child.stdin, child.stdout, child.stderr):
                    if stream is not None:
                        stream.close()

    @staticmethod
    def fixture_identity(pid):
        try:
            metadata = Path(f"/proc/{pid}/stat").read_text()
        except (FileNotFoundError, ProcessLookupError):
            return None
        fields = metadata[metadata.rfind(") ") + 2:].split()
        if fields[0] in ("Z", "X", "x") or fields[3] != str(pid):
            return None
        return fields[19]

    def stop_observed_fixture(self, pid, identity):
        # The negative regression must also clean a broken nested supervisor.
        # Bind its reported session leader to a start time, never PID alone.
        if identity is not None and self.fixture_identity(pid) == identity:
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    @staticmethod
    def observed_entry(path):
        try:
            return path.lstat()
        except OSError as error:
            if error.errno == errno.ENOENT:
                return None
            raise AssertionError("bootstrap entry could not be inspected") from None

    def finish(self, child, status=0, *, refusal=None, binary=None, before_replay_marker=None):
        stdout, stderr = child.communicate(timeout=10)
        self.assertEqual(child.returncode, status)
        if refusal is not None:
            diagnostic = next((line for line in stderr.splitlines() if line.startswith("Error: ")), None)
            self.assertTrue(not stdout and diagnostic == refusal, "bootstrap reported another refusal")
        if status == 0:
            expected = self.binary if binary is None else binary
            self.assertTrue(stdout == str(expected) + "\n", "bootstrap returned another binary")
            if before_replay_marker is not None:
                record = self.observed_entry(before_replay_marker)
                self.assertTrue(record is not None and stat.S_ISREG(record.st_mode),
                                "verified control binary never executed before replay")
            result = subprocess.run([expected, "--version"], text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0)
            self.assertTrue(result.stdout == "v9.8.7\n", "cached binary reported another version")
        return stdout, stderr

    def download_count(self, receipt=None):
        if receipt is None:
            receipt = self.calls
        metadata = self.observed_entry(receipt)
        if metadata is None:
            return 0
        self.assertTrue(stat.S_ISREG(metadata.st_mode), "download receipt is not a regular file")
        try:
            records = receipt.read_bytes().splitlines(keepends=True)
        except OSError as error:
            raise AssertionError(f"download receipt inspection failed (errno {error.errno})") from None
        self.assertTrue(records and all(row == b"download\n" for row in records), "malformed download receipt")
        return len(records)

    def pipe(self):
        pair = os.pipe()
        for descriptor in pair:
            self.addCleanup(os.close, descriptor)
        return pair

    def test_formatter_tools_reject_arguments_before_loading_inputs(self):
        for name in ("format-shell.sh", "check-shell-format.sh", "dev-tools/ensure-shfmt.sh"):
            script = self.base / "scripts" / name
            script.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "scripts" / name, script)
            for argument in ("--help", "one-file.sh", ""):
                with self.subTest(script=name, argument=argument):
                    child = self.start_process(["bash", "--", str(script), argument], env=self.env)
                    self.assertEqual(self.finish(child, 64), ("", f"Usage: scripts/{name}\n"))

    def test_formatter_tools_keep_physical_project_root(self):
        project = self.base / "project\n"
        other = self.base / "project"
        (other / "scripts").mkdir(parents=True)
        inventory = project / "tests/lib/project-files.sh"
        inventory.parent.mkdir(parents=True)
        inventory.write_text("ALL_SHELL_FILES=('test file.sh')\n", encoding="ascii")
        bootstrap = project / "scripts/dev-tools/ensure-shfmt.sh"
        bootstrap.parent.mkdir(parents=True)
        bootstrap.write_text('printf "%s\\n" "${BOOTSTRAP_TEST_ASSET:?}"\n', encoding="ascii")
        bootstrap.chmod(0o700)
        # Record the working directory and arguments without formatting any file.
        self.asset.write_text(
            "#!/usr/bin/env bash\n"
            "if [[ $1 == --version ]]; then printf 'v9.8.7\\n'; exit; fi\n"
            "printf '%s\\0' \"${PWD}\" \"$@\" >\"${BOOTSTRAP_TEST_CALLS:?}\"\n",
            encoding="ascii",
        )
        self.asset.chmod(0o700)
        for name, mode in (("format-shell.sh", "-w"), ("check-shell-format.sh", "-d")):
            shutil.copyfile(ROOT / "scripts" / name, project / "scripts" / name)
            expected = (str(project.resolve()), mode, "-i", "4", "-ci", "-bn", "--", "test file.sh", "")
            for search in ("", ".", str(other)):
                with self.subTest(script=name, cdpath=search):
                    self.calls.unlink(missing_ok=True)
                    child = self.start_process(
                        ["env", "-C", str(project), "bash", "--", f"scripts/{name}"],
                        env=dict(self.env, CDPATH=search),
                    )
                    _, stderr = child.communicate(timeout=10)
                    self.assertEqual((child.returncode, stderr), (0, ""))
                    self.assertEqual(self.calls.read_bytes(), b"\0".join(map(os.fsencode, expected)))

    def test_warm_cache_keeps_verified_inode_without_download(self):
        receipt = self.base / "curl-argv"
        self.finish(self.start({"BOOTSTRAP_TEST_RECORD_ARGV": "1"}))
        arguments = receipt.read_bytes().split(b"\0")
        self.assertEqual(arguments.count(b"--retry"), 1)
        self.assertEqual(arguments[arguments.index(b"--retry") + 1], b"3")
        self.assertEqual(arguments.count(b"--retry-connrefused"), 1)
        before = self.binary.stat()
        self.finish(self.start())
        self.assertEqual(self.binary.stat().st_ino, before.st_ino)
        self.assertEqual(self.download_count(), 1)

    def test_empty_pin_field_cannot_be_replaced_by_a_second_occurrence(self):
        pin = self.base / "shfmt-pin.env"
        original = pin.read_text(encoding="ascii")
        for key in ("SHFMT_VERSION", "SHFMT_LINUX_AMD64_SHA256"):
            with self.subTest(key=key):
                pin.write_text(f"{key}=\n{original}", encoding="ascii")
                self.finish(self.start(), 65, refusal=f"Error: empty or duplicate {key} in shfmt pin file")
                self.assertEqual(self.download_count(), 0)

    def test_bootstrap_and_doctor_validate_the_whole_pin_value(self):
        tools = self.base / "scripts/dev-tools"
        tools.mkdir(parents=True)
        self.script = tools / "ensure-shfmt.sh"
        shutil.copyfile(ROOT / "scripts/dev-tools/ensure-shfmt.sh", self.script)
        self.script.chmod(0o700)
        version, digest = (self.base / "shfmt-pin.env").read_text(encoding="ascii").splitlines()
        source = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        start = source.index("doctor_check_shfmt_contract() {\n")
        # Stop on the first contract verdict, before any cache checks.
        doctor = source[start:source.index("\n}\n", start) + 3] + r"""
set -eu
PROJECT_DIR=$1
record_doctor_check() {
    [[ $1 == required && $2 == shfmt-contract ]] || exit 99
    printf '%s\n' "$3" "$4"
    exit 0
}
doctor_check_shfmt_contract
"""
        valid = f"{version}\n{digest}"
        for case, fields, status in (
                ("version", f"{version}=\n{digest}", 65), ("digest", valid + "=", 65),
                ("bare-key", "SHFMT_VERSION\n" + valid, 65),
                ("unknown", "EXTRA=withheld=value\n" + valid, 65), ("no-final-lf", valid, 0)):
            with self.subTest(case=case):
                (tools / "shfmt-pin.env").write_text("# comment=\n\n" + fields, encoding="ascii")
                child = self.start_process(["bash", "-c", doctor, "doctor", self.base], env=self.env)
                out, err = child.communicate(timeout=10)
                self.assertEqual((child.returncode, out.partition("\n")[0], err), (0, "fail" if status else "pass", ""))
                cache = self.base / f"cache-{case}"
                receipt = self.base / f"downloads-{case}"
                probe = self.start({"SHFMT_TOOL_ROOT": str(cache), "BOOTSTRAP_TEST_CALLS": str(receipt)})
                stdout, stderr = self.finish(probe, status, binary=cache / self.binary.relative_to(self.cache))
                if case == "bare-key":
                    self.assertEqual(stderr, "Error: empty or duplicate SHFMT_VERSION in shfmt pin file\n")
                    self.assertIn("absent, duplicated, or invalid", out)
                if case == "unknown":
                    self.assertEqual((stdout, stderr), ("", "Error: unknown key in shfmt pin file: EXTRA\n"))
                    self.assertEqual(out, "fail\nunknown key in shfmt pin: EXTRA\n")
                self.assertEqual(self.download_count(receipt), 0 if status else 1)

    def test_stale_cold_miss_rechecks_after_other_consumer_publishes(self):
        ready_read, ready_write = self.pipe()
        release_read, release_write = self.pipe()
        paused = self.start({"BOOTSTRAP_TEST_READY_FD": str(ready_write),
                             "BOOTSTRAP_TEST_RELEASE_FD": str(release_read)},
                            (ready_write, release_read))
        self.assertTrue(select.select([ready_read], [], [], 10)[0], "cold miss never reached preparation")
        self.assertEqual(os.read(ready_read, 1), b"R")
        self.finish(self.start())
        before = self.binary.stat()
        os.write(release_write, b"G")
        self.finish(paused)
        self.assertEqual(self.binary.stat().st_ino, before.st_ino)
        self.assertEqual(self.download_count(), 1, "stale miss downloaded the same verified asset twice")

    def test_unsupported_machine_or_rpm_architecture_refuses_before_download(self):
        for command, output, code in (("uname", "unsupported", 0), ("rpm", "unsupported", 0),
                                      ("uname", "x86_64", 1), ("rpm", "x86_64", 1)):
            with self.subTest(command=command, output=output, code=code):
                stub = self.bin / command
                stub.write_text(f"#!/bin/sh\nprintf '%s\\n' {output}\nexit {code}\n", encoding="utf-8")
                stub.chmod(0o700)
                try:
                    self.finish(self.start(), 69)
                    self.assertEqual(self.download_count(), 0)
                    self.assertFalse(self.cache.exists())
                finally:
                    stub.unlink()

    def test_concurrent_consumers_share_one_download(self):
        children = [self.start() for _ in range(6)]
        for child in children:
            self.finish(child)
        self.assertEqual(self.download_count(), 1)
        self.assertEqual(list(self.version_dir.glob(".shfmt-download.*")), [])

    def test_failed_download_preserves_old_entry_and_cleans_own_temporary(self):
        self.version_dir.mkdir(parents=True)
        self.binary.write_bytes(b"damaged previous cache; not executable\n")
        before = self.binary.stat()
        self.finish(self.start({"BOOTSTRAP_TEST_FAIL": "1"}), 69)
        self.assertEqual(self.binary.stat().st_ino, before.st_ino)
        self.assertEqual(self.binary.read_bytes(), b"damaged previous cache; not executable\n")
        self.assertEqual(list(self.version_dir.glob(".shfmt-download.*")), [])
        self.finish(self.start())
        self.assertEqual(self.download_count(), 2)

    def test_bad_checksum_is_never_executed_or_published(self):
        marker = self.base / "executed"
        script = f"#!/usr/bin/env bash\n: > {shlex.quote(str(marker))}\nprintf 'v9.8.7\\n'\n"
        self.asset.write_bytes(os.fsencode(script))
        self.finish(self.start(), 65, refusal="Error: downloaded shfmt SHA-256 mismatch for shfmt_v9.8.7_linux_amd64")
        self.assertEqual(self.download_count(), 1)
        self.assertTrue(self.observed_entry(marker) is None, "unverified binary was executed")
        self.assertTrue(self.observed_entry(self.binary) is None, "unverified binary was published")
        try:
            residue = any(entry.name.startswith(".shfmt-download.") for entry in self.version_dir.iterdir())
        except OSError:
            raise AssertionError("bootstrap cache could not be enumerated") from None
        self.assertFalse(residue, "failed download left temporary data")
        # Only the pinned digest changes. The same bytes must now execute and publish.
        digest = hashlib.sha256(self.asset.read_bytes()).hexdigest()
        (self.base / "shfmt-pin.env").write_text(f"SHFMT_VERSION=9.8.7\nSHFMT_LINUX_AMD64_SHA256={digest}\n",
                                                  encoding="ascii")
        self.finish(self.start(), before_replay_marker=marker)
        self.assertEqual(self.download_count(), 2)

        # Fail after emitting the matching digest. A first miss exercises the
        # locked recheck. The download itself still gets a successful probe.
        marker.unlink()
        before = self.binary.stat()
        receipt = self.version_dir / "digest-probes"
        probe = self.bin / "sha256sum"
        probe.write_text("#!" + sys.executable + "\n" + textwrap.dedent('''
            import hashlib
            import os
            from pathlib import Path
            import sys

            _, flag, name = sys.argv
            if flag != "--":
                raise SystemExit(70)
            path = Path(name)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if path.name != "shfmt":
                print(digest, name, sep="  ")
                raise SystemExit(0)
            receipt = path.with_name("digest-probes")
            miss = os.environ["BOOTSTRAP_TEST_STAGE"] == "recheck" and not receipt.stat().st_size
            output = "0" * 64 if miss else digest
            print(output, name, sep="  ", flush=True)
            with receipt.open("a", encoding="ascii") as stream:
                print(output, file=stream)
            raise SystemExit(0 if miss else 74)
        '''), encoding="utf-8")
        probe.chmod(0o700)
        for stage in ("warm", "recheck", "installed"):
            with self.subTest(stage=stage):
                receipt.write_bytes(b"")
                if stage == "installed":
                    self.binary.unlink()
                child = self.start({"BOOTSTRAP_TEST_STAGE": stage})
                if stage == "installed":
                    self.finish(child, 65, refusal="Error: downloaded shfmt failed post-install verification")
                    self.assertIsNone(self.observed_entry(self.binary))
                    self.assertEqual(self.download_count(), 3)
                else:
                    self.finish(child, 69, refusal="Error: unable to compute cached shfmt SHA-256")
                    self.assertTrue(os.path.samestat(before, self.binary.lstat()))
                    self.assertEqual(self.binary.read_bytes(), self.asset.read_bytes())
                    self.assertEqual(self.download_count(), 2)
                expected = ["0" * 64, digest] if stage == "recheck" else [digest]
                self.assertEqual(receipt.read_text(encoding="ascii").splitlines(), expected)
                self.assertIsNone(self.observed_entry(marker), "failed digest probe allowed execution")

    def test_interrupted_download_releases_lock_and_cleans_temporary(self):
        ready_read, ready_write = self.pipe()
        release_read, release_write = self.pipe()
        child = self.start({"BOOTSTRAP_TEST_DOWNLOAD_READY_FD": str(ready_write),
                            "BOOTSTRAP_TEST_DOWNLOAD_RELEASE_FD": str(release_read)},
                           (ready_write, release_read))
        self.assertTrue(select.select([ready_read], [], [], 10)[0], "download never started")
        self.assertEqual(os.read(ready_read, 1), b"R")
        child.send_signal(signal.SIGTERM)
        os.write(release_write, b"G")
        self.finish(child, 143)
        self.assertFalse(self.binary.exists())
        self.assertEqual(list(self.version_dir.glob(".shfmt-download.*")), [])
        self.finish(self.start())
        self.assertEqual(self.download_count(), 2)

    def test_waiting_for_external_lock_is_interruptible_before_unlock(self):
        self.version_dir.mkdir(parents=True)
        # Exec the real flock with a misleading stat separator and an embedded LF.
        waiter = self.bin / "flock) X 0\nbusy"
        waiter.symlink_to(self.env["BOOTSTRAP_TEST_FLOCK"])
        ready_read, ready_write = self.pipe()
        with (self.version_dir / ".shfmt.lock").open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            child = self.start({"BOOTSTRAP_TEST_LOCK_PID_FD": str(ready_write),
                                "BOOTSTRAP_TEST_FLOCK": str(waiter)}, (ready_write,))
            self.assertTrue(select.select([ready_read], [], [], 10)[0], "lock waiter never started")
            pid = int(os.read(ready_read, 32))
            prefix = f"{pid} ({waiter.name}) ".encode("ascii")
            deadline = time.monotonic() + 10
            while True:
                record = Path(f"/proc/{pid}/stat").read_bytes()
                if record.startswith(prefix):
                    state, parent = record[len(prefix):].split()[:2]
                    self.assertEqual(parent, str(child.pid).encode("ascii"))
                    if state == b"S":
                        break
                self.assertLess(time.monotonic(), deadline, "flock never waited with the multiline comm")
                time.sleep(0.01)
            child.send_signal(signal.SIGTERM)
            self.finish(child, 143)
            self.assertEqual(self.download_count(), 0)
        self.finish(self.start())
        self.assertEqual(self.download_count(), 1)

    def test_interruption_during_cleanup_finishes_current_action(self):
        """A signal must not discard the remainder of a popped callback."""
        events = []

        class CleanupCase(ShfmtBootstrapTests):
            """Register two callbacks with a deterministic signal boundary."""

            def exercise(self):
                """Use LIFO order to distinguish a retry from completion."""
                self.addCleanup(events.append, "last")
                self.addCleanup(self.interrupt_cleanup)

            def interrupt_cleanup(self):
                """Inject the handler between observable effects."""
                events.append("entered")
                self.interrupt(signal.SIGTERM)
                events.append("finished")

        result = unittest.TestResult()
        with self.assertRaises(BootstrapInterrupted) as caught:
            CleanupCase("exercise").run(result)
        self.assertEqual(caught.exception.args, (128 + signal.SIGTERM,))
        self.assertEqual(events, ["entered", "finished", "last"])
        self.assertTrue(caught.exception.cleaned)
        self.assertTrue(result.wasSuccessful())

    def test_interrupted_test_runner_cleans_separate_fixture_sessions(self):
        driver = textwrap.dedent('''
            import json, os, runpy, select, sys, time, unittest
            module = runpy.run_path(sys.argv[1])
            class InterruptedCase(module["ShfmtBootstrapTests"]):
                def setUp(self):
                    super().setUp()
                    self.lock_probes = []
                    self.version_dir.mkdir(parents=True)
                    print(json.dumps(str(self.version_dir / ".shfmt.lock")), flush=True)
                    if sys.stdin.readline() != "locked\\n":
                        raise RuntimeError("parent did not acquire the fixture lock")
                def start(self):
                    reader, writer = self.pipe()
                    child = super().start({"BOOTSTRAP_TEST_LOCK_READY_FD": str(writer)}, (writer,))
                    self.lock_probes.append(reader)
                    print(json.dumps(child.pid), flush=True)
                    return child
                def finish(self, child):
                    # A receipt from one session cannot stand in for another.
                    deadline = time.monotonic() + 8
                    for index, reader in enumerate(self.lock_probes, 1):
                        remaining = max(0, deadline - time.monotonic())
                        if not select.select([reader], [], [], remaining)[0] or os.read(reader, 1) != b"R":
                            print(json.dumps(f"missing lock entry {index}"), flush=True)
                            self.fail("bootstrap did not enter the lock wrapper")
                    self.active = child
                    try:
                        print(json.dumps(["waiting", len(self.lock_probes)]), flush=True)
                        return super().finish(child)
                    finally:
                        self.active = None
                def stop(self, child):
                    if getattr(self, "active", None) is child:
                        print("reentered active fixture", flush=True)
                    super().stop(child)
            try:
                result = unittest.TextTestRunner().run(
                    InterruptedCase("test_concurrent_consumers_share_one_download"))
            except module["BootstrapInterrupted"] as interruption:
                if interruption.cleaned:
                    print("cleaned", flush=True)
                raise SystemExit(interruption.args[0])
            raise SystemExit(not result.wasSuccessful())
        ''')
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=number):
                # The driver builds its own PATH. Inheriting the outer stubs
                # makes them resolve themselves as the real mkdir and flock.
                child = self.start_process([sys.executable, "-I", "-B", "-c", driver, __file__],
                                           env=None)

                def read_message(stream=child.stdout):
                    # Do not mix TextIO read-ahead with descriptor readiness:
                    # another complete message may already be in its buffer.
                    message = bytearray()
                    while not message.endswith(b"\n"):
                        self.assertTrue(select.select([stream], [], [], 10)[0],
                                        "nested fixture handshake timed out")
                        piece = os.read(stream.fileno(), 1)
                        self.assertTrue(piece, "nested fixture closed its handshake")
                        message.extend(piece)
                    return json.loads(message)
                lock_path = Path(read_message())
                with lock_path.open("ab") as held:
                    fcntl.flock(held, fcntl.LOCK_EX)
                    child.stdin.write("locked\n")
                    child.stdin.flush()
                    fixtures = {}
                    for _ in range(6):
                        pid = read_message()
                        self.assertIs(type(pid), int)
                        self.assertGreater(pid, 1)
                        self.assertNotIn(pid, fixtures)
                        identity = self.fixture_identity(pid)
                        self.assertIsNotNone(identity, "fixture exited before interruption probe")
                        self.addCleanup(self.stop_observed_fixture, pid, identity)
                        fixtures[pid] = identity
                    self.assertEqual(read_message(), ["waiting", 6])
                    for pid, identity in fixtures.items():
                        self.assertEqual(self.fixture_identity(pid), identity,
                                         "fixture changed before interruption")
                    os.killpg(child.pid, number)
                    try:
                        stdout, stderr = child.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        live = sum(self.fixture_identity(pid) == stamp for pid, stamp in fixtures.items())
                        self.fail(f"nested collection timed out, driver status {child.poll()}, "
                                  f"{live} of 6 original leaders still live")
                    self.assertEqual(child.returncode, 128 + number, stdout + stderr)
                    for pid in fixtures:
                        self.assertIsNone(self.observed_entry(Path(f"/proc/{pid}")),
                                          "interrupted test leaked a separate fixture session")
                    self.assertEqual(stdout, "cleaned\n", stderr)

    def test_wrong_version_is_rejected(self):
        probe = self.base / "version-probe"
        script = ("#!/usr/bin/env bash\n"
                  "[[ $# == 1 && $1 == --version ]] || exit 64\n"
                  f"printf 'version\\n' > {shlex.quote(str(probe))}\n"
                  "printf 'v0.0.0\\n'\n")
        self.asset.write_bytes(os.fsencode(script))
        digest = hashlib.sha256(self.asset.read_bytes()).hexdigest()
        (self.base / "shfmt-pin.env").write_text(
            "SHFMT_VERSION=9.8.7\n" +
            f"SHFMT_LINUX_AMD64_SHA256={digest}\n",
            encoding="utf-8",
        )
        self.finish(self.start(), 65, refusal="Error: downloaded shfmt failed post-install verification")
        self.assertEqual(self.download_count(), 1)
        self.assertTrue(probe.is_file() and not probe.is_symlink() and probe.read_bytes() == b"version\n",
                        "wrong-version binary did not receive the version probe")
        self.assertTrue(self.observed_entry(self.binary) is None, "wrong-version binary remained published")

    def test_symbolic_binary_and_lock_are_preserved(self):
        for name in ("shfmt", ".shfmt.lock"):
            with self.subTest(name=name):
                cache = self.base / ("cache-" + name)
                version_dir = cache / "v9.8.7"
                version_dir.mkdir(parents=True)
                receipt = cache / "downloads"
                sentinel = cache / "sentinel"
                sentinel.write_bytes(b"preserve\n")
                target_before = sentinel.lstat()
                candidate = version_dir / name
                reason = ("Error: refusing non-regular or symbolic shfmt cache lock" if name == ".shfmt.lock" else
                          f"Error: refusing symbolic-link shfmt tool entry: {candidate}")
                candidate.symlink_to(sentinel)
                link_before = candidate.lstat()
                environment = {"SHFMT_TOOL_ROOT": str(cache), "BOOTSTRAP_TEST_CALLS": str(receipt)}
                self.finish(self.start(environment), 65, refusal=reason)
                self.assertTrue(candidate.is_symlink() and candidate.readlink() == sentinel and
                                os.path.samestat(candidate.lstat(), link_before), "bootstrap changed the symbolic link")
                self.assertTrue(sentinel.is_file() and not sentinel.is_symlink() and
                                os.path.samestat(sentinel.lstat(), target_before) and
                                sentinel.read_bytes() == b"preserve\n", "bootstrap changed the symlink target")
                self.assertEqual(self.download_count(receipt), 0)
                # The same cache and target must work once this link is absent.
                candidate.unlink()
                self.finish(self.start(environment), binary=version_dir / "shfmt")
                self.assertEqual(self.download_count(receipt), 1)


if __name__ == "__main__":
    try:
        unittest.main()
    except BootstrapInterrupted as interruption:
        if not interruption.cleaned:
            with suppress(OSError):
                print("Error: interrupted shfmt fixture cleanup failed.", file=sys.stderr)
        raise SystemExit(interruption.args[0])
