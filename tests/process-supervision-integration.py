# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui tests/process-supervision-integration.py.

Independent process observation and deterministic session/timeout regressions.
Rescue happens only after assertions; test subreaping is not application reaping.
"""

import ast
import ctypes
import errno
import gc
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import ModuleType, SimpleNamespace
import unittest
import weakref
from unittest import mock

PROJECT = Path(__file__).resolve().parent.parent
SOURCE_DIR = PROJECT / 'src'


def load_module(name: str, path: Path) -> ModuleType:
    """Create a fresh module without registering it in sys.modules."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f'Missing module loader for {name}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


observer = load_module('observer', PROJECT / 'tests/process-observer.py')


@contextmanager
def denied_procfs_enumeration(error):
    """Expose whether this scope reached the denied /proc enumeration."""
    attempted = mock.Mock(name='procfs enumeration')
    with ExitStack() as stack:
        for name in ('scandir', 'listdir'):
            original = getattr(os, name)

            def denied(path='.', original=original):
                if not isinstance(path, int) and os.fspath(path) == '/proc':
                    attempted()
                    raise error
                return original(path)

            stack.enter_context(mock.patch.object(os, name, side_effect=denied))
        yield attempted


class DisplayReadinessTests(unittest.TestCase):
    @staticmethod
    def helper():
        return load_module('zenity_events', PROJECT / 'tests/zenity-x11-events.py')

    def check_fragmented_frame(self, read_number):
        import threading
        reader, writer = os.pipe()
        continuation = threading.Event()
        first_read = threading.Event()
        received = bytearray()
        writer_errors = []
        real_read, real_select = os.read, select.select

        def produce():
            try:
                os.write(writer, b'17')
                if not continuation.wait(3):
                    raise AssertionError('reader never requested the display terminator')
                os.write(writer, b'\n')
            except BaseException as error:
                writer_errors.append(error)

        def observe_read(fd, size):
            data = real_read(fd, size)
            if fd == reader:
                received.extend(data)
                if received == b'17':
                    first_read.set()
            return data

        def observe_select(readers, writers, exceptional, timeout=None):
            if reader in readers and first_read.is_set():
                continuation.set()
            return real_select(readers, writers, exceptional, timeout)

        producer = threading.Thread(target=produce)
        producer.start()
        try:
            with mock.patch.object(os, 'read', side_effect=observe_read), \
                    mock.patch.object(select, 'select', side_effect=observe_select):
                self.assertEqual(read_number(reader), b'17')
            self.assertTrue(continuation.is_set(),
                            'display number accepted before its newline was received')
            producer.join(3)
            self.assertFalse(producer.is_alive(), 'display producer did not finish')
            self.assertEqual(writer_errors, [])
        finally:
            os.close(reader)
            continuation.set()
            producer.join(3)
            os.close(writer)

    def test_display_number_waits_for_the_complete_frame(self):
        self.check_fragmented_frame(self.helper().read_display_number)

        def premature_read(fd):
            select.select([fd], [], [], 10)
            return os.read(fd, 32).strip()

        with self.assertRaisesRegex(AssertionError, 'accepted before its newline'):
            self.check_fragmented_frame(premature_read)

    def test_display_number_rejects_incomplete_and_invalid_frames(self):
        read_number = self.helper().read_display_number
        for payload in (b'', b'17', b'not-a-number\n', b'1' * 33 + b'\n',
                        b' 17\n', b'17\t\n', b'17\r\n'):
            with self.subTest(payload=payload):
                reader, writer = os.pipe()
                try:
                    os.write(writer, payload)
                    os.close(writer)
                    writer = None
                    with self.assertRaisesRegex(RuntimeError, r'^Invalid dedicated Xwayland display$'):
                        read_number(reader)
                finally:
                    os.close(reader)
                    if writer is not None:
                        os.close(writer)

    def test_complete_display_number_survives_writer_exit(self):
        read_number = self.helper().read_display_number
        reader, writer = os.pipe()
        with os.fdopen(reader, 'rb') as source:
            with os.fdopen(writer, 'wb') as producer:
                self.assertEqual(producer.write(b'17\n'), 3)
            self.assertEqual(read_number(source.fileno()), b'17')


class ObservationFailureTests(unittest.TestCase):
    """The consumer must propagate native refusals even when rescue succeeds."""

    def test_isolated_runner_refuses_existing_children_and_keeps_first_error(self):
        primary = ValueError('observation interrupted')
        command = ['private-fixture']
        with (mock.patch.object(observer.subprocess, 'Popen') as launch,
              mock.patch.object(observer.os, 'waitid', return_value=None) as ownership,
              mock.patch.object(observer.signal, 'getsignal', return_value=signal.SIG_DFL),
              mock.patch.object(observer.threading, 'active_count', return_value=1)):
            with self.assertRaisesRegex(RuntimeError, 'already owns another process'):
                with observer.isolated_runner_process(command, env={}):
                    self.fail('accepted unrelated child')
            launch.assert_not_called()
            ownership.assert_called_once_with(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            ownership.side_effect = ChildProcessError
            runner = launch.return_value
            runner.returncode = None
            runner.stdout.close.side_effect = OSError(errno.EIO, 'private path')
            with (mock.patch.object(observer, '_drain_runner_orphans') as drain,
                  self.assertRaises(ValueError) as caught):
                with observer.isolated_runner_process(command, env={}) as process:
                    self.assertIs(process, runner)
                    raise primary
            self.assertIs(caught.exception, primary)
            self.assertEqual(primary.__notes__,
                             [f'Runner stdout close also failed (errno {errno.EIO}).'])
            runner.kill.assert_called_once_with()
            runner.wait.assert_called_once_with(timeout=3)
            runner.stderr.close.assert_called_once_with()
            drain.assert_called_once_with()

    def test_escalation_witness_distinguishes_absent_invalid_and_matching_records(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = ProcessTests()
            fixture.root = Path(directory)
            witness = fixture.root / 'force-order'
            self.assertEqual(fixture.escalation_witness(41, 52), 'absent')
            witness.write_bytes(b'41 53 1 1')
            self.assertEqual(fixture.escalation_witness(41, 52), 'invalid')
            witness.write_bytes(b'41 52 1 0')
            with mock.patch.object(fixture, 'witness_age_ms', return_value=7):
                self.assertEqual(fixture.escalation_witness(41, 52), 'before=1,after=0 witness_age_ms=7')

    def test_wait_file_reports_exit_without_draining_inherited_pipes(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = ProcessTests()
            fixture.root = Path(directory)
            for status in (0, -signal.SIGKILL):
                with self.subTest(status=status):
                    process = mock.Mock(spec=subprocess.Popen)
                    process.poll.return_value = status
                    if status:
                        process.communicate.side_effect = subprocess.TimeoutExpired('fixture', 5)
                    else:
                        process.communicate.return_value = (b'private output', b'private diagnostic')
                    with self.assertRaises(self.failureException) as caught:
                        fixture.wait_file('ready', process)
                    process.poll.assert_called_once_with()
                    process.communicate.assert_not_called()
                    self.assertEqual(str(caught.exception), f'fixture exited before ready (status {status})')

    def test_wait_file_checks_the_marker_at_exit_and_preserves_read_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = ProcessTests()
            fixture.root = Path(directory)
            process = mock.Mock(spec=subprocess.Popen)
            marker = fixture.root / 'timeout.stat'
            payload = b'123 (name-\xff) S 1\n'

            def publish_and_exit():
                marker.write_bytes(payload)
                return 0

            process.poll.side_effect = publish_and_exit
            value = fixture.wait_file('timeout.stat', process)
            process.poll.assert_called_once_with()
            self.assertEqual(value.encode('utf-8', 'surrogateescape'), payload)
            process.poll.side_effect = None
            process.poll.return_value = 23
            failure = OSError(errno.EIO, 'synthetic read failure')
            with mock.patch.object(Path, 'read_bytes', side_effect=failure) as read:
                with self.assertRaises(OSError) as caught:
                    fixture.wait_file('timeout.stat', process)
            read.assert_called_once_with()
            self.assertIs(caught.exception, failure)
            process.communicate.assert_not_called()

    def test_subreaper_refusal_stops_process_fixture_admission(self):
        for number in (errno.EPERM, errno.EINVAL):
            with (self.subTest(number=number),
                  mock.patch.object(ctypes, 'CDLL') as library,
                  mock.patch.object(ctypes, 'get_errno', return_value=number) as failed_errno,
                  mock.patch.object(tempfile, 'TemporaryDirectory') as workspace):
                order = mock.Mock()
                order.attach_mock(library.return_value.prctl, 'prctl')
                order.attach_mock(failed_errno, 'get_errno')
                library.return_value.prctl.return_value = -1
                with self.assertRaises(OSError) as caught:
                    ProcessTests().setUp()
                self.assertEqual(caught.exception.errno, number)
                self.assertIs(type(caught.exception), PermissionError if number == errno.EPERM else OSError)
                library.assert_called_once_with(None, use_errno=True)
                self.assertEqual(order.mock_calls,
                                 [mock.call.prctl(36, 1, 0, 0, 0), mock.call.get_errno()],
                                 'fixture must read errno after the failed prctl')
                workspace.assert_not_called()

    def test_setup_refusal_cleans_only_its_unstarted_workspace(self):
        for cleanup_fails in (False, True):
            with self.subTest(cleanup_fails=cleanup_fails), tempfile.TemporaryDirectory() as parent:
                primary = OSError(errno.EIO, 'controlled observer admission failure')
                workspace = tempfile.TemporaryDirectory(dir=parent, delete=False)
                owned = os.lstat(workspace.name)
                options = ({'side_effect': OSError(errno.EBUSY, 'private cleanup detail')}
                           if cleanup_fails else {'wraps': workspace.cleanup})
                with (mock.patch.object(tempfile, 'TemporaryDirectory', return_value=workspace) as allocate,
                      mock.patch.object(workspace, 'cleanup', **options) as cleanup,
                      mock.patch.object(observer, 'Observer', side_effect=primary) as admit):
                    case = ProcessTests()
                    with self.assertRaises(OSError) as caught:
                        case.setUp()
                    self.assertIs(caught.exception, primary)
                    allocate.assert_called_once_with(prefix='process-contract-', delete=False)
                    admit.assert_called_once_with(case.token)
                    cleanup.assert_called_once_with()
                if cleanup_fails:
                    self.assertTrue(os.path.samestat(owned, os.lstat(workspace.name)))
                else:
                    self.assertEqual(os.listdir(parent), [])
                self.assertEqual(getattr(primary, '__notes__', []),
                                 ['Process fixture workspace cleanup also failed during setup.'] if cleanup_fails else [])

    def test_supervisor_requires_bounded_delays_and_command(self):
        module = ProcessTests.supervisor_module()

        def arguments(timeout, grace, *command):
            return mock.patch.object(sys, 'argv', [
                'supervisor', '--timeout', timeout, '--grace', grace, '--', *command])

        with (arguments('86399.5', '60', 'tool', '--flag', ''),
              mock.patch.object(module, 'supervise', return_value=23) as supervise):
            self.assertEqual(module.main(), 23)
            supervise.assert_called_once_with(['tool', '--flag', ''], 86399.5, 60)

        for args in (('1', '1'), ('1', '1', ''), ('1', '1', '', 'tool'),
                     ('0', '1', 'tool'), ('1', '0', 'tool'), ('86400', '1', 'tool'),
                     ('1', '60.1', 'tool'), ('nan', '1', 'tool'), ('1', 'nan', 'tool')):
            with (self.subTest(args=args), arguments(*args),
                  mock.patch.object(module, 'supervise') as supervise,
                  redirect_stderr(io.StringIO()) as errors):
                with self.assertRaises(SystemExit) as stopped:
                    module.main()
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn('a bounded positive timeout, grace and command are required', errors.getvalue())
                supervise.assert_not_called()

    def test_supervisor_cont_escalates_only_after_a_shutdown_request(self):
        module = ProcessTests.supervisor_module()
        pid = 42000
        hup, cont, kill = signal.SIGHUP, signal.SIGCONT, signal.SIGKILL

        # All three polls precede the grace deadline. Only a CONT after
        # the request forces KILL, even before the first delivery. Repeat
        # it while the session is live, including after an accepted KILL.
        # A timeout TERM alone does not turn CONT into a force request.
        for phase, timeout, status, expected in (
                ('before', 10, 129, [hup]),
                ('pending', 10, 129, [kill, kill, kill]),
                ('during', 10, 129, [hup, kill, kill]),
                ('timeout', 1, 124, [signal.SIGTERM])):
            handlers, deliveries = {}, []

            def active(session):
                self.assertEqual(session, pid)
                if phase == 'timeout':
                    if census.call_count == 2:
                        handlers[cont](cont, None)
                elif census.call_count == 1:
                    if phase == 'before':
                        handlers[cont](cont, None)
                    handlers[hup](hup, None)
                    if phase == 'pending':
                        handlers[cont](cont, None)
                return census.call_count <= 3

            def deliver(session, number, *, skip_leader):
                deliveries.append((pause.call_count, session, number, skip_leader))
                if phase == 'during' and len(deliveries) == 1:
                    handlers[cont](cont, None)
                return True

            with (self.subTest(phase=phase),
                  mock.patch.object(module, 'check_capabilities'),
                  mock.patch.object(signal, 'signal', side_effect=handlers.__setitem__),
                  mock.patch.object(signal, 'pthread_sigmask', return_value=set()),
                  mock.patch.object(os, 'fork', return_value=pid),
                  mock.patch.object(os, 'waitid', return_value=object()),
                  mock.patch.object(os, 'waitpid', return_value=(pid, 0)) as reap,
                  mock.patch.object(time, 'monotonic', side_effect=[0, 1, 1.25, 1.5]),
                  mock.patch.object(module, 'pause_before_poll') as pause,
                  mock.patch.object(module, 'session_alive', side_effect=active) as census,
                  mock.patch.object(module, 'signal_starting_child') as direct,
                  mock.patch.object(module, 'signal_session', side_effect=deliver)):
                self.assertEqual(module.supervise(['unused-command'], timeout, 1), status)
                self.assertEqual(deliveries, [(poll, pid, number, False) for poll, number in enumerate(expected)])
                self.assertEqual((census.call_count, pause.call_count), (4, 3))
                direct.assert_not_called()
                reap.assert_called_once_with(pid, 0)

    def test_capability_probe_requires_exclusive_child_collection(self):
        module = ProcessTests.supervisor_module()
        for disposition in (signal.SIG_IGN, signal.default_int_handler):
            with (self.subTest(disposition=disposition),
                  mock.patch.object(signal, 'getsignal', return_value=disposition) as observed,
                  mock.patch.object(os, 'fork', side_effect=AssertionError('unexpected probe child')),
                  mock.patch.object(sys, 'argv', ['supervisor', '--check-capabilities']),
                  redirect_stderr(io.StringIO()) as errors):
                self.assertEqual(module.main(), 69)
                observed.assert_called_once_with(signal.SIGCHLD)
                self.assertEqual(errors.getvalue(),
                                 'Error: required Linux process supervision capabilities are unavailable. '
                                 f'cause=OSError errno={errno.ECHILD}\n')

    def test_capability_admission_continues_after_disappearance(self):
        module = ProcessTests.supervisor_module()
        paths = [Path(f'/fixture/{pid}/stat') for pid in (101, 102, 103)]
        own = ['S', '0', '101', '101', *(['0'] * 15), '14']
        replies = [own, FileNotFoundError(), PermissionError(errno.EACCES, 'private stat')]
        with (mock.patch.object(signal, 'getsignal', return_value=signal.SIG_DFL),
              mock.patch.object(module, 'process_paths', return_value=paths),
              mock.patch.object(module, 'process_stat', side_effect=replies) as read,
              mock.patch.object(signal, 'signal', side_effect=AssertionError('unexpected handler')),
              mock.patch.object(os, 'fork', side_effect=AssertionError('unexpected launch')),
              redirect_stderr(io.StringIO()) as errors):
            self.assertEqual(module.supervise(['unused-command'], 1, .1), 69)
            self.assertEqual(read.call_args_list, [mock.call(path) for path in paths])
            self.assertEqual(errors.getvalue(),
                             'Error: required Linux process supervision capabilities are unavailable. '
                             f'cause=PermissionError errno={errno.EACCES}\n')

    def test_capability_probe_restores_mask_and_preserves_first_failure(self):
        module = ProcessTests.supervisor_module()
        command = ['supervisor', '--check-capabilities']
        target = Path('/fixture/101/stat')
        row = ['S', '0', '101', '101', *(['0'] * 15), '14']
        old_mask = {signal.SIGUSR1}
        blocked = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
        rejected = {
            'early-exit': 'unable to observe the supervision probe stop',
            'stopped-exit': 'the stopped supervision probe unexpectedly exited',
            'missing-exit': 'unable to retain the supervision probe status',
        }
        for mode in ('nominal', 'send-close', 'close', 'close-restore',
                     'send-close-restore', 'fork-restore', 'cli-send-close', 'restore',
                     'send-reap-close-restore', 'supervise-send-close',
                     'reap-io', 'reap-io-denied', 'reap-io-pending', 'reap-io-mismatch',
                     'send-reap-io-close-restore', 'send-reap-io-pending-close-restore',
                     'send-kill-close-restore', 'kill', 'kill-reap', 'interrupt-restore',
                     'send-interrupt-restore', 'interrupt-send-close',
                     'child-complete', 'child-interrupted', *rejected,
                     'lost-stop', 'lost-poll', 'lost-exit-close-restore'):
            with self.subTest(mode=mode), ExitStack() as patches:
                events = []
                denied = PermissionError(errno.EACCES, 'private probe marker')
                close_fault = OSError(errno.EIO, 'private close marker')
                restore_fault = OSError(errno.EINVAL, 'private mask marker')
                recover = 'reap-io' in mode
                reap_fault = OSError(errno.EIO if recover else errno.ECHILD, 'private reap marker')
                kill_fault = OSError(errno.EPERM, 'private kill marker')
                lost = ChildProcessError(errno.ECHILD, 'private observation marker')
                interrupt = KeyboardInterrupt()
                child = mode.startswith('child-')
                interrupted_restore = mode in ('interrupt-restore', 'send-interrupt-restore')

                def operation(name, expected, value=None, error=None):
                    def call(*args):
                        self.assertEqual(args, expected, name)
                        events.append(name)
                        if error is not None:
                            raise error
                        return value
                    return call

                def mask(how, values):
                    if how == signal.SIG_BLOCK:
                        return operation('block', (blocked,), old_mask)(values)
                    self.assertEqual(how, signal.SIG_SETMASK)
                    self.assertIs(values, old_mask)
                    return operation('restore', (old_mask,), error=(
                        interrupt if interrupted_restore else restore_fault if 'restore' in mode else None))(values)

                def send(descriptor, number):
                    return operation(f'send-{int(number)}', (912, number), error=(
                        interrupt if mode == 'interrupt-send-close' and number == 0 else
                        denied if number == 0 and 'send' in mode else None))(descriptor, number)

                def waitid(kind, pid, options):
                    self.assertEqual((kind, pid), (os.P_PID, 813))
                    if options == os.WEXITED | os.WNOHANG:
                        self.assertTrue(recover)
                        events.append('collect')
                        if mode == 'reap-io-denied':
                            raise denied
                        if 'reap-io-pending' in mode:
                            return None
                        return SimpleNamespace(si_pid=814 if mode == 'reap-io-mismatch' else 813)
                    first = os.WSTOPPED | os.WEXITED | os.WNOWAIT
                    if mode == 'early-exit':
                        self.assertEqual(options, first)
                        events.append('waitid-exit')
                        return SimpleNamespace(si_code=os.CLD_EXITED)
                    exit_event = SimpleNamespace(si_code=os.CLD_KILLED)
                    replies = {first: SimpleNamespace(si_code=os.CLD_STOPPED),
                               os.WEXITED | os.WNOHANG | os.WNOWAIT: exit_event if mode == 'stopped-exit' else None,
                               os.WEXITED | os.WNOWAIT: None if mode == 'missing-exit' else exit_event}
                    self.assertIn(options, replies, 'unexpected capability probe wait flags')
                    events.append('waitid')
                    if ((mode == 'lost-stop' and options == first)
                            or (mode == 'lost-poll' and options == os.WEXITED | os.WNOHANG | os.WNOWAIT)
                            or (mode == 'lost-exit-close-restore' and options == os.WEXITED | os.WNOWAIT)):
                        raise lost
                    return replies[options]

                # Only these process APIs exist on the injected modules.
                fake_os = SimpleNamespace(
                    getpid=lambda: 101, fork=operation('fork', (), 0 if child else 813,
                                                      denied if 'fork' in mode else None),
                    pidfd_open=operation('open', (813,), 912),
                    kill=operation('kill', (813, signal.SIGKILL), error=kill_fault if 'kill' in mode else None),
                    waitpid=operation('reap', (813, os.WNOHANG if 'kill' in mode else 0),
                                      (0, 0) if mode == 'send-kill-close-restore' else (813, 0),
                                      reap_fault if 'reap' in mode else None),
                    waitid=waitid,
                    close=operation('close', (912,), error=close_fault if 'close' in mode else None),
                    waitstatus_to_exitcode=os.waitstatus_to_exitcode,
                    **{name: getattr(os, name) for name in
                       ('P_PID', 'WEXITED', 'WSTOPPED', 'WNOWAIT', 'WNOHANG', 'CLD_STOPPED')})
                fake_signal = SimpleNamespace(
                    getsignal=mock.Mock(return_value=signal.SIG_DFL),
                    SIGCHLD=signal.SIGCHLD, SIG_DFL=signal.SIG_DFL,
                    pthread_sigmask=mask, pidfd_send_signal=send,
                    **{name: getattr(signal, name) for name in
                       ('SIG_BLOCK', 'SIG_SETMASK', 'SIGHUP', 'SIGINT', 'SIGTERM',
                        'SIGCONT', 'SIGKILL', 'SIGSTOP')})
                patches.enter_context(mock.patch.object(module, 'os', fake_os))
                patches.enter_context(mock.patch.object(module, 'signal', fake_signal))
                patches.enter_context(mock.patch.object(module, 'process_paths', return_value=[target]))
                own = Path('/proc/101/task/101')

                def read_stat(path):
                    events.append(('stat', path))
                    return row

                patches.enter_context(mock.patch.object(module, 'process_stat', read_stat))
                read_children = operation('children', (own / 'children',), '')
                patches.enter_context(mock.patch.object(Path, 'read_text', autospec=True, side_effect=read_children))
                expected = [('stat', target), ('stat', own / 'stat'), 'children', 'block', 'fork']
                if child:
                    exit_status = 1 if mode == 'child-interrupted' else 0
                    terminated = SystemExit(exit_status)
                    fake_os._exit = operation('exit', (exit_status,), error=terminated)
                    sleep = operation('sleep', (2,), error=interrupt if exit_status else None)
                    patches.enter_context(mock.patch.object(module, 'time', SimpleNamespace(sleep=sleep)))
                    # The mock never exits this Python interpreter.
                    with self.assertRaises((SystemExit, KeyboardInterrupt)) as stopped:
                        module.check_capabilities()
                    self.assertEqual(events, expected + ['sleep', 'exit'])
                    self.assertIs(stopped.exception, terminated)
                    continue
                if 'interrupt' in mode:
                    patches.enter_context(mock.patch.object(sys, 'argv', command))
                    output = patches.enter_context(redirect_stderr(io.StringIO()))
                    with self.assertRaises((OSError, KeyboardInterrupt)) as interrupted:
                        module.main()
                elif mode.startswith(('cli', 'supervise')):
                    patches.enter_context(mock.patch.object(sys, 'argv', command))
                    output = patches.enter_context(redirect_stderr(io.StringIO()))
                    status = module.main() if mode.startswith('cli') else module.supervise(['unstarted'], 1, .1)
                    self.assertEqual(status, 69)
                elif mode == 'nominal':
                    self.assertIsNone(module.check_capabilities())
                    direct = events.copy()
                    events.clear()
                    with (mock.patch.object(sys, 'argv', command),
                          redirect_stdout(io.StringIO()) as output,
                          redirect_stderr(io.StringIO()) as errors):
                        status = module.main()
                    self.assertEqual(status, 0)
                    self.assertEqual((output.getvalue(), errors.getvalue()), ('', ''))
                    self.assertEqual(events, direct)
                elif mode in rejected:
                    with self.assertRaises(OSError) as refusal:
                        module.check_capabilities()
                    self.assertEqual(str(refusal.exception), rejected[mode])
                else:
                    with self.assertRaises(OSError) as caught:
                        module.check_capabilities()

                if 'fork' not in mode:
                    expected.extend(('open', 'send-0'))
                    if mode == 'early-exit':
                        expected.extend((f'send-{int(signal.SIGSTOP)}', 'waitid-exit'))
                    elif 'send' not in mode:
                        expected.extend((f'send-{int(signal.SIGSTOP)}', 'waitid'))
                        if mode != 'lost-stop':
                            expected.append('waitid')
                        if mode not in ('lost-stop', 'lost-poll', 'stopped-exit'):
                            expected.extend((f'send-{int(signal.SIGCONT)}', f'send-{int(signal.SIGKILL)}',
                                             'waitid'))
                    # ECHILD ends all operations on the numeric PID, including retirement.
                    if not mode.startswith('lost-'):
                        expected.extend(('kill', 'reap'))
                    if recover:
                        expected.append('collect')
                    expected.append('close')
                with self.subTest(observation='owned cleanup phases and injections'):
                    self.assertEqual(events, expected + ['restore'])
                if 'interrupt' in mode:
                    self.assertIs(interrupted.exception, interrupt)
                    self.assertEqual(output.getvalue(), '')
                    if mode == 'send-interrupt-restore':
                        self.assertIs(interrupt.__context__, denied)
                        self.assertTrue(interrupt.__suppress_context__)
                    elif mode == 'interrupt-send-close':
                        self.assertEqual(interrupt.__notes__, ['capability probe pidfd close failed'])
                elif mode.startswith(('cli', 'supervise')):
                    self.assertEqual(output.getvalue(),
                                     'Error: required Linux process supervision capabilities are unavailable. '
                                     f'cause=PermissionError errno={errno.EACCES}\n')
                elif mode != 'nominal' and mode not in rejected:
                    if mode.startswith('lost-'):
                        primary = lost
                    elif 'fork' in mode or 'send' in mode:
                        primary = denied
                    elif 'kill' in mode:
                        primary = kill_fault
                    elif recover:
                        primary = reap_fault
                    elif 'close' in mode:
                        primary = close_fault
                    else:
                        primary = restore_fault
                    self.assertIs(caught.exception, primary)
                    notes = []
                    if mode == 'kill-reap':
                        notes.append('capability probe nonblocking reap failed')
                    if recover:
                        confirmed = mode in ('reap-io', 'send-reap-io-close-restore')
                        observed = [] if confirmed else ['capability probe collection unconfirmed']
                        self.assertEqual(getattr(reap_fault, '__notes__', []), observed)
                        if primary is reap_fault:
                            notes.extend(observed)
                    if ('reap' in mode or 'kill' in mode) and primary not in (kill_fault, reap_fault):
                        notes.append('capability probe child retirement failed')
                    if 'close' in mode and primary is not close_fault:
                        notes.append('capability probe pidfd close failed')
                    if 'restore' in mode and primary is not restore_fault:
                        notes.append('capability probe mask restore failed')
                    self.assertEqual(getattr(primary, '__notes__', []), notes)

    def test_session_presence_requires_a_valid_identity_for_each_census_row(self):
        module = ProcessTests.supervisor_module()
        anchor, other = Path('/fixture/101/stat'), Path('/fixture/102/stat')
        anchor_row = ['Z', '1', '101', '101', *(['0'] * 15), '14']
        foreign = ['S', '1', '102', '102', *(['0'] * 15), '15']
        sentinel = ['R', '0', '-1', '-1', *(['0'] * 15), '15']
        cases = {
            'foreign': ([foreign, foreign], False),
            'namespace-zero': ([['S', '0', '0', '0', *foreign[4:]]] * 2, False),
            'terminal-sentinel': ([sentinel] * 2, True),
            'sentinel-in-second-scan': ([foreign, sentinel], True),
            'negative-session': ([[*foreign[:3], '-2', *foreign[4:]]] * 2, True),
            'missing-start': ([foreign[:4]] * 2, True),
            'invalid-start': ([[*foreign[:19], 'invalid']] * 2, True),
        }
        for case, (rows, must_wait) in cases.items():
            with self.subTest(case=case):
                consumed, anchor_events = [], []
                def read(path):
                    if path == anchor:
                        anchor_events.append(("read", anchor_row[19]))
                        return anchor_row
                    self.assertEqual(path, other)
                    self.assertLess(len(consumed), len(rows), 'unexpected extra census read')
                    value = rows[len(consumed)]
                    consumed.append(value)
                    return value
                def quiescent(pid, start):
                    self.assertEqual((pid, start), ('101', '14'))
                    anchor_events.append(('quiescent', start))
                    return True
                with (mock.patch.object(module, 'process_paths', return_value=[anchor, other]),
                      mock.patch.object(module, 'process_stat', side_effect=read),
                      mock.patch.object(module, 'process_quiescent', side_effect=quiescent)):
                    observed = module.session_alive(101)
                self.assertTrue(consumed, 'the controlled foreign row was never reached')
                if case == 'sentinel-in-second-scan' or not must_wait:
                    self.assertEqual(consumed, rows, 'the second census was never reached')
                if not must_wait:
                    self.assertEqual(anchor_events, [('read', '14'), ('quiescent', '14')] * 2,
                                     'absence requires both observations of the pinned generation')
                self.assertEqual(observed, must_wait, 'malformed census must keep the owner waiting')

        # An empty first census is an observation too. A new zombie changes
        # the inventory even though both scans found no running member.
        calls = mock.Mock()
        calls.paths.side_effect = [[other], [other, anchor]]
        calls.stat.side_effect = [foreign, foreign, anchor_row]
        calls.quiescent.return_value = True
        with (mock.patch.object(module, 'process_paths', calls.paths),
              mock.patch.object(module, 'process_stat', calls.stat),
              mock.patch.object(module, 'process_quiescent', calls.quiescent)):
            self.assertTrue(module.session_alive(101))
        self.assertEqual(calls.mock_calls, [
            mock.call.paths(), mock.call.stat(other), mock.call.paths(),
            mock.call.stat(other), mock.call.stat(anchor), mock.call.quiescent('101', '14')])

        # Reverse two quiescent members and vary one identity field at a time.
        zombie = [*anchor_row[:19], '15']
        for case, later, row, alive in (
                ('reordered', other, zombie, False),
                ('new-start', other, [*zombie[:19], '16'], True),
                ('new-path', Path('/fixture/103/stat'), zombie, True)):
            calls = mock.Mock()
            calls.paths.side_effect = [[anchor, other], [later, anchor]]
            calls.stat.side_effect = [anchor_row, zombie, row, anchor_row]
            calls.quiescent.return_value = True
            with (self.subTest(members=case),
                  mock.patch.object(module, 'process_paths', calls.paths),
                  mock.patch.object(module, 'process_stat', calls.stat),
                  mock.patch.object(module, 'process_quiescent', calls.quiescent)):
                self.assertIs(module.session_alive(101), alive)
                self.assertEqual(calls.mock_calls, [
                    mock.call.paths(), mock.call.stat(anchor), mock.call.quiescent('101', '14'),
                    mock.call.stat(other), mock.call.quiescent('102', '15'),
                    mock.call.paths(), mock.call.stat(later), mock.call.quiescent(later.parent.name, row[19]),
                    mock.call.stat(anchor), mock.call.quiescent('101', '14')])

        # No real pidfd or signal is used, even on a regression. The second
        # observation must match the admitted identity after opening the handle.
        member = ['S', '101', '101', '101', *foreign[4:]]
        invalid = [*member[:19], 'bad']
        malformed_sid = [*member[:3], '1_01', *member[4:]]
        for case, before, after, opened, sent in (
                ('current', member, member, True, True),
                ('bad-start', invalid, invalid, False, False),
                ('bad-sid', malformed_sid, member, False, False),
                ('changed-start', member, invalid, True, False),
                ('changed-sid', member, malformed_sid, True, False)):
            calls = mock.Mock()
            calls.pidfd_open.return_value = 912
            with (self.subTest(signal_case=case),
                  mock.patch.object(module, 'process_paths', return_value=[other]),
                  mock.patch.object(module, 'process_stat', side_effect=[before, after]) as observe,
                  mock.patch.object(module, 'os', calls), mock.patch.object(module, 'signal', calls)):
                calls.attach_mock(observe, 'identity')
                self.assertIs(module.signal_session(101, signal.SIGTERM), sent)
                expected = [mock.call.identity(other)]
                if opened:
                    expected.extend((mock.call.pidfd_open(102), mock.call.identity(other)))
                if sent:
                    expected.append(mock.call.pidfd_send_signal(912, signal.SIGTERM))
                if opened:
                    expected.append(mock.call.close(912))
                self.assertEqual(calls.mock_calls, expected)

    def test_session_signal_rechecks_each_member_after_pidfd_open(self):
        module = ProcessTests.supervisor_module()
        pids = (102, 106, 103, 104, 105)
        paths = [Path(f'/fixture/{pid}/stat') for pid in pids]
        handles = (912, PermissionError(), 913, 914, 915)
        member = ['S', '101', '101', '101', *(['0'] * 15), '15']
        # After one success, an open fails. Then one member leaves the session and
        # another PID is reused. Both changes leave valid decimal fields.
        moved = [*member[:2], '103', '103', *member[4:]]
        reused = [*member[:19], '16']
        subgroup = [*member[:2], '105', '101', *member[4:19], '17']
        calls = mock.Mock()
        calls.pidfd_open.side_effect = handles
        # A state change preserves identity. The last send fails, so the
        # first success must survive the skipped members and the failure.
        running = ['R', *member[1:]]
        calls.identity.side_effect = [member, running, member, member, moved, member, reused, subgroup, subgroup]
        calls.pidfd_send_signal.side_effect = [None, ProcessLookupError()]
        with (mock.patch.object(module, 'process_paths', return_value=paths),
              mock.patch.object(module, 'process_stat', calls.identity),
              mock.patch.object(module, 'os', calls), mock.patch.object(module, 'signal', calls)):
            self.assertIs(module.signal_session(101, signal.SIGTERM), True)

        expected = []
        for pid, path, fd in zip(pids, paths, handles, strict=True):
            expected.extend((mock.call.identity(path), mock.call.pidfd_open(pid)))
            if pid == 106:
                continue
            expected.append(mock.call.identity(path))
            if pid in (102, 105):
                expected.append(mock.call.pidfd_send_signal(fd, signal.SIGTERM))
            expected.append(mock.call.close(fd))
        self.assertEqual(calls.mock_calls, expected)

    def test_hls_retry_barrier_owns_accepted_connection_through_admission(self):
        module = ProcessTests.hls_witness_module()
        for phase in ('credentials', 'observation', 'blocking', 'wrong-peer', 'accepted'):
            with self.subTest(phase=phase), tempfile.TemporaryFile() as owned:
                witness = module.CancellationWitness.__new__(module.CancellationWitness)
                witness.listener = mock.Mock()
                witness.connection = None
                witness.server_pid, witness.server_start = 101, 9
                witness.request_time = None
                connection = mock.Mock()
                descriptor = owned.fileno()
                witness.listener.accept.return_value = (connection, None)
                first = OSError(errno.EACCES, 'private peer fixture')
                second = OSError(errno.EIO, 'private close fixture')
                peer = 202 if phase == 'wrong-peer' else 101
                connection.getsockopt.return_value = module.struct.pack('3i', peer, 1, 1)
                if phase == 'credentials':
                    connection.getsockopt.side_effect = first
                if phase == 'blocking':
                    connection.setblocking.side_effect = first
                connection.recv.side_effect = BlockingIOError()

                def close():
                    owned.close()
                    if phase != 'accepted':
                        raise second

                connection.close.side_effect = close
                who = mock.Mock(return_value={'start': 9}, side_effect=first if phase == 'observation' else None)
                with mock.patch.object(module, 'identity', who):
                    if phase == 'accepted':
                        self.assertFalse(witness.ready())
                        self.assertIs(witness.connection, connection)
                        connection.close.assert_not_called()
                        connection.recv.assert_called_once_with(64)
                        witness.connection.close()
                    else:
                        with self.assertRaises((OSError, AssertionError)) as caught:
                            witness.ready()
                        if phase == 'wrong-peer':
                            self.assertIs(type(caught.exception), AssertionError)
                            self.assertEqual(str(caught.exception), 'HLS retry barrier has an unexpected peer')
                        else:
                            self.assertIs(caught.exception, first)
                        self.assertEqual(getattr(caught.exception, '__notes__', []),
                                         [f'HLS cleanup also failed (unadmitted connection, errno {errno.EIO})'])
                        self.assertIsNone(witness.connection)
                        connection.recv.assert_not_called()
                witness.listener.accept.assert_called_once_with()
                connection.getsockopt.assert_called_once_with(
                    module.socket.SOL_SOCKET, module.socket.SO_PEERCRED, module.struct.calcsize('3i'))
                self.assertEqual(who.call_args_list, [] if phase == 'credentials' else [mock.call(peer)])
                self.assertEqual(connection.setblocking.call_args_list,
                                 [mock.call(False)] if phase in ('blocking', 'accepted') else [])
                connection.close.assert_called_once_with()
                with self.assertRaises(OSError) as closed:
                    os.fstat(descriptor)
                self.assertEqual(closed.exception.errno, errno.EBADF)

    def test_native_boolean_verdicts_require_the_exact_wire_type(self):
        module = ProcessTests.hls_witness_module()
        native = module.observer
        channel = native._Connection.__new__(native._Connection)
        channel.lock = native.threading.Lock()
        channel.process = mock.Mock()

        @contextmanager
        def reply(command, value):
            channel.process.reset_mock()
            channel.process.stdout.readline.return_value = json.dumps({'ok': value}).encode() + b'\n'
            yield
            channel.process.stdin.write.assert_called_once_with(command.encode('ascii') + b'\n')
            channel.process.stdin.flush.assert_called_once_with()
            channel.process.stdout.readline.assert_called_once()

        commands = ('TOKEN 27 41', 'QUIESCENT 27 5', 'REGISTER 27 5', 'ROOT 27 5', 'CHILD 27 5')
        acknowledgements = ('INIT 41 0', 'LEAF fixture')
        for command in (*commands, *acknowledgements):
            for invalid in (None, 0, 1, 'false', [], {}):
                with self.subTest(command=command, payload=type(invalid).__name__, value=invalid), reply(command, invalid):
                    with self.assertRaises(native.ObservationError) as caught:
                        channel.request(command)
                    self.assertEqual((caught.exception.errno, caught.exception.origin), (errno.EIO, 'protocol'))
            with self.subTest(command=command, value=True), reply(command, True):
                self.assertIs(channel.request(command), True)
            with self.subTest(command=command, value=False), reply(command, False):
                if command in commands:
                    self.assertIs(channel.request(command), False)
                else:
                    with self.assertRaises(native.ObservationError) as caught:
                        channel.request(command)
                    self.assertEqual((caught.exception.errno, caught.exception.origin), (errno.EIO, 'protocol'))

        row = dict(state='S', start=5, parent=1, group=27, session=27)
        witness = module.CancellationWitness.__new__(module.CancellationWitness)
        witness.records, witness.descriptors = {}, {}
        witness.descendants_at_signal = ((27, 5),)
        witness.sample = mock.Mock(return_value={})
        with mock.patch.object(module, 'identity', return_value=row) as identity, \
                mock.patch.object(native, '_utility', return_value=channel):
            for value, expected in ((False, False), (True, True), ('false', None)):
                with self.subTest(verdict=value), reply('QUIESCENT 27 5', value):
                    identity.reset_mock()
                    if expected is None:
                        with self.assertRaises(native.ObservationError) as refusal:
                            witness.quiescent()
                        self.assertEqual((refusal.exception.errno, refusal.exception.origin), (errno.EIO, 'protocol'))
                    else:
                        self.assertIs(witness.quiescent(), expected)
                    identity.assert_called_once_with(27)

    def test_hls_cancellation_requires_observed_absence_of_publication(self):
        module = ProcessTests.hls_witness_module()
        for case in ('clear', 'result', 'dangling-result', 'media', 'result-unreadable', 'output-unreadable', 'output-partial', 'missing-output'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                witness = module.CancellationWitness.__new__(module.CancellationWitness)
                witness.completed = False
                witness.consumer = (72, 4)
                witness.descendants_at_signal = (witness.consumer,)
                witness.descriptors = {}
                witness.quiescent = mock.Mock(return_value=True)
                witness.result = root / 'result'
                witness.output = root / 'output'
                if case != 'missing-output':
                    witness.output.mkdir(mode=0o700)
                if case in ('result', 'result-unreadable'):
                    witness.result.write_bytes(b'fixture result')
                if case == 'dangling-result':
                    witness.result.symlink_to('absent-fixture')
                if case in ('media', 'output-unreadable', 'output-partial'):
                    (witness.output / 'final.mkv').write_bytes(b'fixture media')
                if case == 'output-partial':
                    (witness.output / 'first.partial').touch()
                saved, missing = root / 'saved', root / 'missing'
                saved.write_bytes(b'fixture fragment')
                denied = OSError(errno.EIO, 'private fixture read')
                calls = []

                def checked(original, kind):
                    def observe(path, *args, **kwargs):
                        if ((case == 'result-unreadable' and kind == 'result' and Path(path) == witness.result)
                                or (case == 'output-unreadable' and kind == 'output' and Path(path) == witness.output)):
                            calls.append(kind)
                            raise denied
                        if case == 'output-partial' and kind == 'output' and Path(path) == witness.output:
                            @contextmanager
                            def partial():
                                with original(path, *args, **kwargs) as entries:
                                    first = next(entry for entry in entries if entry.name == 'first.partial')
                                    def remaining():
                                        calls.append('first entry')
                                        yield first
                                        calls.append('read refused')
                                        raise denied
                                    yield remaining()
                            return partial()
                        return original(path, *args, **kwargs)
                    return observe

                with mock.patch.object(os, 'stat', checked(os.stat, 'result')), \
                        mock.patch.object(os, 'lstat', checked(os.lstat, 'result')), \
                        mock.patch.object(os, 'scandir', checked(os.scandir, 'output')):
                    def finish():
                        witness.verify_completed(SimpleNamespace(returncode=143), b'', b'')

                    if case == 'clear':
                        finish()
                    elif case in ('result-unreadable', 'output-unreadable', 'output-partial'):
                        with self.assertRaises(OSError) as caught:
                            finish()
                        self.assertIs(caught.exception, denied)
                    elif case == 'missing-output':
                        with self.assertRaises(FileNotFoundError) as caught:
                            finish()
                        self.assertEqual((caught.exception.errno, caught.exception.filename),
                                         (errno.ENOENT, str(witness.output)))
                    else:
                        with self.assertRaisesRegex(AssertionError, '^HLS cancellation published a successful result$'):
                            finish()
                expected_calls = [case.split('-')[0]] if case.endswith('unreadable') else []
                if case == 'output-partial':
                    expected_calls = ['first entry', 'read refused']
                self.assertEqual(calls, expected_calls)
                self.assertIs(witness.completed, case == 'clear')
                witness.quiescent.assert_called_once_with()
                witness.restore_fragment(saved, missing)
                self.assertEqual(saved.exists(), case != 'clear')
                self.assertEqual(missing.exists(), case == 'clear')

    def test_observer_cli_preserves_snapshot_and_shutdown_errors(self):
        for block_record in (False, True):
            for fail_close in (False, True):
                with self.subTest(record=block_record, close=fail_close), tempfile.TemporaryDirectory() as root:
                    evidence = Path(root)
                    record = evidence / 'processes-current.json'
                    stop = evidence / 'stop'
                    stop.touch()
                    session = evidence / 'session'
                    session.write_text('111\n')
                    if block_record:
                        record.mkdir()
                    close_error = observer.ObservationError(errno.EIO)
                    state = {'monotonic_ns': 19, 'live': {}, 'url_in_argv': []}
                    argv = ['observer', root, str(stop), str(session), str(evidence / 'viewer')]
                    with mock.patch.object(sys, 'argv', argv), \
                            mock.patch.object(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(b'fixture\n'))), \
                            mock.patch.object(observer, 'Observer', autospec=True) as factory:
                        watcher = factory.return_value
                        watcher.sample.return_value = state
                        if fail_close:
                            watcher.close.side_effect = close_error
                        if block_record:
                            with self.assertRaises(IsADirectoryError) as caught:
                                observer.main()
                            self.assertEqual(caught.exception.errno, errno.EISDIR)
                            self.assertEqual(Path(caught.exception.filename2), record)
                            self.assertEqual(getattr(caught.exception, '__notes__', []),
                                             ['Observer shutdown also failed'] if fail_close else [])
                            self.assertTrue(record.is_dir())
                        elif fail_close:
                            with self.assertRaises(observer.ObservationError) as caught:
                                observer.main()
                            self.assertIs(caught.exception, close_error)
                        else:
                            observer.main()
                        factory.assert_called_once_with('fixture')
                        self.assertEqual(watcher.method_calls, [mock.call.claim(111), mock.call.sample(), mock.call.close()])
                    self.assertEqual(json.loads((evidence / 'process-topology.jsonl').read_text()), state)
                    if not block_record:
                        self.assertEqual(json.loads(record.read_text()), state)

    @staticmethod
    def _observer_build_module():
        """Load a fresh instance so one case cannot reuse another's cached binary."""
        return load_module('observer_build_case', PROJECT / 'tests/observer_build.py')

    def test_observer_cargo_requests_private_outputs(self):
        """Check the child mask and offline Cargo launch arguments."""
        module = self._observer_build_module()
        target = PROJECT / 'tests'
        with mock.patch.object(module, 'build_directory', return_value=target), \
                mock.patch.object(module.subprocess, 'run', autospec=True) as launch:
            module.cargo('build', '--frozen', '--release')
        launch.assert_called_once()
        expected = ['/usr/bin/cargo', 'build', '--frozen', '--release']
        self.assertEqual(launch.call_args.args, (expected,))
        options = launch.call_args.kwargs
        self.assertEqual(options['env']['CARGO_TARGET_DIR'], str(target))
        self.assertEqual(options['env']['CARGO_NET_OFFLINE'], 'true')
        self.assertIs(options['check'], True)
        self.assertEqual(options.get('umask'), 0o077)

    def test_observer_build_directory_close_preserves_the_build_verdict(self):
        module = self._observer_build_module()
        for case in ('cached', 'open', 'lock', 'lock-close', 'cargo', 'cargo-close', 'close'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as private:
                module.observer_binary.cache_clear()
                target = Path(private)
                binary = target / 'release' / module.OUTPUT
                if not case.startswith('cargo'):
                    binary.parent.mkdir()
                    binary.touch(mode=0o700)
                phases = []
                handles = []
                primary = PermissionError(errno.EACCES, 'controlled qualification operation')
                secondary = OSError(errno.EIO, 'controlled directory close')

                def open_target(path, flags):
                    phases.append('open')
                    self.assertEqual((path, flags), (target, os.O_DIRECTORY | os.O_NOFOLLOW))
                    if case == 'open':
                        raise primary
                    handles.append(os.open(path, flags))
                    return handles[-1]

                def lock_target(descriptor, operation):
                    phases.append('lock')
                    self.assertEqual((descriptor, operation), (handles[-1], module.fcntl.LOCK_EX))
                    if case.startswith('lock'):
                        raise primary

                def build(*args):
                    phases.append('cargo')
                    self.assertEqual(args, ('build', '--frozen', '--release', '--manifest-path',
                                            str(module.CRATE / 'Cargo.toml')))
                    raise primary

                def close_target(descriptor):
                    phases.append('close')
                    self.assertEqual(handles, [descriptor])
                    os.close(descriptor)
                    if case.endswith('close'):
                        raise secondary

                controlled_os = SimpleNamespace(open=open_target, close=close_target, access=os.access,
                                                geteuid=os.geteuid, X_OK=os.X_OK,
                                                O_DIRECTORY=os.O_DIRECTORY, O_NOFOLLOW=os.O_NOFOLLOW)
                try:
                    with mock.patch.object(module, 'os', controlled_os), \
                            mock.patch.object(module, 'build_directory', return_value=target), \
                            mock.patch.object(module, 'cargo', side_effect=build), \
                            mock.patch.object(module.fcntl, 'flock', side_effect=lock_target):
                        if case == 'cached':
                            self.assertEqual(module.observer_binary(), binary)
                        else:
                            with self.assertRaises(OSError) as caught:
                                module.observer_binary()
                            self.assertIs(caught.exception, secondary if case == 'close' else primary)
                            expected = ['qualification build directory close also failed'] if case in ('lock-close', 'cargo-close') else []
                            self.assertEqual(getattr(caught.exception, '__notes__', []), expected)
                    expected_steps = ['open'] if case == 'open' else ['open', 'lock']
                    if case.startswith('cargo'):
                        expected_steps.append('cargo')
                    if case != 'open':
                        expected_steps.append('close')
                    self.assertEqual(phases, expected_steps)
                    if handles:
                        with self.assertRaises(OSError) as closed:
                            os.fstat(handles[0])
                        self.assertEqual(closed.exception.errno, errno.EBADF)
                finally:
                    if handles and 'close' not in phases:
                        os.close(handles[0])

    def test_hls_generation_admission_owns_each_pidfd_once(self):
        module = ProcessTests.hls_witness_module()
        for state in ('accepted', 'absent', 'replaced', 'observation-error', 'observation-and-close-error'):
            with self.subTest(state=state):
                witness = object.__new__(module.CancellationWitness)
                witness.records, witness.descriptors = {}, {}
                first = PermissionError(errno.EACCES, 'synthetic first')
                current = {'start': 7} if state == 'accepted' else {'start': 8}
                file_ops = mock.Mock(spec=os)
                file_ops.pidfd_open.return_value = 815
                identity = mock.Mock(return_value=None if state == 'absent' else current)
                if state.startswith('observation'):
                    identity.side_effect = first
                if state.endswith('close-error'):
                    file_ops.close.side_effect = OSError(errno.EIO, 'synthetic secondary')
                with mock.patch.object(module, 'os', file_ops), mock.patch.object(module, 'identity', identity):
                    if state.startswith('observation'):
                        with self.assertRaises(PermissionError) as caught:
                            witness.remember(773, {'start': 7})
                        self.assertIs(caught.exception, first)
                        notes = ([f'HLS cleanup also failed (identity handle close, errno {errno.EIO})']
                                 if state.endswith('close-error') else [])
                        self.assertEqual(getattr(first, '__notes__', []), notes)
                    elif state == 'replaced':
                        with self.assertRaisesRegex(AssertionError, 'identity changed'):
                            witness.remember(773, {'start': 7})
                    else:
                        witness.remember(773, {'start': 7})
                        if state == 'accepted':
                            witness.remember(773, {'start': 7})
                identity.assert_called_once_with(773)
                file_ops.pidfd_open.assert_called_once_with(773)
                self.assertEqual(witness.descriptors, {(773, 7): 815} if state == 'accepted' else {})
                self.assertEqual(witness.records, {(773, 7): {'start': 7}} if state == 'accepted' else {})
                self.assertEqual(file_ops.close.call_args_list, [] if state == 'accepted' else [mock.call(815)])
                file_ops.kill.assert_not_called()

    def test_hls_failed_admission_restores_only_owned_resources(self):
        module = ProcessTests.hls_witness_module()
        for case in ('socket-creation', 'existing-socket', 'existing-config', 'write', 'replacements',
                     'before-identification', 'secondary-close-and-restore', 'already-subreaper'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                address, config = root / 'hls-cancel.sock', root / 'hls-cancel.json'
                if case == 'existing-socket':
                    address.write_bytes(b'keep socket path')
                if case == 'existing-config':
                    config.write_bytes(b'keep configuration')
                primary = OSError(errno.ENOSPC, 'synthetic first')
                prior = int(case == 'already-subreaper')
                transitions = []
                def prctl(op, value, *_):
                    if op == 37:
                        ctypes.cast(value, ctypes.POINTER(ctypes.c_int)).contents.value = prior
                    else:
                        transitions.append(value)
                        if case == 'secondary-close-and-restore' and value == 0:
                            return -1
                    return 0

                # Model one bound socket inode with an exclusively created
                # private file. The managed test needs no socket capability.
                import stat
                socket_identity = None
                original_lstat = Path.lstat
                def bind(name):
                    nonlocal socket_identity
                    Path(name).touch(exist_ok=False)
                    socket_identity = original_lstat(Path(name))
                    if case == 'before-identification':
                        address.rename(root / 'original.sock')
                        address.write_bytes(b'keep replacement socket path')
                def lstat(path):
                    info = original_lstat(path)
                    if socket_identity and os.path.samestat(info, socket_identity):
                        fields = list(info)
                        fields[0] = stat.S_IFSOCK | stat.S_IMODE(info.st_mode)
                        return os.stat_result(fields)
                    return info
                wrapped = mock.Mock()
                wrapped.bind.side_effect = bind
                if case == 'secondary-close-and-restore':
                    wrapped.close.side_effect = OSError(errno.EIO, 'synthetic close')
                def write(*_):
                    if case == 'replacements':
                        address.rename(root / 'original.sock')
                        config.rename(root / 'original.json')
                        address.write_bytes(b'keep replacement socket path')
                        config.write_bytes(b'keep replacement configuration')
                    raise primary
                opened, closed = [], []
                real_open, real_close = os.open, os.close
                def open_config(path, flags, mode):
                    fd = real_open(path, flags, mode)
                    self.assertEqual(path, config)
                    opened.append(fd)
                    return fd
                def close_config(fd):
                    closed.append(fd)
                    real_close(fd)
                create = mock.Mock(return_value=wrapped)
                if case == 'socket-creation':
                    create.side_effect = primary
                with (mock.patch.object(module, 'direct_children', return_value=set()),
                      mock.patch.object(module, 'identity', return_value={'start': 1}),
                      mock.patch.object(module.ctypes, 'CDLL', return_value=SimpleNamespace(prctl=prctl)),
                      mock.patch.object(module.ctypes, 'get_errno', return_value=errno.EPERM),
                      mock.patch.object(module.socket, 'socket', create),
                      mock.patch.object(Path, 'lstat', lstat),
                      mock.patch.object(module, 'os', SimpleNamespace(**{**vars(os), 'open': open_config, 'close': close_config})),
                      mock.patch.object(module.json, 'dump', side_effect=write)):
                    if case == 'before-identification':
                        with self.assertRaisesRegex(AssertionError, 'socket identity changed'):
                            module.CancellationWitness(root, 'fragment', 'binary', 99)
                    else:
                        with self.assertRaises(OSError) as caught:
                            module.CancellationWitness(root, 'fragment', 'binary', 99)
                        if case not in ('existing-socket', 'existing-config'):
                            self.assertIs(caught.exception, primary)
                self.assertEqual(closed, opened)
                for fd in opened:
                    with self.assertRaises(OSError) as invalid:
                        os.fstat(fd)
                    self.assertEqual(invalid.exception.errno, errno.EBADF)
                self.assertEqual(transitions, [1] if prior else [1, 0])
                self.assertEqual(wrapped.close.call_count, int(case != 'socket-creation'))
                if case == 'existing-socket':
                    self.assertEqual(address.read_bytes(), b'keep socket path')
                elif case in ('replacements', 'before-identification'):
                    self.assertEqual(address.read_bytes(), b'keep replacement socket path')
                else:
                    self.assertFalse(address.exists())
                if case == 'existing-config':
                    self.assertEqual(config.read_bytes(), b'keep configuration')
                elif case == 'replacements':
                    self.assertEqual(config.read_bytes(), b'keep replacement configuration')
                else:
                    self.assertFalse(config.exists())
                if case == 'secondary-close-and-restore':
                    self.assertCountEqual(getattr(primary, '__notes__', []), [
                        f'HLS cleanup also failed (listener, errno {errno.EIO})',
                        f'HLS cleanup also failed (subreaper, errno {errno.EPERM})',
                    ])


    def test_hls_capture_loop_note_preserves_the_original_census_refusal(self):
        module = ProcessTests.hls_witness_module()
        witness = object.__new__(module.CancellationWitness)
        for flag, stage in ((False, 'before-nominal-term-return'), (True, 'after-nominal-term-return'),
                            (None, None)):
            with self.subTest(flag=flag):
                first = module.observer.ObservationError(errno.EIO, origin='native')
                first.add_note('existing observer note')
                with mock.patch.object(module.observer, 'snapshot', side_effect=first) as snapshot:
                    with self.assertRaises(module.observer.ObservationError) as caught:
                        witness.sample(capture_after_term=flag)
                snapshot.assert_called_once_with()
                self.assertIs(caught.exception, first)
                self.assertEqual(first.__notes__[:1], ['existing observer note'])
                self.assertEqual([json.loads(note) for note in first.__notes__[1:]],
                                 [] if stage is None else [dict(hls_capture_loop=stage)])

        original = module.observer.ObservationError(errno.EIO, origin='native')
        with (mock.patch.object(module.observer, 'snapshot', side_effect=original) as snapshot,
              mock.patch.object(original, 'add_note', side_effect=MemoryError('private note failure')) as note):
            with self.assertRaises(module.observer.ObservationError) as caught:
                witness.sample(capture_after_term=False)
        self.assertIs(caught.exception, original)
        snapshot.assert_called_once_with()
        note.assert_called_once()

        unrelated = PermissionError(errno.EACCES, 'private fixture value')
        with mock.patch.object(module.observer, 'snapshot', side_effect=unrelated) as snapshot:
            with self.assertRaises(PermissionError) as caught:
                witness.sample(capture_after_term=True)
        self.assertIs(caught.exception, unrelated)
        snapshot.assert_called_once_with()
        self.assertFalse(getattr(unrelated, '__notes__', []))

    def test_hls_selected_process_stat_refusal_is_fatal_and_private(self):
        """One selected leader can refuse the second observation after a successful census."""
        module = ProcessTests.hls_witness_module()
        client = module.observer
        witness = object.__new__(module.CancellationWitness)
        pid = 45321
        row = dict(parent=1, start=91357, state='R', group=78, session=78)
        witness.records = {(pid, row['start']): row}
        coords = dict(phase='query', source='unknown', pid=pid, tid=pid, start=0, task_start=0)
        for operation, number in (('identity', errno.EIO), ('limit', errno.EOVERFLOW),
                                  ('stat_state', errno.EIO), ('stat_group', errno.EIO)):
            wire = dict(errno=number, operation=operation, **coords)
            public = dict(schema=3, complete=True, errno=number, operation=operation,
                          phase='query', source='unknown')
            for flag, stage in ((False, 'before-nominal-term-return'), (True, 'after-nominal-term-return'),
                                (None, None)):
                packet = json.dumps({'error': wire}) + '\n'
                with self.subTest(stage=stage, op=operation), io.BytesIO() as sent, io.BytesIO(packet.encode()) as reply:
                    channel = object.__new__(client._Connection)
                    channel.lock = client.threading.Lock()
                    channel.process = SimpleNamespace(stdin=sent, stdout=reply)
                    with (mock.patch.object(client, '_utility', return_value=channel),
                          mock.patch.object(client, 'snapshot', return_value={pid: row}) as census,
                          mock.patch.object(module, 'direct_children', return_value=set()),
                          mock.patch.object(client, 'threads_are_quiescent') as group):
                        with self.assertRaises(client.ObservationError) as caught:
                            witness.sample(capture_after_term=flag)
                    census.assert_called_once_with()
                    group.assert_not_called()
                    self.assertEqual(sent.getvalue(), b'STAT 45321\n')
                    self.assertEqual((caught.exception.origin, caught.exception.errno), ('native', number))
                    expected = [{'hls_selected_stat': public}]
                    if stage:
                        expected.append({'hls_capture_loop': stage})
                    self.assertEqual([json.loads(s) for s in getattr(caught.exception, '__notes__', ())], expected)

        for change in ({'pid': pid + 1}, {'tid': pid + 1}, {'start': 91357}, {'task_start': 91357},
                       {'phase': 'sample'}, {'source': 'marker'}, {'complete': False}, {'errno': errno.ESRCH},
                       {'operation': 'snapshot_group_sentinel'}, {'operation': 'fdinfo'}, {'extra': 'private'}):
            detail = dict(coords, schema=3, complete=True, errno=errno.EIO, operation='stat_group') | change
            first = client.ObservationError(errno.EIO, detail, origin='native')
            first.add_note('prior evidence')
            with (self.subTest(change=change), mock.patch.object(client, 'snapshot', return_value={pid: row}),
                  mock.patch.object(module, 'direct_children', return_value=set()),
                  mock.patch.object(module, 'identity', side_effect=first) as lookup):
                with self.assertRaises(client.ObservationError) as caught:
                    witness.sample()
                self.assertIs(caught.exception, first)
                self.assertEqual(first.__notes__, ['prior evidence'])
                lookup.assert_called_once_with(pid)

    def test_hls_capture_checks_the_held_group_only_after_term(self):
        module = ProcessTests.hls_witness_module()
        witness = object.__new__(module.CancellationWitness)
        pid, start, fd = 321, 87, 18
        key = pid, start
        row = dict(parent=os.getpid(), start=start, state='R', group=pid, session=pid)
        witness.records, witness.descriptors = {}, {}
        witness.descendants_at_signal = ()
        before_error = module.observer.ObservationError(errno.EIO, origin='native')
        final_error = module.observer.ObservationError(errno.EIO, origin='native')
        with (mock.patch.object(module.observer, 'snapshot', side_effect=dict),
              mock.patch.object(module, 'direct_children', return_value={pid}),
              mock.patch.object(module, 'identity', return_value=row) as identity,
              mock.patch.object(module.os, 'pidfd_open', return_value=fd) as bind,
              mock.patch.object(module.select, 'poll') as poll,
              mock.patch.object(module.observer, 'threads_are_quiescent', side_effect=before_error) as fresh):
            # A newly adopted child still needs admission and a separate identity check.
            poll.return_value.poll.return_value = []
            self.assertEqual(witness.sample(capture_after_term=True), {pid: row})
            self.assertEqual(identity.call_args_list, [mock.call(pid)] * 3)
            self.assertEqual(witness.descriptors, {key: fd})
            poll.return_value.register.assert_called_once_with(fd, select.POLLIN)
            poll.return_value.poll.assert_called_once_with(0)
            for mask in (select.POLLIN, select.POLLIN | select.POLLHUP):
                poll.return_value.poll.return_value = [(fd, mask)]
                self.assertEqual(witness.sample(capture_after_term=True), {})
            bind.assert_called_once_with(pid)
            poll.reset_mock()
            with self.assertRaises(module.observer.ObservationError) as before:
                witness.sample(capture_after_term=False)
            self.assertIs(before.exception, before_error)
            self.assertEqual(json.loads(before_error.__notes__[0]),
                             {'hls_capture_loop': 'before-nominal-term-return'})
            # Even a readable handle in the capture loop cannot settle the final census.
            fresh.side_effect = final_error
            with self.assertRaises(module.observer.ObservationError) as final:
                witness.quiescent()
            self.assertIs(final.exception, final_error)
            self.assertFalse(getattr(final_error, '__notes__', ()))
            self.assertEqual(fresh.call_args_list, [mock.call(pid, row)] * 2)
            poll.assert_not_called()
            fresh.reset_mock()
            for event in ((fd, select.POLLNVAL), (fd, select.POLLHUP), (fd, select.POLLIN | select.POLLERR),
                          (fd + 1, select.POLLIN)):
                poll.return_value.poll.side_effect = [[event], [(fd, select.POLLIN)]]
                with self.assertRaises(module.observer.ObservationError) as caught:
                    witness.sample(capture_after_term=True)
                self.assertEqual((caught.exception.errno, caught.exception.origin), (errno.EIO, 'capture-pidfd'))
                self.assertEqual(json.loads(caught.exception.__notes__[0]),
                                 {'hls_capture_loop': 'after-nominal-term-return'})
                poll.return_value.poll.assert_called_once_with(0)
                poll.reset_mock()
            identity.side_effect = (row, dict(row, start=start + 1))
            with self.assertRaisesRegex(AssertionError, 'attributed process identity is uncertain'):
                witness.sample(capture_after_term=True)
            identity.side_effect = None
            fresh.assert_not_called()
            poll.assert_not_called()

    def test_hls_quiescence_failure_after_snapshot_keeps_only_public_evidence(self):
        """A successful census does not explain a later failure to check a group."""
        module = ProcessTests.hls_witness_module()
        client = module.observer
        witness = object.__new__(module.CancellationWitness)
        row = dict(parent=1, start=91357, state='R', group=78, session=78)
        witness.records = {(45321, row['start']): row}
        witness.descriptors = {}  # No bound handle can answer this group query.
        public = dict(schema=3, complete=True, errno=errno.EIO, operation='fdinfo',
                      phase='query', source='unknown')
        wire = dict(errno=errno.EIO, operation='fdinfo', phase='query', source='unknown',
                    pid=45321, tid=45321, start=91357, task_start=91357)
        cases = ((False, 'before-nominal-term-return'), (True, 'after-nominal-term-return'),
                 (None, None))
        operations = ['fdinfo', 'stat_group'] + [
            f'quiescent_{read}_{reason}' for read in ('initial', 'before_pidfd', 'after_pidfd')
            for reason in ('missing', 'syntax', 'range', 'negative', 'sentinel')]
        for operation, flag, stage in ((op, flag, stage) for op in operations for flag, stage in cases):
            with self.subTest(operation=operation, stage=stage), io.BytesIO() as sent, io.BytesIO(
                (json.dumps({'error': dict(wire, operation=operation)}) + '\n').encode('ascii')
            ) as reply:
                channel = object.__new__(client._Connection)
                channel.lock = client.threading.Lock()
                channel.process = SimpleNamespace(stdin=sent, stdout=reply)
                with (mock.patch.object(client, '_utility', return_value=channel),
                      mock.patch.object(client, 'snapshot', return_value={45321: row}) as census,
                      mock.patch.object(module, 'direct_children', return_value=set()),
                      mock.patch.object(module, 'identity', return_value=row) as identity):
                    with self.assertRaises(client.ObservationError) as caught:
                        witness.sample(capture_after_term=flag)
                census.assert_called_once_with()
                identity.assert_called_once_with(45321)
                self.assertEqual(sent.getvalue(), b'QUIESCENT 45321 91357\n')
                self.assertEqual((caught.exception.origin, caught.exception.errno),
                                 ('native', errno.EIO))
                expected = [{'quiescent_failure': dict(public, operation=operation)}]
                if stage:
                    expected.append({'hls_capture_loop': stage})
                notes = getattr(caught.exception, '__notes__', ())
                self.assertEqual([json.loads(v) for v in notes], expected)

        classified = dict(wire, operation='quiescent_initial_sentinel')
        command = 'QUIESCENT 45321 91357'
        for request, change in (('SNAPSHOT', {}), ('STAT 45321', {}), ('QUIESCENT 45321 91358', {}),
                                (command, {'errno': errno.ESRCH}), (command, {'source': 'registered'}),
                                (command, {'phase': 'sample'}), (command, {'tid': 45322}),
                                (command, {'task_start': 0}), (command, {'operation': 'quiescent_initial_private'})):
            with self.subTest(request=request, change=change):
                reply = (json.dumps({'error': classified | change}) + '\n').encode('ascii')
                with self.assertRaises(client.ObservationError) as caught:
                    client._Connection._reply(reply, snapshot=request == 'SNAPSHOT', sample_command=request)
                self.assertEqual((caught.exception.origin, caught.exception.errno, caught.exception.detail),
                                 ('protocol', errno.EIO, None))

    def test_quiescence_annotation_never_replaces_the_original_error(self):
        """Reject foreign diagnostics and keep the native error on annotation failure."""
        detail = dict(schema=3, complete=True, errno=errno.EIO, operation='stat_group',
                      phase='query', source='unknown', pid=2468, tid=2468, start=777, task_start=777)
        for origin, change, attempted in (('protocol', {}, False), ('native', {'complete': False}, False),
                                          ('native', {'errno': errno.EACCES}, False),
                                          ('native', {'operation': 'private'}, False),
                                          ('native', {'phase': 'sample'}, False),
                                          ('native', {'source': 'marker'}, False),
                                          ('native', {'pid': 2469}, False),
                                          ('native', {'tid': 2469}, False),
                                          ('native', {'start': 778}, False),
                                          ('native', {'task_start': 778}, False),
                                          ('native', {}, True)):
            with self.subTest(origin=origin, change=change):
                first = observer.ObservationError(errno.EIO, detail | change, origin=origin)
                first.add_note('earlier failure')
                with (mock.patch.object(observer, '_utility') as utility,
                      mock.patch.object(first, 'add_note', side_effect=MemoryError('private')) as note):
                    utility.return_value.request.side_effect = first
                    with self.assertRaises(observer.ObservationError) as caught:
                        observer.threads_are_quiescent(2468, {'start': 777})
                    utility.return_value.request.assert_called_once_with('QUIESCENT 2468 777')
                self.assertIs(caught.exception, first)
                self.assertEqual(first.__notes__, ['earlier failure'])
                self.assertEqual(note.call_count, int(attempted))

    def test_hls_completion_checks_only_the_bound_consumer_before_the_census(self):
        module = ProcessTests.hls_witness_module()
        self.addCleanup(module.observer.close_utilities)
        witness = object.__new__(module.CancellationWitness)
        witness.completed = False
        fault = module.observer.ObservationError(errno.EIO, origin='native')
        witness.sample = mock.Mock(side_effect=fault)
        engine = SimpleNamespace(returncode=143)
        script = "import sys; sys.exit(sys.stdin.buffer.read(1) != b'X')"
        with subprocess.Popen([sys.executable, '-I', '-c', script], stdin=subprocess.PIPE) as child:
            row = module.identity(child.pid)
            self.assertIsNotNone(row)
            consumer = child.pid, row['start']
            witness.descendants_at_signal = (consumer,)
            descriptor = os.pidfd_open(child.pid)
            self.addCleanup(os.close, descriptor)
            witness.descriptors = {consumer: descriptor}
            witness.consumer = child.pid, row['start'] + 1
            with self.assertRaises(module.observer.ObservationError) as first:
                witness.verify_completed(engine, b'', b'')
            self.assertIs(first.exception, fault)
            witness.sample.assert_called_once_with()
            witness.sample.reset_mock()
            witness.consumer = consumer
            with self.assertRaisesRegex(AssertionError, '^HLS cancellation left an active or uncertain consumer$'):
                witness.verify_completed(engine, b'', b'')
            witness.sample.assert_not_called()
            self.assertIsNone(child.poll())
            self.assertFalse(witness.completed)
            # Rescue must still discover other descendants even while this one is alive.
            with self.assertRaises(module.observer.ObservationError) as rescue:
                witness.quiescent()
            self.assertIs(rescue.exception, fault)
            witness.sample.assert_called_once_with()
            witness.sample.reset_mock()
            child.communicate(input=b'X', timeout=3)
            self.assertEqual(child.returncode, 0)
            with self.assertRaises(module.observer.ObservationError) as terminal:
                witness.verify_completed(engine, b'', b'')
            self.assertIs(terminal.exception, fault)
            witness.sample.assert_called_once_with()
            self.assertFalse(witness.completed)

    def test_hls_invalid_consumer_poll_cannot_be_replaced_by_a_later_exit(self):
        module = ProcessTests.hls_witness_module()
        self.addCleanup(module.observer.close_utilities)
        descriptor = 18
        engine = SimpleNamespace(returncode=143)
        with tempfile.TemporaryDirectory() as directory:
            for event in ((descriptor, select.POLLNVAL), (descriptor, select.POLLHUP),
                          (descriptor, select.POLLERR | select.POLLIN), (descriptor + 1, select.POLLIN)):
                with (self.subTest(event=event), mock.patch.object(module.select, 'poll') as poll,
                      mock.patch.object(module, 'identity', return_value=None)):
                    witness = object.__new__(module.CancellationWitness)
                    witness.completed = False
                    witness.consumer = (321, 87)
                    witness.descendants_at_signal = (witness.consumer,)
                    witness.descriptors = {witness.consumer: descriptor}
                    witness.output = Path(directory)
                    witness.result = witness.output / 'result'
                    witness.records = {witness.consumer: {}}
                    witness.sample = mock.Mock(return_value={})
                    poll.return_value.poll.side_effect = [[event], [(descriptor, select.POLLIN)]]
                    with self.assertRaises(module.observer.ObservationError) as caught:
                        witness.verify_completed(engine, b'', b'')
                    self.assertEqual(caught.exception.errno, errno.EIO)
                    self.assertEqual(caught.exception.origin, 'consumer-pidfd')
                    poll.return_value.register.assert_called_once_with(descriptor, select.POLLIN)
                    poll.return_value.poll.assert_called_once_with(0)
                    witness.sample.assert_not_called()
                    self.assertFalse(witness.completed)

    def test_hls_final_descendant_verdict_requires_an_observed_identity(self):
        module = ProcessTests.hls_witness_module()
        pid, start, descriptor = 321, 87, 18
        for case, reply in (
            ('absent', FileNotFoundError(errno.ENOENT, 'fixture absent')),
            ('reused', {'state': 'S', 'start': start + 1}),
            ('quiescent', {'state': 'Z', 'start': start}),
            ('survived', {'state': 'S', 'start': start}),
            ('zombie-live-thread', {'state': 'Z', 'start': start}),
            ('thread-error', {'state': 'Z', 'start': start}),
            ('permission', PermissionError(errno.EACCES, 'fixture denied')),
            ('io', OSError(errno.EIO, 'fixture stat failure')),
            ('malformed', ValueError('fixture malformed observation')),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                saved, missing = root / 'saved', root / 'missing'
                saved.write_bytes(b'fixture')
                witness = object.__new__(module.CancellationWitness)
                witness.result, witness.output = root / 'result', root
                witness.completed = False
                engine_pid = pid - 1
                engine = SimpleNamespace(pid=engine_pid, returncode=143)
                engine_row = dict(start=11, parent=4, group=engine_pid, session=engine_pid)
                consumer_row = dict(start=start, parent=engine_pid, group=pid, session=pid)
                witness.engine = engine_pid, engine_row['start']
                witness.executable = b'/fixture/native'
                witness.marker = b'YTDLP_QUALIFICATION_TOKEN=fixture'
                witness.ready = mock.Mock(return_value=True)
                witness.sample = mock.Mock(return_value={engine_pid: engine_row, pid: consumer_row})
                fixtures = {f'/proc/{engine_pid}/cmdline': b'engine\0',
                            f'/proc/{pid}/cmdline': witness.executable + b'\0--load-info-json\0',
                            f'/proc/{pid}/environ': witness.marker + b'\0'}
                with (mock.patch.object(Path, 'open', autospec=True,
                                        side_effect=lambda path, mode: io.BytesIO(fixtures[str(path)])),
                      mock.patch.object(module, 'identity', side_effect=[consumer_row, consumer_row])):
                    self.assertEqual(witness.before_signal(engine), [(pid, str(start))])
                self.assertEqual(witness.consumer, (pid, start))
                witness.records = {witness.consumer: {}}
                witness.descriptors = {witness.consumer: descriptor}
                witness.sample = mock.Mock(side_effect=[{}, {}])
                poller = mock.Mock()
                terminal_mask = select.POLLIN | select.POLLHUP if case == 'absent' else select.POLLIN
                poller.poll.return_value = [(descriptor, terminal_mask)]
                thread_error = OSError(errno.EIO, 'fixture thread observation failed')
                failed = case not in ('absent', 'reused', 'quiescent')
                with (mock.patch.object(module.select, 'poll', return_value=poller),
                      mock.patch.object(module.observer, 'process_row', side_effect=[reply]) as read,
                      mock.patch.object(module.observer, 'threads_are_quiescent', side_effect=[
                          thread_error if case == 'thread-error' else case == 'quiescent']) as quiet):
                    if isinstance(reply, (PermissionError, ValueError)) or case in ('io', 'thread-error'):
                        error = thread_error if case == 'thread-error' else reply
                        with self.assertRaises(type(error)) as caught:
                            witness.verify_completed(engine, b'', b'')
                        self.assertIs(caught.exception, error)
                    elif failed:
                        with self.assertRaisesRegex(AssertionError, 'active or uncertain consumer'):
                            witness.verify_completed(engine, b'', b'')
                    else:
                        witness.verify_completed(engine, b'', b'')
                self.assertEqual(witness.sample.call_count, 2)
                self.assertEqual(poller.register.call_args_list, [mock.call(descriptor, select.POLLIN)] * 2)
                self.assertEqual(poller.poll.call_args_list, [mock.call(0)] * 2)
                read.assert_called_once_with(Path(f'/proc/{pid}/stat'))
                if case in ('quiescent', 'survived', 'zombie-live-thread', 'thread-error'):
                    quiet.assert_called_once_with(pid, reply)
                else:
                    quiet.assert_not_called()
                self.assertIs(witness.completed, not failed)
                witness.restore_fragment(saved, missing)
                self.assertEqual(saved.exists(), failed)
                self.assertEqual(missing.exists(), not failed)

    def test_hls_terminal_cleanup_keeps_first_error_and_attempts_all_owned_resources(self):
        module = ProcessTests.hls_witness_module()
        script = (PROJECT / 'tests/real-tools-integration.sh').read_text()
        source = script.split("<<'PY_EXISTING_ASSEMBLED'\n", 1)[1].split('\nPY_EXISTING_ASSEMBLED\n', 1)[0]
        [capture] = [node for node in ast.parse(source).body if isinstance(node, ast.Try)
                     and isinstance(node.body[0], ast.Assign) and isinstance(node.body[0].value, ast.Call)
                     and isinstance(node.body[0].value.func, ast.Name) and node.body[0].value.func.id == 'capture_engine']
        block = compile(ast.Module(body=[capture], type_ignores=[]), 'actual-hls-control', 'exec')
        for case in ('capture', 'restore', 'close', 'clean', 'replaced'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                witness = object.__new__(module.CancellationWitness)
                witness.closed = False
                witness.completed = case != 'capture'
                witness.configuration, witness.address = root / 'configuration', root / 'socket'
                for path in (witness.configuration, witness.address):
                    path.write_bytes(b'owned')
                witness.configuration_identity = witness.configuration.lstat()
                witness.address_identity = witness.address.lstat()
                if case == 'replaced':
                    witness.configuration.rename(root / 'original')
                    witness.configuration.write_bytes(b'foreign')
                witness.connection, witness.listener = mock.Mock(), mock.Mock()
                witness.engine = (73, 1)
                witness.descriptors = {(73, 1): 7, (74, 2): 8, (75, 3): 9}
                witness.previous_subreaper = 0
                witness.libc = mock.Mock()
                witness.libc.prctl.return_value = 0
                initial = OSError(errno.ENOSPC, 'private-marker')
                failure = OSError(errno.EIO, 'private-secondary')
                if case in ('capture', 'restore', 'close'):
                    witness.connection.close.side_effect = failure
                file_ops = SimpleNamespace(path=os.path, P_PIDFD=os.P_PIDFD, WEXITED=os.WEXITED,
                                           WNOHANG=os.WNOHANG, waitid=mock.Mock(), close=mock.Mock())
                file_ops.waitid.side_effect = [ChildProcessError(), None]
                file_ops.close.side_effect = [PermissionError(errno.EACCES, 'private-fd'), None, None] if case == 'capture' else None
                saved, missing = root / 'saved', root / 'missing'
                if case != 'restore':
                    saved.write_bytes(b'fragment')
                def run(*_argv, **_options):
                    if case == 'capture':
                        raise initial
                    return None
                scope = dict(project=root, saved=saved, missing=missing, hls_url='fixture', output=root, result=root,
                             hls_environment={}, observed=[], witness=witness, capture_engine=run, sys=sys)
                replacement = []
                remove = module.remove_created
                rename_refusal = []
                rename = Path.rename

                def observe_rename(source_path, target_path):
                    try:
                        return rename(source_path, target_path)
                    except FileNotFoundError as error:
                        if source_path == saved and target_path == missing:
                            rename_refusal.append(error)
                        raise

                def observe_removal(path, identity):
                    try:
                        return remove(path, identity)
                    except module.ReplacedFixtureEntry as error:
                        if path == witness.configuration and identity is witness.configuration_identity:
                            replacement.append(error)
                        raise

                with (mock.patch.object(module, 'os', file_ops),
                      mock.patch.object(module, 'remove_created', observe_removal),
                      mock.patch.object(Path, 'rename', observe_rename),
                      mock.patch.object(module.observer, 'close_utilities') as utilities):
                    if case == 'clean':
                        exec(block, scope)
                    else:
                        with self.assertRaises(Exception) as caught:
                            exec(block, scope)
                        if case == 'capture':
                            self.assertTrue(caught.exception is initial, 'Expected the original HLS capture error')
                        elif case == 'restore':
                            error = caught.exception
                            self.assertTrue(len(rename_refusal) == 1 and error is rename_refusal[0]
                                            and error.errno == errno.ENOENT and error.filename == os.fspath(saved)
                                            and error.filename2 == os.fspath(missing),
                                            'Expected the original HLS fragment rename refusal')
                        elif case == 'close':
                            self.assertTrue(caught.exception is failure, 'Expected the original HLS close error')
                        else:
                            self.assertTrue(len(replacement) == 1 and caught.exception is replacement[0],
                                            'Expected the HLS configuration replacement refusal')
                        if case in ('capture', 'restore'):
                            required = [f'(connection, errno {errno.EIO})']
                            if case == 'capture':
                                required.append(f'(identity handle close, errno {errno.EACCES})')
                            notes = getattr(caught.exception, '__notes__', ())
                            self.assertEqual(len(notes), len(required))
                            for note, coordinates in zip(notes, required, strict=True):
                                self.assertTrue(isinstance(note, str) and 'private-' not in note,
                                                'Private data in HLS cleanup note')
                                self.assertTrue(coordinates in note, 'Missing HLS cleanup coordinates')
                    calls = [mock.call(fd) for fd in (7, 8, 9)]
                    self.assertEqual(file_ops.close.call_args_list, calls)
                    waits = [] if case == 'capture' else [
                        mock.call(os.P_PIDFD, fd, os.WEXITED | os.WNOHANG) for fd in (8, 9)
                    ]
                    self.assertEqual(file_ops.waitid.call_args_list, waits)
                    # PR_SET_CHILD_SUBREAPER must restore the originally disabled setting.
                    restore = [] if case == 'capture' else [mock.call(36, 0, 0, 0, 0)]
                    self.assertEqual(witness.libc.prctl.call_args_list, restore)
                    self.assertEqual(witness.configuration.exists(), case in ('capture', 'replaced'))
                    if case == 'replaced':
                        self.assertEqual(witness.configuration.read_bytes(), b'foreign')
                    self.assertEqual(witness.address.exists(), case == 'capture')
                    self.assertEqual(saved.exists(), case == 'capture')
                    self.assertEqual(missing.exists(), case not in ('capture', 'restore'))
                    if case != 'restore':
                        retained = saved if case == 'capture' else missing
                        self.assertEqual(retained.read_bytes(), b'fragment')
                    witness.close()
                    self.assertEqual(file_ops.close.call_args_list, calls)
                    witness.listener.close.assert_called_once_with()
                    witness.connection.close.assert_called_once_with()
                    utilities.assert_called_once_with()

    def test_descendant_repoll_refusal_keeps_primary_coordinates_and_bounds_secondary_errno(self):
        primary = dict(operation='inventory', errno=errno.ENOENT, phase='attribution', source='registered',
                       pid=43, tid=43, start=71, task_start=71)
        key = 'descendant_repoll_errno'
        cases = (
            ('legacy', {}, None, False),
            ('double', {key: errno.EIO}, errno.EIO, False),
            ('descendant', {key: 1, 'source': 'descendant', 'errno': errno.ESRCH}, 1, False),
            ('known', {key: 4095, 'source': 'known_identity', 'start': 0, 'task_start': 0}, 4095, False),
            ('boolean', {key: True}, None, True), ('zero', {key: 0}, None, True),
            ('too large', {key: 4096}, None, True), ('text', {key: 'synthetic-private'}, None, True),
            ('hard inventory', {key: errno.EIO, 'errno': errno.EACCES}, None, True),
            ('other operation', {key: errno.EIO, 'operation': 'poll'}, None, True),
            ('wrong phase', {key: errno.EIO, 'phase': 'query'}, None, True),
            ('unknown source', {key: errno.EIO, 'source': 'unknown'}, None, True),
            ('no owner', {key: errno.EIO, 'pid': 0, 'tid': 0}, None, True),
            ('out-of-range pid', {key: errno.EIO, 'pid': 1 << 31, 'tid': 1 << 31}, None, True),
            ('other thread', {key: errno.EIO, 'tid': 44}, None, True),
            ('other generation', {key: errno.EIO, 'task_start': 72}, None, True),
        )
        for label, change, secondary, incomplete in cases:
            packet = dict(primary, **change)
            raw = (json.dumps({'error': packet}) + '\n{"ok":[[50,60]]}\n{"ok":[[70,80]]}\n').encode()
            engine = '/fixture/download-video.sh' if label == 'descendant' else None
            command = b'SAMPLE_RESULT ' + engine.encode().hex().encode() if engine else b'SAMPLE'
            with self.subTest(case=label), io.BytesIO() as sent, io.BytesIO(raw) as stream:
                session = observer.Observer('fixture', diagnostics=True, identity_diagnostics=True)
                channel = object.__new__(observer._Connection)
                channel.lock = observer.threading.Lock()
                channel.process = SimpleNamespace(stdin=sent, stdout=stream)
                session._connection = channel
                with self.assertRaises(observer.ObservationError) as refusal:
                    session.sample(result_engine=engine)
                first = refusal.exception
                with self.assertRaises(observer.ObservationError) as again:
                    session.sample()
                self.assertIs(again.exception, first)
                self.assertEqual(sent.getvalue(), command + b'\nURL_FINDINGS\nKNOWN\n')
                self.assertEqual((session.leaks, session.known), ({(50, 60)}, {(70, 80)}))
                self.assertEqual((first.errno, first.origin), (packet['errno'], 'native'))
                expected = dict({k: packet[k] for k in primary}, schema=3, complete=True)
                self.assertTrue(json.dumps(session.identity_failure(first), sort_keys=True) ==
                                json.dumps(expected, sort_keys=True), 'Unexpected primary identity diagnostic')
                self.assertIs(type(first.descendant_repoll_errno), type(secondary))
                self.assertEqual(first.descendant_repoll_errno, secondary)
                self.assertIs(session.diagnostics_incomplete, incomplete)
                notes = ['Native descendant pidfd repoll diagnostic unavailable'] if incomplete else []
                self.assertTrue(getattr(first, '__notes__', []) == notes, 'Unexpected descendant repoll diagnostic note')
        for command, extra in (('STAT 43', {}), ('SAMPLE_RESULT 00', {}), ('SAMPLE', {'membership_read': {}})):
            raw = (json.dumps({'error': {**primary, key: errno.EIO, **extra}}) + '\n').encode()
            with self.subTest(command=command), io.BytesIO() as sent, io.BytesIO(raw) as stream:
                channel = object.__new__(observer._Connection)
                channel.lock = observer.threading.Lock()
                channel.process = SimpleNamespace(stdin=sent, stdout=stream)
                with self.assertRaises(observer.ObservationError) as refusal:
                    channel.request(command)
                self.assertEqual(sent.getvalue(), command.encode() + b'\n')
                self.assertEqual((refusal.exception.errno, refusal.exception.origin, refusal.exception.detail),
                                 (errno.EIO, 'protocol', None))

    def test_snapshot_requires_the_native_observers_row_and_canonical_process_ids(self):
        row = dict(state='S', parent=1, group=41, session=41, start=17)
        cases = (
            ('usable census', {'41': row, '52': dict(row, state='R')}, True),
            ('empty census', {}, False),
            ('observer missing', {'52': row}, False),
            ('non-object', [], False),
            ('null row', {'41': None}, False),
            ('missing field', {'41': row, '52': {'state': 'S'}}, False),
            ('invalid generation', {'41': dict(row, start=True)}, False),
            ('ambiguous process id', {'41': row, '041': row}, False),
            ('zero process id', {'41': row, '0': row}, False),
            ('out-of-range process id', {'41': row, '2147483648': row}, False),
        )
        for label, rows, accepted in cases:
            with self.subTest(case=label), io.BytesIO() as sent, \
                    io.BytesIO((json.dumps({'ok': rows}) + '\n').encode()) as reply:
                conn = object.__new__(observer._Connection)
                conn.lock = observer.threading.Lock()
                conn.process = SimpleNamespace(pid=41, stdin=sent, stdout=reply)
                with mock.patch.object(observer, '_utility', return_value=conn):
                    if accepted:
                        self.assertEqual(observer.snapshot(), {41: row, 52: dict(row, state='R')})
                    else:
                        with self.assertRaises(observer.ObservationError) as caught:
                            observer.snapshot()
                        self.assertEqual((caught.exception.errno, caught.exception.origin, caught.exception.detail),
                                         (errno.EIO, 'protocol', None))
                self.assertEqual(sent.getvalue(), b'SNAPSHOT\n')

    def test_snapshot_refusal_preserves_exception_and_only_reports_public_fields(self):
        for operation in ('stat', 'stat_parse', 'stat_pid', 'stat_state', 'stat_parent',
                          'stat_group', 'stat_session', 'stat_flags', 'stat_threads', 'stat_start'):
            with self.subTest(operation=operation):
                public = dict(schema=3, complete=True, errno=errno.EIO, operation=operation,
                              phase='query', source='unknown')
                failure = observer.ObservationError(errno.EIO, dict(public, pid=245, tid=246, start=78, task_start=91))
                with mock.patch.object(observer, '_utility') as utility:
                    utility.return_value.request.side_effect = failure
                    with self.assertRaises(observer.ObservationError) as raised:
                        observer.snapshot()
                    utility.return_value.request.assert_called_once_with('SNAPSHOT')
                self.assertIs(raised.exception, failure)
                self.assertEqual([json.loads(note) for note in failure.__notes__], [dict(snapshot_failure=public)])


    def test_snapshot_group_refusal_codes_cross_only_the_public_projection(self):
        public = dict(schema=3, complete=True, errno=errno.EIO, phase='query', source='unknown')
        coordinates = dict(pid=321, tid=321, start=0, task_start=0)
        for operation in ('snapshot_group_missing', 'snapshot_group_syntax', 'snapshot_group_range',
                          'snapshot_group_negative', 'snapshot_group_sentinel'):
            with self.subTest(operation=operation):
                detail = dict(public, operation=operation)
                wire = {k: detail[k] for k in ('errno', 'operation', 'phase', 'source')}
                def connection(response, coords=coordinates):
                    conn = object.__new__(observer._Connection)
                    conn.lock = observer.threading.Lock()
                    payload = (json.dumps({'error': dict(response, **coords)}) + '\n').encode()
                    conn.process = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(payload))
                    self.addCleanup(conn.process.stdin.close)
                    self.addCleanup(conn.process.stdout.close)
                    return conn

                conn = connection(wire)
                with mock.patch.object(observer, '_utility', return_value=conn):
                    with self.assertRaises(observer.ObservationError) as reported:
                        observer.snapshot()
                self.assertEqual(conn.process.stdin.getvalue(), b'SNAPSHOT\n')
                self.assertEqual((reported.exception.errno, reported.exception.origin), (errno.EIO, 'native'))
                self.assertEqual([json.loads(v) for v in reported.exception.__notes__],
                                 [{'snapshot_failure': detail}])
                for altered, command in ((wire, 'STAT 321'), (dict(wire, phase='sample'), 'SNAPSHOT'),
                                         (dict(wire, source='descendant'), 'SNAPSHOT'), (dict(wire, errno=errno.ESRCH), 'SNAPSHOT'),
                                         (dict(wire, operation='snapshot_group_unregistered'), 'SNAPSHOT')):
                    with self.assertRaises(observer.ObservationError) as rejected:
                        connection(altered).request(command)
                    self.assertEqual((rejected.exception.errno, rejected.exception.origin, rejected.exception.detail),
                                     (errno.EIO, 'protocol', None))

                for invalid in (dict(tid=320), dict(pid=0, tid=0), dict(pid=1 << 32, tid=1 << 32),
                                dict(start=5), dict(task_start=5)):
                    with self.assertRaises(observer.ObservationError) as rejected:
                        connection(wire, dict(coordinates, **invalid)).request('SNAPSHOT')
                    self.assertEqual((rejected.exception.errno, rejected.exception.origin, rejected.exception.detail),
                                     (errno.EIO, 'protocol', None))
                with self.assertRaisesRegex(ValueError, '^Invalid snapshot group diagnostic$'):
                    observer.copy_diagnostic(dict(detail, complete=False))
                with self.assertRaisesRegex(ValueError, '^Invalid public snapshot group alias$'):
                    observer.copy_identity_export(dict(detail, group='g1', task=None))
                self.assertEqual(observer.copy_identity_export(dict(detail, group=None, task=None)),
                                 dict(detail, group=None, task=None))

    def test_registered_group_refusal_remains_scoped_to_failed_sample(self):
        coords = dict(pid=321, tid=321, start=0, task_start=0)
        scope = dict(errno=errno.EIO, phase='attribution', source='registered')

        def connection(detail, coordinates):
            conn = object.__new__(observer._Connection)
            conn.lock = observer.threading.Lock()
            payload = (json.dumps({'error': dict(detail, **coordinates)}) + '\n').encode()
            conn.process = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(payload))
            self.addCleanup(conn.process.stdin.close)
            self.addCleanup(conn.process.stdout.close)
            return conn

        for reason in ('missing', 'syntax', 'range', 'negative', 'sentinel'):
            wire = dict(scope, operation='registered_group_' + reason)
            expected = dict(wire, schema=3, complete=True)
            with self.subTest(reason=reason):
                script = b'/fixture/download-video.sh'.hex()
                result = b'/fixture/result.txt'.hex()
                for cmd in ('SAMPLE', 'SAMPLE_RESULT ' + script, 'SAMPLE_RESULT ' + script + ' ' + result):
                    with self.assertRaises(observer.ObservationError) as caught:
                        connection(wire, coords).request(cmd)
                    self.assertEqual((caught.exception.errno, caught.exception.origin), (errno.EIO, 'native'))
                    self.assertEqual(caught.exception.detail, dict(expected, **coords))
                    public = observer.IdentityProjection().project(caught.exception.detail)
                    self.assertEqual(observer.copy_identity_export(public), dict(expected, group=None, task=None))
                for cmd, change, private in (
                        ('STAT 321', {}, {}), ('SNAPSHOT', {}, {}), ('REGISTER 321 0', {}, {}),
                        ('SAMPLE ignored', {}, {}), ('SAMPLE_RESULT ', {}, {}), ('SAMPLE_RESULT abc', {}, {}),
                        ('SAMPLE_RESULT zz', {}, {}), ('SAMPLE_RESULT ' + '41' * 4097, {}, {}),
                        ('SAMPLE_RESULT ' + b'relative/download-video.sh'.hex(), {}, {}),
                        ('SAMPLE_RESULT ' + b'/wrong'.hex(), {}, {}),
                        ('SAMPLE_RESULT ' + b'/a\x00/download-video.sh'.hex(), {}, {}),
                        ('SAMPLE_RESULT ' + script + ' ' + script, {}, {}),
                        ('SAMPLE_RESULT ' + script + ' ' + result + ' ' + result, {}, {}),
                        ('SAMPLE', {'source': 'known_identity'}, {}), ('SAMPLE', {'phase': 'query'}, {}),
                        ('SAMPLE', {'errno': errno.ESRCH}, {}), ('SAMPLE', {}, {'tid': 322}),
                        ('SAMPLE', {}, {'start': 5}), ('SAMPLE', {}, {'task_start': 5}),
                        ('SAMPLE', {}, {'pid': 0, 'tid': 0}),
                        ('SAMPLE', {'operation': 'registered_group_other'}, {})):
                    with self.assertRaises(observer.ObservationError) as bad:
                        connection(dict(wire, **change), dict(coords, **private)).request(cmd)
                    self.assertEqual((bad.exception.errno, bad.exception.origin, bad.exception.detail),
                                     (errno.EIO, 'protocol', None))
                with self.assertRaisesRegex(ValueError, '^Invalid registered group diagnostic$'):
                    observer.copy_diagnostic(dict(expected, complete=False))
                with self.assertRaisesRegex(ValueError, '^Invalid public registered group alias$'):
                    observer.copy_identity_export(dict(expected, group='g1', task=None))

    def test_failed_gui_identity_and_hls_snapshot_collect_owned_children(self):
        def release(primary, operation, *args):
            try:
                # unittest returns a boolean. tearDown and os.close return None.
                if operation(*args) is False:
                    self.fail('Owned-child fixture cleanup was unsuccessful')
            except BaseException:
                if primary is None:
                    raise
                try:
                    primary.add_note('Owned-child fixture cleanup also failed.')
                except Exception:
                    pass

        gui = 'test_gui_kill_before_pgid_registration_preserves_child_owner'
        scenarios = (
            (gui, ('ready', 'owner'), 'owner'),
            (gui, ('ready', 'owner'), 'ready'),
            ('test_hls_cancellation_late_inventory_mutation_is_detected', ('ready', 'orphan'), None),
        )
        for method, markers, target in scenarios:
            with self.subTest(method=method, target=target), ExitStack() as resources:
                case = ProcessTests(method)
                case.setUp()
                resources.push(lambda _type, primary, _tb: release(primary, case.doCleanups))
                client = observer
                snapshot_refusal_due = True
                stage = 'gui'
                if target is None:
                    module = case.hls_witness_module()
                    client = module.observer
                    resources.enter_context(mock.patch.object(case, 'hls_witness_module', return_value=module))
                    snapshot_refusal_due = False
                    stage = 'before-terminal'
                    verify_completed = module.CancellationWitness.verify_completed

                    def refuse_terminal_snapshot(witness, process, stdout, stderr):
                        nonlocal snapshot_refusal_due, stage
                        stage = 'terminal'
                        snapshot_refusal_due = True
                        try:
                            result = verify_completed(witness, process, stdout, stderr)
                        finally:
                            # A real refusal before the census must not inject a fault during rescue.
                            snapshot_refusal_due = False
                        stage = 'after-terminal'
                        return result

                    resources.enter_context(mock.patch.object(
                        module.CancellationWitness, 'verify_completed', new=refuse_terminal_snapshot))
                public = dict(schema=3, complete=True, errno=errno.EIO, operation='stat',
                              phase='query', source='unknown')
                first = (client.ObservationError(errno.EIO, dict(public, pid=1, start=2, tid=1, task_start=2),
                                                 origin='native') if target is None else
                         client.ObservationError(errno.EIO, origin='transport'))
                original = client._Connection.request
                descriptors = []
                refused = []

                def refuse_once(connection, command):
                    nonlocal snapshot_refusal_due
                    relevant = (command == 'SNAPSHOT' if target is None else
                                (case.root / 'checked').exists() and
                                command == f"STAT {int((case.root / target).read_text())}")
                    if relevant and not descriptors:
                        pids = [process.pid for process in case.processes]
                        pids.extend(int((case.root / marker).read_text()) for marker in markers)
                        for pid in pids:
                            descriptor = os.pidfd_open(pid)
                            descriptors.append(descriptor)
                            resources.push(lambda _type, primary, _tb, fd=descriptor:
                                           release(primary, os.close, fd))
                    if relevant and snapshot_refusal_due:
                        snapshot_refusal_due = False
                        refused.append(command)
                        raise first
                    return original(connection, command)

                try:
                    try:
                        with mock.patch.object(client._Connection, 'request', new=refuse_once):
                            getattr(case, method)()
                    except client.ObservationError as error:
                        if error is not first:
                            # Keep the unexpected traceback and the observer's public notes.
                            # Never render a request, identity, raw packet or fixture value.
                            try:
                                origin = error.origin
                                if type(origin) is not str or origin not in (
                                        'native', 'transport', 'protocol', 'consumer-pidfd'):
                                    origin = 'unknown'
                                error.add_note(f'Unexpected observation: stage={stage}, '
                                               f'injected={bool(refused)}, origin={origin}')
                            except Exception:
                                pass
                            raise
                    else:
                        self.fail('Owned-child observation did not propagate the injected refusal')
                    if target is None:
                        self.assertEqual(refused, ['SNAPSHOT'])

                        def public_fields(pairs):
                            fields = dict(pairs)
                            self.assertTrue(len(fields) == len(pairs), 'Duplicate public observation field')
                            return fields

                        notes = [json.loads(note, object_pairs_hook=public_fields) for note in first.__notes__]
                        expected = [dict(snapshot_failure=public),
                                    {'hls_terminal_quiescence': {'success_message': False}}]
                        # JSON distinguishes booleans from integers; object member order has no meaning.
                        self.assertTrue(json.dumps(notes, sort_keys=True) == json.dumps(expected, sort_keys=True),
                                        'Unexpected public HLS observation notes')
                    else:
                        self.assertEqual(refused, [f"STAT {int((case.root / target).read_text())}"])
                        self.assertTrue(not getattr(first, '__notes__', []), 'Unexpected GUI observation notes')
                        self.assertEqual(case.processes[0].returncode, 0,
                                         'GUI launcher must collect its child after the refused observation')
                finally:
                    release(sys.exception(), case.tearDown)
                self.assertEqual(len(descriptors), 3)
                for descriptor in descriptors:
                    self.assertTrue(select.select([descriptor], [], [], 0)[0], 'owned process still active')
                    with self.assertRaises(ChildProcessError):
                        os.waitid(os.P_PIDFD, descriptor, os.WEXITED | os.WNOHANG | os.WNOWAIT)

    def test_timeout_subgroup_refusal_keeps_owner_until_shutdown(self):
        self.check_refused_owner('test_gui_stops_timeout_subgroup_after_leader_exit', engine=False,
                                 faults=(None, 'withheld-ack', OSError(errno.EIO, 'private test detail'),
                                         subprocess.TimeoutExpired('private test command', 10)))

    def test_engine_observation_refusal_keeps_owner_until_shutdown(self):
        for mode in ('gui', 'cli'):
            for operation in ('REGISTER', 'SAMPLE'):
                with self.subTest(mode=mode, operation=operation):
                    faults = (None,) if operation == 'REGISTER' else (None, 'withheld-ack')
                    self.check_refused_owner(f'test_engine_{mode}_wrapper_exit_retains_resource_and_lock',
                                             engine=True, faults=faults, operation=operation)

    def check_refused_owner(self, method, *, engine, faults, operation='SAMPLE'):
        """A refused admission or sample must survive shutdown and independent collection."""
        admission = operation == 'REGISTER'
        ack = 'engine-released' if engine else 'ack'
        for finish_error in faults:
            with self.subTest(finish_error=type(finish_error).__name__), ExitStack() as handles:
                case = ProcessTests(method)
                case.setUp()
                # Direct invocation bypasses unittest's pidfd and gate cleanup.
                handles.callback(case.doCleanups)
                parent_fd = os.open(case.root.parent, os.O_RDONLY | os.O_DIRECTORY)
                handles.callback(os.close, parent_fd)
                root_name = case.root.name
                root_fd = os.open(root_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
                handles.callback(os.close, root_fd)
                public = dict(schema=3, complete=True, errno=errno.EIO, operation='stat_group',
                              phase='attribution', source='descendant')
                first = (observer.ObservationError(errno.EIO, origin='transport') if admission else
                         observer.ObservationError(errno.EIO, dict(public, pid=0, tid=0, start=0, task_start=0)))
                request = observer._Connection.request
                descriptors = []

                def reject_observation(connection, command):
                    if command == 'SAMPLE' or (admission and command.startswith('REGISTER ')):
                        self.assertFalse(descriptors, 'a refused observation must not be retried')
                        self.assertFalse((case.root / ack).exists())
                        consumer = int((case.root / 'ready').read_text())
                        adopted, = case.adoptees
                        if engine:
                            self.assertEqual((case.root / 'engine-paused').read_bytes(), b'P')
                            self.assertFalse((case.root / 'producer-released').exists())
                            self.assertEqual(adopted[0], consumer)
                            if admission:
                                self.assertEqual(command, f'REGISTER {consumer} {adopted[1]}')
                            producer = int((case.root / 'producer').read_text())
                            children = Path(f'/proc/{producer}/task/{producer}/children')
                            self.assertEqual(children.read_bytes().split(), [str(consumer).encode()])
                            other = producer
                        else:
                            self.assertEqual((case.root / 'bound').read_bytes(), b'B')
                            other = consumer
                        for pid, start in ((case.processes[0].pid, None), (other, None), adopted):
                            row = observer.current_process(pid)
                            self.assertIsNotNone(row)
                            if start is not None:
                                self.assertEqual(row['start'], start)
                            entries = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
                            self.assertIn(case.observer.marker, entries)
                            self.assertNotIn(b'YTDLP_QUALIFICATION_EXTERNAL=1', entries)
                            descriptor = os.pidfd_open(pid)
                            handles.callback(os.close, descriptor)
                            self.assertTrue(observer.same_process(pid, row))
                            descriptors.append(descriptor)
                        raise first
                    return request(connection, command)

                def finish(owner, timeout):
                    result = ProcessTests.finish(case, owner, timeout)
                    if finish_error == 'withheld-ack':
                        (case.root / ack).rename(case.root / 'withheld-ack')
                    elif finish_error is not None:
                        raise finish_error
                    return result

                output = io.StringIO()
                try:
                    with mock.patch.object(observer._Connection, 'request', new=reject_observation), \
                            mock.patch.object(case, 'finish', side_effect=finish), redirect_stderr(output):
                        with self.assertRaises(observer.ObservationError) as raised:
                            getattr(case, method)()
                    self.assertIs(raised.exception, first)
                    if admission:
                        self.assertEqual(output.getvalue(), '', 'registration is not a sample')
                    else:
                        self.assertEqual(json.loads(output.getvalue())['process_first_failure']['diagnostic'], public)
                    note = 'Timeout fixture owner collection incomplete'
                    if engine:
                        note = 'Engine fixture owner collection failed'
                    notes = [note] if finish_error is not None else []
                    self.assertEqual(getattr(first, '__notes__', []), notes)
                    self.assertEqual(case.processes[0].returncode, 143 if engine else 0,
                                     'fixture owner was not collected before rescue')
                    receipt = 'withheld-ack' if finish_error == 'withheld-ack' else ack
                    self.assertEqual((case.root / receipt).read_bytes(), b'C')
                    self.assertTrue((case.root / 'term').is_file())
                    if engine:
                        self.assertEqual((case.root / 'producer-released').read_bytes(), b'C')
                        self.assertEqual((case.root / 'cleaned').read_bytes(), b'143\n')
                        self.assertFalse((case.root / 'early-cleanup').exists())
                        self.assertTrue((case.root / 'last-access').read_bytes().isdigit())
                    else:
                        self.assertTrue((case.root / 'stopped').is_file())
                    self.assertEqual(len(descriptors), 3)
                    for descriptor in descriptors:
                        self.assertTrue(case.timeout_pidfd_terminal(descriptor),
                                        'fixture still active before independent rescue')
                finally:
                    # A broken implementation may return before the owner finishes.
                    # Let that same Popen collect its subtree before the test exits.
                    try:
                        for owner in case.processes:
                            if owner.returncode is None:
                                owner.communicate(timeout=10)
                    finally:
                        with self.assertRaises(observer.ObservationError) as terminal:
                            case.tearDown()
                        self.assertIs(terminal.exception, first)
                        self.assertEqual(first.teardown_secondary_errors, ())
                        self.assertEqual(first.teardown_secondary_overflow, 0)
                self.assertTrue(case.root.is_dir(), 'a refused observation must retain its fixture')
                for descriptor in descriptors:
                    self.assertTrue(select.select([descriptor], [], [], 0)[0], 'fixture process still active')
                    with self.assertRaises(ChildProcessError):
                        os.waitid(os.P_PIDFD, descriptor, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                # All fixture generations are reaped. Check the original entry in its pinned parent before removal.
                self.assertTrue(os.path.samestat(os.fstat(root_fd), os.lstat(root_name, dir_fd=parent_fd)),
                                'fixture root changed before test-owned cleanup')
                shutil.rmtree(root_name, dir_fd=parent_fd)
                with self.assertRaises(FileNotFoundError):
                    os.lstat(root_name, dir_fd=parent_fd)

    def test_failed_oracle_still_rescues_owned_child_and_preserves_unknown_root(self):
        for denied in (False, True):
            with self.subTest(terminal_observation_denied=denied):
                case = ProcessTests(methodName='test_mock_rescue_requires_token_and_current_start_identity')
                case.setUp()
                process = subprocess.Popen(['sleep', '30'],
                                           env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=case.token))
                case.processes.append(process)
                failure = observer.ObservationError(errno.EIO, 'synthetic latched failure')
                case.observer.error = failure
                try:
                    with ExitStack() as stack:
                        if denied:
                            stack.enter_context(mock.patch.object(
                                case, 'adopted_rows', side_effect=PermissionError(errno.EACCES, 'injected')))
                        with self.assertRaises(observer.ObservationError) as raised:
                            case.tearDown()
                    self.assertIs(raised.exception, failure, 'cleanup erased the initial observation failure')
                    self.assertIsNotNone(process.poll(), 'failed observation prevented owned-child rescue')
                    self.assertTrue(case.root.exists(),
                                    'a later quiet sample must not erase an earlier observation gap')
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=3)
                    case.temp.cleanup()

    def test_unconfirmed_owned_process_survives_automatic_fixture_cleanup(self):
        def exercise():
            case = ProcessTests(methodName='test_mock_rescue_requires_token_and_current_start_identity')
            case.setUp()
            process = mock.Mock(spec=subprocess.Popen)
            process.pid = os.getpid()
            process.poll.return_value = 0
            process.communicate.side_effect = subprocess.TimeoutExpired('synthetic owned pipe', 5)
            case.processes.append(process)
            with mock.patch.object(case, 'adopted_rows', return_value={}):
                with self.assertRaises(subprocess.TimeoutExpired):
                    case.tearDown()
            return case.root, weakref.ref(case), weakref.ref(case.temp)

        root, reference, directory_owner = exercise()
        try:
            gc.collect()
            self.assertIsNone(reference(), 'the fixture lifetime probe did not collect its TestCase')
            self.assertIsNone(directory_owner(), 'the temporary directory owner is still reachable')
            self.assertTrue(root.is_dir(), 'automatic cleanup removed an unconfirmed fixture')
        finally:
            # The synthetic Popen never created a process or inherited an FD.
            shutil.rmtree(root)

    def test_run_all_rescue_binds_the_owned_pidfd_before_observation(self):
        source = (PROJECT / 'tests/run-all-signal-integration.sh').read_text()
        controller = source.split("<<'PY_CONTROLLER'\n", 1)[1].split('\nPY_CONTROLLER\n', 1)[0]
        [function] = [node for node in ast.parse(controller).body
                      if isinstance(node, ast.FunctionDef) and node.name == 'terminate_if_needed']
        for case in ('owned', 'wrong-token', 'absent', 'exited', 'observer-error', 'send-error', 'close-error'):
            with self.subTest(case=case), subprocess.Popen([sys.executable, '-I', '-B', '-c',
                                                            'import time; time.sleep(10)']) as child:
                opened = []
                events = []
                problem = OSError(errno.EIO, 'controlled observation or send failure')
                close_error = OSError(errno.EBADF, 'controlled close failure')

                def open_pidfd(pid):
                    self.assertEqual(pid, child.pid)
                    events.append('open')
                    if case == 'absent':
                        raise ProcessLookupError(errno.ESRCH, 'fixture disappeared before pinning')
                    handle = os.pidfd_open(child.pid)
                    opened.append(handle)
                    return handle

                def observe(pid, token):
                    self.assertEqual((pid, token), (child.pid, 'owned-fixture'))
                    events.append('observe')
                    if case == 'exited':
                        child.terminate()
                        child.wait(timeout=2)
                    if case == 'observer-error':
                        raise problem
                    return case != 'wrong-token'

                def send(handle, number):
                    self.assertEqual((opened, number), ([handle], signal.SIGKILL))
                    events.append('send')
                    if case == 'send-error':
                        raise problem
                    signal.pidfd_send_signal(handle, number)

                def close(handle):
                    self.assertEqual(opened, [handle])
                    events.append('close')
                    os.close(handle)
                    if case in ('observer-error', 'close-error'):
                        raise close_error

                namespace = {'os': SimpleNamespace(pidfd_open=open_pidfd, close=close,
                                                   kill=lambda *_: self.fail('numeric rescue signal')),
                             'signal': SimpleNamespace(SIGKILL=signal.SIGKILL, pidfd_send_signal=send),
                             'running': observe}
                exec(compile(ast.Module([function], []), str(PROJECT), 'exec'), namespace)
                try:
                    if case in ('observer-error', 'send-error', 'close-error'):
                        with self.assertRaises(OSError) as caught:
                            namespace['terminate_if_needed'](child.pid, 'owned-fixture')
                        self.assertIs(caught.exception, close_error if case == 'close-error' else problem)
                        if case == 'observer-error':
                            self.assertEqual(getattr(caught.exception, '__notes__', []), ['Rescue pidfd close also failed (errno 9).'])
                    else:
                        namespace['terminate_if_needed'](child.pid, 'owned-fixture')
                    if case == 'absent':
                        self.assertEqual(events, ['open'])
                        self.assertIsNone(child.poll())
                        continue
                    sent = case not in ('wrong-token', 'observer-error')
                    self.assertEqual(events, ['open', 'observe'] + (['send'] if sent else []) + ['close'])
                    with self.assertRaises(OSError) as closed:
                        os.fstat(opened[0])
                    self.assertEqual(closed.exception.errno, errno.EBADF)
                    if case in ('owned', 'close-error'):
                        self.assertEqual(child.wait(timeout=2), -signal.SIGKILL)
                    elif case == 'exited':
                        self.assertEqual(child.returncode, -signal.SIGTERM)
                    else:
                        self.assertIsNone(child.poll())
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=2)

    def test_run_all_signal_fixture_exit_includes_directory_removal(self):
        script = PROJECT / 'tests/run-all-signal-integration.sh'
        worker = '''#!/usr/bin/bash
set -eu
if [[ $# == 5 && $1 == -I && $2 == -B && $3 == - && ${4%/*} == "$TMPDIR" ]]; then
    phase=before
    [[ -n $5 ]] || phase=admit
    [[ ! -f $ROOT_PATH ]] || phase=after
    printf '%s\\n' "$phase" >>"$EVENTS"
    if [[ $phase == admit ]]; then
        printf '%s' "$4" >"$ROOT_PATH.initial"
        case $REMOVAL in
            initial-missing) /usr/bin/rmdir -- "$4"; printf '%s\\n' removed-before-inspection >>"$EVENTS" ;;
            invalid-admission) printf '%s\\n' injected-absence >>"$EVENTS"; printf '%s\\n' absent; exit 0 ;;
        esac
    elif [[ $phase == before ]]; then
        printf '%s' "$5" >"$ROOT_PATH.identity"
    else
        # A simulated final refusal must not conceal a different observation request.
        [[ -n $5 && $4 == "$(<"$ROOT_PATH.initial")" && $5 == "$(<"$ROOT_PATH.identity")" ]] || exit 94
    fi
    if [[ $phase == after && $REMOVAL == unobservable ]]; then
        printf '%s\\n' 'controlled directory observation refusal' >&2
        exit 70
    fi
    exec /usr/bin/python3 "$@"
fi
[[ $# == 3 && $1 == -I && $2 == -B && $3 == - ]] || exit 91
/usr/bin/cat >/dev/null
printf 'worker\\n' >>"$EVENTS"
exit "$BODY_STATUS"
'''
        remove = '''#!/usr/bin/bash
set -eu
[[ $# == 3 && $1 == -rf && $2 == -- && ${3%/*} == "$TMPDIR" && -d $3 && ! -L $3 ]] || exit 92
printf 'remove\\n' >>"$EVENTS"
printf '%s' "$3" >"$ROOT_PATH"
case $REMOVAL in
    clean) exec /usr/bin/rm "$@" ;;
    refused) printf '%s\\n' 'private fixture diagnostic' >&2; exit 23 ;;
    retained | unobservable) exit 0 ;;
    *) exit 93 ;;
esac
'''
        for result in (0, 73):
            modes = ('clean', 'refused', 'retained', 'unobservable')
            for mode in modes + (('initial-missing', 'invalid-admission') if result == 0 else ()):
                with self.subTest(worker=result, removal=mode), tempfile.TemporaryDirectory() as name:
                    root = Path(name)
                    tools, scratch = root / 'bin', root / 'scratch'
                    tools.mkdir()
                    scratch.mkdir()
                    for executable, text in (('python3', worker), ('rm', remove)):
                        shim = tools / executable
                        shim.write_text(text, encoding='ascii')
                        shim.chmod(0o700)
                    events, receipt = root / 'events', root / 'root-path'
                    env = {'PATH': f'{tools}:/usr/bin:/bin', 'TMPDIR': str(scratch),
                           'EVENTS': str(events), 'ROOT_PATH': str(receipt),
                           'BODY_STATUS': str(result), 'REMOVAL': mode}
                    answer = subprocess.run(['/usr/bin/bash', str(script)], env=env, capture_output=True, timeout=5)
                    initial = (root / 'root-path.initial').read_bytes()
                    target = Path(os.fsdecode(initial))
                    self.assertEqual(os.fsencode(target), initial)
                    refused_admission = {'initial-missing': 'removed-before-inspection', 'invalid-admission': 'injected-absence'}
                    if mode in refused_admission:
                        expected_events = ['admit', refused_admission[mode]]
                        self.assertNotIn(receipt, root.iterdir())
                    else:
                        expected_events = ['admit', 'worker', 'before', 'remove'] + ([] if mode == 'refused' else ['after'])
                        self.assertEqual(receipt.read_bytes(), initial)
                    self.assertEqual(events.read_bytes(), ('\n'.join(expected_events) + '\n').encode('ascii'))
                    self.assertEqual(target.parent, scratch)
                    self.assertEqual(list(scratch.iterdir()), [] if mode in ('clean', 'initial-missing') else [target])
                    self.assertEqual(answer.returncode, result if result else 0 if mode == 'clean' else 70)
                    expected = {'clean': b'',
                                'refused': b'Error: unable to remove run-all signal fixture (rm status 23).\n',
                                'retained': b'Error: run-all signal fixture removal was not confirmed.\n',
                                'unobservable': b'controlled directory observation refusal\n',
                                'initial-missing': (b'Error: runner log directory observation failed (errno 2).\n'
                                                    b'Error: run-all signal fixture cleanup lacks an admitted directory identity.\n'),
                                'invalid-admission': b'Error: run-all signal fixture cleanup lacks an admitted directory identity.\n'}
                    self.assertEqual(answer.stdout, b'')
                    self.assertEqual(answer.stderr, expected[mode])

    def test_run_all_rescue_attempts_both_children_and_keeps_the_primary(self):
        source = (PROJECT / 'tests/run-all-signal-integration.sh').read_text(encoding='utf-8')
        controller = source.split("<<'PY_CONTROLLER'\n", 1)[1].split('\nPY_CONTROLLER\n', 1)[0]
        [function] = [node for node in ast.parse(controller).body
                      if isinstance(node, ast.FunctionDef) and node.name == 'finish_case']
        cases = ((False, False, True, False), (True, False, True, False),
                 (False, True, True, False), (True, True, True, False),
                 (False, False, False, False), (False, False, False, True),
                 (False, False, True, True), (True, True, True, True))
        for previous, failed_poll, failed_rescue, failed_quit in cases:
            with self.subTest(previous=previous, poll=failed_poll, rescue=failed_rescue, quit=failed_quit):
                first = AssertionError('original functional failure')
                poll_error = OSError(errno.EIO, 'controlled poll failure')
                rescue_error = OSError(errno.EIO, 'controlled rescue failure')
                shutdown_error = OSError(errno.ENOSPC, 'controlled shutdown failure')
                rescue = mock.Mock(side_effect=[rescue_error if failed_rescue else None, None])
                shutdown = mock.Mock(side_effect=shutdown_error if failed_quit else None)
                runner = mock.Mock()
                runner.poll.return_value = 0
                if failed_poll:
                    runner.poll.side_effect = poll_error
                namespace = {'sys': sys, 'terminate_if_needed': rescue,
                             'identity_observer': SimpleNamespace(close_utilities=shutdown)}
                exec(compile(ast.Module([function], []), str(PROJECT), 'exec'), namespace)
                finish = namespace['finish_case']
                if not callable(finish):
                    self.fail('the extracted finish_case must be callable')
                seen = None
                try:
                    try:
                        if previous:
                            raise first
                    finally:
                        finish(runner, 'private-fixture', 7, 9)
                except (AssertionError, OSError) as error:
                    seen = error
                faults = [(label, error) for failed, label, error in (
                    (previous, '', first), (failed_poll, 'runner poll', poll_error),
                    (failed_rescue, 'descendant rescue', rescue_error),
                    (failed_quit, 'observer shutdown', shutdown_error)) if failed]
                self.assertIs(seen, faults[0][1] if faults else None)
                self.assertEqual(getattr(seen, '__notes__', []),
                                 [f'Runner fixture cleanup failed: {label}.' for label, _ in faults[1:]])
                self.assertEqual(rescue.call_args_list, [mock.call(7, 'private-fixture'), mock.call(9, 'private-fixture')])
                runner.kill.assert_not_called()
                runner.wait.assert_not_called()
                runner.stderr.close.assert_called_once_with()
                shutdown.assert_called_once_with()

    def test_each_runner_oracle_propagates_unreadable_environment(self):
        # These names belong to the five fixture environments that launch the children.
        markers = {
            'tests/run-all-signal-integration.sh': {
                'PY_CONTROLLER': b'YTDLP_ARIA2_RUN_ALL_SIGNAL_TOKEN=',
            },
            'tests/test-runner-integration.sh': {
                'PY_STARTUP_STRESS': b'YTDLP_ARIA2_TEST_CHILD_TOKEN=',
                'PY_FINAL_TRANSITION': b'YTDLP_ARIA2_TEST_CHILD_TOKEN=',
                'PY_STOPPED_IDENTITY': b'YTDLP_ARIA2_STOPPED_IDENTITY_TOKEN=',
                'PY_SIGNAL_RESISTANT': b'YTDLP_ARIA2_STUBBORN_FIXTURE_TOKEN=',
            },
        }
        for relative, expected in markers.items():
            source = (PROJECT / relative).read_text(encoding='utf-8')
            examined = set()
            for match in re.finditer(r"<<'(?P<tag>PY_[A-Z_]+)'\n(?P<body>.*?)\n(?P=tag)(?:\n|$)",
                                     source, re.S):
                tree = ast.parse(match['body'])
                definitions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'running']
                if not definitions:
                    continue
                tag = match['tag']
                self.assertEqual(len(definitions), 1, (relative, tag))
                function = definitions[0]
                self.assertIn(tag, expected)
                self.assertNotIn(tag, examined)
                examined.add(tag)
                namespace = {'identity_observer': observer, 'os': os}
                exec(compile(ast.Module(body=[function], type_ignores=[]), relative + ':' + tag, 'exec'), namespace)
                for data in (b'public-fixture', b'public-fixture-\xff'):
                    token = os.fsdecode(data)
                    argument = Path(token) if tag in ('PY_STARTUP_STRESS', 'PY_FINAL_TRANSITION') else token
                    pid, marker = 123, expected[tag] + data
                    for outcome in (False, True, errno.EACCES, errno.EIO):
                        with self.subTest(file=relative, heredoc=tag, token=data, outcome=outcome), \
                                mock.patch.object(observer, 'token_process_is_live') as check:
                            if type(outcome) is bool:
                                check.return_value = outcome
                                self.assertIs(namespace['running'](pid, argument), outcome)
                            else:
                                first = observer.ObservationError(outcome)
                                check.side_effect = first
                                with self.assertRaises(observer.ObservationError) as caught:
                                    namespace['running'](pid, argument)
                                self.assertIs(caught.exception, first)
                            check.assert_called_once_with(pid, marker)
                            self.assertIs(type(check.call_args.args[0]), int)
            self.assertEqual(examined, set(expected))


    def test_startup_timeout_survives_broken_diagnostic_and_drains_session(self):
        """A lost diagnostic reader must not interrupt group rescue or replace the timeout."""
        source = (PROJECT / 'tests/test-runner-integration.sh').read_text(encoding='utf-8')
        body = source.split("<<'PY_STARTUP_STRESS'\n", 1)[1].split('\nPY_STARTUP_STRESS\n', 1)[0]
        scope, = [node for node in ast.walk(ast.parse(body)) if isinstance(node, ast.Try)
                  and any(handler.type and ast.unparse(handler.type) == 'subprocess.TimeoutExpired'
                          for handler in node.handlers)]
        program = compile(ast.Module([scope], []), 'PY_STARTUP_STRESS', 'exec')
        first = subprocess.TimeoutExpired('fixture', 10)
        process = mock.Mock(pid=123, returncode=None)
        calls = mock.Mock()
        calls.attach_mock(process.communicate, 'drain')
        process.communicate.side_effect = [first, (None, b'rescued')]
        calls.report.side_effect = BrokenPipeError(errno.EPIPE, 'private')
        missing = mock.Mock()
        missing.exists.return_value = False
        missing.read_text.side_effect = FileNotFoundError()
        namespace = dict(identity_observer=observer, process=process, subprocess=subprocess,
                         os=SimpleNamespace(waitid=mock.Mock(return_value=None), P_PID=os.P_PID,
                                            WEXITED=os.WEXITED, WNOHANG=os.WNOHANG, WNOWAIT=os.WNOWAIT,
                                            readlink=mock.Mock(side_effect=FileNotFoundError())),
                         pathlib=SimpleNamespace(Path=mock.Mock(return_value=missing)),
                         signal=signal, json=json, time=time, print=calls.report,
                         started=0, iteration=7, marker=missing, registration_gate=missing,
                         signal_sent_gate=missing, unregistered_signal_gate=missing)
        with (mock.patch.object(observer.os, 'waitid', calls.authority),
              mock.patch.object(observer.os, 'killpg', calls.rescue)):
            with self.assertRaisesRegex(AssertionError, 'iteration 7 timed out: rescued') as caught:
                exec(program, namespace)
        self.assertIs(caught.exception.__cause__, first)
        self.assertEqual(calls.mock_calls, [
            mock.call.drain(timeout=10), mock.call.report(mock.ANY, flush=True),
            mock.call.authority(os.P_PID, 123, os.WEXITED | os.WNOHANG | os.WNOWAIT),
            mock.call.rescue(123, signal.SIGKILL), mock.call.drain(timeout=5),
        ])
        self.assertEqual(json.loads(calls.report.call_args.args[0])['event'],
                         'startup-timeout-before-rescue')
        self.assertEqual(getattr(first, '__notes__', []), [
            f'Runner fixture cleanup also failed (errno {errno.EPIPE}).',
        ])

        calls.reset_mock()
        calls.authority.side_effect = ChildProcessError(errno.ECHILD, 'private')
        initial = OSError(errno.EIO, 'primary')
        process.communicate.side_effect = [initial, BrokenPipeError(errno.EPIPE, 'private')]
        process.wait.side_effect = subprocess.TimeoutExpired('fixture', 5)
        with (mock.patch.object(observer.os, 'waitid', calls.authority),
              mock.patch.object(observer.os, 'killpg', calls.rescue)):
            with self.assertRaises(OSError) as raised:
                exec(program, namespace)
        self.assertIs(raised.exception, initial)
        calls.authority.assert_called_once_with(os.P_PID, 123, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        calls.rescue.assert_not_called()
        process.kill.assert_not_called()
        self.assertEqual(process.communicate.call_args_list,
                         [mock.call(timeout=10), mock.call(timeout=5)])
        process.wait.assert_called_once_with(timeout=5)
        process.stderr.close.assert_called_once_with()
        self.assertEqual(getattr(initial, '__notes__', []), [
            f'Runner fixture cleanup also failed (errno {errno.ECHILD}).',
            f'Runner fixture cleanup also failed (errno {errno.EPIPE}).',
            'Runner fixture cleanup also failed.',
        ])

    def test_runner_controller_cleanup_keeps_the_first_fault(self):
        source = (PROJECT / 'tests/test-runner-integration.sh').read_text(encoding='utf-8')
        for tag in ('PY_STARTUP_STRESS', 'PY_FINAL_TRANSITION', 'PY_STOPPED_IDENTITY', 'PY_SIGNAL_RESISTANT'):
            body = source.split(f"<<'{tag}'\n", 1)[1].split(f'\n{tag}\n', 1)[0]
            # Select the actual try that observes a child and rechecks it in its own cleanup.
            scopes = [node for node in ast.walk(ast.parse(body)) if isinstance(node, ast.Try)
                      and all(any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                                  and call.func.id == 'running' for statement in statements for call in ast.walk(statement))
                              for statements in (node.body, node.finalbody))]
            self.assertEqual(len(scopes), 1, tag)
            cleanup = compile(ast.Module(body=scopes[0].finalbody, type_ignores=[]), tag, 'exec')
            cases = [(False, False, False), (False, False, True), (True, False, False), (True, False, True)]
            if tag == 'PY_STOPPED_IDENTITY':
                cases.extend(((False, True, True), (True, True, True)))
            for prior, parent_failed, failed in cases:
                with self.subTest(tag=tag, prior=prior, parent_failed=parent_failed, failed=failed):
                    primary = observer.ObservationError(errno.EACCES)
                    parent_error = observer.ObservationError(errno.EBUSY)
                    secondary = observer.ObservationError(errno.EIO)
                    running = mock.Mock(return_value=False, side_effect=secondary if failed else None)
                    runner = mock.Mock()
                    runner.poll.return_value = 0
                    runner.poll.side_effect = parent_error if parent_failed else None
                    killing = mock.Mock()
                    namespace = {'running': running, 'child_pid': 123, 'marker': 'private-fixture',
                                 'identity_token': 'private-fixture', 'identity_observer': observer,
                                 'runner': runner, 'os': SimpleNamespace(kill=killing), 'signal': signal}
                    try:
                        try:
                            if prior:
                                raise primary
                        finally:
                            exec(cleanup, namespace)
                    except OSError as cause:
                        self.assertIs(cause, primary if prior else parent_error if parent_failed else secondary)
                    else:
                        self.assertFalse(prior or parent_failed or failed)
                    expected_notes = []
                    if prior and parent_failed:
                        expected_notes.append(f'Runner fixture cleanup also failed (errno {errno.EBUSY}).')
                    if (prior or parent_failed) and failed:
                        expected_notes.append(f'Runner fixture cleanup also failed (errno {errno.EIO}).')
                    self.assertEqual(getattr(primary if prior else parent_error, '__notes__', []), expected_notes)
                    running.assert_called_once_with(123, 'private-fixture')
                    self.assertIs(type(running.call_args.args[0]), int)
                    killing.assert_not_called()

    def test_runner_controllers_close_utilities_before_deciding_the_verdict(self):
        source = (PROJECT / 'tests/test-runner-integration.sh').read_text(encoding='utf-8')
        prefixes = (('PY_STARTUP_STRESS', 'runner-startup-stress-'), ('PY_FINAL_TRANSITION', 'runner-final-transition-'),
                    ('PY_STOPPED_IDENTITY', 'runner-stopped-identity-'), ('PY_SIGNAL_RESISTANT', 'runner-signal-resistant-'))
        for tag, prefix in prefixes:
            body = source.split(f"<<'{tag}'\n", 1)[1].split(f'\n{tag}\n', 1)[0]
            scope, = [node for node in ast.parse(body).body if isinstance(node, ast.With)]
            # Keep the controller's actual resource boundary. Substitute only its child workload.
            scope.body = ast.parse('work(temp_dir)').body
            program = compile(ast.Module([scope], []), tag, 'exec')
            cases = ((False, False, False), (False, False, True), (False, True, False), (False, True, True),
                     (True, False, False), (True, False, True), (True, True, False), (True, True, True))
            for failed_work, failed_close, failed_remove in cases:
                directory = tempfile.TemporaryDirectory()
                with self.subTest(tag=tag, work=failed_work, close=failed_close, directory=failed_remove), directory:
                    primary = observer.ObservationError(errno.EACCES)
                    secondary = observer.ObservationError(errno.ENOSPC)
                    remove_error = OSError(errno.EROFS, 'private path must not enter the note')
                    work = mock.Mock(side_effect=primary if failed_work else None)
                    quit_error = secondary if failed_close else None
                    remove = mock.Mock(side_effect=remove_error if failed_remove else directory.cleanup)
                    factory = mock.Mock(return_value=directory)
                    # A previously handled error in an outer owner is independent of this workload.
                    try:
                        raise LookupError('outer handler')
                    except LookupError:
                        with (mock.patch.object(observer, 'close_utilities', side_effect=quit_error) as shutdown,
                              mock.patch.object(directory, 'cleanup', remove)):
                            order = mock.Mock()
                            order.attach_mock(work, 'work')
                            order.attach_mock(shutdown, 'shutdown')
                            order.attach_mock(remove, 'remove')
                            seen = None
                            try:
                                exec(program, {'tempfile': SimpleNamespace(TemporaryDirectory=factory),
                                               'identity_observer': observer, 'work': work})
                            except OSError as error:
                                seen = error
                    factory.assert_called_once_with(prefix=prefix)
                    work.assert_called_once_with(directory.name)
                    shutdown.assert_called_once_with()
                    remove.assert_called_once_with()
                    self.assertEqual(order.mock_calls, [mock.call.work(directory.name), mock.call.shutdown(), mock.call.remove()])
                    self.assertEqual(Path(directory.name).is_dir(), failed_remove)
                    faults = [(error, note) for failed, error, note in (
                        (failed_work, primary, ''),
                        (failed_close, secondary, 'Runner fixture observer shutdown also failed (errno 28).'),
                        (failed_remove, remove_error, 'Runner fixture directory cleanup also failed (errno 30).'),
                    ) if failed]
                    self.assertIs(seen, faults[0][0] if faults else None)
                    self.assertEqual(getattr(seen, '__notes__', []), [note for _, note in faults[1:]])

    def test_signal_resistant_controller_requires_a_published_child(self):
        tag = 'PY_SIGNAL_RESISTANT'
        source = (PROJECT / 'tests/test-runner-integration.sh').read_text(encoding='utf-8')
        body = source.split(f"<<'{tag}'\n", 1)[1].split(f'\n{tag}\n', 1)[0]
        scope, = [item for item in ast.parse(body).body if isinstance(item, ast.With)]
        controller = compile(ast.Module(body=[scope], type_ignores=[]), tag, 'exec')
        records = (
            (None, 0, None), (b'0\n', 0, None), (b'-1\n', 0, None), (b'+123\n', 0, None),
            (b'0123\n', 0, None), (b'1_23\n', 0, None), (b' 123\n', 0, None), (b'123', 0, None),
            (b'123\n\n', 0, None), (b'1' * 30 + b'\n', 0, None), (b'\xff\n', 0, None),
            (b'2147483648\n', 0, None), (b'2147483647\n', 0, 2147483647), (b'123\n', 0, 123),
            (None, 71, None), (b'invalid\n', 71, None), (b'123\n', 71, 123),
        )
        for payload, status, published in records:
            with (self.subTest(payload=payload, status=status),
                  mock.patch.object(observer, 'close_utilities') as shutdown):
                paths = []

                def execute(argv, *, env, stdout, stderr, timeout, check):
                    marker = Path(argv[5])
                    paths.append(marker)
                    self.assertEqual(argv, ['bash', '-c', 'inert fixture', 'bash', 'fixture library', str(marker), 'fixture sleep'])
                    self.assertEqual(env, {'YTDLP_ARIA2_STUBBORN_FIXTURE_TOKEN': str(marker.parent / 'identity')})
                    self.assertEqual((stdout, stderr, timeout), (subprocess.DEVNULL, subprocess.PIPE, 5))
                    self.assertIs(check, False)
                    if payload is not None:
                        marker.write_bytes(payload)
                    return subprocess.CompletedProcess(argv, status, None, b'')

                running = mock.Mock(return_value=False)
                killing = mock.Mock()
                namespace = {'tempfile': tempfile, 'pathlib': SimpleNamespace(Path=Path),
                             'os': SimpleNamespace(environ={}, kill=killing), 'signal': signal,
                             'time': time, 're': re, 'identity_observer': observer, 'running': running,
                             'subprocess': SimpleNamespace(run=execute, DEVNULL=subprocess.DEVNULL, PIPE=subprocess.PIPE),
                             'fixture': 'inert fixture', 'library': 'fixture library', 'sleep_path': 'fixture sleep'}
                if status:
                    with self.assertRaisesRegex(AssertionError, 'signal-resistant fixture failed') as caught:
                        exec(controller, namespace)
                    notes = ['Runner fixture cleanup also failed.'] if payload is not None and published is None else []
                    self.assertEqual(getattr(caught.exception, '__notes__', []), notes)
                elif published is None and payload is not None:
                    with self.assertRaisesRegex(AssertionError, 'published an invalid child PID'):
                        exec(controller, namespace)
                elif payload is None:
                    with self.assertRaisesRegex(AssertionError, 'did not publish a positive child PID'):
                        exec(controller, namespace)
                else:
                    exec(controller, namespace)
                self.assertEqual(len(paths), 1)
                self.assertFalse(paths[0].parent.exists())
                shutdown.assert_called_once_with()
                count = 0 if published is None else 1 if status else 2
                self.assertEqual(running.call_args_list, [mock.call(published, str(paths[0].parent / 'identity'))] * count)
                for call in running.call_args_list:
                    self.assertIs(type(call.args[0]), int)
                killing.assert_not_called()


class TeardownRescueTests(unittest.TestCase):
    """Exercise the rescue consumer with private children and native pidfds."""

    @contextmanager
    def fixture(self, count=2, foreign=False):
        real_os, real_signal, real_observer = os, signal, observer
        case = ProcessTests('test_mock_rescue_requires_token_and_current_start_identity')
        case.setUp()
        children, witnesses, sentinels, attempts, events = [], [], [], [], []
        active = {}
        fixture = SimpleNamespace(case=case, events=events, children=children,
                                  witnesses=witnesses, sentinels=sentinels,
                                  close_attempts=attempts, active=active, outcome=None)
        try:
            for index in range(count + int(foreign)):
                environment = dict(real_os.environ)
                environment.pop('YTDLP_QUALIFICATION_TOKEN', None)
                if index < count:
                    environment['YTDLP_QUALIFICATION_TOKEN'] = case.token
                process = subprocess.Popen(
                    [sys.executable, '-I', '-c',
                     'import time; print("ready", flush=True); time.sleep(30)'],
                    env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=True)
                children.append(process)
                readiness = select.poll()
                readiness.register(process.stdout, select.POLLIN)
                self.assertTrue(readiness.poll(3000), 'private child did not acknowledge startup')
                self.assertEqual(process.stdout.readline(), b'ready\n')
                witnesses.append(real_os.pidfd_open(process.pid))
            rows = {str(process.pid): real_observer.current_process(process.pid)
                    for process in children}
            real_observer.close_utilities()
            fixture.rows = rows
            fixture.count = count
            fixture.real_os = real_os
            fixture.real_signal = real_signal
            fixture.real_observer = real_observer
            fixture.marker = case.observer.marker
            fixture.sentinel_path = case.root / 'sentinel'
            fixture.sentinel_path.write_bytes(b'private descriptor sentinel')
            fixture.sentinel_identity = fixture.sentinel_path.stat()
            yield fixture
        finally:
            # Assertions precede this owner-only safety net. It cannot turn an
            # unconfirmed candidate rescue into a passing behavioral oracle.
            for process in children:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=3)
            for descriptor in list(active):
                real_os.close(descriptor)
            for descriptor in sentinels + witnesses:
                real_os.close(descriptor)
            real_observer.close_utilities()
            case.temp.cleanup()

    def drive(self, fixture, *, initial_error=None, snapshot_error=None,
              open_errors=None, identity_errors=None, replaced=(), signal_errors=None,
              close_errors=None, reuse=(), communicate_errors=None,
              terminal_error=None, terminal_live=False, initial_live=True,
              popen_fallback=False, disappear_at=None, expected_survivor=None):
        """Inject at local boundaries, leaving observer/kernel global APIs alone."""
        open_errors, identity_errors = open_errors or {}, identity_errors or {}
        signal_errors, close_errors = signal_errors or {}, close_errors or {}
        communicate_errors = communicate_errors or {}
        case, events = fixture.case, fixture.events
        real_os, real_signal = fixture.real_os, fixture.real_signal
        by_pid = {process.pid: index for index, process in enumerate(fixture.children)}
        owned = dict(list(fixture.rows.items())[:fixture.count])
        generation = 0

        def sample():
            events.append(('sample',))
            if initial_error is not None:
                raise initial_error
            return {'live': owned if initial_live else {}}

        def snapshot():
            events.append(('snapshot',))
            if snapshot_error is not None:
                raise snapshot_error
            return {int(pid): row for pid, row in fixture.rows.items()}

        def disappear(phase, index):
            if disappear_at == phase and index == 0:
                process = fixture.children[index]
                process.kill()
                process.communicate(timeout=3)
                error = ProcessLookupError(errno.ESRCH, 'injected after confirmed child exit')
                events.append(('disappeared', phase, index, process.returncode, error))
                raise error

        def opener(pid):
            nonlocal generation
            index = by_pid[pid]
            events.append(('open', index))
            disappear('open', index)
            if index in open_errors:
                raise open_errors[index]
            descriptor = real_os.pidfd_open(pid)
            generation += 1
            fixture.active[descriptor] = (index, generation)
            return descriptor

        def current(pid):
            index = by_pid[pid]
            events.append(('identity', index))
            disappear('identity', index)
            if index in identity_errors:
                raise identity_errors[index]
            row = fixture.rows[str(pid)]
            if index in replaced:
                events.append(('replaced', index))
                return dict(row, start=row['start'] + 1)
            return row

        def send(descriptor, number):
            index, _generation = fixture.active[descriptor]
            events.append(('signal', index, number))
            disappear('signal', index)
            if index in signal_errors:
                raise signal_errors[index]
            # Invalid candidates are recorded for a causal no-signal assertion,
            # without exposing an unrelated child to the deliberately bad mutant.
            if index < fixture.count and index not in replaced:
                real_signal.pidfd_send_signal(descriptor, number)

        def closer(descriptor):
            value = fixture.active.pop(descriptor, None)
            fixture.close_attempts.append((descriptor, value))
            events.append(('close', value))
            if value is None:
                # Do not actually close a sentinel on an intentionally bad retry.
                return
            index, _generation = value
            real_os.close(descriptor)
            if index in reuse:
                sentinel = real_os.open(fixture.sentinel_path, real_os.O_RDONLY)
                if sentinel != descriptor:
                    real_os.dup2(sentinel, descriptor)
                    real_os.close(sentinel)
                fixture.sentinels.append(descriptor)
            if index in close_errors:
                raise close_errors[index]

        def terminal_sample():
            events.append(('terminal',))
            if terminal_error is not None:
                raise terminal_error
            live = {str(process.pid): fixture.rows[str(process.pid)]
                    for index, process in enumerate(fixture.children[:fixture.count])
                    if not self.exited(fixture, index)}
            return {'live': owned if terminal_live else live}

        def known_remain(known):
            terminal.known.update(known)
            return bool(terminal_sample()['live']) or any(not self.exited(fixture, by_pid[pid]) for pid, _ in known)

        terminal = SimpleNamespace(known=set(), sample=terminal_sample, close=lambda: None)
        case.observer = SimpleNamespace(marker=fixture.marker,
                                        known={(int(pid), row['start']) for pid, row in owned.items()},
                                        sample=sample, close=lambda: None)
        if popen_fallback:
            for index, process in enumerate(fixture.children[:fixture.count]):
                def poll(index=index, process=process):
                    events.append(('poll', index))
                    return process.poll()

                def kill(index=index, process=process):
                    events.append(('kill', index))
                    return process.kill()

                def communicate(timeout, index=index, process=process):
                    events.append(('communicate', index))
                    if index in communicate_errors:
                        raise communicate_errors[index]
                    return process.communicate(timeout=timeout)
                case.processes.append(SimpleNamespace(pid=process.pid, poll=poll, kill=kill, communicate=communicate))

        real_time = time
        deadline_advanced = False

        def fixture_now():
            if deadline_advanced:
                events.append(('survivor-deadline',))
                return real_time.monotonic() + 2
            return real_time.monotonic()

        def pending_fixture_children(known):
            # The outer fixture owns these Popen statuses. Observe its pinned
            # children without consuming a status or injecting a wait result.
            nonlocal deadline_advanced
            pending = set()
            for pid, start in known:
                index = by_pid[pid]
                self.assertEqual(start, fixture.rows[str(pid)]['start'])
                if fixture.children[index].returncode is None:
                    status = real_os.waitid(real_os.P_PIDFD, fixture.witnesses[index],
                                            real_os.WEXITED | real_os.WNOHANG | real_os.WNOWAIT)
                    if status is None:
                        pending.add(index)
            # Only the deliberate survivor remains. Exercise the real deadline
            # branch without spending two wall seconds waiting for the owner.
            if expected_survivor is not None and pending == {expected_survivor}:
                self.assertEqual(len(known), fixture.count)
                self.assertFalse(self.exited(fixture, expected_survivor))
                deadline_advanced = True
            return bool(pending)

        fake_os = SimpleNamespace(
            pidfd_open=opener, close=closer,
            kill=lambda pid, number: events.append(('unsafe-pid-signal', pid, number)))
        fake_signal = SimpleNamespace(SIGKILL=real_signal.SIGKILL, pidfd_send_signal=send)
        fake_observer = SimpleNamespace(snapshot=snapshot, current_process=current, close_utilities=lambda: None,
                                        Observer=lambda _token: terminal,
                                        ObservationError=fixture.real_observer.ObservationError)
        clock = real_time if expected_survivor is None else SimpleNamespace(monotonic=fixture_now, sleep=real_time.sleep)
        with mock.patch.dict(globals(), os=fake_os, signal=fake_signal, observer=fake_observer, time=clock), \
                mock.patch.object(case, 'sample_consumers', new=sample), \
                mock.patch.object(case, 'adopted_rows', new=snapshot), \
                mock.patch.object(case, 'reap_adopted', new=pending_fixture_children), \
                mock.patch.object(case, 'known_remain', new=known_remain):
            try:
                case.tearDown()
            except BaseException as error:
                fixture.outcome = error
        if expected_survivor is not None:
            self.assertIn(('survivor-deadline',), events, 'The deadline of the isolated survivor was not checked')
        fixture.terminal = terminal
        return fixture.outcome

    def exited(self, fixture, index):
        poller = select.poll()
        poller.register(fixture.witnesses[index], select.POLLIN)
        return bool(poller.poll(0))

    def assert_rescued(self, fixture):
        self.assertFalse(any(event[0] == 'unsafe-pid-signal' for event in fixture.events),
                         'candidate attempted signal authority based on a numeric PID alone')
        self.assertTrue(all(self.exited(fixture, index) for index in range(fixture.count)),
                        'a private child survived candidate rescue')
        self.assertIn(('terminal',), fixture.events, 'terminal observation was skipped')
        expected = {(int(pid), row['start'])
                    for pid, row in list(fixture.rows.items())[:fixture.count]}
        self.assertEqual(fixture.terminal.known, expected, 'terminal identities were not preserved')
        self.assertFalse(fixture.active, 'a candidate-owned pidfd remained open')
        generations = [value for _descriptor, value in fixture.close_attempts]
        self.assertNotIn(None, generations, 'a consumed/reassigned descriptor was closed again')
        self.assertEqual(len(generations), len(set(generations)), 'a pidfd generation was closed twice')

    def secondary(self, error):
        return getattr(error, 'teardown_secondary_errors', None)

    def test_nominal_rescue_closes_each_generation_and_confirms_terminal(self):
        with self.fixture() as fixture:
            self.assertIsNone(self.drive(fixture))
            self.assert_rescued(fixture)
            self.assertEqual(len(fixture.close_attempts), 2)
            self.assertEqual([event[1] for event in fixture.events if event[0] == 'signal'], [0, 1])
            self.assertFalse(fixture.case.root.exists(), 'confirmed clean fixture was not removed')

    def test_first_observation_error_survives_close_error_and_rescue_continues(self):
        with self.fixture() as fixture:
            first = PermissionError(errno.EACCES, 'private observation detail')
            later = OSError(errno.EIO, 'private close detail')
            self.assertIs(self.drive(fixture, initial_error=first, close_errors={0: later}), first)
            self.assertEqual(first.errno, errno.EACCES)
            self.assert_rescued(fixture)
            self.assertEqual(self.secondary(first), (('OSError', errno.EIO),))
            self.assertTrue(fixture.case.root.is_dir())

    def test_isolated_close_error_remains_blocking_without_stopping_next_rescue(self):
        with self.fixture() as fixture:
            first = OSError(errno.EIO, 'private close detail')
            self.assertIs(self.drive(fixture, close_errors={0: first}), first)
            self.assert_rescued(fixture)
            self.assertEqual(self.secondary(first), ())
            self.assertTrue(fixture.case.root.is_dir())
            names = [event[0:2] for event in fixture.events]
            self.assertLess(names.index(('close', (0, 1))), names.index(('open', 1)))

    def test_consumed_fd_is_never_retried_even_after_number_reuse(self):
        for number in (errno.EIO, errno.EINTR, errno.EBADF):
            with self.subTest(errno=number), self.fixture() as fixture:
                first = OSError(number, 'injected after real kernel close')
                self.assertIs(self.drive(fixture, close_errors={0: first}, reuse=(0,)), first)
                self.assert_rescued(fixture)
                self.assertEqual(len(fixture.sentinels), 1)
                actual = fixture.real_os.fstat(fixture.sentinels[0])
                expected = fixture.sentinel_identity
                self.assertEqual((actual.st_dev, actual.st_ino), (expected.st_dev, expected.st_ino))
                self.assertEqual(fixture.real_os.read(fixture.sentinels[0], 27), b'private descriptor sentinel')

    def test_close_failure_does_not_skip_owned_popen_or_terminal_checks(self):
        with self.fixture() as fixture:
            first = OSError(errno.EIO, 'injected close')
            self.assertIs(self.drive(fixture, close_errors={0: first}, popen_fallback=True), first)
            self.assert_rescued(fixture)
            self.assertEqual([event[1] for event in fixture.events if event[0] == 'communicate'], [0, 1])
            self.assertLess(fixture.events.index(('communicate', 1)), fixture.events.index(('terminal',)))

    def test_replaced_identity_is_not_signaled_or_declared_terminal(self):
        with self.fixture() as fixture:
            result = self.drive(fixture, replaced=(0,), expected_survivor=0)
            self.assertIn(('replaced', 0), fixture.events, 'Rescue missed the replacement injection')
            self.assertIsInstance(result, fixture.real_observer.ObservationError)
            self.assertEqual(result.errno, errno.EBUSY)
            self.assertNotIn(('signal', 0, fixture.real_signal.SIGKILL), fixture.events)
            self.assertFalse(self.exited(fixture, 0))
            self.assertTrue(self.exited(fixture, 1))
            self.assertTrue(fixture.case.root.is_dir())
            self.assertIn(('terminal',), fixture.events)
            self.assertFalse(fixture.active)

    def test_foreign_marker_is_excluded_from_snapshot_rescue(self):
        with self.fixture(foreign=True) as fixture:
            self.assertIsNone(self.drive(fixture, initial_live=False))
            self.assert_rescued(fixture)
            self.assertFalse(self.exited(fixture, 2), 'foreign witness was signaled')
            self.assertNotIn(('open', 2), fixture.events, 'foreign marker entered rescue selection')
            self.assertFalse(fixture.case.root.exists())

    def test_disappearance_does_not_skip_other_rescue_or_claim_unknown_exit(self):
        for phase in ('open', 'identity', 'signal'):
            for number in (errno.ESRCH, errno.ENOENT):
                with self.subTest(phase=phase, errno=number), self.fixture() as fixture:
                    injected = OSError(number, 'injected disappearance')
                    arguments = {phase + '_errors': {0: injected}}
                    result = self.drive(fixture, expected_survivor=0, **arguments)
                    self.assertIn((phase, 0), [event[:2] for event in fixture.events])
                    self.assertIsNotNone(injected.__traceback__, 'Disappearance error was not raised')
                    self.assertIsInstance(result, fixture.real_observer.ObservationError)
                    self.assertEqual(result.errno, errno.EBUSY)
                    self.assertFalse(self.exited(fixture, 0), 'injection unexpectedly terminated its witness')
                    self.assertTrue(self.exited(fixture, 1), 'independent rescue was skipped')
                    self.assertIn(('terminal',), fixture.events)
                    self.assertTrue(fixture.case.root.is_dir())
                    self.assertFalse(fixture.active)

    def test_confirmed_disappearance_allows_remaining_rescue_without_false_error(self):
        for phase in ('open', 'identity', 'signal'):
            with self.subTest(phase=phase), self.fixture() as fixture:
                self.assertIsNone(self.drive(fixture, disappear_at=phase))
                exits = [event for event in fixture.events if event[0] == 'disappeared']
                self.assertEqual(len(exits), 1, 'Confirmed disappearance injection missing')
                _, boundary, index, status, error = exits[0]
                self.assertEqual((boundary, index, status, error.errno), (phase, 0, -signal.SIGKILL, errno.ESRCH))
                self.assertIsNotNone(error.__traceback__, 'Confirmed disappearance error was not raised')
                self.assert_rescued(fixture)
                self.assertFalse(fixture.case.root.exists())

    def test_snapshot_primary_survives_close_error_with_initial_live_inventory(self):
        with self.fixture() as fixture:
            first = ValueError('private snapshot detail')
            later = OSError(errno.EIO, 'private close detail')
            self.assertIs(self.drive(fixture, snapshot_error=first, close_errors={0: later}), first)
            self.assert_rescued(fixture)
            self.assertEqual(self.secondary(first), (('OSError', errno.EIO),))
            self.assertTrue(fixture.case.root.is_dir())

    def test_combined_errors_keep_chronological_primary_and_bounded_metadata(self):
        with self.fixture(count=3) as fixture:
            first = PermissionError(errno.EPERM, 'private initial text')
            timeout = subprocess.TimeoutExpired('private command', 5)
            terminal = OSError(errno.EIO, 'private terminal text')
            result = self.drive(
                fixture, initial_error=first,
                open_errors={0: OSError(errno.EMFILE, 'private open')},
                signal_errors={1: PermissionError(errno.EPERM, 'private signal')},
                close_errors={1: OSError(errno.EIO, 'private close')},
                communicate_errors={0: timeout}, terminal_error=terminal, popen_fallback=True)
            self.assertIs(result, first)
            self.assertEqual(first.errno, errno.EPERM)
            self.assertEqual([event[1] for event in fixture.events if event[0] == 'open'], [0, 1, 2])
            self.assertEqual([event[1] for event in fixture.events if event[0] == 'communicate'], [0, 1, 2])
            self.assertIn(('terminal',), fixture.events)
            secondary = self.secondary(first)
            self.assertEqual(secondary, (('OSError', errno.EMFILE), ('OSError', errno.EPERM),
                                         ('OSError', errno.EIO), ('TimeoutExpired', None),
                                         ('OSError', errno.EIO)))
            self.assertNotIn('private', repr(secondary))
            self.assertTrue(fixture.case.root.is_dir())

    def test_snapshot_error_keeps_original_identity_and_fallback_rescue(self):
        with self.fixture() as fixture:
            first = IndexError('private initial parser detail')
            second = ValueError('private snapshot detail')
            result = self.drive(fixture, initial_error=first, snapshot_error=second,
                                popen_fallback=True)
            self.assertIs(result, first)
            self.assertEqual(self.secondary(first), (('ValueError', None),))
            self.assert_rescued(fixture)
            self.assertEqual([event[1] for event in fixture.events if event[0] == 'communicate'], [0, 1])
            self.assertTrue(fixture.case.root.is_dir())

    def test_terminal_failure_never_allows_fixture_cleanup(self):
        for mode in ('error', 'live'):
            with self.subTest(mode=mode), self.fixture() as fixture:
                terminal = PermissionError(errno.EACCES, 'private terminal detail')
                options = {'terminal_error': terminal} if mode == 'error' else {'terminal_live': True}
                result = self.drive(fixture, **options)
                if mode == 'error':
                    self.assertIs(result, terminal)
                else:
                    self.assertIsInstance(result, fixture.real_observer.ObservationError)
                self.assert_rescued(fixture)
                self.assertTrue(fixture.case.root.is_dir(), 'uncertain fixture evidence was erased')
                fixture.case.doCleanups()
                self.assertTrue(fixture.case.root.is_dir(), 'unittest cleanup erased uncertain evidence')

    def test_secondary_metadata_is_bounded_without_private_exception_text(self):
        with self.fixture(count=10) as fixture:
            first = ValueError('private initial detail')
            errors = {index: OSError(errno.EIO, 'private close detail') for index in range(10)}
            self.assertIs(self.drive(fixture, initial_error=first, close_errors=errors), first)
            self.assert_rescued(fixture)
            self.assertEqual(self.secondary(first), (('OSError', errno.EIO),) * 8)
            self.assertEqual(getattr(first, 'teardown_secondary_overflow', None), 2)
            self.assertNotIn('private', repr(self.secondary(first)))

    def test_programming_errors_and_base_exceptions_are_not_silently_accepted(self):
        for interruption in (AssertionError('injected programming failure'),
                             KeyboardInterrupt(), SystemExit(7)):
            with self.subTest(exception=type(interruption).__name__), self.fixture() as fixture:
                self.assertIs(self.drive(fixture, close_errors={0: interruption}), interruption)
                fixture.case.doCleanups()
                self.assertTrue(fixture.case.root.is_dir())
                self.assertEqual(len(fixture.close_attempts), 1)


def report_first_failure(watcher, error):
    """Publish the native refusal and local aliases through closed validators."""
    record = {'complete': False}
    try:
        record['diagnostic'] = observer.copy_diagnostic(watcher.diagnostic_failure(error))
        projected = observer.IdentityProjection().project(watcher.identity_failure(error))
        record['identity'] = observer.copy_identity_export(projected)
        record['complete'] = record['diagnostic']['complete'] and record['identity']['complete']
    finally:
        sys.stderr.write('\n' + json.dumps({'process_first_failure': record}, separators=(',', ':')) + '\n')


class StressFirstFailureTests(unittest.TestCase):
    """Test the native backend and the reporting contract at real fixture boundaries."""

    def test_success_is_silent_and_restores_caller_diagnostics(self):
        case = ProcessTests()
        for diag, identity in ((False, False), (True, False), (True, True)):
            with self.subTest(diagnostic=diag, identity=identity):
                case.observer = observer.Observer('public-fixture', diagnostics=diag, identity_diagnostics=identity)
                case.first_refusal_reported = False
                output = io.StringIO()
                try:
                    with redirect_stderr(output):
                        self.assertFalse(case.sample_consumers()['live'])
                    self.assertEqual((case.observer.diagnostics_enabled, case.observer.identity_diagnostics_enabled),
                                     (diag, identity))
                    self.assertFalse(case.first_refusal_reported)
                    self.assertEqual(output.getvalue(), '')
                finally:
                    case.observer.close()

    def test_export_failure_restores_options_and_preserves_the_first_error(self):
        for number in (errno.ESRCH, errno.EIO):
            with self.subTest(number=number):
                case = ProcessTests()
                case.observer = observer.Observer('public-fixture', diagnostics=True)
                case.first_refusal_reported = False
                first = observer.ObservationError(number)
                with mock.patch.object(case.observer, '_channel', side_effect=first) as channel, \
                        mock.patch(__name__ + '.report_first_failure', side_effect=OSError(errno.EIO)) as export:
                    for _ in range(2):
                        with self.assertRaises(observer.ObservationError) as caught:
                            case.sample_consumers()
                        self.assertIs(caught.exception, first)
                        self.assertIs(case.observer.error, first)
                        self.assertTrue(case.observer.diagnostics_enabled)
                        self.assertFalse(case.observer.identity_diagnostics_enabled)
                    export.assert_called_once_with(case.observer, first)
                    channel.assert_called_once_with()
                case.observer.close()

    def test_private_child_open_refusal_survives_capture_and_teardown(self):
        # Each worker authenticates before it withdraws procfs access. Only
        # its owner releases it; absence of an unrelated process grants nothing.
        child_code = """import ctypes, os
os.write(1, b'R')
if os.read(0, 1) != b'D' or ctypes.CDLL(None).prctl(4, 0, 0, 0, 0): os._exit(91)
os.write(1, b'D')
if os.read(0, 1) != b'X': os._exit(92)
"""
        for diagnostics in (False, True):
            with self.subTest(diagnostics=diagnostics):
                case = ProcessTests()
                case.setUp()
                self.addCleanup(case.temp.cleanup)
                output = io.StringIO()
                child = subprocess.Popen([sys.executable, '-I', '-B', '-c', child_code],
                                         env={'YTDLP_QUALIFICATION_TOKEN': case.token},
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                try:
                    self.assertTrue(select.select([child.stdout], [], [], 3)[0])
                    self.assertEqual(child.stdout.read(1), b'R')
                    case.observer.claim(child.pid)
                    first = case.sample_consumers()
                    identity = child.pid, first['live'][str(child.pid)]['start']
                    self.assertIn(identity, case.observer.known)
                    self.assertEqual(os.write(child.stdin.fileno(), b'D'), 1)
                    self.assertTrue(select.select([child.stdout], [], [], 3)[0])
                    self.assertEqual(child.stdout.read(1), b'D')
                    sample = (lambda: case.sample_consumers(admit=identity)) if diagnostics else (
                        lambda: case.observer.register(*identity))
                    with redirect_stderr(output), self.assertRaises(observer.ObservationError) as first_error:
                        sample()
                    refusal = first_error.exception
                    self.assertEqual(refusal.errno, errno.EACCES)
                    self.assertIsNone(child.poll(), 'refusal did not imply a terminated child')
                    self.assertFalse(case.observer.diagnostics_enabled)
                    self.assertFalse(case.observer.identity_diagnostics_enabled)
                    if diagnostics:
                        line, = output.getvalue().strip().splitlines()
                        self.assertTrue(case.token not in line and '/proc/' not in line,
                                        'First-refusal report contains private data')
                        self.assertLess(len(line), 1024)

                        def unique_fields(pairs):
                            fields = dict(pairs)
                            self.assertTrue(len(fields) == len(pairs), 'Duplicate first-refusal field')
                            return fields

                        report = json.loads(line, object_pairs_hook=unique_fields)
                        diagnostic = dict(schema=3, complete=True, errno=errno.EACCES, operation='environ_open',
                                          phase='attribution', source='known_identity')
                        packet = dict(complete=True, diagnostic=diagnostic,
                                      identity=dict(diagnostic, group='g1', task='t1'))
                        # Comparing JSON values preserves the distinction between true and 1.
                        self.assertTrue(json.dumps(report, sort_keys=True) ==
                                        json.dumps({'process_first_failure': packet}, sort_keys=True),
                                        'Unexpected public first-refusal report')
                    else:
                        self.assertTrue(output.getvalue() == '', 'Unexpected first-refusal output')
                    self.assertEqual(os.write(child.stdin.fileno(), b'X'), 1)
                    self.assertEqual(child.wait(timeout=3), 0)
                    with redirect_stderr(io.StringIO()) as repeated, self.assertRaises(observer.ObservationError) as last:
                        case.tearDown()
                    self.assertTrue(repeated.getvalue() == '', 'Repeated first-refusal output')
                    self.assertIs(last.exception, refusal)
                    self.assertTrue(case.root.exists())
                finally:
                    if child.poll() is None:
                        child.kill()
                    child.communicate(timeout=3)
                    case.observer.close()
                    observer.close_utilities()

    def test_individual_thread_exit_cannot_retire_its_live_sibling(self):
        # After the leader exits, each worker can be released separately. The
        # parent retains a real group pidfd and an individual thread pidfd as
        # independent witnesses; only the child's owner harvests its status.
        worker = r"""import ctypes, os, sys, threading
def work(label, fd):
    os.write(1, f'{label} {threading.get_native_id()}\n'.encode())
    if os.read(fd, 1) != b'X': os._exit(91)
    if label == 'last': os._exit(29)
for label, fd in zip(('first', 'last'), sys.argv[1:3]):
    threading.Thread(target=work, args=(label, int(fd))).start()
ctypes.CDLL(None).pthread_exit(None)
"""
        for diagnostics in (False, True):
            with self.subTest(diagnostics=diagnostics), ExitStack() as cleanup:
                gates = []
                for _ in range(2):
                    reader, writer = os.pipe()
                    cleanup.callback(os.close, reader)
                    cleanup.callback(os.close, writer)
                    gates.append((reader, writer))
                token = os.urandom(24).hex()
                target = observer.Observer(token, diagnostics=diagnostics, identity_diagnostics=diagnostics)
                process = subprocess.Popen([sys.executable, '-IB', '-c', worker,
                                            str(gates[0][0]), str(gates[1][0]), 'https://fixture.invalid/example'],
                                           pass_fds=tuple(pair[0] for pair in gates),
                                           env={'YTDLP_QUALIFICATION_TOKEN': token},
                                           stdout=subprocess.PIPE, bufsize=0)
                cleanup.callback(process.stdout.close)
                cleanup.callback(observer.close_utilities)
                cleanup.callback(target.close)

                def release():
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=3)

                cleanup.callback(release)
                tids = {}
                for _ in gates:
                    self.assertTrue(select.select([process.stdout], [], [], 3)[0])
                    label, tid = process.stdout.readline().split()
                    tids[label] = int(tid)
                self.assertEqual(set(tids), {b'first', b'last'})
                thread = os.pidfd_open(tids[b'first'], getattr(os, 'PIDFD_THREAD', os.O_EXCL))
                group = os.pidfd_open(process.pid)
                cleanup.callback(os.close, thread)
                cleanup.callback(os.close, group)
                deadline = time.monotonic() + 3
                while observer.current_process(process.pid)['state'] != 'Z':
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.005)
                target.child(process)
                sample = target.sample()
                key = process.pid, sample['live'][str(process.pid)]['start']
                self.assertIn(key, sample['url_in_argv'])
                self.assertFalse(target.register(process.pid, key[1] + 1))
                self.assertFalse(select.select([thread, group], [], [], 0)[0])
                self.assertEqual(os.write(gates[0][1], b'X'), 1)
                self.assertEqual(select.select([thread], [], [], 3)[0], [thread])
                self.assertFalse(select.select([group], [], [], 0)[0])
                self.assertIsNone(os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG))
                state = target.sample()
                self.assertIn(str(process.pid), state['live'])
                self.assertNotIn(process.pid, state['zombies'])
                self.assertIn(key, state['url_in_argv'])
                self.assertEqual(os.write(gates[1][1], b'X'), 1)
                self.assertEqual(select.select([group], [], [], 3)[0], [group])
                terminal = target.sample()
                self.assertIn(process.pid, terminal['zombies'])
                self.assertNotIn(str(process.pid), terminal['live'])
                self.assertEqual(os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT).si_status, 29)
                self.assertEqual(process.wait(timeout=3), 29)
                gone = target.sample()
                self.assertNotIn(str(process.pid), gone['live'])
                self.assertNotIn(process.pid, gone['zombies'])
                self.assertIn(key, gone['url_in_argv'])

    def test_first_descendant_refusal_is_latched_after_its_parent_exits(self):
        token = os.urandom(24).hex()
        watcher = observer.Observer(token, allow_external=False, diagnostics=True)
        external_aware = observer.Observer(token, diagnostics=True)
        child_code = """import os,ctypes
if ctypes.CDLL(None).prctl(4, 0, 0, 0, 0): os._exit(91)
os.write(1,b'R')
if os.read(0,1)!=b'X': os._exit(92)
"""
        parent_code = """import os,subprocess,sys
with subprocess.Popen([sys.executable,'-IB','-c',sys.argv[1]],env={}) as child:
    sys.exit(child.wait())
"""
        with subprocess.Popen([sys.executable, '-IB', '-c', parent_code, child_code],
                              env={'YTDLP_QUALIFICATION_TOKEN': token},
                              stdout=subprocess.PIPE, stdin=subprocess.PIPE) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 3)[0])
                self.assertEqual(process.stdout.read(1), b'R')
                self.assertFalse(watcher.known)
                worker, = map(int, Path(f'/proc/{process.pid}/task/{process.pid}/children').read_text().split())
                # The fixture asks for a marker at a designated private barrier.
                # This access remains mandatory even if that group could instead be linked by PPID.
                row = observer.current_process(worker)
                self.assertEqual(row['parent'], process.pid)
                with self.assertRaises(observer.ObservationError) as caught:
                    watcher.register(worker, row['start'])
                refusal = caught.exception
                self.assertEqual(refusal.errno, errno.EACCES)
                detail = watcher.diagnostic_failure(refusal)
                self.assertEqual((detail['complete'], detail['operation'], detail['source']),
                                 (True, 'environ_open', 'registered'))
                with self.assertRaises(observer.ObservationError) as ambiguous:
                    external_aware.register(worker, row['start'])
                self.assertEqual(ambiguous.exception.errno, errno.EACCES)
                self.assertNotIn((worker, row['start']), external_aware.known)
                process.communicate(b'X', timeout=3)
                self.assertEqual(process.returncode, 0)
                with self.assertRaises(observer.ObservationError) as second:
                    watcher.sample()
                self.assertIs(second.exception, refusal)
            finally:
                process.stdin.close()
                watcher.close()
                external_aware.close()
                observer.close_utilities()

    def test_private_child_attribution_waits_for_cat_exec(self):
        cat = shutil.which('cat', path=os.defpath)
        token = os.urandom(24).hex()
        target = observer.Observer(token)
        try:
            # The unmarked child receives the marker after the launch barrier,
            # at exec. An empty first inventory cannot satisfy the later oracle.
            script = """import os,sys
os.write(1,b'R')
token=bytearray()
while (c:=os.read(0,1)) and c!=b'\\n':
    token.extend(c)
token=token.decode('ascii')
os.execve(sys.argv[1], [sys.argv[1]], {'YTDLP_QUALIFICATION_TOKEN':token})
"""
            with subprocess.Popen([sys.executable, '-I', '-B', '-c', script, cat], env={},
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
                try:
                    self.assertTrue(select.select([child.stdout], [], [], 3)[0])
                    self.assertEqual(child.stdout.read(1), b'R')
                    self.assertFalse(target.register(child.pid, target.stat(child.pid)['start']))
                    self.assertNotIn(str(child.pid), target.sample()['live'])
                    child.stdin.write(token.encode() + b'\n')
                    child.stdin.flush()
                    child.stdin.write(b'.')
                    child.stdin.flush()
                    self.assertTrue(select.select([child.stdout], [], [], 3)[0])
                    self.assertEqual(child.stdout.read(1), b'.')
                    self.assertTrue(Path(f'/proc/{child.pid}/exe').samefile(cat))
                    identity = observer.current_process(child.pid)
                    target.claim(child.pid)
                    self.assertEqual(target.sample()['live'][str(child.pid)]['start'], identity['start'])
                    child.communicate(timeout=3)
                    self.assertEqual(child.returncode, 0)
                    self.assertNotIn(str(child.pid), target.sample()['live'])
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=3)
        finally:
            target.close()
            observer.close_utilities()


@contextmanager
def fixture_pipes(collect=None):
    """Own each pipe end immediately and release all ends before collecting the child."""
    owned = set()

    def open_pipe():
        ends = os.pipe()
        owned.update(ends)
        return ends

    def close_fd(fd):
        # Linux may release the fd even when close reports an error.
        owned.remove(fd)
        os.close(fd)

    primary = None
    try:
        yield open_pipe, close_fd
    except BaseException as error:
        primary = error
        raise
    finally:
        first = primary
        while owned:
            try:
                os.close(owned.pop())
            except BaseException as error:
                if first is None:
                    first = error
                else:
                    first.add_note('Fixture pipe cleanup also failed.')
        if collect is not None:
            try:
                collect()
            except BaseException as error:
                if first is None:
                    first = error
                else:
                    first.add_note('Fixture process collection also failed.')
        if primary is None and first is not None:
            raise first


@contextmanager
def observe_foreign_hls_process(foreign, marker):
    """Read both independent observations before rescue and preserve child failure."""
    primary = None
    try:
        yield
    except BaseException as error:
        primary = error
        raise
    finally:
        try:
            status = foreign.poll()
            process_state = 'running' if status is None else f'exited({status})'
        except OSError:
            process_state = 'unknown'
        try:
            marker.lstat()
            signal_marker = 'present'
        except FileNotFoundError:
            signal_marker = 'absent'
        except OSError:
            signal_marker = 'unknown'
        observation = f'foreign HLS process {process_state}, signal marker {signal_marker}'
        if primary is not None:
            primary.add_note(observation)
        elif process_state != 'running' or signal_marker != 'absent':
            raise AssertionError(observation)


HLS_FRAME_SOURCES = {
    os.fsencode(Path(__file__).resolve()): 'test',
    os.fsencode(PROJECT / 'tests/hls-cancellation-witness.py'): 'witness',
    os.fsencode(PROJECT / 'tests/process-observer.py'): 'observer',
    b'real-hls-capture': 'capture',
}


def hls_witness_refusal(error):
    """Project the original capture refusal without its text, argv or frame locals."""
    kind = ('timeout' if isinstance(error, subprocess.TimeoutExpired) else
            'permission' if isinstance(error, PermissionError) else
            'assertion' if isinstance(error, AssertionError) else 'other')
    number = error.errno if isinstance(error, OSError) else None
    number = number if type(number) is int and 0 < number <= 4095 else 0
    locations = []
    frame = error.__traceback__
    while frame:
        source = HLS_FRAME_SOURCES.get(os.fsencode(frame.tb_frame.f_code.co_filename))
        if source and 0 < frame.tb_lineno < 1_000_000:
            locations.append(f'{source}:{frame.tb_lineno}')
        frame = frame.tb_next
    return f'HLS witness refused {kind} errno={number} at ' + (','.join(locations[-6:]) or 'unavailable')


def hls_snapshot_diagnostic(header, line):
    """Read only the native observer's adjacent public snapshot note from the child traceback."""
    if len(line) > 256 or not line.startswith(b'{"snapshot_failure":'):
        return None
    match = re.fullmatch(rb'hls_process_observer\.ObservationError: \[Errno ([1-9][0-9]{0,3})\] '
                         rb'Incomplete process observation', header)
    if not match:
        return None
    try:
        packet = json.loads(line)
        if set(packet) != {'snapshot_failure'}:
            return None
        public = observer.copy_diagnostic(packet['snapshot_failure'])
        # The producer's compact JSON round trip also rejects duplicate or unconsumed fields.
        if (json.dumps(packet, separators=(',', ':')).encode('ascii') != line
                or public['complete'] is not True or public['errno'] != int(match[1])
                or public['operation'] in observer._REGISTERED_GROUP):
            return None
    except (ValueError, KeyError, TypeError):
        return None
    return (f"observed child snapshot errno={public['errno']} operation={public['operation']} "
            f"phase={public['phase']} source={public['source']}")


def check_isolated_hls_control(result):
    """Admit a completed positive witness and keep child diagnostics private."""
    if result.returncode == 0:
        if result.stdout != b'HLS positive control completed\n':
            raise AssertionError('isolated HLS positive control did not confirm completion')
        return

    locations = []
    refusal = None
    snapshot = None
    conflicting_snapshots = False
    previous = b''
    for line in result.stderr.splitlines():
        if not conflicting_snapshots:
            candidate = hls_snapshot_diagnostic(previous, line)
            if snapshot is not None and candidate is not None and candidate != snapshot:
                conflicting_snapshots = True
                snapshot = None
            elif candidate is not None:
                snapshot = candidate
        previous = line
        safe = re.fullmatch(
            rb'AssertionError: (HLS witness refused (?:assertion|permission|timeout|other) errno=([0-9]{1,4}) at '
            rb'(?:unavailable|(?:test|witness|observer|capture):[1-9][0-9]{0,5}'
            rb'(?:,(?:test|witness|observer|capture):[1-9][0-9]{0,5}){0,5}))', line)
        if refusal is None and safe and int(safe[2]) <= 4095:
            refusal = safe[1].decode('ascii')
        frame = re.fullmatch(rb'  File "([^"]+)", line ([1-9][0-9]{0,5}), in [\w.<>]+', line)
        if frame and frame[1] in HLS_FRAME_SOURCES:
            locations.append(f'{HLS_FRAME_SOURCES[frame[1]]}:{int(frame[2])}')
    where = ', '.join(locations[-6:]) or 'unavailable'
    detail = f', {refusal}' if refusal is not None else ''
    if snapshot is not None:
        detail += ', ' + snapshot
    raise AssertionError(f'isolated HLS positive control exited {result.returncode}, frames {where}{detail}')


class ProcessTests(unittest.TestCase):
    def setUp(self):
        if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), 'process fixture cannot enable child subreaping')
        # Only a confirmed terminal observation permits explicit cleanup.
        self.temp = tempfile.TemporaryDirectory(prefix='process-contract-', delete=False)
        try:
            self.root = Path(self.temp.name)
            self.token = os.urandom(24).hex()
            self.observer = observer.Observer(self.token)
            self.processes = []
            self.first_refusal_reported = False
            self.adoptees = set()
            self.escalation_anchor = None
        except BaseException as initial:
            # unittest skips tearDown when setUp raises. No child has been started.
            try:
                self.temp.cleanup()
            except BaseException:
                initial.add_note('Process fixture workspace cleanup also failed during setup.')
            raise

    @staticmethod
    def adopted_rows():
        rows = {}
        # Independent rescue also needs children not admitted before a refusal.
        # A non-consuming wait checks parentage before any process attributes
        # are read. Only the exact marker and start time can authorize rescue.
        for entry in Path('/proc').iterdir():
            if not entry.name.isdecimal():
                continue
            pid = int(entry.name)
            try:
                os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                continue
            row = observer.current_process(pid)
            if row is not None and row['parent'] == os.getpid():
                rows[pid] = row
        return rows

    def tearDown(self):
        # Capture the production verdict before test-only intervention.
        failures = []
        try:
            state = self.sample_consumers() if self.processes else self.observer.sample()
        except (OSError, ValueError, IndexError) as error:
            failures.append(error)
            state = {'live': {}}
        # Rescue is independent of the oracle being mutation-tested. Select
        # only this fixture's exact inherited marker, then revalidate identity.
        rescue = dict(state['live'])
        try:
            rows = self.adopted_rows()
        except (OSError, ValueError, IndexError) as error:
            failures.append(error)
            rows = {}
        for pid, row in rows.items():
            # CLI escalation can orphan short-lived helpers between samples.
            # Only collect terminal children of the authenticated outer group.
            # The anchor alone never authorizes a signal or a consuming wait.
            if self.escalation_anchor is not None:
                leader, start = self.escalation_anchor
                if row['session'] == row['group'] == leader and row['start'] >= start:
                    try:
                        ended = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                        if ended is None:
                            failures.append(observer.ObservationError(errno.EBUSY))
                        else:
                            self.adoptees.add((pid, row['start']))
                    except OSError as error:
                        failures.append(error)
            try:
                entries = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
                marked = self.observer.marker in entries and b'YTDLP_QUALIFICATION_EXTERNAL=1' not in entries
            except OSError:
                marked = False
            if marked:
                rescue[str(pid)] = row
        for pid, row in rescue.items():
            descriptor = None
            try:
                descriptor = os.pidfd_open(int(pid))
                current = observer.current_process(int(pid))
                if current and current['start'] == row['start']:
                    signal.pidfd_send_signal(descriptor, signal.SIGKILL)
            except (FileNotFoundError, ProcessLookupError):
                pass
            except (OSError, ValueError, IndexError) as error:
                failures.append(error)
            finally:
                if descriptor is not None:
                    # Linux may release the number even when close fails.
                    # Consume this ownership once; other rescues remain independent.
                    try:
                        os.close(descriptor)
                    except OSError as error:
                        failures.append(error)
        for process in self.processes:
            try:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)
            except (OSError, subprocess.TimeoutExpired) as error:
                failures.append(error)
        known = self.adoptees.union(self.observer.known)
        known.update((int(pid), row['start']) for pid, row in rescue.items())
        for close in (self.observer.close, observer.close_utilities):
            try:
                close()
            except OSError as error:
                failures.append(error)
        deadline = time.monotonic() + 2
        try:
            while time.monotonic() < deadline and self.reap_adopted(known):
                time.sleep(.02)
        except OSError as error:
            failures.append(error)
        # Revalidate every authenticated generation after rescue and owner collection.
        try:
            if self.known_remain(known):
                raise observer.ObservationError(errno.EBUSY)
        except (OSError, ValueError, IndexError) as error:
            failures.append(error)
        finally:
            try:
                observer.close_utilities()
            except OSError as error:
                failures.append(error)
        if not failures:
            self.temp.cleanup()
        if failures:
            # Preserve the native primary exception, without chaining private
            # secondary messages. Keep secondary metadata available to assertions
            # without rendering it in unittest's ordinary traceback.
            secondary = []
            for error in failures[1:9]:
                category = ('OSError' if isinstance(error, OSError) else
                            'ValueError' if isinstance(error, ValueError) else
                            'IndexError' if isinstance(error, IndexError) else
                            'TimeoutExpired')
                number = error.errno if isinstance(error, OSError) else None
                secondary.append((category, number if type(number) is int and 0 <= number <= 4095 else None))
            failures[0].teardown_secondary_errors = tuple(secondary)
            failures[0].teardown_secondary_overflow = max(0, len(failures) - 9)
            raise failures[0]

    @staticmethod
    def known_remain(known):
        for pid, start in known:
            row = observer.current_process(pid)
            if row is not None and row['start'] == start and not observer.threads_are_quiescent(pid, row):
                return True
        return False

    def sample_consumers(self, watcher=None, *, admit=None):
        """Report the first refusal of a real fixture without repeating an observation."""
        if watcher is None:
            watcher = self.observer
        if self.first_refusal_reported or watcher.error is not None:
            return watcher.sample()
        previous = watcher.diagnostics_enabled, watcher.identity_diagnostics_enabled
        watcher.diagnostics_enabled = watcher.identity_diagnostics_enabled = True
        try:
            if admit is not None:
                self.assertTrue(watcher.register(*admit), 'announced consumer did not authenticate')
            return watcher.sample()
        except Exception as error:
            self.first_refusal_reported = True
            try:
                report_first_failure(watcher, error)
            except BaseException:
                # The reporting path must never replace the observer's first refusal.
                pass
            raise
        finally:
            watcher.diagnostics_enabled, watcher.identity_diagnostics_enabled = previous

    def launch(self, argv):
        p = subprocess.Popen(argv, env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.processes.append(p)
        self.observer.child(p)
        return p

    def test_mock_rescue_requires_token_and_current_start_identity(self):
        source = (PROJECT / 'tests/lib/mock-common.sh').read_text(encoding='utf-8')
        function = re.search(r'^signal_test_processes\(\) \{\n.*?^\}\n', source, re.M | re.S).group()
        marker_root = self.root / os.fsdecode(b'mock-\xff')
        marker_root.mkdir(mode=0o700)
        marker = str(marker_root)
        process = subprocess.Popen(['sleep', '30'],
                                   env=dict(os.environ, YTDLP_ARIA2_MOCK_PROCESS_TOKEN=marker))
        self.processes.append(process)
        start = observer.process_row(Path(f'/proc/{process.pid}/stat'))['start']
        script = function + '''
PROJECT_DIR=$1
TEST_PROCESS_IDENTITIES=("$2:$3")
signal_test_processes TERM
'''

        def attempt(project, token, identity):
            return subprocess.run(['bash', '-c', script, 'mock-rescue', str(project), str(process.pid), str(identity)],
                                  env=dict(os.environ, YTDLP_ARIA2_MOCK_PROCESS_TOKEN=token),
                                  capture_output=True, timeout=5)

        self.assertEqual(attempt(PROJECT, marker, start + 1).returncode, 0)
        self.assertIsNone(process.poll(), 'rescue signaled a replaced start identity')
        self.assertEqual(attempt(PROJECT, marker + '-foreign', start).returncode, 70)
        self.assertIsNone(process.poll(), 'rescue signaled a foreign token')
        fake_project = self.root / 'unreadable-rescue'
        (fake_project / 'tests').mkdir(parents=True)
        (fake_project / 'tests/process-observer.py').write_text('''import importlib.util
import errno
import os
spec = importlib.util.spec_from_file_location('real_mock_observer', os.fsdecode(REAL_HELPER))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
current_process = module.current_process
close_utilities = module.close_utilities
threads_are_quiescent = module.threads_are_quiescent
same_process = module.same_process
def token_process_is_live(pid, marker):
    expected_marker = b'YTDLP_ARIA2_MOCK_PROCESS_TOKEN=' + os.environb[b'YTDLP_ARIA2_MOCK_PROCESS_TOKEN']
    if type(pid) is not int or marker != expected_marker:
        raise AssertionError('Unexpected token-read arguments')
    with open(__file__ + '.reached', 'a', encoding='ascii') as proof:
        print(pid, file=proof)
    raise PermissionError(errno.EACCES, 'synthetic private error')
'''.replace('REAL_HELPER', repr(os.fsencode(PROJECT / 'tests/process-observer.py'))), encoding='utf-8')
        refused = attempt(fake_project, marker, start)
        self.assertEqual(refused.returncode, 70)
        public_refusal = b'FAIL: mock rescue could not authenticate every live identity.\n'
        self.assertTrue(not refused.stdout and refused.stderr == public_refusal,
                        'Unexpected output from the refused mock token read')
        reached = fake_project / 'tests/process-observer.py.reached'
        self.assertTrue(reached.is_file(), 'mock rescue did not reach the injected token read')
        self.assertEqual(reached.read_text(encoding='ascii'), f'{process.pid}\n')
        self.assertIsNone(process.poll(), 'rescue converted unknown ownership into signal authority')
        missing = self.root / 'missing-build-helper'
        (missing / 'tests').mkdir(parents=True)
        shutil.copyfile(PROJECT / 'tests/process-observer.py', missing / 'tests/process-observer.py')
        with self.subTest(operation='signal with unavailable observer'):
            rejected = attempt(missing, marker, start)
            self.assertEqual(rejected.returncode, 70)
            self.assertEqual(rejected.stdout, b'')
            self.assertIn(b'mock rescue could not authenticate', rejected.stderr)
            self.assertIsNone(process.poll())
        waiting = ['bash', '-c', 'source "$1/tests/lib/assert.sh"; source "$1/tests/lib/mock-common.sh"; '
                   'PROJECT_DIR=$2; wait_for_mock_process_to_stop "$3" "$4" 2 probe',
                   'mock-wait', str(PROJECT)]
        diagnostic = b'FAIL: probe: process observation is incomplete\n'
        pid = str(process.pid)
        arabic_pid = ''.join(chr(0x660 + int(digit)) for digit in pid).encode('utf-8')
        for project, operand, generation, code in (
                (missing, pid, start, 1), (PROJECT, pid, start + 1, 0), (PROJECT, '0' + pid, start + 1, 1),
                (PROJECT, '+' + pid, start + 1, 1), (PROJECT, ' ' + pid + ' ', start + 1, 1),
                (PROJECT, arabic_pid, start + 1, 1)):
            with self.subTest(operation='wait', project=project.name, operand=operand):
                result = subprocess.run([*waiting, str(project), operand, str(generation)], capture_output=True, timeout=5)
                self.assertEqual(result.returncode, code)
                self.assertEqual(result.stdout, b'')
                self.assertEqual(result.stderr, diagnostic if code else b'')
                self.assertIsNone(process.poll())
        self.assertEqual(attempt(PROJECT, marker, start).returncode, 0)
        self.assertEqual(process.wait(timeout=3), -signal.SIGTERM)

    def test_mock_wait_and_signal_include_utility_shutdown_in_their_verdict(self):
        fixture = self.root / 'checked-shutdown'
        (fixture / 'tests').mkdir(parents=True)
        (fixture / 'tests/process-observer.py').write_text("""import atexit
import errno
import os

active = False

def record(event):
    with open(os.environ['MOCK_UTILITY_RECEIPT'], 'a', encoding='ascii') as proof:
        print(event, file=proof)

def current_process(pid):
    global active
    active = True
    if type(pid) is not int:
        record('invalid PID type')
        raise ValueError('expected an integer PID')
    record(f'stat {pid}')
    if os.environ['MOCK_UTILITY_FAILURE'] in ('query', 'both'):
        raise PermissionError(errno.EACCES, 'private synthetic query')
    return None

def close_utilities():
    global active
    if active:
        active = False
        record('close')
        if os.environ['MOCK_UTILITY_FAILURE'] in ('close', 'both'):
            raise OSError(errno.ENOSPC, 'private synthetic shutdown')

atexit.register(close_utilities)
""", encoding='utf-8')
        process = subprocess.Popen(['sleep', '30'])
        self.processes.append(process)
        script = """source "$1/tests/lib/assert.sh" || exit 5
source "$1/tests/lib/mock-common.sh" || exit 5
PROJECT_DIR=$2
if [[ $3 == signal ]]; then
    TEST_PROCESS_IDENTITIES=("$4:1")
    signal_test_processes TERM
else
    wait_for_mock_process_to_stop "$4" 1 2 probe
fi
"""
        authentication = b'FAIL: mock rescue could not authenticate every live identity.\n'
        unknown = b'FAIL: probe: process observation is incomplete\n'
        for route in ('wait', 'signal'):
            for fault in ('clean', 'query', 'close', 'both'):
                with self.subTest(route=route, fault=fault):
                    receipt = self.root / f'{route}-{fault}.calls'
                    environment = dict(os.environ, YTDLP_ARIA2_MOCK_PROCESS_TOKEN=self.token,
                                       MOCK_UTILITY_RECEIPT=str(receipt), MOCK_UTILITY_FAILURE=fault)
                    run = subprocess.run(['bash', '-c', script, 'test', str(PROJECT), str(fixture), route,
                                          str(process.pid)], env=environment, capture_output=True, timeout=5)
                    self.assertEqual(receipt.read_text(encoding='ascii'), f'stat {process.pid}\nclose\n')
                    self.assertIsNone(process.poll())
                    self.assertEqual(run.returncode, 0 if fault == 'clean' else 1 if route == 'wait' else 70)
                    self.assertEqual(run.stdout, b'')
                    notices = authentication if route == 'signal' and fault in ('query', 'both') else b''
                    if fault == 'close':
                        notices += b'FAIL: mock process observer shutdown failed.\n'
                    if fault == 'both':
                        notices += b'FAIL: mock process observer shutdown also failed.\n'
                    if route == 'wait' and fault != 'clean':
                        notices += unknown
                    self.assertEqual(run.stderr, notices)

    def wait_file(self, name, process, *, timeout=5, remember_ready=False):
        path = self.root / name
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            # Check the marker after poll so publication just before exit wins.
            status = process.poll()
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                data = b''
            if data:
                # timeout.stat may contain a non-UTF-8 kernel task name.
                value = data.decode('utf-8', 'surrogateescape')
                if name == 'ready' and getattr(self, 'consumer_reports_pid', False):
                    if remember_ready:
                        # Collection of an adopted child still requires a matching
                        # generation and a non-consuming wait. This grants no signal.
                        self.remember_adoptee(int(value))
                    self.observer.claim(int(value))
                return value
            if status is not None:
                # Descendants can still hold the pipes. Leave private output to teardown.
                self.fail(f'fixture exited before {name} (status {status})')
            time.sleep(.01)
        self.fail(f'fixture did not publish {name}')

    def remember_adoptee(self, pid):
        """Record a private barrier's blocked child for owner collection after the verdict."""
        row = observer.process_row(Path(f'/proc/{pid}/stat'))
        self.adoptees.add((pid, row['start']))
        return pid

    def reap_adopted(self, known):
        """Consume only this fixture's waitable adopted generations; preserve Popen statuses."""
        managed = {p.pid for p in self.processes}
        pending = False
        for pid, start in known:
            if pid in managed:
                continue
            try:
                ended = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                continue
            if ended is None:
                pending = True
                continue
            # WNOWAIT preserves the waitable child. Check its generation before
            # consuming the status through the bound pidfd.
            descriptor = os.pidfd_open(pid)
            try:
                row = observer.process_row(Path(f'/proc/{pid}/stat'))
                if row['start'] == start and row['parent'] == os.getpid():
                    os.waitid(os.P_PIDFD, descriptor, os.WEXITED | os.WNOHANG)
            finally:
                os.close(descriptor)
        return pending

    def finish(self, process, timeout=8):
        deadline = time.monotonic() + timeout
        while process.poll() is None and time.monotonic() < deadline:
            self.reap_adopted(self.observer.known)
            time.sleep(.02)
        return process.communicate(timeout=max(.1, deadline - time.monotonic()))

    def child(self, *, resistant=False, slow=False, new_group=False):
        self.consumer_reports_pid = True
        script = self.root / 'consumer.py'
        script.write_text('''import os, signal, time
from pathlib import Path
root = Path(__file__).parent
''' + ('os.setpgid(0, 0)\n' if new_group else '') + '''
fd = os.open(root / 'resource', os.O_RDWR | os.O_CREAT, 0o600)
def stop(number, frame):
    if (root / 'term').exists():
        return
    (root / 'term').write_text(str(time.monotonic_ns()))
''' + ('''    time.sleep(.4)
    if not (root / 'resource').exists():
        (root / 'early-cleanup').write_text('resource missing while consumer alive')
    (root / 'last-access').write_text(str(time.monotonic_ns()))
    raise SystemExit(0)
''' if slow else ('' if resistant else '    raise SystemExit(0)\n')) + '''signal.signal(signal.SIGTERM, stop)
pending = root / '.ready.tmp'
pending.write_text(str(os.getpid()), encoding='ascii')
pending.replace(root / 'ready')
while True:
    time.sleep(.02)
''')
        return script

    @staticmethod
    def supervisor_module():
        return load_module('process_supervisor', SOURCE_DIR / 'private-process-supervisor.py')

    def thread_fixture(self):
        script = self.root / 'thread-consumer.py'
        script.write_text(r'''import ctypes, os, signal, sys, threading, time
from pathlib import Path
root = Path(sys.argv[1])
release = int(sys.argv[2])
if sys.argv[3] == 'orphan' and os.fork():
    os._exit(23)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
def worker():
    deadline = time.monotonic() + 3
    while Path('/proc/self/stat').read_text().rsplit(') ', 1)[1].split()[0] != 'Z':
        if time.monotonic() >= deadline: os._exit(90)
        time.sleep(.001)
    fd = os.open(root / 'thread-resource', os.O_WRONLY | os.O_CREAT, 0o600)
    ready = root / '.thread-ready.tmp'
    ready.write_text(str(os.getpid()))
    ready.replace(root / 'thread-ready')
    # The owner sends a byte or closes its only writer, including on failure.
    os.read(release, 1)
    os.write(fd, b'access after barrier')
    os.close(fd)
    (root / 'thread-last-access').write_text(str(time.monotonic_ns()))
    os._exit(0)
threading.Thread(target=worker).start()
ctypes.CDLL(None).pthread_exit(None)
''')
        return script

    def test_thread_readiness_is_published_after_complete_write(self):
        script = self.thread_fixture()
        source = script.read_text()
        publication = """    ready = root / '.thread-ready.tmp'
    ready.write_text(str(os.getpid()))
    ready.replace(root / 'thread-ready')
"""
        self.assertEqual(source.count(publication), 1)
        premature = self.root / 'premature-thread-readiness.py'
        premature.write_text(source.replace(
            publication, "    (root / 'thread-ready').write_text(str(os.getpid()))\n"))
        driver = self.root / 'thread-readiness-driver.py'
        driver.write_text(r'''import os, runpy, select, sys
from pathlib import Path
script, directory, release, opened, proceed = sys.argv[1:]
root = Path(directory)
opened, proceed = int(opened), int(proceed)
real_open = Path.open
def gated_open(path, mode='r', *args, **kwargs):
    stream = real_open(path, mode, *args, **kwargs)
    if (mode == 'w' and path.parent == root
            and path.name in ('.thread-ready.tmp', 'thread-ready')):
        os.write(opened, b'O')
        os.close(opened)
        if not select.select([proceed], [], [], 3)[0]: os._exit(91)
        if os.read(proceed, 1) != b'W': os._exit(92)
        os.close(proceed)
    return stream
Path.open = gated_open
sys.argv = [script, directory, release, 'direct']
runpy.run_path(script, run_name='__main__')
''')
        for mutant in (False, True):
            with self.subTest(premature_publication=mutant):
                case = self.root / ('premature-ready' if mutant else 'complete-ready')
                case.mkdir()
                with fixture_pipes() as (open_pipe, close_fd):
                    opened_read, opened_write = open_pipe()
                    proceed_read, proceed_write = open_pipe()
                    release_read, release_write = open_pipe()
                    process = subprocess.Popen(
                        [sys.executable, '-I', '-B', str(driver),
                         str(premature if mutant else script), str(case),
                         str(release_read), str(opened_write), str(proceed_read)],
                        pass_fds=(release_read, opened_write, proceed_read),
                        start_new_session=True,
                        env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    self.processes.append(process)
                    for descriptor in (opened_write, proceed_read, release_read):
                        close_fd(descriptor)
                    self.assertTrue(select.select([opened_read], [], [], 3)[0],
                                    'readiness writer did not open its file')
                    self.assertEqual(os.read(opened_read, 1), b'O')
                    opened_path = case / ('thread-ready' if mutant else '.thread-ready.tmp')
                    self.assertEqual(opened_path.stat().st_size, 0)

                    def assert_unpublished():
                        self.assertFalse((case / 'thread-ready').exists(),
                                         'thread readiness published before complete write')

                    # The real open has created an empty file, but write_text has
                    # not received its stream. Judge publication before release.
                    if mutant:
                        with self.assertRaisesRegex(
                                self.failureException, 'published before complete write'):
                            assert_unpublished()
                    else:
                        assert_unpublished()
                    self.assertFalse((case / 'thread-last-access').exists())
                    os.write(proceed_write, b'W')
                    self.assertEqual(int(self.wait_file(f'{case.name}/thread-ready', process)),
                                     process.pid)
                    os.write(release_write, b'R')
                    out, err = process.communicate(timeout=3)
                    self.assertEqual(process.returncode, 0, (out, err))

    def thread_supervisor_commands(self):
        """Select the real clock for normal exits and the same expiry gate for both timed helpers."""
        supervisor = SOURCE_DIR / 'private-process-supervisor.py'
        premature = self.root / 'premature-supervisor.py'
        source = supervisor.read_text()
        self.assertEqual(source.count('            delivery = signal.SIGKILL\n'), 1)
        # Exit the helper itself. Returning from the delivery method
        # would leave the supervisor polling the still-live consumer.
        premature.write_text(source.replace('            delivery = signal.SIGKILL\n',
                                             '            raise SystemExit(137)\n'))
        # Keep polling during startup. Closing the only writer starts the
        # expiry clock, even if the observer fails or exits unexpectedly.
        launcher = self.root / 'timed-thread.py'
        launcher.write_text(r'''import importlib.util, os, select, sys, time
from types import SimpleNamespace
gate = select.poll()
gate.register(sys.stdin, select.POLLHUP)
os.set_inheritable(sys.stdin.fileno(), False)
sys.argv = sys.argv[1:]
spec = importlib.util.spec_from_file_location('timed', sys.argv[0])
timed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timed)
def elapsed():
    if not gate.poll(0):
        return 0.0
    start = time.monotonic()
    timed.time.monotonic = lambda: time.monotonic() - start
    return 0.0
timed.time = SimpleNamespace(monotonic=elapsed, sleep=time.sleep)
sys.exit(timed.main())
''')
        return {
            (False, False): [str(supervisor)],
            (True, False): [str(launcher), str(supervisor)],
            (True, True): [str(launcher), str(premature)],
        }

    def test_timed_supervisor_retains_zombie_leader_live_thread(self):
        module = self.supervisor_module()
        script = self.thread_fixture()
        commands = self.thread_supervisor_commands()
        cases = ((False, False, False), (True, False, False),
                 (False, True, False), (True, True, False), (False, True, True))
        for orphan, expire, mutant in cases:
            with self.subTest(orphan=orphan, expire=expire, premature_return=mutant), \
                    fixture_pipes() as (open_pipe, close_fd):
                for name in ('thread-ready', 'thread-last-access'):
                    (self.root / name).unlink(missing_ok=True)
                read_end, write_end = open_pipe()
                gate_read, gate_write = open_pipe() if expire else (None, None)
                process = subprocess.Popen(
                    [sys.executable, '-I', '-B', *commands[expire, mutant],
                     '--timeout', '.3' if expire else '5', '--grace', '.1', '--',
                     sys.executable, '-I', '-B', str(script), str(self.root),
                     str(read_end), 'orphan' if orphan else 'direct'],
                    stdin=gate_read, pass_fds=(read_end,), start_new_session=True,
                    env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.processes.append(process)
                close_fd(read_end)
                descriptor = None
                primary = None
                try:
                    consumer = int(self.wait_file('thread-ready', process))
                    fields = Path(f'/proc/{consumer}/stat').read_text().rsplit(') ', 1)[1].split()
                    descriptor = os.pidfd_open(consumer)
                    current = Path(f'/proc/{consumer}/stat').read_text().rsplit(') ', 1)[1].split()
                    self.assertEqual((current[19], current[3]), (fields[19], fields[3]))
                    self.assertEqual(fields[0], 'Z')
                    readiness = select.poll()
                    readiness.register(descriptor, select.POLLIN)
                    self.assertEqual(readiness.poll(0), [], 'consumer stopped before its barrier')
                    self.assertTrue(module.session_alive(int(fields[3])))
                    time.sleep(.08)
                    self.assertIsNone(process.poll(), 'returned while sibling thread still owned its FD')
                    self.assertFalse((self.root / 'thread-last-access').exists())
                    if expire:
                        close_fd(gate_write)
                    else:
                        os.write(write_end, b'R')
                    # Wait for the helper alone. communicate() first could hide
                    # an early return by waiting for its consumer's pipe EOF.
                    result = process.wait(timeout=5)
                    stop_events = readiness.poll(0)

                    def assert_stopped():
                        self.assertEqual(len(stop_events), 1,
                                         'supervisor returned while its consumer remained live')
                        fd, mask = stop_events[0]
                        self.assertEqual(fd, descriptor)
                        self.assertTrue(mask & select.POLLIN, stop_events)
                        self.assertFalse(mask & (select.POLLERR | select.POLLNVAL), stop_events)

                    if mutant:
                        # The negative verdict precedes rescue and draining the
                        # inherited pipe. No fixture reaping proves program exit.
                        with self.assertRaisesRegex(self.failureException, 'consumer remained live'):
                            assert_stopped()
                        self.assertFalse((self.root / 'thread-last-access').exists())
                        signal.pidfd_send_signal(descriptor, signal.SIGKILL)
                        os.waitpid(consumer, 0)
                    else:
                        assert_stopped()
                    out, err = process.communicate(timeout=5)
                    self.assertEqual(result, 137 if expire else (23 if orphan else 0), (out, err))
                    self.assertEqual((self.root / 'thread-last-access').exists(), not expire)
                except BaseException as error:
                    primary = error
                    raise
                finally:
                    if descriptor is not None:
                        try:
                            os.close(descriptor)
                        except BaseException:
                            if primary is None:
                                raise
                            primary.add_note('Fixture observation descriptor cleanup also failed.')

    def test_stale_foreign_proc_stat_remains_unknown_after_exit(self):
        module = self.supervisor_module()
        process = self.launch([sys.executable, '-I', '-B', '-c',
                               'import time; time.sleep(3)'])
        path = Path(f'/proc/{process.pid}/stat')
        # Opening before exit and reading after reap produces a real kernel
        # ESRCH, distinct from FileNotFoundError at open. No target-SID consumer
        # is involved; the conservative predicate still must report unknown.
        with path.open() as held:
            process.terminate()
            process.wait(timeout=3)
            with self.assertRaises(ProcessLookupError):
                held.read()
            with mock.patch.object(module, 'process_paths', return_value=[path]), \
                    mock.patch.object(Path, 'read_text', side_effect=lambda **kwargs: held.read()):
                self.assertTrue(module.session_alive(-1))

    def test_finish_reaps_only_revalidated_known_children(self):
        gates = set()

        def close_gates(primary=None):
            first = primary
            while gates:
                try:
                    os.close(gates.pop())
                except OSError as error:
                    if first is None:
                        first = error
                    else:
                        first.add_note(f'Orphan fixture pipe close failed: errno={error.errno}')
            if primary is None and first is not None:
                raise first

        def orphan(marked):
            read_end, write_end = os.pipe()
            gates.update((read_end, write_end))
            environment = dict(os.environ)
            environment.pop('YTDLP_QUALIFICATION_TOKEN', None)
            if marked:
                environment['YTDLP_QUALIFICATION_TOKEN'] = self.token
            launcher = subprocess.Popen(
                [sys.executable, '-I', '-B', '-c', '''import os,sys
child = os.fork()
if child:
    print(child, flush=True)
    os._exit(23)
os.read(int(sys.argv[1]), 1)
os._exit(7)
''', str(read_end)], pass_fds=(read_end,), start_new_session=True,
                env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.processes.append(launcher)
            gates.remove(read_end)
            os.close(read_end)
            self.assertTrue(select.select([launcher.stdout], [], [], 3)[0])
            pid = int(launcher.stdout.readline())
            self.assertEqual(launcher.wait(timeout=3), 23)
            return pid

        try:
            known = orphan(True)
            unrelated = orphan(False)
            self.observer.claim(known)
            sample = self.sample_consumers()
            self.assertIn(str(known), sample['live'])
            self.assertNotIn(str(unrelated), sample['live'])
            unrelated_row = observer.process_row(Path(f'/proc/{unrelated}/stat'))
            # A numeric PID in the registry is insufficient: this deliberately
            # stale identity must not grant permission to harvest its status.
            self.observer.known.add((unrelated, unrelated_row['start'] + 1))
            close_gates()
            for pid in (known, unrelated):
                deadline = time.monotonic() + 3
                while os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                    self.assertLess(time.monotonic(), deadline, 'orphan failed to exit')
                    time.sleep(.005)

            managed = self.launch([sys.executable, '-I', '-B', '-c', 'raise SystemExit(31)'])
            managed_row = observer.process_row(Path(f'/proc/{managed.pid}/stat'))
            self.observer.known.add((managed.pid, managed_row['start']))
            deadline = time.monotonic() + 3
            while os.waitid(os.P_PID, managed.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                self.assertLess(time.monotonic(), deadline, 'managed child failed to exit')
                time.sleep(.005)
            waiter = self.launch([sys.executable, '-I', '-B', '-c', '''import sys,time
from pathlib import Path
deadline = time.monotonic() + 3
while Path('/proc/' + sys.argv[1]).exists():
    if time.monotonic() >= deadline: sys.exit(91)
    time.sleep(.005)
''', str(known)])
            real_row = observer.process_row

            def denied_known(path):
                if path == Path(f'/proc/{known}/stat'):
                    raise PermissionError('known child stat denied')
                return real_row(path)

            with mock.patch.object(observer, 'process_row', new=denied_known):
                with self.assertRaisesRegex(PermissionError, 'known child stat denied'):
                    self.finish(waiter)
            self.assertIsNotNone(os.waitid(os.P_PID, known, os.WEXITED | os.WNOHANG | os.WNOWAIT))
            with mock.patch.object(Path, 'iterdir', side_effect=AssertionError('thread census in finish')), \
                    mock.patch.object(observer, 'snapshot', side_effect=AssertionError('unrelated inventory in finish')):
                out, err = self.finish(waiter)
            self.assertEqual(waiter.returncode, 0, (out, err))
            self.assertEqual(managed.wait(timeout=3), 31, 'finish stole the managed Popen status')
            with self.assertRaises(ChildProcessError):
                os.waitid(os.P_PID, known, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            witness = os.waitid(os.P_PID, unrelated, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            self.assertIsNotNone(witness, 'finish stole an unrelated child status')
            self.assertEqual(witness.si_status, 7)
            # Harvest this deliberately excluded witness only after the verdict.
            self.assertEqual(os.waitpid(unrelated, 0)[1], 7 << 8)
        finally:
            close_gates(sys.exception())

    def test_observer_detects_orphan_zombie_leader_live_thread(self):
        script = self.thread_fixture()
        with fixture_pipes() as (open_pipe, close_fd):
            read_end, write_end = open_pipe()
            unmarked_environment = dict(os.environ)
            unmarked_environment.pop('YTDLP_QUALIFICATION_TOKEN', None)
            unmarked_environment.pop('YTDLP_QUALIFICATION_EXTERNAL', None)
            unrelated = subprocess.Popen(
                [sys.executable, '-I', '-B', '-c',
                 'import os,select,sys; fd=int(sys.argv[1]); select.select([fd],[],[],3); os.read(fd,1)',
                 str(read_end), 'https://unrelated.invalid/observer-witness'],
                pass_fds=(read_end,), env=unmarked_environment, start_new_session=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.processes.append(unrelated)
            process = subprocess.Popen(
                [sys.executable, '-I', '-B', str(script), str(self.root), str(read_end),
                 'orphan', 'https://fixture.invalid/thread-observer'],
                pass_fds=(read_end,), start_new_session=True,
                env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.processes.append(process)
            close_fd(read_end)
            self.assertEqual(process.wait(timeout=3), 23)
            self.assertFalse(Path(f'/proc/{process.pid}').exists())
            deadline = time.monotonic() + 2
            while not (self.root / 'thread-ready').exists():
                self.assertLess(time.monotonic(), deadline, 'thread readiness missing')
                time.sleep(.005)
            consumer = int((self.root / 'thread-ready').read_text())
            row = observer.process_row(Path(f'/proc/{consumer}/stat'))
            self.assertEqual(row['state'], 'Z')
            states = [observer.process_row(task / 'stat')['state']
                      for task in Path(f'/proc/{consumer}/task').iterdir()]
            self.assertTrue(any(state not in ('Z', 'X') for state in states))
            self.assertIsNone(os.waitid(os.P_PID, consumer, os.WEXITED | os.WNOHANG | os.WNOWAIT))

            def verdict(sample):
                self.assertIn(str(consumer), sample['live'], 'observer lost a live sibling thread')
                self.assertNotIn(consumer, sample['zombies'])
                self.assertIn((consumer, row['start']), sample['url_in_argv'])
                self.assertNotIn(str(unrelated.pid), sample['live'])
                self.assertFalse(any(pid == unrelated.pid for pid, _ in sample['url_in_argv']))
                self.assertIsNone(unrelated.poll(), 'observer changed an unrelated same-user process')
                self.assertFalse((self.root / 'thread-last-access').exists(), 'fixture barrier already released')

            # The private barrier names the orphan. The live thread authenticates its marker.
            fresh = observer.Observer(self.token)
            self.addCleanup(fresh.close)
            fresh.claim(consumer)
            self.observer.claim(consumer)
            verdict(self.sample_consumers(fresh))
            self.assertTrue(observer.token_process_is_live(consumer, fresh.marker),
                            'runner oracle lost a live thread behind a zombie leader')
            verdict(self.sample_consumers(fresh))
            # All positive/negative verdicts precede release and test harvesting.
            close_fd(write_end)
            deadline = time.monotonic() + 2
            while os.waitid(os.P_PID, consumer, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                self.assertLess(time.monotonic(), deadline, 'consumer failed to exit after release')
                time.sleep(.005)
            stopped = self.sample_consumers(fresh)
            self.assertNotIn(str(consumer), stopped['live'])
            self.assertIn(consumer, stopped['zombies'])
            self.assertFalse(observer.token_process_is_live(consumer, fresh.marker))
            self.assertTrue((self.root / 'thread-last-access').exists())
            self.assertEqual(os.waitpid(consumer, 0)[1], 0)
            fresh.close()
            unrelated.communicate(timeout=3)
            process.communicate(timeout=3)
            self.assertEqual(unrelated.returncode, 0)

    def test_observer_procfs_denial_rejects_stale_success_in_zenity_harness(self):
        (self.root / 'processes-current.json').write_text(json.dumps({'live': {}, 'url_in_argv': []}))
        child = self.launch(['sleep', '30'])
        (self.root / 'session.pid').write_text(str(child.pid))
        wrapper = self.root / 'denied-observer.py'
        wrapper.write_text('''import importlib.util, sys
from unittest import mock
source = sys.argv.pop(1)
spec = importlib.util.spec_from_file_location('controlled_observer', source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
with mock.patch.object(module.Observer, 'sample', side_effect=PermissionError('procfs root denied')):
    module.main()
''')
        harness = self.root / 'harness-functions.sh'
        harness.write_text((PROJECT / 'tests/zenity-real-session-qualification.sh').read_text().rsplit('\nmain "$@"', 1)[0])
        verdict = subprocess.run(['bash', '-c', '''source "$1"
printf '%s\\n' "${FIXTURE_TOKEN}" | "$3" -I -B "$2/denied-observer.py" "$4" "$2" "$2/stop" "$2/session.pid" "$2/viewer.pid" &
WATCHER_PID=$!
assert_no_residual_processes "$2" "$2/stop"
''', 'bash', str(harness), str(self.root), sys.executable,
                                  str(PROJECT / 'tests/process-observer.py')], env=dict(os.environ, FIXTURE_TOKEN=self.token),
                                 capture_output=True, timeout=5)
        self.assertEqual(verdict.returncode, 1, 'Zenity harness accepted an incomplete observer inventory')
        self.assertIn(b'PermissionError: procfs root denied', verdict.stderr)
        self.assertNotIn(b'surviving qualification descendants', verdict.stderr)

    def test_observer_final_sample_follows_the_stop_request(self):
        source = (PROJECT / 'tests/process-observer.py').read_text()
        before = '                stopping = args.stop.exists()\n'
        after = '                if stopping:\n                    break\n'
        self.assertEqual(source.count(before), 1)
        self.assertEqual(source.count(after), 1)
        premature = self.root / 'premature-final-observer.py'
        premature.write_text(source.replace(
            after, '                if args.stop.exists():\n                    break\n'))
        harness = self.root / 'final-observer-harness.sh'
        harness.write_text((PROJECT / 'tests/zenity-real-session-qualification.sh')
                           .read_text().rsplit('\nmain "$@"', 1)[0])
        wrapper = self.root / 'gated-final-observer.py'
        wrapper.write_text('''import importlib.util, json, os, select, sys
from pathlib import Path
source, canonical, evidence, stop, reported, proceed, case = sys.argv[1:]
reported, proceed = int(reported), int(proceed)
spec = importlib.util.spec_from_file_location('controlled_observer', source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.__file__ = canonical
real_sample = module.Observer.sample
count = 0
def gated_sample(observer):
    global count
    count += 1
    if count == 2 and case == 'denied':
        raise PermissionError('final procfs root denied')
    if count == 1 and case == 'denied':
        os.write(reported, b'A')
        if not select.select([proceed], [], [], 3)[0] or os.read(proceed, 1) != b'A':
            raise AssertionError('admitted child was not released')
    state = real_sample(observer)
    if count == 1:
        (Path(evidence) / 'held-sample.json').write_text(json.dumps(state))
        os.write(reported, b'S')
        os.close(reported)
        if not select.select([proceed], [], [], 3)[0]: os._exit(91)
        if os.read(proceed, 1) != b'P': os._exit(92)
        os.close(proceed)
    return state
module.Observer.sample = gated_sample
sys.argv = [source, evidence, stop, str(Path(evidence) / 'session.pid'), str(Path(evidence) / 'viewer.pid')]
module.main()
''')
        consumer_code = '''import os, sys
report, release = map(int, sys.argv[1:])
if os.fork(): os._exit(23)
os.setsid()
os.write(report, (str(os.getpid()) + '\\n').encode())
os.close(report)
os.read(release, 1)
os._exit(0)
'''
        for case_name, mutant in (('stopped', False), ('stopped', True),
                                  ('orphan', False), ('denied', False), ('denied', True)):
            with self.subTest(case=case_name, premature_final_sample=mutant):
                case = self.root / f'final-{case_name}-{mutant}'
                case.mkdir()
                stop = case / 'stop'
                with fixture_pipes() as (open_pipe, close_fd):
                    child_read, child_write = open_pipe()
                    release_read, release_write = open_pipe()
                    report_read, report_write = open_pipe()
                    proceed_read, proceed_write = open_pipe()
                    request_read, request_write = open_pipe()
                    consumer = subprocess.Popen(
                        [sys.executable, '-I', '-B', '-c', consumer_code,
                         str(child_write), str(release_read)],
                        pass_fds=(child_write, release_read), start_new_session=True,
                        env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    self.processes.append(consumer)
                    self.assertTrue(select.select([child_read], [], [], 3)[0],
                                    'orphan fixture did not publish its identity')
                    child = int(os.read(child_read, 100))
                    self.assertEqual(consumer.wait(timeout=3), 23)
                    (case / 'session.pid').write_text(str(child))
                    environment = dict(os.environ, FIXTURE_PYTHON=sys.executable,
                                       FIXTURE_WRAPPER=str(wrapper), FIXTURE_SOURCE=str(
                                           premature if mutant else PROJECT / 'tests/process-observer.py'),
                                       FIXTURE_TOKEN=self.token, FIXTURE_CANONICAL=str(PROJECT / 'tests/process-observer.py'),
                                       FIXTURE_EVIDENCE=str(case),
                                       FIXTURE_STOP=str(stop), FIXTURE_REPORT=str(report_write),
                                       FIXTURE_PROCEED=str(proceed_read), FIXTURE_CASE=case_name,
                                       FIXTURE_REQUEST=str(request_read))
                    verdict = subprocess.Popen(['bash', '-c', '''source "$1"
printf '%s\\n' "${FIXTURE_TOKEN}" | "${FIXTURE_PYTHON}" -I -B "${FIXTURE_WRAPPER}" "${FIXTURE_SOURCE}" \
    "${FIXTURE_CANONICAL}" "${FIXTURE_EVIDENCE}" "${FIXTURE_STOP}" \
    "${FIXTURE_REPORT}" "${FIXTURE_PROCEED}" "${FIXTURE_CASE}" &
WATCHER_PID=$!
IFS= read -r request <&"${FIXTURE_REQUEST}"
assert_no_residual_processes "${FIXTURE_EVIDENCE}" "${FIXTURE_STOP}"
''', 'bash', str(harness)], env=environment,
                                               pass_fds=(report_write, proceed_read, request_read),
                                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    self.processes.append(verdict)
                    for descriptor in (child_write, release_read, report_write,
                                       proceed_read, request_read):
                        close_fd(descriptor)
                    if case_name == 'denied':
                        self.assertTrue(select.select([report_read], [], [], 3)[0], 'observer did not admit the child')
                        self.assertEqual(os.read(report_read, 1), b'A')
                        os.write(release_write, b'R')
                        self.assertEqual(os.waitpid(child, 0)[1], 0)
                        os.write(proceed_write, b'A')
                    self.assertTrue(select.select([report_read], [], [], 3)[0],
                                    'observer did not hold its real first sample')
                    self.assertEqual(os.read(report_read, 1), b'S')
                    held = json.loads((case / 'held-sample.json').read_text())
                    if case_name == 'denied':
                        self.assertFalse(held['live'])
                    else:
                        self.assertIn(str(child), held['live'])
                    if case_name == 'stopped':
                        os.write(release_write, b'R')
                        self.assertEqual(os.waitpid(child, 0)[1], 0)
                        self.assertFalse(Path(f'/proc/{child}').exists())
                    # The real harness requests stop only after the observed
                    # child has exited/reaped, or while the orphan stays live.
                    os.write(request_write, b'stop\n')
                    deadline = time.monotonic() + 3
                    while not stop.exists():
                        self.assertLess(time.monotonic(), deadline, 'harness did not request observer stop')
                        time.sleep(.005)
                    os.write(proceed_write, b'P')
                    out, err = verdict.communicate(timeout=3)
                    final = json.loads((case / 'processes-current.json').read_text())
                    if case_name == 'orphan' or (case_name == 'stopped' and mutant):
                        # Status 65 can also come from the watcher before the residual check.
                        self.assertTrue(b'surviving qualification descendants' in err,
                                        'Residual check diagnostic was not observed')
                        self.assertTrue(final['url_in_argv'] == [],
                                        'Expected an empty URL observation for the live-process refusal')
                    if case_name == 'stopped':
                        def assert_fresh():
                            self.assertEqual(verdict.returncode, 0,
                                             'observer used a sample taken before stop')
                            self.assertFalse(final['live'])
                        if mutant:
                            with self.assertRaisesRegex(self.failureException, 'sample taken before stop'):
                                assert_fresh()
                            self.assertEqual(verdict.returncode, 65, (out, err))
                            self.assertIn(str(child), final['live'])
                        else:
                            assert_fresh()
                    elif case_name == 'orphan':
                        self.assertEqual(verdict.returncode, 65, (out, err))
                        self.assertIn(str(child), final['live'])
                        self.assertIsNone(os.waitid(os.P_PID, child, os.WEXITED | os.WNOHANG | os.WNOWAIT))
                        # The live-orphan refusal precedes release and rescue.
                        os.write(release_write, b'R')
                        self.assertEqual(os.waitpid(child, 0)[1], 0)
                    elif mutant:
                        with self.assertRaisesRegex(self.failureException, 'accepted final procfs denial'):
                            self.assertEqual(verdict.returncode, 1, 'accepted final procfs denial')
                        self.assertEqual(verdict.returncode, 0, (out, err))
                    else:
                        self.assertEqual(verdict.returncode, 1, (out, err))
                        self.assertIn(b'PermissionError: final procfs root denied', err)
                        self.assertFalse(final['live'], 'stale successful JSON was not the control')

    def shell_function(self, source, name):
        # The first unindented definition precedes any here-doc test doubles
        # and skips the nested CLI sentinel.
        opening = f'\n{name}() {{\n'
        start = source.index(opening) + 1
        return source[start:source.index('\n}\n', start) + 3]

    def test_engine_gui_detect_and_retire_zombie_main_thread(self):
        script = self.thread_fixture()
        real_iterdir, real_read = Path.iterdir, Path.read_text
        real_send = signal.pidfd_send_signal
        for filename, code in self.escalation_sources():
            guard = "        if identity() in ('Z', 'X') and process_quiescent(pid, expected_start):\n"
            self.assertEqual(code.count(guard), 1)
            mutant = code.replace(guard, "        if identity() in ('Z', 'X'):\n", 1)
            for label, source_code in (('correct', code), ('leader-only', mutant),
                                       ('foreign-esrch', code)):
                with self.subTest(target=filename, case=label), fixture_pipes() as (open_pipe, close_fd):
                    # A failed predecessor may still finish its last access
                    # after its release pipe closes. Never reuse its paths.
                    case_root = self.root / f'{filename}-{label}'
                    case_root.mkdir()
                    read_end, write_end = open_pipe()
                    process = subprocess.Popen(
                        [sys.executable, '-I', '-B', str(script), str(case_root), str(read_end), 'direct'],
                        pass_fds=(read_end,), start_new_session=True,
                        env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token,
                                 YTDLP_ARIA2_GUI_WORKER_TOKEN=self.token),
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    self.processes.append(process)
                    close_fd(read_end)
                    descriptor = foreign = None
                    deliveries = []
                    foreign_race = False
                    primary = None
                    try:
                        consumer = int(self.wait_file(
                            f'{case_root.name}/thread-ready', process))
                        fields = real_read(Path(f'/proc/{consumer}/stat')).rsplit(') ', 1)[1].split()
                        self.assertEqual(consumer, process.pid)
                        self.assertEqual(fields[0], 'Z')
                        descriptor = os.pidfd_open(consumer)
                        current = real_read(Path(f'/proc/{consumer}/stat')).rsplit(') ', 1)[1].split()
                        self.assertEqual((current[19], current[3]), (fields[19], fields[3]))
                        self.assertEqual(select.select([descriptor], [], [], 0)[0], [])
                        self.assertFalse((case_root / 'thread-last-access').exists())

                        def live_pipe():
                            live = []
                            for task in real_iterdir(Path(f'/proc/{consumer}/task')):
                                row = real_read(task / 'stat').rsplit(') ', 1)[1].split()
                                self.assertEqual(real_read(task / 'children').strip(), '',
                                                 'thread fixture unexpectedly forked')
                                if row[0] not in ('Z', 'X'):
                                    live.append(task)
                            self.assertTrue(live, 'fixture has no surviving sibling thread')
                            held = (live[0] / 'fd' / str(read_end)).stat()
                            release = os.fstat(write_end)
                            self.assertEqual((held.st_dev, held.st_ino),
                                             (release.st_dev, release.st_ino))
                            return live[0] / 'stat'

                        sibling_stat = live_pipe()
                        source = (SOURCE_DIR / filename).read_text(encoding='utf-8')
                        library = (SOURCE_DIR / 'private-process-signals.sh').read_text(encoding='utf-8')
                        name = ('download_group_has_live_member' if filename == 'download-video.sh'
                                else 'worker_group_has_live_member')
                        setup = (f'DOWNLOAD_SESSION_ID={consumer}; DOWNLOAD_WORKER_PGID={consumer}\n'
                                 if filename == 'download-video.sh' else f'WORKER_PGID={consumer}\n')
                        # A read refusal also returns zero. Limit the root inventory to this
                        # no-fork fixture and report the task that actually vetoed quiescence.
                        probe = (self.shell_function(library, 'process_threads_are_quiescent')
                                 + self.shell_function(library, 'session_is_quiescent')
                                 + self.shell_function(source, name))
                        glob = '/proc/[0-9]*"${listed_suffix}"'
                        self.assertEqual(probe.count(glob), 1)
                        probe = probe.replace(glob, f'/proc/"$BASHPID" /proc/{consumer}')
                        live_guard = '[[ ${fields[0]} == Z || ${fields[0]} == X ]] || return 1'
                        self.assertEqual(probe.count(live_guard), 1)
                        probe = probe.replace(live_guard, live_guard.replace(
                            'return 1', r'{ printf "%s\n" "$task_path"; return 1; }'))
                        result = subprocess.run(['bash', '-c', probe + '\n' + setup + name],
                                                capture_output=True, timeout=3)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertTrue(result.stdout == os.fsencode(sibling_stat) + b'\n',
                                        'Bash did not observe the live sibling that owns the pipe')

                        if label == 'foreign-esrch':
                            foreign_read, foreign_write = open_pipe()
                            foreign = subprocess.Popen(
                                [sys.executable, '-I', '-B', '-c',
                                 'import os,sys; os.read(int(sys.argv[1]),1)', str(foreign_read)],
                                pass_fds=(foreign_read,), start_new_session=True,
                                env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                            self.processes.append(foreign)
                            close_fd(foreign_read)
                            foreign_fields = real_read(Path(f'/proc/{foreign.pid}/stat')).rsplit(') ', 1)[1].split()
                            self.assertNotEqual(foreign_fields[3], fields[3])

                        def inventory(path):
                            if path != Path('/proc'):
                                return real_iterdir(path)
                            # Only the root inventory is bounded. This real
                            # fixture never forks; every task/child read remains
                            # real and must prove that the participant set is complete.
                            for task in real_iterdir(Path(f'/proc/{consumer}/task')):
                                self.assertEqual(real_read(task / 'children').strip(), '',
                                                 'fixture inventory omitted a child')
                            pids = [os.getpid(), consumer]
                            if foreign is not None:
                                pids.insert(0, foreign.pid)
                            return iter(Path(f'/proc/{pid}') for pid in pids)

                        def read(path, *args, **kwargs):
                            nonlocal foreign_race
                            if foreign is not None and path == Path(f'/proc/{foreign.pid}/stat'):
                                # A held stat fails with real ESRCH after reaping;
                                # production must retain its uncertainty veto.
                                with path.open() as held:
                                    close_fd(foreign_write)
                                    self.assertEqual(foreign.wait(timeout=3), 0)
                                    try:
                                        held.read()
                                    except ProcessLookupError as error:
                                        self.assertEqual(error.errno, 3)
                                        foreign_race = True
                                        raise
                                    self.fail('held foreign stat did not produce real ESRCH')
                            return real_read(path, *args, **kwargs)

                        def send(fd, number, *args):
                            real_send(fd, number, *args)
                            deliveries.append(number)

                        status = 0
                        with mock.patch.object(Path, 'iterdir', inventory), \
                                mock.patch.object(Path, 'read_text', read), \
                                mock.patch.object(signal, 'pidfd_send_signal', send), \
                                mock.patch.object(sys, 'argv', ['probe', str(consumer), fields[19], fields[3]]):
                            try:
                                exec(compile(source_code, filename, 'exec'), {})
                            except SystemExit as error:
                                status = error.code
                        # Observe actual kernel termination before wait/drain or
                        # release. Only a delivered KILL can need completion time;
                        # the leader-only mutant must fail immediately while its
                        # live thread still owns the barrier descriptor.
                        stopped = select.select(
                            [descriptor], [], [], 3 if signal.SIGKILL in deliveries else 0)[0]

                        def require_retired():
                            self.assertEqual(stopped, [descriptor],
                                             'retirement returned with a live zombie sibling')

                        if label == 'correct':
                            self.assertEqual(status, 0)
                            require_retired()
                            self.assertEqual(process.wait(timeout=3), -signal.SIGKILL)
                            self.assertFalse((case_root / 'thread-last-access').exists())
                        else:
                            self.assertEqual(stopped, [])
                            self.assertNotIn(signal.SIGKILL, deliveries)
                            live_pipe()
                            self.assertFalse((case_root / 'thread-last-access').exists())
                            if label == 'leader-only':
                                self.assertEqual(status, 0)
                                self.assertEqual(deliveries, [])
                                with self.assertRaisesRegex(self.failureException, 'live zombie sibling'):
                                    require_retired()
                            else:
                                self.assertEqual(status, 1)
                                self.assertTrue(foreign_race)
                                self.assertIn(signal.SIGSTOP, deliveries)
                                self.assertIn(signal.SIGCONT, deliveries)
                            # Release only after the live-FD and refusal verdicts.
                            # This marker is confined to this subcase's root.
                            close_fd(write_end)
                            self.assertEqual(process.wait(timeout=3), 0)
                            self.assertTrue((case_root / 'thread-last-access').exists())
                    except BaseException as error:
                        primary = error
                        raise
                    finally:
                        if descriptor is not None:
                            try:
                                os.close(descriptor)
                            except BaseException:
                                if primary is None:
                                    raise
                                primary.add_note('Fixture observation descriptor cleanup also failed.')

    @staticmethod
    def process_predicates(code, filename):
        # Never execute the signal or exit entry point in the test controller.
        tree = ast.parse(code, filename)
        tree.body = [node for node in tree.body if isinstance(
            node, (ast.Import, ast.ImportFrom, ast.FunctionDef))]
        namespace = {}
        exec(compile(tree, filename, 'exec'), namespace)
        return namespace

    def test_escalation_requires_complete_foreign_records(self):
        path = Path('/fixture/102/stat')
        prefix = '102 (foreign) S 1 102 102' + ' 0' * 15
        for filename, code in self.escalation_sources():
            namespace = self.process_predicates(code, filename)
            namespace['process_paths'] = lambda: [path]
            scan = namespace['other_session_members_quiescent']
            with self.subTest(target=filename), mock.patch.object(Path, 'read_text', autospec=True) as read:
                # A plausible foreign SID cannot excuse a missing start field.
                read.return_value = prefix + '\n'
                with self.assertRaises(OSError):
                    scan(101, 101)
                read.assert_called_once()
                # A complete foreign record needs no start tick comparison.
                read.reset_mock()
                read.return_value = prefix + ' invalid\n'
                self.assertIs(scan(101, 101), True)
                self.assertEqual([call.args[0] for call in read.call_args_list], [path, path])

    def test_procfs_enumeration_failure_is_unknown(self):
        module = self.supervisor_module()
        namespaces = []
        for filename, code in self.escalation_sources():
            namespace = self.process_predicates(code, filename)
            namespaces.append((filename, namespace))
        self.assertCountEqual([name for name, _ in namespaces], ('download-video.sh', 'download-video-gui.sh'))
        failures = ((PermissionError, 'denied'), (FileNotFoundError, 'missing'), (OSError, 'I/O failure'))
        for error_type, message in failures:
            with self.subTest(error=error_type.__name__):
                # The supervisor maps a scan failure to conservative presence.
                with denied_procfs_enumeration(error_type(message)) as attempted:
                    self.assertIs(module.session_alive(-1), True)
                    attempted.assert_called()
                for filename, namespace in namespaces:
                    fault = error_type(message)
                    with denied_procfs_enumeration(fault) as attempted, self.assertRaises(OSError) as refused:
                        namespace['other_session_members_quiescent'](os.getpid(), os.getsid(0))
                    attempted.assert_called()
                    # An unrelated cleanup error also receives an implicit context.
                    cause = refused.exception
                    seen = set()
                    while cause is not fault and cause is not None and id(cause) not in seen:
                        seen.add(id(cause))
                        cause = cause.__cause__
                    self.assertIs(cause, fault, filename)

    def test_error_after_stop_resumes_the_authenticated_parent(self):
        child = self.child()
        for filename, code in self.escalation_sources():
            with self.subTest(target=filename):
                (self.root / 'ready').unlink(missing_ok=True)
                (self.root / 'term').unlink(missing_ok=True)
                process = self.launch([sys.executable, '-I', '-B', str(child)])
                self.wait_file('ready', process)
                fields = Path(f'/proc/{process.pid}/stat').read_text().rsplit(') ', 1)[1].split()
                real_read = Path.read_text
                real_send = signal.pidfd_send_signal
                sent = []
                refusal = PermissionError('task observation revoked after STOP')
                deny_task = mock.Mock(side_effect=refusal)

                def read(path, *args, **kwargs):
                    if str(path).startswith(f'/proc/{process.pid}/task/'):
                        deny_task(tuple(sent))
                    return real_read(path, *args, **kwargs)

                def send(descriptor, number, *args):
                    real_send(descriptor, number, *args)
                    sent.append(number)

                with mock.patch.object(Path, 'read_text', read), \
                        mock.patch.object(signal, 'pidfd_send_signal', send), \
                        mock.patch.object(sys, 'argv', ['probe', str(process.pid), fields[19], fields[3]]):
                    with self.assertRaises(SystemExit) as result:
                        exec(compile(code, filename, 'exec'), {})
                self.assertEqual(result.exception.code, 1)
                self.assertEqual(deny_task.call_args_list, [mock.call((signal.SIGSTOP,))],
                                 'task read refusal was not reached between STOP and CONT')
                self.assertIs(result.exception.__context__, refusal)
                self.assertEqual(sent, [signal.SIGSTOP, signal.SIGCONT])
                deadline = time.monotonic() + 1
                while Path(f'/proc/{process.pid}/stat').read_text().rsplit(') ', 1)[1].split()[0] in ('T', 't'):
                    self.assertLess(time.monotonic(), deadline, 'parent was left frozen')
                    time.sleep(.005)
                self.assertIsNone(process.poll())
                self.assertTrue((self.root / 'resource').exists())
                # The production verdict precedes ordinary fixture termination.
                process.send_signal(signal.SIGTERM)
                process.communicate(timeout=3)
                self.assertEqual(process.returncode, 0)

    def test_timed_signal_handle_survives_numeric_pid_reuse(self):
        module = self.supervisor_module()
        path = Path('/proc/42001/stat')
        fields = ['S', '12', '42000', '42000'] + ['0'] * 15 + ['777']
        state = {'reads': 0, 'replacement_signaled': False}

        def read(_path, **kwargs):
            state['reads'] += 1
            return '42001 (fixture) ' + ' '.join(fields) + '\n'

        def pidfd_send(_descriptor, _number):
            # The original exited after the second read. The handle remains
            # attached to that original, rather than its numeric replacement.
            self.assertEqual(state['reads'], 2)
            raise ProcessLookupError('original task exited')

        def numeric_send(_pid, _number):
            state['replacement_signaled'] = True

        with mock.patch.object(module, 'process_paths', return_value=[path]), \
                mock.patch.object(Path, 'read_text', read), \
                mock.patch.object(os, 'pidfd_open', return_value=900001) as opened, \
                mock.patch.object(os, 'close') as close, \
                mock.patch.object(signal, 'pidfd_send_signal', side_effect=pidfd_send) as send, \
                mock.patch.object(os, 'kill', numeric_send):
            self.assertIs(module.signal_session(42000, signal.SIGKILL), False)
            opened.assert_called_once_with(42001)
            send.assert_called_once_with(900001, signal.SIGKILL)
            self.assertFalse(state['replacement_signaled'], 'signaled an unrelated recycled PID')
            close.assert_called_once_with(900001)

    def test_shutdown_pending_at_fork_and_during_delivery(self):
        module = self.supervisor_module()
        pid = 42000
        handlers = {}
        attempts = []

        def mask(how, signals):
            if how == signal.SIG_BLOCK:
                self.assertIn(signal.SIGHUP, signals)
                return set()
            self.assertEqual((how, signals), (signal.SIG_SETMASK, set()))
            fork.assert_called_once_with()
            # A HUP queued during a successful fork runs upon unblocking.
            handlers[signal.SIGHUP](signal.SIGHUP, None)

        def deliver(session, number, *, skip_leader):
            attempts.append((pause.call_count, session, number, skip_leader))
            if len(attempts) == 1:
                handlers[signal.SIGTERM](signal.SIGTERM, None)
                return accepted
            return False

        # The leader has exited but its private session is still active.
        # The second attempt is refused. It must not be retried on every
        # poll or move the original grace deadline from 2 to 2.5.
        for accepted in (True, False):
            attempts.clear()
            handlers.clear()
            with (self.subTest(accepted=accepted),
                  mock.patch.object(module, 'check_capabilities'),
                  mock.patch.object(signal, 'signal', side_effect=handlers.__setitem__),
                  mock.patch.object(signal, 'pthread_sigmask', side_effect=mask),
                  mock.patch.object(os, 'fork', return_value=pid) as fork,
                  mock.patch.object(os, 'waitid', return_value=object()),
                  mock.patch.object(os, 'waitpid', return_value=(pid, 0)) as reap,
                  mock.patch.object(time, 'monotonic', side_effect=[0, 1, 1.5, 1.75, 2]),
                  mock.patch.object(time, 'sleep') as pause,
                  mock.patch.object(module, 'session_alive', side_effect=[True] * 4 + [False]),
                  mock.patch.object(module, 'signal_session', side_effect=deliver)):
                self.assertEqual(module.supervise(['unused-command'], 10, 1), 129)
                self.assertEqual(attempts, [(0, pid, signal.SIGHUP, False),
                                            (1, pid, signal.SIGHUP, False),
                                            (3, pid, signal.SIGKILL, False)])
                reap.assert_called_once_with(pid, 0)

    def test_timeout_handoff_skips_the_leader_only_after_an_accepted_term(self):
        module = self.supervisor_module()
        leader, member = 42000, 42001
        paths = [Path(f'/proc/{pid}/stat') for pid in (leader, member)]
        fields = ['S', '12', '42000', '42000'] + ['0'] * 15 + ['777']
        starting = [*fields[:2], '7', '7', *fields[4:]]
        term, hup, kill = signal.SIGTERM, signal.SIGHUP, signal.SIGKILL
        # The first close fails after the direct request. A fresh request
        # during delivery includes the leader even if it repeats TERM.
        for case, refused, request, now, targets, delivery, status in (
                ('accepted', False, None, 1.1, [member], term, 124),
                ('refused', True, None, 1.1, [leader, member], term, 124),
                ('expired', False, None, 2, [leader, member], kill, 137),
                ('repeat', False, term, 1.1, [leader, member], term, 143),
                ('change', False, hup, 1.1, [leader, member], hup, 129)):
            handlers = {}

            def send_signal(fd, _number):
                if fd == 901:
                    if refused:
                        raise ProcessLookupError()
                    if request is not None:
                        handlers[request](request, None)

            handles = list(range(901, 902 + len(targets)))
            observations = [starting] + [fields] * (1 + 2 * len(targets))
            later = [None] * len(targets)
            with (self.subTest(case=case),
                  mock.patch.object(module, 'check_capabilities'),
                  mock.patch.object(signal, 'signal', side_effect=handlers.__setitem__),
                  mock.patch.object(signal, 'pthread_sigmask', return_value=set()),
                  mock.patch.object(os, 'fork', return_value=leader),
                  mock.patch.object(os, 'waitid', side_effect=[None, None, object()]),
                  mock.patch.object(os, 'waitpid', return_value=(leader, 0)) as reap,
                  mock.patch.object(time, 'monotonic', side_effect=[0, 1, now]),
                  mock.patch.object(time, 'sleep'),
                  mock.patch.object(module, 'session_alive', side_effect=[True, False]),
                  mock.patch.object(module, 'process_paths', return_value=paths) as scan,
                  mock.patch.object(module, 'process_stat', side_effect=observations),
                  mock.patch.object(os, 'pidfd_open', side_effect=handles) as opened,
                  mock.patch.object(os, 'close', side_effect=[OSError(), *later]) as closed,
                  mock.patch.object(signal, 'pidfd_send_signal', side_effect=send_signal) as send):
                self.assertEqual(module.supervise(['unused-command'], 1, 1), status)
                scan.assert_called_once_with()
                self.assertEqual(opened.call_args_list, [mock.call(pid) for pid in [leader, *targets]])
                expected = [mock.call(901, term)] + [mock.call(fd, delivery) for fd in handles[1:]]
                self.assertEqual(send.call_args_list, expected)
                self.assertEqual(closed.call_args_list, [mock.call(fd) for fd in handles])
                reap.assert_called_once_with(leader, 0)

    def test_timeout_distinguishes_accepted_kill_from_attempt(self):
        module = self.supervisor_module()
        member = Path('/proc/42001/stat')
        other = Path('/proc/42002/stat')
        fields = ['S', '12', '42000', '42000'] + ['0'] * 15 + ['777']
        term, kill = signal.SIGTERM, signal.SIGKILL
        # A pinned, terminated leader has a live descendant at the deadline.
        # All cases reach final quiescence. Expiry still wins if the status is lost.
        for case, retries, outcomes, closes, expected in (
                ('within grace', [], [], [], 124),
                ('cancel at reap', [], [], [], 143),
                ('lost status', [], [], [], 124),
                ('delay refused', [[member]], [None], [None], 137),
                ('no inventory', [OSError(errno.EIO, 'inventory')], [], [], 124),
                ('gone', [[member]], [ProcessLookupError()], [None], 124),
                ('sent', [[member]], [None], [None], 137),
                ('sent then gone', [[member], [member]], [None, ProcessLookupError()], [None, None], 137),
                ('late close', [[member, other]], [None, ProcessLookupError()], [OSError(), None], 137),
                ('second only', [[member, other]], [ProcessLookupError(), None], [None, None], 137),
                ('starting sent', [], [None], [OSError()], 137),
                ('starting gone', [], [ProcessLookupError()], [None], 124)):
            starting = case.startswith('starting')
            # Before setsid, signal only the pinned child. Once handed off,
            # an unavailable inventory gives no new evidence of KILL.
            if starting:
                scans = [OSError(errno.EIO, 'handoff')]
                targets = [42000, 42000]
                wait = [None, None, object(), object()]
                identity = [*fields[:2], '7', '7', *fields[4:]]
            else:
                scans = [[member], *retries]
                targets = [int(path.parent.name) for paths in scans if isinstance(paths, list) for path in paths]
                wait = [object()] * (len(scans) + 1)
                identity = fields
            self.assertEqual((len(outcomes), len(closes)), (len(targets) - 1,) * 2, case)
            handlers = {}
            handles = list(range(901, 901 + len(targets)))
            with (self.subTest(case=case),
                  mock.patch.object(module, 'check_capabilities'),
                  mock.patch.object(signal, 'signal', side_effect=handlers.__setitem__),
                  mock.patch.object(signal, 'pthread_sigmask', return_value=set()),
                  mock.patch.object(os, 'fork', return_value=42000),
                  mock.patch.object(os, 'waitid', side_effect=wait) as observe,
                  mock.patch.object(os, 'waitpid', return_value=(42000, 0)) as reap,
                  mock.patch.object(time, 'monotonic', side_effect=range(len(wait))),
                  mock.patch.object(time, 'sleep') as delay,
                  mock.patch.object(select, 'select') as fallback,
                  mock.patch.object(module, 'session_alive', side_effect=[True] * len(scans) + [False]) as alive,
                  mock.patch.object(module, 'process_paths', side_effect=scans) as inventory,
                  mock.patch.object(module, 'process_stat', return_value=identity),
                  mock.patch.object(os, 'pidfd_open', side_effect=handles) as opened,
                  mock.patch.object(os, 'close', side_effect=[None, *closes]) as closed,
                  mock.patch.object(signal, 'pidfd_send_signal', side_effect=[None, *outcomes]) as send):
                events = mock.Mock()
                events.attach_mock(alive, 'alive')
                events.attach_mock(reap, 'reap')
                if case == 'cancel at reap':
                    def cancel(pid, options):
                        handlers[term](term, None)
                        return pid, 0
                    reap.side_effect = cancel
                if case == 'lost status':
                    reap.side_effect = ChildProcessError(errno.ECHILD, 'private child detail')
                if case == 'delay refused':
                    # The child is still owned after TERM and after KILL.
                    delay.side_effect = OSError(errno.EIO, 'injected supervision delay')
                    fallback.side_effect = [OSError(errno.EINTR, 'secondary delay'), ([], [], [])]
                with redirect_stderr(io.StringIO()) as errors:
                    result = module.supervise(['unused-command'], 1, 1)
                if case == 'delay refused':
                    self.assertEqual(delay.call_args_list, [mock.call(0.02)] * 2)
                    self.assertEqual(fallback.call_args_list, [mock.call([], [], [], 0.02)] * 2)
                else:
                    fallback.assert_not_called()
                if case == 'lost status':
                    self.assertEqual(errors.getvalue(),
                                     'Error: process supervision failed. The command may have run. '
                                     f'cause=OSError errno={errno.ECHILD}\n')
                else:
                    self.assertEqual(errors.getvalue(), '')
                observation = mock.call(os.P_PID, 42000, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                self.assertEqual(observe.call_args_list, [observation] * len(wait))
                self.assertEqual(events.mock_calls, [mock.call.alive(42000)] * (len(scans) + 1)
                                 + [mock.call.reap(42000, 0)])
                self.assertEqual(inventory.call_count, len(scans))
                self.assertEqual(opened.call_args_list, [mock.call(pid) for pid in targets])
                self.assertEqual(send.call_args_list, [mock.call(901, term), *[mock.call(fd, kill) for fd in handles[1:]]])
                self.assertEqual(closed.call_args_list, [mock.call(fd) for fd in handles])
                self.assertEqual(result, expected)

    def test_idle_child_poll_is_bounded_and_skips_only_a_successful_empty_wait(self):
        module = self.supervisor_module()
        pid = 42000
        fields = ['S', '12', str(pid), str(pid)] + ['0'] * 15 + ['777']
        # At 9.994 an inventory could still see a live child at 9.9998,
        # then misclassify its 9.9999 exit using the clock at 10.0001.
        for case, second, sample, status, delay in (
                ('steady', None, 1., 0, .02),
                ('before', None, 9.994, 0, 10 - 9.994),
                ('at', None, 10., 124, .02),
                ('error', PermissionError(), 9.994, 0, .02),
                ('cancel', None, 9.994, 143, .02)):
            handlers, visits = {}, []
            times = iter((0., .1, sample, 10.0001))

            def active(session):
                self.assertEqual(session, pid)
                visits.append(observe.call_count)
                return observe.call_count < 3

            def clock():
                now = next(times)
                if case == 'cancel' and now == sample:
                    handlers[signal.SIGTERM](signal.SIGTERM, None)
                return now

            with (self.subTest(case=case),
                  mock.patch.object(module, 'check_capabilities'),
                  mock.patch.object(signal, 'signal', side_effect=handlers.__setitem__),
                  mock.patch.object(signal, 'pthread_sigmask', return_value=set()),
                  mock.patch.object(os, 'fork', return_value=pid),
                  mock.patch.object(os, 'waitid', side_effect=[None, second, object()]) as observe,
                  mock.patch.object(os, 'waitpid', return_value=(pid, 0)) as reap,
                  mock.patch.object(time, 'monotonic', side_effect=clock) as read,
                  mock.patch.object(time, 'sleep') as pause,
                  mock.patch.object(select, 'select') as fallback,
                  mock.patch.object(module, 'process_stat', return_value=fields),
                  mock.patch.object(module, 'session_alive', side_effect=active),
                  mock.patch.object(module, 'signal_session') as send,
                  mock.patch.object(module, 'signal_starting_child') as direct):
                if case == 'before':
                    pause.side_effect = [None, InterruptedError()]
                self.assertEqual(module.supervise(['unused-command'], 10, 1), status)
                self.assertEqual(visits, [1, 3] if case in ('steady', 'before') else [1, 2, 3])
                self.assertEqual(read.call_count, 4 if status else 3)
                self.assertEqual(pause.call_args_list, [mock.call(.02), mock.call(delay)])
                if case == 'before':
                    fallback.assert_called_once_with([], [], [], delay)
                else:
                    fallback.assert_not_called()
                if status:
                    send.assert_called_once_with(pid, signal.SIGTERM, skip_leader=False)
                else:
                    send.assert_not_called()
                direct.assert_not_called()
                reap.assert_called_once_with(pid, 0)

    def test_unreadable_leader_after_empty_session_defers_collection(self):
        module = self.supervisor_module()
        pid = 42000
        path = Path(f'/proc/{pid}/stat')
        fields = ['S', '12', str(pid), str(pid)] + ['0'] * 15 + ['777']
        observe = mock.call.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        for first in (None, PermissionError()):
            events = mock.Mock()
            events.waitid.side_effect = [first, object()]
            events.active.return_value = False
            # The first read confirms the SID. The second cannot prove exit.
            events.stat.side_effect = [fields, PermissionError()]
            events.waitpid.return_value = (pid, 37 << 8)
            with (self.subTest(denied=first is not None),
                  mock.patch.object(module, 'check_capabilities'),
                  mock.patch.object(signal, 'signal'),
                  mock.patch.object(signal, 'pthread_sigmask', return_value=set()),
                  mock.patch.object(os, 'fork', return_value=pid),
                  mock.patch.object(os, 'waitid', events.waitid),
                  mock.patch.object(os, 'waitpid', events.waitpid),
                  mock.patch.object(time, 'monotonic', side_effect=[0, 1]),
                  mock.patch.object(time, 'sleep', events.pause),
                  mock.patch.object(module, 'session_alive', events.active),
                  mock.patch.object(module, 'process_stat', events.stat),
                  mock.patch.object(module, 'signal_session', events.send),
                  mock.patch.object(module, 'signal_starting_child', events.direct)):
                self.assertEqual(module.supervise(['unused-command'], 10, 1), 37)
                self.assertEqual(events.mock_calls, [
                    observe, mock.call.stat(path), mock.call.active(pid), mock.call.stat(path),
                    mock.call.pause(0.02), observe, mock.call.active(pid), mock.call.waitpid(pid, 0)])

    def test_final_collection_respects_child_identity_and_cancellation(self):
        module = self.supervisor_module()
        pid = 42000
        exited = SimpleNamespace(si_pid=pid, si_code=os.CLD_EXITED, si_status=37)
        killed = SimpleNamespace(si_pid=pid, si_code=os.CLD_KILLED, si_status=signal.SIGKILL)
        dumped = SimpleNamespace(si_pid=pid, si_code=os.CLD_DUMPED, si_status=signal.SIGABRT)
        stopped = SimpleNamespace(si_pid=pid, si_code=os.CLD_STOPPED, si_status=signal.SIGSTOP)
        other = SimpleNamespace(si_pid=pid + 1, si_code=os.CLD_EXITED, si_status=0)
        for case, recovery, expected in (
                ('exit', exited, 37), ('signal', killed, 137), ('dumped', dumped, 134),
                ('wrong child', other, 69), ('stopped', stopped, 69), ('no event', None, 69),
                ('missing', None, 69), ('secondary', PermissionError(errno.EACCES, 'secondary'), 69),
                ('mask and wait', None, 69),
                ('cancel', exited, 143), ('cancel missing', None, 143)):
            handlers = {}
            missing = case in ('missing', 'cancel missing')

            def refuse(number, options):
                self.assertEqual((number, options), (pid, 0))
                if case.startswith('cancel'):
                    handlers[signal.SIGTERM](signal.SIGTERM, None)
                    handlers[signal.SIGINT](signal.SIGINT, None)
                if missing:
                    raise ChildProcessError(errno.ECHILD, 'private child detail')
                raise OSError(errno.EIO, 'private wait detail')

            with (self.subTest(case=case), mock.patch.object(module, 'check_capabilities'),
                  mock.patch.object(signal, 'signal', side_effect=handlers.__setitem__),
                  mock.patch.object(signal, 'pthread_sigmask', return_value=set()) as mask,
                  mock.patch.object(os, 'fork', return_value=pid),
                  mock.patch.object(module, 'session_alive', return_value=False) as active,
                  mock.patch.object(os, 'waitid', side_effect=[object(), recovery]) as observe,
                  mock.patch.object(os, 'waitpid', side_effect=refuse) as collect,
                  mock.patch.object(module, 'signal_session') as send,
                  redirect_stderr(io.StringIO()) as errors):
                if case == 'mask and wait':
                    mask.side_effect = [set(), PermissionError(errno.EPERM, 'private mask detail')]
                events = mock.Mock()
                events.attach_mock(observe, 'waitid')
                events.attach_mock(active, 'active')
                events.attach_mock(collect, 'waitpid')
                result = module.supervise(['unused-command'], 10, 1)
                calls = [mock.call.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT),
                         mock.call.active(pid), mock.call.waitpid(pid, 0)]
                if not missing:
                    calls.append(mock.call.waitid(os.P_PID, pid, os.WEXITED))
                self.assertEqual(events.mock_calls, calls)
                send.assert_not_called()
                self.assertEqual(result, expected)
                diagnostic = errors.getvalue()
                if case == 'mask and wait':
                    self.assertEqual(diagnostic,
                                     'Error: process supervision failed. The command may have run. '
                                     f'cause=PermissionError errno={errno.EPERM}\n')
                elif missing or expected == 69:
                    self.assertEqual(diagnostic,
                                     'Error: process supervision failed. The command may have run. '
                                     f'cause=OSError errno={errno.ECHILD if missing else errno.EIO}\n')
                    self.assertNotIn('private', diagnostic)
                    self.assertNotIn('secondary', diagnostic)
                else:
                    self.assertEqual(diagnostic, '')

    def test_capability_refusal_precedes_consumer_launch(self):
        module = self.supervisor_module()
        real_fork, real_send = os.fork, signal.pidfd_send_signal
        touch_marker = 'import sys; from pathlib import Path; Path(sys.argv[1]).touch()'
        for failure in ('api', 'open', 'send', 'continue', 'waitid', 'procfs'):
            with self.subTest(failure=failure):
                marker = self.root / f'unexpected-consumer-{failure}'
                command = [sys.executable, '-c', touch_marker, str(marker)]
                refused_signal = {'send': 0, 'continue': signal.SIGCONT}.get(failure)
                denied = PermissionError(errno.EACCES, 'injected probe refusal')
                created = []

                def fork():
                    pid = real_fork()
                    if pid:
                        created.append(pid)
                    return pid

                def send(descriptor, number):
                    if number == refused_signal:
                        raise denied
                    return real_send(descriptor, number)

                with ExitStack() as patches:
                    patches.enter_context(mock.patch.object(os, 'fork', fork))
                    patches.enter_context(mock.patch.object(signal, 'pidfd_send_signal', send))
                    report = patches.enter_context(mock.patch.object(
                        module, 'report_supervision_error', wraps=module.report_supervision_error))
                    if failure == 'procfs':
                        patches.enter_context(denied_procfs_enumeration(denied))
                    else:
                        # Keep unrelated procfs churn out of the selected refusal.
                        own = Path(f'/proc/{os.getpid()}/stat')
                        patches.enter_context(mock.patch.object(module, 'process_paths', return_value=[own]))
                    if failure == 'api':
                        patches.enter_context(mock.patch.object(os, 'pidfd_open'))
                        del os.pidfd_open
                    elif failure == 'open':
                        patches.enter_context(mock.patch.object(os, 'pidfd_open', side_effect=denied))
                    elif failure == 'waitid':
                        patches.enter_context(mock.patch.object(os, 'waitid', side_effect=denied))
                    status = module.supervise(command, 1, .1)
                self.assertEqual(status, 69)
                self.assertFalse(marker.exists())
                self.assertEqual(len(created), 0 if failure in ('api', 'procfs') else 1)
                report.assert_called_once()
                error, = report.call_args_list[0].args
                if failure == 'api':
                    self.assertIs(type(error), OSError)
                    self.assertEqual(str(error), 'required process supervision API is unavailable')
                else:
                    self.assertIs(error, denied)
                for pid in created:
                    # A numeric PID can already name an unrelated process.
                    with self.assertRaises(ChildProcessError) as collected:
                        os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    self.assertEqual(collected.exception.errno, errno.ECHILD)

    def test_capability_admission_requires_readable_process_inventory(self):
        module = self.supervisor_module()
        foreign = self.launch([sys.executable, '-I', '-B', '-c',
                               'import time; time.sleep(10)'])
        foreign_stat = Path(f'/proc/{foreign.pid}/stat')
        own_stat = Path(f'/proc/{os.getpid()}/stat')
        real_read = Path.read_text
        real_read(foreign_stat)

        for failure in ('permission', 'io', 'esrch', 'malformed', 'missing', None):
            with self.subTest(failure=failure):
                reads = []

                def read(path, *args, **kwargs):
                    if path == foreign_stat:
                        reads.append(path)
                        if failure == 'permission':
                            raise PermissionError('pre-existing foreign stat denial')
                        if failure == 'io':
                            raise OSError('pre-existing foreign stat I/O failure')
                        if failure == 'esrch':
                            raise ProcessLookupError('foreign procfs stat observation failed')
                        if failure == 'malformed':
                            return 'invalid procfs stat'
                        if failure == 'missing':
                            raise FileNotFoundError('enumerated process disappeared')
                    return real_read(path, *args, **kwargs)

                # Keep the real disposable probe and known foreign process.
                # An unrelated ambient procfs race must not mask this oracle.
                with mock.patch.object(module, 'process_paths', return_value=[own_stat, foreign_stat]), \
                        mock.patch.object(Path, 'read_text', read):
                    if failure in ('permission', 'io', 'esrch', 'malformed'):
                        with mock.patch.object(os, 'fork', side_effect=AssertionError(
                                'process launched despite unreadable pre-existing stat')):
                            self.assertEqual(module.supervise(['unused-command'], 1, .1), 69)
                    else:
                        module.check_capabilities()
                self.assertEqual(reads, [foreign_stat] * (2 if failure == 'esrch' else 1))

    def test_capability_admission_reopens_a_stale_foreign_stat_once(self):
        import errno

        module = self.supervisor_module()
        foreign = subprocess.Popen(
            [sys.executable, '-I', '-B', '-c', 'import os; os.read(0, 1)'],
            env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True)
        self.processes.append(foreign)
        foreign_stat = Path(f'/proc/{foreign.pid}/stat')
        own_stat = Path(f'/proc/{os.getpid()}/stat')
        descriptor = os.open(foreign_stat, os.O_RDONLY)
        real_read = Path.read_text
        try:
            # Retain the real stat descriptor across a synchronized normal exit
            # and reap. Reading that descriptor now produces kernel ESRCH.
            foreign.communicate(b'x', timeout=3)
            self.assertEqual(foreign.returncode, 0)
            self.assertFalse(foreign_stat.exists())
            for replacement in ('missing', 'esrch', 'permission', 'io'):
                with self.subTest(replacement=replacement):
                    errors = []

                    def read(path, *args, **kwargs):
                        if path != foreign_stat:
                            return real_read(path, *args, **kwargs)
                        try:
                            if not errors or replacement == 'esrch':
                                return os.read(descriptor, 4096).decode()
                            if replacement == 'permission':
                                raise PermissionError(errno.EACCES, 'reopened stat denied')
                            if replacement == 'io':
                                raise OSError(errno.EIO, 'reopened stat I/O failure')
                            return real_read(path, *args, **kwargs)
                        except OSError as error:
                            errors.append(error.errno)
                            raise

                    with mock.patch.object(module, 'process_paths', return_value=[own_stat, foreign_stat]), \
                            mock.patch.object(Path, 'read_text', read):
                        if replacement == 'missing':
                            module.check_capabilities()
                        else:
                            with mock.patch.object(os, 'fork', side_effect=AssertionError(
                                    'process launched after an unconfirmed stat reopen')):
                                self.assertEqual(module.supervise(['unused-command'], 1, .1), 69)
                    expected = {'missing': errno.ENOENT, 'esrch': errno.ESRCH,
                                'permission': errno.EACCES, 'io': errno.EIO}[replacement]
                    self.assertEqual(errors, [errno.ESRCH, expected])
        finally:
            os.close(descriptor)

    def test_capability_admission_confirms_reaped_stat_identity_once(self):
        import errno

        module = self.supervisor_module()
        foreign_stat = Path('/fixture/1210922/stat')
        own_stat = Path(f'/proc/{os.getpid()}/stat')
        real_read = Path.read_text
        normal = real_read(own_stat, encoding='ascii', errors='surrogateescape')
        normal = foreign_stat.parent.name + ' ' + normal.split(' ', 1)[1]
        # Captured from a real child while its parent reaped it, followed by
        # ENOENT on a fresh open. Retain the kernel bytes for deterministic
        # regression: reproducing the scheduling race is not a test premise.
        reaped = ('1210922 (python3) X 0 -1 -1 0 -1 4227148 157 0 0 0 0 0 0 0 '
                  '20 0 0 0 1625239 0 0 0 0 0 0 0 0 0 0 0 0 1 0 0 17 3 0 0 0 '
                  '0 0 0 0 0 0 0 0 0 0\n')

        def altered(source, index, value):
            prefix, tail = source.rsplit(') ', 1)
            fields = tail.split()
            fields[index] = value
            return prefix + ') ' + ' '.join(fields) + '\n'

        missing = FileNotFoundError(errno.ENOENT, 'confirmed disappearance')
        stale = ProcessLookupError(errno.ESRCH, 'stale descriptor')
        denied = PermissionError(errno.EACCES, 'stat denied')
        unreadable = OSError(errno.EIO, 'stat unreadable')
        cases = [
            ('captured-reap-missing', (reaped, missing), True),
            ('captured-reap-live', (reaped, normal), True),
            ('stale-live', (stale, normal), True),
            ('stale-missing', (stale, missing), True),
            ('normal', (normal,), True),
            ('missing', (missing,), True),
            ('persistent-reap', (reaped, reaped), False),
            ('reap-then-stale', (reaped, stale), False),
            ('stale-then-reap', (stale, reaped), False),
            ('persistent-stale', (stale, stale), False),
            ('reap-then-permission', (reaped, denied), False),
            ('reap-then-io', (reaped, unreadable), False),
            ('reap-then-malformed', (reaped, 'invalid procfs stat'), False),
            ('reap-then-invalid-sid', (reaped, altered(normal, 3, '?')), False),
            ('reap-then-invalid-start', (reaped, altered(normal, 19, '?')), False),
            ('permission', (denied,), False),
            ('io', (unreadable,), False),
            ('malformed', ('invalid procfs stat',), False),
        ]
        # State is sampled before sighand acquisition in do_task_stat. A
        # coherent sentinel in each real state grants only a confirmation.
        for state in ('R', 'S', 'D', 'T', 't', 'X', 'Z', 'P', 'I'):
            cases.append(('state-' + state, (altered(reaped, 0, state), missing), True))
        # Unrelated invalid data cannot obtain a second read even if it would
        # have appeared valid. The exact read count is part of the oracle.
        for label, index, value in (('state', 0, '?'), ('state-pair', 0, 'XS'),
                                    ('parent', 1, '1'), ('group', 2, '1'),
                                    ('session', 3, '-2'), ('start', 19, '?')):
            cases.append(('invalid-' + label, (altered(reaped, index, value),), False))

        for label, replies, admitted in cases:
            with self.subTest(case=label):
                reads = []

                def read(path, *args, **kwargs):
                    if path != foreign_stat:
                        return real_read(path, *args, **kwargs)
                    reads.append(path)
                    self.assertLessEqual(len(reads), len(replies), 'unbounded admission confirmation')
                    result = replies[len(reads) - 1]
                    if isinstance(result, BaseException):
                        raise result
                    return result

                with mock.patch.object(module, 'process_paths', return_value=[own_stat, foreign_stat]), \
                        mock.patch.object(Path, 'read_text', read):
                    if admitted:
                        module.check_capabilities()
                    else:
                        with mock.patch.object(os, 'fork', side_effect=AssertionError(
                                'process launched with an unconfirmed stat identity')):
                            self.assertEqual(module.supervise(['unused-command'], 1, .1), 69)
                self.assertEqual(len(reads), len(replies), 'admission did not confirm exactly once')

    def check_procfs_predicates(self, namespace):
        # Compare behavior across the standalone supervisor and two embedded
        # predicates without granting authority to signal any modeled process.
        own = Path(f'/proc/{os.getpid()}')
        leader = Path('/proc/42001')
        task = leader / 'task' / leader.name
        with mock.patch.object(Path, 'iterdir', return_value=[own, Path('/proc/self'), leader]):
            self.assertEqual(namespace['process_paths'](), [own / 'stat', leader / 'stat'])
        foreign = Path(f'/proc/{os.getpid() + 1}')
        with mock.patch.object(Path, 'iterdir', return_value=[Path('/proc/self'), foreign]):
            with self.assertRaisesRegex(OSError, '^incomplete process inventory$'):
                namespace['process_paths']()

        # A partial start tick can still look valid. CR alone must not become
        # a final LF through universal newline translation.
        complete = b'42001 (name) S\nworker) Z 1 101 101' + b' 0' * 15 + b' 19\n'
        with (mock.patch.object(Path, 'read_text', return_value=complete.decode('ascii')),
              mock.patch.object(Path, 'iterdir', return_value=[]) as tasks):
            self.assertIs(namespace['process_quiescent'](42001, '19'), False)
            tasks.assert_called_once_with()
        paths = [leader / 'stat', task / 'stat'] * 2
        for case, records, expected in (
                ('complete', [complete] * 4, True),
                ('short-leader', [complete[:-1]], None),
                ('wrong-leader', [complete.replace(b'42001', b'42002')], None),
                ('reused-leader', [complete.replace(b' 19\n', b' 20\n')], False),
                ('wrong-task', [complete, complete.replace(b'42001', b'42002')], None),
                ('short-task', [complete] * 3 + [complete[:-1] + b'\r'], None),
                ('changed-task', [complete] * 3 + [complete.replace(b' 19\n', b' 20\n')], False),
                ('live-task', [complete, complete.replace(b') Z ', b') S ')], False)):
            reads = []

            def read(path, *, replies=records, seen=reads, **kwargs):
                seen.append(path)
                with io.TextIOWrapper(io.BytesIO(replies[len(seen) - 1]), **kwargs) as stream:
                    return stream.read()

            with (self.subTest(case=case), mock.patch.object(Path, 'read_text', read),
                  mock.patch.object(Path, 'iterdir', return_value=[task])):
                if expected is None:
                    with self.assertRaisesRegex(OSError, '^incomplete process identity$'):
                        namespace['process_quiescent'](42001, '19')
                else:
                    self.assertIs(namespace['process_quiescent'](42001, '19'), expected)
                self.assertEqual(reads, paths[:len(records)])

        # A stable token accepted by int() can still be an invalid kernel
        # start tick. Check both the leader and a distinct sibling thread.
        sibling = leader / 'task' / '42002'
        sequence = [leader / 'stat', task / 'stat', sibling / 'stat'] * 2
        for start, other_start, count, quiet in (
                ('19', '20', 6, True), ('1_9', '20', 1, False), ('19', '2_0', 3, False)):
            template = complete.decode('ascii')
            main_row = template.replace(' 19\n', f' {start}\n')
            other_row = template.replace('42001', '42002').replace(' 19\n', f' {other_start}\n')
            with (self.subTest(start=start, other_start=other_start),
                  mock.patch.object(Path, 'iterdir', return_value=[task, sibling]),
                  mock.patch.object(Path, 'read_text', autospec=True,
                                    side_effect=[main_row, main_row, other_row] * 2) as observe):
                self.assertIs(namespace['process_quiescent'](42001, start), quiet)
                self.assertEqual([call.args[0] for call in observe.call_args_list], sequence[:count])

        # Equal start ticks must not hide a new TID. Enumeration order does not matter.
        replacement = leader / 'task' / '42003'
        for case, second, quiet in (
                ('reordered', [sibling, task], True),
                ('replaced-tid', [task, replacement], False)):
            paths = [leader / 'stat', task / 'stat', sibling / 'stat',
                     leader / 'stat', *(entry / 'stat' for entry in second)]
            rows = [complete.decode('ascii').replace('42001', path.parent.name, 1) for path in paths]
            with (self.subTest(tasks=case),
                  mock.patch.object(Path, 'iterdir', autospec=True, side_effect=[[task, sibling], second]) as scans,
                  mock.patch.object(Path, 'read_text', autospec=True, side_effect=rows) as observe):
                self.assertIs(namespace['process_quiescent'](42001, '19'), quiet)
                self.assertEqual(scans.call_args_list, [mock.call(leader / 'task')] * 2)
                self.assertEqual([call.args[0] for call in observe.call_args_list], paths)

    def test_procfs_identity_ignores_arbitrary_thread_name_bytes(self):
        # A modeled leader can use a multiline name without changing the host's
        # process inventory. Never send a real signal to a synthetic PID.
        direct = ('process_is_running', 'worker_pid_is_running', 'process_is_session_group_leader',
                  'read_session_leader_start', 'read_direct_child_start', 'process_is_direct_child_of')
        # A failed split may still assign a plausible prefix of the ticks.
        failed_split = r'''
read() {
    builtin read "$@" || exit 85
    [[ $* == '-r -a process_fields' && ${process_fields[19]} == 12345 ]] || exit 86
    process_fields[19]=123
    printf 'fault\n'
    return 1
}
'''
        monitor = r'''
process_is_running 900001
process_is_running 900002 12345
for terminal in Z X; do
    {
        printf '900003 (ui) S\nchild) %s %s 900003 900003' "$terminal" "$BASHPID"
        printf ' 0%.0s' {1..15}
        printf ' 12345\n'
    } >900003/stat
    process_is_running 900003 && exit 84
    [[ $? == 1 ]] || exit 84
    process_is_running 900003 12345 && exit 84
    [[ $? == 1 ]] || exit 84
    # Neither a foreign PID nor a bare terminal suffix confirms this worker's exit.
    valid=$(<900003/stat)
    for record in "${valid/#900003/900005}" "${valid##*) }"; do
        printf '%s\n' "$record" >900003/stat
        process_is_running 900003 || exit 78
    done
    printf '%s\n' "$valid" >900003/stat
done
printf 'alive\n'
'''
        refused_monitor = monitor + r'''
ln -s -- 900007 900007
probes=0
kill() {
    [[ $# == 3 && $1 == -0 && $2 == -- && $3 == "$candidate" ]] || exit 122
    probes=$((probes + 1))
    return 1
}
for candidate in 900001 900007 900008; do
    result=0
    process_is_running "$candidate" || result=$?
    if [[ $candidate == 900008 ]]; then
        [[ $result == 1 ]] || exit 123
    else
        [[ $result == 0 ]] || exit 124
    fi
done
[[ $probes == 3 ]] || exit 125
'''
        monitor_retry = refused_monitor + r'''
# A refused presence probe must not hide a positive change of generation.
candidate=900001
process_is_running "$candidate" 12345 || exit 94
process_is_running "$candidate" 12344 && exit 95
[[ $? == 1 && $probes == 5 ]] || exit 96
# A missing closing parenthesis must not turn the thread count into start ticks.
printf '900001 (open S 700000 900001 900001 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0 12345\n' >900001/stat
process_is_running "$candidate" 12345 || exit 97
candidate=900008
WORKER_PID=900008 LOG_FILE=progress.log
python3() {
    [[ $1 == -I && $2 == -S && $3 == -B && $4 == - && $5 == ./900008 ]] || exit 90
    printf 'attempt\n' >>attempts
    if [[ -s retry && $reader == transient ]]; then
        command python3 "$@"
        return $?
    fi
    printf '1\n'
    return 71
}
consume_log_data() { printf 'read %s\n' "$1"; }
drain_progress_log() { printf 'drained\n'; }
render_tick() { printf 'render\n'; }
sleep() {
    [[ $1 == 0.4 && ! -s retry ]] || exit 98
    printf 'tick\n' >retry
    if [[ $candidate == 900002 ]]; then
        printf '%s\n' "${record%12345}12346" >900002/stat
    fi
}
# A busy log must not turn a scheduled retry into an immediate second failure.
for sample in '' data; do
    printf '%s' "$sample" >progress.log
    for reader in transient persistent; do
        : >attempts
        : >retry
        status=0
        (monitor_worker_progress) 3<progress.log 2>diagnostic || status=$?
        [[ $(<attempts) == $'attempt\nattempt' && $(<retry) == tick ]] || exit 91
        if [[ $reader == transient ]]; then
            [[ $status == 0 && ! -s diagnostic ]] || exit 92
        else
            [[ $status == 1 && $(<diagnostic) == 'Error: unable to confirm download worker presence.' ]] || exit 93
        fi
    done
done
# Only the second poll sees the replacement. An inherited tick must not drain a live worker.
candidate=900002 WORKER_PID=900002 WORKER_START_TIME=12345
record=$(<900002/stat)
readonly expected_start=12346
: >retry
: >progress.log
monitor_worker_progress 3<progress.log
'''
        common = monitor + r'''
process_is_session_group_leader 900001 "$BASHPID" leader false
process_is_direct_child_of 900001 "$BASHPID" child false
[[ $leader == 12345 && $child == 12345 ]]
# A failed local declaration must not let an inherited S hide the
# terminal state of 900003. Its parent is the outer fixture shell.
fixture_parent=$BASHPID
(
    readonly process_state=S
    kill() { exit 125; }
    rc=0 start=old sid=old
    read_direct_child_start probe 900003 "$fixture_parent" start false sid 2>/dev/null || rc=$?
    [[ $rc == 1 && $start == old && $sid == old ]] || exit 126
    rc=0
    read_session_leader_start 900003 "$fixture_parent" start false any 2>/dev/null || rc=$?
    [[ $rc == 1 && $start == old ]] || exit 127
)
status=0
read_session_leader_start 900001 "$BASHPID" unchanged false invalid || status=$?
[[ $status == 2 && ! -v unchanged ]] || exit 123
process_is_direct_child_of 900002 "$BASHPID" child false && exit 81
# A valid suffix alone cannot establish identity for another or missing PID.
valid=$(<900001/stat)
for record in "${valid/#900001/900005}" "${valid##*) }"; do
    printf '%s\n' "$record" >900001/stat
    leader_status=0 child_status=0
    process_is_session_group_leader 900001 "$BASHPID" unchanged false || leader_status=$?
    process_is_direct_child_of 900001 "$BASHPID" partial false || child_status=$?
    [[ $leader_status == 1 && $child_status == 1 && ! -v unchanged && ! -v partial ]] || exit 124
done
printf '%s\n' "$valid" >900001/stat
# A different start time alone cannot release a mismatched PID record.
original=$(<900002/stat)
printf '%s\n' "${original/#900002/900005}" >900002/stat
process_is_running 900002 12344 || exit 122
# Even matching start ticks cannot make another PID's terminal state ours.
terminal=$(<900003/stat)
printf '%s\n' "$terminal" >900002/stat
process_is_running 900002 12345 || exit 79
printf '%s\n' "$original" >900002/stat
printf 'direct\n'
''' + failed_split + r'''
process_is_session_group_leader 900001 "$BASHPID" partial false && exit 87
process_is_direct_child_of 900001 "$BASHPID" partial false && exit 88
[[ ! -v partial ]]
unset -f read
'''
        # A truncated entry can name a different, otherwise eligible child.
        # Keep that PID's stat identical for the positive and negative controls.
        launch = r'''
mkdir -p 900005/task/900005 900006
list=900005/task/900005/children
for pid in 900005 900006; do
    {
        if [[ $pid == 900005 ]]; then
            printf '900005 (wrapper) S %s 700000 700000' "$BASHPID"
        else
            printf '900006 (worker) S 900005 900006 900006'
        fi
        printf ' 0%.0s' {1..15}
        printf ' 12345\n'
    } >"$pid/stat"
done
'''
        children = launch + r'''
mapfile() {
    if [[ $mode == error && ${*: -1} == child_pids ]]; then
        child_pids=('900006 ')
        printf 'failed\n'
        return 1
    fi
    builtin mapfile "$@"
}
for mode in missing valid mixed prefix error; do
    if [[ $mode != missing ]]; then
        printf '900002 900006' >"$list"
        [[ $mode == prefix ]] || printf ' ' >>"$list"
        # A short last PID can also spell the name of the preceding valid child.
        [[ $mode != mixed ]] || printf '900006' >>"$list"
    fi
    status=0
'''
        recovered = '1 - -\n0 900006 12345\n0 900006 12345\n1 - -\nfailed\n1 - -\n'
        # An old setsid parent and its child need independent generations.
        # Keep the child valid while replacing the wrapper during discovery.
        generation = launch + r'''
PGID_WAIT_ATTEMPTS=1
sleep() { [[ $1 == 0.1 ]] || exit 89; }
kill() {
    [[ $1 == -0 ]] || exit 90
    if [[ $3 == -900006 && $case == swapped && $fired == false ]]; then
        printf '%s\n' "$replacement" >900005/stat
        fired=true
    fi
}
wrapper=$(<900005/stat)
child=$(<900006/stat)
printf '%s\n' "${child%12345}23456" >900006/stat
mapfile() {
    builtin mapfile "$@" || exit 116
    if [[ $route == direct* && $case == swapped && $fired == false &&
        ${*: -1} == stat_record && ${FUNCNAME[1]} == read_direct_child_start &&
        ${FUNCNAME[2]-} == process_is_direct_child_of ]]; then
        [[ ${stat_record[0]} == "$wrapper"$'\n' ]] || exit 117
        printf '%s\n' "$replacement" >900005/stat
        fired=true
    fi
}
for route in children empty marker direct ${extra-}; do
    expected=900006
    expected_ticks=23456
    record=missing
    : >"$list"
    if [[ $route == direct* ]]; then
        expected=900005
        expected_ticks=12345
        wrapper=${wrapper//700000/900005}
    fi
    if [[ $route == children || $route == empty ]]; then
        # The marker exists before the worker publishes its process group.
        if [[ $route == empty ]]; then record=empty; : >"$record"; fi
        printf '900006 ' >"$list"
    elif [[ $route != direct_unpublished ]]; then
        record=marker
        printf '%s\n' "$expected" >marker
    fi
    replacement=${wrapper%12345}12346
    for case in original stale missing swapped; do
        printf '%s\n' "$wrapper" >900005/stat
        fired=false
        ticks=12345
        [[ $case != stale ]] || ticks=12344
        [[ $case != missing ]] || ticks=''
        status=0
        discover
        [[ $case != swapped || $fired == true ]] || exit 91
        if [[ $case == original ]]; then
            [[ $status == 0 && $actual == "$expected $expected_ticks" ]] || exit 92
        else
            [[ $status == "$refusal" && $actual == '- -' ]] || exit 93
        fi
        printf '%s %s\n' "$route" "$case"
    done
done
# Swap both fields after mapfile. The direct caller must receive only the
# original identity, even when no generation check follows.
printf '%s\n' "$wrapper" >900005/stat
replacement=${wrapper/ S "$BASHPID" 900005 900005/ S "$BASHPID" 700001 700001}
replacement=${replacement%12345}12346
route=direct case=swapped fired=false ticks='' sid=''

'''
        cases = ('original', 'stale', 'missing', 'swapped')
        admissions = ''.join(f'{route} {case}\n' for route in ('children', 'empty', 'marker', 'direct') for case in cases)
        # The same zombie can release its session only with a complete task inventory.
        terminal_member = r'''
mkdir -p 900003/task/900003
{
    printf '900003 (member) Z 1 700001 700000'
    printf ' 0%.0s' {1..15}
    printf ' 67890\n'
} >900003/stat
ln 900003/stat 900003/task/900003/stat
escalate_owned_process() { exit 94; }
'''
        # Only the GUI requires a successful probe before writing either output.
        refusal = r'''
unset -v seen sid
probes=0 status=0
kill() { [[ $# == 3 && $1 == -0 && $2 == -- && $3 == 900001 ]] || exit 98; ((++probes)); return 1; }
'''
        for filename, names, checks, expected_output in (
            ('src/download-video.sh', direct, refusal + r'''
process_is_direct_child_of 900001 "$BASHPID" seen false
[[ $seen == 12345 && $probes == 0 ]] || exit 99
process_is_direct_child_of 900001 "$BASHPID" seen false sid || status=$?
[[ $status == 2 && ! -v sid && $probes == 0 ]] || exit 100
''', ''),
            ('src/download-video-gui.sh', direct, refusal + r'''
process_is_direct_child_of 900001 "$BASHPID" seen false sid || status=$?
[[ $status == 1 && ! -v seen && ! -v sid && $probes == 1 ]] || exit 101
''', ''),
            ('src/download-video.sh', direct + ('recover_download_pgid', 'download_worker_is_current'), r'''
discover() {
    DOWNLOAD_WORKER_PID=900005 DOWNLOAD_WORKER_START_TIME=$ticks DOWNLOAD_PGID_FILE=$record
    DOWNLOAD_WORKER_PGID=- DOWNLOAD_WORKER_PGID_START_TIME=- refusal=1
    recover_download_pgid || status=$?
    actual="$DOWNLOAD_WORKER_PGID $DOWNLOAD_WORKER_PGID_START_TIME"
}
''' + generation + r'''
process_is_direct_child_of 900005 "$BASHPID" ticks false
[[ $fired == true && $ticks == 12345 ]] || exit 118
# A direct leader alone cannot establish readiness before publication.
printf '%s\n' "$wrapper" >900005/stat
: >"$list"
: >empty
record=empty case=original ticks=12345 status=0
discover
[[ $status == 1 && $actual == '- -' ]] || exit 120
''', admissions),
            ('src/download-video-gui.sh', direct + ('recover_worker_pgid', 'worker_pid_is_current',
                                                'wait_for_worker_pgid', 'process_directory_is_absent'), r'''
extra=direct_unpublished
discover() {
    WORKER_PID=900005 WORKER_PID_START_TIME=$ticks WORKER_PGID=- WORKER_PGID_START_TIME=-
    refusal=2
    [[ $record != marker || $case != swapped ]] || refusal=3
    wait_for_worker_pgid "$record" "$WORKER_PID" || status=$?
    actual="$WORKER_PGID $WORKER_PGID_START_TIME"
}
''' + generation + r'''
process_is_direct_child_of 900005 "$BASHPID" ticks false sid
[[ $fired == true && $ticks == 12345 && $sid == 900005 ]] || exit 119
''', admissions + ''.join(f'direct_unpublished {case}\n' for case in cases)),
            ('src/download-video-gui.sh', direct + ('recover_worker_pgid', 'worker_pid_is_current',
                                                'wait_for_worker_pgid', 'process_directory_is_absent'), launch + r'''
# A failed first delay must end polling while the wrapper is still live.
: >"$list"
WORKER_PID=900005 WORKER_PID_START_TIME=12345 WORKER_PGID='' WORKER_PGID_START_TIME=''
PGID_WAIT_ATTEMPTS=2
sleep() {
    [[ $# == 1 && $1 == 0.1 ]] || exit 89
    printf 'delay failed\n'
    return 1
}
status=0
wait_for_worker_pgid missing "$WORKER_PID" || status=$?
printf '%s|%s|%s\n' "$status" "$WORKER_PGID" "$WORKER_PGID_START_TIME"
# The empty child list leaves only the marker to identify this leader.
for content in 900006 $'900006\n'; do
    printf '%s' "$content" >marker
    status=0
    wait_for_worker_pgid marker "$WORKER_PID" || status=$?
    printf '%s|%s|%s\n' "$status" "$WORKER_PGID" "$WORKER_PGID_START_TIME"
done
WORKER_PGID='' WORKER_PGID_START_TIME=''
# An unrelated replacement is detectable before the first polling delay.
{ printf '900005 (other) S 1 800000 800000'; printf ' 0%.0s' {1..15}; printf ' 12346\n'; } >900005/stat
status=0
wait_for_worker_pgid missing "$WORKER_PID" || status=$?
printf '%s|%s|%s\n' "$status" "$WORKER_PGID" "$WORKER_PGID_START_TIME"
''', 'delay failed\n4||\ndelay failed\n4||\n0|900006|12345\n3||\n'),
            ('src/download-video.sh', direct + ('recover_download_pgid', 'download_worker_is_current',
                                            'wait_for_download_registration',
                                            'run_supervised_command', 'process_directory_is_absent'), launch + r'''
# Registration polls the launch it recorded. A replacement at the same PID
# must end either wait before its first delay, unlike a live launch.
: >"$list"
wrapper=$(<900005/stat)
DOWNLOAD_WORKER_PID=900005 DOWNLOAD_WORKER_START_TIME=12345 DOWNLOAD_PGID_FILE='' DOWNLOAD_READY_FILE=''
REGISTRATION_ESCALATION_REQUESTED=false
sleep() {
    [[ $# == 1 && $1 == 0.01 && $generation == launched ]] || exit 89
    printf 'delay\n'
    printf '%s\n' "${wrapper/ S / Z }" >900005/stat
}
for barrier in pgid ready; do
    for generation in launched replaced; do
        printf '%s\n' "$wrapper" >900005/stat
        [[ $generation == launched ]] || printf '%s\n' "${wrapper%12345}12346" >900005/stat
        status=0
        wait_for_download_registration "$barrier" || status=$?
        [[ $status == 1 ]] || exit 88
        printf '%s %s\n' "$barrier" "$generation"
    done
done
# The same evidence selects the collected status of an early exit instead
# of a registration error.
SHUTDOWN_REQUESTED=false REUSE_CURRENT_SESSION=true OUTPUT_LOCK_ROOT=$PWD
DOWNLOAD_WORKER_PID='' DOWNLOAD_WORKER_PGID=''
begin_signal_registration() { :; }
finish_signal_registration() { :; }
cleanup_download_registration_files() { DOWNLOAD_READY_FILE=''; }
process_is_session_group_leader() { printf -v "$3" '%s' 777; }
process_is_direct_child_of() { printf -v "$3" '%s' 12345; }
wait_for_download_registration() {
    [[ $# == 1 && $1 == ready ]] || exit 92
    mkdir "$DOWNLOAD_WORKER_PID" || exit 90
    printf '%s\n' "${wrapper/900005/"$DOWNLOAD_WORKER_PID"}6" >"$DOWNLOAD_WORKER_PID/stat"
    return 1
}
wait_for_download_exit() {
    [[ -n $DOWNLOAD_READY_FILE ]] || exit 93
    DOWNLOAD_WAITED_STATUS=0
    wait "$DOWNLOAD_WORKER_PID" || DOWNLOAD_WAITED_STATUS=$?
    DOWNLOAD_SESSION_ID='' DOWNLOAD_WORKER_PGID='' DOWNLOAD_WORKER_PGID_START_TIME=''
    DOWNLOAD_WORKER_PID='' DOWNLOAD_WORKER_START_TIME=''
}
error() { printf 'error %s\n' "$*"; }
stop_download_worker() { exit 91; }
run_supervised_command bash -c 'exit 23'
printf 'status %s\n' "$DOWNLOAD_STATUS"
[[ -z $DOWNLOAD_WORKER_PID && -z $DOWNLOAD_WORKER_PGID && -z $DOWNLOAD_READY_FILE ]] || exit 94
''', 'delay\npgid launched\npgid replaced\n'
                 'delay\nready launched\nready replaced\nstatus 23\n'),
            ('src/download-video.sh', direct + ('recover_download_pgid', 'download_worker_is_current',
                                            'signal_download_worker'), children + r'''
    DOWNLOAD_WORKER_START_TIME=12345
    DOWNLOAD_WORKER_PID=900005 DOWNLOAD_PGID_FILE='' DOWNLOAD_WORKER_PGID=- DOWNLOAD_WORKER_PGID_START_TIME=-
    recover_download_pgid || status=$?
    printf '%s %s %s\n' "$status" "$DOWNLOAD_WORKER_PGID" "$DOWNLOAD_WORKER_PGID_START_TIME"
done
unset -f mapfile
: >"$list"
REUSE_CURRENT_SESSION=false DOWNLOAD_WORKER_PGID='' DOWNLOAD_WORKER_PGID_START_TIME=''
original=$(<900005/stat)
printf '%s\n' "${original//700000/900005}" >900005/stat
download_group_is_current() { exit 111; }
for DOWNLOAD_WORKER_START_TIME in '' 12344; do
    signal_download_worker TERM
    [[ -z $DOWNLOAD_WORKER_PGID && -z $DOWNLOAD_WORKER_PGID_START_TIME ]] || exit 112
done
printf '%s\n' "${original/700000 700000/700002 700000}" >900005/stat
DOWNLOAD_WORKER_START_TIME=12345
escalate_owned_process() { local IFS=' '; (($# == 3)) || exit 98; printf 'force %s\n' "$*"; }
signal_owned_process() {
    [[ $# == 4 && $1 == 900005 && $2 == 12345 && $3 == 700000 && $4 == TERM ]] || exit 121
    printf 'wrapper refused\n'
    return 1
}
signal_download_worker TERM
signal_download_worker KILL
read() {
    builtin read "$@" || exit 99
    if [[ $# == 3 && $3 == fields ]]; then
        [[ ${fields[3]} == 700000 ]] || exit 100
        printf 'session split failed\n'
        return 1
    fi
}
signal_download_worker KILL || exit 101
signal_download_worker TERM || exit 122
# A failed reread can still fill the buffer. Do not even split it.
mapfile() {
    builtin mapfile "$@" || exit 102
    [[ ${*: -1} == worker_stat ]] || return 0
    [[ ${worker_stat[0]} == "900005 ("*$' 12345\n' ]] || exit 103
    printf 'session reread %s\n' "$fault"
    case $fault in
        failed) return 1 ;;
        wrong-pid) worker_stat[0]=${worker_stat[0]/#900005/900006} ;;
        no-lf) worker_stat[0]=${worker_stat[0]%$'\n'} ;;
    esac
}
for fault in failed wrong-pid no-lf; do
    signal_download_worker TERM || exit 123
done
unset -v fault
printf 'returned\n'
unset -f read mapfile
{
    printf '900005 (ui) Z\nchild) S %s 700002 700000' "$BASHPID"
    printf ' 0%.0s' {1..15}
    printf ' 12345\n'
} >900005/stat
signal_download_worker KILL
mapfile() {
    builtin mapfile "$@" || exit 102
    [[ ${*: -1} == worker_stat ]] || return 0
    [[ ${worker_stat[0]} == *$' 12345\n' ]] || exit 103
    printf 'changed generation\n'
    worker_stat[0]=${worker_stat[0]%12345*}$'12346\n'
}
signal_download_worker KILL
signal_download_worker TERM
mapfile() {
    builtin mapfile "$@" || exit 102
    [[ ${*: -1} == worker_stat ]] || return 0
    [[ ${worker_stat[0]} == *" S $BASHPID "* ]] || exit 124
    printf 'changed parent\n'
    worker_stat[0]=${worker_stat[0]/" S $BASHPID "/" S $((BASHPID + 1)) "}
}
signal_download_worker TERM
''', recovered + 'wrapper refused\nforce 900005 12345 700000\nsession split failed\n'
                 'session split failed\nsession reread failed\nsession reread wrong-pid\n'
                 'session reread no-lf\nreturned\nforce 900005 12345 700000\n'
                 'changed generation\nchanged generation\nchanged parent\n'),
            ('src/download-video-gui.sh', direct + ('recover_worker_pgid', 'worker_pid_is_current', 'signal_worker_tree',
                                                'signal_worker_gracefully', 'process_directory_is_absent'),
             children + r'''
    WORKER_PID=900005 WORKER_PID_START_TIME=12345 WORKER_PGID=- WORKER_PGID_START_TIME=-
    recover_worker_pgid "$WORKER_PID" || status=$?
    printf '%s %s %s\n' "$status" "$WORKER_PGID" "$WORKER_PGID_START_TIME"
    WORKER_PGID=700003
    worker_group_is_current() { return 1; }
    process_has_worker_group_identity() { return 1; }
    signal_owned_process() {
        if [[ $# == 5 ]]; then
            [[ $1 == 900006 && $2 == 12345 && $3 == 900006 && $4 == TERM && $5 == group ]] || exit 126
            printf 'child group\n'
            return 0
        fi
        [[ $# == 4 && $3 == 700000 && $4 == TERM ]] || exit 121
        if [[ $1 == 900006 && $2 == 23456 ]]; then
            printf 'child %s\n' "$outcome"
            [[ $outcome == sent ]]
            return
        fi
        [[ $1 == 900005 && $2 == 12345 ]] || exit 122
        printf 'wrapper refused\n'
        return 1
    }
    signal_worker_tree TERM || exit 97
done
wrapper=$(<900005/stat)
child=$(<900006/stat)
printf '900006 ' >"$list"
mapfile() {
    builtin mapfile "$@" || exit 113
    [[ ${*: -1} == child_pids ]] || return 0
    [[ ${child_pids[0]} == '900006 ' ]] || exit 114
    printf '%s\n' "${wrapper%12345}12346" >900005/stat
    printf 'wrapper changed\n'
}
for group in 900006 700000; do
    printf '%s\n' "$wrapper" >900005/stat
    printf '%s\n' "${child/900005 900006/900005 "$group"}" >900006/stat
    signal_worker_tree TERM || exit 115
    observed_sid=unchanged
    worker_pid_is_current false observed_sid && exit 124
    [[ $observed_sid == unchanged ]] || exit 125
done
unset -f mapfile
printf '%s\n' "${wrapper/700000 700000/700002 700000}" >900005/stat
{
    printf '900006 (child) S 900005 700001 700000'
    printf ' 0%.0s' {1..15}
    printf ' 23456\n'
} >900006/stat
for outcome in sent refused; do
    signal_worker_tree TERM || exit 123
done
# The wrapper exposes the same leader in its child list. A marked member
# may already have received TERM when the leader itself lacks the token.
printf '%s\n' "$child" >900006/stat
signal_owned_process() {
    [[ $2 == 12345 && $4 == TERM ]] || exit 108
    if [[ $# == 5 ]]; then
        [[ $1 == 900006 && $3 == 900006 && $5 == group ]] || exit 109
        printf 'new %s\n' "$outcome"
        if [[ $outcome == replaced ]]; then
            # A refusal does not authorize direct fallback through a replacement.
            printf '%s\n' "${current_wrapper%12345}12346" >900005/stat
            return 75
        fi
        return "$outcome"
    fi
    [[ $# == 4 && ($1:$3 == 900006:900006 || $1:$3 == 900005:700000) ]] || exit 110
    printf 'direct %s\n' "$1"
}
current_wrapper=$(<900005/stat)
for outcome in 75 1 replaced; do
    signal_worker_tree TERM || exit 111
done
printf '%s\n' "$current_wrapper" >900005/stat
mkdir 900004
printf '%s\n' "${child/#900006/900004}" >900004/stat
WORKER_PGID=900006 WORKER_PGID_START_TIME=12345
worker_group_is_current() { return 0; }
worker_group_has_live_member() { return 0; }
marked_leader=''
process_has_worker_group_identity() {
    [[ $1 == 900004 || $1 == "$marked_leader" ]] || return 1
    if [[ $# == 3 ]]; then
        printf -v "$3" '%s' 12345
    else
        [[ $2 == 12345 ]] || exit 103
    fi
}
signal_owned_process() {
    local sid=900006
    if [[ $marked_leader == 900005 ]]; then
        sid=900005
    elif [[ $1 == 900005 ]]; then
        sid=700000
    fi
    [[ $2 == 12345 && $3 == "$sid" && $4 == TERM ]] || exit 104
    if [[ $# == 5 ]]; then
        [[ $1 == "$sid" && $5 == group ]] || exit 105
        printf 'session %s\n' "$outcome"
        return "$outcome"
    fi
    (($# == 4)) || exit 106
    printf 'fallback %s\n' "$1"
}
for outcome in 0 75 1; do
    signal_worker_tree TERM || exit 107
done
# A marked subgroup in the same session still needs individual delivery
# even when the main group accepted the signal or its handle failed to close.
subgroup=${child/#900006/900004}
printf '%s\n' "${subgroup/900005 900006/900005 900004}" >900004/stat
for outcome in 0 1 75; do
    signal_worker_tree TERM || exit 116
done
# A listed child reached via its token still leaves the wrapper eligible.
marked_leader=900006
outcome=75
signal_worker_tree TERM
rm -r 900004
: >"$list"
entered=${wrapper//700000/900005}
# A marked launcher, however, must never receive the same request twice.
WORKER_PGID=900005 marked_leader=900005
printf '%s\n' "$entered" >900005/stat
signal_worker_tree TERM
# A marked child can call setsid after the token check. An individual
# attempt must not suppress the first request to its new group.
WORKER_PGID=700000 marked_leader=900006
printf '%s\n' "$wrapper" >900005/stat
printf '900006 ' >"$list"
printf '%s\n' "${child/900006 900006/700002 700000}" >900006/stat
signal_owned_process() {
    local IFS=' '
    printf 'handoff %s\n' "$*"
    if [[ $1 == 900006 && $3 == 700000 ]]; then
        printf '%s\n' "$child" >900006/stat
    fi
    [[ $3 == 900006 ]] || return 75
}
signal_worker_tree TERM
: >"$list"
# A direct refusal can mean that the launch child has just called setsid.
# Only that transition permits one more pass, bounded by the new group.
# A close failure after delivery (1) must never cause a second request.
process_has_worker_group_identity() { return 1; }
signal_owned_process() {
    [[ $1 == 900005 && $2 == 12345 && $4 == TERM ]] || exit 127
    printf '%s %s %s\n' "$transition" "$3" "${5-direct}"
    case $transition in
        entered | refused | delivered) printf '%s\n' "$entered" >900005/stat ;;
        replaced) printf '%s\n' "${entered%12345}12346" >900005/stat ;;
    esac
    [[ $# == 4 || $transition != entered ]] || return 0
    [[ $transition != delivered ]] || return 1
    return 75
}
mapfile() {
    builtin mapfile "$@" || exit 113
    if [[ ${*: -1} == child_pids && $transition == leader ]]; then
        printf '%s\n' "$entered" >900005/stat
    fi
}
for transition in entered refused delivered unchanged replaced leader; do
    WORKER_PGID='' WORKER_PGID_START_TIME=''
    printf '%s\n' "$wrapper" >900005/stat
    # A conditional call here would suppress errexit inside the function.
    signal_worker_tree TERM
    printf '%s registered %s\n' "$transition" "${WORKER_PGID:--}"
done
# The launcher can expose a separate child only after the first discovery.
# Once its own request is refused, rediscovery must retain the child's
# generation without repeating a request that may already have arrived.
mkdir 900004
mapfile() {
    builtin mapfile "$@" || exit 113
    if [[ ${*: -1} == child_pids && ! -s $list ]]; then
        printf '900006 ' >"$list"
    fi
}
process_has_worker_group_identity() {
    [[ $WORKER_PGID == 900006 ]] || return 1
    [[ $1 == 900004 || $1 == 900006 || ($mode == group && $1 == 900003) ]] || return 1
    if [[ $# == 3 ]]; then
        printf -v "$3" '%s' 12345
    else
        [[ $2 == 12345 ]] || exit 103
    fi
}
signal_owned_process() {
    [[ $4 == TERM ]] || exit 108
    printf '%s %s %s %s\n' "$1" "$2" "$3" "${5-direct}"
    case $1:${5-direct} in
        900005:direct)
            if [[ $mode == replaced ]]; then
                printf '%s\n' "${child%12345}12346" >900006/stat
            else
                printf '%s\n' "$child" >900006/stat
            fi
            return 75 ;;
        900006:group)
            [[ -z $WORKER_PGID ]] || return 0
            [[ $mode != group && $mode != replaced ]] || return 1
            return 75 ;;
        900006:direct)
            [[ $mode == refused ]] || return 1
            return 75 ;;
        900004:direct) return 0 ;;
        *) exit 110 ;;
    esac
}
printf '%s\n' "${child/#900006/900003}" >900003/stat
printf '%s\n' "$wrapper" >900005/stat
for mode in group direct entered refused replaced; do
    : >"$list"
    WORKER_PGID='' WORKER_PGID_START_TIME=''
    printf '%s\n' "$mode"
    printf '%s\n' "$child" >900006/stat
    printf '%s\n' "$subgroup" >900004/stat
    if [[ $mode == entered ]]; then
        printf '%s\n' "${child/900006 900006/700000 700000}" >900006/stat
    elif [[ $mode == group ]]; then
        printf '%s\n' "${subgroup/900005 900006/900005 900004}" >900004/stat
    fi
    signal_worker_tree TERM
    printf 'registered %s %s\n' "$WORKER_PGID" "$WORKER_PGID_START_TIME"
done
''', '1 - -\nwrapper refused\n0 900006 12345\nchild group\n0 900006 12345\nchild group\n'
                 '1 - -\nwrapper refused\nfailed\n1 - -\nfailed\nwrapper refused\n'
                 'wrapper changed\nwrapper changed\nchild sent\nchild refused\nwrapper refused\n'
                 'new 75\ndirect 900006\nnew 1\ndirect 900005\nnew replaced\n'
                 'session 0\nsession 75\nfallback 900004\nfallback 900006\nsession 1\n'
                 'session 0\nfallback 900004\nsession 1\nfallback 900004\n'
                 'session 75\nfallback 900004\nfallback 900006\n'
                 'session 75\nfallback 900004\nfallback 900006\nfallback 900005\n'
                 'session 75\nfallback 900005\n'
                 'handoff 700000 12345 700000 TERM group\n'
                 'handoff 900006 12345 700000 TERM\n'
                 'handoff 900006 12345 900006 TERM group\n'
                 'entered 700000 direct\nentered 900005 group\nentered registered 900005\n'
                 'refused 700000 direct\nrefused 900005 group\nrefused 900005 direct\n'
                 'refused registered 900005\ndelivered 700000 direct\ndelivered registered -\n'
                 'unchanged 700000 direct\nunchanged registered -\n'
                 'replaced 700000 direct\nreplaced registered -\n'
                 'leader 900005 direct\nleader registered -\n'
                 'group\n900006 12345 900006 group\n900005 12345 700000 direct\n'
                 '900004 12345 900006 direct\nregistered 900006 12345\n'
                 'direct\n900006 12345 900006 group\n900006 12345 900006 direct\n'
                 '900005 12345 700000 direct\n900004 12345 900006 direct\nregistered 900006 12345\n'
                 'entered\n900006 12345 700000 direct\n900005 12345 700000 direct\n'
                 '900004 12345 900006 direct\nregistered 900006 12345\n'
                 'refused\n900006 12345 900006 group\n900006 12345 900006 direct\n'
                 '900005 12345 700000 direct\n900006 12345 900006 group\nregistered 900006 12345\n'
                 'replaced\n900006 12345 900006 group\n900005 12345 700000 direct\n'
                 '900006 12346 900006 group\nregistered 900006 12346\n'),
            ('src/download-video.sh', direct + ('download_worker_is_current', 'wait_for_download_exit',
                                            'collect_quiescent_child',
                                            'private_paths_are_absent', 'process_directory_is_absent'), r'''
DOWNLOAD_FORCE_STOP=false REUSE_CURRENT_SESSION=false DOWNLOAD_SESSION_ID=''
mkdir 900004
{ printf '900004 (pre) S %s 700000 700000' "$BASHPID"; printf ' 0%.0s' {1..15}; printf ' 12345\n'; } >900004/stat
DOWNLOAD_WORKER_PID=900004 DOWNLOAD_WORKER_START_TIME='' DOWNLOAD_WORKER_PGID=''
DOWNLOAD_WAITED_STATUS=''
download_group_has_live_member() { return 1; }
download_group_is_current() { return 1; }
download_group_is_absent() { return 0; }
wait() { exit 94; }
sleep() { [[ $1 == 0.1 ]] || exit 95; printf 'held\n'; }
result=0
wait_for_download_exit 1 || result=$?
[[ $result == 1 && $DOWNLOAD_WORKER_PID == 900004 && -z $DOWNLOAD_WAITED_STATUS ]] || exit 96
DOWNLOAD_WORKER_START_TIME=12344
# A nested mock must unset the caller's result without exposing or replacing
# an outer variable on the next wait. The builtin operates in the caller.
shopt -s localvar_unset
completed_pid=outer
wait() {
    [[ $# == 3 && $1 == -p && $3 == 900004 ]] || exit 97
    printf 'wait %s\n' "$outcome"
    case $outcome in
        interrupted) unset -v "$2"; return 143 ;;
        retry) outcome=0; unset -v "$2"; return 143 ;;
        foreign) printf -v "$2" '%s' 900005; return 0 ;;
        unavailable) unset -v "$2"; return 127 ;;
        *) printf -v "$2" '%s' "$3"; return "$outcome" ;;
    esac
}
for outcome in interrupted foreign; do
    result=0
    wait_for_download_exit 1 || result=$?
    [[ $result == 1 && $DOWNLOAD_WORKER_PID == 900004 && $DOWNLOAD_WORKER_START_TIME == 12344 &&
        $DOWNLOAD_WORKER_PGID == 900004 && -z $DOWNLOAD_WAITED_STATUS ]] || exit 98
done
for outcome in 23 143 127 0; do
    DOWNLOAD_WORKER_PID=900004 DOWNLOAD_WORKER_START_TIME=12344 DOWNLOAD_WAITED_STATUS=''
    wait_for_download_exit 1
    [[ -z $DOWNLOAD_WORKER_PID && -z $DOWNLOAD_WORKER_START_TIME && -z $DOWNLOAD_WORKER_PGID &&
        $DOWNLOAD_WAITED_STATUS == "$outcome" ]] || exit 99
done
# An interrupted first wait must not supply the status of the next successful wait.
DOWNLOAD_WORKER_PID=900004 DOWNLOAD_WORKER_START_TIME=12344 DOWNLOAD_WAITED_STATUS=''
outcome=retry
wait_for_download_exit 2
[[ -z $DOWNLOAD_WORKER_PID && -z $DOWNLOAD_WORKER_START_TIME && -z $DOWNLOAD_WORKER_PGID &&
    $DOWNLOAD_WAITED_STATUS == 0 && $completed_pid == outer ]] || exit 118
# A live member, then an uncertain group, each delay the first wait.
(
    DOWNLOAD_WORKER_PID=900004 DOWNLOAD_WORKER_START_TIME=12344 DOWNLOAD_WAITED_STATUS=''
    outcome=0 inventories=0
    download_group_has_live_member() {
        printf 'inventory %s %s\n' "$DOWNLOAD_WORKER_PID" "$DOWNLOAD_WORKER_PGID"
        (( ++inventories == 1 ))
    }
    download_group_is_absent() { printf 'absence %s\n' "$inventories"; (( inventories == 3 )); }
    wait_for_download_exit 3
    [[ -z $DOWNLOAD_WORKER_PID && -z $DOWNLOAD_WORKER_START_TIME && -z $DOWNLOAD_WORKER_PGID &&
        $DOWNLOAD_WAITED_STATUS == 0 ]] || exit 119
)
# Retain the GUI-owned session across an interrupted wait.
REUSE_CURRENT_SESSION=true DOWNLOAD_SESSION_ID=700000
DOWNLOAD_WORKER_PID=900004 DOWNLOAD_WORKER_START_TIME=12344 DOWNLOAD_WAITED_STATUS=''
DOWNLOAD_REGISTRATION_READY=true
outcome=interrupted result=0
wait_for_download_exit 1 || result=$?
[[ $result == 1 && $DOWNLOAD_SESSION_ID == 700000 && $DOWNLOAD_WORKER_PID == 900004 &&
    $DOWNLOAD_REGISTRATION_READY == true ]] || exit 102
outcome=23
wait_for_download_exit 1
[[ -z $DOWNLOAD_SESSION_ID && -z $DOWNLOAD_WORKER_PID && $DOWNLOAD_WAITED_STATUS == 23 &&
    $DOWNLOAD_REGISTRATION_READY == false ]] || exit 103
# Neither a reused PID nor an absent PID supplies a child result.
REUSE_CURRENT_SESSION=false
outcome=unavailable
DOWNLOAD_WORKER_PID=900004 DOWNLOAD_WORKER_START_TIME=12344 DOWNLOAD_WAITED_STATUS=''
wait_for_download_exit 1
[[ -z $DOWNLOAD_WORKER_PID && -z $DOWNLOAD_WAITED_STATUS ]] || exit 104
kill() { [[ $# == 3 && $1 == -0 && $3 == 900004 ]] || exit 100; return 1; }
DOWNLOAD_WORKER_PID=900004 DOWNLOAD_WORKER_START_TIME=12344 DOWNLOAD_WAITED_STATUS=''
# A refused probe cannot prove absence. A live matching generation
# vetoes wait, but a different holder must not retain this reservation.
DOWNLOAD_WORKER_START_TIME=12345
result=0
wait_for_download_exit 1 || result=$?
[[ $result == 1 && $DOWNLOAD_WORKER_PID == 900004 && -z $DOWNLOAD_WAITED_STATUS ]] || exit 105
DOWNLOAD_WORKER_START_TIME=12344
wait_for_download_exit 1
[[ -z $DOWNLOAD_WORKER_PID && -z $DOWNLOAD_WAITED_STATUS ]] || exit 106
# An unattributed 127 cannot release the same generation while its entry remains.
(
    current=$(<900004/stat)
    printf '%s\n' "${current/ S / Z }" >900004/stat
    DOWNLOAD_WORKER_PID=900004 DOWNLOAD_WORKER_START_TIME=12345
    result=0
    wait_for_download_exit 1 || result=$?
    [[ $result == 1 && $DOWNLOAD_WORKER_PID == 900004 && $DOWNLOAD_WORKER_START_TIME == 12345 &&
        $DOWNLOAD_WORKER_PGID == 900004 && -z $DOWNLOAD_WAITED_STATUS ]] || exit 107
    printf '%s\n' "$current" >900004/stat
)
DOWNLOAD_WORKER_PID=900004 DOWNLOAD_WORKER_START_TIME=12344
mv -- 900004 gone
(
    ln -s -- 900004 900004
    probes=0 result=0
    kill() {
        [[ $# == 3 && $1 == -0 && $2 == -- && $3 == 900004 ]] || exit 126
        probes=$((probes + 1))
        return 1
    }
    wait() { exit 116; }
    wait_for_download_exit 1 || result=$?
    [[ $result == 1 && $probes == 1 && $DOWNLOAD_WORKER_PID == 900004 && -z $DOWNLOAD_WAITED_STATUS ]] || exit 117
)
mv -- 900004 unsearchable
# A readonly name in the caller must not block the final absence check.
readonly absence_probe=false
wait_for_download_exit 1
[[ -z $DOWNLOAD_WORKER_PID && -z $DOWNLOAD_WORKER_PGID && -z $DOWNLOAD_WAITED_STATUS ]] || exit 101
# Correct text from a failed lookup must not prove absence.
python3() { printf 'absent\n'; return "$probe_status"; }
probe_status=2 result=0
private_paths_are_absent ./900004 || result=$?
[[ $result == 1 ]] || exit 120
probe_status=0
private_paths_are_absent ./900004
''', 'held\nwait interrupted\nheld\nwait foreign\nheld\n'
                 'wait 23\nwait 143\nwait 127\nwait 0\nwait retry\nheld\nwait 0\n'
                 'inventory 900004 900004\nheld\n'
                 'inventory 900004 900004\nabsence 2\nheld\n'
                 'inventory 900004 900004\nabsence 3\nwait 0\n'
                 'wait interrupted\nheld\nwait 23\n'
                 'wait unavailable\nheld\nwait unavailable\nwait unavailable\nheld\n'
                 'held\nwait unavailable\n'),
            ('src/progress-monitor.sh', ('process_is_running', 'monitor_worker_progress', 'monitor_stderr'),
             monitor_retry, 'alive\nrender\ndrained\nrender\nrender\n'
                            'read data\nrender\ndrained\nrender\nread data\nrender\n'
                            'render\ndrained\nrender\n'),
            ('tests/progress-monitor-integration.sh', ('process_is_running', 'process_directory_is_absent'),
             refused_monitor, 'alive\n'),
            ('src/download-video.sh', ('process_threads_are_quiescent', 'signal_download_session_candidate',
                                       'signal_download_session_members'),
             terminal_member + r'''
REUSE_CURRENT_SESSION=true
signal_owned_process() { printf 'send %s %s %s %s\n' "$@"; }
signal_download_session_members TERM 700000
mv 900003/task hidden
printf 'unknown\n'
signal_download_session_members TERM 700000
''', 'unknown\nsend 900003 67890 700000 TERM\n'),
            ('src/download-video-gui.sh', ('process_threads_are_quiescent', 'process_has_worker_group_identity',
                                       'signal_worker_consumers_kill'), terminal_member + r'''
WORKER_PGID=700000 WORKER_PID=''
for state in terminal unknown; do
    [[ $state == terminal ]] || mv 900003/task hidden
    status=0
    process_has_worker_group_identity 900003 67890 || status=$?
    printf '%s %s\n' "$state" "$status"
    (
        # Isolate the consumer veto from the separate token and leader checks.
        process_has_worker_group_identity() {
            if [[ $1 == "$WORKER_PGID" ]]; then printf 'leader\n'; fi
            return 1
        }
        signal_worker_consumers_kill
    )
done
''', 'terminal 1\nleader\nunknown 0\n'),
            ('src/download-video.sh', direct + ('signal_download_session_candidate', 'signal_download_session_members',
                                                'signal_download_worker'), common + r'''
process_is_session_group_leader 900001 '' alone false
[[ $alone == 12345 ]]
REUSE_CURRENT_SESSION=false
DOWNLOAD_WORKER_PGID=900010 DOWNLOAD_WORKER_PGID_START_TIME=12345
download_group_is_current() { return 0; }
signal_owned_process() { local IFS=' '; printf 'send %s\n' "$*"; }
escalate_owned_process() { local IFS=' '; printf 'force %s\n' "$*"; }
process_threads_are_quiescent() { exit 95; }
mkdir 900004
write_member() {
    {
        printf '%s (ui) Z\nchild) S %s %s 900010' "${2:-900004}" "$BASHPID" "${3:-900004}"
        printf ' 0%.0s' {1..15}
        printf ' %s\n' "$1"
    } >"${2:-900004}/stat"
}
write_member 12345
signal_download_session_members TERM 900010
signal_download_session_members KILL 900010
# A changed header must not redirect a request away from the scanned directory.
mapfile() {
    builtin mapfile "$@" || exit 125
    if [[ $process_path == ./900004/stat ]]; then
        ((reads += 1))
        if [[ $reads == "$changed_read" ]]; then
            [[ ${stat_record[0]} == '900004 '* ]] || exit 126
            stat_record[0]=${stat_record[0]/#900004/900005}
        fi
    fi
}
for changed_read in 1 2; do
    reads=0
    signal_download_session_members TERM 900010
    [[ $reads == 2 ]] || exit 127
done
unset -f mapfile
# Reject a stable malformed generation before testing a change between reads.
read() {
    builtin read "$@" || exit 96
    if [[ $# == 3 && $3 == fields && ${fields[3]-} == 900010 ]]; then
        if [[ ${fields[19]} == 1_7 ]]; then
            printf 'invalid ticks %s\n' "$signal_name"
            return 0
        fi
        [[ ${fields[19]} == 12345 ]] || exit 97
        printf 'changed\n'
        write_member 12346
    fi
}
write_member 1_7
signal_download_session_members TERM 900010
signal_download_session_members KILL 900010
write_member 12345
signal_download_session_members TERM 900010
unset -f read
write_member 12345
# One scan always includes the secondary group. Only a definite
# refusal also permits individual delivery to the primary group.
mkdir 900005
write_member 12345 900005 900010
download_group_has_live_member() { return 0; }
download_worker_is_current() { exit 107; }
signal_owned_process() {
    local IFS=' '
    [[ $2 == 12345 && $3 == 900010 && $4 == TERM ]] || exit 108
    if [[ $# == 5 ]]; then
        [[ $1 == 900010 && $5 == group ]] || exit 109
        printf 'group %s\n' "$outcome"
        return "$outcome"
    fi
    [[ $# == 4 && ($1 == 900004 || $1 == 900005) ]] || exit 110
    printf 'member %s\n' "$1"
    # Refusing one member must not suppress the next eligible delivery.
    [[ $1 != 900004 ]]
}
for outcome in 0 75 1; do
    signal_download_worker TERM
done
# Losing the session anchor must stop the scan even if a later check
# would pass. Both members would otherwise be eligible.
download_group_is_current() { (( ++checks > 1 )); }
for request in TERM KILL; do
    checks=0
    signal_download_session_members "$request" 900010
    [[ $checks == 1 ]] || exit 111
done
''', 'alive\ndirect\nfault\nfault\nsend 900004 12345 900010 TERM\nforce 900004 12345 900010\n'
                 'send 900004 12345 900010 TERM\nsend 900004 12345 900010 TERM\n'
                 'invalid ticks TERM\ninvalid ticks KILL\nchanged\n'
                 'group 0\nmember 900004\ngroup 75\nmember 900004\nmember 900005\ngroup 1\nmember 900004\n'),
            ('src/download-video-gui.sh', direct + ('worker_pid_is_current', 'wait_for_worker_exit',
                                                'collect_quiescent_child',
                                                'gui_child_is_confirmed_running', 'signal_gui_child',
                                                'signal_gui_children',
                                                'process_threads_are_quiescent', 'process_directory_is_absent',
                                                'gui_child_can_be_reaped',
                                                'gui_children_are_running', 'reap_gui_children', 'stop_gui_children'),
             common + r'''
status=0
process_is_session_group_leader 900001 '' unknown false || status=$?
[[ $status == 1 && ! -v unknown ]] || exit 83
ZENITY_PID=900001
PROGRESS_MONITOR_PID='' PROGRESS_MONITOR_START_TIME=''
signal_owned_process() {
    [[ $# == 4 ]] || exit 117
    [[ ( $1 == 900001 && $2 == 12345 && $3 == 700000 ) ||
       ( $1 == 900002 && $2 == 67890 && $3 == 700002 ) ]] || exit 118
    printf 'pinned %s %s\n' "$4" "$1"
    return 1
}
# Distinct start times and sessions expose stale values from the first child.
# Keep both SIDs distinct from the PIDs and process groups.
write_gui_child() {
    {
        printf '%s (gui) Z\nchild) S %s' "$1" "$2"
        if [[ $1 == 900002 ]]; then
            printf ' 700003 700002'
        else
            printf ' 700001 700000'
        fi
        printf ' 0%.0s' {1..15}
        printf ' %s\n' "$3"
    } >"$1/stat"
}
# Analysis can check the dialog without requesting a result. None of the
# dialog or monitor identity reads should require a signal-zero probe.
(
    kill() { exit 127; }
    write_gui_child 900001 "$BASHPID" 12345
    ignored_start=unchanged
    gui_child_is_confirmed_running "$ZENITY_PID" || exit 128
    [[ $ignored_start == unchanged ]] || exit 133
    gui_child_is_confirmed_running "$ZENITY_PID" ticks || exit 129
    gui_child_is_confirmed_running "$ZENITY_PID" started sid || exit 130
    [[ $ticks == 12345 && $started == 12345 && $sid == 700000 ]] || exit 131
    write_gui_child 900001 "$((BASHPID + 1))" 12345
    result=0
    gui_child_is_confirmed_running "$ZENITY_PID" || result=$?
    [[ $result == 1 ]] || exit 132
)
write_gui_child 900001 "$BASHPID" 12345
gui_child_is_confirmed_running "$ZENITY_PID" ZENITY_START_TIME || exit 119
signal_gui_children TERM
# A matching parent and start time cannot repair a different PID in the record.
write_gui_child 900002 "$BASHPID" 12345
cp -- 900002/stat 900001/stat
result=0
gui_child_is_confirmed_running "$ZENITY_PID" partial unknown || result=$?
[[ $result == 1 && ! -v partial && ! -v unknown ]] || exit 126
signal_gui_children TERM
write_gui_child 900001 "$BASHPID" 12345
PROGRESS_MONITOR_PID=900002
write_gui_child 900002 "$BASHPID" 67890
gui_child_is_confirmed_running "$PROGRESS_MONITOR_PID" PROGRESS_MONITOR_START_TIME || exit 120
signal_gui_children KILL
write_gui_child 900001 "$BASHPID" 12346
write_gui_child 900002 "$((BASHPID + 1))" 67890
signal_gui_children TERM
write_gui_child 900001 "$BASHPID" 12345
write_gui_child 900002 "$BASHPID" 67890
ZENITY_START_TIME='' PROGRESS_MONITOR_START_TIME=''
signal_gui_children TERM
# An unreadable identity grants neither signal authority nor a blocking wait.
GUI_CHILD_TERM_ATTEMPTS=1
GUI_CHILD_KILL_ATTEMPTS=1
mapfile() { ((faults += 1)); return 1; }
wait() { exit 92; }
sleep() {
    [[ $# == 1 && $1 == 0.1 ]] || exit 93
    [[ $pauses == "$recoveries" ]] || exit 97
    ((pauses += 1))
    return 73
}
python3() {
    [[ $# == 5 && $1 == -I && $2 == -S && $3 == -B && $4 == -c &&
        $5 == 'import time; time.sleep(0.1)' ]] || exit 95
    ((pauses == recoveries + 1)) || exit 96
    ((recoveries += 1))
    return "$timer_status"
}
for slot in ZENITY_PID PROGRESS_MONITOR_PID; do
    ZENITY_PID=''
    PROGRESS_MONITOR_PID=''
    printf -v "$slot" '%s' 900001
    for timer_status in 0 74; do
        faults=0 pauses=0 recoveries=0 result=0
        stop_gui_children || result=$?
        [[ $result == 1 && ${!slot} == 900001 && $faults -ge 2 &&
            $pauses == 2 && $recoveries == 2 ]] || exit 94
    done
    printf 'retained %s\n' "$slot"
done
# Unequal limits distinguish the last TERM probe from the first KILL probe.
(
    GUI_CHILD_TERM_ATTEMPTS=2 GUI_CHILD_KILL_ATTEMPTS=1 timer_status=74
    signal_gui_children() { events+=" $1:$pauses"; }
    gui_children_are_running() { ((++probes < finish)); }
    wait() { events+=" wait:$1"; return 143; }
    for finish in 2 3 4; do
        ZENITY_PID=900001 PROGRESS_MONITOR_PID=''
        events='' probes=0 pauses=0 recoveries=0 result=0
        stop_gui_children || result=$?
        [[ $pauses == "$recoveries" ]] || exit 121
        case $finish in
            2) [[ $result == 0 && $pauses == 1 && $events == ' TERM:0 wait:900001' ]] || exit 122 ;;
            3) [[ $result == 0 && $pauses == 2 && $events == ' TERM:0 KILL:2 wait:900001' ]] || exit 123 ;;
            4) [[ $result == 1 && $pauses == 3 && $events == ' TERM:0 KILL:2' ]] || exit 124 ;;
        esac
    done
)
WORKER_PGID='' WORKER_PGID_START_TIME='' WAITED_WORKER_STATUS=''
for generation in '' 12345; do
    for timer_status in 0 74; do
        WORKER_PID=900001 WORKER_PID_START_TIME=$generation
        faults=0 pauses=0 recoveries=0 result=0
        wait_for_worker_exit 1 || result=$?
        [[ $result == 1 && $WORKER_PID == 900001 && $WORKER_PID_START_TIME == "$generation" &&
            -z $WAITED_WORKER_STATUS && $pauses == 1 && $recoveries == 1 && $faults -ge 1 ]] || exit 104
    done
    printf 'retained worker %s\n' "${generation:-unknown}"
done
unset -f mapfile python3
sleep() { [[ $1 == 0.1 ]] || exit 93; ((pauses += 1)); }
# Signal-zero can be refused before the real worker publishes its session.
# Use the actual absence helper against a directory, a dangling link and ENOENT.
(
    ln -s missing 900007
    worker_group_may_be_alive() { return 1; }
    kill() {
        [[ $# == 3 && $1 == -0 && $2 == -- && $3 == "$WORKER_PID" ]] || exit 117
        ((probes += 1))
        return 1
    }
    for candidate in 900001 900007 900008; do
        WORKER_PID=$candidate WORKER_PID_START_TIME='' WAITED_WORKER_STATUS=''
        result=0 probes=0 pauses=0
        wait() {
            [[ $candidate == 900008 && $# == 3 && $1 == -p && $3 == "$candidate" ]] || exit 118
            printf -v "$2" '%s' "$3" || exit 119
            return 17
        }
        wait_for_worker_exit 1 || result=$?
        [[ $probes == 1 ]] || exit 119
        if [[ $candidate == 900008 ]]; then
            [[ $result == 0 && -z $WORKER_PID && $WAITED_WORKER_STATUS == 17 && $pauses == 0 ]] || exit 120
        else
            [[ $result == 1 && $WORKER_PID == "$candidate" && -z $WAITED_WORKER_STATUS && $pauses == 1 ]] || exit 121
        fi
    done
)
WORKER_PID=900003 WORKER_PID_START_TIME=''
worker_group_may_be_alive() {
    [[ $WORKER_PGID == 900003 && -z $WORKER_PGID_START_TIME ]] || exit 109
    printf 'early veto\n'
}
result=0
wait_for_worker_exit 1 || result=$?
[[ $result == 1 && $WORKER_PID == 900003 && -z $WORKER_PGID && -z $WAITED_WORKER_STATUS ]] || exit 110
WORKER_PID=900003 WORKER_PID_START_TIME=12345 WORKER_PGID=900003 WORKER_PGID_START_TIME=12345
worker_group_may_be_alive() { printf 'group veto\n'; return 0; }
result=0
wait_for_worker_exit 1 || result=$?
[[ $result == 1 && $WORKER_PID == 900003 && $WORKER_PGID == 900003 &&
    $WORKER_PGID_START_TIME == 12345 && -z $WAITED_WORKER_STATUS ]] || exit 108
worker_group_may_be_alive() { return 1; }
wait() {
    [[ $# == 3 && $1 == -p && $3 == 900003 ]] || exit 105
    printf -v "$2" '%s' "$3" || exit 109
    printf 'collected\n'
    return 23
}
for saved in '' 143; do
    WORKER_PID=900003 WORKER_PID_START_TIME=12345 WAITED_WORKER_STATUS=$saved
    wait_for_worker_exit 1 || exit 106
    [[ -z $WORKER_PID && -z $WORKER_PID_START_TIME && -z $WORKER_PGID && -z $WORKER_PGID_START_TIME &&
        $WAITED_WORKER_STATUS == "${saved:-23}" ]] || exit 107
done
(
    # A signal may interrupt retirement between clearing the PID and its
    # start time. Re-entering cleanup must still respect the group veto.
    WORKER_PID='' WORKER_PID_START_TIME=12345 WAITED_WORKER_STATUS=143
    WORKER_PGID=900003 WORKER_PGID_START_TIME=67890
    wait() { exit 122; }
    worker_group_may_be_alive() { [[ $alive == true ]]; }
    alive=true result=0
    wait_for_worker_exit 1 || result=$?
    [[ $result == 1 && -z $WORKER_PID && $WORKER_PID_START_TIME == 12345 &&
        $WORKER_PGID == 900003 && $WORKER_PGID_START_TIME == 67890 &&
        $WAITED_WORKER_STATUS == 143 ]] || exit 123
    alive=false
    wait_for_worker_exit 1 || exit 124
    [[ -z $WORKER_PID && -z $WORKER_PID_START_TIME && -z $WORKER_PGID &&
        -z $WORKER_PGID_START_TIME && $WAITED_WORKER_STATUS == 143 ]] || exit 125
)
# An unrelated live process may hold the number of the former worker.
# Only Bash can supply the original result. A different direct child or
# surviving session must veto wait even if the worker generation changed.
(
    # As in the engine mock, unset only the result in the caller's scope.
    shopt -s localvar_unset
    completed_pid=outer
    kill() { [[ $# == 3 && $1 == -0 && $2 == -- && $3 == "$expected_pid" ]] || exit 81; return 1; }
    wait() {
        [[ $# == 3 && $1 == -p && $3 == "$expected_pid" ]] || exit 82
        ((calls += 1))
        case $outcome in
            interrupted) unset -v "$2"; return 143 ;;
            retry) outcome=0; unset -v "$2"; return 143 ;;
            foreign) printf -v "$2" '%s' 900099; return 0 ;;
            lost|zombie|parent) unset -v "$2"; return 127 ;;
            *) printf -v "$2" '%s' "$3"; return "$outcome" ;;
        esac
    }
    worker_group_may_be_alive() {
        [[ $outcome == group || ( $outcome == early && $WORKER_PGID == 900001 && -z $WORKER_PGID_START_TIME ) ]]
    }
    expected_pid=900001
    for outcome in direct group malformed parent interrupted retry foreign lost 127 143 0 early zombie; do
        WORKER_PGID=900003 WORKER_PGID_START_TIME=777
        WORKER_PID=$expected_pid WORKER_PID_START_TIME=12344 WAITED_WORKER_STATUS=''
        parent=1 ticks=12345 calls=0 pauses=0 result=0
        if [[ $outcome == direct ]]; then parent=$BASHPID; fi
        if [[ $outcome == malformed ]]; then ticks='12_345'; fi
        if [[ $outcome == parent ]]; then parent=1_7; fi
        write_gui_child 900001 "$parent" "$ticks"
        case $outcome in
            retry)
                wait_for_worker_exit 2 || exit 98
                [[ $calls == 2 && $pauses == 1 && $WAITED_WORKER_STATUS == 0 && $completed_pid == outer &&
                    -z $WORKER_PID && -z $WORKER_PID_START_TIME && -z $WORKER_PGID && -z $WORKER_PGID_START_TIME ]] || exit 99
                printf 'retried\n'
                continue ;;
            early) WORKER_PGID='' WORKER_PGID_START_TIME='' ;;
            zombie)
                terminal=$(<900003/stat)
                terminal=${terminal/ X / Z }
                printf '%s\n' "${terminal//900003/900001}" >900001/stat
                WORKER_PID_START_TIME=12345
                ;;
        esac
        wait_for_worker_exit 1 || result=$?
        case $outcome in
            direct|group|malformed|parent|early) [[ $calls == 0 && $result == 1 ]] || exit 83 ;;
            interrupted|foreign|zombie) [[ $calls == 1 && $result == 1 ]] || exit 84 ;;
            lost) [[ $calls == 1 && $result == 0 && -z $WAITED_WORKER_STATUS ]] || exit 85 ;;
            *) [[ $calls == 1 && $result == 0 && $WAITED_WORKER_STATUS == "$outcome" ]] || exit 86 ;;
        esac
        if [[ $result == 1 ]]; then
            [[ $WORKER_PID == 900001 && -z $WAITED_WORKER_STATUS && $pauses == 1 ]] || exit 87
            if [[ $outcome == early ]]; then
                [[ -z $WORKER_PGID && -z $WORKER_PGID_START_TIME ]] || exit 89
            else
                [[ $WORKER_PGID == 900003 && $WORKER_PGID_START_TIME == 777 ]] || exit 90
            fi
        else
            [[ -z $WORKER_PID && -z $WORKER_PGID && $pauses == 0 ]] || exit 88
        fi
    done
    # Repeat the same unattributed wait after this zombie disappears.
    [[ $outcome == zombie && $WORKER_PID_START_TIME == 12345 ]] || exit 95
    mv 900001 gone
    wait_for_worker_exit 1 || exit 96
    mv gone 900001
    [[ $calls == 2 && $pauses == 1 && -z $WAITED_WORKER_STATUS &&
        -z $WORKER_PID && -z $WORKER_PID_START_TIME && -z $WORKER_PGID && -z $WORKER_PGID_START_TIME ]] || exit 97
    printf 'worker generation\n'
)
# A zombie GUI leader can still have a live sibling. Only a terminal
# inventory or confirmed absence allows a blocking wait in either slot.
mkdir -p 900003/task/900003 900003/task/900004
leader=$(<900003/stat)
printf '%s\n' "${leader/ X / Z }" >900003/stat
ln 900003/stat 900003/task/900003/stat
kill() {
    [[ $# == 3 && $2 == -- ]] || exit 111
    if [[ $scenario == mixed && $1 == -0 && $3 == 900005 ]]; then
        ((missing_probes += 1))
        return 1
    fi
    [[ $3 == "$fixture_pid" ]] || exit 111
    if [[ $1 == -0 ]]; then
        ((probes += 1))
        [[ $fixture_pid == 900003 ]]
    else
        [[ $fixture_pid == 900001 && ( $1 == -TERM || $1 == -KILL ) ]] || exit 112
        return 1
    fi
}
wait() {
    [[ $# == 1 && $1 == "$fixture_pid" ]] || exit 113
    ((collections += 1))
    return 143
}
for slot in ZENITY_PID PROGRESS_MONITOR_PID; do
    scenarios=(sibling terminal denied gone)
    # A missing dialog must not hide a monitor with a live sibling.
    [[ $slot != PROGRESS_MONITOR_PID ]] || scenarios+=(mixed)
    for scenario in "${scenarios[@]}"; do
        case $scenario in
            sibling | mixed) fixture_pid=900003 task_state=S ;;
            terminal) fixture_pid=900003 task_state=Z ;;
            denied) fixture_pid=900001 task_state=Z ;;
            gone) fixture_pid=900005 task_state=Z ;;
        esac
        {
            printf '900004 (helper) %s 1 900003 900003' "$task_state"
            printf ' 0%.0s' {1..15}
            printf ' 12346\n'
        } >900003/task/900004/stat
        ZENITY_PID='' PROGRESS_MONITOR_PID=''
        printf -v "$slot" '%s' "$fixture_pid"
        [[ $scenario != mixed ]] || ZENITY_PID=900005
        probes=0 missing_probes=0 pauses=0 collections=0 result=0
        stop_gui_children || result=$?
        if [[ $scenario == sibling || $scenario == denied || $scenario == mixed ]]; then
            [[ $result == 1 && ${!slot} == "$fixture_pid" && $probes == 2 &&
                $pauses == 2 && $collections == 0 ]] || exit 114
            if [[ $scenario == mixed ]]; then
                [[ $ZENITY_PID == 900005 && $missing_probes == 2 ]] || exit 116
            fi
        else
            [[ $result == 0 && -z $ZENITY_PID && -z $PROGRESS_MONITOR_PID &&
                $probes == 1 && $pauses == 0 && $collections == 1 ]] || exit 115
        fi
    done
done
''', 'alive\ndirect\nfault\nfault\npinned TERM 900001\npinned KILL 900001\npinned KILL 900002\n'
                 'retained ZENITY_PID\nretained PROGRESS_MONITOR_PID\n'
                 'retained worker unknown\nretained worker 12345\nearly veto\ngroup veto\ncollected\ncollected\n'
                 'retried\nworker generation\n'),
            ('src/install-gui.sh', ('installer_helper_is_direct_child',), r'''
installer_helper_is_direct_child 900001 child
[[ $child == 12345 ]]
status=0
installer_helper_is_direct_child 900002 partial || status=$?
[[ $status == 1 && ! -v partial ]]
valid=$(<900001/stat)
for record in "${valid/#900001/9000010}" "${valid##*) }" "900001 (open ${valid##*) }"; do
    printf '%s\n' "$record" >900001/stat
    status=0
    installer_helper_is_direct_child 900001 partial || status=$?
    [[ $status == 2 && ! -v partial ]] || exit 125
done
printf '%s\n' "$valid" >900001/stat
printf 'direct\n'
''' + failed_split + r'''
status=0
installer_helper_is_direct_child 900001 partial || status=$?
[[ $status == 2 && ! -v partial ]]
''', 'direct\nfault\n'),
            ('tests/lib/test-runner.sh', ('test_runner_read_start_time',
                                          'test_runner_read_active_child_start_time',
                                          'test_runner_pid_has_group_identity'), r'''
test_runner_read_start_time leader 900001
test_runner_read_active_child_start_time child 900001 "$BASHPID"
[[ $leader == 12345 && $child == 12345 ]]
test_runner_pid_has_group_identity 900001 900001 '' 12345
test_runner_pid_has_group_identity 900001 900001 '' 67890 && exit 82
printf 'group\n'
''' + failed_split + r'''
test_runner_read_start_time partial 900001 && exit 89
test_runner_read_active_child_start_time partial 900001 "$BASHPID" && exit 90
test_runner_pid_has_group_identity 900001 900001 '' 123 && exit 91
[[ ! -v partial ]]
''', 'group\nfault\nfault\nfault\n'),
        ):
            with self.subTest(source=filename), tempfile.TemporaryDirectory(dir=self.root) as root:
                source = (PROJECT / filename).read_text(encoding='utf-8')
                if set(names) & {'process_directory_is_absent', 'process_threads_are_quiescent',
                                 'read_session_leader_start', 'read_direct_child_start'}:
                    source += (SOURCE_DIR / 'private-process-signals.sh').read_text(encoding='utf-8')
                program = r'''set -euo pipefail
leader=''
child=''
unset -v partial unknown unchanged
kill() { local IFS=' '; [[ $1 == -0 ]] || printf '%s\n' "$*"; }
mkdir 900003
for pid in 900001 900002; do
    mkdir "$pid"
    parent=$BASHPID
    [[ $pid == 900001 ]] || parent=$((BASHPID + 1))
    {
        printf '%s (ui) Z\nchild) S %s %s %s' "$pid" "$parent" "$pid" "$pid"
        printf ' 0%.0s' {1..15}
        printf ' 12345\n'
    } >"$pid/stat"
done
'''
                for name in names:
                    program += self.shell_function(source, name).replace('/proc/', './')
                # A trap can inherit the temporary IFS of an interrupted read.
                # Keep the mock call transcripts independent of that separator.
                settings = ['', 'IFS=', 'IFS=:']
                if filename == 'src/download-video-gui.sh':
                    # Unrelated read-only names must not redirect either child or prevent collection.
                    settings.append('readonly -a pids=(900003) starts=(12345)\nreadonly child_pid=900003')
                for setting in settings:
                    with self.subTest(setting=setting), tempfile.TemporaryDirectory(dir=root) as work:
                        result = subprocess.run(['bash', '-s'], input=program + setting + '\n' + checks, cwd=work,
                                                encoding='utf-8', capture_output=True, timeout=5)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(result.stderr, '')
                        self.assertEqual(result.stdout, expected_output)

        # Model a recycled number with the still-live test parent. A changed
        # generation must drain the last unterminated record without a wait
        # or a claim that the media was published.
        with tempfile.TemporaryDirectory() as work:
            log = Path(work) / 'log'
            log.write_bytes(b'YTDLP_PLAN|media|18|18|\nYTDLP_POSTPROCESS|started|FFmpegMetadata')
            start = int(Path('/proc/self/stat').read_bytes().rsplit(b') ', 1)[1].split()[19])
            self.assertGreater(start, 1)
            drained = subprocess.run(
                ['bash', str(SOURCE_DIR / 'progress-monitor.sh'), str(log), str(os.getpid()),
                 str(Path(work) / 'absent'), 'video', work, str(start - 1)],
                capture_output=True, timeout=4, check=False,
            )
            self.assertEqual((drained.returncode, drained.stderr), (0, b''))
            self.assertEqual(drained.stdout.splitlines(), [
                b'92', b'# Writing media metadata...', b'92', b'# Download ended before the final file was confirmed.',
            ])

        module = self.supervisor_module()
        predicates = []
        with self.subTest(source='private-process-supervisor.py'):
            self.check_procfs_predicates(vars(module))
        filename = 'private-process-signals.sh'
        for marker in ('PY_GROUP_ABSENT', 'PY_ESCALATE_OWNED'):
            code = self.embedded_signal_probe(marker)
            namespace = self.process_predicates(code, f'{filename}:{marker}')
            with self.subTest(source=filename, predicate=marker):
                self.check_procfs_predicates(namespace)
            predicates.append((filename, marker, namespace))
        worker = r'''import ctypes, os, sys, threading
def named_thread():
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(15, bytes.fromhex(sys.argv[1]), 0, 0, 0):
        os._exit(90)
    os.write(1, str(threading.get_native_id()).encode('ascii') + b'\n')
    if os.read(0, 1) != b'X':
        os._exit(91)
thread = threading.Thread(target=named_thread)
thread.start()
thread.join()
'''
        # Only a non-leader thread has this name. It is absent from /proc's
        # root PID inventory, so the fixture cannot poison unrelated suites.
        for name in (b'private-worker', b'name) S\nworker', 'révision'.encode(), ('a' * 14 + 'é').encode()):
            with self.subTest(name=name.hex()):
                child = subprocess.Popen(
                    [sys.executable, '-I', '-B', '-c', worker, name.hex()],
                    env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=True)
                self.processes.append(child)
                try:
                    self.assertTrue(select.select([child.stdout], [], [], 3)[0],
                                    'named thread did not publish readiness')
                    thread = int(child.stdout.readline())
                    self.assertNotEqual(thread, child.pid)
                    path = Path(f'/proc/{child.pid}/task/{thread}/stat')
                    raw = path.read_bytes()
                    self.assertEqual(raw.split(b' (', 1)[1].rsplit(b') ', 1)[0], name[:15])
                    expected = raw.rsplit(b') ', 1)[1].split()
                    self.assertEqual(int(expected[3]), child.pid)
                    self.assertGreater(int(expected[19]), 0)
                    if len(name) > 15:
                        with self.assertRaises(UnicodeDecodeError):
                            raw.decode('utf-8')
                    row = observer.process_row(path)
                    for key, index in (('parent', 1), ('group', 2), ('session', 3), ('start', 19)):
                        self.assertEqual(row[key], int(expected[index]))
                    rows = observer.snapshot()
                    self.assertIn(child.pid, rows)
                    self.assertNotIn(thread, rows, 'a thread is not a process-group leader')
                    foreign = observer.Observer(self.token + '-unrelated')
                    try:
                        self.assertFalse(foreign.sample()['live'])
                    finally:
                        foreign.close()
                    # An independent byte oracle validates the kernel identity.
                    # First exercise admission, so the former implementation
                    # fails on its real decoding error before any new helper.
                    with mock.patch.object(module, 'process_paths', return_value=[path]):
                        module.check_capabilities()
                        self.assertFalse(module.session_alive(-1),
                                         'foreign comm bytes vetoed an empty session')
                        self.assertTrue(module.session_alive(child.pid))
                    self.assertFalse(module.process_quiescent(thread, expected[19].decode('ascii')))
                    for filename, marker, namespace in predicates:
                        with self.subTest(source=filename, predicate=marker):
                            self.assertFalse(namespace['process_quiescent'](
                                thread, expected[19].decode('ascii')))
                            if 'process_fields' in namespace:
                                fields = namespace['process_fields'](thread)
                                self.assertEqual(fields[3], expected[3].decode('ascii'))
                                self.assertEqual(fields[19], expected[19].decode('ascii'))
                finally:
                    # Release only the attributed fixture after the verdict;
                    # no global signal or harness rescue is a successful stop.
                    child.communicate(b'X', timeout=3)
                    self.assertEqual(child.returncode, 0)

    def test_capability_refusal_diagnostic_excludes_private_exception_data(self):
        import errno

        module = self.supervisor_module()
        private = 'synthetic_private_capability_marker'
        custom = type(private, (OSError,), {})
        cases = [(PermissionError(errno.EACCES, private, f'/private/{private}'),
                  'PermissionError', str(errno.EACCES)),
                 (ProcessLookupError(errno.ESRCH, private), 'ProcessLookupError', str(errno.ESRCH)),
                 (FileNotFoundError(errno.ENOENT, private), 'FileNotFoundError', str(errno.ENOENT)),
                 (UnicodeDecodeError('utf-8', private.encode() + b'\xff', 0, 1, private),
                  'UnicodeDecodeError', 'none'),
                 (AttributeError(private), 'AttributeError', 'none'),
                 (IndexError(private), 'IndexError', 'none'),
                 (ValueError(private), 'ValueError', 'none'),
                 (custom(errno.EIO, private), 'OSError', str(errno.EIO)),
                 (custom(private, private), 'OSError', 'none'),
                 (custom(100000, private), 'OSError', 'none')]
        for error, kind, number in cases:
            for entrypoint in ('check', 'supervise'):
                with self.subTest(kind=kind, errno=number, entrypoint=entrypoint):
                    output = io.StringIO()
                    with mock.patch.object(module, 'check_capabilities', side_effect=error), \
                            mock.patch.object(sys, 'argv', ['supervisor', '--check-capabilities']), \
                            mock.patch.object(os, 'fork', side_effect=AssertionError(
                                'diagnostic refusal launched work')), redirect_stderr(output):
                        status = (module.main() if entrypoint == 'check'
                                  else module.supervise(['unused-command'], 1, .1))
                    self.assertEqual(status, 69)
                    self.assertNotIn(private, output.getvalue(),
                                     'capability diagnostic leaked private exception data')
                    self.assertEqual(output.getvalue(),
                                     'Error: required Linux process supervision capabilities are unavailable. '
                                     f'cause={kind} errno={number}\n')

        # Inspect the final process status, including Python's shutdown flush.
        program = r'''import errno, importlib.util, os, sys
spec = importlib.util.spec_from_file_location('supervisor', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
def deny():
    os.write(1, b'entered\n')
    raise PermissionError(errno.EACCES, 'synthetic-private')
module.check_capabilities = deny
if sys.argv[2] == 'missing':
    sys.stderr = None
elif sys.argv[2] == 'closed':
    sys.stderr.close()
sys.exit(module.supervise(['unused-command'], 1, .1))
'''
        for sink in ('normal', 'missing', 'closed', 'broken'):
            with self.subTest(stderr=sink), fixture_pipes() as (open_pipe, close_fd):
                stderr = subprocess.PIPE
                if sink == 'broken':
                    reader, stderr = open_pipe()
                    close_fd(reader)
                result = subprocess.run(
                    [sys.executable, '-IB', '-c', program, str(SOURCE_DIR / 'private-process-supervisor.py'), sink],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr, timeout=4, check=False)
                self.assertEqual(result.stdout, b'entered\n')
                self.assertEqual(result.returncode, 69)
                if sink == 'normal':
                    self.assertEqual(result.stderr,
                                     b'Error: required Linux process supervision capabilities are unavailable. '
                                     b'cause=PermissionError errno=13\n')
                else:
                    self.assertEqual(result.stderr, None if sink == 'broken' else b'')

    def test_waitid_failure_after_admission_keeps_consumer_supervised(self):
        child = self.child(slow=True)
        wrapper = self.root / 'waitid-denied.py'
        wrapper.write_text('''import errno, importlib.util, os, sys
spec = importlib.util.spec_from_file_location('supervisor', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
real_check = module.check_capabilities
first = []
def denied(kind, pid, options):
    error = PermissionError(errno.EACCES, 'waitid revoked after admission')
    if not first:
        first.append((kind, pid, options, error))
    raise error
def check():
    real_check()
    os.waitid = denied
module.check_capabilities = check
status = module.supervise([sys.executable, sys.argv[2]], 5, 1)
# A silent None and a caught waitid error can leave the same supervision state.
if first:
    kind, pid, options, error = first[0]
    trace = error.__traceback__
    if (kind == os.P_PID and options == (os.WEXITED | os.WNOHANG | os.WNOWAIT)
            and error.errno == errno.EACCES and trace is not None
            and trace.tb_frame.f_code is module.wait_until_collectible.__code__):
        print(pid)
sys.exit(status)
''')
        process = self.launch([sys.executable, '-I', '-B', str(wrapper),
                               str(SOURCE_DIR / 'private-process-supervisor.py'), str(child)])
        consumer = int(self.wait_file('ready', process))
        process.send_signal(signal.SIGTERM)
        self.wait_file('term', process)
        self.assertIsNone(process.poll())
        out, err = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 143, (out, err))
        self.assertEqual(out, f'{consumer}\n'.encode('ascii'),
                         'post-admission waitid denial not witnessed for the admitted consumer')
        self.assertTrue((self.root / 'last-access').exists())
        self.assertFalse((self.root / 'early-cleanup').exists())
        self.assertFalse(self.sample_consumers()['live'])

    def check_group_census(self, code, filename):
        # The signal-zero witness is a zombie. The observer is a separate
        # visible row, so losing its identity must not prove group absence.
        leader, observer_dir = Path('/proc/101'), Path('/proc/102')
        peer, vanished = Path('/proc/103'), Path('/proc/104')
        good = 'Z 1 101 101' + ' 0' * 15 + ' 14'
        foreign = 'R 0 0 0' + ' 0' * 15 + ' 15'
        for stage, replacement in (
                ('valid', ''), ('sid-only', '102 101'), ('pgid-only', '101 102'),
                ('reordered', ''),
                ('first', foreign.replace('R 0 0 0', 'R 0 -1 -1')),
                ('second', foreign.replace('R 0 0 0', 'R 0 1_2 0')), ('second', 'R 0 0 0'),
                ('member', good.replace('101 101', '101 +101')),
                ('member', good.replace('101 101', '0101 101')),
                ('last', good.replace('101 101', '101 ?')),
                ('last', good.replace('101 101', '102 102'))):
            with self.subTest(target=filename, stage=stage, row=replacement[:15]):
                success = stage in ('valid', 'sid-only', 'pgid-only', 'reordered')
                witnesses = (leader, peer) if stage == 'reordered' else (leader,)
                member = good.replace('101 101', replacement) if success and replacement else good
                foreign_reads, injected, checked = [], [], []

                def entries(directory):
                    if directory == Path('/proc'):
                        # The missing row must not hide either witness. Order is immaterial.
                        if stage == 'reordered' and not foreign_reads:
                            return [vanished, leader, peer, observer_dir]
                        return [*reversed(witnesses), observer_dir]
                    self.assertIn(directory, [item / 'task' for item in witnesses])
                    return [directory / directory.parent.name]

                def read(path, **_kwargs):
                    if stage == 'reordered' and path == vanished / 'stat':
                        injected.append(path)
                        raise FileNotFoundError(path)
                    if path == observer_dir / 'stat':
                        point = 'second' if foreign_reads else 'first'
                        foreign_reads.append(point)
                        row = foreign
                    else:
                        pid = path.parent.name
                        process = Path('/proc') / pid
                        self.assertIn(process, witnesses)
                        self.assertIn(path, (process / 'stat', process / 'task' / pid / 'stat'))
                        point = 'last' if len(foreign_reads) == 2 else 'member'
                        row = member
                        if point == 'last':
                            checked.append(path)
                    if point == stage and not injected:
                        injected.append(path)
                        row = replacement
                    return f'{path.parent.name} (fixture) {row}\n'

                with (mock.patch.object(sys, 'argv', [filename, '101']),
                      mock.patch.object(os, 'kill', return_value=None) as probe,
                      mock.patch.object(os, 'getpid', return_value=102),
                      mock.patch.object(Path, 'iterdir', entries),
                      mock.patch.object(Path, 'read_text', read),
                      self.assertRaises(SystemExit) as result):
                    exec(compile(code, filename, 'exec'), {})
                probe.assert_called_once_with(-101, 0)
                if success:
                    self.assertEqual(foreign_reads, ['first', 'second'])
                    if stage == 'reordered':
                        self.assertEqual(injected, [vanished / 'stat'])
                    # Compare inventories without order, then recheck in the
                    # original order. Each witness needs both task snapshots.
                    expected = []
                    for item in witnesses:
                        stat = item / 'stat'
                        task = item / 'task' / item.name / 'stat'
                        expected.extend((stat, stat, task, stat, task))
                    self.assertEqual(checked, expected)
                else:
                    self.assertEqual(injected, [(observer_dir if stage in ('first', 'second') else leader) / 'stat'])
                self.assertIs(type(result.exception.code), int)
                self.assertEqual(result.exception.code, 0 if success else 1)

    def embedded_signal_probe(self, marker, filename='private-process-signals.sh'):
        source = (SOURCE_DIR / filename).read_text(encoding='utf-8')
        opening = f"<<'{marker}'\n"
        self.assertEqual(source.count(opening), 1)
        return source.split(opening, 1)[1].split(f'\n{marker}\n', 1)[0]

    def test_installer_rechecks_the_child_record_after_pidfd_open(self):
        marker = 'PY_INSTALLER_TERM'
        code = compile(self.embedded_signal_probe(marker, 'install-gui.sh'), marker, 'exec')
        row = b'900001 (ui) Z\nchild) S 900000 900001 900001' + b' 0' * 15 + b' 12345\n'
        for record, status in ((row, 0), (row.replace(b'900001 (', b'9000010 ('), 2),
                               (row.replace(b'900000', b'900003'), 3), (row[:-1], 2)):
            with self.subTest(record=record):
                calls = mock.Mock()
                calls.bind.return_value = 91
                calls.read_record.return_value = io.BytesIO(record)
                with (mock.patch.object(sys, 'argv', ['-', '900001', '900000', '12345']),
                      mock.patch.object(os, 'getpid', return_value=900002),
                      mock.patch.object(os, 'getppid', return_value=900000),
                      mock.patch.object(os, 'pidfd_open', calls.bind),
                      mock.patch('builtins.open', calls.read_record),
                      mock.patch.object(signal, 'pidfd_send_signal', calls.send),
                      mock.patch.object(os, 'kill', calls.numeric),
                      mock.patch.object(os, 'close', calls.close)):
                    if status:
                        with self.assertRaises(SystemExit) as caught:
                            exec(code, {})
                        self.assertEqual(caught.exception.code, status)
                    else:
                        exec(code, {})
                expected = [mock.call.bind(900001), mock.call.read_record('/proc/900001/stat', 'rb')]
                if status == 0:
                    expected.append(mock.call.send(91, signal.SIGTERM))
                self.assertEqual(calls.method_calls, [*expected, mock.call.close(91)])

    def test_group_absence_and_escalation_agree_on_procfs_predicates(self):
        names = ('process_paths', 'process_stat', 'process_quiescent')

        def definitions(marker):
            tree = ast.parse(self.embedded_signal_probe(marker), filename=marker)
            shared = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
            self.assertCountEqual([node.name for node in shared], names, marker)
            return {node.name: node for node in shared}

        absence = definitions('PY_GROUP_ABSENT')
        escalation = definitions('PY_ESCALATE_OWNED')
        for name in names:
            self.assertTrue(ast.compare(absence[name], escalation[name]), name)

    def test_group_absence_wrappers_forward_only_their_own_group_and_probe_status(self):
        # Distinguish each PGID from both leader PIDs and the other wrapper's PGID.
        checks = r'''
WORKER_PGID=7310 DOWNLOAD_WORKER_PGID=7311 WORKER_PID=8017 DOWNLOAD_WORKER_PID=8018
python3() {
    printf 'probe %s %s\n' "$#" "$*"
    cat >>probe
    return "$status"
}
for group in '' 0 12x 4242 65535; do
    printf -v "$2" '%s' "$group"
    for status in 0 1 127; do
        result=0
        "$1" || result=$?
        printf 'status %s\n' "$result"
    done
done
'''
        expected = ['status 1'] * 9
        for group in (4242, 65535):
            for status in (0, 1, 127):
                expected.extend([f'probe 5 -I -S -B - {group}', f'status {status}'])
        for filename, wrapper, variable in (
                ('download-video.sh', 'download_group_is_absent', 'DOWNLOAD_WORKER_PGID'),
                ('download-video-gui.sh', 'worker_group_is_absent', 'WORKER_PGID')):
            with self.subTest(target=wrapper), tempfile.TemporaryDirectory(dir=self.root) as work:
                result = subprocess.run(['bash', '-s', '--', wrapper, variable], cwd=work,
                                        input=self.source_without_main(filename) + checks,
                                        text=True, capture_output=True, timeout=5)
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                self.assertEqual(result.stdout.splitlines(), expected)
                probe = self.embedded_signal_probe('PY_GROUP_ABSENT') + '\n'
                self.assertEqual((Path(work) / 'probe').read_text(), probe * 6)

    def test_group_absence_rechecks_session_after_esrch(self):
        # The original PGID can disappear while another group in the same
        # session still owns a consumer. This fallback has no authenticated leader.
        filename = 'private-process-signals.sh'
        code = compile(self.embedded_signal_probe('PY_GROUP_ABSENT'), filename, 'exec')
        observer_dir, member = Path('/proc/102'), Path('/proc/103')
        for case, error, status, scans in (
                ('survivor', errno.ESRCH, 1, 1), ('late', errno.ESRCH, 1, 2),
                ('late-zombie', errno.ESRCH, 1, 2), ('lost-zombie', errno.ESRCH, 1, 2),
                ('empty', errno.ESRCH, 0, 2), ('unreadable', errno.ESRCH, 1, 2),
                ('positive-empty', None, 1, 1), ('refused', errno.EPERM, 1, 0),
                ('probe-error', errno.EIO, 1, 0)):
            with self.subTest(case=case):
                visits, reads = [], []
                zombie = case in ('late-zombie', 'lost-zombie')

                task = member / 'task' / member.name

                def entries(directory):
                    if directory == member / 'task':
                        self.assertTrue(zombie)
                        return [task]
                    self.assertEqual(directory, Path('/proc'))
                    visits.append(directory)
                    present = (case == 'survivor' or (case == 'lost-zombie' and len(visits) == 1)
                               or (case in ('late', 'late-zombie') and len(visits) == 2))
                    return [observer_dir, member] if present else [observer_dir]

                def read(path, **_kwargs):
                    self.assertIn(path, (observer_dir / 'stat', member / 'stat', task / 'stat'))
                    reads.append(path)
                    if case == 'unreadable' and len(visits) == 2:
                        raise PermissionError(errno.EACCES, 'fixture read refused')
                    row = 'R 1 102 102'
                    if path.parent != observer_dir:
                        if case == 'lost-zombie' and len(visits) == 2:
                            raise FileNotFoundError(errno.ENOENT, 'fixture member gone')
                        row = 'Z 1 103 101' if zombie else 'S 1 103 101'
                    return f'{path.parent.name} (fixture) {row}' + ' 0' * 15 + ' 14\n'

                failure = OSError(error, 'fixture probe') if error is not None else None
                with (mock.patch.object(sys, 'argv', [filename, '101']),
                      mock.patch.object(os, 'kill', return_value=None, side_effect=failure) as probe,
                      mock.patch.object(os, 'getpid', return_value=102),
                      mock.patch.object(Path, 'iterdir', entries),
                      mock.patch.object(Path, 'read_text', read),
                      self.assertRaises(SystemExit) as result):
                    exec(code, {})
                probe.assert_called_once_with(-101, 0)
                self.assertIs(type(result.exception.code), int)
                self.assertEqual(result.exception.code, status)
                self.assertEqual(len(visits), scans)
                expected = [observer_dir / 'stat'] * scans
                if case in ('survivor', 'late'):
                    # Initial match followed by process_quiescent revalidating the leader.
                    expected.extend([member / 'stat'] * 2)
                elif zombie:
                    # Reject either change at the second scan, before rechecking witnesses.
                    position = 1 if case == 'lost-zombie' else 2
                    expected[position:position] = [member / 'stat'] + [member / 'stat', task / 'stat'] * 2
                self.assertEqual(reads, expected)

    def test_group_quiescence_rejects_fork_after_enumeration(self):
        program = '''import os, sys
report, trigger, release = map(int, sys.argv[1:])
if os.fork():
    os._exit(23)
os.write(report, ("A " + str(os.getpid()) + "\\n").encode())
# EOF on a failed barrier must not start an unregistered child.
if os.read(trigger, 1) != b'F':
    os._exit(0)
if os.fork():
    os._exit(0)
os.write(report, ("B " + str(os.getpid()) + "\\n").encode())
os.read(release, 1)
os._exit(0)
'''

        def fields(pid):
            raw = Path(f'/proc/{pid}/stat').read_bytes()
            return raw.rsplit(b') ', 1)[1].decode('ascii').split()

        def record(fd, label):
            self.assertTrue(select.select([fd], [], [], 3)[0], f'no {label} readiness record')
            parts = os.read(fd, 100).split()
            self.assertEqual(len(parts), 2, parts)
            self.assertEqual(parts[0], label.encode())
            return int(parts[1])

        def assert_refuses_late_fork(code, filename, expected_inventories, *, session_probe=False):
            # EOF releases the retained children after the verdict.
            with fixture_pipes() as (open_pipe, close_fd):
                report_read, report_write = open_pipe()
                trigger_read, trigger_write = open_pipe()
                release_read, release_write = open_pipe()
                process = subprocess.Popen(
                    [sys.executable, '-B', '-c', program, str(report_write),
                     str(trigger_read), str(release_read)],
                    env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                    pass_fds=(report_write, trigger_read, release_read),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
                self.processes.append(process)
                for fd in (report_write, trigger_read, release_read):
                    close_fd(fd)
                orphan = self.remember_adoptee(record(report_read, 'A'))
                if session_probe:
                    # Match the timed helper's unreaped direct-child SID pin.
                    deadline = time.monotonic() + 3
                    while True:
                        leader = os.waitid(os.P_PID, process.pid,
                                           os.WEXITED | os.WNOHANG | os.WNOWAIT)
                        if leader is not None:
                            break
                        self.assertLess(time.monotonic(), deadline, 'leader did not exit')
                        time.sleep(.005)
                    self.assertEqual(leader.si_status, 23)
                else:
                    self.assertEqual(process.wait(timeout=3), 23)
                    self.assertFalse(Path(f'/proc/{process.pid}').exists(), 'leader must be gone')
                real_iterdir = Path.iterdir
                inventories = 0
                late_child = None

                def enumerate_then_fork(path):
                    nonlocal inventories, late_child
                    snapshot = list(real_iterdir(path))
                    if path != Path('/proc'):
                        return iter(snapshot)
                    # This oracle isolates its real, pinned fixture participants.
                    # Unrelated procfs failures have separate conservative-refusal
                    # coverage and must not mask the single-inventory mutant.
                    participants = {str(os.getpid()), str(process.pid), str(orphan), str(late_child)}
                    snapshot = [entry for entry in snapshot if entry.name in participants]
                    inventories += 1
                    if inventories == 1:
                        self.assertIn(Path(f'/proc/{orphan}'), snapshot)
                        # Only scheduling is controlled: freeze real directory
                        # entries, fork, then let production read real stat data.
                        os.write(trigger_write, b'F')
                        late_child = self.remember_adoptee(record(report_read, 'B'))
                        self.assertNotIn(Path(f'/proc/{late_child}'), snapshot)
                        deadline = time.monotonic() + 3
                        while fields(orphan)[0] != 'Z':
                            self.assertLess(time.monotonic(), deadline, 'orphan did not exit')
                            time.sleep(.005)
                    elif inventories == 2:
                        self.assertIn(Path(f'/proc/{late_child}'), snapshot, 'late child absent from second real inventory')
                    return iter(snapshot)

                with mock.patch.object(Path, 'iterdir', enumerate_then_fork), \
                        mock.patch.object(sys, 'argv', ['probe', str(process.pid)]):
                    if session_probe:
                        namespace = {'__name__': 'supervision_probe'}
                        exec(compile(code, filename, 'exec'), namespace)
                        verdict = int(namespace['session_alive'](process.pid))
                    else:
                        try:
                            exec(compile(code, filename, 'exec'), {})
                        except SystemExit as result:
                            verdict = 0 if result.code is None else result.code
                            self.assertTrue(isinstance(verdict, int) and verdict in (0, 1),
                                            'group predicate returned an unexpected exit status')
                        else:
                            self.fail('production group predicate did not exit')

                self.assertIsNotNone(late_child, 'production never reached the fork barrier')
                self.assertEqual(inventories, expected_inventories)
                zombie = fields(orphan)
                witness = fields(late_child)
                self.assertEqual(zombie[0], 'Z')
                self.assertEqual(int(zombie[1]), os.getpid(), 'test must retain the zombie')
                if session_probe:
                    self.assertEqual(fields(process.pid)[0], 'Z', 'session leader must stay pinned')
                self.assertNotIn(witness[0], ('Z', 'X'))
                self.assertEqual((int(witness[2]), int(witness[3])), (process.pid, process.pid))
                inherited = os.stat(f'/proc/{late_child}/fd/{release_read}')
                held_pipe = os.fstat(release_write)
                self.assertEqual((inherited.st_dev, inherited.st_ino),
                                 (held_pipe.st_dev, held_pipe.st_ino))
                os.kill(-process.pid, 0)
                self.assertNotEqual(verdict, 0, 'group predicate accepted a live late-fork child')

        filename = 'private-process-signals.sh'
        code = self.embedded_signal_probe('PY_GROUP_ABSENT')
        self.check_group_census(code, filename)
        guard = '    repeated = quiescent_members(number)\n'
        witnesses = '    for path, start in zombies:\n'
        self.assertEqual(code.count(guard), 1)
        self.assertEqual(code.count(witnesses), 1)
        start, end = code.index(guard), code.index(witnesses)
        self.assertLess(start, end)
        mutant = code[:start] + code[end:]
        with self.subTest(target=filename, second_inventory=True):
            assert_refuses_late_fork(code, filename, 2)
        with self.subTest(target=filename, second_inventory=False):
            with self.assertRaisesRegex(self.failureException, 'accepted a live late-fork child'):
                assert_refuses_late_fork(mutant, filename, 1)

        filename = 'private-process-supervisor.py'
        code = (SOURCE_DIR / filename).read_text()
        guard = 'for observation in range(2):'
        self.assertEqual(code.count(guard), 1)
        mutant = code.replace(guard, 'for observation in range(1):', 1)
        with self.subTest(target=filename, second_inventory=True):
            assert_refuses_late_fork(code, filename, 2, session_probe=True)
        with self.subTest(target=filename, second_inventory=False):
            with self.assertRaisesRegex(self.failureException, 'accepted a live late-fork child'):
                assert_refuses_late_fork(mutant, filename, 1, session_probe=True)

    def test_session_presence_refuses_unreadable_foreign_stat(self):
        import errno

        code = (SOURCE_DIR / 'private-process-supervisor.py').read_text()
        guard = '                except FileNotFoundError:\n                    continue'
        self.assertEqual(code.count(guard), 1)
        mutant = code.replace(
            guard, '                except (FileNotFoundError, ProcessLookupError):\n                    continue', 1)
        anchor = self.launch([sys.executable, '-B', '-c', 'import os; os._exit(23)'])
        deadline = time.monotonic() + 3
        while os.waitid(os.P_PID, anchor.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
            self.assertLess(time.monotonic(), deadline, 'quiet SID anchor did not exit')
            time.sleep(.005)
        anchor_stat = Path(f'/proc/{anchor.pid}/stat')
        foreign_stat = Path(f'/proc/{os.getppid()}/stat')
        real_read_text = Path.read_text
        anchor_row = real_read_text(anchor_stat).rsplit(') ', 1)[1].split()
        foreign_row = real_read_text(foreign_stat).rsplit(') ', 1)[1].split()
        self.assertEqual(anchor_row[0], 'Z')
        self.assertNotEqual(int(foreign_row[3]), anchor.pid, 'foreign witness belongs to the fixture SID')

        def require_conservative_refusal(source, expected_reads):
            namespace = {'__name__': 'supervision_probe'}
            exec(compile(source, 'private-process-supervisor.py', 'exec'), namespace)
            # Both directory entries and the pinned zombie remain real. Fix the
            # view so another procfs refusal cannot mask the error-handling mutant.
            namespace['process_paths'] = lambda: [foreign_stat, anchor_stat]
            deadline = time.monotonic() + 3
            while not namespace['process_quiescent'](str(anchor.pid), anchor_row[19]):
                self.assertLess(time.monotonic(), deadline, 'SID anchor tasks did not become quiescent')
                time.sleep(.005)
            injected = []

            def unreadable(path, *args, **kwargs):
                if path == foreign_stat:
                    injected.append(path)
                    raise ProcessLookupError(errno.ESRCH, 'controlled unrelated procfs disappearance')
                return real_read_text(path, *args, **kwargs)

            with mock.patch.object(Path, 'read_text', unreadable):
                alive = namespace['session_alive'](anchor.pid)
            self.assertEqual(len(injected), expected_reads, 'foreign stat refusal was not exercised')
            self.assertTrue(alive, 'unreadable foreign stat was accepted as an absent session')

        require_conservative_refusal(code, 1)
        with self.assertRaisesRegex(self.failureException, 'unreadable foreign stat was accepted as an absent session'):
            require_conservative_refusal(mutant, 2)

    def test_private_request_binds_admission_and_complete_read(self):
        source = self.source_without_main('download-video.sh')
        read_site = '        line = request.readline()\n'
        self.assertEqual(source.count(read_site), 1)
        end_site = '\nPY_PRIVATE_REQUEST\n'
        self.assertEqual(source.count(end_site), 1)
        late_failure = '''
with open("reached", "wb") as receipt:
    receipt.write(record)
raise SystemExit(1)'''
        request = self.root / 'request'
        replacement = self.root / 'replacement'
        proof = self.root / 'reached'
        url = b'https://fixture.invalid/original'
        suffix = '\nparse_arguments --url-file request\nresolve_requested_url\nprintf "%s" "$URL"\n'
        switch = '''        os.replace("replacement", "request")
        with open("reached", "wb") as receipt:
            receipt.write(b"switched")
'''
        interrupted = '''        prefix = request.read(24)
        with open("reached", "wb") as receipt:
            receipt.write(prefix)
        raise OSError("private-read-error")
'''
        shortened = '''        os.truncate("request", 24)
        with open("reached", "wb") as receipt:
            receipt.write(b"short")
'''
        for name, payload, hook, expected, marker in (
            ('unterminated', url, '', url, None),
            ('switched', url + b'\n', switch, url, b'switched'),
            ('read failure', url + b'\n', interrupted, None, url[:24]),
            ('short', url + b'\n', shortened, None, b'short'),
            ('late failure', url + b'\n', late_failure, None, url + b'\x1f'),
            ('two lines', url + b'\n\n', '', None, None),
        ):
            with self.subTest(case=name):
                proof.unlink(missing_ok=True)
                request.write_bytes(payload)
                request.chmod(0o600)
                replacement.write_bytes(b'https://fixture.invalid/replacement\n')
                replacement.chmod(0o644)
                site = end_site if name == 'late failure' else read_site
                script = source.replace(site, hook + site) + suffix
                result = subprocess.run(['bash', '-s'], input=script.encode(), cwd=self.root,
                                        env=dict(PATH=os.defpath, HOME=str(self.root)), capture_output=True, timeout=10)
                if marker is not None:
                    self.assertEqual(proof.read_bytes(), marker)
                if name == 'switched':
                    self.assertFalse(replacement.exists())
                    self.assertTrue(request.read_bytes().endswith(b'/replacement\n'))
                if name == 'short':
                    self.assertEqual(request.read_bytes(), url[:24])
                if expected is not None:
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b''))
                else:
                    reason = (b'unable to read the complete URL file.' if hook
                              else b'the URL file must contain exactly one line.')
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (2, b'', b'Error: ' + reason + b'\n'))

        request.write_bytes(url)
        for label, probe, code, message in (
            ('missing dependency', 'command() { [[ $1 != -v || $2 != python3 ]] && builtin command "$@"; }',
             127, b'[DEPENDENCY_MISSING]'),
            ('missing terminator', 'python3() { printf "%s" "https://fixture.invalid/missing"; }',
             2, b'unable to read the complete URL file.'),
        ):
            with self.subTest(case=label):
                result = subprocess.run(['bash', '-s'], input=(source + '\n' + probe + suffix).encode(),
                                        cwd=self.root, env=dict(PATH=os.defpath, HOME=str(self.root)),
                                        capture_output=True, timeout=10)
                self.assertEqual((result.returncode, result.stdout), (code, b''))
                self.assertIn(message, result.stderr)
                self.assertNotIn(b'fixture.invalid', result.stderr)

    def test_admitted_request_stays_local_under_inherited_export(self):
        request = self.root / 'request'
        request.write_bytes(b'https://fixture.invalid/synthetic\n')
        request.chmod(0o600)
        entries = {
            'download-video.sh': 'parse_arguments --url-file "$1"\nresolve_requested_url\nset +x\n[[ $URL_HOST == fixture.invalid ]] || exit 87',
            'download-video-gui.sh': '''
request_file=$1
run_zenity_capture() { ZENITY_STATUS=0; IFS= read -r "$1" <"$request_file"; }
select_url URL
set +x''',
        }
        observe = r'''
[[ $URL == https://fixture.invalid/synthetic ]] || exit 89
printf 'admitted\n'
exec bash -c '[[ -z ${URL+x} && -z ${URL_HOST+x} ]]'
'''
        for name, admit in entries.items():
            exported = dict(URL='unused')
            before = '[[ ${URL-} == unused ]]'
            if name == 'download-video.sh':
                exported['URL_HOST'] = 'unused.invalid'
                before = '[[ ${URL-} == unused && ${URL_HOST-} == unused.invalid ]]'
            for inherited, precondition in (
                (exported, before),
                (dict(SHELLOPTS='allexport'), '[[ $- == *a* ]]'),
                (dict(SHELLOPTS='xtrace'), '[[ $- == *x* ]]'),
                (dict(SHELLOPTS='allexport:xtrace'), '[[ $- == *a* && $- == *x* ]]'),
            ):
                with self.subTest(entry=name, inherited=inherited.get('SHELLOPTS', 'export')):
                    script = precondition + ' || exit 88\n' + self.source_without_main(name) + '\n' + admit + observe
                    result = subprocess.run(['bash', '-s', '--', request], input=script.encode(),
                                            env=dict(PATH=os.defpath, HOME=str(self.root), **inherited),
                                            timeout=5, capture_output=True)
                    self.assertEqual(result.stdout, b'admitted\n')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(b'fixture.invalid' in result.stderr, 'request present in the shell trace')

    def test_engine_normalizes_existing_record_under_inherited_noclobber(self):
        media = self.root / 'media'
        media.touch()
        record = self.root / 'record'
        record.write_text('./media\n', encoding='utf-8')
        script = ('[[ $- == *C* ]] || exit 91\n' + self.source_without_main('download-video.sh')
                  + '\nnormalize_path_record "$1" "$PWD"\n')
        result = subprocess.run(['bash', '-s', '--', record], input=script, text=True, cwd=self.root,
                                env=dict(PATH=os.defpath, HOME=str(self.root), SHELLOPTS='noclobber'),
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(record.read_bytes(), f'{media.resolve()}\n'.encode())

    def test_engine_reports_path_record_normalization_failures(self):
        media = self.root / 'media'
        media.touch()
        record = self.root / 'record'
        script = self.source_without_main('download-video.sh') + r"""
OUTPUT_DIR=$PWD
PATH_RECORD_FD_PATH=$1
# Force an open failure only after normal engine startup clears noclobber.
if [[ $2 == refuse ]]; then set -C; fi
normalize_successful_path_record
"""
        for mode, status in (('normal', 0), ('invalid', 1), ('refuse', 13)):
            with self.subTest(mode=mode):
                original = b'./missing\n' if mode == 'invalid' else b'./media\n'
                record.write_bytes(original)
                result = subprocess.run(['bash', '-s', '--', record, mode], input=script, text=True, cwd=self.root,
                                        env=dict(PATH=os.defpath, HOME=str(self.root)), capture_output=True, timeout=5)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(result.stdout, '')
                if status:
                    message = ('yt-dlp did not report a valid final media path inside the destination directory.'
                               if status == 1 else 'unable to normalize the final media path record.')
                    self.assertIn(f'Error: {message}', result.stderr.splitlines())
                    self.assertEqual(record.read_bytes(), original)
                else:
                    self.assertEqual(result.stderr, '')
                    self.assertEqual(record.read_bytes(), f'{media.resolve()}\n'.encode())

    def test_sentinel_resets_noglob_from_bash_startup(self):
        # The sentinel runs a fresh noninteractive shell after the engine
        # reset its own options. Bound the broken case at the first literal
        # procfs pattern instead of leaving an orphaned sentinel behind.
        startup = self.root / 'startup'
        startup.write_text(r'''
set -fC
GLOBIGNORE='*'
sleep() {
    if [[ ${inventory_self_seen-} == false && ${process_path-} == '/proc/[1-9]*/stat' ]]; then
        exit 91
    fi
    command sleep "$@"
}
''', encoding='utf-8')
        script = self.source_without_main('download-video.sh') + r'''
OUTPUT_LOCK_ROOT=$PWD
REUSE_CURRENT_SESSION=false
trap cleanup EXIT
export BASH_ENV=$PWD/startup
run_supervised_command true
exit "$DOWNLOAD_STATUS"
'''
        result = subprocess.run(['bash', '-s'], input=script.encode(), cwd=self.root,
                                env=dict(PATH=os.defpath, HOME=str(self.root)), capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b'', b''))

    def test_supervised_commands_stay_in_the_group_of_their_shell(self):
        # Every Bash that loads BASH_ENV with monitor active adds one m. A
        # skipped startup file must fail instead of hiding a missing reset.
        (self.root / 'startup').write_text('set -m\nexport MONITORS+=${-//[!m]/}\n', encoding='ascii')
        # The command replaces its shell, so observing it alone cannot tell
        # whether job control put the earlier marker publication in a new group.
        move = self.root / 'mv'
        move.write_text('''#!/usr/bin/python3 -IS
import os, sys
with open("marker-group", "x", encoding="ascii") as output:
    print(os.environ.get("MONITORS"), os.getpgrp() == os.getpgid(os.getppid()), file=output)
os.execv("/usr/bin/mv", sys.argv)
''', encoding='ascii')
        move.chmod(0o700)
        env = dict(PATH=f'{self.root}:{os.defpath}', HOME=str(self.root))

        def check_marker(monitors):
            observed = self.root / 'marker-group'
            record = observed.read_text(encoding='ascii')
            observed.unlink()
            self.assertEqual(record, f'{monitors} True\n')

        engine = self.source_without_main('download-video.sh')
        aria2 = re.search(r"(bash -c '[^']*' bash) \\\n +aria2c ", engine)[1]
        probe = ("import os, sys; sys.exit(22 if os.environ.get('MONITORS') != sys.argv[1] "
                 "else 23 + (os.getpgrp() != os.getpgid(os.getppid())))")
        for name, launcher, shells in (('sentinel', 'run_supervised_command', 'mm'),
                                       ('yt-dlp', 'run_supervised_ytdlp', 'mmm'),
                                       ('aria2c', f'run_supervised_command {aria2}', 'mmm')):
            with self.subTest(launcher=name):
                script = engine + f'''
OUTPUT_LOCK_ROOT=$PWD
REUSE_CURRENT_SESSION=false
trap cleanup EXIT
export BASH_ENV=$PWD/startup
{launcher} python3 -I -S -c "$1" {shells}
exit "$DOWNLOAD_STATUS"
'''
                result = subprocess.run(['bash', '-s', '--', probe], input=script.encode(), cwd=self.root,
                                        env=env,
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 23, result.stderr)
                check_marker('mm')

        gui = self.source_without_main('download-video-gui.sh')
        for label, source, variable in (('ready', engine, 'DOWNLOAD_READY_FILE'), ('gui', gui, 'PGID_FILE')):
            with self.subTest(marker=label):
                code, = re.findall(r"bash -c '([^']*)' bash " + re.escape('"${' + variable + '}"'), source)
                result = subprocess.run(['bash', '-c', code, 'bash', label, 'true'], cwd=self.root,
                                        env=dict(env, BASH_ENV=str(self.root / 'startup')),
                                        start_new_session=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                check_marker('m')

    def test_procfs_inventory_survives_inherited_noglob(self):
        # Both the entry point and the separate sentinel shell must see self.
        inventory = '''for task in /proc/[0-9]*/stat; do
    if [[ $task == /proc/$$/stat ]]; then exit 0; fi
done
exit 92'''
        for name in ('download-video.sh', 'download-video-gui.sh'):
            for setup in ("GLOBIGNORE='*'", "readonly GLOBIGNORE=''"):
                with self.subTest(entry=name, setup=setup):
                    entry = self.root / name
                    entry.write_text(f"[[ $- == *f* ]] || exit 91\n{setup}\n" + self.source_without_main(name)
                                     + '\n(\n' + inventory + '\n) || exit 93\nexec bash -c "$1"\n',
                                     encoding='utf-8')
                    result = subprocess.run(['bash', str(entry), inventory], timeout=5,
                                            env=dict(os.environ, SHELLOPTS='noglob'), capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_bash_quiescence_rejects_fork_after_enumeration(self):
        producer = '''import os, sys
from pathlib import Path
root = Path(sys.argv[1])
report, trigger, release = map(int, sys.argv[2:])
if os.fork():
    os._exit(23)
(root / 'a').write_text(str(os.getpid()))
os.write(report, (str(os.getpid()) + "\\n").encode())
# EOF on a failed barrier must not start an unregistered child.
if os.read(trigger, 1) != b'F':
    os._exit(0)
if os.fork():
    os._exit(0)
os.write(report, (str(os.getpid()) + "\\n").encode())
os.read(release, 1)
os._exit(0)
'''
        wrapper = '''#!/bin/bash
source "${ORACLE_ROOT}/definitions.sh"
set +e
ORACLE_FIRED=false
ORACLE_LATE_PID=''
oracle_participant() {
    [[ $1 == /proc/"$BASHPID"/stat || $1 == /proc/"$ORACLE_FIRST_PID"/stat ||
        ( -n $ORACLE_LATE_PID && $1 == /proc/"$ORACLE_LATE_PID"/stat ) ]]
}
mapfile() {
    local oracle_path=${process_path:-}
    [[ $ORACLE_MODE == sentinel ]] || oracle_path=${process_dir:-}/stat
    if [[ ${ORACLE_FIRED:-false} != true && $# == 5 && $1 == -d && -z $2 &&
        $3 == -n && $4 == 1 && $5 == process_stat &&
        ${oracle_path} == /proc/"$ORACLE_FIRST_PID"/stat ]]; then
        ORACLE_FIRED=true
        # The caller's glob has expanded. Delay the real stat read until A
        # has forked B and become an unreaped zombie; never fabricate fields.
        printf 'barrier %s %s\\n' "$BASHPID" "$oracle_initial_wait_pid" >&"$ORACLE_EVENTS_FD"
        builtin read -r -u "$ORACLE_ACK_FD" ORACLE_LATE_PID || exit 93
        [[ $ORACLE_LATE_PID =~ ^[1-9][0-9]*$ ]] || exit 93
    fi
    builtin mapfile "$@" || return 1
    if [[ ${observation:-} == [12] && -n $ORACLE_LATE_PID && ${oracle_path} == /proc/"$ORACLE_LATE_PID"/stat &&
        ${5:-} == process_stat && ! -e $ORACLE_ROOT/observed ]]; then
        [[ ${process_stat[0]-} == "$ORACLE_LATE_PID ("*$'\\n' ]] || exit 94
        printf '%s' "$observation" >"$ORACLE_ROOT/observed" || exit 94
    fi
}
if [[ $ORACLE_MODE == gui ]]; then
    WORKER_IDENTITY_TOKEN=bash-fork-oracle-token
    YTDLP_ARIA2_GUI_WORKER_TOKEN=$WORKER_IDENTITY_TOKEN setsid python3 \
        "$ORACLE_ROOT/producer.py" "$ORACLE_ROOT" "$ORACLE_REPORT_FD" \
        "$ORACLE_TRIGGER_FD" "$ORACLE_RELEASE_FD" &
else
    python3 "$ORACLE_ROOT/producer.py" "$ORACLE_ROOT" "$ORACLE_REPORT_FD" \
        "$ORACLE_TRIGGER_FD" "$ORACLE_RELEASE_FD" &
fi
command_pid=$!
readonly oracle_initial_wait_pid=$command_pid
command_status=0
wait "$command_pid" || command_status=$?
builtin read -r -u "$ORACLE_ACK_FD" ORACLE_FIRST_PID || exit 93
[[ $ORACLE_FIRST_PID == "$(<"$ORACLE_ROOT/a")" ]] || exit 93
# Inject after the command status is collected. Observe the actual fallback
# independently of the status and the inventory oracle.
python3() {
    if [[ $# == 5 && $4 == -c && $5 == *time.sleep* ]]; then
        [[ $1 == -I && $2 == -S && $3 == -B ]] || exit 96
        [[ $(<"$ORACLE_ROOT/timer") == failed ]] || exit 95
        command python3 "$@" || exit 97
        printf 'fallback' >"$ORACLE_ROOT/fallback" || exit 98
    else
        command python3 "$@"
    fi
}
sleep() {
    [[ $# == 1 && $1 == 0.1 ]] || exit 99
    printf 'failed' >"$ORACLE_ROOT/timer" || exit 98
    return 73
}
case $ORACLE_MODE in
    engine)
        REUSE_CURRENT_SESSION=true
        DOWNLOAD_SESSION_ID=$BASHPID
        DOWNLOAD_WORKER_PID=$command_pid
        DOWNLOAD_WORKER_START_TIME=''
        DOWNLOAD_WORKER_PGID=''
        status=0
        wait_for_download_exit 1 || status=$?
        printf 'verdict %s %s %s\\n' "$status" "$DOWNLOAD_SESSION_ID" "$DOWNLOAD_WORKER_PID" >&"$ORACLE_EVENTS_FD"
        ;;
    gui)
        WORKER_PID=$command_pid
        WORKER_PID_START_TIME=1
        WORKER_PGID=$command_pid
        WORKER_PGID_START_TIME=1
        status=0
        wait_for_worker_exit 1 || status=$?
        printf 'verdict %s %s %s\\n' "$status" "$WORKER_PGID" "$WORKER_PID" >&"$ORACLE_EVENTS_FD"
        ;;
    sentinel)
        sleep() {
            local oracle_ack=''
            printf 'verdict 1 %s\\n' "$$" >&"$ORACLE_EVENTS_FD"
            builtin read -r -u "$ORACLE_ACK_FD" oracle_ack
            [[ $# == 1 && $1 == 0.1 ]] || exit 99
            printf 'failed' >"$ORACLE_ROOT/timer" || exit 98
            return 73
        }
        set -e
        trap 'printf "exit %s\\n" "$?" >&"$ORACLE_EVENTS_FD"' EXIT
        source "$ORACLE_ROOT/sentinel.sh"
        ;;
esac
'''

        def record(fd):
            self.assertTrue(select.select([fd], [], [], 5)[0], 'Bash oracle barrier timed out')
            return os.read(fd, 256)

        def reported_child(fd):
            packet = record(fd)
            self.assertTrue(re.fullmatch(rb'[1-9][0-9]*\n', packet) is not None,
                            'Bash fork oracle received an invalid child PID')
            return self.remember_adoptee(int(packet))

        def fields(pid):
            raw = Path(f'/proc/{pid}/stat').read_bytes()
            return raw.rsplit(b') ', 1)[1].decode('ascii').split()

        def check_completion(mode, code, *, second_inventory, token_veto=False):
            root = self.root / f'{mode}-{len(self.processes)}'
            root.mkdir()
            (root / 'producer.py').write_text(producer)
            (root / 'probe.sh').write_text(wrapper)
            (root / 'definitions.sh').write_text('' if mode == 'sentinel' else code, encoding='utf-8')
            (root / 'sentinel.sh').write_text(code if mode == 'sentinel' else '', encoding='utf-8')
            process = None

            def collect_process():
                if process is not None:
                    process.communicate(timeout=5)

            # Release the pipes before collecting the child, including on failure.
            with fixture_pipes(collect_process) as (open_pipe, close_fd):
                report_read, report_write = open_pipe()
                trigger_read, trigger_write = open_pipe()
                release_read, release_write = open_pipe()
                events_read, events_write = open_pipe()
                ack_read, ack_write = open_pipe()
                process = subprocess.Popen(
                    ['bash', str(root / 'probe.sh')],
                    env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token,
                             ORACLE_ROOT=str(root), ORACLE_MODE=mode,
                             ORACLE_REPORT_FD=str(report_write), ORACLE_TRIGGER_FD=str(trigger_read),
                             ORACLE_RELEASE_FD=str(release_read), ORACLE_EVENTS_FD=str(events_write),
                             ORACLE_ACK_FD=str(ack_read)),
                    pass_fds=(report_write, trigger_read, release_read, events_write, ack_read),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
                self.processes.append(process)
                for fd in (report_write, trigger_read, release_read, events_write, ack_read):
                    close_fd(fd)
                orphan = reported_child(report_read)
                # The departed leader can precede its child's readiness write.
                # Begin enumeration only after the witness has published it.
                os.write(ack_write, f'{orphan}\n'.encode('ascii'))
                barrier = re.fullmatch(rb'barrier %d ([1-9][0-9]*)\n' % process.pid, record(events_read))
                if barrier is None:
                    self.fail('Bash barrier did not identify this shell and its original wait handle')
                os.write(trigger_write, b'F')
                late_child = reported_child(report_read)
                deadline = time.monotonic() + 3
                while fields(orphan)[0] != 'Z':
                    self.assertLess(time.monotonic(), deadline, 'A did not become a zombie')
                    time.sleep(.005)
                os.write(ack_write, f'{late_child}\n'.encode('ascii'))
                verdict = record(events_read)
                zombie = fields(orphan)
                witness = fields(late_child)
                self.assertEqual(zombie[0], 'Z')
                self.assertEqual(int(zombie[1]), os.getpid())
                self.assertNotIn(witness[0], ('Z', 'X'))
                self.assertEqual(witness[3], zombie[3])
                if mode != 'gui':
                    self.assertEqual(int(witness[3]), process.pid)
                inherited = os.stat(f'/proc/{late_child}/fd/{release_read}')
                held = os.fstat(release_write)
                self.assertEqual((inherited.st_dev, inherited.st_ino), (held.st_dev, held.st_ino))
                retained = b'verdict 1 ' + witness[3].encode('ascii')
                if mode != 'sentinel':
                    retained += b' ' + barrier.group(1)
                retained += b'\n'
                # The engine and GUI clear both handles on release. The sentinel
                # exits with the original command's status through its EXIT trap.
                released = b'exit 23\n' if mode == 'sentinel' else b'verdict 0  \n'
                self.assertTrue(verdict in (retained, released), 'Bash emitted an invalid completion record')
                self.assertEqual(verdict == retained, second_inventory or token_veto,
                                 'Bash completion disagreed with the expected retention decision')
                if token_veto:
                    self.assertEqual((root / 'token-pid').read_text(encoding='ascii'), str(late_child))
                observed = root / 'observed'
                if second_inventory:
                    self.assertEqual(observed.read_bytes(), b'2', 'second inventory must read the live child')
                else:
                    self.assertFalse(os.path.lexists(observed), 'first inventory included a later fork')
                # The sentinel must subsequently accept zombie-only presence,
                # retain the original command status, and exclude itself.
                close_fd(release_write)
                deadline = time.monotonic() + 3
                while fields(late_child)[0] != 'Z':
                    self.assertLess(time.monotonic(), deadline, 'B did not release its descriptor')
                    time.sleep(.005)
                if mode == 'sentinel' and second_inventory:
                    os.write(ack_write, b'continue\n')
                    self.assertTrue(record(events_read) == b'exit 23\n', 'Bash sentinel lost its exit status')
                process.communicate(timeout=5)
                self.assertEqual(process.returncode, 23 if mode == 'sentinel' else 0)
                self.assertTrue(record(events_read) == b'', 'Bash emitted data after its terminal record')
                receipt = root / 'fallback'
                if second_inventory or token_veto:
                    self.assertEqual((root / 'timer').read_bytes(), b'failed')
                    self.assertTrue(receipt.is_file(), 'polling pause failed without a timer fallback')
                    self.assertEqual(receipt.read_bytes(), b'fallback')
                else:
                    self.assertFalse(os.path.lexists(root / 'timer'), 'unexpected sleep injection')
                    self.assertFalse(os.path.lexists(receipt), 'timer fallback outside a retained inventory')

        engine = self.source_without_main('download-video.sh')
        gui = self.source_without_main('download-video-gui.sh')
        sentinel_marker = engine.index('            # Stay alive as the authenticated session leader')
        sentinel_start = engine.rindex('            process_threads_are_quiescent() {', 0, sentinel_marker)
        final_exit = '            exit "${command_status}"\n'
        sentinel_end = engine.index(final_exit, sentinel_marker) + len(final_exit)
        sentinel = engine[sentinel_start:sentinel_end]
        for mode, code in (('engine', engine), ('gui', gui), ('sentinel', sentinel)):
            if mode == 'sentinel':
                start, end = 0, len(code)
            else:
                start = code.index('session_is_quiescent() {\n')
                end = code.index('\n}\n', start) + 3
            predicate = code[start:end]
            # Keep the actual glob and all reads of the pinned participants.
            # An unrelated lookup refusal can otherwise mask the mutation.
            if mode == 'sentinel':
                loop = 'for process_path in /proc/[1-9]*/stat; do'
                select_member = 'oracle_participant "$process_path" || continue'
            else:
                loop = 'process_dir=${process_dir%/stat}'
                select_member = 'oracle_participant "$process_dir/stat" || continue'
            self.assertEqual(predicate.count(loop), 1)
            predicate = predicate.replace(loop, loop + '\n' + select_member, 1)
            original = code[:start] + predicate + code[end:]
            guard = 'for observation in 1 2; do'
            self.assertEqual(predicate.count(guard), 1)
            mutant = code[:start] + predicate.replace(guard, 'for observation in 1; do', 1) + code[end:]
            with self.subTest(target=mode, second_inventory=True):
                check_completion(mode, original, second_inventory=True)
            if mode == 'gui':
                # The single scan misses B. An independent token observation
                # must still retain the session before any absence fallback.
                marker = "if process_has_worker_group_identity \"${process_pid}\" ''; then"
                self.assertEqual(mutant.count(marker), 1)
                token_probe = mutant.replace(
                    marker, marker + '\n            printf "%s" "$process_pid" >"$ORACLE_ROOT/token-pid"', 1)
                token_probe += '\nworker_group_is_absent() { exit 91; }\n'
                with self.subTest(target=mode, second_inventory=False, token_veto=True):
                    check_completion(mode, token_probe, second_inventory=False, token_veto=True)
                # Isolate the inventory oracle with an admitted leader, as in
                # the private procfs model. No token lookup can mask this fault.
                mutant += '\nworker_group_is_current() { return 0; }\n'
            with self.subTest(target=mode, second_inventory=False):
                check_completion(mode, mutant, second_inventory=False)

    def test_gui_late_token_vetoes_cleanup(self):
        """A live token holder observed after two empty snapshots still owns resources."""
        source = self.root / 'gui-functions.sh'
        source.write_text(self.source_without_main('download-video-gui.sh'), encoding='utf-8')
        script = r'''
source "$1"
WORKER_PID=31
WORKER_PGID=31
WORKER_PGID_START_TIME=14
WORKER_IDENTITY_TOKEN=fixture
worker_group_has_live_member() { return 1; }
process_is_session_group_leader() {
    case $scenario in
        current) printf -v "$3" '%s' 14 ;;
        replaced) printf -v "$3" '%s' 15 ;;
        *) return 1 ;;
    esac
}
worker_group_has_identity_token() {
    ((++reads))
    [[ $scenario == late || $scenario == replaced ]]
}
worker_group_is_absent() { [[ $scenario == gone ]]; }
for scenario in late gone uncertain current replaced; do
    reads=0
    current=0
    worker_group_is_current || current=$?
    present=0
    worker_group_may_be_alive || present=$?
    printf '%s %s %s %s\n' "$scenario" "$current" "$present" "$reads"
done
'''
        result = subprocess.run(
            ['bash', '-c', script, 'bash', str(source)],
            cwd=self.root, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        # A visible replacement bars group delivery. A token can still veto cleanup.
        self.assertEqual(result.stdout, 'late 0 0 2\ngone 1 1 2\nuncertain 1 0 2\n'
                                        'current 0 1 0\nreplaced 1 0 1\n')

    def test_engine_publishes_worker_pgid_with_start_time(self):
        """A trap must never see half the identity, even on urgent discovery."""
        engine = (SOURCE_DIR / 'download-video.sh').read_text(encoding='utf-8')
        discovery = self.shell_function(engine, 'recover_download_pgid')
        urgent = self.shell_function(engine, 'signal_download_worker')
        actor = (discovery + urgent).replace('/proc/', './') + r'''set -euo pipefail
DOWNLOAD_WORKER_PID=900005 DOWNLOAD_WORKER_START_TIME=777 REUSE_CURRENT_SESSION=false
DOWNLOAD_WORKER_PGID='' DOWNLOAD_WORKER_PGID_START_TIME='' DOWNLOAD_PGID_FILE=''
download_worker_is_current() { [[ $1 == false ]]; }
process_is_session_group_leader() {
    [[ $1 == 900005 || $1 == 900006 ]] || exit 91
    printf -v "$3" '%s' "$expected_ticks"
}
# Stop at the first command after either assignment, before any delivery.
observe() {
    if [[ -n $DOWNLOAD_WORKER_PGID || -n $DOWNLOAD_WORKER_PGID_START_TIME ]]; then
        printf '%s:%s\n' "$DOWNLOAD_WORKER_PGID" "$DOWNLOAD_WORKER_PGID_START_TIME"
        exit 0
    fi
}
expected_ticks=$2
[[ $1 != marker ]] || DOWNLOAD_PGID_FILE=marker
set -T
trap observe DEBUG
if [[ $1 == urgent ]]; then
    signal_download_worker KILL
else
    recover_download_pgid
fi
exit 92
'''
        (self.root / 'marker').write_bytes(b'900005\n')
        children = self.root / '900005/task/900005/children'
        children.parent.mkdir(parents=True)
        children.write_bytes(b'900006 ')
        for route, pid, ticks in (('marker', 900005, 777), ('children', 900006, 888), ('urgent', 900005, 777)):
            with self.subTest(route=route):
                result = subprocess.run(['bash', '-s', '--', route, str(ticks)], cwd=self.root, input=actor.encode(),
                                        timeout=5, capture_output=True)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (0, f'{pid}:{ticks}\n'.encode(), b''))

    def test_gui_publishes_worker_pgid_with_start_time(self):
        """Observe the first command boundary after publication on all discovery routes."""
        actor = self.source_without_main('download-video-gui.sh') + r'''
WORKER_PID=$BASHPID WORKER_PID_START_TIME=777
route=$1 expected=$WORKER_PID ticks=777 observed=false status=0
[[ $route != *child ]] || expected=900013
[[ $route != *stale ]] || ticks=888
printf '%s\n' "$expected" >marker
worker_pid_is_current() { [[ $1 == false ]]; }
process_is_session_group_leader() {
    [[ $1 == "$expected" && $3 == candidate_start_time ]] || return 1
    printf -v "$3" '%s' "$ticks"
}
mapfile() {
    [[ ${*: -1} == child_pids ]] || exit 92
    [[ $route == recover-child ]] || return 1
    child_pids=('900013 ')
}
observe() {
    if [[ -n $WORKER_PGID || -n $WORKER_PGID_START_TIME ]]; then
        trap - DEBUG
        [[ $WORKER_PGID == "$expected" && $WORKER_PGID_START_TIME == 777 ]] || exit 91
        observed=true
    fi
}
set -T
trap observe DEBUG
case $route in
    recover-*) recover_worker_pgid "$WORKER_PID" || status=$? ;;
    file-*) wait_for_worker_pgid marker "$WORKER_PID" || status=$? ;;
esac
trap - DEBUG
printf '%s %s\n' "$status" "$observed"
'''
        for via, refusal in (('recover', 1), ('file', 3)):
            for kind in ('direct', 'child', 'stale'):
                route = f'{via}-{kind}'
                with self.subTest(route=route):
                    result = subprocess.run(['bash', '-s', '--', route], cwd=self.root, input=actor.encode(),
                                            timeout=5, capture_output=True)
                    expected = f'{refusal} false\n'.encode() if kind == 'stale' else b'0 true\n'
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b''))

    def gui_signal_model(self):
        # Change only the modeled /proc entry. Even a bad selection can reach
        # only the recording functions below, never a kernel signal.
        gui = (SOURCE_DIR / 'download-video-gui.sh').read_text(encoding='utf-8')
        identity = gui[gui.index('process_is_session_group_leader() {'):
                       gui.index('worker_group_is_current() {')]
        identity += gui[gui.index('process_is_direct_child_of() {'):
                       gui.index('worker_group_has_identity_token() {')]
        signals = gui[gui.index('signal_worker_tree() {'):gui.index('wait_for_worker_exit() {')]
        # Import only the read-only dependencies. All delivery helpers remain doubles.
        library = (SOURCE_DIR / 'private-process-signals.sh').read_text(encoding='utf-8')
        identity += self.shell_function(library, 'read_session_leader_start')
        identity += self.shell_function(library, 'read_direct_child_start')
        identity += self.shell_function(library, 'process_threads_are_quiescent')
        identity += self.shell_function(library, 'process_directory_is_absent')
        return (identity + signals).replace('/proc/', './') + r'''set -euo pipefail
WORKER_PGID=515151
group=515152
if [[ $3 == leader || $3 == supervised ]]; then
    WORKER_PGID=900001
    group=900001
fi
WORKER_PID=''
WORKER_ENGINE_SUPERVISION=false
WORKER_IDENTITY_TOKEN=fixture
worker_group_is_current() { return 1; }
probe=-900001
if [[ $3 == wrapper || $3 == supervised ]]; then
    WORKER_PID=900001
    WORKER_PID_START_TIME=${4-12345}
    probe=900001
fi
if [[ $3 == supervised ]]; then
    WORKER_ENGINE_SUPERVISION=true
    WORKER_PGID_START_TIME=12345
fi
kill() { [[ $# == 3 && $1 == -0 && $2 == -- && $3 == "$probe" ]] || exit 81; }
signal_owned_process() { (($# == 4)) || exit 82; printf 'signal|%s|%s|%s|%s\n' "$@"; }
escalate_owned_process() { (($# == 3)) || exit 83; printf 'escalate|%s|%s|%s\n' "$@"; }
write_stat() {
    {
        printf '900001 (%s) S %s %s %s' "${2-fixture}" "$BASHPID" "$group" "$WORKER_PGID"
        printf ' 0%.0s' {1..15}
        printf ' %s\n' "$1"
    } >900001/stat
}
# Both children inherited the token and have the worker as their parent.
# Only the first stayed in the worker's session.
if [[ $1 == TERM && $2 == stable && $3 == member ]]; then
    (
        mkdir children
        cd ./children
        for child in 42010 42011; do
            sid=$WORKER_PGID
            if [[ $child == 42011 ]]; then sid=$child; fi
            mkdir "$child"
            printf 'YTDLP_ARIA2_GUI_WORKER_TOKEN=fixture\0' >"$child/environ"
            {
                printf '%s (child) S %s %s %s' "$child" "$WORKER_PGID" "$sid" "$sid"
                printf ' 0%.0s' {1..15}
                printf ' 12345\n'
            } >"$child/stat"
            status=0 member_start=old
            process_has_worker_group_identity "$child" '' member_start || status=$?
            if [[ $child == 42010 ]]; then
                [[ $status == 0 && $member_start == 12345 ]] || exit 103
            else
                [[ $status == 1 && $member_start == old ]] || exit 104
            fi
        done
        # Neither an inherited PID nor inherited start ticks may authenticate another target.
        (
            readonly pid=42010
            status=0 member_start=old
            process_has_worker_group_identity 42011 '' member_start 2>/dev/null || status=$?
            printf 'pid %s %s\n' "$status" "$member_start"
        )
        readonly expected_start_time=12345
        status=0
        process_has_worker_group_identity 42010 67890 2>/dev/null || status=$?
        printf 'start %s\n' "$status"
    )
fi
mkdir 900001
write_stat 12345
scenario=$2
if [[ $scenario == multiline ]]; then
    write_stat 12345 $'part) \nhelper'
fi
token=fixture
[[ $scenario != unmarked ]] || token=other
if [[ $scenario == folded* ]]; then
    shopt -s nocasematch failglob
    [[ $scenario != folded_mismatch ]] || token=Fixture
fi
printf 'YTDLP_ARIA2_GUI_WORKER_TOKEN=%s\0' "$token" >900001/environ
if [[ $scenario == folded_thread ]]; then
    mkdir -p 900001/task/900003
    mv 900001/environ 900001/task/900003/environ
fi
if [[ $scenario == veto || $scenario == *_sid || $scenario == *_lookup ]]; then
    # A live unmarked consumer bars retirement unless its SID excludes membership.
    mkdir 900002
    fixture_pid=900002
    case $scenario in
        veto) fixture_sid=900001 ;;
        veto_lookup|retired_lookup) fixture_sid=$WORKER_PGID ;;
        veto_bad_sid) fixture_sid=1_7 ;;
        veto_padded_sid) fixture_sid=0900001 ;;
        veto_misplaced_sid) fixture_pid=900005 fixture_sid=0 ;;
        retired_zero_sid) fixture_sid=0 ;;
    esac
    { printf '%s (user) S 1 900002 %s' "$fixture_pid" "$fixture_sid"; printf ' 0%.0s' {1..15}; printf ' 67890\n'; } >900002/stat
elif [[ $scenario == veto_short ]]; then
    mkdir 900002
    printf '900002 (user) S 1 900002 90000\n' >900002/stat
elif [[ $scenario == veto_thread || $scenario == veto_consumer_pid || $scenario == retired ]]; then
    mkdir -p 900002/task/900002 900002/task/900003
    { printf '900002 (user) Z 1 900002 900001'; printf ' 0%.0s' {1..15}; printf ' 67890\n'; } >900002/stat
    cp 900002/stat 900002/task/900002/stat
    state=Z
    [[ $scenario != veto_thread ]] || state=S
    if [[ $scenario == veto_consumer_pid ]]; then
        # Both tasks are terminal. Only the consumer's own record has the wrong PID.
        row=$(<900002/stat)
        printf '900005 %s\n' "${row#* }" >900002/stat
    fi
    { printf '900003 (child) %s 1 900002 900001' "$state"; printf ' 0%.0s' {1..15}; printf ' 67891\n'; } >900002/task/900003/stat
fi
reads=0
injected=false
read() {
    builtin read "$@" || return 1
    if [[ ${*: -1} == environment_entry ]]; then
        if [[ $scenario == folded* ]]; then
            shopt -q nocasematch failglob && test "$environment_entry" = "YTDLP_ARIA2_GUI_WORKER_TOKEN=$token" || exit 97
            printf 'case %s\n' "$token"
        fi
        printf 'token read\n'
    elif [[ ${*: -1} == process_fields && $injected == false ]] &&
        { [[ $scenario == recheck && $reads == 2 ]] ||
          [[ $scenario == subgroup && $reads == 3 ]] ||
          [[ $scenario == final && $reads == 4 ]]; }; then
        [[ ${process_fields[19]} == 12345 ]] || exit 84
        injected=true
        printf 'split failed\n'
        return 1
    elif [[ ${*: -1} == fields && $scenario == veto ]]; then
        [[ ${fields[3]} == 900001 && ${fields[19]} == 67890 ]] || exit 85
        fields=(S 1 900002 90000)
        printf 'partial session\n'
        return 1
    elif [[ ${*: -1} == fields && $scenario == wrapper ]]; then
        [[ ${fields[3]} == 515151 ]] || exit 86
        printf 'wrapper split failed\n'
        return 1
    elif [[ ${*: -1} == fields && ${FUNCNAME[1]} == signal_worker_consumers_kill ]]; then
        if [[ $scenario == *_sid ]]; then
            [[ ${fields[0]} == S && ${fields[19]} == 67890 ]] || exit 92
            [[ ${process_stat[0]} == "$fixture_pid ("* && $process_pid == 900002 ]] || exit 98
            printf 'consumer SID %s\n' "${fields[3]}"
        elif [[ $scenario == veto_short ]]; then
            [[ ${#fields[@]} == 4 && ${fields[3]} == 90000 ]] || exit 89
            printf 'short veto\n'
        elif [[ $scenario == veto_thread || $scenario == veto_consumer_pid || $scenario == retired ]]; then
            [[ ${fields[0]} == Z && ${fields[19]} == 67890 ]] || exit 90
            printf 'consumer checked\n'
        fi
    fi
}
mapfile() {
    builtin mapfile "$@" || exit 88
    if [[ $scenario == *_lookup && ${FUNCNAME[1]} == signal_worker_consumers_kill &&
        ${*: -1} == process_stat && ${process_stat[0]} == "900002 "* ]]; then
        # The failed read has already reached the live, unmarked consumer.
        [[ $process_dir == ./view/900002 && $process_dir/stat -ef ./900002/stat &&
            ${process_stat[0]} == "900002 (user) S 1 900002 $WORKER_PGID "* ]] || exit 93
        if [[ $scenario == veto_lookup ]]; then
            mv -Tf -- loop view || exit 94
        else
            mv -T -- 900002 departed || exit 95
        fi
        printf '%s\n' "$scenario" || exit 96
        return 1
    fi
    if [[ ${*: -1} == process_stat && $scenario == wrapper_replaced ]]; then
        [[ ${process_stat[0]} == *$' 12345\n' ]] || exit 91
        process_stat[0]=${process_stat[0]%12345*}$'67890\n'
        printf 'wrapper generation changed\n'
    elif [[ ${*: -1} == process_stat && $scenario != unmarked && $scenario != veto* && $scenario != retired* ]] && ((++reads == 2)); then
        printf 'observed %s\n' "$scenario"
        case $scenario in
            short) printf '900001 (short) S 1 515152 515151\n' >900001/stat ;;
            no_lf) printf '%s' "${process_stat[0]%$'\n'}" >900001/stat ;;
            renamed) write_stat 12345 $'new\nname' ;;
            replaced) write_stat 67890; : >900001/environ ;;
        esac
    fi
}
case $scenario in
    recheck|subgroup|final|veto|wrapper|*_lookup)
        # stop_worker is used as a predicate, so errexit cannot guard the reads.
        signal_worker_tree "$1" || exit 87 ;;
    *) signal_worker_tree "$1" ;;
esac
printf 'completed\n'
exit 143
'''

    def test_gui_supervised_leader_keeps_direct_child_proof(self):
        # A registered leader needs no further token read. A multiline name
        # vetoes the leader check but still allows an independent parent check.
        program = self.gui_signal_model()
        resume = 'signal|900001|12345|900001|CONT\n'
        observed = 'observed multiline\n'
        for scenario, start, trace in (
                ('stable', '12345', resume),
                ('unmarked', '12345', resume),
                ('multiline', '12345', observed + 'escalate|900001|12345|900001\n'),
                ('multiline', '12344', observed)):
            with self.subTest(scenario=scenario, start=start), tempfile.TemporaryDirectory(dir=self.root) as root:
                result = subprocess.run(['bash', '-s', '--', 'KILL', scenario, 'supervised', start],
                                        input=program, cwd=root, encoding='utf-8', capture_output=True, timeout=5)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (143, trace + 'completed\n', ''))

    def test_gui_signals_keep_authenticated_generation(self):
        program = self.gui_signal_model()
        cases = (('TERM', 'member', 'signal|900001|12345|515151|TERM\n'),
                 ('KILL', 'member', 'escalate|900001|12345|515151\n'),
                 ('KILL', 'leader', 'escalate|900001|12345|900001\n'),
                 ('KILL', 'wrapper', 'escalate|900001|12345|515151\n'))
        lookups = ('veto_lookup', 'retired_lookup')
        for action, role, call in cases:
            scenarios = ['stable', 'short', 'no_lf', 'renamed', 'replaced', 'unmarked', 'recheck']
            if role in ('member', 'leader'):
                scenarios.extend(('folded_exact', 'folded_thread', 'folded_mismatch'))
            if role == 'member':
                scenarios.append('multiline')
            if action == 'TERM':
                # The last identity read follows the separate subgroup observation.
                scenarios.extend(('subgroup', 'final'))
            elif role == 'leader':
                scenarios.extend(('veto', 'veto_short', 'veto_thread', 'veto_consumer_pid', 'retired',
                                  'veto_bad_sid', 'veto_padded_sid', 'veto_misplaced_sid', 'retired_zero_sid'))
            elif role == 'wrapper':
                scenarios = ['stable', 'multiline', 'wrapper', 'wrapper_replaced']
            if action == 'KILL' and role in ('leader', 'wrapper'):
                scenarios.extend(lookups)
            for scenario in scenarios:
                with (self.subTest(action=action, role=role, scenario=scenario),
                      tempfile.TemporaryDirectory(dir=self.root) as root):
                    case_program = program
                    if scenario in lookups:
                        # Keep the target accessible when only the consumer scan loses its prefix.
                        (Path(root) / 'view').symlink_to('.')
                        (Path(root) / 'loop').symlink_to('view')
                        prefix, loop, suffix = program.rpartition('for process_dir in ./[0-9]*; do')
                        self.assertIn('signal_worker_consumers_kill() {', prefix)
                        case_program = prefix + loop.replace('./', './view/') + suffix
                    result = subprocess.run(['bash', '-s', '--', action, scenario, role], input=case_program,
                                            cwd=root, encoding='utf-8', capture_output=True, timeout=5)
                    self.assertEqual(result.returncode, 143, result.stderr)
                    self.assertEqual(result.stderr, '')
                    observed = 'token read\n'
                    if scenario in lookups:
                        member = Path(root) / 'view' / '900002'
                        expected = errno.ELOOP if scenario == 'veto_lookup' else errno.ENOENT
                        for path in (member, member / 'stat'):
                            with self.assertRaises(OSError) as caught:
                                os.lstat(path)
                            self.assertEqual(caught.exception.errno, expected)
                        observed = f'{scenario}\n'
                        if scenario == 'retired_lookup' and role == 'leader':
                            observed += 'token read\n'
                    elif role == 'wrapper':
                        observed = {'wrapper': 'wrapper split failed\n',
                                    'wrapper_replaced': 'wrapper generation changed\n'}.get(scenario, '')
                    elif scenario == 'veto':
                        observed = 'partial session\n'
                    elif scenario == 'veto_short':
                        observed = 'short veto\n'
                    elif scenario == 'veto_bad_sid':
                        observed = 'consumer SID 1_7\n'
                    elif scenario == 'veto_padded_sid':
                        observed = 'consumer SID 0900001\n'
                    elif scenario == 'veto_misplaced_sid':
                        observed = 'consumer SID 0\n'
                    elif scenario == 'retired_zero_sid':
                        observed = 'consumer SID 0\ntoken read\n'
                    elif scenario in ('veto_thread', 'veto_consumer_pid', 'retired'):
                        observed = 'consumer checked\n' + ('token read\n' if scenario == 'retired' else '')
                    elif scenario == 'folded_mismatch':
                        observed = 'case Fixture\ntoken read\n'
                        # KILL also checks presence independently of the marker.
                        if action == 'KILL' and role == 'member':
                            observed += 'observed folded_mismatch\n'
                    elif scenario != 'unmarked':
                        if scenario in ('folded_exact', 'folded_thread'):
                            observed = 'case fixture\n' + observed
                        observed += f'observed {scenario}\n'
                        if scenario in ('recheck', 'subgroup', 'final'):
                            observed += 'split failed\n'
                    if (action, role, scenario) == ('TERM', 'member', 'stable'):
                        observed = 'pid 1 old\nstart 1\n' + observed
                    # A token-only group leader still needs an unambiguous name.
                    deliver = scenario in ('stable', 'folded_exact', 'folded_thread', 'multiline', 'retired', 'retired_zero_sid',
                                           'retired_lookup') or (scenario == 'renamed' and role == 'member')
                    delivery = call if deliver else ''
                    self.assertEqual(result.stdout, f'{observed}{delivery}completed\n')

    def test_shell_quiescence_rechecks_complete_inventory(self):
        # Exercise the actual Bash predicates against a private procfs model.
        # No live process is created or signaled by the modeled state change.
        engine = (SOURCE_DIR / 'download-video.sh').read_text(encoding='utf-8')
        gui = (SOURCE_DIR / 'download-video-gui.sh').read_text(encoding='utf-8')
        library = (SOURCE_DIR / 'private-process-signals.sh').read_text(encoding='utf-8')
        session = (self.shell_function(library, 'process_threads_are_quiescent')
                   + self.shell_function(library, 'session_is_quiescent'))
        engine_probe = session + self.shell_function(engine, 'download_group_has_live_member')
        engine_wait = engine[engine.index('wait_for_download_exit() {'):
                             engine.index('stop_download_worker() {')]
        gui_probe = session + self.shell_function(gui, 'worker_group_has_live_member')
        gui_wait = gui[gui.index('worker_group_may_be_alive() {'):
                       gui.index('process_is_running() {', gui.index('worker_group_may_be_alive() {'))]
        sentinel_marker = engine.index('            # Stay alive as the authenticated session leader')
        sentinel_start = engine.rindex('            process_threads_are_quiescent() {', 0, sentinel_marker)
        sentinel = engine[sentinel_start:engine.index('            exit "${command_status}"', sentinel_marker)]
        prologue = r'''set -euo pipefail
cd -- "$1"
FIXTURE_ROOT=.
mkdir -p "$FIXTURE_ROOT/900000001"
fixture_session=515151
[[ $2 != sentinel ]] || fixture_session=$$
write_state() {
    local row
    mkdir -p "$FIXTURE_ROOT/$1/task/$1"
    printf -v row '%s (%s) %s 0 %s %s 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0' \
        "$1" "${3-fixture}" "$2" "${4-$fixture_session}" "${4-$fixture_session}"
    # Keep both observations and the final leader read stable. Only the
    # targeted generation field can veto these otherwise identical scans.
    printf '%s %s\n' "$row" "${5-12345}" >"$FIXTURE_ROOT/$1/stat"
    printf '%s %s\n' "$row" "${6-12345}" >"$FIXTURE_ROOT/$1/task/$1/stat"
    if [[ $2 == Z && ${scenario-} == @(short|live|quiet)-task ]]; then
        mkdir "$FIXTURE_ROOT/$1/task/900000004" || exit 97
        # The complete sibling records differ only in state. The short one lacks its final LF.
        if [[ $scenario == short-task ]]; then
            printf '900000004 %s 12346' "${row#* }"
        else
            [[ $scenario != live-task ]] || row=${row/ Z / S }
            printf '900000004 %s 12346\n' "${row#* }"
        fi >"$FIXTURE_ROOT/$1/task/900000004/stat" || exit 98
        if [[ $scenario == short-task ]]; then
            printf '%s' "$scenario" >injected || exit 99
        fi
    fi
}
write_state "$$" S
write_state 900000001 S
# An unrelated session with a valid multiline comm cannot supply the veto.
scenario=$3
task_reads=0
if [[ $scenario == member-pid ]]; then
    # A second terminal process has the same start time and its own complete task list.
    write_state 900000002 Z peer 900000002
elif [[ $scenario == misplaced-row ]]; then
    write_state 900000002 S $'peer)\nname' 900000002
fi
if [[ $scenario == foreign* ]]; then
    write_state 900000003 S $'other)\nname' 900000003
fi
# Reach the same member through a second name for the directory. Only this
# prefix can become unsearchable. The supervisor remains visible in both scans.
lose_lookup() {
    if [[ $scenario == *-loop ]]; then
        mv -Tf -- "loop-$observation" view || exit 86
    else
        mv -T -- 900000001 departed || exit 87
    fi
    printf '%s' "$scenario" >changed || exit 88
}
lookup_candidate() {
    [[ ${process_path:-${process_dir:-}/stat} == ./900000001/stat ]] || return 0
    mv -Tf -- "ready-$observation" view || exit 89
    [[ ./view/900000001/stat -ef ./900000001/stat ]] || exit 90
    if [[ $lookup_role != sentinel ]]; then
        process_dir=./view/900000001
    else
        process_path=./view/900000001/stat
    fi
    if [[ $scenario == open-* ]]; then
        lose_lookup
    fi
}
mapfile() {
    if [[ $scenario == read-* && ${*: -1} == process_stat &&
        ${process_path:-${process_dir:-}/stat} == ./view/900000001/stat ]]; then
        # The descriptor was opened on this live member before the failed read.
        builtin mapfile "$@" || exit 91
        [[ ${process_stat[0]} == "900000001 (fixture) S 0 $fixture_session $fixture_session "* ]] || exit 92
        lose_lookup
        return 1
    fi
    if [[ ${*: -1} == process_stat &&
        ${process_path:-${process_dir:-}/stat} == "$FIXTURE_ROOT/900000001/stat" &&
        ! -e $FIXTURE_ROOT/changed ]]; then
        # In the fork cases only, B appears outside the first inventory.
        if [[ $scenario == fork || $scenario == one-pass ]]; then
            write_state 900000002 S
        fi
        comm=fixture
        [[ $scenario != zombie && $scenario != directory-only ]] || comm=$'a) Z\nthread'
        case $scenario in
            misplaced-row) : ;;  # Keep the original member alive.
            member-ticks) write_state 900000001 Z "$comm" "$fixture_session" 1_7 ;;
            missing-tasks)
                write_state 900000001 Z "$comm"
                shopt -s failglob
                mv 900000001/task departed-tasks || exit 93
                printf '%s' "$scenario" >injected || exit 94
                ;;
            task-ticks) write_state 900000001 Z "$comm" "$fixture_session" 12345 1_7 ;;
            *) write_state 900000001 Z "$comm" ;;
        esac
        printf '%s' "$scenario" >"$FIXTURE_ROOT/changed"
    fi
    builtin mapfile "$@" || return 1
    # In the single-task model both task observations precede the leader reread.
    if [[ ${*: -1} == task_stat ]]; then
        case "$scenario:$task_reads" in
            # A different valid start must veto cleanup before the leader reread.
            changed-ticks:1) task_stat[0]=${task_stat[0]/%$' 12345\n'/$' 12346\n'} ;;
            changed-ticks:2) exit 108 ;;
            task-pid:1|leader-pid:2)
                [[ ${task_stat[0]} == '900000001 '* ]] || exit 106
                task_stat[0]=${task_stat[0]/#900000001/900000002}
                printf '%s' "$scenario" >injected || exit 107
                ;;
            leader-ticks:2)
                [[ ${task_stat[0]} == '900000001 '*$' 12345\n' ]] || exit 124
                task_stat[0]=${task_stat[0]/%$' 12345\n'/$' 12346\n'}
                printf '%s' "$scenario" >injected || exit 125
                ;;
            task-read:0|leader-read:2|leader-short:2)
                [[ ${task_stat[0]} == *$' 12345\n' ]] || exit 100
                printf '%s' "$scenario" >injected || exit 101
                [[ $scenario == leader-short ]] || return 73
                task_stat[0]=${task_stat[0]%$'\n'}
                ;;
        esac
    fi
    if [[ $scenario == misplaced-row && ${*: -1} == process_stat &&
        ${process_path:-${process_dir:-}/stat} == "$FIXTURE_ROOT/900000001/stat" ]]; then
        [[ ${process_stat[0]} == "900000001 (fixture) S 0 $fixture_session $fixture_session "* ]] || exit 111
        builtin mapfile "$@" <900000002/stat || exit 112
        [[ ${process_stat[0]} == $'900000002 (peer)\nname) S 0 900000002 900000002 '* ]] || exit 113
        printf '%s' "$scenario" >injected || exit 114
    fi
    if [[ $scenario == member-pid && ${*: -1} == process_stat &&
        ${process_path:-${process_dir:-}/stat} == "$FIXTURE_ROOT/900000001/stat" ]]; then
        [[ ${process_stat[0]} == '900000001 '* ]] || exit 104
        process_stat[0]=${process_stat[0]/#900000001/900000002}
        printf '%s' "$scenario" >injected || exit 105
    fi
    if [[ $scenario == short && ! -e $FIXTURE_ROOT/injected && ${*: -1} == process_stat &&
        ${process_path:-${process_dir:-}/stat} == "$FIXTURE_ROOT/900000001/stat" ]]; then
        [[ ${process_stat[0]} == *$' 12345\n' ]] || exit 81
        process_stat[0]=${process_stat[0]%$'\n'}
        printf '%s' "$scenario" >"$FIXTURE_ROOT/injected"
    fi
}
read() {
    builtin read "$@" || return 1
    if [[ ${*: -1} == fields ]]; then
        # A single zombie task is read twice, then the leader is revalidated.
        ((task_reads += 1))
        # Change only the start ticks or only the PID between complete inventories.
        case "$scenario:$task_reads" in
            reused-member:3|other-member:3)
                [[ $pid == 900000001 && $observation == 1 && ${fields[19]} == 12345 ]] || exit 115
                if [[ $scenario == reused-member ]]; then
                    write_state 900000001 Z fixture "$fixture_session" 12346 12346 || exit 116
                else
                    mv -T -- 900000001 departed || exit 117
                    write_state 900000002 Z || exit 118
                fi
                ;;
            reused-member:6|other-member:6)
                # A failed read could otherwise retain the group before the comparison.
                [[ $observation == 2 ]] || exit 119
                [[ $scenario:$pid:${fields[19]} == reused-member:900000001:12346 ||
                    $scenario:$pid:${fields[19]} == other-member:900000002:12345 ]] || exit 120
                printf '%s' "$scenario" >injected || exit 121
                ;;
        esac
        if [[ $scenario == lost-tasks && $task_reads == 1 ]]; then
            shopt -s failglob
            mv 900000001/task departed-tasks || exit 95
            printf '%s' "$scenario" >injected || exit 96
        fi
        # Retention alone could result from a malformed or unread sibling record.
        if [[ $scenario == live-task && ${task_stat[0]} == '900000004 '* ]]; then
            [[ ${fields[0]} == S && ${fields[19]} == 12346 ]] || exit 102
            printf '%s' "$scenario" >injected || exit 103
        fi
        if [[ $scenario == task-ticks && $task_reads == 1 ]]; then
            [[ ${fields[19]} == 1_7 ]] || exit 82
            printf '%s' "$scenario" >"$FIXTURE_ROOT/injected"
        fi
        if [[ $scenario == changed-ticks && $task_reads == 2 ]]; then
            [[ $task_observation == 2 && ${fields[0]} == Z && ${fields[19]} == 12346 ]] || exit 109
            printf '%s' "$scenario" >injected || exit 110
        fi
    elif [[ ${*: -1} == process_fields &&
        ${process_path:-${process_dir:-}/stat} == "$FIXTURE_ROOT/900000001/stat" ]]; then
        case $scenario in
            member-ticks | bad-sid | negative-sid | padded-sid | double-zero-sid)
                [[ ${process_fields[3]} == "$fixture_session" && ${process_fields[0]} == Z ]] || exit 83
                case $scenario in
                    member-ticks) [[ ${process_fields[19]} == 1_7 ]] || exit 84 ;;
                    bad-sid) process_fields[3]=1_7 ;;
                    negative-sid) process_fields[3]=-1 ;;
                    padded-sid) process_fields[3]=0$fixture_session ;;
                    double-zero-sid) process_fields[3]=00 ;;
                esac
                printf '%s' "$scenario" >"$FIXTURE_ROOT/injected"
                ;;
        esac
    elif [[ ${*: -1} == process_fields &&
        ${process_path:-${process_dir:-}/stat} == "$FIXTURE_ROOT/900000003/stat" ]]; then
        [[ ${process_fields[3]} == 900000003 && ${process_fields[19]} == 12345 ]] || exit 85
        case $scenario in
            foreign-zero) process_fields[3]=0 ;;
            foreign-ticks) process_fields[19]=1_7 ;;
            foreign-zero-ticks) process_fields[3]=0; process_fields[19]=1_7 ;;
        esac
        printf '%s' "$scenario" >"$FIXTURE_ROOT/injected"
    fi
    if [[ $scenario == split && ! -e $FIXTURE_ROOT/injected && ${*: -1} == process_fields &&
        ${process_path:-${process_dir:-}/stat} == "$FIXTURE_ROOT/900000001/stat" ]] ||
        [[ ${*: -1} == fields && ( ($scenario == task-split && $task_reads == 1) ||
            ($scenario == leader-split && $task_reads == 3) ) ]]; then
        printf '%s' "$scenario" >"$FIXTURE_ROOT/injected"
        return 1
    fi
}
'''
        cases = {
            'engine-reuse': (engine_probe, engine_wait + r'''
DOWNLOAD_FORCE_STOP=false
DOWNLOAD_WORKER_PID=''
DOWNLOAD_WORKER_PGID=''
DOWNLOAD_SESSION_ID=$fixture_session
status=0
wait_for_download_exit 1 || status=$?
printf '%s:%s\n' "$status" "$DOWNLOAD_SESSION_ID"
''', '1:515151\n', '0:\n'),
            'gui-current-leader': (gui_probe, gui_wait + r'''
WORKER_PGID=$fixture_session
worker_group_is_current() { return 0; }
status=0
worker_group_may_be_alive || status=$?
printf '%s\n' "$status"
''', '0\n', '1\n'),
            'sentinel': (sentinel, '', 'held\n', ''),
        }
        for label, (probe, suffix, retained, released) in cases.items():
            self.assertEqual(probe.count('for observation in 1 2; do'), 1)
            faults = ('split', 'task-split', 'leader-split', 'short', 'short-task', 'live-task',
                      'task-read', 'leader-read', 'leader-short', 'member-pid', 'misplaced-row', 'task-pid', 'leader-pid',
                      'member-ticks', 'task-ticks', 'changed-ticks', 'leader-ticks', 'reused-member', 'other-member',
                      'bad-sid', 'negative-sid', 'padded-sid', 'double-zero-sid', 'missing-tasks', 'lost-tasks')
            foreign = ('foreign', 'foreign-zero', 'foreign-ticks', 'foreign-zero-ticks')
            lookups = ('open-loop', 'open-gone', 'read-loop', 'read-gone')
            for scenario in ('fork', 'one-pass', *foreign, 'zombie', 'quiet-task', 'empty-ifs', *faults, *lookups,
                             'directory-only', 'readonly-pid'):
                with self.subTest(target=label, scenario=scenario):
                    code = probe if scenario != 'one-pass' else probe.replace(
                        'for observation in 1 2; do', 'for observation in 1; do', 1)
                    setup = prologue
                    if scenario == 'empty-ifs':
                        setup += 'IFS=\n'
                    if label == 'sentinel':
                        # A live consumer or unreadable inventory must retain the sentinel.
                        # Stop this deterministic observation at its first wait.
                        setup += "sleep() { printf 'held\\n'; exit 64; }\n"
                    if scenario == 'readonly-pid':
                        # The foreign zombie has the same start ticks but no live sibling.
                        setup += 'write_state 900000002 Z peer 900000002\nreadonly pid=900000002\nscenario=live-task\n'
                    directory = self.root / f'proc model {label} {scenario}'
                    directory.mkdir()
                    if scenario == 'directory-only':
                        # Only the GUI enumerates numeric directories before opening their stat files.
                        (directory / '900000005').mkdir()
                    if scenario in lookups:
                        setup += 'lookup_role=$2\n'
                        if label != 'sentinel':
                            setup += 'source "$4"\n'
                        # Keep the actual glob. Redirect its one selected name only
                        # after expansion, before either a directory check or open.
                        loop = ('for process_path in /proc/[1-9]*/stat; do' if label == 'sentinel'
                                else 'process_dir=${process_dir%/stat}')
                        self.assertEqual(code.count(loop), 1)
                        code = code.replace(loop, loop + '\n    lookup_candidate')
                        for number in (1, 2):
                            (directory / f'ready-{number}').symlink_to('.')
                            (directory / f'loop-{number}').symlink_to('view')
                    program = (setup + code + suffix).replace('/proc/', './')
                    completed = subprocess.run(
                        ['bash', '-c', program, 'bash', str(directory), label, scenario,
                         str(SOURCE_DIR / 'private-process-signals.sh')],
                        capture_output=True, text=True, timeout=5)
                    if scenario == 'readonly-pid':
                        self.assertIn('pid', completed.stderr)
                        self.assertIn(b' S ', (directory / '900000001/task/900000004/stat').read_bytes())
                        self.assertEqual((directory / 'changed').read_bytes(), b'live-task')
                    else:
                        self.assertEqual(completed.stderr, '')
                        self.assertEqual((directory / 'changed').read_bytes(), scenario.encode('ascii'))
                    if scenario in faults or scenario in foreign:
                        self.assertEqual((directory / 'injected').read_bytes(), scenario.encode('ascii'))
                    if scenario in lookups:
                        # A self-link in the prefix fails even for root. A vanished
                        # member instead leaves its traversable prefix in place.
                        member = directory / 'view' / '900000001'
                        expected = errno.ELOOP if scenario.endswith('-loop') else errno.ENOENT
                        for path in (member, member / 'stat'):
                            with self.assertRaises(OSError) as caught:
                                os.lstat(path)
                            self.assertEqual(caught.exception.errno, expected)
                    veto = (scenario in ('fork', 'readonly-pid') or scenario in faults or scenario.endswith('-loop')
                            or (scenario == 'directory-only' and label == 'gui-current-leader'))
                    wanted_status = 64 if label == 'sentinel' and veto else 0
                    self.assertEqual(completed.returncode, wanted_status, completed.stdout)
                    self.assertEqual(completed.stdout, retained if veto else released,
                                     'unexpected quiescence observation for this inventory')

    def source_without_main(self, name):
        source = (SOURCE_DIR / name).read_text(encoding='utf-8').removesuffix('main "$@"\n')
        return source + (SOURCE_DIR / 'private-process-signals.sh').read_text(encoding='utf-8')

    SIGNAL_LIBRARY_FUNCTIONS = (
        'process_directory_is_absent', 'process_group_is_absent', 'process_threads_are_quiescent',
        'signal_owned_process', 'escalate_owned_process', 'worker_pid_is_running',
        'read_session_leader_start', 'read_direct_child_start', 'collect_quiescent_child', 'session_is_quiescent',
    )

    def loaded_signal_functions(self, filename, *, omit=False, missing=None, deny_probe=None):
        # Observe the shell definitions in the real entry point before it can
        # prepare runtimes, create a download, or interact with the desktop.
        with tempfile.TemporaryDirectory(dir=self.root) as temporary:
            root = Path(temporary)
            bundle = root / 'payload'
            bundle.mkdir()
            entry = bundle / filename
            shutil.copy2(SOURCE_DIR / filename, entry)
            functions = ' '.join(('process_is_session_group_leader', *self.SIGNAL_LIBRARY_FUNCTIONS))
            probe = '' if missing or deny_probe else f'\n    declare -f {functions} || exit 43\n    exit 42'
            source, count = re.subn(r'^    source "[^"]+/private-process-signals[.]sh" [|][|] exit 66$',
                                    lambda match: ('' if omit else match[0]) + probe,
                                    entry.read_text(encoding='utf-8'), flags=re.M)
            self.assertEqual(count, 1)
            entry.write_text(source, encoding='utf-8')
            launcher = root / 'launcher'
            launcher.symlink_to(entry)
            library = SOURCE_DIR / 'private-process-signals.sh'
            shutil.copy2(library, bundle / library.name)
            if deny_probe:
                # The engine needs this file before the probe. Leave its runtime manager absent.
                if filename == 'download-video.sh':
                    (bundle / 'private-aria2-plan.py').touch()
                (bundle / 'private-process-supervisor.py').write_text(
                    "import sys\n"
                    "if sys.argv[1:] != ['--check-capabilities']:\n    sys.exit(84)\n"
                    "print('probe refused', file=sys.stderr)\nsys.exit(69)\n", encoding='utf-8')
            if missing:
                # The file still loads. Only the selected definition is unavailable.
                target = bundle / library.name
                definition = f'{missing}() {{'
                content = target.read_text(encoding='utf-8')
                self.assertEqual(content.count(definition), 1)
                target.write_text(content.replace(definition, 'unused_' + definition), encoding='utf-8')
            for command in ('aria2c', 'ffmpeg', 'ffprobe', 'zenity'):
                stub = root / command
                stub.write_text('#!/bin/sh\n: > "$HOME/command-invoked"\nexit 1\n')
                stub.chmod(0o700)
            request = root / 'request'
            request.write_text('https://fixture.invalid/media\n')
            request.chmod(0o600)
            args = ['--mode', 'video', '--url-file', str(request)] if filename == 'download-video.sh' else []
            env = dict(PATH=str(root) + os.pathsep + os.defpath, HOME=str(root), LC_ALL='C.UTF-8')
            if deny_probe == 'external':
                env.update(YTDLP_ARIA2_SKIP_RUNTIME_UPDATE='1', YTDLP_ARIA2_YTDLP_BIN=str(root / 'absent'))
            result = subprocess.run([launcher, *args], cwd=root, stdin=subprocess.DEVNULL, env=env,
                                    capture_output=True, encoding='utf-8', timeout=10)
            self.assertFalse((root / 'command-invoked').exists(), 'A presence-only command was invoked')
            if deny_probe:
                action = 'start a download' if filename == 'download-video.sh' else 'open a download session'
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (69, '', 'probe refused\nError: Linux process supervision is unavailable; '
                                  f'refusing to {action}.\n'))
            elif missing:
                self.assertEqual(result.returncode, 66, result.stderr)
                self.assertIn('Error: process signal library is incomplete.', result.stderr)
            elif omit:
                self.assertEqual(result.returncode, 43, result.stderr)
                self.assertNotIn('PY_SIGNAL_OWNED', result.stdout)
                self.assertNotIn('PY_ESCALATE_OWNED', result.stdout)
                self.assertNotIn('PY_GROUP_ABSENT', result.stdout)
                self.assertNotIn('process_threads_are_quiescent', result.stdout)
            else:
                self.assertEqual(result.returncode, 42, result.stderr)
                for marker in ('PY_SIGNAL_OWNED', 'PY_ESCALATE_OWNED'):
                    self.assertIn(f"""python3 -I -S -B - "$@" <<'{marker}'""", result.stdout)
                self.assertIn("<<'PY_GROUP_ABSENT'", result.stdout)
                self.assertIn('process_threads_are_quiescent ()', result.stdout)
                self.assertIn('read_session_leader_start "$@"', result.stdout)
            return result.stdout

    def test_each_entry_point_requires_its_signal_library(self):
        for filename in ('download-video.sh', 'download-video-gui.sh'):
            with self.subTest(target=filename):
                self.loaded_signal_functions(filename)
                self.loaded_signal_functions(filename, omit=True)
                for name in self.SIGNAL_LIBRARY_FUNCTIONS:
                    with self.subTest(missing=name):
                        self.loaded_signal_functions(filename, missing=name)
                modes = ('managed', 'external') if filename == 'download-video.sh' else ('gui',)
                for mode in modes:
                    with self.subTest(denied=mode):
                        self.loaded_signal_functions(filename, deny_probe=mode)

    def test_group_signal_requires_the_original_session_leader(self):
        source = self.loaded_signal_functions('download-video.sh')
        marker = 'PY_SIGNAL_OWNED'
        helper = source.split(f"<<'{marker}'\n")[1].split(f'\n{marker}\n', 1)[0]
        program = compile(helper, marker, 'exec')
        leader = '900001 (leader) S 1 900001 900001' + ' 0' * 15 + ' 17\n'
        for case, status in (('accepted', 0), ('unsupported', 75), ('retired', 75),
                             ('different-group', 75), ('different-session', 75),
                             ('forced', 1), ('unknown', 1), ('close', 1)):
            with self.subTest(case=case), ExitStack() as stack:
                row = {'retired': leader.replace(' 17\n', ' 18\n'),
                       'different-group': leader.replace(' 1 900001', ' 1 900002'),
                       'different-session': leader.replace('900001 900001', '900001 900002')}.get(case, leader)
                argv = ['-', '900001', '17', '900001', 'KILL' if case == 'forced' else 'TERM',
                        'invalid' if case == 'unknown' else 'group']
                stack.enter_context(mock.patch.object(sys, 'argv', argv))
                opened = stack.enter_context(mock.patch.object(os, 'pidfd_open', return_value=91))
                read = stack.enter_context(mock.patch.object(Path, 'read_text', return_value=row))
                sent = stack.enter_context(mock.patch.object(signal, 'pidfd_send_signal'))
                closed = stack.enter_context(mock.patch.object(os, 'close'))
                sequence = mock.Mock()
                for operation, method in ((opened, 'open'), (read, 'read'), (sent, 'send'), (closed, 'close')):
                    sequence.attach_mock(operation, method)
                if case == 'unsupported':
                    sent.side_effect = OSError(errno.EINVAL, 'group mode')
                if case == 'close':
                    closed.side_effect = OSError(errno.EIO, 'closing')
                if status:
                    with self.assertRaises(SystemExit) as caught:
                        exec(program, {})
                    self.assertEqual(caught.exception.code, status)
                else:
                    exec(program, {})
                if case in ('forced', 'unknown'):
                    opened.assert_not_called()
                    read.assert_not_called()
                    closed.assert_not_called()
                else:
                    opened.assert_called_once_with(900001)
                    read.assert_called_once()
                    closed.assert_called_once_with(91)
                if case in ('accepted', 'unsupported', 'close'):
                    sent.assert_called_once_with(91, signal.SIGTERM, None, 4)
                    self.assertEqual([row[0] for row in sequence.mock_calls], ['open', 'read', 'send', 'close'])
                else:
                    sent.assert_not_called()

    def test_signal_helpers_preserve_failure_when_pidfd_close_fails(self):
        source = self.loaded_signal_functions('download-video.sh')
        row = '900001 (member) S 1 800001 700001' + ' 0' * 15 + ' 17\n'
        for marker in ('PY_SIGNAL_OWNED', 'PY_ESCALATE_OWNED'):
            opening = f"<<'{marker}'\n"
            self.assertEqual(source.count(opening), 1)
            program = source.split(opening)[1].split(f'\n{marker}\n', 1)[0]
            direct = marker == 'PY_SIGNAL_OWNED'
            argv = ['-', '900001', '17', '700001'] + (['TERM'] if direct else [])
            first = signal.SIGTERM if direct else signal.SIGSTOP
            for fault in ('interrupted', 'denied', 'close'):
                with self.subTest(helper=marker, fault=fault), ExitStack() as stack:
                    interrupt = KeyboardInterrupt()
                    denied = PermissionError(errno.EPERM, 'delivery')
                    failure = OSError(errno.EIO, 'close')
                    rows = [row]
                    sends = [None]
                    expected = [mock.call(91, first)]
                    if fault == 'denied':
                        sends = [denied]
                    elif direct and fault == 'interrupted':
                        sends = [interrupt]
                    elif not direct:
                        # Interrupt after STOP, or return safely on a quiescent leader.
                        if fault == 'interrupted':
                            rows.append(interrupt)
                            sends.append(ProcessLookupError(errno.ESRCH, 'resume'))
                            expected.append(mock.call(91, signal.SIGCONT))
                        else:
                            rows = [row.replace(') S ', ') Z ')] * 5
                            task = Path('/proc/900001/task/900001')
                            stack.enter_context(mock.patch.object(Path, 'iterdir', return_value=[task]))
                            expected = []
                    stack.enter_context(mock.patch.object(sys, 'argv', argv))
                    reads = stack.enter_context(mock.patch.object(Path, 'read_text', side_effect=rows))
                    opened = stack.enter_context(mock.patch.object(os, 'pidfd_open', return_value=91))
                    sent = stack.enter_context(mock.patch.object(signal, 'pidfd_send_signal', side_effect=sends))
                    closed = stack.enter_context(mock.patch.object(os, 'close', side_effect=failure))
                    with self.assertRaises(KeyboardInterrupt if fault == 'interrupted' else SystemExit) as caught:
                        exec(compile(program, marker, 'exec'), {})
                    opened.assert_called_once_with(900001)
                    self.assertEqual(reads.call_count, len(rows))
                    self.assertEqual(sent.call_args_list, expected)
                    closed.assert_called_once_with(91)
                    if fault == 'interrupted':
                        self.assertIs(caught.exception, interrupt)
                    else:
                        # Only a refusal tells the caller that nothing was delivered.
                        self.assertEqual(caught.exception.code, 75 if direct and fault == 'denied' else 1)
                        self.assertIs(caught.exception.__context__, denied if fault == 'denied' else failure)
                    if fault != 'close':
                        original = denied if not direct and fault == 'denied' else caught.exception
                        self.assertEqual(original.__notes__, [f'pidfd close failed (errno {errno.EIO})'])

    def test_signal_helpers_reject_partial_process_identities(self):
        source = self.loaded_signal_functions('download-video.sh')
        initial_refusals = ('short-stat', 'bad-start', 'bad-session', 'changed-session')
        for scenario in ('complete', *initial_refusals, 'short-child', 'short-last-child', 'foreign-parent',
                         'changed-parent', 'bad-task-start', 'bad-child-start', 'bad-child-parent',
                         'bad-census-session'):
            for direct in (True, False):
                if direct and scenario != 'complete' and scenario not in initial_refusals:
                    continue
                marker = 'PY_SIGNAL_OWNED' if direct else 'PY_ESCALATE_OWNED'
                opening = f"<<'{marker}'\n"
                self.assertEqual(source.count(opening), 1)
                program = source.split(opening)[1].split(f'\n{marker}\n', 1)[0]
                session = '900001' if scenario == 'bad-census-session' else '700001'
                argv = ['-', '900001', '17', session] + (['TERM'] if direct else [])
                events = []
                injected = []
                bound = []

                def pin(pid):
                    bound.append(pid)
                    return pid

                def read(path, *args, **kwargs):
                    pid = int(path.parent.name)
                    if path.name == 'children':
                        if scenario == 'bad-census-session':
                            return ''
                        if pid != 900001 or (90000, signal.SIGKILL) in events:
                            return ''
                        if scenario in ('short-child', 'short-last-child'):
                            injected.append(scenario)
                            # Escalation needs the complete list before visiting any child.
                            return '90000' if scenario == 'short-child' else '90000 900006'
                        return '90000 '
                    self.assertEqual(path.name, 'stat')
                    parent = 1 if pid == 900001 else 900001
                    if pid == 90000 and (scenario == 'foreign-parent' or
                                         (scenario == 'changed-parent' and pid in bound)):
                        parent = 123
                        injected.append(scenario)
                    state = 'T' if (pid, signal.SIGSTOP) in events else 'S'
                    row = f'{pid} (worker) {state} {parent} 700001 {session}' + ' 0' * 15 + ' 17'
                    if scenario == 'bad-census-session' and pid == 90000:
                        injected.append(scenario)
                        return row.replace('700001 900001', '700001 7_00001') + '\n'
                    if scenario == 'changed-session' and pid == 900001 and 'task' not in path.parts:
                        # The same generation entered a new session before the pidfd check.
                        self.assertEqual(bound, [pid])
                        injected.append(scenario)
                        return row.replace('700001 700001', '900001 900001') + '\n'
                    if scenario == 'bad-session' and pid == 900001 and 'task' not in path.parts:
                        injected.append(scenario)
                        return row.replace('700001 700001', '700001 7_00001') + '\n'
                    if scenario == 'bad-child-parent' and pid == 90000:
                        injected.append(scenario)
                        return row.replace(' 900001 ', ' 9_00001 ') + '\n'
                    if scenario == 'short-stat':
                        injected.append(scenario)
                        return row  # Missing suffix can truncate the actual start time.
                    # int('1_7') equals 17. A malformed generation must not
                    # authenticate the leader, a frozen task or its child.
                    if ((scenario == 'bad-start' and pid == 900001 and 'task' not in path.parts)
                            or (scenario == 'bad-task-start' and 'task' in path.parts)
                            or (scenario == 'bad-child-start' and pid == 90000)):
                        injected.append(scenario)
                        return row.removesuffix('17') + '1_7\n'
                    return row + '\n'

                with self.subTest(scenario=scenario, helper=marker), ExitStack() as stack:
                    stack.enter_context(mock.patch.object(sys, 'argv', argv))
                    stack.enter_context(mock.patch.object(Path, 'read_text', read))
                    def entries(path):
                        if path == Path('/proc'):
                            return iter([path / '900001', path / '90000'])
                        return iter([path / path.parent.name])

                    stack.enter_context(mock.patch.object(Path, 'iterdir', entries))
                    if scenario == 'bad-census-session':
                        stack.enter_context(mock.patch.object(os, 'getpid', return_value=900001))
                    stack.enter_context(mock.patch.object(os, 'pidfd_open', side_effect=pin))
                    stack.enter_context(mock.patch.object(signal, 'pidfd_send_signal',
                                                         side_effect=lambda fd, sig: events.append((fd, sig))))
                    closed = stack.enter_context(mock.patch.object(os, 'close'))
                    if scenario == 'complete':
                        exec(compile(program, marker, 'exec'), {})
                        expected = ([(900001, signal.SIGTERM)] if direct else [
                            (900001, signal.SIGSTOP), (90000, signal.SIGSTOP),
                            (90000, signal.SIGKILL), (900001, signal.SIGKILL)])
                    else:
                        status = None
                        try:
                            exec(compile(program, marker, 'exec'), {})
                        except SystemExit as refused:
                            status = refused.code
                        self.assertIn(scenario, injected)
                        expected = [] if scenario in initial_refusals else [
                            (900001, signal.SIGSTOP), (900001, signal.SIGCONT)]
                    self.assertEqual(events, expected)
                    if scenario != 'complete':
                        self.assertEqual(status, 75 if direct else 1)
                    self.assertEqual(bound, [900001, 90000] if len(expected) == 4 or
                                     scenario == 'changed-parent' else [900001])
                    self.assertEqual(closed.call_args_list, [mock.call(fd) for fd in reversed(bound)])

    def escalation_sources(self):
        for filename in ('download-video.sh', 'download-video-gui.sh'):
            source = self.loaded_signal_functions(filename)
            opening = "<<'PY_ESCALATE_OWNED'\n"
            self.assertEqual(source.count(opening), 1)
            yield filename, source.split(opening, 1)[1].split('\nPY_ESCALATE_OWNED', 1)[0]

    def escalation_case(self, code, filename, *, threaded=False,
                        foreign_stat_race=False, isolate_inventory=True):
        program = '''import os, sys, threading
report, trigger, release = map(int, sys.argv[1:4])
def fork_child():
    if os.read(trigger, 1) != b'F':
        return
    if os.fork() == 0:
        os.setsid()
        os.write(report, (str(os.getpid()) + "\\n").encode())
        os.read(release, 1)
        os._exit(0)
    os.read(release, 1)
if sys.argv[4] == 'threaded':
    worker = threading.Thread(target=fork_child)
    worker.start()
    os.write(report, (str(worker.native_id) + "\\n").encode())
    os.read(release, 1)
    worker.join()
else:
    os.write(report, (str(os.getpid()) + "\\n").encode())
    fork_child()
'''
        real_read = Path.read_text
        real_read_bytes = Path.read_bytes
        real_iterdir = Path.iterdir
        real_signal = signal.pidfd_send_signal
        deliveries = []
        reads = 0
        late_child = None
        foreign = None
        foreign_race_observed = False

        def stat_fields(path):
            raw = real_read_bytes(path)
            return raw.rsplit(b') ', 1)[1].decode('ascii').split()

        def fields(pid):
            return stat_fields(Path(f'/proc/{pid}/stat'))

        def record():
            self.assertTrue(select.select([report_read], [], [], 3)[0], 'fixture readiness timed out')
            return int(os.read(report_read, 100).strip())

        # Release only after the production verdict and live-FD oracle.
        with fixture_pipes() as (open_pipe, close_fd):
            report_read, report_write = open_pipe()
            trigger_read, trigger_write = open_pipe()
            release_read, release_write = open_pipe()
            process = subprocess.Popen(
                [sys.executable, '-B', '-c', program, str(report_write), str(trigger_read),
                 str(release_read), 'threaded' if threaded else 'single'],
                env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                pass_fds=(report_write, trigger_read, release_read),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            self.processes.append(process)
            for fd in (report_write, trigger_read, release_read):
                close_fd(fd)
            thread_id = record()
            identity = fields(process.pid)
            main_children = Path(f'/proc/{process.pid}/task/{process.pid}/children')
            if foreign_stat_race:
                foreign_read, foreign_write = open_pipe()
                foreign = subprocess.Popen(
                    [sys.executable, '-I', '-B', '-c',
                     'import os,sys; os.read(int(sys.argv[1]),1)', str(foreign_read)],
                    pass_fds=(foreign_read,), start_new_session=True,
                    env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.processes.append(foreign)
                close_fd(foreign_read)
                self.assertNotEqual(int(fields(foreign.pid)[3]), int(identity[3]))
            if threaded:
                os.write(trigger_write, b'F')
                late_child = self.remember_adoptee(record())
                self.assertNotEqual(thread_id, process.pid)
                self.assertEqual(real_read(main_children).strip(), '')
                thread_children = Path(f'/proc/{process.pid}/task/{thread_id}/children')
                self.assertIn(str(late_child), real_read(thread_children).split())

            def fixture_inventory(path):
                if path != Path('/proc'):
                    return real_iterdir(path)
                if not isolate_inventory:
                    # Reproduce the former ambient inventory with the controlled
                    # foreign race first, before unrelated host churn can act.
                    foreign_path = Path(f'/proc/{foreign.pid}')
                    return iter([foreign_path] + [entry for entry in real_iterdir(path)
                                                   if entry != foreign_path])
                # This program has one parent and at most one reported child.
                # Root enumeration alone is scoped; all task, stat, children
                # and FD reads remain real, including the late child's new SID.
                expected_children = set() if late_child is None else {late_child}
                actual_children = set()
                for task in real_iterdir(Path(f'/proc/{process.pid}/task')):
                    actual_children.update(map(int, real_read(task / 'children').split()))
                self.assertEqual(actual_children, expected_children,
                                 'fixture inventory omitted an unreported child')
                pids = {os.getpid(), process.pid} | expected_children
                return iter(Path(f'/proc/{pid}') for pid in sorted(pids))

            def deliver(descriptor, number, *args):
                real_signal(descriptor, number, *args)
                deliveries.append(number)
                if number == signal.SIGSTOP:
                    # Let the real group stop finish before production's task
                    # scan; no task states or children lists are fabricated.
                    deadline = time.monotonic() + 3
                    while True:
                        states = [stat_fields(task / 'stat')[0]
                                  for task in Path(f'/proc/{process.pid}/task').iterdir()]
                        if states and all(state in ('T', 't') for state in states):
                            break
                        self.assertLess(time.monotonic(), deadline, 'target did not freeze')
                        time.sleep(.005)

            def read_then_release(path, *args, **kwargs):
                nonlocal reads, late_child, foreign_race_observed
                if foreign is not None and path == Path(f'/proc/{foreign.pid}/stat'):
                    # An open proc stat can yield ESRCH after actual exit/reap.
                    # Do not fabricate an errno or waive production's veto.
                    with path.open() as held:
                        close_fd(foreign_write)
                        self.assertEqual(foreign.wait(timeout=3), 0)
                        try:
                            held.read()
                        except ProcessLookupError as error:
                            self.assertEqual(error.errno, 3)
                            foreign_race_observed = True
                            raise
                        self.fail('foreign stat did not produce the required real ESRCH')
                value = real_read(path, *args, **kwargs)
                if not threaded and path == main_children:
                    reads += 1
                    if reads == 2:
                        self.assertEqual(value.strip(), '')
                        frozen = fields(process.pid)[0] in ('T', 't')
                        # Release startup after the final empty-children read.
                        # STOP must prevent this ready fork from running.
                        os.write(trigger_write, b'F')
                        if not frozen:
                            late_child = self.remember_adoptee(record())
                return value

            status = 0
            with mock.patch.object(Path, 'iterdir', fixture_inventory), \
                    mock.patch.object(signal, 'pidfd_send_signal', deliver), \
                    mock.patch.object(Path, 'read_text', read_then_release), \
                    mock.patch.object(sys, 'argv', ['probe', str(process.pid),
                                                   identity[19], identity[3]]):
                try:
                    exec(compile(code, filename, 'exec'), {})
                except SystemExit as result:
                    status = result.code

            if late_child is not None:
                witness = fields(late_child)
                self.assertNotIn(witness[0], ('Z', 'X'))
                self.assertEqual(int(witness[3]), late_child, 'child must own its private SID')
                inherited = os.stat(f'/proc/{late_child}/fd/{release_read}')
                held = os.fstat(release_write)
                self.assertEqual((inherited.st_dev, inherited.st_ino), (held.st_dev, held.st_ino))
            if foreign_stat_race:
                self.assertIs(foreign_race_observed, not isolate_inventory)
                if not isolate_inventory:
                    self.assertIsNotNone(late_child, 'ambient inventory did not witness the escaped child')
                    self.assertTrue(type(status) is int and status == 1, 'unexpected ambient inventory status')
                    return
            self.assertTrue(type(status) is int and status == 0, 'escalation inventory failed')
            if threaded:
                self.assertNotIn(signal.SIGKILL, deliveries, 'escalation killed a worker-thread child owner')
                self.assertIn(signal.SIGCONT, deliveries)
                self.assertIsNone(process.poll())
                deadline = time.monotonic() + 3
                while fields(process.pid)[0] in ('T', 't'):
                    self.assertLess(time.monotonic(), deadline, 'non-leaf was left stopped')
                    time.sleep(.005)
            else:
                self.assertEqual(reads, 2)
                self.assertEqual(process.wait(timeout=3), -signal.SIGKILL)
                self.assertIsNone(late_child, 'unfrozen escalation let the startup child escape')
                self.assertTrue(select.select([report_read], [], [], 3)[0], 'fork child retained report FD')
                self.assertEqual(os.read(report_read, 100), b'', 'fork ran after the empty-children read')

    def test_escalation_freezes_startup_fork(self):
        for filename, code in self.escalation_sources():
            with self.subTest(target=filename, freeze=True):
                self.escalation_case(code, filename)
            # Model the old check-then-KILL path, retaining both inventories.
            start = code.index('        signal.pidfd_send_signal(descriptor, signal.SIGSTOP)\n')
            end = code.index('        for child in children:\n', start)
            mutant = code[:start] + '        children = frozen_children(pid)\n' + code[end:]
            state_guard = "            if fields[0] not in ('T', 't', 'Z', 'X'):\n                raise ValueError('thread is not stopped')\n"
            self.assertEqual(mutant.count(state_guard), 1)
            mutant = mutant.replace(state_guard, '', 1)
            with self.subTest(target=filename, freeze=False):
                with self.assertRaisesRegex(self.failureException, 'startup child escape'):
                    self.escalation_case(mutant, filename)
            with self.subTest(target=filename, freeze=False, ambient_esrch=True):
                # The old oracle reports a conservative observation failure,
                # masking the actual escaped child (whose FD was checked first).
                self.escalation_case(mutant, filename, foreign_stat_race=True, isolate_inventory=False)
            with self.subTest(target=filename, freeze=False, isolated_esrch=True):
                with self.assertRaisesRegex(self.failureException, 'startup child escape'):
                    self.escalation_case(mutant, filename, foreign_stat_race=True)

    def test_escalation_preserves_worker_thread_child_owner(self):
        for filename, code in self.escalation_sources():
            with self.subTest(target=filename, all_threads=True):
                self.escalation_case(code, filename, threaded=True)
            inventory = "for task in Path(f'/proc/{pid}/task').iterdir():"
            start = code.index('def frozen_children(')
            end = code.index('def other_session_members_quiescent(', start)
            body = code[start:end]
            self.assertEqual(body.count(inventory), 1)
            mutant = code[:start] + body.replace(inventory, "for task in [Path(f'/proc/{pid}/task/{pid}')]:", 1) + code[end:]
            with self.subTest(target=filename, all_threads=False):
                with self.assertRaisesRegex(self.failureException, 'worker-thread child owner'):
                    self.escalation_case(mutant, filename, threaded=True)

    def test_gui_kill_before_pgid_registration_preserves_child_owner(self):
        child = self.child(resistant=True)
        child.write_text(child.read_text().replace('while True:', "while not (root / 'release').exists():"))
        launcher = self.root / 'launcher.py'
        launcher.write_text('''import os, subprocess, sys
from pathlib import Path
root = Path(sys.argv[1])
child = subprocess.Popen([sys.executable, str(root / 'consumer.py')], start_new_session=True)
(root / 'owner').write_text(str(os.getpid()))
child.wait()
''')
        source = self.root / 'gui-functions.sh'
        source.write_text(self.source_without_main('download-video-gui.sh'), encoding='utf-8')
        wrapper = self.root / 'gui.sh'
        wrapper.write_text('''#!/bin/bash
source "$1"
FIXTURE_ROOT=$2
WORKER_ENGINE_SUPERVISION=true
# Hold registration at the real launch boundary while the direct child runs.
recover_worker_pgid() { return 1; }
python3 "$2/launcher.py" "$2" &
WORKER_PID=$!
process_is_direct_child_of "$WORKER_PID" "$BASHPID" WORKER_PID_START_TIME true
trap 'signal_worker_tree KILL; printf checked >"${FIXTURE_ROOT}/checked"' USR1
printf ready >"$2/gui-ready"
while [[ ! -e $2/release ]]; do sleep .01; done
wait "$WORKER_PID"
''')
        process = self.launch(['bash', str(wrapper), str(source), str(self.root)])
        try:
            self.wait_file('gui-ready', process)
            child_pid = int(self.wait_file('ready', process))
            owner_pid = int(self.wait_file('owner', process))
            descriptors = []
            for pid in (owner_pid, child_pid):
                descriptor = os.pidfd_open(pid)
                self.addCleanup(os.close, descriptor)
                descriptors.append(descriptor)

            def live_generations():
                owner = observer.current_process(owner_pid)
                consumer = observer.current_process(child_pid)
                self.assertIsNotNone(owner, 'registered owner disappeared')
                self.assertIsNotNone(consumer, 'registered consumer disappeared')
                self.assertEqual((owner['parent'], owner['group'], owner['session']),
                                 (process.pid, process.pid, process.pid), 'owner left the GUI topology')
                self.assertEqual((consumer['parent'], consumer['group'], consumer['session']),
                                 (owner_pid, child_pid, child_pid), 'consumer left the owner topology')
                self.assertNotIn(owner['state'], ('Z', 'X', 'x', 'T', 't'))
                self.assertNotIn(consumer['state'], ('Z', 'X', 'x'))
                return owner['start'], consumer['start']

            before = live_generations()
            process.send_signal(signal.SIGUSR1)
            self.wait_file('checked', process)
            self.assertEqual(live_generations(), before, 'a registered process generation changed')
            self.assertTrue(any(path.resolve() == self.root / 'resource'
                                for path in Path(f'/proc/{child_pid}/fd').iterdir()))
            self.assertFalse(select.select(descriptors, [], [], 0)[0], 'a registered process exited')
        except BaseException as primary:
            # Release the private barrier so the launcher can wait for its own
            # child. A failing sample remains the verdict even if all exit.
            try:
                (self.root / 'release').touch()
                process.communicate(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                primary.add_note('GUI fixture release incomplete; teardown will rescue owned children')
            raise
        (self.root / 'release').touch()
        process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0)
        self.assertFalse(self.sample_consumers()['live'])

    def test_gui_rechecks_early_worker_before_collecting_status(self):
        # Model an early exit and an incomplete session inventory. Leave
        # stop_worker, the cleanup veto and the real Bash wait in place.
        wrapper = self.root / 'early-status.sh'
        wrapper.write_text('[[ $2 != noclobber || $- == *C* ]] || exit 90\n'
                           + self.source_without_main('download-video-gui.sh') + r'''
LOG_FILE=$1/log
PGID_FILE=$1/pgid
COMMAND=(true)
case_name=$2
checks=0
setsid() { exit 73; }
wait_for_worker_pgid() {
    case $case_name in
        2 | 3 | 4) return "$case_name" ;;
    esac
    return 1
}
worker_pid_is_current() { return 1; }
process_is_running() { return 1; }
worker_group_has_live_member() { return 1; }
worker_group_is_current() { return 1; }
worker_group_has_identity_token() { return 1; }
worker_group_is_absent() {
    [[ -n $WORKER_PID && $WORKER_PID == "$WORKER_PGID" ]] || exit 91
    (( ++checks ))
    [[ $case_name == clear || $case_name == noclobber || ( $case_name == transient && $checks == 2 ) ]]
}
signal_worker_tree() { exit 92; }
wait() {
    printf 'collect %s\n' "$checks"
    builtin wait "$@"
}
gui_cleanup_warning() { printf 'retained %s\n' "$checks"; }
show_error_with_log() { printf '%s\n' "$2"; }
if [[ $case_name == cleanup ]]; then
    wait_for_worker_exit() { printf 'cleanup %s\n' "$1"; return 1; }
    stop_worker && exit 94
    exit 0
elif [[ $case_name == registered-* ]]; then
    # Simulate the initial tree check too. An unexpected presence there
    # would switch to signaling instead of testing inactive cleanup.
    WORKER_PID=900001 WORKER_PID_START_TIME=123 WORKER_PGID=900001 WORKER_PGID_START_TIME=123
    case $case_name in
        registered-pid-only) WORKER_PGID='' WORKER_PGID_START_TIME='' ;;
        registered-group-only) WORKER_PID='' WORKER_PID_START_TIME='' ;;
    esac
    worker_group_is_absent() {
        (( ++checks ))
        [[ ${FUNCNAME[2]} == worker_tree_alive || ( $case_name == registered-retry && $checks == 3 ) ]]
    }
    wait() {
        [[ $# == 3 && $1 == -p && $3 == 900001 && $checks == 3 ]] || exit 95
        printf -v "$2" '%s' "$3" || exit 96
        return 65
    }
    status=0
    stop_worker || status=$?
    printf '%s %s %s %s %s %s\n' "$checks" "${WORKER_PID:--}" "${WORKER_PID_START_TIME:--}" \
        "${WORKER_PGID:--}" "${WORKER_PGID_START_TIME:--}" "${WAITED_WORKER_STATUS:--}"
    exit "$status"
fi
start_download_worker
exit 93
''', encoding='utf-8')
        collected = 'The download process exited during startup with status 73.\n'
        unknown = ('The download process group could not be confirmed during startup. '
                   'Download process shutdown could not be confirmed. A download may still be active.\n')
        for case, status, expected in (
                ('clear', 73, 'collect 1\n' + collected),
                ('noclobber', 73, 'collect 1\n' + collected),
                ('transient', 73, 'collect 2\n' + collected),
                ('2', 1, 'retained 1\n' + unknown),
                ('3', 1, 'retained 1\n' + unknown),
                ('4', 1, 'retained 1\n' + unknown),
                ('registered-pid-only', 1, '1 900001 123 - - -\n'),
                ('registered-group-only', 1, '2 - - 900001 123 -\n'),
                ('registered-retry', 0, '3 - - - - 65\n'),
                ('registered-retained', 1, '3 900001 123 900001 123 -\n'),
                ('cleanup', 0, 'cleanup 1\n'),
                ('persistent', 1, 'retained 2\n' + unknown)):
            with self.subTest(case=case):
                # The GUI has already created its private log before launch.
                (self.root / 'log').touch()
                env = dict(os.environ, SHELLOPTS='noclobber') if case == 'noclobber' else None
                result = subprocess.run(
                    ['bash', str(wrapper), str(self.root), case], env=env,
                    cwd=self.root, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, status, (result.stdout, result.stderr))
                self.assertEqual(result.stdout, expected)

    def test_gui_completion_before_group_confirmation(self):
        # Fix the order without a delay. Model the startup verdict separately
        # from collection, and leave the production result validator in place.
        wrapper = self.root / 'early-gui.sh'
        wrapper.write_text(self.source_without_main('download-video-gui.sh') + r'''
OUTPUT_DIR=$1
RESULT_FILE=$1/result
LOG_FILE=$1/log
PGID_FILE=$1/pgid
COMMAND=(true)
case_name=$2
verdict=$3
[[ $case_name != arte ]] || ARTE_VIDEO=true
setsid() {
    case $case_name in
        absent|absent-both) : ;;
        # A wrong PID of the right width must fail the content check alone.
        other) printf '%0*d\n' "${#BASHPID}" 0 >"$PGID_FILE" ;;
        extra) printf '%s\nextra\n' "$BASHPID" >"$PGID_FILE" ;;
        *) printf '%s\n' "$BASHPID" >"$PGID_FILE" ;;
    esac
    if [[ $case_name != no-receipt && $case_name != absent-both ]]; then
        printf '%s\n' "$OUTPUT_DIR/media" >"$RESULT_FILE" || exit 90
    fi
    [[ $case_name != invalid ]] || printf '\0' >>"$RESULT_FILE" || exit 91
    [[ $case_name != failed ]] || exit 7
    exit 0
}
stat() {
    if [[ $case_name == stat-failed && ${!#} == "$PGID_FILE" ]]; then
        # A correct byte count cannot override a failed measurement.
        local size
        size=$(command stat "$@") || return 1
        printf '%s\n' "$size" || return 1
        printf '%s\n' "$size" >>"$OUTPUT_DIR/stat-size"
        return 1
    fi
    command stat "$@"
}
wait_for_worker_pgid() { return "$verdict"; }
stop_worker() {
    local child='' result=0
    wait -p child "$WORKER_PID" || result=$?
    [[ ${child:-} == "$WORKER_PID" ]] || exit 92
    [[ $case_name == missing ]] || WAITED_WORKER_STATUS=$result
    [[ $case_name != uncertain ]] || return 1
    WORKER_PID=''
}
gui_cleanup_warning() { :; }
show_success_dialog() { printf 'ok %s\n' "$1"; }
show_error_with_log() { printf 'error %s\n' "$2"; }
start_download_worker
exit 93
''', encoding='utf-8')
        (self.root / 'media').write_bytes(b'media')
        startup = b'error The download process exited during startup with status 0.\n'
        unknown = b'error The download process group could not be confirmed during startup.\n'
        unconfirmed = (b'error The downloader completed, but the final media file could not be '
                       b'confirmed inside the selected destination folder. '
                       b'Check the destination folder before retrying. The file may already be there.\n')
        measured = self.root / 'stat-size'
        for case, pgid, status, message in (
            ('valid', 1, 0, f'ok {self.root}/media\n'.encode()),
            ('no-receipt', 1, 1, unconfirmed), ('absent-both', 1, 1, startup),
            ('invalid', 1, 1, unconfirmed),
            ('failed', 1, 7, b'error The download process exited during startup with status 7.\n'),
            ('missing', 1, 1, unknown), ('uncertain', 1, 1, startup), ('arte', 1, 1, startup),
            ('absent', 1, 1, startup), ('other', 1, 1, startup), ('extra', 1, 1, startup),
            ('stat-failed', 1, 1, startup),
            ('timeout', 2, 1, unknown), ('identity', 3, 1, unknown), ('delay', 4, 1, unknown),
        ):
            with self.subTest(case=case):
                measured.unlink(missing_ok=True)
                (self.root / 'pgid').unlink(missing_ok=True)
                (self.root / 'result').unlink(missing_ok=True)
                process = self.launch(['bash', str(wrapper), str(self.root), case, str(pgid)])
                output, errors = process.communicate(timeout=10)
                self.assertEqual((process.returncode, output, errors), (status, message, b''))
                self.assertEqual((self.root / 'result').exists(), case not in ('no-receipt', 'absent-both'))
                self.assertEqual((self.root / 'pgid').exists(), case not in ('absent', 'absent-both'))
                self.assertEqual((self.root / 'media').read_bytes(), b'media')
                if case == 'stat-failed':
                    size = (self.root / 'pgid').stat().st_size
                    self.assertEqual(measured.read_bytes(), f'{size}\n'.encode())

    def test_gui_cancellation_follows_the_worker_into_its_session(self):
        # The first shutdown request can arrive while the launch child still
        # belongs to the GUI session. Let that child call setsid after the GUI
        # read its SID and before the real pidfd helper checks it.
        for gate in ('launch', 'started'):
            os.mkfifo(self.root / gate, 0o600)
        source = self.source_without_main('download-video-gui.sh')
        helper = '\nsignal_owned_process() {\n'
        self.assertEqual(source.count(helper), 1)
        functions = self.root / 'gui-functions.sh'
        functions.write_text(source.replace(helper, '\ndeliver_signal() {\n'), encoding='utf-8')
        # Like the engine, act on CONT only after a graceful request.
        engine = self.root / 'engine.sh'
        engine.write_text('''#!/bin/bash
trap 'printf TERM >>"$1/requests"; echo "worker stopping" >&2; exit 143' TERM
trap 'printf CONT >>"$1/requests"' CONT
echo 'worker started'
printf S >&7
while [[ ! -e $1/release ]]; do sleep .05; done
''', encoding='utf-8')
        wrapper = self.root / 'gui.sh'
        wrapper.write_text('''#!/bin/bash
source "$1"
FIXTURE_ROOT=$2
SETSID_PROGRAM=$(command -v setsid) || exit 125
TEMP_DIR=$2/session
STATE_DIR=$2/state
mkdir -m 700 -- "${TEMP_DIR}" "${STATE_DIR}" || exit 125
PGID_FILE=${TEMP_DIR}/pgid
LOG_FILE=${TEMP_DIR}/engine.log
WORKER_IDENTITY_TOKEN=session-handoff-token
COMMAND=(bash "$2/engine.sh" "$2")
exec 8<>"$2/launch" 7<>"$2/started"
setsid() {
    IFS= read -r -t 10 -N 1 -u 8 gate || exit 125
    exec "${SETSID_PROGRAM}" "$@"
}
signal_owned_process() {
    local delivery_status=0 started=''
    if [[ ! -e ${FIXTURE_ROOT}/deliveries ]]; then
        printf G >&8 || exit 125
        IFS= read -r -t 10 -N 1 -u 7 started || exit 125
        # The worker's final stderr write must follow this GUI diagnostic.
        echo 'GUI diagnostic' >>"${LOG_FILE}" || exit 125
    fi
    deliver_signal "$@" || delivery_status=$?
    if [[ $3 == "${WORKER_PID}" ]]; then
        printf 'worker'
    else
        printf 'launcher'
    fi >>"${FIXTURE_ROOT}/deliveries"
    printf ' %s %s %s\\n' "$4" "${5-direct}" "${delivery_status}" >>"${FIXTURE_ROOT}/deliveries"
    return "${delivery_status}"
}
trap cleanup EXIT
trap 'handle_gui_signal 143' TERM
# Bash runs this trap inside the registration that start_download_worker opens.
process_is_direct_child_of_original=$(declare -f process_is_direct_child_of) || exit 125
eval "registered_${process_is_direct_child_of_original}"
process_is_direct_child_of() {
    [[ ${SIGNAL_REGISTRATION_ACTIVE} != true ]] || kill -TERM "${BASHPID}" || exit 125
    registered_process_is_direct_child_of "$@"
}
start_download_worker
exit 124
''', encoding='utf-8')
        process = self.launch(['bash', str(wrapper), str(functions), str(self.root)])
        try:
            _, errors = process.communicate(timeout=15)
            self.assertEqual((process.returncode, errors), (143, b''))
        finally:
            (self.root / 'release').touch()
        self.assertEqual((self.root / 'deliveries').read_text(encoding='utf-8'),
                         'launcher TERM direct 75\nworker TERM group 0\n')
        self.assertEqual((self.root / 'requests').read_text(encoding='utf-8'), 'TERM')
        self.assertFalse((self.root / 'session').exists(), 'confirmed shutdown kept the private session')
        self.assertFalse(self.sample_consumers()['live'], 'the engine survived a confirmed cancellation')
        logs = list((self.root / 'state').glob('download-*.log'))
        self.assertEqual(len(logs), 1)
        retained = logs[0].read_bytes()
        self.assertIn(b'worker started\nGUI diagnostic\n', retained)
        self.assertIn(b'worker stopping\n', retained)

    @staticmethod
    def hls_witness_module():
        return load_module('hls_witness', PROJECT / 'tests/hls-cancellation-witness.py')

    def exercise_hls_witness(self, mode, *, late_inventory=False, corruption=None,
                             restore_mutation=False):
        import socket
        import threading
        import types

        module = self.hls_witness_module()
        self.addCleanup(module.observer.close_utilities)
        native = self.root / 'native.py'
        native.write_text('''import os, signal, subprocess, sys
from pathlib import Path
root = Path(os.environ['HLS_FIXTURE_ROOT'])
mode = os.environ['HLS_FIXTURE_MODE']
if '--orphan' in sys.argv:
    (root / 'orphan').write_text(str(os.getpid()))
    while True: signal.pause()
if mode == 'detached':
    subprocess.run([sys.executable, '-c',
        'import subprocess,sys; subprocess.Popen(sys.argv[1:], start_new_session=True, '
        'stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)',
        sys.executable, __file__, '--orphan'], check=True)
def stopped(_number, _frame):
    (root / 'consumer-term').touch()
    if mode != 'survivor': raise SystemExit(143)
signal.signal(signal.SIGTERM, stopped)
leader = os.pidfd_open(os.getppid()) if mode == 'pipe' else None
try:
    (root / 'ready').write_text(str(os.getpid()))
    if leader is not None:
        # The stream is still held by this consumer after its actual parent exits.
        import select
        poller = select.poll()
        poller.register(leader, select.POLLIN)
        if poller.poll(3000) not in ([(leader, select.POLLIN)], [(leader, select.POLLIN | select.POLLHUP)]):
            raise RuntimeError('No exit observation for the HLS pipe leader')
finally:
    if leader is not None:
        primary = sys.exception()
        try:
            os.close(leader)
        except OSError as cleanup:
            if primary is None:
                raise
            primary.add_note(f'HLS leader handle close also failed (errno {cleanup.errno})')
if leader is not None:
    print('HLS consumer held stdout after leader exit', flush=True)
while True: signal.pause()
''')
        engine = self.root / 'engine.py'
        engine.write_text('''import os, signal, subprocess, sys
from pathlib import Path
root = Path(os.environ['HLS_FIXTURE_ROOT'])
mode = os.environ['HLS_FIXTURE_MODE']
if mode == 'premature':
    (root / 'ready').write_text(str(os.getpid()))
    raise SystemExit(143)
args = [sys.executable, str(root / 'native.py'), '--load-info-json', 'synthetic-plan']
if mode == 'absent': args = [sys.executable, '-c', 'import signal; signal.pause()']
child = subprocess.Popen(args, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=None if mode == 'pipe' else subprocess.DEVNULL,
                         stderr=None if mode == 'pipe' else subprocess.DEVNULL)
def stopped(_number, _frame):
    if mode == 'unforwarded':
        print('HLS fixture withheld consumer TERM', flush=True)
    elif mode == 'pipe':
        print('HLS pipe leader received TERM', flush=True)
    else:
        child.terminate()
    if mode not in ('unforwarded', 'survivor', 'pipe'): child.wait(timeout=3)
    if mode == 'published': (root / 'result').write_text('unexpected successful publication')
    if mode == 'success-message': print('Download completed successfully.')
    raise SystemExit(143)
signal.signal(signal.SIGTERM, stopped)
(root / 'engine-term-ready').write_text('ready')
if mode == 'absent': (root / 'ready').write_text(str(child.pid))
while True: signal.pause()
''')
        (self.root / 'saved-fragment').write_bytes(b'fixture media must remain retained')
        # This regression runs its independent oracle in the same controller.
        # Its own live Popen pins the helper PID; no engine child is excluded.
        monitor = self.observer._channel().process
        controller_children = module.direct_children

        def engine_children():
            children = controller_children()
            if monitor.poll() is None:
                children.discard(monitor.pid)
            return children

        module.direct_children = engine_children
        (self.root / 'output').mkdir(mode=0o700)
        stopping = threading.Event()
        server_errors = []

        def barrier():
            if mode == 'premature':
                return  # Only the engine reports readiness; no fragment retry takes place.
            try:
                deadline = time.monotonic() + 3
                while not (self.root / 'ready').exists():
                    if stopping.wait(.005):
                        return
                    if time.monotonic() >= deadline:
                        raise AssertionError('synthetic consumer readiness missing')
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                    connection.connect(str(witness.address))
                    connection.sendall(f'RETRY {time.monotonic_ns()}\n'.encode('ascii'))
                    connection.recv(1)
            except (ConnectionResetError, BrokenPipeError):
                pass
            except BaseException as error:
                server_errors.append(type(error).__name__)

        server = threading.Thread(target=barrier)
        # Parse and compile the capture helper before acquiring the listener or starting a thread.
        source = (PROJECT / 'tests/real-tools-integration.sh').read_text(encoding='utf-8')
        body = source.split("<<'PY_EXISTING_ASSEMBLED'\n", 1)[1].split('\nPY_EXISTING_ASSEMBLED', 1)[0]
        function = next(node for node in ast.parse(body).body
                        if isinstance(node, ast.FunctionDef) and node.name == 'capture_engine')
        process_holder = []

        placeholder_seen = False
        orphan_identities = []

        def launch(*arguments, **keywords):
            nonlocal placeholder_seen
            process = subprocess.Popen(*arguments, **keywords)
            process_holder.append(process)
            self.processes.append(process)
            # A deterministic late-inventory challenge: the real detached child
            # is already adopted before the HLS observer first sees the engine.
            self.observer.child(process)
            if mode == 'premature':
                return process
            # The consumer and the engine publish readiness independently.
            self.wait_file('engine-term-ready', process)
            consumer = int(self.wait_file('ready', process))
            row = self.observer.stat(consumer)
            if mode == 'absent':
                placeholder_seen = row is not None and row['parent'] == process.pid
            elif row is not None:
                self.observer.claim(consumer)
            if mode == 'detached':
                orphan = int(self.wait_file('orphan', process))
                row = self.observer.stat(orphan)
                self.assertIsNotNone(row, 'Detached consumer disappeared before admission')
                self.assertTrue(self.observer.register(orphan, row['start']), 'Detached consumer not authenticated')
                orphan_identities.append((str(orphan), row['start']))
            return process

        controlled = types.SimpleNamespace(Popen=launch, PIPE=subprocess.PIPE,
                                           TimeoutExpired=subprocess.TimeoutExpired,
                                           CompletedProcess=subprocess.CompletedProcess)
        namespace = dict(signal=signal, subprocess=controlled, root=self.root, sys=sys, time=time)
        exec(compile(ast.Module(body=[function], type_ignores=[]), 'real-hls-capture', 'exec'), namespace)
        witness = module.CancellationWitness(
            self.root, '/hls/missing.ts', str(native), os.getpid(), token=self.token)
        # The idempotent fallback also covers failures while preparing the injections.
        self.addCleanup(witness.close)
        observed, failure, result = [], None, None
        original_children = module.direct_children
        original_signal = witness.before_signal
        unreadable = PermissionError(errno.EACCES, 'controlled HLS census refusal')
        refused_snapshot = mock.Mock(side_effect=unreadable)
        shutdown_error = PermissionError(errno.EACCES, 'controlled HLS shutdown census refusal')
        refused_shutdown = mock.Mock(side_effect=shutdown_error)
        real_quiescent = mock.Mock(wraps=witness.quiescent)

        def observe_shutdown():
            with mock.patch.object(module.observer, 'snapshot', refused_shutdown):
                return real_quiescent()

        admission = {('absent', None): ('before_signal', 'HLS cancellation requires one active native consumer'),
                     ('normal', 'identity'): ('before_signal', 'HLS engine identity changed before cancellation'),
                     ('normal', 'peer'): ('ready', 'HLS retry barrier has an unexpected peer')}.get((mode, corruption))
        admission_code = getattr(witness, admission[0]).__code__ if admission is not None else None
        changed_engine = False
        peer_seen = False
        if corruption == 'peer':
            witness.server_pid += 1
            original_ready = witness.ready

            def observe_peer():
                nonlocal peer_seen
                with mock.patch.object(module, 'identity', wraps=module.identity) as peer_identity:
                    try:
                        return original_ready()
                    finally:
                        calls = peer_identity.call_args_list
                        peer_seen = bool(calls) and all(call == mock.call(os.getpid()) for call in calls)

            witness.ready = observe_peer

        def corrupt_signal(process):
            if corruption == 'identity':
                original_identity = module.identity

                def changed(pid):
                    nonlocal changed_engine
                    row = original_identity(pid)
                    if row is not None and pid == process.pid:
                        changed_engine = True
                        row = dict(row, start=row['start'] + 1)
                    return row

                with mock.patch.object(module, 'identity', side_effect=changed):
                    return original_signal(process)
            if corruption == 'persistent-unreadable':
                patches.enter_context(mock.patch.object(module.observer, 'snapshot', refused_snapshot))
                patches.enter_context(mock.patch.object(witness, 'quiescent', observe_shutdown))
                return original_signal(process)
            if corruption == 'unreadable':
                with mock.patch.object(module.observer, 'snapshot', refused_snapshot):
                    return original_signal(process)
            return original_signal(process)

        witness.before_signal = corrupt_signal
        private_refusal = None
        active_refusal = mode in ('unforwarded', 'survivor', 'detached') and not late_inventory
        terminal_code = witness.verify_completed.__code__
        try:
            server.start()
            with ExitStack() as patches:
                terminal = None
                if mode in ('published', 'success-message') or active_refusal:
                    terminal = patches.enter_context(mock.patch.object(
                        witness, 'verify_completed', wraps=witness.verify_completed))
                if late_inventory:
                    patches.enter_context(mock.patch.object(
                        module, 'direct_children', side_effect=lambda: original_children() & {
                            witness.engine[0] if witness.engine else -1}))
                try:
                    result = namespace['capture_engine'](
                        [sys.executable, str(engine)],
                        dict(os.environ, HLS_FIXTURE_ROOT=str(self.root), HLS_FIXTURE_MODE=mode),
                        timeout=.5 if mode == 'pipe' else 3, grace=.1,
                        cancellation=witness, cancel_observed=observed)
                except (AssertionError, PermissionError, subprocess.TimeoutExpired) as error:
                    origin_code = None
                    origin = error.__traceback__
                    while origin is not None:
                        origin_code = origin.tb_frame.f_code
                        origin = origin.tb_next
                    if admission is not None:
                        # Only the admission method itself may issue the expected refusal.
                        if (type(error) is not AssertionError or error.args != (admission[1],)
                                or origin_code is not admission_code or len(process_holder) != 1
                                or witness.engine is None or witness.engine[0] != process_holder[0].pid or observed
                                or (mode == 'absent' and not placeholder_seen)
                                or (corruption == 'identity' and not changed_engine)
                                or (corruption == 'peer' and not peer_seen)):
                            private_refusal = error
                            raise
                    if late_inventory or (mode == 'pipe' and type(error) is not subprocess.TimeoutExpired):
                        private_refusal = error
                        raise
                    if active_refusal and (
                        terminal is None or terminal.call_count != 1
                        or type(error) is not AssertionError
                        or error.args != ('HLS cancellation left an active or uncertain consumer',)
                        or origin_code is not terminal_code
                    ):
                        private_refusal = error
                        raise
                    failure = error
            if restore_mutation:
                witness.restore_fragment = lambda saved, missing: Path(saved).rename(missing)
            witness.restore_fragment(self.root / 'saved-fragment', self.root / 'restored-fragment')
            alive = self.sample_consumers()['live']
            preservation = (self.root / 'preserve-active-engine').exists()
            # Verdicts precede witness close, rescue, harvesting or fixture removal.
            if mode == 'detached':
                self.assertEqual(len(orphan_identities), 1, 'Expected one orphan admission')
                pid, start = orphan_identities[0]
                self.assertEqual(alive.get(pid, {}).get('start'), start, 'The authenticated orphan did not survive')
            if mode == 'normal' and corruption is None:
                if failure is not None:
                    self.fail(hls_witness_refusal(failure))
                if result is None:
                    self.fail('HLS capture returned no result')
                self.assertEqual(result.returncode, 143)
                self.assertTrue(observed)
                self.assertTrue(witness.completed)
                self.assertFalse(alive)
                self.assertFalse(preservation)
            elif mode == 'detached' and late_inventory:
                # Removing adopted-child discovery makes the actual oracle
                # accept a persistent new-session consumer. This counterexample
                # must be rejected by the independent assertion below.
                if result is None:
                    self.fail('Late inventory returned no capture result')
                self.assertEqual(result.returncode, 143)
                self.assertTrue(observed)
                self.assertTrue(witness.completed, 'Late inventory did not pass terminal verification')
                self.assertFalse(preservation)
                with self.assertRaisesRegex(self.failureException, 'orphan escaped'):
                    self.assertFalse(alive, 'orphan escaped the late-inventory mutant')
            else:
                self.assertIsNotNone(failure, 'HLS witness accepted an invalid cancellation')
                self.assertFalse(witness.completed)
                if corruption == 'unreadable':
                    refused_snapshot.assert_called_once_with()
                    self.assertIs(failure, unreadable)
                    self.assertFalse(observed)
                if terminal is not None:
                    terminal.assert_called_once()
                    engine_process, stdout, _stderr = terminal.call_args.args
                    self.assertIs(engine_process, process_holder[0])
                    self.assertEqual(engine_process.returncode, 143)
                    self.assertTrue(observed)
                    self.assertIs(type(failure), AssertionError)
                    if mode == 'survivor':
                        pid, start = witness.consumer
                        self.assertEqual(alive.get(str(pid), {}).get('start'), start,
                                         'The authenticated native consumer did not survive')
                    elif mode == 'unforwarded':
                        self.assertEqual(stdout.splitlines().count(b'HLS fixture withheld consumer TERM'), 1,
                                         'HLS fixture did not withhold consumer TERM exactly once')
                    elif mode == 'published':
                        self.assertTrue(str(failure) == 'HLS cancellation published a successful result',
                                        'Unexpected HLS terminal refusal')
                        self.assertTrue(witness.result.is_file(), 'HLS fixture result was not published')
                        self.assertTrue(witness.result.read_bytes() == b'unexpected successful publication',
                                        'Unexpected HLS publication payload')
                    elif mode == 'success-message':
                        self.assertTrue(str(failure) == 'HLS cancellation reported a successful download',
                                        'Unexpected HLS terminal refusal')
                        self.assertTrue(b'Download completed successfully.' in stdout.splitlines(),
                                        'HLS fixture success message was not emitted')
                if mode == 'pipe':
                    engine_process, = process_holder
                    self.assertIs(type(failure), subprocess.TimeoutExpired)
                    self.assertTrue(failure.cmd == [sys.executable, str(engine)] and failure.timeout == .5,
                                    'Wrong deadline or command for the held pipe')
                    # Only bytes from the initial timeout can establish events before capture_engine's rescue.
                    lines = (failure.output or b'').splitlines()
                    self.assertTrue(b'HLS pipe leader received TERM' in lines, 'Nominal pipe-leader TERM not observed')
                    self.assertTrue(b'HLS consumer held stdout after leader exit' in lines,
                                    'Consumer did not report the leader exit on its inherited pipe')
                    self.assertEqual(engine_process.poll(), 143)
                    self.assertIsNotNone(witness.consumer)
                    pid, start = witness.consumer
                    self.assertTrue((pid, str(start)) in observed and alive.get(str(pid), {}).get('start') == start,
                                    'The attributed HLS pipe owner was not live at the verdict')
                if mode == 'premature':
                    engine_process, = process_holder
                    self.assertEqual(int((self.root / 'ready').read_text()), engine_process.pid)
                    self.assertEqual(engine_process.returncode, 143)
                    self.assertTrue(isinstance(failure, AssertionError), 'Unexpected HLS premature failure type')
                    self.assertTrue(str(failure) == 'HLS engine ended before an observed retry cancellation',
                                    'Unexpected HLS terminal refusal')
                    self.assertTrue(not observed, 'Premature HLS exit reported a cancellation')
                if mode in ('detached', 'survivor', 'unforwarded', 'pipe'):
                    self.assertTrue(alive, 'negative control was rescued before its verdict')
                    self.assertTrue(preservation, 'live consumer lost fixture preservation')
            if corruption == 'persistent-unreadable':
                self.assertTrue(refused_snapshot.called, 'initial census injection was not reached')
                self.assertIs(failure, unreadable, 'initial census refusal did not remain primary')
                self.assertTrue(real_quiescent.called, 'bounded engine cleanup never reached the quiescence check')
                self.assertTrue(refused_shutdown.called, 'the shutdown quiescence check did not sample the refused census')
                self.assertEqual(observed, [], 'cancellation was reported after the refused census')
                self.assertTrue(preservation, 'uncertain identity lost fixture preservation')
            if mode in ('unforwarded', 'pipe'):
                self.assertFalse((self.root / 'consumer-term').exists())
            if mode in ('survivor', 'detached'):
                self.assertTrue((self.root / 'consumer-term').exists())
            def assert_preserved():
                self.assertTrue((self.root / 'saved-fragment').exists(),
                                'premature fixture restoration')
                self.assertFalse((self.root / 'restored-fragment').exists())

            if restore_mutation:
                with self.assertRaisesRegex(self.failureException, 'premature fixture restoration'):
                    assert_preserved()
            elif witness.completed:
                self.assertFalse((self.root / 'saved-fragment').exists())
                self.assertTrue((self.root / 'restored-fragment').exists())
            else:
                assert_preserved()
        finally:
            prior = sys.exception()
            with module.cleanup_steps(prior) as attempt:
                attempt('barrier stop', stopping.set)
                attempt('witness close', lambda: witness.close(primary=prior))
                if server.ident is not None:
                    attempt('barrier join', server.join, 3)
                attempt('barrier completion', lambda: self.assertFalse(server.is_alive(), 'retry barrier did not close'))
                attempt('barrier errors', self.assertEqual, server_errors, [])
            if private_refusal is not None and prior is private_refusal:
                # Cleanup receives the original refusal before unittest renders its public projection.
                raise self.failureException(hls_witness_refusal(private_refusal)) from None

    def test_hls_cancellation_active_native_consumer(self):
        self.exercise_hls_witness('normal')
        if sys.argv[1:] == ['ProcessTests.test_hls_cancellation_active_native_consumer']:
            print('HLS positive control completed', flush=True)

    def test_hls_cancellation_rejects_surviving_consumer(self):
        self.exercise_hls_witness('survivor')

    def test_hls_cancellation_rejects_unforwarded_signal(self):
        self.exercise_hls_witness('unforwarded')

    def test_hls_cancellation_rejects_detached_consumer(self):
        self.exercise_hls_witness('detached')

    def test_hls_cancellation_late_inventory_mutation_is_detected(self):
        self.exercise_hls_witness('detached', late_inventory=True)

    def test_hls_cancellation_rejects_missing_native_consumer(self):
        self.exercise_hls_witness('absent')

    def test_hls_cancellation_rejects_premature_return(self):
        self.exercise_hls_witness('premature')

    def test_hls_cancellation_rejects_replaced_identity(self):
        self.exercise_hls_witness('normal', corruption='identity')

    def test_hls_cancellation_rejects_unreadable_identity(self):
        self.exercise_hls_witness('normal', corruption='unreadable')

    def test_hls_witness_identity_revalidates_procfs_stat_esrch(self):
        module = self.hls_witness_module()
        row = dict(start=123, state='S', parent=1, group=123, session=123)
        path = Path('/proc/123/stat')
        with mock.patch.object(module.observer, 'process_row',
                               side_effect=[ProcessLookupError(errno.ESRCH, 'read race'), row]) as read:
            self.assertEqual(module.identity(123), row)
        self.assertEqual([call.args[0] for call in read.call_args_list], [path, path])
        with mock.patch.object(module.observer, 'process_row',
                               side_effect=[ProcessLookupError(errno.ESRCH, 'read race'),
                                            FileNotFoundError(errno.ENOENT, 'gone')]):
            self.assertIsNone(module.identity(123))
        replacement = dict(row, start=row['start'] + 1)
        with mock.patch.object(module.observer, 'process_row',
                               side_effect=[ProcessLookupError(errno.ESRCH, 'read race'), replacement]):
            self.assertEqual(module.identity(123), replacement)
        with mock.patch.object(module.observer, 'process_row',
                               side_effect=[ProcessLookupError(errno.ESRCH, 'read race'),
                                            ProcessLookupError(errno.ESRCH, 'still racing')]):
            with self.assertRaises(ProcessLookupError):
                module.identity(123)
        for number in (errno.EACCES, errno.EIO):
            with self.subTest(errno=number), \
                    mock.patch.object(module.observer, 'process_row',
                                      side_effect=[ProcessLookupError(errno.ESRCH, 'read race'),
                                                   OSError(number, 'retry failed')]):
                with self.assertRaises(OSError) as failure:
                    module.identity(123)
                self.assertEqual(failure.exception.errno, number)

    def test_hls_cancellation_rejects_held_pipe_after_leader_exit(self):
        self.exercise_hls_witness('pipe')

    def test_hls_cancellation_rejects_wrong_barrier_peer(self):
        self.exercise_hls_witness('normal', corruption='peer')

    def test_hls_cancellation_premature_restoration_mutation_is_detected(self):
        self.exercise_hls_witness('unforwarded', restore_mutation=True)

    def test_hls_cancellation_does_not_signal_foreign_process(self):
        guardian = self.root / 'foreign.py'
        guardian.write_text('''import signal, sys
from pathlib import Path
root = Path(sys.argv[1])
def stopped(_number, _frame):
    (root / 'foreign-signalled').touch()
    raise SystemExit(91)
for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(number, stopped)
(root / 'foreign-ready').write_text('ready')
while True: signal.pause()
''')
        foreign = self.launch([sys.executable, str(guardian), str(self.root)])
        self.wait_file('foreign-ready', foreign)
        # The HLS controller is a sibling of this separately marked process,
        # so neither ancestry nor subreaping can grant authority over it.
        with observe_foreign_hls_process(foreign, self.root / 'foreign-signalled'):
            result = subprocess.run(
                [sys.executable, '-I', '-B', str(PROJECT / 'tests/process-supervision-integration.py'),
                 'ProcessTests.test_hls_cancellation_active_native_consumer'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
            check_isolated_hls_control(result)

    def test_isolated_hls_result_checks_completion_and_exports_only_known_frames(self):
        marker = b'HLS positive control completed\n'
        check_isolated_hls_control(subprocess.CompletedProcess([], 0, marker, b''))
        for absent in (b'', marker + marker, b'private child output'):
            with self.subTest(receipt=len(absent)), self.assertRaisesRegex(
                    AssertionError, '^isolated HLS positive control did not confirm completion$'):
                check_isolated_hls_control(subprocess.CompletedProcess([], 0, absent, b''))
        diagnostic = (b'  File "real-hls-capture", line 34, in capture_engine\n'
                      b'  File "/private/fixture", line 99, in secret\nPRIVATE_FIXTURE\n')
        with self.assertRaisesRegex(AssertionError, '^isolated HLS positive control exited 1, frames capture:34$'):
            check_isolated_hls_control(subprocess.CompletedProcess([], 1, marker, diagnostic))

        header = b'hls_process_observer.ObservationError: [Errno 5] Incomplete process observation'
        packet = dict(schema=3, complete=True, errno=5, operation='stat_group', phase='query', source='unknown')
        def note(detail):
            return json.dumps({'snapshot_failure': detail}, separators=(',', ':')).encode('ascii')
        public = 'observed child snapshot errno=5 operation=stat_group phase=query source=unknown'
        for first, line, expected in (
                (header, note(packet), ', ' + public),
                (header.replace(b'Errno 5', b'Errno 2'), note(packet), ''),
                (b'UnrelatedError: PRIVATE_SENTINEL', note(packet), ''),
                (header, note(dict(packet, pid=12345)), ''),
                (header, note(dict(packet, operation='PRIVATE_SENTINEL')), ''),
                (header, note(dict(packet, operation='registered_group_syntax', phase='attribution', source='registered')), ''),
                (header, note(packet).replace(b'"errno":5', b'"errno":2,"errno":5'), '')):
            with self.subTest(expected=bool(expected)), self.assertRaises(AssertionError) as rejected:
                check_isolated_hls_control(subprocess.CompletedProcess([], 1, marker, first + b'\n' + line))
            self.assertEqual(str(rejected.exception), 'isolated HLS positive control exited 1, frames unavailable' + expected)

        distinct = header + b'\n' + note(dict(packet, operation='stat_start'))
        failure = header + b'\n' + note(packet) + b'\nDuring handling of the above exception:\n' + distinct
        with self.assertRaises(AssertionError) as ambiguous:
            check_isolated_hls_control(subprocess.CompletedProcess([], 1, marker, failure))
        self.assertEqual(str(ambiguous.exception), 'isolated HLS positive control exited 1, frames unavailable')



    def test_hls_child_failure_retains_both_foreign_observations_before_rescue(self):
        process = mock.Mock()
        marker = self.root / 'foreign-signalled'
        marker.touch()
        process.poll.return_value = -signal.SIGTERM
        child = subprocess.TimeoutExpired(['controlled-child'], 8)
        with self.assertRaises(subprocess.TimeoutExpired) as observed:
            with observe_foreign_hls_process(process, marker):
                raise child
        self.assertIs(observed.exception, child)
        process.poll.assert_called_once_with()
        self.assertEqual(child.__notes__, ['foreign HLS process exited(-15), signal marker present'])
        cases = (
            (True, True, 'foreign HLS process unknown, signal marker unknown'),
            (True, False, 'foreign HLS process unknown, signal marker present'),
            (False, True, 'foreign HLS process running, signal marker unknown'),
        )
        for poll_fails, marker_fails, expected in cases:
            poll_error = OSError(errno.EIO, 'private process refusal') if poll_fails else None
            read_marker = PermissionError('private marker refusal') if marker_fails else Path.lstat
            with (self.subTest(poll_fails=poll_fails, marker_fails=marker_fails),
                  mock.patch.object(process, 'poll', return_value=None, side_effect=poll_error) as poll,
                  mock.patch.object(Path, 'lstat', autospec=True, side_effect=read_marker) as read):
                with self.assertRaises(AssertionError) as refusal:
                    with observe_foreign_hls_process(process, marker):
                        pass
                poll.assert_called_once_with()
                read.assert_called_once_with(marker)
                self.assertEqual(refusal.exception.args, (expected,))

    def test_hls_terminal_refusal_keeps_independent_stream_evidence(self):
        module = self.hls_witness_module()
        terminal = module.CancellationWitness.verify_completed
        process = subprocess.CompletedProcess(['fixture'], 143)
        output = self.root / 'hls-terminal-output'
        output.mkdir()
        marker = b'Download completed successfully.'
        cases = ((b'PRIVATE OUT', b'PRIVATE ERR', False),
                 (b'PRIVATE OUT\n' + marker, b'', True),
                 (b'', marker + b'\nPRIVATE ERR', True),
                 (marker[:9], marker[9:], False))
        for stdout, stderr, seen in cases:
            with self.subTest(success_message=seen):
                fault = module.observer.ObservationError(errno.EIO, origin='native')
                fault.add_note('original observation')
                census = mock.Mock(side_effect=fault)
                witness = SimpleNamespace(consumer=(17, 1), descendants_at_signal=((17, 1),), descriptors={},
                                          completed=False, quiescent=census, output=output,
                                          result=output / 'result')
                with self.assertRaises(module.observer.ObservationError) as first:
                    terminal(witness, process, stdout, stderr)
                census.assert_called_once_with()
                self.assertIs(first.exception, fault)
                self.assertEqual(len(fault.__notes__), 2)
                self.assertEqual(fault.__notes__[0], 'original observation')
                public = json.loads(fault.__notes__[1])
                self.assertEqual(set(public), {'hls_terminal_quiescence'})
                self.assertEqual(set(public['hls_terminal_quiescence']), {'success_message'})
                self.assertIs(public['hls_terminal_quiescence']['success_message'], seen)
                self.assertFalse(witness.completed)

                witness.quiescent = mock.Mock(return_value=True)
                if seen:
                    with self.assertRaises(AssertionError) as refusal:
                        terminal(witness, process, stdout, stderr)
                    self.assertEqual(refusal.exception.args, ('HLS cancellation reported a successful download',))
                else:
                    terminal(witness, process, stdout, stderr)
                witness.quiescent.assert_called_once_with()
                self.assertIs(witness.completed, not seen)

    def test_hls_witness_refusal_projection(self):
        try:
            raise PermissionError(errno.EACCES, 'PRIVATE_SENTINEL')
        except PermissionError as denied:
            public = hls_witness_refusal(denied)
        self.assertRegex(public, r'^HLS witness refused permission errno=13 at test:[1-9][0-9]{0,5}$')
        record = ('AssertionError: ' + public).encode()
        child = subprocess.CompletedProcess([], 1, b'', record)
        with self.assertRaises(AssertionError) as observed:
            check_isolated_hls_control(child)
        self.assertEqual(str(observed.exception), f'isolated HLS positive control exited 1, frames unavailable, {public}')
        child.stderr = record + b' PRIVATE_SENTINEL'
        with self.assertRaisesRegex(AssertionError, '^isolated HLS positive control exited 1, frames unavailable$'):
            check_isolated_hls_control(child)

    def test_hls_cancellation_preserves_uncertain_cleanup(self):
        self.exercise_hls_witness('normal', corruption='persistent-unreadable')

    def test_hls_cancellation_rejects_successful_publication(self):
        self.exercise_hls_witness('published')

    def test_hls_cancellation_rejects_success_message(self):
        self.exercise_hls_witness('success-message')

    def test_observer_orphan_session_and_url(self):
        child = self.child()
        launcher = self.root / 'launcher.py'
        launcher.write_text('''import subprocess, sys, time
from pathlib import Path
subprocess.Popen([sys.executable, sys.argv[1], 'https://synthetic.invalid/observer'], start_new_session=True)
while not Path(sys.argv[1]).with_name('ready').exists(): time.sleep(.01)
''')
        p = self.launch([sys.executable, str(launcher), str(child)])
        consumer = int(self.wait_file('ready', p))
        self.assertEqual(p.wait(timeout=5), 0)
        state = self.sample_consumers()
        row = state['live'][str(consumer)]
        self.assertEqual(row['session'], consumer, 'orphan did not start a new session')
        # Exercise the actual Zenity harness verdict, before any rescue. A
        # surviving new-session worker must turn the qualification red itself.
        (self.root / 'processes-current.json').write_text(json.dumps(state))
        harness = self.root / 'harness-functions.sh'
        harness.write_text((PROJECT / 'tests/zenity-real-session-qualification.sh').read_text().rsplit('\nmain "$@"', 1)[0])
        verdict = subprocess.run(['bash', '-c', '''source "$1"
sleep .01 &
WATCHER_PID=$!
assert_no_residual_processes "$2" "$2/stop"
''', 'bash', str(harness), str(self.root)], capture_output=True)
        self.assertEqual(verdict.returncode, 65, 'Zenity harness accepted a surviving new-session worker before rescue')
        self.assertIn(b'surviving qualification descendants', verdict.stderr)
        self.assertIn((consumer, row['start']), state['url_in_argv'],
                      'synthetic URL escaped the independent observer')
        self.assertNotIn(str(os.getpid()), state['live'])
        self.assertEqual(self.sample_consumers()['live'][str(consumer)]['start'], row['start'],
                         'harness did not retain the same witness through its verdict')

    def timeout_pidfd_terminal(self, descriptor):
        readiness = select.poll()
        readiness.register(descriptor, select.POLLIN)
        events = readiness.poll(0)
        if not events:
            return False
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], descriptor)
        self.assertTrue(events[0][1] & select.POLLIN)
        self.assertFalse(events[0][1] & ~(select.POLLIN | select.POLLHUP))
        return True

    def admit_timeout_launcher(self, identities, descriptors, release):
        # The fixture's voluntary exit must follow its first complete privacy
        # observation. The production timeout remains armed throughout; a late
        # or failed observation cannot authorize release or repair its refusal.
        for descriptor in descriptors.values():
            self.assertFalse(self.timeout_pidfd_terminal(descriptor),
                             'fixture terminated before initial observation')
        state = self.sample_consumers()
        self.assertFalse(state['url_in_argv'], 'initial fixture observation found a URL')
        for pid, row in identities.items():
            self.assertIn(str(pid), state['live'], 'fixture missing from initial observation')
            for field in ('start', 'parent', 'group', 'session'):
                self.assertEqual(state['live'][str(pid)][field], row[field],
                                 'initial fixture identity changed')
        for descriptor in descriptors.values():
            self.assertFalse(self.timeout_pidfd_terminal(descriptor),
                             'fixture terminated during initial observation')
        self.assertEqual(os.write(release, b'R'), 1, 'launcher acknowledgement was not written')

    def test_timeout_admission_requires_current_complete_observation(self):
        identities = {101: {'start': 11, 'parent': 100, 'group': 101, 'session': 101},
                      102: {'start': 12, 'parent': 101, 'group': 102, 'session': 101}}
        descriptors = {101: 201, 102: 202}
        cases = ('valid', 'missing', 'reused', 'privacy', 'terminal-before', 'terminal-after',
                 'esrch', 'eacces', 'eio', 'missing-ack')
        refusals = {
            'missing': 'fixture missing from initial observation',
            'reused': 'initial fixture identity changed',
            'privacy': 'initial fixture observation found a URL',
            'terminal-before': 'fixture terminated before initial observation',
            'terminal-after': 'fixture terminated during initial observation',
            'missing-ack': 'launcher acknowledgement was not written',
        }
        for case in cases:
            with self.subTest(case=case):
                state = {'live': {str(pid): dict(row) for pid, row in identities.items()},
                         'url_in_argv': []}
                if case == 'missing':
                    state['live'].pop('101')
                elif case == 'reused':
                    state['live']['101']['start'] += 1
                elif case == 'privacy':
                    state['url_in_argv'] = [(102, 12)]
                events = []
                reads, writes = os.pipe()
                os.set_blocking(reads, False)
                original_write = os.write
                error = None
                if case in ('esrch', 'eacces', 'eio'):
                    error = observer.ObservationError(
                        {'esrch': errno.ESRCH, 'eacces': errno.EACCES, 'eio': errno.EIO}[case],
                        'synthetic initial observation refusal')

                def terminal(descriptor):
                    events.append(('pidfd', descriptor))
                    return ((case == 'terminal-before' and len(events) == 1)
                            or (case == 'terminal-after' and len(events) == 4))

                def sample():
                    events.append(('sample',))
                    if error is not None:
                        raise error
                    return state

                def write(descriptor, payload):
                    events.append(('ack',))
                    self.assertEqual((descriptor, payload), (writes, b'R'))
                    return 0 if case == 'missing-ack' else original_write(descriptor, payload)

                try:
                    with mock.patch.object(self, 'timeout_pidfd_terminal', side_effect=terminal), \
                            mock.patch.object(self, 'sample_consumers', side_effect=sample), \
                            mock.patch.object(os, 'write', side_effect=write):
                        if case == 'valid':
                            self.admit_timeout_launcher(identities, descriptors, writes)
                        elif error is not None:
                            with self.assertRaises(observer.ObservationError) as caught:
                                self.admit_timeout_launcher(identities, descriptors, writes)
                            self.assertIs(caught.exception, error)
                        else:
                            with self.assertRaisesRegex(self.failureException, re.escape(refusals[case]) + '$'):
                                self.admit_timeout_launcher(identities, descriptors, writes)
                    if case in ('valid', 'missing-ack'):
                        self.assertEqual(events, [('pidfd', 201), ('pidfd', 202), ('sample',),
                                                  ('pidfd', 201), ('pidfd', 202), ('ack',)])
                    else:
                        self.assertNotIn(('ack',), events)
                    if case == 'valid':
                        self.assertEqual(os.read(reads, 2), b'R')
                    else:
                        with self.assertRaises(BlockingIOError):
                            os.read(reads, 1)
                finally:
                    os.close(reads)
                    os.close(writes)

    def test_timeout_early_leader_resistant_descendant_holding_pipe(self):
        child = self.child(resistant=True, new_group=True)
        launcher = self.root / 'launch.py'
        launcher.write_text('''import os, subprocess, sys, time
from pathlib import Path
subprocess.Popen([sys.executable, sys.argv[1]])
while not Path(sys.argv[1]).with_name('ready').exists(): time.sleep(.01)
if os.read(int(sys.argv[2]), 1) != b'R': raise SystemExit(70)
''')
        admission, release = os.pipe()
        with os.fdopen(release, 'wb', buffering=0) as acknowledgement:
            try:
                p = subprocess.Popen(
                    [sys.executable, str(SOURCE_DIR / 'private-process-supervisor.py'),
                     '--timeout', '.3', '--grace', '.2', '--', sys.executable,
                     str(launcher), str(child), str(admission)], pass_fds=(admission,),
                    env=dict(os.environ, YTDLP_QUALIFICATION_TOKEN=self.token),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
                self.processes.append(p)
                self.observer.child(p)
            finally:
                os.close(admission)
            consumer = int(self.wait_file('ready', p))
            consumer_row = observer.current_process(consumer)
            self.assertIsNotNone(consumer_row)
            leader = consumer_row['parent']
            leader_row = observer.current_process(leader)
            self.assertIsNotNone(leader_row)
            self.assertEqual((leader_row['parent'], leader_row['group'], leader_row['session']),
                             (p.pid, leader, leader))
            self.assertEqual((consumer_row['group'], consumer_row['session']), (consumer, leader))
            identities = {leader: leader_row, consumer: consumer_row}
            descriptors = {}
            for pid, row in identities.items():
                descriptor = os.pidfd_open(pid)
                self.addCleanup(os.close, descriptor)
                current = observer.current_process(pid)
                self.assertIsNotNone(current)
                for field in ('start', 'parent', 'group', 'session'):
                    self.assertEqual(current[field], row[field], 'pidfd fixture identity changed')
                descriptors[pid] = descriptor
            self.admit_timeout_launcher(identities, descriptors, acknowledgement.fileno())
        deadline = time.monotonic() + 5
        while not self.timeout_pidfd_terminal(descriptors[leader]):
            self.assertIsNone(p.poll(), 'supervisor returned before launcher retirement')
            self.assertLess(time.monotonic(), deadline, 'launcher did not acknowledge release')
            time.sleep(.001)
        # The supervisor pins its zombie child. Check raw exit_code as well as
        # identity: terminal readiness alone could be TERM, not voluntary exit.
        fields = Path(f'/proc/{leader}/stat').read_text(
            encoding='ascii', errors='surrogateescape').rsplit(') ', 1)[1].split()
        self.assertEqual((int(fields[19]), fields[0], int(fields[1])),
                         (leader_row['start'], 'Z', p.pid))
        self.assertEqual(int(fields[49]), 0, 'launcher did not exit normally after observation')
        self.assertFalse(self.timeout_pidfd_terminal(descriptors[consumer]))
        self.assertFalse((self.root / 'term').exists(), 'timeout preceded the early leader exit')
        self.assertIsNone(p.poll(), 'supervisor returned while the descendant remained live')
        # Pipe EOF must not hide a premature supervisor return. Check the
        # authenticated last FD holder immediately after wait(), before drain.
        self.assertEqual(p.wait(timeout=5), 137)
        self.assertTrue(self.timeout_pidfd_terminal(descriptors[consumer]),
                        'supervisor returned before last FD holder stopped')
        p.communicate(timeout=5)
        self.assertTrue((self.root / 'term').exists())
        self.assertFalse(self.sample_consumers()['live'], 'timeout returned before last FD holder stopped')

        # A child can stall on either side of setsid, before exec. Capture
        # the real wait result so pipe EOF or a rescue cannot pass as KILL.
        startup = self.root / 'startup.py'
        startup.write_text('''import importlib.util, os, signal, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('timed', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
setsid, waitpid = os.setsid, os.waitpid
marker = Path(sys.argv[2])
live_fault = marker.name in ('live-fault', 'cancel-fault')
wait_for_marker = live_fault or marker.name == 'after'
if wait_for_marker or marker.name in ('refused', 'cancelled', 'double-fault'):
    import errno
    import time
    probe = module.check_capabilities
    refusal = OSError(errno.EAGAIN, 'fork refused')
    original_mask = signal.pthread_sigmask
    owner = os.getpid()
    def restore_mask(how, values):
        if how == signal.SIG_BLOCK and marker.name == 'cancel-fault':
            # Record SIGINT before blocking it. A merely pending signal is different.
            os.kill(owner, signal.SIGINT)
        if how == signal.SIG_SETMASK and os.getpid() == owner:
            if wait_for_marker:
                # For 'after', arm the short timeout only once the child
                # has published its post-setsid identity.
                deadline = time.monotonic() + 3
                while not marker.exists():
                    if time.monotonic() >= deadline:
                        raise TimeoutError('missing child marker')
                    time.sleep(.005)
                if marker.name == 'after':
                    return original_mask(how, values)
            print('restore', flush=True)
            raise PermissionError(errno.EPERM, 'private restore marker')
        return original_mask(how, values)
    def deny():
        print('fork', flush=True)
        if marker.name == 'cancelled':
            os.kill(os.getpid(), signal.SIGINT)
        raise refusal
    def admit():
        probe()
        if not wait_for_marker:
            os.fork = deny
        if wait_for_marker or marker.name == 'double-fault':
            signal.pthread_sigmask = restore_mask
    module.check_capabilities = admit
if marker.name in ('refused', 'cancelled', 'double-fault'):
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    try:
        status = module.supervise(['/bin/false'], 1, .1)
    except OSError as error:
        if error is not refusal:
            raise
        status = 81
    if marker.name == 'double-fault':
        original_mask(signal.SIG_SETMASK, previous)
    if signal.pthread_sigmask(signal.SIG_BLOCK, []) != previous:
        sys.exit(82)
    sys.exit(status)
if marker.name == 'reparented':
    # The child has lost its original supervisor. Executing anything is a failure.
    os.getppid = lambda: 0
    os.execvp = lambda *_: os._exit(83)
    sys.exit(module.supervise(['/bin/true'], 3, .15))
def hold():
    if marker.name == 'after':
        setsid()
    pid = os.getpid()
    if (os.getsid(0) == pid) != (marker.name == 'after'):
        os._exit(81)
    signal.alarm(8)
    temporary = marker.with_suffix('.tmp')
    temporary.write_text(str(pid), encoding='ascii')
    temporary.replace(marker)
    signal.pause()
    os._exit(82)
def collect(pid, options):
    result = waitpid(pid, options)
    if marker.exists():
        print(result[0], os.waitstatus_to_exitcode(result[1]), flush=True)
    return result
os.setsid, os.waitpid = hold, collect
sys.exit(module.supervise([sys.executable, '-c', 'raise SystemExit(83)'],
                          6 if marker.name == 'before' or live_fault else .3, .15))
''', encoding='utf-8')
        for phase, expected_status in (('refused', 81), ('cancelled', 130), ('double-fault', 81),
                                       ('reparented', 127), ('before', 130), ('after', 137),
                                       ('live-fault', 69), ('cancel-fault', 130)):
            with self.subTest(startup=phase):
                pending = self.launch([sys.executable, '-I', '-B', str(startup),
                                       str(SOURCE_DIR / 'private-process-supervisor.py'), str(self.root / phase)])
                if phase in ('refused', 'cancelled', 'double-fault', 'reparented'):
                    out, err = pending.communicate(timeout=4)
                    expected = {'double-fault': b'fork\nrestore\n', 'reparented': b''}.get(phase, b'fork\n')
                    self.assertEqual((out, err), (expected, b''))
                    self.assertEqual(pending.returncode, expected_status)
                    continue
                held = int(self.wait_file(phase, pending))
                if phase == 'before':
                    pending.send_signal(signal.SIGINT)
                out, err = pending.communicate(timeout=4)
                self.assertEqual(pending.returncode, expected_status, (out, err))
                expected = f'{held} {-signal.SIGKILL}\n'.encode('ascii')
                if phase in ('live-fault', 'cancel-fault'):
                    expected = b'restore\n' + expected
                self.assertEqual(out, expected)
                if phase == 'live-fault':
                    self.assertEqual(err, b'Error: process supervision failed. The command may have run. '
                                          b'cause=PermissionError errno=1\n')
                else:
                    self.assertEqual(err, b'')
                self.assertFalse(self.sample_consumers()['live'])

    def test_observer_intentionally_opened_external_application(self):
        child = self.child()
        p = self.launch(['env', 'YTDLP_QUALIFICATION_EXTERNAL=1', sys.executable, str(child)])
        self.assertEqual(int(self.wait_file('ready', p)), p.pid)
        self.observer.claim(p.pid)
        self.assertFalse(self.sample_consumers()['live'])
        self.assertIsNone(p.poll(), 'observation must not signal the opened application')
        row = self.observer.stat(p.pid)
        self.assertIsNotNone(row)
        self.assertIn((p.pid, row['start']), self.observer.external)
        self.assertNotIn(row['state'], ('T', 't', 'Z', 'X'))
        self.assertFalse((self.root / 'term').exists())

    def test_runtime_removal_has_no_allocation_alarm(self):
        manager = self.root / 'manager.sh'
        source = (SOURCE_DIR / 'runtime-manager.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        manager.write_text(source.removesuffix('main "$@"\n') + r'''
export PATH="$1:$PATH"
exec {LOCK_FD}>"$1/update.lock" || exit 81
flock -x "$LOCK_FD" || exit 82
register_runtime_temporary work "$1/work" directory || exit 83
remove_runtime_temporary work || exit 84
release_runtime_lock
''', encoding='utf-8')
        tool = self.root / 'rm'
        tool.write_text(r'''#!/usr/bin/python3 -ISB
from pathlib import Path
import os
import signal
import sys

root = Path(__file__).parent
assert sys.argv[1:] == ["-rf", "--", str(root / "work")]
assert all(signal.getsignal(s) == signal.SIG_IGN for s in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM))
lock = (root / "update.lock").stat()
assert not any(f.exists() and os.path.samestat(f.stat(), lock) for f in Path("/proc/self/fd").iterdir())
# Check the inherited timer directly, without delaying every stress run.
(root / "alarm").write_text(str(signal.alarm(0)))
os.execv("/usr/bin/rm", ["rm", *sys.argv[1:]])
''', encoding='utf-8')
        tool.chmod(0o700)
        work = self.root / 'work'
        work.mkdir()
        (work / 'result').touch()
        p = self.launch(['bash', str(manager), str(self.root)])
        out, err = p.communicate(timeout=6)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual((out, err), (b'', b''))
        self.assertEqual((self.root / 'alarm').read_bytes(), b'0')
        self.assertFalse(os.path.lexists(work))

    def test_runtime_temporary_group_retirement(self):
        manager = self.root / 'manager.sh'
        source = (SOURCE_DIR / 'runtime-manager.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        manager.write_text(source.removesuffix('main "$@"\n') + r'''
export HOME=$1 TARGET=$2 MANAGER_PID=$BASHPID PATH="${1%/*}:$PATH"
initialize_runtime_layout() { return 0; }
initialize_runtime_platform() { return 0; }
prepare_runtime_storage() { return 0; }
exec_timed() { printf 'ok\n'; }
dispatch_runtime_command() {
    if [[ $TARGET == probe ]]; then
        RUNTIME_ROOT=$HOME
        capture_bounded_timed_output reply fixture 5 true
        exit 84
    fi
    RUNTIME_TEMP_REGISTRATION_ACTIVE=true
    register_runtime_temporary work "$HOME/work" directory || { finish_runtime_temp_registration; exit 81; }
    finish_runtime_temp_registration
    remove_runtime_temporary work || exit 82
    exit 83
}
main require
''', encoding='utf-8')
        for step in ('stat', 'rm'):
            tool = self.root / step
            tool.write_text(r'''#!/usr/bin/env bash
set -eu
tool=${0##*/}
step=$tool
if [[ $TARGET != probe ]]; then
    if [[ $tool == stat ]]; then
        [[ $LC_ALL == C && $# == 4 && $3 == -- ]] || exit 90
        if [[ $1 == -c && $2 == '%d:%i' && $4 == "$HOME/work" ]]; then
            step=name
        elif [[ $1 == -Lc && $2 == '%d:%i:%u' &&
            $4 =~ ^/proc/${MANAGER_PID}/fd/[0123456789]+$ && $4 -ef $HOME/work ]]; then
            step=descriptor
        else
            exit 91
        fi
    else
        [[ $tool == rm && $# == 3 && $1 == -rf && $2 == -- && $3 == "$HOME/work" ]] || exit 92
    fi
fi
printf '%s\n' "$step" >>"$HOME/calls"
mapfile -t calls <"$HOME/calls"
if [[ ${#calls[@]} == "$TARGET" || ($TARGET == probe && $tool == rm) ]]; then
    printf '%s\n' "$BASHPID" >"$HOME/ready"
    IFS= read -rt 5 answer <>"$HOME/gate"
fi
exec "/usr/bin/$tool" "$@"
''', encoding='utf-8')
            tool.chmod(0o700)
        registration = ['name', 'descriptor', 'name', 'name', 'rm']
        for index in [*range(1, len(registration) + 1), 'probe']:
            with self.subTest(call=index), ExitStack() as stack:
                root = self.root / str(index)
                root.mkdir()
                if index != 'probe':
                    (root / 'work').mkdir()
                os.mkfifo(root / 'gate')
                gate = os.open(root / 'gate', os.O_RDWR | os.O_NONBLOCK)
                stack.callback(os.close, gate)
                p = self.launch(['bash', str(manager), str(root), str(index)])
                try:
                    pid = int(self.wait_file(f'{index}/ready', p))
                    self.observer.claim(pid)
                    if index == 'probe':
                        capture, = root.glob('.runtime-probe.*')
                        self.assertEqual(capture.read_bytes(), b'ok\n')
                    for member in (p.pid, pid):
                        self.assertEqual(os.getsid(member), p.pid)
                        self.assertEqual(os.getpgid(member), p.pid)
                    self.assertIsNone(p.poll())
                    os.killpg(p.pid, signal.SIGTERM)
                finally:
                    os.write(gate, b'go\n')
                out, err = p.communicate(timeout=6)
                self.assertEqual(p.returncode, 143, err)
                self.assertEqual((out, err), (b'', b''))
                expected = ['stat', 'rm'] if index == 'probe' else registration
                self.assertEqual((root / 'calls').read_text().splitlines(), expected)
                self.assertEqual(list(root.glob('.runtime-probe.*')), [])
                self.assertFalse(os.path.lexists(root / 'work'))
                self.assertEqual(self.sample_consumers()['live'], {})

    def test_runtime_marker_interruption(self):
        manager = self.root / 'manager.sh'
        source = (SOURCE_DIR / 'runtime-manager.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        manager.write_text(source.removesuffix('main "$@"\n') + r'''
export HOME=$1 TARGET=$2 STEP=$3 PATH="${1%/*}:$PATH"
initialize_runtime_layout() { return 0; }
initialize_runtime_platform() { return 0; }
prepare_runtime_storage() { record_runtime_data_home "$HOME/custom"; }
dispatch_runtime_command() { exit 81; }
main require
''', encoding='utf-8')
        steps = ('mktemp', 'chmod', 'mv')
        for step in steps:
            tool = self.root / step
            tool.write_text(r'''#!/usr/bin/env bash
set -eu
tool=${0##*/}
if [[ $* == *"$TARGET."* && -s $HOME/interruptions ]]; then
    printf 'unexpected %s\n' "$tool" >>"$HOME/interruptions"
    exit 82
fi
if [[ $tool == "${STEP%-ok}" && $* == *"$TARGET."* ]]; then
    if [[ $tool == mktemp ]]; then path=$(/usr/bin/mktemp "$@"); fi
    printf '%s\n' "$STEP" >>"$HOME/interruptions"
    IFS= read -rt 5 answer <>"$HOME/gate"
    if [[ $tool == mktemp ]]; then
        printf '%s\n' "$path"
        exit 0
    elif [[ $STEP == chmod-ok ]]; then
        /usr/bin/chmod "$@"
        printf 'secured\n' >>"$HOME/interruptions"
        exit 0
    fi
    exit 1
fi
exec "/usr/bin/$tool" "$@"
''', encoding='utf-8')
            tool.chmod(0o700)
        for target in ('.runtime-owner', '.runtime-data-home'):
            for step in (*steps, 'chmod-ok'):
                with self.subTest(target=target, step=step), ExitStack() as stack:
                    home = self.root / f'{target}-{step}'
                    home.mkdir(mode=0o700)
                    os.mkfifo(home / 'gate')
                    gate = os.open(home / 'gate', os.O_RDWR | os.O_NONBLOCK)
                    stack.callback(os.close, gate)
                    p = self.launch(['bash', str(manager), str(home), target, step])
                    try:
                        self.assertEqual(self.wait_file(f'{home.name}/interruptions', p), step + '\n')
                        self.assertEqual(len(list(home.rglob(target + '.*'))), 1)
                        self.assertIsNone(p.poll())
                        descriptor = os.pidfd_open(p.pid)
                        stack.callback(os.close, descriptor)
                        signal.pidfd_send_signal(descriptor, signal.SIGTERM)
                    finally:
                        os.write(gate, b'go\n')
                    out, err = p.communicate(timeout=6)
                    self.assertEqual(p.returncode, 143, err)
                    self.assertEqual(out, b'')
                    expected = step + '\n'
                    if step == 'chmod-ok':
                        expected += 'secured\n'
                    if step in ('mktemp', 'chmod-ok'):
                        self.assertEqual(err, b'')
                    self.assertEqual((home / 'interruptions').read_text(), expected)
                    files = sorted(x.name for x in home.rglob('*') if not x.is_dir() and x.name != 'gate')
                    prior = ['.package-runtime-owner-v1'] if target == '.runtime-data-home' else []
                    self.assertEqual(files, [*prior, 'interruptions'])

    def test_runtime_group_term_during_temporary_allocation(self):
        manager = self.root / 'manager.sh'
        source = (SOURCE_DIR / 'runtime-manager.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        manager.write_text(source.removesuffix('main "$@"\n') + r'''
export RUNTIME_ROOT=$1 TARGET=$2 PATH="${1%/*}:$PATH"
YTDLP_ROOT=$1 DENO_ROOT=$1 YTDLP_ASSET=yt-dlp_linux
initialize_runtime_layout() { return 0; }
initialize_runtime_platform() { return 0; }
prepare_runtime_storage() { return 0; }
reuse_installed_ytdlp_version() { return 1; }
reuse_installed_deno_version() { return 1; }
run_timed() { [[ $2 == gpgconf ]]; }
run_curl() { : >"$RUNTIME_ROOT/late"; return 1; }
exec_timed() { : >"$RUNTIME_ROOT/late"; return 1; }
dispatch_runtime_command() {
    exec {LOCK_FD}>"$RUNTIME_ROOT/update.lock" || exit 81
    flock -x "$LOCK_FD" || exit 82
    case $TARGET in
        .runtime-probe) capture_bounded_timed_output reply probe 5 true ;;
        .deno-bootstrap) bootstrap_deno_version 2.8.0 ;;
        *) bootstrap_ytdlp_version 2026.06.09 ;;
    esac
    exit 83
}
main require
''', encoding='utf-8')
        allocator = self.root / 'mktemp'
        allocator.write_text(r'''#!/usr/bin/env bash
set -eu
template=${!#}
name=${template%.*}
if [[ $name == .yt-dlp-gpg ]]; then
    set -- -d --tmpdir="$RUNTIME_ROOT" "$template"
fi
path=$(/usr/bin/mktemp "$@")
printf '%s\n' "$name" >>"$RUNTIME_ROOT/calls"
if [[ $name == "$TARGET" ]]; then
    # Hold the name back until the whole private group has received TERM.
    printf '%s\n' "$BASHPID" >"$RUNTIME_ROOT/ready"
    IFS= read -rt 5 answer <>"$RUNTIME_ROOT/gate"
fi
printf '%s\n' "$path"
''', encoding='utf-8')
        allocator.chmod(0o700)
        for label in ('.runtime-probe', '.yt-dlp-bootstrap', '.yt-dlp-gpg', '.deno-bootstrap'):
            with self.subTest(target=label), ExitStack() as stack:
                root = self.root / label
                root.mkdir()
                os.mkfifo(root / 'gate')
                gate = os.open(root / 'gate', os.O_RDWR | os.O_NONBLOCK)
                stack.callback(os.close, gate)
                p = self.launch(['bash', str(manager), str(root), label])
                pid = int(self.wait_file(f'{label}/ready', p))
                self.observer.claim(pid)
                descriptor = os.pidfd_open(pid)
                stack.callback(os.close, descriptor)
                try:
                    self.assertEqual(len(list(root.glob(label + '.*'))), 1)
                    row = self.observer.stat(pid)
                    self.assertIsNotNone(row)
                    self.assertEqual(row['parent'], p.pid)
                    lock = root / 'update.lock'
                    self.assertFalse(any(f.samefile(lock) for f in Path(f'/proc/{pid}/fd').iterdir()))
                    for member in (p.pid, pid):
                        self.assertEqual(os.getsid(member), p.pid)
                        self.assertEqual(os.getpgid(member), p.pid)
                    self.assertIsNone(p.poll())
                    os.killpg(p.pid, signal.SIGTERM)
                finally:
                    os.write(gate, b'go\n')
                p.communicate(timeout=6)
                self.assertEqual(p.returncode, 143)
                self.assertTrue(self.timeout_pidfd_terminal(descriptor))
                self.assertEqual(self.sample_consumers()['live'], {})
                expected = ['.yt-dlp-bootstrap', label] if label == '.yt-dlp-gpg' else [label]
                self.assertEqual((root / 'calls').read_text(encoding='ascii').splitlines(), expected)
                self.assertEqual(sorted(x.name for x in root.iterdir()), ['calls', 'gate', 'ready', 'update.lock'])

        # A non-cooperating allocator must still stop. No path is published,
        # so the manager must never start the probe or retry the allocation.
        root = self.root / 'stalled'
        root.mkdir()
        allocator.write_text(r'''#!/usr/bin/python3 -ISB
import os
from pathlib import Path
import signal

root = Path(os.environ["RUNTIME_ROOT"])
with (root / "calls").open("a") as log:
    print(os.getpid(), file=log)
if signal.getsignal(signal.SIGTERM) != signal.SIG_IGN:
    raise SystemExit(90)
(root / "ready").write_text(str(os.getpid()))
signal.pause()
''', encoding='utf-8')
        p = self.launch(['bash', str(manager), str(root), '.runtime-probe'])
        pid = int(self.wait_file('stalled/ready', p))
        self.observer.claim(pid)
        with ExitStack() as stack:
            descriptor = os.pidfd_open(pid)
            stack.callback(os.close, descriptor)
            for member in (p.pid, pid):
                self.assertEqual(os.getsid(member), p.pid)
                self.assertEqual(os.getpgid(member), p.pid)
            self.assertIsNone(p.poll())
            os.killpg(p.pid, signal.SIGTERM)
            p.communicate(timeout=9)
            self.assertEqual(p.returncode, 143)
            self.assertTrue(self.timeout_pidfd_terminal(descriptor))
            self.assertEqual(self.sample_consumers()['live'], {})
        self.assertEqual((root / 'calls').read_text(encoding='ascii').splitlines(), [str(pid)])
        self.assertEqual(sorted(x.name for x in root.iterdir()), ['calls', 'ready', 'update.lock'])

    def test_runtime_capture_distinguishes_reader_failure_from_shutdown(self):
        source = (SOURCE_DIR / 'runtime-manager.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        manager = self.root / 'reader.sh'
        manager.write_text(source.removesuffix('main "$@"\n') + r'''
RUNTIME_ROOT=$1
supervisor_status=$2
reader_status=$3
requested_status=$4
create_runtime_temporary() { mktemp "$@"; }
exec_timed() { return "$supervisor_status"; }
exec_runtime_child() { return "$reader_status"; }
run_child() { command "$@"; }
retire_runtime_path() {
    rm "$@" || return 1
    if [[ -n $requested_status ]]; then
        request_runtime_shutdown "$requested_status"
    fi
}
capture_bounded_timed_output result fixture 1 true
''', encoding='utf-8')
        failure = b'Error: unable to capture bounded output from fixture.\n'
        for producer, reader, request, status, diagnostic in (
            ('0', '143', '143', 143, b''),
            ('0', '143', '', 70, failure),
            ('0', '1', '143', 143, failure),
            ('17', '142', '', 17, b'Error: timed out draining output from fixture.\n'),
        ):
            with self.subTest(producer=producer, reader=reader, request=request):
                p = self.launch(['bash', str(manager), str(self.root), producer, reader, request])
                streams = p.communicate(timeout=5)
                self.assertEqual(p.returncode, status)
                self.assertEqual(streams, (b'', diagnostic))
                self.assertEqual(list(self.root.glob('.runtime-probe.*')), [])

    def test_runtime_group_signal_waits_for_active_probe(self):
        import fcntl

        manager = self.root / 'manager.sh'
        source = (SOURCE_DIR / 'runtime-manager.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        manager.write_text(source.removesuffix('main "$@"\n') + r'''
initialize_runtime_layout() { return 0; }
initialize_runtime_policy() { RUNTIME_VALIDATE_TIMEOUT_SECONDS=12; }
initialize_runtime_platform() { return 0; }
prepare_runtime_storage() { return 0; }
fixture_args=("$@")
dispatch_runtime_command() {
    set -- "${fixture_args[@]}"
    SCRIPT_DIR=$1
    RUNTIME_ROOT=$2
    if [[ ${3:-} == allocation ]]; then
        export RUNTIME_ROOT RUNTIME_CLEANUP_OWNER_BASHPID PATH="$RUNTIME_ROOT:$PATH"
        exec_timed() { : >"$RUNTIME_ROOT/launched"; return 71; }
        capture_bounded_timed_output reply probe 12 true
        exit 83
    fi
    mkdir -m700 "$2/work" || exit 81
    register_runtime_temporary work "$2/work" directory || exit 82
    exec {LOCK_FD}>"$2/update.lock" || exit 83
    flock -x "$LOCK_FD" || exit 84
    validate_ytdlp "$2/probe"
}
main require
''', encoding='utf-8')
        early = self.root / 'allocation'
        early.mkdir()
        allocator = early / 'mktemp'
        allocator.write_text(r'''#!/usr/bin/env bash
/usr/bin/mktemp "$@" || exit 81
kill -TERM "$RUNTIME_CLEANUP_OWNER_BASHPID" || exit 82
: >"$RUNTIME_ROOT/injected"
''', encoding='utf-8')
        allocator.chmod(0o700)
        p = self.launch(['bash', str(manager), str(SOURCE_DIR), str(early), 'allocation'])
        p.communicate(timeout=5)
        self.assertEqual(p.returncode, 143)
        self.assertTrue((early / 'injected').is_file())
        self.assertEqual(list(early.glob('.runtime-probe.*')), [])
        self.assertFalse((early / 'launched').exists())
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=number), ExitStack() as stack:
                label = str(int(number))
                root = self.root / label
                root.mkdir()
                probe = root / 'probe'
                probe.write_text(r'''#!/usr/bin/python3 -I
from pathlib import Path
import os, signal, sys, time
root = Path(__file__).parent
if (sys.argv[1:] != ['--ignore-config', '--no-plugin-dirs', '--no-update', '--version']
        or os.getenv('YTDLP_NO_PLUGINS') != '1'):
    raise SystemExit(71)
def publish(name, value):
    pending = root / ('.' + name)
    pending.write_text(str(value), encoding='ascii')
    pending.replace(root / name)
def stop(number, frame):
    publish('received', number)
    deadline = time.monotonic() + 4
    while not (root / 'release').exists():
        if time.monotonic() >= deadline:
            raise SystemExit(72)
        time.sleep(.01)
    publish('last-access', (root / 'work/resource').read_text(encoding='ascii'))
    raise SystemExit(0)
for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, stop)
(root / 'work/resource').write_text('kept', encoding='ascii')
publish('ready', os.getpid())
while True:
    signal.pause()
''', encoding='utf-8')
                probe.chmod(0o700)
                p = self.launch(['bash', '-O', 'lastpipe', str(manager), str(SOURCE_DIR), str(root)])
                pid = int(self.wait_file(f'{label}/ready', p))
                self.observer.claim(pid)
                descriptor = os.pidfd_open(pid)
                stack.callback(os.close, descriptor)
                supervisor = self.observer.stat(pid)['parent']
                self.observer.claim(supervisor)
                supervisor_fd = os.pidfd_open(supervisor)
                stack.callback(os.close, supervisor_fd)
                self.assertEqual(os.getsid(pid), pid)
                self.assertEqual(os.getsid(p.pid), p.pid)
                self.assertEqual(os.getpgid(p.pid), p.pid)
                lock = stack.enter_context((root / 'update.lock').open('a'))
                try:
                    self.assertIsNone(p.poll())
                    os.killpg(p.pid, number)
                    self.assertEqual(self.wait_file(f'{label}/received', p), label)
                    # The manager must wait for the actual supervisor even if the limiter died.
                    self.assertEqual(self.observer.stat(supervisor)['parent'], p.pid)
                    self.assertFalse(self.timeout_pidfd_terminal(descriptor))
                    self.assertTrue((root / 'work/resource').is_file())
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    (root / 'release').touch()
                self.assertEqual(p.wait(timeout=6), 128 + number)
                self.assertTrue(self.timeout_pidfd_terminal(descriptor))
                self.assertTrue(self.timeout_pidfd_terminal(supervisor_fd))
                self.assertEqual(self.sample_consumers()['live'], {})
                self.assertEqual((root / 'last-access').read_bytes(), b'kept')
                self.assertFalse((root / 'work').exists())
                self.assertEqual(list(root.glob('.runtime-probe.*')), [])
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _, diagnostic = p.communicate(timeout=2)
                self.assertNotIn(b'unable to capture bounded output from yt-dlp runtime probe.', diagnostic)

    def test_runtime_probe_bounds_output_held_outside_its_session(self):
        import fcntl

        source = self.root / 'runtime-functions.sh'
        original = (SOURCE_DIR / 'runtime-manager.sh').read_text(encoding='utf-8')
        self.assertTrue(original.endswith('main "$@"\n'))
        source.write_text(original.removesuffix('main "$@"\n'), encoding='utf-8')
        probe = self.root / 'probe.py'
        probe.write_text('''import os, time
from pathlib import Path
root = Path(__file__).parent
if os.fork():
    print("plausible", flush=True)
    raise SystemExit(0)
os.setsid()
pending = root / '.ready.tmp'
pending.write_text(str(os.getpid()), encoding='ascii')
pending.replace(root / 'ready')
deadline = time.monotonic() + 20
while not (root / 'release').exists() and time.monotonic() < deadline:
    time.sleep(.02)
''', encoding='utf-8')
        script = r'''
source "$1"
SCRIPT_DIR=$2
RUNTIME_ROOT=$3
trap cleanup_runtime_manager EXIT
exec {LOCK_FD}>"$3/update.lock" || exit 81
flock -x "$LOCK_FD" || exit 82
capture_bounded_timed_output captured fixture 1 python3 -I -B "$3/probe.py"
exit "$?"
'''
        self.consumer_reports_pid = True
        p = self.launch(['env', '--ignore-signal=ALRM', '--block-signal=ALRM',
                         'bash', '-c', script, 'test', str(source), str(SOURCE_DIR), str(self.root)])
        try:
            writer = int(self.wait_file('ready', p, remember_ready=True))
            self.assertEqual(os.getsid(writer), writer)
            self.assertEqual(p.wait(timeout=12), 124)
            self.assertEqual(p.communicate(timeout=2), (b'', b'Error: timed out draining output from fixture.\n'))
            self.assertNotIn(self.observer.stat(writer)['state'], ('Z', 'X'))
            with (self.root / 'update.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(list(self.root.glob('.runtime-probe.*')), [])
        finally:
            (self.root / 'release').touch()

    def test_runtime_probe_keeps_its_temporary_and_update_lock(self):
        child = self.child(slow=True, new_group=True)
        child.write_text(child.read_text().replace("root / 'resource'", "root / 'work' / 'resource'"))
        source = self.root / 'runtime-functions.sh'
        source.write_text((SOURCE_DIR / 'runtime-manager.sh').read_text().rsplit('\nmain "$@"', 1)[0])
        launcher = self.root / 'launcher.py'
        launcher.write_text('''import subprocess, sys, time
from pathlib import Path
subprocess.Popen([sys.executable, sys.argv[1]])
while not Path(sys.argv[1]).with_name('ready').exists(): time.sleep(.01)
raise SystemExit(23)
''')
        wrapper = self.root / 'runtime.sh'
        wrapper.write_text('''#!/bin/bash
source "$1"
SCRIPT_DIR=$3
RUNTIME_ROOT=$2
trap cleanup_runtime_manager EXIT
trap 'request_runtime_shutdown 143' TERM
mkdir -m700 "$2/work"
register_runtime_temporary work "$2/work" directory
exec {LOCK_FD}>"$2/update.lock"
flock -x "$LOCK_FD"
capture_bounded_timed_output captured fixture .3 python3 "$2/launcher.py" "$2/consumer.py"
exit "$?"
''')
        p = self.launch(['bash', str(wrapper), str(source), str(self.root), str(SOURCE_DIR)])
        self.wait_file('ready', p)
        self.wait_file('term', p)
        self.assertTrue((self.root / 'work/resource').exists())
        import fcntl
        with (self.root / 'update.lock').open('a') as lock:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        p.communicate(timeout=6)
        self.assertEqual(p.returncode, 124)
        self.assertTrue((self.root / 'last-access').exists())
        self.assertFalse((self.root / 'early-cleanup').exists())
        self.assertFalse((self.root / 'work').exists())
        self.assertFalse(self.sample_consumers()['live'])

    def release_engine_producer(self, engine, consumer, *, release=None):
        """Bind the command producer while gated, then witness its exit before signaling the engine."""
        pid = int(self.wait_file('producer', engine))
        before = self.observer.stat(pid)
        self.assertIsNotNone(before, 'producer vanished before admission')
        descriptor = os.pidfd_open(pid)
        try:
            current = self.observer.stat(pid)
            child = self.observer.stat(consumer)
            self.assertIsNotNone(current, 'producer vanished during admission')
            self.assertIsNotNone(child, 'consumer vanished during producer admission')
            self.assertEqual(current['start'], before['start'], 'producer generation changed')
            self.assertEqual(child['parent'], pid, 'fixture consumer belongs to another producer')
            self.assertTrue(self.observer.register(pid, before['start']), 'producer marker did not authenticate')
            self.assertFalse(self.timeout_pidfd_terminal(descriptor), 'producer exited before release')
            if release is None:
                # The timed FFprobe case observes the already retired producer.
                (self.root / 'release-producer').touch(exist_ok=False)
            else:
                release('producer', b'R')
            self.assertTrue(select.select([descriptor], [], [], 5)[0], 'producer did not exit after release')
            self.assertTrue(self.timeout_pidfd_terminal(descriptor), 'producer exit was not confirmed')
            self.assertEqual((self.root / 'producer-released').read_bytes(),
                             b'released' if release is None else b'R',
                             'producer did not acknowledge its release')
        except BaseException as primary:
            try:
                os.close(descriptor)
            except OSError as secondary:
                primary.add_note(f'Producer pidfd close failed: errno={secondary.errno}')
            raise
        else:
            os.close(descriptor)
        return pid

    def test_engine_signal_on_cleanup_entry(self):
        self.check_cleanup_entry('download-video.sh', 'request_shutdown', r'''
DOWNLOAD_PGID_FILE=record
: >record
parse_arguments() { exit "$requested"; }
''')

    def test_gui_signal_on_cleanup_entry(self):
        self.check_cleanup_entry('download-video-gui.sh', 'handle_gui_signal', r'''
TEMP_DIR=$PWD/record
mkdir -- "$TEMP_DIR"
: >"$TEMP_DIR/private"
WORKER_PID=fixture
stop_worker() { [[ -f $TEMP_DIR/private ]] && : >stopped; }
is_supported_gui_platform() { exit "$requested"; }
''')

    def test_gui_nested_signals_preserve_first_status(self):
        """Keep HUP through a nested TERM or a TERM just before replay."""
        source = self.root / 'gui-functions.sh'
        body = self.source_without_main('download-video-gui.sh')
        header = '\nhandle_gui_signal() {\n'
        handoff = '\nfinish_signal_registration() {\n    SIGNAL_REGISTRATION_ACTIVE=false\n'
        self.assertEqual(body.count(header), 1)
        self.assertEqual(body.count(handoff), 1)
        inject = r'''    printf '%s %s\n' "${FUNCNAME[1]-}" "$1" >>received
    if [[ $1 == 129 && $phase != replay ]]; then builtin kill -TERM "$BASHPID"; fi
'''
        late = r'''    if [[ $phase == replay ]]; then
        builtin kill -TERM "$BASHPID"
        printf 'resumed %s %s\n' "$SIGNAL_REGISTRATION_ACTIVE" "$DEFERRED_SIGNAL_STATUS" >>received
    fi
'''
        body = body.replace(header, header + inject).replace(handoff, handoff + late)
        source.write_text(body, encoding='utf-8')
        script = r'''
source "$1"
phase=$2
is_supported_gui_platform() {
    if [[ $phase != immediate ]]; then begin_signal_registration; fi
    builtin kill -HUP "$BASHPID"
    printf '%s\n' "$DEFERRED_SIGNAL_STATUS" >pending
    finish_signal_registration
    exit 99
}
main
'''
        for phase in ('immediate', 'deferred', 'replay'):
            with self.subTest(phase=phase):
                work = self.root / phase
                work.mkdir()
                result = subprocess.run(
                    ['env', '--default-signal=HUP', '--default-signal=TERM',
                     'bash', '-c', script, 'bash', str(source), phase],
                    cwd=work, start_new_session=True, capture_output=True, timeout=15)
                second = (b'finish_signal_registration 143\nresumed false 129\n'
                          if phase == 'replay' else b'handle_gui_signal 143\n')
                self.assertEqual((work / 'received').read_bytes(), b'is_supported_gui_platform 129\n' + second)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (129, b'', b''))
                if phase != 'immediate':
                    self.assertEqual((work / 'pending').read_bytes(), b'129\n')
                else:
                    self.assertFalse((work / 'pending').exists())

    def signal_before_cleanup_source(self, program):
        """EXIT cannot start again if TERM interrupts it before the cleanup call."""
        source = self.root / 'functions.sh'
        body = self.source_without_main(program)
        entry = '    trap cleanup EXIT\n'
        self.assertEqual(body.count(entry), 1)
        inject = '    trap \'builtin kill -TERM "$BASHPID"; cleanup\' EXIT\n'
        source.write_text(body.replace(entry, inject), encoding='utf-8')
        return source

    def test_engine_signal_before_cleanup_call(self):
        source = self.signal_before_cleanup_source('download-video.sh')
        record = self.root / 'record'
        pending = self.root / 'record.tmp'
        record.touch(exist_ok=False)
        pending.touch(exist_ok=False)
        script = r'''
source "$1"
parse_arguments() {
    DOWNLOAD_PGID_FILE=record
    exit 42
}
main
'''
        result = subprocess.run(
            ['env', '--default-signal=TERM', 'bash', '-c', script, 'bash', str(source)],
            cwd=self.root, start_new_session=True, capture_output=True, timeout=15)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (143, b'', b''))
        self.assertFalse(os.path.lexists(record))
        self.assertFalse(os.path.lexists(pending))

    def test_gui_signal_before_cleanup_call(self):
        source = self.signal_before_cleanup_source('download-video-gui.sh')
        script = r'''
source "$1"
outcome=$2
is_supported_gui_platform() {
    TEMP_DIR=$PWD/session
    mkdir -- "$TEMP_DIR"
    printf 'private\n' >"$TEMP_DIR/record"
    WORKER_PID=fixture
    exit 42
}
stop_worker() {
    [[ -f $TEMP_DIR/record ]] || exit 98
    printf 'stop\n' >>attempts
    return "$outcome"
}
main
'''
        warnings = (b'Warning: worker shutdown could not be confirmed.\n'
                    b'Warning: preserving active private GUI temporary files because shutdown remains unconfirmed.\n')
        for outcome in (0, 1):
            with self.subTest(outcome=outcome):
                work = self.root / f'worker-{outcome}'
                work.mkdir()
                result = subprocess.run(
                    ['env', '--default-signal=TERM', 'bash', '-c', script,
                     'bash', str(source), str(outcome)],
                    cwd=work, start_new_session=True, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 143)
                self.assertEqual(result.stdout, b'')
                self.assertTrue((work / 'attempts').is_file(), 'worker shutdown was skipped')
                self.assertEqual((work / 'attempts').read_bytes(), b'stop\n')
                self.assertEqual(result.stderr, warnings if outcome else b'')
                if outcome:
                    self.assertEqual((work / 'session/record').read_bytes(), b'private\n')
                else:
                    self.assertFalse(os.path.lexists(work / 'session'))

    def check_cleanup_entry(self, program, handler, setup):
        """Use both entry points and distinguish delivery from a mere attempt."""
        source = self.root / 'functions.sh'
        # A trap invoked inside DEBUG does not run DEBUG recursively. Record
        # receipt inside the handler, preserving its immediate caller.
        body = self.source_without_main(program)
        header = f'\n{handler}() {{\n'
        self.assertEqual(body.count(header), 1)
        receipt = '    printf "%s\\n" "${FUNCNAME[1]-}" "$@" >received\n'
        source.write_text(body.replace(header, header + receipt), encoding='utf-8')
        script = 'source "$1"\n' + setup + r'''
requested=$2 phase=$3 sig=$4
unset -v status
set -T
trap 'if [[ ${FUNCNAME[0]-} == cleanup && -e record && ! -e fired &&
            ($phase == before && ! -v status || $phase == after && -v status) ]]; then
    : >fired
    builtin kill -s "$sig" "$BASHPID"
fi' DEBUG
main
'''
        for sig, code, phase, status in (
                ('TERM', 143, 'before', 0), ('TERM', 143, 'after', 42),
                ('TERM', 143, 'before', 42), ('TERM', 143, 'after', 0),
                ('INT', 130, 'before', 42), ('INT', 130, 'after', 0),
                ('HUP', 129, 'before', 0), ('HUP', 129, 'after', 42)):
            with self.subTest(signal=sig, phase=phase, status=status):
                work = self.root / f'cleanup-{sig}-{phase}-{status}'
                work.mkdir()
                result = subprocess.run(
                    ['env', '--default-signal=' + sig, 'bash', '-c', script, 'bash',
                     str(source), str(status), phase, sig],
                    cwd=work, start_new_session=True, capture_output=True, timeout=15)
                self.assertTrue((work / 'fired').is_file(), 'signal was not sent')
                gui = handler == 'handle_gui_signal'
                expected = f'{code}\n' if gui else f'{sig}\n{code}\n'
                self.assertEqual((work / 'received').read_text(encoding='ascii'), 'cleanup\n' + expected)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (status, b'', b''))
                if gui:
                    self.assertTrue((work / 'stopped').is_file(), 'worker shutdown was skipped')
                self.assertFalse(os.path.lexists(work / 'record'), 'signal interrupted cleanup')

    def test_engine_registration_record_ownership(self):
        """Only successful allocations confer cleanup responsibility in either launch mode."""
        source = self.root / 'engine-functions.sh'
        source.write_text(self.source_without_main('download-video.sh'), encoding='utf-8')
        script = r'''
source "$1"
REUSE_CURRENT_SESSION=$2
OUTPUT_LOCK_ROOT=$PWD
scenario=$3
trap cleanup EXIT
trap 'request_shutdown TERM 143' TERM
mktemp() {
    printf '%s\n' "$2" >>trace
    [[ $scenario != empty ]] || return 0
    printf '%s\n' "$PWD/record"
    if [[ $scenario == failed || $scenario == failed-cancel ]]; then
        if [[ $scenario == failed-cancel ]]; then kill -TERM "$$"; fi
        return 23
    fi
    : >record
    if [[ $scenario == cancel ]]; then kill -TERM "$$"; fi
}
if [[ $scenario == retry ]]; then
    rm() {
        [[ $# == 4 && $1 == -f && $2 == -- && $3 == "$PWD/record" && $4 == "$PWD/record.tmp" ]] || exit 93
        printf 'refused\n' >>trace
        return 73
    }
    run_supervised_command bash -c 'printf "ran\n" >active; exit 23'
    [[ $DOWNLOAD_STATUS == 23 && $(<active) == ran ]] || exit 94
    [[ -n $DOWNLOAD_PGID_FILE || -n $DOWNLOAD_READY_FILE ]] || exit 91
    printf 'first=%s\n' "$DOWNLOAD_STATUS" >>trace
fi
env() { printf 'launch\n' >>trace; return 95; }
run_supervised_command bash -c ': >unexpected'
unset -f rm
[[ -z $DOWNLOAD_WORKER_PID && -z $DOWNLOAD_WORKER_PGID ]] || exit 92
exit "$DOWNLOAD_STATUS"
'''
        for reuse, kind, message in (
            ('false', 'pgid', b'Error: unable to create the command process-group file.\n'),
            ('true', 'ready', b'Error: unable to create the command-readiness file.\n'),
        ):
            for case in ('failed', 'failed-cancel', 'empty', 'cancel', 'retry'):
                with self.subTest(kind=kind, case=case):
                    work = self.root / f'{kind}-{case}'
                    work.mkdir()
                    record = work / 'record'
                    alias = work / 'record.tmp'
                    if case in ('failed', 'failed-cancel'):
                        record.write_bytes(b'original')
                        alias.write_bytes(b'companion')
                    result = subprocess.run(
                        ['bash', '-c', script, 'bash', str(source), reuse, case],
                        cwd=work, start_new_session=True, capture_output=True, timeout=15)
                    cancelled = case in ('cancel', 'failed-cancel')
                    self.assertEqual(result.returncode, 143 if cancelled else 125, result.stderr)
                    if case != 'retry':
                        self.assertEqual(result.stderr, b'' if cancelled else message)
                    trace = (work / 'trace').read_text(encoding='ascii').splitlines()
                    self.assertEqual(trace[:1], [f'.worker-{kind}.XXXXXXXX'])
                    if case == 'retry':
                        # The fast worker can exit before the initial readiness observation.
                        self.assertIn(trace[1:-2], (['refused'], ['refused', 'refused']))
                        self.assertEqual(trace[-2:], ['first=23', 'refused'])
                        self.assertEqual((work / 'active').read_bytes(), b'ran\n')
                    else:
                        self.assertEqual(len(trace), 1, trace)
                    self.assertFalse((work / 'unexpected').exists())
                    if case in ('failed', 'failed-cancel'):
                        self.assertTrue(record.is_file() and alias.is_file(), 'unowned registration removed')
                        self.assertEqual(record.read_bytes(), b'original')
                        self.assertEqual(alias.read_bytes(), b'companion')
                    else:
                        expected = {'trace', 'active'} if case == 'retry' else {'trace'}
                        self.assertEqual({entry.name for entry in work.iterdir()}, expected)

    def test_engine_rechecks_sentinel_before_group_delivery(self):
        """One transient identity refusal must not divert INT to the ignoring sentinel."""
        source = self.root / 'engine-functions.sh'
        source.write_text(self.source_without_main('download-video.sh'), encoding='utf-8')
        script = r'''
source "$1"
REUSE_CURRENT_SESSION=false
DOWNLOAD_WORKER_PID=31
DOWNLOAD_WORKER_PGID=31
DOWNLOAD_WORKER_START_TIME=14
DOWNLOAD_WORKER_PGID_START_TIME=14
DOWNLOAD_PGID_FILE=''
DOWNLOAD_REGISTRATION_READY=true
collecting=false
leader_checks=0
download_group_is_current() {
    [[ $collecting == false ]] || return 0
    (( ++leader_checks ))
    if [[ $scenario == current || $scenario == empty ]]; then
        (( leader_checks == 1 ))
    else
        (( leader_checks > 1 )) && [[ $scenario != lost ]]
    fi
}
download_group_has_live_member() { [[ $scenario != empty && $collecting == false ]]; }
download_worker_is_current() { printf 'direct\n'; return 1; }
signal_owned_process() {
    printf 'send %s\n' "$*"
    [[ $scenario != ambiguous ]]
}
signal_download_session_members() { printf 'members %s\n' "$*"; }
scenario=$2
if [[ $scenario == starting ]]; then DOWNLOAD_PGID_FILE=pending DOWNLOAD_REGISTRATION_READY=false; fi
if [[ $scenario == wrapper ]]; then DOWNLOAD_WORKER_PID=30; fi
if [[ $scenario == generation ]]; then DOWNLOAD_WORKER_START_TIME=15; fi
if [[ $scenario == retained ]]; then
    # A refused cleanup must not undo registration before the deferred INT.
    DOWNLOAD_WORKER_PID='' DOWNLOAD_WORKER_PGID='' OUTPUT_LOCK_ROOT=$PWD
    env() { return 23; }
    mktemp() { printf 'record\n'; }
    rm() {
        [[ $* == '-f -- record record.tmp' ]] || exit 91
        printf 'refused %s %s\n' "$DOWNLOAD_REGISTRATION_READY" "${DEFERRED_SIGNAL_STATUS:--}"
        return 73
    }
    process_is_direct_child_of() { printf -v "$3" '%s' 14; }
    wait_for_download_registration() {
        [[ $1 == pgid && $DOWNLOAD_REGISTRATION_READY == false ]] || exit 92
        DOWNLOAD_WORKER_PGID=$DOWNLOAD_WORKER_PID DOWNLOAD_WORKER_PGID_START_TIME=14
        request_shutdown INT 130
    }
    signal_owned_process() {
        [[ $* == "$DOWNLOAD_WORKER_PID 14 $DOWNLOAD_WORKER_PID INT group" && $DOWNLOAD_PGID_FILE == record ]] || exit 93
        printf 'send group %s\n' "$DOWNLOAD_REGISTRATION_READY"
    }
    signal_download_session_members() { [[ $* == "INT $DOWNLOAD_WORKER_PID 0" ]] || exit 94; printf 'members\n'; }
    kill() { exit 95; }
    escalate_owned_process() { exit 96; }
    # Reap only the inert env double. Do not count the collection probe as a send probe.
    process_is_running() { collecting=true; return 1; }
    run_supervised_command true
    [[ $DOWNLOAD_STATUS == 130 && $DOWNLOAD_WAITED_STATUS == 23 && $DOWNLOAD_PGID_FILE == record ]] || exit 97
elif [[ $scenario == force ]]; then
    signal_download_worker KILL
else
    signal_download_worker INT
fi
printf 'checks %s\n' "$leader_checks"
'''
        for case, expected in (
                ('current', 'send 31 14 31 INT group\nmembers INT 31 0\nchecks 1\n'),
                ('empty', 'direct\nchecks 1\n'),
                ('transient', 'send 31 14 31 INT group\nmembers INT 31 0\nchecks 2\n'),
                ('ambiguous', 'send 31 14 31 INT group\nmembers INT 31 1\nchecks 2\n'),
                ('lost', 'direct\nchecks 2\n'),
                ('starting', 'direct\nchecks 1\n'),
                ('retained', 'refused true 130\nsend group true\nmembers\nrefused false -\nchecks 2\n'),
                ('force', 'direct\nchecks 1\n'),
                ('generation', 'direct\nchecks 1\n'),
                ('wrapper', 'direct\nchecks 1\n')):
            with self.subTest(case=case):
                result = subprocess.run(
                    ['bash', '-c', script, 'bash', str(source), case],
                    cwd=self.root, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, '')
                self.assertEqual(result.stdout, expected)

    def test_engine_registration_limits(self):
        """The last poll can succeed. A marker published during its delay is too late."""
        engine = (SOURCE_DIR / 'download-video.sh').read_text(encoding='utf-8')
        script = self.shell_function(engine, 'wait_for_download_registration') + r'''
set -eu
DOWNLOAD_WORKER_PID=900005 DOWNLOAD_WORKER_START_TIME=12345 DOWNLOAD_READY_FILE=marker
REGISTRATION_ESCALATION_REQUESTED=false
process_is_running() { return 0; }
recover_download_pgid() { [[ -s marker ]]; }
sleep() {
    ((pauses += 1))
    if ((pauses == publish)); then
        printf '%s\n' "$DOWNLOAD_WORKER_PID" >marker || exit 91
    fi
}
probe() {
    local status=0
    wait_for_download_registration "$@" || status=$?
    printf '%s:%s\n' "$status" "$pauses"
}
for mode in pgid ready; do
    for publish in 499 500; do
        : >marker
        pauses=0
        probe "$mode"
    done
done
# The marker is present. Reject invalid arguments before any poll or delay.
pauses=0
probe
probe unknown
probe ready extra
'''
        result = subprocess.run(['bash', '-c', script], cwd=self.root, capture_output=True, timeout=5)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, b'0:499\n1:500\n' * 2 + b'1:0\n' * 3, b''))

    def test_engine_registration_pause_fallback(self):
        """A failed startup timer must neither exhaust the polls nor grant readiness."""
        source = self.root / 'engine-functions.sh'
        source.write_text(self.source_without_main('download-video.sh'), encoding='utf-8')
        script = r'''
source "$1"
# Keep the liveness probe real without racing a second process. Substitute
# only PGID discovery, since this shell cannot be its own direct child.
DOWNLOAD_WORKER_PID=$BASHPID
case $2 in
    pgid) DOWNLOAD_PGID_FILE=marker ;;
    ready) DOWNLOAD_READY_FILE=marker ;;
esac
recover_download_pgid() {
    local observed=''
    IFS= read -r observed <"$DOWNLOAD_PGID_FILE" && [[ $observed == "$DOWNLOAD_WORKER_PID" ]]
}
: >marker
outcome=$3
pauses=0
sleep() {
    [[ $# == 1 && $1 == 0.01 ]] || exit 91
    printf 'sleep\n' || exit 92
    ((pauses += 1))
    ((pauses <= 2)) || exit 93
    return 73
}
python3() {
    [[ $# == 5 && $1 == -I && $2 == -S && $3 == -B && $4 == -c &&
        $5 == 'import time; time.sleep(0.01)' ]] || exit 94
    printf 'fallback\n' || exit 95
    if [[ $outcome == refused ]]; then
        # A spurious next poll would see a valid marker and wrongly succeed.
        printf '%s\n' "$DOWNLOAD_WORKER_PID" >marker || exit 96
        return 74
    fi
    command python3 "$@" || exit 97
    # One successful pause alone is not evidence that the worker is ready.
    if ((pauses == 2)); then
        printf '%s\n' "$DOWNLOAD_WORKER_PID" >marker || exit 98
    fi
}
if wait_for_download_registration "$2"; then result=0; else result=$?; fi
printf 'result %s\n' "$result"
'''
        for kind in ('pgid', 'ready'):
            for outcome, expected in (('retry', b'sleep\nfallback\n' * 2 + b'result 0\n'),
                                      ('refused', b'sleep\nfallback\nresult 1\n')):
                with self.subTest(kind=kind, outcome=outcome):
                    work = self.root / f'{kind}-{outcome}'
                    work.mkdir()
                    result = subprocess.run(
                        ['bash', '-c', script, 'bash', str(source), kind, outcome],
                        cwd=work, capture_output=True, timeout=5)
                    self.assertEqual((result.returncode, result.stdout), (0, expected), result.stderr)

    def engine_case(self, reuse):
        """Check cancellation and cleanup after the supervised producer exits."""
        self.child(slow=True)
        # No transient polling children during the attribution sample. Only the
        # controller releases these two private gates. Require a separate receipt
        # from each reader, since a successful FIFO write alone proves nothing.
        gates = {}
        sent = {}
        for role in ('producer', 'engine'):
            path = self.root / f'release-{role}'
            os.mkfifo(path, 0o600)
            gates[role] = os.open(path, os.O_RDWR | os.O_NONBLOCK)
            self.addCleanup(os.close, gates[role])

        def release(role, value):
            self.assertNotIn(role, sent)
            self.assertEqual(os.write(gates[role], value), 1)
            sent[role] = value

        source = self.root / 'engine-functions.sh'
        source.write_text(self.source_without_main('download-video.sh'), encoding='utf-8')
        wrapper = self.root / 'engine.sh'
        wrapper.write_text('''#!/bin/bash
source "$1"
OUTPUT_LOCK_ROOT=$2
REUSE_CURRENT_SESSION=$3
trap cleanup EXIT
trap 'request_shutdown TERM 143' TERM
exec {OUTPUT_LOCK_FD}>"$2/lock"
flock -x "$OUTPUT_LOCK_FD"
# Hold only the first ordinary worker poll. Preserve every real delay and
# the engine's own cancellation, shutdown and process-liveness checks.
parked=false
sleep() {
    if [[ $parked == false && $1 == 0.1 && ${FUNCNAME[1]} == wait_for_download_exit ]]; then
        parked=true
        exec {poll_fd}<>"$OUTPUT_LOCK_ROOT/release-engine" || exit 125
        printf P >"$OUTPUT_LOCK_ROOT/engine-paused" || exit 125
        IFS= read -r -t 15 -N 1 -u "$poll_fd" token || exit 125
        exec {poll_fd}>&-
        [[ $token == R || $token == C ]] || exit 125
        printf "%s" "$token" >"$OUTPUT_LOCK_ROOT/engine-released" || exit 125
    fi
    command sleep "$@"
}
run_supervised_command bash -c '
    exec {gate}<>"$2/release-producer" || exit 125
    printf "%s" "$BASHPID" >"$2/producer.tmp" && mv -T -- "$2/producer.tmp" "$2/producer" || exit 125
    python3 "$1" {gate}>&- &
    IFS= read -r -t 15 -N 1 -u "$gate" token || exit 125
    [[ $token == R || $token == C ]] || exit 125
    printf "%s" "$token" >"$2/producer-released" || exit 125
' bash "$2/consumer.py" "$2"
status=$DOWNLOAD_STATUS
# This marker represents the first resource mutation allowed by quiescence.
rm -- "$2/resource"
printf '%s\\n' "$status" >"$2/cleaned"
exit "$status"
''')
        p = self.launch(['bash', str(wrapper), str(source), str(self.root), str(reuse).lower()])
        try:
            self.assertEqual(self.wait_file('engine-paused', p), 'P')
            consumer = int(self.wait_file('ready', p, remember_ready=True))
            row = self.sample_consumers()['live'][str(consumer)]
            descriptor = os.pidfd_open(consumer)
            self.addCleanup(os.close, descriptor)
            self.assertTrue(observer.same_process(consumer, row))
            self.release_engine_producer(p, consumer, release=release)
            release('engine', b'R')
            self.assertEqual(self.wait_file('engine-released', p), 'R')
        except BaseException as primary:
            # A refused sample is latched. Keep the owner available to stop
            # its subtree before teardown, without retrying the observation.
            for role in gates:
                if role not in sent:
                    try:
                        release(role, b'C')
                    except (AssertionError, OSError):
                        primary.add_note(f'Engine fixture {role} release failed')
            try:
                self.wait_file('engine-released', p)
                self.wait_file('producer-released', p)
            except (AssertionError, OSError):
                primary.add_note('Engine fixture release acknowledgement incomplete')
            try:
                p.send_signal(signal.SIGTERM)
                self.finish(p, 10)
                if (p.returncode != 143 or not (self.root / 'term').is_file()
                        or any((self.root / f'{role}-released').read_bytes() != sent.get(role)
                               for role in gates)):
                    primary.add_note('Engine fixture owner collection incomplete')
            except (OSError, subprocess.TimeoutExpired):
                primary.add_note('Engine fixture owner collection failed')
            raise
        self.assertFalse(self.timeout_pidfd_terminal(descriptor))
        self.assertIsNone(p.poll(), 'wrapper exit incorrectly authorized engine cleanup')
        p.send_signal(signal.SIGTERM)
        self.wait_file('term', p)
        with (self.root / 'lock').open('a') as lock:
            import fcntl
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Leave adopted zombies untouched until AFTER the production verdict.
        # Their kernel group still exists, but they cannot hold files or FDs.
        # A surviving consumer can keep the pipes open past a premature engine exit.
        self.assertEqual(p.wait(timeout=8), 143)
        self.assertTrue(self.timeout_pidfd_terminal(descriptor),
                        'engine returned before consumer exit')
        p.communicate(timeout=5)
        with self.assertRaises(FileNotFoundError):
            (self.root / 'early-cleanup').lstat()
        self.assertTrue((self.root / 'last-access').read_bytes().isdigit())
        self.assertTrue((self.root / 'cleaned').read_bytes() == b'143\n',
                        'unexpected cleanup receipt')
        with self.assertRaises(FileNotFoundError, msg='resource still present after cleanup'):
            (self.root / 'resource').lstat()
        self.assertFalse(self.sample_consumers()['live'])

    def probe_case(self, gui):
        """Observe timed probe cancellation and GUI delegation before rescue."""
        import stat

        self.child(resistant=True, new_group=True)
        binary = self.root / 'ffprobe'
        binary.write_text('''#!/bin/bash
root=${0%/*}
printf "%s" "$BASHPID" >"$root/producer.tmp" && mv -T -- "$root/producer.tmp" "$root/producer" || exit 125
python3 "$root/consumer.py" &
deadline=$((SECONDS + 15))
while [[ ! -e $root/release-producer ]]; do
    ((SECONDS < deadline)) || exit 125
    sleep .01
done
printf released >"$root/producer-released" || exit 125
exit 23
''')
        binary.chmod(0o700)
        engine_source = self.root / 'engine-functions.sh'
        engine_code = self.source_without_main('download-video.sh')
        engine_source.write_text(engine_code, encoding='utf-8')
        cont_traps = [line.strip() for line in engine_code.splitlines()
                      if line.strip().startswith('trap ') and line.endswith(' CONT')
                      and line.strip() != 'trap - CONT']
        self.assertEqual(len(cont_traps), 1)
        # A KILL from a later timeout or cleanup must not stand in for CONT.
        self.assertEqual(cont_traps[0].count('signal_download_worker KILL;'), 1)
        cont_trap = cont_traps[0].replace('signal_download_worker KILL;',
                                          'observed_cont_force KILL;')
        engine = self.root / 'engine.sh'
        engine.write_text('''#!/bin/bash
source "$1"
OUTPUT_LOCK_ROOT=$2
PRIVATE_ARIA2_METADATA=$2
PROCESS_SUPERVISOR=$3/private-process-supervisor.py
REUSE_CURRENT_SESSION=$4
export PATH="$2:$PATH"
finish_probe() {
    local status=$? deadline
    stop_download_worker || exit 125
    printf stopped >"$OUTPUT_LOCK_ROOT/probe-stopped" || exit 125
    deadline=$((SECONDS + 10))
    while [[ ! -e $OUTPUT_LOCK_ROOT/allow-removal ]]; do
        ((SECONDS < deadline)) || exit 125
        sleep .01
    done
    rm -- "$PRIVATE_ARIA2_METADATA/probe.json" || exit 125
    exit "$status"
}
trap finish_probe EXIT
trap 'request_shutdown TERM 143' TERM
observed_cont_force() {
    signal_download_worker "$@"
    local status=$?
    ((status == 0)) || return "${status}"
    printf force >"${OUTPUT_LOCK_ROOT}/engine-force" || exit 125
}
@CONT_TRAP@
capture_media_probe -v error -of json unused-media
exit "$?"
'''.replace('@CONT_TRAP@', cont_trap))
        arguments = ['bash', str(engine), str(engine_source), str(self.root),
                     str(SOURCE_DIR), str(gui).lower()]
        if gui:
            source = self.root / 'gui-functions.sh'
            # Rename only the definitions. The original callers must reach the
            # fixture wrappers, without evaluating output from a shell pipeline.
            gui_code = self.source_without_main('download-video-gui.sh')
            for name in ('wait_for_worker_exit', 'signal_owned_process'):
                header = f'\n{name}() {{\n'
                observed = f'\nobserved_{name}() {{\n'
                self.assertEqual(gui_code.count(header), 1, name)
                self.assertEqual(gui_code.count(observed), 0, name)
                gui_code = gui_code.replace(header, observed)
            source.write_text(gui_code, encoding='utf-8')
            wrapper = self.root / 'gui.sh'
            wrapper.write_text('''#!/bin/bash
source "$1"
FIXTURE_ROOT=$2
shift 2
WORKER_IDENTITY_TOKEN=probe-fixture-token
WORKER_ENGINE_SUPERVISION=true
# Reach real GUI escalation before the timed helper's own grace expires.
wait_for_worker_exit() { observed_wait_for_worker_exit 1; }
signal_owned_process() {
    observed_signal_owned_process "$@" || return "$?"
    if [[ $4 == CONT && $1 == "${WORKER_PGID}" ]]; then
        printf delegated >"${FIXTURE_ROOT}/gui-force"
    fi
}
GUI_ESCALATION_ATTEMPTED=false
escalate_owned_process() {
    # The caller tolerates failure, including a failed marker redirection.
    GUI_ESCALATION_ATTEMPTED=true
    printf unexpected >"${FIXTURE_ROOT}/gui-froze-consumer"
    return 1
}
finish_gui() {
    stop_worker || exit 125
    printf '%s\\n' "${WAITED_WORKER_STATUS}" "${GUI_ESCALATION_ATTEMPTED}" >"${FIXTURE_ROOT}/gui-stop" || exit 125
    exit 143
}
YTDLP_ARIA2_GUI_WORKER_TOKEN=$WORKER_IDENTITY_TOKEN setsid --wait "$@" &
WORKER_PID=$!
process_is_direct_child_of "$WORKER_PID" "$BASHPID" WORKER_PID_START_TIME true
while ! recover_worker_pgid "$WORKER_PID"; do
    process_is_running "$WORKER_PID" || exit 125
    sleep .01
done
trap finish_gui TERM
printf ready >"$FIXTURE_ROOT/gui-term-ready"
wait "$WORKER_PID"
''')
            arguments = ['bash', str(wrapper), str(source), str(self.root), *arguments]
        launched_ns = time.monotonic_ns()
        p = self.launch(arguments)
        consumer = int(self.wait_file('ready', p))
        if gui:
            # The probe consumer can start before the GUI wrapper installs its trap.
            self.wait_file('gui-term-ready', p)
        capture = self.root / 'probe.json'
        # Pin the directory entry without following a replacement symlink or
        # keeping the producer's output stream open.
        original_fd = os.open(capture, os.O_PATH | os.O_NOFOLLOW)
        self.addCleanup(os.close, original_fd)
        original = os.fstat(original_fd)
        self.assertTrue(stat.S_ISREG(original.st_mode))
        row = self.observer.stat(consumer)
        self.assertIsNotNone(row)
        descriptor = os.pidfd_open(consumer)
        self.addCleanup(os.close, descriptor)
        self.assertTrue(observer.same_process(consumer, row))
        producer = self.release_engine_producer(p, consumer)
        self.assertEqual((row['group'], row['session']), (consumer, producer))
        # WNOWAIT keeps the FFprobe leader pinned until the consumer exits.
        fields = Path(f'/proc/{producer}/stat').read_bytes().rsplit(b') ', 1)[1].split()
        self.assertEqual((fields[0], int(fields[49])), (b'Z', 23 << 8),
                         'FFprobe did not retire normally with status 23')
        self.assertFalse(self.timeout_pidfd_terminal(descriptor))
        self.sample_consumers()
        # TERM must arrive within five seconds. Only the CLI also waits
        # through the supervisor's two-second grace before KILL. Neither
        # path may count the probe's own 15-second timeout as cancellation.
        term = self.root / 'term'
        with self.assertRaises(FileNotFoundError):
            term.lstat()
        budget = 5 if gui else 7
        requested_ns = time.monotonic_ns()
        p.send_signal(signal.SIGTERM)
        try:
            stopped = self.wait_file('probe-stopped', p, timeout=budget)
            observed_ns = time.monotonic_ns()
            self.assertTrue(self.timeout_pidfd_terminal(descriptor),
                            'probe cleanup preceded consumer exit')
            self.assertTrue(stopped == 'stopped', 'invalid probe stop receipt')
            timing = term.read_bytes()
            self.assertTrue(timing.isdigit() and len(timing) <= 20, 'invalid TERM receipt')
            self.assertTrue(requested_ns <= int(timing) <= min(requested_ns + 5_000_000_000, observed_ns),
                            'TERM receipt outside cancellation window')
            self.assertLess(observed_ns, min(requested_ns + budget * 1_000_000_000,
                                             launched_ns + 15_000_000_000),
                            'probe stop outside cancellation window')
        except (AssertionError, OSError) as failure:
            try:
                try:
                    term.lstat()
                except FileNotFoundError:
                    term_present = False
                else:
                    term_present = True
                failure.add_note(f'elapsed_ms={(time.monotonic_ns() - requested_ns) // 1_000_000} '
                                 f'term_present={term_present} '
                                 f'consumer_terminal={self.timeout_pidfd_terminal(descriptor)} '
                                 f'launcher_status={p.poll()}')
            except (AssertionError, OSError, ValueError) as secondary:
                failure.add_note(f'probe observation failed: {type(secondary).__name__}')
            raise
        try:
            retained = capture.lstat()
        except FileNotFoundError:
            self.fail('probe capture was removed before shutdown')
        self.assertTrue(os.path.samestat(original, retained), 'probe capture was replaced')
        (self.root / 'allow-removal').touch(exist_ok=False)
        p.communicate(timeout=8)
        self.assertEqual(p.returncode, 143)
        self.assertTrue(term.read_bytes() == timing, 'TERM receipt changed during cleanup')
        self.assertFalse(self.sample_consumers()['live'],
                         'timed FFprobe survived announced closure')
        with self.assertRaises(FileNotFoundError):
            capture.lstat()
        if gui:
            status, separator, attempted = (self.root / 'gui-stop').read_bytes().partition(b'\n')
            self.assertTrue(status + separator == b'143\n',
                            'unexpected engine status collected by GUI')
            self.assertTrue(attempted in (b'true\n', b'false\n'), 'invalid GUI escalation receipt')
            self.assertTrue(attempted == b'false\n', 'GUI attempted direct escalation')
            self.assertTrue((self.root / 'gui-force').read_bytes() == b'delegated',
                            'GUI did not delegate escalation')
            self.assertTrue((self.root / 'engine-force').read_bytes() == b'force',
                            'engine CONT trap did not escalate')
            with self.assertRaises(FileNotFoundError):
                (self.root / 'gui-froze-consumer').lstat()

    def test_gui_closes_during_engine_timed_ffprobe(self):
        self.probe_case(True)

    def test_cli_closes_during_engine_timed_ffprobe(self):
        self.probe_case(False)

    def test_engine_gui_wrapper_exit_retains_resource_and_lock(self):
        self.engine_case(True)

    def test_engine_cli_wrapper_exit_retains_resource_and_lock(self):
        self.engine_case(False)

    def test_uncertain_stop_retains_legacy_lock_without_consumer_lock_fds(self):
        child = self.child(resistant=True)
        child.write_text(child.read_text().replace(
            "fd = os.open", "os.closerange(3, 1024)\nfd = os.open"
        ).replace('while True:', "while not (root / 'release').exists():"))
        source = self.root / 'engine-functions.sh'
        source.write_text(self.source_without_main('download-video.sh'), encoding='utf-8')
        # Only checkpoint serialization is inert; real stop, retention, locks
        # and descriptor-bound cleanup operate on a real live consumer.
        (self.root / 'checkpoint.py').write_text('pass\n')
        wrapper = self.root / 'engine.sh'
        wrapper.write_text('''#!/bin/bash
source "$1"
OUTPUT_LOCK_ROOT=$2
REUSE_CURRENT_SESSION=true
RESOURCE_STATE_ACTIVE=true
RESOURCE_STATE_FILE=$2/state
RESOURCE_LOCK_ROOT=$2
PRIVATE_ARIA2_HELPER=$2/checkpoint.py
trap cleanup EXIT
trap 'request_shutdown TERM 143' TERM
exec 2>"$2/diagnostic"
exec {OUTPUT_LOCK_FD}>"$2/lock"
flock -s "$OUTPUT_LOCK_FD"
PATH_RECORD_TMP=$2/resource
printf active >"$PATH_RECORD_TMP"
open_private_path_record "$PATH_RECORD_TMP"
# Model a consumer that cannot currently be killed. Keep the production
# deadlines unchanged elsewhere; this fixture shortens only polling budgets.
eval "$(declare -f wait_for_download_exit | sed '1s/wait_for_download_exit/observed_wait_for_download_exit/')"
wait_for_download_exit() { observed_wait_for_download_exit 1; }
eval "$(declare -f escalate_owned_process | sed '1s/escalate_owned_process/observed_escalate_owned_process/')"
escalate_owned_process() {
    local consumer_pid
    consumer_pid=$(<"${OUTPUT_LOCK_ROOT}/ready")
    # The same failure must veto recursive retirement through its sentinel.
    if [[ $1 == "$consumer_pid" || $1 == "$DOWNLOAD_WORKER_PGID" ]]; then
        # Preserve the first completed observation while shutdown retries.
        if [[ ! -e ${OUTPUT_LOCK_ROOT}/blocked-escalation ]]; then
            printf '%s' "$consumer_pid" >"${OUTPUT_LOCK_ROOT}/blocked-escalation"
        fi
        return 1
    fi
    observed_escalate_owned_process "$@"
}
run_supervised_command bash -c 'python3 "$1" & while [[ ! -s $2/ready ]]; do sleep .01; done' bash "$2/consumer.py" "$2"
exit "$DOWNLOAD_STATUS"
''')
        p = self.launch(['bash', str(wrapper), str(source), str(self.root)])
        self.wait_file('ready', p)
        p.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if 'retaining reservation descriptors' in (self.root / 'diagnostic').read_text():
                break
            self.assertIsNone(p.poll(), 'lock owner exited while consumer retained access')
            time.sleep(.02)
        else:
            self.fail('fixture did not reach uncertain shutdown')
        self.assertEqual((self.root / 'blocked-escalation').read_text(),
                         (self.root / 'ready').read_text())
        import fcntl
        with (self.root / 'lock').open('a') as lock:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertTrue((self.root / 'resource').exists())
        with (self.root / 'independent-lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (self.root / 'release').touch()
        p.communicate(timeout=5)
        self.assertEqual(p.returncode, 143)
        self.assertFalse((self.root / 'resource').exists())
        with (self.root / 'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertFalse(self.sample_consumers()['live'])

    @staticmethod
    def witness_age_ms(fd, observed):
        # The file dates the observation after a successful send. Wall-clock
        # age is approximate and cannot establish delivery or pipe closure.
        try:
            age = observed - os.fstat(fd).st_mtime_ns
        except OSError:
            return 'unknown'
        return age // 1_000_000 if age >= 0 else 'unknown'

    def escalation_witness(self, sentinel, consumer):
        observed = time.time_ns()
        pattern = f'{sentinel} {consumer} ([01]) ([01])'.encode('ascii')
        try:
            fd = os.open(self.root / 'force-order', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                match = re.fullmatch(pattern, os.read(fd, 64))
                if not match:
                    return 'invalid'
                age = self.witness_age_ms(fd, observed)
                return f'before={int(match[1])},after={int(match[2])} witness_age_ms={age}'
            finally:
                os.close(fd)
        except FileNotFoundError:
            return 'absent'
        except OSError:
            return 'unreadable'

    def test_cli_escalates_subgroup_before_retiring_sentinel(self):
        self.child(resistant=True)
        source = self.root / 'engine-functions.sh'
        source.write_text(self.source_without_main('download-video.sh'), encoding='utf-8')
        wrapper = self.root / 'engine.sh'
        wrapper.write_text('''#!/bin/bash
source "$1"
OUTPUT_LOCK_ROOT=$2
REUSE_CURRENT_SESSION=false
trap cleanup EXIT
trap 'request_shutdown TERM 143' TERM
trap 'signal_download_worker KILL' USR1
run_supervised_command python3 "$2/observe-force.py" "$3" --timeout 30 --grace 20 -- python3 "$2/consumer.py"
exit "$DOWNLOAD_STATUS"
''')
        # Pin the outer sentinel before the timed helper starts its private
        # consumer. Record its state on both sides of the first successful
        # KILL of that exact consumer, while the timed helper is still alive.
        (self.root / 'observe-force.py').write_text(r'''import os, re, runpy, select, signal, sys
from pathlib import Path
from unittest import mock
root = Path(__file__).parent
source = sys.argv.pop(1)
sentinel = os.getsid(0)
sentinel_fd = os.pidfd_open(sentinel)
send = signal.pidfd_send_signal

def observe(descriptor, number, *args):
    evidence = root / 'force-order'
    if number == signal.SIGKILL and not evidence.exists() and (root / 'ready').exists():
        fields = Path(f'/proc/self/fdinfo/{descriptor}').read_text()
        target = re.search(r'^Pid:[ \t]+([0-9]+)$', fields, re.M)
        if target and target[1] == (root / 'ready').read_text():
            before = not select.select([sentinel_fd], [], [], 0)[0]
            result = send(descriptor, number, *args)
            after = not select.select([sentinel_fd], [], [], 0)[0]
            evidence.write_text(f'{sentinel} {target[1]} {int(before)} {int(after)}')
            return result
    return send(descriptor, number, *args)

try:
    with mock.patch.object(signal, 'pidfd_send_signal', observe):
        runpy.run_path(source, run_name='__main__')
finally:
    os.close(sentinel_fd)
''')
        p = self.launch(['bash', str(wrapper), str(source), str(self.root),
                         str(SOURCE_DIR / 'private-process-supervisor.py')])
        consumer = int(self.wait_file('ready', p))
        supervisor = observer.current_process(consumer)['parent']
        sentinel = os.getsid(supervisor)
        self.assertNotEqual(sentinel, os.getsid(consumer))
        self.assertNotEqual(sentinel, os.getsid(p.pid))
        live = self.sample_consumers()['live']
        leader = live[str(sentinel)]
        helper = live[str(supervisor)]
        self.assertEqual(live[str(consumer)]['parent'], supervisor)
        self.assertEqual((helper['parent'], helper['session']), (sentinel, sentinel))
        self.assertEqual((leader['parent'], leader['group'], leader['session']), (p.pid, sentinel, sentinel))
        self.escalation_anchor = sentinel, leader['start']
        p.send_signal(signal.SIGTERM)
        self.wait_file('term', p)
        p.send_signal(signal.SIGUSR1)
        try:
            out, err = self.finish(p)
        except subprocess.TimeoutExpired as failure:
            # Capture only the status already collected and the private witness
            # before teardown. A missing record does not prove delivery failed.
            try:
                status = p.returncode
                order = self.escalation_witness(sentinel, consumer)
                note = f'CLI escalation: collected_status={status} force_order={order}'
            except Exception as secondary:
                note = f'CLI escalation observation failed: {type(secondary).__name__}'
            try:
                failure.add_note(note)
            except Exception:
                # A failed annotation must never replace the timeout.
                pass
            raise
        self.assertEqual(p.returncode, 143, (out, err))
        self.assertFalse(self.sample_consumers()['live'], 'CLI lost subgroup authority before escalation')
        evidence = self.root / 'force-order'
        self.assertTrue(evidence.is_file(), 'timed KILL of the admitted consumer was not observed')
        identity, target, before, after = evidence.read_text().split()
        self.assertEqual((identity, target), (str(sentinel), str(consumer)))
        self.assertEqual(before, '1', 'outer sentinel had already exited before consumer escalation')
        self.assertEqual(after, '1', 'outer sentinel exited during observation of consumer escalation')

    def test_gui_stops_timeout_subgroup_after_leader_exit(self):
        self.child(resistant=True)
        # Both shells must be parked before SAMPLE. External polling children
        # can otherwise disappear during the observer's descendant census.
        for gate in ('started', 'release'):
            os.mkfifo(self.root / gate, 0o600)
        source = self.root / 'gui-functions.sh'
        source.write_text(self.source_without_main('download-video-gui.sh'), encoding='utf-8')
        wrapper = self.root / 'gui.sh'
        wrapper.write_text('''#!/bin/bash
source "$1"
WORKER_IDENTITY_TOKEN=independent-worker-token
exec 9<>"$2/started"
YTDLP_ARIA2_GUI_WORKER_TOKEN=$WORKER_IDENTITY_TOKEN setsid --wait bash -c '
    timeout --signal=TERM --kill-after=2s 20s python3 "$1" 9>&- &
    timeout_pid=$!
    mapfile -d "" -n 1 timeout_stat <"/proc/$timeout_pid/stat" || exit 1
    printf -v lf "\\n"
    [[ ${timeout_stat[0]-} == *"$lf" ]] || exit 1
    printf "%s" "${timeout_stat[0]}" >"$2/timeout.stat" || exit 1
    exec 8<>"$2/release" || exit 1
    printf S >&9 || exit 1
    exec 9>&-
    IFS= read -r -t 10 -N 1 -u 8 gate || exit 125
    [[ $gate == R || $gate == C ]] || exit 125
    printf "%s" "$gate" >"$2/ack" || exit 1
' bash "$2/consumer.py" "$2" &
WORKER_PID=$!
process_is_direct_child_of "$WORKER_PID" "$BASHPID" WORKER_PID_START_TIME true
IFS= read -r -t 10 -N 1 -u 9 started || exit 125
[[ $started == S ]] || exit 125
exec 9>&-
recover_worker_pgid "$WORKER_PID"
printf B >"$2/bound"
status=0
wait "$WORKER_PID" || status=$?
if ((status != 0)); then
    stop_worker || :
    exit "$status"
fi
stop_worker
printf stopped >"$2/stopped"
''')
        p = self.launch(['bash', str(wrapper), str(source), str(self.root)])
        self.assertEqual(self.wait_file('bound', p), 'B')
        consumer = int(self.wait_file('ready', p))
        status = self.wait_file('timeout.stat', p)
        pid, _, fields = status.rpartition(') ')
        timeout_pid = int(pid.split(' (', 1)[0])
        self.adoptees.add((timeout_pid, int(fields.split()[19])))
        release = os.open(self.root / 'release', os.O_WRONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, release)
        try:
            row = observer.current_process(consumer)
            self.assertIsNotNone(row)
            self.assertEqual(row['parent'], timeout_pid)
            descriptor = os.pidfd_open(consumer)
            self.addCleanup(os.close, descriptor)
            self.assertTrue(observer.same_process(consumer, row))
            self.admit_timeout_launcher({consumer: row}, {consumer: descriptor}, release)
        except BaseException as primary:
            # Unblock the owner for cleanup without converting a refusal to success.
            try:
                if os.write(release, b'C') != 1:
                    primary.add_note('Timeout fixture cleanup acknowledgement incomplete')
            except OSError:
                primary.add_note('Timeout fixture cleanup acknowledgement failed')
            try:
                self.finish(p, 10)
                if (p.returncode != 0 or (self.root / 'ack').read_bytes() != b'C'
                        or (self.root / 'stopped').read_bytes() != b'stopped'
                        or not (self.root / 'term').is_file()):
                    primary.add_note('Timeout fixture owner collection incomplete')
            except (OSError, subprocess.TimeoutExpired):
                primary.add_note('Timeout fixture owner collection incomplete')
            raise
        # Inherited pipes can outlive the wrapper and hide a premature return.
        self.assertEqual(p.wait(timeout=10), 0)
        self.assertTrue(self.timeout_pidfd_terminal(descriptor),
                        'GUI returned before the timed consumer stopped')
        p.communicate(timeout=5)
        self.assertEqual((self.root / 'ack').read_bytes(), b'R')
        self.assertEqual((self.root / 'stopped').read_bytes(), b'stopped')
        self.assertFalse(self.sample_consumers()['live'], 'GUI claimed complete closure with a live timed probe')
        self.assertTrue((self.root / 'term').exists())


class YtdlpDiagnosticFixture(unittest.TestCase):
    """Exercise the actual Bash pipeline; external bytes never enter argv."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ytdlp-diagnostics-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        source = Path(os.environ.get('YTDLP_PRIVACY_TEST_SOURCE', SOURCE_DIR / 'download-video.sh')).read_text()
        self.source = source[source.index('run_supervised_ytdlp() {'):source.index('\nremove_recorded_private_aria2_sensitive_file()')]
        self.wrapper = self.root / 'pipeline.sh'
        self.wrapper.write_text('''set -uo pipefail
run_supervised_command() { "$@"; DOWNLOAD_STATUS=$?; }
''' + self.source + '''
run_supervised_ytdlp "$@"
exit "$DOWNLOAD_STATUS"
''')

    def run_pipeline(self, payload, status=23, wrapper=None, memory_limit=False):
        import resource
        private_input = self.root / 'external.bin'
        private_input.write_bytes(payload)
        producer = self.root / 'producer.py'
        producer.write_text('''import os, sys
from pathlib import Path
payload = Path(__file__).with_name("external.bin").read_bytes()
os.write(1, bytes(range(256)) + b"\\nYTDLP_PROGRESS|1|2|3\\n")
os.write(2, payload)
sys.exit(int(sys.argv[1]))
''')
        def constrain_memory():
            resource.setrlimit(resource.RLIMIT_AS, (64 * 1024 * 1024,) * 2)
        return subprocess.run(['bash', str(wrapper or self.wrapper), sys.executable,
                               str(producer), str(status)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=15,
                              preexec_fn=constrain_memory if memory_limit else None)

    def assert_private_result(self, result, status=23):
        self.assertEqual(result.returncode, status, 'producer status changed')
        self.assertEqual(result.stdout, bytes(range(256)) + b'\nYTDLP_PROGRESS|1|2|3\n')
        self.assertNotIn(b'PRIVATE_', result.stderr, 'external diagnostic disclosed a private sentinel')
        self.assertTrue(result.stderr.startswith(b'[YTDLP_'), 'controlled diagnostic missing')
        self.assertLessEqual(len(result.stderr), 16384)

class YtdlpDiagnosticTests(YtdlpDiagnosticFixture):
    def test_closed_categories_unicode_controls_and_unknown_messages(self):
        cases = [
            (b'ERROR: Unsupported URL: https://localhost/a?key=PRIVATE_ONE&auth=PRIVATE_TWO', b'[YTDLP_UNSUPPORTED_URL]'),
            (b'ERROR: [generic] PRIVATE_GENERIC: extraction failed', b'[YTDLP_DIAGNOSTIC]'),
            (b'ERROR: HTTP Error 403: PRIVATE_REASON', b'(code 403)'),
            (b'HTTP Error 499: PRIVATE_REASON', b'reported an HTTP error.\n'),
            (b'Requested format is not available PRIVATE_FORMAT', b'[YTDLP_FORMAT_UNAVAILABLE]'),
            ('inconnu \u00e9\u6f22\u202e PRIVATE_UNICODE'.encode(), b'[YTDLP_DIAGNOSTIC]'),
            (b'\xff\xfe PRIVATE_INVALID\x00\r\x1b[31mPRIVATE_ANSI\nPRIVATE_LF', b'[YTDLP_DIAGNOSTIC]'),
            (b'ordinary seemingly harmless text PRIVATE_UNKNOWN', b'[YTDLP_DIAGNOSTIC]'),
        ]
        for payload, category in cases:
            with self.subTest(category=category):
                result = self.run_pipeline(payload)
                self.assert_private_result(result)
                self.assertIn(category, result.stderr)
        self.assert_private_result(self.run_pipeline(b'PRIVATE_SUCCESS', status=0), 0)

    def test_line_and_emission_limits_continue_to_eof(self):
        import resource
        producer = self.root / 'stream.py'
        producer.write_text('''import os
from pathlib import Path
for _ in range(32768):
    os.write(2, b"PRIVATE_LONG" + b"x" * 4084)
os.write(2, b"\\n")
for _ in range(20000):
    os.write(2, b"PRIVATE_MANY\\n")
Path(__file__).with_name("drained").write_text("complete")
os.write(1, b"complete")
''')
        def constrain_memory():
            resource.setrlimit(resource.RLIMIT_AS, (64 * 1024 * 1024,) * 2)
        # This byte-protocol ceiling excludes the host's locale archive, which
        # can exceed 64 MiB before Bash starts. Keep the limit and every emitted
        # diagnostic observable; other fixtures retain the caller's locale.
        result = subprocess.run(['bash', str(self.wrapper), sys.executable, str(producer)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                                env=dict(os.environ, LC_ALL='C', LANGUAGE='C'),
                                preexec_fn=constrain_memory)
        self.assertEqual(result.returncode, 0, 'bounded filter broke the producer pipe')
        self.assertEqual(result.stdout, b'complete')
        self.assertTrue((self.root / 'drained').exists())
        self.assertLessEqual(len(result.stderr), 16384)
        self.assertLessEqual(len(result.stderr.splitlines()), 64)
        self.assertIn(b'[YTDLP_DIAGNOSTIC_TRUNCATED]', result.stderr)
        self.assertIn(b'[YTDLP_DIAGNOSTIC_LIMIT]', result.stderr)
        self.assertNotIn(b'PRIVATE_', result.stderr, 'long diagnostic disclosed a private sentinel')

    def test_filter_failure_is_fatal_and_never_prints_exception(self):
        mutant = self.root / 'fault.sh'
        original = self.wrapper.read_text()
        needle = 'line = sys.stdin.buffer.readline(line_limit + 1)'
        self.assertEqual(original.count(needle), 1)
        # Fail only after receiving the complete line. Otherwise the producer
        # could lose its stderr reader before reaching the requested exit.
        injection = needle + '\n        if line == b"PRIVATE_INPUT\\n": raise RuntimeError("PRIVATE_EXCEPTION")'
        mutant.write_text(original.replace(needle, injection))
        for producer_status in (0, 23):
            for flags in ('', 'errexit'):
                with self.subTest(producer=producer_status, flags=flags), mock.patch.dict(os.environ, SHELLOPTS=flags):
                    result = self.run_pipeline(b'PRIVATE_INPUT\n', producer_status, mutant)
                    self.assertEqual(result.returncode, 70, 'filter failure lost priority')
                    self.assert_private_result(result, 70)
                    self.assertIn(b'[YTDLP_DIAGNOSTIC_FILTER_FAILED]', result.stderr)
                    self.assertNotIn(b'Traceback', result.stderr)

    def test_incomplete_filter_write_is_fatal(self):
        original = self.wrapper.read_text()
        site = 'sys.stdout.buffer.write(message)'
        anchor = '    def emit(message):'
        self.assertEqual(original.count(site), 1)
        self.assertEqual(original.count(anchor), 1)
        diagnostic = b'[YTDLP_DIAGNOSTIC] yt-dlp reported an external diagnostic; details withheld for privacy.\n'
        failure = b'[YTDLP_DIAGNOSTIC_FILTER_FAILED] Cannot safely process yt-dlp diagnostics.\n'
        wrapper = self.root / 'write.sh'
        # Record the actual return before the filter sees it. A short write
        # can lose only the newline, leaving a plausible diagnostic prefix.
        for count in (None, 0, len(diagnostic) - 1, len(diagnostic)):
            for producer in (0, 23):
                with self.subTest(written=count, producer=producer):
                    receipt = self.root / f'write-{count}-{producer}'
                    hook = f'''    def observed_write(record):
        if record != {diagnostic!r}:
            os._exit(96)
        count = {count!r}
        written = None if count is None else sys.stdout.buffer.write(record[:count])
        with open({str(receipt)!r}, "xb") as proof:
            proof.write(str(written).encode("ascii"))
        return written

'''
                    wrapper.write_text(original.replace(site, 'observed_write(message)').replace(anchor, hook + anchor))
                    result = self.run_pipeline(b'PRIVATE_INPUT\n', producer, wrapper)
                    self.assertEqual(receipt.read_bytes(), str(count).encode('ascii'))
                    complete = count == len(diagnostic)
                    expected = diagnostic[:count or 0] + (b'' if complete else failure)
                    self.assertTrue(result.stderr == expected, 'unexpected filter output after observed write')
                    self.assert_private_result(result, producer if complete else 70)

    @staticmethod
    @contextmanager
    def process_fixture():
        """Own each diagnostic process tree through the verdict and cleanup."""
        fixture = ProcessTests()
        fixture.setUp()
        try:
            yield fixture
        finally:
            with observer.runner_fixture_cleanup():
                fixture.tearDown()

    def test_descendant_holding_stderr_delays_completion_until_eof(self):
        child = self.root / 'descendant.py'
        child.write_text('''import os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
if os.fork():
    os.write(2, b"PRIVATE_PARENT\\n")
    os._exit(23)
os.close(1)
# Only report readiness after the producer really exited.
while os.getppid() != int(sys.argv[2]) and (root / "hold").exists():
    time.sleep(.01)
(root / "pending").write_text(str(os.getpid()))
(root / "pending").replace(root / "child-ready")
while (root / "hold").exists():
    time.sleep(.01)
os.write(2, b"PRIVATE_DESCENDANT\\n")
os._exit(0)
''')
        with self.process_fixture() as fixture:
            hold = fixture.root / 'hold'
            hold.touch(exist_ok=False)
            try:
                p = fixture.launch(['bash', str(self.wrapper), sys.executable, str(child),
                                    str(fixture.root), str(os.getpid())])
                pid = int(fixture.wait_file('child-ready', p))
                # The producer exits first. Record the blocked child before
                # releasing it so teardown can reap this generation only.
                fixture.remember_adoptee(pid)
                self.assertIsNone(os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT))
                # Observe after both sides of the fork are ready; a process that has
                # merely not been scheduled yet is not evidence of waiting for EOF.
                observation_end = time.monotonic() + .2
                while time.monotonic() < observation_end:
                    self.assertIsNone(p.poll(), 'pipeline returned before descendant EOF')
                    time.sleep(.01)
                self.assertIsNone(p.poll(), 'pipeline returned before descendant EOF')
                hold.unlink()
                out, err = p.communicate(timeout=5)
                self.assertEqual(p.returncode, 23)
                self.assertEqual(out, b'')
                self.assertIn(b'[YTDLP_DIAGNOSTIC]', err)
                self.assertNotIn(b'PRIVATE_', err)
            finally:
                hold.unlink(missing_ok=True)

    def test_group_signals_preserve_final_drain_and_producer_status(self):
        producer = self.root / 'signal-producer.py'
        producer.write_text('''import os, signal, sys, time
from pathlib import Path
root = Path(sys.argv[1])
def stop(number, frame):
    (root / "received").touch()
    for _ in range(10000):
        os.write(2, b"PRIVATE_SIGNAL\\n")
    (root / "handled").write_text(str(number))
    sys.exit(128 + number)
for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(number, stop)
ready = root / "publishing"
ready.write_text(str(os.getpid()), encoding="ascii")
ready.replace(root / "ready")
while True:
    time.sleep(.01)
''')
        engine_source = self.root / 'engine-functions.sh'
        engine_source.write_text((SOURCE_DIR / 'download-video.sh').read_text().rsplit('\nmain "$@"', 1)[0])
        supervised = self.root / 'supervised.sh'
        supervised.write_text('''source "$1"
TEMP_DIR=$2
OUTPUT_LOCK_ROOT=$2
REUSE_CURRENT_SESSION=false
source "$3/private-process-signals.sh" || exit 66
shift 3
trap cleanup EXIT
trap 'request_shutdown HUP 129' HUP
trap 'request_shutdown INT 130' INT
trap 'request_shutdown TERM 143' TERM
run_supervised_ytdlp "$@"
exit "$DOWNLOAD_STATUS"
''')
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=number):
                # The engine launches a separate session. Give each signal
                # its own workspace and authenticated multi-session rescue.
                with self.process_fixture() as fixture:
                    root = fixture.root
                    p = fixture.launch(['bash', str(supervised), str(engine_source), str(root),
                                        str(SOURCE_DIR), sys.executable, str(producer), str(root)])
                    # Register the producer while its ancestry is still visible.
                    key = fixture.wait_file('ready', p)
                    self.assertTrue(key in fixture.sample_consumers()['live'], 'signal producer not observed')
                    p.send_signal(number)
                    try:
                        out, err = p.communicate(timeout=8)
                    except subprocess.TimeoutExpired as error:
                        limited = b'[YTDLP_DIAGNOSTIC_LIMIT]' in (error.stderr or b'')
                        error.add_note(f'Wrapper exited={p.poll() is not None}, received={(root / "received").exists()}, '
                                       f'handled={(root / "handled").exists()}, limited={limited}.')
                        raise
                    self.assertEqual(p.returncode, 128 + number, 'signal status changed')
                    self.assertEqual((root / 'handled').read_text(), str(int(number)))
                    self.assertEqual(out, b'')
                    self.assertIn(b'[YTDLP_DIAGNOSTIC_LIMIT]', err)
                    self.assertNotIn(b'PRIVATE_', err)
                    self.assertFalse(fixture.sample_consumers()['live'], 'signal left an active consumer')
                    # A zombie is not a live consumer. The pipeline must
                    # collect its producer before returning to the engine.
                    with self.assertRaises(ChildProcessError):
                        os.waitid(os.P_PID, int(key), os.WEXITED | os.WNOHANG | os.WNOWAIT)


class YtdlpRealDiagnosticTests(YtdlpDiagnosticFixture):
    """Real loopback witnesses, explicitly required by the real-tool suite."""

    def test_real_postprocess_phase_precedes_remux_through_closed_stderr(self):
        import shutil
        if not any(argument == 'YtdlpRealDiagnosticTests'
                   or argument.startswith('YtdlpRealDiagnosticTests.')
                   for argument in sys.argv[1:]):
            self.skipTest('real witnesses require explicit YtdlpRealDiagnosticTests selection')
        executable, ffmpeg = shutil.which('yt-dlp'), shutil.which('ffmpeg')
        self.assertIsNotNone(executable, 'real qualification requires yt-dlp')
        self.assertIsNotNone(ffmpeg, 'real qualification requires FFmpeg')
        source = Path(os.environ.get('YTDLP_PRIVACY_TEST_SOURCE', SOURCE_DIR / 'download-video.sh')).read_text()
        reporting = source[source.index('configure_download_reporting() {'):
                           source.index('\n# Execute either the private aria2 direct path')]
        options = subprocess.check_output(['bash', '-c', '''set -euo pipefail
MACHINE_PROGRESS=true
ARTE_ENABLED=false
PATH_RECORD_FD_PATH=''
PRIVATE_TRANSPORT=native
YT_DLP_OPTIONS=() YT_DLP_MEDIA_OPTIONS=()
''' + reporting + '\nconfigure_download_reporting\nprintf "%s\\0" "${YT_DLP_OPTIONS[@]}" "${YT_DLP_MEDIA_OPTIONS[@]}"\n'])
        component = self.root / 'fixture [probe].mp4'
        subprocess.run([ffmpeg, '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                        'color=c=blue:s=32x32:r=5', '-t', '1', '-c:v', 'mpeg4', str(component)],
                       check=True, capture_output=True, timeout=10)
        seed = self.root / 'seed.json'
        seed.write_text(json.dumps(dict(id='probe', title='fixture', extractor='generic',
                                       extractor_key='Generic', duration=1,
                                       formats=[dict(format_id='av', ext='mp4', protocol='http',
                                                     url='http://127.0.0.1:9/unused-owned-component',
                                                     vcodec='mpeg4', acodec='none')])) + '\n')
        binaries = self.root / 'bin'
        binaries.mkdir()
        ready, release = self.root / 'remux-ready', self.root / 'remux-release'
        wrapper = binaries / 'ffmpeg'
        wrapper.write_text('''#!/usr/bin/env python3
import os, sys, time
from pathlib import Path
args = sys.argv[1:]
if '-i' in args and any(arg.endswith('.mkv') for arg in args):
    Path(os.environ['PHASE_TEST_READY']).touch()
    deadline = time.monotonic() + 10
    while not Path(os.environ['PHASE_TEST_RELEASE']).exists():
        if time.monotonic() >= deadline:
            sys.exit(75)
        time.sleep(.01)
os.execv(os.environ['PHASE_TEST_FFMPEG'], [os.environ['PHASE_TEST_FFMPEG'], *args])
''')
        wrapper.chmod(0o700)
        home = self.root / 'home'
        home.mkdir()
        environment = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home),
                           XDG_CACHE_HOME=str(home), XDG_DATA_HOME=str(home),
                           PHASE_TEST_READY=str(ready), PHASE_TEST_RELEASE=str(release),
                           PHASE_TEST_FFMPEG=ffmpeg, PATH=str(binaries) + os.pathsep + os.environ['PATH'])
        command = ['bash', str(self.wrapper), executable, '--ignore-config', '--no-plugin-dirs',
                   '--no-cache-dir', '--no-update', '--no-overwrites', '--no-simulate',
                   '--load-info-json', str(seed), '--format', 'av', '--remux-video', 'mkv',
                   '--output', str(self.root / '%(title)s [%(id)s].%(ext)s'),
                   *[os.fsdecode(option) for option in options.split(b'\0') if option]]
        process = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        prefix = bytearray()

        def phase_records(data):
            # CR can end preceding progress output. The emitted phase itself ends in LF.
            marker = b'YTDLP_POSTPROCESS|started|MediaPostprocessing'
            return sum(line.rsplit(b'\r', 1)[-1] == marker for line in data.split(b'\n')[:-1])

        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and process.poll() is None:
                if select.select([process.stdout], [], [], .02)[0]:
                    prefix.extend(os.read(process.stdout.fileno(), 65536))
                if ready.exists() and phase_records(prefix):
                    break
            reached, observed = ready.exists(), bool(phase_records(prefix))
        finally:
            # Release only the owned fixture barrier, including on a failing
            # assertion. The actual remux then runs and its status is collected.
            release.touch()
            try:
                tail, diagnostic = process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=5)
                raise
        self.assertTrue(reached, 'real yt-dlp never requested its FFmpeg remux')
        self.assertTrue(observed, 'postprocess phase absent from stdout before real remux')
        self.assertEqual(process.returncode, 0, diagnostic)
        self.assertEqual(phase_records(prefix + tail), 1, 'phase is not emitted once at its real boundary')
        self.assertNotIn(b'YTDLP_POSTPROCESS|', diagnostic, 'raw stderr progress bypassed the closed filter')
        self.assertIn(b'[YTDLP_DIAGNOSTIC]', diagnostic, 'real postprocessor stderr was not exercised')
        self.assertTrue((self.root / 'fixture [probe].mkv').is_file())

    def test_real_unsupported_generic_and_http_reason_witnesses(self):
        import http.server
        import shutil
        import threading
        # The default suite also runs under the mock-signals PATH. Only the
        # real-tool entrypoint (or explicit focused invocation) admits engines.
        if not any(argument == 'YtdlpRealDiagnosticTests'
                   or argument.startswith('YtdlpRealDiagnosticTests.')
                   for argument in sys.argv[1:]):
            self.skipTest('real witnesses require explicit YtdlpRealDiagnosticTests selection')
        executable = shutil.which('yt-dlp')
        self.assertIsNotNone(executable, 'real qualification requires yt-dlp')

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith('/http-reason'):
                    self.send_response(403, 'PRIVATE_HTTP_REASON')
                    self.end_headers()
                elif self.path == '/PRIVATE_GENERIC_ID':
                    # A valid empty manifest reaches Generic's no-format error
                    # with its explicit ID on every supported yt-dlp version.
                    # HTTP errors do not consistently include that ID.
                    data = (b'<?xml version="1.0"?>'
                            b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static">'
                            b'<Period/></MPD>')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/dash+xml')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    data = b'<html><title>synthetic fixture</title><body>No media</body></html>'
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

            def log_message(self, *_args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = 'http://127.0.0.1:' + str(server.server_port)
            cases = [
                ('unsupported-url', base + '/unsupported?key=PRIVATE_QUERY_ONE&auth=PRIVATE_QUERY_TWO',
                 (b'PRIVATE_QUERY_ONE', b'PRIVATE_QUERY_TWO'), b'[YTDLP_UNSUPPORTED_URL]'),
                ('generic-id', base + '/PRIVATE_GENERIC_ID', (b'PRIVATE_GENERIC_ID',), b'[YTDLP_DIAGNOSTIC]'),
                ('http-reason', base + '/http-reason', (b'PRIVATE_HTTP_REASON',), b'[YTDLP_HTTP_ERROR]'),
            ]
            for witness, url, sentinels, category in cases:
                with self.subTest(witness=witness):
                    batch = self.root / 'urls'
                    batch.write_text(url + '\n')
                    command = [executable, '--ignore-config', '--no-plugin-dirs', '--no-cache-dir', '--proxy', '',
                               '--no-progress', '--skip-download', '--socket-timeout', '3',
                               '--retries', '0', '--extractor-retries', '0', '--batch-file', str(batch)]
                    raw = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
                    self.assertNotEqual(raw.returncode, 0, 'real witness unexpectedly succeeded')
                    for sentinel in sentinels:
                        self.assertTrue(sentinel in raw.stderr, 'real witness did not reproduce the leak')
                    if sentinels == (b'PRIVATE_GENERIC_ID',):
                        # This exact prefix proves the ID is outside any URL;
                        # a separate bug-report/help URL may follow the message.
                        self.assertTrue(b'[generic] PRIVATE_GENERIC_ID: No video formats found!' in raw.stderr,
                                        'Generic witness lacks a schemeless private ID')
                    result = subprocess.run(['bash', str(self.wrapper), *command], stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, timeout=15)
                    self.assertEqual(result.returncode, raw.returncode)
                    self.assertEqual(result.stdout, raw.stdout)
                    self.assertTrue(all(value not in result.stderr for value in sentinels),
                                    'real yt-dlp stderr disclosed private sentinel')
                    self.assertIn(category, result.stderr)
        finally:
            server.shutdown()
            thread.join(5)


if __name__ == '__main__':
    unittest.main()
