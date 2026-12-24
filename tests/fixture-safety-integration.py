# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui tests/fixture-safety-integration.py.

Exercise fixture ownership, anchored cleanup, and isolated relative-XDG probes.
Every filesystem target is synthetic; no test cleans a real checkout path.
"""

import errno
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest


SOURCE_ROOT = Path(__file__).resolve().parents[1]
ADMIT_ROOT = """
source "${SOURCE_ROOT}/tests/lib/mock-common.sh"
create_mock_test_root
readonly TEST_ROOT TEST_ROOT_FD TEST_ROOT_IDENTITY
readonly TEST_OWNER_BASHPID=${BASHPID}
printf '%s' "${TEST_ROOT}" >"${OBSERVED_ROOT}"
trap 'cleanup_test_root files-only' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
"""


class FixtureSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="fixture-safety-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.checkout = self.base / "fake-checkout"
        self.home = self.base / "home"
        self.output = self.base / "output"
        self.tmp = self.base / "tmp"
        for directory in (self.checkout, self.home, self.output, self.tmp):
            directory.mkdir()
        self.observed = self.base / "observed-root"
        self.foreign = self.base / "foreign"
        self.foreign.mkdir()
        self.sentinel = self.foreign / "sentinel"
        self.sentinel.write_bytes(b"unrelated data\x00\xff\n")
        self.sentinel_identity = self.sentinel.stat()
        self.environment = os.environ.copy()
        self.environment.update(
            SOURCE_ROOT=str(SOURCE_ROOT), PROJECT_DIR=str(self.checkout),
            HOME=str(self.home), OUTPUT_DIR=str(self.output), TMPDIR=str(self.tmp),
            OBSERVED_ROOT=str(self.observed), FOREIGN=str(self.foreign),
            READY=str(self.base / "ready"),
        )

    def shell(self, body, *, cwd=None, env=None, text=True, errors=None):
        environment = self.environment.copy()
        environment.update(env or {})
        return subprocess.run(
            ["bash", "-c", "set -euo pipefail\n" + body],
            cwd=cwd or self.checkout, env=environment, text=text, errors=errors,
            capture_output=True, timeout=15, check=False,
        )

    def root(self):
        return Path(os.fsdecode(self.observed.read_bytes()))

    def test_mock_start_time_uses_the_whole_process_name(self):
        shell = self.base / "test) \nworker"
        shell.symlink_to("/usr/bin/bash")
        result = subprocess.run([shell, "-c", r"""
source "$SOURCE_ROOT/tests/lib/mock-common.sh"
cat "/proc/$$/stat" || exit 92
read_mock_process_start_time observed "$BASHPID" || exit 93
printf '%s' "$observed"
"""], env=self.environment, capture_output=True, timeout=5)
        self.assertIn(b'(test) \nworker) ', result.stdout)
        self.assertEqual((result.returncode, result.stderr), (0, b''))
        record, observed = result.stdout.rsplit(b'\n', 1)
        self.assertEqual(observed, record.rsplit(b') ', 1)[1].split()[19])

    def test_real_progress_creates_media_inside_its_private_fixture(self):
        binary = self.base / 'ffmpeg-bin'
        binary.mkdir()
        encoder = binary / 'ffmpeg'
        encoder.write_text('''#!/usr/bin/python3 -I
import json
import os
from pathlib import Path
import sys

target = Path(sys.argv[-1])
parent = target.parent.lstat()
with Path(os.environ['OBSERVED_ROOT']).open('x', encoding='ascii') as report:
    json.dump([os.fspath(target), parent.st_uid, parent.st_mode, target.exists()], report, ensure_ascii=True)
print('injected FFmpeg fixture-creation failure', file=sys.stderr)
sys.exit(72)
''')
        encoder.chmod(0o700)
        probe = binary / 'ffprobe'
        probe.write_text('#!/bin/sh\nexit 97\n')
        probe.chmod(0o700)
        result = subprocess.run(['bash', str(SOURCE_ROOT / 'tests/ffmpeg-real-progress-integration.sh')],
                                env=dict(self.environment, PATH=f'{binary}:{os.defpath}'),
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 72, result.stderr)
        self.assertEqual(result.stderr, 'injected FFmpeg fixture-creation failure\n')
        output, uid, mode, existed = json.loads(self.observed.read_bytes())
        target = Path(output)
        self.assertEqual(target.name, 'input.mp4')
        self.assertEqual(target.parent.parent, self.tmp)
        self.assertEqual(uid, os.geteuid())
        self.assertEqual(mode, stat.S_IFDIR | 0o700)
        self.assertIs(existed, False)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_aria2_http_request_preserves_transfer_and_cleanup_errors(self):
        import io
        from unittest import mock

        source = (SOURCE_ROOT / "tests/aria2-real-behavior-integration.sh").read_text(encoding="utf-8")
        marker = "<<'PY_SERVER'\n"
        self.assertEqual(source.count(marker), 1)
        body, end, _ = source.split(marker)[1].partition("\nPY_SERVER\n")
        self.assertTrue(end)
        # Load the request handler and its real helpers without starting the listener.
        setup, serve, _ = body.partition("\nwith Server(")
        self.assertTrue(serve)
        payload = b"fixture-media"
        (self.base / "media.mp4").write_bytes(payload)
        argv = ["server.py", str(self.base), str(self.base / "port"), str(self.base / "log"), str(self.base / "active")]
        server = {}
        with mock.patch.object(sys, "argv", argv):
            exec(compile(setup, "aria2-http-fixture", "exec"), server)
        log, activity = server["write_log"], server["set_activity"]

        for case in ("complete", "disconnect", "end-fails", "transfer-and-both-cleanups-fail"):
            with self.subTest(case=case), io.BytesIO(payload) as media, io.BytesIO() as wire:
                first = KeyboardInterrupt("private transfer detail")
                second = OSError(errno.ENOSPC, "private end-record detail")
                third = OSError(errno.EACCES, "private activity detail")
                events = []
                fails_transfer = case == "transfer-and-both-cleanups-fail"

                def record(*fields):
                    events.append(fields[0])
                    log(*fields)
                    if fields[0] == "END":
                        self.assertEqual(fields[1:], ("/no-range/media.mp4", "-", 200,
                            len(payload) if case in ("complete", "end-fails") else 0,
                            int(case in ("complete", "end-fails"))))
                        if fails_transfer or case == "end-fails":
                            raise second

                def active(delta):
                    events.append(delta)
                    activity(delta)
                    if delta == -1 and fails_transfer:
                        raise third

                def write(data):
                    if data == payload:
                        events.append("transfer")
                        if fails_transfer:
                            raise first
                        if case == "disconnect":
                            raise BrokenPipeError(errno.EPIPE, "controlled disconnect")
                    return wire.write(data)

                handler = server["Handler"].__new__(server["Handler"])
                handler.command, handler.path = "GET", "/no-range/media.mp4"
                handler.request_version, handler.requestline = "HTTP/1.1", "GET /no-range/media.mp4 HTTP/1.1"
                handler.headers = {}
                handler.wfile = mock.Mock(wraps=wire)
                handler.wfile.write.side_effect = write
                path = mock.Mock()
                path.open.return_value = media
                with mock.patch.dict(server, write_log=record, set_activity=active, media_path=path):
                    if fails_transfer or case == "end-fails":
                        with self.assertRaises((KeyboardInterrupt, OSError)) as caught:
                            handler.do_GET()
                        self.assertIs(caught.exception, first if fails_transfer else second)
                        self.assertEqual(getattr(caught.exception, "__notes__", []), [
                            f"request end record also failed (errno={errno.ENOSPC})",
                            f"request activity update also failed (errno={errno.EACCES})",
                        ] if fails_transfer else [])
                    else:
                        self.assertIsNone(handler.do_GET())
                self.assertEqual(events, [1, "REQ", "transfer", "END", -1])
                path.open.assert_called_once_with("rb")
                self.assertTrue(media.closed)
                headers, delimiter, response = wire.getvalue().partition(b"\r\n\r\n")
                self.assertTrue(headers.startswith(b"HTTP/1.1 200 "))
                self.assertTrue(delimiter)
                self.assertEqual(response, payload if case in ("complete", "end-fails") else b"")
                self.assertEqual((self.base / "active").read_bytes(), b"0\n")

    def test_aria2_control_poll_failure_still_waits_for_its_client(self):
        source = (SOURCE_ROOT / "tests/aria2-real-behavior-integration.sh").read_text(encoding="utf-8")
        functions = []
        for name in ("wait_for_server_quiescence", "test_aria2_server_quiescence"):
            marker = name + "() {\n"
            self.assertEqual(source.count(marker), 1)
            body, end, _ = source.split(marker)[1].partition("\n}\n")
            self.assertTrue(end)
            functions.append(marker + body + end)
        # A finite child and a real wait. The signal double records intent only.
        driver = r"""
QUIESCENCE_RUNS=1 WAIT_SECONDS=5 PORT=1 SERVER_LOG=/dev/null checks=0
python3() { printf '%s\n' "$BASHPID" >"$READY"; }
kill() { [[ $# == 3 && $1 == -TERM && $2 == -- ]] && printf 'stop %s\n' "$3" >>"$OBSERVED_ROOT"; }
wait() { [[ $# == 1 ]] && builtin wait "$1" && printf 'wait %s\n' "$1" >>"$OBSERVED_ROOT"; }
server_is_active() { (( ++checks == 2 || checks == 3 )); }
sleep() {
    printf 'pause %s\n' "$1" >>"$OBSERVED_ROOT"
    [[ $1 != "$FAULT" ]]
}
test_aria2_server_quiescence
"""
        for fault in ("none", "0.01", "0.05"):
            with self.subTest(fault=fault):
                ready_path = self.base / "ready"
                ready_path.unlink(missing_ok=True)
                self.observed.unlink(missing_ok=True)
                result = self.shell("".join(functions) + driver, env={"FAULT": fault})
                events = self.observed.read_text(encoding="ascii").splitlines()
                if fault != "none":
                    self.assertIn("pause " + fault, events)
                self.assertEqual(result.returncode, 0 if fault == "none" else 70, (events, result.stderr))
                child = ready_path.read_text(encoding="ascii").strip()
                self.assertRegex(child, r"^[1-9][0-9]*$")
                expected = ["pause 0.01"]
                if fault != "0.01":
                    expected.append("pause 0.05")
                if fault != "none":
                    expected.append("stop " + child)
                self.assertEqual(events, expected + ["wait " + child])

    def test_numeric_admissions_reject_non_ascii_digits_before_the_test_action(self):
        binary = self.base / 'numeric-bin'
        binary.mkdir()
        unexpected = self.base / 'unexpected-action'
        for tool in ('ffmpeg', 'ffprobe', 'gio'):
            executable = binary / tool
            executable.write_text('#!/bin/sh\nprintf "%s\\n" "$0" >>"$UNEXPECTED_ACTION"\nexit 97\n')
            executable.chmod(0o700)

        cases = (
            ('aria2-real-behavior', 'ARIA2_BEHAVIOR_BASIC_RUNS', 64,
             'Error: ARIA2_BEHAVIOR_BASIC_RUNS must be a decimal integer between 1 and 1000.'),
            ('runtime-manager-hardening', 'RUNTIME_HARDENING_ROLLBACK_RUNS', 64,
             'Error: RUNTIME_HARDENING_ROLLBACK_RUNS must be an integer between 1 and 100.'),
            ('ffmpeg-progress', 'FFMPEG_PROGRESS_WAIT_SECONDS', 64,
             'Error: FFMPEG_PROGRESS_WAIT_SECONDS must be an integer between 1 and 120.'),
            ('ffmpeg-real-progress', 'FFMPEG_REAL_PROGRESS_WAIT_SECONDS', 64,
             'Error: FFMPEG_REAL_PROGRESS_WAIT_SECONDS must be an integer between 1 and 120.'),
            ('hls-remux-duration', 'HLS_ENGINE_TIMEOUT_SECONDS', 64,
             'Error: HLS_ENGINE_TIMEOUT_SECONDS must be an integer between 1 and 300.'),
            ('installer', 'GIO_LAUNCH_TIMEOUT', 1, 'FAIL: GIO_LAUNCH_TIMEOUT must be a positive integer: ١'),
            ('assert', 'EXPECTED_STATUS', 2, 'TEST ERROR: numeric: expected status is not an integer: ١'),
        )
        for test_locale in ('C', 'fr_FR.utf8'):
            if test_locale != 'C' and test_locale not in subprocess.check_output(
                    ['locale', '-a'], env=dict(self.environment, LC_ALL='C'), text=True).splitlines():
                with self.subTest(locale=test_locale):
                    self.skipTest(f'{test_locale} collation is unavailable')
                continue
            for suite, variable, status, diagnostic in cases:
                with self.subTest(suite=suite, locale=test_locale):
                    environment = dict(
                        self.environment, PROJECT_DIR=str(SOURCE_ROOT), LC_ALL=test_locale,
                        PATH=f'{binary}:{os.defpath}', UNEXPECTED_ACTION=str(unexpected),
                        # These second guards bound a failed admission before any actual workload.
                        ARIA2_BEHAVIOR_CANCEL_RESTART_RUNS='stop', RUNTIME_HARDENING_CONTENTION_RUNS='stop',
                    )
                    environment[variable] = '١'
                    command = ['bash', str(SOURCE_ROOT / 'tests' / f'{suite}-integration.sh')]
                    if suite == 'assert':
                        command = ['bash', '-c', 'set -euo pipefail; source "$1"; '
                                   'assert_status "$EXPECTED_STATUS" numeric touch -- "$UNEXPECTED_ACTION"',
                                   'test', str(SOURCE_ROOT / 'tests/lib/assert.sh')]
                    result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, status, result.stderr)
                    self.assertEqual(result.stdout, '')
                    self.assertEqual(result.stderr, diagnostic + '\n')
                    self.assertFalse(unexpected.exists())
                    self.assertEqual(list(self.tmp.iterdir()), [])

    def test_installer_gio_timeout_checks_elapsed_time_and_rejects_overflow(self):
        events = self.base / 'gio-events'
        # Source the normal entry point with a positive clock origin. An injected
        # sleep status proves the launch reached its first poll without a desktop.
        driver = """
SECONDS=10
gio() {
    [[ $# == 2 && $1 == launch && -f $2 ]] || return 96
    printf 'launch\\n' >> "$EVENTS"
}
sleep() {
    [[ $# == 1 && $1 == 0.1 && -s $EVENTS ]] || return 97
    printf 'poll\\n' >> "$EVENTS"
    return 72
}
source "$0"
"""
        for seconds, admitted in (('20', True), ('9223372036854775807', True),
                                  ('9223372036854775808', False), ('18446744073709551616', False)):
            with self.subTest(seconds=seconds):
                events.write_text('', encoding='ascii')
                result = subprocess.run(
                    ['bash', '-c', driver, str(SOURCE_ROOT / 'tests/installer-integration.sh')],
                    env=dict(self.environment, GIO_LAUNCH_TIMEOUT=seconds, EVENTS=str(events)),
                    capture_output=True, text=True, timeout=15,
                )
                expected = '' if admitted else 'FAIL: GIO_LAUNCH_TIMEOUT exceeds the signed 64-bit range.\n'
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (72 if admitted else 1, '', expected))
                self.assertEqual(events.read_text(encoding='ascii').splitlines(), ['launch', 'poll'] if admitted else [])
                self.assertEqual(list(self.tmp.iterdir()), [])

    def test_media_fixture_admission_and_failed_setup_leave_no_scratch(self):
        fixtures = (
            ('ffmpeg-real-progress', 'FFMPEG_REAL_PROGRESS_WAIT_SECONDS', 120),
            ('hls-remux-duration', 'HLS_ENGINE_TIMEOUT_SECONDS', 300),
        )
        # These checks stop before decoding any media, including on a host
        # using stand-ins for the two optional media executables.
        binary = self.base / 'media-admission-bin'
        binary.mkdir()
        for tool in ('ffmpeg', 'ffprobe'):
            executable = binary / tool
            executable.write_text('#!/bin/sh\nexit 97\n')
            executable.chmod(0o700)
        for suite, name, maximum in fixtures:
            entry = SOURCE_ROOT / 'tests' / f'{suite}-integration.sh'
            for value in ('invalid', str(maximum + 1)):
                with self.subTest(suite=suite, value=value), tempfile.TemporaryDirectory(dir=self.tmp) as scratch:
                    env = dict(self.environment, TMPDIR=scratch, PATH=f"{binary}:{os.defpath}")
                    env[name] = value
                    result = subprocess.run(['bash', str(entry)], env=env, capture_output=True,
                                            text=True, timeout=5)
                    self.assertEqual(result.returncode, 64)
                    reason = (f'{name} must be an integer between' if value == 'invalid'
                              else f'{name} must be between')
                    self.assertIn(reason, result.stderr)
                    self.assertEqual(list(Path(scratch).iterdir()), [])

        # The first HLS setup command follows mktemp. Refuse it there and
        # require both its own status and the caller's removal of the root.
        mkdir = binary / 'mkdir'
        mkdir.write_text('#!/bin/sh\n[ "$#" = 5 ] && [ "$1" = -p ] && [ "$2" = -- ] || exit 97\n'
                         'root=${3%/bin}\n[ "${root%/*}" = "$TMPDIR" ] && [ -d "$root" ] '
                         '&& [ ! -L "$root" ] && [ "$3" = "$root/bin" ] '
                         '&& [ "$4" = "$root/runtime" ] && [ "$5" = "$root/source" ] || exit 98\n'
                         'printf "%s\\n" "injected HLS setup failure" >&2\nexit 72\n')
        mkdir.chmod(0o700)
        with tempfile.TemporaryDirectory(dir=self.tmp) as scratch:
            env = dict(self.environment, TMPDIR=scratch, PATH=f"{binary}:{os.defpath}",
                       HLS_ENGINE_TIMEOUT_SECONDS='5')
            result = subprocess.run(['bash', str(SOURCE_ROOT / 'tests/hls-remux-duration-integration.sh')],
                                    env=env, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 72)
            self.assertEqual(result.stderr, 'injected HLS setup failure\n')
            self.assertEqual(list(Path(scratch).iterdir()), [])

    def assert_sentinel_preserved(self, path, identity, expected):
        try:
            current = path.lstat()
            self.assertTrue(
                stat.S_ISREG(current.st_mode) and os.path.samestat(current, identity),
                "Sentinel entry changed",
            )
            with path.open("rb") as stream:
                content = stream.read(len(expected) + 1)
        except OSError:
            raise self.failureException("Cannot inspect the sentinel") from None
        self.assertTrue(content == expected, "Sentinel content changed")

    def assert_foreign_preserved(self):
        self.assert_sentinel_preserved(self.sentinel, self.sentinel_identity, b"unrelated data\x00\xff\n")

    def assert_refused(self, result, status=70):
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertIn("test-root cleanup refused", result.stderr)
        self.assert_foreign_preserved()

    def check_argument_capture(self, content):
        capture = self.base / "argv"
        capture.write_bytes(content)
        return self.shell(r"""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-common.sh"
declare -a captured=()
read_arguments "${CAPTURE}" captured
printf '%s\0' "${captured[@]}"
""", env={"CAPTURE": str(capture)}, text=False)

    def test_mock_retained_log_footer_checks_exact_terminal_bytes(self):
        logfile = self.base / "download-é.log"
        alias = self.base / "alias"
        alias.symlink_to(logfile)
        separator = b"=" * 60
        footer = b"\n" + b"\n".join((
            separator, b"Diagnostic log information", separator,
            b"Log file name: " + os.fsencode(logfile.name),
            b"Log full path: " + os.fsencode(logfile), separator,
        )) + b"\n"
        body = """source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-common.sh"
assert_retained_log_identity_footer "${LOGFILE}" 'observed fixture'
"""
        for label, data, status in (
                ("complete", footer, 0), ("missing-lf", footer[:-1], 1),
                ("embedded-nul", footer.replace(b"information", b"inform\x00ation"), 1),
                ("other-name", footer.replace(os.fsencode(logfile.name), b"download-other.log"), 1)):
            with self.subTest(case=label):
                logfile.write_bytes(b"fixture diagnostic\n" + data)
                result = self.shell(body, env={"LOGFILE": str(alias)})
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                if status:
                    self.assertEqual(result.stderr, "FAIL: observed fixture: retained-log terminal identity footer differs.\n")
        result = self.shell(body, env={"LOGFILE": str(self.base)})
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "TEST ERROR: observed fixture: unable to read retained-log footer (status 2).\n")

        logfile.write_bytes(footer)
        stopped = "python3() { printf 'reader started\\n'; return 1; }\n"
        result = self.shell(stopped + body, env={"LOGFILE": str(alias)})
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "reader started\n")
        self.assertEqual(
            result.stderr,
            "TEST ERROR: observed fixture: unable to read retained-log footer (status 1).\n",
        )

        unresolved = "realpath() { printf 'resolver reached\\n' >&2; return 72; }\n"
        result = self.shell(unresolved + stopped + body, env={"LOGFILE": str(alias)})
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr,
            "resolver reached\nTEST ERROR: observed fixture: unable to resolve retained log.\n",
        )

    def test_mock_log_observation_requires_an_inspectable_directory(self):
        state = self.base / "state"
        state.mkdir()
        directory = state / "yt-dlp-aria2-downloader"
        env = {"XDG_STATE_HOME": str(state), "LOG_DIRECTORY": str(directory)}
        prelude = ('source "${SOURCE_ROOT}/tests/lib/assert.sh"\n'
                   'source "${SOURCE_ROOT}/tests/lib/mock-common.sh"\n')
        count = "count_logs"
        staging = 'assert_no_retained_log_staging "${LOG_DIRECTORY}" "retention"'
        inspection_error = "TEST ERROR: unable to inspect retained-log entries.\n"
        states = [
            ("absent", 0, "0\n", 0, ""),
            ("wrong-type", 2, "", 2, inspection_error),
            ("empty", 0, "0\n", 0, ""),
            ("present", 0, "1\n", 1, "FAIL: retention: retained-log staging file remains.\n"),
            ("invalid-published", 2, "", 1, "FAIL: retention: retained-log staging file remains.\n"),
        ]
        if os.geteuid() != 0:
            states.append(("unreadable", 2, "", 2, inspection_error))
        published = directory / "download-été.log"
        partial = directory / ".download-test.log.part"
        try:
            for name, count_code, expected, staging_code, staging_error in states:
                with self.subTest(state=name):
                    if name == "wrong-type":
                        directory.write_bytes(b"fixture")
                    elif name == "empty":
                        directory.unlink()
                        directory.mkdir()
                    elif name == "present":
                        published.write_bytes(b"diagnostic")
                        partial.symlink_to("missing")
                    elif name == "invalid-published":
                        published.unlink()
                        published.mkdir()
                    elif name == "unreadable":
                        directory.chmod(0)
                    result = self.shell(prelude + count, env=env)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (count_code, expected, inspection_error if count_code else ""))
                    result = self.shell(prelude + staging, env=env)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (staging_code, "", staging_error))
        finally:
            if directory.is_dir():
                directory.chmod(0o700)

    def mock_downloader_command(self, heredoc):
        factory = (SOURCE_ROOT / 'tests/lib/mock-fixtures.sh').read_text(encoding='utf-8')
        marker = f"<<'EOF_{heredoc}'\n"
        self.assertEqual(factory.count(marker), 1)
        body, end, _ = factory.split(marker, 1)[1].partition(f'\nEOF_{heredoc}\n')
        self.assertTrue(end)
        return ['bash', '-c', body, f'mock-{heredoc.lower()}']

    def test_mock_ytdlp_preserves_probe_refusal_on_diagnostic_failure(self):
        command = self.mock_downloader_command('YTDLP')
        flags = ['--ignore-config', '--no-plugin-dirs', '--no-update']
        cases = (
            ([], '0', 67, 'stderr', b'yt-dlp plugins were not disabled by the wrapper.\n'),
            (['--version'], '1', 68, 'stderr', b'yt-dlp probe isolation options are incomplete.\n'),
            ([*flags, '--version'], '1', 65, 'stdout', b'localized yt-dlp version output\n'),
            ([*flags, '--help'], '1', 65, 'stdout', b'localized yt-dlp help output\n'),
        )
        with open('/dev/full', 'wb', buffering=0) as full:
            for args, disabled, status, stream, diagnostic in cases:
                with self.subTest(args=args):
                    env = dict(PATH=os.defpath, LC_ALL='C.UTF-8', YTDLP_NO_PLUGINS=disabled)
                    result = subprocess.run([*command, *args], env=env, cwd=self.checkout,
                                            capture_output=True, timeout=5)
                    self.assertEqual(result.returncode, status)
                    self.assertEqual(getattr(result, stream), diagnostic)
                    result = subprocess.run([*command, *args], env=env, cwd=self.checkout,
                                            stdout=full if stream == 'stdout' else subprocess.PIPE,
                                            stderr=full if stream == 'stderr' else subprocess.PIPE,
                                            timeout=5, check=False)
                    self.assertEqual(result.returncode, status)
                    self.assertIsNone(getattr(result, stream))

    def test_mock_ytdlp_timeout_preserves_its_status_when_stderr_fails(self):
        branches = (('initial progress', (), b'YTDLP_PROGRESS|', '.progress-ready'),
                    ('post-processing progress', ('--skip-download',), b'YTDLP_POSTPROCESS|', '.postprocess-ready'))
        self.check_mock_marker_timeouts('YTDLP', branches)

    def test_mock_tools_preserve_explicit_refusals_when_reporting_fails(self):
        """Require the exact diagnostic and the same refusal path on two broken sinks."""
        commands = {name: self.mock_downloader_command(name)
                    for name in ('ARIA2', 'DENO', 'FFMPEG', 'GUI_TIMEOUT', 'YTDLP')}
        # The RPM harness rejects both invocations before creating keys or workspaces.
        commands['RPM6'] = ['bash', str(SOURCE_ROOT / 'tests/rpm6-multisig-integration.sh')]
        plan = self.tmp / 'aria2.input'
        plan.touch()
        cookie = self.tmp / 'cookies.txt'
        cookie.touch(mode=0o600)
        plan_arg, cookie_arg = f'--input-file={plan}', f'--load-cookies={cookie}'
        # Each control reaches a distinct explicit refusal before the broken-stream variants.
        cases = (
            ('RPM6', 'usage', [], 65, 'stderr',
             b'FAIL: usage: rpm6-multisig-integration.sh UNSIGNED_PROJECT.rpm'),
            ('RPM6', 'missing', ['missing-package.rpm'], 65, 'stderr',
             b'FAIL: project RPM is not a regular file: missing-package.rpm'),
            ('ARIA2', 'version', ['--version'], 65, 'stdout', 'aria2 versión localizada'.encode()),
            ('ARIA2', 'help', ['--help=#all'], 65, 'stdout', b'ayuda aria2 localizada'),
            ('ARIA2', 'injected', ['--fixture'], 29, 'stderr', b'Simulated aria2 failure for https://secret.example/private.'),
            ('ARIA2', 'malformed', ['--fixture'], 29, 'stderr',
             b'Malformed diagnostic URL: https://secret.example/\xffprivate-suffix-token\n'
             b'Scheme diagnostic http: http://secret.example/Token_http_CaseSensitive\n'
             b'Scheme diagnostic https: https://secret.example/Token_https_CaseSensitive\n'
             b'Scheme diagnostic HTTP: HTTP://secret.example/Token_HTTP_CaseSensitive\n'
             b'Scheme diagnostic HTTPS: HTTPS://secret.example/Token_HTTPS_CaseSensitive\n'
             b'Scheme diagnostic hTtP: hTtP://secret.example/Token_hTtP_CaseSensitive\n'
             b'Scheme diagnostic hTtPs: hTtPs://secret.example/Token_hTtPs_CaseSensitive\n'
             b'Simulated aria2 failure for https://secret.example/private.'),
            ('ARIA2', 'input', ['--fixture'], 64, 'stderr', b'Unexpected aria2c mock invocation: missing input file.'),
            ('ARIA2', 'cookie', [plan_arg], 69, 'stderr', b'Missing or unsafe private aria2 cookie file.'),
            ('ARIA2', 'mode', [plan_arg, cookie_arg], 69, 'stderr', b'Unsafe private aria2 cookie-file mode: 644'),
            ('ARIA2', 'dir', [plan_arg, cookie_arg], 64, 'stderr', b'Unexpected aria2c mock invocation: missing download directory.'),
            ('ARIA2', 'pin', [plan_arg, cookie_arg, f'--dir={self.output}'], 74, 'stderr', b'Cannot hold the private aria2 replacement.'),
            ('ARIA2', 'record', [plan_arg, cookie_arg, f'--dir={self.output}'], 74, 'stderr', b'Cannot record the private aria2 replacement identity.'),
            ('DENO', 'locale', ['--version'], 65, 'stdout', b'salida Deno localizada'),
            ('GUI_TIMEOUT', 'returned-timeout', ['-c', 'exit 124'], 124, 'stderr',
             b'FAIL: bounded GUI scenario timed out after 5s (status 124).'),
            ('YTDLP', 'invalid-ext', [], 64, 'stderr',
             b'Invalid mock YouTube HLS source extension: invalid'),
            ('YTDLP', 'plan', ['--dump-single-json'], 23, 'stderr',
             b'Simulated yt-dlp planning failure.'),
            ('FFMPEG', 'injected', ['--fixture'], 29, 'stderr', b'Simulated FFmpeg remux failure.'),
            ('FFMPEG', 'relative', ['relative.mkv'], 64, 'stderr', b'Invalid FFmpeg mock output path: relative.mkv'),
            ('FFMPEG', 'parent', [str(self.tmp / 'absent/out.mkv')], 64, 'stderr',
             b'FFmpeg mock output directory is absent: ' + os.fsencode(self.tmp / 'absent')),
        )
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        os.close(reader)
        with open('/dev/full', 'wb', buffering=0) as full:
            for tool, case, args, expected, stream, message in cases:
                command = commands[tool]
                cookie.chmod(0o644 if case == 'mode' else 0o600)
                env = dict(PATH=os.defpath, LC_ALL='C.UTF-8' if stream == 'stdout' else 'C',
                           MOCK_ARIA2_ARG_LOG=str(self.tmp / 'args'))
                if case == 'injected':
                    env[f'MOCK_{tool}_EXIT_STATUS'] = str(expected)
                elif case == 'malformed':
                    env.update(MOCK_ARIA2_EXIT_STATUS=str(expected),
                               MOCK_ARIA2_INVALID_UTF8_DIAGNOSTIC='1')
                elif tool == 'GUI_TIMEOUT':
                    env.update(MOCK_GUI_REAL='/bin/bash', MOCK_GUI_SCENARIO_TIMEOUT_SECONDS='5')
                elif tool == 'YTDLP':
                    env.update(YTDLP_NO_PLUGINS='1', MOCK_OUTPUT_DIR=str(self.output),
                               MOCK_ARG_LOG=str(self.tmp / 'post.args'),
                               MOCK_POST_CALL_LOG=str(self.tmp / 'post.calls'),
                               MOCK_PLAN_ARG_LOG=str(self.tmp / 'plan.args'),
                               MOCK_PLAN_CALL_LOG=str(self.tmp / 'plan.calls'))
                    if case == 'invalid-ext':
                        env['MOCK_YOUTUBE_HLS_SOURCE_EXT'] = 'invalid'
                    else:
                        env['MOCK_PLAN_EXIT_STATUS'] = '23'
                nominal = None
                for sink, handle in (('normal', subprocess.PIPE), ('full', full), ('broken', writer)):
                    with self.subTest(tool=tool, case=case, sink=sink), tempfile.TemporaryFile(dir=self.tmp) as trace:
                        if case in ('pin', 'record'):
                            identity = self.tmp / f'{case}-{sink}'
                            held = identity.with_suffix('.aria2.input')
                            plan.write_bytes(b'')
                            if case == 'pin':
                                held.write_bytes(b'existing')
                            else:
                                identity.mkdir()
                            env.update(MOCK_ARIA2_REPLACEMENT_IDENTITIES=str(identity),
                                       MOCK_REPLACE_ARIA2_INPUT_BEFORE_EXIT='1')
                        out = handle if stream == 'stdout' else subprocess.PIPE
                        err = handle if stream == 'stderr' else subprocess.PIPE
                        # The same diagnostic branch must be reached even when its output cannot be observed.
                        env['BASH_XTRACEFD'] = str(trace.fileno())
                        result = subprocess.run([command[0], '-x', *command[1:], *args], env=env, cwd=self.tmp,
                                                timeout=5, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                                pass_fds=(trace.fileno(),), check=False)
                        trace.seek(0)
                        reached = [line.lstrip(b'+') for line in trace if line.lstrip(b'+').startswith(b' printf ')]
                        self.assertTrue(reached, 'tool mock did not attempt to report its refusal')
                        # Only the record case includes a runtime inode in the preceding printf.
                        compared = reached[-1:] if case == 'record' else reached
                        self.assertEqual(result.returncode, expected)
                        intact = result.stderr if stream == 'stdout' else result.stdout
                        self.assertFalse(message in intact,
                                         'tool mock leaked its refusal to the other stream')
                        if case in ('pin', 'record'):
                            # Replacement is refused after the first progress record and before completion.
                            self.assertEqual(result.stdout, b'\r[#a1b2c3 4.0MiB/10.0MiB(40%) CN:8 DL:1.00MiB ETA:6s]\r')
                        elif stream == 'stderr' or sink == 'normal':
                            # Only a failed stdout probe may produce extra shell errors on stderr.
                            self.assertTrue(intact == b'',
                                            'tool mock reported data on the wrong stream')
                        if case == 'pin':
                            self.assertEqual((plan.read_bytes(), held.read_bytes()), (b'', b'existing'))
                        elif case == 'record':
                            self.assertTrue(plan.samefile(held))
                            self.assertEqual(plan.read_bytes(), b'foreign aria2 input replacement\n')
                        if tool == 'FFMPEG':
                            # An unreadable directory or a dangling link cannot prove absence.
                            self.assertFalse({'relative.mkv', 'absent'} &
                                             {entry.name for entry in self.tmp.iterdir()})
                        if sink == 'normal':
                            self.assertTrue(getattr(result, stream) == message + b'\n',
                                            'tool mock did not report the expected refusal')
                            nominal = compared
                        else:
                            self.assertTrue(nominal is not None and compared == nominal,
                                            'tool mock took a different diagnostic path')

    def test_mock_aria2_timeout_preserves_its_status_when_stderr_fails(self):
        plan = self.tmp / 'aria2.input'
        plan.write_bytes(b'')
        cookies = self.tmp / 'cookies.txt'
        cookies.write_bytes(b'')
        cookies.chmod(0o600)
        args = (f'--input-file={plan}', f'--dir={self.output}', f'--load-cookies={cookies}')
        self.check_mock_marker_timeouts('ARIA2', (('aria2 progress', args, b'\r[#a1b2c3 ', '.progress-ready'),))

    def check_mock_marker_timeouts(self, heredoc, branches):
        bash, option, script, name = self.mock_downloader_command(heredoc)
        # Advance only the marker poll. Each visit to the generated program's wait loop is recorded.
        clock = 'sleep() { [[ $# == 1 && $1 == 0.1 ]] || return 88; printf . >>"$POLL_LOG"; }\n'
        command = [bash, option, clock + script, name]
        with open('/dev/full', 'wb', buffering=0) as full:
            read_fd, write_fd = os.pipe()
            with os.fdopen(read_fd, 'rb', buffering=0) as reader, os.fdopen(write_fd, 'wb', buffering=0) as writer:
                reader.close()
                for label, args, prefix, suffix in branches:
                    for sink, stderr in (('normal', subprocess.PIPE), ('full', full), ('closed-pipe', writer)):
                        with self.subTest(label=label, sink=sink):
                            case = self.tmp / (label + '-' + sink)
                            case.mkdir()
                            capture = case / 'capture'
                            polls = case / 'polls'
                            env = dict(PATH=os.defpath, LC_ALL='C', YTDLP_NO_PLUGINS='1', TMPDIR=str(case),
                                       MOCK_OUTPUT_DIR=str(case), MOCK_PROGRESS_CAPTURE=str(capture),
                                       MOCK_PLAN_ARG_LOG=str(case / 'plan-args'), MOCK_PLAN_CALL_LOG=str(case / 'plan-calls'),
                                       MOCK_ARG_LOG=str(case / 'args'), MOCK_POST_CALL_LOG=str(case / 'calls'), POLL_LOG=str(polls))
                            if heredoc == 'ARIA2':
                                env.update(MOCK_ARIA_ONLY='1', MOCK_ARIA2_ARG_LOG=str(case / 'aria2-args'))
                            result = subprocess.run([*command, *args], env=env, cwd=case, stdin=subprocess.DEVNULL,
                                                    stdout=subprocess.PIPE, stderr=stderr, timeout=5)
                            self.assertEqual(polls.read_bytes(), b'.' * 100)
                            self.assertTrue(result.stdout.startswith(prefix))
                            if label == 'initial progress':
                                self.assertNotIn(b'YTDLP_POSTPROCESS|', result.stdout)
                            self.assertEqual(result.returncode, 66)
                            if sink == 'normal':
                                diagnostic = f'Timed out waiting for {label} marker: '.encode('ascii')
                                self.assertEqual(result.stderr, diagnostic + os.fsencode(str(capture) + suffix) + b'\n')

    def test_mock_plan_keeps_literal_dollars_in_the_output_directory(self):
        command = self.mock_downloader_command('YTDLP')
        escaped_dollar = '%(id&$|$)s'
        names = (
            ('plain %', 'plain %%'), ('$VAR', escaped_dollar + 'VAR'),
            ('%$VAR$', '%%' + escaped_dollar + 'VAR' + escaped_dollar),
            ('literal %(id&$|$)s', 'literal %%(id&' + escaped_dollar + '|' + escaped_dollar + ')s'),
            ('"été"', '"été"'), (r'back\tslash', r'back\tslash'), ('tab\tinside', 'tab\tinside'),
            (os.fsdecode(b'byte-\xff'), os.fsdecode(b'byte-\xff')),
        )
        for index, (name, escaped_name) in enumerate(names):
            with self.subTest(name=name):
                output = self.base / name
                output.mkdir()
                receipt = self.base / f'plan-{index}.calls'
                capture = self.base / f'plan-{index}.nul'
                template = str(self.base / escaped_name / '%(title)s.%(ext)s')
                args = ['--ignore-config', '--output', template, '--dump-single-json']
                result = subprocess.run(
                    [*command, *args], cwd=self.checkout,
                    env=dict(PATH=os.defpath, HOME=str(self.home), LC_ALL='C',
                             YTDLP_NO_PLUGINS='1', VAR='must-not-expand',
                             MOCK_OUTPUT_DIR=str(self.output), MOCK_PLAN_ARG_LOG=str(capture),
                             MOCK_PLAN_CALL_LOG=str(receipt), MOCK_ARG_LOG=str(self.base / 'unused.nul'),
                             MOCK_POST_CALL_LOG=str(self.base / 'unused.calls')),
                    capture_output=True, timeout=5, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b'')
                self.assertEqual(receipt.read_bytes(), b'call\n')
                self.assertEqual(capture.read_bytes(), b''.join(os.fsencode(arg) + b'\0' for arg in args))
                self.assertEqual(json.loads(result.stdout)['requested_downloads'][0]['filename'],
                                 str(output / 'Mock media [abc123].webm'))

    def test_mock_post_records_the_exact_argument_count(self):
        command = self.mock_downloader_command('YTDLP')
        for index, (args, expected) in enumerate((([], b''), ([''], b'\0'), (['', 'a', ''], b'\0a\0\0'))):
            with self.subTest(args=args):
                capture = self.base / f'post-{index}.nul'
                receipt = self.base / f'post-{index}.calls'
                capture.write_bytes(b'old\0')
                env = dict(PATH=os.defpath, LC_ALL='C', YTDLP_NO_PLUGINS='1',
                           MOCK_OUTPUT_DIR=str(self.output), MOCK_ARG_LOG=str(capture),
                           MOCK_POST_CALL_LOG=str(receipt), MOCK_PLAN_ARG_LOG=str(self.base / 'unused.nul'),
                           MOCK_PLAN_CALL_LOG=str(self.base / 'unused.calls'), MOCK_YOUTUBE_HLS_SOURCE_EXT='invalid')
                result = subprocess.run([*command, *args], env=env, cwd=self.checkout, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 64, result.stderr)
                self.assertEqual(result.stderr, b'Invalid mock YouTube HLS source extension: invalid\n')
                self.assertEqual(receipt.read_bytes(), b'call\n')
                self.assertEqual(capture.read_bytes(), expected)

    def test_mock_post_writes_the_transaction_only_for_the_hls_cli_logs(self):
        command = self.mock_downloader_command('YTDLP')
        plan = self.tmp / 'transfer-plan.json'
        plan.write_bytes(b'{}')
        inherited = self.sentinel.read_bytes()
        calls = self.base / 'post.calls'
        private = self.base / 'post.calls.hls-cli'
        private.mkdir(mode=0o700)
        transaction = private / 'transactions.nul'
        args = ['--load-info-json', str(plan)]
        private_receipt = os.fsencode(self.tmp) + b'\0'
        for capture, ambient, expected in ((self.base / 'ordinary.nul', True, b''),
                                           (private / 'arguments.nul', True, private_receipt),
                                           (private / 'arguments.nul', False, private_receipt)):
            with self.subTest(dedicated=capture.parent == private, ambient=ambient):
                self.sentinel.write_bytes(inherited)
                transaction.write_bytes(b'')
                calls.write_bytes(b'')
                env = dict(PATH=os.defpath, LC_ALL='C', YTDLP_NO_PLUGINS='1', TMPDIR=str(self.tmp),
                           MOCK_OUTPUT_DIR=str(self.output), MOCK_ARG_LOG=str(capture),
                           MOCK_POST_CALL_LOG=str(calls), MOCK_PLAN_ARG_LOG=str(self.base / 'plan.nul'),
                           MOCK_PLAN_CALL_LOG=str(self.base / 'plan.calls'))
                if ambient:
                    env['MOCK_YTDLP_TRANSACTION_LOG'] = str(self.sentinel)
                result = subprocess.run([*command, *args], env=env, cwd=self.checkout, capture_output=True, timeout=5)
                self.assertEqual((result.returncode, result.stderr), (0, b''))
                self.assertEqual(calls.read_bytes(), b'call\n')
                self.assertEqual(capture.read_bytes(), b'--load-info-json\0' + os.fsencode(plan) + b'\0')
                self.assertEqual(self.sentinel.read_bytes(), inherited)
                self.assertEqual(transaction.read_bytes(), expected)

    def test_mock_ffprobe_binds_sections_to_the_probe_option(self):
        factory = (SOURCE_ROOT / 'tests/lib/mock-fixtures.sh').read_text(encoding='utf-8')
        marker = "<<'EOF_FFPROBE'\n"
        self.assertEqual(factory.count(marker), 1)
        body, end, _ = factory.split(marker, 1)[1].partition('\nEOF_FFPROBE\n')
        self.assertTrue(end)
        summary = 'format=start_time,duration:stream=codec_type:stream_disposition=attached_pic'
        packet = 'packet=pts_time,dts_time,duration_time'
        plain_duration = 'default=noprint_wrappers=1:nokey=1'
        intervals = ['-read_intervals', '11.000000%9223372036854']
        packets = ['-show_packets', '-show_entries', packet, '-of', 'json']
        summary_args = ['-show_entries', summary, '-of', 'json']
        timing = {'start_time': '0.000000', 'duration': '120.000000'}
        streams = [{'codec_type': kind, 'disposition': {'attached_pic': 0}} for kind in ('video', 'audio')]
        summary_data = {'streams': streams, 'format': timing}
        video_data = {'packets': [{'pts_time': '12.5', 'dts_time': '12.5', 'duration_time': '0.500000'}]}
        audio_data = {'packets': [{'pts_time': '14.5', 'dts_time': '14.5', 'duration_time': '0.500000'}]}
        valid = (
            (['-v', 'error', *summary_args], summary_data, True),
            (['-of', 'json', '-show_entries', summary, '-loglevel', 'warning'], summary_data, True),
            (['-show_entries', 'format=duration', '-of', plain_duration], b'120.000000\n', True),
            (['-select_streams', 'v:0', '-show_entries', 'stream=index', '-of', 'csv=p=0'], b'0\n', True),
            (['-show_entries', 'format=start_time,duration', '-of', 'json'], {'format': timing}, False),
            ([*intervals, '-select_streams', 'V:0', *packets], video_data, False),
            (['-read_intervals', '11%9223372036854', '-select_streams', 'a:0', *packets], audio_data, False),
        )
        invalid = (
            (['-v', *summary_args], 1, 'Invalid FFprobe log level in mock probe.'),
            (['-select_streams', *summary_args], 64, 'Expected one supported FFprobe stream selector.'),
            (['-show_entries', summary, '-of', 'csv'], 64, 'Expected JSON output for the mock FFprobe section request.'),
            (['-show_entries', summary, '-show_entries', 'format=duration'], 64, 'Expected one nonempty FFprobe section request.'),
            (['-read_intervals', '-show_entries', *summary_args], 64, 'Expected one decimal FFprobe interval with an explicit end past EOF.'),
            ([*intervals, *summary_args], 64, 'Unexpected packet or stream restriction in mock FFprobe request.'),
            (['-show_entries', 'format=duration', '-of', 'json'], 64, 'Expected plain duration output for the mock FFprobe request.'),
            (['-read_intervals', 'pas-un-temps', '-select_streams', 'V:0', *packets], 64, 'Expected one decimal FFprobe interval with an explicit end past EOF.'),
            (['-read_intervals', '11%+1', '-select_streams', 'V:0', *packets], 64, 'Expected one decimal FFprobe interval with an explicit end past EOF.'),
            (['-read_intervals', '11%', '-select_streams', 'V:0', *packets], 64, 'Expected one decimal FFprobe interval with an explicit end past EOF.'),
            ([*intervals, '-select_streams', '-show_entries', *packets], 64, 'Expected one supported FFprobe stream selector.'),
            ([*intervals, '-select_streams', 'v:0', *packets], 64, 'Expected packets from one selected media stream to EOF.'),
            (['-select_streams', 'a:0', *packets], 64, 'Expected packets from one selected media stream to EOF.'),
            ([*intervals, '-select_streams', 'V:0', *packets[1:]], 64, 'Expected packets from one selected media stream to EOF.'),
            (['-show_entries', 'other=field', '-of', 'json'], 64, 'Unsupported mock FFprobe section request.'),
            (['-of', '', *summary_args], 64, 'Expected one nonempty FFprobe output format.'),
            ([*summary_args, '-of', 'json'], 64, 'Expected one nonempty FFprobe output format.'),
            (['-show_entries', summary, '-select_streams'], 64, 'Incomplete mock FFprobe request.'),
        )
        media = self.base / 'control.wav'
        media.write_bytes(b'owned media probe fixture')
        backup = self.base / 'control.wav.before-swap'
        clean = {k: v for k, v in self.environment.items()
                 if k != 'MOCK_ARG_LOG' and not k.startswith(('MOCK_FFPROBE_', 'MOCK_NETWORK_'))}
        settings = dict(clean, MOCK_FFPROBE_VIDEO_TAIL_PTS='12.5', MOCK_FFPROBE_AUDIO_TAIL_PTS='14.5')
        for i, (options, expected, captured) in enumerate(valid):
            with self.subTest(valid=options):
                capture = self.base / f'valid-{i}.nul'
                args = [*options, str(media)]
                result = subprocess.run(
                    ['bash', '-c', body, 'mock-ffprobe', *args], cwd=self.checkout,
                    env=dict(settings, MOCK_FFPROBE_ARG_LOG=str(capture)), capture_output=True, timeout=5,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b'')
                if isinstance(expected, bytes):
                    self.assertEqual(result.stdout, expected)
                else:
                    # Python equates the JSON boolean false and the integer 0.
                    self.assertEqual(
                        json.dumps(json.loads(result.stdout), sort_keys=True),
                        json.dumps(expected, sort_keys=True),
                    )
                if captured:
                    self.assertEqual(capture.read_bytes(), b''.join(os.fsencode(arg) + b'\0' for arg in args))
                else:
                    self.assertFalse(os.path.lexists(capture))
        for i, (options, code, message) in enumerate(invalid):
            with self.subTest(invalid=options):
                capture = self.base / f'refused-{i}.nul'
                mutation = self.base / f'mutation-{i}'
                result = subprocess.run(
                    ['bash', '-c', body, 'mock-ffprobe', str(media), *options], cwd=self.checkout,
                    env=dict(settings, MOCK_FFPROBE_ARG_LOG=str(capture), MOCK_NETWORK_REPLACE_AT_PROBE='1',
                             MOCK_NETWORK_MUTATION_MARKER=str(mutation)), capture_output=True, timeout=5,
                )
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(result.stderr, (message + '\n').encode('ascii'))
                self.assertEqual(result.stdout, b'')
                self.assertFalse(os.path.lexists(capture))
                self.assertFalse(os.path.lexists(mutation))
                self.assertFalse(os.path.lexists(backup))
                self.assertEqual(media.read_bytes(), b'owned media probe fixture')

        command = ['bash', '-c', body, 'mock-ffprobe']
        for selector, pts, override in (('V:0', '12.5', 'MOCK_FFPROBE_VIDEO_TAIL_DTS'),
                                        ('a:0', '14.5', 'MOCK_FFPROBE_AUDIO_TAIL_DTS')):
            for specific, expected_dts in (('', '10.25'), ('11.75', '11.75')):
                with self.subTest(selector=selector, specific=specific):
                    result = subprocess.run(
                        [*command, *intervals, '-select_streams', selector, *packets, str(media)],
                        cwd=self.checkout, capture_output=True, timeout=5, check=False,
                        env=dict(settings, MOCK_FFPROBE_TAIL_DTS='10.25', **{override: specific}),
                    )
                    self.assertEqual((result.returncode, result.stderr), (0, b''))
                    self.assertEqual(json.loads(result.stdout), {'packets': [
                        {'pts_time': pts, 'dts_time': expected_dts, 'duration_time': '0.500000'},
                    ]})
        for option, status in (('-version', 0), ('--version', 64), ('-VERSION', 64)):
            with self.subTest(version=option):
                result = subprocess.run([*command, option], cwd=self.checkout,
                                        env=dict(clean, BASHOPTS='nocasematch'), capture_output=True, timeout=5)
                self.assertEqual(result.returncode, status, result.stderr)
                if status:
                    self.assertEqual(result.stdout, b'')
                    self.assertEqual(result.stderr, b'Unsupported option in mock FFprobe request.\n')
                else:
                    self.assertTrue(result.stdout.startswith(b'ffprobe '))
                    self.assertEqual(result.stderr, b'')

        with open('/dev/full', 'wb') as failed_diagnostic:
            for options, status in (([], 64), ([*summary_args, str(media)], 124)):
                with self.subTest(unwritable_stderr=status):
                    result = subprocess.run([*command, *options], cwd=self.checkout,
                                            env=dict(clean, MOCK_FFPROBE_EXIT_STATUS='124'),
                                            stdout=subprocess.PIPE, stderr=failed_diagnostic, timeout=5)
                    self.assertEqual(result.returncode, status)
                    self.assertEqual(result.stdout, b'')

        for setting, selector, expected in (
            ('MOCK_FFPROBE_COVER_ART_ONLY', 'a:0', audio_data),
            ('MOCK_FFPROBE_COVER_ART_ONLY', 'V:0', {'packets': []}),
            ('MOCK_FFPROBE_MISSING_AUDIO', 'a:0', {'packets': []}),
            ('MOCK_FFPROBE_EMPTY', 'V:0', {'packets': []}),
        ):
            with self.subTest(packet_fixture=setting, selector=selector):
                result = subprocess.run([*command, *intervals, '-select_streams', selector, *packets, str(media)],
                                        cwd=self.checkout, env={**settings, setting: '1'},
                                        capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b'')
                self.assertTrue(result.stdout, 'FFprobe returned no JSON packet document')
                self.assertEqual(json.loads(result.stdout), expected)

    def test_mock_ytdlp_assertions_use_effective_options(self):
        merge = b'--merge-output-format'
        report = b'post_process:progress'
        purl = b':(?P<meta_purl>)'
        comment = b':(?P<meta_comment>)'
        own = b'deno:/fixture/one\xff'
        source = b'/fixture/100%%/\nfile'
        cases = (
            (merge, b'mkv', 1, [merge, b'mkv'], 0),
            (merge, b'mkv', 1, [b'--', merge, b'mkv'], 1),
            (merge, b'mkv', 1, [merge, b'mkv', merge + b'=webm'], 1),
            (merge, b'mkv', 1, [merge, b'mkv', b'--', merge + b'=webm'], 0),
            (merge, b'mkv', 1, [b'--cookies', merge, b'mkv'], 1),
            (merge, b'mkv', 1, [b'--print-to-file', b'fmt', merge, b'mkv'], 1),
            (merge, b'mkv', 1, [merge, b'mkv', b'--print-to-file', b'fmt'], 2),
            (merge, b'mkv', 1, [b'--unmodelled-fixture-option', merge, b'mkv'], 2),
            (b'--format', b'best', 1, [b'--format=worst', b'-fbest'], 0),
            (b'--format', b'best', 1, [b'-fbest', b'--all-formats'], 1),
            (b'--cookies-from-browser', b'firefox', 1,
             [b'--cookies-from-browser=firefox', b'--no-cookies-from-browser'], 1),
            (b'--js-runtimes', own, 1, [b'--js-runtimes', own, b'--js-runtimes=node:other'], 0),
            (b'--js-runtimes', own, 1, [b'--js-runtimes', own, b'--no-js-runtimes'], 1),
            (b'--js-runtimes', own, 1, [b'--js-runtimes', own, b'--js-runtimes=deno:other'], 1),
            (b'--output', source, 1, [b'-o', source, b'--output=subtitle:unrelated'], 0),
            (b'--output', source, 1, [b'-o', source, b'-oother'], 1),
            (b'--extractor-args', b'youtube:player_client=web_safari', 1,
             [b'--extractor-args=youtube:other=keep;PLAYER-CLIENT=web_safari', b'--extractor-args=x:other=val'], 0),
            (b'--extractor-args', b'youtube:player_client=web_safari', 1,
             [b'--extractor-args=youtube:player_client=web_safari', b'--extractor-args=youtube:other=changed'], 1),
            (b'--downloader', b'dash,m3u8:native', 1,
             [b'--downloader=dash:native', b'--external-downloader=M3U8:native', b'--downloader=ftp:other'], 0),
            (b'--downloader', b'dash,m3u8:native', 1,
             [b'--downloader=dash,m3u8:native', b'--external-downloader=dash:other'], 1),
            (b'--print', report, 2, [b'-Obefore_dl:first', b'--print', report, b'--print=after_move:other'], 0),
            (b'--print', report, 2, [b'-Obefore_dl:first', b'--', b'--print', report], 1),
            (b'--parse-metadata', comment, 2,
             [b'--parse-metadata', purl, b'--parse-metadata', comment, b'--parse-metadata', b':(?P<meta_album>)'], 0),
            (b'--parse-metadata', comment, 2, [b'--parse-metadata', purl, b'--', b'--parse-metadata', comment], 1),
            (b'--parse-metadata', comment, 2,
             [b'--parse-metadata', purl, b'--parse-metadata', comment, b'--parse-metadata', b'title:(?P<meta_comment>.+)'], 1),
            (b'--parse-metadata', purl, 1,
             [b'--parse-metadata', purl, b'--parse-metadata', comment, b'--parse-metadata', b'title:(?P<meta_comment>.+)'], 0),
            (b'--parse-metadata', comment, 2,
             [b'--parse-metadata', purl, b'--parse-metadata', comment, b'--replace-in-metadata', b'meta_album,meta_comment', b'^$', b'fixture'], 1),
            (b'--parse-metadata', comment, 2,
             [b'--replace-in-metadata', b'before_dl:meta_comment', b'^$', b'fixture', b'--parse-metadata', purl, b'--parse-metadata', comment], 1),
            (b'--parse-metadata', comment, 2,
             [b'--replace-in-metadata', b'meta_comment', b'^$', b'fixture', b'--parse-metadata', purl, b'--parse-metadata', comment], 0),
            (b'--parse-metadata', purl, 1,
             [b'--parse-metadata', purl, b'--replace-in-metadata', b'meta_purl', b'.+', b'unused'], 0),
            (b'--parse-metadata', purl, 1,
             [b'--parse-metadata', purl, b'--parse-metadata', b'title:%(meta_purl)s'], 1),
            (b'--parse-metadata', purl, 1,
             [b'--parse-metadata', purl, b'--parse-metadata', b'title:meta_album'], 0),
            (b'--parse-metadata', comment, 2,
             [b'--parse-metadata', purl, b'--parse-metadata', comment, b'--parse-metadata', b'title:(?P<meta_album>.+)(?P<meta_comment>.*)'], 2),
            (b'--parse-metadata', purl, 1,
             [b'--replace-in-metadata', b'meta_album', b'[', b'fixture', b'--parse-metadata', purl, b'--parse-metadata', comment], 2),
            (b'--parse-metadata', comment, 2,
             [b'--parse-metadata', b'malformed', b'--parse-metadata', comment], 2),
            (b'--parse-metadata', purl, 1,
             [b'--replace-in-metadata', b'meta_album', b'x', rb'\9', b'--parse-metadata', purl, b'--parse-metadata', comment], 2),
            (b'--print', report, 1, [b'--replace-in-metadata', b'id', b'--print', report], 1),
        )
        script = r'''
set -euo pipefail
source "$SOURCE_ROOT/tests/lib/assert.sh"
source "$SOURCE_ROOT/tests/lib/mock-common.sh"
option=$1 expected=$2 rank=$3
shift 3
arguments=("$@")
assert_ytdlp_option_value arguments "$option" "$expected" assertion "$rank"
'''
        for locale in ('C', 'C.UTF-8'):
            for option, expected, rank, args, wanted in cases:
                with self.subTest(locale=locale, option=option, argv=args):
                    result = subprocess.run(
                        ['bash', '-c', script, 'options', option, expected, str(rank), *args],
                        cwd=self.checkout, env=dict(self.environment, LC_ALL=locale),
                        capture_output=True, timeout=5, check=False,
                    )
                    self.assertEqual(result.returncode, wanted, result.stderr)
                    self.assertEqual(result.stdout, b'')
                    if wanted == 1:
                        self.assertEqual(result.stderr, b'FAIL: assertion: effective yt-dlp ' + option + b' differs or is missing\n')
                    elif wanted == 2:
                        self.assertEqual(result.stderr, b'TEST ERROR: assertion: unable to interpret captured yt-dlp arguments\n')
                    else:
                        self.assertEqual(result.stderr, b'')

    def test_mock_array_assertions_compare_literal_argv_bytes(self):
        script = r"""
set -eu
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-common.sh"
shopt "$1" nocasematch
name=$2 needle=$3 value=$4 occurrence=$5
shift 5
arguments=("$@")
multibyte=$'\xc3\xa9'
(( ${#multibyte} == 1 )) || exit 91
trap 'if shopt -q nocasematch; then mode=on; else mode=off; fi; printf "%s|%s\n" "$mode" "$LC_ALL"' EXIT
if [[ $name == assert_option_value ]]; then
    "$name" arguments "$needle" "$value" probe "$occurrence"
else
    "$name" arguments "$needle" probe
fi
"""
        samples = (
            (b'--flag', [b'--Flag']), (b'--Flag', [b'--Flag']),
            (b'A', [b'aa', b'Ab']), (b'a', [b'Ab']), (b'*', [b'x']),
            (b'*', [b'*literal']), (b'', []), (b'', [b'']),
            (b'line\n', [b'line\nnext']), (b'\xc3', [b'\xc3\xa9']),
            (bytes(range(1, 256)), [bytes(range(1, 256))]),
        )
        option_cases = (
            (b'--flag', b'v', 1, [b'--Flag', b'v']),
            (b'--flag', b'v', 2, [b'--Flag', b'wrong', b'--flag', b'first', b'--flag', b'v']),
            (b'--flag', b'', 1, [b'--flag', b'']), (b'--flag', b'a', 1, [b'--flag', b'A']),
            (b'-*', b'v', 1, [b'-x', b'v']), (b'-*', b'v', 1, [b'-*', b'v']),
            (b'--flag', b'v', 1, [b'--flag']), (b'--flag', b'v', 1, []),
        )
        cases = []
        for name in ('assert_array_contains', 'assert_array_not_contains', 'assert_array_contains_prefix'):
            for needle, argv in samples:
                if name == 'assert_array_contains':
                    reason = b'' if needle in argv else b'missing array element:'
                elif name == 'assert_array_not_contains':
                    reason = b'unexpected array element:' if needle in argv else b''
                else:
                    reason = b'' if any(v.startswith(needle) for v in argv) else b'missing array element with prefix:'
                cases.append((name, needle, b'', 1, argv, reason))
        for needle, expected, rank, argv in option_cases:
            indexes = [i for i, v in enumerate(argv) if v == needle]
            if len(indexes) < rank:
                reason = b'was not found'
            elif indexes[rank - 1] + 1 == len(argv):
                reason = b'has no following value'
            elif expected != argv[indexes[rank - 1] + 1]:
                reason = b'Expected:'
            else:
                reason = b''
            cases.append(('assert_option_value', needle, expected, rank, argv, reason))
        for setting in ('-s', '-u'):
            for name, needle, value, rank, argv, reason in cases:
                with self.subTest(setting=setting, name=name, needle=needle, rank=rank, argv=argv):
                    result = subprocess.run(
                        ['bash', '-c', script, 'argv-test', setting, name, needle, value, str(rank), *argv],
                        cwd=self.checkout, env=dict(self.environment, LC_ALL='C.UTF-8'),
                        capture_output=True, timeout=15, check=False,
                    )
                    self.assertEqual(result.stdout, (b'on' if setting == '-s' else b'off') + b'|C.UTF-8\n')
                    self.assertEqual(result.returncode, int(bool(reason)), result.stderr)
                    if reason:
                        self.assertIn(b'FAIL: probe', result.stderr)
                        self.assertIn(reason, result.stderr)
                    else:
                        self.assertEqual(result.stderr, b'')

    def test_mock_http_guard_checks_each_argument_without_echoing_it(self):
        """Check argument boundaries, raw bytes and the complete refusal diagnostic."""
        body = r"""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-common.sh"
declare -a captured=()
read_arguments "${CAPTURE}" captured
assert_no_http_url_in_argv "${captured[@]}"
printf 'accepted %s\n' "$LC_ALL"
"""
        capture = self.base / 'http-arguments'
        refusal = b'FAIL: HTTP(S) URL in private transfer arguments.\n'
        for label, records, diagnostic in (
            ('separate', b'http\0s://\0\0--http-proxy=none\0', b''),
            ('lowercase', b'https://private.invalid/\0', refusal),
            ('uppercase', b'--url=HTTP://private.invalid/\0', refusal),
            ('mixed', b'\0line\n\xffhTtPs://private.invalid/\0', refusal),
        ):
            with self.subTest(case=label):
                capture.write_bytes(records)
                result = self.shell(
                    body, env={'CAPTURE': str(capture), 'LC_ALL': 'C.UTF-8'}, text=False,
                )
                self.assertEqual(result.returncode, 1 if diagnostic else 0)
                self.assertEqual(result.stdout, b'' if diagnostic else b'accepted C.UTF-8\n')
                self.assertEqual(result.stderr, diagnostic)

    def test_network_cleanup_needs_complete_records_and_absent_names(self):
        script = """
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-engine.sh"
assert_mock_network_records "${SCENARIO}" "${PHASES}"
printf 'checked\\n'
"""
        log = self.base / 'phases'
        metadata = self.base / '.yt-dlp-aria2.ABCDef12'
        entries = [metadata / item for item in
                   ('cookies.txt', 'plan.json', 'cookies.txt', 'transfer-plan.json')]
        complete = b''.join(os.fsencode(item) + b'\n' for item in entries)
        # HLS reads the replay plan once without FFmpeg and once for processing.
        isolated = complete + b''.join(complete.splitlines(True)[2:])
        workspace_path = self.base / '.media-work.12345678'
        workspace = os.fsencode(workspace_path) + b'\n'
        paths = self.base / 'phases.paths'
        work = self.base / 'phases.workspaces'
        for scenario, data, spaces, status, reason in (
            ('plan', None, None, 0, b''),
            ('plan', None, b'', 1, b'path records differ'),
            ('aria2', b''.join(complete.splitlines(True)[:2]), workspace, 0, b''),
            ('aria2', b''.join(complete.splitlines(True)[:2]), b'', 1, b'path records differ'),
            ('native', complete, None, 2, b'evidence unavailable'),
            ('native', complete, workspace, 1, b'path records differ'),
            ('native', None, workspace * 2, 2, b'evidence unavailable'),
            ('native', b'', workspace * 2, 1, b'path records differ'),
            ('native', complete[:-1], workspace * 2, 1, b'path records differ'),
            ('native-hls', isolated, workspace * 2, 1, b'path records differ'),
            ('native-hls', complete, workspace * 3, 1, b'path records differ'),
            ('native-hls', isolated, workspace * 3, 0, b''),
            ('native-dash', complete, workspace * 2, 0, b''),
            ('native', complete, workspace * 2, 1, b'retained private metadata'),
            ('native-hls', isolated, workspace * 3, 1, b'retained private metadata'),
        ):
            with self.subTest(scenario=scenario, status=status, paths=data, workspaces=spaces):
                workspace_path.unlink(missing_ok=True)
                metadata.unlink(missing_ok=True)
                work.unlink(missing_ok=True)
                paths.unlink(missing_ok=True)
                if data is not None:
                    paths.write_bytes(data)
                if spaces is not None:
                    work.write_bytes(spaces)
                if reason == b'retained private metadata':
                    survivor = metadata if scenario == 'native' else workspace_path
                    survivor.symlink_to(self.base / 'missing')
                    self.assertTrue(survivor.is_symlink())
                    self.assertFalse(survivor.exists())
                result = self.shell(
                    script, env={'SCENARIO': scenario, 'PHASES': str(log)}, text=False,
                )
                self.assertEqual(result.returncode, status)
                self.assertEqual(result.stdout, b'' if status else b'checked\n')
                if status:
                    prefix = b'TEST ERROR: ' if status == 2 else b'FAIL: '
                    suffix = b' (status 2)' if status == 2 else b''
                    if reason == b'retained private metadata':
                        suffix = b' or workspace'
                    self.assertEqual(
                        result.stderr,
                        prefix + b'Network ' + scenario.encode('ascii') + b' ' + reason + suffix + b'.\n',
                    )
                else:
                    self.assertEqual(result.stderr, b'')

    def test_mock_hls_remux_uses_the_effective_output_codec(self):
        script = """
set -eu
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-engine.sh"
arguments=("$@")
assert_youtube_hls_remux_input arguments /input.mkv probe
"""
        source = ['-i', '/input.mkv', '-map', '0']
        cases = (
            (source + ['-c', 'copy'], True),
            (['-c', 'h264'] + source + ['-c', 'copy'], True),
            (source + ['-c', 'aac', '-c', 'copy'], True),
            (source + ['-c', 'copy', '-c', 'aac'], False),
            (['-c', 'copy'] + source, False),
            (source + ['-c', ''], False),
            (source + ['-loglevel', '-c'], False),
            (source, False),
        )
        for options, copies in cases:
            with self.subTest(options=options):
                result = subprocess.run(
                    ['bash', '-c', script, 'codec-test', *options, '/output.mkv'],
                    cwd=self.checkout, env=self.environment, capture_output=True, timeout=5,
                )
                self.assertEqual(result.returncode, 0 if copies else 1)
                self.assertEqual(result.stdout, b'')
                message = b'' if copies else b'FAIL: probe: FFmpeg output must use stream copy\n'
                self.assertEqual(result.stderr, message)

    def test_diagnostic_question_binds_both_messages_to_the_dialog_text(self):
        message = 'The completion dialog timed out.'
        notice = 'Select View log to inspect the sanitized diagnostic.'
        text = f'{message}\n\n{notice}'
        capture = self.base / 'question.bin'
        for fields, failure in (
            (('--icon=dialog-warning', f'--text={text}'), ''),
            ((f'--icon={message}', f'--text=Other.\n\n{notice}'), 'user-facing message'),
            ((f'--icon={notice}', f'--text={message}'), 'identifies the available diagnostic action'),
            ((f'--title={text}',), 'exactly one question text'),
            ((f'--text={text}', '--text=Other.'), 'exactly one question text'),
            ((f'--TEXT={text}',), 'exactly one question text'),
        ):
            with self.subTest(fields=fields):
                argv = ('--question', '--ok-label=View log', '--cancel-label=Close', *fields)
                capture.write_bytes(b''.join(arg.encode() + b'\0' for arg in argv))
                result = self.shell("""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-common.sh"
shopt -s nocasematch
assert_diagnostic_question "${CAPTURE}" "${MESSAGE}" probe
printf '%s\\n' accepted
""", env={'CAPTURE': str(capture), 'MESSAGE': message})
                self.assertEqual(result.returncode, int(bool(failure)), result.stderr)
                self.assertEqual(result.stdout, '' if failure else 'accepted\n')
                if failure:
                    self.assertIn(f'FAIL: probe {failure}', result.stderr)
                else:
                    self.assertEqual(result.stderr, '')

    def test_mock_profile_radiolist_requires_uppercase_selection_states(self):
        for setting in ('-s', '-u'):
            for idx, (first, second, publish, reason) in enumerate((
                ('FALSE', 'TRUE', True, ''), ('false', 'true', True, 'no radiolist rows'),
                ('FALSE', 'true', True, 'invalid radiolist selection state'),
                ('fAlSe', 'TRUE', True, 'exactly two radiolist rows'),
                ('FALSE', 'TRUE', False, 'Argument log is empty'),
            )):
                with self.subTest(setting=setting, first=first, second=second):
                    case = self.base / f'radiolist-{setting}-{idx}'
                    case.mkdir()
                    if not publish:
                        (case / 'list').write_bytes(b'FALSE\0Complete video (MKV)\0TRUE\0Audio track (native format)\0')
                    result = self.shell(r"""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-common.sh"
shopt "$SETTING" nocasematch
trap 'shopt -p nocasematch >"$TEST_ROOT/end-option" || :' EXIT
assert_status() {
    [[ $# -gt 6 && $1 == 73 && $3 == env ]] || exit 92
    if [[ $PUBLISH_LIST == true ]]; then
        printf '%s\0' "$FIRST" 'Complete video (MKV)' "$SECOND" 'Audio track (native format)' >"$LIST_ARGS_LOG"
    fi
    printf made >"$TEST_ROOT/fixture"
}
assert_array_not_contains() {
    [[ $# == 3 && $1 == profile_arguments ]] || exit 93
    printf reached >"$TEST_ROOT/radiolist-accepted"
    exit 77
}
assert_gui_profile_menu list-capture synthetic false menu "$TEST_ROOT" missing audio
""", env={'TEST_ROOT': str(case), 'XDG_CONFIG_HOME': str(case / 'config'),
          'OUTPUT_DIR': str(case / 'output'), 'GUI_UNDER_TEST': str(case / 'mock-gui'),
          'LIST_ARGS_LOG': str(case / 'list'), 'SETTING': setting, 'FIRST': first, 'SECOND': second,
          'PUBLISH_LIST': str(publish).lower()})
                    self.assertEqual((case / 'fixture').read_bytes(), b'made')
                    self.assertEqual((case / 'end-option').read_text(), f'shopt {setting} nocasematch\n')
                    self.assertEqual((case / 'radiolist-accepted').exists(), not reason)
                    self.assertEqual(result.returncode, 1 if reason else 77, result.stderr)
                    if reason:
                        self.assertIn(reason, result.stderr)
                    else:
                        self.assertEqual(result.stderr, '')

    def test_argument_capture_preserves_empty_and_multiline_arguments(self):
        content = b"\0two words\0line1\nline2\0\0"
        result = self.check_argument_capture(content)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, content)

    def test_argument_capture_refuses_unterminated_record(self):
        for content in (b"partial", b"valid\0partial"):
            with self.subTest(content=content):
                result = self.check_argument_capture(content)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(b"Incomplete argument log", result.stderr)
                self.assertEqual(result.stdout, b"")

    def test_directory_observation_requires_a_physical_empty_directory(self):
        empty = self.base / "empty"
        empty.mkdir()
        link = self.base / "alias"
        link.symlink_to(empty)
        for path, status, diagnostic in (
            (empty, 0, ""),
            (self.sentinel, 1, "expected a physical directory"),
            (link, 1, "expected a physical directory"),
            (self.foreign, 1, "unexpected path remains"),
        ):
            with self.subTest(path=path.name):
                result = self.shell("""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-common.sh"
assert_directory_empty "${TARGET}" probe
""", env={"TARGET": str(path)})
                self.assertEqual(result.returncode, status, result.stderr)
                if diagnostic:
                    self.assertIn(diagnostic, result.stderr)
                else:
                    self.assertEqual(result.stderr, "")
        self.assert_foreign_preserved()

    def broken_pipe_writer(self):
        """Keep only the write end so even the first write sees a lost reader."""
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        os.close(reader)
        return writer

    def test_signal_fixture_cleanup_survives_a_lost_diagnostic_reader(self):
        writer = self.broken_pipe_writer()
        for script, start, end, fault, message, setup in (
            ("run-all-signal", "remove_test_root", "main", 70,
             "Error: unable to confirm run-all signal fixture identity before removal.\n", r"""
TEST_ROOT_IDENTITY=original
exec 3>&1
_test_runner_log_state() {
    [[ $# == 2 && $1 == "$TEST_ROOT" && $2 == original ]] || return 96
    printf 'probe\n' >&3
    printf 'different\n'
}
trap cleanup EXIT
"""),
            ("progress-monitor", "poll_child_exit", "wait_for_text", 2,
             "TEST ERROR: progress monitor exited with status 17 during cleanup.\n", r"""
ACTIVE_WORKER=""
process_is_running() { return 1; }
wait() {
    local status=0
    [[ $# == 1 && $1 == "$ACTIVE_MONITOR" ]] || return 96
    builtin wait "$1" || status=$?
    printf 'wait %s\n' "$status"
    return "$status"
}
(exit 17) &
ACTIVE_MONITOR=$!
trap 'cleanup_progress_test "$?"' EXIT
"""),
        ):
            source = (SOURCE_ROOT / f"tests/{script}-integration.sh").read_text(encoding="utf-8")
            begin = source.index("\n" + start + "() {")
            funcs = source[begin:source.index("\n" + end + "() {", begin)]
            for primary in (0, 23):
                for broken in (False, True):
                    with (self.subTest(script=script, primary=primary, broken=broken),
                          tempfile.TemporaryDirectory(dir=self.tmp) as sandbox):
                        owned = Path(sandbox) / "owned"
                        owned.mkdir()
                        result = subprocess.run(
                            ["bash", "-c", "set -Eeuo pipefail\n" + funcs + setup + '\nexit "$1"',
                             "cleanup", str(primary)], cwd=self.checkout,
                            env=dict(self.environment, TEST_ROOT=str(owned)), timeout=5,
                            stdout=subprocess.PIPE, stderr=writer if broken else subprocess.PIPE, text=True,
                        )
                        self.assertEqual(result.returncode, primary or fault, result.stderr)
                        retained = script == "run-all-signal"
                        self.assertEqual(result.stdout, "probe\n" if retained else "wait 17\n")
                        self.assertEqual(result.stderr, None if broken else message)
                        self.assertEqual(list(Path(sandbox).iterdir()), [owned] if retained else [])

    def test_runner_rejections_survive_diagnostic_failure(self):
        """A missing diagnostic sink must not change CLI or startup refusals."""
        writer = self.broken_pipe_writer()
        repeat = SOURCE_ROOT / "tests/repeat-qualification.sh"
        child = ["--", "bash", "-c", 'printf started >"$OBSERVED_ROOT"']
        cases = (
            ([SOURCE_ROOT / "tests/run-all.sh", "--jobs=0"], {}, 2, b"test concurrency"),
            ([repeat, "--jobs=1", "--runs=0", *child], {}, 2, b"repetition count"),
            ([repeat, "--jobs=1", "--runs=1", *child],
             {"YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS": "0"},
             64, b"termination poll attempts"),
        )
        with open("/dev/full", "wb", buffering=0) as full:
            for argv, override, status, reason in cases:
                for sink in (subprocess.PIPE, full, writer):
                    with self.subTest(reason=reason, sink=sink):
                        result = subprocess.run(
                            ["bash", *argv], env=self.environment | override, cwd=self.checkout,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=sink,
                            timeout=10, check=False,
                        )
                        self.assertFalse(self.observed.exists())
                        self.assertEqual(list(self.tmp.iterdir()), [])
                        self.assertEqual(result.returncode, status)
                        if sink == subprocess.PIPE:
                            self.assertIn(reason, result.stderr)

    def test_runner_child_status_survives_broken_report_streams(self):
        """A report failure is primary only when the child succeeded."""
        writer = self.broken_pipe_writer()
        cases = ((37, "none"), (37, "stdout"), (37, "stderr"), (37, "both"), (0, "stdout"))
        environment = dict(self.environment, YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS="50")
        for code, broken in cases:
            with self.subTest(code=code, broken=broken):
                marker = self.base / f"child-{code}-{broken}"
                result = subprocess.run(
                    ["bash", SOURCE_ROOT / "tests/repeat-qualification.sh", "--label", "Pipe",
                     "--jobs=1", "--runs=1", "--", "bash", "-c",
                     'printf "%s" "$2" >"$1" || exit 99; exit "$2"', "child", marker, str(code)],
                    env=environment,
                    cwd=self.checkout, stdin=subprocess.DEVNULL,
                    stdout=writer if broken in ("stdout", "both") else subprocess.PIPE,
                    stderr=writer if broken in ("stderr", "both") else subprocess.PIPE,
                    timeout=10, check=False,
                )
                self.assertEqual(marker.read_bytes(), str(code).encode("ascii"))
                self.assertEqual(list(self.tmp.iterdir()), [])
                self.assertEqual(result.returncode, code or 128 + int(signal.SIGPIPE))
                if broken == "stdout":
                    self.assertIn(b"Error: incomplete report for Pipe 1/1", result.stderr)
                if broken == "none":
                    self.assertIn(b"Pipe 1/1: FAIL (status 37,", result.stderr)
                    self.assertNotIn(b"incomplete report", result.stderr)

    def test_runner_lost_progress_keeps_child_and_report_distinct(self):
        """Break one progress write so later replay cannot mask a lost event."""
        tests = self.checkout / "tests"
        (tests / "lib").mkdir(parents=True)
        for library in ("project-files.sh", "test-runner.sh"):
            original = SOURCE_ROOT / "tests/lib" / library
            (tests / "lib" / library).write_bytes(original.read_bytes())
        (tests / "mock-integration.sh").write_text(
            'printf "%s\\0" "$@" >"$OBSERVED_ROOT" || exit 99\nexit "$OUTCOME"\n', encoding="ascii",
        )
        source = (SOURCE_ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        entry = 'main "$@"\n'
        self.assertTrue(source.endswith(entry))
        runner = tests / "run-all.sh"
        runner.write_text(source.removesuffix(entry) + r"""
trap test_runner_exit_cleanup EXIT
test_runner_initialize
initialize_integration_schedule
INTEGRATION_SUITE_IDS=(mock-signals)
if [[ $2 == start ]]; then
    start_integration_suite 0 0 >&"$1"
    collect_completed_integration_suite
else
    start_integration_suite 0 0
    collect_completed_integration_suite >&"$1"
fi
report_integration_suites
""", encoding="utf-8")
        writer = self.broken_pipe_writer()
        environment = dict(self.environment, YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS="50")
        for lost, outcome in (("start", 37), ("start", 0), ("complete", 37), ("complete", 0)):
            with self.subTest(lost=lost, outcome=outcome):
                self.observed.unlink(missing_ok=True)
                result = subprocess.run(
                    ["bash", runner, str(writer), lost], cwd=self.checkout, pass_fds=(writer,),
                    env=environment | {"OUTCOME": str(outcome)}, stdin=subprocess.DEVNULL,
                    capture_output=True, timeout=10, check=False,
                )
                self.assertEqual(self.observed.read_bytes(), b"--group\0signals\0")
                self.assertEqual(list(self.tmp.iterdir()), [])
                other = b"complete" if lost == "start" else b"start"
                self.assertIn(b"task=mock-signals event=" + other, result.stdout)
                self.assertNotIn(b"task=mock-signals event=" + lost.encode("ascii"), result.stdout)
                failure = 128 + int(signal.SIGPIPE)
                self.assertEqual(result.returncode, outcome or failure)
                if outcome:
                    self.assertIn(b"FAIL (status 37,", result.stderr)
                else:
                    self.assertIn(b": PASS (", result.stdout)
                diagnostic = f"Error: incomplete runner progress (status {failure}).\n"
                self.assertEqual(result.stderr.count(diagnostic.encode("ascii")), 1)

    def test_runner_completion_failure_preserves_observed_child_outcome(self):
        command = r"""
source "${SOURCE_ROOT}/tests/lib/test-runner.sh"
test_runner_initialize
trap test_runner_exit_cleanup EXIT
receipt="${TEST_RUNNER_LOG_DIR}/command.completed"
log="${TEST_RUNNER_LOG_DIR}/command.log"
test_runner_start_timed_child 0 "${log}" "${receipt}" bash -c '
    printf "%s\n" "$3" >"$4"
    if [[ $1 == collision ]]; then : >"$2"; fi
    if [[ $3 == signal ]]; then kill -TERM -- "$BASHPID"; fi
    exit "$3"' witness "${RECEIPT_STATE}" "${receipt}" "${OUTCOME}" "${OBSERVED_ROOT}"
status=0
test_runner_wait_child 0 || status=$?
if [[ ${RECEIPT_STATE} == collision ]]; then
    [[ -f ${receipt} && ! -s ${receipt} ]] || exit 96
else
    test_runner_read_completion "${receipt}" ended || exit 97
fi
cat -- "${log}"
exit "${status}"
"""
        outcomes = (("0", 0, "exited with status 0"), ("23", 23, "exited with status 23"),
                    ("signal", 143, f"terminated by signal {int(signal.SIGTERM)}"))
        for outcome, natural, detail in outcomes:
            for receipt in ("available", "collision"):
                with self.subTest(outcome=outcome, receipt=receipt):
                    self.observed.unlink(missing_ok=True)
                    result = self.shell(command, env={"RECEIPT_STATE": receipt, "OUTCOME": outcome})
                    self.assertEqual(self.observed.read_text(), outcome + "\n")
                    expected = (f"Error: validation completion record could not be published "
                                f"(errno {errno.EEXIST}); command {detail}.\n")
                    self.assertEqual(result.returncode, 70 if receipt == "collision" else natural)
                    self.assertEqual(result.stdout, expected if receipt == "collision" else "")
                    self.assertEqual(result.stderr, "")
                    self.assertEqual(list(self.tmp.iterdir()), [])

    def test_runner_log_removal_keeps_the_first_status_and_observes_the_leaf(self):
        body = r"""
source "${SOURCE_ROOT}/tests/lib/test-runner.sh"
test_runner_initialize
owned=$TEST_RUNNER_LOG_DIR
printf '%s' "$owned" >"$OBSERVED_ROOT"
printf sentinel >"$owned/sentinel"
rm() {
    [[ $# == 3 && $1 == -rf && $2 == -- && $3 == "$owned" ]] || return 92
    printf attempted >>"$CALLS"
    case $FAULT in
        fail) return 75 ;;
        remain) return 0 ;;
    esac
    command rm "$@"
}
trap test_runner_exit_cleanup EXIT
if [[ $SIGNAL == yes ]]; then test_runner_handle_signal INT 130; fi
exit "$PRIMARY"
"""
        errors = {
            "ok": "",
            "fail": "Error: unable to remove runner log directory (rm status 75).\n",
            "remain": "Error: runner log directory remains after cleanup.\n",
        }
        for fault, primary, signal_route in (("ok", 0, False), ("fail", 0, False),
                                            ("remain", 0, False), ("fail", 23, False),
                                            ("fail", 130, False), ("fail", 130, True)):
            with self.subTest(fault=fault, primary=primary, signal_route=signal_route):
                calls = self.base / "removal-calls"
                calls.unlink(missing_ok=True)
                result = self.shell(body, env=dict(FAULT=fault, PRIMARY=str(primary), CALLS=str(calls),
                                                   SIGNAL="yes" if signal_route else "no"))
                self.assertEqual(calls.read_text(), "attempted")
                owned = self.root()
                self.assertEqual(owned.parent, self.tmp)
                self.assertEqual(result.returncode, primary or (0 if fault == "ok" else 70))
                self.assertEqual(result.stderr, errors[fault])
                if fault == "ok":
                    self.assertFalse(owned.exists())
                else:
                    self.assertEqual((owned / "sentinel").read_text(), "sentinel")
                    (owned / "sentinel").unlink()
                    owned.rmdir()
                self.assertEqual(list(self.tmp.iterdir()), [])

    def test_runner_admission_failure_reports_the_created_leaf_for_recovery(self):
        command = r"""
source "${SOURCE_ROOT}/tests/lib/test-runner.sh"
_test_runner_log_state() {
    [[ $# == 2 && $1 == "$TEST_RUNNER_LOG_DIR" && -d $1 && -z $2 ]] || return 92
    printf '%s' "$1" >"$OBSERVED_ROOT"
    printf 'observation refused\n' >&2
    return 75
}
rm() { printf 'unexpected removal\n' >&2; return 93; }
status=0
test_runner_initialize || status=$?
[[ -n $TEST_RUNNER_LOG_DIR && -z $TEST_RUNNER_LOG_IDENTITY ]]
exit "$status"
"""
        result = self.shell(command)
        owned = self.root()
        self.assertEqual(result.returncode, 70)
        self.assertEqual(owned.parent, self.tmp)
        self.assertEqual(list(self.tmp.iterdir()), [owned])
        self.assertEqual(list(owned.iterdir()), [])
        self.assertRegex(owned.name, r"^tmp\.[a-zA-Z0-9]{10}$")
        self.assertEqual(result.stderr, "observation refused\n" +
                         f"Error: runner log admission failed; inspect {owned.name} under the selected temporary directory.\n")
        self.assertEqual(result.stdout, "")
        owned.rmdir()

    def test_runner_cleanup_observes_the_original_parent_and_leaf(self):
        command = r"""
source "${SOURCE_ROOT}/tests/lib/test-runner.sh"
test_runner_initialize
owned=$TEST_RUNNER_LOG_DIR
printf '%s' "$owned" >"$OBSERVED_ROOT"
printf original >"$owned/original"
case $FAULT in
    absent) command rm -- "$owned/original"; rmdir -- "$owned" ;;
    missing-parent) mv -- "$TMPDIR" "$TMPDIR.saved" ;;
    replaced-parent) mv -- "$TMPDIR" "$TMPDIR.saved"; mkdir -- "$TMPDIR" ;;
    nondirectory-parent) mv -- "$TMPDIR" "$TMPDIR.saved"; touch -- "$TMPDIR" ;;
    replaced-leaf) mv -- "$owned" "$owned.saved"; mkdir -- "$owned"; touch -- "$owned/replacement" ;;
    dangling) mv -- "$owned" "$owned.saved"; ln -s -- unused "$owned" ;;
esac
rm() { printf called >>"$CALLS"; return 93; }
status=0
test_runner_cleanup || status=$?
if [[ $TEST_RUNNER_LOG_DIR == "$owned" ]]; then printf retained; fi
exit "$status"
"""
        changed = "Error: refusing a changed runner log directory or parent.\n"
        failed = "Error: runner log directory observation failed (errno {}).\n"
        for fault, expected in (("absent", ""), ("missing-parent", failed.format(errno.ENOENT)),
                                ("nondirectory-parent", failed.format(errno.ENOTDIR)),
                                ("replaced-parent", changed), ("replaced-leaf", changed), ("dangling", changed)):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory(dir=self.tmp) as temporary:
                case = Path(temporary)
                parent = case / "private"
                parent.mkdir(mode=0o700)
                result = self.shell(command, env=dict(FAULT=fault, TMPDIR=str(parent), CALLS=str(case / "calls")))
                owned = self.root()
                self.assertEqual(owned.parent, parent)
                self.assertEqual(result.returncode, 70 if expected else 0)
                self.assertEqual(result.stderr, expected)
                self.assertEqual(result.stdout, "retained" if expected else "")
                self.assertFalse((case / "calls").exists())
                if not expected:
                    self.assertEqual(list(parent.iterdir()), [])
                elif fault in {"replaced-leaf", "dangling"}:
                    self.assertEqual((Path(str(owned) + ".saved") / "original").read_text(), "original")
                    if fault == "replaced-leaf":
                        self.assertTrue((owned / "replacement").is_file())
                    else:
                        self.assertEqual(os.readlink(owned), "unused")
                else:
                    self.assertEqual((case / "private.saved" / owned.name / "original").read_text(), "original")

    def test_comparison_setup_failure_cannot_certify_a_difference_or_absence(self):
        """Only an observed comparison can justify a mismatch or a privacy verdict."""
        body = r'''
source "$SOURCE_ROOT/tests/lib/assert.sh"
source "$SOURCE_ROOT/tests/lib/mock-gui.sh"
entered=0
trap 'printf "entered=%s\n" "$entered"' EXIT
cmp() { entered=1; command cmp "$@"; }
grep() { entered=1; command grep "$@"; }
if [[ $MODE == limited ]]; then
    ulimit -Sn 3 || exit 78
    printf 'limited\n'
elif [[ $MODE == missing ]]; then
    OUTPUT_DIR=$OUTPUT_DIR/missing
fi
status=0
case $READER in
    compare) assert_file_text_lf "$OUTPUT_DIR/item" $'prefix\nPRIVATE_NEEDLE' mismatch unavailable ;;
    files) search_mock_diagnostics files $'OTHER_NEEDLE\nPRIVATE_NEEDLE' "$OUTPUT_DIR/item" || status=$? ;;
    tree) search_mock_diagnostics tree PRIVATE_NEEDLE "$OUTPUT_DIR" || status=$? ;;
    *) exit 79 ;;
esac
exit "$status"
'''
        cases = (('present', 0), ('different', 1), ('limited', 2), ('missing', 2))
        for reader in ('compare', 'files', 'tree'):
            for mode, expected in cases:
                with self.subTest(reader=reader, mode=mode):
                    payload = b'other\n' if mode == 'different' else b'prefix\nPRIVATE_NEEDLE\n'
                    (self.output / 'item').write_bytes(payload)
                    result = self.shell(body, env={'MODE': mode, 'READER': reader, 'LC_ALL': 'C'})
                    self.assertEqual(result.returncode, expected)
                    if mode == 'limited':
                        self.assertEqual(result.stdout, 'limited\nentered=0\n')
                        self.assertIn('here-document', result.stderr)
                        self.assertIn('Too many open files', result.stderr)
                        if reader == 'compare':
                            self.assertIn(
                                'TEST ERROR: unavailable (comparison setup failed).', result.stderr,
                            )
                    else:
                        self.assertEqual(result.stdout, 'entered=1\n')
                        diagnostics = {
                            ('compare', 'different'): 'FAIL: mismatch\n',
                            ('compare', 'missing'): 'TEST ERROR: unavailable (cmp status 2).\n',
                        }
                        self.assertEqual(result.stderr, diagnostics.get((reader, mode), ''))
                    self.assertNotIn('PRIVATE_NEEDLE', result.stderr)

    def test_file_assertions_read_the_named_dash_independently_of_stdin(self):
        (self.checkout / '-').write_bytes(b'file word\n')
        for helper, positive in (('assert_file_contains', True), ('assert_file_not_contains', False),
                                 ('assert_file_has_line', True), ('assert_file_has_no_line', False)):
            for needle, present in (('file word', True), ('input word', False)):
                with self.subTest(helper=helper, needle=needle):
                    result = self.shell('source "${SOURCE_ROOT}/tests/lib/assert.sh"\n'
                                        '"${ASSERTION}" - "${NEEDLE}" probe <<<"input word"',
                                        env={'ASSERTION': helper, 'NEEDLE': needle})
                    self.assertEqual(result.returncode, int(positive != present))
                    self.assertEqual(result.stdout, '')
                    if positive == present:
                        self.assertEqual(result.stderr, '')
                    else:
                        self.assertTrue(result.stderr.startswith('FAIL: probe\n'), result.stderr)

    def test_complete_line_assertions_use_only_lf_as_record_separator(self):
        for helper, positive, word in (('assert_file_has_line', True, 'expected'),
                                       ('assert_file_has_no_line', False, 'unexpected')):
            for data, needle, present in ((b'A\x00B\nC\n', 'A', False), (b'A\x00B\nC\n', 'B', False),
                                          (b'A\x00B\nC\n', 'C', True), (b'C', 'C', True),
                                          (b'A\rB\n', 'A', False), (b'A\rB\n', 'A\rB', True),
                                          (b'C\r\n', 'C', False), (b'C\r\n', 'C\r', True),
                                          (b'\n', '', True), (b'', '', False), (b'A\n', 'A\nB', None)):
                with self.subTest(helper=helper, data=data, needle=needle):
                    self.observed.write_bytes(data)
                    result = self.shell('source "${SOURCE_ROOT}/tests/lib/assert.sh"\n'
                                        '"${ASSERTION}" "${OBSERVED_ROOT}" "${NEEDLE}" probe',
                                        env={'ASSERTION': helper, 'NEEDLE': needle})
                    self.assertEqual(result.stdout, '')
                    if present is None:
                        self.assertEqual(result.returncode, 2)
                        self.assertEqual(result.stderr, f'TEST ERROR: probe: {word} line contains a newline.\n')
                    else:
                        self.assertEqual(result.returncode, int(positive != present))
                        if positive == present:
                            self.assertEqual(result.stderr, '')
                        else:
                            self.assertTrue(result.stderr.startswith('FAIL: probe\n'), result.stderr)

    def test_literal_file_fragments_preserve_newline_boundaries(self):
        data = self.base / 'fragment'
        for content, needle, present in (
            (b'prefix-A\nB-suffix', 'A\nB', True),
            (b'A', 'A\nB', False),
            (b'A\nother\nB', 'A\nB', False),
            (b'B\nA', 'A\nB', False),
            (b'x' * 65535 + b'A\nB', 'A\nB', True),
            (b'A\x00B', 'A\nB', False),
            (b'A\n', 'A\n', True),
            (b'A', 'A\n', False),
            (b'', '\n', False),
            (b'\n', '\n', True),
        ):
            data.write_bytes(content)
            for name, expected, diagnostic in (
                ('assert_file_contains', 0 if present else 1, 'Missing text:'),
                ('assert_file_not_contains', 1 if present else 0, 'Unexpected text:'),
            ):
                with self.subTest(size=len(content), needle=needle, present=present, assertion=name):
                    result = self.shell(
                        'source "${SOURCE_ROOT}/tests/lib/assert.sh"\n'
                        '"${ASSERTION}" "${DATA}" "${NEEDLE}" probe',
                        env={'ASSERTION': name, 'DATA': str(data), 'NEEDLE': needle},
                    )
                    self.assertEqual(result.returncode, expected)
                    self.assertEqual(result.stdout, '')
                    if expected:
                        self.assertIn(f'FAIL: probe\n{diagnostic}', result.stderr)
                    else:
                        self.assertEqual(result.stderr, '')

    def test_literal_search_observation_failure_is_a_harness_error(self):
        data = self.base / 'fragment'
        for name in ('assert_file_contains', 'assert_file_not_contains'):
            with self.subTest(assertion=name):
                data.write_bytes(b'A\nB')
                self.observed.unlink(missing_ok=True)
                result = self.shell(r"""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
assert_readable_file() {
    [[ $# == 2 && $1 == "${DATA}" && $2 == probe && -r $1 && -f $1 ]] || exit 89
    mv -- "$1" "${OBSERVED_ROOT}"
}
"${ASSERTION}" "${DATA}" $'A\nB' probe
""", env={'ASSERTION': name, 'DATA': str(data)})
                self.assertEqual(self.observed.read_bytes(), b'A\nB')
                self.assertFalse(data.exists())
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, '')
                self.assertEqual(result.stderr, f'TEST ERROR: probe: literal search failed with status 2: {data}\n')

    def test_literal_search_rejects_malformed_results_with_nocasematch(self):
        data = self.base / 'fragment'
        data.write_bytes(b'actual\nbytes')
        for helper, needle, token in (('assert_file_contains', 'absent\nvalue', 'PRESENT'),
                                      ('assert_file_not_contains', 'actual\nbytes', 'ABSENT')):
            with self.subTest(helper=helper):
                result = self.shell(r"""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
shopt -s nocasematch
python3() {
    printf 'fixture reader called\n' >&2
    printf '%s\n' "${TOKEN}"
}
"${ASSERTION}" "${DATA}" "${NEEDLE}" probe
""", env={'ASSERTION': helper, 'DATA': str(data), 'NEEDLE': needle, 'TOKEN': token})
                self.assertEqual(result.stdout, '')
                self.assertEqual(result.stderr, 'fixture reader called\n'
                                 f'TEST ERROR: probe: literal search failed with status 2: {data}\n')
                self.assertEqual(result.returncode, 2)

    def test_mock_workers_distinguish_int_from_term(self):
        """Check each worker's exact receipt and exit status under both signals."""
        # Interrupt the first sleep after the actual traps have been installed.
        interrupt = 'sleep() { kill -s "$REQUESTED" "$BASHPID"; exit 91; }\n'
        for tool in ('FFMPEG', 'MV'):
            bash, option, script, name = self.mock_downloader_command(tool)
            for requested, status in (('INT', 130), ('TERM', 143)):
                with self.subTest(tool=tool, signal=requested):
                    receipt = self.tmp / f'{tool}-{requested}'
                    env = {'PATH': os.defpath, 'LC_ALL': 'C', 'REQUESTED': requested}
                    if tool == 'FFMPEG':
                        env.update(MOCK_LONG_FFMPEG='1',
                                   MOCK_FFMPEG_TERMINATION_MARKER=str(receipt))
                    else:
                        env.update(MOCK_DELAY_PGID_PUBLISH='1',
                                   MOCK_PGID_DELAY_TERMINATION_MARKER=str(receipt))
                    result = subprocess.run(
                        ['/usr/bin/env', '--default-signal=INT', '--default-signal=TERM',
                         bash, option, interrupt + script, name, 'source', str(self.tmp / 'pgid')],
                        env=env, cwd=self.checkout, capture_output=True, timeout=5, check=False,
                    )
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (status, b'', b''))
                    self.assertEqual(receipt.read_bytes(), requested.encode('ascii'))

    def test_blocked_zenity_receipt_requires_exact_signal_bytes(self):
        load = (
            'source "${SOURCE_ROOT}/tests/lib/assert.sh"\n'
            'source "${SOURCE_ROOT}/tests/lib/mock-signals.sh"\n'
        )
        check = 'assert_mock_term_receipt "${OBSERVED_ROOT}" "blocked dialog"'
        for content in (b"TERM", b"HUP", b"INT", b"", b"NOTERM", b"TERM-corrupt", b"TERMTERM", b"TERM\n", b"INT\x00TERM"):
            with self.subTest(content=content):
                self.observed.write_bytes(content)
                result = self.shell(load + check)
                self.assertEqual(result.returncode, 0 if content == b"TERM" else 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "" if content == b"TERM" else "FAIL: blocked dialog: incorrect mock termination receipt.\n")
        dash = self.checkout / "-"
        for content in (b"TERM", b"INT"):
            with self.subTest(relative_dash=content):
                dash.write_bytes(content)
                result = self.shell(load + 'assert_mock_term_receipt - "blocked dialog"')
                self.assertEqual(result.returncode, 0 if content == b"TERM" else 1)
                self.assertEqual(result.stderr, "" if content == b"TERM" else "FAIL: blocked dialog: incorrect mock termination receipt.\n")
        self.observed.unlink()
        result = self.shell(load + check)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, "", "TEST ERROR: blocked dialog: no regular mock termination receipt.\n"))
        self.observed.write_bytes(b"TERM")
        result = self.shell(load + """
cmp() {
    [[ $# == 4 && $1 == -s && $2 == -- && $3 == - && $4 == "${OBSERVED_ROOT}" ]] || return 96
    command cmp -s -- - "${OBSERVED_ROOT}" || return 97
    return 37
}
""" + check)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, "", "TEST ERROR: blocked dialog: unable to compare mock termination receipt (printf 0, cmp 37).\n"))
        self.observed.write_bytes(b"")
        result = self.shell(load + """
set +o pipefail
printf() {
    if [[ $# == 2 && $1 == %s && $2 == TERM ]]; then
        return 38
    fi
    builtin printf "$@"
}
""" + check)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, "", "TEST ERROR: blocked dialog: unable to compare mock termination receipt (printf 38, cmp 0).\n"))

    def literal_assertion(self, setting, name, *arguments):
        command = r"""
set -eu
source "${SOURCE_ROOT}/tests/lib/assert.sh"
shopt "$1" nocasematch
shift
trap 'if shopt -q nocasematch; then printf "on\n"; else printf "off\n"; fi' EXIT
"$@"
"""
        result = subprocess.run(
            ['bash', '-c', command, 'assertion-test', setting, name, *arguments],
            cwd=self.checkout, env=self.environment, capture_output=True, timeout=15, check=False,
        )
        self.assertEqual(result.stdout, b'on\n' if setting == '-s' else b'off\n')
        return result.returncode, result.stderr

    def test_exact_string_assertion_preserves_case_bytes_and_shell_option(self):
        all_bytes = bytes(range(1, 256))
        for setting in ('-s', '-u'):
            for arguments in (
                (b'A', b'a', b'probe'), (b'', b'', b'probe'), (b'', b'a', b'probe'),
                (b'*', b'a', b'probe'), (b'-n', b'-n', b'probe'), (b'!', b'(', b'probe'),
                (all_bytes, all_bytes, b'probe'), (b'line\n', b'line', b'probe'), (b'one', b'two'),
            ):
                with self.subTest(setting=setting, arguments=arguments):
                    if len(arguments) != 3:
                        status, error = 2, b'TEST ERROR: assert_equals requires 3 arguments; got 2.\n'
                    else:
                        expected, actual, label = arguments
                        status = int(expected != actual)
                        error = (b'FAIL: ' + label + b'\nExpected: ' + expected + b'\nActual:   '
                                 + actual + b'\n') if status else b''
                    self.assertEqual(self.literal_assertion(setting, 'assert_equals', *arguments),
                                     (status, error))

    def test_literal_text_assertions_preserve_case_bytes_and_shell_option(self):
        all_bytes = bytes(range(1, 256))
        for setting in ('-s', '-u'):
            for name in ('assert_text_contains', 'assert_text_not_contains'):
                for text, needle in (
                    (b'BEGIN A END', b'a'), (b'BEGIN A END', b'A'),
                    (b'', b'-n'), (b'abc', b''), (b'abc', b'*'), (b'[*]', b'*'),
                    (b'begin' + all_bytes + b'end', all_bytes), (b'line\nnext', b'e\nn'),
                    (b'line\n', b'line\n'), (b'line', b'line\n'),
                ):
                    with self.subTest(setting=setting, name=name, needle=needle):
                        if not needle:
                            status = 2
                            error = b'TEST ERROR: probe: ' + name.encode() + b' requires a non-empty needle.\n'
                        else:
                            require = name == 'assert_text_contains'
                            status = int((needle in text) != require)
                            category = b'Missing text' if require else b'Unexpected text'
                            error = (b'FAIL: probe\n' + category + b': ' + needle
                                     + b'\nText:\n' + text + b'\n') if status else b''
                        self.assertEqual(self.literal_assertion(setting, name, text, needle, b'probe'),
                                         (status, error))

    def test_literal_search_requires_a_completed_comparison(self):
        """Refuse an incomplete match even when a negative assertion would pass."""
        body = r"""
: "${SOURCE_ROOT:?}" "${OBSERVED_ROOT:?}" "${FAULT:?}" "${HELPER:?}"
# shellcheck source=tests/lib/assert.sh
source "${SOURCE_ROOT}/tests/lib/assert.sh"
builtin shopt -s nocasematch
shopt() {
    if [[ $1 == -q && $2 == nocasematch && ${FAULT} == query ]]; then
        printf '%s\n' "${FAULT}" >>"${OBSERVED_ROOT}"
        return 71
    fi
    if [[ $1 == -u && $2 == nocasematch && ${BASH_SUBSHELL} -gt 0 ]]; then
        printf '%s\n' "${FAULT}" >>"${OBSERVED_ROOT}"
        case ${FAULT} in
            setup) return 1 ;;
            empty) exit 0 ;;
            malformed)
                printf 'unknown'
                exit 0
                ;;
            late)
                printf '1'
                exit 74
                ;;
            interrupted) exit 143 ;;
            *) exit 97 ;;
        esac
    fi
    builtin shopt "$@"
}
args=(private-marker marker)
[[ ${HELPER} == _text_contains_literal ]] || args+=(probe)
if "${HELPER}" "${args[@]}"; then
    printf 'accepted\n'
else
    printf 'rejected\n'
fi
"""
        failures = {
            "query": "inspect nocasematch (status 71)",
            "setup": "compare literal text (status 1)",
            "empty": "compare literal text (no verdict)",
            "malformed": "compare literal text (no verdict)",
            "late": "compare literal text (status 74)",
            "interrupted": "compare literal text (status 143)",
        }
        helpers = ("assert_text_contains", "assert_text_not_contains", "_text_contains_literal")
        for helper in helpers:
            for fault, reason in failures.items():
                with self.subTest(helper=helper, fault=fault):
                    self.observed.unlink(missing_ok=True)
                    result = self.shell(body, env={"HELPER": helper, "FAULT": fault})
                    self.assertEqual(self.observed.read_bytes(), (fault + "\n").encode("ascii"))
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (2, "", f"TEST ERROR: Cannot {reason}.\n"))

    def test_link_assertion_preserves_case_and_shell_option(self):
        link = os.fsencode(self.base / 'case-sensitive-link')
        actual = b'A.\n\xff'
        os.symlink(actual, link)
        self.assertEqual(os.readlink(link), actual)
        for setting in ('-s', '-u'):
            for expected in (actual, b'a.\n\xff', b'A.\n'):
                with self.subTest(setting=setting, expected=expected):
                    status = int(actual != expected)
                    error = (b'FAIL: probe: expected ' + expected + b', found '
                             + actual + b'\n') if status else b''
                    self.assertEqual(self.literal_assertion(setting, 'assert_link_target', link, expected, b'probe'),
                                     (status, error))

    def test_symbolic_link_assertion_compares_every_target_byte(self):
        link = os.fsencode(self.base / 'link')
        all_bytes = bytes(range(1, 256)) + b'.\n'
        command = 'source "$1"; assert_link_target "$2" "$3" probe'
        for actual, expected, status in (
            (b'one', b'one', 0), (b'other', b'one', 1),
            (b'one\n', b'one', 1), (b'one\n\n', b'one', 1),
            (b'one\n', b'one\n', 0), (b'one.', b'one.', 0),
            (all_bytes, all_bytes, 0), (all_bytes, all_bytes[:-1], 1),
            (None, b'one', 1),
        ):
            with self.subTest(actual=actual, expected=expected):
                if actual is not None:
                    os.symlink(actual, link)
                    self.assertEqual(os.readlink(link), actual)
                try:
                    result = subprocess.run(
                        ['bash', '-c', command, 'test', SOURCE_ROOT / 'tests/lib/assert.sh', link, expected],
                        cwd=self.checkout, env=self.environment, capture_output=True, timeout=15, check=False,
                    )
                    self.assertEqual(result.returncode, status)
                    self.assertEqual(result.stdout, b'')
                    if status == 0:
                        self.assertEqual(result.stderr, b'')
                    elif actual is None:
                        self.assertIn(b'probe: unable to read link', result.stderr)
                    else:
                        self.assertIn(b'probe: expected ', result.stderr)
                finally:
                    if actual is not None:
                        os.unlink(link)

    def test_symbolic_link_assertion_retains_a_read_failure_after_output(self):
        link = self.base / 'link'
        link.symlink_to('one')
        result = self.shell(r'''
source "${SOURCE_ROOT}/tests/lib/assert.sh"
readlink() {
    command readlink "$@" || return
    printf '%s' invoked >"${OBSERVED_ROOT}"
    return 37
}
assert_link_target "${LINK}" one probe
''', env={'LINK': str(link)})
        self.assertEqual(self.observed.read_text(), 'invoked')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')
        self.assertIn('probe: unable to read link ', result.stderr)
        self.assertIn('(status 37)', result.stderr)

    def test_split_capture_retains_worker_status_and_each_read_failure(self):
        def inspect_entry(path):
            try:
                return path.lstat()
            except FileNotFoundError:
                return None
            except OSError:
                raise self.failureException('Cannot inspect a split capture entry') from None

        def same_recorded_identity(status, receipt):
            return f'{status.st_dev}:{status.st_ino}'.encode('ascii') == receipt.read_bytes()

        cases = (
            # Missing streams, unreadable stream, worker status, expected status, cleanup failure.
            ((), None, 0, 0, False),
            ((), None, 17, 17, False),
            (('stdout',), None, 0, 0, False),
            (('stderr',), None, 17, 17, False),
            (('stdout', 'stderr'), None, 17, 0, False),
            ((), 'stdout', 0, 0, False),
            (('stdout',), 'stderr', 17, 0, True),
        )
        for option in ('on', 'off'):
            for index, (missing, unreadable, worker, expected, cleanup) in enumerate(cases):
                with self.subTest(errexit=option, case=index):
                    case = self.base / f'capture-{option}-{index}'
                    case.mkdir()
                    captures = case / 'captures'
                    captures.mkdir()
                    result = self.shell(r"""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
if [[ ${ERREXIT} == off ]]; then set +e; fi
printf '%s' "$-" >"${CASE}/options-before"
trap 'printf "%s" "$-" >"${CASE}/options-after"' EXIT
rm() {
    [[ $# == 3 && $1 == -rf && $2 == -- && $3 == "${TMPDIR}"/tmp.* ]] || exit 89
    printf '%s' "$3" >"${CASE}/cleanup-path"
    if [[ ${CLEANUP_FAILS} == yes ]]; then return 73; fi
    command rm "$@"
}
capture_worker() {
    local channel
    local -a roots=("${TMPDIR}"/tmp.*)
    [[ ${#roots[@]} == 1 && -d ${roots[0]} && ! -L ${roots[0]} ]] || return 90
    LC_ALL=C stat --printf='%d:%i' -- "${roots[0]}" >"${CASE}/root-identity" || return 93
    for channel in stdout stderr; do
        if [[ ${MISSING} == *" ${channel} "* || ${UNREADABLE} == "${channel}" ]]; then
            LC_ALL=C stat --printf='%d:%i' -- "${roots[0]}/${channel}" >"${CASE}/${channel}-identity" || return 93
            command mv -- "${roots[0]}/${channel}" "${CASE}/${channel}-displaced" || return 91
            if [[ ${UNREADABLE} == "${channel}" ]]; then
                mkdir -- "${roots[0]}/${channel}" || return 92
            fi
        fi
    done
    printf '%s' "${WORKER}" >"${CASE}/worker-status"
    return "${WORKER}"
}
assert_status_split "${EXPECTED}" probe capture_worker
printf '<%s>|<%s>\n' "${ASSERT_STDOUT}" "${ASSERT_STDERR}"
""", env={'TMPDIR': str(captures), 'CASE': str(case), 'ERREXIT': option,
          'MISSING': ' ' + ' '.join(missing) + ' ', 'UNREADABLE': unreadable or '',
          'WORKER': str(worker), 'EXPECTED': str(expected),
          'CLEANUP_FAILS': 'yes' if cleanup else 'no'}, errors='surrogateescape')
                    self.assertTrue((case / 'worker-status').read_bytes() == str(worker).encode('ascii'),
                                    'Unexpected capture worker receipt')
                    for channel in ('stdout', 'stderr'):
                        displaced = inspect_entry(case / f'{channel}-displaced')
                        self.assertEqual(displaced is not None, channel in missing or channel == unreadable,
                                         'Unexpected displaced capture entry')
                        if displaced is not None:
                            self.assertTrue(stat.S_ISREG(displaced.st_mode) and displaced.st_size == 0
                                            and same_recorded_identity(displaced, case / f'{channel}-identity'),
                                            'Unexpected displaced capture identity or contents')
                    before = (case / 'options-before').read_bytes()
                    self.assertEqual(b'e' in before, option == 'on')
                    self.assertTrue((case / 'options-after').read_bytes() == before,
                                    'Unexpected Bash option state after capture')
                    failures = set(missing)
                    if unreadable:
                        failures.add(unreadable)
                    self.assertEqual(result.returncode, 2 if failures else 0)
                    for channel in ('stdout', 'stderr'):
                        message = f'probe: unable to read captured {channel}'
                        self.assertEqual(message in result.stderr, channel in failures)
                        if channel in failures:
                            self.assertTrue(re.search(rf'{message} \(status [1-9][0-9]*, command status {worker}\)',
                                                      result.stderr), 'Invalid stream read failure diagnostic')
                    if worker != expected:
                        self.assertTrue(f'Expected status: {expected}\nActual status:   {worker}\n' in result.stderr,
                                        'Missing worker status disagreement')
                    self.assertEqual('unable to remove output-capture directory' in result.stderr, cleanup)
                    self.assertTrue(result.stdout == ('' if failures else '<>|<>\n'), 'Unexpected split capture bytes')
                    capture = Path(os.fsdecode((case / 'cleanup-path').read_bytes()))
                    self.assertTrue(capture.parent == captures, 'Unexpected capture cleanup parent')
                    self.assertTrue(list(captures.iterdir()) == ([capture] if cleanup else []),
                                    'Unexpected capture cleanup entries')
                    if cleanup:
                        retained = inspect_entry(capture)
                        self.assertTrue(retained is not None and stat.S_ISDIR(retained.st_mode)
                                        and same_recorded_identity(retained, case / 'root-identity'),
                                        'Unexpected retained capture directory identity')

    def test_split_capture_discards_partial_reads_and_retains_the_other_stream(self):
        for broken, intact in (('stdout', 'stderr'), ('stderr', 'stdout')):
            with self.subTest(broken=broken):
                result = self.shell(r"""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
cat() {
    [[ $# == 2 && $1 == -- && $2 == "${TMPDIR}"/tmp.*/"$BROKEN" ]] || { command cat "$@"; return; }
    command cat "$@" || return
    printf 'partial reader bytes'
    printf 'private reader diagnostic' >&2
    printf '%s' "$2" >"${OBSERVED_ROOT}"
    return 37
}
rm() {
    local observed_path
    [[ $# == 3 && $1 == -rf && $2 == -- ]] || return 89
    printf '%s\0%s\0%s\0' "$3" "${ASSERT_STDOUT}" "${ASSERT_STDERR}" >>"${OBSERVED_ROOT}.${BROKEN}.streams" || return 90
    observed_path=$(<"${OBSERVED_ROOT}") || return 89
    [[ $3 == "${observed_path%/*}" && ${3%/*} == "${TMPDIR}" && $3 == "${TMPDIR}"/tmp.* && -d $3 && ! -L $3 ]] || return 89
    command rm "$@"
}
worker() {
    printf 'payload of stdout'
    printf 'payload of stderr' >&2
    return 17
}
assert_status_split 0 probe worker
""", env={'BROKEN': broken})
                read_path = Path(os.fsdecode(self.observed.read_bytes()))
                receipt = self.observed.with_suffix(f'.{broken}.streams').read_bytes().split(b'\0')
                streams = (b'', b'payload of stderr') if broken == 'stdout' else (b'payload of stdout', b'')
                self.assertEqual(receipt, [os.fsencode(read_path.parent), *streams, b''])
                self.assertNotIn('unable to remove output-capture directory', result.stderr)
                self.assertEqual(read_path.name, broken)
                self.assertEqual(read_path.parent.parent, self.tmp)
                self.assertEqual(list(self.tmp.iterdir()), [])
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, '')
                self.assertIn('Expected status: 0\nActual status:   17\n', result.stderr)
                self.assertIn(f'probe: unable to read captured {broken} (status 37, command status 17)', result.stderr)
                self.assertIn(f'{intact.capitalize()}:\npayload of {intact}\n', result.stderr)
                self.assertNotIn(f'payload of {broken}', result.stderr)
                self.assertNotIn('partial reader bytes', result.stderr)
                self.assertNotIn('private reader diagnostic', result.stderr)
                self.observed.unlink()

    def test_split_capture_reports_command_and_cleanup_failures(self):
        for command_status, cleanup_fails in ((0, False), (17, False), (0, True), (17, True)):
            with self.subTest(command_status=command_status, cleanup_fails=cleanup_fails):
                self.observed.unlink(missing_ok=True)
                evidence = self.base / f"capture-evidence-{command_status}-{cleanup_fails}"
                evidence.mkdir()
                result = self.shell(r"""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
rm() {
    [[ $# == 3 && $1 == -rf && $2 == -- && $3 == "${TMPDIR}"/tmp.* ]] || exit 89
    printf '%s' "$3" >"${CAPTURE_PATH}" || return 89
    # Compare the live worker's two file descriptions with the operand before removal.
    printf '%s\0%s\0' "$3/stdout" "$3/stderr" >"${EVIDENCE}/cleanup-paths" || return 90
    cmp -s -- "${EVIDENCE}/worker-paths" "${EVIDENCE}/cleanup-paths" || return 90
    [[ -d $3 && ! -L $3 && -f $3/stdout && ! -L $3/stdout && -f $3/stderr && ! -L $3/stderr ]] || return 90
    LC_ALL=C stat -c '%d:%i' -- "$3/stdout" "$3/stderr" >"${EVIDENCE}/cleanup-ids" 2>/dev/null || return 90
    cmp -s -- "${EVIDENCE}/worker-ids" "${EVIDENCE}/cleanup-ids" || return 90
    LC_ALL=C stat --printf='%d:%i' -- "$3" >"${EVIDENCE}/directory-id" 2>/dev/null || return 90
    printf 'bound\n' >"${EVIDENCE}/bound" || return 90
    if [[ ${CLEANUP_FAILS} == yes ]]; then return 73; fi
    command rm "$@"
}
capture_witness() {
    local worker_pid=${BASHPID}
    local -a descriptors=("/proc/${worker_pid}/fd/1" "/proc/${worker_pid}/fd/2")
    [[ -f ${descriptors[0]} && -f ${descriptors[1]} && ! ${descriptors[0]} -ef ${descriptors[1]} ]] || return 90
    readlink -z -- "${descriptors[@]}" >"${EVIDENCE}/worker-paths" 2>/dev/null || return 90
    LC_ALL=C stat -Lc '%d:%i' -- "${descriptors[@]}" >"${EVIDENCE}/worker-ids" 2>/dev/null || return 90
    printf 'stdout witness\n'
    printf 'stderr witness\n' >&2
    return "${COMMAND_STATUS}"
}
assert_status_split 0 probe capture_witness
printf '%s\n%s\n' "${ASSERT_STDOUT}" "${ASSERT_STDERR}"
""", env={"COMMAND_STATUS": str(command_status), "CLEANUP_FAILS": "yes" if cleanup_fails else "no",
          "CAPTURE_PATH": str(self.observed), "EVIDENCE": str(evidence)}, errors="surrogateescape")
                expected = 2 if cleanup_fails else int(command_status != 0)
                try:
                    bound = (evidence / "bound").read_bytes()
                except FileNotFoundError:
                    bound = b""
                except OSError:
                    raise self.failureException("Cannot inspect the capture binding") from None
                self.assertTrue(bound == b"bound\n",
                                f"Cannot authenticate the cleanup operand against the worker capture (shell status {result.returncode})")
                self.assertEqual(result.returncode, expected, result.stderr)
                capture = Path(os.fsdecode(self.observed.read_bytes()))
                self.assertEqual(capture.parent, self.tmp)
                try:
                    if cleanup_fails:
                        current = capture.lstat()
                        observed_id = f"{current.st_dev}:{current.st_ino}".encode("ascii")
                        self.assertTrue(stat.S_ISDIR(current.st_mode) and (evidence / "directory-id").read_bytes() == observed_id,
                                        "Capture directory changed after the cleanup refusal")
                    else:
                        self.assertTrue(capture.name not in os.listdir(self.tmp), "Capture entry survived cleanup")
                except OSError:
                    raise self.failureException("Cannot inspect the capture cleanup result") from None
                self.assertEqual("unable to remove output-capture directory" in result.stderr, cleanup_fails)
                if command_status:
                    self.assertIn("Expected status: 0", result.stderr)
                    self.assertIn("Actual status:   17", result.stderr)
                    self.assertIn("Stdout:\nstdout witness\nStderr:\nstderr witness", result.stderr)
                    if cleanup_fails:
                        self.assertLess(result.stderr.index("Actual status:"), result.stderr.index("TEST ERROR:"))
                elif cleanup_fails:
                    self.assertNotIn("Actual status:", result.stderr)
                else:
                    self.assertEqual(result.stdout, "stdout witness\nstderr witness\n")
                    self.assertEqual(result.stderr, "")

    def test_owned_root_removes_nested_files_fifo_and_internal_symlink(self):
        scratch = self.tmp / os.fsdecode(b"private-\r-\xff")
        scratch.mkdir()
        result = self.shell(ADMIT_ROOT + """
mkdir -p "${TEST_ROOT}/nested/deeper"
printf fixture >"${TEST_ROOT}/nested/deeper/data"
mkfifo "${TEST_ROOT}/pipe"
ln -s "${FOREIGN}" "${TEST_ROOT}/external-link"
chmod 777 "${TEST_ROOT}/nested"
""", env={"TMPDIR": str(scratch)})
        self.assertEqual(result.returncode, 0, result.stderr)
        observed = self.root()
        self.assertEqual(observed.parent, scratch)
        self.assertEqual(list(scratch.iterdir()), [])
        self.assert_foreign_preserved()

    def test_replaced_root_is_preserved(self):
        result = self.shell(ADMIT_ROOT + """
printf owned >"${TEST_ROOT}/owned"
mv "${TEST_ROOT}" "${TEST_ROOT}.original"
mkdir "${TEST_ROOT}"
printf third-party >"${TEST_ROOT}/sentinel"
""")
        self.assert_refused(result)
        self.assertEqual((self.root() / "sentinel").read_text(), "third-party")
        self.assertEqual(Path(str(self.root()) + ".original", "owned").read_text(), "owned")

    def test_root_symlink_is_preserved_without_following_target(self):
        result = self.shell(ADMIT_ROOT + """
mv "${TEST_ROOT}" "${TEST_ROOT}.original"
ln -s "${FOREIGN}" "${TEST_ROOT}"
""")
        self.assert_refused(result)
        self.assertTrue(self.root().is_symlink())
        self.assertTrue(Path(str(self.root()) + ".original").is_dir())

    def test_changed_root_mode_is_refused(self):
        result = self.shell(ADMIT_ROOT + 'chmod 755 "${TEST_ROOT}"\n')
        self.assert_refused(result)
        self.assertTrue(self.root().is_dir())

    def test_closed_root_descriptor_is_refused(self):
        result = self.shell(ADMIT_ROOT + 'exec {TEST_ROOT_FD}<&-\n')
        self.assert_refused(result)
        self.assertTrue(self.root().is_dir())

    def test_non_owner_subshell_preserves_owner_root(self):
        result = self.shell(ADMIT_ROOT + """
(
    trap 'cleanup_test_root files-only' EXIT
    :
)
[[ -d ${TEST_ROOT} ]]
printf 'owner root survives subshell\n'
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("owner root survives subshell", result.stdout)
        self.assertTrue(self.root().parent == self.tmp, "Unexpected owned root location")
        self.assertFalse(any(self.tmp.iterdir()), "Private fixture directory still contains an entry")
        self.assert_foreign_preserved()

    def test_initial_failure_survives_cleanup_refusal(self):
        result = self.shell(ADMIT_ROOT + """
mv "${TEST_ROOT}" "${TEST_ROOT}.original"
ln -s "${FOREIGN}" "${TEST_ROOT}"
exit 7
""")
        self.assert_refused(result, 7)

    def test_unconfirmed_process_cleanup_preserves_owned_files(self):
        # Process observation has its own integration suite. Here its failure
        # result must prevent filesystem cleanup, regardless of root identity.
        result = self.shell(ADMIT_ROOT + """
cleanup_test_processes() { return 1; }
trap cleanup_test_root EXIT
printf owned >"${TEST_ROOT}/owned"
""")
        self.assertEqual(result.returncode, 70, result.stdout + result.stderr)
        self.assertIn("test-process shutdown unconfirmed", result.stderr)
        self.assertEqual((self.root() / "owned").read_text(), "owned")
        self.assert_foreign_preserved()

    def injected_cleanup(self, mode):
        # Intercept only a stdlib boundary in the actual heredoc received over
        # stdin. Do not duplicate the cleanup algorithm or alter repository code.
        binary_directory = self.base / "injection-bin"
        binary_directory.mkdir()
        injector = self.base / "inject-cleanup.py"
        injector.write_text("""import errno
import os
from pathlib import Path
import shutil
import sys
from unittest import mock

source = sys.stdin.read()
sys.argv = ["cleanup"] + sys.argv[4:]
mode = os.environ["INJECTION_MODE"]
receipt = Path(os.environ["INJECTION_RECEIPT"])

def record_injection():
    with receipt.open("ab") as opened:
        opened.write(mode.encode("ascii") + bytes([10]))

if mode == "replace-after-validation":
    original = os.stat
    path = Path(sys.argv[1])
    replaced = False
    def replacement(name, *args, **kwargs):
        global replaced
        visible = original(name, *args, **kwargs)
        if not replaced and name == path.name and kwargs.get("dir_fd") is not None:
            # Return the real observation, then let traversal meet the changed namespace.
            replaced = True
            record_injection()
            path.rename(str(path) + ".original")
            path.mkdir()
            (path / "third-party").write_text("preserve replacement")
            (path / "nested").mkdir()
            (path / "nested/third-party").write_text("preserve nested replacement")
        return visible
    boundary = mock.patch("os.stat", side_effect=replacement)
elif mode == "wrong-owner":
    real_euid = os.geteuid
    def wrong_owner():
        if sys._getframe(1).f_code.co_filename == "actual-root-cleanup":
            record_injection()
            return real_euid() + 1
        return real_euid()
    boundary = mock.patch("os.geteuid", new=wrong_owner)
elif mode == "observation-error":
    real_stat = os.stat
    def refused_stat(name, *args, **kwargs):
        if (sys._getframe(1).f_code.co_filename == "actual-root-cleanup"
                and name == Path(sys.argv[1]).name and kwargs.get("dir_fd") is not None
                and kwargs.get("follow_symlinks") is False):
            record_injection()
            raise OSError(errno.EIO, "synthetic I/O failure")
        return real_stat(name, *args, **kwargs)
    boundary = mock.patch("os.stat", new=refused_stat)
elif mode == "no-fd-safe-rmtree":
    real_rmtree = shutil.rmtree
    class UnavailableSafeRecursion:
        @property
        def avoids_symlink_attacks(self):
            if sys._getframe(1).f_code.co_filename != "actual-root-cleanup":
                return real_rmtree.avoids_symlink_attacks
            record_injection()
            return False

        def __call__(self, *args, **kwargs):
            return real_rmtree(*args, **kwargs)

    boundary = mock.patch("shutil.rmtree", new=UnavailableSafeRecursion())
else:
    raise RuntimeError("unexpected injection mode")
with boundary:
    exec(compile(source, "actual-root-cleanup", "exec"), {"__name__": "__main__"})
""")
        wrapper = binary_directory / "python3"
        wrapper.write_text("""#!/usr/bin/env bash
exec "${REAL_PYTHON}" -I -B "${INJECTOR}" "$@"
""")
        wrapper.chmod(0o700)
        receipt = self.base / "cleanup-injection-receipt"
        result = self.shell(ADMIT_ROOT + """
printf owned >"${TEST_ROOT}/owned"
mkdir "${TEST_ROOT}/nested"
printf owned >"${TEST_ROOT}/nested/owned"
export PATH="${INJECTION_BIN}:${PATH}"
""", env={"REAL_PYTHON": sys.executable, "INJECTOR": str(injector),
                  "INJECTION_MODE": mode, "INJECTION_BIN": str(binary_directory),
                  "INJECTION_RECEIPT": str(receipt)})
        self.assertTrue(receipt.is_file(), "expected cleanup injection was not reached")
        reached = receipt.read_bytes().splitlines()
        self.assertTrue(reached, "expected cleanup injection was not reached")
        self.assertEqual(set(reached), {mode.encode("ascii")})
        return result

    def test_replacement_after_validation_never_redirects_traversal(self):
        result = self.injected_cleanup("replace-after-validation")
        self.assert_refused(result)
        self.assertEqual((self.root() / "third-party").read_text(), "preserve replacement")
        self.assertTrue((self.root() / "nested/third-party").is_file(), "replacement directory contents were removed")
        self.assertEqual((self.root() / "nested/third-party").read_text(), "preserve nested replacement")
        original = Path(str(self.root()) + ".original")
        self.assertTrue(original.is_dir())
        self.assertEqual(list(original.iterdir()), [])

    def test_mismatched_root_owner_preserves_owned_contents(self):
        result = self.injected_cleanup("wrong-owner")
        self.assert_refused(result)
        self.assertEqual((self.root() / "nested/owned").read_text(), "owned")

    def test_root_observation_error_preserves_owned_contents(self):
        result = self.injected_cleanup("observation-error")
        self.assert_refused(result)
        self.assertEqual((self.root() / "owned").read_text(), "owned")

    def test_missing_fd_safe_recursion_capability_refuses_cleanup(self):
        result = self.injected_cleanup("no-fd-safe-rmtree")
        self.assert_refused(result)
        self.assertEqual((self.root() / "owned").read_text(), "owned")

    def test_signals_preserve_status_and_clean_only_owned_root(self):
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        root_parent = os.open(self.tmp, directory_flags)
        self.addCleanup(os.close, root_parent)

        def parent_entries():
            try:
                return set(os.listdir(root_parent))
            except OSError:
                raise self.failureException("Cannot inspect the owned root parent") from None

        for received, expected in ((signal.SIGHUP, 129), (signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(signal=received):
                ready = Path(self.environment["READY"])
                ready.unlink(missing_ok=True)
                previous_entries = parent_entries()
                process = subprocess.Popen(
                    ["bash", "-c", "set -euo pipefail\n" + ADMIT_ROOT + """
ln -s "${FOREIGN}" "${TEST_ROOT}/external-link"
printf ready >"${READY}"
# Keep stdin open until the signal trap exits. A timeout gives Bash another
# opportunity to dispatch the trap. Any input or EOF is a fixture failure.
while :; do
    read_status=0
    IFS= read -r -d '' -n 1 -t 1 input || read_status=$?
    ((read_status > 128)) || exit 1
    [[ -z ${input} ]] || exit 1
done
"""], cwd=self.checkout, env=self.environment,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    deadline = time.monotonic() + 10
                    while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(ready.exists(), "owner shell did not reach signal rendezvous")
                    try:
                        root = self.root()
                        if root.parent != self.tmp:
                            self.fail("Unexpected owned root location")
                        if root.name in previous_entries or parent_entries() != previous_entries | {root.name}:
                            self.fail("Unexpected new owned root")
                        root_fd = os.open(root.name, directory_flags, dir_fd=root_parent)
                        self.addCleanup(os.close, root_fd)
                        link = os.readlink("external-link", dir_fd=root_fd)
                    except OSError:
                        raise self.failureException("Cannot authenticate the owned root before signalling") from None
                    if link != os.fspath(self.foreign):
                        self.fail("Unexpected link in the owned root")
                    process.send_signal(received)
                    process.wait(timeout=10)
                    stdout, stderr = process.communicate(timeout=2)
                    self.assertEqual(process.returncode, expected, stdout + stderr)
                    if parent_entries() != previous_entries:
                        self.fail("Unexpected entries after owned root cleanup")
                    try:
                        links = os.fstat(root_fd).st_nlink
                    except OSError:
                        raise self.failureException("Cannot inspect the owned root after signal cleanup") from None
                    if links:
                        self.fail("Owned root is still linked after signal cleanup")
                    self.assert_foreign_preserved()
                except BaseException as primary:
                    try:
                        if process.poll() is None:
                            process.kill()
                    except BaseException:
                        primary.add_note("Stopping the signal fixture owner also failed.")
                    try:
                        process.communicate(timeout=2)
                    except BaseException:
                        primary.add_note("Collecting the signal fixture owner also failed.")
                    raise

    def relative_probe(self, mode="valid", *, cwd=None, extra=""):
        gui = self.base / "synthetic-gui"
        gui.write_text("""#!/usr/bin/env bash
set -euo pipefail
printf '%s' "$PWD" >"${PROBE_CWD}"
case ${PROBE_MODE} in
    directory) mkdir -- "${XDG_CONFIG_HOME}" ;;
    dangling-link) ln -s missing-target "${XDG_STATE_HOME}" ;;
    no-write) exit 0 ;;
esac
mkdir -p -- "${HOME}/.config/yt-dlp-aria2-downloader"
printf 'output_dir=%s\\n' "${OUTPUT_DIR}" >"${HOME}/.config/yt-dlp-aria2-downloader/gui.conf"
""")
        gui.chmod(0o700)
        return self.shell(ADMIT_ROOT + """
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-gui.sh"
before=${PWD}
""" + extra + """
test_mock_gui_relative_xdg_fallback
[[ ${PWD} == "${before}" ]]
""", cwd=cwd, env={"GUI_UNDER_TEST": str(gui), "PROBE_MODE": mode,
                      "PROBE_CWD": str(self.base / "probe-cwd")})

    def test_preexisting_checkout_paths_survive_from_two_working_directories(self):
        historical = []
        for name in ("relative-config-home", "relative-state-home"):
            path = self.checkout / name
            path.mkdir()
            sentinel = path / "sentinel"
            sentinel.write_bytes(b"preexisting\x00data")
            historical.append((sentinel, sentinel.stat()))
        alternate = self.base / "alternate-cwd"
        alternate.mkdir()
        for cwd in (self.checkout, alternate):
            with self.subTest(cwd=cwd.name):
                result = self.relative_probe(cwd=cwd)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                for sentinel, identity in historical:
                    self.assert_sentinel_preserved(sentinel, identity, b"preexisting\x00data")
                probe_cwd = Path(os.fsdecode((self.base / "probe-cwd").read_bytes()))
                root = self.root()
                self.assertTrue(probe_cwd.parent == root, "Unexpected probe working directory")
                self.assertTrue(root.parent == self.tmp, "Unexpected owned root location")
                self.assertFalse(any(self.tmp.iterdir()), "Private fixture directory still contains an entry")
                self.assert_foreign_preserved()

    def test_relative_directory_usage_is_rejected(self):
        result = self.relative_probe("directory")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("The GUI used a relative XDG", result.stderr)

    def test_relative_fallback_requires_a_new_configuration(self):
        config = self.home / ".config/yt-dlp-aria2-downloader/gui.conf"
        config.parent.mkdir(parents=True)
        content = f"output_dir={self.output}\n"
        config.write_text(content, encoding="utf-8")
        result = self.relative_probe("no-write")
        self.assertTrue((self.base / "probe-cwd").is_file(), "GUI injection was not reached")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("relative XDG homes fall back to HOME: not a regular file:", result.stderr)
        self.assertEqual(config.read_text(encoding="utf-8"), content)

    def test_relative_dangling_symlink_usage_is_rejected(self):
        result = self.relative_probe("dangling-link")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("The GUI used a relative XDG", result.stderr)
        self.assert_foreign_preserved()

    def test_failed_probe_chdir_never_launches_gui(self):
        result = self.relative_probe(extra=r"""
cd() {
    local -a homes=("${TEST_ROOT}"/*/home)
    [[ $# == 2 && $1 == -- && ${#homes[@]} == 1 && -d ${homes[0]} && ! -L ${homes[0]} &&
        $2/home == "${homes[0]}" && ! -L $2 ]] || return 64
    printf '%s\n' 'refused' >>"${OBSERVED_ROOT}.cd" || return 74
    return 17
}
""")
        call = self.base / "observed-root.cd"
        self.assertTrue(call.is_file(), "the injected cd refusal was not reached on the private directory")
        self.assertEqual(call.read_bytes(), b"refused\n", "expected exactly one injected cd refusal")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse((self.base / "probe-cwd").exists())
        self.assertFalse((self.home / ".config").exists())
        self.assert_foreign_preserved()

    def test_prepared_mock_logs_report_activity_and_lost_observation(self):
        lost = "TEST ERROR: A prepared mock activity log could not be verified.\n"
        activity = "FAIL: mock activity recorded.\n"
        marker = "private fixture record"
        for case, status, diagnostic in (
            ("unchanged", 0, ""),
            ("written-unlinked", 1, activity + lost),
            ("empty-unlinked", 2, lost),
        ):
            with self.subTest(case=case):
                root = self.base / case
                root.mkdir()
                result = self.shell(r"""
source "${SOURCE_ROOT}/tests/lib/assert.sh"
source "${SOURCE_ROOT}/tests/lib/mock-common.sh"
prepare_argument_log observed
reference=$(capture_empty_mock_logs "${MOCK_ARG_LOG}" "${MOCK_POST_CALL_LOG}") || exit "$?"
if [[ $TRIAL == written-unlinked ]]; then
    printf '%s\n' "$MARKER" >"$MOCK_POST_CALL_LOG"
fi
cp -- "$MOCK_POST_CALL_LOG" "$TEST_ROOT/before-removal"
if [[ $TRIAL != unchanged ]]; then
    unlink -- "$MOCK_POST_CALL_LOG"
fi
printf '%s\n' "$TRIAL" >"$TEST_ROOT/action"
printf '%s' "$MOCK_POST_CALL_LOG" >"$TEST_ROOT/channel-path"
assert_mock_logs_stayed_empty "$reference" 'mock activity recorded.' "$MOCK_ARG_LOG" "$MOCK_POST_CALL_LOG"
printf 'completed\n' >"$TEST_ROOT/accepted"
""", env={"TEST_ROOT": str(root), "TRIAL": case, "MARKER": marker})
                self.assertEqual((root / "action").read_bytes(), (case + "\n").encode("ascii"))
                channel = Path(os.fsdecode((root / "channel-path").read_bytes()))
                self.assertEqual(channel.parent, root)
                before = (marker + "\n").encode("ascii") if case == "written-unlinked" else b""
                self.assertEqual((root / "before-removal").read_bytes(), before)
                self.assertEqual((result.returncode, result.stderr), (status, diagnostic))
                self.assertNotIn(marker, result.stdout)
                if status:
                    with self.assertRaises(FileNotFoundError):
                        channel.lstat()
                    with self.assertRaises(FileNotFoundError):
                        (root / "accepted").lstat()
                else:
                    self.assertEqual(channel.read_bytes(), b"")
                    self.assertEqual((root / "accepted").read_bytes(), b"completed\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
